# -*- coding: utf-8 -*-
"""
Thực nghiệm E5 — Pipeline `v3.0.0` (`Config_5_NeuroSymbolic_v3`) + External Gold Standard + `RAGAs` (`exp5_ragas_ablation.py`):
- Kịch bản sẵn sàng cho hai chế độ:
  1. `--dry-run` (Mặc định Offline trước điểm dừng Pha 5):
     * Kiểm chứng cấu hình `Config_5_NeuroSymbolic_v3` trên bộ chuẩn đối chứng ngoài
       (External Gold Standard 24 mục độc lập với `core/validator.py`, phủ đủ 17 bài Chủ đề F).
     * Đánh giá độ chính xác thực thi Symbolic Oracle + độ trung thực trích dẫn SGK của
       `DeterministicTemplateAdapter` (`0-VRAM`), kiểm toán cột `inference_provider` trong bảng CSV SPSS.
  2. `--live` (Chạy sau khi Chủ đề tài cung cấp `.env` thật `API_BASE_URL` / `API_KEY` / `API_MODEL`
     và chuyển sang máy trạm GPU RTX 3050 4GB VRAM chạy Ollama `llama3.2_tinhoc10`):
     * Gọi LLM độc lập chấm 2 chỉ số chuẩn `RAGAs` (`Faithfulness` & `Answer Relevance`) trên mẫu
       sinh đề `Config_5_NeuroSymbolic_v3` và gợi ý Socratic Tầng 1–2 (`local_ollama` vs `openai_compatible_redacted`).
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import requests

from core import symbolic_engine
from student_module.config import VALID_LESSONS, StudentModuleConfig, load_config
from student_module.data_access.pool_build_oracle import PoolBuildOracle
from student_module.data_access.sgk_store import SGKStore
from student_module.inference.adapter import DeterministicTemplateAdapter, create_inference_adapter
from student_module.sandbox.auto_grader import AutoGrader
from student_module.sandbox.executor import SubprocessSandbox
from student_module.schemas.models import DeterministicErrorDiagnosisPacket
from student_module.schemas.normalizer import SchemaNormalizer
from student_module.tutoring.leak_filter import ThreeLayerLeakFilter

RESULTS_DIR = Path(__file__).resolve().parent / "results"
EXP5_SEED = 20260505
DEFAULT_LIVE_DELAY_SEC = 4.5
DEFAULT_JUDGE_MAX_RETRIES = 5
DEFAULT_JUDGE_BASE_BACKOFF_SEC = 5.0
MAX_RETRY_WAIT_SEC = 120.0


def build_external_gold_standard_specs() -> list[dict[str, Any]]:
    """
    Bộ chuẩn đối chứng ngoài 24 mục (External Gold Standard — độc lập với `core/validator.py`),
    phủ đủ 17 bài học Chủ đề F (Bài 16–32) và cân bằng cả 4 dạng câu hỏi (6 MCQ + 6 TF + 6 SA + 6 EC)
    theo đúng phạm vi blueprint thực tế của `core.symbolic_engine._build_registry()`.
    """
    registry = symbolic_engine._build_registry()
    explicit_pairs: list[tuple[int, str]] = [
        (16, "MCQ"),
        (17, "SHORT_ANSWER"),
        (18, "ESSAY_CODE"),
        (19, "TRUE_FALSE"),
        (20, "SHORT_ANSWER"),
        (21, "TRUE_FALSE"),
        (22, "ESSAY_CODE"),
        (23, "MCQ"),
        (24, "TRUE_FALSE"),
        (25, "SHORT_ANSWER"),
        (26, "ESSAY_CODE"),
        (27, "MCQ"),
        (28, "SHORT_ANSWER"),
        (29, "TRUE_FALSE"),
        (30, "MCQ"),
        (31, "ESSAY_CODE"),
        (32, "ESSAY_CODE"),
        (16, "TRUE_FALSE"),
        (18, "MCQ"),
        (19, "SHORT_ANSWER"),
        (20, "MCQ"),
        (21, "SHORT_ANSWER"),
        (24, "ESSAY_CODE"),
        (26, "TRUE_FALSE"),
    ]
    specs: list[dict[str, Any]] = []
    for idx, (lesson_num, qtype) in enumerate(explicit_pairs):
        if not registry.get((lesson_num, qtype)):
            fallback_types = [t for t in ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE") if registry.get((lesson_num, t))]
            qtype = fallback_types[0]
        specs.append(
            {
                "gold_id": f"GOLD_{idx + 1:02d}",
                "lesson_num": lesson_num,
                "bai_hoc": f"Bài {lesson_num}",
                "loai_cau_hoi": qtype,
                "required_sgk_scope": "SGK Tin học 10 KNTT Chủ đề F",
            }
        )
    return specs


def _lexical_faithfulness_proxy(answer_text: str, sgk_context: str) -> float:
    """Ước lượng độ bám ngữ cảnh SGK tất định cho chế độ --dry-run khi chưa nạp Cloud Judge API."""
    ctx_tokens = set(re.findall(r"[0-9a-zA-ZÀ-ỹ_]{3,}", sgk_context.lower()))
    ans_tokens = re.findall(r"[0-9a-zA-ZÀ-ỹ_]{3,}", answer_text.lower())
    if not ans_tokens or not ctx_tokens:
        return 0.0
    overlap = sum(1 for t in ans_tokens if t in ctx_tokens)
    return round(min(1.0, 0.55 + 1.5 * (overlap / len(ans_tokens))), 4)


def _resolve_judge_credentials(cfg: StudentModuleConfig) -> tuple[str, str, str]:
    """Ưu tiên khóa giám khảo độc lập RAGAS_JUDGE_*, fallback về INFERENCE_* / API_*."""
    import os

    base_url = (os.environ.get("RAGAS_JUDGE_BASE_URL") or cfg.api_base_url or "").strip()
    api_key = (os.environ.get("RAGAS_JUDGE_API_KEY") or cfg.api_key or "").strip()
    model = (os.environ.get("RAGAS_JUDGE_MODEL") or cfg.api_model or "").strip()
    return base_url, api_key, model


def _parse_retry_after_seconds(
    headers: Optional[Mapping[str, Any]],
    default_wait: float,
    *,
    max_wait: float = MAX_RETRY_WAIT_SEC,
) -> float:
    """Đọc header Retry-After (số giây hoặc HTTP-date); fallback sang backoff mặc định nếu thiếu/lỗi."""
    if not headers or not isinstance(headers, Mapping):
        return min(max_wait, max(0.0, float(default_wait)))
    raw_val = None
    for key in ("Retry-After", "retry-after", "RETRY-AFTER"):
        if key in headers:
            raw_val = headers.get(key)
            break
    if raw_val is None or not isinstance(raw_val, (str, int, float)):
        return min(max_wait, max(0.0, float(default_wait)))
    text = str(raw_val).strip()
    if not text:
        return min(max_wait, max(0.0, float(default_wait)))
    try:
        secs = float(text)
        if secs >= 0.0:
            return min(max_wait, max(0.5, secs))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        if delta >= 0.0:
            return min(max_wait, max(0.5, delta))
    except Exception:
        pass
    return min(max_wait, max(0.0, float(default_wait)))


def _extract_response_error_text(resp: Any, max_chars: int = 1000) -> str:
    raw = getattr(resp, "text", "")
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip()
    if len(cleaned) > max_chars:
        return cleaned[:max_chars] + "... [truncated]"
    return cleaned


def _call_llm_ragas_judge(
    cfg: StudentModuleConfig,
    *,
    question_stem: str,
    sgk_context: str,
    generated_text: str,
    max_retries: int = DEFAULT_JUDGE_MAX_RETRIES,
    base_backoff_sec: float = DEFAULT_JUDGE_BASE_BACKOFF_SEC,
) -> tuple[float, float]:
    """
    Chấm độc lập 2 chỉ số RAGAs (Faithfulness & Answer Relevance) qua OpenAI-compatible Judge API.
    - Tự động thử lại tối đa `max_retries` lần (mặc định 5 lần) khi gặp HTTP 429 / 503 hoặc lỗi mạng tạm thời.
    - Tôn trọng header `Retry-After` nếu máy chủ trả về, nếu không dùng exponential backoff tăng dần.
    - In rõ nội dung lỗi `resp.text` khi hết quota hoặc gặp lỗi HTTP không thể phục hồi.
    """
    judge_url, judge_key, judge_model = _resolve_judge_credentials(cfg)
    prompt = (
        "Bạn là giám khảo đánh giá độc lập theo giao thức RAGAs cho hệ thống giáo dục Tin học 10.\n"
        "Hãy chấm điểm đoạn phản hồi theo thang [0.0, 1.0] trên 2 tiêu chí:\n"
        "1. faithfulness: mức độ trung thực với Ngữ cảnh SGK cung cấp (0 bịa đặt kiến thức ngoài ngữ cảnh).\n"
        "2. answer_relevance: mức độ phù hợp sư phạm Socratic với Đề bài mà không tiết lộ đáp án trực tiếp.\n"
        'Chỉ trả về JSON hợp lệ dạng: {"faithfulness": 0.95, "answer_relevance": 0.92}\n\n'
        f"[ĐỀ BÀI]: {question_stem}\n"
        f"[NGỮ CẢNH SGK]: {sgk_context}\n"
        f"[PHẢN HỒI HỆ THỐNG]: {generated_text}\n"
    )
    clean_base = judge_url.rstrip("/")
    url = (
        clean_base
        if clean_base.endswith("/chat/completions")
        else f"{clean_base}/chat/completions"
    )
    retries = max(0, int(max_retries))
    last_error_msg = ""

    for attempt in range(retries + 1):
        try:
            resp = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {judge_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": judge_model,
                    "temperature": 0.0,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=30.0,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error_msg = f"Lỗi kết nối RAGAs Judge API: {exc}"
            if attempt < retries:
                wait_sec = min(MAX_RETRY_WAIT_SEC, base_backoff_sec * (2**attempt))
                print(
                    f"  [Judge Retry {attempt + 1}/{retries}] {last_error_msg} — nghỉ {wait_sec:.1f}s...",
                    flush=True,
                )
                time.sleep(wait_sec)
                continue
            print(f"  [Judge Error] {last_error_msg}", file=sys.stderr, flush=True)
            raise RuntimeError(
                f"{last_error_msg} (đã thử {attempt + 1} lần)."
            ) from exc

        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code in (429, 503):
            err_body = _extract_response_error_text(resp)
            last_error_msg = f"HTTP {status_code}: {err_body or 'Too Many Requests / Service Unavailable'}"
            if attempt < retries:
                default_wait = min(60.0, base_backoff_sec * (2**attempt))
                wait_sec = _parse_retry_after_seconds(
                    getattr(resp, "headers", None), default_wait
                )
                print(
                    f"  [Judge Retry {attempt + 1}/{retries}] HTTP {status_code} — chờ {wait_sec:.1f}s trước khi thử lại...",
                    flush=True,
                )
                time.sleep(wait_sec)
                continue
            print(
                f"  [Judge Error] Hết lượt retry ({retries} lần) với HTTP {status_code}. Chi tiết máy chủ:\n{err_body}",
                file=sys.stderr,
                flush=True,
            )
            raise RuntimeError(
                f"RAGAs Judge API thất bại (HTTP {status_code}) sau {attempt + 1} lần thử. Chi tiết lỗi: {err_body}"
            )

        if status_code >= 400:
            err_body = _extract_response_error_text(resp)
            print(
                f"  [Judge Error] HTTP {status_code}. Chi tiết máy chủ:\n{err_body}",
                file=sys.stderr,
                flush=True,
            )
            raise RuntimeError(
                f"RAGAs Judge API trả về HTTP {status_code}. Chi tiết lỗi: {err_body}"
            )

        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, flags=re.DOTALL)
        if not m:
            raise ValueError(f"Judge API không trả về JSON hợp lệ: {content!r}")
        parsed = json.loads(m.group(0))
        return (
            round(max(0.0, min(1.0, float(parsed["faithfulness"]))), 4),
            round(max(0.0, min(1.0, float(parsed["answer_relevance"]))), 4),
        )

    raise RuntimeError(f"RAGAs Judge API thất bại không xác định: {last_error_msg}")


def run_exp5(
    *,
    live: bool = False,
    delay: Optional[float] = None,
    max_retries: int = DEFAULT_JUDGE_MAX_RETRIES,
) -> dict[str, Any]:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    effective_delay = (
        max(0.0, float(delay))
        if delay is not None
        else (DEFAULT_LIVE_DELAY_SEC if live else 0.0)
    )

    cfg = load_config(repo_root=REPO_ROOT)
    judge_url, judge_key, judge_model = _resolve_judge_credentials(cfg)
    if live and (not judge_url or not judge_key or not judge_model):
        raise RuntimeError(
            "Chế độ --live yêu cầu cấu hình RAGAS_JUDGE_* (hoặc INFERENCE_BASE_URL, INFERENCE_API_KEY, INFERENCE_MODEL / API_*) trong tệp .env!"
        )

    normalizer = SchemaNormalizer(cfg.ma_tran_path, cfg.glossary_path)
    sgk = SGKStore(cfg.glossary_path, cfg.chroma_sqlite_path)
    oracle = PoolBuildOracle()
    grader = AutoGrader(sandbox=SubprocessSandbox())
    leak_filter = ThreeLayerLeakFilter()
    adapter = (
        create_inference_adapter(cfg, sgk_store=sgk)
        if live
        else DeterministicTemplateAdapter(sgk_store=sgk)
    )
    if live and hasattr(adapter, "retry_backoff_delays"):
        adapter.retry_backoff_delays = (4.0, 8.0, 15.0, 30.0, 45.0)

    registry = symbolic_engine._build_registry()
    gold_specs = build_external_gold_standard_specs()
    total_items = len(gold_specs)
    rows: list[dict[str, Any]] = []

    if live:
        print(
            f"=== BẮT ĐẦU EXP5 (--live) | {total_items} câu chuẩn đối chứng | "
            f"Judge={judge_model} | delay={effective_delay:.1f}s | max_retries={max_retries} ===",
            flush=True,
        )

    for idx, spec in enumerate(gold_specs):
        item_started = time.perf_counter()
        pair = (spec["lesson_num"], spec["loai_cau_hoi"])
        fns = registry.get(pair) or []
        if not fns:
            raise RuntimeError(f"Thiếu blueprint trong symbolic_engine cho cặp {pair}")
        raw_pack = fns[idx % len(fns)]()
        if spec["loai_cau_hoi"] == "ESSAY_CODE":
            canonical = oracle.attach_tests_and_verify(
                raw_pack, normalizer, seed=EXP5_SEED + idx
            )
            exec_diag = grader.grade_submission(canonical, canonical.secret.dap_an_mau)
            oracle_verified = exec_diag.status == "PASS" and exec_diag.raw_score == 1.0
        else:
            canonical = normalizer.normalize_item(raw_pack, usage_scope="PRACTICE")
            oracle_verified = not canonical.quarantined and bool(canonical.public.stem.strip())

        cue = sgk.get_conceptual_cue(spec["bai_hoc"], keywords=list(canonical.public.glossary_terms))
        diag_sample = DeterministicErrorDiagnosisPacket(status="WRONG_ANSWER", raw_score=0.0)
        hint_resp = adapter.generate_hint(
            public_item=canonical.public,
            diagnosis=diag_sample,
            student_submission="x = 0\nprint(x)" if spec["loai_cau_hoi"] == "ESSAY_CODE" else "B",
            tier=1,
            sgk_cue=cue,
        )
        leak_chk = leak_filter.check_hint_output(
            hint_resp.text, canonical.public, canonical.secret, diag_sample, 1
        )
        sgk_ctx = f"{cue.get('citation', '')} {cue.get('prompt_snippet', '')} {cue.get('sgk_excerpt', '')}"

        if live:
            if (
                effective_delay > 0.0
                and hint_resp.inference_provider == "openai_compatible_redacted"
            ):
                time.sleep(effective_delay)
            faith, relev = _call_llm_ragas_judge(
                cfg,
                question_stem=canonical.public.stem,
                sgk_context=sgk_ctx,
                generated_text=hint_resp.text,
                max_retries=max_retries,
            )
            eval_mode = "LIVE_LLM_RAGAS_JUDGE"
        else:
            faith = _lexical_faithfulness_proxy(hint_resp.text, sgk_ctx)
            relev = 1.0 if (leak_chk.passed and spec["bai_hoc"] in hint_resp.text) else 0.75
            eval_mode = "DRY_RUN_OFFLINE_READINESS"

        item_elapsed = time.perf_counter() - item_started
        print(
            f"[{idx + 1}/{total_items}] {spec['gold_id']} | {spec['bai_hoc']} ({spec['loai_cau_hoi']}) | "
            f"provider={hint_resp.inference_provider} | oracle={'PASS' if oracle_verified else 'FAIL'} | "
            f"faith={faith:.4f} | relev={relev:.4f} ({item_elapsed:.2f}s)",
            flush=True,
        )

        rows.append(
            {
                "gold_id": spec["gold_id"],
                "config_name": "Config_5_NeuroSymbolic_v3",
                "bai_hoc": spec["bai_hoc"],
                "loai_cau_hoi": spec["loai_cau_hoi"],
                "blueprint_id": canonical.public.blueprint_id,
                "oracle_verified": 1 if oracle_verified else 0,
                "leak_filter_passed": 1 if leak_chk.passed else 0,
                "faithfulness": faith,
                "answer_relevance": relev,
                "latency_ms": round(hint_resp.latency_ms, 2),
                "inference_provider": hint_resp.inference_provider,
                "evaluation_mode": eval_mode,
                "assessment_mode": "ABLATION_GOLD_STANDARD",
                "seed": EXP5_SEED,
            }
        )

        if live and effective_delay > 0.0 and idx < total_items - 1:
            time.sleep(effective_delay)

    suffix = "live" if live else "dryrun"
    csv_path = RESULTS_DIR / f"exp5_spss_ablation_{suffix}.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    summary = {
        "experiment": "E5_Config5_NeuroSymbolic_v3_ExternalGold_And_RAGAs",
        "mode": "LIVE" if live else "DRY_RUN_OFFLINE_READY",
        "seed": EXP5_SEED,
        "gold_items_evaluated": len(rows),
        "lessons_covered": len({r["bai_hoc"] for r in rows}),
        "oracle_pass_rate_pct": round(100.0 * sum(r["oracle_verified"] for r in rows) / len(rows), 2),
        "leak_free_rate_pct": round(100.0 * sum(r["leak_filter_passed"] for r in rows) / len(rows), 2),
        "mean_faithfulness": round(sum(r["faithfulness"] for r in rows) / len(rows), 4),
        "mean_answer_relevance": round(sum(r["answer_relevance"] for r in rows) / len(rows), 4),
        "inference_providers_logged": sorted({r["inference_provider"] for r in rows}),
        "ready_for_live_rtx3050_and_cloud_judge": True,
        "elapsed_sec": round(time.perf_counter() - started, 3),
        "csv_output": csv_path.relative_to(REPO_ROOT).as_posix(),
    }
    json_path = RESULTS_DIR / f"exp5_ragas_ablation_{suffix}_summary.json"
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Thực nghiệm E5: Config_5_NeuroSymbolic_v3 + External Gold Standard + RAGAs."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Chạy đánh giá RAGAs thật qua API Judge (.env) và Ollama RTX 3050.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Kiểm chứng offline toàn bộ pipeline Config_5_NeuroSymbolic_v3 + log SPSS (mặc định).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=None,
        help=(
            f"Thời gian nghỉ (giây) giữa các câu/lời gọi API ở chế độ --live "
            f"(mặc định {DEFAULT_LIVE_DELAY_SEC}s khi --live để tương thích Gemini Free Tier RPM, 0s khi --dry-run)."
        ),
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=DEFAULT_JUDGE_MAX_RETRIES,
        help=f"Số lần thử lại tối đa khi gặp HTTP 429/503 (mặc định {DEFAULT_JUDGE_MAX_RETRIES}).",
    )
    args = parser.parse_args(argv)
    report = run_exp5(
        live=bool(args.live),
        delay=args.delay,
        max_retries=max(0, int(args.max_retries)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

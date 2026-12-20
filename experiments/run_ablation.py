import os
import re
import ast
import sys
import csv
import json
import math
import time
import argparse
import requests
from datetime import datetime
from typing import Any

os.environ["ANONYMIZED_TELEMETRY"] = "False"

# Đảm bảo import được từ thư mục gốc dự án (tương đối theo vị trí repo)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    _HAS_OPENPYXL = True
except ImportError:
    openpyxl = None  # type: ignore[assignment]
    _HAS_OPENPYXL = False

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    _HAS_MATPLOTLIB = True
except ImportError:
    plt = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]
    _HAS_MATPLOTLIB = False

from core.retriever import (
    retrieve_evidence_package,
    _get_vector_db,
    _query_chroma_sqlite_readonly,
    reentrant_vram_guard,
    estimate_tokens,
)
from core.validator import validate_question
from core.generator import (
    call_ollama_json,
    generate_question,
    _parse_llm_json,
    _build_json_schema_hint,
    _build_prompt,
    MAX_RETRIES,
    OLLAMA_BASE_URL,
)
from experiments.logger import log_generation_event

EXP_DIR = os.path.join(BASE_DIR, "experiments")
XLSX_OUT = os.path.join(EXP_DIR, "ablation_results.xlsx")
CSV_SPSS_OUT = os.path.join(EXP_DIR, "ablation_spss_results.csv")
CHART_OUT = os.path.join(EXP_DIR, "ablation_charts.png")
RAW_JSON_OUT = os.path.join(EXP_DIR, "ablation_raw_results.json")

# ==============================================================================
# BỘ 12 TÁC VỤ CHUẨN CHỦ ĐỀ F (BÀI 17, 19, 20, 22, 26; ĐỦ 4 DẠNG CÂU HỎI)
# ==============================================================================
BENCHMARK_TASKS_12 = [
    {"id": "T01", "bai_hoc": "Bài 17", "loai_cau_hoi": "MCQ", "muc_do": "NB", "chu_de_chi_tiet": "Biến, quy tắc đặt tên biến và lệnh gán trong Python"},
    {"id": "T02", "bai_hoc": "Bài 19", "loai_cau_hoi": "MCQ", "muc_do": "TH", "chu_de_chi_tiet": "Biểu thức lôgic và câu lệnh rẽ nhánh if-else"},
    {"id": "T03", "bai_hoc": "Bài 22", "loai_cau_hoi": "MCQ", "muc_do": "TH", "chu_de_chi_tiet": "Khởi tạo danh sách list, chỉ số và phương thức append"},
    {"id": "T04", "bai_hoc": "Bài 26", "loai_cau_hoi": "MCQ", "muc_do": "NB", "chu_de_chi_tiet": "Hàm thiết kế sẵn và định nghĩa hàm bằng từ khoá def"},
    {"id": "T05", "bai_hoc": "Bài 19", "loai_cau_hoi": "TRUE_FALSE", "muc_do": "TH", "chu_de_chi_tiet": "Đọc hiểu đoạn mã câu lệnh rẽ nhánh if-else"},
    {"id": "T06", "bai_hoc": "Bài 20", "loai_cau_hoi": "TRUE_FALSE", "muc_do": "TH", "chu_de_chi_tiet": "Đọc hiểu vòng lặp for kết hợp hàm range"},
    {"id": "T07", "bai_hoc": "Bài 22", "loai_cau_hoi": "TRUE_FALSE", "muc_do": "VD", "chu_de_chi_tiet": "Duyệt danh sách list và xử lý phần tử"},
    {"id": "T08", "bai_hoc": "Bài 26", "loai_cau_hoi": "TRUE_FALSE", "muc_do": "VD", "chu_de_chi_tiet": "Đọc hiểu hàm tự định nghĩa def và return"},
    {"id": "T09", "bai_hoc": "Bài 17", "loai_cau_hoi": "SHORT_ANSWER", "muc_do": "TH", "chu_de_chi_tiet": "Tính giá trị biểu thức số học và lệnh gán"},
    {"id": "T10", "bai_hoc": "Bài 20", "loai_cau_hoi": "SHORT_ANSWER", "muc_do": "VD", "chu_de_chi_tiet": "Tính tổng bằng vòng lặp for và range"},
    {"id": "T11", "bai_hoc": "Bài 22", "loai_cau_hoi": "ESSAY_CODE", "muc_do": "VD", "chu_de_chi_tiet": "Viết chương trình xử lý danh sách số cụ thể"},
    {"id": "T12", "bai_hoc": "Bài 26", "loai_cau_hoi": "ESSAY_CODE", "muc_do": "VD", "chu_de_chi_tiet": "Viết hàm def tính toán trên số hoặc danh sách cụ thể"},
]

QUICK_TASK_IDS = {"T02", "T06", "T09", "T12"}

CONFIG_NAMES = [
    "Config_1_LLM_Only",
    "Config_2_Naive_RAG",
    "Config_3_RAG_Glossary",
    "Config_3B_Agentic_NoGlossary",
    "Config_4_Full_Agentic_RAG",
    "Config_5_NeuroSymbolic_v3",
]


# ==============================================================================
# CÁC HÀM CHẠY TỪNG CẤU HÌNH (TUẦN TỰ, KHÔNG ĐỔI MODEL GIỮA CHỪNG)
# ==============================================================================

def _run_config_1_llm_only(task: dict, eval_ev: dict) -> dict:
    """Config 1: Chỉ gọi LLM thuần (không RAG, không Glossary, không 1-shot, không tự sửa)."""
    t0 = time.time()
    loai = task["loai_cau_hoi"]
    schema = _build_json_schema_hint(loai)
    prompt = (
        f"Hãy soạn 1 câu hỏi Tin học 10 (Python) cho {task['bai_hoc']} ({task['chu_de_chi_tiet']}), "
        f"dạng {loai}, mức độ {task['muc_do']}.\n"
        f"Chỉ xuất duy nhất 1 khối JSON hợp lệ theo mẫu:\n{schema}"
    )
    provider = "local_ollama"
    try:
        raw = call_ollama_json(prompt, temperature=0.15, seed=42)
        q_json = _parse_llm_json(raw)
    except Exception as e:
        provider = "local_ollama_error"
        print(f"      ⚠️ Lỗi LLM Config 1: {e}", flush=True)
        q_json = {}

    val = validate_question(q_json, loai, eval_ev)
    return {
        "question_json": q_json,
        "validation": val,
        "retry_count": 0,
        "latency_sec": round(time.time() - t0, 2),
        "prompt_tokens": estimate_tokens(prompt),
        "inference_provider": provider,
    }


def _run_config_2_naive_rag(task: dict, naive_ctx: str, eval_ev: dict) -> dict:
    """Config 2: Naive RAG (top-3 similarity search không khóa bài học, không Glossary, không 1-shot, không tự sửa)."""
    t0 = time.time()
    loai = task["loai_cau_hoi"]
    schema = _build_json_schema_hint(loai)
    prompt = (
        f"Dựa vào tài liệu sau:\n{naive_ctx}\n\n"
        f"Soạn 1 câu hỏi Tin học 10 cho {task['bai_hoc']} ({task['chu_de_chi_tiet']}), "
        f"dạng {loai}, mức độ {task['muc_do']}.\n"
        f"Xuất duy nhất 1 khối JSON hợp lệ theo mẫu (kèm trich_dan_sgk):\n{schema}"
    )
    provider = "local_ollama"
    try:
        raw = call_ollama_json(prompt, temperature=0.15, seed=42)
        q_json = _parse_llm_json(raw)
    except Exception as e:
        provider = "local_ollama_error"
        print(f"      ⚠️ Lỗi LLM Config 2: {e}", flush=True)
        q_json = {}

    val = validate_question(q_json, loai, eval_ev)
    return {
        "question_json": q_json,
        "validation": val,
        "retry_count": 0,
        "latency_sec": round(time.time() - t0, 2),
        "prompt_tokens": estimate_tokens(prompt),
        "inference_provider": provider,
    }


def _run_config_3_rag_glossary(task: dict, eval_ev: dict) -> dict:
    """Config 3: Strict RAG theo bài học + Grounded Glossary + 1-shot Template (chạy 1 lượt, KHÔNG tự sửa)."""
    t0 = time.time()
    loai = task["loai_cau_hoi"]
    dummy_state: Any = {
        "bai_hoc": eval_ev["bai_hoc"],
        "loai_cau_hoi": loai,
        "muc_do": task["muc_do"],
        "evidence_package": eval_ev,
        "feedback": "",
        "retry_count": 0,
    }
    prompt, prompt_tokens = _build_prompt(dummy_state)
    provider = "local_ollama"
    try:
        raw = call_ollama_json(prompt, temperature=0.15, seed=42)
        q_json = _parse_llm_json(raw)
    except Exception as e:
        provider = "local_ollama_error"
        print(f"      ⚠️ Lỗi LLM Config 3: {e}", flush=True)
        q_json = {}

    val = validate_question(q_json, loai, eval_ev)
    return {
        "question_json": q_json,
        "validation": val,
        "retry_count": 0,
        "latency_sec": round(time.time() - t0, 2),
        "prompt_tokens": prompt_tokens,
        "inference_provider": provider,
    }


def _run_config_3b_agentic_no_glossary(task: dict, gen_ev_no_glossary: dict, eval_ev: dict) -> dict:
    """
    Config 3B (Tách biến độc lập RQ3 — Checklist B5.3 & Phần D #9):
    Strict RAG theo bài học + Kiểm định 2 tầng + Sandbox + Tự sửa <= 2 vòng, NHƯNG TẮT Glossary (`use_glossary=False`).
    Đối sánh trực tiếp `Config_3B_Agentic_NoGlossary` vs `Config_4_Full_Agentic_RAG` cô lập thuần khiết hiệu quả của Từ điển thuật ngữ SGK (RQ3).
    """
    return _run_config_4_full_agentic(task, eval_ev, gen_ev=gen_ev_no_glossary)


def _run_config_4_full_agentic(task: dict, eval_ev: dict, *, gen_ev: dict | None = None) -> dict:
    """Config 4: Full Agentic RAG (Strict RAG + Glossary + 1-shot + Kiểm định 2 tầng + Sandbox + Tự sửa <= 2 vòng)."""
    t0 = time.time()
    loai = task["loai_cau_hoi"]
    prompt_ev = gen_ev if isinstance(gen_ev, dict) else eval_ev
    feedback = ""
    best_q: dict = {}
    best_val: dict = {}
    best_score = -1.0
    retries_used = 0
    last_tokens = 0
    any_ok = False

    for attempt in range(MAX_RETRIES + 1):
        temp = min(0.35, 0.15 + 0.08 * attempt)
        state_proxy: Any = {
            "bai_hoc": prompt_ev["bai_hoc"],
            "loai_cau_hoi": loai,
            "muc_do": task["muc_do"],
            "evidence_package": prompt_ev,
            "feedback": feedback,
            "retry_count": attempt,
        }
        prompt, last_tokens = _build_prompt(state_proxy)
        try:
            raw = call_ollama_json(prompt, temperature=temp, seed=42 + attempt)
            q_json = _parse_llm_json(raw)
            any_ok = True
        except Exception as e:
            print(f"      ⚠️ Lỗi LLM Config 4 lần {attempt + 1}: {e}", flush=True)
            q_json = {}

        loop_val = validate_question(q_json, loai, prompt_ev)
        eval_val = validate_question(q_json, loai, eval_ev) if prompt_ev is not eval_ev else loop_val
        score = float(eval_val.get("diem_chat_luong", 0.0))

        if q_json and (score > best_score or not best_q):
            best_q = q_json
            best_val = eval_val
            best_score = score

        if loop_val.get("is_pass"):
            retries_used = attempt
            break
        retries_used = attempt + 1 if attempt < MAX_RETRIES else MAX_RETRIES
        feedback = loop_val.get("feedback", "")

    latency = round(time.time() - t0, 2)
    final_val = best_val or validate_question({}, loai, eval_ev)
    provider = "local_ollama" if any_ok else "local_ollama_error"

    # Tự động ghi nhận lượt sinh chuẩn vào experiments/system_logs.csv
    log_generation_event(
        bai_hoc=eval_ev["bai_hoc"],
        muc_do=task["muc_do"],
        loai_cau_hoi=loai,
        rule_pass=bool(final_val.get("tier1", {}).get("passed", False)),
        sandbox_verified=bool(final_val.get("sandbox_verified", False)),
        fuzzy_score=float(final_val.get("diem_chat_luong", 0.0)),
        retry_count=retries_used,
        latency_sec=latency,
        trang_thai_duyet="ABLATION_TEST",
        inference_provider=provider,
    )

    return {
        "question_json": best_q,
        "validation": final_val,
        "retry_count": retries_used,
        "latency_sec": latency,
        "prompt_tokens": last_tokens,
        "inference_provider": provider,
    }


def _run_config_5_neuro_symbolic_v3(task: dict, eval_ev: dict) -> dict:
    """Config 5 (v3.0.0+): Neuro-Symbolic Agentic RAG (157 Blueprints + Rubric 9 tiêu chí + NLc + VRAM FIFO)."""
    res = generate_question(
        bai_hoc=eval_ev["bai_hoc"],
        loai_cau_hoi=task["loai_cau_hoi"],
        chu_de_chi_tiet=task["chu_de_chi_tiet"],
        muc_do=task["muc_do"],
        enable_logging=False,
        pre_retrieved_evidence=eval_ev,
        use_neuro_symbolic=True,
    )
    final_val = res.get("validation_result") or validate_question({}, task["loai_cau_hoi"], eval_ev)
    provider = str(res.get("inference_provider") or "local_ollama")
    log_generation_event(
        bai_hoc=res.get("bai_hoc", eval_ev["bai_hoc"]),
        muc_do=res.get("muc_do", task["muc_do"]),
        loai_cau_hoi=task["loai_cau_hoi"],
        rule_pass=bool(final_val.get("tier1", {}).get("passed", False)),
        sandbox_verified=bool(final_val.get("sandbox_verified", False)),
        fuzzy_score=float(final_val.get("diem_chat_luong", 0.0)),
        retry_count=int(res.get("retry_count", 0)),
        latency_sec=float(res.get("latency_sec", 0.0)),
        trang_thai_duyet="ABLATION_V3_NEURO_SYMBOLIC",
        inference_provider=provider,
    )
    return {
        "question_json": res.get("question_json", {}),
        "blueprint_id": str(res.get("blueprint_id", "")),
        "validation": final_val,
        "retry_count": int(res.get("retry_count", 0)),
        "latency_sec": float(res.get("latency_sec", 0.0)),
        "prompt_tokens": int(res.get("prompt_tokens", 0)),
        "inference_provider": provider,
    }


_ORACLE_SYNTAX_ERROR_CUES = (
    "lỗi gì",
    "báo lỗi",
    "dòng nào bị lỗi",
    "sai cú pháp",
    "syntaxerror",
    "nameerror",
    "typeerror",
    "indexerror",
    "valueerror",
    "zerodivisionerror",
    "ngoại lệ",
)

_ORACLE_OUTPUT_CUES = (
    "in ra",
    "kết quả",
    "giá trị",
    "hiển thị",
    "xuất ra",
    "màn hình",
    "output",
)


def _norm_oracle_scalar(val: Any) -> str:
    s = str(val or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        s = s[1:-1].strip()
    s = re.sub(r"\s+", " ", s)
    if re.fullmatch(r"-?\d+\.0+", s):
        s = s.split(".", 1)[0]
    return s.lower()


def _extract_oracle_python_code(q_json: dict, loai: str) -> str:
    """Trích xuất độc lập đoạn mã Python cần kiểm chứng thực thi từ câu hỏi (không phụ thuộc core.validator)."""
    code_mau = str(q_json.get("code_mau") or "").strip()
    if code_mau:
        m_cm = re.search(r"```(?:python|py)?\s*([\s\S]*?)```", code_mau, flags=re.IGNORECASE)
        return m_cm.group(1).strip() if m_cm else code_mau

    stem = str(q_json.get("cau_hoi_chung") if loai == "TRUE_FALSE" else q_json.get("cau_hoi", ""))
    m_fence = re.search(r"```(?:python|py)?\s*([\s\S]*?)```", stem, flags=re.IGNORECASE)
    if m_fence:
        cand = m_fence.group(1).strip()
        if cand:
            return cand

    code_lines: list[str] = []
    started = False
    code_start_re = re.compile(
        r"^\s*(?:def\s+\w+|for\s+\w+|while\s+|if\s+|print\s*\(|[A-Za-z_]\w*\s*(?:[+\-*/%]?=)\s*[^=])"
    )
    prose_stop_re = re.compile(
        r"^\s*(?:xét\s+các|hỏi\s+|kết\s+quả|sau\s+khi|đoạn\s+chương\s+trình\s+trên|phát\s+biểu\s+nào|chọn\s+đáp\s+án)",
        flags=re.IGNORECASE,
    )
    for line in stem.splitlines():
        raw_l = line.rstrip()
        if not raw_l.strip():
            if started and code_lines:
                code_lines.append("")
            continue
        if not started:
            if code_start_re.match(raw_l):
                started = True
                code_lines.append(raw_l)
        else:
            if prose_stop_re.match(raw_l) and not raw_l.startswith((" ", "\t")):
                break
            code_lines.append(raw_l)

    while code_lines and not code_lines[-1].strip():
        code_lines.pop()
    if code_lines:
        joined = "\n".join(code_lines)
        try:
            ast.parse(joined)
            return joined
        except SyntaxError:
            for trim_end in range(len(code_lines) - 1, 0, -1):
                sub = "\n".join(code_lines[:trim_end]).strip()
                if not sub:
                    continue
                try:
                    ast.parse(sub)
                    return sub
                except SyntaxError:
                    continue
    return ""


def _evaluate_independent_external_oracle(
    q_json: dict,
    loai: str,
    bai_hoc: str,
    muc_do: str = "TH",
    blueprint_id: str = "",
) -> bool:
    """
    Đánh giá chuẩn đối chứng ngoài thực sự độc lập (True Independent External Oracle — `NCKH-07`):
      - Tuyệt đối KHÔNG gọi `core/validator.py` và KHÔNG tự chấm đồng nhất thức (`dap_an == dap_an`).
      - Thực thi độc lập mã Python trong `SubprocessSandbox` 4 lớp + `SecurityASTGate(allow_global=True)`
        để đối chiếu `stdout` / trạng thái biến thực tế với đáp án khai báo của MCQ, SHORT_ANSWER, TRUE_FALSE.
      - Với `ESSAY_CODE`: kiểm chứng qua `PoolBuildOracle` + `AutoGrader` kèm kiểm thử loại trừ lời giải giả (`x = 1`).
      - Với câu hỏi lý thuyết thuần không chứa code: kiểm chứng độ phủ thuật ngữ chuẩn `SGKStore` / `Glossary` theo đúng bài học.
    """
    if not isinstance(q_json, dict) or not q_json:
        return False
    try:
        from core.retriever import _LESSON_CANONICAL_KEYWORDS, normalize_lesson_name
        from student_module.config import load_config
        from student_module.data_access.pool_build_oracle import PoolBuildOracle
        from student_module.sandbox.ast_gate import SecurityASTGate
        from student_module.sandbox.auto_grader import AutoGrader
        from student_module.sandbox.executor import SubprocessSandbox
        from student_module.schemas.normalizer import SchemaNormalizer

        norm_lesson = normalize_lesson_name(bai_hoc)
        loai_u = str(loai or "").strip().upper()
        cfg = load_config(repo_root=BASE_DIR)
        normalizer = SchemaNormalizer(cfg.ma_tran_path, cfg.glossary_path)
        raw_pack = {
            "bai_hoc": norm_lesson,
            "muc_do": muc_do,
            "loai_cau_hoi": loai_u,
            "blueprint_id": blueprint_id,
            "question_json": q_json,
        }
        canonical = normalizer.normalize_item(raw_pack, usage_scope="PRACTICE")
        if canonical.quarantined or len(canonical.public.stem.strip()) < 12:
            return False

        serialized_low = json.dumps(q_json, ensure_ascii=False).lower()
        if any(leak in serialized_low for leak in ("chỉ xuất duy nhất", "placeholder", "giữ chỗ")):
            return False

        sandbox = SubprocessSandbox()
        ast_gate = SecurityASTGate()
        grader = AutoGrader(sandbox=sandbox, ast_gate=ast_gate)

        if loai_u == "ESSAY_CODE":
            oracle = PoolBuildOracle()
            enriched = oracle.attach_tests_to_canonical(canonical, normalizer=normalizer)
            if enriched is not None:
                diag = grader.grade_submission(enriched, enriched.secret.dap_an_mau)
                if diag.status != "PASS" or diag.raw_score < 1.0:
                    return False
                spoof_diag = grader.grade_submission(enriched, "x = 1")
                return spoof_diag.raw_score <= 0.25

            sample_code = str(canonical.secret.dap_an_mau or q_json.get("code_mau") or "").strip()
            if not sample_code:
                return False
            insp = ast_gate.inspect(sample_code, allowed_imports=("math", "random"), allow_global=True)
            if not insp.ok:
                return False
            parsed_tree = ast.parse(sample_code)
            has_logic = any(
                isinstance(n, (ast.For, ast.While, ast.If, ast.FunctionDef, ast.BinOp))
                for n in ast.walk(parsed_tree)
            )
            if not has_logic:
                return False
            exec_res = sandbox.run_code(sample_code, timeout_sec=2.0, allow_global=True)
            return exec_res.status == "PASS" and bool(exec_res.stdout.strip())

        code_snip = _extract_oracle_python_code(q_json, loai_u)
        stem_low = canonical.public.stem.lower()
        asks_syntax_err = any(cue in stem_low for cue in _ORACLE_SYNTAX_ERROR_CUES)

        if loai_u == "MCQ":
            choices = {k: str(canonical.public.choices.get(k, "")).strip() for k in ("A", "B", "C", "D")}
            if any(not v for v in choices.values()):
                return False
            norm_choice_vals = [_norm_oracle_scalar(v) for v in choices.values()]
            if len(set(norm_choice_vals)) < 4:
                return False
            ans_key = str(canonical.secret.dap_an or "").strip().upper()
            if ans_key not in choices:
                return False
            claimed_val = choices[ans_key]

            if code_snip and not asks_syntax_err:
                insp = ast_gate.inspect(code_snip, allowed_imports=("math", "random"), allow_global=True)
                if not insp.ok:
                    return False
                exec_res = sandbox.run_code(code_snip, timeout_sec=2.0, allow_global=True)
                if exec_res.status != "PASS":
                    return False
                actual_out = exec_res.stdout.strip()
                if actual_out:
                    actual_norm = _norm_oracle_scalar(actual_out)
                    claimed_norm = _norm_oracle_scalar(claimed_val)
                    any_choice_exact = any(_norm_oracle_scalar(v) == actual_norm for v in choices.values())
                    asks_output = any(cue in stem_low for cue in _ORACLE_OUTPUT_CUES)
                    if any_choice_exact:
                        return claimed_norm == actual_norm
                    if asks_output and len(claimed_val) <= 60:
                        token_hit = re.search(
                            rf"(?<![0-9a-zA-Z_]){re.escape(actual_norm)}(?![0-9a-zA-Z_])",
                            claimed_norm,
                        )
                        return token_hit is not None
                return True

            canon_terms = _LESSON_CANONICAL_KEYWORDS.get(norm_lesson, "").split()
            combined_txt = f"{stem_low} {claimed_val.lower()} {str(q_json.get('giai_thich', '')).lower()}"
            return len(str(q_json.get("giai_thich", "")).strip()) >= 12 and (
                not canon_terms or any(t in combined_txt for t in canon_terms)
            )

        if loai_u == "SHORT_ANSWER":
            claimed_sa = str(canonical.secret.dap_an_ngan or "").strip()
            if not claimed_sa:
                return False
            if code_snip and not asks_syntax_err:
                insp = ast_gate.inspect(code_snip, allowed_imports=("math", "random"), allow_global=True)
                if not insp.ok:
                    return False
                exec_res = sandbox.run_code(code_snip, timeout_sec=2.0, allow_global=True)
                if exec_res.status != "PASS" or not exec_res.stdout.strip():
                    return False
                return _norm_oracle_scalar(claimed_sa) == _norm_oracle_scalar(exec_res.stdout.strip())
            if not code_snip:
                canon_terms = _LESSON_CANONICAL_KEYWORDS.get(norm_lesson, "").split()
                combined_txt = f"{stem_low} {claimed_sa.lower()} {str(q_json.get('giai_thich', '')).lower()}"
                return len(str(q_json.get("giai_thich", "")).strip()) >= 12 and any(
                    t in combined_txt for t in canon_terms
                )
            return True

        if loai_u == "TRUE_FALSE":
            if len(canonical.secret.tf_truth_map) < 4 or len(canonical.public.tf_statements) < 4:
                return False
            stmts = [str(canonical.public.tf_statements.get(k, "")).strip() for k in ("a", "b", "c", "d")]
            if any(len(s) < 6 for s in stmts) or len({s.lower() for s in stmts}) < 4:
                return False
            truths = [bool(canonical.secret.tf_truth_map[k]) for k in ("a", "b", "c", "d")]
            raw_vexprs = q_json.get("verify_exprs")
            vexprs: list[str] = []
            if isinstance(raw_vexprs, dict):
                vexprs = [str(raw_vexprs.get(k, "")).strip() for k in ("a", "b", "c", "d")]
            elif isinstance(raw_vexprs, (list, tuple)) and len(raw_vexprs) >= 4:
                vexprs = [str(x).strip() for x in raw_vexprs[:4]]

            if all(truths) or not any(truths):
                if len(vexprs) < 4 or not all(vexprs):
                    return False

            if code_snip and not asks_syntax_err:
                insp = ast_gate.inspect(code_snip, allowed_imports=("math", "random"), allow_global=True)
                if not insp.ok:
                    return False
                exec_res = sandbox.run_code(code_snip, timeout_sec=2.0, allow_global=True)
                if exec_res.status != "PASS":
                    return False
                if len(vexprs) == 4 and all(vexprs):
                    check_lines = [code_snip, "_oracle_tf = []"]
                    valid_exprs = True
                    for ex in vexprs:
                        ex_insp = ast_gate.inspect(ex, allowed_imports=("math", "random"), allow_global=True)
                        if not ex_insp.ok:
                            valid_exprs = False
                            break
                        check_lines.append(f"_oracle_tf.append(bool({ex}))")
                    if valid_exprs:
                        check_lines.append("print('ORACLE_TF:' + ','.join('1' if v else '0' for v in _oracle_tf))")
                        tf_exec = sandbox.run_code("\n".join(check_lines), timeout_sec=2.0, allow_global=True)
                        if tf_exec.status != "PASS":
                            return False
                        m_tf = re.search(r"ORACLE_TF:([01],[01],[01],[01])", tf_exec.stdout)
                        if m_tf:
                            actual_bits = [b == "1" for b in m_tf.group(1).split(",")]
                            if actual_bits != truths:
                                return False
                actual_out = exec_res.stdout.strip()
                if actual_out:
                    actual_norm = _norm_oracle_scalar(actual_out)
                    for k, expected_bool in zip(("a", "b", "c", "d"), truths):
                        st_txt = str(canonical.public.tf_statements.get(k, ""))
                        m_claim = re.search(
                            r"(?:in\s+ra(?:\s+màn\s+hình)?(?:\s+kết\s+quả|\s+giá\s+trị)?|kết\s+quả\s+in\s+ra\s+là)\s*[:=]?\s*['\"`]?([^'\"`.,;]+)['\"`]?",
                            st_txt,
                            flags=re.IGNORECASE,
                        )
                        if m_claim:
                            claim_norm = _norm_oracle_scalar(m_claim.group(1))
                            if claim_norm and re.fullmatch(r"[-+]?\d+(?:\.\d+)?|[a-zA-Z0-9_]+", claim_norm):
                                if (claim_norm == actual_norm) != expected_bool:
                                    return False
            return True
        return False
    except Exception:
        return False


def _build_gold_standard_24_tasks() -> list[dict]:
    """Bộ chuẩn đối chứng ngoài 24 tác vụ phủ đủ 17 bài học Chủ đề F (Bài 16–32) và đủ 4 dạng đề (`NCKH-07`)."""
    try:
        from student_module.experiments.exp5_ragas_ablation import build_external_gold_standard_specs

        specs = build_external_gold_standard_specs()
        return [
            {
                "id": sp["gold_id"],
                "bai_hoc": sp["bai_hoc"],
                "loai_cau_hoi": sp["loai_cau_hoi"],
                "muc_do": "VD" if sp["loai_cau_hoi"] == "ESSAY_CODE" else "TH",
                "chu_de_chi_tiet": f"Chuẩn đối chứng ngoài {sp['bai_hoc']} ({sp['loai_cau_hoi']})",
            }
            for sp in specs
        ]
    except Exception:
        return list(BENCHMARK_TASKS_12)


# ==============================================================================
# KIỂM ĐỊNH THỐNG KÊ SUY DIỄN PHI THAM SỐ CÓ BẮT CẶP (COCHRAN'S Q, MCNEMAR, FRIEDMAN, WILCOXON + HOLM-BONFERRONI)
# ==============================================================================

def _chi2_sf(x: float, df: int) -> float:
    """Hàm sống sót phân phối Chi-bình phương P(X >= x) thuần thư viện chuẩn Python math (độ chính xác < 1e-12)."""
    if x <= 0.0 or df <= 0:
        return 1.0
    a = 0.5 * float(df)
    z = 0.5 * float(x)
    log_pref = -z + a * math.log(z) - math.lgamma(a)
    if z < a + 1.0:
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(200):
            ap += 1.0
            term *= z / ap
            total += term
            if abs(term) < abs(total) * 1e-14:
                break
        p_lower = math.exp(log_pref) * total
        return max(0.0, min(1.0, 1.0 - p_lower))

    tiny = 1e-30
    b = z + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / max(tiny, b)
    h = d
    for i in range(1, 200):
        an = -float(i) * (float(i) - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return max(0.0, min(1.0, math.exp(log_pref) * h))


def _percentile_sorted(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def compute_descriptive_stats(values: list[float]) -> dict[str, float]:
    """Tính đầy đủ Mean, SD, Median, Q25, Q75 và IQR theo chuẩn báo cáo thực nghiệm Mẫu 2 §5.3."""
    n = len(values)
    if n == 0:
        return {"n": 0, "mean": 0.0, "sd": 0.0, "median": 0.0, "q25": 0.0, "q75": 0.0, "iqr": 0.0}
    s_vals = sorted(float(v) for v in values)
    mean_v = sum(s_vals) / n
    var_v = sum((v - mean_v) ** 2 for v in s_vals) / max(1, n - 1) if n > 1 else 0.0
    q25 = _percentile_sorted(s_vals, 0.25)
    med = _percentile_sorted(s_vals, 0.50)
    q75 = _percentile_sorted(s_vals, 0.75)
    return {
        "n": n,
        "mean": round(mean_v, 4),
        "sd": round(math.sqrt(var_v), 4),
        "median": round(med, 4),
        "q25": round(q25, 4),
        "q75": round(q75, 4),
        "iqr": round(q75 - q25, 4),
    }


def holm_bonferroni_adjust(p_values: list[float]) -> list[float]:
    """Hiệu chỉnh đa so sánh Step-down Holm-Bonferroni kiểm soát FWER (Holm, 1979)."""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(float(p) for p in p_values), key=lambda x: x[1])
    adjusted = [0.0] * m
    running_max = 0.0
    for rank_idx, (orig_idx, p_val) in enumerate(indexed):
        cand = min(1.0, max(0.0, p_val) * float(m - rank_idx))
        running_max = max(running_max, cand)
        adjusted[orig_idx] = round(running_max, 6)
    return adjusted


def cochrans_q_test(binary_matrix: list[list[int]]) -> dict[str, Any]:
    """Kiểm định Cochran's Q (1950) cho biến nhị phân bắt cặp trên k >= 2 cấu hình."""
    n = len(binary_matrix)
    k = len(binary_matrix[0]) if n > 0 else 0
    if n == 0 or k < 2:
        return {"test": "Cochran_Q", "n_tasks": n, "df": max(0, k - 1), "q_stat": 0.0, "p_value": 1.0}
    col_sums = [sum(1 if row[j] else 0 for row in binary_matrix) for j in range(k)]
    row_sums = [sum(1 if x else 0 for x in row) for row in binary_matrix]
    total_t = sum(col_sums)
    denom = k * sum(row_sums) - sum(r * r for r in row_sums)
    if denom <= 0:
        return {"test": "Cochran_Q", "n_tasks": n, "df": k - 1, "q_stat": 0.0, "p_value": 1.0}
    numer = (k - 1) * (k * sum(c * c for c in col_sums) - total_t * total_t)
    q_stat = max(0.0, float(numer) / float(denom))
    return {
        "test": "Cochran_Q",
        "n_tasks": n,
        "df": k - 1,
        "q_stat": round(q_stat, 4),
        "p_value": round(_chi2_sf(q_stat, k - 1), 6),
    }


def mcnemar_exact_test(bits_a: list[int], bits_b: list[int]) -> dict[str, Any]:
    """Kiểm định McNemar chính xác phân phối nhị thức hai phía (Exact Binomial McNemar Test)."""
    n = min(len(bits_a), len(bits_b))
    b_10 = sum(1 for i in range(n) if bool(bits_a[i]) and not bool(bits_b[i]))
    c_01 = sum(1 for i in range(n) if not bool(bits_a[i]) and bool(bits_b[i]))
    n_disc = b_10 + c_01
    if n_disc == 0:
        p_val = 1.0
    else:
        m_min = min(b_10, c_01)
        tail = sum(math.comb(n_disc, j) for j in range(m_min + 1)) * (0.5 ** n_disc)
        p_val = min(1.0, 2.0 * tail)
    return {
        "test": "McNemar_Exact",
        "n_pairs": n,
        "b_only_first": b_10,
        "c_only_second": c_01,
        "discordant_pairs": n_disc,
        "p_value": round(p_val, 6),
    }


def _average_ranks_with_ties(vals: list[float]) -> tuple[list[float], list[int]]:
    k = len(vals)
    order = sorted(range(k), key=lambda idx: vals[idx])
    ranks = [0.0] * k
    tie_sizes: list[int] = []
    pos = 0
    while pos < k:
        end = pos + 1
        while end < k and abs(vals[order[end]] - vals[order[pos]]) <= 1e-12:
            end += 1
        avg_rank = 0.5 * ((pos + 1) + end)
        for idx in range(pos, end):
            ranks[order[idx]] = avg_rank
        if end - pos > 1:
            tie_sizes.append(end - pos)
        pos = end
    return ranks, tie_sizes


def friedman_chisquare_test(score_matrix: list[list[float]]) -> dict[str, Any]:
    """Kiểm định phi tham số Friedman (1937) có hiệu chỉnh đồng hạng + hệ số hiệu ứng Kendall's W."""
    n = len(score_matrix)
    k = len(score_matrix[0]) if n > 0 else 0
    if n == 0 or k < 2:
        return {"test": "Friedman", "n_tasks": n, "df": max(0, k - 1), "chi2_stat": 0.0, "kendalls_w": 0.0, "p_value": 1.0}
    col_rank_sums = [0.0] * k
    tie_term = 0.0
    for row in score_matrix:
        r_row, ties = _average_ranks_with_ties([float(v) for v in row])
        for j in range(k):
            col_rank_sums[j] += r_row[j]
        for t_sz in ties:
            tie_term += float(t_sz ** 3 - t_sz)
    chi2_raw = (12.0 / (n * k * (k + 1.0))) * sum(r * r for r in col_rank_sums) - 3.0 * n * (k + 1.0)
    c_tie = 1.0 - (tie_term / (n * k * (k * k - 1.0)))
    if c_tie <= 1e-12:
        return {"test": "Friedman", "n_tasks": n, "df": k - 1, "chi2_stat": 0.0, "kendalls_w": 0.0, "p_value": 1.0}
    chi2_stat = max(0.0, chi2_raw / c_tie)
    kendalls_w = min(1.0, chi2_stat / max(1e-9, float(n * (k - 1))))
    return {
        "test": "Friedman",
        "n_tasks": n,
        "df": k - 1,
        "chi2_stat": round(chi2_stat, 4),
        "kendalls_w": round(kendalls_w, 4),
        "p_value": round(_chi2_sf(chi2_stat, k - 1), 6),
    }


def wilcoxon_signed_rank_test(x: list[float], y: list[float]) -> dict[str, Any]:
    """Kiểm định Wilcoxon hạng có dấu bắt cặp (tính tổ hợp chính xác 2^n cho n <= 18, xấp xỉ chuẩn hiệu chỉnh đồng hạng cho n > 18)."""
    n_total = min(len(x), len(y))
    diffs = [float(y[i]) - float(x[i]) for i in range(n_total) if abs(float(y[i]) - float(x[i])) > 1e-12]
    n_nz = len(diffs)
    if n_nz == 0:
        return {
            "test": "Wilcoxon_Signed_Rank",
            "n_pairs": n_total,
            "n_nonzero": 0,
            "w_plus": 0.0,
            "w_minus": 0.0,
            "w_stat": 0.0,
            "z_stat": 0.0,
            "r_effect_size": 0.0,
            "p_value": 1.0,
        }
    abs_ranks, ties = _average_ranks_with_ties([abs(d) for d in diffs])
    w_plus = sum(abs_ranks[i] for i in range(n_nz) if diffs[i] > 0)
    w_minus = sum(abs_ranks[i] for i in range(n_nz) if diffs[i] < 0)
    w_stat = min(w_plus, w_minus)
    mean_w = n_nz * (n_nz + 1.0) / 4.0
    tie_corr = sum(float(t ** 3 - t) for t in ties)
    var_w = (n_nz * (n_nz + 1.0) * (2.0 * n_nz + 1.0) - 0.5 * tie_corr) / 24.0
    sd_w = math.sqrt(max(1e-12, var_w))
    z_stat = (w_plus - mean_w) / sd_w
    r_eff = min(1.0, abs(z_stat) / math.sqrt(max(1, n_total)))

    if n_nz <= 18:
        total_rank = n_nz * (n_nz + 1.0) / 2.0
        extreme = 0
        total_masks = 1 << n_nz
        for mask in range(total_masks):
            s_pos = 0.0
            for bit_i in range(n_nz):
                if mask & (1 << bit_i):
                    s_pos += abs_ranks[bit_i]
            if min(s_pos, total_rank - s_pos) <= w_stat + 1e-9:
                extreme += 1
        p_val = min(1.0, float(extreme) / float(total_masks))
    else:
        z_cc = max(0.0, abs(w_stat - mean_w) - 0.5) / sd_w
        p_val = min(1.0, math.erfc(z_cc / math.sqrt(2.0)))

    return {
        "test": "Wilcoxon_Signed_Rank",
        "n_pairs": n_total,
        "n_nonzero": n_nz,
        "w_plus": round(w_plus, 4),
        "w_minus": round(w_minus, 4),
        "w_stat": round(w_stat, 4),
        "z_stat": round(z_stat, 4),
        "r_effect_size": round(r_eff, 4),
        "p_value": round(p_val, 6),
    }


def compute_ablation_statistical_tests(rows: list[dict], config_names: list[str] | None = None) -> dict[str, Any]:
    """Tổng hợp kiểm định Omnibus (Cochran's Q, Friedman) & Hậu kiểm bắt cặp (McNemar, Wilcoxon + Holm-Bonferroni)."""
    cfgs = list(config_names or CONFIG_NAMES)
    task_ids = sorted({str(r["Task_ID"]) for r in rows if r.get("Task_ID")})
    by_task_cfg: dict[tuple[str, str], dict] = {
        (str(r["Task_ID"]), str(r["Config"])): r for r in rows if r.get("Task_ID") and r.get("Config")
    }
    complete_tasks = [tid for tid in task_ids if all((tid, c) in by_task_cfg for c in cfgs)]
    if not complete_tasks or len(cfgs) < 2:
        return {"n_complete_tasks": 0, "omnibus": {}, "pairwise_vs_target": []}

    ext_mat = [[1 if by_task_cfg[(tid, c)].get("External_Oracle_Pass") else 0 for c in cfgs] for tid in complete_tasks]
    rule_mat = [[1 if by_task_cfg[(tid, c)].get("Rule_Pass") else 0 for c in cfgs] for tid in complete_tasks]
    fuzzy_mat = [[float(by_task_cfg[(tid, c)].get("Fuzzy_Score", 0.0)) for c in cfgs] for tid in complete_tasks]
    lat_mat = [[float(by_task_cfg[(tid, c)].get("Latency_Sec", 0.0)) for c in cfgs] for tid in complete_tasks]

    target_cfg = cfgs[-1]
    target_idx = len(cfgs) - 1
    pairwise: list[dict[str, Any]] = []
    mcnemar_ps: list[float] = []
    wilcoxon_ps: list[float] = []

    for j in range(len(cfgs) - 1):
        base_cfg = cfgs[j]
        mc = mcnemar_exact_test([row[j] for row in ext_mat], [row[target_idx] for row in ext_mat])
        wx = wilcoxon_signed_rank_test([row[j] for row in fuzzy_mat], [row[target_idx] for row in fuzzy_mat])
        mcnemar_ps.append(mc["p_value"])
        wilcoxon_ps.append(wx["p_value"])
        pairwise.append({
            "baseline_config": base_cfg,
            "target_config": target_cfg,
            "mcnemar_external_oracle": mc,
            "wilcoxon_fuzzy_score": wx,
        })

    mc_holm = holm_bonferroni_adjust(mcnemar_ps)
    wx_holm = holm_bonferroni_adjust(wilcoxon_ps)
    for idx, item in enumerate(pairwise):
        item["mcnemar_external_oracle"]["p_holm"] = mc_holm[idx]
        item["wilcoxon_fuzzy_score"]["p_holm"] = wx_holm[idx]

    # Hậu kiểm từng bước tách biến độc lập cho RQ1, RQ2, RQ3 & Neuro-Symbolic (Holm-Bonferroni)
    cfg_to_idx = {c: i for i, c in enumerate(cfgs)}
    candidate_rq_specs = [
        ("RQ1_NaiveRAG_vs_LLMOnly", "Config_1_LLM_Only", "Config_2_Naive_RAG"),
        ("RQ1_LessonLockedRAG_vs_NaiveRAG", "Config_2_Naive_RAG", "Config_3_RAG_Glossary"),
        ("RQ2_SelfCritique_vs_SinglePass", "Config_3_RAG_Glossary", "Config_4_Full_Agentic_RAG"),
        ("RQ3_GroundedGlossary_vs_NoGlossary", "Config_3B_Agentic_NoGlossary", "Config_4_Full_Agentic_RAG"),
        ("NeuroSymbolic_vs_FullAgenticRAG", "Config_4_Full_Agentic_RAG", "Config_5_NeuroSymbolic_v3"),
    ]
    rq_pairs: list[dict[str, Any]] = []
    rq_mc_ps: list[float] = []
    rq_wx_ps: list[float] = []
    for rq_tag, c_a, c_b in candidate_rq_specs:
        if c_a in cfg_to_idx and c_b in cfg_to_idx:
            ia, ib = cfg_to_idx[c_a], cfg_to_idx[c_b]
            mc_rq = mcnemar_exact_test([row[ia] for row in ext_mat], [row[ib] for row in ext_mat])
            wx_rq = wilcoxon_signed_rank_test([row[ia] for row in fuzzy_mat], [row[ib] for row in fuzzy_mat])
            rq_mc_ps.append(mc_rq["p_value"])
            rq_wx_ps.append(wx_rq["p_value"])
            rq_pairs.append({
                "rq_id": rq_tag,
                "baseline_config": c_a,
                "treatment_config": c_b,
                "mcnemar_external_oracle": mc_rq,
                "wilcoxon_fuzzy_score": wx_rq,
            })
    rq_mc_holm = holm_bonferroni_adjust(rq_mc_ps)
    rq_wx_holm = holm_bonferroni_adjust(rq_wx_ps)
    for idx, item in enumerate(rq_pairs):
        item["mcnemar_external_oracle"]["p_holm"] = rq_mc_holm[idx]
        item["wilcoxon_fuzzy_score"]["p_holm"] = rq_wx_holm[idx]

    return {
        "n_complete_tasks": len(complete_tasks),
        "configs": cfgs,
        "omnibus": {
            "external_oracle_cochran_q": cochrans_q_test(ext_mat),
            "rule_pass_cochran_q": cochrans_q_test(rule_mat),
            "fuzzy_score_friedman": friedman_chisquare_test(fuzzy_mat),
            "latency_sec_friedman": friedman_chisquare_test(lat_mat),
        },
        "pairwise_vs_target": pairwise,
        "rq_hypothesis_pairs": rq_pairs,
    }


# ==============================================================================
# TỔNG HỢP THỐNG KÊ, XUẤT CSV SPSS (.CSV), EXCEL (.XLSX) VÀ VẼ BIỂU ĐỒ (.PNG)
# ==============================================================================

def _compute_summary(rows: list[dict]) -> list[dict]:
    summary = []
    for cfg in CONFIG_NAMES:
        sub = [r for r in rows if r["Config"] == cfg]
        n = len(sub) or 1
        rule_rate = round(100.0 * sum(1 for r in sub if r["Rule_Pass"]) / n, 1)
        dat_rate = round(100.0 * sum(1 for r in sub if r["Xep_Loai"] == "ĐẠT") / n, 1)
        ext_rate = round(100.0 * sum(1 for r in sub if r.get("External_Oracle_Pass")) / n, 1)
        sb_rate = round(100.0 * sum(1 for r in sub if r["Sandbox_Verified"]) / n, 1)
        fuzzy_stats = compute_descriptive_stats([float(r["Fuzzy_Score"]) for r in sub])
        lat_stats = compute_descriptive_stats([float(r["Latency_Sec"]) for r in sub])
        avg_sgk = round(sum(r["SGK_Grounding"] for r in sub) / n, 3)
        avg_cog = round(sum(r["Cognitive_Score"] for r in sub) / n, 3)
        avg_dis = round(sum(r["Distractor_Score"] for r in sub) / n, 3)
        avg_retry = round(sum(r["Retry_Count"] for r in sub) / n, 2)
        summary.append({
            "Config": cfg,
            "So_Cau": len(sub),
            "External_Oracle_Pass_%": ext_rate,
            "Rule_Pass_Rate_%": rule_rate,
            "Dat_Rate_%": dat_rate,
            "Sandbox_Verified_%": sb_rate,
            "Avg_Fuzzy_Score": round(fuzzy_stats["mean"], 3),
            "SD_Fuzzy_Score": round(fuzzy_stats["sd"], 3),
            "Median_Fuzzy_Score": round(fuzzy_stats["median"], 3),
            "IQR_Fuzzy_Score": round(fuzzy_stats["iqr"], 3),
            "Avg_SGK_Grounding": avg_sgk,
            "Avg_Cognitive": avg_cog,
            "Avg_Distractor": avg_dis,
            "Avg_Retries": avg_retry,
            "Avg_Latency_Sec": round(lat_stats["mean"], 2),
            "SD_Latency_Sec": round(lat_stats["sd"], 2),
            "Median_Latency_Sec": round(lat_stats["median"], 2),
            "IQR_Latency_Sec": round(lat_stats["iqr"], 2),
        })
    return summary


def export_spss_csv(rows: list[dict]) -> None:
    """Xuất bảng CSV sạch chuẩn SPSS có tách bạch cột `inference_provider` (`NCKH-08`)."""
    if not rows:
        return
    os.makedirs(EXP_DIR, exist_ok=True)
    cols = [
        "Task_ID",
        "Config",
        "Bai_Hoc",
        "Loai_Cau_Hoi",
        "Muc_Do",
        "External_Oracle_Pass",
        "Rule_Pass",
        "Sandbox_Verified",
        "Fuzzy_Score",
        "Xep_Loai",
        "SGK_Grounding",
        "Cognitive_Score",
        "Distractor_Score",
        "Retry_Count",
        "Prompt_Tokens",
        "Latency_Sec",
        "inference_provider",
        "Ghi_Chu",
    ]
    with open(CSV_SPSS_OUT, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols)
        writer.writeheader()
        for r in rows:
            writer.writerow({c: r.get(c, "") for c in cols})
    print(f"📄 Đã xuất bảng SPSS CSV (có cột inference_provider) tại: {CSV_SPSS_OUT}", flush=True)


def export_excel(rows: list[dict], summary: list[dict]) -> None:
    if not _HAS_OPENPYXL:
        print("⚠️ Môi trường chưa cài openpyxl -> bỏ qua xuất .xlsx (đã xuất đủ CSV SPSS & JSON).", flush=True)
        return
    os.makedirs(EXP_DIR, exist_ok=True)
    wb = openpyxl.Workbook()

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    bold_font = Font(bold=True)

    def _style_sheet(ws):
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for col in ws.columns:
            max_len = max(len(str(c.value or "")) for c in col)
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(46, max(13, max_len + 3))

    # Sheet 1: Bảng tổng hợp 5 cấu hình
    ws1 = wb.active
    ws1.title = f"Tong_Hop_{len(CONFIG_NAMES)}_Cau_Hinh"
    s_cols = list(summary[0].keys())
    ws1.append(s_cols)
    for row in summary:
        ws1.append([row[c] for c in s_cols])
    for cell in ws1[ws1.max_row]:
        cell.font = bold_font
    _style_sheet(ws1)

    # Sheet 2: Chi tiết từng câu
    ws2 = wb.create_sheet("Chi_Tiet_Tung_Cau")
    d_cols = [
        "Task_ID", "Config", "Bai_Hoc", "Loai_Cau_Hoi", "Muc_Do",
        "External_Oracle_Pass", "Rule_Pass", "Sandbox_Verified", "Fuzzy_Score", "Xep_Loai",
        "SGK_Grounding", "Cognitive_Score", "Distractor_Score",
        "Retry_Count", "Prompt_Tokens", "Latency_Sec", "inference_provider", "Ghi_Chu",
    ]
    ws2.append(d_cols)
    for r in rows:
        ws2.append([r.get(c, "") for c in d_cols])
    _style_sheet(ws2)

    # Sheet 3: So sánh theo 4 dạng câu hỏi
    ws3 = wb.create_sheet("Theo_Dang_Cau_Hoi")
    ws3.append(["Loai_Cau_Hoi"] + [f"{c}_AvgFuzzy" for c in CONFIG_NAMES] + [f"{c}_Dat%" for c in CONFIG_NAMES])
    for loai in ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE"):
        line = [loai]
        for cfg in CONFIG_NAMES:
            sub = [r for r in rows if r["Loai_Cau_Hoi"] == loai and r["Config"] == cfg]
            line.append(round(sum(r["Fuzzy_Score"] for r in sub) / max(len(sub), 1), 3))
        for cfg in CONFIG_NAMES:
            sub = [r for r in rows if r["Loai_Cau_Hoi"] == loai and r["Config"] == cfg]
            line.append(round(100.0 * sum(1 for r in sub if r["Xep_Loai"] == "ĐẠT") / max(len(sub), 1), 1))
        ws3.append(line)
    _style_sheet(ws3)

    # Sheet 4: Kiểm định thống kê suy diễn (Cochran's Q, McNemar, Friedman, Wilcoxon + Holm-Bonferroni)
    stat_report = compute_ablation_statistical_tests(rows)
    ws4 = wb.create_sheet("Kiem_Dinh_Thong_Ke")
    ws4.append(["Nhom_Kiem_Dinh", "Chi_Tieu_Hoac_Cap_Doi_Sanh", "Ten_Test", "Thong_Ke", "Bac_Tu_Do_Hoac_N", "He_So_Hieu_Ung", "p_value", "p_Holm_Bonferroni"])
    omn = stat_report.get("omnibus") or {}
    if omn:
        cq_ext = omn.get("external_oracle_cochran_q", {})
        ws4.append(["Omnibus", "External_Oracle_Pass", "Cochran's Q", cq_ext.get("q_stat", 0.0), cq_ext.get("df", 0), "", cq_ext.get("p_value", 1.0), ""])
        cq_rule = omn.get("rule_pass_cochran_q", {})
        ws4.append(["Omnibus", "Rule_Pass", "Cochran's Q", cq_rule.get("q_stat", 0.0), cq_rule.get("df", 0), "", cq_rule.get("p_value", 1.0), ""])
        fr_fuz = omn.get("fuzzy_score_friedman", {})
        ws4.append(["Omnibus", "Fuzzy_Score", "Friedman", fr_fuz.get("chi2_stat", 0.0), fr_fuz.get("df", 0), f"W={fr_fuz.get('kendalls_w', 0.0)}", fr_fuz.get("p_value", 1.0), ""])
        fr_lat = omn.get("latency_sec_friedman", {})
        ws4.append(["Omnibus", "Latency_Sec", "Friedman", fr_lat.get("chi2_stat", 0.0), fr_lat.get("df", 0), f"W={fr_lat.get('kendalls_w', 0.0)}", fr_lat.get("p_value", 1.0), ""])
    for pw in stat_report.get("pairwise_vs_target", []):
        pair_lbl = f"{pw['baseline_config']} vs {pw['target_config']}"
        mc = pw["mcnemar_external_oracle"]
        wx = pw["wilcoxon_fuzzy_score"]
        ws4.append(["Post-hoc (Binary)", f"{pair_lbl} (ExtOracle)", "Exact McNemar", f"b={mc['b_only_first']}, c={mc['c_only_second']}", mc["n_pairs"], "", mc["p_value"], mc.get("p_holm", mc["p_value"])])
        ws4.append(["Post-hoc (Continuous)", f"{pair_lbl} (Fuzzy)", "Wilcoxon Signed-Rank", wx["w_stat"], wx["n_nonzero"], f"r={wx['r_effect_size']}", wx["p_value"], wx.get("p_holm", wx["p_value"])])
    for rq in stat_report.get("rq_hypothesis_pairs", []):
        rq_lbl = f"[{rq['rq_id']}] {rq['baseline_config']} vs {rq['treatment_config']}"
        mc = rq["mcnemar_external_oracle"]
        wx = rq["wilcoxon_fuzzy_score"]
        ws4.append(["RQ Stepwise (Binary)", f"{rq_lbl} (ExtOracle)", "Exact McNemar", f"b={mc['b_only_first']}, c={mc['c_only_second']}", mc["n_pairs"], "", mc["p_value"], mc.get("p_holm", mc["p_value"])])
        ws4.append(["RQ Stepwise (Continuous)", f"{rq_lbl} (Fuzzy)", "Wilcoxon Signed-Rank", wx["w_stat"], wx["n_nonzero"], f"r={wx['r_effect_size']}", wx["p_value"], wx.get("p_holm", wx["p_value"])])
    _style_sheet(ws4)

    try:
        wb.save(XLSX_OUT)
        print(f"\n📊 Đã xuất bảng thực nghiệm Excel tại: {XLSX_OUT}", flush=True)
    except PermissionError:
        alt_xlsx = os.path.join(EXP_DIR, f"ablation_results_{datetime.now().strftime('%H%M%S')}.xlsx")
        wb.save(alt_xlsx)
        print(f"\n⚠️ ablation_results.xlsx đang bị mở bởi Excel -> đã lưu bản mới tại: {alt_xlsx}", flush=True)


def export_charts(rows: list[dict], summary: list[dict]) -> None:
    if not _HAS_MATPLOTLIB:
        print("⚠️ Môi trường chưa cài matplotlib/numpy -> bỏ qua xuất biểu đồ .png.", flush=True)
        return
    os.makedirs(EXP_DIR, exist_ok=True)
    label_map = {
        "Config_1_LLM_Only": "C1: LLM\nOnly",
        "Config_2_Naive_RAG": "C2: Naive\nRAG",
        "Config_3_RAG_Glossary": "C3: RAG +\nGlossary",
        "Config_3B_Agentic_NoGlossary": "C3B: Agentic\nNo-Glossary",
        "Config_4_Full_Agentic_RAG": "C4: Full\nAgentic RAG",
        "Config_5_NeuroSymbolic_v3": "C5: Neuro-Sym\nv3.0",
    }
    short_labels = [label_map.get(c, c) for c in CONFIG_NAMES]
    x = np.arange(len(CONFIG_NAMES))

    rule_rates = [s["Rule_Pass_Rate_%"] for s in summary]
    dat_rates = [s["Dat_Rate_%"] for s in summary]
    avg_fuzzy = [s["Avg_Fuzzy_Score"] for s in summary]
    avg_sgk = [s["Avg_SGK_Grounding"] for s in summary]
    avg_lat = [s["Avg_Latency_Sec"] for s in summary]

    fig, axes = plt.subplots(1, 3, figsize=(16, 5.2), dpi=220)
    fig.suptitle(
        "Thực Nghiệm Đối Sánh 5 Cấu Hình Sinh Đề Tin Học 10 (Chủ đề F – Llama 3.2 3B)",
        fontsize=13,
        fontweight="bold",
        y=0.98,
    )

    # Panel 1: Tỉ lệ đạt Tầng 1 (Hard Gate) và ĐẠT chuẩn (>= 0.75)
    w = 0.35
    b1 = axes[0].bar(x - w / 2, rule_rates, w, label="Đạt Tầng 1 (Hard Gate %)", color="#4C78A8")
    b2 = axes[0].bar(x + w / 2, dat_rates, w, label="Đạt chuẩn Tầng 2 (>=0.75 %)", color="#54A24B")
    axes[0].set_title("Tỉ lệ Đạt Chuẩn Kiểm Định (%)")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels(short_labels, fontsize=9)
    axes[0].set_ylim(0, 115)
    axes[0].set_ylabel("Phần trăm (%)")
    axes[0].legend(fontsize=8.5, loc="upper left")
    axes[0].grid(axis="y", linestyle="--", alpha=0.35)
    for bar in list(b1) + list(b2):
        h = bar.get_height()
        axes[0].text(bar.get_x() + bar.get_width() / 2, h + 2, f"{h:.0f}%", ha="center", va="bottom", fontsize=8)

    # Panel 2: Điểm trung bình Logic mờ & Bám nguồn SGK
    b3 = axes[1].bar(x - w / 2, avg_fuzzy, w, label="Điểm Logic mờ TB (0–1)", color="#F58518")
    b4 = axes[1].bar(x + w / 2, avg_sgk, w, label="Độ bám nguồn SGK TB (0–1)", color="#72B7B2")
    axes[1].axhline(0.75, color="red", linestyle="--", linewidth=1.1, label="Ngưỡng ĐẠT (0.75)")
    axes[1].set_title("Chất Lượng Câu Hỏi & Bám Nguồn SGK")
    axes[1].set_xticks(x)
    axes[1].set_xticklabels(short_labels, fontsize=9)
    axes[1].set_ylim(0, 1.15)
    axes[1].set_ylabel("Điểm (0.0 – 1.0)")
    axes[1].legend(fontsize=8.5, loc="upper left")
    axes[1].grid(axis="y", linestyle="--", alpha=0.35)
    for bar in list(b3) + list(b4):
        h = bar.get_height()
        axes[1].text(bar.get_x() + bar.get_width() / 2, h + 0.02, f"{h:.2f}", ha="center", va="bottom", fontsize=8)

    # Panel 3: Thời gian xử lý trung bình (Latency) theo cấu hình
    colors_lat = ["#9D755D", "#BAB0AC", "#B279A2", "#F28E2B", "#E45756", "#2E7D32"][: len(CONFIG_NAMES)]
    b5 = axes[2].bar(x, avg_lat, width=0.5, color=colors_lat)
    axes[2].set_title("Độ Trễ Trung Bình / Câu (giây)")
    axes[2].set_xticks(x)
    axes[2].set_xticklabels(short_labels, fontsize=9)
    axes[2].set_ylim(0, max(avg_lat + [5]) * 1.25)
    axes[2].set_ylabel("Giây (s)")
    axes[2].grid(axis="y", linestyle="--", alpha=0.35)
    for bar, s in zip(b5, summary):
        h = bar.get_height()
        axes[2].text(
            bar.get_x() + bar.get_width() / 2,
            h + max(avg_lat + [1]) * 0.03,
            f"{h:.1f}s\n({s['Avg_Retries']:.1f} retry)",
            ha="center",
            va="bottom",
            fontsize=8,
        )

    plt.tight_layout(rect=[0, 0, 1, 0.93])
    plt.savefig(CHART_OUT, dpi=220)
    plt.close(fig)
    print(f"📈 Đã xuất biểu đồ đối sánh tại: {CHART_OUT}", flush=True)


def print_summary_table(summary: list[dict]) -> None:
    n_cfg = len(CONFIG_NAMES)
    print("\n" + "=" * 126, flush=True)
    print(f"BẢNG KẾT QUẢ THỰC NGHIỆM ĐỐI SÁNH {n_cfg} CẤU HÌNH (ABLATION STUDY - CHỦ ĐỀ F TIN HỌC 10)", flush=True)
    print("=" * 126, flush=True)
    header = (
        f"{'Cấu hình':<26} | {'N':>2} | {'ExtOracle':>9} | {'Rule Pass':>9} | {'ĐẠT>=0.75':>9} | "
        f"{'Sandbox':>7} | {'Fuzzy TB':>8} | {'SGK TB':>6} | {'Retries':>7} | {'Latency':>8}"
    )
    print(header, flush=True)
    print("-" * 126, flush=True)
    for s in summary:
        print(
            f"{s['Config']:<26} | {s['So_Cau']:>2} | {s['External_Oracle_Pass_%']:>8.1f}% | {s['Rule_Pass_Rate_%']:>8.1f}% | "
            f"{s['Dat_Rate_%']:>8.1f}% | {s['Sandbox_Verified_%']:>6.1f}% | "
            f"{s['Avg_Fuzzy_Score']:>8.3f} | {s['Avg_SGK_Grounding']:>6.3f} | "
            f"{s['Avg_Retries']:>7.2f} | {s['Avg_Latency_Sec']:>7.2f}s",
            flush=True,
        )
    print("=" * 126, flush=True)


def run_ablation(quick: bool = False, gold_standard_24: bool = False) -> None:
    if gold_standard_24:
        tasks = _build_gold_standard_24_tasks()
    else:
        tasks = [t for t in BENCHMARK_TASKS_12 if t["id"] in QUICK_TASK_IDS] if quick else BENCHMARK_TASKS_12
    n_cfg = len(CONFIG_NAMES)
    tag = "GOLD-24" if gold_standard_24 else ("NHANH" if quick else "ĐẦY ĐỦ")
    mode_lbl = f"{tag} ({len(tasks)} câu x {n_cfg} cấu hình = {len(tasks) * n_cfg} lượt)"
    print(f"=== BẮT ĐẦU THỰC NGHIỆM ĐỐI SÁNH {n_cfg} CẤU HÌNH - CHẾ ĐỘ {mode_lbl} ===", flush=True)
    t_start = time.time()

    # PHA 1: Tiền truy xuất toàn bộ Evidence Package & Naive RAG trước (tránh tráo model nomic <-> llama3.2 trên 4GB VRAM)
    print("\n[PHA 1] Tiền truy xuất dữ liệu ChromaDB (nomic-embed-text) cho tất cả tác vụ...", flush=True)
    db = _get_vector_db()
    cached_eval_ev: dict[str, dict] = {}
    cached_no_glossary_ev: dict[str, dict] = {}
    cached_naive_ctx: dict[str, str] = {}

    for task in tasks:
        tid = task["id"]
        cached_eval_ev[tid] = retrieve_evidence_package(
            bai_hoc=task["bai_hoc"],
            loai_cau_hoi=task["loai_cau_hoi"],
            chu_de_chi_tiet=task["chu_de_chi_tiet"],
            muc_do=task["muc_do"],
            max_context_tokens=950,
            use_glossary=True,
        )
        cached_no_glossary_ev[tid] = retrieve_evidence_package(
            bai_hoc=task["bai_hoc"],
            loai_cau_hoi=task["loai_cau_hoi"],
            chu_de_chi_tiet=task["chu_de_chi_tiet"],
            muc_do=task["muc_do"],
            max_context_tokens=950,
            use_glossary=False,
        )
        # Naive RAG: truy xuất top-3 toàn DB không khóa bài học
        if db is not None:
            try:
                with reentrant_vram_guard():
                    naive_docs = db.similarity_search(f"{task['bai_hoc']} {task['chu_de_chi_tiet']}", k=3)
                cached_naive_ctx[tid] = "\n---\n".join(d.page_content[:420].strip() for d in naive_docs)
            except Exception:
                fb_chunks = _query_chroma_sqlite_readonly("SGK_Tin10_KNTT", task["bai_hoc"], task["chu_de_chi_tiet"], limit=3)
                cached_naive_ctx[tid] = "\n---\n".join(c["content"][:420].strip() for c in fb_chunks)
        else:
            fb_chunks = _query_chroma_sqlite_readonly("SGK_Tin10_KNTT", task["bai_hoc"], task["chu_de_chi_tiet"], limit=3)
            cached_naive_ctx[tid] = "\n---\n".join(c["content"][:420].strip() for c in fb_chunks)
    print(f"   ✅ Đã chuẩn bị xong ngữ cảnh cho {len(tasks)} tác vụ trong {time.time() - t_start:.1f}s.", flush=True)

    # Giải phóng hoàn toàn nomic-embed-text khỏi VRAM trước khi nạp llama3.2_tinhoc10 (tránh nghẽn 4GB VRAM)
    try:
        with reentrant_vram_guard():
            requests.post(
                f"{OLLAMA_BASE_URL}/api/embed",
                json={"model": "nomic-embed-text", "keep_alive": 0},
                timeout=(1.5, 10.0),
            )
        time.sleep(1.0)
        print("   🧹 Đã giải phóng VRAM của nomic-embed-text (keep_alive=0) trước khi chạy LLM.\n", flush=True)
    except Exception:
        pass

    # PHA 2: Chạy tuần tự 5 cấu hình trên từng tác vụ (chỉ giữ llama3.2_tinhoc10 trong VRAM)
    print(f"[PHA 2] Chạy tuần tự {len(CONFIG_NAMES)} cấu hình trên llama3.2_tinhoc10 (an toàn 4GB VRAM)...", flush=True)
    all_rows: list[dict] = []
    raw_dump: list[dict] = []

    for t_idx, task in enumerate(tasks, 1):
        tid = task["id"]
        ev = cached_eval_ev[tid]
        ev_no_glossary = cached_no_glossary_ev[tid]
        naive_ctx = cached_naive_ctx[tid]
        print(f"\n--- [{t_idx}/{len(tasks)}] {tid} | {task['bai_hoc']} | {task['loai_cau_hoi']} | {task['muc_do']} ---", flush=True)

        runners = [
            ("Config_1_LLM_Only", lambda: _run_config_1_llm_only(task, ev)),
            ("Config_2_Naive_RAG", lambda: _run_config_2_naive_rag(task, naive_ctx, ev)),
            ("Config_3_RAG_Glossary", lambda: _run_config_3_rag_glossary(task, ev)),
            ("Config_3B_Agentic_NoGlossary", lambda: _run_config_3b_agentic_no_glossary(task, ev_no_glossary, ev)),
            ("Config_4_Full_Agentic_RAG", lambda: _run_config_4_full_agentic(task, ev)),
            ("Config_5_NeuroSymbolic_v3", lambda: _run_config_5_neuro_symbolic_v3(task, ev)),
        ]

        for cfg_name, fn in runners:
            out = fn()
            val = out["validation"]
            ext_ok = _evaluate_independent_external_oracle(
                out.get("question_json", {}),
                task["loai_cau_hoi"],
                task["bai_hoc"],
                muc_do=task["muc_do"],
                blueprint_id=str(out.get("blueprint_id", "")),
            )
            t1_pass = bool(val.get("tier1", {}).get("passed", False))
            sb_ok = bool(val.get("sandbox_verified", False))
            fuzzy = float(val.get("diem_chat_luong", 0.0))
            xep_loai = val.get("xep_loai", "KHÔNG ĐẠT")
            t2_detail = (val.get("tier2") or {}).get("chi_tiet", {})
            sgk_s = float(t2_detail.get("bam_nguon_sgk", 0.0))
            cog_s = float(t2_detail.get("nhan_thuc_su_pham", 0.0))
            dis_s = float(t2_detail.get("chat_luong_nhieu", 0.0))
            note = "; ".join(val.get("tier1", {}).get("errors", []))[:180] if not t1_pass else xep_loai
            provider = str(out.get("inference_provider") or "local_ollama")

            row = {
                "Task_ID": tid,
                "Config": cfg_name,
                "Bai_Hoc": task["bai_hoc"],
                "Loai_Cau_Hoi": task["loai_cau_hoi"],
                "Muc_Do": task["muc_do"],
                "External_Oracle_Pass": ext_ok,
                "Rule_Pass": t1_pass,
                "Sandbox_Verified": sb_ok,
                "Fuzzy_Score": fuzzy,
                "Xep_Loai": xep_loai,
                "SGK_Grounding": sgk_s,
                "Cognitive_Score": cog_s,
                "Distractor_Score": dis_s,
                "Retry_Count": out["retry_count"],
                "Prompt_Tokens": out["prompt_tokens"],
                "Latency_Sec": out["latency_sec"],
                "inference_provider": provider,
                "Ghi_Chu": note,
            }
            all_rows.append(row)
            raw_dump.append({**row, "question_json": out["question_json"]})

            print(
                f"   • {cfg_name:<26}: ExtOracle={'PASS' if ext_ok else 'FAIL'} | "
                f"Rule={'PASS' if t1_pass else 'FAIL'} | "
                f"SB={'OK' if sb_ok else '--'} | Fuzzy={fuzzy:.3f} ({xep_loai:<9}) | "
                f"Provider={provider} | Retry={out['retry_count']} | {out['latency_sec']:>5.1f}s",
                flush=True,
            )

    summary = _compute_summary(all_rows)
    stat_report = compute_ablation_statistical_tests(all_rows)
    print_summary_table(summary)
    export_spss_csv(all_rows)
    export_excel(all_rows, summary)
    export_charts(all_rows, summary)

    with open(RAW_JSON_OUT, "w", encoding="utf-8") as f:
        json.dump(
            {
                "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "summary": summary,
                "statistical_tests": stat_report,
                "details": raw_dump,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )

    print(f"\n🎉 HOÀN TẤT TOÀN BỘ ABLATION STUDY trong {time.time() - t_start:.1f}s!", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Thực nghiệm đối sánh 5 cấu hình Agentic RAG & Neuro-Symbolic Tin học 10")
    parser.add_argument("--quick", action="store_true", help="Chạy thử nghiệm nhanh 4 câu mẫu (đủ 4 dạng)")
    parser.add_argument(
        "--gold-standard-24",
        action="store_true",
        help="Đánh giá trên bộ chuẩn đối chứng ngoài 24 mục phủ đủ 17 bài Chủ đề F (NCKH-07)",
    )
    args = parser.parse_args()
    run_ablation(quick=args.quick, gold_standard_24=args.gold_standard_24)

"""Hàng đợi sinh đề AI chạy nền (1 job/lần bảo vệ GPU 4GB VRAM, KHÔNG lưu API key xuống SQLite)."""

from __future__ import annotations

import json
import queue
import re
import secrets
import threading
from datetime import datetime
from typing import Any

from backend.core_adapter import (
    build_specs_from_preset,
    generate_exam_via_core,
)
from backend.database import SessionLocal
from backend.models import Exam, GenerationJob, Question, utcnow

_JOB_QUEUE: queue.Queue[int] = queue.Queue()
_RUNTIME_SECRETS: dict[int, dict[str, Any]] = {}
_SECRETS_LOCK = threading.Lock()
_WORKER_STARTED = False
_WORKER_LOCK = threading.Lock()


def _extract_code_and_stem(raw_stem: str) -> tuple[str, str]:
    """Tách khối code Python ```python ... ``` (nếu có) nhưng vẫn giữ đúng thứ tự văn bản khi có đoạn dẫn trước-sau."""
    text = str(raw_stem or "").strip()
    m = re.search(r"```(?:python|py)?\s*\n([\s\S]*?)```", text, flags=re.IGNORECASE)
    if m:
        code = m.group(1).strip()
        before = text[: m.start()].strip()
        after = text[m.end() :].strip()
        if before and after:
            stem = f"{before}\n[[CODE_BLOCK]]\n{after}"
        else:
            stem = f"{before}\n{after}".strip()
        return stem, code
    return text, ""


def _reconstruct_full_stem(stem_html: str, code_snippet: str) -> str:
    """Ghép lại đoạn văn bản + mã Python đúng vị trí gốc cho bản in A4 / Word .docx."""
    stem = str(stem_html or "").strip()
    code = str(code_snippet or "").strip()
    if "[[CODE_BLOCK]]" in stem:
        if code:
            return stem.replace("[[CODE_BLOCK]]", f"```python\n{code}\n```")
        return stem.replace("[[CODE_BLOCK]]", "").strip()
    if code:
        # Khử khoảng trống thừa nếu câu đã tách trước đó dạng "Cho đoạn ...:\n\nKết quả..."
        lines = [ln.strip() for ln in stem.splitlines() if ln.strip()]
        if len(lines) >= 2 and lines[0].endswith(":"):
            return f"{lines[0]}\n```python\n{code}\n```\n" + "\n".join(lines[1:])
        return f"{stem}\n```python\n{code}\n```".strip()
    return stem


def _normalize_nlc_codes_str(nlc_raw: Any) -> str:
    """Chuẩn hóa `chi_bao_NLc` từ `list[dict]` / `list[str]` / `str` về chuỗi mã ngăn cách bằng dấu phẩy."""
    if isinstance(nlc_raw, (list, tuple, set)):
        codes: list[str] = []
        for elem in nlc_raw:
            if isinstance(elem, dict):
                code = str(elem.get("ma") or elem.get("code") or "").strip().upper()
            else:
                code = str(elem or "").strip().upper()
            if code and code not in codes:
                codes.append(code)
        return ",".join(codes)
    return str(nlc_raw or "").strip()


def _format_oracle_tc_preview(
    tc_dict: dict[str, Any],
    grading_mode: str,
    entry_function: str,
) -> tuple[str, str]:
    """Tạo chuỗi mô tả đầu vào / đầu ra thân thiện cho test công khai hiển thị trong phòng thi."""
    if grading_mode == "function_call" and entry_function:
        args_repr = ", ".join(repr(a) for a in (tc_dict.get("call_args") or []))
        kwargs_repr = ", ".join(f"{k}={v!r}" for k, v in (tc_dict.get("call_kwargs") or {}).items())
        joined = ", ".join(p for p in (args_repr, kwargs_repr) if p)
        inp_str = f"{entry_function}({joined})"
        exp_str = repr(tc_dict.get("expected_return"))
        return inp_str, exp_str
    if grading_mode == "legacy_var_override" and tc_dict.get("var_overrides"):
        inp_str = ", ".join(f"{k} = {v!r}" for k, v in tc_dict["var_overrides"].items())
        exp_str = str(tc_dict.get("expected_stdout") or "")
        return inp_str, exp_str
    return str(tc_dict.get("stdin") or ""), str(tc_dict.get("expected_stdout") or "")


def _build_oracle_essay_code_bundle(
    item: dict[str, Any],
    q: dict[str, Any],
    nlc_str: str,
) -> tuple[str, list[str], list[dict[str, Any]], str] | None:
    """
    Gắn `PoolBuildOracle` (2 visible + >=4 hidden tests đã kiểm chứng chống hardcode)
    cho câu `ESSAY_CODE` TRƯỚC khi dựng `stem_html` và lưu vào bảng `questions`.
    """
    sample_code = str(q.get("dap_an_mau") or q.get("code_mau") or "").strip()
    if not sample_code:
        return None
    try:
        from student_module.config import load_config
        from student_module.data_access.pool_build_oracle import PoolBuildOracle
        from student_module.schemas.normalizer import SchemaNormalizer

        cfg = load_config()
        normalizer = SchemaNormalizer(cfg.ma_tran_path, cfg.glossary_path)
        oracle = PoolBuildOracle()
        bp_id = str(item.get("blueprint_id") or q.get("blueprint_id") or "").strip().upper()
        raw_pack = {
            "blueprint_id": bp_id,
            "bai_hoc": str(item.get("bai_hoc") or "Bài 26").strip(),
            "muc_do": str(item.get("muc_do") or "VD").strip().upper(),
            "loai_cau_hoi": "ESSAY_CODE",
            "chi_bao_NLc": [c.strip() for c in nlc_str.split(",") if c.strip()],
            "question_json": dict(q),
        }
        if oracle.supports_blueprint(bp_id):
            canonical = oracle.attach_tests_and_verify(raw_pack, normalizer)
        else:
            base_can = normalizer.normalize_item(raw_pack, usage_scope="PRACTICE")
            canonical = oracle.attach_tests_to_canonical(base_can, normalizer)
        if canonical is None:
            return None

        pub = canonical.public
        sec = canonical.secret
        th = str(pub.tinh_huong or "").strip()
        yc = str(pub.yeu_cau_hoc_sinh or "").strip()
        stem_built = f"{th}\n{yc}".strip() if th and yc else (th or yc)
        criteria_list = list(pub.public_rubric_summary) or [
            str(x) for x in (q.get("tieu_chi_cham_diem") or [])
        ]

        serialized_tcs: list[dict[str, Any]] = []
        for tc in list(pub.visible_tests) + list(sec.hidden_tests):
            tcd = tc.to_dict()
            tcd["grading_mode"] = pub.grading_mode
            tcd["entry_function"] = pub.entry_function
            tcd["input_var_names"] = list(pub.input_var_names)
            tcd["allowed_imports"] = list(pub.allowed_imports)
            tcd["allow_global"] = pub.allow_global
            tcd["allow_try_except"] = pub.allow_try_except
            tcd["ast_rubric_checks"] = dict(sec.ast_rubric_checks)
            tcd["blueprint_id"] = pub.blueprint_id
            tcd["bai_hoc"] = pub.bai_hoc
            if not tc.is_hidden:
                inp_prev, exp_prev = _format_oracle_tc_preview(
                    tcd, pub.grading_mode, pub.entry_function
                )
                tcd["input"] = inp_prev
                tcd["expected_output"] = exp_prev
            serialized_tcs.append(tcd)

        return stem_built, criteria_list, serialized_tcs, str(sec.dap_an_mau or "").strip()
    except Exception:
        return None


def core_item_to_question_fields(item: dict[str, Any], order_index: int) -> dict[str, Any]:
    """Chuyển đổi 1 câu hỏi chuẩn từ lõi AI sang định dạng cột bảng `questions`."""
    loai = str(item.get("loai_cau_hoi") or "MCQ").strip().upper()
    q = item.get("question_json") or {}
    points = float(
        item.get("diem_toi_da")
        or {"MCQ": 0.25, "TRUE_FALSE": 1.0, "SHORT_ANSWER": 0.5, "ESSAY_CODE": 1.0}.get(loai, 0.25)
    )
    nlc_raw = item.get("chi_bao_NLc") or []
    nlc_str = _normalize_nlc_codes_str(nlc_raw)
    rubric = item.get("rubric_9_criteria") or (item.get("validation_result") or {}).get("rubric_9_criteria") or {}
    sgk = str(q.get("trich_dan_sgk") or "").strip()

    stem_html = ""
    code_snippet = ""
    options: dict[str, Any] = {}
    correct_ans: dict[str, Any] = {}
    explanation = str(q.get("giai_thich") or "").strip()
    test_cases: list[dict[str, Any]] = []

    if loai == "MCQ":
        stem_html, code_snippet = _extract_code_and_stem(str(q.get("cau_hoi") or ""))
        options = {k: str(q.get(k, "")).strip() for k in ("A", "B", "C", "D")}
        correct_ans = {"answer": str(q.get("dap_an") or "A").strip().upper()}
    elif loai == "TRUE_FALSE":
        stem_html, code_snippet = _extract_code_and_stem(str(q.get("cau_hoi_chung") or ""))
        exp_lines: list[str] = []
        ans_map: dict[str, str] = {}
        for k in ("a", "b", "c", "d"):
            sub = q.get(k) if isinstance(q.get(k), dict) else {}
            options[k] = str(sub.get("menh_de") or "").strip()
            ans_map[k] = str(sub.get("dap_an") or "Đúng").strip()
            if sub.get("giai_thich"):
                exp_lines.append(f"{k}) {sub['giai_thich']}")
        correct_ans = ans_map
        if exp_lines and not explanation:
            explanation = "\n".join(exp_lines)
    elif loai == "SHORT_ANSWER":
        stem_html, code_snippet = _extract_code_and_stem(str(q.get("cau_hoi") or ""))
        correct_ans = {"answer": str(q.get("dap_an_ngan") or "").strip()}
    else:  # ESSAY_CODE
        th = str(q.get("tinh_huong") or "").strip()
        yc = str(q.get("yeu_cau_hoc_sinh") or "").strip()
        stem_html = f"{th}\n{yc}".strip() if th and yc else (th or yc)
        sample_code = str(q.get("dap_an_mau") or q.get("code_mau") or "").strip()
        code_snippet = ""
        criteria = q.get("tieu_chi_cham_diem") or []
        criteria_list = criteria if isinstance(criteria, list) else [str(criteria)]
        correct_ans = {"sample_code": sample_code}
        if not explanation and sample_code:
            explanation = f"Mã giải mẫu chuẩn Python 3:\n{sample_code}"

        oracle_bundle = _build_oracle_essay_code_bundle(item, q, nlc_str)
        if oracle_bundle is not None:
            stem_html, criteria_list, test_cases, norm_sample_code = oracle_bundle
            if norm_sample_code:
                sample_code = norm_sample_code
                correct_ans = {"sample_code": sample_code}
                if not str(q.get("giai_thich") or "").strip():
                    explanation = f"Mã giải mẫu chuẩn Python 3:\n{sample_code}"
        elif isinstance(item.get("test_cases") or q.get("test_cases"), list) and (
            item.get("test_cases") or q.get("test_cases")
        ):
            test_cases = list(item.get("test_cases") or q.get("test_cases"))
        elif sample_code and "input(" not in sample_code:
            from backend.code_grader import run_student_code_isolated

            run_check = run_student_code_isolated(sample_code, "")
            if run_check.get("ok") and run_check.get("stdout"):
                test_cases = [
                    {
                        "name": "Test công khai (dữ liệu mẫu trong đề)",
                        "input": "",
                        "expected_output": run_check["stdout"],
                        "is_hidden": False,
                    }
                ]
        options = {"criteria": criteria_list}

    return {
        "order_index": order_index,
        "lesson": str(item.get("bai_hoc") or "Bài 19").strip(),
        "q_type": loai,
        "cognitive_level": str(item.get("muc_do") or "TH").strip().upper(),
        "nlc_codes": nlc_str or "CC4",
        "rubric_json": json.dumps(rubric, ensure_ascii=False),
        "points": points,
        "stem_html": stem_html,
        "code_snippet": code_snippet,
        "options_json": json.dumps(options, ensure_ascii=False),
        "correct_answer_json": json.dumps(correct_ans, ensure_ascii=False),
        "explanation": explanation,
        "sgk_evidence": sgk,
        "test_cases_json": json.dumps(test_cases, ensure_ascii=False),
    }


def exam_to_core_pkg(exam: Exam) -> dict[str, Any]:
    """Chuyển đổi bản ghi DB `Exam + Question` sang `exam_pkg` để xuất Word `.docx` chuẩn 2025-2026."""
    items: list[dict[str, Any]] = []
    breakdown: dict[str, dict[str, Any]] = {}
    for q in sorted(exam.questions, key=lambda x: x.order_index):
        opts = json.loads(q.options_json or "{}")
        corr = json.loads(q.correct_answer_json or "{}")
        rubric = json.loads(q.rubric_json or "{}")
        full_stem = _reconstruct_full_stem(q.stem_html, q.code_snippet)

        q_json: dict[str, Any] = {"trich_dan_sgk": q.sgk_evidence or ""}
        if q.q_type == "MCQ":
            q_json.update({
                "cau_hoi": full_stem,
                "A": opts.get("A", ""),
                "B": opts.get("B", ""),
                "C": opts.get("C", ""),
                "D": opts.get("D", ""),
                "dap_an": corr.get("answer", "A"),
                "giai_thich": q.explanation or "",
            })
        elif q.q_type == "TRUE_FALSE":
            q_json["cau_hoi_chung"] = full_stem
            exp_map = {}
            for ln in (q.explanation or "").splitlines():
                m = re.match(r"^\s*([a-d])\)\s*(.+)$", ln, flags=re.IGNORECASE)
                if m:
                    exp_map[m.group(1).lower()] = m.group(2).strip()
            for k in ("a", "b", "c", "d"):
                q_json[k] = {
                    "menh_de": opts.get(k, ""),
                    "dap_an": corr.get(k, "Đúng"),
                    "giai_thich": exp_map.get(k, q.explanation or ""),
                }
        elif q.q_type == "SHORT_ANSWER":
            q_json.update({
                "cau_hoi": full_stem,
                "dap_an_ngan": corr.get("answer", ""),
                "giai_thich": q.explanation or "",
            })
        else:
            parts = (q.stem_html or "").split("\n", 1)
            q_json.update({
                "tinh_huong": parts[0],
                "yeu_cau_hoc_sinh": parts[1] if len(parts) > 1 else parts[0],
                "dap_an_mau": corr.get("sample_code", ""),
                "tieu_chi_cham_diem": opts.get("criteria", ["Đúng cú pháp (0.3đ)", "Thuật toán đúng (0.4đ)", "Kết quả đúng (0.3đ)"]),
                "giai_thich": q.explanation or "",
            })

        items.append({
            "so_thu_tu": q.order_index,
            "bai_hoc": q.lesson,
            "loai_cau_hoi": q.q_type,
            "muc_do": q.cognitive_level,
            "chi_bao_NLc": [c.strip() for c in (q.nlc_codes or "").split(",") if c.strip()],
            "diem_toi_da": q.points,
            "question_json": q_json,
            "rubric_9_criteria": rubric,
            "validation_result": {"is_pass": True, "rubric_9_criteria": rubric},
        })
        st = breakdown.setdefault(q.q_type, {"so_cau": 0, "diem_moi_cau": q.points, "tong_diem_phan": 0.0})
        st["so_cau"] += 1
        st["tong_diem_phan"] = round(st["tong_diem_phan"] + float(q.points), 2)

    return {
        "items": items,
        "tong_so_cau": len(items),
        "tong_diem": round(sum(float(q.points) for q in exam.questions), 2),
        "bang_diem_chi_tiet": breakdown,
        "meta_ten_ky_thi": exam.title,
        "meta_thoi_gian": f"{exam.duration_min} phút (không kể thời gian phát đề)",
    }


def _process_job(job_id: int) -> None:
    db = SessionLocal()
    llm_cfg_mem: dict[str, Any] | None = None
    try:
        with _SECRETS_LOCK:
            llm_cfg_mem = _RUNTIME_SECRETS.pop(job_id, None)

        job = db.query(GenerationJob).filter(GenerationJob.id == job_id).first()
        if not job:
            return
        job.status = "RUNNING"
        job.progress_pct = 5
        job.status_message = "Đang chuẩn bị ma trận đề và khởi động lõi AI..."
        db.commit()

        cfg = json.loads(job.config_json or "{}")
        specs, preset_pts, preset_dur = build_specs_from_preset(
            preset=cfg.get("preset", "45p"),
            lessons=cfg.get("lessons"),
            counts=cfg.get("counts"),
            levels=cfg.get("levels"),
        )
        point_overrides = cfg.get("point_overrides") or preset_pts
        duration_min = int(cfg.get("duration_min") or preset_dur)
        gen_mode = str(cfg.get("generation_mode") or "neuro_symbolic")

        def _on_progress(cur: int, tot: int, bh: str, ltype: str) -> None:
            pct = 15 if str(bh).startswith("Pha 1") else min(94, 15 + int((cur / max(tot, 1)) * 78))
            msg = f"{bh} ({cur}/{tot} – {ltype})"
            j_inner = db.query(GenerationJob).filter(GenerationJob.id == job_id).first()
            if j_inner:
                j_inner.progress_pct = pct
                j_inner.status_message = msg[:250]
                db.commit()

        exam_pkg = generate_exam_via_core(
            specs=specs,
            point_overrides=point_overrides,
            llm_config=llm_cfg_mem,
            generation_mode=gen_mode,
            progress_callback=_on_progress,
        )

        # Lưu đề mới vào bảng exams & questions
        code_suffix = secrets.token_hex(3).upper()
        exam = Exam(
            title=str(cfg.get("title") or "Đề kiểm tra Tin học 10 – Chủ đề F"),
            code=f"TH10-{datetime.now().strftime('%m%d')}-{code_suffix}",
            duration_min=duration_min,
            total_points=float(exam_pkg.get("tong_diem") or 10.0),
            matrix_json=json.dumps(
                {
                    "preset": cfg.get("preset", "45p"),
                    "generation_mode": gen_mode,
                    "breakdown": exam_pkg.get("bang_diem_chi_tiet", {}),
                    "stats": {
                        "cloud_requests": exam_pkg.get("cloud_requests_count", 0),
                        "sandbox_first_pass": exam_pkg.get("sandbox_first_pass_count", 0),
                        "auto_synced": exam_pkg.get("auto_synced_count", 0),
                        "fallback_items": exam_pkg.get("fallback_items_count", 0),
                        "elapsed_sec": exam_pkg.get("tong_thoi_gian_sec", 0),
                    },
                },
                ensure_ascii=False,
            ),
            engine_used=str(exam_pkg.get("llm_backend_used") or job.engine_used),
            status="DRAFT",
            teacher_id=job.teacher_id,
        )
        db.add(exam)
        db.flush()

        for idx, it in enumerate(exam_pkg.get("items") or [], 1):
            fields = core_item_to_question_fields(it, order_index=idx)
            db.add(Question(exam_id=exam.id, **fields))

        job.exam_id = exam.id
        job.engine_used = exam.engine_used
        job.status = "DONE"
        job.progress_pct = 100
        job.status_message = f"Hoàn tất sinh đề {exam.code} ({len(exam_pkg.get('items') or [])} câu – {exam.total_points} điểm)."
        job.finished_at = utcnow()
        db.commit()
    except Exception as exc:
        db.rollback()
        job = db.query(GenerationJob).filter(GenerationJob.id == job_id).first()
        if job:
            job.status = "FAILED"
            job.progress_pct = 100
            job.status_message = "Sinh đề thất bại."
            job.error_text = str(exc)[:1000]
            job.finished_at = utcnow()
            db.commit()
    finally:
        with _SECRETS_LOCK:
            _RUNTIME_SECRETS.pop(job_id, None)
        db.close()


def _worker_loop() -> None:
    while True:
        job_id = _JOB_QUEUE.get()
        try:
            _process_job(job_id)
        finally:
            _JOB_QUEUE.task_done()


def ensure_worker_started() -> None:
    global _WORKER_STARTED
    with _WORKER_LOCK:
        if not _WORKER_STARTED:
            th = threading.Thread(target=_worker_loop, name="lms-ai-job-worker", daemon=True)
            th.start()
            _WORKER_STARTED = True


def enqueue_generation_job(
    db,
    *,
    teacher_id: int,
    safe_config: dict[str, Any],
    runtime_llm_config: dict[str, Any] | None,
    engine_label: str,
) -> GenerationJob:
    """Tạo job mới trong DB (không lưu api_key) và đẩy vào hàng đợi nền."""
    ensure_worker_started()
    job = GenerationJob(
        teacher_id=teacher_id,
        status="PENDING",
        progress_pct=0,
        status_message="Đã xếp hàng chờ lõi AI...",
        config_json=json.dumps(safe_config, ensure_ascii=False),
        engine_used=engine_label,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    if runtime_llm_config:
        with _SECRETS_LOCK:
            _RUNTIME_SECRETS[job.id] = dict(runtime_llm_config)
    _JOB_QUEUE.put(job.id)
    return job

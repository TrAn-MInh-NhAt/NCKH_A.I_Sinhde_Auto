"""Router Studio sinh đề AI, hàng đợi job, ngân hàng đề, Quick Edit, xuất Word & nạp đề ngoài."""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from sqlalchemy.orm import Session

from backend.auth import require_roles
from backend.config import MAX_UPLOAD_BYTES, UPLOADS_DIR
from backend.core_adapter import (
    SSRFBlockedError,
    export_exam_docx_via_core,
    get_core_status,
    list_cloud_models_via_core,
    parse_uploaded_exam_file,
    regenerate_single_question_via_core,
    test_cloud_connection_via_core,
    validate_safe_public_https_url,
)
from backend.database import get_db
from backend.job_queue import (
    core_item_to_question_fields,
    enqueue_generation_job,
    exam_to_core_pkg,
)
from backend.preview_a4 import build_exam_html_preview
from backend.models import Exam, GenerationJob, Question, User, utcnow
from backend.schemas import (
    CloudLLMConfigInput,
    ExamStatusUpdateRequest,
    GenerateExamRequest,
    QuestionReviewRequest,
    QuestionUpdateRequest,
    RegenerateQuestionRequest,
)

router = APIRouter(tags=["Exams & AI Studio"])

REJECT_ERROR_TAXONOMY: dict[str, str] = {
    "HALLUCINATION_SGK": "Ảo giác / Sai lệch căn cứ SGK",
    "PYTHON_SYNTAX_OR_LOGIC": "Sai cú pháp / Kết quả mã Python",
    "WEAK_DISTRACTOR": "Phương án nhiễu yếu / Trùng lặp",
    "COGNITIVE_MATRIX_MISMATCH": "Lệch mức độ nhận thức / Ma trận",
    "TERMINOLOGY_ERROR": "Sai thuật ngữ chuyên ngành Tin học",
}


def compute_levenshtein_distance(s1: str, s2: str) -> int:
    """Tính khoảng cách chỉnh sửa Levenshtein chính xác (thuần Python stdlib, bộ nhớ O(min(N, M)))."""
    a = str(s1 or "")
    b = str(s2 or "")
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev_row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr_row = [i]
        for j, cb in enumerate(b, 1):
            ins = curr_row[j - 1] + 1
            dele = prev_row[j] + 1
            sub = prev_row[j - 1] + (0 if ca == cb else 1)
            curr_row.append(min(ins, dele, sub))
        prev_row = curr_row
    return prev_row[-1]


def _build_question_text_signature(q: Question) -> str:
    """Ghép toàn bộ nội dung hiển thị & đáp án của câu hỏi để đo khoảng cách chỉnh sửa HITL."""
    return "\n".join(
        [
            str(q.stem_html or "").strip(),
            str(q.code_snippet or "").strip(),
            str(q.options_json or "{}").strip(),
            str(q.correct_answer_json or "{}").strip(),
            str(q.explanation or "").strip(),
        ]
    )


def _assert_exam_owner(exam: Exam, current_user: User) -> None:
    """Chặn lỗ hổng phân quyền ngang Cross-Teacher IDOR: chỉ chủ đề thi hoặc ADMIN mới được sửa/xóa."""
    if current_user.role.upper() == "ADMIN":
        return
    if exam.teacher_id is not None and exam.teacher_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Bạn chỉ có quyền chỉnh sửa, duyệt hoặc xóa đề thi do chính mình quản lý.",
        )


def _serialize_question_teacher(q: Question) -> dict[str, Any]:
    return {
        "id": q.id,
        "exam_id": q.exam_id,
        "order_index": q.order_index,
        "lesson": q.lesson,
        "q_type": q.q_type,
        "cognitive_level": q.cognitive_level,
        "nlc_codes": q.nlc_codes,
        "rubric": json.loads(q.rubric_json or "{}"),
        "points": q.points,
        "stem_html": q.stem_html,
        "code_snippet": q.code_snippet,
        "options": json.loads(q.options_json or "{}"),
        "correct_answer": json.loads(q.correct_answer_json or "{}"),
        "explanation": q.explanation,
        "sgk_evidence": q.sgk_evidence,
        "test_cases": json.loads(q.test_cases_json or "[]"),
        "review_status": getattr(q, "review_status", "CHO_DUYET") or "CHO_DUYET",
        "reject_reason": getattr(q, "reject_reason", "") or "",
        "edit_distance": int(getattr(q, "edit_distance", 0) or 0),
        "review_dwell_sec": round(float(getattr(q, "review_dwell_sec", 0.0) or 0.0), 2),
    }


def _compute_exam_hitl_stats(exam: Exam) -> dict[str, Any]:
    qs = list(exam.questions or [])
    total = len(qs)
    approved = sum(1 for q in qs if (getattr(q, "review_status", "") or "") == "DA_DUYET")
    revised = sum(1 for q in qs if (getattr(q, "review_status", "") or "") == "REVISE")
    rejected = sum(1 for q in qs if (getattr(q, "review_status", "") or "") == "REJECT")
    pending = max(0, total - approved - revised - rejected)
    edits = [int(getattr(q, "edit_distance", 0) or 0) for q in qs if (getattr(q, "review_status", "") or "") == "REVISE"]
    total_dwell = round(sum(float(getattr(q, "review_dwell_sec", 0.0) or 0.0) for q in qs), 2)
    return {
        "total_questions": total,
        "approved_count": approved,
        "revised_count": revised,
        "rejected_count": rejected,
        "pending_count": pending,
        "avg_edit_distance": round(sum(edits) / len(edits), 1) if edits else 0.0,
        "total_review_dwell_sec": total_dwell,
    }


def _serialize_exam_summary(exam: Exam) -> dict[str, Any]:
    now = utcnow()
    assignments_info = []
    for a in exam.assignments:
        st = "UPCOMING" if now < a.open_at else ("CLOSED" if now > a.close_at else "OPEN")
        assignments_info.append({
            "id": a.id,
            "title": a.title,
            "class_id": a.class_id,
            "class_name": a.classroom.name if a.classroom else "",
            "join_code": a.classroom.join_code if a.classroom else "",
            "state": st,
            "open_at": a.open_at.isoformat(),
            "close_at": a.close_at.isoformat(),
        })
    return {
        "id": exam.id,
        "title": exam.title,
        "code": exam.code,
        "duration_min": exam.duration_min,
        "total_points": exam.total_points,
        "question_count": len(exam.questions),
        "matrix": json.loads(exam.matrix_json or "{}"),
        "engine_used": exam.engine_used,
        "status": exam.status,
        "teacher_id": exam.teacher_id,
        "created_at": exam.created_at.isoformat() if exam.created_at else None,
        "lessons": sorted({q.lesson for q in exam.questions}),
        "assignments": assignments_info,
        "hitl_stats": _compute_exam_hitl_stats(exam),
    }


@router.get("/api/exams/core-status")
def core_status(_user: User = Depends(require_roles("TEACHER", "ADMIN"))):
    return get_core_status()


@router.post("/api/exams/cloud/test")
def test_cloud_api(payload: CloudLLMConfigInput, _user: User = Depends(require_roles("TEACHER", "ADMIN"))):
    cfg = payload.model_dump()
    cfg["backend"] = "cloud"
    raw_url = str(cfg.get("base_url") or "").strip()
    if raw_url:
        try:
            cfg["base_url"] = validate_safe_public_https_url(raw_url)
        except SSRFBlockedError as exc:
            return {"ok": False, "latency_ms": 0.0, "model": str(cfg.get("model_id") or ""), "message": str(exc)}
    return test_cloud_connection_via_core(cfg)


@router.post("/api/exams/cloud/models")
def list_cloud_models(payload: CloudLLMConfigInput, _user: User = Depends(require_roles("TEACHER", "ADMIN"))):
    cfg = payload.model_dump()
    cfg["backend"] = "cloud"
    raw_url = str(cfg.get("base_url") or "").strip()
    if raw_url:
        try:
            cfg["base_url"] = validate_safe_public_https_url(raw_url)
        except SSRFBlockedError as exc:
            return {"ok": False, "models": [], "message": str(exc)}
    return list_cloud_models_via_core(cfg)


@router.post("/api/exams/generate")
def start_exam_generation(
    payload: GenerateExamRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    llm_in = payload.llm_config.model_dump() if payload.llm_config else {"backend": "ollama"}
    backend = str(llm_in.get("backend") or "ollama").strip().lower()
    if backend != "cloud":
        backend = "ollama"
        llm_in = {"backend": "ollama", "base_url": "", "api_key": "", "model_id": "llama3.2_tinhoc10", "fallback_local": False}
    if backend == "cloud":
        raw_base_url = str(llm_in.get("base_url") or "").strip()
        try:
            llm_in["base_url"] = validate_safe_public_https_url(raw_base_url)
        except SSRFBlockedError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if backend == "cloud" and not str(llm_in.get("api_key") or "").strip() and not bool(llm_in.get("fallback_local", False)):
        raise HTTPException(
            status_code=400,
            detail="Vui lòng nhập API Key cho Cloud API hoặc bật tự động chuyển về Local Ollama.",
        )

    engine_label = (
        f"Cloud API: {llm_in.get('model_id') or 'custom'}"
        if backend == "cloud"
        else "Local Ollama: llama3.2_tinhoc10"
    )
    # TUYỆT ĐỐI KHÔNG lưu api_key vào safe_config / SQLite
    safe_config = {
        "title": payload.title,
        "preset": payload.preset,
        "duration_min": payload.duration_min,
        "lessons": payload.lessons,
        "levels": payload.levels,
        "counts": payload.counts,
        "point_overrides": payload.point_overrides,
        "generation_mode": payload.generation_mode,
        "backend": backend,
        "model_id": llm_in.get("model_id", "") if backend == "cloud" else "llama3.2_tinhoc10",
    }
    job = enqueue_generation_job(
        db,
        teacher_id=current_user.id,
        safe_config=safe_config,
        runtime_llm_config=llm_in,
        engine_label=engine_label,
    )
    return {
        "ok": True,
        "job_id": job.id,
        "status": job.status,
        "engine_used": job.engine_used,
    }


@router.get("/api/jobs")
def list_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    q = db.query(GenerationJob)
    if current_user.role != "ADMIN":
        q = q.filter(GenerationJob.teacher_id == current_user.id)
    jobs = q.order_by(GenerationJob.id.desc()).limit(limit).all()
    return {
        "jobs": [
            {
                "id": j.id,
                "status": j.status,
                "progress_pct": j.progress_pct,
                "status_message": j.status_message,
                "engine_used": j.engine_used,
                "exam_id": j.exam_id,
                "error_text": j.error_text,
                "created_at": j.created_at.isoformat() if j.created_at else None,
                "finished_at": j.finished_at.isoformat() if j.finished_at else None,
            }
            for j in jobs
        ]
    }


@router.get("/api/jobs/{job_id}")
def get_job(
    job_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    j = db.query(GenerationJob).filter(GenerationJob.id == job_id).first()
    if not j:
        raise HTTPException(status_code=404, detail="Không tìm thấy tiến trình sinh đề.")
    if current_user.role != "ADMIN" and j.teacher_id != current_user.id:
        raise HTTPException(status_code=403, detail="Không có quyền xem tiến trình này.")
    return {
        "id": j.id,
        "status": j.status,
        "progress_pct": j.progress_pct,
        "status_message": j.status_message,
        "engine_used": j.engine_used,
        "exam_id": j.exam_id,
        "error_text": j.error_text,
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "finished_at": j.finished_at.isoformat() if j.finished_at else None,
    }


@router.get("/api/exams")
def list_exams(
    status_filter: str | None = Query(default=None, alias="status"),
    lesson: str | None = Query(default=None),
    search: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    q_exams = db.query(Exam)
    if current_user.role.upper() != "ADMIN":
        q_exams = q_exams.filter((Exam.teacher_id == current_user.id) | (Exam.teacher_id.is_(None)))
    exams = q_exams.order_by(Exam.id.desc()).all()
    out = []
    for ex in exams:
        if status_filter and ex.status != status_filter.upper():
            continue
        if search and search.lower() not in ex.title.lower() and search.lower() not in ex.code.lower():
            continue
        if lesson and not any(q.lesson == lesson for q in ex.questions):
            continue
        out.append(_serialize_exam_summary(ex))
    return {"exams": out}


@router.get("/api/exams/hitl-analytics")
def get_hitl_analytics(
    download: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    """
    Thống kê Telemetry Thẩm định Giáo viên (Human-in-the-Loop — Checklist B6.8, B6.9, B15.4, B15.5):
    Tỷ lệ Approve (`DA_DUYET`) / Revise (`REVISE`) / Reject (`REJECT`), phân bố Taxonomy lỗi,
    khoảng cách chỉnh sửa Levenshtein trung bình và thời gian duyệt đề `review_dwell_sec`.
    """
    q_exams = db.query(Exam)
    if current_user.role.upper() != "ADMIN":
        q_exams = q_exams.filter((Exam.teacher_id == current_user.id) | (Exam.teacher_id.is_(None)))
    exams = q_exams.all()

    total_q = 0
    approved = 0
    revised = 0
    rejected = 0
    pending = 0
    edit_distances: list[int] = []
    total_dwell_sec = 0.0
    taxonomy_counts: dict[str, int] = {k: 0 for k in REJECT_ERROR_TAXONOMY}

    for ex in exams:
        for q in ex.questions:
            total_q += 1
            st = (getattr(q, "review_status", "CHO_DUYET") or "CHO_DUYET").upper()
            if st == "DA_DUYET":
                approved += 1
            elif st == "REVISE":
                revised += 1
                edit_distances.append(int(getattr(q, "edit_distance", 0) or 0))
            elif st == "REJECT":
                rejected += 1
                reason_raw = str(getattr(q, "reject_reason", "") or "").split(":", 1)[0].strip().upper()
                if reason_raw in taxonomy_counts:
                    taxonomy_counts[reason_raw] += 1
            else:
                pending += 1
            total_dwell_sec += float(getattr(q, "review_dwell_sec", 0.0) or 0.0)

    reviewed_total = approved + revised + rejected
    denom = max(1, reviewed_total)
    payload = {
        "ok": True,
        "taxonomy_labels": REJECT_ERROR_TAXONOMY,
        "total_exams": len(exams),
        "total_questions": total_q,
        "reviewed_questions": reviewed_total,
        "approved_count": approved,
        "revised_count": revised,
        "rejected_count": rejected,
        "pending_count": pending,
        "approve_rate_pct": round(approved / denom * 100.0, 2) if reviewed_total else 0.0,
        "revise_rate_pct": round(revised / denom * 100.0, 2) if reviewed_total else 0.0,
        "reject_rate_pct": round(rejected / denom * 100.0, 2) if reviewed_total else 0.0,
        "avg_levenshtein_edit_distance": (
            round(sum(edit_distances) / len(edit_distances), 2) if edit_distances else 0.0
        ),
        "total_review_dwell_sec": round(total_dwell_sec, 2),
        "avg_review_dwell_per_question_sec": (
            round(total_dwell_sec / denom, 2) if reviewed_total else 0.0
        ),
        "reject_taxonomy_counts": taxonomy_counts,
    }
    if download:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = f"hitl_analytics_{stamp}.json"
        return Response(
            content=json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    return payload


@router.get("/api/exams/{exam_id}")
def get_exam_detail(
    exam_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi.")
    _assert_exam_owner(exam, current_user)
    data = _serialize_exam_summary(exam)
    data["questions"] = [_serialize_question_teacher(q) for q in sorted(exam.questions, key=lambda x: x.order_index)]
    return data


@router.patch("/api/exams/{exam_id}")
def update_exam(
    exam_id: int,
    payload: ExamStatusUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi.")
    _assert_exam_owner(exam, current_user)
    if payload.title is not None:
        exam.title = payload.title.strip()
    if payload.duration_min is not None:
        exam.duration_min = max(5, int(payload.duration_min))
    if payload.status is not None and payload.status.upper() in ("DRAFT", "PUBLISHED", "ARCHIVED"):
        new_status = payload.status.upper()
        exam.status = new_status
        if new_status == "PUBLISHED":
            pending_qs = [
                q for q in exam.questions
                if (getattr(q, "review_status", "CHO_DUYET") or "CHO_DUYET") == "CHO_DUYET"
            ]
            per_q_dwell = (
                float(payload.review_dwell_sec) / max(1, len(pending_qs))
                if (payload.review_dwell_sec and pending_qs)
                else 0.0
            )
            for q in pending_qs:
                q.review_status = "DA_DUYET"
                if per_q_dwell > 0.0:
                    q.review_dwell_sec = round(float(q.review_dwell_sec or 0.0) + per_q_dwell, 2)
    db.commit()
    return {"ok": True, "exam": _serialize_exam_summary(exam)}


@router.delete("/api/exams/{exam_id}")
def delete_exam(
    exam_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi.")
    _assert_exam_owner(exam, current_user)
    db.delete(exam)
    db.commit()
    return {"ok": True}


@router.post("/api/exams/{exam_id}/clone")
def clone_exam(
    exam_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    src = db.query(Exam).filter(Exam.id == exam_id).first()
    if not src:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi gốc.")
    _assert_exam_owner(src, current_user)
    new_code = f"TH10-{datetime.now().strftime('%m%d')}-{secrets.token_hex(3).upper()}"
    cloned = Exam(
        title=f"{src.title} (Bản sao {new_code[-4:]})",
        code=new_code,
        duration_min=src.duration_min,
        total_points=src.total_points,
        matrix_json=src.matrix_json,
        engine_used=src.engine_used,
        status="DRAFT",
        teacher_id=current_user.id,
    )
    db.add(cloned)
    db.flush()
    for q in sorted(src.questions, key=lambda x: x.order_index):
        db.add(
            Question(
                exam_id=cloned.id,
                order_index=q.order_index,
                lesson=q.lesson,
                q_type=q.q_type,
                cognitive_level=q.cognitive_level,
                nlc_codes=q.nlc_codes,
                rubric_json=q.rubric_json,
                points=q.points,
                stem_html=q.stem_html,
                code_snippet=q.code_snippet,
                options_json=q.options_json,
                correct_answer_json=q.correct_answer_json,
                explanation=q.explanation,
                sgk_evidence=q.sgk_evidence,
                test_cases_json=q.test_cases_json,
            )
        )
    db.commit()
    db.refresh(cloned)
    return {"ok": True, "exam": _serialize_exam_summary(cloned)}


@router.patch("/api/exams/{exam_id}/questions/{question_id}")
def quick_edit_question(
    exam_id: int,
    question_id: int,
    payload: QuestionUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    q = db.query(Question).filter(Question.id == question_id, Question.exam_id == exam_id).first()
    if not q:
        raise HTTPException(status_code=404, detail="Không tìm thấy câu hỏi.")
    _assert_exam_owner(q.exam, current_user)

    # Lưu bản nháp AI gốc trước lần chỉnh sửa đầu tiên của Giáo viên để đo Levenshtein Edit-Distance
    if not getattr(q, "ai_draft_snapshot_json", ""):
        q.ai_draft_snapshot_json = json.dumps(
            {"signature": _build_question_text_signature(q)},
            ensure_ascii=False,
        )

    if payload.lesson is not None:
        q.lesson = payload.lesson.strip()
    if payload.cognitive_level is not None:
        q.cognitive_level = payload.cognitive_level.strip().upper()
    if payload.points is not None:
        q.points = max(0.0, float(payload.points))
    if payload.stem_html is not None:
        q.stem_html = payload.stem_html
    if payload.code_snippet is not None:
        q.code_snippet = payload.code_snippet
    if payload.options is not None:
        q.options_json = json.dumps(payload.options, ensure_ascii=False)
    if payload.correct_answer is not None:
        q.correct_answer_json = json.dumps(payload.correct_answer, ensure_ascii=False)
    if payload.explanation is not None:
        q.explanation = payload.explanation
    if payload.sgk_evidence is not None:
        q.sgk_evidence = payload.sgk_evidence
    if payload.nlc_codes is not None:
        q.nlc_codes = payload.nlc_codes
    if payload.test_cases is not None:
        q.test_cases_json = json.dumps(payload.test_cases, ensure_ascii=False)

    try:
        orig_sig = json.loads(q.ai_draft_snapshot_json or "{}").get("signature", "")
    except Exception:
        orig_sig = ""
    new_sig = _build_question_text_signature(q)
    dist = compute_levenshtein_distance(orig_sig, new_sig) if orig_sig else 0
    q.edit_distance = dist
    q.review_status = "REVISE" if dist > 0 else "DA_DUYET"
    q.reject_reason = ""
    if payload.review_dwell_sec is not None:
        q.review_dwell_sec = round(float(q.review_dwell_sec or 0.0) + max(0.0, float(payload.review_dwell_sec)), 2)

    exam = q.exam
    exam.total_points = round(sum(float(item.points) for item in exam.questions), 2)
    db.commit()
    db.refresh(q)
    return {
        "ok": True,
        "question": _serialize_question_teacher(q),
        "total_points": exam.total_points,
        "hitl_stats": _compute_exam_hitl_stats(exam),
    }


@router.post("/api/exams/{exam_id}/questions/{question_id}/review")
def review_question(
    exam_id: int,
    question_id: int,
    payload: QuestionReviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    """
    Thao tác Thẩm định Giáo viên (Approve / Reject kèm chọn nhãn Taxonomy lỗi & bấm giờ `review_dwell_sec`).
    """
    q = db.query(Question).filter(Question.id == question_id, Question.exam_id == exam_id).first()
    if not q:
        raise HTTPException(status_code=404, detail="Không tìm thấy câu hỏi.")
    _assert_exam_owner(q.exam, current_user)

    act = str(payload.action or "").strip().upper()
    dwell = max(0.0, float(payload.review_dwell_sec or 0.0))
    if act == "APPROVE":
        if getattr(q, "review_status", "") != "REVISE":
            q.review_status = "DA_DUYET"
        q.reject_reason = ""
        q.review_dwell_sec = round(float(q.review_dwell_sec or 0.0) + dwell, 2)
        db.commit()
        db.refresh(q)
        return {
            "ok": True,
            "question": _serialize_question_teacher(q),
            "hitl_stats": _compute_exam_hitl_stats(q.exam),
        }

    if act == "REJECT":
        reason = str(payload.reject_reason or "").strip()
        if not reason:
            raise HTTPException(
                status_code=400,
                detail="Vui lòng chọn nhãn Taxonomy lỗi khi Từ chối (Reject) câu hỏi.",
            )
        reason_code = reason.split(":", 1)[0].strip().upper()
        if reason_code not in REJECT_ERROR_TAXONOMY and reason not in REJECT_ERROR_TAXONOMY.values():
            raise HTTPException(
                status_code=400,
                detail=f"Nhãn lỗi '{reason}' không thuộc 5 nhóm Taxonomy chuẩn: {', '.join(REJECT_ERROR_TAXONOMY)}.",
            )
        q.review_status = "REJECT"
        q.reject_reason = reason[:120]
        q.review_dwell_sec = round(float(q.review_dwell_sec or 0.0) + dwell, 2)
        db.commit()
        db.refresh(q)

        if payload.auto_regenerate:
            return regenerate_question(
                exam_id=exam_id,
                question_id=question_id,
                payload=RegenerateQuestionRequest(llm_config=payload.llm_config),
                db=db,
                current_user=current_user,
            )

        return {
            "ok": True,
            "question": _serialize_question_teacher(q),
            "hitl_stats": _compute_exam_hitl_stats(q.exam),
        }

    raise HTTPException(status_code=400, detail="Hành động duyệt chỉ hỗ trợ APPROVE hoặc REJECT.")


@router.post("/api/exams/{exam_id}/questions/{question_id}/regenerate")
def regenerate_question(
    exam_id: int,
    question_id: int,
    payload: RegenerateQuestionRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    q = db.query(Question).filter(Question.id == question_id, Question.exam_id == exam_id).first()
    if not q:
        raise HTTPException(status_code=404, detail="Không tìm thấy câu hỏi.")
    _assert_exam_owner(q.exam, current_user)
    prev_dwell = float(getattr(q, "review_dwell_sec", 0.0) or 0.0)
    extra_dwell = max(0.0, float((payload.review_dwell_sec if payload else 0.0) or 0.0))
    llm_cfg = payload.llm_config.model_dump() if (payload and payload.llm_config) else None
    if isinstance(llm_cfg, dict) and str(llm_cfg.get("backend") or "").strip().lower() == "cloud":
        try:
            llm_cfg["base_url"] = validate_safe_public_https_url(str(llm_cfg.get("base_url") or ""))
        except SSRFBlockedError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    try:
        res = regenerate_single_question_via_core(
            lesson=q.lesson,
            q_type=q.q_type,
            cognitive_level=q.cognitive_level,
            llm_config=llm_cfg,
        )
    except Exception as exc:
        if exc.__class__.__name__ == "SSRFBlockedError":
            raise HTTPException(status_code=400, detail=str(exc))
        raise HTTPException(status_code=500, detail=f"Lỗi sinh lại câu hỏi: {exc}")

    fields = core_item_to_question_fields(
        {
            "bai_hoc": res.get("bai_hoc", q.lesson),
            "loai_cau_hoi": res.get("loai_cau_hoi", q.q_type),
            "muc_do": res.get("muc_do", q.cognitive_level),
            "chi_bao_NLc": res.get("chi_bao_NLc", []),
            "diem_toi_da": q.points,
            "blueprint_id": res.get("blueprint_id", ""),
            "question_json": res.get("question_json", {}),
            "rubric_9_criteria": (res.get("validation_result") or {}).get("rubric_9_criteria", {}),
        },
        order_index=q.order_index,
    )
    for k, v in fields.items():
        if k != "order_index":
            setattr(q, k, v)
    q.review_status = "CHO_DUYET"
    q.reject_reason = ""
    q.edit_distance = 0
    q.ai_draft_snapshot_json = ""
    q.review_dwell_sec = round(prev_dwell + extra_dwell, 2)
    db.commit()
    db.refresh(q)
    return {
        "ok": True,
        "question": _serialize_question_teacher(q),
        "hitl_stats": _compute_exam_hitl_stats(q.exam),
    }


@router.get("/api/exams/{exam_id}/export-docx")
def export_exam_docx(
    exam_id: int,
    include_answers: bool = Query(default=True),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi.")
    _assert_exam_owner(exam, current_user)
    pkg = exam_to_core_pkg(exam)
    fname = f"DeThi_{exam.code}_{'CoDapAn' if include_answers else 'HocSinh'}.docx"
    try:
        out_path = export_exam_docx_via_core(
            pkg,
            filename=fname,
            ten_ky_thi=exam.title,
            thoi_gian=f"{exam.duration_min} phút (không kể thời gian phát đề)",
            include_answers=include_answers,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi xuất Word .docx: {exc}")
    return FileResponse(
        path=str(out_path),
        filename=fname,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@router.get("/api/exams/{exam_id}/preview-a4", response_class=HTMLResponse)
def preview_exam_a4_html(
    exam_id: int,
    include_answers: bool = Query(default=True),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi.")
    _assert_exam_owner(exam, current_user)
    pkg = exam_to_core_pkg(exam)
    html_doc = build_exam_html_preview(
        pkg,
        ten_ky_thi=exam.title,
        thoi_gian=f"{exam.duration_min} phút (không kể thời gian phát đề)",
        include_answers=include_answers,
    )
    return HTMLResponse(content=html_doc)


@router.post("/api/exams/import")
async def import_exam_file(
    file: UploadFile = File(...),
    title: str = Query(default=""),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in (".docx", ".json", ".txt", ".md"):
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ tệp .docx, .json, .txt, .md.")

    save_name = f"import_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}{ext}"
    saved_path = UPLOADS_DIR / save_name
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Dung lượng tệp tải lên vượt quá giới hạn an toàn {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    saved_path.write_bytes(content)

    try:
        extracted = parse_uploaded_exam_file(str(saved_path))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Không bóc tách được câu hỏi từ tệp: {exc}")

    if not extracted:
        raise HTTPException(status_code=400, detail="Không phát hiện câu hỏi hợp lệ nào trong tệp tải lên.")

    exam_code = f"IMP-{datetime.now().strftime('%m%d')}-{secrets.token_hex(3).upper()}"
    exam_title = title.strip() or f"Đề nạp từ {Path(file.filename or 'file').stem}"
    exam = Exam(
        title=exam_title,
        code=exam_code,
        duration_min=45,
        total_points=0.0,
        matrix_json=json.dumps({"source_file": file.filename, "imported_count": len(extracted)}, ensure_ascii=False),
        engine_used="Imported (core.exam_importer)",
        status="DRAFT",
        teacher_id=current_user.id,
    )
    db.add(exam)
    db.flush()

    total_pts = 0.0
    for idx, item in enumerate(extracted, 1):
        fields = core_item_to_question_fields(item, order_index=idx)
        total_pts += float(fields["points"])
        db.add(Question(exam_id=exam.id, **fields))
    exam.total_points = round(total_pts, 2)
    db.commit()
    db.refresh(exam)
    return {"ok": True, "imported_count": len(extracted), "exam": _serialize_exam_summary(exam)}

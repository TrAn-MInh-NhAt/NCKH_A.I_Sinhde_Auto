"""Router Giáo viên: Dashboard Bento, Quản lý lớp, Nhập HS CSV/XLSX, Giao bài, Chấm tay & Phân tích."""

from __future__ import annotations

import csv
import io
import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from openpyxl import Workbook, load_workbook
from sqlalchemy.orm import Session

from backend.auth import hash_password, require_roles
from backend.config import EXPORTS_DIR, MAX_UPLOAD_BYTES
from backend.core_adapter import get_core_status
from backend.database import get_db
from backend.models import (
    Assignment,
    Attempt,
    AttemptAnswer,
    ClassRoom,
    Exam,
    GenerationJob,
    Question,
    User,
    utcnow,
)
from backend.routers.student_router import finalize_attempt_if_expired
from backend.schemas import (
    AssignmentCreateRequest,
    ClassCreateRequest,
    ManualGradeRequest,
)

router = APIRouter(prefix="/api/teacher", tags=["Teacher"])

_FORMULA_INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def _sanitize_spreadsheet_cell(val: Any) -> Any:
    """Chặn lỗ hổng CSV / Excel Formula Injection (OWASP CSV Injection) kể cả tiền tố xuống dòng `\\n=`."""
    if not isinstance(val, str) or not val:
        return val
    stripped = val.lstrip()
    if stripped.startswith(_FORMULA_INJECTION_PREFIXES) or val.startswith(_FORMULA_INJECTION_PREFIXES):
        return f"'{val}"
    return val


def _assert_class_owner(cls: ClassRoom, current_user: User) -> None:
    if current_user.role.upper() == "ADMIN":
        return
    if cls.teacher_id is not None and cls.teacher_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Bạn chỉ có quyền quản lý danh sách học sinh của lớp do chính mình phụ trách.",
        )


def _assert_exam_owner(exam: Exam, current_user: User) -> None:
    if current_user.role.upper() == "ADMIN":
        return
    if exam.teacher_id is not None and exam.teacher_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Bạn không có quyền giao hoặc phát hành đề thi riêng của giáo viên khác.",
        )


def _is_assignment_owned_by(assign: Assignment, current_user: User) -> bool:
    if current_user.role.upper() == "ADMIN":
        return True
    cls_owner = assign.classroom.teacher_id if assign.classroom else None
    exam_owner = assign.exam.teacher_id if assign.exam else None
    owners = {oid for oid in (cls_owner, exam_owner) if oid is not None}
    return (not owners) or (current_user.id in owners)


def _assert_assignment_owner(assign: Assignment, current_user: User) -> None:
    if not _is_assignment_owned_by(assign, current_user):
        raise HTTPException(
            status_code=403,
            detail="Bạn không có quyền xem, sửa/xóa, xuất điểm hoặc chấm điểm bài giao của giáo viên khác.",
        )


@router.get("/dashboard")
def teacher_dashboard(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    now = utcnow()
    is_admin = current_user.role.upper() == "ADMIN"
    q_cls = db.query(ClassRoom)
    q_exam = db.query(Exam)
    q_jobs = db.query(GenerationJob).filter(GenerationJob.status.in_(["PENDING", "RUNNING"]))
    if not is_admin:
        q_cls = q_cls.filter(ClassRoom.teacher_id == current_user.id)
        q_exam = q_exam.filter((Exam.teacher_id == current_user.id) | (Exam.teacher_id.is_(None)))
        q_jobs = q_jobs.filter(GenerationJob.teacher_id == current_user.id)

    classes_cnt = q_cls.count()
    published_exams_cnt = q_exam.filter(Exam.status == "PUBLISHED").count()
    total_exams_cnt = q_exam.count()
    raw_open_assignments = (
        db.query(Assignment)
        .filter(Assignment.open_at <= now, Assignment.close_at >= now)
        .all()
    )
    open_assignments = [a for a in raw_open_assignments if _is_assignment_owned_by(a, current_user)]
    expired_in_progress = (
        db.query(Attempt)
        .filter(Attempt.status == "IN_PROGRESS", Attempt.deadline_at <= now)
        .all()
    )
    for exp_att in expired_in_progress:
        if exp_att.assignment is not None and _is_assignment_owned_by(exp_att.assignment, current_user):
            finalize_attempt_if_expired(db, exp_att)
    raw_submitted_attempts = (
        db.query(Attempt)
        .filter(Attempt.status.in_(["SUBMITTED", "GRADED", "AUTO_SUBMITTED"]))
        .order_by(Attempt.submitted_at.desc())
        .all()
    )
    submitted_attempts = [
        a for a in raw_submitted_attempts
        if a.assignment is not None and _is_assignment_owned_by(a.assignment, current_user)
    ]
    allowed_attempt_ids = {a.id for a in submitted_attempts}
    scores = [float(a.total_score) for a in submitted_attempts if a.total_score is not None]
    avg_score = round(sum(scores) / len(scores), 2) if scores else 0.0

    # Bảng câu hỏi học sinh sai nhiều nhất (chỉ tính trong phạm vi bài giao của giáo viên hiện tại)
    q_stats: dict[int, dict[str, Any]] = {}
    all_answers = (
        db.query(AttemptAnswer)
        .filter(AttemptAnswer.attempt_id.in_(allowed_attempt_ids))
        .all()
        if allowed_attempt_ids
        else []
    )
    for ans in all_answers:
        q = ans.question
        if not q:
            continue
        clean_preview = re.sub(r"\s*\[\[CODE_BLOCK\]\]\s*", " [Mã Python] ", q.stem_html or "").strip()[:90]
        st = q_stats.setdefault(
            q.id,
            {
                "question_id": q.id,
                "exam_code": q.exam.code if q.exam else "",
                "order_index": q.order_index,
                "lesson": q.lesson,
                "q_type": q.q_type,
                "cognitive_level": q.cognitive_level,
                "stem_preview": clean_preview,
                "total": 0,
                "wrong": 0,
            },
        )
        st["total"] += 1
        if not ans.is_correct:
            st["wrong"] += 1

    hardest = sorted(
        (
            {**v, "wrong_rate": round(v["wrong"] / max(1, v["total"]) * 100, 1)}
            for v in q_stats.values()
            if v["total"] > 0
        ),
        key=lambda x: (-x["wrong_rate"], -x["wrong"]),
    )[:6]

    pending_jobs = q_jobs.count()
    core = get_core_status()

    recent_subs = [
        {
            "attempt_id": a.id,
            "student_name": a.student.full_name if a.student else "",
            "student_code": a.student.student_code if a.student else "",
            "assignment_title": a.assignment.title if a.assignment else "",
            "total_score": a.total_score,
            "status": a.status,
            "tab_switch_count": a.tab_switch_count,
            "submitted_at": a.submitted_at.isoformat() if a.submitted_at else None,
        }
        for a in submitted_attempts[:8]
    ]

    return {
        "kpis": {
            "classes_count": classes_cnt,
            "published_exams_count": published_exams_cnt,
            "total_exams_count": total_exams_cnt,
            "open_assignments_count": len(open_assignments),
            "submissions_count": len(submitted_attempts),
            "avg_score": avg_score,
            "pending_jobs": pending_jobs,
        },
        "engine_status": core,
        "hardest_questions": hardest,
        "recent_submissions": recent_subs,
        "open_assignments": [
            {
                "id": a.id,
                "title": a.title,
                "class_name": a.classroom.name if a.classroom else "",
                "exam_code": a.exam.code if a.exam else "",
                "close_at": a.close_at.isoformat(),
                "attempts_count": len(a.attempts),
            }
            for a in open_assignments
        ],
    }


@router.get("/classes")
def list_classes(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    q_cls = db.query(ClassRoom)
    if current_user.role.upper() != "ADMIN":
        q_cls = q_cls.filter(ClassRoom.teacher_id == current_user.id)
    classes = q_cls.order_by(ClassRoom.id.desc()).all()
    return {
        "classes": [
            {
                "id": c.id,
                "name": c.name,
                "grade": c.grade,
                "join_code": c.join_code,
                "academic_year": c.academic_year,
                "student_count": len(c.students),
                "assignment_count": len(c.assignments),
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in classes
        ]
    }


@router.post("/classes")
def create_class(
    payload: ClassCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    base_code = "".join(ch for ch in payload.name.upper() if ch.isalnum())[:5] or "TH10"
    join_code = f"{base_code}{secrets.token_hex(2).upper()}"
    while db.query(ClassRoom).filter(ClassRoom.join_code == join_code).first():
        join_code = f"{base_code}{secrets.token_hex(2).upper()}"

    cls = ClassRoom(
        name=payload.name.strip(),
        grade=payload.grade.strip() or "10",
        join_code=join_code,
        teacher_id=current_user.id,
        academic_year=payload.academic_year.strip() or "2025-2026",
    )
    db.add(cls)
    db.commit()
    db.refresh(cls)
    return {
        "ok": True,
        "classroom": {
            "id": cls.id,
            "name": cls.name,
            "grade": cls.grade,
            "join_code": cls.join_code,
            "academic_year": cls.academic_year,
            "student_count": 0,
        },
    }


@router.get("/classes/{class_id}/students")
def list_class_students(
    class_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    cls = db.query(ClassRoom).filter(ClassRoom.id == class_id).first()
    if not cls:
        raise HTTPException(status_code=404, detail="Không tìm thấy lớp học.")
    _assert_class_owner(cls, current_user)
    return {
        "classroom": {"id": cls.id, "name": cls.name, "join_code": cls.join_code},
        "students": [
            {
                "id": s.id,
                "full_name": s.full_name,
                "email": s.email,
                "student_code": s.student_code,
                "is_active": s.is_active,
            }
            for s in sorted(cls.students, key=lambda x: (x.student_code or "", x.full_name))
        ],
    }


@router.post("/classes/{class_id}/import-students")
async def import_students_csv_xlsx(
    class_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    cls = db.query(ClassRoom).filter(ClassRoom.id == class_id).first()
    if not cls:
        raise HTTPException(status_code=404, detail="Không tìm thấy lớp học.")
    _assert_class_owner(cls, current_user)

    ext = Path(file.filename or "").suffix.lower()
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Dung lượng danh sách tải lên vượt quá giới hạn an toàn {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    rows: list[dict[str, str]] = []
    if ext == ".csv":
        text = raw.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        for r in reader:
            rows.append({str(k or "").strip().lower(): str(v or "").strip() for k, v in r.items()})
    elif ext == ".xlsx":
        wb = load_workbook(io.BytesIO(raw), read_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        headers = [str(h or "").strip().lower() for h in next(it, ())]
        for vals in it:
            if not any(vals):
                continue
            rows.append({headers[i]: str(vals[i] or "").strip() for i in range(min(len(headers), len(vals)))})
    else:
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ tệp .csv hoặc .xlsx (cột: full_name, email, student_code, password).")

    created = 0
    updated = 0
    skipped_non_student = 0
    skipped_other_class = 0
    default_pw = hash_password("Student@123")
    for r in rows:
        email = (r.get("email") or "").strip().lower()
        raw_name = (r.get("full_name") or r.get("ho_ten") or r.get("họ tên") or "").strip()
        raw_scode = (r.get("student_code") or r.get("ma_hs") or r.get("mã hs") or "").strip()
        pw = (r.get("password") or r.get("mat_khau") or "").strip()
        if not email or not raw_name:
            continue
        name = str(_sanitize_spreadsheet_cell(raw_name))
        scode = str(_sanitize_spreadsheet_cell(raw_scode)) if raw_scode else None
        existing = db.query(User).filter(User.email == email).first()
        if existing:
            # Chặn ghi đè class_id / student_code lên tài khoản ADMIN hoặc TEACHER
            if existing.role.upper() != "STUDENT":
                skipped_non_student += 1
                continue
            # Chặn Cross-Teacher Student Hijacking: giáo viên khác không được cướp học sinh đang thuộc lớp của GV khác
            if (
                current_user.role.upper() != "ADMIN"
                and existing.class_id is not None
                and existing.class_id != cls.id
                and existing.classroom is not None
                and existing.classroom.teacher_id not in (None, current_user.id)
            ):
                skipped_other_class += 1
                continue
            existing.class_id = cls.id
            if scode:
                existing.student_code = scode
            updated += 1
        else:
            db.add(
                User(
                    full_name=name,
                    email=email,
                    student_code=scode,
                    password_hash=hash_password(pw) if pw else default_pw,
                    role="STUDENT",
                    class_id=cls.id,
                    is_active=True,
                )
            )
            created += 1
    db.commit()
    return {
        "ok": True,
        "created": created,
        "updated": updated,
        "skipped_non_student": skipped_non_student,
        "skipped_other_class": skipped_other_class,
    }


@router.get("/assignments")
def list_assignments(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    now = utcnow()
    items = db.query(Assignment).order_by(Assignment.id.desc()).all()
    out = []
    for a in items:
        if not _is_assignment_owned_by(a, current_user):
            continue
        for att in a.attempts:
            finalize_attempt_if_expired(db, att)
        state = "UPCOMING" if now < a.open_at else ("CLOSED" if now > a.close_at else "OPEN")
        submitted = [att for att in a.attempts if att.status in ("SUBMITTED", "GRADED", "AUTO_SUBMITTED")]
        out.append({
            "id": a.id,
            "title": a.title,
            "exam_id": a.exam_id,
            "exam_title": a.exam.title if a.exam else "",
            "exam_code": a.exam.code if a.exam else "",
            "class_id": a.class_id,
            "class_name": a.classroom.name if a.classroom else "",
            "open_at": a.open_at.isoformat(),
            "close_at": a.close_at.isoformat(),
            "duration_min": a.duration_min,
            "max_attempts": a.max_attempts,
            "shuffle_questions": a.shuffle_questions,
            "shuffle_options": a.shuffle_options,
            "show_result_mode": a.show_result_mode,
            "has_access_code": bool(a.access_code),
            "state": state,
            "submitted_count": len(submitted),
        })
    return {"assignments": out}


@router.post("/assignments")
def create_assignment(
    payload: AssignmentCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    exam = db.query(Exam).filter(Exam.id == payload.exam_id).first()
    cls = db.query(ClassRoom).filter(ClassRoom.id == payload.class_id).first()
    if not exam or not cls:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi hoặc lớp học.")
    _assert_class_owner(cls, current_user)
    _assert_exam_owner(exam, current_user)
    if payload.close_at <= payload.open_at:
        raise HTTPException(status_code=400, detail="Thời gian đóng bài phải sau thời gian mở bài.")

    if exam.status == "DRAFT":
        if current_user.role.upper() == "ADMIN" or exam.teacher_id in (None, current_user.id):
            exam.status = "PUBLISHED"

    open_dt = (
        payload.open_at.astimezone(timezone.utc).replace(tzinfo=None)
        if payload.open_at.tzinfo is not None
        else payload.open_at
    )
    close_dt = (
        payload.close_at.astimezone(timezone.utc).replace(tzinfo=None)
        if payload.close_at.tzinfo is not None
        else payload.close_at
    )
    mode = payload.show_result_mode.upper()
    if mode not in ("IMMEDIATE", "AFTER_CLOSE", "SCORE_ONLY"):
        mode = "AFTER_CLOSE"

    assign = Assignment(
        exam_id=exam.id,
        class_id=cls.id,
        title=payload.title.strip(),
        open_at=open_dt,
        close_at=close_dt,
        duration_min=max(5, int(payload.duration_min)),
        max_attempts=max(1, int(payload.max_attempts)),
        shuffle_questions=bool(payload.shuffle_questions),
        shuffle_options=bool(payload.shuffle_options),
        show_result_mode=mode,
        access_code=(payload.access_code or "").strip() or None,
    )
    db.add(assign)
    db.commit()
    db.refresh(assign)
    return {"ok": True, "assignment_id": assign.id}


@router.delete("/assignments/{assignment_id}")
def delete_assignment(
    assignment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    assign = db.query(Assignment).filter(Assignment.id == assignment_id).first()
    if not assign:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài giao.")
    _assert_assignment_owner(assign, current_user)
    db.delete(assign)
    db.commit()
    return {"ok": True}


@router.get("/assignments/{assignment_id}/submissions")
def assignment_submissions(
    assignment_id: int,
    search: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    assign = db.query(Assignment).filter(Assignment.id == assignment_id).first()
    if not assign:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài giao.")
    _assert_assignment_owner(assign, current_user)
    attempts = (
        db.query(Attempt)
        .filter(Attempt.assignment_id == assignment_id)
        .order_by(Attempt.submitted_at.desc(), Attempt.id.desc())
        .all()
    )
    for a in attempts:
        finalize_attempt_if_expired(db, a)
    rows = []
    for a in attempts:
        st = a.student
        name = st.full_name if st else ""
        code = st.student_code if st else ""
        if search and search.lower() not in name.lower() and search.lower() not in (code or "").lower():
            continue
        rows.append({
            "attempt_id": a.id,
            "student_id": a.student_id,
            "student_name": name,
            "student_code": code,
            "attempt_no": a.attempt_no,
            "status": a.status,
            "total_score": a.total_score,
            "tab_switch_count": a.tab_switch_count,
            "started_at": a.started_at.isoformat() if a.started_at else None,
            "submitted_at": a.submitted_at.isoformat() if a.submitted_at else None,
            "teacher_note": a.teacher_note or "",
        })
    return {
        "assignment": {
            "id": assign.id,
            "title": assign.title,
            "class_name": assign.classroom.name if assign.classroom else "",
            "exam_title": assign.exam.title if assign.exam else "",
            "total_points": assign.exam.total_points if assign.exam else 10.0,
        },
        "submissions": rows,
    }


@router.get("/attempts/{attempt_id}")
def teacher_attempt_detail(
    attempt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    att = db.query(Attempt).filter(Attempt.id == attempt_id).first()
    if not att:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài làm.")
    if att.assignment is not None:
        _assert_assignment_owner(att.assignment, current_user)
    finalize_attempt_if_expired(db, att)
    ans_map = {a.question_id: a for a in att.answers}
    items = []
    for q in sorted(att.assignment.exam.questions, key=lambda x: x.order_index):
        a = ans_map.get(q.id)
        items.append({
            "answer_id": a.id if a else None,
            "question_id": q.id,
            "order_index": q.order_index,
            "lesson": q.lesson,
            "q_type": q.q_type,
            "cognitive_level": q.cognitive_level,
            "nlc_codes": q.nlc_codes,
            "points": q.points,
            "stem_html": q.stem_html,
            "code_snippet": q.code_snippet,
            "options": json.loads(q.options_json or "{}"),
            "correct_answer": json.loads(q.correct_answer_json or "{}"),
            "explanation": q.explanation,
            "sgk_evidence": q.sgk_evidence,
            "student_answer": json.loads(a.answer_json or "{}") if a else {},
            "auto_score": a.auto_score if a else 0.0,
            "manual_score": a.manual_score if a else None,
            "is_correct": a.is_correct if a else False,
            "code_output": a.code_output if a else "",
            "test_report": json.loads(a.test_report_json or "{}") if (a and a.test_report_json) else {},
            "teacher_feedback": a.teacher_feedback if a else "",
        })
    return {
        "attempt": {
            "id": att.id,
            "student_name": att.student.full_name if att.student else "",
            "student_code": att.student.student_code if att.student else "",
            "assignment_title": att.assignment.title,
            "status": att.status,
            "total_score": att.total_score,
            "tab_switch_count": att.tab_switch_count,
            "teacher_note": att.teacher_note or "",
            "submitted_at": att.submitted_at.isoformat() if att.submitted_at else None,
        },
        "items": items,
    }


@router.patch("/attempts/{attempt_id}/answers/{answer_id}/grade")
def manual_grade_answer(
    attempt_id: int,
    answer_id: int,
    payload: ManualGradeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    att = db.query(Attempt).filter(Attempt.id == attempt_id).first()
    ans = db.query(AttemptAnswer).filter(AttemptAnswer.id == answer_id, AttemptAnswer.attempt_id == attempt_id).first()
    if not att or not ans:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài làm hoặc câu trả lời.")
    if att.assignment is not None:
        _assert_assignment_owner(att.assignment, current_user)
    max_pts = float(ans.question.points) if ans.question else 10.0
    if payload.manual_score > max_pts + 1e-6:
        raise HTTPException(status_code=400, detail=f"Điểm chấm tay không được vượt quá {max_pts}đ.")

    ans.manual_score = round(float(payload.manual_score), 4)
    ans.teacher_feedback = payload.teacher_feedback.strip()
    ans.is_correct = ans.manual_score >= max_pts * 0.99
    if payload.teacher_note is not None:
        att.teacher_note = payload.teacher_note.strip()

    total = 0.0
    for a in att.answers:
        total += float(a.manual_score if a.manual_score is not None else (a.auto_score or 0.0))
    att.total_score = round(total, 2)
    att.status = "GRADED"
    db.commit()
    return {"ok": True, "total_score": att.total_score, "manual_score": ans.manual_score}


@router.get("/assignments/{assignment_id}/analytics")
def assignment_analytics(
    assignment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    assign = db.query(Assignment).filter(Assignment.id == assignment_id).first()
    if not assign:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài giao.")
    _assert_assignment_owner(assign, current_user)
    for a in assign.attempts:
        finalize_attempt_if_expired(db, a)
    submitted = [
        a for a in assign.attempts
        if a.status in ("SUBMITTED", "GRADED", "AUTO_SUBMITTED") and a.total_score is not None
    ]
    scores = [float(a.total_score) for a in submitted]
    bins = {"0-4": 0, "4-5.5": 0, "5.5-7": 0, "7-8.5": 0, "8.5-10": 0}
    for sc in scores:
        if sc < 4.0:
            bins["0-4"] += 1
        elif sc < 5.5:
            bins["4-5.5"] += 1
        elif sc < 7.0:
            bins["5.5-7"] += 1
        elif sc < 8.5:
            bins["7-8.5"] += 1
        else:
            bins["8.5-10"] += 1

    q_rates: list[dict[str, Any]] = []
    lesson_acc: dict[str, list[float]] = {}
    nlc_acc: dict[str, list[float]] = {}

    for q in sorted(assign.exam.questions, key=lambda x: x.order_index):
        earned_ratios: list[float] = []
        full_correct = 0
        for att in submitted:
            ans = next((x for x in att.answers if x.question_id == q.id), None)
            sc = float(ans.manual_score if (ans and ans.manual_score is not None) else (ans.auto_score or 0.0)) if ans else 0.0
            ratio = sc / max(0.01, float(q.points))
            earned_ratios.append(ratio)
            if ans and ans.is_correct:
                full_correct += 1
        avg_pct = round((sum(earned_ratios) / len(earned_ratios)) * 100, 1) if earned_ratios else 0.0
        q_rates.append({
            "order_index": q.order_index,
            "label": f"Câu {q.order_index}",
            "lesson": q.lesson,
            "q_type": q.q_type,
            "cognitive_level": q.cognitive_level,
            "correct_rate": avg_pct,
            "full_correct_count": full_correct,
        })
        lesson_acc.setdefault(q.lesson, []).extend(earned_ratios)
        for code in [c.strip() for c in (q.nlc_codes or "").split(",") if c.strip()]:
            nlc_acc.setdefault(code, []).extend(earned_ratios)

    lesson_mastery = [
        {"lesson": les, "avg_pct": round((sum(vals) / len(vals)) * 100, 1) if vals else 0.0}
        for les, vals in sorted(lesson_acc.items())
    ]
    nlc_mastery = [
        {"code": code, "avg_pct": round((sum(vals) / len(vals)) * 100, 1) if vals else 0.0}
        for code, vals in sorted(nlc_acc.items())
    ]

    return {
        "summary": {
            "submitted_count": len(submitted),
            "avg_score": round(sum(scores) / len(scores), 2) if scores else 0.0,
            "max_score": max(scores) if scores else 0.0,
            "min_score": min(scores) if scores else 0.0,
        },
        "score_distribution": bins,
        "question_rates": q_rates,
        "lesson_mastery": lesson_mastery,
        "nlc_mastery": nlc_mastery,
    }


@router.get("/assignments/{assignment_id}/export")
def export_assignment_scores(
    assignment_id: int,
    fmt: str = Query(default="xlsx"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    assign = db.query(Assignment).filter(Assignment.id == assignment_id).first()
    if not assign:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài giao.")
    _assert_assignment_owner(assign, current_user)

    attempts = (
        db.query(Attempt)
        .filter(Attempt.assignment_id == assignment_id)
        .order_by(Attempt.id.asc())
        .all()
    )
    for a in attempts:
        finalize_attempt_if_expired(db, a)
    headers = ["STT", "Mã HS", "Họ và tên", "Lớp", "Lần thi", "Trạng thái", "Tổng điểm", "Chuyển tab", "Thời gian nộp", "Nhận xét GV"]
    data_rows = []
    for idx, a in enumerate(attempts, 1):
        st = a.student
        data_rows.append([
            idx,
            _sanitize_spreadsheet_cell((st.student_code if st else "") or ""),
            _sanitize_spreadsheet_cell(st.full_name if st else ""),
            _sanitize_spreadsheet_cell(assign.classroom.name if assign.classroom else ""),
            a.attempt_no,
            a.status,
            a.total_score if a.total_score is not None else "",
            a.tab_switch_count,
            a.submitted_at.strftime("%Y-%m-%d %H:%M") if a.submitted_at else "",
            _sanitize_spreadsheet_cell(a.teacher_note or ""),
        ])

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if fmt.lower() == "csv":
        fname = f"BangDiem_BaiGiao{assignment_id}_{stamp}.csv"
        out_path = EXPORTS_DIR / fname
        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            writer.writerows(data_rows)
        return FileResponse(path=str(out_path), filename=fname, media_type="text/csv; charset=utf-8")

    fname = f"BangDiem_BaiGiao{assignment_id}_{stamp}.xlsx"
    out_path = EXPORTS_DIR / fname
    wb = Workbook()
    ws = wb.active
    ws.title = "BangDiem"
    ws.append([f"BẢNG ĐIỂM: {assign.title}"])
    ws.append([f"Lớp: {assign.classroom.name if assign.classroom else ''} | Đề: {assign.exam.code if assign.exam else ''}"])
    ws.append([])
    ws.append(headers)
    for r in data_rows:
        ws.append(r)
    wb.save(out_path)
    return FileResponse(
        path=str(out_path),
        filename=fname,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

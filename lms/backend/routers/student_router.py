"""Router Học sinh: Dashboard, Tham gia lớp, Phòng thi Focus Mode (chống lộ đáp án tuyệt đối) & Kết quả."""

from __future__ import annotations

import json
import random
import re
import threading
import time
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.auth import require_roles
from backend.code_grader import grade_code_submission, run_student_code_isolated
from backend.database import get_db
from backend.models import (
    Assignment,
    Attempt,
    AttemptAnswer,
    ClassRoom,
    PracticeLog,
    Question,
    StudyLesson,
    User,
    utcnow,
)
from backend.schemas import (
    BatchSaveDraftRequest,
    JoinClassRequest,
    RunCodeRequest,
    StartAttemptRequest,
)
from backend.scoring import grade_attempt_answers

router = APIRouter(prefix="/api/student", tags=["Student"])

_EXAM_RUN_RL_LOCK = threading.Lock()
_EXAM_RUN_BUCKETS: dict[int, list[float]] = {}
_EXAM_RUN_MAX_PER_MIN = 24


def _check_exam_code_run_rate_limit(student_id: int) -> None:
    now_ts = time.monotonic()
    cutoff = now_ts - 60.0
    with _EXAM_RUN_RL_LOCK:
        bucket = [t for t in _EXAM_RUN_BUCKETS.get(student_id, []) if t > cutoff]
        if len(bucket) >= _EXAM_RUN_MAX_PER_MIN:
            _EXAM_RUN_BUCKETS[student_id] = bucket
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Bạn bấm chạy thử code quá nhanh. Vui lòng đợi vài giây rồi thử lại.",
            )
        bucket.append(now_ts)
        _EXAM_RUN_BUCKETS[student_id] = bucket


def _remap_mcq_explanation_labels(explanation: str, inv_map: dict[str, str]) -> str:
    """
    Ánh xạ đồng thời nhãn phương án A/B/C/D trong lời giải thích sang nhãn hiển thị đã đảo
    của từng lượt thi (chống lỗi lời giải ghi 'khớp phương án A' khi đáp án đúng đã đảo sang C).
    """
    text = str(explanation or "")
    if not text or not inv_map:
        return text
    if all(k == v for k, v in inv_map.items()):
        return text

    pattern = re.compile(
        r"(\b(?:phương án|đáp án|lựa chọn|chọn)\s+)([A-D])\b|(->|→)\s*([A-D])\b",
        flags=re.IGNORECASE,
    )

    def _repl(m: re.Match[str]) -> str:
        if m.group(2):
            orig = m.group(2).upper()
            return f"{m.group(1)}{inv_map.get(orig, orig)}"
        arrow = m.group(3) or "->"
        orig = (m.group(4) or "").upper()
        return f"{arrow} {inv_map.get(orig, orig)}"

    return pattern.sub(_repl, text)


def finalize_attempt_if_expired(db: Session, attempt: Attempt) -> bool:
    if attempt.status == "IN_PROGRESS" and utcnow() >= attempt.deadline_at:
        attempt.status = "AUTO_SUBMITTED"
        attempt.submitted_at = utcnow()
        grade_attempt_answers(db, attempt)
        db.commit()
        return True
    return False


_finalize_attempt_if_expired = finalize_attempt_if_expired


@router.get("/dashboard")
def student_dashboard(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    now = utcnow()
    lessons_total = db.query(StudyLesson).count() or 17
    practice_logs = (
        db.query(PracticeLog)
        .filter(PracticeLog.student_id == current_user.id)
        .order_by(PracticeLog.created_at.desc())
        .all()
    )
    practiced_lessons = {p.lesson_code for p in practice_logs}

    attempts = (
        db.query(Attempt)
        .filter(Attempt.student_id == current_user.id)
        .order_by(Attempt.started_at.desc())
        .all()
    )
    for a in attempts:
        _finalize_attempt_if_expired(db, a)

    finished = [a for a in attempts if a.status in ("SUBMITTED", "GRADED", "AUTO_SUBMITTED") and a.total_score is not None]
    recent_scores = [float(a.total_score) for a in finished[:5]]
    avg_score = round(sum(recent_scores) / len(recent_scores), 2) if recent_scores else None

    # Bài kiểm tra đang mở / sắp đến hạn của lớp
    upcoming_assignments: list[dict[str, Any]] = []
    if current_user.class_id:
        assigns = (
            db.query(Assignment)
            .filter(Assignment.class_id == current_user.class_id, Assignment.close_at >= now)
            .order_by(Assignment.close_at.asc())
            .all()
        )
        for a in assigns:
            my_atts = [x for x in attempts if x.assignment_id == a.id]
            in_prog = next((x for x in my_atts if x.status == "IN_PROGRESS"), None)
            upcoming_assignments.append({
                "id": a.id,
                "title": a.title,
                "exam_code": a.exam.code if a.exam else "",
                "duration_min": a.duration_min,
                "open_at": a.open_at.isoformat(),
                "close_at": a.close_at.isoformat(),
                "max_attempts": a.max_attempts,
                "used_attempts": len(my_atts),
                "has_access_code": bool(a.access_code),
                "is_open": a.open_at <= now <= a.close_at,
                "in_progress_attempt_id": in_prog.id if in_prog else None,
            })

    # Gợi ý 2–3 bài học cần ôn lại dựa trên câu sai gần nhất (cả bài thi và tự luyện)
    wrong_by_lesson: dict[str, int] = {}
    for a in finished[:5]:
        for ans in a.answers:
            if ans.question and not ans.is_correct:
                wrong_by_lesson[ans.question.lesson] = wrong_by_lesson.get(ans.question.lesson, 0) + 1
    for p in practice_logs[:30]:
        if not p.is_correct:
            wrong_by_lesson[p.lesson_code] = wrong_by_lesson.get(p.lesson_code, 0) + 1

    recommended_lessons = []
    if wrong_by_lesson:
        top_les = sorted(wrong_by_lesson.items(), key=lambda x: -x[1])[:3]
        for lcode, cnt in top_les:
            sl = db.query(StudyLesson).filter(StudyLesson.lesson_code == lcode).first()
            recommended_lessons.append({
                "lesson_code": lcode,
                "title": sl.title if sl else lcode,
                "wrong_count": cnt,
            })
    else:
        for sl in db.query(StudyLesson).order_by(StudyLesson.order_index.asc()).limit(3).all():
            recommended_lessons.append({
                "lesson_code": sl.lesson_code,
                "title": sl.title,
                "wrong_count": 0,
            })

    return {
        "student": {
            "full_name": current_user.full_name,
            "student_code": current_user.student_code,
            "class_id": current_user.class_id,
            "class_name": current_user.classroom.name if current_user.classroom else None,
            "join_code": current_user.classroom.join_code if current_user.classroom else None,
        },
        "progress": {
            "practiced_lessons": len(practiced_lessons),
            "total_lessons": lessons_total,
            "progress_pct": round(len(practiced_lessons) / max(1, lessons_total) * 100, 1),
            "practice_count": len(practice_logs),
            "avg_recent_score": avg_score,
            "completed_exams": len(finished),
        },
        "upcoming_assignments": upcoming_assignments,
        "recommended_lessons": recommended_lessons,
        "recent_attempts": [
            {
                "attempt_id": a.id,
                "assignment_title": a.assignment.title if a.assignment else "",
                "status": a.status,
                "total_score": a.total_score,
                "submitted_at": a.submitted_at.isoformat() if a.submitted_at else None,
            }
            for a in finished[:5]
        ],
    }


@router.post("/join-class")
def join_class(
    payload: JoinClassRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    code = payload.join_code.strip().upper()
    cls = db.query(ClassRoom).filter(ClassRoom.join_code == code).first()
    if not cls:
        raise HTTPException(status_code=404, detail="Mã tham gia lớp không hợp lệ.")
    current_user.class_id = cls.id
    db.commit()
    return {"ok": True, "class_id": cls.id, "class_name": cls.name}


@router.get("/assignments")
def list_student_assignments(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    if not current_user.class_id:
        return {"assignments": []}
    now = utcnow()
    assigns = (
        db.query(Assignment)
        .filter(Assignment.class_id == current_user.class_id)
        .order_by(Assignment.open_at.desc())
        .all()
    )
    my_attempts = db.query(Attempt).filter(Attempt.student_id == current_user.id).all()
    out = []
    for a in assigns:
        atts = [x for x in my_attempts if x.assignment_id == a.id]
        for x in atts:
            _finalize_attempt_if_expired(db, x)
        in_prog = next((x for x in atts if x.status == "IN_PROGRESS"), None)
        latest_done = next(
            (x for x in sorted(atts, key=lambda z: z.id, reverse=True) if x.status != "IN_PROGRESS"),
            None,
        )
        state = "UPCOMING" if now < a.open_at else ("CLOSED" if now > a.close_at else "OPEN")
        out.append({
            "id": a.id,
            "title": a.title,
            "exam_title": a.exam.title if a.exam else "",
            "duration_min": a.duration_min,
            "total_points": a.exam.total_points if a.exam else 10.0,
            "open_at": a.open_at.isoformat(),
            "close_at": a.close_at.isoformat(),
            "state": state,
            "max_attempts": a.max_attempts,
            "used_attempts": len(atts),
            "has_access_code": bool(a.access_code),
            "show_result_mode": a.show_result_mode,
            "in_progress_attempt_id": in_prog.id if in_prog else None,
            "latest_attempt_id": latest_done.id if latest_done else None,
            "latest_score": latest_done.total_score if latest_done else None,
        })
    return {"assignments": out}


@router.post("/assignments/{assignment_id}/start")
def start_or_resume_attempt(
    assignment_id: int,
    payload: StartAttemptRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    assign = db.query(Assignment).filter(Assignment.id == assignment_id).first()
    if not assign:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài kiểm tra.")
    if current_user.class_id != assign.class_id:
        raise HTTPException(status_code=403, detail="Bạn không thuộc lớp được giao bài kiểm tra này.")

    now = utcnow()
    # Nếu có lượt đang làm chưa hết giờ -> tiếp tục lượt đó
    existing_in_prog = (
        db.query(Attempt)
        .filter(
            Attempt.assignment_id == assignment_id,
            Attempt.student_id == current_user.id,
            Attempt.status == "IN_PROGRESS",
        )
        .order_by(Attempt.id.desc())
        .first()
    )
    if existing_in_prog:
        if not _finalize_attempt_if_expired(db, existing_in_prog):
            return {"ok": True, "attempt_id": existing_in_prog.id, "resumed": True}

    if now < assign.open_at:
        raise HTTPException(status_code=400, detail="Bài kiểm tra chưa đến giờ mở.")
    if now > assign.close_at:
        raise HTTPException(status_code=400, detail="Bài kiểm tra đã hết hạn đóng bài.")
    if assign.access_code:
        entered = (payload.access_code if payload else "") or ""
        if entered.strip() != assign.access_code.strip():
            raise HTTPException(status_code=403, detail="Mã phòng thi không chính xác.")

    used_cnt = (
        db.query(Attempt)
        .filter(Attempt.assignment_id == assignment_id, Attempt.student_id == current_user.id)
        .count()
    )
    if used_cnt >= assign.max_attempts:
        raise HTTPException(status_code=400, detail=f"Bạn đã sử dụng hết {assign.max_attempts} lượt làm bài.")

    # Xáo trộn câu hỏi trong từng phần và đảo phương án MCQ độc lập theo thí sinh
    rng = random.Random(f"{assign.id}-{current_user.id}-{used_cnt + 1}-{now.timestamp()}")
    questions = sorted(assign.exam.questions, key=lambda x: x.order_index)
    if assign.shuffle_questions:
        ordered: list[Question] = []
        for qt in ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE"):
            grp = [q for q in questions if q.q_type == qt]
            rng.shuffle(grp)
            ordered.extend(grp)
        questions = ordered

    q_order = [q.id for q in questions]
    option_maps: dict[str, dict[str, str]] = {}
    if assign.shuffle_options:
        for q in questions:
            if q.q_type == "MCQ":
                orig_keys = ["A", "B", "C", "D"]
                shuf = list(orig_keys)
                rng.shuffle(shuf)
                # display_key -> orig_key
                option_maps[str(q.id)] = {disp: orig for disp, orig in zip(orig_keys, shuf)}

    deadline = min(now + timedelta(minutes=assign.duration_min), assign.close_at)
    att = Attempt(
        assignment_id=assign.id,
        student_id=current_user.id,
        attempt_no=used_cnt + 1,
        question_order_json=json.dumps(q_order),
        option_maps_json=json.dumps(option_maps),
        started_at=now,
        deadline_at=deadline,
        status="IN_PROGRESS",
    )
    db.add(att)
    db.commit()
    db.refresh(att)
    return {"ok": True, "attempt_id": att.id, "resumed": False}


@router.get("/attempts/{attempt_id}")
def get_attempt_exam_paper(
    attempt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    """
    Trả đề thi cho phòng thi Focus Mode.
    BẢO MẬT TUYỆT ĐỐI: KHÔNG trả correct_answer_json, explanation, sgk_evidence hay hidden test cases!
    """
    att = db.query(Attempt).filter(Attempt.id == attempt_id, Attempt.student_id == current_user.id).first()
    if not att:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt làm bài.")

    auto_sub = _finalize_attempt_if_expired(db, att)
    if att.status != "IN_PROGRESS":
        return {
            "attempt_id": att.id,
            "status": att.status,
            "auto_submitted": auto_sub,
            "total_score": att.total_score,
            "redirect_result": True,
        }

    q_order: list[int] = json.loads(att.question_order_json or "[]")
    opt_maps: dict[str, dict[str, str]] = json.loads(att.option_maps_json or "{}")
    q_by_id = {q.id: q for q in att.assignment.exam.questions}
    if not q_order:
        q_order = [q.id for q in sorted(att.assignment.exam.questions, key=lambda x: x.order_index)]

    saved_map = {a.question_id: json.loads(a.answer_json or "{}") for a in att.answers}

    paper_questions: list[dict[str, Any]] = []
    for display_idx, qid in enumerate(q_order, 1):
        q = q_by_id.get(qid)
        if not q:
            continue
        raw_opts = json.loads(q.options_json or "{}")
        if q.q_type == "MCQ" and str(qid) in opt_maps:
            omap = opt_maps[str(qid)]
            display_opts = {disp_k: raw_opts.get(orig_k, "") for disp_k, orig_k in omap.items()}
        else:
            display_opts = raw_opts

        public_tests: list[dict[str, Any]] = []
        if q.q_type == "ESSAY_CODE":
            raw_tcs = json.loads(q.test_cases_json or "[]")
            if isinstance(raw_tcs, dict) and raw_tcs.get("oracle_mode"):
                omode = str(raw_tcs.get("oracle_mode"))
                efn = str(raw_tcs.get("entry_function") or "")
                for tc in raw_tcs.get("visible_tests") or []:
                    if not isinstance(tc, dict):
                        continue
                    if omode == "function_call" and efn:
                        cargs = ", ".join(json.dumps(x, ensure_ascii=False) for x in (tc.get("call_args") or []))
                        inp_txt = f"{efn}({cargs})"
                        exp_txt = json.dumps(tc.get("expected_return"), ensure_ascii=False)
                    else:
                        vmap = tc.get("var_overrides") or {}
                        inp_txt = ", ".join(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in vmap.items()) or str(tc.get("stdin") or "")
                        exp_txt = str(tc.get("expected_stdout") or "")
                    public_tests.append({
                        "name": tc.get("name", "Test mẫu"),
                        "input": inp_txt,
                        "expected_output": exp_txt,
                    })
            elif isinstance(raw_tcs, list):
                for tc in raw_tcs:
                    if isinstance(tc, dict) and not tc.get("is_hidden", False):
                        public_tests.append({
                            "name": tc.get("name", "Test mẫu"),
                            "input": tc.get("input", ""),
                            "expected_output": tc.get("expected_output", ""),
                        })

        paper_questions.append({
            "question_id": q.id,
            "display_index": display_idx,
            "lesson": q.lesson,
            "q_type": q.q_type,
            "cognitive_level": q.cognitive_level,
            "points": q.points,
            "stem_html": q.stem_html,
            "code_snippet": q.code_snippet,
            "options": display_opts,
            "public_test_cases": public_tests,
            "saved_answer": saved_map.get(q.id, {}),
        })

    remaining_sec = max(0, int((att.deadline_at - utcnow()).total_seconds()))
    return {
        "attempt_id": att.id,
        "assignment_title": att.assignment.title,
        "exam_code": att.assignment.exam.code,
        "duration_min": att.assignment.duration_min,
        "total_points": att.assignment.exam.total_points,
        "status": att.status,
        "deadline_at": att.deadline_at.isoformat(),
        "server_now": utcnow().isoformat(),
        "remaining_sec": remaining_sec,
        "tab_switch_count": att.tab_switch_count,
        "questions": paper_questions,
    }


@router.post("/attempts/{attempt_id}/draft")
def save_attempt_draft(
    attempt_id: int,
    payload: BatchSaveDraftRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    att = db.query(Attempt).filter(Attempt.id == attempt_id, Attempt.student_id == current_user.id).first()
    if not att:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt làm bài.")
    if _finalize_attempt_if_expired(db, att) or att.status != "IN_PROGRESS":
        return {"ok": False, "auto_submitted": True, "status": att.status}

    valid_qids = {q.id for q in att.assignment.exam.questions}
    existing = {a.question_id: a for a in att.answers}
    for item in payload.answers:
        if item.question_id not in valid_qids:
            continue
        row = existing.get(item.question_id)
        if row is None:
            row = AttemptAnswer(
                attempt_id=att.id,
                question_id=item.question_id,
                answer_json=json.dumps(item.answer, ensure_ascii=False),
            )
            db.add(row)
            existing[item.question_id] = row
        else:
            row.answer_json = json.dumps(item.answer, ensure_ascii=False)
            row.updated_at = utcnow()

    if payload.tab_switch_count is not None and payload.tab_switch_count > att.tab_switch_count:
        att.tab_switch_count = int(payload.tab_switch_count)
    db.commit()
    remaining_sec = max(0, int((att.deadline_at - utcnow()).total_seconds()))
    return {"ok": True, "remaining_sec": remaining_sec, "saved_at": utcnow().isoformat()}


@router.post("/attempts/{attempt_id}/run-code")
def run_code_in_exam(
    attempt_id: int,
    payload: RunCodeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    """Chạy thử code Python trong phòng thi (chỉ chạy test công khai hoặc stdin tự nhập, KHÔNG lộ test ẩn)."""
    att = db.query(Attempt).filter(Attempt.id == attempt_id, Attempt.student_id == current_user.id).first()
    if not att:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt làm bài.")
    if _finalize_attempt_if_expired(db, att) or att.status != "IN_PROGRESS":
        raise HTTPException(status_code=400, detail="Bài thi đã hết giờ hoặc đã kết thúc.")
    _check_exam_code_run_rate_limit(current_user.id)

    if payload.question_id and not payload.stdin:
        q = db.query(Question).filter(
            Question.id == payload.question_id,
            Question.exam_id == att.assignment.exam_id,
        ).first()
        if q:
            raw_tcs = json.loads(q.test_cases_json or "[]")
            if isinstance(raw_tcs, dict) and raw_tcs.get("oracle_mode"):
                if raw_tcs.get("visible_tests"):
                    rep = grade_code_submission(payload.code, raw_tcs, max_points=q.points, include_hidden=False)
                    return {"mode": "public_tests", **rep}
            elif isinstance(raw_tcs, list):
                pub_cases = [tc for tc in raw_tcs if isinstance(tc, dict) and not tc.get("is_hidden", False)]
                if pub_cases:
                    rep = grade_code_submission(payload.code, pub_cases, max_points=q.points, include_hidden=False)
                    return {"mode": "public_tests", **rep}

    single = run_student_code_isolated(payload.code, stdin_text=payload.stdin)
    return {"mode": "custom_stdin", **single}


@router.post("/attempts/{attempt_id}/submit")
def submit_attempt(
    attempt_id: int,
    payload: BatchSaveDraftRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    att = db.query(Attempt).filter(Attempt.id == attempt_id, Attempt.student_id == current_user.id).first()
    if not att:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt làm bài.")
    if att.status != "IN_PROGRESS":
        return {"ok": True, "status": att.status, "total_score": att.total_score}

    if payload and payload.answers:
        valid_qids = {q.id for q in att.assignment.exam.questions}
        existing = {a.question_id: a for a in att.answers}
        for item in payload.answers:
            if item.question_id not in valid_qids:
                continue
            row = existing.get(item.question_id)
            if row is None:
                row = AttemptAnswer(
                    attempt_id=att.id,
                    question_id=item.question_id,
                    answer_json=json.dumps(item.answer, ensure_ascii=False),
                )
                db.add(row)
                existing[item.question_id] = row
            else:
                row.answer_json = json.dumps(item.answer, ensure_ascii=False)
        if payload.tab_switch_count is not None and payload.tab_switch_count > att.tab_switch_count:
            att.tab_switch_count = int(payload.tab_switch_count)
        db.flush()

    now = utcnow()
    att.status = "AUTO_SUBMITTED" if now > att.deadline_at + timedelta(seconds=10) else "SUBMITTED"
    att.submitted_at = now
    score = grade_attempt_answers(db, att)
    db.commit()
    return {"ok": True, "attempt_id": att.id, "status": att.status, "total_score": score}


@router.get("/attempts/{attempt_id}/result")
def get_attempt_result(
    attempt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    att = db.query(Attempt).filter(Attempt.id == attempt_id, Attempt.student_id == current_user.id).first()
    if not att:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài làm.")

    assign = att.assignment
    all_my_atts = (
        db.query(Attempt)
        .filter(Attempt.assignment_id == assign.id, Attempt.student_id == current_user.id)
        .all()
    )
    for other_att in all_my_atts:
        _finalize_attempt_if_expired(db, other_att)
    if att.status == "IN_PROGRESS":
        raise HTTPException(status_code=400, detail="Bài làm chưa được nộp.")

    mode = (assign.show_result_mode or "AFTER_CLOSE").upper()
    now = utcnow()
    completed_attempts = sum(1 for x in all_my_atts if x.status != "IN_PROGRESS")
    has_active_attempt = any(x.status == "IN_PROGRESS" for x in all_my_atts)
    used_attempts = completed_attempts
    max_attempts = max(1, int(assign.max_attempts or 1))
    is_before_close = (assign.close_at is None) or (now < assign.close_at)
    has_remaining_attempts = has_active_attempt or ((completed_attempts < max_attempts) and is_before_close)
    can_show_detail = (
        (mode == "IMMEDIATE")
        or (mode == "AFTER_CLOSE" and assign.close_at is not None and now >= assign.close_at)
    ) and (not has_remaining_attempts)

    q_order: list[int] = json.loads(att.question_order_json or "[]")
    opt_maps: dict[str, dict[str, str]] = json.loads(att.option_maps_json or "{}")
    q_by_id = {q.id: q for q in assign.exam.questions}
    if not q_order:
        q_order = [q.id for q in sorted(assign.exam.questions, key=lambda x: x.order_index)]
    ans_by_qid = {a.question_id: a for a in att.answers}

    nlc_acc: dict[str, list[float]] = {}
    items = []
    for display_idx, qid in enumerate(q_order, 1):
        q = q_by_id.get(qid)
        if not q:
            continue
        ans = ans_by_qid.get(qid)
        earned = float(ans.manual_score if (ans and ans.manual_score is not None) else (ans.auto_score or 0.0)) if ans else 0.0
        ratio = earned / max(0.01, float(q.points))
        for code in [c.strip() for c in (q.nlc_codes or "").split(",") if c.strip()]:
            nlc_acc.setdefault(code, []).append(ratio)

        raw_opts = json.loads(q.options_json or "{}")
        remapped_explanation = q.explanation or ""
        if q.q_type == "MCQ" and str(qid) in opt_maps:
            omap = opt_maps[str(qid)]
            display_opts = {disp_k: raw_opts.get(orig_k, "") for disp_k, orig_k in omap.items()}
            # Ánh xạ cả đáp án đúng lẫn lời giải sang nhãn hiển thị của thí sinh
            inv_map = {orig_k: disp_k for disp_k, orig_k in omap.items()}
            corr_orig = json.loads(q.correct_answer_json or "{}")
            display_corr = {"answer": inv_map.get(corr_orig.get("answer", ""), corr_orig.get("answer", ""))}
            remapped_explanation = _remap_mcq_explanation_labels(remapped_explanation, inv_map)
        else:
            display_opts = raw_opts
            display_corr = json.loads(q.correct_answer_json or "{}")

        row: dict[str, Any] = {
            "display_index": display_idx,
            "lesson": q.lesson,
            "q_type": q.q_type,
            "cognitive_level": q.cognitive_level,
            "nlc_codes": q.nlc_codes,
            "points": q.points,
            # Ẩn tuyệt đối is_correct & earned_score từng câu khi chưa được phép xem chi tiết
            # để ngăn dò đáp án từng câu qua các lượt thi còn lại!
            "earned_score": round(earned, 2) if can_show_detail else None,
            "is_correct": (bool(ans.is_correct) if ans else False) if can_show_detail else None,
            "student_answer": json.loads(ans.answer_json or "{}") if (ans and can_show_detail) else {},
            "teacher_feedback": (ans.teacher_feedback or "") if ans else "",
        }
        if can_show_detail:
            row.update({
                "stem_html": q.stem_html,
                "code_snippet": q.code_snippet,
                "options": display_opts,
                "correct_answer": display_corr,
                "explanation": remapped_explanation,
                "sgk_evidence": q.sgk_evidence,
                "code_output": ans.code_output if ans else "",
            })
        items.append(row)

    nlc_summary = (
        [
            {"code": c, "avg_pct": round(sum(v) / len(v) * 100, 1)}
            for c, v in sorted(nlc_acc.items())
        ]
        if can_show_detail
        else []
    )

    return {
        "attempt": {
            "id": att.id,
            "assignment_title": assign.title,
            "exam_title": assign.exam.title,
            "status": att.status,
            "total_score": att.total_score,
            "max_score": assign.exam.total_points,
            "submitted_at": att.submitted_at.isoformat() if att.submitted_at else None,
            "tab_switch_count": att.tab_switch_count,
            "teacher_note": att.teacher_note or "",
        },
        "show_result_mode": mode,
        "can_show_detail": can_show_detail,
        "has_remaining_attempts": has_remaining_attempts,
        "used_attempts": used_attempts,
        "max_attempts": max_attempts,
        "close_at": assign.close_at.isoformat() if assign.close_at else None,
        "nlc_summary": nlc_summary,
        "items": items,
    }


@router.get("/history")
def student_history(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("STUDENT")),
):
    atts = (
        db.query(Attempt)
        .filter(Attempt.student_id == current_user.id)
        .order_by(Attempt.started_at.desc())
        .all()
    )
    for a in atts:
        _finalize_attempt_if_expired(db, a)
    return {
        "attempts": [
            {
                "attempt_id": a.id,
                "assignment_id": a.assignment_id,
                "assignment_title": a.assignment.title if a.assignment else "",
                "attempt_no": a.attempt_no,
                "status": a.status,
                "total_score": a.total_score,
                "max_score": a.assignment.exam.total_points if (a.assignment and a.assignment.exam) else 10.0,
                "started_at": a.started_at.isoformat() if a.started_at else None,
                "submitted_at": a.submitted_at.isoformat() if a.submitted_at else None,
            }
            for a in atts
        ]
    }

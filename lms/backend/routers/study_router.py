"""Router Kho học liệu Bài 16–32 & Tự luyện nhanh có phản hồi kiểm chứng ngay."""

from __future__ import annotations

import json
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.auth import get_current_user
from backend.code_grader import run_student_code_isolated
from backend.core_adapter import (
    build_quick_practice_question,
    retrieve_sgk_snippets_readonly,
)
from backend.database import get_db
from backend.models import PracticeLog, StudyLesson, User
from backend.schemas import PracticeSubmitRequest, RunCodeRequest

router = APIRouter(prefix="/api/study", tags=["Study & Practice"])


@router.get("/lessons")
def list_study_lessons(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    lessons = db.query(StudyLesson).order_by(StudyLesson.order_index.asc()).all()
    logs = db.query(PracticeLog).filter(PracticeLog.student_id == current_user.id).all()
    by_lesson: dict[str, dict[str, int]] = {}
    for lg in logs:
        st = by_lesson.setdefault(lg.lesson_code, {"total": 0, "correct": 0})
        st["total"] += 1
        if lg.is_correct:
            st["correct"] += 1

    return {
        "lessons": [
            {
                "lesson_code": l.lesson_code,
                "title": l.title,
                "order_index": l.order_index,
                "nlc_codes": l.nlc_codes,
                "key_concepts": json.loads(l.key_concepts_json or "[]"),
                "practiced_count": by_lesson.get(l.lesson_code, {}).get("total", 0),
                "correct_count": by_lesson.get(l.lesson_code, {}).get("correct", 0),
            }
            for l in lessons
        ]
    }


@router.get("/lessons/{lesson_code}")
def get_lesson_detail(
    lesson_code: str,
    include_sgk: bool = Query(default=False),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    lesson = db.query(StudyLesson).filter(StudyLesson.lesson_code == lesson_code).first()
    if not lesson:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài học.")
    sgk_snippets = retrieve_sgk_snippets_readonly(lesson.lesson_code) if include_sgk else []
    return {
        "lesson_code": lesson.lesson_code,
        "title": lesson.title,
        "order_index": lesson.order_index,
        "summary_md": lesson.summary_md,
        "key_concepts": json.loads(lesson.key_concepts_json or "[]"),
        "sample_code": lesson.sample_code,
        "nlc_codes": lesson.nlc_codes,
        "sgk_snippets": sgk_snippets,
    }


@router.post("/practice/question")
def generate_practice_item(
    lesson_code: str = Query(default="Bài 19"),
    cognitive_level: str = Query(default="TH"),
    q_type: str = Query(default="MCQ"),
    _user: User = Depends(get_current_user),
):
    try:
        return build_quick_practice_question(
            lesson=lesson_code,
            cognitive_level=cognitive_level.upper(),
            q_type=q_type.upper(),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Không sinh được câu tự luyện: {exc}")


@router.post("/practice/submit")
def submit_practice_log(
    payload: PracticeSubmitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    log = PracticeLog(
        student_id=current_user.id,
        lesson_code=payload.lesson_code.strip(),
        cognitive_level=payload.cognitive_level.strip().upper(),
        q_type=payload.q_type.strip().upper(),
        is_correct=bool(payload.is_correct),
        score=float(payload.score),
    )
    db.add(log)
    db.commit()
    return {"ok": True, "log_id": log.id}


@router.post("/run-code")
def run_study_sandbox(
    payload: RunCodeRequest,
    _user: User = Depends(get_current_user),
):
    return run_student_code_isolated(payload.code, stdin_text=payload.stdin)

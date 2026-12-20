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
    current_user: User = Depends(get_current_user),
):
    """
    Endpoint tương thích ngược đã được nâng cấp bảo mật qua `Vault B` Socratic:
    - Chặn 100% lỗi lộ đáp án plaintext xuống trình duyệt trước khi làm bài.
    - Chặn 100% lỗi tráo bài học ngầm (`Bài 31 -> Bài 26`).
    """
    from student_module.api.lms_bridge_router import (
        SocraticStartRequest,
        start_socratic_session,
    )

    started = start_socratic_session(
        SocraticStartRequest(
            lesson_code=lesson_code,
            q_type=q_type.upper(),
            cognitive_level=cognitive_level.upper(),
            force_new=True,
        ),
        current_user=current_user,
    )
    pub = started["item"]
    q_public: dict = {}
    if pub["loai_cau_hoi"] == "MCQ":
        q_public = {"cau_hoi": pub["stem"], **dict(pub.get("choices") or {})}
    elif pub["loai_cau_hoi"] == "TRUE_FALSE":
        q_public = {
            "cau_hoi_chung": pub["stem"],
            **{k: {"menh_de": v} for k, v in (pub.get("tf_statements") or {}).items()},
        }
    elif pub["loai_cau_hoi"] == "SHORT_ANSWER":
        q_public = {"cau_hoi": pub["stem"]}
    else:
        q_public = {
            "tinh_huong": pub.get("tinh_huong", ""),
            "yeu_cau_hoc_sinh": pub.get("yeu_cau_hoc_sinh", ""),
            "visible_tests": pub.get("visible_tests", []),
        }
    return {
        "lesson": pub["bai_hoc"],
        "q_type": pub["loai_cau_hoi"],
        "cognitive_level": pub["muc_do"],
        "blueprint_id": pub["blueprint_id"],
        "content_uid": pub["content_uid"],
        "session_id": started["session"]["session_id"],
        "question_json": q_public,
    }


@router.post("/practice/submit")
def submit_practice_log(
    payload: PracticeSubmitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Khóa lỗ hổng giả mạo điểm từ Client (Client-Side Score Spoofing):
    Bắt buộc chấm qua `/api/socratic/session/submit` có kiểm chứng đáp án ở Server.
    """
    raise HTTPException(
        status_code=400,
        detail="Endpoint ghi điểm trực tiếp từ client đã bị khóa bảo mật. Vui lòng nộp bài qua /api/socratic/session/submit để chấm kiểm chứng ở Server.",
    )


@router.post("/run-code")
def run_study_sandbox(
    payload: RunCodeRequest,
    _user: User = Depends(get_current_user),
):
    return run_student_code_isolated(payload.code, stdin_text=payload.stdin)

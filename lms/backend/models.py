"""Mô hình cơ sở dữ liệu SQLAlchemy cho TinHoc10 LMS."""

from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from backend.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String(120), nullable=False)
    email = Column(String(160), unique=True, index=True, nullable=False)
    student_code = Column(String(40), index=True, nullable=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default="STUDENT")  # ADMIN | TEACHER | STUDENT
    class_id = Column(Integer, ForeignKey("classes.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)

    classroom = relationship("ClassRoom", back_populates="students", foreign_keys=[class_id])


class ClassRoom(Base):
    __tablename__ = "classes"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(80), nullable=False)
    grade = Column(String(20), nullable=False, default="10")
    join_code = Column(String(24), unique=True, index=True, nullable=False)
    teacher_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    academic_year = Column(String(30), nullable=False, default="2025-2026")
    created_at = Column(DateTime, default=utcnow, nullable=False)

    teacher = relationship("User", foreign_keys=[teacher_id])
    students = relationship("User", back_populates="classroom", foreign_keys=[User.class_id])
    assignments = relationship("Assignment", back_populates="classroom", cascade="all, delete-orphan")


class GenerationJob(Base):
    __tablename__ = "generation_jobs"

    id = Column(Integer, primary_key=True, index=True)
    teacher_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status = Column(String(20), nullable=False, default="PENDING")  # PENDING | RUNNING | DONE | FAILED
    progress_pct = Column(Integer, nullable=False, default=0)
    status_message = Column(String(255), nullable=False, default="Đang chờ hàng đợi AI...")
    config_json = Column(Text, nullable=False, default="{}")  # TUYỆT ĐỐI không lưu api_key
    engine_used = Column(String(120), nullable=False, default="Local Ollama: llama3.2_tinhoc10")
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="SET NULL"), nullable=True)
    error_text = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    finished_at = Column(DateTime, nullable=True)


class Exam(Base):
    __tablename__ = "exams"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    code = Column(String(40), unique=True, index=True, nullable=False)
    duration_min = Column(Integer, nullable=False, default=45)
    total_points = Column(Float, nullable=False, default=10.0)
    matrix_json = Column(Text, nullable=False, default="{}")
    engine_used = Column(String(160), nullable=False, default="Local Ollama: llama3.2_tinhoc10")
    status = Column(String(20), nullable=False, default="DRAFT")  # DRAFT | PUBLISHED | ARCHIVED
    teacher_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    teacher = relationship("User", foreign_keys=[teacher_id])
    questions = relationship(
        "Question",
        back_populates="exam",
        cascade="all, delete-orphan",
        order_by="Question.order_index",
    )
    assignments = relationship("Assignment", back_populates="exam", cascade="all, delete-orphan")


class Question(Base):
    __tablename__ = "questions"

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    order_index = Column(Integer, nullable=False, default=1)
    lesson = Column(String(80), nullable=False, default="Bài 19")
    q_type = Column(String(20), nullable=False, default="MCQ")  # MCQ | TRUE_FALSE | SHORT_ANSWER | ESSAY_CODE
    cognitive_level = Column(String(10), nullable=False, default="TH")  # NB | TH | VD
    nlc_codes = Column(String(120), nullable=False, default="CC4")
    rubric_json = Column(Text, nullable=False, default="{}")
    points = Column(Float, nullable=False, default=0.25)
    stem_html = Column(Text, nullable=False, default="")
    code_snippet = Column(Text, nullable=False, default="")
    options_json = Column(Text, nullable=False, default="{}")
    correct_answer_json = Column(Text, nullable=False, default="{}")
    explanation = Column(Text, nullable=False, default="")
    sgk_evidence = Column(Text, nullable=False, default="")
    test_cases_json = Column(Text, nullable=False, default="[]")
    # Telemetry thẩm định Giáo viên (Human-in-the-Loop — tương thích ngược 100% qua auto-migration)
    review_status = Column(String(24), nullable=False, default="CHO_DUYET")  # CHO_DUYET | DA_DUYET | REVISE | REJECT
    reject_reason = Column(String(120), nullable=False, default="")
    edit_distance = Column(Integer, nullable=False, default=0)
    review_dwell_sec = Column(Float, nullable=False, default=0.0)
    ai_draft_snapshot_json = Column(Text, nullable=False, default="")

    exam = relationship("Exam", back_populates="questions")


class Assignment(Base):
    __tablename__ = "assignments"

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    class_id = Column(Integer, ForeignKey("classes.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(200), nullable=False)
    open_at = Column(DateTime, nullable=False)
    close_at = Column(DateTime, nullable=False)
    duration_min = Column(Integer, nullable=False, default=45)
    max_attempts = Column(Integer, nullable=False, default=1)
    shuffle_questions = Column(Boolean, nullable=False, default=True)
    shuffle_options = Column(Boolean, nullable=False, default=True)
    show_result_mode = Column(String(20), nullable=False, default="AFTER_CLOSE")  # IMMEDIATE | AFTER_CLOSE | SCORE_ONLY
    access_code = Column(String(40), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    exam = relationship("Exam", back_populates="assignments")
    classroom = relationship("ClassRoom", back_populates="assignments")
    attempts = relationship("Attempt", back_populates="assignment", cascade="all, delete-orphan")


class Attempt(Base):
    __tablename__ = "attempts"

    id = Column(Integer, primary_key=True, index=True)
    assignment_id = Column(Integer, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    attempt_no = Column(Integer, nullable=False, default=1)
    question_order_json = Column(Text, nullable=False, default="[]")
    option_maps_json = Column(Text, nullable=False, default="{}")
    started_at = Column(DateTime, default=utcnow, nullable=False)
    deadline_at = Column(DateTime, nullable=False)
    submitted_at = Column(DateTime, nullable=True)
    status = Column(String(24), nullable=False, default="IN_PROGRESS")  # IN_PROGRESS | SUBMITTED | GRADED | AUTO_SUBMITTED
    total_score = Column(Float, nullable=True)
    tab_switch_count = Column(Integer, nullable=False, default=0)
    teacher_note = Column(Text, nullable=True)

    assignment = relationship("Assignment", back_populates="attempts")
    student = relationship("User", foreign_keys=[student_id])
    answers = relationship("AttemptAnswer", back_populates="attempt", cascade="all, delete-orphan")


class AttemptAnswer(Base):
    __tablename__ = "attempt_answers"

    id = Column(Integer, primary_key=True, index=True)
    attempt_id = Column(Integer, ForeignKey("attempts.id", ondelete="CASCADE"), nullable=False, index=True)
    question_id = Column(Integer, ForeignKey("questions.id", ondelete="CASCADE"), nullable=False, index=True)
    answer_json = Column(Text, nullable=False, default="{}")
    auto_score = Column(Float, nullable=True)
    manual_score = Column(Float, nullable=True)
    is_correct = Column(Boolean, nullable=True)
    code_output = Column(Text, nullable=True)
    test_report_json = Column(Text, nullable=True)
    teacher_feedback = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    attempt = relationship("Attempt", back_populates="answers")
    question = relationship("Question")


class StudyLesson(Base):
    __tablename__ = "study_lessons"

    id = Column(Integer, primary_key=True, index=True)
    lesson_code = Column(String(20), unique=True, index=True, nullable=False)  # Bài 16 .. Bài 32
    title = Column(String(200), nullable=False)
    order_index = Column(Integer, nullable=False, default=16)
    summary_md = Column(Text, nullable=False, default="")
    key_concepts_json = Column(Text, nullable=False, default="[]")
    sample_code = Column(Text, nullable=False, default="")
    nlc_codes = Column(String(100), nullable=False, default="CC4")


class PracticeLog(Base):
    __tablename__ = "practice_logs"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lesson_code = Column(String(20), nullable=False, index=True)
    cognitive_level = Column(String(10), nullable=False, default="TH")
    q_type = Column(String(20), nullable=False, default="MCQ")
    is_correct = Column(Boolean, nullable=False, default=False)
    score = Column(Float, nullable=False, default=0.0)
    created_at = Column(DateTime, default=utcnow, nullable=False)

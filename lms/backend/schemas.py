"""Pydantic schemas cho toàn bộ REST API của TinHoc10 LMS."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field


# --- AUTH ---
class LoginRequest(BaseModel):
    email: str
    password: str


class RegisterStudentRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    email: str
    password: str = Field(..., min_length=6, max_length=100)
    student_code: Optional[str] = None
    join_code: Optional[str] = None


# --- EXAM STUDIO & GENERATION ---
class CloudLLMConfigInput(BaseModel):
    backend: str = "ollama"  # ollama | cloud
    base_url: str = ""
    api_key: str = ""
    model_id: str = ""
    fallback_local: bool = True


class GenerateExamRequest(BaseModel):
    title: str = "Đề kiểm tra Tin học 10 – Chủ đề F"
    preset: str = "45p"  # 15p | 45p | custom
    duration_min: int = 45
    lessons: list[str] = Field(default_factory=list)
    levels: list[str] = Field(default_factory=lambda: ["NB", "TH", "VD"])
    counts: dict[str, int] = Field(default_factory=lambda: {"MCQ": 8, "TRUE_FALSE": 4, "SHORT_ANSWER": 4, "ESSAY_CODE": 2})
    point_overrides: Optional[dict[str, float]] = None
    generation_mode: str = "neuro_symbolic"  # neuro_symbolic | seed_mutation | dynamic_batch
    llm_config: Optional[CloudLLMConfigInput] = None


class QuestionUpdateRequest(BaseModel):
    lesson: Optional[str] = None
    cognitive_level: Optional[str] = None
    points: Optional[float] = None
    stem_html: Optional[str] = None
    code_snippet: Optional[str] = None
    options: Optional[dict[str, Any]] = None
    correct_answer: Optional[dict[str, Any]] = None
    explanation: Optional[str] = None
    sgk_evidence: Optional[str] = None
    nlc_codes: Optional[str] = None
    test_cases: Optional[list[dict[str, Any]]] = None
    review_dwell_sec: Optional[float] = Field(default=None, ge=0.0, le=7200.0)


class QuestionReviewRequest(BaseModel):
    action: str = Field(..., description="APPROVE | REJECT")
    reject_reason: str = Field(default="", max_length=120)
    review_dwell_sec: float = Field(default=0.0, ge=0.0, le=7200.0)
    auto_regenerate: bool = False
    llm_config: Optional[CloudLLMConfigInput] = None


class RegenerateQuestionRequest(BaseModel):
    llm_config: Optional[CloudLLMConfigInput] = None
    review_dwell_sec: Optional[float] = Field(default=None, ge=0.0, le=7200.0)


class ExamStatusUpdateRequest(BaseModel):
    title: Optional[str] = None
    duration_min: Optional[int] = None
    status: Optional[str] = None  # DRAFT | PUBLISHED | ARCHIVED
    review_dwell_sec: Optional[float] = Field(default=None, ge=0.0, le=7200.0)


# --- CLASSES & ASSIGNMENTS ---
class ClassCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    grade: str = "10"
    academic_year: str = "2025-2026"


class JoinClassRequest(BaseModel):
    join_code: str


class AssignmentCreateRequest(BaseModel):
    exam_id: int
    class_id: int
    title: str = Field(..., min_length=2, max_length=200)
    open_at: datetime
    close_at: datetime
    duration_min: int = 45
    max_attempts: int = 1
    shuffle_questions: bool = True
    shuffle_options: bool = True
    show_result_mode: str = "AFTER_CLOSE"  # IMMEDIATE | AFTER_CLOSE | SCORE_ONLY
    access_code: Optional[str] = None


# --- STUDENT EXAM & CODE RUNNER ---
class StartAttemptRequest(BaseModel):
    access_code: Optional[str] = None


class SaveAnswerRequest(BaseModel):
    question_id: int
    answer: dict[str, Any] = Field(default_factory=dict)


class BatchSaveDraftRequest(BaseModel):
    answers: list[SaveAnswerRequest] = Field(default_factory=list)
    tab_switch_count: Optional[int] = None


class RunCodeRequest(BaseModel):
    question_id: Optional[int] = None
    code: str
    stdin: str = ""


class ManualGradeRequest(BaseModel):
    manual_score: float = Field(..., ge=0.0)
    teacher_feedback: str = ""
    teacher_note: Optional[str] = None


# --- STUDY PRACTICE ---
class PracticeSubmitRequest(BaseModel):
    lesson_code: str
    cognitive_level: str = "TH"
    q_type: str = "MCQ"
    is_correct: bool
    score: float = 0.0


# --- ADMIN ---
class AdminCreateUserRequest(BaseModel):
    full_name: str
    email: str
    password: str = Field(..., min_length=6)
    role: str = "TEACHER"  # ADMIN | TEACHER | STUDENT
    student_code: Optional[str] = None
    class_id: Optional[int] = None


class AdminResetPasswordRequest(BaseModel):
    new_password: str = Field(..., min_length=6)

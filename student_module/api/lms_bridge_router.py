# -*- coding: utf-8 -*-
"""
Cầu nối REST API FastAPI (`student_module/api/lms_bridge_router.py`):
Hợp nhất 100% phân hệ `student_module/` (Ý tưởng 2: Gia sư Socratic 3 tầng `S0–S6` có
`Attempt-Gating` + `ThreeLayerLeakFilter` + `Transfer Task`; Ý tưởng 6A/6B: `SecurityASTGate` +
`SubprocessSandbox` 4 lớp + `PoolBuildOracle` + `Pelánek Elo` + `PrerequisiteDAG` + `SUS/TAM SPSS`)
lên nền tảng Web FastAPI `TinHoc10_LMS` (`lms/backend/main.py`).

Tuân thủ nghiêm ngặt:
- Điều 20 Nghị định 13/2023/NĐ-CP: ánh xạ 1 chiều `(user.class_id, user.id) -> HS_C{class_id}_{id:04d}`,
  tuyệt đối không lưu Họ tên / Email học sinh vào `student_telemetry.db` hay tệp SPSS.
- Cô lập tuyệt đối `SecretEnvelope`: 0% rò rỉ đáp án xuống trình duyệt ở mọi trạng thái `S0–S5`.
- Đồng bộ `PracticeLog` sang `lms.db` để Dashboard Giáo viên và badge `practiced_count` luôn nhất quán.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

# Chuẩn hóa kép sys.path hỗ trợ cả khi chạy từ `Start_TinHoc10_LMS.bat` (`cwd = lms/`)
# lẫn khi chạy `unittest` từ thư mục gốc `NCKH_A.I_Sinhde_Auto/`.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_LMS_DIR = _REPO_ROOT / "lms"
for _path_cand in (_REPO_ROOT, _LMS_DIR):
    if _path_cand.exists() and str(_path_cand) not in sys.path:
        sys.path.insert(0, str(_path_cand))

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.auth import get_current_user, require_roles
from backend.code_grader import grade_code_submission
from backend.database import get_db
from backend.models import Assignment, Attempt, PracticeLog, User, utcnow
from backend.scoring import score_mcq, score_short_answer, score_true_false_2025

from student_module.adaptive.mastery_engine import MasteryEngine
from student_module.adaptive.recommender import (
    AdaptiveRecommender,
    LESSON_DAG,
    LESSON_SHORT_TITLES,
    NLC_DAG,
)
from student_module.config import (
    StudentModuleConfig,
    VALID_DIFFICULTIES,
    VALID_LESSONS,
    VALID_NLC_CODES,
    VALID_QUESTION_TYPES,
    load_config,
)
from student_module.data_access.pool_build_oracle import PoolBuildOracle
from student_module.data_access.question_vault import QuestionVault
from student_module.data_access.sgk_store import SGKStore
from student_module.data_access.storage import RateLimitExceededError, TelemetryStorage
from student_module.inference.adapter import create_inference_adapter
from student_module.inference.vram_lock import VRAMCoordinator
from student_module.sandbox.ast_gate import SecurityASTGate
from student_module.sandbox.auto_grader import AutoGrader
from student_module.sandbox.executor import SubprocessSandbox
from student_module.schemas.models import HintSessionState, PublicItemDTO
from student_module.schemas.normalizer import (
    SchemaNormalizer,
    clean_sgk_ocr_artifacts,
    load_nlc_labels,
    normalize_difficulty,
    normalize_lesson,
    normalize_question_type,
)
from student_module.tutoring.state_machine import (
    MAX_CONCEPTUAL_QUESTIONS,
    SocraticStateMachine,
    StateTransitionError,
    TERMINAL_STATES,
)
from student_module.tutoring.tutor_service import TutorService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/socratic", tags=["StudentModule_2_6"])

_FORBIDDEN_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "dap_an",
        "dap_an_ngan",
        "dap_an_mau",
        "tf_truth_map",
        "hidden_tests",
        "verified_explanation",
        "verified_tf_explanations",
    }
)


def resolve_student_pseudonym(user: User) -> str:
    """
    Ánh xạ một chiều tài khoản LMS sang mã giả danh nghiên cứu chuẩn Điều 20 NĐ 13/2023/NĐ-CP:
    `HS_C{class_id}_{user.id:04d}` -> 0% họ tên hay email đi vào `student_telemetry.db` hoặc SPSS.
    """
    cls_num = int(user.class_id or 0)
    uid_num = int(user.id or 0)
    return f"HS_C{cls_num}_{uid_num:04d}"


def _assert_zero_secret_leak(obj: Any, path: str = "root") -> None:
    """Kiểm chứng fail-closed tại biên API: cấm tuyệt đối mọi khóa thuộc `SecretEnvelope`."""
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            key_str = str(k)
            if key_str in _FORBIDDEN_SECRET_KEYS:
                raise RuntimeError(
                    f"CRITICAL SECURITY VIOLATION: Phát hiện khóa bí mật '{key_str}' tại '{path}'!"
                )
            _assert_zero_secret_leak(v, f"{path}.{key_str}")
    elif isinstance(obj, (list, tuple)):
        for idx, elem in enumerate(obj):
            _assert_zero_secret_leak(elem, f"{path}[{idx}]")


def _compute_ui_hints(
    session: HintSessionState,
    sm: SocraticStateMachine,
    *,
    has_transfer_variant: bool = True,
) -> dict[str, Any]:
    can_t1, msg_t1 = sm.can_request_hint(session, 1)
    can_t2, msg_t2 = sm.can_request_hint(session, 2)
    can_t3, msg_t3 = sm.can_request_hint(session, 3)
    can_ask, msg_ask = sm.can_ask_conceptual_question(session)
    is_terminal = session.state in TERMINAL_STATES
    return {
        "is_terminal": is_terminal,
        "can_submit": not is_terminal,
        "can_hint_tier1": can_t1,
        "hint_tier1_reason": msg_t1,
        "can_hint_tier2": can_t2,
        "hint_tier2_reason": msg_t2,
        "can_hint_tier3": can_t3,
        "hint_tier3_reason": msg_t3,
        "can_ask_concept": can_ask,
        "ask_concept_reason": msg_ask,
        "conceptual_remaining": max(0, MAX_CONCEPTUAL_QUESTIONS - int(session.conceptual_questions_used)),
        "can_request_transfer": bool((is_terminal or session.transfer_required) and has_transfer_variant),
    }


def _clean_verified_solution_ocr(sol: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if sol is None or not isinstance(sol, dict):
        return sol
    cleaned = dict(sol)
    for k in ("trich_dan_sgk", "verified_explanation"):
        if k in cleaned and isinstance(cleaned[k], str):
            cleaned[k] = clean_sgk_ocr_artifacts(cleaned[k])
    for map_k in ("tf_explanations", "verified_tf_explanations"):
        if isinstance(cleaned.get(map_k), dict):
            cleaned[map_k] = {
                sk: clean_sgk_ocr_artifacts(sv) if isinstance(sv, str) else sv
                for sk, sv in cleaned[map_k].items()
            }
    return cleaned


def _clean_hint_dict_ocr(hint_dict: dict[str, Any]) -> dict[str, Any]:
    out = dict(hint_dict)
    if isinstance(out.get("text"), str):
        out["text"] = clean_sgk_ocr_artifacts(out["text"])
    return out


def _serialize_public_item(pub: PublicItemDTO) -> dict[str, Any]:
    d = pub.to_dict()
    d["stem"] = clean_sgk_ocr_artifacts(d.get("stem", ""))
    d["tinh_huong"] = clean_sgk_ocr_artifacts(d.get("tinh_huong", ""))
    d["yeu_cau_hoc_sinh"] = clean_sgk_ocr_artifacts(d.get("yeu_cau_hoc_sinh", ""))
    if isinstance(d.get("choices"), dict):
        d["choices"] = {k: clean_sgk_ocr_artifacts(v) for k, v in d["choices"].items()}
    if isinstance(d.get("tf_statements"), dict):
        d["tf_statements"] = {k: clean_sgk_ocr_artifacts(v) for k, v in d["tf_statements"].items()}
    _assert_zero_secret_leak(d, "public_item")
    return d


class LMSStudentBridge:
    """Singleton điều phối trọn bộ dịch vụ `student_module` trên FastAPI `TinHoc10_LMS`."""

    def __init__(self, config: Optional[StudentModuleConfig] = None) -> None:
        cfg = config or load_config(repo_root=_REPO_ROOT)
        self.config = cfg
        self.normalizer = SchemaNormalizer(cfg.ma_tran_path, cfg.glossary_path)
        self.vault = QuestionVault(config=cfg, normalizer=self.normalizer)
        self.sgk_store = SGKStore(
            glossary_path=cfg.glossary_path,
            chroma_sqlite_path=cfg.chroma_sqlite_path,
        )
        self.storage = TelemetryStorage(db_path=cfg.telemetry_db_path)
        self.mastery_engine = MasteryEngine(
            storage=self.storage,
            normalizer=self.normalizer,
            model_type="elo_pelanek",
        )
        self.bkt_engine = MasteryEngine(
            storage=self.storage,
            normalizer=self.normalizer,
            model_type="bkt",
        )
        self.recommender = AdaptiveRecommender(
            vault=self.vault,
            mastery_engine=self.mastery_engine,
            storage=self.storage,
        )
        self.vram_coord = VRAMCoordinator(
            lock_file_path=cfg.vram_lock_path,
            acquire_timeout_sec=cfg.vram_acquire_timeout_sec,
        )
        self.adapter = create_inference_adapter(
            config=cfg,
            vram_coordinator=self.vram_coord,
            sgk_store=self.sgk_store,
        )
        self.ast_gate = SecurityASTGate()
        self.sandbox = SubprocessSandbox(ast_gate=self.ast_gate)
        self.grader = AutoGrader(sandbox=self.sandbox, ast_gate=self.ast_gate)
        self.oracle = PoolBuildOracle(sandbox=self.sandbox, ast_gate=self.ast_gate)
        self.tutor = TutorService(
            config=cfg,
            vault=self.vault,
            sgk_store=self.sgk_store,
            storage=self.storage,
            mastery_engine=self.mastery_engine,
            grader=self.grader,
            adapter=self.adapter,
            vram_coordinator=self.vram_coord,
        )


_BRIDGE_LOCK = threading.RLock()
_BRIDGE_SINGLETON: Optional[LMSStudentBridge] = None


def get_lms_student_bridge() -> LMSStudentBridge:
    global _BRIDGE_SINGLETON
    with _BRIDGE_LOCK:
        if _BRIDGE_SINGLETON is None:
            _BRIDGE_SINGLETON = LMSStudentBridge()
        else:
            _BRIDGE_SINGLETON.vault.reload_if_changed()
        return _BRIDGE_SINGLETON


def reset_lms_student_bridge_for_tests(
    config: Optional[StudentModuleConfig] = None,
) -> Optional[LMSStudentBridge]:
    """Hỗ trợ kiểm thử tích hợp cô lập trên CSDL tạm thời (0 ghi đè dữ liệu thật)."""
    global _BRIDGE_SINGLETON
    with _BRIDGE_LOCK:
        if _BRIDGE_SINGLETON is not None:
            try:
                _BRIDGE_SINGLETON.storage.close()
            except Exception:
                pass
        _BRIDGE_SINGLETON = LMSStudentBridge(config=config) if config is not None else None
        return _BRIDGE_SINGLETON


# ---------------------------------------------------------------------------
# PYDANTIC REQUEST SCHEMAS
# ---------------------------------------------------------------------------
class SocraticStartRequest(BaseModel):
    lesson_code: str = "Bài 19"
    q_type: str = "MCQ"
    cognitive_level: str = "TH"
    content_uid: Optional[str] = None
    force_new: bool = True


class SocraticSubmitRequest(BaseModel):
    content_uid: str
    submission: Any
    dwell_sec: float = Field(default=0.0, ge=0.0, le=7200.0)


class SocraticHintRequest(BaseModel):
    content_uid: str
    target_tier: int = Field(..., ge=1, le=3)


class SocraticConceptAskRequest(BaseModel):
    content_uid: str
    question_text: str = Field(..., min_length=2, max_length=600)


class SocraticTransferRequest(BaseModel):
    content_uid: str
    start_immediately: bool = True


class SocraticSandboxRunRequest(BaseModel):
    code: str
    stdin: str = ""


class SocraticSurveySubmitRequest(BaseModel):
    sus_answers: list[int] = Field(..., min_length=10, max_length=10)
    tam_pu: list[int] = Field(..., min_length=3, max_length=3)
    tam_peou: list[int] = Field(..., min_length=3, max_length=3)
    tam_socratic: list[int] = Field(..., min_length=3, max_length=3)
    tam_bi: list[int] = Field(..., min_length=2, max_length=2)
    cohort_tag: str = "THPT_10_PILOT"
    assignment_id: str = ""
    open_feedback: str = ""


# ---------------------------------------------------------------------------
# 10 REST ENDPOINTS (/api/socratic/*)
# ---------------------------------------------------------------------------
@router.get("/catalog")
def get_socratic_catalog(
    _user: User = Depends(get_current_user),
):
    """
    Trả ma trận câu hỏi thực có trong `Vault B` (đã kiểm duyệt & cô lập khỏi `Vault A`)
    theo từng cặp `(Bài 16..32 × 4 dạng đề)` để UI khóa các cặp không tồn tại,
    triệt tiêu 100% lỗi tráo ngầm `Bài 31 -> Bài 26`.
    """
    bridge = get_lms_student_bridge()
    items = bridge.vault.get_public_items()
    matrix: dict[str, dict[str, int]] = {
        les: {qt: 0 for qt in VALID_QUESTION_TYPES} for les in VALID_LESSONS
    }
    by_level: dict[str, dict[str, int]] = {
        les: {lv: 0 for lv in VALID_DIFFICULTIES} for les in VALID_LESSONS
    }
    for it in items:
        if it.bai_hoc in matrix and it.loai_cau_hoi in matrix[it.bai_hoc]:
            matrix[it.bai_hoc][it.loai_cau_hoi] += 1
        if it.bai_hoc in by_level and it.muc_do in by_level[it.bai_hoc]:
            by_level[it.bai_hoc][it.muc_do] += 1

    lessons_info = []
    for les in VALID_LESSONS:
        t_counts = matrix[les]
        avail_types = [qt for qt in VALID_QUESTION_TYPES if t_counts.get(qt, 0) > 0]
        lessons_info.append(
            {
                "lesson_code": les,
                "title": LESSON_SHORT_TITLES.get(les, les),
                "total_items": sum(t_counts.values()),
                "by_type": t_counts,
                "by_level": by_level[les],
                "available_types": avail_types,
            }
        )

    return {
        "ok": True,
        "total_vault_b_items": len(items),
        "valid_types": list(VALID_QUESTION_TYPES),
        "valid_levels": list(VALID_DIFFICULTIES),
        "lessons": lessons_info,
    }


@router.post("/session/start")
def start_socratic_session(
    payload: SocraticStartRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Mở hoặc khôi phục phiên Gia sư Socratic `S0_UNATTEMPTED` trên `Vault B`.
    - Kiểm tra khóa cứng `bai_hoc`: nếu cặp `(lesson_code, q_type)` không tồn tại trong Vault B,
      từ chối rõ ràng bằng HTTP 400 thay vì âm thầm tráo sang bài học khác!
    - Khẳng định `0%` khóa từ `SecretEnvelope` trong JSON phản hồi.
    """
    bridge = get_lms_student_bridge()
    pid = resolve_student_pseudonym(current_user)

    selected_pub: Optional[PublicItemDTO] = None
    req_uid = str(payload.content_uid or "").strip()
    if req_uid:
        selected_pub = bridge.vault.get_public_item(req_uid)
        if selected_pub is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy câu hỏi '{req_uid}' trong Kho Luyện tập Vault B.",
            )
    else:
        try:
            lesson = normalize_lesson(payload.lesson_code)
            q_type = normalize_question_type(payload.q_type)
            level = normalize_difficulty(payload.cognitive_level, q_type)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

        exact_lesson_type = bridge.vault.get_public_items(
            bai_hoc=lesson, loai_cau_hoi=q_type
        )
        if not exact_lesson_type:
            lesson_all = bridge.vault.get_public_items(bai_hoc=lesson)
            avail_types = sorted({it.loai_cau_hoi for it in lesson_all})
            hint_avail = (
                f"Các dạng hiện có cho {lesson}: {', '.join(avail_types)}."
                if avail_types
                else f"Hiện chưa có câu hỏi nào cho {lesson} trong Vault B."
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{lesson} không có câu hỏi dạng {q_type} trong Kho Luyện tập đã kiểm duyệt. "
                    f"{hint_avail} (Hệ thống khóa chặt bài học, không tự ý tráo sang bài khác)."
                ),
            )

        recent_uids = set(bridge.storage.get_recent_content_uids(pid, limit=12))
        level_matches = [it for it in exact_lesson_type if it.muc_do == level]
        fresh_level = [it for it in level_matches if it.content_uid not in recent_uids]
        fresh_any = [it for it in exact_lesson_type if it.content_uid not in recent_uids]
        chosen_pool = fresh_level or fresh_any or level_matches or exact_lesson_type
        selected_pub = chosen_pool[0]

    assert selected_pub is not None
    if payload.force_new:
        session = bridge.tutor.start_session(pid, selected_pub.content_uid)
    else:
        session = bridge.tutor.start_or_resume_session(pid, selected_pub.content_uid)

    has_tv = (
        bridge.tutor.get_transfer_variant(session) is not None
        if (session.state in TERMINAL_STATES or session.transfer_required)
        else False
    )
    resp = {
        "ok": True,
        "pseudonym_id": pid,
        "session": session.to_dict(),
        "item": _serialize_public_item(selected_pub),
        "ui_hints": _compute_ui_hints(session, bridge.tutor.state_machine, has_transfer_variant=has_tv),
    }
    _assert_zero_secret_leak(resp, "session_start_response")
    return resp


@router.post("/session/submit")
def submit_socratic_attempt(
    payload: SocraticSubmitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Chấm bài 100% ở phía Server qua `Attempt-Gating` + `AST Edit-Delta` + `AutoGrader(SubprocessSandbox)`.
    Đồng bộ bản tóm tắt sang `PracticeLog` của `lms.db` để cập nhật ngay `practiced_count` và Dashboard GV.
    """
    bridge = get_lms_student_bridge()
    pid = resolve_student_pseudonym(current_user)
    uid = str(payload.content_uid or "").strip()
    pub = bridge.vault.get_public_item(uid)
    if pub is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy câu hỏi '{uid}' trong Kho Luyện tập Vault B.",
        )

    try:
        session = bridge.tutor.start_or_resume_session(pid, uid)
        if session.state in TERMINAL_STATES:
            # Nếu học sinh nộp lại trên câu đã kết thúc trước đó -> mở phiên luyện mới trên câu này
            session = bridge.tutor.start_session(pid, uid)
        session, diagnosis, feedback_msg = bridge.tutor.submit_attempt(
            session,
            payload.submission,
            dwell_sec=float(payload.dwell_sec or 0.0),
        )
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        )
    except (ValueError, StateTransitionError, PermissionError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    gate_rejected = diagnosis.status in ("GATE_REJECTED", "NON_CODE_REJECTED")
    lms_log_id: Optional[int] = None
    if not gate_rejected:
        is_full_pass = bool(diagnosis.status == "PASS" and diagnosis.raw_score >= 1.0 - 1e-6)
        lms_log = PracticeLog(
            student_id=current_user.id,
            lesson_code=pub.bai_hoc,
            cognitive_level=pub.muc_do,
            q_type=pub.loai_cau_hoi,
            is_correct=is_full_pass,
            score=round(float(diagnosis.raw_score), 4),
        )
        db.add(lms_log)
        db.commit()
        db.refresh(lms_log)
        lms_log_id = lms_log.id

    verified_solution = _clean_verified_solution_ocr(
        bridge.tutor.get_verified_solution(session)
        if session.state in TERMINAL_STATES
        else None
    )
    has_tv = (
        bridge.tutor.get_transfer_variant(session) is not None
        if (session.state in TERMINAL_STATES or session.transfer_required)
        else False
    )

    resp: dict[str, Any] = {
        "ok": True,
        "gate_rejected": gate_rejected,
        "feedback_message": clean_sgk_ocr_artifacts(feedback_msg or ""),
        "diagnosis": diagnosis.to_dict(),
        "session": session.to_dict(),
        "ui_hints": _compute_ui_hints(session, bridge.tutor.state_machine, has_transfer_variant=has_tv),
        "lms_practice_log_id": lms_log_id,
        "verified_solution": verified_solution,
    }
    if session.state not in TERMINAL_STATES:
        _assert_zero_secret_leak(resp, "non_terminal_submit_response")
    return resp


@router.post("/session/hint")
def request_socratic_hint(
    payload: SocraticHintRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Yêu cầu mở khóa Gợi ý Socratic Tầng 1, Tầng 2 hoặc Tầng 3 (`S6`):
    - Tầng 1–2: bảo vệ bởi `Attempt-Gating`, `AST Edit-Delta` và `ThreeLayerLeakFilter` (+ Reverse-Sandbox).
    - Tầng 3 (`S6`): mở lời giải chuẩn với `0` lượt gọi LLM (`lambda(3) = 0.00`) kèm bài tập chuyển giao `Transfer Task`.
    """
    bridge = get_lms_student_bridge()
    pid = resolve_student_pseudonym(current_user)
    uid = str(payload.content_uid or "").strip()
    if bridge.vault.get_public_item(uid) is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy câu hỏi '{uid}'.")

    try:
        session = bridge.tutor.start_or_resume_session(pid, uid)
        session, hint_msg = bridge.tutor.request_hint(session, int(payload.target_tier))
    except RateLimitExceededError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except (StateTransitionError, PermissionError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    verified_solution = _clean_verified_solution_ocr(
        bridge.tutor.get_verified_solution(session)
        if session.state in TERMINAL_STATES
        else None
    )
    transfer_item = None
    has_tv = False
    if int(payload.target_tier) == 3 or session.transfer_required or session.state in TERMINAL_STATES:
        t_pub = bridge.tutor.get_transfer_variant(session)
        if t_pub is not None:
            has_tv = True
            transfer_item = _serialize_public_item(t_pub)

    resp: dict[str, Any] = {
        "ok": True,
        "tier": int(payload.target_tier),
        "hint_message": _clean_hint_dict_ocr(hint_msg.to_dict()),
        "session": session.to_dict(),
        "ui_hints": _compute_ui_hints(session, bridge.tutor.state_machine, has_transfer_variant=has_tv),
        "verified_solution": verified_solution,
        "transfer_item": transfer_item,
    }
    if session.state not in TERMINAL_STATES:
        _assert_zero_secret_leak(resp, "non_terminal_hint_response")
    return resp


@router.post("/session/ask-concept")
def ask_socratic_concept(
    payload: SocraticConceptAskRequest,
    current_user: User = Depends(get_current_user),
):
    """Hỏi tối đa 2 câu làm rõ khái niệm SGK ở trạng thái `S4_TIER2_SHOWN` (qua đủ 3 lớp LeakFilter)."""
    bridge = get_lms_student_bridge()
    pid = resolve_student_pseudonym(current_user)
    uid = str(payload.content_uid or "").strip()
    if bridge.vault.get_public_item(uid) is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy câu hỏi '{uid}'.")

    try:
        session = bridge.tutor.start_or_resume_session(pid, uid)
        session, hint_msg = bridge.tutor.ask_conceptual_question(
            session, payload.question_text
        )
    except RateLimitExceededError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except (StateTransitionError, PermissionError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    resp = {
        "ok": True,
        "hint_message": _clean_hint_dict_ocr(hint_msg.to_dict()),
        "session": session.to_dict(),
        "ui_hints": _compute_ui_hints(session, bridge.tutor.state_machine, has_transfer_variant=False),
    }
    _assert_zero_secret_leak(resp, "concept_ask_response")
    return resp


@router.post("/session/transfer")
def start_transfer_task(
    payload: SocraticTransferRequest,
    current_user: User = Depends(get_current_user),
):
    """Cấp phát bài tập biến thể tương đương (`Transfer Task`) từ `Vault B` sau khi mở Tầng 3 hoặc giải xong."""
    bridge = get_lms_student_bridge()
    pid = resolve_student_pseudonym(current_user)
    uid = str(payload.content_uid or "").strip()
    if bridge.vault.get_public_item(uid) is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy câu hỏi '{uid}'.")

    session = bridge.tutor.start_or_resume_session(pid, uid)
    variant_pub = bridge.tutor.get_transfer_variant(session)
    if variant_pub is None:
        raise HTTPException(
            status_code=404,
            detail="Hiện đã hết biến thể đẳng cấu chưa làm cho bài học này trong Vault B.",
        )

    new_session = (
        bridge.tutor.start_session(pid, variant_pub.content_uid)
        if payload.start_immediately
        else bridge.tutor.start_or_resume_session(pid, variant_pub.content_uid)
    )
    has_tv = (
        bridge.tutor.get_transfer_variant(new_session) is not None
        if (new_session.state in TERMINAL_STATES or new_session.transfer_required)
        else False
    )
    resp = {
        "ok": True,
        "item": _serialize_public_item(variant_pub),
        "session": new_session.to_dict(),
        "ui_hints": _compute_ui_hints(new_session, bridge.tutor.state_machine, has_transfer_variant=has_tv),
    }
    _assert_zero_secret_leak(resp, "transfer_task_response")
    return resp


@router.post("/sandbox/run")
def run_socratic_sandbox(
    payload: SocraticSandboxRunRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Chạy thử mã ví dụ bài học an toàn qua `SecurityASTGate(allow_global=True)` +
    `SubprocessSandbox` 4 lớp (128MB RAM Win32 Job Object, chặn sạch `match-case __globals__`,
    giới hạn 16KB mã nguồn, 4KB stdout, bảo toàn khoảng trắng đầu dòng ASCII/mẫu hình).
    """
    from backend.code_grader import MAX_CODE_LEN, MAX_STDOUT_BYTES
    from student_module.sandbox.executor import sanitize_error_message

    bridge = get_lms_student_bridge()
    pid = resolve_student_pseudonym(current_user)
    allowed, wait_sec = bridge.storage.check_and_record_rate_limit(
        f"{pid}:socratic_sandbox",
        max_per_min=max(30, int(bridge.config.rate_limit_per_min)),
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Bạn bấm chạy thử code quá nhanh. Vui lòng đợi {wait_sec} giây rồi thử lại.",
        )

    src = str(payload.code or "")
    if not src.strip():
        return {
            "ok": False,
            "blocked": False,
            "status": "SYNTAX_ERROR",
            "stdout": "",
            "stderr": "Mã nguồn đang trống.",
            "elapsed_ms": 0.0,
        }
    if len(src.encode("utf-8")) > MAX_CODE_LEN:
        return {
            "ok": False,
            "blocked": False,
            "status": "SYNTAX_ERROR",
            "stdout": "",
            "stderr": f"Mã nguồn vượt quá giới hạn {MAX_CODE_LEN} bytes.",
            "elapsed_ms": 0.0,
        }

    inspection = bridge.ast_gate.inspect(src, allow_global=True)
    if not inspection.ok:
        is_sec = inspection.error_type == "SECURITY_VIOLATION"
        return {
            "ok": False,
            "blocked": is_sec,
            "status": "SECURITY_BLOCKED" if is_sec else "SYNTAX_ERROR",
            "stdout": "",
            "stderr": inspection.error_msg,
            "elapsed_ms": 0.0,
        }

    run_res = bridge.sandbox.run_code(
        src,
        stdin=payload.stdin or "",
        timeout_sec=2.0,
        allow_global=True,
    )
    is_ok = run_res.status == "PASS"
    status_map = {
        "PASS": "OK",
        "SECURITY_VIOLATION": "SECURITY_BLOCKED",
        "TIME_LIMIT_EXCEEDED": "TIMEOUT",
    }
    out_bytes = (run_res.stdout or "").encode("utf-8", errors="replace")
    truncated = len(out_bytes) > MAX_STDOUT_BYTES
    stdout_str = out_bytes[:MAX_STDOUT_BYTES].decode("utf-8", errors="replace").rstrip("\r\n")
    if truncated:
        stdout_str += "\n...(đã cắt ở giới hạn 4KB)"
    return {
        "ok": is_ok,
        "blocked": run_res.status == "SECURITY_VIOLATION",
        "status": status_map.get(run_res.status, run_res.status),
        "stdout": stdout_str,
        "stderr": sanitize_error_message(run_res.sanitized_error_msg or run_res.stderr or "").strip()[:1200],
        "elapsed_ms": round(float(run_res.execution_time_ms), 2),
    }


@router.get("/adaptive/dashboard")
def get_adaptive_mastery_dashboard(
    current_user: User = Depends(get_current_user),
):
    """
    Trả Bản đồ nhiệt năng lực 2 trục (`Bài 16–32 × NLc CC1–CS3`) theo `Pelánek (2016) Educational Elo`,
    danh sách cảnh báo lỗ hổng `<60%` kèm giải thích tiên quyết `PrerequisiteDAG`, gói bài tập `60/20/20`,
    và trạng thái phiếu khảo sát `SUS/TAM`.
    """
    bridge = get_lms_student_bridge()
    pid = resolve_student_pseudonym(current_user)
    cls_label = f"C{int(current_user.class_id)}" if current_user.class_id is not None else ""
    bridge.storage.ensure_student(pid, class_id=cls_label)

    snaps = bridge.mastery_engine.recompute_student_mastery(pid, persist=True)
    lesson_snaps = snaps.get("lesson", [])
    nlc_snaps = snaps.get("nlc", [])
    weak_lessons_raw = bridge.recommender.rank_weak_lessons(
        pid, lesson_snapshots=lesson_snaps
    )
    weak_lessons = []
    for w in weak_lessons_raw:
        wd = dict(w)
        snap_obj = wd.get("snapshot")
        if hasattr(snap_obj, "to_dict"):
            wd["snapshot"] = snap_obj.to_dict()
        for k, v in list(wd.items()):
            if isinstance(v, tuple):
                wd[k] = list(v)
        weak_lessons.append(wd)
    plan = bridge.recommender.build_adaptive_practice_set(
        student_pseudonym_id=pid,
        total_items=6,
    )
    nlc_labels = load_nlc_labels(bridge.config.ma_tran_path)
    existing_survey = bridge.storage.get_survey_response(pid)

    lesson_heatmap = []
    for s in lesson_snaps:
        d = s.to_dict()
        d["title"] = LESSON_SHORT_TITLES.get(s.axis_key, s.axis_key)
        d["mastery_pct"] = round(float(s.mastery_score) * 100.0, 1)
        d["direct_prerequisites"] = list(LESSON_DAG.direct_prerequisites(s.axis_key))
        lesson_heatmap.append(d)

    nlc_heatmap = []
    for s in nlc_snaps:
        d = s.to_dict()
        d["label"] = nlc_labels.get(s.axis_key, s.axis_key)
        d["mastery_pct"] = round(float(s.mastery_score) * 100.0, 1)
        d["direct_prerequisites"] = list(NLC_DAG.direct_prerequisites(s.axis_key))
        nlc_heatmap.append(d)

    rec_items = []
    for rec in plan.items:
        pub = rec.public_item
        rec_items.append(
            {
                "content_uid": pub.content_uid,
                "item_id": pub.item_id,
                "bai_hoc": pub.bai_hoc,
                "lesson_title": LESSON_SHORT_TITLES.get(pub.bai_hoc, pub.bai_hoc),
                "loai_cau_hoi": pub.loai_cau_hoi,
                "muc_do": pub.muc_do,
                "chi_bao_NLc": list(pub.chi_bao_NLc),
                "slot_type": rec.slot_type,
                "priority_score": rec.priority_score,
                "reason": rec.reason,
                "is_isomorphic_variant": rec.is_isomorphic_variant,
            }
        )

    return {
        "ok": True,
        "pseudonym_id": pid,
        "model_type": "elo_pelanek",
        "gap_threshold_pct": 60.0,
        "lesson_heatmap": lesson_heatmap,
        "nlc_heatmap": nlc_heatmap,
        "nlc_labels": nlc_labels,
        "weak_lessons": weak_lessons,
        "recommendation_plan": {
            "weak_lessons": list(plan.weak_lessons),
            "weak_nlc": list(plan.weak_nlc),
            "gap_ratio": plan.gap_ratio,
            "diagnostic_ratio": plan.diagnostic_ratio,
            "consolidation_ratio": plan.consolidation_ratio,
            "items": rec_items,
        },
        "survey_status": {
            "submitted": existing_survey is not None,
            "sus_score": existing_survey.sus_score if existing_survey else None,
            "tam_overall_mean": existing_survey.tam_overall_mean if existing_survey else None,
            "submitted_at": existing_survey.submitted_at if existing_survey else None,
        },
    }


@router.post("/survey/submit")
def submit_sus_tam_survey(
    payload: SocraticSurveySubmitRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Lưu phiếu khảo sát `Brooke (1996) SUS 10 câu + Davis (1989) TAM 11 câu + Góp ý mở`
    với cơ chế tự động tẩy PII qua `PayloadRedactor` và giả danh hóa `HS_C{class_id}_{id:04d}`.
    """
    bridge = get_lms_student_bridge()
    pid = resolve_student_pseudonym(current_user)
    all_vals = (
        list(payload.sus_answers)
        + list(payload.tam_pu)
        + list(payload.tam_peou)
        + list(payload.tam_socratic)
        + list(payload.tam_bi)
    )
    if any(not (1 <= int(v) <= 5) for v in all_vals):
        raise HTTPException(
            status_code=400,
            detail="Mọi câu trả lời thang Likert SUS/TAM phải nhận giá trị nguyên từ 1 đến 5.",
        )

    try:
        rec = bridge.storage.save_survey_response(
            pid,
            sus_answers=[int(x) for x in payload.sus_answers],
            tam_pu=[int(x) for x in payload.tam_pu],
            tam_peou=[int(x) for x in payload.tam_peou],
            tam_socratic=[int(x) for x in payload.tam_socratic],
            tam_bi=[int(x) for x in payload.tam_bi],
            cohort_tag=payload.cohort_tag,
            assignment_id=payload.assignment_id,
            open_feedback=payload.open_feedback,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        "ok": True,
        "survey_id": rec.survey_id,
        "pseudonym_id": rec.student_pseudonym_id,
        "sus_score": rec.sus_score,
        "tam_pu_mean": rec.tam_pu_mean,
        "tam_peou_mean": rec.tam_peou_mean,
        "tam_socratic_mean": rec.tam_socratic_mean,
        "tam_bi_mean": rec.tam_bi_mean,
        "tam_overall_mean": rec.tam_overall_mean,
        "pii_redacted_count": rec.pii_redacted_count,
        "submitted_at": rec.submitted_at,
    }


# Loại trừ cụm từ thuật ngữ Vào/Ra lập trình Python (Bài 18, 26, 27, 30) như "dữ liệu đầu vào",
# "tham số đầu vào", "kết quả đầu ra", "in đầu ra" để không phân loại nhầm bài kiểm tra 15p thường kỳ.
_PYTHON_IO_COLLOCATION_RE = re.compile(
    r"\b(?:dữ\s+liệu|du\s+lieu|tham\s+số|tham\s+so|đối\s+số|doi\s+so|giá\s+trị|gia\s+tri|"
    r"biến|bien|chuỗi|chuoi|xâu|xau|số|so|dãy|day|mảng|mang|danh\s+sách|danh\s+sach|"
    r"luồng|luong|tệp|tep|file|thiết\s+bị|thiet\s+bi|màn\s+hình|man\s+hinh|kết\s+quả|ket\s+qua|"
    r"lệnh|lenh|hàm|ham|nhập|nhap|xuất|xuat|in|gán|gan|đọc|doc|ghi|trả\s+về|tra\s+ve)\s+"
    r"(?:của\s+|cua\s+|cho\s+|từ\s+|tu\s+)?(?:đầu\s+vào|dau\s+vao|đầu\s+ra|dau\s+ra)\b",
    flags=re.IGNORECASE,
)
_REGULAR_PERIODIC_QUIZ_RE = re.compile(
    r"\b(?:15\s*phút|15\s*p|giữa\s+kì|giua\s+ki|giữa\s+kỳ|giua\s+ky|"
    r"cuối\s+kì|cuoi\s+ki|cuối\s+kỳ|cuoi\s+ky|thường\s+kỳ|thuong\s+ky|"
    r"thường\s+xuyên|thuong\s+xuyen|ôn\s+tập|on\s+tap|bài\s+tập\s+về\s+nhà|bai\s+tap\s+ve\s+nha)\b",
    flags=re.IGNORECASE,
)
_LMS_PRE_TEST_RE = re.compile(
    r"(?:\bpre\s+test\b|\bpretest(?:\d+[a-z0-9]*)?\b|\bpre\s+chude\b|"
    r"(?:^|\b)pre\s+(?:f\b|chủ\s+đề|chu\s+de|10|\d)|"
    r"\b(?:trước\s+thực\s+nghiệm|truoc\s+thuc\s+nghiem|trước\s+tác\s+động|truoc\s+tac\s+dong)\b|"
    r"\bđầu\s+vào\b|\bdau\s+vao\b)",
    flags=re.IGNORECASE,
)
_LMS_POST_TEST_RE = re.compile(
    r"(?:\bpost\s+test\b|\bposttest(?:\d+[a-z0-9]*)?\b|\bpost\s+chude\b|"
    r"(?:^|\b)post\s+(?:f\b|chủ\s+đề|chu\s+de|10|\d)|"
    r"\b(?:sau\s+thực\s+nghiệm|sau\s+thuc\s+nghiem|sau\s+tác\s+động|sau\s+tac\s+dong)\b|"
    r"\bđầu\s+ra\b|\bdau\s+ra\b)",
    flags=re.IGNORECASE,
)


def _classify_single_exam_label(raw_label: Optional[str]) -> Optional[str]:
    norm = re.sub(r"[_\-\s:/()\[\].,;|]+", " ", str(raw_label or "").strip().lower()).strip()
    if not norm:
        return None
    sanitized = _PYTHON_IO_COLLOCATION_RE.sub(" ", norm)
    is_pre = bool(_LMS_PRE_TEST_RE.search(sanitized))
    is_post = bool(_LMS_POST_TEST_RE.search(sanitized))
    if is_pre and is_post:
        return None
    if is_pre:
        return "PRE_TEST"
    if is_post:
        return "POST_TEST"
    return None


def classify_lms_assignment_mode(assignment: Optional[Assignment]) -> Optional[str]:
    """
    Nhận diện bài giao khảo thí Đầu vào (`PRE_TEST`) hoặc Đầu ra (`POST_TEST`) trên `TinHoc10_LMS`.
    Ưu tiên tên/mã bài giao (`Assignment.title`, `Assignment.access_code`) trước tên/mã đề gốc (`Exam.title`, `Exam.code`)
    để giáo viên nhân bản đề thi cho đợt sau vẫn phân loại chính xác, đồng thời chặn bài kiểm tra thường kỳ
    hoặc bài kiểm tra Bài 18/27 có cụm từ lập trình "dữ liệu đầu vào / kết quả đầu ra".
    """
    if assignment is None:
        return None
    asg_title = getattr(assignment, "title", None)
    asg_code = getattr(assignment, "access_code", None)
    for cand in (asg_title, asg_code):
        mode = _classify_single_exam_label(cand)
        if mode is not None:
            return mode

    asg_norm = re.sub(r"[_\-\s:/()\[\].,;|]+", " ", str(asg_title or "").strip().lower()).strip()
    if asg_norm and _REGULAR_PERIODIC_QUIZ_RE.search(asg_norm):
        return None

    exam = getattr(assignment, "exam", None)
    if exam is not None:
        for cand in (getattr(exam, "title", None), getattr(exam, "code", None)):
            mode = _classify_single_exam_label(cand)
            if mode is not None:
                return mode
    return None


def _compute_attempt_score_readonly(att: Attempt, now_utc: datetime) -> Optional[float]:
    """
    Trích xuất điểm thô của lượt thi LMS ở chế độ CHỈ-ĐỌC 100% (`0` ghi vào `lms.db`):
    - Với lượt đã hoàn tất (`SUBMITTED | GRADED | AUTO_SUBMITTED`): dùng `att.total_score`.
    - Với lượt hết giờ (`status == 'IN_PROGRESS'` và `deadline_at <= now_utc`) khi Admin tải SPSS thẳng từ `/admin`
      trước khi Giáo viên mở `/teacher`: chấm trong bộ nhớ theo đúng quy tắc `backend.scoring.grade_attempt_answers`
      mà không gọi `db.add()` hay `db.commit()`.
    """
    st = str(getattr(att, "status", "") or "").upper()
    if st in ("SUBMITTED", "GRADED", "AUTO_SUBMITTED"):
        return float(att.total_score) if att.total_score is not None else None
    if st != "IN_PROGRESS":
        return None
    deadline = getattr(att, "deadline_at", None)
    if deadline is None or now_utc < deadline:
        return None
    if att.total_score is not None:
        return float(att.total_score)

    assign = getattr(att, "assignment", None)
    exam = getattr(assign, "exam", None) if assign is not None else None
    if exam is None or not getattr(exam, "questions", None):
        return 0.0

    try:
        opt_maps: dict[str, dict[str, str]] = json.loads(att.option_maps_json or "{}")
    except Exception:
        opt_maps = {}
    ans_by_qid = {a.question_id: a for a in (att.answers or [])}

    total = 0.0
    for q in exam.questions:
        ans_row = ans_by_qid.get(q.id)
        if ans_row is not None and ans_row.manual_score is not None:
            total += float(ans_row.manual_score)
            continue
        if ans_row is not None and ans_row.auto_score is not None:
            total += float(ans_row.auto_score)
            continue
        if ans_row is None:
            continue
        try:
            user_ans = json.loads(ans_row.answer_json or "{}")
        except Exception:
            user_ans = {}
        try:
            corr = json.loads(q.correct_answer_json or "{}")
        except Exception:
            corr = {}

        if q.q_type == "MCQ":
            sc, _ = score_mcq(
                user_ans.get("answer", ""),
                corr.get("answer", ""),
                opt_maps.get(str(q.id)),
                q.points,
            )
            total += float(sc)
        elif q.q_type == "TRUE_FALSE":
            sc, _, _ = score_true_false_2025(user_ans, corr, q.points)
            total += float(sc)
        elif q.q_type == "SHORT_ANSWER":
            sc, _ = score_short_answer(user_ans.get("answer", ""), corr.get("answer", ""), q.points)
            total += float(sc)
        else:
            code_str = str(user_ans.get("code") or "")
            if code_str.strip():
                try:
                    tcs = json.loads(q.test_cases_json or "[]")
                except Exception:
                    tcs = []
                rep = grade_code_submission(code_str, tcs, max_points=q.points, include_hidden=True)
                total += float(rep.get("score") or 0.0)

    return round(total, 2)


def collect_lms_pre_post_scores_readonly(
    db: Session,
) -> tuple[dict[str, tuple[str, float]], dict[str, tuple[str, float]], dict[str, str]]:
    """
    Truy vấn CHỈ-ĐỌC (`0` ghi đè `lms.db` hay `student_telemetry.db`, `0%` PII) bảng `attempts`/`assignments`
    của `TinHoc10_LMS` để quy đổi điểm `total_score / max_score * 10.0` theo khóa giả danh `resolve_student_pseudonym(user)`.
    """
    pre_scores: dict[str, tuple[str, float]] = {}
    post_scores: dict[str, tuple[str, float]] = {}
    class_ids: dict[str, str] = {}
    now_utc = utcnow()

    for stu_row in db.query(User).filter(User.role == "STUDENT", User.class_id.isnot(None)).all():
        class_ids[resolve_student_pseudonym(stu_row)] = f"C{int(stu_row.class_id)}"

    candidate_attempts = (
        db.query(Attempt)
        .filter(
            Attempt.status.in_(("SUBMITTED", "GRADED", "AUTO_SUBMITTED", "IN_PROGRESS")),
        )
        .all()
    )
    scored_candidates: list[tuple[datetime, int, Attempt, float]] = []
    for att in candidate_attempts:
        raw_total = _compute_attempt_score_readonly(att, now_utc)
        if raw_total is None:
            continue
        eff_time = (
            att.submitted_at
            or (att.deadline_at if str(att.status or "").upper() == "IN_PROGRESS" else None)
            or att.started_at
            or datetime.min
        )
        scored_candidates.append((eff_time, int(att.id or 0), att, raw_total))

    scored_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)

    for _eff_time, _aid, att, raw_total in scored_candidates:
        stu = att.student
        if stu is None or str(getattr(stu, "role", "") or "").upper() != "STUDENT":
            continue
        assign = att.assignment
        mode = classify_lms_assignment_mode(assign)
        if mode not in ("PRE_TEST", "POST_TEST"):
            continue

        pid = resolve_student_pseudonym(stu)
        if stu.class_id is not None and pid not in class_ids:
            class_ids[pid] = f"C{int(stu.class_id)}"

        exam = assign.exam if assign is not None else None
        raw_max = float(exam.total_points or 0.0) if exam is not None else 0.0
        q_sum = (
            sum(float(q.points or 0.0) for q in exam.questions)
            if (exam is not None and exam.questions)
            else 0.0
        )
        if raw_max > 0.0 and not (q_sum > raw_max and raw_total > raw_max):
            max_score = raw_max
        elif q_sum > 0.0:
            max_score = q_sum
        else:
            max_score = 10.0

        score_10 = round(max(0.0, min(10.0, (raw_total / max_score) * 10.0)), 4)
        asg_code = f"LMS_ASG_{int(assign.id)}" if (assign is not None and assign.id is not None) else "LMS_ASG"

        if mode == "PRE_TEST" and pid not in pre_scores:
            pre_scores[pid] = (asg_code, score_10)
        elif mode == "POST_TEST" and pid not in post_scores:
            post_scores[pid] = (asg_code, score_10)

    return pre_scores, post_scores, class_ids


@router.get("/admin/export/{kind}")
def export_research_spss_csv(
    kind: str,
    cohort_tag: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles("TEACHER", "ADMIN")),
):
    """
    Xuất trực tiếp 3 bộ dữ liệu CSV UTF-8-SIG sạch PII nạp thẳng vào IBM SPSS:
    - `attempts`: 29 cột `student_telemetry_spss_29cols.csv`
    - `survey`: 34 cột `survey_spss.csv`
    - `merged`: 43 cột `merged_research_spss.csv` (tự động ghép chỉ-đọc điểm `PRE_TEST`/`POST_TEST` từ `lms.db`
      khi `student_telemetry.db` chưa có điểm tương ứng, 0% PII, không ghi đè).
    """
    bridge = get_lms_student_bridge()
    k = str(kind or "").strip().lower()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if k == "attempts":
        data = bridge.storage.export_spss_csv_bytes(extended=True)
        fname = f"student_telemetry_spss_29cols_{stamp}.csv"
    elif k == "survey":
        data = bridge.storage.export_survey_spss_csv_bytes(cohort_tag=cohort_tag)
        fname = f"survey_spss_34cols_{stamp}.csv"
    elif k == "merged":
        lms_pre, lms_post, lms_classes = collect_lms_pre_post_scores_readonly(db)
        data = bridge.storage.export_merged_research_spss_csv_bytes(
            cohort_tag=cohort_tag,
            external_pre_scores=lms_pre,
            external_post_scores=lms_post,
            external_class_ids=lms_classes,
        )
        fname = f"merged_research_spss_43cols_{stamp}.csv"
    else:
        raise HTTPException(
            status_code=400,
            detail="Loại xuất SPSS không hợp lệ. Chỉ hỗ trợ: attempts, survey, merged.",
        )

    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )

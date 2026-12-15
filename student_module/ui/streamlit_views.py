# -*- coding: utf-8 -*-
"""
Giao diện Cổng Học sinh (Streamlit) cho Phân hệ Gia sư Socratic 3 Tầng, Cá nhân hóa NLc
và Chế độ Thi Độc lập Pre-test / Post-test (`ARCH-04..06`, `STOR-01..03`, `AI-04..05`).

Có thể chạy độc lập qua `student_module/app_student.py` (`embedded=False`) hoặc nhúng trực tiếp
vào `app_ui.py` (`embedded=True`, không đụng `st.sidebar` của luồng Giáo viên).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections import deque
from pathlib import Path
from typing import Any, Mapping, Optional

try:
    import streamlit as st
except ImportError:  # pragma: no cover
    class _HeadlessStreamlitStub:
        def __init__(self) -> None:
            self.session_state: dict[str, Any] = {}

    st = _HeadlessStreamlitStub()  # type: ignore[assignment]

from student_module.adaptive import AdaptiveRecommender, MasteryEngine
from student_module.config import (
    StudentModuleConfig,
    VALID_DIFFICULTIES,
    VALID_LESSONS,
    VALID_QUESTION_TYPES,
    default_repo_root,
    load_config,
)
from student_module.data_access import (
    ContaminationError,
    QuestionVault,
    SGKStore,
    TelemetryStorage,
)
from student_module.data_access.storage import RateLimitExceededError
from student_module.inference import VRAMCoordinator, create_inference_adapter
from student_module.schemas.models import (
    DeterministicErrorDiagnosisPacket,
    HintSessionState,
    MasterySnapshot,
    PublicItemDTO,
    RecommendationPlan,
)
from student_module.tutoring import (
    MAX_CONCEPTUAL_QUESTIONS,
    S2_TIER1_SHOWN,
    S3_ELIGIBLE_TIER2,
    S4_TIER2_SHOWN,
    S5_ELIGIBLE_TIER3,
    S6_TIER3_VERIFIED_REVEAL,
    SocraticStateMachine,
    StateTransitionError,
    TERMINAL_STATES,
    TutorService,
)

_NS = "sm_portal_"

_BAND_META: dict[str, tuple[str, str]] = {
    "CRITICAL_GAP": ("🔴 Lỗ hổng nghiêm trọng (<40%)", "#dc2626"),
    "WEAK": ("🟠 Cần bồi dưỡng (40–60%)", "#ea580c"),
    "DEVELOPING": ("🟡 Đang tiến bộ (60–75%)", "#ca8a04"),
    "MASTERED": ("🟢 Thành thạo (>=75%)", "#16a34a"),
    "UNASSESSED": ("⚪ Chưa đánh giá", "#64748b"),
    "LOW_CONFIDENCE": ("🔵 Dữ liệu ít (n<3)", "#2563eb"),
}

# Fallback nội bộ trùng khớp 100% từng ký tự với `data/ma_tran_de.json:84-134` (ARCH-05 / NCKH-02)
_FALLBACK_NLC_LABELS: dict[str, str] = {
    "CC1": "CC1 — Biết được các cấu trúc dữ liệu cơ bản",
    "CC2": "CC2 — Biết các thuật toán sắp xếp và tìm kiếm cơ bản",
    "CC4": "CC4 — Viết được chương trình",
    "CS1": "CS1 — Hiểu và vận dụng được các phương pháp làm mịn dần, thiết kế mô đun trong lập trình",
    "CS2": "CS2 — Xác định được cấu trúc dữ liệu thích hợp để biểu diễn thông tin, lựa chọn và xây dựng được thuật toán hiệu quả để giải quyết vấn đề",
    "CS3": "CS3 — Sử dụng được ngôn ngữ lập trình bậc cao, qua đó phát triển tư duy điều khiển và tự động hoá",
}


def load_nlc_labels(ma_tran_path: Optional[Path | str] = None) -> dict[str, str]:
    """
    Đọc động nhãn 6 chỉ báo năng lực `NLc` trực tiếp từ `data/ma_tran_de.json` (`ARCH-05`, `NCKH-02`).
    Tự động đồng bộ nếu `ma_tran_de.json` bổ sung/chỉnh sửa biểu hiện chuẩn theo TT 32/2018/TT-BGDĐT.
    """
    path = (
        Path(ma_tran_path)
        if ma_tran_path is not None
        else (default_repo_root() / "data" / "ma_tran_de.json")
    )
    if not path.is_file():
        return dict(_FALLBACK_NLC_LABELS)
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        chi_bao = data.get("chi_bao_nang_luc_NLc", {}).get("chi_bao", {})
        if not isinstance(chi_bao, Mapping) or not chi_bao:
            return dict(_FALLBACK_NLC_LABELS)
        labels: dict[str, str] = {}
        for code, info in chi_bao.items():
            if not isinstance(info, Mapping):
                continue
            code_str = str(code).strip().upper()
            desc = str(info.get("bieu_hien_chuan") or "").strip()
            if code_str and desc:
                labels[code_str] = f"{code_str} — {desc}"
        return labels if labels else dict(_FALLBACK_NLC_LABELS)
    except Exception:
        return dict(_FALLBACK_NLC_LABELS)


_NLC_LABELS: dict[str, str] = load_nlc_labels()

_TYPE_LABELS: dict[str, str] = {
    "MCQ": "Trắc nghiệm (MCQ)",
    "TRUE_FALSE": "Đúng/Sai bậc thang 2025",
    "SHORT_ANSWER": "Trả lời ngắn",
    "ESSAY_CODE": "Lập trình Python (Sandbox AST)",
}

_PORTAL_CSS = """<style>
.sm-banner-api {
background: #fef2f2;
border: 2px solid #dc2626;
border-radius: 8px;
padding: 10px 14px;
color: #991b1b;
font-weight: 600;
margin-bottom: 12px;
}
.sm-badge {
display: inline-block;
padding: 3px 10px;
border-radius: 999px;
font-size: 0.82rem;
font-weight: 600;
margin-right: 6px;
}
.sm-badge-local { background: #dcfce7; color: #166534; }
.sm-badge-offline { background: #e0f2fe; color: #075985; }
.sm-badge-api { background: #fee2e2; color: #991b1b; }
.sm-tier-bar {
display: flex;
gap: 6px;
flex-wrap: wrap;
margin: 8px 0 12px 0;
}
.sm-tier-step {
padding: 5px 10px;
border-radius: 6px;
font-size: 0.82rem;
border: 1px solid #cbd5e1;
background: #f8fafc;
color: #475569;
}
.sm-tier-active {
background: #1d4ed8;
color: #ffffff;
border-color: #1d4ed8;
font-weight: 600;
}
.sm-tier-done {
background: #dcfce7;
color: #166534;
border-color: #86efac;
font-weight: 600;
}
</style>"""


def _k(name: str) -> str:
    """Khóa toàn cục cấp cổng (không phụ thuộc từng học sinh)."""
    return f"{_NS}{name}"


def _sk(student_id: str, suffix: str) -> str:
    """
    Namespace 100% khóa `st.session_state` và `key=` của widget theo `student_id` (`ARCH-06`),
    đảm bảo khi đổi `student_id` không bao giờ rò trạng thái bài làm/hàng đợi của học sinh trước.
    """
    clean_sid = str(student_id or "ANON").strip() or "ANON"
    return f"{_NS}stu::{clean_sid}::{suffix}"


def verify_teacher_access(
    config: StudentModuleConfig,
    storage: Optional[TelemetryStorage],
    entered_pin: str,
    class_id: Optional[str] = None,
) -> bool:
    """
    Kiểm tra quyền Giáo viên cho Tab 3 Quản trị & Xuất SPSS (`STOR-03`):
    - Từ chối tuyệt đối nếu `entered_pin` rỗng.
    - Kiểm tra khớp `STUDENT_TEACHER_PIN_HASH` (SHA-256) hoặc `STUDENT_TEACHER_PIN` từ `config`,
      hoặc mã PIN giáo viên của lớp trong bảng `classrooms` (`storage.verify_teacher_pin`),
      hoặc mặc định an toàn nếu chưa cấu hình: yêu cầu khớp `CLASSROOM_PASSCODE` khi chỉ đặt passcode,
      và nếu cả 3 đều rỗng thì khóa cứng cho tới khi cấu hình `STUDENT_TEACHER_PIN` (mặc định dev `"GV_TIN10_2026"`).
    """
    pin = str(entered_pin or "").strip()
    if not pin:
        return False

    if config.teacher_pin_hash:
        digest = hashlib.sha256(pin.encode("utf-8")).hexdigest().lower()
        if hmac.compare_digest(digest, config.teacher_pin_hash.strip().lower()):
            return True

    if config.teacher_pin:
        if hmac.compare_digest(pin, config.teacher_pin.strip()):
            return True

    if storage is not None:
        try:
            if storage.verify_teacher_pin(
                pin,
                config_pin=config.teacher_pin or None,
                config_pin_hash=config.teacher_pin_hash or None,
                class_id=class_id,
            ):
                return True
        except Exception:
            pass

    if not config.teacher_pin and not config.teacher_pin_hash:
        # Nếu quản trị chưa cấu hình PIN riêng trong .env, cho phép mã PIN dev mặc định rõ ràng (không mở tự do cho học sinh!)
        default_pin = "GV_TIN10_2026"
        if hmac.compare_digest(pin, default_pin):
            return True

    return False


def build_teacher_release_payload(
    *,
    bai_hoc: str,
    muc_do: str,
    loai_cau_hoi: str,
    stem: str = "",
    choices: Optional[Mapping[str, str]] = None,
    dap_an: str = "A",
    tf_statements: Optional[Mapping[str, str]] = None,
    tf_truth_map: Optional[Mapping[str, bool]] = None,
    dap_an_ngan: str = "",
    tinh_huong: str = "",
    yeu_cau_hoc_sinh: str = "",
    dap_an_mau: str = "",
    visible_tests: Optional[list[dict[str, Any]]] = None,
    hidden_tests: Optional[list[dict[str, Any]]] = None,
    giai_thich: str = "",
    item_id: Optional[str] = None,
) -> dict[str, Any]:
    """
    Xây dựng gói dữ liệu chuẩn hóa cho Form Phát hành Vault B hỗ trợ đủ 4 dạng câu hỏi (`ARCH-04`).
    Sử dụng đúng các khóa chuẩn `"cau_hoi"`, `"choices"`, `"tf_statements"`, `"dap_an_ngan"`, `"dap_an_mau"`.
    """
    loai = str(loai_cau_hoi or "MCQ").strip().upper()
    rec_id = item_id or f"TEACHER_REL_{int(time.time() * 1000)}"
    base: dict[str, Any] = {
        "id": rec_id,
        "bai_hoc": bai_hoc,
        "muc_do": muc_do,
        "loai_cau_hoi": loai,
    }
    if loai == "MCQ":
        base["question_json"] = {
            "cau_hoi": str(stem or "").strip(),
            "choices": {
                k: str((choices or {}).get(k, "")).strip()
                for k in ("A", "B", "C", "D")
            },
            "dap_an": str(dap_an or "A").strip().upper(),
            "giai_thich": str(giai_thich or "").strip(),
        }
    elif loai == "TRUE_FALSE":
        stmts = tf_statements or {}
        tmap = tf_truth_map or {}
        q_json: dict[str, Any] = {
            "cau_hoi_chung": str(stem or "").strip(),
            "tf_statements": {
                k: str(stmts.get(k, "")).strip() for k in ("a", "b", "c", "d")
            },
            "tf_truth_map": {
                k: bool(tmap.get(k, False)) for k in ("a", "b", "c", "d")
            },
            "giai_thich": str(giai_thich or "").strip(),
        }
        base["tf_answers_verified"] = True
        base["question_json"] = q_json
    elif loai == "SHORT_ANSWER":
        base["question_json"] = {
            "cau_hoi": str(stem or "").strip(),
            "dap_an_ngan": str(dap_an_ngan or "").strip(),
            "giai_thich": str(giai_thich or "").strip(),
        }
    elif loai == "ESSAY_CODE":
        base["question_json"] = {
            "tinh_huong": str(tinh_huong or "").strip(),
            "yeu_cau_hoc_sinh": str(yeu_cau_hoc_sinh or stem or "").strip(),
            "dap_an_mau": str(dap_an_mau or "").strip(),
            "giai_thich": str(giai_thich or "").strip(),
        }
        base["visible_tests"] = list(visible_tests or [])
        base["hidden_tests"] = list(hidden_tests or [])
    else:
        raise ValueError(f"Không hỗ trợ dạng câu hỏi '{loai}'.")
    return base


def _build_services(
    config: StudentModuleConfig,
    vram_lock: Any = None,
) -> dict[str, Any]:
    """Khởi tạo và lưu trữ tập dịch vụ cốt lõi trong `st.session_state` (`ARCH-06`)."""
    cache_key = _k("services_bundle")
    sig_key = _k("services_sig")
    sig = (
        str(config.repo_root),
        config.deployment_env,
        config.inference_mode,
        config.api_base_url,
        config.api_model,
        config.ollama_model,
        config.classroom_passcode,
        config.teacher_pin,
        config.teacher_pin_hash,
        config.rate_limit_per_min,
        str(config.telemetry_db_path),
        str(config.practice_vault_path),
        str(config.exam_vault_path),
        str(config.legacy_question_bank_path),
        str(config.redaction_audit_path),
    )
    if cache_key in st.session_state and st.session_state.get(sig_key) == sig:
        cached = st.session_state[cache_key]
        cached["config"] = config
        cached["vault"].reload_if_changed()
        cached["nlc_labels"] = load_nlc_labels(config.ma_tran_path)
        return cached

    vault = QuestionVault(config=config)
    sgk_store = SGKStore(
        glossary_path=config.glossary_path,
        chroma_sqlite_path=config.chroma_sqlite_path,
    )
    storage = TelemetryStorage(db_path=config.telemetry_db_path)
    mastery_engine = MasteryEngine(storage=storage)
    recommender = AdaptiveRecommender(
        vault=vault,
        mastery_engine=mastery_engine,
        storage=storage,
    )
    vram_coord = VRAMCoordinator(
        injected_lock=vram_lock,
        lock_file_path=config.vram_lock_path,
        acquire_timeout_sec=config.vram_acquire_timeout_sec,
    )
    adapter = create_inference_adapter(
        config=config,
        vram_coordinator=vram_coord,
        sgk_store=sgk_store,
    )
    tutor_service = TutorService(
        config=config,
        vault=vault,
        sgk_store=sgk_store,
        storage=storage,
        mastery_engine=mastery_engine,
        adapter=adapter,
        vram_coordinator=vram_coord,
    )
    bundle: dict[str, Any] = {
        "config": config,
        "vault": vault,
        "sgk_store": sgk_store,
        "storage": storage,
        "mastery_engine": mastery_engine,
        "recommender": recommender,
        "tutor_service": tutor_service,
        "state_machine": SocraticStateMachine(),
        "nlc_labels": load_nlc_labels(config.ma_tran_path),
    }
    # Gắn ExamSessionService khi đã được cài đặt ở Pha 3
    try:
        from student_module.tutoring.exam_service import ExamSessionService

        bundle["exam_service"] = ExamSessionService(
            vault=vault,
            storage=storage,
            grader=tutor_service.grader,
        )
    except Exception:
        bundle["exam_service"] = None

    st.session_state[cache_key] = bundle
    st.session_state[sig_key] = sig
    return bundle


def _check_rate_limit(student_id: str, max_per_min: int) -> tuple[bool, int]:
    """Giới hạn số lượt chạy mã/nộp bài mỗi phút theo từng `student_id`."""
    key = _sk(student_id, "rate_limit_timestamps")
    now = time.monotonic()
    history: deque[float] = st.session_state.setdefault(key, deque())
    while history and (now - history[0]) > 60.0:
        history.popleft()
    if len(history) >= max_per_min:
        wait_sec = max(1, int(60.0 - (now - history[0])))
        return False, wait_sec
    history.append(now)
    return True, 0


def _count_redaction_audit_lines(audit_path: Optional[Path]) -> int:
    if not audit_path or not Path(audit_path).is_file():
        return 0
    try:
        with Path(audit_path).open("r", encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())
    except OSError:
        return 0


def _render_student_identity_and_auth(
    config: StudentModuleConfig,
    storage: TelemetryStorage,
    *,
    embedded: bool,
) -> Optional[str]:
    """
    Khu vực định danh & xác thực Học sinh (`ARCH-06`, `STOR-03`):
    - Khi `embedded=True`: render gọn trong `st.container()` phía trên khu vực Học sinh (0 gọi `st.sidebar`).
    - Khi `embedded=False`: render trong `st.sidebar`.
    - Kiểm tra mã giả danh hợp lệ (`HS_<LOP>_<STT>`, 0 PII) và xác thực token roster / `CLASSROOM_PASSCODE`.
    """
    current_sid = str(st.session_state.get(_k("student_id"), "HS_10A1_01")).strip() or "HS_10A1_01"

    if embedded:
        with st.container(border=True):
            c_id, c_tok, c_info = st.columns([2, 2, 3])
            with c_id:
                entered_sid = st.text_input(
                    "👤 Mã ẩn danh học sinh:",
                    value=current_sid,
                    key=_k("student_id_input_emb"),
                    help="Định dạng chuẩn: HS_<LỚP>_<STT> (VD: HS_10A1_01). Không nhập họ tên thật.",
                ).strip() or "HS_10A1_01"
            with c_tok:
                entered_token = st.text_input(
                    "🔑 Mã lớp / Token học sinh (nếu có):",
                    type="password",
                    key=_k("student_token_input_emb"),
                    placeholder="Nhập mã lớp hoặc token...",
                ).strip()
            with c_info:
                st.caption(
                    f"🔒 **Privacy-by-Design** · Môi trường: `{config.deployment_env}` "
                    f"· Suy luận: `{config.inference_mode}` · Tốc độ: `{config.rate_limit_per_min}` lượt/phút"
                )
    else:
        with st.sidebar:
            st.header("👤 Định danh Ẩn danh (Privacy-by-Design)")
            entered_sid = st.text_input(
                "Mã ẩn danh học sinh:",
                value=current_sid,
                key=_k("student_id_input"),
                help="Chỉ dùng mã giả danh chuẩn HS_<LỚP>_<STT> (VD: HS_10A1_01).",
            ).strip() or "HS_10A1_01"
            entered_token = st.text_input(
                "Mã lớp / Token học sinh (nếu lớp yêu cầu):",
                type="password",
                key=_k("student_token_input"),
                placeholder="Ví dụ: TIN10-2026",
            ).strip()
            st.caption(
                "🔒 **Bảo mật:** Tuyệt đối KHÔNG nhập họ tên thật, số điện thoại, CCCD hay email cá nhân."
            )
            st.divider()
            st.caption(f"Môi trường: `{config.deployment_env}`")
            st.caption(f"Chế độ suy luận: `{config.inference_mode}`")
            st.caption(f"Giới hạn tốc độ: `{config.rate_limit_per_min}` lượt/phút")

    # Kiểm tra roster nếu mã học sinh đã được giáo viên cấp token riêng
    roster_checked_key = _sk(entered_sid, "auth_verified")
    has_roster = storage.has_roster_entries()
    if has_roster or config.classroom_passcode:
        if not st.session_state.get(roster_checked_key):
            ok_token, reason = storage.verify_student_access(
                entered_sid,
                entered_token,
                fallback_classroom_passcode=config.classroom_passcode or None,
            )
            if ok_token and entered_token:
                st.session_state[roster_checked_key] = True
            else:
                st.warning(
                    f"🔒 Lớp học đang bật kiểm soát danh sách/mã lớp ({reason}). "
                    "Em hãy nhập đúng **Mã lớp / Token học sinh** do giáo viên cấp."
                )
                return None

    try:
        ensured_set: set[str] = st.session_state.setdefault(_k("ensured_students"), set())
        if entered_sid not in ensured_set:
            storage.ensure_student(entered_sid)
            ensured_set.add(entered_sid)
    except ValueError as exc:
        st.error(f"🚫 Mã học sinh không hợp lệ (chống PII): {exc}")
        return None

    st.session_state[_k("student_id")] = entered_sid
    return entered_sid


def _render_mode_badge_and_banner(config: StudentModuleConfig) -> None:
    if config.inference_mode == "local_ollama":
        badge_html = (
            '<span class="sm-badge sm-badge-local">'
            f"Local Ollama ({config.ollama_model}) — 100% Ngoại tuyến"
            "</span>"
        )
        st.markdown(badge_html, unsafe_allow_html=True)
    elif config.inference_mode == "openai_compatible_redacted":
        st.markdown(
            '<div class="sm-banner-api">'
            "⚠️ DEV API MODE — SYNTHETIC / VAULT B ONLY "
            "(Dữ liệu đi qua PayloadRedactor ẩn danh PII; tuyệt đối không dùng đề thi thật Vault A)"
            "</div>",
            unsafe_allow_html=True,
        )
        badge_html = (
            '<span class="sm-badge sm-badge-api">'
            f"Redacted API ({config.api_model or 'OpenAI-compatible'})"
            "</span>"
        )
        st.markdown(badge_html, unsafe_allow_html=True)
    else:
        badge_html = (
            '<span class="sm-badge sm-badge-offline">'
            "Offline 0-VRAM (&lt;50ms) — Gia sư Tất định SGK"
            "</span>"
        )
        st.markdown(badge_html, unsafe_allow_html=True)


def _render_tier_stepper(session: HintSessionState) -> None:
    """Thanh tiến trình trực quan 4 bước Socratic (Bước 0 -> Tầng 1 -> Tầng 2 -> Tầng 3)."""
    state = session.state
    if state in TERMINAL_STATES and state != S6_TIER3_VERIFIED_REVEAL:
        active_idx = 4
    elif state == S6_TIER3_VERIFIED_REVEAL:
        active_idx = 3
    elif state in (S4_TIER2_SHOWN, S5_ELIGIBLE_TIER3):
        active_idx = 2
    elif state in (S2_TIER1_SHOWN, S3_ELIGIBLE_TIER2):
        active_idx = 1
    else:
        active_idx = 0

    steps = [
        "Bước 0: Tự làm",
        "Tầng 1: Định hướng",
        "Tầng 2: Khung giải",
        "Tầng 3: Lời giải chuẩn SGK",
    ]
    parts = ['<div class="sm-tier-bar">']
    for idx, label in enumerate(steps):
        if idx < active_idx:
            cls = "sm-tier-step sm-tier-done"
            prefix = "✓ "
        elif idx == active_idx:
            cls = "sm-tier-step sm-tier-active"
            prefix = "▶ "
        else:
            cls = "sm-tier-step"
            prefix = ""
        parts.append(f'<span class="{cls}">{prefix}{label}</span>')
    parts.append("</div>")
    st.markdown("".join(parts), unsafe_allow_html=True)


def _get_or_create_session(
    tutor_service: TutorService,
    student_id: str,
    content_uid: str,
) -> HintSessionState:
    """Khôi phục phiên từ SQLite `sessions` khi học sinh F5 trình duyệt (`STOR-02`)."""
    sessions: dict[str, HintSessionState] = st.session_state.setdefault(
        _sk(student_id, "hint_sessions"), {}
    )
    cached = sessions.get(content_uid)
    if cached is None:
        sessions[content_uid] = tutor_service.start_or_resume_session(
            student_id, content_uid
        )
        st.session_state.setdefault(_sk(student_id, "item_start_ts"), {})[
            content_uid
        ] = time.monotonic()
    elif cached.transfer_required and not cached.transfer_completed:
        # Đồng bộ tức thì cờ transfer_completed từ SQLite sau khi học sinh giải xong bài tương đương
        sessions[content_uid] = tutor_service.start_or_resume_session(
            student_id, content_uid
        )
    return sessions[content_uid]


def _render_diagnosis_card(diag: DeterministicErrorDiagnosisPacket) -> None:
    """Hiển thị thẻ chẩn đoán tất định từ AutoGrader (TUYỆT ĐỐI không lộ hidden test I/O)."""
    if diag.status == "PASS":
        st.success(
            f"✅ **ĐẠT (PASS)** — Điểm thô: **{diag.raw_score:.2f}** "
            f"| Test hiển thị: **{diag.passed_visible}/{diag.total_visible}** "
            f"| Test ẩn: **{diag.passed_hidden}/{diag.total_hidden}**"
        )
    else:
        st.error(
            f"❌ **{diag.status}** — Điểm thô: **{diag.raw_score:.2f}** "
            f"| Test hiển thị: **{diag.passed_visible}/{diag.total_visible}** "
            f"| Test ẩn: **{diag.passed_hidden}/{diag.total_hidden}**"
        )

    if diag.gaming_suspected:
        st.warning(
            "⚠️ **Cảnh báo chống gian lận (Hardcode/Spoof):** "
            "Bài làm vượt qua test mẫu nhưng không vượt qua test ẩn. "
            "Hãy viết thuật toán tổng quát theo yêu cầu đề bài!"
        )

    if diag.error_line is not None or diag.sanitized_error_msg:
        line_info = f"Dòng {diag.error_line}: " if diag.error_line is not None else ""
        st.info(f"🔍 **Chẩn đoán:** {line_info}{diag.sanitized_error_msg}")

    if diag.ast_rubric_violations:
        st.warning(
            "📐 **Vi phạm cấu trúc AST / Rubric:** "
            + "; ".join(diag.ast_rubric_violations)
        )

    if diag.visible_diffs:
        rows = []
        for d in diag.visible_diffs:
            rows.append(
                {
                    "Test mẫu": d.test_name,
                    "Kết quả": "✅ Đạt" if d.passed else "❌ Sai",
                    "Đầu vào": d.input_summary,
                    "Kỳ vọng": d.expected_output,
                    "Thực tế": d.actual_output,
                }
            )
        st.dataframe(rows, use_container_width=True, hide_index=True)


def _render_question_workspace(
    item: PublicItemDTO,
    session: HintSessionState,
    services: dict[str, Any],
    student_id: str,
) -> None:
    """Hiển thị đề bài theo đúng 4 định dạng từ PublicItemDTO + Khu vực Gia sư Socratic."""
    tutor_service: TutorService = services["tutor_service"]
    state_machine: SocraticStateMachine = services["state_machine"]
    config: StudentModuleConfig = services["config"]
    uid = item.content_uid

    st.markdown(
        f"### {item.bai_hoc} · {_TYPE_LABELS.get(item.loai_cau_hoi, item.loai_cau_hoi)} "
        f"· Mức độ `{item.muc_do}` · NLc: `{', '.join(item.chi_bao_NLc) or 'N/A'}`"
    )
    _render_tier_stepper(session)

    col_q, col_tutor = st.columns([3, 2], gap="large")

    with col_q:
        if item.loai_cau_hoi != "ESSAY_CODE" and item.stem:
            st.markdown(item.stem)

        submitted_payload: Any = None
        submit_clicked = False

        if item.loai_cau_hoi == "MCQ":
            option_keys = sorted(item.choices.keys())
            choice = st.radio(
                "Chọn 1 đáp án đúng:",
                options=option_keys,
                index=None,
                format_func=lambda k: f"{k}. {item.choices.get(k, '')}",
                key=_sk(student_id, f"mcq_{uid}"),
            )
            submit_clicked = st.button(
                "Nộp bài / Kiểm tra",
                type="primary",
                key=_sk(student_id, f"submit_mcq_{uid}"),
            )
            submitted_payload = choice

        elif item.loai_cau_hoi == "TRUE_FALSE":
            st.caption("Quy chế 2025: 1 ý đúng = 0.10đ | 2 ý = 0.25đ | 3 ý = 0.50đ | 4 ý = 1.00đ")
            tf_answers: dict[str, bool] = {}
            for sub_key in sorted(item.tf_statements.keys()):
                st.markdown(f"**{sub_key})** {item.tf_statements[sub_key]}")
                val = st.radio(
                    f"Nhận định {sub_key}",
                    options=["Đúng", "Sai"],
                    horizontal=True,
                    index=None,
                    label_visibility="collapsed",
                    key=_sk(student_id, f"tf_{uid}_{sub_key}"),
                )
                if val is not None:
                    tf_answers[sub_key] = val == "Đúng"
            submit_clicked = st.button(
                "Nộp bài bậc thang 2025",
                type="primary",
                key=_sk(student_id, f"submit_tf_{uid}"),
            )
            submitted_payload = tf_answers

        elif item.loai_cau_hoi == "SHORT_ANSWER":
            ans_text = st.text_input(
                "Nhập đáp án ngắn của em:",
                key=_sk(student_id, f"short_{uid}"),
                placeholder="Nhập số hoặc từ khóa ngắn (hỗ trợ cả dấu phẩy thập phân 12,5)...",
            )
            submit_clicked = st.button(
                "Nộp đáp án ngắn",
                type="primary",
                key=_sk(student_id, f"submit_short_{uid}"),
            )
            submitted_payload = ans_text

        elif item.loai_cau_hoi == "ESSAY_CODE":
            if item.tinh_huong:
                st.info(f"**Tình huống:** {item.tinh_huong}")
            if item.yeu_cau_hoc_sinh:
                st.markdown(f"**Yêu cầu:** {item.yeu_cau_hoc_sinh}")
            elif item.stem:
                st.markdown(item.stem)
            if item.entry_function:
                st.caption(f"Tên hàm bắt buộc: `{item.entry_function}`")
            if item.input_var_names:
                st.caption(f"Biến đầu vào kiểm thử: `{', '.join(item.input_var_names)}`")

            if item.visible_tests:
                st.markdown("**Bảng kiểm thử công khai (Visible Tests):**")
                vis_rows = []
                for tc in item.visible_tests:
                    if tc.stdin:
                        inp_str = tc.stdin.replace("\n", " | ")
                    elif tc.call_args or tc.call_kwargs:
                        inp_str = f"args={list(tc.call_args)}, kwargs={tc.call_kwargs}"
                    elif tc.var_overrides:
                        inp_str = str(tc.var_overrides)
                    else:
                        inp_str = "(không có)"
                    exp_str = (
                        tc.expected_stdout
                        if tc.expected_stdout is not None
                        else str(tc.expected_return)
                    )
                    vis_rows.append(
                        {"Tên test": tc.name, "Đầu vào mẫu": inp_str, "Đầu ra kỳ vọng": exp_str}
                    )
                st.dataframe(vis_rows, use_container_width=True, hide_index=True)

            if item.public_rubric_summary:
                with st.expander("📋 Tiêu chí đánh giá công khai (đã ẩn đầu ra mẫu)"):
                    for line in item.public_rubric_summary:
                        st.markdown(f"- {line}")

            code_val = st.text_area(
                "Viết mã Python 3 của em tại đây:",
                height=220,
                key=_sk(student_id, f"code_{uid}"),
                placeholder="# Viết lời giải Python 3...\n",
            )
            submit_clicked = st.button(
                "Chạy & Chấm Đa Test-case (AST Sandbox)",
                type="primary",
                key=_sk(student_id, f"submit_code_{uid}"),
            )
            submitted_payload = code_val

        if submit_clicked:
            allowed_rate, wait_sec = _check_rate_limit(
                student_id, config.rate_limit_per_min
            )
            if not allowed_rate:
                st.error(
                    f"⏳ Em đang nộp bài quá nhanh (giới hạn {config.rate_limit_per_min} lượt/phút). "
                    f"Vui lòng đợi {wait_sec} giây."
                )
            elif (
                submitted_payload is None
                or (isinstance(submitted_payload, str) and not submitted_payload.strip())
                or (isinstance(submitted_payload, dict) and len(submitted_payload) == 0)
            ):
                st.warning("Em hãy nhập hoặc chọn câu trả lời trước khi nộp bài nhé!")
            else:
                start_ts = st.session_state.get(
                    _sk(student_id, "item_start_ts"), {}
                ).get(uid, time.monotonic())
                dwell = max(0.0, time.monotonic() - start_ts)
                try:
                    with st.spinner("Đang chấm bài và phân tích AST..."):
                        updated_sess, diag, gate_msg = tutor_service.submit_attempt(
                            session=session,
                            submission_payload=submitted_payload,
                            dwell_sec=dwell,
                        )
                    sess_map = st.session_state[_sk(student_id, "hint_sessions")]
                    sess_map[uid] = updated_sess
                    if updated_sess.state == "S_SOLVED_INDEPENDENT":
                        for k_uid, prev_s in list(sess_map.items()):
                            if (
                                prev_s.transfer_required
                                and not prev_s.transfer_completed
                                and prev_s.transfer_variant_uid == uid
                            ):
                                prev_s.transfer_completed = True
                    st.session_state[_sk(student_id, f"last_gate_msg_{uid}")] = gate_msg
                    st.session_state[_sk(student_id, f"last_gate_rejected_{uid}")] = (
                        diag.status in ("GATE_REJECTED", "NON_CODE_REJECTED", "PING_PONG_REJECTED")
                    )
                    st.session_state[_sk(student_id, "profile_needs_refresh")] = True
                    st.rerun()
                except RateLimitExceededError as exc:
                    st.warning(f"⏳ {exc}")

        gate_note = st.session_state.get(_sk(student_id, f"last_gate_msg_{uid}"))
        if gate_note:
            if st.session_state.get(_sk(student_id, f"last_gate_rejected_{uid}")):
                st.warning(f"🔒 {gate_note}")
            else:
                st.caption(f"ℹ️ {gate_note}")

        if session.last_diagnosis is not None:
            _render_diagnosis_card(session.last_diagnosis)

        if session.state in TERMINAL_STATES:
            verified = tutor_service.get_verified_solution(session)
            if verified:
                with st.expander("📘 Lời giải chuẩn SGK & Tiêu chí chấm điểm", expanded=True):
                    if verified.get("dap_an_mau"):
                        st.code(verified["dap_an_mau"], language="python")
                    if verified.get("dap_an"):
                        st.markdown(f"**Đáp án đúng:** `{verified['dap_an']}`")
                    if verified.get("dap_an_ngan"):
                        st.markdown(f"**Đáp án ngắn:** `{verified['dap_an_ngan']}`")
                    if verified.get("tf_truth_map"):
                        tf_str = ", ".join(
                            f"{k}: {'Đúng' if v else 'Sai'}"
                            for k, v in sorted(verified["tf_truth_map"].items())
                        )
                        st.markdown(f"**Bảng Đúng/Sai:** {tf_str}")
                    if verified.get("verified_explanation"):
                        st.markdown(f"**Giải thích:** {verified['verified_explanation']}")
                    if verified.get("tieu_chi_cham_diem"):
                        st.markdown("**Tiêu chí chấm điểm:**")
                        for crit in verified["tieu_chi_cham_diem"]:
                            st.markdown(f"- {crit}")
                    if verified.get("trich_dan_sgk"):
                        st.caption(f"📚 Nguồn SGK: {verified['trich_dan_sgk']}")

            if session.transfer_required and not session.transfer_completed:
                st.warning(
                    "🎯 **Yêu cầu chuyển giao sau Tầng 3:** Em hãy tự hoàn thành bài tương đương "
                    "không dùng gợi ý để xác nhận thực sự hiểu kiến thức và nhận điểm chuyển giao!"
                )

            if st.button(
                "🔄 Làm ngay 1 bài tương đương (Chuyển giao đẳng cấu)",
                key=_sk(student_id, f"transfer_{uid}"),
                type="primary" if session.transfer_required else "secondary",
            ):
                variant = tutor_service.get_transfer_variant(session)
                if variant is not None:
                    queue: list[PublicItemDTO] = list(
                        st.session_state.get(_sk(student_id, "active_queue"), [])
                    )
                    queue.append(variant)
                    st.session_state[_sk(student_id, "active_queue")] = queue
                    st.session_state[_sk(student_id, "active_index")] = len(queue) - 1
                    st.rerun()
                else:
                    st.info("Hiện chưa có biến thể tương đương khác trong Kho Luyện tập cho bài này.")

    with col_tutor:
        st.markdown("#### 🤖 Gia sư Socratic 3 Tầng")
        st.caption(
            f"Trạng thái: `{session.state}` · Lượt nộp: `{session.attempt_count}` "
            f"· Tầng đã mở: `{session.highest_tier_unlocked}/3`"
        )

        btn_cols = st.columns(3)
        for idx, (tier_num, label) in enumerate(
            [
                (1, "Xin gợi ý Tầng 1"),
                (2, "Xin gợi ý Tầng 2"),
                (3, "Mở lời giải Tầng 3"),
            ]
        ):
            can_req, _reason = state_machine.can_request_hint(session, tier_num)
            with btn_cols[idx]:
                if st.button(
                    label,
                    disabled=not can_req,
                    key=_sk(student_id, f"hint_t{tier_num}_{uid}"),
                    use_container_width=True,
                ):
                    try:
                        with st.spinner(f"Gia sư đang soạn gợi ý Tầng {tier_num}..."):
                            updated_sess, _msg = tutor_service.request_hint(
                                session=session, target_tier=tier_num
                            )
                        st.session_state[_sk(student_id, "hint_sessions")][uid] = updated_sess
                        st.session_state[_sk(student_id, "profile_needs_refresh")] = True
                        st.rerun()
                    except (StateTransitionError, PermissionError, RateLimitExceededError) as exc:
                        st.warning(str(exc))

        next_tier = min(3, session.highest_tier_unlocked + 1)
        if session.state not in TERMINAL_STATES:
            can_next, lock_reason = state_machine.can_request_hint(session, next_tier)
            if not can_next and lock_reason:
                st.info(f"🔒 **Để mở Tầng {next_tier}:** {lock_reason}")

        for msg in session.messages:
            chat_role = "user" if msg.role == "student" else "assistant"
            with st.chat_message(chat_role):
                st.markdown(msg.text)
                if msg.role != "student" and msg.inference_provider:
                    st.caption(
                        f"Tầng {msg.tier} · Nguồn: `{msg.inference_provider}`"
                        + (" · [Lọc rò rỉ]" if msg.leak_filtered else "")
                    )

        if session.state == S4_TIER2_SHOWN:
            remaining_q = max(
                0, MAX_CONCEPTUAL_QUESTIONS - session.conceptual_questions_used
            )
            st.markdown(
                f"**Hỏi khái niệm SGK** (còn `{remaining_q}/{MAX_CONCEPTUAL_QUESTIONS}` câu)"
            )
            q_text = st.text_input(
                "Đặt câu hỏi khái niệm (VD: vòng lặp while khác for thế nào?)",
                key=_sk(student_id, f"concept_q_{uid}"),
                disabled=remaining_q <= 0,
            )
            if st.button(
                "Hỏi Gia sư SGK",
                key=_sk(student_id, f"concept_btn_{uid}"),
                disabled=remaining_q <= 0,
            ):
                if q_text.strip():
                    try:
                        with st.spinner("Gia sư đang tra cứu SGK..."):
                            updated_sess, _msg = tutor_service.ask_conceptual_question(
                                session=session, question_text=q_text.strip()
                            )
                        st.session_state[_sk(student_id, "hint_sessions")][uid] = updated_sess
                        st.rerun()
                    except (
                        StateTransitionError,
                        PermissionError,
                        RateLimitExceededError,
                        ValueError,
                    ) as exc:
                        st.warning(str(exc))


def _render_tab_practice(services: dict[str, Any], student_id: str) -> None:
    vault: QuestionVault = services["vault"]
    recommender: AdaptiveRecommender = services["recommender"]
    tutor_service: TutorService = services["tutor_service"]

    mode_options = [
        "Bộ Chẩn đoán Khởi đầu (8 câu)",
        "Bộ Ôn tập Thích ứng <60% (60/20/20)",
        "Lọc tự do theo Bài 16–32 / Dạng câu / Mức độ",
    ]
    pending_mode = st.session_state.pop(_sk(student_id, "pending_practice_mode"), None)
    radio_key = _sk(student_id, "practice_mode_radio")
    if pending_mode in mode_options:
        st.session_state[radio_key] = pending_mode
    elif st.session_state.get(radio_key) not in mode_options:
        st.session_state[radio_key] = mode_options[0]

    selected_mode = st.radio(
        "Chế độ luyện tập:",
        options=mode_options,
        horizontal=True,
        key=radio_key,
    )

    if selected_mode == mode_options[0]:
        if st.button("🚀 Tạo Bộ Chẩn đoán 8 câu", key=_sk(student_id, "btn_diag_pack")):
            plan: RecommendationPlan = recommender.build_diagnostic_starter_pack(
                student_id, total_items=8
            )
            st.session_state[_sk(student_id, "active_queue")] = [
                it.public_item for it in plan.items
            ]
            st.session_state[_sk(student_id, "active_index")] = 0
            st.rerun()

    elif selected_mode == mode_options[1]:
        if st.button(
            "🎯 Tạo Bộ Ôn tập Thích ứng 60/20/20",
            key=_sk(student_id, "btn_adapt_pack"),
        ):
            plan = recommender.build_adaptive_practice_set(student_id, total_items=10)
            st.session_state[_sk(student_id, "active_queue")] = [
                it.public_item for it in plan.items
            ]
            st.session_state[_sk(student_id, "active_index")] = 0
            st.rerun()

    else:
        f1, f2, f3 = st.columns(3)
        with f1:
            lesson_choice = st.selectbox(
                "Bài học (SGK Tin 10):",
                options=["Tất cả"] + list(VALID_LESSONS),
                key=_sk(student_id, "filter_lesson"),
            )
        with f2:
            type_choice = st.selectbox(
                "Dạng câu hỏi:",
                options=["Tất cả"] + list(VALID_QUESTION_TYPES),
                key=_sk(student_id, "filter_type"),
            )
        with f3:
            diff_choice = st.selectbox(
                "Mức độ:",
                options=["Tất cả"] + list(VALID_DIFFICULTIES),
                key=_sk(student_id, "filter_diff"),
            )
        if st.button("🔎 Tải danh sách câu hỏi", key=_sk(student_id, "btn_filter_load")):
            items = vault.get_public_items(
                bai_hoc=None if lesson_choice == "Tất cả" else lesson_choice,
                loai_cau_hoi=None if type_choice == "Tất cả" else type_choice,
                muc_do=None if diff_choice == "Tất cả" else diff_choice,
            )
            st.session_state[_sk(student_id, "active_queue")] = items
            st.session_state[_sk(student_id, "active_index")] = 0
            st.rerun()

    q_key = _sk(student_id, "active_queue")
    idx_key = _sk(student_id, "active_index")
    if q_key not in st.session_state:
        st.session_state[q_key] = vault.get_public_items(limit=10)
        st.session_state[idx_key] = 0

    raw_queue: list[PublicItemDTO] = list(st.session_state.get(q_key, []))
    if raw_queue:
        live_queue = [
            live_it
            for it in raw_queue
            if (live_it := vault.get_public_item(it.content_uid)) is not None
        ]
        if len(live_queue) != len(raw_queue):
            purged_uids = {it.content_uid for it in raw_queue} - {
                it.content_uid for it in live_queue
            }
            sess_cache = st.session_state.get(_sk(student_id, "hint_sessions"))
            if isinstance(sess_cache, dict):
                for p_uid in purged_uids:
                    sess_cache.pop(p_uid, None)
            if not live_queue:
                live_queue = vault.get_public_items(limit=10)
            st.session_state[q_key] = live_queue
        queue = live_queue
    else:
        queue = []
    if not queue:
        st.info(
            "Không tìm thấy câu hỏi phù hợp trong Kho Luyện tập (Vault B). Hãy thử nới lỏng bộ lọc."
        )
        return

    idx = int(st.session_state.get(idx_key, 0))
    idx = max(0, min(idx, len(queue) - 1))

    nav1, nav2, nav3 = st.columns([1, 3, 1])
    with nav1:
        if st.button("⬅️ Câu trước", disabled=idx <= 0, key=_sk(student_id, "nav_prev")):
            st.session_state[idx_key] = idx - 1
            st.rerun()
    with nav2:
        st.markdown(
            f"<div style='text-align:center;font-weight:600;'>Câu {idx + 1} / {len(queue)}</div>",
            unsafe_allow_html=True,
        )
    with nav3:
        if st.button(
            "Câu tiếp ➡️",
            disabled=idx >= len(queue) - 1,
            key=_sk(student_id, "nav_next"),
        ):
            st.session_state[idx_key] = idx + 1
            st.rerun()

    current_item = queue[idx]
    session = _get_or_create_session(tutor_service, student_id, current_item.content_uid)
    _render_question_workspace(current_item, session, services, student_id)


def _snapshots_to_rows(
    snapshots: list[MasterySnapshot],
    label_map: Optional[dict[str, str]] = None,
) -> list[dict[str, Any]]:
    rows = []
    for snap in snapshots:
        band_label, _color = _BAND_META.get(snap.band, (snap.band, "#64748b"))
        display_key = (
            label_map.get(snap.axis_key, snap.axis_key) if label_map else snap.axis_key
        )
        rows.append(
            {
                "Trục đánh giá": display_key,
                "Thành thạo M (%)": round(snap.mastery_score * 100.0, 1),
                "Elo (θ)": round(snap.elo_rating, 2),
                "Tỷ lệ đạt thô (%)": round(snap.raw_pass_rate * 100.0, 1),
                "Phụ thuộc gợi ý (HDI)": round(snap.hdi, 2),
                "Số câu (n)": snap.n_items,
                "Độ tin cậy": snap.confidence,
                "Phân mức": band_label,
            }
        )
    return rows


def _render_tab_mastery(services: dict[str, Any], student_id: str) -> None:
    mastery_engine: MasteryEngine = services["mastery_engine"]
    recommender: AdaptiveRecommender = services["recommender"]
    nlc_labels: dict[str, str] = services.get("nlc_labels") or _NLC_LABELS

    needs_refresh = bool(
        st.session_state.pop(_sk(student_id, "profile_needs_refresh"), False)
    )
    profile = mastery_engine.get_student_profile(student_id, refresh=needs_refresh)
    lesson_snaps: list[MasterySnapshot] = profile.get("lessons", [])
    nlc_snaps: list[MasterySnapshot] = profile.get("nlc", [])
    weak_lessons = [
        s.axis_key for s in lesson_snaps if s.n_items > 0 and s.mastery_score < 0.60
    ]

    m1, m2, m3 = st.columns(3)
    with m1:
        st.metric("Mã học sinh (Ẩn danh)", student_id)
    with m2:
        assessed_lessons = sum(1 for s in lesson_snaps if s.n_items > 0)
        st.metric("Số bài đã luyện (Bài 16–32)", f"{assessed_lessons} / 17")
    with m3:
        st.metric("Lỗ hổng cần bù (<60%)", len(weak_lessons))

    if st.button(
        "🎯 Tạo ngay bộ bài bù lỗ hổng 60/20/20 (ưu tiên DAG tiên quyết)",
        type="primary",
        key=_sk(student_id, "btn_remediate_from_tab2"),
    ):
        plan = recommender.build_adaptive_practice_set(student_id, total_items=10)
        st.session_state[_sk(student_id, "active_queue")] = [
            it.public_item for it in plan.items
        ]
        st.session_state[_sk(student_id, "active_index")] = 0
        st.session_state[_sk(student_id, "pending_practice_mode")] = (
            "Bộ Ôn tập Thích ứng <60% (60/20/20)"
        )
        st.session_state[_sk(student_id, "tab2_remediate_notice")] = (
            f"Đã tạo bộ {len(plan.items)} câu hỏi thích ứng! Hãy chuyển sang **Tab 1 — Luyện tập** để bắt đầu."
        )
        st.rerun()

    remediate_notice = st.session_state.get(_sk(student_id, "tab2_remediate_notice"))
    if remediate_notice:
        st.success(remediate_notice)

    st.markdown("#### Trục 1: Thành thạo theo Bài học (Bài 16 – Bài 32)")
    st.dataframe(
        _snapshots_to_rows(lesson_snaps),
        use_container_width=True,
        hide_index=True,
    )

    st.markdown("#### Trục 2: 6 Chỉ báo Năng lực Tin học (NLc: CC1–CS3)")
    st.dataframe(
        _snapshots_to_rows(nlc_snaps, label_map=nlc_labels),
        use_container_width=True,
        hide_index=True,
    )

    st.divider()
    render_student_survey_section(
        storage=services["storage"],
        student_id=student_id,
        context_tag="portal",
        default_assignment_id="",
        auto_expand=False,
    )


_LIKERT_LABELS: dict[int, str] = {
    1: "1 — Hoàn toàn không đồng ý",
    2: "2 — Không đồng ý",
    3: "3 — Phân vân / Bình thường",
    4: "4 — Đồng ý",
    5: "5 — Hoàn toàn đồng ý",
}

SUS_SURVEY_ITEMS: tuple[tuple[str, str], ...] = (
    (
        "sus_q1",
        "1. [Thuận +] Em muốn sử dụng hệ thống luyện tập lập trình này thường xuyên để ôn tập môn Tin học 10.",
    ),
    (
        "sus_q2",
        "2. [Nghịch −] Em thấy hệ thống này phức tạp một cách không cần thiết.",
    ),
    (
        "sus_q3",
        "3. [Thuận +] Em thấy hệ thống dễ sử dụng trong quá trình làm bài và chạy thử mã Python.",
    ),
    (
        "sus_q4",
        "4. [Nghịch −] Em nghĩ mình sẽ cần sự trợ giúp của thầy cô hoặc kỹ thuật viên mới có thể sử dụng được hệ thống này.",
    ),
    (
        "sus_q5",
        "5. [Thuận +] Em thấy các chức năng trong hệ thống (luyện tập, chấm code Sandbox, gợi ý Socratic, hồ sơ năng lực) được tích hợp rất hài hòa.",
    ),
    (
        "sus_q6",
        "6. [Nghịch −] Em thấy có quá nhiều điểm chưa nhất quán trong cách hoạt động của hệ thống.",
    ),
    (
        "sus_q7",
        "7. [Thuận +] Em tin rằng hầu hết các bạn học sinh lớp 10 đều có thể làm quen và sử dụng hệ thống này rất nhanh.",
    ),
    (
        "sus_q8",
        "8. [Nghịch −] Em thấy hệ thống rườm rà, gây bất tiện khi thao tác làm bài.",
    ),
    (
        "sus_q9",
        "9. [Thuận +] Em cảm thấy hoàn toàn tự tin khi tự luyện tập lập trình Python trên hệ thống.",
    ),
    (
        "sus_q10",
        "10. [Nghịch −] Em đã phải tìm hiểu rất nhiều thứ trước khi có thể bắt đầu làm bài trên hệ thống này.",
    ),
)

TAM_SURVEY_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Nhân tố PU — Tính hữu ích cảm nhận",
        (
            (
                "tam_pu_1",
                "11. Hệ thống giúp em hiểu sâu hơn bản chất thuật toán và cấu trúc lệnh Python trong Chủ đề F (Bài 16–32).",
            ),
            (
                "tam_pu_2",
                "12. Việc luyện tập thích ứng theo lỗ hổng (<60%) giúp em cải thiện tốc độ và độ chính xác khi giải bài tập Tin học 10.",
            ),
            (
                "tam_pu_3",
                "13. Bảng Hồ sơ năng lực (điểm Elo & 6 chỉ báo NLc) giúp em nhận biết rõ bài học nào mình còn yếu để ôn tập đúng trọng tâm.",
            ),
        ),
    ),
    (
        "Nhân tố PEOU — Tính dễ sử dụng cảm nhận",
        (
            (
                "tam_peou_1",
                "14. Giao diện làm bài ở cả 4 dạng câu hỏi (Trắc nghiệm, Đúng/Sai, Trả lời ngắn, Viết code Python) rõ ràng và dễ hiểu.",
            ),
            (
                "tam_peou_2",
                "15. Thông báo kết quả chấm tự động từ Sandbox giúp em dễ dàng biết chương trình của mình đúng hay sai ở đâu.",
            ),
            (
                "tam_peou_3",
                "16. Các thao tác chuyển câu, xin gợi ý Socratic và nộp bài kiểm tra diễn ra mượt mà, không gây lúng túng.",
            ),
        ),
    ),
    (
        "Nhân tố SOC — Trải nghiệm Gia sư Socratic 3 tầng & Bài tập chuyển giao",
        (
            (
                "tam_socratic_1",
                "17. Các câu hỏi gợi mở Tầng 1 và Tầng 2 của Gia sư Socratic giúp em tự phát hiện chỗ sai trong code thay vì chép sẵn đáp án.",
            ),
            (
                "tam_socratic_2",
                "18. Trích dẫn kiến thức SGK Tin học 10 đi kèm gợi ý Socratic chính xác và sát với bài học trên lớp.",
            ),
            (
                "tam_socratic_3",
                "19. Bài tập tương đương (chuyển giao đẳng cấu) sau khi xem lời giải Tầng 3 giúp em tự kiểm chứng rằng mình đã thực sự hiểu bài.",
            ),
        ),
    ),
    (
        "Nhân tố BI — Ý định tiếp tục sử dụng",
        (
            (
                "tam_bi_1",
                "20. Em sẵn sàng tiếp tục sử dụng hệ thống này để tự ôn luyện cho các bài kiểm tra định kỳ môn Tin học 10.",
            ),
            (
                "tam_bi_2",
                "21. Em sẽ giới thiệu hệ thống luyện tập này cho các bạn cùng lớp hoặc khóa sau.",
            ),
        ),
    ),
)


def render_student_survey_section(
    storage: TelemetryStorage,
    student_id: str,
    *,
    context_tag: str = "portal",
    default_assignment_id: str = "",
    auto_expand: bool = False,
) -> None:
    """
    Form Khảo sát Trải nghiệm Học sinh chuẩn SUS (Brooke, 1996) + TAM mở rộng:
    - Tương thích đầy đủ cả chế độ chạy độc lập lẫn `embedded=True` trong `app_ui.py`.
    - Tự động tính điểm SUS (0–100, đảo chiều 5 câu chẵn) và tẩy sạch PII trong góp ý mở.
    """
    existing = storage.get_survey_response(student_id)
    notice_key = _sk(student_id, f"survey_saved_notice_{context_tag}")
    saved_msg = st.session_state.pop(notice_key, None)
    if saved_msg:
        st.success(saved_msg)

    if existing is not None:
        st.info(
            f"📋 **Phiếu Khảo sát SUS / TAM đã ghi nhận** cho `{student_id}` · "
            f"Điểm SUS: **{existing.sus_score:.1f} / 100.0** · "
            f"TAM trung bình: **{existing.tam_overall_mean:.2f} / 5.00** "
            f"*(bạn có thể mở bên dưới nếu muốn cập nhật lại)*."
        )
    elif auto_expand:
        st.info(
            "📋 **Bước cuối của phiên thực nghiệm:** Em vừa hoàn thành bài Kiểm tra Đầu ra (`POST_TEST`). "
            "Hãy dành 2 phút điền Phiếu Khảo sát Trải nghiệm SUS / TAM ẩn danh ngay bên dưới nhé!"
        )
    else:
        st.caption(
            "📋 Đã hoàn thành đợt luyện tập hoặc bài kiểm tra đầu ra (`POST_TEST`)? "
            "Mở mục dưới đây để gửi Phiếu Khảo sát Trải nghiệm Học sinh (`SUS / TAM`)."
        )

    expander_title = (
        "📋 Phiếu Khảo sát Trải nghiệm Học tập (Thang đo chuẩn SUS & TAM — Ẩn danh NCKH)"
        if existing is None
        else f"📋 Xem / Cập nhật Phiếu Khảo sát SUS & TAM (Điểm SUS hiện tại: {existing.sus_score:.1f}/100)"
    )

    with st.expander(expander_title, expanded=bool(auto_expand and existing is None)):
        st.caption(
            "Khảo sát hoàn toàn **ẩn danh** theo Nghị định 13/2023/NĐ-CP và không ảnh hưởng đến điểm số trên lớp. "
            "Thang điểm: **1 = Hoàn toàn không đồng ý** → **5 = Hoàn toàn đồng ý**."
        )
        cohort_opts = ["EXP_GROUP", "CTRL_GROUP", "PILOT_GROUP"]
        default_cohort = (
            existing.cohort_tag
            if (existing is not None and existing.cohort_tag in cohort_opts)
            else "EXP_GROUP"
        )
        chosen_cohort = st.selectbox(
            "Nhóm tham gia nghiên cứu (theo hướng dẫn của Giáo viên):",
            options=cohort_opts,
            index=cohort_opts.index(default_cohort),
            format_func=lambda c: {
                "EXP_GROUP": "EXP_GROUP — Nhóm Thực nghiệm (Cổng Học sinh & Gia sư Socratic)",
                "CTRL_GROUP": "CTRL_GROUP — Nhóm Đối chứng",
                "PILOT_GROUP": "PILOT_GROUP — Nhóm Thử nghiệm Thí điểm",
            }.get(c, c),
            key=_sk(student_id, f"survey_{context_tag}_cohort"),
        )

        st.markdown("##### Phần I — Thang đo Khả dụng Hệ thống SUS (Brooke, 1996 — 10 câu)")
        sus_values: list[int] = []
        for idx_q, (field_name, label_text) in enumerate(SUS_SURVEY_ITEMS, start=1):
            default_val = (
                int(getattr(existing, field_name))
                if existing is not None
                else (4 if idx_q % 2 == 1 else 2)
            )
            chosen_val = st.radio(
                label_text,
                options=[1, 2, 3, 4, 5],
                index=max(0, min(4, default_val - 1)),
                horizontal=True,
                format_func=lambda v: _LIKERT_LABELS.get(v, str(v)),
                key=_sk(student_id, f"survey_{context_tag}_{field_name}"),
            )
            sus_values.append(int(chosen_val))

        st.markdown("##### Phần II — Thang đo Chấp nhận Công nghệ & Gia sư Socratic (TAM — 11 câu)")
        tam_map: dict[str, int] = {}
        for group_title, group_items in TAM_SURVEY_GROUPS:
            st.markdown(f"**{group_title}**")
            for field_name, label_text in group_items:
                default_val = (
                    int(getattr(existing, field_name)) if existing is not None else 4
                )
                chosen_val = st.radio(
                    label_text,
                    options=[1, 2, 3, 4, 5],
                    index=max(0, min(4, default_val - 1)),
                    horizontal=True,
                    format_func=lambda v: _LIKERT_LABELS.get(v, str(v)),
                    key=_sk(student_id, f"survey_{context_tag}_{field_name}"),
                )
                tam_map[field_name] = int(chosen_val)

        st.markdown("##### Phần III — Ý kiến Đóng góp Mở *(Không ghi họ tên thật, SĐT hay Email)*")
        open_fb_val = st.text_area(
            "Điểm em thích nhất khi học với Gia sư Socratic & góp ý cải thiện hệ thống:",
            value=existing.open_feedback if existing is not None else "",
            height=90,
            key=_sk(student_id, f"survey_{context_tag}_open_fb"),
        )

        if st.button(
            "📤 Gửi Phiếu Khảo sát SUS / TAM",
            type="primary",
            key=_sk(student_id, f"survey_submit_{context_tag}"),
            use_container_width=True,
        ):
            rec = storage.save_survey_response(
                student_id,
                sus_answers=sus_values,
                tam_pu=[tam_map["tam_pu_1"], tam_map["tam_pu_2"], tam_map["tam_pu_3"]],
                tam_peou=[
                    tam_map["tam_peou_1"],
                    tam_map["tam_peou_2"],
                    tam_map["tam_peou_3"],
                ],
                tam_socratic=[
                    tam_map["tam_socratic_1"],
                    tam_map["tam_socratic_2"],
                    tam_map["tam_socratic_3"],
                ],
                tam_bi=[tam_map["tam_bi_1"], tam_map["tam_bi_2"]],
                cohort_tag=chosen_cohort,
                assignment_id=default_assignment_id,
                open_feedback=open_fb_val,
            )
            redact_note = (
                f" (đã tự động ẩn {rec.pii_redacted_count} chi tiết thông tin cá nhân)"
                if rec.pii_redacted_count > 0
                else ""
            )
            st.session_state[notice_key] = (
                f"✅ Đã lưu Phiếu Khảo sát SUS / TAM thành công! "
                f"Điểm SUS: **{rec.sus_score:.1f} / 100.0** · "
                f"TAM trung bình: **{rec.tam_overall_mean:.2f} / 5.00**{redact_note}."
            )
            st.rerun()


def _render_tab_exam(services: dict[str, Any], student_id: str) -> None:
    """Tab Kiểm tra Độc lập Pre-test / Post-test (khóa 100% Socratic, tách khỏi Elo luyện tập)."""
    exam_service = services.get("exam_service")
    if exam_service is None:
        st.info("Dịch vụ Kiểm tra Pre-test / Post-test đang khởi tạo.")
        return

    def _post_test_survey_hook(
        stu_id: str, assignment_id: str, _state: dict[str, Any]
    ) -> None:
        st.divider()
        render_student_survey_section(
            storage=services["storage"],
            student_id=stu_id,
            context_tag=f"post_{assignment_id}",
            default_assignment_id=assignment_id,
            auto_expand=True,
        )

    exam_service.render_streamlit_exam_tab(
        student_id=student_id,
        key_fn=_sk,
        post_submit_hook=_post_test_survey_hook,
    )


def _render_tab_admin(services: dict[str, Any]) -> None:
    """
    Tab 3 Quản trị Giáo viên (`STOR-03`, `ARCH-04`):
    - Khóa cứng sau cổng xác thực **Teacher PIN Gate** (học sinh không thể truy cập).
    - Hỗ trợ phát hành đủ 4 dạng câu hỏi vào Vault B.
    - Hỗ trợ xem, chỉnh sửa, duyệt hoặc xóa các câu trong `quarantined_items`.
    """
    config: StudentModuleConfig = services["config"]
    vault: QuestionVault = services["vault"]
    storage: TelemetryStorage = services["storage"]

    auth_key = _k("teacher_authenticated")
    if not st.session_state.get(auth_key, False):
        st.warning(
            "🔐 **Khu vực dành riêng cho Giáo viên / Nhóm Nghiên cứu.** "
            "Học sinh không có quyền xem dữ liệu lớp học hoặc chỉnh sửa Kho Luyện tập."
        )
        pin_input = st.text_input(
            "Nhập Mã PIN Giáo viên (`STUDENT_TEACHER_PIN`):",
            type="password",
            key=_k("teacher_pin_input"),
        )
        if st.button("Mở khóa Quản trị Giáo viên", type="primary", key=_k("teacher_pin_btn")):
            if verify_teacher_access(config, storage, pin_input):
                st.session_state[auth_key] = True
                st.rerun()
            else:
                st.error("🚫 Từ chối truy cập: Mã PIN Giáo viên không chính xác.")
        return

    col_top1, col_top2 = st.columns([5, 1])
    with col_top1:
        st.success("🔓 Đã xác thực quyền Quản trị Giáo viên.")
    with col_top2:
        if st.button("Đăng xuất GV", key=_k("teacher_logout_btn"), use_container_width=True):
            st.session_state[auth_key] = False
            st.rerun()

    vault.reload_if_changed()
    practice_items = vault.get_public_items()
    quarantined_items = vault.list_quarantined_items()
    vault_a_items = vault.list_exam_vault_canonical_items()
    audit_count = _count_redaction_audit_lines(config.redaction_audit_path)
    survey_records = storage.list_survey_responses()
    survey_count = len(survey_records)
    mean_sus_delta = (
        f"TB SUS: {sum(r.sus_score for r in survey_records) / survey_count:.1f}/100"
        if survey_count > 0
        else None
    )

    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        st.metric("Kho Luyện tập (Vault B)", len(practice_items))
    with c2:
        st.metric("Hàng đợi Kiểm dịch", len(quarantined_items))
    with c3:
        st.metric("Dấu vân tay Kho Thi (Vault A)", vault.vault_a_fingerprint_count)
    with c4:
        st.metric("Phiếu Khảo sát SUS/TAM", survey_count, delta=mean_sus_delta)
    with c5:
        st.metric("Nhật ký Redaction API", audit_count)

    st.markdown("#### 📥 Xuất dữ liệu Nghiên cứu (SPSS & SQLite Snapshot)")
    d1, d2, d3 = st.columns(3)
    with d1:
        csv_bytes = storage.export_spss_csv_bytes(extended=False)
        st.download_button(
            label="📊 Tải CSV SPSS chuẩn (25 cột)",
            data=csv_bytes,
            file_name="student_telemetry_spss_25cols.csv",
            mime="text/csv",
            key=_k("dl_spss_csv"),
            use_container_width=True,
        )
    with d2:
        csv_ext_bytes = storage.export_spss_csv_bytes(extended=True)
        st.download_button(
            label="📈 Tải CSV Mở rộng (29 cột Pre/Post)",
            data=csv_ext_bytes,
            file_name="student_telemetry_spss_enriched.csv",
            mime="text/csv",
            key=_k("dl_spss_ext_csv"),
            use_container_width=True,
        )
    with d3:
        db_bytes = storage.export_db_bytes()
        st.download_button(
            label="🗄️ Tải SQLite Snapshot (.db)",
            data=db_bytes,
            file_name="student_telemetry_snapshot.db",
            mime="application/octet-stream",
            key=_k("dl_sqlite_db"),
            use_container_width=True,
        )

    ds1, ds2 = st.columns(2)
    with ds1:
        survey_csv_bytes = storage.export_survey_spss_csv_bytes()
        st.download_button(
            label=f"📋 Tải Khảo sát SUS/TAM (survey_spss.csv · {survey_count} phiếu)",
            data=survey_csv_bytes,
            file_name="survey_spss.csv",
            mime="text/csv",
            key=_k("dl_survey_spss_csv"),
            use_container_width=True,
        )
    with ds2:
        merged_csv_bytes = storage.export_merged_research_spss_csv_bytes()
        st.download_button(
            label="🧬 Tải Bảng Ghép Nghiên cứu (merged_research_spss.csv)",
            data=merged_csv_bytes,
            file_name="merged_research_spss.csv",
            mime="text/csv",
            key=_k("dl_merged_research_spss_csv"),
            use_container_width=True,
        )

    exam_service = services.get("exam_service")
    if exam_service is not None:
        st.divider()
        st.markdown("#### 🧪 Quản lý & Giao Bài Kiểm tra Độc lập (Pre-test / Post-test)")
        st.caption(
            f"Kho Thi Độc lập (Vault A) hiện có **{len(vault_a_items)} câu hỏi** đã chuẩn hóa. "
            "Nếu Kho Thi đang trống, hệ thống sẽ tự động khởi tạo bộ câu hỏi định chuẩn độc lập "
            "(đủ 4 dạng chuẩn Bộ GD&ĐT, 0% nhiễm chéo Kho Luyện tập Vault B) khi tạo bài kiểm tra."
        )
        exam_notice = st.session_state.pop(_k("admin_exam_created_notice"), None)
        if exam_notice:
            st.success(exam_notice)

        default_exam_ids = {
            "PRE_TEST": "PRE_CHUDE_F_01",
            "POST_TEST": "POST_CHUDE_F_01",
        }
        default_exam_titles = {
            "PRE_TEST": "Kiểm tra Đầu vào (Pre-test) Chủ đề F — Tin học 10",
            "POST_TEST": "Kiểm tra Đầu ra (Post-test) Chủ đề F — Tin học 10",
        }

        with st.container(border=True):
            ex_c1, ex_c2, ex_c3 = st.columns([1, 1.4, 2.2])
            with ex_c1:
                adm_exam_mode = st.selectbox(
                    "Chế độ khảo thí:",
                    options=["PRE_TEST", "POST_TEST"],
                    key=_k("admin_exam_mode"),
                )
            last_adm_mode = st.session_state.get(_k("admin_last_exam_mode"))
            if last_adm_mode is not None and last_adm_mode != adm_exam_mode:
                if st.session_state.get(_k("admin_exam_id")) in default_exam_ids.values():
                    st.session_state[_k("admin_exam_id")] = default_exam_ids[adm_exam_mode]
                if st.session_state.get(_k("admin_exam_title")) in default_exam_titles.values():
                    st.session_state[_k("admin_exam_title")] = default_exam_titles[adm_exam_mode]
            st.session_state[_k("admin_last_exam_mode")] = adm_exam_mode
            st.session_state.setdefault(_k("admin_exam_id"), default_exam_ids[adm_exam_mode])
            st.session_state.setdefault(_k("admin_exam_title"), default_exam_titles[adm_exam_mode])

            with ex_c2:
                adm_exam_id = st.text_input(
                    "Mã bài kiểm tra (Assignment ID):",
                    key=_k("admin_exam_id"),
                )
            with ex_c3:
                adm_exam_title = st.text_input(
                    "Tiêu đề bài kiểm tra:",
                    key=_k("admin_exam_title"),
                )

            ex_c4, ex_c5, ex_c6 = st.columns([1.2, 1.2, 2.2])
            with ex_c4:
                adm_exam_minutes = st.number_input(
                    "Thời lượng (phút):",
                    min_value=1,
                    max_value=180,
                    value=30,
                    step=5,
                    key=_k("admin_exam_minutes"),
                )
            with ex_c5:
                default_q_cnt = max(1, min(50, len(vault_a_items)) if vault_a_items else 4)
                prev_va_cnt = st.session_state.get(_k("admin_last_vault_a_cnt"))
                if (
                    prev_va_cnt is not None
                    and len(vault_a_items) != prev_va_cnt
                    and len(vault_a_items) > 0
                ):
                    st.session_state[_k("admin_exam_qcount")] = default_q_cnt
                st.session_state[_k("admin_last_vault_a_cnt")] = len(vault_a_items)
                st.session_state.setdefault(_k("admin_exam_qcount"), default_q_cnt)
                adm_exam_qcount = st.number_input(
                    "Số câu hỏi tối đa:",
                    min_value=1,
                    max_value=50,
                    step=1,
                    key=_k("admin_exam_qcount"),
                )
            with ex_c6:
                st.write("")
                if st.button(
                    "➕ Tạo & Mở Bài kiểm tra Độc lập",
                    type="primary",
                    key=_k("admin_create_exam_btn"),
                    use_container_width=True,
                ):
                    clean_aid = str(adm_exam_id or "").strip()
                    clean_title = str(adm_exam_title or "").strip()
                    if not clean_aid or not clean_title:
                        st.error("Vui lòng nhập đầy đủ Mã bài kiểm tra và Tiêu đề bài kiểm tra.")
                    else:
                        try:
                            created_asg = exam_service.create_exam_assignment(
                                assignment_id=clean_aid,
                                title=clean_title,
                                assessment_mode=adm_exam_mode,
                                time_limit_sec=int(adm_exam_minutes) * 60,
                                max_items=int(adm_exam_qcount),
                                auto_bootstrap_vault_a=True,
                            )
                            st.session_state[_k("admin_exam_created_notice")] = (
                                f"✅ Đã tạo và mở bài kiểm tra `{created_asg['assignment_id']}` "
                                f"(`{created_asg['assessment_mode']}`, {len(created_asg['item_uids'])} câu, "
                                f"{int(adm_exam_minutes)} phút)! Học sinh có thể làm bài ngay tại "
                                "**Tab Kiểm tra Độc lập (Pre-test / Post-test)**."
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Không thể tạo bài kiểm tra: {exc}")

        existing_exams = [
            a
            for a in storage.list_assignments(active_only=False)
            if a["assessment_mode"] in ("PRE_TEST", "POST_TEST")
        ]
        if existing_exams:
            asg_rows = [
                {
                    "Mã bài kiểm tra": a["assignment_id"],
                    "Chế độ": a["assessment_mode"],
                    "Tiêu đề": a["title"],
                    "Số câu": len(a["item_uids"]),
                    "Thời lượng (phút)": max(1, int(a["time_limit_sec"]) // 60),
                    "Mã đề gốc": a["exam_code"],
                    "Trạng thái": "🟢 Đang mở" if a["active"] else "⚪ Đã đóng",
                }
                for a in existing_exams
            ]
            st.dataframe(asg_rows, use_container_width=True, hide_index=True)
            toggle_cols = st.columns(min(4, len(existing_exams)))
            for idx_ex, a_row in enumerate(existing_exams):
                aid_row = a_row["assignment_id"]
                is_act = bool(a_row["active"])
                btn_lbl = (
                    f"⏸️ Đóng đề {aid_row}" if is_act else f"▶️ Mở lại đề {aid_row}"
                )
                with toggle_cols[idx_ex % len(toggle_cols)]:
                    if st.button(
                        btn_lbl,
                        key=_k(f"admin_toggle_exam_{aid_row}"),
                        use_container_width=True,
                    ):
                        storage.set_assignment_active(aid_row, not is_act)
                        st.rerun()

    st.divider()
    st.markdown("#### 📤 Phát hành Câu hỏi vào Kho Luyện tập (Vault B — Hỗ trợ đủ 4 dạng)")
    rel_type = st.selectbox(
        "Chọn dạng câu hỏi phát hành:",
        options=list(VALID_QUESTION_TYPES),
        format_func=lambda t: _TYPE_LABELS.get(t, t),
        key=_k("rel_qtype_select"),
    )

    with st.form(key=_k("teacher_release_form_v2")):
        fc1, fc2 = st.columns(2)
        with fc1:
            rel_lesson = st.selectbox("Bài học:", options=list(VALID_LESSONS), index=4)
        with fc2:
            rel_diff = st.selectbox("Mức độ:", options=list(VALID_DIFFICULTIES), index=1)

        rel_stem = ""
        rel_choices: dict[str, str] = {}
        rel_ans = "A"
        rel_tf_stmts: dict[str, str] = {}
        rel_tf_truth: dict[str, bool] = {}
        rel_sa_ans = ""
        rel_tinh_huong = ""
        rel_yeu_cau = ""
        rel_code = ""
        rel_vis_json = "[]"
        rel_hid_json = "[]"

        if rel_type == "MCQ":
            rel_stem = st.text_area(
                "Nội dung câu hỏi (MCQ):",
                value="Trong Python, hàm nào dùng để lấy số lượng phần tử của danh sách `ds`?",
            )
            rel_choices["A"] = st.text_input("Phương án A:", value="len(ds)")
            rel_choices["B"] = st.text_input("Phương án B:", value="size(ds)")
            rel_choices["C"] = st.text_input("Phương án C:", value="count(ds)")
            rel_choices["D"] = st.text_input("Phương án D:", value="length(ds)")
            rel_ans = st.selectbox("Đáp án đúng:", options=["A", "B", "C", "D"], index=0)

        elif rel_type == "TRUE_FALSE":
            rel_stem = st.text_area(
                "Câu dẫn chung (TRUE_FALSE):",
                value="Cho danh sách `ds = [10, 20, 30]`. Xét các nhận định sau:",
            )
            defaults_tf = [
                ("a", "len(ds) có giá trị bằng 3.", True),
                ("b", "ds[0] có giá trị bằng 20.", False),
                ("c", "ds.append(40) thêm 40 vào cuối danh sách.", True),
                ("d", "Danh sách trong Python là kiểu bất biến.", False),
            ]
            for k_sub, def_txt, def_val in defaults_tf:
                tc1, tc2 = st.columns([4, 1])
                with tc1:
                    rel_tf_stmts[k_sub] = st.text_input(f"Nhận định {k_sub}):", value=def_txt)
                with tc2:
                    rel_tf_truth[k_sub] = st.checkbox(f"{k_sub}) Đúng", value=def_val)

        elif rel_type == "SHORT_ANSWER":
            rel_stem = st.text_area(
                "Nội dung câu hỏi trả lời ngắn:",
                value="Kết quả của biểu thức `17 // 5 + 17 % 5` trong Python là bao nhiêu?",
            )
            rel_sa_ans = st.text_input("Đáp án ngắn chính xác:", value="5")

        elif rel_type == "ESSAY_CODE":
            rel_tinh_huong = st.text_area(
                "Tình huống bài toán:",
                value="Cho danh sách số nguyên `ds = [4, 9, 12, 7]`.",
            )
            rel_yeu_cau = st.text_area(
                "Yêu cầu lập trình:",
                value="Viết chương trình tính và in ra tổng các phần tử chẵn trong `ds`.",
            )
            rel_code = st.text_area(
                "Mã giải mẫu (`dap_an_mau` — sẽ được kiểm chứng trực tiếp qua Sandbox):",
                value="ds = [4, 9, 12, 7]\ntong = 0\nfor x in ds:\n    if x % 2 == 0:\n        tong += x\nprint(tong)\n",
                height=150,
            )
            rel_vis_json = st.text_area(
                "Visible Tests (JSON list `>= 1` ca):",
                value='[{"name": "vis_1", "var_overrides": {"ds": [4, 9, 12, 7]}, "expected_stdout": "16"}]',
                height=90,
            )
            rel_hid_json = st.text_area(
                "Hidden Tests (JSON list `>= 2` ca):",
                value='[{"name": "hid_1", "var_overrides": {"ds": [1, 3, 5]}, "expected_stdout": "0"}, {"name": "hid_2", "var_overrides": {"ds": [2, 8, 10]}, "expected_stdout": "20"}]',
                height=100,
            )

        rel_explain = st.text_input(
            "Giải thích chuẩn SGK:",
            value="Áp dụng đúng kiến thức Chủ đề F SGK Tin học 10 Kết nối tri thức.",
        )
        submitted = st.form_submit_button(
            "✅ Kiểm chứng & Phát hành vào Vault B",
            use_container_width=True,
        )

        if submitted:
            try:
                vis_parsed = json.loads(rel_vis_json) if rel_type == "ESSAY_CODE" else []
                hid_parsed = json.loads(rel_hid_json) if rel_type == "ESSAY_CODE" else []
                raw_payload = build_teacher_release_payload(
                    bai_hoc=rel_lesson,
                    muc_do=rel_diff,
                    loai_cau_hoi=rel_type,
                    stem=rel_stem,
                    choices=rel_choices,
                    dap_an=rel_ans,
                    tf_statements=rel_tf_stmts,
                    tf_truth_map=rel_tf_truth,
                    dap_an_ngan=rel_sa_ans,
                    tinh_huong=rel_tinh_huong,
                    yeu_cau_hoc_sinh=rel_yeu_cau,
                    dap_an_mau=rel_code,
                    visible_tests=vis_parsed,
                    hidden_tests=hid_parsed,
                    giai_thich=rel_explain,
                )
                canonical = vault.release_teacher_item_to_practice(raw_payload)
                st.success(
                    f"✅ Đã phát hành thành công vào Vault B! `content_uid={canonical.public.content_uid}`"
                )
            except ContaminationError as exc:
                st.error(f"🚫 TỪ CHỐI PHÁT HÀNH (Chống nhiễm Kho Thi Vault A): {exc}")
            except Exception as exc:
                st.error(f"Lỗi phát hành câu hỏi: {exc}")

    st.divider()
    st.markdown(f"#### 🛡️ Hàng đợi Kiểm dịch (`quarantined_items`: {len(quarantined_items)} câu)")
    if not quarantined_items:
        st.caption("Hiện không có câu hỏi nào bị cách ly trong hàng đợi kiểm dịch.")
    else:
        for q_item in quarantined_items:
            q_uid = q_item.public.content_uid
            with st.expander(
                f"⚠️ {q_item.public.item_id} ({q_uid}) · {q_item.public.bai_hoc} "
                f"· {q_item.public.loai_cau_hoi} — Lý do: `{q_item.quarantine_reason}`"
            ):
                editable_dict = q_item.to_dict()
                editable_dict["quarantined"] = False
                editable_dict["quarantine_reason"] = ""
                edited_text = st.text_area(
                    "Chỉnh sửa JSON câu hỏi trước khi duyệt lại:",
                    value=json.dumps(editable_dict, ensure_ascii=False, indent=2),
                    height=220,
                    key=_k(f"quar_edit_{q_uid}"),
                )
                qc1, qc2 = st.columns(2)
                with qc1:
                    if st.button(
                        "✅ Kiểm chứng lại & Duyệt vào Vault B",
                        key=_k(f"quar_approve_{q_uid}"),
                        use_container_width=True,
                    ):
                        try:
                            parsed_q = json.loads(edited_text)
                            approved = vault.update_and_approve_quarantined_item(
                                q_uid, parsed_q
                            )
                            st.success(
                                f"Đã duyệt thành công `{approved.public.content_uid}` vào Vault B!"
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Chưa đạt điều kiện phát hành: {exc}")
                with qc2:
                    if st.button(
                        "🗑️ Xóa khỏi Hàng đợi Kiểm dịch",
                        key=_k(f"quar_del_{q_uid}"),
                        use_container_width=True,
                    ):
                        vault.delete_practice_or_quarantined_item(q_uid)
                        st.rerun()


def render_student_portal(
    vram_lock: Any = None,
    repo_root: Optional[Path | str] = None,
    config: Optional[StudentModuleConfig] = None,
    *,
    embedded: bool = False,
) -> None:
    """
    Điểm nhúng chính cho Cổng Học sinh (`ARCH-06`):
    - `embedded=False`: chạy độc lập qua `student_module/app_student.py`.
    - `embedded=True`: nhúng trực tiếp trong Tab 2 của `app_ui.py` mà không gọi `st.sidebar`.
    """
    resolved_root = Path(repo_root).resolve() if repo_root else default_repo_root()
    cfg = config if config is not None else load_config(repo_root=resolved_root)

    st.markdown(_PORTAL_CSS, unsafe_allow_html=True)
    if embedded:
        st.subheader("🎓 Cổng Luyện tập Tin học 10 — Gia sư Socratic 3 Tầng & Kiểm tra Pre/Post")
    else:
        st.title("🎓 Cổng Luyện tập Tin học 10 — Gia sư Socratic 3 Tầng")
    _render_mode_badge_and_banner(cfg)

    services = _build_services(config=cfg, vram_lock=vram_lock)
    student_id = _render_student_identity_and_auth(
        cfg, services["storage"], embedded=embedded
    )
    if not student_id:
        return

    if services.get("exam_service") is not None:
        tab1, tab_exam, tab2, tab3 = st.tabs(
            [
                "📝 Luyện tập & Gia sư Socratic 3 Tầng",
                "🧪 Kiểm tra Độc lập (Pre-test / Post-test)",
                "📊 Hồ sơ Năng lực & Lỗ hổng <60%",
                "⚙️ Quản trị Giáo viên & Xuất SPSS",
            ]
        )
        with tab1:
            _render_tab_practice(services, student_id)
        with tab_exam:
            _render_tab_exam(services, student_id)
        with tab2:
            _render_tab_mastery(services, student_id)
        with tab3:
            _render_tab_admin(services)
    else:
        tab1, tab2, tab3 = st.tabs(
            [
                "📝 Luyện tập & Gia sư Socratic 3 Tầng",
                "📊 Hồ sơ Năng lực & Lỗ hổng <60%",
                "⚙️ Quản trị Giáo viên & Xuất SPSS",
            ]
        )
        with tab1:
            _render_tab_practice(services, student_id)
        with tab2:
            _render_tab_mastery(services, student_id)
        with tab3:
            _render_tab_admin(services)


__all__ = [
    "SUS_SURVEY_ITEMS",
    "TAM_SURVEY_GROUPS",
    "_NLC_LABELS",
    "_sk",
    "build_teacher_release_payload",
    "load_nlc_labels",
    "render_student_portal",
    "render_student_survey_section",
    "verify_teacher_access",
]

# -*- coding: utf-8 -*-
"""
Giao diện Cổng Học sinh (Streamlit) cho Phân hệ Gia sư Socratic 3 Tầng & Cá nhân hóa NLc.

Có thể chạy độc lập qua `student_module/app_student.py` hoặc nhúng trực tiếp vào
`app_ui.py` (v3.0.1) chỉ bằng 3 dòng gọi `render_student_portal(vram_lock=...)`.
"""

from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

import streamlit as st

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
    S0_UNATTEMPTED,
    S1_ELIGIBLE_TIER1,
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
    "DEVELOPING": ("🟡 Đang tiến bộ (60–80%)", "#ca8a04"),
    "MASTERED": ("🟢 Thành thạo (>=80%)", "#16a34a"),
    "UNASSESSED": ("⚪ Chưa đánh giá", "#64748b"),
    "LOW_CONFIDENCE": ("🔵 Dữ liệu ít (n=1)", "#2563eb"),
}

_NLC_LABELS: dict[str, str] = {
    "CC1": "CC1 — Tư duy thuật toán & Biểu diễn dữ liệu",
    "CC2": "CC2 — Lập trình cấu trúc điều khiển & Hàm",
    "CC4": "CC4 — Gỡ lỗi, Kiểm thử & Tối ưu chương trình",
    "CS1": "CS1 — Xâu kí tự & Xử lý văn bản",
    "CS2": "CS2 — Danh sách (List) & Mảng 1 chiều",
    "CS3": "CS3 — Mô đun hóa & Thiết kế giải pháp",
}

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
    return f"{_NS}{name}"


def _build_services(
    config: StudentModuleConfig,
    vram_lock: Any = None,
) -> dict[str, Any]:
    """Khởi tạo và lưu trữ tập dịch vụ cốt lõi trong st.session_state."""
    cache_key = _k("services_bundle")
    sig_key = _k("services_sig")
    sig = (
        str(config.repo_root),
        config.deployment_env,
        config.inference_mode,
        str(config.telemetry_db_path),
        str(config.practice_vault_path),
    )
    if cache_key in st.session_state and st.session_state.get(sig_key) == sig:
        return st.session_state[cache_key]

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
    bundle = {
        "config": config,
        "vault": vault,
        "sgk_store": sgk_store,
        "storage": storage,
        "mastery_engine": mastery_engine,
        "recommender": recommender,
        "tutor_service": tutor_service,
        "state_machine": SocraticStateMachine(),
    }
    st.session_state[cache_key] = bundle
    st.session_state[sig_key] = sig
    return bundle


def _check_rate_limit(max_per_min: int) -> tuple[bool, int]:
    """Giới hạn số lượt chạy mã/nộp bài mỗi phút cho từng phiên trình duyệt."""
    key = _k("rate_limit_timestamps")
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


def _render_passcode_gate(config: StudentModuleConfig) -> bool:
    """Cổng kiểm tra CLASSROOM_PASSCODE nếu được cấu hình trong .env."""
    if not config.classroom_passcode:
        return True
    unlocked_key = _k("passcode_unlocked")
    if st.session_state.get(unlocked_key):
        return True

    st.warning("🔒 Cổng Luyện tập yêu cầu **Mã lớp học (CLASSROOM_PASSCODE)** do giáo viên cung cấp.")
    entered = st.text_input(
        "Nhập mã lớp học",
        type="password",
        key=_k("passcode_input"),
        placeholder="Ví dụ: TIN10-2026",
    )
    if st.button("Mở khóa Cổng Học sinh", type="primary", key=_k("passcode_submit")):
        if entered.strip() == config.classroom_passcode:
            st.session_state[unlocked_key] = True
            st.rerun()
        else:
            st.error("Mã lớp học chưa chính xác. Vui lòng kiểm tra lại với giáo viên.")
    return False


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
    sessions: dict[str, HintSessionState] = st.session_state.setdefault(
        _k("hint_sessions"), {}
    )
    sess_key = f"{student_id}::{content_uid}"
    if sess_key not in sessions:
        sessions[sess_key] = tutor_service.start_session(student_id, content_uid)
        st.session_state.setdefault(_k("item_start_ts"), {})[sess_key] = time.monotonic()
    return sessions[sess_key]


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
        st.dataframe(rows, width="stretch", hide_index=True)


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
    sess_key = f"{student_id}::{uid}"

    st.markdown(
        f"### {item.bai_hoc} · {_TYPE_LABELS.get(item.loai_cau_hoi, item.loai_cau_hoi)} "
        f"· Mức độ `{item.muc_do}` · NLc: `{', '.join(item.chi_bao_NLc) or 'N/A'}`"
    )
    _render_tier_stepper(session)

    col_q, col_tutor = st.columns([3, 2], gap="large")

    with col_q:
        if item.stem:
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
                key=_k(f"mcq_{uid}"),
            )
            submit_clicked = st.button(
                "Nộp bài / Kiểm tra",
                type="primary",
                key=_k(f"submit_mcq_{uid}"),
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
                    key=_k(f"tf_{uid}_{sub_key}"),
                )
                if val is not None:
                    tf_answers[sub_key] = val == "Đúng"
            submit_clicked = st.button(
                "Nộp bài bậc thang 2025",
                type="primary",
                key=_k(f"submit_tf_{uid}"),
            )
            submitted_payload = tf_answers

        elif item.loai_cau_hoi == "SHORT_ANSWER":
            ans_text = st.text_input(
                "Nhập đáp án ngắn của em:",
                key=_k(f"short_{uid}"),
                placeholder="Nhập số hoặc từ khóa ngắn...",
            )
            submit_clicked = st.button(
                "Nộp đáp án ngắn",
                type="primary",
                key=_k(f"submit_short_{uid}"),
            )
            submitted_payload = ans_text

        elif item.loai_cau_hoi == "ESSAY_CODE":
            if item.tinh_huong:
                st.info(f"**Tình huống:** {item.tinh_huong}")
            if item.yeu_cau_hoc_sinh:
                st.markdown(f"**Yêu cầu:** {item.yeu_cau_hoc_sinh}")
            if item.entry_function:
                st.caption(f"Tên hàm bắt buộc: `{item.entry_function}`")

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
                st.dataframe(vis_rows, width="stretch", hide_index=True)

            if item.public_rubric_summary:
                with st.expander("📋 Tiêu chí đánh giá công khai (đã ẩn đầu ra mẫu)"):
                    for line in item.public_rubric_summary:
                        st.markdown(f"- {line}")

            code_val = st.text_area(
                "Viết mã Python 3 của em tại đây:",
                height=220,
                key=_k(f"code_{uid}"),
                placeholder="# Viết lời giải Python 3...\n",
            )
            submit_clicked = st.button(
                "Chạy & Chấm Đa Test-case (AST Sandbox)",
                type="primary",
                key=_k(f"submit_code_{uid}"),
            )
            submitted_payload = code_val

        if submit_clicked:
            allowed_rate, wait_sec = _check_rate_limit(config.rate_limit_per_min)
            if not allowed_rate:
                st.error(
                    f"⏳ Em đang nộp bài quá nhanh (giới hạn {config.rate_limit_per_min} lượt/phút). "
                    f"Vui lòng đợi {wait_sec} giây."
                )
            elif submitted_payload is None or (
                isinstance(submitted_payload, str) and not submitted_payload.strip()
            ) or (
                isinstance(submitted_payload, dict) and len(submitted_payload) == 0
            ):
                st.warning("Em hãy nhập hoặc chọn câu trả lời trước khi nộp bài nhé!")
            else:
                start_ts = st.session_state.get(_k("item_start_ts"), {}).get(
                    sess_key, time.monotonic()
                )
                dwell = max(0.0, time.monotonic() - start_ts)
                with st.spinner("Đang chấm bài và phân tích AST..."):
                    updated_sess, diag, gate_msg = tutor_service.submit_attempt(
                        session=session,
                        submission_payload=submitted_payload,
                        dwell_sec=dwell,
                    )
                st.session_state[_k("hint_sessions")][sess_key] = updated_sess
                st.session_state[_k("last_gate_msg") + uid] = gate_msg
                st.session_state[_k("last_gate_rejected") + uid] = (
                    diag.status == "GATE_REJECTED"
                )
                st.rerun()

        gate_note = st.session_state.get(_k("last_gate_msg") + uid)
        if gate_note:
            if st.session_state.get(_k("last_gate_rejected") + uid):
                st.warning(f"🔒 {gate_note}")
            else:
                st.caption(f"ℹ️ {gate_note}")

        if session.last_diagnosis is not None:
            _render_diagnosis_card(session.last_diagnosis)

        # Hiển thị Lời giải chuẩn SGK khi đã vào trạng thái kết thúc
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

            if st.button(
                "🔄 Thử ngay 1 bài tương đương",
                key=_k(f"transfer_{uid}"),
            ):
                variant = tutor_service.get_transfer_variant(session)
                if variant is not None:
                    queue: list[PublicItemDTO] = st.session_state.get(_k("active_queue"), [])
                    queue.append(variant)
                    st.session_state[_k("active_queue")] = queue
                    st.session_state[_k("active_index")] = len(queue) - 1
                    st.rerun()
                else:
                    st.info("Hiện chưa có biến thể tương đương khác trong Kho Luyện tập cho bài này.")

    with col_tutor:
        st.markdown("#### 🤖 Gia sư Socratic 3 Tầng")
        st.caption(
            f"Trạng thái: `{session.state}` · Lượt nộp: `{session.attempt_count}` "
            f"· Tầng đã mở: `{session.highest_tier_unlocked}/3`"
        )

        # 3 nút xin gợi ý được khóa/mở theo SocraticStateMachine
        btn_cols = st.columns(3)
        for idx, (tier_num, label) in enumerate(
            [
                (1, "Xin gợi ý Tầng 1"),
                (2, "Xin gợi ý Tầng 2"),
                (3, "Mở lời giải Tầng 3"),
            ]
        ):
            can_req, reason = state_machine.can_request_hint(session, tier_num)
            with btn_cols[idx]:
                if st.button(
                    label,
                    disabled=not can_req,
                    key=_k(f"hint_t{tier_num}_{uid}"),
                    width="stretch",
                ):
                    try:
                        with st.spinner(f"Gia sư đang soạn gợi ý Tầng {tier_num}..."):
                            updated_sess, _msg = tutor_service.request_hint(
                                session=session, target_tier=tier_num
                            )
                        st.session_state[_k("hint_sessions")][sess_key] = updated_sess
                        st.rerun()
                    except StateTransitionError as exc:
                        st.warning(str(exc))

        # Hiển thị thông báo khích lệ khi tầng kế tiếp đang bị khóa bởi Attempt-Gating / AST Edit-Delta
        next_tier = min(3, session.highest_tier_unlocked + 1)
        if session.state not in TERMINAL_STATES:
            can_next, lock_reason = state_machine.can_request_hint(session, next_tier)
            if not can_next and lock_reason:
                st.info(f"🔒 **Để mở Tầng {next_tier}:** {lock_reason}")

        # Luồng hội thoại Socratic
        for msg in session.messages:
            chat_role = "user" if msg.role == "student" else "assistant"
            with st.chat_message(chat_role):
                st.markdown(msg.text)
                if msg.role != "student" and msg.inference_provider:
                    st.caption(
                        f"Tầng {msg.tier} · Nguồn: `{msg.inference_provider}`"
                        + (" · [Lọc rò rỉ]" if msg.leak_filtered else "")
                    )

        # Hỏi đáp khái niệm SGK tối đa 2 câu ở trạng thái S4_TIER2_SHOWN
        if session.state == S4_TIER2_SHOWN:
            remaining_q = max(0, MAX_CONCEPTUAL_QUESTIONS - session.conceptual_questions_used)
            st.markdown(f"**Hỏi khái niệm SGK** (còn `{remaining_q}/{MAX_CONCEPTUAL_QUESTIONS}` câu)")
            q_text = st.text_input(
                "Đặt câu hỏi khái niệm (VD: vòng lặp while khác for thế nào?)",
                key=_k(f"concept_q_{uid}"),
                disabled=remaining_q <= 0,
            )
            if st.button(
                "Hỏi Gia sư SGK",
                key=_k(f"concept_btn_{uid}"),
                disabled=remaining_q <= 0,
            ):
                if q_text.strip():
                    try:
                        with st.spinner("Gia sư đang tra cứu SGK..."):
                            updated_sess, _msg = tutor_service.ask_conceptual_question(
                                session=session, question_text=q_text.strip()
                            )
                        st.session_state[_k("hint_sessions")][sess_key] = updated_sess
                        st.rerun()
                    except StateTransitionError as exc:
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
    pending_mode = st.session_state.pop(_k("pending_practice_mode"), None)
    if pending_mode in mode_options:
        st.session_state[_k("practice_mode_radio")] = pending_mode
    elif st.session_state.get(_k("practice_mode_radio")) not in mode_options:
        st.session_state[_k("practice_mode_radio")] = mode_options[0]

    selected_mode = st.radio(
        "Chế độ luyện tập:",
        options=mode_options,
        horizontal=True,
        key=_k("practice_mode_radio"),
    )
    st.session_state[_k("practice_mode")] = selected_mode

    if selected_mode == mode_options[0]:
        if st.button("🚀 Tạo Bộ Chẩn đoán 8 câu", key=_k("btn_diag_pack")):
            plan: RecommendationPlan = recommender.build_diagnostic_starter_pack(
                student_id, total_items=8
            )
            st.session_state[_k("active_queue")] = [it.public_item for it in plan.items]
            st.session_state[_k("active_index")] = 0
            st.rerun()

    elif selected_mode == mode_options[1]:
        if st.button("🎯 Tạo Bộ Ôn tập Thích ứng 60/20/20", key=_k("btn_adapt_pack")):
            plan = recommender.build_adaptive_practice_set(student_id, total_items=10)
            st.session_state[_k("active_queue")] = [it.public_item for it in plan.items]
            st.session_state[_k("active_index")] = 0
            st.rerun()

    else:
        f1, f2, f3 = st.columns(3)
        with f1:
            lesson_choice = st.selectbox(
                "Bài học (SGK Tin 10):",
                options=["Tất cả"] + list(VALID_LESSONS),
                key=_k("filter_lesson"),
            )
        with f2:
            type_choice = st.selectbox(
                "Dạng câu hỏi:",
                options=["Tất cả"] + list(VALID_QUESTION_TYPES),
                key=_k("filter_type"),
            )
        with f3:
            diff_choice = st.selectbox(
                "Mức độ:",
                options=["Tất cả"] + list(VALID_DIFFICULTIES),
                key=_k("filter_diff"),
            )
        if st.button("🔎 Tải danh sách câu hỏi", key=_k("btn_filter_load")):
            items = vault.get_public_items(
                bai_hoc=None if lesson_choice == "Tất cả" else lesson_choice,
                loai_cau_hoi=None if type_choice == "Tất cả" else type_choice,
                muc_do=None if diff_choice == "Tất cả" else diff_choice,
            )
            st.session_state[_k("active_queue")] = items
            st.session_state[_k("active_index")] = 0
            st.rerun()

    # Khởi tạo hàng đợi mặc định nếu chưa có
    if _k("active_queue") not in st.session_state:
        st.session_state[_k("active_queue")] = vault.get_public_items(limit=10)
        st.session_state[_k("active_index")] = 0

    queue: list[PublicItemDTO] = st.session_state.get(_k("active_queue"), [])
    if not queue:
        st.info("Không tìm thấy câu hỏi phù hợp trong Kho Luyện tập (Vault B). Hãy thử nới lỏng bộ lọc.")
        return

    idx = int(st.session_state.get(_k("active_index"), 0))
    idx = max(0, min(idx, len(queue) - 1))

    nav1, nav2, nav3 = st.columns([1, 3, 1])
    with nav1:
        if st.button("⬅️ Câu trước", disabled=idx <= 0, key=_k("nav_prev")):
            st.session_state[_k("active_index")] = idx - 1
            st.rerun()
    with nav2:
        st.markdown(
            f"<div style='text-align:center;font-weight:600;'>Câu {idx + 1} / {len(queue)}</div>",
            unsafe_allow_html=True,
        )
    with nav3:
        if st.button("Câu tiếp ➡️", disabled=idx >= len(queue) - 1, key=_k("nav_next")):
            st.session_state[_k("active_index")] = idx + 1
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

    profile = mastery_engine.get_student_profile(student_id, refresh=True)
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
        "🎯 Tạo ngay bộ bài bù lỗ hổng 60/20/20",
        type="primary",
        key=_k("btn_remediate_from_tab2"),
    ):
        plan = recommender.build_adaptive_practice_set(student_id, total_items=10)
        st.session_state[_k("active_queue")] = [it.public_item for it in plan.items]
        st.session_state[_k("active_index")] = 0
        st.session_state[_k("pending_practice_mode")] = "Bộ Ôn tập Thích ứng <60% (60/20/20)"
        st.session_state[_k("tab2_remediate_notice")] = (
            f"Đã tạo bộ {len(plan.items)} câu hỏi thích ứng! Hãy chuyển sang **Tab 1 — Luyện tập** để bắt đầu."
        )
        st.rerun()

    remediate_notice = st.session_state.get(_k("tab2_remediate_notice"))
    if remediate_notice:
        st.success(remediate_notice)

    st.markdown("#### Trục 1: Thành thạo theo Bài học (Bài 16 – Bài 32)")
    st.dataframe(
        _snapshots_to_rows(lesson_snaps),
        width="stretch",
        hide_index=True,
    )

    st.markdown("#### Trục 2: 6 Chỉ báo Năng lực Tin học (NLc: CC1–CS3)")
    st.dataframe(
        _snapshots_to_rows(nlc_snaps, label_map=_NLC_LABELS),
        width="stretch",
        hide_index=True,
    )


def _render_tab_admin(services: dict[str, Any]) -> None:
    config: StudentModuleConfig = services["config"]
    vault: QuestionVault = services["vault"]
    storage: TelemetryStorage = services["storage"]

    practice_items = vault.get_public_items()
    quarantined_items = vault.list_quarantined_items()
    audit_count = _count_redaction_audit_lines(config.redaction_audit_path)

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.metric("Kho Luyện tập (Vault B)", len(practice_items))
    with c2:
        st.metric("Câu bị cách ly (Quarantine)", len(quarantined_items))
    with c3:
        st.metric("Bảo vệ Kho Thi (Vault A)", "🔒 Độc lập")
    with c4:
        st.metric("Nhật ký Redaction API", audit_count)

    st.markdown("#### 📥 Xuất dữ liệu Nghiên cứu (SPSS & SQLite Snapshot)")
    st.caption(
        "Trên Streamlit Community Cloud / HuggingFace Spaces, ổ đĩa cục bộ là tạm thời (ephemeral). "
        "Giáo viên cần tải CSV SPSS và bản sao SQLite ngay cuối mỗi buổi học."
    )
    d1, d2 = st.columns(2)
    with d1:
        csv_bytes = storage.export_spss_csv_bytes()
        st.download_button(
            label="📊 Tải CSV Telemetry sạch PII chuẩn SPSS (25 cột)",
            data=csv_bytes,
            file_name="student_telemetry_spss.csv",
            mime="text/csv",
            key=_k("dl_spss_csv"),
            width="stretch",
        )
    with d2:
        db_bytes = storage.export_db_bytes()
        st.download_button(
            label="🗄️ Tải SQLite Snapshot (.db)",
            data=db_bytes,
            file_name="student_telemetry_snapshot.db",
            mime="application/octet-stream",
            key=_k("dl_sqlite_db"),
            width="stretch",
        )

    st.markdown("#### 📤 Phát hành 1 câu vào Kho Luyện tập (Vault B) — Kiểm tra chống nhiễm đề thi")
    with st.form(key=_k("teacher_release_form")):
        rel_lesson = st.selectbox("Bài học:", options=list(VALID_LESSONS), index=4)
        rel_diff = st.selectbox("Mức độ:", options=list(VALID_DIFFICULTIES), index=1)
        rel_stem = st.text_area(
            "Nội dung câu hỏi trắc nghiệm (MCQ):",
            value="Trong Python, hàm nào dùng để lấy độ dài của một danh sách a?",
        )
        rel_a = st.text_input("Đáp án A:", value="len(a)")
        rel_b = st.text_input("Đáp án B:", value="size(a)")
        rel_c = st.text_input("Đáp án C:", value="count(a)")
        rel_d = st.text_input("Đáp án D:", value="length(a)")
        rel_ans = st.selectbox("Đáp án đúng:", options=["A", "B", "C", "D"], index=0)
        submitted = st.form_submit_button("Phát hành vào Vault B (Kiểm tra Anti-Contamination)")

        if submitted:
            raw_item = {
                "id": f"TEACHER_REL_{int(time.time())}",
                "bai_hoc": rel_lesson,
                "muc_do": rel_diff,
                "loai_cau_hoi": "MCQ",
                "noi_dung": rel_stem,
                "lua_chon": {"A": rel_a, "B": rel_b, "C": rel_c, "D": rel_d},
                "dap_an": rel_ans,
                "giai_thich": "Hàm len() trả về số phần tử của danh sách hoặc độ dài xâu trong Python.",
            }
            try:
                canonical = vault.release_teacher_item_to_practice(raw_item)
                st.success(
                    f"✅ Đã phát hành thành công vào Kho Luyện tập (Vault B)! "
                    f"`content_uid={canonical.public.content_uid}`"
                )
            except ContaminationError as exc:
                st.error(f"🚫 TỪ CHỐI PHÁT HÀNH (Chống nhiễm Kho Thi Vault A): {exc}")
            except Exception as exc:
                st.error(f"Lỗi phát hành câu hỏi: {exc}")


def render_student_portal(
    vram_lock: Any = None,
    repo_root: Optional[Path | str] = None,
    config: Optional[StudentModuleConfig] = None,
) -> None:
    """
    Điểm nhúng chính cho Cổng Học sinh (tương thích hoàn toàn với hook 3 dòng ở `app_ui.py:1691`).
    """
    resolved_root = Path(repo_root).resolve() if repo_root else default_repo_root()
    cfg = config if config is not None else load_config(repo_root=resolved_root)

    st.markdown(_PORTAL_CSS, unsafe_allow_html=True)
    st.title("🎓 Cổng Luyện tập Tin học 10 — Gia sư Socratic 3 Tầng")
    _render_mode_badge_and_banner(cfg)

    if not _render_passcode_gate(cfg):
        return

    with st.sidebar:
        st.header("👤 Định danh Ẩn danh (Privacy-by-Design)")
        student_id = st.text_input(
            "Mã ẩn danh học sinh:",
            value=st.session_state.get(_k("student_id"), "HS_10A1_01"),
            key=_k("student_id_input"),
            help="Chỉ dùng mã lớp + số thứ tự (VD: HS_10A1_01).",
        ).strip() or "HS_10A1_01"
        st.session_state[_k("student_id")] = student_id
        st.caption(
            "🔒 **Bảo mật:** Tuyệt đối KHÔNG nhập họ tên thật, số điện thoại hay email cá nhân."
        )
        st.divider()
        st.caption(f"Môi trường: `{cfg.deployment_env}`")
        st.caption(f"Chế độ suy luận: `{cfg.inference_mode}`")
        st.caption(f"Giới hạn tốc độ: `{cfg.rate_limit_per_min}` lượt/phút")

    services = _build_services(config=cfg, vram_lock=vram_lock)
    services["storage"].ensure_student(student_id)

    tab1, tab2, tab3 = st.tabs(
        [
            "📝 Luyện tập & Gia sư Socratic 3 Tầng",
            "📊 Hồ sơ Năng lực & Lỗ hổng <60%",
            "⚙️ Quản trị Phiên, Dual-Vault & Xuất SPSS",
        ]
    )

    with tab1:
        _render_tab_practice(services, student_id)
    with tab2:
        _render_tab_mastery(services, student_id)
    with tab3:
        _render_tab_admin(services)

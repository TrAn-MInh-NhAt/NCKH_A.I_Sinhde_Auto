# -*- coding: utf-8 -*-
"""
TutorService (`tutoring/tutor_service.py`):
Dịch vụ điều phối cấp cao khép kín toàn bộ chu trình Gia sư Socratic 3 Tầng:
- `start_session`: mở phiên `S0_UNATTEMPTED` trên câu hỏi Vault B (`PRACTICE`).
- `submit_attempt`: kiểm tra Cổng `Attempt-Gating` + `AST Edit-Delta` -> chấm tự động
  qua `AutoGrader` (tiêm phụ thuộc hoặc lazy import) -> chuyển trạng thái `S0–S6` ->
  tính điểm thành thạo điều chỉnh gợi ý -> ghi `AttemptRecord` 25 cột vào `TelemetryStorage`
  -> làm mới `MasterySnapshot` qua `MasteryEngine`.
- `request_hint`: kiểm tra đủ điều kiện mở Tầng 1 / 2 / 3.
  * Tầng 1–2: Lớp 1 cách ly `SecretEnvelope` -> `InferenceAdapter` -> Lớp 2 `ThreeLayerLeakFilter`
    (+ Reverse-Sandbox check) -> tối đa 1 lần thử lại siết luật -> Lớp 3 hạ cấp tất định
    `DeterministicTemplateAdapter` (bảo đảm 0% rò lời giải) & ghi `hint_events`.
  * Tầng 3 (`S6`): mở `SecretEnvelope` với **0 lượt gọi LLM / 0 VRAM**, ghi nhận `lambda(3) = 0.00`.
- `ask_conceptual_question`: tối đa 2 câu hỏi khái niệm SGK trong `S4_TIER2_SHOWN` không vượt `attempt_2`.
- `get_transfer_variant`: cấp biến thể đẳng cấu mới từ Vault B sau `S6` để kiểm chứng chuyển giao.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any, Callable, Optional

from student_module.config import StudentModuleConfig
from student_module.data_access.question_vault import QuestionVault
from student_module.data_access.sgk_store import SGKStore
from student_module.data_access.storage import (
    RateLimitExceededError,
    SlidingWindowRateLimiter,
    TelemetryStorage,
)
from student_module.inference.adapter import (
    DeterministicTemplateAdapter,
    InferenceAdapter,
    build_socratic_messages,
    create_inference_adapter,
)
from student_module.inference.vram_lock import VRAMCoordinator
from student_module.schemas.models import (
    AttemptRecord,
    CanonicalQuestion,
    DeterministicErrorDiagnosisPacket,
    HintMessage,
    HintSessionState,
    InferenceResponse,
    PublicItemDTO,
)
from student_module.tutoring.leak_filter import LeakCheckResult, ThreeLayerLeakFilter
from student_module.tutoring.state_machine import (
    S6_TIER3_VERIFIED_REVEAL,
    S_SOLVED_INDEPENDENT,
    TERMINAL_STATES,
    SocraticStateMachine,
    StateTransitionError,
    _extract_mcq_choice,
    _extract_tf_map,
    canonicalize_short_answer,
)

if TYPE_CHECKING:
    from student_module.adaptive.mastery_engine import MasteryEngine

logger = logging.getLogger(__name__)

_STRICT_RETRY_INSTRUCTION = (
    "LẦN THỬ LẠI BẮT BUỘC: Bản nháp trước vi phạm bộ lọc chống rò đáp án. "
    "TUYỆT ĐỐI KHÔNG viết bất kỳ đáp án chữ cái A/B/C/D, KHÔNG gán Đúng/Sai cho a–d, "
    "KHÔNG nêu số đáp án cuối, KHÔNG viết quá 1 dòng mã Python, KHÔNG nhắc tên lỗi sai khác gói chẩn đoán. "
    "Chỉ viết tối đa 3 câu định hướng khái niệm SGK và 1 câu hỏi gợi mở."
)


class TutorService:
    """Điều phối trung tâm kết nối Vault B, AutoGrader, StateMachine, LeakFilter, Adapter & MasteryEngine."""

    def __init__(
        self,
        config: StudentModuleConfig,
        vault: QuestionVault,
        sgk_store: SGKStore,
        storage: TelemetryStorage,
        mastery_engine: "MasteryEngine",
        grader: Optional[Any] = None,
        adapter: Optional[InferenceAdapter] = None,
        leak_filter: Optional[ThreeLayerLeakFilter] = None,
        state_machine: Optional[SocraticStateMachine] = None,
        vram_coordinator: Optional[VRAMCoordinator] = None,
        rate_limiter: Optional[SlidingWindowRateLimiter] = None,
        enforce_rate_limit: bool = True,
    ) -> None:
        self.config = config
        self.vault = vault
        self.sgk_store = sgk_store
        self.storage = storage
        self.mastery_engine = mastery_engine
        self.grader = grader
        self.fallback_adapter = DeterministicTemplateAdapter(sgk_store=sgk_store)
        self.adapter = adapter or create_inference_adapter(
            config=config,
            vram_coordinator=vram_coordinator,
            sgk_store=sgk_store,
        )
        self.leak_filter = leak_filter or ThreeLayerLeakFilter()
        self.state_machine = state_machine or SocraticStateMachine()
        self.enforce_rate_limit = bool(enforce_rate_limit)
        self.rate_limiter = rate_limiter or SlidingWindowRateLimiter(
            max_per_min=config.rate_limit_per_min,
            storage=storage,
        )

    def _check_backend_rate_limit(self, student_pseudonym_id: str) -> None:
        if self.enforce_rate_limit and self.rate_limiter is not None:
            self.rate_limiter.enforce(
                student_pseudonym_id,
                max_per_min=self.config.rate_limit_per_min,
            )

    @staticmethod
    def _assert_not_exam_mode(session: HintSessionState) -> None:
        mode = str(getattr(session, "assessment_mode", "PRACTICE") or "PRACTICE").upper()
        if mode in ("PRE_TEST", "POST_TEST"):
            raise PermissionError(
                "Chế độ Kiểm tra Pre/Post-test khóa toàn bộ gợi ý Socratic và đáp án chuẩn."
            )

    def _resolve_grader(self) -> Optional[Any]:
        if self.grader is not None:
            return self.grader
        try:
            from student_module.sandbox.auto_grader import AutoGrader

            self.grader = AutoGrader()
            return self.grader
        except Exception:
            return None

    def _require_practice_canonical(self, content_uid: str) -> CanonicalQuestion:
        canonical = self.vault.get_canonical_item(content_uid)
        if canonical is None:
            raise KeyError(
                f"Không tìm thấy câu hỏi '{content_uid}' trong Kho Luyện tập Vault B."
            )
        if canonical.public.usage_scope != "PRACTICE":
            raise PermissionError(
                f"Từ chối truy cập câu hỏi '{content_uid}' có phạm vi '{canonical.public.usage_scope}' "
                "(chỉ cho phép Vault B PRACTICE)."
            )
        return canonical

    def _grade_non_code_fallback(
        self, canonical: CanonicalQuestion, submission_payload: Any
    ) -> DeterministicErrorDiagnosisPacket:
        """Bộ chấm dự phòng thuần Python cho MCQ / TRUE_FALSE / SHORT_ANSWER khi chưa tiêm AutoGrader."""
        qtype = canonical.public.loai_cau_hoi
        secret = canonical.secret

        if qtype == "MCQ":
            selected = _extract_mcq_choice(submission_payload)
            correct = str(secret.dap_an or "").strip().upper()[:1]
            score = self.mastery_engine.normalize_mcq_score(selected, correct)
            return DeterministicErrorDiagnosisPacket(
                status="PASS" if score >= 1.0 else "WRONG_ANSWER",
                passed_visible=1 if score >= 1.0 else 0,
                total_visible=1,
                raw_score=score,
                sanitized_error_msg=""
                if score >= 1.0
                else "Phương án đã chọn chưa khớp đáp án đúng.",
            )

        if qtype == "TRUE_FALSE":
            student_map = _extract_tf_map(submission_payload)
            score, correct_cnt, _ = self.mastery_engine.normalize_true_false_score(
                student_map, secret.tf_truth_map
            )
            return DeterministicErrorDiagnosisPacket(
                status="PASS" if score >= 1.0 else "WRONG_ANSWER",
                passed_visible=correct_cnt,
                total_visible=4,
                raw_score=score,
                sanitized_error_msg=""
                if score >= 1.0
                else f"Đúng {correct_cnt}/4 mệnh đề theo thang điểm bậc thang 2025.",
            )

        if qtype == "SHORT_ANSWER":
            raw_ans = (
                submission_payload.get("answer", "")
                if isinstance(submission_payload, dict)
                else str(submission_payload or "")
            )
            score = self.mastery_engine.normalize_short_answer_score(
                raw_ans, secret.dap_an_ngan
            )
            return DeterministicErrorDiagnosisPacket(
                status="PASS" if score >= 1.0 else "WRONG_ANSWER",
                passed_visible=1 if score >= 1.0 else 0,
                total_visible=1,
                raw_score=score,
                sanitized_error_msg=""
                if score >= 1.0
                else "Giá trị trả lời ngắn chưa khớp kết quả chuẩn.",
            )

        raise RuntimeError(
            "Không tìm thấy AutoGrader cho câu ESSAY_CODE. Hãy truyền `grader` hoặc cài đặt `student_module.sandbox.auto_grader`."
        )

    def _grade_submission(
        self, canonical: CanonicalQuestion, submission_payload: Any
    ) -> DeterministicErrorDiagnosisPacket:
        grader = self._resolve_grader()
        if grader is not None and hasattr(grader, "grade_submission"):
            return grader.grade_submission(canonical, submission_payload)
        return self._grade_non_code_fallback(canonical, submission_payload)

    def _build_reverse_sandbox_fn(
        self, canonical: CanonicalQuestion
    ) -> Optional[Callable[[str], bool]]:
        if canonical.public.loai_cau_hoi != "ESSAY_CODE":
            return None
        grader = self._resolve_grader()
        if grader is None or not hasattr(grader, "check_candidate_solves_any_hidden_test"):
            return None

        def _checker(candidate_code: str) -> bool:
            return bool(
                grader.check_candidate_solves_any_hidden_test(canonical, candidate_code)
            )

        return _checker

    def start_session(
        self, student_pseudonym_id: str, content_uid: str
    ) -> HintSessionState:
        """Khởi tạo phiên học tập Socratic mới tại `S0_UNATTEMPTED` (chỉ từ Vault B) và lưu bền vào SQLite."""
        canonical = self._require_practice_canonical(content_uid)
        with self.storage.connection_scope():
            pid = self.storage.ensure_student(student_pseudonym_id)
            session = HintSessionState(
                session_id=f"SES_{uuid.uuid4().hex[:12]}",
                student_pseudonym_id=pid,
                content_uid=canonical.public.content_uid,
                assessment_mode="PRACTICE",
            )
            self.storage.save_session_state(session)
        return session

    def start_or_resume_session(
        self, student_pseudonym_id: str, content_uid: str
    ) -> HintSessionState:
        """
        Khôi phục phiên Socratic đang dở từ SQLite `sessions` sau khi bấm F5 / tải lại trang (`STOR-02`),
        hoặc khởi tạo phiên mới nếu học sinh chưa từng mở câu hỏi này.
        """
        canonical = self._require_practice_canonical(content_uid)
        with self.storage.connection_scope():
            pid = self.storage.ensure_student(student_pseudonym_id)
            existing = self.storage.load_session_state(
                pid, canonical.public.content_uid, assessment_mode="PRACTICE"
            )
            if existing is not None:
                return existing
            session = HintSessionState(
                session_id=f"SES_{uuid.uuid4().hex[:12]}",
                student_pseudonym_id=pid,
                content_uid=canonical.public.content_uid,
                assessment_mode="PRACTICE",
            )
            self.storage.save_session_state(session)
            return session

    def submit_attempt(
        self,
        session: HintSessionState,
        submission_payload: Any,
        dwell_sec: float = 0.0,
    ) -> tuple[HintSessionState, DeterministicErrorDiagnosisPacket, str]:
        """
        Xử lý 1 lần nộp bài thực của học sinh:
        1. Kiểm tra Rate-Limit Backend (`SB-05`) & Cổng `Attempt-Gating` + `AST Edit-Delta`.
        2. Chấm bài qua `AutoGrader` -> `DeterministicErrorDiagnosisPacket` (0 lượt gọi LLM -> `grader_only`).
        3. Cập nhật trạng thái `S0–S6` và lưu bền `HintSessionState` vào bảng `sessions` (`STOR-02`).
        4. Ghi `AttemptRecord` vào `TelemetryStorage` và cập nhật batch `MasterySnapshot` (`STOR-01`).
        """
        self._check_backend_rate_limit(session.student_pseudonym_id)
        canonical = self._require_practice_canonical(session.content_uid)
        public_item = canonical.public
        secret = canonical.secret

        pre_gate = self.state_machine.validate_attempt_gate(
            session=session,
            public_item=public_item,
            submission_payload=submission_payload,
            secret=secret,
        )
        if not pre_gate.allowed:
            rejected_status = (
                "NON_CODE_REJECTED"
                if pre_gate.reason_code == "NON_CODE_TEXT_REJECTED"
                else "GATE_REJECTED"
            )
            rejected_diag = DeterministicErrorDiagnosisPacket(
                status=rejected_status,
                raw_score=0.0,
                sanitized_error_msg=pre_gate.encouraging_message,
            )
            return session, rejected_diag, pre_gate.encouraging_message

        diagnosis = self._grade_submission(canonical, submission_payload)
        session, decision = self.state_machine.apply_graded_attempt(
            session=session,
            public_item=public_item,
            submission_payload=submission_payload,
            diagnosis=diagnosis,
            secret=secret,
        )

        tier = session.highest_tier_unlocked
        adj_mastery = self.mastery_engine.compute_hint_adjusted_mastery(
            diagnosis.raw_score, tier
        )
        hdi = round(tier / 3.0, 4)

        attempt_id = f"ATT_{uuid.uuid4().hex[:12]}"
        session.last_attempt_id = attempt_id
        record = AttemptRecord(
            attempt_id=attempt_id,
            student_pseudonym_id=session.student_pseudonym_id,
            content_uid=public_item.content_uid,
            item_id=public_item.item_id,
            blueprint_id=public_item.blueprint_id,
            bai_hoc=public_item.bai_hoc,
            chi_bao_NLc_json=list(public_item.chi_bao_NLc),
            muc_do=public_item.muc_do,
            loai_cau_hoi=public_item.loai_cau_hoi,
            attempt_seq=session.attempt_count,
            ast_delta=decision.ast_delta,
            tier_unlocked=tier,
            sandbox_status=diagnosis.status,
            error_type=diagnosis.error_type or "",
            error_line=diagnosis.error_line,
            raw_score=diagnosis.raw_score,
            hint_adjusted_mastery=adj_mastery,
            hdi=hdi,
            gaming_suspected=1 if diagnosis.gaming_suspected else 0,
            dwell_sec=max(0.0, float(dwell_sec)),
            latency_ms=diagnosis.execution_time_ms,
            vram_lock_wait_ms=0.0,
            leak_filter_triggered=0,
            inference_provider="grader_only",
            session_id=session.session_id,
            assessment_mode=session.assessment_mode,
            assignment_id=session.assignment_id,
            exam_code=session.exam_code,
        )
        with self.storage.connection_scope():
            self.storage.record_attempt(record)
            if session.state == S_SOLVED_INDEPENDENT:
                self.storage.mark_transfer_completed_for_variant(
                    session.student_pseudonym_id, public_item.content_uid
                )
            self.storage.save_session_state(session)
            self.mastery_engine.recompute_student_mastery(
                session.student_pseudonym_id, persist=True
            )

        if session.state in TERMINAL_STATES and session.state != S6_TIER3_VERIFIED_REVEAL:
            feedback = self._format_solved_feedback(canonical, tier, adj_mastery)
        else:
            feedback = self._format_unsolved_feedback(session, diagnosis)

        return session, diagnosis, feedback

    def _format_solved_feedback(
        self, canonical: CanonicalQuestion, tier: int, adj_mastery: float
    ) -> str:
        parts = [
            f"Chúc mừng em! Em đã giải chính xác câu hỏi **{canonical.public.bai_hoc}** "
            f"(điểm thành thạo ghi nhận: {adj_mastery:.0%}, mức gợi ý đã dùng: Tầng {tier})."
        ]
        if canonical.secret.verified_explanation:
            parts.append(f"**Giải thích củng cố:** {canonical.secret.verified_explanation}")
        if canonical.secret.trich_dan_sgk:
            parts.append(f"**Trích dẫn SGK:** {canonical.secret.trich_dan_sgk}")
        return "\n\n".join(parts)

    def _format_unsolved_feedback(
        self,
        session: HintSessionState,
        diagnosis: DeterministicErrorDiagnosisPacket,
    ) -> str:
        if diagnosis.gaming_suspected:
            return (
                "Bài làm hiện mới khớp kết quả mẫu nhưng chưa vượt qua các bộ kiểm thử ẩn. "
                "Em hãy viết thuật toán tổng quát hoặc bấm nhận Gợi ý Socratic để được hướng dẫn từng bước nhé!"
            )
        if diagnosis.error_type:
            ln = f" (dòng {diagnosis.error_line})" if diagnosis.error_line else ""
            return (
                f"Cố lên nhé! Chương trình gặp `{diagnosis.error_type}`{ln}. "
                "Em có thể tự sửa ngay hoặc bấm nút nhận Gợi ý Socratic tiếp theo."
            )
        if session.state == "S1_ELIGIBLE_TIER1":
            return (
                "Kết quả lần thử đầu chưa chính xác — rất tốt vì em đã bắt đầu tự kiểm nghiệm! "
                "Em có thể thử sửa lại hoặc mở **Gợi ý Tầng 1 (Định hướng khái niệm)**."
            )
        if session.state == "S3_ELIGIBLE_TIER2":
            return (
                "Em đã thử chỉnh sửa rất kiên trì nhưng kết quả vẫn chưa khớp hoàn toàn. "
                "Em có thể tiếp tục sửa hoặc mở **Gợi ý Tầng 2 (Khung các bước)**."
            )
        if session.state == "S5_ELIGIBLE_TIER3":
            return (
                "Em đã nỗ lực qua đủ các lần tự sửa bài! Em có thể thử thêm một lần nữa "
                "hoặc mở **Tầng 3 (Lời giải chuẩn đã kiểm chứng)** để đối chiếu rồi làm bài tương đương."
            )
        return "Bài làm chưa đạt tối đa. Em hãy kiểm tra kỹ lại rồi nộp lại nhé!"

    def _format_tier3_verified_reveal(self, canonical: CanonicalQuestion) -> str:
        pub = canonical.public
        sec = canonical.secret
        parts = [
            f"### Lời giải chuẩn đã kiểm chứng — Tầng 3 ({pub.bai_hoc})",
            "*(Lưu ý: Mở Tầng 3 ghi nhận hệ số thành thạo `lambda(3) = 0.00` để giúp hệ thống xếp lại bài tương đương giúp em tự làm chủ kiến thức.)*",
        ]
        if pub.loai_cau_hoi == "MCQ" and sec.dap_an:
            opt_text = pub.choices.get(sec.dap_an.strip().upper()[:1], "")
            parts.append(
                f"**Đáp án đúng:** `{sec.dap_an}`"
                + (f" — {opt_text}" if opt_text else "")
            )
        elif pub.loai_cau_hoi == "TRUE_FALSE" and sec.tf_truth_map:
            lines = []
            for k in ("a", "b", "c", "d"):
                if k in sec.tf_truth_map:
                    label = "Đúng" if sec.tf_truth_map[k] else "Sai"
                    exp = sec.tf_explanations.get(k, "")
                    lines.append(
                        f"- Ý **{k})**: **{label}**" + (f" — {exp}" if exp else "")
                    )
            parts.append("**Đáp án từng mệnh đề:**\n" + "\n".join(lines))
        elif pub.loai_cau_hoi == "SHORT_ANSWER" and sec.dap_an_ngan:
            parts.append(f"**Đáp án ngắn chuẩn:** `{sec.dap_an_ngan}`")
        elif pub.loai_cau_hoi == "ESSAY_CODE" and sec.dap_an_mau:
            parts.append(f"**Mã Python tham khảo đã kiểm chứng:**\n```python\n{sec.dap_an_mau.strip()}\n```")
            if sec.tieu_chi_cham_diem:
                parts.append(
                    "**Tiêu chí chấm điểm:**\n"
                    + "\n".join(f"- {c}" for c in sec.tieu_chi_cham_diem)
                )

        if sec.verified_explanation:
            parts.append(f"**Giải thích chuẩn:** {sec.verified_explanation}")
        if sec.trich_dan_sgk:
            parts.append(f"**Trích dẫn SGK:** {sec.trich_dan_sgk}")

        parts.append(
            "Sau khi hiểu rõ lời giải trên, hãy bấm **'Thử ngay 1 bài tương đương'** để kiểm chứng em đã làm chủ dạng bài này nhé!"
        )
        return "\n\n".join(parts)

    def _safe_ultra_clean_fallback(self, public_item: PublicItemDTO, tier: int) -> str:
        if tier <= 1:
            return (
                f"Cố lên nhé! Em hãy xem lại khái niệm cốt lõi trong **{public_item.bai_hoc}** "
                "và kiểm tra từng bước suy luận trên bài làm của mình. "
                "Theo em, bước nào đang tạo ra sự khác biệt so với yêu cầu đề bài?"
            )
        return (
            f"Hãy chia bài toán **{public_item.bai_hoc}** thành các bước nhỏ: "
            "(1) Xác định dữ liệu đầu vào và kiểu dữ liệu `___`; "
            "(2) Kiểm tra quy tắc xử lý hoặc điều kiện rẽ nhánh/lặp `___`; "
            "(3) Đối chiếu kết quả đầu ra với yêu cầu đề bài rồi thử nộp lại nhé!"
        )

    def _generate_filtered_hint(
        self,
        session: HintSessionState,
        canonical: CanonicalQuestion,
        tier: int,
        conceptual_question: str = "",
    ) -> tuple[InferenceResponse, bool, str, bool]:
        """
        Chạy quy trình 3 lớp chống rò lời giải cho Tầng 1–2 và hỏi đáp khái niệm S4:
        Lớp 1 (kiểm tra cách ly prompt) -> Adapter -> Lớp 2 (LeakFilter + Reverse-Sandbox)
        -> tối đa 1 lần thử lại -> Lớp 3 (DeterministicTemplateAdapter fallback).
        """
        pub = canonical.public
        sec = canonical.secret

        keywords = list(pub.glossary_terms)
        if conceptual_question:
            keywords.extend(conceptual_question.split()[:5])
        sgk_cue = self.sgk_store.get_conceptual_cue(
            pub.bai_hoc, keywords=keywords, max_chars=420
        )

        # Lớp 1: Kiểm chứng prompt xây dựng từ PublicItemDTO chứa 0 thông tin SecretEnvelope
        preview_msgs, _ = build_socratic_messages(
            public_item=pub,
            diagnosis=session.last_diagnosis,
            student_submission=session.last_attempt_payload,
            tier=tier,
            sgk_cue=sgk_cue,
            history=session.messages,
            conceptual_question=conceptual_question,
        )
        preview_prompt = "\n".join(m["content"] for m in preview_msgs)
        self.leak_filter.assert_prompt_isolated(
            preview_prompt,
            sec,
            public_item=pub,
            student_submission=session.last_attempt_payload,
        )

        reverse_fn = self._build_reverse_sandbox_fn(canonical)

        resp = self.adapter.generate_hint(
            public_item=pub,
            diagnosis=session.last_diagnosis,
            student_submission=session.last_attempt_payload,
            tier=tier,
            sgk_cue=sgk_cue,
            history=session.messages,
            conceptual_question=conceptual_question,
        )
        leak_res: LeakCheckResult = self.leak_filter.check_hint_output(
            hint_text=resp.text,
            public_item=pub,
            secret=sec,
            diagnosis=session.last_diagnosis,
            tier=tier,
            reverse_sandbox_fn=reverse_fn,
        )
        leak_triggered = not leak_res.passed
        leak_reasons = list(leak_res.reasons)
        fallback_used = resp.fallback_used

        # Nếu Lớp 2 từ chối: tối đa 1 lần thử lại với câu lệnh siết chặt (khi không phải bản offline)
        if not leak_res.passed and not isinstance(
            self.adapter, DeterministicTemplateAdapter
        ):
            retry_resp = self.adapter.generate_hint(
                public_item=pub,
                diagnosis=session.last_diagnosis,
                student_submission=session.last_attempt_payload,
                tier=tier,
                sgk_cue=sgk_cue,
                history=session.messages,
                conceptual_question=conceptual_question,
                stricter_instruction=_STRICT_RETRY_INSTRUCTION,
            )
            retry_check = self.leak_filter.check_hint_output(
                hint_text=retry_resp.text,
                public_item=pub,
                secret=sec,
                diagnosis=session.last_diagnosis,
                tier=tier,
                reverse_sandbox_fn=reverse_fn,
            )
            if retry_check.passed:
                resp = retry_resp
                fallback_used = retry_resp.fallback_used
                leak_res = retry_check
            else:
                leak_reasons.extend(retry_check.reasons)

        # Lớp 3: Hạ cấp tất định 0-VRAM bảo đảm 0% rò lời giải
        if not leak_res.passed:
            fb_resp = self.fallback_adapter.generate_hint(
                public_item=pub,
                diagnosis=session.last_diagnosis,
                student_submission=session.last_attempt_payload,
                tier=tier,
                sgk_cue=sgk_cue,
                history=session.messages,
                conceptual_question=conceptual_question,
            )
            fb_check = self.leak_filter.check_hint_output(
                hint_text=fb_resp.text,
                public_item=pub,
                secret=sec,
                diagnosis=session.last_diagnosis,
                tier=tier,
                reverse_sandbox_fn=reverse_fn,
            )
            if fb_check.passed:
                final_text = fb_resp.text
            else:
                final_text = self._safe_ultra_clean_fallback(pub, tier)
            resp = InferenceResponse(
                text=final_text,
                inference_provider=self.fallback_adapter.provider_name,
                latency_ms=fb_resp.latency_ms,
                prompt_tokens=resp.prompt_tokens,
                completion_tokens=fb_resp.completion_tokens,
                vram_wait_ms=resp.vram_wait_ms,
                redaction_count=resp.redaction_count,
                fallback_used=True,
            )
            fallback_used = True

        return resp, leak_triggered, ";".join(dict.fromkeys(leak_reasons)), fallback_used

    def _resolve_linked_attempt_id(self, session: HintSessionState) -> str:
        if session.last_attempt_id:
            return session.last_attempt_id
        recent = self.storage.get_student_attempts(
            session.student_pseudonym_id, limit=10
        )
        for rec in recent:
            if rec.content_uid == session.content_uid:
                session.last_attempt_id = rec.attempt_id
                return rec.attempt_id
        return ""

    def _record_hint_event_if_linked(
        self,
        session: HintSessionState,
        tier: int,
        resp: InferenceResponse,
        leak_triggered: bool,
        leak_reason: str,
        fallback_used: bool,
    ) -> None:
        attempt_id = self._resolve_linked_attempt_id(session)
        if attempt_id:
            self.storage.record_hint_event(
                attempt_id=attempt_id,
                session_id=session.session_id,
                tier=tier,
                prompt_tokens=resp.prompt_tokens,
                completion_tokens=resp.completion_tokens,
                leak_reason=leak_reason,
                fallback_used=1 if fallback_used else 0,
                inference_provider=resp.inference_provider,
                vram_wait_ms=resp.vram_wait_ms,
                leak_filter_triggered=1 if leak_triggered else 0,
                redaction_count=resp.redaction_count,
            )
            self.storage.update_attempt_inference_telemetry(
                attempt_id=attempt_id,
                inference_provider=resp.inference_provider,
                vram_wait_ms=resp.vram_wait_ms,
                leak_filter_triggered=1 if leak_triggered else 0,
                tier_unlocked=session.highest_tier_unlocked,
            )

    def request_hint(
        self, session: HintSessionState, target_tier: int
    ) -> tuple[HintSessionState, HintMessage]:
        """
        Yêu cầu mở khóa gợi ý Tầng 1, Tầng 2 hoặc Tầng 3 (`S6`).
        - Khóa cứng 100% nếu đang ở chế độ thi `PRE_TEST`/`POST_TEST` (`AI-04`).
        - Kiểm tra Rate-Limit Backend (`SB-05`) & Cổng `Attempt-Gating`.
        - Tầng 1–2: qua đủ 3 lớp chống rò lời giải, ghi đúng `inference_provider` thực tế (`ARCH-03`).
        - Tầng 3 (`S6`): mở trực tiếp `SecretEnvelope` với 0 lượt gọi LLM, KHÔNG tạo bản ghi
          `attempts` khống (`NCKH-08`), cập nhật `tier3_revealed = True` & `transfer_required = True` (`SOC-02`).
        """
        self._assert_not_exam_mode(session)
        self._check_backend_rate_limit(session.student_pseudonym_id)
        canonical = self._require_practice_canonical(session.content_uid)
        ok, msg = self.state_machine.can_request_hint(session, target_tier)
        if not ok:
            raise StateTransitionError(msg)

        tier = int(target_tier)
        if tier == 3:
            self.state_machine.unlock_hint_tier(session, 3)
            session.tier3_revealed = True
            session.transfer_required = True
            session.transfer_completed = False
            transfer_item = self.get_transfer_variant(session)
            if transfer_item is not None:
                session.transfer_variant_uid = transfer_item.content_uid

            reveal_text = self._format_tier3_verified_reveal(canonical)
            hint_msg = HintMessage(
                role="tutor",
                tier=3,
                text=reveal_text,
                inference_provider="deterministic_offline",
                leak_filtered=False,
                fallback_used=False,
            )
            session.messages.append(hint_msg)

            with self.storage.connection_scope():
                attempt_id = self._resolve_linked_attempt_id(session)
                if attempt_id:
                    self.storage.update_attempt_inference_telemetry(
                        attempt_id=attempt_id,
                        tier_unlocked=3,
                        hint_adjusted_mastery=0.0,
                        hdi=1.0,
                    )
                    self.storage.record_hint_event(
                        attempt_id=attempt_id,
                        session_id=session.session_id,
                        tier=3,
                        prompt_tokens=0,
                        completion_tokens=0,
                        leak_reason="",
                        fallback_used=0,
                        inference_provider="deterministic_offline",
                        vram_wait_ms=0.0,
                        leak_filter_triggered=0,
                        redaction_count=0,
                    )
                self.storage.save_session_state(session)
                self.mastery_engine.recompute_student_mastery(
                    session.student_pseudonym_id, persist=True
                )
            return session, hint_msg

        # Tầng 1 hoặc Tầng 2
        resp, leak_triggered, leak_reason, fallback_used = self._generate_filtered_hint(
            session=session,
            canonical=canonical,
            tier=tier,
        )
        self.state_machine.unlock_hint_tier(session, tier)
        hint_msg = HintMessage(
            role="tutor",
            tier=tier,
            text=resp.text,
            inference_provider=resp.inference_provider,
            leak_filtered=leak_triggered,
            fallback_used=fallback_used,
        )
        session.messages.append(hint_msg)

        with self.storage.connection_scope():
            self._record_hint_event_if_linked(
                session=session,
                tier=tier,
                resp=resp,
                leak_triggered=leak_triggered,
                leak_reason=leak_reason,
                fallback_used=fallback_used,
            )
            self.storage.save_session_state(session)
        return session, hint_msg

    def ask_conceptual_question(
        self, session: HintSessionState, question_text: str
    ) -> tuple[HintSessionState, HintMessage]:
        """
        Cho phép học sinh hỏi tối đa 2 câu làm rõ khái niệm SGK trong trạng thái `S4_TIER2_SHOWN`,
        được bảo vệ bởi Bộ lọc 3 lớp và KHÔNG bỏ qua cổng `attempt_2`.
        """
        self._assert_not_exam_mode(session)
        self._check_backend_rate_limit(session.student_pseudonym_id)
        canonical = self._require_practice_canonical(session.content_uid)
        ok, msg = self.state_machine.can_ask_conceptual_question(session)
        if not ok:
            raise StateTransitionError(msg)

        cleaned_q = str(question_text or "").strip()
        if not cleaned_q:
            raise ValueError("Nội dung câu hỏi khái niệm không được để trống.")

        session.messages.append(
            HintMessage(role="student", tier=2, text=cleaned_q)
        )
        resp, leak_triggered, leak_reason, fallback_used = self._generate_filtered_hint(
            session=session,
            canonical=canonical,
            tier=2,
            conceptual_question=cleaned_q,
        )
        self.state_machine.record_conceptual_question_used(session)
        hint_msg = HintMessage(
            role="tutor",
            tier=2,
            text=resp.text,
            inference_provider=resp.inference_provider,
            leak_filtered=leak_triggered,
            fallback_used=fallback_used,
        )
        session.messages.append(hint_msg)

        with self.storage.connection_scope():
            self._record_hint_event_if_linked(
                session=session,
                tier=2,
                resp=resp,
                leak_triggered=leak_triggered,
                leak_reason=leak_reason,
                fallback_used=fallback_used,
            )
            self.storage.save_session_state(session)
        return session, hint_msg

    def get_transfer_variant(
        self, session: HintSessionState
    ) -> Optional[PublicItemDTO]:
        """
        Cấp 1 biến thể đẳng cấu mới (chỉ `PublicItemDTO`, không trùng 10 câu gần nhất)
        sau `S6` hoặc khi giải xong để kiểm chứng chuyển giao (*transfer*).
        Nếu phiên `S6` đã gán `transfer_variant_uid` còn hợp lệ trong Vault B, luôn trả về
        đúng biến thể đó để học sinh hoàn tất chuyển giao chính xác (`SOC-02`).
        """
        canonical = self._require_practice_canonical(session.content_uid)
        assigned_uid = str(getattr(session, "transfer_variant_uid", "") or "").strip()
        if assigned_uid and assigned_uid != session.content_uid:
            assigned_pub = self.vault.get_public_item(assigned_uid)
            if assigned_pub is not None:
                return assigned_pub

        recent_uids = set(
            self.storage.get_recent_content_uids(session.student_pseudonym_id, limit=10)
        )
        recent_uids.add(session.content_uid)

        variant = self.vault.get_isomorphic_variant(
            blueprint_id=canonical.public.blueprint_id,
            exclude_uids=recent_uids,
            bai_hoc=canonical.public.bai_hoc,
            loai_cau_hoi=canonical.public.loai_cau_hoi,
            muc_do=canonical.public.muc_do,
        )
        if variant is not None and session.transfer_required:
            if session.transfer_variant_uid != variant.public.content_uid:
                session.transfer_variant_uid = variant.public.content_uid
                self.storage.save_session_state(session)
        return variant.public if variant is not None else None

    def get_verified_solution(
        self, session: HintSessionState
    ) -> Optional[dict[str, Any]]:
        """
        Chỉ mở khóa `SecretEnvelope` ở phía server khi phiên đã đạt trạng thái kết thúc
        (`S_SOLVED_*` hoặc `S6_TIER3_VERIFIED_REVEAL`); trả về `None` ở mọi trạng thái S0–S5.
        """
        self._assert_not_exam_mode(session)
        if session.state not in TERMINAL_STATES:
            return None
        canonical = self._require_practice_canonical(session.content_uid)
        return canonical.secret.to_dict()


__all__ = ["RateLimitExceededError", "TutorService"]

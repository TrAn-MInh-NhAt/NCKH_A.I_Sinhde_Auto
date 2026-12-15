# -*- coding: utf-8 -*-
"""
ExamSessionService (`tutoring/exam_service.py` — AI-04, AI-05, NCKH-07):
Dịch vụ Kiểm tra Định chuẩn Độc lập (`PRE_TEST` / `POST_TEST`):
1. Nguồn câu hỏi tách biệt: chỉ phục vụ từ Kho Thi Vault A (`exam_vault.json`) hoặc đề
   do Giáo viên giao (`assignments`), hoán vị thứ tự câu hỏi tất định theo
   `SHA-256(student_pseudonym_id + exam_code)`.
2. Khóa cứng 100% Gia sư Socratic & Đáp án: mọi lời gọi `request_hint`,
   `ask_conceptual_question`, `get_verified_solution` đều ném `PermissionError`.
3. Đồng hồ thi phía Server (`deadline_at` + `5.0s` grace period): không reset khi F5;
   nộp sau hạn tự động trả `status = "TIMEOUT_SUBMITTED"` và chỉ chấm bản nháp đã lưu trước hạn.
4. Cô lập tuyệt đối khỏi Elo/Mastery luyện tập: ghi `assessment_mode in ('PRE_TEST', 'POST_TEST')`
   để `MasteryEngine.recompute_student_mastery()` giữ `0.000000` delta trên hồ sơ luyện tập.
"""

from __future__ import annotations

import hashlib
import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

from student_module.adaptive.mastery_engine import parse_iso_utc
from student_module.data_access.question_vault import QuestionVault
from student_module.data_access.storage import TelemetryStorage
from student_module.sandbox.auto_grader import AutoGrader
from student_module.schemas.models import (
    AttemptRecord,
    CanonicalQuestion,
    PublicItemDTO,
    utc_now_iso,
)

EXAM_GRACE_PERIOD_SEC: float = 5.0
VALID_EXAM_MODES: frozenset[str] = frozenset({"PRE_TEST", "POST_TEST"})


def _to_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_now_utc(now_ts: Optional[str | datetime] = None) -> datetime:
    parsed = parse_iso_utc(now_ts)
    if parsed is not None:
        return parsed.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def derive_student_exam_code(student_pseudonym_id: str, base_exam_code: str) -> str:
    digest = hashlib.sha256(
        f"{student_pseudonym_id}|{base_exam_code}".encode("utf-8")
    ).hexdigest()
    numeric_code = (int(digest[:8], 16) % 900) + 100
    return f"{base_exam_code}-{numeric_code}"


class ExamSessionService:
    """Điều phối bài thi `PRE_TEST` / `POST_TEST` độc lập hoàn toàn với luyện tập Socratic."""

    def __init__(
        self,
        vault: QuestionVault,
        storage: TelemetryStorage,
        grader: Optional[AutoGrader] = None,
    ) -> None:
        self.vault = vault
        self.storage = storage
        self.grader = grader or AutoGrader()

    # ------------------------------------------------------------------
    # CHỐT CHẶN CẤM SOCRATIC 100% TRONG CHẾ ĐỘ THI (AI-04)
    # ------------------------------------------------------------------
    @staticmethod
    def request_hint(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(
            "Chế độ Kiểm tra Pre/Post-test khóa toàn bộ gợi ý Socratic và đáp án chuẩn."
        )

    @staticmethod
    def ask_conceptual_question(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(
            "Chế độ Kiểm tra Pre/Post-test khóa toàn bộ hỏi đáp khái niệm SGK."
        )

    @staticmethod
    def get_verified_solution(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(
            "Chế độ Kiểm tra Pre/Post-test không cho phép mở lời giải chuẩn."
        )

    # ------------------------------------------------------------------
    # QUẢN LÝ ĐỀ THI / BÀI GIAO PRE-TEST & POST-TEST
    # ------------------------------------------------------------------
    def create_exam_assignment(
        self,
        assignment_id: str,
        title: str,
        *,
        assessment_mode: str = "PRE_TEST",
        item_uids: Optional[Sequence[str]] = None,
        time_limit_sec: int = 1800,
        exam_code: str = "",
        class_id: str = "",
    ) -> dict[str, Any]:
        mode = str(assessment_mode or "PRE_TEST").strip().upper()
        if mode not in VALID_EXAM_MODES:
            raise ValueError(
                f"ExamSessionService chỉ hỗ trợ {sorted(VALID_EXAM_MODES)}, nhận '{assessment_mode}'."
            )
        if item_uids is not None:
            resolved_uids = [str(u).strip() for u in item_uids if str(u).strip()]
        else:
            vault_a_items = self.vault.list_exam_vault_canonical_items()
            resolved_uids = [it.public.content_uid for it in vault_a_items]
        if not resolved_uids:
            raise ValueError(
                "Không có câu hỏi nào trong Vault A (exam_vault.json) để tạo bài kiểm tra."
            )
        return self.storage.create_assignment(
            assignment_id=assignment_id,
            title=title,
            item_uids=resolved_uids,
            class_id=class_id,
            assessment_mode=mode,
            time_limit_sec=max(30, int(time_limit_sec)),
            exam_code=exam_code or assignment_id,
            active=True,
        )

    def _resolve_exam_canonical(self, content_uid: str) -> CanonicalQuestion:
        item = self.vault.get_exam_vault_canonical_item(content_uid)
        if item is not None:
            return item
        # Fallback an toàn nếu GV chỉ định câu hỏi kiểm tra riêng đã nạp qua storage/vault
        prac = self.vault.get_canonical_item(content_uid)
        if prac is not None:
            return prac
        raise KeyError(f"Không tìm thấy câu hỏi kiểm tra '{content_uid}' trong Vault A.")

    def _public_exam_dto_list(self, uids: Sequence[str]) -> list[PublicItemDTO]:
        out: list[PublicItemDTO] = []
        for uid in uids:
            canonical = self._resolve_exam_canonical(uid)
            pub_dict = canonical.public.to_dict()
            pub_dict["usage_scope"] = "EXAM"
            out.append(PublicItemDTO.from_dict(pub_dict))
        return out

    def start_or_resume_exam(
        self,
        student_pseudonym_id: str,
        assignment_id: str,
        *,
        now_ts: Optional[str | datetime] = None,
    ) -> dict[str, Any]:
        """
        Bắt đầu hoặc khôi phục phiên thi của học sinh:
        - Nếu đã tồn tại `exam_session`, giữ nguyên `started_at`, `deadline_at`, `item_uids`
          (bấm F5 không bao giờ reset đồng hồ thi!).
        - Nếu mới bắt đầu, hoán vị thứ tự câu theo mã đề riêng của học sinh và khóa `deadline_at`.
        """
        pid = self.storage.ensure_student(student_pseudonym_id)
        assignment = self.storage.get_assignment(assignment_id)
        if assignment is None or not assignment.get("active", False):
            raise KeyError(f"Bài kiểm tra '{assignment_id}' không tồn tại hoặc đã đóng.")

        mode = str(assignment["assessment_mode"]).upper()
        if mode not in VALID_EXAM_MODES:
            raise ValueError(f"Assignment '{assignment_id}' không thuộc chế độ PRE_TEST/POST_TEST.")

        now_dt = _resolve_now_utc(now_ts)
        existing = self.storage.get_exam_session(pid, assignment_id)
        if existing is not None:
            deadline_dt = _resolve_now_utc(existing["deadline_at"])
            remaining_sec = max(0.0, (deadline_dt - now_dt).total_seconds())
            # Nếu đã quá hạn mà phiên vẫn đang IN_PROGRESS, tự động chốt TIMEOUT_SUBMITTED
            if (
                existing["status"] == "IN_PROGRESS"
                and (now_dt - deadline_dt).total_seconds() > EXAM_GRACE_PERIOD_SEC
            ):
                return self.submit_exam(pid, assignment_id, now_ts=now_dt)
            return {
                **existing,
                "remaining_sec": round(remaining_sec, 1),
                "public_items": self._public_exam_dto_list(existing["item_uids"]),
            }

        base_uids = list(assignment["item_uids"])
        stu_exam_code = derive_student_exam_code(pid, assignment["exam_code"])
        rng_seed = int.from_bytes(
            hashlib.sha256(f"{pid}|{stu_exam_code}".encode("utf-8")).digest()[:8],
            "big",
        )
        permuted_uids = list(base_uids)
        random.Random(rng_seed).shuffle(permuted_uids)

        started_iso = _to_iso_utc(now_dt)
        deadline_dt = now_dt + timedelta(seconds=int(assignment["time_limit_sec"]))
        deadline_iso = _to_iso_utc(deadline_dt)

        session_data: dict[str, Any] = {
            "exam_session_id": f"EXS_{uuid.uuid4().hex[:12]}",
            "student_pseudonym_id": pid,
            "assignment_id": assignment_id,
            "exam_code": stu_exam_code,
            "assessment_mode": mode,
            "item_uids": permuted_uids,
            "answers": {},
            "started_at": started_iso,
            "deadline_at": deadline_iso,
            "submitted_at": "",
            "total_score_10": 0.0,
            "correct_ratio": 0.0,
            "status": "IN_PROGRESS",
        }
        self.storage.save_exam_session(session_data)
        return {
            **session_data,
            "remaining_sec": float(assignment["time_limit_sec"]),
            "public_items": self._public_exam_dto_list(permuted_uids),
        }

    def save_draft_answer(
        self,
        student_pseudonym_id: str,
        assignment_id: str,
        content_uid: str,
        answer_payload: Any,
        *,
        now_ts: Optional[str | datetime] = None,
    ) -> dict[str, Any]:
        """Lưu nháp câu trả lời trước hạn; từ chối nếu đã quá `deadline_at + 5s`."""
        now_dt = _resolve_now_utc(now_ts)
        existing = self.storage.get_exam_session(student_pseudonym_id, assignment_id)
        if existing is None:
            raise KeyError("Chưa khởi tạo phiên kiểm tra.")
        if existing["status"] != "IN_PROGRESS":
            return existing

        deadline_dt = _resolve_now_utc(existing["deadline_at"])
        if (now_dt - deadline_dt).total_seconds() > EXAM_GRACE_PERIOD_SEC:
            return self.submit_exam(student_pseudonym_id, assignment_id, now_ts=now_dt)

        if str(content_uid) not in existing["item_uids"]:
            raise KeyError(f"Câu hỏi '{content_uid}' không thuộc đề thi hiện tại.")

        updated_answers = dict(existing.get("answers") or {})
        updated_answers[str(content_uid)] = answer_payload
        existing["answers"] = updated_answers
        self.storage.save_exam_session(existing)
        return existing

    def submit_exam(
        self,
        student_pseudonym_id: str,
        assignment_id: str,
        answers: Optional[Mapping[str, Any]] = None,
        *,
        now_ts: Optional[str | datetime] = None,
    ) -> dict[str, Any]:
        """
        Chốt và chấm toàn bộ bài thi `PRE_TEST` / `POST_TEST`:
        - Nếu `now_dt > deadline_at + 5.0s`: gắn `status = "TIMEOUT_SUBMITTED"` và CHỈ chấm
          các câu trả lời đã lưu nháp trước hạn (bỏ qua payload nộp muộn sau giờ G!).
        - Ghi `AttemptRecord` với `assessment_mode = mode`, hoàn toàn KHÔNG gọi
          `MasteryEngine.recompute_student_mastery` để bảo toàn `0.000000` Elo delta.
        """
        now_dt = _resolve_now_utc(now_ts)
        existing = self.storage.get_exam_session(student_pseudonym_id, assignment_id)
        if existing is None:
            raise KeyError("Chưa khởi tạo phiên kiểm tra.")
        if existing["status"] in ("SUBMITTED", "TIMEOUT_SUBMITTED"):
            return existing

        deadline_dt = _resolve_now_utc(existing["deadline_at"])
        is_late = (now_dt - deadline_dt).total_seconds() > EXAM_GRACE_PERIOD_SEC
        final_status = "TIMEOUT_SUBMITTED" if is_late else "SUBMITTED"

        final_answers: dict[str, Any] = dict(existing.get("answers") or {})
        if not is_late and answers is not None:
            for k, v in answers.items():
                if str(k) in existing["item_uids"]:
                    final_answers[str(k)] = v

        started_dt = _resolve_now_utc(existing["started_at"])
        total_elapsed = max(0.0, (now_dt - started_dt).total_seconds())
        item_uids: list[str] = list(existing["item_uids"])
        per_item_dwell = (total_elapsed / len(item_uids)) if item_uids else 0.0

        raw_scores: list[float] = []
        submitted_iso = _to_iso_utc(now_dt)

        with self.storage.connection_scope():
            for seq_idx, uid in enumerate(item_uids, start=1):
                canonical = self._resolve_exam_canonical(uid)
                pub = canonical.public
                has_ans = uid in final_answers and final_answers[uid] not in (None, "", {})
                if has_ans:
                    diag = self.grader.grade_submission(canonical, final_answers[uid])
                    score_i = float(diag.raw_score)
                    sb_status = diag.status
                    err_type = diag.error_type or ""
                    err_line = diag.error_line
                    exec_ms = diag.execution_time_ms
                    gaming = 1 if diag.gaming_suspected else 0
                else:
                    score_i = 0.0
                    sb_status = "UNANSWERED"
                    err_type = ""
                    err_line = None
                    exec_ms = 0.0
                    gaming = 0

                raw_scores.append(score_i)
                rec = AttemptRecord(
                    attempt_id=f"EXA_{uuid.uuid4().hex[:12]}",
                    student_pseudonym_id=existing["student_pseudonym_id"],
                    content_uid=pub.content_uid,
                    item_id=pub.item_id,
                    blueprint_id=pub.blueprint_id,
                    bai_hoc=pub.bai_hoc,
                    chi_bao_NLc_json=list(pub.chi_bao_NLc),
                    muc_do=pub.muc_do,
                    loai_cau_hoi=pub.loai_cau_hoi,
                    attempt_seq=seq_idx,
                    ast_delta=1 if has_ans else 0,
                    tier_unlocked=0,
                    sandbox_status=sb_status,
                    error_type=err_type,
                    error_line=err_line,
                    raw_score=score_i,
                    hint_adjusted_mastery=score_i,
                    hdi=0.0,
                    gaming_suspected=gaming,
                    dwell_sec=round(per_item_dwell, 2),
                    latency_ms=exec_ms,
                    vram_lock_wait_ms=0.0,
                    leak_filter_triggered=0,
                    inference_provider="exam_grader_only",
                    created_at=submitted_iso,
                    session_id=existing["exam_session_id"],
                    assessment_mode=existing["assessment_mode"],
                    assignment_id=assignment_id,
                    exam_code=existing["exam_code"],
                )
                self.storage.record_attempt(rec)

            correct_ratio = (
                round(sum(raw_scores) / len(raw_scores), 6) if raw_scores else 0.0
            )
            total_score_10 = round(correct_ratio * 10.0, 2)
            updated = {
                **existing,
                "answers": final_answers,
                "submitted_at": submitted_iso,
                "total_score_10": total_score_10,
                "correct_ratio": correct_ratio,
                "status": final_status,
            }
            self.storage.save_exam_session(updated)

        return updated

    def render_streamlit_exam_tab(
        self,
        *,
        student_id: str,
        key_fn: Callable[[str, str], str],
    ) -> None:
        """Hiển thị giao diện Kiểm tra Định chuẩn Pre-test / Post-test trên Streamlit."""
        import streamlit as st

        st.markdown("### 🧪 Kiểm tra Định chuẩn Độc lập (Pre-test / Post-test)")
        st.caption(
            "Chế độ thi khóa 100% gợi ý Socratic & lời giải, sử dụng đồng hồ Server và tách biệt "
            "hoàn toàn khỏi điểm Elo luyện tập hàng ngày."
        )
        assignments = [
            a
            for a in self.storage.list_assignments(active_only=True)
            if a["assessment_mode"] in VALID_EXAM_MODES
        ]
        if not assignments:
            st.info("Hiện chưa có bài kiểm tra Pre-test hoặc Post-test nào đang mở cho lớp.")
            return

        selected_aid = st.selectbox(
            "Chọn bài kiểm tra:",
            options=[a["assignment_id"] for a in assignments],
            format_func=lambda aid: next(
                f"[{a['assessment_mode']}] {a['title']} ({a['time_limit_sec'] // 60} phút)"
                for a in assignments
                if a["assignment_id"] == aid
            ),
            key=key_fn(student_id, "exam_select_aid"),
        )
        existing = self.storage.get_exam_session(student_id, selected_aid)
        if existing is None:
            if st.button(
                "▶️ Bắt đầu làm bài kiểm tra",
                type="primary",
                key=key_fn(student_id, f"start_exam_{selected_aid}"),
            ):
                self.start_or_resume_exam(student_id, selected_aid)
                st.rerun()
            return

        state = self.start_or_resume_exam(student_id, selected_aid)
        if state["status"] in ("SUBMITTED", "TIMEOUT_SUBMITTED"):
            st.success(
                f"🏁 Đã nộp bài ({state['status']}) · Mã đề: `{state['exam_code']}` "
                f"· Điểm đạt được: **{state['total_score_10']:.2f} / 10.00**"
            )
            return

        rem_min = int(state["remaining_sec"]) // 60
        rem_sec = int(state["remaining_sec"]) % 60
        st.warning(
            f"⏱️ Mã đề: `{state['exam_code']}` · Thời gian còn lại (Server): "
            f"**{rem_min:02d}:{rem_sec:02d}** · Gợi ý Socratic: **ĐÃ KHÓA**"
        )

        draft_answers: dict[str, Any] = dict(state.get("answers") or {})
        for idx, pub in enumerate(state.get("public_items", []), start=1):
            st.markdown(f"---\n**Câu {idx} ({pub.bai_hoc} · {pub.loai_cau_hoi}):** {pub.stem}")
            if pub.loai_cau_hoi == "MCQ":
                opts = sorted(pub.choices.keys())
                prev = draft_answers.get(pub.content_uid)
                val = st.radio(
                    f"Đáp án câu {idx}:",
                    options=opts,
                    index=opts.index(prev) if prev in opts else None,
                    format_func=lambda k, p=pub: f"{k}. {p.choices.get(k, '')}",
                    key=key_fn(student_id, f"exam_ans_{selected_aid}_{pub.content_uid}"),
                )
                if val is not None:
                    draft_answers[pub.content_uid] = val
            elif pub.loai_cau_hoi == "SHORT_ANSWER":
                val = st.text_input(
                    f"Trả lời ngắn câu {idx}:",
                    value=str(draft_answers.get(pub.content_uid, "")),
                    key=key_fn(student_id, f"exam_ans_{selected_aid}_{pub.content_uid}"),
                )
                if val.strip():
                    draft_answers[pub.content_uid] = val.strip()
            elif pub.loai_cau_hoi == "ESSAY_CODE":
                val = st.text_area(
                    f"Mã Python câu {idx}:",
                    value=str(draft_answers.get(pub.content_uid, "")),
                    height=160,
                    key=key_fn(student_id, f"exam_ans_{selected_aid}_{pub.content_uid}"),
                )
                if val.strip():
                    draft_answers[pub.content_uid] = val

        c_save, c_sub = st.columns(2)
        with c_save:
            if st.button(
                "💾 Lưu nháp bài làm",
                key=key_fn(student_id, f"exam_save_{selected_aid}"),
                use_container_width=True,
            ):
                for uid_k, ans_v in draft_answers.items():
                    self.save_draft_answer(student_id, selected_aid, uid_k, ans_v)
                st.toast("Đã lưu nháp bài kiểm tra!")
        with c_sub:
            if st.button(
                "📤 Nộp bài kiểm tra chính thức",
                type="primary",
                key=key_fn(student_id, f"exam_submit_{selected_aid}"),
                use_container_width=True,
            ):
                self.submit_exam(student_id, selected_aid, answers=draft_answers)
                st.rerun()


__all__ = [
    "EXAM_GRACE_PERIOD_SEC",
    "ExamSessionService",
    "VALID_EXAM_MODES",
    "derive_student_exam_code",
]

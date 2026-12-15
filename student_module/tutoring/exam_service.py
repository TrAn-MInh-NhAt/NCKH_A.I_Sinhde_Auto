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

_DEFAULT_SUMMATIVE_VAULT_A_ITEMS: tuple[dict[str, Any], ...] = (
    {
        "id": "VAULTA_STD_MCQ_B17",
        "bai_hoc": "Bài 17",
        "muc_do": "NB",
        "loai_cau_hoi": "MCQ",
        "chi_bao_NLc": ["CC1"],
        "question_json": {
            "cau_hoi": (
                "Trong buổi quan trắc khí tượng học đường, trạm đo ghi nhận lượng mưa "
                "là 24.75 milimét bằng câu lệnh `luong_mua = 24.75`. "
                "Lời gọi hàm `type(luong_mua)` trong Python trả về kiểu dữ liệu nào?"
            ),
            "choices": {
                "A": "<class 'float'>",
                "B": "<class 'int'>",
                "C": "<class 'str'>",
                "D": "<class 'bool'>",
            },
            "dap_an": "A",
            "giai_thich": "Số thực có phần thập phân trong Python thuộc kiểu float (SGK Tin học 10 KNTT Bài 17).",
        },
    },
    {
        "id": "VAULTA_STD_TF_B22",
        "bai_hoc": "Bài 22",
        "muc_do": "TH",
        "loai_cau_hoi": "TRUE_FALSE",
        "chi_bao_NLc": ["CC1", "CS2"],
        "tf_answers_verified": True,
        "question_json": {
            "cau_hoi_chung": (
                "Phòng y tế trường lưu số nhịp tim mỗi phút của bốn vận động viên điền kinh "
                "trong danh sách `nhip_tim = [76, 82, 79, 85]`. Xét các nhận định sau:"
            ),
            "tf_statements": {
                "a": "Biểu thức nhip_tim[1] truy xuất giá trị 82 của phần tử đứng thứ hai.",
                "b": "Biểu thức len(nhip_tim) trả về tổng số phần tử hiện có là 4.",
                "c": "Chỉ số đánh dấu phần tử đầu tiên của danh sách nhip_tim bắt đầu từ 1.",
                "d": "Lệnh nhip_tim.pop(0) làm tăng chiều dài danh sách thêm một phần tử.",
            },
            "tf_truth_map": {
                "a": True,
                "b": True,
                "c": False,
                "d": False,
            },
            "giai_thich": "Danh sách đánh chỉ số từ 0, len() đếm số phần tử và pop(0) xóa phần tử đầu (SGK Bài 22–23).",
        },
    },
    {
        "id": "VAULTA_STD_SA_B20",
        "bai_hoc": "Bài 20",
        "muc_do": "TH",
        "loai_cau_hoi": "SHORT_ANSWER",
        "chi_bao_NLc": ["CC2", "CC4"],
        "question_json": {
            "cau_hoi": (
                "Câu lạc bộ thiên văn mô phỏng độ lệch quỹ đạo bằng đoạn lệnh: "
                "`quy_dao = 3` rồi lặp `for buoc in range(1, 5): quy_dao = quy_dao + 2 * buoc`. "
                "Sau khi kết thúc vòng lặp, biến `quy_dao` có giá trị bằng bao nhiêu?"
            ),
            "dap_an_ngan": "23",
            "giai_thich": "range(1, 5) duyệt buoc = 1, 2, 3, 4 nên quy_dao = 3 + 2*(1+2+3+4) = 23 (SGK Bài 20).",
        },
    },
    {
        "id": "VAULTA_STD_EC_B26",
        "bai_hoc": "Bài 26",
        "muc_do": "VD",
        "loai_cau_hoi": "ESSAY_CODE",
        "chi_bao_NLc": ["CC4", "CS1", "CS3"],
        "grading_mode": "function_call",
        "entry_function": "dem_tuan_vuot_muc",
        "question_json": {
            "tinh_huong": (
                "Thư viện số của trường thống kê số lượt mượn sách theo từng tuần "
                "trong danh sách `luot_muon` và ngưỡng mục tiêu `dinh_muc`."
            ),
            "yeu_cau_hoc_sinh": (
                "Viết hàm `dem_tuan_vuot_muc(luot_muon, dinh_muc)` nhận danh sách số nguyên "
                "`luot_muon` và số nguyên `dinh_muc`, trả về (`return`) số tuần có lượt mượn "
                "lớn hơn hoặc bằng `dinh_muc`."
            ),
            "dap_an_mau": (
                "def dem_tuan_vuot_muc(luot_muon, dinh_muc):\n"
                "    so_tuan = 0\n"
                "    for x in luot_muon:\n"
                "        if x >= dinh_muc:\n"
                "            so_tuan += 1\n"
                "    return so_tuan\n"
            ),
            "giai_thich": "Định nghĩa hàm có tham số, duyệt danh sách bằng for và trả kết quả bằng return (SGK Bài 26–27).",
        },
        "visible_tests": [
            {
                "name": "vis_1",
                "is_hidden": False,
                "call_args": [[12, 25, 18, 30], 20],
                "expected_return": 2,
            },
            {
                "name": "vis_2",
                "is_hidden": False,
                "call_args": [[15, 15, 19], 20],
                "expected_return": 0,
            },
        ],
        "hidden_tests": [
            {
                "name": "hid_1",
                "is_hidden": True,
                "call_args": [[20, 20, 20], 20],
                "expected_return": 3,
            },
            {
                "name": "hid_2",
                "is_hidden": True,
                "call_args": [[], 10],
                "expected_return": 0,
            },
            {
                "name": "hid_3",
                "is_hidden": True,
                "call_args": [[5, 40, 12, 55, 60], 35],
                "expected_return": 3,
            },
            {
                "name": "hid_4",
                "is_hidden": True,
                "call_args": [[100], 50],
                "expected_return": 1,
            },
        ],
    },
)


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
    def bootstrap_default_exam_items(self) -> list[CanonicalQuestion]:
        """
        Khởi tạo gói 4 câu đề kiểm tra định chuẩn độc lập (đủ 4 dạng MCQ, TRUE_FALSE,
        SHORT_ANSWER, ESSAY_CODE chuẩn Chủ đề F SGK Tin 10 KNTT, 0% trùng lặp Vault B)
        vào Kho Thi Vault A khi giáo viên tạo Pre/Post-test trên kho mới chưa phê duyệt đề.
        """
        self.vault.reload_if_changed()
        existing = self.vault.list_exam_vault_canonical_items()
        if existing:
            return existing
        registered: list[CanonicalQuestion] = []
        for raw_spec in _DEFAULT_SUMMATIVE_VAULT_A_ITEMS:
            registered.append(self.vault.register_exam_vault_item(raw_spec))
        return registered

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
        max_items: Optional[int] = None,
        auto_bootstrap_vault_a: bool = False,
    ) -> dict[str, Any]:
        mode = str(assessment_mode or "PRE_TEST").strip().upper()
        if mode not in VALID_EXAM_MODES:
            raise ValueError(
                f"ExamSessionService chỉ hỗ trợ {sorted(VALID_EXAM_MODES)}, nhận '{assessment_mode}'."
            )
        clean_aid = str(assignment_id or "").strip()
        if clean_aid:
            existing_asg = self.storage.get_assignment(clean_aid)
            if (
                existing_asg is not None
                and str(existing_asg.get("assessment_mode", "")).strip().upper() != mode
            ):
                raise ValueError(
                    f"Mã bài kiểm tra '{clean_aid}' đã tồn tại ở chế độ "
                    f"'{existing_asg['assessment_mode']}'; vui lòng đặt mã mới cho '{mode}'."
                )
        self.vault.reload_if_changed()
        if item_uids is not None:
            resolved_uids = [str(u).strip() for u in item_uids if str(u).strip()]
        else:
            vault_a_items = self.vault.list_exam_vault_canonical_items()
            if not vault_a_items and auto_bootstrap_vault_a:
                vault_a_items = self.bootstrap_default_exam_items()
            resolved_uids = [it.public.content_uid for it in vault_a_items]
        if max_items is not None and int(max_items) > 0:
            resolved_uids = resolved_uids[: int(max_items)]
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
        self.vault.reload_if_changed()
        item = self.vault.get_exam_vault_canonical_item(content_uid)
        came_from_vault_a = item is not None
        if item is None:
            # Fallback an toàn nếu GV chỉ định câu hỏi kiểm tra riêng đã nạp qua storage/vault
            item = self.vault.get_canonical_item(content_uid)
        if item is None:
            raise KeyError(f"Không tìm thấy câu hỏi kiểm tra '{content_uid}' trong Vault A.")
        if (
            item.public.loai_cau_hoi == "ESSAY_CODE"
            and (len(item.public.visible_tests) + len(item.secret.hidden_tests)) == 0
            and item.has_executable_oracle
        ):
            try:
                from student_module.data_access.pool_build_oracle import PoolBuildOracle

                oracle = getattr(self, "_pool_oracle", None)
                if oracle is None:
                    oracle = PoolBuildOracle()
                    self._pool_oracle = oracle
                enriched = oracle.attach_tests_to_canonical(
                    item, normalizer=self.vault.normalizer
                )
                if enriched is not None:
                    if came_from_vault_a:
                        enriched = self.vault.normalizer.normalize_item(
                            enriched.to_dict(), usage_scope="SUMMATIVE"
                        )
                        self.vault._exam_items[str(content_uid)] = enriched
                    item = enriched
            except Exception:
                pass
        return item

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
          (bấm F5 hoặc GV đóng đề không làm sập phiên đang thi / bài đã nộp của học sinh).
        - Nếu mới bắt đầu, yêu cầu bài kiểm tra đang `active=True`, hoán vị thứ tự câu theo
          mã đề riêng của học sinh và khóa `deadline_at`.
        """
        pid = self.storage.ensure_student(student_pseudonym_id)
        assignment = self.storage.get_assignment(assignment_id)
        if assignment is None:
            raise KeyError(f"Bài kiểm tra '{assignment_id}' không tồn tại.")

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

        if not assignment.get("active", False):
            raise KeyError(f"Bài kiểm tra '{assignment_id}' hiện đã đóng.")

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
        post_submit_hook: Optional[Callable[[str, str, dict[str, Any]], None]] = None,
    ) -> None:
        """Hiển thị giao diện Kiểm tra Định chuẩn Pre-test / Post-test trên Streamlit."""
        import streamlit as st

        self.vault.reload_if_changed()
        st.markdown("### 🧪 Kiểm tra Định chuẩn Độc lập (Pre-test / Post-test)")
        st.caption(
            "Chế độ thi khóa 100% gợi ý Socratic & lời giải, sử dụng đồng hồ Server và tách biệt "
            "hoàn toàn khỏi điểm Elo luyện tập hàng ngày."
        )
        all_exam_assignments = [
            a
            for a in self.storage.list_assignments(active_only=False)
            if a["assessment_mode"] in VALID_EXAM_MODES
        ]
        assignments = [
            a
            for a in all_exam_assignments
            if a.get("active", False)
            or self.storage.get_exam_session(student_id, a["assignment_id"]) is not None
        ]
        if not assignments:
            st.info("Hiện chưa có bài kiểm tra Pre-test hoặc Post-test nào đang mở cho lớp.")
            return

        selected_aid = st.selectbox(
            "Chọn bài kiểm tra:",
            options=[a["assignment_id"] for a in assignments],
            format_func=lambda aid: next(
                (
                    f"[{a['assessment_mode']}] {a['title']} "
                    f"({max(1, a['time_limit_sec'] // 60)} phút · {len(a['item_uids'])} câu"
                    + ("" if a.get("active", False) else " · Đã đóng")
                    + ")"
                )
                for a in assignments
                if a["assignment_id"] == aid
            ),
            key=key_fn(student_id, "exam_select_aid"),
        )
        exam_body = st.empty()
        with exam_body.container():
            existing = self.storage.get_exam_session(student_id, selected_aid)
            if existing is None:
                sel_meta = next(
                    (a for a in assignments if a["assignment_id"] == selected_aid), None
                )
                if sel_meta is not None:
                    st.info(
                        f"📋 **{sel_meta['title']}** · Chế độ: `{sel_meta['assessment_mode']}` "
                        f"· Số lượng: **{len(sel_meta['item_uids'])} câu** "
                        f"· Thời gian: **{max(1, sel_meta['time_limit_sec'] // 60)} phút**."
                    )
                if st.button(
                    "▶️ Bắt đầu làm bài kiểm tra",
                    type="primary",
                    key=key_fn(student_id, f"start_exam_{selected_aid}"),
                ):
                    self.start_or_resume_exam(student_id, selected_aid)
                    st.rerun()
                return

            state = self.start_or_resume_exam(student_id, selected_aid)
            submit_btn_key = key_fn(student_id, f"exam_submit_{selected_aid}")
            if state["status"] == "IN_PROGRESS" and bool(
                st.session_state.get(submit_btn_key, False)
            ):
                submitted_drafts: dict[str, Any] = dict(state.get("answers") or {})
                for pub_it in state.get("public_items", []):
                    uid_it = pub_it.content_uid
                    if pub_it.loai_cau_hoi == "MCQ":
                        wk = key_fn(student_id, f"exam_ans_{selected_aid}_{uid_it}")
                        if wk in st.session_state and st.session_state[wk] is not None:
                            submitted_drafts[uid_it] = st.session_state[wk]
                    elif pub_it.loai_cau_hoi == "TRUE_FALSE":
                        prev_tf_raw = submitted_drafts.get(uid_it)
                        tf_map: dict[str, bool] = (
                            dict(prev_tf_raw) if isinstance(prev_tf_raw, Mapping) else {}
                        )
                        for sub_k in sorted(pub_it.tf_statements.keys()):
                            wk_sub = key_fn(
                                student_id,
                                f"exam_ans_{selected_aid}_{uid_it}_{sub_k}",
                            )
                            if (
                                wk_sub in st.session_state
                                and st.session_state[wk_sub] is not None
                            ):
                                tf_map[sub_k] = st.session_state[wk_sub] == "Đúng"
                        if tf_map:
                            submitted_drafts[uid_it] = tf_map
                    elif pub_it.loai_cau_hoi == "SHORT_ANSWER":
                        wk = key_fn(student_id, f"exam_ans_{selected_aid}_{uid_it}")
                        if wk in st.session_state:
                            sv = str(st.session_state[wk] or "")
                            if sv.strip():
                                submitted_drafts[uid_it] = sv.strip()
                            elif uid_it in submitted_drafts:
                                submitted_drafts[uid_it] = ""
                    elif pub_it.loai_cau_hoi == "ESSAY_CODE":
                        wk = key_fn(student_id, f"exam_ans_{selected_aid}_{uid_it}")
                        if wk in st.session_state:
                            sv = str(st.session_state[wk] or "")
                            if sv.strip():
                                submitted_drafts[uid_it] = sv
                            elif uid_it in submitted_drafts:
                                submitted_drafts[uid_it] = ""
                self.submit_exam(student_id, selected_aid, answers=submitted_drafts)
                state = self.start_or_resume_exam(student_id, selected_aid)

            if state["status"] in ("SUBMITTED", "TIMEOUT_SUBMITTED"):
                st.success(
                    f"🏁 Đã nộp bài ({state['status']}) · Mã đề: `{state['exam_code']}` "
                    f"· Điểm đạt được: **{state['total_score_10']:.2f} / 10.00**"
                )
                if (
                    post_submit_hook is not None
                    and str(state.get("assessment_mode", "")).upper() == "POST_TEST"
                ):
                    post_submit_hook(student_id, selected_aid, state)
                return

            rem_min = int(state["remaining_sec"]) // 60
            rem_sec = int(state["remaining_sec"]) % 60
            st.warning(
                f"⏱️ Mã đề: `{state['exam_code']}` · Thời gian còn lại (Server): "
                f"**{rem_min:02d}:{rem_sec:02d}** · Gợi ý Socratic: **ĐÃ KHÓA**"
            )

            saved_answers: dict[str, Any] = dict(state.get("answers") or {})
            draft_answers: dict[str, Any] = dict(saved_answers)
            for idx, pub in enumerate(state.get("public_items", []), start=1):
                if pub.loai_cau_hoi == "ESSAY_CODE":
                    st.markdown(f"---\n**Câu {idx} ({pub.bai_hoc} · {pub.loai_cau_hoi}):**")
                    if pub.tinh_huong:
                        st.info(f"**Tình huống:** {pub.tinh_huong}")
                    if pub.yeu_cau_hoc_sinh:
                        st.markdown(f"**Yêu cầu:** {pub.yeu_cau_hoc_sinh}")
                    elif pub.stem:
                        st.markdown(pub.stem)
                    if pub.entry_function:
                        st.caption(f"Tên hàm bắt buộc: `{pub.entry_function}`")
                    if pub.input_var_names:
                        st.caption(f"Biến đầu vào kiểm thử: `{', '.join(pub.input_var_names)}`")
                    if pub.visible_tests:
                        vis_rows = []
                        for tc in pub.visible_tests:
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
                                {
                                    "Test mẫu": tc.name,
                                    "Đầu vào mẫu": inp_str,
                                    "Đầu ra kỳ vọng": exp_str,
                                }
                            )
                        st.dataframe(vis_rows, use_container_width=True, hide_index=True)
                else:
                    st.markdown(
                        f"---\n**Câu {idx} ({pub.bai_hoc} · {pub.loai_cau_hoi}):** {pub.stem}"
                    )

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

                elif pub.loai_cau_hoi == "TRUE_FALSE":
                    st.caption(
                        "Quy chế 2025: 1 ý đúng = 0.10đ | 2 ý = 0.25đ | 3 ý = 0.50đ | 4 ý = 1.00đ"
                    )
                    prev_raw = draft_answers.get(pub.content_uid)
                    prev_tf = dict(prev_raw) if isinstance(prev_raw, Mapping) else {}
                    cur_tf: dict[str, bool] = {}
                    for sub_key in sorted(pub.tf_statements.keys()):
                        st.markdown(f"**{sub_key})** {pub.tf_statements[sub_key]}")
                        prev_sub = prev_tf.get(sub_key)
                        default_idx = (
                            0 if prev_sub is True else (1 if prev_sub is False else None)
                        )
                        sub_val = st.radio(
                            f"Nhận định câu {idx}.{sub_key}",
                            options=["Đúng", "Sai"],
                            horizontal=True,
                            index=default_idx,
                            label_visibility="collapsed",
                            key=key_fn(
                                student_id,
                                f"exam_ans_{selected_aid}_{pub.content_uid}_{sub_key}",
                            ),
                        )
                        if sub_val is not None:
                            cur_tf[sub_key] = sub_val == "Đúng"
                    if cur_tf:
                        draft_answers[pub.content_uid] = cur_tf

                elif pub.loai_cau_hoi == "SHORT_ANSWER":
                    val = st.text_input(
                        f"Trả lời ngắn câu {idx}:",
                        value=str(draft_answers.get(pub.content_uid, "")),
                        key=key_fn(student_id, f"exam_ans_{selected_aid}_{pub.content_uid}"),
                    )
                    if val.strip():
                        draft_answers[pub.content_uid] = val.strip()
                    elif pub.content_uid in saved_answers:
                        draft_answers[pub.content_uid] = ""

                elif pub.loai_cau_hoi == "ESSAY_CODE":
                    val = st.text_area(
                        f"Mã Python câu {idx}:",
                        value=str(draft_answers.get(pub.content_uid, "")),
                        height=160,
                        key=key_fn(student_id, f"exam_ans_{selected_aid}_{pub.content_uid}"),
                    )
                    if val.strip():
                        draft_answers[pub.content_uid] = val
                    elif pub.content_uid in saved_answers:
                        draft_answers[pub.content_uid] = ""

            draft_notice_key = key_fn(student_id, f"exam_saved_notice_{selected_aid}")
            saved_notice = st.session_state.pop(draft_notice_key, None)
            if saved_notice:
                st.success(saved_notice)

            c_save, c_sub = st.columns(2)
            with c_save:
                if st.button(
                    "💾 Lưu nháp bài làm",
                    key=key_fn(student_id, f"exam_save_{selected_aid}"),
                    use_container_width=True,
                ):
                    save_ts = _resolve_now_utc()
                    with self.storage.connection_scope():
                        for uid_k, ans_v in draft_answers.items():
                            self.save_draft_answer(
                                student_id, selected_aid, uid_k, ans_v, now_ts=save_ts
                            )
                    st.session_state[draft_notice_key] = "💾 Đã lưu nháp bài kiểm tra thành công."
                    st.rerun()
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

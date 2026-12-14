# -*- coding: utf-8 -*-
"""
MasteryEngine (`adaptive/mastery_engine.py` — Mục 5.4-D1, D2, D3):
Động cơ tính năng lực thành thạo 2 trục (`Bài 16–32` × 6 chỉ báo `NLc: CC1–CS3`):
1. Chuẩn hóa điểm thô `r_i in [0, 1]` trên cả 4 dạng đề 2025–2026:
   - `MCQ`: 1.0 hoặc 0.0.
   - `TRUE_FALSE`: thang bậc thang Bộ GD&ĐT 2025 (`0.0 / 0.10 / 0.25 / 0.50 / 1.00`).
   - `SHORT_ANSWER`: chuẩn hóa chuỗi + tương đương số học (`12` == `12.0`).
   - `ESSAY_CODE`: `0.80 * pass_ratio + 0.20 * ast_rubric_ratio` kèm Mũ Chống Gian lận
     (`passed_hidden == 0` -> khống chế `r_i <= 0.20` và gắn cờ `gaming_suspected`).
2. Hệ số phạt gợi ý chống thổi phồng năng lực (`Anti-Inflation`):
   `LAMBDA_BY_TIER = {0: 1.00, 1: 0.75, 2: 0.45, 3: 0.00}` (`m_i = r_i * lambda(t_i)`).
3. Bảo vệ Khởi động Lạnh (`Cold-Start Guard`): `n=0 -> UNASSESSED`, `n=1 -> LOW_CONFIDENCE`,
   `n>=2 -> ASSESSED` trên cửa sổ trượt `W=8`, trọng số suy giảm `0.85 ** age_j`,
   trọng số mức độ nhận thức `{"NB": 1.0, "TH": 1.2, "VD": 1.5}`, chỉ số `HDI(k) = mean(t_j / 3)`.
4. 4 dải năng lực: `CRITICAL_GAP` (`< 0.40`), `WEAK` (`[0.40, 0.60)`),
   `DEVELOPING` (`[0.60, 0.80)`), `MASTERED` (`M >= 0.80 and n >= 3 and hdi <= 0.35`).
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Optional, Sequence

from student_module.config import VALID_LESSONS, VALID_NLC_CODES
from student_module.data_access.storage import TelemetryStorage
from student_module.schemas.models import AttemptRecord, MasterySnapshot, utc_now_iso
from student_module.schemas.normalizer import SchemaNormalizer, normalize_lesson

LAMBDA_BY_TIER: dict[int, float] = {
    0: 1.00,
    1: 0.75,
    2: 0.45,
    3: 0.00,
}

COGNITIVE_WEIGHTS: dict[str, float] = {
    "NB": 1.0,
    "TH": 1.2,
    "VD": 1.5,
}

# Thang điểm bậc thang Bộ GD&ĐT 2025 cho câu Đúng/Sai 4 ý (`data/ma_tran_de.json:31–37`)
TF_STEP_SCORES: dict[int, float] = {
    0: 0.0,
    1: 0.10,
    2: 0.25,
    3: 0.50,
    4: 1.00,
}

RECENCY_DECAY: float = 0.85
SLIDING_WINDOW: int = 8
MASTERY_GAP_THRESHOLD: float = 0.60
CRITICAL_GAP_THRESHOLD: float = 0.40
MASTERED_MIN_SCORE: float = 0.80
MASTERED_MIN_ITEMS: int = 3
MASTERED_MAX_HDI: float = 0.35
COLD_START_MIN_ITEMS: int = 2


def _normalize_short_str(raw: str) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip()).lower()


def _try_parse_finite_float(raw: str) -> Optional[float]:
    cleaned = _normalize_short_str(raw).replace(",", ".")
    if not cleaned:
        return None
    try:
        val = float(cleaned)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


class MasteryEngine:
    """Động cơ chuẩn hóa điểm, tính thành thạo 2 trục và lưu ảnh chụp vào `TelemetryStorage`."""

    def __init__(
        self,
        storage: TelemetryStorage,
        normalizer: Optional[SchemaNormalizer] = None,
    ) -> None:
        self.storage = storage
        self.normalizer = normalizer

    # ------------------------------------------------------------------
    # D1. CHUẨN HÓA ĐIỂM THÔ r_i ∈ [0, 1] TRÊN 4 DẠNG ĐỀ 2025–2026
    # ------------------------------------------------------------------
    @staticmethod
    def normalize_mcq_score(selected: str, correct: str) -> float:
        """MCQ (0.25đ): 1.0 nếu chọn đúng phương án duy nhất, ngược lại 0.0."""
        sel = str(selected or "").strip().upper()[:1]
        cor = str(correct or "").strip().upper()[:1]
        return 1.0 if (sel and cor and sel == cor) else 0.0

    @staticmethod
    def normalize_true_false_score(
        student_map: Mapping[str, Any],
        truth_map: Mapping[str, bool],
    ) -> tuple[float, int, dict[str, bool]]:
        """
        TRUE_FALSE (1.0đ — Thang bậc thang MOET 2025: 0.0 / 0.10 / 0.25 / 0.50 / 1.00).
        Trả về `(raw_score, correct_count, per_subitem_correct)`.
        """
        per_item: dict[str, bool] = {}
        correct_cnt = 0
        for key in ("a", "b", "c", "d"):
            if key not in truth_map:
                continue
            truth = bool(truth_map[key])
            raw_val = student_map.get(key) if key in student_map else student_map.get(key.upper())
            if isinstance(raw_val, bool):
                stu_bool: Optional[bool] = raw_val
            elif raw_val is None:
                stu_bool = None
            else:
                low = str(raw_val).strip().lower()
                if low in ("true", "đúng", "dung", "đ", "d", "1"):
                    stu_bool = True
                elif low in ("false", "sai", "s", "0"):
                    stu_bool = False
                else:
                    stu_bool = None
            is_ok = stu_bool is not None and stu_bool == truth
            per_item[key] = is_ok
            if is_ok:
                correct_cnt += 1

        stepped_score = TF_STEP_SCORES.get(min(4, max(0, correct_cnt)), 0.0)
        return stepped_score, correct_cnt, per_item

    @staticmethod
    def normalize_short_answer_score(student_answer: str, expected_answer: str) -> float:
        """
        SHORT_ANSWER (0.5đ): 1.0 nếu khớp sau chuẩn hóa chuỗi (không phân biệt hoa/thường,
        khoảng trắng thừa) hoặc tương đương số học (vd: `12` == `12.0`), ngược lại 0.0.
        """
        stu_norm = _normalize_short_str(student_answer)
        exp_norm = _normalize_short_str(expected_answer)
        if not stu_norm or not exp_norm:
            return 0.0
        if stu_norm == exp_norm:
            return 1.0

        stu_num = _try_parse_finite_float(stu_norm)
        exp_num = _try_parse_finite_float(exp_norm)
        if stu_num is not None and exp_num is not None:
            if math.isclose(stu_num, exp_num, rel_tol=1e-4, abs_tol=1e-6):
                return 1.0
        return 0.0

    @staticmethod
    def normalize_essay_code_score(
        passed_visible: int,
        total_visible: int,
        passed_hidden: int,
        total_hidden: int,
        ast_rubric_ratio: float = 1.0,
    ) -> tuple[float, bool]:
        """
        ESSAY_CODE (1.0đ):
        `r_i = 0.80 * (passed_all / total_tests) + 0.20 * ast_rubric_ratio`.
        Mũ Chống Gian lận (Anti-Gaming Cap): nếu `total_hidden > 0` và `passed_hidden == 0`,
        khống chế cứng `r_i <= 0.20` và gắn `gaming_suspected = True` khi vượt test hiển thị.
        """
        pv = max(0, int(passed_visible))
        tv = max(0, int(total_visible))
        ph = max(0, int(passed_hidden))
        th = max(0, int(total_hidden))
        rubric = max(0.0, min(1.0, float(ast_rubric_ratio)))

        total_tests = tv + th
        passed_all = min(pv, tv) + min(ph, th)
        test_ratio = (passed_all / total_tests) if total_tests > 0 else 0.0
        raw_score = 0.80 * test_ratio + 0.20 * rubric

        gaming_suspected = False
        if th > 0 and ph == 0:
            raw_score = min(raw_score, 0.20)
            if pv > 0:
                gaming_suspected = True

        return round(max(0.0, min(1.0, raw_score)), 6), gaming_suspected

    # ------------------------------------------------------------------
    # D2. HỆ SỐ PHẠT GỢI Ý CHỐNG THỔI PHỒNG NĂNG LỰC
    # ------------------------------------------------------------------
    @staticmethod
    def compute_hint_adjusted_mastery(raw_score: float, tier_unlocked: int) -> float:
        """`m_i = r_i * lambda(t_i)` với `lambda = {0: 1.00, 1: 0.75, 2: 0.45, 3: 0.00}`."""
        clamped_score = max(0.0, min(1.0, float(raw_score)))
        tier = max(0, min(3, int(tier_unlocked)))
        return round(clamped_score * LAMBDA_BY_TIER[tier], 6)

    # ------------------------------------------------------------------
    # D3. PHÂN LOẠI 4 DẢI NĂNG LỰC & COLD-START GUARD
    # ------------------------------------------------------------------
    @staticmethod
    def classify_band(
        mastery_score: float, n_items: int, hdi: float
    ) -> tuple[str, str]:
        """
        Trả về `(band, confidence)`:
        - `n == 0`: `("UNASSESSED", "UNASSESSED")`
        - `n == 1`: `("LOW_CONFIDENCE", "LOW_CONFIDENCE")`
        - `n >= 2`: `confidence = "ASSESSED"`, `band` thuộc 4 dải:
          * `MASTERED`: `M >= 0.80 and n >= 3 and hdi <= 0.35`
          * `DEVELOPING`: `M >= 0.60` (hoặc `M >= 0.80` nhưng chưa đủ `n >= 3` hoặc `hdi > 0.35`)
          * `WEAK`: `0.40 <= M < 0.60`
          * `CRITICAL_GAP`: `M < 0.40`
        """
        n = int(n_items)
        if n <= 0:
            return "UNASSESSED", "UNASSESSED"
        if n < COLD_START_MIN_ITEMS:
            return "LOW_CONFIDENCE", "LOW_CONFIDENCE"

        m = float(mastery_score)
        h = float(hdi)
        if m >= MASTERED_MIN_SCORE and n >= MASTERED_MIN_ITEMS and h <= MASTERED_MAX_HDI:
            return "MASTERED", "ASSESSED"
        if m >= MASTERY_GAP_THRESHOLD:
            return "DEVELOPING", "ASSESSED"
        if m >= CRITICAL_GAP_THRESHOLD:
            return "WEAK", "ASSESSED"
        return "CRITICAL_GAP", "ASSESSED"

    def _dedupe_latest_per_item(
        self, attempts_newest_first: Sequence[AttemptRecord]
    ) -> list[AttemptRecord]:
        """
        Giữ trạng thái kết quả mới nhất của từng `content_uid` phân biệt (mới nhất trước),
        tránh phạt kép các lần thử trung gian trên cùng 1 câu hỏi và thực thi chuẩn
        Cold-Start Guard (`n_min = 2` câu phân biệt).
        """
        seen_uids: set[str] = set()
        deduped: list[AttemptRecord] = []
        for rec in attempts_newest_first:
            uid = str(rec.content_uid)
            if uid in seen_uids:
                continue
            seen_uids.add(uid)
            deduped.append(rec)
        return deduped

    def _resolve_nlc_for_record(self, rec: AttemptRecord) -> tuple[str, ...]:
        if rec.chi_bao_NLc:
            return rec.chi_bao_NLc
        if self.normalizer is not None:
            try:
                return self.normalizer.infer_nlc_indicators(rec.bai_hoc, rec.loai_cau_hoi)
            except Exception:
                return ()
        return ()

    def compute_axis_snapshot(
        self,
        student_pseudonym_id: str,
        axis_type: str,
        axis_key: str,
        attempts_newest_first: Sequence[AttemptRecord],
    ) -> MasterySnapshot:
        """
        Tính `MasterySnapshot` cho 1 khóa `axis_key` trên trục `lesson` hoặc `nlc`:
        - Cửa sổ trượt `W = 8` câu phân biệt gần nhất.
        - `w_j = 0.85 ** age_j`, `d_j in {NB: 1.0, TH: 1.2, VD: 1.5}`.
        - `HDI(k) = mean(t_j / 3.0)`.
        """
        deduped = self._dedupe_latest_per_item(attempts_newest_first)
        n_items = len(deduped)
        now = utc_now_iso()

        if n_items == 0:
            return MasterySnapshot(
                student_pseudonym_id=student_pseudonym_id,
                axis_type=axis_type,
                axis_key=axis_key,
                mastery_score=0.0,
                raw_pass_rate=0.0,
                hdi=0.0,
                n_items=0,
                band="UNASSESSED",
                confidence="UNASSESSED",
                updated_at=now,
            )

        window = deduped[:SLIDING_WINDOW]
        weighted_sum = 0.0
        weight_total = 0.0
        raw_sum = 0.0
        hdi_sum = 0.0

        for age_j, rec in enumerate(window):
            w_j = RECENCY_DECAY ** age_j
            d_j = COGNITIVE_WEIGHTS.get(str(rec.muc_do or "TH").strip().upper(), 1.2)
            tier = max(0, min(3, int(rec.tier_unlocked)))
            # Khóa cứng Tier 3 = 0.0 tín chỉ thành thạo
            m_j = 0.0 if tier >= 3 else max(0.0, min(1.0, float(rec.hint_adjusted_mastery)))
            weight = w_j * d_j
            weighted_sum += weight * m_j
            weight_total += weight
            raw_sum += max(0.0, min(1.0, float(rec.raw_score)))
            hdi_sum += tier / 3.0

        mastery_score = round(weighted_sum / weight_total, 6) if weight_total > 0.0 else 0.0
        raw_pass_rate = round(raw_sum / len(window), 6)
        hdi = round(hdi_sum / len(window), 6)
        band, confidence = self.classify_band(mastery_score, n_items, hdi)

        return MasterySnapshot(
            student_pseudonym_id=student_pseudonym_id,
            axis_type=axis_type,
            axis_key=axis_key,
            mastery_score=mastery_score,
            raw_pass_rate=raw_pass_rate,
            hdi=hdi,
            n_items=n_items,
            band=band,
            confidence=confidence,
            updated_at=window[0].created_at or now,
        )

    def recompute_student_mastery(
        self,
        student_pseudonym_id: str,
        persist: bool = True,
    ) -> dict[str, list[MasterySnapshot]]:
        """
        Tính lại toàn bộ 17 ảnh chụp trục `lesson` (`Bài 16–32`) và 6 ảnh chụp trục `nlc`
        (`CC1–CS3`) từ lịch sử làm bài và lưu vào bảng `mastery_snapshots` của SQLite.
        """
        attempts = self.storage.get_student_attempts(
            student_pseudonym_id, ascending=False
        )

        by_lesson: dict[str, list[AttemptRecord]] = {lesson: [] for lesson in VALID_LESSONS}
        by_nlc: dict[str, list[AttemptRecord]] = {code: [] for code in VALID_NLC_CODES}

        for rec in attempts:
            try:
                lesson = normalize_lesson(rec.bai_hoc)
            except ValueError:
                continue
            if lesson in by_lesson:
                by_lesson[lesson].append(rec)

            for code in self._resolve_nlc_for_record(rec):
                code_up = str(code).strip().upper()
                if code_up in by_nlc:
                    by_nlc[code_up].append(rec)

        lesson_snapshots: list[MasterySnapshot] = []
        for lesson in VALID_LESSONS:
            snap = self.compute_axis_snapshot(
                student_pseudonym_id=student_pseudonym_id,
                axis_type="lesson",
                axis_key=lesson,
                attempts_newest_first=by_lesson[lesson],
            )
            if persist:
                self.storage.upsert_mastery_snapshot(snap)
            lesson_snapshots.append(snap)

        nlc_snapshots: list[MasterySnapshot] = []
        for code in VALID_NLC_CODES:
            snap = self.compute_axis_snapshot(
                student_pseudonym_id=student_pseudonym_id,
                axis_type="nlc",
                axis_key=code,
                attempts_newest_first=by_nlc[code],
            )
            if persist:
                self.storage.upsert_mastery_snapshot(snap)
            nlc_snapshots.append(snap)

        return {
            "lesson": lesson_snapshots,
            "nlc": nlc_snapshots,
        }

    def has_recent_tier3(
        self,
        student_pseudonym_id: str,
        axis_type: str,
        axis_key: str,
        window: int = SLIDING_WINDOW,
    ) -> bool:
        """Kiểm tra học sinh có vừa mở Tầng 3 trong cửa sổ `window` câu gần nhất của trục `axis_key` không."""
        attempts = self.storage.get_student_attempts(
            student_pseudonym_id, ascending=False
        )
        matched: list[AttemptRecord] = []
        for rec in attempts:
            if axis_type == "lesson":
                try:
                    if normalize_lesson(rec.bai_hoc) == axis_key:
                        matched.append(rec)
                except ValueError:
                    continue
            elif axis_type == "nlc":
                if axis_key in self._resolve_nlc_for_record(rec):
                    matched.append(rec)

        deduped = self._dedupe_latest_per_item(matched)[:window]
        return any(int(rec.tier_unlocked) >= 3 for rec in deduped)

    def get_student_profile(
        self, student_pseudonym_id: str, refresh: bool = True
    ) -> dict[str, Any]:
        """Tổng hợp hồ sơ năng lực 2 trục phục vụ bảng điều khiển học sinh & báo cáo SPSS."""
        if refresh:
            computed = self.recompute_student_mastery(
                student_pseudonym_id, persist=True
            )
            lessons = computed["lesson"]
            nlc = computed["nlc"]
        else:
            lessons = self.storage.get_mastery_snapshots(
                student_pseudonym_id, axis_type="lesson"
            )
            nlc = self.storage.get_mastery_snapshots(
                student_pseudonym_id, axis_type="nlc"
            )

        assessed_lessons = [s for s in lessons if s.confidence == "ASSESSED"]
        weak_lessons = [s.axis_key for s in lessons if s.band in ("CRITICAL_GAP", "WEAK")]
        weak_nlc = [s.axis_key for s in nlc if s.band in ("CRITICAL_GAP", "WEAK")]
        overall_mastery = (
            round(
                sum(s.mastery_score for s in assessed_lessons) / len(assessed_lessons),
                4,
            )
            if assessed_lessons
            else 0.0
        )
        overall_hdi = (
            round(sum(s.hdi for s in assessed_lessons) / len(assessed_lessons), 4)
            if assessed_lessons
            else 0.0
        )

        return {
            "student_pseudonym_id": student_pseudonym_id,
            "lessons": lessons,
            "nlc": nlc,
            "weak_lessons": weak_lessons,
            "weak_nlc": weak_nlc,
            "overall_mastery": overall_mastery,
            "overall_hdi": overall_hdi,
            "assessed_lesson_count": len(assessed_lessons),
        }


__all__ = [
    "LAMBDA_BY_TIER",
    "COGNITIVE_WEIGHTS",
    "TF_STEP_SCORES",
    "RECENCY_DECAY",
    "SLIDING_WINDOW",
    "MASTERY_GAP_THRESHOLD",
    "CRITICAL_GAP_THRESHOLD",
    "MASTERED_MIN_SCORE",
    "MASTERED_MIN_ITEMS",
    "MASTERED_MAX_HDI",
    "COLD_START_MIN_ITEMS",
    "MasteryEngine",
]

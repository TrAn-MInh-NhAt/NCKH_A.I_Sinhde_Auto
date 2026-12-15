# -*- coding: utf-8 -*-
"""
MasteryEngine (`adaptive/mastery_engine.py` — AI-01, AI-02, NCKH-07, NCKH-08):
Động cơ ước lượng năng lực thành thạo 2 trục (`Bài 16–32` × 6 chỉ báo `NLc: CC1–CS3`):
1. Mô hình chính `elo_pelanek` — Educational Elo (Pelánek, 2016) có hiệu chỉnh đoán mò `P_guess(q)`:
   - `P_guess(MCQ) = 0.25`, `P_guess(TRUE_FALSE) = 0.0625`, `P_guess(SHORT_ANSWER) = 0.0`,
     `P_guess(ESSAY_CODE) = 0.0`.
   - Độ khó mức nhận thức `beta_i`: `NB = -0.8`, `TH = 0.0`, `VD = +0.9`.
   - Hệ số học giảm bất định `K(n) = K_init / (1 + a * n)` (`K_init = 0.80, a = 0.15`).
   - Suy giảm trí nhớ theo thời gian thực `Delta_t` (Ebbinghaus exponential decay về `theta_0 = 0.0`
     với chu kỳ bán rã `H = 14.0` ngày).
2. Mô hình đối chứng thực nghiệm:
   - `bkt`: `BayesianKnowledgeTracingEstimator` (`P(L0)=0.25, P(T)=0.20, P(S)=0.10, P(G)=P_guess`).
   - `heuristic_v1`: Trung bình trượt có trọng số cũ (dùng làm baseline đối조 ở Pha 5).
3. Cô lập tuyệt đối chế độ thi: chỉ tính trên các lượt `assessment_mode == 'PRACTICE'`,
   loại trừ `PRE_TEST` và `POST_TEST`; đọc `tier3_revealed` & `transfer_completed` từ bảng
   `sessions` mà không cần bản ghi `TIER3_REVEAL` giả trong bảng `attempts`.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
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

# Tham số Pelánek (2016) Educational Elo + Ebbinghaus Forgetting
ELO_GUESS_FLOOR: dict[str, float] = {
    "MCQ": 0.25,
    "TRUE_FALSE": 0.0625,
    "SHORT_ANSWER": 0.0,
    "ESSAY_CODE": 0.0,
}
ELO_GUESS_FLOOR_CONTINUOUS_TF: float = 0.30625

ELO_DIFFICULTY_BETA: dict[str, float] = {
    "NB": -0.8,
    "TH": 0.0,
    "VD": 0.9,
}

ELO_K_INIT: float = 0.80
ELO_UNCERTAINTY_DECAY_A: float = 0.15
FORGETTING_HALF_LIFE_DAYS: float = 14.0
FORGETTING_GAMMA: float = math.log(2.0) / FORGETTING_HALF_LIFE_DAYS
TIER3_TRANSFER_RECOVERY_CREDIT: float = 0.40

RECENCY_DECAY: float = 0.85
SLIDING_WINDOW: int = 8
MASTERY_GAP_THRESHOLD: float = 0.60
CRITICAL_GAP_THRESHOLD: float = 0.40
MASTERED_MIN_SCORE: float = 0.78
MASTERED_MIN_ITEMS: int = 3
MASTERED_MAX_HDI: float = 0.35
COLD_START_MIN_ITEMS: int = 2

VALID_MASTERY_MODELS: tuple[str, ...] = ("elo_pelanek", "bkt", "heuristic_v1")


def _normalize_short_str(raw: str) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip()).lower()


def _try_parse_finite_float(raw: str) -> Optional[float]:
    cleaned = _normalize_short_str(raw)
    if not cleaned:
        return None
    if "." not in cleaned and re.match(r"^[+-]?\d+,\d+$", cleaned):
        cleaned = cleaned.replace(",", ".")
    elif "," in cleaned:
        return None
    try:
        val = float(cleaned)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def parse_iso_utc(ts: Optional[str | datetime]) -> Optional[datetime]:
    """Chuyển chuỗi ISO-8601 UTC sang đối tượng `datetime` có timezone UTC."""
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
    raw = str(ts).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def compute_delta_days(
    earlier_ts: Optional[str | datetime],
    later_ts: Optional[str | datetime],
) -> float:
    """Tính khoảng cách thời gian thực `Delta_t` (đơn vị: ngày, `>= 0.0`)."""
    t0 = parse_iso_utc(earlier_ts)
    t1 = parse_iso_utc(later_ts)
    if t0 is None or t1 is None:
        return 0.0
    diff_sec = (t1 - t0).total_seconds()
    return max(0.0, diff_sec / 86400.0)


def logistic_sigmoid(x: float) -> float:
    if x >= 35.0:
        return 1.0
    if x <= -35.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


def pelanek_expected_correct(
    theta: float,
    beta: float,
    p_guess: float,
) -> float:
    """
    Xác suất kỳ vọng trả lời đúng theo mô hình 3PL/Pelánek Elo:
    `P(correct | theta, beta) = P_guess + (1 - P_guess) * sigmoid(theta - beta)`.
    """
    g = max(0.0, min(0.95, float(p_guess)))
    return g + (1.0 - g) * logistic_sigmoid(float(theta) - float(beta))


class BayesianKnowledgeTracingEstimator:
    """
    Bộ ước lượng đối chứng BKT chuẩn (Corbett & Anderson, 1995) có hiệu chỉnh `P_guess(q)`
    và suy giảm theo thời gian `Delta_t` phục vụ thực nghiệm đối chiếu Pha 5 (`AI-01`).
    """

    def __init__(
        self,
        p_init: float = 0.25,
        p_transit: float = 0.20,
        p_slip: float = 0.10,
        half_life_days: float = FORGETTING_HALF_LIFE_DAYS,
    ) -> None:
        self.p_init = float(p_init)
        self.p_transit = float(p_transit)
        self.p_slip = float(p_slip)
        self.gamma = math.log(2.0) / max(0.1, float(half_life_days))

    def estimate_mastery(
        self,
        attempts_chronological: Sequence[AttemptRecord],
        *,
        as_of: Optional[str | datetime] = None,
    ) -> tuple[float, float, float]:
        """Trả về `(mastery_prob, equivalent_logit_theta, uncertainty)`."""
        if not attempts_chronological:
            return 0.0, 0.0, 1.0

        p_l = self.p_init
        prev_ts: Optional[str] = None
        for idx, rec in enumerate(attempts_chronological):
            if prev_ts is not None and rec.created_at:
                dt_days = compute_delta_days(prev_ts, rec.created_at)
                if dt_days > 0.0:
                    decay = math.exp(-self.gamma * dt_days)
                    p_l = self.p_init + (p_l - self.p_init) * decay
            if rec.created_at:
                prev_ts = rec.created_at

            q_type = str(rec.loai_cau_hoi or "MCQ").strip().upper()
            p_g = max(0.05, ELO_GUESS_FLOOR.get(q_type, 0.0))
            tier = max(0, min(3, int(rec.tier_unlocked)))
            y = 0.0 if tier >= 3 else max(0.0, min(1.0, float(rec.hint_adjusted_mastery)))

            denom_1 = p_l * (1.0 - self.p_slip) + (1.0 - p_l) * p_g
            post_1 = (p_l * (1.0 - self.p_slip) / denom_1) if denom_1 > 0 else p_l

            denom_0 = p_l * self.p_slip + (1.0 - p_l) * (1.0 - p_g)
            post_0 = (p_l * self.p_slip / denom_0) if denom_0 > 0 else p_l

            post = y * post_1 + (1.0 - y) * post_0
            # Chuyển tiếp học tập tỷ lệ với mức làm chủ không phụ thuộc gợi ý
            eff_transit = self.p_transit * (0.25 + 0.75 * y)
            p_l = post + (1.0 - post) * eff_transit
            p_l = max(1e-4, min(1.0 - 1e-4, p_l))

        if as_of is not None and prev_ts is not None:
            dt_now = compute_delta_days(prev_ts, as_of)
            if dt_now > 0.0:
                decay = math.exp(-self.gamma * dt_now)
                p_l = self.p_init + (p_l - self.p_init) * decay

        p_clamped = max(1e-4, min(1.0 - 1e-4, p_l))
        logit_theta = math.log(p_clamped / (1.0 - p_clamped))
        uncertainty = round(1.0 / (1.0 + 0.25 * len(attempts_chronological)), 6)
        return round(p_clamped, 6), round(logit_theta, 6), uncertainty


class MasteryEngine:
    """
    Động cơ chuẩn hóa điểm, ước lượng năng lực thành thạo 2 trục (Pelánek Elo / BKT / Heuristic)
    và lưu ảnh chụp batch vào `TelemetryStorage`.
    """

    def __init__(
        self,
        storage: TelemetryStorage,
        normalizer: Optional[SchemaNormalizer] = None,
        *,
        model_type: str = "elo_pelanek",
        half_life_days: float = FORGETTING_HALF_LIFE_DAYS,
    ) -> None:
        if model_type not in VALID_MASTERY_MODELS:
            raise ValueError(
                f"model_type '{model_type}' không hợp lệ. Hỗ trợ: {VALID_MASTERY_MODELS}"
            )
        self.storage = storage
        self.normalizer = normalizer
        self.model_type = model_type
        self.half_life_days = max(0.1, float(half_life_days))
        self.gamma = math.log(2.0) / self.half_life_days
        self.bkt_estimator = BayesianKnowledgeTracingEstimator(
            half_life_days=self.half_life_days
        )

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
            raw_val = (
                student_map.get(key)
                if key in student_map
                else student_map.get(key.upper())
            )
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
        SHORT_ANSWER (0.5đ): 1.0 nếu khớp sau chuẩn hóa chuỗi hoặc tương đương số học
        (bao gồm dấu phẩy thập phân tiếng Việt `"12,5"` == `"12.5"`).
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
        Fail-closed `0.0` nếu `total_tests == 0` (`AG-01`).
        Mũ Chống Gian lận: nếu `total_hidden > 0` và `passed_hidden == 0`,
        khống chế cứng `r_i <= 0.20` và gắn `gaming_suspected = True` khi vượt test hiển thị.
        """
        pv = max(0, int(passed_visible))
        tv = max(0, int(total_visible))
        ph = max(0, int(passed_hidden))
        th = max(0, int(total_hidden))
        rubric = max(0.0, min(1.0, float(ast_rubric_ratio)))

        total_tests = tv + th
        if total_tests <= 0:
            return 0.0, False

        passed_all = min(pv, tv) + min(ph, th)
        test_ratio = passed_all / total_tests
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
          * `MASTERED`: `M >= MASTERED_MIN_SCORE (0.78) and n >= 3 and hdi <= 0.35`
          * `DEVELOPING`: `M >= 0.60`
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
        Giữ trạng thái kết quả mới nhất của từng `content_uid` phân biệt (mới nhất trước).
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
                return self.normalizer.infer_nlc_indicators(
                    rec.bai_hoc, rec.loai_cau_hoi
                )
            except Exception:
                return ()
        return ()

    def _compute_pelanek_elo(
        self,
        attempts_chronological: Sequence[AttemptRecord],
        *,
        as_of: Optional[str | datetime] = None,
    ) -> tuple[float, float, float]:
        """
        Tính `(mastery_score, elo_theta_decayed, elo_uncertainty)` theo Pelánek (2016) + Ebbinghaus `Delta_t`:
        - Duyệt theo thứ tự thời gian tăng dần `t_1 <= t_2 <= ... <= t_n`.
        - Giữa hai lần làm bài có khoảng cách `Delta_t_days`:
          `theta <- theta * exp(-gamma * Delta_t_days)`.
        - Cập nhật:
          `K(n) = K_init / (1 + a * n)`
          `P_exp = P_guess(q) + (1 - P_guess(q)) * sigmoid(theta - beta_i)`
          `theta <- theta + K(n) * (y - P_exp)`.
        - Suy giảm đến thời điểm truy vấn `as_of` (nếu có).
        """
        theta = 0.0
        prev_ts: Optional[str] = None

        for step_n, rec in enumerate(attempts_chronological):
            if prev_ts is not None and rec.created_at:
                dt_days = compute_delta_days(prev_ts, rec.created_at)
                if dt_days > 0.0:
                    theta *= math.exp(-self.gamma * dt_days)
            if rec.created_at:
                prev_ts = rec.created_at

            q_type = str(rec.loai_cau_hoi or "MCQ").strip().upper()
            diff = str(rec.muc_do or "TH").strip().upper()
            p_guess = ELO_GUESS_FLOOR.get(q_type, 0.0)
            beta = ELO_DIFFICULTY_BETA.get(diff, 0.0)

            tier = max(0, min(3, int(rec.tier_unlocked)))
            y_obs = (
                0.0
                if tier >= 3
                else max(0.0, min(1.0, float(rec.hint_adjusted_mastery)))
            )

            p_exp = pelanek_expected_correct(theta, beta, p_guess)
            k_step = ELO_K_INIT / (1.0 + ELO_UNCERTAINTY_DECAY_A * step_n)
            theta += k_step * (y_obs - p_exp)

        if as_of is not None and prev_ts is not None:
            dt_now = compute_delta_days(prev_ts, as_of)
            if dt_now > 0.0:
                theta *= math.exp(-self.gamma * dt_now)

        mastery_score = round(logistic_sigmoid(theta), 6)
        uncertainty = round(
            1.0 / (1.0 + ELO_UNCERTAINTY_DECAY_A * len(attempts_chronological)), 6
        )
        return mastery_score, round(theta, 6), uncertainty

    def _compute_heuristic_v1(
        self, deduped_newest_first: Sequence[AttemptRecord]
    ) -> tuple[float, float, float]:
        """Mô hình heuristic trượt W=8 phiên bản v1 (lưu giữ để đối chứng thực nghiệm Pha 5)."""
        window = deduped_newest_first[:SLIDING_WINDOW]
        weighted_sum = 0.0
        weight_total = 0.0
        for age_j, rec in enumerate(window):
            w_j = RECENCY_DECAY ** age_j
            d_j = COGNITIVE_WEIGHTS.get(str(rec.muc_do or "TH").strip().upper(), 1.2)
            tier = max(0, min(3, int(rec.tier_unlocked)))
            m_j = (
                0.0
                if tier >= 3
                else max(0.0, min(1.0, float(rec.hint_adjusted_mastery)))
            )
            weight = w_j * d_j
            weighted_sum += weight * m_j
            weight_total += weight
        m = round(weighted_sum / weight_total, 6) if weight_total > 0.0 else 0.0
        m_clamped = max(1e-4, min(1.0 - 1e-4, m))
        eq_theta = round(math.log(m_clamped / (1.0 - m_clamped)), 6)
        unc = round(1.0 / (1.0 + 0.15 * len(deduped_newest_first)), 6)
        return m, eq_theta, unc

    def compute_axis_snapshot(
        self,
        student_pseudonym_id: str,
        axis_type: str,
        axis_key: str,
        attempts_newest_first: Sequence[AttemptRecord],
        *,
        as_of: Optional[str | datetime] = None,
    ) -> MasterySnapshot:
        """
        Tính `MasterySnapshot` cho 1 khóa `axis_key` trên trục `lesson` hoặc `nlc`.
        Mặc định dùng Pelánek (2016) Educational Elo + Ebbinghaus `Delta_t` (`as_of` mặc định là
        thời điểm hiện tại UTC nếu không truyền, để phản ánh suy giảm trí nhớ thực tế).
        """
        # Chỉ nhận các lượt PRACTICE (chốt chặn bảo vệ kép chống nhiễm PRE_TEST/POST_TEST)
        practice_only = [
            rec
            for rec in attempts_newest_first
            if str(getattr(rec, "assessment_mode", "PRACTICE") or "PRACTICE").upper()
            == "PRACTICE"
        ]
        deduped = self._dedupe_latest_per_item(practice_only)
        n_items = len(deduped)
        now = utc_now_iso()
        effective_as_of: str | datetime = as_of if as_of is not None else now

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
                elo_rating=0.0,
                elo_uncertainty=1.0,
            )

        # Thống kê raw_pass_rate và HDI trên cửa sổ gần nhất
        window = deduped[:SLIDING_WINDOW]
        raw_sum = sum(max(0.0, min(1.0, float(rec.raw_score))) for rec in window)
        hdi_sum = sum(max(0, min(3, int(rec.tier_unlocked))) / 3.0 for rec in window)
        raw_pass_rate = round(raw_sum / len(window), 6)
        hdi = round(hdi_sum / len(window), 6)

        # Thứ tự thời gian tăng dần để chạy cập nhật chuỗi thời gian Elo / BKT
        chronological = list(reversed(deduped))

        if self.model_type == "elo_pelanek":
            mastery_score, elo_theta, elo_unc = self._compute_pelanek_elo(
                chronological, as_of=effective_as_of
            )
        elif self.model_type == "bkt":
            mastery_score, elo_theta, elo_unc = self.bkt_estimator.estimate_mastery(
                chronological, as_of=effective_as_of
            )
        else:
            mastery_score, elo_theta, elo_unc = self._compute_heuristic_v1(deduped)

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
            elo_rating=elo_theta,
            elo_uncertainty=elo_unc,
        )

    def recompute_student_mastery(
        self,
        student_pseudonym_id: str,
        persist: bool = True,
        *,
        as_of: Optional[str | datetime] = None,
    ) -> dict[str, list[MasterySnapshot]]:
        """
        Tính lại toàn bộ 17 ảnh chụp trục `lesson` (`Bài 16–32`) và 6 ảnh chụp trục `nlc`
        (`CC1–CS3`) từ lịch sử làm bài `PRACTICE` (tuyệt đối loại trừ `PRE_TEST`/`POST_TEST`)
        và ghi 23 bản ghi trong ĐÚNG 1 giao dịch batch SQLite (`STOR-01`, `NCKH-08`).
        """
        with self.storage.connection_scope():
            attempts = self.storage.get_student_attempts(
                student_pseudonym_id, ascending=False, assessment_mode="PRACTICE"
            )
            tier3_uids = self.storage.get_tier3_revealed_content_uids(
                student_pseudonym_id
            )
            transfer_completed_uids: set[str] = set()
            if hasattr(self.storage, "get_transfer_completed_source_uids"):
                transfer_completed_uids = set(
                    self.storage.get_transfer_completed_source_uids(
                        student_pseudonym_id
                    )
                )

            by_lesson: dict[str, list[AttemptRecord]] = {
                lesson: [] for lesson in VALID_LESSONS
            }
            by_nlc: dict[str, list[AttemptRecord]] = {
                code: [] for code in VALID_NLC_CODES
            }

            for rec in attempts:
                if rec.content_uid in tier3_uids:
                    if rec.content_uid in transfer_completed_uids:
                        # Đã hoàn thành bài chuyển giao đẳng cấu ở Tier 0 -> khôi phục 0.40 tín chỉ chuyển giao (SOC-02)
                        rec = AttemptRecord.from_dict(
                            {
                                **rec.to_dict(include_extended=True),
                                "tier_unlocked": 2,
                                "hint_adjusted_mastery": TIER3_TRANSFER_RECOVERY_CREDIT,
                                "hdi": round(2.0 / 3.0, 6),
                            }
                        )
                    elif int(rec.tier_unlocked) < 3:
                        rec = AttemptRecord.from_dict(
                            {
                                **rec.to_dict(include_extended=True),
                                "tier_unlocked": 3,
                                "hint_adjusted_mastery": 0.0,
                                "hdi": 1.0,
                            }
                        )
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
                    as_of=as_of,
                )
                lesson_snapshots.append(snap)

            nlc_snapshots: list[MasterySnapshot] = []
            for code in VALID_NLC_CODES:
                snap = self.compute_axis_snapshot(
                    student_pseudonym_id=student_pseudonym_id,
                    axis_type="nlc",
                    axis_key=code,
                    attempts_newest_first=by_nlc[code],
                    as_of=as_of,
                )
                nlc_snapshots.append(snap)

            if persist:
                self.storage.upsert_mastery_snapshots_batch(
                    lesson_snapshots + nlc_snapshots
                )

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
        with self.storage.connection_scope():
            attempts = self.storage.get_student_attempts(
                student_pseudonym_id, ascending=False, assessment_mode="PRACTICE"
            )
            tier3_uids = self.storage.get_tier3_revealed_content_uids(
                student_pseudonym_id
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
        return any(
            int(rec.tier_unlocked) >= 3 or rec.content_uid in tier3_uids
            for rec in deduped
        )

    def get_student_profile(
        self,
        student_pseudonym_id: str,
        refresh: bool = True,
        *,
        as_of: Optional[str | datetime] = None,
    ) -> dict[str, Any]:
        """Tổng hợp hồ sơ năng lực 2 trục phục vụ bảng điều khiển học sinh & báo cáo SPSS."""
        if refresh:
            computed = self.recompute_student_mastery(
                student_pseudonym_id, persist=True, as_of=as_of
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
            if not lessons or not nlc:
                computed = self.recompute_student_mastery(
                    student_pseudonym_id, persist=True, as_of=as_of
                )
                lessons = computed["lesson"]
                nlc = computed["nlc"]

        weak_lessons = [
            s.axis_key for s in lessons if s.band in ("CRITICAL_GAP", "WEAK")
        ]
        weak_nlc = [s.axis_key for s in nlc if s.band in ("CRITICAL_GAP", "WEAK")]

        return {
            "student_pseudonym_id": student_pseudonym_id,
            "model_type": self.model_type,
            "lessons": lessons,
            "nlc": nlc,
            "weak_lessons": weak_lessons,
            "weak_nlc": weak_nlc,
        }


__all__ = [
    "BayesianKnowledgeTracingEstimator",
    "COLD_START_MIN_ITEMS",
    "COGNITIVE_WEIGHTS",
    "CRITICAL_GAP_THRESHOLD",
    "ELO_DIFFICULTY_BETA",
    "ELO_GUESS_FLOOR",
    "ELO_GUESS_FLOOR_CONTINUOUS_TF",
    "ELO_K_INIT",
    "ELO_UNCERTAINTY_DECAY_A",
    "FORGETTING_GAMMA",
    "FORGETTING_HALF_LIFE_DAYS",
    "LAMBDA_BY_TIER",
    "MASTERED_MAX_HDI",
    "MASTERED_MIN_ITEMS",
    "MASTERED_MIN_SCORE",
    "MASTERY_GAP_THRESHOLD",
    "MasteryEngine",
    "RECENCY_DECAY",
    "SLIDING_WINDOW",
    "TF_STEP_SCORES",
    "TIER3_TRANSFER_RECOVERY_CREDIT",
    "VALID_MASTERY_MODELS",
    "compute_delta_days",
    "logistic_sigmoid",
    "parse_iso_utc",
    "pelanek_expected_correct",
]

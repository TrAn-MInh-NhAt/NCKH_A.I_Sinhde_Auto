# -*- coding: utf-8 -*-
"""
Bộ kiểm thử tự động `PG-4` (`test_adaptive_mastery.py`):
- Chuẩn hóa điểm 4 dạng:
  * MOET 2025 `TRUE_FALSE` bậc thang (`3/4` ý = `0.50 < 0.60`, `2/4` = `0.25`, `1/4` = `0.10`).
  * `SHORT_ANSWER` chuẩn hóa chuỗi + tương đương số học (`12` == `12.0`).
  * `ESSAY_CODE` Mũ Chống Gian lận (`passed_hidden == 0` -> `raw_score <= 0.20` & `gaming_suspected=True`).
- Hệ số phạt gợi ý:
  * Tầng 3 (`lambda(3) = 0.00`) cho `0.0` tín chỉ thành thạo.
  * Tầng 2 (`lambda(2) = 0.45 < 0.60`) giữ bài ở dưới ngưỡng 60% (`WEAK`).
- Bảo vệ Khởi động Lạnh (`Cold-Start Guard`):
  * `n=0 -> UNASSESSED`, `n=1 -> LOW_CONFIDENCE`, `n>=2 -> ASSESSED`.
- Cửa sổ trượt `W=8`, trọng số suy giảm `0.85 ** age_j`, trọng số nhận thức `NB=1.0, TH=1.2, VD=1.5`.
- Chỉ số `HDI` và điều kiện `MASTERED` (`M >= 0.80 and n >= 3 and hdi <= 0.35`).
- Bộ trộn `AdaptiveRecommender`:
  * Gói Chẩn đoán Khởi đầu (`6–8` câu phủ đủ 6 `NLc` + 4 cụm bài).
  * Bộ luyện tập thích ứng `60/20/20` (`6` GAP_REMEDIATION, `2` DIAGNOSTIC, `2` CONSOLIDATION),
    ưu tiên bài nền tảng tiên quyết (`prereq_boost`), `Tier3_recent`, thang ZPD, và
    cấm lặp lại `item_id` trong 10 lượt gần nhất!
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from student_module.adaptive.mastery_engine import (
    COGNITIVE_WEIGHTS,
    LAMBDA_BY_TIER,
    RECENCY_DECAY,
    MasteryEngine,
)
from student_module.adaptive.recommender import AdaptiveRecommender, compute_gap_priority
from student_module.config import VALID_LESSONS, VALID_NLC_CODES, StudentModuleConfig
from student_module.data_access.question_vault import QuestionVault, atomic_write_json
from student_module.data_access.storage import TelemetryStorage
from student_module.schemas.models import AttemptRecord
from student_module.schemas.normalizer import SchemaNormalizer

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
MA_TRAN_PATH = REPO_ROOT / "data" / "ma_tran_de.json"
GLOSSARY_PATH = REPO_ROOT / "data" / "grounded_glossary.json"
CHROMA_SQLITE_PATH = REPO_ROOT / "data" / "chroma_db_v2" / "chroma.sqlite3"


def _build_rich_practice_seed() -> list[dict[str, Any]]:
    """Tạo kho luyện tập tổng hợp phủ đủ 17 bài (Bài 16–32), 3 mức NB/TH/VD, 4 dạng và 6 NLc."""
    records: list[dict[str, Any]] = []
    diffs = ("NB", "TH", "VD")
    qtypes = ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE")
    counter = 0

    for lesson_num in range(16, 33):
        bai_hoc = f"Bài {lesson_num}"
        # Tạo 4 câu mỗi bài (phủ đủ NB, TH, VD và đa dạng loại câu hỏi) -> 68 câu
        for idx in range(4):
            counter += 1
            muc_do = diffs[idx % 3]
            qtype = qtypes[(lesson_num + idx) % 4]
            item_id = f"P_AD_{counter:03d}"
            bp_id = f"BP_B{lesson_num}_{qtype}_{idx}"

            if qtype == "MCQ":
                q_json: dict[str, Any] = {
                    "cau_hoi": f"[{bai_hoc} #{idx}] Câu hỏi trắc nghiệm số {counter} mức {muc_do} về Python 10?",
                    "A": f"Phương án đúng A cho {bai_hoc} #{counter}",
                    "B": f"Phương án nhiễu B cho {bai_hoc} #{counter}",
                    "C": f"Phương án nhiễu C cho {bai_hoc} #{counter}",
                    "D": f"Phương án nhiễu D cho {bai_hoc} #{counter}",
                    "dap_an": "A",
                }
            elif qtype == "TRUE_FALSE":
                q_json = {
                    "cau_hoi_chung": f"[{bai_hoc} #{idx}] Xét đoạn mã Python ví dụ số {counter} mức {muc_do}:",
                    "a": f"Mệnh đề a của {bai_hoc} #{counter}",
                    "b": f"Mệnh đề b của {bai_hoc} #{counter}",
                    "c": f"Mệnh đề c của {bai_hoc} #{counter}",
                    "d": f"Mệnh đề d của {bai_hoc} #{counter}",
                    "dap_an_a": True,
                    "dap_an_b": False,
                    "dap_an_c": True,
                    "dap_an_d": False,
                }
            elif qtype == "SHORT_ANSWER":
                q_json = {
                    "cau_hoi": f"[{bai_hoc} #{idx}] Tính kết quả ngắn của bài tập {counter} ({muc_do}).",
                    "dap_an_ngan": str(counter * 2),
                }
            else:
                q_json = {
                    "tinh_huong": f"[{bai_hoc} #{idx}] Tình huống lập trình số {counter} ({muc_do}).",
                    "yeu_cau_hoc_sinh": f"Viết đoạn mã Python giải bài {counter} cho {bai_hoc}.",
                    "dap_an_mau": f"n = {counter}\nprint(n * 2)",
                }

            records.append(
                {
                    "id": item_id,
                    "blueprint_id": bp_id,
                    "bai_hoc": bai_hoc,
                    "muc_do": muc_do,
                    "loai_cau_hoi": qtype,
                    "question_json": q_json,
                }
            )
    return records


def _make_attempt(
    attempt_id: str,
    pid: str,
    content_uid: str,
    item_id: str,
    bai_hoc: str,
    muc_do: str,
    raw_score: float,
    tier_unlocked: int,
    nlc: tuple[str, ...] = ("CC4",),
    loai_cau_hoi: str = "MCQ",
    blueprint_id: str = "",
    created_at: str = "2026-12-14T10:00:00Z",
) -> AttemptRecord:
    adj = MasteryEngine.compute_hint_adjusted_mastery(raw_score, tier_unlocked)
    return AttemptRecord(
        attempt_id=attempt_id,
        student_pseudonym_id=pid,
        content_uid=content_uid,
        item_id=item_id,
        blueprint_id=blueprint_id,
        bai_hoc=bai_hoc,
        chi_bao_NLc_json=list(nlc),
        muc_do=muc_do,
        loai_cau_hoi=loai_cau_hoi,
        attempt_seq=1,
        ast_delta=1,
        tier_unlocked=tier_unlocked,
        sandbox_status="PASS" if raw_score >= 1.0 else "WRONG_ANSWER",
        raw_score=raw_score,
        hint_adjusted_mastery=adj,
        hdi=round(tier_unlocked / 3.0, 4),
        created_at=created_at,
    )


class TestMasteryEngine(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.storage = TelemetryStorage(self.tmp / "telemetry.db")
        self.normalizer = SchemaNormalizer(MA_TRAN_PATH, GLOSSARY_PATH)
        self.engine = MasteryEngine(self.storage, normalizer=self.normalizer)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_raw_score_normalization_all_4_types(self) -> None:
        """Kiểm thử chuẩn hóa điểm 4 dạng đề (MOET 2025 TF 3/4 = 0.50 < 0.60, Anti-Gaming Cap <= 0.20)."""
        # MCQ
        self.assertEqual(self.engine.normalize_mcq_score("a", "A"), 1.0)
        self.assertEqual(self.engine.normalize_mcq_score("B", "A"), 0.0)

        # TRUE_FALSE bậc thang Bộ GD&ĐT 2025
        truth = {"a": True, "b": False, "c": True, "d": False}
        s0, c0, _ = self.engine.normalize_true_false_score(
            {"a": False, "b": True, "c": False, "d": True}, truth
        )
        self.assertEqual((s0, c0), (0.0, 0))
        s1, c1, _ = self.engine.normalize_true_false_score(
            {"a": True, "b": True, "c": False, "d": True}, truth
        )
        self.assertEqual((s1, c1), (0.10, 1))
        s2, c2, _ = self.engine.normalize_true_false_score(
            {"a": True, "b": False, "c": False, "d": True}, truth
        )
        self.assertEqual((s2, c2), (0.25, 2))
        s3, c3, _ = self.engine.normalize_true_false_score(
            {"a": True, "b": False, "c": True, "d": True}, truth
        )
        self.assertEqual((s3, c3), (0.50, 3))
        self.assertLess(s3, 0.60)  # 3/4 = 0.50 < 0.60 kích hoạt ôn tập đúng lỗ hổng!
        s4, c4, _ = self.engine.normalize_true_false_score(truth, truth)
        self.assertEqual((s4, c4), (1.00, 4))

        # SHORT_ANSWER
        self.assertEqual(self.engine.normalize_short_answer_score("  12.0 ", "12"), 1.0)
        self.assertEqual(self.engine.normalize_short_answer_score("Python", " python "), 1.0)
        self.assertEqual(self.engine.normalize_short_answer_score("13", "12"), 0.0)

        # ESSAY_CODE: công thức chuẩn + Anti-Gaming Cap
        r_full, g_full = self.engine.normalize_essay_code_score(1, 1, 3, 3, 1.0)
        self.assertEqual(r_full, 1.0)
        self.assertFalse(g_full)

        # Hardcode pass visible (1/1) nhưng rớt toàn bộ hidden (0/3) -> cap <= 0.20 & gaming_suspected=True
        r_game, g_game = self.engine.normalize_essay_code_score(1, 1, 0, 3, 1.0)
        self.assertLessEqual(r_game, 0.20)
        self.assertTrue(g_game)

    def test_hint_penalty_tier3_zero_and_tier2_below_60(self) -> None:
        """Tầng 3 cho 0.0 tín chỉ thành thạo; Tầng 2 = 0.45 < 0.60 giữ trạng thái WEAK."""
        self.assertEqual(self.engine.compute_hint_adjusted_mastery(1.0, 0), 1.00)
        self.assertEqual(self.engine.compute_hint_adjusted_mastery(1.0, 1), 0.75)
        self.assertEqual(self.engine.compute_hint_adjusted_mastery(1.0, 2), 0.45)
        self.assertEqual(self.engine.compute_hint_adjusted_mastery(1.0, 3), 0.00)

        pid = "HS_PENALTY_01"
        # 2 câu Bài 19 đều mở Tầng 3 -> M = 0.0 (CRITICAL_GAP)
        self.storage.record_attempt(
            _make_attempt("A1", pid, "U1", "I1", "Bài 19", "TH", 1.0, 3, created_at="2026-12-14T10:01:00Z")
        )
        self.storage.record_attempt(
            _make_attempt("A2", pid, "U2", "I2", "Bài 19", "TH", 1.0, 3, created_at="2026-12-14T10:02:00Z")
        )
        # 2 câu Bài 20 đều cần Tầng 2 -> M = 0.45 < 0.60 (WEAK)
        self.storage.record_attempt(
            _make_attempt("A3", pid, "U3", "I3", "Bài 20", "TH", 1.0, 2, created_at="2026-12-14T10:03:00Z")
        )
        self.storage.record_attempt(
            _make_attempt("A4", pid, "U4", "I4", "Bài 20", "TH", 1.0, 2, created_at="2026-12-14T10:04:00Z")
        )
        # 2 câu Bài 21 đều đúng 3/4 TRUE_FALSE không gợi ý -> M = 0.50 < 0.60 (WEAK)
        self.storage.record_attempt(
            _make_attempt("A5", pid, "U5", "I5", "Bài 21", "TH", 0.50, 0, loai_cau_hoi="TRUE_FALSE", created_at="2026-12-14T10:05:00Z")
        )
        self.storage.record_attempt(
            _make_attempt("A6", pid, "U6", "I6", "Bài 21", "TH", 0.50, 0, loai_cau_hoi="TRUE_FALSE", created_at="2026-12-14T10:06:00Z")
        )

        res = self.engine.recompute_student_mastery(pid, persist=True)
        by_lesson = {s.axis_key: s for s in res["lesson"]}

        self.assertEqual(by_lesson["Bài 19"].mastery_score, 0.0)
        self.assertEqual(by_lesson["Bài 19"].band, "CRITICAL_GAP")
        self.assertAlmostEqual(by_lesson["Bài 20"].mastery_score, 0.45, places=4)
        self.assertEqual(by_lesson["Bài 20"].band, "WEAK")
        self.assertAlmostEqual(by_lesson["Bài 21"].mastery_score, 0.50, places=4)
        self.assertEqual(by_lesson["Bài 21"].band, "WEAK")

    def test_cold_start_guard_and_mastered_hdi_condition(self) -> None:
        """Kiểm thử Cold-Start Guard (n<2) và điều kiện MASTERED (M>=0.80, n>=3, HDI<=0.35)."""
        pid = "HS_COLD_01"
        # Bài 16: 0 câu -> UNASSESSED
        # Bài 17: 1 câu (thậm chí nộp lại cùng UID) -> vẫn n=1 -> LOW_CONFIDENCE
        self.storage.record_attempt(
            _make_attempt("C1", pid, "UID_B17_1", "I17_1", "Bài 17", "NB", 0.0, 0, created_at="2026-12-14T09:00:00Z")
        )
        self.storage.record_attempt(
            _make_attempt("C2", pid, "UID_B17_1", "I17_1", "Bài 17", "NB", 1.0, 1, created_at="2026-12-14T09:05:00Z")
        )

        # Bài 22: 2 câu đạt 1.0 (n=2 < 3) -> DEVELOPING chứ chưa MASTERED
        for i in range(2):
            self.storage.record_attempt(
                _make_attempt(f"C22_{i}", pid, f"U22_{i}", f"I22_{i}", "Bài 22", "TH", 1.0, 0, created_at=f"2026-12-14T10:0{i}:00Z")
            )

        # Bài 23: 3 câu đạt 1.0 ở Tầng 0 (M=1.0, n=3, HDI=0.0 <= 0.35) -> MASTERED
        for i in range(3):
            self.storage.record_attempt(
                _make_attempt(f"C23_{i}", pid, f"U23_{i}", f"I23_{i}", "Bài 23", "VD", 1.0, 0, created_at=f"2026-12-14T10:1{i}:00Z")
            )

        # Kiểm tra trực tiếp classify_band khi M=0.85, n=3 nhưng HDI=0.40 > 0.35 -> DEVELOPING (chưa MASTERED)
        band_high_hdi, conf = self.engine.classify_band(0.85, n_items=3, hdi=0.40)
        self.assertEqual(conf, "ASSESSED")
        self.assertEqual(band_high_hdi, "DEVELOPING")

        band_ok, _ = self.engine.classify_band(0.85, n_items=3, hdi=0.35)
        self.assertEqual(band_ok, "MASTERED")

        res = self.engine.recompute_student_mastery(pid, persist=True)
        by_lesson = {s.axis_key: s for s in res["lesson"]}
        self.assertEqual(by_lesson["Bài 16"].band, "UNASSESSED")
        self.assertEqual(by_lesson["Bài 16"].confidence, "UNASSESSED")
        self.assertEqual(by_lesson["Bài 17"].n_items, 1)
        self.assertEqual(by_lesson["Bài 17"].band, "LOW_CONFIDENCE")
        self.assertEqual(by_lesson["Bài 22"].band, "DEVELOPING")
        self.assertEqual(by_lesson["Bài 23"].band, "MASTERED")
        self.assertLessEqual(by_lesson["Bài 23"].hdi, 0.35)

    def test_sliding_window_w8_recency_and_cognitive_weighting(self) -> None:
        """Kiểm thử chính xác công thức cửa sổ trượt W=8, 0.85**age_j và trọng số NB/TH/VD."""
        pid = "HS_WINDOW_01"
        # Ghi 10 câu phân biệt cho Bài 24:
        # 2 câu cũ nhất (idx 0, 1) điểm 0.0 -> phải bị đẩy ra ngoài cửa sổ W=8!
        # 8 câu gần nhất (idx 2..9): xen kẽ NB(1.0), TH(1.2), VD(1.5) với điểm m khác nhau
        items_spec = [
            ("NB", 0.0, 0),  # sẽ bị loại ngoài W=8
            ("VD", 0.0, 0),  # sẽ bị loại ngoài W=8
            ("NB", 0.4, 0),  # age=7
            ("TH", 0.5, 0),  # age=6
            ("VD", 0.6, 0),  # age=5
            ("NB", 0.7, 0),  # age=4
            ("TH", 0.8, 0),  # age=3
            ("VD", 0.9, 0),  # age=2
            ("TH", 1.0, 1),  # age=1 -> m = 0.75
            ("VD", 1.0, 0),  # age=0 (mới nhất) -> m = 1.0
        ]
        for idx, (diff, raw, tier) in enumerate(items_spec):
            self.storage.record_attempt(
                _make_attempt(
                    f"W_{idx}",
                    pid,
                    f"UW_{idx}",
                    f"IW_{idx}",
                    "Bài 24",
                    diff,
                    raw,
                    tier,
                    created_at=f"2026-12-14T10:{idx:02d}:00Z",
                )
            )

        # Tính tay chính xác trên 8 câu gần nhất (mới nhất trước -> age 0..7)
        window_spec = list(reversed(items_spec[2:]))
        num = 0.0
        den = 0.0
        hdi_sum = 0.0
        for age, (diff, raw, tier) in enumerate(window_spec):
            w = RECENCY_DECAY ** age
            d = COGNITIVE_WEIGHTS[diff]
            m = raw * LAMBDA_BY_TIER[tier]
            num += w * d * m
            den += w * d
            hdi_sum += tier / 3.0
        expected_m = round(num / den, 6)
        expected_hdi = round(hdi_sum / 8.0, 6)

        res = self.engine.recompute_student_mastery(pid, persist=True)
        b24 = {s.axis_key: s for s in res["lesson"]}["Bài 24"]
        self.assertEqual(b24.n_items, 10)
        self.assertAlmostEqual(b24.mastery_score, expected_m, places=5)
        self.assertAlmostEqual(b24.hdi, expected_hdi, places=5)


class TestAdaptiveRecommender(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        seed_path = self.tmp / "seed_practice_pack.json"
        atomic_write_json(seed_path, _build_rich_practice_seed())
        self.config = StudentModuleConfig(
            repo_root=self.tmp,
            seed_pack_path=seed_path,
            ma_tran_path=MA_TRAN_PATH,
            glossary_path=GLOSSARY_PATH,
            chroma_sqlite_path=CHROMA_SQLITE_PATH,
        )
        self.normalizer = SchemaNormalizer(MA_TRAN_PATH, GLOSSARY_PATH)
        self.vault = QuestionVault(self.config, normalizer=self.normalizer)
        self.storage = TelemetryStorage(self.config.telemetry_db_path)
        self.engine = MasteryEngine(self.storage, normalizer=self.normalizer)
        self.recommender = AdaptiveRecommender(self.vault, self.engine, self.storage)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_diagnostic_starter_pack_covers_6_nlc_and_4_clusters(self) -> None:
        """Học sinh mới (UNASSESSED) nhận Gói Chẩn đoán 6–8 câu phủ đủ 6 NLc và 4 cụm bài."""
        plan = self.recommender.build_adaptive_practice_set("HS_NEW_01", total_items=8)
        self.assertGreaterEqual(len(plan.items), 6)
        self.assertLessEqual(len(plan.items), 8)
        self.assertEqual(plan.diagnostic_ratio, 1.0)

        covered_nlc = {c for it in plan.items for c in it.public_item.chi_bao_NLc}
        self.assertEqual(covered_nlc, set(VALID_NLC_CODES))

        clusters_hit = set()
        for it in plan.items:
            num = int(it.public_item.bai_hoc.split()[-1])
            if 16 <= num <= 18:
                clusters_hit.add(0)
            elif 19 <= num <= 21:
                clusters_hit.add(1)
            elif 22 <= num <= 25:
                clusters_hit.add(2)
            else:
                clusters_hit.add(3)
        self.assertEqual(clusters_hit, {0, 1, 2, 3})

    def test_60_20_20_mixer_prereq_boost_and_10_item_no_repeat(self) -> None:
        """
        Kiểm thử bộ trộn 60/20/20:
        - `Bài 17` (cụm 0, nền tảng) và `Bài 26` (cụm 3, nâng cao) cùng yếu M=0.45 ->
          `Bài 17` nhận `prereq_boost = 1.0` nên xếp ưu tiên CAO HƠN `Bài 26`!
        - `Bài 19` có `CRITICAL_GAP` + `Tier3_recent` -> nhận thêm `+0.15` ưu tiên và ưu tiên ZPD `NB/TH`.
        - `Bài 22`, `Bài 23` đã `MASTERED` -> cung cấp 20% `CONSOLIDATION`.
        - Các bài còn lại `UNASSESSED` -> cung cấp 20% `DIAGNOSTIC`.
        - 10 `item_id` gần nhất tuyệt đối KHÔNG bị lặp lại trong đề xuất!
        """
        pid = "HS_ADAPT_01"
        all_pubs = self.vault.get_public_items()
        by_lesson: dict[str, list[Any]] = {}
        for pub in all_pubs:
            by_lesson.setdefault(pub.bai_hoc, []).append(pub)

        recent_used_item_ids: list[str] = []
        seq_ts = 0

        def _log(lesson: str, idx: int, raw: float, tier: int) -> None:
            nonlocal seq_ts
            seq_ts += 1
            pub = by_lesson[lesson][idx]
            recent_used_item_ids.append(pub.item_id)
            self.storage.record_attempt(
                _make_attempt(
                    f"AD_{seq_ts:02d}",
                    pid,
                    pub.content_uid,
                    pub.item_id,
                    pub.bai_hoc,
                    pub.muc_do,
                    raw,
                    tier,
                    nlc=pub.chi_bao_NLc,
                    loai_cau_hoi=pub.loai_cau_hoi,
                    blueprint_id=pub.blueprint_id,
                    created_at=f"2026-12-14T11:{seq_ts:02d}:00Z",
                )
            )

        # 1. Bài 22 & Bài 23: MASTERED (mỗi bài 3 câu đạt 1.0 ở Tầng 0) -> nằm ở đầu (sẽ ngoài 10 item gần nhất)
        for i in range(3):
            _log("Bài 22", i, 1.0, 0)
        for i in range(3):
            _log("Bài 23", i, 1.0, 0)

        # 2. Bài 17 (Cụm 0, nền tảng) & Bài 26 (Cụm 3, nâng cao): cùng M = 0.45 (WEAK, 2 câu Tầng 2)
        _log("Bài 17", 0, 1.0, 2)
        _log("Bài 17", 1, 1.0, 2)
        _log("Bài 26", 0, 1.0, 2)
        _log("Bài 26", 1, 1.0, 2)

        # 3. Bài 19: CRITICAL_GAP + Tier3_recent (2 câu, có câu mở Tầng 3)
        _log("Bài 19", 0, 0.0, 0)
        _log("Bài 19", 1, 1.0, 3)

        # 4. Bài 20: WEAK (2 câu)
        _log("Bài 20", 0, 0.5, 0)
        _log("Bài 20", 1, 0.5, 0)

        # Kiểm tra xếp hạng Priority có prereq_boost:
        ranked = self.recommender.rank_weak_lessons(pid)
        ranked_map = {r["bai_hoc"]: r for r in ranked}
        self.assertEqual(ranked_map["Bài 17"]["prereq_boost"], 1.0)
        self.assertEqual(ranked_map["Bài 26"]["prereq_boost"], 0.0)
        self.assertGreater(
            ranked_map["Bài 17"]["priority_score"],
            ranked_map["Bài 26"]["priority_score"],
        )
        self.assertTrue(ranked_map["Bài 19"]["tier3_recent"])
        self.assertAlmostEqual(
            ranked_map["Bài 19"]["priority_score"],
            compute_gap_priority(0.0, True, 1.0),
            places=4,
        )

        # Xây dựng bộ luyện tập 10 câu -> kiểm tra đúng tỷ lệ 60/20/20 và cấm lặp 10 item gần nhất
        plan = self.recommender.build_adaptive_practice_set(pid, total_items=10)
        self.assertEqual(len(plan.items), 10)
        self.assertAlmostEqual(plan.gap_ratio, 0.60, places=2)
        self.assertAlmostEqual(plan.diagnostic_ratio, 0.20, places=2)
        self.assertAlmostEqual(plan.consolidation_ratio, 0.20, places=2)

        last_10_item_ids = set(self.storage.get_recent_item_ids(pid, limit=10))
        self.assertEqual(len(last_10_item_ids), 10)
        recommended_ids = {it.public_item.item_id for it in plan.items}
        self.assertEqual(
            recommended_ids & last_10_item_ids,
            set(),
            f"Phát hiện lặp lại item trong 10 lượt gần nhất: {recommended_ids & last_10_item_ids}",
        )
        # Không trùng lặp nội bộ trong chính kế hoạch
        self.assertEqual(len(recommended_ids), 10)


if __name__ == "__main__":
    unittest.main()

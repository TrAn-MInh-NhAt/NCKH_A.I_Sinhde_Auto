# -*- coding: utf-8 -*-
"""
Bộ kiểm thử tự động trung thực `PG-4 / TT-01` (`test_adaptive_mastery.py`):
- Tuân thủ nghiêm ngặt 3 nguyên tắc liêm chính kiểm thử (Pha 4):
  (1) Không tự sao chép công thức nội bộ của `MasteryEngine` / `AdaptiveRecommender` làm oracle.
  (2) Sử dụng trực tiếp gói mồi thật `seed_practice_pack.json` (82 câu đã kiểm chứng) thay vì câu giả rỗng.
  (3) Kiểm chứng độc lập các tính chất toán học & hành vi sư phạm của Pelánek (2016) Educational Elo,
      Ebbinghaus `Delta_t` (chu kỳ bán rã 14 ngày), BKT Baseline, `PrerequisiteDAG` (Bài 16..32 & NLc),
      khôi phục tín chỉ chuyển giao Tầng 3 (`0.40`), và cô lập tuyệt đối `PRE_TEST`/`POST_TEST` (`0.000000` delta).
"""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from typing import Any

from student_module.adaptive.mastery_engine import (
    BayesianKnowledgeTracingEstimator,
    MasteryEngine,
)
from student_module.adaptive.recommender import (
    LESSON_DAG,
    NLC_DAG,
    AdaptiveRecommender,
)
from student_module.config import VALID_LESSONS, VALID_NLC_CODES, StudentModuleConfig
from student_module.data_access.question_vault import QuestionVault
from student_module.data_access.storage import TelemetryStorage
from student_module.schemas.models import AttemptRecord, HintSessionState
from student_module.schemas.normalizer import SchemaNormalizer
from student_module.tutoring.exam_service import ExamSessionService

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
MA_TRAN_PATH = REPO_ROOT / "data" / "ma_tran_de.json"
GLOSSARY_PATH = REPO_ROOT / "data" / "grounded_glossary.json"
CHROMA_SQLITE_PATH = REPO_ROOT / "data" / "chroma_db_v2" / "chroma.sqlite3"
REAL_SEED_PATH = REPO_ROOT / "student_module" / "data" / "seed_practice_pack.json"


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
    assessment_mode: str = "PRACTICE",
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
        assessment_mode=assessment_mode,
    )


class TestMasteryEnginePelanekEloAndBKT(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.storage = TelemetryStorage(self.tmp / "telemetry.db")
        self.normalizer = SchemaNormalizer(MA_TRAN_PATH, GLOSSARY_PATH)
        self.engine = MasteryEngine(self.storage, normalizer=self.normalizer)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_raw_score_normalization_all_4_types(self) -> None:
        """Kiểm thử chuẩn hóa điểm 4 dạng đề (MOET 2025 TF 3/4 = 0.50 < 0.60, SA dấu phẩy VN, Anti-Gaming Cap <= 0.20)."""
        self.assertEqual(self.engine.normalize_mcq_score("a", "A"), 1.0)
        self.assertEqual(self.engine.normalize_mcq_score("B", "A"), 0.0)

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
        self.assertLess(s3, 0.60)
        s4, c4, _ = self.engine.normalize_true_false_score(truth, truth)
        self.assertEqual((s4, c4), (1.00, 4))

        self.assertEqual(self.engine.normalize_short_answer_score("  12.0 ", "12"), 1.0)
        self.assertEqual(self.engine.normalize_short_answer_score("12,5", "12.5"), 1.0)
        self.assertEqual(self.engine.normalize_short_answer_score("Python", " python "), 1.0)
        self.assertEqual(self.engine.normalize_short_answer_score("13", "12"), 0.0)

        r_full, g_full = self.engine.normalize_essay_code_score(2, 2, 4, 4, 1.0)
        self.assertEqual(r_full, 1.0)
        self.assertFalse(g_full)

        r_game, g_game = self.engine.normalize_essay_code_score(2, 2, 0, 4, 1.0)
        self.assertLessEqual(r_game, 0.20)
        self.assertTrue(g_game)

    def test_hint_penalty_tier3_critical_gap_and_tier2_weak(self) -> None:
        """Tầng 3 giữ bài học ở CRITICAL_GAP (<40%); Tầng 2 và 3/4 TF giữ dưới ngưỡng 60% (WEAK)."""
        self.assertEqual(self.engine.compute_hint_adjusted_mastery(1.0, 0), 1.00)
        self.assertEqual(self.engine.compute_hint_adjusted_mastery(1.0, 1), 0.75)
        self.assertEqual(self.engine.compute_hint_adjusted_mastery(1.0, 2), 0.45)
        self.assertEqual(self.engine.compute_hint_adjusted_mastery(1.0, 3), 0.00)

        pid = "HS_10A1_01"
        ts = "2026-12-14T10:05:00Z"
        for i in range(3):
            self.storage.record_attempt(
                _make_attempt(f"T3_{i}", pid, f"U19_{i}", f"I19_{i}", "Bài 19", "TH", 1.0, 3, loai_cau_hoi="ESSAY_CODE", created_at=ts)
            )
            self.storage.record_attempt(
                _make_attempt(f"T2_{i}", pid, f"U20_{i}", f"I20_{i}", "Bài 20", "TH", 1.0, 2, loai_cau_hoi="ESSAY_CODE", created_at=ts)
            )
            self.storage.record_attempt(
                _make_attempt(f"TF_{i}", pid, f"U21_{i}", f"I21_{i}", "Bài 21", "TH", 0.50, 0, loai_cau_hoi="TRUE_FALSE", created_at=ts)
            )

        res = self.engine.recompute_student_mastery(pid, persist=True, as_of="2026-12-14T10:10:00Z")
        by_lesson = {s.axis_key: s for s in res["lesson"]}

        self.assertLess(by_lesson["Bài 19"].mastery_score, 0.40)
        self.assertEqual(by_lesson["Bài 19"].band, "CRITICAL_GAP")
        self.assertLess(by_lesson["Bài 20"].mastery_score, 0.60)
        self.assertIn(by_lesson["Bài 20"].band, ("WEAK", "CRITICAL_GAP"))
        self.assertLess(by_lesson["Bài 21"].mastery_score, 0.60)
        self.assertIn(by_lesson["Bài 21"].band, ("WEAK", "CRITICAL_GAP"))

    def test_cold_start_guard_and_mastered_hdi_condition(self) -> None:
        """Kiểm thử Cold-Start Guard (n=0 UNASSESSED, n=1 LOW_CONFIDENCE, n=2 DEVELOPING) & HDI <= 0.35."""
        pid = "HS_10A1_02"
        ts = "2026-12-14T10:00:00Z"
        # Bài 17: nộp lại cùng 1 content_uid 2 lần -> n_items vẫn là 1 -> LOW_CONFIDENCE
        self.storage.record_attempt(
            _make_attempt("C1", pid, "UID_B17_1", "I17_1", "Bài 17", "NB", 0.0, 0, created_at="2026-12-14T09:00:00Z")
        )
        self.storage.record_attempt(
            _make_attempt("C2", pid, "UID_B17_1", "I17_1", "Bài 17", "NB", 1.0, 1, created_at="2026-12-14T09:05:00Z")
        )
        # Bài 22: 2 câu VD đúng độc lập (n=2 < 3) -> DEVELOPING, chưa được MASTERED
        for i in range(2):
            self.storage.record_attempt(
                _make_attempt(f"C22_{i}", pid, f"U22_{i}", f"I22_{i}", "Bài 22", "VD", 1.0, 0, loai_cau_hoi="ESSAY_CODE", created_at=ts)
            )
        # Bài 23: 4 câu VD ESSAY_CODE giải đúng độc lập ở tier=0 -> hội tụ vượt ngưỡng MASTERED
        for i in range(4):
            self.storage.record_attempt(
                _make_attempt(f"C23_{i}", pid, f"U23_{i}", f"I23_{i}", "Bài 23", "VD", 1.0, 0, loai_cau_hoi="ESSAY_CODE", created_at=ts)
            )

        band_high_hdi, conf = self.engine.classify_band(0.88, n_items=4, hdi=0.40)
        self.assertEqual(conf, "ASSESSED")
        self.assertEqual(band_high_hdi, "DEVELOPING")

        res = self.engine.recompute_student_mastery(pid, persist=True, as_of="2026-12-14T10:05:00Z")
        by_lesson = {s.axis_key: s for s in res["lesson"]}
        self.assertEqual(by_lesson["Bài 16"].band, "UNASSESSED")
        self.assertEqual(by_lesson["Bài 17"].n_items, 1)
        self.assertEqual(by_lesson["Bài 17"].band, "LOW_CONFIDENCE")
        self.assertEqual(by_lesson["Bài 22"].band, "DEVELOPING")
        self.assertEqual(by_lesson["Bài 23"].band, "MASTERED")
        self.assertGreaterEqual(by_lesson["Bài 23"].mastery_score, 0.78)
        self.assertLessEqual(by_lesson["Bài 23"].hdi, 0.35)

    def test_three_guessed_nb_mcqs_do_not_reach_mastered_pelanek_pguess(self) -> None:
        """AI-01: Đoán đúng 3 câu MCQ mức NB (P_guess = 0.25, beta = -0.8) KHÔNG được phép đạt MASTERED (M < 0.75)."""
        pid = "HS_10A1_03"
        for i in range(3):
            self.storage.record_attempt(
                _make_attempt(
                    f"G_NB_{i}",
                    pid,
                    f"UG_{i}",
                    f"IG_{i}",
                    "Bài 16",
                    "NB",
                    1.0,
                    0,
                    loai_cau_hoi="MCQ",
                    created_at=f"2026-12-14T08:0{i}:00Z",
                )
            )
        snaps = self.engine.recompute_student_mastery(pid, persist=True, as_of="2026-12-14T08:10:00Z")
        b16 = next(s for s in snaps["lesson"] if s.axis_key == "Bài 16")
        self.assertNotEqual(b16.band, "MASTERED")
        self.assertLess(b16.mastery_score, 0.75)
        # Giá trị giải tích độc lập Pelánek (2016) cho 3 câu NB MCQ (beta=-0.8, P_guess=0.25, K0=0.80, a=0.15):
        # theta_3 ~= +0.4407 -> sigma(theta_3) ~= 0.6084
        self.assertAlmostEqual(b16.mastery_score, 0.6084, delta=0.015)

    def test_pelanek_elo_monotonic_convergence_on_th_and_vd_coding_items(self) -> None:
        """Elo tăng đơn điệu và vượt ngưỡng MASTERED khi học sinh tự giải đúng chuỗi bài TH/VD không gợi ý."""
        pid = "HS_10A1_04"
        scores_over_steps: list[float] = []
        diffs = ("TH", "TH", "VD", "VD", "VD")
        for idx, diff in enumerate(diffs):
            self.storage.record_attempt(
                _make_attempt(
                    f"CONV_{idx}",
                    pid,
                    f"UCONV_{idx}",
                    f"ICONV_{idx}",
                    "Bài 26",
                    diff,
                    1.0,
                    0,
                    loai_cau_hoi="ESSAY_CODE",
                    created_at=f"2026-12-14T09:{idx:02d}:00Z",
                )
            )
            snap = next(
                s
                for s in self.engine.recompute_student_mastery(
                    pid, persist=False, as_of="2026-12-14T09:10:00Z"
                )["lesson"]
                if s.axis_key == "Bài 26"
            )
            scores_over_steps.append(snap.mastery_score)

        for prev_s, next_s in zip(scores_over_steps, scores_over_steps[1:]):
            self.assertGreater(next_s, prev_s)
        self.assertGreaterEqual(scores_over_steps[-1], 0.80)

    def test_ebbinghaus_real_timestamp_forgetting_decay_at_14_and_28_days(self) -> None:
        """AI-02: Cùng chuỗi bài làm, Delta_t = 14 ngày (1 chu kỳ bán rã) giảm một nửa theta và 28 ngày giảm tiếp."""
        pid = "HS_10A1_05"
        for i in range(4):
            self.storage.record_attempt(
                _make_attempt(
                    f"DEC_{i}",
                    pid,
                    f"UDEC_{i}",
                    f"IDEC_{i}",
                    "Bài 25",
                    "VD",
                    1.0,
                    0,
                    loai_cau_hoi="ESSAY_CODE",
                    created_at=f"2026-10-01T10:0{i}:00Z",
                )
            )
        s_d0 = next(
            s
            for s in self.engine.recompute_student_mastery(pid, persist=False, as_of="2026-10-01T10:05:00Z")["lesson"]
            if s.axis_key == "Bài 25"
        )
        s_d14 = next(
            s
            for s in self.engine.recompute_student_mastery(pid, persist=False, as_of="2026-10-15T10:03:00Z")["lesson"]
            if s.axis_key == "Bài 25"
        )
        s_d28 = next(
            s
            for s in self.engine.recompute_student_mastery(pid, persist=False, as_of="2026-10-29T10:03:00Z")["lesson"]
            if s.axis_key == "Bài 25"
        )
        self.assertGreater(s_d0.mastery_score, s_d14.mastery_score + 0.06)
        self.assertGreater(s_d14.mastery_score, s_d28.mastery_score + 0.04)
        # Chu kỳ bán rã 14 ngày: elo_rating ở ngày 14 bằng đúng ~50% elo_rating ở ngày 0
        self.assertAlmostEqual(s_d14.elo_rating, s_d0.elo_rating * 0.5, delta=0.02)
        self.assertAlmostEqual(s_d28.elo_rating, s_d0.elo_rating * 0.25, delta=0.02)

    def test_bkt_baseline_estimator_learning_and_guess_resistance(self) -> None:
        """Bộ ước lượng đối chứng BKT tăng P(L) khi giải đúng ESSAY_CODE nhanh hơn đoán đúng MCQ."""
        bkt_engine = MasteryEngine(self.storage, normalizer=self.normalizer, model_type="bkt")
        self.assertIsInstance(bkt_engine.bkt_estimator, BayesianKnowledgeTracingEstimator)

        pid_mcq = "HS_10A1_06"
        pid_ec = "HS_10A1_07"
        ts = "2026-12-14T10:00:00Z"
        for i in range(2):
            self.storage.record_attempt(
                _make_attempt(f"BM_{i}", pid_mcq, f"UBM_{i}", f"IBM_{i}", "Bài 18", "NB", 1.0, 0, loai_cau_hoi="MCQ", created_at=ts)
            )
            self.storage.record_attempt(
                _make_attempt(f"BE_{i}", pid_ec, f"UBE_{i}", f"IBE_{i}", "Bài 18", "NB", 1.0, 0, loai_cau_hoi="ESSAY_CODE", created_at=ts)
            )
        m_mcq = next(
            s for s in bkt_engine.recompute_student_mastery(pid_mcq, persist=False, as_of=ts)["lesson"] if s.axis_key == "Bài 18"
        ).mastery_score
        m_ec = next(
            s for s in bkt_engine.recompute_student_mastery(pid_ec, persist=False, as_of=ts)["lesson"] if s.axis_key == "Bài 18"
        ).mastery_score
        # Do P_guess(ESSAY_CODE)=0.0 < P_guess(MCQ)=0.25, hậu nghiệm Bayes cho ESSAY_CODE cao hơn MCQ
        self.assertGreater(m_ec, m_mcq)
        self.assertGreater(m_ec, 0.70)

    def test_heuristic_v1_baseline_mode_available_for_ablation(self) -> None:
        """Chế độ baseline heuristic_v1 hoạt động độc lập phục vụ đối chứng thực nghiệm Pha 5."""
        heur_engine = MasteryEngine(self.storage, normalizer=self.normalizer, model_type="heuristic_v1")
        pid = "HS_10A1_08"
        # 2 câu cũ rớt (ngoài cửa sổ W=8) + 8 câu mới đạt 1.0 ở tier=0 -> điểm trượt phải bằng 1.0
        for idx in range(10):
            raw = 0.0 if idx < 2 else 1.0
            self.storage.record_attempt(
                _make_attempt(
                    f"HV_{idx}",
                    pid,
                    f"UHV_{idx}",
                    f"IHV_{idx}",
                    "Bài 24",
                    "TH",
                    raw,
                    0,
                    loai_cau_hoi="SHORT_ANSWER",
                    created_at=f"2026-12-14T10:{idx:02d}:00Z",
                )
            )
        snap = next(
            s for s in heur_engine.recompute_student_mastery(pid, persist=False)["lesson"] if s.axis_key == "Bài 24"
        )
        self.assertEqual(snap.n_items, 10)
        self.assertAlmostEqual(snap.mastery_score, 1.0, places=4)

    def test_tier3_session_reveal_penalizes_without_fake_attempt_and_recovers_on_transfer(self) -> None:
        """NCKH-08 & SOC-02: Mở Tầng 3 qua bảng sessions phạt lambda(3)=0.0, tự giải biến thể khôi phục 0.40 credit."""
        pid = "HS_10A1_09"
        ts = "2026-12-14T11:00:00Z"
        # Học sinh nộp sai ở tier=2 nhưng sau đó mở Tầng 3 trong bảng sessions (0 bản ghi TIER3_REVEAL trong attempts)
        self.storage.record_attempt(
            _make_attempt("TR_1", pid, "UID_SRC_1", "ISRC_1", "Bài 20", "TH", 0.5, 2, loai_cau_hoi="ESSAY_CODE", created_at=ts)
        )
        self.storage.record_attempt(
            _make_attempt("TR_2", pid, "UID_BASE_2", "IBASE_2", "Bài 20", "TH", 1.0, 0, loai_cau_hoi="ESSAY_CODE", created_at=ts)
        )
        m_before_t3 = next(
            s for s in self.engine.recompute_student_mastery(pid, persist=False, as_of=ts)["lesson"] if s.axis_key == "Bài 20"
        ).mastery_score

        sess = HintSessionState(
            session_id="SES_T3_01",
            student_pseudonym_id=pid,
            content_uid="UID_SRC_1",
            state="S6_TIER3_VERIFIED_REVEAL",
            attempt_count=3,
            highest_tier_unlocked=3,
            tier3_revealed=True,
            transfer_required=True,
            transfer_completed=False,
            transfer_variant_uid="UID_VAR_1",
        )
        self.storage.save_session_state(sess)
        m_after_t3 = next(
            s for s in self.engine.recompute_student_mastery(pid, persist=False, as_of=ts)["lesson"] if s.axis_key == "Bài 20"
        ).mastery_score
        self.assertLess(m_after_t3, m_before_t3)

        # Khi học sinh hoàn thành độc lập biến thể UID_VAR_1 -> mark_transfer_completed_for_variant khôi phục 0.40 credit
        updated_uids = self.storage.mark_transfer_completed_for_variant(pid, "UID_VAR_1")
        self.assertEqual(updated_uids, ["UID_SRC_1"])
        m_recovered = next(
            s for s in self.engine.recompute_student_mastery(pid, persist=False, as_of=ts)["lesson"] if s.axis_key == "Bài 20"
        ).mastery_score
        self.assertGreater(m_recovered, m_after_t3)


class TestPrerequisiteDAGAndExamIsolation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.assertTrue(REAL_SEED_PATH.is_file(), f"Thiếu gói mồi thật: {REAL_SEED_PATH}")
        self.config = StudentModuleConfig(
            repo_root=REPO_ROOT,
            inference_mode="deterministic_offline",
            seed_pack_path=REAL_SEED_PATH,
            practice_vault_path=self.tmp / "practice_vault.json",
            exam_vault_path=self.tmp / "exam_vault.json",
            practice_recent_path=self.tmp / "practice_recent.json",
            telemetry_db_path=self.tmp / "telemetry.db",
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

    def test_diagnostic_starter_pack_covers_6_nlc_and_4_topic_groups_on_real_seed(self) -> None:
        """Học sinh mới (UNASSESSED) nhận Gói Chẩn đoán 6–8 câu từ seed thật phủ đủ 6 NLc và 4 nhóm bài."""
        plan = self.recommender.build_adaptive_practice_set("HS_10A2_01", total_items=8)
        self.assertGreaterEqual(len(plan.items), 6)
        self.assertLessEqual(len(plan.items), 8)
        self.assertEqual(plan.diagnostic_ratio, 1.0)

        covered_nlc = {c for it in plan.items for c in it.public_item.chi_bao_NLc}
        self.assertEqual(covered_nlc, set(VALID_NLC_CODES))

        groups_hit = set()
        for it in plan.items:
            num = int(it.public_item.bai_hoc.split()[-1])
            if 16 <= num <= 18:
                groups_hit.add(0)
            elif 19 <= num <= 21:
                groups_hit.add(1)
            elif 22 <= num <= 25:
                groups_hit.add(2)
            else:
                groups_hit.add(3)
        self.assertEqual(groups_hit, {0, 1, 2, 3})

    def test_prerequisite_dag_prioritizes_bai_20_before_bai_22_and_emits_pedagogical_reason(self) -> None:
        """AI-03: Khi cả Bài 20 (Vòng lặp for) và Bài 22 (Danh sách) cùng yếu như nhau, DAG ưu tiên Bài 20 trước."""
        pid = "HS_10A2_02"
        ts = "2026-12-14T10:00:00Z"
        for idx, lesson in enumerate(("Bài 20", "Bài 22")):
            items = self.vault.get_public_items(bai_hoc=lesson)
            for j in range(2):
                pub = items[j]
                self.storage.record_attempt(
                    _make_attempt(
                        f"DAG20_22_{idx}_{j}",
                        pid,
                        pub.content_uid,
                        pub.item_id,
                        lesson,
                        pub.muc_do,
                        0.0,
                        2,
                        nlc=pub.chi_bao_NLc,
                        loai_cau_hoi=pub.loai_cau_hoi,
                        created_at=ts,
                    )
                )

        ranked = self.recommender.rank_weak_lessons(pid)
        order = [r["bai_hoc"] for r in ranked]
        self.assertIn("Bài 20", order)
        self.assertIn("Bài 22", order)
        self.assertLess(order.index("Bài 20"), order.index("Bài 22"))

        by_lesson = {r["bai_hoc"]: r for r in ranked}
        self.assertGreater(by_lesson["Bài 20"]["prereq_boost"], by_lesson["Bài 22"]["prereq_boost"])
        self.assertIn("Bài 20", by_lesson["Bài 20"]["pedagogical_reason"])
        self.assertIn("Bài 22", by_lesson["Bài 20"]["pedagogical_reason"])

    def test_prerequisite_dag_transitive_gate_pulls_low_confidence_ancestor(self) -> None:
        """AI-03: Duyệt ngược bắc cầu Bài 18 -> Bài 24 -> Bài 25 kéo cả Bài 18 đang LOW_CONFIDENCE (<0.60) lên trước."""
        pid = "HS_10A2_03"
        ts = "2026-12-14T10:00:00Z"
        # Bài 25 có 2 câu sai (WEAK/CRITICAL_GAP), Bài 18 có 1 câu sai (LOW_CONFIDENCE < 0.60)
        b25_items = self.vault.get_public_items(bai_hoc="Bài 25")
        for j in range(2):
            self.storage.record_attempt(
                _make_attempt(f"B25_{j}", pid, b25_items[j].content_uid, b25_items[j].item_id, "Bài 25", "TH", 0.0, 1, created_at=ts)
            )
        b18_item = self.vault.get_public_items(bai_hoc="Bài 18")[0]
        self.storage.record_attempt(
            _make_attempt("B18_0", pid, b18_item.content_uid, b18_item.item_id, "Bài 18", "NB", 0.0, 1, created_at=ts)
        )

        ranked = self.recommender.rank_weak_lessons(pid)
        order = [r["bai_hoc"] for r in ranked]
        self.assertIn("Bài 18", order)
        self.assertIn("Bài 25", order)
        self.assertLess(order.index("Bài 18"), order.index("Bài 25"))

    def test_topic_f_and_nlc_dags_are_acyclic_and_complete(self) -> None:
        """Đồ thị tiên quyết Chủ đề F (17 bài) và 6 chỉ báo NLc không có chu trình và giữ đúng thứ tự topo."""
        self.assertEqual(set(LESSON_DAG.topological_order), set(VALID_LESSONS))
        self.assertLess(LESSON_DAG.topological_rank("Bài 16"), LESSON_DAG.topological_rank("Bài 19"))
        self.assertLess(LESSON_DAG.topological_rank("Bài 20"), LESSON_DAG.topological_rank("Bài 22"))
        self.assertLess(LESSON_DAG.topological_rank("Bài 26"), LESSON_DAG.topological_rank("Bài 28"))
        self.assertLess(LESSON_DAG.topological_rank("Bài 30"), LESSON_DAG.topological_rank("Bài 32"))

        self.assertEqual(set(NLC_DAG.topological_order), set(VALID_NLC_CODES))
        self.assertLess(NLC_DAG.topological_rank("CC1"), NLC_DAG.topological_rank("CC2"))
        self.assertLess(NLC_DAG.topological_rank("CC2"), NLC_DAG.topological_rank("CS2"))
        self.assertLess(NLC_DAG.topological_rank("CC4"), NLC_DAG.topological_rank("CS1"))
        self.assertLess(NLC_DAG.topological_rank("CS1"), NLC_DAG.topological_rank("CS3"))

    def test_60_20_20_mixer_ratios_and_10_item_no_repeat_on_real_seed(self) -> None:
        """Bộ trộn 60/20/20 tạo đúng tỷ lệ trên seed thật và cấm tuyệt đối lặp lại 10 item_id gần nhất."""
        pid = "HS_10A2_04"
        seq_ts = 0

        def _log(lesson: str, idx: int, raw: float, tier: int, diff_override: str | None = None) -> None:
            nonlocal seq_ts
            seq_ts += 1
            pub = self.vault.get_public_items(bai_hoc=lesson)[idx]
            self.storage.record_attempt(
                _make_attempt(
                    f"MIX_{seq_ts:02d}",
                    pid,
                    pub.content_uid,
                    pub.item_id,
                    pub.bai_hoc,
                    diff_override or pub.muc_do,
                    raw,
                    tier,
                    nlc=pub.chi_bao_NLc,
                    loai_cau_hoi=pub.loai_cau_hoi,
                    blueprint_id=pub.blueprint_id,
                    created_at=f"2026-12-14T11:{seq_ts:02d}:00Z",
                )
            )

        # MASTERED cho Bài 22 & Bài 23 (4 câu VD ESSAY_CODE mỗi bài ở đầu lịch sử)
        for i in range(4):
            _log("Bài 22", i, 1.0, 0, diff_override="VD")
        for i in range(4):
            _log("Bài 23", i, 1.0, 0, diff_override="VD")

        # Lỗ hổng (<60%) trên Bài 17, Bài 19, Bài 20, Bài 26
        for lesson in ("Bài 17", "Bài 19", "Bài 20", "Bài 26"):
            _log(lesson, 0, 0.0, 2)
            _log(lesson, 1, 0.0, 3)

        plan = self.recommender.build_adaptive_practice_set(pid, total_items=10)
        self.assertEqual(len(plan.items), 10)
        self.assertAlmostEqual(plan.gap_ratio, 0.60, places=2)
        self.assertAlmostEqual(plan.diagnostic_ratio, 0.20, places=2)
        self.assertAlmostEqual(plan.consolidation_ratio, 0.20, places=2)

        last_10_ids = set(self.storage.get_recent_item_ids(pid, limit=10))
        self.assertEqual(len(last_10_ids), 10)
        rec_ids = {it.public_item.item_id for it in plan.items}
        self.assertEqual(rec_ids & last_10_ids, set())
        self.assertEqual(len(rec_ids), 10)

    def test_exam_mode_pre_and_post_test_produce_zero_elo_delta_and_lock_socratic(self) -> None:
        """AI-04 & AI-05: Thi PRE_TEST / POST_TEST khóa cứng Socratic, chốt TIMEOUT_SUBMITTED và giữ 0.000000 Elo delta."""
        pid = "HS_10A2_05"
        ts = "2026-12-14T08:00:00Z"
        prac_items = self.vault.get_public_items(bai_hoc="Bài 16")
        for i in range(2):
            self.storage.record_attempt(
                _make_attempt(
                    f"BASE_P_{i}",
                    pid,
                    prac_items[i].content_uid,
                    prac_items[i].item_id,
                    "Bài 16",
                    "TH",
                    1.0,
                    0,
                    loai_cau_hoi="ESSAY_CODE",
                    created_at=ts,
                )
            )
        before_snaps = self.engine.recompute_student_mastery(pid, persist=True, as_of="2026-12-14T08:05:00Z")
        before_map = {
            (s.axis_type, s.axis_key): (s.mastery_score, s.elo_rating, s.n_items)
            for group in before_snaps.values()
            for s in group
        }

        # Đăng ký 2 câu thi độc lập vào Vault A (exam_vault.json)
        for idx in range(2):
            self.vault.register_exam_vault_item(
                {
                    "id": f"EXAM_Q_{idx}",
                    "bai_hoc": "Bài 16",
                    "muc_do": "NB",
                    "loai_cau_hoi": "MCQ",
                    "question_json": {
                        "cau_hoi": f"Câu hỏi đề kiểm tra độc lập số {idx + 1} về biến Python?",
                        "A": f"x_{idx} = 10",
                        "B": f"10 = x_{idx}",
                        "C": f"for = {idx}",
                        "D": f"def = {idx}",
                        "dap_an": "A",
                    },
                }
            )

        exam_svc = ExamSessionService(vault=self.vault, storage=self.storage)
        with self.assertRaises(PermissionError):
            exam_svc.request_hint()
        with self.assertRaises(PermissionError):
            exam_svc.ask_conceptual_question()
        with self.assertRaises(PermissionError):
            exam_svc.get_verified_solution()

        exam_svc.create_exam_assignment("PRE_CHUDE_F", "Pre-test Chủ đề F", assessment_mode="PRE_TEST", time_limit_sec=600)
        ex_started = exam_svc.start_or_resume_exam(pid, "PRE_CHUDE_F", now_ts="2026-12-14T09:00:00Z")
        # F5 resume sau 120s không được reset deadline_at!
        ex_resumed = exam_svc.start_or_resume_exam(pid, "PRE_CHUDE_F", now_ts="2026-12-14T09:02:00Z")
        self.assertEqual(ex_started["deadline_at"], ex_resumed["deadline_at"])
        self.assertAlmostEqual(ex_resumed["remaining_sec"], 480.0, places=1)

        first_uid = ex_started["item_uids"][0]
        exam_svc.save_draft_answer(pid, "PRE_CHUDE_F", first_uid, "A", now_ts="2026-12-14T09:04:00Z")
        # Nộp quá hạn deadline + 5s -> TIMEOUT_SUBMITTED, giữ nguyên bản nháp "A" (1/2 câu đúng = 5.0đ)
        submitted = exam_svc.submit_exam(
            pid,
            "PRE_CHUDE_F",
            answers={first_uid: "B"},
            now_ts="2026-12-14T09:11:00Z",
        )
        self.assertEqual(submitted["status"], "TIMEOUT_SUBMITTED")
        self.assertAlmostEqual(submitted["total_score_10"], 5.0, places=2)

        after_snaps = self.engine.recompute_student_mastery(pid, persist=True, as_of="2026-12-14T08:05:00Z")
        after_map = {
            (s.axis_type, s.axis_key): (s.mastery_score, s.elo_rating, s.n_items)
            for group in after_snaps.values()
            for s in group
        }
        self.assertEqual(before_map, after_map)


if __name__ == "__main__":
    unittest.main()

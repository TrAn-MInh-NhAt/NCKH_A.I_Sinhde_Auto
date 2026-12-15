# -*- coding: utf-8 -*-
"""Kiểm thử toàn diện Gói Mồi Chuẩn Chương trình `seed_practice_pack.json` (PG-2)."""

from __future__ import annotations

import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from student_module.config import (
    VALID_DIFFICULTIES,
    VALID_LESSONS,
    VALID_NLC_CODES,
    VALID_QUESTION_TYPES,
    load_config,
)
from student_module.data.build_seed_pack import DEFAULT_OUTPUT_PATH, _make_hardcode_spoof
from student_module.data_access.question_vault import QuestionVault
from student_module.sandbox.auto_grader import AutoGrader
from student_module.schemas.models import CanonicalQuestion, SECRET_FIELD_NAMES


class TestSeedPracticePack(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.seed_path = Path(DEFAULT_OUTPUT_PATH)
        assert cls.seed_path.is_file(), f"Thiếu tệp gói mồi: {cls.seed_path}"
        with cls.seed_path.open("r", encoding="utf-8") as fh:
            raw_list = json.load(fh)
        cls.items = [CanonicalQuestion.from_dict(rec) for rec in raw_list]
        cls.grader = AutoGrader()

    def test_minimum_size_coverage_and_zero_quarantine(self) -> None:
        self.assertGreaterEqual(len(self.items), 51)
        self.assertGreaterEqual(len(self.items), 54)

        lessons = Counter(it.public.bai_hoc for it in self.items)
        types = Counter(it.public.loai_cau_hoi for it in self.items)
        diffs = Counter(it.public.muc_do for it in self.items)
        nlc = Counter(code for it in self.items for code in it.public.chi_bao_NLc)
        modes = Counter(
            it.public.grading_mode
            for it in self.items
            if it.public.loai_cau_hoi == "ESSAY_CODE"
        )

        # Phủ 100% 17 bài (Bài 16–32), mỗi bài >= 3 câu
        for lesson in VALID_LESSONS:
            self.assertGreaterEqual(
                lessons[lesson], 3, f"{lesson} có ít hơn 3 câu ({lessons[lesson]})"
            )

        # Phủ 100% 4 dạng, 3 mức nhận thức, 6 chỉ báo NLc
        for q_type in VALID_QUESTION_TYPES:
            self.assertGreater(types[q_type], 0, f"Thiếu dạng câu hỏi {q_type}")
        for diff in VALID_DIFFICULTIES:
            self.assertGreater(diffs[diff], 0, f"Thiếu mức độ {diff}")
        for code in VALID_NLC_CODES:
            self.assertGreater(nlc[code], 0, f"Thiếu chỉ báo NLc {code}")

        # Phủ cả 3 chế độ chấm ESSAY_CODE (>= 17 câu)
        self.assertGreaterEqual(types["ESSAY_CODE"], 17)
        for mode in ("stdin_stdout", "function_call", "legacy_var_override"):
            self.assertGreater(modes[mode], 0, f"Thiếu chế độ chấm {mode}")

        # 0 câu bị cách ly, 0 trùng UID, 0 rò trường bí mật vào PublicItemDTO
        uids = set()
        for it in self.items:
            self.assertFalse(it.quarantined, f"Câu {it.public.item_id} bị cách ly!")
            self.assertEqual(it.public.usage_scope, "PRACTICE")
            self.assertNotIn(it.public.content_uid, uids)
            uids.add(it.public.content_uid)

            pub_dict = it.public.to_dict()
            self.assertFalse(
                set(pub_dict.keys()).intersection(SECRET_FIELD_NAMES),
                f"PublicItemDTO rò trường bí mật ở {it.public.item_id}",
            )
            for tc in it.public.visible_tests:
                self.assertFalse(tc.is_hidden)
            self.assertTrue(
                bool(it.secret.trich_dan_sgk),
                f"Thiếu trích dẫn SGK ở {it.public.item_id}",
            )

    def test_question_vault_bootstraps_cleanly_from_seed_pack(self) -> None:
        cfg = load_config()
        with tempfile.TemporaryDirectory(prefix="py10_vault_seed_") as tmpdir:
            tmp = Path(tmpdir)
            test_cfg = cfg.with_overrides(
                exam_vault_path=tmp / "exam_vault.json",
                legacy_question_bank_path=tmp / "legacy_bank.json",
                practice_vault_path=tmp / "practice_vault.json",
                practice_recent_path=tmp / "practice_recent.json",
                seed_pack_path=self.seed_path,
            )
            vault = QuestionVault(test_cfg)
            self.assertEqual(vault.practice_count, len(self.items))
            self.assertEqual(len(vault.list_quarantined_items()), 0)
            public_items = vault.get_public_items()
            self.assertEqual(len(public_items), len(self.items))

    def test_all_essay_code_reference_solutions_pass_and_spoofs_caught(self) -> None:
        essay_items = [it for it in self.items if it.public.loai_cau_hoi == "ESSAY_CODE"]
        self.assertGreaterEqual(len(essay_items), 17)

        for it in essay_items:
            with self.subTest(item_id=it.public.item_id, mode=it.public.grading_mode):
                self.assertGreaterEqual(len(it.public.visible_tests), 1)
                self.assertGreaterEqual(len(it.secret.hidden_tests), 2)

                # 1. Lời giải mẫu phải đạt PASS 1.0
                ref_diag = self.grader.grade_submission(it, it.secret.dap_an_mau)
                self.assertEqual(
                    ref_diag.status,
                    "PASS",
                    f"{it.public.item_id} failed: {ref_diag.sanitized_error_msg} | {ref_diag.ast_rubric_violations}",
                )
                self.assertEqual(ref_diag.raw_score, 1.0)
                self.assertFalse(ref_diag.gaming_suspected)

                # 2. Hardcode đáp án test hiển thị phải rớt 100% test ẩn & bị gắn cờ gaming
                spoof_code = _make_hardcode_spoof(it)
                spoof_diag = self.grader.grade_submission(it, spoof_code)
                self.assertEqual(spoof_diag.passed_hidden, 0)
                self.assertTrue(spoof_diag.gaming_suspected)
                self.assertLessEqual(spoof_diag.raw_score, 0.20)

    # ------------------------------------------------------------------
    # Pha 4 (TT-01): Kiểm thử 100% cả 4 dạng câu mồi, chuẩn Tin 10 KNTT & Blueprint
    # ------------------------------------------------------------------
    def test_all_mcq_seed_items_pass_correct_answer_and_reject_distractors(self) -> None:
        mcq_items = [it for it in self.items if it.public.loai_cau_hoi == "MCQ"]
        self.assertGreaterEqual(len(mcq_items), 17)
        for it in mcq_items:
            with self.subTest(item_id=it.public.item_id):
                self.assertEqual(set(it.public.choices.keys()), {"A", "B", "C", "D"})
                correct = it.secret.dap_an.strip().upper()
                ok_diag = self.grader.grade_submission(it, correct)
                self.assertEqual(ok_diag.status, "PASS")
                self.assertEqual(ok_diag.raw_score, 1.0)

                wrong_choice = next(ch for ch in ("A", "B", "C", "D") if ch != correct)
                bad_diag = self.grader.grade_submission(it, wrong_choice)
                self.assertEqual(bad_diag.status, "WRONG_ANSWER")
                self.assertEqual(bad_diag.raw_score, 0.0)

    def test_all_true_false_seed_items_pass_truth_map_and_partial_step(self) -> None:
        tf_items = [it for it in self.items if it.public.loai_cau_hoi == "TRUE_FALSE"]
        self.assertGreaterEqual(len(tf_items), 12)
        for it in tf_items:
            with self.subTest(item_id=it.public.item_id):
                self.assertEqual(set(it.public.tf_statements.keys()), {"a", "b", "c", "d"})
                truth = dict(it.secret.tf_truth_map)
                ok_diag = self.grader.grade_submission(it, truth)
                self.assertEqual(ok_diag.status, "PASS")
                self.assertEqual(ok_diag.raw_score, 1.0)

                flipped_one = dict(truth)
                flipped_one["a"] = not flipped_one["a"]
                part_diag = self.grader.grade_submission(it, flipped_one)
                self.assertEqual(part_diag.status, "WRONG_ANSWER")
                self.assertAlmostEqual(part_diag.raw_score, 0.50, places=4)

    def test_all_short_answer_seed_items_pass_canonical_and_reject_wrong(self) -> None:
        sa_items = [it for it in self.items if it.public.loai_cau_hoi == "SHORT_ANSWER"]
        self.assertGreaterEqual(len(sa_items), 12)
        for it in sa_items:
            with self.subTest(item_id=it.public.item_id):
                ans = it.secret.dap_an_ngan
                self.assertTrue(bool(str(ans).strip()))
                ok_diag = self.grader.grade_submission(it, ans)
                self.assertEqual(ok_diag.status, "PASS")
                self.assertEqual(ok_diag.raw_score, 1.0)

                bad_diag = self.grader.grade_submission(it, "__WRONG_ANSWER_SENTINEL__")
                self.assertEqual(bad_diag.status, "WRONG_ANSWER")
                self.assertEqual(bad_diag.raw_score, 0.0)

    def test_every_lesson_16_to_32_covers_all_three_cognitive_levels_nb_th_vd(self) -> None:
        by_lesson_diffs: dict[str, set[str]] = {lesson: set() for lesson in VALID_LESSONS}
        for it in self.items:
            by_lesson_diffs[it.public.bai_hoc].add(it.public.muc_do)
        for lesson in VALID_LESSONS:
            self.assertEqual(
                by_lesson_diffs[lesson],
                {"NB", "TH", "VD"},
                f"{lesson} thiếu mức độ nhận thức: {by_lesson_diffs[lesson]}",
            )

    def test_every_lesson_16_to_32_has_at_least_two_verified_essay_code_items(self) -> None:
        ec_counts = Counter(
            it.public.bai_hoc for it in self.items if it.public.loai_cau_hoi == "ESSAY_CODE"
        )
        for lesson in VALID_LESSONS:
            self.assertGreaterEqual(ec_counts[lesson], 2, f"{lesson} có ít hơn 2 câu ESSAY_CODE")
        for it in self.items:
            if it.public.loai_cau_hoi == "ESSAY_CODE":
                self.assertGreaterEqual(len(it.public.visible_tests), 2, it.public.item_id)
                self.assertGreaterEqual(len(it.secret.hidden_tests), 4, it.public.item_id)

    def test_grade10_kntt_curriculum_purity_ast_audit(self) -> None:
        """SEED-02: 0 try/except ở Bài 29, 0 list/dict/set comprehension, 0 input() sớm ở Bài 16–17."""
        import ast

        comp_nodes = (ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp)
        for it in self.items:
            if it.public.loai_cau_hoi != "ESSAY_CODE":
                continue
            tree = ast.parse(it.secret.dap_an_mau)
            for node in ast.walk(tree):
                self.assertNotIsInstance(
                    node,
                    comp_nodes,
                    f"{it.public.item_id} dùng comprehension vượt cấp Tin 10 KNTT!",
                )
                if it.public.bai_hoc == "Bài 29":
                    self.assertNotIsInstance(
                        node,
                        ast.Try,
                        f"{it.public.item_id} (Bài 29) không được dạy cú pháp try/except ngoài SGK!",
                    )
                if it.public.bai_hoc in ("Bài 16", "Bài 17"):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        self.assertNotEqual(
                            node.func.id,
                            "input",
                            f"{it.public.item_id} ({it.public.bai_hoc}) dùng input() trước Bài 18!",
                        )

    def test_seed_pack_contains_zero_pii_tokens(self) -> None:
        from student_module.inference.redactor import PayloadRedactor

        redactor = PayloadRedactor()
        for it in self.items:
            blob = " ".join(
                [
                    it.public.stem,
                    it.public.tinh_huong,
                    it.public.yeu_cau_hoc_sinh,
                    " ".join(it.public.choices.values()),
                    " ".join(it.public.tf_statements.values()),
                    it.secret.dap_an_mau,
                    it.secret.verified_explanation,
                ]
            )
            _, cnt = redactor.redact_text(blob, is_public_prompt=True)
            self.assertEqual(cnt, 0, f"Phát hiện mẫu nghi PII trong câu mồi {it.public.item_id}")

    def test_symbolic_engine_backed_seed_items_match_authentic_blueprint_ids(self) -> None:
        from core.symbolic_engine import _build_registry

        registry = _build_registry()
        valid_bp_by_pair: dict[tuple[str, str], set[str]] = {}
        for (lesson_num, qtype), fns in registry.items():
            bp_set: set[str] = set()
            for fn in fns:
                for const_val in fn.__code__.co_consts:
                    if isinstance(const_val, str) and (
                        const_val.startswith("B") or const_val.startswith("EC_")
                    ) and "_" in const_val and const_val == const_val.upper():
                        bp_set.add(const_val)
            valid_bp_by_pair[(f"Bài {lesson_num}", qtype)] = bp_set

        for it in self.items:
            pair = (it.public.bai_hoc, it.public.loai_cau_hoi)
            if pair in valid_bp_by_pair and valid_bp_by_pair[pair]:
                self.assertIn(
                    it.public.blueprint_id,
                    valid_bp_by_pair[pair],
                    f"{it.public.item_id} ({pair}) mang blueprint_id '{it.public.blueprint_id}' không khớp symbolic_engine!",
                )


if __name__ == "__main__":
    unittest.main()

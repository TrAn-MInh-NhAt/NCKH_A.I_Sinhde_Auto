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


if __name__ == "__main__":
    unittest.main()

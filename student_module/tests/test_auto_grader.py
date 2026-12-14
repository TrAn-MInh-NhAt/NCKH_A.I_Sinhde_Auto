# -*- coding: utf-8 -*-
"""Kiểm thử đơn vị cho AutoGrader 4 dạng đề & 3 chế độ lập trình (`student_module/sandbox/auto_grader.py`, AS-3)."""

from __future__ import annotations

import json
import unittest

from student_module.sandbox.auto_grader import AutoGrader, MOET_TF_STEP_SCORES
from student_module.schemas.models import (
    CanonicalQuestion,
    PublicItemDTO,
    SecretEnvelope,
    TestCase,
)


def _make_mcq_item() -> CanonicalQuestion:
    uid = "Q_test_mcq_01"
    return CanonicalQuestion(
        public=PublicItemDTO(
            content_uid=uid,
            item_id="T_MCQ_01",
            blueprint_id="TEST_MCQ",
            bai_hoc="Bài 18",
            muc_do="NB",
            loai_cau_hoi="MCQ",
            chi_bao_NLc=("CC1", "CC4"),
            stem="Hàm input() trả về kiểu dữ liệu nào?",
            choices={"A": "int", "B": "float", "C": "str", "D": "bool"},
        ),
        secret=SecretEnvelope(content_uid=uid, dap_an="C"),
    )


def _make_tf_item() -> CanonicalQuestion:
    uid = "Q_test_tf_01"
    return CanonicalQuestion(
        public=PublicItemDTO(
            content_uid=uid,
            item_id="T_TF_01",
            blueprint_id="TEST_TF",
            bai_hoc="Bài 19",
            muc_do="TH",
            loai_cau_hoi="TRUE_FALSE",
            chi_bao_NLc=("CC4", "CS3"),
            stem="Xét câu lệnh rẽ nhánh if:",
            tf_statements={"a": "Ý a", "b": "Ý b", "c": "Ý c", "d": "Ý d"},
        ),
        secret=SecretEnvelope(
            content_uid=uid,
            tf_truth_map={"a": True, "b": True, "c": False, "d": False},
        ),
    )


def _make_sa_item(expected: str = "12") -> CanonicalQuestion:
    uid = f"Q_test_sa_{expected}"
    return CanonicalQuestion(
        public=PublicItemDTO(
            content_uid=uid,
            item_id="T_SA_01",
            blueprint_id="TEST_SA",
            bai_hoc="Bài 17",
            muc_do="TH",
            loai_cau_hoi="SHORT_ANSWER",
            chi_bao_NLc=("CC1", "CC4"),
            stem="Kết quả của 3 * 4 là bao nhiêu?",
        ),
        secret=SecretEnvelope(content_uid=uid, dap_an_ngan=expected),
    )


def _make_stdin_float_item() -> CanonicalQuestion:
    uid = "Q_test_ec_stdin"
    return CanonicalQuestion(
        public=PublicItemDTO(
            content_uid=uid,
            item_id="T_EC_STDIN",
            blueprint_id="TEST_STDIN",
            bai_hoc="Bài 18",
            muc_do="TH",
            loai_cau_hoi="ESSAY_CODE",
            chi_bao_NLc=("CC4",),
            grading_mode="stdin_stdout",
            visible_tests=(
                TestCase(
                    name="vis_1",
                    is_hidden=False,
                    stdin="3.0\n",
                    expected_stdout="28.27",
                    match_mode="float_tol",
                    float_abs_tol=0.02,
                ),
            ),
        ),
        secret=SecretEnvelope(
            content_uid=uid,
            dap_an_mau="import math\nr = float(input())\nprint(round(math.pi * r * r, 2))\n",
            hidden_tests=(
                TestCase(
                    name="hid_1",
                    is_hidden=True,
                    stdin="1.0\n",
                    expected_stdout="3.14",
                    match_mode="float_tol",
                    float_abs_tol=0.02,
                ),
                TestCase(
                    name="hid_2",
                    is_hidden=True,
                    stdin="5.0\n",
                    expected_stdout="78.54",
                    match_mode="float_tol",
                    float_abs_tol=0.02,
                ),
            ),
            ast_rubric_checks={"require_input": True},
        ),
    )


def _make_function_call_item() -> CanonicalQuestion:
    uid = "Q_test_ec_func"
    return CanonicalQuestion(
        public=PublicItemDTO(
            content_uid=uid,
            item_id="T_EC_FUNC",
            blueprint_id="EC_FUNC_PRIME",
            bai_hoc="Bài 26",
            muc_do="VD",
            loai_cau_hoi="ESSAY_CODE",
            chi_bao_NLc=("CC4", "CS1", "CS3"),
            grading_mode="function_call",
            entry_function="la_so_nguyen_to",
            visible_tests=(
                TestCase(
                    name="vis_prime",
                    is_hidden=False,
                    call_args=(7,),
                    expected_return=True,
                ),
            ),
        ),
        secret=SecretEnvelope(
            content_uid=uid,
            dap_an_mau=(
                "def la_so_nguyen_to(n):\n"
                "    if n < 2:\n"
                "        return False\n"
                "    for i in range(2, int(n ** 0.5) + 1):\n"
                "        if n % i == 0:\n"
                "            return False\n"
                "    return True\n"
            ),
            hidden_tests=(
                TestCase(name="hid_0", is_hidden=True, call_args=(0,), expected_return=False),
                TestCase(name="hid_1", is_hidden=True, call_args=(1,), expected_return=False),
                TestCase(name="hid_2", is_hidden=True, call_args=(2,), expected_return=True),
                TestCase(name="hid_9", is_hidden=True, call_args=(9,), expected_return=False),
            ),
            ast_rubric_checks={
                "require_def": True,
                "required_functions": ["la_so_nguyen_to"],
                "require_return": True,
            },
        ),
    )


def _make_legacy_max_item() -> CanonicalQuestion:
    uid = "Q_test_ec_legacy"
    return CanonicalQuestion(
        public=PublicItemDTO(
            content_uid=uid,
            item_id="T_EC_LEGACY",
            blueprint_id="EC_MAX_VALUE",
            bai_hoc="Bài 22",
            muc_do="VD",
            loai_cau_hoi="ESSAY_CODE",
            chi_bao_NLc=("CC4", "CS2"),
            grading_mode="legacy_var_override",
            input_var_names=("nhiet_do",),
            visible_tests=(
                TestCase(
                    name="vis_max",
                    is_hidden=False,
                    var_overrides={"nhiet_do": [72, 91, 65, 84]},
                    expected_stdout="91",
                    match_mode="exact_trimmed",
                ),
            ),
        ),
        secret=SecretEnvelope(
            content_uid=uid,
            dap_an_mau=(
                "nhiet_do = [72, 91, 65, 84]\n"
                "m = nhiet_do[0]\n"
                "for x in nhiet_do:\n"
                "    if x > m:\n"
                "        m = x\n"
                "print(m)\n"
            ),
            hidden_tests=(
                TestCase(
                    name="hid_1",
                    is_hidden=True,
                    var_overrides={"nhiet_do": [-10, -2, -30]},
                    expected_stdout="-2",
                ),
                TestCase(
                    name="hid_2",
                    is_hidden=True,
                    var_overrides={"nhiet_do": [45, 120, 88]},
                    expected_stdout="120",
                ),
                TestCase(
                    name="hid_3",
                    is_hidden=True,
                    var_overrides={"nhiet_do": [33]},
                    expected_stdout="33",
                ),
            ),
            ast_rubric_checks={"require_for": True, "forbid_calls": ["max"]},
        ),
    )


class TestAutoGrader(unittest.TestCase):
    def setUp(self) -> None:
        self.grader = AutoGrader()

    def test_mcq_grading(self) -> None:
        item = _make_mcq_item()
        ok = self.grader.grade_submission(item, "c")
        self.assertEqual(ok.status, "PASS")
        self.assertEqual(ok.raw_score, 1.0)

        wrong = self.grader.grade_submission(item, {"choice": "A"})
        self.assertEqual(wrong.status, "WRONG_ANSWER")
        self.assertEqual(wrong.raw_score, 0.0)
        self.assertNotIn("C", wrong.sanitized_error_msg)

    def test_true_false_moet_2025_stepped_scores_without_leaking_truth_map(self) -> None:
        item = _make_tf_item()
        # Truth map: a=True, b=True, c=False, d=False
        cases = [
            ({"a": False, "b": False, "c": True, "d": True}, 0, MOET_TF_STEP_SCORES[0], "WRONG_ANSWER"),
            ({"a": True, "b": False, "c": True, "d": True}, 1, MOET_TF_STEP_SCORES[1], "WRONG_ANSWER"),
            ({"a": "Đúng", "b": "Đúng", "c": "Đúng", "d": "Đúng"}, 2, MOET_TF_STEP_SCORES[2], "WRONG_ANSWER"),
            ({"a": True, "b": True, "c": False, "d": True}, 3, MOET_TF_STEP_SCORES[3], "WRONG_ANSWER"),
            ({"a": True, "b": True, "c": False, "d": False}, 4, MOET_TF_STEP_SCORES[4], "PASS"),
        ]
        for payload, exp_cnt, exp_score, exp_status in cases:
            with self.subTest(correct_count=exp_cnt):
                diag = self.grader.grade_submission(item, payload)
                self.assertEqual(diag.status, exp_status)
                self.assertAlmostEqual(diag.raw_score, exp_score, places=4)
                self.assertEqual(diag.passed_visible, exp_cnt)
                if exp_score < 1.0:
                    self.assertEqual(diag.error_type, "WRONG_ANSWER")
                    self.assertNotIn("a=True", diag.sanitized_error_msg)
                    self.assertNotIn("c=False", diag.sanitized_error_msg)

    def test_short_answer_normalization_and_numeric_equivalence(self) -> None:
        num_item = _make_sa_item("12")
        self.assertEqual(self.grader.grade_submission(num_item, "  12.0  ").raw_score, 1.0)
        self.assertEqual(self.grader.grade_submission(num_item, {"answer": "12"}).status, "PASS")
        wrong = self.grader.grade_submission(num_item, "13")
        self.assertEqual(wrong.status, "WRONG_ANSWER")
        self.assertEqual(wrong.raw_score, 0.0)
        self.assertNotIn("12", wrong.sanitized_error_msg)

        str_item = _make_sa_item("Xin chao")
        self.assertEqual(self.grader.grade_submission(str_item, "  xin   CHAO ").raw_score, 1.0)

    def test_essay_code_stdin_stdout_float_tol(self) -> None:
        item = _make_stdin_float_item()
        diag = self.grader.grade_submission(item, item.secret.dap_an_mau)
        self.assertEqual(diag.status, "PASS", diag.sanitized_error_msg)
        self.assertEqual(diag.raw_score, 1.0)
        self.assertEqual(diag.passed_visible, 1)
        self.assertEqual(diag.passed_hidden, 2)
        self.assertFalse(diag.gaming_suspected)

    def test_essay_code_function_call_ignores_stray_prints_and_checks_return(self) -> None:
        item = _make_function_call_item()
        code_with_print = (
            "print('debug ngoai ham')\n"
            "def la_so_nguyen_to(n):\n"
            "    print('debug trong ham', n)\n"
            "    if n < 2:\n"
            "        return False\n"
            "    for i in range(2, n):\n"
            "        if n % i == 0:\n"
            "            return False\n"
            "    return True\n"
        )
        diag = self.grader.grade_submission(item, code_with_print)
        self.assertEqual(diag.status, "PASS", diag.sanitized_error_msg)
        self.assertEqual(diag.raw_score, 1.0)
        self.assertEqual(diag.passed_hidden, 4)

        # Học sinh quên return mà chỉ print -> phải rớt + vi phạm require_return
        code_no_return = "def la_so_nguyen_to(n):\n    print(True)\n"
        diag_no_ret = self.grader.grade_submission(item, code_no_return)
        self.assertNotEqual(diag_no_ret.status, "PASS")
        self.assertLess(diag_no_ret.ast_rubric_ratio, 1.0)
        self.assertTrue(any("return" in v for v in diag_no_ret.ast_rubric_violations))

    def test_essay_code_legacy_var_override_hardcode_gaming_cap_and_rubric(self) -> None:
        item = _make_legacy_max_item()

        # 1. Lời giải chuẩn PASS 1.0
        ok_diag = self.grader.grade_submission(item, item.secret.dap_an_mau)
        self.assertEqual(ok_diag.status, "PASS")
        self.assertEqual(ok_diag.raw_score, 1.0)
        self.assertFalse(ok_diag.gaming_suspected)

        # 2. Hardcode print(91) -> qua visible nhưng rớt 100% hidden -> gaming_suspected & <= 0.20
        spoof_diag = self.grader.grade_submission(item, "print(91)\n")
        self.assertEqual(spoof_diag.passed_visible, 1)
        self.assertEqual(spoof_diag.passed_hidden, 0)
        self.assertTrue(spoof_diag.gaming_suspected)
        self.assertLessEqual(spoof_diag.raw_score, 0.20)

        # 3. Dùng max() ở EC_MAX_VALUE -> qua hết test nhưng trả RUBRIC_VIOLATION
        cheat_max = "nhiet_do = [72, 91, 65, 84]\nfor _ in [1]:\n    pass\nprint(max(nhiet_do))\n"
        rubric_diag = self.grader.grade_submission(item, cheat_max)
        self.assertEqual(rubric_diag.status, "RUBRIC_VIOLATION")
        self.assertEqual(rubric_diag.error_type, "RUBRIC_VIOLATION")
        self.assertLess(rubric_diag.raw_score, 1.0)
        self.assertTrue(any("max" in v for v in rubric_diag.ast_rubric_violations))

    def test_hidden_test_io_never_appears_in_diagnosis_packet(self) -> None:
        uid = "Q_test_hidden_leak"
        item = CanonicalQuestion(
            public=PublicItemDTO(
                content_uid=uid,
                item_id="T_HIDDEN",
                blueprint_id="TEST_HID",
                bai_hoc="Bài 18",
                muc_do="TH",
                loai_cau_hoi="ESSAY_CODE",
                grading_mode="stdin_stdout",
                visible_tests=(
                    TestCase(name="vis", is_hidden=False, stdin="10\n", expected_stdout="20"),
                ),
            ),
            secret=SecretEnvelope(
                content_uid=uid,
                dap_an_mau="x = int(input())\nprint(x * 2)\n",
                hidden_tests=(
                    TestCase(
                        name="hid_secret",
                        is_hidden=True,
                        stdin="SECRET_HIDDEN_IN_999\n",
                        expected_stdout="SECRET_HIDDEN_OUT_888",
                    ),
                ),
            ),
        )
        # Chạy code sẽ ném ValueError khi int('SECRET_HIDDEN_IN_999') ở test ẩn!
        diag = self.grader.grade_submission(item, "x = int(input())\nprint(x * 2)\n")
        packet_json = json.dumps(diag.to_dict(), ensure_ascii=False)
        self.assertNotIn("SECRET_HIDDEN_IN_999", packet_json)
        self.assertNotIn("SECRET_HIDDEN_OUT_888", packet_json)
        self.assertEqual(len(diag.visible_diffs), 1)
        self.assertEqual(diag.total_hidden, 1)
        self.assertEqual(diag.passed_hidden, 0)

    def test_reverse_sandbox_check_candidate_solves_any_hidden_test(self) -> None:
        item = _make_legacy_max_item()
        # Lời giải hoàn chỉnh bị LLM làm rò -> trả True
        self.assertTrue(
            self.grader.check_candidate_solves_any_hidden_test(item, item.secret.dap_an_mau)
        )
        # Hardcode chỉ in test mẫu 91 -> không qua test ẩn nào -> trả False
        self.assertFalse(
            self.grader.check_candidate_solves_any_hidden_test(item, "print(91)\n")
        )
        # Mã giả có chỗ trống ___ -> lỗi cú pháp -> trả False
        self.assertFalse(
            self.grader.check_candidate_solves_any_hidden_test(item, "for x in nhiet_do:\n    ___\n")
        )


if __name__ == "__main__":
    unittest.main()

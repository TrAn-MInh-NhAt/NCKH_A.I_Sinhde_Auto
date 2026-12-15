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

    # ------------------------------------------------------------------
    # Pha 4 (TT-01): Kiểm thử hồi quy chuyên sâu AG-01..AG-04
    # ------------------------------------------------------------------
    def test_total_tests_zero_returns_config_error_fail_closed(self) -> None:
        uid = "Q_ag01_zero_tests"
        zero_test_item = CanonicalQuestion(
            public=PublicItemDTO(
                content_uid=uid,
                item_id="T_ZERO_TESTS",
                blueprint_id="EC_EMPTY_ORACLE",
                bai_hoc="Bài 20",
                muc_do="TH",
                loai_cau_hoi="ESSAY_CODE",
                grading_mode="stdin_stdout",
                visible_tests=(),
            ),
            secret=SecretEnvelope(
                content_uid=uid,
                dap_an_mau="print(123)\n",
                hidden_tests=(),
            ),
        )
        diag = self.grader.grade_submission(zero_test_item, "print(123)\n")
        self.assertEqual(diag.status, "CONFIG_ERROR")
        self.assertEqual(diag.raw_score, 0.0)

    def test_float_addition_0_1_plus_0_2_passes_default_exact_trimmed_mode(self) -> None:
        uid = "Q_ag02_ieee_float"
        item = CanonicalQuestion(
            public=PublicItemDTO(
                content_uid=uid,
                item_id="T_IEEE754",
                blueprint_id="EC_FLOAT_SUM",
                bai_hoc="Bài 17",
                muc_do="TH",
                loai_cau_hoi="ESSAY_CODE",
                grading_mode="stdin_stdout",
                visible_tests=(
                    TestCase(
                        name="vis_01_02",
                        is_hidden=False,
                        stdin="",
                        expected_stdout="0.3",
                        match_mode="exact_trimmed",
                    ),
                ),
            ),
            secret=SecretEnvelope(
                content_uid=uid,
                dap_an_mau="print(0.1 + 0.2)\n",
                hidden_tests=(
                    TestCase(
                        name="hid_03_06",
                        is_hidden=True,
                        stdin="",
                        expected_stdout="0.9",
                        match_mode="exact_trimmed",
                    ),
                ),
            ),
        )
        # Kiểm tra ca 0.1 + 0.2 == 0.30000000000000004 khớp "0.3"
        single_item = CanonicalQuestion(
            public=item.public,
            secret=SecretEnvelope(content_uid=uid, dap_an_mau="print(0.1 + 0.2)\n", hidden_tests=()),
        )
        diag = self.grader.grade_submission(single_item, "print(0.1 + 0.2)\n")
        self.assertEqual(diag.status, "PASS", diag.sanitized_error_msg)
        self.assertEqual(diag.raw_score, 1.0)

    def test_return_value_tight_tolerance_rejects_0_309_vs_0_30(self) -> None:
        uid = "Q_ag02_ret_tol"
        item = CanonicalQuestion(
            public=PublicItemDTO(
                content_uid=uid,
                item_id="T_RET_TOL",
                blueprint_id="EC_RET_FLOAT",
                bai_hoc="Bài 26",
                muc_do="TH",
                loai_cau_hoi="ESSAY_CODE",
                grading_mode="function_call",
                entry_function="tinh_ty_le",
                visible_tests=(
                    TestCase(
                        name="vis_ret",
                        is_hidden=False,
                        call_args=(3, 10),
                        expected_return=0.30,
                    ),
                ),
            ),
            secret=SecretEnvelope(
                content_uid=uid,
                dap_an_mau="def tinh_ty_le(a, b):\n    return a / b\n",
                hidden_tests=(
                    TestCase(
                        name="hid_ret",
                        is_hidden=True,
                        call_args=(1, 10),
                        expected_return=0.10,
                    ),
                ),
            ),
        )
        ok_diag = self.grader.grade_submission(item, "def tinh_ty_le(a, b):\n    return a / b\n")
        self.assertEqual(ok_diag.status, "PASS")
        self.assertEqual(ok_diag.raw_score, 1.0)

        # Sai lệch 0.009 (0.309 vs 0.30) vượt xa 1e-5 -> PHẢI bị từ chối!
        bad_diag = self.grader.grade_submission(item, "def tinh_ty_le(a, b):\n    return (a / b) + 0.009\n")
        self.assertNotEqual(bad_diag.status, "PASS")
        self.assertEqual(bad_diag.passed_visible, 0)
        self.assertEqual(bad_diag.passed_hidden, 0)

    def test_vietnamese_comma_decimal_12_5_passes_short_answer_and_stdout(self) -> None:
        sa_item = _make_sa_item("12.5")
        sa_diag = self.grader.grade_submission(sa_item, "  12,5  ")
        self.assertEqual(sa_diag.status, "PASS")
        self.assertEqual(sa_diag.raw_score, 1.0)

        sa_item_vn = _make_sa_item("12,5")
        self.assertEqual(self.grader.grade_submission(sa_item_vn, "12.5").raw_score, 1.0)

        # Cũng kiểm tra trên stdout đơn giá trị số thập phân dấu phẩy
        uid = "Q_ag03_comma_stdout"
        ec_item = CanonicalQuestion(
            public=PublicItemDTO(
                content_uid=uid,
                item_id="T_COMMA_OUT",
                blueprint_id="EC_COMMA",
                bai_hoc="Bài 18",
                muc_do="NB",
                loai_cau_hoi="ESSAY_CODE",
                grading_mode="stdin_stdout",
                visible_tests=(
                    TestCase(name="v1", is_hidden=False, stdin="25\n", expected_stdout="12.5", match_mode="float_tol"),
                ),
            ),
            secret=SecretEnvelope(
                content_uid=uid,
                dap_an_mau="n = float(input())\nprint(n / 2)\n",
                hidden_tests=(
                    TestCase(name="h1", is_hidden=True, stdin="15\n", expected_stdout="7.5", match_mode="float_tol"),
                ),
            ),
        )
        ec_diag = self.grader.grade_submission(
            ec_item,
            "s = input().replace(',', '.')\nval = float(s) / 2\nprint(str(val).replace('.', ','))\n",
        )
        self.assertEqual(ec_diag.status, "PASS")
        self.assertEqual(ec_diag.raw_score, 1.0)

    def test_multi_item_comma_list_stdout_not_corrupted_by_decimal_comma(self) -> None:
        uid = "Q_ag03_csv_list"
        ec_item = CanonicalQuestion(
            public=PublicItemDTO(
                content_uid=uid,
                item_id="T_CSV_OUT",
                blueprint_id="EC_CSV",
                bai_hoc="Bài 22",
                muc_do="TH",
                loai_cau_hoi="ESSAY_CODE",
                grading_mode="stdin_stdout",
                visible_tests=(
                    TestCase(name="v1", is_hidden=False, stdin="", expected_stdout="12, 5"),
                ),
            ),
            secret=SecretEnvelope(content_uid=uid, dap_an_mau="print('12, 5')\n", hidden_tests=()),
        )
        # "12.5" không được khớp bừa với danh sách 2 phần tử "12, 5"
        bad_diag = self.grader.grade_submission(ec_item, "print('12.5')\n")
        self.assertNotEqual(bad_diag.status, "PASS")

    def test_nested_return_inside_inner_function_fails_outer_require_return_rubric(self) -> None:
        item = _make_function_call_item()
        nested_spoof = (
            "def la_so_nguyen_to(n):\n"
            "    def inner():\n"
            "        return True\n"
            "    inner()\n"
        )
        diag = self.grader.grade_submission(item, nested_spoof)
        self.assertNotEqual(diag.status, "PASS")
        self.assertLess(diag.ast_rubric_ratio, 1.0)
        self.assertTrue(any("return" in v.lower() for v in diag.ast_rubric_violations))

    def test_wrong_function_name_fails_required_functions_rubric(self) -> None:
        item = _make_function_call_item()
        wrong_name_code = (
            "def kiem_tra_snt_khac_ten(n):\n"
            "    if n < 2:\n"
            "        return False\n"
            "    return True\n"
        )
        diag = self.grader.grade_submission(item, wrong_name_code)
        self.assertNotEqual(diag.status, "PASS")
        self.assertLess(diag.raw_score, 1.0)

    def test_lesson_26_hybrid_def_plus_top_level_print_grades_consistently(self) -> None:
        uid = "Q_ag04_b26_hybrid"
        hybrid_code = (
            "def binh_phuong(x):\n"
            "    return x * x\n"
            "n = 6\n"
            "print(binh_phuong(n))\n"
        )
        item = CanonicalQuestion(
            public=PublicItemDTO(
                content_uid=uid,
                item_id="T_B26_HYBRID",
                blueprint_id="EC_B26_HYBRID",
                bai_hoc="Bài 26",
                muc_do="TH",
                loai_cau_hoi="ESSAY_CODE",
                grading_mode="legacy_var_override",
                entry_function="binh_phuong",
                input_var_names=("n",),
                visible_tests=(
                    TestCase(
                        name="vis_var",
                        is_hidden=False,
                        var_overrides={"n": 6},
                        expected_stdout="36",
                    ),
                ),
            ),
            secret=SecretEnvelope(
                content_uid=uid,
                dap_an_mau=hybrid_code,
                hidden_tests=(
                    TestCase(
                        name="hid_var1",
                        is_hidden=True,
                        var_overrides={"n": 9},
                        expected_stdout="81",
                    ),
                    TestCase(
                        name="hid_fn1",
                        is_hidden=True,
                        call_args=(12,),
                        expected_return=144,
                    ),
                ),
                ast_rubric_checks={
                    "require_def": True,
                    "required_functions": ["binh_phuong"],
                    "require_return": True,
                },
            ),
        )
        diag = self.grader.grade_submission(item, hybrid_code)
        self.assertEqual(diag.status, "PASS", diag.sanitized_error_msg)
        self.assertEqual(diag.raw_score, 1.0)
        self.assertEqual(diag.passed_hidden, 2)

    def test_dynamic_negative_step_slice_caught_when_rubric_forbids_neg_step(self) -> None:
        uid = "Q_sb03_rev_str"
        item = CanonicalQuestion(
            public=PublicItemDTO(
                content_uid=uid,
                item_id="T_REV_STR",
                blueprint_id="EC_REVERSE_STRING",
                bai_hoc="Bài 24",
                muc_do="TH",
                loai_cau_hoi="ESSAY_CODE",
                grading_mode="legacy_var_override",
                input_var_names=("s",),
                visible_tests=(
                    TestCase(name="v1", is_hidden=False, var_overrides={"s": "abc"}, expected_stdout="cba"),
                ),
            ),
            secret=SecretEnvelope(
                content_uid=uid,
                dap_an_mau="s = 'abc'\nres = ''\nfor ch in s:\n    res = ch + res\nprint(res)\n",
                hidden_tests=(
                    TestCase(name="h1", is_hidden=True, var_overrides={"s": "Tin10"}, expected_stdout="01niT"),
                ),
                ast_rubric_checks={"require_for": True, "forbid_neg_step_slice": True},
            ),
        )
        # Lách bằng bước nhảy biến động k = -1 -> runtime hook + rubric chặn đứng!
        bypass_code = "s = 'abc'\nfor _ in [1]:\n    k = -1\nprint(s[::k])\n"
        diag = self.grader.grade_submission(item, bypass_code)
        self.assertNotEqual(diag.status, "PASS")
        self.assertLess(diag.raw_score, 1.0)


if __name__ == "__main__":
    unittest.main()

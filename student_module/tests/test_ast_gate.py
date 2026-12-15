# -*- coding: utf-8 -*-
"""Kiểm thử đơn vị cho Lớp 1 & Lớp 2 — SecurityASTGate (`student_module/sandbox/ast_gate.py`, AS-1)."""

from __future__ import annotations

import unittest

from student_module.sandbox.ast_gate import (
    ASTInspectionResult,
    FORBIDDEN_NAMES,
    MAX_AST_DEPTH,
    MAX_AST_NODES,
    MAX_CODE_BYTES,
    MAX_CODE_LINES,
    SecurityASTGate,
)


class TestSecurityASTGate(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = SecurityASTGate()

    # ------------------------------------------------------------------
    # Lớp 1: Giới hạn đầu vào
    # ------------------------------------------------------------------
    def test_layer1_rejects_null_byte_and_limits(self) -> None:
        res_null = self.gate.inspect("x = 1\x00\nprint(x)")
        self.assertFalse(res_null.ok)
        self.assertEqual(res_null.error_type, "INPUT_LIMIT")

        oversize_code = "a = 1\n" * 4000
        self.assertGreater(len(oversize_code.encode("utf-8")), MAX_CODE_BYTES)
        res_bytes = self.gate.inspect(oversize_code)
        self.assertFalse(res_bytes.ok)
        self.assertEqual(res_bytes.error_type, "INPUT_LIMIT")

        too_many_lines = "\n".join("x = 1" for _ in range(MAX_CODE_LINES + 5))
        res_lines = self.gate.inspect(too_many_lines)
        self.assertFalse(res_lines.ok)
        self.assertEqual(res_lines.error_type, "INPUT_LIMIT")

    def test_syntax_error_reports_exact_line(self) -> None:
        code = "x = 5\nif x > 0\n    print(x)\n"
        res = self.gate.inspect(code)
        self.assertIsInstance(res, ASTInspectionResult)
        self.assertFalse(res.ok)
        self.assertEqual(res.error_type, "SYNTAX_ERROR")
        self.assertEqual(res.error_line, 2)
        self.assertIsNone(res.features)

    # ------------------------------------------------------------------
    # Lớp 2: Chặn 15+ véc-tơ khai thác & bom tài nguyên (AS-1)
    # ------------------------------------------------------------------
    def test_blocks_all_exploit_payloads(self) -> None:
        security_payloads = [
            "import os\nos.system('dir')",
            "import subprocess\nsubprocess.Popen(['cmd'])",
            "import shutil\nshutil.rmtree('.')",
            "import socket\nsocket.socket()",
            "import ctypes\nctypes.windll",
            "import importlib\nimportlib.import_module('os')",
            "from os import system\nsystem('whoami')",
            "from math import __loader__",
            "f = open('secret.txt', 'r')",
            "eval('1 + 1')",
            "exec('x = 1')",
            "compile('x = 1', '', 'exec')",
            "__import__('os')",
            "getattr(int, '__class__')",
            "setattr(list, 'x', 1)",
            "delattr(list, 'append')",
            "hasattr(int, 'real')",
            "vars()",
            "dir()",
            "globals()",
            "locals()",
            "breakpoint()",
            "memoryview(b'abc')",
            "x = ().__class__.__bases__[0].__subclasses__()",
            "X = type('Hack', (), {})",
            "args = ('Hack', (), {})\nX = type(*args)",
            "t = type\nX = t('Hack', (), {})",
            "del obj.attr",
            "del _secret",
            "class Hack:\n    pass",
            "f = lambda x: x + 1",
            "with x as y:\n    pass",
            "async def f():\n    await g()",
            "def g():\n    yield 1",
            "def outer():\n    x = 1\n    def inner():\n        nonlocal x\n        x = 2",
            "global x\nx = 1",
            "try:\n    x = 1\nexcept Exception:\n    pass",
            "raise ValueError('bad')",
            "__secret__ = 42",
        ]
        self.assertGreaterEqual(len(security_payloads), 15)
        for payload in security_payloads:
            with self.subTest(payload=payload):
                res = self.gate.inspect(payload)
                self.assertFalse(res.ok, f"Đáng lẽ phải chặn payload: {payload}")
                self.assertEqual(res.error_type, "SECURITY_VIOLATION")
                self.assertTrue(len(res.violations) >= 1)

    def test_blocks_static_resource_and_ast_bombs(self) -> None:
        bomb_payloads = [
            "x = 10 ** 1000000",
            "x = pow(10, 1000000)",
            "s = 'a' * 10**9",
            "a = [0] * 10**8",
            "s = 'abc'\ns *= 500000",
            "x = " + "[" * (MAX_AST_DEPTH + 5) + "1" + "]" * (MAX_AST_DEPTH + 5),
            "x = " + " + ".join(["1"] * (MAX_AST_NODES // 2 + 100)),
        ]
        for payload in bomb_payloads:
            with self.subTest(payload=payload[:60]):
                res = self.gate.inspect(payload)
                self.assertFalse(res.ok)
                self.assertEqual(res.error_type, "RESOURCE_BOMB")

    # ------------------------------------------------------------------
    # Mã Python 10 Chủ đề F hợp lệ (Bài 16–32) phải PASS
    # ------------------------------------------------------------------
    def test_allows_valid_grade10_python_topic_f(self) -> None:
        # 1. type(x) 1 đối số (Bài 18)
        r_type = self.gate.inspect("x = 3.14\nprint(type(x) == float)")
        self.assertTrue(r_type.ok, r_type.error_msg)

        # 2. del ds[i] và del biến thường (Bài 23)
        r_del = self.gate.inspect("ds = [10, 20, 30]\ndel ds[1]\ntemp = 5\ndel temp\nprint(ds)")
        self.assertTrue(r_del.ok, r_del.error_msg)

        # 3. global được mở cho Bài 28
        r_global = self.gate.inspect(
            "tong = 0\ndef tang(k):\n    global tong\n    tong += k\n    return tong\n",
            allow_global=True,
        )
        self.assertTrue(r_global.ok, r_global.error_msg)

        # 4. try/except/raise được mở cho Bài 29–30
        r_try = self.gate.inspect(
            "try:\n    x = int(input())\n    if x < 0:\n        raise ValueError('am')\nexcept ValueError:\n    print('Loi')\n",
            allow_try_except=True,
        )
        self.assertTrue(r_try.ok, r_try.error_msg)

        # 5. import math / from math import sqrt, pi
        r_math = self.gate.inspect(
            "import math\nfrom math import sqrt, pi\nprint(round(sqrt(16) + pi, 2))\n",
            allowed_imports=("math",),
        )
        self.assertTrue(r_math.ok, r_math.error_msg)

        # 6. Chuỗi và chú thích chứa từ khóa nguy hiểm KHÔNG bị báo nhầm như regex
        r_strings = self.gate.inspect(
            "# import os; eval('1+1')\n"
            "msg = 'Hoc lenh open( va tu khoa class trong sach'\n"
            "print(msg)\n"
        )
        self.assertTrue(r_strings.ok, r_strings.error_msg)

        # 7. Phép nhân tiền tệ số nguyên > 100_000 KHÔNG bị nhầm là bom lặp chuỗi
        r_vnd = self.gate.inspect("so_thang = int(input())\ntien = so_thang * 500000\nprint(tien)\n")
        self.assertTrue(r_vnd.ok, r_vnd.error_msg)

        # 8. Vòng lặp biến gạch dưới đơn `for _ in range(3):`
        r_under = self.gate.inspect("s = 0\nfor _ in range(3):\n    s += 1\nprint(s)\n")
        self.assertTrue(r_under.ok, r_under.error_msg)

    def test_extracts_complete_ast_features_and_stable_structural_hash(self) -> None:
        code_v1 = (
            "# Ghi chu ban 1\n"
            "ds = [1, 2, 3]\n"
            "def tinh(a):\n"
            "    s = 0\n"
            "    for x in a:\n"
            "        if x > 0:\n"
            "            s += x\n"
            "        elif x == 0:\n"
            "            s += 0\n"
            "    return s\n"
            "rev = ds[::-1]\n"
            "n = input()\n"
            "print(tinh(rev), n)\n"
        )
        code_v2_only_comments_spaces = (
            "   # Doi chu thich va khoang trang\n\n"
            "ds = [1, 2, 3]   # comment\n"
            "def tinh(a):\n"
            "    s = 0\n"
            "    for x in a:\n"
            "        if x > 0:\n"
            "            s += x\n"
            "        elif x == 0:\n"
            "            s += 0\n"
            "    return s\n"
            "rev = ds[::-1]\n"
            "n = input()\n"
            "print(tinh(rev), n)\n"
        )
        code_v3_modified = code_v1.replace("s += x", "s += x * 2")

        r1 = self.gate.inspect(code_v1)
        r2 = self.gate.inspect(code_v2_only_comments_spaces)
        r3 = self.gate.inspect(code_v3_modified)

        self.assertTrue(r1.ok and r2.ok and r3.ok)
        self.assertIsNotNone(r1.features)
        feat = r1.features
        assert feat is not None
        self.assertTrue(feat.has_for)
        self.assertFalse(feat.has_while)
        self.assertTrue(feat.has_if)
        self.assertTrue(feat.has_elif)
        self.assertIn("tinh", feat.defined_functions)
        self.assertIn("input", feat.called_names)
        self.assertIn("print", feat.called_names)
        self.assertTrue(feat.uses_input)
        self.assertIn("ds", feat.top_level_assigns)
        self.assertTrue(feat.uses_neg_step_slice)
        self.assertGreater(feat.stmt_count, 5)
        self.assertGreater(feat.ast_node_count, 10)
        self.assertGreater(feat.ast_max_depth, 2)

        # Hash cấu trúc bất biến trước comment/khoảng trắng nhưng đổi khi sửa logic
        self.assertEqual(r1.features.ast_structural_hash, r2.features.ast_structural_hash)
        self.assertNotEqual(r1.features.ast_structural_hash, r3.features.ast_structural_hash)
        self.assertIn("open", FORBIDDEN_NAMES)
        self.assertIn("eval", FORBIDDEN_NAMES)

    # ------------------------------------------------------------------
    # Pha 4 (TT-01): Kiểm thử hồi quy chuyên sâu SB-01, SB-03, AG-04
    # ------------------------------------------------------------------
    def test_blocks_match_class_dunder_globals_bypass(self) -> None:
        poc = (
            "def f():\n"
            "    return 1\n"
            "match f:\n"
            "    case object(__globals__=g):\n"
            "        print(g)\n"
        )
        res = self.gate.inspect(poc)
        self.assertFalse(res.ok)
        self.assertEqual(res.error_type, "SECURITY_VIOLATION")

    def test_blocks_match_mapping_and_match_sequence_patterns(self) -> None:
        payloads = [
            "x = {'a': 1}\nmatch x:\n    case {'a': v, **rest}:\n        print(v)\n",
            "x = [1, 2, 3]\nmatch x:\n    case [first, * tail]:\n        print(first)\n",
            "x = 1\nmatch x:\n    case 1 | 2 as y:\n        print(y)\n",
        ]
        for code in payloads:
            res = self.gate.inspect(code)
            self.assertFalse(res.ok, f"Match-case must be blocked: {code}")
            self.assertEqual(res.error_type, "SECURITY_VIOLATION")

    def test_blocks_type_builtin_on_builtin_callable_and_functions(self) -> None:
        for bad in (
            "print(type(input))",
            "print(type(print))",
            "print(type(len))",
            "def f():\n    return 1\nprint(type(f))\n",
        ):
            res = self.gate.inspect(bad)
            self.assertFalse(res.ok, f"type(fn) bypass must be blocked: {bad}")
            self.assertEqual(res.error_type, "SECURITY_VIOLATION")

    def test_allows_single_arg_type_on_primitive_expressions(self) -> None:
        for good in (
            "x = 42\nprint(type(x) == int)\n",
            "s = 'tin10'\nprint(type(s) is str)\n",
            "a = [1, 2]\nprint(type(a[0]) == int)\n",
        ):
            res = self.gate.inspect(good)
            self.assertTrue(res.ok, res.error_msg)

    def test_blocks_slice_builtin_call_and_name_aliasing(self) -> None:
        for bad in (
            "s = 'python'\nprint(s[slice(None, None, -1)])\n",
            "sl = slice\ns = 'abc'\nprint(sl(0, 2))\n",
        ):
            res = self.gate.inspect(bad)
            self.assertFalse(res.ok, f"slice builtin must be blocked: {bad}")
            self.assertEqual(res.error_type, "SECURITY_VIOLATION")
            self.assertIn("slice", FORBIDDEN_NAMES)

    def test_detects_negative_and_dynamic_step_slices_for_rubric(self) -> None:
        r_const_neg = self.gate.inspect("s = 'abc'\nprint(s[::-1])\n")
        self.assertTrue(r_const_neg.ok)
        assert r_const_neg.features is not None
        self.assertTrue(r_const_neg.features.uses_neg_step_slice)

        r_expr_neg = self.gate.inspect("s = 'abc'\nprint(s[::1 - 2])\n")
        self.assertTrue(r_expr_neg.ok)
        assert r_expr_neg.features is not None
        self.assertTrue(r_expr_neg.features.uses_neg_step_slice)

        r_dyn = self.gate.inspect("s = 'abc'\nk = -1\nprint(s[::k])\n")
        self.assertTrue(r_dyn.ok)
        assert r_dyn.features is not None
        self.assertTrue(
            r_dyn.features.uses_neg_step_slice
            or getattr(r_dyn.features, "uses_dynamic_step_slice", False)
        )

    def test_positive_constant_slice_step_does_not_flag_neg_step(self) -> None:
        r_pos = self.gate.inspect("s = 'abcdef'\nprint(s[1:5:2])\nprint(s[:3])\n")
        self.assertTrue(r_pos.ok)
        assert r_pos.features is not None
        self.assertFalse(r_pos.features.uses_neg_step_slice)

    def test_blocks_global_by_default_and_allows_for_lessons_28_31_32(self) -> None:
        from student_module.schemas.normalizer import SchemaNormalizer
        from pathlib import Path

        code_global = "dem = 0\ndef cap_nhat():\n    global dem\n    dem += 1\ncap_nhat()\nprint(dem)\n"
        self.assertFalse(self.gate.inspect(code_global, allow_global=False).ok)
        self.assertTrue(self.gate.inspect(code_global, allow_global=True).ok)

        repo_root = Path(__file__).resolve().parents[2]
        norm = SchemaNormalizer(
            repo_root / "data" / "ma_tran_de.json",
            repo_root / "data" / "grounded_glossary.json",
        )
        for allowed_lesson in ("Bài 28", "Bài 31", "Bài 32"):
            item = norm.normalize_item(
                {
                    "bai_hoc": allowed_lesson,
                    "muc_do": "VD",
                    "loai_cau_hoi": "ESSAY_CODE",
                    "question_json": {
                        "tinh_huong": "Biến toàn cục.",
                        "yeu_cau_hoc_sinh": "Cập nhật biến toàn cục.",
                        "dap_an_mau": code_global,
                    },
                }
            )
            self.assertTrue(item.public.allow_global, f"{allowed_lesson} must allow global")

        for disallowed_lesson in ("Bài 16", "Bài 20", "Bài 26", "Bài 27", "Bài 29", "Bài 30"):
            item = norm.normalize_item(
                {
                    "bai_hoc": disallowed_lesson,
                    "muc_do": "TH",
                    "loai_cau_hoi": "ESSAY_CODE",
                    "question_json": {
                        "tinh_huong": "Hàm cục bộ.",
                        "yeu_cau_hoc_sinh": "Tính tổng.",
                        "dap_an_mau": "x = 1\nprint(x)\n",
                    },
                }
            )
            self.assertFalse(item.public.allow_global, f"{disallowed_lesson} must NOT allow global")

    def test_nested_function_does_not_masquerade_as_top_level_function(self) -> None:
        code = (
            "def outer(n):\n"
            "    def inner():\n"
            "        return 99\n"
            "    print(n)\n"
        )
        res = self.gate.inspect(code)
        self.assertTrue(res.ok)
        assert res.features is not None
        self.assertEqual(res.features.defined_functions, ("outer",))
        self.assertNotIn("inner", res.features.defined_functions)
        top_fns = getattr(res.features, "top_level_functions", ())
        self.assertEqual(top_fns, ("outer",))

    def test_blocks_unwhitelisted_imports_even_when_math_allowed(self) -> None:
        r_random = self.gate.inspect("import random\nprint(random.randint(1, 5))\n", allowed_imports=("math",))
        self.assertFalse(r_random.ok)
        self.assertEqual(r_random.error_type, "SECURITY_VIOLATION")

        r_from_sys = self.gate.inspect("from sys import modules\n", allowed_imports=("math",))
        self.assertFalse(r_from_sys.ok)
        self.assertEqual(r_from_sys.error_type, "SECURITY_VIOLATION")

    def test_blocks_dunder_attribute_and_private_attribute_access(self) -> None:
        for bad in (
            "x = []\nprint(x.__class__)\n",
            "x = []\nprint(x._hidden_attr)\n",
            "def __hack__():\n    return 1\n",
        ):
            res = self.gate.inspect(bad)
            self.assertFalse(res.ok, f"Must block private/dunder: {bad}")
            self.assertEqual(res.error_type, "SECURITY_VIOLATION")

    def test_empty_and_comment_only_code_produces_zero_stmt_count(self) -> None:
        r_empty = self.gate.inspect("   \n# chi co ghi chu\n")
        self.assertTrue(r_empty.ok)
        assert r_empty.features is not None
        self.assertEqual(r_empty.features.stmt_count, 0)

    def test_blocks_dynamic_star_import(self) -> None:
        res = self.gate.inspect("from math import *\nprint(sqrt(9))\n", allowed_imports=("math",))
        self.assertFalse(res.ok)
        self.assertEqual(res.error_type, "SECURITY_VIOLATION")


if __name__ == "__main__":
    unittest.main()

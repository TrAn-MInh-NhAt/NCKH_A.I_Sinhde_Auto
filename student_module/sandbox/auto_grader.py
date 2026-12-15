# -*- coding: utf-8 -*-
"""
Bộ Chấm Tự động Đa Test-case 3 Chế độ (`AutoGrader`) cho cả 4 dạng đề 2025–2026:
- `MCQ`: So khớp phương án duy nhất (`1.0` / `0.0`).
- `TRUE_FALSE`: Thang điểm bậc thang Bộ GD&ĐT 2025 (`0.0 / 0.10 / 0.25 / 0.50 / 1.0`),
  không bao giờ làm lộ `tf_truth_map`.
- `SHORT_ANSWER`: So khớp sau chuẩn hóa chuỗi (cắt/gộp khoảng trắng, bỏ hoa/thường,
  tương đương số học `12 == 12.0`).
- `ESSAY_CODE`:
  * Cổng AST (`SecurityASTGate`) + kiểm tra `ast_rubric_checks` (`require_for`, `require_while`,
    `require_def`, `required_functions`, `require_return`, `forbid_calls`/`forbidden_calls`,
    `forbid_neg_step_slice`, `require_calls`, `require_if`, `require_elif`, `require_input`).
  * Hỗ trợ trọn vẹn 3 chế độ chấm: `stdin_stdout` (`exact_trimmed` / `token_normalized` /
    `float_tol` / `case_insensitive`), `function_call`, và `legacy_var_override`.
  * Trần thời gian tổng `8.0s` / lần nộp bài, `2.0s` / test-case.
  * Công thức điểm Mục 5.4-D1: `raw_score = 0.80 * (passed_all / total_tests) + 0.20 * ast_rubric_ratio`.
  * Mũ Chống Gian lận (Anti-Gaming Cap): nếu `total_hidden > 0 and passed_hidden == 0`,
    khống chế cứng `raw_score = min(raw_score, 0.20)` và `gaming_suspected = True`.
  * Cô lập tuyệt đối `hidden_tests`: 0 dữ liệu vào/ra test ẩn trong `DeterministicErrorDiagnosisPacket`.
  * Cung cấp `check_candidate_solves_any_hidden_test()` cho Reverse-Sandbox Anti-Leak Check.
"""

from __future__ import annotations

import ast
import math
import re
import time
from typing import Any, Mapping, Optional, Sequence

from student_module.sandbox.ast_gate import SecurityASTGate
from student_module.sandbox.executor import (
    DEFAULT_TIMEOUT_SEC,
    SandboxExecutor,
    SandboxRunResult,
    SubprocessSandbox,
    sanitize_error_message,
)
from student_module.schemas.models import (
    ASTFeatures,
    CanonicalQuestion,
    DeterministicErrorDiagnosisPacket,
    TestCase,
    VisibleTestDiff,
)

MOET_TF_STEP_SCORES: dict[int, float] = {
    0: 0.0,
    1: 0.10,
    2: 0.25,
    3: 0.50,
    4: 1.0,
}

DEFAULT_TOTAL_TIMEOUT_SEC: float = 8.0
_STATUS_SEVERITY: dict[str, int] = {
    "SECURITY_VIOLATION": 6,
    "MEMORY_LIMIT_EXCEEDED": 5,
    "OUTPUT_LIMIT_EXCEEDED": 4,
    "TIME_LIMIT_EXCEEDED": 3,
    "RUNTIME_ERROR": 2,
    "WRONG_ANSWER": 1,
    "PASS": 0,
}


def _parse_bool_answer(val: Any) -> Optional[bool]:
    if isinstance(val, bool):
        return val
    if val is None:
        return None
    text = str(val).strip().lower()
    if text in ("đúng", "dung", "true", "đ", "d", "1", "yes"):
        return True
    if text in ("sai", "false", "s", "0", "no"):
        return False
    return None


def _normalize_short_answer_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


_ZERO_PADDED_INT_RE = re.compile(r"^[+-]?0\d+$")
_VI_COMMA_DECIMAL_RE = re.compile(r"^[+-]?\d+,\d+$")


def _try_parse_finite_float(text: str) -> Optional[float]:
    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    if "." not in cleaned and _VI_COMMA_DECIMAL_RE.match(cleaned):
        cleaned = cleaned.replace(",", ".")
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if math.isnan(val) or math.isinf(val):
        return None
    return val


def match_short_answer(student_answer: str, expected_answer: str) -> bool:
    """So khớp câu trả lời ngắn: chuẩn hóa khoảng trắng, bỏ hoa/thường, dấu phẩy thập phân VN và tương đương số học."""
    norm_stu = _normalize_short_answer_text(student_answer)
    norm_exp = _normalize_short_answer_text(expected_answer)
    if not norm_exp:
        return False
    if norm_stu == norm_exp:
        return True

    if _ZERO_PADDED_INT_RE.match(norm_stu) or _ZERO_PADDED_INT_RE.match(norm_exp):
        return False

    stu_num = _try_parse_finite_float(norm_stu)
    exp_num = _try_parse_finite_float(norm_exp)
    if stu_num is not None and exp_num is not None:
        return math.isclose(stu_num, exp_num, rel_tol=1e-6, abs_tol=1e-9)
    return False


def _clean_lines_trimmed(text: str) -> str:
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return ""
    return "\n".join(line.rstrip() for line in normalized.splitlines())


def match_stdout(
    actual: str,
    expected: str,
    *,
    match_mode: str = "exact_trimmed",
    float_rel_tol: float = 1e-4,
    float_abs_tol: float = 1e-5,
) -> bool:
    """Đối chiếu đầu ra stdout theo 5 chế độ chuẩn: exact_trimmed (có tự cứu float 0.1+0.2), strict_text, token_normalized, float_tol, case_insensitive."""
    mode = str(match_mode or "exact_trimmed").strip().lower()
    act_trim = _clean_lines_trimmed(actual)
    exp_trim = _clean_lines_trimmed(expected)

    if mode == "strict_text":
        return act_trim == exp_trim

    if mode == "exact_trimmed":
        if act_trim == exp_trim:
            return True
        if not act_trim or not exp_trim:
            return False
        act_lines = act_trim.splitlines()
        exp_lines = exp_trim.splitlines()
        if len(act_lines) != len(exp_lines):
            return False
        for a_ln, e_ln in zip(act_lines, exp_lines):
            if a_ln == e_ln:
                continue
            a_toks = a_ln.split()
            e_toks = e_ln.split()
            if not a_toks or len(a_toks) != len(e_toks):
                return False
            for a_tok, e_tok in zip(a_toks, e_toks):
                if a_tok == e_tok:
                    continue
                if _ZERO_PADDED_INT_RE.match(a_tok) or _ZERO_PADDED_INT_RE.match(e_tok):
                    return False
                a_num = _try_parse_finite_float(a_tok)
                e_num = _try_parse_finite_float(e_tok)
                if a_num is None or e_num is None:
                    return False
                if not math.isclose(a_num, e_num, rel_tol=1e-6, abs_tol=1e-9):
                    return False
        return True

    if mode == "case_insensitive":
        return act_trim.lower() == exp_trim.lower()

    if mode == "token_normalized":
        return act_trim.split() == exp_trim.split()

    if mode == "float_tol":
        act_tokens = act_trim.split()
        exp_tokens = exp_trim.split()
        if len(act_tokens) != len(exp_tokens):
            return False
        for a_tok, e_tok in zip(act_tokens, exp_tokens):
            if a_tok == e_tok:
                continue
            a_num = _try_parse_finite_float(a_tok)
            e_num = _try_parse_finite_float(e_tok)
            if a_num is not None and e_num is not None:
                if not math.isclose(
                    a_num, e_num, rel_tol=float_rel_tol, abs_tol=float_abs_tol
                ):
                    return False
            else:
                return False
        return True

    return act_trim == exp_trim


def match_return_value(
    actual: Any,
    expected: Any,
    *,
    float_rel_tol: float = 1e-4,
    float_abs_tol: float = 1e-5,
) -> bool:
    """So khớp giá trị trả về (hỗ trợ đệ quy list/tuple/dict, phân biệt bool với int, dung sai float)."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is type(expected) and actual == expected

    if expected is None:
        return actual is None

    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        if isinstance(expected, int) and isinstance(actual, int):
            return actual == expected
        if math.isnan(float(actual)) or math.isnan(float(expected)):
            return False
        return math.isclose(
            float(actual),
            float(expected),
            rel_tol=float_rel_tol,
            abs_tol=float_abs_tol,
        )

    if isinstance(expected, str) and isinstance(actual, str):
        return actual.strip() == expected.strip()

    if isinstance(expected, (list, tuple)) and isinstance(actual, (list, tuple)):
        if len(actual) != len(expected):
            return False
        return all(
            match_return_value(
                a, e, float_rel_tol=float_rel_tol, float_abs_tol=float_abs_tol
            )
            for a, e in zip(actual, expected)
        )

    if isinstance(expected, Mapping) and isinstance(actual, Mapping):
        if set(actual.keys()) != set(expected.keys()):
            return False
        return all(
            match_return_value(
                actual[k],
                expected[k],
                float_rel_tol=float_rel_tol,
                float_abs_tol=float_abs_tol,
            )
            for k in expected
        )

    return actual == expected


def _iter_same_function_scope(fn_node: ast.FunctionDef) -> list[ast.AST]:
    """Duyệt nông thân hàm `fn_node`, KHÔNG chui vào hàm/lớp lồng bên trong (AG-04)."""
    collected: list[ast.AST] = []
    stack: list[ast.AST] = list(reversed(fn_node.body))
    while stack:
        cur = stack.pop()
        if isinstance(
            cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        ):
            continue
        collected.append(cur)
        children = list(ast.iter_child_nodes(cur))
        stack.extend(reversed(children))
    return collected


def _code_has_value_return(code: str, target_function: str = "") -> bool:
    """
    Kiểm tra hàm mức đỉnh (`target_function` nếu có chỉ định) có câu lệnh `return <giá trị>`
    thuộc đúng phạm vi thân hàm đó (không tính hàm con `inner()` hoặc hàm khác tên — AG-04).
    """
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError:
        return False

    top_funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    if target_function:
        matching = [f for f in top_funcs if f.name == target_function]
        if not matching:
            return False
        funcs = matching
    else:
        funcs = top_funcs

    for fn in funcs:
        for sub in _iter_same_function_scope(fn):
            if isinstance(sub, ast.Return) and sub.value is not None:
                return True
    return False


def evaluate_ast_rubric(
    code: str,
    features: Optional[ASTFeatures],
    checks: Mapping[str, Any],
    *,
    entry_function: str = "",
) -> tuple[float, tuple[str, ...]]:
    """
    Đánh giá các tiêu chí thuật toán AST (`ast_rubric_checks`) và trả về
    `(ast_rubric_ratio, violations)`.
    """
    if not checks:
        return 1.0, ()
    if features is None:
        return 0.0, ("Không trích xuất được đặc trưng AST của mã nguồn.",)

    total_checks = 0
    passed_checks = 0
    violations: list[str] = []

    if checks.get("require_for"):
        total_checks += 1
        if features.has_for:
            passed_checks += 1
        else:
            violations.append("Cần sử dụng vòng lặp for theo yêu cầu đề bài.")

    if checks.get("require_while"):
        total_checks += 1
        if features.has_while:
            passed_checks += 1
        else:
            violations.append("Cần sử dụng vòng lặp while theo yêu cầu đề bài.")

    if checks.get("require_loop"):
        total_checks += 1
        if features.has_for or features.has_while:
            passed_checks += 1
        else:
            violations.append("Cần sử dụng vòng lặp (for hoặc while) để xử lý dữ liệu.")

    if checks.get("require_if"):
        total_checks += 1
        if features.has_if:
            passed_checks += 1
        else:
            violations.append("Cần sử dụng cấu trúc rẽ nhánh if theo yêu cầu đề bài.")

    if checks.get("require_elif"):
        total_checks += 1
        if features.has_elif:
            passed_checks += 1
        else:
            violations.append("Cần sử dụng nhánh điều kiện elif theo yêu cầu đề bài.")

    valid_top_funcs = (
        features.top_level_functions
        if features.top_level_functions
        else features.defined_functions
    )
    if checks.get("require_def"):
        total_checks += 1
        if len(valid_top_funcs) > 0:
            passed_checks += 1
        else:
            violations.append(
                "Cần định nghĩa hàm mức đỉnh có thân thực thi bằng từ khóa def theo yêu cầu đề bài."
            )

    if checks.get("require_input"):
        total_checks += 1
        if features.uses_input:
            passed_checks += 1
        else:
            violations.append("Cần đọc dữ liệu đầu vào bằng lệnh input().")

    if checks.get("require_global"):
        total_checks += 1
        if features.has_global:
            passed_checks += 1
        else:
            violations.append(
                "Cần sử dụng từ khóa global để cập nhật biến toàn cục theo yêu cầu đề bài."
            )

    if checks.get("require_try_except"):
        total_checks += 1
        if features.has_try_except:
            passed_checks += 1
        else:
            violations.append(
                "Cần sử dụng cấu trúc try/except để xử lý ngoại lệ theo yêu cầu đề bài."
            )

    req_funcs_raw = checks.get("required_functions") or checks.get("require_functions") or []
    if isinstance(req_funcs_raw, str):
        req_funcs_raw = [req_funcs_raw]
    if checks.get("require_function"):
        req_funcs_raw = list(req_funcs_raw) + [str(checks["require_function"])]
    for fn_name in dict.fromkeys(str(x).strip() for x in req_funcs_raw if str(x).strip()):
        total_checks += 1
        if fn_name in valid_top_funcs:
            passed_checks += 1
        else:
            violations.append(f"Thiếu định nghĩa hàm mức đỉnh bắt buộc 'def {fn_name}(...)'.")

    if checks.get("expected_arg_count") is not None and entry_function:
        exp_args = int(checks["expected_arg_count"])
        total_checks += 1
        actual_args = features.top_level_function_arg_counts.get(entry_function)
        if actual_args == exp_args:
            passed_checks += 1
        else:
            violations.append(
                f"Hàm '{entry_function}' cần nhận đúng {exp_args} tham số theo yêu cầu đề bài."
            )

    if checks.get("require_return"):
        total_checks += 1
        if _code_has_value_return(code, target_function=entry_function):
            passed_checks += 1
        else:
            fn_label = f" '{entry_function}'" if entry_function else ""
            violations.append(
                f"Hàm{fn_label} cần trả về kết quả bằng câu lệnh return (không chỉ in bằng print)."
            )

    forbid_calls_raw = list(checks.get("forbid_calls") or []) + list(
        checks.get("forbidden_calls") or []
    )
    called_set = set(features.called_names)
    for bad_call in dict.fromkeys(str(x).strip() for x in forbid_calls_raw if str(x).strip()):
        total_checks += 1
        if bad_call not in called_set:
            passed_checks += 1
        else:
            violations.append(
                f"Không được gọi hàm/phương thức '{bad_call}()' theo ràng buộc thuật toán của đề bài."
            )

    req_calls_raw = list(checks.get("require_calls") or []) + list(
        checks.get("required_calls") or []
    )
    for req_call in dict.fromkeys(str(x).strip() for x in req_calls_raw if str(x).strip()):
        total_checks += 1
        if req_call in called_set:
            passed_checks += 1
        else:
            violations.append(f"Cần sử dụng hàm/phương thức '{req_call}()' theo yêu cầu đề bài.")

    if checks.get("forbid_neg_step_slice"):
        total_checks += 1
        if not features.uses_neg_step_slice and not features.uses_dynamic_step_slice:
            passed_checks += 1
        else:
            violations.append(
                "Không được sử dụng lát cắt bước âm hoặc bước nhảy động (như [::-1], s[::k]) theo yêu cầu đề bài."
            )

    if checks.get("min_stmt_count"):
        min_stmts = int(checks["min_stmt_count"])
        total_checks += 1
        if features.stmt_count >= min_stmts:
            passed_checks += 1
        else:
            violations.append(f"Bài làm cần có ít nhất {min_stmts} câu lệnh thực thi.")

    if total_checks == 0:
        return 1.0, ()
    return round(passed_checks / total_checks, 4), tuple(violations)


def _format_visible_input_summary(tc: TestCase, mode: str, entry_function: str) -> str:
    if mode == "function_call":
        parts = [repr(a) for a in tc.call_args] + [
            f"{k}={v!r}" for k, v in tc.call_kwargs.items()
        ]
        return f"{entry_function}({', '.join(parts)})"
    if mode == "legacy_var_override" and tc.var_overrides:
        return ", ".join(f"{k}={v!r}" for k, v in tc.var_overrides.items())
    return tc.stdin.strip()


def _format_expected_display(tc: TestCase, mode: str) -> str:
    if mode == "function_call" and tc.expected_return is not None:
        return repr(tc.expected_return)
    return "" if tc.expected_stdout is None else _clean_lines_trimmed(tc.expected_stdout)


def _format_actual_display(run_res: SandboxRunResult, mode: str, tc: TestCase) -> str:
    if run_res.status != "PASS":
        return run_res.sanitized_error_msg or run_res.status
    if mode == "function_call" and tc.expected_return is not None:
        return repr(run_res.return_value)
    return _clean_lines_trimmed(run_res.stdout)


class AutoGrader:
    """
    Bộ chấm tự động hợp nhất cho cả 4 dạng câu hỏi (`MCQ`, `TRUE_FALSE`,
    `SHORT_ANSWER`, `ESSAY_CODE`) và hỗ trợ Reverse-Sandbox Anti-Leak Check.
    """

    def __init__(
        self,
        sandbox: Optional[SandboxExecutor] = None,
        ast_gate: Optional[SecurityASTGate] = None,
        *,
        per_test_timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        total_timeout_sec: float = DEFAULT_TOTAL_TIMEOUT_SEC,
    ) -> None:
        self.ast_gate = ast_gate or SecurityASTGate()
        self.sandbox = sandbox or SubprocessSandbox(ast_gate=self.ast_gate)
        self.per_test_timeout_sec = float(per_test_timeout_sec)
        self.total_timeout_sec = float(total_timeout_sec)

    def grade_submission(
        self,
        canonical_item: CanonicalQuestion,
        submission_payload: Mapping[str, Any] | str,
    ) -> DeterministicErrorDiagnosisPacket:
        """Chấm bài nộp của học sinh và trả về `DeterministicErrorDiagnosisPacket` không lộ bí mật."""
        loai = canonical_item.public.loai_cau_hoi
        if loai == "MCQ":
            return self._grade_mcq(canonical_item, submission_payload)
        if loai == "TRUE_FALSE":
            return self._grade_true_false(canonical_item, submission_payload)
        if loai == "SHORT_ANSWER":
            return self._grade_short_answer(canonical_item, submission_payload)
        if loai == "ESSAY_CODE":
            return self._grade_essay_code(canonical_item, submission_payload)

        return DeterministicErrorDiagnosisPacket(
            status="RUNTIME_ERROR",
            raw_score=0.0,
            error_type="UnsupportedQuestionType",
            sanitized_error_msg=f"Loại câu hỏi '{loai}' không được hỗ trợ.",
        )

    def _grade_mcq(
        self,
        canonical_item: CanonicalQuestion,
        payload: Mapping[str, Any] | str,
    ) -> DeterministicErrorDiagnosisPacket:
        if isinstance(payload, Mapping):
            raw_choice = (
                payload.get("choice")
                or payload.get("answer")
                or payload.get("selected")
                or payload.get("dap_an")
                or ""
            )
        else:
            raw_choice = payload
        choice = str(raw_choice or "").strip().upper()
        expected = canonical_item.secret.dap_an.strip().upper()

        if choice and expected and choice == expected:
            return DeterministicErrorDiagnosisPacket(
                status="PASS",
                passed_visible=1,
                total_visible=1,
                raw_score=1.0,
                error_type=None,
                sanitized_error_msg="",
            )

        return DeterministicErrorDiagnosisPacket(
            status="WRONG_ANSWER",
            passed_visible=0,
            total_visible=1,
            raw_score=0.0,
            error_type="WRONG_ANSWER",
            sanitized_error_msg="Phương án đã chọn chưa chính xác. Hãy kiểm tra lại khái niệm liên quan.",
        )

    def _grade_true_false(
        self,
        canonical_item: CanonicalQuestion,
        payload: Mapping[str, Any] | str,
    ) -> DeterministicErrorDiagnosisPacket:
        truth_map = canonical_item.secret.tf_truth_map
        total_stmts = len(truth_map)

        raw_map: Mapping[str, Any] = {}
        if isinstance(payload, Mapping):
            nested = payload.get("answers") or payload.get("tf_answers")
            raw_map = nested if isinstance(nested, Mapping) else payload

        normalized_student: dict[str, Optional[bool]] = {}
        for k, v in raw_map.items():
            key_low = str(k).strip().lower()
            if key_low in ("a", "b", "c", "d"):
                normalized_student[key_low] = _parse_bool_answer(v)

        correct_count = 0
        for key, expected_bool in truth_map.items():
            stu_val = normalized_student.get(key.lower())
            if stu_val is not None and stu_val is bool(expected_bool):
                correct_count += 1

        if total_stmts == 4:
            raw_score = MOET_TF_STEP_SCORES.get(correct_count, 0.0)
        elif total_stmts > 0:
            raw_score = round(correct_count / total_stmts, 4)
        else:
            raw_score = 0.0

        if total_stmts > 0 and correct_count == total_stmts:
            return DeterministicErrorDiagnosisPacket(
                status="PASS",
                passed_visible=correct_count,
                total_visible=total_stmts,
                raw_score=1.0,
                error_type=None,
                sanitized_error_msg="",
            )

        # Không bao giờ làm lộ đáp án đúng/sai cụ thể của từng mệnh đề!
        return DeterministicErrorDiagnosisPacket(
            status="WRONG_ANSWER",
            passed_visible=correct_count,
            total_visible=total_stmts,
            raw_score=raw_score,
            error_type="WRONG_ANSWER",
            sanitized_error_msg=(
                f"Bạn trả lời đúng {correct_count}/{total_stmts} mệnh đề. "
                "Hãy rà soát lại các mệnh đề còn phân vân."
            ),
        )

    def _grade_short_answer(
        self,
        canonical_item: CanonicalQuestion,
        payload: Mapping[str, Any] | str,
    ) -> DeterministicErrorDiagnosisPacket:
        if isinstance(payload, Mapping):
            raw_ans = (
                payload.get("answer")
                if "answer" in payload
                else payload.get("text", payload.get("dap_an", ""))
            )
        else:
            raw_ans = payload

        student_ans = str(raw_ans if raw_ans is not None else "")
        expected_ans = canonical_item.secret.dap_an_ngan

        if match_short_answer(student_ans, expected_ans):
            return DeterministicErrorDiagnosisPacket(
                status="PASS",
                passed_visible=1,
                total_visible=1,
                raw_score=1.0,
                error_type=None,
                sanitized_error_msg="",
            )

        return DeterministicErrorDiagnosisPacket(
            status="WRONG_ANSWER",
            passed_visible=0,
            total_visible=1,
            raw_score=0.0,
            error_type="WRONG_ANSWER",
            sanitized_error_msg="Kết quả trả lời ngắn chưa chính xác. Hãy kiểm tra lại phép tính hoặc cách biểu diễn kết quả.",
        )

    def _resolve_test_mode(self, canonical_item: CanonicalQuestion, tc: TestCase) -> str:
        pub = canonical_item.public
        has_fn_call_spec = bool(
            pub.entry_function
            and (tc.expected_return is not None or tc.call_args or tc.call_kwargs)
        )
        if pub.grading_mode == "hybrid":
            if has_fn_call_spec:
                return "function_call"
            if tc.var_overrides:
                return "legacy_var_override"
            return "stdin_stdout"
        if pub.grading_mode == "function_call":
            # AG-04: không gọi fn() rỗng tham số nếu TestCase thực tế kiểm thử qua var_overrides / stdin_stdout
            if has_fn_call_spec:
                return "function_call"
            if tc.var_overrides:
                return "legacy_var_override"
            if tc.stdin or tc.expected_stdout is not None:
                return "stdin_stdout"
            return "function_call"
        if pub.grading_mode == "legacy_var_override":
            if has_fn_call_spec:
                return "function_call"
            if tc.var_overrides:
                return "legacy_var_override"
            return "stdin_stdout"
        if pub.grading_mode == "stdin_stdout":
            if has_fn_call_spec:
                return "function_call"
            if tc.var_overrides:
                return "legacy_var_override"
            return "stdin_stdout"
        if has_fn_call_spec:
            return "function_call"
        if tc.var_overrides:
            return "legacy_var_override"
        return "stdin_stdout"

    def _run_single_test(
        self,
        canonical_item: CanonicalQuestion,
        code: str,
        tc: TestCase,
        *,
        timeout_sec: float,
    ) -> tuple[bool, SandboxRunResult, str]:
        """Thực thi 1 test-case và trả về `(passed, SandboxRunResult, mode)`."""
        pub = canonical_item.public
        mode = self._resolve_test_mode(canonical_item, tc)

        run_kwargs: dict[str, Any] = {
            "stdin": tc.stdin,
            "timeout_sec": timeout_sec,
            "allowed_imports": pub.allowed_imports,
            "allow_global": pub.allow_global,
            "allow_try_except": pub.allow_try_except,
            "forbid_neg_step_slice": bool(
                canonical_item.secret.ast_rubric_checks.get(
                    "forbid_neg_step_slice", False
                )
            ),
        }
        if mode == "function_call":
            run_kwargs["entry_function"] = pub.entry_function
            run_kwargs["call_args"] = list(tc.call_args)
            run_kwargs["call_kwargs"] = dict(tc.call_kwargs)
        elif mode == "legacy_var_override":
            run_kwargs["var_overrides"] = dict(tc.var_overrides)

        run_res = self.sandbox.run_code(code, **run_kwargs)
        if run_res.status != "PASS":
            return False, run_res, mode

        if mode == "function_call" and tc.expected_return is not None:
            passed = match_return_value(
                run_res.return_value,
                tc.expected_return,
                float_rel_tol=tc.float_rel_tol,
                float_abs_tol=tc.float_abs_tol,
            )
        elif tc.expected_stdout is not None:
            passed = match_stdout(
                run_res.stdout,
                tc.expected_stdout,
                match_mode=tc.match_mode,
                float_rel_tol=tc.float_rel_tol,
                float_abs_tol=tc.float_abs_tol,
            )
        else:
            passed = True

        return passed, run_res, mode

    def _grade_essay_code(
        self,
        canonical_item: CanonicalQuestion,
        payload: Mapping[str, Any] | str,
    ) -> DeterministicErrorDiagnosisPacket:
        if isinstance(payload, Mapping):
            raw_code = (
                payload.get("code")
                if "code" in payload
                else payload.get("source_code", payload.get("answer", ""))
            )
        else:
            raw_code = payload
        code = str(raw_code if raw_code is not None else "")

        pub = canonical_item.public
        sec = canonical_item.secret
        visible_tests = tuple(pub.visible_tests)
        hidden_tests = tuple(sec.hidden_tests)
        total_visible = len(visible_tests)
        total_hidden = len(hidden_tests)

        started_at = time.perf_counter()

        # Bước 1: Kiểm tra tĩnh bằng SecurityASTGate
        inspection = self.ast_gate.inspect(
            code,
            allowed_imports=pub.allowed_imports,
            allow_global=pub.allow_global,
            allow_try_except=pub.allow_try_except,
        )
        if not inspection.ok:
            elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
            if inspection.error_type == "SYNTAX_ERROR":
                mapped_status = "SYNTAX_ERROR"
            elif inspection.error_type == "RESOURCE_BOMB" and any(
                v == "mult_resource_bomb" for v in inspection.violations
            ):
                mapped_status = "MEMORY_LIMIT_EXCEEDED"
            else:
                mapped_status = "SECURITY_VIOLATION"

            return DeterministicErrorDiagnosisPacket(
                status=mapped_status,
                passed_visible=0,
                total_visible=total_visible,
                passed_hidden=0,
                total_hidden=total_hidden,
                ast_rubric_ratio=0.0,
                ast_rubric_violations=(),
                raw_score=0.0,
                gaming_suspected=False,
                error_type=inspection.error_type,
                error_line=inspection.error_line,
                sanitized_error_msg=sanitize_error_message(inspection.error_msg),
                ast_features=inspection.features,
                visible_diffs=(),
                execution_time_ms=elapsed_ms,
            )

        # Bước 2: Đánh giá AST rubric
        ast_rubric_ratio, ast_rubric_violations = evaluate_ast_rubric(
            code,
            inspection.features,
            sec.ast_rubric_checks,
            entry_function=pub.entry_function,
        )

        # Bước 3: Fail-Closed nếu bài ESSAY_CODE chưa có bất kỳ ca kiểm thử nào (AG-01)
        total_tests = total_visible + total_hidden
        if total_tests == 0:
            elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
            return DeterministicErrorDiagnosisPacket(
                status="CONFIG_ERROR",
                passed_visible=0,
                total_visible=0,
                passed_hidden=0,
                total_hidden=0,
                ast_rubric_ratio=ast_rubric_ratio,
                ast_rubric_violations=ast_rubric_violations,
                raw_score=0.0,
                gaming_suspected=False,
                error_type="MissingTestCasesError",
                error_line=None,
                sanitized_error_msg=(
                    "Bài lập trình chưa có ca kiểm thử (visible/hidden tests); "
                    "hệ thống từ chối chấm ĐẠT theo cơ chế fail-closed."
                ),
                ast_features=inspection.features,
                visible_diffs=(),
                execution_time_ms=elapsed_ms,
            )

        # Bước 4: Chạy toàn bộ visible_tests và hidden_tests dưới trần thời gian tổng 8.0s
        deadline = time.monotonic() + self.total_timeout_sec
        passed_visible = 0
        passed_hidden = 0
        visible_diffs: list[VisibleTestDiff] = []

        worst_status = "PASS"
        primary_error_type: Optional[str] = None
        primary_error_line: Optional[int] = None
        primary_error_msg: str = ""
        total_exec_ms = 0.0

        def _record_failure(
            status: str,
            err_type: Optional[str],
            err_line: Optional[int],
            err_msg: str,
        ) -> None:
            nonlocal worst_status, primary_error_type, primary_error_line, primary_error_msg
            if _STATUS_SEVERITY.get(status, 0) > _STATUS_SEVERITY.get(worst_status, 0):
                worst_status = status
                primary_error_type = err_type or status
                primary_error_line = err_line
                primary_error_msg = err_msg

        def _evaluate_run_result(tc: TestCase, run_res: SandboxRunResult, mode: str) -> bool:
            if run_res.status != "PASS":
                return False
            if mode == "function_call" and tc.expected_return is not None:
                return match_return_value(
                    run_res.return_value,
                    tc.expected_return,
                    float_rel_tol=tc.float_rel_tol,
                    float_abs_tol=tc.float_abs_tol,
                )
            if tc.expected_stdout is not None:
                return match_stdout(
                    run_res.stdout,
                    tc.expected_stdout,
                    match_mode=tc.match_mode,
                    float_rel_tol=tc.float_rel_tol,
                    float_abs_tol=tc.float_abs_tol,
                )
            return True

        all_tcs: list[TestCase] = [*visible_tests, *hidden_tests]
        precomputed: Optional[list[tuple[bool, SandboxRunResult, str]]] = None
        if hasattr(self.sandbox, "run_batch") and len(all_tcs) >= 2:
            batch_specs: list[dict[str, Any]] = []
            modes_list: list[str] = []
            for tc in all_tcs:
                m = self._resolve_test_mode(canonical_item, tc)
                modes_list.append(m)
                c_spec: dict[str, Any] = {"mode": m, "stdin": tc.stdin}
                if m == "function_call":
                    c_spec["entry_function"] = pub.entry_function
                    c_spec["call_args"] = list(tc.call_args)
                    c_spec["call_kwargs"] = dict(tc.call_kwargs)
                elif m == "legacy_var_override":
                    c_spec["var_overrides"] = dict(tc.var_overrides)
                batch_specs.append(c_spec)

            batch_timeout = min(
                self.total_timeout_sec,
                max(self.per_test_timeout_sec, 0.8 * len(all_tcs)),
            )
            batch_out = self.sandbox.run_batch(  # type: ignore[attr-defined]
                code,
                batch_specs,
                timeout_sec=batch_timeout,
                allowed_imports=pub.allowed_imports,
                allow_global=pub.allow_global,
                allow_try_except=pub.allow_try_except,
                forbid_neg_step_slice=bool(
                    canonical_item.secret.ast_rubric_checks.get(
                        "forbid_neg_step_slice", False
                    )
                ),
            )
            if batch_out is not None and len(batch_out) == len(all_tcs):
                precomputed = [
                    (_evaluate_run_result(tc, res, m), res, m)
                    for tc, res, m in zip(all_tcs, batch_out, modes_list)
                ]

        # 3a. Chạy/đánh giá visible_tests (được phép ghi VisibleTestDiff công khai)
        for v_idx, tc in enumerate(visible_tests):
            if precomputed is not None:
                passed, run_res, mode = precomputed[v_idx]
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    visible_diffs.append(
                        VisibleTestDiff(
                            test_name=tc.name,
                            passed=False,
                            input_summary=_format_visible_input_summary(
                                tc, self._resolve_test_mode(canonical_item, tc), pub.entry_function
                            ),
                            expected_output=_format_expected_display(
                                tc, self._resolve_test_mode(canonical_item, tc)
                            ),
                            actual_output="TIME_LIMIT_EXCEEDED",
                            status="TIME_LIMIT_EXCEEDED",
                        )
                    )
                    _record_failure(
                        "TIME_LIMIT_EXCEEDED",
                        "TimeoutError",
                        None,
                        f"Tổng thời gian chạy bài nộp vượt giới hạn {self.total_timeout_sec:.1f} giây.",
                    )
                    continue

                per_timeout = min(self.per_test_timeout_sec, max(0.25, remaining))
                passed, run_res, mode = self._run_single_test(
                    canonical_item, code, tc, timeout_sec=per_timeout
                )
            total_exec_ms += run_res.execution_time_ms

            if passed:
                passed_visible += 1
                tc_status = "PASS"
            else:
                tc_status = run_res.status if run_res.status != "PASS" else "WRONG_ANSWER"
                _record_failure(
                    tc_status,
                    run_res.error_type or tc_status,
                    run_res.error_line,
                    run_res.sanitized_error_msg
                    if run_res.status != "PASS"
                    else f"Kết quả chưa khớp ở test mẫu '{tc.name}'.",
                )

            visible_diffs.append(
                VisibleTestDiff(
                    test_name=tc.name,
                    passed=passed,
                    input_summary=_format_visible_input_summary(tc, mode, pub.entry_function),
                    expected_output=_format_expected_display(tc, mode),
                    actual_output=_format_actual_display(run_res, mode, tc),
                    status=tc_status,
                )
            )

        # 3b. Chạy/đánh giá hidden_tests (TUYỆT ĐỐI KHÔNG đưa dữ liệu vào/ra test ẩn vào packet!)
        for h_idx, tc in enumerate(hidden_tests):
            if precomputed is not None:
                passed, run_res, _ = precomputed[len(visible_tests) + h_idx]
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    _record_failure(
                        "TIME_LIMIT_EXCEEDED",
                        "TimeoutError",
                        None,
                        f"Tổng thời gian chạy bài nộp vượt giới hạn {self.total_timeout_sec:.1f} giây.",
                    )
                    continue

                per_timeout = min(self.per_test_timeout_sec, max(0.25, remaining))
                passed, run_res, _ = self._run_single_test(
                    canonical_item, code, tc, timeout_sec=per_timeout
                )
            total_exec_ms += run_res.execution_time_ms

            if passed:
                passed_hidden += 1
            else:
                tc_status = run_res.status if run_res.status != "PASS" else "WRONG_ANSWER"
                if run_res.status != "PASS":
                    # Tuyệt đối không gắn thông điệp ngoại lệ gốc từ test ẩn phòng lộ input ẩn
                    err_cls = run_res.error_type or tc_status
                    line_part = (
                        f" tại dòng {run_res.error_line}"
                        if run_res.error_line is not None
                        else ""
                    )
                    safe_hidden_msg = f"Phát sinh {err_cls}{line_part} khi kiểm thử bộ dữ liệu ẩn."
                else:
                    safe_hidden_msg = "Chương trình chưa cho kết quả đúng trên một số bộ kiểm thử ẩn (cần kiểm tra trường hợp tổng quát và dữ liệu biên)."
                _record_failure(
                    tc_status,
                    run_res.error_type or tc_status,
                    run_res.error_line,
                    safe_hidden_msg,
                )

        # Bước 5: Tính điểm theo Mục 5.4-D1 và áp dụng Mũ Chống Gian lận (Anti-Gaming Cap)
        passed_all = passed_visible + passed_hidden
        test_ratio = passed_all / total_tests

        raw_score = 0.80 * test_ratio + 0.20 * ast_rubric_ratio

        gaming_suspected = False
        if total_hidden > 0 and passed_hidden == 0:
            raw_score = min(raw_score, 0.20)
            gaming_suspected = True

        raw_score = round(max(0.0, min(1.0, raw_score)), 4)

        # Bước 5: Chốt trạng thái tổng hợp
        if worst_status == "PASS":
            if ast_rubric_violations:
                final_status = "RUBRIC_VIOLATION"
                final_error_type: Optional[str] = "RUBRIC_VIOLATION"
                final_error_msg = "; ".join(ast_rubric_violations)
            else:
                final_status = "PASS"
                final_error_type = None
                final_error_msg = ""
        else:
            final_status = worst_status
            final_error_type = primary_error_type or worst_status
            final_error_msg = primary_error_msg

        elapsed_total_ms = round(
            max(total_exec_ms, (time.perf_counter() - started_at) * 1000.0), 3
        )

        return DeterministicErrorDiagnosisPacket(
            status=final_status,
            passed_visible=passed_visible,
            total_visible=total_visible,
            passed_hidden=passed_hidden,
            total_hidden=total_hidden,
            ast_rubric_ratio=ast_rubric_ratio,
            ast_rubric_violations=ast_rubric_violations,
            raw_score=raw_score,
            gaming_suspected=gaming_suspected,
            error_type=final_error_type,
            error_line=primary_error_line,
            sanitized_error_msg=sanitize_error_message(final_error_msg),
            ast_features=inspection.features,
            visible_diffs=tuple(visible_diffs),
            execution_time_ms=elapsed_total_ms,
        )

    def check_candidate_solves_any_hidden_test(
        self,
        canonical_item: CanonicalQuestion,
        candidate_code: str,
        *,
        per_test_timeout_sec: float = 1.0,
    ) -> bool:
        """
        Kiểm tra Nghịch Sandbox (Reverse-Sandbox Anti-Leak Check) cho `leak_filter.py`:
        chạy đoạn mã ứng viên mà LLM lỡ nhúng vào gợi ý Tầng 1–2 trên tập `hidden_tests`;
        trả về `True` ngay khi đoạn mã vượt qua BẤT KỲ test ẩn nào!
        """
        if canonical_item.public.loai_cau_hoi != "ESSAY_CODE":
            return False
        code = str(candidate_code or "").strip()
        if not code:
            return False
        hidden_tests = canonical_item.secret.hidden_tests
        if not hidden_tests:
            return False

        pub = canonical_item.public
        inspection = self.ast_gate.inspect(
            code,
            allowed_imports=pub.allowed_imports,
            allow_global=pub.allow_global,
            allow_try_except=pub.allow_try_except,
        )
        if not inspection.ok:
            return False

        deadline = time.monotonic() + min(self.total_timeout_sec, 4.0)
        for tc in hidden_tests:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            passed, _, _ = self._run_single_test(
                canonical_item,
                code,
                tc,
                timeout_sec=min(per_test_timeout_sec, max(0.25, remaining)),
            )
            if passed:
                return True
        return False


__all__ = [
    "AutoGrader",
    "DEFAULT_TOTAL_TIMEOUT_SEC",
    "MOET_TF_STEP_SCORES",
    "evaluate_ast_rubric",
    "match_return_value",
    "match_short_answer",
    "match_stdout",
]

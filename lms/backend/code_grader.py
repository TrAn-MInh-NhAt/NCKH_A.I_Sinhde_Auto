"""
Trình chạy & chấm mã Python học sinh an toàn trên TinHoc10 LMS:
- Ủy quyền 100% kiểm tra tĩnh AST sang `SecurityASTGate(allow_global=True)` (đóng chết lỗ hổng RCE
  `match-case __globals__`, `__builtins__`, `int.mro()`, bom lũy thừa/nhân chuỗi; vẫn hỗ trợ `global` cho Bài 28).
- Ủy quyền 100% thực thi sang `SubprocessSandbox` 4 lớp (`sys._base_executable -I -S -B`, Win32 Job Object
  giới hạn 128MB RAM + `ActiveProcessLimit=1`, `sys.addaudithook`, tẩy sạch đường dẫn có dấu cách).
- Ủy quyền chấm toàn bộ 36/36 blueprints (`legacy_var_override`, `function_call`, `stdin_stdout`) sang
  `AutoGrader` có Mũ Chống Gian lận (Anti-Gaming Cap `<= 0.20`), đồng thời giữ tương thích ngược 100%
  với định dạng `{input, expected_output, is_hidden}` có sẵn trong `seed.py` / `lms.db`.
- Fail-closed khi `test_cases == []`: trả `score = 0.0` (`MANUAL_GRADING_REQUIRED`), tuyệt đối KHÔNG tặng 100% điểm ảo.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if _REPO_ROOT.exists() and str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from student_module.sandbox.ast_gate import SecurityASTGate
from student_module.sandbox.auto_grader import AutoGrader, match_stdout
from student_module.sandbox.executor import SubprocessSandbox, sanitize_error_message
from student_module.schemas.models import (
    CanonicalQuestion,
    PublicItemDTO,
    SecretEnvelope,
    TestCase,
)

MAX_CODE_LEN = 16_384
MAX_STDOUT_BYTES = 4096
DEFAULT_TIMEOUT_SEC = 2.0
_ANTI_GAMING_SCORE_CAP = 0.20

_AST_GATE = SecurityASTGate()
_SANDBOX = SubprocessSandbox(ast_gate=_AST_GATE)
_AUTO_GRADER = AutoGrader(sandbox=_SANDBOX, ast_gate=_AST_GATE)


def inspect_student_code_ast(code: str) -> tuple[bool, str]:
    """Kiểm tra tĩnh AST qua `SecurityASTGate(allow_global=True)` (chặn sạch RCE `match-case __globals__`)."""
    src = str(code or "")
    if not src.strip():
        return False, "Mã nguồn đang trống."
    if len(src.encode("utf-8")) > MAX_CODE_LEN:
        return False, f"Mã nguồn vượt quá giới hạn {MAX_CODE_LEN} bytes."

    res = _AST_GATE.inspect(src, allow_global=True)
    if res.ok:
        return True, ""
    if res.error_type == "SECURITY_VIOLATION":
        msg = res.error_msg or "Phát hiện cấu trúc hoặc lời gọi không được phép trong Sandbox."
        if not msg.startswith("Bị chặn an ninh"):
            msg = f"Bị chặn an ninh: {msg}"
        return False, msg
    return False, res.error_msg or "Lỗi cú pháp Python (SyntaxError)."


def run_student_code_isolated(
    code: str,
    stdin_text: str = "",
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Thực thi mã Python cô lập 4 lớp qua `SubprocessSandbox` (128MB RAM Win32 Job Object)."""
    ok_ast, err_ast = inspect_student_code_ast(code)
    if not ok_ast:
        is_sec = err_ast.startswith("Bị chặn an ninh")
        return {
            "ok": False,
            "blocked": is_sec,
            "status": "SECURITY_BLOCKED" if is_sec else "SYNTAX_ERROR",
            "stdout": "",
            "stderr": err_ast,
            "elapsed_ms": 0.0,
        }

    sb_res = _SANDBOX.run_code(
        code,
        stdin=str(stdin_text or ""),
        timeout_sec=max(0.5, float(timeout_sec)),
        allow_global=True,
    )
    elapsed_ms = round(float(sb_res.execution_time_ms), 2)
    out_raw = sb_res.stdout or ""
    out_bytes = out_raw.encode("utf-8", errors="replace")
    truncated = len(out_bytes) > MAX_STDOUT_BYTES
    stdout_str = out_bytes[:MAX_STDOUT_BYTES].decode("utf-8", errors="replace").rstrip("\r\n")
    if truncated:
        stdout_str += "\n...(đã cắt ở giới hạn 4KB)"

    stderr_str = sanitize_error_message(sb_res.sanitized_error_msg or sb_res.stderr or "").strip()[:1200]
    if sb_res.status == "PASS":
        return {
            "ok": True,
            "blocked": False,
            "status": "OK",
            "stdout": stdout_str,
            "stderr": stderr_str,
            "elapsed_ms": elapsed_ms,
        }
    if sb_res.status == "SECURITY_VIOLATION":
        if not stderr_str.startswith("Bị chặn an ninh"):
            stderr_str = f"Bị chặn an ninh: {stderr_str or 'Hành vi hệ thống bị từ chối.'}"
        return {
            "ok": False,
            "blocked": True,
            "status": "SECURITY_BLOCKED",
            "stdout": stdout_str,
            "stderr": stderr_str,
            "elapsed_ms": elapsed_ms,
        }
    if sb_res.status == "TIME_LIMIT_EXCEEDED":
        return {
            "ok": False,
            "blocked": False,
            "status": "TIMEOUT",
            "stdout": "",
            "stderr": stderr_str
            or f"Quá thời gian thực thi ({timeout_sec:.1f}s) — kiểm tra vòng lặp vô hạn hoặc thiếu dữ liệu input().",
            "elapsed_ms": elapsed_ms,
        }
    return {
        "ok": False,
        "blocked": False,
        "status": sb_res.status or "RUNTIME_ERROR",
        "stdout": stdout_str,
        "stderr": stderr_str or f"Lỗi thực thi ({sb_res.error_type or sb_res.status}).",
        "elapsed_ms": elapsed_ms,
    }


def _is_oracle_test_suite(test_cases: list[dict[str, Any]]) -> bool:
    for tc in test_cases:
        if not isinstance(tc, dict):
            continue
        if tc.get("grading_mode") in ("legacy_var_override", "function_call"):
            return True
        if tc.get("var_overrides") or tc.get("call_args") or ("expected_return" in tc and tc.get("expected_return") is not None):
            return True
        if "expected_stdout" in tc and "expected_output" not in tc:
            return True
    return False


def _grade_via_oracle_autograder(
    code: str,
    all_test_cases: list[dict[str, Any]],
    max_points: float,
    *,
    include_hidden: bool,
) -> dict[str, Any]:
    meta_src = next((tc for tc in all_test_cases if isinstance(tc, dict)), {})
    grading_mode = str(meta_src.get("grading_mode") or "stdin_stdout")
    entry_function = str(meta_src.get("entry_function") or "")
    input_var_names = tuple(meta_src.get("input_var_names") or ())
    allowed_imports = tuple(meta_src.get("allowed_imports") or ("math",))
    allow_global = bool(meta_src.get("allow_global", True))
    allow_try_except = bool(meta_src.get("allow_try_except", False))
    ast_rubric_checks = dict(meta_src.get("ast_rubric_checks") or {}) if include_hidden else {}

    vis_tcs: list[TestCase] = []
    hid_tcs: list[TestCase] = []
    for idx, raw_tc in enumerate(all_test_cases, 1):
        if not isinstance(raw_tc, dict):
            continue
        is_hid = bool(raw_tc.get("is_hidden", False))
        tc_data = {
            "name": raw_tc.get("name") or (f"hid_{idx}" if is_hid else f"vis_{idx}"),
            "is_hidden": is_hid,
            "stdin": raw_tc.get("stdin", raw_tc.get("input", "")),
            "expected_stdout": (
                raw_tc.get("expected_stdout")
                if "expected_stdout" in raw_tc
                else raw_tc.get("expected_output")
            ),
            "call_args": raw_tc.get("call_args") or (),
            "call_kwargs": raw_tc.get("call_kwargs") or {},
            "expected_return": raw_tc.get("expected_return"),
            "var_overrides": raw_tc.get("var_overrides") or {},
            "match_mode": raw_tc.get("match_mode", "exact_trimmed"),
            "float_rel_tol": raw_tc.get("float_rel_tol", 1e-4),
            "float_abs_tol": raw_tc.get("float_abs_tol", 1e-5),
        }
        if is_hid:
            if include_hidden:
                hid_tcs.append(TestCase.from_dict(tc_data))
        else:
            vis_tcs.append(TestCase.from_dict(tc_data))

    if not vis_tcs and not hid_tcs:
        return {
            "ok": False,
            "passed": 0,
            "total": 0,
            "score": 0.0,
            "stdout": "",
            "stderr": "Chưa có bộ kiểm thử hợp lệ — chờ giáo viên chấm tay.",
            "status": "MANUAL_GRADING_REQUIRED",
            "results": [],
        }

    uid = "Q_LMS_ORACLE_GRADE"
    pub = PublicItemDTO(
        content_uid=uid,
        item_id=uid,
        blueprint_id=str(meta_src.get("blueprint_id") or ""),
        bai_hoc=str(meta_src.get("bai_hoc") or "Bài 26"),
        muc_do="VD",
        loai_cau_hoi="ESSAY_CODE",
        visible_tests=tuple(vis_tcs),
        grading_mode=grading_mode,
        entry_function=entry_function,
        input_var_names=input_var_names,
        allowed_imports=allowed_imports,
        allow_global=allow_global,
        allow_try_except=allow_try_except,
    )
    sec = SecretEnvelope(
        content_uid=uid,
        hidden_tests=tuple(hid_tcs),
        ast_rubric_checks=ast_rubric_checks,
    )
    canonical = CanonicalQuestion(public=pub, secret=sec)
    diag = _AUTO_GRADER.grade_submission(canonical, code)

    total_cnt = diag.total_visible + diag.total_hidden
    passed_cnt = diag.passed_visible + diag.passed_hidden
    results: list[dict[str, Any]] = []
    first_stdout = ""
    for idx, vd in enumerate(diag.visible_diffs, 1):
        if idx == 1:
            first_stdout = vd.actual_output
        results.append(
            {
                "index": idx,
                "name": vd.test_name,
                "is_hidden": False,
                "passed": vd.passed,
                "status": vd.status,
                "input": vd.input_summary,
                "expected_output": vd.expected_output,
                "actual_output": vd.actual_output,
                "stderr": diag.sanitized_error_msg if not vd.passed else "",
                "elapsed_ms": round(diag.execution_time_ms / max(1, total_cnt), 2),
            }
        )
    if include_hidden and diag.total_hidden > 0:
        for h_i in range(diag.total_hidden):
            h_passed = h_i < diag.passed_hidden
            results.append(
                {
                    "index": len(vis_tcs) + h_i + 1,
                    "name": f"Test ẩn #{h_i + 1}",
                    "is_hidden": True,
                    "passed": h_passed,
                    "status": "PASS" if h_passed else (diag.status if diag.status != "PASS" else "WRONG_ANSWER"),
                    "elapsed_ms": round(diag.execution_time_ms / max(1, total_cnt), 2),
                }
            )

    anti_gaming_capped = bool(diag.gaming_suspected)
    if include_hidden:
        raw_ratio = float(diag.raw_score)
        if diag.passed_visible == 0 and diag.ast_rubric_violations and raw_ratio > _ANTI_GAMING_SCORE_CAP:
            raw_ratio = _ANTI_GAMING_SCORE_CAP
            anti_gaming_capped = True
        score = round(float(max_points) * raw_ratio, 4)
        is_full_ok = bool(diag.status == "PASS" and diag.raw_score >= 1.0 - 1e-6)
    else:
        vis_ratio = diag.passed_visible / max(1, diag.total_visible)
        score = round(float(max_points) * vis_ratio, 4)
        is_full_ok = bool(diag.passed_visible == diag.total_visible and diag.total_visible > 0)

    status_out = (
        "SECURITY_BLOCKED"
        if diag.status == "SECURITY_VIOLATION"
        else ("PASS" if is_full_ok else ("PARTIAL" if passed_cnt > 0 else diag.status))
    )
    return {
        "ok": is_full_ok,
        "passed": passed_cnt,
        "total": total_cnt,
        "score": score,
        "gaming_suspected": diag.gaming_suspected,
        "anti_gaming_capped": anti_gaming_capped,
        "ast_rubric_violations": list(diag.ast_rubric_violations),
        "stdout": first_stdout,
        "stderr": diag.sanitized_error_msg,
        "status": status_out,
        "results": results,
    }


def _is_pure_literal_print_hardcode(code: str) -> bool:
    """
    Phát hiện bài nộp chỉ gán hằng tĩnh hoặc gọi `print(hằng_tĩnh)` mà không có bất kỳ
    phép tính số học, so sánh, cấu trúc điều khiển, truy cập chỉ số hay lời gọi hàm xử lý nào.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    has_print = False
    for node in ast.walk(tree):
        if isinstance(
            node,
            (
                ast.For,
                ast.While,
                ast.If,
                ast.IfExp,
                ast.FunctionDef,
                ast.BinOp,
                ast.BoolOp,
                ast.Compare,
                ast.Subscript,
                ast.AugAssign,
            ),
        ):
            return False
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == "print":
                has_print = True
                continue
            return False
    return has_print


def _normalize_test_cases_input(test_cases: list[dict[str, Any]] | dict[str, Any] | None) -> list[dict[str, Any]]:
    """
    Chuẩn hóa cả 2 cấu trúc `test_cases_json`:
    1) `list[dict]` (cấu trúc chuẩn hiện hành của `job_queue.py` và `seed.py`).
    2) `dict` dạng `{"oracle_mode": ..., "entry_function": ..., "visible_tests": [...], "hidden_tests": [...]}`
       (được nhánh tương thích trong `student_router.py` và `scoring.py` hỗ trợ).
    """
    if isinstance(test_cases, dict):
        omode = str(test_cases.get("oracle_mode") or test_cases.get("grading_mode") or "").strip()
        shared_meta = {
            "grading_mode": omode or "stdin_stdout",
            "entry_function": str(test_cases.get("entry_function") or ""),
            "input_var_names": list(test_cases.get("input_var_names") or ()),
            "allowed_imports": list(test_cases.get("allowed_imports") or ("math",)),
            "allow_global": bool(test_cases.get("allow_global", True)),
            "allow_try_except": bool(test_cases.get("allow_try_except", False)),
            "ast_rubric_checks": dict(test_cases.get("ast_rubric_checks") or {}),
            "blueprint_id": str(test_cases.get("blueprint_id") or ""),
            "bai_hoc": str(test_cases.get("bai_hoc") or "Bài 26"),
        }
        flattened: list[dict[str, Any]] = []
        for vis in test_cases.get("visible_tests") or []:
            if isinstance(vis, dict):
                row = {**shared_meta, **vis, "is_hidden": False}
                if omode:
                    row.setdefault("grading_mode", omode)
                flattened.append(row)
        for hid in test_cases.get("hidden_tests") or []:
            if isinstance(hid, dict):
                row = {**shared_meta, **hid, "is_hidden": True}
                if omode:
                    row.setdefault("grading_mode", omode)
                flattened.append(row)
        return flattened
    if isinstance(test_cases, list):
        return [tc for tc in test_cases if isinstance(tc, dict)]
    return []


def grade_code_submission(
    code: str,
    test_cases: list[dict[str, Any]] | dict[str, Any],
    max_points: float = 1.0,
    *,
    include_hidden: bool = True,
) -> dict[str, Any]:
    """
    Chấm mã Python theo danh sách `test_cases`:
    - Fail-closed khi `test_cases` rỗng (`score = 0.0`, `MANUAL_GRADING_REQUIRED`).
    - Tự động ủy quyền sang `AutoGrader` cho toàn bộ 36 Blueprints Oracle (`legacy_var_override`, `function_call`),
      hỗ trợ cả `list[dict]` lẫn `dict` (`oracle_mode`).
    - Tương thích ngược 100% với định dạng `{input, expected_output, is_hidden}` có sẵn trong `seed.py` / `lms.db`.
    """
    raw_cases = _normalize_test_cases_input(test_cases)
    cases = [tc for tc in raw_cases if include_hidden or not tc.get("is_hidden", False)]
    if not cases:
        return {
            "ok": False,
            "passed": 0,
            "total": 0,
            "score": 0.0,
            "stdout": "",
            "stderr": "Câu hỏi chưa gắn bộ test tự động — chờ giáo viên chấm tay (0 điểm tự động).",
            "status": "MANUAL_GRADING_REQUIRED",
            "results": [],
        }

    ok_ast, err_ast = inspect_student_code_ast(code)
    if not ok_ast:
        return {
            "ok": False,
            "passed": 0,
            "total": len(cases),
            "score": 0.0,
            "stdout": "",
            "stderr": err_ast,
            "status": "SECURITY_BLOCKED" if err_ast.startswith("Bị chặn an ninh") else "SYNTAX_ERROR",
            "results": [],
        }

    if _is_oracle_test_suite(raw_cases):
        return _grade_via_oracle_autograder(
            code,
            raw_cases,
            max_points=max_points,
            include_hidden=include_hidden,
        )

    passed = 0
    hidden_total = 0
    hidden_passed = 0
    results: list[dict[str, Any]] = []
    first_stdout = ""
    first_stderr = ""
    for idx, tc in enumerate(cases, 1):
        inp = str(tc.get("input", tc.get("stdin", "")) or "")
        exp = str(tc.get("expected_output", tc.get("expected_stdout", "")) or "")
        is_hidden = bool(tc.get("is_hidden", False))
        if is_hidden:
            hidden_total += 1
        run_res = run_student_code_isolated(code, stdin_text=inp)
        if idx == 1:
            first_stdout = run_res["stdout"]
            first_stderr = run_res["stderr"]
        is_pass = bool(run_res["ok"] and match_stdout(run_res["stdout"], exp, match_mode="exact_trimmed"))
        if is_pass:
            passed += 1
            if is_hidden:
                hidden_passed += 1
        rec: dict[str, Any] = {
            "index": idx,
            "name": tc.get("name") or (f"Test ẩn #{idx}" if is_hidden else f"Test công khai #{idx}"),
            "is_hidden": is_hidden,
            "passed": is_pass,
            "status": "PASS" if is_pass else (run_res["status"] if not run_res["ok"] else "WRONG_ANSWER"),
            "elapsed_ms": run_res["elapsed_ms"],
        }
        if not is_hidden:
            rec["input"] = inp
            rec["expected_output"] = exp
            rec["actual_output"] = run_res["stdout"]
            rec["stderr"] = run_res["stderr"]
        results.append(rec)

    ratio = passed / max(1, len(cases))
    gaming_suspected = False
    ast_feat = _AST_GATE.inspect(code, allow_global=True).features
    has_control_or_io = bool(
        ast_feat.uses_input
        or ast_feat.has_for
        or ast_feat.has_while
        or ast_feat.has_if
        or bool(ast_feat.defined_functions)
    )
    is_static_hardcode = (
        passed > 0
        and not has_control_or_io
        and (
            (len(cases) >= 2 and passed < len(cases))
            or (hidden_total == 0 and _is_pure_literal_print_hardcode(code))
        )
    )
    if (include_hidden and hidden_total > 0 and hidden_passed == 0 and passed > 0) or is_static_hardcode:
        # Anti-Gaming Cap: chặn cứng hardcode print(expected) trên test công khai hoặc thiếu logic thuật toán
        ratio = min(ratio, 0.20)
        gaming_suspected = True

    score = round(float(max_points) * ratio, 4)
    return {
        "ok": passed == len(cases) and not gaming_suspected,
        "passed": passed,
        "total": len(cases),
        "score": score,
        "gaming_suspected": gaming_suspected,
        "anti_gaming_capped": gaming_suspected,
        "stdout": first_stdout,
        "stderr": first_stderr,
        "status": "PASS" if (passed == len(cases) and not gaming_suspected) else "PARTIAL" if passed > 0 else "FAIL",
        "results": results,
    }

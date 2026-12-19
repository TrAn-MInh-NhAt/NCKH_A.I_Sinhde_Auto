"""Trình chạy & chấm mã Python học sinh an toàn (AST whitelist + subprocess cô lập + timeout 2.0s)."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

MAX_CODE_LEN = 12_000
MAX_STDOUT_BYTES = 4096
DEFAULT_TIMEOUT_SEC = 2.0

ALLOWED_IMPORTS = {"math"}
FORBIDDEN_CALL_NAMES = {
    "eval",
    "exec",
    "compile",
    "open",
    "__import__",
    "getattr",
    "setattr",
    "delattr",
    "hasattr",
    "globals",
    "locals",
    "vars",
    "dir",
    "breakpoint",
    "memoryview",
    "exit",
    "quit",
    "help",
}
FORBIDDEN_ATTR_PREFIX = "_"
FORBIDDEN_MODULES = {
    "os",
    "sys",
    "subprocess",
    "socket",
    "ctypes",
    "shutil",
    "pathlib",
    "urllib",
    "http",
    "requests",
    "importlib",
    "builtins",
    "io",
    "signal",
    "multiprocessing",
    "threading",
    "pickle",
    "tempfile",
    "glob",
}


def inspect_student_code_ast(code: str) -> tuple[bool, str]:
    """Kiểm tra tĩnh AST trước khi thực thi: chặn hoàn toàn các import/lệnh hệ thống nguy hiểm."""
    src = str(code or "")
    if not src.strip():
        return False, "Mã nguồn đang trống."
    if len(src) > MAX_CODE_LEN:
        return False, f"Mã nguồn vượt quá giới hạn {MAX_CODE_LEN} ký tự."

    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return False, f"Lỗi cú pháp (SyntaxError) tại dòng {e.lineno or '?'}: {e.msg}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORTS:
                    return False, f"Bị chặn an ninh: không cho phép `import {alias.name}` (chỉ cho phép thư viện chuẩn `math`)."
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root not in ALLOWED_IMPORTS:
                return False, f"Bị chặn an ninh: không cho phép `from {node.module} import ...`."
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_MODULES:
            return False, f"Bị chặn an ninh: không cho phép truy cập mô-đun `{node.id}`."
        elif isinstance(node, ast.Attribute) and node.attr.startswith(FORBIDDEN_ATTR_PREFIX):
            return False, f"Bị chặn an ninh: không cho phép truy cập thuộc tính nội bộ `{node.attr}`."
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                return False, f"Bị chặn an ninh: hàm `{node.func.id}()` không được phép chạy trong phòng thi."
            if isinstance(node.func, ast.Attribute) and node.func.attr in FORBIDDEN_CALL_NAMES:
                return False, f"Bị chặn an ninh: lời gọi `.{node.func.attr}()` bị cấm."
    return True, ""


def _resolve_python_exe() -> str:
    if os.name == "nt":
        base_exe = getattr(sys, "_base_executable", "")
        if base_exe and os.path.isfile(base_exe):
            return str(base_exe)
    return sys.executable


def _minimal_env(tmpdir: str) -> dict[str, str]:
    if os.name == "nt":
        return {
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "TEMP": tmpdir,
            "TMP": tmpdir,
            "PYTHONUTF8": "1",
        }
    return {"LANG": "C.UTF-8", "TMPDIR": tmpdir, "PYTHONUTF8": "1"}


def _build_runner_script(student_code: str) -> str:
    """Bọc mã học sinh trong trình thực thi giới hạn builtins + chặn __import__ trái phép."""
    encoded = repr(student_code)
    return (
        "import builtins as _b, sys as _s\n"
        "_ALLOWED_MODS = {'math'}\n"
        "_REAL_IMPORT = _b.__import__\n"
        "def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):\n"
        "    if level != 0 or str(name).split('.')[0] not in _ALLOWED_MODS:\n"
        "        raise ImportError(f'Không cho phép import {name}')\n"
        "    return _REAL_IMPORT(name, globals, locals, fromlist, level)\n"
        "_SAFE_NAMES = [\n"
        "    'abs','all','any','bool','chr','dict','divmod','enumerate','filter','float',\n"
        "    'format','frozenset','input','int','isinstance','len','list','map','max','min',\n"
        "    'ord','pow','print','range','repr','reversed','round','set','sorted','str','sum',\n"
        "    'tuple','zip','Exception','ValueError','TypeError','ZeroDivisionError','IndexError','KeyError'\n"
        "]\n"
        "_safe_builtins = {k: getattr(_b, k) for k in _SAFE_NAMES if hasattr(_b, k)}\n"
        "_safe_builtins['__import__'] = _safe_import\n"
        "_s.setrecursionlimit(200)\n"
        "if hasattr(_s, 'set_int_max_str_digits'): _s.set_int_max_str_digits(4300)\n"
        f"_code = {encoded}\n"
        "_ns = {'__builtins__': _safe_builtins, '__name__': '__main__'}\n"
        "exec(compile(_code, '<student_code>', 'exec'), _ns, _ns)\n"
    )


def _clean_stderr(raw: str) -> str:
    cleaned = re.sub(r'[A-Za-z]:\\[^\s"\':]+', '<sandbox>', str(raw or ''))
    cleaned = cleaned.replace('<string>', '<student_code>')
    return cleaned.strip()[:1200]


def run_student_code_isolated(
    code: str,
    stdin_text: str = "",
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Chạy mã Python học sinh cô lập (AST Gate -> subprocess `-I -B` -> cắt stdout 4KB)."""
    ok_ast, err_ast = inspect_student_code_ast(code)
    if not ok_ast:
        return {
            "ok": False,
            "blocked": err_ast.startswith("Bị chặn an ninh"),
            "status": "SECURITY_BLOCKED" if err_ast.startswith("Bị chặn an ninh") else "SYNTAX_ERROR",
            "stdout": "",
            "stderr": err_ast,
            "elapsed_ms": 0.0,
        }

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="th10_run_") as tmpdir:
        runner_path = os.path.join(tmpdir, "run.py")
        with open(runner_path, "w", encoding="utf-8") as f:
            f.write(_build_runner_script(code))

        cmd = [_resolve_python_exe(), "-I", "-B", "-X", "utf8", runner_path]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.run(
                cmd,
                input=(stdin_text or "").encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=tmpdir,
                env=_minimal_env(tmpdir),
                timeout=max(0.5, float(timeout_sec)),
                creationflags=creationflags,
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            out_bytes = proc.stdout[:MAX_STDOUT_BYTES]
            truncated = len(proc.stdout) > MAX_STDOUT_BYTES
            stdout_str = out_bytes.decode("utf-8", errors="replace").strip()
            if truncated:
                stdout_str += "\n...(đã cắt ở giới hạn 4KB)"
            stderr_str = _clean_stderr(proc.stderr[:2048].decode("utf-8", errors="replace"))
            if proc.returncode == 0:
                return {
                    "ok": True,
                    "blocked": False,
                    "status": "OK",
                    "stdout": stdout_str,
                    "stderr": stderr_str,
                    "elapsed_ms": elapsed_ms,
                }
            return {
                "ok": False,
                "blocked": False,
                "status": "RUNTIME_ERROR",
                "stdout": stdout_str,
                "stderr": stderr_str or f"Chương trình thoát với mã lỗi {proc.returncode}.",
                "elapsed_ms": elapsed_ms,
            }
        except subprocess.TimeoutExpired:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "blocked": False,
                "status": "TIMEOUT",
                "stdout": "",
                "stderr": f"Quá thời gian thực thi ({timeout_sec:.1f}s) — kiểm tra vòng lặp vô hạn hoặc thiếu dữ liệu input().",
                "elapsed_ms": elapsed_ms,
            }
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "blocked": False,
                "status": "SYSTEM_ERROR",
                "stdout": "",
                "stderr": _clean_stderr(str(exc)),
                "elapsed_ms": elapsed_ms,
            }


def _norm_output(text: str) -> str:
    lines = [ln.strip() for ln in str(text or "").replace("\r\n", "\n").split("\n") if ln.strip() != ""]
    return "\n".join(lines)


def grade_code_submission(
    code: str,
    test_cases: list[dict[str, Any]],
    max_points: float = 1.0,
    *,
    include_hidden: bool = True,
) -> dict[str, Any]:
    """Chấm mã Python theo danh sách test_cases (mỗi test gồm input, expected_output, is_hidden)."""
    cases = [tc for tc in (test_cases or []) if include_hidden or not tc.get("is_hidden", False)]
    if not cases:
        single = run_student_code_isolated(code, "")
        return {
            "ok": single["ok"],
            "passed": 1 if single["ok"] else 0,
            "total": 1,
            "score": round(float(max_points), 4) if single["ok"] else 0.0,
            "stdout": single["stdout"],
            "stderr": single["stderr"],
            "status": single["status"],
            "results": [
                {
                    "index": 1,
                    "is_hidden": False,
                    "passed": single["ok"],
                    "status": single["status"],
                    "actual_output": single["stdout"],
                    "stderr": single["stderr"],
                    "elapsed_ms": single["elapsed_ms"],
                }
            ],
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

    passed = 0
    results: list[dict[str, Any]] = []
    first_stdout = ""
    first_stderr = ""
    for idx, tc in enumerate(cases, 1):
        inp = str(tc.get("input", "") or "")
        exp = str(tc.get("expected_output", "") or "")
        is_hidden = bool(tc.get("is_hidden", False))
        run_res = run_student_code_isolated(code, stdin_text=inp)
        if idx == 1:
            first_stdout = run_res["stdout"]
            first_stderr = run_res["stderr"]
        is_pass = bool(run_res["ok"] and _norm_output(run_res["stdout"]) == _norm_output(exp))
        if is_pass:
            passed += 1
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
    score = round(float(max_points) * ratio, 4)
    return {
        "ok": passed == len(cases),
        "passed": passed,
        "total": len(cases),
        "score": score,
        "stdout": first_stdout,
        "stderr": first_stderr,
        "status": "PASS" if passed == len(cases) else "PARTIAL" if passed > 0 else "FAIL",
        "results": results,
    }

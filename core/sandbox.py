import ast
import os
import subprocess
import sys
import tempfile
import time

try:
    from student_module.sandbox.ast_gate import SecurityASTGate
    from student_module.sandbox.executor import SubprocessSandbox

    _AST_GATE = SecurityASTGate()
    _SUBPROCESS_SANDBOX = SubprocessSandbox(ast_gate=_AST_GATE)
    _HAS_FOUR_LAYER_SANDBOX = True
except ImportError:
    _AST_GATE = None
    _SUBPROCESS_SANDBOX = None
    _HAS_FOUR_LAYER_SANDBOX = False


_FALLBACK_FORBIDDEN_CALLS = {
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
    "slice",
}
_FALLBACK_ALLOWED_IMPORTS = {"math", "random"}
_FALLBACK_MATCH_TYPES = tuple(
    cls
    for _name in ("Match", "match_case", "MatchClass")
    if isinstance((cls := getattr(ast, _name, None)), type)
)


def _fallback_static_ast_check(code: str) -> str:
    """Kiểm tra AST tĩnh dự phòng tối thiểu nếu student_module không hiện diện."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ""
    for node in ast.walk(tree):
        if _FALLBACK_MATCH_TYPES and isinstance(node, _FALLBACK_MATCH_TYPES):
            return "Cấm sử dụng cấu trúc match-case trong Sandbox."
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in _FALLBACK_ALLOWED_IMPORTS:
                    return f"Cấm import thư viện không an toàn: '{alias.name}'"
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root not in _FALLBACK_ALLOWED_IMPORTS:
                return f"Cấm import từ thư viện không an toàn: '{node.module}'"
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return f"Cấm truy cập thuộc tính nội bộ '{node.attr}'"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _FALLBACK_FORBIDDEN_CALLS:
                return f"Cấm gọi hàm nguy hiểm '{node.func.id}()'"
            if node.func.id == "type" and (
                len(node.args) != 1
                or node.keywords
                or (isinstance(node.args[0], ast.Name) and node.args[0].id in {"input", "print", "type", "len", "range"})
            ):
                return "Cấm gọi type() lên hàm/đối tượng nội tại."
    return ""


def cham_code_python(student_code: str, test_input: str = "", timeout_sec: float = 2.0) -> dict:
    """
    Hệ thống Sandbox chạy code Python cục bộ, có cô lập 4 lớp (SecurityASTGate + SubprocessSandbox)
    và giới hạn thời gian/tài nguyên, bảo toàn 100% hợp đồng 4 khóa tiếng Việt gốc:
    ("trang_thai", "ket_qua_in_ra", "loi_he_thong", "thoi_gian_chay").
    """
    print("\n[SANDBOX] Đang khởi tạo môi trường chạy code an toàn...")

    if _HAS_FOUR_LAYER_SANDBOX and _SUBPROCESS_SANDBOX is not None and _AST_GATE is not None:
        inspection = _AST_GATE.inspect(
            student_code,
            allowed_imports=("math", "random"),
            allow_global=True,
            allow_try_except=True,
        )
        if not inspection.ok and inspection.error_type != "SYNTAX_ERROR":
            return {
                "trang_thai": "VI PHẠM AN NINH AST (SECURITY BLOCKED)",
                "ket_qua_in_ra": "",
                "loi_he_thong": inspection.error_msg or f"Vi phạm an ninh AST: {', '.join(inspection.violations)}",
                "thoi_gian_chay": "0.0s",
            }

        res = _SUBPROCESS_SANDBOX.run_code(
            student_code,
            stdin=test_input,
            timeout_sec=float(timeout_sec),
            allowed_imports=("math", "random"),
            allow_global=True,
            allow_try_except=True,
        )
        sec_str = f"{round(res.execution_time_ms / 1000.0, 4):.4f}s"

        if res.status in ("PASS", "SUCCESS"):
            return {
                "trang_thai": "THÀNH CÔNG",
                "ket_qua_in_ra": (res.stdout or "").strip(),
                "loi_he_thong": "",
                "thoi_gian_chay": sec_str,
            }
        if res.status == "SECURITY_VIOLATION":
            return {
                "trang_thai": "VI PHẠM AN NINH AST (SECURITY BLOCKED)",
                "ket_qua_in_ra": "",
                "loi_he_thong": res.sanitized_error_msg or res.error_type or "Vi phạm an ninh AST",
                "thoi_gian_chay": "0.0s",
            }
        if res.status == "TIME_LIMIT_EXCEEDED":
            return {
                "trang_thai": "QUÁ THỜI GIAN (TIME LIMIT EXCEEDED)",
                "ket_qua_in_ra": "",
                "loi_he_thong": (
                    res.sanitized_error_msg
                    or f"Lỗi: Chương trình chạy quá giới hạn {timeout_sec} giây. Hãy kiểm tra lại vòng lặp vô hạn (while True)!"
                ),
                "thoi_gian_chay": f">{timeout_sec}s",
            }
        err_msg = (res.sanitized_error_msg or res.stderr or res.error_type or "Lỗi thực thi").strip()
        if res.error_type and res.error_type not in err_msg:
            err_msg = f"{res.error_type}: {err_msg}"
        return {
            "trang_thai": "LỖI THỰC THI (RUNTIME ERROR)",
            "ket_qua_in_ra": (res.stdout or "").strip(),
            "loi_he_thong": err_msg,
            "thoi_gian_chay": sec_str,
        }

    # Nhánh dự phòng tối thiểu nếu student_module không được cài cùng
    ast_err = _fallback_static_ast_check(student_code)
    if ast_err:
        return {
            "trang_thai": "VI PHẠM AN NINH AST (SECURITY BLOCKED)",
            "ket_qua_in_ra": "",
            "loi_he_thong": ast_err,
            "thoi_gian_chay": "0.0s",
        }

    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8") as tmp:
        tmp.write(student_code)
        tmp_path = tmp.name

    start_time = time.time()
    minimal_env = {
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "TEMP": tempfile.gettempdir(),
        "TMP": tempfile.gettempdir(),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }

    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", tmp_path],
            input=test_input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            env=minimal_env,
        )
        execution_time = round(time.time() - start_time, 4)
        stdout_str = result.stdout.strip() if result.stdout else ""
        stderr_str = result.stderr.strip() if result.stderr else ""
        if result.returncode == 0:
            return {
                "trang_thai": "THÀNH CÔNG",
                "ket_qua_in_ra": stdout_str,
                "loi_he_thong": "",
                "thoi_gian_chay": f"{execution_time}s",
            }
        return {
            "trang_thai": "LỖI THỰC THI (RUNTIME ERROR)",
            "ket_qua_in_ra": stdout_str,
            "loi_he_thong": stderr_str,
            "thoi_gian_chay": f"{execution_time}s",
        }
    except subprocess.TimeoutExpired:
        return {
            "trang_thai": "QUÁ THỜI GIAN (TIME LIMIT EXCEEDED)",
            "ket_qua_in_ra": "",
            "loi_he_thong": f"Lỗi: Chương trình chạy quá giới hạn {timeout_sec} giây. Hãy kiểm tra lại vòng lặp vô hạn (while True)!",
            "thoi_gian_chay": f">{timeout_sec}s",
        }
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


if __name__ == "__main__":
    print("=== KIỂM THỬ HỆ THỐNG CHẤM CODE TỰ ĐỘNG ===")

    code_dung = """
tong = 0
for i in range(1, 6):
    tong += i
print(f"Tổng từ 1 đến 5 là: {tong}")
    """
    print("\n--- TEST CASE 1: CODE ĐÚNG ---")
    kq1 = cham_code_python(code_dung)
    for key, value in kq1.items():
        print(f"{key}: {value}")

    code_sai = """
for i in range(5):
print(bien_khong_ton_tai)
    """
    print("\n--- TEST CASE 2: CODE LỖI CÚ PHÁP ---")
    kq2 = cham_code_python(code_sai)
    for key, value in kq2.items():
        print(f"{key}: {value}")

    code_lap_vo_han = """
while True:
    pass
    """
    print("\n--- TEST CASE 3: CODE BỊ LẶP VÔ HẠN (SẼ BỊ ÉP DỪNG SAU 2 GIÂY) ---")
    kq3 = cham_code_python(code_lap_vo_han, timeout_sec=2.0)
    for key, value in kq3.items():
        print(f"{key}: {value}")

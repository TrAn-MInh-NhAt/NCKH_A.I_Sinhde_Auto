# -*- coding: utf-8 -*-
"""
Lớp 3 — Trình khởi chạy Gia cố trong Tiến trình Con (`runner_bootstrap.py`).

Được thực thi độc lập qua:
    [sys.executable, "-I", "-B", "-X", "utf8", bootstrap_path, spec_json_path]

QUY TẮC BẢO MẬT:
1. Chỉ dùng thư viện chuẩn Python (chạy trong chế độ cô lập `-I`, không nhập `student_module`).
2. Nạp trước toàn bộ mô-đun chuẩn cần thiết & mô-đun trong `allowed_imports` trước khi kích hoạt audit hook.
3. Áp dụng `ast.NodeTransformer` cho chế độ `legacy_var_override` mà vẫn giữ nguyên số dòng gốc.
4. Cài đặt `SAFE_BUILTINS` (gồm `_safe_type` 1 đối số, `_safe_range(max_len=1_000_000)`,
   `_safe_pow(max_exp=10_000)`, `_safe_import` allowlist), `sys.set_int_max_str_digits(4300)`,
   và `sys.setrecursionlimit(200)`.
5. Đăng ký móc kiểm toán cấp CPython không thể gỡ bỏ `sys.addaudithook(_audit_guard)` ngay trước
   khi thực thi mã học sinh để chặn `open`, `os.*`, `subprocess.*`, `socket.*`, `ctypes.*`,
   `winreg.*`, `shutil.*`, `urllib.*`, `http.*`, `import` trái phép, `code.__new__`, `compile`.
6. Hứng toàn bộ `stdout`/`stderr` của học sinh qua bộ đệm giới hạn dung lượng (16 KB / 8 KB)
   và xuất JSON kết quả bọc trong nonce ngẫu nhiên 128-bit ra `_real_stdout`.
"""

from __future__ import annotations

import ast
import builtins
import importlib
import io
import json
import math
import sys
import time
import types
from typing import Any, Optional

STUDENT_FILENAME = "<student_code>"
MAX_RANGE_LEN = 1_000_000
MAX_POW_EXP = 10_000
MAX_INT_RESULT_BITS = 200_000
MAX_SEQ_MULT_LEN = 100_000
DEFAULT_MAX_STDOUT_BYTES = 16_384
DEFAULT_MAX_STDERR_BYTES = 8_192


class _OutputLimitExceededError(Exception):
    """Ném nội bộ khi luồng stdout/stderr của học sinh vượt trần dung lượng."""


class _BoundedStringIO(io.TextIOBase):
    """Bộ đệm văn bản giới hạn cứng theo số byte UTF-8 để chặn lũ output tức thì."""

    def __init__(self, max_bytes: int) -> None:
        super().__init__()
        self._max_bytes = int(max_bytes)
        self._chunks: list[str] = []
        self._byte_count: int = 0
        self.overflowed: bool = False

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        if not isinstance(s, str):
            s = str(s)
        encoded = s.encode("utf-8", errors="replace")
        new_total = self._byte_count + len(encoded)
        if new_total > self._max_bytes:
            remaining = max(0, self._max_bytes - self._byte_count)
            if remaining > 0:
                partial = encoded[:remaining].decode("utf-8", errors="ignore")
                if partial:
                    self._chunks.append(partial)
                    self._byte_count += len(partial.encode("utf-8"))
            self.overflowed = True
            raise _OutputLimitExceededError(
                f"Đầu ra vượt quá giới hạn {self._max_bytes} bytes."
            )
        self._chunks.append(s)
        self._byte_count = new_total
        return len(s)

    def flush(self) -> None:
        return None

    def getvalue(self) -> str:
        return "".join(self._chunks)


def _value_to_ast(value: Any) -> ast.AST:
    """Chuyển đổi giá trị JSON thành nút AST tương ứng (dùng ast.Constant chuẩn Python 3.14)."""
    if value is None or isinstance(value, (bool, str, bytes)):
        return ast.Constant(value=value)
    if isinstance(value, (int, float)):
        if value < 0:
            return ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=-value))
        return ast.Constant(value=value)
    if isinstance(value, list):
        return ast.List(elts=[_value_to_ast(v) for v in value], ctx=ast.Load())
    if isinstance(value, tuple):
        return ast.Tuple(elts=[_value_to_ast(v) for v in value], ctx=ast.Load())
    if isinstance(value, dict):
        return ast.Dict(
            keys=[_value_to_ast(k) for k in value.keys()],
            values=[_value_to_ast(v) for v in value.values()],
        )
    return ast.Constant(value=str(value))


class _LegacyVarOverrideTransformer(ast.NodeTransformer):
    """
    Thay thế lệnh gán mức đỉnh đầu tiên của các biến đầu vào khai báo trong `var_overrides`
    mà vẫn giữ nguyên số dòng gốc và toàn bộ thuật toán học sinh viết ở các dòng sau.
    """

    def __init__(self, overrides: dict[str, Any]) -> None:
        self.overrides = dict(overrides)
        self.replaced: set[str] = set()

    def visit_Module(self, node: ast.Module) -> ast.Module:
        new_body: list[ast.stmt] = []
        for stmt in node.body:
            new_body.append(self._transform_top_stmt(stmt))
        node.body = new_body
        return node

    def _transform_top_stmt(self, stmt: ast.stmt) -> ast.stmt:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
            if (
                isinstance(target, ast.Name)
                and target.id in self.overrides
                and target.id not in self.replaced
            ):
                new_val = _value_to_ast(self.overrides[target.id])
                ast.copy_location(new_val, stmt.value)
                stmt.value = new_val
                self.replaced.add(target.id)
                return stmt

            if (
                isinstance(target, (ast.Tuple, ast.List))
                and isinstance(stmt.value, (ast.Tuple, ast.List))
                and len(target.elts) == len(stmt.value.elts)
            ):
                new_elts = list(stmt.value.elts)
                changed = False
                for idx, tgt_elt in enumerate(target.elts):
                    if (
                        isinstance(tgt_elt, ast.Name)
                        and tgt_elt.id in self.overrides
                        and tgt_elt.id not in self.replaced
                    ):
                        val_ast = _value_to_ast(self.overrides[tgt_elt.id])
                        ast.copy_location(val_ast, new_elts[idx])
                        new_elts[idx] = val_ast
                        self.replaced.add(tgt_elt.id)
                        changed = True
                if changed:
                    stmt.value.elts = new_elts
                return stmt

        elif isinstance(stmt, ast.AnnAssign):
            target = stmt.target
            if (
                isinstance(target, ast.Name)
                and target.id in self.overrides
                and target.id not in self.replaced
            ):
                new_val = _value_to_ast(self.overrides[target.id])
                ast.copy_location(new_val, stmt.value or stmt)
                stmt.value = new_val
                self.replaced.add(target.id)
                return stmt

        return stmt


class _SafeRuntimeOpsTransformer(ast.NodeTransformer):
    """
    Biến đổi AST trước `compile()` để bảo vệ runtime khỏi:
    - SB-02: toán tử `**` / `**=` động với số mũ lớn (`10 ** (n * 100)`).
    - SB-03: nhân chuỗi/danh sách tăng theo cấp số nhân trong vòng lặp (`s *= 2`),
      và lát cắt bước âm động (`s[::k]` với `k = -1`) khi bật `forbid_neg_step_slice`.
    """

    def __init__(self, *, forbid_neg_step_slice: bool = False) -> None:
        self.forbid_neg_step_slice = bool(forbid_neg_step_slice)

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.Pow):
            call = ast.Call(
                func=ast.Name(id="__py10_safe_pow__", ctx=ast.Load()),
                args=[node.left, node.right],
                keywords=[],
            )
            return ast.copy_location(call, node)
        if isinstance(node.op, ast.Mult):
            call = ast.Call(
                func=ast.Name(id="__py10_safe_mul__", ctx=ast.Load()),
                args=[node.left, node.right],
                keywords=[],
            )
            return ast.copy_location(call, node)
        return node

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.Pow):
            helper = "__py10_safe_pow__"
        elif isinstance(node.op, ast.Mult):
            helper = "__py10_safe_mul__"
        else:
            return node

        if isinstance(node.target, ast.Name):
            load_target = ast.copy_location(
                ast.Name(id=node.target.id, ctx=ast.Load()), node.target
            )
            store_target = ast.copy_location(
                ast.Name(id=node.target.id, ctx=ast.Store()), node.target
            )
            call = ast.copy_location(
                ast.Call(
                    func=ast.Name(id=helper, ctx=ast.Load()),
                    args=[load_target, node.value],
                    keywords=[],
                ),
                node,
            )
            return ast.copy_location(
                ast.Assign(targets=[store_target], value=call), node
            )

        if isinstance(node.target, ast.Subscript):
            call = ast.copy_location(
                ast.Call(
                    func=ast.Name(id="__py10_aug_sub__", ctx=ast.Load()),
                    args=[
                        node.target.value,
                        node.target.slice,
                        node.value,
                        ast.Name(id=helper, ctx=ast.Load()),
                    ],
                    keywords=[],
                ),
                node,
            )
            return ast.copy_location(ast.Expr(value=call), node)
        return node

    def visit_Slice(self, node: ast.Slice) -> ast.Slice:
        self.generic_visit(node)
        if self.forbid_neg_step_slice and node.step is not None:
            wrapped_step = ast.Call(
                func=ast.Name(id="__py10_check_slice_step__", ctx=ast.Load()),
                args=[node.step],
                keywords=[],
            )
            node.step = ast.copy_location(wrapped_step, node.step)
        return node


def _to_json_safe(obj: Any, _depth: int = 0) -> Any:
    """Chuyển đổi giá trị trả về của hàm học sinh thành dữ liệu JSON an toàn."""
    if _depth > 16:
        return repr(obj)[:256]
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        try:
            str(obj)
            return obj
        except ValueError:
            return "<int_too_large>"
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return str(obj)
        return obj
    if isinstance(obj, str):
        return obj[:8192]
    if isinstance(obj, (list, tuple)):
        return [_to_json_safe(x, _depth + 1) for x in obj[:2000]]
    if isinstance(obj, set):
        try:
            ordered = sorted(obj)
        except TypeError:
            ordered = list(obj)
        return [_to_json_safe(x, _depth + 1) for x in ordered[:2000]]
    if isinstance(obj, dict):
        result: dict[str, Any] = {}
        for idx, (k, v) in enumerate(obj.items()):
            if idx >= 1000:
                break
            result[str(k)] = _to_json_safe(v, _depth + 1)
        return result
    return repr(obj)[:1024]


def _extract_student_error_line(exc: BaseException) -> Optional[int]:
    """Lấy chính xác số dòng lỗi trong `<student_code>` không cần gọi linecache/open."""
    if isinstance(exc, SyntaxError):
        return exc.lineno
    tb = exc.__traceback__
    last_student_line: Optional[int] = None
    while tb is not None:
        frame = tb.tb_frame
        if frame.f_code.co_filename == STUDENT_FILENAME:
            last_student_line = tb.tb_lineno
        tb = tb.tb_next
    return last_student_line


_SAFE_TYPE_ALLOWED_INSTANCES = (
    builtins.int,
    builtins.float,
    builtins.str,
    builtins.bool,
    builtins.list,
    builtins.dict,
    builtins.tuple,
    builtins.set,
    builtins.frozenset,
    builtins.bytes,
    builtins.bytearray,
    builtins.range,
    builtins.complex,
    builtins.type(None),
)


def _safe_pow_impl(base: Any, exp: Any, mod: Any = None) -> Any:
    if mod is None and isinstance(exp, (int, float)) and not isinstance(exp, bool):
        if abs(exp) > MAX_POW_EXP:
            raise MemoryError(
                f"Số mũ ({exp}) vượt giới hạn an toàn sandbox ({MAX_POW_EXP})."
            )
        if (
            isinstance(base, int)
            and isinstance(exp, int)
            and exp > 0
            and abs(base) > 1
        ):
            if abs(base).bit_length() * exp > MAX_INT_RESULT_BITS:
                raise MemoryError(
                    "Kết quả phép lũy thừa quá lớn, vượt giới hạn bộ nhớ an toàn của Sandbox."
                )
    if mod is None:
        return builtins.pow(base, exp)
    return builtins.pow(base, exp, mod)


def _safe_mul_impl(left: Any, right: Any) -> Any:
    if (
        isinstance(left, (str, bytes, bytearray, list, tuple))
        and isinstance(right, int)
        and not isinstance(right, bool)
    ):
        if right > 0 and len(left) * right > MAX_SEQ_MULT_LEN:
            raise MemoryError(
                f"Phép nhân lặp chuỗi/danh sách ({len(left) * right} phần tử) "
                f"vượt giới hạn bộ nhớ {MAX_SEQ_MULT_LEN}."
            )
    elif (
        isinstance(right, (str, bytes, bytearray, list, tuple))
        and isinstance(left, int)
        and not isinstance(left, bool)
    ):
        if left > 0 and len(right) * left > MAX_SEQ_MULT_LEN:
            raise MemoryError(
                f"Phép nhân lặp chuỗi/danh sách ({len(right) * left} phần tử) "
                f"vượt giới hạn bộ nhớ {MAX_SEQ_MULT_LEN}."
            )
    return left * right


def _aug_sub_impl(container: Any, index: Any, value: Any, op_fn: Any) -> None:
    current = container[index]
    container[index] = op_fn(current, value)


def _build_safe_builtins(
    *,
    allowed_modules: dict[str, Any],
    stdin_stream: io.StringIO,
) -> dict[str, Any]:
    """Khởi tạo bảng hàm dựng sẵn an toàn cho môi trường học sinh Tin học 10."""

    def _safe_type(*args: Any, **kwargs: Any) -> Any:
        if len(args) != 1 or kwargs:
            raise PermissionError(
                "Hàm type() chỉ được phép gọi với đúng 1 đối số (dạng type(x))."
            )
        obj = args[0]
        if (
            builtins.isinstance(
                obj,
                (
                    types.FunctionType,
                    types.BuiltinFunctionType,
                    types.MethodType,
                    types.BuiltinMethodType,
                    types.ModuleType,
                    builtins.type,
                ),
            )
            or builtins.callable(obj)
            or not builtins.isinstance(obj, _SAFE_TYPE_ALLOWED_INSTANCES)
        ):
            raise PermissionError(
                "Không được phép truy cập metadata của hàm, lớp hoặc mô-đun bằng type()."
            )
        return builtins.type(obj)

    def _safe_range(*args: Any) -> range:
        r = builtins.range(*args)
        if len(r) > MAX_RANGE_LEN:
            raise MemoryError(
                f"Vùng giá trị range() ({len(r)} phần tử) vượt giới hạn tối đa {MAX_RANGE_LEN}."
            )
        return r

    def _safe_pow(base: Any, exp: Any, mod: Any = None) -> Any:
        return _safe_pow_impl(base, exp, mod)

    def _safe_import(
        name: str,
        globals_: Any = None,
        locals_: Any = None,
        fromlist: Any = (),
        level: int = 0,
    ) -> Any:
        if level != 0 or name not in allowed_modules:
            raise ImportError(
                f"Thư viện '{name}' không được phép sử dụng trong Sandbox Tin học 10."
            )
        mod = allowed_modules[name]
        if fromlist:
            for item in fromlist:
                if isinstance(item, str) and item.startswith("_"):
                    raise ImportError(
                        f"Không được phép nhập thuộc tính nội bộ '{item}' từ '{name}'."
                    )
        return mod

    def _safe_input(prompt: Any = "") -> str:
        # Không in chuỗi gợi nhắc prompt vào stdout để tránh làm lệch so khớp bài thi
        _ = prompt
        line = stdin_stream.readline()
        if line == "":
            raise EOFError("Hết dữ liệu đầu vào khi gọi input().")
        return line.rstrip("\r\n")

    safe: dict[str, Any] = {
        # Kiểu dữ liệu và hàm cơ bản Chủ đề F
        "abs": builtins.abs,
        "all": builtins.all,
        "any": builtins.any,
        "ascii": builtins.ascii,
        "bin": builtins.bin,
        "bool": builtins.bool,
        "bytearray": builtins.bytearray,
        "bytes": builtins.bytes,
        "callable": builtins.callable,
        "chr": builtins.chr,
        "complex": builtins.complex,
        "dict": builtins.dict,
        "divmod": builtins.divmod,
        "enumerate": builtins.enumerate,
        "filter": builtins.filter,
        "float": builtins.float,
        "format": builtins.format,
        "frozenset": builtins.frozenset,
        "hash": builtins.hash,
        "hex": builtins.hex,
        "input": _safe_input,
        "int": builtins.int,
        "isinstance": builtins.isinstance,
        "issubclass": builtins.issubclass,
        "iter": builtins.iter,
        "len": builtins.len,
        "list": builtins.list,
        "map": builtins.map,
        "max": builtins.max,
        "min": builtins.min,
        "next": builtins.next,
        "oct": builtins.oct,
        "ord": builtins.ord,
        "pow": _safe_pow,
        "print": builtins.print,
        "range": _safe_range,
        "repr": builtins.repr,
        "reversed": builtins.reversed,
        "round": builtins.round,
        "set": builtins.set,
        "sorted": builtins.sorted,
        "str": builtins.str,
        "sum": builtins.sum,
        "tuple": builtins.tuple,
        "type": _safe_type,
        "zip": builtins.zip,
        "__import__": _safe_import,
        # Hằng số chuẩn
        "True": True,
        "False": False,
        "None": None,
        "NotImplemented": NotImplemented,
        "Ellipsis": Ellipsis,
        # Ngoại lệ chuẩn cho Bài 29–30
        "BaseException": builtins.BaseException,
        "Exception": builtins.Exception,
        "ArithmeticError": builtins.ArithmeticError,
        "AssertionError": builtins.AssertionError,
        "AttributeError": builtins.AttributeError,
        "EOFError": builtins.EOFError,
        "FloatingPointError": builtins.FloatingPointError,
        "ImportError": builtins.ImportError,
        "IndentationError": builtins.IndentationError,
        "IndexError": builtins.IndexError,
        "KeyError": builtins.KeyError,
        "LookupError": builtins.LookupError,
        "MemoryError": builtins.MemoryError,
        "NameError": builtins.NameError,
        "NotImplementedError": builtins.NotImplementedError,
        "OverflowError": builtins.OverflowError,
        "PermissionError": builtins.PermissionError,
        "RecursionError": builtins.RecursionError,
        "RuntimeError": builtins.RuntimeError,
        "StopIteration": builtins.StopIteration,
        "SyntaxError": builtins.SyntaxError,
        "TypeError": builtins.TypeError,
        "UnboundLocalError": builtins.UnboundLocalError,
        "UnicodeError": builtins.UnicodeError,
        "ValueError": builtins.ValueError,
        "ZeroDivisionError": builtins.ZeroDivisionError,
    }
    return safe


_BLOCKED_AUDIT_EXACT = frozenset(
    {
        "open",
        "compile",
        "code.__new__",
        "sys._getframe",
        "sys._current_frames",
        "sys.settrace",
        "sys.setprofile",
        "sys.addaudithook",
        "sys.set_asyncgen_hooks",
        "builtins.input",
    }
)

_BLOCKED_AUDIT_PREFIXES = (
    "os.",
    "subprocess.",
    "socket.",
    "ctypes.",
    "winreg.",
    "shutil.",
    "urllib.",
    "http.",
    "ftplib.",
    "smtplib.",
    "telnetlib.",
    "webbrowser.",
    "tempfile.",
    "pathlib.",
    "glob.",
    "marshal.",
    "pickle.",
    "gc.",
    "msvcrt.",
    "fcntl.",
    "signal.",
    "resource.",
    "_winapi.",
    "multiprocessing.",
    "threading.",
    "posix.",
    "nt.",
)


def _install_audit_guard(
    allowed_imports: frozenset[str],
    allowed_code_obj: Any,
) -> None:
    """
    Đăng ký móc kiểm toán cấp CPython (`sys.addaudithook`) không thể gỡ bỏ
    ngay trước khi chạy mã học sinh.
    """
    allowed_codes: tuple[Any, ...] = (
        tuple(allowed_code_obj)
        if isinstance(allowed_code_obj, (set, frozenset, list, tuple))
        else (allowed_code_obj,)
    )

    def _audit_guard(event: str, args: tuple[Any, ...]) -> None:
        if event in _BLOCKED_AUDIT_EXACT:
            raise PermissionError(
                f"Hành động bị chặn bởi lớp kiểm toán hệ thống: {event}"
            )
        if event == "exec":
            if args and any(args[0] is c for c in allowed_codes):
                return
            raise PermissionError(
                "Hành động exec() bị chặn bởi lớp kiểm toán hệ thống."
            )
        if event == "import":
            mod_name = str(args[0]) if args else ""
            if mod_name not in allowed_imports:
                raise PermissionError(
                    f"Nhập mô-đun '{mod_name}' bị chặn bởi lớp kiểm toán hệ thống."
                )
            return
        for prefix in _BLOCKED_AUDIT_PREFIXES:
            if event.startswith(prefix):
                raise PermissionError(
                    f"Hành động hệ thống '{event}' bị chặn bởi lớp kiểm toán Sandbox."
                )

    sys.addaudithook(_audit_guard)


def _emit_envelope(real_stdout: Any, nonce: str, payload: dict[str, Any]) -> None:
    """Ghi gói JSON kết quả bọc trong cặp dấu nonce 128-bit ra luồng stdout thật."""
    serialized = json.dumps(payload, ensure_ascii=False)
    real_stdout.write(f"<<<PY10_RES_{nonce}>>>{serialized}<<<END_{nonce}>>>\n")
    real_stdout.flush()


def main() -> int:
    real_stdout = sys.stdout
    real_stderr = sys.stderr

    if len(sys.argv) < 2:
        real_stderr.write("Thiếu đường dẫn tệp spec JSON.\n")
        return 2

    spec_path = sys.argv[1]
    try:
        with open(spec_path, "r", encoding="utf-8") as fh:
            spec = json.load(fh)
    except Exception as exc:
        real_stderr.write(f"Không đọc được spec JSON: {exc}\n")
        return 2

    code = str(spec.get("code", ""))
    stdin_text = str(spec.get("stdin", ""))
    mode = str(spec.get("mode", "stdin_stdout") or "stdin_stdout")
    entry_function = str(spec.get("entry_function", "") or "")
    call_args = list(spec.get("call_args") or [])
    call_kwargs = dict(spec.get("call_kwargs") or {})
    var_overrides = dict(spec.get("var_overrides") or {})
    allowed_imports_list = [
        str(m).strip() for m in (spec.get("allowed_imports") or []) if str(m).strip()
    ]
    allowed_imports_set = frozenset(allowed_imports_list)
    forbid_neg_step_slice = bool(spec.get("forbid_neg_step_slice", False))
    nonce = str(spec.get("nonce", ""))
    max_stdout_bytes = int(spec.get("max_stdout_bytes", DEFAULT_MAX_STDOUT_BYTES))
    max_stderr_bytes = int(spec.get("max_stderr_bytes", DEFAULT_MAX_STDERR_BYTES))

    # Nạp trước toàn bộ mô-đun được phép trước khi bật audit hook
    allowed_modules: dict[str, Any] = {}
    for mod_name in allowed_imports_set:
        if mod_name == "math":
            allowed_modules["math"] = math
        else:
            try:
                allowed_modules[mod_name] = importlib.import_module(mod_name)
            except Exception:
                pass

    # Phân tích AST và áp dụng legacy_var_override + SafeRuntimeOps trước khi khóa `compile`
    try:
        tree = ast.parse(code, filename=STUDENT_FILENAME, mode="exec")
    except SyntaxError as exc:
        _emit_envelope(
            real_stdout,
            nonce,
            {
                "status": "SYNTAX_ERROR",
                "stdout": "",
                "stderr": "",
                "return_value": None,
                "error_type": type(exc).__name__,
                "error_line": exc.lineno,
                "error_msg": f"{type(exc).__name__}: {exc.msg}",
                "execution_time_ms": 0.0,
            },
        )
        return 0

    # Chốt chặn Lớp 3 độc lập đối với match-case / MatchClass (SB-01)
    _match_types = tuple(
        cls
        for name in ("Match", "MatchClass")
        if isinstance((cls := getattr(ast, name, None)), type)
    )
    if _match_types:
        for _n in ast.walk(tree):
            if isinstance(_n, _match_types):
                _emit_envelope(
                    real_stdout,
                    nonce,
                    {
                        "status": "SECURITY_VIOLATION",
                        "stdout": "",
                        "stderr": "",
                        "return_value": None,
                        "error_type": "PermissionError",
                        "error_line": getattr(_n, "lineno", None),
                        "error_msg": "Cấu trúc match-case bị chặn bởi Lớp 3 Sandbox.",
                        "execution_time_ms": 0.0,
                    },
                )
                return 0

    # Chế độ batch đa test-case trong cùng 1 tiến trình con cô lập (tăng tốc 6x trên Windows, giữ 100% 4 lớp bảo mật)
    batch_cases = spec.get("batch_cases")
    if isinstance(batch_cases, list) and len(batch_cases) > 0:
        import copy

        if hasattr(sys, "set_int_max_str_digits"):
            sys.set_int_max_str_digits(4300)
        sys.setrecursionlimit(200)

        def _check_slice_step_batch(step: Any) -> Any:
            if (
                forbid_neg_step_slice
                and isinstance(step, int)
                and not isinstance(step, bool)
                and step < 0
            ):
                raise PermissionError(
                    "Không được sử dụng lát cắt bước âm theo yêu cầu đề bài."
                )
            return step

        prepared: list[tuple[dict[str, Any], Any, dict[str, Any]]] = []
        for c_spec in batch_cases:
            c_tree = copy.deepcopy(tree)
            c_vars = dict(c_spec.get("var_overrides") or {})
            c_unrep: dict[str, Any] = {}
            if c_vars:
                tr = _LegacyVarOverrideTransformer(c_vars)
                c_tree = tr.visit(c_tree)
                for k, v in c_vars.items():
                    if k not in tr.replaced:
                        c_unrep[k] = v
            c_tree = _SafeRuntimeOpsTransformer(
                forbid_neg_step_slice=forbid_neg_step_slice
            ).visit(c_tree)
            ast.fix_missing_locations(c_tree)
            c_compiled = compile(c_tree, STUDENT_FILENAME, "exec")
            prepared.append((dict(c_spec), c_compiled, c_unrep))

        _install_audit_guard(allowed_imports_set, tuple(p[1] for p in prepared))

        batch_results: list[dict[str, Any]] = []
        for c_spec, c_compiled, c_unrep in prepared:
            c_mode = str(c_spec.get("mode", mode) or mode)
            c_stdin_str = str(c_spec.get("stdin", "") or "")
            c_entry = str(c_spec.get("entry_function", entry_function) or "")
            c_args = list(c_spec.get("call_args") or [])
            c_kwargs = dict(c_spec.get("call_kwargs") or {})

            c_stdin = io.StringIO(c_stdin_str)
            c_out = _BoundedStringIO(max_stdout_bytes)
            c_err = _BoundedStringIO(max_stderr_bytes)
            c_builtins = _build_safe_builtins(
                allowed_modules=allowed_modules,
                stdin_stream=c_stdin,
            )
            c_globals: dict[str, Any] = {
                "__builtins__": c_builtins,
                "__name__": "__main__",
                "__py10_safe_pow__": _safe_pow_impl,
                "__py10_safe_mul__": _safe_mul_impl,
                "__py10_aug_sub__": _aug_sub_impl,
                "__py10_check_slice_step__": _check_slice_step_batch,
            }
            for vn, vv in c_unrep.items():
                c_globals[vn] = vv

            c_status = "PASS"
            c_ret: Any = None
            c_etype = ""
            c_eline: Optional[int] = None
            c_emsg = ""

            sys.stdin = c_stdin
            sys.stdout = c_out
            sys.stderr = c_err
            t_case = time.perf_counter()
            try:
                exec(c_compiled, c_globals, c_globals)
                if c_mode == "function_call" and c_entry:
                    fn = c_globals.get(c_entry)
                    if fn is None or not callable(fn):
                        c_status = "RUNTIME_ERROR"
                        c_etype = "NameError"
                        c_emsg = f"Không tìm thấy hàm '{c_entry}' trong bài làm."
                    else:
                        c_ret = _to_json_safe(fn(*c_args, **c_kwargs))
            except _OutputLimitExceededError as exc:
                c_status = "OUTPUT_LIMIT_EXCEEDED"
                c_etype = "OutputLimitExceeded"
                c_eline = _extract_student_error_line(exc)
                c_emsg = str(exc)
            except MemoryError as exc:
                c_status = "MEMORY_LIMIT_EXCEEDED"
                c_etype = "MemoryError"
                c_eline = _extract_student_error_line(exc)
                c_emsg = str(exc) or "Chương trình vượt quá giới hạn bộ nhớ cho phép."
            except PermissionError as exc:
                c_status = "SECURITY_VIOLATION"
                c_etype = "PermissionError"
                c_eline = _extract_student_error_line(exc)
                c_emsg = str(exc)
            except ImportError as exc:
                c_status = "SECURITY_VIOLATION"
                c_etype = "ImportError"
                c_eline = _extract_student_error_line(exc)
                c_emsg = str(exc)
            except RecursionError as exc:
                c_status = "RUNTIME_ERROR"
                c_etype = "RecursionError"
                c_eline = _extract_student_error_line(exc)
                c_emsg = f"RecursionError: {exc}"
            except Exception as exc:
                c_status = "RUNTIME_ERROR"
                c_etype = type(exc).__name__
                c_eline = _extract_student_error_line(exc)
                c_emsg = f"{c_etype}: {exc}"
            finally:
                c_elapsed = (time.perf_counter() - t_case) * 1000.0
                sys.stdout = real_stdout
                sys.stderr = real_stderr

            batch_results.append(
                {
                    "status": c_status,
                    "stdout": c_out.getvalue(),
                    "stderr": c_err.getvalue(),
                    "return_value": c_ret,
                    "error_type": c_etype,
                    "error_line": c_eline,
                    "error_msg": c_emsg,
                    "execution_time_ms": round(c_elapsed, 3),
                }
            )

        _emit_envelope(real_stdout, nonce, {"batch_results": batch_results})
        return 0

    unreplaced_overrides: dict[str, Any] = {}
    if var_overrides:
        transformer = _LegacyVarOverrideTransformer(var_overrides)
        tree = transformer.visit(tree)
        for k, v in var_overrides.items():
            if k not in transformer.replaced:
                unreplaced_overrides[k] = v

    tree = _SafeRuntimeOpsTransformer(
        forbid_neg_step_slice=forbid_neg_step_slice
    ).visit(tree)
    ast.fix_missing_locations(tree)

    try:
        compiled_code = compile(tree, STUDENT_FILENAME, "exec")
    except SyntaxError as exc:
        _emit_envelope(
            real_stdout,
            nonce,
            {
                "status": "SYNTAX_ERROR",
                "stdout": "",
                "stderr": "",
                "return_value": None,
                "error_type": type(exc).__name__,
                "error_line": exc.lineno,
                "error_msg": f"{type(exc).__name__}: {exc.msg}",
                "execution_time_ms": 0.0,
            },
        )
        return 0

    # Thiết lập giới hạn an toàn cho runtime Python
    if hasattr(sys, "set_int_max_str_digits"):
        sys.set_int_max_str_digits(4300)
    sys.setrecursionlimit(200)

    stdin_stream = io.StringIO(stdin_text)
    stdout_buf = _BoundedStringIO(max_stdout_bytes)
    stderr_buf = _BoundedStringIO(max_stderr_bytes)

    safe_builtins = _build_safe_builtins(
        allowed_modules=allowed_modules,
        stdin_stream=stdin_stream,
    )
    def _check_slice_step(step: Any) -> Any:
        if (
            forbid_neg_step_slice
            and isinstance(step, int)
            and not isinstance(step, bool)
            and step < 0
        ):
            raise PermissionError(
                "Không được sử dụng lát cắt bước âm theo yêu cầu đề bài."
            )
        return step

    student_globals: dict[str, Any] = {
        "__builtins__": safe_builtins,
        "__name__": "__main__",
        "__py10_safe_pow__": _safe_pow_impl,
        "__py10_safe_mul__": _safe_mul_impl,
        "__py10_aug_sub__": _aug_sub_impl,
        "__py10_check_slice_step__": _check_slice_step,
    }
    for var_name, var_val in unreplaced_overrides.items():
        student_globals[var_name] = var_val

    # Kích hoạt audit hook không thể gỡ bỏ ngay trước khi thực thi mã học sinh
    _install_audit_guard(allowed_imports_set, compiled_code)

    status = "PASS"
    return_value: Any = None
    error_type = ""
    error_line: Optional[int] = None
    error_msg = ""

    sys.stdin = stdin_stream
    sys.stdout = stdout_buf
    sys.stderr = stderr_buf

    start_ts = time.perf_counter()
    try:
        exec(compiled_code, student_globals, student_globals)

        if mode == "function_call" and entry_function:
            fn = student_globals.get(entry_function)
            if fn is None or not callable(fn):
                status = "RUNTIME_ERROR"
                error_type = "NameError"
                error_msg = f"Không tìm thấy hàm '{entry_function}' trong bài làm."
            else:
                raw_ret = fn(*call_args, **call_kwargs)
                return_value = _to_json_safe(raw_ret)

    except _OutputLimitExceededError as exc:
        status = "OUTPUT_LIMIT_EXCEEDED"
        error_type = "OutputLimitExceeded"
        error_line = _extract_student_error_line(exc)
        error_msg = str(exc)
    except MemoryError as exc:
        status = "MEMORY_LIMIT_EXCEEDED"
        error_type = "MemoryError"
        error_line = _extract_student_error_line(exc)
        error_msg = str(exc) or "Chương trình vượt quá giới hạn bộ nhớ cho phép."
    except PermissionError as exc:
        status = "SECURITY_VIOLATION"
        error_type = "PermissionError"
        error_line = _extract_student_error_line(exc)
        error_msg = str(exc)
    except ImportError as exc:
        status = "SECURITY_VIOLATION"
        error_type = "ImportError"
        error_line = _extract_student_error_line(exc)
        error_msg = str(exc)
    except RecursionError as exc:
        status = "RUNTIME_ERROR"
        error_type = "RecursionError"
        error_line = _extract_student_error_line(exc)
        error_msg = f"RecursionError: {exc}"
    except Exception as exc:
        status = "RUNTIME_ERROR"
        error_type = type(exc).__name__
        error_line = _extract_student_error_line(exc)
        error_msg = f"{error_type}: {exc}"
    finally:
        elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
        sys.stdout = real_stdout
        sys.stderr = real_stderr

    _emit_envelope(
        real_stdout,
        nonce,
        {
            "status": status,
            "stdout": stdout_buf.getvalue(),
            "stderr": stderr_buf.getvalue(),
            "return_value": return_value,
            "error_type": error_type,
            "error_line": error_line,
            "error_msg": error_msg,
            "execution_time_ms": round(elapsed_ms, 3),
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

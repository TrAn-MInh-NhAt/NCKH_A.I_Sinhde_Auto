# -*- coding: utf-8 -*-
"""
Lớp 1 & Lớp 2 — Cổng Bảo mật AST Tự thiết kế (`SecurityASTGate`) thuần Python stdlib.

Triển khai đầy đủ đặc tả Mục 5.1-A2 cho Tin học 10 Chủ đề F (Bài 16–32):
- Lớp 1 (Input Pre-Check): <= 16_384 bytes UTF-8, <= 300 dòng, chặn null byte `\x00`.
- Lớp 2 (AST Allowlist & Anti-Bomb):
  * Tổng số nút AST <= 1_500, độ sâu lồng nhau <= 25.
  * Chính sách Import mặc định từ chối (Default-Deny) theo `allowed_imports`.
  * Chặn `ClassDef`, `Async*`, `Await`, `With`, `Yield*`, `Lambda`, `Nonlocal`.
  * `Global` chỉ mở khi `allow_global=True` (Bài 28); `Try`/`Raise` chỉ mở khi `allow_try_except=True` (Bài 29–30).
  * `Delete` chỉ cho phép trên `ast.Subscript` (`del ds[i]`, Bài 23) hoặc `ast.Name` không bắt đầu bằng `_`.
  * Chặn mọi `ast.Attribute` bắt đầu bằng `_`, mọi `ast.Name` bắt đầu bằng `__` hoặc thuộc `FORBIDDEN_NAMES`.
  * Cho phép `type(x)` duy nhất với 1 đối số vị trí không có keyword và không có `*args` (Bài 18).
  * Chặn bom tài nguyên tĩnh (`Pow` số mũ hằng > 10_000, `Mult` lặp chuỗi/danh sách hệ số hằng > 100_000).
  * Trích xuất trọn vẹn `ASTFeatures` trong cùng lượt duyệt (tương thích Python 3.14: dùng `ast.Constant`).
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from student_module.schemas.models import ASTFeatures

MAX_CODE_BYTES: int = 16_384
MAX_CODE_LINES: int = 300
MAX_AST_NODES: int = 1_500
MAX_AST_DEPTH: int = 25
MAX_STATIC_POW_EXP: int = 10_000
MAX_STATIC_MULT_FACTOR: int = 100_000

FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "hasattr",
        "vars",
        "dir",
        "globals",
        "locals",
        "breakpoint",
        "memoryview",
        "object",
        "super",
        "classmethod",
        "staticmethod",
        "property",
        "help",
        "exit",
        "quit",
        "input_raw",
        "slice",
    }
)

_BUILTIN_CALLABLE_OR_TYPE_TARGETS: frozenset[str] = frozenset(
    {
        "abs",
        "all",
        "any",
        "ascii",
        "bin",
        "bool",
        "bytearray",
        "bytes",
        "callable",
        "chr",
        "complex",
        "dict",
        "divmod",
        "enumerate",
        "filter",
        "float",
        "format",
        "frozenset",
        "hash",
        "hex",
        "input",
        "int",
        "isinstance",
        "issubclass",
        "iter",
        "len",
        "list",
        "map",
        "max",
        "min",
        "next",
        "oct",
        "ord",
        "pow",
        "print",
        "range",
        "repr",
        "reversed",
        "round",
        "set",
        "slice",
        "sorted",
        "str",
        "sum",
        "tuple",
        "type",
        "zip",
    }
)

_TRIVIAL_DEPTH_TYPES: tuple[type, ...] = (
    ast.expr_context,
    ast.operator,
    ast.unaryop,
    ast.cmpop,
    ast.boolop,
)

_PATTERN_MATCHING_NODE_SPECS: tuple[tuple[str, str], ...] = (
    ("Match", "Cấu trúc so khớp mẫu (match-case)"),
    ("match_case", "Nhánh so khớp mẫu (case)"),
    ("MatchValue", "Mẫu giá trị (match-case)"),
    ("MatchSingleton", "Mẫu hằng đơn (match-case)"),
    ("MatchSequence", "Mẫu tuần tự (match-case)"),
    ("MatchMapping", "Mẫu ánh xạ (match-case)"),
    ("MatchClass", "Mẫu lớp đối tượng (MatchClass)"),
    ("MatchStar", "Mẫu sao (match-case)"),
    ("MatchAs", "Mẫu gán tên (match-case)"),
    ("MatchOr", "Mẫu hợp (match-case)"),
    ("TypeAlias", "Khai báo bí danh kiểu (type alias)"),
)

_BASE_BLOCKED_NODE_LABELS: dict[type, str] = {
    ast.ClassDef: "Định nghĩa lớp (class)",
    ast.AsyncFunctionDef: "Hàm bất đồng bộ (async def)",
    ast.AsyncFor: "Vòng lặp bất đồng bộ (async for)",
    ast.AsyncWith: "Khối quản lý ngữ cảnh bất đồng bộ (async with)",
    ast.Await: "Biểu thức await",
    ast.With: "Câu lệnh with",
    ast.Yield: "Câu lệnh yield",
    ast.YieldFrom: "Câu lệnh yield from",
    ast.Lambda: "Hàm ẩn danh lambda",
    ast.Nonlocal: "Từ khóa nonlocal",
}
for _node_name, _node_label in _PATTERN_MATCHING_NODE_SPECS:
    _cls = getattr(ast, _node_name, None)
    if isinstance(_cls, type):
        _BASE_BLOCKED_NODE_LABELS[_cls] = _node_label

_BLOCKED_NODE_LABELS: dict[type, str] = _BASE_BLOCKED_NODE_LABELS
_ALWAYS_BLOCKED_NODES: tuple[type, ...] = tuple(_BLOCKED_NODE_LABELS.keys())

_LARGE_NUMBER_SENTINEL: int = 10**18


@dataclass(frozen=True)
class ASTInspectionResult:
    """Kết quả kiểm tra tĩnh 2 lớp (Layer 1 + Layer 2) của SecurityASTGate."""

    ok: bool
    error_type: str = ""
    error_line: Optional[int] = None
    error_msg: str = ""
    features: Optional[ASTFeatures] = None
    violations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "ok", bool(self.ok))
        object.__setattr__(self, "error_type", str(self.error_type or ""))
        if self.error_line is not None:
            object.__setattr__(self, "error_line", int(self.error_line))
        object.__setattr__(self, "error_msg", str(self.error_msg or ""))
        object.__setattr__(
            self,
            "violations",
            tuple(str(v) for v in (self.violations or ())),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "error_type": self.error_type,
            "error_line": self.error_line,
            "error_msg": self.error_msg,
            "features": self.features.to_dict() if self.features is not None else None,
            "violations": list(self.violations),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ASTInspectionResult":
        feat = data.get("features")
        return cls(
            ok=bool(data.get("ok", False)),
            error_type=str(data.get("error_type", "")),
            error_line=data.get("error_line"),
            error_msg=str(data.get("error_msg", "")),
            features=ASTFeatures.from_dict(feat) if isinstance(feat, Mapping) else feat,
            violations=tuple(data.get("violations") or ()),
        )


def _eval_static_number(node: ast.AST, _depth: int = 0) -> Optional[int | float]:
    """
    Ước lượng an toàn giá trị số hằng trong AST (chỉ dùng `ast.Constant`,
    tương thích Python 3.14) mà không bao giờ cấp phát số nguyên khổng lồ.
    """
    if _depth > 16:
        return None

    if isinstance(node, ast.Constant):
        val = node.value
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return val
        return None

    if isinstance(node, ast.UnaryOp):
        operand = _eval_static_number(node.operand, _depth + 1)
        if operand is None:
            return None
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        return None

    if isinstance(node, ast.BinOp):
        left = _eval_static_number(node.left, _depth + 1)
        right = _eval_static_number(node.right, _depth + 1)
        if left is None or right is None:
            return None

        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            if abs(left) > 10**9 or abs(right) > 10**9:
                sign = -1 if (left < 0) ^ (right < 0) else 1
                return sign * _LARGE_NUMBER_SENTINEL
            return left * right
        if isinstance(node.op, ast.FloorDiv) and right != 0:
            return left // right
        if isinstance(node.op, ast.Pow):
            if right < 0:
                try:
                    return left**right
                except Exception:
                    return None
            if left in (0, 1):
                return left
            if left == -1 and isinstance(right, int):
                return 1 if right % 2 == 0 else -1
            if abs(left) >= 2 and right > 50:
                return _LARGE_NUMBER_SENTINEL
            try:
                val = left**right
                if isinstance(val, (int, float)) and abs(val) > _LARGE_NUMBER_SENTINEL:
                    return _LARGE_NUMBER_SENTINEL
                return val
            except Exception:
                return _LARGE_NUMBER_SENTINEL
        if isinstance(node.op, ast.LShift) and isinstance(left, int) and isinstance(right, int):
            if right < 0:
                return None
            if left == 0:
                return 0
            if right > 60:
                return _LARGE_NUMBER_SENTINEL
            return left << right

    return None


def _is_sequence_expr(node: ast.AST, sequence_vars: set[str]) -> bool:
    """Kiểm tra biểu thức có chắc chắn hoặc nhiều khả năng là chuỗi/danh sách/tuple."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, bytes))
    if isinstance(node, (ast.List, ast.Tuple, ast.ListComp, ast.JoinedStr)):
        return True
    if isinstance(node, ast.Name) and node.id in sequence_vars:
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in ("str", "list", "tuple", "bytes", "bytearray", "input"):
            return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mult)):
        return _is_sequence_expr(node.left, sequence_vars) or _is_sequence_expr(
            node.right, sequence_vars
        )
    return False


def _is_docstring_or_pass(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
        if isinstance(stmt.value.value, str) or stmt.value.value is Ellipsis:
            return True
    return False


def _is_stub_function(node: ast.FunctionDef) -> bool:
    return all(_is_docstring_or_pass(s) for s in node.body)


def _measure_tree_complexity(tree: ast.AST) -> tuple[int, int]:
    """
    Đo số nút AST và độ sâu lồng nhau tối đa bằng duyệt ngăn xếp lặp
    (tránh RecursionError ngay cả khi đầu vào lồng sâu bất thường).
    """
    node_count = 0
    max_depth = 0
    stack: list[tuple[ast.AST, int]] = [(tree, 0)]
    while stack:
        current, depth = stack.pop()
        node_count += 1
        if depth > max_depth:
            max_depth = depth
        for child in ast.iter_child_nodes(current):
            child_depth = depth if isinstance(child, _TRIVIAL_DEPTH_TYPES) else depth + 1
            stack.append((child, child_depth))
    return node_count, max_depth


class _SecurityAndFeatureVisitor(ast.NodeVisitor):
    """Duyệt AST 1 lượt để kiểm tra bảo mật + trích xuất đặc trưng sư phạm."""

    def __init__(
        self,
        *,
        allowed_imports: frozenset[str],
        allow_global: bool,
        allow_try_except: bool,
    ) -> None:
        self.allowed_imports = allowed_imports
        self.allow_global = allow_global
        self.allow_try_except = allow_try_except

        self.security_violations: list[tuple[Optional[int], str, str]] = []
        self.bomb_violations: list[tuple[Optional[int], str, str]] = []

        # Đặc trưng AST
        self.stmt_count: int = 0
        self.has_for: bool = False
        self.has_while: bool = False
        self.has_if: bool = False
        self.has_elif: bool = False
        self.defined_functions: list[str] = []
        self.top_level_functions: list[str] = []
        self.top_level_function_arg_counts: dict[str, int] = {}
        self.called_names: list[str] = []
        self.uses_input: bool = False
        self.top_level_assigns: list[str] = []
        self.uses_neg_step_slice: bool = False
        self.uses_dynamic_step_slice: bool = False
        self.has_global: bool = False
        self.has_try_except: bool = False

        # Theo dõi nội bộ
        self._allowed_type_name_ids: set[int] = set()
        self._sequence_vars: set[str] = set()
        self._imported_names: set[str] = set()
        self._all_function_names: set[str] = set()
        self._func_nesting_depth: int = 0
        self._block_depth: int = 0

    def _add_security(self, node: ast.AST, code_tag: str, message: str) -> None:
        lineno = getattr(node, "lineno", None)
        self.security_violations.append((lineno, code_tag, message))

    def _add_bomb(self, node: ast.AST, code_tag: str, message: str) -> None:
        lineno = getattr(node, "lineno", None)
        self.bomb_violations.append((lineno, code_tag, message))

    def _check_identifier(self, node: ast.AST, name: str, role: str) -> None:
        if not name:
            return
        if name.startswith("__"):
            self._add_security(
                node,
                f"dunder_name:{name}",
                f"Không được phép sử dụng định danh dunder '{name}' ({role}) trong Python lớp 10.",
            )
            return
        if name in FORBIDDEN_NAMES:
            self._add_security(
                node,
                f"forbidden_name:{name}",
                f"Hàm/tên '{name}' bị cấm vì lý do bảo mật trong Sandbox Tin học 10.",
            )

    def _record_call_name(self, name: str) -> None:
        if name and name not in self.called_names:
            self.called_names.append(name)

    def _record_top_level_target(self, target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            if target.id not in self.top_level_assigns:
                self.top_level_assigns.append(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._record_top_level_target(elt)

    def _track_sequence_assignment(self, target: ast.AST, value: Optional[ast.AST]) -> None:
        if not isinstance(target, ast.Name) or value is None:
            return
        if _is_sequence_expr(value, self._sequence_vars):
            self._sequence_vars.add(target.id)
        elif target.id in self._sequence_vars:
            self._sequence_vars.discard(target.id)

    def visit(self, node: ast.AST) -> Any:
        # Đếm câu lệnh thực thi (bỏ qua pass, docstring đứng riêng, và hàm khung chỉ chứa pass)
        if isinstance(node, ast.stmt) and not _is_docstring_or_pass(node):
            if not (isinstance(node, ast.FunctionDef) and _is_stub_function(node)):
                self.stmt_count += 1

        # Kiểm tra các nút luôn bị cấm
        if isinstance(node, _ALWAYS_BLOCKED_NODES):
            label = _BLOCKED_NODE_LABELS.get(type(node), type(node).__name__)
            self._add_security(
                node,
                f"blocked_node:{type(node).__name__}",
                f"{label} không nằm trong phạm vi Chủ đề F (Bài 16–32) và bị chặn trong Sandbox.",
            )
            return None

        return super().visit(node)

    def visit_Module(self, node: ast.Module) -> None:
        for stmt in node.body:
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    self._record_top_level_target(tgt)
            elif isinstance(stmt, ast.AnnAssign):
                self._record_top_level_target(stmt.target)
            elif isinstance(stmt, ast.AugAssign):
                self._record_top_level_target(stmt.target)
            self.visit(stmt)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            mod_name = str(alias.name or "").strip()
            bound_name = str(alias.asname or mod_name.split(".")[0]).strip()
            if bound_name:
                self._imported_names.add(bound_name)
            if mod_name not in self.allowed_imports:
                allowed_txt = ", ".join(sorted(self.allowed_imports)) or "(không có)"
                self._add_security(
                    node,
                    f"disallowed_import:{mod_name}",
                    f"Thư viện '{mod_name}' không được phép nhập (chỉ cho phép: {allowed_txt}).",
                )
            if alias.asname:
                if alias.asname.startswith("_"):
                    self._add_security(
                        node,
                        f"private_alias:{alias.asname}",
                        f"Không được đặt bí danh bắt đầu bằng '_' ('{alias.asname}').",
                    )
                else:
                    self._check_identifier(node, alias.asname, "bí danh import")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod_name = str(node.module or "").strip()
        if node.level != 0 or not mod_name or mod_name not in self.allowed_imports:
            allowed_txt = ", ".join(sorted(self.allowed_imports)) or "(không có)"
            self._add_security(
                node,
                f"disallowed_import_from:{mod_name or '.'}",
                f"Không được phép nhập từ mô-đun '{mod_name or '.'}' (chỉ cho phép: {allowed_txt}).",
            )
            return

        for alias in node.names:
            sym = str(alias.name or "").strip()
            bound_name = str(alias.asname or sym).strip()
            if bound_name and bound_name != "*":
                self._imported_names.add(bound_name)
            if sym == "*":
                self._add_security(
                    node,
                    "wildcard_import:*",
                    "Không được phép dùng 'from ... import *'; hãy liệt kê rõ tên hàm cần nhập (ví dụ: from math import sqrt).",
                )
            elif sym.startswith("_"):
                self._add_security(
                    node,
                    f"private_import_symbol:{sym}",
                    f"Không được phép nhập biểu tượng riêng tư '{sym}'.",
                )
            else:
                self._check_identifier(node, sym, "biểu tượng import")
            if alias.asname:
                if alias.asname.startswith("_"):
                    self._add_security(
                        node,
                        f"private_alias:{alias.asname}",
                        f"Không được đặt bí danh bắt đầu bằng '_' ('{alias.asname}').",
                    )
                else:
                    self._check_identifier(node, alias.asname, "bí danh import")

    def visit_Match(self, node: ast.AST) -> None:
        """Tường phòng ngự thứ 2 chặn tuyệt đối cấu trúc match-case Python 3.10+ (SB-01)."""
        self._add_security(
            node,
            "AST_FORBIDDEN_SYNTAX:Match",
            "Cấu trúc match-case không thuộc phạm vi Chủ đề F (Bài 16–32) và bị chặn trong Sandbox.",
        )

    def visit_MatchClass(self, node: ast.AST) -> None:
        """Chặn tuyệt đối MatchClass trích xuất thuộc tính nội bộ qua kwd_attrs (SB-01)."""
        for attr in getattr(node, "kwd_attrs", ()) or ():
            attr_str = str(attr or "")
            if attr_str.startswith("_") or attr_str in FORBIDDEN_NAMES:
                self._add_security(
                    node,
                    f"AST_FORBIDDEN_SYNTAX:MatchClass:{attr_str}",
                    f"Cấm truy cập thuộc tính '{attr_str}' qua MatchClass.",
                )
        self._add_security(
            node,
            "AST_FORBIDDEN_SYNTAX:MatchClass",
            "Mẫu MatchClass không được phép sử dụng trong Sandbox.",
        )

    def visit_Global(self, node: ast.Global) -> None:
        if not self.allow_global:
            self._add_security(
                node,
                "blocked_node:Global",
                "Từ khóa 'global' chỉ được phép sử dụng trong các bài học về phạm vi biến (Bài 28, 31, 32).",
            )
            return
        self.has_global = True
        for name in node.names:
            self._check_identifier(node, name, "biến global")

    def visit_Try(self, node: ast.Try) -> None:
        if not self.allow_try_except:
            self._add_security(
                node,
                "blocked_node:Try",
                "Cấu trúc try/except chỉ được mở ở các bài xử lý ngoại lệ được cho phép.",
            )
            return
        self.has_try_except = True
        self.generic_visit(node)

    def visit_TryStar(self, node: ast.AST) -> None:
        self._add_security(
            node,
            "blocked_node:TryStar",
            "Cấu trúc try/except* không thuộc phạm vi Python lớp 10 và bị chặn trong Sandbox.",
        )

    def visit_Raise(self, node: ast.Raise) -> None:
        if not self.allow_try_except:
            self._add_security(
                node,
                "blocked_node:Raise",
                "Câu lệnh raise chỉ được mở ở các bài kiểm thử và xử lý ngoại lệ (Bài 29–30).",
            )
            return
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self._check_identifier(node, node.name, "biến ngoại lệ")
        self.generic_visit(node)

    def visit_Delete(self, node: ast.Delete) -> None:
        for target in node.targets:
            if isinstance(target, ast.Subscript):
                self.visit(target)
            elif isinstance(target, ast.Name) and not target.id.startswith("_"):
                self.visit(target)
            else:
                self._add_security(
                    node,
                    f"blocked_delete:{type(target).__name__}",
                    "Lệnh del chỉ được phép xóa phần tử danh sách (del ds[i]) hoặc biến thường, cấm xóa thuộc tính đối tượng.",
                )

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr.startswith("_"):
            self._add_security(
                node,
                f"dunder_attribute:{node.attr}",
                f"Truy cập thuộc tính nội bộ/dunder '.{node.attr}' bị cấm trong Sandbox.",
            )
        self.visit(node.value)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == "type":
            if id(node) not in self._allowed_type_name_ids:
                self._add_security(
                    node,
                    "unsafe_type_reference",
                    "Hàm type() chỉ được phép gọi trực tiếp với đúng 1 đối số dạng type(x) (Bài 18).",
                )
            return
        self._check_identifier(node, node.id, "tên biến/hàm")

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._check_identifier(node, node.name, "tên hàm")
        self._all_function_names.add(node.name)
        is_stub = _is_stub_function(node)
        if self._func_nesting_depth == 0 and not is_stub:
            if node.name not in self.top_level_functions:
                self.top_level_functions.append(node.name)
            if node.name not in self.defined_functions:
                self.defined_functions.append(node.name)
            self.top_level_function_arg_counts[node.name] = len(
                node.args.posonlyargs
            ) + len(node.args.args)

        all_args: list[ast.arg] = (
            list(node.args.posonlyargs)
            + list(node.args.args)
            + list(node.args.kwonlyargs)
        )
        if node.args.vararg is not None:
            all_args.append(node.args.vararg)
        if node.args.kwarg is not None:
            all_args.append(node.args.kwarg)
        for arg in all_args:
            self._check_identifier(arg, arg.arg, "tham số hàm")

        self._func_nesting_depth += 1
        try:
            self.generic_visit(node)
        finally:
            self._func_nesting_depth -= 1

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._track_sequence_assignment(target, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._track_sequence_assignment(node.target, node.value)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.op, ast.Pow):
            exp_val = _eval_static_number(node.value)
            if exp_val is not None and abs(exp_val) > MAX_STATIC_POW_EXP:
                self._add_bomb(
                    node,
                    "pow_resource_bomb",
                    f"Phép lũy thừa với số mũ quá lớn ({exp_val}) bị chặn để bảo vệ tài nguyên.",
                )
        elif isinstance(node.op, ast.Mult):
            if _is_sequence_expr(node.target, self._sequence_vars):
                factor = _eval_static_number(node.value)
                if factor is not None and factor > MAX_STATIC_MULT_FACTOR:
                    self._add_bomb(
                        node,
                        "mult_resource_bomb",
                        f"Phép nhân lặp chuỗi/danh sách với hệ số quá lớn ({factor}) bị chặn để bảo vệ bộ nhớ.",
                    )
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self.has_for = True
        self.generic_visit(node)

    def visit_While(self, node: ast.While) -> None:
        self.has_while = True
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        self.has_if = True
        if (
            len(node.orelse) == 1
            and isinstance(node.orelse[0], ast.If)
            and getattr(node.orelse[0], "col_offset", -1)
            == getattr(node, "col_offset", -2)
        ):
            self.has_elif = True
        self.generic_visit(node)

    def visit_Slice(self, node: ast.Slice) -> None:
        if node.step is not None:
            step_val = _eval_static_number(node.step)
            if step_val is not None:
                if step_val < 0:
                    self.uses_neg_step_slice = True
            else:
                self.uses_dynamic_step_slice = True
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name):
            fn_name = node.func.id
            self._record_call_name(fn_name)
            if fn_name == "input":
                self.uses_input = True
            elif fn_name == "type":
                if (
                    len(node.args) == 1
                    and not node.keywords
                    and not isinstance(node.args[0], ast.Starred)
                ):
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.Name) and (
                        arg0.id in _BUILTIN_CALLABLE_OR_TYPE_TARGETS
                        or arg0.id in self._all_function_names
                        or arg0.id in self._imported_names
                    ):
                        self._add_security(
                            node,
                            f"unsafe_type_target:{arg0.id}",
                            f"Không được phép gọi type() lên hàm/mô-đun/kiểu dựng sẵn '{arg0.id}'.",
                        )
                    elif (
                        isinstance(arg0, ast.Attribute)
                        and isinstance(arg0.value, ast.Name)
                        and arg0.value.id in self._imported_names
                    ):
                        self._add_security(
                            node,
                            f"unsafe_type_target:{arg0.value.id}.{arg0.attr}",
                            "Không được phép gọi type() lên hàm/thuộc tính của mô-đun.",
                        )
                    self._allowed_type_name_ids.add(id(node.func))
                else:
                    self._add_security(
                        node,
                        "unsafe_type_call",
                        "Hàm type() chỉ được phép dùng với đúng 1 đối số dạng type(x) (cấm dạng 3 đối số tạo lớp động).",
                    )
                    # Đánh dấu để không trùng báo lỗi lần 2 ở visit_Name
                    self._allowed_type_name_ids.add(id(node.func))
            elif fn_name == "pow" and len(node.args) >= 2:
                exp_val = _eval_static_number(node.args[1])
                if exp_val is not None and abs(exp_val) > MAX_STATIC_POW_EXP:
                    self._add_bomb(
                        node,
                        "pow_resource_bomb",
                        f"Lời gọi pow() với số mũ quá lớn ({exp_val}) bị chặn để bảo vệ tài nguyên.",
                    )
        elif isinstance(node.func, ast.Attribute):
            self._record_call_name(node.func.attr)

        for kw in node.keywords:
            if kw.arg:
                if kw.arg.startswith("__"):
                    self._add_security(
                        kw,
                        f"dunder_kwarg:{kw.arg}",
                        f"Tham số từ khóa dunder '{kw.arg}' bị cấm trong Sandbox.",
                    )

        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Pow):
            exp_val = _eval_static_number(node.right)
            if exp_val is not None and abs(exp_val) > MAX_STATIC_POW_EXP:
                self._add_bomb(
                    node,
                    "pow_resource_bomb",
                    f"Phép lũy thừa có số mũ hằng vượt giới hạn {MAX_STATIC_POW_EXP} bị chặn.",
                )
        elif isinstance(node.op, ast.Mult):
            left_num = _eval_static_number(node.left)
            right_num = _eval_static_number(node.right)
            left_seq = _is_sequence_expr(node.left, self._sequence_vars)
            right_seq = _is_sequence_expr(node.right, self._sequence_vars)

            if left_seq and right_num is not None and right_num > MAX_STATIC_MULT_FACTOR:
                self._add_bomb(
                    node,
                    "mult_resource_bomb",
                    f"Phép nhân lặp chuỗi/danh sách vượt giới hạn {MAX_STATIC_MULT_FACTOR} phần tử bị chặn.",
                )
            elif right_seq and left_num is not None and left_num > MAX_STATIC_MULT_FACTOR:
                self._add_bomb(
                    node,
                    "mult_resource_bomb",
                    f"Phép nhân lặp chuỗi/danh sách vượt giới hạn {MAX_STATIC_MULT_FACTOR} phần tử bị chặn.",
                )
        self.generic_visit(node)


class SecurityASTGate:
    """
    Cổng kiểm tra tĩnh Lớp 1 (giới hạn đầu vào) + Lớp 2 (AST Allowlist & Anti-Bomb)
    thuần Python Standard Library cho mã nguồn Python lớp 10 Chủ đề F.
    """

    def __init__(
        self,
        *,
        max_bytes: int = MAX_CODE_BYTES,
        max_lines: int = MAX_CODE_LINES,
        max_ast_nodes: int = MAX_AST_NODES,
        max_ast_depth: int = MAX_AST_DEPTH,
    ) -> None:
        self.max_bytes = int(max_bytes)
        self.max_lines = int(max_lines)
        self.max_ast_nodes = int(max_ast_nodes)
        self.max_ast_depth = int(max_ast_depth)

    def inspect(
        self,
        code: str,
        *,
        allowed_imports: Sequence[str] = ("math",),
        allow_global: bool = False,
        allow_try_except: bool = False,
    ) -> ASTInspectionResult:
        """Kiểm tra mã nguồn qua Lớp 1 & Lớp 2 và trích xuất `ASTFeatures`."""
        if not isinstance(code, str):
            return ASTInspectionResult(
                ok=False,
                error_type="INPUT_LIMIT",
                error_line=None,
                error_msg="Mã nguồn gửi lên không hợp lệ (không phải chuỗi văn bản).",
                features=None,
                violations=("invalid_code_type",),
            )

        # Lớp 1: Cổng tiền kiểm đầu vào
        if "\x00" in code:
            return ASTInspectionResult(
                ok=False,
                error_type="INPUT_LIMIT",
                error_line=None,
                error_msg="Mã nguồn chứa ký tự điều khiển null (\\x00) không hợp lệ.",
                features=None,
                violations=("null_byte_not_allowed",),
            )

        byte_len = len(code.encode("utf-8"))
        if byte_len > self.max_bytes:
            return ASTInspectionResult(
                ok=False,
                error_type="INPUT_LIMIT",
                error_line=None,
                error_msg=(
                    f"Dung lượng mã nguồn ({byte_len} bytes) vượt giới hạn cho phép "
                    f"{self.max_bytes} bytes (16 KB)."
                ),
                features=None,
                violations=(f"code_bytes_exceeded:{byte_len}>{self.max_bytes}",),
            )

        line_count = len(code.splitlines())
        if line_count > self.max_lines:
            return ASTInspectionResult(
                ok=False,
                error_type="INPUT_LIMIT",
                error_line=self.max_lines + 1,
                error_msg=(
                    f"Số dòng mã nguồn ({line_count}) vượt giới hạn tối đa "
                    f"{self.max_lines} dòng."
                ),
                features=None,
                violations=(f"code_lines_exceeded:{line_count}>{self.max_lines}",),
            )

        # Lớp 2a: Phân tích cú pháp AST
        try:
            tree = ast.parse(code, filename="<student_code>", mode="exec")
        except SyntaxError as exc:
            err_cls = type(exc).__name__
            lineno = exc.lineno if exc.lineno is not None else None
            detail = str(exc.msg or "lỗi cú pháp").strip()
            line_hint = f" tại dòng {lineno}" if lineno is not None else ""
            return ASTInspectionResult(
                ok=False,
                error_type="SYNTAX_ERROR",
                error_line=lineno,
                error_msg=f"{err_cls}{line_hint}: {detail}",
                features=None,
                violations=(f"syntax_error:{err_cls}",),
            )
        except (RecursionError, MemoryError):
            return ASTInspectionResult(
                ok=False,
                error_type="RESOURCE_BOMB",
                error_line=None,
                error_msg="Cấu trúc biểu thức lồng nhau quá sâu, vượt giới hạn trình phân tích.",
                features=None,
                violations=("parser_recursion_bomb",),
            )

        # Lớp 2b: Chống bom trình biên dịch (số nút & độ sâu AST)
        node_count, max_depth = _measure_tree_complexity(tree)
        if node_count > self.max_ast_nodes:
            return ASTInspectionResult(
                ok=False,
                error_type="RESOURCE_BOMB",
                error_line=None,
                error_msg=(
                    f"Chương trình có quá nhiều nút cú pháp ({node_count} > {self.max_ast_nodes}), "
                    "vượt giới hạn bài tập lớp 10."
                ),
                features=None,
                violations=(f"ast_node_limit:{node_count}>{self.max_ast_nodes}",),
            )

        if max_depth > self.max_ast_depth:
            return ASTInspectionResult(
                ok=False,
                error_type="RESOURCE_BOMB",
                error_line=None,
                error_msg=(
                    f"Độ sâu lồng nhau của cấu trúc lệnh ({max_depth} > {self.max_ast_depth}) "
                    "vượt giới hạn cho phép."
                ),
                features=None,
                violations=(f"ast_depth_limit:{max_depth}>{self.max_ast_depth}",),
            )

        # Lớp 2c: Duyệt AST kiểm tra quy tắc bảo mật + trích xuất đặc trưng
        allowed_set = frozenset(
            str(m).strip() for m in (allowed_imports or ()) if str(m).strip()
        )
        visitor = _SecurityAndFeatureVisitor(
            allowed_imports=allowed_set,
            allow_global=bool(allow_global),
            allow_try_except=bool(allow_try_except),
        )
        visitor.visit(tree)

        structural_dump = ast.dump(tree, include_attributes=False)
        structural_hash = hashlib.sha256(structural_dump.encode("utf-8")).hexdigest()

        features = ASTFeatures(
            stmt_count=visitor.stmt_count,
            has_for=visitor.has_for,
            has_while=visitor.has_while,
            has_if=visitor.has_if,
            has_elif=visitor.has_elif,
            defined_functions=tuple(visitor.defined_functions),
            called_names=tuple(visitor.called_names),
            uses_input=visitor.uses_input,
            top_level_assigns=tuple(visitor.top_level_assigns),
            uses_neg_step_slice=visitor.uses_neg_step_slice,
            uses_dynamic_step_slice=visitor.uses_dynamic_step_slice,
            has_global=visitor.has_global,
            has_try_except=visitor.has_try_except,
            top_level_functions=tuple(visitor.top_level_functions),
            top_level_function_arg_counts=dict(visitor.top_level_function_arg_counts),
            ast_structural_hash=structural_hash,
            ast_node_count=node_count,
            ast_max_depth=max_depth,
        )

        # Ưu tiên báo SECURITY_VIOLATION trước RESOURCE_BOMB nếu cùng lúc có cả hai
        if visitor.security_violations:
            first_line, _, first_msg = visitor.security_violations[0]
            all_tags = tuple(
                [tag for _, tag, _ in visitor.security_violations]
                + [tag for _, tag, _ in visitor.bomb_violations]
            )
            return ASTInspectionResult(
                ok=False,
                error_type="SECURITY_VIOLATION",
                error_line=first_line,
                error_msg=first_msg,
                features=features,
                violations=all_tags,
            )

        if visitor.bomb_violations:
            first_line, _, first_msg = visitor.bomb_violations[0]
            all_tags = tuple(tag for _, tag, _ in visitor.bomb_violations)
            return ASTInspectionResult(
                ok=False,
                error_type="RESOURCE_BOMB",
                error_line=first_line,
                error_msg=first_msg,
                features=features,
                violations=all_tags,
            )

        return ASTInspectionResult(
            ok=True,
            error_type="",
            error_line=None,
            error_msg="",
            features=features,
            violations=(),
        )

    def check_source(
        self,
        code: str,
        *,
        allowed_imports: Sequence[str] = ("math",),
        allow_global: bool = False,
        allow_try_except: bool = False,
    ) -> ASTInspectionResult:
        """Bí danh tương thích với cầu nối `core/sandbox.py` và `core/validator.py`."""
        return self.inspect(
            code,
            allowed_imports=allowed_imports,
            allow_global=allow_global,
            allow_try_except=allow_try_except,
        )


__all__ = [
    "ASTInspectionResult",
    "FORBIDDEN_NAMES",
    "MAX_AST_DEPTH",
    "MAX_AST_NODES",
    "MAX_CODE_BYTES",
    "MAX_CODE_LINES",
    "MAX_STATIC_MULT_FACTOR",
    "MAX_STATIC_POW_EXP",
    "SecurityASTGate",
]

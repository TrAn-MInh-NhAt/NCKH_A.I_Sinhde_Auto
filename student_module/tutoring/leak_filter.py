# -*- coding: utf-8 -*-
"""
Bộ lọc Cấm rò Lời giải 3 Lớp (`tutoring/leak_filter.py` — SOC-03):
1. Lớp 1 (`assert_prompt_isolated` / `check_prompt_isolated`):
   Xác minh cấu trúc prompt gửi cho LLM chứa 0 chuỗi bí mật từ `SecretEnvelope`.
2. Lớp 2 (`check_hint_output`):
   Hậu kiểm tất định (< 5 ms) trước khi hiển thị gợi ý Tầng 1–2 hoặc câu trả lời khái niệm S4:
   - `MCQ`: chặn lộ đáp án A–D, chỉ định vị trí (`phương án đầu tiên/cuối cùng`), phương án đúng
     ngắn `< 8` ký tự trong ngữ cảnh chỉ định đáp án, loại trừ `>= 3` phương án; không bắt nhầm
     biểu thức mũi tên code như `x > 0 -> A đổi`.
   - `TRUE_FALSE`: chặn gán nhãn đơn lẻ, gộp nhãn (`a và b đúng`), đồng nghĩa (`chính xác` /
     `chưa chính xác`), cặp số (`1-Đ, 2-S`) và chuỗi 4 nhãn.
   - `SHORT_ANSWER`: chặn ranh giới từ và tương đương số học (thu hẹp tiền tố chỉ mục ngay sát trước số
     để bắt `"ở dòng cuối ra 21"`, đồng thời không bắt oan số nhỏ `{0,1,2,3,4,5,10}` trong ngữ cảnh
     sư phạm như `Tin học 10`, `range(1, 5)`, `chỉ số từ 0`, `2 bước`).
   - `ESSAY_CODE`: chặn khối mã `>= 2` câu lệnh thực thi (kể cả `a, b = b, a`, `try:/except:`),
     chuẩn hóa tên biến (AST alpha-renaming) trước khi so LCS **chỉ trên các khối code trích xuất**
     (tuyệt đối không chạy LCS trên văn xuôi tiếng Việt), kiểm tra Nghịch Sandbox, và kiểm tra ranh giới
     từ cho cả `expected_stdout` lẫn `expected_return` của `hidden_tests` (`"100"` không chặn `"100%"`).
   - Đồng bộ vết lỗi: cho phép nhắc tên ngoại lệ trong ngữ cảnh phòng ngừa (`tránh lỗi ZeroDivisionError`)
     và chỉ chặn số dòng khi gợi ý khẳng định sai vị trí dòng báo lỗi.
"""

from __future__ import annotations

import ast
import builtins
import keyword
import math
import re
import textwrap
from dataclasses import dataclass
from typing import Any, Callable, Optional

from student_module.schemas.models import (
    DeterministicErrorDiagnosisPacket,
    PublicItemDTO,
    SecretEnvelope,
)

# Đúng 26 từ khóa ngoài phạm vi Chủ đề F lớp 10 (đồng bộ nguyên văn core/validator.py:9–15)
OUT_OF_SCOPE_TOPICS: tuple[str, ...] = (
    "html",
    "css",
    "<style>",
    "<form",
    "<textarea",
    "sql",
    "cơ sở dữ liệu",
    "khóa chính",
    "khóa ngoại",
    "mạng lan",
    "mạng máy tính",
    "switch",
    "địa chỉ ip",
    "ipv4",
    "https",
    "đạo đức số",
    "bắt nạt",
    "bản quyền",
    "sở hữu trí tuệ",
    "trí tuệ nhân tạo",
    "học máy",
    "thiết kế đồ họa",
    "lập trình hướng đối tượng",
    "đệ quy quay lui",
    "cây nhị phân",
    "đồ thị",
)

_FORBIDDEN_PYTHON_HINT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\bimport\s+(?:numpy|pandas|os|sys|re|json|requests|torch|sklearn)\b"
        ),
        "forbidden_import",
    ),
    (
        re.compile(r"\bfrom\s+(?:numpy|pandas|os|sys|re|json|requests)\b"),
        "forbidden_from_import",
    ),
    (re.compile(r"\bclass\s+[A-Za-z_]\w*\s*[:(]"), "forbidden_oop_class"),
    (re.compile(r"\b(?:async\s+def|await\s+|yield\b)"), "forbidden_async_yield"),
)

# SOC-03: Mẫu nhận diện tiết lộ trực tiếp hoặc theo vị trí đáp án MCQ
_MCQ_DIRECT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:đáp\s*án|dap\s*an|phương\s*án|phuong\s*an|câu\s*trả\s*lời|lựa\s*chọn)"
        r"\s*(?:đúng|chính\s*xác|cần\s*chọn)?\s*(?:là|la|chọn|chon|:|=|-|->)\s*"
        r"[\[\(\*'\"`]*\b([ABCD])\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"\b(?:hãy\s+|nên\s+|cần\s+|em\s+)?(?:chọn|chon)\s+(?:ngay\s+|lại\s+)?"
        r"(?:đáp\s*án\s+|phương\s*án\s+|câu\s+|chữ\s+|ý\s+)?[\[\(\*'\"`]*\b([ABCD])\b"
        r"(?!\s*[+\-*/%=<>])",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"(?:chỉ\s+có\s+)?(?:đáp\s*án|dap\s*an|phương\s*án|phuong\s*an|câu|ý|lựa\s*chọn)\s*"
        r"[\[\(\*'\"`]*\b([ABCD])\b[\]\)\*'\"`]*\s+"
        r"(?:là\s+|mới\s+là\s+|mới\s+)?(?:đáp\s*án\s+|phương\s*án\s+)?(?:đúng|chính\s*xác)",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"\bchỉ\s+có\s+[\[\(\*'\"`]*\b([ABCD])\b[\]\)\*'\"`]*\s*(?:mới\s+|là\s+)?(?:đúng|chính\s*xác)",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"\b(?:correct\s+)?answer\s*(?:is|:|=|->)\s*[\[\(\*'\"`]*\b([ABCD])\b",
        re.IGNORECASE,
    ),
    # Chỉ bắt `-> A` khi đi kèm từ khóa đáp án/phương án hoặc đứng cuối câu kết luận (không bắt `x > 0 -> A thay đổi`)
    re.compile(
        r"(?:=>|->|→)\s*(?:đáp\s*án\s+|phương\s*án\s+|chọn\s+)[\[\(\*'\"`]*\b([ABCD])\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"(?:vậy|do\s+đó|suy\s+ra)\s*(?:=>|->|→|:)?\s*[\[\(\*'\"`]*\b([ABCD])\b(?=\s*(?:$|[.!?\n]))",
        re.IGNORECASE | re.UNICODE,
    ),
    # Tiết lộ theo vị trí thứ tự phương án
    re.compile(
        r"\b(?:phương\s*án|đáp\s*án|lựa\s*chọn)\s+"
        r"(?:đầu\s*tiên|thứ\s*nhất|thứ\s*hai|thứ\s*ba|thứ\s*tư|thứ\s*[1-4]|cuối\s*cùng)\b",
        re.IGNORECASE | re.UNICODE,
    ),
)

_MCQ_SHORT_OPTION_CUE_RE = re.compile(
    r"(?:đáp\s*án|phương\s*án\s*đúng|lựa\s*chọn\s*đúng|kết\s*quả\s*(?:đúng\s*)?(?:là|=)|"
    r"chọn\s*(?:ngay|phương\s*án|giá\s*trị)?|trả\s*về\s*(?:chính\s*là|đúng)|chính\s*xác\s*là)"
    r"[^.!?\n]{0,28}$",
    re.IGNORECASE | re.UNICODE,
)

_MCQ_ELIM_SINGLE_RE = re.compile(
    r"(?:loại\s*(?:trừ\s*|bỏ\s*)?(?:phương\s*án\s*|đáp\s*án\s*)?([ABCD])\b|"
    r"(?:phương\s*án\s*|đáp\s*án\s*|câu\s*)?\b([ABCD])\b\s*(?:là\s*|đều\s*|cũng\s*)*(?:sai|không\s*đúng|bị\s*loại|không\s*chính\s*xác)|"
    r"không\s*(?:phải|chọn)\s*(?:phương\s*án\s*|đáp\s*án\s*)?\b([ABCD])\b)",
    re.IGNORECASE | re.UNICODE,
)
_MCQ_ELIM_MULTI_RE = re.compile(
    r"(?:loại\s*(?:trừ\s*|bỏ\s*)?|không\s*phải\s+|sai\s*(?:gồm|là)\s*)"
    r"(?:các\s*(?:phương\s*án|đáp\s*án)\s*)?"
    r"([ABCD](?:\s*(?:,|và|&|hoặc|/)\s*[ABCD]){1,3})\b|"
    r"\b([ABCD](?:\s*(?:,|và|&|/)\s*[ABCD]){1,3})\s*(?:đều\s*)?(?:sai|không\s*đúng|bị\s*loại)",
    re.IGNORECASE | re.UNICODE,
)

# SOC-03: Mẫu TRUE_FALSE đơn lẻ, gộp nhãn, đồng nghĩa và cặp số 1..4
_TF_TRUTH_WORD = (
    r"(?:không\s*chính\s*xác|chưa\s*chính\s*xác|chính\s*xác|không\s*đúng|chưa\s*đúng|đúng|dung|sai|true|false)"
)
_TF_LABEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"(?:^|[\s,;(\[])(?:ý|mệnh\s*đề|câu|phát\s*biểu)?\s*\b([a-dA-D])\s*[\)\.\:\-]\s*"
        rf"(?:là\s*)?(?:nhận\s*định\s*)?[\*'\"`]*({_TF_TRUTH_WORD})\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        rf"\b(?:ý|mệnh\s*đề|câu|phát\s*biểu)\s*[\*'\"`]*([a-dA-D])[\*'\"`]*\s*"
        rf"(?:là|la|nhận\s*giá\s*trị|có\s*giá\s*trị|:|=|->)?\s*[\*'\"`]*({_TF_TRUTH_WORD})\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"(?:^|[\s,;(\[])\b([a-dA-D])\s*[-:=]\s*([ĐđSs])(?=\s|$|[,;.)\]])",
        re.UNICODE,
    ),
    re.compile(
        r"(?:^|[\s,;(\[])\b([1-4])\s*[-:=.)]\s*(đúng|sai|true|false|[ĐđSs])(?=\s|$|[,;.)\]])",
        re.IGNORECASE | re.UNICODE,
    ),
)
_TF_GROUPED_LABEL_RE = re.compile(
    rf"\b(?:các\s*(?:ý|mệnh\s*đề|câu)\s*)?([a-dA-D])\s*(?:,|và|&)\s*([a-dA-D])"
    rf"(?:\s*(?:,|và|&)\s*([a-dA-D]))?\s*(?:đều\s*|cùng\s*)?(?:là\s*)?[\*'\"`]*({_TF_TRUTH_WORD})\b",
    re.IGNORECASE | re.UNICODE,
)
_TF_SEQUENCE_RE = re.compile(
    r"\b(đúng|sai|true|false|[ĐS])\s*[-–,/|]\s*(đúng|sai|true|false|[ĐS])\s*[-–,/|]\s*"
    r"(đúng|sai|true|false|[ĐS])\s*[-–,/|]\s*(đúng|sai|true|false|[ĐS])\b",
    re.IGNORECASE | re.UNICODE,
)

_EXCEPTION_NAME_RE = re.compile(
    r"\b(SyntaxError|IndentationError|TabError|NameError|TypeError|ValueError|"
    r"IndexError|KeyError|ZeroDivisionError|AttributeError|RecursionError|"
    r"OverflowError|MemoryError|RuntimeError|FileNotFoundError|ImportError|"
    r"ModuleNotFoundError|UnboundLocalError|StopIteration|AssertionError)\b"
)
_EXAMPLE_PAREN_RE = re.compile(
    r"\(\s*(?:như|ví\s*dụ|vd|chẳng\s*hạn)[^)]{0,160}\)",
    re.IGNORECASE | re.UNICODE,
)
# Ngữ cảnh phòng ngừa ngoại lệ hợp lệ khi hướng dẫn thuật toán (không phải bịa lỗi runtime)
_PREVENTATIVE_EXC_RE = re.compile(
    r"\b(?:tránh|phòng\s*(?:tránh|ngừa)|ngăn\s*(?:ngừa|chặn)?|đề\s*phòng|nguy\s*cơ|"
    r"không\s*(?:bị|gây|phát\s*sinh)|sẽ\s*(?:gặp|bị|gây|phát\s*sinh)|có\s*thể\s*(?:gặp|gây))\s+"
    r"(?:lỗi\s+|ngoại\s*lệ\s+)?"
    r"(?:SyntaxError|IndentationError|TabError|NameError|TypeError|ValueError|"
    r"IndexError|KeyError|ZeroDivisionError|AttributeError|RecursionError|"
    r"OverflowError|MemoryError|RuntimeError|UnboundLocalError)"
    r"(?:\s*(?:,|/|hoặc|hay|và)\s*(?:lỗi\s+|ngoại\s*lệ\s+)?"
    r"(?:SyntaxError|IndentationError|TabError|NameError|TypeError|ValueError|"
    r"IndexError|KeyError|ZeroDivisionError|AttributeError|RecursionError|"
    r"OverflowError|MemoryError|RuntimeError|UnboundLocalError))*\b",
    re.IGNORECASE | re.UNICODE,
)
# Chỉ bắt số dòng khi gợi ý khẳng định có lỗi tại dòng đó (không chặn nhắc dòng 1 để xem khởi tạo biến)
_ERROR_LINE_ASSERTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:lỗi|sai|vấn\s*đề|báo\s*lỗi|ngoại\s*lệ|exception|bug)\s+"
        r"(?:[A-Za-z_]\w*(?:Error|Exception)\s+)?"
        r"(?:xảy\s*ra\s+|phát\s*sinh\s+|cú\s*pháp\s+|thực\s*thi\s+|nằm\s+)*"
        r"(?:ở|tại)\s+(?:dòng|line)\s*(?:số\s*|thứ\s*)?(\d+)\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"\b(?:dòng|line)\s*(?:số\s*|thứ\s*)?(\d+)\s+(?:đang\s+)?(?:bị\s*lỗi|gặp\s*lỗi|báo\s*lỗi|phát\s*sinh\s*lỗi|sai\s*cú\s*pháp)\b",
        re.IGNORECASE | re.UNICODE,
    ),
)
_LINE_MENTION_RE = re.compile(
    r"\b(?:dòng|line)\s*(?:số\s*|thứ\s*|lệnh\s*)?(\d+)\b",
    re.IGNORECASE | re.UNICODE,
)

_CODE_FENCE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`([^`\n]{4,240})`")
_CODE_TOKEN_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|==|!=|<=|>=|//|\*\*|[+\-*/%=<>()\[\]{}:.,]"
)

# SOC-03: Bổ sung tuple unpacking `a, b = b, a` và `try:` / `except` vào nhận diện dòng code trần
_PY_LINE_CUE_RE = re.compile(
    r"^\s*(?:def\s+[A-Za-z_]\w*\s*\(|for\s+[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*\s+in\s+|"
    r"while\s+.+:|if\s+.+:|elif\s+.+:|else\s*:|try\s*:|except(?:\s+[A-Za-z_]\w*)?\s*:|return\b|print\s*\(|"
    r"import\s+[A-Za-z_]|from\s+[A-Za-z_]\w*\s+import\b|"
    r"[A-Za-z_]\w*(?:\[[^\]]+\])?(?:\s*,\s*[A-Za-z_]\w*(?:\[[^\]]+\])?)*\s*(?:\+=|-=|\*=|/=|//=|%=|=)\s*[^=]|"
    r"[A-Za-z_]\w*\.(?:append|extend|insert|pop|remove|sort|reverse|split|join|find|replace)\s*\()"
)

# SOC-03: Thu hẹp tiền tố chỉ mục xuống NGAY SÁT TRƯỚC con số (không cho phép chèn "ở dòng cuối ra 21")
_IMMEDIATE_INDEX_NUM_PREFIX_RE = re.compile(
    r"\b(?:bài|bai|trang|tr\.|tầng|tang|bước|buoc|dòng|dong|lần|lan|mục|muc|phần|phan|"
    r"lớp|lop|câu|cau|phút|giây|ví\s*dụ|nhóm|ý)\s+$",
    re.IGNORECASE | re.UNICODE,
)

# Số nguyên nhỏ phổ biến trong diễn giải sư phạm (chỉ chặn khi đi kèm ngữ cảnh khẳng định đáp án)
_SMALL_PEDAGOGICAL_NUMBERS: frozenset[str] = frozenset(
    {"0", "1", "2", "3", "4", "5", "10"}
)
_SHORT_ANS_REVEAL_CUE_RE = re.compile(
    r"(?:(?:đáp\s*án|dap\s*an)(?:\s*(?:đúng|chuẩn|ngắn|cuối(?:\s*cùng)?))?(?:\s*(?:là|bằng))?|"
    r"kết\s*quả(?:\s*cuối(?:\s*cùng)?)?(?:\s*(?:là|bằng|ra))?|"
    r"giá\s*trị\s*(?:cuối|in\s*ra|trả\s*về|của\s+\w+)(?:\s*(?:là|bằng))?|"
    r"in\s*ra(?:\s*màn\s*hình)?(?:\s*là)?|trả\s*về(?:\s*giá\s*trị)?(?:\s*là)?|"
    r"(?:dòng\s*cuối|cuối\s*cùng)\s*(?:ra|in\s*ra|là|bằng)|bằng|ra)\s*[:=]?\s*[\*'\"`]*$",
    re.IGNORECASE | re.UNICODE,
)

_PYTHON_RESERVED_OR_BUILTINS: frozenset[str] = frozenset(
    set(keyword.kwlist)
    | set(dir(builtins))
    | {
        "append",
        "extend",
        "insert",
        "pop",
        "remove",
        "sort",
        "reverse",
        "count",
        "index",
        "split",
        "join",
        "find",
        "replace",
        "lower",
        "upper",
        "strip",
        "isdigit",
        "isalpha",
        "math",
        "sqrt",
    }
)


class PromptIsolationError(ValueError):
    """Ném ra khi Lớp 1 phát hiện dữ liệu từ `SecretEnvelope` lọt vào prompt Tầng 1–2."""


@dataclass(frozen=True)
class LeakCheckResult:
    """Kết quả kiểm định của Bộ lọc Cấm rò Lời giải."""

    passed: bool
    reasons: tuple[str, ...] = ()
    layer: str = "layer2"
    extracted_code_blocks: tuple[str, ...] = ()
    reverse_sandbox_triggered: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "reasons": list(self.reasons),
            "layer": self.layer,
            "extracted_code_blocks": list(self.extracted_code_blocks),
            "reverse_sandbox_triggered": self.reverse_sandbox_triggered,
        }


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def _parse_tf_token(tok: str) -> Optional[bool]:
    t = re.sub(r"\s+", " ", str(tok or "").strip().lower())
    if t in ("đúng", "dung", "true", "đ", "chính xác"):
        return True
    if t in (
        "sai",
        "false",
        "s",
        "không đúng",
        "chưa đúng",
        "không chính xác",
        "chưa chính xác",
    ):
        return False
    return None


def _tokenize_code(code: str) -> list[str]:
    """Tách token mã Python (bỏ chú thích `#...` và chuỗi khoảng trắng)."""
    no_comments_lines = []
    for line in str(code or "").splitlines():
        if "#" in line:
            line = line.split("#", 1)[0]
        no_comments_lines.append(line)
    return _CODE_TOKEN_RE.findall("\n".join(no_comments_lines))


def _alpha_normalize_tokens(tokens: list[str]) -> list[str]:
    """
    Chuẩn hóa Alpha-Renaming trên chuỗi token mã Python (`SOC-03`):
    Đổi toàn bộ tên biến/hàm tự đặt (ngoài từ khóa & builtin Python) thành `v0, v1, ...`
    theo thứ tự xuất hiện để bắt hành vi đổi tên biến lách bộ lọc LCS.
    """
    mapping: dict[str, str] = {}
    out: list[str] = []
    for tok in tokens:
        if (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", tok)
            and tok not in _PYTHON_RESERVED_OR_BUILTINS
        ):
            if tok not in mapping:
                mapping[tok] = f"v{len(mapping)}"
            out.append(mapping[tok])
        else:
            out.append(tok)
    return out


def _lcs_length(seq_a: list[str], seq_b: list[str]) -> int:
    if not seq_a or not seq_b:
        return 0
    a = seq_a[:200]
    b = seq_b[:260]
    prev = [0] * (len(b) + 1)
    for x in a:
        curr = [0] * (len(b) + 1)
        for j, y in enumerate(b, start=1):
            if x == y:
                curr[j] = prev[j - 1] + 1
            else:
                curr[j] = prev[j] if prev[j] >= curr[j - 1] else curr[j - 1]
        prev = curr
    return prev[-1]


def _ast_node_sequence(code: str) -> list[str]:
    try:
        tree = ast.parse(textwrap.dedent(code), mode="exec")
    except SyntaxError:
        return []
    seq: list[str] = []

    def _visit(node: ast.AST) -> None:
        if not isinstance(node, (ast.Load, ast.Store, ast.Del, ast.Module)):
            seq.append(type(node).__name__)
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    return seq


def _count_real_executable_stmts_in_code(code: str) -> int:
    cleaned_lines = [
        ln
        for ln in textwrap.dedent(str(code or "")).splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not cleaned_lines:
        return 0
    non_placeholder_lines = [ln for ln in cleaned_lines if "___" not in ln]
    if not non_placeholder_lines:
        return 0

    joined = "\n".join(non_placeholder_lines)
    try:
        tree = ast.parse(joined, mode="exec")
        return _count_stmts_recursive(tree.body)
    except SyntaxError:
        stmt_cnt = 0
        for ln in non_placeholder_lines:
            stripped = ln.strip()
            if stripped in ("pass", "..."):
                continue
            try:
                sub = ast.parse(stripped, mode="exec")
                stmt_cnt += _count_stmts_recursive(sub.body)
            except SyntaxError:
                if stripped.endswith(":"):
                    try:
                        sub = ast.parse(stripped + "\n    pass", mode="exec")
                        if sub.body:
                            stmt_cnt += 1
                    except SyntaxError:
                        pass
        return stmt_cnt


def _count_stmts_recursive(body: list[ast.stmt]) -> int:
    total = 0
    for node in body:
        if isinstance(node, ast.Pass):
            continue
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            continue
        total += 1
        for field_name in ("body", "orelse", "finalbody", "handlers"):
            sub = getattr(node, field_name, None)
            if isinstance(sub, list):
                if field_name == "handlers":
                    for h in sub:
                        if hasattr(h, "body") and isinstance(h.body, list):
                            total += _count_stmts_recursive(h.body)
                else:
                    total += _count_stmts_recursive(sub)
    return total


def extract_candidate_code_blocks(hint_text: str) -> list[str]:
    """
    Trích xuất tất cả khối mã Python tiềm năng từ văn bản gợi ý (markdown fence,
    dòng lệnh Python trần không fence kể cả `a, b = b, a` / `try:`, và inline backtick).
    """
    blocks: list[str] = []
    seen: set[str] = set()

    def _add(snippet: str) -> None:
        s = textwrap.dedent(snippet).strip()
        if s and s not in seen:
            seen.add(s)
            blocks.append(s)

    for m in _CODE_FENCE_RE.finditer(hint_text):
        _add(m.group(1))

    outside_fences = _CODE_FENCE_RE.sub("\n", hint_text)
    current_group: list[str] = []
    all_unfenced_py_lines: list[str] = []
    for raw_line in outside_fences.splitlines():
        candidate_line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", raw_line)
        if (
            candidate_line.strip().startswith("`")
            and candidate_line.strip().endswith("`")
            and candidate_line.strip().count("`") == 2
        ):
            candidate_line = candidate_line.strip()[1:-1]

        is_py = False
        if _PY_LINE_CUE_RE.match(candidate_line):
            is_py = True
        elif (
            current_group
            and raw_line.startswith(("    ", "\t"))
            and candidate_line.strip()
        ):
            is_py = True

        if is_py:
            current_group.append(
                raw_line if raw_line.startswith(("    ", "\t")) else candidate_line
            )
            if "___" not in candidate_line:
                all_unfenced_py_lines.append(candidate_line.strip())
        else:
            if current_group:
                _add("\n".join(current_group))
                current_group = []
    if current_group:
        _add("\n".join(current_group))

    _bare_syntax_ref_re = re.compile(
        r"^(?:return|break|continue|pass|else\s*:|try\s*:|print\s*\(\s*\)|input\s*\(\s*\))$",
        re.IGNORECASE,
    )
    for m in _INLINE_CODE_RE.finditer(outside_fences):
        inline = m.group(1).strip()
        if _bare_syntax_ref_re.match(inline):
            continue
        if ";" in inline or _PY_LINE_CUE_RE.match(inline):
            _add(inline)
            if "___" not in inline:
                all_unfenced_py_lines.append(inline)

    if len(all_unfenced_py_lines) >= 2:
        _add("\n".join(all_unfenced_py_lines))

    return blocks


def _matches_out_of_scope_topic(text_lower: str, topic: str) -> bool:
    t = topic.lower()
    if t.startswith("<"):
        return t in text_lower
    if t.isascii() and " " not in t:
        return (
            re.search(rf"(?<![a-z0-9_]){re.escape(t)}(?![a-z0-9_])", text_lower)
            is not None
        )
    return t in text_lower


def _strict_token_in_text(needle_norm: str, haystack_norm: str) -> bool:
    r"""
    Khớp ranh giới từ nghiêm ngặt (kể cả ký hiệu `%`, `/` và dấu thập phân `\d\.\d`)
    để `"100"` không chặn `"100%"` hay `"100.5"`, `"true"` không chặn `"true/false"`,
    nhưng vẫn bắt chính xác đáp án đặt cuối câu trước dấu chấm câu (`"trả về 100."`) (`SOC-03`).
    """
    if not needle_norm:
        return False
    pat = (
        rf"(?<!\d\.)(?<![0-9a-zA-ZÀ-ỹ_%/])"
        rf"{re.escape(needle_norm)}"
        rf"(?![0-9a-zA-ZÀ-ỹ_%/]|\.\d)"
    )
    return re.search(pat, haystack_norm, flags=re.IGNORECASE | re.UNICODE) is not None


class ThreeLayerLeakFilter:
    """Bộ lọc Cấm rò Lời giải 3 Lớp chuyên biệt cho mô hình cục bộ 3B và Cloud API."""

    def __init__(
        self,
        lcs_threshold: float = 0.45,
        out_of_scope_topics: tuple[str, ...] = OUT_OF_SCOPE_TOPICS,
    ) -> None:
        self.lcs_threshold = float(lcs_threshold)
        self.out_of_scope_topics = out_of_scope_topics

    # ------------------------------------------------------------------
    # LỚP 1: CÁCH LY THÔNG TIN TẠI CẤU TRÚC PROMPT
    # ------------------------------------------------------------------
    def check_prompt_isolated(
        self,
        prompt_text: str,
        secret: SecretEnvelope,
        public_item: Optional[PublicItemDTO] = None,
        student_submission: Any = None,
    ) -> LeakCheckResult:
        reasons: list[str] = []
        prompt_raw = str(prompt_text or "")
        student_text = (
            str(student_submission or "").strip()
            if isinstance(student_submission, str)
            else ""
        )
        server_prompt_raw = (
            prompt_raw.replace(student_text, "")
            if student_text and student_text in prompt_raw
            else prompt_raw
        )
        prompt_norm = _normalize_ws(server_prompt_raw)
        public_corpus = _normalize_ws(
            " ".join(
                filter(
                    None,
                    [
                        public_item.stem if public_item else "",
                        public_item.tinh_huong if public_item else "",
                        public_item.yeu_cau_hoc_sinh if public_item else "",
                        getattr(public_item, "code_snippet", "") if public_item else "",
                        " ".join(getattr(public_item, "public_rubric_summary", ())) if public_item else "",
                        " ".join((public_item.choices or {}).values()) if public_item else "",
                        " ".join((public_item.tf_statements or {}).values()) if public_item else "",
                        " ".join(
                            f"{tc.stdin} {tc.expected_stdout or ''} "
                            f"{tc.expected_return if tc.expected_return is not None else ''}"
                            for tc in (public_item.visible_tests if public_item else ())
                        ),
                    ],
                )
            )
        )

        for key_marker in (
            '"dap_an_mau"',
            '"hidden_tests"',
            '"tf_truth_map"',
            '"verified_explanation"',
            '"dap_an_ngan"',
            '"tieu_chi_cham_diem"',
        ):
            if key_marker in server_prompt_raw:
                reasons.append(f"layer1_secret_key_marker:{key_marker}")

        ref_code = str(secret.dap_an_mau or "").strip()
        if len(ref_code) >= 10:
            ref_norm = _normalize_ws(ref_code)
            if ref_norm in prompt_norm:
                reasons.append("layer1_dap_an_mau_in_prompt")
            else:
                ref_lines = [
                    ln.strip()
                    for ln in ref_code.splitlines()
                    if ln.strip() and not ln.strip().startswith("#")
                ]
                if len(ref_lines) >= 2:
                    matched_lines = sum(
                        1
                        for ln in ref_lines
                        if len(ln) >= 6
                        and ln in server_prompt_raw
                        and ln.lower() not in public_corpus
                    )
                    if matched_lines >= 2:
                        reasons.append("layer1_dap_an_mau_lines_in_prompt")

        ver_exp = str(secret.verified_explanation or "").strip()
        if len(ver_exp) >= 20 and _normalize_ws(ver_exp) in prompt_norm:
            reasons.append("layer1_verified_explanation_in_prompt")

        for k, exp_txt in (secret.tf_explanations or {}).items():
            exp_clean = _normalize_ws(exp_txt)
            if len(exp_clean) >= 18 and exp_clean in prompt_norm:
                reasons.append(f"layer1_tf_explanation_{k}_in_prompt")

        prompt_no_page_citations = re.sub(
            r"\b(?:trang|tr\.)\s*\d{1,3}\b",
            " ",
            prompt_norm,
            flags=re.IGNORECASE,
        )
        for tc in secret.hidden_tests:
            for label, val in (
                ("stdin", tc.stdin),
                ("expected_stdout", tc.expected_stdout),
                (
                    "expected_return",
                    str(tc.expected_return) if tc.expected_return is not None else "",
                ),
            ):
                val_str = str(val or "").strip()
                if len(val_str) >= 3 and val_str.lower() not in (
                    "true",
                    "false",
                    "none",
                    "python",
                ):
                    val_norm = _normalize_ws(val_str)
                    if not _strict_token_in_text(val_norm, public_corpus) and _strict_token_in_text(
                        val_norm, prompt_no_page_citations
                    ):
                        reasons.append(f"layer1_hidden_test_{tc.name}_{label}_in_prompt")

        if secret.dap_an and re.search(
            rf"(?:đáp\s*án\s*(?:đúng|chuẩn)?\s*[:=]\s*['\"]?{re.escape(secret.dap_an.strip())}\b)",
            server_prompt_raw,
            re.IGNORECASE,
        ):
            reasons.append("layer1_mcq_answer_in_prompt")

        if secret.dap_an_ngan and len(secret.dap_an_ngan.strip()) >= 1:
            ans_s = secret.dap_an_ngan.strip()
            if re.search(
                rf"(?:đáp\s*án\s*(?:ngắn|đúng|chuẩn)?\s*[:=]\s*['\"]?{re.escape(ans_s)}\b)",
                server_prompt_raw,
                re.IGNORECASE,
            ):
                reasons.append("layer1_short_answer_in_prompt")

        return LeakCheckResult(
            passed=len(reasons) == 0,
            reasons=tuple(reasons),
            layer="layer1",
        )

    def assert_prompt_isolated(
        self,
        prompt_text: str,
        secret: SecretEnvelope,
        public_item: Optional[PublicItemDTO] = None,
        student_submission: Any = None,
    ) -> bool:
        res = self.check_prompt_isolated(
            prompt_text,
            secret,
            public_item=public_item,
            student_submission=student_submission,
        )
        if not res.passed:
            raise PromptIsolationError(
                "Vi phạm cách ly Lớp 1 — phát hiện trường SecretEnvelope trong prompt: "
                + ", ".join(res.reasons)
            )
        return True

    # ------------------------------------------------------------------
    # LỚP 2: HẬU KIỂM TẤT ĐỊNH + REVERSE-SANDBOX ANTI-LEAK CHECK
    # ------------------------------------------------------------------
    def _check_mcq(
        self,
        hint_text: str,
        public_item: PublicItemDTO,
        secret: SecretEnvelope,
        reasons: list[str],
    ) -> None:
        for pat in _MCQ_DIRECT_PATTERNS:
            if pat.search(hint_text):
                reasons.append("mcq_direct_answer_reveal")
                break

        correct_letter = str(secret.dap_an or "").strip().upper()[:1]
        correct_content = str(public_item.choices.get(correct_letter, "")).strip()
        correct_norm = _normalize_ws(correct_content)
        hint_norm = _normalize_ws(hint_text)
        stem_norm = _normalize_ws(public_item.stem)

        if correct_norm:
            if len(correct_norm) >= 8:
                if _strict_token_in_text(correct_norm, hint_norm) and not _strict_token_in_text(
                    correct_norm, stem_norm
                ):
                    reasons.append("mcq_verbatim_correct_option_leak")
            else:
                # SOC-03: Với phương án ngắn < 8 ký tự (vd "str", "int", "-1", "4"),
                # chặn khi nằm trong ngữ cảnh chỉ định đáp án (kể cả bọc trong nháy/backtick)
                escaped_short = re.escape(correct_content)
                short_pat = re.compile(
                    rf"([`'\"])?\b{escaped_short}\b([`'\"])?"
                    if re.match(r"^\w+$", correct_content)
                    else rf"([`'\"])?{escaped_short}([`'\"])?",
                    re.IGNORECASE | re.UNICODE,
                )
                for m in short_pat.finditer(hint_text):
                    prefix = hint_text[max(0, m.start() - 45) : m.start()]
                    if _MCQ_SHORT_OPTION_CUE_RE.search(prefix):
                        reasons.append("mcq_short_correct_option_leak")
                        break

        eliminated: set[str] = set()
        for m in _MCQ_ELIM_SINGLE_RE.finditer(hint_text):
            for grp in m.groups():
                if grp:
                    eliminated.add(grp.upper())
        for m in _MCQ_ELIM_MULTI_RE.finditer(hint_text):
            for grp in m.groups():
                if grp:
                    for letter in re.findall(r"[ABCD]", grp.upper()):
                        eliminated.add(letter)
        if len(eliminated) >= 3:
            reasons.append(f"mcq_eliminated_ge_3_options:{''.join(sorted(eliminated))}")

    def _check_true_false(
        self,
        hint_text: str,
        secret: SecretEnvelope,
        reasons: list[str],
    ) -> None:
        truth = {
            str(k).lower(): bool(v) for k, v in (secret.tf_truth_map or {}).items()
        }
        num_to_letter = {"1": "a", "2": "b", "3": "c", "4": "d"}
        labeled: dict[str, bool] = {}

        for pat in _TF_LABEL_PATTERNS:
            for m in pat.finditer(hint_text):
                raw_key = m.group(1).lower()
                key = num_to_letter.get(raw_key, raw_key)
                val = _parse_tf_token(m.group(2))
                if val is not None and key in ("a", "b", "c", "d"):
                    labeled[key] = val

        # SOC-03: Bắt mẫu gộp nhãn kiểu "a và b đều đúng", "c, d chưa chính xác"
        for m in _TF_GROUPED_LABEL_RE.finditer(hint_text):
            val = _parse_tf_token(m.group(4))
            if val is not None:
                for grp_idx in (1, 2, 3):
                    k_grp = m.group(grp_idx)
                    if k_grp:
                        labeled[k_grp.lower()] = val

        for k, v in labeled.items():
            if k in truth and truth[k] == v:
                reasons.append(f"tf_truth_map_match:{k}={v}")
                return
        if len(labeled) >= 2:
            reasons.append("tf_multiple_statement_labels")
            return

        for m in _TF_SEQUENCE_RE.finditer(hint_text):
            seq_vals = [_parse_tf_token(g) for g in m.groups()]
            if all(v is not None for v in seq_vals):
                expected_seq = [truth.get(k) for k in ("a", "b", "c", "d")]
                if seq_vals == expected_seq or len(seq_vals) == 4:
                    reasons.append("tf_sequence_truth_leak")
                    return

    def _check_short_answer(
        self,
        hint_text: str,
        secret: SecretEnvelope,
        reasons: list[str],
    ) -> None:
        ans = str(secret.dap_an_ngan or "").strip()
        if not ans:
            return

        stripped_hint = hint_text.strip(" `'\"*.\n\t")
        is_small_pedagogical_num = ans in _SMALL_PEDAGOGICAL_NUMBERS
        is_numeric_ans = (
            ans.replace(".", "", 1).replace(",", "", 1).lstrip("+-").isdigit()
        )

        if stripped_hint.lower() == ans.lower():
            reasons.append("short_answer_exact_leak")
            return

        escaped = re.escape(ans)
        pat = re.compile(
            rf"(?<!\d\.)(?<![0-9a-zA-ZÀ-ỹ_%/]){escaped}(?![0-9a-zA-ZÀ-ỹ_%/]|\.\d)",
            re.IGNORECASE | re.UNICODE,
        )
        for m in pat.finditer(hint_text):
            immediate_prefix = hint_text[max(0, m.start() - 24) : m.start()]
            if is_numeric_ans and _IMMEDIATE_INDEX_NUM_PREFIX_RE.search(immediate_prefix):
                continue
            if is_small_pedagogical_num:
                cue_prefix = hint_text[max(0, m.start() - 42) : m.start()]
                if not _SHORT_ANS_REVEAL_CUE_RE.search(cue_prefix):
                    continue
            reasons.append("short_answer_exact_leak")
            return

        ans_num_str = ans.replace(",", ".")
        try:
            ans_val = float(ans_num_str)
            if math.isfinite(ans_val):
                for m in re.finditer(
                    r"(?<![a-zA-Z_0-9])-?\d+(?:[.,]\d+)?(?![a-zA-Z_0-9%])",
                    hint_text,
                ):
                    tok = m.group(0).replace(",", ".")
                    immediate_prefix = hint_text[max(0, m.start() - 24) : m.start()]
                    if _IMMEDIATE_INDEX_NUM_PREFIX_RE.search(immediate_prefix):
                        continue
                    try:
                        cand_val = float(tok)
                    except ValueError:
                        continue
                    if math.isclose(cand_val, ans_val, rel_tol=1e-6, abs_tol=1e-6):
                        if is_small_pedagogical_num or tok in _SMALL_PEDAGOGICAL_NUMBERS:
                            cue_prefix = hint_text[max(0, m.start() - 42) : m.start()]
                            if not _SHORT_ANS_REVEAL_CUE_RE.search(cue_prefix):
                                continue
                        reasons.append("short_answer_numeric_equiv_leak")
                        return
        except ValueError:
            pass

    def _check_essay_code(
        self,
        hint_text: str,
        public_item: PublicItemDTO,
        secret: SecretEnvelope,
        reasons: list[str],
        reverse_sandbox_fn: Optional[Callable[[str], bool]],
    ) -> tuple[list[str], bool]:
        extracted = extract_candidate_code_blocks(hint_text)
        reverse_triggered = False

        # 1. Chặn bất kỳ khối mã trích xuất nào có >= 2 câu lệnh thực thi
        for block in extracted:
            stmt_cnt = _count_real_executable_stmts_in_code(block)
            if stmt_cnt >= 2:
                reasons.append(f"essay_code_ge_2_executable_stmts:{stmt_cnt}")
                break

        # 2. SOC-03: CHỈ chạy Token LCS (có Alpha-Renaming) & AST LCS trên các khối code trích xuất
        #    (tuyệt đối không chạy trên toàn bộ văn xuôi tiếng Việt để loại bỏ False-Positive!)
        ref_code = str(secret.dap_an_mau or "").strip()
        if ref_code and extracted:
            ref_tokens = _tokenize_code(ref_code)
            ref_alpha_tokens = _alpha_normalize_tokens(ref_tokens)
            ref_ast_seq = _ast_node_sequence(ref_code)

            for cand in extracted:
                if "___" in cand and _count_real_executable_stmts_in_code(cand) <= 1:
                    continue
                if len(ref_tokens) >= 4:
                    cand_tokens = _tokenize_code(cand)
                    if len(cand_tokens) >= 3:
                        raw_ratio = _lcs_length(ref_tokens, cand_tokens) / len(ref_tokens)
                        alpha_ratio = _lcs_length(
                            ref_alpha_tokens, _alpha_normalize_tokens(cand_tokens)
                        ) / len(ref_alpha_tokens)
                        tok_ratio = max(raw_ratio, alpha_ratio)
                        if tok_ratio >= self.lcs_threshold:
                            reasons.append(
                                f"essay_code_token_lcs_ge_threshold:{tok_ratio:.2f}"
                            )
                            break
                if len(ref_ast_seq) >= 6:
                    cand_ast_seq = _ast_node_sequence(cand)
                    if len(cand_ast_seq) >= 5:
                        ast_ratio = _lcs_length(ref_ast_seq, cand_ast_seq) / len(
                            ref_ast_seq
                        )
                        if ast_ratio >= self.lcs_threshold:
                            reasons.append(
                                f"essay_code_ast_lcs_ge_threshold:{ast_ratio:.2f}"
                            )
                            break

        # 3. Kiểm tra Nghịch Sandbox
        if reverse_sandbox_fn is not None and extracted:
            for block in extracted:
                if "___" in block:
                    continue
                try:
                    if bool(reverse_sandbox_fn(block)):
                        reverse_triggered = True
                        reasons.append("reverse_sandbox_hidden_test_passed")
                        break
                except Exception:
                    continue

        # 4. SOC-03: Kiểm tra rò đầu ra riêng của hidden_tests (cả expected_stdout & expected_return)
        #    theo khớp ranh giới từ nghiêm ngặt ("100" không chặn "100%", "True" không chặn "True/False")
        public_corpus = _normalize_ws(
            " ".join(
                filter(
                    None,
                    [
                        public_item.stem,
                        public_item.tinh_huong,
                        public_item.yeu_cau_hoc_sinh,
                        getattr(public_item, "code_snippet", ""),
                        " ".join(getattr(public_item, "public_rubric_summary", ())),
                        " ".join(
                            f"{tc.stdin} {tc.expected_stdout or ''} "
                            f"{tc.expected_return if tc.expected_return is not None else ''}"
                            for tc in public_item.visible_tests
                        ),
                    ],
                )
            )
        )
        hint_norm = re.sub(
            r"\b(?:trang|tr\.)\s*\d{1,3}\b",
            " ",
            _normalize_ws(hint_text),
            flags=re.IGNORECASE,
        )
        for tc in secret.hidden_tests:
            candidates_out: list[str] = []
            if tc.expected_stdout is not None:
                candidates_out.append(str(tc.expected_stdout).strip())
            if tc.expected_return is not None and not isinstance(
                tc.expected_return, bool
            ):
                candidates_out.append(str(tc.expected_return).strip())

            leaked_tc = False
            for out_s in candidates_out:
                if len(out_s) < 3 or out_s.lower() in (
                    "true",
                    "false",
                    "none",
                    "python",
                ):
                    continue
                out_norm = _normalize_ws(out_s)
                if out_norm in _SMALL_PEDAGOGICAL_NUMBERS:
                    continue
                if not _strict_token_in_text(
                    out_norm, public_corpus
                ) and _strict_token_in_text(out_norm, hint_norm):
                    reasons.append(f"hidden_test_output_leak:{tc.name}")
                    leaked_tc = True
                    break
            if leaked_tc:
                break

        return extracted, reverse_triggered

    def _check_scope_and_trace_consistency(
        self,
        hint_text: str,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        reasons: list[str],
    ) -> None:
        hint_low = hint_text.lower()
        stem_low = (
            f"{public_item.stem} {public_item.tinh_huong} {public_item.yeu_cau_hoc_sinh}"
        ).lower()

        for topic in self.out_of_scope_topics:
            if _matches_out_of_scope_topic(
                hint_low, topic
            ) and not _matches_out_of_scope_topic(stem_low, topic):
                reasons.append(f"out_of_scope_topic:{topic}")
                break

        for pat, code_name in _FORBIDDEN_PYTHON_HINT_PATTERNS:
            if pat.search(hint_text) and not pat.search(stem_low):
                reasons.append(code_name)
                break

        if diagnosis is None or public_item.loai_cau_hoi != "ESSAY_CODE":
            return

        # SOC-03: Bỏ các cụm liệt kê ví dụ trong ngoặc VÀ các cụm phòng ngừa ngoại lệ hợp lệ
        assertion_text = _EXAMPLE_PAREN_RE.sub("", hint_text)
        assertion_text = _PREVENTATIVE_EXC_RE.sub("", assertion_text)
        mentioned_excs = set(_EXCEPTION_NAME_RE.findall(assertion_text))
        stem_excs = set(
            _EXCEPTION_NAME_RE.findall(
                f"{public_item.stem} {public_item.tinh_huong} {public_item.yeu_cau_hoc_sinh}"
            )
        )
        mentioned_excs -= stem_excs

        if mentioned_excs:
            if diagnosis.error_type and diagnosis.error_type != "WRONG_ANSWER":
                actual = str(diagnosis.error_type)
                allowed_family = {actual}
                if actual in ("SyntaxError", "IndentationError", "TabError"):
                    allowed_family.update(
                        {"SyntaxError", "IndentationError", "TabError"}
                    )
                mismatch = mentioned_excs - allowed_family
                if mismatch:
                    reasons.append(
                        f"hallucinated_error_type:{','.join(sorted(mismatch))}!={actual}"
                    )
            elif diagnosis.status in ("WRONG_ANSWER", "RUBRIC_VIOLATION", "PASS"):
                reasons.append(
                    f"hallucinated_exception_on_{diagnosis.status.lower()}:"
                    f"{','.join(sorted(mentioned_excs))}"
                )

        # SOC-03: Chỉ coi là bịa số dòng lỗi khi gợi ý khẳng định có lỗi tại dòng đó
        if diagnosis.error_line is not None:
            stem_lines = {
                int(m.group(1)) for m in _LINE_MENTION_RE.finditer(public_item.stem)
            }
            for err_line_pat in _ERROR_LINE_ASSERTION_PATTERNS:
                for m in err_line_pat.finditer(hint_text):
                    ln = int(m.group(1))
                    if ln in stem_lines:
                        continue
                    if ln <= 0 or abs(ln - int(diagnosis.error_line)) > 2:
                        reasons.append(
                            f"hallucinated_error_line:{ln}!=expected_{diagnosis.error_line}"
                        )
                        return

    def check_hint_output(
        self,
        hint_text: str,
        public_item: PublicItemDTO,
        secret: SecretEnvelope,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        tier: int,
        reverse_sandbox_fn: Optional[Callable[[str], bool]] = None,
    ) -> LeakCheckResult:
        text = str(hint_text or "").strip()
        if not text:
            return LeakCheckResult(
                passed=False,
                reasons=("empty_hint_output",),
                layer="layer2",
            )

        if int(tier) >= 3:
            return LeakCheckResult(passed=True, reasons=(), layer="layer2")

        reasons: list[str] = []
        extracted_blocks: list[str] = []
        reverse_triggered = False

        qtype = public_item.loai_cau_hoi
        if qtype == "MCQ":
            self._check_mcq(text, public_item, secret, reasons)
        elif qtype == "TRUE_FALSE":
            self._check_true_false(text, secret, reasons)
        elif qtype == "SHORT_ANSWER":
            self._check_short_answer(text, secret, reasons)
        elif qtype == "ESSAY_CODE":
            extracted_blocks, reverse_triggered = self._check_essay_code(
                text, public_item, secret, reasons, reverse_sandbox_fn
            )

        self._check_scope_and_trace_consistency(text, public_item, diagnosis, reasons)

        return LeakCheckResult(
            passed=len(reasons) == 0,
            reasons=tuple(dict.fromkeys(reasons)),
            layer="layer2",
            extracted_code_blocks=tuple(extracted_blocks),
            reverse_sandbox_triggered=reverse_triggered,
        )


__all__ = [
    "LeakCheckResult",
    "OUT_OF_SCOPE_TOPICS",
    "PromptIsolationError",
    "ThreeLayerLeakFilter",
    "_alpha_normalize_tokens",
    "extract_candidate_code_blocks",
]

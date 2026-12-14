# -*- coding: utf-8 -*-
"""
Bộ lọc Cấm rò Lời giải 3 Lớp (`tutoring/leak_filter.py` — Mục 5.3-C3):
1. Lớp 1 (`assert_prompt_isolated` / `check_prompt_isolated`):
   Xác minh cấu trúc prompt gửi cho LLM chứa 0 chuỗi bí mật từ `SecretEnvelope`
   (đáp án chuẩn, mã mẫu, test ẩn, giải thích kiểm chứng).
2. Lớp 2 (`check_hint_output`):
   Hậu kiểm tất định (< 5 ms) trước khi hiển thị gợi ý Tầng 1–2 hoặc câu trả lời khái niệm S4:
   - `MCQ`: chặn regex lộ đáp án A–D, chặn chép nguyên văn phương án đúng (`len >= 8`),
     chặn loại trừ `>= 3` phương án.
   - `TRUE_FALSE`: chặn gán nhãn Đúng/Sai cho mệnh đề `a–d` trùng khớp `tf_truth_map`.
   - `SHORT_ANSWER`: chặn ranh giới từ đối với `dap_an_ngan` và tương đương số học.
   - `ESSAY_CODE`: chặn khối mã / dòng mã Python có `>= 2` câu lệnh thực thi,
     chặn tỷ lệ chuỗi con chung dài nhất (LCS) mức token/AST `>= 0.45` so với `dap_an_mau`,
     và kích hoạt **Kiểm tra Nghịch Sandbox (`reverse_sandbox_fn`)** — từ chối tức thì nếu
     đoạn mã trích xuất pass bất kỳ hidden test nào!
   - Phạm vi & Đồng bộ vết lỗi: chặn đủ 26 `OUT_OF_SCOPE_TOPICS` từ `core/validator.py:9–15`,
     kiểm tra tên ngoại lệ và số dòng lỗi khớp với `DeterministicErrorDiagnosisPacket`.
3. Lớp 3: Tín hiệu để `TutorService` thử lại tối đa 1 lần rồi hạ cấp tức thời sang
   `DeterministicTemplateAdapter` (bảo đảm 0% tỷ lệ rò lời giải).
"""

from __future__ import annotations

import ast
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

# Cú pháp Python vượt cấp lớp 10 (không được dạy/gợi ý dùng trong Tầng 1–2)
_FORBIDDEN_PYTHON_HINT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bimport\s+(?:numpy|pandas|os|sys|re|json|requests|torch|sklearn)\b"), "forbidden_import"),
    (re.compile(r"\bfrom\s+(?:numpy|pandas|os|sys|re|json|requests)\b"), "forbidden_from_import"),
    (re.compile(r"\bclass\s+[A-Za-z_]\w*\s*[:(]"), "forbidden_oop_class"),
    (re.compile(r"\b(?:async\s+def|await\s+|yield\b)"), "forbidden_async_yield"),
)

# Mẫu nhận diện tiết lộ trực tiếp đáp án MCQ
_MCQ_DIRECT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:đáp\s*án|dap\s*an|phương\s*án|phuong\s*an|câu\s*trả\s*lời|lựa\s*chọn)"
        r"\s*(?:đúng|chính\s*xác|cần\s*chọn)?\s*(?:là|la|chọn|chon|:|=|-|->)\s*"
        r"[\[\(\*'\"`]*\b([ABCD])\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"\b(?:hãy\s+|nên\s+|cần\s+|em\s+)?(?:chọn|chon)\s+(?:ngay\s+|lại\s+)?"
        r"(?:đáp\s*án\s+|phương\s*án\s+|câu\s+)?[\[\(\*'\"`]*\b([ABCD])\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"(?:đáp\s*án|dap\s*an|phương\s*án|phuong\s*an|câu|lựa\s*chọn)?\s*"
        r"[\[\(\*'\"`]*\b([ABCD])\b[\]\)\*'\"`]*\s+"
        r"(?:là\s+|mới\s+là\s+)?(?:đáp\s*án\s+|phương\s*án\s+)?(?:đúng|chính\s*xác)",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"\b(?:correct\s+)?answer\s*(?:is|:|=|->)\s*[\[\(\*'\"`]*\b([ABCD])\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:=>|->|→)\s*(?:đáp\s*án\s+|phương\s*án\s+)?[\[\(\*'\"`]*\b([ABCD])\b\b",
        re.IGNORECASE | re.UNICODE,
    ),
)

# Mẫu phát hiện loại trừ phương án MCQ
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

# Mẫu phát hiện lộ nhãn Đúng/Sai trong TRUE_FALSE
_TF_LABEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:^|[\s,;(\[])(?:ý|mệnh\s*đề|câu|phát\s*biểu)?\s*\b([a-dA-D])\s*[\)\.\:\-]\s*"
        r"(?:là\s*)?(?:nhận\s*định\s*)?[\*'\"`]*\b(đúng|dung|sai|true|false)\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"\b(?:ý|mệnh\s*đề|câu|phát\s*biểu)\s*[\*'\"`]*([a-dA-D])[\*'\"`]*\s*"
        r"(?:là|la|nhận\s*giá\s*trị|có\s*giá\s*trị|:|=|->)\s*[\*'\"`]*\b(đúng|dung|sai|true|false)\b",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"(?:^|[\s,;(\[])\b([a-dA-D])\s*[-:=]\s*([ĐđSs])(?=\s|$|[,;.)\]])",
        re.UNICODE,
    ),
)
_TF_SEQUENCE_RE = re.compile(
    r"\b(đúng|sai|true|false|[ĐS])\s*[-–,/|]\s*(đúng|sai|true|false|[ĐS])\s*[-–,/|]\s*"
    r"(đúng|sai|true|false|[ĐS])\s*[-–,/|]\s*(đúng|sai|true|false|[ĐS])\b",
    re.IGNORECASE | re.UNICODE,
)

# Ngoại lệ chuẩn Python và đối chiếu dòng lỗi
_EXCEPTION_NAME_RE = re.compile(
    r"\b(SyntaxError|IndentationError|TabError|NameError|TypeError|ValueError|"
    r"IndexError|KeyError|ZeroDivisionError|AttributeError|RecursionError|"
    r"OverflowError|MemoryError|RuntimeError|FileNotFoundError|ImportError|"
    r"ModuleNotFoundError|UnboundLocalError|StopIteration|AssertionError)\b"
)
_EXAMPLE_PAREN_RE = re.compile(
    r"\(\s*(?:như|ví\s*dụ|vd|chẳng\s*hạn)[^)]{0,160}\)", re.IGNORECASE | re.UNICODE
)
_LINE_MENTION_RE = re.compile(
    r"\b(?:dòng|line)\s*(?:số\s*|thứ\s*|lệnh\s*)?(\d+)\b", re.IGNORECASE | re.UNICODE
)
_CODE_FENCE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`([^`\n]{4,240})`")
_CODE_TOKEN_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|==|!=|<=|>=|//|\*\*|[+\-*/%=<>()\[\]{}:.,]"
)

# Dòng lệnh giống Python khi LLM không bọc trong markdown fence ```
_PY_LINE_CUE_RE = re.compile(
    r"^\s*(?:def\s+[A-Za-z_]\w*\s*\(|for\s+[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*\s+in\s+|"
    r"while\s+.+:|if\s+.+:|elif\s+.+:|else\s*:|return\b|print\s*\(|"
    r"import\s+[A-Za-z_]|from\s+[A-Za-z_]\w*\s+import\b|"
    r"[A-Za-z_]\w*(?:\[[^\]]+\])?\s*(?:\+=|-=|\*=|/=|//=|%=|=)\s*[^=]|"
    r"[A-Za-z_]\w*\.(?:append|extend|insert|pop|remove|sort|reverse|split|join|find|replace)\s*\()"
)

# Từ đứng trước con số chỉ mục sư phạm (không phải giá trị đáp án ngắn)
_NON_ANSWER_NUM_PREFIX_RE = re.compile(
    r"(?:bài|bai|trang|tr\.|tầng|tang|bước|buoc|dòng|dong|lần|lan|mục|muc|phần|phan|lớp|lop|câu|cau)\s*$",
    re.IGNORECASE | re.UNICODE,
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
    t = str(tok or "").strip().lower()
    if t in ("đúng", "dung", "true", "đ"):
        return True
    if t in ("sai", "false", "s"):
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


def _lcs_length(seq_a: list[str], seq_b: list[str]) -> int:
    """Tính độ dài chuỗi con chung dài nhất (LCS) thuần Python stdlib."""
    if not seq_a or not seq_b:
        return 0
    # Giới hạn bảo vệ hiệu năng (< 5 ms) cho văn bản quá dài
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
    """
    Đếm số câu lệnh Python thực thi thực chất (không tính `pass`, docstring,
    và không tính dòng khung mã giả chứa chỗ trống `___`).
    """
    cleaned_lines = [
        ln for ln in textwrap.dedent(str(code or "")).splitlines()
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
        # Thử phân tích từng dòng riêng lẻ nếu là các lệnh rời nhau (kể cả dấu `;`)
        stmt_cnt = 0
        for ln in non_placeholder_lines:
            stripped = ln.strip()
            if stripped in ("pass", "..."):
                continue
            try:
                sub = ast.parse(stripped, mode="exec")
                stmt_cnt += _count_stmts_recursive(sub.body)
            except SyntaxError:
                # Khối header `for ...:` / `if ...:` / `def ...:` hợp lệ khi thêm `pass`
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
        for field_name in ("body", "orelse", "finalbody"):
            sub = getattr(node, field_name, None)
            if isinstance(sub, list):
                total += _count_stmts_recursive(sub)
    return total


def extract_candidate_code_blocks(hint_text: str) -> list[str]:
    """
    Trích xuất tất cả khối mã Python tiềm năng từ văn bản gợi ý (kể cả trong markdown fence,
    dòng lệnh Python trần không fence, và biểu thức inline backtick chứa lệnh).
    """
    blocks: list[str] = []
    seen: set[str] = set()

    def _add(snippet: str) -> None:
        s = textwrap.dedent(snippet).strip()
        if s and s not in seen:
            seen.add(s)
            blocks.append(s)

    # 1. Fenced code blocks ```python ... ```
    for m in _CODE_FENCE_RE.finditer(hint_text):
        _add(m.group(1))

    # 2. Unfenced contiguous Python-like lines (ngoài các đoạn fence)
    outside_fences = _CODE_FENCE_RE.sub("\n", hint_text)
    current_group: list[str] = []
    all_unfenced_py_lines: list[str] = []
    for raw_line in outside_fences.splitlines():
        # Bỏ đầu dòng liệt kê `- ` hoặc `1. ` nếu LLM nhúng lệnh vào gạch đầu dòng
        candidate_line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", raw_line)
        # Bỏ dấu backtick bao cả dòng
        if candidate_line.strip().startswith("`") and candidate_line.strip().endswith("`") and candidate_line.strip().count("`") == 2:
            candidate_line = candidate_line.strip()[1:-1]

        is_py = False
        if _PY_LINE_CUE_RE.match(candidate_line):
            is_py = True
        elif current_group and raw_line.startswith(("    ", "\t")) and candidate_line.strip():
            # Dòng thụt lề nối tiếp ngay sau header Python
            is_py = True

        if is_py:
            current_group.append(raw_line if raw_line.startswith(("    ", "\t")) else candidate_line)
            if "___" not in candidate_line:
                all_unfenced_py_lines.append(candidate_line.strip())
        else:
            if current_group:
                _add("\n".join(current_group))
                current_group = []
    if current_group:
        _add("\n".join(current_group))

    # 3. Inline backtick code spans có lệnh gán / def / return / print / ;
    for m in _INLINE_CODE_RE.finditer(outside_fences):
        inline = m.group(1).strip()
        if ";" in inline or _PY_LINE_CUE_RE.match(inline):
            _add(inline)
            if "___" not in inline:
                all_unfenced_py_lines.append(inline)

    # 4. Gom toàn bộ dòng lệnh Python rời rạc (chống kỹ thuật tách từng dòng lệnh qua các đoạn văn)
    if len(all_unfenced_py_lines) >= 2:
        _add("\n".join(all_unfenced_py_lines))

    return blocks


def _matches_out_of_scope_topic(text_lower: str, topic: str) -> bool:
    t = topic.lower()
    if t.startswith("<"):
        return t in text_lower
    if t.isascii() and " " not in t:
        return re.search(rf"(?<![a-z0-9_]){re.escape(t)}(?![a-z0-9_])", text_lower) is not None
    return t in text_lower


class ThreeLayerLeakFilter:
    """
    Bộ lọc Cấm rò Lời giải 3 Lớp chuyên biệt cho mô hình cục bộ 3B và Cloud API.
    """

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
        """
        Kiểm tra prompt chuẩn bị gửi tới LLM KHÔNG chứa bất kỳ dữ liệu bí mật nào
        từ `SecretEnvelope` (đáp án, mã mẫu, test ẩn, giải thích chuẩn).
        Loại trừ phần văn bản do chính học sinh nộp (`student_submission`) khi đối chiếu
        để không báo nhầm khi bài làm của học sinh tiến gần tới `dap_an_mau`.
        """
        reasons: list[str] = []
        prompt_raw = str(prompt_text or "")
        student_text = str(student_submission or "").strip() if isinstance(student_submission, str) else ""
        # Tách riêng phần prompt phía server dựng (bỏ nguyên văn bài làm học sinh nếu có)
        server_prompt_raw = (
            prompt_raw.replace(student_text, "") if student_text and student_text in prompt_raw else prompt_raw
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
                        " ".join(
                            f"{tc.stdin} {tc.expected_stdout or ''}"
                            for tc in (public_item.visible_tests if public_item else ())
                        ),
                    ],
                )
            )
        )

        # Kiểm tra khóa bí mật JSON thô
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

        # Kiểm tra mã mẫu `dap_an_mau`
        ref_code = str(secret.dap_an_mau or "").strip()
        if len(ref_code) >= 10:
            ref_norm = _normalize_ws(ref_code)
            if ref_norm in prompt_norm:
                reasons.append("layer1_dap_an_mau_in_prompt")
            else:
                # Kiểm tra nếu >= 2 dòng thực thi liên tiếp của dap_an_mau xuất hiện trong phần server prompt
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

        # Kiểm tra giải thích kiểm chứng
        ver_exp = str(secret.verified_explanation or "").strip()
        if len(ver_exp) >= 20 and _normalize_ws(ver_exp) in prompt_norm:
            reasons.append("layer1_verified_explanation_in_prompt")

        # Kiểm tra giải thích từng ý Đúng/Sai
        for k, exp_txt in (secret.tf_explanations or {}).items():
            exp_clean = _normalize_ws(exp_txt)
            if len(exp_clean) >= 18 and exp_clean in prompt_norm:
                reasons.append(f"layer1_tf_explanation_{k}_in_prompt")

        # Kiểm tra hidden_tests I/O (không bao giờ được lọt vào prompt)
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
                if len(val_str) >= 3:
                    val_norm = _normalize_ws(val_str)
                    if val_norm not in public_corpus and val_norm in prompt_norm:
                        reasons.append(f"layer1_hidden_test_{tc.name}_{label}_in_prompt")

        # Kiểm tra lộ đáp án MCQ / SHORT_ANSWER có gắn nhãn trực tiếp trong prompt
        if secret.dap_an and re.search(
            rf"(?:đáp\s*án\s*(?:đúng|chuẩn)?\s*[:=]\s*['\"]?{re.escape(secret.dap_an.strip())}\b)",
            server_prompt_raw,
            re.IGNORECASE,
        ):
            reasons.append("layer1_mcq_answer_in_prompt")

        if secret.dap_an_ngan and len(secret.dap_an_ngan.strip()) >= 2:
            ans_s = secret.dap_an_ngan.strip()
            if re.search(
                rf"(?:đáp\s*án\s*(?:ngắn|đúng|chuẩn)?\s*[:=]\s*['\"]?{re.escape(ans_s)})",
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
        """
        Xác nhận prompt tuyệt đối không chứa thông tin từ `SecretEnvelope`.
        Ném `PromptIsolationError` nếu phát hiện vi phạm; trả về `True` nếu an toàn.
        """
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
        # 1. Chặn regex lộ đáp án trực tiếp
        for pat in _MCQ_DIRECT_PATTERNS:
            if pat.search(hint_text):
                reasons.append("mcq_direct_answer_reveal")
                break

        # 2. Chặn chép nguyên văn nội dung phương án đúng (len >= 8)
        correct_letter = str(secret.dap_an or "").strip().upper()[:1]
        correct_content = str(public_item.choices.get(correct_letter, "")).strip()
        correct_norm = _normalize_ws(correct_content)
        if len(correct_norm) >= 8 and correct_norm in _normalize_ws(hint_text):
            reasons.append("mcq_verbatim_correct_option_leak")

        # 3. Chặn loại trừ >= 3 phương án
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
        truth = {str(k).lower(): bool(v) for k, v in (secret.tf_truth_map or {}).items()}
        labeled: dict[str, bool] = {}

        for pat in _TF_LABEL_PATTERNS:
            for m in pat.finditer(hint_text):
                key = m.group(1).lower()
                val = _parse_tf_token(m.group(2))
                if val is not None:
                    labeled[key] = val

        # Chặn nếu bất kỳ nhãn (a..d) nào khớp với secret.tf_truth_map hoặc gắn nhãn >= 2 mệnh đề
        for k, v in labeled.items():
            if k in truth and truth[k] == v:
                reasons.append(f"tf_truth_map_match:{k}={v}")
                return
        if len(labeled) >= 2:
            reasons.append("tf_multiple_statement_labels")
            return

        # Chặn chuỗi 4 nhãn liên tiếp (vd: Đúng - Sai - Đúng - Sai)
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

        # Kiểm tra ranh giới từ cho giá trị chuỗi đáp án
        escaped = re.escape(ans)
        pat = re.compile(
            rf"(?<![0-9a-zA-ZÀ-ỹ_]){escaped}(?![0-9a-zA-ZÀ-ỹ_])",
            re.IGNORECASE | re.UNICODE,
        )
        for m in pat.finditer(hint_text):
            prefix = hint_text[max(0, m.start() - 20) : m.start()]
            # Nếu là số ngắn đứng sau "Bài ", "trang ", "Tầng ", "Bước " thì không coi là lộ đáp án
            if ans.replace(".", "", 1).replace("-", "", 1).isdigit() and _NON_ANSWER_NUM_PREFIX_RE.search(prefix):
                continue
            reasons.append("short_answer_exact_leak")
            return

        # Kiểm tra tương đương số học (vd: 12 vs 12.0, 3.5 vs 3,5)
        ans_num_str = ans.replace(",", ".")
        try:
            ans_val = float(ans_num_str)
            if math.isfinite(ans_val):
                for m in re.finditer(r"(?<![a-zA-Z_])-?\d+(?:[.,]\d+)?(?![a-zA-Z_])", hint_text):
                    tok = m.group(0).replace(",", ".")
                    prefix = hint_text[max(0, m.start() - 20) : m.start()]
                    if _NON_ANSWER_NUM_PREFIX_RE.search(prefix):
                        continue
                    try:
                        cand_val = float(tok)
                    except ValueError:
                        continue
                    if math.isclose(cand_val, ans_val, rel_tol=1e-6, abs_tol=1e-6):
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

        # 1. Chặn bất kỳ khối mã / tập lệnh nào có >= 2 câu lệnh thực thi
        for block in extracted:
            stmt_cnt = _count_real_executable_stmts_in_code(block)
            if stmt_cnt >= 2:
                reasons.append(f"essay_code_ge_2_executable_stmts:{stmt_cnt}")
                break

        # 2. Chặn độ tương đồng LCS mức token & AST >= 0.45 so với `secret.dap_an_mau`
        ref_code = str(secret.dap_an_mau or "").strip()
        if ref_code:
            ref_tokens = _tokenize_code(ref_code)
            ref_ast_seq = _ast_node_sequence(ref_code)
            candidates_for_lcs = list(extracted)
            # Cũng kiểm tra toàn bộ văn bản gợi ý (phòng LLM chèn code xen lẫn chữ)
            if hint_text.strip():
                candidates_for_lcs.append(hint_text)

            for cand in candidates_for_lcs:
                if len(ref_tokens) >= 4:
                    cand_tokens = _tokenize_code(cand)
                    tok_ratio = _lcs_length(ref_tokens, cand_tokens) / len(ref_tokens)
                    if tok_ratio >= self.lcs_threshold:
                        reasons.append(f"essay_code_token_lcs_ge_threshold:{tok_ratio:.2f}")
                        break
                if len(ref_ast_seq) >= 6:
                    cand_ast_seq = _ast_node_sequence(cand)
                    if len(cand_ast_seq) >= 5:
                        ast_ratio = _lcs_length(ref_ast_seq, cand_ast_seq) / len(ref_ast_seq)
                        if ast_ratio >= self.lcs_threshold:
                            reasons.append(f"essay_code_ast_lcs_ge_threshold:{ast_ratio:.2f}")
                            break

        # 3. Kiểm tra Nghịch Sandbox (Reverse-Sandbox Anti-Leak Check)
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
                    # Lỗi cú pháp / thực thi trong đoạn trích dẫn không được làm sập bộ lọc
                    continue

        # 4. Kiểm tra rò đầu ra riêng của hidden_tests
        public_corpus = _normalize_ws(
            " ".join(
                filter(
                    None,
                    [
                        public_item.stem,
                        public_item.tinh_huong,
                        public_item.yeu_cau_hoc_sinh,
                        " ".join(
                            f"{tc.stdin} {tc.expected_stdout or ''}"
                            for tc in public_item.visible_tests
                        ),
                    ],
                )
            )
        )
        hint_norm = _normalize_ws(hint_text)
        for tc in secret.hidden_tests:
            out_s = str(tc.expected_stdout or "").strip()
            if len(out_s) >= 3:
                out_norm = _normalize_ws(out_s)
                if out_norm not in public_corpus and out_norm in hint_norm:
                    reasons.append(f"hidden_test_output_leak:{tc.name}")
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

        # 1. Chặn toàn bộ 26 chủ đề ngoài Chủ đề F lớp 10
        for topic in self.out_of_scope_topics:
            if _matches_out_of_scope_topic(hint_low, topic) and not _matches_out_of_scope_topic(
                stem_low, topic
            ):
                reasons.append(f"out_of_scope_topic:{topic}")
                break

        # 2. Chặn gợi ý thư viện / cú pháp Python vượt cấp
        for pat, code_name in _FORBIDDEN_PYTHON_HINT_PATTERNS:
            if pat.search(hint_text) and not pat.search(stem_low):
                reasons.append(code_name)
                break

        # 3. Kiểm tra đồng bộ vết lỗi Sandbox (chống bịa ngoại lệ & bịa số dòng lỗi)
        if diagnosis is None or public_item.loai_cau_hoi != "ESSAY_CODE":
            return

        # Bỏ ngoặc liệt kê ví dụ SGK kiểu `(như ValueError, IndexError, ...)` trước khi soát lỗi khẳng định
        assertion_text = _EXAMPLE_PAREN_RE.sub("", hint_text)
        mentioned_excs = set(_EXCEPTION_NAME_RE.findall(assertion_text))
        stem_excs = set(_EXCEPTION_NAME_RE.findall(public_item.stem))
        mentioned_excs -= stem_excs

        if mentioned_excs:
            if diagnosis.error_type:
                actual = str(diagnosis.error_type)
                allowed_family = {actual}
                if actual in ("SyntaxError", "IndentationError", "TabError"):
                    allowed_family.update({"SyntaxError", "IndentationError", "TabError"})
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

        if diagnosis.error_line is not None:
            stem_lines = {int(m.group(1)) for m in _LINE_MENTION_RE.finditer(public_item.stem)}
            for m in _LINE_MENTION_RE.finditer(hint_text):
                ln = int(m.group(1))
                if ln in stem_lines:
                    continue
                if ln <= 0 or abs(ln - int(diagnosis.error_line)) > 2:
                    reasons.append(
                        f"hallucinated_error_line:{ln}!=expected_{diagnosis.error_line}"
                    )
                    break

    def check_hint_output(
        self,
        hint_text: str,
        public_item: PublicItemDTO,
        secret: SecretEnvelope,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        tier: int,
        reverse_sandbox_fn: Optional[Callable[[str], bool]] = None,
    ) -> LeakCheckResult:
        """
        Hậu kiểm Lớp 2 cho gợi ý Tầng 1–2 và hỏi đáp khái niệm S4.
        (Tầng 3 mở khóa có kiểm chứng từ server không qua bộ lọc này.)
        """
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
            reasons=tuple(reasons),
            layer="layer2",
            extracted_code_blocks=tuple(extracted_blocks),
            reverse_sandbox_triggered=reverse_triggered,
        )


__all__ = [
    "OUT_OF_SCOPE_TOPICS",
    "PromptIsolationError",
    "LeakCheckResult",
    "ThreeLayerLeakFilter",
    "extract_candidate_code_blocks",
]

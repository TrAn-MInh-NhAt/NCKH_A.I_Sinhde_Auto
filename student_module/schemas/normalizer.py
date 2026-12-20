# -*- coding: utf-8 -*-
"""
SchemaNormalizer: Chuẩn hóa dữ liệu câu hỏi v3.0.0 & exam_importer.py,
vá triệt để 4 lỗi dữ liệu thực tế (Mục 5.2-B1) và bảo vệ biên chống rò lời giải V3.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from student_module.config import (
    VALID_DIFFICULTIES,
    VALID_LESSONS,
    VALID_NLC_CODES,
    VALID_QUESTION_TYPES,
    default_repo_root,
)
from student_module.schemas.models import (
    CanonicalQuestion,
    PublicItemDTO,
    SecretEnvelope,
    TestCase,
)

logger = logging.getLogger(__name__)

# Fallback nội bộ trùng khớp 100% từng ký tự với `data/ma_tran_de.json:84-134` (ARCH-05 / NCKH-02)
_FALLBACK_NLC_LABELS: dict[str, str] = {
    "CC1": "CC1 — Biết được các cấu trúc dữ liệu cơ bản",
    "CC2": "CC2 — Biết các thuật toán sắp xếp và tìm kiếm cơ bản",
    "CC4": "CC4 — Viết được chương trình",
    "CS1": "CS1 — Hiểu và vận dụng được các phương pháp làm mịn dần, thiết kế mô đun trong lập trình",
    "CS2": "CS2 — Xác định được cấu trúc dữ liệu thích hợp để biểu diễn thông tin, lựa chọn và xây dựng được thuật toán hiệu quả để giải quyết vấn đề",
    "CS3": "CS3 — Sử dụng được ngôn ngữ lập trình bậc cao, qua đó phát triển tư duy điều khiển và tự động hoá",
}


def load_nlc_labels(ma_tran_path: Optional[Path | str] = None) -> dict[str, str]:
    """
    Đọc động nhãn 6 chỉ báo năng lực `NLc` trực tiếp từ `data/ma_tran_de.json` (`ARCH-05`, `NCKH-02`).
    Tách khỏi `streamlit_views.py` để tầng FastAPI Bridge sử dụng không phụ thuộc `streamlit`.
    """
    path = (
        Path(ma_tran_path)
        if ma_tran_path is not None
        else (default_repo_root() / "data" / "ma_tran_de.json")
    )
    if not path.is_file():
        return dict(_FALLBACK_NLC_LABELS)
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        chi_bao = data.get("chi_bao_nang_luc_NLc", {}).get("chi_bao", {})
        if not isinstance(chi_bao, Mapping) or not chi_bao:
            return dict(_FALLBACK_NLC_LABELS)
        labels: dict[str, str] = {}
        for code, info in chi_bao.items():
            if not isinstance(info, Mapping):
                continue
            code_str = str(code).strip().upper()
            desc = str(info.get("bieu_hien_chuan") or "").strip()
            if code_str and desc:
                labels[code_str] = f"{code_str} — {desc}"
        return labels if labels else dict(_FALLBACK_NLC_LABELS)
    except Exception:
        return dict(_FALLBACK_NLC_LABELS)


def clean_sgk_ocr_artifacts(text: str) -> str:
    """
    Khử nhiễu ký tự Glyph-ID còn sót trên sơ đồ khối & bảng phép so sánh SGK Tin học 10 KNTT
    (đặc biệt trang 102 Bài 19: `6DL` -> `Sai` do dịch GID -29, `BÀI19` -> `BÀI 19`, `nhỏ hơn ! lớn hơn`).
    """
    s = str(text or "")
    if not s:
        return ""
    s = re.sub(r"\b6DL\b", "Sai", s)
    s = re.sub(r"\bBÀI(\d{1,2})\b", r"BÀI \1", s)
    s = re.sub(
        r"nhỏ hơn\s*!\s*lớn hơn",
        "< (nhỏ hơn), > (lớn hơn), == (bằng nhau), <= (nhỏ hơn hoặc bằng), >= (nhỏ hơn hoặc bằng), != (khác nhau)",
        s,
        flags=re.IGNORECASE,
    )
    return s

_VALID_LESSON_SET = frozenset(VALID_LESSONS)
_VALID_NLC_SET = frozenset(VALID_NLC_CODES)
_VALID_TYPE_SET = frozenset(VALID_QUESTION_TYPES)

# Biểu thức giữ lại chú thích điểm số như (0.3đ), (0.25 điểm)
_SCORE_PAREN_RE = re.compile(
    r"^\s*\d+(?:[.,]\d+)?\s*(?:đ|điểm|diem|pts?)\s*$", re.IGNORECASE
)
# Mọi cụm ngoặc đơn KHÔNG dính sát sau tên hàm/biến (như len(ds) vẫn được giữ)
_STANDALONE_PAREN_RE = re.compile(r"(?<!\w)\(([^()]*)\)")
# Chuỗi token chữ/số tiếng Việt + định danh Python cho cosine similarity
_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ_]+", re.UNICODE)
# Gán biến dạng `ten_bien = gia_tri`
_ASSIGN_RE = re.compile(
    r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(\[[^\]]*\]|'[^']*'|\"[^\"]*\"|-?\d+(?:\.\d+)?|True|False)"
)
_NUMBER_RE = re.compile(r"(?<![a-zA-Z_])-?\d+(?:\.\d+)?(?![a-zA-Z_])")
_QUOTED_STR_RE = re.compile(r"'([^'\n]{1,80})'|\"([^\"\n]{1,80})\"")

# Tên biến tích lũy phổ biến không phải dữ liệu đầu vào trong blueprint legacy v3.0.0
_ACCUMULATOR_VAR_NAMES = frozenset(
    {
        "dem",
        "tong",
        "kq",
        "ket_qua",
        "tich",
        "max_val",
        "min_val",
        "dao",
        "tang_dan",
        "so_lan",
        "chan",
        "le",
        "res",
        "result",
        "count",
        "total",
        "ans",
        "tb",
        "tien",
        "thang_da_gui",
        "tong_uoc",
    }
)


def normalize_lesson(bai_hoc: str) -> str:
    """
    Chuẩn hóa tên bài học về dạng khóa cứng 'Bài 16' .. 'Bài 32' (Chủ đề F).
    Từ chối mọi bài ngoài phạm vi 16..32 bằng ValueError.
    """
    raw = str(bai_hoc or "").strip()
    if not raw:
        raise ValueError(
            "Thiếu tên bài học. Hệ thống khóa chặt phạm vi Chủ đề F (Bài 16 - Bài 32)."
        )

    match = re.search(r"(?:bài|bai)\s*(\d+)", raw, re.IGNORECASE)
    if not match:
        match = re.search(r"\b(\d+)\b", raw)
    if not match:
        raise ValueError(
            f"Bài học '{bai_hoc}' không hợp lệ. Chỉ cho phép phạm vi Chủ đề F (Bài 16 - Bài 32)."
        )

    lesson_num = int(match.group(1))
    canonical = f"Bài {lesson_num}"
    if canonical not in _VALID_LESSON_SET:
        raise ValueError(
            f"'{canonical}' nằm ngoài phạm vi Chủ đề F Tin học 10 (chỉ cho phép Bài 16 - Bài 32)."
        )
    return canonical


def normalize_question_type(loai: str) -> str:
    """Chuẩn hóa loại câu hỏi về 1 trong 4 dạng chuẩn 2025–2026."""
    cleaned = str(loai or "").strip().upper()
    aliases = {
        "TRAC_NGHIEM": "MCQ",
        "MULTIPLE_CHOICE": "MCQ",
        "DUNG_SAI": "TRUE_FALSE",
        "TF": "TRUE_FALSE",
        "TRA_LOI_NGAN": "SHORT_ANSWER",
        "SA": "SHORT_ANSWER",
        "TU_LUAN": "ESSAY_CODE",
        "CODE": "ESSAY_CODE",
        "ESSAY": "ESSAY_CODE",
    }
    cleaned = aliases.get(cleaned, cleaned)
    if cleaned not in _VALID_TYPE_SET:
        raise ValueError(
            f"Loại câu hỏi '{loai}' không hợp lệ. Chỉ hỗ trợ: {', '.join(VALID_QUESTION_TYPES)}."
        )
    return cleaned


def normalize_difficulty(muc_do: str, loai_cau_hoi: str = "MCQ") -> str:
    """Chuẩn hóa mức độ nhận thức về NB / TH / VD."""
    cleaned = str(muc_do or "").strip().upper()
    aliases = {
        "NHẬN BIẾT": "NB",
        "NHAN BIET": "NB",
        "THÔNG HIỂU": "TH",
        "THONG HIEU": "TH",
        "VẬN DỤNG": "VD",
        "VAN DUNG": "VD",
        "VDC": "VD",
    }
    cleaned = aliases.get(cleaned, cleaned)
    if cleaned in VALID_DIFFICULTIES:
        return cleaned
    return "VD" if loai_cau_hoi == "ESSAY_CODE" else "TH"


def normalize_stem_text(text: str) -> str:
    """
    Chuẩn hóa văn bản gốc câu hỏi phục vụ sinh content_uid bất biến.
    Giữ lại chữ số, định danh và toán tử Python để các biến thể đẳng cấu có UID khác nhau.
    """
    cleaned = re.sub(r"\s+", " ", str(text or "").strip().lower())
    cleaned = re.sub(r"[^\w\s=+\-*/%<>!\[\](){}:.,'\"]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def compute_content_uid(bai_hoc: str, loai_cau_hoi: str, norm_stem: str) -> str:
    """Sinh khóa nội bộ bất biến `Q_<12 hex>` theo đặc tả Mục 5.2-B1."""
    payload = f"{bai_hoc}|{loai_cau_hoi}|{norm_stem}".encode("utf-8")
    return "Q_" + hashlib.sha256(payload).hexdigest()[:12]


def tokenize_for_similarity(text: str) -> list[str]:
    """Tách token chuẩn hóa cho tính độ tương đồng Cosine/Token giữa Vault A & Vault B."""
    return _TOKEN_RE.findall(str(text or "").lower())


def token_tf_vector(text: str) -> Counter[str]:
    """Xây dựng véc-tơ tần suất token (TF) cho câu hỏi."""
    return Counter(tokenize_for_similarity(text))


def cosine_similarity(vec_a: Mapping[str, float], vec_b: Mapping[str, float]) -> float:
    """Tính độ tương đồng Cosine giữa hai véc-tơ tần suất token (thuần stdlib math)."""
    if not vec_a or not vec_b:
        return 0.0
    if len(vec_a) > len(vec_b):
        vec_a, vec_b = vec_b, vec_a
    dot = sum(val * vec_b.get(tok, 0.0) for tok, val in vec_a.items())
    if dot <= 0.0:
        return 0.0
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return min(1.0, max(0.0, dot / (norm_a * norm_b)))


def compute_param_fingerprint(
    bai_hoc: str,
    loai_cau_hoi: str,
    stem_text: str,
    extra_text: str = "",
) -> str:
    """
    Tính dấu vân tay tham số (param_fingerprint) để chặn nhiễm chéo Vault A -> Vault B:
    - Nếu câu có tham số dữ liệu (gán biến, chuỗi hằng, hoặc >= 2 giá trị số): băm
      chữ ký tham số + bài học + dạng câu hỏi (phát hiện kể cả khi viết lại lời dẫn).
    - Nếu câu lý thuyết thuần không có tham số số/chuỗi: băm bài học + dạng + norm_stem.
    """
    combined = f"{stem_text}\n{extra_text}".strip()
    assigns = [
        f"{var.lower()}={''.join(val.split())}"
        for var, val in _ASSIGN_RE.findall(combined)
    ]
    quoted = [
        (g1 or g2).strip()
        for g1, g2 in _QUOTED_STR_RE.findall(combined)
        if (g1 or g2).strip()
    ]
    numbers = _NUMBER_RE.findall(combined)

    if assigns or quoted or len(numbers) >= 2:
        canonical_sig = (
            f"{bai_hoc}|{loai_cau_hoi}"
            f"|assigns={','.join(sorted(assigns))}"
            f"|nums={','.join(numbers)}"
            f"|strs={','.join(sorted(quoted))}"
        )
    else:
        canonical_sig = f"{bai_hoc}|{loai_cau_hoi}|stem={normalize_stem_text(stem_text)}"
    return hashlib.sha256(canonical_sig.encode("utf-8")).hexdigest()[:16]


def scrub_public_rubric(
    criteria: Sequence[str],
    known_outputs: Sequence[str] = (),
) -> tuple[str, ...]:
    """
    Tẩy sạch mọi đầu ra đáp án `{out}` nhúng trong `tieu_chi_cham_diem` của v3.0.0
    (ví dụ: 'In ra giá trị lớn nhất đúng (91) (0.3đ)' -> 'In ra giá trị lớn nhất đúng (0.3đ)'),
    giữ nguyên tên hàm như `len(diem)`, `max(ds)` và trọng số điểm `(0.3đ)`.
    """
    clean_known = [str(v).strip() for v in known_outputs if str(v or "").strip()]
    scrubbed_items: list[str] = []

    for raw_line in criteria:
        text = str(raw_line or "").strip()
        if not text:
            continue

        def _replace_paren(match: re.Match[str]) -> str:
            inner = match.group(1).strip()
            if _SCORE_PAREN_RE.match(inner):
                return f"({inner})"
            return ""

        cleaned = _STANDALONE_PAREN_RE.sub(_replace_paren, text)

        # Nếu đầu ra đáp án vẫn xuất hiện trực tiếp sau từ khóa kết quả/đúng/chính xác
        for out_val in clean_known:
            escaped = re.escape(out_val)
            # Xóa dạng chuỗi nháy 'out' hoặc "out"
            cleaned = re.sub(rf"['\"]{escaped}['\"]", "[kết quả]", cleaned)
            # Xóa dạng "... đúng: out" hoặc "... kết quả = out" hoặc "... là out"
            cleaned = re.sub(
                rf"((?:đúng|chính xác|kết quả|là|bằng)\s*[:=]?\s*){escaped}(?=\s|$|[.,;:\)])",
                r"\1[kết quả]",
                cleaned,
                flags=re.IGNORECASE,
            )

        cleaned = re.sub(r"\s+([.,;:])", r"\1", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        if cleaned:
            scrubbed_items.append(cleaned)

    return tuple(scrubbed_items)


def _parse_bool_tf(val: Any) -> Optional[bool]:
    if isinstance(val, bool):
        return val
    text = str(val or "").strip().lower()
    if text in ("đúng", "dung", "true", "đ", "d", "1", "yes"):
        return True
    if text in ("sai", "false", "s", "0", "no"):
        return False
    return None


def _is_pass_only_or_invalid_code(code: str) -> tuple[bool, str]:
    """
    Kiểm tra mã nguồn mẫu của ESSAY_CODE:
    - Trả về (True, reason) nếu rỗng, lỗi cú pháp, hoặc chỉ là khung giữ chỗ `pass` (exam_importer.py:220).
    - Trả về (False, "") nếu có ít nhất 1 câu lệnh thực thi hợp lệ.
    """
    stripped = str(code or "").strip()
    if not stripped:
        return True, "empty_reference_code"
    try:
        tree = ast.parse(stripped, mode="exec")
    except SyntaxError:
        return True, "invalid_reference_code_syntax"

    executable_stmts = []
    for node in tree.body:
        if isinstance(node, ast.Pass):
            continue
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            # Chuỗi docstring đứng một mình không phải lệnh thực thi
            continue
        executable_stmts.append(node)

    if not executable_stmts:
        return True, "unverified_pass_stub_code"
    return False, ""


def _split_rubric_string(raw_rubric: str) -> list[str]:
    """Chuyển chuỗi `rubric_cham` của exam_importer.py thành danh sách tiêu chí chuẩn."""
    text = str(raw_rubric or "").strip()
    if not text:
        return []
    parts = re.split(r"(?:\r?\n|;|(?<=\)),\s*)", text)
    return [p.strip(" -\t.") for p in parts if p.strip(" -\t.")]


def _analyze_reference_code(
    code: str,
    bai_hoc: str,
    blueprint_id: str,
    yeu_cau: str,
    tests: Sequence[TestCase] = (),
) -> dict[str, Any]:
    """
    Phân tích tĩnh `dap_an_mau` bằng `ast` kết hợp kiểm tra `TestCase` thực tế (`AG-04`)
    để suy luận: `grading_mode`, `entry_function`, `input_var_names`, `ast_rubric_checks`.
    """
    info: dict[str, Any] = {
        "grading_mode": "stdin_stdout",
        "entry_function": "",
        "input_var_names": (),
        "ast_rubric_checks": {},
    }
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError:
        return info

    uses_input = False
    has_top_level_print = False
    defined_funcs: list[str] = []
    literal_input_vars: list[str] = []

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "input"
        ):
            uses_input = True

    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            defined_funcs.append(stmt.name)
        else:
            for sub in ast.walk(stmt):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Name)
                    and sub.func.id == "print"
                ):
                    has_top_level_print = True
            if isinstance(stmt, ast.Assign):
                is_literal_rhs = False
                try:
                    ast.literal_eval(stmt.value)
                    is_literal_rhs = True
                except Exception:
                    is_literal_rhs = False
                if is_literal_rhs:
                    for target in stmt.targets:
                        if isinstance(target, ast.Name):
                            name = target.id
                            if name.lower() not in _ACCUMULATOR_VAR_NAMES:
                                val = ast.literal_eval(stmt.value)
                                if val not in (0, 0.0, "", [], {}, None):
                                    literal_input_vars.append(name)
                        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(
                            stmt.value, (ast.Tuple, ast.List)
                        ):
                            for elt in target.elts:
                                if (
                                    isinstance(elt, ast.Name)
                                    and elt.id.lower() not in _ACCUMULATOR_VAR_NAMES
                                ):
                                    literal_input_vars.append(elt.id)

    bp_upper = blueprint_id.upper()
    fn_requested = bool(
        defined_funcs
        and (
            bai_hoc in ("Bài 26", "Bài 27", "Bài 28")
            or bp_upper.startswith("EC_FUNC_")
            or "viết hàm" in yeu_cau.lower()
        )
    )
    if defined_funcs and fn_requested:
        info["entry_function"] = defined_funcs[0]

    # AG-04: nếu đã có danh sách TestCase thực tế, suy luận grading_mode khớp TestCase
    if tests:
        has_fn_tests = any(
            tc.expected_return is not None or bool(tc.call_args) or bool(tc.call_kwargs)
            for tc in tests
        )
        has_var_tests = any(bool(tc.var_overrides) for tc in tests)
        has_io_tests = any(
            bool(tc.stdin)
            or (
                tc.expected_stdout is not None
                and not tc.var_overrides
                and tc.expected_return is None
                and not tc.call_args
                and not tc.call_kwargs
            )
            for tc in tests
        )
        if has_fn_tests and (has_var_tests or has_io_tests):
            info["grading_mode"] = "hybrid"
            if defined_funcs and not info["entry_function"]:
                info["entry_function"] = defined_funcs[0]
        elif has_fn_tests:
            info["grading_mode"] = "function_call"
            if defined_funcs and not info["entry_function"]:
                info["entry_function"] = defined_funcs[0]
        elif has_var_tests:
            info["grading_mode"] = "legacy_var_override"
        else:
            info["grading_mode"] = "stdin_stdout"
    else:
        if uses_input:
            info["grading_mode"] = "stdin_stdout"
        elif fn_requested and not (has_top_level_print and literal_input_vars):
            info["grading_mode"] = "function_call"
            info["entry_function"] = defined_funcs[0]
        elif fn_requested and has_top_level_print and literal_input_vars:
            info["grading_mode"] = "hybrid"
            info["entry_function"] = defined_funcs[0]
            info["input_var_names"] = tuple(dict.fromkeys(literal_input_vars))
        elif literal_input_vars:
            info["grading_mode"] = "legacy_var_override"
            info["input_var_names"] = tuple(dict.fromkeys(literal_input_vars))
        else:
            info["grading_mode"] = "stdin_stdout"

    if literal_input_vars and not info["input_var_names"]:
        info["input_var_names"] = tuple(dict.fromkeys(literal_input_vars))

    # Suy luận kiểm tra AST rubric bảo thủ theo yêu cầu đề bài
    checks: dict[str, Any] = {}
    yc_low = yeu_cau.lower()
    forbidden_calls: list[str] = []
    if "không sử dụng hàm max" in yc_low or "không dùng hàm max" in yc_low or "không dùng max(" in yc_low:
        forbidden_calls.append("max")
    if "không sử dụng hàm min" in yc_low or "không dùng hàm min" in yc_low or "không dùng min(" in yc_low:
        forbidden_calls.append("min")
    if "không dùng hàm đảo ngược" in yc_low or "không sử dụng hàm đảo ngược" in yc_low:
        forbidden_calls.append("reversed")
        checks["forbid_neg_step_slice"] = True
    if forbidden_calls:
        checks["forbidden_calls"] = forbidden_calls
    if info["entry_function"]:
        checks["require_def"] = True
        checks["required_functions"] = [info["entry_function"]]
    if "sử dụng vòng lặp while" in yc_low or "dùng vòng lặp while" in yc_low:
        checks["require_while"] = True
    info["ast_rubric_checks"] = checks
    return info


class SchemaNormalizer:
    """
    Bộ chuẩn hóa câu hỏi tập trung cho toàn bộ `student_module`:
    - Chuẩn hóa tên bài học (`Bài 16`–`Bài 32`), chặn bài ngoài Chủ đề F.
    - Sinh `content_uid` bất biến và khử trùng mã hiển thị (`Q0003__dup2`).
    - Backfill đầy đủ `chi_bao_NLc` từ `data/ma_tran_de.json` KHÔNG cắt cụt `[:3]`.
    - Hòa giải 4 dạng lệch schema từ `core/exam_importer.py` và cách ly bản ghi lỗi.
    - Tách sạch `PublicItemDTO` (đã tẩy `{out}` trong rubric) khỏi `SecretEnvelope`.
    """

    def __init__(
        self,
        ma_tran_path: Path | str,
        glossary_path: Optional[Path | str] = None,
    ) -> None:
        self.ma_tran_path = Path(ma_tran_path)
        self.glossary_path = Path(glossary_path) if glossary_path is not None else None
        self._nlc_matrix: dict[str, dict[str, Any]] = self._load_nlc_matrix()
        self._glossary_by_lesson: dict[str, tuple[str, ...]] = self._load_glossary_index()
        self.last_warnings: list[str] = []

    def _load_nlc_matrix(self) -> dict[str, dict[str, Any]]:
        if not self.ma_tran_path.is_file():
            return {}
        with self.ma_tran_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        chi_bao = data.get("chi_bao_nang_luc_NLc", {}).get("chi_bao", {})
        return chi_bao if isinstance(chi_bao, dict) else {}

    def _load_glossary_index(self) -> dict[str, tuple[str, ...]]:
        supplement_path = (
            Path(__file__).resolve().parents[1]
            / "data"
            / "grounded_glossary_supplement.json"
        )
        candidate_paths: list[Path] = []
        if self.glossary_path is not None and self.glossary_path.is_file():
            candidate_paths.append(self.glossary_path)
        if supplement_path.is_file() and supplement_path not in candidate_paths:
            candidate_paths.append(supplement_path)

        by_lesson: dict[str, list[str]] = {}
        seen_pairs: set[tuple[str, str]] = set()
        for path in candidate_paths:
            try:
                with path.open("r", encoding="utf-8") as fh:
                    entries = json.load(fh)
            except Exception:
                continue
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                raw_lesson = str(entry.get("bai_hoc", "")).strip()
                term = str(entry.get("thuat_ngu", "")).strip()
                if not raw_lesson or not term:
                    continue
                try:
                    lesson = normalize_lesson(raw_lesson)
                except ValueError:
                    lesson = raw_lesson
                pair = (lesson, term.lower())
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                by_lesson.setdefault(lesson, []).append(term)
        return {k: tuple(v) for k, v in by_lesson.items()}

    def normalize_lesson(self, bai_hoc: str) -> str:
        """Chuẩn hóa bài học về khóa 'Bài 16'..'Bài 32'."""
        return normalize_lesson(bai_hoc)

    def infer_nlc_indicators(self, bai_hoc: str, loai_cau_hoi: str) -> tuple[str, ...]:
        """
        Suy luận đầy đủ danh sách chỉ báo NLc từ `data/ma_tran_de.json`:
        - Ưu tiên điều kiện giao: `bai_hoc in bai_hoc_anh_xa AND loai_cau_hoi in dang_cau_hoi_phu_hop`
          KHÔNG cắt `[:3]` (khắc phục lỗi rơi CS1–CS3 ở Bài 31–32 trong core/retriever.py:164).
        - Chỉ lùi về điều kiện `bai_hoc in bai_hoc_anh_xa` khi tập giao rỗng.
        """
        lesson = normalize_lesson(bai_hoc)
        loai = normalize_question_type(loai_cau_hoi)

        exact_matches: list[str] = []
        lesson_only_matches: list[str] = []
        for code, info in self._nlc_matrix.items():
            if not isinstance(info, dict):
                continue
            mapped_lessons = info.get("bai_hoc_anh_xa") or []
            mapped_types = info.get("dang_cau_hoi_phu_hop") or []
            if lesson in mapped_lessons:
                lesson_only_matches.append(code)
                if loai in mapped_types:
                    exact_matches.append(code)

        return tuple(exact_matches) if exact_matches else tuple(lesson_only_matches)

    def _extract_existing_nlc(self, raw: Mapping[str, Any]) -> tuple[str, ...]:
        val = raw.get("chi_bao_NLc") or raw.get("chi_bao_nlc")
        if not val:
            return ()
        codes: list[str] = []
        if isinstance(val, str):
            try:
                parsed = json.loads(val)
                if isinstance(parsed, list):
                    val = parsed
                else:
                    val = [val]
            except Exception:
                val = [v.strip() for v in val.split(",") if v.strip()]
        if isinstance(val, (list, tuple, set)):
            for entry in val:
                if isinstance(entry, Mapping):
                    code = str(entry.get("ma") or entry.get("code") or "").strip().upper()
                else:
                    code = str(entry or "").strip().upper()
                if code in _VALID_NLC_SET and code not in codes:
                    codes.append(code)
        return tuple(codes)

    def _disambiguate_item_id(
        self,
        raw_id: str,
        content_uid: str,
        seen_item_ids: Optional[dict[str, str]],
    ) -> str:
        """
        Khử trùng lặp mã hiển thị `Qxxxx` khi đọc kho lỗi từ v3.0.0 (`next_id = len(bank) + 1`):
        nếu cùng mã `Q0003` xuất hiện trên 2 câu khác `content_uid`, đổi thành `Q0003__dup2`, ...
        """
        base_id = str(raw_id or "").strip() or content_uid
        if seen_item_ids is None:
            return base_id

        owner_uid = seen_item_ids.get(base_id)
        if owner_uid is None or owner_uid == content_uid:
            seen_item_ids[base_id] = content_uid
            return base_id

        dup_idx = 2
        while True:
            candidate = f"{base_id}__dup{dup_idx}"
            cand_owner = seen_item_ids.get(candidate)
            if cand_owner is None or cand_owner == content_uid:
                seen_item_ids[candidate] = content_uid
                msg = (
                    f"Phát hiện trùng item_id '{base_id}' giữa {owner_uid} và {content_uid}; "
                    f"đã đổi nhãn hiển thị thành '{candidate}'."
                )
                self.last_warnings.append(msg)
                logger.warning(msg)
                return candidate
            dup_idx += 1

    def normalize_item(
        self,
        raw: Mapping[str, Any],
        usage_scope: Optional[str] = None,
        seen_item_ids: Optional[dict[str, str]] = None,
    ) -> CanonicalQuestion:
        """Chuẩn hóa 1 bản ghi câu hỏi (v3.0.0, exam_importer.py, hoặc CanonicalQuestion dict)."""
        if "public" in raw and "secret" in raw:
            return self._normalize_canonical_dict(raw, usage_scope, seen_item_ids)

        q_json = raw.get("question_json")
        if not isinstance(q_json, Mapping):
            q_json = raw

        bai_hoc = normalize_lesson(str(raw.get("bai_hoc") or q_json.get("bai_hoc") or ""))
        loai = normalize_question_type(
            str(raw.get("loai_cau_hoi") or q_json.get("loai_cau_hoi") or q_json.get("loai") or "MCQ")
        )
        muc_do = normalize_difficulty(
            str(raw.get("muc_do") or q_json.get("muc_do") or ""), loai_cau_hoi=loai
        )
        blueprint_id = str(raw.get("blueprint_id") or q_json.get("blueprint_id") or "").strip()
        scope = str(usage_scope or raw.get("usage_scope") or "PRACTICE").strip().upper()
        source_file = str(raw.get("source_file") or "").strip()
        approved_at = str(raw.get("approved_at") or "").strip()

        existing_nlc = self._extract_existing_nlc(raw) or self._extract_existing_nlc(q_json)
        chi_bao_nlc = existing_nlc if existing_nlc else self.infer_nlc_indicators(bai_hoc, loai)

        glossary_terms = self._glossary_by_lesson.get(bai_hoc, ())
        trich_dan_sgk = str(
            q_json.get("trich_dan_sgk") or raw.get("trich_dan_sgk") or ""
        ).strip()

        # Các trường đầu ra theo dạng câu hỏi
        stem = ""
        choices: dict[str, str] = {}
        tf_statements: dict[str, str] = {}
        tinh_huong = ""
        yeu_cau = ""
        visible_tests: list[TestCase] = []
        hidden_tests: list[TestCase] = []
        grading_mode = ""
        entry_function = ""
        input_var_names: tuple[str, ...] = ()
        allowed_imports: tuple[str, ...] = ("math",)
        allow_global = bai_hoc in ("Bài 28", "Bài 31", "Bài 32")
        allow_try_except = bai_hoc in ("Bài 29", "Bài 30")
        public_rubric_summary: tuple[str, ...] = ()

        dap_an = ""
        tf_truth_map: dict[str, bool] = {}
        tf_explanations: dict[str, str] = {}
        dap_an_ngan = ""
        dap_an_mau = ""
        ast_rubric_checks: dict[str, Any] = {}
        verified_explanation = str(
            raw.get("verified_explanation") or q_json.get("giai_thich") or ""
        ).strip()
        tieu_chi_cham_diem: tuple[str, ...] = ()

        quarantined = bool(raw.get("quarantined", False))
        quarantine_reason = str(raw.get("quarantine_reason", "")).strip()
        has_executable_oracle = True

        extra_fp_parts: list[str] = []

        if loai == "MCQ":
            stem = str(
                q_json.get("cau_hoi")
                or q_json.get("stem")
                or q_json.get("noi_dung")
                or raw.get("noi_dung")
                or ""
            ).strip()
            raw_choices = (
                q_json.get("choices")
                or q_json.get("phuong_an")
                or q_json.get("lua_chon")
                or raw.get("lua_chon")
                or {k: q_json.get(k, "") for k in ("A", "B", "C", "D") if k in q_json}
            )
            if isinstance(raw_choices, Mapping):
                for k in ("A", "B", "C", "D"):
                    if k in raw_choices:
                        choices[k] = str(raw_choices[k]).strip()
            valid_choice_count = sum(1 for v in choices.values() if v.strip())
            if valid_choice_count < 2:
                quarantined = True
                quarantine_reason = quarantine_reason or "insufficient_mcq_choices"
            raw_ans = str(q_json.get("dap_an") or q_json.get("dap_an_dung") or "").strip()
            ans_up = raw_ans.upper()
            if ans_up in ("A", "B", "C", "D"):
                dap_an = ans_up
            else:
                for k, v in choices.items():
                    if raw_ans and raw_ans.lower() == v.lower():
                        dap_an = k
                        break
                if not dap_an:
                    dap_an = ans_up
            extra_fp_parts.extend(choices.values())

        elif loai == "TRUE_FALSE":
            stem = str(
                q_json.get("cau_hoi_chung")
                or q_json.get("cau_hoi")
                or q_json.get("stem")
                or q_json.get("noi_dung")
                or ""
            ).strip()

            raw_verified_tf = raw.get("verified_tf_explanations")
            if isinstance(raw_verified_tf, Mapping):
                tf_explanations = {
                    str(k).lower(): str(v).strip()
                    for k, v in raw_verified_tf.items()
                    if str(k).lower() in ("a", "b", "c", "d")
                }

            uses_drifted_keys = any(f"y_{k}" in q_json or f"dap_an_{k}" in q_json for k in ("a", "b", "c", "d"))
            if uses_drifted_keys:
                drifted_pattern: list[Optional[bool]] = []
                for k in ("a", "b", "c", "d"):
                    stmt_text = str(q_json.get(f"y_{k}", "")).strip()
                    if stmt_text:
                        tf_statements[k] = stmt_text
                    ans_bool = _parse_bool_tf(q_json.get(f"dap_an_{k}"))
                    drifted_pattern.append(ans_bool)
                    if ans_bool is not None:
                        tf_truth_map[k] = ans_bool

                # Cách ly bản ghi TRUE_FALSE bị exam_importer.py:194-197 gán cứng True/False/True/False
                is_hardcoded_fake = drifted_pattern == [True, False, True, False]
                if is_hardcoded_fake and not bool(raw.get("tf_answers_verified", False)):
                    quarantined = True
                    quarantine_reason = "unverified_importer_tf_answers"
            else:
                if isinstance(q_json.get("tf_statements"), Mapping):
                    for k in ("a", "b", "c", "d"):
                        if k in q_json["tf_statements"]:
                            tf_statements[k] = str(q_json["tf_statements"][k]).strip()
                if isinstance(q_json.get("tf_truth_map"), Mapping):
                    for k in ("a", "b", "c", "d"):
                        ans_bool = _parse_bool_tf(q_json["tf_truth_map"].get(k))
                        if ans_bool is not None:
                            tf_truth_map[k] = ans_bool
                for k in ("a", "b", "c", "d"):
                    sub = q_json.get(k)
                    if isinstance(sub, Mapping):
                        tf_statements[k] = str(sub.get("menh_de", "")).strip()
                        ans_bool = _parse_bool_tf(sub.get("dap_an"))
                        if ans_bool is not None:
                            tf_truth_map[k] = ans_bool
                        gt_k = str(sub.get("giai_thich", "")).strip()
                        if gt_k and k not in tf_explanations:
                            tf_explanations[k] = gt_k

            if not verified_explanation and tf_explanations:
                verified_explanation = "\n".join(
                    f"{k}) {tf_explanations[k]}"
                    for k in ("a", "b", "c", "d")
                    if k in tf_explanations
                )
            extra_fp_parts.extend(tf_statements.values())

        elif loai == "SHORT_ANSWER":
            stem = str(
                q_json.get("cau_hoi")
                or q_json.get("stem")
                or q_json.get("noi_dung")
                or ""
            ).strip()
            dap_an_ngan = str(
                q_json.get("dap_an_ngan") if "dap_an_ngan" in q_json else q_json.get("dap_an", "")
            ).strip()

        elif loai == "ESSAY_CODE":
            tinh_huong = str(q_json.get("tinh_huong") or "").strip()
            yeu_cau = str(
                q_json.get("yeu_cau_hoc_sinh") or q_json.get("yeu_cau") or ""
            ).strip()
            stem_parts = [p for p in (tinh_huong, yeu_cau) if p]
            stem = (
                "\n".join(stem_parts)
                if stem_parts
                else str(q_json.get("cau_hoi") or q_json.get("noi_dung") or "").strip()
            )
            dap_an_mau = str(q_json.get("dap_an_mau") or "").strip()

            is_stub, stub_reason = _is_pass_only_or_invalid_code(dap_an_mau)
            if is_stub:
                has_executable_oracle = False
                quarantined = True
                quarantine_reason = quarantine_reason or stub_reason

            raw_criteria = q_json.get("tieu_chi_cham_diem")
            if isinstance(raw_criteria, (list, tuple)):
                tieu_chi_cham_diem = tuple(str(x).strip() for x in raw_criteria if str(x).strip())
            elif isinstance(raw_criteria, str) and raw_criteria.strip():
                tieu_chi_cham_diem = tuple(_split_rubric_string(raw_criteria))
            elif q_json.get("rubric_cham"):
                tieu_chi_cham_diem = tuple(_split_rubric_string(str(q_json["rubric_cham"])))

            # Tách visible_tests / hidden_tests / test_cases nếu có
            all_raw_tests: list[Any] = []
            for key in ("visible_tests", "hidden_tests", "test_cases"):
                seq = raw.get(key) or q_json.get(key)
                if isinstance(seq, list):
                    for entry in seq:
                        if isinstance(entry, TestCase):
                            tc_obj = entry
                        elif isinstance(entry, Mapping):
                            entry_dict = dict(entry)
                            if key == "hidden_tests":
                                entry_dict["is_hidden"] = True
                            elif key == "visible_tests":
                                entry_dict["is_hidden"] = False
                            tc_obj = TestCase.from_dict(entry_dict)
                        else:
                            continue
                        all_raw_tests.append(tc_obj)

            for tc_obj in all_raw_tests:
                if tc_obj.is_hidden:
                    hidden_tests.append(tc_obj)
                else:
                    visible_tests.append(tc_obj)

            inferred = _analyze_reference_code(
                dap_an_mau, bai_hoc, blueprint_id, yeu_cau, tests=all_raw_tests
            )
            grading_mode = str(
                raw.get("grading_mode")
                or q_json.get("grading_mode")
                or inferred["grading_mode"]
            ).strip()
            entry_function = str(
                raw.get("entry_function")
                or q_json.get("entry_function")
                or inferred["entry_function"]
            ).strip()
            raw_input_vars = raw.get("input_var_names") or q_json.get("input_var_names")
            input_var_names = (
                tuple(str(v) for v in raw_input_vars)
                if raw_input_vars
                else tuple(inferred["input_var_names"])
            )
            raw_imports = raw.get("allowed_imports") if "allowed_imports" in raw else q_json.get("allowed_imports")
            if raw_imports is not None:
                allowed_imports = tuple(str(x) for x in raw_imports)
            if "allow_global" in raw or "allow_global" in q_json:
                allow_global = bool(raw.get("allow_global", q_json.get("allow_global", False)))
            if "allow_try_except" in raw or "allow_try_except" in q_json:
                allow_try_except = bool(
                    raw.get("allow_try_except", q_json.get("allow_try_except", False))
                )
            raw_checks = raw.get("ast_rubric_checks") or q_json.get("ast_rubric_checks")
            ast_rubric_checks = (
                dict(raw_checks)
                if isinstance(raw_checks, Mapping)
                else dict(inferred["ast_rubric_checks"])
            )

            known_outputs: list[str] = []
            sb_out = str(raw.get("sandbox_stdout") or q_json.get("sandbox_stdout") or "").strip()
            if sb_out:
                known_outputs.append(sb_out)
            for tc in hidden_tests:
                if tc.expected_stdout:
                    known_outputs.append(tc.expected_stdout)
            public_rubric_summary = scrub_public_rubric(tieu_chi_cham_diem, known_outputs)
            if not verified_explanation and tieu_chi_cham_diem:
                verified_explanation = "Tiêu chí chấm điểm:\n" + "\n".join(
                    f"- {c}" for c in tieu_chi_cham_diem
                )

        if not stem.strip():
            quarantined = True
            quarantine_reason = quarantine_reason or "empty_stem"

        norm_stem = normalize_stem_text(stem)
        content_uid = compute_content_uid(bai_hoc, loai, norm_stem)
        raw_id = str(raw.get("id") or raw.get("item_id") or "").strip()
        item_id = self._disambiguate_item_id(raw_id, content_uid, seen_item_ids)
        param_fp = compute_param_fingerprint(
            bai_hoc, loai, stem, extra_text="\n".join(extra_fp_parts)
        )

        public_dto = PublicItemDTO(
            content_uid=content_uid,
            item_id=item_id,
            blueprint_id=blueprint_id,
            bai_hoc=bai_hoc,
            muc_do=muc_do,
            loai_cau_hoi=loai,
            chi_bao_NLc=chi_bao_nlc,
            usage_scope=scope,
            stem=stem,
            choices=choices,
            tf_statements=tf_statements,
            tinh_huong=tinh_huong,
            yeu_cau_hoc_sinh=yeu_cau,
            visible_tests=tuple(visible_tests),
            grading_mode=grading_mode,
            entry_function=entry_function,
            input_var_names=input_var_names,
            allowed_imports=allowed_imports,
            allow_global=allow_global,
            allow_try_except=allow_try_except,
            public_rubric_summary=public_rubric_summary,
            glossary_terms=glossary_terms,
        )
        secret_env = SecretEnvelope(
            content_uid=content_uid,
            dap_an=dap_an,
            tf_truth_map=tf_truth_map,
            tf_explanations=tf_explanations,
            dap_an_ngan=dap_an_ngan,
            dap_an_mau=dap_an_mau,
            hidden_tests=tuple(hidden_tests),
            ast_rubric_checks=ast_rubric_checks,
            verified_explanation=verified_explanation,
            tieu_chi_cham_diem=tieu_chi_cham_diem,
            trich_dan_sgk=trich_dan_sgk,
        )
        return CanonicalQuestion(
            public=public_dto,
            secret=secret_env,
            param_fingerprint=param_fp,
            norm_stem=norm_stem,
            quarantined=quarantined,
            quarantine_reason=quarantine_reason,
            has_executable_oracle=has_executable_oracle,
            source_file=source_file,
            approved_at=approved_at,
        )

    def _normalize_canonical_dict(
        self,
        raw: Mapping[str, Any],
        usage_scope: Optional[str],
        seen_item_ids: Optional[dict[str, str]],
    ) -> CanonicalQuestion:
        item = CanonicalQuestion.from_dict(raw)
        bai_hoc = normalize_lesson(item.public.bai_hoc)
        loai = normalize_question_type(item.public.loai_cau_hoi)
        muc_do = normalize_difficulty(item.public.muc_do, loai_cau_hoi=loai)

        effective_stem = item.public.stem.strip()
        if not effective_stem and loai == "ESSAY_CODE":
            effective_stem = "\n".join(
                p.strip()
                for p in (item.public.tinh_huong, item.public.yeu_cau_hoc_sinh)
                if p and p.strip()
            )
        recomputed_norm_stem = normalize_stem_text(effective_stem)
        norm_stem = recomputed_norm_stem or item.norm_stem
        stem_changed = bool(item.norm_stem and recomputed_norm_stem and recomputed_norm_stem != item.norm_stem)
        content_uid = (
            compute_content_uid(bai_hoc, loai, norm_stem)
            if (not item.public.content_uid or stem_changed)
            else item.public.content_uid
        )
        item_id = self._disambiguate_item_id(item.public.item_id, content_uid, seen_item_ids)
        chi_bao_nlc = (
            item.public.chi_bao_NLc
            if item.public.chi_bao_NLc
            else self.infer_nlc_indicators(bai_hoc, loai)
        )
        glossary_terms = (
            item.public.glossary_terms
            if item.public.glossary_terms
            else self._glossary_by_lesson.get(bai_hoc, ())
        )
        scope = str(usage_scope or item.public.usage_scope or "PRACTICE").strip().upper()

        known_outputs = [
            tc.expected_stdout
            for tc in item.secret.hidden_tests
            if tc.expected_stdout
        ]
        public_rubric_summary = (
            scrub_public_rubric(item.public.public_rubric_summary, known_outputs)
            if item.public.public_rubric_summary
            else scrub_public_rubric(item.secret.tieu_chi_cham_diem, known_outputs)
        )

        extra_parts = list(item.public.choices.values()) + list(
            item.public.tf_statements.values()
        )
        recomputed_fp = compute_param_fingerprint(
            bai_hoc, loai, effective_stem, extra_text="\n".join(extra_parts)
        )
        param_fp = recomputed_fp if (not item.param_fingerprint or stem_changed) else item.param_fingerprint

        has_exec = item.has_executable_oracle
        quarantined = item.quarantined
        q_reason = item.quarantine_reason
        inferred_ec: Optional[dict[str, Any]] = None
        all_ec_tests = list(item.public.visible_tests) + list(item.secret.hidden_tests)
        if loai == "ESSAY_CODE":
            is_stub, stub_reason = _is_pass_only_or_invalid_code(item.secret.dap_an_mau)
            if is_stub:
                has_exec = False
                quarantined = True
                q_reason = q_reason or stub_reason
            else:
                has_exec = True
                inferred_ec = _analyze_reference_code(
                    item.secret.dap_an_mau,
                    bai_hoc,
                    item.public.blueprint_id,
                    item.public.yeu_cau_hoc_sinh or effective_stem,
                    tests=all_ec_tests,
                )

        pub_dict = item.public.to_dict()
        pub_dict.update(
            {
                "content_uid": content_uid,
                "item_id": item_id,
                "bai_hoc": bai_hoc,
                "loai_cau_hoi": loai,
                "muc_do": muc_do,
                "stem": effective_stem,
                "chi_bao_NLc": list(chi_bao_nlc),
                "usage_scope": scope,
                "public_rubric_summary": list(public_rubric_summary),
                "glossary_terms": list(glossary_terms),
            }
        )
        sec_dict = item.secret.to_dict()
        sec_dict["content_uid"] = content_uid

        if inferred_ec is not None:
            if not str(pub_dict.get("entry_function") or "").strip() and inferred_ec["entry_function"]:
                pub_dict["entry_function"] = inferred_ec["entry_function"]
            cur_mode = str(pub_dict.get("grading_mode") or "").strip()
            if not cur_mode or (
                cur_mode == "stdin_stdout"
                and all_ec_tests
                and inferred_ec["grading_mode"] != "stdin_stdout"
            ):
                pub_dict["grading_mode"] = inferred_ec["grading_mode"]
            if not pub_dict.get("input_var_names"):
                override_vars = list(
                    dict.fromkeys(
                        str(k)
                        for tc in all_ec_tests
                        for k in (tc.var_overrides or {}).keys()
                    )
                )
                inferred_vars = list(inferred_ec["input_var_names"]) or override_vars
                if inferred_vars:
                    pub_dict["input_var_names"] = inferred_vars
            if not sec_dict.get("ast_rubric_checks") and inferred_ec["ast_rubric_checks"]:
                sec_dict["ast_rubric_checks"] = dict(inferred_ec["ast_rubric_checks"])

        return CanonicalQuestion(
            public=PublicItemDTO.from_dict(pub_dict),
            secret=SecretEnvelope.from_dict(sec_dict),
            param_fingerprint=param_fp,
            norm_stem=norm_stem,
            quarantined=quarantined,
            quarantine_reason=q_reason,
            has_executable_oracle=has_exec,
            source_file=item.source_file,
            approved_at=item.approved_at,
        )

    def normalize_batch(
        self,
        raw_records: Sequence[Mapping[str, Any]],
        usage_scope: Optional[str] = None,
        skip_invalid: bool = True,
    ) -> list[CanonicalQuestion]:
        """
        Chuẩn hóa hàng loạt danh sách câu hỏi, khử trùng mã hiển thị `Qxxxx__dupN`
        xuyên suốt lô dữ liệu và gom cảnh báo vào `self.last_warnings`.
        """
        self.last_warnings = []
        seen_item_ids: dict[str, str] = {}
        results: list[CanonicalQuestion] = []
        for idx, rec in enumerate(raw_records):
            if not isinstance(rec, Mapping):
                continue
            try:
                normalized = self.normalize_item(
                    rec, usage_scope=usage_scope, seen_item_ids=seen_item_ids
                )
                results.append(normalized)
            except Exception as exc:
                msg = f"Bỏ qua bản ghi #{idx} do lỗi chuẩn hóa: {exc}"
                self.last_warnings.append(msg)
                logger.warning(msg)
                if not skip_invalid:
                    raise
        return results


__all__ = [
    "SchemaNormalizer",
    "_FALLBACK_NLC_LABELS",
    "clean_sgk_ocr_artifacts",
    "load_nlc_labels",
    "normalize_lesson",
    "normalize_question_type",
    "normalize_difficulty",
    "normalize_stem_text",
    "compute_content_uid",
    "tokenize_for_similarity",
    "token_tf_vector",
    "cosine_similarity",
    "compute_param_fingerprint",
    "scrub_public_rubric",
]

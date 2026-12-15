# -*- coding: utf-8 -*-
"""
Máy trạng thái Gia sư Socratic 3 Tầng (`S0–S6`), Cổng Cưỡng bức Thử nghiệm (`Attempt-Gating`),
Bộ kiểm tra biến đổi cấu trúc mã nguồn (`AST Edit-Delta`), Chặn Văn xuôi Tiếng Việt Rác
và Chống Gian lận Ping-Pong `A -> B -> A` (`SOC-02`).
"""

from __future__ import annotations

import ast
import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from student_module.schemas.models import (
    ASTFeatures,
    DeterministicErrorDiagnosisPacket,
    HintSessionState,
    PublicItemDTO,
    SecretEnvelope,
    utc_now_iso,
)

# 10 trạng thái chuẩn của máy trạng thái S0–S6
S0_UNATTEMPTED = "S0_UNATTEMPTED"
S1_ELIGIBLE_TIER1 = "S1_ELIGIBLE_TIER1"
S2_TIER1_SHOWN = "S2_TIER1_SHOWN"
S3_ELIGIBLE_TIER2 = "S3_ELIGIBLE_TIER2"
S4_TIER2_SHOWN = "S4_TIER2_SHOWN"
S5_ELIGIBLE_TIER3 = "S5_ELIGIBLE_TIER3"
S6_TIER3_VERIFIED_REVEAL = "S6_TIER3_VERIFIED_REVEAL"
S_SOLVED_INDEPENDENT = "S_SOLVED_INDEPENDENT"
S_SOLVED_TIER1 = "S_SOLVED_TIER1"
S_SOLVED_TIER2 = "S_SOLVED_TIER2"

ALL_STATES: frozenset[str] = frozenset(
    {
        S0_UNATTEMPTED,
        S1_ELIGIBLE_TIER1,
        S2_TIER1_SHOWN,
        S3_ELIGIBLE_TIER2,
        S4_TIER2_SHOWN,
        S5_ELIGIBLE_TIER3,
        S6_TIER3_VERIFIED_REVEAL,
        S_SOLVED_INDEPENDENT,
        S_SOLVED_TIER1,
        S_SOLVED_TIER2,
    }
)

TERMINAL_STATES: frozenset[str] = frozenset(
    {
        S6_TIER3_VERIFIED_REVEAL,
        S_SOLVED_INDEPENDENT,
        S_SOLVED_TIER1,
        S_SOLVED_TIER2,
    }
)

MAX_CONCEPTUAL_QUESTIONS: int = 2

LAMBDA_BY_TIER: dict[int, float] = {
    0: 1.00,
    1: 0.75,
    2: 0.45,
    3: 0.00,
}

LAMBDA_BY_STATE: dict[str, float] = {
    S0_UNATTEMPTED: 1.00,
    S1_ELIGIBLE_TIER1: 1.00,
    S_SOLVED_INDEPENDENT: 1.00,
    S2_TIER1_SHOWN: 0.75,
    S3_ELIGIBLE_TIER2: 0.75,
    S_SOLVED_TIER1: 0.75,
    S4_TIER2_SHOWN: 0.45,
    S5_ELIGIBLE_TIER3: 0.45,
    S_SOLVED_TIER2: 0.45,
    S6_TIER3_VERIFIED_REVEAL: 0.00,
}

# SOC-02: Nhận diện dấu hiệu cú pháp Python tối thiểu vs văn xuôi chat tiếng Việt
_MIN_PYTHON_CONSTRUCT_RE = re.compile(
    r"(?:\b(?:def|for|while|if|elif|else|return|print|input|import|from|range|len|"
    r"int|float|str|list|sum|max|min|round|abs|bool|True|False|None|and|or|not|in|break|continue|global)\b"
    r"|[A-Za-z_][A-Za-z0-9_]*\s*(?:\+=|-=|\*=|/=|//=|%=|\*\*=|=)(?!=)"
    r"|[A-Za-z_][A-Za-z0-9_]*\s*[\(\[]"
    r"|(?:==|!=|<=|>=|//|\*\*))",
    re.UNICODE,
)
_QUOTED_LITERAL_RE = re.compile(
    r"('''[\s\S]*?'''|\"\"\"[\s\S]*?\"\"\"|'[^'\n]*'|\"[^\"\n]*\")"
)
_VI_DIACRITIC_WORD_RE = re.compile(r"\b[a-zA-Z]*[À-ỹ][a-zA-ZÀ-ỹ]*\b", re.UNICODE)
_CHAT_PLEA_PHRASE_RE = re.compile(
    r"\b(?:thầy\s*ơi|cô\s*ơi|gợi\s*ý|cho\s*em\s*xin|đáp\s*án|không\s*biết\s*làm|giúp\s*em|chịu\s*thua)\b",
    re.IGNORECASE | re.UNICODE,
)


class StateTransitionError(ValueError):
    """Ném ra khi yêu cầu chuyển trạng thái hoặc mở tầng gợi ý vi phạm cổng Attempt-Gating."""


@dataclass(frozen=True)
class GateDecision:
    """Kết quả kiểm duyệt Cổng Thử nghiệm (`Attempt-Gating` & `AST Edit-Delta`)."""

    allowed: bool
    ast_delta: int
    reason_code: str
    encouraging_message: str
    new_ast_hash: str = ""
    answer_signature: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "ast_delta": self.ast_delta,
            "reason_code": self.reason_code,
            "encouraging_message": self.encouraging_message,
            "new_ast_hash": self.new_ast_hash,
            "answer_signature": self.answer_signature,
        }


def lambda_for_state(state_or_tier: str | int) -> float:
    """Trả về hệ số phạt gợi ý chống thổi phồng năng lực `lambda(t)`."""
    if isinstance(state_or_tier, int) and not isinstance(state_or_tier, bool):
        clamped = max(0, min(3, state_or_tier))
        return LAMBDA_BY_TIER[clamped]
    key = str(state_or_tier or "").strip()
    if key.isdigit():
        clamped = max(0, min(3, int(key)))
        return LAMBDA_BY_TIER[clamped]
    if key in LAMBDA_BY_STATE:
        return LAMBDA_BY_STATE[key]
    raise ValueError(f"Trạng thái hoặc tầng gợi ý không hợp lệ: '{state_or_tier}'.")


def _strip_comments_and_whitespace_fallback(code: str) -> list[str]:
    """Loại bỏ chú thích `#...` (ngoài chuỗi nháy) và khoảng trắng thừa."""
    cleaned_lines: list[str] = []
    for raw_line in str(code or "").splitlines():
        in_single = False
        in_double = False
        escaped = False
        cut_idx = len(raw_line)
        for idx, ch in enumerate(raw_line):
            if escaped:
                escaped = False
                continue
            if ch == "\\":
                escaped = True
                continue
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            elif ch == "#" and not in_single and not in_double:
                cut_idx = idx
                break
        line = re.sub(r"\s+", " ", raw_line[:cut_idx]).strip()
        if line:
            cleaned_lines.append(line)
    return cleaned_lines


def is_plausible_python_attempt(code: str) -> bool:
    """
    Kiểm tra bài nộp `ESSAY_CODE` có thực sự là mã Python (kể cả mã đang lỗi cú pháp dở dang)
    chứ KHÔNG phải văn xuôi tiếng Việt chat xin gợi ý như `'thầy ơi gợi ý đi'` (`SOC-02`).
    """
    lines = _strip_comments_and_whitespace_fallback(code)
    non_pass = [ln for ln in lines if ln not in ("pass", "...")]
    if not non_pass:
        return False

    joined = "\n".join(non_pass)
    try:
        tree = ast.parse(joined, mode="exec")
        exec_stmts = _count_ast_executable_stmts(tree.body)
        if exec_stmts <= 0:
            return False
        # Chặn trường hợp học sinh chỉ gõ 1 từ đơn vô nghĩa dạng `ast.Expr(ast.Name('help'))`
        if (
            len(tree.body) == 1
            and isinstance(tree.body[0], ast.Expr)
            and isinstance(tree.body[0].value, ast.Name)
        ):
            return False
        return True
    except SyntaxError:
        # Xóa chuỗi nháy hợp lệ trước khi đo tỷ lệ văn xuôi tiếng Việt ngoài chuỗi
        unquoted = _QUOTED_LITERAL_RE.sub("''", joined)
        if _CHAT_PLEA_PHRASE_RE.search(unquoted):
            return False
        diacritic_words = _VI_DIACRITIC_WORD_RE.findall(unquoted)
        if len(diacritic_words) >= 2:
            return False
        if not _MIN_PYTHON_CONSTRUCT_RE.search(unquoted):
            return False
        return True


def _count_ast_executable_stmts(stmts: list[ast.stmt]) -> int:
    """Đếm số câu lệnh thực thi thực chất trong danh sách AST stmt (bỏ `pass` và docstring)."""
    count = 0
    for node in stmts:
        if isinstance(node, ast.Pass):
            continue
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body_exec = _count_ast_executable_stmts(node.body)
            if body_exec > 0:
                count += 1 + body_exec
            continue
        count += 1
    return count


def compute_ast_structural_hash(
    code: str,
    ast_features: Optional[ASTFeatures] = None,
) -> tuple[str, int, bool]:
    """
    Tính dấu vân tay cấu trúc AST bất biến với khoảng trắng & chú thích:
    Trả về `(structural_hash, executable_stmt_count, parsed_ok)`.
    """
    raw = str(code or "")
    if raw.strip():
        try:
            tree = ast.parse(raw, mode="exec")
            dump_str = ast.dump(tree, include_attributes=False)
            h = hashlib.sha256(dump_str.encode("utf-8")).hexdigest()
            exec_cnt = _count_ast_executable_stmts(tree.body)
            return h, exec_cnt, True
        except SyntaxError:
            lines = _strip_comments_and_whitespace_fallback(raw)
            non_pass_lines = [ln for ln in lines if ln != "pass"]
            joined = "\n".join(lines)
            h = "SYNTAX:" + hashlib.sha256(joined.encode("utf-8")).hexdigest()
            if not is_plausible_python_attempt(raw):
                return h, 0, False
            return h, len(non_pass_lines), False

    if ast_features is not None and ast_features.ast_structural_hash:
        return (
            str(ast_features.ast_structural_hash),
            int(ast_features.stmt_count),
            True,
        )
    return "", 0, False


def compute_ast_edit_delta(
    prev_code: str,
    new_code: str,
    prev_ast_hash: str = "",
    new_ast_features: Optional[ASTFeatures] = None,
) -> tuple[bool, int, str]:
    """So sánh biến đổi cấu trúc AST giữa hai lần nộp mã (`AST Edit-Delta`)."""
    prev_str = str(prev_code or "")
    new_str = str(new_code or "")

    if not is_plausible_python_attempt(new_str):
        new_hash, _, _ = compute_ast_structural_hash(new_str, new_ast_features)
        return False, 0, new_hash

    new_hash, new_stmts, _ = compute_ast_structural_hash(new_str, new_ast_features)
    if new_stmts <= 0:
        return False, 0, new_hash

    if prev_str.strip():
        prev_hash, _, _ = compute_ast_structural_hash(prev_str)
    elif prev_ast_hash:
        prev_hash = str(prev_ast_hash)
    else:
        return True, 1, new_hash

    if prev_hash == new_hash:
        return False, 0, new_hash
    return True, 1, new_hash


def canonicalize_short_answer(answer: Any) -> str:
    """Chuẩn hóa câu trả lời ngắn (cắt khoảng trắng, hạ chữ thường, tương đương số học kể cả 12,5)."""
    if isinstance(answer, Mapping):
        raw = str(answer.get("answer") or answer.get("value") or "")
    else:
        raw = str(answer or "")
    cleaned = re.sub(r"\s+", " ", raw.strip()).lower()
    if not cleaned:
        return ""
    num_candidate = (
        cleaned.replace(",", ".")
        if ("." not in cleaned and re.match(r"^[+-]?\d+,\d+$", cleaned))
        else cleaned
    )
    if "," not in num_candidate:
        try:
            val = float(num_candidate)
            if math.isfinite(val):
                if val.is_integer():
                    return f"num:{int(val)}"
                return f"num:{val:.6f}".rstrip("0").rstrip(".")
        except ValueError:
            pass
    return f"str:{cleaned}"


def _extract_mcq_choice(payload: Any) -> str:
    if isinstance(payload, Mapping):
        raw = str(payload.get("choice") or payload.get("answer") or "")
    else:
        raw = str(payload or "")
    cleaned = raw.strip().upper()
    if (
        cleaned
        and cleaned[0] in ("A", "B", "C", "D")
        and (len(cleaned) == 1 or cleaned[1] in (".", ")", ":", " "))
    ):
        return cleaned[0]
    return ""


def _parse_bool_value(val: Any) -> Optional[bool]:
    if isinstance(val, bool):
        return val
    if val is None:
        return None
    s = str(val).strip().lower()
    if s in ("true", "đúng", "dung", "đ", "d", "1", "yes"):
        return True
    if s in ("false", "sai", "s", "0", "no"):
        return False
    return None


def _extract_tf_map(payload: Any) -> dict[str, bool]:
    if not isinstance(payload, Mapping):
        return {}
    source = (
        payload.get("answers")
        if isinstance(payload.get("answers"), Mapping)
        else payload
    )
    result: dict[str, bool] = {}
    for k in ("a", "b", "c", "d"):
        raw_v = source.get(k) if k in source else source.get(k.upper())
        parsed = _parse_bool_value(raw_v)
        if parsed is not None:
            result[k] = parsed
    return result


def _extract_code_text(payload: Any) -> str:
    if isinstance(payload, Mapping):
        return str(
            payload.get("code")
            or payload.get("student_code")
            or payload.get("source_code")
            or ""
        )
    return str(payload or "")


class SocraticStateMachine:
    """
    Máy trạng thái Socratic 3 Tầng (`S0–S6`) với Cổng cưỡng bức thử nghiệm:
    - Chặn 100% việc nhảy cóc `S0 -> S2 -> S4 -> S6` khi chưa có nỗ lực sửa bài thực chất.
    - Chặn 100% văn xuôi chat tiếng Việt giả dạng mã lỗi cú pháp (`NON_CODE_TEXT_REJECTED`).
    - Chặn 100% gian lận Ping-Pong `A -> B -> A` qua lịch sử `seen_ast_hashes` / `seen_answer_signatures`.
    """

    def validate_attempt_gate(
        self,
        session: HintSessionState,
        public_item: PublicItemDTO,
        submission_payload: Any,
        secret: Optional[SecretEnvelope] = None,
        ast_features: Optional[ASTFeatures] = None,
    ) -> GateDecision:
        if session.state in TERMINAL_STATES:
            return GateDecision(
                allowed=False,
                ast_delta=0,
                reason_code="SESSION_TERMINAL",
                encouraging_message=(
                    "Phiên làm bài cho câu hỏi này đã kết thúc. "
                    "Em hãy bấm 'Làm ngay 1 bài tương đương' hoặc chuyển sang câu tiếp theo nhé!"
                ),
            )

        qtype = public_item.loai_cau_hoi
        is_first_attempt = session.attempt_count == 0 or session.state == S0_UNATTEMPTED
        requires_delta = session.state in (S2_TIER1_SHOWN, S4_TIER2_SHOWN)
        seen_sigs = set(session.seen_answer_signatures or [])
        seen_hashes = set(session.seen_ast_hashes or [])
        if session.last_ast_hash:
            seen_hashes.add(session.last_ast_hash)

        if qtype == "MCQ":
            choice = _extract_mcq_choice(submission_payload)
            if not choice:
                return GateDecision(
                    allowed=False,
                    ast_delta=0,
                    reason_code="EMPTY_ATTEMPT",
                    encouraging_message=(
                        "Em hãy chọn một phương án (A, B, C hoặc D) theo suy nghĩ của mình trước khi kiểm tra nhé!"
                    ),
                )
            sig = f"mcq:{choice}"
            if not is_first_attempt:
                prev_choice = _extract_mcq_choice(session.last_attempt_payload)
                if requires_delta and choice == prev_choice:
                    return GateDecision(
                        allowed=False,
                        ast_delta=0,
                        reason_code="NO_MCQ_CHANGE",
                        encouraging_message=(
                            f"Em vừa nộp lại đúng phương án **{choice}** như lần trước. "
                            "Hãy đọc kỹ gợi ý vừa rồi và thử chọn một phương án khác hợp lý hơn nhé!"
                        ),
                        answer_signature=sig,
                    )
                if sig in seen_sigs:
                    return GateDecision(
                        allowed=False,
                        ast_delta=0,
                        reason_code="PING_PONG_ATTEMPT",
                        encouraging_message=(
                            f"Phương án **{choice}** đã được em thử ở lượt trước. "
                            "Hãy suy luận để thử một phương án mới chưa chọn nhé!"
                        ),
                        answer_signature=sig,
                    )
            return GateDecision(
                allowed=True,
                ast_delta=1,
                reason_code="OK",
                encouraging_message="Đã ghi nhận lựa chọn của em!",
                answer_signature=sig,
            )

        if qtype == "TRUE_FALSE":
            tf_map = _extract_tf_map(submission_payload)
            if set(tf_map.keys()) != {"a", "b", "c", "d"}:
                return GateDecision(
                    allowed=False,
                    ast_delta=0,
                    reason_code="INCOMPLETE_TF",
                    encouraging_message=(
                        "Em hãy chọn Đúng/Sai cho đầy đủ cả 4 mệnh đề (a, b, c, d) trước khi nộp bài nhé!"
                    ),
                )
            sig = "tf:" + ",".join(f"{k}={int(tf_map[k])}" for k in ("a", "b", "c", "d"))
            if not is_first_attempt:
                if requires_delta:
                    prev_map = _extract_tf_map(session.last_attempt_payload)
                    if secret is not None and secret.tf_truth_map:
                        wrong_keys = [
                            k
                            for k in ("a", "b", "c", "d")
                            if k in secret.tf_truth_map
                            and prev_map.get(k) != secret.tf_truth_map[k]
                        ]
                        if wrong_keys and not any(
                            tf_map.get(k) != prev_map.get(k) for k in wrong_keys
                        ):
                            return GateDecision(
                                allowed=False,
                                ast_delta=0,
                                reason_code="NO_WRONG_TF_CHANGE",
                                encouraging_message=(
                                    "Các mệnh đề em đang làm sai ở lần trước vẫn chưa được thay đổi. "
                                    "Hãy rà soát lại từng ý theo gợi ý và điều chỉnh ít nhất 1 mệnh đề chưa đúng nhé!"
                                ),
                                answer_signature=sig,
                            )
                    elif tf_map == prev_map:
                        return GateDecision(
                            allowed=False,
                            ast_delta=0,
                            reason_code="NO_WRONG_TF_CHANGE",
                            encouraging_message=(
                                "Em chưa thay đổi nhận định nào so với lần nộp trước. "
                                "Hãy thử điều chỉnh ít nhất 1 mệnh đề theo gợi ý nhé!"
                            ),
                            answer_signature=sig,
                        )
                if sig in seen_sigs:
                    return GateDecision(
                        allowed=False,
                        ast_delta=0,
                        reason_code="PING_PONG_ATTEMPT",
                        encouraging_message=(
                            "Tổ hợp Đúng/Sai này trùng với một lần thử trước đó của em. "
                            "Hãy phân tích kỹ hơn để thử một tổ hợp mới nhé!"
                        ),
                        answer_signature=sig,
                    )
            return GateDecision(
                allowed=True,
                ast_delta=1,
                reason_code="OK",
                encouraging_message="Đã ghi nhận đầy đủ 4 mệnh đề Đúng/Sai của em!",
                answer_signature=sig,
            )

        if qtype == "SHORT_ANSWER":
            canon = canonicalize_short_answer(submission_payload)
            if not canon:
                return GateDecision(
                    allowed=False,
                    ast_delta=0,
                    reason_code="EMPTY_ATTEMPT",
                    encouraging_message=(
                        "Em hãy nhập câu trả lời ngắn của mình (giá trị số hoặc kết quả in ra) trước khi gửi nhé!"
                    ),
                )
            if not is_first_attempt:
                prev_canon = canonicalize_short_answer(session.last_attempt_payload)
                if requires_delta and canon == prev_canon:
                    return GateDecision(
                        allowed=False,
                        ast_delta=0,
                        reason_code="NO_SHORT_ANSWER_CHANGE",
                        encouraging_message=(
                            "Kết quả mới vẫn trùng với lần nộp trước của em. "
                            "Hãy tính lại từng bước theo gợi ý rồi nhập kết quả đã chỉnh sửa nhé!"
                        ),
                        answer_signature=canon,
                    )
                if canon in seen_sigs:
                    return GateDecision(
                        allowed=False,
                        ast_delta=0,
                        reason_code="PING_PONG_ATTEMPT",
                        encouraging_message=(
                            "Đáp án này đã được em thử ở lượt trước. "
                            "Hãy kiểm tra lại phép tính để nhập kết quả mới nhé!"
                        ),
                        answer_signature=canon,
                    )
            return GateDecision(
                allowed=True,
                ast_delta=1,
                reason_code="OK",
                encouraging_message="Đã ghi nhận câu trả lời ngắn của em!",
                answer_signature=canon,
            )

        # ESSAY_CODE: kiểm tra mã Python hợp lệ (chặn văn xuôi chat tiếng Việt) + AST Edit-Delta + chống Ping-Pong
        code = _extract_code_text(submission_payload)
        stripped_lines = _strip_comments_and_whitespace_fallback(code)
        non_pass_lines = [ln for ln in stripped_lines if ln not in ("pass", "...")]

        if not non_pass_lines:
            return GateDecision(
                allowed=False,
                ast_delta=0,
                reason_code="NO_EXECUTABLE_STMT",
                encouraging_message=(
                    "Bài làm chưa có câu lệnh Python thực thi nào (chỉ có khoảng trắng, chú thích hoặc `pass`). "
                    "Đừng ngại sai — em hãy viết ít nhất 1 câu lệnh Python đầu tiên rồi chạy thử nhé!"
                ),
            )

        if not is_plausible_python_attempt(code):
            return GateDecision(
                allowed=False,
                ast_delta=0,
                reason_code="NON_CODE_TEXT_REJECTED",
                encouraging_message=(
                    "Ô làm bài chỉ nhận mã lệnh Python (không nhận câu chat tiếng Việt). "
                    "Em hãy viết thử ít nhất 1 câu lệnh Python (như gán biến, `if`, `for`, `def` hoặc `print(...)`) để bắt đầu nhé!"
                ),
            )

        new_hash, stmt_count, _ = compute_ast_structural_hash(code, ast_features)
        if stmt_count < 1:
            return GateDecision(
                allowed=False,
                ast_delta=0,
                reason_code="NO_EXECUTABLE_STMT",
                encouraging_message=(
                    "Bài làm chưa có câu lệnh Python thực thi thực chất. "
                    "Em hãy viết ít nhất 1 câu lệnh Python cụ thể để kiểm thử nhé!"
                ),
                new_ast_hash=new_hash,
            )

        if not is_first_attempt:
            prev_code = _extract_code_text(session.last_attempt_payload)
            changed, delta, computed_hash = compute_ast_edit_delta(
                prev_code=prev_code,
                new_code=code,
                prev_ast_hash=session.last_ast_hash,
                new_ast_features=ast_features,
            )
            if not changed and requires_delta:
                return GateDecision(
                    allowed=False,
                    ast_delta=0,
                    reason_code="NO_AST_EDIT_DELTA",
                    encouraging_message=(
                        "Hệ thống nhận thấy cấu trúc lệnh Python của em chưa thay đổi so với lần nộp trước "
                        "(thêm chú thích `#` hay dấu cách chưa sửa được logic). "
                        "Hãy thử chỉnh lại ít nhất một câu lệnh, điều kiện hoặc biểu thức theo gợi ý rồi chạy lại nhé!"
                    ),
                    new_ast_hash=computed_hash,
                )
            if computed_hash and computed_hash in seen_hashes:
                return GateDecision(
                    allowed=False,
                    ast_delta=0,
                    reason_code=(
                        "NO_AST_EDIT_DELTA"
                        if computed_hash == session.last_ast_hash
                        else "PING_PONG_ATTEMPT"
                    ),
                    encouraging_message=(
                        "Mã nguồn này trùng với một phiên bản em đã nộp trước đó (không được quay vòng A -> B -> A). "
                        "Hãy thử phát triển hướng tiếp cận mới để mở khóa gợi ý tiếp theo nhé!"
                    ),
                    new_ast_hash=computed_hash,
                )
            return GateDecision(
                allowed=True,
                ast_delta=max(1, delta),
                reason_code="OK",
                encouraging_message="Tuyệt vời! Em đã điều chỉnh cấu trúc mã nguồn để thử nghiệm lại.",
                new_ast_hash=computed_hash,
            )

        return GateDecision(
            allowed=True,
            ast_delta=1,
            reason_code="OK",
            encouraging_message="Đã tiếp nhận bài làm đầu tiên của em!",
            new_ast_hash=new_hash,
        )

    def apply_graded_attempt(
        self,
        session: HintSessionState,
        public_item: PublicItemDTO,
        submission_payload: Any,
        diagnosis: DeterministicErrorDiagnosisPacket,
        secret: Optional[SecretEnvelope] = None,
    ) -> tuple[HintSessionState, GateDecision]:
        decision = self.validate_attempt_gate(
            session=session,
            public_item=public_item,
            submission_payload=submission_payload,
            secret=secret,
            ast_features=diagnosis.ast_features,
        )
        if not decision.allowed:
            return session, decision

        session.attempt_count += 1
        session.last_attempt_payload = submission_payload
        if decision.new_ast_hash:
            session.last_ast_hash = decision.new_ast_hash
            if decision.new_ast_hash not in session.seen_ast_hashes:
                session.seen_ast_hashes.append(decision.new_ast_hash)
        if decision.answer_signature:
            if decision.answer_signature not in session.seen_answer_signatures:
                session.seen_answer_signatures.append(decision.answer_signature)
        session.last_diagnosis = diagnosis
        session.updated_at = utc_now_iso()

        is_solved = (
            diagnosis.raw_score >= 1.0 - 1e-9
            and not diagnosis.gaming_suspected
            and str(diagnosis.status).upper() in ("PASS", "CORRECT", "")
        )

        if is_solved:
            if session.highest_tier_unlocked <= 0:
                session.state = S_SOLVED_INDEPENDENT
            elif session.highest_tier_unlocked == 1:
                session.state = S_SOLVED_TIER1
            else:
                session.state = S_SOLVED_TIER2
        else:
            if session.state == S0_UNATTEMPTED:
                session.state = S1_ELIGIBLE_TIER1
            elif session.state == S2_TIER1_SHOWN:
                session.state = S3_ELIGIBLE_TIER2
            elif session.state == S4_TIER2_SHOWN:
                session.state = S5_ELIGIBLE_TIER3

        return session, decision

    def can_request_hint(
        self, session: HintSessionState, target_tier: int
    ) -> tuple[bool, str]:
        tier = int(target_tier)
        if tier not in (1, 2, 3):
            return False, f"Tầng gợi ý không hợp lệ: {tier}. Chỉ hỗ trợ Tầng 1, 2 hoặc 3."

        if session.state in TERMINAL_STATES:
            return False, "Câu hỏi này đã hoàn thành hoặc đã mở lời giải Tầng 3."

        if tier == 1:
            if session.state == S1_ELIGIBLE_TIER1:
                return True, "Đủ điều kiện mở gợi ý Tầng 1."
            if session.state == S0_UNATTEMPTED:
                return (
                    False,
                    "Em hãy tự thử nộp bài làm đầu tiên trước khi mở Gợi ý Tầng 1 nhé! "
                    "Tự thử nghiệm bước đầu giúp em ghi nhớ kiến thức lâu hơn rất nhiều.",
                )
            return False, "Gợi ý Tầng 1 đã được mở trong phiên này."

        if tier == 2:
            if session.state == S3_ELIGIBLE_TIER2:
                return True, "Đủ điều kiện mở gợi ý Tầng 2."
            if session.state in (S0_UNATTEMPTED, S1_ELIGIBLE_TIER1):
                return (
                    False,
                    "Hãy hoàn thành lần thử đầu và xem Gợi ý Tầng 1 trước khi chuyển sang Tầng 2 nhé!",
                )
            if session.state == S2_TIER1_SHOWN:
                return (
                    False,
                    "Trước khi mở Gợi ý Tầng 2, em hãy thử chỉnh sửa bài làm dựa trên Gợi ý Tầng 1 và nộp lại 1 lần nhé!",
                )
            return False, "Gợi ý Tầng 2 đã được mở trong phiên này."

        if session.state == S5_ELIGIBLE_TIER3:
            return True, "Đủ điều kiện mở lời giải Tầng 3 đã kiểm chứng."
        if session.state == S4_TIER2_SHOWN:
            return (
                False,
                "Em đã có khung gợi ý Tầng 2 rồi! Hãy thử tự sửa bài và nộp lại thêm 1 lần nữa trước khi mở lời giải Tầng 3 nhé "
                "(hoặc em có thể hỏi tối đa 2 câu khái niệm SGK ngay tại đây).",
            )
        return (
            False,
            "Lời giải chi tiết Tầng 3 chỉ mở sau khi em đã trải qua Gợi ý Tầng 1, Tầng 2 và thực hiện đủ 2 lần chỉnh sửa thực chất.",
        )

    def unlock_hint_tier(
        self, session: HintSessionState, target_tier: int
    ) -> HintSessionState:
        ok, msg = self.can_request_hint(session, target_tier)
        if not ok:
            raise StateTransitionError(msg)

        tier = int(target_tier)
        if tier == 1:
            session.state = S2_TIER1_SHOWN
        elif tier == 2:
            session.state = S4_TIER2_SHOWN
        else:
            session.state = S6_TIER3_VERIFIED_REVEAL

        session.highest_tier_unlocked = max(session.highest_tier_unlocked, tier)
        session.updated_at = utc_now_iso()
        return session

    def can_ask_conceptual_question(
        self, session: HintSessionState
    ) -> tuple[bool, str]:
        if session.state != S4_TIER2_SHOWN:
            return (
                False,
                "Hỏi đáp làm rõ khái niệm SGK chỉ mở ở trạng thái sau Gợi ý Tầng 2 (`S4_TIER2_SHOWN`).",
            )
        if session.conceptual_questions_used >= MAX_CONCEPTUAL_QUESTIONS:
            return (
                False,
                f"Em đã sử dụng hết {MAX_CONCEPTUAL_QUESTIONS} lượt hỏi khái niệm SGK ở Tầng 2. "
                "Bây giờ hãy áp dụng kiến thức vừa trao đổi để tự chỉnh sửa và nộp bài thử lại nhé!",
            )
        return True, "Đủ điều kiện hỏi khái niệm SGK."

    def record_conceptual_question_used(
        self, session: HintSessionState
    ) -> HintSessionState:
        ok, msg = self.can_ask_conceptual_question(session)
        if not ok:
            raise StateTransitionError(msg)
        session.conceptual_questions_used += 1
        session.updated_at = utc_now_iso()
        session.state = S4_TIER2_SHOWN
        return session


__all__ = [
    "ALL_STATES",
    "GateDecision",
    "LAMBDA_BY_STATE",
    "LAMBDA_BY_TIER",
    "MAX_CONCEPTUAL_QUESTIONS",
    "S0_UNATTEMPTED",
    "S1_ELIGIBLE_TIER1",
    "S2_TIER1_SHOWN",
    "S3_ELIGIBLE_TIER2",
    "S4_TIER2_SHOWN",
    "S5_ELIGIBLE_TIER3",
    "S6_TIER3_VERIFIED_REVEAL",
    "S_SOLVED_INDEPENDENT",
    "S_SOLVED_TIER1",
    "S_SOLVED_TIER2",
    "SocraticStateMachine",
    "StateTransitionError",
    "TERMINAL_STATES",
    "_extract_code_text",
    "_extract_mcq_choice",
    "_extract_tf_map",
    "canonicalize_short_answer",
    "compute_ast_edit_delta",
    "compute_ast_structural_hash",
    "is_plausible_python_attempt",
    "lambda_for_state",
]

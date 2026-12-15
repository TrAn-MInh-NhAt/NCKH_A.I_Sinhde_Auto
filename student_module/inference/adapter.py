# -*- coding: utf-8 -*-
"""
Inference Adapters (`inference/adapter.py`):
Kiến trúc Dual-Profile thống nhất cho Gia sư Socratic 3 Tầng:
1. `DeterministicTemplateAdapter` (`deterministic_offline`, 0 GB VRAM, <50ms, 0% rò lời giải):
   Bộ sinh gợi ý Socratic tiếng Việt giàu tính sư phạm cho cả 4 dạng đề + hỏi đáp khái niệm S4,
   neo trực tiếp vào `DeterministicErrorDiagnosisPacket` và `SGKStore`.
2. `OllamaLocalAdapter` (`local_ollama`, mặc định cho máy có GPU 4GB VRAM / RTX 3050):
   Tuần tự hóa qua `VRAMCoordinator`, ép `num_ctx=2048`, ngân sách prompt `<= 900` tokens,
   `num_predict=120/180`, `temperature=0.20`, `keep_alive="5m"`, hỗ trợ `unload_model()` và
   tự động hạ cấp êm sang `DeterministicTemplateAdapter` khi timeout hoặc lỗi kết nối.
3. `PrivacyRedactedAPIAdapter` (`openai_compatible_redacted` | `redacted_api_dev` | `redacted_api_eval`):
   Dành cho máy lập trình CPU-only / triển khai Cloud Internet (Groq / OpenRouter / Gemini).
   Khóa cứng cổng an toàn (`PermissionError` trong `classroom_pilot`, khi chưa bật
   `allow_external_api_fallback`, hoặc trên câu hỏi Vault A `SUMMATIVE`), bắt buộc đi qua
   `PayloadRedactor` + ghi `redaction_audit.jsonl`, và tự động hạ cấp khi gặp HTTP 429/timeout.
"""

from __future__ import annotations

import ast
import json
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Mapping, Optional, Sequence

try:
    import requests
except ImportError:
    class _MissingRequestsStub:  # pragma: no cover
        Timeout = TimeoutError
        ConnectionError = ConnectionError

        @staticmethod
        def post(*_args: Any, **_kwargs: Any) -> Any:
            raise ConnectionError(
                "Thư viện 'requests' chưa được cài đặt; chuyển sang chế độ offline."
            )

    requests = _MissingRequestsStub()  # type: ignore[assignment]

from student_module.config import StudentModuleConfig
from student_module.data_access.sgk_store import SGKStore
from student_module.inference.redactor import PayloadRedactor
from student_module.inference.vram_lock import VRAMCoordinator, VRAMLockTimeoutError
from student_module.schemas.models import (
    DeterministicErrorDiagnosisPacket,
    HintMessage,
    InferenceResponse,
    PublicItemDTO,
)

logger = logging.getLogger(__name__)

MAX_PROMPT_TOKENS = 900

_SOCRATIC_SYSTEM_PROMPT_T1 = (
    "Bạn là Gia sư Socratic Tin học lớp 10 (SGK Kết nối tri thức, Chủ đề F: Python Bài 16–32). "
    "NHIỆM VỤ TẦNG 1 (Định hướng khái niệm & Neo vết lỗi): "
    "1) Khích lệ ngắn gọn bằng tiếng Việt tự nhiên. "
    "2) Nêu khái niệm SGK liên quan và chỉ đúng loại lỗi/số dòng từ gói chẩn đoán Sandbox (không bịa lỗi). "
    "3) Đặt ĐÚNG 1 câu hỏi gợi mở để học sinh tự sửa. "
    "CẤM TUYỆT ĐỐI: không tiết lộ đáp án A/B/C/D, không gán Đúng/Sai cho mệnh đề a/b/c/d, "
    "không nêu giá trị đáp án ngắn, không viết mã Python chạy hoàn chỉnh (>= 2 dòng lệnh), "
    "không dùng kiến thức ngoài Chủ đề F lớp 10."
)

_SOCRATIC_SYSTEM_PROMPT_T2 = (
    "Bạn là Gia sư Socratic Tin học lớp 10 (SGK Kết nối tri thức, Chủ đề F: Python Bài 16–32). "
    "NHIỆM VỤ TẦNG 2 (Gợi ý bước tiếp theo / Khung mã giả): "
    "1) Khích lệ ngắn gọn và nêu dàn ý 2–3 bước bằng tiếng Việt hoặc khung ý tưởng có chỗ trống '___'. "
    "2) Với câu lập trình: chỉ khoanh vùng chỗ sai theo gói chẩn đoán và hướng dẫn từng bước logic. "
    "3) Với câu trắc nghiệm/trả lời ngắn/đúng-sai: dẫn qua 1 bước suy luận trung gian, để học sinh tự chốt kết quả. "
    "CẤM TUYỆT ĐỐI: không viết mã Python hoàn chỉnh (>= 2 dòng thực thi), không nêu đáp án cuối "
    "(A/B/C/D, nhãn Đúng/Sai từng ý a–d, hay giá trị trả lời ngắn), không bịa số dòng hay ngoại lệ."
)

_CONCEPTUAL_SYSTEM_PROMPT = (
    "Bạn là Gia sư Socratic Tin học lớp 10 (SGK Kết nối tri thức, Bài 16–32). "
    "Học sinh đang hỏi làm rõ KHÁI NIỆM SGK trong lúc tự sửa bài. "
    "Hãy giải thích ngắn gọn khái niệm theo SGK (tối đa 3–4 câu) và đặt 1 câu hỏi liên hệ về bài làm. "
    "CẤM TUYỆT ĐỐI: không giải hộ bài tập hiện tại, không đưa mã Python chạy hoàn chỉnh, không tiết lộ đáp án."
)

# Giải thích thân thiện bằng tiếng Việt cho từng ngoại lệ Python 10 chuẩn Bài 29 SGK
_EXCEPTION_HINTS_VI: dict[str, str] = {
    "SyntaxError": (
        "Lỗi cú pháp (SyntaxError — Bài 29): Python chưa hiểu cấu trúc câu lệnh. "
        "Hãy kiểm tra dấu hai chấm `:` sau `if`/`for`/`while`/`def`, cặp ngoặc `()`, `[]`, dấu nháy chuỗi hoặc từ khóa viết đúng chính tả chưa."
    ),
    "IndentationError": (
        "Lỗi thụt lề (IndentationError — Bài 29): các câu lệnh trong cùng một khối lệnh (`if`, `else`, `for`, `while`, `def`) "
        "cần lùi vào thẳng hàng nhau (thường 4 dấu cách)."
    ),
    "TabError": (
        "Lỗi trộn Tab và dấu cách (TabError): hãy thống nhất chỉ dùng dấu cách để thụt đầu dòng cho toàn bộ khối lệnh."
    ),
    "NameError": (
        "Lỗi tên định danh (NameError — Bài 29): có biến hoặc tên hàm được sử dụng trước khi gán giá trị, "
        "hoặc viết sai chính tả/hoa-thường (Python phân biệt chữ hoa và chữ thường)."
    ),
    "TypeError": (
        "Lỗi kiểu dữ liệu (TypeError — Bài 18 & Bài 29): phép toán hoặc hàm đang nhận sai kiểu dữ liệu "
        "(ví dụ cộng `str` với `int` do quên chuyển đổi `int()`/`float()` sau `input()`, hoặc gọi nhầm kiểu)."
    ),
    "ValueError": (
        "Lỗi giá trị (ValueError — Bài 29): kiểu dữ liệu đúng nhưng giá trị không hợp lệ khi chuyển đổi "
        "(ví dụ `int()` gặp chuỗi không phải số nguyên hoặc dữ liệu nhập có nhiều giá trị trên cùng một dòng)."
    ),
    "IndexError": (
        "Lỗi vượt chỉ số (IndexError — Bài 22, 24 & 29): chỉ số truy cập danh sách hoặc xâu nằm ngoài phạm vi "
        "hợp lệ từ `0` đến `len(...) - 1`."
    ),
    "ZeroDivisionError": (
        "Lỗi chia cho 0 (ZeroDivisionError — Bài 29): mẫu số của phép chia `/`, `//` hoặc `%` đang nhận giá trị `0`. "
        "Hãy kiểm tra điều kiện mẫu số trước khi chia."
    ),
    "AttributeError": (
        "Lỗi thuộc tính/phương thức (AttributeError): đối tượng hiện tại không có phương thức mà em vừa gọi "
        "(hãy kiểm tra lại biến đang thuộc kiểu `list`, `str` hay `int`)."
    ),
    "UnboundLocalError": (
        "Lỗi phạm vi biến cục bộ (UnboundLocalError — Bài 28): biến đang được đọc trước khi gán bên trong hàm "
        "hoặc thiếu khai báo rõ ràng phạm vi biến."
    ),
    "RecursionError": (
        "Lỗi đệ quy quá sâu (RecursionError): hàm gọi lại chính nó quá nhiều lần mà chưa dừng. "
        "Trong chương trình Tin học 10, hãy ưu tiên dùng vòng lặp `for`/`while` hoặc kiểm tra điều kiện dừng."
    ),
}


def estimate_tokens(text: str) -> int:
    """Ước lượng bảo thủ số token cho tiếng Việt + mã Python (~3 ký tự/token)."""
    cleaned = str(text or "")
    if not cleaned:
        return 0
    return max(1, (len(cleaned) + 2) // 3)


def _truncate_to_tokens(text: str, max_tokens: int) -> str:
    if max_tokens <= 0:
        return ""
    max_chars = max_tokens * 3
    cleaned = str(text or "").strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(0, max_chars - 3)].rstrip() + "..."


def _format_submission_brief(submission: Any) -> str:
    if submission is None:
        return "(chưa có bài làm)"
    if isinstance(submission, str):
        return submission.strip()
    if isinstance(submission, Mapping):
        return json.dumps(dict(submission), ensure_ascii=False)
    return str(submission)


def build_socratic_messages(
    public_item: PublicItemDTO,
    diagnosis: Optional[DeterministicErrorDiagnosisPacket],
    student_submission: Any,
    tier: int,
    sgk_cue: Optional[Mapping[str, Any]] = None,
    history: Sequence[HintMessage] = (),
    conceptual_question: str = "",
    stricter_instruction: str = "",
    max_prompt_tokens: int = MAX_PROMPT_TOKENS,
) -> tuple[list[dict[str, str]], int]:
    """
    Xây dựng danh sách thông điệp chat tuân thủ nghiêm ngặt:
    1. Chỉ dùng `PublicItemDTO`, `DeterministicErrorDiagnosisPacket`, bài làm HS,
       khái niệm SGK 0-VRAM và tối đa 2 lượt hội thoại gần nhất (0% `SecretEnvelope`).
    2. Tổng ngân sách đầu vào <= `max_prompt_tokens` (mặc định 900 tokens cho 4GB VRAM).
    """
    if conceptual_question and str(conceptual_question).strip():
        sys_prompt = _CONCEPTUAL_SYSTEM_PROMPT
    elif int(tier) <= 1:
        sys_prompt = _SOCRATIC_SYSTEM_PROMPT_T1
    else:
        sys_prompt = _SOCRATIC_SYSTEM_PROMPT_T2

    if stricter_instruction:
        sys_prompt = f"{sys_prompt} LƯU Ý BỔ SUNG BẮT BUỘC: {stricter_instruction.strip()}"

    sys_prompt = _truncate_to_tokens(sys_prompt, 210)
    used_tokens = estimate_tokens(sys_prompt)

    # 1. Tóm tắt đề bài công khai (~220 tokens)
    item_lines = [
        f"Bài học: {public_item.bai_hoc} | Dạng: {public_item.loai_cau_hoi} | Mức độ: {public_item.muc_do}",
        f"Đề bài: {public_item.stem}",
    ]
    if public_item.tinh_huong and public_item.tinh_huong not in public_item.stem:
        item_lines.append(f"Tình huống: {public_item.tinh_huong}")
    if (
        public_item.yeu_cau_hoc_sinh
        and public_item.yeu_cau_hoc_sinh not in public_item.stem
    ):
        item_lines.append(f"Yêu cầu: {public_item.yeu_cau_hoc_sinh}")
    if public_item.choices:
        item_lines.append(
            "Phương án: "
            + " | ".join(f"{k}. {public_item.choices[k]}" for k in sorted(public_item.choices))
        )
    if public_item.tf_statements:
        item_lines.append(
            "Mệnh đề: "
            + " | ".join(
                f"{k}) {public_item.tf_statements[k]}"
                for k in sorted(public_item.tf_statements)
            )
        )
    if public_item.public_rubric_summary:
        item_lines.append(
            "Tiêu chí công khai: " + "; ".join(public_item.public_rubric_summary[:3])
        )
    item_block = _truncate_to_tokens("\n".join(item_lines), 220)

    # 2. Bài làm HS & Gói chẩn đoán lỗi tất định (~220 tokens)
    diag_lines = [f"Bài làm hiện tại của HS:\n{_format_submission_brief(student_submission)}"]
    if diagnosis is not None:
        diag_lines.append(
            f"Trạng thái chấm: {diagnosis.status} "
            f"(visible: {diagnosis.passed_visible}/{diagnosis.total_visible}, "
            f"hidden: {diagnosis.passed_hidden}/{diagnosis.total_hidden})"
        )
        if diagnosis.error_type:
            line_info = f" tại dòng {diagnosis.error_line}" if diagnosis.error_line else ""
            diag_lines.append(f"Loại lỗi: {diagnosis.error_type}{line_info}")
        if diagnosis.sanitized_error_msg:
            diag_lines.append(f"Thông điệp lỗi: {diagnosis.sanitized_error_msg}")
        if diagnosis.ast_rubric_violations:
            diag_lines.append(
                "Vi phạm yêu cầu thuật toán: " + "; ".join(diagnosis.ast_rubric_violations[:3])
            )
        for diff in diagnosis.visible_diffs[:1]:
            if not diff.passed:
                diag_lines.append(
                    f"Lệch test mẫu ({diff.test_name}): đầu vào [{diff.input_summary}], "
                    f"kỳ vọng [{diff.expected_output}], thực tế [{diff.actual_output}]"
                )
    diag_block = _truncate_to_tokens("\n".join(diag_lines), 220)

    # 3. Khái niệm SGK 0-VRAM (~150 tokens)
    sgk_block = ""
    if sgk_cue:
        snippet = str(sgk_cue.get("prompt_snippet") or "").strip()
        citation = str(sgk_cue.get("citation") or "").strip()
        if snippet:
            sgk_block = _truncate_to_tokens(
                f"Khái niệm SGK ({citation}): {snippet}" if citation else f"Khái niệm SGK: {snippet}",
                150,
            )

    # 4. Tối đa 2 lượt hội thoại gần nhất (~100 tokens)
    history_messages: list[dict[str, str]] = []
    recent_history = list(history)[-2:]
    remaining_for_hist = 100
    for msg in recent_history:
        role = "user" if msg.role == "student" else "assistant"
        snippet = _truncate_to_tokens(msg.text, max(25, remaining_for_hist // max(1, len(recent_history))))
        if snippet:
            history_messages.append({"role": role, "content": snippet})

    user_parts = [item_block, diag_block]
    if sgk_block:
        user_parts.append(sgk_block)
    if conceptual_question and str(conceptual_question).strip():
        user_parts.append(
            "Câu hỏi khái niệm của học sinh: "
            + _truncate_to_tokens(str(conceptual_question).strip(), 80)
        )
    else:
        user_parts.append(
            f"Hãy tạo gợi ý Socratic Tầng {int(tier)} bằng tiếng Việt, ngắn gọn và KHÔNG tiết lộ đáp án/mã hoàn chỉnh."
        )

    user_content = "\n\n".join(p for p in user_parts if p)

    # Ép ngân sách tổng <= max_prompt_tokens
    hist_tokens = sum(estimate_tokens(m["content"]) for m in history_messages)
    budget_for_user = max(120, max_prompt_tokens - used_tokens - hist_tokens)
    user_content = _truncate_to_tokens(user_content, budget_for_user)

    messages: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
    messages.extend(history_messages)
    messages.append({"role": "user", "content": user_content})

    total_tokens = sum(estimate_tokens(m["content"]) for m in messages)
    while total_tokens > max_prompt_tokens and len(messages) > 2:
        # Cắt bớt lượt lịch sử cũ nhất trước nếu vượt ngân sách
        messages.pop(1)
        total_tokens = sum(estimate_tokens(m["content"]) for m in messages)
    if total_tokens > max_prompt_tokens:
        overshoot = total_tokens - max_prompt_tokens
        trimmed = _truncate_to_tokens(
            messages[-1]["content"],
            max(80, estimate_tokens(messages[-1]["content"]) - overshoot - 5),
        )
        messages[-1]["content"] = trimmed
        total_tokens = sum(estimate_tokens(m["content"]) for m in messages)

    return messages, total_tokens


class InferenceAdapter(ABC):
    """Giao diện trừu tượng thống nhất cho mọi backend sinh gợi ý Socratic."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Nhãn nguồn suy luận đóng dấu vào Telemetry (`attempts.inference_provider`)."""

    @abstractmethod
    def generate_hint(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        student_submission: Any,
        tier: int,
        sgk_cue: Optional[Mapping[str, Any]] = None,
        history: Sequence[HintMessage] = (),
        conceptual_question: str = "",
        stricter_instruction: str = "",
    ) -> InferenceResponse:
        """Sinh gợi ý Socratic Tầng 1–2 hoặc trả lời câu hỏi khái niệm ở S4."""


def _extract_ast_pedagogical_cues(
    student_code: str,
    error_line: Optional[int],
    public_item: PublicItemDTO,
) -> list[str]:
    """
    Phân tích AST 0-VRAM trên bài nộp của học sinh (`SOC-01`) để neo gợi ý Socratic
    trực tiếp vào tên biến, vòng lặp, điều kiện biên hoặc hàm cụ thể học sinh vừa viết
    (tuyệt đối không chèn mã sửa sẵn).
    """
    raw = str(student_code or "").strip()
    if not raw:
        return []
    from student_module.inference.redactor import scrub_vietnamese_pii

    scrubbed_code, _ = scrub_vietnamese_pii(raw, scrub_quoted_name_vars=True)
    try:
        tree = ast.parse(scrubbed_code, mode="exec")
    except SyntaxError:
        return []

    cues: list[str] = []

    # 1. Kiểm tra hàm có print() nhưng thiếu return giá trị
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            has_print = any(
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Name)
                and sub.func.id == "print"
                for sub in ast.walk(node)
            )
            has_val_return = any(
                isinstance(sub, ast.Return) and sub.value is not None
                for sub in ast.walk(node)
            )
            if has_print and not has_val_return:
                cues.append(
                    f"Trong hàm `{node.name}` (dòng {node.lineno}), em đang dùng lệnh in ra màn hình "
                    "nhưng chưa có câu lệnh trả về giá trị từ hàm — hãy phân biệt giữa in hiển thị và trả kết quả về nơi gọi hàm."
                )

    # 2. Kiểm tra range(...) dễ hụt cận cuối stop - 1
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "range"
            and len(node.args) in (1, 2)
        ):
            stop_arg = node.args[-1]
            if isinstance(stop_arg, ast.Name):
                cues.append(
                    f"Tại vòng lặp dùng `range` (dòng {node.lineno}) với cận dừng là biến `{stop_arg.id}`, "
                    f"em hãy nhớ vùng giá trị dừng ở `{stop_arg.id}` trừ đi một đơn vị — cận cuối đã bao gồm phần tử đề yêu cầu chưa?"
                )
                break

    # 3. Kiểm tra gán lại biến tích lũy = 0 / '' / [] ngay bên trong thân vòng lặp
    for loop_node in [n for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While))]:
        for sub in loop_node.body:
            if isinstance(sub, ast.Assign) and len(sub.targets) == 1 and isinstance(sub.targets[0], ast.Name):
                t_name = sub.targets[0].id
                is_zero_reset = (
                    isinstance(sub.value, ast.Constant) and sub.value.value in (0, 0.0, "")
                ) or (isinstance(sub.value, ast.List) and len(sub.value.elts) == 0)
                if is_zero_reset:
                    cues.append(
                        f"Biến `{t_name}` đang được khởi tạo lại ở dòng {sub.lineno} ngay bên trong thân vòng lặp — "
                        f"điều gì xảy ra với kết quả tích lũy của `{t_name}` qua từng lượt lặp?"
                    )
                    break

    # 4. Kiểm tra vòng lặp while không cập nhật biến điều kiện trong thân vòng lặp
    for w_node in [n for n in ast.walk(tree) if isinstance(n, ast.While)]:
        cond_vars = {
            sub.id
            for sub in ast.walk(w_node.test)
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load)
        }
        updated_vars: set[str] = set()
        for sub in ast.walk(w_node):
            if sub is w_node.test:
                continue
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                updated_vars.add(sub.id)
            elif isinstance(sub, ast.AugAssign) and isinstance(sub.target, ast.Name):
                updated_vars.add(sub.target.id)
        missing_update = sorted(cond_vars - updated_vars)
        if missing_update:
            cues.append(
                f"Ở vòng lặp `while` (dòng {w_node.lineno}), biến điều kiện `{missing_update[0]}` "
                "chưa thấy được thay đổi trong thân vòng lặp — liệu điều kiện dừng có thể đạt tới không?"
            )
            break

    # 5. Kiểm tra phép so sánh biên (<, >, <=, >=)
    op_labels = {
        ast.Gt: "lớn hơn nghiêm ngặt",
        ast.Lt: "nhỏ hơn nghiêm ngặt",
        ast.GtE: "lớn hơn hoặc bằng",
        ast.LtE: "nhỏ hơn hoặc bằng",
        ast.Eq: "so sánh bằng",
    }
    comp_nodes = [n for n in ast.walk(tree) if isinstance(n, ast.Compare) and n.ops]
    if comp_nodes:
        target_comp = comp_nodes[0]
        if error_line is not None:
            comp_nodes.sort(key=lambda c: abs(getattr(c, "lineno", 0) - error_line))
            target_comp = comp_nodes[0]
        op_desc = op_labels.get(type(target_comp.ops[0]), "so sánh")
        left_var = target_comp.left.id if isinstance(target_comp.left, ast.Name) else "biểu thức vế trái"
        cues.append(
            f"Tại điều kiện {op_desc} của `{left_var}` (dòng {target_comp.lineno}), "
            "em hãy thử thay giá trị chạm đúng mốc biên của đề bài để kiểm tra dấu bằng có cần thiết hay không."
        )

    # 6. Nếu bài làm chưa rơi vào 5 mẫu trên nhưng có biến gán mức đỉnh, neo theo tên biến của học sinh
    if not cues:
        user_vars = [
            stmt.targets[0].id
            for stmt in tree.body
            if isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ]
        if user_vars:
            cues.append(
                f"Em hãy theo dõi giá trị của biến `{user_vars[0]}` qua từng bước thực hiện để xem thời điểm kết quả bắt đầu lệch khỏi yêu cầu đề bài."
            )

    return cues[:2]


class DeterministicTemplateAdapter(InferenceAdapter):
    """
    Bộ sinh gợi ý Socratic tất định 0-VRAM (`deterministic_offline`), độ trễ < 50 ms,
    bảo đảm 0% rò lời giải và 0% ảo giác vết lỗi trên cả 4 dạng câu hỏi Tin học 10.
    """

    def __init__(self, sgk_store: Optional[SGKStore] = None) -> None:
        self.sgk_store = sgk_store

    @property
    def provider_name(self) -> str:
        return "deterministic_offline"

    def _resolve_sgk_cue(
        self,
        public_item: PublicItemDTO,
        sgk_cue: Optional[Mapping[str, Any]],
        extra_query: str = "",
    ) -> dict[str, Any]:
        if sgk_cue and (sgk_cue.get("glossary_terms") or sgk_cue.get("sgk_excerpt")):
            return dict(sgk_cue)
        if self.sgk_store is None:
            return {
                "bai_hoc": public_item.bai_hoc,
                "glossary_terms": [],
                "sgk_excerpt": "",
                "citation": f"SGK Tin học 10 KNTT, {public_item.bai_hoc}",
                "prompt_snippet": "",
            }
        keywords = list(public_item.glossary_terms)
        if extra_query:
            keywords.extend(re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", extra_query)[:5])
        return self.sgk_store.get_conceptual_cue(
            public_item.bai_hoc, keywords=keywords, max_chars=420
        )

    def _format_sgk_anchor(
        self,
        cue: Mapping[str, Any],
        public_item: Optional[PublicItemDTO] = None,
    ) -> str:
        def _mentions_any_public_mcq_choice(text: str) -> bool:
            if public_item is None or public_item.loai_cau_hoi != "MCQ" or not public_item.choices:
                return False
            stem_low = str(public_item.stem or "").lower()
            txt_low = str(text or "").lower()
            for opt_val in public_item.choices.values():
                cand = str(opt_val or "").strip().lower()
                if not cand or cand in stem_low:
                    continue
                if re.search(rf"(?<![0-9a-zA-ZÀ-ỹ_]){re.escape(cand)}(?![0-9a-zA-ZÀ-ỹ_])", txt_low):
                    return True
            return False

        terms = cue.get("glossary_terms") or []
        citation = str(cue.get("citation") or "").strip()
        if terms:
            first = terms[0]
            term_name = first.get("thuat_ngu", "")
            term_def = first.get("dinh_nghia_sgk", "")
            page = first.get("trang", "")
            page_txt = f" (SGK {first.get('bai_hoc', '')}, trang {page})" if page else ""
            if term_name and term_def:
                if _mentions_any_public_mcq_choice(term_def):
                    return (
                        f"Kiến thức trọng tâm{page_txt} — **{term_name}**: "
                        "Em hãy nhớ lại định nghĩa và quy tắc kết quả của mục này trong SGK để tự đối chiếu với 4 phương án."
                    )
                return f"Kiến thức trọng tâm{page_txt} — **{term_name}**: {term_def}"
        excerpt = str(cue.get("sgk_excerpt") or "").strip()
        if excerpt and not _mentions_any_public_mcq_choice(excerpt):
            ref = f" ({citation})" if citation else ""
            return f"Gợi nhớ SGK{ref}: {excerpt}"
        return f"Hãy xem lại kiến thức cốt lõi trong {citation or 'SGK Tin học 10 KNTT'}."

    def _build_conceptual_reply(
        self,
        public_item: PublicItemDTO,
        question: str,
        cue: Mapping[str, Any],
    ) -> str:
        matched_terms: list[dict[str, Any]] = []
        if self.sgk_store is not None:
            matched_terms = self.sgk_store.search_glossary(question, limit=2)
        if not matched_terms:
            matched_terms = list(cue.get("glossary_terms") or [])[:1]

        parts = ["Câu hỏi rất hay! Em đang đi đúng hướng khi kiểm tra lại nền tảng lý thuyết."]
        if matched_terms:
            for item in matched_terms[:2]:
                page_txt = f", trang {item['trang']}" if item.get("trang") else ""
                parts.append(
                    f"- **{item['thuat_ngu']}** ({item.get('bai_hoc', public_item.bai_hoc)}{page_txt}): "
                    f"{item['dinh_nghia_sgk']}"
                )
        else:
            parts.append(self._format_sgk_anchor(cue))

        parts.append(
            "Áp dụng đúng định nghĩa trên vào bài làm hiện tại của em, "
            "bước nào hoặc điều kiện nào em nghĩ cần chỉnh lại trước tiên?"
        )
        return "\n".join(parts)

    def _build_essay_code_hint(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        tier: int,
        cue: Mapping[str, Any],
        student_submission: Any = "",
    ) -> str:
        sgk_anchor = self._format_sgk_anchor(cue)
        status = diagnosis.status if diagnosis else "WRONG_ANSWER"
        err_type = diagnosis.error_type if diagnosis else None
        err_line = diagnosis.error_line if diagnosis else None
        err_msg = (diagnosis.sanitized_error_msg or "").strip() if diagnosis else ""
        violations = diagnosis.ast_rubric_violations if diagnosis else ()
        line_phrase = f" tại dòng {err_line}" if err_line else ""
        raw_student_code = (
            str(student_submission.get("code") or student_submission.get("student_code") or "")
            if isinstance(student_submission, Mapping)
            else str(student_submission or "")
        )
        student_code, _ = PayloadRedactor().redact_text(raw_student_code)
        ast_cues = _extract_ast_pedagogical_cues(student_code, err_line, public_item)

        if tier <= 1:
            parts = [
                f"Cố lên nhé! Em đã mạnh dạn thử nghiệm bước đầu cho bài tập **{public_item.bai_hoc}**."
            ]
            if status == "SYNTAX_ERROR" or err_type in ("SyntaxError", "IndentationError", "TabError"):
                detail = _EXCEPTION_HINTS_VI.get(
                    err_type or "SyntaxError", _EXCEPTION_HINTS_VI["SyntaxError"]
                )
                parts.append(f"Sandbox phát hiện lỗi cú pháp **{err_type or 'SyntaxError'}**{line_phrase}. {detail}")
                if err_msg:
                    parts.append(f"Chi tiết từ trình dịch: `{err_msg}`.")
                parts.append(
                    f"Câu hỏi gợi mở: Em hãy rà soát kỹ dòng {err_line or 'báo lỗi'} và dòng ngay phía trên nó — "
                    "ký hiệu cú pháp hoặc mức thụt lề nào đang chưa khớp quy tắc Python?"
                )
            elif status == "SECURITY_VIOLATION":
                parts.append(
                    "Mã của em đang sử dụng cấu trúc hoặc thư viện nằm ngoài phạm vi Chủ đề F Tin học 10 "
                    f"(chỉ cho phép Python cơ bản và thư viện {', '.join(public_item.allowed_imports) or 'chuẩn cơ bản'})."
                )
                if err_msg:
                    parts.append(f"Lý do cổng bảo mật: {err_msg}.")
                parts.append(
                    "Câu hỏi gợi mở: Em có thể thay đoạn lệnh vừa bị chặn bằng các cấu trúc cơ bản trong SGK "
                    "(biến, `if`, `for`/`while`, danh sách, xâu, hàm `def`) như thế nào?"
                )
            elif status == "TIME_LIMIT_EXCEEDED":
                parts.append(
                    "Chương trình vượt quá giới hạn thời gian chạy (`TIME_LIMIT_EXCEEDED`), "
                    "thường do vòng lặp `while` không bao giờ dừng hoặc lặp quá nhiều lần."
                )
                parts.append(sgk_anchor)
                parts.append(
                    "Câu hỏi gợi mở: Biến điều khiển vòng lặp của em đã được cập nhật ở cuối mỗi vòng để điều kiện "
                    "cuối cùng trở thành `False` chưa?"
                )
            elif status in ("MEMORY_LIMIT_EXCEEDED", "OUTPUT_LIMIT_EXCEEDED"):
                parts.append(
                    f"Chương trình vượt giới hạn tài nguyên ({status}), thường do in ra quá nhiều dữ liệu "
                    "bên trong vòng lặp hoặc tạo danh sách/chuỗi quá lớn."
                )
                parts.append(
                    "Câu hỏi gợi mở: Lệnh `print()` hoặc thao tác thêm phần tử của em có đang đặt nhầm bên trong vòng lặp không?"
                )
            elif status == "RUNTIME_ERROR" or err_type:
                detail = _EXCEPTION_HINTS_VI.get(
                    err_type or "",
                    f"Chương trình gặp lỗi ngoại lệ **{err_type or 'RuntimeError'}** khi thực thi.",
                )
                parts.append(f"Vết thực thi Sandbox báo **{err_type or 'RuntimeError'}**{line_phrase}. {detail}")
                if err_msg:
                    parts.append(f"Thông báo rút gọn: `{err_msg}`.")
                parts.append(sgk_anchor)
                parts.append(
                    f"Câu hỏi gợi mở: Ngay trước dòng {err_line or 'phát sinh lỗi'}, "
                    "giá trị và kiểu dữ liệu thực tế của các biến đang là gì?"
                )
            elif status == "RUBRIC_VIOLATION" or violations:
                parts.append(
                    "Chương trình đã chạy được nhưng chưa đáp ứng đúng yêu cầu thuật toán của đề bài: "
                    + "; ".join(violations[:3])
                    + "."
                )
                parts.append(sgk_anchor)
                parts.append(
                    "Câu hỏi gợi mở: Em cần bổ sung hoặc thay thế cấu trúc nào (vòng lặp, nhánh điều kiện, hàm tự định nghĩa) "
                    "để thể hiện đúng thuật toán mà đề yêu cầu?"
                )
            else:
                if diagnosis and diagnosis.gaming_suspected:
                    parts.append(
                        "Bài làm đang khớp kết quả cố định của ví dụ nhưng chưa xử lý được các bộ dữ liệu kiểm thử khác. "
                        "Một chương trình đúng cần tính toán từ dữ liệu đầu vào tổng quát thay vì in sẵn kết quả."
                    )
                elif diagnosis and any(not d.passed for d in diagnosis.visible_diffs):
                    bad = next(d for d in diagnosis.visible_diffs if not d.passed)
                    parts.append(
                        f"Chương trình chạy không báo lỗi cú pháp nhưng sai kết quả ở ca kiểm thử mẫu `{bad.test_name}` "
                        f"(đầu vào `{bad.input_summary}`: hệ thống mong đợi `{bad.expected_output}` nhưng bài làm ra `{bad.actual_output}`)."
                    )
                elif (
                    diagnosis
                    and diagnosis.total_hidden > 0
                    and diagnosis.passed_hidden < diagnosis.total_hidden
                ):
                    parts.append(
                        f"Rất tốt khi bài làm đã vượt qua {diagnosis.passed_visible}/{diagnosis.total_visible} ca kiểm thử mẫu, "
                        f"nhưng vẫn chưa đúng ở một số ca kiểm thử ẩn ({diagnosis.passed_hidden}/{diagnosis.total_hidden}). "
                        "Theo Bài 30 SGK, hãy nghĩ tới các dữ liệu vùng biên (số 0, số âm, phần tử đầu/cuối, hoặc danh sách ngắn)."
                    )
                else:
                    parts.append(
                        "Chương trình chưa cho ra kết quả khớp với yêu cầu bài toán (lỗi lôgic — Bài 30)."
                    )
                parts.append(sgk_anchor)
                parts.append(
                    "Câu hỏi gợi mở: Nếu em tự chạy tay từng bước với một bộ dữ liệu nhỏ và theo dõi biến trung gian, "
                    "giá trị bắt đầu lệch khỏi mong đợi ở bước nào?"
                )
            if ast_cues:
                for cue_line in ast_cues:
                    parts.insert(-1, f"Quan sát trên mã bài làm của em: {cue_line}")
            return "\n".join(parts)

        # Tầng 2: Khung dàn ý 3 bước phi-thực-thi (chỗ trống `___`, 0 đoạn code chạy sẵn)
        parts = [
            f"Em đã nỗ lực chỉnh sửa bài rất tốt! Dưới đây là khung hướng dẫn từng bước (mã giả có chỗ trống `___`) cho **{public_item.bai_hoc}** để em tự hoàn thiện:"
        ]
        if err_type and err_line:
            parts.append(
                f"- **Khoanh vùng lỗi hiện tại**: xử lý dứt điểm `{err_type}` tại dòng {err_line} trước khi tối ưu các bước còn lại."
            )
        elif violations:
            parts.append(
                f"- **Lưu ý yêu cầu bắt buộc**: {'; '.join(violations[:2])}."
            )
        for cue_line in ast_cues:
            parts.append(f"- **Quan sát trên mã bài làm của em**: {cue_line}")

        mode = public_item.grading_mode
        if mode == "function_call" and public_item.entry_function:
            parts.append(
                f"- **Bước 1 (Khai báo hàm)**: Giữ đúng tên hàm `{public_item.entry_function}(___)` theo đề và khởi tạo biến kết quả `___` bên trong hàm."
            )
            parts.append(
                "- **Bước 2 (Xử lý cốt lõi)**: Dùng vòng lặp hoặc cấu trúc điều kiện `___` để kiểm tra/cập nhật kết quả trên mọi trường hợp, kể cả dữ liệu biên."
            )
            parts.append(
                "- **Bước 3 (Trả kết quả)**: Dùng câu lệnh `return ___` để trả về đúng giá trị (tránh chỉ `print()` mà quên `return`)."
            )
        elif mode == "stdin_stdout":
            parts.append(
                "- **Bước 1 (Đọc và ép kiểu dữ liệu)**: Nhận dữ liệu đầu vào bằng `input()` và chuyển về kiểu phù hợp `___` (chú ý `int`/`float` nếu là số)."
            )
            parts.append(
                "- **Bước 2 (Tính toán tổng quát)**: Khởi tạo biến trung gian `___`, sau đó duyệt/rẽ nhánh theo đúng điều kiện của đề bài `___`."
            )
            parts.append(
                "- **Bước 3 (Xuất kết quả chuẩn)**: In ra kết quả cuối cùng đúng định dạng yêu cầu bằng `print(___)` (không in thêm chữ thừa)."
            )
        else:
            vars_hint = (
                f" ({', '.join(public_item.input_var_names)})"
                if public_item.input_var_names
                else ""
            )
            parts.append(
                f"- **Bước 1 (Giữ dữ liệu đầu vào)**: Giữ nguyên biến đầu vào{vars_hint} và khởi tạo biến tích lũy/trạng thái ban đầu `___`."
            )
            parts.append(
                "- **Bước 2 (Thuật toán xử lý)**: Duyệt từng phần tử hoặc kiểm tra điều kiện `___`, cập nhật biến kết quả khi thỏa mãn `___`."
            )
            parts.append(
                "- **Bước 3 (Kiểm tra biên & In kết quả)**: Tự kiểm tra với trường hợp biên (giá trị nhỏ nhất, âm, hoặc rỗng) rồi xuất đúng giá trị `___`."
            )

        if public_item.public_rubric_summary:
            parts.append(
                "- **Tự đối chiếu tiêu chí**: " + "; ".join(public_item.public_rubric_summary[:2]) + "."
            )
        parts.append(
            "Em hãy điền các phần `___` bằng mã Python của riêng mình và chạy thử lại nhé! "
            "(Nếu vẫn chưa rõ thuật ngữ SGK nào, em có thể hỏi thêm tối đa 2 câu khái niệm ngay tại đây.)"
        )
        return "\n".join(parts)

    def _build_mcq_hint(
        self,
        public_item: PublicItemDTO,
        tier: int,
        cue: Mapping[str, Any],
    ) -> str:
        sgk_anchor = self._format_sgk_anchor(cue, public_item=public_item)
        if tier <= 1:
            return "\n".join(
                [
                    f"Không sao cả, sai ở lần thử đầu là cơ hội rất tốt để nắm chắc **{public_item.bai_hoc}**!",
                    sgk_anchor,
                    "Câu hỏi gợi mở: Đối chiếu khái niệm vừa nêu với yêu cầu chính của đề bài, "
                    "đặc điểm cú pháp hoặc kết quả thực thi nào giúp em phân biệt giữa các lựa chọn hiện có?",
                ]
            )
        return "\n".join(
            [
                f"Em đang tiến gần hơn rồi! Hãy kiểm tra câu hỏi **{public_item.bai_hoc}** theo 2 bước trung gian:",
                "- **Bước 1**: Gạch chân từ khóa hành động hoặc biểu thức Python trong câu dẫn và nhắc lại quy tắc hoạt động chuẩn theo SGK.",
                "- **Bước 2**: Tự chạy thử bằng tay (hoặc đối chiếu quy tắc kiểu dữ liệu/chỉ số từ 0) với từng phương án để loại bớt các phương án mâu thuẫn rõ rệt.",
                sgk_anchor,
                "Sau bước phân tích trên, em hãy chọn lại phương án phù hợp nhất nhé!",
            ]
        )

    def _build_true_false_hint(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        tier: int,
        cue: Mapping[str, Any],
    ) -> str:
        sgk_anchor = self._format_sgk_anchor(cue)
        score_note = ""
        if diagnosis is not None:
            if diagnosis.raw_score >= 0.5:
                score_note = "Em đã nhận định chính xác phần lớn các mệnh đề rồi, chỉ còn một lỗi nhận thức nhỏ cần rà lại!"
            elif diagnosis.raw_score >= 0.25:
                score_note = "Em đã đúng một nửa số mệnh đề, hãy rà kỹ lại các mệnh đề còn phân vân nhé!"
            else:
                score_note = "Đừng nản nhé, dạng Đúng/Sai đòi hỏi kiểm tra tỉ mỉ từng chi tiết trong ngữ liệu!"

        if tier <= 1:
            return "\n".join(
                [
                    score_note or f"Em hãy bình tĩnh rà soát lại các mệnh đề của câu **{public_item.bai_hoc}** nhé!",
                    sgk_anchor,
                    "Câu hỏi gợi mở: Em đã tách riêng từng mệnh đề để đối chiếu trực tiếp với ngữ liệu/đoạn mã ở đề bài "
                    "(đặc biệt là điều kiện biên, kiểu dữ liệu hoặc giá trị sau vòng lặp) chưa?",
                ]
            )
        return "\n".join(
            [
                score_note or f"Hãy kiểm tra hệ thống 4 mệnh đề của **{public_item.bai_hoc}** theo 3 bước:",
                "- **Bước 1 (Kiểm tra cú pháp & giá trị khởi tạo)**: Xác định kiểu dữ liệu và giá trị ban đầu của mọi biến trong đoạn mã/ngữ liệu.",
                "- **Bước 2 (Mô phỏng từng vòng/nhánh)**: Ghi nháp giá trị biến qua từng bước thực hiện để xem nhận định về kết quả trung gian có khớp không.",
                "- **Bước 3 (Kiểm tra điều kiện thay đổi/ngoại lệ)**: Nếu đề giả định thay đổi đầu vào hoặc chỉ số, kiểm tra xem điều kiện có vượt biên hoặc đổi nhánh không.",
                sgk_anchor,
                "Em hãy điều chỉnh các mệnh đề em phát hiện chưa hợp lý và nộp lại nhé!",
            ]
        )

    def _build_short_answer_hint(
        self,
        public_item: PublicItemDTO,
        tier: int,
        cue: Mapping[str, Any],
    ) -> str:
        sgk_anchor = self._format_sgk_anchor(cue)
        if tier <= 1:
            return "\n".join(
                [
                    f"Rất hoan nghênh em đã tự tính thử cho câu **{public_item.bai_hoc}**! Kết quả vừa nhập chưa trùng khớp.",
                    sgk_anchor,
                    "Câu hỏi gợi mở: Em hãy lập bảng theo dõi giá trị của từng biến qua mỗi dòng lệnh "
                    "(lưu ý chỉ số bắt đầu từ `0`, giới hạn cuối của `range()` không gồm `stop`, và thứ tự ưu tiên phép toán) — giá trị trung gian đang thay đổi như thế nào?",
                ]
            )
        return "\n".join(
            [
                f"Hãy cùng kiểm tra lại câu trả lời ngắn của **{public_item.bai_hoc}** theo từng bước trung gian:",
                "- **Bước 1**: Liệt kê trạng thái ban đầu của tất cả biến trước khi vào cấu trúc rẽ nhánh/vòng lặp.",
                "- **Bước 2**: Ghi lần lượt giá trị sau mỗi lần lặp hoặc mỗi lời gọi hàm (chú ý phép chia nguyên `//`, chia lấy dư `%`, hoặc quy tắc chỉ số xâu/danh sách).",
                "- **Bước 3**: Đối chiếu định dạng câu trả lời cuối cùng (chỉ ghi đúng giá trị cần tìm, không thêm đơn vị hay khoảng trắng thừa).",
                sgk_anchor,
                "Em hãy tự tính lại bước cuối và điền kết quả mới nhé!",
            ]
        )

    def generate_hint(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        student_submission: Any,
        tier: int,
        sgk_cue: Optional[Mapping[str, Any]] = None,
        history: Sequence[HintMessage] = (),
        conceptual_question: str = "",
        stricter_instruction: str = "",
    ) -> InferenceResponse:
        start = time.monotonic()
        cue = self._resolve_sgk_cue(
            public_item, sgk_cue, extra_query=str(conceptual_question or "")
        )

        if conceptual_question and str(conceptual_question).strip():
            text = self._build_conceptual_reply(
                public_item, str(conceptual_question).strip(), cue
            )
        elif public_item.loai_cau_hoi == "ESSAY_CODE":
            text = self._build_essay_code_hint(
                public_item,
                diagnosis,
                int(tier),
                cue,
                student_submission=student_submission,
            )
        elif public_item.loai_cau_hoi == "MCQ":
            text = self._build_mcq_hint(public_item, int(tier), cue)
        elif public_item.loai_cau_hoi == "TRUE_FALSE":
            text = self._build_true_false_hint(public_item, diagnosis, int(tier), cue)
        else:
            text = self._build_short_answer_hint(public_item, int(tier), cue)

        latency_ms = round((time.monotonic() - start) * 1000.0, 3)
        return InferenceResponse(
            text=text,
            inference_provider=self.provider_name,
            latency_ms=latency_ms,
            prompt_tokens=0,
            completion_tokens=estimate_tokens(text),
            vram_wait_ms=0.0,
            redaction_count=0,
            fallback_used=False,
        )


class OllamaLocalAdapter(InferenceAdapter):
    """
    Bộ chuyển đổi Local LLM qua Ollama (`/api/chat`) tối ưu cho RTX 3050 4GB VRAM:
    - Khóa tuần tự GPU qua `VRAMCoordinator`.
    - Ép `options={"num_ctx": 2048, "num_predict": 120|180, "temperature": 0.20, "top_p": 0.85}`.
    - Ngân sách đầu vào <= 900 tokens, `keep_alive="5m"`.
    - Tự động hạ cấp êm sang `DeterministicTemplateAdapter` khi timeout khóa VRAM hoặc lỗi mạng.
    """

    def __init__(
        self,
        config: StudentModuleConfig,
        vram_coordinator: Optional[VRAMCoordinator] = None,
        fallback_adapter: Optional[DeterministicTemplateAdapter] = None,
        request_timeout_sec: Optional[float] = None,
    ) -> None:
        self.config = config
        self.vram_coordinator = vram_coordinator or VRAMCoordinator(
            lock_file_path=config.vram_lock_path,
            acquire_timeout_sec=config.vram_acquire_timeout_sec,
        )
        self.fallback_adapter = fallback_adapter or DeterministicTemplateAdapter()
        resolved_timeout = (
            config.ollama_request_timeout_sec
            if request_timeout_sec is None
            else request_timeout_sec
        )
        self.request_timeout_sec = max(1.0, float(resolved_timeout))

    @property
    def provider_name(self) -> str:
        return "local_ollama"

    def _fallback(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        student_submission: Any,
        tier: int,
        sgk_cue: Optional[Mapping[str, Any]],
        history: Sequence[HintMessage],
        conceptual_question: str,
        vram_wait_ms: float,
    ) -> InferenceResponse:
        fb = self.fallback_adapter.generate_hint(
            public_item=public_item,
            diagnosis=diagnosis,
            student_submission=student_submission,
            tier=tier,
            sgk_cue=sgk_cue,
            history=history,
            conceptual_question=conceptual_question,
        )
        return InferenceResponse(
            text=fb.text,
            inference_provider=self.fallback_adapter.provider_name,
            latency_ms=fb.latency_ms,
            prompt_tokens=fb.prompt_tokens,
            completion_tokens=fb.completion_tokens,
            vram_wait_ms=vram_wait_ms,
            redaction_count=0,
            fallback_used=True,
        )

    def generate_hint(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        student_submission: Any,
        tier: int,
        sgk_cue: Optional[Mapping[str, Any]] = None,
        history: Sequence[HintMessage] = (),
        conceptual_question: str = "",
        stricter_instruction: str = "",
    ) -> InferenceResponse:
        messages, est_prompt_tokens = build_socratic_messages(
            public_item=public_item,
            diagnosis=diagnosis,
            student_submission=student_submission,
            tier=tier,
            sgk_cue=sgk_cue,
            history=history,
            conceptual_question=conceptual_question,
            stricter_instruction=stricter_instruction,
            max_prompt_tokens=MAX_PROMPT_TOKENS,
        )

        num_predict = (
            self.config.tier1_num_predict
            if int(tier) <= 1
            else self.config.tier2_num_predict
        )
        payload = {
            "model": self.config.ollama_model,
            "messages": messages,
            "stream": False,
            "keep_alive": self.config.ollama_keep_alive,
            "options": {
                "num_ctx": int(self.config.ollama_num_ctx),
                "num_predict": int(num_predict),
                "temperature": float(self.config.ollama_temperature),
                "top_p": 0.85,
            },
        }
        url = f"{self.config.ollama_host.rstrip('/')}/api/chat"
        start = time.monotonic()

        try:
            with self.vram_coordinator.acquire(
                timeout_sec=self.config.vram_acquire_timeout_sec
            ) as vram_wait_ms:
                try:
                    resp = requests.post(
                        url,
                        json=payload,
                        timeout=self.request_timeout_sec,
                    )
                    if resp.status_code != 200:
                        logger.warning(
                            "Ollama trả HTTP %s, chuyển sang DeterministicTemplateAdapter.",
                            resp.status_code,
                        )
                        return self._fallback(
                            public_item,
                            diagnosis,
                            student_submission,
                            tier,
                            sgk_cue,
                            history,
                            conceptual_question,
                            vram_wait_ms=vram_wait_ms,
                        )
                    data = resp.json()
                except Exception as exc:
                    logger.warning(
                        "Lỗi kết nối Ollama (%s), hạ cấp sang DeterministicTemplateAdapter.",
                        exc,
                    )
                    return self._fallback(
                        public_item,
                        diagnosis,
                        student_submission,
                        tier,
                        sgk_cue,
                        history,
                        conceptual_question,
                        vram_wait_ms=vram_wait_ms,
                    )

                content = str(
                    (data.get("message") or {}).get("content")
                    or data.get("response")
                    or ""
                ).strip()
                if not content:
                    return self._fallback(
                        public_item,
                        diagnosis,
                        student_submission,
                        tier,
                        sgk_cue,
                        history,
                        conceptual_question,
                        vram_wait_ms=vram_wait_ms,
                    )

                latency_ms = round((time.monotonic() - start) * 1000.0, 3)
                prompt_tokens = int(data.get("prompt_eval_count") or est_prompt_tokens)
                completion_tokens = int(
                    data.get("eval_count") or estimate_tokens(content)
                )
                return InferenceResponse(
                    text=content,
                    inference_provider=self.provider_name,
                    latency_ms=latency_ms,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    vram_wait_ms=vram_wait_ms,
                    redaction_count=0,
                    fallback_used=False,
                )
        except VRAMLockTimeoutError as exc:
            waited_ms = round((time.monotonic() - start) * 1000.0, 3)
            logger.warning("VRAMLockTimeoutError (%s), hạ cấp 0-VRAM.", exc)
            return self._fallback(
                public_item,
                diagnosis,
                student_submission,
                tier,
                sgk_cue,
                history,
                conceptual_question,
                vram_wait_ms=waited_ms,
            )

    def unload_model(self) -> bool:
        """Giải phóng tường minh VRAM của `llama3.2_tinhoc10` (`keep_alive: 0`)."""
        url = f"{self.config.ollama_host.rstrip('/')}/api/generate"
        try:
            resp = requests.post(
                url,
                json={"model": self.config.ollama_model, "keep_alive": 0},
                timeout=10.0,
            )
            return resp.status_code == 200
        except Exception as exc:
            logger.warning("Không thể giải phóng VRAM Ollama: %s", exc)
            return False


class PrivacyRedactedAPIAdapter(InferenceAdapter):
    """
    Bộ chuyển đổi API OpenAI-compatible (Groq / OpenRouter / Gemini) có tường lửa Redaction:
    - Cổng bảo mật cứng (ném `PermissionError`):
      1. `config.deployment_env == "classroom_pilot"`
      2. `not config.allow_external_api_fallback`
      3. `public_item.usage_scope != "PRACTICE"` (chặn Vault A `SUMMATIVE`)
    - Bắt buộc qua `PayloadRedactor` tẩy 100% PII Việt Nam và ghi `redaction_audit.jsonl`.
    - Tự động hạ cấp sang `DeterministicTemplateAdapter` khi gặp HTTP 429 / timeout / lỗi mạng.
    """

    VALID_PROVIDER_LABELS: tuple[str, ...] = (
        "openai_compatible_redacted",
        "redacted_api_dev",
        "redacted_api_eval",
    )

    def __init__(
        self,
        config: StudentModuleConfig,
        redactor: Optional[PayloadRedactor] = None,
        fallback_adapter: Optional[DeterministicTemplateAdapter] = None,
        provider_label: str = "openai_compatible_redacted",
        retry_backoff_delays: Sequence[float] = (0.15, 0.35),
    ) -> None:
        self.config = config
        self.redactor = redactor or PayloadRedactor(
            audit_log_path=config.redaction_audit_path
        )
        self.fallback_adapter = fallback_adapter or DeterministicTemplateAdapter()
        label = str(provider_label or "openai_compatible_redacted").strip()
        if label not in self.VALID_PROVIDER_LABELS:
            raise ValueError(
                f"Nhãn provider '{label}' không hợp lệ. Chỉ hỗ trợ: {self.VALID_PROVIDER_LABELS}."
            )
        self._provider_label = label
        self.retry_backoff_delays: tuple[float, ...] = tuple(
            max(0.0, float(d)) for d in (retry_backoff_delays or ())
        )

    @property
    def provider_name(self) -> str:
        return self._provider_label

    def _assert_security_gates(self, public_item: PublicItemDTO) -> None:
        if self.config.deployment_env == "classroom_pilot":
            raise PermissionError(
                "CẤM TUYỆT ĐỐI gọi API ngoài trong môi trường thí điểm lớp học "
                "(DEPLOYMENT_ENV='classroom_pilot', tuân thủ Đề cương §2.3 & NĐ 13/2023/NĐ-CP)."
            )
        if not self.config.allow_external_api_fallback:
            raise PermissionError(
                "API ngoài đang tắt theo mặc định (ALLOW_EXTERNAL_API_FALLBACK=false). "
                "Chỉ được mở tường minh cho máy phát triển CPU-only hoặc đánh giá ngoài."
            )
        if not isinstance(public_item, PublicItemDTO):
            raise TypeError("PrivacyRedactedAPIAdapter chỉ chấp nhận PublicItemDTO.")
        if str(public_item.usage_scope).strip().upper() != "PRACTICE":
            raise PermissionError(
                f"CẤM gửi câu hỏi thuộc '{public_item.usage_scope}' (Vault A SUMMATIVE) "
                "ra API ngoài. Chỉ cho phép câu luyện tập Vault B (PRACTICE)."
            )

    def _fallback(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        student_submission: Any,
        tier: int,
        sgk_cue: Optional[Mapping[str, Any]],
        history: Sequence[HintMessage],
        conceptual_question: str,
        redaction_count: int,
    ) -> InferenceResponse:
        fb = self.fallback_adapter.generate_hint(
            public_item=public_item,
            diagnosis=diagnosis,
            student_submission=student_submission,
            tier=tier,
            sgk_cue=sgk_cue,
            history=history,
            conceptual_question=conceptual_question,
        )
        return InferenceResponse(
            text=fb.text,
            inference_provider=self.fallback_adapter.provider_name,
            latency_ms=fb.latency_ms,
            prompt_tokens=fb.prompt_tokens,
            completion_tokens=fb.completion_tokens,
            vram_wait_ms=0.0,
            redaction_count=redaction_count,
            fallback_used=True,
        )

    def generate_hint(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        student_submission: Any,
        tier: int,
        sgk_cue: Optional[Mapping[str, Any]] = None,
        history: Sequence[HintMessage] = (),
        conceptual_question: str = "",
        stricter_instruction: str = "",
    ) -> InferenceResponse:
        # Cổng bảo mật cứng luôn kiểm tra trước khi làm bất kỳ thao tác nào
        self._assert_security_gates(public_item)

        glossary_keywords: list[str] = list(public_item.glossary_terms)
        if sgk_cue:
            for item in sgk_cue.get("glossary_terms") or []:
                term = item.get("thuat_ngu") if isinstance(item, Mapping) else str(item)
                if term and term not in glossary_keywords:
                    glossary_keywords.append(str(term))

        redacted_payload, redaction_count = self.redactor.build_redacted_payload(
            public_item=public_item,
            diagnosis=diagnosis,
            student_code_or_ans=_format_submission_brief(student_submission),
            glossary_keywords=glossary_keywords,
            tier=tier,
            conceptual_question=conceptual_question,
        )

        # Chỉ gửi gói đã qua tường lửa Redaction; tuyệt đối không dùng dữ liệu thô
        if conceptual_question and str(conceptual_question).strip():
            sys_prompt = _CONCEPTUAL_SYSTEM_PROMPT
        elif int(tier) <= 1:
            sys_prompt = _SOCRATIC_SYSTEM_PROMPT_T1
        else:
            sys_prompt = _SOCRATIC_SYSTEM_PROMPT_T2
        if stricter_instruction:
            sys_prompt = f"{sys_prompt} LƯU Ý BỔ SUNG BẮT BUỘC: {stricter_instruction.strip()}"

        user_prompt = (
            "Dữ liệu học tập đã ẩn danh (Vault B PRACTICE):\n"
            + json.dumps(redacted_payload, ensure_ascii=False)
            + f"\nHãy viết gợi ý Socratic Tầng {int(tier)} bằng tiếng Việt (KHÔNG lộ đáp án/mã hoàn chỉnh)."
        )
        messages = [
            {"role": "system", "content": _truncate_to_tokens(sys_prompt, 220)},
            {"role": "user", "content": _truncate_to_tokens(user_prompt, 680)},
        ]

        base_clean = str(self.config.api_base_url or "").strip().rstrip("/")
        model_clean = str(self.config.api_model or "").strip()
        key_clean = str(self.config.api_key or "").strip()
        is_local_endpoint = any(
            host in base_clean.lower() for host in ("localhost", "127.0.0.1")
        )

        # Kiểm tra cấu hình hợp lệ TRƯỚC khi ghi nhật ký audit (chống ghi log giả khi fallback sớm — INF-02)
        if not base_clean or not model_clean or (not is_local_endpoint and not key_clean):
            logger.warning(
                "Thiếu cấu hình INFERENCE_BASE_URL / INFERENCE_MODEL / INFERENCE_API_KEY, "
                "hạ cấp sang DeterministicTemplateAdapter (không ghi audit giả)."
            )
            return self._fallback(
                public_item,
                diagnosis,
                student_submission,
                tier,
                sgk_cue,
                history,
                conceptual_question,
                redaction_count=redaction_count,
            )

        # Ghi nhật ký kiểm toán SHA-256 (0 PII) ngay trước khi thực sự gửi mạng
        self.redactor.log_audit(
            payload=redacted_payload,
            redaction_count=redaction_count,
            provider=self.provider_name,
            vault_verified_practice=True,
        )

        url = (
            base_clean
            if base_clean.endswith("/chat/completions")
            else f"{base_clean}/chat/completions"
        )
        max_tokens = (
            self.config.tier1_num_predict
            if int(tier) <= 1
            else self.config.tier2_num_predict
        )
        body = {
            "model": model_clean,
            "messages": messages,
            "max_tokens": int(max_tokens),
            "temperature": float(self.config.api_temperature),
            "top_p": 0.85,
        }
        headers = {"Content-Type": "application/json"}
        if key_clean:
            headers["Authorization"] = f"Bearer {key_clean}"

        start = time.monotonic()
        backoff_delays = tuple(self.retry_backoff_delays)
        for attempt_idx in range(len(backoff_delays) + 1):
            try:
                resp = requests.post(
                    url,
                    headers=headers,
                    json=body,
                    timeout=self.config.api_timeout_sec,
                )
                if resp.status_code in (429, 502, 503, 504) and attempt_idx < len(
                    backoff_delays
                ):
                    wait_sec = backoff_delays[attempt_idx]
                    resp_headers = getattr(resp, "headers", None)
                    if isinstance(resp_headers, Mapping):
                        ra_raw = resp_headers.get("Retry-After") or resp_headers.get("retry-after")
                        if isinstance(ra_raw, (str, int, float)):
                            try:
                                ra_val = float(str(ra_raw).strip())
                                if ra_val >= 0.0:
                                    wait_sec = min(60.0, max(0.1, ra_val))
                            except ValueError:
                                pass
                    time.sleep(wait_sec)
                    continue
                if resp.status_code != 200:
                    raw_err = getattr(resp, "text", "")
                    err_snippet = (
                        raw_err.strip()[:300]
                        if isinstance(raw_err, str) and raw_err.strip()
                        else ""
                    )
                    logger.warning(
                        "Redacted API trả HTTP %s%s, tự động hạ cấp sang DeterministicTemplateAdapter.",
                        resp.status_code,
                        f" ({err_snippet})" if err_snippet else "",
                    )
                    return self._fallback(
                        public_item,
                        diagnosis,
                        student_submission,
                        tier,
                        sgk_cue,
                        history,
                        conceptual_question,
                        redaction_count=redaction_count,
                    )
                data = resp.json()
                choices = data.get("choices") or []
                content = ""
                if choices and isinstance(choices[0], Mapping):
                    msg_obj = choices[0].get("message") or {}
                    content = str(msg_obj.get("content") or "").strip()
                if not content:
                    return self._fallback(
                        public_item,
                        diagnosis,
                        student_submission,
                        tier,
                        sgk_cue,
                        history,
                        conceptual_question,
                        redaction_count=redaction_count,
                    )
                usage = data.get("usage") or {}
                latency_ms = round((time.monotonic() - start) * 1000.0, 3)
                return InferenceResponse(
                    text=content,
                    inference_provider=self.provider_name,
                    latency_ms=latency_ms,
                    prompt_tokens=int(
                        usage.get("prompt_tokens")
                        or sum(estimate_tokens(m["content"]) for m in messages)
                    ),
                    completion_tokens=int(
                        usage.get("completion_tokens") or estimate_tokens(content)
                    ),
                    vram_wait_ms=0.0,
                    redaction_count=redaction_count,
                    fallback_used=False,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt_idx < len(backoff_delays):
                    time.sleep(backoff_delays[attempt_idx])
                    continue
                logger.warning(
                    "Lỗi kết nối OpenAI-compatible API sau %d lần thử (%s), hạ cấp sang DeterministicTemplateAdapter.",
                    attempt_idx + 1,
                    exc,
                )
                return self._fallback(
                    public_item,
                    diagnosis,
                    student_submission,
                    tier,
                    sgk_cue,
                    history,
                    conceptual_question,
                    redaction_count=redaction_count,
                )
            except Exception as exc:
                logger.warning(
                    "Lỗi gọi OpenAI-compatible API (%s), hạ cấp sang DeterministicTemplateAdapter.",
                    exc,
                )
                return self._fallback(
                    public_item,
                    diagnosis,
                    student_submission,
                    tier,
                    sgk_cue,
                    history,
                    conceptual_question,
                    redaction_count=redaction_count,
                )

        return self._fallback(
            public_item,
            diagnosis,
            student_submission,
            tier,
            sgk_cue,
            history,
            conceptual_question,
            redaction_count=redaction_count,
        )


def create_inference_adapter(
    config: StudentModuleConfig,
    vram_coordinator: Optional[VRAMCoordinator] = None,
    sgk_store: Optional[SGKStore] = None,
) -> InferenceAdapter:
    """
    Hàm nhà máy khởi tạo đúng `InferenceAdapter` theo cấu hình Dual-Profile:
    - `deterministic_offline` -> `DeterministicTemplateAdapter` (0-VRAM)
    - `openai_compatible_redacted` -> `PrivacyRedactedAPIAdapter` (có tường lửa Redaction)
    - `local_ollama` -> `OllamaLocalAdapter` (mặc định 4GB VRAM + fallback 0-VRAM)
    """
    fallback = DeterministicTemplateAdapter(sgk_store=sgk_store)
    if config.inference_mode == "deterministic_offline":
        return fallback
    if config.inference_mode == "openai_compatible_redacted":
        redactor = PayloadRedactor(audit_log_path=config.redaction_audit_path)
        return PrivacyRedactedAPIAdapter(
            config=config,
            redactor=redactor,
            fallback_adapter=fallback,
            provider_label="openai_compatible_redacted",
        )
    coord = vram_coordinator or VRAMCoordinator(
        lock_file_path=config.vram_lock_path,
        acquire_timeout_sec=config.vram_acquire_timeout_sec,
    )
    return OllamaLocalAdapter(
        config=config,
        vram_coordinator=coord,
        fallback_adapter=fallback,
    )


__all__ = [
    "MAX_PROMPT_TOKENS",
    "InferenceAdapter",
    "DeterministicTemplateAdapter",
    "OllamaLocalAdapter",
    "PrivacyRedactedAPIAdapter",
    "build_socratic_messages",
    "create_inference_adapter",
    "estimate_tokens",
]

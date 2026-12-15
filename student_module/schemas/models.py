# -*- coding: utf-8 -*-
"""
Hợp đồng dữ liệu (DTO / Dataclass) cho toàn bộ ranh giới tin cậy của student_module.

QUY TẮC BẢO MẬT V3:
- `PublicItemDTO` tuyệt đối KHÔNG chứa đáp án (`dap_an`, `tf_truth_map`, `dap_an_ngan`),
  `dap_an_mau`, `hidden_tests`, `verified_explanation`, `tf_explanations`, hay
  `tieu_chi_cham_diem` thô có nhúng đầu ra `{out}`.
- `SecretEnvelope` chỉ tồn tại ở phía server và chỉ được giải khóa tại trạng thái
  S_SOLVED_* hoặc S6_TIER3_VERIFIED_REVEAL.
- `DeterministicErrorDiagnosisPacket` tuyệt đối KHÔNG chứa dữ liệu vào/ra của hidden_tests.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence


def utc_now_iso() -> str:
    """Trả về dấu thời gian ISO-8601 chuẩn UTC."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Tập trường tuyệt đối không được xuất hiện trong PublicItemDTO
SECRET_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "dap_an",
        "dap_an_dung",
        "tf_truth_map",
        "tf_explanations",
        "dap_an_ngan",
        "dap_an_mau",
        "hidden_tests",
        "ast_rubric_checks",
        "verified_explanation",
        "tieu_chi_cham_diem",
        "trich_dan_sgk",
        "giai_thich",
        "rubric_cham",
    }
)

# Đúng 25 cột chuẩn của bảng `attempts` trong SQLite Telemetry & CSV SPSS (Mục 5.2-B2)
ATTEMPT_COLUMNS: tuple[str, ...] = (
    "attempt_id",
    "student_pseudonym_id",
    "content_uid",
    "item_id",
    "blueprint_id",
    "bai_hoc",
    "chi_bao_NLc_json",
    "muc_do",
    "loai_cau_hoi",
    "attempt_seq",
    "ast_delta",
    "tier_unlocked",
    "sandbox_status",
    "error_type",
    "error_line",
    "raw_score",
    "hint_adjusted_mastery",
    "hdi",
    "gaming_suspected",
    "dwell_sec",
    "latency_ms",
    "vram_lock_wait_ms",
    "leak_filter_triggered",
    "inference_provider",
    "created_at",
)

# Cột mở rộng cho lưu trữ nội bộ SQLite v2 (tách phiên & chế độ thi Pre/Post-test)
ATTEMPT_EXTENDED_COLUMNS: tuple[str, ...] = ATTEMPT_COLUMNS + (
    "session_id",
    "assessment_mode",
    "assignment_id",
    "exam_code",
)

# Đúng 34 cột chuẩn của bảng `survey_responses` (Khảo sát SUS Brooke 1996 + TAM mở rộng)
SURVEY_COLUMNS: tuple[str, ...] = (
    "survey_id",
    "student_pseudonym_id",
    "cohort_tag",
    "assignment_id",
    "sus_q1",
    "sus_q2",
    "sus_q3",
    "sus_q4",
    "sus_q5",
    "sus_q6",
    "sus_q7",
    "sus_q8",
    "sus_q9",
    "sus_q10",
    "sus_score",
    "tam_pu_1",
    "tam_pu_2",
    "tam_pu_3",
    "tam_peou_1",
    "tam_peou_2",
    "tam_peou_3",
    "tam_socratic_1",
    "tam_socratic_2",
    "tam_socratic_3",
    "tam_bi_1",
    "tam_bi_2",
    "tam_pu_mean",
    "tam_peou_mean",
    "tam_socratic_mean",
    "tam_bi_mean",
    "tam_overall_mean",
    "open_feedback",
    "pii_redacted_count",
    "submitted_at",
)

# Đúng 43 cột ghép sẵn theo `student_pseudonym_id` cho SPSS (Pre/Post/Delta/Elo/HDI/SUS/TAM)
MERGED_RESEARCH_COLUMNS: tuple[str, ...] = (
    "student_pseudonym_id",
    "cohort_tag",
    "class_id",
    "pre_test_assignment_id",
    "pre_test_score",
    "post_test_assignment_id",
    "post_test_score",
    "delta_score",
    "practice_attempts_count",
    "mean_elo_rating",
    "mean_mastery_pct",
    "mean_hdi",
    "tier3_transfer_completed_count",
    "survey_completed",
    "sus_score",
    "tam_pu_mean",
    "tam_peou_mean",
    "tam_socratic_mean",
    "tam_bi_mean",
    "tam_overall_mean",
    "sus_q1",
    "sus_q2",
    "sus_q3",
    "sus_q4",
    "sus_q5",
    "sus_q6",
    "sus_q7",
    "sus_q8",
    "sus_q9",
    "sus_q10",
    "tam_pu_1",
    "tam_pu_2",
    "tam_pu_3",
    "tam_peou_1",
    "tam_peou_2",
    "tam_peou_3",
    "tam_socratic_1",
    "tam_socratic_2",
    "tam_socratic_3",
    "tam_bi_1",
    "tam_bi_2",
    "open_feedback",
    "survey_submitted_at",
)


def _validate_likert_1_to_5(val: Any, field_name: str) -> int:
    if isinstance(val, bool):
        raise ValueError(f"Trường Likert '{field_name}' không nhận kiểu bool.")
    try:
        iv = int(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Trường Likert '{field_name}' phải là số nguyên 1..5.") from exc
    if iv < 1 or iv > 5:
        raise ValueError(f"Trường Likert '{field_name}'={iv} nằm ngoài thang đo 1..5.")
    return iv


def compute_brooke_sus_score(sus_answers: Sequence[int]) -> float:
    """
    Tính điểm tổng System Usability Scale chuẩn John Brooke (1996) trên thang 0.0 – 100.0:
    - 5 câu lẻ (Q1, Q3, Q5, Q7, Q9 — chiều thuận): đóng góp (Q_i - 1) thuộc [0..4].
    - 5 câu chẵn (Q2, Q4, Q6, Q8, Q10 — chiều nghịch): đóng góp (5 - Q_j) thuộc [0..4].
    - Tổng nhân 2.5 => [0.0 .. 100.0].
    """
    if len(sus_answers) != 10:
        raise ValueError(f"Thang đo SUS bắt buộc gồm đúng 10 câu (nhận {len(sus_answers)} câu).")
    adjusted_sum = 0
    for idx, raw_q in enumerate(sus_answers, start=1):
        q_val = _validate_likert_1_to_5(raw_q, f"sus_q{idx}")
        if idx % 2 == 1:
            adjusted_sum += q_val - 1
        else:
            adjusted_sum += 5 - q_val
    return round(adjusted_sum * 2.5, 2)


def _as_str_tuple(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        return (values,) if values else ()
    return tuple(str(v) for v in values)


@dataclass(frozen=True)
class TestCase:
    """Một ca kiểm thử cho bài lập trình ESSAY_CODE (hỗ trợ cả 3 chế độ chấm)."""

    name: str
    is_hidden: bool = False
    stdin: str = ""
    expected_stdout: Optional[str] = None
    call_args: tuple[Any, ...] = ()
    call_kwargs: dict[str, Any] = field(default_factory=dict)
    expected_return: Any = None
    var_overrides: dict[str, Any] = field(default_factory=dict)
    match_mode: str = "exact_trimmed"
    float_rel_tol: float = 1e-4
    float_abs_tol: float = 1e-5

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", str(self.name))
        object.__setattr__(self, "is_hidden", bool(self.is_hidden))
        object.__setattr__(self, "stdin", "" if self.stdin is None else str(self.stdin))
        if self.expected_stdout is not None:
            object.__setattr__(self, "expected_stdout", str(self.expected_stdout))
        if not isinstance(self.call_args, tuple):
            object.__setattr__(self, "call_args", tuple(self.call_args or ()))
        object.__setattr__(self, "call_kwargs", dict(self.call_kwargs or {}))
        object.__setattr__(self, "var_overrides", dict(self.var_overrides or {}))
        object.__setattr__(self, "match_mode", str(self.match_mode or "exact_trimmed"))
        object.__setattr__(self, "float_rel_tol", float(self.float_rel_tol))
        object.__setattr__(self, "float_abs_tol", float(self.float_abs_tol))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "is_hidden": self.is_hidden,
            "stdin": self.stdin,
            "expected_stdout": self.expected_stdout,
            "call_args": list(self.call_args),
            "call_kwargs": dict(self.call_kwargs),
            "expected_return": self.expected_return,
            "var_overrides": dict(self.var_overrides),
            "match_mode": self.match_mode,
            "float_rel_tol": self.float_rel_tol,
            "float_abs_tol": self.float_abs_tol,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TestCase":
        return cls(
            name=str(data.get("name", "test")),
            is_hidden=bool(data.get("is_hidden", False)),
            stdin=str(data.get("stdin", "")),
            expected_stdout=data.get("expected_stdout"),
            call_args=tuple(data.get("call_args") or ()),
            call_kwargs=dict(data.get("call_kwargs") or {}),
            expected_return=data.get("expected_return"),
            var_overrides=dict(data.get("var_overrides") or {}),
            match_mode=str(data.get("match_mode", "exact_trimmed")),
            float_rel_tol=float(data.get("float_rel_tol", 1e-4)),
            float_abs_tol=float(data.get("float_abs_tol", 1e-5)),
        )


@dataclass(frozen=True)
class ASTFeatures:
    """Đặc trưng AST trích xuất trong cùng 1 lượt duyệt của SecurityASTGate."""

    stmt_count: int = 0
    has_for: bool = False
    has_while: bool = False
    has_if: bool = False
    has_elif: bool = False
    defined_functions: tuple[str, ...] = ()
    called_names: tuple[str, ...] = ()
    uses_input: bool = False
    top_level_assigns: tuple[str, ...] = ()
    uses_neg_step_slice: bool = False
    uses_dynamic_step_slice: bool = False
    has_global: bool = False
    has_try_except: bool = False
    top_level_functions: tuple[str, ...] = ()
    top_level_function_arg_counts: dict[str, int] = field(default_factory=dict)
    ast_structural_hash: str = ""
    ast_node_count: int = 0
    ast_max_depth: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "stmt_count", int(self.stmt_count))
        object.__setattr__(self, "has_for", bool(self.has_for))
        object.__setattr__(self, "has_while", bool(self.has_while))
        object.__setattr__(self, "has_if", bool(self.has_if))
        object.__setattr__(self, "has_elif", bool(self.has_elif))
        object.__setattr__(
            self, "defined_functions", _as_str_tuple(self.defined_functions)
        )
        object.__setattr__(self, "called_names", _as_str_tuple(self.called_names))
        object.__setattr__(self, "uses_input", bool(self.uses_input))
        object.__setattr__(
            self, "top_level_assigns", _as_str_tuple(self.top_level_assigns)
        )
        object.__setattr__(
            self, "uses_neg_step_slice", bool(self.uses_neg_step_slice)
        )
        object.__setattr__(
            self, "uses_dynamic_step_slice", bool(self.uses_dynamic_step_slice)
        )
        object.__setattr__(self, "has_global", bool(self.has_global))
        object.__setattr__(self, "has_try_except", bool(self.has_try_except))
        object.__setattr__(
            self, "top_level_functions", _as_str_tuple(self.top_level_functions)
        )
        object.__setattr__(
            self,
            "top_level_function_arg_counts",
            {
                str(k): int(v)
                for k, v in (self.top_level_function_arg_counts or {}).items()
            },
        )
        object.__setattr__(self, "ast_structural_hash", str(self.ast_structural_hash))
        object.__setattr__(self, "ast_node_count", int(self.ast_node_count))
        object.__setattr__(self, "ast_max_depth", int(self.ast_max_depth))

    def to_dict(self) -> dict[str, Any]:
        return {
            "stmt_count": self.stmt_count,
            "has_for": self.has_for,
            "has_while": self.has_while,
            "has_if": self.has_if,
            "has_elif": self.has_elif,
            "defined_functions": list(self.defined_functions),
            "called_names": list(self.called_names),
            "uses_input": self.uses_input,
            "top_level_assigns": list(self.top_level_assigns),
            "uses_neg_step_slice": self.uses_neg_step_slice,
            "uses_dynamic_step_slice": self.uses_dynamic_step_slice,
            "has_global": self.has_global,
            "has_try_except": self.has_try_except,
            "top_level_functions": list(self.top_level_functions),
            "top_level_function_arg_counts": dict(self.top_level_function_arg_counts),
            "ast_structural_hash": self.ast_structural_hash,
            "ast_node_count": self.ast_node_count,
            "ast_max_depth": self.ast_max_depth,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ASTFeatures":
        return cls(
            stmt_count=int(data.get("stmt_count", 0)),
            has_for=bool(data.get("has_for", False)),
            has_while=bool(data.get("has_while", False)),
            has_if=bool(data.get("has_if", False)),
            has_elif=bool(data.get("has_elif", False)),
            defined_functions=tuple(data.get("defined_functions") or ()),
            called_names=tuple(data.get("called_names") or ()),
            uses_input=bool(data.get("uses_input", False)),
            top_level_assigns=tuple(data.get("top_level_assigns") or ()),
            uses_neg_step_slice=bool(data.get("uses_neg_step_slice", False)),
            uses_dynamic_step_slice=bool(data.get("uses_dynamic_step_slice", False)),
            has_global=bool(data.get("has_global", False)),
            has_try_except=bool(data.get("has_try_except", False)),
            top_level_functions=tuple(data.get("top_level_functions") or ()),
            top_level_function_arg_counts=dict(
                data.get("top_level_function_arg_counts") or {}
            ),
            ast_structural_hash=str(data.get("ast_structural_hash", "")),
            ast_node_count=int(data.get("ast_node_count", 0)),
            ast_max_depth=int(data.get("ast_max_depth", 0)),
        )


@dataclass(frozen=True)
class PublicItemDTO:
    """
    Hợp đồng dữ liệu công khai gửi cho UI Học sinh và Prompt Gia sư Tầng 1–2.
    TUYỆT ĐỐI KHÔNG chứa đáp án, mã mẫu, test ẩn, giải thích chuẩn hay rubric có {out}.
    """

    content_uid: str
    item_id: str
    blueprint_id: str
    bai_hoc: str
    muc_do: str
    loai_cau_hoi: str
    chi_bao_NLc: tuple[str, ...] = ()
    usage_scope: str = "PRACTICE"
    stem: str = ""
    choices: dict[str, str] = field(default_factory=dict)
    tf_statements: dict[str, str] = field(default_factory=dict)
    tinh_huong: str = ""
    yeu_cau_hoc_sinh: str = ""
    visible_tests: tuple[TestCase, ...] = ()
    grading_mode: str = ""
    entry_function: str = ""
    input_var_names: tuple[str, ...] = ()
    allowed_imports: tuple[str, ...] = ("math",)
    allow_global: bool = False
    allow_try_except: bool = False
    public_rubric_summary: tuple[str, ...] = ()
    glossary_terms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "content_uid", str(self.content_uid))
        object.__setattr__(self, "item_id", str(self.item_id))
        object.__setattr__(self, "blueprint_id", str(self.blueprint_id or ""))
        object.__setattr__(self, "bai_hoc", str(self.bai_hoc))
        object.__setattr__(self, "muc_do", str(self.muc_do))
        object.__setattr__(self, "loai_cau_hoi", str(self.loai_cau_hoi))
        object.__setattr__(self, "chi_bao_NLc", _as_str_tuple(self.chi_bao_NLc))
        object.__setattr__(self, "usage_scope", str(self.usage_scope or "PRACTICE"))
        object.__setattr__(self, "stem", str(self.stem or ""))
        object.__setattr__(
            self,
            "choices",
            {str(k): str(v) for k, v in (self.choices or {}).items()},
        )
        object.__setattr__(
            self,
            "tf_statements",
            {str(k): str(v) for k, v in (self.tf_statements or {}).items()},
        )
        object.__setattr__(self, "tinh_huong", str(self.tinh_huong or ""))
        object.__setattr__(self, "yeu_cau_hoc_sinh", str(self.yeu_cau_hoc_sinh or ""))

        normalized_tests: list[TestCase] = []
        for tc in self.visible_tests or ():
            tc_obj = tc if isinstance(tc, TestCase) else TestCase.from_dict(tc)
            if tc_obj.is_hidden:
                raise ValueError(
                    f"Rò rỉ bảo mật V3: không được phép đưa hidden test '{tc_obj.name}' vào PublicItemDTO."
                )
            normalized_tests.append(tc_obj)
        object.__setattr__(self, "visible_tests", tuple(normalized_tests))

        object.__setattr__(self, "grading_mode", str(self.grading_mode or ""))
        object.__setattr__(self, "entry_function", str(self.entry_function or ""))
        object.__setattr__(
            self, "input_var_names", _as_str_tuple(self.input_var_names)
        )
        object.__setattr__(
            self, "allowed_imports", _as_str_tuple(self.allowed_imports)
        )
        object.__setattr__(self, "allow_global", bool(self.allow_global))
        object.__setattr__(self, "allow_try_except", bool(self.allow_try_except))
        object.__setattr__(
            self, "public_rubric_summary", _as_str_tuple(self.public_rubric_summary)
        )
        object.__setattr__(self, "glossary_terms", _as_str_tuple(self.glossary_terms))

    def to_dict(self) -> dict[str, Any]:
        return {
            "content_uid": self.content_uid,
            "item_id": self.item_id,
            "blueprint_id": self.blueprint_id,
            "bai_hoc": self.bai_hoc,
            "muc_do": self.muc_do,
            "loai_cau_hoi": self.loai_cau_hoi,
            "chi_bao_NLc": list(self.chi_bao_NLc),
            "usage_scope": self.usage_scope,
            "stem": self.stem,
            "choices": dict(self.choices),
            "tf_statements": dict(self.tf_statements),
            "tinh_huong": self.tinh_huong,
            "yeu_cau_hoc_sinh": self.yeu_cau_hoc_sinh,
            "visible_tests": [tc.to_dict() for tc in self.visible_tests],
            "grading_mode": self.grading_mode,
            "entry_function": self.entry_function,
            "input_var_names": list(self.input_var_names),
            "allowed_imports": list(self.allowed_imports),
            "allow_global": self.allow_global,
            "allow_try_except": self.allow_try_except,
            "public_rubric_summary": list(self.public_rubric_summary),
            "glossary_terms": list(self.glossary_terms),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PublicItemDTO":
        return cls(
            content_uid=str(data["content_uid"]),
            item_id=str(data.get("item_id", data["content_uid"])),
            blueprint_id=str(data.get("blueprint_id", "")),
            bai_hoc=str(data["bai_hoc"]),
            muc_do=str(data.get("muc_do", "TH")),
            loai_cau_hoi=str(data["loai_cau_hoi"]),
            chi_bao_NLc=tuple(data.get("chi_bao_NLc") or ()),
            usage_scope=str(data.get("usage_scope", "PRACTICE")),
            stem=str(data.get("stem", "")),
            choices=dict(data.get("choices") or {}),
            tf_statements=dict(data.get("tf_statements") or {}),
            tinh_huong=str(data.get("tinh_huong", "")),
            yeu_cau_hoc_sinh=str(data.get("yeu_cau_hoc_sinh", "")),
            visible_tests=tuple(
                tc if isinstance(tc, TestCase) else TestCase.from_dict(tc)
                for tc in (data.get("visible_tests") or ())
            ),
            grading_mode=str(data.get("grading_mode", "")),
            entry_function=str(data.get("entry_function", "")),
            input_var_names=tuple(data.get("input_var_names") or ()),
            allowed_imports=tuple(data.get("allowed_imports", ("math",))),
            allow_global=bool(data.get("allow_global", False)),
            allow_try_except=bool(data.get("allow_try_except", False)),
            public_rubric_summary=tuple(data.get("public_rubric_summary") or ()),
            glossary_terms=tuple(data.get("glossary_terms") or ()),
        )


@dataclass(frozen=True)
class SecretEnvelope:
    """
    Phong bì bí mật chỉ tồn tại ở phía server.
    Chứa toàn bộ đáp án chuẩn, mã mẫu, test ẩn, rubric đầy đủ và giải thích kiểm chứng.
    """

    content_uid: str
    dap_an: str = ""
    tf_truth_map: dict[str, bool] = field(default_factory=dict)
    tf_explanations: dict[str, str] = field(default_factory=dict)
    dap_an_ngan: str = ""
    dap_an_mau: str = ""
    hidden_tests: tuple[TestCase, ...] = ()
    ast_rubric_checks: dict[str, Any] = field(default_factory=dict)
    verified_explanation: str = ""
    tieu_chi_cham_diem: tuple[str, ...] = ()
    trich_dan_sgk: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "content_uid", str(self.content_uid))
        object.__setattr__(self, "dap_an", str(self.dap_an or ""))
        object.__setattr__(
            self,
            "tf_truth_map",
            {str(k): bool(v) for k, v in (self.tf_truth_map or {}).items()},
        )
        object.__setattr__(
            self,
            "tf_explanations",
            {str(k): str(v) for k, v in (self.tf_explanations or {}).items()},
        )
        object.__setattr__(self, "dap_an_ngan", str(self.dap_an_ngan or ""))
        object.__setattr__(self, "dap_an_mau", str(self.dap_an_mau or ""))
        normalized_hidden: list[TestCase] = []
        for tc in self.hidden_tests or ():
            tc_obj = tc if isinstance(tc, TestCase) else TestCase.from_dict(tc)
            if not tc_obj.is_hidden:
                tc_obj = TestCase.from_dict({**tc_obj.to_dict(), "is_hidden": True})
            normalized_hidden.append(tc_obj)
        object.__setattr__(self, "hidden_tests", tuple(normalized_hidden))
        object.__setattr__(
            self, "ast_rubric_checks", dict(self.ast_rubric_checks or {})
        )
        object.__setattr__(
            self, "verified_explanation", str(self.verified_explanation or "")
        )
        object.__setattr__(
            self, "tieu_chi_cham_diem", _as_str_tuple(self.tieu_chi_cham_diem)
        )
        object.__setattr__(self, "trich_dan_sgk", str(self.trich_dan_sgk or ""))

    def to_dict(self) -> dict[str, Any]:
        return {
            "content_uid": self.content_uid,
            "dap_an": self.dap_an,
            "tf_truth_map": dict(self.tf_truth_map),
            "tf_explanations": dict(self.tf_explanations),
            "dap_an_ngan": self.dap_an_ngan,
            "dap_an_mau": self.dap_an_mau,
            "hidden_tests": [tc.to_dict() for tc in self.hidden_tests],
            "ast_rubric_checks": dict(self.ast_rubric_checks),
            "verified_explanation": self.verified_explanation,
            "tieu_chi_cham_diem": list(self.tieu_chi_cham_diem),
            "trich_dan_sgk": self.trich_dan_sgk,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SecretEnvelope":
        return cls(
            content_uid=str(data["content_uid"]),
            dap_an=str(data.get("dap_an", "")),
            tf_truth_map={
                str(k): bool(v) for k, v in (data.get("tf_truth_map") or {}).items()
            },
            tf_explanations={
                str(k): str(v) for k, v in (data.get("tf_explanations") or {}).items()
            },
            dap_an_ngan=str(data.get("dap_an_ngan", "")),
            dap_an_mau=str(data.get("dap_an_mau", "")),
            hidden_tests=tuple(
                tc if isinstance(tc, TestCase) else TestCase.from_dict(tc)
                for tc in (data.get("hidden_tests") or ())
            ),
            ast_rubric_checks=dict(data.get("ast_rubric_checks") or {}),
            verified_explanation=str(data.get("verified_explanation", "")),
            tieu_chi_cham_diem=tuple(data.get("tieu_chi_cham_diem") or ()),
            trich_dan_sgk=str(data.get("trich_dan_sgk", "")),
        )


@dataclass(frozen=True)
class CanonicalQuestion:
    """Bản ghi câu hỏi chuẩn hóa hoàn chỉnh ở phía server (tách Public / Secret)."""

    public: PublicItemDTO
    secret: SecretEnvelope
    param_fingerprint: str = ""
    norm_stem: str = ""
    quarantined: bool = False
    quarantine_reason: str = ""
    has_executable_oracle: bool = True
    source_file: str = ""
    approved_at: str = ""

    def __post_init__(self) -> None:
        if self.public.content_uid != self.secret.content_uid:
            raise ValueError(
                f"content_uid không khớp giữa PublicItemDTO ({self.public.content_uid}) "
                f"và SecretEnvelope ({self.secret.content_uid})."
            )
        object.__setattr__(self, "param_fingerprint", str(self.param_fingerprint or ""))
        object.__setattr__(self, "norm_stem", str(self.norm_stem or ""))
        object.__setattr__(self, "quarantined", bool(self.quarantined))
        object.__setattr__(self, "quarantine_reason", str(self.quarantine_reason or ""))
        object.__setattr__(
            self, "has_executable_oracle", bool(self.has_executable_oracle)
        )
        object.__setattr__(self, "source_file", str(self.source_file or ""))
        object.__setattr__(self, "approved_at", str(self.approved_at or ""))

    def to_dict(self) -> dict[str, Any]:
        return {
            "public": self.public.to_dict(),
            "secret": self.secret.to_dict(),
            "param_fingerprint": self.param_fingerprint,
            "norm_stem": self.norm_stem,
            "quarantined": self.quarantined,
            "quarantine_reason": self.quarantine_reason,
            "has_executable_oracle": self.has_executable_oracle,
            "source_file": self.source_file,
            "approved_at": self.approved_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CanonicalQuestion":
        pub = (
            data["public"]
            if isinstance(data["public"], PublicItemDTO)
            else PublicItemDTO.from_dict(data["public"])
        )
        sec = (
            data["secret"]
            if isinstance(data["secret"], SecretEnvelope)
            else SecretEnvelope.from_dict(data["secret"])
        )
        return cls(
            public=pub,
            secret=sec,
            param_fingerprint=str(data.get("param_fingerprint", "")),
            norm_stem=str(data.get("norm_stem", "")),
            quarantined=bool(data.get("quarantined", False)),
            quarantine_reason=str(data.get("quarantine_reason", "")),
            has_executable_oracle=bool(data.get("has_executable_oracle", True)),
            source_file=str(data.get("source_file", "")),
            approved_at=str(data.get("approved_at", "")),
        )


@dataclass(frozen=True)
class VisibleTestDiff:
    """Kết quả đối chiếu của 1 visible test công khai (không bao giờ dùng cho hidden test)."""

    test_name: str
    passed: bool
    input_summary: str = ""
    expected_output: str = ""
    actual_output: str = ""
    status: str = "PASS"

    def to_dict(self) -> dict[str, Any]:
        return {
            "test_name": self.test_name,
            "passed": self.passed,
            "input_summary": self.input_summary,
            "expected_output": self.expected_output,
            "actual_output": self.actual_output,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "VisibleTestDiff":
        return cls(
            test_name=str(data.get("test_name", "")),
            passed=bool(data.get("passed", False)),
            input_summary=str(data.get("input_summary", "")),
            expected_output=str(data.get("expected_output", "")),
            actual_output=str(data.get("actual_output", "")),
            status=str(data.get("status", "PASS")),
        )


@dataclass(frozen=True)
class DeterministicErrorDiagnosisPacket:
    """
    Gói chẩn đoán lỗi tất định từ Sandbox & AutoGrader gửi sang Máy trạng thái
    và Gia sư Socratic. TUYỆT ĐỐI KHÔNG chứa dữ liệu vào/ra của hidden_tests.
    """

    status: str
    passed_visible: int = 0
    total_visible: int = 0
    passed_hidden: int = 0
    total_hidden: int = 0
    ast_rubric_ratio: float = 1.0
    ast_rubric_violations: tuple[str, ...] = ()
    raw_score: float = 0.0
    gaming_suspected: bool = False
    error_type: Optional[str] = None
    error_line: Optional[int] = None
    sanitized_error_msg: str = ""
    ast_features: Optional[ASTFeatures] = None
    visible_diffs: tuple[VisibleTestDiff, ...] = ()
    execution_time_ms: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", str(self.status))
        object.__setattr__(self, "passed_visible", int(self.passed_visible))
        object.__setattr__(self, "total_visible", int(self.total_visible))
        object.__setattr__(self, "passed_hidden", int(self.passed_hidden))
        object.__setattr__(self, "total_hidden", int(self.total_hidden))
        object.__setattr__(self, "ast_rubric_ratio", float(self.ast_rubric_ratio))
        object.__setattr__(
            self, "ast_rubric_violations", _as_str_tuple(self.ast_rubric_violations)
        )
        object.__setattr__(self, "raw_score", float(self.raw_score))
        object.__setattr__(self, "gaming_suspected", bool(self.gaming_suspected))
        if self.error_type is not None:
            object.__setattr__(self, "error_type", str(self.error_type))
        if self.error_line is not None:
            object.__setattr__(self, "error_line", int(self.error_line))
        object.__setattr__(
            self, "sanitized_error_msg", str(self.sanitized_error_msg or "")
        )
        if self.ast_features is not None and not isinstance(
            self.ast_features, ASTFeatures
        ):
            object.__setattr__(
                self, "ast_features", ASTFeatures.from_dict(self.ast_features)
            )
        diffs = tuple(
            d if isinstance(d, VisibleTestDiff) else VisibleTestDiff.from_dict(d)
            for d in (self.visible_diffs or ())
        )
        object.__setattr__(self, "visible_diffs", diffs)
        object.__setattr__(self, "execution_time_ms", float(self.execution_time_ms))

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "passed_visible": self.passed_visible,
            "total_visible": self.total_visible,
            "passed_hidden": self.passed_hidden,
            "total_hidden": self.total_hidden,
            "ast_rubric_ratio": self.ast_rubric_ratio,
            "ast_rubric_violations": list(self.ast_rubric_violations),
            "raw_score": self.raw_score,
            "gaming_suspected": self.gaming_suspected,
            "error_type": self.error_type,
            "error_line": self.error_line,
            "sanitized_error_msg": self.sanitized_error_msg,
            "ast_features": self.ast_features.to_dict()
            if self.ast_features is not None
            else None,
            "visible_diffs": [d.to_dict() for d in self.visible_diffs],
            "execution_time_ms": self.execution_time_ms,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DeterministicErrorDiagnosisPacket":
        ast_feat = data.get("ast_features")
        return cls(
            status=str(data["status"]),
            passed_visible=int(data.get("passed_visible", 0)),
            total_visible=int(data.get("total_visible", 0)),
            passed_hidden=int(data.get("passed_hidden", 0)),
            total_hidden=int(data.get("total_hidden", 0)),
            ast_rubric_ratio=float(data.get("ast_rubric_ratio", 1.0)),
            ast_rubric_violations=tuple(data.get("ast_rubric_violations") or ()),
            raw_score=float(data.get("raw_score", 0.0)),
            gaming_suspected=bool(data.get("gaming_suspected", False)),
            error_type=data.get("error_type"),
            error_line=data.get("error_line"),
            sanitized_error_msg=str(data.get("sanitized_error_msg", "")),
            ast_features=ASTFeatures.from_dict(ast_feat)
            if isinstance(ast_feat, Mapping)
            else ast_feat,
            visible_diffs=tuple(
                d if isinstance(d, VisibleTestDiff) else VisibleTestDiff.from_dict(d)
                for d in (data.get("visible_diffs") or ())
            ),
            execution_time_ms=float(data.get("execution_time_ms", 0.0)),
        )


@dataclass(frozen=True)
class HintMessage:
    """Một thông điệp trong luồng hội thoại Gia sư Socratic."""

    role: str
    tier: int = 0
    text: str = ""
    timestamp: str = ""
    inference_provider: str = ""
    leak_filtered: bool = False
    fallback_used: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "role", str(self.role))
        object.__setattr__(self, "tier", int(self.tier))
        object.__setattr__(self, "text", str(self.text or ""))
        object.__setattr__(
            self, "timestamp", str(self.timestamp) if self.timestamp else utc_now_iso()
        )
        object.__setattr__(
            self, "inference_provider", str(self.inference_provider or "")
        )
        object.__setattr__(self, "leak_filtered", bool(self.leak_filtered))
        object.__setattr__(self, "fallback_used", bool(self.fallback_used))

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "tier": self.tier,
            "text": self.text,
            "timestamp": self.timestamp,
            "inference_provider": self.inference_provider,
            "leak_filtered": self.leak_filtered,
            "fallback_used": self.fallback_used,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "HintMessage":
        return cls(
            role=str(data.get("role", "tutor")),
            tier=int(data.get("tier", 0)),
            text=str(data.get("text", "")),
            timestamp=str(data.get("timestamp", "")),
            inference_provider=str(data.get("inference_provider", "")),
            leak_filtered=bool(data.get("leak_filtered", False)),
            fallback_used=bool(data.get("fallback_used", False)),
        )


@dataclass
class HintSessionState:
    """
    Trạng thái phiên tương tác Socratic S0–S6 cho cặp (học sinh, câu hỏi).
    (Để khả biến để StateMachine và SQLite `sessions` cập nhật chuyển trạng thái bền vững.)
    """

    session_id: str
    student_pseudonym_id: str
    content_uid: str
    state: str = "S0_UNATTEMPTED"
    attempt_count: int = 0
    last_attempt_payload: Any = None
    last_ast_hash: str = ""
    seen_ast_hashes: list[str] = field(default_factory=list)
    seen_answer_signatures: list[str] = field(default_factory=list)
    last_attempt_id: str = ""
    last_diagnosis: Optional[DeterministicErrorDiagnosisPacket] = None
    highest_tier_unlocked: int = 0
    tier3_revealed: bool = False
    transfer_required: bool = False
    transfer_completed: bool = False
    transfer_variant_uid: str = ""
    conceptual_questions_used: int = 0
    assessment_mode: str = "PRACTICE"
    assignment_id: str = ""
    exam_code: str = ""
    messages: list[HintMessage] = field(default_factory=list)
    started_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        now = utc_now_iso()
        if not self.started_at:
            self.started_at = now
        if not self.updated_at:
            self.updated_at = now
        self.seen_ast_hashes = [str(x) for x in (self.seen_ast_hashes or []) if str(x)]
        if self.last_ast_hash and self.last_ast_hash not in self.seen_ast_hashes:
            self.seen_ast_hashes.append(str(self.last_ast_hash))
        self.seen_answer_signatures = [
            str(x) for x in (self.seen_answer_signatures or []) if str(x)
        ]
        self.last_attempt_id = str(self.last_attempt_id or "")
        self.tier3_revealed = bool(
            self.tier3_revealed or self.highest_tier_unlocked >= 3
        )
        self.transfer_required = bool(self.transfer_required)
        self.transfer_completed = bool(self.transfer_completed)
        self.transfer_variant_uid = str(self.transfer_variant_uid or "")
        self.assessment_mode = str(self.assessment_mode or "PRACTICE").strip().upper()
        self.assignment_id = str(self.assignment_id or "")
        self.exam_code = str(self.exam_code or "")
        self.messages = [
            m if isinstance(m, HintMessage) else HintMessage.from_dict(m)
            for m in (self.messages or [])
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "student_pseudonym_id": self.student_pseudonym_id,
            "content_uid": self.content_uid,
            "state": self.state,
            "attempt_count": self.attempt_count,
            "last_attempt_payload": self.last_attempt_payload,
            "last_ast_hash": self.last_ast_hash,
            "seen_ast_hashes": list(self.seen_ast_hashes),
            "seen_answer_signatures": list(self.seen_answer_signatures),
            "last_attempt_id": self.last_attempt_id,
            "last_diagnosis": self.last_diagnosis.to_dict()
            if self.last_diagnosis is not None
            else None,
            "highest_tier_unlocked": self.highest_tier_unlocked,
            "tier3_revealed": self.tier3_revealed,
            "transfer_required": self.transfer_required,
            "transfer_completed": self.transfer_completed,
            "transfer_variant_uid": self.transfer_variant_uid,
            "conceptual_questions_used": self.conceptual_questions_used,
            "assessment_mode": self.assessment_mode,
            "assignment_id": self.assignment_id,
            "exam_code": self.exam_code,
            "messages": [m.to_dict() for m in self.messages],
            "started_at": self.started_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "HintSessionState":
        diag = data.get("last_diagnosis")
        return cls(
            session_id=str(data["session_id"]),
            student_pseudonym_id=str(data["student_pseudonym_id"]),
            content_uid=str(data["content_uid"]),
            state=str(data.get("state", "S0_UNATTEMPTED")),
            attempt_count=int(data.get("attempt_count", 0)),
            last_attempt_payload=data.get("last_attempt_payload"),
            last_ast_hash=str(data.get("last_ast_hash", "")),
            seen_ast_hashes=list(data.get("seen_ast_hashes") or []),
            seen_answer_signatures=list(data.get("seen_answer_signatures") or []),
            last_attempt_id=str(data.get("last_attempt_id", "")),
            last_diagnosis=DeterministicErrorDiagnosisPacket.from_dict(diag)
            if isinstance(diag, Mapping)
            else diag,
            highest_tier_unlocked=int(data.get("highest_tier_unlocked", 0)),
            tier3_revealed=bool(data.get("tier3_revealed", False)),
            transfer_required=bool(data.get("transfer_required", False)),
            transfer_completed=bool(data.get("transfer_completed", False)),
            transfer_variant_uid=str(data.get("transfer_variant_uid", "")),
            conceptual_questions_used=int(data.get("conceptual_questions_used", 0)),
            assessment_mode=str(data.get("assessment_mode", "PRACTICE")),
            assignment_id=str(data.get("assignment_id", "")),
            exam_code=str(data.get("exam_code", "")),
            messages=[
                m if isinstance(m, HintMessage) else HintMessage.from_dict(m)
                for m in (data.get("messages") or [])
            ],
            started_at=str(data.get("started_at", "")),
            updated_at=str(data.get("updated_at", "")),
        )


@dataclass(frozen=True)
class InferenceResponse:
    """Kết quả trả về thống nhất từ mọi InferenceAdapter (Local / Redacted API / Offline)."""

    text: str
    inference_provider: str
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    vram_wait_ms: float = 0.0
    redaction_count: int = 0
    fallback_used: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "text", str(self.text or ""))
        object.__setattr__(self, "inference_provider", str(self.inference_provider))
        object.__setattr__(self, "latency_ms", float(self.latency_ms))
        object.__setattr__(self, "prompt_tokens", int(self.prompt_tokens))
        object.__setattr__(self, "completion_tokens", int(self.completion_tokens))
        object.__setattr__(self, "vram_wait_ms", float(self.vram_wait_ms))
        object.__setattr__(self, "redaction_count", int(self.redaction_count))
        object.__setattr__(self, "fallback_used", bool(self.fallback_used))

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "inference_provider": self.inference_provider,
            "latency_ms": self.latency_ms,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "vram_wait_ms": self.vram_wait_ms,
            "redaction_count": self.redaction_count,
            "fallback_used": self.fallback_used,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "InferenceResponse":
        return cls(
            text=str(data.get("text", "")),
            inference_provider=str(data.get("inference_provider", "deterministic_offline")),
            latency_ms=float(data.get("latency_ms", 0.0)),
            prompt_tokens=int(data.get("prompt_tokens", 0)),
            completion_tokens=int(data.get("completion_tokens", 0)),
            vram_wait_ms=float(data.get("vram_wait_ms", 0.0)),
            redaction_count=int(data.get("redaction_count", 0)),
            fallback_used=bool(data.get("fallback_used", False)),
        )


@dataclass(frozen=True)
class MasterySnapshot:
    """Ảnh chụp năng lực thành thạo trên 1 trục (Bài học 16–32 hoặc Chỉ báo NLc)."""

    student_pseudonym_id: str
    axis_type: str
    axis_key: str
    mastery_score: float
    raw_pass_rate: float
    hdi: float
    n_items: int
    band: str
    confidence: str = "ASSESSED"
    elo_rating: float = 0.0
    elo_uncertainty: float = 1.0
    updated_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "student_pseudonym_id", str(self.student_pseudonym_id))
        object.__setattr__(self, "axis_type", str(self.axis_type))
        object.__setattr__(self, "axis_key", str(self.axis_key))
        object.__setattr__(self, "mastery_score", float(self.mastery_score))
        object.__setattr__(self, "raw_pass_rate", float(self.raw_pass_rate))
        object.__setattr__(self, "hdi", float(self.hdi))
        object.__setattr__(self, "n_items", int(self.n_items))
        object.__setattr__(self, "band", str(self.band))
        object.__setattr__(self, "confidence", str(self.confidence or "ASSESSED"))
        object.__setattr__(self, "elo_rating", float(self.elo_rating))
        object.__setattr__(self, "elo_uncertainty", float(self.elo_uncertainty))
        object.__setattr__(
            self,
            "updated_at",
            str(self.updated_at) if self.updated_at else utc_now_iso(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "student_pseudonym_id": self.student_pseudonym_id,
            "axis_type": self.axis_type,
            "axis_key": self.axis_key,
            "mastery_score": self.mastery_score,
            "raw_pass_rate": self.raw_pass_rate,
            "hdi": self.hdi,
            "n_items": self.n_items,
            "band": self.band,
            "confidence": self.confidence,
            "elo_rating": self.elo_rating,
            "elo_uncertainty": self.elo_uncertainty,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MasterySnapshot":
        n_items = int(data.get("n_items", 0))
        default_conf = (
            "UNASSESSED"
            if n_items <= 0
            else ("LOW_CONFIDENCE" if n_items == 1 else "ASSESSED")
        )
        return cls(
            student_pseudonym_id=str(data["student_pseudonym_id"]),
            axis_type=str(data["axis_type"]),
            axis_key=str(data["axis_key"]),
            mastery_score=float(data.get("mastery_score", 0.0)),
            raw_pass_rate=float(data.get("raw_pass_rate", 0.0)),
            hdi=float(data.get("hdi", 0.0)),
            n_items=n_items,
            band=str(data.get("band", default_conf)),
            confidence=str(data.get("confidence", default_conf)),
            elo_rating=float(data.get("elo_rating", 0.0)),
            elo_uncertainty=float(data.get("elo_uncertainty", 1.0)),
            updated_at=str(data.get("updated_at", "")),
        )


@dataclass(frozen=True)
class AttemptRecord:
    """Bản ghi lượt làm bài khớp đúng 25 cột SPSS chuẩn + 4 cột ngữ cảnh phiên/khảo thí."""

    attempt_id: str
    student_pseudonym_id: str
    content_uid: str
    item_id: str
    blueprint_id: str
    bai_hoc: str
    chi_bao_NLc_json: str
    muc_do: str
    loai_cau_hoi: str
    attempt_seq: int
    ast_delta: int = 0
    tier_unlocked: int = 0
    sandbox_status: str = ""
    error_type: str = ""
    error_line: Optional[int] = None
    raw_score: float = 0.0
    hint_adjusted_mastery: float = 0.0
    hdi: float = 0.0
    gaming_suspected: int = 0
    dwell_sec: float = 0.0
    latency_ms: float = 0.0
    vram_lock_wait_ms: float = 0.0
    leak_filter_triggered: int = 0
    inference_provider: str = "grader_only"
    created_at: str = ""
    session_id: str = ""
    assessment_mode: str = "PRACTICE"
    assignment_id: str = ""
    exam_code: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "attempt_id", str(self.attempt_id))
        object.__setattr__(self, "student_pseudonym_id", str(self.student_pseudonym_id))
        object.__setattr__(self, "content_uid", str(self.content_uid))
        object.__setattr__(self, "item_id", str(self.item_id))
        object.__setattr__(self, "blueprint_id", str(self.blueprint_id or ""))
        object.__setattr__(self, "bai_hoc", str(self.bai_hoc))
        raw_nlc = self.chi_bao_NLc_json
        if isinstance(raw_nlc, (list, tuple, set)):
            nlc_json = json.dumps(list(raw_nlc), ensure_ascii=False)
        else:
            nlc_json = str(raw_nlc or "[]")
        object.__setattr__(self, "chi_bao_NLc_json", nlc_json)
        object.__setattr__(self, "muc_do", str(self.muc_do))
        object.__setattr__(self, "loai_cau_hoi", str(self.loai_cau_hoi))
        object.__setattr__(self, "attempt_seq", int(self.attempt_seq))
        object.__setattr__(self, "ast_delta", int(self.ast_delta))
        object.__setattr__(self, "tier_unlocked", int(self.tier_unlocked))
        object.__setattr__(self, "sandbox_status", str(self.sandbox_status or ""))
        object.__setattr__(self, "error_type", str(self.error_type or ""))
        if self.error_line is not None:
            object.__setattr__(self, "error_line", int(self.error_line))
        object.__setattr__(self, "raw_score", float(self.raw_score))
        object.__setattr__(
            self, "hint_adjusted_mastery", float(self.hint_adjusted_mastery)
        )
        object.__setattr__(self, "hdi", float(self.hdi))
        object.__setattr__(self, "gaming_suspected", int(bool(self.gaming_suspected)))
        object.__setattr__(self, "dwell_sec", float(self.dwell_sec))
        object.__setattr__(self, "latency_ms", float(self.latency_ms))
        object.__setattr__(self, "vram_lock_wait_ms", float(self.vram_lock_wait_ms))
        object.__setattr__(
            self, "leak_filter_triggered", int(bool(self.leak_filter_triggered))
        )
        object.__setattr__(
            self,
            "inference_provider",
            str(self.inference_provider or "grader_only"),
        )
        object.__setattr__(
            self,
            "created_at",
            str(self.created_at) if self.created_at else utc_now_iso(),
        )
        object.__setattr__(self, "session_id", str(self.session_id or ""))
        object.__setattr__(
            self,
            "assessment_mode",
            str(self.assessment_mode or "PRACTICE").strip().upper(),
        )
        object.__setattr__(self, "assignment_id", str(self.assignment_id or ""))
        object.__setattr__(self, "exam_code", str(self.exam_code or ""))

    @property
    def chi_bao_NLc(self) -> tuple[str, ...]:
        """Giải mã danh sách chỉ báo NLc từ chuỗi JSON."""
        try:
            parsed = json.loads(self.chi_bao_NLc_json)
            if isinstance(parsed, list):
                return tuple(str(x) for x in parsed)
        except Exception:
            pass
        return ()

    def to_row_tuple(self) -> tuple[Any, ...]:
        """Trả về bộ 25 giá trị đúng thứ tự ATTEMPT_COLUMNS chuẩn SPSS."""
        return tuple(getattr(self, col) for col in ATTEMPT_COLUMNS)

    def to_extended_row_tuple(self) -> tuple[Any, ...]:
        """Trả về bộ 29 giá trị đúng thứ tự ATTEMPT_EXTENDED_COLUMNS cho SQLite v2."""
        return tuple(getattr(self, col) for col in ATTEMPT_EXTENDED_COLUMNS)

    def to_dict(
        self,
        include_extended: bool = False,
        *,
        extended: bool = False,
    ) -> dict[str, Any]:
        cols = (
            ATTEMPT_EXTENDED_COLUMNS
            if bool(include_extended or extended)
            else ATTEMPT_COLUMNS
        )
        return {col: getattr(self, col) for col in cols}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AttemptRecord":
        kwargs: dict[str, Any] = {col: data.get(col) for col in ATTEMPT_COLUMNS}
        for ext_col, default_val in (
            ("session_id", ""),
            ("assessment_mode", "PRACTICE"),
            ("assignment_id", ""),
            ("exam_code", ""),
        ):
            if ext_col in data and data[ext_col] is not None:
                kwargs[ext_col] = data[ext_col]
            else:
                kwargs[ext_col] = default_val
        return cls(**kwargs)

    @classmethod
    def from_row(cls, row: Sequence[Any]) -> "AttemptRecord":
        if len(row) == len(ATTEMPT_COLUMNS):
            return cls(**dict(zip(ATTEMPT_COLUMNS, row)))
        if len(row) == len(ATTEMPT_EXTENDED_COLUMNS):
            return cls(**dict(zip(ATTEMPT_EXTENDED_COLUMNS, row)))
        raise ValueError(
            f"Expected {len(ATTEMPT_COLUMNS)} or {len(ATTEMPT_EXTENDED_COLUMNS)} "
            f"columns for AttemptRecord, got {len(row)}"
        )


@dataclass(frozen=True)
class RecommendationItem:
    """Một suất bài tập trong kế hoạch luyện tập thích ứng 60/20/20."""

    public_item: PublicItemDTO
    slot_type: str
    target_axis: str = ""
    priority_score: float = 0.0
    reason: str = ""
    is_isomorphic_variant: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.public_item, PublicItemDTO):
            object.__setattr__(
                self, "public_item", PublicItemDTO.from_dict(self.public_item)
            )
        object.__setattr__(self, "slot_type", str(self.slot_type))
        object.__setattr__(self, "target_axis", str(self.target_axis or ""))
        object.__setattr__(self, "priority_score", float(self.priority_score))
        object.__setattr__(self, "reason", str(self.reason or ""))
        object.__setattr__(self, "is_isomorphic_variant", bool(self.is_isomorphic_variant))

    def to_dict(self) -> dict[str, Any]:
        return {
            "public_item": self.public_item.to_dict(),
            "slot_type": self.slot_type,
            "target_axis": self.target_axis,
            "priority_score": self.priority_score,
            "reason": self.reason,
            "is_isomorphic_variant": self.is_isomorphic_variant,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RecommendationItem":
        return cls(
            public_item=PublicItemDTO.from_dict(data["public_item"]),
            slot_type=str(data.get("slot_type", "GAP_REMEDIATION")),
            target_axis=str(data.get("target_axis", "")),
            priority_score=float(data.get("priority_score", 0.0)),
            reason=str(data.get("reason", "")),
            is_isomorphic_variant=bool(data.get("is_isomorphic_variant", False)),
        )


@dataclass(frozen=True)
class RecommendationPlan:
    """Kế hoạch trộn đề luyện tập thích ứng (<60%) gồm 3 nhóm suất 60/20/20."""

    student_pseudonym_id: str
    items: tuple[RecommendationItem, ...] = ()
    weak_lessons: tuple[str, ...] = ()
    weak_nlc: tuple[str, ...] = ()
    gap_ratio: float = 0.0
    diagnostic_ratio: float = 0.0
    consolidation_ratio: float = 0.0
    generated_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "student_pseudonym_id", str(self.student_pseudonym_id))
        normalized_items = tuple(
            it if isinstance(it, RecommendationItem) else RecommendationItem.from_dict(it)
            for it in (self.items or ())
        )
        object.__setattr__(self, "items", normalized_items)
        object.__setattr__(self, "weak_lessons", _as_str_tuple(self.weak_lessons))
        object.__setattr__(self, "weak_nlc", _as_str_tuple(self.weak_nlc))
        object.__setattr__(self, "gap_ratio", float(self.gap_ratio))
        object.__setattr__(self, "diagnostic_ratio", float(self.diagnostic_ratio))
        object.__setattr__(self, "consolidation_ratio", float(self.consolidation_ratio))
        object.__setattr__(
            self,
            "generated_at",
            str(self.generated_at) if self.generated_at else utc_now_iso(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "student_pseudonym_id": self.student_pseudonym_id,
            "items": [it.to_dict() for it in self.items],
            "weak_lessons": list(self.weak_lessons),
            "weak_nlc": list(self.weak_nlc),
            "gap_ratio": self.gap_ratio,
            "diagnostic_ratio": self.diagnostic_ratio,
            "consolidation_ratio": self.consolidation_ratio,
            "generated_at": self.generated_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RecommendationPlan":
        return cls(
            student_pseudonym_id=str(data["student_pseudonym_id"]),
            items=tuple(
                RecommendationItem.from_dict(it) for it in (data.get("items") or ())
            ),
            weak_lessons=tuple(data.get("weak_lessons") or ()),
            weak_nlc=tuple(data.get("weak_nlc") or ()),
            gap_ratio=float(data.get("gap_ratio", 0.0)),
            diagnostic_ratio=float(data.get("diagnostic_ratio", 0.0)),
            consolidation_ratio=float(data.get("consolidation_ratio", 0.0)),
            generated_at=str(data.get("generated_at", "")),
        )


@dataclass(frozen=True)
class SurveyResponseRecord:
    """Bản ghi phiếu khảo sát trải nghiệm học sinh chuẩn SUS (Brooke, 1996) + TAM mở rộng."""

    survey_id: str
    student_pseudonym_id: str
    sus_q1: int
    sus_q2: int
    sus_q3: int
    sus_q4: int
    sus_q5: int
    sus_q6: int
    sus_q7: int
    sus_q8: int
    sus_q9: int
    sus_q10: int
    tam_pu_1: int
    tam_pu_2: int
    tam_pu_3: int
    tam_peou_1: int
    tam_peou_2: int
    tam_peou_3: int
    tam_socratic_1: int
    tam_socratic_2: int
    tam_socratic_3: int
    tam_bi_1: int
    tam_bi_2: int
    cohort_tag: str = ""
    assignment_id: str = ""
    sus_score: float = -1.0
    tam_pu_mean: float = -1.0
    tam_peou_mean: float = -1.0
    tam_socratic_mean: float = -1.0
    tam_bi_mean: float = -1.0
    tam_overall_mean: float = -1.0
    open_feedback: str = ""
    pii_redacted_count: int = 0
    submitted_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "survey_id", str(self.survey_id).strip())
        object.__setattr__(
            self, "student_pseudonym_id", str(self.student_pseudonym_id).strip()
        )
        object.__setattr__(self, "cohort_tag", str(self.cohort_tag or "").strip())
        object.__setattr__(self, "assignment_id", str(self.assignment_id or "").strip())

        sus_vals: list[int] = []
        for idx in range(1, 11):
            fname = f"sus_q{idx}"
            iv = _validate_likert_1_to_5(getattr(self, fname), fname)
            object.__setattr__(self, fname, iv)
            sus_vals.append(iv)

        tam_fields = (
            "tam_pu_1",
            "tam_pu_2",
            "tam_pu_3",
            "tam_peou_1",
            "tam_peou_2",
            "tam_peou_3",
            "tam_socratic_1",
            "tam_socratic_2",
            "tam_socratic_3",
            "tam_bi_1",
            "tam_bi_2",
        )
        for fname in tam_fields:
            iv = _validate_likert_1_to_5(getattr(self, fname), fname)
            object.__setattr__(self, fname, iv)

        computed_sus = compute_brooke_sus_score(sus_vals)
        object.__setattr__(self, "sus_score", computed_sus)

        pu_mean = round((self.tam_pu_1 + self.tam_pu_2 + self.tam_pu_3) / 3.0, 4)
        peou_mean = round(
            (self.tam_peou_1 + self.tam_peou_2 + self.tam_peou_3) / 3.0, 4
        )
        soc_mean = round(
            (self.tam_socratic_1 + self.tam_socratic_2 + self.tam_socratic_3) / 3.0, 4
        )
        bi_mean = round((self.tam_bi_1 + self.tam_bi_2) / 2.0, 4)
        overall_mean = round(
            sum(int(getattr(self, f)) for f in tam_fields) / float(len(tam_fields)), 4
        )
        object.__setattr__(self, "tam_pu_mean", pu_mean)
        object.__setattr__(self, "tam_peou_mean", peou_mean)
        object.__setattr__(self, "tam_socratic_mean", soc_mean)
        object.__setattr__(self, "tam_bi_mean", bi_mean)
        object.__setattr__(self, "tam_overall_mean", overall_mean)
        object.__setattr__(self, "open_feedback", str(self.open_feedback or "").strip())
        object.__setattr__(
            self, "pii_redacted_count", max(0, int(self.pii_redacted_count))
        )
        object.__setattr__(
            self,
            "submitted_at",
            str(self.submitted_at) if self.submitted_at else utc_now_iso(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {col: getattr(self, col) for col in SURVEY_COLUMNS}

    def to_spss_row(self) -> tuple[Any, ...]:
        return tuple(getattr(self, col) for col in SURVEY_COLUMNS)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SurveyResponseRecord":
        return cls(
            survey_id=str(data["survey_id"]),
            student_pseudonym_id=str(data["student_pseudonym_id"]),
            cohort_tag=str(data.get("cohort_tag", "")),
            assignment_id=str(data.get("assignment_id", "")),
            sus_q1=int(data["sus_q1"]),
            sus_q2=int(data["sus_q2"]),
            sus_q3=int(data["sus_q3"]),
            sus_q4=int(data["sus_q4"]),
            sus_q5=int(data["sus_q5"]),
            sus_q6=int(data["sus_q6"]),
            sus_q7=int(data["sus_q7"]),
            sus_q8=int(data["sus_q8"]),
            sus_q9=int(data["sus_q9"]),
            sus_q10=int(data["sus_q10"]),
            tam_pu_1=int(data["tam_pu_1"]),
            tam_pu_2=int(data["tam_pu_2"]),
            tam_pu_3=int(data["tam_pu_3"]),
            tam_peou_1=int(data["tam_peou_1"]),
            tam_peou_2=int(data["tam_peou_2"]),
            tam_peou_3=int(data["tam_peou_3"]),
            tam_socratic_1=int(data["tam_socratic_1"]),
            tam_socratic_2=int(data["tam_socratic_2"]),
            tam_socratic_3=int(data["tam_socratic_3"]),
            tam_bi_1=int(data["tam_bi_1"]),
            tam_bi_2=int(data["tam_bi_2"]),
            open_feedback=str(data.get("open_feedback", "")),
            pii_redacted_count=int(data.get("pii_redacted_count", 0)),
            submitted_at=str(data.get("submitted_at", "")),
        )


__all__ = [
    "ATTEMPT_COLUMNS",
    "ATTEMPT_EXTENDED_COLUMNS",
    "SURVEY_COLUMNS",
    "MERGED_RESEARCH_COLUMNS",
    "SECRET_FIELD_NAMES",
    "compute_brooke_sus_score",
    "utc_now_iso",
    "TestCase",
    "ASTFeatures",
    "PublicItemDTO",
    "SecretEnvelope",
    "CanonicalQuestion",
    "VisibleTestDiff",
    "DeterministicErrorDiagnosisPacket",
    "HintMessage",
    "HintSessionState",
    "InferenceResponse",
    "MasterySnapshot",
    "AttemptRecord",
    "RecommendationItem",
    "RecommendationPlan",
    "SurveyResponseRecord",
]

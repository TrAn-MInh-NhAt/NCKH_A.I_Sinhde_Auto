# -*- coding: utf-8 -*-
"""
PayloadRedactor (`inference/redactor.py`):
Tường lửa Redaction bắt buộc trước mọi gói tin gửi tới API ngoài (OpenAI-compatible
Groq / OpenRouter / Gemini):
1. Allowlist Cấu trúc: chỉ đóng gói trường công khai từ `PublicItemDTO` (Vault B PRACTICE)
   và `DeterministicErrorDiagnosisPacket` — về mặt cấu trúc không thể mang theo bất kỳ
   trường nào của `SecretEnvelope` hay câu hỏi Vault A (`SUMMATIVE`).
2. Bộ tẩy Regex PII Việt Nam: quét sạch email, số điện thoại VN, mã số HS/CCCD 8–12 chữ số,
   URL/IP và các cụm định danh tiếng Việt (họ tên, lớp 10..., trường THPT...).
3. Nhật ký kiểm toán gửi đi (`data/redaction_audit.jsonl`): ghi hash SHA-256, kích thước byte,
   số lần tẩy PII và xác nhận Vault B — TUYỆT ĐỐI KHÔNG ghi PII thô.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from student_module.schemas.models import (
    SECRET_FIELD_NAMES,
    DeterministicErrorDiagnosisPacket,
    PublicItemDTO,
    utc_now_iso,
)

_AUDIT_LOCK = threading.Lock()

# Các mẫu nhận diện PII tiếng Việt & định danh cá nhân (ARCH-02: không phá hằng số code / "lớp 10")
_PII_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Email
    (
        re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"),
        "[REDACTED_EMAIL]",
    ),
    # URL (http/https/www)
    (
        re.compile(r"(?:https?://[^\s'\"<>]+|\bwww\.[^\s'\"<>]+)", re.IGNORECASE),
        "[REDACTED_URL]",
    ),
    # Địa chỉ IPv4
    (
        re.compile(
            r"(?<!\d)(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
            r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\d)"
        ),
        "[REDACTED_IP]",
    ),
    # Số điện thoại Việt Nam (+84 hoặc 0 + đầu số 3/5/7/8/9 + 8 chữ số, cho phép dấu cách/chấm/gạch)
    (
        re.compile(r"(?<!\d)(?:\+84|0)[35789](?:[\s.\-]?\d){8}(?!\d)"),
        "[REDACTED_PHONE]",
    ),
    # Trường THPT / THCS
    (
        re.compile(
            r"\b(?:trường|truong)\s+(?:thpt|thcs|ptth)\b[^\n,.;\"'()]*",
            re.IGNORECASE | re.UNICODE,
        ),
        "[REDACTED_SCHOOL]",
    ),
    # Họ và tên / Tên học sinh có dấu phân cách tường minh (: hoặc =) để không ăn nhầm câu văn đề bài
    (
        re.compile(
            r"\b(?:họ\s*(?:và\s*)?tên|ho\s*(?:va\s*)?ten|tên\s*học\s*sinh|ten\s*hoc\s*sinh|"
            r"học\s*sinh|hoc\s*sinh|hs)\s*[:=]\s*[^\n,.;#\"'()\-]{2,60}",
            re.IGNORECASE | re.UNICODE,
        ),
        "[REDACTED_NAME]",
    ),
    (
        re.compile(
            r"\b(?:em\s*tên\s*(?:là)|tên\s*em\s*(?:là))\s+[^\n,.;#\"'()\-]{2,60}",
            re.IGNORECASE | re.UNICODE,
        ),
        "[REDACTED_NAME]",
    ),
    (
        re.compile(
            r"\b(?:[Ee]m|[Mm]ình|[Tt]ôi)\s+là\s+[A-ZĐÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ][a-zđà-ỹ]+(?:\s+[A-ZĐÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ][a-zđà-ỹ]+){1,4}",
            re.UNICODE,
        ),
        "[REDACTED_NAME]",
    ),
    # Lớp học cụ thể (bắt buộc có hậu tố lớp như 10A1, 10B, 10/2, 10CTin — KHÔNG khớp "lớp 10" chung!)
    (
        re.compile(
            r"\b(?:lớp|lop)\s*(?:10|11|12)(?:[A-Za-zÀ-ỹ]+\d*|\s+[A-Za-z]{1,3}\d+|\s*/\s*\d+)\b",
            re.IGNORECASE | re.UNICODE,
        ),
        "[REDACTED_CLASS]",
    ),
    # Nhãn mã số học sinh / MSSV / SBD / CCCD / CMND có kèm giá trị (kể cả khoảng trắng/gạch nối)
    (
        re.compile(
            r"\b(?:cccd|cmnd|căn\s*cước|can\s*cuoc|chứng\s*minh|chung\s*minh|mshs|"
            r"mã\s*(?:số\s*)?(?:hs|học\s*sinh|sinh\s*viên|định\s*danh)|"
            r"ma\s*(?:so\s*)?(?:hs|hoc\s*sinh|sinh\s*vien|dinh\s*danh)|"
            r"mssv|sbd|số\s*báo\s*danh|so\s*bao\s*danh)\s*[:=\-#]?\s*"
            r"(?:\d[\d\s.\-]{6,14}\d|[a-zA-Z0-9_\-]{4,20})\b",
            re.IGNORECASE | re.UNICODE,
        ),
        "[REDACTED_STUDENT_ID]",
    ),
    # CCCD Việt Nam 12 chữ số đứng độc lập bắt đầu bằng mã tỉnh 001..096 (không bao giờ trùng hằng số int Python 3 như 1000000007)
    (
        re.compile(r"(?<!\d)0(?:0[1-9]|[1-8]\d|9[0-6])[0-3]\d{8}(?!\d)"),
        "[REDACTED_ID]",
    ),
)

# Mẫu tẩy giá trị chuỗi gán cho biến họ tên trong mã bài nộp học sinh (giữ nguyên cú pháp biến Python)
_STUDENT_QUOTED_NAME_ASSIGN_RE = re.compile(
    r"\b(ho_ten|hoten|ho_va_ten|ten_hs|ten_hoc_sinh|student_name)(\s*=\s*)(['\"])([^'\"\r\n]{2,60})\3",
    re.IGNORECASE | re.UNICODE,
)

_ALLOWED_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "lesson_code",
        "question_type",
        "difficulty",
        "tier",
        "public_stem_redacted",
        "student_code_scrubbed",
        "error_type",
        "error_line",
        "sandbox_status",
        "sanitized_error_msg",
        "ast_rubric_violations",
        "public_diff_summary",
        "glossary_keywords",
        "conceptual_question_scrubbed",
    }
)


def scrub_vietnamese_pii(
    text: str,
    *,
    scrub_quoted_name_vars: bool = True,
) -> tuple[str, int]:
    """
    Quét và thay thế toàn bộ PII Việt Nam trong văn bản/mã nguồn thành `[REDACTED_*]`.
    - Bảo toàn 100% hằng số Python hợp lệ (`MOD = 1000000007`) và cụm chung `"Tin học lớp 10"`.
    - Nếu `scrub_quoted_name_vars=True` (dành cho dữ liệu học sinh nhập), thay giá trị chuỗi
      trong `ho_ten = '...'` thành `ho_ten = '[REDACTED_NAME]'` mà vẫn giữ khung biến code.
    Trả về `(cleaned_text, redaction_count)`.
    """
    cleaned = str(text or "")
    if not cleaned:
        return "", 0
    total_count = 0
    if scrub_quoted_name_vars:
        def _sub_quoted_name(match: re.Match[str]) -> str:
            nonlocal total_count
            val = match.group(4).strip()
            if not val or val.startswith("[REDACTED"):
                return match.group(0)
            total_count += 1
            return f"{match.group(1)}{match.group(2)}{match.group(3)}[REDACTED_NAME]{match.group(3)}"

        cleaned = _STUDENT_QUOTED_NAME_ASSIGN_RE.sub(_sub_quoted_name, cleaned)

    for pattern, token in _PII_PATTERNS:
        cleaned, count = pattern.subn(token, cleaned)
        total_count += count
    return cleaned, total_count


class PayloadRedactor:
    """
    Bộ dựng gói tin allowlist và tường lửa tẩy PII trước khi gọi API ngoài.
    """

    def __init__(self, audit_log_path: Optional[Path | str] = None) -> None:
        self.audit_log_path: Optional[Path] = (
            Path(audit_log_path) if audit_log_path is not None else None
        )

    def scrub_text(self, text: str) -> tuple[str, int]:
        """Tẩy PII tiếng Việt khỏi một chuỗi văn bản bất kỳ."""
        return scrub_vietnamese_pii(text)

    def redact_text(
        self,
        text: str,
        *,
        is_public_prompt: bool = False,
    ) -> tuple[str, int]:
        """Tẩy PII tiếng Việt (hỗ trợ chế độ `is_public_prompt=True` cho đề bài chuẩn từ Vault B)."""
        return scrub_vietnamese_pii(
            text, scrub_quoted_name_vars=not is_public_prompt
        )

    def build_redacted_payload(
        self,
        public_item: PublicItemDTO,
        diagnosis: Optional[DeterministicErrorDiagnosisPacket],
        student_code_or_ans: str,
        glossary_keywords: Sequence[str] = (),
        tier: int = 1,
        conceptual_question: str = "",
    ) -> tuple[dict[str, Any], int]:
        """
        Xây dựng gói tin gửi đi theo danh sách cho phép nghiêm ngặt (Structural Allowlist).
        - Ném `TypeError` nếu không truyền đúng `PublicItemDTO` (chặn nhầm `SecretEnvelope`).
        - Ném `PermissionError` nếu `public_item.usage_scope != "PRACTICE"` (chặn Vault A).
        - Trả về `(payload_dict, redaction_count)`.
        """
        if not isinstance(public_item, PublicItemDTO):
            raise TypeError(
                "PayloadRedactor chỉ chấp nhận PublicItemDTO, tuyệt đối không nhận "
                "SecretEnvelope hay CanonicalQuestion."
            )
        if str(public_item.usage_scope).strip().upper() != "PRACTICE":
            raise PermissionError(
                f"Từ chối gửi dữ liệu ra API ngoài: câu hỏi '{public_item.content_uid}' "
                f"thuộc phạm vi '{public_item.usage_scope}' (chỉ cho phép Vault B PRACTICE)."
            )

        total_redactions = 0

        # Dựng mô tả đề bài công khai (chỉ từ trường public)
        stem_parts: list[str] = []
        if public_item.stem:
            stem_parts.append(public_item.stem)
        if public_item.tinh_huong and public_item.tinh_huong not in public_item.stem:
            stem_parts.append(public_item.tinh_huong)
        if (
            public_item.yeu_cau_hoc_sinh
            and public_item.yeu_cau_hoc_sinh not in public_item.stem
        ):
            stem_parts.append(public_item.yeu_cau_hoc_sinh)
        if public_item.choices:
            choice_lines = [
                f"{k}. {public_item.choices[k]}" for k in sorted(public_item.choices)
            ]
            stem_parts.append("Phương án: " + " | ".join(choice_lines))
        if public_item.tf_statements:
            tf_lines = [
                f"{k}) {public_item.tf_statements[k]}"
                for k in sorted(public_item.tf_statements)
            ]
            stem_parts.append("Mệnh đề: " + " | ".join(tf_lines))

        raw_stem = "\n".join(stem_parts).strip()
        # Đề bài từ Vault B là dữ liệu bài tập chuẩn, không phá chuỗi mẫu `ho_ten = '...'` của đề bài
        scrubbed_stem, c_stem = scrub_vietnamese_pii(
            raw_stem, scrub_quoted_name_vars=False
        )
        total_redactions += c_stem

        scrubbed_student, c_student = scrub_vietnamese_pii(
            str(student_code_or_ans or ""), scrub_quoted_name_vars=True
        )
        total_redactions += c_student

        scrubbed_err = ""
        public_diffs: list[dict[str, Any]] = []
        ast_violations: list[str] = []
        error_type: Optional[str] = None
        error_line: Optional[int] = None
        sandbox_status = "UNATTEMPTED"

        if diagnosis is not None:
            sandbox_status = str(diagnosis.status)
            error_type = diagnosis.error_type
            error_line = diagnosis.error_line
            scrubbed_err, c_err = scrub_vietnamese_pii(diagnosis.sanitized_error_msg)
            total_redactions += c_err
            for viol in diagnosis.ast_rubric_violations:
                sv, c_v = scrub_vietnamese_pii(viol)
                total_redactions += c_v
                ast_violations.append(sv)
            # Chỉ lấy đối chiếu từ visible_diffs công khai (tuyệt đối không có hidden_tests)
            for diff in diagnosis.visible_diffs[:2]:
                in_s, c1 = scrub_vietnamese_pii(diff.input_summary)
                exp_s, c2 = scrub_vietnamese_pii(diff.expected_output)
                act_s, c3 = scrub_vietnamese_pii(diff.actual_output)
                total_redactions += c1 + c2 + c3
                public_diffs.append(
                    {
                        "test_name": diff.test_name,
                        "passed": bool(diff.passed),
                        "input_summary": in_s[:160],
                        "expected_output": exp_s[:160],
                        "actual_output": act_s[:160],
                        "status": diff.status,
                    }
                )

        clean_keywords: list[str] = []
        for kw in glossary_keywords[:6]:
            skw, c_kw = scrub_vietnamese_pii(str(kw))
            total_redactions += c_kw
            if skw.strip():
                clean_keywords.append(skw.strip())

        payload: dict[str, Any] = {
            "lesson_code": public_item.bai_hoc,
            "question_type": public_item.loai_cau_hoi,
            "difficulty": public_item.muc_do,
            "tier": int(tier),
            "public_stem_redacted": scrubbed_stem[:900],
            "student_code_scrubbed": scrubbed_student[:1200],
            "error_type": error_type,
            "error_line": error_line,
            "sandbox_status": sandbox_status,
            "sanitized_error_msg": scrubbed_err[:300],
            "ast_rubric_violations": ast_violations[:4],
            "public_diff_summary": public_diffs,
            "glossary_keywords": clean_keywords,
        }

        if conceptual_question and str(conceptual_question).strip():
            scrubbed_q, c_q = scrub_vietnamese_pii(str(conceptual_question).strip())
            total_redactions += c_q
            payload["conceptual_question_scrubbed"] = scrubbed_q[:400]

        # Kiểm chứng cấu trúc allowlist lần cuối: bảo đảm 0 khóa bí mật lọt qua
        forbidden_overlap = (set(payload.keys()) & SECRET_FIELD_NAMES) | (
            set(payload.keys()) - _ALLOWED_PAYLOAD_KEYS
        )
        if forbidden_overlap:
            raise PermissionError(
                f"Phát hiện trường ngoài allowlist trong gói Redactor: {sorted(forbidden_overlap)}"
            )

        return payload, total_redactions

    def log_audit(
        self,
        payload: Mapping[str, Any],
        redaction_count: int,
        provider: str,
        vault_verified_practice: bool = True,
    ) -> dict[str, Any]:
        """
        Ghi 1 dòng JSONL kiểm toán vào `audit_log_path` (CHỈ lưu SHA-256 và số liệu,
        TUYỆT ĐỐI KHÔNG lưu PII hay nội dung bài làm).
        """
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode(
            "utf-8"
        )
        entry = {
            "ts": utc_now_iso(),
            "sha256_payload": hashlib.sha256(serialized).hexdigest(),
            "bytes_sent": len(serialized),
            "redaction_count": int(redaction_count),
            "provider": str(provider),
            "vault_verified_practice": bool(vault_verified_practice),
        }

        if self.audit_log_path is not None:
            self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(entry, ensure_ascii=False) + "\n"
            with _AUDIT_LOCK:
                with self.audit_log_path.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write(line)
                    fh.flush()
                    os.fsync(fh.fileno())
        return entry


__all__ = [
    "PayloadRedactor",
    "scrub_vietnamese_pii",
]

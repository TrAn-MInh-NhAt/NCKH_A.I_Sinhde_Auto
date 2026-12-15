# -*- coding: utf-8 -*-
"""
QuestionVault: Kiến trúc Kho Kép Chống Rò rỉ (Dual-Vault — Vault A SUMMATIVE vs
Vault B PRACTICE), ghi JSON nguyên tử (`tmp + flush + fsync + os.replace`),
bộ lọc chống nhiễm chéo (`param_fingerprint` + Cosine/Token >= 0.85) và
cấp phát biến thể đẳng cấu cho Phân hệ Học sinh (Mục 3.2–3.3 & Mục 5.2).
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Collection, Iterator, Mapping, Optional

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from student_module.config import StudentModuleConfig
from student_module.schemas.models import (
    CanonicalQuestion,
    PublicItemDTO,
    SecretEnvelope,
)
from student_module.schemas.normalizer import (
    SchemaNormalizer,
    cosine_similarity,
    normalize_lesson,
    normalize_question_type,
    token_tf_vector,
)

logger = logging.getLogger(__name__)

_WRITE_LOCK = threading.RLock()


class ContaminationError(ValueError):
    """Ném ra khi một câu luyện tập nhiễm chéo với Vault A (kho đề thi SUMMATIVE)."""


_HELD_LOCK_PATHS = threading.local()


@contextmanager
def cross_process_file_lock(
    target_path: Path | str, timeout_sec: float = 10.0
) -> Iterator[None]:
    """
    Khóa liên tiến trình (`msvcrt.locking` trên Windows, `fcntl.flock` trên POSIX)
    kết hợp `_WRITE_LOCK` đa luồng và bộ đếm re-entrant theo luồng để bảo vệ chu trình
    Read-Modify-Write JSON (`STOR-02`, `STOR-05`).
    """
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = (target.parent / f".{target.name}.lock").resolve()
    lock_key = str(lock_path).lower()

    held_map: dict[str, int] = getattr(_HELD_LOCK_PATHS, "counts", None)
    if held_map is None:
        held_map = {}
        _HELD_LOCK_PATHS.counts = held_map

    if held_map.get(lock_key, 0) > 0:
        held_map[lock_key] += 1
        try:
            yield
        finally:
            held_map[lock_key] -= 1
            if held_map[lock_key] <= 0:
                held_map.pop(lock_key, None)
        return

    deadline = time.monotonic() + max(0.5, float(timeout_sec))

    with _WRITE_LOCK:
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        fd = os.open(str(lock_path), flags, 0o600)
        locked = False
        try:
            try:
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\x00")
            except OSError:
                pass

            while True:
                try:
                    if os.name == "nt":
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        raise TimeoutError(
                            f"Hết thời gian chờ khóa tệp JSON '{lock_path}'."
                        )
                    time.sleep(min(0.02, rem))

            held_map[lock_key] = 1
            try:
                yield
            finally:
                held_map.pop(lock_key, None)
        finally:
            if locked:
                try:
                    if os.name == "nt":
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass


def atomic_write_text(path: Path | str, content: str) -> None:
    """
    Ghi văn bản nguyên tử (`cross_process_file_lock` -> temp -> flush -> fsync -> `os.replace`).
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = (
        target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    with cross_process_file_lock(target):
        try:
            with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(str(content))
                fh.flush()
                os.fsync(fh.fileno())

            last_err: Optional[OSError] = None
            for attempt in range(5):
                try:
                    os.replace(tmp_path, target)
                    last_err = None
                    break
                except PermissionError as exc:
                    last_err = exc
                    time.sleep(0.05 * (attempt + 1))
            if last_err is not None:
                raise last_err
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise


def atomic_write_json(path: Path | str, data: Any) -> None:
    """
    Ghi tệp JSON nguyên tử chống hỏng tệp khi mất điện hoặc tranh chấp đa tiến trình trên Windows:
    `cross_process_file_lock` -> ghi vào tệp tạm cùng thư mục -> flush -> os.fsync -> os.replace.
    """
    serialized = json.dumps(data, ensure_ascii=False, indent=2)
    atomic_write_text(path, serialized)


def _load_json_list(path: Optional[Path]) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict):
            for key in ("items", "questions", "records"):
                val = data.get(key)
                if isinstance(val, list):
                    return [x for x in val if isinstance(x, dict)]
    except Exception as exc:
        logger.warning("Không thể đọc tệp JSON %s: %s", path, exc)
    return []


def _similarity_text_for_item(item: CanonicalQuestion) -> str:
    """Tạo văn bản đại diện công khai cho kiểm tra độ tương đồng Token-TF Cosine."""
    pub = item.public
    parts: list[str] = [pub.stem]
    if pub.tinh_huong and pub.tinh_huong not in pub.stem:
        parts.append(pub.tinh_huong)
    if pub.yeu_cau_hoc_sinh and pub.yeu_cau_hoc_sinh not in pub.stem:
        parts.append(pub.yeu_cau_hoc_sinh)
    if pub.choices:
        parts.extend(pub.choices[k] for k in sorted(pub.choices))
    if pub.tf_statements:
        parts.extend(pub.tf_statements[k] for k in sorted(pub.tf_statements))
    return "\n".join(p for p in parts if p)


class QuestionVault:
    """
    Quản lý Dual-Vault cho `student_module`:
    - Vault A (`exam_vault.json` + tùy chọn đọc `question_bank.json` legacy):
      CHỈ trích xuất `content_uid`, `param_fingerprint` và véc-tơ TF token để
      chống nhiễm chéo — TUYỆT ĐỐI KHÔNG trả câu hỏi Vault A cho API học sinh.
    - Vault B (`practice_vault.json`):
      Kho luyện tập chính thức (`usage_scope='PRACTICE'`), tự khởi tạo từ
      `seed_practice_pack.json` khi chưa tồn tại.
    """

    def __init__(
        self,
        config: StudentModuleConfig,
        normalizer: Optional[SchemaNormalizer] = None,
        similarity_threshold: float = 0.85,
    ) -> None:
        self.config = config
        self.normalizer = normalizer or SchemaNormalizer(
            ma_tran_path=config.ma_tran_path,
            glossary_path=config.glossary_path,
        )
        self.similarity_threshold = float(similarity_threshold)

        # Chỉ mục chống nhiễm chéo của Vault A + kho câu thi phía server cho ExamMode (PRE/POST)
        self._vault_a_uids: set[str] = set()
        self._vault_a_fingerprints: set[str] = set()
        self._vault_a_vectors: list[tuple[str, Counter[str]]] = []
        self._exam_items: dict[str, CanonicalQuestion] = {}

        # Kho luyện tập Vault B được đánh chỉ mục theo content_uid
        self._practice_items: dict[str, CanonicalQuestion] = {}
        self._practice_order: list[str] = []
        self._last_practice_mtime_ns: int = 0
        self._last_exam_mtime_ns: int = 0
        self._last_legacy_bank_mtime_ns: int = 0

        self.reload()

    def _current_file_mtime_ns(self, path: Optional[Path]) -> int:
        if path is None:
            return 0
        try:
            return int(path.stat().st_mtime_ns) if path.is_file() else 0
        except OSError:
            return 0

    def reload_if_changed(self) -> bool:
        """Tự động nạp lại Vault A & Vault B nếu tệp trên đĩa đã được tiến trình/tab khác cập nhật (`ARCH-06`)."""
        p_mtime = self._current_file_mtime_ns(self.config.practice_vault_path)
        e_mtime = self._current_file_mtime_ns(self.config.exam_vault_path)
        l_mtime = self._current_file_mtime_ns(self.config.legacy_question_bank_path)
        if (
            p_mtime != self._last_practice_mtime_ns
            or e_mtime != self._last_exam_mtime_ns
            or l_mtime != self._last_legacy_bank_mtime_ns
        ):
            self.reload()
            return True
        return False

    def reload(self) -> None:
        """Nạp lại chỉ mục dấu vân tay Vault A và kho luyện tập Vault B."""
        self._load_vault_a_index()
        self._load_or_bootstrap_vault_b()
        self._last_practice_mtime_ns = self._current_file_mtime_ns(
            self.config.practice_vault_path
        )
        self._last_exam_mtime_ns = self._current_file_mtime_ns(
            self.config.exam_vault_path
        )
        self._last_legacy_bank_mtime_ns = self._current_file_mtime_ns(
            self.config.legacy_question_bank_path
        )

    def _index_vault_a_item(self, item: CanonicalQuestion) -> None:
        uid = item.public.content_uid
        is_new_uid = uid not in self._vault_a_uids
        self._vault_a_uids.add(uid)
        prev = self._exam_items.get(uid)
        if prev is not None:
            prev_tc = len(prev.public.visible_tests) + len(prev.secret.hidden_tests)
            new_tc = len(item.public.visible_tests) + len(item.secret.hidden_tests)
            if new_tc >= prev_tc:
                self._exam_items[uid] = item
        else:
            self._exam_items[uid] = item
        if item.param_fingerprint:
            self._vault_a_fingerprints.add(item.param_fingerprint)
        if is_new_uid:
            vec = token_tf_vector(_similarity_text_for_item(item))
            if vec:
                self._vault_a_vectors.append((uid, vec))

    def _load_vault_a_index(self) -> None:
        self._vault_a_uids = set()
        self._vault_a_fingerprints = set()
        self._vault_a_vectors = []
        self._exam_items = {}

        raw_exam_records: list[dict[str, Any]] = []
        # Nạp legacy_question_bank_path trước, exam_vault_path sau để bản chuẩn hóa có Oracle tests
        # trong exam_vault.json luôn là nguồn chân lý ưu tiên (không bị bản thô 0-test ghi đè).
        if (
            self.config.legacy_question_bank_path is not None
            and self.config.legacy_question_bank_path != self.config.exam_vault_path
        ):
            raw_exam_records.extend(
                _load_json_list(self.config.legacy_question_bank_path)
            )
        raw_exam_records.extend(_load_json_list(self.config.exam_vault_path))

        if not raw_exam_records:
            return

        normalized_exam = self.normalizer.normalize_batch(
            raw_exam_records, usage_scope="SUMMATIVE", skip_invalid=True
        )
        for item in normalized_exam:
            self._index_vault_a_item(item)

    def _load_or_bootstrap_vault_b(self) -> None:
        self._practice_items = {}
        self._practice_order = []

        practice_path = self.config.practice_vault_path
        seed_path = self.config.seed_pack_path
        bootstrapped = False

        if practice_path is not None and practice_path.is_file():
            raw_records = _load_json_list(practice_path)
        elif seed_path is not None and seed_path.is_file():
            raw_records = _load_json_list(seed_path)
            bootstrapped = True
        else:
            raw_records = []

        normalized = self.normalizer.normalize_batch(
            raw_records, usage_scope="PRACTICE", skip_invalid=True
        )
        for item in normalized:
            contaminated, reason = self.check_contamination(item)
            if contaminated:
                logger.warning(
                    "Bỏ qua câu %s khi nạp Vault B do nhiễm chéo Vault A (%s).",
                    item.public.content_uid,
                    reason,
                )
                continue
            uid = item.public.content_uid
            if uid not in self._practice_items:
                self._practice_order.append(uid)
            self._practice_items[uid] = item

        if bootstrapped and practice_path is not None:
            self.save_practice_vault()

    def save_practice_vault(self) -> None:
        """Ghi nguyên tử toàn bộ Vault B ra `practice_vault.json`."""
        if self.config.practice_vault_path is None:
            return
        payload = [
            self._practice_items[uid].to_dict()
            for uid in self._practice_order
            if uid in self._practice_items
        ]
        atomic_write_json(self.config.practice_vault_path, payload)
        self._last_practice_mtime_ns = self._current_file_mtime_ns(
            self.config.practice_vault_path
        )

    def _coerce_canonical(
        self, item: CanonicalQuestion | Mapping[str, Any], usage_scope: str = "PRACTICE"
    ) -> CanonicalQuestion:
        if isinstance(item, CanonicalQuestion):
            return item
        return self.normalizer.normalize_item(item, usage_scope=usage_scope)

    def check_contamination(
        self,
        item: CanonicalQuestion | Mapping[str, Any],
        similarity_threshold: Optional[float] = None,
    ) -> tuple[bool, str]:
        """
        Kiểm tra nhiễm chéo đối với Vault A (SUMMATIVE).
        Trả về `(True, reason)` nếu:
        1. Trùng `content_uid` với Vault A; HOẶC
        2. Trùng chính xác `param_fingerprint` với Vault A; HOẶC
        3. Độ tương đồng Token-TF Cosine >= `similarity_threshold` (mặc định 0.85).
        """
        threshold = (
            self.similarity_threshold
            if similarity_threshold is None
            else float(similarity_threshold)
        )
        canonical = self._coerce_canonical(item, usage_scope="PRACTICE")

        if canonical.public.content_uid in self._vault_a_uids:
            return True, "vault_a_exact_uid"

        if (
            canonical.param_fingerprint
            and canonical.param_fingerprint in self._vault_a_fingerprints
        ):
            return True, "vault_a_param_fingerprint_match"

        cand_vec = token_tf_vector(_similarity_text_for_item(canonical))
        if cand_vec and self._vault_a_vectors:
            max_sim = 0.0
            matched_uid = ""
            for exam_uid, exam_vec in self._vault_a_vectors:
                sim = cosine_similarity(cand_vec, exam_vec)
                if sim > max_sim:
                    max_sim = sim
                    matched_uid = exam_uid
                if max_sim >= threshold:
                    return (
                        True,
                        f"vault_a_cosine_similarity:{max_sim:.3f}>={threshold:.2f}({matched_uid})",
                    )

        return False, ""

    def is_contaminated(
        self,
        item: CanonicalQuestion | Mapping[str, Any],
        similarity_threshold: Optional[float] = None,
    ) -> bool:
        """Trả về True nếu câu hỏi nhiễm chéo với Vault A (SUMMATIVE)."""
        contaminated, _ = self.check_contamination(
            item, similarity_threshold=similarity_threshold
        )
        return contaminated

    def register_exam_vault_item(
        self, raw_item: CanonicalQuestion | Mapping[str, Any]
    ) -> CanonicalQuestion:
        """
        Ghi 1 câu đề thi chính thức vào Vault A (`exam_vault.json`, usage_scope='SUMMATIVE')
        theo cơ chế Idempotent Upsert chống trùng `content_uid` & `param_fingerprint` (`ARCH-04`, `STOR-02`).
        Không bao giờ đưa vào Vault B.
        """
        canonical = self._coerce_canonical(raw_item, usage_scope="SUMMATIVE")
        if (
            canonical.public.loai_cau_hoi == "ESSAY_CODE"
            and (len(canonical.public.visible_tests) + len(canonical.secret.hidden_tests)) == 0
            and canonical.has_executable_oracle
        ):
            try:
                from student_module.data_access.pool_build_oracle import PoolBuildOracle

                oracle = getattr(self, "_pool_oracle", None)
                if oracle is None:
                    oracle = PoolBuildOracle()
                    self._pool_oracle = oracle
                enriched = oracle.attach_tests_to_canonical(
                    canonical, normalizer=self.normalizer
                )
                if enriched is not None:
                    canonical = self.normalizer.normalize_item(
                        enriched.to_dict(), usage_scope="SUMMATIVE"
                    )
            except Exception:
                pass
        if canonical.public.usage_scope != "SUMMATIVE":
            canonical = self.normalizer.normalize_item(
                canonical.to_dict(), usage_scope="SUMMATIVE"
            )
        if not canonical.public.stem.strip():
            raise ValueError(
                "Không thể đăng ký câu đề thi rỗng (`stem == ''`) vào Vault A."
            )

        exam_path = self.config.exam_vault_path
        if exam_path is not None:
            with cross_process_file_lock(exam_path):
                existing = _load_json_list(exam_path)
                updated_list: list[dict[str, Any]] = []
                replaced = False
                for entry in existing:
                    try:
                        norm_e = self._coerce_canonical(entry, usage_scope="SUMMATIVE")
                        if norm_e.public.content_uid == canonical.public.content_uid:
                            updated_list.append(canonical.to_dict())
                            replaced = True
                            continue
                    except Exception:
                        pass
                    updated_list.append(entry)
                if not replaced:
                    updated_list.append(canonical.to_dict())
                atomic_write_json(exam_path, updated_list)
                self._last_exam_mtime_ns = self._current_file_mtime_ns(exam_path)

        self._index_vault_a_item(canonical)

        # Loại bỏ ngay khỏi bộ nhớ Vault B nếu câu cũ trùng khớp đề thi vừa đăng ký
        to_remove = [
            uid
            for uid, p_item in self._practice_items.items()
            if self.is_contaminated(p_item)
        ]
        if to_remove:
            for uid in to_remove:
                self._practice_items.pop(uid, None)
                if uid in self._practice_order:
                    self._practice_order.remove(uid)
            self.save_practice_vault()

        return canonical

    def release_teacher_item_to_practice(
        self,
        raw_item: CanonicalQuestion | Mapping[str, Any],
        similarity_threshold: Optional[float] = None,
    ) -> CanonicalQuestion:
        """
        Cơ chế Giáo viên Phát hành Tường minh (Teacher Explicit Release — opt-in):
        đưa 1 câu hỏi đã kiểm duyệt vào Vault B (`practice_vault.json`) sau khi
        vượt qua cổng cách ly (quarantine), kiểm tra đủ test-case (`AG-01`), và
        bộ lọc chống nhiễm chéo Vault A.
        """
        seen_ids = {
            it.public.item_id: uid for uid, it in self._practice_items.items()
        }
        canonical = (
            self.normalizer.normalize_item(
                raw_item.to_dict(), usage_scope="PRACTICE", seen_item_ids=seen_ids
            )
            if isinstance(raw_item, CanonicalQuestion)
            else self.normalizer.normalize_item(
                raw_item, usage_scope="PRACTICE", seen_item_ids=seen_ids
            )
        )

        # AG-01: Nếu là ESSAY_CODE nhưng chưa có ca kiểm thử -> thử gắn qua PoolBuildOracle;
        # nếu vẫn == 0 thì tự động đưa vào hàng đợi kiểm dịch (quarantined_items)!
        oracle_verified = False
        if canonical.public.loai_cau_hoi == "ESSAY_CODE":
            total_tc = len(canonical.public.visible_tests) + len(
                canonical.secret.hidden_tests
            )
            if total_tc == 0 and canonical.has_executable_oracle:
                try:
                    from student_module.data_access.pool_build_oracle import (
                        PoolBuildOracle,
                    )

                    enriched = PoolBuildOracle().attach_tests_to_canonical(canonical)
                    if enriched is not None:
                        canonical = enriched
                        oracle_verified = True
                        total_tc = len(canonical.public.visible_tests) + len(
                            canonical.secret.hidden_tests
                        )
                except Exception:
                    pass
            if total_tc == 0:
                quarantined_copy = replace(
                    canonical,
                    quarantined=True,
                    quarantine_reason=canonical.quarantine_reason
                    or "missing_essay_code_test_cases",
                )
                uid_q = quarantined_copy.public.content_uid
                if uid_q not in self._practice_items:
                    self._practice_order.append(uid_q)
                self._practice_items[uid_q] = quarantined_copy
                self.save_practice_vault()
                raise ValueError(
                    f"Câu ESSAY_CODE '{uid_q}' chưa có ca kiểm thử (visible/hidden tests); "
                    "đã đưa vào hàng đợi kiểm dịch (quarantined_items)."
                )

        if not canonical.public.stem.strip():
            raise ValueError(
                "Không thể phát hành câu hỏi có nội dung đề bài rỗng (`stem == ''`)."
            )
        if canonical.public.loai_cau_hoi == "MCQ":
            if (
                sum(1 for v in canonical.public.choices.values() if str(v).strip()) < 4
            ):
                raise ValueError(
                    "Câu hỏi MCQ phải có đủ 4 phương án lựa chọn (A, B, C, D) không rỗng."
                )
            if str(canonical.secret.dap_an or "").strip().upper() not in (
                "A",
                "B",
                "C",
                "D",
            ):
                raise ValueError(
                    "Câu hỏi MCQ phải có đáp án đúng thuộc một trong 4 nhãn A, B, C, D."
                )
        elif canonical.public.loai_cau_hoi == "TRUE_FALSE":
            valid_stmts = sum(
                1
                for k in ("a", "b", "c", "d")
                if str(canonical.public.tf_statements.get(k, "")).strip()
            )
            valid_truth = all(
                k in canonical.secret.tf_truth_map
                and isinstance(canonical.secret.tf_truth_map[k], bool)
                for k in ("a", "b", "c", "d")
            )
            if valid_stmts < 4 or not valid_truth:
                raise ValueError(
                    "Câu hỏi TRUE_FALSE phải có đủ 4 mệnh đề (a, b, c, d) không rỗng và bảng Đúng/Sai hợp lệ."
                )
        elif canonical.public.loai_cau_hoi == "SHORT_ANSWER":
            if not str(canonical.secret.dap_an_ngan or "").strip():
                raise ValueError(
                    "Câu hỏi SHORT_ANSWER không được để trống đáp án ngắn (`dap_an_ngan`)."
                )

        if canonical.quarantined:
            uid_q = canonical.public.content_uid
            if uid_q not in self._practice_items:
                self._practice_order.append(uid_q)
            self._practice_items[uid_q] = canonical
            self.save_practice_vault()
            raise ValueError(
                f"Không thể phát hành câu bị cách ly '{canonical.public.content_uid}': "
                f"{canonical.quarantine_reason}"
            )
        if (
            canonical.public.loai_cau_hoi == "ESSAY_CODE"
            and not canonical.has_executable_oracle
        ):
            raise ValueError(
                f"Không thể phát hành câu ESSAY_CODE '{canonical.public.content_uid}' "
                "do không có mã mẫu thực thi được."
            )

        contaminated, reason = self.check_contamination(
            canonical, similarity_threshold=similarity_threshold
        )
        if contaminated:
            raise ContaminationError(
                f"Từ chối phát hành câu '{canonical.public.content_uid}' vào Vault B "
                f"do nhiễm chéo Vault A: {reason}"
            )

        # Kiểm chứng thực thi trực tiếp dap_an_mau qua AutoGrader / SubprocessSandbox trước khi phát hành (ARCH-04)
        if canonical.public.loai_cau_hoi == "ESSAY_CODE" and not oracle_verified:
            from student_module.sandbox.auto_grader import AutoGrader

            grader = getattr(self, "_release_grader", None)
            if grader is None:
                grader = AutoGrader()
                self._release_grader = grader
            ref_diag = grader.grade_submission(canonical, canonical.secret.dap_an_mau)
            if ref_diag.status != "PASS" or ref_diag.raw_score < 1.0:
                detail = (
                    f"; lỗi: {ref_diag.sanitized_error_msg}"
                    if ref_diag.sanitized_error_msg
                    else ""
                )
                if ref_diag.ast_rubric_violations:
                    detail += f"; vi phạm AST: {', '.join(ref_diag.ast_rubric_violations)}"
                raise ValueError(
                    f"Mã giải mẫu (`dap_an_mau`) không vượt qua bộ ca kiểm thử trên Sandbox "
                    f"(status={ref_diag.status}, score={ref_diag.raw_score:.2f}{detail}). "
                    "Vui lòng đối chiếu lại mã mẫu và expected_stdout/expected_return."
                )

        uid = canonical.public.content_uid
        if self.config.practice_vault_path is not None:
            with cross_process_file_lock(self.config.practice_vault_path):
                if uid not in self._practice_items:
                    self._practice_order.append(uid)
                self._practice_items[uid] = canonical
                self.save_practice_vault()
        else:
            if uid not in self._practice_items:
                self._practice_order.append(uid)
            self._practice_items[uid] = canonical
        return canonical

    def add_practice_item(
        self,
        raw_item: CanonicalQuestion | Mapping[str, Any],
        similarity_threshold: Optional[float] = None,
    ) -> CanonicalQuestion:
        """Bí danh tương thích cho `release_teacher_item_to_practice` (`AG-01`)."""
        return self.release_teacher_item_to_practice(
            raw_item, similarity_threshold=similarity_threshold
        )

    def delete_exam_vault_item(self, identifier: str) -> bool:
        """
        Xóa 1 câu hỏi khỏi Vault A (`exam_vault.json`) theo `content_uid` hoặc `item_id`/`id`
        và đồng bộ lại chỉ mục chống nhiễm chéo (`ARCH-04`).
        """
        target = str(identifier or "").strip()
        if not target:
            return False
        removed = False
        exam_path = self.config.exam_vault_path
        if exam_path is not None and exam_path.is_file():
            with cross_process_file_lock(exam_path):
                existing = _load_json_list(exam_path)
                kept: list[dict[str, Any]] = []
                for entry in existing:
                    raw_id = str(
                        entry.get("id")
                        or entry.get("item_id")
                        or (entry.get("public") or {}).get("item_id")
                        or ""
                    ).strip()
                    raw_uid = str(
                        entry.get("content_uid")
                        or (entry.get("public") or {}).get("content_uid")
                        or ""
                    ).strip()
                    matched = target in (raw_id, raw_uid)
                    if not matched:
                        try:
                            norm_e = self._coerce_canonical(entry, usage_scope="SUMMATIVE")
                            matched = target in (
                                norm_e.public.content_uid,
                                norm_e.public.item_id,
                            )
                        except Exception:
                            matched = False
                    if matched:
                        removed = True
                    else:
                        kept.append(entry)
                if removed:
                    atomic_write_json(exam_path, kept)
                    self._last_exam_mtime_ns = self._current_file_mtime_ns(exam_path)
        if removed:
            self._load_vault_a_index()
        return removed

    def delete_practice_or_quarantined_item(self, content_uid: str) -> bool:
        """Xóa 1 bản ghi (đặc biệt bản ghi đang cách ly) khỏi Vault B (`ARCH-04`)."""
        uid = str(content_uid or "").strip()
        if uid not in self._practice_items:
            return False
        self._practice_items.pop(uid, None)
        if uid in self._practice_order:
            self._practice_order.remove(uid)
        self.save_practice_vault()
        return True

    def update_and_approve_quarantined_item(
        self,
        old_content_uid: str,
        updated_raw_item: CanonicalQuestion | Mapping[str, Any],
    ) -> CanonicalQuestion:
        """Sửa trực tiếp một câu trong `quarantined_items`, kiểm chứng lại và phát hành vào Vault B (`ARCH-04`)."""
        old_uid = str(old_content_uid or "").strip()
        old_entry = self._practice_items.get(old_uid)
        if old_uid in self._practice_items:
            self._practice_items.pop(old_uid, None)
            if old_uid in self._practice_order:
                self._practice_order.remove(old_uid)
        try:
            approved = self.release_teacher_item_to_practice(updated_raw_item)
            return approved
        except Exception:
            if (
                old_entry is not None
                and old_uid not in self._practice_items
            ):
                self._practice_order.append(old_uid)
                self._practice_items[old_uid] = old_entry
                self.save_practice_vault()
            raise

    def _is_student_eligible(self, item: CanonicalQuestion) -> bool:
        if item.public.usage_scope != "PRACTICE":
            return False
        if item.quarantined:
            return False
        if not item.public.stem.strip():
            return False
        if item.public.loai_cau_hoi == "ESSAY_CODE":
            if not item.has_executable_oracle:
                return False
            if (len(item.public.visible_tests) + len(item.secret.hidden_tests)) == 0:
                return False
        return True

    def get_public_items(
        self,
        bai_hoc: Optional[str] = None,
        loai_cau_hoi: Optional[str] = None,
        muc_do: Optional[str] = None,
        chi_bao_nlc: Optional[str] = None,
        exclude_uids: Optional[Collection[str]] = None,
        exclude_item_ids: Optional[Collection[str]] = None,
        limit: Optional[int] = None,
    ) -> list[PublicItemDTO]:
        """
        API phía học sinh: CHỈ trả về `PublicItemDTO` hợp lệ từ Vault B
        (đã lọc bỏ toàn bộ câu cách ly, câu lỗi oracle, và TUYỆT ĐỐI không có câu Vault A).
        """
        norm_lesson = normalize_lesson(bai_hoc) if bai_hoc else None
        norm_type = normalize_question_type(loai_cau_hoi) if loai_cau_hoi else None
        norm_diff = str(muc_do).strip().upper() if muc_do else None
        norm_nlc = str(chi_bao_nlc).strip().upper() if chi_bao_nlc else None
        excl_uids = set(exclude_uids or ())
        excl_ids = set(exclude_item_ids or ())

        results: list[PublicItemDTO] = []
        for uid in self._practice_order:
            item = self._practice_items.get(uid)
            if item is None or not self._is_student_eligible(item):
                continue
            pub = item.public
            if pub.content_uid in excl_uids or pub.item_id in excl_ids:
                continue
            if norm_lesson and pub.bai_hoc != norm_lesson:
                continue
            if norm_type and pub.loai_cau_hoi != norm_type:
                continue
            if norm_diff and pub.muc_do != norm_diff:
                continue
            if norm_nlc and norm_nlc not in pub.chi_bao_NLc:
                continue
            results.append(pub)
            if limit is not None and len(results) >= limit:
                break
        return results

    def get_public_item(self, content_uid: str) -> Optional[PublicItemDTO]:
        """Lấy 1 `PublicItemDTO` hợp lệ từ Vault B theo `content_uid`."""
        item = self._practice_items.get(str(content_uid))
        if item is None or not self._is_student_eligible(item):
            return None
        return item.public

    def get_secret_envelope(self, content_uid: str) -> Optional[SecretEnvelope]:
        """
        CHỈ DÙNG PHÍA SERVER: lấy `SecretEnvelope` của câu hỏi trong Vault B
        (phục vụ AutoGrader và mở khóa tại S_SOLVED / S6 Tier 3).
        """
        item = self._practice_items.get(str(content_uid))
        if item is None:
            return None
        return item.secret

    def get_canonical_item(self, content_uid: str) -> Optional[CanonicalQuestion]:
        """CHỈ DÙNG PHÍA SERVER: lấy toàn bộ `CanonicalQuestion` từ Vault B."""
        return self._practice_items.get(str(content_uid))

    def list_quarantined_items(self) -> list[CanonicalQuestion]:
        """Trả về danh sách các câu đang bị cách ly (phục vụ kiểm duyệt giáo viên)."""
        return [
            self._practice_items[uid]
            for uid in self._practice_order
            if uid in self._practice_items and self._practice_items[uid].quarantined
        ]

    def get_exam_vault_canonical_item(
        self, content_uid: str
    ) -> Optional[CanonicalQuestion]:
        """CHỈ DÙNG PHÍA SERVER CHO CHẾ ĐỘ THI (ExamSessionService PRE_TEST/POST_TEST)."""
        return self._exam_items.get(str(content_uid))

    def list_exam_vault_canonical_items(self) -> list[CanonicalQuestion]:
        """CHỈ DÙNG PHÍA SERVER CHO GIÁO VIÊN TẠO BÀI THI PRE_TEST / POST_TEST TỪ VAULT A."""
        return [
            item
            for item in self._exam_items.values()
            if not item.quarantined and item.public.stem.strip()
        ]

    def _record_practice_recent_blueprint(self, blueprint_id: str) -> None:
        if not blueprint_id or self.config.practice_recent_path is None:
            return
        with cross_process_file_lock(self.config.practice_recent_path):
            raw_list: list[str] = []
            if self.config.practice_recent_path.is_file():
                try:
                    with self.config.practice_recent_path.open(
                        "r", encoding="utf-8"
                    ) as fh:
                        parsed = json.load(fh)
                    if isinstance(parsed, list):
                        raw_list = [str(x) for x in parsed if isinstance(x, str)]
                except Exception:
                    raw_list = []
            raw_list.append(blueprint_id)
            atomic_write_json(self.config.practice_recent_path, raw_list[-60:])

    def _try_generate_from_symbolic_engine(
        self,
        blueprint_id: str,
        exclude_uids: set[str],
        bai_hoc: Optional[str],
        loai_cau_hoi: Optional[str],
        max_attempts: int,
        similarity_threshold: float,
    ) -> Optional[CanonicalQuestion]:
        """
        Gọi động 157 Blueprints từ `core.symbolic_engine` trong không gian hạt giống
        RNG tách biệt hoàn toàn để sinh biến thể đẳng cấu mới không trùng Vault A.
        """
        try:
            from core import symbolic_engine
        except Exception:
            return None

        try:
            registry = symbolic_engine._build_registry()
        except Exception:
            return None

        target_bp = str(blueprint_id or "").strip().upper()
        candidate_fns = []

        # Suy luận (lesson_num, loai_cau_hoi) từ tham số hoặc tiền tố blueprint_id để tránh gọi thừa
        target_lesson_num: Optional[int] = None
        if bai_hoc:
            try:
                target_lesson_num = int(normalize_lesson(bai_hoc).split()[-1])
            except Exception:
                target_lesson_num = None
        if target_lesson_num is None and target_bp:
            import re as _re

            m_l = _re.search(r"(?:^|_)B(1[6-9]|2\d|3[0-2])(?:_|$)", target_bp)
            if m_l:
                target_lesson_num = int(m_l.group(1))

        target_type = normalize_question_type(loai_cau_hoi) if loai_cau_hoi else None
        if target_type is None and target_bp:
            if target_bp.startswith("EC_") or "_EC_" in target_bp:
                target_type = "ESSAY_CODE"
            elif "MCQ" in target_bp:
                target_type = "MCQ"
            elif "TF_" in target_bp or "_TF_" in target_bp:
                target_type = "TRUE_FALSE"
            elif "SA_" in target_bp or "_SA_" in target_bp:
                target_type = "SHORT_ANSWER"

        if target_lesson_num is not None and target_type is not None:
            candidate_fns = list(registry.get((target_lesson_num, target_type), []))
        elif target_lesson_num is not None or target_type is not None:
            for (l_num, q_type), fns in registry.items():
                if target_type and q_type != target_type:
                    continue
                if target_lesson_num is not None and l_num != target_lesson_num:
                    continue
                candidate_fns.extend(fns)

        if not candidate_fns:
            return None

        # Ưu tiên các hàm có tên gần với blueprint_id để tránh chạy subprocess không cần thiết
        if target_bp:
            bp_tokens = {
                tok
                for tok in target_bp.split("_")
                if len(tok) >= 2 and tok not in ("MCQ", "TF", "SA", "EC")
            }

            def _fn_affinity(fn: Any) -> int:
                fn_name = getattr(fn, "__name__", "").upper()
                return sum(1 for tok in bp_tokens if tok in fn_name)

            candidate_fns.sort(key=_fn_affinity, reverse=True)
            candidate_fns = candidate_fns[:12]

        def _normalize_symbolic_pack(raw_pack: Mapping[str, Any]) -> CanonicalQuestion:
            raw_type = str(raw_pack.get("loai_cau_hoi") or "").strip().upper()
            raw_bp = str(raw_pack.get("blueprint_id") or "").strip().upper()
            if raw_type == "ESSAY_CODE":
                from student_module.data_access.pool_build_oracle import PoolBuildOracle

                oracle = getattr(self, "_pool_oracle", None)
                if oracle is None:
                    oracle = PoolBuildOracle()
                    self._pool_oracle = oracle
                if oracle.supports_blueprint(raw_bp):
                    return oracle.attach_tests_and_verify(raw_pack, self.normalizer)
            return self.normalizer.normalize_item(raw_pack, usage_scope="PRACTICE")

        def _raw_pack_signature(raw_pack: Mapping[str, Any]) -> str:
            q_obj = raw_pack.get("question_json")
            if not isinstance(q_obj, Mapping):
                q_obj = raw_pack
            return "|".join(
                (
                    str(raw_pack.get("blueprint_id") or "").strip().upper(),
                    str(q_obj.get("cau_hoi") or "").strip(),
                    str(q_obj.get("cau_hoi_chung") or "").strip(),
                    str(q_obj.get("tinh_huong") or "").strip(),
                    str(q_obj.get("dap_an_mau") or "").strip(),
                )
            )

        # Lưu trạng thái RNG toàn cục để không ảnh hưởng luồng sinh đề Giáo viên
        saved_state = random.getstate()
        try:
            practice_seed = int.from_bytes(os.urandom(8), "big")
            random.seed(practice_seed)
            tried_raw_sigs: set[str] = set()

            matched_fn = None
            if target_bp:
                for fn in candidate_fns:
                    try:
                        sample = fn()
                        if str(sample.get("blueprint_id", "")).strip().upper() == target_bp:
                            matched_fn = fn
                            tried_raw_sigs.add(_raw_pack_signature(sample))
                            cand = _normalize_symbolic_pack(sample)
                            if (
                                self._is_student_eligible(cand)
                                and cand.public.content_uid not in exclude_uids
                                and not self.is_contaminated(cand, similarity_threshold)
                            ):
                                return cand
                            break
                    except Exception:
                        continue
                if matched_fn is None:
                    return None

            fns_to_try = [matched_fn] if matched_fn is not None else candidate_fns
            sampling_budget = max(24, max(1, max_attempts) * 3)
            normalized_tries = 0
            for _ in range(sampling_budget):
                if normalized_tries >= max(1, max_attempts):
                    break
                fn = random.choice(fns_to_try)
                try:
                    raw_pack = fn()
                except Exception:
                    continue
                if (
                    target_bp
                    and matched_fn is not None
                    and str(raw_pack.get("blueprint_id", "")).strip().upper() != target_bp
                ):
                    continue
                sig = _raw_pack_signature(raw_pack)
                if sig in tried_raw_sigs:
                    continue
                tried_raw_sigs.add(sig)
                normalized_tries += 1
                try:
                    cand = _normalize_symbolic_pack(raw_pack)
                except Exception:
                    continue
                if (
                    self._is_student_eligible(cand)
                    and cand.public.content_uid not in exclude_uids
                    and not self.is_contaminated(cand, similarity_threshold)
                ):
                    return cand
        finally:
            random.setstate(saved_state)

        return None

    def get_isomorphic_variant(
        self,
        blueprint_id: str,
        exclude_uids: Optional[Collection[str]] = None,
        bai_hoc: Optional[str] = None,
        loai_cau_hoi: Optional[str] = None,
        muc_do: Optional[str] = None,
        max_attempts: int = 8,
        similarity_threshold: Optional[float] = None,
    ) -> Optional[CanonicalQuestion]:
        """
        Tìm hoặc sinh mới 1 biến thể đẳng cấu không trùng `exclude_uids` và không nhiễm chéo Vault A:
        1. Tìm trong Vault B câu hợp lệ cùng `blueprint_id` chưa nằm trong `exclude_uids`.
        2. Nếu chưa có sẵn, sinh biến thể mới từ 157 Neuro-Symbolic Blueprints với RNG riêng.
        3. Fallback sang câu cùng `(bai_hoc, loai_cau_hoi)` khác trong Vault B nếu vẫn chưa tìm được
           (ưu tiên cùng `muc_do`, sau đó nới `muc_do` trong cùng bài học & dạng câu hỏi).
        """
        excl = set(exclude_uids or ())
        target_bp = str(blueprint_id or "").strip().upper()
        threshold = (
            self.similarity_threshold
            if similarity_threshold is None
            else float(similarity_threshold)
        )

        # Suy ra (bai_hoc, loai_cau_hoi) từ câu mẫu cùng blueprint nếu caller không truyền
        inferred_lesson = bai_hoc
        inferred_type = loai_cau_hoi
        for uid in self._practice_order:
            item = self._practice_items.get(uid)
            if item is None:
                continue
            if target_bp and item.public.blueprint_id.upper() == target_bp:
                inferred_lesson = inferred_lesson or item.public.bai_hoc
                inferred_type = inferred_type or item.public.loai_cau_hoi
                if (
                    self._is_student_eligible(item)
                    and uid not in excl
                    and not self.is_contaminated(item, threshold)
                ):
                    return item

        # Bước 2: Thử sinh biến thể đẳng cấu tươi từ symbolic_engine
        generated = self._try_generate_from_symbolic_engine(
            blueprint_id=target_bp,
            exclude_uids=excl,
            bai_hoc=inferred_lesson,
            loai_cau_hoi=inferred_type,
            max_attempts=max_attempts,
            similarity_threshold=threshold,
        )
        if generated is not None:
            uid = generated.public.content_uid
            if uid not in self._practice_items:
                self._practice_order.append(uid)
            self._practice_items[uid] = generated
            self.save_practice_vault()
            self._record_practice_recent_blueprint(generated.public.blueprint_id)
            return generated

        # Bước 3: Fallback sang câu hợp lệ cùng bài học / dạng câu hỏi trong Vault B
        norm_lesson = normalize_lesson(inferred_lesson) if inferred_lesson else None
        norm_type = normalize_question_type(inferred_type) if inferred_type else None
        norm_diff = str(muc_do).strip().upper() if muc_do else None
        diff_passes = (norm_diff, None) if norm_diff else (None,)
        for diff_filter in diff_passes:
            for uid in self._practice_order:
                item = self._practice_items.get(uid)
                if item is None or uid in excl or not self._is_student_eligible(item):
                    continue
                if norm_lesson and item.public.bai_hoc != norm_lesson:
                    continue
                if norm_type and item.public.loai_cau_hoi != norm_type:
                    continue
                if diff_filter and item.public.muc_do != diff_filter:
                    continue
                if not self.is_contaminated(item, threshold):
                    return item

        return None

    @property
    def practice_count(self) -> int:
        """Tổng số câu luyện tập hợp lệ cho học sinh trong Vault B."""
        return sum(
            1 for item in self._practice_items.values() if self._is_student_eligible(item)
        )

    @property
    def vault_a_fingerprint_count(self) -> int:
        """Số dấu vân tay đề thi đã khóa trong chỉ mục chống nhiễm chéo Vault A."""
        return len(self._vault_a_fingerprints)


__all__ = [
    "ContaminationError",
    "QuestionVault",
    "atomic_write_json",
    "atomic_write_text",
    "cross_process_file_lock",
]

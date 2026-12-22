# -*- coding: utf-8 -*-
"""
TelemetryStorage: CSDL SQLite chế độ WAL (`data/student_telemetry.db` hoặc `STUDENT_DATA_DIR`)
với quản lý kết nối tái sử dụng (`STOR-01`), giao dịch nguyên tử `BEGIN IMMEDIATE` (`STOR-02`),
phân quyền lớp học/giáo viên RBAC (`STOR-03`), nâng cấp tự động `PRAGMA user_version = 2` (`STOR-04`),
lưu bền `HintSessionState` & chế độ khảo thí `PRE_TEST`/`POST_TEST` (`STOR-06`, `AI-04`),
và xuất CSV chuẩn SPSS 25 cột sạch PII (`NCKH-08`).
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Sequence

from student_module.inference.redactor import scrub_vietnamese_pii
from student_module.schemas.models import (
    ATTEMPT_COLUMNS,
    ATTEMPT_EXTENDED_COLUMNS,
    MERGED_RESEARCH_COLUMNS,
    SURVEY_COLUMNS,
    AttemptRecord,
    HintSessionState,
    MasterySnapshot,
    SurveyResponseRecord,
    compute_brooke_sus_score,
    utc_now_iso,
)

SCHEMA_USER_VERSION: int = 2

# Bộ kiểm tra chống rò PII trực tiếp vào khóa student_pseudonym_id (STOR-06)
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_VN_PHONE_SPACED_RE = re.compile(
    r"(?<!\d)(?:\+84|0)[\s.\-_]*[35789](?:[\s.\-_]*\d){8}(?!\d)"
)
_LONG_ID_DIGITS_RE = re.compile(r"(?<!\d)\d(?:[\s.\-]*\d){8,11}(?!\d)")
_ALLOWED_PSEUDONYM_FORMAT_RE = re.compile(r"^[A-Za-z0-9_\-:]{2,48}$")
_VIETNAMESE_DIACRITIC_RE = re.compile(r"[À-ỹ]")
_CAMELCASE_PERSONAL_NAME_RE = re.compile(r"[A-Z][a-z]{1,12}(?:[A-Z][a-z]{1,12}){2,}")


class RateLimitExceededError(RuntimeError):
    """Ném ra ở tầng Backend khi một học sinh/actor vượt ngưỡng yêu cầu mỗi phút (SB-05)."""

    def __init__(self, message: str, retry_after_sec: int = 1) -> None:
        super().__init__(message)
        self.retry_after_sec = max(1, int(retry_after_sec))


def hash_access_secret(secret: str, salt: str = "py10_nckh_2026_rbac") -> str:
    """Băm mã PIN/token lớp học hoặc giáo viên bằng PBKDF2-HMAC-SHA256 thuần stdlib."""
    raw = str(secret or "").strip()
    if not raw:
        return ""
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        raw.encode("utf-8"),
        salt.encode("utf-8"),
        12_000,
    )
    return dk.hex()


def verify_access_secret(
    candidate: str,
    expected_hash: str = "",
    expected_plain: Optional[str] = None,
    salt: str = "py10_nckh_2026_rbac",
) -> bool:
    """Kiểm chứng hằng thời gian (constant-time) cho PIN/passcode lớp học & giáo viên."""
    cand = str(candidate or "").strip()
    if not cand:
        return False
    if expected_hash:
        norm_hash = str(expected_hash).strip().lower()
        # Hỗ trợ cả SHA-256 hex trực tiếp (từ .env) lẫn PBKDF2 hash nội bộ
        cand_pbkdf2 = hash_access_secret(cand, salt=salt)
        cand_sha256 = hashlib.sha256(cand.encode("utf-8")).hexdigest().lower()
        if hmac.compare_digest(cand_pbkdf2, norm_hash) or hmac.compare_digest(
            cand_sha256, norm_hash
        ):
            return True
    if expected_plain is not None and str(expected_plain).strip():
        return hmac.compare_digest(cand, str(expected_plain).strip())
    return False


def _validate_pseudonym_id(student_pseudonym_id: str) -> str:
    """
    Chặn triệt để PII trong `student_pseudonym_id` (STOR-06):
    - Từ chối chuỗi rỗng, có khoảng trắng, có dấu tiếng Việt (tên thật), email,
      SĐT Việt Nam (kể cả có dấu cách/gạch), CCCD/CMND 9–12 chữ số.
    - Chỉ chấp nhận mã giả danh chuẩn ASCII `[A-Za-z0-9_\\-:]{2,48}` (VD: `HS_10A1_01`).
    """
    pid = str(student_pseudonym_id or "").strip()
    if not pid:
        raise ValueError("student_pseudonym_id không được để trống.")
    if (
        _EMAIL_RE.search(pid)
        or _VN_PHONE_SPACED_RE.search(pid)
        or _LONG_ID_DIGITS_RE.search(pid)
        or _VIETNAMESE_DIACRITIC_RE.search(pid)
        or _CAMELCASE_PERSONAL_NAME_RE.search(pid)
    ):
        raise ValueError(
            "student_pseudonym_id vi phạm Privacy-by-Design: không được chứa họ tên, email, SĐT hoặc CCCD."
        )
    if not _ALLOWED_PSEUDONYM_FORMAT_RE.match(pid):
        raise ValueError(
            "student_pseudonym_id chỉ được chứa chữ cái không dấu, chữ số và dấu gạch dưới/gạch ngang (VD: HS_10A1_01)."
        )
    _, pii_hits = scrub_vietnamese_pii(pid, scrub_quoted_name_vars=False)
    if pii_hits > 0:
        raise ValueError(
            "student_pseudonym_id chứa dấu hiệu định danh cá nhân (PII) bị từ chối."
        )
    return pid


def _is_inside_system_tempdir(path: Path) -> bool:
    try:
        tmp_root = Path(tempfile.gettempdir()).resolve()
        resolved = path.resolve()
        return tmp_root == resolved or tmp_root in resolved.parents
    except Exception:
        return False


class SlidingWindowRateLimiter:
    """
    Bộ giới hạn tốc độ trượt 60 giây ở tầng Backend (SB-05):
    - Thread-safe tuyệt đối qua `threading.RLock`.
    - Nếu gắn `TelemetryStorage`, đồng bộ xuống bảng `rate_limits` của SQLite để
      bền vững qua thao tác bấm F5 / mở tab trình duyệt mới.
    """

    def __init__(
        self,
        max_per_min: int = 15,
        window_sec: float = 60.0,
        storage: Optional["TelemetryStorage"] = None,
    ) -> None:
        self.max_per_min = max(1, int(max_per_min))
        self.window_sec = max(1.0, float(window_sec))
        self.storage = storage
        self._lock = threading.RLock()
        self._memory_buckets: dict[str, list[float]] = {}

    def check_and_consume(
        self, actor_key: str, *, max_per_min: Optional[int] = None
    ) -> tuple[bool, int]:
        limit = self.max_per_min if max_per_min is None else max(1, int(max_per_min))
        key = str(actor_key or "anonymous").strip() or "anonymous"
        if self.storage is not None:
            return self.storage.check_and_record_rate_limit(
                key, max_per_min=limit, window_sec=self.window_sec
            )

        now = time.time()
        cutoff = now - self.window_sec
        with self._lock:
            bucket = [ts for ts in self._memory_buckets.get(key, []) if ts > cutoff]
            if len(bucket) >= limit:
                wait_sec = max(1, int(self.window_sec - (now - bucket[0])) + 1)
                self._memory_buckets[key] = bucket
                return False, wait_sec
            bucket.append(now)
            self._memory_buckets[key] = bucket
            return True, 0

    def enforce(self, actor_key: str, *, max_per_min: Optional[int] = None) -> None:
        allowed, wait_sec = self.check_and_consume(actor_key, max_per_min=max_per_min)
        limit = self.max_per_min if max_per_min is None else max(1, int(max_per_min))
        if not allowed:
            raise RateLimitExceededError(
                f"Vượt giới hạn tốc độ ({limit} yêu cầu/phút cho '{actor_key}'). "
                f"Vui lòng thử lại sau {wait_sec} giây.",
                retry_after_sec=wait_sec,
            )


class TelemetryStorage:
    """
    Kho lưu trữ Telemetry học sinh thuần `sqlite3` (WAL mode, Foreign Keys ON, Schema v2).
    - Chỉ chạy `PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;` đúng 1 lần khi khởi tạo.
    - Giao dịch ghi dùng `BEGIN IMMEDIATE` dưới `RLock` chống `Lost Update` & `database is locked`.
    - Tái sử dụng kết nối theo luồng (tự đóng sạch ngoài scope khi nằm trong `tempfile.gettempdir()`
      để tránh khóa tệp WinError 32 trên Windows khi dọn thư mục tạm).
    """

    def __init__(
        self,
        db_path: Path | str,
        *,
        keep_connection_open: Optional[bool] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if keep_connection_open is None:
            self._persistent_conn = not _is_inside_system_tempdir(self.db_path)
        else:
            self._persistent_conn = bool(keep_connection_open)

        self._lock = threading.RLock()
        self._local = threading.local()
        self._all_conns: set[sqlite3.Connection] = set()
        self.wal_pragma_executions: int = 0
        self.connection_open_count: int = 0
        self._init_schema()

    def _open_configured_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=10000;")
        self.connection_open_count += 1
        return conn

    @contextmanager
    def connection_scope(self) -> Iterator[sqlite3.Connection]:
        """
        Tái sử dụng đúng 1 kết nối SQLite trên luồng hiện tại xuyên suốt toàn bộ các lời gọi
        lồng nhau (VD: `submit_attempt` -> `record_attempt` + `save_session` + `recompute_mastery`).
        """
        depth = getattr(self._local, "scope_depth", 0)
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        created_here = False
        if conn is None:
            conn = self._open_configured_connection()
            self._local.conn = conn
            created_here = True
            if self._persistent_conn:
                with self._lock:
                    self._all_conns.add(conn)

        self._local.scope_depth = depth + 1
        try:
            yield conn
        finally:
            new_depth = getattr(self._local, "scope_depth", 1) - 1
            self._local.scope_depth = max(0, new_depth)
            if new_depth <= 0 and not self._persistent_conn and created_here:
                self._local.conn = None
                try:
                    conn.close()
                except Exception:
                    pass

    @contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        """Truy vấn đọc thuần túy: tái sử dụng kết nối, KHÔNG chạy lại PRAGMA WAL và KHÔNG gọi commit()."""
        with self.connection_scope() as conn:
            yield conn

    @contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Connection]:
        """Giao dịch ghi nguyên tử `BEGIN IMMEDIATE` chống Lost Update dưới `self._lock`."""
        with self._lock:
            with self.connection_scope() as conn:
                in_tx = getattr(self._local, "in_write_tx", False)
                if in_tx:
                    yield conn
                else:
                    conn.execute("BEGIN IMMEDIATE;")
                    self._local.in_write_tx = True
                    try:
                        yield conn
                        conn.execute("COMMIT;")
                    except Exception:
                        try:
                            conn.execute("ROLLBACK;")
                        except Exception:
                            pass
                        raise
                    finally:
                        self._local.in_write_tx = False

    def close(self) -> None:
        """Đóng sạch toàn bộ kết nối SQLite đang mở của kho."""
        with self._lock:
            local_conn = getattr(self._local, "conn", None)
            if local_conn is not None:
                self._all_conns.discard(local_conn)
                self._local.conn = None
                try:
                    local_conn.close()
                except Exception:
                    pass
            while self._all_conns:
                c = self._all_conns.pop()
                try:
                    c.close()
                except Exception:
                    pass

    close_all = close

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
        rows = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
        return {str(r[1]) for r in rows}

    def _init_schema(self) -> None:
        with self._lock:
            with self.connection_scope() as conn:
                # Chỉ chạy PRAGMA journal_mode=WAL & synchronous=NORMAL đúng 1 lần khi khởi tạo!
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                self.wal_pragma_executions += 1

                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS students (
                        student_pseudonym_id TEXT PRIMARY KEY,
                        cohort_tag TEXT NOT NULL DEFAULT '',
                        class_id TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS classrooms (
                        class_id TEXT PRIMARY KEY,
                        class_name TEXT NOT NULL,
                        passcode_hash TEXT NOT NULL DEFAULT '',
                        teacher_pin_hash TEXT NOT NULL DEFAULT '',
                        active INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS students_roster (
                        student_pseudonym_id TEXT PRIMARY KEY,
                        class_id TEXT NOT NULL,
                        access_token_hash TEXT NOT NULL DEFAULT '',
                        active INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS assignments (
                        assignment_id TEXT PRIMARY KEY,
                        class_id TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL,
                        assessment_mode TEXT NOT NULL DEFAULT 'PRE_TEST',
                        time_limit_sec INTEGER NOT NULL DEFAULT 1800,
                        item_uids_json TEXT NOT NULL DEFAULT '[]',
                        exam_code TEXT NOT NULL DEFAULT '',
                        active INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS sessions (
                        session_id TEXT PRIMARY KEY,
                        student_pseudonym_id TEXT NOT NULL,
                        content_uid TEXT NOT NULL,
                        state TEXT NOT NULL,
                        attempt_count INTEGER NOT NULL DEFAULT 0,
                        highest_tier_unlocked INTEGER NOT NULL DEFAULT 0,
                        tier3_revealed INTEGER NOT NULL DEFAULT 0,
                        transfer_required INTEGER NOT NULL DEFAULT 0,
                        transfer_completed INTEGER NOT NULL DEFAULT 0,
                        transfer_variant_uid TEXT NOT NULL DEFAULT '',
                        conceptual_questions_used INTEGER NOT NULL DEFAULT 0,
                        last_ast_hash TEXT NOT NULL DEFAULT '',
                        seen_ast_hashes_json TEXT NOT NULL DEFAULT '[]',
                        seen_answer_signatures_json TEXT NOT NULL DEFAULT '[]',
                        last_attempt_id TEXT NOT NULL DEFAULT '',
                        last_attempt_payload_json TEXT NOT NULL DEFAULT 'null',
                        last_diagnosis_json TEXT NOT NULL DEFAULT 'null',
                        messages_json TEXT NOT NULL DEFAULT '[]',
                        assessment_mode TEXT NOT NULL DEFAULT 'PRACTICE',
                        assignment_id TEXT NOT NULL DEFAULT '',
                        exam_code TEXT NOT NULL DEFAULT '',
                        started_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(student_pseudonym_id, content_uid, assessment_mode, assignment_id)
                    );

                    CREATE INDEX IF NOT EXISTS idx_sessions_student_uid
                        ON sessions(student_pseudonym_id, content_uid);

                    CREATE TABLE IF NOT EXISTS exam_sessions (
                        exam_session_id TEXT PRIMARY KEY,
                        student_pseudonym_id TEXT NOT NULL,
                        assignment_id TEXT NOT NULL,
                        exam_code TEXT NOT NULL,
                        assessment_mode TEXT NOT NULL,
                        item_uids_json TEXT NOT NULL DEFAULT '[]',
                        answers_json TEXT NOT NULL DEFAULT '{}',
                        started_at TEXT NOT NULL,
                        deadline_at TEXT NOT NULL,
                        submitted_at TEXT NOT NULL DEFAULT '',
                        total_score_10 REAL NOT NULL DEFAULT 0.0,
                        correct_ratio REAL NOT NULL DEFAULT 0.0,
                        status TEXT NOT NULL DEFAULT 'IN_PROGRESS'
                    );

                    CREATE INDEX IF NOT EXISTS idx_exam_sessions_student
                        ON exam_sessions(student_pseudonym_id, assignment_id);

                    CREATE TABLE IF NOT EXISTS attempts (
                        attempt_id TEXT PRIMARY KEY,
                        student_pseudonym_id TEXT NOT NULL,
                        content_uid TEXT NOT NULL,
                        item_id TEXT NOT NULL,
                        blueprint_id TEXT NOT NULL,
                        bai_hoc TEXT NOT NULL,
                        chi_bao_NLc_json TEXT NOT NULL,
                        muc_do TEXT NOT NULL,
                        loai_cau_hoi TEXT NOT NULL,
                        attempt_seq INTEGER NOT NULL,
                        ast_delta INTEGER NOT NULL,
                        tier_unlocked INTEGER NOT NULL,
                        sandbox_status TEXT NOT NULL,
                        error_type TEXT NOT NULL,
                        error_line INTEGER,
                        raw_score REAL NOT NULL,
                        hint_adjusted_mastery REAL NOT NULL,
                        hdi REAL NOT NULL,
                        gaming_suspected INTEGER NOT NULL,
                        dwell_sec REAL NOT NULL,
                        latency_ms REAL NOT NULL,
                        vram_lock_wait_ms REAL NOT NULL,
                        leak_filter_triggered INTEGER NOT NULL,
                        inference_provider TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        session_id TEXT NOT NULL DEFAULT '',
                        assessment_mode TEXT NOT NULL DEFAULT 'PRACTICE',
                        assignment_id TEXT NOT NULL DEFAULT '',
                        exam_code TEXT NOT NULL DEFAULT '',
                        FOREIGN KEY (student_pseudonym_id) REFERENCES students(student_pseudonym_id)
                    );

                    CREATE INDEX IF NOT EXISTS idx_attempts_student_time
                        ON attempts(student_pseudonym_id, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_attempts_student_lesson
                        ON attempts(student_pseudonym_id, bai_hoc);
                    CREATE INDEX IF NOT EXISTS idx_attempts_content_uid
                        ON attempts(content_uid);

                    CREATE TABLE IF NOT EXISTS hint_events (
                        event_id TEXT PRIMARY KEY,
                        attempt_id TEXT NOT NULL,
                        session_id TEXT NOT NULL DEFAULT '',
                        tier INTEGER NOT NULL,
                        prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        completion_tokens INTEGER NOT NULL DEFAULT 0,
                        leak_reason TEXT NOT NULL DEFAULT '',
                        fallback_used INTEGER NOT NULL DEFAULT 0,
                        inference_provider TEXT NOT NULL DEFAULT 'deterministic_offline',
                        vram_wait_ms REAL NOT NULL DEFAULT 0.0,
                        leak_filter_triggered INTEGER NOT NULL DEFAULT 0,
                        redaction_count INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY (attempt_id) REFERENCES attempts(attempt_id)
                    );

                    CREATE INDEX IF NOT EXISTS idx_hint_events_attempt
                        ON hint_events(attempt_id);

                    CREATE TABLE IF NOT EXISTS mastery_snapshots (
                        snapshot_id TEXT PRIMARY KEY,
                        student_pseudonym_id TEXT NOT NULL,
                        axis_type TEXT NOT NULL,
                        axis_key TEXT NOT NULL,
                        mastery_score REAL NOT NULL,
                        raw_pass_rate REAL NOT NULL,
                        hdi REAL NOT NULL,
                        n_items INTEGER NOT NULL,
                        band TEXT NOT NULL,
                        confidence TEXT NOT NULL DEFAULT 'ASSESSED',
                        elo_rating REAL NOT NULL DEFAULT 0.0,
                        elo_uncertainty REAL NOT NULL DEFAULT 1.0,
                        updated_at TEXT NOT NULL,
                        UNIQUE(student_pseudonym_id, axis_type, axis_key),
                        FOREIGN KEY (student_pseudonym_id) REFERENCES students(student_pseudonym_id)
                    );

                    CREATE INDEX IF NOT EXISTS idx_mastery_student_axis
                        ON mastery_snapshots(student_pseudonym_id, axis_type);

                    CREATE TABLE IF NOT EXISTS rate_limits (
                        actor_key TEXT NOT NULL,
                        ts_epoch REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_rate_limits_actor_ts
                        ON rate_limits(actor_key, ts_epoch);

                    CREATE TABLE IF NOT EXISTS survey_responses (
                        survey_id TEXT PRIMARY KEY,
                        student_pseudonym_id TEXT NOT NULL UNIQUE,
                        cohort_tag TEXT NOT NULL DEFAULT '',
                        assignment_id TEXT NOT NULL DEFAULT '',
                        sus_q1 INTEGER NOT NULL,
                        sus_q2 INTEGER NOT NULL,
                        sus_q3 INTEGER NOT NULL,
                        sus_q4 INTEGER NOT NULL,
                        sus_q5 INTEGER NOT NULL,
                        sus_q6 INTEGER NOT NULL,
                        sus_q7 INTEGER NOT NULL,
                        sus_q8 INTEGER NOT NULL,
                        sus_q9 INTEGER NOT NULL,
                        sus_q10 INTEGER NOT NULL,
                        sus_score REAL NOT NULL,
                        tam_pu_1 INTEGER NOT NULL,
                        tam_pu_2 INTEGER NOT NULL,
                        tam_pu_3 INTEGER NOT NULL,
                        tam_peou_1 INTEGER NOT NULL,
                        tam_peou_2 INTEGER NOT NULL,
                        tam_peou_3 INTEGER NOT NULL,
                        tam_socratic_1 INTEGER NOT NULL,
                        tam_socratic_2 INTEGER NOT NULL,
                        tam_socratic_3 INTEGER NOT NULL,
                        tam_bi_1 INTEGER NOT NULL,
                        tam_bi_2 INTEGER NOT NULL,
                        tam_pu_mean REAL NOT NULL,
                        tam_peou_mean REAL NOT NULL,
                        tam_socratic_mean REAL NOT NULL,
                        tam_bi_mean REAL NOT NULL,
                        tam_overall_mean REAL NOT NULL,
                        open_feedback TEXT NOT NULL DEFAULT '',
                        pii_redacted_count INTEGER NOT NULL DEFAULT 0,
                        submitted_at TEXT NOT NULL,
                        FOREIGN KEY (student_pseudonym_id) REFERENCES students(student_pseudonym_id)
                    );

                    CREATE INDEX IF NOT EXISTS idx_survey_responses_cohort
                        ON survey_responses(cohort_tag, submitted_at DESC);
                    """
                )
                self._migrate_schema(conn)

    def _migrate_schema(self, conn: sqlite3.Connection) -> None:
        """Tự động nâng cấp CSDL v1 -> v2 bằng `PRAGMA user_version` không mất dữ liệu cũ (STOR-04)."""
        row = conn.execute("PRAGMA user_version;").fetchone()
        current_ver = int(row[0]) if row else 0

        student_cols = self._table_columns(conn, "students")
        if "class_id" not in student_cols:
            conn.execute(
                "ALTER TABLE students ADD COLUMN class_id TEXT NOT NULL DEFAULT '';"
            )

        attempt_cols = self._table_columns(conn, "attempts")
        for col_name, col_def in (
            ("session_id", "TEXT NOT NULL DEFAULT ''"),
            ("assessment_mode", "TEXT NOT NULL DEFAULT 'PRACTICE'"),
            ("assignment_id", "TEXT NOT NULL DEFAULT ''"),
            ("exam_code", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in attempt_cols:
                conn.execute(f"ALTER TABLE attempts ADD COLUMN {col_name} {col_def};")

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_attempts_mode ON attempts(student_pseudonym_id, assessment_mode);"
        )

        hint_cols = self._table_columns(conn, "hint_events")
        for col_name, col_def in (
            ("session_id", "TEXT NOT NULL DEFAULT ''"),
            ("inference_provider", "TEXT NOT NULL DEFAULT 'deterministic_offline'"),
            ("vram_wait_ms", "REAL NOT NULL DEFAULT 0.0"),
            ("leak_filter_triggered", "INTEGER NOT NULL DEFAULT 0"),
            ("redaction_count", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in hint_cols:
                conn.execute(
                    f"ALTER TABLE hint_events ADD COLUMN {col_name} {col_def};"
                )

        mastery_cols = self._table_columns(conn, "mastery_snapshots")
        for col_name, col_def in (
            ("confidence", "TEXT NOT NULL DEFAULT 'ASSESSED'"),
            ("elo_rating", "REAL NOT NULL DEFAULT 0.0"),
            ("elo_uncertainty", "REAL NOT NULL DEFAULT 1.0"),
        ):
            if col_name not in mastery_cols:
                conn.execute(
                    f"ALTER TABLE mastery_snapshots ADD COLUMN {col_name} {col_def};"
                )

        # Tạo View SPSS chuẩn 25 cột và View mở rộng phục vụ phân tích thống kê
        cols_25 = ", ".join(f"a.{c}" for c in ATTEMPT_COLUMNS)
        cols_ext = ", ".join(f"a.{c}" for c in ATTEMPT_EXTENDED_COLUMNS)
        conn.executescript(
            f"""
            CREATE VIEW IF NOT EXISTS v_spss_attempts_25 AS
                SELECT {cols_25}
                FROM attempts a
                WHERE a.sandbox_status <> 'TIER3_REVEAL';

            CREATE VIEW IF NOT EXISTS v_spss_attempts_enriched AS
                SELECT
                    {cols_ext},
                    COALESCE((SELECT COUNT(*) FROM hint_events h WHERE h.attempt_id = a.attempt_id), 0) AS hint_event_count,
                    COALESCE((SELECT MAX(h.tier) FROM hint_events h WHERE h.attempt_id = a.attempt_id), 0) AS max_hint_event_tier,
                    COALESCE((SELECT SUM(h.redaction_count) FROM hint_events h WHERE h.attempt_id = a.attempt_id), 0) AS total_redactions
                FROM attempts a
                WHERE a.sandbox_status <> 'TIER3_REVEAL';
            """
        )

        if current_ver < SCHEMA_USER_VERSION:
            conn.execute(f"PRAGMA user_version = {SCHEMA_USER_VERSION};")

    def get_schema_version(self) -> int:
        with self._read_conn() as conn:
            row = conn.execute("PRAGMA user_version;").fetchone()
            return int(row[0]) if row else 0

    def get_journal_mode(self) -> str:
        """Trả về chế độ journal hiện tại của SQLite (kỳ vọng 'wal')."""
        with self._read_conn() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""

    # ------------------------------------------------------------------
    # RATE LIMITING BỀN VỮNG QUA SQLITE (SB-05)
    # ------------------------------------------------------------------
    def check_and_record_rate_limit(
        self,
        actor_key: str,
        *,
        max_per_min: int = 15,
        window_sec: float = 60.0,
    ) -> tuple[bool, int]:
        key = str(actor_key or "anonymous").strip() or "anonymous"
        limit = max(1, int(max_per_min))
        win = max(1.0, float(window_sec))
        now = time.time()
        cutoff = now - win

        with self._write_tx() as conn:
            conn.execute(
                "DELETE FROM rate_limits WHERE ts_epoch <= ?;",
                (cutoff,),
            )
            rows = conn.execute(
                "SELECT ts_epoch FROM rate_limits WHERE actor_key = ? ORDER BY ts_epoch ASC;",
                (key,),
            ).fetchall()
            if len(rows) >= limit:
                oldest = float(rows[0][0])
                wait_sec = max(1, int(win - (now - oldest)) + 1)
                return False, wait_sec
            conn.execute(
                "INSERT INTO rate_limits(actor_key, ts_epoch) VALUES (?, ?);",
                (key, now),
            )
            return True, 0

    # ------------------------------------------------------------------
    # QUẢN LÝ LỚP HỌC, DANH SÁCH HỌC SINH & BÀI KIỂM TRA (STOR-03, STOR-06)
    # ------------------------------------------------------------------
    def upsert_classroom(
        self,
        class_id: str,
        class_name: str,
        *,
        passcode: str = "",
        teacher_pin: str = "",
        active: bool = True,
    ) -> str:
        cid = str(class_id or "").strip().upper()
        if not cid:
            raise ValueError("class_id không được để trống.")
        cname = str(class_name or cid).strip()
        p_hash = hash_access_secret(passcode) if passcode else ""
        t_hash = hash_access_secret(teacher_pin) if teacher_pin else ""
        now = utc_now_iso()
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO classrooms(class_id, class_name, passcode_hash, teacher_pin_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(class_id) DO UPDATE SET
                    class_name = excluded.class_name,
                    passcode_hash = CASE WHEN excluded.passcode_hash <> '' THEN excluded.passcode_hash ELSE classrooms.passcode_hash END,
                    teacher_pin_hash = CASE WHEN excluded.teacher_pin_hash <> '' THEN excluded.teacher_pin_hash ELSE classrooms.teacher_pin_hash END,
                    active = excluded.active
                """,
                (cid, cname, p_hash, t_hash, 1 if active else 0, now),
            )
        return cid

    def get_classroom(self, class_id: str) -> Optional[dict[str, Any]]:
        cid = str(class_id or "").strip().upper()
        with self._read_conn() as conn:
            row = conn.execute(
                """
                SELECT class_id, class_name, passcode_hash, teacher_pin_hash, active, created_at
                FROM classrooms WHERE class_id = ?
                """,
                (cid,),
            ).fetchone()
        if not row:
            return None
        return {
            "class_id": str(row[0]),
            "class_name": str(row[1]),
            "passcode_hash": str(row[2]),
            "teacher_pin_hash": str(row[3]),
            "active": bool(row[4]),
            "created_at": str(row[5]),
        }

    def list_classrooms(self) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT class_id, class_name, active, created_at FROM classrooms ORDER BY class_id ASC;"
            ).fetchall()
        return [
            {
                "class_id": str(r[0]),
                "class_name": str(r[1]),
                "active": bool(r[2]),
                "created_at": str(r[3]),
            }
            for r in rows
        ]

    def enroll_student_roster(
        self,
        student_pseudonym_id: str,
        class_id: str,
        *,
        access_token: str = "",
        active: bool = True,
    ) -> str:
        pid = _validate_pseudonym_id(student_pseudonym_id)
        cid = str(class_id or "").strip().upper()
        tok_hash = hash_access_secret(access_token) if access_token else ""
        now = utc_now_iso()
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO students_roster(student_pseudonym_id, class_id, access_token_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(student_pseudonym_id) DO UPDATE SET
                    class_id = excluded.class_id,
                    access_token_hash = CASE WHEN excluded.access_token_hash <> '' THEN excluded.access_token_hash ELSE students_roster.access_token_hash END,
                    active = excluded.active
                """,
                (pid, cid, tok_hash, 1 if active else 0, now),
            )
            conn.execute(
                """
                INSERT INTO students(student_pseudonym_id, cohort_tag, class_id, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(student_pseudonym_id) DO UPDATE SET
                    class_id = excluded.class_id
                """,
                (pid, cid, cid, now),
            )
        return pid

    def has_roster_entries(self, class_id: Optional[str] = None) -> bool:
        """Kiểm tra đã có danh sách học sinh đăng ký active trong `students_roster` hay chưa."""
        with self._read_conn() as conn:
            if class_id and str(class_id).strip():
                row = conn.execute(
                    "SELECT COUNT(*) FROM students_roster WHERE active = 1 AND class_id = ?;",
                    (str(class_id).strip().upper(),),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM students_roster WHERE active = 1;"
                ).fetchone()
        return bool(row and int(row[0]) > 0)

    def verify_student_access(
        self,
        student_pseudonym_id: str,
        token_or_passcode: str = "",
        *,
        fallback_classroom_passcode: Optional[str] = None,
    ) -> tuple[bool, str]:
        """
        Xác thực học sinh chống mạo danh (STOR-03):
        1. Kiểm tra định dạng mã giả danh hợp lệ (0 PII).
        2. Nếu `students_roster` có danh sách lớp đã đăng ký: bắt buộc `pid` thuộc roster đang active
           và khớp `access_token_hash` của học sinh (hoặc `passcode_hash` của lớp học đó).
        3. Nếu chưa cấu hình roster nhưng có `fallback_classroom_passcode`: kiểm tra hằng thời gian.
        """
        try:
            pid = _validate_pseudonym_id(student_pseudonym_id)
        except ValueError as exc:
            return False, str(exc)

        with self._read_conn() as conn:
            roster_count_row = conn.execute(
                "SELECT COUNT(*) FROM students_roster WHERE active = 1;"
            ).fetchone()
            roster_count = int(roster_count_row[0]) if roster_count_row else 0
            roster_row = conn.execute(
                """
                SELECT r.class_id, r.access_token_hash, r.active, c.passcode_hash
                FROM students_roster r
                LEFT JOIN classrooms c ON r.class_id = c.class_id
                WHERE r.student_pseudonym_id = ?
                """,
                (pid,),
            ).fetchone()

        if roster_count > 0:
            if not roster_row or not bool(roster_row[2]):
                return (
                    False,
                    f"Mã học sinh '{pid}' chưa có trong danh sách lớp được giáo viên cấp phép.",
                )
            stu_hash = str(roster_row[1] or "")
            cls_hash = str(roster_row[3] or "")
            if stu_hash:
                if not verify_access_secret(token_or_passcode, expected_hash=stu_hash):
                    return False, "Mã PIN cá nhân của học sinh chưa chính xác."
            elif cls_hash:
                if not verify_access_secret(token_or_passcode, expected_hash=cls_hash):
                    return False, "Mã lớp học chưa chính xác."
            return True, "OK"

        if fallback_classroom_passcode:
            if not verify_access_secret(
                token_or_passcode, expected_plain=fallback_classroom_passcode
            ):
                return False, "Mã lớp học chưa chính xác."
        return True, "OK"

    def verify_teacher_pin(
        self,
        candidate_pin: str,
        *,
        config_pin: Optional[str] = None,
        config_pin_hash: Optional[str] = None,
        class_id: Optional[str] = None,
    ) -> bool:
        """Kiểm chứng quyền Giáo viên cho Tab 3 Quản trị (STOR-03)."""
        if verify_access_secret(
            candidate_pin,
            expected_hash=str(config_pin_hash or ""),
            expected_plain=config_pin,
        ):
            return True
        if class_id:
            cls = self.get_classroom(class_id)
            if cls and cls["teacher_pin_hash"]:
                return verify_access_secret(
                    candidate_pin, expected_hash=cls["teacher_pin_hash"]
                )
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT teacher_pin_hash FROM classrooms WHERE active = 1 AND teacher_pin_hash <> '';"
            ).fetchall()
        for (t_hash,) in rows:
            if verify_access_secret(candidate_pin, expected_hash=str(t_hash)):
                return True
        return False

    # ------------------------------------------------------------------
    # LƯU TRỮ BỀN VỮNG PHIÊN SOCRATIC & CHẾ ĐỘ THI (STOR-02, AI-04, AI-05)
    # ------------------------------------------------------------------
    def save_session_state(self, session: HintSessionState) -> str:
        """Lưu nguyên tử toàn bộ `HintSessionState` vào bảng `sessions` (chống F5 xóa S0–S6 & HDI)."""
        pid = _validate_pseudonym_id(session.student_pseudonym_id)
        now = utc_now_iso()
        session.updated_at = now
        diag_json = (
            json.dumps(session.last_diagnosis.to_dict(), ensure_ascii=False)
            if session.last_diagnosis is not None
            else "null"
        )
        msgs_json = json.dumps(
            [m.to_dict() for m in session.messages], ensure_ascii=False
        )
        payload_json = json.dumps(session.last_attempt_payload, ensure_ascii=False)
        seen_hashes_json = json.dumps(list(session.seen_ast_hashes), ensure_ascii=False)
        seen_sigs_json = json.dumps(
            list(session.seen_answer_signatures), ensure_ascii=False
        )

        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO students(student_pseudonym_id, cohort_tag, class_id, created_at)
                VALUES (?, '', '', ?)
                """,
                (pid, now),
            )
            conn.execute(
                """
                INSERT INTO sessions(
                    session_id, student_pseudonym_id, content_uid, state,
                    attempt_count, highest_tier_unlocked, tier3_revealed,
                    transfer_required, transfer_completed, transfer_variant_uid,
                    conceptual_questions_used, last_ast_hash, seen_ast_hashes_json,
                    seen_answer_signatures_json, last_attempt_id,
                    last_attempt_payload_json, last_diagnosis_json, messages_json,
                    assessment_mode, assignment_id, exam_code, started_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_pseudonym_id, content_uid, assessment_mode, assignment_id) DO UPDATE SET
                    session_id = excluded.session_id,
                    state = excluded.state,
                    attempt_count = excluded.attempt_count,
                    highest_tier_unlocked = excluded.highest_tier_unlocked,
                    tier3_revealed = excluded.tier3_revealed,
                    transfer_required = excluded.transfer_required,
                    transfer_completed = excluded.transfer_completed,
                    transfer_variant_uid = excluded.transfer_variant_uid,
                    conceptual_questions_used = excluded.conceptual_questions_used,
                    last_ast_hash = excluded.last_ast_hash,
                    seen_ast_hashes_json = excluded.seen_ast_hashes_json,
                    seen_answer_signatures_json = excluded.seen_answer_signatures_json,
                    last_attempt_id = excluded.last_attempt_id,
                    last_attempt_payload_json = excluded.last_attempt_payload_json,
                    last_diagnosis_json = excluded.last_diagnosis_json,
                    messages_json = excluded.messages_json,
                    exam_code = excluded.exam_code,
                    updated_at = excluded.updated_at
                """,
                (
                    str(session.session_id),
                    pid,
                    str(session.content_uid),
                    str(session.state),
                    int(session.attempt_count),
                    int(session.highest_tier_unlocked),
                    1 if session.tier3_revealed else 0,
                    1 if session.transfer_required else 0,
                    1 if session.transfer_completed else 0,
                    str(session.transfer_variant_uid or ""),
                    int(session.conceptual_questions_used),
                    str(session.last_ast_hash or ""),
                    seen_hashes_json,
                    seen_sigs_json,
                    str(session.last_attempt_id or ""),
                    payload_json,
                    diag_json,
                    msgs_json,
                    str(session.assessment_mode or "PRACTICE"),
                    str(session.assignment_id or ""),
                    str(session.exam_code or ""),
                    str(session.started_at or now),
                    now,
                ),
            )
        return session.session_id

    def load_session_state(
        self,
        student_pseudonym_id: str,
        content_uid: str,
        *,
        assessment_mode: str = "PRACTICE",
        assignment_id: str = "",
    ) -> Optional[HintSessionState]:
        """Khôi phục `HintSessionState` từ SQLite sau khi F5 hoặc tải lại trang."""
        pid = _validate_pseudonym_id(student_pseudonym_id)
        mode = str(assessment_mode or "PRACTICE").strip().upper()
        aid = str(assignment_id or "")
        with self._read_conn() as conn:
            row = conn.execute(
                """
                SELECT
                    session_id, student_pseudonym_id, content_uid, state,
                    attempt_count, highest_tier_unlocked, tier3_revealed,
                    transfer_required, transfer_completed, transfer_variant_uid,
                    conceptual_questions_used, last_ast_hash, seen_ast_hashes_json,
                    seen_answer_signatures_json, last_attempt_id,
                    last_attempt_payload_json, last_diagnosis_json, messages_json,
                    assessment_mode, assignment_id, exam_code, started_at, updated_at
                FROM sessions
                WHERE student_pseudonym_id = ?
                  AND content_uid = ?
                  AND assessment_mode = ?
                  AND assignment_id = ?
                """,
                (pid, str(content_uid), mode, aid),
            ).fetchone()
        if not row:
            return None

        def _safe_json(raw_txt: Any, default: Any) -> Any:
            try:
                return json.loads(str(raw_txt)) if raw_txt is not None else default
            except Exception:
                return default

        diag_raw = _safe_json(row[16], None)
        return HintSessionState.from_dict(
            {
                "session_id": str(row[0]),
                "student_pseudonym_id": str(row[1]),
                "content_uid": str(row[2]),
                "state": str(row[3]),
                "attempt_count": int(row[4]),
                "highest_tier_unlocked": int(row[5]),
                "tier3_revealed": bool(row[6]),
                "transfer_required": bool(row[7]),
                "transfer_completed": bool(row[8]),
                "transfer_variant_uid": str(row[9] or ""),
                "conceptual_questions_used": int(row[10]),
                "last_ast_hash": str(row[11] or ""),
                "seen_ast_hashes": _safe_json(row[12], []),
                "seen_answer_signatures": _safe_json(row[13], []),
                "last_attempt_id": str(row[14] or ""),
                "last_attempt_payload": _safe_json(row[15], None),
                "last_diagnosis": diag_raw if isinstance(diag_raw, Mapping) else None,
                "messages": _safe_json(row[17], []),
                "assessment_mode": str(row[18] or "PRACTICE"),
                "assignment_id": str(row[19] or ""),
                "exam_code": str(row[20] or ""),
                "started_at": str(row[21] or ""),
                "updated_at": str(row[22] or ""),
            }
        )

    def get_tier3_revealed_content_uids(self, student_pseudonym_id: str) -> set[str]:
        """Lấy tập `content_uid` mà học sinh đã mở Tầng 3 trong chế độ PRACTICE (0 dòng attempts giả)."""
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT content_uid FROM sessions
                WHERE student_pseudonym_id = ?
                  AND tier3_revealed = 1
                  AND assessment_mode = 'PRACTICE'
                """,
                (str(student_pseudonym_id),),
            ).fetchall()
        return {str(r[0]) for r in rows}

    def get_transfer_completed_source_uids(self, student_pseudonym_id: str) -> set[str]:
        """Lấy tập `content_uid` gốc mở Tầng 3 nhưng học sinh đã tự giải thành công bài tương đương ở Tầng 0 (`SOC-02`)."""
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT content_uid FROM sessions
                WHERE student_pseudonym_id = ?
                  AND tier3_revealed = 1
                  AND transfer_completed = 1
                  AND assessment_mode = 'PRACTICE'
                """,
                (str(student_pseudonym_id),),
            ).fetchall()
        return {str(r[0]) for r in rows}

    def mark_transfer_completed_for_variant(
        self,
        student_pseudonym_id: str,
        variant_content_uid: str,
    ) -> list[str]:
        """
        Đánh dấu `transfer_completed = 1` cho các phiên Tầng 3 đang chờ bài tương đương `variant_content_uid`
        khi học sinh tự giải đúng `variant_content_uid` ở Tầng 0 (`tier == 0`).
        """
        pid = _validate_pseudonym_id(student_pseudonym_id)
        v_uid = str(variant_content_uid or "").strip()
        if not v_uid:
            return []
        now = utc_now_iso()
        with self._write_tx() as conn:
            rows = conn.execute(
                """
                SELECT content_uid FROM sessions
                WHERE student_pseudonym_id = ?
                  AND tier3_revealed = 1
                  AND transfer_required = 1
                  AND transfer_completed = 0
                  AND transfer_variant_uid = ?
                  AND assessment_mode = 'PRACTICE'
                """,
                (pid, v_uid),
            ).fetchall()
            source_uids = [str(r[0]) for r in rows]
            if source_uids:
                conn.execute(
                    """
                    UPDATE sessions
                    SET transfer_completed = 1, updated_at = ?
                    WHERE student_pseudonym_id = ?
                      AND tier3_revealed = 1
                      AND transfer_variant_uid = ?
                      AND assessment_mode = 'PRACTICE'
                    """,
                    (now, pid, v_uid),
                )
        return source_uids

    def create_assignment(
        self,
        assignment_id: str,
        title: str,
        item_uids: Sequence[str],
        *,
        class_id: str = "",
        assessment_mode: str = "PRE_TEST",
        time_limit_sec: int = 1800,
        exam_code: str = "",
        active: bool = True,
    ) -> dict[str, Any]:
        aid = str(assignment_id or f"ASG_{uuid.uuid4().hex[:8].upper()}").strip()
        mode = str(assessment_mode or "PRE_TEST").strip().upper()
        if mode not in ("PRACTICE", "PRE_TEST", "POST_TEST"):
            raise ValueError(f"assessment_mode không hợp lệ: '{assessment_mode}'.")
        code = str(exam_code or aid).strip().upper()
        uids = [str(u).strip() for u in item_uids if str(u).strip()]
        now = utc_now_iso()
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO assignments(
                    assignment_id, class_id, title, assessment_mode,
                    time_limit_sec, item_uids_json, exam_code, active, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(assignment_id) DO UPDATE SET
                    class_id = excluded.class_id,
                    title = excluded.title,
                    assessment_mode = excluded.assessment_mode,
                    time_limit_sec = excluded.time_limit_sec,
                    item_uids_json = excluded.item_uids_json,
                    exam_code = excluded.exam_code,
                    active = excluded.active
                """,
                (
                    aid,
                    str(class_id or "").strip().upper(),
                    str(title or aid).strip(),
                    mode,
                    max(30, int(time_limit_sec)),
                    json.dumps(uids, ensure_ascii=False),
                    code,
                    1 if active else 0,
                    now,
                ),
            )
        return {
            "assignment_id": aid,
            "class_id": str(class_id or "").strip().upper(),
            "title": str(title or aid).strip(),
            "assessment_mode": mode,
            "time_limit_sec": max(30, int(time_limit_sec)),
            "item_uids": uids,
            "exam_code": code,
            "active": bool(active),
            "created_at": now,
        }

    def get_assignment(self, assignment_id: str) -> Optional[dict[str, Any]]:
        with self._read_conn() as conn:
            row = conn.execute(
                """
                SELECT assignment_id, class_id, title, assessment_mode,
                       time_limit_sec, item_uids_json, exam_code, active, created_at
                FROM assignments WHERE assignment_id = ?
                """,
                (str(assignment_id),),
            ).fetchone()
        if not row:
            return None
        try:
            uids = json.loads(str(row[5] or "[]"))
        except Exception:
            uids = []
        return {
            "assignment_id": str(row[0]),
            "class_id": str(row[1]),
            "title": str(row[2]),
            "assessment_mode": str(row[3]),
            "time_limit_sec": int(row[4]),
            "item_uids": [str(x) for x in uids] if isinstance(uids, list) else [],
            "exam_code": str(row[6]),
            "active": bool(row[7]),
            "created_at": str(row[8]),
        }

    def set_assignment_active(self, assignment_id: str, active: bool) -> bool:
        """Đóng hoặc mở lại một bài kiểm tra `PRE_TEST`/`POST_TEST` cho lớp học."""
        aid = str(assignment_id or "").strip()
        if not aid:
            return False
        with self._write_tx() as conn:
            cur = conn.execute(
                "UPDATE assignments SET active = ? WHERE assignment_id = ?;",
                (1 if active else 0, aid),
            )
            return bool(cur.rowcount and cur.rowcount > 0)

    def list_assignments(
        self,
        *,
        active_only: bool = True,
        assessment_mode: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT assignment_id, class_id, title, assessment_mode,
                   time_limit_sec, item_uids_json, exam_code, active, created_at
            FROM assignments
        """
        clauses: list[str] = []
        params: list[Any] = []
        if active_only:
            clauses.append("active = 1")
        if assessment_mode:
            clauses.append("assessment_mode = ?")
            params.append(str(assessment_mode).strip().upper())
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC"

        with self._read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            try:
                uids = json.loads(str(row[5] or "[]"))
            except Exception:
                uids = []
            results.append(
                {
                    "assignment_id": str(row[0]),
                    "class_id": str(row[1]),
                    "title": str(row[2]),
                    "assessment_mode": str(row[3]),
                    "time_limit_sec": int(row[4]),
                    "item_uids": [str(x) for x in uids] if isinstance(uids, list) else [],
                    "exam_code": str(row[6]),
                    "active": bool(row[7]),
                    "created_at": str(row[8]),
                }
            )
        return results

    def save_exam_session(self, data: Mapping[str, Any]) -> str:
        pid = _validate_pseudonym_id(str(data["student_pseudonym_id"]))
        esid = str(data["exam_session_id"])
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO students(student_pseudonym_id, cohort_tag, class_id, created_at)
                VALUES (?, '', '', ?)
                """,
                (pid, utc_now_iso()),
            )
            conn.execute(
                """
                INSERT INTO exam_sessions(
                    exam_session_id, student_pseudonym_id, assignment_id, exam_code,
                    assessment_mode, item_uids_json, answers_json, started_at,
                    deadline_at, submitted_at, total_score_10, correct_ratio, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exam_session_id) DO UPDATE SET
                    answers_json = excluded.answers_json,
                    submitted_at = excluded.submitted_at,
                    total_score_10 = excluded.total_score_10,
                    correct_ratio = excluded.correct_ratio,
                    status = excluded.status
                """,
                (
                    esid,
                    pid,
                    str(data.get("assignment_id", "")),
                    str(data.get("exam_code", "")),
                    str(data.get("assessment_mode", "PRE_TEST")),
                    json.dumps(list(data.get("item_uids") or []), ensure_ascii=False),
                    json.dumps(dict(data.get("answers") or {}), ensure_ascii=False),
                    str(data.get("started_at", utc_now_iso())),
                    str(data.get("deadline_at", utc_now_iso())),
                    str(data.get("submitted_at", "")),
                    float(data.get("total_score_10", 0.0)),
                    float(data.get("correct_ratio", 0.0)),
                    str(data.get("status", "IN_PROGRESS")),
                ),
            )
        return esid

    def get_exam_session(
        self,
        student_pseudonym_id: str,
        assignment_id: str,
    ) -> Optional[dict[str, Any]]:
        pid = _validate_pseudonym_id(student_pseudonym_id)
        with self._read_conn() as conn:
            row = conn.execute(
                """
                SELECT exam_session_id, student_pseudonym_id, assignment_id, exam_code,
                       assessment_mode, item_uids_json, answers_json, started_at,
                       deadline_at, submitted_at, total_score_10, correct_ratio, status
                FROM exam_sessions
                WHERE student_pseudonym_id = ? AND assignment_id = ?
                ORDER BY started_at DESC LIMIT 1
                """,
                (pid, str(assignment_id)),
            ).fetchone()
        if not row:
            return None
        try:
            uids = json.loads(str(row[5] or "[]"))
        except Exception:
            uids = []
        try:
            ans = json.loads(str(row[6] or "{}"))
        except Exception:
            ans = {}
        return {
            "exam_session_id": str(row[0]),
            "student_pseudonym_id": str(row[1]),
            "assignment_id": str(row[2]),
            "exam_code": str(row[3]),
            "assessment_mode": str(row[4]),
            "item_uids": uids if isinstance(uids, list) else [],
            "answers": ans if isinstance(ans, dict) else {},
            "started_at": str(row[7]),
            "deadline_at": str(row[8]),
            "submitted_at": str(row[9]),
            "total_score_10": float(row[10]),
            "correct_ratio": float(row[11]),
            "status": str(row[12]),
        }

    # ------------------------------------------------------------------
    # GHI & TRUY XUẤT TELEMETRY HỌC SINH (STOR-01, ARCH-03, NCKH-08)
    # ------------------------------------------------------------------
    def ensure_student(
        self,
        student_pseudonym_id: str,
        cohort_tag: str = "",
        class_id: str = "",
    ) -> str:
        """Đảm bảo hồ sơ giả danh học sinh tồn tại trong bảng `students` (0 PII)."""
        pid = _validate_pseudonym_id(student_pseudonym_id)
        tag = str(cohort_tag or "").strip()
        cid = str(class_id or "").strip().upper()
        now = utc_now_iso()
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO students(student_pseudonym_id, cohort_tag, class_id, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(student_pseudonym_id) DO UPDATE SET
                    cohort_tag = CASE
                        WHEN excluded.cohort_tag <> '' THEN excluded.cohort_tag
                        ELSE students.cohort_tag
                    END,
                    class_id = CASE
                        WHEN excluded.class_id <> '' THEN excluded.class_id
                        ELSE students.class_id
                    END
                """,
                (pid, tag, cid, now),
            )
        return pid

    def record_attempt(self, record: AttemptRecord) -> str:
        """Ghi 1 lượt làm bài thực sự của học sinh vào bảng `attempts` (cấm bản ghi giả TIER3_REVEAL)."""
        if str(record.sandbox_status).strip().upper() == "TIER3_REVEAL":
            raise ValueError(
                "NCKH-08 Violation: Cấm ghi bản ghi khống TIER3_REVEAL vào bảng attempts."
            )
        pid = _validate_pseudonym_id(record.student_pseudonym_id)
        now = utc_now_iso()
        placeholders = ", ".join("?" for _ in ATTEMPT_EXTENDED_COLUMNS)
        cols_sql = ", ".join(ATTEMPT_EXTENDED_COLUMNS)
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO students(student_pseudonym_id, cohort_tag, class_id, created_at)
                VALUES (?, '', '', ?)
                """,
                (pid, now),
            )
            conn.execute(
                f"INSERT INTO attempts({cols_sql}) VALUES ({placeholders})",
                record.to_extended_row_tuple(),
            )
        return record.attempt_id

    def update_attempt_inference_telemetry(
        self,
        attempt_id: str,
        *,
        inference_provider: Optional[str] = None,
        vram_wait_ms: Optional[float] = None,
        leak_filter_triggered: Optional[int | bool] = None,
        tier_unlocked: Optional[int] = None,
        hint_adjusted_mastery: Optional[float] = None,
        hdi: Optional[float] = None,
    ) -> None:
        """
        Cập nhật telemetry LLM thực tế từ `request_hint` / `ask_conceptual_question` hoặc
        `tier3_revealed` về dòng `attempts` thật của phiên mà KHÔNG đẻ thêm dòng giả (`ARCH-03`, `NCKH-08`).
        """
        aid = str(attempt_id or "").strip()
        if not aid:
            return
        with self._write_tx() as conn:
            row = conn.execute(
                """
                SELECT inference_provider, vram_lock_wait_ms, leak_filter_triggered,
                       tier_unlocked, hint_adjusted_mastery, hdi
                FROM attempts WHERE attempt_id = ?
                """,
                (aid,),
            ).fetchone()
            if not row:
                return
            cur_prov = str(row[0] or "grader_only")
            cur_vram = float(row[1] or 0.0)
            cur_leak = int(row[2] or 0)
            cur_tier = int(row[3] or 0)
            cur_adj = float(row[4] or 0.0)
            cur_hdi = float(row[5] or 0.0)

            new_prov = cur_prov
            if inference_provider:
                cand_prov = str(inference_provider).strip()
                # Không ghi đè provider LLM đã gọi thành công bằng deterministic_offline của lượt sau,
                # nhưng luôn nâng cấp từ 'grader_only' sang provider thực tế!
                if cur_prov in ("", "grader_only", "none_grading_only"):
                    new_prov = cand_prov
                elif (
                    cur_prov == "deterministic_offline"
                    and cand_prov != "grader_only"
                ):
                    new_prov = cand_prov

            new_vram = (
                round(cur_vram + float(vram_wait_ms), 3)
                if vram_wait_ms is not None
                else cur_vram
            )
            new_leak = (
                max(cur_leak, int(bool(leak_filter_triggered)))
                if leak_filter_triggered is not None
                else cur_leak
            )
            new_tier = (
                max(cur_tier, int(tier_unlocked))
                if tier_unlocked is not None
                else cur_tier
            )
            new_adj = (
                float(hint_adjusted_mastery)
                if hint_adjusted_mastery is not None
                else cur_adj
            )
            new_hdi = float(hdi) if hdi is not None else cur_hdi

            conn.execute(
                """
                UPDATE attempts
                SET inference_provider = ?,
                    vram_lock_wait_ms = ?,
                    leak_filter_triggered = ?,
                    tier_unlocked = ?,
                    hint_adjusted_mastery = ?,
                    hdi = ?
                WHERE attempt_id = ?
                """,
                (new_prov, new_vram, new_leak, new_tier, new_adj, new_hdi, aid),
            )

    def record_hint_event(
        self,
        attempt_id: str,
        tier: int,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        leak_reason: str = "",
        fallback_used: int | bool = 0,
        *,
        session_id: str = "",
        inference_provider: str = "deterministic_offline",
        vram_wait_ms: float = 0.0,
        leak_filter_triggered: int | bool = 0,
        redaction_count: int = 0,
        event_id: Optional[str] = None,
        created_at: Optional[str] = None,
    ) -> str:
        """Ghi nhận đầy đủ sự kiện sinh gợi ý Tầng 1–3 gắn với một `attempt_id` thật (`ARCH-03`)."""
        eid = str(event_id or f"HINT_{uuid.uuid4().hex[:12]}")
        ts = str(created_at or utc_now_iso())
        triggered = int(bool(leak_filter_triggered) or bool(leak_reason))
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO hint_events(
                    event_id, attempt_id, session_id, tier, prompt_tokens,
                    completion_tokens, leak_reason, fallback_used,
                    inference_provider, vram_wait_ms, leak_filter_triggered,
                    redaction_count, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    str(attempt_id),
                    str(session_id or ""),
                    int(tier),
                    int(prompt_tokens),
                    int(completion_tokens),
                    str(leak_reason or ""),
                    int(bool(fallback_used)),
                    str(inference_provider or "deterministic_offline"),
                    float(vram_wait_ms),
                    triggered,
                    int(redaction_count),
                    ts,
                ),
            )
        return eid

    def upsert_mastery_snapshot(self, snapshot: MasterySnapshot) -> str:
        """Cập nhật hoặc tạo mới 1 ảnh chụp năng lực theo trục `(lesson | nlc)`."""
        self.upsert_mastery_snapshots_batch([snapshot])
        pid = _validate_pseudonym_id(snapshot.student_pseudonym_id)
        return f"{pid}:{snapshot.axis_type}:{snapshot.axis_key}"

    def upsert_mastery_snapshots_batch(
        self, snapshots: Sequence[MasterySnapshot]
    ) -> int:
        """
        Ghi hàng loạt toàn bộ 23 ảnh chụp năng lực (`17 lesson + 6 NLc`) trong ĐÚNG 1 giao dịch
        `BEGIN IMMEDIATE` duy nhất (`STOR-01`, giảm 23 lần mở kết nối xuống 1).
        """
        if not snapshots:
            return 0
        now_default = utc_now_iso()
        rows_to_upsert: list[tuple[Any, ...]] = []
        students_seen: set[str] = set()

        for snap in snapshots:
            pid = _validate_pseudonym_id(snap.student_pseudonym_id)
            students_seen.add(pid)
            snapshot_id = f"{pid}:{snap.axis_type}:{snap.axis_key}"
            updated_at = snap.updated_at or now_default
            rows_to_upsert.append(
                (
                    snapshot_id,
                    pid,
                    snap.axis_type,
                    snap.axis_key,
                    float(snap.mastery_score),
                    float(snap.raw_pass_rate),
                    float(snap.hdi),
                    int(snap.n_items),
                    snap.band,
                    snap.confidence,
                    float(snap.elo_rating),
                    float(snap.elo_uncertainty),
                    updated_at,
                )
            )

        with self._write_tx() as conn:
            for pid in students_seen:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO students(student_pseudonym_id, cohort_tag, class_id, created_at)
                    VALUES (?, '', '', ?)
                    """,
                    (pid, now_default),
                )
            conn.executemany(
                """
                INSERT INTO mastery_snapshots(
                    snapshot_id, student_pseudonym_id, axis_type, axis_key,
                    mastery_score, raw_pass_rate, hdi, n_items, band,
                    confidence, elo_rating, elo_uncertainty, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_pseudonym_id, axis_type, axis_key) DO UPDATE SET
                    mastery_score = excluded.mastery_score,
                    raw_pass_rate = excluded.raw_pass_rate,
                    hdi = excluded.hdi,
                    n_items = excluded.n_items,
                    band = excluded.band,
                    confidence = excluded.confidence,
                    elo_rating = excluded.elo_rating,
                    elo_uncertainty = excluded.elo_uncertainty,
                    updated_at = excluded.updated_at
                """,
                rows_to_upsert,
            )
        return len(rows_to_upsert)

    def get_student_attempts(
        self,
        student_pseudonym_id: str,
        limit: Optional[int] = None,
        ascending: bool = False,
        assessment_mode: Optional[str] = None,
    ) -> list[AttemptRecord]:
        """
        Truy xuất lịch sử lượt làm bài thực của học sinh (tự động loại bỏ mọi bản ghi khống
        `TIER3_REVEAL` cũ nếu nâng cấp từ CSDL v1). Hỗ trợ lọc theo `assessment_mode` (`PRACTICE` / `PRE_TEST` / `POST_TEST`).
        """
        cols_sql = ", ".join(ATTEMPT_EXTENDED_COLUMNS)
        direction = "ASC" if ascending else "DESC"
        sql = (
            f"SELECT {cols_sql} FROM attempts "
            f"WHERE student_pseudonym_id = ? AND sandbox_status <> 'TIER3_REVEAL' "
        )
        params: list[Any] = [str(student_pseudonym_id)]
        if assessment_mode is not None:
            sql += "AND assessment_mode = ? "
            params.append(str(assessment_mode).strip().upper())
        sql += f"ORDER BY created_at {direction}, rowid {direction}"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))

        with self._read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [AttemptRecord.from_row(row) for row in rows]

    def get_all_attempts(
        self,
        limit: Optional[int] = None,
        assessment_mode: Optional[str] = None,
    ) -> list[AttemptRecord]:
        """Truy xuất toàn bộ lượt làm bài thực trong kho (phục vụ thống kê lớp học / SPSS)."""
        cols_sql = ", ".join(ATTEMPT_EXTENDED_COLUMNS)
        sql = f"SELECT {cols_sql} FROM attempts WHERE sandbox_status <> 'TIER3_REVEAL'"
        params: list[Any] = []
        if assessment_mode is not None:
            sql += " AND assessment_mode = ?"
            params.append(str(assessment_mode).strip().upper())
        sql += " ORDER BY created_at ASC, rowid ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))
        with self._read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [AttemptRecord.from_row(row) for row in rows]

    def get_recent_item_ids(
        self, student_pseudonym_id: str, limit: int = 10
    ) -> list[str]:
        """Trả về danh sách `item_id` của tối đa `limit` lượt luyện tập gần nhất (mới nhất trước)."""
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT item_id FROM attempts
                WHERE student_pseudonym_id = ?
                  AND assessment_mode = 'PRACTICE'
                  AND sandbox_status <> 'TIER3_REVEAL'
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (str(student_pseudonym_id), max(0, int(limit))),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def get_recent_content_uids(
        self, student_pseudonym_id: str, limit: int = 10
    ) -> list[str]:
        """Trả về danh sách `content_uid` của tối đa `limit` lượt luyện tập gần nhất."""
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT content_uid FROM attempts
                WHERE student_pseudonym_id = ?
                  AND assessment_mode = 'PRACTICE'
                  AND sandbox_status <> 'TIER3_REVEAL'
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (str(student_pseudonym_id), max(0, int(limit))),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def get_mastery_snapshots(
        self,
        student_pseudonym_id: str,
        axis_type: Optional[str] = None,
    ) -> list[MasterySnapshot]:
        """Truy xuất ảnh chụp năng lực hiện tại của học sinh (đầy đủ confidence & Elo rating)."""
        sql = """
            SELECT student_pseudonym_id, axis_type, axis_key, mastery_score,
                   raw_pass_rate, hdi, n_items, band, confidence,
                   elo_rating, elo_uncertainty, updated_at
            FROM mastery_snapshots
            WHERE student_pseudonym_id = ?
        """
        params: list[Any] = [str(student_pseudonym_id)]
        if axis_type is not None:
            sql += " AND axis_type = ?"
            params.append(str(axis_type))
        sql += " ORDER BY axis_type ASC, axis_key ASC"

        with self._read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()

        snapshots: list[MasterySnapshot] = []
        for row in rows:
            n_items = int(row[6])
            default_conf = (
                "UNASSESSED"
                if n_items <= 0
                else ("LOW_CONFIDENCE" if n_items == 1 else "ASSESSED")
            )
            conf = str(row[8] or default_conf)
            snapshots.append(
                MasterySnapshot(
                    student_pseudonym_id=str(row[0]),
                    axis_type=str(row[1]),
                    axis_key=str(row[2]),
                    mastery_score=float(row[3]),
                    raw_pass_rate=float(row[4]),
                    hdi=float(row[5]),
                    n_items=n_items,
                    band=str(row[7]),
                    confidence=conf,
                    elo_rating=float(row[9] if row[9] is not None else 0.0),
                    elo_uncertainty=float(row[10] if row[10] is not None else 1.0),
                    updated_at=str(row[11]),
                )
            )
        return snapshots

    def get_hint_events(
        self, attempt_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Truy xuất danh sách sự kiện gợi ý Socratic (kèm inference_provider, vram_wait_ms, redaction_count)."""
        sql = """
            SELECT event_id, attempt_id, session_id, tier, prompt_tokens,
                   completion_tokens, leak_reason, fallback_used,
                   inference_provider, vram_wait_ms, leak_filter_triggered,
                   redaction_count, created_at
            FROM hint_events
        """
        params: list[Any] = []
        if attempt_id is not None:
            sql += " WHERE attempt_id = ?"
            params.append(str(attempt_id))
        sql += " ORDER BY created_at ASC, rowid ASC"

        with self._read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "event_id": str(r[0]),
                "attempt_id": str(r[1]),
                "session_id": str(r[2] or ""),
                "tier": int(r[3]),
                "prompt_tokens": int(r[4]),
                "completion_tokens": int(r[5]),
                "leak_reason": str(r[6]),
                "fallback_used": int(r[7]),
                "inference_provider": str(r[8] or "deterministic_offline"),
                "vram_wait_ms": float(r[9] or 0.0),
                "leak_filter_triggered": int(r[10] or 0),
                "redaction_count": int(r[11] or 0),
                "created_at": str(r[12]),
            }
            for r in rows
        ]

    def export_spss_csv_bytes(
        self,
        student_pseudonym_id: Optional[str] = None,
        *,
        extended: bool = False,
        include_extended: bool = False,
        assessment_mode: Optional[str] = None,
    ) -> bytes:
        """
        Xuất tệp CSV chuẩn UTF-8-SIG sạch PII nạp trực tiếp vào SPSS / Excel / pandas:
        - Mặc định `extended=False` (`include_extended=False`): xuất đúng 25 cột `ATTEMPT_COLUMNS` chuẩn SPSS.
        - Khi `extended=True` (hoặc `include_extended=True`): xuất đủ 29 cột `ATTEMPT_EXTENDED_COLUMNS`
          (gồm 25 cột chuẩn + `session_id`, `assessment_mode`, `assignment_id`, `exam_code`).
        """
        use_extended = bool(extended or include_extended)
        export_cols = ATTEMPT_EXTENDED_COLUMNS if use_extended else ATTEMPT_COLUMNS
        cols_sql = ", ".join(export_cols)
        sql = f"SELECT {cols_sql} FROM attempts WHERE sandbox_status <> 'TIER3_REVEAL'"
        params: list[Any] = []
        if student_pseudonym_id is not None:
            sql += " AND student_pseudonym_id = ?"
            params.append(str(student_pseudonym_id))
        if assessment_mode is not None:
            sql += " AND assessment_mode = ?"
            params.append(str(assessment_mode).strip().upper())
        sql += " ORDER BY created_at ASC, rowid ASC"

        with self._read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()

        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(export_cols)
        for row in rows:
            writer.writerow(["" if val is None else val for val in row])
        return buf.getvalue().encode("utf-8-sig")

    # ------------------------------------------------------------------
    # KHẢO SÁT TRẢI NGHIỆM HỌC SINH SUS / TAM & XUẤT SPSS GHÉP TỰ ĐỘNG
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_survey_record(row: Sequence[Any]) -> SurveyResponseRecord:
        return SurveyResponseRecord(
            survey_id=str(row[0]),
            student_pseudonym_id=str(row[1]),
            cohort_tag=str(row[2] or ""),
            assignment_id=str(row[3] or ""),
            sus_q1=int(row[4]),
            sus_q2=int(row[5]),
            sus_q3=int(row[6]),
            sus_q4=int(row[7]),
            sus_q5=int(row[8]),
            sus_q6=int(row[9]),
            sus_q7=int(row[10]),
            sus_q8=int(row[11]),
            sus_q9=int(row[12]),
            sus_q10=int(row[13]),
            sus_score=float(row[14]),
            tam_pu_1=int(row[15]),
            tam_pu_2=int(row[16]),
            tam_pu_3=int(row[17]),
            tam_peou_1=int(row[18]),
            tam_peou_2=int(row[19]),
            tam_peou_3=int(row[20]),
            tam_socratic_1=int(row[21]),
            tam_socratic_2=int(row[22]),
            tam_socratic_3=int(row[23]),
            tam_bi_1=int(row[24]),
            tam_bi_2=int(row[25]),
            tam_pu_mean=float(row[26]),
            tam_peou_mean=float(row[27]),
            tam_socratic_mean=float(row[28]),
            tam_bi_mean=float(row[29]),
            tam_overall_mean=float(row[30]),
            open_feedback=str(row[31] or ""),
            pii_redacted_count=int(row[32] or 0),
            submitted_at=str(row[33]),
        )

    def save_survey_response(
        self,
        student_pseudonym_id: str,
        *,
        sus_answers: Sequence[int],
        tam_pu: Sequence[int],
        tam_peou: Sequence[int],
        tam_socratic: Sequence[int],
        tam_bi: Sequence[int],
        cohort_tag: str = "",
        assignment_id: str = "",
        open_feedback: str = "",
        submitted_at: Optional[str] = None,
    ) -> SurveyResponseRecord:
        """
        Lưu hoặc cập nhật phiếu khảo sát SUS (Brooke, 1996) + TAM mở rộng của học sinh:
        - Kiểm tra nghiêm ngặt `student_pseudonym_id` chống PII.
        - Tự động tính `sus_score` (0..100, đảo chiều 5 câu chẵn) và trung bình 4 nhân tố TAM.
        - Đưa `open_feedback` qua tường lửa `scrub_vietnamese_pii` (`PayloadRedactor`) và chuẩn hóa
          xuống dòng thành `' | '` để nạp thẳng vào IBM SPSS không gãy dòng.
        """
        pid = _validate_pseudonym_id(student_pseudonym_id)
        if len(sus_answers) != 10:
            raise ValueError("sus_answers phải gồm đúng 10 câu (sus_q1..sus_q10).")
        if len(tam_pu) != 3:
            raise ValueError("tam_pu phải gồm đúng 3 câu (tam_pu_1..3).")
        if len(tam_peou) != 3:
            raise ValueError("tam_peou phải gồm đúng 3 câu (tam_peou_1..3).")
        if len(tam_socratic) != 3:
            raise ValueError("tam_socratic phải gồm đúng 3 câu (tam_socratic_1..3).")
        if len(tam_bi) != 2:
            raise ValueError("tam_bi phải gồm đúng 2 câu (tam_bi_1..2).")

        raw_fb = str(open_feedback or "").strip()
        if len(raw_fb) > 2000:
            raw_fb = raw_fb[:2000]
        scrubbed_fb, pii_hits = scrub_vietnamese_pii(
            raw_fb, scrub_quoted_name_vars=True
        )
        clean_fb = re.sub(r"[\r\n\t]+", " | ", scrubbed_fb).strip()

        now_iso = str(submitted_at).strip() if submitted_at else utc_now_iso()
        req_cohort = str(cohort_tag or "").strip()
        req_aid = str(assignment_id or "").strip()

        with self._write_tx() as conn:
            stu_row = conn.execute(
                "SELECT cohort_tag FROM students WHERE student_pseudonym_id = ?;",
                (pid,),
            ).fetchone()
            if stu_row is None:
                resolved_cohort = req_cohort
                conn.execute(
                    """
                    INSERT INTO students(student_pseudonym_id, cohort_tag, class_id, created_at)
                    VALUES (?, ?, '', ?);
                    """,
                    (pid, resolved_cohort, now_iso),
                )
            else:
                existing_cohort = str(stu_row[0] or "").strip()
                resolved_cohort = req_cohort or existing_cohort
                if req_cohort and not existing_cohort:
                    conn.execute(
                        "UPDATE students SET cohort_tag = ? WHERE student_pseudonym_id = ?;",
                        (req_cohort, pid),
                    )

            existing_srv = conn.execute(
                "SELECT survey_id, assignment_id FROM survey_responses WHERE student_pseudonym_id = ?;",
                (pid,),
            ).fetchone()
            survey_id = (
                str(existing_srv[0])
                if existing_srv is not None
                else f"SRV_{uuid.uuid4().hex[:12].upper()}"
            )
            if not req_aid and existing_srv is not None:
                req_aid = str(existing_srv[1] or "")

            record = SurveyResponseRecord(
                survey_id=survey_id,
                student_pseudonym_id=pid,
                cohort_tag=resolved_cohort,
                assignment_id=req_aid,
                sus_q1=sus_answers[0],
                sus_q2=sus_answers[1],
                sus_q3=sus_answers[2],
                sus_q4=sus_answers[3],
                sus_q5=sus_answers[4],
                sus_q6=sus_answers[5],
                sus_q7=sus_answers[6],
                sus_q8=sus_answers[7],
                sus_q9=sus_answers[8],
                sus_q10=sus_answers[9],
                tam_pu_1=tam_pu[0],
                tam_pu_2=tam_pu[1],
                tam_pu_3=tam_pu[2],
                tam_peou_1=tam_peou[0],
                tam_peou_2=tam_peou[1],
                tam_peou_3=tam_peou[2],
                tam_socratic_1=tam_socratic[0],
                tam_socratic_2=tam_socratic[1],
                tam_socratic_3=tam_socratic[2],
                tam_bi_1=tam_bi[0],
                tam_bi_2=tam_bi[1],
                open_feedback=clean_fb,
                pii_redacted_count=pii_hits,
                submitted_at=now_iso,
            )

            cols_csv = ", ".join(SURVEY_COLUMNS)
            placeholders = ", ".join("?" for _ in SURVEY_COLUMNS)
            update_assigns = ", ".join(
                f"{col} = excluded.{col}"
                for col in SURVEY_COLUMNS
                if col not in ("survey_id", "student_pseudonym_id")
            )
            conn.execute(
                f"""
                INSERT INTO survey_responses({cols_csv})
                VALUES ({placeholders})
                ON CONFLICT(student_pseudonym_id) DO UPDATE SET
                    {update_assigns};
                """,
                record.to_spss_row(),
            )
        return record

    def get_survey_response(
        self, student_pseudonym_id: str
    ) -> Optional[SurveyResponseRecord]:
        """Truy xuất phiếu khảo sát SUS/TAM đã nộp của học sinh (hoặc None nếu chưa nộp)."""
        cols_csv = ", ".join(SURVEY_COLUMNS)
        with self._read_conn() as conn:
            row = conn.execute(
                f"SELECT {cols_csv} FROM survey_responses WHERE student_pseudonym_id = ?;",
                (str(student_pseudonym_id).strip(),),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_survey_record(row)

    def list_survey_responses(
        self, cohort_tag: Optional[str] = None
    ) -> list[SurveyResponseRecord]:
        """Liệt kê toàn bộ phiếu khảo sát SUS/TAM (hỗ trợ lọc theo `cohort_tag`)."""
        cols_csv = ", ".join(SURVEY_COLUMNS)
        sql = f"SELECT {cols_csv} FROM survey_responses"
        params: list[Any] = []
        if cohort_tag is not None and str(cohort_tag).strip():
            sql += " WHERE cohort_tag = ?"
            params.append(str(cohort_tag).strip())
        sql += " ORDER BY submitted_at ASC, student_pseudonym_id ASC;"
        with self._read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_survey_record(r) for r in rows]

    def count_survey_responses(self) -> int:
        """Đếm tổng số phiếu khảo sát học sinh SUS/TAM đã thu thập."""
        with self._read_conn() as conn:
            row = conn.execute("SELECT COUNT(*) FROM survey_responses;").fetchone()
        return int(row[0]) if row else 0

    def export_survey_spss_csv_bytes(
        self, cohort_tag: Optional[str] = None
    ) -> bytes:
        """Xuất bảng `survey_responses` ra CSV UTF-8-SIG chuẩn 34 cột SPSS (`survey_spss.csv`)."""
        records = self.list_survey_responses(cohort_tag=cohort_tag)
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(SURVEY_COLUMNS)
        for rec in records:
            writer.writerow(["" if v is None else v for v in rec.to_spss_row()])
        return buf.getvalue().encode("utf-8-sig")

    def export_merged_research_spss_csv_bytes(
        self,
        cohort_tag: Optional[str] = None,
        *,
        external_pre_scores: Optional[Mapping[str, tuple[str, float]]] = None,
        external_post_scores: Optional[Mapping[str, tuple[str, float]]] = None,
        external_class_ids: Optional[Mapping[str, str]] = None,
    ) -> bytes:
        """
        Xuất bảng nghiên cứu ghép sẵn 1 dòng / 1 học sinh theo `student_pseudonym_id`
        (`merged_research_spss.csv`, đúng 43 cột `MERGED_RESEARCH_COLUMNS`):
        - Điểm `Pre-test`, `Post-test` và độ tiến bộ `Delta = Post - Pre` (để trống `SYSMIS` nếu chưa thi).
        - Hỗ trợ ghép chỉ-đọc `external_pre_scores` / `external_post_scores` từ bảng `attempts` của `lms.db`
          (chỉ bổ sung khi học sinh chưa có điểm tương ứng trong `exam_sessions` của `student_telemetry.db`,
          tuyệt đối không ghi đè dữ liệu hiện có và 0% PII).
        - Số lượt luyện tập, `Elo` trung bình, `Mastery (%)` trung bình, `HDI` trung bình, số bài chuyển giao Tầng 3.
        - `sus_score` (0..100), điểm trung bình 4 nhân tố `TAM` (`PU`, `PEOU`, `SOC`, `BI`), toàn bộ biến quan sát gốc
          `sus_q1..10`, `tam_*` và `open_feedback` sạch PII để nạp thẳng vào IBM SPSS chạy ANCOVA / Wilcoxon / Cronbach's alpha.
        """
        filter_cohort = str(cohort_tag).strip() if cohort_tag is not None else ""
        survey_cols_csv = ", ".join(SURVEY_COLUMNS)

        with self._read_conn() as conn:
            student_rows = conn.execute(
                """
                SELECT student_pseudonym_id, cohort_tag, class_id
                FROM students
                ORDER BY student_pseudonym_id ASC;
                """
            ).fetchall()
            exam_rows = conn.execute(
                """
                SELECT student_pseudonym_id, assignment_id, assessment_mode,
                       total_score_10, submitted_at, rowid
                FROM exam_sessions
                WHERE status IN ('SUBMITTED', 'TIMEOUT_SUBMITTED')
                  AND assessment_mode IN ('PRE_TEST', 'POST_TEST')
                ORDER BY submitted_at DESC, rowid DESC;
                """
            ).fetchall()
            attempt_stats_rows = conn.execute(
                """
                SELECT student_pseudonym_id,
                       COUNT(*) AS practice_cnt,
                       AVG(hdi) AS avg_hdi
                FROM attempts
                WHERE assessment_mode = 'PRACTICE'
                  AND sandbox_status <> 'TIER3_REVEAL'
                GROUP BY student_pseudonym_id;
                """
            ).fetchall()
            mastery_stats_rows = conn.execute(
                """
                SELECT student_pseudonym_id,
                       AVG(elo_rating) AS avg_elo,
                       AVG(mastery_score * 100.0) AS avg_mastery_pct,
                       AVG(hdi) AS avg_snap_hdi
                FROM mastery_snapshots
                WHERE axis_type = 'lesson'
                  AND n_items > 0
                GROUP BY student_pseudonym_id;
                """
            ).fetchall()
            transfer_rows = conn.execute(
                """
                SELECT student_pseudonym_id,
                       COUNT(*) AS transfer_done_cnt
                FROM sessions
                WHERE assessment_mode = 'PRACTICE'
                  AND transfer_completed = 1
                GROUP BY student_pseudonym_id;
                """
            ).fetchall()
            survey_rows = conn.execute(
                f"SELECT {survey_cols_csv} FROM survey_responses;"
            ).fetchall()

        student_meta: dict[str, tuple[str, str]] = {}
        all_pids: set[str] = set()
        for pid_raw, c_tag, cls_id in student_rows:
            pid = str(pid_raw)
            all_pids.add(pid)
            student_meta[pid] = (str(c_tag or ""), str(cls_id or ""))

        latest_pre: dict[str, tuple[str, float]] = {}
        latest_post: dict[str, tuple[str, float]] = {}
        for pid_raw, aid_raw, mode_raw, score_raw, _sub_at, _rid in exam_rows:
            pid = str(pid_raw)
            all_pids.add(pid)
            mode = str(mode_raw).upper()
            if mode == "PRE_TEST" and pid not in latest_pre:
                latest_pre[pid] = (str(aid_raw or ""), round(float(score_raw), 4))
            elif mode == "POST_TEST" and pid not in latest_post:
                latest_post[pid] = (str(aid_raw or ""), round(float(score_raw), 4))

        if external_pre_scores:
            for ext_pid_raw, (ext_aid, ext_score) in external_pre_scores.items():
                ext_pid = _validate_pseudonym_id(str(ext_pid_raw))
                all_pids.add(ext_pid)
                if ext_pid not in latest_pre:
                    latest_pre[ext_pid] = (
                        str(ext_aid or ""),
                        round(max(0.0, min(10.0, float(ext_score))), 4),
                    )

        if external_post_scores:
            for ext_pid_raw, (ext_aid, ext_score) in external_post_scores.items():
                ext_pid = _validate_pseudonym_id(str(ext_pid_raw))
                all_pids.add(ext_pid)
                if ext_pid not in latest_post:
                    latest_post[ext_pid] = (
                        str(ext_aid or ""),
                        round(max(0.0, min(10.0, float(ext_score))), 4),
                    )

        safe_ext_classes: dict[str, str] = {}
        if external_class_ids:
            for ext_pid_raw, ext_cls_raw in external_class_ids.items():
                ext_pid = _validate_pseudonym_id(str(ext_pid_raw))
                cls_clean = re.sub(r"[^A-Za-z0-9_\-]", "", str(ext_cls_raw or "").strip())[:24]
                if cls_clean:
                    safe_ext_classes[ext_pid] = cls_clean

        attempt_stats: dict[str, tuple[int, float]] = {}
        for pid_raw, cnt_raw, avg_hdi_raw in attempt_stats_rows:
            pid = str(pid_raw)
            all_pids.add(pid)
            attempt_stats[pid] = (
                int(cnt_raw or 0),
                round(float(avg_hdi_raw), 4) if avg_hdi_raw is not None else 0.0,
            )

        mastery_stats: dict[str, tuple[float, float, float]] = {}
        for pid_raw, avg_elo_raw, avg_m_raw, avg_shdi_raw in mastery_stats_rows:
            pid = str(pid_raw)
            all_pids.add(pid)
            mastery_stats[pid] = (
                round(float(avg_elo_raw or 0.0), 4),
                round(float(avg_m_raw or 0.0), 2),
                round(float(avg_shdi_raw or 0.0), 4),
            )

        transfer_stats: dict[str, int] = {}
        for pid_raw, t_cnt in transfer_rows:
            pid = str(pid_raw)
            all_pids.add(pid)
            transfer_stats[pid] = int(t_cnt or 0)

        surveys_by_pid: dict[str, SurveyResponseRecord] = {}
        for s_row in survey_rows:
            rec = self._row_to_survey_record(s_row)
            all_pids.add(rec.student_pseudonym_id)
            surveys_by_pid[rec.student_pseudonym_id] = rec

        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(MERGED_RESEARCH_COLUMNS)

        for pid in sorted(all_pids):
            stu_cohort, stu_class = student_meta.get(pid, ("", ""))
            if not stu_class and pid in safe_ext_classes:
                stu_class = safe_ext_classes[pid]
            srv = surveys_by_pid.get(pid)
            effective_cohort = stu_cohort or (srv.cohort_tag if srv else "")
            if filter_cohort and effective_cohort != filter_cohort:
                continue

            pre_info = latest_pre.get(pid)
            post_info = latest_post.get(pid)
            pre_aid: Any = pre_info[0] if pre_info is not None else ""
            pre_score: Any = pre_info[1] if pre_info is not None else ""
            post_aid: Any = post_info[0] if post_info is not None else ""
            post_score: Any = post_info[1] if post_info is not None else ""
            delta_val: Any = (
                round(float(post_info[1]) - float(pre_info[1]), 4)
                if (pre_info is not None and post_info is not None)
                else ""
            )

            prac_cnt, prac_hdi = attempt_stats.get(pid, (0, 0.0))
            m_info = mastery_stats.get(pid)
            elo_val: Any = m_info[0] if m_info is not None else ""
            mastery_pct_val: Any = m_info[1] if m_info is not None else ""
            if pid in attempt_stats:
                hdi_val: Any = prac_hdi
            elif m_info is not None:
                hdi_val = m_info[2]
            else:
                hdi_val = ""

            transfer_cnt = transfer_stats.get(pid, 0)

            if srv is not None:
                survey_part: list[Any] = [
                    1,
                    srv.sus_score,
                    srv.tam_pu_mean,
                    srv.tam_peou_mean,
                    srv.tam_socratic_mean,
                    srv.tam_bi_mean,
                    srv.tam_overall_mean,
                    srv.sus_q1,
                    srv.sus_q2,
                    srv.sus_q3,
                    srv.sus_q4,
                    srv.sus_q5,
                    srv.sus_q6,
                    srv.sus_q7,
                    srv.sus_q8,
                    srv.sus_q9,
                    srv.sus_q10,
                    srv.tam_pu_1,
                    srv.tam_pu_2,
                    srv.tam_pu_3,
                    srv.tam_peou_1,
                    srv.tam_peou_2,
                    srv.tam_peou_3,
                    srv.tam_socratic_1,
                    srv.tam_socratic_2,
                    srv.tam_socratic_3,
                    srv.tam_bi_1,
                    srv.tam_bi_2,
                    srv.open_feedback,
                    srv.submitted_at,
                ]
            else:
                survey_part = [0] + [""] * 29

            merged_row: list[Any] = [
                pid,
                effective_cohort,
                stu_class,
                pre_aid,
                pre_score,
                post_aid,
                post_score,
                delta_val,
                prac_cnt,
                elo_val,
                mastery_pct_val,
                hdi_val,
                transfer_cnt,
                *survey_part,
            ]
            writer.writerow(merged_row)

        return buf.getvalue().encode("utf-8-sig")

    def export_db_bytes(self) -> bytes:
        """
        Sao lưu nhất quán toàn bộ CSDL SQLite (bao gồm các trang trong WAL)
        thành chuỗi bytes độc lập để tải xuống tức thì trên Cloud Container ephemeral.
        """
        with tempfile.TemporaryDirectory(prefix="py10_db_export_") as tmpdir:
            snapshot_path = Path(tmpdir) / "student_telemetry_snapshot.db"
            with self._lock:
                src = sqlite3.connect(str(self.db_path), timeout=15.0)
                dst = sqlite3.connect(str(snapshot_path), timeout=15.0)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
            return snapshot_path.read_bytes()

    def write_backup_file(self, backup_path: Path | str) -> Path:
        """Sao lưu nguyên tử CSDL SQLite hiện tại ra tệp `backup_path` (STOR-04)."""
        target = Path(backup_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        with self._lock:
            src = sqlite3.connect(str(self.db_path), timeout=15.0)
            dst = sqlite3.connect(str(tmp_path), timeout=15.0)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            os.replace(tmp_path, target)
        return target


__all__ = [
    "RateLimitExceededError",
    "SCHEMA_USER_VERSION",
    "SlidingWindowRateLimiter",
    "TelemetryStorage",
    "hash_access_secret",
    "verify_access_secret",
]

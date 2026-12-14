# -*- coding: utf-8 -*-
"""
TelemetryStorage: CSDL SQLite chế độ WAL (`data/student_telemetry.db`)
lưu 4 bảng chuẩn hóa (students, attempts 25 cột, hint_events, mastery_snapshots)
và xuất CSV sạch PII chuẩn SPSS (Mục 5.2-B2).
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from student_module.schemas.models import (
    ATTEMPT_COLUMNS,
    AttemptRecord,
    MasterySnapshot,
    utc_now_iso,
)

# Bộ kiểm tra chống rò PII trực tiếp vào khóa student_pseudonym_id
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_VN_PHONE_RE = re.compile(r"(?<!\d)(?:\+84|0)[35789]\d{8}(?!\d)")


def _validate_pseudonym_id(student_pseudonym_id: str) -> str:
    pid = str(student_pseudonym_id or "").strip()
    if not pid:
        raise ValueError("student_pseudonym_id không được để trống.")
    if _EMAIL_RE.search(pid) or _VN_PHONE_RE.search(pid):
        raise ValueError(
            "student_pseudonym_id vi phạm Privacy-by-Design: không được chứa email hoặc số điện thoại."
        )
    return pid


class TelemetryStorage:
    """
    Kho lưu trữ Telemetry học sinh thuần `sqlite3` (WAL mode, Foreign Keys ON).
    Bảo đảm 0 cột PII, đúng 25 cột chuẩn của bảng `attempts` phục vụ thống kê SPSS.
    """

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS students (
                    student_pseudonym_id TEXT PRIMARY KEY,
                    cohort_tag TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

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
                    tier INTEGER NOT NULL,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    leak_reason TEXT NOT NULL DEFAULT '',
                    fallback_used INTEGER NOT NULL DEFAULT 0,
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
                    updated_at TEXT NOT NULL,
                    UNIQUE(student_pseudonym_id, axis_type, axis_key),
                    FOREIGN KEY (student_pseudonym_id) REFERENCES students(student_pseudonym_id)
                );

                CREATE INDEX IF NOT EXISTS idx_mastery_student_axis
                    ON mastery_snapshots(student_pseudonym_id, axis_type);
                """
            )

    def get_journal_mode(self) -> str:
        """Trả về chế độ journal hiện tại của SQLite (kỳ vọng 'wal')."""
        with self._connect() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""

    def ensure_student(
        self, student_pseudonym_id: str, cohort_tag: str = ""
    ) -> str:
        """Đảm bảo hồ sơ giả danh học sinh tồn tại trong bảng `students` (0 PII)."""
        pid = _validate_pseudonym_id(student_pseudonym_id)
        tag = str(cohort_tag or "").strip()
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO students(student_pseudonym_id, cohort_tag, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(student_pseudonym_id) DO UPDATE SET
                    cohort_tag = CASE
                        WHEN excluded.cohort_tag <> '' THEN excluded.cohort_tag
                        ELSE students.cohort_tag
                    END
                """,
                (pid, tag, now),
            )
        return pid

    def record_attempt(self, record: AttemptRecord) -> str:
        """Ghi 1 lượt làm bài đủ 25 cột chuẩn vào bảng `attempts`."""
        pid = _validate_pseudonym_id(record.student_pseudonym_id)
        now = utc_now_iso()
        placeholders = ", ".join("?" for _ in ATTEMPT_COLUMNS)
        cols_sql = ", ".join(ATTEMPT_COLUMNS)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO students(student_pseudonym_id, cohort_tag, created_at)
                VALUES (?, '', ?)
                """,
                (pid, now),
            )
            conn.execute(
                f"INSERT INTO attempts({cols_sql}) VALUES ({placeholders})",
                record.to_row_tuple(),
            )
        return record.attempt_id

    def record_hint_event(
        self,
        attempt_id: str,
        tier: int,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        leak_reason: str = "",
        fallback_used: int | bool = 0,
        event_id: Optional[str] = None,
        created_at: Optional[str] = None,
    ) -> str:
        """Ghi nhận sự kiện sinh gợi ý Tầng 1–3 gắn với một `attempt_id`."""
        eid = str(event_id or f"HINT_{uuid.uuid4().hex[:12]}")
        ts = str(created_at or utc_now_iso())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO hint_events(
                    event_id, attempt_id, tier, prompt_tokens,
                    completion_tokens, leak_reason, fallback_used, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    str(attempt_id),
                    int(tier),
                    int(prompt_tokens),
                    int(completion_tokens),
                    str(leak_reason or ""),
                    int(bool(fallback_used)),
                    ts,
                ),
            )
        return eid

    def upsert_mastery_snapshot(self, snapshot: MasterySnapshot) -> str:
        """Cập nhật hoặc tạo mới ảnh chụp năng lực theo trục `(lesson | nlc)`."""
        pid = _validate_pseudonym_id(snapshot.student_pseudonym_id)
        snapshot_id = f"{pid}:{snapshot.axis_type}:{snapshot.axis_key}"
        updated_at = snapshot.updated_at or utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO students(student_pseudonym_id, cohort_tag, created_at)
                VALUES (?, '', ?)
                """,
                (pid, updated_at),
            )
            conn.execute(
                """
                INSERT INTO mastery_snapshots(
                    snapshot_id, student_pseudonym_id, axis_type, axis_key,
                    mastery_score, raw_pass_rate, hdi, n_items, band, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_pseudonym_id, axis_type, axis_key) DO UPDATE SET
                    mastery_score = excluded.mastery_score,
                    raw_pass_rate = excluded.raw_pass_rate,
                    hdi = excluded.hdi,
                    n_items = excluded.n_items,
                    band = excluded.band,
                    updated_at = excluded.updated_at
                """,
                (
                    snapshot_id,
                    pid,
                    snapshot.axis_type,
                    snapshot.axis_key,
                    float(snapshot.mastery_score),
                    float(snapshot.raw_pass_rate),
                    float(snapshot.hdi),
                    int(snapshot.n_items),
                    snapshot.band,
                    updated_at,
                ),
            )
        return snapshot_id

    def get_student_attempts(
        self,
        student_pseudonym_id: str,
        limit: Optional[int] = None,
        ascending: bool = False,
    ) -> list[AttemptRecord]:
        """
        Truy xuất lịch sử lượt làm bài của học sinh.
        Mặc định mới nhất trước (`ascending=False`) để thuận tiện tính trọng số suy giảm tuổi `age_j`.
        """
        cols_sql = ", ".join(ATTEMPT_COLUMNS)
        direction = "ASC" if ascending else "DESC"
        sql = (
            f"SELECT {cols_sql} FROM attempts "
            f"WHERE student_pseudonym_id = ? "
            f"ORDER BY created_at {direction}, rowid {direction}"
        )
        params: list[Any] = [str(student_pseudonym_id)]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [AttemptRecord.from_row(row) for row in rows]

    def get_all_attempts(self, limit: Optional[int] = None) -> list[AttemptRecord]:
        """Truy xuất toàn bộ lượt làm bài trong kho (phục vụ thống kê lớp học / SPSS)."""
        cols_sql = ", ".join(ATTEMPT_COLUMNS)
        sql = f"SELECT {cols_sql} FROM attempts ORDER BY created_at ASC, rowid ASC"
        params: list[Any] = []
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [AttemptRecord.from_row(row) for row in rows]

    def get_recent_item_ids(
        self, student_pseudonym_id: str, limit: int = 10
    ) -> list[str]:
        """Trả về danh sách `item_id` của tối đa `limit` lượt làm bài gần nhất (mới nhất trước)."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT item_id FROM attempts
                WHERE student_pseudonym_id = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (str(student_pseudonym_id), max(0, int(limit))),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def get_recent_content_uids(
        self, student_pseudonym_id: str, limit: int = 10
    ) -> list[str]:
        """Trả về danh sách `content_uid` của tối đa `limit` lượt làm bài gần nhất."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT content_uid FROM attempts
                WHERE student_pseudonym_id = ?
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
        """Truy xuất ảnh chụp năng lực hiện tại của học sinh (lọc tùy chọn theo axis_type)."""
        sql = """
            SELECT student_pseudonym_id, axis_type, axis_key, mastery_score,
                   raw_pass_rate, hdi, n_items, band, updated_at
            FROM mastery_snapshots
            WHERE student_pseudonym_id = ?
        """
        params: list[Any] = [str(student_pseudonym_id)]
        if axis_type is not None:
            sql += " AND axis_type = ?"
            params.append(str(axis_type))
        sql += " ORDER BY axis_type ASC, axis_key ASC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        snapshots: list[MasterySnapshot] = []
        for row in rows:
            n_items = int(row[6])
            confidence = (
                "UNASSESSED"
                if n_items <= 0
                else ("LOW_CONFIDENCE" if n_items == 1 else "ASSESSED")
            )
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
                    confidence=confidence,
                    updated_at=str(row[8]),
                )
            )
        return snapshots

    def get_hint_events(
        self, attempt_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Truy xuất danh sách sự kiện gợi ý Socratic (tất cả hoặc theo attempt_id)."""
        sql = """
            SELECT event_id, attempt_id, tier, prompt_tokens,
                   completion_tokens, leak_reason, fallback_used, created_at
            FROM hint_events
        """
        params: list[Any] = []
        if attempt_id is not None:
            sql += " WHERE attempt_id = ?"
            params.append(str(attempt_id))
        sql += " ORDER BY created_at ASC, rowid ASC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "event_id": str(r[0]),
                "attempt_id": str(r[1]),
                "tier": int(r[2]),
                "prompt_tokens": int(r[3]),
                "completion_tokens": int(r[4]),
                "leak_reason": str(r[5]),
                "fallback_used": int(r[6]),
                "created_at": str(r[7]),
            }
            for r in rows
        ]

    def export_spss_csv_bytes(
        self, student_pseudonym_id: Optional[str] = None
    ) -> bytes:
        """
        Xuất tệp CSV chuẩn UTF-8-SIG gồm đúng 25 cột bảng `attempts` và 0 cột PII,
        nạp trực tiếp được vào SPSS / Excel / pandas.
        """
        cols_sql = ", ".join(ATTEMPT_COLUMNS)
        sql = f"SELECT {cols_sql} FROM attempts"
        params: list[Any] = []
        if student_pseudonym_id is not None:
            sql += " WHERE student_pseudonym_id = ?"
            params.append(str(student_pseudonym_id))
        sql += " ORDER BY created_at ASC, rowid ASC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(ATTEMPT_COLUMNS)
        for row in rows:
            writer.writerow(["" if val is None else val for val in row])
        return buf.getvalue().encode("utf-8-sig")

    def export_db_bytes(self) -> bytes:
        """
        Sao lưu nhất quán toàn bộ CSDL SQLite (bao gồm các trang trong WAL)
        thành chuỗi bytes độc lập để tải xuống tức thì trên Cloud Container ephemeral.
        """
        with tempfile.TemporaryDirectory(prefix="py10_db_export_") as tmpdir:
            snapshot_path = Path(tmpdir) / "student_telemetry_snapshot.db"
            src = sqlite3.connect(str(self.db_path), timeout=10.0)
            dst = sqlite3.connect(str(snapshot_path), timeout=10.0)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            return snapshot_path.read_bytes()


__all__ = ["TelemetryStorage"]

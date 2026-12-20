"""Khởi tạo SQLAlchemy engine và session cho SQLite (hỗ trợ PostgreSQL / SQL Server qua DATABASE_URL)."""

from __future__ import annotations

from typing import Iterator
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker, Session

from backend.config import DATABASE_URL

_connect_args: dict = {}
if DATABASE_URL.startswith("sqlite"):
    _connect_args = {"check_same_thread": False, "timeout": 30}

engine = create_engine(
    DATABASE_URL,
    connect_args=_connect_args,
    pool_pre_ping=True,
    future=True,
)

if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, class_=Session)
Base = declarative_base()


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def migrate_sqlite_schema(target_engine=None) -> list[str]:
    """
    Migration tự động, an toàn tuyệt đối cho tệp `lms/storage/lms.db` đang có sẵn:
    - Không bao giờ xóa bảng, không đổi tên cột cũ, không làm mất dữ liệu đề thi/tài khoản.
    - Kiểm tra `PRAGMA table_info(...)` và chỉ chạy `ALTER TABLE ... ADD COLUMN ... DEFAULT ...`
      cho các cột telemetry mới nếu chưa tồn tại.
    """
    eng = target_engine or engine
    if not str(eng.url).startswith("sqlite"):
        return []

    question_migrations: tuple[tuple[str, str], ...] = (
        ("review_status", "TEXT NOT NULL DEFAULT 'CHO_DUYET'"),
        ("reject_reason", "TEXT NOT NULL DEFAULT ''"),
        ("edit_distance", "INTEGER NOT NULL DEFAULT 0"),
        ("review_dwell_sec", "REAL NOT NULL DEFAULT 0.0"),
        ("ai_draft_snapshot_json", "TEXT NOT NULL DEFAULT ''"),
    )
    added_columns: list[str] = []
    raw_conn = eng.raw_connection()
    try:
        cur = raw_conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='questions';")
        if cur.fetchone() is not None:
            cur.execute("PRAGMA table_info(questions);")
            existing_cols = {str(row[1]) for row in cur.fetchall()}
            for col_name, col_ddl in question_migrations:
                if col_name not in existing_cols:
                    cur.execute(f"ALTER TABLE questions ADD COLUMN {col_name} {col_ddl};")
                    added_columns.append(f"questions.{col_name}")
        raw_conn.commit()
        cur.close()
    finally:
        raw_conn.close()
    return added_columns


def init_db(target_engine=None) -> list[str]:
    import backend.models  # noqa: F401

    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    return migrate_sqlite_schema(eng)

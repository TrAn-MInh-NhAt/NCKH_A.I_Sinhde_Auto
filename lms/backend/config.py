"""Cấu hình trung tâm cho TinHoc10 LMS."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)

STORAGE_DIR = BASE_DIR / "storage"
EXPORTS_DIR = STORAGE_DIR / "exports"
UPLOADS_DIR = STORAGE_DIR / "uploads"
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

for _d in (STORAGE_DIR, EXPORTS_DIR, UPLOADS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DEFAULT_SQLITE_PATH = (STORAGE_DIR / "lms.db").resolve()
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}",
).strip()

CORE_AI_DIR = Path(os.environ.get("CORE_AI_DIR", str(BASE_DIR.parent))).resolve()
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434").strip().rstrip("/")

APP_HOST = os.environ.get("APP_HOST", "127.0.0.1").strip()
APP_PORT = int(os.environ.get("APP_PORT", "8000"))
SECRET_KEY = os.environ.get("SECRET_KEY", "tinhoc10-lms-local-dev-secret-key-2026-ued").strip()
SESSION_COOKIE_NAME = "tinhoc10_session"
SESSION_MAX_AGE_SEC = int(os.environ.get("SESSION_MAX_AGE_SEC", "43200"))
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").strip().lower() == "true"

AUTHOR_FOOTER = (
    "Đề tài NCKH Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng. "
    "Nhóm tác giả: Trần Minh Nhật, Phạm Kỳ Hải, Nguyễn Hữu Lộc | GVHD: ThS. Đoàn Duy Bình."
)

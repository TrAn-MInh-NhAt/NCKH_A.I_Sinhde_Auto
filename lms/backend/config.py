"""Cấu hình trung tâm cho TinHoc10 LMS."""

from __future__ import annotations

import os
import secrets
import sys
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
# Đảm bảo `Start_TinHoc10_LMS.bat` (`cwd = lms/`) luôn nạp được `student_module/` và `core/`
for _sys_dir in (CORE_AI_DIR, BASE_DIR):
    if _sys_dir.exists() and str(_sys_dir) not in sys.path:
        sys.path.insert(0, str(_sys_dir))

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434").strip().rstrip("/")
for _np_key in ("NO_PROXY", "no_proxy"):
    _np_parts = [p.strip() for p in os.environ.get(_np_key, "").split(",") if p.strip()]
    for _loop_h in ("localhost", "127.0.0.1", "::1"):
        if _loop_h not in _np_parts:
            _np_parts.append(_loop_h)
    os.environ[_np_key] = ",".join(_np_parts)

APP_HOST = os.environ.get("APP_HOST", "127.0.0.1").strip()
APP_PORT = int(os.environ.get("APP_PORT", "8000"))

_LEGACY_INSECURE_SECRET = "tinhoc10-lms-local-dev-secret-key-2026-ued"
SECRET_KEY_FILE = STORAGE_DIR / ".secret_key"


def _load_or_create_secret_key() -> str:
    """
    Tự động sinh khóa ngẫu nhiên mật mã lưu vào `lms/storage/.secret_key` nếu `SECRET_KEY`
    chưa đặt (không bắt người dùng sửa `.env` mà vẫn đóng triệt để lỗ hổng lộ khóa ký HMAC trên Git).
    """
    env_val = os.environ.get("SECRET_KEY", "").strip()
    if env_val and env_val != _LEGACY_INSECURE_SECRET:
        return env_val
    try:
        if SECRET_KEY_FILE.is_file():
            saved = SECRET_KEY_FILE.read_text(encoding="utf-8").strip()
            if len(saved) >= 24 and saved != _LEGACY_INSECURE_SECRET:
                return saved
    except OSError:
        pass

    generated = secrets.token_urlsafe(32)
    try:
        SECRET_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        SECRET_KEY_FILE.write_text(generated, encoding="utf-8")
        try:
            os.chmod(SECRET_KEY_FILE, 0o600)
        except OSError:
            pass
    except OSError:
        pass
    return generated


SECRET_KEY = _load_or_create_secret_key()
SESSION_COOKIE_NAME = "tinhoc10_session"
SESSION_MAX_AGE_SEC = int(os.environ.get("SESSION_MAX_AGE_SEC", "43200"))
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").strip().lower() == "true"
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))

AUTHOR_FOOTER = (
    "Đề tài NCKH Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng. "
    "Nhóm tác giả: Trần Minh Nhật, Phạm Kỳ Hải, Nguyễn Hữu Lộc | GVHD: TS. Đoàn Duy Bình."
)

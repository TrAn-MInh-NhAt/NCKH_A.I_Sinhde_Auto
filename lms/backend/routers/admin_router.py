"""Router Quản trị (ADMIN): Quản lý tài khoản, giám sát job AI, sao lưu DB và kiểm tra lõi."""

from __future__ import annotations

import shutil
import sqlite3
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

import backend.database as lms_database
from backend.auth import hash_password, require_roles
from backend.config import BASE_DIR, DEFAULT_SQLITE_PATH, EXPORTS_DIR
from backend.core_adapter import get_core_status
from backend.database import get_db
from backend.models import Assignment, Attempt, ClassRoom, Exam, GenerationJob, User
from backend.schemas import AdminCreateUserRequest, AdminResetPasswordRequest

router = APIRouter(prefix="/api/admin", tags=["Admin"])


@router.get("/overview")
def admin_overview(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("ADMIN")),
):
    return {
        "counts": {
            "admins": db.query(User).filter(User.role == "ADMIN").count(),
            "teachers": db.query(User).filter(User.role == "TEACHER").count(),
            "students": db.query(User).filter(User.role == "STUDENT").count(),
            "classes": db.query(ClassRoom).count(),
            "exams": db.query(Exam).count(),
            "assignments": db.query(Assignment).count(),
            "attempts": db.query(Attempt).count(),
            "jobs": db.query(GenerationJob).count(),
        },
        "core_status": get_core_status(),
    }


@router.get("/users")
def list_users(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("ADMIN")),
):
    users = db.query(User).order_by(User.role.asc(), User.id.asc()).all()
    return {
        "users": [
            {
                "id": u.id,
                "full_name": u.full_name,
                "email": u.email,
                "student_code": u.student_code,
                "role": u.role,
                "class_id": u.class_id,
                "class_name": u.classroom.name if u.classroom else None,
                "is_active": u.is_active,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
            for u in users
        ]
    }


@router.post("/users")
def create_user(
    payload: AdminCreateUserRequest,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("ADMIN")),
):
    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=400, detail="Email đã tồn tại.")
    role = payload.role.strip().upper()
    if role not in ("ADMIN", "TEACHER", "STUDENT"):
        raise HTTPException(status_code=400, detail="Vai trò phải là ADMIN, TEACHER hoặc STUDENT.")
    u = User(
        full_name=payload.full_name.strip(),
        email=email,
        student_code=(payload.student_code or "").strip() or None,
        password_hash=hash_password(payload.password),
        role=role,
        class_id=payload.class_id,
        is_active=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return {"ok": True, "user_id": u.id}


@router.patch("/users/{user_id}/toggle-active")
def toggle_user_active(
    user_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_roles("ADMIN")),
):
    if user_id == current_admin.id:
        raise HTTPException(status_code=400, detail="Không thể tự khóa tài khoản quản trị đang đăng nhập.")
    u = db.query(User).filter(User.id == user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="Không tìm thấy người dùng.")
    u.is_active = not bool(u.is_active)
    db.commit()
    return {"ok": True, "is_active": u.is_active}


@router.post("/users/{user_id}/reset-password")
def reset_user_password(
    user_id: int,
    payload: AdminResetPasswordRequest,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("ADMIN")),
):
    u = db.query(User).filter(User.id == user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="Không tìm thấy người dùng.")
    u.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"ok": True}


@router.get("/jobs")
def list_all_jobs(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("ADMIN")),
):
    jobs = db.query(GenerationJob).order_by(GenerationJob.id.desc()).limit(50).all()
    return {
        "jobs": [
            {
                "id": j.id,
                "teacher_id": j.teacher_id,
                "status": j.status,
                "progress_pct": j.progress_pct,
                "status_message": j.status_message,
                "engine_used": j.engine_used,
                "exam_id": j.exam_id,
                "error_text": j.error_text,
                "created_at": j.created_at.isoformat() if j.created_at else None,
                "finished_at": j.finished_at.isoformat() if j.finished_at else None,
            }
            for j in jobs
        ]
    }


def _resolve_sqlite_engine_and_path(db: Session) -> tuple[Any, Path | None]:
    """
    Xác định Engine và đường dẫn tệp SQLite đang hoạt động thực tế từ `DATABASE_URL` (`engine.url.database`)
    hoặc Session hiện hành (hỗ trợ cả cấu hình `DATABASE_URL` tùy chỉnh lẫn môi trường kiểm thử cô lập).
    """
    session_bind = db.get_bind()
    session_engine = getattr(session_bind, "engine", session_bind)
    global_engine = lms_database.engine
    default_resolved = DEFAULT_SQLITE_PATH.resolve()

    def _extract_path(eng: Any) -> tuple[bool, Path | None]:
        url_obj = getattr(eng, "url", None)
        if url_obj is None:
            return False, None
        backend_name = (
            url_obj.get_backend_name()
            if hasattr(url_obj, "get_backend_name")
            else str(url_obj).split(":", 1)[0]
        )
        if not str(backend_name).lower().startswith("sqlite"):
            raise HTTPException(
                status_code=400,
                detail="Chức năng tải sao lưu tệp .db trực tiếp chỉ hỗ trợ cơ sở dữ liệu SQLite.",
            )
        raw_db = getattr(url_obj, "database", None)
        if not raw_db or str(raw_db).strip() == ":memory:":
            return True, None
        cand = Path(str(raw_db))
        if not cand.is_absolute():
            base_cand = (BASE_DIR / cand).resolve()
            cand = base_cand if base_cand.exists() else cand.resolve()
        else:
            cand = cand.resolve()
        return False, cand

    g_mem, g_path = _extract_path(global_engine)
    s_mem, s_path = _extract_path(session_engine)

    if s_mem:
        return session_engine, None
    if s_path is not None and s_path != default_resolved:
        return session_engine, s_path
    if g_mem:
        return global_engine, None
    if g_path is not None and g_path != default_resolved:
        return global_engine, g_path
    if s_path is not None:
        return session_engine, s_path
    return global_engine, g_path or default_resolved


@router.get("/backup-db")
def backup_database(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("ADMIN")),
):
    active_engine, sqlite_path = _resolve_sqlite_engine_and_path(db)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_name = f"lms_backup_{stamp}.db"
    backup_path = EXPORTS_DIR / f"lms_backup_{stamp}_{uuid.uuid4().hex[:6]}.db"

    if sqlite_path is None:
        raw_conn = active_engine.raw_connection()
        try:
            driver_conn = getattr(raw_conn, "driver_connection", None) or getattr(raw_conn, "connection", raw_conn)
            dst_conn = sqlite3.connect(str(backup_path), timeout=15.0)
            try:
                driver_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            raw_conn.close()
    else:
        if not sqlite_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Không tìm thấy tệp cơ sở dữ liệu SQLite tại '{sqlite_path.name}'.",
            )
        try:
            ro_uri = f"file:{urllib.request.pathname2url(str(sqlite_path))}?mode=ro"
            src_conn = sqlite3.connect(ro_uri, uri=True, timeout=15.0)
            dst_conn = sqlite3.connect(str(backup_path), timeout=15.0)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
        except sqlite3.Error:
            try:
                src_conn = sqlite3.connect(str(sqlite_path), timeout=15.0)
                dst_conn = sqlite3.connect(str(backup_path), timeout=15.0)
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
                    src_conn.close()
            except sqlite3.Error:
                shutil.copy2(sqlite_path, backup_path)

    # Dọn nhẹ các bản sao lưu cũ trong EXPORTS_DIR (giữ tối đa 6 tệp mới nhất, bỏ qua tệp đang mở)
    try:
        old_backups = sorted(
            EXPORTS_DIR.glob("lms_backup_*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale_file in old_backups[6:]:
            if stale_file != backup_path:
                try:
                    stale_file.unlink()
                except OSError:
                    pass
    except OSError:
        pass

    return FileResponse(
        path=str(backup_path),
        filename=backup_name,
        media_type="application/octet-stream",
    )

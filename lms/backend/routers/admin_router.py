"""Router Quản trị (ADMIN): Quản lý tài khoản, giám sát job AI, sao lưu DB và kiểm tra lõi."""

from __future__ import annotations

import shutil
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from backend.auth import hash_password, require_roles
from backend.config import DEFAULT_SQLITE_PATH, EXPORTS_DIR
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


@router.get("/backup-db")
def backup_database(_admin: User = Depends(require_roles("ADMIN"))):
    if not DEFAULT_SQLITE_PATH.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy tệp cơ sở dữ liệu SQLite.")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_name = f"lms_backup_{stamp}.db"
    backup_path = EXPORTS_DIR / backup_name
    shutil.copy2(DEFAULT_SQLITE_PATH, backup_path)
    return FileResponse(
        path=str(backup_path),
        filename=backup_name,
        media_type="application/octet-stream",
    )

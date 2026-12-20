"""Router xác thực người dùng (đăng nhập, đăng ký học sinh, phiên cookie HttpOnly)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from backend.auth import (
    clear_session_cookie,
    get_current_user,
    get_optional_user,
    hash_password,
    set_session_cookie,
    verify_password,
)
from backend.database import get_db
from backend.models import ClassRoom, User
from backend.schemas import LoginRequest, RegisterStudentRequest

router = APIRouter(prefix="/api/auth", tags=["Auth"])


def _serialize_user(user: User) -> dict:
    return {
        "id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "student_code": user.student_code,
        "role": user.role,
        "class_id": user.class_id,
        "class_name": user.classroom.name if user.classroom else None,
        "is_active": user.is_active,
    }


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email hoặc mật khẩu không chính xác.",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản đã bị khóa bởi quản trị viên.",
        )
    set_session_cookie(response, user, request=request)
    return {"ok": True, "user": _serialize_user(user)}


@router.post("/logout")
def logout(response: Response):
    clear_session_cookie(response)
    return {"ok": True}


@router.post("/register")
def register_student(
    payload: RegisterStudentRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=400, detail="Email này đã được đăng ký.")

    class_id = None
    if payload.join_code and payload.join_code.strip():
        cls = db.query(ClassRoom).filter(ClassRoom.join_code == payload.join_code.strip().upper()).first()
        if not cls:
            raise HTTPException(status_code=404, detail="Mã tham gia lớp không tồn tại.")
        class_id = cls.id

    user = User(
        full_name=payload.full_name.strip(),
        email=email,
        student_code=(payload.student_code or "").strip() or None,
        password_hash=hash_password(payload.password),
        role="STUDENT",
        class_id=class_id,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    set_session_cookie(response, user, request=request)
    return {"ok": True, "user": _serialize_user(user)}


@router.get("/me")
def me(
    optional: bool = False,
    current_user: User | None = Depends(get_optional_user),
):
    if current_user is None:
        if optional:
            return {"authenticated": False, "user": None}
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Vui lòng đăng nhập để tiếp tục.",
        )
    return {"authenticated": True, "user": _serialize_user(current_user)}

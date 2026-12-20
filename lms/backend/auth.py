"""Xác thực scrypt & session cookie HttpOnly (SameSite=Lax) cho 3 vai trò."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Callable

from fastapi import Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from backend.config import COOKIE_SECURE, SECRET_KEY, SESSION_COOKIE_NAME, SESSION_MAX_AGE_SEC
from backend.database import get_db
from backend.models import User


def hash_password(password: str) -> str:
    """Băm mật khẩu bằng scrypt (chuẩn mật mã tích hợp sẵn Python 3.11)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=2**14,
            r=8,
            p=1,
            dklen=len(expected),
        )
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def create_session_token(user: User) -> str:
    payload = {
        "uid": user.id,
        "role": user.role,
        "exp": int(time.time()) + SESSION_MAX_AGE_SEC,
        "nonce": secrets.token_hex(6),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    body = _b64u_encode(raw)
    sig = hmac.new(SECRET_KEY.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64u_encode(sig)}"


def decode_session_token(token: str) -> dict | None:
    if not token or "." not in token:
        return None
    try:
        body, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(SECRET_KEY.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected_sig, _b64u_decode(sig_b64)):
            return None
        payload = json.loads(_b64u_decode(body).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def _should_use_secure_cookie(request: Request | None = None) -> bool:
    """
    Tự động bật cờ `Secure` cho cookie phiên khi đi qua HTTPS Reverse Proxy / Cloudflare Tunnel
    (`X-Forwarded-Proto: https` hoặc `CF-Visitor` https), giữ nguyên HTTP không `Secure` trên `127.0.0.1`.
    """
    if COOKIE_SECURE:
        return True
    if request is None:
        return False
    if str(request.url.scheme).lower() == "https":
        return True
    xf_proto = request.headers.get("x-forwarded-proto", "")
    if xf_proto and xf_proto.split(",")[0].strip().lower() == "https":
        return True
    cf_visitor = request.headers.get("cf-visitor", "")
    if '"scheme":"https"' in cf_visitor.replace(" ", "").lower():
        return True
    return False


def set_session_cookie(
    response: Response,
    user: User,
    request: Request | None = None,
) -> None:
    token = create_session_token(user)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=_should_use_secure_cookie(request),
        max_age=SESSION_MAX_AGE_SEC,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def get_optional_user(
    session_token: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    db: Session = Depends(get_db),
) -> User | None:
    payload = decode_session_token(session_token or "")
    if not payload:
        return None
    user = db.query(User).filter(User.id == int(payload["uid"])).first()
    if not user or not user.is_active:
        return None
    return user


def get_current_user(
    session_token: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    db: Session = Depends(get_db),
) -> User:
    payload = decode_session_token(session_token or "")
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Vui lòng đăng nhập để tiếp tục.",
        )
    user = db.query(User).filter(User.id == int(payload["uid"])).first()
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản không tồn tại hoặc đã bị khóa.",
        )
    return user


def require_roles(*allowed_roles: str) -> Callable:
    allowed = {r.upper() for r in allowed_roles}

    def _checker(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role.upper() not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền thực hiện thao tác này.",
            )
        return current_user

    return _checker

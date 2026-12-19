"""Router điều khiển & theo dõi link chia sẻ Cloudflare Tunnel."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend.auth import require_roles
from backend.models import User
from backend.tunnel_manager import copy_to_clipboard, get_tunnel_status, start_tunnel, stop_tunnel

router = APIRouter(prefix="/api/tunnel", tags=["Cloudflare Tunnel"])


@router.get("/status")
def tunnel_status(_user: User = Depends(require_roles("TEACHER", "ADMIN"))):
    return get_tunnel_status()


@router.post("/start")
def tunnel_start(_user: User = Depends(require_roles("TEACHER", "ADMIN"))):
    return start_tunnel()


@router.post("/stop")
def tunnel_stop(_user: User = Depends(require_roles("TEACHER", "ADMIN"))):
    return stop_tunnel()


@router.post("/copy")
def tunnel_copy(_user: User = Depends(require_roles("TEACHER", "ADMIN"))):
    st = get_tunnel_status()
    url = st.get("public_url") or ""
    if not url:
        raise HTTPException(status_code=400, detail="Link Cloudflare chưa sẵn sàng để sao chép.")
    ok = copy_to_clipboard(url)
    return {"ok": ok, "public_url": url}

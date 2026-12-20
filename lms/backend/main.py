"""Điểm khởi chạy FastAPI cho nền tảng học tập & khảo thí Tin học 10 (TinHoc10 LMS)."""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from backend.config import STATIC_DIR, TEMPLATES_DIR
from backend.database import SessionLocal, init_db
from backend.job_queue import ensure_worker_started
from backend.routers import (
    admin_router,
    auth_router,
    exam_router,
    student_router,
    study_router,
    teacher_router,
    tunnel_router,
)
from backend.seed import seed_initial_data
from backend.tunnel_manager import schedule_auto_start, stop_tunnel


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        seed_initial_data(db)
    finally:
        db.close()
    ensure_worker_started()
    schedule_auto_start(delay_sec=1.5)
    try:
        yield
    finally:
        stop_tunnel()


app = FastAPI(
    title="TinHoc10 LMS – Nền tảng Học tập & Khảo thí Tin học 10",
    version="1.0.0",
    lifespan=lifespan,
)

STATIC_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(auth_router.router)
app.include_router(exam_router.router)
app.include_router(teacher_router.router)
app.include_router(student_router.router)
app.include_router(study_router.router)
app.include_router(admin_router.router)
app.include_router(tunnel_router.router)

logger = logging.getLogger(__name__)
try:
    from student_module.api.lms_bridge_router import router as socratic_router

    app.include_router(socratic_router)
except ImportError:
    logger.exception("CRITICAL: Không thể nạp cầu nối student_module.api.lms_bridge_router!")
    raise


def _serve_page(filename: str) -> FileResponse:
    path: Path = TEMPLATES_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Không tìm thấy giao diện {filename}")
    return FileResponse(str(path), media_type="text/html; charset=utf-8")


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]", "testserver"}
_PRIVILEGED_DEMO_BTN_RE = re.compile(
    r'\s*<button\b[^>]*data-demo-role="(?:TEACHER|ADMIN)"[^>]*>.*?</button>',
    flags=re.IGNORECASE | re.DOTALL,
)


def _is_loopback_request(request: Request) -> bool:
    """
    Chỉ coi là truy cập cục bộ khi KHÔNG đi qua Cloudflare Tunnel (`CF-Connecting-IP` / `CF-Ray`)
    và header `X-Forwarded-Host` / `Host` thuộc miền loopback.
    """
    if request.headers.get("cf-connecting-ip") or request.headers.get("cf-ray"):
        return False
    raw_host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or (request.url.hostname or "")
    )
    first_host = raw_host.split(",")[0].strip().lower()
    if first_host.startswith("[") and "]" in first_host:
        hostname = first_host[: first_host.index("]") + 1]
    else:
        hostname = first_host.split(":", 1)[0].strip()
    return hostname in _LOOPBACK_HOSTS


def _serve_login_page(request: Request) -> Response:
    """
    Trên `localhost` / `127.0.0.1`: giữ nguyên đủ 3 nút dùng thử (Teacher, Student, Admin).
    Trên tên miền công cộng (`*.trycloudflare.com`, LAN/WAN): bóc bỏ hoàn toàn nút + mật khẩu
    `TEACHER` / `ADMIN` ngay từ mã nguồn HTML phía máy chủ (chặn lộ qua `curl` / `View Source`).
    """
    if _is_loopback_request(request):
        return _serve_page("login.html")
    path: Path = TEMPLATES_DIR / "login.html"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy giao diện login.html")
    raw_html = path.read_text(encoding="utf-8")
    sanitized_html = _PRIVILEGED_DEMO_BTN_RE.sub("", raw_html).replace(
        "Tài khoản dùng thử cục bộ (Click để điền nhanh)",
        "Tài khoản Học sinh dùng thử",
    )
    return HTMLResponse(content=sanitized_html, media_type="text/html; charset=utf-8")


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "TinHoc10_LMS"}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


# --- ROUTE CÁC TRANG GIAO DIỆN HTML ---
@app.get("/")
def page_root(request: Request):
    return _serve_login_page(request)


@app.get("/login")
def page_login(request: Request):
    return _serve_login_page(request)


@app.get("/teacher")
def page_teacher():
    return _serve_page("teacher_dashboard.html")


@app.get("/teacher/studio")
def page_teacher_studio():
    return _serve_page("teacher_studio.html")


@app.get("/teacher/bank")
def page_teacher_bank():
    return _serve_page("teacher_bank.html")


@app.get("/teacher/classes")
def page_teacher_classes():
    return _serve_page("teacher_classes.html")


@app.get("/teacher/grading")
def page_teacher_grading():
    return _serve_page("teacher_grading.html")


@app.get("/teacher/exam-print")
def page_exam_print():
    return _serve_page("exam_print.html")


@app.get("/student")
def page_student():
    return _serve_page("student_dashboard.html")


@app.get("/student/study")
def page_student_study():
    return _serve_page("student_study.html")


@app.get("/student/exam")
def page_student_exam():
    return _serve_page("exam_room.html")


@app.get("/student/result")
def page_student_result():
    return _serve_page("student_result.html")


@app.get("/admin")
def page_admin():
    return _serve_page("admin.html")

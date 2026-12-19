"""Quản lý Cloudflare Quick Tunnel chạy nền cho TinHoc10 LMS (mở local trước, đăng ký & tự copy link sau)."""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from backend.config import APP_HOST, APP_PORT, BASE_DIR, CORE_AI_DIR, STORAGE_DIR

TRYCLOUDFLARE_REGEX = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
CLOUDFLARED_DOWNLOAD_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)
TUNNEL_STATE_FILE = STORAGE_DIR / "tunnel_state.json"

_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None
_WORKER_THREAD: threading.Thread | None = None
_STOP_REQUESTED = False

_STATE: dict[str, Any] = {
    "status": "idle",  # idle | starting | registering_dns | ready | error
    "public_url": "",
    "local_url": f"http://{'127.0.0.1' if APP_HOST in ('0.0.0.0', '::') else APP_HOST}:{APP_PORT}",
    "copied_to_clipboard": False,
    "status_message": "Chưa bật chia sẻ Internet (Cloudflare).",
    "error": "",
    "updated_at": 0.0,
}


def _persist_state_unlocked() -> None:
    try:
        _STATE["updated_at"] = time.time()
        TUNNEL_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        TUNNEL_STATE_FILE.write_text(json.dumps(_STATE, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def get_tunnel_status() -> dict[str, Any]:
    with _LOCK:
        return dict(_STATE)


def _find_cloudflared_binary() -> str:
    in_path = shutil.which("cloudflared")
    if in_path:
        return in_path

    # Ưu tiên bản có sẵn trong D:\AI_Agent_NCKH\tools\cloudflared.exe (chỉ đọc)
    core_bin = CORE_AI_DIR / "tools" / "cloudflared.exe"
    if core_bin.is_file() and core_bin.stat().st_size > 1_000_000:
        return str(core_bin)

    lms_tools = BASE_DIR / "tools"
    lms_bin = lms_tools / "cloudflared.exe"
    if lms_bin.is_file() and lms_bin.stat().st_size > 1_000_000:
        return str(lms_bin)

    # Tự tải bản chính thức vào lms/tools/ nếu máy khác chưa có
    lms_tools.mkdir(parents=True, exist_ok=True)
    part_path = lms_tools / "cloudflared.exe.part"
    with requests.get(CLOUDFLARED_DOWNLOAD_URL, stream=True, timeout=120) as resp:
        resp.raise_for_status()
        with open(part_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=262_144):
                if chunk:
                    f.write(chunk)
    os.replace(part_path, lms_bin)
    return str(lms_bin)


def copy_to_clipboard(text: str) -> bool:
    """Tự động copy đường dẫn vào bộ nhớ tạm Windows Clipboard."""
    if not text:
        return False
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        if os.name == "nt":
            subprocess.run(
                ["clip"],
                input=text.encode("utf-8"),
                check=True,
                creationflags=creation_flags,
            )
            return True
    except Exception:
        pass
    try:
        if os.name == "nt":
            safe = text.replace("'", "''")
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", f"Set-Clipboard -Value '{safe}'"],
                check=True,
                creationflags=creation_flags,
            )
            return True
    except Exception:
        pass
    return False


def _doh_has_a_record(doh_url: str, hostname: str) -> bool:
    try:
        r = requests.get(
            doh_url,
            params={"name": hostname, "type": "A"},
            headers={"Accept": "application/dns-json"},
            timeout=2.5,
        )
        if r.status_code != 200:
            return False
        data = r.json()
        return data.get("Status") == 0 and bool(data.get("Answer"))
    except Exception:
        return False


def _wait_dns_ready(public_url: str, max_wait: int = 12) -> None:
    hostname = urlparse(public_url).hostname or ""
    if not hostname:
        return
    for _ in range(max_wait):
        if _STOP_REQUESTED:
            return
        if _doh_has_a_record("https://1.1.1.1/dns-query", hostname) and _doh_has_a_record(
            "https://dns.google/resolve", hostname
        ):
            time.sleep(1.5)
            return
        time.sleep(1.0)


def _kill_proc(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
            proc.wait(timeout=4)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _run_tunnel_worker() -> None:
    global _PROC
    local_url = _STATE["local_url"]
    try:
        binary = _find_cloudflared_binary()
    except Exception as exc:
        with _LOCK:
            _STATE.update(
                status="error",
                error=f"Không chuẩn bị được cloudflared: {exc}",
                status_message="Không thể tải hoặc tìm thấy cloudflared.exe.",
            )
            _persist_state_unlocked()
        return

    if _STOP_REQUESTED:
        return

    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    cmd = [binary, "tunnel", "--protocol", "http2", "--url", local_url]
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creation_flags,
        )
    except Exception as exc:
        with _LOCK:
            _STATE.update(
                status="error",
                error=str(exc),
                status_message=f"Không chạy được Cloudflare Tunnel: {exc}",
            )
            _persist_state_unlocked()
        return

    with _LOCK:
        _PROC = proc

    public_url = ""
    announced = False
    found_at = 0.0

    assert proc.stdout is not None
    for line in proc.stdout:
        if _STOP_REQUESTED:
            break
        clean = line.rstrip()
        if not public_url:
            m = TRYCLOUDFLARE_REGEX.search(clean)
            if m:
                public_url = m.group(0)
                found_at = time.time()
                with _LOCK:
                    _STATE.update(
                        status="registering_dns",
                        public_url=public_url,
                        status_message="Đã cấp tên miền tạm, đang đăng ký kết nối & đồng bộ DNS Cloudflare...",
                    )
                    _persist_state_unlocked()
        elif not announced:
            reg_ok = "Registered tunnel connection" in clean
            timed_out = (time.time() - found_at) > 12.0
            if reg_ok or timed_out:
                announced = True
                _wait_dns_ready(public_url, max_wait=12)
                if _STOP_REQUESTED:
                    break
                copied = copy_to_clipboard(public_url)
                with _LOCK:
                    _STATE.update(
                        status="ready",
                        public_url=public_url,
                        copied_to_clipboard=copied,
                        error="",
                        status_message=(
                            "Link Cloudflare đã sẵn sàng và tự động copy vào Clipboard (Ctrl+V để gửi)!"
                            if copied
                            else "Link Cloudflare đã sẵn sàng (bấm Copy link để gửi cho học sinh)."
                        ),
                    )
                    _persist_state_unlocked()

    rc = proc.wait()
    with _LOCK:
        was_stopped = _STOP_REQUESTED
        _PROC = None
        if not was_stopped:
            _STATE.update(
                status="error" if not public_url else "idle",
                public_url="",
                copied_to_clipboard=False,
                error=f"Cloudflare Tunnel đã đóng (mã {rc})." if not public_url else "",
                status_message="Cloudflare Tunnel đã dừng.",
            )
            _persist_state_unlocked()


def start_tunnel() -> dict[str, Any]:
    global _STOP_REQUESTED, _WORKER_THREAD
    with _LOCK:
        if _PROC is not None and _PROC.poll() is None and _STATE["status"] in (
            "starting",
            "registering_dns",
            "ready",
        ):
            return dict(_STATE)
        _STOP_REQUESTED = False
        _STATE.update(
            status="starting",
            public_url="",
            copied_to_clipboard=False,
            error="",
            status_message="Đang khởi chạy tiến trình đăng ký link Cloudflare (web cục bộ vẫn dùng bình thường)...",
        )
        _persist_state_unlocked()
        _WORKER_THREAD = threading.Thread(target=_run_tunnel_worker, name="CloudflareTunnelWorker", daemon=True)
        _WORKER_THREAD.start()
        return dict(_STATE)


def stop_tunnel() -> dict[str, Any]:
    global _STOP_REQUESTED, _PROC
    with _LOCK:
        _STOP_REQUESTED = True
        proc = _PROC
        _PROC = None
    _kill_proc(proc)
    with _LOCK:
        _STATE.update(
            status="idle",
            public_url="",
            copied_to_clipboard=False,
            error="",
            status_message="Đã tắt Cloudflare Tunnel.",
        )
        _persist_state_unlocked()
        return dict(_STATE)


def schedule_auto_start(delay_sec: float = 1.5) -> None:
    """Tự động đăng ký link Cloudflare sau khi web cục bộ đã khởi động xong."""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("LMS_DISABLE_TUNNEL") == "1":
        return
    if os.environ.get("LMS_AUTO_TUNNEL", "1").strip() in ("0", "false", "False"):
        return

    def _delayed() -> None:
        time.sleep(max(0.5, float(delay_sec)))
        start_tunnel()

    threading.Thread(target=_delayed, name="DelayedCloudflareStart", daemon=True).start()


atexit.register(stop_tunnel)

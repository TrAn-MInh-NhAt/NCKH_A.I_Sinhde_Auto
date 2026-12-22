"""Trình khởi chạy TinHoc10 LMS (ưu tiên chạy Local trọn gói):
1) Mở web cục bộ (http://127.0.0.1:8000) lên ngay lập tức.
2) Tự kiểm tra & khởi động nền dịch vụ Local Ollama (nếu đã cài trên máy).
3) Tiến trình đăng ký link Cloudflare Tunnel chạy sau trong nền (không làm chậm mở web),
   khi hoàn tất sẽ tự động copy link vào bộ nhớ tạm (Clipboard) để gửi cho học sinh.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = LMS_DIR.parent
TUNNEL_STATE_FILE = LMS_DIR / "storage" / "tunnel_state.json"
HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}"
HEALTH_URL = f"{URL}/api/health"
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").strip().rstrip("/")


def _find_ollama_bin() -> str:
    found = shutil.which("ollama")
    if found:
        return found
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
            Path(os.environ.get("ProgramFiles", "")) / "Ollama" / "ollama.exe",
        ]
        for c in candidates:
            if c.is_file():
                return str(c)
    return ""


def _fetch_ollama_models() -> list[str] | None:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=1.5) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            return [str(m.get("name", "")) for m in payload.get("models", [])]
    except Exception:
        return None


def _ensure_local_ai_bg() -> None:
    """Tự bật Ollama nền (nếu có sẵn) và báo rõ trạng thái mô hình Local cho người dùng."""
    models = _fetch_ollama_models()
    if models is None:
        ollama_bin = _find_ollama_bin()
        if not ollama_bin:
            print(
                "[LOCAL AI] May chua cai Ollama -> Chay 'Cai_Dat_Local_AI.bat' de cai 1-click "
                "(hien tai van dung duoc 157 Blueprints & LMS binh thuong).",
                flush=True,
            )
            return
        print("[LOCAL AI] Dang tu khoi dong dich vu Ollama cuc bo trong nen...", flush=True)
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            subprocess.Popen(
                [ollama_bin, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except Exception as exc:
            print(f"[LOCAL AI] Khong the bat Ollama tu dong ({exc}).", flush=True)
            return
        for _ in range(16):
            time.sleep(0.5)
            models = _fetch_ollama_models()
            if models is not None:
                break

    if models is None:
        print("[LOCAL AI] Ollama phan hoi cham, he thong van mo Web LMS binh thuong.", flush=True)
        return

    has_main = any("llama3.2_tinhoc10" in m for m in models)
    has_embed = any("nomic-embed-text" in m for m in models)
    if has_main and has_embed:
        print("[LOCAL AI] San sang 100% offline: Ollama + llama3.2_tinhoc10 + nomic-embed-text.", flush=True)
    else:
        print(
            "[LOCAL AI] Ollama da chay nhung thieu model chuyen biet (llama3.2_tinhoc10 / nomic-embed-text). "
            "Hay chay 'Cai_Dat_Local_AI.bat' de tai & tao model tu dong.",
            flush=True,
        )


def _is_server_up() -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _open_local_browser() -> None:
    try:
        webbrowser.open(URL, new=2)
    except Exception:
        os.system(f'start "" "{URL}"')


def _watch_tunnel_state_bg() -> None:
    """Theo dõi tiến trình Cloudflare chạy nền và in link ra console ngay khi sẵn sàng."""
    last_status = ""
    announced_url = ""
    start_ts = time.time()
    while time.time() - start_ts < 120:
        try:
            if TUNNEL_STATE_FILE.is_file():
                data = json.loads(TUNNEL_STATE_FILE.read_text(encoding="utf-8"))
                st = data.get("status", "")
                pub = data.get("public_url", "")
                if st != last_status:
                    last_status = st
                    if st == "starting":
                        print("[CLOUDFLARE] Dang khoi chay tien trinh dang ky link truy cap tu xa...", flush=True)
                    elif st == "registering_dns" and pub:
                        print(f"[CLOUDFLARE] Da cap ten mien tam: {pub} (dang dong bo DNS...)", flush=True)
                if st == "ready" and pub and pub != announced_url:
                    announced_url = pub
                    border = "=" * 72
                    print(f"\n{border}", flush=True)
                    if data.get("copied_to_clipboard"):
                        print("  DA TU DONG COPY LINK CLOUDFLARE VAO CLIPBOARD (NHAN CTRL + V DE GUI)!", flush=True)
                    print(f"  LINK CHIA SE HOC SINH (INTERNET) : {pub}", flush=True)
                    print(f"  LINK CUC BO (MAY NAY)            : {URL}", flush=True)
                    print(f"{border}\n", flush=True)
                    return
                if st == "error":
                    print(f"[CLOUDFLARE] Loi dang ky tunnel: {data.get('error', '')}", flush=True)
                    return
        except Exception:
            pass
        time.sleep(1.0)


def _wait_and_open_browser() -> None:
    for _ in range(60):
        if _is_server_up():
            print(f"[OK] Web cuc bo da san sang tai {URL}. Dang mo trinh duyet...", flush=True)
            _open_local_browser()
            print("[INFO] Tien trinh dang ky link Cloudflare se chay ngam ngay sau day...", flush=True)
            threading.Thread(target=_watch_tunnel_state_bg, daemon=True).start()
            return
        time.sleep(0.35)


def main() -> int:
    # Đảm bảo import được cả core/, student_module/ lẫn lms/backend/ dù chạy từ Python Portable
    for p in (str(ROOT_DIR), str(LMS_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)

    os.chdir(str(LMS_DIR))
    print("==============================================================")
    print("  TINHOC10 LMS - HE THONG HOC TAP VA KHAO THI TIN HOC 10")
    print("  Khoa Toan - Tin | Truong Dai hoc Su pham - Dai hoc Da Nang")
    print("==============================================================")
    print(f"[INFO] Thu muc LMS : {LMS_DIR}")
    print(f"[INFO] Python      : {sys.executable}")
    print(f"[INFO] Web cuc bo  : {URL}")
    print()

    if _is_server_up():
        print(f"[OK] May chu dang chay san tai {URL}. Dang mo trinh duyet...")
        _open_local_browser()
        if TUNNEL_STATE_FILE.is_file():
            try:
                st = json.loads(TUNNEL_STATE_FILE.read_text(encoding="utf-8"))
                if st.get("status") == "ready" and st.get("public_url"):
                    print(f"[CLOUDFLARE] Link chia se dang hoat dong: {st['public_url']}")
            except Exception:
                pass
        return 0

    threading.Thread(target=_ensure_local_ai_bg, daemon=True).start()
    opener = threading.Thread(target=_wait_and_open_browser, daemon=True)
    opener.start()

    print("[INFO] Buoc 1: Mo may chu Web cuc bo & trinh duyet ngay lap tuc...")
    print("[INFO] Buoc 2: Kiem tra Local AI Ollama & dang ky link Cloudflare ngam...")
    print("[TIP]  Giu cua so nay mo khi cho hoc sinh lam bai qua mang. Nhan Ctrl+C de tat.")
    print()

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "backend.main:app",
        "--host",
        HOST,
        "--port",
        str(PORT),
    ]
    try:
        return subprocess.call(cmd, cwd=str(LMS_DIR))
    except KeyboardInterrupt:
        print("\n[INFO] Da dung may chu TinHoc10 LMS va Cloudflare Tunnel.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Trình khởi chạy TinHoc10 LMS: tự bật Uvicorn và tự mở trình duyệt ngay khi sẵn sàng."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

LMS_DIR = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}"
HEALTH_URL = f"{URL}/api/health"


def _is_server_up() -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _wait_and_open_browser() -> None:
    for _ in range(60):
        if _is_server_up():
            try:
                webbrowser.open(URL, new=2)
            except Exception:
                os.system(f'start "" "{URL}"')
            return
        time.sleep(0.4)


def main() -> int:
    os.chdir(str(LMS_DIR))
    print("==============================================================")
    print("  TINHOC10 LMS - HE THONG HOC TAP VA KHAO THI TIN HOC 10")
    print("  Khoa Toan - Tin | Truong Dai hoc Su pham - Dai hoc Da Nang")
    print("==============================================================")
    print(f"[INFO] Thu muc LMS : {LMS_DIR}")
    print(f"[INFO] Python      : {sys.executable}")
    print(f"[INFO] Dia chi Web : {URL}")
    print()

    if _is_server_up():
        print(f"[OK] May chu dang chay san tai {URL}. Dang mo trinh duyet...")
        try:
            webbrowser.open(URL, new=2)
        except Exception:
            os.system(f'start "" "{URL}"')
        return 0

    opener = threading.Thread(target=_wait_and_open_browser, daemon=True)
    opener.start()

    print("[INFO] Dang khoi dong may chu Uvicorn va tu dong mo trinh duyet...")
    print("[TIP]  Giu cua so nay mo trong khi su dung. Nhan Ctrl+C de tat server.")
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
        print("\n[INFO] Da dung may chu TinHoc10 LMS.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""
VRAMCoordinator (`inference/vram_lock.py`):
Điều phối truy cập tuần tự tới GPU 4GB VRAM (RTX 3050 / Ollama `llama3.2_tinhoc10`)
ở cả hai cấp:
1. Cùng tiến trình (in-process): dùng `injected_lock` (nhận từ `_get_gpu_vram_lock()`
   của `app_ui.py`) hoặc `threading.Lock` nội bộ.
2. Liên tiến trình (cross-process): dùng khóa tệp `data/.gpu_vram.lock` thuần thư viện
   chuẩn Python (`msvcrt.locking` trên Windows, `fcntl.flock` trên POSIX/Linux).

Khi hết thời gian chờ (`acquire_timeout_sec`, mặc định 25.0s), ném `VRAMLockTimeoutError`
để `OllamaLocalAdapter` tự động hạ cấp mượt sang `DeterministicTemplateAdapter` (<50ms, 0-VRAM).
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class VRAMLockTimeoutError(TimeoutError):
    """Ném ra khi không thể giành khóa GPU VRAM trong thời hạn cho phép."""


def _try_acquire_file_lock(fd: int) -> None:
    """Thử khóa 1 byte đầu của tệp không chặn (non-blocking), ném OSError nếu đang bận."""
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_file_lock(fd: int) -> None:
    """Giải phóng khóa tệp liên tiến trình an toàn."""
    try:
        if os.name == "nt":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _open_lock_fd(lock_path: Path) -> int:
    """Mở tệp khóa với tối thiểu 1 byte để `msvcrt.locking` hoạt động ổn định trên Windows."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(lock_path), flags, 0o600)
    try:
        st = os.fstat(fd)
        if st.st_size == 0:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\x00")
            except OSError:
                # Nếu tiến trình khác đang giữ khóa trên byte 0 thì bỏ qua việc ghi mồi.
                pass
    except OSError:
        pass
    return fd


class VRAMCoordinator:
    """
    Bộ điều phối khóa 4GB VRAM kết hợp khóa luồng (thread lock) và khóa tệp liên tiến trình.
    """

    def __init__(
        self,
        injected_lock: Optional[Any] = None,
        lock_file_path: Optional[Path | str] = None,
        acquire_timeout_sec: float = 25.0,
        poll_interval_sec: float = 0.05,
    ) -> None:
        self._thread_lock: Any = (
            injected_lock if injected_lock is not None else threading.Lock()
        )
        self.lock_file_path: Optional[Path] = (
            Path(lock_file_path) if lock_file_path is not None else None
        )
        self.acquire_timeout_sec: float = max(0.01, float(acquire_timeout_sec))
        self.poll_interval_sec: float = max(0.005, float(poll_interval_sec))

    def _acquire_thread_lock(self, deadline: float) -> bool:
        """Giành khóa luồng trong hạn `deadline`, hỗ trợ cả Lock chuẩn và lock tùy biến."""
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return False
        try:
            return bool(self._thread_lock.acquire(timeout=remaining))
        except TypeError:
            # Phòng hờ lock tùy biến không hỗ trợ tham số `timeout`
            while True:
                if self._thread_lock.acquire(False):
                    return True
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    return False
                time.sleep(min(self.poll_interval_sec, rem))

    @contextmanager
    def acquire(self, timeout_sec: Optional[float] = None) -> Iterator[float]:
        """
        Context manager tuần tự hóa truy cập GPU VRAM.
        Trả về `vram_wait_ms` (thời gian chờ khóa tính theo ms) hoặc ném `VRAMLockTimeoutError`.
        """
        timeout = (
            self.acquire_timeout_sec
            if timeout_sec is None
            else max(0.001, float(timeout_sec))
        )
        start = time.monotonic()
        deadline = start + timeout

        thread_acquired = False
        fd: Optional[int] = None
        file_locked = False

        try:
            thread_acquired = self._acquire_thread_lock(deadline)
            if not thread_acquired:
                raise VRAMLockTimeoutError(
                    f"Hết thời gian chờ khóa luồng GPU VRAM ({timeout:.2f}s)."
                )

            if self.lock_file_path is not None:
                fd = _open_lock_fd(self.lock_file_path)
                while True:
                    try:
                        _try_acquire_file_lock(fd)
                        file_locked = True
                        break
                    except OSError:
                        rem = deadline - time.monotonic()
                        if rem <= 0.0:
                            raise VRAMLockTimeoutError(
                                f"Hết thời gian chờ khóa tệp GPU VRAM ({timeout:.2f}s) "
                                f"tại '{self.lock_file_path}'."
                            )
                        time.sleep(min(self.poll_interval_sec, rem))

            wait_ms = round((time.monotonic() - start) * 1000.0, 3)
            yield wait_ms
        finally:
            if file_locked and fd is not None:
                _release_file_lock(fd)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if thread_acquired:
                try:
                    self._thread_lock.release()
                except RuntimeError:
                    pass


__all__ = [
    "VRAMCoordinator",
    "VRAMLockTimeoutError",
]

# -*- coding: utf-8 -*-
"""
VRAMCoordinator (`inference/vram_lock.py`):
Điều phối truy cập tuần tự FIFO công bằng tuyệt đối tới GPU 4GB VRAM
(RTX 3050 / Ollama `llama3.2_tinhoc10` với `num_ctx=2048`) ở cả hai cấp:
1. Cùng tiến trình (in-process): hàng đợi vé FIFO (`collections.deque` + `threading.Condition`),
   hỗ trợ re-entrant trên cùng một luồng (chống deadlock khi gọi lồng nhau) và đồng bộ
   với `injected_lock` từ `app_ui.py`.
2. Liên tiến trình (cross-process): hàng đợi tệp vé FIFO (`<lock>.queue/*.ticket`) kèm kiểm tra
   tiến trình mồ côi (*stale PID check*) kết hợp khóa tệp OS (`msvcrt.locking` / `fcntl.flock`).

Khi hết thời gian chờ (`acquire_timeout_sec`, mặc định 25.0s), ném `VRAMLockTimeoutError`
để `OllamaLocalAdapter` tự động hạ cấp mượt sang `DeterministicTemplateAdapter` (<50ms, 0-VRAM).
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

if os.name == "nt":
    import msvcrt

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _OpenProcess = _k32.OpenProcess
    _OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _OpenProcess.restype = ctypes.c_void_p
    _GetExitCodeProcess = _k32.GetExitCodeProcess
    _GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    _GetExitCodeProcess.restype = ctypes.c_int
    _CloseHandle = _k32.CloseHandle
    _CloseHandle.argtypes = [ctypes.c_void_p]
    _CloseHandle.restype = ctypes.c_int
else:
    import fcntl


class VRAMLockTimeoutError(TimeoutError):
    """Ném ra khi không thể giành khóa GPU VRAM trong thời hạn cho phép."""


def _is_pid_alive(pid: int) -> bool:
    """Kiểm tra tiến trình `pid` còn sống hay đã kết thúc để thu dọn vé mồ côi."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        handle = _OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
        if not handle:
            # Nếu lỗi ACCESS_DENIED (5) thì tiến trình vẫn đang chạy dưới user khác
            err = ctypes.get_last_error()
            return err == 5
        try:
            exit_code = ctypes.c_uint32(0)
            ok = _GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return True
            return int(exit_code.value) == _STILL_ACTIVE
        finally:
            _CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False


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
                pass
    except OSError:
        pass
    return fd


class _ProcessFIFOGate:
    """Hàng đợi vé FIFO dùng chung cấp tiến trình cho cùng một khóa tài nguyên VRAM."""

    def __init__(self) -> None:
        self.cond = threading.Condition(threading.Lock())
        self.wait_queue: deque[int] = deque()
        self.ticket_seq: int = 0
        self.active_owner_tid: Optional[int] = None
        self.reentrant_depth: int = 0


_PROCESS_GATES_LOCK = threading.Lock()
_PROCESS_GATES: dict[str, _ProcessFIFOGate] = {}
_TICKET_NS_LOCK = threading.Lock()
_LAST_TICKET_NS: int = 0


def _next_monotonic_ticket_ns() -> int:
    """Sinh nhãn thời gian nanosecond đơn điệu nghiêm ngặt để bảo toàn thứ tự vé FIFO."""
    global _LAST_TICKET_NS
    with _TICKET_NS_LOCK:
        now_ns = time.time_ns()
        if now_ns <= _LAST_TICKET_NS:
            now_ns = _LAST_TICKET_NS + 1
        _LAST_TICKET_NS = now_ns
        return now_ns


def _get_process_fifo_gate(
    lock_file_path: Optional[Path], injected_lock: Optional[Any], fallback_id: int
) -> _ProcessFIFOGate:
    if lock_file_path is not None:
        norm = os.path.normcase(os.path.abspath(str(lock_file_path)))
        key = f"file:{norm}"
    elif injected_lock is not None:
        key = f"lock:{id(injected_lock)}"
    else:
        key = f"inst:{fallback_id}"
    with _PROCESS_GATES_LOCK:
        gate = _PROCESS_GATES.get(key)
        if gate is None:
            gate = _ProcessFIFOGate()
            _PROCESS_GATES[key] = gate
        return gate


class VRAMCoordinator:
    """
    Bộ điều phối khóa 4GB VRAM đảm bảo thứ tự FIFO 100% cả nội tiến trình lẫn liên tiến trình.
    """

    def __init__(
        self,
        injected_lock: Optional[Any] = None,
        lock_file_path: Optional[Path | str] = None,
        acquire_timeout_sec: float = 25.0,
        poll_interval_sec: float = 0.02,
    ) -> None:
        self._injected_lock: Optional[Any] = injected_lock
        self.lock_file_path: Optional[Path] = (
            Path(lock_file_path) if lock_file_path is not None else None
        )
        self._gate = _get_process_fifo_gate(
            self.lock_file_path, self._injected_lock, id(self)
        )
        self.acquire_timeout_sec: float = max(0.01, float(acquire_timeout_sec))
        self.poll_interval_sec: float = max(0.005, float(poll_interval_sec))

    def is_busy(self) -> bool:
        """Kiểm tra nhanh khóa VRAM hiện đang có luồng hoặc tiến trình khác nắm giữ hay không."""
        with self._gate.cond:
            if self._gate.active_owner_tid is not None or bool(self._gate.wait_queue):
                return True
        if self._injected_lock is not None and hasattr(self._injected_lock, "locked"):
            try:
                if bool(self._injected_lock.locked()):
                    return True
            except Exception:
                pass
        if self.lock_file_path is not None:
            queue_dir = (
                self.lock_file_path.parent / f"{self.lock_file_path.name}.queue"
            )
            try:
                if queue_dir.is_dir() and any(
                    p.suffix == ".ticket" for p in queue_dir.iterdir()
                ):
                    return True
            except OSError:
                pass
        return False

    def _enqueue_fifo_in_process(self) -> int:
        with self._gate.cond:
            self._gate.ticket_seq += 1
            my_ticket = self._gate.ticket_seq
            self._gate.wait_queue.append(my_ticket)
            return my_ticket

    def _wait_fifo_in_process(self, tid: int, my_ticket: int, deadline: float) -> bool:
        with self._gate.cond:
            try:
                while True:
                    if (
                        self._gate.active_owner_tid is None
                        and self._gate.wait_queue
                        and self._gate.wait_queue[0] == my_ticket
                    ):
                        self._gate.wait_queue.popleft()
                        self._gate.active_owner_tid = tid
                        self._gate.reentrant_depth = 1
                        return True
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        return False
                    self._gate.cond.wait(timeout=rem)
            finally:
                if my_ticket in self._gate.wait_queue:
                    self._gate.wait_queue.remove(my_ticket)
                    self._gate.cond.notify_all()

    def _cancel_fifo_ticket(self, my_ticket: int) -> None:
        with self._gate.cond:
            if my_ticket in self._gate.wait_queue:
                self._gate.wait_queue.remove(my_ticket)
                self._gate.cond.notify_all()

    def _release_fifo_in_process(self) -> None:
        with self._gate.cond:
            self._gate.active_owner_tid = None
            self._gate.reentrant_depth = 0
            self._gate.cond.notify_all()

    def _acquire_injected_lock(self, deadline: float) -> bool:
        if self._injected_lock is None:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return False
        try:
            return bool(self._injected_lock.acquire(timeout=remaining))
        except TypeError:
            while True:
                if self._injected_lock.acquire(False):
                    return True
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    return False
                time.sleep(min(self.poll_interval_sec, rem))

    def _prune_and_check_head_ticket(
        self, queue_dir: Path, my_ticket_name: str, stale_ttl_sec: float
    ) -> bool:
        try:
            entries = sorted(p for p in queue_dir.iterdir() if p.suffix == ".ticket")
        except OSError:
            return True

        now_wall = time.time()
        for entry in entries:
            if entry.name == my_ticket_name:
                return True
            # Kiểm tra vé đứng trước còn sống không
            parts = entry.stem.split("_")
            ticket_pid = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else -1
            is_stale = False
            if ticket_pid > 0 and not _is_pid_alive(ticket_pid):
                is_stale = True
            else:
                try:
                    age = now_wall - entry.stat().st_mtime
                    if age > stale_ttl_sec:
                        is_stale = True
                except OSError:
                    is_stale = True

            if is_stale:
                try:
                    entry.unlink()
                except OSError:
                    pass
                continue
            # Có một vé sống hợp lệ đứng trước trong hàng đợi FIFO
            return False
        return True

    @contextmanager
    def acquire(self, timeout_sec: Optional[float] = None) -> Iterator[float]:
        """
        Context manager tuần tự hóa FIFO truy cập GPU VRAM.
        Trả về `vram_wait_ms` (thời gian chờ khóa tính theo ms) hoặc ném `VRAMLockTimeoutError`.
        """
        tid = threading.get_ident()
        with self._gate.cond:
            if self._gate.active_owner_tid == tid:
                self._gate.reentrant_depth += 1
                reentrant = True
            else:
                reentrant = False

        if reentrant:
            try:
                yield 0.0
            finally:
                with self._gate.cond:
                    self._gate.reentrant_depth = max(1, self._gate.reentrant_depth - 1)
            return

        timeout = (
            self.acquire_timeout_sec
            if timeout_sec is None
            else max(0.001, float(timeout_sec))
        )
        start = time.monotonic()
        deadline = start + timeout

        my_fifo_ticket: Optional[int] = None
        fifo_acquired = False
        injected_acquired = False
        fd: Optional[int] = None
        file_locked = False
        queue_dir: Optional[Path] = None
        ticket_name: str = ""
        ticket_path: Optional[Path] = None

        try:
            # Đăng ký đồng bộ cả vé hàng đợi luồng nội tiến trình lẫn vé tệp liên tiến trình ngay lúc đến
            with self._gate.cond:
                self._gate.ticket_seq += 1
                my_fifo_ticket = self._gate.ticket_seq
                self._gate.wait_queue.append(my_fifo_ticket)
                if self.lock_file_path is not None:
                    queue_dir = (
                        self.lock_file_path.parent / f"{self.lock_file_path.name}.queue"
                    )
                    queue_dir.mkdir(parents=True, exist_ok=True)
                    ts_ns = _next_monotonic_ticket_ns()
                    ticket_name = (
                        f"{ts_ns:020d}_{os.getpid():08d}_{uuid.uuid4().hex[:8]}.ticket"
                    )
                    ticket_path = queue_dir / ticket_name
                    ticket_path.write_text(
                        f"{os.getpid()}\n{time.time():.6f}\n", encoding="utf-8"
                    )

            fifo_acquired = self._wait_fifo_in_process(tid, my_fifo_ticket, deadline)
            if not fifo_acquired:
                raise VRAMLockTimeoutError(
                    f"Hết thời gian chờ hàng đợi FIFO luồng GPU VRAM ({timeout:.2f}s)."
                )

            if self.lock_file_path is not None and queue_dir is not None:
                stale_ttl = max(120.0, timeout * 4.0)
                fd = _open_lock_fd(self.lock_file_path)
                while True:
                    is_head = self._prune_and_check_head_ticket(
                        queue_dir, ticket_name, stale_ttl
                    )
                    if is_head:
                        try:
                            _try_acquire_file_lock(fd)
                            file_locked = True
                            break
                        except OSError:
                            pass

                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        raise VRAMLockTimeoutError(
                            f"Hết thời gian chờ khóa tệp FIFO GPU VRAM ({timeout:.2f}s) "
                            f"tại '{self.lock_file_path}'."
                        )
                    time.sleep(min(self.poll_interval_sec, rem))

            injected_acquired = self._acquire_injected_lock(deadline)
            if not injected_acquired:
                raise VRAMLockTimeoutError(
                    f"Hết thời gian chờ khóa chia sẻ GPU VRAM ({timeout:.2f}s)."
                )

            wait_ms = round((time.monotonic() - start) * 1000.0, 3)
            yield wait_ms
        finally:
            if injected_acquired and self._injected_lock is not None:
                try:
                    self._injected_lock.release()
                except RuntimeError:
                    pass
            if ticket_path is not None:
                try:
                    ticket_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if file_locked and fd is not None:
                _release_file_lock(fd)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if queue_dir is not None:
                try:
                    queue_dir.rmdir()
                except OSError:
                    pass
            if my_fifo_ticket is not None and not fifo_acquired:
                self._cancel_fifo_ticket(my_fifo_ticket)
            if fifo_acquired:
                self._release_fifo_in_process()


__all__ = [
    "VRAMCoordinator",
    "VRAMLockTimeoutError",
]

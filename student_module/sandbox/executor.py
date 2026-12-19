# -*- coding: utf-8 -*-
"""
Lớp 4 — Trình Thực thi Cô lập Subprocess cấp Hệ điều hành (`SubprocessSandbox`)
và khung mở rộng `DockerSandbox` cho Tin học 10 Chủ đề F (Mục 5.1-A2).

Tính năng bảo vệ Lớp 4 (thuần Python stdlib):
- Luôn chạy `SecurityASTGate` (Lớp 1–2) trước khi khởi tạo tiến trình con.
- Thư mục tạm riêng `tempfile.mkdtemp(prefix="py10_sb_")` làm `cwd`, dọn dẹp an toàn
  trong `finally:` (chịu khóa tệp Windows).
- Biến môi trường tối giản (Windows: `SYSTEMROOT, TEMP, TMP, PYTHONUTF8=1`;
  Linux: `LANG, TMPDIR, PYTHONUTF8=1`) — không rò khóa API hay `USERPROFILE`.
- Giới hạn tài nguyên cấp OS:
  * Windows: Win32 Job Object (`ctypes.windll.kernel32`) với `PROCESS_MEMORY = 128 MB`,
    `ACTIVE_PROCESS = 1`, `KILL_ON_JOB_CLOSE`, kèm dự phòng `taskkill /F /T /PID`.
  * Linux/POSIX: `resource.setrlimit` (`RLIMIT_AS`, `RLIMIT_CPU`, `RLIMIT_FSIZE`,
    `RLIMIT_NOFILE`, `RLIMIT_NPROC`).
- Bộ đọc Pipe giới hạn dung lượng (Bounded Pipe Reader): `stdout <= 16 KB`,
  `stderr <= 8 KB`, diệt tiến trình con ngay khi tràn -> `OUTPUT_LIMIT_EXCEEDED`.
- Giao thức Nonce 128-bit chống giả mạo kết quả bằng `print()`.
- Lọc đường dẫn máy chủ (`sanitize_error_message`) để không bao giờ lộ đường dẫn thật.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from student_module.sandbox.ast_gate import SecurityASTGate
from student_module.schemas.models import ASTFeatures

DEFAULT_TIMEOUT_SEC: float = 2.0
DEFAULT_MEMORY_LIMIT_MB: int = 128
DEFAULT_MAX_STDOUT_BYTES: int = 16_384
DEFAULT_MAX_STDERR_BYTES: int = 8_192
DEFAULT_MAX_CONCURRENT_SANDBOXES: int = 8

_BOOTSTRAP_PATH: Path = Path(__file__).resolve().parent / "runner_bootstrap.py"
_REPO_ROOT_PATH: Path = Path(__file__).resolve().parents[2]
_WORKSPACE_PARENT_PATH: Path = _REPO_ROOT_PATH.parent

# Các mã thoát Windows thường gặp khi bị giới hạn bộ nhớ / CPU Job Object / crash cấp thấp
_WINDOWS_OOM_CODES: frozenset[int] = frozenset(
    {
        0xC0000017,  # STATUS_NO_MEMORY
        -1073741801,  # signed int32 của 0xC0000017
        0xC000012D,  # STATUS_COMMITMENT_LIMIT
        -1073741523,  # signed int32 của 0xC000012D
        0xC00000FD,  # STATUS_STACK_OVERFLOW
        -1073741571,  # signed int32 của 0xC00000FD
    }
)
_WINDOWS_JOB_TIME_CODES: frozenset[int] = frozenset(
    {
        0xC0000044,  # STATUS_QUOTA_EXCEEDED
        -1073741756,
    }
)

# Bắt cả đường dẫn có khoảng trắng trong dấu nháy lẫn không nháy (Windows & POSIX — SB-05)
_QUOTED_HOST_PATH_RE = re.compile(
    r"""(['"])(?:[A-Za-z]:[\\/]|/(?:home|Users|tmp|var|usr|opt|etc|app|workspace|root|mnt|srv|private)/)[^'"\r\n]*\1""",
    re.IGNORECASE,
)
_WIN_PATH_RE = re.compile(
    r"(?i)[A-Za-z]:[\\/](?:[^'\"\r\n:*?<>|;,)\]}]*[\\/])*"
    r"(?:[^'\"\r\n:*?<>|;,)\]}]+?\.(?:py|pyc|pyo|pyd|json|jsonl|db|sqlite|sqlite3|txt|log|exe|dll|bat|cmd|ps1|sh|md)"
    r"|[^'\"\s\r\n:*?<>|;,)\]}]+)"
)
_POSIX_PATH_RE = re.compile(
    r"/(?:home|Users|tmp|var|usr|opt|etc|app|workspace|root|mnt|srv|private)"
    r"(?:/[^'\"\r\n:*?<>|;,)\]}]+)+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SandboxRunResult:
    """Kết quả thống nhất trả về sau mỗi lượt thực thi mã học sinh trong Sandbox."""

    status: str
    stdout: str = ""
    stderr: str = ""
    return_value: Any = None
    error_type: str = ""
    error_line: Optional[int] = None
    sanitized_error_msg: str = ""
    execution_time_ms: float = 0.0
    ast_features: Optional[ASTFeatures] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", str(self.status))
        object.__setattr__(self, "stdout", str(self.stdout or ""))
        object.__setattr__(self, "stderr", str(self.stderr or ""))
        object.__setattr__(self, "error_type", str(self.error_type or ""))
        if self.error_line is not None:
            object.__setattr__(self, "error_line", int(self.error_line))
        object.__setattr__(
            self, "sanitized_error_msg", str(self.sanitized_error_msg or "")
        )
        object.__setattr__(self, "execution_time_ms", float(self.execution_time_ms))

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "return_value": self.return_value,
            "error_type": self.error_type,
            "error_line": self.error_line,
            "sanitized_error_msg": self.sanitized_error_msg,
            "execution_time_ms": self.execution_time_ms,
            "ast_features": self.ast_features.to_dict()
            if self.ast_features is not None
            else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SandboxRunResult":
        feat = data.get("ast_features")
        return cls(
            status=str(data.get("status", "RUNTIME_ERROR")),
            stdout=str(data.get("stdout", "")),
            stderr=str(data.get("stderr", "")),
            return_value=data.get("return_value"),
            error_type=str(data.get("error_type", "")),
            error_line=data.get("error_line"),
            sanitized_error_msg=str(data.get("sanitized_error_msg", "")),
            execution_time_ms=float(data.get("execution_time_ms", 0.0)),
            ast_features=ASTFeatures.from_dict(feat)
            if isinstance(feat, Mapping)
            else feat,
        )


def sanitize_error_message(
    msg: str,
    *,
    extra_paths: Sequence[str] = (),
) -> str:
    """Tẩy sạch toàn bộ đường dẫn tệp máy chủ (kể cả đường dẫn có khoảng trắng) khỏi thông điệp lỗi."""
    cleaned = str(msg or "").strip()
    if not cleaned:
        return ""

    default_candidates = [
        *extra_paths,
        os.getcwd(),
        str(_REPO_ROOT_PATH),
        str(_WORKSPACE_PARENT_PATH),
        tempfile.gettempdir(),
        str(_BOOTSTRAP_PATH),
        str(_BOOTSTRAP_PATH.parent),
        sys.executable,
        getattr(sys, "_base_executable", ""),
        sys.prefix,
        getattr(sys, "base_prefix", ""),
        os.environ.get("USERPROFILE", ""),
        os.environ.get("HOME", ""),
    ]
    paths_to_scrub: list[str] = []
    for p in default_candidates:
        s = str(p or "").strip().rstrip("\\/")
        if len(s) >= 3 and s not in paths_to_scrub:
            paths_to_scrub.append(s)

    cleaned = _QUOTED_HOST_PATH_RE.sub(r"\1<sandbox>\1", cleaned)

    # Thay đường dẫn dài trước để tránh còn sót phần đuôi có khoảng trắng
    paths_to_scrub.sort(key=len, reverse=True)
    for raw_path in paths_to_scrub:
        for variant in {raw_path, raw_path.replace("\\", "/"), raw_path.replace("/", "\\")}:
            if not variant:
                continue
            pat = re.compile(
                re.escape(variant) + r"(?:[\\/][^'\"\s\r\n:*?<>|;,)\]}]+)*",
                re.IGNORECASE,
            )
            cleaned = pat.sub("<sandbox>", cleaned)

    cleaned = _WIN_PATH_RE.sub("<sandbox>", cleaned)
    cleaned = _POSIX_PATH_RE.sub("<sandbox>", cleaned)
    cleaned = cleaned.replace("runner_bootstrap.py", "<sandbox>")
    return cleaned[:1000]


def _resolve_sandbox_python_executable() -> str:
    """
    Trả về đường dẫn trình thông dịch Python thật để tránh lỗi stub launcher của venv
    trên Windows bị Win32 Job Object (ActiveProcessLimit=1) chặn spawn tiến trình con.
    """
    if os.name == "nt":
        base_exe = getattr(sys, "_base_executable", "")
        if base_exe and os.path.isfile(base_exe):
            return str(base_exe)
    return sys.executable


def _build_minimal_env(tmpdir: str) -> dict[str, str]:
    """Tạo tập biến môi trường tối giản tuyệt đối (không sao chép os.environ)."""
    if os.name == "nt":
        return {
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "TEMP": tmpdir,
            "TMP": tmpdir,
            "PYTHONUTF8": "1",
        }
    return {
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": tmpdir,
        "PYTHONUTF8": "1",
    }


def _safe_rmtree(path: str) -> None:
    """Dọn dẹp thư mục tạm an toàn trên Windows (thử lại nếu tệp tạm thời bị khóa)."""
    if not path or not os.path.exists(path):
        return
    for attempt in range(5):
        try:
            shutil.rmtree(path)
            return
        except OSError:
            time.sleep(0.04 * (attempt + 1))
    shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------------------
# Win32 Job Object (chỉ định nghĩa & dùng trên Windows thuần ctypes)
# ---------------------------------------------------------------------------
if os.name == "nt":
    _CREATE_SUSPENDED = 0x00000004
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
    _JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
    _JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    _JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _CreateJobObjectW = _kernel32.CreateJobObjectW
    _CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    _CreateJobObjectW.restype = ctypes.c_void_p

    _SetInformationJobObject = _kernel32.SetInformationJobObject
    _SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    _SetInformationJobObject.restype = ctypes.c_int

    _AssignProcessToJobObject = _kernel32.AssignProcessToJobObject
    _AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _AssignProcessToJobObject.restype = ctypes.c_int

    _TerminateJobObject = _kernel32.TerminateJobObject
    _TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _TerminateJobObject.restype = ctypes.c_int

    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [ctypes.c_void_p]
    _CloseHandle.restype = ctypes.c_int

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", ctypes.c_uint32),
            ("dwHighDateTime", ctypes.c_uint32),
        ]

    _GetProcessTimes = _kernel32.GetProcessTimes
    _GetProcessTimes.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    _GetProcessTimes.restype = ctypes.c_int

    _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    _NtResumeProcess = _ntdll.NtResumeProcess
    _NtResumeProcess.argtypes = [ctypes.c_void_p]
    _NtResumeProcess.restype = ctypes.c_int32


def _get_win32_process_cpu_sec(proc: subprocess.Popen[bytes]) -> Optional[float]:
    """Đọc tổng thời gian CPU (User + Kernel) thực tế của tiến trình con trên Windows."""
    if os.name != "nt":
        return None
    proc_handle = getattr(proc, "_handle", None)
    if not proc_handle:
        return None
    ct = _FILETIME()
    et = _FILETIME()
    kt = _FILETIME()
    ut = _FILETIME()
    try:
        if not _GetProcessTimes(
            int(proc_handle),
            ctypes.byref(ct),
            ctypes.byref(et),
            ctypes.byref(kt),
            ctypes.byref(ut),
        ):
            return None
        k_ticks = (int(kt.dwHighDateTime) << 32) | int(kt.dwLowDateTime)
        u_ticks = (int(ut.dwHighDateTime) << 32) | int(ut.dwLowDateTime)
        return (k_ticks + u_ticks) / 10_000_000.0
    except Exception:
        return None


def _resume_suspended_win32_process(proc: subprocess.Popen[bytes]) -> bool:
    """Đánh thức tiến trình con Windows sau khi đã gắn vào Win32 Job Object (0ms race window)."""
    if os.name != "nt":
        return True
    proc_handle = getattr(proc, "_handle", None)
    if not proc_handle:
        return False
    status = _NtResumeProcess(int(proc_handle))
    return int(status) == 0


class _Win32JobGuard:
    """Bọc Win32 Job Object để giới hạn RAM (128 MB), CPU time, số tiến trình (=1) và diệt cây tiến trình."""

    def __init__(
        self,
        memory_limit_mb: int = DEFAULT_MEMORY_LIMIT_MB,
        cpu_time_limit_sec: Optional[float] = None,
    ) -> None:
        self.handle: Optional[int] = None
        self.assigned: bool = False
        self.memory_limit_bytes: int = max(32, int(memory_limit_mb)) * 1024 * 1024

        if os.name != "nt":
            return

        job = _CreateJobObjectW(None, None)
        if not job:
            return

        limit_flags = (
            _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        if cpu_time_limit_sec is not None and float(cpu_time_limit_sec) > 0.0:
            limit_flags |= _JOB_OBJECT_LIMIT_PROCESS_TIME
            # Win32 PerProcessUserTimeLimit tính theo đơn vị 100-nanosecond ticks
            info.BasicLimitInformation.PerProcessUserTimeLimit = max(
                1_000_000, int(math.ceil(float(cpu_time_limit_sec) * 10_000_000))
            )
        info.BasicLimitInformation.LimitFlags = limit_flags
        info.BasicLimitInformation.ActiveProcessLimit = 1
        info.ProcessMemoryLimit = self.memory_limit_bytes

        ok = _SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            _CloseHandle(job)
            return

        self.handle = int(job)

    def assign(self, proc: subprocess.Popen[bytes]) -> bool:
        if os.name != "nt" or not self.handle:
            return False
        proc_handle = getattr(proc, "_handle", None)
        if not proc_handle:
            return False
        ok = _AssignProcessToJobObject(self.handle, int(proc_handle))
        self.assigned = bool(ok)
        return self.assigned

    def terminate(self) -> None:
        if os.name == "nt" and self.handle:
            try:
                _TerminateJobObject(self.handle, 1)
            except Exception:
                pass

    def close(self) -> None:
        if os.name == "nt" and self.handle:
            try:
                _CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None


def _kill_process_tree(
    proc: subprocess.Popen[bytes],
    job_guard: Optional[_Win32JobGuard] = None,
) -> None:
    """Diệt triệt để tiến trình con và mọi tiến trình cháu (không để lại tiến trình mồ côi)."""
    if job_guard is not None:
        job_guard.terminate()

    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass

    if os.name == "nt" and proc.poll() is None:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass

    try:
        proc.wait(timeout=1.0)
    except Exception:
        pass

    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except Exception:
                pass


def _make_posix_preexec_fn(memory_limit_mb: int, timeout_sec: float):
    """Tạo hàm preexec_fn thiết lập `resource.setrlimit` cho tiến trình con trên Linux/POSIX."""

    def _apply_rlimits() -> None:
        try:
            import resource
        except ImportError:
            return

        mem_bytes = max(64, int(memory_limit_mb)) * 1024 * 1024
        cpu_secs = max(2, int(math.ceil(timeout_sec)) + 1)

        limits = [
            (getattr(resource, "RLIMIT_CPU", None), (cpu_secs, cpu_secs)),
            (getattr(resource, "RLIMIT_FSIZE", None), (0, 0)),
            (getattr(resource, "RLIMIT_AS", None), (mem_bytes, mem_bytes)),
            (getattr(resource, "RLIMIT_NOFILE", None), (32, 32)),
        ]
        if hasattr(resource, "RLIMIT_NPROC"):
            limits.append((resource.RLIMIT_NPROC, (0, 0)))

        for res_const, (soft, hard) in limits:
            if res_const is None:
                continue
            try:
                cur_soft, cur_hard = resource.getrlimit(res_const)
                if cur_hard != resource.RLIM_INFINITY:
                    hard = min(hard, cur_hard)
                    soft = min(soft, hard)
                resource.setrlimit(res_const, (soft, hard))
            except (ValueError, OSError):
                continue

    return _apply_rlimits


class _BoundedPipeReader:
    """Đọc pipe của tiến trình con trên luồng riêng với trần byte cứng, diệt ngay nếu tràn."""

    def __init__(
        self,
        stream: Any,
        max_bytes: int,
        overflow_event: threading.Event,
        on_overflow: Any,
    ) -> None:
        self._stream = stream
        self._max_bytes = int(max_bytes)
        self._overflow_event = overflow_event
        self._on_overflow = on_overflow
        self._chunks: list[bytes] = []
        self._total_bytes: int = 0
        self.overflowed: bool = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float = 0.5) -> None:
        self._thread.join(timeout=timeout)

    def get_bytes(self) -> bytes:
        return b"".join(self._chunks)

    def _run(self) -> None:
        try:
            while True:
                chunk = self._stream.read(4096)
                if not chunk:
                    break
                remaining = self._max_bytes - self._total_bytes
                if len(chunk) > remaining:
                    if remaining > 0:
                        self._chunks.append(chunk[:remaining])
                        self._total_bytes += remaining
                    self.overflowed = True
                    self._overflow_event.set()
                    try:
                        self._on_overflow()
                    except Exception:
                        pass
                    break
                self._chunks.append(chunk)
                self._total_bytes += len(chunk)
        except Exception:
            pass
        finally:
            try:
                self._stream.close()
            except Exception:
                pass


class SandboxExecutor(ABC):
    """Giao diện trừu tượng chung cho mọi bộ thực thi mã an toàn (Subprocess / Docker)."""

    @abstractmethod
    def run_code(
        self,
        code: str,
        *,
        stdin: str = "",
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        allowed_imports: tuple[str, ...] = ("math",),
        allow_global: bool = False,
        allow_try_except: bool = False,
        forbid_neg_step_slice: bool = False,
        var_overrides: Optional[dict[str, Any]] = None,
        entry_function: str = "",
        call_args: Optional[list[Any]] = None,
        call_kwargs: Optional[dict[str, Any]] = None,
    ) -> SandboxRunResult:
        """Thực thi mã nguồn Python học sinh trong môi trường cô lập và trả về `SandboxRunResult`."""


class SubprocessSandbox(SandboxExecutor):
    """
    Bộ thực thi mã Python an toàn 4 lớp thuần thư viện chuẩn Python
    (AST Gate + runner_bootstrap + Win32 Job Object CREATE_SUSPENDED / Linux rlimit + Bounded Pipe Reader).
    """

    def __init__(
        self,
        ast_gate: Optional[SecurityASTGate] = None,
        *,
        memory_limit_mb: int = DEFAULT_MEMORY_LIMIT_MB,
        max_stdout_bytes: int = DEFAULT_MAX_STDOUT_BYTES,
        max_stderr_bytes: int = DEFAULT_MAX_STDERR_BYTES,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT_SANDBOXES,
        bootstrap_path: Optional[Path | str] = None,
    ) -> None:
        self.ast_gate = ast_gate or SecurityASTGate()
        self.memory_limit_mb = int(memory_limit_mb)
        self.max_stdout_bytes = int(max_stdout_bytes)
        self.max_stderr_bytes = int(max_stderr_bytes)
        self.max_concurrent = max(1, int(max_concurrent))
        self._concurrency_sem = threading.BoundedSemaphore(value=self.max_concurrent)
        self.bootstrap_path = (
            Path(bootstrap_path).resolve()
            if bootstrap_path is not None
            else _BOOTSTRAP_PATH
        )

    def run_code(
        self,
        code: str,
        *,
        stdin: str = "",
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        allowed_imports: tuple[str, ...] = ("math",),
        allow_global: bool = False,
        allow_try_except: bool = False,
        forbid_neg_step_slice: bool = False,
        var_overrides: Optional[dict[str, Any]] = None,
        entry_function: str = "",
        call_args: Optional[list[Any]] = None,
        call_kwargs: Optional[dict[str, Any]] = None,
    ) -> SandboxRunResult:
        started_at = time.perf_counter()

        # Lớp 1 & Lớp 2: Kiểm tra tĩnh bằng SecurityASTGate trước khi mở tiến trình con
        inspection = self.ast_gate.inspect(
            code,
            allowed_imports=allowed_imports,
            allow_global=allow_global,
            allow_try_except=allow_try_except,
        )
        if not inspection.ok:
            elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
            if inspection.error_type == "SYNTAX_ERROR":
                mapped_status = "SYNTAX_ERROR"
            elif inspection.error_type == "RESOURCE_BOMB" and any(
                v == "mult_resource_bomb" for v in inspection.violations
            ):
                mapped_status = "MEMORY_LIMIT_EXCEEDED"
            else:
                mapped_status = "SECURITY_VIOLATION"

            return SandboxRunResult(
                status=mapped_status,
                stdout="",
                stderr="",
                return_value=None,
                error_type=inspection.error_type,
                error_line=inspection.error_line,
                sanitized_error_msg=sanitize_error_message(inspection.error_msg),
                execution_time_ms=elapsed_ms,
                ast_features=inspection.features,
            )

        if entry_function:
            mode = "function_call"
        elif var_overrides:
            mode = "legacy_var_override"
        else:
            mode = "stdin_stdout"

        timeout_val = max(0.2, float(timeout_sec))
        nonce = secrets.token_hex(16)
        tmpdir = tempfile.mkdtemp(prefix="py10_sb_")
        spec_path = os.path.join(tmpdir, "spec.json")
        job_guard: Optional[_Win32JobGuard] = None
        proc: Optional[subprocess.Popen[bytes]] = None

        with self._concurrency_sem:
            try:
                spec_payload = {
                    "code": code,
                    "stdin": str(stdin or ""),
                    "mode": mode,
                    "entry_function": str(entry_function or ""),
                    "call_args": list(call_args or []),
                    "call_kwargs": dict(call_kwargs or {}),
                    "var_overrides": dict(var_overrides or {}),
                    "allowed_imports": list(allowed_imports or ()),
                    "forbid_neg_step_slice": bool(forbid_neg_step_slice),
                    "nonce": nonce,
                    "max_stdout_bytes": self.max_stdout_bytes,
                    "max_stderr_bytes": self.max_stderr_bytes,
                }
                with open(spec_path, "w", encoding="utf-8") as fh:
                    json.dump(spec_payload, fh, ensure_ascii=False)

                cmd = [
                    _resolve_sandbox_python_executable(),
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    str(self.bootstrap_path),
                    spec_path,
                ]
                env = _build_minimal_env(tmpdir)

                popen_kwargs: dict[str, Any] = {
                    "cwd": tmpdir,
                    "env": env,
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                }
                if os.name == "nt":
                    job_guard = _Win32JobGuard(
                        memory_limit_mb=self.memory_limit_mb,
                        cpu_time_limit_sec=timeout_val + 0.5,
                    )
                    if not job_guard.handle:
                        elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
                        return SandboxRunResult(
                            status="INFRA_ERROR",
                            stdout="",
                            stderr="",
                            return_value=None,
                            error_type="JobGuardError",
                            error_line=None,
                            sanitized_error_msg=(
                                "Không thể khởi tạo Win32 Job Object bảo vệ tiến trình con (fail-closed)."
                            ),
                            execution_time_ms=elapsed_ms,
                            ast_features=inspection.features,
                        )
                    popen_kwargs["creationflags"] = (
                        getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | _CREATE_SUSPENDED
                    )
                else:
                    popen_kwargs["preexec_fn"] = _make_posix_preexec_fn(
                        self.memory_limit_mb, timeout_val
                    )

                proc = subprocess.Popen(cmd, **popen_kwargs)
                if job_guard is not None:
                    assigned = job_guard.assign(proc)
                    if not assigned:
                        _kill_process_tree(proc, job_guard)
                        elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
                        return SandboxRunResult(
                            status="INFRA_ERROR",
                            stdout="",
                            stderr="",
                            return_value=None,
                            error_type="JobGuardError",
                            error_line=None,
                            sanitized_error_msg=(
                                "Không thể áp dụng giới hạn Job Object OS cho tiến trình con (fail-closed)."
                            ),
                            execution_time_ms=elapsed_ms,
                            ast_features=inspection.features,
                        )
                    if not _resume_suspended_win32_process(proc):
                        _kill_process_tree(proc, job_guard)
                        elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
                        return SandboxRunResult(
                            status="INFRA_ERROR",
                            stdout="",
                            stderr="",
                            return_value=None,
                            error_type="JobGuardError",
                            error_line=None,
                            sanitized_error_msg=(
                                "Không thể tiếp tục tiến trình con sau khi gắn Job Object (fail-closed)."
                            ),
                            execution_time_ms=elapsed_ms,
                            ast_features=inspection.features,
                        )

                overflow_event = threading.Event()
                kill_lock = threading.Lock()

                def _trigger_kill() -> None:
                    with kill_lock:
                        if proc is not None:
                            _kill_process_tree(proc, job_guard)

                # Trần raw pipe stdout đủ chứa gói JSON bọc <= 16 KB student stdout đã escape
                raw_stdout_cap = self.max_stdout_bytes * 4 + 16_384
                stdout_reader = _BoundedPipeReader(
                    proc.stdout, raw_stdout_cap, overflow_event, _trigger_kill
                )
                stderr_reader = _BoundedPipeReader(
                    proc.stderr, self.max_stderr_bytes, overflow_event, _trigger_kill
                )
                stdout_reader.start()
                stderr_reader.start()

                deadline = time.monotonic() + timeout_val
                timed_out = False
                startup_grace_granted = False
                while proc.poll() is None:
                    if overflow_event.is_set():
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if not startup_grace_granted and os.name == "nt":
                            cpu_used = _get_win32_process_cpu_sec(proc)
                            if cpu_used is not None and cpu_used < 0.15:
                                # Bù trễ khởi tạo CreateProcess / Defender scan khi tiến trình con chưa tiêu thụ CPU
                                startup_grace_granted = True
                                deadline = time.monotonic() + min(2.5, timeout_val)
                                continue
                        timed_out = True
                        _trigger_kill()
                        break
                    try:
                        proc.wait(timeout=min(0.05, remaining))
                    except subprocess.TimeoutExpired:
                        continue

                stdout_reader.join(timeout=0.5)
                stderr_reader.join(timeout=0.5)
                elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 3)

                raw_stdout_text = stdout_reader.get_bytes().decode("utf-8", errors="replace")
                raw_stderr_text = stderr_reader.get_bytes().decode("utf-8", errors="replace")

                if overflow_event.is_set():
                    return SandboxRunResult(
                        status="OUTPUT_LIMIT_EXCEEDED",
                        stdout="",
                        stderr=sanitize_error_message(raw_stderr_text, extra_paths=(tmpdir,)),
                        return_value=None,
                        error_type="OutputLimitExceeded",
                        error_line=None,
                        sanitized_error_msg=(
                            f"Đầu ra vượt quá giới hạn cho phép ({self.max_stdout_bytes} bytes stdout / "
                            f"{self.max_stderr_bytes} bytes stderr)."
                        ),
                        execution_time_ms=elapsed_ms,
                        ast_features=inspection.features,
                    )

                if timed_out or (proc.returncode in _WINDOWS_JOB_TIME_CODES):
                    return SandboxRunResult(
                        status="TIME_LIMIT_EXCEEDED",
                        stdout="",
                        stderr="",
                        return_value=None,
                        error_type="TimeoutError",
                        error_line=None,
                        sanitized_error_msg=(
                            f"Chương trình vượt quá giới hạn thời gian {timeout_val:.1f} giây "
                            "(hãy kiểm tra điều kiện dừng của vòng lặp)."
                        ),
                        execution_time_ms=elapsed_ms,
                        ast_features=inspection.features,
                    )

                # Phân tích gói JSON đánh dấu bằng nonce 128-bit
                start_marker = f"<<<PY10_RES_{nonce}>>>"
                end_marker = f"<<<END_{nonce}>>>"
                start_idx = raw_stdout_text.rfind(start_marker)
                end_idx = (
                    raw_stdout_text.find(end_marker, start_idx + len(start_marker))
                    if start_idx != -1
                    else -1
                )

                if start_idx != -1 and end_idx != -1:
                    json_blob = raw_stdout_text[start_idx + len(start_marker) : end_idx]
                    try:
                        runner_data = json.loads(json_blob)
                    except json.JSONDecodeError:
                        runner_data = None

                    if isinstance(runner_data, dict):
                        student_out = str(runner_data.get("stdout", ""))
                        if len(student_out.encode("utf-8")) > self.max_stdout_bytes:
                            student_out = (
                                student_out.encode("utf-8")[: self.max_stdout_bytes]
                                .decode("utf-8", errors="ignore")
                            )
                        student_err = sanitize_error_message(
                            str(runner_data.get("stderr", "")), extra_paths=(tmpdir,)
                        )
                        err_msg = sanitize_error_message(
                            str(runner_data.get("error_msg", "")), extra_paths=(tmpdir,)
                        )
                        return SandboxRunResult(
                            status=str(runner_data.get("status", "RUNTIME_ERROR")),
                            stdout=student_out,
                            stderr=student_err,
                            return_value=runner_data.get("return_value"),
                            error_type=str(runner_data.get("error_type", "")),
                            error_line=runner_data.get("error_line"),
                            sanitized_error_msg=err_msg,
                            execution_time_ms=float(
                                runner_data.get("execution_time_ms", elapsed_ms)
                            ),
                            ast_features=inspection.features,
                        )

                # Tiến trình con dừng bất thường không kịp ghi gói nonce (thường do OOM ở mức OS)
                exit_code = proc.returncode
                is_oom = (
                    (exit_code in _WINDOWS_OOM_CODES)
                    or (os.name != "nt" and exit_code in (-9, 137))
                    or ("MemoryError" in raw_stderr_text)
                    or ("MemoryError" in raw_stdout_text)
                )
                if is_oom:
                    return SandboxRunResult(
                        status="MEMORY_LIMIT_EXCEEDED",
                        stdout="",
                        stderr=sanitize_error_message(raw_stderr_text, extra_paths=(tmpdir,)),
                        return_value=None,
                        error_type="MemoryError",
                        error_line=None,
                        sanitized_error_msg=(
                            f"Chương trình vượt quá giới hạn bộ nhớ {self.memory_limit_mb} MB."
                        ),
                        execution_time_ms=elapsed_ms,
                        ast_features=inspection.features,
                    )

                sanitized_err = sanitize_error_message(
                    raw_stderr_text or f"Tiến trình thực thi kết thúc bất thường (mã thoát {exit_code}).",
                    extra_paths=(tmpdir,),
                )
                return SandboxRunResult(
                    status="RUNTIME_ERROR",
                    stdout="",
                    stderr=sanitized_err,
                    return_value=None,
                    error_type="RuntimeError",
                    error_line=None,
                    sanitized_error_msg=sanitized_err,
                    execution_time_ms=elapsed_ms,
                    ast_features=inspection.features,
                )

            finally:
                if proc is not None and proc.poll() is None:
                    _kill_process_tree(proc, job_guard)
                if job_guard is not None:
                    job_guard.close()
                _safe_rmtree(tmpdir)


    def run_batch(
        self,
        code: str,
        batch_cases: Sequence[Mapping[str, Any]],
        *,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        allowed_imports: tuple[str, ...] = ("math",),
        allow_global: bool = False,
        allow_try_except: bool = False,
        forbid_neg_step_slice: bool = False,
    ) -> Optional[list[SandboxRunResult]]:
        """
        Thực thi một lô test-case của cùng 1 bài nộp trong ĐÚNG 1 tiến trình con cô lập 4 lớp.
        Trả về danh sách `SandboxRunResult` khớp 1-1 với `batch_cases`; trả về `None` nếu tiến trình con
        bị dừng cưỡng bức bởi timeout / OOM / tràn pipe để `AutoGrader` fallback chạy lẻ từng test.
        """
        if not batch_cases:
            return []
        inspection = self.ast_gate.inspect(
            code,
            allowed_imports=allowed_imports,
            allow_global=allow_global,
            allow_try_except=allow_try_except,
        )
        if not inspection.ok:
            return None

        timeout_val = max(0.4, float(timeout_sec))
        nonce = secrets.token_hex(16)
        tmpdir = tempfile.mkdtemp(prefix="py10_sb_")
        spec_path = os.path.join(tmpdir, "spec.json")
        job_guard: Optional[_Win32JobGuard] = None
        proc: Optional[subprocess.Popen[bytes]] = None

        with self._concurrency_sem:
            try:
                spec_payload = {
                    "code": code,
                    "batch_cases": [dict(c) for c in batch_cases],
                    "allowed_imports": list(allowed_imports or ()),
                    "forbid_neg_step_slice": bool(forbid_neg_step_slice),
                    "nonce": nonce,
                    "max_stdout_bytes": self.max_stdout_bytes,
                    "max_stderr_bytes": self.max_stderr_bytes,
                }
                with open(spec_path, "w", encoding="utf-8") as fh:
                    json.dump(spec_payload, fh, ensure_ascii=False)

                cmd = [
                    _resolve_sandbox_python_executable(),
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    str(self.bootstrap_path),
                    spec_path,
                ]
                env = _build_minimal_env(tmpdir)
                popen_kwargs: dict[str, Any] = {
                    "cwd": tmpdir,
                    "env": env,
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                }
                if os.name == "nt":
                    job_guard = _Win32JobGuard(
                        memory_limit_mb=self.memory_limit_mb,
                        cpu_time_limit_sec=timeout_val + 0.5,
                    )
                    if not job_guard.handle:
                        return None
                    popen_kwargs["creationflags"] = (
                        getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | _CREATE_SUSPENDED
                    )
                else:
                    popen_kwargs["preexec_fn"] = _make_posix_preexec_fn(
                        self.memory_limit_mb, timeout_val
                    )

                proc = subprocess.Popen(cmd, **popen_kwargs)
                if job_guard is not None:
                    if not job_guard.assign(proc) or not _resume_suspended_win32_process(proc):
                        _kill_process_tree(proc, job_guard)
                        return None

                overflow_event = threading.Event()
                kill_lock = threading.Lock()

                def _trigger_kill() -> None:
                    with kill_lock:
                        if proc is not None:
                            _kill_process_tree(proc, job_guard)

                raw_stdout_cap = max(
                    self.max_stdout_bytes * 4 * len(batch_cases) + 32_768,
                    131_072,
                )
                stdout_reader = _BoundedPipeReader(
                    proc.stdout, raw_stdout_cap, overflow_event, _trigger_kill
                )
                stderr_reader = _BoundedPipeReader(
                    proc.stderr, self.max_stderr_bytes * max(2, len(batch_cases)), overflow_event, _trigger_kill
                )
                stdout_reader.start()
                stderr_reader.start()

                deadline = time.monotonic() + timeout_val
                timed_out = False
                startup_grace_granted = False
                while proc.poll() is None:
                    if overflow_event.is_set():
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if not startup_grace_granted and os.name == "nt":
                            cpu_used = _get_win32_process_cpu_sec(proc)
                            if cpu_used is not None and cpu_used < 0.15:
                                # Bù trễ khởi tạo CreateProcess / Defender scan khi tiến trình con chưa tiêu thụ CPU
                                startup_grace_granted = True
                                deadline = time.monotonic() + min(2.5, timeout_val)
                                continue
                        timed_out = True
                        _trigger_kill()
                        break
                    try:
                        proc.wait(timeout=min(0.05, remaining))
                    except subprocess.TimeoutExpired:
                        continue

                stdout_reader.join(timeout=0.5)
                stderr_reader.join(timeout=0.5)
                if overflow_event.is_set() or timed_out or (proc.returncode in _WINDOWS_JOB_TIME_CODES):
                    return None

                raw_stdout_text = stdout_reader.get_bytes().decode("utf-8", errors="replace")
                start_marker = f"<<<PY10_RES_{nonce}>>>"
                end_marker = f"<<<END_{nonce}>>>"
                start_idx = raw_stdout_text.rfind(start_marker)
                end_idx = (
                    raw_stdout_text.find(end_marker, start_idx + len(start_marker))
                    if start_idx != -1
                    else -1
                )
                if start_idx == -1 or end_idx == -1:
                    return None
                try:
                    runner_data = json.loads(
                        raw_stdout_text[start_idx + len(start_marker) : end_idx]
                    )
                except json.JSONDecodeError:
                    return None
                if not isinstance(runner_data, dict):
                    return None
                raw_list = runner_data.get("batch_results")
                if not isinstance(raw_list, list) or len(raw_list) != len(batch_cases):
                    return None

                out_results: list[SandboxRunResult] = []
                for item in raw_list:
                    student_out = str(item.get("stdout", ""))
                    if len(student_out.encode("utf-8")) > self.max_stdout_bytes:
                        student_out = (
                            student_out.encode("utf-8")[: self.max_stdout_bytes]
                            .decode("utf-8", errors="ignore")
                        )
                    out_results.append(
                        SandboxRunResult(
                            status=str(item.get("status", "RUNTIME_ERROR")),
                            stdout=student_out,
                            stderr=sanitize_error_message(
                                str(item.get("stderr", "")), extra_paths=(tmpdir,)
                            ),
                            return_value=item.get("return_value"),
                            error_type=str(item.get("error_type", "")),
                            error_line=item.get("error_line"),
                            sanitized_error_msg=sanitize_error_message(
                                str(item.get("error_msg", "")), extra_paths=(tmpdir,)
                            ),
                            execution_time_ms=float(item.get("execution_time_ms", 0.0)),
                            ast_features=inspection.features,
                        )
                    )
                return out_results
            finally:
                if proc is not None and proc.poll() is None:
                    _kill_process_tree(proc, job_guard)
                if job_guard is not None:
                    job_guard.close()
                _safe_rmtree(tmpdir)


class DockerSandbox(SandboxExecutor):
    """
    Giao diện mở rộng cho triển khai cổng Internet công khai theo Mục 5.1-A2 & ĐỀ CƯƠNG §5.2.1.

    Lệnh chuẩn container không mạng, chỉ đọc, giới hạn RAM/CPU/PID và người dùng không đặc quyền:
        docker run --rm --network=none --read-only --memory=128m --cpus=0.5 --pids-limit=32 --user=65534 <image>
    """

    DEFAULT_DOCKER_FLAGS: tuple[str, ...] = (
        "--rm",
        "--network=none",
        "--read-only",
        "--memory=128m",
        "--cpus=0.5",
        "--pids-limit=32",
        "--user=65534",
    )

    def __init__(
        self,
        image: str = "python:3.12-slim",
        ast_gate: Optional[SecurityASTGate] = None,
    ) -> None:
        self.image = str(image)
        self.ast_gate = ast_gate or SecurityASTGate()

    def build_docker_command(self, spec_host_dir: str) -> list[str]:
        """Xây dựng dòng lệnh Docker CLI cô lập chuẩn để kiểm định cấu hình triển khai."""
        return [
            "docker",
            "run",
            *self.DEFAULT_DOCKER_FLAGS,
            "-v",
            f"{spec_host_dir}:/sandbox:ro",
            "-w",
            "/sandbox",
            self.image,
            "python",
            "-I",
            "-B",
            "-X",
            "utf8",
            "/sandbox/runner_bootstrap.py",
            "/sandbox/spec.json",
        ]

    def run_code(
        self,
        code: str,
        *,
        stdin: str = "",
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        allowed_imports: tuple[str, ...] = ("math",),
        allow_global: bool = False,
        allow_try_except: bool = False,
        forbid_neg_step_slice: bool = False,
        var_overrides: Optional[dict[str, Any]] = None,
        entry_function: str = "",
        call_args: Optional[list[Any]] = None,
        call_kwargs: Optional[dict[str, Any]] = None,
    ) -> SandboxRunResult:
        raise NotImplementedError(
            "DockerSandbox là giao diện mở rộng tùy chọn cho triển khai cổng Internet công khai "
            f"(cờ chuẩn: {' '.join(self.DEFAULT_DOCKER_FLAGS)}). "
            "Sử dụng SubprocessSandbox cho vận hành cục bộ / lớp học THPT không cần Docker."
        )


__all__ = [
    "DEFAULT_MAX_STDERR_BYTES",
    "DEFAULT_MAX_STDOUT_BYTES",
    "DEFAULT_MEMORY_LIMIT_MB",
    "DEFAULT_TIMEOUT_SEC",
    "DockerSandbox",
    "SandboxExecutor",
    "SandboxRunResult",
    "SubprocessSandbox",
    "sanitize_error_message",
]

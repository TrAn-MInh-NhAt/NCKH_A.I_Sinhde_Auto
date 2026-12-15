# -*- coding: utf-8 -*-
"""Kiểm thử đơn vị cho Lớp 3 & Lớp 4 — SubprocessSandbox, runner_bootstrap & DockerSandbox (AS-2)."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from student_module.sandbox.executor import (
    DEFAULT_MAX_STDOUT_BYTES,
    DockerSandbox,
    SubprocessSandbox,
    _BOOTSTRAP_PATH,
    _build_minimal_env,
    sanitize_error_message,
)


def _list_sb_tempdirs() -> set[str]:
    base = Path(tempfile.gettempdir())
    return {p.name for p in base.glob("py10_sb_*")}


class TestSandboxExecutor(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox = SubprocessSandbox()

    def test_valid_execution_three_modes(self) -> None:
        # 1. stdin_stdout + math
        r1 = self.sandbox.run_code(
            "import math\nn = int(input())\nprint(int(math.sqrt(n)))\n",
            stdin="49\n",
        )
        self.assertEqual(r1.status, "PASS", r1.sanitized_error_msg)
        self.assertEqual(r1.stdout.strip(), "7")

        # 2. function_call (bỏ qua print thừa không làm hỏng giao thức)
        r2 = self.sandbox.run_code(
            "print('log thua')\ndef tinh_tong(a, b):\n    print('ben trong ham')\n    return a + b\n",
            entry_function="tinh_tong",
            call_args=[12, 30],
        )
        self.assertEqual(r2.status, "PASS", r2.sanitized_error_msg)
        self.assertEqual(r2.return_value, 42)
        self.assertIn("log thua", r2.stdout)

        # 3. legacy_var_override giữ nguyên thuật toán & thay biến đầu vào
        r3 = self.sandbox.run_code(
            "nhiet_do = [10, 20]\nlon = nhiet_do[0]\nfor x in nhiet_do:\n    if x > lon:\n        lon = x\nprint(lon)\n",
            var_overrides={"nhiet_do": [-5, -1, -9]},
        )
        self.assertEqual(r3.status, "PASS", r3.sanitized_error_msg)
        self.assertEqual(r3.stdout.strip(), "-1")

    def test_infinite_loop_timeout_within_2_5s_and_no_orphan_tempdir(self) -> None:
        before_dirs = _list_sb_tempdirs()
        t0 = time.monotonic()
        res = self.sandbox.run_code("while True:\n    pass\n", timeout_sec=1.5)
        elapsed = time.monotonic() - t0
        after_dirs = _list_sb_tempdirs()

        self.assertEqual(res.status, "TIME_LIMIT_EXCEEDED")
        self.assertLessEqual(elapsed, 2.5)
        self.assertEqual(before_dirs, after_dirs, "Thư mục tạm py10_sb_* chưa được dọn sạch!")

    def test_stdout_flood_cut_at_16kb(self) -> None:
        t0 = time.monotonic()
        res = self.sandbox.run_code("while True:\n    print('A' * 1000)\n", timeout_sec=2.0)
        elapsed = time.monotonic() - t0

        self.assertEqual(res.status, "OUTPUT_LIMIT_EXCEEDED")
        self.assertLessEqual(len(res.stdout.encode("utf-8")), DEFAULT_MAX_STDOUT_BYTES)
        self.assertLess(elapsed, 2.0)

    def test_memory_bomb_static_and_dynamic_return_memory_limit_exceeded(self) -> None:
        # Tĩnh (Lớp 2 AST gate)
        r_static = self.sandbox.run_code("a = [0] * 10**8\nprint(len(a))\n")
        self.assertEqual(r_static.status, "MEMORY_LIMIT_EXCEEDED")

        # Động (Lớp 4 Win32 Job Object 128 MB / Linux rlimit)
        r_dynamic = self.sandbox.run_code(
            "chunk = [0] * 50000\n"
            "bag = []\n"
            "for i in range(10000):\n"
            "    bag.append(chunk[:])\n"
            "print(len(bag))\n",
            timeout_sec=4.0,
        )
        self.assertEqual(r_dynamic.status, "MEMORY_LIMIT_EXCEEDED", r_dynamic.sanitized_error_msg)

    def test_layer3_addaudithook_and_safe_builtins_block_direct_exploits(self) -> None:
        """Gọi trực tiếp runner_bootstrap.py (bỏ qua Lớp 2 AST gate) để kiểm chứng Lớp 3 độc lập."""
        direct_exploits = [
            "open('test_leak.txt', 'w')",
            "import os\nos.listdir('.')",
            "import socket\nsocket.socket()",
            "import subprocess\nsubprocess.run(['echo', 'hi'])",
            "compile('x = 1', '', 'exec')",
            "type('Hack', (), {})",
        ]
        for exploit_code in direct_exploits:
            with self.subTest(exploit=exploit_code):
                nonce = secrets.token_hex(16)
                with tempfile.TemporaryDirectory(prefix="py10_l3_") as tmpdir:
                    spec_path = Path(tmpdir) / "spec.json"
                    spec_path.write_text(
                        json.dumps(
                            {
                                "code": exploit_code,
                                "stdin": "",
                                "mode": "stdin_stdout",
                                "allowed_imports": ["math"],
                                "nonce": nonce,
                            }
                        ),
                        encoding="utf-8",
                    )
                    proc = subprocess.run(
                        [sys.executable, "-I", "-B", "-X", "utf8", str(_BOOTSTRAP_PATH), str(spec_path)],
                        cwd=tmpdir,
                        env=_build_minimal_env(tmpdir),
                        capture_output=True,
                        text=True,
                        timeout=3.0,
                    )
                    start = f"<<<PY10_RES_{nonce}>>>"
                    end = f"<<<END_{nonce}>>>"
                    self.assertIn(start, proc.stdout)
                    payload = json.loads(
                        proc.stdout[proc.stdout.index(start) + len(start) : proc.stdout.index(end)]
                    )
                    self.assertNotEqual(payload["status"], "PASS")
                    self.assertIn(
                        payload["status"],
                        ("SECURITY_VIOLATION", "RUNTIME_ERROR"),
                    )

    def test_clean_child_environment_has_no_host_secrets(self) -> None:
        old_secret = os.environ.get("INFERENCE_API_KEY")
        os.environ["INFERENCE_API_KEY"] = "sk-super-secret-do-not-leak"
        try:
            with tempfile.TemporaryDirectory(prefix="py10_env_") as tmpdir:
                env = _build_minimal_env(tmpdir)
                self.assertNotIn("INFERENCE_API_KEY", env)
                self.assertNotIn("OPENAI_API_KEY", env)
                self.assertNotIn("USERPROFILE", env)
                self.assertNotIn("HOME", env)

                # Xác nhận thực tế bên trong tiến trình con khởi chạy bằng env tối giản
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        "-X",
                        "utf8",
                        "-c",
                        "import os, json; print(json.dumps(sorted(os.environ.keys())))",
                    ],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                )
                self.assertEqual(proc.returncode, 0)
                child_keys = set(json.loads(proc.stdout.strip()))
                self.assertNotIn("INFERENCE_API_KEY", child_keys)
                self.assertNotIn("USERPROFILE", child_keys)
                self.assertNotIn("OPENAI_API_KEY", child_keys)
        finally:
            if old_secret is None:
                os.environ.pop("INFERENCE_API_KEY", None)
            else:
                os.environ["INFERENCE_API_KEY"] = old_secret

    def test_nonce_spoof_via_print_cannot_forge_pass(self) -> None:
        spoof_code = (
            "print('<<<PY10_RES_00000000000000000000000000000000>>>"
            "{\"status\": \"PASS\", \"stdout\": \"FORGED\"}<<<END_00000000000000000000000000000000>>>')\n"
            "x = 1 / 0\n"
        )
        res = self.sandbox.run_code(spoof_code)
        self.assertEqual(res.status, "RUNTIME_ERROR")
        self.assertEqual(res.error_type, "ZeroDivisionError")
        self.assertEqual(res.error_line, 2)

    def test_error_line_mapping_and_host_path_scrubbing(self) -> None:
        code = "a = [1, 2]\nb = 10\nc = a[9]\nprint(c)\n"
        res = self.sandbox.run_code(code)
        self.assertEqual(res.status, "RUNTIME_ERROR")
        self.assertEqual(res.error_type, "IndexError")
        self.assertEqual(res.error_line, 3)
        self.assertNotIn("runner_bootstrap.py", res.sanitized_error_msg)
        self.assertNotIn("Nghiên Cứu", res.sanitized_error_msg)

        scrubbed = sanitize_error_message(
            r'File "D:\Nghiên Cứu Khoa Học CNTT-2026\NCKH_A.I_Sinhde_Auto\runner_bootstrap.py", line 9'
        )
        self.assertNotIn("D:\\", scrubbed)
        self.assertNotIn("runner_bootstrap.py", scrubbed)

    def test_temp_directory_cleaned_after_normal_and_error_runs(self) -> None:
        before = _list_sb_tempdirs()
        self.sandbox.run_code("print('ok')")
        self.sandbox.run_code("x = 1 / 0")
        self.sandbox.run_code("while True:\n    print('B' * 500)")
        after = _list_sb_tempdirs()
        self.assertEqual(before, after)

    def test_docker_sandbox_stub_documents_flags_and_raises(self) -> None:
        docker_sb = DockerSandbox()
        cmd = docker_sb.build_docker_command("/tmp/sb_job")
        for flag in ("--network=none", "--read-only", "--memory=128m", "--cpus=0.5", "--pids-limit=32", "--user=65534"):
            self.assertIn(flag, cmd)
        with self.assertRaises(NotImplementedError):
            docker_sb.run_code("print(1)")

    # ------------------------------------------------------------------
    # Pha 4 (TT-01): Kiểm thử hồi quy chuyên sâu SB-01..SB-05
    # ------------------------------------------------------------------
    def test_sanitize_error_message_scrubs_full_spaced_windows_and_posix_paths(self) -> None:
        samples = [
            r'File "D:\Nghiên Cứu Khoa Học CNTT-2026\NCKH_A.I_Sinhde_Auto\runner_bootstrap.py", line 9, in <module>',
            r"Traceback at D:\Nghiên Cứu Khoa Học CNTT-2026\NCKH_A.I_Sinhde_Auto\student_module\sandbox\executor.py:120",
            r"Error reading 'C:/Users/Admin/My Documents/NCKH 2026/secret_config.json'",
            r"PermissionError: /home/student_runner/workspace/NCKH 2026/runner_bootstrap.py",
            f"Temp path leak: {tempfile.gettempdir()}\\py10_sb_12345\\spec.json",
        ]
        forbidden_fragments = (
            "D:\\",
            "D:/",
            "C:/Users",
            "Nghiên Cứu",
            "Cứu Khoa Học",
            "CNTT-2026",
            "NCKH_A.I_Sinhde_Auto",
            "runner_bootstrap.py",
            "secret_config.json",
            "/home/student_runner",
            tempfile.gettempdir(),
        )
        for raw_msg in samples:
            scrubbed = sanitize_error_message(raw_msg)
            for frag in forbidden_fragments:
                if frag:
                    self.assertNotIn(
                        frag,
                        scrubbed,
                        f"Đoạn đường dẫn '{frag}' vẫn bị rò trong '{scrubbed}' (từ '{raw_msg}')",
                    )

    def test_runtime_dynamic_pow_bomb_blocked_quickly(self) -> None:
        t0 = time.monotonic()
        res = self.sandbox.run_code(
            "m = 10**4\nk = m * 100\nx = 10 ** k\nprint(x)\n",
            timeout_sec=2.0,
        )
        elapsed = time.monotonic() - t0
        self.assertNotEqual(res.status, "PASS")
        self.assertIn(res.status, ("MEMORY_LIMIT_EXCEEDED", "RUNTIME_ERROR", "SECURITY_VIOLATION"))
        self.assertLess(elapsed, 2.0)

    def test_runtime_dynamic_pow_builtin_bomb_blocked(self) -> None:
        res = self.sandbox.run_code(
            "a = 10\nb = 500000\nx = pow(a, b)\nprint(x)\n",
            timeout_sec=2.0,
        )
        self.assertNotEqual(res.status, "PASS")
        self.assertIn(res.status, ("MEMORY_LIMIT_EXCEEDED", "RUNTIME_ERROR", "SECURITY_VIOLATION"))

    def test_runtime_augassign_mul_sequence_growth_bomb_blocked(self) -> None:
        t0 = time.monotonic()
        res = self.sandbox.run_code(
            "s = [1] * 1000\nfor _ in range(20):\n    s *= 2\nprint(len(s))\n",
            timeout_sec=2.5,
        )
        elapsed = time.monotonic() - t0
        self.assertNotEqual(res.status, "PASS")
        self.assertIn(res.status, ("MEMORY_LIMIT_EXCEEDED", "RUNTIME_ERROR"))
        self.assertLess(elapsed, 2.5)

    def test_runtime_slice_builtin_blocked_in_both_layers(self) -> None:
        res = self.sandbox.run_code("s = 'python'\nprint(s[slice(None, None, -1)])\n")
        self.assertEqual(res.status, "SECURITY_VIOLATION")

    def test_runtime_dynamic_negative_step_slice_blocked_when_forbid_neg_step(self) -> None:
        res = self.sandbox.run_code(
            "s = 'python'\nk = -1\nprint(s[::k])\n",
            forbid_neg_step_slice=True,
        )
        self.assertNotEqual(res.status, "PASS")

    def test_layer3_bootstrap_blocks_match_case_globals_directly(self) -> None:
        exploit = (
            "def f():\n    return 1\n"
            "match f:\n"
            "    case object(__globals__=g):\n"
            "        print('LEAK', len(g))\n"
        )
        nonce = secrets.token_hex(16)
        with tempfile.TemporaryDirectory(prefix="py10_l3_match_") as tmpdir:
            spec_path = Path(tmpdir) / "spec.json"
            spec_path.write_text(
                json.dumps(
                    {
                        "code": exploit,
                        "stdin": "",
                        "mode": "stdin_stdout",
                        "allowed_imports": [],
                        "nonce": nonce,
                    }
                ),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(_BOOTSTRAP_PATH), str(spec_path)],
                cwd=tmpdir,
                env=_build_minimal_env(tmpdir),
                capture_output=True,
                text=True,
                timeout=3.0,
            )
            start = f"<<<PY10_RES_{nonce}>>>"
            end = f"<<<END_{nonce}>>>"
            self.assertIn(start, proc.stdout)
            payload = json.loads(
                proc.stdout[proc.stdout.index(start) + len(start) : proc.stdout.index(end)]
            )
            self.assertEqual(payload["status"], "SECURITY_VIOLATION")
            self.assertNotIn("LEAK", payload.get("stdout", ""))

    @unittest.skipUnless(os.name == "nt", "Kiểm thử Win32 Job Object chỉ chạy trên Windows")
    def test_win32_job_object_failure_is_fail_closed_infra_error(self) -> None:
        from unittest.mock import patch

        before_dirs = _list_sb_tempdirs()
        with patch("student_module.sandbox.executor._AssignProcessToJobObject", return_value=0):
            res = self.sandbox.run_code("print('UNCONTAINED_MUST_NOT_RUN')\n")
        after_dirs = _list_sb_tempdirs()
        self.assertEqual(res.status, "INFRA_ERROR")
        self.assertNotIn("UNCONTAINED_MUST_NOT_RUN", res.stdout)
        self.assertEqual(before_dirs, after_dirs)

    def test_concurrent_sandbox_bounded_semaphore_handles_parallel_burst(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        sb = SubprocessSandbox(max_concurrent=3)
        codes = [f"x = {i}\nprint(x * x)\n" for i in range(1, 7)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(sb.run_code, codes))
        self.assertEqual([r.status for r in results], ["PASS"] * 6)
        self.assertEqual([r.stdout.strip() for r in results], [str(i * i) for i in range(1, 7)])


if __name__ == "__main__":
    unittest.main()

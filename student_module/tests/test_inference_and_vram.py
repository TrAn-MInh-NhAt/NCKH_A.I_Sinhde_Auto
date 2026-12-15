# -*- coding: utf-8 -*-
"""
Bộ kiểm thử tự động `AS-5` (`test_inference_and_vram.py`):
- Kiểm thử `VRAMCoordinator`: tuần tự hóa 2 luồng trong cùng tiến trình, tuần tự hóa
  liên tiến trình (cross-process) qua `msvcrt.locking` / `fcntl.flock`, và tự động hạ cấp
  khi gặp `VRAMLockTimeoutError`.
- Kiểm thử `OllamaLocalAdapter`: xác nhận payload gửi `/api/chat` có `num_ctx=2048`,
  `num_predict=120/180`, `temperature=0.20`, ngân sách prompt `<= 900` tokens, `unload_model()`,
  và tự động fallback sang `DeterministicTemplateAdapter` khi timeout VRAM hoặc lỗi mạng.
- Kiểm thử `PayloadRedactor` & `PrivacyRedactedAPIAdapter`:
  * Ném `PermissionError` trong `classroom_pilot`, khi `allow_external_api_fallback=False`,
    hoặc trên câu hỏi Vault A (`SUMMATIVE`).
  * Tẩy 100% PII Việt Nam (email, SĐT VN, mã số HS/CCCD 8–12 số, URL, IP, họ tên, lớp 10, trường THPT).
  * Không có trường nào của `SecretEnvelope` trong payload gửi đi.
  * Ghi `redaction_audit.jsonl` chỉ gồm SHA-256 & số liệu (0 PII thô).
  * Tự động hạ cấp êm sang `DeterministicTemplateAdapter` khi gặp HTTP 429 / lỗi mạng.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import requests
except ImportError:
    from student_module.inference.adapter import requests  # type: ignore[no-redef]

from student_module.config import StudentModuleConfig
from student_module.data_access.sgk_store import SGKStore
from student_module.inference.adapter import (
    MAX_PROMPT_TOKENS,
    DeterministicTemplateAdapter,
    OllamaLocalAdapter,
    PrivacyRedactedAPIAdapter,
    build_socratic_messages,
    create_inference_adapter,
)
from student_module.inference.redactor import PayloadRedactor, scrub_vietnamese_pii
from student_module.inference.vram_lock import VRAMCoordinator, VRAMLockTimeoutError
from student_module.schemas.models import (
    SECRET_FIELD_NAMES,
    DeterministicErrorDiagnosisPacket,
    PublicItemDTO,
    TestCase,
    VisibleTestDiff,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GLOSSARY_PATH = REPO_ROOT / "data" / "grounded_glossary.json"
CHROMA_SQLITE_PATH = REPO_ROOT / "data" / "chroma_db_v2" / "chroma.sqlite3"


def _make_practice_item(
    usage_scope: str = "PRACTICE",
    loai_cau_hoi: str = "ESSAY_CODE",
    bai_hoc: str = "Bài 22",
) -> PublicItemDTO:
    return PublicItemDTO(
        content_uid="Q_test_inf_001",
        item_id="P_INF_001",
        blueprint_id="EC_LIST_SUM_POS",
        bai_hoc=bai_hoc,
        muc_do="VD",
        loai_cau_hoi=loai_cau_hoi,
        chi_bao_NLc=("CC4", "CS2"),
        usage_scope=usage_scope,
        stem="Viết chương trình tính tổng các số dương trong danh sách a.",
        visible_tests=(
            TestCase(name="vis_1", is_hidden=False, stdin="1 -2 3", expected_stdout="4"),
        ),
        grading_mode="stdin_stdout",
        glossary_terms=("Danh sách (list)", "Câu lệnh lặp for"),
    )


def _make_diagnosis(
    status: str = "RUNTIME_ERROR",
    error_type: str | None = "IndexError",
    error_line: int | None = 4,
) -> DeterministicErrorDiagnosisPacket:
    return DeterministicErrorDiagnosisPacket(
        status=status,
        passed_visible=0,
        total_visible=1,
        passed_hidden=0,
        total_hidden=3,
        raw_score=0.0,
        error_type=error_type,
        error_line=error_line,
        sanitized_error_msg="list index out of range",
        visible_diffs=(
            VisibleTestDiff(
                test_name="vis_1",
                passed=False,
                input_summary="1 -2 3",
                expected_output="4",
                actual_output="",
                status="RUNTIME_ERROR",
            ),
        ),
    )


class TestVRAMCoordinator(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_two_threads_serialized_cleanly(self) -> None:
        """2 luồng đồng thời qua cùng VRAMCoordinator phải chạy tuần tự (không chồng lấn)."""
        lock_file = self.tmp / ".gpu_vram.lock"
        injected = threading.Lock()
        coord = VRAMCoordinator(
            injected_lock=injected,
            lock_file_path=lock_file,
            acquire_timeout_sec=5.0,
            poll_interval_sec=0.01,
        )

        intervals: list[tuple[str, float, float]] = []
        wait_times: list[float] = []
        errors: list[Exception] = []

        def worker(name: str) -> None:
            try:
                with coord.acquire() as wait_ms:
                    wait_times.append(wait_ms)
                    t_start = time.monotonic()
                    time.sleep(0.12)
                    t_end = time.monotonic()
                    intervals.append((name, t_start, t_end))
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=("T1",))
        t2 = threading.Thread(target=worker, args=("T2",))
        t1.start()
        time.sleep(0.02)
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(intervals), 2)
        # Khoảng thời gian của luồng sau phải bắt đầu sau khi luồng trước kết thúc
        intervals.sort(key=lambda x: x[1])
        self.assertGreaterEqual(intervals[1][1], intervals[0][2] - 0.005)
        self.assertGreater(max(wait_times), 20.0)

    def test_cross_process_file_lock_serialization_and_timeout(self) -> None:
        """Khóa tệp liên tiến trình phải chặn tiến trình thứ 2 và ném VRAMLockTimeoutError khi quá hạn."""
        lock_file = self.tmp / ".cross_proc.lock"
        ready_file = self.tmp / "ready.flag"

        # Tiến trình con giữ khóa tệp trong 0.55 giây
        child_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
            "from student_module.inference.vram_lock import VRAMCoordinator\n"
            f"coord = VRAMCoordinator(lock_file_path=Path({str(lock_file)!r}), acquire_timeout_sec=5.0)\n"
            "with coord.acquire():\n"
            f"    Path({str(ready_file)!r}).write_text('locked', encoding='utf-8')\n"
            "    time.sleep(0.55)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            # Chờ tiến trình con đã giành được khóa tệp
            deadline = time.monotonic() + 5.0
            while not ready_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(ready_file.exists(), "Tiến trình con không khởi động kịp.")

            # Timeout ngắn 0.12s phải ném VRAMLockTimeoutError
            short_coord = VRAMCoordinator(
                lock_file_path=lock_file,
                acquire_timeout_sec=0.12,
                poll_interval_sec=0.02,
            )
            with self.assertRaises(VRAMLockTimeoutError):
                with short_coord.acquire():
                    pass

            # Timeout dài 3.0s phải đợi tiến trình con nhả khóa rồi thành công
            long_coord = VRAMCoordinator(
                lock_file_path=lock_file,
                acquire_timeout_sec=3.0,
                poll_interval_sec=0.02,
            )
            with long_coord.acquire() as wait_ms:
                self.assertGreater(wait_ms, 50.0)
        finally:
            proc.communicate(timeout=5.0)

    def test_multi_instance_shared_injected_lock_and_external_coordinator_preserve_strict_fifo_and_reentrancy(
        self,
    ) -> None:
        """INF-01: Nhiều phiên VRAMCoordinator chia sẻ injected_lock xen kẽ với instance ngoài giữ đúng 100% FIFO & re-entrant."""
        lock_file = self.tmp / ".shared_fifo_vram.lock"
        shared_lock = threading.Lock()
        teacher_vc = VRAMCoordinator(
            injected_lock=shared_lock,
            lock_file_path=lock_file,
            acquire_timeout_sec=10.0,
        )
        peer_vc = VRAMCoordinator(
            injected_lock=None,
            lock_file_path=lock_file,
            acquire_timeout_sec=10.0,
        )

        # Kiểm chứng re-entrant cùng luồng xuyên qua 2 instance cùng trỏ một tệp khóa
        with teacher_vc.acquire():
            self.assertTrue(teacher_vc.is_busy())
            with peer_vc.acquire() as nested_wait_ms:
                self.assertEqual(nested_wait_ms, 0.0)

        entered_order: list[str] = []
        order_lock = threading.Lock()
        teacher_ready = threading.Event()
        release_teacher = threading.Event()

        def hold_initial() -> None:
            with teacher_vc.acquire():
                teacher_ready.set()
                release_teacher.wait(timeout=5.0)

        holder = threading.Thread(target=hold_initial)
        holder.start()
        self.assertTrue(teacher_ready.wait(timeout=2.0))

        schedule = [("S1", True), ("S2", True), ("EXT_P3", False), ("S4", True), ("S5", True)]
        workers: list[threading.Thread] = []

        def contender(label: str, use_shared: bool) -> None:
            vc = VRAMCoordinator(
                injected_lock=shared_lock if use_shared else None,
                lock_file_path=lock_file,
                acquire_timeout_sec=10.0,
            )
            with vc.acquire():
                with order_lock:
                    entered_order.append(label)
                time.sleep(0.01)

        for lbl, use_sh in schedule:
            th = threading.Thread(target=contender, args=(lbl, use_sh))
            th.start()
            workers.append(th)
            time.sleep(0.03)

        release_teacher.set()
        holder.join(timeout=5.0)
        for w in workers:
            w.join(timeout=5.0)

        self.assertEqual(entered_order, [x[0] for x in schedule])


class TestPayloadRedactorAndPrivacyAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.audit_path = self.tmp / "redaction_audit.jsonl"

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_vietnamese_pii_scrubbing_100_percent(self) -> None:
        """Tẩy sạch 100% email, SĐT VN, mã HS/CCCD 8–12 số, URL, IP, họ tên, lớp 10, trường THPT."""
        raw_student_code = (
            "# Họ và tên: Nguyễn Văn An, lớp 10A3, Trường THPT Phan Châu Trinh\n"
            "# Email: nguyenvanan10a3@gmail.com, SĐT: 0912345678 hoặc +84987654321\n"
            "# CCCD: 048209012345, SBD: HS20260099, IP: 192.168.1.45, Web: https://thpt-abc.edu.vn/nopbai\n"
            "ds = [1, -2, 3]\n"
            "print(sum(ds))\n"
        )
        cleaned, count = scrub_vietnamese_pii(raw_student_code)
        self.assertGreaterEqual(count, 8)
        for pii in (
            "Nguyễn Văn An",
            "10A3",
            "Phan Châu Trinh",
            "nguyenvanan10a3@gmail.com",
            "0912345678",
            "+84987654321",
            "048209012345",
            "192.168.1.45",
            "https://thpt-abc.edu.vn/nopbai",
        ):
            self.assertNotIn(pii, cleaned, f"PII chưa được tẩy sạch: {pii}")
        self.assertIn("[REDACTED_EMAIL]", cleaned)
        self.assertIn("[REDACTED_PHONE]", cleaned)
        self.assertIn("[REDACTED_URL]", cleaned)
        self.assertIn("[REDACTED_IP]", cleaned)
        self.assertIn("[REDACTED_SCHOOL]", cleaned)
        self.assertIn("[REDACTED_NAME]", cleaned)
        self.assertIn("[REDACTED_CLASS]", cleaned)
        self.assertIn("print(sum(ds))", cleaned)

    def test_redactor_rejects_vault_a_and_logs_clean_audit(self) -> None:
        """PayloadRedactor từ chối Vault A (SUMMATIVE) và ghi audit JSONL không chứa PII thô."""
        redactor = PayloadRedactor(audit_log_path=self.audit_path)
        vault_a_item = _make_practice_item(usage_scope="SUMMATIVE")
        with self.assertRaises(PermissionError):
            redactor.build_redacted_payload(vault_a_item, _make_diagnosis(), "x = 1")

        practice_item = _make_practice_item(usage_scope="PRACTICE")
        student_code = "# SĐT: 0912345678, email hs@school.edu.vn\nx = [1, 2]\nprint(x[5])"
        payload, r_count = redactor.build_redacted_payload(
            public_item=practice_item,
            diagnosis=_make_diagnosis(),
            student_code_or_ans=student_code,
            glossary_keywords=["Danh sách (list)"],
            tier=1,
        )
        self.assertGreaterEqual(r_count, 2)
        self.assertEqual(set(payload.keys()) & SECRET_FIELD_NAMES, set())
        self.assertNotIn("0912345678", json.dumps(payload, ensure_ascii=False))
        self.assertNotIn("hs@school.edu.vn", json.dumps(payload, ensure_ascii=False))

        entry = redactor.log_audit(payload, r_count, provider="openai_compatible_redacted")
        self.assertTrue(entry["vault_verified_practice"])
        self.assertEqual(entry["redaction_count"], r_count)
        self.assertTrue(self.audit_path.is_file())
        raw_audit = self.audit_path.read_text(encoding="utf-8")
        self.assertNotIn("0912345678", raw_audit)
        self.assertNotIn("hs@school.edu.vn", raw_audit)
        parsed = json.loads(raw_audit.strip().splitlines()[-1])
        self.assertEqual(len(parsed["sha256_payload"]), 64)
        self.assertGreater(parsed["bytes_sent"], 0)

    def test_privacy_api_permission_gates(self) -> None:
        """PrivacyRedactedAPIAdapter ném PermissionError trong classroom_pilot, khi tắt fallback hoặc Vault A."""
        practice_item = _make_practice_item(usage_scope="PRACTICE")
        summative_item = _make_practice_item(usage_scope="SUMMATIVE")

        # 1. Cấm tuyệt đối trong classroom_pilot
        pilot_cfg = StudentModuleConfig(
            repo_root=self.tmp,
            deployment_env="classroom_pilot",
            inference_mode="openai_compatible_redacted",
            allow_external_api_fallback=True,
            api_base_url="https://api.example.com/v1",
            api_key="sk-test",
            api_model="llama-3.2-3b",
        )
        pilot_adapter = PrivacyRedactedAPIAdapter(pilot_cfg)
        with self.assertRaises(PermissionError):
            pilot_adapter.generate_hint(practice_item, _make_diagnosis(), "x = 1", tier=1)

        # 2. Cấm khi allow_external_api_fallback=False
        disabled_cfg = StudentModuleConfig(
            repo_root=self.tmp,
            deployment_env="dev",
            inference_mode="openai_compatible_redacted",
            allow_external_api_fallback=False,
            api_base_url="https://api.example.com/v1",
            api_key="sk-test",
            api_model="llama-3.2-3b",
        )
        disabled_adapter = PrivacyRedactedAPIAdapter(disabled_cfg)
        with self.assertRaises(PermissionError):
            disabled_adapter.generate_hint(practice_item, _make_diagnosis(), "x = 1", tier=1)

        # 3. Cấm trên câu hỏi Vault A (SUMMATIVE) kể cả khi bật dev API
        dev_cfg = StudentModuleConfig(
            repo_root=self.tmp,
            deployment_env="dev",
            inference_mode="openai_compatible_redacted",
            allow_external_api_fallback=True,
            api_base_url="https://api.example.com/v1",
            api_key="sk-test",
            api_model="llama-3.2-3b",
        )
        dev_adapter = PrivacyRedactedAPIAdapter(dev_cfg)
        with self.assertRaises(PermissionError):
            dev_adapter.generate_hint(summative_item, _make_diagnosis(), "x = 1", tier=1)

    def test_privacy_api_success_and_429_auto_fallback(self) -> None:
        """Kiểm tra gọi OpenAI-compatible thành công (đóng dấu provider & redaction_count) và fallback khi HTTP 429."""
        cfg = StudentModuleConfig(
            repo_root=self.tmp,
            deployment_env="dev",
            inference_mode="openai_compatible_redacted",
            allow_external_api_fallback=True,
            api_base_url="https://api.groq.com/openai/v1",
            api_key="sk-synthetic",
            api_model="llama-3.2-3b-preview",
            redaction_audit_path=self.audit_path,
        )
        adapter = PrivacyRedactedAPIAdapter(cfg, provider_label="openai_compatible_redacted")
        item = _make_practice_item(usage_scope="PRACTICE")
        pii_code = "# Nguyễn Minh Tâm - 0987654321\na = [1, 2]\nprint(a[5])"

        # Trường hợp 1: HTTP 200 thành công
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": "Em hãy kiểm tra lại chỉ số truy cập danh sách ở dòng 4 nhé!"
                    }
                }
            ],
            "usage": {"prompt_tokens": 210, "completion_tokens": 28},
        }
        with patch("student_module.inference.adapter.requests.post", return_value=ok_resp) as mock_post:
            res = adapter.generate_hint(item, _make_diagnosis(), pii_code, tier=1)
            self.assertEqual(res.inference_provider, "openai_compatible_redacted")
            self.assertFalse(res.fallback_used)
            self.assertGreaterEqual(res.redaction_count, 1)
            sent_body = json.dumps(mock_post.call_args.kwargs["json"], ensure_ascii=False)
            self.assertNotIn("0987654321", sent_body)

        # Trường hợp 2: HTTP 429 Rate Limit -> tự động hạ cấp sang DeterministicTemplateAdapter
        rl_resp = MagicMock()
        rl_resp.status_code = 429
        with patch("student_module.inference.adapter.requests.post", return_value=rl_resp):
            fb_res = adapter.generate_hint(item, _make_diagnosis(), pii_code, tier=1)
            self.assertTrue(fb_res.fallback_used)
            self.assertEqual(fb_res.inference_provider, "deterministic_offline")
            self.assertGreater(len(fb_res.text), 20)


class TestOllamaAndDeterministicAdapters(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.sgk_store = SGKStore(GLOSSARY_PATH, CHROMA_SQLITE_PATH)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_ollama_payload_num_ctx_2048_and_unload(self) -> None:
        """OllamaLocalAdapter gửi đúng num_ctx=2048, num_predict=120/180, prompt <= 900 tokens và unload_model."""
        cfg = StudentModuleConfig(
            repo_root=self.tmp,
            inference_mode="local_ollama",
            ollama_host="http://localhost:11434",
            ollama_model="llama3.2_tinhoc10",
            ollama_num_ctx=2048,
            tier1_num_predict=120,
            tier2_num_predict=180,
            ollama_temperature=0.20,
        )
        coord = VRAMCoordinator(lock_file_path=self.tmp / ".vram.lock")
        adapter = OllamaLocalAdapter(
            cfg,
            vram_coordinator=coord,
            fallback_adapter=DeterministicTemplateAdapter(self.sgk_store),
        )
        item = _make_practice_item()
        diag = _make_diagnosis()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "message": {"content": "Em hãy xem lại phạm vi chỉ số từ 0 đến len(a)-1 ở dòng 4 nhé!"},
            "prompt_eval_count": 320,
            "eval_count": 35,
        }

        with patch("student_module.inference.adapter.requests.post", return_value=mock_resp) as mock_post:
            res_t1 = adapter.generate_hint(item, diag, "a=[1,2]\nprint(a[5])", tier=1)
            self.assertEqual(res_t1.inference_provider, "local_ollama")
            self.assertFalse(res_t1.fallback_used)
            sent_t1 = mock_post.call_args.kwargs["json"]
            self.assertEqual(sent_t1["options"]["num_ctx"], 2048)
            self.assertEqual(sent_t1["options"]["num_predict"], 120)
            self.assertAlmostEqual(sent_t1["options"]["temperature"], 0.20)
            self.assertEqual(sent_t1["keep_alive"], "5m")

            adapter.generate_hint(item, diag, "a=[1,2]\nprint(a[5])", tier=2)
            sent_t2 = mock_post.call_args.kwargs["json"]
            self.assertEqual(sent_t2["options"]["num_predict"], 180)

            # Kiểm tra unload_model() gửi keep_alive: 0
            self.assertTrue(adapter.unload_model())
            unload_call = mock_post.call_args
            self.assertTrue(unload_call.args[0].endswith("/api/generate"))
            self.assertEqual(unload_call.kwargs["json"]["keep_alive"], 0)

        # Kiểm tra ngân sách prompt luôn <= 900 tokens kể cả khi bài làm rất dài
        _, est_tokens = build_socratic_messages(
            public_item=item,
            diagnosis=diag,
            student_submission="x = 1\n" * 600,
            tier=2,
            sgk_cue=self.sgk_store.get_conceptual_cue("Bài 22"),
        )
        self.assertLessEqual(est_tokens, MAX_PROMPT_TOKENS)

    def test_ollama_timeout_and_connection_error_fallback(self) -> None:
        """Khi khóa VRAM hết hạn hoặc Ollama ngắt kết nối, tự động hạ cấp sang deterministic_offline."""
        busy_lock = threading.Lock()
        busy_lock.acquire()
        try:
            cfg = StudentModuleConfig(
                repo_root=self.tmp,
                inference_mode="local_ollama",
                vram_acquire_timeout_sec=0.1,
            )
            coord = VRAMCoordinator(injected_lock=busy_lock, acquire_timeout_sec=0.1)
            adapter = OllamaLocalAdapter(
                cfg,
                vram_coordinator=coord,
                fallback_adapter=DeterministicTemplateAdapter(self.sgk_store),
            )
            res = adapter.generate_hint(_make_practice_item(), _make_diagnosis(), "print(1)", tier=1)
            self.assertTrue(res.fallback_used)
            self.assertEqual(res.inference_provider, "deterministic_offline")
            self.assertGreater(res.vram_wait_ms, 50.0)
        finally:
            busy_lock.release()

        # Lỗi kết nối mạng tới Ollama -> fallback êm
        cfg2 = StudentModuleConfig(repo_root=self.tmp, inference_mode="local_ollama")
        adapter2 = create_inference_adapter(cfg2, sgk_store=self.sgk_store)
        with patch(
            "student_module.inference.adapter.requests.post",
            side_effect=requests.ConnectionError("Connection refused"),
        ):
            res2 = adapter2.generate_hint(_make_practice_item(), _make_diagnosis(), "print(1)", tier=2)
            self.assertTrue(res2.fallback_used)
            self.assertEqual(res2.inference_provider, "deterministic_offline")
            self.assertIn("___", res2.text)

    # ------------------------------------------------------------------
    # Pha 4 (TT-01): Kiểm thử hồi quy chuyên sâu ARCH-01..02, INF-01..02
    # ------------------------------------------------------------------
    def test_redactor_preserves_python_constants_and_sgk_phrases_zero_false_redactions(self) -> None:
        code = (
            "MOD = 1000000007\n"
            "INF = 1000000000\n"
            "msg = 'Chào mừng các em đến với Tin học lớp 10 Kết nối tri thức'\n"
            "print(MOD, INF, msg)\n"
        )
        cleaned, cnt = scrub_vietnamese_pii(code)
        self.assertEqual(cnt, 0, f"Bị tẩy nhầm hằng số Python/cụm SGK: {cleaned}")
        self.assertIn("MOD = 1000000007", cleaned)
        self.assertIn("Tin học lớp 10 Kết nối tri thức", cleaned)

    def test_redactor_scrubs_pii_inside_strings_and_spaced_phone_numbers(self) -> None:
        code_with_string_pii = (
            'thong_tin = "Họ và tên: Trần Bảo Ngọc, Lớp: 10A2, SĐT: 0912 345 678, CCCD: 048209001234"\n'
            'mon_hoc = "Tin học lớp 10"\n'
            "MOD = 1000000007\n"
            "print(MOD)\n"
        )
        cleaned, cnt = scrub_vietnamese_pii(code_with_string_pii)
        self.assertGreaterEqual(cnt, 3)
        self.assertNotIn("Trần Bảo Ngọc", cleaned)
        self.assertNotIn("0912 345 678", cleaned)
        self.assertNotIn("048209001234", cleaned)
        self.assertIn("MOD = 1000000007", cleaned)
        self.assertIn("Tin học lớp 10", cleaned)

    def test_dotenv_supports_api_base_url_api_key_and_api_model_aliases(self) -> None:
        from student_module.config import load_config

        env_file = self.tmp / ".env"
        env_file.write_text(
            "\n".join(
                [
                    "DEPLOYMENT_ENV=dev",
                    "STUDENT_INFERENCE_MODE=openai_compatible_redacted",
                    "ALLOW_EXTERNAL_API_FALLBACK=true",
                    "API_BASE_URL=https://api.openai-compat.local/v1",
                    "API_KEY=sk-alias-key-123",
                    "API_MODEL=qwen2.5-coder-7b",
                ]
            ),
            encoding="utf-8",
        )
        cfg = load_config(repo_root=self.tmp, env_path=env_file, environ={})
        self.assertEqual(cfg.api_base_url, "https://api.openai-compat.local/v1")
        self.assertEqual(cfg.api_key, "sk-alias-key-123")
        self.assertEqual(cfg.api_model, "qwen2.5-coder-7b")
        self.assertTrue(cfg.is_external_api_permitted)

    def test_empty_api_url_writes_zero_fake_redaction_audit_lines(self) -> None:
        audit_file = self.tmp / "no_fake_audit.jsonl"
        cfg = StudentModuleConfig(
            repo_root=self.tmp,
            deployment_env="dev",
            inference_mode="openai_compatible_redacted",
            allow_external_api_fallback=True,
            api_base_url="",
            api_key="",
            redaction_audit_path=audit_file,
        )
        adapter = PrivacyRedactedAPIAdapter(
            cfg,
            fallback_adapter=DeterministicTemplateAdapter(self.sgk_store),
        )
        res = adapter.generate_hint(_make_practice_item(), _make_diagnosis(), "x = 1\nprint(x)", tier=1)
        self.assertTrue(res.fallback_used)
        self.assertEqual(res.inference_provider, "deterministic_offline")
        if audit_file.exists():
            lines = [ln for ln in audit_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(lines, [], "URL rỗng không được phép ghi log audit giả đã gửi dữ liệu đi!")

    def test_vram_coordinator_strict_fifo_order_across_6_competing_threads(self) -> None:
        coord = VRAMCoordinator(
            lock_file_path=self.tmp / ".fifo_vram.lock",
            acquire_timeout_sec=10.0,
            poll_interval_sec=0.005,
        )
        acquired_order: list[str] = []
        order_lock = threading.Lock()
        first_entered = threading.Event()
        release_first = threading.Event()
        errors: list[Exception] = []

        def holder_first() -> None:
            try:
                with coord.acquire():
                    with order_lock:
                        acquired_order.append("T0")
                    first_entered.set()
                    release_first.wait(timeout=4.0)
            except Exception as exc:
                errors.append(exc)

        def waiter(name: str) -> None:
            try:
                with coord.acquire():
                    with order_lock:
                        acquired_order.append(name)
                    time.sleep(0.015)
            except Exception as exc:
                errors.append(exc)

        t0 = threading.Thread(target=holder_first)
        t0.start()
        self.assertTrue(first_entered.wait(timeout=2.0))

        waiters: list[threading.Thread] = []
        for idx in range(1, 6):
            th = threading.Thread(target=waiter, args=(f"T{idx}",))
            th.start()
            waiters.append(th)
            # Khoảng trễ nhỏ bảo đảm thứ tự rút vé ticket FIFO xác định T1 -> T2 -> T3 -> T4 -> T5
            time.sleep(0.03)

        release_first.set()
        t0.join(timeout=5.0)
        for th in waiters:
            th.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(acquired_order, ["T0", "T1", "T2", "T3", "T4", "T5"])

    def test_privacy_api_503_transient_error_retries_and_falls_back(self) -> None:
        audit_file = self.tmp / "retry_audit.jsonl"
        cfg = StudentModuleConfig(
            repo_root=self.tmp,
            deployment_env="dev",
            inference_mode="openai_compatible_redacted",
            allow_external_api_fallback=True,
            api_base_url="https://api.example.com/v1",
            api_key="sk-retry-test",
            api_model="llama-3.2-3b",
            redaction_audit_path=audit_file,
        )
        adapter = PrivacyRedactedAPIAdapter(
            cfg,
            fallback_adapter=DeterministicTemplateAdapter(self.sgk_store),
        )
        err_resp = MagicMock()
        err_resp.status_code = 503
        with patch("student_module.inference.adapter.requests.post", return_value=err_resp) as mock_post:
            res = adapter.generate_hint(_make_practice_item(), _make_diagnosis(), "x = 1", tier=1)
            self.assertTrue(res.fallback_used)
            self.assertEqual(res.inference_provider, "deterministic_offline")
            self.assertGreaterEqual(mock_post.call_count, 2)

    def test_ollama_passes_configured_request_timeout(self) -> None:
        cfg = StudentModuleConfig(
            repo_root=self.tmp,
            inference_mode="local_ollama",
            ollama_request_timeout_sec=19.5,
        )
        adapter = OllamaLocalAdapter(
            cfg,
            vram_coordinator=VRAMCoordinator(lock_file_path=self.tmp / ".to_vram.lock"),
            fallback_adapter=DeterministicTemplateAdapter(self.sgk_store),
        )
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.json.return_value = {"message": {"content": "Hãy kiểm tra lại chỉ số vòng lặp nhé!"}}
        with patch("student_module.inference.adapter.requests.post", return_value=ok_resp) as mock_post:
            adapter.generate_hint(_make_practice_item(), _make_diagnosis(), "x = 1", tier=1)
            self.assertEqual(mock_post.call_args.kwargs["timeout"], 19.5)

    def test_exp5_ragas_judge_retries_429_with_retry_after_and_503_backoff(self) -> None:
        """exp5_ragas_ablation._call_llm_ragas_judge tự động retry 429 (tôn trọng Retry-After) & 503 rồi trả kết quả hợp lệ."""
        from student_module.experiments.exp5_ragas_ablation import (
            _call_llm_ragas_judge,
            _parse_retry_after_seconds,
        )

        self.assertEqual(_parse_retry_after_seconds({"Retry-After": "12"}, 5.0), 12.0)
        self.assertEqual(_parse_retry_after_seconds({"retry-after": "3.5"}, 5.0), 3.5)
        self.assertEqual(_parse_retry_after_seconds({}, 7.5), 7.5)

        cfg = StudentModuleConfig(
            repo_root=self.tmp,
            deployment_env="dev",
            inference_mode="openai_compatible_redacted",
            allow_external_api_fallback=True,
            api_base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            api_key="AIza-test-key",
            api_model="gemini-2.0-flash",
        )
        r429 = MagicMock(status_code=429, headers={"Retry-After": "6"}, text='{"error": "RPM limit"}')
        r503 = MagicMock(status_code=503, headers={}, text="Service Unavailable")
        r200 = MagicMock(status_code=200, headers={}, text="ok")
        r200.json.return_value = {
            "choices": [{"message": {"content": '{"faithfulness": 0.94, "answer_relevance": 0.89}'}}]
        }

        slept: list[float] = []
        with (
            patch("student_module.experiments.exp5_ragas_ablation.requests.post", side_effect=[r429, r503, r200]) as mock_post,
            patch("student_module.experiments.exp5_ragas_ablation.time.sleep", side_effect=slept.append),
            patch.dict("os.environ", {"RAGAS_JUDGE_BASE_URL": "", "RAGAS_JUDGE_API_KEY": "", "RAGAS_JUDGE_MODEL": ""}, clear=False),
        ):
            faith, relev = _call_llm_ragas_judge(
                cfg,
                question_stem="Bài 16: Ngôn ngữ lập trình bậc cao",
                sgk_context="SGK Tin 10 trang 88",
                generated_text="Em hãy xem lại khái niệm ngôn ngữ bậc cao.",
                max_retries=5,
                base_backoff_sec=2.0,
            )
            self.assertEqual(mock_post.call_count, 3)
            self.assertEqual(slept, [6.0, 4.0])
            self.assertEqual(faith, 0.94)
            self.assertEqual(relev, 0.89)

    def test_exp5_ragas_judge_exhausted_429_surfaces_response_text(self) -> None:
        """Khi hết 5 lần retry HTTP 429, báo rõ nội dung resp.text từ máy chủ."""
        from student_module.experiments.exp5_ragas_ablation import _call_llm_ragas_judge

        cfg = StudentModuleConfig(
            repo_root=self.tmp,
            deployment_env="dev",
            inference_mode="openai_compatible_redacted",
            allow_external_api_fallback=True,
            api_base_url="https://api.example.com/v1",
            api_key="sk-exhausted",
            api_model="gemini-2.0-flash",
        )
        r429 = MagicMock(
            status_code=429,
            headers={},
            text='{"error":{"code":429,"status":"RESOURCE_EXHAUSTED","message":"Quota exceeded for free tier"}}',
        )
        slept: list[float] = []
        with (
            patch("student_module.experiments.exp5_ragas_ablation.requests.post", return_value=r429) as mock_post,
            patch("student_module.experiments.exp5_ragas_ablation.time.sleep", side_effect=slept.append),
            patch.dict("os.environ", {"RAGAS_JUDGE_BASE_URL": "", "RAGAS_JUDGE_API_KEY": "", "RAGAS_JUDGE_MODEL": ""}, clear=False),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                _call_llm_ragas_judge(
                    cfg,
                    question_stem="Đề mẫu",
                    sgk_context="SGK mẫu",
                    generated_text="Gợi ý mẫu",
                    max_retries=5,
                    base_backoff_sec=1.0,
                )
            self.assertEqual(mock_post.call_count, 6)  # 1 lần đầu + 5 lần retry
            self.assertEqual(len(slept), 5)
            self.assertIn("429", str(ctx.exception))
            self.assertIn("RESOURCE_EXHAUSTED", str(ctx.exception))

    def test_exp5_cli_parses_delay_and_max_retries_arguments(self) -> None:
        """CLI exp5_ragas_ablation nhận --delay và --max-retries đúng quy cách."""
        from student_module.experiments import exp5_ragas_ablation as exp5_mod

        with patch.object(exp5_mod, "run_exp5", return_value={"ok": True}) as mock_run:
            rc = exp5_mod.main(["--live", "--delay", "6.5", "--max-retries", "5"])
            self.assertEqual(rc, 0)
            mock_run.assert_called_once_with(live=True, delay=6.5, max_retries=5)

        with patch.object(exp5_mod, "run_exp5", return_value={"ok": True}) as mock_run2:
            rc2 = exp5_mod.main(["--live"])
            self.assertEqual(rc2, 0)
            mock_run2.assert_called_once_with(live=True, delay=None, max_retries=5)


if __name__ == "__main__":
    unittest.main()

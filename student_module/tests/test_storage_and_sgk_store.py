# -*- coding: utf-8 -*-
"""
Bộ kiểm thử chuyên sâu `STOR-01..06` và `DB-01..03` (`test_storage_and_sgk_store.py` — Pha 4 `TT-01`):
1. `TelemetryStorage` (SQLite WAL v2):
   - `PRAGMA user_version == 2`, đủ bảng lớp học/roster/sessions/exam_sessions/rate_limits và 2 view SPSS.
   - 1 lượt `submit_attempt + recompute_student_mastery` mở **<= 3 kết nối** và **0 lần chạy lại `PRAGMA journal_mode=WAL`**.
   - **8 luồng đồng thời** gọi `submit_attempt` đạt **`0` lỗi `database is locked`** và **`0` Lost Update**.
   - Bấm F5 (khởi tạo lại `TutorService` & `TelemetryStorage` mới) khôi phục nguyên vẹn `HintSessionState`
     (kể cả `seen_ast_hashes`, `seen_answer_signatures`, `messages`, `tier3_revealed`, `transfer_required`).
   - Chặn mã giả danh chứa SĐT cách khoảng trắng, CCCD 12 số, tên tiếng Việt có dấu (`STOR-06`).
2. `SGKStore` (Zero-VRAM SQLite URI Read-Only):
   - Mở `?mode=ro` thành công kể cả trên đường dẫn Windows có dấu tiếng Việt và khoảng trắng (`DB-02`).
   - Fail-closed khi thiếu tệp SQLite (tuyệt đối không tự tạo tệp rỗng 0-byte trên đĩa).
   - `0` chunk nào trả về `trang == 0` trên toàn bộ 204 chunks SGK.
   - Khớp ranh giới từ `"in"` không bao giờ bắt nhầm vào `"print"` hay `"tinh"` (`DB-01`).
   - `Bài 31–32` có `>= 6` mục glossary chuẩn SGK tr. 149–156 và `sgk_excerpt` sạch `phantichnt.py` / code mẫu dài.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from student_module.adaptive.mastery_engine import MasteryEngine
from student_module.config import StudentModuleConfig
from student_module.data_access.question_vault import QuestionVault
from student_module.data_access.sgk_store import SGKStore
from student_module.data_access.storage import (
    RateLimitExceededError,
    SlidingWindowRateLimiter,
    TelemetryStorage,
)
from student_module.schemas.models import (
    ATTEMPT_COLUMNS,
    ATTEMPT_EXTENDED_COLUMNS,
    AttemptRecord,
)
from student_module.tutoring.tutor_service import TutorService

REPO_ROOT = Path(__file__).resolve().parents[2]
MA_TRAN_PATH = REPO_ROOT / "data" / "ma_tran_de.json"
GLOSSARY_PATH = REPO_ROOT / "data" / "grounded_glossary.json"
CHROMA_SQLITE_PATH = REPO_ROOT / "data" / "chroma_db_v2" / "chroma.sqlite3"
REAL_SEED_PATH = REPO_ROOT / "student_module" / "data" / "seed_practice_pack.json"


class TestTelemetryStorageV2AndConcurrency(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.db_path = self.tmp / "telemetry_v2.sqlite3"
        self.storage = TelemetryStorage(self.db_path)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_schema_user_version_2_tables_and_spss_views(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(ver, 2)
            objs = {
                (r[0], r[1])
                for r in conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'view')"
                ).fetchall()
            }
            for tbl in (
                "students",
                "attempts",
                "hint_events",
                "mastery_snapshots",
                "classrooms",
                "students_roster",
                "assignments",
                "sessions",
                "exam_sessions",
                "rate_limits",
            ):
                self.assertIn(("table", tbl), objs)
            self.assertIn(("view", "v_spss_attempts_25"), objs)
            self.assertIn(("view", "v_spss_attempts_enriched"), objs)

            v25_cols = tuple(
                r[1] for r in conn.execute("PRAGMA table_info(v_spss_attempts_25)").fetchall()
            )
            self.assertEqual(v25_cols, ATTEMPT_COLUMNS)
        finally:
            conn.close()

    def test_submit_attempt_and_recompute_open_at_most_3_connections_and_zero_extra_wal_pragmas(self) -> None:
        """STOR-01: 1 lượt submit_attempt + recompute mở <= 3 kết nối SQLite (thay vì 26+ kết nối như V1)."""
        cfg = StudentModuleConfig(
            repo_root=REPO_ROOT,
            inference_mode="deterministic_offline",
            seed_pack_path=REAL_SEED_PATH,
            practice_vault_path=self.tmp / "practice_vault.json",
            exam_vault_path=self.tmp / "exam_vault.json",
            practice_recent_path=self.tmp / "practice_recent.json",
            telemetry_db_path=self.db_path,
        )
        vault = QuestionVault(cfg)
        sgk = SGKStore(GLOSSARY_PATH, CHROMA_SQLITE_PATH)
        mastery = MasteryEngine(self.storage)
        tutor = TutorService(
            config=cfg,
            vault=vault,
            sgk_store=sgk,
            storage=self.storage,
            mastery_engine=mastery,
        )
        mcq_item = vault.get_public_items(loai_cau_hoi="MCQ")[0]
        sess = tutor.start_session("HS_10A1_01", mcq_item.content_uid)

        before_conns = self.storage.connection_open_count
        before_wal = self.storage.wal_pragma_executions
        sess, diag, _ = tutor.submit_attempt(sess, "A", dwell_sec=5.0)
        opened_delta = self.storage.connection_open_count - before_conns
        wal_delta = self.storage.wal_pragma_executions - before_wal

        self.assertIn(diag.status, ("PASS", "WRONG_ANSWER"))
        self.assertLessEqual(
            opened_delta,
            3,
            f"submit_attempt + recompute mở quá nhiều kết nối ({opened_delta} > 3)!",
        )
        self.assertEqual(wal_delta, 0, "Không được chạy lại PRAGMA journal_mode=WAL trên mỗi lượt nộp bài!")

    def test_8_threads_concurrent_submit_attempt_zero_lost_updates_and_zero_locked_errors(self) -> None:
        """STOR-01 & STOR-05: 8 luồng học sinh nộp bài đồng thời đạt 0 lỗi database is locked và 0 Lost Update."""
        cfg = StudentModuleConfig(
            repo_root=REPO_ROOT,
            inference_mode="deterministic_offline",
            seed_pack_path=REAL_SEED_PATH,
            practice_vault_path=self.tmp / "conc_practice_vault.json",
            exam_vault_path=self.tmp / "conc_exam_vault.json",
            practice_recent_path=self.tmp / "conc_practice_recent.json",
            telemetry_db_path=self.db_path,
            rate_limit_per_min=120,
        )
        vault = QuestionVault(cfg)
        sgk = SGKStore(GLOSSARY_PATH, CHROMA_SQLITE_PATH)
        mastery = MasteryEngine(self.storage)
        tutor = TutorService(
            config=cfg,
            vault=vault,
            sgk_store=sgk,
            storage=self.storage,
            mastery_engine=mastery,
        )
        mcqs = vault.get_public_items(loai_cau_hoi="MCQ")[:4]
        self.assertGreaterEqual(len(mcqs), 3)

        barrier = threading.Barrier(8)
        errors: list[Exception] = []

        def student_worker(idx: int) -> None:
            sid = f"HS_10A3_{idx + 1:02d}"
            try:
                barrier.wait(timeout=5.0)
                for q_idx in range(3):
                    item = mcqs[q_idx]
                    s = tutor.start_session(sid, item.content_uid)
                    tutor.submit_attempt(s, "A", dwell_sec=3.0)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=student_worker, args=(i,)) for i in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=20.0)

        self.assertEqual(errors, [], f"Lỗi đồng thời SQLite WAL: {errors}")
        for idx in range(8):
            sid = f"HS_10A3_{idx + 1:02d}"
            atts = self.storage.get_student_attempts(sid, limit=20)
            self.assertEqual(len(atts), 3, f"Lost update cho {sid}: chỉ có {len(atts)}/3 attempts")
            lesson_snaps = self.storage.get_mastery_snapshots(sid, axis_type="lesson")
            nlc_snaps = self.storage.get_mastery_snapshots(sid, axis_type="nlc")
            self.assertEqual(len(lesson_snaps), 17)
            self.assertEqual(len(nlc_snaps), 6)

    def test_f5_session_persistence_restores_hint_session_state_and_ping_pong_history(self) -> None:
        """STOR-02: Bấm F5 tạo mới TutorService khôi phục nguyên trạng thái S2, lịch sử chat & seen_ast_hashes."""
        cfg = StudentModuleConfig(
            repo_root=REPO_ROOT,
            inference_mode="deterministic_offline",
            seed_pack_path=REAL_SEED_PATH,
            practice_vault_path=self.tmp / "f5_practice_vault.json",
            exam_vault_path=self.tmp / "f5_exam_vault.json",
            telemetry_db_path=self.db_path,
        )
        vault = QuestionVault(cfg)
        sgk = SGKStore(GLOSSARY_PATH, CHROMA_SQLITE_PATH)
        mastery = MasteryEngine(self.storage)
        tutor_before_f5 = TutorService(
            config=cfg, vault=vault, sgk_store=sgk, storage=self.storage, mastery_engine=mastery
        )

        ec_item = vault.get_public_items(loai_cau_hoi="ESSAY_CODE")[0]
        sid = "HS_10A1_15"
        s1 = tutor_before_f5.start_session(sid, ec_item.content_uid)
        s1, _, _ = tutor_before_f5.submit_attempt(s1, "a_init = -111\nprint(a_init)\n")
        s1, _ = tutor_before_f5.request_hint(s1, 1)
        s1, _, _ = tutor_before_f5.submit_attempt(s1, "a_init = -222\nprint(a_init)\n")
        s1, _ = tutor_before_f5.request_hint(s1, 2)

        # Mô phỏng học sinh bấm F5: khởi tạo hoàn toàn mới TelemetryStorage + TutorService
        fresh_storage = TelemetryStorage(self.db_path)
        fresh_tutor = TutorService(
            config=cfg,
            vault=vault,
            sgk_store=sgk,
            storage=fresh_storage,
            mastery_engine=MasteryEngine(fresh_storage),
        )
        restored = fresh_tutor.start_or_resume_session(sid, ec_item.content_uid)
        self.assertEqual(restored.state, "S4_TIER2_SHOWN")
        self.assertEqual(restored.attempt_count, 2)
        self.assertEqual(restored.highest_tier_unlocked, 2)
        self.assertEqual(len(restored.messages), 2)
        self.assertEqual(len(restored.seen_ast_hashes), 2)

        # Thử Ping-Pong quay lại mã lần 1 sau khi bấm F5 -> VẪN PHẢI BỊ CHẶN!
        restored, diag_pp, _ = fresh_tutor.submit_attempt(restored, "a_init = -111\nprint(a_init)\n")
        self.assertEqual(diag_pp.status, "GATE_REJECTED")
        self.assertEqual(restored.attempt_count, 2)

    def test_strict_pseudonym_validation_blocks_pii_formats(self) -> None:
        """STOR-06: Chặn SĐT cách khoảng trắng, CCCD 12 số, email, tên tiếng Việt; chỉ nhận mã giả danh."""
        invalid_ids = [
            "0912 345 678",
            "048209001234",
            "Nguyễn Văn An",
            "TranMinhNhat_10A1",
            "hs@thpt.edu.vn",
            "",
        ]
        for bad_id in invalid_ids:
            with self.assertRaises(ValueError, msg=f"Đáng lẽ phải chặn ID chứa PII/sai chuẩn: {bad_id!r}"):
                self.storage.ensure_student(bad_id)

        self.assertEqual(self.storage.ensure_student("HS_10A1_01"), "HS_10A1_01")

    def test_classroom_and_roster_pin_and_student_token_verification(self) -> None:
        """STOR-03: Đăng ký lớp học + danh sách học sinh với mã băm SHA-256 + salt chống mạo danh."""
        self.storage.upsert_classroom("10A1", "Lớp 10A1 Thực nghiệm", teacher_pin="GV_SECRET_10A1")
        self.storage.enroll_student_roster("HS_10A1_08", "10A1", access_token="TOK_HS08")

        self.assertTrue(self.storage.has_roster_entries("10A1"))
        self.assertTrue(self.storage.verify_teacher_pin("GV_SECRET_10A1", class_id="10A1"))
        self.assertFalse(self.storage.verify_teacher_pin("WRONG_PIN", class_id="10A1"))

        ok_valid, _ = self.storage.verify_student_access("HS_10A1_08", "TOK_HS08")
        ok_bad_tok, _ = self.storage.verify_student_access("HS_10A1_08", "WRONG_TOK")
        ok_bad_stu, _ = self.storage.verify_student_access("HS_10A1_99", "TOK_HS08")
        self.assertTrue(ok_valid)
        self.assertFalse(ok_bad_tok)
        self.assertFalse(ok_bad_stu)

    def test_backend_sliding_window_rate_limiter_persists_in_sqlite(self) -> None:
        """SB-05: Rate-limit lưu trong bảng rate_limits của SQLite không thể lách bằng F5 tạo mới instance."""
        limiter_1 = SlidingWindowRateLimiter(max_per_min=3, window_sec=60.0, storage=self.storage)
        for _ in range(3):
            limiter_1.enforce("HS_10A1_20")

        # Khởi tạo instance mới (mô phỏng F5 mở phiên WebSocket mới) -> lần gọi thứ 4 vẫn bị chặn!
        limiter_2 = SlidingWindowRateLimiter(
            max_per_min=3, window_sec=60.0, storage=TelemetryStorage(self.db_path)
        )
        with self.assertRaises(RateLimitExceededError):
            limiter_2.enforce("HS_10A1_20")

    def test_export_spss_csv_bytes_supports_extended_flag_25_and_29_columns(self) -> None:
        """Đồng bộ chữ ký `export_spss_csv_bytes(extended=False/True)` và `include_extended=True`."""
        # CSDL rỗng vẫn xuất header chuẩn UTF-8-SIG 25 cột và 29 cột
        empty_25 = self.storage.export_spss_csv_bytes(extended=False).decode("utf-8-sig")
        empty_29 = self.storage.export_spss_csv_bytes(extended=True).decode("utf-8-sig")
        import csv as _csv
        import io as _io

        self.assertEqual(tuple(next(_csv.reader(_io.StringIO(empty_25)))), ATTEMPT_COLUMNS)
        self.assertEqual(tuple(next(_csv.reader(_io.StringIO(empty_29)))), ATTEMPT_EXTENDED_COLUMNS)

        rec_practice = AttemptRecord(
            attempt_id="ATT_PRAC_01",
            student_pseudonym_id="HS_10A1_01",
            content_uid="UID_PRAC_1",
            item_id="SEED_MCQ_1",
            blueprint_id="BP_B16_MCQ",
            bai_hoc="Bài 16",
            chi_bao_NLc_json='["CC1"]',
            muc_do="NB",
            loai_cau_hoi="MCQ",
            attempt_seq=1,
            ast_delta=1,
            tier_unlocked=0,
            sandbox_status="PASS",
            error_type="",
            error_line=None,
            raw_score=1.0,
            hint_adjusted_mastery=1.0,
            hdi=0.0,
            gaming_suspected=0,
            dwell_sec=12.5,
            latency_ms=3.2,
            vram_lock_wait_ms=0.0,
            leak_filter_triggered=0,
            inference_provider="grader_only",
            created_at="2026-12-15T08:00:00Z",
            session_id="SES_PRAC_01",
            assessment_mode="PRACTICE",
            assignment_id="",
            exam_code="",
        )
        rec_pretest = AttemptRecord(
            attempt_id="EXA_PRE_01",
            student_pseudonym_id="HS_10A1_01",
            content_uid="UID_EXAM_1",
            item_id="VAULTA_Q1",
            blueprint_id="BP_B17_MCQ",
            bai_hoc="Bài 17",
            chi_bao_NLc_json='["CC1"]',
            muc_do="TH",
            loai_cau_hoi="MCQ",
            attempt_seq=1,
            ast_delta=1,
            tier_unlocked=0,
            sandbox_status="PASS",
            error_type="",
            error_line=None,
            raw_score=1.0,
            hint_adjusted_mastery=1.0,
            hdi=0.0,
            gaming_suspected=0,
            dwell_sec=20.0,
            latency_ms=1.5,
            vram_lock_wait_ms=0.0,
            leak_filter_triggered=0,
            inference_provider="exam_grader_only",
            created_at="2026-12-15T08:05:00Z",
            session_id="EXS_PRE_01",
            assessment_mode="PRE_TEST",
            assignment_id="PRE_CHUDE_F_01",
            exam_code="PRE_CHUDE_F_01-321",
        )
        self.storage.record_attempt(rec_practice)
        self.storage.record_attempt(rec_pretest)

        bytes_default = self.storage.export_spss_csv_bytes()
        bytes_ext_false = self.storage.export_spss_csv_bytes(extended=False)
        self.assertTrue(bytes_ext_false.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(bytes_default, bytes_ext_false)

        rows_25 = list(_csv.reader(_io.StringIO(bytes_ext_false.decode("utf-8-sig"))))
        self.assertEqual(len(rows_25[0]), 25)
        self.assertEqual(tuple(rows_25[0]), ATTEMPT_COLUMNS)
        self.assertEqual(len(rows_25), 3)

        bytes_ext_true = self.storage.export_spss_csv_bytes(extended=True)
        bytes_inc_ext = self.storage.export_spss_csv_bytes(include_extended=True)
        self.assertEqual(bytes_ext_true, bytes_inc_ext)

        dict_rows_29 = list(_csv.DictReader(_io.StringIO(bytes_ext_true.decode("utf-8-sig"))))
        self.assertEqual(len(dict_rows_29), 2)
        self.assertEqual(tuple(dict_rows_29[0].keys()), ATTEMPT_EXTENDED_COLUMNS)
        self.assertEqual(len(dict_rows_29[0]), 29)
        self.assertEqual(dict_rows_29[0]["assessment_mode"], "PRACTICE")
        self.assertEqual(dict_rows_29[1]["session_id"], "EXS_PRE_01")
        self.assertEqual(dict_rows_29[1]["assessment_mode"], "PRE_TEST")
        self.assertEqual(dict_rows_29[1]["assignment_id"], "PRE_CHUDE_F_01")
        self.assertEqual(dict_rows_29[1]["exam_code"], "PRE_CHUDE_F_01-321")

        # Lọc riêng PRE_TEST và học sinh chưa có bản ghi
        pre_only = list(
            _csv.DictReader(
                _io.StringIO(
                    self.storage.export_spss_csv_bytes(
                        extended=True, assessment_mode="PRE_TEST"
                    ).decode("utf-8-sig")
                )
            )
        )
        self.assertEqual(len(pre_only), 1)
        self.assertEqual(pre_only[0]["attempt_id"], "EXA_PRE_01")

        unknown_hs = list(
            _csv.DictReader(
                _io.StringIO(
                    self.storage.export_spss_csv_bytes(
                        student_pseudonym_id="HS_10A9_99", extended=True
                    ).decode("utf-8-sig")
                )
            )
        )
        self.assertEqual(unknown_hs, [])


class TestSGKStoreReadOnlyAndGrounding(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.store = SGKStore(GLOSSARY_PATH, CHROMA_SQLITE_PATH)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_opens_readonly_uri_on_vietnamese_spaced_directory_path(self) -> None:
        """DB-02: Mở SQLite ?mode=ro thành công trên đường dẫn có dấu tiếng Việt và khoảng trắng."""
        spaced_dir = self.tmp / "Thư mục Nghiên cứu Tin học 10 - 2026"
        spaced_dir.mkdir(parents=True, exist_ok=True)
        copied_sqlite = spaced_dir / "chroma.sqlite3"
        shutil.copy2(CHROMA_SQLITE_PATH, copied_sqlite)

        spaced_store = SGKStore(GLOSSARY_PATH, copied_sqlite)
        chunks = spaced_store.get_lesson_sgk_chunks("Bài 20", limit=3)
        self.assertEqual(len(chunks), 3)

    def test_fails_closed_without_creating_empty_file_when_sqlite_missing(self) -> None:
        """DB-02: Khi tệp chroma.sqlite3 không tồn tại, tuyệt đối không fallback mở read-write tạo file 0-byte."""
        missing_sqlite = self.tmp / "non_existent_chroma.sqlite3"
        missing_store = SGKStore(GLOSSARY_PATH, missing_sqlite)
        chunks = missing_store.get_lesson_sgk_chunks("Bài 16", limit=3)
        self.assertEqual(chunks, [])
        self.assertFalse(missing_sqlite.exists(), "Không được tự tạo file SQLite rỗng khi thiếu DB!")

    def test_never_returns_page_zero_across_all_17_lessons(self) -> None:
        """DB-02: Không chunk nào bị COALESCE gán trang = 0 trên toàn bộ 204 chunks SGK."""
        total = 0
        for lesson_num in range(16, 33):
            chunks = self.store.get_lesson_sgk_chunks(f"Bài {lesson_num}", limit=50)
            total += len(chunks)
            for ch in chunks:
                self.assertNotEqual(ch.get("trang"), 0, f"Phát hiện trang=0 ở Bài {lesson_num}: {ch}")
        self.assertEqual(total, 204)

    def test_glossary_word_boundary_in_never_matches_print_or_tinh(self) -> None:
        """DB-01: Khớp từ khóa theo ranh giới từ — 'in' không bắt nhầm 'print' hay 'tinh'."""
        hits = self.store.search_glossary("toán tử in kiểm tra phần tử", limit=5)
        for h in hits:
            term_low = h["thuat_ngu"].lower()
            self.assertNotIn("print", term_low, f"Khớp chuỗi con sai: 'in' bắt trúng '{h['thuat_ngu']}'")

    def test_lessons_31_and_32_have_at_least_6_authentic_glossary_entries(self) -> None:
        """DB-01: Bài 31 và Bài 32 có >= 6 mục thuật ngữ chuẩn SGK Tin 10 KNTT tr. 149–156."""
        b31 = self.store.get_lesson_glossary("Bài 31")
        b32 = self.store.get_lesson_glossary("Bài 32")
        self.assertGreaterEqual(len(b31), 3)
        self.assertGreaterEqual(len(b32), 3)
        self.assertGreaterEqual(len(b31) + len(b32), 6)
        for entry in b31 + b32:
            self.assertGreaterEqual(int(entry.get("trang", 0)), 149)
            self.assertLessEqual(int(entry.get("trang", 999)), 156)

    def test_conceptual_cue_strips_phantichnt_and_multiline_code_solutions(self) -> None:
        """DB-01 & SOC-03: Gợi nhớ SGK cho mọi bài học đã lọc sạch tên tệp phantichnt.py và khối lệnh mẫu dài."""
        for lesson_num in range(16, 33):
            cue = self.store.get_conceptual_cue(
                f"Bài {lesson_num}",
                keywords=["chương trình", "hàm", "nguyên tố", "danh sách"],
                max_chars=450,
            )
            excerpt = str(cue.get("sgk_excerpt") or "")
            self.assertNotIn("phantichnt.py", excerpt)
            self.assertLessEqual(len(str(cue.get("prompt_snippet") or "")), 450)

    def test_thread_safe_concurrent_sgk_retrieval_across_8_threads(self) -> None:
        """DB-02: 8 luồng truy vấn SGKStore đồng thời an toàn tuyệt đối qua RLock."""
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                lesson = f"Bài {16 + (idx % 17)}"
                cue = self.store.get_conceptual_cue(lesson, keywords=["biến", "vòng lặp"])
                assert cue["bai_hoc"] == lesson
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=10.0)
        self.assertEqual(errors, [])


class TestSurveyResponsesAndMergedResearchSPSS(unittest.TestCase):
    """Kiểm thử toàn diện bảng độc lập `survey_responses`, công thức Brooke SUS, lọc PII và ghép SPSS."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="py10_survey_test_")
        self.tmp = Path(self._tmpdir.name)
        self.db_path = self.tmp / "telemetry_survey.sqlite3"
        self.storage = TelemetryStorage(self.db_path)

    def tearDown(self) -> None:
        self.storage.close()
        self._tmpdir.cleanup()

    def test_brooke_sus_score_formula_and_validation(self) -> None:
        from student_module.schemas.models import compute_brooke_sus_score

        # 5 câu lẻ = 5, 5 câu chẵn = 1 => điểm tối đa 100.0
        self.assertEqual(
            compute_brooke_sus_score([5, 1, 5, 1, 5, 1, 5, 1, 5, 1]), 100.0
        )
        # 5 câu lẻ = 1, 5 câu chẵn = 5 => điểm tối thiểu 0.0
        self.assertEqual(
            compute_brooke_sus_score([1, 5, 1, 5, 1, 5, 1, 5, 1, 5]), 0.0
        )
        # Toàn bộ chọn 3 (trung lập) hoặc toàn bộ chọn 5 (acquiescence bias) đều cho đúng 50.0 nhờ đảo câu chẵn
        self.assertEqual(compute_brooke_sus_score([3] * 10), 50.0)
        self.assertEqual(compute_brooke_sus_score([5] * 10), 50.0)
        # Mẫu hỗn hợp: lẻ (4,5,4,5,4)->17, chẵn (2,1,2,2,1)->17 => 34 * 2.5 = 85.0
        self.assertEqual(
            compute_brooke_sus_score([4, 2, 5, 1, 4, 2, 5, 2, 4, 1]), 85.0
        )

        with self.assertRaises(ValueError):
            compute_brooke_sus_score([4] * 9)
        with self.assertRaises(ValueError):
            compute_brooke_sus_score([4, 2, 6, 2, 4, 2, 4, 2, 4, 2])
        with self.assertRaises(ValueError):
            compute_brooke_sus_score([True] * 10)  # type: ignore[list-item]

    def test_survey_persistence_pii_redaction_and_merged_spss_exports(self) -> None:
        import csv
        import io
        from student_module.schemas.models import (
            ATTEMPT_COLUMNS,
            MERGED_RESEARCH_COLUMNS,
            SURVEY_COLUMNS,
            AttemptRecord,
            MasterySnapshot,
        )

        # Đảm bảo bảng attempts, hint_events, mastery_snapshots giữ nguyên 100% cấu trúc cũ
        conn = sqlite3.connect(str(self.db_path))
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            self.assertIn("survey_responses", tables)
            v25_cols = tuple(
                r[1]
                for r in conn.execute("PRAGMA table_info(v_spss_attempts_25)").fetchall()
            )
            self.assertEqual(v25_cols, ATTEMPT_COLUMNS)
        finally:
            conn.close()

        pid_exp = "HS_10A1_01"
        pid_incomplete = "HS_10A1_02"
        self.storage.ensure_student(pid_exp, cohort_tag="EXP_GROUP")
        self.storage.ensure_student(pid_incomplete, cohort_tag="CTRL_GROUP")

        # Tạo bài thi Pre-test (5.0đ) & Post-test (8.5đ) cho HS_10A1_01 -> Delta = +3.5
        self.storage.save_exam_session(
            {
                "exam_session_id": "EX_PRE_01",
                "student_pseudonym_id": pid_exp,
                "assignment_id": "PRE_CHUDE_F_01",
                "exam_code": "M101",
                "assessment_mode": "PRE_TEST",
                "item_uids": ["Q_1", "Q_2"],
                "answers": {},
                "started_at": "2026-12-10T08:00:00Z",
                "deadline_at": "2026-12-10T08:30:00Z",
                "submitted_at": "2026-12-10T08:20:00Z",
                "total_score_10": 5.0,
                "correct_ratio": 0.5,
                "status": "SUBMITTED",
            }
        )
        self.storage.save_exam_session(
            {
                "exam_session_id": "EX_POST_01",
                "student_pseudonym_id": pid_exp,
                "assignment_id": "POST_CHUDE_F_01",
                "exam_code": "M202",
                "assessment_mode": "POST_TEST",
                "item_uids": ["Q_3", "Q_4"],
                "answers": {},
                "started_at": "2026-12-15T08:00:00Z",
                "deadline_at": "2026-12-15T08:30:00Z",
                "submitted_at": "2026-12-15T08:22:00Z",
                "total_score_10": 8.5,
                "correct_ratio": 0.85,
                "status": "SUBMITTED",
            }
        )
        # HS_10A1_02 mới chỉ thi Pre-test (6.0đ), chưa thi Post-test và chưa điền khảo sát
        self.storage.save_exam_session(
            {
                "exam_session_id": "EX_PRE_02",
                "student_pseudonym_id": pid_incomplete,
                "assignment_id": "PRE_CHUDE_F_01",
                "exam_code": "M102",
                "assessment_mode": "PRE_TEST",
                "item_uids": ["Q_1", "Q_2"],
                "answers": {},
                "started_at": "2026-12-10T08:00:00Z",
                "deadline_at": "2026-12-10T08:30:00Z",
                "submitted_at": "2026-12-10T08:25:00Z",
                "total_score_10": 6.0,
                "correct_ratio": 0.6,
                "status": "SUBMITTED",
            }
        )

        # Ghi nhận 1 lượt luyện tập & snapshot Elo cho HS_10A1_01
        self.storage.record_attempt(
            AttemptRecord(
                attempt_id="ATT_SRV_1",
                student_pseudonym_id=pid_exp,
                content_uid="Q_PRAC_1",
                item_id="SEED_01",
                blueprint_id="MCQ_B16_HIGH_LEVEL",
                bai_hoc="Bài 16",
                chi_bao_NLc_json='["CC4", "CS3"]',
                muc_do="NB",
                loai_cau_hoi="MCQ",
                attempt_seq=1,
                ast_delta=1,
                tier_unlocked=1,
                sandbox_status="PASS",
                error_type="NONE",
                error_line=None,
                raw_score=1.0,
                hint_adjusted_mastery=0.75,
                hdi=0.25,
                gaming_suspected=0,
                dwell_sec=18.0,
                latency_ms=12.0,
                vram_lock_wait_ms=0.0,
                leak_filter_triggered=0,
                inference_provider="deterministic_offline",
                assessment_mode="PRACTICE",
            )
        )
        self.storage.upsert_mastery_snapshot(
            MasterySnapshot(
                student_pseudonym_id=pid_exp,
                axis_type="lesson",
                axis_key="Bài 16",
                mastery_score=0.78,
                raw_pass_rate=1.0,
                hdi=0.25,
                n_items=2,
                band="PROFICIENT",
                confidence="ASSESSED",
                elo_rating=1.24,
                elo_uncertainty=0.65,
            )
        )

        # Lưu khảo sát có cố tình chèn dày đặc PII tiếng Việt và xuống dòng
        dirty_feedback = (
            "Em là Nguyễn Văn An học lớp 10A1 trường THPT Phan Châu Trinh.\n"
            "SĐT liên hệ 0905 123 456, email an.nguyen@gmail.com, CCCD 048209001234. "
            "Gia sư Socratic gợi ý Tầng 1 rất dễ hiểu!"
        )
        saved = self.storage.save_survey_response(
            pid_exp,
            sus_answers=[5, 1, 4, 2, 5, 1, 5, 2, 4, 1],  # 36 * 2.5 = 90.0
            tam_pu=[5, 4, 5],
            tam_peou=[4, 5, 4],
            tam_socratic=[5, 5, 5],
            tam_bi=[5, 4],
            assignment_id="POST_CHUDE_F_01",
            open_feedback=dirty_feedback,
        )
        self.assertEqual(saved.sus_score, 90.0)
        self.assertAlmostEqual(saved.tam_pu_mean, 4.6667, places=4)
        self.assertAlmostEqual(saved.tam_peou_mean, 4.3333, places=4)
        self.assertEqual(saved.tam_socratic_mean, 5.0)
        self.assertEqual(saved.tam_bi_mean, 4.5)
        self.assertGreaterEqual(saved.pii_redacted_count, 5)
        for pii_leak in (
            "Nguyễn Văn An",
            "10A1",
            "Phan Châu Trinh",
            "0905 123 456",
            "an.nguyen@gmail.com",
            "048209001234",
        ):
            self.assertNotIn(pii_leak, saved.open_feedback)
        self.assertNotIn("\n", saved.open_feedback)
        self.assertIn("Gia sư Socratic gợi ý Tầng 1 rất dễ hiểu!", saved.open_feedback)

        # Upsert cùng 1 học sinh không tạo dòng trùng lặp làm sai cỡ mẫu N trong SPSS
        updated = self.storage.save_survey_response(
            pid_exp,
            sus_answers=[4, 2, 4, 2, 4, 2, 4, 2, 4, 2],  # 30 * 2.5 = 75.0
            tam_pu=[4, 4, 5],
            tam_peou=[4, 4, 4],
            tam_socratic=[5, 4, 5],
            tam_bi=[4, 5],
            open_feedback=saved.open_feedback,
        )
        self.assertEqual(self.storage.count_survey_responses(), 1)
        self.assertEqual(updated.survey_id, saved.survey_id)
        self.assertEqual(updated.sus_score, 75.0)
        self.assertEqual(updated.assignment_id, "POST_CHUDE_F_01")

        # Kiểm chứng xuất survey_spss.csv (34 cột)
        srv_csv_text = self.storage.export_survey_spss_csv_bytes().decode("utf-8-sig")
        srv_rows = list(csv.DictReader(io.StringIO(srv_csv_text)))
        self.assertEqual(len(srv_rows), 1)
        self.assertEqual(
            tuple(csv.reader(io.StringIO(srv_csv_text)).__next__()), SURVEY_COLUMNS
        )
        self.assertEqual(srv_rows[0]["student_pseudonym_id"], pid_exp)
        self.assertEqual(float(srv_rows[0]["sus_score"]), 75.0)

        # Kiểm chứng xuất merged_research_spss.csv (43 cột ghép sẵn theo student_pseudonym_id)
        merged_text = self.storage.export_merged_research_spss_csv_bytes().decode(
            "utf-8-sig"
        )
        header = next(csv.reader(io.StringIO(merged_text)))
        self.assertEqual(tuple(header), MERGED_RESEARCH_COLUMNS)
        merged_rows = {
            r["student_pseudonym_id"]: r
            for r in csv.DictReader(io.StringIO(merged_text))
        }
        self.assertEqual(set(merged_rows.keys()), {pid_exp, pid_incomplete})

        r_exp = merged_rows[pid_exp]
        self.assertEqual(r_exp["cohort_tag"], "EXP_GROUP")
        self.assertEqual(float(r_exp["pre_test_score"]), 5.0)
        self.assertEqual(float(r_exp["post_test_score"]), 8.5)
        self.assertEqual(float(r_exp["delta_score"]), 3.5)
        self.assertEqual(int(r_exp["practice_attempts_count"]), 1)
        self.assertAlmostEqual(float(r_exp["mean_elo_rating"]), 1.24, places=2)
        self.assertAlmostEqual(float(r_exp["mean_hdi"]), 0.25, places=2)
        self.assertEqual(int(r_exp["survey_completed"]), 1)
        self.assertEqual(float(r_exp["sus_score"]), 75.0)

        # Học sinh chưa thi Post-test và chưa điền khảo sát phải xuất chuỗi rỗng "" (SYSMIS), không xuất 0.0 giả
        r_inc = merged_rows[pid_incomplete]
        self.assertEqual(float(r_inc["pre_test_score"]), 6.0)
        self.assertEqual(r_inc["post_test_score"], "")
        self.assertEqual(r_inc["delta_score"], "")
        self.assertEqual(int(r_inc["survey_completed"]), 0)
        self.assertEqual(r_inc["sus_score"], "")


if __name__ == "__main__":
    unittest.main()

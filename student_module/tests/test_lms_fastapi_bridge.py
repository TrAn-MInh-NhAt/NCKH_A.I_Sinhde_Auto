# -*- coding: utf-8 -*-
"""
Bộ kiểm thử tích hợp toàn diện FastAPI LMS <-> Student Module <-> Core Neuro-Symbolic
(`student_module/tests/test_lms_fastapi_bridge.py`).

Bao phủ 12 nhóm kiểm định bắt buộc:
1. Migration tự động an toàn trên `lms.db` schema cũ (0% mất dữ liệu đề thi/tài khoản).
2. Chặn tuyệt đối RCE vượt ngục `match-case __globals__` trên cả 3 cổng chạy code + cho phép `global` Bài 28.
3. Xóa bỏ nhánh chấm điểm ảo `test_cases == [] -> 100%` + Anti-Gaming Cap `<= 20%` cho hardcode print.
4. Chấm tự động chuẩn xác 36/36 blueprints `ESSAY_CODE` qua `PoolBuildOracle` + `AutoGrader` (cả trong phòng thi).
5. Máy trạng thái Gia sư Socratic `S0–S6` qua REST API: 0% rò rỉ `SecretEnvelope`, khóa `Bài 31 + MCQ`,
   `Attempt-Gating` chặn xin gợi ý sớm / văn xuôi / ping-pong `A -> B -> A`, đồng bộ `PracticeLog` & `Transfer Task`.
6. Dashboard Pelánek Elo 2 chiều (`Bài 16–32 × NLc`), `PrerequisiteDAG`, `60/20/20`, khảo sát `SUS/TAM`
   và xuất 3 bảng CSV SPSS giả danh chuẩn Điều 20 NĐ 13/2023/NĐ-CP (0% PII).
7. Khóa lộ đáp án giữa các lượt thi khi `used_attempts < max_attempts` & ánh xạ 1 lượt nhãn đảo phương án.
8. Cờ `Secure` cookie động qua HTTPS Proxy, chặn Cross-Teacher IDOR, chống CSV Formula Injection,
   bảo vệ role `TEACHER/ADMIN` khi nhập CSV và trần upload `MAX_UPLOAD_BYTES`.
9. Luồng Giáo viên HITL: `Approve`, `Quick Edit` đo khoảng cách Levenshtein + `review_dwell_sec`,
   `Reject` bắt buộc gắn mã `Error Taxonomy` 5 nhóm lỗi và thống kê `/api/exams/hitl-analytics`.
10. Dữ liệu `seed.py` chuẩn cú pháp Python lớp 10 (0 List Comprehension) & 3 Preset ma trận pháp quy.
11. Kiểm thử cô lập tiến trình con cho `core/` (vá `TypeError` `validator.py`, đồng bộ 3 cổng `C1..C3`,
    chặn SSRF `base_url`, mở khóa `Cloud Fallback` trên `HTTP 401/404/429`, tẩy PII `PayloadRedactor`,
    cờ `use_glossary` & vòng lặp `Agentic Query-Rewrite / Insufficient-Evidence Refusal`).
12. Kiểm thử cô lập tiến trình con cho `experiments/run_ablation.py` (chống tự chấm đồng nhất thức `T01`
    trong `_evaluate_independent_external_oracle` và kiểm định thống kê `Cochran's Q`, `McNemar`,
    `Friedman`, `Wilcoxon` + `Holm-Bonferroni`).
"""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("LMS_DISABLE_TUNNEL", "1")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

REPO_ROOT = Path(__file__).resolve().parents[2]
LMS_DIR = REPO_ROOT / "lms"
for _p in (REPO_ROOT, LMS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import backend.config as lms_config
from backend.auth import hash_password
from backend.code_grader import grade_code_submission
from backend.core_adapter import build_specs_from_preset
from backend.database import get_db, init_db
from backend.job_queue import core_item_to_question_fields
from backend.main import app as fastapi_app
from backend.models import Assignment, ClassRoom, Exam, PracticeLog, Question, StudyLesson, User
from backend.routers.student_router import _remap_mcq_explanation_labels
from backend.seed import seed_initial_data
from student_module.api.lms_bridge_router import (
    _FORBIDDEN_SECRET_KEYS,
    reset_lms_student_bridge_for_tests,
)
from student_module.config import StudentModuleConfig, load_config
from student_module.sandbox.ast_gate import SecurityASTGate


RCE_MATCH_CASE_PAYLOAD = (
    "Obj = int.mro()[1]\n"
    "f = __builtins__['__import__']\n"
    "match f:\n"
    "    case Obj(__globals__=g):\n"
    "        print('PWNED')\n"
)


def _find_forbidden_keys(obj, path: str = "root") -> list[str]:
    found: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k) in _FORBIDDEN_SECRET_KEYS:
                found.append(f"{path}.{k}")
            found.extend(_find_forbidden_keys(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            found.extend(_find_forbidden_keys(item, f"{path}[{idx}]"))
    return found


class TestLMSFastAPIBridgeIntegration(unittest.TestCase):
    """Kiểm thử tích hợp đầu-cuối trên FastAPI TestClient và CSDL SQLite cô lập tạm thời."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="tinhoc10_lms_bridge_test_")
        cls.tmp_path = Path(cls._tmpdir.name)

        cls.lms_db_path = cls.tmp_path / "test_lms.db"
        cls.test_engine = create_engine(
            f"sqlite:///{cls.lms_db_path.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )
        cls.TestSessionLocal = sessionmaker(
            bind=cls.test_engine, autocommit=False, autoflush=False, class_=Session
        )
        init_db(cls.test_engine)
        with cls.TestSessionLocal() as db:
            seed_initial_data(db)

        cls.stu_cfg = load_config(
            repo_root=REPO_ROOT,
            environ={
                "STUDENT_DATA_DIR": str(cls.tmp_path / "stu_runtime"),
                "STUDENT_INFERENCE_MODE": "deterministic",
                "RATE_LIMIT_PER_MIN": "200",
            },
        )
        cls.bridge = reset_lms_student_bridge_for_tests(cls.stu_cfg)

        def _override_get_db():
            db = cls.TestSessionLocal()
            try:
                yield db
            finally:
                db.close()

        fastapi_app.dependency_overrides[get_db] = _override_get_db

    @classmethod
    def tearDownClass(cls) -> None:
        fastapi_app.dependency_overrides.pop(get_db, None)
        reset_lms_student_bridge_for_tests(None)
        cls.test_engine.dispose()
        try:
            cls._tmpdir.cleanup()
        except OSError:
            pass

    @staticmethod
    def _make_client():
        class _NoLifespanClient:
            def __init__(self) -> None:
                self.client = TestClient(fastapi_app)

            def __enter__(self) -> TestClient:
                return self.client

            def __exit__(self, exc_type, exc, tb) -> None:
                self.client.cookies.clear()

        return _NoLifespanClient()

    def _login(self, client: TestClient, email: str, password: str, headers: dict | None = None):
        resp = client.post(
            "/api/auth/login",
            json={"email": email, "password": password},
            headers=headers or {},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp

    def test_01_legacy_lms_db_migration_preserves_all_existing_data(self) -> None:
        legacy_db_file = self.tmp_path / "legacy_nhat_machine.db"
        raw_conn = sqlite3.connect(str(legacy_db_file))
        try:
            raw_conn.executescript(
                """
                CREATE TABLE classes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name VARCHAR(80) NOT NULL,
                    grade VARCHAR(20) DEFAULT '10',
                    join_code VARCHAR(24) UNIQUE NOT NULL,
                    teacher_id INTEGER,
                    academic_year VARCHAR(30) DEFAULT '2025-2026',
                    created_at DATETIME
                );
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name VARCHAR(120) NOT NULL,
                    email VARCHAR(160) UNIQUE NOT NULL,
                    student_code VARCHAR(40),
                    password_hash VARCHAR(255) NOT NULL,
                    role VARCHAR(20) DEFAULT 'STUDENT',
                    class_id INTEGER,
                    created_at DATETIME,
                    is_active BOOLEAN DEFAULT 1
                );
                CREATE TABLE exams (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title VARCHAR(200) NOT NULL,
                    code VARCHAR(40) UNIQUE NOT NULL,
                    duration_min INTEGER DEFAULT 45,
                    total_points FLOAT DEFAULT 10.0,
                    matrix_json TEXT DEFAULT '{}',
                    engine_used VARCHAR(160) DEFAULT 'Local Ollama: llama3.2_tinhoc10',
                    status VARCHAR(20) DEFAULT 'PUBLISHED',
                    teacher_id INTEGER,
                    created_at DATETIME
                );
                CREATE TABLE questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    exam_id INTEGER NOT NULL,
                    order_index INTEGER DEFAULT 1,
                    lesson VARCHAR(80) DEFAULT 'Bài 19',
                    q_type VARCHAR(20) DEFAULT 'MCQ',
                    cognitive_level VARCHAR(10) DEFAULT 'TH',
                    nlc_codes VARCHAR(120) DEFAULT 'CC4',
                    rubric_json TEXT DEFAULT '{}',
                    points FLOAT DEFAULT 0.25,
                    stem_html TEXT NOT NULL,
                    code_snippet TEXT DEFAULT '',
                    options_json TEXT DEFAULT '{}',
                    correct_answer_json TEXT DEFAULT '{}',
                    explanation TEXT DEFAULT '',
                    sgk_evidence TEXT DEFAULT '',
                    test_cases_json TEXT DEFAULT '[]'
                );
                INSERT INTO users (id, full_name, email, password_hash, role, created_at)
                VALUES (1, 'GV Cũ Máy Anh Nhật', 'teacher_old@ued.vn', 'hash123', 'TEACHER', '2026-01-01 08:00:00');
                INSERT INTO exams (id, title, code, teacher_id, created_at)
                VALUES (10, 'Đề Kiểm Tra Cũ Đang Có Sẵn', 'OLD-001', 1, '2026-01-01 08:00:00');
                INSERT INTO questions (id, exam_id, q_type, stem_html)
                VALUES
                    (101, 10, 'MCQ', 'Câu hỏi cũ số 1'),
                    (102, 10, 'TRUE_FALSE', 'Câu hỏi cũ số 2');
                """
            )
            raw_conn.commit()
        finally:
            raw_conn.close()

        legacy_engine = create_engine(
            f"sqlite:///{legacy_db_file.as_posix()}",
            connect_args={"check_same_thread": False},
            future=True,
        )
        try:
            added_first = init_db(legacy_engine)
            self.assertEqual(
                set(added_first),
                {
                    "questions.review_status",
                    "questions.reject_reason",
                    "questions.edit_distance",
                    "questions.review_dwell_sec",
                    "questions.ai_draft_snapshot_json",
                },
            )
            added_second = init_db(legacy_engine)
            self.assertEqual(added_second, [])

            LegacySession = sessionmaker(bind=legacy_engine, future=True)
            with LegacySession() as db:
                u = db.query(User).filter(User.id == 1).first()
                self.assertIsNotNone(u)
                self.assertEqual(u.full_name, "GV Cũ Máy Anh Nhật")
                ex = db.query(Exam).filter(Exam.id == 10).first()
                self.assertIsNotNone(ex)
                self.assertEqual(ex.title, "Đề Kiểm Tra Cũ Đang Có Sẵn")
                qs = db.query(Question).filter(Question.exam_id == 10).order_by(Question.id).all()
                self.assertEqual(len(qs), 2)
                self.assertEqual(qs[0].stem_html, "Câu hỏi cũ số 1")
                self.assertEqual(qs[0].review_status, "CHO_DUYET")
                self.assertEqual(qs[0].edit_distance, 0)
        finally:
            legacy_engine.dispose()

    def test_02_rce_match_case_dunder_globals_blocked_and_bai28_global_allowed(self) -> None:
        rce_grade = grade_code_submission(
            RCE_MATCH_CASE_PAYLOAD,
            [{"input": "", "expected_output": "PWNED"}],
            max_points=1.0,
        )
        self.assertEqual(rce_grade["score"], 0.0)
        self.assertEqual(rce_grade["status"], "SECURITY_BLOCKED")

        with self._make_client() as client:
            self._login(client, "hs01@tinhoc10.edu.vn", "Student@123")

            r_study = client.post("/api/study/run-code", json={"code": RCE_MATCH_CASE_PAYLOAD, "stdin": ""})
            self.assertEqual(r_study.status_code, 200)
            self.assertFalse(r_study.json()["ok"])
            self.assertEqual(r_study.json()["status"], "SECURITY_BLOCKED")

            r_soc = client.post("/api/socratic/sandbox/run", json={"code": RCE_MATCH_CASE_PAYLOAD, "stdin": ""})
            self.assertEqual(r_soc.status_code, 200)
            self.assertFalse(r_soc.json()["ok"])
            self.assertEqual(r_soc.json()["status"], "SECURITY_BLOCKED")

            # Bài 28: từ khóa `global` chuẩn SGK Tin học 10 trang 138 phải chạy thành công
            bai28_code = "dem = 10\ndef cong_them():\n    global dem\n    dem = dem + 5\ncong_them()\nprint(dem)\n"
            r_b28 = client.post("/api/study/run-code", json={"code": bai28_code, "stdin": ""})
            self.assertEqual(r_b28.status_code, 200)
            self.assertTrue(r_b28.json()["ok"], r_b28.json())
            self.assertEqual(r_b28.json()["stdout"].strip(), "15")

            # Kiểm tra cổng run-code trong phòng thi (trên bài giao đang mở)
            assigns = client.get("/api/student/assignments").json()["assignments"]
            open_assign = next(a for a in assigns if a["state"] == "OPEN")
            att = client.post(f"/api/student/assignments/{open_assign['id']}/start").json()
            r_exam_rce = client.post(
                f"/api/student/attempts/{att['attempt_id']}/run-code",
                json={"code": RCE_MATCH_CASE_PAYLOAD, "stdin": ""},
            )
            self.assertEqual(r_exam_rce.status_code, 200)
            self.assertFalse(r_exam_rce.json()["ok"])
            self.assertEqual(r_exam_rce.json()["status"], "SECURITY_BLOCKED")

    def test_03_empty_test_cases_never_awards_free_full_points_and_caps_hardcode(self) -> None:
        empty_res = grade_code_submission("x = 1", [], max_points=1.0)
        self.assertEqual(empty_res["score"], 0.0)
        self.assertEqual(empty_res["status"], "MANUAL_GRADING_REQUIRED")

        legacy_cases = [
            {"input": "4", "expected_output": "16"},
            {"input": "5", "expected_output": "25"},
            {"input": "6", "expected_output": "36"},
            {"input": "7", "expected_output": "49"},
        ]
        good_res = grade_code_submission("n = int(input())\nprint(n * n)", legacy_cases, max_points=1.0)
        self.assertEqual(good_res["score"], 1.0)
        self.assertEqual(good_res["passed"], 4)

        hardcode_res = grade_code_submission("print(16)", legacy_cases, max_points=1.0)
        self.assertLessEqual(hardcode_res["score"], 0.20)
        self.assertTrue(hardcode_res.get("anti_gaming_capped"))

    def test_04_all_36_essay_code_blueprints_grade_100pct_and_reject_spoof(self) -> None:
        from core import symbolic_engine

        registry = symbolic_engine._build_registry()
        essay_entries: list[tuple[int, str, dict]] = []
        for (lesson_num, q_type), fns in sorted(registry.items()):
            if q_type != "ESSAY_CODE":
                continue
            for fn in fns:
                built = fn()
                bp_id = str(built.get("blueprint_id", "")).strip()
                essay_entries.append((lesson_num, bp_id, built))

        self.assertEqual(len(essay_entries), 36)

        for idx, (lesson_num, bp_id, built) in enumerate(essay_entries, 1):
            raw_item = {
                "bai_hoc": built.get("bai_hoc") or f"Bài {lesson_num}",
                "loai_cau_hoi": "ESSAY_CODE",
                "muc_do": built.get("muc_do") or "VD",
                "blueprint_id": bp_id,
                "chi_bao_NLc": [{"ma": "CC4"}, {"ma": "CS1"}],
                "question_json": built["question_json"],
            }
            fields = core_item_to_question_fields(raw_item, order_index=idx)
            self.assertEqual(fields["nlc_codes"], "CC4,CS1")
            tc_bundle = json.loads(fields["test_cases_json"])
            self.assertIsInstance(tc_bundle, list, f"Blueprint {bp_id} chưa gắn Oracle list!")
            self.assertGreaterEqual(len(tc_bundle), 6)
            self.assertIn(tc_bundle[0].get("grading_mode"), ("function_call", "legacy_var_override"))
            vis_tcs = [t for t in tc_bundle if not t.get("is_hidden", False)]
            hid_tcs = [t for t in tc_bundle if t.get("is_hidden", False)]
            self.assertGreaterEqual(len(vis_tcs), 2)
            self.assertGreaterEqual(len(hid_tcs), 4)

            ans_payload = json.loads(fields["correct_answer_json"])
            sample_solution = ans_payload["sample_code"]
            full_grade = grade_code_submission(sample_solution, tc_bundle, max_points=1.0)
            self.assertEqual(
                full_grade["score"],
                1.0,
                f"Blueprint {bp_id} không đạt 1.0 điểm với đáp án mẫu: {full_grade}",
            )

            spoof_grade = grade_code_submission("x = 1", tc_bundle, max_points=1.0)
            self.assertFalse(spoof_grade["ok"], f"Blueprint {bp_id} đánh PASS cho x = 1: {spoof_grade}")
            self.assertLess(spoof_grade["passed"], spoof_grade["total"])
            self.assertLessEqual(
                spoof_grade["score"],
                0.20,
                f"Blueprint {bp_id} vượt trần Anti-Gaming Cap 0.20 cho x = 1: {spoof_grade}",
            )

    def test_05_socratic_s0_to_s6_zero_secret_leak_attempt_gating_and_transfer(self) -> None:
        with self._make_client() as client:
            self._login(client, "hs01@tinhoc10.edu.vn", "Student@123")

            cat = client.get("/api/socratic/catalog")
            self.assertEqual(cat.status_code, 200)
            self.assertEqual(len(cat.json()["lessons"]), 17)

            # 0% tráo ngầm Bài 31 + MCQ -> Bài 26; đồng thời từ chối bài học ngoài phạm vi (HTTP 400)
            r_b31_mcq = client.post(
                "/api/socratic/session/start",
                json={"lesson_code": "Bài 31", "q_type": "MCQ", "cognitive_level": "TH"},
            )
            self.assertEqual(r_b31_mcq.status_code, 200, r_b31_mcq.text)
            self.assertEqual(r_b31_mcq.json()["item"]["bai_hoc"], "Bài 31")

            r_b31_study = client.post(
                "/api/study/practice/question",
                params={"lesson_code": "Bài 31", "q_type": "MCQ", "cognitive_level": "TH"},
            )
            self.assertEqual(r_b31_study.status_code, 200, r_b31_study.text)
            self.assertEqual(r_b31_study.json()["lesson"], "Bài 31")
            self.assertEqual(_find_forbidden_keys(r_b31_study.json()), [])

            r_bad_study_scope = client.post(
                "/api/study/practice/question",
                params={"lesson_code": "Bài 99", "q_type": "MCQ", "cognitive_level": "TH"},
            )
            self.assertEqual(r_bad_study_scope.status_code, 400)

            r_bad_scope = client.post(
                "/api/socratic/session/start",
                json={"lesson_code": "Bài 99", "q_type": "MCQ", "cognitive_level": "TH"},
            )
            self.assertEqual(r_bad_scope.status_code, 400)

            # Kiểm tra trích dẫn SGK Bài 19 sạch nhiễu OCR "6DL"
            r_les19 = client.get("/api/study/lessons/Bài 19?include_sgk=true")
            self.assertEqual(r_les19.status_code, 200)
            for snip in r_les19.json().get("sgk_snippets", []):
                self.assertNotIn("6DL", snip.get("content", ""))

            # Bắt đầu phiên Socratic ESSAY_CODE Bài 26
            r_start = client.post(
                "/api/socratic/session/start",
                json={"lesson_code": "Bài 26", "q_type": "ESSAY_CODE", "cognitive_level": "TH"},
            )
            self.assertEqual(r_start.status_code, 200, r_start.text)
            start_data = r_start.json()
            self.assertEqual(_find_forbidden_keys(start_data), [])
            self.assertEqual(start_data["item"]["bai_hoc"], "Bài 26")
            self.assertEqual(start_data["session"]["state"], "S0_UNATTEMPTED")
            uid = start_data["item"]["content_uid"]

            # 1) Xin gợi ý Tầng 1 trước khi nộp bài -> bị chặn HTTP 400 (Attempt-Gating)
            r_h_early = client.post("/api/socratic/session/hint", json={"content_uid": uid, "target_tier": 1})
            self.assertEqual(r_h_early.status_code, 400)

            # 2) Nộp văn xuôi không phải code -> Attempt-Gating từ chối mở gợi ý
            r_prose = client.post(
                "/api/socratic/session/submit",
                json={"content_uid": uid, "submission": "em không biết làm giúp em giải bài này", "dwell_sec": 3.0},
            )
            self.assertEqual(r_prose.status_code, 200)
            self.assertTrue(r_prose.json()["gate_rejected"])
            self.assertFalse(r_prose.json()["ui_hints"]["can_hint_tier1"])

            # 3) Nộp code Python sai thật lần 1 -> mở khóa Gợi ý Tầng 1
            code_try_1 = "a = 1\nb = 2\nprint(a - b)\n"
            r_sub1 = client.post(
                "/api/socratic/session/submit",
                json={"content_uid": uid, "submission": code_try_1, "dwell_sec": 8.0},
            )
            self.assertEqual(r_sub1.status_code, 200)
            self.assertEqual(_find_forbidden_keys(r_sub1.json()), [])
            self.assertTrue(r_sub1.json()["ui_hints"]["can_hint_tier1"])

            r_h1 = client.post("/api/socratic/session/hint", json={"content_uid": uid, "target_tier": 1})
            self.assertEqual(r_h1.status_code, 200, r_h1.text)
            self.assertEqual(r_h1.json()["session"]["state"], "S2_TIER1_SHOWN")
            self.assertNotIn("6DL", r_h1.json()["hint_message"]["text"])
            self.assertEqual(_find_forbidden_keys(r_h1.json()), [])

            # 4) Xin gợi ý Tầng 2 ngay khi chưa sửa code -> bị chặn HTTP 400
            r_h2_early = client.post("/api/socratic/session/hint", json={"content_uid": uid, "target_tier": 2})
            self.assertEqual(r_h2_early.status_code, 400)

            # 5) Nộp code khác lần 2 -> mở gợi ý Tầng 2 (S4_TIER2_SHOWN) + hỏi đáp khái niệm SGK
            code_try_2 = "def ham_thu(x):\n    return x - 999\nprint(ham_thu(5))\n"
            r_sub2 = client.post(
                "/api/socratic/session/submit",
                json={"content_uid": uid, "submission": code_try_2, "dwell_sec": 9.0},
            )
            self.assertEqual(r_sub2.status_code, 200)
            self.assertTrue(r_sub2.json()["ui_hints"]["can_hint_tier2"])

            r_h2 = client.post("/api/socratic/session/hint", json={"content_uid": uid, "target_tier": 2})
            self.assertEqual(r_h2.status_code, 200)
            self.assertEqual(r_h2.json()["session"]["state"], "S4_TIER2_SHOWN")

            r_ask = client.post(
                "/api/socratic/session/ask-concept",
                json={"content_uid": uid, "question_text": "Từ khóa def trong Python dùng để làm gì?"},
            )
            self.assertEqual(r_ask.status_code, 200, r_ask.text)
            self.assertTrue(len(r_ask.json()["hint_message"]["text"]) >= 15)

            # 6) Thử lách luật ping-pong A -> B -> A (nộp lại đúng code_try_1 cũ) -> bị chặn mở Tầng 3
            r_pingpong = client.post(
                "/api/socratic/session/submit",
                json={"content_uid": uid, "submission": code_try_1, "dwell_sec": 4.0},
            )
            self.assertEqual(r_pingpong.status_code, 200)
            self.assertTrue(r_pingpong.json()["gate_rejected"])
            self.assertFalse(r_pingpong.json()["ui_hints"]["can_hint_tier3"])

            # 7) Nộp code mới hoàn toàn lần 3 -> mở Gợi ý Tầng 3 (S6_TIER3_VERIFIED_REVEAL) + Bài tập tương đương
            code_try_3 = "def ham_thu_ba(x, y):\n    kq = x * y - 777\n    return kq\nprint(ham_thu_ba(2, 3))\n"
            r_sub3 = client.post(
                "/api/socratic/session/submit",
                json={"content_uid": uid, "submission": code_try_3, "dwell_sec": 10.0},
            )
            self.assertEqual(r_sub3.status_code, 200)
            self.assertTrue(r_sub3.json()["ui_hints"]["can_hint_tier3"])

            r_h3 = client.post("/api/socratic/session/hint", json={"content_uid": uid, "target_tier": 3})
            self.assertEqual(r_h3.status_code, 200)
            self.assertEqual(r_h3.json()["session"]["state"], "S6_TIER3_VERIFIED_REVEAL")
            self.assertTrue(r_h3.json()["session"]["transfer_required"])

            r_tr = client.post(
                "/api/socratic/session/transfer",
                json={"content_uid": uid, "start_immediately": True},
            )
            self.assertEqual(r_tr.status_code, 200, r_tr.text)
            tr_item = r_tr.json()["item"]
            self.assertEqual(tr_item["bai_hoc"], "Bài 26")
            self.assertNotEqual(tr_item["content_uid"], uid)
            self.assertEqual(_find_forbidden_keys(r_tr.json()), [])

            # Kiểm tra đồng bộ PracticeLog sang lms.db
            with self.TestSessionLocal() as db:
                logs_cnt = db.query(PracticeLog).filter(PracticeLog.lesson_code == "Bài 26").count()
                self.assertGreaterEqual(logs_cnt, 3)

    def test_06_adaptive_pelanek_elo_dashboard_sus_tam_and_nd13_spss_export(self) -> None:
        with self._make_client() as client:
            self._login(client, "hs01@tinhoc10.edu.vn", "Student@123")

            # Ghi nhận 2 câu ESSAY_CODE khác nhau đều làm sai ở Bài 22 (force_new=True -> n_items == 2 -> ASSESSED)
            # để kích hoạt Pelánek Elo gap (<60%) + duyệt ngược PrerequisiteDAG (Bài 18, Bài 20 -> Bài 22)
            for idx in range(2):
                r_st = client.post(
                    "/api/socratic/session/start",
                    json={"lesson_code": "Bài 22", "q_type": "ESSAY_CODE", "force_new": True},
                )
                self.assertEqual(r_st.status_code, 200, r_st.text)
                st_q = r_st.json()
                client.post(
                    "/api/socratic/session/submit",
                    json={
                        "content_uid": st_q["item"]["content_uid"],
                        "submission": f"x = {idx}\nprint(x - 99999)\n",
                        "dwell_sec": 6.0,
                    },
                )

            dash = client.get("/api/socratic/adaptive/dashboard")
            self.assertEqual(dash.status_code, 200, dash.text)
            d_json = dash.json()
            self.assertRegex(d_json["pseudonym_id"], r"^HS_C\d+_\d{4}$")
            self.assertEqual(len(d_json["lesson_heatmap"]), 17)
            self.assertEqual(len(d_json["nlc_heatmap"]), 6)
            self.assertGreaterEqual(len(d_json["weak_lessons"]), 1)
            self.assertIsInstance(d_json["weak_lessons"][0]["snapshot"], dict)
            self.assertIn("recommendation_plan", d_json)

            r_srv = client.post(
                "/api/socratic/survey/submit",
                json={
                    "sus_answers": [5, 2, 5, 1, 5, 2, 4, 2, 5, 2],
                    "tam_pu": [5, 5, 4],
                    "tam_peou": [5, 4, 5],
                    "tam_socratic": [5, 5, 5],
                    "tam_bi": [5, 4],
                    "cohort_tag": "THPT_10_PILOT",
                    "open_feedback": "Em tên là Nguyễn Văn An, lớp 10A1, SĐT 0912345678, email an.nguyen@thpt.edu.vn thấy gợi ý rất dễ hiểu!",
                },
            )
            self.assertEqual(r_srv.status_code, 200, r_srv.text)
            self.assertGreater(r_srv.json()["sus_score"], 60.0)

        with self._make_client() as admin_client:
            self._login(admin_client, "admin@tinhoc10.edu.vn", "Admin@123")
            for kind, expected_cols in (("attempts", 29), ("survey", 34), ("merged", 43)):
                exp_resp = admin_client.get(f"/api/socratic/admin/export/{kind}")
                self.assertEqual(exp_resp.status_code, 200, exp_resp.text)
                csv_text = exp_resp.content.decode("utf-8-sig")
                for forbidden_pii in ("Nguyễn Văn An", "0912345678", "an.nguyen@thpt.edu.vn", "hs01@tinhoc10.edu.vn"):
                    self.assertNotIn(forbidden_pii, csv_text)
                reader = list(csv.reader(io.StringIO(csv_text)))
                self.assertGreaterEqual(len(reader), 2)
                self.assertEqual(len(reader[0]), expected_cols)

    def test_07_multi_attempt_exam_lock_shuffled_explanation_and_oracle_exam_grading(self) -> None:
        # 1) Kiểm chứng ánh xạ nhãn đảo phương án 1 lượt (không bị lỗi đảo kép A->B->A)
        remapped = _remap_mcq_explanation_labels(
            "Đáp án A đúng vì x = 10, còn phương án B sai vì thiếu bước lặp.",
            {"A": "B", "B": "A", "C": "C", "D": "D"},
        )
        self.assertIn("Đáp án B đúng", remapped)
        self.assertIn("phương án A sai", remapped)

        # 2) Bổ sung 1 câu ESSAY_CODE có Oracle test cases vào đề thi để kiểm chứng phòng thi & chấm điểm
        from core import symbolic_engine

        reg = symbolic_engine._build_registry()
        sample_fn = next(fns[0] for (_ln, qt), fns in sorted(reg.items()) if qt == "ESSAY_CODE")
        bp_built = sample_fn()
        q_fields = core_item_to_question_fields(
            {
                "bai_hoc": bp_built.get("bai_hoc") or "Bài 20",
                "loai_cau_hoi": "ESSAY_CODE",
                "muc_do": bp_built.get("muc_do") or "VD",
                "blueprint_id": bp_built.get("blueprint_id", ""),
                "question_json": bp_built["question_json"],
            },
            order_index=99,
        )

        with self.TestSessionLocal() as db:
            cls_room = db.query(ClassRoom).first()
            exam = db.query(Exam).first()
            oracle_q = Question(exam_id=exam.id, **q_fields)
            db.add(oracle_q)
            db.flush()
            oracle_qid = oracle_q.id

            multi_assign = Assignment(
                exam_id=exam.id,
                class_id=cls_room.id,
                title="Bài thi 2 lượt kiểm thử chống lộ đáp án",
                open_at=datetime.utcnow() - timedelta(minutes=10),
                close_at=datetime.utcnow() + timedelta(days=2),
                duration_min=45,
                max_attempts=2,
                shuffle_questions=False,
                shuffle_options=True,
                show_result_mode="IMMEDIATE",
            )
            db.add(multi_assign)
            db.commit()
            assign_id = multi_assign.id

        with self._make_client() as client:
            self._login(client, "hs02@tinhoc10.edu.vn", "Student@123")

            att1 = client.post(f"/api/student/assignments/{assign_id}/start").json()
            paper1 = client.get(f"/api/student/attempts/{att1['attempt_id']}").json()
            oracle_paper_q = next(q for q in paper1["questions"] if q["question_id"] == oracle_qid)
            self.assertGreaterEqual(len(oracle_paper_q["public_test_cases"]), 2)

            # Chạy thử code mẫu trên câu Oracle ESSAY_CODE ngay trong phòng thi
            sample_sol = json.loads(q_fields["correct_answer_json"])["sample_code"]
            r_run_pub = client.post(
                f"/api/student/attempts/{att1['attempt_id']}/run-code",
                json={"question_id": oracle_qid, "code": sample_sol, "stdin": ""},
            )
            self.assertEqual(r_run_pub.status_code, 200, r_run_pub.text)
            self.assertTrue(r_run_pub.json()["ok"])

            sub1 = client.post(f"/api/student/attempts/{att1['attempt_id']}/submit", json={"answers": []})
            self.assertEqual(sub1.status_code, 200)

            res1 = client.get(f"/api/student/attempts/{att1['attempt_id']}/result").json()
            self.assertFalse(res1["can_show_detail"])
            self.assertTrue(res1["has_remaining_attempts"])
            for item in res1["items"]:
                self.assertNotIn("correct_answer", item)
                self.assertIsNone(item["is_correct"])
                self.assertIsNone(item["earned_score"])

            # Nộp nốt lượt 2 -> hết lượt (2/2) -> cho phép mở đáp án và lời giải
            att2 = client.post(f"/api/student/assignments/{assign_id}/start").json()
            sub2 = client.post(
                f"/api/student/attempts/{att2['attempt_id']}/submit",
                json={"answers": [{"question_id": oracle_qid, "answer": {"code": sample_sol}}]},
            )
            self.assertEqual(sub2.status_code, 200)

            res2 = client.get(f"/api/student/attempts/{att2['attempt_id']}/result").json()
            self.assertTrue(res2["can_show_detail"])
            self.assertFalse(res2["has_remaining_attempts"])
            self.assertTrue(any("correct_answer" in it for it in res2["items"]))

    def test_08_auth_cookie_secure_idor_csv_injection_role_guard_and_upload_cap(self) -> None:
        with self.TestSessionLocal() as db:
            if not db.query(User).filter(User.email == "teacher2@tinhoc10.edu.vn").first():
                db.add(
                    User(
                        email="teacher2@tinhoc10.edu.vn",
                        full_name="Giáo viên Thứ Hai",
                        password_hash=hash_password("Teacher2@123"),
                        role="TEACHER",
                        is_active=True,
                    )
                )
                db.commit()
            exam1 = db.query(Exam).first()
            cls1 = db.query(ClassRoom).first()
            exam1_id, cls1_id = exam1.id, cls1.id

        # 1) Cookie Secure động theo X-Forwarded-Proto
        with self._make_client() as c_http:
            r_local = self._login(c_http, "hs01@tinhoc10.edu.vn", "Student@123")
            set_cookie_local = r_local.headers.get("set-cookie", "")
            self.assertNotIn("Secure", set_cookie_local)

        with self._make_client() as c_https:
            r_tunnel = self._login(
                c_https,
                "hs01@tinhoc10.edu.vn",
                "Student@123",
                headers={"X-Forwarded-Proto": "https"},
            )
            set_cookie_https = r_tunnel.headers.get("set-cookie", "")
            self.assertIn("Secure", set_cookie_https)

        # 2) Chặn Cross-Teacher IDOR (Teacher 2 không được xem/xóa đề hay lớp của Teacher 1)
        with self._make_client() as t2_client:
            self._login(t2_client, "teacher2@tinhoc10.edu.vn", "Teacher2@123")
            self.assertEqual(t2_client.get(f"/api/exams/{exam1_id}").status_code, 403)
            self.assertEqual(t2_client.delete(f"/api/exams/{exam1_id}").status_code, 403)
            self.assertEqual(t2_client.get(f"/api/teacher/classes/{cls1_id}/students").status_code, 403)

        # 3) CSV Formula Injection + bảo vệ tài khoản ADMIN/TEACHER + trần upload
        with self._make_client() as t1_client:
            self._login(t1_client, "gv.tinhoc@tinhoc10.edu.vn", "Teacher@123")
            csv_payload = (
                "full_name,email,student_code,password\n"
                "=CMD|' /C calc'!A0,csv_inj_student@tinhoc10.edu.vn,+BADCODE,Pass@123\n"
                "Hacker Overwrite Admin,admin@tinhoc10.edu.vn,HS_HACK,Hacked@123\n"
            ).encode("utf-8")
            r_imp = t1_client.post(
                f"/api/teacher/classes/{cls1_id}/import-students",
                files={"file": ("students.csv", csv_payload, "text/csv")},
            )
            self.assertEqual(r_imp.status_code, 200, r_imp.text)
            self.assertEqual(r_imp.json()["created"], 1)
            self.assertGreaterEqual(r_imp.json().get("skipped_non_student", 0), 1)

            with self.TestSessionLocal() as db:
                inj_u = db.query(User).filter(User.email == "csv_inj_student@tinhoc10.edu.vn").first()
                self.assertIsNotNone(inj_u)
                self.assertTrue(inj_u.full_name.startswith("'="))
                self.assertTrue((inj_u.student_code or "").startswith("'+"))
                admin_u = db.query(User).filter(User.email == "admin@tinhoc10.edu.vn").first()
                self.assertEqual(admin_u.role, "ADMIN")
                self.assertNotEqual(admin_u.full_name, "Hacker Overwrite Admin")

            orig_cap = lms_config.MAX_UPLOAD_BYTES
            import backend.routers.teacher_router as tr_mod
            tr_orig_cap = tr_mod.MAX_UPLOAD_BYTES
            try:
                tr_mod.MAX_UPLOAD_BYTES = 64
                r_big = t1_client.post(
                    f"/api/teacher/classes/{cls1_id}/import-students",
                    files={"file": ("big.csv", b"a" * 200, "text/csv")},
                )
                self.assertEqual(r_big.status_code, 413)
            finally:
                lms_config.MAX_UPLOAD_BYTES = orig_cap
                tr_mod.MAX_UPLOAD_BYTES = tr_orig_cap

    def test_09_teacher_hitl_approve_edit_levenshtein_dwell_and_reject_taxonomy(self) -> None:
        with self._make_client() as client:
            self._login(client, "gv.tinhoc@tinhoc10.edu.vn", "Teacher@123")
            exams = client.get("/api/exams").json()["exams"]
            exam_id = exams[0]["id"]
            detail = client.get(f"/api/exams/{exam_id}").json()
            q0 = detail["questions"][0]
            q1 = detail["questions"][1]
            q2 = detail["questions"][2]

            # Sửa nhanh câu q0 -> đo khoảng cách chỉnh sửa Levenshtein > 0 + dwell time
            r_edit = client.patch(
                f"/api/exams/{exam_id}/questions/{q0['id']}",
                json={
                    "stem_html": q0["stem_html"] + " (Đã hiệu đính thuật ngữ chuẩn SGK)",
                    "review_dwell_sec": 12.4,
                },
            )
            self.assertEqual(r_edit.status_code, 200, r_edit.text)
            self.assertEqual(r_edit.json()["question"]["review_status"], "REVISE")
            self.assertGreater(r_edit.json()["question"]["edit_distance"], 0)
            self.assertGreaterEqual(r_edit.json()["question"]["review_dwell_sec"], 12.4)

            # Từ chối thiếu mã lỗi -> HTTP 400
            r_rej_bad = client.post(
                f"/api/exams/{exam_id}/questions/{q1['id']}/review",
                json={"action": "REJECT", "reject_reason": "", "review_dwell_sec": 5.0},
            )
            self.assertEqual(r_rej_bad.status_code, 400)

            # Từ chối kèm mã Error Taxonomy hợp lệ -> HTTP 200
            r_rej_ok = client.post(
                f"/api/exams/{exam_id}/questions/{q1['id']}/review",
                json={
                    "action": "REJECT",
                    "reject_reason": "COGNITIVE_MATRIX_MISMATCH",
                    "review_dwell_sec": 6.5,
                },
            )
            self.assertEqual(r_rej_ok.status_code, 200, r_rej_ok.text)
            self.assertEqual(r_rej_ok.json()["question"]["review_status"], "REJECT")
            self.assertEqual(r_rej_ok.json()["question"]["reject_reason"], "COGNITIVE_MATRIX_MISMATCH")

            # Duyệt trực tiếp q2 -> DA_DUYET
            r_app = client.post(
                f"/api/exams/{exam_id}/questions/{q2['id']}/review",
                json={"action": "APPROVE", "review_dwell_sec": 3.0},
            )
            self.assertEqual(r_app.status_code, 200, r_app.text)
            self.assertEqual(r_app.json()["question"]["review_status"], "DA_DUYET")

            analytics = client.get("/api/exams/hitl-analytics")
            self.assertEqual(analytics.status_code, 200, analytics.text)
            a_json = analytics.json()
            self.assertGreaterEqual(a_json["approved_count"], 1)
            self.assertGreaterEqual(a_json["revised_count"], 1)
            self.assertGreaterEqual(a_json["rejected_count"], 1)
            self.assertGreaterEqual(a_json["reject_taxonomy_counts"]["COGNITIVE_MATRIX_MISMATCH"], 1)

    def test_10_seed_grade10_compliance_and_3_legal_matrix_presets(self) -> None:
        gate = SecurityASTGate()
        with self.TestSessionLocal() as db:
            lessons_in_db = db.query(StudyLesson).all()
            self.assertEqual(len(lessons_in_db), 17)
            for sl in lessons_in_db:
                if (sl.sample_code or "").strip():
                    insp = gate.inspect(sl.sample_code, allowed_imports=("math", "random"), allow_global=True)
                    self.assertTrue(insp.ok, f"StudyLesson {sl.lesson_code} vượt cấp: {insp.violations}")
            seeded_qs = db.query(Question).all()
            self.assertGreaterEqual(len(seeded_qs), 16)
            for sq in seeded_qs:
                if (sq.code_snippet or "").strip():
                    insp = gate.inspect(sq.code_snippet, allowed_imports=("math", "random"), allow_global=True)
                    self.assertTrue(insp.ok, f"Question {sq.id} code_snippet vượt cấp: {insp.violations}")
                ans_obj = json.loads(sq.correct_answer_json or "{}")
                if isinstance(ans_obj, dict) and ans_obj.get("sample_code"):
                    insp = gate.inspect(ans_obj["sample_code"], allowed_imports=("math", "random"), allow_global=True)
                    self.assertTrue(insp.ok, f"Question {sq.id} sample_code vượt cấp: {insp.violations}")

        for preset_key, exp_cnt, exp_dur in (("45p", 19, 45), ("15p", 8, 15), ("tn_thpt", 28, 50)):
            specs, pts, dur = build_specs_from_preset(preset_key)
            self.assertEqual(len(specs), exp_cnt, f"Preset {preset_key} sai số câu: {len(specs)}")
            self.assertEqual(dur, exp_dur)
            self.assertIsNotNone(pts)
            total_pts = sum(float(pts[sp["loai_cau_hoi"]]) for sp in specs)
            self.assertAlmostEqual(total_pts, 10.0, places=2)

    def test_11_core_validator_ssrf_cloud_fallback_and_agentic_retriever_isolated(self) -> None:
        """Chạy kiểm thử `core.*` trong subprocess riêng để giữ 0% chromadb/langchain_community trên sys.modules cha."""
        script = r"""
import json, os, sys
from unittest.mock import patch

os.environ["CLOUD_MIN_INTERVAL_SEC"] = "0.0"
os.environ["CLOUD_RETRY_BACKOFF_SCALE"] = "0.01"

from core.validator import reverse_verify_dynamic_question
from core.retriever import InsufficientEvidenceError, retrieve_evidence_package
import core.generator as gen

# 1) Kiểm tra vá TypeError thiếu `loai` tại validator.py & nhãn C1..C3 chuẩn Mẫu 2 §5.2.2
ev = retrieve_evidence_package("Bài 19", "MCQ", use_glossary=True)
assert ev["use_glossary"] is True and len(ev["glossary_terms"]) >= 1
for ch in ev["sgk_chunks"]:
    assert "6DL" not in ch["content"]

ev_no_glo = retrieve_evidence_package("Bài 19", "MCQ", use_glossary=False)
assert ev_no_glo["use_glossary"] is False and ev_no_glo["glossary_terms"] == []
assert "THUẬT NGỮ CHUẨN SGK" not in ev_no_glo["formatted_context"]

# Out-of-scope refusal
for bad_args in (("Bài 10", "MCQ", "", True), ("Bài 19", "MCQ", "Lập trình hướng đối tượng class kế thừa", True)):
    raised = False
    try:
        retrieve_evidence_package(bad_args[0], bad_args[1], chu_de_chi_tiet=bad_args[2], strict_refusal=bad_args[3])
    except InsufficientEvidenceError:
        raised = True
    assert raised, f"Không từ chối truy vấn ngoài phạm vi: {bad_args}"

# Agentic Query-Rewrite trên truy vấn hẹp
ev_rw = retrieve_evidence_package("Bài 20", "MCQ", chu_de_chi_tiet="zzzz_khai_niem_hiem_khong_trung")
assert ev_rw["agentic_trace"]["rewrite_count"] >= 1
assert len(ev_rw["sgk_chunks"]) >= 1

q_no_codemau = {
    "cau_hoi": "Cho đoạn chương trình sau:\n```python\nx = 7\nif x > 5:\n    print('Lon')\nelse:\n    print('Nho')\n```\nKết quả in ra màn hình là gì?",
    "A": "Nho",
    "B": "Lon",
    "C": "7",
    "D": "5",
    "dap_an": "A",
    "giai_thich": "Vì x = 7 lớn hơn 5 nên nhánh if được thực hiện và in ra Lon.",
    "trich_dan_sgk": ev["sgk_chunks"][0]["content"][:120],
}
rv = reverse_verify_dynamic_question(q_no_codemau, loai_cau_hoi="MCQ", evidence_package=ev, muc_do="TH")
assert rv["sandbox_verified"] is True
assert rv["question_json"]["dap_an"] == "B"
r9 = rv["validation_result"]["rubric_9_criteria"]
for gate_key in ("C1_DapAn_ChinhXac", "C2_BamSat_Nguon_SGK", "C3_TinhDonTri_KhongMoHo"):
    assert gate_key in r9 and r9[gate_key]["cong_bat_buoc"] is True

# 2) Chặn SSRF trên Base URL Cloud API
for unsafe_url in (
    "http://api.openai.com/v1",
    "https://127.0.0.1:11434/v1",
    "https://localhost/v1",
    "https://169.254.169.254/latest/meta-data",
    "https://192.168.1.1/v1",
    "https://[::1]/v1",
):
    blocked = False
    try:
        gen.validate_safe_public_https_url(unsafe_url)
    except gen.SSRFBlockedError:
        blocked = True
    assert blocked, f"SSRF không chặn URL nguy hiểm: {unsafe_url}"

assert gen.validate_safe_public_https_url("https://generativelanguage.googleapis.com/v1beta/openai/") == "https://generativelanguage.googleapis.com/v1beta/openai"

# 3) Cloud Fallback mở khóa cho HTTP 401/404/429 khi fallback_local=True + ẩn API key + lọc PII
class DummyHTTPError(Exception):
    def __init__(self, status_code, msg="Auth/Quota error sk-SUPERSECRETKEY123456"):
        super().__init__(msg)
        self.status_code = status_code

class FakeCompletions:
    def __init__(self, status_code):
        self.status_code = status_code
        self.calls = 0
    def create(self, **kwargs):
        self.calls += 1
        user_msgs = json.dumps(kwargs.get("messages", []), ensure_ascii=False)
        assert "0912345678" not in user_msgs, "PII số điện thoại rò rỉ lên Cloud API!"
        assert "an.pii@thpt.edu.vn" not in user_msgs, "PII email rò rỉ lên Cloud API!"
        raise DummyHTTPError(self.status_code)

class FakeClient:
    def __init__(self, status_code):
        self.chat = type("Chat", (), {"completions": FakeCompletions(status_code)})()

for code in (401, 404, 429):
    fake_client = FakeClient(code)
    with patch.object(gen, "_make_openai_client", return_value=fake_client), \
         patch.object(gen, "call_ollama_json", return_value='{"giai_thich": "Giải thích chuẩn SGK từ Local Ollama.", "trich_dan_sgk": ""}'):
        cloud_cfg_fb = {
            "backend": "cloud",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key": "sk-SUPERSECRETKEY123456",
            "model_id": "gemini-2.5-flash",
            "fallback_local": True,
        }
        raw_out, prov, used_fb, lbl = gen._invoke_llm_routed(
            "Soạn câu hỏi cho HS: Nguyễn Văn An, SĐT 0912345678, email an.pii@thpt.edu.vn",
            cloud_cfg_fb,
            temperature=0.15,
            num_predict=150,
        )
        assert used_fb is True and prov == "local_ollama_fallback"
        if code == 429:
            assert fake_client.chat.completions.calls == 4  # 1 lần gốc + 3 vòng backoff

        # Khi fallback_local=False -> phải báo lỗi và ẩn tuyệt đối API key
        cloud_cfg_nofb = dict(cloud_cfg_fb, fallback_local=False)
        err_caught = ""
        try:
            gen._invoke_llm_routed("Test no fallback", cloud_cfg_nofb, temperature=0.15, num_predict=120)
        except RuntimeError as exc:
            err_caught = str(exc)
        assert err_caught and "SUPERSECRETKEY" not in err_caught

# 4) Chuẩn hóa chi_bao_NLc về list[str] trong _generate_batch_dynamic (dùng mẫu MCQ đọc code + code_mau tất định)
ev17 = retrieve_evidence_package("Bài 17", "MCQ", use_glossary=True)
code_b17 = "\n".join(["m = 3", "n = 6", "tong = m + n", "print(tong)"])
skel17 = {
    "slot_index": 1,
    "cau_hoi": "Cho đoạn chương trình Python sau:\n" + code_b17 + "\nKết quả in ra màn hình sau khi thực hiện chương trình trên là gì?",
    "code_mau": code_b17,
    "A": "9",
    "B": "18",
    "C": "36",
    "D": "3",
    "dap_an": "A",
    "giai_thich": "Trong Python, lệnh gán m = 3 và n = 6 rồi tính tong = m + n = 9 nên lệnh print(tong) in ra 9.",
    "trich_dan_sgk": ev17["sgk_chunks"][0]["content"].splitlines()[0][:120],
}
batch_item_json = json.dumps({"items": [skel17]}, ensure_ascii=False)
with patch.object(gen, "call_ollama_json", return_value=batch_item_json):
    bres = gen._generate_batch_dynamic(
        [{"slot_index": 1, "bai_hoc": "Bài 17", "loai_cau_hoi": "MCQ", "muc_do": "NB", "chi_bao_NLc": [{"ma": "CC1"}, {"ma": "CS1"}]}],
        {"backend": "ollama"},
        part_evidences=[ev17],
    )
    assert len(bres["items"]) == 1, f"failed_slots={bres['failed_slots']}"
    assert bres["items"][0]["chi_bao_NLc"] == ["CC1", "CS1"]

print("SUBPROCESS_CORE_TESTS_OK")
"""
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("SUBPROCESS_CORE_TESTS_OK", proc.stdout)
        self.assertNotIn("chromadb", sys.modules)
        self.assertNotIn("langchain_community", sys.modules)

    def test_12_external_oracle_anti_tautology_and_ablation_statistics_isolated(self) -> None:
        """Kiểm chứng External Oracle bắt được đáp án sai T01 và kiểm định thống kê suy diễn chính xác."""
        script = r"""
from experiments.run_ablation import (
    _evaluate_independent_external_oracle,
    cochrans_q_test,
    compute_ablation_statistical_tests,
    compute_descriptive_stats,
    friedman_chisquare_test,
    holm_bonferroni_adjust,
    mcnemar_exact_test,
    wilcoxon_signed_rank_test,
)

# 1) Bắt buộc đánh trượt câu T01 Config_4 có đáp án sai (7 % 2 == 0 -> khai báo 'Chan' thay vì 'Le')
t01_wrong = {
    "cau_hoi": "Cho đoạn lệnh sau:\n```python\nso = 7\nif so % 2 == 0:\n    print('Chan')\nelse:\n    print('Le')\n```\nKết quả in ra màn hình là gì?",
    "A": "Chan",
    "B": "Le",
    "C": "7",
    "D": "0",
    "dap_an": "A",
    "giai_thich": "7 chia 2 dư 1 nên in ra Le.",
    "trich_dan_sgk": "Câu lệnh rẽ nhánh if-else kiểm tra điều kiện lôgic.",
}
assert _evaluate_independent_external_oracle(t01_wrong, "MCQ", "Bài 19", muc_do="TH") is False

t01_right = dict(t01_wrong, dap_an="B")
assert _evaluate_independent_external_oracle(t01_right, "MCQ", "Bài 19", muc_do="TH") is True

# 2) Kiểm định thống kê Cochran's Q, Exact McNemar, Friedman, Exact Wilcoxon & Holm-Bonferroni
bin_mat = [[0, 0, 0, 1, 1] for _ in range(10)] + [[1, 0, 1, 1, 1] for _ in range(2)]
cq = cochrans_q_test(bin_mat)
assert cq["df"] == 4 and cq["q_stat"] > 20.0 and cq["p_value"] < 0.001

mc = mcnemar_exact_test([0] * 10 + [1, 1], [1] * 12)
assert mc["discordant_pairs"] == 10 and abs(mc["p_value"] - (2.0 * (0.5 ** 10))) < 1e-6

score_mat = [[0.30, 0.35, 0.40, 0.65, 0.98] for _ in range(12)]
fr = friedman_chisquare_test(score_mat)
assert fr["df"] == 4 and fr["chi2_stat"] > 40.0 and fr["kendalls_w"] > 0.9 and fr["p_value"] < 0.0001

wx = wilcoxon_signed_rank_test([0.35 + 0.01 * i for i in range(12)], [0.95 + 0.002 * i for i in range(12)])
assert wx["n_nonzero"] == 12 and wx["w_stat"] == 0.0 and wx["p_value"] < 0.001

adj = holm_bonferroni_adjust([0.001, 0.02, 0.04, 0.50])
assert adj == [0.004, 0.06, 0.08, 0.5]

desc = compute_descriptive_stats([1.0, 2.0, 3.0, 4.0, 5.0])
assert desc["mean"] == 3.0 and desc["median"] == 3.0 and desc["iqr"] == 2.0 and desc["sd"] > 1.5

rows = []
cfgs = ["Config_1_LLM_Only", "Config_2_Naive_RAG", "Config_3_RAG_Glossary", "Config_4_Full_Agentic_RAG", "Config_5_NeuroSymbolic_v3"]
for idx in range(1, 13):
    for j, c in enumerate(cfgs):
        rows.append({
            "Task_ID": f"T{idx:02d}",
            "Config": c,
            "External_Oracle_Pass": (j == 4 or (j == 3 and idx <= 7) or (j < 3 and idx <= 3)),
            "Rule_Pass": (j == 4 or idx <= 5),
            "Fuzzy_Score": 0.35 + 0.14 * j,
            "Latency_Sec": 8.0 - 0.5 * j,
        })
full_stats = compute_ablation_statistical_tests(rows, cfgs)
assert full_stats["n_complete_tasks"] == 12
assert len(full_stats["pairwise_vs_target"]) == 4
assert full_stats["pairwise_vs_target"][0]["mcnemar_external_oracle"]["p_holm"] < 0.05
assert full_stats["pairwise_vs_target"][0]["wilcoxon_fuzzy_score"]["p_holm"] < 0.01

print("SUBPROCESS_ABLATION_STATS_OK")
"""
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("SUBPROCESS_ABLATION_STATS_OK", proc.stdout)

    def test_13_active_final_attempt_locks_previous_result_and_nlc_summary(self) -> None:
        """Chặn lỗ hổng xem đáp án của Lượt 1 trong khi Lượt cuối (2/2) vẫn đang IN_PROGRESS."""
        with self.TestSessionLocal() as db:
            cls_room = db.query(ClassRoom).first()
            exam = db.query(Exam).first()
            active_lock_assign = Assignment(
                exam_id=exam.id,
                class_id=cls_room.id,
                title="Bài thi kiểm thử khóa đáp án khi lượt cuối đang làm",
                open_at=datetime.utcnow() - timedelta(minutes=10),
                close_at=datetime.utcnow() + timedelta(days=2),
                duration_min=45,
                max_attempts=2,
                shuffle_questions=False,
                shuffle_options=True,
                show_result_mode="IMMEDIATE",
            )
            db.add(active_lock_assign)
            db.commit()
            assign_id = active_lock_assign.id

        with self._make_client() as client:
            self._login(client, "hs03@tinhoc10.edu.vn", "Student@123")
            att1 = client.post(f"/api/student/assignments/{assign_id}/start").json()
            sub1 = client.post(f"/api/student/attempts/{att1['attempt_id']}/submit", json={"answers": []})
            self.assertEqual(sub1.status_code, 200)

            # Mở lượt 2/2 (IN_PROGRESS) nhưng CHƯA nộp -> truy vấn lại kết quả lượt 1 phải bị khóa tuyệt đối!
            att2 = client.post(f"/api/student/assignments/{assign_id}/start").json()
            self.assertIn("attempt_id", att2)
            self.assertNotEqual(att2["attempt_id"], att1["attempt_id"])

            res1_during_att2 = client.get(f"/api/student/attempts/{att1['attempt_id']}/result").json()
            self.assertFalse(res1_during_att2["can_show_detail"])
            self.assertTrue(res1_during_att2["has_remaining_attempts"])
            self.assertEqual(res1_during_att2["used_attempts"], 1)
            self.assertEqual(res1_during_att2["nlc_summary"], [])
            for item in res1_during_att2["items"]:
                self.assertNotIn("correct_answer", item)
                self.assertNotIn("explanation", item)
                self.assertIsNone(item["is_correct"])
                self.assertIsNone(item["earned_score"])

            # Sau khi nộp xong lượt 2/2 -> không còn lượt IN_PROGRESS và đã dùng đủ 2/2 lượt -> mở chi tiết
            sub2 = client.post(f"/api/student/attempts/{att2['attempt_id']}/submit", json={"answers": []})
            self.assertEqual(sub2.status_code, 200)
            res1_after_att2 = client.get(f"/api/student/attempts/{att1['attempt_id']}/result").json()
            self.assertTrue(res1_after_att2["can_show_detail"])
            self.assertFalse(res1_after_att2["has_remaining_attempts"])
            self.assertEqual(res1_after_att2["used_attempts"], 2)
            self.assertTrue(any("correct_answer" in it for it in res1_after_att2["items"]))
            self.assertGreaterEqual(len(res1_after_att2["nlc_summary"]), 1)

    def test_14_cross_teacher_idor_all_endpoints_newline_csv_and_server_login_html_strip(self) -> None:
        """Kiểm định chặn Cross-Teacher IDOR trên toàn bộ 7 endpoint, CSV `\\n=` và lọc HTML `/login` qua Tunnel."""
        from backend.models import Attempt
        from backend.routers.teacher_router import _sanitize_spreadsheet_cell

        # 1) Chặn CSV Formula Injection với ký tự xuống dòng dẫn đầu `\n=CMD...`
        self.assertTrue(str(_sanitize_spreadsheet_cell("\n=CMD|' /C calc'!A0")).startswith("'"))
        self.assertTrue(str(_sanitize_spreadsheet_cell("  \t\r\n+SUM(A1:A2)")).startswith("'"))

        with self.TestSessionLocal() as db:
            t2 = db.query(User).filter(User.email == "teacher2@tinhoc10.edu.vn").first()
            if not t2:
                t2 = User(
                    email="teacher2@tinhoc10.edu.vn",
                    full_name="Giáo viên Thứ Hai",
                    password_hash=hash_password("Teacher2@123"),
                    role="TEACHER",
                    is_active=True,
                )
                db.add(t2)
                db.flush()
            cls2 = db.query(ClassRoom).filter(ClassRoom.teacher_id == t2.id).first()
            if not cls2:
                cls2 = ClassRoom(
                    name="10A9_GV2",
                    grade="10",
                    join_code="GV2A9",
                    teacher_id=t2.id,
                    academic_year="2025-2026",
                )
                db.add(cls2)
                db.flush()
            cls2_id = cls2.id
            exam1 = db.query(Exam).filter(Exam.teacher_id != t2.id).first()
            assign1 = db.query(Assignment).first()
            att1 = db.query(Attempt).filter(Attempt.assignment_id == assign1.id).first()
            db.commit()
            exam1_id = exam1.id
            assign1_id = assign1.id
            att1_id = att1.id if att1 else None

        # Nếu chưa có bài nộp mẫu trên assign1 thì tạo 1 lượt nộp từ hs01
        if att1_id is None:
            with self._make_client() as stu_client:
                self._login(stu_client, "hs01@tinhoc10.edu.vn", "Student@123")
                st_att = stu_client.post(f"/api/student/assignments/{assign1_id}/start").json()
                stu_client.post(f"/api/student/attempts/{st_att['attempt_id']}/submit", json={"answers": []})
                att1_id = st_att["attempt_id"]

        with self._make_client() as t2_client:
            # 2) Kiểm chứng lọc HTML `/login` phía máy chủ:
            #    - Localhost giữ đủ 3 nút (Admin@123, Teacher@123, Student@123)
            #    - Domain công cộng (*.trycloudflare.com hoặc có CF-Connecting-IP) xóa sạch Admin@123 & Teacher@123 khỏi HTML source!
            r_local_login = t2_client.get("/login", headers={"Host": "127.0.0.1:8000"})
            self.assertEqual(r_local_login.status_code, 200)
            self.assertIn("Admin@123", r_local_login.text)
            self.assertIn("Teacher@123", r_local_login.text)
            self.assertIn("Student@123", r_local_login.text)

            r_tunnel_login = t2_client.get(
                "/login",
                headers={"Host": "demo-ued.trycloudflare.com", "CF-Connecting-IP": "203.0.113.10"},
            )
            self.assertEqual(r_tunnel_login.status_code, 200)
            self.assertNotIn("Admin@123", r_tunnel_login.text)
            self.assertNotIn("Teacher@123", r_tunnel_login.text)
            self.assertNotIn("admin@tinhoc10.edu.vn", r_tunnel_login.text)
            self.assertNotIn('<button type="button" class="btn btn-sm" data-demo-role="ADMIN"', r_tunnel_login.text)
            self.assertNotIn('<button type="button" class="btn btn-sm" data-demo-role="TEACHER"', r_tunnel_login.text)
            self.assertIn("Student@123", r_tunnel_login.text)

            # 3) Đăng nhập Giáo viên 2 và kiểm chứng chặn toàn bộ 7 bề mặt Cross-Teacher IDOR
            self._login(t2_client, "teacher2@tinhoc10.edu.vn", "Teacher2@123")

            r_steal_exam = t2_client.post(
                "/api/teacher/assignments",
                json={
                    "exam_id": exam1_id,
                    "class_id": cls2_id,
                    "title": "Giao trái phép đề của GV1",
                    "open_at": (datetime.utcnow() - timedelta(minutes=5)).isoformat(),
                    "close_at": (datetime.utcnow() + timedelta(days=1)).isoformat(),
                    "duration_min": 45,
                    "max_attempts": 1,
                    "shuffle_questions": True,
                    "shuffle_options": True,
                    "show_result_mode": "AFTER_CLOSE",
                },
            )
            self.assertEqual(r_steal_exam.status_code, 403, r_steal_exam.text)

            r_list_assign = t2_client.get("/api/teacher/assignments").json()
            leaked_ids = [a["id"] for a in r_list_assign["assignments"] if a["id"] == assign1_id]
            self.assertEqual(leaked_ids, [])

            r_dash = t2_client.get("/api/teacher/dashboard").json()
            dash_open_ids = [a["id"] for a in r_dash["open_assignments"] if a["id"] == assign1_id]
            self.assertEqual(dash_open_ids, [])
            dash_att_ids = [s["attempt_id"] for s in r_dash["recent_submissions"] if s["attempt_id"] == att1_id]
            self.assertEqual(dash_att_ids, [])

            self.assertEqual(t2_client.get(f"/api/teacher/assignments/{assign1_id}/submissions").status_code, 403)
            self.assertEqual(t2_client.get(f"/api/teacher/attempts/{att1_id}").status_code, 403)
            self.assertEqual(t2_client.get(f"/api/teacher/assignments/{assign1_id}/analytics").status_code, 403)
            self.assertEqual(t2_client.get(f"/api/teacher/assignments/{assign1_id}/export?fmt=csv").status_code, 403)

    def test_15_sync_ssrf_gate_single_test_antigaming_and_frontend_cleanliness(self) -> None:
        """Kiểm chứng chặn SSRF đồng bộ trên `/api/exams/generate`, Anti-Gaming 1-test và sạch JSON.stringify UI."""
        # 1) Anti-Gaming Cap trên bài ESSAY_CODE fallback chỉ có 1 test công khai (hidden_total == 0)
        single_tc = [{"name": "Test công khai", "input": "", "expected_output": "42", "is_hidden": False}]
        g_hardcode = grade_code_submission("print(42)\n", single_tc, max_points=1.0)
        self.assertTrue(g_hardcode["gaming_suspected"])
        self.assertTrue(g_hardcode["anti_gaming_capped"])
        self.assertLessEqual(g_hardcode["score"], 0.20)

        g_real_math = grade_code_submission("a = 20\nb = 22\nprint(a + b)\n", single_tc, max_points=1.0)
        self.assertFalse(g_real_math["gaming_suspected"])
        self.assertEqual(g_real_math["score"], 1.0)

        # 2) Chặn đồng bộ SSRF ngay tại `POST /api/exams/generate` trước khi tạo job nền (0 nạp chromadb)
        with self._make_client() as gv_client:
            self._login(gv_client, "gv.tinhoc@tinhoc10.edu.vn", "Teacher@123")
            r_ssrf_gen = gv_client.post(
                "/api/exams/generate",
                json={
                    "title": "Test SSRF Generate",
                    "preset": "15p",
                    "duration_min": 15,
                    "lessons": ["Bài 19"],
                    "levels": ["NB", "TH", "VD"],
                    "counts": {"MCQ": 4, "TRUE_FALSE": 1, "SHORT_ANSWER": 0, "ESSAY_CODE": 0},
                    "generation_mode": "neuro_symbolic",
                    "llm_config": {
                        "backend": "cloud",
                        "base_url": "https://127.0.0.1:11434/v1",
                        "api_key": "sk-test-ssrf",
                        "model_id": "gpt-4o-mini",
                        "fallback_local": True,
                    },
                },
            )
            self.assertEqual(r_ssrf_gen.status_code, 400, r_ssrf_gen.text)
            self.assertIn("SSRF_BLOCKED", r_ssrf_gen.text)

        self.assertNotIn("chromadb", sys.modules)
        self.assertNotIn("langchain_community", sys.modules)

        # 3) Rà soát tĩnh `teacher_grading.html`, `exam_room.html` và `api.js`
        grading_html = (LMS_DIR / "templates" / "teacher_grading.html").read_text(encoding="utf-8")
        self.assertNotIn("JSON.stringify", grading_html)
        self.assertNotIn("[[CODE_BLOCK]]", grading_html)
        self.assertIn("renderQuestionStemHtml", grading_html)
        exam_room_html = (LMS_DIR / "templates" / "exam_room.html").read_text(encoding="utf-8")
        self.assertIn("renderSafeInlineMd", exam_room_html)
        api_js = (LMS_DIR / "static" / "js" / "api.js").read_text(encoding="utf-8")
        self.assertIn("\\[[^\\]]+\\]", api_js)

    def test_16_agentic_refusal_short_circuit_ssrf_hook_and_cloud_offline_fallback_isolated(self) -> None:
        """Kiểm chứng trong subprocess: Agentic Refusal ngắt sớm 0 gọi LLM, httpx SSRF hook và Cloud->Offline fallback."""
        script = r"""
from unittest.mock import patch
import httpx
import requests
import core.generator as gen
from core.generator import SSRFBlockedError, _make_openai_client, _ssrf_httpx_request_hook, generate_question

# 1) Hook httpx chặn tuyệt đối URL nội bộ / HTTP nếu xuất hiện qua chuyển hướng và tắt follow_redirects
client_oai = _make_openai_client("sk-test", "https://api.openai.com/v1", 10.0)
assert client_oai._client.follow_redirects is False
blocked_redirect = False
try:
    _ssrf_httpx_request_hook(httpx.Request("GET", "http://169.254.169.254/latest/meta-data/"))
except SSRFBlockedError:
    blocked_redirect = True
assert blocked_redirect is True

# 2) Agentic RAG Insufficient-Evidence Refusal phải ngắt ngay sau retrieve_node (0 lần gọi LLM)
with patch.object(gen, "_invoke_llm_routed", side_effect=AssertionError("Không được phép gọi LLM khi đã Refusal!")) as spy_llm:
    out_refused = generate_question(
        bai_hoc="Bài 19",
        loai_cau_hoi="MCQ",
        chu_de_chi_tiet="Lập trình hướng đối tượng class kế thừa đa hình OOP",
        muc_do="VD",
        enable_logging=False,
    )
    assert spy_llm.call_count == 0
    assert out_refused["is_pass"] is False
    assert out_refused["question_json"] == {}
    assert out_refused["validation_result"]["refused"] is True
    assert out_refused["inference_provider"] == "agentic_insufficient_evidence_refusal"

# 3) Khi Cloud lỗi (401) VÀ Local Ollama cũng đang tắt (ConnectionError) nhưng fallback_local=True:
#    Neuro-Symbolic phải hạ cấp êm về khung Symbolic đã kiểm chứng (không crash RuntimeError)
class Err401(Exception):
    status_code = 401

class FakeComp401:
    def create(self, **kwargs):
        raise Err401("401 Invalid API key")

class FakeClient401:
    def __init__(self):
        self.chat = type("Chat", (), {"completions": FakeComp401()})()

with patch.object(gen, "_make_openai_client", return_value=FakeClient401()), \
     patch.object(gen, "call_ollama_json", side_effect=requests.ConnectionError("Ollama offline")):
    out_fb = generate_question(
        bai_hoc="Bài 19",
        loai_cau_hoi="MCQ",
        muc_do="TH",
        enable_logging=False,
        use_neuro_symbolic=True,
        llm_config={
            "backend": "cloud",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key": "sk-HIDDENKEY999",
            "model_id": "gemini-2.5-flash",
            "fallback_local": True,
        },
    )
    assert out_fb["is_pass"] is True
    assert out_fb["used_local_fallback"] is True
    assert out_fb["inference_provider"] == "deterministic_offline"
    assert "HIDDENKEY999" not in str(out_fb)

print("SUBPROCESS_REFUSAL_AND_FALLBACK_OK")
"""
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("SUBPROCESS_REFUSAL_AND_FALLBACK_OK", proc.stdout)
        self.assertNotIn("chromadb", sys.modules)
        self.assertNotIn("langchain_community", sys.modules)

    def test_17_ablation_rq3_glossary_isolation_and_rq_stepwise_stats_isolated(self) -> None:
        """Kiểm chứng `run_ablation.py` tách biến độc lập `use_glossary=False` cho RQ3 và xuất kiểm định từng cặp RQ."""
        script = r"""
from unittest.mock import patch
import experiments.run_ablation as abl
from core.retriever import retrieve_evidence_package

assert "Config_3B_Agentic_NoGlossary" in abl.CONFIG_NAMES

ev_full = retrieve_evidence_package("Bài 19", "MCQ", use_glossary=True)
ev_nogloss = retrieve_evidence_package("Bài 19", "MCQ", use_glossary=False)
assert len(ev_full["glossary_terms"]) > 0
assert ev_nogloss["glossary_terms"] == []

seen_prompts = []
def fake_ollama(prompt_text, **kwargs):
    seen_prompts.append(prompt_text)
    return '{"cau_hoi":"Câu lệnh if trong Python dùng để làm gì?","A":"Rẽ nhánh","B":"Lặp","C":"Nhập","D":"Xuất","dap_an":"A","giai_thich":"Kiểm tra điều kiện rẽ nhánh.","trich_dan_sgk":""}'

task = {"id": "T01", "bai_hoc": "Bài 19", "loai_cau_hoi": "MCQ", "muc_do": "NB", "chu_de_chi_tiet": "Câu lệnh rẽ nhánh if"}
with patch.object(abl, "call_ollama_json", side_effect=fake_ollama), \
     patch.object(abl, "log_generation_event", return_value={"timestamp": "T"}):
    res_3b = abl._run_config_3b_agentic_no_glossary(task, ev_nogloss, ev_full)
    assert seen_prompts, "Phải gọi sinh prompt cho Config_3B"
    # Prompt của Config_3B dùng ev_nogloss nên mục từ điển thuật ngữ trống ("Không có")
    assert "(Không có)" in seen_prompts[0] or "glossary" not in seen_prompts[0].lower()

rows = []
for idx in range(1, 13):
    for j, c in enumerate(abl.CONFIG_NAMES):
        rows.append({
            "Task_ID": f"T{idx:02d}",
            "Config": c,
            "External_Oracle_Pass": (j >= 4 or (j >= 2 and idx <= 6)),
            "Rule_Pass": (j >= 4 or idx <= 5),
            "Fuzzy_Score": 0.30 + 0.12 * j,
            "Latency_Sec": 7.5 - 0.4 * j,
        })
st = abl.compute_ablation_statistical_tests(rows)
rq_ids = [x["rq_id"] for x in st["rq_hypothesis_pairs"]]
assert "RQ3_GroundedGlossary_vs_NoGlossary" in rq_ids
assert "RQ2_SelfCritique_vs_SinglePass" in rq_ids
rq3_entry = next(x for x in st["rq_hypothesis_pairs"] if x["rq_id"] == "RQ3_GroundedGlossary_vs_NoGlossary")
assert "p_holm" in rq3_entry["mcnemar_external_oracle"]
assert "p_holm" in rq3_entry["wilcoxon_fuzzy_score"]

print("SUBPROCESS_RQ3_ISOLATION_OK")
"""
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("SUBPROCESS_RQ3_ISOLATION_OK", proc.stdout)
        self.assertNotIn("chromadb", sys.modules)
        self.assertNotIn("langchain_community", sys.modules)

    def test_18_teacher_expired_attempt_finalization_dict_oracle_a4_fence_and_csv_hijack_guard(self) -> None:
        """
        Kiểm định hồi quy toàn bộ các lỗi góc biên phát hiện ở vòng phản biện v6:
        1) Tự động chốt bài quá hạn (`finalize_attempt_if_expired`) ngay trên các endpoint Giáo viên
           (`/submissions`, `/analytics`, `/export`, `/dashboard`) kể cả khi học sinh không đăng nhập lại;
           đồng thời không rò rỉ placeholder `[[CODE_BLOCK]]` trên `hardest_questions`.
        2) `grade_code_submission()` tương thích hoàn toàn với cả `dict` dạng `{"oracle_mode": ...}`.
        3) Bản xem trước in A4 (`preview_a4._format_mixed_html`) giữ nguyên khối mã Python có phép gán chỉ số
           danh sách `ds[1] = 12`, gán bộ `a, b = 3, 5` và từ khóa `global`.
        4) `/api/socratic/sandbox/run` giữ nguyên khoảng trắng đầu dòng 1 (ví dụ tháp sao `'  *'`), áp trần
           `MAX_CODE_LEN = 16KB`, `MAX_STDOUT_BYTES = 4KB`, và làm sạch `"6DL"` ở cả gợi ý Tầng 3.
        5) Chặn Giáo viên 2 chiếm đoạt học sinh đang thuộc lớp Giáo viên 1 qua CSV Import (`skipped_other_class`).
        """
        from backend.models import Attempt, AttemptAnswer
        from backend.preview_a4 import _format_mixed_html
        from student_module.api.lms_bridge_router import _clean_verified_solution_ocr

        # (2) Dict-shaped oracle_mode grading
        oracle_dict_suite = {
            "oracle_mode": "function_call",
            "entry_function": "tong_hai_so",
            "visible_tests": [
                {"name": "vis_1", "call_args": [3, 4], "expected_return": 7},
                {"name": "vis_2", "call_args": [10, 5], "expected_return": 15},
            ],
            "hidden_tests": [
                {"name": "hid_1", "call_args": [0, 0], "expected_return": 0},
                {"name": "hid_2", "call_args": [-2, 8], "expected_return": 6},
            ],
        }
        g_dict_ok = grade_code_submission(
            "def tong_hai_so(a, b):\n    return a + b\n",
            oracle_dict_suite,
            max_points=1.0,
        )
        self.assertEqual(g_dict_ok["status"], "PASS")
        self.assertEqual(g_dict_ok["score"], 1.0)
        self.assertEqual(g_dict_ok["passed"], 4)

        # (3) A4 preview fenced code block with ds[1] = 12 & tuple assignment
        a4_html = _format_mixed_html(
            "Cho đoạn chương trình:\n```python\nds = [5, 10, 15]\nds[1] = 12\na, b = 1, 2\nprint(ds, a + b)\n```\nKết quả là gì?",
            prefix_bold="Câu 1. ",
        )
        self.assertEqual(a4_html.count('<pre class="py-code">'), 1, a4_html)
        self.assertIn("ds[1] = 12", a4_html)
        self.assertNotIn('<p class="q-line">ds[1] = 12</p>', a4_html)

        # (4) Tier-3 solution OCR cleanup helper
        cleaned_sol = _clean_verified_solution_ocr(
            {
                "trich_dan_sgk": "Biểu thức điều kiện nhận giá trị Đúng hoặc 6DL (SGK trang 102).",
                "verified_explanation": "Nhánh else chạy khi điều kiện là 6DL.",
            }
        )
        self.assertNotIn("6DL", cleaned_sol["trich_dan_sgk"])
        self.assertNotIn("6DL", cleaned_sol["verified_explanation"])

        # (1) & (5) Teacher auto-finalization of expired IN_PROGRESS attempt + CSV student hijack guard
        with self.TestSessionLocal() as db:
            ex = db.query(Exam).first()
            cls1 = db.query(ClassRoom).order_by(ClassRoom.id.asc()).first()
            stu1 = db.query(User).filter(User.email == "hs01@tinhoc10.edu.vn").first()
            stu1.class_id = cls1.id
            q_first = sorted(ex.questions, key=lambda x: x.order_index)[0]
            orig_stem = q_first.stem_html
            q_first.stem_html = "Cho đoạn code sau:\n[[CODE_BLOCK]]\nKết quả in ra là gì?"
            corr_first = json.loads(q_first.correct_answer_json or "{}")

            exp_assign = Assignment(
                exam_id=ex.id,
                class_id=cls1.id,
                title="Bài thi hết giờ chưa bấm nộp kiểm thử luồng GV",
                open_at=datetime.utcnow() - timedelta(hours=3),
                close_at=datetime.utcnow() - timedelta(minutes=20),
                duration_min=15,
                max_attempts=1,
                shuffle_questions=False,
                shuffle_options=False,
                show_result_mode="AFTER_CLOSE",
            )
            db.add(exp_assign)
            db.flush()
            exp_att = Attempt(
                assignment_id=exp_assign.id,
                student_id=stu1.id,
                attempt_no=1,
                started_at=datetime.utcnow() - timedelta(hours=2),
                deadline_at=datetime.utcnow() - timedelta(hours=1, minutes=45),
                status="IN_PROGRESS",
            )
            db.add(exp_att)
            db.flush()
            db.add(
                AttemptAnswer(
                    attempt_id=exp_att.id,
                    question_id=q_first.id,
                    answer_json=json.dumps(corr_first, ensure_ascii=False),
                )
            )

            t2 = db.query(User).filter(User.email == "teacher2@tinhoc10.edu.vn").first()
            if not t2:
                t2 = User(
                    email="teacher2@tinhoc10.edu.vn",
                    full_name="Giáo viên Thứ Hai",
                    password_hash=hash_password("Teacher2@123"),
                    role="TEACHER",
                    is_active=True,
                )
                db.add(t2)
                db.flush()
            cls2 = db.query(ClassRoom).filter(ClassRoom.teacher_id == t2.id).first()
            if not cls2:
                cls2 = ClassRoom(
                    name="10A9_GV2",
                    grade="10",
                    join_code="GV2A9",
                    teacher_id=t2.id,
                    academic_year="2025-2026",
                )
                db.add(cls2)
                db.flush()
            db.commit()
            exp_assign_id = exp_assign.id
            exp_att_id = exp_att.id
            cls1_id = cls1.id
            cls2_id = cls2.id
            q_first_pts = float(q_first.points)

        try:
            with self._make_client() as gv1:
                self._login(gv1, "gv.tinhoc@tinhoc10.edu.vn", "Teacher@123")
                subs_resp = gv1.get(f"/api/teacher/assignments/{exp_assign_id}/submissions")
                self.assertEqual(subs_resp.status_code, 200, subs_resp.text)
                sub_row = next(s for s in subs_resp.json()["submissions"] if s["attempt_id"] == exp_att_id)
                self.assertEqual(sub_row["status"], "AUTO_SUBMITTED")
                self.assertAlmostEqual(float(sub_row["total_score"]), q_first_pts, places=2)

                an_resp = gv1.get(f"/api/teacher/assignments/{exp_assign_id}/analytics").json()
                self.assertEqual(an_resp["summary"]["submitted_count"], 1)

                csv_export = gv1.get(f"/api/teacher/assignments/{exp_assign_id}/export?fmt=csv")
                self.assertEqual(csv_export.status_code, 200)
                self.assertIn("AUTO_SUBMITTED", csv_export.content.decode("utf-8-sig"))

                dash_gv1 = gv1.get("/api/teacher/dashboard").json()
                for hq in dash_gv1.get("hardest_questions", []):
                    self.assertNotIn("[[CODE_BLOCK]]", hq.get("stem_preview", ""))

                # Sandbox leading whitespace preservation & oversized code guard
                r_pyr = gv1.post(
                    "/api/socratic/sandbox/run",
                    json={"code": "print('  *')\nprint(' ***')\nprint('*****')\n", "stdin": ""},
                ).json()
                self.assertTrue(r_pyr["ok"])
                self.assertEqual(r_pyr["stdout"].splitlines()[0], "  *")

                r_too_long = gv1.post(
                    "/api/socratic/sandbox/run",
                    json={"code": "x = 1\n" * 4000, "stdin": ""},
                ).json()
                self.assertFalse(r_too_long["ok"])
                self.assertIn("vượt quá giới hạn", r_too_long["stderr"])

                # Router-level SSRF pre-validation on /api/exams/cloud/test & /models
                r_ct = gv1.post(
                    "/api/exams/cloud/test",
                    json={"base_url": "http://127.0.0.1:8000/v1", "api_key": "sk-x", "model_id": "m"},
                ).json()
                self.assertFalse(r_ct["ok"])
                self.assertIn("SSRF_BLOCKED", r_ct["message"])

            with self._make_client() as gv2:
                self._login(gv2, "teacher2@tinhoc10.edu.vn", "Teacher2@123")
                hijack_csv = b"full_name,email,student_code\nStolen HS01,hs01@tinhoc10.edu.vn,STOLEN01\n"
                r_hijack = gv2.post(
                    f"/api/teacher/classes/{cls2_id}/import-students",
                    files={"file": ("hijack.csv", hijack_csv, "text/csv")},
                )
                self.assertEqual(r_hijack.status_code, 200, r_hijack.text)
                self.assertEqual(r_hijack.json()["updated"], 0)
                self.assertEqual(r_hijack.json()["skipped_other_class"], 1)

            with self.TestSessionLocal() as db:
                stu1_check = db.query(User).filter(User.email == "hs01@tinhoc10.edu.vn").first()
                self.assertEqual(stu1_check.class_id, cls1_id)
                self.assertNotEqual(stu1_check.student_code, "STOLEN01")
        finally:
            with self.TestSessionLocal() as db:
                q_restore = db.query(Question).filter(Question.id == q_first.id).first()
                if q_restore:
                    q_restore.stem_html = orig_stem
                    db.commit()

    def test_19_lms_pre_post_readonly_merge_into_spss_without_pii_or_overwrite(self) -> None:
        from backend.models import Attempt as LMSAttempt, AttemptAnswer as LMSAttemptAnswer
        from student_module.api.lms_bridge_router import (
            classify_lms_assignment_mode,
            resolve_student_pseudonym,
        )

        # 1) Kiểm thử biên bộ phân loại bài giao PRE_TEST / POST_TEST & chống dương tính giả Bài 18/27 (Vào/Ra Python)
        dummy_pre_exam = Exam(title="Đề Pre-test gốc Chủ đề F", code="PRE-01")
        self.assertEqual(
            classify_lms_assignment_mode(Assignment(title="Bài kiểm tra Đầu vào Chủ đề F")),
            "PRE_TEST",
        )
        self.assertEqual(
            classify_lms_assignment_mode(Assignment(title="PRE_TEST_10A1")),
            "PRE_TEST",
        )
        self.assertEqual(
            classify_lms_assignment_mode(Assignment(title="Pretest01")),
            "PRE_TEST",
        )
        post_asg_cloned = Assignment(title="Kiểm tra Đầu ra (Post-test)")
        post_asg_cloned.exam = dummy_pre_exam
        self.assertEqual(classify_lms_assignment_mode(post_asg_cloned), "POST_TEST")
        self.assertEqual(
            classify_lms_assignment_mode(Assignment(title="POST_TEST_CHUDEF")),
            "POST_TEST",
        )
        self.assertIsNone(
            classify_lms_assignment_mode(Assignment(title="Kiểm tra giữa kì II – Preset 45p"))
        )
        self.assertIsNone(
            classify_lms_assignment_mode(Assignment(title="Kiểm tra 15 phút: Nhập dữ liệu đầu vào bằng input()"))
        )
        self.assertIsNone(
            classify_lms_assignment_mode(Assignment(title="Bài tập thực hành: In kết quả đầu ra với print()"))
        )
        self.assertIsNone(
            classify_lms_assignment_mode(Assignment(title="Đề kiểm tra tham số đầu vào của hàm Python"))
        )
        periodic_cloned = Assignment(title="Kiểm tra 15 phút ôn tập thường kỳ")
        periodic_cloned.exam = dummy_pre_exam
        self.assertIsNone(classify_lms_assignment_mode(periodic_cloned))
        self.assertIsNone(
            classify_lms_assignment_mode(Assignment(title="Đề mẫu Pre-test và Post-test"))
        )
        self.assertIsNone(classify_lms_assignment_mode(None))

        # 2) Dựng dữ liệu thi LMS (thang 20 điểm -> quy đổi thang 10) + lượt hết giờ IN_PROGRESS + không ghi đè telemetry
        now = datetime.utcnow()
        created_exam_id = None
        created_user_ids: list[int] = []
        expired_att_id = None
        with self.TestSessionLocal() as db:
            cls_room = db.query(ClassRoom).first()
            teacher = db.query(User).filter(User.email == "gv.tinhoc@tinhoc10.edu.vn").first()

            stu_lms_only = User(
                full_name="Trần Thị Bích Ngọc",
                email="hs_lms_only@tinhoc10.edu.vn",
                student_code="HS_LMS_91",
                password_hash=hash_password("Student@123"),
                role="STUDENT",
                class_id=cls_room.id,
                is_active=True,
            )
            stu_hybrid = User(
                full_name="Lê Hoàng Minh Quân",
                email="hs_hybrid@tinhoc10.edu.vn",
                student_code="HS_LMS_92",
                password_hash=hash_password("Student@123"),
                role="STUDENT",
                class_id=cls_room.id,
                is_active=True,
            )
            stu_expired = User(
                full_name="Phạm Quốc Bảo",
                email="hs_expired@tinhoc10.edu.vn",
                student_code="HS_LMS_93",
                password_hash=hash_password("Student@123"),
                role="STUDENT",
                class_id=cls_room.id,
                is_active=True,
            )
            db.add_all([stu_lms_only, stu_hybrid, stu_expired])
            db.flush()
            created_user_ids = [stu_lms_only.id, stu_hybrid.id, stu_expired.id]
            pid_lms_only = resolve_student_pseudonym(stu_lms_only)
            pid_hybrid = resolve_student_pseudonym(stu_hybrid)
            pid_expired = resolve_student_pseudonym(stu_expired)

            exam20 = Exam(
                title="Đề Khảo thí Thang 20",
                code=f"TH10-SCALE20-{stu_lms_only.id}",
                duration_min=45,
                total_points=20.0,
                status="PUBLISHED",
                teacher_id=teacher.id,
            )
            db.add(exam20)
            db.flush()
            created_exam_id = exam20.id

            q_mcq1 = Question(
                exam_id=exam20.id,
                order_index=1,
                q_type="MCQ",
                lesson="Bài 18",
                cognitive_level="NB",
                points=12.0,
                stem_html="Lệnh input() trả về kiểu dữ liệu nào?",
                options_json=json.dumps({"A": "str", "B": "int", "C": "float", "D": "bool"}),
                correct_answer_json=json.dumps({"answer": "A"}),
            )
            q_mcq2 = Question(
                exam_id=exam20.id,
                order_index=2,
                q_type="MCQ",
                lesson="Bài 20",
                cognitive_level="TH",
                points=8.0,
                stem_html="range(1, 4) sinh dãy nào?",
                options_json=json.dumps({"A": "1, 2, 3", "B": "1, 2, 3, 4", "C": "0, 1, 2, 3", "D": "1, 4"}),
                correct_answer_json=json.dumps({"answer": "A"}),
            )
            db.add_all([q_mcq1, q_mcq2])
            db.flush()

            asg_pre = Assignment(
                exam_id=exam20.id,
                class_id=cls_room.id,
                title="Bài kiểm tra Đầu vào Chủ đề F",
                open_at=now - timedelta(hours=3),
                close_at=now + timedelta(hours=3),
                duration_min=45,
                max_attempts=3,
            )
            asg_post = Assignment(
                exam_id=exam20.id,
                class_id=cls_room.id,
                title="POST_TEST_CHUDEF (Đầu ra)",
                open_at=now - timedelta(hours=2),
                close_at=now + timedelta(hours=3),
                duration_min=45,
                max_attempts=3,
            )
            asg_regular = Assignment(
                exam_id=exam20.id,
                class_id=cls_room.id,
                title="Kiểm tra 15 phút: Nhập dữ liệu đầu vào bằng input()",
                open_at=now - timedelta(hours=2),
                close_at=now + timedelta(hours=3),
                duration_min=15,
                max_attempts=2,
            )
            db.add_all([asg_pre, asg_post, asg_regular])
            db.flush()
            asg_pre_id = asg_pre.id
            asg_post_id = asg_post.id

            att_expired_inprog = LMSAttempt(
                assignment_id=asg_pre.id,
                student_id=stu_expired.id,
                attempt_no=1,
                started_at=now - timedelta(minutes=70),
                deadline_at=now - timedelta(minutes=25),
                submitted_at=None,
                status="IN_PROGRESS",
                total_score=None,
            )
            db.add(att_expired_inprog)
            db.flush()
            expired_att_id = att_expired_inprog.id
            db.add_all(
                [
                    LMSAttemptAnswer(
                        attempt_id=att_expired_inprog.id,
                        question_id=q_mcq1.id,
                        answer_json=json.dumps({"answer": "A"}),
                    ),
                    LMSAttemptAnswer(
                        attempt_id=att_expired_inprog.id,
                        question_id=q_mcq2.id,
                        answer_json=json.dumps({"answer": "B"}),
                    ),
                ]
            )

            db.add_all(
                [
                    # Lượt cũ của stu_lms_only (9/20 = 4.5) và lượt nộp mới hơn (11/20 = 5.5 -> phải lấy 5.5)
                    LMSAttempt(
                        assignment_id=asg_pre.id,
                        student_id=stu_lms_only.id,
                        attempt_no=1,
                        started_at=now - timedelta(minutes=90),
                        deadline_at=now - timedelta(minutes=45),
                        submitted_at=now - timedelta(minutes=60),
                        status="SUBMITTED",
                        total_score=9.0,
                    ),
                    LMSAttempt(
                        assignment_id=asg_pre.id,
                        student_id=stu_lms_only.id,
                        attempt_no=2,
                        started_at=now - timedelta(minutes=55),
                        deadline_at=now - timedelta(minutes=10),
                        submitted_at=now - timedelta(minutes=30),
                        status="GRADED",
                        total_score=11.0,
                    ),
                    # Lượt đang làm dở IN_PROGRESS (chưa hết hạn) không được phép ghép vào SPSS
                    LMSAttempt(
                        assignment_id=asg_pre.id,
                        student_id=stu_lms_only.id,
                        attempt_no=3,
                        started_at=now - timedelta(minutes=5),
                        deadline_at=now + timedelta(minutes=40),
                        submitted_at=None,
                        status="IN_PROGRESS",
                        total_score=19.0,
                    ),
                    # Bài Đầu ra của stu_lms_only (17/20 = 8.5 -> delta = 3.0)
                    LMSAttempt(
                        assignment_id=asg_post.id,
                        student_id=stu_lms_only.id,
                        attempt_no=1,
                        started_at=now - timedelta(minutes=25),
                        deadline_at=now + timedelta(minutes=20),
                        submitted_at=now - timedelta(minutes=5),
                        status="AUTO_SUBMITTED",
                        total_score=17.0,
                    ),
                    # Bài 15p Bài 18 có chữ "dữ liệu đầu vào" nộp mới nhất (20/20 = 10.0) -> CẤM ghi đè Pre-test 5.5!
                    LMSAttempt(
                        assignment_id=asg_regular.id,
                        student_id=stu_lms_only.id,
                        attempt_no=1,
                        started_at=now - timedelta(minutes=20),
                        deadline_at=now + timedelta(minutes=10),
                        submitted_at=now - timedelta(minutes=2),
                        status="SUBMITTED",
                        total_score=20.0,
                    ),
                    # stu_hybrid thi cả Pre (4/20 = 2.0) và Post (18/20 = 9.0) trên LMS,
                    # nhưng đã có điểm Pre-test = 6.25 trong student_telemetry.db -> cấm ghi đè 6.25!
                    LMSAttempt(
                        assignment_id=asg_pre.id,
                        student_id=stu_hybrid.id,
                        attempt_no=1,
                        started_at=now - timedelta(minutes=50),
                        deadline_at=now - timedelta(minutes=5),
                        submitted_at=now - timedelta(minutes=20),
                        status="SUBMITTED",
                        total_score=4.0,
                    ),
                    LMSAttempt(
                        assignment_id=asg_post.id,
                        student_id=stu_hybrid.id,
                        attempt_no=1,
                        started_at=now - timedelta(minutes=15),
                        deadline_at=now + timedelta(minutes=30),
                        submitted_at=now - timedelta(minutes=1),
                        status="SUBMITTED",
                        total_score=18.0,
                    ),
                    # Giáo viên chạy thử phòng thi -> tuyệt đối không xuất vào bảng học sinh SPSS
                    LMSAttempt(
                        assignment_id=asg_pre.id,
                        student_id=teacher.id,
                        attempt_no=1,
                        started_at=now - timedelta(minutes=40),
                        deadline_at=now + timedelta(minutes=5),
                        submitted_at=now - timedelta(minutes=10),
                        status="SUBMITTED",
                        total_score=20.0,
                    ),
                ]
            )
            db.commit()
            pid_teacher = resolve_student_pseudonym(teacher)

        # Ghi 1 phiên PRE_TEST chuẩn vào student_telemetry.db cho stu_hybrid
        tele_conn = sqlite3.connect(str(self.stu_cfg.telemetry_db_path))
        try:
            tele_conn.execute(
                """
                INSERT INTO students(student_pseudonym_id, cohort_tag, class_id, created_at)
                VALUES (?, 'THPT_10_PILOT', '10A1_TELE', '2026-12-20T08:00:00Z')
                ON CONFLICT(student_pseudonym_id) DO NOTHING;
                """,
                (pid_hybrid,),
            )
            tele_conn.execute(
                """
                INSERT INTO exam_sessions(
                    exam_session_id, student_pseudonym_id, assignment_id, exam_code,
                    assessment_mode, item_uids_json, answers_json, started_at, deadline_at,
                    submitted_at, total_score_10, correct_ratio, status
                ) VALUES (?, ?, 'TELE_PRE_01', 'EX_PRE_01', 'PRE_TEST', '[]', '{}',
                          '2026-12-20T08:00:00Z', '2026-12-20T08:45:00Z',
                          '2026-12-20T08:40:00Z', 6.25, 0.625, 'SUBMITTED');
                """,
                (f"EXS_HYBRID_{pid_hybrid}", pid_hybrid),
            )
            tele_conn.commit()
            before_tele_cnt = tele_conn.execute("SELECT COUNT(*) FROM exam_sessions;").fetchone()[0]
        finally:
            tele_conn.close()

        try:
            with self._make_client() as admin_client:
                self._login(admin_client, "admin@tinhoc10.edu.vn", "Admin@123")
                resp = admin_client.get("/api/socratic/admin/export/merged")
                self.assertEqual(resp.status_code, 200, resp.text)
                csv_text = resp.content.decode("utf-8-sig")

                for pii_str in (
                    "Trần Thị Bích Ngọc",
                    "Lê Hoàng Minh Quân",
                    "Phạm Quốc Bảo",
                    "hs_lms_only@tinhoc10.edu.vn",
                    "hs_hybrid@tinhoc10.edu.vn",
                    "hs_expired@tinhoc10.edu.vn",
                ):
                    self.assertNotIn(pii_str, csv_text)

                rows = list(csv.DictReader(io.StringIO(csv_text)))
                by_pid = {r["student_pseudonym_id"]: r for r in rows}

                self.assertNotIn(pid_teacher, by_pid)
                self.assertIn(pid_lms_only, by_pid)
                r_lms = by_pid[pid_lms_only]
                self.assertEqual(r_lms["pre_test_assignment_id"], f"LMS_ASG_{asg_pre_id}")
                self.assertAlmostEqual(float(r_lms["pre_test_score"]), 5.5, places=4)
                self.assertEqual(r_lms["post_test_assignment_id"], f"LMS_ASG_{asg_post_id}")
                self.assertAlmostEqual(float(r_lms["post_test_score"]), 8.5, places=4)
                self.assertAlmostEqual(float(r_lms["delta_score"]), 3.0, places=4)
                self.assertTrue(r_lms["class_id"].startswith("C"))

                # Học sinh hết giờ IN_PROGRESS vẫn được chấm chỉ-đọc (12/20 = 6.0) mà không ghi vào lms.db
                self.assertIn(pid_expired, by_pid)
                r_exp = by_pid[pid_expired]
                self.assertEqual(r_exp["pre_test_assignment_id"], f"LMS_ASG_{asg_pre_id}")
                self.assertAlmostEqual(float(r_exp["pre_test_score"]), 6.0, places=4)
                self.assertEqual(r_exp["post_test_score"], "")

                self.assertIn(pid_hybrid, by_pid)
                r_hyb = by_pid[pid_hybrid]
                self.assertEqual(r_hyb["pre_test_assignment_id"], "TELE_PRE_01")
                self.assertAlmostEqual(float(r_hyb["pre_test_score"]), 6.25, places=4)
                self.assertEqual(r_hyb["post_test_assignment_id"], f"LMS_ASG_{asg_post_id}")
                self.assertAlmostEqual(float(r_hyb["post_test_score"]), 9.0, places=4)
                self.assertAlmostEqual(float(r_hyb["delta_score"]), 2.75, places=4)
                self.assertEqual(r_hyb["class_id"], "10A1_TELE")

            # Khẳng định 100% chỉ-đọc trên cả student_telemetry.db lẫn lms.db
            tele_conn2 = sqlite3.connect(str(self.stu_cfg.telemetry_db_path))
            try:
                after_tele_cnt = tele_conn2.execute("SELECT COUNT(*) FROM exam_sessions;").fetchone()[0]
                self.assertEqual(before_tele_cnt, after_tele_cnt)
            finally:
                tele_conn2.close()

            with self.TestSessionLocal() as db:
                att_chk = db.query(LMSAttempt).filter(LMSAttempt.id == expired_att_id).first()
                self.assertEqual(att_chk.status, "IN_PROGRESS")
                self.assertIsNone(att_chk.total_score)
        finally:
            with self.TestSessionLocal() as db:
                if created_exam_id is not None:
                    ex_del = db.query(Exam).filter(Exam.id == created_exam_id).first()
                    if ex_del:
                        db.delete(ex_del)
                for uid in created_user_ids:
                    u_del = db.query(User).filter(User.id == uid).first()
                    if u_del:
                        db.delete(u_del)
                db.commit()

    def test_20_admin_backup_db_respects_engine_url_wal_vietnamese_path_and_1click_exports(self) -> None:
        before_exports = set(lms_config.EXPORTS_DIR.glob("lms_backup_*.db"))
        vi_wal_dir = self.tmp_path / "Thư mục tiếng Việt có dấu"
        vi_wal_dir.mkdir(parents=True, exist_ok=True)
        vi_db_path = vi_wal_dir / "lms kiểm thử wal.db"
        vi_engine = create_engine(
            f"sqlite:///{vi_db_path.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )
        ViSessionLocal = sessionmaker(bind=vi_engine, autocommit=False, autoflush=False, class_=Session)
        init_db(vi_engine)
        with ViSessionLocal() as vdb:
            seed_initial_data(vdb)

        # Mở 1 kết nối ghi WAL chưa checkpoint để kiểm định sao lưu chỉ-đọc nhất quán dưới WAL
        wal_writer = sqlite3.connect(str(vi_db_path))
        try:
            wal_writer.execute("PRAGMA journal_mode=WAL;")
            wal_writer.execute("PRAGMA wal_autocheckpoint=0;")
            wal_writer.execute(
                "UPDATE users SET full_name = ? WHERE email = ?;",
                ("Quản trị WAL Tiếng Việt", "admin@tinhoc10.edu.vn"),
            )
            wal_writer.commit()

            orig_override = fastapi_app.dependency_overrides.get(get_db)

            def _override_vi_db():
                db = ViSessionLocal()
                try:
                    yield db
                finally:
                    db.close()

            fastapi_app.dependency_overrides[get_db] = _override_vi_db
            try:
                with self._make_client() as admin_client:
                    self._login(admin_client, "admin@tinhoc10.edu.vn", "Admin@123")

                    admin_html_resp = admin_client.get("/admin")
                    self.assertEqual(admin_html_resp.status_code, 200)
                    html_txt = admin_html_resp.text
                    for expected_href in (
                        "/api/socratic/admin/export/merged",
                        "/api/socratic/admin/export/survey",
                        "/api/socratic/admin/export/attempts",
                        "/api/exams/hitl-analytics?download=1",
                        "/api/admin/backup-db",
                    ):
                        self.assertIn(expected_href, html_txt)

                    hitl_dl = admin_client.get("/api/exams/hitl-analytics?download=1")
                    self.assertEqual(hitl_dl.status_code, 200, hitl_dl.text)
                    self.assertIn("attachment;", hitl_dl.headers.get("content-disposition", ""))
                    self.assertTrue(json.loads(hitl_dl.content.decode("utf-8"))["ok"])

                    # Bấm tải 2 lần liên tiếp trong cùng 1 giây -> không xung đột tên tệp staging trên Windows
                    bkp_resp1 = admin_client.get("/api/admin/backup-db")
                    bkp_resp2 = admin_client.get("/api/admin/backup-db")
                    self.assertEqual(bkp_resp1.status_code, 200, bkp_resp1.text)
                    self.assertEqual(bkp_resp2.status_code, 200, bkp_resp2.text)
                    self.assertTrue(bkp_resp2.content.startswith(b"SQLite format 3\x00"))

                    verify_db_path = self.tmp_path / "verified_downloaded_backup.db"
                    verify_db_path.write_bytes(bkp_resp2.content)
                    conn = sqlite3.connect(str(verify_db_path))
                    try:
                        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
                        self.assertEqual(str(integrity).lower(), "ok")
                        adm_name = conn.execute(
                            "SELECT full_name FROM users WHERE email = 'admin@tinhoc10.edu.vn';"
                        ).fetchone()[0]
                        self.assertEqual(adm_name, "Quản trị WAL Tiếng Việt")
                    finally:
                        conn.close()
            finally:
                if orig_override is not None:
                    fastapi_app.dependency_overrides[get_db] = orig_override
                else:
                    fastapi_app.dependency_overrides.pop(get_db, None)
        finally:
            wal_writer.close()
            vi_engine.dispose()
            after_exports = set(lms_config.EXPORTS_DIR.glob("lms_backup_*.db"))
            for new_f in after_exports - before_exports:
                try:
                    new_f.unlink()
                except OSError:
                    pass

    def test_21_zero_vram_retrieval_metrics_agentic_gain_and_fail_closed_ollama_mode(self) -> None:
        # Chạy trong tiến trình con cô lập để không nạp `langchain_community` vào sys.modules
        # của tiến trình unittest chính (bảo toàn kiểm định 0-dependency `TestZeroVramSGKStore`).
        script = (
            "import json, os, sys\n"
            f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
            "from experiments.eval_retrieval_metrics import render_markdown_report, run_retrieval_evaluation\n"
            "res = run_retrieval_evaluation(mode='zero_vram')\n"
            "md = render_markdown_report(res)\n"
            "os.environ['OLLAMA_HOST'] = 'http://127.0.0.1:19999'\n"
            "ollama_failed_closed = False\n"
            "try:\n"
            "    run_retrieval_evaluation(mode='ollama_embed')\n"
            "except RuntimeError:\n"
            "    ollama_failed_closed = True\n"
            "print(json.dumps({\n"
            "    'res': res,\n"
            "    'has_tags': all(t in md for t in ('B3.6', 'B3.7', 'B10.1', 'B10.2')),\n"
            "    'ollama_failed_closed': ollama_failed_closed,\n"
            "}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload["has_tags"])
        self.assertTrue(payload["ollama_failed_closed"])
        res = payload["res"]

        gs = res["gold_set_integrity"]
        self.assertTrue(gs["valid"])
        self.assertEqual(gs["corpus_sgk_chunks"], 204)
        self.assertEqual(gs["covered_lessons_count"], 17)
        self.assertGreaterEqual(gs["in_scope_count"], 40)
        self.assertGreaterEqual(gs["out_of_scope_count"], 20)

        unfiltered = res["systems"]["unfiltered_corpus_lexical"]
        no_agentic = res["systems"]["lesson_locked_no_agentic"]
        proposed = res["systems"]["proposed_lesson_locked_agentic"]
        self.assertGreater(proposed["hit@3"], unfiltered["hit@3"])
        self.assertGreater(proposed["hit@3"], no_agentic["hit@3"])
        self.assertGreater(proposed["precision@3"], no_agentic["precision@3"])
        self.assertGreater(proposed["recall@3"], no_agentic["recall@3"])
        self.assertGreater(proposed["mrr@3"], no_agentic["mrr@3"])
        self.assertLess(proposed["precision@3"], 1.0)

        gate = res["insufficient_evidence_gate_b3_7"]
        self.assertGreater(gate["agentic_rewrite_triggered_on_in_scope"], 0)
        self.assertEqual(gate["fp_in_scope_falsely_refused"], 0)
        self.assertGreaterEqual(gate["overall_gate_accuracy"], 0.95)


if __name__ == "__main__":
    unittest.main()

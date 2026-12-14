# -*- coding: utf-8 -*-
"""
Kiểm thử tích hợp toàn luồng (End-to-End) cho student_module:
1. Vòng đời Socratic S0 -> attempt_0 -> S1 -> Tier 1 -> comment-only retry bị chặn bởi AST Edit-Delta
   -> real edit -> S3 -> Tier 2 -> 2 câu hỏi khái niệm (câu thứ 3 bị chặn) -> attempt_2 -> S5
   -> Tier 3 (lambda=0.0) -> bài biến thể tương đương (transfer variant) trên seed_practice_pack.json thật.
2. Kiểm tra xuất CSV SPSS (đúng 25 cột, 0 PII) & SQLite Snapshot (.db) hợp lệ.
3. Smoke test giao diện `render_student_portal` qua `streamlit.testing.v1.AppTest`.
4. Kiểm tra an toàn thượng nguồn (0 tệp ngoài `student_module/` bị chỉnh sửa).
"""

from __future__ import annotations

import csv
import io
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from student_module.adaptive import AdaptiveRecommender, MasteryEngine
from student_module.config import StudentModuleConfig, default_repo_root
from student_module.data_access import QuestionVault, SGKStore, TelemetryStorage
from student_module.inference import DeterministicTemplateAdapter
from student_module.schemas.models import ATTEMPT_COLUMNS
from student_module.tutoring import (
    S0_UNATTEMPTED,
    S1_ELIGIBLE_TIER1,
    S2_TIER1_SHOWN,
    S3_ELIGIBLE_TIER2,
    S4_TIER2_SHOWN,
    S5_ELIGIBLE_TIER3,
    S6_TIER3_VERIFIED_REVEAL,
    StateTransitionError,
    TutorService,
    lambda_for_state,
)


class TestE2EIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.repo_root = default_repo_root()
        self.config = StudentModuleConfig(
            repo_root=self.repo_root,
            deployment_env="dev",
            inference_mode="deterministic_offline",
            allow_external_api_fallback=False,
            practice_vault_path=self.tmp_dir / "practice_vault.json",
            practice_recent_path=self.tmp_dir / "practice_recent.json",
            telemetry_db_path=self.tmp_dir / "telemetry.db",
            redaction_audit_path=self.tmp_dir / "redaction_audit.jsonl",
            vram_lock_path=self.tmp_dir / ".gpu_vram.lock",
        )
        self.vault = QuestionVault(self.config)
        self.sgk_store = SGKStore(
            glossary_path=self.config.glossary_path,
            chroma_sqlite_path=self.config.chroma_sqlite_path,
        )
        self.storage = TelemetryStorage(self.config.telemetry_db_path)
        self.mastery = MasteryEngine(self.storage)
        self.recommender = AdaptiveRecommender(self.vault, self.mastery, self.storage)
        self.tutor = TutorService(
            config=self.config,
            vault=self.vault,
            sgk_store=self.sgk_store,
            storage=self.storage,
            mastery_engine=self.mastery,
            adapter=DeterministicTemplateAdapter(sgk_store=self.sgk_store),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_full_socratic_lifecycle_and_spss_export(self) -> None:
        pid = "HS_10A1_E2E"
        self.storage.ensure_student(pid, cohort_tag="E2E_TEST")

        # Chọn 1 bài lập trình ESSAY_CODE thật từ seed_practice_pack.json
        code_items = self.vault.get_public_items(loai_cau_hoi="ESSAY_CODE")
        self.assertGreater(len(code_items), 0, "Seed pack phải có bài ESSAY_CODE")
        item = code_items[0]

        # S0: Khởi tạo phiên
        session = self.tutor.start_session(pid, item.content_uid)
        self.assertEqual(session.state, S0_UNATTEMPTED)

        # Attempt 0: Nộp mã sai -> chuyển S1_ELIGIBLE_TIER1
        code_v1 = "x = 1\nprint(x)\n"
        session, diag0, _msg0 = self.tutor.submit_attempt(session, code_v1, dwell_sec=12.0)
        self.assertNotEqual(diag0.status, "PASS")
        self.assertEqual(session.state, S1_ELIGIBLE_TIER1)

        # Xin gợi ý Tầng 1 -> chuyển S2_TIER1_SHOWN
        session, hint1 = self.tutor.request_hint(session, target_tier=1)
        self.assertEqual(session.state, S2_TIER1_SHOWN)
        self.assertEqual(hint1.tier, 1)
        self.assertTrue(hint1.text.strip())

        # Nộp lại chỉ thêm comment (AST Edit-Delta = 0) -> PHẢI bị chặn (vẫn ở S2_TIER1_SHOWN)
        code_comment_only = "x = 1  # chi them chu thich\nprint(x)\n"
        session, _diag_c, gate_msg = self.tutor.submit_attempt(
            session, code_comment_only, dwell_sec=5.0
        )
        self.assertEqual(session.state, S2_TIER1_SHOWN)
        self.assertTrue(gate_msg)

        # Chỉnh sửa cấu trúc AST thật sự -> chuyển S3_ELIGIBLE_TIER2
        code_v2 = "s = 0\nfor i in range(3):\n    s += i\nprint(s)\n"
        session, _diag1, _msg1 = self.tutor.submit_attempt(session, code_v2, dwell_sec=15.0)
        self.assertEqual(session.state, S3_ELIGIBLE_TIER2)

        # Xin gợi ý Tầng 2 -> chuyển S4_TIER2_SHOWN
        session, hint2 = self.tutor.request_hint(session, target_tier=2)
        self.assertEqual(session.state, S4_TIER2_SHOWN)
        self.assertEqual(hint2.tier, 2)

        # Hỏi 2 câu khái niệm SGK hợp lệ; câu thứ 3 PHẢI bị chặn
        session, q1 = self.tutor.ask_conceptual_question(
            session, "Vòng lặp for và while khác nhau thế nào?"
        )
        self.assertTrue(q1.text.strip())
        session, q2 = self.tutor.ask_conceptual_question(
            session, "Hàm range trong Python hoạt động ra sao?"
        )
        self.assertTrue(q2.text.strip())
        with self.assertRaises(StateTransitionError):
            self.tutor.ask_conceptual_question(session, "Câu hỏi thứ 3 phải bị chặn")

        # Attempt 2: Chỉnh sửa cấu trúc AST thật sự lần nữa -> chuyển S5_ELIGIBLE_TIER3
        code_v3 = "n = 5\nif n > 0:\n    print(n * 2)\nelse:\n    print(0)\n"
        session, _diag2, _msg2 = self.tutor.submit_attempt(session, code_v3, dwell_sec=18.0)
        self.assertEqual(session.state, S5_ELIGIBLE_TIER3)

        # Mở Tầng 3 (lambda = 0.0) -> chuyển S6_TIER3_VERIFIED_REVEAL
        session, hint3 = self.tutor.request_hint(session, target_tier=3)
        self.assertEqual(session.state, S6_TIER3_VERIFIED_REVEAL)
        self.assertEqual(hint3.tier, 3)
        self.assertEqual(lambda_for_state(session.state), 0.0)

        verified = self.tutor.get_verified_solution(session)
        self.assertIsNotNone(verified)
        self.assertIn("dap_an_mau", verified)

        # Lấy bài tương đương (transfer variant)
        variant = self.tutor.get_transfer_variant(session)
        if variant is not None:
            self.assertNotEqual(variant.content_uid, item.content_uid)

        # Kiểm tra MasteryEngine & AdaptiveRecommender hoạt động thông suốt
        profile = self.mastery.get_student_profile(pid, refresh=True)
        self.assertIn("lessons", profile)
        self.assertIn("nlc", profile)
        plan = self.recommender.build_adaptive_practice_set(pid, total_items=6)
        self.assertGreater(len(plan.items), 0)

        # Kiểm tra xuất CSV chuẩn SPSS (đúng 25 cột, 0 PII)
        csv_bytes = self.storage.export_spss_csv_bytes()
        csv_text = csv_bytes.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(csv_text))
        rows = list(reader)
        self.assertGreaterEqual(len(rows), 2)
        self.assertEqual(tuple(rows[0]), ATTEMPT_COLUMNS)
        self.assertEqual(len(rows[0]), 25)
        self.assertEqual(rows[1][1], pid)

        # Kiểm tra SQLite Snapshot (.db) hợp lệ
        db_bytes = self.storage.export_db_bytes()
        self.assertGreater(len(db_bytes), 4096)
        snap_path = self.tmp_dir / "snapshot_check.db"
        snap_path.write_bytes(db_bytes)
        conn = sqlite3.connect(snap_path)
        try:
            cnt = conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            self.assertGreaterEqual(cnt, 3)
        finally:
            conn.close()

    def test_streamlit_portal_apptest_smoke(self) -> None:
        from streamlit.testing.v1 import AppTest

        code_items = self.vault.get_public_items(loai_cau_hoi="ESSAY_CODE")
        self.assertGreater(len(code_items), 0)
        target_uid = code_items[0].content_uid

        app_script = f"""
import sys
from pathlib import Path
sys.path.insert(0, r"{self.repo_root}")
import streamlit as st
from student_module.config import StudentModuleConfig
from student_module.data_access import QuestionVault
from student_module.ui.streamlit_views import render_student_portal

cfg = StudentModuleConfig(
    repo_root=Path(r"{self.repo_root}"),
    deployment_env="dev",
    inference_mode="deterministic_offline",
    practice_vault_path=Path(r"{self.tmp_dir / 'ui_practice_vault.json'}"),
    practice_recent_path=Path(r"{self.tmp_dir / 'ui_practice_recent.json'}"),
    telemetry_db_path=Path(r"{self.tmp_dir / 'ui_telemetry.db'}"),
    redaction_audit_path=Path(r"{self.tmp_dir / 'ui_redaction.jsonl'}"),
    vram_lock_path=Path(r"{self.tmp_dir / '.ui_vram.lock'}"),
)
if "sm_portal_active_queue" not in st.session_state:
    vault = QuestionVault(cfg)
    item = vault.get_public_item(r"{target_uid}")
    st.session_state["sm_portal_active_queue"] = [item]
    st.session_state["sm_portal_active_index"] = 0
render_student_portal(config=cfg)
"""
        at = AppTest.from_string(app_script, default_timeout=20)
        at.run()
        self.assertEqual(len(at.exception), 0, f"Initial render exceptions: {at.exception}")
        self.assertGreater(len(at.title), 0)

        # 1. Nộp mã sai -> phải chấm không lỗi và mở khóa nút Xin gợi ý Tầng 1
        code_box = at.text_area(key=f"sm_portal_code_{target_uid}")
        code_box.set_value("x = 1\nprint(x)\n").run()
        at.button(key=f"sm_portal_submit_code_{target_uid}").click().run()
        self.assertEqual(len(at.exception), 0, f"Submit attempt exceptions: {at.exception}")
        t1_btn = at.button(key=f"sm_portal_hint_t1_{target_uid}")
        self.assertFalse(t1_btn.disabled, "Nút Xin gợi ý Tầng 1 phải được mở khóa sau lượt nộp sai")

        # 2. Bấm Xin gợi ý Tầng 1
        t1_btn.click().run()
        self.assertEqual(len(at.exception), 0, f"Tier 1 hint exceptions: {at.exception}")

        # 3. Nộp lại chỉ thêm chú thích (AST Edit-Delta = 0) -> GATE_REJECTED hiển thị warning, 0 exception
        at.text_area(key=f"sm_portal_code_{target_uid}").set_value(
            "x = 1  # chi them chu thich\nprint(x)\n"
        ).run()
        at.button(key=f"sm_portal_submit_code_{target_uid}").click().run()
        self.assertEqual(len(at.exception), 0, f"Comment-only retry exceptions: {at.exception}")
        self.assertTrue(
            at.session_state[f"sm_portal_last_gate_rejected{target_uid}"],
            "Comment-only retry phải đánh dấu last_gate_rejected=True (GATE_REJECTED)",
        )
        self.assertGreater(len(at.warning), 0, "Phải hiển thị st.warning khi bị GATE_REJECTED")

    def test_upstream_v300_safety_zero_modified_files(self) -> None:
        proc = subprocess.run(
            ["git", "diff", "--name-only"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        for line in proc.stdout.splitlines():
            rel_path = line.strip().replace("\\", "/")
            if not rel_path:
                continue
            self.assertTrue(
                rel_path.startswith("student_module/"),
                f"Phát hiện tệp thượng nguồn ngoài student_module/ bị chỉnh sửa: {rel_path}",
            )


if __name__ == "__main__":
    unittest.main()

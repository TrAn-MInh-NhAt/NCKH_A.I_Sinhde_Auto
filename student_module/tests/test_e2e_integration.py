# -*- coding: utf-8 -*-
"""
Kiểm thử tích hợp toàn luồng trung thực (`test_e2e_integration.py` — Pha 4 `TT-01`):
1. Vòng đời Socratic S0 -> S6 trên `seed_practice_pack.json` thật, bắt buộc `assertIsNotNone(variant)`
   cho biến thể chuyển giao và tự giải biến thể ở `tier=0` để khôi phục tín chỉ chuyển giao.
2. Quy trình khép kín `QuestionVault -> TutorService -> AutoGrader -> MasteryEngine -> AdaptiveRecommender -> ExamSessionService`
   (Pre-test -> Luyện tập -> Post-test, `0.000000` nhiễm điểm thi sang Elo luyện tập).
3. Kiểm chứng `get_isomorphic_variant()` trả về khác `None` cho **17/17 bài học** (`Bài 16–32`).
4. Kiểm thử giao diện `render_student_portal` (`embedded=False` & `embedded=True`), cô lập hoàn toàn
   `st.session_state` giữa 2 `student_id` qua `_sk(student_id, ...)`, và cổng PIN Giáo viên (`STOR-03`).
5. Kiểm tra bảo toàn ranh giới `git status --porcelain` & `2f44e1e` khi đứng trên nhánh Module Học sinh.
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
from student_module.config import VALID_LESSONS, StudentModuleConfig, default_repo_root
from student_module.data_access import QuestionVault, SGKStore, TelemetryStorage
from student_module.inference import DeterministicTemplateAdapter
from student_module.schemas.models import ATTEMPT_COLUMNS, ATTEMPT_EXTENDED_COLUMNS
from student_module.tutoring import (
    ExamSessionService,
    S0_UNATTEMPTED,
    S1_ELIGIBLE_TIER1,
    S2_TIER1_SHOWN,
    S3_ELIGIBLE_TIER2,
    S4_TIER2_SHOWN,
    S5_ELIGIBLE_TIER3,
    S6_TIER3_VERIFIED_REVEAL,
    S_SOLVED_INDEPENDENT,
    StateTransitionError,
    TutorService,
    lambda_for_state,
)
from student_module.ui.streamlit_views import _k, _sk, verify_teacher_access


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
            exam_vault_path=self.tmp_dir / "exam_vault.json",
            practice_recent_path=self.tmp_dir / "practice_recent.json",
            telemetry_db_path=self.tmp_dir / "telemetry.db",
            redaction_audit_path=self.tmp_dir / "redaction_audit.jsonl",
            vram_lock_path=self.tmp_dir / ".gpu_vram.lock",
            teacher_pin="PIN_GV_E2E_2026",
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
        self.exam_service = ExamSessionService(
            vault=self.vault,
            storage=self.storage,
            grader=self.tutor.grader,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_full_socratic_lifecycle_mandatory_transfer_and_spss_export(self) -> None:
        pid = "HS_10A1_01"
        self.storage.ensure_student(pid, cohort_tag="E2E_TEST")

        code_items = self.vault.get_public_items(loai_cau_hoi="ESSAY_CODE")
        self.assertGreater(len(code_items), 0, "Seed pack phải có bài ESSAY_CODE")
        item = code_items[0]

        session = self.tutor.start_session(pid, item.content_uid)
        self.assertEqual(session.state, S0_UNATTEMPTED)

        # Chat tiếng Việt rác bị từ chối ở S0
        session, diag_chat, _ = self.tutor.submit_attempt(session, "thầy ơi cho em xin gợi ý", dwell_sec=2.0)
        self.assertEqual(diag_chat.status, "NON_CODE_REJECTED")
        self.assertEqual(session.attempt_count, 0)

        # Attempt 0: Nộp mã sai -> S1_ELIGIBLE_TIER1
        code_v1 = "x = -9999\nprint(x)\n"
        session, diag0, _ = self.tutor.submit_attempt(session, code_v1, dwell_sec=12.0)
        self.assertNotEqual(diag0.status, "PASS")
        self.assertEqual(session.state, S1_ELIGIBLE_TIER1)

        session, hint1 = self.tutor.request_hint(session, target_tier=1)
        self.assertEqual(session.state, S2_TIER1_SHOWN)
        self.assertEqual(hint1.tier, 1)
        self.assertTrue(hint1.text.strip())

        # Nộp lại chỉ thêm comment (AST Edit-Delta = 0) -> bị chặn
        code_comment_only = "x = -9999  # chi them chu thich\nprint(x)\n"
        session, diag_c, gate_msg = self.tutor.submit_attempt(session, code_comment_only, dwell_sec=5.0)
        self.assertEqual(diag_c.status, "GATE_REJECTED")
        self.assertEqual(session.state, S2_TIER1_SHOWN)
        self.assertTrue(gate_msg)

        # Attempt 1: Chỉnh sửa cấu trúc AST -> S3_ELIGIBLE_TIER2
        code_v2 = "s = -8888\nfor i in range(2):\n    s += i\nprint(s)\n"
        session, _diag1, _ = self.tutor.submit_attempt(session, code_v2, dwell_sec=15.0)
        self.assertEqual(session.state, S3_ELIGIBLE_TIER2)

        session, hint2 = self.tutor.request_hint(session, target_tier=2)
        self.assertEqual(session.state, S4_TIER2_SHOWN)
        self.assertEqual(hint2.tier, 2)

        # Ping-Pong quay lại code_v1 -> bị chặn!
        session, diag_pp, _ = self.tutor.submit_attempt(session, code_v1, dwell_sec=4.0)
        self.assertEqual(diag_pp.status, "GATE_REJECTED")
        self.assertEqual(session.state, S4_TIER2_SHOWN)

        # Hỏi 2 câu khái niệm SGK hợp lệ; câu thứ 3 bị chặn
        session, q1 = self.tutor.ask_conceptual_question(session, "Vòng lặp for và while khác nhau thế nào?")
        self.assertTrue(q1.text.strip())
        session, q2 = self.tutor.ask_conceptual_question(session, "Hàm range trong Python hoạt động ra sao?")
        self.assertTrue(q2.text.strip())
        with self.assertRaises(StateTransitionError):
            self.tutor.ask_conceptual_question(session, "Câu hỏi thứ 3 phải bị chặn")

        # Attempt 2 -> S5_ELIGIBLE_TIER3
        code_v3 = "n = -7777\nif n > 0:\n    print(n * 2)\nelse:\n    print(-7777)\n"
        session, _diag2, _ = self.tutor.submit_attempt(session, code_v3, dwell_sec=18.0)
        self.assertEqual(session.state, S5_ELIGIBLE_TIER3)

        # Mở Tầng 3 -> S6_TIER3_VERIFIED_REVEAL, 0 dòng TIER3_REVEAL giả
        session, hint3 = self.tutor.request_hint(session, target_tier=3)
        self.assertEqual(session.state, S6_TIER3_VERIFIED_REVEAL)
        self.assertEqual(hint3.tier, 3)
        self.assertEqual(lambda_for_state(session.state), 0.0)
        self.assertTrue(session.transfer_required)

        verified = self.tutor.get_verified_solution(session)
        self.assertIsNotNone(verified)
        assert verified is not None
        self.assertIn("dap_an_mau", verified)

        # TT-01: BẮT BUỘC assertIsNotNone(variant), tuyệt đối không dùng `if variant is not None:`
        variant = self.tutor.get_transfer_variant(session)
        self.assertIsNotNone(variant, f"Phải sinh được biến thể tương đương cho {item.item_id} ({item.bai_hoc})")
        assert variant is not None
        self.assertNotEqual(variant.content_uid, item.content_uid)

        # Tự giải biến thể chuyển giao ở tier=0
        var_canon = self.vault.get_canonical_item(variant.content_uid)
        self.assertIsNotNone(var_canon)
        assert var_canon is not None
        var_sess = self.tutor.start_session(pid, variant.content_uid)
        var_sess, var_diag, _ = self.tutor.submit_attempt(var_sess, var_canon.secret.dap_an_mau, dwell_sec=25.0)
        self.assertEqual(var_diag.status, "PASS")
        self.assertEqual(var_sess.state, S_SOLVED_INDEPENDENT)

        # Kiểm tra xuất CSV chuẩn SPSS (đúng 25 cột, 0 PII, 0 TIER3_REVEAL)
        csv_bytes = self.storage.export_spss_csv_bytes()
        csv_text = csv_bytes.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(tuple(rows[0]), ATTEMPT_COLUMNS)
        self.assertEqual(len(rows[0]), 25)
        self.assertEqual(len(rows), 5)  # header + 3 attempts câu gốc + 1 attempt biến thể
        for r in rows[1:]:
            self.assertNotEqual(r[12], "TIER3_REVEAL")

        # Kiểm tra SQLite Snapshot (.db) hợp lệ
        db_bytes = self.storage.export_db_bytes()
        self.assertGreater(len(db_bytes), 4096)
        snap_path = self.tmp_dir / "snapshot_check.db"
        snap_path.write_bytes(db_bytes)
        conn = sqlite3.connect(snap_path)
        try:
            cnt = conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            self.assertEqual(cnt, 4)
        finally:
            conn.close()

    def test_all_17_lessons_have_non_none_isomorphic_variant_in_vault(self) -> None:
        """SEED-01 & TT-01: Mọi bài học từ Bài 16 đến Bài 32 đều sinh được biến thể đẳng cấu khác None."""
        for lesson in VALID_LESSONS:
            items = self.vault.get_public_items(bai_hoc=lesson, loai_cau_hoi="ESSAY_CODE")
            self.assertGreaterEqual(len(items), 2, f"{lesson} thiếu câu ESSAY_CODE")
            first = items[0]
            variant = self.vault.get_isomorphic_variant(
                blueprint_id=first.blueprint_id,
                exclude_uids={first.content_uid},
                bai_hoc=first.bai_hoc,
                loai_cau_hoi=first.loai_cau_hoi,
                muc_do=first.muc_do,
            )
            self.assertIsNotNone(variant, f"Không tìm/sinh được biến thể cho {lesson} ({first.blueprint_id})")
            assert variant is not None
            self.assertNotEqual(variant.public.content_uid, first.content_uid)

        # Kiểm thử cạn kiệt biến thể EC_WHILE_LIMIT (Bài 21: TH vs VD): liên tiếp 5 lần gọi vẫn khác None
        b21_items = self.vault.get_public_items(bai_hoc="Bài 21", loai_cau_hoi="ESSAY_CODE")
        seen_b21 = {b21_items[0].content_uid}
        for step_idx in range(5):
            next_var = self.vault.get_isomorphic_variant(
                blueprint_id="EC_WHILE_LIMIT",
                exclude_uids=seen_b21,
                bai_hoc="Bài 21",
                loai_cau_hoi="ESSAY_CODE",
                muc_do=b21_items[0].muc_do,
            )
            self.assertIsNotNone(next_var, f"Bài 21 (EC_WHILE_LIMIT) trả None ở lượt chuyển giao #{step_idx + 1}")
            assert next_var is not None
            self.assertNotIn(next_var.public.content_uid, seen_b21)
            seen_b21.add(next_var.public.content_uid)

    def test_end_to_end_pretest_practice_posttest_pipeline(self) -> None:
        """Luồng thực nghiệm khép kín Pre-test -> Luyện tập Thích ứng -> Post-test với 0.000000 nhiễu Elo."""
        pid = "HS_10A1_02"
        self.storage.ensure_student(pid, cohort_tag="EXP_GROUP")

        # Nạp 2 câu vào Vault A cho Pre-test & Post-test
        for idx, ans in enumerate(("A", "B")):
            self.vault.register_exam_vault_item(
                {
                    "id": f"E2E_EX_{idx}",
                    "bai_hoc": f"Bài {16 + idx}",
                    "muc_do": "NB",
                    "loai_cau_hoi": "MCQ",
                    "question_json": {
                        "cau_hoi": f"Câu kiểm tra độc lập số {idx + 1} cho luồng Pre/Post-test?",
                        "A": "Phương án A chuẩn",
                        "B": "Phương án B chuẩn",
                        "C": "Phương án C nhiễu",
                        "D": "Phương án D nhiễu",
                        "dap_an": ans,
                    },
                }
            )

        self.exam_service.create_exam_assignment("PRE_E2E", "Pre-test", assessment_mode="PRE_TEST", time_limit_sec=900)
        pre_sess = self.exam_service.start_or_resume_exam(pid, "PRE_E2E", now_ts="2026-11-01T08:00:00Z")
        # Làm đúng 0/2 ở Pre-test -> 0.0đ
        pre_res = self.exam_service.submit_exam(
            pid,
            "PRE_E2E",
            answers={uid: "D" for uid in pre_sess["item_uids"]},
            now_ts="2026-11-01T08:10:00Z",
        )
        self.assertEqual(pre_res["status"], "SUBMITTED")
        self.assertEqual(pre_res["total_score_10"], 0.0)

        # Hồ sơ luyện tập sau Pre-test vẫn 100% UNASSESSED (0 câu luyện tập bị nhiễm)
        prof_after_pre = self.mastery.get_student_profile(pid, refresh=True)
        self.assertTrue(all(s.n_items == 0 for s in prof_after_pre["lessons"]))

        # Giai đoạn can thiệp: Học sinh nhận Gói Chẩn đoán và giải đúng 2 câu luyện tập
        plan = self.recommender.build_adaptive_practice_set(pid, total_items=6)
        self.assertGreaterEqual(len(plan.items), 6)
        for rec_it in plan.items[:2]:
            canon = self.vault.get_canonical_item(rec_it.public_item.content_uid)
            assert canon is not None
            s_prac = self.tutor.start_session(pid, canon.public.content_uid)
            if canon.public.loai_cau_hoi == "MCQ":
                ans_payload = canon.secret.dap_an
            elif canon.public.loai_cau_hoi == "TRUE_FALSE":
                ans_payload = dict(canon.secret.tf_truth_map)
            elif canon.public.loai_cau_hoi == "SHORT_ANSWER":
                ans_payload = canon.secret.dap_an_ngan
            else:
                ans_payload = canon.secret.dap_an_mau
            s_prac, diag_p, _ = self.tutor.submit_attempt(s_prac, ans_payload, dwell_sec=20.0)
            self.assertEqual(diag_p.status, "PASS")

        snap_before_post = {
            s.axis_key: s.mastery_score for s in self.mastery.get_student_profile(pid, refresh=True)["lessons"]
        }

        # Post-test: làm đúng 2/2 -> 10.0đ, điểm Elo luyện tập giữ nguyên 0.000000 delta
        self.exam_service.create_exam_assignment("POST_E2E", "Post-test", assessment_mode="POST_TEST", time_limit_sec=900)
        post_sess = self.exam_service.start_or_resume_exam(pid, "POST_E2E", now_ts="2026-11-15T08:00:00Z")
        correct_answers = {}
        for uid in post_sess["item_uids"]:
            ex_canon = self.vault.get_exam_vault_canonical_item(uid)
            assert ex_canon is not None
            correct_answers[uid] = ex_canon.secret.dap_an
        post_res = self.exam_service.submit_exam(pid, "POST_E2E", answers=correct_answers, now_ts="2026-11-15T08:12:00Z")
        self.assertEqual(post_res["total_score_10"], 10.0)

        snap_after_post = {
            s.axis_key: s.mastery_score for s in self.mastery.get_student_profile(pid, refresh=True)["lessons"]
        }
        self.assertEqual(snap_before_post, snap_after_post)

    def test_streamlit_portal_apptest_smoke_and_namespaced_keys(self) -> None:
        from streamlit.testing.v1 import AppTest

        code_items = self.vault.get_public_items(loai_cau_hoi="ESSAY_CODE")
        target_uid = code_items[0].content_uid
        sid = "HS_10A1_01"

        app_script = f"""
import sys
from pathlib import Path
sys.path.insert(0, r"{self.repo_root}")
import streamlit as st
from student_module.config import StudentModuleConfig
from student_module.data_access import QuestionVault
from student_module.ui.streamlit_views import render_student_portal, _k, _sk

cfg = StudentModuleConfig(
    repo_root=Path(r"{self.repo_root}"),
    deployment_env="dev",
    inference_mode="deterministic_offline",
    practice_vault_path=Path(r"{self.tmp_dir / 'ui_practice_vault.json'}"),
    exam_vault_path=Path(r"{self.tmp_dir / 'ui_exam_vault.json'}"),
    practice_recent_path=Path(r"{self.tmp_dir / 'ui_practice_recent.json'}"),
    telemetry_db_path=Path(r"{self.tmp_dir / 'ui_telemetry.db'}"),
    redaction_audit_path=Path(r"{self.tmp_dir / 'ui_redaction.jsonl'}"),
    vram_lock_path=Path(r"{self.tmp_dir / '.ui_vram.lock'}"),
)
st.session_state.setdefault(_k("student_id"), "{sid}")
q_key = _sk("{sid}", "active_queue")
if q_key not in st.session_state:
    vault = QuestionVault(cfg)
    item = vault.get_public_item(r"{target_uid}")
    st.session_state[q_key] = [item]
    st.session_state[_sk("{sid}", "active_index")] = 0
render_student_portal(config=cfg)
"""
        at = AppTest.from_string(app_script, default_timeout=25)
        at.run()
        self.assertEqual(len(at.exception), 0, f"Initial render exceptions: {at.exception}")

        code_key = _sk(sid, f"code_{target_uid}")
        submit_key = _sk(sid, f"submit_code_{target_uid}")
        hint1_key = _sk(sid, f"hint_t1_{target_uid}")

        at.text_area(key=code_key).set_value("x = -9999\nprint(x)\n").run()
        at.button(key=submit_key).click().run()
        self.assertEqual(len(at.exception), 0, f"Submit attempt exceptions: {at.exception}")
        self.assertFalse(at.button(key=hint1_key).disabled)

        at.button(key=hint1_key).click().run()
        self.assertEqual(len(at.exception), 0, f"Tier 1 hint exceptions: {at.exception}")

        # Comment-only retry -> GATE_REJECTED
        at.text_area(key=code_key).set_value("x = -9999  # chi them chu thich\nprint(x)\n").run()
        at.button(key=submit_key).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertTrue(at.session_state[_sk(sid, f"last_gate_rejected_{target_uid}")])
        self.assertGreater(len(at.warning), 0)

    def test_streamlit_embedded_mode_and_two_student_session_state_isolation(self) -> None:
        """ARCH-06: embedded=True không đụng st.sidebar và đổi student_id không rò trạng thái học sinh trước."""
        from streamlit.testing.v1 import AppTest

        self.assertNotEqual(_sk("HS_10A1_01", "active_queue"), _sk("HS_10A1_02", "active_queue"))

        app_script = f"""
import sys
from pathlib import Path
sys.path.insert(0, r"{self.repo_root}")
import streamlit as st
from student_module.config import StudentModuleConfig
from student_module.ui.streamlit_views import render_student_portal, _sk

cfg = StudentModuleConfig(
    repo_root=Path(r"{self.repo_root}"),
    deployment_env="dev",
    inference_mode="deterministic_offline",
    practice_vault_path=Path(r"{self.tmp_dir / 'emb_practice_vault.json'}"),
    exam_vault_path=Path(r"{self.tmp_dir / 'emb_exam_vault.json'}"),
    practice_recent_path=Path(r"{self.tmp_dir / 'emb_practice_recent.json'}"),
    telemetry_db_path=Path(r"{self.tmp_dir / 'emb_telemetry.db'}"),
    redaction_audit_path=Path(r"{self.tmp_dir / 'emb_redaction.jsonl'}"),
    vram_lock_path=Path(r"{self.tmp_dir / '.emb_vram.lock'}"),
)
st.session_state[_sk("HS_10A1_01", "secret_draft")] = "DRAFT_ONLY_FOR_01"
render_student_portal(config=cfg, embedded=True)
"""
        at = AppTest.from_string(app_script, default_timeout=25)
        at.run()
        self.assertEqual(len(at.exception), 0, f"Embedded render exceptions: {at.exception}")
        self.assertEqual(len(at.sidebar), 0, "embedded=True không được ghi bất kỳ widget nào vào st.sidebar!")
        self.assertNotIn(_sk("HS_10A1_02", "secret_draft"), at.session_state)

    def test_teacher_rbac_pin_gate_rejects_unauthorized_access(self) -> None:
        """STOR-03: Cổng xác thực Giáo viên từ chối PIN rỗng / sai và chỉ mở khi đúng PIN."""
        self.assertFalse(verify_teacher_access(self.config, self.storage, ""))
        self.assertFalse(verify_teacher_access(self.config, self.storage, "123456"))
        self.assertTrue(verify_teacher_access(self.config, self.storage, "PIN_GV_E2E_2026"))

    def test_streamlit_apptest_teacher_pin_unlock_create_pretest_and_exam_tab_flow(self) -> None:
        """
        AppTest E2E thực tế:
        1. Nhập sai PIN -> bị từ chối, không mở bảng quản trị.
        2. Nhập đúng `STUDENT_TEACHER_PIN` -> mở khóa Tab Quản trị Giáo viên, render trọn vẹn
           0 lỗi (bao gồm `export_spss_csv_bytes(extended=False)`, `extended=True`, `export_db_bytes`).
        3. Tạo 1 bài kiểm tra `PRE_TEST` ngay trên Tab Quản trị Giáo viên (không làm hao hụt Vault B).
        4. Chuyển sang Tab Kiểm tra Độc lập (`at.tabs[1]`), hiển thị đề thi 4 dạng (MCQ, TRUE_FALSE,
           SHORT_ANSWER, ESSAY_CODE), khóa 100% gợi ý Socratic, lưu nháp, nộp bài đạt 10.00/10.00
           và bảo toàn 0.000000 nhiễu Elo luyện tập.
        """
        import json as _json
        from streamlit.testing.v1 import AppTest

        sid = "HS_10A1_05"
        prac_path = self.tmp_dir / "adm_practice_vault.json"
        exam_path = self.tmp_dir / "adm_exam_vault.json"
        recent_path = self.tmp_dir / "adm_practice_recent.json"
        db_path = self.tmp_dir / "adm_telemetry.db"
        red_path = self.tmp_dir / "adm_redaction.jsonl"
        lock_path = self.tmp_dir / ".adm_vram.lock"

        app_script = f"""
import sys
from pathlib import Path
sys.path.insert(0, r"{self.repo_root}")
import streamlit as st
from student_module.config import StudentModuleConfig
from student_module.ui.streamlit_views import render_student_portal, _k

cfg = StudentModuleConfig(
    repo_root=Path(r"{self.repo_root}"),
    deployment_env="dev",
    inference_mode="deterministic_offline",
    teacher_pin="PIN_GV_E2E_2026",
    practice_vault_path=Path(r"{prac_path}"),
    exam_vault_path=Path(r"{exam_path}"),
    practice_recent_path=Path(r"{recent_path}"),
    legacy_question_bank_path=Path(r"{self.tmp_dir / 'empty_legacy_bank.json'}"),
    telemetry_db_path=Path(r"{db_path}"),
    redaction_audit_path=Path(r"{red_path}"),
    vram_lock_path=Path(r"{lock_path}"),
)
st.session_state.setdefault(_k("student_id"), "{sid}")
render_student_portal(config=cfg)
"""
        at = AppTest.from_string(app_script, default_timeout=30)
        at.run()
        self.assertEqual(len(at.exception), 0, f"Initial render exceptions: {at.exception}")
        self.assertEqual(len(at.tabs), 4)

        # Ghi nhận số câu Vault B ban đầu trước khi tạo đề Vault A
        check_cfg = StudentModuleConfig(
            repo_root=self.repo_root,
            inference_mode="deterministic_offline",
            practice_vault_path=prac_path,
            exam_vault_path=exam_path,
            practice_recent_path=recent_path,
            legacy_question_bank_path=self.tmp_dir / "empty_legacy_bank.json",
            telemetry_db_path=db_path,
        )
        vault_before = QuestionVault(check_cfg)
        initial_vault_b_count = vault_before.practice_count
        self.assertGreaterEqual(initial_vault_b_count, 60)

        # 1. Nhập sai PIN -> bị chặn, không mở khóa
        at.text_input(key=_k("teacher_pin_input")).set_value("WRONG_PIN_000").run()
        at.button(key=_k("teacher_pin_btn")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertFalse(
            at.session_state[_k("teacher_authenticated")]
            if _k("teacher_authenticated") in at.session_state
            else False
        )
        self.assertTrue(
            any("Từ chối truy cập" in e.value for e in at.tabs[3].error),
            f"Phải báo lỗi từ chối PIN sai: {at.tabs[3].error}",
        )

        # 2. Nhập đúng STUDENT_TEACHER_PIN -> mở khóa Tab Quản trị Giáo viên & render 0 lỗi
        at.text_input(key=_k("teacher_pin_input")).set_value("PIN_GV_E2E_2026").run()
        at.button(key=_k("teacher_pin_btn")).click().run()
        self.assertEqual(
            len(at.exception),
            0,
            f"Admin unlock render exceptions: {at.exception}",
        )
        self.assertTrue(at.session_state[_k("teacher_authenticated")])
        self.assertTrue(
            any("Đã xác thực quyền Quản trị Giáo viên" in s.value for s in at.tabs[3].success)
        )

        # 3. Tạo 1 bài kiểm tra PRE_TEST ngay trên Tab Quản trị Giáo viên
        pre_aid = "PRE_TIN10_APPTEST"
        at.selectbox(key=_k("admin_exam_mode")).select("PRE_TEST").run()
        at.text_input(key=_k("admin_exam_id")).set_value(pre_aid).run()
        at.text_input(key=_k("admin_exam_title")).set_value("Đề Pre-test Chủ đề F (AppTest)").run()
        at.number_input(key=_k("admin_exam_minutes")).set_value(25).run()
        at.number_input(key=_k("admin_exam_qcount")).set_value(4).run()
        at.button(key=_k("admin_create_exam_btn")).click().run()
        self.assertEqual(
            len(at.exception),
            0,
            f"Create PRE_TEST exceptions: {at.exception}",
        )
        self.assertTrue(
            any(pre_aid in s.value for s in at.tabs[3].success),
            f"Phải xác nhận tạo thành công {pre_aid}: {at.tabs[3].success}",
        )

        # Kiểm chứng Vault B không mất bất kỳ câu luyện tập nào sau khi khởi tạo đề Vault A
        vault_after = QuestionVault(check_cfg)
        self.assertEqual(vault_after.practice_count, initial_vault_b_count)
        self.assertEqual(len(vault_after.list_exam_vault_canonical_items()), 4)

        # 4. Chuyển sang Tab Kiểm tra Độc lập (`at.tabs[1]`): thấy đề PRE_TEST & bấm Bắt đầu làm bài
        exam_tab = at.tabs[1]
        sel_widget = at.selectbox(key=_sk(sid, "exam_select_aid"))
        self.assertTrue(
            any("Đề Pre-test Chủ đề F (AppTest)" in str(opt) for opt in sel_widget.options),
            f"Selectbox Tab Thi phải hiển thị đề vừa tạo: {sel_widget.options}",
        )
        self.assertEqual(sel_widget.value, pre_aid)

        start_btn_key = _sk(sid, f"start_exam_{pre_aid}")
        at.button(key=start_btn_key).click().run()
        self.assertEqual(
            len(at.exception),
            0,
            f"Start PRE_TEST in exam tab exceptions: {at.exception}",
        )

        # Kiểm chứng Tab Kiểm tra Độc lập hiển thị đầy đủ đồng hồ Server, khóa Socratic và 4 câu đề thi
        exam_tab = at.tabs[1]
        self.assertTrue(
            any("Gợi ý Socratic: **ĐÃ KHÓA**" in w.value for w in exam_tab.warning),
            f"Phải hiển thị banner khóa Socratic trong Tab Thi: {exam_tab.warning}",
        )
        exam_markdown_blob = "\n".join(m.value for m in exam_tab.markdown)
        for q_idx in (1, 2, 3, 4):
            self.assertIn(f"**Câu {q_idx} (", exam_markdown_blob)
        exam_button_keys = [b.key for b in exam_tab.button]
        self.assertFalse(
            any("hint_t" in (k or "") for k in exam_button_keys),
            f"Tab Kiểm tra Độc lập tuyệt đối không được có nút gợi ý Socratic: {exam_button_keys}",
        )

        # Điền đáp án đúng cho cả 4 dạng câu hỏi (MCQ, TRUE_FALSE, SHORT_ANSWER, ESSAY_CODE) trên giao diện Thi
        for exam_item in vault_after.list_exam_vault_canonical_items():
            uid = exam_item.public.content_uid
            qtype = exam_item.public.loai_cau_hoi
            if qtype == "MCQ":
                at.radio(key=_sk(sid, f"exam_ans_{pre_aid}_{uid}")).set_value(
                    exam_item.secret.dap_an
                ).run()
            elif qtype == "TRUE_FALSE":
                for sub_k, truth_val in sorted(exam_item.secret.tf_truth_map.items()):
                    at.radio(
                        key=_sk(sid, f"exam_ans_{pre_aid}_{uid}_{sub_k}")
                    ).set_value("Đúng" if truth_val else "Sai").run()
            elif qtype == "SHORT_ANSWER":
                at.text_input(key=_sk(sid, f"exam_ans_{pre_aid}_{uid}")).set_value(
                    exam_item.secret.dap_an_ngan
                ).run()
            elif qtype == "ESSAY_CODE":
                at.text_area(key=_sk(sid, f"exam_ans_{pre_aid}_{uid}")).set_value(
                    exam_item.secret.dap_an_mau
                ).run()

        # Bấm Lưu nháp rồi Nộp bài kiểm tra chính thức
        at.button(key=_sk(sid, f"exam_save_{pre_aid}")).click().run()
        self.assertEqual(len(at.exception), 0, f"Save draft exceptions: {at.exception}")
        self.assertTrue(
            any("Đã lưu nháp" in s.value for s in at.tabs[1].success)
        )

        at.button(key=_sk(sid, f"exam_submit_{pre_aid}")).click().run()
        self.assertEqual(len(at.exception), 0, f"Submit exam exceptions: {at.exception}")
        self.assertTrue(
            any("10.00 / 10.00" in s.value for s in at.tabs[1].success),
            f"Phải chấm đạt 10.00 / 10.00 cho 4 dạng câu hỏi: {at.tabs[1].success}",
        )

        # Kiểm chứng file CSV SPSS 25 cột & 29 cột mở rộng + 0.000000 nhiễm Elo luyện tập
        live_storage = TelemetryStorage(db_path)
        try:
            rows_25 = list(
                csv.reader(
                    io.StringIO(
                        live_storage.export_spss_csv_bytes(extended=False).decode("utf-8-sig")
                    )
                )
            )
            self.assertEqual(tuple(rows_25[0]), ATTEMPT_COLUMNS)
            self.assertEqual(len(rows_25), 5)  # header + 4 câu PRE_TEST

            rows_29 = list(
                csv.DictReader(
                    io.StringIO(
                        live_storage.export_spss_csv_bytes(extended=True).decode("utf-8-sig")
                    )
                )
            )
            self.assertEqual(tuple(rows_29[0].keys()), ATTEMPT_EXTENDED_COLUMNS)
            self.assertTrue(all(r["assessment_mode"] == "PRE_TEST" for r in rows_29))
            self.assertTrue(all(r["assignment_id"] == pre_aid for r in rows_29))

            prof = MasteryEngine(live_storage).get_student_profile(sid, refresh=True)
            self.assertTrue(all(s.n_items == 0 for s in prof["lessons"]))
        finally:
            live_storage.close()

    def test_streamlit_apptest_admin_release_quarantine_mastery_and_logout(self) -> None:
        """
        AppTest kiểm thử trọn vẹn các nút còn lại sau khi mở khóa Quản trị Giáo viên:
        - Hàng đợi Kiểm dịch (`quarantined_items`): sửa JSON câu `ESSAY_CODE` lỗi stub `pass` -> duyệt vào Vault B.
        - Form Phát hành Câu hỏi mới vào Vault B (`teacher_release_form_v2`).
        - Tab Hồ sơ Năng lực: tạo bộ bài bù lỗ hổng `60/20/20` (`btn_remediate_from_tab2`).
        - Tab Luyện tập: tạo Bộ Chẩn đoán 8 câu (`btn_diag_pack`) & Bộ Ôn tập Thích ứng (`btn_adapt_pack`).
        - Nút `Đăng xuất GV` (`teacher_logout_btn`).
        """
        import json as _json
        from streamlit.testing.v1 import AppTest

        sid = "HS_10A1_06"
        prac_path = self.tmp_dir / "q_practice_vault.json"
        exam_path = self.tmp_dir / "q_exam_vault.json"
        recent_path = self.tmp_dir / "q_practice_recent.json"
        db_path = self.tmp_dir / "q_telemetry.db"
        red_path = self.tmp_dir / "q_redaction.jsonl"
        lock_path = self.tmp_dir / ".q_vram.lock"

        prep_cfg = StudentModuleConfig(
            repo_root=self.repo_root,
            deployment_env="dev",
            inference_mode="deterministic_offline",
            teacher_pin="PIN_GV_E2E_2026",
            practice_vault_path=prac_path,
            exam_vault_path=exam_path,
            practice_recent_path=recent_path,
            legacy_question_bank_path=self.tmp_dir / "empty_legacy_q.json",
            telemetry_db_path=db_path,
            redaction_audit_path=red_path,
            vram_lock_path=lock_path,
        )
        prep_vault = QuestionVault(prep_cfg)
        base_count = prep_vault.practice_count

        # Đưa 1 câu ESSAY_CODE stub `pass` vào hàng đợi kiểm dịch trước khi mở AppTest
        quarantined_raw = {
            "id": "QUAR_STUB_EC_01",
            "bai_hoc": "Bài 20",
            "muc_do": "TH",
            "loai_cau_hoi": "ESSAY_CODE",
            "question_json": {
                "tinh_huong": "Cho danh sách doanh_thu_ngay = [10, 25, 30].",
                "yeu_cau_hoc_sinh": "Tính và in tổng các phần tử trong danh sách doanh_thu_ngay.",
                "dap_an_mau": "pass",
            },
        }
        with self.assertRaises(ValueError):
            prep_vault.release_teacher_item_to_practice(quarantined_raw)
        q_list = prep_vault.list_quarantined_items()
        self.assertEqual(len(q_list), 1)
        q_uid = q_list[0].public.content_uid

        app_script = f"""
import sys
from pathlib import Path
sys.path.insert(0, r"{self.repo_root}")
import streamlit as st
from student_module.config import StudentModuleConfig
from student_module.ui.streamlit_views import render_student_portal, _k

cfg = StudentModuleConfig(
    repo_root=Path(r"{self.repo_root}"),
    deployment_env="dev",
    inference_mode="deterministic_offline",
    teacher_pin="PIN_GV_E2E_2026",
    practice_vault_path=Path(r"{prac_path}"),
    exam_vault_path=Path(r"{exam_path}"),
    practice_recent_path=Path(r"{recent_path}"),
    legacy_question_bank_path=Path(r"{self.tmp_dir / 'empty_legacy_q.json'}"),
    telemetry_db_path=Path(r"{db_path}"),
    redaction_audit_path=Path(r"{red_path}"),
    vram_lock_path=Path(r"{lock_path}"),
)
st.session_state.setdefault(_k("student_id"), "{sid}")
render_student_portal(config=cfg)
"""
        at = AppTest.from_string(app_script, default_timeout=30)
        at.run()
        self.assertEqual(len(at.exception), 0)

        # Mở khóa Quản trị Giáo viên
        at.text_input(key=_k("teacher_pin_input")).set_value("PIN_GV_E2E_2026").run()
        at.button(key=_k("teacher_pin_btn")).click().run()
        self.assertEqual(len(at.exception), 0, f"Admin unlock exceptions: {at.exception}")

        # 1. Sửa JSON câu hỏi trong Hàng đợi Kiểm dịch & bấm Duyệt vào Vault B
        fixed_dict = _json.loads(at.text_area(key=_k(f"quar_edit_{q_uid}")).value)
        fixed_dict["secret"]["dap_an_mau"] = (
            "doanh_thu_ngay = [10, 25, 30]\n"
            "tong_dt = 0\n"
            "for v in doanh_thu_ngay:\n"
            "    tong_dt += v\n"
            "print(tong_dt)\n"
        )
        fixed_dict["public"]["visible_tests"] = [
            {
                "name": "vis_1",
                "is_hidden": False,
                "var_overrides": {"doanh_thu_ngay": [10, 25, 30]},
                "expected_stdout": "65",
            }
        ]
        fixed_dict["secret"]["hidden_tests"] = [
            {
                "name": "hid_1",
                "is_hidden": True,
                "var_overrides": {"doanh_thu_ngay": [1, 2, 3]},
                "expected_stdout": "6",
            },
            {
                "name": "hid_2",
                "is_hidden": True,
                "var_overrides": {"doanh_thu_ngay": [0, 100]},
                "expected_stdout": "100",
            },
        ]
        at.text_area(key=_k(f"quar_edit_{q_uid}")).set_value(
            _json.dumps(fixed_dict, ensure_ascii=False, indent=2)
        ).run()
        at.button(key=_k(f"quar_approve_{q_uid}")).click().run()
        self.assertEqual(len(at.exception), 0, f"Quarantine approve exceptions: {at.exception}")

        vault_reloaded = QuestionVault(prep_cfg)
        self.assertEqual(len(vault_reloaded.list_quarantined_items()), 0)
        self.assertEqual(vault_reloaded.practice_count, base_count + 1)

        # 2. Kiểm tra báo lỗi khi tạo bài kiểm tra với Mã bài rỗng (edge case đầu vào rỗng)
        at.text_input(key=_k("admin_exam_id")).set_value("   ").run()
        at.button(key=_k("admin_create_exam_btn")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertTrue(
            any("Vui lòng nhập đầy đủ" in e.value for e in at.tabs[3].error),
            f"Phải báo lỗi khi Mã bài kiểm tra rỗng: {at.tabs[3].error}",
        )

        # 3. Phát hành đủ cả 4 dạng câu hỏi (MCQ, TRUE_FALSE, SHORT_ANSWER, ESSAY_CODE) từ Form Giáo viên vào Vault B
        for idx_t, qtype in enumerate(("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE"), start=1):
            at.selectbox(key=_k("rel_qtype_select")).select(qtype).run()
            self.assertEqual(len(at.exception), 0, f"Select {qtype} exceptions: {at.exception}")
            release_submit_btns = [
                b for b in at.tabs[3].button if "Kiểm chứng & Phát hành vào Vault B" in b.label
            ]
            self.assertEqual(len(release_submit_btns), 1)
            release_submit_btns[0].click().run()
            self.assertEqual(len(at.exception), 0, f"Release {qtype} exceptions: {at.exception}")

        vault_after_rel = QuestionVault(prep_cfg)
        self.assertEqual(vault_after_rel.practice_count, base_count + 1 + 4)

        # 4. Kiểm thử toàn bộ các nút ở Tab Hồ sơ Năng lực & 3 chế độ ở Tab Luyện tập (kể cả lọc rỗng & chuyển câu)
        at.button(key=_sk(sid, "btn_remediate_from_tab2")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertGreater(len(at.session_state[_sk(sid, "active_queue")]), 1)

        at.button(key=_sk(sid, "nav_next")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertEqual(at.session_state[_sk(sid, "active_index")], 1)
        at.button(key=_sk(sid, "nav_prev")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertEqual(at.session_state[_sk(sid, "active_index")], 0)

        at.radio(key=_sk(sid, "practice_mode_radio")).set_value(
            "Bộ Chẩn đoán Khởi đầu (8 câu)"
        ).run()
        at.button(key=_sk(sid, "btn_diag_pack")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertEqual(len(at.session_state[_sk(sid, "active_queue")]), 8)

        at.radio(key=_sk(sid, "practice_mode_radio")).set_value(
            "Lọc tự do theo Bài 16–32 / Dạng câu / Mức độ"
        ).run()
        at.selectbox(key=_sk(sid, "filter_lesson")).select("Bài 32").run()
        at.selectbox(key=_sk(sid, "filter_type")).select("TRUE_FALSE").run()
        at.selectbox(key=_sk(sid, "filter_diff")).select("VD").run()
        at.button(key=_sk(sid, "btn_filter_load")).click().run()
        self.assertEqual(len(at.exception), 0)

        # 5. Đăng xuất Giáo viên
        at.button(key=_k("teacher_logout_btn")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertFalse(at.session_state[_k("teacher_authenticated")])

    def test_tier3_transfer_consistency_closed_exam_resilience_and_stale_queue_purge(self) -> None:
        """
        Kiểm thử hồi quy liên hoàn:
        1. Mở Tầng 3 trên câu tự soạn (`blueprint_id=""`) -> `get_transfer_variant` luôn trả về
           đúng `session.transfer_variant_uid`, giải đúng ở Tier 0 cập nhật `transfer_completed=True`.
        2. Chặn tạo trùng `assignment_id` khác chế độ (`PRE_TEST` vs `POST_TEST`), đóng đề qua nút
           Admin không làm gãy `KeyError` với học sinh đã thi xong nhưng chặn học sinh mới.
        3. Khi câu đang nằm trong `active_queue` của học sinh bị loại khỏi Vault B do đăng ký đề thi
           Vault A trùng khớp, giao diện tự lọc sạch `active_queue` không văng `KeyError`.
        """
        from streamlit.testing.v1 import AppTest
        from student_module.ui.streamlit_views import build_teacher_release_payload

        # (1) Tier 3 transfer variant determinism & transfer_completed sync
        custom_sa = build_teacher_release_payload(
            bai_hoc="Bài 20",
            muc_do="TH",
            loai_cau_hoi="SHORT_ANSWER",
            stem="Tính tổng các bội số của 4 trong range(4, 17, 4) cho bài kiểm chứng chuyển giao riêng.",
            dap_an_ngan="40",
        )
        released_sa = self.vault.release_teacher_item_to_practice(custom_sa)
        self.assertEqual(released_sa.public.blueprint_id, "")

        sid_t3 = "HS_10A1_15"
        sess = self.tutor.start_or_resume_session(sid_t3, released_sa.public.content_uid)
        sess, _, _ = self.tutor.submit_attempt(sess, "10")
        sess, _ = self.tutor.request_hint(sess, 1)
        sess, _, _ = self.tutor.submit_attempt(sess, "20")
        sess, _ = self.tutor.request_hint(sess, 2)
        sess, _, _ = self.tutor.submit_attempt(sess, "30")
        sess, _ = self.tutor.request_hint(sess, 3)
        self.assertTrue(sess.transfer_required)
        self.assertTrue(bool(sess.transfer_variant_uid))

        v_call_1 = self.tutor.get_transfer_variant(sess)
        v_call_2 = self.tutor.get_transfer_variant(sess)
        self.assertIsNotNone(v_call_1)
        self.assertIsNotNone(v_call_2)
        assert v_call_1 is not None and v_call_2 is not None
        self.assertEqual(v_call_1.content_uid, sess.transfer_variant_uid)
        self.assertEqual(v_call_2.content_uid, sess.transfer_variant_uid)

        var_canon = self.vault.get_canonical_item(v_call_1.content_uid)
        self.assertIsNotNone(var_canon)
        assert var_canon is not None
        if var_canon.public.loai_cau_hoi == "SHORT_ANSWER":
            correct_payload: object = var_canon.secret.dap_an_ngan
        elif var_canon.public.loai_cau_hoi == "MCQ":
            correct_payload = var_canon.secret.dap_an
        elif var_canon.public.loai_cau_hoi == "TRUE_FALSE":
            correct_payload = dict(var_canon.secret.tf_truth_map)
        else:
            correct_payload = var_canon.secret.dap_an_mau

        var_sess = self.tutor.start_or_resume_session(sid_t3, v_call_1.content_uid)
        var_sess, var_diag, _ = self.tutor.submit_attempt(var_sess, correct_payload)
        self.assertEqual(var_diag.status, "PASS")
        reloaded_orig = self.tutor.start_or_resume_session(sid_t3, released_sa.public.content_uid)
        self.assertTrue(reloaded_orig.transfer_completed)

        # (2) Cross-mode assignment_id collision guard + close/reopen & stale queue purge in AppTest
        prac_p = self.tmp_dir / "resil_practice.json"
        exam_p = self.tmp_dir / "resil_exam.json"
        rec_p = self.tmp_dir / "resil_recent.json"
        db_p = self.tmp_dir / "resil_telemetry.db"
        red_p = self.tmp_dir / "resil_red.jsonl"
        lock_p = self.tmp_dir / ".resil_vram.lock"

        app_script = f"""
import sys
from pathlib import Path
sys.path.insert(0, r"{self.repo_root}")
import streamlit as st
from student_module.config import StudentModuleConfig
from student_module.ui.streamlit_views import render_student_portal, _k

cfg = StudentModuleConfig(
    repo_root=Path(r"{self.repo_root}"),
    deployment_env="dev",
    inference_mode="deterministic_offline",
    teacher_pin="PIN_GV_E2E_2026",
    practice_vault_path=Path(r"{prac_p}"),
    exam_vault_path=Path(r"{exam_p}"),
    practice_recent_path=Path(r"{rec_p}"),
    legacy_question_bank_path=Path(r"{self.tmp_dir / 'empty_resil_bank.json'}"),
    telemetry_db_path=Path(r"{db_p}"),
    redaction_audit_path=Path(r"{red_p}"),
    vram_lock_path=Path(r"{lock_p}"),
)
st.session_state.setdefault(_k("student_id"), "HS_10A1_16")
render_student_portal(config=cfg)
"""
        at = AppTest.from_string(app_script, default_timeout=30)
        at.run()
        self.assertEqual(len(at.exception), 0)

        # Mở khóa GV, tạo PRE_CHUDE_F_01 mặc định, sau đó chuyển POST_TEST kiểm tra tự nhảy mã POST_CHUDE_F_01
        at.text_input(key=_k("teacher_pin_input")).set_value("PIN_GV_E2E_2026").run()
        at.button(key=_k("teacher_pin_btn")).click().run()
        at.button(key=_k("admin_create_exam_btn")).click().run()
        self.assertEqual(len(at.exception), 0)

        at.selectbox(key=_k("admin_exam_mode")).select("POST_TEST").run()
        self.assertEqual(at.text_input(key=_k("admin_exam_id")).value, "POST_CHUDE_F_01")

        # Nếu cố tình ép trùng mã PRE_CHUDE_F_01 cho POST_TEST -> bị chặn an toàn, không ghi đè PRE_TEST
        at.text_input(key=_k("admin_exam_id")).set_value("PRE_CHUDE_F_01").run()
        at.button(key=_k("admin_create_exam_btn")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertTrue(any("đã tồn tại ở chế độ" in e.value for e in at.tabs[3].error))

        # Học sinh HS_10A1_16 bắt đầu và nộp PRE_CHUDE_F_01, sau đó GV bấm Đóng đề PRE_CHUDE_F_01
        at.button(key=_sk("HS_10A1_16", "start_exam_PRE_CHUDE_F_01")).click().run()
        at.button(key=_sk("HS_10A1_16", "exam_submit_PRE_CHUDE_F_01")).click().run()
        self.assertEqual(len(at.exception), 0)

        at.button(key=_k("admin_toggle_exam_PRE_CHUDE_F_01")).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertTrue(any("Đã nộp bài" in s.value for s in at.tabs[1].success))

        # Học sinh mới chưa thi sẽ bị từ chối khi gọi start_or_resume_exam trên đề đã đóng
        live_cfg = StudentModuleConfig(
            repo_root=self.repo_root,
            inference_mode="deterministic_offline",
            practice_vault_path=prac_p,
            exam_vault_path=exam_p,
            practice_recent_path=rec_p,
            legacy_question_bank_path=self.tmp_dir / "empty_resil_bank.json",
            telemetry_db_path=db_p,
        )
        live_vault = QuestionVault(live_cfg)
        live_store = TelemetryStorage(db_p)
        try:
            live_exam_svc = ExamSessionService(live_vault, live_store)
            with self.assertRaises(KeyError):
                live_exam_svc.start_or_resume_exam("HS_10A1_99", "PRE_CHUDE_F_01")

            # (3) Loại câu đầu tiên trong active_queue của HS_10A1_16 bằng cách đưa bản giống hệt vào Vault A
            queued_first = at.session_state[_sk("HS_10A1_16", "active_queue")][0]
            queued_canon = live_vault.get_canonical_item(queued_first.content_uid)
            self.assertIsNotNone(queued_canon)
            assert queued_canon is not None
            live_vault.register_exam_vault_item(queued_canon.to_dict())
            self.assertIsNone(live_vault.get_public_item(queued_first.content_uid))
        finally:
            live_store.close()

        # Rerun giao diện khi câu đầu tiên của active_queue đã bị gỡ khỏi Vault B -> 0 lỗi KeyError!
        at.run()
        self.assertEqual(len(at.exception), 0, f"Stale active_queue caused exception: {at.exception}")
        new_first = at.session_state[_sk("HS_10A1_16", "active_queue")][0]
        self.assertNotEqual(new_first.content_uid, queued_first.content_uid)

    def test_upstream_v300_safety_git_status_and_branch_boundary(self) -> None:
        """Kiểm tra cả git status --porcelain (chống lọt tệp runtime/rác) lẫn hợp đồng chữ ký core/."""
        import os
        import sys

        # Kiểm chứng hợp đồng chữ ký với tầng core/ trong subprocess cô lập
        # (giữ sạch sys.modules 0-VRAM cho bộ kiểm thử SGKStore / student_module)
        sig_script = (
            "import inspect, core.generator as g, core.exam_assembler as a, core.sandbox as s; "
            "gp = inspect.signature(g.generate_question).parameters; "
            "ap = inspect.signature(a.assemble_exam).parameters; "
            "sp = inspect.signature(s.cham_code_python).parameters; "
            "assert 'bai_hoc' in gp and 'loai_cau_hoi' in gp; "
            "assert 'specs' in ap and len(sp) >= 1"
        )
        sig_proc = subprocess.run(
            [sys.executable, "-B", "-c", sig_script],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            sig_proc.returncode,
            0,
            f"Hợp đồng chữ ký core/ bị lỗi: {sig_proc.stderr or sig_proc.stdout}",
        )

        branch_proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        branch_name = branch_proc.stdout.strip()
        strict_boundary = (
            branch_name == "fix/student-module-v2"
            or os.environ.get("STRICT_V300_BOUNDARY") == "1"
        )

        status_proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=True,
        )

        if not strict_boundary:
            # Trên nhánh main và các nhánh tích hợp toàn dự án (LMS + Core + Student Module):
            # cấm tuyệt đối tệp runtime/nháp (.db, .secret_key, .tmp, .lock) lọt vào git status
            forbidden_suffixes = (".db", ".db-wal", ".db-shm", ".tmp", ".lock", ".secret_key", ".pyc")
            leaked_runtime: list[str] = []
            for ln in status_proc.stdout.splitlines():
                if len(ln) < 4:
                    continue
                rel = ln[3:].strip().strip('"').replace("\\", "/")
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip('"')
                if rel == ".env":
                    continue
                low_rel = rel.lower()
                if low_rel.endswith(forbidden_suffixes) or "/__pycache__/" in f"/{low_rel}":
                    leaked_runtime.append(rel)
            self.assertEqual(
                leaked_runtime,
                [],
                f"Phát hiện tệp runtime/nháp bị lọt vào git status: {leaked_runtime}",
            )
            return

        for line in status_proc.stdout.splitlines():
            if len(line) < 4:
                continue
            rel_path = line[3:].strip().strip('"').replace("\\", "/")
            if " -> " in rel_path:
                rel_path = rel_path.split(" -> ", 1)[1].strip('"')
            if line.startswith("?? ") and rel_path == ".env":
                # Tệp .env chứa khóa API cục bộ của người dùng, tuyệt đối không commit lên Git
                continue
            if rel_path:
                self.assertTrue(
                    rel_path.startswith("student_module/"),
                    f"Phát hiện tệp ngoài student_module/ trong git status: {line}",
                )

        diff_proc = subprocess.run(
            ["git", "diff", "--name-only", "2f44e1e", "--", ".", ":!student_module"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        leaked = [ln.strip() for ln in diff_proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(leaked, [], f"Tệp gốc v3.0.0 (2f44e1e) ngoài student_module/ bị sửa: {leaked}")

    def test_embedded_posttest_sus_tam_survey_and_admin_merged_spss_download(self) -> None:
        """
        Kiểm thử E2E khảo sát SUS/TAM nhúng trực tiếp (`embedded=True`):
        1. Giáo viên mở khóa PIN ở Tab 4, tạo bài `POST_TEST`.
        2. Học sinh hoàn thành và nộp `POST_TEST` -> giao diện tự bung Form Khảo sát SUS/TAM ngay dưới kết quả thi.
        3. Học sinh nộp phiếu khảo sát có chứa PII trong góp ý mở -> lưu thành công, tẩy sạch PII, tính đúng SUS.
        4. Tab 4 Quản trị Giáo viên hiển thị số phiếu đã thu (`1`) và xuất đủ `survey_spss.csv` + `merged_research_spss.csv`.
        """
        import csv
        import io
        from streamlit.testing.v1 import AppTest
        from student_module.ui.streamlit_views import _k, _sk

        prac_path = self.tmp_dir / "srv_practice_vault.json"
        exam_path = self.tmp_dir / "srv_exam_vault.json"
        recent_path = self.tmp_dir / "srv_recent.json"
        db_path = self.tmp_dir / "srv_e2e.sqlite3"
        audit_path = self.tmp_dir / "srv_audit.jsonl"
        lock_path = self.tmp_dir / "srv_vram.lock"
        sid = "HS_10A1_22"

        app_script = f"""
from pathlib import Path
import streamlit as st
from student_module.config import StudentModuleConfig
from student_module.ui.streamlit_views import render_student_portal, _k

cfg = StudentModuleConfig(
    repo_root=Path(r"{self.repo_root}"),
    deployment_env="dev",
    inference_mode="deterministic_offline",
    teacher_pin="PIN_SURVEY_2026",
    practice_vault_path=Path(r"{prac_path}"),
    exam_vault_path=Path(r"{exam_path}"),
    practice_recent_path=Path(r"{recent_path}"),
    legacy_question_bank_path=Path(r"{self.tmp_dir / 'empty_bank.json'}"),
    telemetry_db_path=Path(r"{db_path}"),
    redaction_audit_path=Path(r"{audit_path}"),
    vram_lock_path=Path(r"{lock_path}"),
)
st.session_state.setdefault(_k("student_id"), "{sid}")
render_student_portal(config=cfg, embedded=True)
"""
        at = AppTest.from_string(app_script, default_timeout=30)
        at.run()
        self.assertEqual(len(at.exception), 0, f"Embedded init exceptions: {at.exception}")
        self.assertEqual(len(at.tabs), 4)

        # Mở khóa PIN Giáo viên và tạo bài POST_TEST 2 câu
        at.text_input(key=_k("teacher_pin_input")).set_value("PIN_SURVEY_2026").run()
        at.button(key=_k("teacher_pin_btn")).click().run()
        self.assertEqual(len(at.exception), 0)

        post_aid = "POST_SURVEY_E2E_01"
        at.selectbox(key=_k("admin_exam_mode")).select("POST_TEST").run()
        at.text_input(key=_k("admin_exam_id")).set_value(post_aid).run()
        at.number_input(key=_k("admin_exam_qcount")).set_value(2).run()
        at.button(key=_k("admin_create_exam_btn")).click().run()
        self.assertEqual(len(at.exception), 0, f"Create POST_TEST exceptions: {at.exception}")

        # Học sinh bắt đầu và nộp bài POST_TEST trên Tab 2 (at.tabs[1])
        at.selectbox(key=_sk(sid, "exam_select_aid")).select(post_aid).run()
        at.button(key=_sk(sid, f"start_exam_{post_aid}")).click().run()
        self.assertEqual(len(at.exception), 0)
        at.button(key=_sk(sid, f"exam_submit_{post_aid}")).click().run()
        self.assertEqual(len(at.exception), 0, f"Submit POST_TEST exceptions: {at.exception}")

        # Ngay sau khi nộp POST_TEST, Form khảo sát SUS/TAM phải hiển thị ngay tại Tab 2 với context `post_{post_aid}`
        ctx = f"post_{post_aid}"
        at.radio(key=_sk(sid, f"survey_{ctx}_sus_q1")).set_value(5).run()
        at.radio(key=_sk(sid, f"survey_{ctx}_sus_q2")).set_value(1).run()
        at.text_area(key=_sk(sid, f"survey_{ctx}_open_fb")).set_value(
            "Em tên là Lê Thị Bích lớp 10A2, SĐT 0912345678. Hệ thống Socratic rất bổ ích!"
        ).run()
        at.button(key=_sk(sid, f"survey_submit_{ctx}")).click().run()
        self.assertEqual(len(at.exception), 0, f"Submit survey exceptions: {at.exception}")

        self.assertTrue(
            any("Đã lưu Phiếu Khảo sát SUS / TAM thành công" in s.value for s in at.tabs[1].success),
            f"Phải thông báo lưu phiếu khảo sát thành công ngay dưới POST_TEST: {at.tabs[1].success}",
        )

        # Kiểm chứng Tab 4 Quản trị Giáo viên cập nhật số phiếu = 1 và có đủ 2 nút tải CSV khảo sát/ghép
        admin_metrics = {m.label: m.value for m in at.tabs[3].metric}
        self.assertEqual(admin_metrics.get("Phiếu Khảo sát SUS/TAM"), "1")

        check_storage = TelemetryStorage(db_path)
        try:
            rec = check_storage.get_survey_response(sid)
            self.assertIsNotNone(rec)
            assert rec is not None
            self.assertEqual(rec.assignment_id, post_aid)
            self.assertNotIn("Lê Thị Bích", rec.open_feedback)
            self.assertNotIn("0912345678", rec.open_feedback)
            self.assertGreater(rec.sus_score, 75.0)

            merged_rows = list(
                csv.DictReader(
                    io.StringIO(
                        check_storage.export_merged_research_spss_csv_bytes().decode("utf-8-sig")
                    )
                )
            )
            self.assertEqual(len(merged_rows), 1)
            self.assertEqual(merged_rows[0]["student_pseudonym_id"], sid)
            self.assertEqual(merged_rows[0]["post_test_assignment_id"], post_aid)
            self.assertNotEqual(merged_rows[0]["post_test_score"], "")
            self.assertEqual(float(merged_rows[0]["sus_score"]), rec.sus_score)
        finally:
            check_storage.close()


if __name__ == "__main__":
    unittest.main()

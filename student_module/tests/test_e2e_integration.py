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
from student_module.schemas.models import ATTEMPT_COLUMNS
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

    def test_upstream_v300_safety_git_status_and_branch_boundary(self) -> None:
        """Kiểm tra cả git status --porcelain (kể cả untracked) lẫn git diff 2f44e1e trên nhánh student_module."""
        branch_proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        branch_name = branch_proc.stdout.strip()
        if "upstream-bridge" in branch_name:
            # Trên nhánh gói vá cầu nối Phần 5, chỉ kiểm tra không còn tệp rác untracked ngoài danh mục
            status_proc = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                check=True,
            )
            untracked_outside = [
                ln[3:].strip()
                for ln in status_proc.stdout.splitlines()
                if ln.startswith("?? ") and not ln[3:].strip().replace("\\", "/").startswith("student_module/")
            ]
            self.assertEqual(untracked_outside, [], f"Phát hiện tệp untracked ngoài ý muốn: {untracked_outside}")
            return

        status_proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        for line in status_proc.stdout.splitlines():
            if len(line) < 4:
                continue
            rel_path = line[3:].strip().strip('"').replace("\\", "/")
            if " -> " in rel_path:
                rel_path = rel_path.split(" -> ", 1)[1].strip('"')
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


if __name__ == "__main__":
    unittest.main()

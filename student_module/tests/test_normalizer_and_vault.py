# -*- coding: utf-8 -*-
"""
Kiểm thử toàn diện Giai đoạn 1 (PG-1 & AS-4):
- Dual-Profile Config & .env loader không phụ thuộc ngoài
- Hợp đồng DTO (PublicItemDTO vs SecretEnvelope, 0 rò bí mật V3)
- SchemaNormalizer (4 mẫu lệch exam_importer.py, cách ly TF giả & pass stub,
  khử trùng Q0003__dup2, backfill đầy đủ NLc Bài 31–32 không cắt [:3], tẩy {out} rubric)
- Dual-Vault QuestionVault (cách ly Vault A, lọc nhiễm chéo param_fingerprint & cosine >= 0.85,
  Teacher Explicit Release, bootstrap từ seed pack, isomorphic variant)
- Zero-VRAM SGKStore (đọc trực tiếp chroma.sqlite3 & grounded_glossary.json, 0 gọi Ollama)
- SQLite WAL TelemetryStorage (4 bảng, đúng 25 cột attempts, xuất CSV SPSS sạch PII & DB snapshot)
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

from student_module.config import StudentModuleConfig, load_config, load_dotenv_file
from student_module.data_access.question_vault import (
    ContaminationError,
    QuestionVault,
    atomic_write_json,
)
from student_module.data_access.sgk_store import SGKStore
from student_module.data_access.storage import TelemetryStorage
from student_module.schemas.models import (
    ATTEMPT_COLUMNS,
    SECRET_FIELD_NAMES,
    ASTFeatures,
    AttemptRecord,
    CanonicalQuestion,
    DeterministicErrorDiagnosisPacket,
    HintMessage,
    HintSessionState,
    InferenceResponse,
    MasterySnapshot,
    PublicItemDTO,
    RecommendationItem,
    RecommendationPlan,
    SecretEnvelope,
    TestCase,
    VisibleTestDiff,
)
from student_module.schemas.normalizer import (
    SchemaNormalizer,
    cosine_similarity,
    normalize_lesson,
    scrub_public_rubric,
    token_tf_vector,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MA_TRAN_PATH = REPO_ROOT / "data" / "ma_tran_de.json"
GLOSSARY_PATH = REPO_ROOT / "data" / "grounded_glossary.json"
CHROMA_SQLITE_PATH = REPO_ROOT / "data" / "chroma_db_v2" / "chroma.sqlite3"


def _make_sample_v3_essay(
    item_id: str = "Q0010",
    nums: list[int] | None = None,
    bai_hoc: str = "Bài 22",
    blueprint_id: str = "EC_MAX_VALUE",
) -> dict:
    arr = nums or [15, 42, 8, 91, 56]
    max_v = max(arr)
    return {
        "id": item_id,
        "blueprint_id": blueprint_id,
        "bai_hoc": bai_hoc,
        "muc_do": "VD",
        "loai_cau_hoi": "ESSAY_CODE",
        "sandbox_stdout": str(max_v),
        "question_json": {
            "tinh_huong": f"Cho danh sách các số nguyên A = {arr}.",
            "yeu_cau_hoc_sinh": (
                "Viết chương trình Python tìm và in ra giá trị lớn nhất "
                "trong danh sách A mà không sử dụng hàm max() có sẵn."
            ),
            "dap_an_mau": (
                f"A = {arr}\n"
                "max_val = A[0]\n"
                "for x in A:\n"
                "    if x > max_val:\n"
                "        max_val = x\n"
                "print(max_val)"
            ),
            "giai_thich": f"Duyệt danh sách A và cập nhật max_val, kết quả in ra là {max_v}.",
            "tieu_chi_cham_diem": [
                "Khởi tạo đúng danh sách A và biến lưu giá trị lớn nhất ban đầu (0.3đ)",
                "Duyệt từng phần tử và cập nhật giá trị lớn nhất chính xác qua lệnh if (0.4đ)",
                f"In ra giá trị lớn nhất đúng ({max_v}) (0.3đ)",
            ],
            "trich_dan_sgk": "SGK Tin học 10 KNTT, Bài 22, trang 113.",
        },
        "visible_tests": [
            {
                "name": "vis_1",
                "is_hidden": False,
                "var_overrides": {"A": [3, 9, 2]},
                "expected_stdout": "9",
            }
        ],
        "hidden_tests": [
            {
                "name": "hid_1",
                "is_hidden": True,
                "var_overrides": {"A": [-5, -1, -9]},
                "expected_stdout": "-1",
            },
            {
                "name": "hid_2",
                "is_hidden": True,
                "var_overrides": {"A": [100]},
                "expected_stdout": "100",
            },
        ],
    }


class TestConfigAndModels(unittest.TestCase):
    def test_dotenv_loader_and_dual_profile_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            env_file = tmp / ".env"
            env_file.write_text(
                "\n".join(
                    [
                        "# Comment line",
                        "DEPLOYMENT_ENV=internet_cloud",
                        'STUDENT_INFERENCE_MODE="openai_compatible_redacted"',
                        "ALLOW_EXTERNAL_API_FALLBACK=true",
                        "export INFERENCE_BASE_URL='https://api.groq.com/openai/v1'",
                        "INFERENCE_API_KEY=gsk_dummy_key # inline comment",
                        "INFERENCE_MODEL=llama-3.2-3b-preview",
                        "CLASSROOM_PASSCODE=TIN10_2026",
                        "RATE_LIMIT_PER_MIN=20",
                        "OLLAMA_NUM_CTX=2048",
                    ]
                ),
                encoding="utf-8",
            )
            parsed = load_dotenv_file(env_file)
            self.assertEqual(parsed["DEPLOYMENT_ENV"], "internet_cloud")
            self.assertEqual(parsed["INFERENCE_API_KEY"], "gsk_dummy_key")
            self.assertEqual(parsed["INFERENCE_BASE_URL"], "https://api.groq.com/openai/v1")

            cfg = load_config(
                repo_root=tmp,
                env_path=env_file,
                environ={"RATE_LIMIT_PER_MIN": "12"},  # os.environ ưu tiên hơn .env
            )
            self.assertEqual(cfg.deployment_env, "internet_cloud")
            self.assertEqual(cfg.inference_mode, "openai_compatible_redacted")
            self.assertTrue(cfg.allow_external_api_fallback)
            self.assertTrue(cfg.is_external_api_permitted)
            self.assertEqual(cfg.classroom_passcode, "TIN10_2026")
            self.assertEqual(cfg.rate_limit_per_min, 12)
            self.assertEqual(cfg.practice_vault_path, tmp.resolve() / "data" / "practice_vault.json")
            self.assertEqual(cfg.telemetry_db_path, tmp.resolve() / "data" / "student_telemetry.db")

            # Chế độ classroom_pilot khóa cứng quyền gọi API ngoài
            pilot_cfg = cfg.with_overrides(deployment_env="classroom_pilot")
            self.assertTrue(pilot_cfg.is_classroom_pilot)
            self.assertFalse(pilot_cfg.is_external_api_permitted)

    def test_public_dto_blocks_hidden_tests_and_secret_fields(self) -> None:
        hidden_tc = TestCase(name="secret_tc", is_hidden=True, expected_stdout="42")
        with self.assertRaises(ValueError):
            PublicItemDTO(
                content_uid="Q_1234567890ab",
                item_id="Q0001",
                blueprint_id="BP_TEST",
                bai_hoc="Bài 22",
                muc_do="VD",
                loai_cau_hoi="ESSAY_CODE",
                visible_tests=(hidden_tc,),
            )

        pub = PublicItemDTO(
            content_uid="Q_1234567890ab",
            item_id="Q0001",
            blueprint_id="BP_TEST",
            bai_hoc="Bài 22",
            muc_do="VD",
            loai_cau_hoi="MCQ",
            stem="Kiểu dữ liệu danh sách trong Python viết trong cặp ngoặc nào?",
            choices={"A": "[]", "B": "()", "C": "{}", "D": "<>"},
        )
        pub_keys = set(pub.to_dict().keys())
        self.assertTrue(pub_keys.isdisjoint(SECRET_FIELD_NAMES))

    def test_dataclass_roundtrip_serialization(self) -> None:
        ast_feat = ASTFeatures(
            stmt_count=5,
            has_for=True,
            has_if=True,
            defined_functions=("tinh_tong",),
            called_names=("range", "print"),
            top_level_assigns=("ds",),
            ast_structural_hash="abc123",
            ast_node_count=42,
            ast_max_depth=6,
        )
        diag = DeterministicErrorDiagnosisPacket(
            status="WRONG_ANSWER",
            passed_visible=0,
            total_visible=1,
            passed_hidden=1,
            total_hidden=3,
            ast_rubric_ratio=1.0,
            raw_score=0.4,
            error_type="AssertionError",
            error_line=4,
            sanitized_error_msg="Kết quả test mẫu chưa khớp.",
            ast_features=ast_feat,
            visible_diffs=(
                VisibleTestDiff(
                    test_name="vis_1",
                    passed=False,
                    input_summary="A=[3, 9, 2]",
                    expected_output="9",
                    actual_output="3",
                    status="WRONG_ANSWER",
                ),
            ),
            execution_time_ms=22.5,
        )
        self.assertEqual(
            DeterministicErrorDiagnosisPacket.from_dict(diag.to_dict()), diag
        )

        session = HintSessionState(
            session_id="SES_01",
            student_pseudonym_id="HS_10A1_01",
            content_uid="Q_abcdef123456",
            state="S2_TIER1_SHOWN",
            attempt_count=1,
            last_attempt_payload="print(3)",
            last_ast_hash="h1",
            last_diagnosis=diag,
            highest_tier_unlocked=1,
            messages=[
                HintMessage(
                    role="tutor",
                    tier=1,
                    text="Em kiểm tra lại điều kiện so sánh trong vòng lặp nhé.",
                    inference_provider="deterministic_offline",
                    fallback_used=True,
                )
            ],
        )
        rehydrated = HintSessionState.from_dict(session.to_dict())
        self.assertEqual(rehydrated.state, "S2_TIER1_SHOWN")
        self.assertEqual(len(rehydrated.messages), 1)
        self.assertEqual(rehydrated.last_diagnosis, diag)

        inf_resp = InferenceResponse(
            text="Gợi ý Tầng 1",
            inference_provider="local_ollama",
            latency_ms=1250.0,
            prompt_tokens=300,
            completion_tokens=60,
            vram_wait_ms=12.5,
        )
        self.assertEqual(InferenceResponse.from_dict(inf_resp.to_dict()), inf_resp)

        pub = PublicItemDTO(
            content_uid="Q_111122223333",
            item_id="Q0001",
            blueprint_id="BP_1",
            bai_hoc="Bài 19",
            muc_do="TH",
            loai_cau_hoi="MCQ",
            stem="Test stem",
        )
        plan = RecommendationPlan(
            student_pseudonym_id="HS_10A1_01",
            items=(
                RecommendationItem(
                    public_item=pub,
                    slot_type="GAP_REMEDIATION",
                    target_axis="lesson:Bài 19",
                    priority_score=0.45,
                    reason="M(Bài 19) < 60%",
                ),
            ),
            weak_lessons=("Bài 19",),
            weak_nlc=("CS3",),
            gap_ratio=0.6,
            diagnostic_ratio=0.2,
            consolidation_ratio=0.2,
        )
        self.assertEqual(RecommendationPlan.from_dict(plan.to_dict()), plan)


class TestSchemaNormalizer(unittest.TestCase):
    def setUp(self) -> None:
        self.normalizer = SchemaNormalizer(MA_TRAN_PATH, GLOSSARY_PATH)

    def test_lesson_canonicalizer_and_scope_guard(self) -> None:
        self.assertEqual(normalize_lesson("Bài 16: Ngôn ngữ lập trình bậc cao"), "Bài 16")
        self.assertEqual(normalize_lesson("bai 19"), "Bài 19")
        self.assertEqual(normalize_lesson("  32 "), "Bài 32")

        for invalid in ("Bài 15", "Bài 33", "Bài 1", "Chương 1", ""):
            with self.assertRaises(ValueError):
                normalize_lesson(invalid)

    def test_four_exam_importer_malformed_fixtures_and_quarantine(self) -> None:
        # 1. MCQ lệch schema: phương án nằm trong `phuong_an`
        mcq_drifted = {
            "id": "Q0001",
            "bai_hoc": "Bài 18: Các lệnh vào ra đơn giản",
            "muc_do": "NB",
            "loai_cau_hoi": "MCQ",
            "source_file": "de_mau.txt",
            "question_json": {
                "cau_hoi": "Hàm input() trong Python luôn trả về kiểu dữ liệu nào?",
                "phuong_an": {"A": "str", "B": "int", "C": "float", "D": "bool"},
                "dap_an": "A",
                "giai_thich": "Lệnh input() luôn trả về xâu kí tự (str).",
            },
        }
        q_mcq = self.normalizer.normalize_item(mcq_drifted)
        self.assertFalse(q_mcq.quarantined)
        self.assertEqual(q_mcq.public.bai_hoc, "Bài 18")
        self.assertEqual(q_mcq.public.choices, {"A": "str", "B": "int", "C": "float", "D": "bool"})
        self.assertEqual(q_mcq.secret.dap_an, "A")

        # 2. TRUE_FALSE lệch schema từ exam_importer.py (y_a..y_d + đáp án giả True/False/True/False)
        tf_drifted = {
            "id": "Q0002",
            "bai_hoc": "Bài 19",
            "muc_do": "TH",
            "loai_cau_hoi": "TRUE_FALSE",
            "source_file": "de_mau.docx",
            "question_json": {
                "cau_hoi": "Cho đoạn lệnh x = 10; if x > 5: print('Lon')",
                "y_a": "Biến x có kiểu số nguyên int.",
                "y_b": "Chương trình báo lỗi cú pháp.",
                "y_c": "Kết quả in ra màn hình là Lon.",
                "y_d": "Điều kiện x > 5 nhận giá trị False.",
                "dap_an_a": True,
                "dap_an_b": False,
                "dap_an_c": True,
                "dap_an_d": False,
                "giai_thich": "Đánh giá Đúng/Sai.",
            },
        }
        q_tf_bad = self.normalizer.normalize_item(tf_drifted)
        self.assertTrue(q_tf_bad.quarantined)
        self.assertEqual(q_tf_bad.quarantine_reason, "unverified_importer_tf_answers")
        self.assertEqual(set(q_tf_bad.public.tf_statements.keys()), {"a", "b", "c", "d"})

        # Đối chứng: TRUE_FALSE chuẩn v3.0.0 dùng `cau_hoi_chung` KHÔNG bị cách ly và không rỗng norm_stem
        tf_canonical = {
            "id": "Q0005",
            "bai_hoc": "Bài 22",
            "muc_do": "TH",
            "loai_cau_hoi": "TRUE_FALSE",
            "question_json": {
                "cau_hoi_chung": "Cho danh sách ds = [5, 12, 18]. Xét các phát biểu sau:",
                "a": {"menh_de": "len(ds) == 3", "dap_an": "Đúng", "giai_thich": "Có 3 phần tử."},
                "b": {"menh_de": "ds[0] == 12", "dap_an": "Sai", "giai_thich": "ds[0] là 5."},
                "c": {"menh_de": "ds[-1] == 18", "dap_an": "Đúng", "giai_thich": "Chỉ số -1 là phần tử cuối."},
                "d": {"menh_de": "ds không thể thay đổi phần tử", "dap_an": "Sai", "giai_thich": "list là mutable."},
            },
        }
        q_tf_ok = self.normalizer.normalize_item(tf_canonical)
        self.assertFalse(q_tf_ok.quarantined)
        self.assertTrue(len(q_tf_ok.norm_stem) >= 15)
        self.assertEqual(q_tf_ok.secret.tf_truth_map, {"a": True, "b": False, "c": True, "d": False})

        # 3. ESSAY_CODE lệch schema: `rubric_cham` chuỗi + mã mẫu chỉ có `pass`
        ec_drifted = {
            "id": "Q0003",
            "bai_hoc": "Bài 26",
            "muc_do": "VD",
            "loai_cau_hoi": "ESSAY_CODE",
            "source_file": "de_mau.txt",
            "question_json": {
                "tinh_huong": "Viết chương trình tính tổng các số chẵn từ 1 đến n.",
                "yeu_cau_hoc_sinh": "Viết hàm tinh_tong_chan(n) trả về tổng các số chẵn.",
                "dap_an_mau": "# Đoạn mã mẫu giải bài toán\npass",
                "rubric_cham": "Đúng cú pháp (0.25đ), thuật toán đúng (0.5đ), kết quả chuẩn (0.25đ).",
            },
        }
        q_ec_stub = self.normalizer.normalize_item(ec_drifted)
        self.assertFalse(q_ec_stub.has_executable_oracle)
        self.assertTrue(q_ec_stub.quarantined)
        self.assertEqual(q_ec_stub.quarantine_reason, "unverified_pass_stub_code")
        self.assertEqual(len(q_ec_stub.secret.tieu_chi_cham_diem), 3)

        # 4. SHORT_ANSWER từ exam_importer.py
        sa_drifted = {
            "id": "Q0004",
            "bai_hoc": "Bài 20",
            "muc_do": "TH",
            "loai_cau_hoi": "SHORT_ANSWER",
            "question_json": {
                "cau_hoi": "Cho s = 0; for i in range(1, 5): s += i; print(s). Kết quả là bao nhiêu?",
                "dap_an_ngan": "10",
                "giai_thich": "1 + 2 + 3 + 4 = 10.",
            },
        }
        q_sa = self.normalizer.normalize_item(sa_drifted)
        self.assertFalse(q_sa.quarantined)
        self.assertEqual(q_sa.secret.dap_an_ngan, "10")

    def test_duplicate_q0003_id_disambiguation_with_content_uid(self) -> None:
        batch = [
            {
                "id": "Q0003",
                "bai_hoc": "Bài 17",
                "muc_do": "NB",
                "loai_cau_hoi": "MCQ",
                "question_json": {
                    "cau_hoi": "Tên biến nào sau đây hợp lệ trong Python?",
                    "A": "diem_tb",
                    "B": "1diem",
                    "C": "for",
                    "D": "diem-tb",
                    "dap_an": "A",
                },
            },
            {
                "id": "Q0003",
                "bai_hoc": "Bài 17",
                "muc_do": "TH",
                "loai_cau_hoi": "MCQ",
                "question_json": {
                    "cau_hoi": "Kết quả của phép toán chia lấy phần nguyên 17 // 5 là bao nhiêu?",
                    "A": "3",
                    "B": "3.4",
                    "C": "2",
                    "D": "4",
                    "dap_an": "A",
                },
            },
        ]
        normalized = self.normalizer.normalize_batch(batch)
        self.assertEqual(len(normalized), 2)
        self.assertNotEqual(normalized[0].public.content_uid, normalized[1].public.content_uid)
        self.assertTrue(normalized[0].public.content_uid.startswith("Q_"))
        self.assertEqual(len(normalized[0].public.content_uid), 14)
        self.assertEqual(normalized[0].public.item_id, "Q0003")
        self.assertEqual(normalized[1].public.item_id, "Q0003__dup2")
        self.assertTrue(any("Q0003__dup2" in w for w in self.normalizer.last_warnings))

    def test_nlc_full_backfill_without_truncation_on_bai_31_32(self) -> None:
        # Bài 31 & 32 ESSAY_CODE: phải có đủ CC4, CS1, CS2, CS3 (4 chỉ báo, KHÔNG bị cắt [:3])
        self.assertEqual(
            self.normalizer.infer_nlc_indicators("Bài 31", "ESSAY_CODE"),
            ("CC4", "CS1", "CS2", "CS3"),
        )
        self.assertEqual(
            self.normalizer.infer_nlc_indicators("Bài 32", "ESSAY_CODE"),
            ("CC4", "CS1", "CS2", "CS3"),
        )
        # Bài 31 & 32 TRUE_FALSE / SHORT_ANSWER: đủ cả 5 chỉ báo CC2, CC4, CS1, CS2, CS3
        self.assertEqual(
            self.normalizer.infer_nlc_indicators("Bài 31", "TRUE_FALSE"),
            ("CC2", "CC4", "CS1", "CS2", "CS3"),
        )
        self.assertEqual(
            self.normalizer.infer_nlc_indicators("Bài 32", "SHORT_ANSWER"),
            ("CC2", "CC4", "CS1", "CS2", "CS3"),
        )
        # Bài 31 MCQ: tôn trọng dang_cau_hoi_phu_hop (không gán CS1/CS2 vốn không nhận MCQ)
        self.assertEqual(
            self.normalizer.infer_nlc_indicators("Bài 31", "MCQ"),
            ("CC2", "CC4", "CS3"),
        )

    def test_v3_rubric_out_scrubbing_and_secret_retention(self) -> None:
        raw_essay = _make_sample_v3_essay(nums=[15, 42, 8, 91, 56])
        canonical = self.normalizer.normalize_item(raw_essay)

        # PublicItemDTO không được chứa giá trị đáp án '91' trong public_rubric_summary
        pub_rubric_joined = " ".join(canonical.public.public_rubric_summary)
        self.assertNotIn("91", pub_rubric_joined)
        self.assertIn("(0.3đ)", pub_rubric_joined)

        # SecretEnvelope vẫn giữ nguyên toàn bộ tieu_chi_cham_diem gốc
        sec_rubric_joined = " ".join(canonical.secret.tieu_chi_cham_diem)
        self.assertIn("(91)", sec_rubric_joined)

        # Kiểm tra bổ sung các mẫu thực tế trong core/symbolic_blueprints_ext.py
        scrubbed = scrub_public_rubric(
            [
                "Chia cho độ dài len(diem) và in kết quả đúng (8.2) (0.3đ)",
                "In ra xâu đảo ngược chính xác ('6202gnaNaD') (0.3đ)",
                "In ra đúng số lượng ngày thỏa mãn (3 ngày) (0.3đ)",
            ],
            known_outputs=["8.2", "6202gnaNaD", "3"],
        )
        self.assertEqual(scrubbed[0], "Chia cho độ dài len(diem) và in kết quả đúng (0.3đ)")
        self.assertEqual(scrubbed[1], "In ra xâu đảo ngược chính xác (0.3đ)")
        self.assertEqual(scrubbed[2], "In ra đúng số lượng ngày thỏa mãn (0.3đ)")

        # Kiểm tra suy luận AST rubric & grading_mode cho EC_MAX_VALUE
        self.assertEqual(canonical.public.grading_mode, "legacy_var_override")
        self.assertIn("A", canonical.public.input_var_names)
        self.assertIn("max", canonical.secret.ast_rubric_checks.get("forbidden_calls", []))
        self.assertEqual(len(canonical.public.visible_tests), 1)
        self.assertEqual(len(canonical.secret.hidden_tests), 2)

        # Kiểm tra suy luận function_call (Bài 26), allow_global (Bài 28), allow_try_except (Bài 29)
        fn_item = self.normalizer.normalize_item(
            {
                "id": "Q0026",
                "blueprint_id": "EC_FUNC_PRIME",
                "bai_hoc": "Bài 26",
                "muc_do": "VD",
                "loai_cau_hoi": "ESSAY_CODE",
                "question_json": {
                    "tinh_huong": "Kiểm tra số nguyên tố.",
                    "yeu_cau_hoc_sinh": "Viết hàm la_so_nguyen_to(n) trả về True nếu n là số nguyên tố.",
                    "dap_an_mau": (
                        "def la_so_nguyen_to(n):\n"
                        "    if n < 2:\n"
                        "        return False\n"
                        "    for i in range(2, int(n**0.5) + 1):\n"
                        "        if n % i == 0:\n"
                        "            return False\n"
                        "    return True\n"
                    ),
                },
            }
        )
        self.assertEqual(fn_item.public.grading_mode, "function_call")
        self.assertEqual(fn_item.public.entry_function, "la_so_nguyen_to")
        self.assertFalse(fn_item.public.allow_global)
        self.assertFalse(fn_item.public.allow_try_except)

        b28_item = self.normalizer.normalize_item(
            {
                "bai_hoc": "Bài 28",
                "loai_cau_hoi": "ESSAY_CODE",
                "question_json": {
                    "tinh_huong": "Biến toàn cục",
                    "yeu_cau_hoc_sinh": "Cập nhật biến đếm toàn cục",
                    "dap_an_mau": "dem = 0\ndef tang():\n    global dem\n    dem += 1\ntang()\nprint(dem)",
                },
            }
        )
        self.assertTrue(b28_item.public.allow_global)

        b29_item = self.normalizer.normalize_item(
            {
                "bai_hoc": "Bài 29",
                "loai_cau_hoi": "ESSAY_CODE",
                "question_json": {
                    "tinh_huong": "Xử lý chia cho 0",
                    "yeu_cau_hoc_sinh": "Kiểm tra lỗi chia 0",
                    "dap_an_mau": "a = 10\nb = 2\nprint(a / b)",
                },
            }
        )
        self.assertTrue(b29_item.public.allow_try_except)


class TestDualVault(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.config = StudentModuleConfig(
            repo_root=self.tmp,
            ma_tran_path=MA_TRAN_PATH,
            glossary_path=GLOSSARY_PATH,
            chroma_sqlite_path=CHROMA_SQLITE_PATH,
        )
        self.normalizer = SchemaNormalizer(MA_TRAN_PATH, GLOSSARY_PATH)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_vault_a_isolation_and_contamination_filters(self) -> None:
        # Tạo 1 câu đề thi chính thức trong Vault A (exam_vault.json)
        exam_item = _make_sample_v3_essay(
            item_id="EX0001", nums=[15, 42, 8, 91, 56], bai_hoc="Bài 22"
        )
        # Và 1 câu đề thi trong legacy question_bank.json (chỉ đọc vân tay)
        legacy_exam_mcq = {
            "id": "Q0099",
            "bai_hoc": "Bài 20",
            "muc_do": "TH",
            "loai_cau_hoi": "MCQ",
            "question_json": {
                "cau_hoi": (
                    "Cho vòng lặp for i in range(2, 10, 2): print(i). "
                    "Có bao nhiêu số nguyên chẵn được in ra màn hình?"
                ),
                "A": "4",
                "B": "5",
                "C": "3",
                "D": "6",
                "dap_an": "A",
            },
        }
        atomic_write_json(self.config.exam_vault_path, [exam_item])
        atomic_write_json(self.config.legacy_question_bank_path, [legacy_exam_mcq])

        # Tạo gói mồi seed_practice_pack.json gồm: 1 câu sạch, 1 câu nhiễm Vault A, 1 câu bị cách ly
        clean_practice = {
            "id": "P0001",
            "blueprint_id": "B16_MCQ_SCRIPT_MODE",
            "bai_hoc": "Bài 16",
            "muc_do": "NB",
            "loai_cau_hoi": "MCQ",
            "question_json": {
                "cau_hoi": "Để lưu chương trình Python nhiều dòng vào tệp .py, ta dùng chế độ nào?",
                "A": "Chế độ soạn thảo",
                "B": "Chế độ gõ lệnh trực tiếp",
                "C": "Chế độ gỡ lỗi phần cứng",
                "D": "Chế độ dòng lệnh nhị phân",
                "dap_an": "A",
                "giai_thich": "Chế độ soạn thảo dùng để viết và lưu tệp .py.",
            },
        }
        quarantined_tf = {
            "id": "P0002",
            "bai_hoc": "Bài 19",
            "muc_do": "TH",
            "loai_cau_hoi": "TRUE_FALSE",
            "source_file": "legacy_import.txt",
            "question_json": {
                "cau_hoi": "Xét cấu trúc điều kiện if-else trong Python:",
                "y_a": "Sau điều kiện if có dấu hai chấm.",
                "y_b": "Khối lệnh không cần thụt lề.",
                "y_c": "else chạy khi điều kiện sai.",
                "y_d": "if chỉ dùng cho kiểu int.",
                "dap_an_a": True,
                "dap_an_b": False,
                "dap_an_c": True,
                "dap_an_d": False,
            },
        }
        atomic_write_json(
            self.config.seed_pack_path,
            [clean_practice, exam_item, quarantined_tf],
        )

        vault = QuestionVault(self.config, self.normalizer)
        # Auto-bootstrap đã tạo practice_vault.json
        self.assertTrue(self.config.practice_vault_path.is_file())
        self.assertEqual(vault.vault_a_fingerprint_count, 2)

        # API học sinh chỉ nhận đúng 1 câu sạch (không có Vault A, không có câu cách ly)
        pub_items = vault.get_public_items()
        self.assertEqual(len(pub_items), 1)
        self.assertEqual(len(vault.list_quarantined_items()), 1)
        self.assertEqual(pub_items[0].bai_hoc, "Bài 16")
        self.assertTrue(set(pub_items[0].to_dict().keys()).isdisjoint(SECRET_FIELD_NAMES))
        self.assertEqual(
            len(vault.get_public_items(bai_hoc="Bài 16", loai_cau_hoi="MCQ", chi_bao_nlc="CC4")),
            1,
        )
        self.assertEqual(
            len(vault.get_public_items(exclude_uids={pub_items[0].content_uid})),
            0,
        )

        # Kiểm tra Vault A tuyệt đối không truy xuất được qua server secret/canonical API của Vault B
        exam_canonical = self.normalizer.normalize_item(exam_item, usage_scope="SUMMATIVE")
        self.assertIsNone(vault.get_public_item(exam_canonical.public.content_uid))
        self.assertIsNone(vault.get_secret_envelope(exam_canonical.public.content_uid))
        self.assertIsNone(vault.get_canonical_item(exam_canonical.public.content_uid))

        # 1. Bộ lọc chống nhiễm chéo chặn trùng chính xác param_fingerprint dù lời dẫn đã viết lại
        rephrased_same_params = {
            "bai_hoc": "Bài 22",
            "muc_do": "VD",
            "loai_cau_hoi": "ESSAY_CODE",
            "question_json": {
                "tinh_huong": "Một bài thực hành cho mảng số liệu A = [15, 42, 8, 91, 56].",
                "yeu_cau_hoc_sinh": "Hãy lập trình tìm phần tử lớn nhất của mảng trên.",
                "dap_an_mau": "A = [15, 42, 8, 91, 56]\nm = A[0]\nfor x in A:\n if x > m: m = x\nprint(m)",
            },
        }
        self.assertTrue(vault.is_contaminated(rephrased_same_params))
        _, fp_reason = vault.check_contamination(rephrased_same_params)
        self.assertEqual(fp_reason, "vault_a_param_fingerprint_match")

        # 2. Bộ lọc chống nhiễm chéo chặn câu có độ tương đồng Token-TF Cosine >= 0.85
        near_duplicate_cosine = {
            "bai_hoc": "Bài 20",
            "muc_do": "TH",
            "loai_cau_hoi": "MCQ",
            "question_json": {
                "cau_hoi": (
                    "Cho vòng lặp for i in range(2, 12, 2): print(i). "
                    "Có bao nhiêu số nguyên chẵn được in ra màn hình?"
                ),
                "A": "5",
                "B": "4",
                "C": "6",
                "D": "3",
                "dap_an": "A",
            },
        }
        sim = cosine_similarity(
            token_tf_vector(legacy_exam_mcq["question_json"]["cau_hoi"]),
            token_tf_vector(near_duplicate_cosine["question_json"]["cau_hoi"]),
        )
        self.assertGreaterEqual(sim, 0.85)
        self.assertTrue(vault.is_contaminated(near_duplicate_cosine))
        with self.assertRaises(ContaminationError):
            vault.release_teacher_item_to_practice(near_duplicate_cosine)

        # 3. Từ chối phát hành câu bị cách ly
        with self.assertRaises(ValueError):
            vault.release_teacher_item_to_practice(quarantined_tf)

        # 4. Chấp nhận phát hành tường minh câu luyện tập sạch không nhiễm chéo
        fresh_essay = {
            "id": "P0010",
            "blueprint_id": "EC_CUSTOM_SUM",
            "bai_hoc": "Bài 23",
            "muc_do": "VD",
            "loai_cau_hoi": "ESSAY_CODE",
            "sandbox_stdout": "18",
            "question_json": {
                "tinh_huong": "Một cửa hàng ghi nhận số sản phẩm bán trong 4 ca là ca_ban = [4, 6, 3, 5].",
                "yeu_cau_hoc_sinh": "Viết chương trình tính tổng số sản phẩm đã bán và in ra màn hình.",
                "dap_an_mau": "ca_ban = [4, 6, 3, 5]\ntong = 0\nfor v in ca_ban:\n    tong += v\nprint(tong)",
                "tieu_chi_cham_diem": [
                    "Khởi tạo đúng danh sách và biến tổng (0.3đ)",
                    "Duyệt và cộng dồn chính xác (0.4đ)",
                    "In kết quả đúng (18) (0.3đ)",
                ],
            },
        }
        self.assertFalse(vault.is_contaminated(fresh_essay))
        released = vault.release_teacher_item_to_practice(fresh_essay)
        self.assertEqual(released.public.usage_scope, "PRACTICE")
        self.assertNotIn("18", " ".join(released.public.public_rubric_summary))
        self.assertIn("(18)", " ".join(released.secret.tieu_chi_cham_diem))
        self.assertEqual(vault.practice_count, 2)

        # 5. Kiểm tra get_isomorphic_variant tìm hoặc sinh biến thể tươi không trùng exclude_uids
        variant = vault.get_isomorphic_variant(
            blueprint_id="B16_MCQ_SCRIPT_MODE",
            exclude_uids={pub_items[0].content_uid},
            bai_hoc="Bài 16",
            loai_cau_hoi="MCQ",
        )
        self.assertIsNotNone(variant)
        self.assertNotEqual(variant.public.content_uid, pub_items[0].content_uid)
        self.assertFalse(vault.is_contaminated(variant))


class TestZeroVramSGKStore(unittest.TestCase):
    def test_reads_real_glossary_and_chroma_sqlite_with_zero_ollama(self) -> None:
        # Đảm bảo SGKStore không kéo vào chromadb hay ollama
        store = SGKStore(GLOSSARY_PATH, CHROMA_SQLITE_PATH)

        all_terms = store.all_glossary_terms()
        self.assertGreaterEqual(len(all_terms), 31)
        self.assertGreaterEqual(
            len(store.get_lesson_glossary("Bài 31")) + len(store.get_lesson_glossary("Bài 32")),
            6,
        )
        self.assertGreaterEqual(len(store.get_lesson_glossary("Bài 18")), 2)

        t0 = time.perf_counter()
        chunks_b19 = store.get_lesson_sgk_chunks("Bài 19", limit=3)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(len(chunks_b19), 3)
        for ch in chunks_b19:
            self.assertEqual(ch["bai_hoc"], "Bài 19")
            self.assertTrue(ch["content"])
            self.assertIn("SGK Tin học 10 KNTT", ch["citation"])
            self.assertIsNotNone(ch["trang"])
        self.assertLess(elapsed_ms, 500.0)

        # Phủ đủ 17 bài từ Bài 16 đến Bài 32 và đúng 204 chunks SGK_Tin10_KNTT (0 đề tham khảo)
        total_sgk_chunks = 0
        for num in range(16, 33):
            lesson_chunks = store.get_lesson_sgk_chunks(f"Bài {num}", limit=50)
            self.assertGreaterEqual(len(lesson_chunks), 1, f"Thiếu chunk SGK cho Bài {num}")
            total_sgk_chunks += len(lesson_chunks)
        self.assertEqual(total_sgk_chunks, 204)

        # Lấy gói khái niệm SGK gọn nhẹ cho Socratic Tầng 1–2
        cue = store.get_conceptual_cue("Bài 20", keywords=["range", "for"], max_chars=450)
        self.assertEqual(cue["bai_hoc"], "Bài 20")
        self.assertTrue(cue["glossary_terms"])
        self.assertTrue(cue["prompt_snippet"])
        self.assertLessEqual(len(cue["prompt_snippet"]), 450)

        # Kiểm chứng không nạp chromadb / langchain vào sys.modules
        self.assertNotIn("chromadb", sys.modules)
        self.assertNotIn("langchain_community", sys.modules)


class TestTelemetryStorage(unittest.TestCase):
    def test_wal_mode_25_columns_and_pii_free_spss_csv_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "student_telemetry.db"
            storage = TelemetryStorage(db_path)

            # Kiểm tra WAL mode
            self.assertEqual(storage.get_journal_mode(), "wal")

            # Kiểm tra đủ 4 bảng và đúng 25 cột của attempts
            conn = sqlite3.connect(str(db_path))
            try:
                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertTrue(
                    {"students", "attempts", "hint_events", "mastery_snapshots"}.issubset(
                        tables
                    )
                )
                attempt_cols = tuple(
                    r[1] for r in conn.execute("PRAGMA table_info(attempts)").fetchall()
                )
                self.assertGreaterEqual(len(attempt_cols), 25)
                self.assertEqual(attempt_cols[:25], ATTEMPT_COLUMNS)
                view_25_cols = tuple(
                    r[1] for r in conn.execute("PRAGMA table_info(v_spss_attempts_25)").fetchall()
                )
                self.assertEqual(view_25_cols, ATTEMPT_COLUMNS)
            finally:
                conn.close()

            # Chặn PII trong student_pseudonym_id
            with self.assertRaises(ValueError):
                storage.ensure_student("nguyenvana@gmail.com")
            with self.assertRaises(ValueError):
                storage.ensure_student("0912345678")

            storage.ensure_student("HS_10A1_01", cohort_tag="PILOT_A")
            rec1 = AttemptRecord(
                attempt_id="ATT_001",
                student_pseudonym_id="HS_10A1_01",
                content_uid="Q_aaaa1111bbbb",
                item_id="Q0001",
                blueprint_id="EC_MAX_VALUE",
                bai_hoc="Bài 22",
                chi_bao_NLc_json=json.dumps(["CC4", "CS2"]),
                muc_do="VD",
                loai_cau_hoi="ESSAY_CODE",
                attempt_seq=1,
                ast_delta=1,
                tier_unlocked=1,
                sandbox_status="WRONG_ANSWER",
                error_type="AssertionError",
                error_line=5,
                raw_score=0.40,
                hint_adjusted_mastery=0.30,
                hdi=0.3333,
                gaming_suspected=0,
                dwell_sec=42.5,
                latency_ms=1850.0,
                vram_lock_wait_ms=14.2,
                leak_filter_triggered=0,
                inference_provider="local_ollama",
                created_at="2026-12-14T10:00:00Z",
            )
            rec2 = AttemptRecord(
                attempt_id="ATT_002",
                student_pseudonym_id="HS_10A1_01",
                content_uid="Q_cccc2222dddd",
                item_id="Q0002",
                blueprint_id="B31_EC_MIN_DIV5",
                bai_hoc="Bài 31",
                chi_bao_NLc_json=json.dumps(["CC4", "CS1", "CS2", "CS3"]),
                muc_do="VD",
                loai_cau_hoi="ESSAY_CODE",
                attempt_seq=2,
                ast_delta=1,
                tier_unlocked=0,
                sandbox_status="PASS",
                error_type="",
                error_line=None,
                raw_score=1.0,
                hint_adjusted_mastery=1.0,
                hdi=0.0,
                gaming_suspected=0,
                dwell_sec=55.0,
                latency_ms=25.0,
                vram_lock_wait_ms=0.0,
                leak_filter_triggered=0,
                inference_provider="deterministic_offline",
                created_at="2026-12-14T10:05:00Z",
            )
            storage.record_attempt(rec1)
            storage.record_attempt(rec2)

            hint_id = storage.record_hint_event(
                attempt_id="ATT_001",
                tier=1,
                prompt_tokens=420,
                completion_tokens=85,
                leak_reason="",
                fallback_used=False,
            )
            self.assertTrue(hint_id.startswith("HINT_"))
            events = storage.get_hint_events("ATT_001")
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["tier"], 1)

            snap = MasterySnapshot(
                student_pseudonym_id="HS_10A1_01",
                axis_type="lesson",
                axis_key="Bài 22",
                mastery_score=0.45,
                raw_pass_rate=0.50,
                hdi=0.33,
                n_items=2,
                band="WEAK",
                confidence="ASSESSED",
            )
            storage.upsert_mastery_snapshot(snap)
            # Upsert lần 2 cập nhật điểm thành thạo mới không tạo bản ghi trùng
            snap_updated = MasterySnapshot(
                student_pseudonym_id="HS_10A1_01",
                axis_type="lesson",
                axis_key="Bài 22",
                mastery_score=0.72,
                raw_pass_rate=0.80,
                hdi=0.20,
                n_items=3,
                band="DEVELOPING",
                confidence="ASSESSED",
            )
            storage.upsert_mastery_snapshot(snap_updated)
            snaps = storage.get_mastery_snapshots("HS_10A1_01", axis_type="lesson")
            self.assertEqual(len(snaps), 1)
            self.assertAlmostEqual(snaps[0].mastery_score, 0.72)
            self.assertEqual(snaps[0].band, "DEVELOPING")

            # Lịch sử lượt làm bài & recent item IDs (mới nhất trước)
            attempts = storage.get_student_attempts("HS_10A1_01")
            self.assertEqual([a.attempt_id for a in attempts], ["ATT_002", "ATT_001"])
            self.assertEqual(
                storage.get_recent_item_ids("HS_10A1_01", limit=10),
                ["Q0002", "Q0001"],
            )

            # Xuất CSV SPSS UTF-8-SIG đủ 25 cột, 0 PII
            csv_bytes = storage.export_spss_csv_bytes()
            self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))
            csv_text = csv_bytes.decode("utf-8-sig")
            reader = list(csv.DictReader(io.StringIO(csv_text)))
            self.assertEqual(len(reader), 2)
            self.assertEqual(tuple(reader[0].keys()), ATTEMPT_COLUMNS)
            pii_forbidden_headers = {"name", "full_name", "ho_ten", "email", "phone", "sdt", "so_bao_danh"}
            self.assertTrue(set(reader[0].keys()).isdisjoint(pii_forbidden_headers))
            self.assertEqual(reader[0]["attempt_id"], "ATT_001")
            self.assertEqual(reader[1]["inference_provider"], "deterministic_offline")

            # Xuất bản sao lưu SQLite bytes nhất quán từ WAL
            db_bytes = storage.export_db_bytes()
            self.assertTrue(db_bytes.startswith(b"SQLite format 3\x00"))
            exported_path = Path(tmpdir) / "exported_check.db"
            exported_path.write_bytes(db_bytes)
            check_conn = sqlite3.connect(str(exported_path))
            try:
                cnt = check_conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
                self.assertEqual(cnt, 2)
            finally:
                check_conn.close()


class TestPhase4VaultAndPoolBuildOracle(unittest.TestCase):
    """Pha 4 (TT-01): Kiểm thử chuyên sâu form 4 dạng GV, idempotent Vault A, RMW đa luồng & 36/36 EC Blueprints."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.normalizer = SchemaNormalizer(MA_TRAN_PATH, GLOSSARY_PATH)
        self.config = StudentModuleConfig(
            repo_root=self.tmp,
            practice_vault_path=self.tmp / "practice_vault.json",
            exam_vault_path=self.tmp / "exam_vault.json",
            practice_recent_path=self.tmp / "practice_recent.json",
            ma_tran_path=MA_TRAN_PATH,
            glossary_path=GLOSSARY_PATH,
            chroma_sqlite_path=CHROMA_SQLITE_PATH,
        )
        atomic_write_json(self.config.seed_pack_path, [])
        self.vault = QuestionVault(self.config, self.normalizer)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_release_teacher_item_rejects_empty_stem_and_incomplete_mcq_choices(self) -> None:
        empty_mcq = {
            "bai_hoc": "Bài 16",
            "muc_do": "NB",
            "loai_cau_hoi": "MCQ",
            "question_json": {"cau_hoi": "   ", "A": "1", "B": "2", "C": "3", "D": "4", "dap_an": "A"},
        }
        with self.assertRaises(ValueError):
            self.vault.release_teacher_item_to_practice(empty_mcq)

        two_choice_mcq = {
            "bai_hoc": "Bài 16",
            "muc_do": "NB",
            "loai_cau_hoi": "MCQ",
            "question_json": {"cau_hoi": "Phép gán nào đúng?", "A": "x = 1", "B": "1 = x", "dap_an": "A"},
        }
        with self.assertRaises(ValueError):
            self.vault.release_teacher_item_to_practice(two_choice_mcq)

    def test_normalizer_supports_noi_dung_and_lua_chon_aliases(self) -> None:
        legacy_form_payload = {
            "bai_hoc": "Bài 17",
            "muc_do": "NB",
            "loai_cau_hoi": "MCQ",
            "noi_dung": "Toán tử chia lấy phần dư trong Python là kí hiệu nào?",
            "lua_chon": {"A": "%", "B": "//", "C": "/", "D": "**"},
            "dap_an": "A",
            "giai_thich": "Kí hiệu % là phép chia lấy dư.",
        }
        norm = self.normalizer.normalize_item(legacy_form_payload)
        self.assertFalse(norm.quarantined, norm.quarantine_reason)
        self.assertIn("chia lấy phần dư", norm.public.stem)
        self.assertEqual(len(norm.public.choices), 4)
        self.assertEqual(norm.secret.dap_an, "A")

    def test_build_teacher_release_payload_all_4_types_release_cleanly(self) -> None:
        from student_module.ui.streamlit_views import build_teacher_release_payload

        p_mcq = build_teacher_release_payload(
            bai_hoc="Bài 16",
            muc_do="NB",
            loai_cau_hoi="MCQ",
            stem="Đâu là từ khóa hợp lệ của Python?",
            choices={"A": "while", "B": "repeat", "C": "until", "D": "then"},
            dap_an="A",
            giai_thich="while là từ khóa vòng lặp.",
        )
        p_tf = build_teacher_release_payload(
            bai_hoc="Bài 19",
            muc_do="TH",
            loai_cau_hoi="TRUE_FALSE",
            stem="Cho đoạn mã x = 7; if x % 2 == 1: print('Le')",
            tf_statements={"a": "x là số lẻ.", "b": "Điều kiện sai.", "c": "In ra Le.", "d": "Thiếu dấu hai chấm."},
            tf_truth_map={"a": True, "b": False, "c": True, "d": False},
            giai_thich="7 % 2 == 1 là True.",
        )
        p_sa = build_teacher_release_payload(
            bai_hoc="Bài 20",
            muc_do="TH",
            loai_cau_hoi="SHORT_ANSWER",
            stem="Giá trị của len(range(2, 9, 3)) bằng bao nhiêu?",
            dap_an_ngan="3",
            giai_thich="Các số là 2, 5, 8 -> 3 phần tử.",
        )
        p_ec = build_teacher_release_payload(
            bai_hoc="Bài 18",
            muc_do="VD",
            loai_cau_hoi="ESSAY_CODE",
            tinh_huong="Tính gấp ba một số nguyên nhập từ bàn phím.",
            yeu_cau_hoc_sinh="Nhập số nguyên n và in ra 3 * n.",
            dap_an_mau="n = int(input())\nprint(3 * n)\n",
            visible_tests=[
                {"name": "v1", "stdin": "4\n", "expected_stdout": "12"},
                {"name": "v2", "stdin": "0\n", "expected_stdout": "0"},
            ],
            hidden_tests=[
                {"name": "h1", "stdin": "-5\n", "expected_stdout": "-15"},
                {"name": "h2", "stdin": "10\n", "expected_stdout": "30"},
            ],
        )
        for payload in (p_mcq, p_tf, p_sa, p_ec):
            rel = self.vault.release_teacher_item_to_practice(payload)
            self.assertFalse(rel.quarantined)
            self.assertTrue(bool(rel.public.stem.strip() or rel.public.yeu_cau_hoc_sinh.strip()))
        self.assertEqual(self.vault.practice_count, 4)

    def test_register_exam_vault_item_is_idempotent_on_duplicate_content_uid(self) -> None:
        raw_exam = {
            "id": "EX_DUP_1",
            "bai_hoc": "Bài 18",
            "muc_do": "NB",
            "loai_cau_hoi": "MCQ",
            "question_json": {
                "cau_hoi": "Hàm print() dùng để làm gì trong chương trình Python?",
                "A": "Đưa dữ liệu ra màn hình",
                "B": "Xóa tệp hệ thống",
                "C": "Tắt máy tính",
                "D": "Cài đặt hệ điều hành",
                "dap_an": "A",
            },
        }
        first = self.vault.register_exam_vault_item(raw_exam)
        second = self.vault.register_exam_vault_item(raw_exam)
        self.assertEqual(first.public.content_uid, second.public.content_uid)
        self.assertEqual(len(self.vault.list_exam_vault_canonical_items()), 1)

    def test_student_data_dir_relocates_mutable_paths_outside_git_repo(self) -> None:
        ext_dir = self.tmp / "external_writable_data"
        cfg = load_config(
            repo_root=REPO_ROOT,
            environ={"STUDENT_DATA_DIR": str(ext_dir)},
        )
        self.assertEqual(cfg.practice_vault_path.parent, ext_dir.resolve())
        self.assertEqual(cfg.exam_vault_path.parent, ext_dir.resolve())
        self.assertEqual(cfg.telemetry_db_path.parent, ext_dir.resolve())

    def test_concurrent_multithreaded_vault_release_preserves_json_integrity(self) -> None:
        import threading
        from student_module.ui.streamlit_views import build_teacher_release_payload

        errors: list[Exception] = []

        def release_worker(idx: int) -> None:
            try:
                payload = build_teacher_release_payload(
                    bai_hoc=f"Bài {16 + (idx % 10)}",
                    muc_do="NB",
                    loai_cau_hoi="SHORT_ANSWER",
                    stem=f"Câu hỏi đồng thời độc lập thứ {idx}: kết quả của {idx} + 100 là bao nhiêu?",
                    dap_an_ngan=str(idx + 100),
                )
                self.vault.release_teacher_item_to_practice(payload)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=release_worker, args=(i,)) for i in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=10.0)

        self.assertEqual(errors, [])
        self.assertEqual(self.vault.practice_count, 6)
        persisted = json.loads(self.config.practice_vault_path.read_text(encoding="utf-8"))
        self.assertEqual(len(persisted), 6)

    def test_pool_build_oracle_verifies_all_36_symbolic_essay_code_blueprints_on_real_sandbox(self) -> None:
        """AG-05 & AG-06: Toàn bộ 36/36 blueprint ESSAY_CODE sinh đủ >=2 visible + >=4 hidden, mẫu PASS 1.0, spoof FAIL."""
        from student_module.data_access.pool_build_oracle import verify_all_symbolic_ec_blueprints

        report = verify_all_symbolic_ec_blueprints(max_workers=4)
        self.assertEqual(report["expected_total"], 36)
        self.assertEqual(report["total_verified"], 36)
        self.assertEqual(report["missing_specs"], [])
        self.assertEqual(report["failures"], [])
        self.assertTrue(report["all_passed"])

    def test_param_fingerprint_whitespace_invariance_and_legacy_bank_reload_if_changed(self) -> None:
        """ARCH-04 & ARCH-06: compute_param_fingerprint chuẩn hóa khoảng trắng phép gán & reload_if_changed theo dõi legacy_question_bank_path."""
        from student_module.schemas.normalizer import compute_param_fingerprint

        fp_spaced = compute_param_fingerprint("Bài 22", "ESSAY_CODE", "Cho danh sách A = [1, 2, 3], tính tổng.")
        fp_compact = compute_param_fingerprint("Bài 22", "ESSAY_CODE", "Cho danh sách A = [1,2,3], tính tổng.")
        self.assertEqual(fp_spaced, fp_compact)

        legacy_bank = self.tmp / "legacy_question_bank.json"
        atomic_write_json(legacy_bank, [])
        cfg_with_legacy = self.config.with_overrides(legacy_question_bank_path=legacy_bank)
        vault_legacy = QuestionVault(cfg_with_legacy, self.normalizer)
        self.assertFalse(vault_legacy.reload_if_changed())

        imported_item = {
            "id": "Q0099_abcd",
            "bai_hoc": "Bài 17",
            "muc_do": "NB",
            "loai_cau_hoi": "MCQ",
            "question_json": {
                "cau_hoi": "Biểu thức gán x = a + b * 2 trong đề thi mẫu có kết quả nào?",
                "A": "10",
                "B": "12",
                "C": "14",
                "D": "16",
                "dap_an": "A",
            },
        }
        time.sleep(0.02)
        atomic_write_json(legacy_bank, [imported_item])
        self.assertTrue(vault_legacy.reload_if_changed())
        self.assertTrue(vault_legacy.is_contaminated(imported_item))

    def test_legacy_bank_does_not_clobber_exam_vault_oracle_tests_and_delete_syncs(self) -> None:
        """Vault A exam_vault.json giữ nguyên bộ test PoolBuildOracle dù legacy question_bank.json chứa bản thô 0-test."""
        legacy_bank = self.tmp / "coexist_question_bank.json"
        raw_ec_exam = {
            "id": "Q0101_ec01",
            "blueprint_id": "EC_BMI_CALC",
            "bai_hoc": "Bài 18",
            "muc_do": "VD",
            "loai_cau_hoi": "ESSAY_CODE",
            "question_json": {
                "tinh_huong": "Trạm y tế học đường tính chỉ số khối cơ thể của học sinh.",
                "yeu_cau_hoc_sinh": "Viết chương trình tính BMI = can_nang / (chieu_cao * chieu_cao) làm tròn 2 chữ số.",
                "dap_an_mau": (
                    "can_nang = 54.0\n"
                    "chieu_cao = 1.65\n"
                    "bmi = round(can_nang / (chieu_cao * chieu_cao), 2)\n"
                    "print(bmi)\n"
                ),
            },
        }
        atomic_write_json(legacy_bank, [raw_ec_exam])
        cfg_coexist = self.config.with_overrides(legacy_question_bank_path=legacy_bank)
        vault_1 = QuestionVault(cfg_coexist, self.normalizer)
        registered = vault_1.register_exam_vault_item(raw_ec_exam)
        self.assertGreaterEqual(len(registered.public.visible_tests), 2)
        self.assertGreaterEqual(len(registered.secret.hidden_tests), 4)

        # Khởi tạo phiên Vault mới đọc đồng thời cả legacy_question_bank.json (0 test) và exam_vault.json (có test)
        vault_reloaded = QuestionVault(cfg_coexist, self.normalizer)
        reloaded_ec = vault_reloaded.get_exam_vault_canonical_item(registered.public.content_uid)
        self.assertIsNotNone(reloaded_ec)
        assert reloaded_ec is not None
        self.assertGreaterEqual(len(reloaded_ec.public.visible_tests), 2)
        self.assertGreaterEqual(len(reloaded_ec.secret.hidden_tests), 4)

        # Xóa khỏi legacy bank + exam_vault.json theo item_id
        atomic_write_json(legacy_bank, [])
        self.assertTrue(vault_reloaded.delete_exam_vault_item("Q0101_ec01"))
        self.assertIsNone(vault_reloaded.get_exam_vault_canonical_item(registered.public.content_uid))

    def test_teacher_release_verifies_sandbox_oracle_and_quarantine_reinfers_function_contract(self) -> None:
        """Chặn phát hành câu ESSAY_CODE có dap_an_mau lệch test trên Sandbox & tự suy luận lại entry_function khi duyệt Quarantine."""
        from student_module.sandbox.auto_grader import AutoGrader
        from student_module.ui.streamlit_views import build_teacher_release_payload

        broken_ec = build_teacher_release_payload(
            bai_hoc="Bài 18",
            muc_do="TH",
            loai_cau_hoi="ESSAY_CODE",
            tinh_huong="Tính bình phương số nguyên n.",
            yeu_cau_hoc_sinh="Nhập n và in ra n * n.",
            dap_an_mau="n = int(input())\nprint(n + 999)\n",
            visible_tests=[{"name": "v1", "stdin": "4\n", "expected_stdout": "16"}],
            hidden_tests=[{"name": "h1", "stdin": "5\n", "expected_stdout": "25"}],
        )
        with self.assertRaises(ValueError):
            self.vault.release_teacher_item_to_practice(broken_ec)

        empty_sa = build_teacher_release_payload(
            bai_hoc="Bài 17",
            muc_do="NB",
            loai_cau_hoi="SHORT_ANSWER",
            stem="Giá trị của 2 + 3 là bao nhiêu?",
            dap_an_ngan="   ",
        )
        with self.assertRaises(ValueError):
            self.vault.release_teacher_item_to_practice(empty_sa)

        # Đưa câu ESSAY_CODE hàm với stub `pass` vào hàng đợi kiểm dịch rồi sửa sang hàm thật mà không gõ tay entry_function
        quar_fn_raw = {
            "id": "QUAR_FN_B26",
            "bai_hoc": "Bài 26",
            "muc_do": "VD",
            "loai_cau_hoi": "ESSAY_CODE",
            "question_json": {
                "tinh_huong": "Viết hàm xử lý danh sách điểm kiểm tra.",
                "yeu_cau_hoc_sinh": "Viết hàm `dem_diem_gioi(ds)` trả về số phần tử >= 8 trong `ds`.",
                "dap_an_mau": "pass",
            },
        }
        with self.assertRaises(ValueError):
            self.vault.release_teacher_item_to_practice(quar_fn_raw)
        q_items = self.vault.list_quarantined_items()
        self.assertEqual(len(q_items), 1)
        q_obj = q_items[0]
        self.assertEqual(q_obj.public.entry_function, "")

        edited = q_obj.to_dict()
        edited["quarantined"] = False
        edited["quarantine_reason"] = ""
        edited["secret"]["dap_an_mau"] = (
            "def dem_diem_gioi(ds):\n"
            "    dem = 0\n"
            "    for d in ds:\n"
            "        if d >= 8:\n"
            "            dem += 1\n"
            "    return dem\n"
        )
        edited["public"]["visible_tests"] = [
            {"name": "v1", "is_hidden": False, "call_args": [[7, 8, 9, 6]], "expected_return": 2}
        ]
        edited["secret"]["hidden_tests"] = [
            {"name": "h1", "is_hidden": True, "call_args": [[5, 6]], "expected_return": 0},
            {"name": "h2", "is_hidden": True, "call_args": [[8, 10, 8]], "expected_return": 3},
        ]
        approved = self.vault.update_and_approve_quarantined_item(q_obj.public.content_uid, edited)
        self.assertEqual(approved.public.entry_function, "dem_diem_gioi")
        self.assertEqual(approved.public.grading_mode, "function_call")
        diag = AutoGrader().grade_submission(approved, approved.secret.dap_an_mau)
        self.assertEqual(diag.status, "PASS")
        self.assertEqual(diag.raw_score, 1.0)


if __name__ == "__main__":
    unittest.main()

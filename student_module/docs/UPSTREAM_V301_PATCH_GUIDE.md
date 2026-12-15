# Hướng dẫn Gói Vá Cầu nối Thượng nguồn `v3.0.1` (`UPSTREAM_V301_PATCH_GUIDE.md`)

Tài liệu này mô tả chính xác **7 bản vá cầu nối tối thiểu** để tích hợp `student_module/` vào nhánh gốc `v3.0.0` (commit `2f44e1e`) của kho `NCKH_A.I_Sinhde_Auto` trên nhánh độc lập `fix/upstream-bridge-v301`. Toàn bộ đường dẫn tệp, tên hàm và dòng mã đều được đối chiếu trực tiếp từ mã nguồn thực tế của `v3.0.0`.

> **Khả năng Chạy Độc lập & Rollback Tức thì:** Nhánh `fix/student-module-v2` bảo toàn `0` tệp thay đổi ngoài `student_module/` (`git diff --stat 2f44e1e -- . ":!student_module"` rỗng tuyệt đối) và có thể khởi chạy độc lập qua `streamlit run student_module/app_student.py`.

---

## Bản vá #1 — Bọc Sandbox 4 Lớp cho `core/sandbox.py`, `core/validator.py` & `core/generator.py`

1. **`core/sandbox.py` (`cham_code_python`)**:
   - Thay lời gọi `subprocess.run(..., env=os.environ.copy())` trần bằng lớp bọc gọi `SecurityASTGate` + `SubprocessSandbox` từ `student_module.sandbox` (có khối `except ImportError` dự phòng kiểm tra AST tĩnh tối thiểu nếu chạy tách rời).
   - **Giữ nguyên 100% hợp đồng 4 khóa tiếng Việt gốc** để tương thích với `core/symbolic_engine.py`, `core/validator.py` và `app_ui.py`:
     - Thành công: `{"trang_thai": "THÀNH CÔNG", "ket_qua_in_ra": ..., "loi_he_thong": "", "thoi_gian_chay": ...}`
     - Vi phạm AST: `{"trang_thai": "VI PHẠM AN NINH AST (SECURITY BLOCKED)", "ket_qua_in_ra": "", "loi_he_thong": ..., "thoi_gian_chay": "0.0s"}`
     - Quá giờ: `{"trang_thai": "QUÁ THỜI GIAN (TIME LIMIT EXCEEDED)", "ket_qua_in_ra": "", "loi_he_thong": ..., "thoi_gian_chay": ...}`
     - Lỗi thực thi: `{"trang_thai": "LỖI THỰC THI (RUNTIME ERROR)", "ket_qua_in_ra": ..., "loi_he_thong": ..., "thoi_gian_chay": ...}`
2. **`core/validator.py` (`_run_sandbox_verification`) & `core/generator.py` (`_auto_sync_short_answer_with_sandbox`, `_auto_sync_mcq_answer_with_sandbox`)**:
   - Kiểm tra `SecurityASTGate().inspect(code)` và `FORBIDDEN_PYTHON_PATTERNS` trước khi đưa mã sinh bởi LLM vào sandbox.

---

## Bản vá #2 — Điều phối Khóa VRAM FIFO Liên tiến trình & Đồng bộ `num_ctx = 2048`

1. **`app_ui.py` (`_get_gpu_vram_lock`, `_acquire_vram_slot`)**:
   - Kết hợp khóa nội tiến trình `threading.Lock` với `VRAMCoordinator(lock_file_path=os.path.join(BASE_DIR, "data", ".gpu_vram.lock"))` (hàng đợi vé FIFO liên tiến trình).
2. **`core/generator.py` (`call_ollama_json`) & `core/retriever.py` (`_get_vector_db`)**:
   - Bảo vệ lời gọi HTTP `/api/chat` và nhúng vector `OllamaEmbeddings(model="nomic-embed-text", base_url=os.environ.get("OLLAMA_HOST", "http://localhost:11434"))` qua cơ chế khóa VRAM re-entrant theo luồng, đồng bộ `num_ctx = 2048` và `keep_alive = "5m"`.
3. **`Modelfile`**:
   - Cập nhật `PARAMETER num_ctx 2048` khớp cấu hình phần cứng mục tiêu RTX 3050 4GB VRAM.

---

## Bản vá #3 — Ghi JSON Nguyên tử, Nối Dual-Vault (Vault A / Vault B) & Nhúng Tab 2 Học sinh

1. **`app_ui.py` (`load_question_bank`, `save_to_question_bank`, `delete_from_question_bank`) & `core/exam_importer.py`**:
   - Ghi tệp bằng `atomic_write_json` (temp + `fsync` + `os.replace` dưới khóa tệp).
   - Sinh mã câu hỏi từ `max_id + 1` kèm hậu tố UUID ngắn (`Q{max_id+1:04d}_{uuid4}`) thay vì `len(bank) + 1` để triệt tiêu trùng khóa sau khi xóa câu hỏi.
2. **`app_ui.py` (`approve_single`, `approve_exam`, `with tab_student:`)**:
   - Khi Giáo viên duyệt câu hỏi / đề thi: tự động đăng ký vào **Vault A (`exam_vault.json`)** qua `QuestionVault.register_exam_vault_item(...)`; cung cấp tùy chọn tường minh để phát hành câu hỏi luyện tập sang **Vault B (`practice_vault.json`)** qua `QuestionVault.release_teacher_item_to_practice(...)`.
   - Thay thế khối giao diện cũ trong `with tab_student:` bằng:
     ```python
     from student_module.ui.streamlit_views import render_student_portal
     render_student_portal(
         vram_lock=_get_gpu_vram_lock(),
         repo_root=BASE_DIR,
         embedded=True,
     )
     ```

---

## Bản vá #4 — Bảo toàn Toàn vẹn Chỉ báo `chi_bao_NLc` & Bổ sung Từ điển SGK Bài 31–32

1. **`core/retriever.py` (`_get_nlc_and_scoring`)**:
   - Kiểm tra đồng thời `bai_hoc_anh_xa` và `dang_cau_hoi_phu_hop`, gỡ bỏ phép cắt `nlc_list[:3]` để giữ đủ 4–5 chỉ báo năng lực cho Bài 23, 25, 31, 32.
2. **`app_ui.py`**:
   - Bảo toàn các trường `"chi_bao_NLc"`, `"blueprint_id"`, `"visible_tests"`, `"hidden_tests"` khi lưu ngân hàng câu hỏi.
3. **`data/grounded_glossary.json`**:
   - Bổ sung 8 mục thuật ngữ chuẩn SGK Tin học 10 KNTT cho **Bài 31** và **Bài 32** (trang 149–156).

---

## Bản vá #5 — Đồng bộ Động `_rotate_topic_f_specs` trong `core/exam_assembler.py`

- Đọc động phạm vi bài học và danh sách blueprint từ `core.symbolic_engine._build_registry()`:
  - `MCQ`: Bài 16..30 (không gán Bài 31, 32),
  - `TRUE_FALSE`: Bài 16..30 (không gán Bài 31, 32),
  - `SHORT_ANSWER`: Bài 16..28 và Bài 30 (loại Bài 29, 31, 32),
  - `ESSAY_CODE`: nạp đủ toàn bộ **36 blueprint** (gồm cả `Bài 18: EC_BMI_CALC`, `Bài 27: EC_PASSWORD_STRENGTH`, `Bài 32: EC_KEYWORD_FREQ`) và xoay vòng bằng `itertools.cycle` khi số câu yêu cầu vượt kích thước pool.

---

## Bản vá #6 — Tách Bạch 3 Chuẩn Khảo thí Pháp quy (`CV 7991`, `TT 22`, `QĐ 764`)

1. **`data/ma_tran_de.json` & `core/exam_assembler.py` (`_get_point_map`, `assemble_exam`, `export_exam_to_docx`)**:
   - Hỗ trợ trường tùy chọn `"diem_theo_loai"` trên từng preset để cả 3 cấu trúc đề đều đạt tổng điểm chuẩn **`10.0` điểm**:
     - **Preset 1 (45 phút — `CV 7991/BGDĐT-GDTrH`, 70% TNKQ / 30% Tự luận)**: `12 MCQ (3.0đ) + 4 TRUE_FALSE (4.0đ) + 3 ESSAY_CODE (3.0đ) = 19 câu (10.0đ)`; xuất `.docx` có cột YCCĐ và mức độ chi tiết từng ý `a, b, c, d`.
     - **Preset 2 (15 phút — `TT 22/2021/TT-BGDĐT`)**: `6 MCQ × 1.0đ + 2 TRUE_FALSE × 2.0đ = 8 câu (10.0đ)`.
     - **Preset 3 (Mô phỏng Tốt nghiệp THPT — `QĐ 764/QĐ-BGDĐT`)**: `24 MCQ × 0.25đ + 4 TRUE_FALSE × 1.0đ = 28 câu (10.0đ)` (0 câu `SHORT_ANSWER`).
2. **`test_cross_exam_diversity.py`**:
   - Đọc động `len(preset_1_specs)` + `diem_theo_loai` và cô lập tệp lịch sử `recent_blueprints.json` trong `TemporaryDirectory` khi chạy kiểm thử.

---

## Bản vá #7 — Khởi chạy An toàn, Bảo mật XSRF/CORS & Nhật ký Thực nghiệm

1. **`launch_public.py`**: Gỡ bỏ `--server.enableXsrfProtection false` và `--server.enableCORS false`.
2. **`Start_Share_Web.bat`**: Sử dụng `cd /d "%~dp0"` thay cho đường dẫn máy trạm cố định.
3. **`experiments/logger.py` & `experiments/run_ablation.py`**: Bổ sung cột `"inference_provider"`, ghi cập nhật nguyên tử có cơ chế gộp `system_logs_pending_merge.jsonl`, và hỗ trợ cấu hình **`Config_5_NeuroSymbolic_v3`**.
4. **`requirements.txt`**: Ghi chú tham chiếu sang `student_module/requirements-student.txt` cho triển khai độc lập Module Học sinh.

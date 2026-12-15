# Phân hệ Học sinh (`student_module`) — Gia sư Socratic 3 Tầng & Cá nhân hóa NLc

Phân hệ độc lập bổ sung cho **Hệ thống Sinh Đề & Hỗ trợ Học tập Tin học 10 (`NCKH_A.I_Sinhde_Auto`)**, hỗ trợ:
- **Chấm bài tự động đa định dạng:** MCQ, Đúng/Sai bậc thang 2025, Trả lời ngắn, và Lập trình Python (`ESSAY_CODE`) qua **SecurityASTGate + Subprocess Sandbox** (chống hardcode/spoof bằng Test ẩn & AST Rubric).
- **Gia sư Socratic 3 Tầng chống rò rỉ:** Máy trạng thái `S0–S6` cưỡng chế Attempt-Gating & AST Edit-Delta, Bộ lọc rò rỉ 3 lớp (`ThreeLayerLeakFilter`), và tối đa 2 câu hỏi khái niệm SGK ở Tầng 2.
- **Cá nhân hóa Năng lực 2 Trục:** Theo dõi 17 bài học (`Bài 16–32`) và 6 chỉ báo NLc (`CC1–CS3`), tự động trộn đề bù lỗ hổng `<60%` theo tỷ lệ `60/20/20`.
- **Dual-Vault A/B & Xuất dữ liệu SPSS:** Cô lập hoàn toàn Kho Thi (`Vault A`) và Kho Luyện tập (`Vault B`), xuất CSV Telemetry 25 cột sạch PII chuẩn SPSS và SQLite Snapshot `.db`.

---

## 1. Chạy độc lập (Standalone)

Từ thư mục gốc kho mã nguồn `NCKH_A.I_Sinhde_Auto`:

```powershell
# 1. Tạo tệp cấu hình từ mẫu
Copy-Item student_module\.env.example .env

# 2. Chạy Cổng Học sinh Streamlit
streamlit run student_module/app_student.py
```

---

## 2. Chạy toàn bộ bộ kiểm thử (`unittest`)

Không cần cài `pytest` — toàn bộ kiểm thử dùng chuẩn `unittest` tương thích cả Python 3.11+ lẫn Python 3.14+:

```powershell
python -B -m unittest discover -s student_module/tests -p "test_*.py" -v
```

---

## 3. Triển khai Internet Cloud (Streamlit Community Cloud / HuggingFace Spaces)

1. **Cấu hình Secrets / `.env` (Hồ sơ A — CPU-only / Redacted API hoặc Offline 0-VRAM):**
   - Đặt `DEPLOYMENT_ENV=internet_cloud`
   - Đặt `CLASSROOM_PASSCODE=<mã_lớp_bí_mật>` và `STUDENT_TEACHER_PIN=<mã_pin_giáo_viên>` để phân quyền HS/GV.
   - Nếu dùng Gia sư AI miễn phí (Groq / OpenRouter / Gemini) qua `PayloadRedactor` (hỗ trợ đồng thời biến chuẩn `INFERENCE_*` và bí danh `API_*` / `STUDENT_API_*`):
     ```env
     INFERENCE_MODE=openai_compatible_redacted
     ALLOW_EXTERNAL_API_FALLBACK=true
     INFERENCE_BASE_URL=https://api.groq.com/openai/v1
     INFERENCE_API_KEY=gsk_...
     INFERENCE_MODEL=llama-3.1-8b-instant
     ```
   - Nếu muốn chạy 0-VRAM, 0-API, `<50ms`: đặt `INFERENCE_MODE=deterministic_offline`.
2. **Bảo mật XSRF trên Streamlit Cloud:**
   - Bảo đảm `.streamlit/config.toml` giữ `enableXsrfProtection = true` (mặc định của Streamlit).
3. **Lưu dữ liệu nghiên cứu bền vững (`STUDENT_DATA_DIR` & Ephemeral Disk):**
   - Đặt `STUDENT_DATA_DIR=<đường_dẫn_persistent_volume>` khi deploy Cloud/Docker để lưu bền SQLite WAL (`student_telemetry.db`) và Dual-Vault (`exam_vault.json`, `practice_vault.json`).
   - Cửa sổ chống lặp blueprint tách biệt rõ giữa **Kho Đề thi Giáo viên (`recent_blueprints.json` = `90` ID, ~4–5 đề)** và **Kho Luyện tập Học sinh (`practice_recent.json` = `60` ID)**.
   - Cuối mỗi buổi thực nghiệm, giáo viên đăng nhập **Tab 3 — Quản trị Phiên, Dual-Vault & Xuất SPSS** để tải **CSV Telemetry** và **SQLite Snapshot (`.db`)**.

---

## 4. Nhúng vào `app_ui.py` (`v3.0.1` Bridge)

Xem hướng dẫn chi tiết từng dòng mã tại [UPSTREAM_V301_PATCH_GUIDE.md](docs/UPSTREAM_V301_PATCH_GUIDE.md). Tại khối Tab 2 Học sinh (`with tab_student:` trong `app_ui.py`):

```python
with tab_student:
    from student_module.ui.streamlit_views import render_student_portal
    render_student_portal(
        vram_lock=_get_gpu_vram_lock(),
        repo_root=BASE_DIR,
        embedded=True,
    )
```

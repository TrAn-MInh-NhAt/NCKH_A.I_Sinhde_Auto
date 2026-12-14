# Hướng dẫn Bản vá Thượng nguồn `v3.0.1` (`UPSTREAM_V301_PATCH_GUIDE.md`)

Tài liệu này liệt kê **5 bản vá tối thiểu** và **điểm nhúng 3 dòng** để tích hợp `student_module` vào nhánh chính `v3.0.0` của `NCKH_A.I_Sinhde_Auto` (bàn giao cho anh Nhật). Toàn bộ mã nguồn `student_module/` hiện tại **không sửa bất kỳ tệp nào của `v3.0.0`** và có thể chạy độc lập ngay lập tức.

---

## Patch 1 — Điểm nhúng 3 dòng tại `app_ui.py:1691` (Cổng Học sinh)

Thêm 1 tab `🎓 Cổng Học sinh` vào thanh `st.tabs([...])` chính và gọi:

```python
with tab_hoc_sinh:
    from student_module.ui.streamlit_views import render_student_portal
    render_student_portal(vram_lock=st.session_state.get("gpu_vram_lock"))
```

- **Tương thích VRAM:** Truyền `vram_lock` (nếu có `threading.Lock` dùng chung) để `VRAMCoordinator` phối hợp 1-GPU (RTX 3050 4GB) giữa Module Giáo viên và Gia sư Socratic.

---

## Patch 2 — Khóa VRAM dùng chung tại `core/ai_engine.py:42`

Khởi tạo 1 khóa liên tiến trình / nội tiến trình dùng chung cho các lời gọi Ollama sinh đề:

```python
import threading
GPU_VRAM_LOCK = threading.Lock()
```

Bọc lời gọi `ollama.chat(...)` / `requests.post(.../api/generate)` bằng `with GPU_VRAM_LOCK:` và lưu tham chiếu vào `st.session_state["gpu_vram_lock"] = GPU_VRAM_LOCK` trong `app_ui.py`.

---

## Patch 3 — Chuẩn hóa `id` trùng lặp & trường `chi_bao_NLc` tại `core/exam_importer.py:118`

Hiện tại `exam_importer.py` có thể sinh `id` trùng (ví dụ `Q0003` xuất hiện nhiều lần) hoặc cắt `[:3]` danh sách `chi_bao_NLc` ở Bài 31–32.
- **Khuyến nghị `v3.0.1`:** Khi import câu hỏi mới, gắn thêm `content_uid` (SHA-256 chuẩn hóa) hoặc hậu tố `__dupN` khi trùng `id`, và bỏ giới hạn `[:3]` khi ánh xạ `chi_bao_NLc` từ `data/ma_tran_de.json`.

---

## Patch 4 — Tách biệt Kho Thi (`exam_vault.json`) và Kho Luyện tập (`practice_vault.json`) tại `core/question_bank.py:65`

- Giữ nguyên `data/question_bank.json` / `data/exam_vault.json` làm **Kho Đề thi (Vault A)** chỉ đọc với Phân hệ Học sinh.
- Khi giáo viên bấm nút **"Phát hành vào Kho Luyện tập"** trong giao diện GV, gọi:
  ```python
  from student_module.data_access.question_vault import QuestionVault
  from student_module.config import load_config
  vault = QuestionVault(load_config())
  vault.release_teacher_item_to_practice(raw_question_dict)
  ```
  để tự động kiểm tra chống nhiễm đề thi (`param_fingerprint` + Cosine >= 0.85).

---

## Patch 5 — Bảo vệ đường dẫn dữ liệu tương đối tại `app_ui.py:24`

Sử dụng `Path(__file__).resolve().parent` thay vì đường dẫn tương đối trần (`"data/..."`) để ứng dụng chạy ổn định dù khởi động từ thư mục làm việc nào (Windows PowerShell, Streamlit Cloud, hay HuggingFace Spaces).

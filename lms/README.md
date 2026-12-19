# TinHoc10 LMS – Nền tảng Học tập & Khảo thí Tin học 10 (Chủ đề F)

Nền tảng web học tập, luyện tập và khảo thí trực tuyến dành cho môn **Tin học 10 – Chủ đề F (Bài 16–32, SGK Kết nối tri thức)**, kế thừa trực tiếp lõi AI sinh và kiểm định đề **Neuro-Symbolic Agentic RAG** tại `D:\AI_Agent_NCKH` theo cơ chế bọc chỉ-đọc (`lms/backend/core_adapter.py`).

- **Đơn vị:** Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng
- **Nhóm tác giả:** Trần Minh Nhật, Phạm Kỳ Hải, Nguyễn Hữu Lộc
- **Giảng viên hướng dẫn:** TS. Đoàn Duy Bình

---

## 1. Kiến trúc & Điểm nổi bật

- **Bảo toàn tuyệt đối lõi AI (`D:\AI_Agent_NCKH`):** `lms/backend/core_adapter.py` chỉ nạp mô-đun đọc từ `D:\AI_Agent_NCKH\core\`, khóa tuần tự `threading.Lock()` bảo vệ GPU RTX 3050 4GB VRAM và chuyển hướng mọi tệp tạm/xuất (`.docx`, `.xlsx`, `.csv`, lịch sử blueprint/concept) vào `D:\AI_Agent_NCKH\lms\storage\`.
- **Ngôn ngữ thiết kế Neo-Brutalist + Bento Grid:** Sử dụng token màu cố định tại `static/css/theme.css`, hỗ trợ Light/Dark mode, `@media print` trắng đen A4, phông chữ `Bricolage Grotesque` / `Be Vietnam Pro` / `JetBrains Mono` (`tabular-nums`).
- **3 phân hệ đầy đủ:**
  - **Giáo viên:** Dashboard Bento, Studio sinh đề AI chạy nền (Local Ollama mặc định hoặc Cloud API theo phiên — không lưu API Key xuống SQLite), Ngân hàng đề & nạp tệp `.docx/.json/.txt/.md`, Quản lý lớp & nhập học sinh CSV/XLSX, Giao bài, Chấm tay Tự luận Code, Phân tích biểu đồ `Chart.js` (phổ điểm, câu sai nhiều, năng lực `NLc`), xuất Word `.docx` & bảng điểm `.xlsx/.csv`.
  - **Học sinh:** Dashboard tiến độ Chủ đề F & gợi ý bài cần ôn, Kho học liệu 17 bài (Bài 16–32) + tự luyện nhanh kiểm chứng Sandbox, Phòng thi tập trung **Focus Exam Mode** (đồng hồ theo server, tự động lưu nháp mỗi 7s, phím tắt `A–D` & `Ctrl+Enter`, chấm bậc thang `TRUE_FALSE` chuẩn 2025–2026, chạy thử & chấm code Python cô lập AST/subprocess), Kết quả chi tiết theo `show_result_mode` (`IMMEDIATE` / `AFTER_CLOSE` / `SCORE_ONLY`).
  - **Quản trị (`ADMIN`):** Quản lý tài khoản, theo dõi hàng đợi `generation_jobs`, kiểm tra kết nối lõi AI & Ollama, tải sao lưu `storage/lms.db`.

---

## 2. Cấu trúc thư mục

```text
D:\AI_Agent_NCKH\lms\
├── backend/
│   ├── main.py              # Khởi tạo FastAPI, mount static & route giao diện
│   ├── config.py            # Đọc .env, đường dẫn storage & CORE_AI_DIR
│   ├── database.py          # SQLAlchemy (mặc định SQLite; hỗ trợ Postgres/SQL Server)
│   ├── models.py            # 10 bảng dữ liệu LMS
│   ├── auth.py              # Hash scrypt + session cookie HttpOnly (SameSite=Lax)
│   ├── schemas.py           # Pydantic request/response schemas
│   ├── scoring.py           # Chấm MCQ, bậc thang TRUE_FALSE 2025-2026, SA & Code
│   ├── code_grader.py       # Sandbox AST whitelist + subprocess cô lập (2.0s, 4KB)
│   ├── core_adapter.py      # Lớp bọc chỉ-đọc tới D:\AI_Agent_NCKH\core\
│   ├── job_queue.py         # Hàng đợi sinh đề AI chạy nền (1 job/lần)
│   ├── seed.py              # Dữ liệu mẫu khởi động (3 vai trò, 17 bài học, đề & bài nộp)
│   └── routers/             # auth, exam, teacher, student, study, admin
├── static/
│   ├── css/                 # theme.css, layout.css, components.css, exam.css
│   └── js/                  # api.js, shell.js, icons.js
├── templates/               # 11 giao diện HTML5 theo 3 vai trò + exam_print.html
├── storage/                 # lms.db, exports/, uploads/
├── scripts/start_lms.bat    # Khởi chạy 1-click trên Windows
├── .env.example
├── requirements.txt
└── README.md
```

---

## 3. Hướng dẫn cài đặt & Khởi chạy

### Cách 1: Khởi chạy nhanh 1-click (tại thư mục gốc `D:\AI_Agent_NCKH`)
Nhấp đúp tệp `Start_TinHoc10_LMS.bat` ngay tại `D:\AI_Agent_NCKH\` (hoặc `lms\scripts\start_lms.bat`):
```powershell
cd D:\AI_Agent_NCKH
.\Start_TinHoc10_LMS.bat
```
Mở trình duyệt tại: **http://127.0.0.1:8000** (hệ thống tự mở trình duyệt cục bộ ngay lập tức, sau đó tự đăng ký link **Cloudflare Quick Tunnel** chạy nền và tự động copy link `https://*.trycloudflare.com` vào Clipboard để gửi cho học sinh vào làm bài).

### Cách 2: Chạy thủ công từ thư mục `lms\`
```powershell
cd D:\AI_Agent_NCKH\lms
..\venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

*(Thanh chia sẻ Cloudflare ở phía trên giao diện Giáo viên cũng cho phép theo dõi trạng thái, Copy link 1-click hoặc bật/tắt đường truyền bất kỳ lúc nào.)*

---

## 4. Tài khoản Demo Local (Khởi tạo tự động lần đầu)

> **Lưu ý bảo mật:** Vui lòng đổi toàn bộ mật khẩu mặc định và đặt `SECRET_KEY` ngẫu nhiên mạnh trong `.env` trước khi đưa lên mạng công khai.

| Vai trò | Email | Mật khẩu mặc định | Ghi chú |
| :--- | :--- | :--- | :--- |
| **Quản trị (`ADMIN`)** | `admin@tinhoc10.edu.vn` | `Admin@123` | Quản lý tài khoản, sao lưu DB |
| **Giáo viên (`TEACHER`)** | `gv.tinhoc@tinhoc10.edu.vn` | `Teacher@123` | Phụ trách lớp `10A1` (mã lớp `TIN10A1`) |
| **Học sinh (`STUDENT`)** | `hs01@tinhoc10.edu.vn` .. `hs08@tinhoc10.edu.vn` | `Student@123` | `hs01`–`hs06` có sẵn bài nộp mẫu để xem biểu đồ |

# HỒ SƠ GIẢI TRÌNH KỸ THUẬT, BẢO MẬT, GIAO DIỆN & PHƯƠNG PHÁP LUẬN HỌC THUẬT
**Đề tài NCKH:** *AI Agent Sinh và Kiểm định Đề thi Tin học THPT bằng Agentic RAG (Tích hợp Kiến trúc Neuro-Symbolic & Gia sư Socratic Cá nhân hóa Năng lực)*  
**Đơn vị:** Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng  
**Phạm vi chuyên môn:** Môn Tin học lớp 10 – Chủ đề F (*Giải quyết vấn đề với sự trợ giúp của máy tính – Lập trình Python*, Bài 16–32, SGK *Kết nối tri thức với cuộc sống*)

---

## MỤC LỤC TỔNG QUAN
1. [Cam kết & Bằng chứng Tuân thủ 4 Nguyên tắc Tương thích Ngược 100%](#1-cam-kết--bằng-chứng-tuân-thủ-4-nguyên-tắc-tương-thích-ngược-100)
2. [Nhóm I — Hợp nhất `student_module/` lên Web FastAPI `lms/` & Nâng cấp Giao diện Học sinh](#2-nhóm-i--hợp-nhất-student_module-lên-web-fastapi-lms--nâng-cấp-giao-diện-học-sinh)
3. [Nhóm II — Đóng Toàn bộ Lỗ hổng Bảo mật P0/P1 & Chấm Điểm Tự luận Chuẩn 36 Blueprints](#3-nhóm-ii--đóng-toàn-bộ-lỗ-hổng-bảo-mật-p0p1--chấm-điểm-tự-luận-chuẩn-36-blueprints)
4. [Nhóm III — Khắc phục Lỗi Thực thi `core/`, Agentic RAG, Luồng Thẩm định Giáo viên HITL & Docker](#4-nhóm-iii--khắc-phục-lỗi-thực-thi-core-agentic-rag-luồng-thẩm-định-giáo-viên-hitl--docker)
5. [Nhóm IV — Chuẩn hóa Phương pháp luận Thực nghiệm, External Oracle & Kiểm định Thống kê](#5-nhóm-iv--chuẩn-hóa-phương-pháp-luận-thực-nghiệm-external-oracle--kiểm-định-thống-kê)
6. [Bảng Đối chiếu Tổng hợp với Đề cương Mẫu 2 (2026) & Checklist 15 Cam kết Cốt lõi](#6-bảng-đối-chiếu-tổng-hợp-với-đề-cương-mẫu-2-2026--checklist-15-cam-kết-cốt-lõi)
7. [Hồ sơ Bằng chứng Kiểm thử Tự động (`183/183 PASS`), Chịu tải Song song & Trình duyệt Thực tế (`Port 8000`)](#7-hồ-sơ-bằng-chứng-kiểm-thử-tự-động-183183-pass-chịu-tải-song-song--trình-duyệt-thực-tế-port-8000)
8. [Danh mục Tài liệu Tham khảo Học thuật, Tiêu chuẩn Kỹ thuật & Văn bản Pháp quy](#8-danh-mục-tài-liệu-tham-khảo-học-thuật-tiêu-chuẩn-kỹ-thuật--văn-bản-pháp-quy)

---

## 1. Cam kết & Bằng chứng Tuân thủ 4 Nguyên tắc Tương thích Ngược 100%

Toàn bộ đợt nâng cấp và khắc phục lỗi được thiết kế theo kiến trúc **Non-Breaking Additive Evolution**, đảm bảo khi đồng đội (`git pull origin main`) và kích đúp `Start_TinHoc10_LMS.bat` trên Windows, hệ thống khởi chạy ngay 100% không cần thao tác cấu hình thủ công:

| Nguyên tắc bắt buộc | Cơ chế kỹ thuật đảm bảo | Bằng chứng kiểm chứng thực tế |
| :--- | :--- | :--- |
| **1. Không thêm thư viện bên thứ ba mới** | Giữ nguyên 100% `requirements.txt` và `lms/requirements.txt`. Toàn bộ kiểm định thống kê (`Cochran's Q`, `Exact McNemar`, `Friedman`, `Wilcoxon`, `Holm-Bonferroni`), khoảng cách `Levenshtein`, chống `SSRF` và migration SQLite đều viết bằng thư viện chuẩn Python (`math`, `ipaddress`, `socket`, `urllib.parse`, `sqlite3`, `secrets`). | `git diff main -- requirements.txt lms/requirements.txt` trả về **0 dòng thay đổi**. |
| **2. Tương thích 100% với `lms/storage/lms.db` cũ** | Không xóa bảng, không đổi tên cột cũ. Hàm `migrate_sqlite_schema()` trong `lms/backend/database.py` đọc `PRAGMA table_info(questions)` và chỉ chạy `ALTER TABLE questions ADD COLUMN ... DEFAULT ...` cho 5 cột HITL mới khi cột chưa tồn tại. | Test `test_01_legacy_lms_db_migration_preserves_all_existing_data` dựng DB theo đúng schema cũ, chèn tài khoản/đề thi/câu hỏi cũ, chạy `init_db()` 2 lần liên tiếp: **0 mất dữ liệu, idempotent 100%**. |
| **3. Giữ nguyên 100% trải nghiệm `Start_TinHoc10_LMS.bat`** | - Chèn `CORE_AI_DIR` & `BASE_DIR` vào `sys.path` ngay đầu `lms/backend/config.py` để `cwd = lms/` luôn nạp được cả `core/` lẫn `student_module/`.<br>- Tự động sinh khóa mật mã 256-bit lưu tại `lms/storage/.secret_key` nếu chưa đặt biến môi trường `SECRET_KEY`.<br>- Giữ đủ 3 nút điền nhanh tài khoản dùng thử tại `http://127.0.0.1:8000/login` và `localhost`, tự động gỡ nút `Admin/Teacher` khi truy cập qua `*.trycloudflare.com`.<br>- Giữ nguyên cả `Local Ollama` (mặc định) và `Cloud API`, mở khóa `fallback_local=True` cho cả `HTTP 400/401/403/404/429/5xx`. | Đã khởi chạy thật `uvicorn backend.main:app --host 127.0.0.1 --port 8000` với `cwd = lms/` và điều khiển trình duyệt Microsoft Edge thực tế đăng nhập cả 3 luồng. |
| **4. Kho Git sạch tuyệt đối** | Bổ sung `.secret_key`, `lms/storage/.secret_key`, `lms/storage/*.part`, `lms/tools/` vào `.gitignore` và `.dockerignore`. | `git status --porcelain` sạch 100% tệp runtime (`.db`, `.secret_key`, `venv/`, `__pycache__`). |

---

## 2. Nhóm I — Hợp nhất `student_module/` lên Web FastAPI `lms/` & Nâng cấp Giao diện Học sinh

### Hạng mục I.1: Khắc phục đứt gãy đường dẫn `cwd = lms/`, Xung đột Proxy Loopback & Tách phụ thuộc Streamlit khỏi tầng Schema
- **Tệp, hàm & dòng thay đổi:**
  - [`lms/backend/config.py`](../lms/backend/config.py) (`#L29-L41`): Chèn `CORE_AI_DIR` và `BASE_DIR` vào đầu `sys.path`; tự động bổ sung `localhost,127.0.0.1,::1` vào biến môi trường `NO_PROXY`/`no_proxy` (đồng bộ tại [`core/generator.py`](../core/generator.py) `#L139-L146`) để kết nối `Local Ollama (http://localhost:11434)` không bao giờ bị định tuyến nhầm qua HTTP Proxy hệ thống trên Windows (`HTTP 403 Forbidden`).
  - [`lms/backend/core_adapter.py`](../lms/backend/core_adapter.py) (`#L123-L176`): Chuyển `get_core_status()` sang kiểm tra lười (*lazy inspection*) trực tiếp `core.symbolic_engine._build_registry()` mà không nạp sớm `core.exam_assembler` / `chromadb` / `langchain_community` vào tiến trình FastAPI chính khi Giáo viên chỉ mở trang tổng quan `/teacher`.
  - [`student_module/schemas/normalizer.py`](../student_module/schemas/normalizer.py) (`#L36-L94`): Chuyển định nghĩa gốc `load_nlc_labels()`, `_FALLBACK_NLC_LABELS` và bổ sung hàm `clean_sgk_ocr_artifacts()` về tầng `schemas` không phụ thuộc giao diện; tái xuất ngược tại [`student_module/ui/streamlit_views.py`](../student_module/ui/streamlit_views.py) (`#L77-L79`).
  - [`student_module/tests/test_e2e_integration.py`](../student_module/tests/test_e2e_integration.py) (`#L959-L1028`): Chạy kiểm chứng chữ ký `core.*` trong tiến trình con cô lập (`subprocess.run([sys.executable, "-B", "-c", ...])`) để giữ sạch `sys.modules` không nạp ngầm `chromadb`/`langchain_community` trong tiến trình `0-VRAM` của `SGKStore`.
  - **Trước khi sửa:** Chạy `Start_TinHoc10_LMS.bat` đặt `cwd = lms/` khiến Python không tìm thấy gói `student_module`; gọi `load_nlc_labels` kéo theo `import streamlit` vào tiến trình FastAPI; bài test ranh giới nhánh `fix/student-module-v2` báo lỗi khi hợp nhất vào `main`.
  - **Sau khi sửa:** FastAPI nạp trực tiếp toàn bộ `student_module` với `0` phụ thuộc `streamlit` và `0` chiếm dụng VRAM khởi tạo; bộ test gốc đạt **`165/165 PASS`** trên nhánh tích hợp `main`.
- **Tại sao phải thay đổi (Luận cứ kỹ thuật):** Tách biệt rạch ròi tầng mô hình dữ liệu miền (`Domain Schema`) khỏi tầng trình diễn (`Presentation Layer` — Streamlit vs FastAPI) theo nguyên lý *Clean Architecture*, đồng thời bảo toàn bất biến `0-VRAM` cho tác vụ tra cứu SGK chỉ-đọc trên GPU 4GB VRAM.
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2_De cuong chi tiet 2026.docx` (`mau2_decuong.md`): **Mục 1 (Dòng 91)**, **Mục 5.1 (Dòng 173–174: FastAPI)**, **Bảng 8.1 STT 4 (Dòng 265: tích hợp hệ thống qua FastAPI backend)**.
  - `Checklist_Doi_chieu_De_cuong_va_San_pham.docx`: **Phần 0 #15**, **Mã B1.4, B2.5, B7.1–B7.5**.
- **Luận chứng Học thuật & Pháp quy:** Kiến trúc phân tách cổng và bộ chuyển đổi (*Hexagonal / Clean Architecture*); tuân thủ chuẩn năng lực Tin học `CC1..CS3` theo **Thông tư 32/2018/TT-BGDĐT**.

---

### Hạng mục I.2: Xây dựng Cầu nối REST API `/api/socratic/*` & Ánh xạ Giả danh Học sinh Một chiều
- **Tệp, hàm & dòng thay đổi:**
  - [`student_module/api/lms_bridge_router.py`](../student_module/api/lms_bridge_router.py) (`#L1-L919`, tệp mới) & [`lms/backend/main.py`](../lms/backend/main.py) (`#L64-L72`): Xây dựng `LMSStudentBridge` và gắn 10 REST endpoints chuẩn dưới `/api/socratic` (`/catalog`, `/session/start`, `/session/submit`, `/session/hint`, `/session/ask-concept`, `/session/transfer`, `/sandbox/run`, `/adaptive/dashboard`, `/survey/submit`, `/admin/export/{kind}`), kèm lọc sạch nhiễu `"6DL" -> "Sai"` đồng bộ trên cả lời giải Tầng 3 (`_clean_verified_solution_ocr`) lẫn gợi ý khái niệm (`_clean_hint_dict_ocr`), kiểm tra thực tồn biến thể chuyển giao `has_transfer_variant` trước khi bật nút `Transfer Task`, và áp trần `16KB` mã nguồn / `4KB` stdout / giới hạn tần suất / bảo toàn khoảng trắng đầu dòng trên `/sandbox/run`.
  - [`lms/backend/routers/study_router.py`](../lms/backend/routers/study_router.py) (`#L75-L150`): Nâng cấp `/api/study/practice/question` ủy quyền sang `Vault B` Socratic (xóa bỏ việc trả thẳng `correct_answer_json` xuống trình duyệt trước khi làm bài) và khóa gian lận tự gửi `is_correct=true` ở `/api/study/practice/submit`.
  - **Trước khi sửa:** Toàn bộ máy trạng thái Gia sư Socratic 3 tầng `S0–S6`, bộ lọc chống lộ đáp án `ThreeLayerLeakFilter`, động cơ `Pelánek Elo`, đồ thị tiên quyết `PrerequisiteDAG` và khảo sát `SUS/TAM` nằm rời rạc trên giao diện Streamlit độc lập, chưa phục vụ học sinh đăng nhập Web `TinHoc10_LMS`; endpoint `/api/study/practice/question` trả lộ đáp án đúng ngay trong gói tin câu hỏi và tự động tráo ngầm `Bài 31 -> Bài 26` khi thiếu mẫu MCQ.
  - **Sau khi sửa:**
    1. Chốt chặn biên `_assert_zero_secret_leak()` quét đệ quy mọi JSON trả về ở trạng thái chưa kết thúc (`S0–S5`), cam kết **0% rò rỉ** bất kỳ trường nào thuộc `SecretEnvelope` (`dap_an`, `dap_an_ngan`, `dap_an_mau`, `tf_truth_map`, `hidden_tests`, `verified_explanation`).
    2. Hàm `resolve_student_pseudonym(user)` ánh xạ một chiều `(user.class_id, user.id) -> HS_C{class_id}_{id:04d}`, tuyệt đối không ghi Họ tên, Email hay Mã học sinh thật vào `student_telemetry.db` hoặc 3 tệp xuất CSV SPSS (`29`, `34`, `43` cột).
    3. Đồng bộ tự động mỗi lượt nộp Socratic sang bảng `PracticeLog` của `lms.db` để thống kê chuyên cần Giáo viên và huy hiệu tiến độ học sinh nhất quán tức thời.
    4. Khóa chặt cặp `(bai_hoc, loai_cau_hoi)` thực tế từ `Vault B`: tuyệt đối không bao giờ tráo bài học khác ngoài lựa chọn của học sinh.
- **Tại sao phải thay đổi (Luận cứ kỹ thuật & bảo mật):** Trong khảo thí và gia sư thông minh, việc gửi kèm đáp án xuống client trước khi học sinh nộp bài cho phép xem đáp án chỉ bằng `F12 -> Network`, phá vỡ hoàn toàn hiệu lực đo lường năng lực thực nghiệm. Đồng thời, học sinh lớp 10 THPT (15–16 tuổi) thuộc nhóm dữ liệu cá nhân trẻ em cần bảo vệ nghiêm ngặt.
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2`: **Tóm tắt (Dòng 35–36: "sandbox chấm mã Python và cơ chế gợi ý ba tầng cho người học", từ khóa "Socratic Scaffolding")**, **Mục 1 (Dòng 91: Khối 3 hỗ trợ luyện tập)**, **Bảng 8.1 STT 4 & 5 (Dòng 265–266)**.
  - `Checklist`: **Phần 0 #15**, **Mã B7.1, B7.2, B7.3, B7.4, B7.5, B11.6 (ẩn danh dữ liệu học sinh THPT)**.
- **Luận chứng Học thuật & Pháp quy:**
  - Lý thuyết Giàn giáo Sư phạm (*Instructional Scaffolding*) & Tác hại của AI không rào chắn sư phạm: **Wood, Bruner & Ross (1976)** (`DOI: 10.1111/j.1469-7610.1976.tb00381.x`); **Bastani et al. (2025)**, *PNAS* (`DOI: 10.1073/pnas.2422633122`); **Kazemitabaar et al. (2024) — CodeAid**, *ACM CHI 2024* (`DOI: 10.1145/3613904.3642773`).
  - Bảo vệ dữ liệu cá nhân trẻ em & khử định danh trong nghiên cứu giáo dục: **Điều 20 Nghị định 13/2023/NĐ-CP** của Chính phủ Việt Nam.

---

### Hạng mục I.3: Nâng cấp Toàn diện 5 Trang Giao diện Học sinh & Chấm bài (`student_study`, `student_dashboard`, `exam_room`, `student_result`, `teacher_grading`) & Vá CSS/OCR
- **Tệp, hàm & dòng thay đổi:**
  - [`lms/static/js/api.js`](../lms/static/js/api.js) (`#L80-L205`) & [`lms/backend/preview_a4.py`](../lms/backend/preview_a4.py) (`#L10-L91`): Bổ sung `isLoopbackHost()`, `renderSafeInlineMd()` (escape HTML trước rồi mới dựng tiêu đề `##`/`###`, `<code>` và `<strong>`, chống XSS 100%) và `renderQuestionStemHtml()` / `_format_mixed_html()` (thay thế đúng vị trí `[[CODE_BLOCK]]`, loại trừ tiêu đề/danh sách Markdown `### ...` khỏi bộ nhận diện comment `#` Python, giữ nguyên ranh giới hàng rào ```` ```python ... ``` ```` trên cả bản xem trước A4, nhận diện chuẩn phép gán phần tử danh sách theo chỉ số `ds[1] = 12`, gán bộ `a, b = 1, 2`, từ khóa `global` và bảo toàn 4 dấu cách thụt lề Python).
  - [`lms/static/css/components.css`](../lms/static/css/components.css) (`#L75`): Bổ sung `color 0.12s ease, border-color 0.12s ease` vào thuộc tính chuyển cảnh nút `.btn` (`transition: transform 0.08s ease, box-shadow 0.08s ease, background 0.12s ease, color 0.12s ease, border-color 0.12s ease`).
  - [`lms/templates/student_study.html`](../lms/templates/student_study.html) (`#L1-L614`): Bổ sung dạng thứ 4 `ESSAY_CODE` có trình soạn thảo mã đánh số dòng; tích hợp trọn luồng Gia sư Socratic `S0–S6` (khóa gợi ý khi chưa tự làm `Attempt-Gating`, hỏi khái niệm SGK ở Tầng 2, mở lời giải chuẩn + bài tập tương đương `Transfer Task` ở Tầng 3); đồng bộ danh mục động từ `/api/socratic/catalog`; sửa `white-space: pre-line` thành `white-space: pre` / `pre-wrap` giữ nguyên thụt lề Python; tự làm mới huy hiệu `practiced_count`.
  - [`lms/templates/student_dashboard.html`](../lms/templates/student_dashboard.html) (`#L58-L407`): Bổ sung Bản đồ nhiệt năng lực 2 trục `Pelánek Elo (Bài 16–32 × NLc CC1–CS3)`, cảnh báo lỗ hổng `< 60%` kèm giải thích cây tiên quyết `PrerequisiteDAG`, lộ trình ôn tập thích ứng `60% Bù lỗ hổng / 20% Chẩn đoán / 20% Ôn giãn cách`, và Modal khảo sát chuẩn `Brooke (1996) SUS 10 câu + Davis (1989) TAM 11 câu`.
  - [`lms/templates/student_result.html`](../lms/templates/student_result.html) (`#L49-L175`), [`lms/templates/exam_room.html`](../lms/templates/exam_room.html) (`#L58`, `#L110-L165`) & [`lms/templates/teacher_grading.html`](../lms/templates/teacher_grading.html) (`#L76`, `#L147-L185`): Xóa bỏ hoàn toàn `JSON.stringify(...)` thô và việc xóa mất `[[CODE_BLOCK]]` trên cả giao diện Học sinh lẫn Modal chấm bài Giáo viên; render an toàn Markdown inline `` `code` `` trong phương án A/B/C/D & mệnh đề a/b/c/d, hiển thị trực quan bài làm đối chiếu đáp án chuẩn, mã Python giữ nguyên thụt lề và kết quả Sandbox.
  - **Trước khi sửa:** Mất hoàn toàn thụt lề 4 dấu cách Python do `white-space: pre-line` (lỗi chí mạng với ngôn ngữ dùng thụt lề định khối lệnh như Python!); trang kết quả in chuỗi JSON thô `{"answer":"B"}`; trang tự học thiếu dạng Tự luận Code và chưa có Socratic/Elo/SUS-TAM; trích dẫn SGK Bài 19 trang 102 dính nhiễu mã hóa Glyph-ID `"6DL"` thay vì `"Sai"`.
  - **Sau khi sửa:** Thụt lề Python 4 dấu cách hiển thị chuẩn xác tuyệt đối trên mọi màn hình; 0% JSON thô; sạch 100% nhiễu `"6DL"`; trải nghiệm Gia sư Socratic và Heatmap Elo mượt mà với `0` lỗi Console JS.
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2`: **Tóm tắt (Dòng 35–36)**, **Mục 1 (Dòng 91)**, **Bảng 8.1 STT 4 & 5 (Dòng 265–266)**.
  - `Checklist`: **Mã B3.2 (chất lượng giải mã/OCR tiếng Việt), B7.2, B7.4, B7.5, B11.4**.
- **Luận chứng Học thuật & Tiêu chuẩn:**
  - Mô hình ước lượng năng lực thích ứng khử đoán mò $P_{\text{guess}}$: **Pelánek (2016)** (`DOI: 10.1016/j.compedu.2016.03.017`) đối chứng cùng **Corbett & Anderson (1994/1995)** (`DOI: 10.1007/BF01099821`).
  - Thang đo khả dụng & chấp nhận công nghệ chuẩn quốc tế: **Brooke (1996) SUS** & **Davis (1989) TAM** (`DOI: 10.2307/249008`).
  - Chuẩn hiển thị khoảng trắng mã nguồn: **W3C CSS Text Module Level 3 (`white-space: pre`)**.

---

## 3. Nhóm II — Đóng Toàn bộ Lỗ hổng Bảo mật P0/P1 & Chấm Điểm Tự luận Chuẩn 36 Blueprints

### Hạng mục II.1: Triệt tiêu Lỗ hổng RCE Vượt ngục AST `match-case __globals__` & Cô lập 4 Lớp 128MB RAM
- **Tệp, hàm & dòng thay đổi:**
  - [`lms/backend/code_grader.py`](../lms/backend/code_grader.py) (`#L42-L132`): Thay thế hoàn toàn hàm kiểm tra AST sơ sài cũ và `subprocess.run` trực tiếp bằng `SecurityASTGate(allow_global=True)` và `SubprocessSandbox` 4 lớp từ `student_module/sandbox/`.
  - **Trước khi sửa:** Bộ lọc AST cũ chỉ chặn `ast.Attribute` nhưng bỏ sót hoàn toàn nút `ast.MatchClass` (Python 3.10+ Structural Pattern Matching) và truy cập subscript `__builtins__['__import__']`. Mã khai thác `Obj = int.mro()[1]; f = __builtins__['__import__']; match f: case Obj(__globals__=g): ...` vượt qua bộ lọc tĩnh dễ dàng để thực thi mã tùy ý (RCE) trên máy chủ Giáo viên, đồng thời tiến trình con không có giới hạn bộ nhớ RAM (dễ treo máy bởi bom bộ nhớ `'A' * 10**9`). Mặt khác, chặn nhầm từ khóa `global` khiến học sinh không chạy được bài tập chuẩn SGK **Bài 28 (Phạm vi của biến, trang 138)**.
  - **Sau khi sửa:**
    1. **Lớp 1 (`SecurityASTGate`):** Cấm tuyệt đối mọi thuộc tính/tên dunder (`__*__`) trên cả `ast.Attribute`, `ast.MatchClass.kwd_attrs`, `ast.Name`, chặn bom lũy thừa `a ** b` và nhân chuỗi tĩnh, nhưng mở có kiểm soát `allow_global=True` đúng phạm vi Bài 28 SGK lớp 10.
    2. **Lớp 2 (`SubprocessSandbox`):** Khởi chạy `sys._base_executable -I -S -B` cô lập hoàn toàn môi trường site-packages và biến môi trường nhạy cảm (`SECRET_KEY`, `API_KEY`).
    3. **Lớp 3 (`Win32 Job Object` / POSIX `RLIMIT_AS`):** Khóa cứng trần RAM **128 MB** (`JOB_OBJECT_LIMIT_PROCESS_MEMORY`), `ActiveProcessLimit = 1` (chặn fork-bomb) và `KILL_ON_JOB_CLOSE`.
    4. **Lớp 4 (`sys.addaudithook` & Path Sanitizer):** Khóa mọi lời gọi hệ thống mở tệp, mạng, tiến trình ở mức CPython runtime và tẩy sạch đường dẫn thư mục máy chủ khỏi `stderr`.
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2`: **Tóm tắt (Dòng 35: "kết hợp cùng sandbox chấm mã Python")**, **Mục 5.2.1 (Dòng 185: sandbox cô lập)**.
  - `Checklist`: **Mã B2.5, B6.2, B7.4**.
- **Luận chứng Chuẩn Bảo mật & Pháp quy:**
  - **OWASP Top 10:2021 — A03:2021 Injection / CWE-94 (Improper Control of Generation of Code)** & **CWE-400 (Uncontrolled Resource Consumption)**.
  - **Microsoft Win32 Job Objects Security Specification**; **SGK Tin học 10 KNTT Bài 28 trang 138**.

---

### Hạng mục II.2: Xóa Nhánh Tặng 100% Điểm Ảo & Tích hợp `PoolBuildOracle` Chấm Chuẩn 36/36 Blueprints (+ Chặn Hardcode 1-Test Fallback)
- **Tệp, hàm & dòng thay đổi:**
  - [`lms/backend/code_grader.py`](../lms/backend/code_grader.py) (`#L136-L493`): Xóa nhánh `if not cases: return max_points`; bổ sung `_normalize_test_cases_input()` và `_grade_via_oracle_autograder()` ủy quyền chấm 36 blueprints (`function_call` & `legacy_var_override`, tương thích cả `list[dict]` lẫn `dict` dạng `{"oracle_mode": ...}`) sang `AutoGrader`; bổ sung `_is_pure_literal_print_hardcode()` phân tích cây AST để kích hoạt **Mũ Chống Gian lận (Anti-Gaming Cap `<= 20%`)** ngay cả trên các câu `ESSAY_CODE` tùy chỉnh/nhập ngoài chỉ có duy nhất `1` test công khai (`hidden_total == 0`, ví dụ nộp `print(42)` tĩnh mà không có phép tính/cấu trúc điều khiển) mà không ảnh hưởng tới lời giải tính toán hợp lệ (`a = 20; b = 22; print(a + b)` đạt `1.0/1.0`).
  - [`lms/backend/job_queue.py`](../lms/backend/job_queue.py) (`#L95-L239`): Bổ sung `_build_oracle_essay_code_bundle()` gắn `PoolBuildOracle` (`>= 2` visible tests + `>= 4` hidden tests đã kiểm chứng chống hardcode) và đồng bộ `sample_code` đã chuẩn hóa tham số vào `correct_answer_json` ngay khi sinh đề.
  - [`lms/backend/routers/student_router.py`](../lms/backend/routers/student_router.py) (`#L401-L430`, `#L517-L533`) & [`lms/backend/scoring.py`](../lms/backend/scoring.py) (`#L112-L131`): Tương thích đồng thời cả danh sách test chuẩn hóa Oracle (`list[dict]` / `dict`) và danh sách test cổ điển.
  - **Trước khi sửa:** Toàn bộ 36/36 blueprints `ESSAY_CODE` trong `core/symbolic_engine.py` nhúng dữ liệu trực tiếp trong code mẫu (không dùng `input()`), nên `job_queue.py` chỉ sinh được tối đa 1 test rỗng hoặc `test_cases = []`. Khi `test_cases = []`, `code_grader.py` tặng thẳng **100% điểm tối đa** cho mọi bài nộp hợp lệ cú pháp (kể cả `x = 1`), hoặc tặng **100% điểm** cho bài nộp `print("ket_qua_mau")` chép từ đề bài!
  - **Sau khi sửa:**
    - Khi `test_cases == []`: trả về `score = 0.0`, `status = "MANUAL_GRADING_REQUIRED"` (Fail-Closed).
    - Toàn bộ **36/36 blueprints `ESSAY_CODE`** đều tự động sinh đủ `>= 2` test công khai + `>= 4` test ẩn độc lập, đạt **100% điểm (`1.0 / 1.0`)** với lời giải thuật toán chuẩn và khóa cứng mọi lời giải giả (`x = 1` hoặc `print(...)` tĩnh) ở mức **`<= 20%`** (`anti_gaming_capped = True`).
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2`: **Mục 1 (Dòng 91: chấm bài theo đáp án và ghi nhận kết quả tự động)**, **Mục 3.1 (Dòng 116: tham chiếu Sarsa et al., 2022 về sinh bài tập lập trình kèm bộ kiểm thử tự động)**.
  - `Checklist`: **Phần 0 #15**, **Mã B6.2, B7.2, B7.4**.
- **Luận chứng Học thuật:** **Sarsa et al. (2022)**, *Automatic Generation of Programming Exercises and Code Explanations Using Large Language Models*, ACM ICER 2022 (`DOI: 10.1145/3501385.3543957`).

---

### Hạng mục II.3: Đóng Các Lỗ hổng Xác thực, Lọc HTML `/login` Qua Tunnel, Cookie HTTPS, Lộ Đáp án Lượt Cuối `IN_PROGRESS`, SSRF 302-Redirect, 7 Bề mặt Cross-Teacher IDOR & CSV `\n=` Injection
- **Tệp, hàm & dòng thay đổi:**
  - [`lms/backend/config.py`](../lms/backend/config.py) (`#L46-L86`): Tự sinh khóa ngẫu nhiên `secrets.token_urlsafe(32)` lưu vào `lms/storage/.secret_key` thay cho chuỗi khóa tĩnh công khai trên Git; bổ sung trần tải tệp `MAX_UPLOAD_BYTES = 10 MB`.
  - [`lms/backend/auth.py`](../lms/backend/auth.py) & [`lms/backend/routers/auth_router.py`](../lms/backend/routers/auth_router.py): Tự động bật cờ `Secure` cho cookie phiên khi đi qua HTTPS Reverse Proxy / Cloudflare Tunnel (`X-Forwarded-Proto == "https"`, `CF-Visitor`), giữ nguyên HTTP trên `127.0.0.1`.
  - [`lms/backend/main.py`](../lms/backend/main.py) (`#L81-L132`) & [`lms/templates/login.html`](../lms/templates/login.html) (`#L39-L46`, `#L107-L116`): Giữ nguyên đủ 3 nút điền nhanh trên `127.0.0.1`/`localhost`, nhưng khi truy cập qua Cloudflare Tunnel (`CF-Connecting-IP` / `CF-Ray`) hoặc bất kỳ `Host` / `X-Forwarded-Host` khác loopback, **máy chủ trực tiếp bóc bỏ thẻ `<button>` và mật khẩu `Admin@123`, `Teacher@123` ngay khỏi mã nguồn HTML trước khi truyền qua mạng** (phòng thủ chiều sâu Server + Client, chặn lộ qua `curl` / `View Source`).
  - [`core/generator.py`](../core/generator.py) (`#L255-L309`, `#L367-L396`, `#L718`) & [`lms/backend/core_adapter.py`](../lms/backend/core_adapter.py) (`#L27-L92`) & [`lms/backend/routers/exam_router.py`](../lms/backend/routers/exam_router.py) (`#L184-L227`, `#L674-L689`): Xây dựng `validate_safe_public_https_url()` chặn **SSRF** đồng bộ ngay tại biên FastAPI (`POST /api/exams/generate`, `/api/exams/cloud/test`, `/api/exams/cloud/models`, `/regenerate`) trước khi tạo job nền hay nạp mô-đun nặng, đồng thời khóa `httpx.Client(follow_redirects=False, event_hooks={"request": [_ssrf_httpx_request_hook]})` bên trong `_make_openai_client()` để chặn đứng kỹ thuật vượt rào SSRF qua chuyển hướng `HTTP 301/302 -> http://127.0.0.1` hoặc `169.254.169.254`.
  - [`lms/backend/routers/student_router.py`](../lms/backend/routers/student_router.py) (`#L60-L98`, `#L503-L535`, `#L581-L703`): Khóa tuyệt đối lỗ hổng xem đáp án của Lượt 1 trong khi Lượt cuối (`2/2` hoặc `3/3`) đang ở trạng thái `IN_PROGRESS` (tự động chốt lượt quá hạn trước qua `finalize_attempt_if_expired()`, chỉ đếm `completed_attempts` có `status != "IN_PROGRESS"`, khóa `can_show_detail = False` và `nlc_summary = []` chừng nào còn `has_active_attempt` hoặc còn lượt thi trước giờ đóng đề); bổ sung `_remap_mcq_explanation_labels()` ánh xạ 1 lượt nhãn đảo phương án; áp giới hạn tần suất `24 lần/phút` trên `run_code_in_exam`.
  - [`lms/backend/routers/exam_router.py`](../lms/backend/routers/exam_router.py) (`#L90-L99`, `#L319-L480`) & [`lms/backend/routers/teacher_router.py`](../lms/backend/routers/teacher_router.py) (`#L43-L176`, `#L310-L790`): Khóa kín **toàn bộ 7 bề mặt Cross-Teacher IDOR** trên `teacher_router.py` (`GET /dashboard`, `GET /assignments`, `POST /assignments` chặn giao trái phép đề của giáo viên khác qua `_assert_exam_owner()`, `DELETE /assignments/{id}`, `GET /assignments/{id}/submissions`, `GET /attempts/{id}`, `PATCH /attempts/{id}/answers/{aid}/grade`, `GET /assignments/{id}/analytics`, `GET /assignments/{id}/export` qua `_assert_assignment_owner()`); đồng bộ gọi `finalize_attempt_if_expired()` trên toàn bộ 6 endpoint Giáo viên để tự động chốt và chấm điểm các bài thi `IN_PROGRESS` đã quá hạn kể cả khi học sinh không đăng nhập lại (đồng thời lọc sạch placeholder `[[CODE_BLOCK]]` trên bảng `hardest_questions`); trung hòa **CSV/Excel Formula Injection** kể cả biến thể ký tự xuống dòng dẫn đầu `\n=CMD...` (`val.lstrip()` + tiền tố `=`, `+`, `-`, `@`, `\t`, `\r`, `\n`); cấm ghi đè tài khoản `ADMIN/TEACHER` cũng như cấm chiếm đoạt học sinh đang thuộc lớp của giáo viên khác (`skipped_other_class`) khi nhập CSV; chặn tệp tải lên `> 10 MB` (`HTTP 413`).
- **Căn cứ Đề cương & Checklist:** `Mau 2 §2.3 (Dòng 108: bảo mật dữ liệu nhà trường)`, `Checklist B1.4, B7.1, B11.6`.
- **Luận chứng Chuẩn Bảo mật Quốc tế:** **OWASP Top 10:2021 (`A01` CWE-639 IDOR, `A02` Cryptographic Failures, `A03` CWE-1236 CSV Injection, `A05` Security Misconfiguration, `A10` CWE-918 SSRF)**; **RFC 6265 §4.1.2.5**; **RFC 1918 & RFC 6890**.

---

## 4. Nhóm III — Khắc phục Lỗi Thực thi `core/`, Agentic RAG, Luồng Thẩm định Giáo viên HITL & Docker

### Hạng mục III.1: Vá `TypeError` Kiểm chứng Ngược, Đồng bộ 3 Cổng Bắt buộc `C1..C3`, Mở khóa Cloud Fallback & Lọc PII
- **Tệp, hàm & dòng thay đổi:**
  - [`core/validator.py`](../core/validator.py) (`#L1995-L2142`, `#L2246-L2249`):
    1. Sửa lời gọi `_extract_executable_python_snippets(stem)` thiếu tham số `loai` và sai kiểu đối số tại dòng `2247` thành `_extract_executable_python_snippets(q_out, loai)`.
    2. Đồng bộ tên và logic 3 cổng bắt buộc (`cong_bat_buoc: True`) trong `_build_rubric_9_criteria()` khớp chính xác nguyên văn Đề cương: `C1_DapAn_ChinhXac`, `C2_BamSat_Nguon_SGK`, `C3_TinhDonTri_KhongMoHo` (cùng 6 tiêu chí chất lượng `C4..C9`), và khóa `is_pass = tier2["xep_loai"] == "ĐẠT" and rubric9["cong_bat_buoc_dat"]`.
  - [`core/generator.py`](../core/generator.py) (`#L98-L146`, `#L367-L618`, `#L755-L838`, `#L1615-L1915`, `#L2125-L2352`):
    1. Hợp nhất điều tiết RPM `_pace_cloud_batch_request()`, đọc header `Retry-After` và **Exponential Backoff 3 vòng (`2s, 5s, 12s`)** vào `_call_cloud_openai_compatible_with_meta()`.
    2. Mở khóa `fallback_local=True` hai tầng: khi Cloud API gặp lỗi `HTTP 400/401/403/404/429/5xx`, tự động chuyển sang `Local Ollama (llama3.2_tinhoc10)`; nếu cả daemon `Local Ollama` cũng đang ngoại tuyến (`ConnectionError`), chế độ Neuro-Symbolic tiếp tục hạ cấp an toàn về khung Symbolic đã kiểm chứng (`provider_used = "deterministic_offline"`, `used_local_fallback = True`) thay vì sập tiến trình sinh đề, đồng thời vẫn bảo toàn `SSRFBlockedError` không bị nuốt.
    3. Tích hợp tường lửa `PayloadRedactor` tẩy sạch PII tiếng Việt trên `chu_de_chi_tiet` ở cả `generate_question()`, `_generate_batch_dynamic()` và `generate_seed_mutated_question()` trước khi gửi tới Cloud API.
    4. Chuẩn hóa `chi_bao_NLc` trong `_generate_batch_dynamic()` luôn trả về `list[str]` (ví dụ `["CC1", "CS1"]`) thay vì `list[dict]`, xóa lỗi `TypeError` khi nối chuỗi.
    5. Bổ sung tham số `seed: int | None = None` vào `call_ollama_json()` phục vụ tái lập thực nghiệm, kèm ngắt mạch nhanh `mark_ollama_temporarily_down(5.0)` cho cả mã lỗi proxy/gateway `403/502/503`.
  - [`core/ingestion.py`](../core/ingestion.py) (`#L267-L335`) & [`lms/backend/seed.py`](../lms/backend/seed.py) (`#L231`, `#L243`, `#L277`, `#L573-L598`): Bảo toàn thụt lề khối mã font `Consolas` và lọc hậu kỳ nhiễu Glyph-ID `"6DL" -> "Sai"` khi bóc tách PDF SGK; viết lại toàn bộ 3 đoạn mã `seed.py` có dùng List Comprehension vượt cấp về vòng lặp `for` + `append()` chuẩn SGK lớp 10.
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2`: **Mục 2.2 (Dòng 104: tái lập cấu hình)**, **Mục 3.2.1 (Dòng 130: cổng kiểm soát bắt buộc từ rubric 9 tiêu chí)**, **Mục 5.2.2 (Dòng 191: "ba tiêu chí đầu (đáp án chính xác, bám sát nguồn, tính đơn trị) là cổng bắt buộc")**.
  - `Checklist`: **Phần 0 #8, #9, #10, #14**, **Mã B1.1, B6.1, B6.2, B6.3, B6.4, B8.6**.
- **Luận chứng Học thuật & Pháp quy:**
  - Sinh dữ liệu suy luận bằng kiến trúc Neuro-Symbolic, Sinh câu hỏi giáo dục tự động (AQG) & Định tuyến phân tầng LLM (*LLM Cascading*): **Kurdi et al. (2020)**, *IJAIED* (`DOI: 10.1007/s40593-019-00186-y`); **Ling & Afzaal (2024)**, *CAEAI* (`DOI: 10.1016/j.caeai.2024.100252`); **Li, Z. et al. (2024)**, NeurIPS 37 (`arXiv:2412.04857`); **Chen, Zaharia & Zou (2024) — FrugalGPT**, *TMLR* (`arXiv:2305.05176`).
  - Vòng lặp tự phản biện – hiệu chỉnh có điều kiện dừng: **Madaan et al. (2023) — Self-Refine**, NeurIPS 36 (`arXiv:2303.17651`).
  - Chuẩn giao thức điều tiết tải HTTP: **RFC 7231 §7.1.3 (`Retry-After`)**; **Điều 20 Nghị định 13/2023/NĐ-CP**; **Thông tư 32/2018/TT-BGDĐT** (giới hạn cú pháp Python lớp 10 không dùng List Comprehension).

---

### Hạng mục III.2: Nâng cấp `core/retriever.py` & Đồ thị `LangGraph` Đạt Chuẩn Agentic RAG Thực thụ (`Query-Rewrite` + `Refusal Node`) & Tách Biến `use_glossary` Cho `RQ3`
- **Tệp, hàm & dòng thay đổi:**
  - [`core/retriever.py`](../core/retriever.py) (`#L76-L135`, `#L269-L283`, `#L482-L678`, `#L788-L793`) & [`core/generator.py`](../core/generator.py) (`#L1863-L1918`):
    1. Bổ sung ngoại lệ `InsufficientEvidenceError(ValueError)` và bộ đếm telemetry `get_retrieval_telemetry()` (`total_calls`, `rewrites_triggered`, `refusals_triggered`).
    2. Xây dựng hàm `agentic_verify_and_rewrite_retrieval()`: kiểm tra từ chối ngay các chủ đề vượt ngoài phạm vi Chủ đề F lớp 10 (OOP `class`, SQL, thư viện ngoài `pandas/numpy`, quy hoạch động/đồ thị...) với mã `INSUFFICIENT_EVIDENCE`; chấm điểm độ phủ bằng chứng `_score_evidence_sufficiency()` và tự động **viết lại truy vấn tối đa 2 vòng (`Agentic Query-Rewrite`)** mở rộng từ khóa chuẩn của bài học & thuật ngữ SGK khi kết quả truy xuất ban đầu nghèo ngữ nghĩa.
    3. Nối trực tiếp tín hiệu `agentic_trace["refused"] == True` vào cạnh điều kiện `_post_retrieve_router` trên đồ thị `StateGraph(AgentState)` (`retrieve -> refuse -> END`), ngắt sớm với **`0` lượt gọi LLM** và trả về `validation_result["refused"] = True`, triệt tiêu hoàn toàn nguy cơ LLM tự bịa câu hỏi khi yêu cầu vượt ngoài chương trình SGK lớp 10.
    4. Bổ sung cờ `use_glossary: bool = True` vào `retrieve_evidence_package()` để bật/tắt độc lập `Grounded Glossary` khi đối sánh thực nghiệm `RQ3`.
- **Tại sao phải thay đổi (Luận cứ học thuật):** Tên đề tài khẳng định *"bằng Agentic RAG"*. Nếu `retriever.py` chỉ truy xuất tuyến tính 1 lần và không có cơ chế tự đánh giá độ đủ bằng chứng, tự viết lại truy vấn hoặc từ chối sinh khi thiếu căn cứ, hội đồng phản biện sẽ bác bỏ tính "Agentic" ở tầng truy xuất (**Checklist Phần 0 #2, B3.6, B3.7, Phần D Câu #2**). Đồng thời, thiếu cờ `use_glossary` khiến không thể tách riêng hiệu quả của bộ thuật ngữ có dẫn nguồn ở `RQ3` (**Checklist B5.3, B8.2**).
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2`: **Tên đề tài (Dòng 9–10)**, **Mục 1 (Dòng 91: Khối 1 Agentic RAG)**, **Bảng 4.1 RQ1 & RQ3 (Dòng 159, 161)**, **Mục 5.2.2 (Dòng 190: tỷ lệ câu hỏi bị loại do thiếu bằng chứng)**.
  - `Checklist`: **Phần 0 #1, #2, #12**, **Mã B3.6, B3.7, B5.2, B5.3, B8.2, Phần D #2 & #9**.
- **Luận chứng Học thuật:** **Lewis et al. (2020)**, NeurIPS 33 (`arXiv:2005.11401`); **Asai et al. (2024) — Self-RAG**, ICLR 2024 Oral (`arXiv:2310.11511`); **Es et al. (2024) — RAGAs**, EACL 2024 (`DOI: 10.18653/v1/2024.eacl-demo.16`); đối chiếu sinh câu hỏi Tin học & tiếng Việt: **Tran et al. (2023)**, *IEEE FIE* (`DOI: 10.1109/FIE58773.2023.10342898`); **Ngo (2024)**, *JSTIC – PTIT*; **Le, Pham et al. (2025) / Pham, Le et al. (2024) — ViQAG** (`DOI: 10.1007/978-3-031-80943-9_82`; `DOI: 10.1145/3675781`); **Dang et al. (2026)**, *CAEAI* (`DOI: 10.1016/j.caeai.2026.100578`).

---

### Hạng mục III.3: Đồng bộ 3 Preset Ma trận Pháp quy, Bổ sung Thẩm định Giáo viên HITL (`Approve / Revise Δ / Reject Taxonomy`) & Đóng gói Docker
- **Tệp, hàm & dòng thay đổi:**
  - [`lms/backend/core_adapter.py`](../lms/backend/core_adapter.py) (`#L104-L176`, `#L179-L241`): Đọc trực tiếp 3 Preset pháp quy 10,0 điểm từ `data/ma_tran_de.json` (`45p` 19 câu theo CV 7991; `15p` 8 câu theo TT 22/2021; `tn_thpt` 28 câu theo QĐ 764) và bọc khóa `reentrant_vram_guard()` liên tiến trình.
  - [`lms/backend/models.py`](../lms/backend/models.py) (`#L116-L122`), [`lms/backend/database.py`](../lms/backend/database.py) (`#L42-L84`), [`lms/backend/routers/exam_router.py`](../lms/backend/routers/exam_router.py) (`#L46-L99`, `#L334-L398`, `#L515-L647`) & [`lms/templates/teacher_studio.html`](../lms/templates/teacher_studio.html) (`#L73-L80`, `#L214-L266`, `#L517-L625`):
    1. Bổ sung đầy đủ 3 thao tác thẩm định chuyên gia **Human-in-the-Loop (HITL)**: **Duyệt (`APPROVE` -> `DA_DUYET`)**, **Sửa nhanh (`REVISE` -> tự động chụp bản nháp AI gốc và tính khoảng cách chỉnh sửa `Levenshtein edit_distance`)**, và **Từ chối (`REJECT` -> bắt buộc gắn 1 trong 5 nhãn `Taxonomy of Errors`: `HALLUCINATION_SGK`, `PYTHON_SYNTAX_OR_LOGIC`, `WEAK_DISTRACTOR`, `COGNITIVE_MATRIX_MISMATCH`, `TERMINOLOGY_ERROR`)**.
    2. Đo tự động thời gian giáo viên thẩm định từng câu hỏi (`review_dwell_sec`) và tổng hợp qua endpoint `GET /api/exams/hitl-analytics`.
  - [`Dockerfile`](../Dockerfile), [`docker-compose.yml`](../docker-compose.yml) & [`.dockerignore`](../.dockerignore) (tệp mới ở gốc dự án): Đóng gói hoàn chỉnh dịch vụ `tinhoc10-lms` (Python 3.11-slim, non-root user `appuser`, healthcheck `/api/health`) kết nối dịch vụ `ollama` kèm persistent volumes.
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2`: **Mục 2.1 (Dòng 98: cấu trúc đề 2025)**, **Mục 2.2 (Dòng 104: đánh đổi độ chính xác – chi phí – mức can thiệp giáo viên)**, **Mục 5.2.2 (Dòng 191: tỷ lệ Approve/Revise/Reject)**, **Mục 5.2.3 (Dòng 198: phân loại lỗi)**, **Mục 7.2 (Dòng 250–251: bảng phân loại lỗi taxonomy, cấu hình Docker Compose)**.
  - `Checklist`: **Phần 0 #7, #11**, **Mã B1.3, B2.7, B6.8, B6.9, B12.4, B13 #2 & #6, B15.4, B15.5**.
- **Luận chứng Học thuật & Pháp quy:**
  - Vai trò kiểm soát sư phạm của giáo viên trong AI giáo dục: **Williamson & Eynon (2020)** (`DOI: 10.1080/17439884.2020.1798995`).
  - Độ đo khoảng cách chỉnh sửa văn bản: **Levenshtein (1966)**, *Soviet Physics Doklady*, 10(8), 707–710.
  - Pháp quy khảo thí Bộ GD&ĐT: **Thông tư 22/2021/TT-BGDĐT**, **Quyết định 764/QĐ-BGDĐT**, **Công văn 7991/BGDĐT-GDTrH**.

---

## 5. Nhóm IV — Chuẩn hóa Phương pháp luận Thực nghiệm, External Oracle & Kiểm định Thống kê

### Hạng mục IV.1: Sửa Lỗi Tự Chấm Đồng nhất thức (`dap_an == dap_an`), Bổ sung Cấu hình Tách biến `RQ3` (`Config_3B_Agentic_NoGlossary`) & Kiểm định Thống kê Bắt cặp
- **Tệp, hàm & dòng thay đổi:**
  - [`experiments/run_ablation.py`](../experiments/run_ablation.py) (`#L86-L93`, `#L194-L265`, `#L315-L1155`, `#L1258-L1330`):
    1. Cố định `seed=42` trong `call_ollama_json()` cho các cấu hình thực nghiệm nhằm đảm bảo tính tái lập khoa học.
    2. Bổ sung cấu hình thứ 6 **`Config_3B_Agentic_NoGlossary`** gọi `retrieve_evidence_package(..., use_glossary=False)` cho prompt sinh và vòng tự sửa lỗi (nhưng chấm đầu ra trên bộ chân lý `eval_ev` đầy đủ), qua đó cô lập thuần khiết từng biến độc lập một theo đúng thiết kế Ablation chuẩn quốc tế:
       - `RQ1` (RAG & Khóa bài học): `Config_1_LLM_Only` vs `Config_2_Naive_RAG` vs `Config_3_RAG_Glossary`.
       - `RQ2` (Vòng tự phản biện `Critique <= 2`): `Config_3_RAG_Glossary` vs `Config_4_Full_Agentic_RAG`.
       - `RQ3` (Từ điển thuật ngữ có dẫn nguồn `use_glossary=False` vs `True`): `Config_3B_Agentic_NoGlossary` vs `Config_4_Full_Agentic_RAG`.
       - `Neuro-Symbolic`: `Config_4_Full_Agentic_RAG` vs `Config_5_NeuroSymbolic_v3`.
    3. Viết lại hoàn toàn `_evaluate_independent_external_oracle()`: loại bỏ lỗi truyền chính `canonical.secret.dap_an` vào `grader.grade_submission(canonical, canonical.secret.dap_an)` (vốn luôn trả về `True` do so sánh đồng nhất thức `A == A`). Oracle mới trích xuất độc lập mã Python từ thân câu hỏi / `code_mau`, kiểm tra qua `SecurityASTGate` và thực thi thật trong `SubprocessSandbox` 4 lớp để đối chiếu `stdout` / biểu thức chân lý thực tế với đáp án khai báo (bắt chính xác lỗi câu `T01 Config_4` `7 % 2 == 0 -> 'Chan'` trả về `False`!), đồng thời kiểm thử loại trừ lời giải giả `x = 1` đối với `ESSAY_CODE`.
    4. Cài đặt đầy đủ bộ kiểm định thống kê phi tham số cho thiết kế đo lặp bắt cặp bằng thuần thư viện chuẩn `math`: **`cochrans_q_test()`**, **`mcnemar_exact_test()`** (nhị phân), **`friedman_chisquare_test()`** (kèm hệ số hiệu ứng **Kendall's $W$**), **`wilcoxon_signed_rank_test()`** (tổ hợp chính xác $2^n$ cho $n \le 18$, kèm kích thước hiệu ứng $r = |Z|/\sqrt{N}$), và hiệu chỉnh đa so sánh **`holm_bonferroni_adjust()`** cho cả bảng đối sánh với cấu hình đích (`pairwise_vs_target`) lẫn bảng kiểm định từng cặp giả thuyết nghiên cứu (`rq_hypothesis_pairs`), xuất trực tiếp ra Sheet 4 `Kiem_Dinh_Thong_Ke` của `ablation_results.xlsx`.
  - [`README.md`](../README.md) (`#L96-L139`): Đính chính minh bạch cỡ mẫu `N = 12` tác vụ chuẩn và kiến trúc 6 cấu hình tách biến `RQ3` ở Bảng 1 tách biệt với quy mô ghép trọn đề `18–19 câu` ở Bảng 2, đồng thời cập nhật nhãn `C1..C3` và cầu nối FastAPI Socratic.
- **Tại sao phải thay đổi (Luận cứ phương pháp luận):**
  1. Nếu `External Oracle` tự so sánh đáp án AI sinh ra với chính đáp án AI sinh ra (`dap_an == dap_an`), chỉ số `Answer Accuracy` bị thổi phồng giả tạo và mất tính khách quan độc lập (**Checklist B10.4, Phần D #5 & #8**).
  2. Trên cùng một tập $N$ tác vụ đầu vào chạy qua $k$ cấu hình (thiết kế đo lặp bắt cặp *paired repeated-measures*), biến kết quả Đạt/Không đạt là biến nhị phân và điểm Rubric trên cỡ mẫu $N=12..24$ không thỏa phân phối chuẩn; do đó bắt buộc dùng **Cochran's Q + Exact McNemar** cho biến nhị phân và **Friedman + Wilcoxon Signed-Rank** kèm hiệu chỉnh **Holm-Bonferroni** thay vì ANOVA độc lập (**Checklist B12.1, B12.2, B12.3, Phần D #12**).
- **Căn cứ Đề cương & Checklist:**
  - `Mau 2`: **Bảng 4.1 (Dòng 159: kiểm định Wilcoxon)**, **Mục 5.2.3 (Dòng 195–198: thống kê mô tả Mean, SD, tỷ lệ % và kiểm định suy luận p < 0,05)**.
  - `Checklist`: **Mã B8.4, B8.6, B10.4, B12.1, B12.2, B12.3, Phần D #5, #11, #12**.
- **Luận chứng Học thuật Kinh điển & Hiện đại:**
  - Thiên lệch tự ưu ái (*Self-Enhancement Bias*) trong đánh giá `LLM-as-a-Judge` & sự cần thiết của `External Execution Oracle` độc lập: **Zheng et al. (2023)**, NeurIPS 36 (`arXiv:2306.05685`); **Li, H. et al. (2024)** (`arXiv:2412.05579`).
  - **Cochran (1950)**, *Biometrika*, 37(3/4), 256–266 (`DOI: 10.1093/biomet/37.3-4.256`).
  - **McNemar (1947)**, *Psychometrika*, 12(2), 153–157 (`DOI: 10.1007/BF02295996`).
  - **Friedman (1937)**, *JASA*, 32(200), 675–701 (`DOI: 10.1080/01621459.1937.10503522`).
  - **Wilcoxon (1945)**, *Biometrics Bulletin*, 1(6), 80–83 (`DOI: 10.2307/3001968`).
  - **Holm (1979)**, *Scandinavian Journal of Statistics*, 6(2), 65–70 (`JSTOR: 4615733`).

---

## 6. Bảng Đối chiếu Tổng hợp với Đề cương Mẫu 2 (2026) & Checklist 15 Cam kết Cốt lõi

| # (Phần 0 Checklist) | Cam kết cốt lõi trong Đề cương Mẫu 2 | Trạng thái sau khắc phục | Vị trí mã nguồn / Bằng chứng kiểm chứng |
| :---: | :--- | :---: | :--- |
| **1** | Truy xuất tài liệu RAG trước khi sinh câu hỏi | **Đạt 100%** | `core/retriever.py:retrieve_evidence_package()` |
| **2** | RAG có tính **Agentic** thật (tự kiểm bằng chứng, viết lại truy vấn $\le 2$ vòng, từ chối khi ngoài phạm vi/thiếu căn cứ) | **Đạt 100%** | `core/retriever.py:agentic_verify_and_rewrite_retrieval()`, `InsufficientEvidenceError` |
| **3** | Mô hình ngôn ngữ chạy cục bộ (`Ollama llama3.2_tinhoc10`) mặc định 100% offline | **Đạt 100%** | `core/generator.py:normalize_llm_config()`, `call_ollama_json()` |
| **4** | AI Agent điều phối nhiều bước qua đồ thị trạng thái `LangGraph` | **Đạt 100%** | `core/generator.py:StateGraph(AgentState)` (`retrieve -> generate -> validate -> router`) |
| **5** | Sinh câu hỏi trắc nghiệm 4 lựa chọn – 1 đáp án đúng (và mở rộng đủ 4 dạng chuẩn 2025–2026) kèm giải thích | **Đạt 100%** | `core/symbolic_engine.py` (157 Blueprints), `core/generator.py` |
| **6** | Mỗi câu hỏi đều gắn trích dẫn bằng chứng nguyên văn từ SGK (đã lọc sạch nhiễu Glyph-ID `"6DL"`) | **Đạt 100%** | `core/generator.py:_ground_sgk_citation_fast()`, `core/retriever.py:_clean_sgk_glyph_artifacts()` |
| **7** | Sinh trọn bộ đề bám sát 3 Preset ma trận pháp quy (`CV 7991`, `TT 22`, `QĐ 764`) | **Đạt 100%** | `data/ma_tran_de.json`, `lms/backend/core_adapter.py:build_specs_from_preset()` |
| **8** | Kiểm định tầng quy tắc lập trình + thực thi mã Python trong Sandbox cô lập | **Đạt 100%** | `core/validator.py:rule_validate()`, `student_module/sandbox/` (4 lớp, 128MB RAM) |
| **9** | Rubric 9 tiêu chí với đúng **3 cổng bắt buộc** (`C1_DapAn_ChinhXac`, `C2_BamSat_Nguon_SGK`, `C3_TinhDonTri_KhongMoHo`) | **Đạt 100%** | `core/validator.py:_build_rubric_9_criteria()` |
| **10** | Vòng lặp `Critique–Correction` có giới hạn số vòng dừng (`MAX_RETRIES = 2`) | **Đạt 100%** | `core/generator.py:_router()` |
| **11** | Giáo viên phê duyệt **HITL** đủ 3 thao tác (`Approve` / `Revise` đo Levenshtein $\Delta$ / `Reject` gắn 5 nhãn Taxonomy) + đo `dwell_sec` | **Đạt 100%** | `lms/backend/routers/exam_router.py`, `lms/templates/teacher_studio.html` |
| **12** | Bộ thuật ngữ `Grounded Glossary` có dẫn nguồn trang SGK và có cờ `use_glossary` bật/tắt kiểm chứng `RQ3` | **Đạt 100%** | `data/grounded_glossary.json`, `core/retriever.py` (`use_glossary: bool = True`) |
| **13** | Kịch bản Ablation đa cấu hình cố định `seed=42`, có `External Oracle` độc lập & kiểm định `Cochran's Q / McNemar / Friedman / Wilcoxon + Holm-Bonferroni` | **Đạt 100%** | `experiments/run_ablation.py` |
| **14** | Khóa chặt phạm vi Chủ đề F – Python – Tin học 10 – SGK Kết nối tri thức (0 cú pháp vượt cấp trong `seed.py`) | **Đạt 100%** | `lms/backend/seed.py`, `core/validator.py`, `student_module/sandbox/ast_gate.py` |
| **15** | Phân hệ Học sinh tích hợp đồng nhất trên Web FastAPI `lms/`: Gia sư Socratic 3 tầng `S0–S6` (0% lộ đáp án), chấm 36 blueprints, Heatmap `Pelánek Elo`, `SUS/TAM` & xuất SPSS ẩn danh NĐ 13 | **Đạt 100%** | `student_module/api/lms_bridge_router.py`, `lms/templates/student_*.html` |

---

## 7. Hồ sơ Bằng chứng Kiểm thử Tự động (`183/183 PASS`), Chịu tải Song song & Trình duyệt Thực tế (`Port 8000`)

1. **Bộ kiểm thử đơn vị & tích hợp tự động (`unittest discover -s student_module/tests -p "test_*.py"` — `Ran 183 tests in 222.779s — OK`):**
   - **165/165 bài kiểm thử gốc** của `student_module` (AST Gate, SubprocessSandbox 4 lớp, AutoGrader, PoolBuildOracle 36 blueprints, Socratic State Machine `S0–S6`, ThreeLayerLeakFilter, Pelánek Elo & BKT, PrerequisiteDAG, PayloadRedactor, TelemetryStorage WAL đa luồng, 0-VRAM SGKStore): **100% PASS**.
   - **18/18 nhóm kiểm thử tích hợp & đối kháng** trong [`student_module/tests/test_lms_fastapi_bridge.py`](../student_module/tests/test_lms_fastapi_bridge.py) (Migration `lms.db` cũ 0 mất dữ liệu; chặn RCE `match-case __globals__` trên 3 cổng + mở `global` Bài 28; xóa chấm điểm ảo `test_cases=[]` + trần Anti-Gaming `<= 0.20` kể cả 1-test fallback; chấm `36/36` blueprints `ESSAY_CODE` đạt `1.0/1.0` cả cấu trúc `list[dict]` lẫn `dict` `oracle_mode`; Socratic `S0–S6` E2E + `Transfer Task` + `PracticeLog` + lọc `"6DL"` Tầng 3 + bảo toàn khoảng trắng đầu dòng `/sandbox/run`; Heatmap Elo + `SUS/TAM` + xuất 3 bảng CSV SPSS `29/34/43` cột 0% PII; khóa lộ đáp án & `nlc_summary` kể cả khi lượt cuối đang `IN_PROGRESS` + tự động chốt bài quá hạn `finalize_attempt_if_expired` trên toàn bộ endpoint Giáo viên & xuất bảng điểm; cờ `Secure` cookie động + lọc HTML `/login` phía server qua Tunnel + chặn toàn bộ 7 bề mặt Cross-Teacher IDOR + chống chiếm đoạt học sinh qua CSV Import + chống CSV `\n=` Formula Injection + trần upload 10MB; HITL `Approve/Revise/Reject` + `/api/exams/hitl-analytics` + bản in A4 giữ nguyên khối code có `ds[1] = 12`; `seed.py` 0 vượt cấp + 3 Preset pháp quy; vá `validator.py` + chặn `SSRF` đồng bộ & `httpx` redirect hook + mở khóa `Cloud -> Local -> Symbolic Offline Fallback` + `Agentic Refusal Node` 0 gọi LLM; `External Oracle` bắt lỗi `T01` + tách biến `RQ3` `Config_3B_Agentic_NoGlossary` + kiểm định thống kê suy diễn): **100% PASS**.
   - **Kiểm thử sinh trọn đề & xuất `.docx` xuyên 3 chuẩn pháp quy (`test_cross_exam_diversity.py`):** Cả 3 Preset (`CV 7991` 45 phút 19 câu, `TT 22` 15 phút 8 câu, `QĐ 764` TN THPT 28 câu) đều đạt đúng `10,0 điểm`, trùng lặp xuyên đề `< 15%`, `0` prompt leaks và xuất tệp Word `.docx` hợp lệ.
2. **Kiểm thử thực tế trên máy chủ FastAPI (`127.0.0.1:8000`, `cwd = lms/`), Chịu tải `20` Luồng Sandbox Song song & Trình duyệt Google Chrome / Microsoft Edge Headless (Chrome DevTools Protocol — `338` HTTP Requests):**
   - Khởi chạy máy chủ thật `uvicorn backend.main:app --host 127.0.0.1 --port 8000`, bắn đồng thời **`20` yêu cầu chạy mã Python song song** vào `SubprocessSandbox` (`100% HTTP 200 OK`, độ trễ trung vị **`p50 = 710,8 ms`**, **`p95 = 1318,7 ms`**).
   - Điều khiển trình duyệt qua Chrome DevTools Protocol thực thi tuần tự qua `/login` (kiểm chứng cả `Host: 127.0.0.1:8000` lẫn `Host: demo.trycloudflare.com`), `/student` (Heatmap Elo `17 × 6` + khảo sát `SUS/TAM`), `/student/study` (Bài 19 sạch `"6DL"`, Bài 31+MCQ đúng Bài 31, Bài 16 khóa dạng `0` câu, `white-space: pre` bảo toàn thụt lề 4 dấu cách, luồng `S0 -> S1 -> S2 -> S3 -> S4 (Ask Concept) -> S5 -> S6 -> Transfer Task`, tiêu đề Markdown `### Lời giải chuẩn...` Tầng 3 kết xuất chuẩn `<strong>` không lọt vào `<pre class="code-block">`, cập nhật live `practiced_count`), `/student/exam`, `/student/result` (0% JSON thô và 0% `[[CODE_BLOCK]]`), `/teacher` (Dashboard sạch 100% token `[[CODE_BLOCK]]`), `/teacher/studio` (`Approve`, `Revise` ghi nhận `edit_distance`, `Reject` gắn mã Taxonomy + bản xem trước in A4 bảo toàn `ds[1] = 12` trong `<pre class="code-block">`) và `/teacher/grading` (Modal chấm bài sạch 100% `JSON.stringify` và `[[CODE_BLOCK]]`).
   - Kết quả giám sát CDP Runtime/Network (`338` HTTP requests): **`0` `console.error`**, **`0` `Runtime.exceptionThrown`**, **`0` lỗi `HTTP 4xx/5xx`**, máy chủ tắt gọn gàng và thư mục làm việc Git sạch 100%.
3. **Kiểm thử nghiệm thu đầu-cuối độc lập `52` bước bằng `browser` subagent của Antigravity (`BROWSER_HOST_FACTS`) trên `http://127.0.0.1:8000`:**
   - Thực thi trọn vẹn `52` bước thao tác người dùng thực tế qua `browser` subagent trực tiếp trên máy chủ `http://127.0.0.1:8000` bao phủ toàn bộ luồng Học sinh & Giáo viên: `/login` (xác thực hiển thị nút điền nhanh trên loopback & phân quyền đăng nhập), `/student` (bảng tổng quan Heatmap năng lực `Pelánek Elo` `17 × 6`, cảnh báo `<60%` kèm `PrerequisiteDAG` và biểu mẫu khảo sát `SUS/TAM`), `/student/study` (luyện tập Gia sư Socratic 3 tầng `S0 -> S6` có `Attempt-Gating`, hỏi khái niệm SGK, `Transfer Task`, kiểm thử trực tiếp dạng tự luận lập trình `ESSAY_CODE` giữ chuẩn thụt lề 4 dấu cách Python), `/student/result?attempt=1` (đối chiếu trang kết quả bài thi sạch 100% chuỗi JSON thô và kiểm soát chặt trạng thái khóa đáp án theo lượt), `/student/exam` (Phòng thi Focus Exam Mode & chạy thử Sandbox), `/teacher` (Dashboard Giáo viên), `/teacher/studio` (thẩm định HITL đầy đủ 3 thao tác `Approve / Revise / Reject` gắn nhãn Taxonomy lỗi + ghi nhận `Levenshtein edit_distance` và `review_dwell_sec`), cùng `/teacher/grading` (chấm bài tự luận & đối chiếu kết quả Sandbox).
   - Xác thực độc lập bởi `BROWSER_HOST_FACTS`: **`0` ConsoleErrors**, **`0` lỗi HTTP `5xx/4xx`** trên toàn bộ `52` bước điều hướng và tương tác API.

---

## 8. Danh mục Tài liệu Tham khảo Học thuật, Tiêu chuẩn Kỹ thuật & Văn bản Pháp quy

### A. Công trình Khoa học Quốc tế & Trong nước (Đã xác minh 100% qua Crossref / arXiv / ACL / NeurIPS / ICLR / PNAS / ACM / IEEE / Elsevier)
1. **Asai, A., Wu, Z., Wang, Y., Sil, A., & Hajishirzi, H. (2024).** Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection. *Proceedings of ICLR 2024 (Oral)*. `https://arxiv.org/abs/2310.11511`
2. **Bastani, H., Bastani, O., Sungu, A., Ge, H., Kabakcı, Ö., & Mariman, R. (2025).** Generative AI without guardrails can harm learning: Evidence from high school mathematics. *Proceedings of the National Academy of Sciences (PNAS)*, 122(26), e2422633122. `https://doi.org/10.1073/pnas.2422633122`
3. **Brooke, J. (1996).** SUS: A 'Quick and Dirty' Usability Scale. In *Usability Evaluation in Industry* (pp. 189–194). Taylor & Francis. ISBN: `9780748404605`.
4. **Chen, L., Zaharia, M., & Zou, J. (2024).** FrugalGPT: How to Use Large Language Models While Reducing Cost and Improving Performance. *Transactions on Machine Learning Research (TMLR)*. `https://arxiv.org/abs/2305.05176`
5. **Cochran, W. G. (1950).** The Comparison of Percentages in Matched Samples. *Biometrika*, 37(3/4), 256–266. `https://doi.org/10.1093/biomet/37.3-4.256`
6. **Corbett, A. T., & Anderson, J. R. (1994/1995).** Knowledge Tracing: Modeling the Acquisition of Procedural Knowledge. *User Modeling and User-Adapted Interaction*, 4(4), 253–278. `https://doi.org/10.1007/BF01099821`
7. **Dang, Q.-P., Tran-Truong, P. T., Vu, D.-L., Nguyen, S. T. L., Vo, T. N. Q., & Quan, T. T. (2026).** Enhancing large language model performance for automatic zero-shot multiple-choice question answering via single-token logit prompting. *Computers and Education: Artificial Intelligence*, Vol. 10, Article 100578. Elsevier. `https://doi.org/10.1016/j.caeai.2026.100578`
8. **Davis, F. D. (1989).** Perceived Usefulness, Perceived Ease of Use, and User Acceptance of Information Technology. *MIS Quarterly*, 13(3), 319–340. `https://doi.org/10.2307/249008`
9. **Es, S., James, J., Espinosa-Anke, L., & Schockaert, S. (2024).** RAGAs: Automated Evaluation of Retrieval Augmented Generation. *Proceedings of EACL 2024: System Demonstrations*, 150–158. `https://doi.org/10.18653/v1/2024.eacl-demo.16`
10. **Friedman, M. (1937).** The Use of Ranks to Avoid the Assumption of Normality Implicit in the Analysis of Variance. *Journal of the American Statistical Association*, 32(200), 675–701. `https://doi.org/10.1080/01621459.1937.10503522`
11. **Holm, S. (1979).** A Simple Sequentially Rejective Multiple Test Procedure. *Scandinavian Journal of Statistics*, 6(2), 65–70. `https://www.jstor.org/stable/4615733`
12. **Kazemitabaar, M., Ye, R., Wang, X., Henley, A. Z., Denny, P., Craig, M., & Grossman, T. (2024).** CodeAid: Evaluating a Classroom Deployment of an LLM-based Programming Assistant that Balances Student and Educator Needs. *Proceedings of ACM CHI 2024*, Article 650, 1–20. `https://doi.org/10.1145/3613904.3642773` (`https://arxiv.org/abs/2401.11314`)
13. **Kurdi, G., Leo, J., Parsia, B., Sattler, U., & Al-Emari, S. (2020).** A Systematic Review of Automatic Question Generation for Educational Purposes. *International Journal of Artificial Intelligence in Education*, 30(1), 121–204. `https://doi.org/10.1007/s40593-019-00186-y`
14. **Le, H.-L., Pham, Q.-H., Nguyen, T. H., Vu, H.-T., Nguyen, M.-T., & Phan, X.-H. (2025).** ViQAG: A System for Vietnamese Questions and Answers Generation. In *Lecture Notes in Networks and Systems* (Vol. 1205, pp. 768–783, Springer). `https://doi.org/10.1007/978-3-031-80943-9_82` — cùng **Pham, Q.-H., Le, H.-L., Dang, N. M., Tran, K. T., Tran-Tien, M., Dang, V.-H., Vu, H.-T., Nguyen, M.-T., & Phan, X.-H. (2024).** Towards Vietnamese Question and Answer Generation: An Empirical Study. *ACM TALLIP*, 23(9), Article 132, 1–28. `https://doi.org/10.1145/3675781`
15. **Levenshtein, V. I. (1966).** Binary Codes Capable of Correcting Deletions, Insertions, and Reversals. *Soviet Physics Doklady*, 10(8), 707–710.
16. **Lewis, P., Perez, E., Piktus, A., Petroni, F., Karpukhin, V., Goyal, N., Küttler, H., Lewis, M., Yih, W.-t., Rocktäschel, T., Riedel, S., & Kiela, D. (2020).** Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks. *Advances in Neural Information Processing Systems 33 (NeurIPS 2020)*, 9459–9474. `https://arxiv.org/abs/2005.11401`
17. **Li, H., Dong, Q., Chen, J., Su, H., Zhou, Y., Ai, Q., Ye, Z., & Liu, Y. (2024).** LLMs-as-Judges: A Comprehensive Survey on LLM-based Evaluation Methods. `https://arxiv.org/abs/2412.05579`
18. **Li, Z., Zhou, Z., Yao, Y., Li, Y.-F., Cao, C., Yang, F., Zhang, X., & Ma, X. (2024).** Neuro-Symbolic Data Generation for Math Reasoning. *Advances in Neural Information Processing Systems 37 (NeurIPS 2024)*. `https://arxiv.org/abs/2412.04857`
19. **Ling, J., & Afzaal, M. (2024).** Automatic Question-Answer Pairs Generation Using Pre-Trained Large Language Models in Higher Education. *Computers and Education: Artificial Intelligence*, 6, 100252. `https://doi.org/10.1016/j.caeai.2024.100252`
20. **Madaan, A., Tandon, N., Gupta, P., Hallinan, S., Gao, L., Wiegreffe, S., Alon, U., Dziri, N., Prabhumoye, S., Yang, Y., Gupta, S., Majumder, B. P., Hermann, K., Welleck, S., Yazdanbakhsh, A., & Clark, P. (2023).** Self-Refine: Iterative Refinement with Self-Feedback. *Advances in Neural Information Processing Systems 36 (NeurIPS 2023)*. `https://arxiv.org/abs/2303.17651`
21. **McNemar, Q. (1947).** Note on the Sampling Error of the Difference Between Correlated Proportions or Percentages. *Psychometrika*, 12(2), 153–157. `https://doi.org/10.1007/BF02295996`
22. **Ngo, T. D. (2024).** Research on an Automatic Multiple-Choice Questions Generation Method. *JSTIC – PTIT*, 1(4), 96–102. `https://tapchi.ptit.edu.vn/jstic-ptit/index.php/jstic/issue/view/44`
23. **Pelánek, R. (2016).** Applications of the Elo Rating System in Adaptive Educational Systems. *Computers & Education*, 98, 169–179. `https://doi.org/10.1016/j.compedu.2016.03.017`
24. **Sarsa, S., Denny, P., Hellas, A., & Leinonen, J. (2022).** Automatic Generation of Programming Exercises and Code Explanations Using Large Language Models. *Proceedings of ACM ICER 2022*, 27–43. `https://doi.org/10.1145/3501385.3543957`
25. **Tran, A., Angelikas, K., Rama, E., Okechukwu, C., Smith IV, D. H., & MacNeil, S. (2023).** Generating Multiple Choice Questions for Computing Courses Using Large Language Models. *2023 IEEE FIE*, 1–8. `https://doi.org/10.1109/FIE58773.2023.10342898`
26. **Wilcoxon, F. (1945).** Individual Comparisons by Ranking Methods. *Biometrics Bulletin*, 1(6), 80–83. `https://doi.org/10.2307/3001968`
27. **Williamson, B., & Eynon, R. (2020).** Historical Threads, Missing Links, and Future Directions in AI in Education. *Learning, Media and Technology*, 45(3), 223–235. `https://doi.org/10.1080/17439884.2020.1798995`
28. **Wood, D., Bruner, J. S., & Ross, G. (1976).** The Role of Tutoring in Problem Solving. *Journal of Child Psychology and Psychiatry*, 17(2), 89–100. `https://doi.org/10.1111/j.1469-7610.1976.tb00381.x`
29. **Zheng, L., Chiang, W.-L., Sheng, Y., Zhuang, S., Wu, Z., Zhuang, Y., Lin, Z., Li, Z., Li, D., Xing, E. P., Zhang, H., Gonzalez, J. E., & Stoica, I. (2023).** Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena. *Advances in Neural Information Processing Systems 36 (NeurIPS 2023 Datasets & Benchmarks Track)*. `https://arxiv.org/abs/2306.05685`

### B. Chuẩn Công nghiệp Bảo mật & Giao thức Web (OWASP / IETF RFC / W3C)
30. **OWASP Foundation (2021).** *OWASP Top 10:2021* (`A01` Broken Access Control / CWE-639; `A02` Cryptographic Failures; `A03` Injection / CWE-94 & CWE-1236 CSV Formula Injection; `A10` Server-Side Request Forgery / CWE-918).
31. **IETF RFC 6265 (2011).** *HTTP State Management Mechanism* (§4.1.2.5 `Secure` Attribute, §4.1.2.6 `HttpOnly` Attribute).
32. **IETF RFC 1918 (1996) & RFC 6890 (2013).** *Address Allocation for Private Internets & Special-Purpose IP Address Registries* (Loopback, Private-Use, Link-Local / Metadata Filtering).
33. **IETF RFC 7231 (2014).** *Hypertext Transfer Protocol (HTTP/1.1): Semantics and Content* (§7.1.3 `Retry-After`).
34. **W3C (2021).** *CSS Text Module Level 3* (`white-space: pre` & `pre-wrap` specification).

### C. Văn bản Pháp quy Bộ Giáo dục & Đào tạo và Chính phủ Việt Nam
35. **Chính phủ nước CHXHCN Việt Nam (2023).** *Nghị định số 13/2023/NĐ-CP ngày 17/4/2023 về Bảo vệ dữ liệu cá nhân* (**Điều 20: Bảo vệ dữ liệu cá nhân trẻ em**).
36. **Bộ Giáo dục và Đào tạo (2018).** *Thông tư số 32/2018/TT-BGDĐT ngày 26/12/2018 ban hành Chương trình Giáo dục phổ thông môn Tin học* (Chủ đề F Lớp 10 & Khung năng lực Tin học `NLa–NLe`, chỉ báo `CC1–CS3`).
37. **Bộ Giáo dục và Đào tạo (2021).** *Thông tư số 22/2021/TT-BGDĐT ngày 20/7/2021 quy định về đánh giá học sinh trung học cơ sở và học sinh trung học phổ thông*.
38. **Bộ Giáo dục và Đào tạo (2024).** *Quyết định số 764/QĐ-BGDĐT ngày 08/3/2024 quy định về cấu trúc định dạng đề thi Kỳ thi tốt nghiệp trung học phổ thông từ năm 2025*.
39. **Bộ Giáo dục và Đào tạo (2024).** *Công văn số 7991/BGDĐT-GDTrH ngày 17/12/2024 về việc thực hiện kiểm tra, đánh giá đối với cấp trung học cơ sở và trung học phổ thông*.

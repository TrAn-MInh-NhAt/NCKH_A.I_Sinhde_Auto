# Hệ Thống AI Agent Cục Bộ Kết Hợp Kiến Trúc Neuro-Symbolic Hỗ Trợ Sinh, Kiểm Định Đề & Khảo Thí Tin Học 10 – Chủ Đề F

[![Python](https://img.shields.io/badge/Python-3.10%20%7C%203.11-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Ollama Local](https://img.shields.io/badge/Ollama-llama3.2_tinhoc10%20(3B)-000000.svg?logo=ollama&logoColor=white)](https://ollama.ai/)
[![Cloud API](https://img.shields.io/badge/Cloud%20API-OpenAI--Compatible-10A37F.svg)](https://platform.openai.com/)
[![FastAPI LMS](https://img.shields.io/badge/Web%20LMS-FastAPI%20%2B%20SQLAlchemy-009688.svg?logo=fastapi&logoColor=white)](lms/README.md)
[![Streamlit & LangGraph](https://img.shields.io/badge/Research%20UI-Streamlit%20%2B%20LangGraph-FF4B4B.svg?logo=streamlit&logoColor=white)](app_ui.py)
[![Hardware](https://img.shields.io/badge/GPU%20Target-RTX%203050%204GB%20VRAM-76B900.svg?logo=nvidia&logoColor=white)](https://nvidia.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

Hệ thống nghiên cứu khoa học kết hợp **lõi AI sinh và kiểm định đề Neuro-Symbolic Agentic RAG (`core/`)**, **nền tảng học tập & khảo thí trực tuyến `TinHoc10 LMS` (`lms/`)** và **phân hệ gia sư Socratic cá nhân hóa năng lực (`student_module/`)** dành cho môn **Tin học 10 – Chủ đề F (Giải quyết vấn đề với sự trợ giúp của máy tính: Lập trình Python, Bài 16 đến Bài 32, SGK Kết nối tri thức)** theo chuẩn cấu trúc đề mới 2025–2026 (Trắc nghiệm nhiều lựa chọn `MCQ`; Trắc nghiệm Đúng/Sai bậc thang `0,1 – 0,25 – 0,5 – 1,0đ`; Trả lời ngắn `SHORT_ANSWER`; Tự luận lập trình `ESSAY_CODE`).

Hệ thống vận hành **100% cục bộ (offline)** trên phần cứng phổ thông **4GB VRAM (RTX 3050)**, đồng thời hỗ trợ tùy chọn **Cloud API (OpenAI-compatible)** theo phiên và chia sẻ trực tuyến qua **Cloudflare Quick Tunnel** cho học sinh làm bài từ xa.

---

## 👥 Nhóm Nghiên Cứu & Đơn Vị Thực Hiện

- **Đơn vị:** Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng
- **Lớp sinh hoạt:** 23SPT
- **Nhóm sinh viên thực hiện:**
  1. **Trần Minh Nhật** (Trưởng nhóm)
  2. **Phạm Kỳ Hải**
  3. **Nguyễn Hữu Lộc**
- **Giảng viên hướng dẫn:** **TS. Đoàn Duy Bình**
- **Kho mã nguồn chính thức:** [github.com/TrAn-MInh-NhAt/NCKH_A.I_Sinhde_Auto](https://github.com/TrAn-MInh-NhAt/NCKH_A.I_Sinhde_Auto)

---

## 🧠 Kiến Trúc Tổng Thể: Neuro-Symbolic Agentic RAG & Hệ Sinh Thái Khảo Thí

Hệ thống kết hợp sức mạnh suy diễn tất định của tính toán ký hiệu (**Symbolic**), thực thi kiểm chứng trong **Python Sandbox**, và khả năng diễn đạt sư phạm tự nhiên của mô hình ngôn ngữ (**Neural** – cục bộ `llama3.2_tinhoc10` hoặc Cloud API) trong một quy trình khép kín:

```mermaid
flowchart TD
    subgraph Client ["Kênh Truy Cập & Chia Sẻ"]
        LMS_UI["TinHoc10 LMS (lms/)\nFastAPI + Bento UI (Cổng 8000)"]
        ST_UI["Giao diện Nghiên cứu (app_ui.py)\nStreamlit + Dual-Vault"]
        STU_UI["Gia sư Socratic (student_module/)\nLuyện tập & Cá nhân hóa NLc"]
        CFT["Cloudflare Quick Tunnel\nMở local trước, đăng ký & tự copy link sau"]
    end

    subgraph Core ["Lõi AI Neuro-Symbolic Agentic RAG (core/)"]
        SE["Bộ sinh Ký hiệu Tham số hóa\n(157 Blueprints độc nhất · 17 bài học)"]
        MUT["Toán tử Biến dị & Nâng bậc\n(concept_mutator.py · NB → TH → VD)"]
        RET["Truy xuất Ngữ cảnh RAG\n(ChromaDB v2 · Khóa chuẩn SGK)"]
        LLM["Bộ định tuyến LLM\nLocal Ollama 3B / Cloud OpenAI-Compat"]
        SB["Python Sandbox Cô lập\n(AST Gate + subprocess stdout 100%)"]
        VAL["Kiểm định Rubric 9 Tiêu chí (C1–C9)\n3 Cổng bắt buộc + Logic mờ"]
        ASM["Điều phối & Ghép đề (exam_assembler.py)\nLRU 90 chống lặp · Xuất Word .docx / In A4"]
        IMP["Bộ nạp Đề ngoài (exam_importer.py)\nĐọc .docx, .json, .txt, .md"]
    end

    subgraph Data ["Kho Tri Thức & Lưu Trữ"]
        VDB[("ChromaDB v2\nNgữ cảnh SGK sạch")]
        GLO["Từ điển Chuẩn & Ma trận\n(grounded_glossary.json, ma_tran_de.json)"]
        REC["Bộ nhớ Đệm Chống Lặp\n(recent_blueprints.json · 90 ID)"]
        LMS_DB[("SQLite LMS (lms/storage/lms.db)\nLớp học, Đề thi, Bài nộp, Bảng điểm")]
    end

    CFT --> LMS_UI
    LMS_UI -->|Chỉ-đọc + GPU Lock| ASM
    ST_UI --> ASM
    ST_UI --> IMP
    ST_UI --> STU_UI
    LMS_UI --> LMS_DB

    ASM --> SE
    ASM --> MUT
    SE & MUT --> SB
    SE & MUT --> RET
    RET --> VDB & GLO
    SE & MUT & RET --> LLM
    LLM --> VAL
    VAL --> SB
    VAL -->|Đạt Rubric C1–C9| ASM
    VAL -->|Cần hiệu chỉnh| LLM
    ASM --> REC
```

### Các Trụ Cột Kỹ Thuật Chính

1. **Kho 157 Blueprints Tham số hóa (`core/symbolic_engine.py` & `core/symbolic_blueprints_ext.py`):**
   - Sở hữu **157 Blueprint độc nhất** phủ đều **17 bài học** Chủ đề F (Bài 16–32 SGK Kết nối tri thức): **61 MCQ** | **28 Đúng/Sai** | **32 Trả lời ngắn** | **36 Tự luận lập trình Python**.
   - Tự động sinh ngẫu nhiên biến số, miền giá trị biên, xâu kí tự và tình huống thực tiễn (điện bậc thang, lọc nhiệt độ cảm biến, kiểm tra mật khẩu, xử lý danh sách/xâu), loại bỏ dữ liệu tĩnh lặp lại.

2. **3 Chế độ Sinh Đề Linh hoạt (`core/generator.py` & `core/concept_mutator.py`):**
   - **Neuro-Symbolic chuẩn (157 Blueprints):** Tốc độ ổn định, hoàn toàn offline, không tốn quota API.
   - **Lai hạt giống (Seed Mutation):** Dùng Blueprint gốc kết hợp toán tử biến dị để nâng bậc nhận thức (`NB → TH → VD`) và mở rộng bối cảnh.
   - **Sinh động theo lô + Kiểm chứng ngược (`Batch & Reverse Sandbox`):** Sinh trọn gói theo từng phần (~4 request/đề khi dùng Cloud API), chạy ngược `code_mau` và `verify_exprs` trong Sandbox để chốt lại đáp án và giải thích chuẩn xác.

3. **Python Sandbox Cô lập & Khóa cứng Lời giải (`core/sandbox.py`):**
   - Mọi đoạn mã được kiểm tra cú pháp tĩnh bằng `ast.parse()` (whitelist thư viện an toàn, chặn `os`, `sys`, `subprocess`, `open`, `eval`, `exec`) và thực thi cô lập (`timeout=2.0s`).
   - Kết quả xuất chuẩn (`stdout`) làm căn cứ khóa cứng `verified_explanation` và `verified_tf_explanations`, triệt tiêu **100%** lỗi LLM cỡ nhỏ tính nhẩm sai.

4. **Kiểm định Rubric 9 Tiêu chí (`C1–C9`) & Chỉ báo Năng lực (`NLc`):**
   - **3 Cổng bắt buộc (Hard Gates — chuẩn Đề cương Mẫu 2 §5.2.2):** `C1_DapAn_ChinhXac` (kiểm chứng thực thi AST/Sandbox & khớp đáp án), `C2_BamSat_Nguon_SGK` (bám sát nguồn SGK & khóa phạm vi Chủ đề F lớp 10), `C3_TinhDonTri_KhongMoHo` (đơn trị, không trùng lặp/mơ hồ).
   - **6 Tiêu chí chất lượng (`C4–C9`):** Cấu trúc JSON & sạch prompt leak (`C4`), chuẩn mức độ nhận thức `NB/TH/VD` (`C5`), chất lượng phương án nhiễu (`C6`), bối cảnh thực tiễn câu Đúng/Sai tăng dần độ khó `a → b → c → d` (`C7`), chính xác giải thích (`C8`) và gắn mã chỉ báo năng lực Tin học `CC1–CS3` (`C9`).
   - **Tầng Logic mờ (Fuzzy Quality Score):** Chấm chất lượng sư phạm liên tục trên thang $[0,0; 1,0]$.

5. **Nền tảng Web `TinHoc10 LMS` (`lms/`) + Cầu nối Gia sư Socratic (`student_module/api/lms_bridge_router.py`):**
   - **3 phân hệ tích hợp đồng nhất trên cổng `8000`:**
     - **Giáo viên (`TEACHER`, mặc định `TS. Đoàn Duy Bình`):** Studio sinh đề AI chạy nền theo **3 Preset pháp quy** (`45 phút CV 7991`, `15 phút TT 22`, `TN THPT QĐ 764`), **duyệt câu hỏi HITL** (`Duyệt` / `Sửa nhanh` đo khoảng cách Levenshtein & thời gian duyệt `dwell_time` / `Từ chối` gắn nhãn Taxonomy 5 nhóm lỗi), **xem trước bản in A4**, xuất Word `.docx`, giao bài 1-click, quản lý lớp & xuất bảng điểm `.xlsx`/`.csv`.
     - **Học sinh (`STUDENT`):** Dashboard **Heatmap Năng lực 2 chiều Pelánek Elo (`Bài 16–32 × NLc CC1–CS3`)** kèm chẩn đoán cây tiên quyết `PrerequisiteDAG`, gói gợi ý `60/20/20` & khảo sát `SUS/TAM`; Kho tự học tích hợp **Gia sư Socratic 3 tầng (`S0–S6`)** đủ 4 dạng (có `ESSAY_CODE`, `Attempt-Gating`, lọc rò rỉ 3 lớp 0% lộ đáp án & bài tập tương đương `Transfer Task`); Phòng thi **Focus Exam Mode** chấm code 36 blueprints qua `SubprocessSandbox` 4 lớp (`SecurityASTGate` + giới hạn 128MB RAM Win32 Job Object).
     - **Quản trị (`ADMIN`):** Quản lý tài khoản, hàng đợi `generation_jobs`, xuất 3 bảng CSV chuẩn SPSS (`attempts`, `survey`, `merged` giả danh 1 chiều theo Điều 20 NĐ `13/2023/NĐ-CP`), sao lưu `lms.db` và đóng gói sẵn `Dockerfile` + `docker-compose.yml`.
   - **Chia sẻ từ xa thông minh:** Mở web cục bộ `http://127.0.0.1:8000` ngay lập tức, chạy đăng ký **Cloudflare Quick Tunnel** ngầm phía sau rồi **tự động copy link vào Clipboard Windows** (tự động bật cờ `Secure` cookie qua HTTPS và ẩn nút điền nhanh tài khoản `Admin/Teacher` trên tên miền công cộng).

6. **Quản lý Tài nguyên Biên 4GB VRAM:**
   - Khóa tuần tự `threading.Lock()` tránh tranh chấp GPU giữa các luồng và tự động giải phóng mô hình (`keep_alive: 0`) ngay sau khi ghép xong đề trong khối `try...finally:`.

---

## 📈 Kết Quả Thực Nghiệm & Đối Sánh Hiệu Năng

Thực nghiệm đối sánh (Ablation Study) và đo kiểm trên phần cứng phổ thông (**NVIDIA GeForce RTX 3050 4GB VRAM**, Intel Core i5, RAM 16GB):

### Bảng 1: Đối sánh Thực nghiệm Kiến trúc trên Bộ Tác vụ Chuẩn (`N = 12` tác vụ; kịch bản `experiments/run_ablation.py` nâng cấp đủ **6 cấu hình** có `Config_3B_Agentic_NoGlossary` tách biến `use_glossary=False` cho `RQ3` = 72 mẫu, hỗ trợ `--gold-standard-24` = 144 mẫu)

> **Ghi chú phương pháp luận:** Bảng 1 tổng hợp đợt đo đối chứng gốc 5 cấu hình trên cùng bộ `N = 12` tác vụ chuẩn Chủ đề F (`seed=42`); kịch bản `experiments/run_ablation.py` hiện tại đã bổ sung cấu hình thứ 6 `Config_3B_Agentic_NoGlossary` (`use_glossary=False` vs `Config_4_Full_Agentic_RAG` `use_glossary=True` để cô lập độc lập `RQ1 / RQ2 / RQ3`), kiểm định thống kê bắt cặp **Cochran's Q / Exact McNemar** cho biến nhị phân và **Friedman / Wilcoxon Signed-Rank + Holm-Bonferroni** cho biến liên tục (`pairwise_vs_target` & `rq_hypothesis_pairs`), đồng thời chấm độc lập qua **External Oracle (`SubprocessSandbox`)** tách rời khỏi `core/validator.py`.

| Cấu hình thử nghiệm (`N = 12`/cấu hình) | Đạt Tầng 1 (`Rule Pass`) | Đạt Chuẩn Tầng 2 ($\ge 0,75$) | Sandbox Verified | Điểm Logic mờ TB (`Mean`) | Thời gian TB / câu | Mức chiếm dụng VRAM |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Config 1: LLM Thuần (`LLM Only`)** | 50,0% (6/12) | 50,0% (6/12) | 41,7% (5/12) | 0,438 | 7,10s | ~2,6 GB |
| **Config 2: Naive RAG (Không khóa bài)** | 50,0% (6/12) | 50,0% (6/12) | 41,7% (5/12) | 0,446 | 6,54s | ~3,8 GB (VRAM Swap) |
| **Config 3: Strict RAG + Glossary (1 lượt)** | 41,7% (5/12) | 41,7% (5/12) | 75,0% (9/12) | 0,388 | 6,79s | ~3,8 GB (VRAM Swap) |
| **Config 4: Full Agentic RAG (Tự sửa $\le 2$ vòng)** | 66,7% (8/12) | 66,7% (8/12) | 75,0% (9/12) | 0,612 | 19,85s | ~3,8 GB |
| **Config 5: Neuro-Symbolic Agentic RAG (Đề xuất)** | **100,0% (12/12)** | **100,0% (12/12)** | **100,0% (12/12)** | **0,989** | **4,98s** | **< 3,0 GB (FIFO Lock)** |

### Bảng 2: Hiệu năng Ghép Trọn Bộ Đề Kiểm tra Thực tế (`core/exam_assembler.py`, quy mô 18–19 câu / đề – 10,0 Điểm)

| Chỉ số đánh giá | Luồng Thuần LLM Cũ | Luồng Neuro-Symbolic Mới | Mức độ cải thiện |
| :--- | :---: | :---: | :---: |
| **Thời gian tiền truy xuất (Pha 1)** | 29,74s – 78,96s | **0,15s – 0,71s** | Nhanh hơn **~40× – 100×** |
| **Tổng thời gian hoàn thiện đề 18 câu** | 569,12s (~9,5 phút) | **89,64s – 134,54s (~1,5 – 2,2 phút)** | Rút ngắn **~5× – 6×** |
| **Tỷ lệ đạt chuẩn kiểm định lượt đầu** | 61,1% (11/18 câu) | **100,0% (18/18 câu)** | Tuyệt đối hóa chất lượng |
| **Số vòng bù vét (Backfill)** | 2 – 3 vòng lặp | **0 vòng (Hoàn tất ngay lượt 1)** | Tiết kiệm 100% token thừa |
| **Điểm chất lượng Logic mờ trung bình** | 0,958 / 1,0 | **0,989 / 1,0** | Tăng độ sắc nét sư phạm |

---

## 📂 Cấu Trúc Thư Mục Dự Án

```text
NCKH_A.I_Sinhde_Auto/
├── Start_TinHoc10_LMS.bat            # Khởi chạy 1-click nền tảng Web LMS (Mở local trước + Cloudflare sau)
├── Start_Share_Web.bat               # Khởi chạy 1-click giao diện Streamlit kèm Cloudflare Tunnel
├── app_ui.py                         # Giao diện Web nghiên cứu Streamlit (Giáo viên & Tab Học sinh nhúng)
├── launch_public.py                  # Trình mở Cloudflare Tunnel & copy link cho giao diện Streamlit
├── Modelfile                         # Cấu hình khởi tạo mô hình cục bộ Ollama (llama3.2_tinhoc10)
├── requirements.txt                  # Thư viện Python cho lõi AI & giao diện Streamlit
├── .env.example                      # Mẫu biến môi trường (Ollama / Cloud API OpenAI-compatible)
├── CHANGELOG.md                      # Nhật ký thay đổi và phát hành các phiên bản
├── LICENSE                           # Giấy phép mã nguồn mở MIT
├── README.md                         # Tài liệu tổng quan & hướng dẫn vận hành chuẩn NCKH
│
├── core/                             # Lõi xử lý Neuro-Symbolic, Agentic RAG & Kiểm định
│   ├── symbolic_engine.py            # Động cơ ký hiệu gốc, bộ lọc mức độ NB/TH/VD & khung đề
│   ├── symbolic_blueprints_ext.py    # Kho mở rộng đạt tổng 157 Blueprints độc nhất (Bài 16–32)
│   ├── concept_mutator.py            # Danh mục khái niệm, toán tử nâng bậc & lịch sử biến dị
│   ├── generator.py                  # Bộ định tuyến Local/Cloud, sinh theo lô Batch & chuẩn hóa JSON
│   ├── validator.py                  # Kiểm định Rubric 9 tiêu chí (C1–C9), lọc prompt leak & Reverse Sandbox
│   ├── retriever.py                  # Truy xuất ngữ cảnh SGK từ ChromaDB v2 & từ điển thuật ngữ
│   ├── sandbox.py                    # Môi trường thực thi Python cô lập AST Gate + subprocess
│   ├── exam_assembler.py             # Ghép đề, chống lặp LRU 90, xáo trộn câu, giải phóng VRAM & xuất .docx
│   ├── exam_importer.py              # Bộ bóc tách & nạp đề kiểm tra mẫu (.docx, .json, .txt, .md)
│   ├── ingestion.py                  # Trích xuất văn bản SGK và lập chỉ mục Vector DB
│   ├── drive_form_sync.py            # Đồng bộ chọn lọc cấu trúc đề từ Google Drive
│   └── ocr_onthi.py                  # Hỗ trợ trích xuất văn bản từ đề thi ảnh/PDF
│
├── lms/                              # Nền tảng Web Học tập & Khảo thí TinHoc10 LMS (FastAPI)
│   ├── backend/
│   │   ├── main.py                   # Điểm khởi chạy FastAPI, lifespan & tự động bật Tunnel nền
│   │   ├── config.py                 # Cấu hình DB, SECRET_KEY, CORE_AI_DIR & storage
│   │   ├── models.py                 # 10 bảng SQLAlchemy (Users, Classes, Exams, Assignments, Attempts...)
│   │   ├── auth.py                   # Băm mật khẩu scrypt & session cookie HttpOnly (SameSite=Lax)
│   │   ├── core_adapter.py           # Lớp bọc chỉ-đọc tới core/ kèm threading.Lock() bảo vệ GPU
│   │   ├── job_queue.py              # Hàng đợi sinh đề nền & bảo toàn vị trí khối code xen kẽ
│   │   ├── preview_a4.py             # Kết xuất bản xem trước A4 trắng đen chuẩn gốc (kèm đáp án & NLc)
│   │   ├── code_grader.py            # Chấm code Python của học sinh qua AST whitelist + subprocess
│   │   ├── scoring.py                # Chấm MCQ, Đúng/Sai bậc thang 2025–2026 & Trả lời ngắn
│   │   ├── tunnel_manager.py         # Quản lý Cloudflare Tunnel & tự động copy link vào Clipboard
│   │   ├── seed.py                   # Dữ liệu khởi tạo (TS. Đoàn Duy Bình, lớp 10A1, 17 bài học, đề mẫu)
│   │   └── routers/                  # auth, exam, teacher, student, study, admin, tunnel
│   ├── static/                       # Giao diện Neo-Brutalist Bento (theme.css, layout.css, assign_modal.js...)
│   ├── templates/                    # 11 trang HTML5 theo 3 vai trò + trang in A4
│   ├── storage/                      # CSDL SQLite (lms.db), tệp .docx/.xlsx xuất ra & uploads
│   ├── scripts/                      # launch_lms.py & start_lms.bat
│   ├── requirements.txt              # Thư viện riêng cho FastAPI LMS
│   └── README.md                     # Hướng dẫn chi tiết riêng cho phân hệ LMS
│
├── student_module/                   # Phân hệ Học sinh Gia sư Socratic 3 Tầng & Cá nhân hóa NLc
│   ├── app_student.py                # Điểm chạy độc lập trên Streamlit
│   ├── adaptive/                     # Động cơ làm chủ kiến thức & gợi ý luyện tập (Bài 16–32 × NLc)
│   ├── tutoring/                     # Máy trạng thái S0–S6 & bộ lọc chống rò rỉ đáp án 3 lớp
│   ├── sandbox/                      # Cổng kiểm tra AST & chấm tự động
│   ├── experiments/                  # Kịch bản đánh giá Exp 1–5 & xuất CSV chuẩn SPSS
│   ├── tests/                        # Bộ kiểm thử đơn vị (unittest)
│   └── README.md                     # Tài liệu triển khai phân hệ học sinh
│
├── data/                             # Kho tri thức nền tảng & dữ liệu ngân hàng câu hỏi
│   ├── chroma_db_v2/                 # Vector Database ChromaDB chứa tri thức SGK Tin học 10 – KNTT
│   ├── sample_exams/                 # Thư mục thả đề kiểm tra mẫu để nạp bổ sung
│   ├── grounded_glossary.json        # Từ điển thuật ngữ lập trình Python chuẩn hóa
│   ├── ma_tran_de.json               # Ma trận khung đề thi & bảng ánh xạ chỉ báo năng lực NLc
│   ├── exam_templates.json           # Khuôn mẫu trình bày câu hỏi chuẩn
│   └── recent_blueprints.json        # Bộ nhớ đệm 90 blueprint gần nhất chống lặp xuyên 5 đề
│
├── experiments/                      # Kịch bản và kết quả thực nghiệm đối sánh (Ablation & Audit)
│   ├── run_ablation.py               # Đối sánh tự động 4 cấu hình hệ thống
│   ├── auto_exam_audit.py            # Kiểm toán độc lập chất lượng đề thi
│   ├── logger.py                     # Trình ghi vết thông số hệ thống ra CSV
│   ├── ablation_results.xlsx         # Bảng số liệu tổng hợp thực nghiệm
│   ├── ablation_charts.png           # Biểu đồ trực quan hóa kết quả đối sánh
│   └── system_logs.csv               # Nhật ký thực nghiệm
│
├── docs/                             # Báo cáo học thuật & sơ đồ kiến trúc hệ thống
│   ├── bao_cao_ky_thuat_IMRAD.md     # Báo cáo kỹ thuật theo chuẩn IMRAD
│   ├── bao_cao_khac_phuc_loi.md      # Nhật ký khắc phục các lỗi kỹ thuật
│   └── system_diagrams.md            # Bộ 6 sơ đồ kiến trúc Mermaid tiếng Việt
│
└── tools/                            # Công cụ hỗ trợ (cloudflared.exe, kịch bản tạo báo cáo Word)
```

---

## 🚀 Hướng Dẫn Cài Đặt & Khởi Chạy

### 1. Yêu cầu hệ thống
- **Hệ điều hành:** Windows 10/11 (64-bit), macOS hoặc Linux.
- **Python:** Phiên bản `3.10` hoặc `3.11+`.
- **Phần cứng:** GPU NVIDIA hỗ trợ CUDA với tối thiểu **4GB VRAM** (đã kiểm thử ổn định trên RTX 3050). Nếu dùng chế độ **Cloud API (OpenAI-compatible)** trong Studio, máy không cần GPU mạnh.
- **Ollama:** Cài đặt dịch vụ Ollama cục bộ tại [ollama.ai](https://ollama.ai/).

### 2. Thiết lập môi trường & Thư viện

```powershell
# 1. Di chuyển vào thư mục dự án
cd D:\AI_Agent_NCKH

# 2. Tạo và kích hoạt môi trường ảo
python -m venv venv
.\venv\Scripts\activate
# (Trên Linux/macOS: source venv/bin/activate)

# 3. Cài đặt thư viện lõi AI & thư viện cho Web LMS
pip install -r requirements.txt
pip install -r lms\requirements.txt
```

*(Tùy chọn)* Nếu muốn cấu hình sẵn biến môi trường cho Cloud API, sao chép tệp mẫu:

```powershell
Copy-Item .env.example .env
```

### 3. Khởi tạo mô hình ngôn ngữ cục bộ (Ollama)

```bash
# Tải mô hình nền tảng và mô hình nhúng vector
ollama pull llama3.2:3b
ollama pull nomic-embed-text:latest

# Khởi tạo mô hình chuyên môn hóa Tin học 10 từ Modelfile
ollama create llama3.2_tinhoc10 -f Modelfile
```

### 4. Khởi chạy hệ thống

#### Lựa chọn A – Nền tảng Web `TinHoc10 LMS` đầy đủ (Khuyên dùng)
Nhấp đúp tệp **`Start_TinHoc10_LMS.bat`** ngay tại thư mục gốc (hoặc chạy trong PowerShell):

```powershell
cd D:\AI_Agent_NCKH
.\Start_TinHoc10_LMS.bat
```

- Trình duyệt mở ngay lập tức địa chỉ cục bộ **`http://127.0.0.1:8000`** mà không phải chờ đợi.
- Tiến trình **Cloudflare Quick Tunnel** tự động đăng ký đường dẫn công khai ở chế độ nền sau vài giây, hiển thị ngay trên thanh trạng thái giao diện Giáo viên và **tự động copy vào Clipboard Windows** (chỉ cần nhấn `Ctrl + V` để gửi cho học sinh vào làm bài).

**Tài khoản Demo Local khởi tạo sẵn trong `lms/`:**

| Vai trò | Email | Mật khẩu mặc định | Ghi chú |
| :--- | :--- | :--- | :--- |
| **Giáo viên (`TEACHER`)** | `gv.tinhoc@tinhoc10.edu.vn` | `Teacher@123` | **TS. Đoàn Duy Bình** – Phụ trách lớp `10A1` (mã lớp `TIN10A1`) |
| **Học sinh (`STUDENT`)** | `hs01@tinhoc10.edu.vn` .. `hs08@tinhoc10.edu.vn` | `Student@123` | `hs01`–`hs06` có sẵn bài nộp mẫu; HS mới có thể tự đăng ký với mã lớp `TIN10A1` |
| **Quản trị (`ADMIN`)** | `admin@tinhoc10.edu.vn` | `Admin@123` | Quản lý tài khoản, hàng đợi AI và sao lưu `lms.db` |

> **Lưu ý bảo mật:** Vui lòng đổi các mật khẩu mặc định và thiết lập `SECRET_KEY` riêng trong `lms/.env` trước khi triển khai công khai lâu dài.

#### Lựa chọn B – Giao diện Nghiên cứu Streamlit (`app_ui.py`)

```powershell
# Chạy cục bộ tại http://localhost:8501
streamlit run app_ui.py

# Hoặc chạy kèm Cloudflare Tunnel (1-click trên Windows):
.\Start_Share_Web.bat
```

#### Lựa chọn C – Chạy độc lập & Kiểm thử Phân hệ Học sinh (`student_module/`)

```powershell
# Chạy cổng luyện tập Socratic độc lập
streamlit run student_module/app_student.py

# Chạy toàn bộ bộ kiểm thử đơn vị của student_module
python -B -m unittest discover -s student_module/tests -p "test_*.py" -v
```

---

## 📝 Nhật Ký Cập Nhật & Giấy Phép

- Toàn bộ lịch sử phát hành các phiên bản được lưu trữ tại [CHANGELOG.md](CHANGELOG.md).
- Dự án được phân phối theo giấy phép mã nguồn mở **MIT License** ([LICENSE](LICENSE)).

---

## 📑 Trích Dẫn Khoa Học (BibTeX)

Nếu bạn tham khảo mã nguồn, kiến trúc hệ thống hoặc dữ liệu thực nghiệm từ dự án này trong các công trình nghiên cứu, vui lòng trích dẫn:

```bibtex
@misc{nckh_ai_sinhde_2026,
  author = {Trần Minh Nhật and Phạm Kỳ Hải and Nguyễn Hữu Lộc},
  title = {Hệ thống AI Agent cục bộ kết hợp kiến trúc Neuro-Symbolic hỗ trợ sinh, kiểm định đề và khảo thí Tin học 10 – Chủ đề F},
  howpublished = {Đề tài Nghiên cứu Khoa học Sinh viên, Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng},
  advisor = {TS. Đoàn Duy Bình},
  year = {2026},
  url = {https://github.com/TrAn-MInh-NhAt/NCKH_A.I_Sinhde_Auto}
}
```

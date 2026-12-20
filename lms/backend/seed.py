"""Khởi tạo dữ liệu mẫu thực tế (chỉ chạy tự động nếu CSDL trống)."""

from __future__ import annotations

import json
from datetime import timedelta
from sqlalchemy.orm import Session

from backend.auth import hash_password
from backend.models import (
    Assignment,
    Attempt,
    AttemptAnswer,
    ClassRoom,
    Exam,
    PracticeLog,
    Question,
    StudyLesson,
    User,
    utcnow,
)

# Đủ 17 bài học Chủ đề F (Bài 16–32, SGK Tin học 10 – Kết nối tri thức)
TOPIC_F_LESSONS: list[dict] = [
    {
        "lesson_code": "Bài 16",
        "title": "Ngôn ngữ lập trình bậc cao và Python",
        "order_index": 16,
        "nlc_codes": "CC4,CS3",
        "summary_md": (
            "Python là ngôn ngữ lập trình bậc cao phổ biến, cú pháp rõ ràng, dễ học. "
            "Môi trường lập trình Python cung cấp hai chế độ làm việc chính: "
            "**chế độ gõ lệnh trực tiếp** (dấu nhắc `>>>`, thực hiện ngay từng lệnh) và "
            "**chế độ soạn thảo** (lưu chương trình vào tệp `.py` để chạy nhiều lần). "
            "Lệnh `print()` dùng để hiển thị kết quả ra màn hình."
        ),
        "key_concepts": ["Ngôn ngữ bậc cao", "Chế độ gõ lệnh trực tiếp", "Chế độ soạn thảo", "Lệnh print()"],
        "sample_code": 'print("Xin chao Tin hoc 10")\nprint("Tong:", 15 + 27)',
    },
    {
        "lesson_code": "Bài 17",
        "title": "Biến và lệnh gán",
        "order_index": 17,
        "nlc_codes": "CC1,CC4",
        "summary_md": (
            "Biến là tên vùng nhớ dùng để lưu trữ giá trị có thể thay đổi trong chương trình. "
            "Lệnh gán có dạng `<tên biến> = <biểu thức>`. Tên biến chỉ gồm chữ cái, chữ số, dấu gạch dưới `_`, "
            "không bắt đầu bằng chữ số và không trùng từ khóa Python. Python phân biệt chữ hoa và chữ thường."
        ),
        "key_concepts": ["Biến", "Lệnh gán =", "Quy tắc đặt tên biến", "Từ khóa (keyword)", "Phép toán //, %, **"],
        "sample_code": "dai = 12\nrong = 5\nchu_vi = (dai + rong) * 2\ndien_tich = dai * rong\nprint(chu_vi, dien_tich)",
    },
    {
        "lesson_code": "Bài 18",
        "title": "Các lệnh vào ra đơn giản",
        "order_index": 18,
        "nlc_codes": "CC1,CC4",
        "summary_md": (
            "Hàm `input()` dùng để nhập dữ liệu từ bàn phím và **luôn trả về kiểu xâu kí tự (`str`)**. "
            "Để tính toán số học, cần chuyển đổi kiểu dữ liệu bằng các hàm `int()`, `float()`, `str()`. "
            "Hàm `type()` cho biết kiểu dữ liệu hiện tại của một giá trị hoặc biến."
        ),
        "key_concepts": ["Hàm input()", "Ép kiểu int/float/str", "Kiểu dữ liệu cơ bản", "Hàm type()"],
        "sample_code": 'so_luong = int("8")\ndon_gia = float("12.5")\nprint("Thanh tien:", so_luong * don_gia)',
    },
    {
        "lesson_code": "Bài 19",
        "title": "Câu lệnh rẽ nhánh if",
        "order_index": 19,
        "nlc_codes": "CC4,CS3",
        "summary_md": (
            "Biểu thức lôgic chỉ nhận giá trị `True` hoặc `False`, xây dựng từ các phép so sánh (`==`, `!=`, `<`, `<=`, `>`, `>=`) "
            "và phép toán lôgic (`and`, `or`, `not`). Câu lệnh `if`, `if-else`, `if-elif-else` bắt buộc có dấu hai chấm `:` "
            "cuối dòng điều kiện và các lệnh trong khối phải thụt lề thống nhất (4 dấu cách)."
        ),
        "key_concepts": ["Biểu thức lôgic", "Toán tử and/or/not", "Cấu trúc if - elif - else", "Thụt lề khối lệnh"],
        "sample_code": 'diem = 8.2\nif diem >= 8.0:\n    print("Gioi")\nelif diem >= 6.5:\n    print("Kha")\nelse:\n    print("Dat")',
    },
    {
        "lesson_code": "Bài 20",
        "title": "Câu lệnh lặp for",
        "order_index": 20,
        "nlc_codes": "CC2,CC4,CS3",
        "summary_md": (
            "Câu lệnh `for` dùng cho bài toán lặp với **số lần biết trước**, thường kết hợp với hàm `range(start, stop, step)`. "
            "`range(a, b)` tạo dãy số nguyên từ `a` đến `b - 1` (không bao gồm `b`). "
            "Có thể kết hợp `if` bên trong vòng lặp `for` để lọc, đếm hoặc tính tổng có điều kiện."
        ),
        "key_concepts": ["Vòng lặp for", "Hàm range(start, stop, step)", "Lặp biết trước số lần", "Biến tích lũy"],
        "sample_code": "tong = 0\nfor i in range(1, 11):\n    if i % 2 == 0:\n        tong += i\nprint(tong)",
    },
    {
        "lesson_code": "Bài 21",
        "title": "Câu lệnh lặp while",
        "order_index": 21,
        "nlc_codes": "CC2,CC4,CS3",
        "summary_md": (
            "Câu lệnh `while <điều kiện>:` thực hiện lặp với **số lần chưa biết trước**, tiếp tục lặp khi điều kiện còn đúng (`True`). "
            "Cần đảm bảo có lệnh làm thay đổi biến điều kiện trong thân vòng lặp để tránh lặp vô hạn."
        ),
        "key_concepts": ["Vòng lặp while", "Điều kiện dừng", "Tránh lặp vô hạn", "Lặp chưa biết trước số lần"],
        "sample_code": "n = 1\ntong = 0\nwhile tong <= 20:\n    tong += n\n    n += 1\nprint(tong, n - 1)",
    },
    {
        "lesson_code": "Bài 22",
        "title": "Kiểu dữ liệu danh sách",
        "order_index": 22,
        "nlc_codes": "CC1,CC4",
        "summary_md": (
            "Danh sách (`list`) lưu trữ một dãy các phần tử đặt trong cặp ngoặc vuông `[]`, phân cách bởi dấu phẩy. "
            "Chỉ số phần tử bắt đầu từ `0` đến `len(ds) - 1`; chỉ số âm `-1` truy cập phần tử cuối cùng. "
            "Duyệt danh sách bằng `for x in ds:` hoặc `for i in range(len(ds)):`."
        ),
        "key_concepts": ["Kiểu list []", "Chỉ số từ 0 và chỉ số âm", "Hàm len()", "Duyệt danh sách"],
        "sample_code": "nhiet_do = [29, 33, 35, 31, 36]\ndem = 0\nfor t in nhiet_do:\n    if t >= 34:\n        dem += 1\nprint(dem)",
    },
    {
        "lesson_code": "Bài 23",
        "title": "Một số lệnh làm việc với dữ liệu danh sách",
        "order_index": 23,
        "nlc_codes": "CC1,CC2,CC4,CS2",
        "summary_md": (
            "Python hỗ trợ các thao tác biến đổi danh sách: `append(x)` thêm cuối, `insert(i, x)` chèn tại vị trí `i`, "
            "`remove(x)` xóa giá trị đầu tiên bằng `x`, `pop(i)` lấy và xóa phần tử tại vị trí `i`, `clear()` xóa rỗng, "
            "và toán tử `in` kiểm tra phần tử thuộc danh sách."
        ),
        "key_concepts": ["append()", "insert()", "remove()", "pop()", "clear()", "Toán tử in"],
        "sample_code": "ds = [4, 7, 9]\nds.append(12)\nds.insert(1, 5)\nds.pop()\nprint(ds)",
    },
    {
        "lesson_code": "Bài 24",
        "title": "Xâu kí tự",
        "order_index": 24,
        "nlc_codes": "CC1,CC4,CS2",
        "summary_md": (
            "Xâu kí tự (`str`) đặt trong nháy đơn `'...'` hoặc nháy kép `\"...\"`. "
            "Mỗi kí tự có chỉ số bắt đầu từ `0`; hàm `len(s)` trả về độ dài xâu. "
            "Xâu trong Python có **tính bất biến** (không thể gán trực tiếp `s[0] = 'A'`)."
        ),
        "key_concepts": ["Kiểu str", "Chỉ số kí tự", "Tính bất biến (immutable)", "Nối (+) và nhân (*) xâu", "Toán tử in"],
        "sample_code": 's = "TinHoc10"\nprint(len(s), s[0], s[-1])\nprint("Hoc" in s)',
    },
    {
        "lesson_code": "Bài 25",
        "title": "Một số lệnh làm việc với xâu kí tự",
        "order_index": 25,
        "nlc_codes": "CC1,CC2,CC4,CS2",
        "summary_md": (
            "Các phương thức xâu quan trọng: `s.find(sub)` trả về vị trí đầu tiên của `sub` (hoặc `-1` nếu không thấy), "
            "`s.split(sep)` tách xâu thành danh sách các từ, `sep.join(ds)` ghép danh sách xâu thành một xâu, "
            "`s.replace(old, new)` thay thế xâu con và `s.count(sub)` đếm số lần xuất hiện."
        ),
        "key_concepts": ["find()", "split()", "join()", "replace()", "count()"],
        "sample_code": 'lop = "10A1-10A2-10A3"\nds = lop.split("-")\nprint(len(ds), ds[1])\nprint(lop.find("10A2"))',
    },
    {
        "lesson_code": "Bài 26",
        "title": "Hàm trong Python",
        "order_index": 26,
        "nlc_codes": "CC4,CS1,CS3",
        "summary_md": (
            "Hàm được định nghĩa bằng từ khóa `def <tên_hàm>(<tham_số>):`. "
            "Hàm có thể trả về giá trị qua câu lệnh `return <giá_trị>`. "
            "Nếu hàm không có câu lệnh `return` (hoặc `return` trống), giá trị trả về mặc định là `None`."
        ),
        "key_concepts": ["Từ khóa def", "Câu lệnh return", "Giá trị None", "Tái sử dụng mã nguồn"],
        "sample_code": "def tinh_hcn(dai, rong):\n    return dai * rong\n\nprint(tinh_hcn(8, 5))",
    },
    {
        "lesson_code": "Bài 27",
        "title": "Tham số của hàm",
        "order_index": 27,
        "nlc_codes": "CC4,CS1,CS3",
        "summary_md": (
            "**Tham số** (parameter) được khai báo trong dòng định nghĩa `def`; **đối số** (argument) là giá trị thực tế "
            "truyền vào khi gọi hàm. Số lượng đối số cần khớp tham số (trừ khi tham số có giá trị mặc định). "
            "Có thể truyền đối số theo vị trí hoặc theo tên từ khóa."
        ),
        "key_concepts": ["Tham số (parameter)", "Đối số (argument)", "Tham số mặc định", "Đối số từ khóa"],
        "sample_code": "def tinh_cuoc(km, don_gia=12000):\n    return km * don_gia\n\nprint(tinh_cuoc(4), tinh_cuoc(km=4, don_gia=15000))",
    },
    {
        "lesson_code": "Bài 28",
        "title": "Phạm vi của biến",
        "order_index": 28,
        "nlc_codes": "CC4,CS3",
        "summary_md": (
            "Biến khai báo bên trong hàm là **biến cục bộ** (chỉ có hiệu lực trong hàm). "
            "Biến khai báo ngoài mọi hàm là **biến toàn cục**. Muốn thay đổi giá trị biến toàn cục bên trong hàm, "
            "cần khai báo tường minh bằng từ khóa `global <tên_biến>`."
        ),
        "key_concepts": ["Biến cục bộ (local)", "Biến toàn cục (global)", "Từ khóa global"],
        "sample_code": "dem = 10\ndef tang():\n    global dem\n    dem += 5\ntang()\nprint(dem)",
    },
    {
        "lesson_code": "Bài 29",
        "title": "Nhận biết lỗi chương trình",
        "order_index": 29,
        "nlc_codes": "CC4,CS3",
        "summary_md": (
            "Có 3 nhóm lỗi thường gặp: **lỗi cú pháp** (`SyntaxError`, `IndentationError` – chương trình không chạy được), "
            "**lỗi ngoại lệ khi chạy** (`ZeroDivisionError`, `TypeError`, `IndexError`, `NameError`, `ValueError`), "
            "và **lỗi ngữ nghĩa / lôgic** (chương trình chạy hết nhưng cho kết quả sai so với bài toán)."
        ),
        "key_concepts": ["SyntaxError", "TypeError / IndexError / ZeroDivisionError", "Lỗi logic (ngữ nghĩa)"],
        "sample_code": "ds = [10, 20, 30]\n# Chỉ số hợp lệ là 0, 1, 2 (ds[3] gây IndexError)\nprint(ds[2])",
    },
    {
        "lesson_code": "Bài 30",
        "title": "Kiểm thử và gỡ lỗi chương trình",
        "order_index": 30,
        "nlc_codes": "CC4,CS3",
        "summary_md": (
            "Kiểm thử là chạy chương trình trên nhiều **bộ dữ liệu kiểm thử (test case)** gồm dữ liệu thường và **dữ liệu biên** "
            "(như 0, số âm, danh sách 1 phần tử, ngưỡng bằng nhau) để phát hiện lỗi logic. "
            "Gỡ lỗi bằng cách truy vết giá trị biến (dùng `print()` kiểm tra trung gian hoặc công cụ Debug)."
        ),
        "key_concepts": ["Bộ dữ liệu kiểm thử (test case)", "Giá trị biên", "Truy vết biến", "Gỡ lỗi (debug)"],
        "sample_code": "def la_so_duong(x):\n    return x > 0  # Test biên với x = 0 cho False\n\nprint(la_so_duong(0), la_so_duong(5))",
    },
    {
        "lesson_code": "Bài 31",
        "title": "Thực hành viết chương trình đơn giản",
        "order_index": 31,
        "nlc_codes": "CC2,CC4,CS1,CS3",
        "summary_md": (
            "Quy trình giải quyết bài toán bằng lập trình: xác định đầu vào/đầu ra, phân rã thành các bài toán con (hàm), "
            "cài đặt thuật toán bằng các cấu trúc rẽ nhánh, vòng lặp, danh sách, xâu kí tự và kiểm thử với nhiều bộ dữ liệu."
        ),
        "key_concepts": ["Phân rã bài toán", "Thiết kế thuật toán", "Cài đặt hàm con", "Kiểm thử kết quả"],
        "sample_code": (
            "def la_nguyen_to(n):\n"
            "    if n < 2:\n"
            "        return False\n"
            "    for i in range(2, int(n ** 0.5) + 1):\n"
            "        if n % i == 0:\n"
            "            return False\n"
            "    return True\n\n"
            "ket_qua = []\n"
            "for x in range(2, 15):\n"
            "    if la_nguyen_to(x):\n"
            "        ket_qua.append(x)\n"
            "print(ket_qua)"
        ),
    },
    {
        "lesson_code": "Bài 32",
        "title": "Ôn tập lập trình Python",
        "order_index": 32,
        "nlc_codes": "CC1,CC2,CC4,CS1,CS2,CS3",
        "summary_md": (
            "Tổng hợp toàn bộ Chủ đề F: biến và kiểu dữ liệu, câu lệnh rẽ nhánh `if-elif-else`, vòng lặp `for/while`, "
            "danh sách (`list`), xâu kí tự (`str`), định nghĩa hàm (`def`), phạm vi biến và kỹ năng kiểm thử, gỡ lỗi."
        ),
        "key_concepts": ["Tổng hợp Chủ đề F", "Phối hợp hàm + danh sách + xâu", "Phân tích & tối ưu mã Python"],
        "sample_code": (
            "diem = [7.5, 8.0, 9.0, 6.5, 8.5]\n"
            "def dem_gioi(ds):\n"
            "    dem = 0\n"
            "    for d in ds:\n"
            "        if d >= 8.0:\n"
            "            dem += 1\n"
            "    return dem\n"
            "print(dem_gioi(diem))"
        ),
    },
]


def _make_rubric_9(passed: int = 9) -> str:
    criteria = {
        "C1_DapAn_ChinhXac": True,
        "C2_BamSat_Nguon_SGK": True,
        "C3_TinhDonTri_KhongMoHo": True,
        "C4_CauTruc_JSON_Va_SachPrompt": True,
        "C5_ChuanMucDo_NhanThuc": True,
        "C6_ChatLuong_PhuongAnNhieu": True,
        "C7_TinhHuong_ThucTien_TF": True,
        "C8_ChinhXac_GiaiThich": True,
        "C9_GanMa_ChiBao_NLc": True,
    }
    return json.dumps(
        {
            "so_tieu_chi_dat": passed,
            "tong_so_tieu_chi": 9,
            "chi_tiet": criteria,
        },
        ensure_ascii=False,
    )


def seed_initial_data(db: Session) -> None:
    """Chạy tự động nếu DB rỗng: tạo 3 vai trò, lớp 10A1, 17 bài học, đề chuẩn 4 dạng & dữ liệu phân tích."""
    if db.query(StudyLesson).count() == 0:
        for item in TOPIC_F_LESSONS:
            db.add(
                StudyLesson(
                    lesson_code=item["lesson_code"],
                    title=item["title"],
                    order_index=item["order_index"],
                    summary_md=item["summary_md"],
                    key_concepts_json=json.dumps(item["key_concepts"], ensure_ascii=False),
                    sample_code=item["sample_code"],
                    nlc_codes=item["nlc_codes"],
                )
            )
        db.commit()

    if db.query(User).count() > 0:
        # Đồng bộ tên giáo viên mặc định nếu đang dùng bản seed cũ
        gv = db.query(User).filter(User.email == "gv.tinhoc@tinhoc10.edu.vn").first()
        if gv and (not gv.full_name or "Nguyễn Văn Minh" in gv.full_name):
            gv.full_name = "TS. Đoàn Duy Bình"
            db.commit()
        return

    admin = User(
        full_name="Quản trị hệ thống",
        email="admin@tinhoc10.edu.vn",
        password_hash=hash_password("Admin@123"),
        role="ADMIN",
        is_active=True,
    )
    teacher = User(
        full_name="TS. Đoàn Duy Bình",
        email="gv.tinhoc@tinhoc10.edu.vn",
        password_hash=hash_password("Teacher@123"),
        role="TEACHER",
        is_active=True,
    )
    db.add_all([admin, teacher])
    db.flush()

    cls_10a1 = ClassRoom(
        name="10A1",
        grade="10",
        join_code="TIN10A1",
        teacher_id=teacher.id,
        academic_year="2025-2026",
    )
    db.add(cls_10a1)
    db.flush()

    student_names = [
        "Lê Hoàng Anh",
        "Nguyễn Thảo Vy",
        "Trần Quốc Bảo",
        "Phạm Minh Khôi",
        "Đặng Ngọc Hân",
        "Võ Đức Thịnh",
        "Bùi Gia Linh",
        "Hồ Nhật Nam",
    ]
    students: list[User] = []
    for idx, full_name in enumerate(student_names, 1):
        st = User(
            full_name=full_name,
            email=f"hs{idx:02d}@tinhoc10.edu.vn",
            student_code=f"HS10A1-{idx:02d}",
            password_hash=hash_password("Student@123"),
            role="STUDENT",
            class_id=cls_10a1.id,
            is_active=True,
        )
        db.add(st)
        students.append(st)
    db.flush()

    # 1 đề kiểm tra Chủ đề F chuẩn đủ 4 dạng = 10.0 điểm
    # 8 MCQ (2.0đ) + 4 TRUE_FALSE (4.0đ) + 2 SHORT_ANSWER (2.0đ, 1.0đ/câu) + 2 ESSAY_CODE (2.0đ) = 16 câu / 10.0đ
    exam = Exam(
        title="Kiểm tra giữa kì II – Tin học 10 (Chủ đề F: Lập trình Python)",
        code="TH10-CHUDEF-01",
        duration_min=45,
        total_points=10.0,
        matrix_json=json.dumps(
            {
                "preset": "45p",
                "generation_mode": "neuro_symbolic",
                "breakdown": {
                    "MCQ": {"so_cau": 8, "diem_moi_cau": 0.25, "tong_diem_phan": 2.0},
                    "TRUE_FALSE": {"so_cau": 4, "diem_moi_cau": 1.0, "tong_diem_phan": 4.0},
                    "SHORT_ANSWER": {"so_cau": 2, "diem_moi_cau": 1.0, "tong_diem_phan": 2.0},
                    "ESSAY_CODE": {"so_cau": 2, "diem_moi_cau": 1.0, "tong_diem_phan": 2.0},
                },
            },
            ensure_ascii=False,
        ),
        engine_used="Local Ollama: llama3.2_tinhoc10 (157 Blueprints)",
        status="PUBLISHED",
        teacher_id=teacher.id,
    )
    db.add(exam)
    db.flush()

    seed_questions = [
        # 8 MCQ (0.25đ x 8 = 2.0đ)
        {
            "lesson": "Bài 17", "q_type": "MCQ", "cognitive_level": "NB", "nlc_codes": "CC1,CC4", "points": 0.25,
            "stem_html": "Trong Python, tên biến nào sau đây là hợp lệ theo quy tắc đặt tên?",
            "code_snippet": "",
            "options": {"A": "2_diem_tb", "B": "diem_tb_10", "C": "for", "D": "diem-tb"},
            "correct": {"answer": "B"},
            "explanation": "Tên biến chỉ gồm chữ cái, chữ số, dấu gạch dưới `_`, không bắt đầu bằng chữ số và không trùng từ khóa (`for`).",
            "sgk": "Tên biến trong Python chỉ gồm các chữ cái tiếng Anh, các chữ số và kí tự gạch dưới '_', không bắt đầu bằng chữ số.",
        },
        {
            "lesson": "Bài 18", "q_type": "MCQ", "cognitive_level": "NB", "nlc_codes": "CC1,CC4", "points": 0.25,
            "stem_html": "Hàm input() trong Python luôn trả về dữ liệu thuộc kiểu nào sau đây?",
            "code_snippet": "",
            "options": {"A": "int", "B": "float", "C": "str", "D": "bool"},
            "correct": {"answer": "C"},
            "explanation": "Dù người dùng nhập chữ số từ bàn phím, hàm input() luôn trả về kiểu xâu kí tự (str).",
            "sgk": "Lệnh input() dùng để nhập dữ liệu từ bàn phím và kết quả trả về luôn có kiểu xâu kí tự (str).",
        },
        {
            "lesson": "Bài 19", "q_type": "MCQ", "cognitive_level": "TH", "nlc_codes": "CC4,CS3", "points": 0.25,
            "stem_html": "Kết quả hiển thị ra màn hình khi thực thi đoạn chương trình Python sau là gì?",
            "code_snippet": 'diem = 7.2\nif diem >= 8.0:\n    print("Gioi")\nelif diem >= 6.5:\n    print("Kha")\nelse:\n    print("Dat")',
            "options": {"A": "Gioi", "B": "Kha", "C": "Dat", "D": "Gioi Kha"},
            "correct": {"answer": "B"},
            "explanation": "Với diem = 7.2, điều kiện diem >= 8.0 là False; điều kiện elif diem >= 6.5 là True nên in ra 'Kha'.",
            "sgk": "Trong câu lệnh if-elif-else, nhánh đầu tiên có điều kiện đúng sẽ được thực hiện và bỏ qua các nhánh còn lại.",
        },
        {
            "lesson": "Bài 20", "q_type": "MCQ", "cognitive_level": "TH", "nlc_codes": "CC2,CC4,CS3", "points": 0.25,
            "stem_html": "Đoạn chương trình sau thực hiện vòng lặp bao nhiêu lần và in ra giá trị nào?",
            "code_snippet": "s = 0\nfor i in range(2, 9, 2):\n    s += i\nprint(s)",
            "options": {"A": "12", "B": "20", "C": "28", "D": "18"},
            "correct": {"answer": "B"},
            "explanation": "range(2, 9, 2) tạo các giá trị [2, 4, 6, 8] (4 lần lặp), tổng s = 2 + 4 + 6 + 8 = 20.",
            "sgk": "Hàm range(start, stop, step) tạo dãy số bắt đầu từ start, tăng theo bước step và nhỏ hơn stop.",
        },
        {
            "lesson": "Bài 22", "q_type": "MCQ", "cognitive_level": "NB", "nlc_codes": "CC1,CC4", "points": 0.25,
            "stem_html": "Cho danh sách ds = [14, 27, 35, 42, 58]. Giá trị của biểu thức ds[-2] là bao nhiêu?",
            "code_snippet": "ds = [14, 27, 35, 42, 58]\nprint(ds[-2])",
            "options": {"A": "27", "B": "35", "C": "42", "D": "58"},
            "correct": {"answer": "C"},
            "explanation": "Chỉ số -1 là phần tử cuối (58), nên chỉ số -2 là phần tử kế cuối (42).",
            "sgk": "Trong Python, các phần tử của danh sách có thể được truy cập bằng chỉ số âm tính từ cuối danh sách.",
        },
        {
            "lesson": "Bài 23", "q_type": "MCQ", "cognitive_level": "TH", "nlc_codes": "CC1,CC2,CC4,CS2", "points": 0.25,
            "stem_html": "Sau khi thực hiện đoạn lệnh sau, danh sách `a` có giá trị là gì?",
            "code_snippet": "a = [3, 6, 9]\na.append(12)\na.pop(1)\nprint(a)",
            "options": {"A": "[3, 9, 12]", "B": "[6, 9, 12]", "C": "[3, 6, 12]", "D": "[3, 6, 9]"},
            "correct": {"answer": "A"},
            "explanation": "a.append(12) cho [3, 6, 9, 12]; a.pop(1) xóa phần tử tại chỉ số 1 (giá trị 6) nên còn [3, 9, 12].",
            "sgk": "Phương thức append(x) bổ sung phần tử vào cuối danh sách; pop(i) xóa và trả về phần tử ở chỉ số i.",
        },
        {
            "lesson": "Bài 25", "q_type": "MCQ", "cognitive_level": "TH", "nlc_codes": "CC1,CC2,CC4,CS2", "points": 0.25,
            "stem_html": "Kết quả in ra của đoạn mã xử lý xâu mã lớp dưới đây là gì?",
            "code_snippet": 'ma = "10A1-10A2-10A3"\nprint(ma.find("10A2"))',
            "options": {"A": "4", "B": "5", "C": "6", "D": "-1"},
            "correct": {"answer": "B"},
            "explanation": "Xâu '10A1-' chiếm các chỉ số 0..4, nên xâu con '10A2' bắt đầu tại chỉ số 5.",
            "sgk": "Phương thức find() trả về chỉ số xuất hiện đầu tiên của xâu con, hoặc -1 nếu không tìm thấy.",
        },
        {
            "lesson": "Bài 29", "q_type": "MCQ", "cognitive_level": "NB", "nlc_codes": "CC4,CS3", "points": 0.25,
            "stem_html": "Khi thực hiện phép tính `10 / 0` trong Python, chương trình phát sinh loại lỗi ngoại lệ nào?",
            "code_snippet": "",
            "options": {"A": "SyntaxError", "B": "TypeError", "C": "ZeroDivisionError", "D": "IndexError"},
            "correct": {"answer": "C"},
            "explanation": "Phép chia cho 0 trong Python phát sinh ngoại lệ ZeroDivisionError khi chạy chương trình.",
            "sgk": "Lỗi ngoại lệ xảy ra trong quá trình chạy chương trình, ví dụ ZeroDivisionError khi thực hiện phép chia cho 0.",
        },
        # 4 TRUE_FALSE (1.0đ x 4 = 4.0đ)
        {
            "lesson": "Bài 19", "q_type": "TRUE_FALSE", "cognitive_level": "TH", "nlc_codes": "CC4,CS3", "points": 1.0,
            "stem_html": "Một trạm đo nhiệt độ tại Đà Nẵng sử dụng đoạn chương trình kiểm tra mức cảnh báo nắng nóng như sau. Xét tính Đúng/Sai của các phát biểu:",
            "code_snippet": 'nhiet = 36\nif nhiet >= 35 and nhiet < 39:\n    muc = "Canh bao"\nelse:\n    muc = "Binh thuong"\nprint(muc)',
            "options": {
                "a": "Biến nhiet có kiểu dữ liệu số nguyên (int).",
                "b": "Biểu thức điều kiện nhiet >= 35 and nhiet < 39 trả về False.",
                "c": "Chương trình in ra màn hình chuỗi 'Canh bao'.",
                "d": "Nếu đổi nhiet = 39 thì chương trình vẫn in ra 'Canh bao'.",
            },
            "correct": {"a": "Đúng", "b": "Sai", "c": "Đúng", "d": "Sai"},
            "explanation": "a) nhiet = 36 là số nguyên int (Đúng).\nb) 36 >= 35 và 36 < 39 đều True nên phép and trả về True (Sai).\nc) Nhánh if chạy nên in 'Canh bao' (Đúng).\nd) Với nhiet = 39, 39 < 39 là False nên chạy nhánh else in 'Binh thuong' (Sai).",
            "sgk": "Phép toán lôgic and cho kết quả True khi và chỉ khi cả hai biểu thức thành phần đều có giá trị True.",
        },
        {
            "lesson": "Bài 21", "q_type": "TRUE_FALSE", "cognitive_level": "TH", "nlc_codes": "CC2,CC4,CS3", "points": 1.0,
            "stem_html": "Để tính tổng các số nguyên liên tiếp từ 1 đến khi vượt quá ngưỡng 10, một học sinh viết đoạn mã vòng lặp while sau. Xét các nhận định:",
            "code_snippet": "k = 1\ntong = 0\nwhile tong <= 10:\n    tong += k\n    k += 1\nprint(tong, k)",
            "options": {
                "a": "Câu lệnh while kiểm tra điều kiện tong <= 10 trước mỗi lần lặp.",
                "b": "Sau lần lặp thứ 3, biến tong có giá trị bằng 6.",
                "c": "Kết quả in ra của biến tong là 15.",
                "d": "Khi vòng lặp kết thúc, giá trị của biến k là 5.",
            },
            "correct": {"a": "Đúng", "b": "Đúng", "c": "Đúng", "d": "Sai"},
            "explanation": "a) while kiểm tra điều kiện trước mỗi lượt lặp (Đúng).\nb) 1 + 2 + 3 = 6 (Đúng).\nc) Sau k=4: tong=10 (vẫn <= 10); sau k=5: tong=15 > 10 nên dừng, tong=15 (Đúng).\nd) Ở lượt cuối k tăng từ 5 lên 6 trước khi dừng nên k = 6 (Sai).",
            "sgk": "Câu lệnh lặp while thực hiện khối lệnh lặp đi lặp lại chừng nào điều kiện kiểm tra còn đúng.",
        },
        {
            "lesson": "Bài 24", "q_type": "TRUE_FALSE", "cognitive_level": "VD", "nlc_codes": "CC1,CC4,CS2", "points": 1.0,
            "stem_html": "Xét đoạn mã xử lý mã định danh học sinh trong Python dưới đây. Đánh giá các phát biểu sau:",
            "code_snippet": 'ma_hs = "DN_10A1_2026"\nprint(len(ma_hs))\nprint(ma_hs[3:7])',
            "options": {
                "a": "Độ dài len(ma_hs) bằng 12 kí tự.",
                "b": "Lệnh print(ma_hs[3:7]) in ra chuỗi '10A1'.",
                "c": "Có thể đổi trực tiếp kí tự đầu tiên bằng lệnh ma_hs[0] = 'H'.",
                "d": "Biểu thức '2026' in ma_hs cho giá trị True.",
            },
            "correct": {"a": "Đúng", "b": "Đúng", "c": "Sai", "d": "Đúng"},
            "explanation": "a) 'DN_10A1_2026' có đúng 12 kí tự (Đúng).\nb) Các chỉ số 3,4,5,6 tương ứng '1','0','A','1' (Đúng).\nc) Xâu trong Python bất biến, gán ma_hs[0] gây TypeError (Sai).\nd) '2026' là xâu con của ma_hs (Đúng).",
            "sgk": "Xâu kí tự trong Python là kiểu dữ liệu bất biến, không cho phép thay đổi trực tiếp từng kí tự qua chỉ số.",
        },
        {
            "lesson": "Bài 28", "q_type": "TRUE_FALSE", "cognitive_level": "VD", "nlc_codes": "CC4,CS3", "points": 1.0,
            "stem_html": "Xét đoạn chương trình có sử dụng hàm và biến toàn cục dưới đây. Đánh giá các phát biểu:",
            "code_snippet": "diem_thuong = 2\ndef cong_diem(x):\n    diem_thuong = 5\n    return x + diem_thuong\n\nkq = cong_diem(10)\nprint(kq, diem_thuong)",
            "options": {
                "a": "Biến diem_thuong bên ngoài hàm là biến toàn cục.",
                "b": "Trong hàm cong_diem, lệnh diem_thuong = 5 làm thay đổi luôn biến toàn cục bên ngoài.",
                "c": "Biến kq nhận giá trị bằng 15.",
                "d": "Giá trị in ra của chương trình là '15 2'.",
            },
            "correct": {"a": "Đúng", "b": "Sai", "c": "Đúng", "d": "Đúng"},
            "explanation": "a) Biến khai báo ngoài hàm là biến toàn cục (Đúng).\nb) Không có từ khóa global nên diem_thuong = 5 tạo biến cục bộ riêng (Sai).\nc) 10 + 5 = 15 (Đúng).\nd) kq = 15 còn diem_thuong toàn cục vẫn là 2 (Đúng).",
            "sgk": "Biến được gán giá trị bên trong hàm mà không khai báo global là biến cục bộ, không ảnh hưởng biến toàn cục cùng tên.",
        },
        # 2 SHORT_ANSWER (1.0đ x 2 = 2.0đ)
        {
            "lesson": "Bài 22", "q_type": "SHORT_ANSWER", "cognitive_level": "TH", "nlc_codes": "CC1,CC4", "points": 1.0,
            "stem_html": "Cho đoạn chương trình lọc điểm đạt mức Khá trở lên từ danh sách. Giá trị số nguyên in ra màn hình là bao nhiêu?",
            "code_snippet": "ds = [5.5, 7.0, 8.5, 6.0, 9.0, 6.5]\ndem = 0\nfor d in ds:\n    if d >= 6.5:\n        dem += 1\nprint(dem)",
            "options": {},
            "correct": {"answer": "4"},
            "explanation": "Các giá trị thỏa d >= 6.5 là [7.0, 8.5, 9.0, 6.5], gồm 4 phần tử nên in ra 4.",
            "sgk": "Vòng lặp for kết hợp câu lệnh if cho phép duyệt và đếm các phần tử danh sách thỏa mãn điều kiện.",
        },
        {
            "lesson": "Bài 26", "q_type": "SHORT_ANSWER", "cognitive_level": "VD", "nlc_codes": "CC4,CS1,CS3", "points": 1.0,
            "stem_html": "Xác định giá trị in ra màn hình sau khi chạy đoạn chương trình gọi hàm lồng nhau dưới đây:",
            "code_snippet": "def gap_doi(n):\n    return n * 2\n\ndef tinh(a, b):\n    return gap_doi(a) + b\n\nprint(tinh(6, 5))",
            "options": {},
            "correct": {"answer": "17"},
            "explanation": "gap_doi(6) trả về 12; tinh(6, 5) trả về 12 + 5 = 17.",
            "sgk": "Hàm trong Python có thể gọi một hàm khác đã định nghĩa và trả kết quả về nơi gọi qua câu lệnh return.",
        },
        # 2 ESSAY_CODE (1.0đ x 2 = 2.0đ)
        {
            "lesson": "Bài 20", "q_type": "ESSAY_CODE", "cognitive_level": "VD", "nlc_codes": "CC2,CC4,CS3", "points": 1.0,
            "stem_html": (
                "Đọc một số nguyên dương n từ bàn phím (dùng input()). "
                "Viết chương trình Python tính và in ra tổng tất cả các số nguyên chẵn từ 1 đến n (tính cả n nếu n chẵn)."
            ),
            "code_snippet": "",
            "options": {
                "criteria": [
                    "Đọc đúng số nguyên n từ input() và ép kiểu int (0.25đ)",
                    "Duyệt vòng lặp for/while kiểm tra số chẵn chính xác (0.5đ)",
                    "In đúng duy nhất 1 số nguyên là tổng kết quả (0.25đ)",
                ]
            },
            "correct": {
                "sample_code": "n = int(input())\ntong = 0\nfor i in range(2, n + 1, 2):\n    tong += i\nprint(tong)"
            },
            "explanation": "Dùng range(2, n + 1, 2) hoặc kiểm tra i % 2 == 0 để cộng dồn các số chẵn từ 1 đến n.",
            "sgk": "Kết hợp lệnh lặp for với range() và biểu thức điều kiện để giải bài toán tính tổng trên dãy số nguyên.",
            "test_cases": [
                {"name": "Test công khai (n = 10)", "input": "10\n", "expected_output": "30", "is_hidden": False},
                {"name": "Test ẩn #1 (n = 7)", "input": "7\n", "expected_output": "12", "is_hidden": True},
                {"name": "Test ẩn #2 (n = 1, biên)", "input": "1\n", "expected_output": "0", "is_hidden": True},
            ],
        },
        {
            "lesson": "Bài 26", "q_type": "ESSAY_CODE", "cognitive_level": "VD", "nlc_codes": "CC4,CS1,CS3", "points": 1.0,
            "stem_html": (
                "Đọc một dòng gồm các số nguyên cách nhau bởi dấu cách (mô phỏng danh sách nhiệt độ các ngày). "
                "Viết hàm `dem_ngay_nong(ds)` và chương trình chính đếm, in ra số lượng ngày có nhiệt độ lớn hơn hoặc bằng 35."
            ),
            "code_snippet": "",
            "options": {
                "criteria": [
                    "Tách và chuyển đổi danh sách số nguyên từ input() bằng vòng lặp for + append() (0.3đ)",
                    "Định nghĩa hàm dem_ngay_nong(ds) đếm đúng các phần tử >= 35 (0.4đ)",
                    "In kết quả đúng trên nhiều bộ test kể cả biên không có ngày nào (0.3đ)",
                ]
            },
            "correct": {
                "sample_code": (
                    "def dem_ngay_nong(ds):\n"
                    "    dem = 0\n"
                    "    for t in ds:\n"
                    "        if t >= 35:\n"
                    "            dem += 1\n"
                    "    return dem\n\n"
                    "cac_tu = input().split()\n"
                    "nhiet_do = []\n"
                    "for tu in cac_tu:\n"
                    "    nhiet_do.append(int(tu))\n"
                    "print(dem_ngay_nong(nhiet_do))"
                )
            },
            "explanation": "Tách xâu bằng split(), duyệt vòng lặp for kết hợp append(int(...)) rồi gọi hàm dem_ngay_nong(ds) đếm các phần tử >= 35.",
            "sgk": "Kết hợp phương thức split() của xâu và vòng lặp duyệt danh sách để xử lý dãy dữ liệu thực tế.",
            "test_cases": [
                {"name": "Test công khai", "input": "31 35 37 33 36\n", "expected_output": "3", "is_hidden": False},
                {"name": "Test ẩn #1 (không có ngày nào)", "input": "28 30 34 32\n", "expected_output": "0", "is_hidden": True},
                {"name": "Test ẩn #2 (đều >= 35)", "input": "35 35 40\n", "expected_output": "3", "is_hidden": True},
            ],
        },
    ]

    q_models: list[Question] = []
    for idx, qd in enumerate(seed_questions, 1):
        qm = Question(
            exam_id=exam.id,
            order_index=idx,
            lesson=qd["lesson"],
            q_type=qd["q_type"],
            cognitive_level=qd["cognitive_level"],
            nlc_codes=qd["nlc_codes"],
            rubric_json=_make_rubric_9(9),
            points=qd["points"],
            stem_html=qd["stem_html"],
            code_snippet=qd["code_snippet"],
            options_json=json.dumps(qd["options"], ensure_ascii=False),
            correct_answer_json=json.dumps(qd["correct"], ensure_ascii=False),
            explanation=qd["explanation"],
            sgk_evidence=qd["sgk"],
            test_cases_json=json.dumps(qd.get("test_cases", []), ensure_ascii=False),
        )
        db.add(qm)
        q_models.append(qm)
    db.flush()

    now = utcnow()
    # 1 bài giao ĐANG MỞ để học sinh vào thi thử ngay
    assign_open = Assignment(
        exam_id=exam.id,
        class_id=cls_10a1.id,
        title="Bài kiểm tra thực hành Chủ đề F (Đang mở)",
        open_at=now - timedelta(hours=2),
        close_at=now + timedelta(days=7),
        duration_min=45,
        max_attempts=3,
        shuffle_questions=True,
        shuffle_options=True,
        show_result_mode="IMMEDIATE",
        access_code=None,
    )
    # 1 bài giao ĐÃ ĐÓNG có sẵn 6 lượt nộp mẫu để dashboard & biểu đồ sống động ngay
    assign_closed = Assignment(
        exam_id=exam.id,
        class_id=cls_10a1.id,
        title="Kiểm tra giữa kì II – Đợt 1 (Đã đóng, có dữ liệu chấm)",
        open_at=now - timedelta(days=5),
        close_at=now - timedelta(days=1),
        duration_min=45,
        max_attempts=1,
        shuffle_questions=False,
        shuffle_options=False,
        show_result_mode="AFTER_CLOSE",
        access_code=None,
    )
    db.add_all([assign_open, assign_closed])
    db.flush()

    # Dữ liệu mẫu 6 học sinh (hs01..hs06) đã nộp bài trên assign_closed
    # Tạo độ phân hóa thực tế (6.25 -> 9.75) và cố ý để vài câu khó (Bài 28 TF, Bài 26 SA, Bài 20 EC) hay sai hơn
    profiles = [
        # (student_idx, wrong_order_indices, tf_partial_map, tab_switches, note)
        (0, {7}, {12: 3}, 0, "Làm bài rất cẩn thận, trình bày code rõ ràng."),
        (1, {4, 7, 14}, {10: 3, 12: 2}, 1, "Cần ôn thêm phạm vi biến global và hàm lồng nhau."),
        (2, {3, 4, 6, 7, 14, 15}, {10: 2, 11: 3, 12: 2}, 2, "Chú ý cận trên của range() và trường hợp biên."),
        (3, {7, 14}, {12: 3}, 0, "Nắm vững kiến thức, cần đọc kỹ đề câu trả lời ngắn."),
        (4, {4, 6, 13, 14, 16}, {9: 3, 10: 2, 12: 1}, 1, "Cần luyện tập thêm thao tác danh sách và xử lý xâu."),
        (5, {14}, {}, 0, "Xuất sắc, đạt tối đa ở các câu lập trình Python."),
    ]
    tf_scale = {0: 0.0, 1: 0.1, 2: 0.25, 3: 0.5, 4: 1.0}
    q_ids_order = [q.id for q in q_models]

    for st_idx, wrong_set, tf_part, tabs, note in profiles:
        student = students[st_idx]
        att = Attempt(
            assignment_id=assign_closed.id,
            student_id=student.id,
            attempt_no=1,
            question_order_json=json.dumps(q_ids_order),
            option_maps_json="{}",
            started_at=now - timedelta(days=2, hours=2),
            deadline_at=now - timedelta(days=2, hours=1, minutes=15),
            submitted_at=now - timedelta(days=2, hours=1, minutes=22),
            status="GRADED",
            total_score=0.0,
            tab_switch_count=tabs,
            teacher_note=note,
        )
        db.add(att)
        db.flush()

        total = 0.0
        for q in q_models:
            corr = json.loads(q.correct_answer_json)
            if q.q_type == "MCQ":
                is_ok = q.order_index not in wrong_set
                ans_val = corr["answer"] if is_ok else ("D" if corr["answer"] != "D" else "A")
                sc = q.points if is_ok else 0.0
                db.add(AttemptAnswer(
                    attempt_id=att.id, question_id=q.id,
                    answer_json=json.dumps({"answer": ans_val}),
                    auto_score=sc, is_correct=is_ok,
                ))
                total += sc
            elif q.q_type == "TRUE_FALSE":
                k_ok = tf_part.get(q.order_index, 4)
                ans_map = {}
                keys = ("a", "b", "c", "d")
                for ki, k in enumerate(keys):
                    ans_map[k] = corr[k] if ki < k_ok else ("Sai" if corr[k] == "Đúng" else "Đúng")
                sc = round(q.points * tf_scale[k_ok], 4)
                db.add(AttemptAnswer(
                    attempt_id=att.id, question_id=q.id,
                    answer_json=json.dumps(ans_map, ensure_ascii=False),
                    auto_score=sc, is_correct=(k_ok == 4),
                ))
                total += sc
            elif q.q_type == "SHORT_ANSWER":
                is_ok = q.order_index not in wrong_set
                ans_val = corr["answer"] if is_ok else "0"
                sc = q.points if is_ok else 0.0
                db.add(AttemptAnswer(
                    attempt_id=att.id, question_id=q.id,
                    answer_json=json.dumps({"answer": ans_val}),
                    auto_score=sc, is_correct=is_ok,
                ))
                total += sc
            else:
                is_ok = q.order_index not in wrong_set
                code_sub = corr["sample_code"] if is_ok else "n = input()\nprint(0)"
                sc = q.points if is_ok else round(q.points * 0.3, 2)
                db.add(AttemptAnswer(
                    attempt_id=att.id, question_id=q.id,
                    answer_json=json.dumps({"code": code_sub}),
                    auto_score=sc,
                    is_correct=is_ok,
                    code_output="30" if is_ok else "0",
                    test_report_json=json.dumps({"passed": 3 if is_ok else 1, "total": 3, "status": "PASS" if is_ok else "PARTIAL"}),
                ))
                total += sc

        att.total_score = round(total, 2)

    # Thêm vài log tự luyện mẫu cho hs01 để Dashboard học sinh sinh động ngay
    for les, lv, ok in [
        ("Bài 19", "NB", True),
        ("Bài 20", "TH", True),
        ("Bài 22", "TH", True),
        ("Bài 25", "TH", False),
        ("Bài 28", "VD", False),
    ]:
        db.add(PracticeLog(
            student_id=students[0].id,
            lesson_code=les,
            cognitive_level=lv,
            q_type="MCQ",
            is_correct=ok,
            score=1.0 if ok else 0.0,
        ))

    db.commit()

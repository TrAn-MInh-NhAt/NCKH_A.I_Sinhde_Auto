# -*- coding: utf-8 -*-
"""
Trình xây dựng & kiểm chứng Gói Mồi Chuẩn Chương trình (`PG-2` — `seed_practice_pack.json`).

Sinh tất định **57 câu hỏi luyện tập chuẩn Tin học 10 — Chủ đề F (Bài 16–32, SGK KNTT)**
trong không gian hạt giống luyện tập tách biệt (`PRACTICE_SEED_NAMESPACE`), bảo đảm:
- Phủ 100% 17 bài học (`Bài 16`–`Bài 32`), mỗi bài >= 3 câu (có đủ NB/TH/VD).
- Phủ đủ 4 dạng đề 2025–2026: 17 `MCQ`, 11 `TRUE_FALSE`, 11 `SHORT_ANSWER`, 18 `ESSAY_CODE`.
- Phủ 100% 6 chỉ báo năng lực `NLc` (`CC1, CC2, CC4, CS1, CS2, CS3`).
- Trích dẫn SGK thật từ `SGKStore` (`data/chroma_db_v2/chroma.sqlite3` & `grounded_glossary.json`).
- Mọi câu `ESSAY_CODE` (18 câu phủ cả 3 chế độ `stdin_stdout`, `function_call`, `legacy_var_override`)
  đều có `1 visible_test` + `3 hidden_tests` + `ast_rubric_checks` + `dap_an_mau` + `verified_explanation`.
- Tự động chạy kiểm chứng 100% câu `ESSAY_CODE` bằng `AutoGrader`:
  (1) `dap_an_mau` đạt `status == "PASS"` và `raw_score == 1.0`.
  (2) Mã gian lận hardcode đáp án của test hiển thị bị bắt 100% với `gaming_suspected == True`
      và `raw_score <= 0.20`.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from student_module.config import (
    VALID_DIFFICULTIES,
    VALID_LESSONS,
    VALID_NLC_CODES,
    VALID_QUESTION_TYPES,
    load_config,
)
from student_module.data_access.question_vault import atomic_write_json
from student_module.data_access.sgk_store import SGKStore
from student_module.sandbox.auto_grader import AutoGrader
from student_module.schemas.models import CanonicalQuestion, SECRET_FIELD_NAMES
from student_module.schemas.normalizer import SchemaNormalizer

PRACTICE_SEED_NAMESPACE = "PY10_PRACTICE_SEED_2026_DISJOINT_V1"
DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parent / "seed_practice_pack.json"


def _sgk_citation_for(sgk_store: SGKStore, bai_hoc: str, keywords: list[str] | None = None) -> str:
    cue = sgk_store.get_conceptual_cue(bai_hoc, keywords=keywords or [])
    citation = str(cue.get("citation") or "").strip()
    if citation:
        return citation
    return f"SGK Tin học 10 KNTT, {bai_hoc}"


def _build_mcq_specs() -> list[dict[str, Any]]:
    """17 câu MCQ phủ 100% Bài 16–32 (chủ yếu NB và TH với ngữ liệu luyện tập riêng)."""
    return [
        {
            "id": "SEED_MCQ_B16_01",
            "blueprint_id": "SEED_B16_MCQ_01",
            "bai_hoc": "Bài 16",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["chế độ soạn thảo", "print"],
            "question_json": {
                "cau_hoi": "Trong môi trường lập trình Python, khi cần viết một chương trình nhiều dòng lệnh và lưu lại thành tệp có đuôi .py để chạy nhiều lần, học sinh nên sử dụng chế độ nào?",
                "A": "Chế độ gõ lệnh trực tiếp ngay sau dấu nhắc >>>",
                "B": "Chế độ soạn thảo (Script/Editor mode)",
                "C": "Chế độ trình duyệt web ngoại tuyến",
                "D": "Chế độ chỉ đọc không lưu tệp",
                "dap_an": "B",
                "giai_thich": "Chế độ soạn thảo cho phép viết nhiều câu lệnh, lưu thành tệp .py và chạy lại toàn bộ chương trình; chế độ trực tiếp >>> chỉ thích hợp thử nhanh từng lệnh đơn lẻ.",
            },
        },
        {
            "id": "SEED_MCQ_B17_01",
            "blueprint_id": "SEED_B17_MCQ_01",
            "bai_hoc": "Bài 17",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["tên biến", "từ khoá"],
            "question_json": {
                "cau_hoi": "Trong Python, tên biến nào sau đây là hợp lệ theo quy tắc đặt tên định danh?",
                "A": "2_diem_tin",
                "B": "for",
                "C": "diem_tb_hk1",
                "D": "tong-so",
                "dap_an": "C",
                "giai_thich": "Tên biến chỉ gồm chữ cái, chữ số và dấu gạch dưới (_), không bắt đầu bằng chữ số và không trùng từ khóa. Do đó 'diem_tb_hk1' hợp lệ; '2_diem_tin' bắt đầu bằng số, 'for' là từ khóa, 'tong-so' chứa dấu trừ.",
            },
        },
        {
            "id": "SEED_MCQ_B18_01",
            "blueprint_id": "SEED_B18_MCQ_01",
            "bai_hoc": "Bài 18",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["input", "type"],
            "question_json": {
                "cau_hoi": "Khi người dùng nhập số 2026 từ bàn phím cho câu lệnh `nam = input('Nhập năm: ')`, kết quả của lệnh `type(nam)` trong Python là gì?",
                "A": "<class 'int'>",
                "B": "<class 'float'>",
                "C": "<class 'str'>",
                "D": "<class 'bool'>",
                "dap_an": "C",
                "giai_thich": "Lệnh input() trong Python luôn trả về dữ liệu kiểu xâu kí tự (str) dù người dùng nhập các chữ số. Muốn chuyển sang số nguyên cần dùng int(input()).",
            },
        },
        {
            "id": "SEED_MCQ_B19_01",
            "blueprint_id": "SEED_B19_MCQ_01",
            "bai_hoc": "Bài 19",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["biểu thức lôgic", "if"],
            "question_json": {
                "cau_hoi": "Với `x = 14`, giá trị của biểu thức lôgic `(x % 2 == 0) and (x > 15 or x == 14)` trong Python là gì?",
                "A": "True",
                "B": "False",
                "C": "14",
                "D": "Báo lỗi cú pháp SyntaxError",
                "dap_an": "A",
                "giai_thich": "Ta có `14 % 2 == 0` là True; `14 > 15` là False nhưng `14 == 14` là True nên `(x > 15 or x == 14)` cho True. Kết hợp `True and True` cho kết quả True.",
            },
        },
        {
            "id": "SEED_MCQ_B20_01",
            "blueprint_id": "SEED_B20_MCQ_01",
            "bai_hoc": "Bài 20",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["for", "range"],
            "question_json": {
                "cau_hoi": "Vòng lặp `for k in range(3, 9):` sẽ lần lượt cho biến `k` nhận dãy giá trị nào sau đây?",
                "A": "3, 4, 5, 6, 7, 8, 9",
                "B": "3, 4, 5, 6, 7, 8",
                "C": "0, 1, 2, 3, 4, 5, 6, 7, 8",
                "D": "4, 5, 6, 7, 8, 9",
                "dap_an": "B",
                "giai_thich": "Lệnh range(start, stop) tạo vùng giá trị các số nguyên từ start đến stop - 1, vì vậy range(3, 9) sinh các giá trị 3, 4, 5, 6, 7, 8.",
            },
        },
        {
            "id": "SEED_MCQ_B21_01",
            "blueprint_id": "SEED_B21_MCQ_01",
            "bai_hoc": "Bài 21",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["while", "điều kiện"],
            "question_json": {
                "cau_hoi": "Câu lệnh lặp `while` trong Python thích hợp nhất cho bài toán nào sau đây?",
                "A": "In đúng 10 dòng lời chào đã biết trước số lần",
                "B": "Tính tổng bình phương các số từ 1 đến 20",
                "C": "Lặp lại việc nhập mật khẩu cho đến khi người dùng nhập đúng (chưa biết trước số lần thử)",
                "D": "Khai báo một biến số nguyên duy nhất",
                "dap_an": "C",
                "giai_thich": "Câu lệnh while là cấu trúc lặp với số lần chưa biết trước, khối lệnh tiếp tục lặp chừng nào biểu thức điều kiện còn nhận giá trị True.",
            },
        },
        {
            "id": "SEED_MCQ_B22_01",
            "blueprint_id": "SEED_B22_MCQ_01",
            "bai_hoc": "Bài 22",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["danh sách", "append"],
            "question_json": {
                "cau_hoi": "Cho danh sách `diem = [7.5, 8.0, 9.5, 6.5]`. Để bổ sung giá trị `10.0` vào cuối danh sách `diem`, lệnh nào sau đây là đúng?",
                "A": "diem.add(10.0)",
                "B": "diem.append(10.0)",
                "C": "append(diem, 10.0)",
                "D": "diem.push(10.0)",
                "dap_an": "B",
                "giai_thich": "Phương thức `<danh sách>.append(<phần tử>)` bổ sung một phần tử mới vào cuối danh sách trong Python.",
            },
        },
        {
            "id": "SEED_MCQ_B23_01",
            "blueprint_id": "SEED_B23_MCQ_01",
            "bai_hoc": "Bài 23",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["in", "del", "remove"],
            "question_json": {
                "cau_hoi": "Cho danh sách `ds = [12, 25, 37, 49]`. Sau khi thực hiện câu lệnh `del ds[1]`, danh sách `ds` có giá trị là gì?",
                "A": "[25, 37, 49]",
                "B": "[12, 37, 49]",
                "C": "[12, 25, 49]",
                "D": "[12, 25, 37]",
                "dap_an": "B",
                "giai_thich": "Chỉ số phần tử danh sách bắt đầu từ 0 nên `ds[1]` là phần tử 25. Lệnh `del ds[1]` xóa phần tử tại vị trí 1, còn lại [12, 37, 49].",
            },
        },
        {
            "id": "SEED_MCQ_B24_01",
            "blueprint_id": "SEED_B24_MCQ_01",
            "bai_hoc": "Bài 24",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["xâu kí tự", "len"],
            "question_json": {
                "cau_hoi": "Phát biểu nào sau đây là ĐÚNG về kiểu dữ liệu xâu kí tự (`str`) trong Python?",
                "A": "Có thể thay đổi trực tiếp một kí tự của xâu bằng lệnh `s[0] = 'A'`",
                "B": "Python có kiểu dữ liệu riêng `char` khác với `str` cho từng kí tự đơn",
                "C": "Xâu kí tự là bất biến, truy cập kí tự qua chỉ số từ 0 đến `len(s) - 1`",
                "D": "Hàm `len(s)` không đếm dấu cách nằm bên trong xâu kí tự",
                "dap_an": "C",
                "giai_thich": "Trong Python, xâu kí tự (`str`) là bất biến (không thể gán `s[0] = ...`), không có kiểu kí tự riêng, chỉ số chạy từ 0 đến `len(s) - 1`, và `len(s)` đếm cả dấu cách.",
            },
        },
        {
            "id": "SEED_MCQ_B25_01",
            "blueprint_id": "SEED_B25_MCQ_01",
            "bai_hoc": "Bài 25",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["find", "split", "join"],
            "question_json": {
                "cau_hoi": "Cho `s = 'Tin hoc 10'`. Khi gọi `s.find('Python')`, kết quả trả về là giá trị nào?",
                "A": "0",
                "B": "-1",
                "C": "False",
                "D": "Phát sinh lỗi ValueError",
                "dap_an": "B",
                "giai_thich": "Phương thức `find()` trả về chỉ số xuất hiện đầu tiên của xâu con; nếu không tìm thấy xâu con trong xâu mẹ thì trả về -1.",
            },
        },
        {
            "id": "SEED_MCQ_B26_01",
            "blueprint_id": "SEED_B26_MCQ_01",
            "bai_hoc": "Bài 26",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["hàm", "def", "return"],
            "question_json": {
                "cau_hoi": "Trong Python, từ khóa nào được dùng để bắt đầu khai báo một hàm tự định nghĩa?",
                "A": "function",
                "B": "define",
                "C": "def",
                "D": "proc",
                "dap_an": "C",
                "giai_thich": "Cú pháp định nghĩa hàm trong Python bắt đầu bằng từ khóa `def`: `def <tên hàm>(<tham số>): <khối lệnh>`.",
            },
        },
        {
            "id": "SEED_MCQ_B27_01",
            "blueprint_id": "SEED_B27_MCQ_01",
            "bai_hoc": "Bài 27",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["tham số", "đối số"],
            "question_json": {
                "cau_hoi": "Xét định nghĩa hàm `def tinh_chu_vi(dai, rong): return 2 * (dai + rong)` và lời gọi `kq = tinh_chu_vi(8, 5)`. Nhận định nào sau đây là đúng?",
                "A": "`dai`, `rong` là đối số; `8`, `5` là tham số",
                "B": "`dai`, `rong` là tham số; `8`, `5` là đối số",
                "C": "Cả `dai`, `rong` và `8`, `5` đều gọi là từ khóa",
                "D": "Lời gọi hàm phải đặt trước dòng định nghĩa hàm `def`",
                "dap_an": "B",
                "giai_thich": "Theo SGK Bài 27, `dai`, `rong` trong phần khai báo hàm là tham số (parameter), còn `8`, `5` truyền vào khi gọi hàm là đối số (argument).",
            },
        },
        {
            "id": "SEED_MCQ_B28_01",
            "blueprint_id": "SEED_B28_MCQ_01",
            "bai_hoc": "Bài 28",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["cục bộ", "toàn cục", "global"],
            "question_json": {
                "cau_hoi": "Để thay đổi giá trị của một biến đã khai báo bên ngoài hàm (biến toàn cục) từ bên trong thân hàm, ta cần dùng từ khóa nào trong hàm?",
                "A": "local",
                "B": "extern",
                "C": "global",
                "D": "public",
                "dap_an": "C",
                "giai_thich": "Trong Python, muốn gán/thay đổi giá trị của biến toàn cục bên trong hàm cần khai báo lại tên biến đó với từ khóa `global`.",
            },
        },
        {
            "id": "SEED_MCQ_B29_01",
            "blueprint_id": "SEED_B29_MCQ_01",
            "bai_hoc": "Bài 29",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["SyntaxError", "ngoại lệ", "IndexError"],
            "question_json": {
                "cau_hoi": "Cho `a = [10, 20, 30]`. Khi chương trình chạy câu lệnh `print(a[5])`, Python sẽ thông báo loại lỗi ngoại lệ nào?",
                "A": "SyntaxError",
                "B": "ZeroDivisionError",
                "C": "IndexError",
                "D": "NameError",
                "dap_an": "C",
                "giai_thich": "Danh sách `a` chỉ có chỉ số hợp lệ 0, 1, 2; truy cập `a[5]` vượt ngoài phạm vi chỉ số nên phát sinh ngoại lệ `IndexError`.",
            },
        },
        {
            "id": "SEED_MCQ_B30_01",
            "blueprint_id": "SEED_B30_MCQ_01",
            "bai_hoc": "Bài 30",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["lỗi lôgic", "kiểm thử", "vùng biên"],
            "question_json": {
                "cau_hoi": "Khi kiểm thử một chương trình phân loại điểm đạt từ 5.0 trở lên, nhóm dữ liệu test nào giúp phát hiện sớm nhất lỗi nhầm dấu `>` thành `>=`?",
                "A": "Chỉ thử một bộ dữ liệu có điểm 9.5",
                "B": "Thử các giá trị vùng biên như 4.9, 5.0 và 5.1",
                "C": "Chỉ kiểm tra xem chương trình có thiếu dấu hai chấm hay không",
                "D": "Chỉ đổi tên các biến trong chương trình",
                "dap_an": "B",
                "giai_thich": "Kiểm thử bằng dữ liệu vùng biên (như 5.0 và các giá trị sát biên 4.9, 5.1) là kỹ thuật quan trọng nhất để phát hiện lỗi lôgic ở điều kiện so sánh.",
            },
        },
        {
            "id": "SEED_MCQ_B31_01",
            "blueprint_id": "SEED_B31_MCQ_01",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "MCQ",
            "muc_do": "TH",
            "keywords": ["tìm kiếm", "thực hành"],
            "question_json": {
                "cau_hoi": "Trong thuật toán tìm kiếm tuần tự một giá trị `x` trong danh sách `A` gồm `n` phần tử, nếu `x` không xuất hiện trong `A` thì vòng lặp cần so sánh bao nhiêu phần tử?",
                "A": "Chỉ 1 phần tử đầu tiên",
                "B": "Đúng một nửa danh sách",
                "C": "Toàn bộ `n` phần tử của danh sách",
                "D": "Không cần so sánh phần tử nào",
                "dap_an": "C",
                "giai_thich": "Khi `x` không có trong danh sách, tìm kiếm tuần tự phải duyệt qua tất cả `n` phần tử rồi mới kết luận không tìm thấy.",
            },
        },
        {
            "id": "SEED_MCQ_B32_01",
            "blueprint_id": "SEED_B32_MCQ_01",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "MCQ",
            "muc_do": "TH",
            "keywords": ["sắp xếp", "mô đun"],
            "question_json": {
                "cau_hoi": "Lợi ích quan trọng nhất của việc chia bài toán lập trình lớn thành các hàm (chương trình con) độc lập khi hoàn thiện ứng dụng Python là gì?",
                "A": "Giúp bỏ qua hoàn toàn bước kiểm thử dữ liệu biên",
                "B": "Giúp mã nguồn rõ ràng, dễ kiểm thử từng phần, dễ sửa lỗi và tái sử dụng",
                "C": "Giúp Python tự động sửa mọi lỗi lôgic mà không cần lập trình viên",
                "D": "Cho phép đặt tên biến trùng với các từ khóa `if`, `for`, `def`",
                "dap_an": "B",
                "giai_thich": "Thiết kế mô-đun theo hàm giúp chia nhỏ bài toán, dễ đọc hiểu, dễ kiểm thử độc lập từng chức năng và tái sử dụng mã hiệu quả.",
            },
        },
    ]


def _build_true_false_specs() -> list[dict[str, Any]]:
    """11 câu TRUE_FALSE (4 ý a,b,c,d; phân bố Đúng/Sai tự nhiên, không dùng mẫu giả T/F/T/F)."""
    return [
        {
            "id": "SEED_TF_B16_01",
            "blueprint_id": "SEED_B16_TF_01",
            "bai_hoc": "Bài 16",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["print", "biểu thức"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn lệnh Python sau:\n```python\nprint(17 // 5)\nprint(17 % 5)\nprint(2 ** 3)\n```",
                "a": {
                    "menh_de": "Dòng lệnh đầu tiên in ra kết quả là 3.",
                    "dap_an": True,
                    "giai_thich": "Phép chia lấy phần nguyên `17 // 5` cho kết quả 3.",
                },
                "b": {
                    "menh_de": "Dòng lệnh thứ hai in ra kết quả là 2.",
                    "dap_an": True,
                    "giai_thich": "Phép chia lấy phần dư `17 % 5` cho kết quả 2.",
                },
                "c": {
                    "menh_de": "Dòng lệnh thứ ba tính phép nhân 2 * 3 nên in ra 6.",
                    "dap_an": False,
                    "giai_thich": "Toán tử `**` là phép lũy thừa nên `2 ** 3` cho kết quả 8, không phải 6.",
                },
                "d": {
                    "menh_de": "Cả ba câu lệnh `print()` đều xuất kết quả trên cùng một dòng duy nhất.",
                    "dap_an": False,
                    "giai_thich": "Mặc định mỗi câu lệnh `print()` kết thúc bằng kí tự xuống dòng `\\n`, nên kết quả in trên 3 dòng khác nhau.",
                },
            },
        },
        {
            "id": "SEED_TF_B18_01",
            "blueprint_id": "SEED_B18_TF_01",
            "bai_hoc": "Bài 18",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["input", "int", "float", "type"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn chương trình nhập tuổi và điểm trung bình:\n```python\ntuoi = input()\ndiem = float(input())\n```",
                "a": {
                    "menh_de": "Nếu người dùng nhập `16` cho dòng đầu, biểu thức `type(tuoi) == str` cho giá trị True.",
                    "dap_an": True,
                    "giai_thich": "`input()` luôn trả về `str` nên `type(tuoi)` là `str`.",
                },
                "b": {
                    "menh_de": "Nếu người dùng nhập `8.5` cho dòng hai, biến `diem` có kiểu `float`.",
                    "dap_an": True,
                    "giai_thich": "Hàm `float()` chuyển xâu `'8.5'` thành số thực `8.5`.",
                },
                "c": {
                    "menh_de": "Có thể thực hiện ngay phép tính `tuoi + 1` mà không cần chuyển kiểu `int(tuoi)`.",
                    "dap_an": False,
                    "giai_thich": "Cộng `str` với `int` sẽ phát sinh ngoại lệ `TypeError`.",
                },
                "d": {
                    "menh_de": "Nếu người dùng nhập `9` cho dòng hai thì `float('9')` vẫn chạy thành công và cho `9.0`.",
                    "dap_an": True,
                    "giai_thich": "Chuỗi số nguyên `'9'` chuyển đổi hợp lệ sang số thực `9.0` qua `float()`.",
                },
            },
        },
        {
            "id": "SEED_TF_B19_01",
            "blueprint_id": "SEED_B19_TF_01",
            "bai_hoc": "Bài 19",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["if", "elif", "rẽ nhánh"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn lệnh xếp loại điểm kiểm tra `d`:\n```python\nif d >= 8:\n    loai = 'Gioi'\nelif d >= 6.5:\n    loai = 'Kha'\nelse:\n    loai = 'Dat'\n```",
                "a": {
                    "menh_de": "Khi `d = 8.0`, biến `loai` nhận giá trị `'Gioi'` và chương trình bỏ qua các nhánh `elif`, `else` phía sau.",
                    "dap_an": True,
                    "giai_thich": "Nhánh `d >= 8` đúng nên thực hiện `loai = 'Gioi'` và thoát khối rẽ nhánh.",
                },
                "b": {
                    "menh_de": "Khi `d = 6.5`, biến `loai` nhận giá trị `'Dat'`.",
                    "dap_an": False,
                    "giai_thich": "Với `d = 6.5`, `d >= 8` sai nhưng `d >= 6.5` đúng nên `loai` nhận `'Kha'`.",
                },
                "c": {
                    "menh_de": "Nếu thay `elif d >= 6.5:` bằng một câu lệnh `if d >= 6.5:` độc lập, kết quả khi `d = 9` sẽ bị ghi đè thành `'Kha'`.",
                    "dap_an": True,
                    "giai_thich": "Vì `9 >= 6.5` cũng đúng nên câu lệnh `if` độc lập thứ hai sẽ thực thi và ghi đè `loai` thành `'Kha'`.",
                },
                "d": {
                    "menh_de": "Trong Python, dấu hai chấm `:` sau điều kiện `if` có thể bỏ qua nếu thụt lề đúng 4 dấu cách.",
                    "dap_an": False,
                    "giai_thich": "Thiếu dấu `:` sau điều kiện `if`/`elif`/`else` luôn gây `SyntaxError`.",
                },
            },
        },
        {
            "id": "SEED_TF_B20_01",
            "blueprint_id": "SEED_B20_TF_01",
            "bai_hoc": "Bài 20",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["for", "range"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn mã đếm số chẵn:\n```python\ndem = 0\nfor i in range(1, 10):\n    if i % 2 == 0:\n        dem = dem + 1\n```",
                "a": {
                    "menh_de": "Vòng lặp thực hiện đúng 9 lượt ứng với `i` từ 1 đến 9.",
                    "dap_an": True,
                    "giai_thich": "`range(1, 10)` gồm 9 số nguyên: 1, 2, 3, 4, 5, 6, 7, 8, 9.",
                },
                "b": {
                    "menh_de": "Sau khi vòng lặp kết thúc, giá trị của `dem` bằng 5.",
                    "dap_an": False,
                    "giai_thich": "Các số chẵn trong đoạn 1..9 là 2, 4, 6, 8 (gồm 4 số) nên `dem == 4`.",
                },
                "c": {
                    "menh_de": "Số 10 không được kiểm tra trong vòng lặp trên.",
                    "dap_an": True,
                    "giai_thich": "Tham số `stop = 10` không nằm trong vùng giá trị của `range(1, 10)`.",
                },
                "d": {
                    "menh_de": "Nếu đặt lệnh `dem = 0` vào bên trong thân vòng `for`, giá trị cuối cùng của `dem` vẫn bằng 4.",
                    "dap_an": False,
                    "giai_thich": "Đặt `dem = 0` trong vòng lặp khiến `dem` bị xóa về 0 ở mỗi lượt chạy, kết quả cuối cùng sẽ sai (bằng 0 vì `i = 9` lẻ).",
                },
            },
        },
        {
            "id": "SEED_TF_B22_01",
            "blueprint_id": "SEED_B22_TF_01",
            "bai_hoc": "Bài 22",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["list", "chỉ số", "append"],
            "question_json": {
                "cau_hoi_chung": "Cho danh sách `A = [4, 7, 11, 15]` và thực hiện lần lượt:\n```python\nA[1] = 9\nA.append(20)\n```",
                "a": {
                    "menh_de": "Độ dài mới của danh sách `A` là 5.",
                    "dap_an": True,
                    "giai_thich": "Ban đầu có 4 phần tử, thêm 1 phần tử bằng `append(20)` nên `len(A) == 5`.",
                },
                "b": {
                    "menh_de": "Phần tử `A[0]` bị đổi thành 9 sau lệnh `A[1] = 9`.",
                    "dap_an": False,
                    "giai_thich": "Chỉ số bắt đầu từ 0 nên `A[1]` là phần tử thứ hai (7 -> 9), còn `A[0]` vẫn là 4.",
                },
                "c": {
                    "menh_de": "Phần tử cuối cùng `A[len(A) - 1]` có giá trị là 20.",
                    "dap_an": True,
                    "giai_thich": "`append(20)` đưa 20 vào cuối danh sách tại chỉ số `len(A) - 1 = 4`.",
                },
                "d": {
                    "menh_de": "Danh sách trong Python có thể thay đổi trực tiếp giá trị phần tử theo chỉ số.",
                    "dap_an": True,
                    "giai_thich": "Kiểu `list` là khả biến (mutable), cho phép gán lại `A[i] = ...`.",
                },
            },
        },
        {
            "id": "SEED_TF_B24_01",
            "blueprint_id": "SEED_B24_TF_01",
            "bai_hoc": "Bài 24",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["str", "xâu kí tự", "in"],
            "question_json": {
                "cau_hoi_chung": "Cho xâu kí tự `s = 'Python 10'`.",
                "a": {
                    "menh_de": "Giá trị của `len(s)` bằng 8.",
                    "dap_an": False,
                    "giai_thich": "Xâu `'Python 10'` gồm 6 chữ cái + 1 dấu cách + 2 chữ số = 9 kí tự.",
                },
                "b": {
                    "menh_de": "Biểu thức `'tho' in s` trả về giá trị True.",
                    "dap_an": True,
                    "giai_thich": "`'tho'` là xâu con liên tiếp trong `'Python 10'` nên toán tử `in` cho True.",
                },
                "c": {
                    "menh_de": "Biểu thức `'python' in s` trả về giá trị False do Python phân biệt chữ hoa và chữ thường.",
                    "dap_an": True,
                    "giai_thich": "Trong `'Python 10'`, chữ `'P'` viết hoa nên `'python'` không khớp.",
                },
                "d": {
                    "menh_de": "Kí tự `s[0]` có giá trị là `'P'`.",
                    "dap_an": True,
                    "giai_thich": "Chỉ số đầu tiên của xâu là 0 tương ứng kí tự `'P'`.",
                },
            },
        },
        {
            "id": "SEED_TF_B26_01",
            "blueprint_id": "SEED_B26_TF_01",
            "bai_hoc": "Bài 26",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "VD",
            "keywords": ["def", "return", "hàm"],
            "question_json": {
                "cau_hoi_chung": "Xét hai hàm Python sau:\n```python\ndef f1(x):\n    print(x * 2)\n\ndef f2(x):\n    return x * 2\n```",
                "a": {
                    "menh_de": "Khi thực hiện `a = f2(6)`, biến `a` nhận giá trị số nguyên `12`.",
                    "dap_an": True,
                    "giai_thich": "Hàm `f2` có câu lệnh `return x * 2` nên trả về giá trị `12` cho biến `a`.",
                },
                "b": {
                    "menh_de": "Khi thực hiện `b = f1(6)`, biến `b` nhận giá trị số nguyên `12`.",
                    "dap_an": False,
                    "giai_thich": "Hàm `f1` chỉ in ra màn hình mà không có `return`, nên giá trị trả về là `None`.",
                },
                "c": {
                    "menh_de": "Biểu thức `f2(4) + f2(5)` cho kết quả bằng 18.",
                    "dap_an": True,
                    "giai_thich": "`f2(4)` trả về 8 và `f2(5)` trả về 10, tổng bằng 18.",
                },
                "d": {
                    "menh_de": "Một hàm trong Python bắt buộc phải có ít nhất một lệnh `print()` mới chạy được.",
                    "dap_an": False,
                    "giai_thich": "Hàm hoàn toàn không bắt buộc dùng `print()`; nhiều hàm chỉ tính toán và trả về kết quả bằng `return`.",
                },
            },
        },
        {
            "id": "SEED_TF_B28_01",
            "blueprint_id": "SEED_B28_TF_01",
            "bai_hoc": "Bài 28",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "VD",
            "keywords": ["global", "biến cục bộ", "biến toàn cục"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn chương trình về phạm vi biến:\n```python\nn = 10\ndef doi_gia_tri():\n    n = 25\n    return n\n\nkq = doi_gia_tri()\n```",
                "a": {
                    "menh_de": "Biến `n` được gán `n = 25` bên trong hàm là biến cục bộ của hàm `doi_gia_tri`.",
                    "dap_an": True,
                    "giai_thich": "Không có khai báo `global n`, lệnh gán `n = 25` tạo một biến cục bộ riêng bên trong hàm.",
                },
                "b": {
                    "menh_de": "Sau khi gọi hàm, biến `n` ở bên ngoài hàm vẫn giữ giá trị là `10`.",
                    "dap_an": True,
                    "giai_thich": "Biến toàn cục `n = 10` không bị ảnh hưởng bởi biến cục bộ cùng tên trong hàm.",
                },
                "c": {
                    "menh_de": "Biến `kq` nhận giá trị là `10`.",
                    "dap_an": False,
                    "giai_thich": "Hàm trả về biến cục bộ `n` có giá trị `25`, nên `kq == 25`.",
                },
                "d": {
                    "menh_de": "Nếu thêm dòng `global n` ở đầu thân hàm `doi_gia_tri`, biến `n` bên ngoài sẽ đổi thành `25`.",
                    "dap_an": True,
                    "giai_thich": "Từ khóa `global n` cho phép hàm tác động trực tiếp lên biến toàn cục `n`.",
                },
            },
        },
        {
            "id": "SEED_TF_B29_01",
            "blueprint_id": "SEED_B29_TF_01",
            "bai_hoc": "Bài 29",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["SyntaxError", "ZeroDivisionError", "ValueError"],
            "question_json": {
                "cau_hoi_chung": "Xét việc phân loại lỗi trong chương trình Python theo SGK Tin học 10:",
                "a": {
                    "menh_de": "Viết thiếu dấu hai chấm `:` ở cuối dòng `for i in range(5)` là lỗi cú pháp (`SyntaxError`).",
                    "dap_an": True,
                    "giai_thich": "Vi phạm quy tắc cấu trúc câu lệnh Python là lỗi cú pháp `SyntaxError`.",
                },
                "b": {
                    "menh_de": "Thực hiện `int('abc')` khi chương trình đang chạy sẽ gây ngoại lệ `ValueError`.",
                    "dap_an": True,
                    "giai_thich": "Xâu `'abc'` không biểu diễn số nguyên hợp lệ nên `int('abc')` sinh `ValueError`.",
                },
                "c": {
                    "menh_de": "Chia một số cho 0 (`10 / 0`) là lỗi cú pháp phát hiện trước khi chạy chương trình.",
                    "dap_an": False,
                    "giai_thich": "`10 / 0` đúng cú pháp Python nhưng phát sinh lỗi ngoại lệ `ZeroDivisionError` trong lúc chạy.",
                },
                "d": {
                    "menh_de": "Lỗi lôgic luôn khiến Python dừng đột ngột và in thông báo lỗi đỏ.",
                    "dap_an": False,
                    "giai_thich": "Chương trình có lỗi lôgic vẫn chạy kết thúc bình thường không báo mã lỗi, nhưng cho kết quả sai so với yêu cầu bài toán.",
                },
            },
        },
        {
            "id": "SEED_TF_B31_01",
            "blueprint_id": "SEED_B31_TF_01",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "VD",
            "keywords": ["tìm kiếm", "danh sách", "thực hành"],
            "question_json": {
                "cau_hoi_chung": "Xét hàm tìm vị trí đầu tiên của phần tử `x` trong danh sách `ds`:\n```python\ndef tim_vi_tri(ds, x):\n    for i in range(len(ds)):\n        if ds[i] == x:\n            return i\n    return -1\n```",
                "a": {
                    "menh_de": "Với `ds = [5, 8, 5, 2]` và `x = 5`, hàm trả về `0`.",
                    "dap_an": True,
                    "giai_thich": "Gặp `ds[0] == 5` đầu tiên, lệnh `return 0` kết thúc hàm ngay lập tức.",
                },
                "b": {
                    "menh_de": "Với `ds = [5, 8, 5, 2]` và `x = 9`, hàm trả về `-1`.",
                    "dap_an": True,
                    "giai_thich": "Duyệt hết danh sách không thấy `9`, hàm thực hiện `return -1`.",
                },
                "c": {
                    "menh_de": "Nếu danh sách `ds` rỗng (`[]`), hàm sẽ báo lỗi `IndexError`.",
                    "dap_an": False,
                    "giai_thich": "Với `ds = []`, `range(0)` rỗng nên vòng `for` không chạy lượt nào và hàm trả về an toàn `-1`.",
                },
                "d": {
                    "menh_de": "Đặt câu lệnh `return -1` thụt vào bên trong nhánh `else` của `if` sẽ làm hàm dừng sai ngay ở lượt kiểm tra đầu tiên.",
                    "dap_an": True,
                    "giai_thich": "Nếu `ds[0] != x` mà trả về `-1` ngay trong `else`, hàm sẽ không kiểm tra các phần tử còn lại.",
                },
            },
        },
        {
            "id": "SEED_TF_B32_01",
            "blueprint_id": "SEED_B32_TF_01",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "VD",
            "keywords": ["sắp xếp", "thuật toán", "ôn tập"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn mã sắp xếp tăng dần danh sách `a` bằng cách đổi chỗ các cặp nghịch thế:\n```python\nn = len(a)\nfor i in range(n - 1):\n    for j in range(i + 1, n):\n        if a[i] > a[j]:\n            a[i], a[j] = a[j], a[i]\n```",
                "a": {
                    "menh_de": "Sau khi kết thúc lượt đầu tiên (`i = 0`), phần tử nhỏ nhất của danh sách chắc chắn nằm tại `a[0]`.",
                    "dap_an": True,
                    "giai_thich": "Tại `i = 0`, `a[0]` được so sánh với mọi `a[j]` (`j >= 1`) và đổi chỗ bất cứ khi nào có phần tử nhỏ hơn.",
                },
                "b": {
                    "menh_de": "Để đổi sang sắp xếp giảm dần, chỉ cần đổi điều kiện `a[i] > a[j]` thành `a[i] < a[j]`.",
                    "dap_an": True,
                    "giai_thich": "Đổi chiều so sánh thành `<` sẽ đưa phần tử lớn hơn về trước.",
                },
                "c": {
                    "menh_de": "Lệnh `a[i], a[j] = a[j], a[i]` cần thêm một biến tạm thứ ba thì mới hoán đổi đúng trong Python.",
                    "dap_an": False,
                    "giai_thich": "Python hỗ trợ gán đồng thời (tuple unpacking) nên `a[i], a[j] = a[j], a[i]` hoán đổi chính xác không cần biến tạm.",
                },
                "d": {
                    "menh_de": "Với danh sách `a = [9, 3, 6]`, tổng số lần so sánh của điều kiện `if` là 3.",
                    "dap_an": True,
                    "giai_thich": "Với `n = 3`, các cặp `(i, j)` là `(0, 1)`, `(0, 2)`, `(1, 2)` — đúng 3 lần so sánh.",
                },
            },
        },
    ]


def _build_short_answer_specs() -> list[dict[str, Any]]:
    """11 câu SHORT_ANSWER (kết quả tính toán/đọc hiểu mã nguồn rõ ràng, duy nhất)."""
    return [
        {
            "id": "SEED_SA_B17_01",
            "blueprint_id": "SEED_B17_SA_01",
            "bai_hoc": "Bài 17",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["biến", "lệnh gán"],
            "question_json": {
                "cau_hoi": "Cho đoạn lệnh Python:\n```python\na = 6\nb = 4\na = a + b\nb = a - b\nprint(a * b)\n```\nGiá trị in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "60",
                "giai_thich": "Sau `a = a + b`, `a = 10`. Tiếp theo `b = a - b = 10 - 4 = 6`. Vậy `a * b = 10 * 6 = 60`.",
            },
        },
        {
            "id": "SEED_SA_B19_01",
            "blueprint_id": "SEED_B19_SA_01",
            "bai_hoc": "Bài 19",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["if", "rẽ nhánh"],
            "question_json": {
                "cau_hoi": "Cho đoạn mã Python:\n```python\nx = 23\nif x % 5 == 0:\n    kq = x // 5\nelif x % 5 >= 3:\n    kq = x // 5 + 1\nelse:\n    kq = x // 5 - 1\nprint(kq)\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "5",
                "giai_thich": "Ta có `23 % 5 = 3` (khác 0 nhưng `>= 3`), nên nhánh `elif` chạy: `kq = 23 // 5 + 1 = 4 + 1 = 5`.",
            },
        },
        {
            "id": "SEED_SA_B20_01",
            "blueprint_id": "SEED_B20_SA_01",
            "bai_hoc": "Bài 20",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["for", "range"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình:\n```python\ntong = 0\nfor i in range(2, 11, 2):\n    tong = tong + i\nprint(tong)\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "30",
                "giai_thich": "`range(2, 11, 2)` gồm các số 2, 4, 6, 8, 10. Tổng `2 + 4 + 6 + 8 + 10 = 30`.",
            },
        },
        {
            "id": "SEED_SA_B21_01",
            "blueprint_id": "SEED_B21_SA_01",
            "bai_hoc": "Bài 21",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["while", "lặp"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình:\n```python\nn = 1\ndem = 0\nwhile n < 25:\n    n = n * 2\n    dem = dem + 1\nprint(dem)\n```\nGiá trị của `dem` in ra là bao nhiêu?",
                "dap_an_ngan": "5",
                "giai_thich": "`n` lần lượt biến đổi: 1 -> 2 (dem=1) -> 4 (2) -> 8 (3) -> 16 (4) -> 32 (5). Khi `n = 32 >= 25`, vòng lặp dừng và in `5`.",
            },
        },
        {
            "id": "SEED_SA_B23_01",
            "blueprint_id": "SEED_B23_SA_01",
            "bai_hoc": "Bài 23",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["del", "in", "danh sách"],
            "question_json": {
                "cau_hoi": "Cho đoạn lệnh:\n```python\nds = [3, 6, 9, 12, 15]\ndel ds[2]\nds.append(4)\nprint(sum(ds))\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "37",
                "giai_thich": "Xóa `ds[2]` (giá trị 9) còn `[3, 6, 12, 15]`, thêm `4` thành `[3, 6, 12, 15, 4]`. Tổng `3 + 6 + 12 + 15 + 4 = 40`? Khoan: 3+6=9, 9+12=21, 21+15=36, 36+4=40!",
            },
        },
        {
            "id": "SEED_SA_B25_01",
            "blueprint_id": "SEED_B25_SA_01",
            "bai_hoc": "Bài 25",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["split", "join", "find"],
            "question_json": {
                "cau_hoi": "Cho đoạn lệnh xử lý xâu:\n```python\ns = 'lap trinh python lop 10'\ntu = s.split()\nprint(len(tu))\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "5",
                "giai_thich": "`s.split()` tách xâu thành 5 từ `['lap', 'trinh', 'python', 'lop', '10']`, do đó `len(tu) == 5`.",
            },
        },
        {
            "id": "SEED_SA_B27_01",
            "blueprint_id": "SEED_B27_SA_01",
            "bai_hoc": "Bài 27",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["tham số", "đối số", "hàm"],
            "question_json": {
                "cau_hoi": "Cho hàm và lời gọi:\n```python\ndef tinh(a, b, c):\n    return a * b - c\n\nprint(tinh(4, 7, 5))\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "23",
                "giai_thich": "Truyền đúng thứ tự đối số `a = 4, b = 7, c = 5`, hàm trả về `4 * 7 - 5 = 23`.",
            },
        },
        {
            "id": "SEED_SA_B28_01",
            "blueprint_id": "SEED_B28_SA_01",
            "bai_hoc": "Bài 28",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "VD",
            "keywords": ["global", "phạm vi biến"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình:\n```python\ntong = 5\ndef tang(k):\n    global tong\n    tong = tong + k\n\ntang(7)\ntang(4)\nprint(tong)\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "16",
                "giai_thich": "Vì có `global tong`, lần gọi `tang(7)` đổi `tong` thành 12, lần gọi `tang(4)` đổi `tong` thành 16.",
            },
        },
        {
            "id": "SEED_SA_B30_01",
            "blueprint_id": "SEED_B30_SA_01",
            "bai_hoc": "Bài 30",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["lỗi lôgic", "kiểm thử"],
            "question_json": {
                "cau_hoi": "Một học sinh viết hàm tính tổng các số từ 1 đến `n` nhưng bị lỗi biên như sau:\n```python\ndef tong_den(n):\n    s = 0\n    for i in range(1, n):\n        s = s + i\n    return s\n```\nKhi chạy thử `print(tong_den(5))`, chương trình đang in ra kết quả sai là bao nhiêu?",
                "dap_an_ngan": "10",
                "giai_thich": "Do viết `range(1, n)` thay vì `range(1, n + 1)`, vòng lặp chỉ cộng `1 + 2 + 3 + 4 = 10` (thiếu số 5).",
            },
        },
        {
            "id": "SEED_SA_B31_01",
            "blueprint_id": "SEED_B31_SA_01",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "VD",
            "keywords": ["tìm kiếm", "đếm"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình thống kê:\n```python\ndiem = [6, 8, 9, 5, 10, 7, 8]\ndem = 0\nfor x in diem:\n    if x >= 8:\n        dem += 1\nprint(dem)\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "4",
                "giai_thich": "Các phần tử `>= 8` trong danh sách là `8, 9, 10, 8` gồm 4 phần tử.",
            },
        },
        {
            "id": "SEED_SA_B32_01",
            "blueprint_id": "SEED_B32_SA_01",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "VD",
            "keywords": ["ôn tập", "xâu", "danh sách"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình:\n```python\nchuoi = '12,15,8,20'\nds = [int(x) for x in chuoi.split(',')]\nprint(max(ds) - min(ds))\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "12",
                "giai_thich": "Danh sách số nguyên thu được là `[12, 15, 8, 20]`. Hiệu giữa lớn nhất và nhỏ nhất là `20 - 8 = 12`.",
            },
        },
    ]


def _fix_sa_b23_answer(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Đảm bảo chính xác 100% đáp án tính tay câu SEED_SA_B23_01 (3+6+12+15+4 = 40)."""
    for item in specs:
        if item["id"] == "SEED_SA_B23_01":
            item["question_json"]["dap_an_ngan"] = "40"
            item["question_json"]["giai_thich"] = (
                "Xóa `ds[2]` (giá trị 9) còn `[3, 6, 12, 15]`, thêm `4` thành `[3, 6, 12, 15, 4]`. "
                "Tổng `3 + 6 + 12 + 15 + 4 = 40`."
            )
    return specs


def _build_essay_code_specs() -> list[dict[str, Any]]:
    """
    18 câu ESSAY_CODE phủ 100% Bài 16–32 (mỗi bài >= 1 câu) và đủ cả 3 chế độ chấm:
    - 10 câu `stdin_stdout`
    - 4 câu `function_call`
    - 4 câu `legacy_var_override`
    Mọi câu đều có 1 visible_test + 3 hidden_tests (mọi hidden output khác visible output để
    chặn tuyệt đối gian lận hardcode!).
    """
    return [
        # Bài 16 - stdin_stdout (NB)
        {
            "id": "SEED_EC_B16_01",
            "blueprint_id": "SEED_B16_EC_01",
            "bai_hoc": "Bài 16",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "NB",
            "grading_mode": "stdin_stdout",
            "keywords": ["print", "biểu thức"],
            "question_json": {
                "tinh_huong": "Một cửa hàng văn phòng phẩm cần tính nhanh tổng số lượng và tổng tiền đơn giản từ hai số nguyên nhập vào.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập hai số nguyên `a` và `b` (mỗi số trên một dòng) rồi in ra trên 2 dòng lần lượt: tổng `a + b` và tích `a * b`.",
                "dap_an_mau": "a = int(input())\nb = int(input())\nprint(a + b)\nprint(a * b)\n",
                "giai_thich": "Đọc hai số nguyên bằng `int(input())`, sau đó dùng hai lệnh `print()` in tổng và tích trên hai dòng riêng biệt.",
                "tieu_chi_cham_diem": [
                    "Đọc đúng hai số nguyên từ bàn phím bằng input() và int() (0.3đ)",
                    "Tính và in chính xác tổng và tích trên 2 dòng (0.5đ)",
                    "Vượt qua các bộ kiểm thử ẩn kể cả số 0 và số âm (0.2đ)",
                ],
                "ast_rubric_checks": {"require_input": True, "require_calls": ["print"]},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "4\n7\n", "expected_stdout": "11\n28", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "0\n9\n", "expected_stdout": "9\n0", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "stdin": "-5\n6\n", "expected_stdout": "1\n-30", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "stdin": "12\n15\n", "expected_stdout": "27\n180", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 17 - stdin_stdout with float_tol (TH)
        {
            "id": "SEED_EC_B17_01",
            "blueprint_id": "SEED_B17_EC_01",
            "bai_hoc": "Bài 17",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "stdin_stdout",
            "keywords": ["biến", "lệnh gán"],
            "question_json": {
                "tinh_huong": "Một lớp học cần tính chu vi và diện tích bảng tin hình chữ nhật có chiều dài `dai` và chiều rộng `rong` (đơn vị mét).",
                "yeu_cau_hoc_sinh": "Nhập hai số thực `dai` và `rong` (mỗi số một dòng). Dùng biến `chu_vi` và `dien_tich` để tính và in trên 1 dòng cách nhau bởi dấu cách: chu vi trước, diện tích sau.",
                "dap_an_mau": "dai = float(input())\nrong = float(input())\nchu_vi = 2 * (dai + rong)\ndien_tich = dai * rong\nprint(chu_vi, dien_tich)\n",
                "giai_thich": "Chuyển đổi dữ liệu nhập sang `float`, tính `chu_vi = 2 * (dai + rong)` và `dien_tich = dai * rong`, rồi in ra trên cùng một dòng.",
                "tieu_chi_cham_diem": [
                    "Khai báo và gán đúng biến chiều dài, chiều rộng (0.3đ)",
                    "Tính chính xác chu vi và diện tích (0.5đ)",
                    "Đạt chính xác trên dữ liệu số thực ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {"require_input": True, "min_stmt_count": 3},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "5.0\n3.0\n", "expected_stdout": "16.0 15.0", "match_mode": "float_tol"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "4.5\n2.0\n", "expected_stdout": "13.0 9.0", "match_mode": "float_tol"},
                    {"name": "hidden_2", "stdin": "10.2\n5.5\n", "expected_stdout": "31.4 56.1", "match_mode": "float_tol"},
                    {"name": "hidden_3", "stdin": "1.5\n1.5\n", "expected_stdout": "6.0 2.25", "match_mode": "float_tol"},
                ],
            },
        },
        # Bài 18 - stdin_stdout (TH)
        {
            "id": "SEED_EC_B18_01",
            "blueprint_id": "SEED_B18_EC_01",
            "bai_hoc": "Bài 18",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "stdin_stdout",
            "keywords": ["input", "float", "chuyển kiểu"],
            "question_json": {
                "tinh_huong": "Trạm thời tiết tự động đọc nhiệt độ theo độ C (`c`) và cần đổi sang độ F theo công thức `f = c * 9 / 5 + 32`.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập một số thực `c` từ bàn phím, tính nhiệt độ độ F tương ứng và in ra làm tròn đến 1 chữ số thập phân (dùng `round(f, 1)`).",
                "dap_an_mau": "c = float(input())\nf = c * 9 / 5 + 32\nprint(round(f, 1))\n",
                "giai_thich": "Dùng `float(input())` để đọc số thực `c`, áp dụng công thức `c * 9 / 5 + 32` và làm tròn 1 chữ số thập phân bằng `round(f, 1)`.",
                "tieu_chi_cham_diem": [
                    "Đọc và chuyển đổi sang kiểu số thực float() (0.3đ)",
                    "Áp dụng đúng công thức quy đổi sang độ F (0.5đ)",
                    "Làm tròn chính xác trên cả nhiệt độ âm và biên 0 độ (0.2đ)",
                ],
                "ast_rubric_checks": {"require_input": True, "require_calls": ["float"]},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "25\n", "expected_stdout": "77.0", "match_mode": "float_tol"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "0\n", "expected_stdout": "32.0", "match_mode": "float_tol"},
                    {"name": "hidden_2", "stdin": "-10\n", "expected_stdout": "14.0", "match_mode": "float_tol"},
                    {"name": "hidden_3", "stdin": "37.5\n", "expected_stdout": "99.5", "match_mode": "float_tol"},
                ],
            },
        },
        # Bài 19 - stdin_stdout (VD)
        {
            "id": "SEED_EC_B19_01",
            "blueprint_id": "SEED_B19_EC_01",
            "bai_hoc": "Bài 19",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "stdin_stdout",
            "keywords": ["if", "elif", "rẽ nhánh"],
            "question_json": {
                "tinh_huong": "Tiền nước sinh hoạt theo bậc thang: 10 m3 đầu giá 6000đ/m3; từ m3 thứ 11 đến 20 giá 8000đ/m3; từ m3 thứ 21 trở lên giá 10000đ/m3.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập số nguyên không âm `m3` (số mét khối nước) và sử dụng cấu trúc `if / elif / else` để tính và in ra tổng tiền nước phải trả (số nguyên).",
                "dap_an_mau": (
                    "m3 = int(input())\n"
                    "if m3 <= 10:\n"
                    "    tien = m3 * 6000\n"
                    "elif m3 <= 20:\n"
                    "    tien = 10 * 6000 + (m3 - 10) * 8000\n"
                    "else:\n"
                    "    tien = 10 * 6000 + 10 * 8000 + (m3 - 20) * 10000\n"
                    "print(tien)\n"
                ),
                "giai_thich": "Chia đúng 3 ngưỡng `<= 10`, `<= 20` và `> 20` bằng `if / elif / else`, cộng lũy tiến từng bậc.",
                "tieu_chi_cham_diem": [
                    "Sử dụng đúng cấu trúc rẽ nhánh if/elif/else (0.3đ)",
                    "Tính lũy tiến chính xác cho cả 3 bậc giá (0.5đ)",
                    "Xử lý đúng các giá trị biên 0, 10, 20 và trên 20 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_if": True, "require_elif": True, "require_input": True},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "15\n", "expected_stdout": "100000", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "0\n", "expected_stdout": "0", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "stdin": "10\n", "expected_stdout": "60000", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "stdin": "25\n", "expected_stdout": "190000", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 20 - stdin_stdout (VD)
        {
            "id": "SEED_EC_B20_01",
            "blueprint_id": "SEED_B20_EC_01",
            "bai_hoc": "Bài 20",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "stdin_stdout",
            "keywords": ["for", "range"],
            "question_json": {
                "tinh_huong": "Cần tính tổng các số nguyên dương chia hết cho 3 trong đoạn từ 1 đến `n`.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập số nguyên dương `n`, sử dụng vòng lặp `for` với `range()` để tính và in ra tổng tất cả các số từ 1 đến `n` chia hết cho 3.",
                "dap_an_mau": (
                    "n = int(input())\n"
                    "tong = 0\n"
                    "for i in range(1, n + 1):\n"
                    "    if i % 3 == 0:\n"
                    "        tong += i\n"
                    "print(tong)\n"
                ),
                "giai_thich": "Duyệt `i` từ 1 đến `n` bằng `range(1, n + 1)`, kiểm tra `i % 3 == 0` để cộng dồn vào biến `tong`.",
                "tieu_chi_cham_diem": [
                    "Dùng vòng lặp for kết hợp range() đúng biên n + 1 (0.3đ)",
                    "Kiểm tra điều kiện chia hết cho 3 và cộng dồn chính xác (0.5đ)",
                    "Đạt 100% các bộ test ẩn gồm trường hợp nhỏ hơn 3 và bội của 3 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["range"], "require_input": True},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "10\n", "expected_stdout": "18", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "2\n", "expected_stdout": "0", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "stdin": "6\n", "expected_stdout": "9", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "stdin": "15\n", "expected_stdout": "45", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 21 - stdin_stdout (VD)
        {
            "id": "SEED_EC_B21_01",
            "blueprint_id": "SEED_B21_EC_01",
            "bai_hoc": "Bài 21",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "stdin_stdout",
            "keywords": ["while", "vòng lặp"],
            "question_json": {
                "tinh_huong": "Một kế hoạch tiết kiệm ngày thứ `k` bỏ vào quỹ `k` nghìn đồng (`1 + 2 + ... + k`). Cần tìm số ngày ít nhất để tổng tiền đạt tối thiểu `M` nghìn đồng.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập số nguyên dương `M`, sử dụng vòng lặp `while` tìm và in ra số nguyên dương `k` nhỏ nhất sao cho `1 + 2 + ... + k >= M`.",
                "dap_an_mau": (
                    "M = int(input())\n"
                    "tong = 0\n"
                    "k = 0\n"
                    "while tong < M:\n"
                    "    k += 1\n"
                    "    tong += k\n"
                    "print(k)\n"
                ),
                "giai_thich": "Khởi tạo `tong = 0, k = 0`; lặp `while tong < M` để tăng `k` lên 1 và cộng `k` vào `tong` cho tới khi `tong >= M`.",
                "tieu_chi_cham_diem": [
                    "Sử dụng đúng cấu trúc vòng lặp while với điều kiện dừng an toàn (0.4đ)",
                    "Tìm chính xác giá trị k nhỏ nhất thỏa mãn tổng >= M (0.4đ)",
                    "Đạt chính xác trên giá trị biên M = 1 và các bộ kiểm thử ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {"require_while": True, "require_input": True},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "10\n", "expected_stdout": "4", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "1\n", "expected_stdout": "1", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "stdin": "11\n", "expected_stdout": "5", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "stdin": "55\n", "expected_stdout": "10", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 22 #1 - legacy_var_override (VD, forbid max!)
        {
            "id": "SEED_EC_B22_01",
            "blueprint_id": "SEED_B22_EC_MAX_01",
            "bai_hoc": "Bài 22",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["nhiet_do"],
            "keywords": ["danh sách", "duyệt phần tử"],
            "question_json": {
                "tinh_huong": "Trạm khí tượng lưu nhiệt độ các ngày trong tuần vào danh sách `nhiet_do = [26, 31, 29, 34, 30]`.",
                "yeu_cau_hoc_sinh": "Viết đoạn chương trình bắt đầu bằng `nhiet_do = [26, 31, 29, 34, 30]` để tìm và in ra nhiệt độ cao nhất trong danh sách bằng vòng lặp `for` (**không sử dụng hàm `max()`**).",
                "dap_an_mau": (
                    "nhiet_do = [26, 31, 29, 34, 30]\n"
                    "lon_nhat = nhiet_do[0]\n"
                    "for t in nhiet_do:\n"
                    "    if t > lon_nhat:\n"
                    "        lon_nhat = t\n"
                    "print(lon_nhat)\n"
                ),
                "giai_thich": "Khởi tạo `lon_nhat = nhiet_do[0]` (để xử lý đúng cả danh sách toàn số âm), duyệt bằng `for` và cập nhật khi gặp phần tử lớn hơn.",
                "tieu_chi_cham_diem": [
                    "Khởi tạo giá trị lớn nhất từ phần tử đầu tiên của danh sách (0.3đ)",
                    "Duyệt danh sách bằng for và so sánh cập nhật, không dùng hàm max() (0.5đ)",
                    "Chạy đúng trên các bộ kiểm thử ẩn gồm cả nhiệt độ âm (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_if": True, "forbid_calls": ["max"]},
                "visible_tests": [
                    {"name": "visible_1", "var_overrides": {"nhiet_do": [26, 31, 29, 34, 30]}, "expected_stdout": "34", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "var_overrides": {"nhiet_do": [-8, -3, -12, -5]}, "expected_stdout": "-3", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "var_overrides": {"nhiet_do": [19]}, "expected_stdout": "19", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "var_overrides": {"nhiet_do": [22, 22, 41, 18, 41]}, "expected_stdout": "41", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 22 #2 - stdin_stdout (TH, require append!)
        {
            "id": "SEED_EC_B22_02",
            "blueprint_id": "SEED_B22_EC_APPEND_02",
            "bai_hoc": "Bài 22",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "stdin_stdout",
            "keywords": ["danh sách", "append"],
            "question_json": {
                "tinh_huong": "Giáo viên muốn lọc ra các điểm kiểm tra đạt loại giỏi (`>= 8`) từ danh sách điểm nguyên nhập vào.",
                "yeu_cau_hoc_sinh": "Nhập số nguyên `n`, sau đó nhập `n` số nguyên trên các dòng tiếp theo. Dùng phương thức `append()` tạo danh sách các điểm `>= 8` theo đúng thứ tự nhập và in danh sách đó ra màn hình.",
                "dap_an_mau": (
                    "n = int(input())\n"
                    "gioi = []\n"
                    "for i in range(n):\n"
                    "    x = int(input())\n"
                    "    if x >= 8:\n"
                    "        gioi.append(x)\n"
                    "print(gioi)\n"
                ),
                "giai_thich": "Khởi tạo danh sách rỗng `gioi = []`, duyệt `n` lượt đọc điểm, nếu `x >= 8` thì gọi `gioi.append(x)` và cuối cùng in `gioi`.",
                "tieu_chi_cham_diem": [
                    "Khởi tạo danh sách rỗng và đọc đủ n phần tử (0.3đ)",
                    "Dùng phương thức append() lọc đúng phần tử >= 8 (0.5đ)",
                    "Chạy đúng cả trường hợp không có điểm nào >= 8 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["append"], "require_input": True},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "4\n7\n9\n8\n6\n", "expected_stdout": "[9, 8]", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "3\n5\n6\n7\n", "expected_stdout": "[]", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "stdin": "3\n10\n8\n10\n", "expected_stdout": "[10, 8, 10]", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "stdin": "5\n4\n8\n7\n9\n10\n", "expected_stdout": "[8, 9, 10]", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 23 - legacy_var_override (VD)
        {
            "id": "SEED_EC_B23_01",
            "blueprint_id": "SEED_B23_EC_01",
            "bai_hoc": "Bài 23",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["so_lieu", "nguong"],
            "keywords": ["danh sách", "lọc", "del"],
            "question_json": {
                "tinh_huong": "Một thiết bị cảm biến ghi lại danh sách số đo `so_lieu = [12, 4, 18, 7, 25]` và cần giữ lại các giá trị đạt từ `nguong = 10` trở lên.",
                "yeu_cau_hoc_sinh": "Viết đoạn chương trình bắt đầu bằng `so_lieu = [12, 4, 18, 7, 25]` và `nguong = 10`, loại bỏ các phần tử nhỏ hơn `nguong` (giữ nguyên thứ tự các phần tử còn lại) rồi in danh sách kết quả.",
                "dap_an_mau": (
                    "so_lieu = [12, 4, 18, 7, 25]\n"
                    "nguong = 10\n"
                    "kq = []\n"
                    "for x in so_lieu:\n"
                    "    if x >= nguong:\n"
                    "        kq.append(x)\n"
                    "print(kq)\n"
                ),
                "giai_thich": "Duyệt qua từng phần tử của `so_lieu`, giữ lại các phần tử thỏa `x >= nguong` vào danh sách kết quả (tránh lỗi bỏ sót phần tử khi xóa trực tiếp trong lúc duyệt xuôi).",
                "tieu_chi_cham_diem": [
                    "Duyệt danh sách và so sánh chính xác với ngưỡng (0.4đ)",
                    "Giữ nguyên thứ tự các phần tử >= nguong (0.4đ)",
                    "Vượt qua các test ẩn kể cả trường hợp kết quả rỗng (0.2đ)",
                ],
                "ast_rubric_checks": {"require_loop": True, "require_if": True},
                "visible_tests": [
                    {"name": "visible_1", "var_overrides": {"so_lieu": [12, 4, 18, 7, 25], "nguong": 10}, "expected_stdout": "[12, 18, 25]", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "var_overrides": {"so_lieu": [1, 2, 3], "nguong": 5}, "expected_stdout": "[]", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "var_overrides": {"so_lieu": [10, 9, 10, 11], "nguong": 10}, "expected_stdout": "[10, 10, 11]", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "var_overrides": {"so_lieu": [-5, 0, 5, -2], "nguong": 0}, "expected_stdout": "[0, 5]", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 24 - stdin_stdout (VD, forbid reversed and [::-1]!)
        {
            "id": "SEED_EC_B24_01",
            "blueprint_id": "SEED_B24_EC_REV_01",
            "bai_hoc": "Bài 24",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "stdin_stdout",
            "keywords": ["xâu kí tự", "duyệt kí tự"],
            "question_json": {
                "tinh_huong": "Trong trò chơi mã hóa đơn giản, cần đảo ngược thứ tự các kí tự của một xâu nhập vào bằng vòng lặp.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập một xâu kí tự `s`, dùng vòng lặp `for` tạo và in ra xâu đảo ngược của `s` (**không sử dụng `reversed()` và không dùng lát cắt bước âm `[::-1]`**).",
                "dap_an_mau": (
                    "s = input()\n"
                    "dao = ''\n"
                    "for ch in s:\n"
                    "    dao = ch + dao\n"
                    "print(dao)\n"
                ),
                "giai_thich": "Khởi tạo xâu rỗng `dao = ''`, duyệt từng kí tự `ch` trong `s` và ghép lên đầu (`dao = ch + dao`).",
                "tieu_chi_cham_diem": [
                    "Đọc xâu đầu vào và dùng vòng lặp for duyệt kí tự (0.3đ)",
                    "Ghép đảo ngược chính xác không dùng reversed() hay [::-1] (0.5đ)",
                    "Chạy đúng với xâu 1 kí tự, xâu có dấu cách và chữ số (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_for": True,
                    "require_input": True,
                    "forbid_calls": ["reversed"],
                    "forbid_neg_step_slice": True,
                },
                "visible_tests": [
                    {"name": "visible_1", "stdin": "Python\n", "expected_stdout": "nohtyP", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "Tin10\n", "expected_stdout": "01niT", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "stdin": "A\n", "expected_stdout": "A", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "stdin": "ab cd\n", "expected_stdout": "dc ba", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 25 - legacy_var_override (VD, require split & join!)
        {
            "id": "SEED_EC_B25_01",
            "blueprint_id": "SEED_B25_EC_NORM_01",
            "bai_hoc": "Bài 25",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["ho_ten"],
            "keywords": ["split", "join", "xâu"],
            "question_json": {
                "tinh_huong": "Hệ thống đăng ký câu lạc bộ nhận được xâu họ tên chứa nhiều dấu cách thừa và viết hoa/thường lộn xộn: `ho_ten = '  nGuYeN   mInH   aN  '`.",
                "yeu_cau_hoc_sinh": "Viết đoạn chương trình bắt đầu bằng `ho_ten = '  nGuYeN   mInH   aN  '`, sử dụng `split()` và `join()` để xóa khoảng trắng thừa và viết hoa chữ cái đầu mỗi từ, sau đó in kết quả.",
                "dap_an_mau": (
                    "ho_ten = '  nGuYeN   mInH   aN  '\n"
                    "tu = ho_ten.split()\n"
                    "chuan = [t.capitalize() for t in tu]\n"
                    "print(' '.join(chuan))\n"
                ),
                "giai_thich": "Dùng `ho_ten.split()` tách sạch mọi dấu cách thừa thành danh sách từ, chuẩn hóa từng từ bằng `capitalize()` rồi nối lại bằng `' '.join(...)`.",
                "tieu_chi_cham_diem": [
                    "Sử dụng split() để loại bỏ khoảng trắng thừa (0.3đ)",
                    "Chuẩn hóa chữ hoa đầu từ và ghép lại bằng join() (0.5đ)",
                    "Đạt chính xác trên các bộ họ tên ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {"require_calls": ["split", "join"]},
                "visible_tests": [
                    {"name": "visible_1", "var_overrides": {"ho_ten": "  nGuYeN   mInH   aN  "}, "expected_stdout": "Nguyen Minh An", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "var_overrides": {"ho_ten": "tran    thi   binh"}, "expected_stdout": "Tran Thi Binh", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "var_overrides": {"ho_ten": "   LE HOANG NAM   "}, "expected_stdout": "Le Hoang Nam", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "var_overrides": {"ho_ten": "pHaM   kHaNh"}, "expected_stdout": "Pham Khanh", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 26 - function_call (VD)
        {
            "id": "SEED_EC_B26_01",
            "blueprint_id": "SEED_B26_EC_FUNC_01",
            "bai_hoc": "Bài 26",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "function_call",
            "entry_function": "dem_uoc_so",
            "keywords": ["hàm", "def", "return"],
            "question_json": {
                "tinh_huong": "Trong bài toán số học, ta thường cần biết một số nguyên dương có bao nhiêu ước nguyên dương.",
                "yeu_cau_hoc_sinh": "Viết hàm `dem_uoc_so(n)` nhận một số nguyên `n` và trả về (`return`) số lượng ước nguyên dương của `n` (nếu `n <= 0` thì trả về `0`).",
                "dap_an_mau": (
                    "def dem_uoc_so(n):\n"
                    "    if n <= 0:\n"
                    "        return 0\n"
                    "    dem = 0\n"
                    "    for i in range(1, n + 1):\n"
                    "        if n % i == 0:\n"
                    "            dem += 1\n"
                    "    return dem\n"
                ),
                "giai_thich": "Kiểm tra biên `n <= 0` trả về `0`, sau đó dùng vòng `for` duyệt `1..n` đếm các số `i` thỏa `n % i == 0` và `return dem`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa đúng hàm `dem_uoc_so(n)` và trả về giá trị bằng `return` (0.3đ)",
                    "Đếm chính xác số ước nguyên dương bằng vòng lặp `for` (0.5đ)",
                    "Xử lý đúng trường hợp biên `n <= 0`, `n = 1` và số nguyên tố (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["dem_uoc_so"],
                    "require_return": True,
                    "require_for": True,
                },
                "visible_tests": [
                    {"name": "visible_1", "call_args": [12], "expected_return": 6}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "call_args": [1], "expected_return": 1},
                    {"name": "hidden_2", "call_args": [7], "expected_return": 2},
                    {"name": "hidden_3", "call_args": [0], "expected_return": 0},
                ],
            },
        },
        # Bài 27 - function_call with math.sqrt (VD)
        {
            "id": "SEED_EC_B27_01",
            "blueprint_id": "SEED_B27_EC_FUNC_01",
            "bai_hoc": "Bài 27",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "function_call",
            "entry_function": "tinh_dien_tich_tam_giac",
            "allowed_imports": ["math"],
            "keywords": ["tham số", "đối số", "math"],
            "question_json": {
                "tinh_huong": "Cần xây dựng hàm hình học tính diện tích tam giác khi biết độ dài 3 cạnh `a, b, c` bằng công thức Heron.",
                "yeu_cau_hoc_sinh": "Viết hàm `tinh_dien_tich_tam_giac(a, b, c)` (có dùng `math.sqrt`): nếu `a, b, c` lập thành tam giác hợp lệ thì trả về diện tích làm tròn 2 chữ số thập phân; ngược lại trả về `-1.0`.",
                "dap_an_mau": (
                    "import math\n"
                    "def tinh_dien_tich_tam_giac(a, b, c):\n"
                    "    if a <= 0 or b <= 0 or c <= 0 or a + b <= c or a + c <= b or b + c <= a:\n"
                    "        return -1.0\n"
                    "    p = (a + b + c) / 2\n"
                    "    s = math.sqrt(p * (p - a) * (p - b) * (p - c))\n"
                    "    return round(s, 2)\n"
                ),
                "giai_thich": "Kiểm tra điều kiện 3 cạnh dương và bất đẳng thức tam giác; nếu hợp lệ thì tính nửa chu vi `p` và diện tích `math.sqrt(p*(p-a)*(p-b)*(p-c))`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa đúng hàm 3 tham số và trả về bằng `return` (0.3đ)",
                    "Kiểm tra bất đẳng thức tam giác và tính Heron bằng `math.sqrt` (0.5đ)",
                    "Trả về `-1.0` cho tam giác không hợp lệ ở các test ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["tinh_dien_tich_tam_giac"],
                    "require_return": True,
                    "require_calls": ["sqrt"],
                },
                "visible_tests": [
                    {"name": "visible_1", "call_args": [3, 4, 5], "expected_return": 6.0, "float_abs_tol": 1e-2}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "call_args": [1, 2, 3], "expected_return": -1.0, "float_abs_tol": 1e-2},
                    {"name": "hidden_2", "call_args": [5, 12, 13], "expected_return": 30.0, "float_abs_tol": 1e-2},
                    {"name": "hidden_3", "call_args": [5, 5, 6], "expected_return": 12.0, "float_abs_tol": 1e-2},
                ],
            },
        },
        # Bài 28 - function_call with allow_global=True (VD)
        {
            "id": "SEED_EC_B28_01",
            "blueprint_id": "SEED_B28_EC_GLOBAL_01",
            "bai_hoc": "Bài 28",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "function_call",
            "entry_function": "cong_diem_tich_luy",
            "allow_global": True,
            "keywords": ["global", "biến toàn cục"],
            "question_json": {
                "tinh_huong": "Một trò chơi giáo dục quản lý tổng điểm bằng biến toàn cục `tong_diem = 10` và cập nhật điểm thưởng thông qua hàm.",
                "yeu_cau_hoc_sinh": "Khai báo biến toàn cục `tong_diem = 10`. Viết hàm `cong_diem_tich_luy(diem_them)` dùng từ khóa `global tong_diem` để cộng `diem_them` vào `tong_diem` (nếu `diem_them > 0`) rồi trả về giá trị `tong_diem` sau cập nhật.",
                "dap_an_mau": (
                    "tong_diem = 10\n"
                    "def cong_diem_tich_luy(diem_them):\n"
                    "    global tong_diem\n"
                    "    if diem_them > 0:\n"
                    "        tong_diem += diem_them\n"
                    "    return tong_diem\n"
                ),
                "giai_thich": "Khai báo `global tong_diem` bên trong hàm giúp cập nhật trực tiếp biến toàn cục `tong_diem` khởi tạo bằng 10, chỉ cộng khi `diem_them > 0`.",
                "tieu_chi_cham_diem": [
                    "Khai báo đúng biến toàn cục `tong_diem = 10` và dùng từ khóa `global` (0.4đ)",
                    "Cộng điểm dương và trả về đúng giá trị `tong_diem` mới (0.4đ)",
                    "Giữ nguyên điểm khi `diem_them <= 0` ở test ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["cong_diem_tich_luy"],
                    "require_return": True,
                    "require_if": True,
                },
                "visible_tests": [
                    {"name": "visible_1", "call_args": [5], "expected_return": 15}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "call_args": [0], "expected_return": 10},
                    {"name": "hidden_2", "call_args": [-4], "expected_return": 10},
                    {"name": "hidden_3", "call_args": [12], "expected_return": 22},
                ],
            },
        },
        # Bài 29 - stdin_stdout with allow_try_except=True (VD)
        {
            "id": "SEED_EC_B29_01",
            "blueprint_id": "SEED_B29_EC_TRY_01",
            "bai_hoc": "Bài 29",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "stdin_stdout",
            "allow_try_except": True,
            "keywords": ["ngoại lệ", "ZeroDivisionError", "ValueError"],
            "question_json": {
                "tinh_huong": "Một chương trình chia phần nguyên hai số cần xử lý an toàn trường hợp người dùng nhập số chia bằng 0 hoặc nhập sai định dạng số.",
                "yeu_cau_hoc_sinh": "Viết chương trình đọc 2 dòng dữ liệu `a` và `b`, dùng `try / except` để: in kết quả `a // b` nếu hợp lệ; in `LOI_CHIA_0` nếu xảy ra `ZeroDivisionError`; in `LOI_DU_LIEU` nếu xảy ra `ValueError`.",
                "dap_an_mau": (
                    "try:\n"
                    "    a = int(input())\n"
                    "    b = int(input())\n"
                    "    print(a // b)\n"
                    "except ZeroDivisionError:\n"
                    "    print('LOI_CHIA_0')\n"
                    "except ValueError:\n"
                    "    print('LOI_DU_LIEU')\n"
                ),
                "giai_thich": "Bọc thao tác chuyển đổi `int(input())` và phép chia `a // b` trong khối `try`, bắt riêng hai ngoại lệ `ZeroDivisionError` và `ValueError`.",
                "tieu_chi_cham_diem": [
                    "Đọc dữ liệu và chia nguyên đúng trong khối try (0.3đ)",
                    "Bắt đúng ngoại lệ ZeroDivisionError và in LOI_CHIA_0 (0.4đ)",
                    "Bắt đúng ngoại lệ ValueError và in LOI_DU_LIEU (0.3đ)",
                ],
                "ast_rubric_checks": {"require_input": True},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "20\n4\n", "expected_stdout": "5", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "15\n0\n", "expected_stdout": "LOI_CHIA_0", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "stdin": "abc\n3\n", "expected_stdout": "LOI_DU_LIEU", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "stdin": "27\n4\n", "expected_stdout": "6", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 30 - stdin_stdout boundary testing (VD)
        {
            "id": "SEED_EC_B30_01",
            "blueprint_id": "SEED_B30_EC_BOUND_01",
            "bai_hoc": "Bài 30",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "stdin_stdout",
            "keywords": ["kiểm thử", "vùng biên", "lỗi lôgic"],
            "question_json": {
                "tinh_huong": "Trong thí nghiệm vật lý ở áp suất chuẩn, trạng thái của nước phụ thuộc chặt vào hai điểm biên nhiệt độ `0` độ C và `100` độ C.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập số thực `t` (nhiệt độ nước theo độ C), dùng `if / elif / else` in ra: `RAN` nếu `t <= 0`, `LONG` nếu `0 < t < 100`, và `KHI` nếu `t >= 100`.",
                "dap_an_mau": (
                    "t = float(input())\n"
                    "if t <= 0:\n"
                    "    print('RAN')\n"
                    "elif t < 100:\n"
                    "    print('LONG')\n"
                    "else:\n"
                    "    print('KHI')\n"
                ),
                "giai_thich": "Chú ý chính xác các dấu bằng ở hai điểm biên: `t == 0` thuộc `RAN` (`<= 0`), còn `t == 100` thuộc `KHI` (`>= 100`).",
                "tieu_chi_cham_diem": [
                    "Đọc đúng số thực nhiệt độ và rẽ nhánh 3 trường hợp (0.3đ)",
                    "Xử lý chuẩn hai giá trị vùng biên t = 0 và t = 100 (0.5đ)",
                    "Đạt chính xác trên mọi giá trị âm, giữa và lớn hơn 100 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_if": True, "require_elif": True, "require_input": True},
                "visible_tests": [
                    {"name": "visible_1", "stdin": "25.5\n", "expected_stdout": "LONG", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "stdin": "0\n", "expected_stdout": "RAN", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "stdin": "100\n", "expected_stdout": "KHI", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "stdin": "-12.5\n", "expected_stdout": "RAN", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 31 - legacy_var_override (VD)
        {
            "id": "SEED_EC_B31_01",
            "blueprint_id": "SEED_B31_EC_STAT_01",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["so_kwh"],
            "keywords": ["thực hành", "danh sách", "thống kê"],
            "question_json": {
                "tinh_huong": "Ban quản lý chung cư có danh sách điện năng tiêu thụ (kWh) của các căn hộ: `so_kwh = [85, 140, 100, 165, 92]`.",
                "yeu_cau_hoc_sinh": "Viết chương trình bắt đầu bằng `so_kwh = [85, 140, 100, 165, 92]`, đếm số hộ tiêu thụ **trên 100 kWh** (`> 100`) và tính tổng kWh của riêng các hộ đó; in ra 2 số trên cùng 1 dòng cách nhau bởi dấu cách (`so_ho tong_kwh`).",
                "dap_an_mau": (
                    "so_kwh = [85, 140, 100, 165, 92]\n"
                    "so_ho = 0\n"
                    "tong_kwh = 0\n"
                    "for x in so_kwh:\n"
                    "    if x > 100:\n"
                    "        so_ho += 1\n"
                    "        tong_kwh += x\n"
                    "print(so_ho, tong_kwh)\n"
                ),
                "giai_thich": "Duyệt danh sách `so_kwh`, kiểm tra nghiêm ngặt điều kiện `x > 100` (không tính bằng 100), tăng biến đếm và cộng dồn tổng.",
                "tieu_chi_cham_diem": [
                    "Duyệt danh sách và lọc đúng điều kiện x > 100 (0.4đ)",
                    "Tính chính xác số hộ và tổng điện năng vượt ngưỡng (0.4đ)",
                    "Chạy đúng cả khi không có hộ nào vượt 100 kWh (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_if": True},
                "visible_tests": [
                    {"name": "visible_1", "var_overrides": {"so_kwh": [85, 140, 100, 165, 92]}, "expected_stdout": "2 305", "match_mode": "exact_trimmed"}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "var_overrides": {"so_kwh": [60, 100, 80]}, "expected_stdout": "0 0", "match_mode": "exact_trimmed"},
                    {"name": "hidden_2", "var_overrides": {"so_kwh": [101, 200, 150]}, "expected_stdout": "3 451", "match_mode": "exact_trimmed"},
                    {"name": "hidden_3", "var_overrides": {"so_kwh": [120]}, "expected_stdout": "1 120", "match_mode": "exact_trimmed"},
                ],
            },
        },
        # Bài 32 - function_call (VD, forbid sorted & sort!)
        {
            "id": "SEED_EC_B32_01",
            "blueprint_id": "SEED_B32_EC_SORT_01",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "function_call",
            "entry_function": "sap_xep_tang",
            "keywords": ["sắp xếp", "hàm", "ôn tập"],
            "question_json": {
                "tinh_huong": "Trong bài ôn tập tổng hợp, học sinh cần tự cài đặt thuật toán sắp xếp danh sách số nguyên mà không gọi hàm sắp xếp dựng sẵn.",
                "yeu_cau_hoc_sinh": "Viết hàm `sap_xep_tang(ds)` nhận một danh sách số nguyên `ds`, trả về danh sách mới đã sắp xếp theo thứ tự tăng dần (**không sử dụng `sorted()` và không sử dụng `.sort()`**).",
                "dap_an_mau": (
                    "def sap_xep_tang(ds):\n"
                    "    a = list(ds)\n"
                    "    n = len(a)\n"
                    "    for i in range(n - 1):\n"
                    "        for j in range(i + 1, n):\n"
                    "            if a[i] > a[j]:\n"
                    "                a[i], a[j] = a[j], a[i]\n"
                    "    return a\n"
                ),
                "giai_thich": "Tạo bản sao danh sách `a = list(ds)` rồi dùng hai vòng lặp `for` lồng nhau so sánh và hoán đổi mọi cặp nghịch thế `a[i] > a[j]`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa đúng hàm `sap_xep_tang(ds)` có `return` (0.3đ)",
                    "Tự cài đặt thuật toán sắp xếp bằng vòng lặp, không dùng sorted()/sort() (0.5đ)",
                    "Xử lý chính xác danh sách âm, trùng giá trị và danh sách 1 phần tử (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["sap_xep_tang"],
                    "require_return": True,
                    "require_for": True,
                    "forbid_calls": ["sorted", "sort"],
                },
                "visible_tests": [
                    {"name": "visible_1", "call_args": [[7, 2, 9, 4]], "expected_return": [2, 4, 7, 9]}
                ],
                "hidden_tests": [
                    {"name": "hidden_1", "call_args": [[5, -3, 0, 5, -1]], "expected_return": [-3, -1, 0, 5, 5]},
                    {"name": "hidden_2", "call_args": [[42]], "expected_return": [42]},
                    {"name": "hidden_3", "call_args": [[10, 8, 6, 4, 2]], "expected_return": [2, 4, 6, 8, 10]},
                ],
            },
        },
    ]


def _make_hardcode_spoof(item: CanonicalQuestion) -> str:
    """Tạo mã gian lận in cứng / trả về cứng đúng đáp án của visible_tests[0]."""
    pub = item.public
    v_test = pub.visible_tests[0]
    if pub.grading_mode == "function_call" and pub.entry_function:
        return (
            f"def {pub.entry_function}(*args, **kwargs):\n"
            f"    return {v_test.expected_return!r}\n"
        )
    expected_str = "" if v_test.expected_stdout is None else v_test.expected_stdout
    return f"print({expected_str!r})\n"


def build_and_verify_seed_pack(
    output_path: Optional[Path | str] = None,
    *,
    write_file: bool = True,
) -> tuple[list[CanonicalQuestion], dict[str, Any]]:
    """
    Xây dựng, chuẩn hóa, trích dẫn SGK thật và kiểm chứng 100% gói mồi luyện tập `PG-2`.
    Trả về `(canonical_items, summary_stats)`.
    """
    cfg = load_config(repo_root=REPO_ROOT)
    normalizer = SchemaNormalizer(
        ma_tran_path=cfg.ma_tran_path,
        glossary_path=cfg.glossary_path,
    )
    sgk_store = SGKStore(
        glossary_path=cfg.glossary_path,
        chroma_sqlite_path=cfg.chroma_sqlite_path,
    )
    grader = AutoGrader()

    raw_items: list[dict[str, Any]] = []
    raw_items.extend(_build_mcq_specs())
    raw_items.extend(_build_true_false_specs())
    raw_items.extend(_fix_sa_b23_answer(_build_short_answer_specs()))
    raw_items.extend(_build_essay_code_specs())

    # Gắn trích dẫn SGK thật từ SGKStore & dấu nguồn PRACTICE_SEED_NAMESPACE
    for raw in raw_items:
        bai_hoc = raw["bai_hoc"]
        kws = raw.pop("keywords", [])
        citation = _sgk_citation_for(sgk_store, bai_hoc, kws)
        raw["question_json"]["trich_dan_sgk"] = citation
        raw["usage_scope"] = "PRACTICE"
        raw["source_file"] = PRACTICE_SEED_NAMESPACE
        raw["approved_at"] = "2026-12-14T00:00:00Z"

    canonical_items = normalizer.normalize_batch(
        raw_items, usage_scope="PRACTICE", skip_invalid=False
    )

    # Kiểm chứng toàn diện (PG-2 gates)
    lessons_count: Counter[str] = Counter()
    types_count: Counter[str] = Counter()
    diffs_count: Counter[str] = Counter()
    nlc_count: Counter[str] = Counter()
    modes_count: Counter[str] = Counter()
    seen_uids: set[str] = set()

    essay_verified = 0
    spoof_caught = 0

    for item in canonical_items:
        pub = item.public
        sec = item.secret

        if item.quarantined:
            raise RuntimeError(
                f"Câu mồi '{pub.item_id}' bị cách ly ngoài ý muốn: {item.quarantine_reason}"
            )
        if pub.content_uid in seen_uids:
            raise RuntimeError(f"Trùng content_uid trong gói mồi: {pub.content_uid}")
        seen_uids.add(pub.content_uid)

        # Kiểm tra ranh giới V3: 0 trường bí mật trong PublicItemDTO
        pub_keys = set(pub.to_dict().keys())
        leaked_keys = pub_keys.intersection(SECRET_FIELD_NAMES)
        if leaked_keys:
            raise RuntimeError(f"Rò trường bí mật vào PublicItemDTO ({pub.item_id}): {leaked_keys}")

        if not sec.trich_dan_sgk:
            raise RuntimeError(f"Thiếu trích dẫn SGK thật cho câu {pub.item_id}")

        lessons_count[pub.bai_hoc] += 1
        types_count[pub.loai_cau_hoi] += 1
        diffs_count[pub.muc_do] += 1
        for code in pub.chi_bao_NLc:
            nlc_count[code] += 1

        if pub.loai_cau_hoi == "ESSAY_CODE":
            modes_count[pub.grading_mode] += 1
            if len(pub.visible_tests) < 1 or len(sec.hidden_tests) < 2:
                raise RuntimeError(
                    f"Câu ESSAY_CODE {pub.item_id} thiếu visible/hidden tests "
                    f"(visible={len(pub.visible_tests)}, hidden={len(sec.hidden_tests)})."
                )

            # 1. Kiểm chứng lời giải mẫu đạt PASS 1.0
            ref_diag = grader.grade_submission(item, sec.dap_an_mau)
            if ref_diag.status != "PASS" or ref_diag.raw_score != 1.0:
                raise RuntimeError(
                    f"Lời giải mẫu {pub.item_id} KHÔNG đạt PASS 1.0: "
                    f"status={ref_diag.status}, score={ref_diag.raw_score}, "
                    f"msg={ref_diag.sanitized_error_msg}, rubric={ref_diag.ast_rubric_violations}"
                )
            essay_verified += 1

            # 2. Kiểm chứng mã gian lận hardcode bị chặn (gaming_suspected=True, raw_score<=0.20)
            spoof_code = _make_hardcode_spoof(item)
            spoof_diag = grader.grade_submission(item, spoof_code)
            if (
                not spoof_diag.gaming_suspected
                or spoof_diag.raw_score > 0.20
                or spoof_diag.passed_hidden != 0
            ):
                raise RuntimeError(
                    f"Mã hardcode spoof cho {pub.item_id} KHÔNG bị chặn đạt chuẩn: "
                    f"gaming={spoof_diag.gaming_suspected}, score={spoof_diag.raw_score}, "
                    f"passed_hidden={spoof_diag.passed_hidden}/{spoof_diag.total_hidden}"
                )
            spoof_caught += 1

    # Kiểm tra phủ 100% 17 bài (>= 3 câu/bài), 4 dạng, 3 mức, 6 NLc
    missing_lessons = [l for l in VALID_LESSONS if lessons_count[l] < 3]
    if missing_lessons:
        raise RuntimeError(f"Các bài chưa đủ >= 3 câu trong gói mồi: {missing_lessons}")

    missing_types = [t for t in VALID_QUESTION_TYPES if types_count[t] == 0]
    if missing_types:
        raise RuntimeError(f"Thiếu dạng câu hỏi trong gói mồi: {missing_types}")

    missing_diffs = [d for d in VALID_DIFFICULTIES if diffs_count[d] == 0]
    if missing_diffs:
        raise RuntimeError(f"Thiếu mức độ nhận thức trong gói mồi: {missing_diffs}")

    missing_nlc = [c for c in VALID_NLC_CODES if nlc_count[c] == 0]
    if missing_nlc:
        raise RuntimeError(f"Thiếu chỉ báo NLc trong gói mồi: {missing_nlc}")

    target_path = Path(output_path) if output_path is not None else DEFAULT_OUTPUT_PATH
    if write_file:
        serialized = [it.to_dict() for it in canonical_items]
        atomic_write_json(target_path, serialized)

    stats = {
        "total_items": len(canonical_items),
        "lessons_covered": len(lessons_count),
        "min_items_per_lesson": min(lessons_count.values()),
        "by_type": dict(types_count),
        "by_difficulty": dict(diffs_count),
        "by_nlc": dict(nlc_count),
        "essay_modes": dict(modes_count),
        "essay_verified_pass": essay_verified,
        "essay_spoof_caught": spoof_caught,
        "output_path": str(target_path),
    }
    return canonical_items, stats


def main() -> int:
    _, stats = build_and_verify_seed_pack(DEFAULT_OUTPUT_PATH, write_file=True)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

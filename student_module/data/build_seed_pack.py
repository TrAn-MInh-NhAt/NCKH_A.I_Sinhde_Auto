# -*- coding: utf-8 -*-
"""
Trình xây dựng & kiểm chứng Gói Mồi Chuẩn Chương trình (`SEED-01..03`, `NCKH-03` — `seed_practice_pack.json`).

Sinh tất định **82 câu hỏi luyện tập chuẩn Tin học 10 — Chủ đề F (Bài 16–32, SGK KNTT)**
trong không gian hạt giống luyện tập tách biệt (`PRACTICE_SEED_NAMESPACE`), bảo đảm:
- Phủ 100% 17 bài học (`Bài 16`–`Bài 32`), mỗi bài đều có đủ cả 3 mức `NB`, `TH`, `VD`
  và tối thiểu `>= 2` câu `ESSAY_CODE` khác `content_uid` (tổng 34 câu `ESSAY_CODE`).
- 100% cặp `(lesson, type)` tồn tại trong `core.symbolic_engine._build_registry()` đều ánh xạ
  đúng `blueprint_id` thật; các cặp ngoài registry đều có cặp biến thể đẳng cấu cùng họ để
  `QuestionVault.get_isomorphic_variant()` trả khác `None` cho 100% câu hỏi ở 17/17 bài.
- Tuân thủ tuyệt đối ngữ pháp SGK Tin học 10 KNTT:
  * Bài 16–17 `ESSAY_CODE` không dùng `input()` (chỉ dùng biến gán sẵn + `print()`).
  * Bài 29 `ESSAY_CODE` không dùng `try/except` (`allow_try_except=False`, kiểm tra bằng `if`).
  * Không dùng list comprehension, không dùng `.capitalize()`, không có bài sắp xếp (Tin 11).
  * `Bài 28` kiểm tra `require_global=True`; `Bài 31–32` có đầy đủ `glossary_terms` (`len >= 2`).
- Mọi câu `ESSAY_CODE` đều có `2 visible_tests` + `4 hidden_tests` (`total_tests == 6`),
  được kiểm chứng trực tiếp bằng `AutoGrader(SubprocessSandbox())`:
  (1) Đáp án chuẩn đạt `PASS (1.0)` cho cả 4 loại câu hỏi (`MCQ`, `TRUE_FALSE`, `SHORT_ANSWER`, `ESSAY_CODE`).
  (2) Đáp án sai / mã gian lận hardcode bị bắt 100% (`raw_score < 1.0`, `gaming_suspected == True`).
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional, Sequence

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
from student_module.data_access.question_vault import QuestionVault, atomic_write_json
from student_module.data_access.sgk_store import SGKStore
from student_module.inference.redactor import PayloadRedactor
from student_module.sandbox.auto_grader import AutoGrader
from student_module.schemas.models import CanonicalQuestion, SECRET_FIELD_NAMES
from student_module.schemas.normalizer import SchemaNormalizer

PRACTICE_SEED_NAMESPACE = "PY10_PRACTICE_SEED_2026_DISJOINT_V2"
DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parent / "seed_practice_pack.json"


def _sgk_citation_for(
    sgk_store: SGKStore, bai_hoc: str, keywords: list[str] | None = None
) -> str:
    cue = sgk_store.get_conceptual_cue(bai_hoc, keywords=keywords or [])
    citation = str(cue.get("citation") or "").strip()
    if citation:
        return citation
    return f"SGK Tin học 10 KNTT, {bai_hoc}"


def _build_mcq_specs() -> list[dict[str, Any]]:
    """19 câu MCQ phủ 100% Bài 16–32 (Bài 16–30 ánh xạ blueprint thật; Bài 31–32 có cặp biến thể NB & TH)."""
    return [
        {
            "id": "SEED_MCQ_B16_01",
            "blueprint_id": "B16_MCQ_SCRIPT_MODE",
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
            "blueprint_id": "B17_MCQ_VALID_VAR",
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
                "giai_thich": "Tên biến chỉ gồm chữ cái, chữ số và dấu gạch dưới (_), không bắt đầu bằng chữ số và không trùng từ khóa.",
            },
        },
        {
            "id": "SEED_MCQ_B18_01",
            "blueprint_id": "B18_MCQ_TYPE_CAST",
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
                "giai_thich": "Lệnh input() trong Python luôn trả về dữ liệu kiểu xâu kí tự (str) dù người dùng nhập các chữ số.",
            },
        },
        {
            "id": "SEED_MCQ_B19_01",
            "blueprint_id": "B19_MCQ_LOGIC_EXPR",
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
                "giai_thich": "Ta có `14 % 2 == 0` là True và `(14 > 15 or 14 == 14)` là True; kết hợp `True and True` cho True.",
            },
        },
        {
            "id": "SEED_MCQ_B20_01",
            "blueprint_id": "B20_MCQ_FOR_SUM",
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
                "giai_thich": "Lệnh range(start, stop) tạo vùng giá trị các số nguyên từ start đến stop - 1, tức 3..8.",
            },
        },
        {
            "id": "SEED_MCQ_B21_01",
            "blueprint_id": "B21_MCQ_WHILE_COND",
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
                "giai_thich": "Câu lệnh while là cấu trúc lặp với số lần chưa biết trước, tiếp tục lặp khi điều kiện còn đúng.",
            },
        },
        {
            "id": "SEED_MCQ_B22_01",
            "blueprint_id": "B22_MCQ_LIST_INDEX",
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
                "giai_thich": "Phương thức `<danh sách>.append(<phần tử>)` bổ sung một phần tử mới vào cuối danh sách.",
            },
        },
        {
            "id": "SEED_MCQ_B23_01",
            "blueprint_id": "B23_MCQ_LIST_APPEND",
            "bai_hoc": "Bài 23",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["del", "remove", "danh sách"],
            "question_json": {
                "cau_hoi": "Cho danh sách `ds = [12, 25, 37, 49]`. Sau khi thực hiện câu lệnh `del ds[1]`, danh sách `ds` có giá trị là gì?",
                "A": "[25, 37, 49]",
                "B": "[12, 37, 49]",
                "C": "[12, 25, 49]",
                "D": "[12, 25, 37]",
                "dap_an": "B",
                "giai_thich": "Chỉ số bắt đầu từ 0 nên `ds[1]` là 25; xóa `ds[1]` còn lại `[12, 37, 49]`.",
            },
        },
        {
            "id": "SEED_MCQ_B24_01",
            "blueprint_id": "B24_MCQ_STR_LEN",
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
                "giai_thich": "Trong Python, xâu kí tự (`str`) là bất biến, chỉ số từ 0 đến `len(s) - 1` và `len(s)` đếm cả dấu cách.",
            },
        },
        {
            "id": "SEED_MCQ_B25_01",
            "blueprint_id": "B25_MCQ_STR_FIND",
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
                "giai_thich": "Phương thức `find()` trả về -1 nếu không tìm thấy xâu con trong xâu mẹ.",
            },
        },
        {
            "id": "SEED_MCQ_B26_01",
            "blueprint_id": "B26_MCQ_RETURN_VAL",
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
                "giai_thich": "Cú pháp định nghĩa hàm trong Python bắt đầu bằng từ khóa `def`.",
            },
        },
        {
            "id": "SEED_MCQ_B27_01",
            "blueprint_id": "B27_MCQ_PARAM_ARG",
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
                "giai_thich": "Theo SGK Bài 27, biến trong dòng khai báo `def` là tham số (parameter), giá trị truyền khi gọi hàm là đối số (argument).",
            },
        },
        {
            "id": "SEED_MCQ_B28_01",
            "blueprint_id": "B28_MCQ_SCOPE",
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
                "giai_thich": "Muốn gán/cập nhật biến toàn cục bên trong hàm cần khai báo tên biến đó với từ khóa `global`.",
            },
        },
        {
            "id": "SEED_MCQ_B29_01",
            "blueprint_id": "B29_MCQ_LOGIC_ERR",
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
                "giai_thich": "Danh sách `a` chỉ có chỉ số 0, 1, 2; truy cập `a[5]` vượt phạm vi gây ngoại lệ `IndexError`.",
            },
        },
        {
            "id": "SEED_MCQ_B30_01",
            "blueprint_id": "B30_MCQ_TRACE_BUG",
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
                "giai_thich": "Kiểm thử bằng dữ liệu vùng biên (như 4.9, 5.0, 5.1) giúp phát hiện chính xác lỗi lôgic ở điều kiện so sánh.",
            },
        },
        {
            "id": "SEED_MCQ_B31_01",
            "blueprint_id": "SEED_B31_MCQ_FAMILY",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["phân rã", "chương trình con", "kiểm thử"],
            "question_json": {
                "cau_hoi": "Khi thực hành viết một chương trình giải quyết bài toán gồm nhiều bước xử lý trong Python, cách tổ chức nào giúp chương trình rõ ràng và dễ kiểm thử nhất?",
                "A": "Gộp mọi công việc vào một dòng lệnh duy nhất không xuống dòng",
                "B": "Phân rã bài toán thành các hàm con có nhiệm vụ rõ ràng và kiểm thử từng hàm",
                "C": "Không đặt tên biến có ý nghĩa để tiết kiệm kí tự",
                "D": "Bỏ qua bước chạy thử với dữ liệu biên",
                "dap_an": "B",
                "giai_thich": "Theo SGK Bài 31, phân rã bài toán thành các hàm nhỏ độc lập giúp dễ viết, dễ đọc và dễ kiểm thử.",
            },
        },
        {
            "id": "SEED_MCQ_B31_02",
            "blueprint_id": "SEED_B31_MCQ_FAMILY",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "MCQ",
            "muc_do": "TH",
            "keywords": ["danh sách", "xâu kí tự", "split"],
            "question_json": {
                "cau_hoi": "Trong bài toán thực hành đếm số từ của một câu văn bản `cau`, phương thức nào của xâu kí tự thường được dùng để tách câu thành danh sách các từ trước khi duyệt?",
                "A": "cau.find()",
                "B": "cau.split()",
                "C": "cau.append()",
                "D": "cau.upper()",
                "dap_an": "B",
                "giai_thich": "Phương thức `split()` tách xâu thành danh sách các từ theo khoảng trắng để xử lý kết hợp danh sách và xâu.",
            },
        },
        {
            "id": "SEED_MCQ_B32_01",
            "blueprint_id": "SEED_B32_MCQ_FAMILY",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "MCQ",
            "muc_do": "NB",
            "keywords": ["cấu trúc điều khiển", "ôn tập"],
            "question_json": {
                "cau_hoi": "Ba cấu trúc điều khiển cơ bản trong lập trình Python đã học ở Chủ đề F Tin học 10 gồm những cấu trúc nào?",
                "A": "Tuần tự, rẽ nhánh và lặp",
                "B": "Nhập tệp, xuất tệp và kết nối mạng",
                "C": "Kế thừa, đa hình và đóng gói",
                "D": "Chỉ có cấu trúc tuần tự và khai báo lớp",
                "dap_an": "A",
                "giai_thich": "Theo SGK Bài 32, ba cấu trúc điều khiển cơ bản là tuần tự, rẽ nhánh (`if/elif/else`) và lặp (`for`, `while`).",
            },
        },
        {
            "id": "SEED_MCQ_B32_02",
            "blueprint_id": "SEED_B32_MCQ_FAMILY",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "MCQ",
            "muc_do": "TH",
            "keywords": ["list", "str", "bất biến"],
            "question_json": {
                "cau_hoi": "Khi so sánh kiểu danh sách (`list`) và kiểu xâu kí tự (`str`) trong Python, điểm khác biệt đúng nhất là gì?",
                "A": "Danh sách cho phép thay đổi trực tiếp phần tử qua chỉ số, còn xâu kí tự là bất biến",
                "B": "Xâu kí tự dùng được hàm `len()` còn danh sách không dùng được `len()`",
                "C": "Danh sách không thể duyệt bằng vòng lặp `for`",
                "D": "Xâu kí tự đánh chỉ số từ 1 còn danh sách đánh chỉ số từ 0",
                "dap_an": "A",
                "giai_thich": "Cả `list` và `str` đều đánh chỉ số từ 0, dùng được `len()` và `for`, nhưng `list` khả biến còn `str` bất biến.",
            },
        },
    ]


def _build_true_false_specs() -> list[dict[str, Any]]:
    """14 câu TRUE_FALSE (0 câu nào dùng mẫu đơn điệu [True, False, True, False])."""
    return [
        {
            "id": "SEED_TF_B16_01",
            "blueprint_id": "TF_B16_MODES",
            "bai_hoc": "Bài 16",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["print", "biểu thức"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn lệnh Python sau:\n```python\nprint(17 // 5)\nprint(17 % 5)\nprint(2 ** 3)\n```",
                "a": {"menh_de": "Dòng lệnh đầu tiên in ra kết quả là 3.", "dap_an": True, "giai_thich": "`17 // 5 == 3`."},
                "b": {"menh_de": "Dòng lệnh thứ hai in ra kết quả là 2.", "dap_an": True, "giai_thich": "`17 % 5 == 2`."},
                "c": {"menh_de": "Dòng lệnh thứ ba tính phép nhân 2 * 3 nên in ra 6.", "dap_an": False, "giai_thich": "`2 ** 3 == 8`."},
                "d": {"menh_de": "Cả ba câu lệnh `print()` đều xuất kết quả trên cùng một dòng duy nhất.", "dap_an": False, "giai_thich": "Mỗi `print()` mặc định xuống dòng."},
            },
        },
        {
            "id": "SEED_TF_B17_01",
            "blueprint_id": "TF_B17_VARS",
            "bai_hoc": "Bài 17",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["biến", "lệnh gán"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn lệnh gán biến trong Python:\n```python\nx, y = 10, 4\nx = x + y\n```",
                "a": {"menh_de": "Sau dòng lệnh đầu tiên, biến `x` có giá trị 10 và `y` có giá trị 4.", "dap_an": True, "giai_thich": "Python hỗ trợ gán đồng thời nhiều biến."},
                "b": {"menh_de": "Sau dòng lệnh thứ hai, biến `x` nhận giá trị mới là 14.", "dap_an": True, "giai_thich": "`10 + 4 = 14`."},
                "c": {"menh_de": "Trong Python phải khai báo kiểu `int x` trước khi gán `x = 10`.", "dap_an": False, "giai_thich": "Python tự xác định kiểu dữ liệu khi gán."},
                "d": {"menh_de": "Biểu thức `x // y` sau hai dòng lệnh trên có giá trị bằng 3.", "dap_an": True, "giai_thich": "`14 // 4 == 3`."},
            },
        },
        {
            "id": "SEED_TF_B18_01",
            "blueprint_id": "B18_TF_IO",
            "bai_hoc": "Bài 18",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["input", "int", "float", "type"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn chương trình nhập tuổi và điểm trung bình:\n```python\ntuoi = input()\ndiem = float(input())\n```",
                "a": {"menh_de": "Nếu người dùng nhập `16` cho dòng đầu, biểu thức `type(tuoi) == str` cho giá trị True.", "dap_an": True, "giai_thich": "`input()` trả về `str`."},
                "b": {"menh_de": "Nếu người dùng nhập `8.5` cho dòng hai, biến `diem` có kiểu `float`.", "dap_an": True, "giai_thich": "`float('8.5')` cho số thực `8.5`."},
                "c": {"menh_de": "Có thể thực hiện ngay phép tính `tuoi + 1` mà không cần chuyển kiểu `int(tuoi)`.", "dap_an": False, "giai_thich": "Cộng `str` với `int` gây `TypeError`."},
                "d": {"menh_de": "Nếu người dùng nhập `9` cho dòng hai thì `float('9')` vẫn chạy thành công và cho `9.0`.", "dap_an": True, "giai_thich": "`float('9') == 9.0`."},
            },
        },
        {
            "id": "SEED_TF_B19_01",
            "blueprint_id": "B19_TF_BRANCH",
            "bai_hoc": "Bài 19",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["if", "elif", "rẽ nhánh"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn lệnh xếp loại điểm kiểm tra `d`:\n```python\nif d >= 8:\n    loai = 'Gioi'\nelif d >= 6.5:\n    loai = 'Kha'\nelse:\n    loai = 'Dat'\n```",
                "a": {"menh_de": "Khi `d = 8.0`, biến `loai` nhận giá trị `'Gioi'` và bỏ qua các nhánh phía sau.", "dap_an": True, "giai_thich": "`8.0 >= 8` đúng."},
                "b": {"menh_de": "Khi `d = 7.0`, biến `loai` nhận giá trị `'Kha'`.", "dap_an": True, "giai_thich": "`7.0 < 8` nhưng `7.0 >= 6.5` đúng."},
                "c": {"menh_de": "Khi `d = 6.5`, biến `loai` nhận giá trị `'Dat'`.", "dap_an": False, "giai_thich": "`6.5 >= 6.5` đúng nên nhận `'Kha'`."},
                "d": {"menh_de": "Nếu thay `elif d >= 6.5:` bằng câu lệnh `if d >= 6.5:` độc lập, khi `d = 9` biến `loai` sẽ bị ghi đè thành `'Kha'`.", "dap_an": True, "giai_thich": "Câu lệnh `if` độc lập thứ hai vẫn chạy vì `9 >= 6.5`."},
            },
        },
        {
            "id": "SEED_TF_B20_01",
            "blueprint_id": "B20_TF_FOR_RANGE",
            "bai_hoc": "Bài 20",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["for", "range"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn mã đếm số chẵn:\n```python\ndem = 0\nfor i in range(1, 10):\n    if i % 2 == 0:\n        dem = dem + 1\n```",
                "a": {"menh_de": "Vòng lặp thực hiện đúng 9 lượt ứng với `i` từ 1 đến 9.", "dap_an": True, "giai_thich": "`range(1, 10)` sinh 1..9."},
                "b": {"menh_de": "Số 10 không nằm trong vùng giá trị của `range(1, 10)`.", "dap_an": True, "giai_thich": "Giá trị `stop = 10` không được bao gồm."},
                "c": {"menh_de": "Sau khi vòng lặp kết thúc, giá trị của `dem` bằng 5.", "dap_an": False, "giai_thich": "Các số chẵn là 2, 4, 6, 8 nên `dem == 4`."},
                "d": {"menh_de": "Nếu đặt `dem = 0` bên trong thân vòng `for`, kết quả cuối cùng của `dem` sẽ bằng 0.", "dap_an": True, "giai_thich": "Ở lượt cuối `i = 9` lẻ nên `dem` bị xóa về 0."},
            },
        },
        {
            "id": "SEED_TF_B22_01",
            "blueprint_id": "B22_TF_LIST_SLICE",
            "bai_hoc": "Bài 22",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["list", "chỉ số", "append"],
            "question_json": {
                "cau_hoi_chung": "Cho danh sách `A = [4, 7, 11, 15]` và thực hiện lần lượt:\n```python\nA[1] = 9\nA.append(20)\n```",
                "a": {"menh_de": "Độ dài mới của danh sách `A` là 5.", "dap_an": True, "giai_thich": "Thêm 1 phần tử vào danh sách 4 phần tử."},
                "b": {"menh_de": "Phần tử `A[0]` bị đổi thành 9 sau lệnh `A[1] = 9`.", "dap_an": False, "giai_thich": "`A[1]` là phần tử thứ hai."},
                "c": {"menh_de": "Phần tử cuối cùng `A[len(A) - 1]` có giá trị là 20.", "dap_an": True, "giai_thich": "`append(20)` thêm vào cuối."},
                "d": {"menh_de": "Danh sách trong Python có thể thay đổi trực tiếp giá trị phần tử theo chỉ số.", "dap_an": True, "giai_thich": "`list` là khả biến."},
            },
        },
        {
            "id": "SEED_TF_B24_01",
            "blueprint_id": "B24_TF_STR",
            "bai_hoc": "Bài 24",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["str", "xâu kí tự", "in"],
            "question_json": {
                "cau_hoi_chung": "Cho xâu kí tự `s = 'Python 10'`.",
                "a": {"menh_de": "Giá trị của `len(s)` bằng 8.", "dap_an": False, "giai_thich": "`'Python 10'` gồm 9 kí tự tính cả dấu cách."},
                "b": {"menh_de": "Biểu thức `'tho' in s` trả về giá trị True.", "dap_an": True, "giai_thich": "`'tho'` là xâu con của `'Python 10'`."},
                "c": {"menh_de": "Biểu thức `'python' in s` trả về giá trị False do Python phân biệt chữ hoa và chữ thường.", "dap_an": True, "giai_thich": "`'P'` viết hoa khác `'p'`."},
                "d": {"menh_de": "Kí tự `s[0]` có giá trị là `'P'`.", "dap_an": True, "giai_thich": "Chỉ số 0 là kí tự đầu tiên."},
            },
        },
        {
            "id": "SEED_TF_B26_01",
            "blueprint_id": "B26_TF_FUNC_DEF",
            "bai_hoc": "Bài 26",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "VD",
            "keywords": ["def", "return", "hàm"],
            "question_json": {
                "cau_hoi_chung": "Xét hai hàm Python sau:\n```python\ndef f1(x):\n    print(x * 2)\n\ndef f2(x):\n    return x * 2\n```",
                "a": {"menh_de": "Khi thực hiện `a = f2(6)`, biến `a` nhận giá trị số nguyên `12`.", "dap_an": True, "giai_thich": "`f2` trả về `12` qua `return`."},
                "b": {"menh_de": "Biểu thức `f2(4) + f2(5)` cho kết quả bằng 18.", "dap_an": True, "giai_thich": "`8 + 10 = 18`."},
                "c": {"menh_de": "Khi thực hiện `b = f1(6)`, biến `b` nhận giá trị số nguyên `12`.", "dap_an": False, "giai_thich": "`f1` không có `return` nên trả về `None`."},
                "d": {"menh_de": "Một hàm trong Python bắt buộc phải có lệnh `print()` bên trong mới hợp lệ.", "dap_an": False, "giai_thich": "Hàm không bắt buộc có `print()`."},
            },
        },
        {
            "id": "SEED_TF_B28_01",
            "blueprint_id": "TF_B28_SCOPE",
            "bai_hoc": "Bài 28",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "VD",
            "keywords": ["global", "biến cục bộ", "biến toàn cục"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn chương trình về phạm vi biến:\n```python\nn = 10\ndef doi_gia_tri():\n    n = 25\n    return n\n\nkq = doi_gia_tri()\n```",
                "a": {"menh_de": "Biến `n` được gán `n = 25` bên trong hàm là biến cục bộ của hàm `doi_gia_tri`.", "dap_an": True, "giai_thich": "Không có `global n` nên `n` trong hàm là biến cục bộ."},
                "b": {"menh_de": "Sau khi gọi hàm, biến `n` ở bên ngoài hàm vẫn giữ giá trị là `10`.", "dap_an": True, "giai_thich": "Biến toàn cục không bị ghi đè."},
                "c": {"menh_de": "Biến `kq` nhận giá trị là `10`.", "dap_an": False, "giai_thich": "Hàm trả về `25`."},
                "d": {"menh_de": "Nếu thêm dòng `global n` ở đầu thân hàm `doi_gia_tri`, biến `n` bên ngoài sẽ đổi thành `25`.", "dap_an": True, "giai_thich": "`global n` cho phép cập nhật biến toàn cục."},
            },
        },
        {
            "id": "SEED_TF_B29_01",
            "blueprint_id": "B29_TF_ERROR",
            "bai_hoc": "Bài 29",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["SyntaxError", "ZeroDivisionError", "ValueError"],
            "question_json": {
                "cau_hoi_chung": "Xét việc phân loại lỗi trong chương trình Python theo SGK Tin học 10:",
                "a": {"menh_de": "Viết thiếu dấu hai chấm `:` ở cuối dòng `for i in range(5)` là lỗi cú pháp (`SyntaxError`).", "dap_an": True, "giai_thich": "Sai quy tắc cú pháp là `SyntaxError`."},
                "b": {"menh_de": "Thực hiện `int('abc')` khi chương trình đang chạy sẽ gây ngoại lệ `ValueError`.", "dap_an": True, "giai_thich": "Xâu `'abc'` không phải biểu diễn số nguyên."},
                "c": {"menh_de": "Chia một số cho 0 (`10 / 0`) là lỗi cú pháp phát hiện trước khi chạy chương trình.", "dap_an": False, "giai_thich": "`10 / 0` gây ngoại lệ runtime `ZeroDivisionError`."},
                "d": {"menh_de": "Lỗi lôgic luôn khiến Python dừng đột ngột và in thông báo lỗi đỏ.", "dap_an": False, "giai_thich": "Lỗi lôgic không dừng chương trình nhưng cho kết quả sai."},
            },
        },
        {
            "id": "SEED_TF_B31_01",
            "blueprint_id": "SEED_B31_TF_FAMILY",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "VD",
            "keywords": ["chương trình con", "danh sách", "kiểm thử"],
            "question_json": {
                "cau_hoi_chung": "Xét hàm tìm vị trí đầu tiên của phần tử `x` trong danh sách `ds`:\n```python\ndef tim_vi_tri(ds, x):\n    for i in range(len(ds)):\n        if ds[i] == x:\n            return i\n    return -1\n```",
                "a": {"menh_de": "Với `ds = [5, 8, 5, 2]` và `x = 5`, hàm trả về `0`.", "dap_an": True, "giai_thich": "`ds[0] == 5` thỏa ngay lượt đầu."},
                "b": {"menh_de": "Với `ds = [5, 8, 5, 2]` và `x = 9`, hàm trả về `-1`.", "dap_an": True, "giai_thich": "Không tìm thấy `9` nên trả về `-1`."},
                "c": {"menh_de": "Nếu danh sách `ds` rỗng (`[]`), hàm sẽ báo lỗi `IndexError`.", "dap_an": False, "giai_thich": "`range(0)` không lặp và trả về `-1` an toàn."},
                "d": {"menh_de": "Đặt `return -1` bên trong nhánh `else` của `if` sẽ làm hàm dừng sai ngay ở phần tử đầu tiên.", "dap_an": True, "giai_thich": "Hàm sẽ kết thúc sớm trước khi duyệt hết danh sách."},
            },
        },
        {
            "id": "SEED_TF_B31_02",
            "blueprint_id": "SEED_B31_TF_FAMILY",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["biến đếm", "tích lũy", "thống kê"],
            "question_json": {
                "cau_hoi_chung": "Xét hàm đếm số từ dài hơn `k` kí tự:\n```python\ndef dem_tu_dai(cau, k):\n    dem = 0\n    for tu in cau.split():\n        if len(tu) > k:\n            dem += 1\n    return dem\n```",
                "a": {"menh_de": "Với `cau = 'Tin hoc lop 10'` và `k = 2`, hàm trả về `3`.", "dap_an": True, "giai_thich": "Các từ có độ dài `> 2` là `'Tin'`, `'hoc'`, `'lop'` (3 từ)."},
                "b": {"menh_de": "Với `cau = ''` (xâu rỗng) và `k = 3`, hàm trả về `0`.", "dap_an": True, "giai_thich": "`''.split()` cho danh sách rỗng nên `dem == 0`."},
                "c": {"menh_de": "Phương thức `cau.split()` tự động bỏ qua các khoảng trắng thừa liên tiếp.", "dap_an": True, "giai_thich": "`split()` không đối số gộp mọi khoảng trắng liên tiếp."},
                "d": {"menh_de": "Từ có độ dài đúng bằng `k` cũng được tính vào biến `dem`.", "dap_an": False, "giai_thich": "Điều kiện là `len(tu) > k` nên độ dài bằng `k` không được đếm."},
            },
        },
        {
            "id": "SEED_TF_B32_01",
            "blueprint_id": "SEED_B32_TF_FAMILY",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "VD",
            "keywords": ["tái sử dụng", "tham số", "return"],
            "question_json": {
                "cau_hoi_chung": "Xét chương trình ôn tập xử lý danh sách điểm:\n```python\ndef loc_diem_dat(ds):\n    kq = []\n    for d in ds:\n        if d >= 5.0:\n            kq.append(d)\n    return kq\n```",
                "a": {"menh_de": "Khi gọi `loc_diem_dat([4.5, 5.0, 8.0])`, hàm trả về danh sách `[5.0, 8.0]`.", "dap_an": True, "giai_thich": "Hai phần tử `>= 5.0` được thêm vào `kq`."},
                "b": {"menh_de": "Biến `kq` bên trong hàm là biến cục bộ của hàm `loc_diem_dat`.", "dap_an": True, "giai_thich": "`kq` được khởi tạo trong thân hàm."},
                "c": {"menh_de": "Danh sách gốc truyền vào đối số bị xóa mất các phần tử nhỏ hơn `5.0`.", "dap_an": False, "giai_thich": "Hàm tạo danh sách mới `kq`, không sửa danh sách gốc."},
                "d": {"menh_de": "Khi mọi phần tử trong `ds` đều nhỏ hơn `5.0`, hàm trả về danh sách rỗng `[]`.", "dap_an": True, "giai_thich": "`kq` giữ nguyên giá trị khởi tạo `[]`."},
            },
        },
        {
            "id": "SEED_TF_B32_02",
            "blueprint_id": "SEED_B32_TF_FAMILY",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "TRUE_FALSE",
            "muc_do": "TH",
            "keywords": ["quy trình", "list", "str"],
            "question_json": {
                "cau_hoi_chung": "Xét đoạn mã chuẩn hóa và đếm từ khóa trong bài ôn tập:\n```python\ns = 'Python Tin10 python'\ntu = s.lower().split()\n```",
                "a": {"menh_de": "Sau hai dòng lệnh trên, `tu` là danh sách `['python', 'tin10', 'python']`.", "dap_an": True, "giai_thich": "`lower()` đổi về chữ thường rồi `split()` tách từ."},
                "b": {"menh_de": "Xâu gốc `s` bị biến đổi thành chữ thường sau khi gọi `s.lower()`.", "dap_an": False, "giai_thich": "`str` là bất biến; `s.lower()` trả về xâu mới."},
                "c": {"menh_de": "Biểu thức `len(tu)` có giá trị bằng `3`.", "dap_an": True, "giai_thich": "Danh sách `tu` có 3 phần tử."},
                "d": {"menh_de": "Biểu thức `tu.count('python')` trả về `2`.", "dap_an": True, "giai_thich": "`'python'` xuất hiện 2 lần trong `tu`."},
            },
        },
    ]


def _build_short_answer_specs() -> list[dict[str, Any]]:
    """15 câu SHORT_ANSWER chuẩn Tin học 10 KNTT (không list comprehension, không kích hoạt Redactor)."""
    return [
        {
            "id": "SEED_SA_B17_01",
            "blueprint_id": "B17_SA_SWAP_UPDATE",
            "bai_hoc": "Bài 17",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["biến", "lệnh gán"],
            "question_json": {
                "cau_hoi": "Cho đoạn lệnh Python:\n```python\na = 6\nb = 4\na = a + b\nb = a - b\nprint(a * b)\n```\nGiá trị in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "60",
                "giai_thich": "Sau `a = a + b`, `a = 10`. Tiếp theo `b = 10 - 4 = 6`. Vậy `a * b = 60`.",
            },
        },
        {
            "id": "SEED_SA_B18_01",
            "blueprint_id": "B18_SA_CAST_CALC",
            "bai_hoc": "Bài 18",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["int", "str", "chuyển kiểu"],
            "question_json": {
                "cau_hoi": "Cho đoạn lệnh Python:\n```python\ns1 = '15'\ns2 = '25'\nprint(int(s1) + int(s2))\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "40",
                "giai_thich": "`int('15') + int('25') = 15 + 25 = 40`.",
            },
        },
        {
            "id": "SEED_SA_B19_01",
            "blueprint_id": "B19_SA_BRANCH",
            "bai_hoc": "Bài 19",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["if", "rẽ nhánh"],
            "question_json": {
                "cau_hoi": "Cho đoạn mã Python:\n```python\nx = 23\nif x % 5 == 0:\n    kq = x // 5\nelif x % 5 >= 3:\n    kq = x // 5 + 1\nelse:\n    kq = x // 5 - 1\nprint(kq)\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "5",
                "giai_thich": "`23 % 5 = 3 >= 3` nên `kq = 23 // 5 + 1 = 5`.",
            },
        },
        {
            "id": "SEED_SA_B20_01",
            "blueprint_id": "B20_SA_FOR_ODD",
            "bai_hoc": "Bài 20",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["for", "range"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình:\n```python\ntong = 0\nfor i in range(2, 11, 2):\n    tong = tong + i\nprint(tong)\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "30",
                "giai_thich": "`2 + 4 + 6 + 8 + 10 = 30`.",
            },
        },
        {
            "id": "SEED_SA_B21_01",
            "blueprint_id": "B21_SA_WHILE_ACC",
            "bai_hoc": "Bài 21",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["while", "lặp"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình:\n```python\nn = 1\ndem = 0\nwhile n < 25:\n    n = n * 2\n    dem = dem + 1\nprint(dem)\n```\nGiá trị của `dem` in ra là bao nhiêu?",
                "dap_an_ngan": "5",
                "giai_thich": "`n` tăng qua 2, 4, 8, 16, 32 (5 lượt lặp) rồi dừng khi `n = 32 >= 25`.",
            },
        },
        {
            "id": "SEED_SA_B23_01",
            "blueprint_id": "B23_SA_LIST_OPS",
            "bai_hoc": "Bài 23",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["del", "append", "danh sách"],
            "question_json": {
                "cau_hoi": "Cho đoạn lệnh:\n```python\nds = [3, 6, 9, 12, 15]\ndel ds[2]\nds.append(4)\nprint(sum(ds))\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "40",
                "giai_thich": "Xóa `ds[2]` (giá trị 9) còn `[3, 6, 12, 15]`, thêm `4` thành `[3, 6, 12, 15, 4]`. Tổng `3 + 6 + 12 + 15 + 4 = 40`.",
            },
        },
        {
            "id": "SEED_SA_B25_01",
            "blueprint_id": "B25_SA_STR_SPLIT",
            "bai_hoc": "Bài 25",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["split", "join", "find"],
            "question_json": {
                "cau_hoi": "Cho đoạn lệnh xử lý xâu:\n```python\ns = 'lap trinh python co ban'\ntu = s.split()\nprint(len(tu))\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "5",
                "giai_thich": "`s.split()` tách xâu thành 5 từ `['lap', 'trinh', 'python', 'co', 'ban']`, nên `len(tu) == 5`.",
            },
        },
        {
            "id": "SEED_SA_B26_01",
            "blueprint_id": "B26_SA_FUNC_CALL",
            "bai_hoc": "Bài 26",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["def", "return", "gọi hàm"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình:\n```python\ndef binh_phuong(x):\n    return x * x\n\nprint(binh_phuong(3) + binh_phuong(4))\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "25",
                "giai_thich": "`binh_phuong(3) = 9`, `binh_phuong(4) = 16`, tổng `9 + 16 = 25`.",
            },
        },
        {
            "id": "SEED_SA_B27_01",
            "blueprint_id": "SA_B27_DEFAULT_PARAM",
            "bai_hoc": "Bài 27",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["tham số", "đối số", "hàm"],
            "question_json": {
                "cau_hoi": "Cho hàm và lời gọi:\n```python\ndef tinh(a, b, c):\n    return a * b - c\n\nprint(tinh(4, 7, 5))\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "23",
                "giai_thich": "Truyền đối số `a = 4, b = 7, c = 5`, hàm trả về `4 * 7 - 5 = 23`.",
            },
        },
        {
            "id": "SEED_SA_B28_01",
            "blueprint_id": "B28_SA_SCOPE",
            "bai_hoc": "Bài 28",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["global", "phạm vi biến"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình:\n```python\ntong = 5\ndef tang(k):\n    global tong\n    tong = tong + k\n\ntang(7)\ntang(4)\nprint(tong)\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "16",
                "giai_thich": "Vì có `global tong`, lần gọi `tang(7)` đổi `tong` thành 12, lần gọi `tang(4)` đổi `tong` thành 16.",
            },
        },
        {
            "id": "SEED_SA_B30_01",
            "blueprint_id": "B30_SA_TRACE_CORR",
            "bai_hoc": "Bài 30",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["lỗi lôgic", "kiểm thử"],
            "question_json": {
                "cau_hoi": "Một học sinh viết hàm tính tổng các số từ 1 đến `n` nhưng bị lỗi biên như sau:\n```python\ndef tong_den(n):\n    s = 0\n    for i in range(1, n):\n        s = s + i\n    return s\n\nprint(tong_den(5))\n```\nChương trình trên in ra màn hình kết quả là bao nhiêu?",
                "dap_an_ngan": "10",
                "giai_thich": "Do viết `range(1, n)` thay vì `range(1, n + 1)`, vòng lặp chỉ cộng `1 + 2 + 3 + 4 = 10`.",
            },
        },
        {
            "id": "SEED_SA_B31_01",
            "blueprint_id": "SEED_B31_SA_FAMILY",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["thống kê", "biến đếm"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình thống kê:\n```python\ndiem = [6, 8, 9, 5, 10, 7, 8]\ndem = 0\nfor x in diem:\n    if x >= 8:\n        dem += 1\nprint(dem)\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "4",
                "giai_thich": "Các phần tử `>= 8` trong danh sách là `8, 9, 10, 8` gồm 4 phần tử.",
            },
        },
        {
            "id": "SEED_SA_B31_02",
            "blueprint_id": "SEED_B31_SA_FAMILY",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "VD",
            "keywords": ["chương trình con", "xâu kí tự"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình thực hành:\n```python\ndef dem_so_chan(ds):\n    d = 0\n    for x in ds:\n        if x % 2 == 0:\n            d += 1\n    return d\n\nprint(dem_so_chan([3, 4, 10, 7, 8]))\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "3",
                "giai_thich": "Ba số chẵn trong danh sách là `4, 10, 8` nên hàm trả về `3`.",
            },
        },
        {
            "id": "SEED_SA_B32_01",
            "blueprint_id": "SEED_B32_SA_FAMILY",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "TH",
            "keywords": ["ôn tập", "xâu", "danh sách"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình (chuẩn Tin học 10 sử dụng vòng lặp `for` và `append`):\n```python\nchuoi = '12,15,8,20'\nds = []\nfor x in chuoi.split(','):\n    ds.append(int(x))\nprint(max(ds) - min(ds))\n```\nKết quả in ra là bao nhiêu?",
                "dap_an_ngan": "12",
                "giai_thich": "Danh sách số nguyên thu được là `[12, 15, 8, 20]`. Hiệu `20 - 8 = 12`.",
            },
        },
        {
            "id": "SEED_SA_B32_02",
            "blueprint_id": "SEED_B32_SA_FAMILY",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "SHORT_ANSWER",
            "muc_do": "VD",
            "keywords": ["tái sử dụng", "hàm", "danh sách"],
            "question_json": {
                "cau_hoi": "Cho đoạn chương trình ôn tập:\n```python\ndef tong_duong(ds):\n    s = 0\n    for x in ds:\n        if x > 0:\n            s += x\n    return s\n\nprint(tong_duong([-4, 7, 0, 5, -2]))\n```\nKết quả in ra màn hình là bao nhiêu?",
                "dap_an_ngan": "12",
                "giai_thich": "Hai số dương là `7` và `5`, tổng `7 + 5 = 12`.",
            },
        },
    ]


def _fix_tf_b31_02_statement(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for item in specs:
        if item["id"] == "SEED_TF_B31_02":
            item["question_json"]["a"] = {
                "menh_de": "Với `cau = 'Tin hoc lop 10'` và `k = 2`, hàm trả về `3`.",
                "dap_an": True,
                "giai_thich": "Các từ có độ dài `> 2` là `'Tin'`, `'hoc'`, `'lop'` (3 từ).",
            }
    return specs


def _build_essay_code_specs() -> list[dict[str, Any]]:
    """
    34 câu ESSAY_CODE (đúng 2 câu/bài × 17 bài `Bài 16`–`Bài 32`), mỗi câu đều có
    `2 visible_tests` + `4 hidden_tests` (`total_tests == 6`), 100% đúng ngữ pháp Tin 10 KNTT.
    """
    return [
        # ==================== BÀI 16 (2 EC: không dùng input()) ====================
        {
            "id": "SEED_EC_B16_01",
            "blueprint_id": "SEED_B16_EC_FAMILY",
            "bai_hoc": "Bài 16",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["a", "b"],
            "keywords": ["print", "biểu thức"],
            "question_json": {
                "tinh_huong": "Trong bước làm quen với chế độ soạn thảo Python, cho trước hai số nguyên `a = 12` và `b = 5`.",
                "yeu_cau_hoc_sinh": "Viết chương trình bắt đầu bằng `a = 12` và `b = 5` (không dùng `input()`), sử dụng lệnh `print()` để in ra trên 2 dòng lần lượt: tổng `a + b` và tích `a * b`.",
                "dap_an_mau": "a = 12\nb = 5\nprint(a + b)\nprint(a * b)\n",
                "giai_thich": "Khởi tạo hai biến `a`, `b` và dùng hai câu lệnh `print()` in giá trị biểu thức `a + b` và `a * b`.",
                "tieu_chi_cham_diem": [
                    "Viết đúng hai lệnh gán a, b và sử dụng print() (0.4đ)",
                    "Tính và in chính xác tổng và tích trên 2 dòng (0.4đ)",
                    "Đạt chính xác trên toàn bộ ca kiểm thử ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {"require_calls": ["print"], "forbid_calls": ["input"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"a": 12, "b": 5}, "expected_stdout": "17\n60"},
                    {"name": "vis_2", "var_overrides": {"a": 4, "b": 7}, "expected_stdout": "11\n28"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"a": 0, "b": 9}, "expected_stdout": "9\n0"},
                    {"name": "hid_2", "var_overrides": {"a": -5, "b": 6}, "expected_stdout": "1\n-30"},
                    {"name": "hid_3", "var_overrides": {"a": 15, "b": 10}, "expected_stdout": "25\n150"},
                    {"name": "hid_4", "var_overrides": {"a": -3, "b": -4}, "expected_stdout": "-7\n12"},
                ],
            },
        },
        {
            "id": "SEED_EC_B16_02",
            "blueprint_id": "SEED_B16_EC_FAMILY",
            "bai_hoc": "Bài 16",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["so_keo", "so_em"],
            "keywords": ["print", "chia nguyên", "chia dư"],
            "question_json": {
                "tinh_huong": "Cô giáo chia đều `so_keo = 29` chiếc kẹo cho `so_em = 6` học sinh.",
                "yeu_cau_hoc_sinh": "Viết chương trình bắt đầu bằng `so_keo = 29` và `so_em = 6` (không dùng `input()`), tính và in trên cùng 1 dòng cách nhau bởi dấu cách: số kẹo mỗi em nhận được (`//`) và số kẹo còn dư (`%`).",
                "dap_an_mau": "so_keo = 29\nso_em = 6\nprint(so_keo // so_em, so_keo % so_em)\n",
                "giai_thich": "Dùng toán tử chia lấy thương nguyên `//` và chia lấy số dư `%`, in hai kết quả trong một lệnh `print()`.",
                "tieu_chi_cham_diem": [
                    "Khởi tạo đúng hai biến so_keo, so_em (0.3đ)",
                    "Sử dụng đúng phép toán // và % trong Python (0.5đ)",
                    "Đạt chính xác trên các bộ số liệu ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {"require_calls": ["print"], "forbid_calls": ["input"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"so_keo": 29, "so_em": 6}, "expected_stdout": "4 5"},
                    {"name": "vis_2", "var_overrides": {"so_keo": 20, "so_em": 5}, "expected_stdout": "4 0"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"so_keo": 3, "so_em": 7}, "expected_stdout": "0 3"},
                    {"name": "hid_2", "var_overrides": {"so_keo": 45, "so_em": 8}, "expected_stdout": "5 5"},
                    {"name": "hid_3", "var_overrides": {"so_keo": 0, "so_em": 4}, "expected_stdout": "0 0"},
                    {"name": "hid_4", "var_overrides": {"so_keo": 100, "so_em": 9}, "expected_stdout": "11 1"},
                ],
            },
        },
        # ==================== BÀI 17 (2 EC: không dùng input()) ====================
        {
            "id": "SEED_EC_B17_01",
            "blueprint_id": "SEED_B17_EC_FAMILY",
            "bai_hoc": "Bài 17",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["dai", "rong"],
            "keywords": ["biến", "lệnh gán"],
            "question_json": {
                "tinh_huong": "Một bảng tin hình chữ nhật có chiều dài `dai = 5.0` mét và chiều rộng `rong = 3.0` mét.",
                "yeu_cau_hoc_sinh": "Viết chương trình bắt đầu bằng `dai = 5.0` và `rong = 3.0` (không dùng `input()`), gán biến `chu_vi` và `dien_tich` rồi in trên 1 dòng cách nhau bởi dấu cách: chu vi trước, diện tích sau.",
                "dap_an_mau": "dai = 5.0\nrong = 3.0\nchu_vi = 2 * (dai + rong)\ndien_tich = dai * rong\nprint(chu_vi, dien_tich)\n",
                "giai_thich": "Tính `chu_vi = 2 * (dai + rong)` và `dien_tich = dai * rong`, sau đó `print(chu_vi, dien_tich)`.",
                "tieu_chi_cham_diem": [
                    "Khai báo và gán đúng biến dai, rong, chu_vi, dien_tich (0.4đ)",
                    "Tính đúng công thức chu vi và diện tích (0.4đ)",
                    "Đạt chính xác trên dữ liệu số thực ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {"min_stmt_count": 3, "forbid_calls": ["input"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"dai": 5.0, "rong": 3.0}, "expected_stdout": "16.0 15.0", "match_mode": "float_tol"},
                    {"name": "vis_2", "var_overrides": {"dai": 4.5, "rong": 2.0}, "expected_stdout": "13.0 9.0", "match_mode": "float_tol"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"dai": 10.2, "rong": 5.5}, "expected_stdout": "31.4 56.1", "match_mode": "float_tol"},
                    {"name": "hid_2", "var_overrides": {"dai": 1.5, "rong": 1.5}, "expected_stdout": "6.0 2.25", "match_mode": "float_tol"},
                    {"name": "hid_3", "var_overrides": {"dai": 8.0, "rong": 2.5}, "expected_stdout": "21.0 20.0", "match_mode": "float_tol"},
                    {"name": "hid_4", "var_overrides": {"dai": 0.5, "rong": 0.4}, "expected_stdout": "1.8 0.2", "match_mode": "float_tol"},
                ],
            },
        },
        {
            "id": "SEED_EC_B17_02",
            "blueprint_id": "SEED_B17_EC_FAMILY",
            "bai_hoc": "Bài 17",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["giay"],
            "keywords": ["lệnh gán", "chia nguyên", "phép toán"],
            "question_json": {
                "tinh_huong": "Đồng hồ bấm giờ thể thao ghi nhận thời gian hoàn thành đường chạy là `giay = 3725` giây.",
                "yeu_cau_hoc_sinh": "Viết chương trình bắt đầu bằng `giay = 3725` (không dùng `input()`), quy đổi ra số giờ, số phút và số giây lẻ còn lại rồi in 3 số nguyên trên cùng 1 dòng (`gio phut giay_le`).",
                "dap_an_mau": "giay = 3725\ngio = giay // 3600\ncon_lai = giay % 3600\nphut = con_lai // 60\ngiay_le = con_lai % 60\nprint(gio, phut, giay_le)\n",
                "giai_thich": "Chia nguyên cho 3600 để lấy giờ, lấy phần dư chia tiếp cho 60 để lấy phút và giây lẻ.",
                "tieu_chi_cham_diem": [
                    "Gán biến giay và dùng phép chia //, % hợp lý (0.4đ)",
                    "Quy đổi đúng giờ, phút, giây lẻ (0.4đ)",
                    "Đạt chính xác trên các mốc biên 0 giây và tròn giờ (0.2đ)",
                ],
                "ast_rubric_checks": {"min_stmt_count": 3, "forbid_calls": ["input"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"giay": 3725}, "expected_stdout": "1 2 5"},
                    {"name": "vis_2", "var_overrides": {"giay": 125}, "expected_stdout": "0 2 5"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"giay": 0}, "expected_stdout": "0 0 0"},
                    {"name": "hid_2", "var_overrides": {"giay": 3600}, "expected_stdout": "1 0 0"},
                    {"name": "hid_3", "var_overrides": {"giay": 59}, "expected_stdout": "0 0 59"},
                    {"name": "hid_4", "var_overrides": {"giay": 7384}, "expected_stdout": "2 3 4"},
                ],
            },
        },
        # ==================== BÀI 18 (2 EC: EC_BMI_CALC) ====================
        {
            "id": "SEED_EC_B18_01",
            "blueprint_id": "EC_BMI_CALC",
            "bai_hoc": "Bài 18",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "stdin_stdout",
            "keywords": ["input", "float", "chuyển kiểu"],
            "question_json": {
                "tinh_huong": "Trạm thời tiết tự động đọc nhiệt độ theo độ C (`c`) và cần đổi sang độ F theo công thức `f = c * 9 / 5 + 32`.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập một số thực `c` từ bàn phím, tính nhiệt độ độ F tương ứng và in ra làm tròn đến 1 chữ số thập phân (dùng `round(f, 1)`).",
                "dap_an_mau": "c = float(input())\nf = c * 9 / 5 + 32\nprint(round(f, 1))\n",
                "giai_thich": "Dùng `float(input())` đọc số thực `c`, tính `f = c * 9 / 5 + 32` và in `round(f, 1)`.",
                "tieu_chi_cham_diem": [
                    "Đọc và chuyển kiểu float(input()) đúng chuẩn Bài 18 (0.4đ)",
                    "Tính đúng công thức quy đổi độ F và làm tròn (0.4đ)",
                    "Vượt qua các bộ test nhiệt độ âm và 0 độ (0.2đ)",
                ],
                "ast_rubric_checks": {"require_input": True, "require_calls": ["float"]},
                "visible_tests": [
                    {"name": "vis_1", "stdin": "25\n", "expected_stdout": "77.0", "match_mode": "float_tol"},
                    {"name": "vis_2", "stdin": "10\n", "expected_stdout": "50.0", "match_mode": "float_tol"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "stdin": "0\n", "expected_stdout": "32.0", "match_mode": "float_tol"},
                    {"name": "hid_2", "stdin": "-10\n", "expected_stdout": "14.0", "match_mode": "float_tol"},
                    {"name": "hid_3", "stdin": "37.5\n", "expected_stdout": "99.5", "match_mode": "float_tol"},
                    {"name": "hid_4", "stdin": "100\n", "expected_stdout": "212.0", "match_mode": "float_tol"},
                ],
            },
        },
        {
            "id": "SEED_EC_B18_02",
            "blueprint_id": "EC_BMI_CALC",
            "bai_hoc": "Bài 18",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["can_nang", "chieu_cao"],
            "keywords": ["float", "biểu thức", "BMI"],
            "question_json": {
                "tinh_huong": "Phòng y tế học đường ghi nhận cân nặng `can_nang = 56` (kg) và chiều cao `chieu_cao = 1.65` (m).",
                "yeu_cau_hoc_sinh": "Viết chương trình tính chỉ số `bmi = can_nang / (chieu_cao ** 2)` từ hai biến `can_nang`, `chieu_cao` và in ra `'Gay'` nếu `bmi < 18.5`, `'Binh_Thuong'` nếu `18.5 <= bmi < 25.0`, `'Thua_Can'` nếu `bmi >= 25.0`.",
                "dap_an_mau": (
                    "can_nang = 56\nchieu_cao = 1.65\nbmi = can_nang / (chieu_cao ** 2)\n"
                    "if bmi < 18.5:\n    print('Gay')\nelif bmi < 25.0:\n    print('Binh_Thuong')\nelse:\n    print('Thua_Can')\n"
                ),
                "giai_thich": "Tính `bmi = can_nang / (chieu_cao ** 2)` và phân loại qua 3 ngưỡng `< 18.5`, `< 25.0` và `>= 25.0`.",
                "tieu_chi_cham_diem": [
                    "Tính chính xác biểu thức BMI với lũy thừa ** 2 (0.4đ)",
                    "Phân loại đúng 3 mức thể trạng (0.4đ)",
                    "Xử lý chính xác các ca biên 18.5 và 25.0 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_branch": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"can_nang": 56, "chieu_cao": 1.65}, "expected_stdout": "Binh_Thuong"},
                    {"name": "vis_2", "var_overrides": {"can_nang": 45, "chieu_cao": 1.70}, "expected_stdout": "Gay"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"can_nang": 80, "chieu_cao": 1.70}, "expected_stdout": "Thua_Can"},
                    {"name": "hid_2", "var_overrides": {"can_nang": 100.0, "chieu_cao": 2.0}, "expected_stdout": "Thua_Can"},
                    {"name": "hid_3", "var_overrides": {"can_nang": 74.0, "chieu_cao": 2.0}, "expected_stdout": "Binh_Thuong"},
                    {"name": "hid_4", "var_overrides": {"can_nang": 42, "chieu_cao": 1.60}, "expected_stdout": "Gay"},
                ],
            },
        },
        # ==================== BÀI 19 (2 EC: EC_WATER_BILL & EC_LEAP_YEAR) ====================
        {
            "id": "SEED_EC_B19_01",
            "blueprint_id": "EC_WATER_BILL",
            "bai_hoc": "Bài 19",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["m3"],
            "keywords": ["if", "elif", "rẽ nhánh"],
            "question_json": {
                "tinh_huong": "Tiền nước sinh hoạt tính theo bậc thang: 10 m3 đầu giá 6000đ/m3; từ 11 đến 20 m3 giá 7000đ/m3; trên 20 m3 giá 8500đ/m3. Cho `m3 = 15`.",
                "yeu_cau_hoc_sinh": "Viết chương trình sử dụng biến `m3` đã cho và cấu trúc `if / elif / else` để tính và in ra tổng tiền nước phải trả.",
                "dap_an_mau": (
                    "m3 = 15\nif m3 <= 10:\n    tien = m3 * 6000\n"
                    "elif m3 <= 20:\n    tien = 10 * 6000 + (m3 - 10) * 7000\n"
                    "else:\n    tien = 10 * 6000 + 10 * 7000 + (m3 - 20) * 8500\nprint(tien)\n"
                ),
                "giai_thich": "Phân chia 3 bậc `m3 <= 10`, `m3 <= 20` và `> 20` bằng `if / elif / else`.",
                "tieu_chi_cham_diem": [
                    "Sử dụng đúng cấu trúc if/elif/else (0.4đ)",
                    "Tính lũy tiến chính xác cho cả 3 bậc (0.4đ)",
                    "Xử lý đúng các mốc biên 0, 10, 20, 21 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_if": True, "require_elif": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"m3": 15}, "expected_stdout": "95000"},
                    {"name": "vis_2", "var_overrides": {"m3": 8}, "expected_stdout": "48000"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"m3": 0}, "expected_stdout": "0"},
                    {"name": "hid_2", "var_overrides": {"m3": 10}, "expected_stdout": "60000"},
                    {"name": "hid_3", "var_overrides": {"m3": 20}, "expected_stdout": "130000"},
                    {"name": "hid_4", "var_overrides": {"m3": 25}, "expected_stdout": "172500"},
                ],
            },
        },
        {
            "id": "SEED_EC_B19_02",
            "blueprint_id": "EC_LEAP_YEAR",
            "bai_hoc": "Bài 19",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["nam"],
            "keywords": ["biểu thức lôgic", "năm nhuận"],
            "question_json": {
                "tinh_huong": "Cho biến nguyên dương `nam = 2024` biểu diễn một năm dương lịch.",
                "yeu_cau_hoc_sinh": "Viết chương trình kiểm tra biến `nam`: in `'Nam_Nhuan'` nếu chia hết cho 400 hoặc (chia hết cho 4 và không chia hết cho 100); ngược lại in `'Nam_Thuong'`.",
                "dap_an_mau": (
                    "nam = 2024\nif (nam % 400 == 0) or (nam % 4 == 0 and nam % 100 != 0):\n"
                    "    print('Nam_Nhuan')\nelse:\n    print('Nam_Thuong')\n"
                ),
                "giai_thich": "Kết hợp đúng toán tử `or`, `and` cho quy tắc năm nhuận thế kỷ và năm nhuận thường.",
                "tieu_chi_cham_diem": [
                    "Thiết lập đúng biểu thức lôgic năm nhuận (0.5đ)",
                    "Rẽ nhánh if-else in đúng chuỗi kết quả (0.3đ)",
                    "Đạt chính xác trên các năm thế kỷ 1900, 2000, 2100 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_if": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"nam": 2024}, "expected_stdout": "Nam_Nhuan"},
                    {"name": "vis_2", "var_overrides": {"nam": 2025}, "expected_stdout": "Nam_Thuong"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"nam": 2000}, "expected_stdout": "Nam_Nhuan"},
                    {"name": "hid_2", "var_overrides": {"nam": 1900}, "expected_stdout": "Nam_Thuong"},
                    {"name": "hid_3", "var_overrides": {"nam": 2100}, "expected_stdout": "Nam_Thuong"},
                    {"name": "hid_4", "var_overrides": {"nam": 2028}, "expected_stdout": "Nam_Nhuan"},
                ],
            },
        },
        # ==================== BÀI 20 (2 EC: EC_PERFECT_SQUARES) ====================
        {
            "id": "SEED_EC_B20_01",
            "blueprint_id": "EC_PERFECT_SQUARES",
            "bai_hoc": "Bài 20",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "stdin_stdout",
            "keywords": ["for", "range"],
            "question_json": {
                "tinh_huong": "Cần tính tổng các số nguyên dương chia hết cho 3 trong đoạn từ 1 đến `n`.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập số nguyên dương `n`, dùng vòng lặp `for` với `range()` tính và in ra tổng các số từ 1 đến `n` chia hết cho 3.",
                "dap_an_mau": "n = int(input())\ntong = 0\nfor i in range(1, n + 1):\n    if i % 3 == 0:\n        tong += i\nprint(tong)\n",
                "giai_thich": "Duyệt `range(1, n + 1)` và cộng các số thỏa `i % 3 == 0`.",
                "tieu_chi_cham_diem": [
                    "Dùng vòng lặp for với range(1, n + 1) đúng biên (0.4đ)",
                    "Kiểm tra chia hết cho 3 và cộng dồn chính xác (0.4đ)",
                    "Chạy đúng cả khi n < 3 và n là bội của 3 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["range"], "require_input": True},
                "visible_tests": [
                    {"name": "vis_1", "stdin": "10\n", "expected_stdout": "18"},
                    {"name": "vis_2", "stdin": "6\n", "expected_stdout": "9"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "stdin": "2\n", "expected_stdout": "0"},
                    {"name": "hid_2", "stdin": "3\n", "expected_stdout": "3"},
                    {"name": "hid_3", "stdin": "15\n", "expected_stdout": "45"},
                    {"name": "hid_4", "stdin": "19\n", "expected_stdout": "63"},
                ],
            },
        },
        {
            "id": "SEED_EC_B20_02",
            "blueprint_id": "EC_PERFECT_SQUARES",
            "bai_hoc": "Bài 20",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["ds"],
            "keywords": ["for", "số chính phương"],
            "question_json": {
                "tinh_huong": "Cho danh sách các số nguyên không âm `ds = [4, 10, 9, 15, 16, 20]`.",
                "yeu_cau_hoc_sinh": "Viết chương trình dùng vòng lặp `for` duyệt danh sách `ds`, đếm và in ra số lượng các số chính phương có trong `ds`.",
                "dap_an_mau": (
                    "ds = [4, 10, 9, 15, 16, 20]\ndem = 0\nfor x in ds:\n"
                    "    can = int(x ** 0.5)\n    if can * can == x:\n        dem += 1\nprint(dem)\n"
                ),
                "giai_thich": "Với mỗi `x`, lấy phần nguyên căn bậc hai `can = int(x ** 0.5)` và kiểm tra `can * can == x`.",
                "tieu_chi_cham_diem": [
                    "Duyệt danh sách bằng vòng lặp for (0.3đ)",
                    "Kiểm tra đúng điều kiện số chính phương (0.5đ)",
                    "Xử lý đúng cả số 0, số 1 và danh sách không có số chính phương (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"ds": [4, 10, 9, 15, 16, 20]}, "expected_stdout": "3"},
                    {"name": "vis_2", "var_overrides": {"ds": [2, 3, 5, 7]}, "expected_stdout": "0"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"ds": [1]}, "expected_stdout": "1"},
                    {"name": "hid_2", "var_overrides": {"ds": [0, 1, 4, 25, 100]}, "expected_stdout": "5"},
                    {"name": "hid_3", "var_overrides": {"ds": [8, 12, 18, 24]}, "expected_stdout": "0"},
                    {"name": "hid_4", "var_overrides": {"ds": [36, 49, 50, 64]}, "expected_stdout": "3"},
                ],
            },
        },
        # ==================== BÀI 21 (2 EC: EC_WHILE_LIMIT & EC_BANK_INTEREST) ====================
        {
            "id": "SEED_EC_B21_01",
            "blueprint_id": "EC_WHILE_LIMIT",
            "bai_hoc": "Bài 21",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["nguong"],
            "keywords": ["while", "vòng lặp"],
            "question_json": {
                "tinh_huong": "Cần tìm số nguyên dương `k` nhỏ nhất sao cho tổng `1 + 2 + ... + k` vượt quá giá trị `nguong = 50`.",
                "yeu_cau_hoc_sinh": "Viết chương trình dùng vòng lặp `while` với biến `nguong` đã cho, tìm và in ra giá trị `k` nhỏ nhất cùng tổng tích lũy `S` đạt được khi `S > nguong`.",
                "dap_an_mau": "nguong = 50\nS = 0\nk = 1\nwhile S <= nguong:\n    S += k\n    k += 1\nprint(k - 1, S)\n",
                "giai_thich": "Lặp `while S <= nguong` để cộng `S += k` và tăng `k += 1`; khi thoát vòng lặp thì số hạng cuối vừa cộng là `k - 1`.",
                "tieu_chi_cham_diem": [
                    "Dùng đúng vòng lặp while với điều kiện S <= nguong (0.4đ)",
                    "In đúng cặp giá trị k và tổng S (0.4đ)",
                    "Đạt chính xác trên giá trị biên nguong = 1 và nguong = 10 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_while": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"nguong": 50}, "expected_stdout": "10 55"},
                    {"name": "vis_2", "var_overrides": {"nguong": 15}, "expected_stdout": "6 21"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"nguong": 1}, "expected_stdout": "2 3"},
                    {"name": "hid_2", "var_overrides": {"nguong": 10}, "expected_stdout": "5 15"},
                    {"name": "hid_3", "var_overrides": {"nguong": 100}, "expected_stdout": "14 105"},
                    {"name": "hid_4", "var_overrides": {"nguong": 0}, "expected_stdout": "1 1"},
                ],
            },
        },
        {
            "id": "SEED_EC_B21_02",
            "blueprint_id": "EC_BANK_INTEREST",
            "bai_hoc": "Bài 21",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["von", "lai_suat"],
            "keywords": ["while", "lãi kép"],
            "question_json": {
                "tinh_huong": "Một khoản tiết kiệm có vốn gốc `von = 10000000` đồng và lãi suất năm `lai_suat = 0.05`, gửi lãi kép hàng tháng trong 3 tháng.",
                "yeu_cau_hoc_sinh": "Sử dụng hai biến `von`, `lai_suat` và vòng lặp `while` lặp 3 tháng (`von += von * (lai_suat / 12)`), sau đó in ra phần nguyên `int(von)`.",
                "dap_an_mau": (
                    "von = 10000000\nlai_suat = 0.05\nthang = 0\n"
                    "while thang < 3:\n    von += von * (lai_suat / 12)\n    thang += 1\nprint(int(von))\n"
                ),
                "giai_thich": "Dùng biến đếm `thang` lặp 3 lần với `while thang < 3` và cập nhật vốn gốc mỗi tháng.",
                "tieu_chi_cham_diem": [
                    "Sử dụng vòng lặp while cập nhật đúng 3 kỳ tháng (0.4đ)",
                    "Tính đúng công thức lãi gộp tháng và ép int(von) (0.4đ)",
                    "Chạy đúng cả khi lãi suất bằng 0 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_while": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"von": 10000000, "lai_suat": 0.05}, "expected_stdout": "10125521"},
                    {"name": "vis_2", "var_overrides": {"von": 20000000, "lai_suat": 0.06}, "expected_stdout": "20301502"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"von": 5000000, "lai_suat": 0.0}, "expected_stdout": "5000000"},
                    {"name": "hid_2", "var_overrides": {"von": 15000000, "lai_suat": 0.12}, "expected_stdout": "15454515"},
                    {"name": "hid_3", "var_overrides": {"von": 12000000, "lai_suat": 0.04}, "expected_stdout": "12120400"},
                    {"name": "hid_4", "var_overrides": {"von": 30000000, "lai_suat": 0.08}, "expected_stdout": "30604008"},
                ],
            },
        },
        # ==================== BÀI 22 (2 EC: EC_MAX_VALUE & EC_TEMP_FILTER) ====================
        {
            "id": "SEED_EC_B22_01",
            "blueprint_id": "EC_MAX_VALUE",
            "bai_hoc": "Bài 22",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["A"],
            "keywords": ["danh sách", "duyệt phần tử"],
            "question_json": {
                "tinh_huong": "Cho danh sách số nguyên `A = [26, 31, 29, 34, 30]`.",
                "yeu_cau_hoc_sinh": "Viết chương trình bắt đầu bằng `A = [26, 31, 29, 34, 30]`, tìm và in ra giá trị lớn nhất trong `A` bằng vòng lặp `for` (**không sử dụng hàm `max()`**).",
                "dap_an_mau": "A = [26, 31, 29, 34, 30]\nmax_val = A[0]\nfor x in A:\n    if x > max_val:\n        max_val = x\nprint(max_val)\n",
                "giai_thich": "Khởi tạo `max_val = A[0]` và cập nhật khi `x > max_val`.",
                "tieu_chi_cham_diem": [
                    "Khởi tạo max_val = A[0] xử lý được số âm (0.3đ)",
                    "Duyệt bằng for và if, không gọi hàm max() (0.5đ)",
                    "Đạt chính xác trên danh sách toàn số âm và 1 phần tử (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_if": True, "forbid_calls": ["max"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"A": [26, 31, 29, 34, 30]}, "expected_stdout": "34"},
                    {"name": "vis_2", "var_overrides": {"A": [15, 9, 22, 4]}, "expected_stdout": "22"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"A": [-8, -3, -12, -5]}, "expected_stdout": "-3"},
                    {"name": "hid_2", "var_overrides": {"A": [19]}, "expected_stdout": "19"},
                    {"name": "hid_3", "var_overrides": {"A": [22, 22, 41, 18, 41]}, "expected_stdout": "41"},
                    {"name": "hid_4", "var_overrides": {"A": [0, -5, -1]}, "expected_stdout": "0"},
                ],
            },
        },
        {
            "id": "SEED_EC_B22_02",
            "blueprint_id": "EC_TEMP_FILTER",
            "bai_hoc": "Bài 22",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["nhiet_do"],
            "keywords": ["danh sách", "đếm điều kiện"],
            "question_json": {
                "tinh_huong": "Trạm quan trắc lưu nhiệt độ các ngày vào danh sách `nhiet_do = [28, 31, 33, 29, 35]`.",
                "yeu_cau_hoc_sinh": "Viết chương trình duyệt danh sách `nhiet_do` để đếm và in ra số ngày có nhiệt độ vượt ngưỡng `30` độ C (`> 30`).",
                "dap_an_mau": "nhiet_do = [28, 31, 33, 29, 35]\ndem = 0\nfor t in nhiet_do:\n    if t > 30:\n        dem += 1\nprint(dem)\n",
                "giai_thich": "Duyệt `for t in nhiet_do:` và tăng `dem` khi `t > 30`.",
                "tieu_chi_cham_diem": [
                    "Khởi tạo biến đếm bằng 0 trước vòng lặp (0.3đ)",
                    "Duyệt danh sách và kiểm tra đúng t > 30 (0.5đ)",
                    "Xử lý đúng giá trị biên 30 độ C không được đếm (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_if": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"nhiet_do": [28, 31, 33, 29, 35]}, "expected_stdout": "3"},
                    {"name": "vis_2", "var_overrides": {"nhiet_do": [25, 29, 30]}, "expected_stdout": "0"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"nhiet_do": [30, 30, 30]}, "expected_stdout": "0"},
                    {"name": "hid_2", "var_overrides": {"nhiet_do": [31, 32, 36, 40]}, "expected_stdout": "4"},
                    {"name": "hid_3", "var_overrides": {"nhiet_do": [30, 31]}, "expected_stdout": "1"},
                    {"name": "hid_4", "var_overrides": {"nhiet_do": [18, 22, 35, 27, 39]}, "expected_stdout": "2"},
                ],
            },
        },
        # ==================== BÀI 23 (2 EC: EC_EVEN_ODD_SPLIT & EC_EVEN_ODD_LIST_SPLIT) ====================
        {
            "id": "SEED_EC_B23_01",
            "blueprint_id": "EC_EVEN_ODD_SPLIT",
            "bai_hoc": "Bài 23",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["ds"],
            "keywords": ["danh sách", "append"],
            "question_json": {
                "tinh_huong": "Cho danh sách số nguyên `ds = [4, 7, 12, 15, 18, 23]`.",
                "yeu_cau_hoc_sinh": "Viết chương trình duyệt `ds`, dùng `append()` đưa các số chẵn vào danh sách `chan` rồi in ra số lượng và tổng các số chẵn đó trên cùng 1 dòng.",
                "dap_an_mau": "ds = [4, 7, 12, 15, 18, 23]\nchan = []\nfor x in ds:\n    if x % 2 == 0:\n        chan.append(x)\nprint(len(chan), sum(chan))\n",
                "giai_thich": "Lọc các phần tử `x % 2 == 0` vào `chan` bằng `append()` rồi in `len(chan), sum(chan)`.",
                "tieu_chi_cham_diem": [
                    "Khởi tạo danh sách rỗng và dùng append() (0.4đ)",
                    "In đúng số lượng và tổng các số chẵn (0.4đ)",
                    "Chạy đúng cả khi không có số chẵn nào hoặc có số 0 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["append"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"ds": [4, 7, 12, 15, 18, 23]}, "expected_stdout": "3 34"},
                    {"name": "vis_2", "var_overrides": {"ds": [1, 3, 5, 9]}, "expected_stdout": "0 0"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"ds": [0, 2, 4, 6]}, "expected_stdout": "4 12"},
                    {"name": "hid_2", "var_overrides": {"ds": [-4, 3, 10, -7]}, "expected_stdout": "2 6"},
                    {"name": "hid_3", "var_overrides": {"ds": [11, 22]}, "expected_stdout": "1 22"},
                    {"name": "hid_4", "var_overrides": {"ds": [8, 10, 12]}, "expected_stdout": "3 30"},
                ],
            },
        },
        {
            "id": "SEED_EC_B23_02",
            "blueprint_id": "EC_EVEN_ODD_LIST_SPLIT",
            "bai_hoc": "Bài 23",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["ds"],
            "keywords": ["danh sách", "tách danh sách", "append"],
            "question_json": {
                "tinh_huong": "Cho danh sách số nguyên `ds = [3, 8, 12, 17, 20, 25]`.",
                "yeu_cau_hoc_sinh": "Viết chương trình tách `ds` thành hai danh sách `chan` (chứa số chẵn) và `le` (chứa số lẻ) theo đúng thứ tự xuất hiện, sau đó in `chan` ở dòng 1 và `le` ở dòng 2.",
                "dap_an_mau": (
                    "ds = [3, 8, 12, 17, 20, 25]\nchan = []\nle = []\n"
                    "for x in ds:\n    if x % 2 == 0:\n        chan.append(x)\n    else:\n        le.append(x)\n"
                    "print(chan)\nprint(le)\n"
                ),
                "giai_thich": "Khởi tạo `chan = []`, `le = []` và phân loại từng phần tử qua `if x % 2 == 0`.",
                "tieu_chi_cham_diem": [
                    "Khởi tạo hai danh sách rỗng chan, le (0.3đ)",
                    "Phân loại đúng thứ tự bằng append() (0.5đ)",
                    "Xử lý đúng khi một trong hai danh sách rỗng (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["append"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"ds": [3, 8, 12, 17, 20, 25]}, "expected_stdout": "[8, 12, 20]\n[3, 17, 25]"},
                    {"name": "vis_2", "var_overrides": {"ds": [2, 4, 6]}, "expected_stdout": "[2, 4, 6]\n[]"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"ds": [1, 5, 9]}, "expected_stdout": "[]\n[1, 5, 9]"},
                    {"name": "hid_2", "var_overrides": {"ds": [0, -3, 14, -8]}, "expected_stdout": "[0, 14, -8]\n[-3]"},
                    {"name": "hid_3", "var_overrides": {"ds": [99]}, "expected_stdout": "[]\n[99]"},
                    {"name": "hid_4", "var_overrides": {"ds": [10, 11, 12, 13]}, "expected_stdout": "[10, 12]\n[11, 13]"},
                ],
            },
        },
        # ==================== BÀI 24 (2 EC: EC_COUNT_VOWELS & EC_REV_STRING) ====================
        {
            "id": "SEED_EC_B24_01",
            "blueprint_id": "EC_COUNT_VOWELS",
            "bai_hoc": "Bài 24",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["s"],
            "keywords": ["xâu kí tự", "in", "for"],
            "question_json": {
                "tinh_huong": "Cho xâu văn bản `s = 'Hoc lap trinh Python'`.",
                "yeu_cau_hoc_sinh": "Viết chương trình đếm và in ra tổng số kí tự nguyên âm tiếng Anh (`a, e, i, o, u` kể cả chữ hoa) xuất hiện trong xâu `s`.",
                "dap_an_mau": "s = 'Hoc lap trinh Python'\nnguyen_am = 'aeiouAEIOU'\ndem = 0\nfor ch in s:\n    if ch in nguyen_am:\n        dem += 1\nprint(dem)\n",
                "giai_thich": "Duyệt từng kí tự `ch` trong `s` và kiểm tra `ch in 'aeiouAEIOU'`.",
                "tieu_chi_cham_diem": [
                    "Duyệt xâu bằng vòng lặp for (0.3đ)",
                    "Kiểm tra đúng cả nguyên âm hoa và thường bằng toán tử in (0.5đ)",
                    "Chạy đúng với xâu rỗng và xâu không có nguyên âm (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"s": "Hoc lap trinh Python"}, "expected_stdout": "4"},
                    {"name": "vis_2", "var_overrides": {"s": "AEIOU"}, "expected_stdout": "5"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"s": "BCDFGH 2026"}, "expected_stdout": "0"},
                    {"name": "hid_2", "var_overrides": {"s": ""}, "expected_stdout": "0"},
                    {"name": "hid_3", "var_overrides": {"s": "Ket Noi Tri Thuc"}, "expected_stdout": "5"},
                    {"name": "hid_4", "var_overrides": {"s": "Tin Hoc Muoi"}, "expected_stdout": "5"},
                ],
            },
        },
        {
            "id": "SEED_EC_B24_02",
            "blueprint_id": "EC_REV_STRING",
            "bai_hoc": "Bài 24",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "stdin_stdout",
            "keywords": ["xâu kí tự", "đảo xâu"],
            "question_json": {
                "tinh_huong": "Trong trò chơi mật mã, cần đảo ngược thứ tự các kí tự của một xâu nhập vào bằng vòng lặp.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập một xâu kí tự `s`, dùng vòng lặp `for` tạo và in ra xâu đảo ngược của `s` (**không sử dụng `reversed()` và không dùng lát cắt bước âm `[::-1]`**).",
                "dap_an_mau": "s = input()\ndao = ''\nfor ch in s:\n    dao = ch + dao\nprint(dao)\n",
                "giai_thich": "Khởi tạo `dao = ''`, duyệt từng kí tự `ch` trong `s` và ghép lên đầu `dao = ch + dao`.",
                "tieu_chi_cham_diem": [
                    "Đọc xâu đầu vào và duyệt bằng vòng lặp for (0.3đ)",
                    "Ghép đảo ngược không dùng reversed() hay lát cắt bước âm (0.5đ)",
                    "Chạy đúng với xâu 1 kí tự và xâu có dấu cách (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_for": True,
                    "require_input": True,
                    "forbid_calls": ["reversed"],
                    "forbid_neg_step_slice": True,
                },
                "visible_tests": [
                    {"name": "vis_1", "stdin": "Python\n", "expected_stdout": "nohtyP"},
                    {"name": "vis_2", "stdin": "Tin10\n", "expected_stdout": "01niT"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "stdin": "A\n", "expected_stdout": "A"},
                    {"name": "hid_2", "stdin": "ab cd\n", "expected_stdout": "dc ba"},
                    {"name": "hid_3", "stdin": "2026\n", "expected_stdout": "6202"},
                    {"name": "hid_4", "stdin": "kntt_py\n", "expected_stdout": "yp_ttnk"},
                ],
            },
        },
        # ==================== BÀI 25 (2 EC: chuẩn SGK Tin 10 không listcomp, không capitalize) ====================
        {
            "id": "SEED_EC_B25_01",
            "blueprint_id": "EC_NORM_FULLNAME",
            "bai_hoc": "Bài 25",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["ho_ten"],
            "keywords": ["split", "join", "upper", "lower"],
            "question_json": {
                "tinh_huong": "Biến `ho_ten = '  tin   hoc   muoi  '` chứa nhiều dấu cách thừa và chữ hoa/thường chưa chuẩn.",
                "yeu_cau_hoc_sinh": "Viết chương trình bắt đầu bằng `ho_ten = '  tin   hoc   muoi  '`, dùng `split()`, vòng lặp `for` với `upper()`/`lower()` và `' '.join(...)` để xóa khoảng trắng thừa, viết hoa chữ cái đầu mỗi từ rồi in kết quả.",
                "dap_an_mau": (
                    "ho_ten = '  tin   hoc   muoi  '\n"
                    "ds_tu = ho_ten.split()\n"
                    "chuan = []\n"
                    "for t in ds_tu:\n"
                    "    tu_moi = t[0].upper() + t[1:].lower()\n"
                    "    chuan.append(tu_moi)\n"
                    "print(' '.join(chuan))\n"
                ),
                "giai_thich": "Tách từ bằng `split()`, duyệt từng từ bằng `for`, ghép `t[0].upper() + t[1:].lower()` vào danh sách `chuan` rồi nối bằng `' '.join(chuan)`.",
                "tieu_chi_cham_diem": [
                    "Sử dụng split() để loại bỏ khoảng trắng thừa (0.3đ)",
                    "Chuẩn hóa từng từ bằng vòng lặp for và nối bằng join() (0.5đ)",
                    "Đạt chính xác trên mọi xâu kiểm thử ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["split", "join"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"ho_ten": "  tin   hoc   muoi  "}, "expected_stdout": "Tin Hoc Muoi"},
                    {"name": "vis_2", "var_overrides": {"ho_ten": "kET   nOi  tRI   tHuC"}, "expected_stdout": "Ket Noi Tri Thuc"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"ho_ten": "   PYTHON   "}, "expected_stdout": "Python"},
                    {"name": "hid_2", "var_overrides": {"ho_ten": "lap   trinh   co   ban"}, "expected_stdout": "Lap Trinh Co Ban"},
                    {"name": "hid_3", "var_overrides": {"ho_ten": "  khoa   HOC  may   TINH "}, "expected_stdout": "Khoa Hoc May Tinh"},
                    {"name": "hid_4", "var_overrides": {"ho_ten": "a   b   c"}, "expected_stdout": "A B C"},
                ],
            },
        },
        {
            "id": "SEED_EC_B25_02",
            "blueprint_id": "EC_NORM_FULLNAME",
            "bai_hoc": "Bài 25",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["du_lieu"],
            "keywords": ["split", "replace", "join"],
            "question_json": {
                "tinh_huong": "Một dòng nhãn từ khóa có dạng `du_lieu = 'python; danh sach; xau ki tu'`.",
                "yeu_cau_hoc_sinh": "Viết chương trình tách các mục theo dấu `';'` từ biến `du_lieu`, xóa khoảng trắng hai đầu mỗi mục (hoặc tách/ghép từ) và nối lại bằng dấu `' - '` rồi in ra màn hình.",
                "dap_an_mau": (
                    "du_lieu = 'python; danh sach; xau ki tu'\n"
                    "cac_muc = du_lieu.split(';')\n"
                    "sach = []\n"
                    "for muc in cac_muc:\n"
                    "    tu = muc.split()\n"
                    "    sach.append(' '.join(tu))\n"
                    "print(' - '.join(sach))\n"
                ),
                "giai_thich": "Tách theo `';'`, chuẩn hóa khoảng trắng từng mục bằng `split()` + `' '.join()` và ghép kết quả bằng `' - '.join(sach)`.",
                "tieu_chi_cham_diem": [
                    "Tách đúng các mục theo kí tự ';' bằng split(';') (0.4đ)",
                    "Chuẩn hóa khoảng trắng và nối lại bằng ' - '.join(...) (0.4đ)",
                    "Chạy đúng cả khi có một mục duy nhất (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["split", "join"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"du_lieu": "python; danh sach; xau ki tu"}, "expected_stdout": "python - danh sach - xau ki tu"},
                    {"name": "vis_2", "var_overrides": {"du_lieu": "  for ;  while  "}, "expected_stdout": "for - while"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"du_lieu": "tin hoc"}, "expected_stdout": "tin hoc"},
                    {"name": "hid_2", "var_overrides": {"du_lieu": "a;  b ; c ; d"}, "expected_stdout": "a - b - c - d"},
                    {"name": "hid_3", "var_overrides": {"du_lieu": "  ham   def ; return "}, "expected_stdout": "ham def - return"},
                    {"name": "hid_4", "var_overrides": {"du_lieu": "10; 20; 30"}, "expected_stdout": "10 - 20 - 30"},
                ],
            },
        },
        # ==================== BÀI 26 (2 EC: EC_FUNC_RECT & EC_FUNC_PRIME) ====================
        {
            "id": "SEED_EC_B26_01",
            "blueprint_id": "EC_FUNC_RECT",
            "bai_hoc": "Bài 26",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "function_call",
            "entry_function": "tinh_hcn",
            "keywords": ["hàm", "def", "return"],
            "question_json": {
                "tinh_huong": "Cần xây dựng hàm tính chu vi và diện tích hình chữ nhật để tái sử dụng nhiều lần.",
                "yeu_cau_hoc_sinh": "Viết hàm `tinh_hcn(dai, rong)` trả về (`return`) bộ hai giá trị `(chu_vi, dien_tich)` của hình chữ nhật có kích thước `dai`, `rong`.",
                "dap_an_mau": "def tinh_hcn(dai, rong):\n    chu_vi = 2 * (dai + rong)\n    dien_tich = dai * rong\n    return chu_vi, dien_tich\n",
                "giai_thich": "Định nghĩa `def tinh_hcn(dai, rong):` và `return 2 * (dai + rong), dai * rong`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa đúng hàm tinh_hcn(dai, rong) với 2 tham số (0.4đ)",
                    "Trả về đúng cặp (chu_vi, dien_tich) qua lệnh return (0.4đ)",
                    "Đạt chính xác trên toàn bộ test ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["tinh_hcn"],
                    "expected_arg_count": 2,
                    "require_return": True,
                },
                "visible_tests": [
                    {"name": "vis_1", "call_args": [6, 4], "expected_return": [20, 24]},
                    {"name": "vis_2", "call_args": [5, 3], "expected_return": [16, 15]},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "call_args": [1, 1], "expected_return": [4, 1]},
                    {"name": "hid_2", "call_args": [10, 2], "expected_return": [24, 20]},
                    {"name": "hid_3", "call_args": [8, 8], "expected_return": [32, 64]},
                    {"name": "hid_4", "call_args": [12, 7], "expected_return": [38, 84]},
                ],
            },
        },
        {
            "id": "SEED_EC_B26_02",
            "blueprint_id": "EC_FUNC_PRIME",
            "bai_hoc": "Bài 26",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "function_call",
            "entry_function": "la_so_nguyen_to",
            "keywords": ["def", "return", "số nguyên tố"],
            "question_json": {
                "tinh_huong": "Trong các bài toán số học, việc kiểm tra tính nguyên tố của một số nguyên được đóng gói thành hàm riêng.",
                "yeu_cau_hoc_sinh": "Viết hàm `la_so_nguyen_to(n)` nhận số nguyên `n` và trả về `True` nếu `n` là số nguyên tố, ngược lại trả về `False`.",
                "dap_an_mau": (
                    "def la_so_nguyen_to(n):\n    if n < 2:\n        return False\n"
                    "    for i in range(2, int(n ** 0.5) + 1):\n        if n % i == 0:\n            return False\n"
                    "    return True\n"
                ),
                "giai_thich": "Nếu `n < 2` trả về `False`; thử chia `i` từ `2` đến `int(n ** 0.5)`, nếu chia hết trả về `False`, kết thúc vòng lặp trả về `True`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa đúng hàm la_so_nguyen_to(n) có return boolean (0.4đ)",
                    "Xử lý đúng biên n < 2 và n = 2 (0.3đ)",
                    "Kiểm tra chính xác hợp số chính phương như 9, 25 (0.3đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["la_so_nguyen_to"],
                    "expected_arg_count": 1,
                    "require_return": True,
                },
                "visible_tests": [
                    {"name": "vis_1", "call_args": [7], "expected_return": True},
                    {"name": "vis_2", "call_args": [9], "expected_return": False},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "call_args": [1], "expected_return": False},
                    {"name": "hid_2", "call_args": [2], "expected_return": True},
                    {"name": "hid_3", "call_args": [25], "expected_return": False},
                    {"name": "hid_4", "call_args": [29], "expected_return": True},
                ],
            },
        },
        # ==================== BÀI 27 (2 EC: EC_PASSWORD_STRENGTH) ====================
        {
            "id": "SEED_EC_B27_01",
            "blueprint_id": "EC_PASSWORD_STRENGTH",
            "bai_hoc": "Bài 27",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "function_call",
            "entry_function": "kiem_tra_mat_khau",
            "keywords": ["tham số", "đối số", "xâu"],
            "question_json": {
                "tinh_huong": "Hệ thống yêu cầu mật khẩu hợp lệ phải có độ dài từ 8 kí tự trở lên và chứa đồng thời cả chữ cái lẫn chữ số.",
                "yeu_cau_hoc_sinh": "Viết hàm `kiem_tra_mat_khau(p)` nhận tham số `p` và trả về `True` nếu `p` đạt yêu cầu trên, ngược lại trả về `False`.",
                "dap_an_mau": (
                    "def kiem_tra_mat_khau(p):\n    if len(p) < 8:\n        return False\n"
                    "    co_chu = False\n    co_so = False\n"
                    "    for ch in p:\n        if ch.isalpha():\n            co_chu = True\n        if ch.isdigit():\n            co_so = True\n"
                    "    return co_chu and co_so\n"
                ),
                "giai_thich": "Kiểm tra `len(p) >= 8`, dùng vòng lặp `for` với `isalpha()` và `isdigit()` để xác nhận có đủ chữ cái và chữ số.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa hàm nhận đúng 1 tham số và có return (0.3đ)",
                    "Kiểm tra đủ cả 3 điều kiện: độ dài >= 8, có chữ cái, có chữ số (0.5đ)",
                    "Đánh giá đúng các xâu biên 7 kí tự, chỉ chữ hoặc chỉ số (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["kiem_tra_mat_khau"],
                    "expected_arg_count": 1,
                    "require_return": True,
                },
                "visible_tests": [
                    {"name": "vis_1", "call_args": ["Python2026"], "expected_return": True},
                    {"name": "vis_2", "call_args": ["admin"], "expected_return": False},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "call_args": ["abcdefgh"], "expected_return": False},
                    {"name": "hid_2", "call_args": ["12345678"], "expected_return": False},
                    {"name": "hid_3", "call_args": ["Abc1234"], "expected_return": False},
                    {"name": "hid_4", "call_args": ["TinHoc10"], "expected_return": True},
                ],
            },
        },
        {
            "id": "SEED_EC_B27_02",
            "blueprint_id": "EC_PASSWORD_STRENGTH",
            "bai_hoc": "Bài 27",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "function_call",
            "entry_function": "tinh_dien_tich_tam_giac",
            "allowed_imports": ["math"],
            "keywords": ["tham số", "đối số", "math"],
            "question_json": {
                "tinh_huong": "Cần xây dựng hàm hình học tính diện tích tam giác khi biết độ dài 3 cạnh `a, b, c` theo công thức Heron.",
                "yeu_cau_hoc_sinh": "Viết hàm `tinh_dien_tich_tam_giac(a, b, c)` (có dùng `math.sqrt`): nếu 3 cạnh lập thành tam giác hợp lệ thì trả về diện tích làm tròn 2 chữ số thập phân; ngược lại trả về `-1.0`.",
                "dap_an_mau": (
                    "import math\ndef tinh_dien_tich_tam_giac(a, b, c):\n"
                    "    if a <= 0 or b <= 0 or c <= 0 or a + b <= c or a + c <= b or b + c <= a:\n        return -1.0\n"
                    "    p = (a + b + c) / 2\n    s = math.sqrt(p * (p - a) * (p - b) * (p - c))\n    return round(s, 2)\n"
                ),
                "giai_thich": "Kiểm tra bất đẳng thức tam giác trước khi tính nửa chu vi `p` và `math.sqrt(...)`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa hàm 3 tham số có return (0.3đ)",
                    "Kiểm tra bất đẳng thức tam giác và dùng math.sqrt (0.5đ)",
                    "Trả về -1.0 cho tam giác suy biến (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["tinh_dien_tich_tam_giac"],
                    "expected_arg_count": 3,
                    "require_return": True,
                    "require_calls": ["sqrt"],
                },
                "visible_tests": [
                    {"name": "vis_1", "call_args": [3, 4, 5], "expected_return": 6.0, "float_abs_tol": 1e-2},
                    {"name": "vis_2", "call_args": [5, 5, 6], "expected_return": 12.0, "float_abs_tol": 1e-2},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "call_args": [1, 2, 3], "expected_return": -1.0, "float_abs_tol": 1e-2},
                    {"name": "hid_2", "call_args": [5, 12, 13], "expected_return": 30.0, "float_abs_tol": 1e-2},
                    {"name": "hid_3", "call_args": [-3, 4, 5], "expected_return": -1.0, "float_abs_tol": 1e-2},
                    {"name": "hid_4", "call_args": [6, 8, 10], "expected_return": 24.0, "float_abs_tol": 1e-2},
                ],
            },
        },
        # ==================== BÀI 28 (2 EC: require_global=True) ====================
        {
            "id": "SEED_EC_B28_01",
            "blueprint_id": "SEED_B28_EC_FAMILY",
            "bai_hoc": "Bài 28",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "function_call",
            "entry_function": "cong_diem_tich_luy",
            "allow_global": True,
            "keywords": ["global", "biến toàn cục"],
            "question_json": {
                "tinh_huong": "Một trò chơi học tập lưu điểm khởi đầu trong biến toàn cục `tong_diem = 10` và cập nhật qua hàm.",
                "yeu_cau_hoc_sinh": "Khai báo `tong_diem = 10`. Viết hàm `cong_diem_tich_luy(diem_them)` dùng từ khóa `global tong_diem` để cộng `diem_them` vào `tong_diem` (chỉ cộng khi `diem_them > 0`) rồi trả về `tong_diem`.",
                "dap_an_mau": (
                    "tong_diem = 10\ndef cong_diem_tich_luy(diem_them):\n"
                    "    global tong_diem\n    if diem_them > 0:\n        tong_diem += diem_them\n    return tong_diem\n"
                ),
                "giai_thich": "Dùng `global tong_diem` bên trong hàm để cập nhật trực tiếp biến toàn cục khi `diem_them > 0`.",
                "tieu_chi_cham_diem": [
                    "Khai báo biến toàn cục tong_diem = 10 và dùng từ khóa global (0.4đ)",
                    "Cộng điểm dương và trả về đúng giá trị mới (0.4đ)",
                    "Giữ nguyên điểm khi diem_them <= 0 (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["cong_diem_tich_luy"],
                    "expected_arg_count": 1,
                    "require_return": True,
                    "require_if": True,
                    "require_global": True,
                },
                "visible_tests": [
                    {"name": "vis_1", "call_args": [5], "expected_return": 15},
                    {"name": "vis_2", "call_args": [8], "expected_return": 18},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "call_args": [0], "expected_return": 10},
                    {"name": "hid_2", "call_args": [-4], "expected_return": 10},
                    {"name": "hid_3", "call_args": [12], "expected_return": 22},
                    {"name": "hid_4", "call_args": [1], "expected_return": 11},
                ],
            },
        },
        {
            "id": "SEED_EC_B28_02",
            "blueprint_id": "SEED_B28_EC_FAMILY",
            "bai_hoc": "Bài 28",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "function_call",
            "entry_function": "tinh_gia_sau_giam",
            "allow_global": True,
            "keywords": ["phạm vi biến", "biến cục bộ", "biến toàn cục"],
            "question_json": {
                "tinh_huong": "Cửa hàng sách đặt mức thuế/phí cố định ở biến ngoài hàm `phi_van_chuyen = 15000`.",
                "yeu_cau_hoc_sinh": "Khai báo biến toàn cục `phi_van_chuyen = 15000`. Viết hàm `tinh_gia_sau_giam(gia_goc, giam)` tính biến cục bộ `con_lai = gia_goc - giam` (nếu `con_lai < 0` thì đặt `con_lai = 0`) rồi trả về `con_lai + phi_van_chuyen`.",
                "dap_an_mau": (
                    "phi_van_chuyen = 15000\ndef tinh_gia_sau_giam(gia_goc, giam):\n"
                    "    con_lai = gia_goc - giam\n    if con_lai < 0:\n        con_lai = 0\n"
                    "    return con_lai + phi_van_chuyen\n"
                ),
                "giai_thich": "Hàm đọc giá trị biến toàn cục `phi_van_chuyen` và kết hợp với biến cục bộ `con_lai`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa đúng hàm tinh_gia_sau_giam(gia_goc, giam) và biến cục bộ (0.4đ)",
                    "Đọc đúng biến toàn cục phi_van_chuyen = 15000 (0.4đ)",
                    "Xử lý đúng trường hợp mức giảm lớn hơn giá gốc (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["tinh_gia_sau_giam"],
                    "expected_arg_count": 2,
                    "require_return": True,
                },
                "visible_tests": [
                    {"name": "vis_1", "call_args": [100000, 20000], "expected_return": 95000},
                    {"name": "vis_2", "call_args": [50000, 0], "expected_return": 65000},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "call_args": [30000, 40000], "expected_return": 15000},
                    {"name": "hid_2", "call_args": [30000, 30000], "expected_return": 15000},
                    {"name": "hid_3", "call_args": [120000, 15000], "expected_return": 120000},
                    {"name": "hid_4", "call_args": [0, 0], "expected_return": 15000},
                ],
            },
        },
        # ==================== BÀI 29 (2 EC: KHÔNG dùng try/except, allow_try_except=False) ====================
        {
            "id": "SEED_EC_B29_01",
            "blueprint_id": "EC_SAFE_DIV_DEBUG",
            "bai_hoc": "Bài 29",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["ds", "so_chia"],
            "allow_try_except": False,
            "keywords": ["ZeroDivisionError", "nhận biết lỗi"],
            "question_json": {
                "tinh_huong": "Để phòng tránh lỗi ngoại lệ `ZeroDivisionError` khi chia tổng danh sách `ds = [12, 18, 24, 30]` cho `so_chia = 2`.",
                "yeu_cau_hoc_sinh": "Viết chương trình dùng câu lệnh `if` kiểm tra điều kiện `so_chia != 0` (không dùng `try/except`): nếu hợp lệ thì in kết quả `sum(ds) / so_chia`, ngược lại in `'Khong chia duoc cho 0'`.",
                "dap_an_mau": (
                    "ds = [12, 18, 24, 30]\nso_chia = 2\nif so_chia != 0:\n"
                    "    print(sum(ds) / so_chia)\nelse:\n    print('Khong chia duoc cho 0')\n"
                ),
                "giai_thich": "Theo SGK Bài 29, kiểm tra điều kiện `if so_chia != 0` trước phép chia giúp ngăn ngoại lệ `ZeroDivisionError`.",
                "tieu_chi_cham_diem": [
                    "Dùng cấu trúc rẽ nhánh if kiểm tra so_chia != 0 (0.4đ)",
                    "Tính đúng sum(ds) / so_chia khi hợp lệ (0.4đ)",
                    "In đúng thông báo khi so_chia == 0, không bị lỗi runtime (0.2đ)",
                ],
                "ast_rubric_checks": {"require_if": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"ds": [12, 18, 24, 30], "so_chia": 2}, "expected_stdout": "42.0"},
                    {"name": "vis_2", "var_overrides": {"ds": [10, 20], "so_chia": 0}, "expected_stdout": "Khong chia duoc cho 0"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"ds": [0, 0, 0], "so_chia": 5}, "expected_stdout": "0.0"},
                    {"name": "hid_2", "var_overrides": {"ds": [15, 25], "so_chia": 0}, "expected_stdout": "Khong chia duoc cho 0"},
                    {"name": "hid_3", "var_overrides": {"ds": [9, 6, 12], "so_chia": 3}, "expected_stdout": "9.0"},
                    {"name": "hid_4", "var_overrides": {"ds": [5, 7], "so_chia": 4}, "expected_stdout": "3.0"},
                ],
            },
        },
        {
            "id": "SEED_EC_B29_02",
            "blueprint_id": "EC_SAFE_DIV_DEBUG",
            "bai_hoc": "Bài 29",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["ds", "k"],
            "allow_try_except": False,
            "keywords": ["IndexError", "nhận biết lỗi"],
            "question_json": {
                "tinh_huong": "Truy cập phần tử `ds[k]` khi `k` nằm ngoài đoạn `0 .. len(ds) - 1` sẽ gây lỗi `IndexError`. Cho `ds = [10, 20, 30, 40]` và `k = 2`.",
                "yeu_cau_hoc_sinh": "Viết chương trình dùng câu lệnh `if` kiểm tra chỉ số `k` hợp lệ (`0 <= k < len(ds)`, không dùng `try/except`): nếu hợp lệ in `ds[k]`, ngược lại in `'Chi so ngoai pham vi'`.",
                "dap_an_mau": (
                    "ds = [10, 20, 30, 40]\nk = 2\nif 0 <= k and k < len(ds):\n"
                    "    print(ds[k])\nelse:\n    print('Chi so ngoai pham vi')\n"
                ),
                "giai_thich": "Kiểm tra đồng thời hai cận `0 <= k` và `k < len(ds)` trước khi truy cập `ds[k]`.",
                "tieu_chi_cham_diem": [
                    "Kiểm tra đúng điều kiện biên 0 <= k < len(ds) (0.5đ)",
                    "In đúng phần tử ds[k] hoặc thông báo lỗi (0.3đ)",
                    "Xử lý đúng cả k âm, k == len(ds) và danh sách rỗng (0.2đ)",
                ],
                "ast_rubric_checks": {"require_if": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"ds": [10, 20, 30, 40], "k": 2}, "expected_stdout": "30"},
                    {"name": "vis_2", "var_overrides": {"ds": [10, 20, 30], "k": 5}, "expected_stdout": "Chi so ngoai pham vi"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"ds": [10, 20, 30], "k": 3}, "expected_stdout": "Chi so ngoai pham vi"},
                    {"name": "hid_2", "var_overrides": {"ds": [10, 20, 30], "k": -1}, "expected_stdout": "Chi so ngoai pham vi"},
                    {"name": "hid_3", "var_overrides": {"ds": [], "k": 0}, "expected_stdout": "Chi so ngoai pham vi"},
                    {"name": "hid_4", "var_overrides": {"ds": [99], "k": 0}, "expected_stdout": "99"},
                ],
            },
        },
        # ==================== BÀI 30 (2 EC: Kiểm thử & Gỡ lỗi vùng biên) ====================
        {
            "id": "SEED_EC_B30_01",
            "blueprint_id": "SEED_B30_EC_FAMILY",
            "bai_hoc": "Bài 30",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "stdin_stdout",
            "allow_try_except": False,
            "keywords": ["kiểm thử", "vùng biên", "lỗi lôgic"],
            "question_json": {
                "tinh_huong": "Trong thí nghiệm vật lý ở áp suất chuẩn, trạng thái của nước phụ thuộc vào hai điểm biên `0` độ C và `100` độ C.",
                "yeu_cau_hoc_sinh": "Viết chương trình nhập số thực `t`, dùng `if / elif / else` in ra: `'RAN'` nếu `t <= 0`, `'LONG'` nếu `0 < t < 100`, và `'KHI'` nếu `t >= 100`.",
                "dap_an_mau": "t = float(input())\nif t <= 0:\n    print('RAN')\nelif t < 100:\n    print('LONG')\nelse:\n    print('KHI')\n",
                "giai_thich": "Đặt chính xác dấu bằng ở hai điểm biên `t <= 0` (`RAN`) và `t >= 100` (`KHI`).",
                "tieu_chi_cham_diem": [
                    "Đọc đúng số thực và rẽ nhánh 3 trường hợp (0.3đ)",
                    "Xử lý chính xác hai giá trị vùng biên t = 0 và t = 100 (0.5đ)",
                    "Đạt chính xác trên mọi bộ test ẩn (0.2đ)",
                ],
                "ast_rubric_checks": {"require_if": True, "require_elif": True, "require_input": True},
                "visible_tests": [
                    {"name": "vis_1", "stdin": "25.5\n", "expected_stdout": "LONG"},
                    {"name": "vis_2", "stdin": "-5\n", "expected_stdout": "RAN"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "stdin": "0\n", "expected_stdout": "RAN"},
                    {"name": "hid_2", "stdin": "100\n", "expected_stdout": "KHI"},
                    {"name": "hid_3", "stdin": "99.9\n", "expected_stdout": "LONG"},
                    {"name": "hid_4", "stdin": "120\n", "expected_stdout": "KHI"},
                ],
            },
        },
        {
            "id": "SEED_EC_B30_02",
            "blueprint_id": "SEED_B30_EC_FAMILY",
            "bai_hoc": "Bài 30",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "TH",
            "grading_mode": "function_call",
            "entry_function": "tong_doan",
            "allow_try_except": False,
            "keywords": ["gỡ lỗi", "range", "lỗi biên"],
            "question_json": {
                "tinh_huong": "Một hàm tính tổng các số nguyên liên tiếp từ `a` đến `b` (`a <= b`) bị lỗi thiếu phần tử biên cuối `b` do viết `range(a, b)`.",
                "yeu_cau_hoc_sinh": "Viết hàm đúng `tong_doan(a, b)` dùng vòng lặp `for` tính và trả về (`return`) tổng tất cả các số nguyên từ `a` đến `b` (bao gồm cả `a` và `b`; nếu `a > b` trả về `0`).",
                "dap_an_mau": (
                    "def tong_doan(a, b):\n    if a > b:\n        return 0\n"
                    "    s = 0\n    for x in range(a, b + 1):\n        s += x\n    return s\n"
                ),
                "giai_thich": "Sử dụng `range(a, b + 1)` để bao gồm biên phải `b`, trả về `0` khi `a > b`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa đúng hàm tong_doan(a, b) có return (0.3đ)",
                    "Dùng đúng biên range(a, b + 1) (0.5đ)",
                    "Xử lý đúng trường hợp a == b và a > b (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["tong_doan"],
                    "expected_arg_count": 2,
                    "require_return": True,
                    "require_for": True,
                },
                "visible_tests": [
                    {"name": "vis_1", "call_args": [1, 5], "expected_return": 15},
                    {"name": "vis_2", "call_args": [3, 6], "expected_return": 18},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "call_args": [7, 7], "expected_return": 7},
                    {"name": "hid_2", "call_args": [8, 4], "expected_return": 0},
                    {"name": "hid_3", "call_args": [-2, 3], "expected_return": 3},
                    {"name": "hid_4", "call_args": [1, 10], "expected_return": 55},
                ],
            },
        },
        # ==================== BÀI 31 (2 EC: EC_MIN_DIV5 & EC_WORDS_LONGER) ====================
        {
            "id": "SEED_EC_B31_01",
            "blueprint_id": "EC_MIN_DIV5",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["ds"],
            "keywords": ["thực hành", "danh sách", "thống kê"],
            "question_json": {
                "tinh_huong": "Cho danh sách các số nguyên `ds = [10, 15, 7, 25, 33, 40]`.",
                "yeu_cau_hoc_sinh": "Viết chương trình duyệt `ds` để đếm số phần tử chia hết cho 5 và tìm giá trị nhỏ nhất trong `ds`, sau đó in hai kết quả trên cùng 1 dòng (`dem min_val`).",
                "dap_an_mau": (
                    "ds = [10, 15, 7, 25, 33, 40]\ndem = 0\nmin_val = ds[0]\n"
                    "for x in ds:\n    if x % 5 == 0:\n        dem += 1\n    if x < min_val:\n        min_val = x\n"
                    "print(dem, min_val)\n"
                ),
                "giai_thich": "Khởi tạo `dem = 0, min_val = ds[0]`, duyệt một vòng `for` kết hợp đếm bội của 5 và cập nhật `min_val`.",
                "tieu_chi_cham_diem": [
                    "Khởi tạo đúng dem = 0 và min_val = ds[0] (0.3đ)",
                    "Kết hợp đếm chia hết cho 5 và tìm nhỏ nhất trong vòng lặp (0.5đ)",
                    "Chạy đúng cả khi có số âm, số 0 và không có bội của 5 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_if": True},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"ds": [10, 15, 7, 25, 33, 40]}, "expected_stdout": "4 7"},
                    {"name": "vis_2", "var_overrides": {"ds": [12, 8, 21, 5]}, "expected_stdout": "1 5"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"ds": [3, 7, 11, 14]}, "expected_stdout": "0 3"},
                    {"name": "hid_2", "var_overrides": {"ds": [-15, 0, 10, 4]}, "expected_stdout": "3 -15"},
                    {"name": "hid_3", "var_overrides": {"ds": [25]}, "expected_stdout": "1 25"},
                    {"name": "hid_4", "var_overrides": {"ds": [9, -2, 30, 15]}, "expected_stdout": "2 -2"},
                ],
            },
        },
        {
            "id": "SEED_EC_B31_02",
            "blueprint_id": "EC_WORDS_LONGER",
            "bai_hoc": "Bài 31",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["cau"],
            "keywords": ["danh sách", "xâu kí tự", "split"],
            "question_json": {
                "tinh_huong": "Cho câu văn bản `cau = 'Lap trinh Python giup hoc sinh ren luyen'`.",
                "yeu_cau_hoc_sinh": "Viết chương trình tách các từ của `cau` bằng `split()`, đếm và in ra số lượng từ có độ dài lớn hơn `4` kí tự (`len(tu) > 4`).",
                "dap_an_mau": (
                    "cau = 'Lap trinh Python giup hoc sinh ren luyen'\n"
                    "dem = 0\nfor tu in cau.split():\n    if len(tu) > 4:\n        dem += 1\nprint(dem)\n"
                ),
                "giai_thich": "Dùng `cau.split()` tách danh sách từ và đếm các từ có `len(tu) > 4`.",
                "tieu_chi_cham_diem": [
                    "Tách câu thành danh sách từ bằng split() (0.3đ)",
                    "Duyệt và kiểm tra đúng điều kiện len(tu) > 4 (0.5đ)",
                    "Xử lý đúng câu rỗng và từ có độ dài đúng bằng 4 (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["split"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"cau": "Lap trinh Python giup hoc sinh ren luyen"}, "expected_stdout": "3"},
                    {"name": "vis_2", "var_overrides": {"cau": "Tin hoc lop 10"}, "expected_stdout": "0"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"cau": "abcd efgh"}, "expected_stdout": "0"},
                    {"name": "hid_2", "var_overrides": {"cau": ""}, "expected_stdout": "0"},
                    {"name": "hid_3", "var_overrides": {"cau": "Python KetNoi TriThuc ChuDeF"}, "expected_stdout": "4"},
                    {"name": "hid_4", "var_overrides": {"cau": "a bcde fghijk"}, "expected_stdout": "1"},
                ],
            },
        },
        # ==================== BÀI 32 (2 EC: tổng hợp hàm + xâu/danh sách chuẩn Tin 10, KHÔNG sắp xếp) ====================
        {
            "id": "SEED_EC_B32_01",
            "blueprint_id": "EC_KEYWORD_FREQ",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "legacy_var_override",
            "input_var_names": ["van_ban"],
            "keywords": ["ôn tập", "xâu kí tự", "danh sách"],
            "question_json": {
                "tinh_huong": "Cho đoạn văn bản `van_ban = 'Hoc Python can thuc hanh nhieu. Python la ngon ngu pho bien.'`.",
                "yeu_cau_hoc_sinh": "Viết chương trình chuyển `van_ban` về chữ thường bằng `lower()`, tách các từ bằng `split()` và đếm số từ có chứa chuỗi `'python'`, sau đó in kết quả.",
                "dap_an_mau": (
                    "van_ban = 'Hoc Python can thuc hanh nhieu. Python la ngon ngu pho bien.'\n"
                    "cac_tu = van_ban.lower().split()\ndem = 0\n"
                    "for t in cac_tu:\n    if 'python' in t:\n        dem += 1\nprint(dem)\n"
                ),
                "giai_thich": "Dùng `van_ban.lower().split()` để chuẩn hóa chữ thường và tách từ, sau đó đếm các từ chứa `'python'`.",
                "tieu_chi_cham_diem": [
                    "Chuẩn hóa chữ thường và tách từ bằng lower(), split() (0.4đ)",
                    "Duyệt danh sách từ và đếm chính xác từ khóa 'python' (0.4đ)",
                    "Chạy đúng cả với văn bản rỗng và chữ viết hoa PYTHON! (0.2đ)",
                ],
                "ast_rubric_checks": {"require_for": True, "require_calls": ["lower", "split"]},
                "visible_tests": [
                    {"name": "vis_1", "var_overrides": {"van_ban": "Hoc Python can thuc hanh nhieu. Python la ngon ngu pho bien."}, "expected_stdout": "2"},
                    {"name": "vis_2", "var_overrides": {"van_ban": "Tin hoc lop 10 Ket noi tri thuc"}, "expected_stdout": "0"},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "var_overrides": {"van_ban": ""}, "expected_stdout": "0"},
                    {"name": "hid_2", "var_overrides": {"van_ban": "PYTHON python! Python,"}, "expected_stdout": "3"},
                    {"name": "hid_3", "var_overrides": {"van_ban": "py va thon khac python"}, "expected_stdout": "1"},
                    {"name": "hid_4", "var_overrides": {"van_ban": "Python10 la mon hoc lap trinh Python"}, "expected_stdout": "2"},
                ],
            },
        },
        {
            "id": "SEED_EC_B32_02",
            "blueprint_id": "EC_KEYWORD_FREQ",
            "bai_hoc": "Bài 32",
            "loai_cau_hoi": "ESSAY_CODE",
            "muc_do": "VD",
            "grading_mode": "function_call",
            "entry_function": "thong_ke_diem_dat",
            "keywords": ["ôn tập", "tái sử dụng", "hàm", "danh sách"],
            "question_json": {
                "tinh_huong": "Trong bài ôn tập cuối Chủ đề F, cần viết hàm tổng hợp thống kê kết quả kiểm tra từ một danh sách điểm.",
                "yeu_cau_hoc_sinh": "Viết hàm `thong_ke_diem_dat(ds)` nhận danh sách điểm `ds`, duyệt bằng vòng lặp `for` để lọc các điểm đạt (`>= 5.0`) và trả về bộ `(so_luong_dat, tong_diem_dat)` (làm tròn `tong_diem_dat` 2 chữ số thập phân bằng `round(..., 2)`).",
                "dap_an_mau": (
                    "def thong_ke_diem_dat(ds):\n    dem = 0\n    tong = 0.0\n"
                    "    for d in ds:\n        if d >= 5.0:\n            dem += 1\n            tong += d\n"
                    "    return dem, round(tong, 2)\n"
                ),
                "giai_thich": "Kết hợp định nghĩa hàm `def`, vòng lặp `for`, rẽ nhánh `if d >= 5.0` và `return dem, round(tong, 2)`.",
                "tieu_chi_cham_diem": [
                    "Định nghĩa đúng hàm thong_ke_diem_dat(ds) có return (0.3đ)",
                    "Đếm và cộng dồn chính xác các điểm >= 5.0 (0.5đ)",
                    "Xử lý đúng danh sách rỗng và điểm biên 5.0 (0.2đ)",
                ],
                "ast_rubric_checks": {
                    "require_def": True,
                    "required_functions": ["thong_ke_diem_dat"],
                    "expected_arg_count": 1,
                    "require_return": True,
                    "require_for": True,
                },
                "visible_tests": [
                    {"name": "vis_1", "call_args": [[4.5, 5.0, 7.5, 8.0]], "expected_return": [3, 20.5], "float_abs_tol": 1e-2},
                    {"name": "vis_2", "call_args": [[3.0, 4.0]], "expected_return": [0, 0.0], "float_abs_tol": 1e-2},
                ],
                "hidden_tests": [
                    {"name": "hid_1", "call_args": [[]], "expected_return": [0, 0.0], "float_abs_tol": 1e-2},
                    {"name": "hid_2", "call_args": [[5.0]], "expected_return": [1, 5.0], "float_abs_tol": 1e-2},
                    {"name": "hid_3", "call_args": [[4.9, 5.0, 9.25]], "expected_return": [2, 14.25], "float_abs_tol": 1e-2},
                    {"name": "hid_4", "call_args": [[6.5, 7.0, 8.5, 9.0]], "expected_return": [4, 31.0], "float_abs_tol": 1e-2},
                ],
            },
        },
    ]


def _make_hardcode_spoof(item: CanonicalQuestion) -> str:
    """
    Tạo mã gian lận hardcode theo đúng cặp đầu vào -> đầu ra của các ca kiểm thử công khai (`visible_tests`),
    nhưng trả về/in ra giá trị giả trên mọi bộ dữ liệu ẩn (`hidden_tests`) để mô phỏng chính xác hành vi
    học sinh chép cứng bảng ví dụ mẫu (`passed_visible > 0`, `passed_hidden == 0`, `gaming_suspected == True`).
    """
    pub = item.public
    vis = list(pub.visible_tests)
    if pub.grading_mode == "function_call" and pub.entry_function:
        arg_count = int(
            item.secret.ast_rubric_checks.get("expected_arg_count", 1) or 1
        )
        params = [f"p{i}" for i in range(arg_count)]
        params_sig = ", ".join(params)
        tuple_expr = "(" + ", ".join(params) + ("," if arg_count == 1 else "") + ")"
        global_line = (
            "    global tong_diem\n"
            if item.secret.ast_rubric_checks.get("require_global")
            else ""
        )
        branches: list[str] = []
        for idx, tc in enumerate(vis):
            kw = "if" if idx == 0 else "elif"
            expected_args = tuple(tc.call_args)
            branches.append(
                f"        {kw} {tuple_expr} == {expected_args!r}:\n"
                f"            return {tc.expected_return!r}\n"
            )
        branches.append("        return '__HARDCODE_SPOOF_MISS__'\n")
        return (
            f"tong_diem = 10\n"
            f"def {pub.entry_function}({params_sig}):\n"
            f"{global_line}"
            f"    for _k in range(1):\n"
            + "".join(branches)
        )

    if pub.grading_mode == "legacy_var_override" and vis and vis[0].var_overrides:
        var_names = list(vis[0].var_overrides.keys())
        lines = [f"{vn} = {vis[0].var_overrides[vn]!r}" for vn in var_names]
        tuple_vars = "(" + ", ".join(var_names) + ("," if len(var_names) == 1 else "") + ")"
        for idx, tc in enumerate(vis):
            kw = "if" if idx == 0 else "elif"
            vals = tuple(tc.var_overrides.get(vn) for vn in var_names)
            out_s = "" if tc.expected_stdout is None else tc.expected_stdout
            lines.append(f"{kw} {tuple_vars} == {vals!r}:")
            lines.append(f"    print({out_s!r})")
        lines.append("else:")
        lines.append("    print('__HARDCODE_SPOOF_MISS__')")
        return "\n".join(lines) + "\n"

    # stdin_stdout: đọc các dòng stdin và khớp cứng với mẫu visible_tests
    first_lines = [ln for ln in str(vis[0].stdin or "").splitlines()]
    n_reads = max(1, len(first_lines))
    lines = [f"_in = [input().strip() for _ in range({n_reads})]" if False else "_in = []"]
    lines = [
        "_in = []",
        f"for _i in range({n_reads}):",
        "    _in.append(input().strip())",
    ]
    for idx, tc in enumerate(vis):
        kw = "if" if idx == 0 else "elif"
        tc_lines = [ln.strip() for ln in str(tc.stdin or "").splitlines()]
        while len(tc_lines) < n_reads:
            tc_lines.append("")
        tc_lines = tc_lines[:n_reads]
        out_s = "" if tc.expected_stdout is None else tc.expected_stdout
        lines.append(f"{kw} _in == {tc_lines!r}:")
        lines.append(f"    print({out_s!r})")
    lines.append("else:")
    lines.append("    print('__HARDCODE_SPOOF_MISS__')")
    return "\n".join(lines) + "\n"


def _assert_tin10_curriculum_purity(items: Sequence[CanonicalQuestion]) -> None:
    """Kiểm tra tự động các ràng buộc ngữ pháp SGK Tin học 10 KNTT (`SEED-02`, `NCKH-03`)."""
    redactor = PayloadRedactor()
    for item in items:
        pub = item.public
        sec = item.secret
        lesson = pub.bai_hoc

        # 0 lần kích hoạt PayloadRedactor trên đề bài chuẩn
        _, cnt = redactor.redact_text(pub.stem, is_public_prompt=True)
        if cnt != 0:
            raise RuntimeError(
                f"Câu mồi {pub.item_id} kích hoạt nhầm PayloadRedactor ({cnt} lần) trên stem!"
            )

        # Kiểm tra Bài 31–32 có đủ glossary_terms (len >= 2)
        if lesson in ("Bài 31", "Bài 32") and len(pub.glossary_terms) < 2:
            raise RuntimeError(
                f"Câu {pub.item_id} ({lesson}) thiếu glossary_terms: {pub.glossary_terms}"
            )

        # Không có mẫu TRUE_FALSE đơn điệu [True, False, True, False]
        if pub.loai_cau_hoi == "TRUE_FALSE":
            pat = [sec.tf_truth_map.get(k) for k in ("a", "b", "c", "d")]
            if pat == [True, False, True, False]:
                raise RuntimeError(
                    f"Câu TRUE_FALSE {pub.item_id} còn mẫu đơn điệu [True, False, True, False]!"
                )

        # Không có list comprehension trong đoạn code ở stem
        if "for " in pub.stem and "[" in pub.stem and "```python" in pub.stem:
            code_blocks = pub.stem.split("```python")[1:]
            for blk in code_blocks:
                snippet = blk.split("```")[0]
                try:
                    tree = ast.parse(snippet)
                    if any(isinstance(n, ast.ListComp) for n in ast.walk(tree)):
                        raise RuntimeError(
                            f"Đề bài {pub.item_id} chứa List Comprehension ngoài chuẩn Tin 10!"
                        )
                except SyntaxError:
                    pass

        if pub.loai_cau_hoi == "ESSAY_CODE":
            tree = ast.parse(sec.dap_an_mau)
            if any(isinstance(n, ast.ListComp) for n in ast.walk(tree)):
                raise RuntimeError(
                    f"dap_an_mau của {pub.item_id} chứa List Comprehension ngoài chuẩn Tin 10!"
                )
            if ".capitalize(" in sec.dap_an_mau:
                raise RuntimeError(
                    f"dap_an_mau của {pub.item_id} dùng .capitalize() ngoài phạm vi Bài 25!"
                )
            if lesson in ("Bài 16", "Bài 17"):
                if "input(" in sec.dap_an_mau:
                    raise RuntimeError(
                        f"{pub.item_id} ({lesson}) không được dùng input() trước Bài 18!"
                    )
            if lesson == "Bài 29":
                if pub.allow_try_except or any(isinstance(n, ast.Try) for n in ast.walk(tree)):
                    raise RuntimeError(
                        f"{pub.item_id} (Bài 29) không được dùng try/except!"
                    )


def verify_canonical_seed_items(
    canonical_items: Sequence[CanonicalQuestion],
    *,
    check_isomorphic_variants: bool = True,
) -> dict[str, Any]:
    """Kiểm chứng toàn diện 100% câu mồi trên cả 4 dạng câu hỏi + Isomorphic Variant 17/17 bài."""
    from core import symbolic_engine

    grader = AutoGrader()
    registry = symbolic_engine._build_registry()
    valid_symbolic_bps_by_pair: dict[tuple[int, str], set[str]] = {}
    for pair_key, fns in registry.items():
        valid_symbolic_bps_by_pair[pair_key] = {
            str(fn().get("blueprint_id", "")).strip().upper() for fn in fns
        }

    _assert_tin10_curriculum_purity(canonical_items)

    lessons_count: Counter[str] = Counter()
    ec_per_lesson: Counter[str] = Counter()
    diffs_per_lesson: dict[str, set[str]] = defaultdict(set)
    types_count: Counter[str] = Counter()
    diffs_count: Counter[str] = Counter()
    nlc_count: Counter[str] = Counter()
    modes_count: Counter[str] = Counter()
    seen_uids: set[str] = set()

    all_4type_verified = 0
    essay_verified = 0
    spoof_caught = 0

    for item in canonical_items:
        pub = item.public
        sec = item.secret

        if item.quarantined:
            raise RuntimeError(
                f"Câu mồi '{pub.item_id}' bị cách ly: {item.quarantine_reason}"
            )
        if pub.content_uid in seen_uids:
            raise RuntimeError(f"Trùng content_uid trong gói mồi: {pub.content_uid}")
        seen_uids.add(pub.content_uid)

        pub_keys = set(pub.to_dict().keys())
        if pub_keys.intersection(SECRET_FIELD_NAMES):
            raise RuntimeError(f"Rò trường bí mật vào PublicItemDTO ({pub.item_id})")
        if not sec.trich_dan_sgk:
            raise RuntimeError(f"Thiếu trích dẫn SGK thật cho câu {pub.item_id}")

        # Kiểm tra SEED-01: nếu cặp (lesson_num, loai_cau_hoi) có trong symbolic_engine thì blueprint_id phải thuộc tập thật
        lesson_num = int(pub.bai_hoc.split()[-1])
        pair_key = (lesson_num, pub.loai_cau_hoi)
        if pair_key in valid_symbolic_bps_by_pair:
            if pub.blueprint_id.upper() not in valid_symbolic_bps_by_pair[pair_key]:
                raise RuntimeError(
                    f"Câu {pub.item_id} ({pair_key}) có blueprint_id='{pub.blueprint_id}' "
                    f"không khớp symbolic_engine: {sorted(valid_symbolic_bps_by_pair[pair_key])}"
                )

        lessons_count[pub.bai_hoc] += 1
        diffs_per_lesson[pub.bai_hoc].add(pub.muc_do)
        types_count[pub.loai_cau_hoi] += 1
        diffs_count[pub.muc_do] += 1
        for code in pub.chi_bao_NLc:
            nlc_count[code] += 1

        # Chấm kiểm chứng cả 4 dạng qua AutoGrader
        if pub.loai_cau_hoi == "MCQ":
            ok_diag = grader.grade_submission(item, sec.dap_an)
            wrong_choice = "B" if sec.dap_an != "B" else "A"
            bad_diag = grader.grade_submission(item, wrong_choice)
            if ok_diag.raw_score != 1.0 or bad_diag.raw_score != 0.0:
                raise RuntimeError(f"Lỗi chấm MCQ cho {pub.item_id}")
            all_4type_verified += 1

        elif pub.loai_cau_hoi == "TRUE_FALSE":
            ok_diag = grader.grade_submission(item, dict(sec.tf_truth_map))
            inverted = {k: (not v) for k, v in sec.tf_truth_map.items()}
            bad_diag = grader.grade_submission(item, inverted)
            if ok_diag.raw_score != 1.0 or bad_diag.raw_score != 0.0:
                raise RuntimeError(f"Lỗi chấm TRUE_FALSE cho {pub.item_id}")
            all_4type_verified += 1

        elif pub.loai_cau_hoi == "SHORT_ANSWER":
            ok_diag = grader.grade_submission(item, sec.dap_an_ngan)
            bad_diag = grader.grade_submission(item, "__SAI_DAP_AN__")
            if ok_diag.raw_score != 1.0 or bad_diag.raw_score != 0.0:
                raise RuntimeError(f"Lỗi chấm SHORT_ANSWER cho {pub.item_id}")
            all_4type_verified += 1

        elif pub.loai_cau_hoi == "ESSAY_CODE":
            ec_per_lesson[pub.bai_hoc] += 1
            modes_count[pub.grading_mode] += 1
            if len(pub.visible_tests) < 2 or len(sec.hidden_tests) < 4:
                raise RuntimeError(
                    f"Câu ESSAY_CODE {pub.item_id} phải có >= 2 visible và >= 4 hidden tests "
                    f"(hiện có visible={len(pub.visible_tests)}, hidden={len(sec.hidden_tests)})."
                )
            ref_diag = grader.grade_submission(item, sec.dap_an_mau)
            if ref_diag.status != "PASS" or ref_diag.raw_score != 1.0:
                raise RuntimeError(
                    f"Lời giải mẫu {pub.item_id} KHÔNG đạt PASS 1.0: "
                    f"status={ref_diag.status}, score={ref_diag.raw_score}, "
                    f"msg={ref_diag.sanitized_error_msg}, rubric={ref_diag.ast_rubric_violations}"
                )
            essay_verified += 1
            all_4type_verified += 1

            spoof_code = _make_hardcode_spoof(item)
            spoof_diag = grader.grade_submission(item, spoof_code)
            if spoof_diag.raw_score >= 1.0 or spoof_diag.status == "PASS":
                raise RuntimeError(
                    f"Mã hardcode spoof cho {pub.item_id} KHÔNG bị đánh trượt!"
                )
            spoof_caught += 1

    # Kiểm tra SEED-03: 17/17 bài đủ {NB, TH, VD} và >= 2 EC/bài, tổng >= 68 câu
    if len(canonical_items) < 68:
        raise RuntimeError(f"Tổng số câu mồi ({len(canonical_items)}) chưa đạt >= 68!")
    for lesson in VALID_LESSONS:
        if diffs_per_lesson[lesson] != {"NB", "TH", "VD"}:
            raise RuntimeError(
                f"{lesson} chưa đủ 3 mức NB/TH/VD (hiện có: {sorted(diffs_per_lesson[lesson])})"
            )
        if ec_per_lesson[lesson] < 2:
            raise RuntimeError(
                f"{lesson} chưa đủ >= 2 câu ESSAY_CODE (hiện có: {ec_per_lesson[lesson]})"
            )

    missing_nlc = [c for c in VALID_NLC_CODES if nlc_count[c] == 0]
    if missing_nlc:
        raise RuntimeError(f"Thiếu chỉ báo NLc trong gói mồi: {missing_nlc}")

    isomorphic_lessons_ok = 0
    if check_isomorphic_variants:
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            seed_tmp = tmp / "seed_check.json"
            atomic_write_json(seed_tmp, [it.to_dict() for it in canonical_items])
            cfg = load_config(repo_root=REPO_ROOT).with_overrides(
                student_data_dir=tmp / "data",
                practice_vault_path=tmp / "data" / "practice_vault.json",
                exam_vault_path=tmp / "data" / "exam_vault.json",
                practice_recent_path=tmp / "data" / "practice_recent.json",
                seed_pack_path=seed_tmp,
            )
            vault = QuestionVault(cfg)
            for lesson in VALID_LESSONS:
                lesson_items = vault.get_public_items(bai_hoc=lesson)
                if not lesson_items:
                    raise RuntimeError(f"Vault không có câu hỏi cho {lesson}")
                sample_pub = lesson_items[0]
                variant = vault.get_isomorphic_variant(
                    sample_pub.blueprint_id,
                    exclude_uids={sample_pub.content_uid},
                    bai_hoc=lesson,
                )
                if variant is None or variant.public.content_uid == sample_pub.content_uid:
                    raise RuntimeError(
                        f"get_isomorphic_variant() thất bại cho {lesson} ({sample_pub.item_id})"
                    )
                isomorphic_lessons_ok += 1

    return {
        "total_items": len(canonical_items),
        "lessons_covered": len(lessons_count),
        "all_lessons_have_nb_th_vd": True,
        "min_ec_per_lesson": min(ec_per_lesson[l] for l in VALID_LESSONS),
        "min_items_per_lesson": min(lessons_count.values()),
        "by_type": dict(types_count),
        "by_difficulty": dict(diffs_count),
        "by_nlc": dict(nlc_count),
        "essay_modes": dict(modes_count),
        "all_4type_verified": all_4type_verified,
        "essay_verified_pass": essay_verified,
        "essay_spoof_caught": spoof_caught,
        "isomorphic_lessons_verified": isomorphic_lessons_ok,
    }


def build_and_verify_seed_pack(
    output_path: Optional[Path | str] = None,
    *,
    write_file: bool = True,
) -> tuple[list[CanonicalQuestion], dict[str, Any]]:
    """Xây dựng, chuẩn hóa, trích dẫn SGK thật và kiểm chứng 100% gói mồi luyện tập."""
    cfg = load_config(repo_root=REPO_ROOT)
    normalizer = SchemaNormalizer(
        ma_tran_path=cfg.ma_tran_path,
        glossary_path=cfg.glossary_path,
    )
    sgk_store = SGKStore(
        glossary_path=cfg.glossary_path,
        chroma_sqlite_path=cfg.chroma_sqlite_path,
    )

    raw_items: list[dict[str, Any]] = []
    raw_items.extend(_build_mcq_specs())
    raw_items.extend(_build_true_false_specs())
    raw_items.extend(_build_short_answer_specs())
    raw_items.extend(_build_essay_code_specs())

    for raw in raw_items:
        bai_hoc = raw["bai_hoc"]
        kws = raw.pop("keywords", [])
        citation = _sgk_citation_for(sgk_store, bai_hoc, kws)
        raw["question_json"]["trich_dan_sgk"] = citation
        raw["usage_scope"] = "PRACTICE"
        raw["source_file"] = PRACTICE_SEED_NAMESPACE
        raw["approved_at"] = "2026-12-15T00:00:00Z"

    canonical_items = normalizer.normalize_batch(
        raw_items, usage_scope="PRACTICE", skip_invalid=False
    )

    target_path = Path(output_path) if output_path is not None else DEFAULT_OUTPUT_PATH
    stats = verify_canonical_seed_items(
        canonical_items, check_isomorphic_variants=True
    )
    if write_file:
        serialized = [it.to_dict() for it in canonical_items]
        atomic_write_json(target_path, serialized)
    stats["output_path"] = str(target_path)
    return canonical_items, stats


def check_existing_seed_pack(
    seed_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Kiểm tra trực tiếp tệp `seed_practice_pack.json` hiện có trên đĩa (`--check`)."""
    target_path = Path(seed_path) if seed_path is not None else DEFAULT_OUTPUT_PATH
    if not target_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy tệp seed pack: {target_path}")
    cfg = load_config(repo_root=REPO_ROOT)
    normalizer = SchemaNormalizer(cfg.ma_tran_path, cfg.glossary_path)
    with target_path.open("r", encoding="utf-8") as fh:
        raw_list = json.load(fh)
    canonical_items = normalizer.normalize_batch(
        raw_list, usage_scope="PRACTICE", skip_invalid=False
    )
    stats = verify_canonical_seed_items(
        canonical_items, check_isomorphic_variants=True
    )
    stats["checked_path"] = str(target_path)
    return stats


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Xây dựng hoặc kiểm chứng gói mồi seed_practice_pack.json."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Chỉ kiểm chứng tệp seed_practice_pack.json hiện có mà không ghi đè.",
    )
    args = parser.parse_args(argv)
    if args.check:
        stats = check_existing_seed_pack(DEFAULT_OUTPUT_PATH)
    else:
        _, stats = build_and_verify_seed_pack(DEFAULT_OUTPUT_PATH, write_file=True)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

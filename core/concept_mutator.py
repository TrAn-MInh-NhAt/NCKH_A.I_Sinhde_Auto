# -*- coding: utf-8 -*-
"""
Mô-đun Biến dị Khái niệm & Nâng bậc Nhận thức (Concept Mutator).
Cho phép cùng 1 concept_id xuất hiện ở mức NB trong đề trước nhưng tự động nâng lên TH/VD
hoặc đổi toán tử biến dị / bối cảnh thực tế ở đề sau (không chỉ đổi số).
"""

from __future__ import annotations

import ast
import json
import os
import random
import tempfile
import threading
from typing import Any

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RECENT_CONCEPTS_PATH = os.path.join(BASE_DIR, "data", "recent_concepts.json")
MAX_RECENT_CONCEPTS = 100
_CONCEPTS_LOCK = threading.Lock()

LEVEL_ORDER = {"NB": 0, "TH": 1, "VD": 2}
NEXT_LEVEL = {"NB": "TH", "TH": "VD", "VD": "VD"}

ESCALATION_OPERATORS: list[dict[str, str]] = [
    {
        "operator_id": "OP_COMPOUND_COND",
        "ten": "Thêm điều kiện kép (and/or/not)",
        "huong_dan": "Kết hợp ít nhất 2 điều kiện bằng toán tử logic `and`, `or` hoặc `not` (ví dụ lọc ngưỡng kép, chia hết đồng thời).",
    },
    {
        "operator_id": "OP_LOGIC_BUG",
        "ten": "Gài lỗi logic cần phát hiện",
        "huong_dan": "Xây dựng đoạn mã chạy được nhưng chứa bẫy logic tinh vi (như off-by-one, sai khởi tạo, sai thứ tự `if/elif`, nhầm chỉ số) để học sinh truy vết/phát hiện.",
    },
    {
        "operator_id": "OP_SWITCH_LOOP",
        "ten": "Đổi cấu trúc điều khiển / vòng lặp",
        "huong_dan": "Diễn đạt thuật toán bằng cấu trúc vòng lặp hoặc rẽ nhánh khác (chuyển `for` <-> `while`, `if` lồng nhau <-> `elif`, hoặc dùng `break`/`continue`).",
    },
    {
        "operator_id": "OP_REAL_WORLD_DATA",
        "ten": "Mở rộng dữ liệu đầu vào thực tế",
        "huong_dan": "Gắn bài toán với dữ liệu đo lường/hóa đơn/điểm số/nhiệt độ/mã học sinh cụ thể nhiều phần tử, đặt tên biến tiếng Việt không dấu tự nhiên.",
    },
    {
        "operator_id": "OP_MISSING_COND",
        "ten": "Hỏi ngược điều kiện hoặc biểu thức còn thiếu",
        "huong_dan": "Đưa chương trình hoàn chỉnh có 1 dòng/biểu thức khuyết hoặc yêu cầu xác định giá trị biên làm thay đổi nhánh thực thi/kết quả đầu ra.",
    },
    {
        "operator_id": "OP_BOUNDARY_EDGE",
        "ten": "Kiểm thử giá trị biên / trường hợp đặc biệt",
        "huong_dan": "Đưa các mốc biên quan trọng (0, giá trị âm, phần tử đầu/cuối, chỉ số âm, rỗng hoặc bằng đúng ngưỡng so sánh).",
    },
]

SCENARIO_TAGS: list[str] = [
    "diem_thi_hoc_ky",
    "nhiet_do_da_nang",
    "tien_dien_bac_thang",
    "tien_nuoc_sinh_hoat",
    "ma_so_hoc_sinh",
    "doanh_thu_cang_tin",
    "kiem_tra_mat_khau",
    "khoang_cach_giao_thong",
    "so_buoc_chay_bo",
    "thu_vien_sach",
    "luu_luong_mua",
    "so_luong_hang_kho",
    "xep_loai_hanh_kiem",
    "can_nang_bmi",
    "lich_trinh_bus",
    "diem_danh_lop_hoc",
    "cuoc_phi_giao_hang",
    "nong_do_bui_min",
]

CONCEPT_ATOMS: list[dict[str, Any]] = [
    {
        "concept_id": "B16_MODES_PRINT",
        "bai_hoc": "Bài 16",
        "ten_khai_niem": "Chế độ gõ lệnh/soạn thảo và lệnh print()",
        "chi_bao_NLc": ["CC4", "CS3"],
        "levels": {
            "NB": "Nhận diện cú pháp lệnh print(), chế độ tương tác hay chế độ soạn thảo qua ví dụ 1 bước.",
            "TH": "Truy vết kết quả print() với nhiều đối số, biểu thức số học và tham số sep/end hoặc chuỗi kết hợp số.",
            "VD": "Phân tích chuỗi lệnh 3–5 dòng phối hợp print() và biểu thức tính toán thực tế để phát hiện sai lệch hiển thị.",
        },
    },
    {
        "concept_id": "B17_ASSIGN_EXPR",
        "bai_hoc": "Bài 17",
        "ten_khai_niem": "Biến, quy tắc đặt tên và phép gán kết hợp",
        "chi_bao_NLc": ["CC1", "CC4"],
        "levels": {
            "NB": "Nhận diện tên biến hợp lệ hoặc kết quả 1 phép gán/toán tử số học (+, -, *, /, //, %, **).",
            "TH": "Truy vết chuỗi 2–3 phép gán kết hợp (+=, -=, *=, hoán đổi a, b = b, a) trong tình huống nhỏ.",
            "VD": "Ghép biểu thức chia nguyên/chia dư/lũy thừa và phép gán cập nhật nhiều biến theo bài toán đổi đơn vị/tính cước.",
        },
    },
    {
        "concept_id": "B18_IO_CASTING",
        "bai_hoc": "Bài 18",
        "ten_khai_niem": "Lệnh vào/ra input() và ép kiểu int/float/str",
        "chi_bao_NLc": ["CC1", "CC4"],
        "levels": {
            "NB": "Nhận diện kiểu dữ liệu trả về của input() hoặc kết quả int()/float()/str() trên 1 giá trị đơn.",
            "TH": "Truy vết bài toán ghép/cộng dữ liệu sau khi ép kiểu hoặc lỗi TypeError khi quên ép kiểu.",
            "VD": "Tính toán nhiều bước từ dữ liệu đầu vào (mô phỏng biến chuỗi) có cả ép kiểu, làm tròn và kiểm tra định dạng.",
        },
    },
    {
        "concept_id": "B19_IF_ELIF_ELSE",
        "bai_hoc": "Bài 19",
        "ten_khai_niem": "Câu lệnh rẽ nhánh if - elif - else và biểu thức logic",
        "chi_bao_NLc": ["CC4", "CS3"],
        "levels": {
            "NB": "Đọc hiểu điều kiện so sánh đơn và xác định nhánh if/else được chọn cho 1 giá trị cụ thể.",
            "TH": "Rẽ nhánh nhiều mức if-elif-else hoặc điều kiện kép and/or/not trong tình huống thực tế nhỏ.",
            "VD": "Ghép rẽ nhánh lồng nhau nhiều điều kiện biên (tính tiền bậc thang, phân loại tam giác/học lực), phát hiện bẫy thứ tự elif.",
        },
    },
    {
        "concept_id": "B20_FOR_RANGE",
        "bai_hoc": "Bài 20",
        "ten_khai_niem": "Vòng lặp for và hàm range()",
        "chi_bao_NLc": ["CC2", "CC4", "CS3"],
        "levels": {
            "NB": "Đếm số lần lặp hoặc liệt kê giá trị của range(start, stop, step) 1 bước trực tiếp.",
            "TH": "Truy vết vòng lặp for có điều kiện if (đếm/cộng phần tử thỏa tiêu chí) hoặc bước nhảy âm/khác 1.",
            "VD": "Ghép for + if kép/break/continue, tính toán tích lũy nhiều biến hoặc phát hiện lỗi off-by-one của cận trên range().",
        },
    },
    {
        "concept_id": "B21_WHILE_LOOP",
        "bai_hoc": "Bài 21",
        "ten_khai_niem": "Vòng lặp while và điều kiện dừng",
        "chi_bao_NLc": ["CC2", "CC4", "CS3"],
        "levels": {
            "NB": "Xác định số lần lặp hoặc giá trị biến đếm sau vòng while đơn giản 1 điều kiện.",
            "TH": "Truy vết while tách chữ số, cộng dồn vượt ngưỡng hoặc tìm ước/bội qua 2–3 bước lặp.",
            "VD": "Phát hiện vòng lặp vô hạn/lỗi điều kiện dừng hoặc giải bài toán tăng trưởng/lãi kép nhiều mốc kiểm tra.",
        },
    },
    {
        "concept_id": "B22_LIST_INDEX",
        "bai_hoc": "Bài 22",
        "ten_khai_niem": "Kiểu dữ liệu danh sách (list), chỉ số dương/âm và len()",
        "chi_bao_NLc": ["CC1", "CC4"],
        "levels": {
            "NB": "Truy cập phần tử bằng chỉ số dương/âm, độ dài len(ds) hoặc khởi tạo danh sách.",
            "TH": "Duyệt danh sách tìm min/max/đếm/tính tổng theo điều kiện hoặc cắt lát ds[a:b] ngắn.",
            "VD": "Ghép duyệt danh sách với chỉ số biên, tìm phần tử lớn nhì hoặc lọc chuỗi giá trị đo lường theo điều kiện kép.",
        },
    },
    {
        "concept_id": "B23_LIST_METHODS",
        "bai_hoc": "Bài 23",
        "ten_khai_niem": "Các thao tác và phương thức danh sách (append, insert, pop, remove, count)",
        "chi_bao_NLc": ["CC1", "CC2", "CC4", "CS2"],
        "levels": {
            "NB": "Nhận diện tác dụng của 1 phương thức append/pop/remove/insert/clear/in trên danh sách.",
            "TH": "Truy vết danh sách sau 2–3 thao tác liên tiếp (append + pop/remove/insert) hoặc toán tử cắt lát.",
            "VD": "Biến đổi danh sách trong vòng lặp/lọc tạo danh sách mới, tránh lỗi IndexError hoặc sai lệch chỉ số khi xóa.",
        },
    },
    {
        "concept_id": "B24_STRING_BASIC",
        "bai_hoc": "Bài 24",
        "ten_khai_niem": "Xâu kí tự (str), chỉ số, phép nối/nhân và tính bất biến",
        "chi_bao_NLc": ["CC1", "CC4", "CS2"],
        "levels": {
            "NB": "Nhận diện độ dài len(s), truy cập kí tự s[i]/s[-1], toán tử in hoặc nối/nhân xâu cơ bản.",
            "TH": "Cắt lát xâu s[a:b:step] hoặc duyệt từng kí tự đếm nguyên âm/chữ số trong mã ngắn.",
            "VD": "Kết hợp kiểm tra tính bất biến của xâu, duyệt ngược/đối xứng hoặc chuẩn hóa xâu phức tạp theo quy tắc thực tế.",
        },
    },
    {
        "concept_id": "B25_STRING_METHODS",
        "bai_hoc": "Bài 25",
        "ten_khai_niem": "Phương thức xử lý xâu (find, count, split, join, replace)",
        "chi_bao_NLc": ["CC1", "CC2", "CC4", "CS2"],
        "levels": {
            "NB": "Xác định kết quả 1 lệnh find()/count()/replace()/split() đơn lẻ trên xâu ngắn.",
            "TH": "Phối hợp 2 phương thức xâu (split + len/join hoặc replace + count) trên dữ liệu mã lớp/họ tên.",
            "VD": "Xử lý tách/lọc/chuẩn hóa xâu nhiều bước (kiểm tra mật khẩu, phân tích mã định danh/log) và bẫy không tìm thấy (-1).",
        },
    },
    {
        "concept_id": "B26_FUNCTION_DEF",
        "bai_hoc": "Bài 26",
        "ten_khai_niem": "Định nghĩa hàm def và giá trị trả về return / None",
        "chi_bao_NLc": ["CC4", "CS1", "CS3"],
        "levels": {
            "NB": "Nhận diện từ khóa def, lời gọi hàm cơ bản hoặc giá trị trả về mặc định None khi thiếu return.",
            "TH": "Truy vết hàm có câu lệnh rẽ nhánh/vòng lặp bên trong hoặc phân biệt print() với return.",
            "VD": "Thiết kế/truy vết hàm gọi hàm (composition) hoặc hàm xử lý bài toán thực tế nhiều nhánh điều kiện.",
        },
    },
    {
        "concept_id": "B27_PARAMS_ARGS",
        "bai_hoc": "Bài 27",
        "ten_khai_niem": "Tham số, đối số vị trí, đối số từ khóa và giá trị mặc định",
        "chi_bao_NLc": ["CC4", "CS1", "CS3"],
        "levels": {
            "NB": "Phân biệt tham số (khi định nghĩa) và đối số (khi gọi hàm) trên ví dụ đơn.",
            "TH": "Truy vết lời gọi hàm dùng tham số mặc định hoặc truyền đối số theo tên (keyword arguments).",
            "VD": "Phát hiện lỗi thứ tự đối số/truyền thiếu đối số hoặc kết hợp tham số mặc định với tính toán nghiệp vụ nhiều bước.",
        },
    },
    {
        "concept_id": "B28_VAR_SCOPE",
        "bai_hoc": "Bài 28",
        "ten_khai_niem": "Phạm vi của biến (cục bộ, toàn cục và từ khóa global)",
        "chi_bao_NLc": ["CC4", "CS3"],
        "levels": {
            "NB": "Nhận diện biến cục bộ (local) và biến toàn cục (global) trong chương trình ngắn.",
            "TH": "Truy vết giá trị biến trùng tên bên trong và bên ngoài hàm (không có từ khóa global).",
            "VD": "Phối hợp global, truyền tham số và return qua nhiều lời gọi hàm liên tiếp để truy vết trạng thái biến.",
        },
    },
    {
        "concept_id": "B29_PROGRAM_ERRORS",
        "bai_hoc": "Bài 29",
        "ten_khai_niem": "Nhận diện và phân loại lỗi chương trình Python",
        "chi_bao_NLc": ["CC4", "CS3"],
        "levels": {
            "NB": "Phân loại lỗi cú pháp (SyntaxError), ngoại lệ (TypeError/IndexError/ZeroDivisionError/NameError) và lỗi logic.",
            "TH": "Đọc đoạn mã 3–5 dòng để chỉ ra đúng dòng/nguyên nhân gây ngoại lệ hoặc sai kết quả.",
            "VD": "So sánh hành vi chương trình khi dữ liệu biên thay đổi, phát hiện lỗi logic ẩn vẫn chạy được không báo ngoại lệ.",
        },
    },
    {
        "concept_id": "B30_DEBUG_TESTCASE",
        "bai_hoc": "Bài 30",
        "ten_khai_niem": "Kiểm thử (test case), giá trị biên và gỡ lỗi chương trình",
        "chi_bao_NLc": ["CC4", "CS3"],
        "levels": {
            "NB": "Chọn bộ dữ liệu kiểm thử cơ bản (test case) hoặc xác định vai trò kiểm thử giá trị biên.",
            "TH": "Truy vết giá trị biến qua bảng chạy tay để tìm lý do chương trình trả sai với 1 bộ test cụ thể.",
            "VD": "Tìm bộ test phản ví dụ làm lộ lỗi logic off-by-one/lỗi nhánh biên và đề xuất câu lệnh sửa chính xác.",
        },
    },
    {
        "concept_id": "B31_ALGO_DECOMP",
        "bai_hoc": "Bài 31",
        "ten_khai_niem": "Phân rã bài toán và thực hành thiết kế chương trình tổng hợp",
        "chi_bao_NLc": ["CC2", "CC4", "CS1", "CS3"],
        "levels": {
            "NB": "Xác định đầu vào, đầu ra và các bước thuật toán cơ bản của một bài toán quen thuộc.",
            "TH": "Truy vết chương trình phối hợp hàm + vòng lặp hoặc danh sách nhỏ để hoàn thành yêu cầu tính toán.",
            "VD": "Viết/truy vết chương trình đa bước thực tế (lọc dữ liệu, đếm số nguyên tố/số chính phương, tổng hợp doanh số).",
        },
    },
    {
        "concept_id": "B32_INTEGRATED_PROJ",
        "bai_hoc": "Bài 32",
        "ten_khai_niem": "Ôn tập tổng hợp lập trình Python Chủ đề F",
        "chi_bao_NLc": ["CC1", "CC2", "CC4", "CS1", "CS2", "CS3"],
        "levels": {
            "NB": "Nhận diện vai trò các cấu trúc dữ liệu/điều khiển chính trong một chương trình nhỏ.",
            "TH": "Phối hợp 2 kiến thức Chủ đề F (ví dụ list + for + if hoặc str + def) trong 1 bài toán ngắn.",
            "VD": "Giải quyết bài toán tổng hợp nhiều tầng (hàm + danh sách/xâu + kiểm tra biên/sửa lỗi).",
        },
    },
]

_CONCEPT_BY_ID: dict[str, dict[str, Any]] = {c["concept_id"]: c for c in CONCEPT_ATOMS}
_CONCEPTS_BY_LESSON: dict[str, list[dict[str, Any]]] = {}
for _atom in CONCEPT_ATOMS:
    _CONCEPTS_BY_LESSON.setdefault(_atom["bai_hoc"], []).append(_atom)


def _normalize_short_lesson(raw: str) -> str:
    s = str(raw or "").strip()
    if ":" in s:
        s = s.split(":", 1)[0].strip()
    return s or "Bài 19"


def load_recent_concepts(path: str = RECENT_CONCEPTS_PATH) -> list[dict[str, str]]:
    """Đọc tối đa MAX_RECENT_CONCEPTS bản ghi gần nhất từ data/recent_concepts.json."""
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data = data.get("recent_concepts", [])
            if isinstance(data, list):
                cleaned: list[dict[str, str]] = []
                for item in data:
                    if isinstance(item, dict) and item.get("concept_id"):
                        cleaned.append({
                            "concept_id": str(item.get("concept_id", "")).strip(),
                            "muc_do": str(item.get("muc_do", "TH")).strip().upper(),
                            "operator_id": str(item.get("operator_id", "")).strip(),
                            "scenario_tag": str(item.get("scenario_tag", "")).strip(),
                        })
                return cleaned[-MAX_RECENT_CONCEPTS:]
    except Exception:
        pass
    return []


def save_recent_concepts(records: list[dict[str, str]], path: str = RECENT_CONCEPTS_PATH) -> None:
    """Lưu nguyên tử danh sách tối đa 100 tuple (concept_id, muc_do, operator_id, scenario_tag)."""
    with _CONCEPTS_LOCK:
        try:
            existing = load_recent_concepts(path)
            clean_new = [
                {
                    "concept_id": str(r.get("concept_id", "")).strip(),
                    "muc_do": str(r.get("muc_do", "TH")).strip().upper(),
                    "operator_id": str(r.get("operator_id", "")).strip(),
                    "scenario_tag": str(r.get("scenario_tag", "")).strip(),
                }
                for r in records
                if isinstance(r, dict) and r.get("concept_id")
            ]
            combined = (existing + clean_new)[-MAX_RECENT_CONCEPTS:]
            payload = {"recent_concepts": combined}
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".recent_concepts_", suffix=".json.tmp", dir=parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, path)
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                raise
        except Exception:
            pass


def get_concept_atom(concept_id: str) -> dict[str, Any] | None:
    return _CONCEPT_BY_ID.get(str(concept_id or "").strip())


def suggest_escalated_level(
    concept_id: str,
    recent_history: list[dict[str, str]] | None = None,
    requested_level: str = "TH",
) -> str:
    """
    Gợi ý mức độ nâng bậc nhận thức nếu cùng concept_id đã xuất hiện ở đề trước:
      - Nếu đã dùng NB ở đề trước -> ưu tiên nâng lên TH.
      - Nếu đã dùng TH ở đề trước -> ưu tiên nâng lên VD.
      - Nếu đã dùng cả VD -> giữ VD nhưng đổi operator_id + scenario_tag.
    """
    req = str(requested_level or "TH").strip().upper()
    if req not in LEVEL_ORDER:
        req = "TH"
    hist = recent_history if recent_history is not None else load_recent_concepts()
    used_levels = {
        str(r.get("muc_do", "")).strip().upper()
        for r in hist
        if str(r.get("concept_id", "")).strip() == concept_id
    }
    if not used_levels:
        return req
    if req not in used_levels:
        return req
    # Ưu tiên nâng bậc NB -> TH -> VD
    for candidate in ("TH", "VD", "NB"):
        if candidate not in used_levels and LEVEL_ORDER[candidate] > LEVEL_ORDER[req]:
            return candidate
    for candidate in ("VD", "TH", "NB"):
        if candidate not in used_levels:
            return candidate
    return NEXT_LEVEL.get(req, "VD")


def select_mutated_slots(
    specs: list[dict[str, Any]],
    recent_history: list[dict[str, str]] | None = None,
    *,
    allow_level_escalation: bool = True,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """
    Gán (concept_id, muc_do, escalation_operator, scenario_tag) cho từng slot của đề:
      - Cho phép chọn lại concept_id đã dùng ở đề trước miễn là KHÁC muc_do (ưu tiên NB->TH->VD)
        hoặc KHÁC operator_id + scenario_tag.
      - Hạn chế trùng scenario_tag và (concept_id, muc_do) trong cùng 1 đề.
    """
    r = rng or random.Random()
    hist = list(recent_history if recent_history is not None else load_recent_concepts())
    used_tuples_recent = {
        (h["concept_id"], h["muc_do"], h["operator_id"], h["scenario_tag"]) for h in hist
    }
    used_ops_by_concept: dict[str, set[str]] = {}
    used_scenarios_by_concept: dict[str, set[str]] = {}
    for h in hist:
        used_ops_by_concept.setdefault(h["concept_id"], set()).add(h["operator_id"])
        used_scenarios_by_concept.setdefault(h["concept_id"], set()).add(h["scenario_tag"])

    used_in_exam_pairs: set[tuple[str, str]] = set()
    used_in_exam_scenarios: set[str] = set()
    mutated: list[dict[str, Any]] = []

    for idx, spec in enumerate(specs, 1):
        raw_bh = str(spec.get("bai_hoc") or "Bài 19")
        short_bh = _normalize_short_lesson(raw_bh)
        loai = str(spec.get("loai_cau_hoi") or "MCQ").strip().upper()
        req_level = str(spec.get("muc_do") or "TH").strip().upper()
        if req_level not in LEVEL_ORDER:
            req_level = "TH"

        preferred_cid = str(spec.get("concept_id") or "").strip()
        if preferred_cid and preferred_cid in _CONCEPT_BY_ID:
            atom = _CONCEPT_BY_ID[preferred_cid]
        else:
            candidates = _CONCEPTS_BY_LESSON.get(short_bh) or CONCEPT_ATOMS
            # Ưu tiên atom chưa có cặp (concept_id, req_level) trong đề hiện tại
            fresh = [a for a in candidates if (a["concept_id"], req_level) not in used_in_exam_pairs]
            atom = r.choice(fresh if fresh else candidates)

        cid = atom["concept_id"]
        level = (
            suggest_escalated_level(cid, hist, req_level)
            if allow_level_escalation
            else req_level
        )
        # Nếu cặp (cid, level) đã xuất hiện trong cùng đề và có thể nâng bậc, nâng thêm
        if (cid, level) in used_in_exam_pairs and allow_level_escalation:
            for alt_lv in ("TH", "VD", "NB"):
                if (cid, alt_lv) not in used_in_exam_pairs:
                    level = alt_lv
                    break

        prev_ops = used_ops_by_concept.get(cid, set())
        prev_scns = used_scenarios_by_concept.get(cid, set())
        op_candidates = [op for op in ESCALATION_OPERATORS if op["operator_id"] not in prev_ops]
        chosen_op = r.choice(op_candidates if op_candidates else ESCALATION_OPERATORS)

        scn_candidates = [
            s for s in SCENARIO_TAGS
            if s not in used_in_exam_scenarios and s not in prev_scns
        ]
        if not scn_candidates:
            scn_candidates = [s for s in SCENARIO_TAGS if s not in used_in_exam_scenarios]
        chosen_scn = r.choice(scn_candidates if scn_candidates else SCENARIO_TAGS)

        # Tránh lặp chính xác tuple 4 thành phần đã có trong lịch sử
        guard_tries = 0
        while (cid, level, chosen_op["operator_id"], chosen_scn) in used_tuples_recent and guard_tries < 6:
            chosen_op = r.choice(ESCALATION_OPERATORS)
            chosen_scn = r.choice(SCENARIO_TAGS)
            guard_tries += 1

        used_in_exam_pairs.add((cid, level))
        used_in_exam_scenarios.add(chosen_scn)
        used_ops_by_concept.setdefault(cid, set()).add(chosen_op["operator_id"])
        used_scenarios_by_concept.setdefault(cid, set()).add(chosen_scn)

        slot = dict(spec)
        slot.update({
            "slot_index": idx,
            "bai_hoc": atom["bai_hoc"],
            "loai_cau_hoi": loai,
            "muc_do": level,
            "concept_id": cid,
            "ten_khai_niem": atom["ten_khai_niem"],
            "level_requirement": atom["levels"][level],
            "chi_bao_NLc": list(atom["chi_bao_NLc"]),
            "operator_id": chosen_op["operator_id"],
            "operator_ten": chosen_op["ten"],
            "operator_huong_dan": chosen_op["huong_dan"],
            "scenario_tag": chosen_scn,
        })
        mutated.append(slot)
    return mutated


def estimate_code_ast_complexity(code: str) -> dict[str, Any]:
    """Đo độ sâu AST và số cấu trúc điều khiển để kiểm chứng biến dị cấu trúc (không chỉ đổi số)."""
    if not str(code or "").strip():
        return {"valid": False, "max_depth": 0, "branches": 0, "loops": 0, "bool_ops": 0, "node_count": 0}
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {"valid": False, "max_depth": 0, "branches": 0, "loops": 0, "bool_ops": 0, "node_count": 0}

    def _depth(node: ast.AST, cur: int = 1) -> int:
        children = list(ast.iter_child_nodes(node))
        if not children:
            return cur
        return max(_depth(ch, cur + 1) for ch in children)

    branches = sum(1 for n in ast.walk(tree) if isinstance(n, ast.If))
    loops = sum(1 for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While)))
    bool_ops = sum(1 for n in ast.walk(tree) if isinstance(n, (ast.BoolOp, ast.UnaryOp)) and isinstance(getattr(n, "op", None), (ast.And, ast.Or, ast.Not)))
    node_count = sum(1 for _ in ast.walk(tree))
    return {
        "valid": True,
        "max_depth": _depth(tree),
        "branches": branches,
        "loops": loops,
        "bool_ops": bool_ops,
        "node_count": node_count,
    }

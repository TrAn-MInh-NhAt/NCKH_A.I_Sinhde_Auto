import os
import re
import io
import json
import time
import random
import hashlib
import tempfile
import itertools
import threading
import requests
from typing import Any

from docx import Document as DocxDocument
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT

from core.generator import (
    generate_question,
    generate_seed_mutated_question,
    _generate_batch_dynamic,
    CloudQuotaExhaustedError,
    OLLAMA_BASE_URL,
    MODEL_NAME,
    is_ollama_temporarily_down,
    mark_ollama_temporarily_down,
    normalize_llm_config,
    get_llm_backend_label,
)
from core.concept_mutator import (
    select_mutated_slots,
    load_recent_concepts,
    save_recent_concepts,
)
from core.retriever import (
    get_exam_matrix,
    retrieve_evidence_package,
    generate_problem_seed,
    normalize_lesson_name,
    estimate_tokens,
    reentrant_vram_guard,
)
from core.symbolic_engine import _build_registry

try:
    from student_module.data_access.question_vault import atomic_write_json as _sm_atomic_write_json
except ImportError:
    _sm_atomic_write_json = None

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MATRIX_PATH = os.path.join(BASE_DIR, "data", "ma_tran_de.json")
RECENT_BLUEPRINTS_PATH = os.path.join(BASE_DIR, "data", "recent_blueprints.json")
_RECENT_BP_LOCK = threading.Lock()

# Mặc định mẫu đề mini chuẩn kiểm tra nhanh (3 MCQ + 1 TRUE_FALSE + 1 SHORT_ANSWER + 1 ESSAY_CODE)
DEFAULT_MINI_EXAM_SPECS = [
    {"bai_hoc": "Bài 17", "loai_cau_hoi": "MCQ", "muc_do": "NB"},
    {"bai_hoc": "Bài 19", "loai_cau_hoi": "MCQ", "muc_do": "TH"},
    {"bai_hoc": "Bài 22", "loai_cau_hoi": "MCQ", "muc_do": "TH"},
    {"bai_hoc": "Bài 20", "loai_cau_hoi": "TRUE_FALSE", "muc_do": "TH"},
    {"bai_hoc": "Bài 21", "loai_cau_hoi": "SHORT_ANSWER", "muc_do": "VD"},
    {"bai_hoc": "Bài 26", "loai_cau_hoi": "ESSAY_CODE", "muc_do": "VD"},
]


def _load_recent_blueprints() -> list[str]:
    """Tải danh sách tối đa 90 blueprint_id đã dùng ở 5 lần sinh đề gần nhất."""
    try:
        if os.path.exists(RECENT_BLUEPRINTS_PATH):
            with open(RECENT_BLUEPRINTS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return [str(x).strip() for x in data if str(x).strip()]
            if isinstance(data, dict):
                return [str(x).strip() for x in data.get("recent_blueprints", []) if str(x).strip()]
    except Exception as e:
        print(f"   ⚠️ Không đọc được recent_blueprints.json ({e})", flush=True)
    return []


def _save_recent_blueprints(new_blueprint_ids: list[str]) -> None:
    """Lưu nguyên tử danh sách blueprint_id vào data/recent_blueprints.json, giữ tối đa 90 ID của 5 đề gần nhất."""
    with _RECENT_BP_LOCK:
        try:
            existing = _load_recent_blueprints()
            clean_new = [str(x).strip() for x in new_blueprint_ids if str(x).strip()]
            combined = [x for x in existing if x not in set(clean_new)] + clean_new
            trimmed = combined[-90:]
            payload = {"recent_blueprints": trimmed}
            parent = os.path.dirname(os.path.abspath(RECENT_BLUEPRINTS_PATH))
            os.makedirs(parent, exist_ok=True)
            if _sm_atomic_write_json is not None:
                _sm_atomic_write_json(RECENT_BLUEPRINTS_PATH, payload)
                return
            fd, tmp_path = tempfile.mkstemp(prefix=".recent_bp_", suffix=".json.tmp", dir=parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, RECENT_BLUEPRINTS_PATH)
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                raise
        except Exception as e:
            print(f"   ⚠️ Không ghi được recent_blueprints.json ({e})", flush=True)


_EC_BLUEPRINT_DESCRIPTIONS: dict[str, str] = {
    "EC_BMI_CALC": "Tính chỉ số thể trạng BMI và phân loại (Bài 18 - Vào/Ra)",
    "EC_ELECTRICITY_BILL": "Tính tiền điện sinh hoạt theo bậc thang",
    "EC_WATER_BILL": "Tính tiền nước sinh hoạt gia đình",
    "EC_GRADE_CLASS": "Xếp loại học lực học sinh theo điểm trung bình",
    "EC_TRIANGLE_CHECK": "Kiểm tra 3 cạnh của một tam giác và phân loại",
    "EC_LEAP_YEAR": "Kiểm tra năm nhuận theo lịch Dương",
    "EC_TAXI_FARE": "Tính cước taxi theo quãng đường bậc thang",
    "EC_PERFECT_SQUARES": "Đếm số lượng số chính phương trong đoạn",
    "EC_WHILE_LIMIT": "Vòng lặp while cộng dồn đến khi vượt ngưỡng",
    "EC_BANK_INTEREST": "Tính số tháng gửi tiết kiệm lãi kép đạt mục tiêu",
    "EC_AVG_SCORE": "Tính điểm trung bình học tập từ danh sách điểm",
    "EC_TEMP_FILTER": "Lọc các ngày có nhiệt độ vượt ngưỡng trong danh sách",
    "EC_MAX_VALUE": "Tìm giá trị lớn nhất trong danh sách số nguyên",
    "EC_SECOND_LARGEST": "Tìm phần tử lớn thứ nhì trong danh sách",
    "EC_FILTER_REVENUE": "Lọc các khoản doanh thu đạt chỉ tiêu",
    "EC_EVEN_IDX_SUM": "Tính tổng các phần tử ở vị trí chỉ số chẵn trong danh sách",
    "EC_FIRST_NEG_IDX": "Tìm vị trí xuất hiện đầu tiên của số âm trong danh sách",
    "EC_IS_SORTED_ASC": "Kiểm tra danh sách có được sắp xếp không giảm hay không",
    "EC_EVEN_ODD_SPLIT": "Duyệt và lọc danh sách các số chẵn/lẻ",
    "EC_EVEN_ODD_LIST_SPLIT": "Tách danh sách thành hai danh sách chẵn và lẻ",
    "EC_COUNT_MAX_FREQ": "Tìm giá trị lớn nhất và đếm số lần xuất hiện trong danh sách",
    "EC_COUNT_CHAR": "Đếm số lần xuất hiện của kí tự trong xâu",
    "EC_COUNT_VOWELS": "Đếm số lượng nguyên âm trong xâu kí tự",
    "EC_REV_STRING": "Đảo ngược xâu kí tự bằng vòng lặp",
    "EC_NORM_FULLNAME": "Chuẩn hóa xâu kí tự loại bỏ khoảng trắng thừa",
    "EC_FUNC_RECT": "Hàm tính chu vi và diện tích hình chữ nhật",
    "EC_FUNC_PASSWORD": "Hàm kiểm tra tính hợp lệ của mật khẩu",
    "EC_FUNC_PRIME": "Hàm kiểm tra và đếm số lượng số nguyên tố",
    "EC_CIRCLE_AREA": "Hàm tính diện tích hình tròn",
    "EC_IS_PERFECT_NUM": "Hàm kiểm tra số hoàn hảo",
    "EC_PASSWORD_STRENGTH": "Hàm có tham số đánh giá độ mạnh mật khẩu (Bài 27)",
    "EC_SAFE_DIV_DEBUG": "Phát hiện và phòng ngừa lỗi chia cho 0 (ZeroDivisionError)",
    "EC_MIN_DIV5": "Đếm số chia hết cho 5 và tìm giá trị nhỏ nhất",
    "EC_STR_DIGITS": "Đếm số lượng chữ số trong xâu mã định danh",
    "EC_WORDS_LONGER": "Lọc các từ có độ dài lớn hơn ngưỡng trong xâu văn bản",
    "EC_KEYWORD_FREQ": "Tổng hợp hàm và danh sách/xâu đếm tần suất từ khóa (Bài 32)",
}

_LESSON_YCCD_MAP: dict[str, str] = {
    "Bài 16": "Nhận biết môi trường lập trình Python, chế độ gõ lệnh trực tiếp/soạn thảo và lệnh print().",
    "Bài 17": "Sử dụng đúng biến, phép gán, biểu thức số học và từ khóa trong Python.",
    "Bài 18": "Thực hiện nhập/xuất dữ liệu với input(), print() và chuyển đổi kiểu int(), float(), str().",
    "Bài 19": "Viết và đọc hiểu biểu thức lôgic, cấu trúc rẽ nhánh if và if-else giải bài toán thực tế.",
    "Bài 20": "Vận dụng câu lệnh lặp với số lần biết trước for kết hợp vùng giá trị range().",
    "Bài 21": "Vận dụng câu lệnh lặp với số lần chưa biết trước while và kiểm soát điều kiện dừng.",
    "Bài 22": "Khởi tạo, truy cập phần tử qua chỉ số và duyệt kiểu dữ liệu danh sách (list).",
    "Bài 23": "Sử dụng toán tử in và các thao tác/phương thức xử lý danh sách (append, insert, remove, clear).",
    "Bài 24": "Xử lý kiểu dữ liệu xâu kí tự (str), hàm len(), truy cập chỉ số và duyệt kí tự.",
    "Bài 25": "Vận dụng các phương thức xử lý xâu kí tự chuẩn SGK (find, split, join).",
    "Bài 26": "Thiết kế chương trình con bằng từ khóa def và trả về giá trị qua lệnh return.",
    "Bài 27": "Phân biệt và sử dụng đúng tham số hình thức và đối số khi gọi hàm.",
    "Bài 28": "Xác định đúng phạm vi biến cục bộ trong hàm và biến toàn cục bên ngoài hàm.",
    "Bài 29": "Nhận biết và phân loại lỗi cú pháp (SyntaxError), lỗi ngoại lệ (Runtime) và lỗi lôgic.",
    "Bài 30": "Thực hiện kiểm thử chương trình theo bộ dữ liệu biên và truy vết gỡ lỗi.",
    "Bài 31": "Phân rã bài toán và viết chương trình thực hành kết hợp hàm, danh sách và xâu kí tự.",
    "Bài 32": "Tổng hợp cấu trúc điều khiển, danh sách, xâu kí tự và hàm giải quyết vấn đề.",
}

_CACHED_DYNAMIC_POOLS: dict[str, Any] | None = None


_BP_ID_CONST_RE = re.compile(
    r"^(?:B\d{2}_(?:MCQ|TF|SA)_[A-Z0-9_]+|(?:MCQ|TF|SA)_B\d{2}_[A-Z0-9_]+|EC_[A-Z0-9_]+)$"
)


def _extract_fn_blueprint_id(fn: Any, _qtype_prefix: str = "") -> str:
    code_obj = getattr(fn, "__code__", None)
    if code_obj is not None:
        for const_val in code_obj.co_consts:
            if isinstance(const_val, str) and _BP_ID_CONST_RE.match(const_val):
                return const_val
    return getattr(fn, "__name__", "UNKNOWN_BP")


def _get_dynamic_topic_f_pools() -> dict[str, Any]:
    """
    Đọc động 100% phạm vi bài học và danh sách 157 blueprints từ core.symbolic_engine._build_registry()
    (Vá #5 / NCKH-01: loại bỏ hoàn toàn gán sai Bài 31/32 vào MCQ/TF, Bài 29 vào SA, hoặc bỏ sót Bài 18/27/32 ở EC).
    """
    global _CACHED_DYNAMIC_POOLS
    if _CACHED_DYNAMIC_POOLS is not None:
        return _CACHED_DYNAMIC_POOLS

    reg = _build_registry()
    mcq_slots: list[tuple[str, str]] = []
    tf_slots: list[tuple[str, str]] = []
    sa_slots: list[tuple[str, str]] = []
    ec_pool: list[tuple[str, str, str, str]] = []

    for (lesson_num, qtype), fns in sorted(reg.items()):
        if not fns:
            continue
        lesson_label = f"Bài {lesson_num}"
        if qtype == "MCQ":
            for fn in fns:
                mcq_slots.append((lesson_label, _extract_fn_blueprint_id(fn, "B")))
        elif qtype == "TRUE_FALSE":
            for fn in fns:
                tf_slots.append((lesson_label, _extract_fn_blueprint_id(fn, "B")))
        elif qtype == "SHORT_ANSWER":
            for fn in fns:
                sa_slots.append((lesson_label, _extract_fn_blueprint_id(fn, "B")))
        elif qtype == "ESSAY_CODE":
            for fn in fns:
                bp_id = _extract_fn_blueprint_id(fn, "EC_")
                desc = _EC_BLUEPRINT_DESCRIPTIONS.get(bp_id, f"Bài toán lập trình {bp_id} ({lesson_label})")
                ec_pool.append((lesson_label, desc, bp_id, getattr(fn, "__name__", bp_id)))

    _CACHED_DYNAMIC_POOLS = {
        "mcq_lessons": sorted({bh for bh, _ in mcq_slots}, key=lambda s: int(s.split()[1])),
        "tf_lessons": sorted({bh for bh, _ in tf_slots}, key=lambda s: int(s.split()[1])),
        "sa_lessons": sorted({bh for bh, _ in sa_slots}, key=lambda s: int(s.split()[1])),
        "mcq_slots": mcq_slots,
        "tf_slots": tf_slots,
        "sa_slots": sa_slots,
        "ec_pool": ec_pool,
    }
    return _CACHED_DYNAMIC_POOLS


def _allocate_balanced_lessons_from_slots(
    slots: list[tuple[str, str]],
    count: int,
    recent_set: set[str],
) -> list[str]:
    """
    Phân bổ `count` bài học từ danh sách slot blueprint thật:
    1. Ưu tiên tuyệt đối các slot có `blueprint_id` chưa xuất hiện trong `recent_set` (chống trùng xuyên đề).
    2. Trải đều qua các bài học khác nhau trước (mỗi bài 1 câu), sau đó mới lấy tiếp slot tươi thứ 2, 3... của bài có nhiều blueprint.
    3. Nếu `count > len(slots)`, xoay vòng an toàn qua `itertools.cycle` không bao giờ cắt cụt.
    """
    if count <= 0 or not slots:
        return []

    fresh_by_lesson: dict[str, list[str]] = {}
    used_by_lesson: dict[str, list[str]] = {}
    for bh, bp_id in slots:
        if bp_id not in recent_set:
            fresh_by_lesson.setdefault(bh, []).append(bp_id)
        else:
            used_by_lesson.setdefault(bh, []).append(bp_id)

    for mp in (fresh_by_lesson, used_by_lesson):
        for lst in mp.values():
            random.shuffle(lst)

    ordered_slots: list[str] = []
    # Lượt 1+: lấy theo tầng (round-robin qua các bài học còn slot tươi)
    while any(fresh_by_lesson.values()):
        avail_lessons = [bh for bh, lst in fresh_by_lesson.items() if lst]
        random.shuffle(avail_lessons)
        for bh in avail_lessons:
            fresh_by_lesson[bh].pop()
            ordered_slots.append(bh)

    # Tiếp theo mới xét các slot từng dùng ở các đề trước (cũng round-robin qua các bài)
    while any(used_by_lesson.values()):
        avail_lessons = [bh for bh, lst in used_by_lesson.items() if lst]
        random.shuffle(avail_lessons)
        for bh in avail_lessons:
            used_by_lesson[bh].pop()
            ordered_slots.append(bh)

    if count <= len(ordered_slots):
        chosen = ordered_slots[:count]
    else:
        cyc = itertools.cycle(ordered_slots)
        chosen = [next(cyc) for _ in range(count)]
    random.shuffle(chosen)
    return chosen


def _rotate_topic_f_specs(
    specs: list[dict],
    recent_blueprint_ids: set[str] | list[str] | None = None,
) -> list[dict]:
    """
    Khi sinh đề toàn Chủ đề F (số câu >= 8 và bao quát >= 4 bài học):
    đọc động từ `core.symbolic_engine._build_registry()` để chỉ gán bài học L cho dạng T
    khi cặp (L, T) thực sự có blueprint trong kho:
      - MCQ: Bài 16..30 (không gán Bài 31, 32)
      - TRUE_FALSE: Bài 16..30 (không gán Bài 31, 32)
      - SHORT_ANSWER: Bài 16..28, 30 (loại Bài 29, 31, 32)
      - ESSAY_CODE: đủ 36/36 blueprints (gồm cả Bài 18 EC_BMI_CALC, Bài 27 EC_PASSWORD_STRENGTH, Bài 32 EC_KEYWORD_FREQ),
        xoay vòng bằng `itertools.cycle` khi `n_ec > len(ec_pool)`.
    """
    if not specs or len(specs) < 8:
        return specs

    distinct_lessons = {s.get("bai_hoc", "").split(":")[0].strip() for s in specs}
    if len(distinct_lessons) < 4:
        return specs

    pools = _get_dynamic_topic_f_pools()
    recent_set = (
        set(recent_blueprint_ids)
        if recent_blueprint_ids is not None
        else set(_load_recent_blueprints())
    )

    mcq_specs = [s for s in specs if s.get("loai_cau_hoi") == "MCQ"]
    tf_specs = [s for s in specs if s.get("loai_cau_hoi") == "TRUE_FALSE"]
    sa_specs = [s for s in specs if s.get("loai_cau_hoi") == "SHORT_ANSWER"]
    ec_specs = [s for s in specs if s.get("loai_cau_hoi") == "ESSAY_CODE"]

    chosen_mcq = _allocate_balanced_lessons_from_slots(pools["mcq_slots"], len(mcq_specs), recent_set)
    chosen_tf = _allocate_balanced_lessons_from_slots(pools["tf_slots"], len(tf_specs), recent_set)
    chosen_sa = _allocate_balanced_lessons_from_slots(pools["sa_slots"], len(sa_specs), recent_set)

    # 4. Xoay vòng ESSAY_CODE trên đủ 36 blueprints thật, ưu tiên blueprint chưa nằm trong recent_set & khác bài học
    n_ec = len(ec_specs)
    chosen_ec: list[tuple[str, str]] = []
    if n_ec > 0:
        ec_all = list(pools["ec_pool"])
        random.shuffle(ec_all)
        fresh_ec = [item for item in ec_all if item[2] not in recent_set]
        stale_ec = [item for item in ec_all if item[2] in recent_set]

        ordered_ec: list[tuple[str, str]] = []
        seen_lessons: set[str] = set()
        rem_fresh: list[tuple[str, str, str, str]] = []
        for bh, desc, bp_id, fn_name in fresh_ec:
            if bh not in seen_lessons:
                ordered_ec.append((bh, desc))
                seen_lessons.add(bh)
            else:
                rem_fresh.append((bh, desc, bp_id, fn_name))
        for bh, desc, _bp_id, _fn_name in rem_fresh:
            ordered_ec.append((bh, desc))

        seen_stale_lessons: set[str] = set()
        rem_stale: list[tuple[str, str, str, str]] = []
        for bh, desc, bp_id, fn_name in stale_ec:
            if bh not in seen_stale_lessons:
                ordered_ec.append((bh, desc))
                seen_stale_lessons.add(bh)
            else:
                rem_stale.append((bh, desc, bp_id, fn_name))
        for bh, desc, _bp_id, _fn_name in rem_stale:
            ordered_ec.append((bh, desc))

        if n_ec <= len(ordered_ec):
            chosen_ec = ordered_ec[:n_ec]
        else:
            for idx_ec, (bh, desc) in zip(range(n_ec), itertools.cycle(ordered_ec)):
                if idx_ec < len(ordered_ec):
                    chosen_ec.append((bh, desc))
                else:
                    variant_round = (idx_ec // len(ordered_ec)) + 1
                    chosen_ec.append((bh, f"{desc} (biến thể #{variant_round}.{idx_ec + 1})"))

    rotated: list[dict] = []
    for orig, new_bh in zip(mcq_specs, chosen_mcq):
        c = dict(orig)
        c["bai_hoc"] = new_bh
        rotated.append(c)

    for orig, new_bh in zip(tf_specs, chosen_tf):
        c = dict(orig)
        c["bai_hoc"] = new_bh
        rotated.append(c)

    for orig, new_bh in zip(sa_specs, chosen_sa):
        c = dict(orig)
        c["bai_hoc"] = new_bh
        rotated.append(c)

    for orig, (new_bh, detail) in zip(ec_specs, chosen_ec):
        c = dict(orig)
        c["bai_hoc"] = new_bh
        c["chu_de_chi_tiet"] = detail
        rotated.append(c)

    return rotated


STOPWORDS = {
    "là", "và", "của", "các", "trong", "cho", "với", "được", "một", "có", "để",
    "khi", "này", "đó", "từ", "theo", "sau", "đây", "về", "hay", "hoặc", "như",
    "không", "thì", "mà", "những", "bằng", "vào", "ra", "trên", "dưới", "tại",
    "câu", "lệnh", "chương", "trình", "python", "kết", "quả", "màn", "hình",
}


def _tokenize(text: str) -> set[str]:
    toks = re.findall(r"[0-9a-zA-ZÀ-ỹ_]+", str(text).lower())
    return {t for t in toks if len(t) >= 2 and t not in STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _get_point_map(point_overrides: dict[str, float] | None = None) -> dict[str, float]:
    """
    Đọc thang điểm chuẩn từ data/ma_tran_de.json, hỗ trợ ghi đè theo `diem_theo_loai` của từng Preset
    (CV 7991 45p / TT 22 15p / QĐ 764 TN THPT) để mọi cấu trúc đề đều cộng tròn 10.0 điểm.
    """
    matrix = get_exam_matrix()
    cfg = matrix.get("cau_truc_va_thang_diem_2025_2026", {})
    base = {
        "MCQ": float(cfg.get("MCQ", {}).get("diem_moi_cau", 0.25)),
        "TRUE_FALSE": float(cfg.get("TRUE_FALSE", {}).get("diem_toi_da_moi_cau", 1.0)),
        "SHORT_ANSWER": float(cfg.get("SHORT_ANSWER", {}).get("diem_moi_cau", 0.5)),
        "ESSAY_CODE": float(cfg.get("ESSAY_CODE", {}).get("diem_moi_cau", 1.0)),
    }
    if isinstance(point_overrides, dict):
        for k in ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE"):
            if k in point_overrides and point_overrides[k] is not None:
                base[k] = float(point_overrides[k])
    return base


def _extract_item_text(item: dict) -> str:
    q = item.get("question_json", {})
    loai = item.get("loai_cau_hoi", "MCQ")
    if loai == "MCQ":
        return " ".join(str(q.get(k, "")) for k in ("cau_hoi", "A", "B", "C", "D"))
    if loai == "TRUE_FALSE":
        parts = [str(q.get("cau_hoi_chung", ""))]
        for k in ("a", "b", "c", "d"):
            obj = q.get(k) or {}
            if isinstance(obj, dict):
                parts.append(str(obj.get("menh_de", "")))
        return " ".join(parts)
    if loai == "SHORT_ANSWER":
        return f"{q.get('cau_hoi', '')} {q.get('dap_an_ngan', '')}"
    return f"{q.get('tinh_huong', '')} {q.get('yeu_cau_hoc_sinh', '')}"


def _extract_answer_phrase(item: dict) -> str:
    """Lấy nội dung đáp án cốt lõi của một câu hỏi để phát hiện lộ đáp án chéo."""
    q = item.get("question_json", {})
    loai = item.get("loai_cau_hoi", "MCQ")
    if loai == "MCQ":
        ans_key = str(q.get("dap_an", "")).strip().upper()
        if ans_key in ("A", "B", "C", "D"):
            return str(q.get(ans_key, "")).strip()
        return ""
    if loai == "SHORT_ANSWER":
        return str(q.get("dap_an_ngan", "")).strip()
    return ""


def _extract_stem(item: dict) -> str:
    q = item.get("question_json", {})
    loai = item.get("loai_cau_hoi", "MCQ")
    if loai in ("MCQ", "SHORT_ANSWER"):
        return str(q.get("cau_hoi", "")).strip()
    if loai == "TRUE_FALSE":
        return str(q.get("cau_hoi_chung", "")).strip()
    return f"{q.get('tinh_huong', '')} {q.get('yeu_cau_hoc_sinh', '')}".strip()


def _detect_exam_motifs(item: dict) -> list[tuple[str, str]]:
    """
    Nhận diện các mô-típ thuật toán / chủ đề dễ bị lặp trên toàn đề thi (bất kể thuộc phần nào):
      1. 'tính tổng các số chẵn'
      2. 'chế độ gõ lệnh trực tiếp'
      3. 'lệnh gán đúng cú pháp'
    """
    q = item.get("question_json") or {}
    combined = _extract_item_text(item)
    if item.get("loai_cau_hoi") == "ESSAY_CODE":
        combined = f"{combined}\n{q.get('dap_an_mau', '')}"
    low = combined.lower()

    motifs: list[tuple[str, str]] = []

    # 1. Mô-típ tính tổng các số tự nhiên chẵn / tổng các số ... chẵn
    has_even_sum_text = bool(
        "tổng các số tự nhiên chẵn" in low
        or re.search(r"tổng\s+(?:các\s+)?(?:số|phần\s+tử|giá\s+trị)[^.\n]{0,30}chẵn|tính\s+tổng\s+chẵn", low)
    )
    has_even_sum_code = bool(
        re.search(r"%\s*2\s*==\s*0", low)
        and re.search(r"(?:tong|sum|total|s)\s*(?:\+=|=\s*(?:tong|sum|total|s)\s*\+)", low)
    )
    if has_even_sum_text or has_even_sum_code:
        motifs.append(("tong_so_chan", "tổng các số tự nhiên chẵn / tổng các số chẵn"))

    # 2. Mô-típ chế độ gõ lệnh trực tiếp (chỉ cho phép tối đa 1 câu duy nhất trong toàn đề)
    if any(
        cue in low
        for cue in (
            "chế độ gõ lệnh trực tiếp",
            "gõ lệnh trực tiếp",
            "chế độ tương tác",
            "dấu nhắc >>>",
        )
    ):
        motifs.append(("che_do_go_lenh_truc_tiep", "chế độ gõ lệnh trực tiếp"))

    # 3. Mô-típ lệnh gán đúng cú pháp
    if re.search(r"(?:lệnh\s+gán|cách\s+gán|phép\s+gán|câu\s+lệnh\s+gán)[^\n.?]*(?:đúng|hợp\s+lệ)", low):
        motifs.append(("lenh_gan_dung_cu_phap", "lệnh gán đúng cú pháp"))

    return motifs


# ==============================================================================
# NODE EXAM_CRITIC: PHẢN BIỆN TOÀN ĐỀ (CHỐNG TRÙNG LẶP & LỘ ĐÁP ÁN CHÉO)
# ==============================================================================

def _get_item_stem_hash(item: dict) -> str:
    """Tạo mã băm chuẩn hóa của câu dẫn để chống trùng 100%."""
    stem = _extract_stem(item)
    norm = re.sub(r"\s+", " ", stem).strip().lower()
    return hashlib.md5(norm.encode("utf-8")).hexdigest()


def exam_critic(draft_items: list[dict], point_overrides: dict[str, float] | None = None) -> dict[str, Any]:
    """
    Phản biện toàn bộ đề dự thảo:
      1. Loại bỏ các câu hỏi bị trùng lặp ý/nội dung (Jaccard >= 0.62 hoặc câu dẫn trùng nhau).
      2. Chống trùng mô-típ thuật toán trên toàn đề ('tính tổng các số chẵn', 'chế độ gõ lệnh trực tiếp', 'lệnh gán đúng cú pháp').
      3. Phát hiện & loại bỏ trường hợp câu này làm lộ trực tiếp đáp án dài của câu kia trong cùng bài học.
      4. Tính tổng điểm & bảng phân bổ điểm chuẩn theo cấu trúc 2025-2026 từ data/ma_tran_de.json (hoặc point_overrides).
    """
    point_map = _get_point_map(point_overrides)
    kept_items: list[dict] = []
    removed_items: list[dict] = []
    critic_notes: list[str] = []

    kept_tokens: list[set[str]] = []
    kept_stems: list[str] = []
    kept_blueprint_ids: set[str] = set()
    kept_stem_hashes: set[str] = set()
    seen_motifs: dict[str, tuple[int, str]] = {}
    motif_counts: dict[str, int] = {}

    for idx, item in enumerate(draft_items, 1):
        q_obj = item.get("question_json") or {}
        val_obj = item.get("validation_result")
        full_txt = _extract_item_text(item)
        stem = _extract_stem(item)
        toks = _tokenize(full_txt)
        stem_norm = re.sub(r"\s+", " ", stem.lower())
        stem_hash = _get_item_stem_hash(item)
        bp_id = str(item.get("blueprint_id", "")).strip()
        item_motifs = _detect_exam_motifs(item)

        drop_reason = ""

        # Chốt chặn tuyệt đối: loại câu rỗng hoặc câu chưa đạt chuẩn kiểm định (is_pass == False)
        if not isinstance(q_obj, dict) or not q_obj or not stem_norm:
            drop_reason = "Câu hỏi rỗng hoặc thiếu thân câu hỏi."
        elif isinstance(val_obj, dict) and val_obj and val_obj.get("is_pass") is False:
            drop_reason = "Câu hỏi chưa đạt chuẩn kiểm định 2 tầng (is_pass=False), đưa vào hàng đợi Backfill."
        elif bp_id and bp_id in kept_blueprint_ids:
            drop_reason = f"Trùng blueprint_id '{bp_id}' với câu đã có trong đề."
        elif stem_hash and stem_hash in kept_stem_hashes:
            drop_reason = f"Trùng lặp hoàn toàn câu dẫn (stem hash {stem_hash[:8]}) với câu đã có trong đề."

        # Bộ đếm chủ đề bài toán toàn đề: chỉ cho phép tối đa 1 câu duy nhất mỗi mô-típ dễ lặp
        if not drop_reason:
            for m_key, m_label in item_motifs:
                if motif_counts.get(m_key, 0) >= 1:
                    first_k_idx, first_bh = seen_motifs[m_key]
                    drop_reason = (
                        f"Trùng mô-típ bài toán '{m_label}' với Câu #{first_k_idx} ({first_bh}) "
                        "(tối đa 1 câu/đề) -> đẩy sang Backfill bắt buộc đổi sang bài toán khác "
                        "(tìm max/min, đếm phần tử, xử lý xâu, hàm tính toán)."
                    )
                    break

        # Kiểm tra trùng lặp ý / nội dung với các câu đã giữ lại
        if not drop_reason:
            for k_idx, (prev_item, prev_toks, prev_stem) in enumerate(zip(kept_items, kept_tokens, kept_stems), 1):
                sim = _jaccard(toks, prev_toks)
                if (stem_norm and stem_norm == prev_stem) or sim >= 0.62:
                    drop_reason = (
                        f"Trùng lặp nội dung/ý tưởng với Câu #{k_idx} ({prev_item['bai_hoc']} - {prev_item['loai_cau_hoi']}, độ tương đồng {sim:.0%})."
                    )
                    break

                # Kiểm tra lộ đáp án chéo (chỉ xét với đáp án dài >= 18 ký tự mang nghĩa định nghĩa/cú pháp, tránh báo nhầm con số đơn lẻ)
                ans_prev = _extract_answer_phrase(prev_item)
                if len(ans_prev) >= 18 and ans_prev.lower() in full_txt.lower() and prev_item["bai_hoc"] == item["bai_hoc"]:
                    drop_reason = (
                        f"Làm lộ đáp án trực tiếp của Câu #{k_idx} ({prev_item['bai_hoc']}): chứa nguyên văn đáp án '{ans_prev[:50]}'."
                    )
                    break

                ans_curr = _extract_answer_phrase(item)
                prev_full = _extract_item_text(prev_item)
                if len(ans_curr) >= 18 and ans_curr.lower() in prev_full.lower() and prev_item["bai_hoc"] == item["bai_hoc"]:
                    drop_reason = (
                        f"Bị Câu #{k_idx} ({prev_item['bai_hoc']}) làm lộ đáp án '{ans_curr[:50]}'."
                    )
                    break

        if drop_reason:
            removed_items.append({**item, "ly_do_loai": drop_reason})
            critic_notes.append(f"Loại câu dự thảo #{idx} ({item['bai_hoc']} - {item['loai_cau_hoi']}): {drop_reason}")
        else:
            loai = item["loai_cau_hoi"]
            new_pos = len(kept_items) + 1
            enriched = {
                **item,
                "so_thu_tu": new_pos,
                "diem_toi_da": point_map.get(loai, 0.25),
            }
            kept_items.append(enriched)
            kept_tokens.append(toks)
            kept_stems.append(stem_norm)
            if bp_id:
                kept_blueprint_ids.add(bp_id)
            if stem_hash:
                kept_stem_hashes.add(stem_hash)
            for m_key, _ in item_motifs:
                seen_motifs.setdefault(m_key, (new_pos, item["bai_hoc"]))
                motif_counts[m_key] = motif_counts.get(m_key, 0) + 1

    # Tính bảng phân bổ điểm chuẩn 2025-2026
    breakdown: dict[str, dict[str, Any]] = {}
    tong_diem = 0.0
    for loai in ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE"):
        sub = [x for x in kept_items if x["loai_cau_hoi"] == loai]
        if sub:
            d_cau = point_map[loai]
            d_phan = round(len(sub) * d_cau, 2)
            tong_diem = round(tong_diem + d_phan, 2)
            breakdown[loai] = {
                "so_cau": len(sub),
                "diem_moi_cau": d_cau,
                "tong_diem_phan": d_phan,
            }

    if not critic_notes:
        critic_notes.append("Toàn bộ đề kiểm tra không bị trùng lặp ý và không có câu nào làm lộ đáp án của câu khác.")

    return {
        "items": kept_items,
        "removed_items": removed_items,
        "critic_notes": critic_notes,
        "bang_diem_chi_tiet": breakdown,
        "tong_so_cau": len(kept_items),
        "tong_diem": tong_diem,
    }


def _extract_compact_code_signature(item: dict) -> str:
    """Trích xuất đoạn mã Python (hoặc câu dẫn rút gọn) của 1 câu hỏi để truyền vào avoid_snippets chống lặp."""
    stem = _extract_stem(item)
    code_lines = [
        line.strip()
        for line in stem.splitlines()
        if line.strip() and any(m in line for m in ("=", "for ", "while ", "if ", "def ", "print(", "range(", "["))
    ]
    if code_lines:
        return " ; ".join(code_lines[:4])[:95]
    return re.sub(r"\s+", " ", stem).strip()[:90]


def _recompute_exam_summary(items: list[dict], point_map: dict[str, float]) -> tuple[dict[str, dict[str, Any]], float]:
    """Đánh lại số thứ tự và tính lại bảng phân bổ điểm + tổng điểm chuẩn 2025-2026."""
    breakdown: dict[str, dict[str, Any]] = {}
    tong_diem = 0.0
    for idx, it in enumerate(items, 1):
        loai = it["loai_cau_hoi"]
        it["so_thu_tu"] = idx
        it["diem_toi_da"] = point_map.get(loai, 0.25)
    for loai in ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE"):
        sub = [x for x in items if x["loai_cau_hoi"] == loai]
        if sub:
            d_cau = point_map[loai]
            d_phan = round(len(sub) * d_cau, 2)
            tong_diem = round(tong_diem + d_phan, 2)
            breakdown[loai] = {
                "so_cau": len(sub),
                "diem_moi_cau": d_cau,
                "tong_diem_phan": d_phan,
            }
    return breakdown, tong_diem


def _unload_embedding_vram() -> bool:
    """
    Giải phóng 100% VRAM của mô hình embedding (nomic-embed-text) trên Ollama
    trước khi bước vào Pha 2 sinh câu hỏi trên llama3.2_tinhoc10 (an toàn tuyệt đối cho 4GB VRAM).
    """
    if is_ollama_temporarily_down():
        return False
    try:
        with reentrant_vram_guard():
            resp = requests.post(
                f"{OLLAMA_BASE_URL}/api/embed",
                json={"model": "nomic-embed-text", "keep_alive": 0},
                timeout=(1.5, 10.0),
            )
        ok = resp.status_code == 200
        print(
            f"[VRAM CLEANUP] Giải phóng nomic-embed-text (keep_alive=0): {'OK' if ok else f'HTTP {resp.status_code}'}",
            flush=True,
        )
        return ok
    except (requests.ConnectTimeout, requests.ConnectionError) as e:
        mark_ollama_temporarily_down(5.0)
        print(f"[VRAM CLEANUP] Cảnh báo không thể giải phóng embedding VRAM: {e}", flush=True)
        return False
    except Exception as e:
        print(f"[VRAM CLEANUP] Cảnh báo không thể giải phóng embedding VRAM: {e}", flush=True)
        return False


def _unload_llm_vram(model_name: str = MODEL_NAME) -> bool:
    """Giải phóng tức thì 100% VRAM/RAM của mô hình sinh đề (llama3.2_tinhoc10) sau khi ghép xong đề."""
    if is_ollama_temporarily_down():
        return False
    try:
        with reentrant_vram_guard():
            resp = requests.post(
                f"{OLLAMA_BASE_URL}/api/generate",
                json={"model": model_name, "keep_alive": 0},
                timeout=(1.5, 10.0),
            )
        ok = resp.status_code == 200
        print(
            f"[VRAM CLEANUP] Giải phóng {model_name} (keep_alive=0): {'OK' if ok else f'HTTP {resp.status_code}'}",
            flush=True,
        )
        return ok
    except (requests.ConnectTimeout, requests.ConnectionError) as e:
        mark_ollama_temporarily_down(5.0)
        print(f"[VRAM CLEANUP] Cảnh báo không thể giải phóng LLM VRAM ({model_name}): {e}", flush=True)
        return False
    except Exception as e:
        print(f"[VRAM CLEANUP] Cảnh báo không thể giải phóng LLM VRAM ({model_name}): {e}", flush=True)
        return False


def _clone_evidence_with_fresh_seed(base_pkg: dict, loai: str) -> dict:
    """
    Sao chép Evidence Package đã tiền truy xuất và thay bằng 1 Hạt giống dữ liệu (Problem Seed)
    ngẫu nhiên mới hoàn toàn (thuần Python, 0ms embedding, không tải lại nomic-embed-text vào VRAM).
    """
    cloned = dict(base_pkg)
    lesson = cloned.get("bai_hoc", "Bài 19")
    fresh_seed = generate_problem_seed(lesson, loai)
    cloned["problem_seed"] = fresh_seed

    ctx = str(cloned.get("formatted_context", ""))
    seed_marker = "\n\n### HẠT GIỐNG DỮ LIỆU MỚI"
    new_seed_block = (
        f"### HẠT GIỐNG DỮ LIỆU MỚI (BẮT BUỘC DÙNG ĐỂ ĐA DẠNG BÀI TOÁN):\n- {fresh_seed['prompt_hint']}"
    )
    if seed_marker in ctx:
        body_part = ctx.split(seed_marker, 1)[0]
        new_ctx = f"{body_part}\n\n{new_seed_block}"
    else:
        new_ctx = f"{ctx}\n\n{new_seed_block}"

    cloned["formatted_context"] = new_ctx
    cloned["estimated_context_tokens"] = estimate_tokens(new_ctx)
    return cloned


def assemble_exam(
    specs: list[dict] | None = None,
    enable_logging: bool = True,
    progress_callback=None,
    max_backfill_rounds: int = 2,
    use_neuro_symbolic: bool = True,
    point_overrides: dict[str, float] | None = None,
    llm_config: dict | None = None,
    generation_mode: str = "neuro_symbolic",
    min_interval_sec: float = 4.0,
) -> dict[str, Any]:
    """
    Ghép một đề kiểm tra hoàn chỉnh theo danh sách yêu cầu (specs):
      - `neuro_symbolic` (mặc định): 157 Blueprints chuẩn nhanh + LLM làm mượt.
      - `seed_mutation`: Lai hạt giống (Blueprint + Biến dị nâng bậc, cân bằng cho Local Ollama 3B).
      - `dynamic_batch`: Sinh động sáng tạo + Nâng bậc (1 request/phần + Reverse Sandbox, tối ưu Cloud API).
      - CUỐI PHIÊN (`finally:`): Chỉ unload `llama3.2_tinhoc10` (`keep_alive=0`) khi dùng Local Ollama
        hoặc khi đã kích hoạt `used_local_fallback == True`.
    """
    norm_llm_cfg = normalize_llm_config(llm_config)
    norm_mode = str(generation_mode or "neuro_symbolic").strip().lower()
    if norm_mode not in ("neuro_symbolic", "seed_mutation", "dynamic_batch"):
        norm_mode = "neuro_symbolic"
    runtime_flags = {"used_local_fallback": False}
    try:
        return _assemble_exam_core(
            specs=specs,
            enable_logging=enable_logging,
            progress_callback=progress_callback,
            max_backfill_rounds=max_backfill_rounds,
            use_neuro_symbolic=use_neuro_symbolic,
            point_overrides=point_overrides,
            llm_config=norm_llm_cfg,
            runtime_flags=runtime_flags,
            generation_mode=norm_mode,
            min_interval_sec=min_interval_sec,
        )
    finally:
        if norm_llm_cfg["backend"] == "ollama" or runtime_flags["used_local_fallback"]:
            _unload_llm_vram()
        _unload_embedding_vram()


def _assemble_exam_core(
    specs: list[dict] | None = None,
    enable_logging: bool = True,
    progress_callback=None,
    max_backfill_rounds: int = 2,
    use_neuro_symbolic: bool = True,
    point_overrides: dict[str, float] | None = None,
    llm_config: dict | None = None,
    runtime_flags: dict | None = None,
    generation_mode: str = "neuro_symbolic",
    min_interval_sec: float = 4.0,
) -> dict[str, Any]:
    t0 = time.time()
    norm_llm_cfg = normalize_llm_config(llm_config)
    flags = runtime_flags if isinstance(runtime_flags, dict) else {"used_local_fallback": False}
    backend_label = get_llm_backend_label(norm_llm_cfg)
    cloud_requests_count = 0
    sandbox_first_pass_count = 0
    auto_synced_count = 0
    fallback_items_count = 0
    recent_blueprints = _load_recent_blueprints()
    if recent_blueprints:
        print(f"[CROSS-EXAM] Đã nạp {len(recent_blueprints)} blueprint_id gần nhất từ data/recent_blueprints.json để chống lặp xuyên đề.", flush=True)

    exam_specs = _rotate_topic_f_specs(
        specs if specs else DEFAULT_MINI_EXAM_SPECS,
        recent_blueprint_ids=recent_blueprints,
    )
    target_count = len(exam_specs)

    # ==========================================================================
    # PHA 1: TIỀN TRUY XUẤT THEO LÔ (BATCH PRE-RETRIEVAL) & GIẢI PHÓNG VRAM EMBEDDING
    # ==========================================================================
    print(f"=== PHA 1: TIỀN TRUY XUẤT NGỮ CẢNH THEO LÔ ({target_count} Ô MA TRẬN) ===", flush=True)
    t_p1 = time.time()
    base_ev_cache: dict[tuple[str, str, str, str], dict] = {}
    lesson_type_cache: dict[tuple[str, str], dict] = {}
    slot_evidences: list[dict] = []

    for idx, spec in enumerate(exam_specs, 1):
        raw_bh = spec["bai_hoc"]
        loai = spec["loai_cau_hoi"].strip().upper()
        muc_do = spec.get("muc_do", "TH")
        chi_tiet = spec.get("chu_de_chi_tiet", "")
        norm_bh = normalize_lesson_name(raw_bh)
        cache_key = (norm_bh, loai, muc_do, chi_tiet)

        if progress_callback:
            progress_callback(idx, target_count, f"Pha 1 – Tiền truy xuất SGK: {norm_bh}", loai)

        if cache_key not in base_ev_cache:
            pkg = retrieve_evidence_package(
                bai_hoc=norm_bh,
                loai_cau_hoi=loai,
                chu_de_chi_tiet=chi_tiet,
                muc_do=muc_do,
                max_context_tokens=600,
            )
            base_ev_cache[cache_key] = pkg
            lesson_type_cache.setdefault((norm_bh, loai), pkg)

        # Mỗi ô ma trận nhận 1 bản sao kèm Hạt giống dữ liệu (Problem Seed) riêng biệt
        slot_ev = _clone_evidence_with_fresh_seed(base_ev_cache[cache_key], loai)
        slot_ev["muc_do"] = muc_do
        slot_evidences.append(slot_ev)

    phase1_sec = round(time.time() - t_p1, 2)
    print(
        f"   -> Tiền truy xuất xong {len(base_ev_cache)} cụm (bai_hoc, loai, muc_do) cho {target_count} câu trong {phase1_sec}s.",
        flush=True,
    )
    if phase1_sec > 0.5:
        _unload_embedding_vram()

    # ==========================================================================
    # PHA 2: SINH & KIỂM ĐỊNH (BATCH DYNAMIC / SEED MUTATION / NEURO-SYMBOLIC)
    # ==========================================================================
    t_p2 = time.time()
    draft_items: list[dict] = []
    failed_specs_queue: list[dict] = []
    used_sigs_by_lesson: dict[str, list[str]] = {}
    used_sigs_all: list[str] = []
    used_blueprint_ids: set[str] = set()
    used_in_current_exam: set[str] = set()
    used_question_hashes: set[str] = set()
    used_concept_records: list[dict[str, str]] = []

    if generation_mode in ("dynamic_batch", "seed_mutation"):
        recent_concepts = load_recent_concepts()
        mutated_slots = select_mutated_slots(
            exam_specs,
            recent_history=recent_concepts,
            allow_level_escalation=True,
        )
        local_fallback_cfg = normalize_llm_config({"backend": "ollama"})
        switched_to_local_fallback = False

        if generation_mode == "dynamic_batch":
            print(
                f"\n=== PHA 2: SINH ĐỘNG SÁNG TẠO THEO LÔ ({target_count} CÂU - {backend_label}) ===",
                flush=True,
            )
            part_order = ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE")
            grouped_pairs: dict[str, list[tuple[dict, dict]]] = {}
            for mslot, slot_ev in zip(mutated_slots, slot_evidences):
                grouped_pairs.setdefault(mslot["loai_cau_hoi"], []).append((mslot, slot_ev))

            done_so_far = 0
            for ptype in part_order:
                pairs = grouped_pairs.get(ptype) or []
                if not pairs:
                    continue
                p_specs = [p[0] for p in pairs]
                p_evs = [p[1] for p in pairs]
                if progress_callback:
                    progress_callback(
                        min(target_count, done_so_far + 1),
                        target_count,
                        f"Sinh lô {ptype} ({len(p_specs)} câu)",
                        ptype,
                    )

                if not switched_to_local_fallback:
                    try:
                        batch_res = _generate_batch_dynamic(
                            p_specs,
                            norm_llm_cfg,
                            part_evidences=p_evs,
                            min_interval_sec=min_interval_sec,
                        )
                        cloud_requests_count += int(batch_res.get("cloud_requests", 0))
                        sandbox_first_pass_count += int(batch_res.get("sandbox_first_pass", 0))
                        auto_synced_count += int(batch_res.get("auto_synced_count", 0))
                        for rec in batch_res.get("items", []):
                            draft_items.append(rec)
                            bp_id = str(rec.get("blueprint_id", "")).strip()
                            if bp_id:
                                used_blueprint_ids.add(bp_id)
                                used_in_current_exam.add(bp_id)
                            used_question_hashes.add(_get_item_stem_hash(rec))
                            if rec.get("concept_id"):
                                used_concept_records.append({
                                    "concept_id": str(rec.get("concept_id", "")),
                                    "muc_do": str(rec.get("muc_do", "TH")),
                                    "operator_id": str(rec.get("operator_id", "")),
                                    "scenario_tag": str(rec.get("scenario_tag", "")),
                                })
                        # Sửa/thay thế riêng các slot lẻ bị lỗi kiểm chứng ngược trong lô
                        for fslot in batch_res.get("failed_slots", []):
                            sp_f = fslot["spec"]
                            ev_f = fslot["evidence"]
                            rep = generate_seed_mutated_question(
                                sp_f,
                                llm_config=local_fallback_cfg if switched_to_local_fallback else norm_llm_cfg,
                                pre_retrieved_evidence=ev_f,
                                used_blueprint_ids=used_blueprint_ids,
                                recent_blueprint_ids=recent_blueprints,
                                enable_logging=enable_logging,
                            )
                            if rep.get("used_local_fallback"):
                                flags["used_local_fallback"] = True
                            if rep.get("reverse_sandbox_verified"):
                                sandbox_first_pass_count += 1
                            if rep.get("auto_synced"):
                                auto_synced_count += 1
                            draft_items.append(rep)
                            bp_id = str(rep.get("blueprint_id", "")).strip()
                            if bp_id:
                                used_blueprint_ids.add(bp_id)
                                used_in_current_exam.add(bp_id)
                            used_question_hashes.add(_get_item_stem_hash(rep))
                            if rep.get("concept_id"):
                                used_concept_records.append({
                                    "concept_id": str(rep.get("concept_id", "")),
                                    "muc_do": str(rep.get("muc_do", "TH")),
                                    "operator_id": str(rep.get("operator_id", "")),
                                    "scenario_tag": str(rep.get("scenario_tag", "")),
                                })
                            fallback_items_count += 1
                        done_so_far += len(p_specs)
                        continue
                    except (CloudQuotaExhaustedError, RuntimeError) as batch_err:
                        if norm_llm_cfg["backend"] == "cloud" and norm_llm_cfg.get("fallback_local", False):
                            print(
                                f"   ⚠️ Lô {ptype} lỗi Cloud API ({batch_err}) -> giữ nguyên {len(draft_items)} câu đã đạt, "
                                f"chuyển phần {ptype} và các phần còn lại sang Local Ollama (Lai hạt giống).",
                                flush=True,
                            )
                            switched_to_local_fallback = True
                            flags["used_local_fallback"] = True
                        else:
                            raise

                # Fallback phần lỗi + các phần còn lại sang Local Ollama (chế độ Lai hạt giống)
                for sp_fb, ev_fb in zip(p_specs, p_evs):
                    rep = generate_seed_mutated_question(
                        sp_fb,
                        llm_config=local_fallback_cfg,
                        pre_retrieved_evidence=ev_fb,
                        used_blueprint_ids=used_blueprint_ids,
                        recent_blueprint_ids=recent_blueprints,
                        enable_logging=enable_logging,
                    )
                    flags["used_local_fallback"] = True
                    fallback_items_count += 1
                    if rep.get("reverse_sandbox_verified"):
                        sandbox_first_pass_count += 1
                    if rep.get("auto_synced"):
                        auto_synced_count += 1
                    draft_items.append(rep)
                    bp_id = str(rep.get("blueprint_id", "")).strip()
                    if bp_id:
                        used_blueprint_ids.add(bp_id)
                        used_in_current_exam.add(bp_id)
                    used_question_hashes.add(_get_item_stem_hash(rep))
                    if rep.get("concept_id"):
                        used_concept_records.append({
                            "concept_id": str(rep.get("concept_id", "")),
                            "muc_do": str(rep.get("muc_do", "TH")),
                            "operator_id": str(rep.get("operator_id", "")),
                            "scenario_tag": str(rep.get("scenario_tag", "")),
                        })
                done_so_far += len(p_specs)
        else:
            # Chế độ Lai hạt giống (seed_mutation) — cân bằng cho Local Ollama 3B
            print(
                f"\n=== PHA 2: LAI HẠT GIỐNG BIẾN DỊ NÂNG BẬC ({target_count} CÂU - {backend_label}) ===",
                flush=True,
            )
            for idx, (mslot, slot_ev) in enumerate(zip(mutated_slots, slot_evidences), 1):
                if progress_callback:
                    progress_callback(idx, target_count, mslot["bai_hoc"], mslot["loai_cau_hoi"])
                rep = generate_seed_mutated_question(
                    mslot,
                    llm_config=norm_llm_cfg,
                    pre_retrieved_evidence=slot_ev,
                    used_blueprint_ids=used_blueprint_ids,
                    recent_blueprint_ids=recent_blueprints,
                    enable_logging=enable_logging,
                )
                if rep.get("used_local_fallback"):
                    flags["used_local_fallback"] = True
                    fallback_items_count += 1
                if rep.get("reverse_sandbox_verified"):
                    sandbox_first_pass_count += 1
                if rep.get("auto_synced"):
                    auto_synced_count += 1
                draft_items.append(rep)
                bp_id = str(rep.get("blueprint_id", "")).strip()
                if bp_id:
                    used_blueprint_ids.add(bp_id)
                    used_in_current_exam.add(bp_id)
                used_question_hashes.add(_get_item_stem_hash(rep))
                if rep.get("concept_id"):
                    used_concept_records.append({
                        "concept_id": str(rep.get("concept_id", "")),
                        "muc_do": str(rep.get("muc_do", "TH")),
                        "operator_id": str(rep.get("operator_id", "")),
                        "scenario_tag": str(rep.get("scenario_tag", "")),
                    })
    else:
        print(f"\n=== PHA 2: SINH & KIỂM ĐỊNH TUẦN TỰ NEURO-SYMBOLIC ({target_count} CÂU - {backend_label}) ===", flush=True)
        for idx, (spec, slot_ev) in enumerate(zip(exam_specs, slot_evidences), 1):
            bai_hoc = spec["bai_hoc"]
            loai = spec["loai_cau_hoi"].strip().upper()
            muc_do = spec.get("muc_do", "TH")
            chi_tiet = spec.get("chu_de_chi_tiet", "")

            if progress_callback:
                progress_callback(idx, target_count, bai_hoc, loai)

            # Truyền danh sách đoạn mã và blueprint_id đã dùng để bốc thăm không hoàn lại toàn đề
            lesson_key = slot_ev.get("bai_hoc", bai_hoc.split(":")[0].strip())
            prior_avoid = list(dict.fromkeys(used_sigs_by_lesson.get(lesson_key, []) + used_sigs_all[-3:]))

            res = generate_question(
                bai_hoc=bai_hoc,
                loai_cau_hoi=loai,
                chu_de_chi_tiet=chi_tiet,
                muc_do=muc_do,
                enable_logging=enable_logging,
                avoid_snippets=prior_avoid,
                pre_retrieved_evidence=slot_ev,
                used_blueprint_ids=used_blueprint_ids,
                recent_blueprint_ids=recent_blueprints,
                use_neuro_symbolic=use_neuro_symbolic,
                llm_config=norm_llm_cfg,
            )
            if res.get("used_local_fallback"):
                flags["used_local_fallback"] = True
                fallback_items_count += 1
            val_res = res.get("validation_result") or {}
            bp_id = str(res.get("blueprint_id", "")).strip()
            item_record = {
                "bai_hoc": res["bai_hoc"],
                "loai_cau_hoi": res["loai_cau_hoi"],
                "muc_do": res["muc_do"],
                "chi_bao_NLc": res.get("chi_bao_NLc", []),
                "chu_de_chi_tiet": chi_tiet,
                "phan_bo_y_abcd": spec.get("phan_bo_y_abcd"),
                "phan_nhanh": spec.get("phan_nhanh"),
                "yeu_cau_can_dat": spec.get("yeu_cau_can_dat"),
                "blueprint_id": bp_id,
                "question_json": res.get("question_json", {}),
                "validation_result": val_res,
                "rubric_9_criteria": val_res.get("rubric_9_criteria", {}),
                "retry_count": res.get("retry_count", 0),
                "prompt_tokens": res.get("prompt_tokens", 0),
                "latency_sec": res.get("latency_sec", 0.0),
                "log_timestamp": res.get("log_timestamp", ""),
            }
            # CHỈ đưa vào đề dự thảo các câu đạt chuẩn 100% (is_pass == True) và KHÔNG trùng lặp
            stem_hash = _get_item_stem_hash(item_record)
            is_dup_bp = bool(bp_id and bp_id in used_in_current_exam)
            is_dup_stem = bool(stem_hash and stem_hash in used_question_hashes)

            if bool(val_res.get("is_pass", False)) and not is_dup_bp and not is_dup_stem:
                draft_items.append(item_record)
                if bp_id:
                    used_blueprint_ids.add(bp_id)
                    used_in_current_exam.add(bp_id)
                if stem_hash:
                    used_question_hashes.add(stem_hash)
                sig = _extract_compact_code_signature(item_record)
                if sig:
                    used_sigs_by_lesson.setdefault(res["bai_hoc"], []).append(sig)
                    used_sigs_all.append(sig)
            else:
                reason = "trùng blueprint/câu dẫn trong đề" if (is_dup_bp or is_dup_stem) else "chưa đạt is_pass=True"
                print(
                    f"   ↪ [CHẶN LỌT ĐỀ] Câu #{idx} ({res['bai_hoc']} - {loai}) {reason} -> chuyển sang hàng đợi Backfill.",
                    flush=True,
                )
                failed_specs_queue.append(item_record)

    print("\n[EXAM_CRITIC] Đang phản biện toàn đề (chống trùng lặp & lộ đáp án chéo)...", flush=True)
    reviewed = exam_critic(draft_items, point_overrides=point_overrides)
    all_removed_history: list[dict] = list(failed_specs_queue) + list(reviewed.get("removed_items", []))
    backfill_notes: list[str] = []
    if failed_specs_queue:
        backfill_notes.append(
            f"Đã chặn {len(failed_specs_queue)} câu rớt chuẩn (is_pass=False) ở lượt đầu và chuyển sang hàng đợi Backfill."
        )
    backfill_rounds_used = 0
    pending_backfill = list(failed_specs_queue) + list(reviewed.get("removed_items", []))

    # VÒNG LẶP BACKFILL: SINH MỚI SẠCH HOÀN TOÀN CHO CÁC Ô RỚT CHUẨN / TRÙNG LẶP (CHỈ NHẬN is_pass == True)
    for bf_round in range(1, max_backfill_rounds + 1):
        deficit = target_count - reviewed["tong_so_cau"]
        if deficit <= 0 or not pending_backfill:
            break

        backfill_rounds_used = bf_round
        to_regen = pending_backfill[:deficit]
        print(
            f"\n[BACKFILL VÒNG {bf_round}/{max_backfill_rounds}] Cần sinh bù {len(to_regen)} câu sạch "
            f"(hiện đạt {reviewed['tong_so_cau']}/{target_count} câu chuẩn is_pass=True)...",
            flush=True,
        )

        kept_pool = list(reviewed["items"])
        round_still_failed: list[dict] = []

        for regen_idx, dropped in enumerate(to_regen, 1):
            bh = dropped["bai_hoc"]
            loai = dropped["loai_cau_hoi"]
            md = dropped.get("muc_do", "TH")
            base_detail = dropped.get("chu_de_chi_tiet", "")
            drop_reason_str = str(dropped.get("ly_do_loai", ""))
            motif_diversify = (
                " | Đổi sang bài toán thuật toán khác (tìm số lớn nhất, đếm số dương, tính trung bình cộng, kiểm tra chia hết hoặc xử lý xâu kí tự)"
                if "Trùng mô-típ" in drop_reason_str
                else ""
            )
            anti_dup_hint = (
                f"{base_detail} | Đổi hoàn toàn tình huống, tên biến và bộ dữ liệu{motif_diversify} (vòng sinh bù {bf_round}.{regen_idx})"
                if base_detail
                else f"Đổi hoàn toàn tình huống, tên biến và bộ dữ liệu{motif_diversify} (vòng sinh bù {bf_round}.{regen_idx})"
            )

            same_lesson_sigs = [
                _extract_compact_code_signature(x)
                for x in kept_pool
                if x.get("bai_hoc") == bh
            ]
            dropped_sig = _extract_compact_code_signature(dropped)
            avoid_for_bf = [s for s in dict.fromkeys(same_lesson_sigs + ([dropped_sig] if dropped_sig else []) + used_sigs_all[-4:]) if s]

            cached_base = lesson_type_cache.get((bh, loai))
            bf_ev = _clone_evidence_with_fresh_seed(cached_base, loai) if cached_base else None
            if bf_ev is not None:
                bf_ev["muc_do"] = md

            if progress_callback:
                progress_callback(
                    target_count,
                    target_count,
                    f"Sinh bù V{bf_round} ({regen_idx}/{len(to_regen)}): {bh}",
                    loai,
                )

            res = generate_question(
                bai_hoc=bh,
                loai_cau_hoi=loai,
                chu_de_chi_tiet=anti_dup_hint,
                muc_do=md,
                enable_logging=enable_logging,
                avoid_snippets=avoid_for_bf,
                pre_retrieved_evidence=bf_ev,
                used_blueprint_ids=used_blueprint_ids,
                recent_blueprint_ids=recent_blueprints,
                use_neuro_symbolic=use_neuro_symbolic,
                llm_config=local_fallback_cfg if (generation_mode in ("dynamic_batch", "seed_mutation") and flags["used_local_fallback"]) else norm_llm_cfg,
            )
            if res.get("used_local_fallback"):
                flags["used_local_fallback"] = True
            bf_val = res.get("validation_result") or {}
            bp_id = str(res.get("blueprint_id", "")).strip()
            new_rec = {
                "bai_hoc": res["bai_hoc"],
                "loai_cau_hoi": res["loai_cau_hoi"],
                "muc_do": res["muc_do"],
                "chi_bao_NLc": res.get("chi_bao_NLc", []),
                "chu_de_chi_tiet": base_detail,
                "phan_bo_y_abcd": dropped.get("phan_bo_y_abcd"),
                "phan_nhanh": dropped.get("phan_nhanh"),
                "yeu_cau_can_dat": dropped.get("yeu_cau_can_dat"),
                "blueprint_id": bp_id,
                "question_json": res.get("question_json", {}),
                "validation_result": bf_val,
                "rubric_9_criteria": bf_val.get("rubric_9_criteria", {}),
                "retry_count": res.get("retry_count", 0),
                "prompt_tokens": res.get("prompt_tokens", 0),
                "latency_sec": res.get("latency_sec", 0.0),
                "log_timestamp": res.get("log_timestamp", ""),
            }
            bf_stem_hash = _get_item_stem_hash(new_rec)
            bf_is_dup_bp = bool(bp_id and bp_id in used_in_current_exam)
            bf_is_dup_stem = bool(bf_stem_hash and bf_stem_hash in used_question_hashes)

            if bool(bf_val.get("is_pass", False)) and not bf_is_dup_bp and not bf_is_dup_stem:
                kept_pool.append(new_rec)
                if bp_id:
                    used_blueprint_ids.add(bp_id)
                    used_in_current_exam.add(bp_id)
                if bf_stem_hash:
                    used_question_hashes.add(bf_stem_hash)
                new_sig = _extract_compact_code_signature(new_rec)
                if new_sig:
                    used_sigs_by_lesson.setdefault(res["bai_hoc"], []).append(new_sig)
                    used_sigs_all.append(new_sig)
            else:
                bf_reason = "trùng blueprint/câu dẫn" if (bf_is_dup_bp or bf_is_dup_stem) else "vẫn chưa đạt is_pass=True"
                print(
                    f"   ↪ [BACKFILL V{bf_round}] Câu bù ({bh} - {loai}) {bf_reason} -> loại bỏ, không đưa vào đề.",
                    flush=True,
                )
                round_still_failed.append(new_rec)

        reviewed = exam_critic(kept_pool, point_overrides=point_overrides)
        all_removed_history.extend(round_still_failed)
        all_removed_history.extend(reviewed.get("removed_items", []))
        pending_backfill = round_still_failed + list(reviewed.get("removed_items", []))
        backfill_notes.append(
            f"Vòng Backfill #{bf_round}: đã sinh bù {len(to_regen)} câu -> đạt {reviewed['tong_so_cau']}/{target_count} câu chuẩn is_pass=True ({reviewed['tong_diem']}đ)."
        )

    # Bù vét cuối cùng nếu chỉ còn thiếu 1-2 ô sau max_backfill_rounds (vẫn bắt buộc is_pass == True 100%)
    if 0 < (target_count - reviewed["tong_so_cau"]) <= 2 and pending_backfill:
        kept_pool = list(reviewed["items"])
        for extra_idx, dropped in enumerate(pending_backfill[: target_count - reviewed["tong_so_cau"]], 1):
            bh = dropped["bai_hoc"]
            loai = dropped["loai_cau_hoi"]
            md = dropped.get("muc_do", "TH")
            base_detail = dropped.get("chu_de_chi_tiet", "")
            cached_base = lesson_type_cache.get((bh, loai))
            for sub_try in range(1, 3):
                bf_ev = _clone_evidence_with_fresh_seed(cached_base, loai) if cached_base else None
                if bf_ev is not None:
                    bf_ev["muc_do"] = md
                res = generate_question(
                    bai_hoc=bh,
                    loai_cau_hoi=loai,
                    chu_de_chi_tiet=f"{base_detail} | Tạo câu hỏi rõ ràng, ngắn gọn (bù cuối {extra_idx}.{sub_try})".strip(" |"),
                    muc_do=md,
                    enable_logging=enable_logging,
                    avoid_snippets=used_sigs_all[-4:],
                    pre_retrieved_evidence=bf_ev,
                    used_blueprint_ids=used_blueprint_ids,
                    recent_blueprint_ids=recent_blueprints,
                    use_neuro_symbolic=use_neuro_symbolic,
                    llm_config=norm_llm_cfg,
                )
                if res.get("used_local_fallback"):
                    flags["used_local_fallback"] = True
                bf_val = res.get("validation_result") or {}
                if bool(bf_val.get("is_pass", False)):
                    bp_id = str(res.get("blueprint_id", "")).strip()
                    if bp_id:
                        used_blueprint_ids.add(bp_id)
                    new_rec = {
                        "bai_hoc": res["bai_hoc"],
                        "loai_cau_hoi": res["loai_cau_hoi"],
                        "muc_do": res["muc_do"],
                        "chi_bao_NLc": res.get("chi_bao_NLc", []),
                        "chu_de_chi_tiet": base_detail,
                        "phan_bo_y_abcd": dropped.get("phan_bo_y_abcd"),
                        "phan_nhanh": dropped.get("phan_nhanh"),
                        "yeu_cau_can_dat": dropped.get("yeu_cau_can_dat"),
                        "blueprint_id": bp_id,
                        "question_json": res.get("question_json", {}),
                        "validation_result": bf_val,
                        "rubric_9_criteria": bf_val.get("rubric_9_criteria", {}),
                        "retry_count": res.get("retry_count", 0),
                        "prompt_tokens": res.get("prompt_tokens", 0),
                        "latency_sec": res.get("latency_sec", 0.0),
                        "log_timestamp": res.get("log_timestamp", ""),
                    }
                    cand_review = exam_critic(kept_pool + [new_rec], point_overrides=point_overrides)
                    if cand_review["tong_so_cau"] > len(kept_pool):
                        kept_pool = list(cand_review["items"])
                        reviewed = cand_review
                        backfill_notes.append(
                            f"Bù vét ô cuối ({bh} - {loai}): đạt chuẩn is_pass=True -> {reviewed['tong_so_cau']}/{target_count} câu ({reviewed['tong_diem']}đ)."
                        )
                        break

    # TUYỆT ĐỐI KHÔNG khôi phục câu rớt chuẩn (is_pass == False) hoặc câu bị loại do trùng lặp toàn đề
    if reviewed["tong_so_cau"] < target_count:
        passed_removed = [
            it for it in reviewed.get("removed_items", [])
            if bool((it.get("validation_result") or {}).get("is_pass", False))
            and "Trùng" not in str(it.get("ly_do_loai", ""))
            and str(it.get("blueprint_id", "")).strip() not in used_in_current_exam
            and _get_item_stem_hash(it) not in used_question_hashes
        ]
        if passed_removed:
            deficit = target_count - reviewed["tong_so_cau"]
            restored = passed_removed[:deficit]
            reviewed["items"].extend(restored)
            for it in restored:
                b = str(it.get("blueprint_id", "")).strip()
                if b:
                    used_in_current_exam.add(b)
                used_question_hashes.add(_get_item_stem_hash(it))
            reviewed["removed_items"] = [it for it in reviewed.get("removed_items", []) if it not in restored]
            breakdown, tong_diem = _recompute_exam_summary(reviewed["items"], _get_point_map(point_overrides))
            reviewed["bang_diem_chi_tiet"] = breakdown
            reviewed["tong_so_cau"] = len(reviewed["items"])
            reviewed["tong_diem"] = tong_diem
            backfill_notes.append(
                f"Khôi phục {len(restored)} câu đạt chuẩn is_pass=True để tối ưu số lượng ({reviewed['tong_so_cau']}/{target_count} câu, {tong_diem}đ)."
            )
        if reviewed["tong_so_cau"] < target_count:
            backfill_notes.append(
                f"Giữ nguyên kỷ luật chất lượng: từ chối đưa {target_count - reviewed['tong_so_cau']} câu chưa đạt chuẩn (is_pass=False) vào đề thi."
            )

    phase2_sec = round(time.time() - t_p2, 2)
    point_map = _get_point_map(point_overrides)
    if backfill_notes:
        reviewed["critic_notes"] = list(reviewed.get("critic_notes", [])) + backfill_notes
    reviewed["backfill_rounds_used"] = backfill_rounds_used
    reviewed["total_removed_history"] = all_removed_history
    reviewed["target_so_cau"] = target_count
    reviewed["phase1_retrieve_sec"] = phase1_sec
    reviewed["phase2_generate_sec"] = phase2_sec
    reviewed["tong_thoi_gian_sec"] = round(time.time() - t0, 2)
    reviewed["point_overrides"] = dict(point_overrides) if isinstance(point_overrides, dict) else None
    reviewed["generation_mode"] = generation_mode
    reviewed["cloud_requests_count"] = cloud_requests_count
    reviewed["sandbox_first_pass_count"] = min(len(reviewed.get("items", [])), sandbox_first_pass_count)
    reviewed["auto_synced_count"] = auto_synced_count
    reviewed["fallback_items_count"] = fallback_items_count
    reviewed["used_local_fallback"] = bool(flags["used_local_fallback"])
    reviewed["llm_backend_used"] = (
        f"{backend_label} (Fallback Local Ollama: {MODEL_NAME})"
        if flags["used_local_fallback"] and norm_llm_cfg["backend"] == "cloud"
        else backend_label
    )
    reviewed["thang_diem_ap_dung"] = (
        f"Cấu trúc chuẩn 2025-2026 (MCQ {point_map['MCQ']:g}đ | "
        f"Đ/S tối đa {point_map['TRUE_FALSE']:g}đ | "
        f"TLN {point_map['SHORT_ANSWER']:g}đ | Code {point_map['ESSAY_CODE']:g}đ)"
    )

    # Xáo trộn ngẫu nhiên thứ tự các câu hỏi bên trong từng phần (Phần I, II, III, IV),
    # bảo toàn nghiêm ngặt thứ tự Phần chung -> Phần định hướng CS/ICT cho đề QĐ 764
    final_items = reviewed.get("items", [])
    if final_items:
        mcq_list = [x for x in final_items if x.get("loai_cau_hoi") == "MCQ"]
        tf_raw = [x for x in final_items if x.get("loai_cau_hoi") == "TRUE_FALSE"]
        sa_list = [x for x in final_items if x.get("loai_cau_hoi") == "SHORT_ANSWER"]
        ec_list = [x for x in final_items if x.get("loai_cau_hoi") == "ESSAY_CODE"]

        random.shuffle(mcq_list)
        tf_common = [x for x in tf_raw if str(x.get("phan_nhanh") or "").strip() == "PHAN_CHUNG"]
        tf_untagged = [x for x in tf_raw if not str(x.get("phan_nhanh") or "").strip()]
        tf_branch = [
            x
            for x in tf_raw
            if str(x.get("phan_nhanh") or "").strip() not in ("", "PHAN_CHUNG")
        ]
        random.shuffle(tf_common)
        random.shuffle(tf_untagged)
        random.shuffle(tf_branch)
        tf_list = tf_common + tf_untagged + tf_branch
        random.shuffle(sa_list)
        random.shuffle(ec_list)

        shuffled_all = mcq_list + tf_list + sa_list + ec_list
        for new_idx, it in enumerate(shuffled_all, 1):
            it["so_thu_tu"] = new_idx
            it["diem_toi_da"] = point_map.get(it.get("loai_cau_hoi", ""), 0.25)
        reviewed["items"] = shuffled_all

    final_accepted_bp = [
        str(x.get("blueprint_id", "")).strip()
        for x in reviewed.get("items", [])
        if str(x.get("blueprint_id", "")).strip()
    ]
    if final_accepted_bp:
        _save_recent_blueprints(final_accepted_bp)
        print(f"[CROSS-EXAM] Đã lưu {len(final_accepted_bp)} blueprint_id vào data/recent_blueprints.json để chống lặp cho các đề tiếp theo.", flush=True)
    if used_concept_records:
        save_recent_concepts(used_concept_records)
        print(f"[CONCEPT-MUTATOR] Đã lưu {len(used_concept_records)} bản ghi (concept_id, muc_do, operator, scenario) vào data/recent_concepts.json.", flush=True)

    print(
        f"✅ HOÀN TẤT GHÉP ĐỀ: {reviewed['tong_so_cau']}/{target_count} câu đạt | "
        f"Backfill: {backfill_rounds_used} vòng | "
        f"Tổng điểm: {reviewed['tong_diem']}đ | "
        f"Thời gian: {reviewed['tong_thoi_gian_sec']}s (Pha 1: {phase1_sec}s | Pha 2: {phase2_sec}s)",
        flush=True,
    )
    return reviewed


# ==============================================================================
# XUẤT ĐỀ THI WORD (.DOCX) - 100% ĐEN TRẮNG, 2 PHẦN TÁCH TRANG (ĐỀ + ĐÁP ÁN & SGK)
# ==============================================================================

def _set_run_font(run, font_name: str = "Times New Roman", size_pt: float = 12, bold: bool = False, italic: bool = False):
    """Định dạng font chuẩn văn bản in ấn 100% đen trắng (RGBColor(0, 0, 0))."""
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.italic = italic
    run.font.color.rgb = RGBColor(0, 0, 0)


def _add_styled_paragraph(doc: DocxDocument, text: str = "", size_pt: float = 12, bold: bool = False, italic: bool = False, align=None, space_after: float = 4, font_name: str = "Times New Roman"):
    p = doc.add_paragraph()
    if align is not None:
        p.alignment = align
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(space_after)
    if text:
        run = p.add_run(text)
        _set_run_font(run, font_name=font_name, size_pt=size_pt, bold=bold, italic=italic)
    return p


_VIET_PROSE_CUES = (
    "là gì",
    "như thế nào",
    "bao nhiêu",
    "viết chương trình",
    "tính tổng",
    "trong môi trường",
    "sau khi thực hiện",
    "cho biết",
    "hãy chọn",
    "phương án nào",
    "câu lệnh nào",
    "đoạn chương trình",
    "xét các phát biểu",
    "kết quả in ra",
    "giá trị in ra",
)

_PY_START_REGEX = re.compile(
    r"^(?:def\s+|for\s+|while\s+|if\s+|elif\s+|else\s*:|print\s*\(|return\b|pass\b|break\b|continue\b|global\b|import\s+|from\s+|>>>|#)"
)
_PY_PURE_ASSIGN_REGEX = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*|\s*\[\s*[^\]]+\s*\])*\s*(?:=|\+=|-=|\*=|//=|/=|%=)\s*[^=].*$"
)
_PY_PURE_CALL_REGEX = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?\s*\([^)]*\)\s*$"
)


def _is_docx_python_line(line: str, prev_was_code: bool = False) -> bool:
    """
    Phân biệt chuẩn xác Dòng lệnh Python (Consolas 10.5pt) vs Văn bản tiếng Việt (Times New Roman 12pt):
      - CHỈ trả True khi dòng BẮT ĐẦU bằng từ khóa/cú pháp Python (`def `, `for `, `while `, `if `, `elif `,
        `else:`, `print(`, `return `, `>>>`, `#`, khoảng trắng thụt lề), HOẶC là lệnh gán thuần túy
        (`^[a-zA-Z_]\\w*\\s*=`), HOẶC là lời gọi hàm/phương thức thuần túy;
      - Loại trừ mọi câu văn tiếng Việt có dấu / câu hỏi (`là gì`, `như thế nào`, `bao nhiêu`,
        `Viết chương trình`, `Tính tổng`, `Trong môi trường`, kết thúc bằng `?`).
    """
    raw = line.rstrip("\r")
    s = raw.strip()
    if not s:
        return False

    # Dòng bắt đầu bằng comment `#` hoặc prompt `>>>` luôn là code
    if s.startswith(("#", ">>>")):
        return True

    s_low = s.lower()
    # Loại trừ tuyệt đối câu văn / câu hỏi tiếng Việt (trừ trường hợp bắt đầu tường minh bằng print(...))
    if not re.match(r"^print\s*\(", s):
        if s.endswith("?") or any(cue in s_low for cue in _VIET_PROSE_CUES):
            return False

    # 1. Bắt đầu bằng từ khóa / cú pháp Python rõ ràng
    if _PY_START_REGEX.match(s):
        return True

    # 2. Lệnh gán thuần túy (VD: a = 5, ds[0] = 9, tong += k)
    if _PY_PURE_ASSIGN_REGEX.match(s):
        return True

    # 3. Lời gọi hàm / phương thức thuần túy (VD: ds.append(5), tinh_tong(2, 3))
    if _PY_PURE_CALL_REGEX.match(s):
        return True

    # 4. Dòng có thụt lề đầu dòng (4 dấu cách / tab) nằm trong khối mã Python
    if raw.startswith((" ", "\t")):
        # Chỉ nhận là code thụt lề nếu không chứa câu văn tiếng Việt dài có dấu
        if not re.search(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", s_low):
            return True
        if prev_was_code:
            return True

    return False


def _add_code_line_docx(doc: DocxDocument, line: str) -> None:
    """In 1 dòng lệnh Python thành paragraph riêng bằng font Consolas 10.5pt, giữ nguyên thụt lề đầu dòng."""
    expanded = line.replace("\t", "    ").rstrip()
    leading_spaces = len(expanded) - len(expanded.lstrip(" "))
    # Thay khoảng trắng đầu dòng bằng non-breaking space (\u00a0) để Word không bao giờ nén mất thụt lề
    preserved_text = ("\u00a0" * leading_spaces) + expanded.lstrip(" ")

    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.35)
    p.paragraph_format.space_before = Pt(0.5)
    p.paragraph_format.space_after = Pt(1.5)
    run = p.add_run(preserved_text)
    _set_run_font(run, font_name="Consolas", size_pt=10.5)


def _add_code_block_docx(doc: DocxDocument, code_text: str) -> None:
    """Tách khối mã Python theo '\\n' và in từng dòng riêng biệt bằng font Consolas 10.5pt, giữ nguyên thụt lề."""
    cleaned = str(code_text or "").replace("```python", "").replace("```", "").replace("\r\n", "\n")
    # Hỗ trợ chuỗi bị escape '\\n' nếu có
    if "\\n" in cleaned and "\n" not in cleaned:
        cleaned = cleaned.replace("\\n", "\n")
    for line in cleaned.split("\n"):
        if line.strip():
            _add_code_line_docx(doc, line)


def _add_mixed_content_docx(doc: DocxDocument, text: str, prefix_bold: str = "") -> None:
    """
    Xuất nội dung hỗn hợp (văn bản tiếng Việt + đoạn mã Python) ra Word theo từng dòng ('\\n'):
      - Dòng văn bản thường: Times New Roman 12pt.
      - Dòng mã Python (chứa =, if, else:, for, while, def, print(, hoặc thụt lề): Consolas 10.5pt, giữ thụt lề.
    """
    cleaned = str(text or "").replace("```python", "").replace("```", "").replace("\r\n", "\n").strip()
    if "\\n" in cleaned and "\n" not in cleaned:
        cleaned = cleaned.replace("\\n", "\n")

    lines = cleaned.split("\n")
    prefix_used = False
    prev_was_code = False

    for raw_line in lines:
        if not raw_line.strip():
            continue
        is_code = _is_docx_python_line(raw_line, prev_was_code=prev_was_code)
        if is_code:
            if prefix_bold and not prefix_used:
                p_hdr = doc.add_paragraph()
                p_hdr.paragraph_format.space_after = Pt(2)
                _set_run_font(p_hdr.add_run(prefix_bold.strip()), size_pt=12, bold=True)
                prefix_used = True
            _add_code_line_docx(doc, raw_line)
            prev_was_code = True
        else:
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(2.5)
            if prefix_bold and not prefix_used:
                _set_run_font(p.add_run(prefix_bold), size_pt=12, bold=True)
                prefix_used = True
            _set_run_font(p.add_run(raw_line.strip()), size_pt=12)
            prev_was_code = False

    if prefix_bold and not prefix_used:
        p = doc.add_paragraph()
        _set_run_font(p.add_run(prefix_bold.strip()), size_pt=12, bold=True)


def export_exam_to_docx(
    exam_pkg: dict[str, Any],
    output_path: str | None = None,
    ten_truong: str = "TRƯỜNG THPT (CHƯƠNG TRÌNH GDPT 2018)",
    ten_ky_thi: str = "ĐỀ KIỂM TRA CHỦ ĐỀ F",
    thoi_gian: str = "45 phút (không kể thời gian phát đề)",
    include_answers: bool = True,
) -> bytes:
    """
    Xuất đề thi chuẩn định dạng 2025–2026 ra file Word (.docx) 100% trắng đen:
      - PHẦN 1: Đề kiểm tra dành cho học sinh (PHẦN I: MCQ, PHẦN II: Đúng/Sai, PHẦN III: Trả lời ngắn, PHẦN IV: Tự luận Code).
      - PHẦN 2 (khi include_answers=True, sau ngắt trang): Đáp án chuẩn, Biểu điểm chi tiết 2025–2026 & Trích dẫn SGK.
    Trả về bytes (.docx) để tải trực tiếp trên Streamlit, đồng thời ghi ra output_path nếu được truyền.
    """
    doc = DocxDocument()

    # Căn lề trang A4 gọn gàng
    for sec in doc.sections:
        sec.top_margin = Inches(0.75)
        sec.bottom_margin = Inches(0.75)
        sec.left_margin = Inches(0.85)
        sec.right_margin = Inches(0.75)

    items = exam_pkg.get("items", [])
    tong_diem = exam_pkg.get("tong_diem", 0.0)
    bang_diem = exam_pkg.get("bang_diem_chi_tiet", {})

    # ------------------------------------------------------------------
    # PHẦN 1: ĐỀ KIỂM TRA HỌC SINH (CHUẨN FORM 2025–2026)
    # ------------------------------------------------------------------
    hdr_table = doc.add_table(rows=1, cols=2)
    hdr_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    c_left, c_right = hdr_table.rows[0].cells

    p_l1 = c_left.paragraphs[0]
    p_l1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_run_font(p_l1.add_run("SỞ GIÁO DỤC VÀ ĐÀO TẠO\n"), size_pt=11)
    _set_run_font(p_l1.add_run(ten_truong), size_pt=11, bold=True)

    p_r1 = c_right.paragraphs[0]
    p_r1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_run_font(p_r1.add_run(f"{ten_ky_thi}\n"), size_pt=11, bold=True)
    _set_run_font(p_r1.add_run(f"Năm học 2025 – 2026 | Thời gian: {thoi_gian}"), size_pt=10.5, italic=True)

    _add_styled_paragraph(
        doc,
        "Họ và tên học sinh: ........................................................................   Lớp: 10........",
        size_pt=11.5,
        space_after=8,
    )

    mcq_items = [x for x in items if x.get("loai_cau_hoi") == "MCQ"]
    tf_items = [x for x in items if x.get("loai_cau_hoi") == "TRUE_FALSE"]
    sa_items = [x for x in items if x.get("loai_cau_hoi") == "SHORT_ANSWER"]
    ec_items = [x for x in items if x.get("loai_cau_hoi") == "ESSAY_CODE"]

    doc_point_map = _get_point_map(exam_pkg.get("point_overrides"))
    p_mcq = float(bang_diem.get("MCQ", {}).get("diem_moi_cau", doc_point_map["MCQ"]))
    p_tf = float(bang_diem.get("TRUE_FALSE", {}).get("diem_moi_cau", doc_point_map["TRUE_FALSE"]))
    p_sa = float(bang_diem.get("SHORT_ANSWER", {}).get("diem_moi_cau", doc_point_map["SHORT_ANSWER"]))
    p_ec = float(bang_diem.get("ESSAY_CODE", {}).get("diem_moi_cau", doc_point_map["ESSAY_CODE"]))
    tf_scale = round(p_tf / 1.0, 4)

    # PHẦN I: MCQ
    if mcq_items:
        _add_styled_paragraph(
            doc,
            f"PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn ({len(mcq_items)} câu – {p_mcq:g} điểm/câu). "
            "Thí sinh chỉ chọn một phương án đúng nhất.",
            size_pt=12,
            bold=True,
            space_after=6,
        )
        for idx, item in enumerate(mcq_items, 1):
            q = item.get("question_json", {})
            _add_mixed_content_docx(doc, q.get("cau_hoi", ""), prefix_bold=f"Câu {idx}. ")
            for opt in ("A", "B", "C", "D"):
                opt_clean = str(q.get(opt, "")).replace("```python", "").replace("```", "").replace("\r\n", "\n").strip()
                if "\\n" in opt_clean and "\n" not in opt_clean:
                    opt_clean = opt_clean.replace("\\n", "\n")
                if "\n" in opt_clean:
                    p_prefix = doc.add_paragraph()
                    p_prefix.paragraph_format.left_indent = Inches(0.25)
                    p_prefix.paragraph_format.space_before = Pt(0)
                    p_prefix.paragraph_format.space_after = Pt(1.0)
                    _set_run_font(p_prefix.add_run(f"{opt}."), size_pt=11.5, bold=True)
                    prev_code = False
                    for raw_l in opt_clean.split("\n"):
                        if not raw_l.strip():
                            continue
                        if _is_docx_python_line(raw_l, prev_was_code=prev_code):
                            _add_code_line_docx(doc, raw_l)
                            prev_code = True
                        else:
                            pl = doc.add_paragraph()
                            pl.paragraph_format.left_indent = Inches(0.4)
                            pl.paragraph_format.space_before = Pt(0)
                            pl.paragraph_format.space_after = Pt(1.0)
                            _set_run_font(pl.add_run(raw_l.strip()), size_pt=11.5)
                            prev_code = False
                else:
                    po = doc.add_paragraph()
                    po.paragraph_format.left_indent = Inches(0.25)
                    po.paragraph_format.space_before = Pt(0)
                    po.paragraph_format.space_after = Pt(1.5)
                    _set_run_font(po.add_run(f"{opt}. "), size_pt=11.5, bold=True)
                    is_single_code = _is_docx_python_line(opt_clean)
                    _set_run_font(
                        po.add_run(opt_clean),
                        font_name="Consolas" if is_single_code else "Times New Roman",
                        size_pt=10.5 if is_single_code else 11.5,
                    )

    # PHẦN II: ĐÚNG / SAI
    if tf_items:
        _add_styled_paragraph(
            doc,
            f"\nPHẦN II. Câu trắc nghiệm Đúng/Sai ({len(tf_items)} câu – tối đa {p_tf:g} điểm/câu; chấm bậc thang: "
            f"đúng 1 ý {0.1 * tf_scale:g}đ, 2 ý {0.25 * tf_scale:g}đ, 3 ý {0.5 * tf_scale:g}đ, 4 ý {1.0 * tf_scale:g}đ).",
            size_pt=12,
            bold=True,
            space_after=6,
        )
        for idx, item in enumerate(tf_items, 1):
            q = item.get("question_json", {})
            nhanh = str(item.get("phan_nhanh") or "").strip()
            nhanh_prefix = ""
            if nhanh == "PHAN_CHUNG":
                nhanh_prefix = "[Phần chung] "
            elif nhanh == "DINH_HUONG_CS_ICT":
                nhanh_prefix = "[Phần định hướng CS/ICT] "
            _add_mixed_content_docx(doc, q.get("cau_hoi_chung", ""), prefix_bold=f"Câu {idx}. {nhanh_prefix}")
            for letter in ("a", "b", "c", "d"):
                obj = q.get(letter) or {}
                md = obj.get("menh_de", "") if isinstance(obj, dict) else str(obj)
                pm = doc.add_paragraph()
                pm.paragraph_format.left_indent = Inches(0.25)
                pm.paragraph_format.space_after = Pt(1.5)
                _set_run_font(pm.add_run(f"{letter}) "), size_pt=11.5, bold=True)
                _set_run_font(pm.add_run(str(md)), size_pt=11.5)

    # PHẦN III: TRẢ LỜI NGẮN
    if sa_items:
        _add_styled_paragraph(
            doc,
            f"\nPHẦN III. Câu trắc nghiệm Trả lời ngắn ({len(sa_items)} câu – {p_sa:g} điểm/câu).",
            size_pt=12,
            bold=True,
            space_after=6,
        )
        for idx, item in enumerate(sa_items, 1):
            q = item.get("question_json", {})
            _add_mixed_content_docx(doc, q.get("cau_hoi", ""), prefix_bold=f"Câu {idx}. ")
            _add_styled_paragraph(doc, "Đáp án: ........................................", size_pt=11.5, italic=True, space_after=4)

    # PHẦN IV: TỰ LUẬN LẬP TRÌNH PYTHON
    if ec_items:
        _add_styled_paragraph(
            doc,
            f"\nPHẦN IV. Tự luận lập trình Python ({len(ec_items)} câu – {p_ec:g} điểm/câu).",
            size_pt=12,
            bold=True,
            space_after=6,
        )
        for idx, item in enumerate(ec_items, 1):
            q = item.get("question_json", {})
            combined_essay = "\n".join(
                part for part in (str(q.get("tinh_huong", "")).strip(), str(q.get("yeu_cau_hoc_sinh", "")).strip()) if part
            )
            _add_mixed_content_docx(doc, combined_essay, prefix_bold=f"Câu {idx}. ")

    _add_styled_paragraph(doc, "\n--- HẾT ---", size_pt=12, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=4)

    # ------------------------------------------------------------------
    # NGẮT TRANG -> PHẦN 2: ĐÁP ÁN, BIỂU ĐIỂM CHI TIẾT & TRÍCH DẪN SGK
    # ------------------------------------------------------------------
    if include_answers:
        doc.add_page_break()

        _add_styled_paragraph(
            doc,
            "HƯỚNG DẪN CHẤM, BIỂU ĐIỂM CHI TIẾT & BẰNG CHỨNG SGK",
            size_pt=13.5,
            bold=True,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            space_after=4,
        )
        _add_styled_paragraph(
            doc,
            f"Phạm vi: Chủ đề F Tin học 10 (SGK Kết nối tri thức) | Tổng số câu: {len(items)} | Tổng điểm chuẩn 2025–2026: {tong_diem} điểm",
            size_pt=11,
            italic=True,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            space_after=8,
        )

        # Bảng tổng hợp biểu điểm kèm Chỉ báo năng lực (NLc)
        if bang_diem:
            tbl = doc.add_table(rows=1, cols=5)
            tbl.style = "Table Grid"
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            headers = ["Dạng câu hỏi", "Số câu", "Điểm / câu", "Tổng điểm phần", "Chỉ báo năng lực (NLc)"]
            for i, h in enumerate(headers):
                r = tbl.rows[0].cells[i].paragraphs[0].add_run(h)
                _set_run_font(r, size_pt=10.5, bold=True)
            for loai_k, info in bang_diem.items():
                nlc_part = sorted({
                    str(c).strip()
                    for it in items
                    if it.get("loai_cau_hoi") == loai_k
                    for c in (it.get("chi_bao_NLc") or [])
                    if str(c).strip()
                })
                row_cells = tbl.add_row().cells
                vals = [
                    loai_k,
                    str(info["so_cau"]),
                    f"{info['diem_moi_cau']}đ",
                    f"{info['tong_diem_phan']}đ",
                    ", ".join(nlc_part) if nlc_part else "CC4",
                ]
                for i, v in enumerate(vals):
                    _set_run_font(row_cells[i].paragraphs[0].add_run(v), size_pt=10.5)
            _add_styled_paragraph(doc, "", space_after=4)

        # Bảng ma trận đặc tả chi tiết Yêu cầu cần đạt (YCCĐ), phân rã a/b/c/d, Chỉ báo năng lực (NLc) & Rubric 9 tiêu chí
        if items:
            _add_styled_paragraph(
                doc,
                "BẢNG MA TRẬN ĐẶC TẢ CÂU HỎI, YÊU CẦU CẦN ĐẠT (YCCĐ) & CHỈ BÁO NĂNG LỰC (NLc)",
                size_pt=11,
                bold=True,
                space_after=3,
            )
            spec_tbl = doc.add_table(rows=1, cols=7)
            spec_tbl.style = "Table Grid"
            spec_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            spec_headers = [
                "Câu",
                "Bài học",
                "Dạng",
                "Mức độ (chi tiết a/b/c/d)",
                "Yêu cầu cần đạt (YCCĐ)",
                "Chỉ báo NLc",
                "Rubric 9TC",
            ]
            for i, h in enumerate(spec_headers):
                _set_run_font(spec_tbl.rows[0].cells[i].paragraphs[0].add_run(h), size_pt=9.5, bold=True)
            for stt_i, it in enumerate(items, 1):
                rc = spec_tbl.add_row().cells
                bh_raw = str(it.get("bai_hoc", "")).strip()
                bh_short = bh_raw.split(":")[0].strip()
                loai_it = str(it.get("loai_cau_hoi", "")).strip()
                md_base = str(it.get("muc_do", "TH")).strip().upper()
                if loai_it == "TRUE_FALSE":
                    q_tf = it.get("question_json") or {}
                    abcd_map = it.get("phan_bo_y_abcd")
                    if not isinstance(abcd_map, dict):
                        default_abcd = (
                            {"a": "NB", "b": "NB", "c": "TH", "d": "VD"}
                            if md_base != "VD"
                            else {"a": "NB", "b": "TH", "c": "TH", "d": "VD"}
                        )
                        abcd_map = {
                            k: str((q_tf.get(k) or {}).get("muc_do") or default_abcd[k]).upper()
                            if isinstance(q_tf.get(k), dict)
                            else default_abcd[k]
                            for k in ("a", "b", "c", "d")
                        }
                    abcd_str = ", ".join(f"{k}:{abcd_map.get(k, 'TH')}" for k in ("a", "b", "c", "d"))
                    md_display = f"{md_base} ({abcd_str})"
                else:
                    md_display = md_base

                yccd_txt = str(
                    it.get("yeu_cau_can_dat")
                    or _LESSON_YCCD_MAP.get(bh_short, "Vận dụng kiến thức lập trình Python Chủ đề F giải quyết bài toán.")
                )
                nlc_str = ", ".join(it.get("chi_bao_NLc") or []) or "CC4"
                r9 = it.get("rubric_9_criteria") or (it.get("validation_result") or {}).get("rubric_9_criteria") or {}
                r9_txt = f"{r9.get('so_tieu_chi_dat', 9)}/9" if r9 else "9/9"
                vals = [
                    str(it.get("so_thu_tu", stt_i)),
                    bh_short or bh_raw,
                    loai_it,
                    md_display,
                    yccd_txt,
                    nlc_str,
                    r9_txt,
                ]
                for i, v in enumerate(vals):
                    _set_run_font(rc[i].paragraphs[0].add_run(v), size_pt=9.5)
            _add_styled_paragraph(doc, "", space_after=4)

        # Chi tiết đáp án từng phần
        def _add_answer_header(title: str):
            _add_styled_paragraph(doc, title, size_pt=12, bold=True, space_after=4)

        def _fmt_nlc(it: dict) -> str:
            codes = it.get("chi_bao_NLc") or []
            return f" – NLc: {', '.join(codes)}" if codes else ""

        if mcq_items:
            _add_answer_header(f"I. ĐÁP ÁN PHẦN I – TRẮC NGHIỆM NHIỀU LỰA CHỌN ({p_mcq:g}đ/câu)")
            for idx, item in enumerate(mcq_items, 1):
                q = item.get("question_json", {})
                ans = str(q.get("dap_an", "A")).strip().upper()
                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(2)
                _set_run_font(p.add_run(f"Câu {idx} ({item.get('bai_hoc', '')} – {item.get('muc_do', '')}{_fmt_nlc(item)}): Đáp án {ans} ({p_mcq:g}đ). "), size_pt=11.5, bold=True)
                _set_run_font(p.add_run(f"Giải thích: {q.get('giai_thich', '')}"), size_pt=11.5)
                _add_styled_paragraph(doc, f"   Bằng chứng SGK: \"{q.get('trich_dan_sgk', '')}\"", size_pt=10.5, italic=True, space_after=4)

        if tf_items:
            _add_answer_header(
                f"II. ĐÁP ÁN PHẦN II – TRẮC NGHIỆM ĐÚNG/SAI (Bậc thang: 1ý {0.1 * tf_scale:g}đ | 2ý {0.25 * tf_scale:g}đ | 3ý {0.5 * tf_scale:g}đ | 4ý {1.0 * tf_scale:g}đ)"
            )
            for idx, item in enumerate(tf_items, 1):
                q = item.get("question_json", {})
                _add_styled_paragraph(doc, f"Câu {idx} ({item.get('bai_hoc', '')} – {item.get('muc_do', '')}{_fmt_nlc(item)}):", size_pt=11.5, bold=True, space_after=2)
                for letter in ("a", "b", "c", "d"):
                    obj = q.get(letter) or {}
                    da = obj.get("dap_an", "") if isinstance(obj, dict) else ""
                    gt = obj.get("giai_thich", "") if isinstance(obj, dict) else ""
                    pm = doc.add_paragraph()
                    pm.paragraph_format.left_indent = Inches(0.25)
                    pm.paragraph_format.space_after = Pt(1.5)
                    _set_run_font(pm.add_run(f"{letter}) {da}: "), size_pt=11, bold=True)
                    _set_run_font(pm.add_run(str(gt)), size_pt=11)
                _add_styled_paragraph(doc, f"   Bằng chứng SGK: \"{q.get('trich_dan_sgk', '')}\"", size_pt=10.5, italic=True, space_after=4)

        if sa_items:
            _add_answer_header(f"III. ĐÁP ÁN PHẦN III – TRẢ LỜI NGẮN ({p_sa:g}đ/câu)")
            for idx, item in enumerate(sa_items, 1):
                q = item.get("question_json", {})
                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(2)
                _set_run_font(p.add_run(f"Câu {idx} ({item.get('bai_hoc', '')} – {item.get('muc_do', '')}{_fmt_nlc(item)}): Đáp án = {q.get('dap_an_ngan', '')} ({p_sa:g}đ). "), size_pt=11.5, bold=True)
                _set_run_font(p.add_run(f"Giải thích: {q.get('giai_thich', '')}"), size_pt=11.5)
                _add_styled_paragraph(doc, f"   Bằng chứng SGK: \"{q.get('trich_dan_sgk', '')}\"", size_pt=10.5, italic=True, space_after=4)

        if ec_items:
            _add_answer_header(f"IV. ĐÁP ÁN & RUBRIC PHẦN IV – TỰ LUẬN LẬP TRÌNH PYTHON ({p_ec:g}đ/câu)")
            for idx, item in enumerate(ec_items, 1):
                q = item.get("question_json", {})
                _add_styled_paragraph(doc, f"Câu {idx} ({item.get('bai_hoc', '')} – {item.get('muc_do', '')}{_fmt_nlc(item)}) – Mã Python mẫu:", size_pt=11.5, bold=True, space_after=2)
                raw_mau = q.get("dap_an_mau", "")
                if isinstance(raw_mau, list):
                    raw_mau = "\n".join(str(x) for x in raw_mau)
                code_mau = str(raw_mau).replace("```python", "").replace("```", "").strip()
                if code_mau:
                    _add_code_block_docx(doc, code_mau)
                for tc in q.get("tieu_chi_cham_diem", []):
                    _add_styled_paragraph(doc, f"   - {tc}", size_pt=11, space_after=1.5)
                _add_styled_paragraph(doc, f"   Bằng chứng SGK: \"{q.get('trich_dan_sgk', '')}\"", size_pt=10.5, italic=True, space_after=4)

    buf = io.BytesIO()
    doc.save(buf)
    docx_bytes = buf.getvalue()

    if output_path:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        with open(output_path, "wb") as f:
            f.write(docx_bytes)

    return docx_bytes


if __name__ == "__main__":
    # Kiểm thử thực tế 2 Pha (Tiền truy xuất + Giải phóng VRAM -> Sinh tuần tự 4 câu đủ 4 dạng)
    sample_4_specs = [
        {"bai_hoc": "Bài 19", "loai_cau_hoi": "MCQ", "muc_do": "TH"},
        {"bai_hoc": "Bài 20", "loai_cau_hoi": "TRUE_FALSE", "muc_do": "TH"},
        {"bai_hoc": "Bài 21", "loai_cau_hoi": "SHORT_ANSWER", "muc_do": "TH"},
        {"bai_hoc": "Bài 22", "loai_cau_hoi": "ESSAY_CODE", "muc_do": "VD"},
    ]
    report = assemble_exam(specs=sample_4_specs, enable_logging=False)
    summary = {
        "tong_so_cau": report["tong_so_cau"],
        "target_so_cau": report["target_so_cau"],
        "tong_diem": report["tong_diem"],
        "phase1_retrieve_sec": report.get("phase1_retrieve_sec", 0.0),
        "phase2_generate_sec": report.get("phase2_generate_sec", 0.0),
        "tong_thoi_gian_sec": report["tong_thoi_gian_sec"],
        "tb_giay_moi_cau": round(report["tong_thoi_gian_sec"] / max(report["tong_so_cau"], 1), 2),
        "backfill_rounds_used": report.get("backfill_rounds_used", 0),
        "chi_tiet_tung_cau": [
            {
                "stt": it.get("so_thu_tu"),
                "bai_hoc": it.get("bai_hoc"),
                "loai": it.get("loai_cau_hoi"),
                "xep_loai": (it.get("validation_result") or {}).get("xep_loai"),
                "diem_fuzzy": (it.get("validation_result") or {}).get("diem_chat_luong"),
                "sandbox": (it.get("validation_result") or {}).get("sandbox_verified"),
                "retries": it.get("retry_count"),
                "latency_sec": it.get("latency_sec"),
            }
            for it in report.get("items", [])
        ],
        "critic_notes": report["critic_notes"],
    }
    print("\n=== TỔNG KẾT KIỂM THỬ 4 CÂU ĐỦ 4 DẠNG ===", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)

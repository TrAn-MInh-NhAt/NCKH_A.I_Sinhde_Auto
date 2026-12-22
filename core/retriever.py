import os
import re
import json
import random
import sqlite3
import threading
import contextlib
import contextvars
import urllib.request
from typing import Any

os.environ["ANONYMIZED_TELEMETRY"] = "False"

try:
    from langchain_community.embeddings import OllamaEmbeddings
    from langchain_community.vectorstores import Chroma
    _HAS_LANGCHAIN_CHROMA = True
except ImportError:
    OllamaEmbeddings = None  # type: ignore[assignment]
    Chroma = Any  # type: ignore[assignment,misc]
    _HAS_LANGCHAIN_CHROMA = False

# Định vị thư mục chuẩn của dự án (tương đối theo vị trí repo)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_DIR = os.path.join(DATA_DIR, "chroma_db_v2")
CHROMA_SQLITE_PATH = os.path.join(DB_DIR, "chroma.sqlite3")
GLOSSARY_PATH = os.path.join(DATA_DIR, "grounded_glossary.json")
TEMPLATES_PATH = os.path.join(DATA_DIR, "exam_templates.json")
MATRIX_PATH = os.path.join(DATA_DIR, "ma_tran_de.json")

try:
    from student_module.inference.vram_lock import VRAMCoordinator as _VRAMCoordinator

    _SHARED_VRAM_COORDINATOR: Any = _VRAMCoordinator(
        lock_file_path=os.path.join(DATA_DIR, ".gpu_vram.lock"),
        acquire_timeout_sec=120.0,
    )
except ImportError:
    _SHARED_VRAM_COORDINATOR = None

_VRAM_DEPTH: contextvars.ContextVar[int] = contextvars.ContextVar(
    "reentrant_vram_depth", default=0
)
_SQLITE_LOCK = threading.RLock()


def get_shared_vram_coordinator() -> Any:
    """Trả về instance VRAMCoordinator FIFO duy nhất của tiến trình để chia sẻ giữa app_ui, generator và retriever."""
    return _SHARED_VRAM_COORDINATOR


@contextlib.contextmanager
def reentrant_vram_guard(timeout_sec: float | None = None):
    """
    Khóa VRAM FIFO liên tiến trình có đếm độ sâu re-entrant theo contextvars.
    Ngăn chặn triệt để deadlock trên Windows msvcrt.locking cả khi gọi lồng trên cùng
    luồng lẫn khi LangGraph chạy node trên worker thread kế thừa ContextVar từ luồng cha.
    """
    depth = _VRAM_DEPTH.get()
    if depth > 0 or _SHARED_VRAM_COORDINATOR is None:
        token = _VRAM_DEPTH.set(depth + 1)
        try:
            yield 0.0
        finally:
            _VRAM_DEPTH.reset(token)
        return
    token = _VRAM_DEPTH.set(1)
    try:
        with _SHARED_VRAM_COORDINATOR.acquire(timeout_sec=timeout_sec) as wait_ms:
            yield wait_ms
    finally:
        _VRAM_DEPTH.reset(token)


VALID_LESSONS = {f"Bài {i}" for i in range(16, 33)}
VALID_TYPES = {"MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE"}


class InsufficientEvidenceError(ValueError):
    """Ngoại lệ từ chối sinh câu hỏi khi truy vấn ngoài phạm vi Chủ đề F hoặc bằng chứng SGK không đủ (Mau 2 §5.2.2)."""


_RETRIEVAL_TELEMETRY: dict[str, int] = {
    "total_calls": 0,
    "rewrites_triggered": 0,
    "refusals_triggered": 0,
}

_OUT_OF_SCOPE_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\bclass\s+[A-Za-z_]\w*|lập\s+trình\s+hướng\s+đối\s+tượng|\boop\b|kế\s+thừa|đa\s+hình", "Lập trình hướng đối tượng (OOP/class) ngoài phạm vi Chủ đề F lớp 10"),
    (r"\bpandas\b|\bnumpy\b|\btensorflow\b|\bpytorch\b|\bdjango\b|\bflask\b|\bfastapi\b|\bmatplotlib\b|\bseaborn\b|\btkinter\b|\bpyqt\b|\bpygame\b|\bopencv\b", "Thư viện ngoài chương trình phổ thông lớp 10"),
    (r"cơ\s+sở\s+dữ\s+liệu\s+sql|\bselect\s+\*\s+from\b|\bjoin\s+table\b", "Cơ sở dữ liệu SQL thuộc chương trình lớp 11"),
    (r"quy\s+hoạch\s+động|\bdijkstra\b|cây\s+nhị\s+phân\s+tìm\s+kiếm|đồ\s+thị\s+có\s+trọng\s+số", "Thuật toán nâng cao ngoài Chủ đề F Tin học 10"),
    (r"\basync\s+def\b|\bawait\b|\bmetaclass\b|\bdecorator\b", "Cú pháp bất đồng bộ/nâng cao ngoài SGK Tin học 10"),
)

_VI_RETRIEVAL_STOPWORDS: frozenset[str] = frozenset({
    "bài", "bai", "python", "trong", "của", "các", "với", "cho", "một", "những",
    "khi", "để", "từ", "vào", "mới", "cuối", "nhiều", "không", "được", "bằng",
    "bên", "ngoài", "giữa", "theo", "rồi", "thành", "sao", "như", "thế", "nào",
    "làm", "cách", "dùng", "viết", "lưu", "tạo", "cần", "phải", "hay", "hoặc",
    "trên", "dưới", "sau", "trước", "này", "đó", "lại", "sang", "qua", "từng",
})

_VI_2CHAR_FILLERS: frozenset[str] = frozenset({
    "là", "và", "có", "để", "từ", "ra", "về", "sẽ", "đã", "bị", "do", "vì", "mà", "ở", "ta", "em",
})

# Cầu nối từ đồng nghĩa diễn đạt đời thường -> thuật ngữ chuẩn SGK Tin học 10 KNTT cho vòng lặp Agentic Query-Rewrite (B3.6)
_COLLOQUIAL_SGK_EXPANSIONS: tuple[tuple[str, str], ...] = (
    (
        r"ép\s+(?:chuỗi|kiểu)|gõ\s+từ\s+bàn\s+phím",
        "lệnh input() nhập từ bàn phím trả về xâu kí tự chuyển đổi sang số nguyên int() TypeError",
    ),
    (
        r"(?:cận\s+cuối|mốc\s+chặn|chặn\s+trên).*lùi|lùi\s+(?:một|1)\s+(?:đơn\s+vị|bước)",
        "lệnh range(start, stop) trả lại vùng giá trị các số nguyên liên tiếp từ start đến stop - 1",
    ),
    (
        r"nối\s+đuôi|(?:đẩy|thêm|ghép).*(?:cuối\s+mảng|ngoặc\s+vuông)|mảng\s+ngoặc\s+vuông",
        "phương thức append() bổ sung thêm phần tử mới vào cuối danh sách list",
    ),
    (
        r"hộp\s+nhớ\s+bên\s+ngoài|thay\s+đổi\s+xuyên\s+suốt.*chương\s+trình\s+con",
        "biến toàn cục phạm vi của biến khai báo lại bên ngoài hàm với từ khoá global",
    ),
    (
        r"cắt\s+nhỏ.*(?:khoảng\s+trắng|dấu\s+cách)|ghép\s+dính\s+lại",
        "lệnh split() tách một xâu thành danh sách các từ dấu cách lệnh join() nối danh sách thành xâu",
    ),
    (
        r"(?:chốt\s+chặn|tạm\s+ngưng\s+giữa\s+chừng).*soi|soi\s+giá\s+trị\s+thay\s+đổi",
        "sử dụng công cụ break point điểm dừng lệnh print() in các thông số biến trung gian gỡ lỗi",
    ),
)

_CORPUS_TECH_VOCAB_CACHE: set[str] | None = None

_LESSON_CANONICAL_KEYWORDS: dict[str, str] = {
    "Bài 16": "ngôn ngữ lập trình bậc cao python thông dịch biên dịch print",
    "Bài 17": "biến lệnh gán phép toán số học biểu thức từ khóa đặt tên biến",
    "Bài 18": "lệnh vào ra đơn giản input print chuyển kiểu int float str",
    "Bài 19": "câu lệnh rẽ nhánh if else biểu thức lôgic điều kiện so sánh",
    "Bài 20": "câu lệnh lặp for vùng giá trị range số lần biết trước",
    "Bài 21": "câu lệnh lặp while điều kiện lặp vòng lặp vô hạn",
    "Bài 22": "kiểu dữ liệu danh sách list chỉ số truy cập phần tử append",
    "Bài 23": "một số lệnh làm việc với dữ liệu danh sách in len insert remove clear",
    "Bài 24": "xâu kí tự str độ dài xâu len chỉ số xâu in",
    "Bài 25": "một số lệnh làm việc với xâu kí tự find split join",
    "Bài 26": "hàm trong python chương trình con def lời gọi hàm",
    "Bài 27": "tham số của hàm đối số giá trị trả về return",
    "Bài 28": "phạm vi của biến biến cục bộ biến toàn cục global",
    "Bài 29": "nhận biết lỗi chương trình syntaxerror runtimeerror lỗi lôgic ngoại lệ",
    "Bài 30": "kiểm thử và gỡ lỗi chương trình bộ test truy vết biến",
    "Bài 31": "thực hành viết chương trình đơn giản bài toán tổng hợp",
    "Bài 32": "ôn tập lập trình python biến rẽ nhánh lặp danh sách xâu hàm",
}


def get_retrieval_telemetry() -> dict[str, int]:
    """Trả về thống kê số lượt gọi, số lượt Agentic Query-Rewrite và số lượt từ chối Insufficient-Evidence."""
    return dict(_RETRIEVAL_TELEMETRY)


def _clean_sgk_glyph_artifacts(text: str) -> str:
    """Lọc sạch nhiễu mã hóa Glyph-ID sơ đồ khối / bảng toán tử SGK tr.102 ('6DL' -> 'Sai', 'BÀI19' -> 'BÀI 19')."""
    if not text:
        return ""
    cleaned = re.sub(r"\b6DL\b", "Sai", str(text))
    cleaned = re.sub(r"\bBÀI(\d{1,2})\b", r"BÀI \1", cleaned)
    cleaned = re.sub(
        r"nhỏ hơn\s*!\s*lớn hơn(?:[^.\n]{0,65}khác nhau)?",
        "< (nhỏ hơn), > (lớn hơn), == (bằng nhau), <= (nhỏ hơn hoặc bằng), >= (lớn hơn hoặc bằng), != (khác nhau)",
        cleaned,
    )
    return cleaned

# Singleton cache (chạy tuần tự, tránh khởi tạo lại kết nối embedding/DB)
_VECTOR_DB: Any = None
_GLOSSARY_CACHE: list[dict] | None = None
_TEMPLATES_CACHE: dict | None = None
_MATRIX_CACHE: dict | None = None
_SGK_CHUNK_CACHE: dict[tuple[str, str, int], list[dict]] = {}


def _get_vector_db() -> Any:
    global _VECTOR_DB
    if not _HAS_LANGCHAIN_CHROMA:
        return None
    if _VECTOR_DB is None:
        ollama_host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").strip() or "http://localhost:11434"
        with reentrant_vram_guard():
            embeddings = OllamaEmbeddings(model="nomic-embed-text", base_url=ollama_host)
            _VECTOR_DB = Chroma(persist_directory=DB_DIR, embedding_function=embeddings)
    return _VECTOR_DB


def _query_chroma_sqlite_readonly(
    nguon: str,
    bai_hoc: str,
    query_text: str = "",
    dang_cau_hoi: str = "",
    limit: int = 3,
) -> list[dict]:
    """
    Truy vấn trực tiếp chỉ-đọc (?mode=ro) trên data/chroma_db_v2/chroma.sqlite3 (0-VRAM).
    Đảm bảo hệ thống hoạt động ổn định 100% kể cả khi chưa bật Ollama embedding hoặc trên môi trường Python gọn nhẹ.
    """
    if not os.path.isfile(CHROMA_SQLITE_PATH):
        return []
    url_path = urllib.request.pathname2url(os.path.abspath(CHROMA_SQLITE_PATH))
    uri = f"file:{url_path}?mode=ro"
    sql = """
        SELECT
            e.id AS internal_id,
            MAX(CASE WHEN m.key = 'bai_hoc' THEN m.string_value END) AS bai_hoc,
            MAX(
                CASE
                    WHEN m.key = 'trang' THEN
                        CASE
                            WHEN m.int_value IS NOT NULL AND m.int_value > 0 THEN m.int_value
                            WHEN m.string_value GLOB '[1-9][0-9]*' AND length(m.string_value) > 0
                                THEN CAST(m.string_value AS INTEGER)
                            ELSE ''
                        END
                END
            ) AS trang,
            MAX(CASE WHEN m.key = 'dang_cau_hoi' THEN m.string_value END) AS dang_cau_hoi,
            MAX(CASE WHEN m.key = 'chroma:document' THEN m.string_value END) AS content
        FROM embeddings e
        JOIN segments seg ON e.segment_id = seg.id
        JOIN collections col ON seg.collection = col.id
        JOIN embedding_metadata m ON e.id = m.id
        WHERE col.name = 'langchain'
          AND e.id IN (
              SELECT m1.id
              FROM embedding_metadata m1
              JOIN embedding_metadata m2 ON m1.id = m2.id
              WHERE m1.key = 'nguon' AND m1.string_value = ?
                AND m2.key = 'bai_hoc' AND m2.string_value = ?
          )
        GROUP BY e.id
        ORDER BY COALESCE(NULLIF(trang, ''), 9999) ASC, e.id ASC
    """
    rows_out: list[dict] = []
    with _SQLITE_LOCK:
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            try:
                cur = conn.execute(sql, (nguon, bai_hoc))
                for _eid, bh, trang, d_loai, doc_txt in cur.fetchall():
                    txt = str(doc_txt or "").strip()
                    if not txt:
                        continue
                    if dang_cau_hoi and str(d_loai or "").strip().upper() != dang_cau_hoi.upper():
                        continue
                    rows_out.append(
                        {
                            "bai_hoc": bh or bai_hoc,
                            "trang": trang if trang is not None else "",
                            "content": txt,
                        }
                    )
            finally:
                conn.close()
        except sqlite3.Error:
            return []

    if query_text.strip() and len(rows_out) > limit:
        q_toks = {
            t.lower()
            for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", query_text)
            if t.lower() not in _VI_2CHAR_FILLERS
        }
        if q_toks:
            def _lexical_chunk_score(item: dict) -> float:
                low_doc = item["content"].lower()
                doc_toks = {t.lower() for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", low_doc)}
                score = 0.0
                for tok in q_toks:
                    if tok in doc_toks:
                        score += 1.0 if tok not in _VI_RETRIEVAL_STOPWORDS else 0.35
                    elif len(tok) >= 4 and tok in low_doc:
                        score += 0.5
                return score

            rows_out.sort(key=_lexical_chunk_score, reverse=True)
    return rows_out[: max(1, limit)]


def _load_json_cached(path: str) -> Any:
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_glossary() -> list[dict]:
    global _GLOSSARY_CACHE
    if _GLOSSARY_CACHE is None:
        data = _load_json_cached(GLOSSARY_PATH)
        _GLOSSARY_CACHE = data if isinstance(data, list) else []
    return _GLOSSARY_CACHE


def get_exam_templates() -> dict:
    global _TEMPLATES_CACHE
    if _TEMPLATES_CACHE is None:
        data = _load_json_cached(TEMPLATES_PATH)
        _TEMPLATES_CACHE = data if isinstance(data, dict) else {}
    return _TEMPLATES_CACHE


def get_exam_matrix() -> dict:
    global _MATRIX_CACHE
    if _MATRIX_CACHE is None:
        data = _load_json_cached(MATRIX_PATH)
        _MATRIX_CACHE = data if isinstance(data, dict) else {}
    return _MATRIX_CACHE


def normalize_lesson_name(bai_hoc: str) -> str:
    """Chuẩn hóa tên bài học về dạng khóa cứng 'Bài 16' .. 'Bài 32' (Chủ đề F)."""
    m = re.search(r"(?:bài|bai)\s*(\d{1,2})", bai_hoc.strip(), re.IGNORECASE)
    if not m:
        m = re.search(r"\b(1[6-9]|2\d|3[0-2])\b", bai_hoc.strip())
    if not m:
        raise InsufficientEvidenceError(
            f"INSUFFICIENT_EVIDENCE: Bài học '{bai_hoc}' không hợp lệ. Hệ thống khóa chặt phạm vi Chủ đề F (Bài 16 - Bài 32)."
        )
    lesson = f"Bài {int(m.group(1))}"
    if lesson not in VALID_LESSONS:
        raise InsufficientEvidenceError(
            f"INSUFFICIENT_EVIDENCE: '{lesson}' nằm ngoài phạm vi Chủ đề F Tin học 10 (chỉ cho phép Bài 16 - Bài 32)."
        )
    return lesson


def estimate_tokens(text: str) -> int:
    """Ước lượng bảo thủ số token cho văn bản tiếng Việt + mã Python (~3.2 ký tự/token)."""
    if not text:
        return 0
    return max(1, int(len(text) / 3.2))


def _truncate_text(text: str, max_chars: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def _select_glossary_terms(lesson: str, query: str, max_terms: int = 3) -> list[dict]:
    """Lấy thuật ngữ chuẩn SGK ưu tiên đúng bài học, bổ sung theo từ khóa nếu cần."""
    glossary = get_glossary()
    exact = [item for item in glossary if item.get("bai_hoc") == lesson]
    if exact:
        return exact[:max_terms]

    q_lower = query.lower()
    matched = [
        item for item in glossary
        if item.get("thuat_ngu", "").lower() in q_lower
        or any(w in item.get("dinh_nghia_sgk", "").lower() for w in q_lower.split() if len(w) > 3)
    ]
    return matched[:max_terms]


def _select_single_template(loai_cau_hoi: str) -> dict:
    """Lấy đúng 1 mẫu khuôn đề tương ứng từ data/exam_templates.json để tối ưu token."""
    templates_data = get_exam_templates()
    templates_by_type = templates_data.get("templates", templates_data)
    items = templates_by_type.get(loai_cau_hoi, [])
    if isinstance(items, list) and items:
        return items[0]
    if isinstance(items, dict):
        return items
    # Fallback khuôn tối giản nếu chưa chạy drive_form_sync
    defaults = {
        "MCQ": {
            "ten_mau": "MCQ chuẩn 4 phương án (0.25đ)",
            "cau_dan_mau": "Cho đoạn chương trình Python sau / Trong Python, ... phương án nào sau đây đúng?",
            "quy_tac": "4 phương án A, B, C, D độc lập, độ dài tương đương, duy nhất 1 đáp án đúng.",
        },
        "TRUE_FALSE": {
            "ten_mau": "Đúng/Sai 4 ý a, b, c, d (chấm bậc thang 0.1-0.25-0.5-1.0đ)",
            "cau_dan_mau": "Cho chương trình Python sau: ... Sau khi tìm hiểu chương trình, có các phát biểu sau:",
            "quy_tac": "4 mệnh đề a, b, c, d độc lập, có đủ cả Đúng và Sai.",
        },
        "SHORT_ANSWER": {
            "ten_mau": "Trả lời ngắn (0.5đ)",
            "cau_dan_mau": "Cho đoạn chương trình Python sau: ... Kết quả in ra màn hình là bao nhiêu?",
            "quy_tac": "Đáp án là 1 giá trị số hoặc xâu ngắn duy nhất.",
        },
        "ESSAY_CODE": {
            "ten_mau": "Tự luận lập trình Python",
            "cau_dan_mau": "Viết chương trình Python giải bài toán với dữ liệu đầu vào cụ thể.",
            "quy_tac": "Đưa dữ liệu mẫu cụ thể, mã Python chạy được trong Sandbox, kèm tiêu chí chấm.",
        },
    }
    return defaults.get(loai_cau_hoi, defaults["MCQ"])


def _get_nlc_and_scoring(lesson: str, loai_cau_hoi: str) -> tuple[list[dict], dict]:
    """Tra bảng ánh xạ chỉ báo năng lực NLc (đủ 4–5 chỉ báo, không cắt [:3]) và thang điểm từ data/ma_tran_de.json."""
    matrix = get_exam_matrix()
    chi_bao_map = matrix.get("chi_bao_nang_luc_NLc", {}).get("chi_bao", {})
    norm_lesson = normalize_lesson_name(lesson)
    norm_loai = str(loai_cau_hoi or "").strip().upper()
    nlc_list = []
    lesson_only_fallback = []
    for code, info in chi_bao_map.items():
        if norm_lesson in info.get("bai_hoc_anh_xa", []):
            entry = {
                "ma": code,
                "bieu_hien": info.get("bieu_hien_chuan", ""),
            }
            lesson_only_fallback.append(entry)
            allowed_types = info.get("dang_cau_hoi_phu_hop") or []
            if not allowed_types or not norm_loai or norm_loai in allowed_types:
                nlc_list.append(entry)
    if not nlc_list:
        nlc_list = lesson_only_fallback
    thang_diem = matrix.get("cau_truc_va_thang_diem_2025_2026", {}).get(norm_loai, {})
    return nlc_list, thang_diem


def generate_problem_seed(lesson: str, loai: str) -> dict:
    """
    Tạo ngẫu nhiên 1 Hạt giống dữ liệu (Problem Seed) riêng biệt cho mỗi lần sinh câu hỏi,
    gồm tên biến và bộ số/xâu/danh sách cụ thể theo đúng nhóm bài học, tránh mô hình 3B sao chép mẫu 1-shot.
    """
    m = re.search(r"(\d+)", lesson)
    lesson_num = int(m.group(1)) if m else 19

    # Tránh tuyệt đối các dữ liệu 1-shot cũ: x = 7, range(1, 5), [7, 4, 9, 6, 8], 'Chan'/'Le'
    if lesson_num == 18:
        v_in = random.choice(["n", "chieu_dai", "tuoi", "gia_ban", "diem_toan"])
        conv_fn = random.choice(["int", "float"])
        seed_text = (
            f"Trọng tâm Bài 18 (Vào/Ra): bắt buộc dùng lệnh `input()`, chuyển đổi kiểu `{conv_fn}(...)` và lệnh `print()` "
            f"với biến `{v_in}`."
        )
        return {"nhom": "io", "vars": [v_in], "data": [conv_fn], "prompt_hint": seed_text}

    if lesson_num in (29, 30):
        err_kind = random.choice([
            ("SyntaxError", "lỗi cú pháp (thiếu dấu hai chấm hoặc ngoặc)"),
            ("ZeroDivisionError", "ngoại lệ chia cho 0"),
            ("IndexError", "ngoại lệ vượt chỉ số danh sách"),
            ("NameError", "ngoại lệ dùng biến chưa khai báo"),
            ("TypeError", "ngoại lệ sai kiểu dữ liệu khi cộng xâu với số"),
            ("lỗi logic", "lỗi logic sai kết quả dù chương trình không báo lỗi"),
        ])
        seed_text = (
            f"Trọng tâm Bài {lesson_num} (Lỗi & Kiểm thử): đề bài/phương án BẮT BUỘC xoay quanh `{err_kind[0]}` "
            f"({err_kind[1]}) hoặc quy trình kiểm thử, gỡ lỗi chương trình Python."
        )
        return {"nhom": "error_debug", "vars": [], "data": [err_kind[0]], "prompt_hint": seed_text}

    if lesson_num in (22, 23) or (lesson_num in (31, 32) and loai == "ESSAY_CODE"):
        var_list = random.choice(["ds", "mang", "diem", "so_lieu", "kq", "arr"])
        nums = random.sample([2, 3, 5, 6, 8, 10, 11, 12, 13, 15, 16, 18, 20], 5)
        extra_val = random.choice([4, 9, 14, 17, 21])
        threshold = random.choice([8, 10, 12])
        task_hint = random.choice([
            f"tìm giá trị lớn nhất trong danh sách `{var_list}`",
            f"đếm số phần tử lớn hơn {threshold} trong danh sách `{var_list}`",
            f"tính trung bình cộng các phần tử trong danh sách `{var_list}`",
            f"đếm số phần tử chia hết cho 3 trong danh sách `{var_list}`",
            f"thêm phần tử `{extra_val}` vào cuối danh sách bằng `append()` và tính độ dài `len({var_list})`",
            f"tìm giá trị nhỏ nhất trong danh sách `{var_list}`",
        ])
        seed_text = (
            f"Dùng biến danh sách `{var_list} = {nums}` (ghi rõ dữ liệu này trong đề, gán trực tiếp ngay dòng đầu trong đáp án, "
            f"không dùng input(), yêu cầu bài toán: {task_hint})."
        )
        return {"nhom": "list", "vars": [var_list], "data": nums, "prompt_hint": seed_text}

    if lesson_num in (24, 25):
        var_str = random.choice(["s", "chuoi", "ten", "ma_so", "van_ban", "tu"])
        sample_str = random.choice([
            "TinHoc10", "HaNoi2026", "Python_KNTT", "LapTrinh",
            "KhoaHoc", "HocSinh", "DuLieuSo", "MayTinh", "ThuatToan", "Lop10A1",
        ])
        seed_text = f"Dùng biến xâu kí tự `{var_str} = '{sample_str}'` (bắt buộc làm việc trực tiếp trên xâu này với `len()`, `find()`, hoặc trích kí tự)."
        return {"nhom": "string", "vars": [var_str], "data": sample_str, "prompt_hint": seed_text}

    if lesson_num in (26, 27, 28):
        fn_name, fn_goal = random.choice([
            ("tim_lon_nhat", "trả về số lớn hơn giữa hai tham số"),
            ("tinh_hieu", "trả về hiệu hai tham số"),
            ("tinh_tich", "trả về tích hai tham số"),
            ("tinh_tb", "trả về trung bình cộng hai tham số"),
            ("chia_het", "kiểm tra tham số thứ nhất có chia hết cho tham số thứ hai không"),
            ("chu_vi_hcn", "trả về chu vi hình chữ nhật 2 * (tham_so_1 + tham_so_2)"),
        ])
        p1, p2 = random.choice([("a", "b"), ("m", "n"), ("p", "q"), ("u", "v"), ("k", "t")])
        v1, v2 = random.randint(3, 9), random.randint(2, 12)
        seed_text = (
            f"Bắt buộc có định nghĩa hàm `def {fn_name}({p1}, {p2}):` ({fn_goal}) "
            f"và gọi thử với `{p1} = {v1}, {p2} = {v2}`."
        )
        return {"nhom": "function", "vars": [fn_name, p1, p2], "data": [v1, v2], "prompt_hint": seed_text}

    if lesson_num in (20, 21):
        acc_var = random.choice(["tong", "dem", "kq", "tich", "t"])
        loop_var = random.choice(["k", "j", "v", "n", "so"])
        start = random.choice([1, 2, 3])
        stop = random.choice([6, 7, 8, 9, 10])
        if (start, stop) == (1, 5):
            stop = 8
        step = random.choice([1, 2])
        seed_text = (
            f"Dùng biến tích lũy `{acc_var}` và biến đếm `{loop_var}` "
            f"(khoảng lặp range({start}, {stop}, {step}))."
        )
        return {"nhom": "loop", "vars": [acc_var, loop_var], "data": [start, stop, step], "prompt_hint": seed_text}

    # Bài 16-19 và Bài 29-32 (Biến, gán, vào/ra, rẽ nhánh if, lỗi, ôn tập)
    v1_name, v2_name = random.choice([("a", "b"), ("m", "n"), ("p", "q"), ("u", "v"), ("diem", "nguong"), ("gia", "sl")])
    n1 = random.choice([3, 4, 6, 8, 9, 11, 12, 14, 15, 18])
    n2 = random.choice([2, 3, 4, 5, 6, 8, 10])
    lbl_true, lbl_false = random.choice([
        ("Dat", "ChuaDat"), ("Lon", "Nho"), ("Duong", "KhongDuong"),
        ("HopLe", "KhongHopLe"), ("Cao", "Thap"), ("Dung", "Sai"),
    ])
    seed_text = (
        f"Dùng các biến `{v1_name} = {n1}`, `{v2_name} = {n2}`"
        + (f" và nhãn in ra `'{lbl_true}'` / `'{lbl_false}'`." if lesson_num == 19 else ".")
    )
    return {"nhom": "general", "vars": [v1_name, v2_name], "data": [n1, n2], "prompt_hint": seed_text}


def _extract_focus_content_tokens(text: str) -> set[str]:
    """Tách tập từ khóa nội dung chuyên môn (>= 3 ký tự, đã loại hư từ tiếng Việt phổ biến)."""
    return {
        t.lower()
        for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{3,}", str(text or ""))
        if t.lower() not in _VI_RETRIEVAL_STOPWORDS
    }


def _expand_colloquial_sgk_query(detail: str) -> str:
    """Mở rộng câu truy vấn diễn đạt đời thường sang thuật ngữ chuẩn SGK Tin học 10 KNTT (nếu khớp mẫu)."""
    raw = str(detail or "").strip()
    if not raw:
        return ""
    expansions: list[str] = []
    for pat, sgk_phrase in _COLLOQUIAL_SGK_EXPANSIONS:
        if re.search(pat, raw, flags=re.IGNORECASE):
            expansions.append(sgk_phrase)
    return " ".join(expansions).strip()


def _sgk_corpus_vocabulary() -> set[str]:
    """Tập toàn bộ từ vựng chuyên môn xuất hiện thực tế trong 204 đoạn SGK Tin học 10 KNTT + Glossary."""
    global _CORPUS_TECH_VOCAB_CACHE
    if _CORPUS_TECH_VOCAB_CACHE is not None:
        return _CORPUS_TECH_VOCAB_CACHE
    vocab: set[str] = set()
    for kw in _LESSON_CANONICAL_KEYWORDS.values():
        vocab.update(t.lower() for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", kw))
    for g in get_glossary():
        g_txt = f"{g.get('thuat_ngu', '')} {g.get('dinh_nghia_sgk', '')}"
        vocab.update(t.lower() for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", g_txt))
    for les in sorted(VALID_LESSONS):
        for row in _query_chroma_sqlite_readonly(nguon="SGK_Tin10_KNTT", bai_hoc=les, limit=30):
            vocab.update(t.lower() for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", row.get("content", "")))
    _CORPUS_TECH_VOCAB_CACHE = vocab
    return vocab


def _score_evidence_sufficiency(chunks: list[dict], lesson: str, query_focus: str) -> float:
    """Đánh giá mức độ đầy đủ bằng chứng SGK (0.0 .. 1.0) theo độ phủ từ khóa nội dung trên ranh giới từ."""
    if not chunks:
        return 0.0
    joined = " ".join(str(c.get("content", "")).lower() for c in chunks)
    if len(joined.strip()) < 40:
        return 0.1
    chunk_toks = {t.lower() for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", joined)}
    focus = query_focus.strip() or _LESSON_CANONICAL_KEYWORDS.get(lesson, lesson)
    toks = _extract_focus_content_tokens(focus)
    if not toks:
        fallback_toks = {
            t.lower()
            for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", focus)
            if t.lower() not in _VI_2CHAR_FILLERS
        }
        if not fallback_toks:
            return 0.85
        hits = len(fallback_toks & chunk_toks)
        return round(min(1.0, hits / max(1, len(fallback_toks))), 3)
    hits = len(toks & chunk_toks)
    denom = max(1, min(len(toks), 8))
    return round(min(1.0, hits / float(denom)), 3)


def agentic_verify_and_rewrite_retrieval(
    lesson: str,
    chu_de_chi_tiet: str,
    fetch_chunks_fn: Any,
    *,
    max_rewrites: int = 2,
    strict_refusal: bool = False,
) -> tuple[list[dict], dict]:
    """
    Vòng lặp Agentic RAG (Tự kiểm bằng chứng -> Viết lại truy vấn tối đa 2 vòng -> Từ chối nếu ngoài phạm vi / thiếu bằng chứng)
    khớp chính xác Đề cương Mẫu 2 §1, §5.2.2 & Checklist B3.6, B3.7, B10.1.
    """
    _RETRIEVAL_TELEMETRY["total_calls"] += 1
    detail = str(chu_de_chi_tiet or "").strip()

    for pat, reason in _OUT_OF_SCOPE_PATTERNS:
        if detail and re.search(pat, detail, flags=re.IGNORECASE):
            _RETRIEVAL_TELEMETRY["refusals_triggered"] += 1
            refusal_msg = f"INSUFFICIENT_EVIDENCE: Chủ đề '{detail}' bị từ chối ({reason})."
            trace = {
                "enabled": True,
                "status": "REFUSED_OUT_OF_SCOPE",
                "refused": True,
                "refusal_reason": refusal_msg,
                "rewrite_count": 0,
                "queries_tried": [f"{lesson} {detail}".strip()],
                "sufficiency_score": 0.0,
            }
            if strict_refusal:
                raise InsufficientEvidenceError(refusal_msg)
            return [], trace

    initial_q = f"{lesson} {detail}".strip()
    queries_tried = [initial_q]
    best_chunks = fetch_chunks_fn(detail)
    best_score = _score_evidence_sufficiency(best_chunks, lesson, detail)
    colloquial_bridge = _expand_colloquial_sgk_query(detail)

    # Cổng kiểm định đủ bằng chứng thực chất dựa trên kho từ vựng SGK (Checklist B3.7):
    # Khi bật strict_refusal=True, nếu truy vấn có độ đủ bằng chứng ban đầu thấp (< 0.30),
    # không khớp cầu nối đồng nghĩa sư phạm lớp 10 và chứa nhiều thuật ngữ ngoài toàn bộ kho SGK
    # (>= 3 từ khóa không hề xuất hiện trong 204 đoạn SGK + Glossary) -> từ chối INSUFFICIENT_EVIDENCE!
    if strict_refusal and detail and best_score < 0.45 and not colloquial_bridge:
        corpus_vocab = _sgk_corpus_vocabulary()
        detail_toks = _extract_focus_content_tokens(detail)
        oov_toks = detail_toks - corpus_vocab
        in_vocab_ratio = (
            len(detail_toks & corpus_vocab) / float(len(detail_toks))
            if detail_toks
            else 1.0
        )
        if len(oov_toks) >= 3 or (len(detail_toks) >= 3 and in_vocab_ratio < 0.35):
            _RETRIEVAL_TELEMETRY["refusals_triggered"] += 1
            refusal_msg = (
                f"INSUFFICIENT_EVIDENCE: Truy vấn '{detail}' thiếu căn cứ trong SGK {lesson} "
                f"(sufficiency={best_score:.3f}, oov_terms={sorted(oov_toks)[:5]})."
            )
            raise InsufficientEvidenceError(refusal_msg)

    if (not best_chunks or (detail and (best_score < 0.45 or bool(colloquial_bridge)))) and max_rewrites >= 1:
        canon_kw = _LESSON_CANONICAL_KEYWORDS.get(lesson, "")
        glossary_kws = " ".join(g.get("thuat_ngu", "") for g in _select_glossary_terms(lesson, initial_q, max_terms=3))
        rewrite_candidates: list[str] = []
        if colloquial_bridge:
            rewrite_candidates.append(f"{detail} {colloquial_bridge}".strip())
            rewrite_candidates.append(f"{colloquial_bridge} {glossary_kws}".strip())
        else:
            rewrite_candidates.append(f"{detail} {canon_kw}".strip())
            rewrite_candidates.append(f"{canon_kw} {glossary_kws}".strip())

        for rw_detail in rewrite_candidates[:max_rewrites]:
            if not rw_detail or f"{lesson} {rw_detail}".strip() in queries_tried:
                continue
            _RETRIEVAL_TELEMETRY["rewrites_triggered"] += 1
            queries_tried.append(f"{lesson} {rw_detail}".strip())
            cand_chunks = fetch_chunks_fn(rw_detail)
            cand_score = _score_evidence_sufficiency(cand_chunks, lesson, rw_detail)
            if len(cand_chunks) > len(best_chunks) or cand_score > best_score:
                best_chunks = cand_chunks
                best_score = cand_score
            if best_chunks and best_score >= 0.55:
                break

    if not best_chunks:
        _RETRIEVAL_TELEMETRY["refusals_triggered"] += 1
        refusal_msg = f"INSUFFICIENT_EVIDENCE: Không tìm thấy bằng chứng SGK đủ tin cậy cho '{lesson} {detail}'."
        trace = {
            "enabled": True,
            "status": "INSUFFICIENT_EVIDENCE",
            "refused": True,
            "refusal_reason": refusal_msg,
            "rewrite_count": len(queries_tried) - 1,
            "queries_tried": queries_tried,
            "sufficiency_score": 0.0,
        }
        if strict_refusal:
            raise InsufficientEvidenceError(refusal_msg)
        return [], trace

    return best_chunks, {
        "enabled": True,
        "status": "VERIFIED_AFTER_REWRITE" if len(queries_tried) > 1 else "VERIFIED_FIRST_PASS",
        "refused": False,
        "refusal_reason": "",
        "rewrite_count": len(queries_tried) - 1,
        "queries_tried": queries_tried,
        "sufficiency_score": best_score,
    }


def retrieve_evidence_package(
    bai_hoc: str,
    loai_cau_hoi: str,
    chu_de_chi_tiet: str = "",
    muc_do: str = "TH",
    k_sgk: int = 3,
    max_context_tokens: int = 1150,
    *,
    use_glossary: bool = True,
    enable_agentic: bool = True,
    strict_refusal: bool = False,
) -> dict:
    """
    Truy xuất Evidence Package sạch, khóa cứng theo bai_hoc (Bài 16-32) từ chroma_db_v2,
    tích hợp vòng lặp Agentic Query-Rewrite & Insufficient-Evidence Refusal,
    kết hợp thuật ngữ chuẩn SGK (có cờ use_glossary tách biến RQ3), đúng 1 khuôn mẫu đề (exam_templates.json)
    và 1 Hạt giống dữ liệu ngẫu nhiên (Problem Seed) để chống trùng lặp.
    """
    try:
        lesson = normalize_lesson_name(bai_hoc)
    except InsufficientEvidenceError:
        _RETRIEVAL_TELEMETRY["total_calls"] += 1
        _RETRIEVAL_TELEMETRY["refusals_triggered"] += 1
        raise

    loai = loai_cau_hoi.strip().upper()
    if loai not in VALID_TYPES:
        raise ValueError(f"Dạng câu hỏi '{loai_cau_hoi}' không hợp lệ. Chỉ hỗ trợ: {sorted(VALID_TYPES)}")

    query_text = f"{lesson} {chu_de_chi_tiet}".strip()

    def _fetch_sgk_for_detail(detail_query: str) -> list[dict]:
        q_clean = detail_query.strip()
        q_full = f"{lesson} {q_clean}".strip()
        sgk_cache_key = (lesson, q_clean, k_sgk)
        if sgk_cache_key in _SGK_CHUNK_CACHE:
            return [dict(c) for c in _SGK_CHUNK_CACHE[sgk_cache_key]]

        db = _get_vector_db()
        sgk_filter = {"$and": [{"nguon": "SGK_Tin10_KNTT"}, {"bai_hoc": lesson}]}
        chunks_found: list[dict] = []
        # Khi không có từ khóa phụ (preset ma trận), lấy trực tiếp chunk khóa bài từ ChromaDB (0ms embedding, tránh đổi VRAM)
        if db is not None and not q_clean:
            try:
                raw_got = db._collection.get(where=sgk_filter, limit=k_sgk, include=["documents", "metadatas"])
                docs_list = raw_got.get("documents") or []
                metas_list = raw_got.get("metadatas") or []
                for doc_txt, meta in zip(docs_list, metas_list):
                    m_obj = meta if isinstance(meta, dict) else {}
                    if doc_txt and str(doc_txt).strip():
                        chunks_found.append({
                            "bai_hoc": m_obj.get("bai_hoc", lesson),
                            "trang": m_obj.get("trang", ""),
                            "content": _clean_sgk_glyph_artifacts(str(doc_txt).strip()),
                        })
            except Exception:
                chunks_found = []

        if not chunks_found and db is not None:
            try:
                with reentrant_vram_guard():
                    sgk_raw_docs = db.similarity_search(q_full, k=k_sgk, filter=sgk_filter)
                chunks_found = [
                    {
                        "bai_hoc": d.metadata.get("bai_hoc", lesson),
                        "trang": d.metadata.get("trang", ""),
                        "content": _clean_sgk_glyph_artifacts(d.page_content.strip()),
                    }
                    for d in sgk_raw_docs
                ]
            except Exception:
                chunks_found = []

        if not chunks_found:
            raw_sqlite = _query_chroma_sqlite_readonly(
                nguon="SGK_Tin10_KNTT",
                bai_hoc=lesson,
                query_text=q_clean,
                limit=k_sgk,
            )
            chunks_found = [
                {
                    **c,
                    "content": _clean_sgk_glyph_artifacts(c.get("content", "")),
                }
                for c in raw_sqlite
            ]
        if chunks_found:
            _SGK_CHUNK_CACHE[sgk_cache_key] = [dict(c) for c in chunks_found]
        return chunks_found

    # 1. Truy xuất SGK khóa cứng theo bài học kèm tự kiểm Agentic Query-Rewrite & Refusal
    if enable_agentic:
        sgk_chunks, agentic_trace = agentic_verify_and_rewrite_retrieval(
            lesson=lesson,
            chu_de_chi_tiet=chu_de_chi_tiet,
            fetch_chunks_fn=_fetch_sgk_for_detail,
            max_rewrites=2,
            strict_refusal=strict_refusal,
        )
    else:
        sgk_chunks = _fetch_sgk_for_detail(chu_de_chi_tiet)
        agentic_trace = {
            "enabled": False,
            "status": "BYPASSED",
            "refused": False,
            "refusal_reason": "",
            "rewrite_count": 0,
            "queries_tried": [query_text],
            "sufficiency_score": _score_evidence_sufficiency(sgk_chunks, lesson, chu_de_chi_tiet),
        }

    # 2. Tra thuật ngữ chuẩn SGK (hỗ trợ bật/tắt use_glossary tách biến độc lập RQ3) + 1 khuôn mẫu đề + NLc + Problem Seed
    glossary_terms = _select_glossary_terms(lesson, query_text, max_terms=3) if use_glossary else []
    exam_template = _select_single_template(loai)
    nlc_indicators, thang_diem = _get_nlc_and_scoring(lesson, loai)
    problem_seed = generate_problem_seed(lesson, loai)

    # Chỉ truy xuất De_Tham_Khao_2026 khi template chưa có vi_du_1shot (tránh gọi embedding dư thừa)
    ref_sample = ""
    if not exam_template.get("vi_du_1shot"):
        try:
            db = _get_vector_db()
            if db is not None:
                ref_filter_exact = {
                    "$and": [
                        {"nguon": "De_Tham_Khao_2026"},
                        {"bai_hoc": lesson},
                        {"dang_cau_hoi": loai},
                    ]
                }
                with reentrant_vram_guard():
                    ref_docs = db.similarity_search(query_text, k=1, filter=ref_filter_exact)
                if ref_docs:
                    ref_sample = _truncate_text(ref_docs[0].page_content, 280)
        except Exception:
            ref_sample = ""
        if not ref_sample:
            ref_sqlite = _query_chroma_sqlite_readonly(
                nguon="De_Tham_Khao_2026",
                bai_hoc=lesson,
                query_text=query_text,
                dang_cau_hoi=loai,
                limit=1,
            )
            if ref_sqlite:
                ref_sample = _truncate_text(ref_sqlite[0]["content"], 280)

    # 4. Đóng gói ngữ cảnh gọn dạng văn bản thuần (KHÔNG chèn JSON phụ gây nhiễu LLM 3B)
    sections: list[str] = []

    # 4a. Lý thuyết chuẩn SGK
    sgk_lines = [f"### BẰNG CHỨNG SGK TIN HỌC 10 KNTT ({lesson}):"]
    per_chunk_limit = 420
    for ch in sgk_chunks:
        sgk_lines.append(f"- [SGK {ch['bai_hoc']}, trang {ch['trang']}]: {_truncate_text(ch['content'], per_chunk_limit)}")
    sections.append("\n".join(sgk_lines))

    # 4b. Thuật ngữ chuẩn bắt buộc
    if glossary_terms:
        g_lines = ["### THUẬT NGỮ CHUẨN SGK (BẮT BUỘC DÙNG ĐÚNG):"]
        for g in glossary_terms:
            g_lines.append(f"- {g['thuat_ngu']} ({g['bai_hoc']}, tr.{g['trang']}): {_truncate_text(g['dinh_nghia_sgk'], 200)}")
        sections.append("\n".join(g_lines))

    # 4c. Khuôn mẫu hình thức đề thi
    trinh_bay_mau = exam_template.get("trinh_bay") or exam_template.get("quy_tac", "")
    diem_mau = exam_template.get("thang_diem") or exam_template.get("diem", "")
    tpl_lines = [
        f"### QUY CÁCH HÌNH THỨC ĐỀ ({loai} - Chuẩn 2025-2026):",
        f"- Yêu cầu trình bày: {trinh_bay_mau}",
    ]
    if diem_mau != "":
        tpl_lines.append(f"- Thang điểm: {diem_mau}")
    sections.append("\n".join(tpl_lines))

    # 4d. Chỉ báo năng lực NLc
    if nlc_indicators:
        nlc_str = "; ".join(f"{x['ma']}: {x['bieu_hien']}" for x in nlc_indicators)
        sections.append(f"### CHỈ BÁO NĂNG LỰC NLc: {nlc_str}")

    seed_section = f"### HẠT GIỐNG DỮ LIỆU MỚI (BẮT BUỘC DÙNG ĐỂ ĐA DẠNG BÀI TOÁN):\n- {problem_seed['prompt_hint']}"
    seed_tokens = estimate_tokens(seed_section) + 10
    body_budget = max(250, max_context_tokens - seed_tokens)

    # 4e. Chỉ bổ sung ref_sample nếu khuôn mẫu chưa có ví dụ 1-shot
    formatted_body = "\n\n".join(sections)
    has_one_shot = bool(exam_template.get("vi_du_1shot"))
    if (not has_one_shot) and ref_sample and estimate_tokens(formatted_body + "\n\n" + ref_sample) <= body_budget:
        formatted_body += f"\n\n### THAM KHẢO PHONG CÁCH CÂU HỎI CÙNG BÀI ({lesson}):\n{ref_sample}"

    # Cắt gọn phần thân SGK nếu vượt ngân sách, luôn bảo toàn nguyên vẹn Hạt giống dữ liệu
    while estimate_tokens(formatted_body) > body_budget and len(formatted_body) > 350:
        formatted_body = formatted_body[: int(len(formatted_body) * 0.9)].rstrip() + "..."

    formatted_context = f"{formatted_body}\n\n{seed_section}"

    return {
        "bai_hoc": lesson,
        "loai_cau_hoi": loai,
        "muc_do": muc_do,
        "sgk_chunks": sgk_chunks,
        "glossary_terms": glossary_terms,
        "exam_template": exam_template,
        "reference_sample": ref_sample,
        "nlc_indicators": nlc_indicators,
        "thang_diem": thang_diem,
        "problem_seed": problem_seed,
        "use_glossary": bool(use_glossary),
        "agentic_trace": agentic_trace,
        "formatted_context": formatted_context,
        "estimated_context_tokens": estimate_tokens(formatted_context),
    }


if __name__ == "__main__":
    pkg = retrieve_evidence_package("Bài 19: Câu lệnh rẽ nhánh if", "MCQ")
    print(f"Bài học: {pkg['bai_hoc']} | SGK chunks: {len(pkg['sgk_chunks'])} | Glossary: {len(pkg['glossary_terms'])} | Tokens: {pkg['estimated_context_tokens']}")
    print(pkg["formatted_context"])

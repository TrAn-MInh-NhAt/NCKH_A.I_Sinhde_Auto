# -*- coding: utf-8 -*-
"""
Zero-VRAM SGK Store (`sgk_store.py` — DB-01, DB-02, DB-03):
Đọc trực tiếp `data/grounded_glossary.json` (+ gói bổ sung `Bài 31–32`) và
`data/chroma_db_v2/chroma.sqlite3` bằng thuần Python stdlib `sqlite3`.

ĐẢM BẢO:
- 0 MB VRAM (tuyệt đối KHÔNG nhập chromadb, langchain hay gọi nomic-embed-text).
- Mở SQLite ở chế độ chỉ đọc chuẩn `urllib.request.pathname2url` -> `?mode=ro`
  (tuyệt đối KHÔNG fallback sang chế độ đọc-ghi).
- Chỉ truy vấn collection `langchain` với `nguon = 'SGK_Tin10_KNTT'`.
- Khớp từ khóa theo ranh giới từ (`\b` / token set), hỗ trợ FTS5 `embedding_fulltext_search`
  và lọc sạch mã giải mẫu khỏi `sgk_excerpt` trước khi đưa cho Gia sư Socratic.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import urllib.request
from pathlib import Path
from typing import Any, Optional, Sequence

from student_module.schemas.normalizer import normalize_lesson

logger = logging.getLogger(__name__)

_SGK_SOURCE_TAG = "SGK_Tin10_KNTT"
_CHROMA_COLLECTION_NAME = "langchain"
_WORD_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ_]+", re.UNICODE)
_SOLUTION_FILENAME_RE = re.compile(r"\b[a-zA-Z_][a-zA-Z0-9_]*\.py\b", re.IGNORECASE)
_CODE_LINE_PATTERNS = (
    re.compile(r"^\s*(?:def|class|for|while|if|elif|else|return|import|from)\b.*"),
    re.compile(r"^\s*[a-zA-Z_][a-zA-Z0-9_]*\s*(?:=|\+=|-=|\*=)\s*(?:input\s*\(|int\s*\(|float\s*\(|\[).*"),
    re.compile(r"^\s*print\s*\(.*\)\s*$"),
    re.compile(r"^\s*>>>\s+.*"),
)


def _truncate_clean(text: str, max_chars: int) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if max_chars <= 0:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    cut = cleaned[: max_chars - 3].rstrip()
    last_space = cut.rfind(" ")
    if last_space >= max(12, (max_chars - 3) // 2):
        cut = cut[:last_space].rstrip()
    return cut + "..."


def _tokenize_words(text: str) -> set[str]:
    return {m.lower() for m in _WORD_TOKEN_RE.findall(str(text or ""))}


def _word_boundary_match(token: str, target_text: str, target_tokens: Optional[set[str]] = None) -> bool:
    """
    Khớp chính xác theo ranh giới từ (`DB-01`):
    - Với từ đơn: kiểm tra trực tiếp trên tập token (`"in"` KHÔNG khớp `"tinh"`/`"print"`,
      `"for"` KHÔNG khớp `"format"`).
    - Với cụm nhiều từ: dùng regex ranh giới từ `(?<!\\w)...(?!\\w)`.
    """
    tok = str(token or "").strip().lower()
    if not tok:
        return False
    sub_tokens = _WORD_TOKEN_RE.findall(tok)
    if not sub_tokens:
        return False
    if len(sub_tokens) == 1:
        tok_set = target_tokens if target_tokens is not None else _tokenize_words(target_text)
        return sub_tokens[0] in tok_set
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(t) for t in sub_tokens) + r"(?!\w)"
    return re.search(pattern, str(target_text or "").lower(), flags=re.UNICODE) is not None


def _looks_like_code_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if _SOLUTION_FILENAME_RE.search(stripped):
        return True
    if any(pat.match(line) for pat in _CODE_LINE_PATTERNS):
        return True
    # Dòng thụt lề có toán tử gán / gọi hàm đặc trưng của chương trình giải mẫu
    if (line.startswith("    ") or line.startswith("\t")) and re.search(
        r"(?:==|!=|<=|>=|\+=|-=|\breturn\b|\bappend\(|\bsplit\(|\binput\()",
        stripped,
    ):
        return True
    return False


def _sanitize_sgk_excerpt_for_tutor(raw_text: str) -> str:
    """
    Tẩy sạch đoạn trích SGK trước khi đưa vào gợi ý Socratic (`DB-03`):
    1. Thay thế các khối mã giải mẫu (`>= 2` dòng code liên tiếp, tệp `*.py` như `phantichnt.py`,
       lệnh `= input(...)`, hàm `def ...:`) bằng `[Ví dụ mã minh họa trong SGK]`.
    2. Cắt bỏ các mảnh câu bị đứt giữa chừng ở đầu/cuối chunk (ví dụ `'tố, khai triển này...'`).
    """
    if not raw_text:
        return ""
    lines = str(raw_text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept_segments: list[str] = []
    idx = 0
    n = len(lines)
    inserted_placeholder = False

    while idx < n:
        line = lines[idx]
        if _looks_like_code_line(line):
            run_end = idx + 1
            while run_end < n and (
                not lines[run_end].strip() or _looks_like_code_line(lines[run_end])
            ):
                run_end += 1
            non_empty_code = sum(1 for k in range(idx, run_end) if lines[k].strip())
            has_strong_leak = any(
                _SOLUTION_FILENAME_RE.search(lines[k])
                or re.search(r"\bdef\s+\w+\s*\(|\binput\s*\(", lines[k])
                for k in range(idx, run_end)
            )
            if non_empty_code >= 2 or has_strong_leak:
                if not inserted_placeholder:
                    kept_segments.append("[Ví dụ mã minh họa trong SGK]")
                    inserted_placeholder = True
                idx = run_end
                continue
        if line.strip():
            # Xóa tên tệp .py lẻ nếu xuất hiện trong câu dẫn
            cleaned_line = _SOLUTION_FILENAME_RE.sub("[tệp minh họa SGK]", line.strip())
            kept_segments.append(cleaned_line)
            inserted_placeholder = False
        idx += 1

    merged = re.sub(r"\s+", " ", " ".join(kept_segments)).strip()
    if not merged:
        return ""

    # Nếu mở đầu bằng chữ thường hoặc dấu câu lẻ (mảnh câu bị cắt từ trang/chunk trước), cắt tới đầu câu hoàn chỉnh
    first_char = merged[0]
    if first_char.islower() or first_char in ",;:)]}":
        sent_match = re.search(r"[.!?]\s+([A-ZÀÁẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÈÉẺẼẸÊẾỀỂỄỆÌÍỈĨỊÒÓỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÙÚỦŨỤƯỨỪỬỮỰỲÝỶỸỴ\[])", merged)
        if sent_match and sent_match.start() < len(merged) // 2:
            merged = merged[sent_match.start(1) :].strip()

    # Nếu kết thúc bằng dấu hai chấm mở đầu đoạn code hoặc từ lửng không dấu kết câu, khép gọn theo ranh giới câu gần nhất
    if len(merged) > 140 and merged[-1] not in ".!?]":
        last_punct = max(merged.rfind(". "), merged.rfind("! "), merged.rfind("? "), merged.rfind("]"))
        if last_punct >= int(len(merged) * 0.55):
            end_pos = last_punct + 1
            merged = merged[:end_pos].strip()

    return merged


class SGKStore:
    """
    Kho đọc tri thức SGK Tin học 10 (Kết nối tri thức) 0-VRAM:
    - Tải `grounded_glossary.json` + gói bổ sung `Bài 31–32` lên RAM ngay khi khởi tạo.
    - Truy vấn thẳng `chroma.sqlite3` ở chế độ `?mode=ro` an toàn đa luồng (`threading.RLock`),
      hỗ trợ FTS5 `embedding_fulltext_search` và cache theo từng bài học `Bài 16`–`Bài 32`.
    """

    def __init__(
        self,
        glossary_path: Path | str,
        chroma_sqlite_path: Path | str,
        supplement_glossary_path: Optional[Path | str] = None,
    ) -> None:
        self.glossary_path = Path(glossary_path)
        self.chroma_sqlite_path = Path(chroma_sqlite_path)
        default_supp = (
            Path(__file__).resolve().parents[1]
            / "data"
            / "grounded_glossary_supplement.json"
        )
        self.supplement_glossary_path = (
            Path(supplement_glossary_path)
            if supplement_glossary_path is not None
            else default_supp
        )
        self._lock = threading.RLock()
        self._glossary_all: list[dict[str, Any]] = []
        self._glossary_by_lesson: dict[str, list[dict[str, Any]]] = {}
        self._sgk_chunks_cache: dict[str, list[dict[str, Any]]] = {}
        self._load_glossary()

    def _load_glossary(self) -> None:
        candidate_paths: list[Path] = []
        if self.glossary_path.is_file():
            candidate_paths.append(self.glossary_path)
        if (
            self.supplement_glossary_path.is_file()
            and self.supplement_glossary_path not in candidate_paths
        ):
            candidate_paths.append(self.supplement_glossary_path)

        seen_keys: set[tuple[str, str]] = set()
        for path in candidate_paths:
            try:
                with path.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception as exc:
                logger.warning("Không đọc được tệp glossary %s: %s", path, exc)
                continue
            if not isinstance(data, list):
                continue

            for entry in data:
                if not isinstance(entry, dict):
                    continue
                term = str(entry.get("thuat_ngu", "")).strip()
                if not term:
                    continue
                raw_lesson = str(entry.get("bai_hoc", "")).strip()
                canonical_lesson = ""
                if raw_lesson:
                    try:
                        canonical_lesson = normalize_lesson(raw_lesson)
                    except ValueError:
                        canonical_lesson = raw_lesson

                dedup_key = (canonical_lesson, term.lower())
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                raw_kw = entry.get("tu_khoa") or ()
                kw_list = (
                    [str(k).strip().lower() for k in raw_kw if str(k).strip()]
                    if isinstance(raw_kw, (list, tuple))
                    else []
                )
                trang_val = entry.get("trang", None)
                if isinstance(trang_val, str):
                    trang_val = int(trang_val) if trang_val.strip().isdigit() else None
                elif isinstance(trang_val, int) and trang_val <= 0:
                    trang_val = None

                item = {
                    "thuat_ngu": term,
                    "dinh_nghia_sgk": str(entry.get("dinh_nghia_sgk", "")).strip(),
                    "bai_hoc": canonical_lesson,
                    "trang": trang_val,
                    "tu_khoa": kw_list,
                    "_term_tokens": _tokenize_words(term),
                    "_kw_tokens": _tokenize_words(" ".join(kw_list)),
                    "_defn_tokens": _tokenize_words(entry.get("dinh_nghia_sgk", "")),
                }
                self._glossary_all.append(item)
                if canonical_lesson:
                    self._glossary_by_lesson.setdefault(canonical_lesson, []).append(item)

    @staticmethod
    def _public_glossary_dict(item: Mapping[str, Any]) -> dict[str, Any]:
        out = {
            "thuat_ngu": item["thuat_ngu"],
            "dinh_nghia_sgk": item["dinh_nghia_sgk"],
            "bai_hoc": item["bai_hoc"],
            "trang": item["trang"] if item.get("trang") is not None else "",
        }
        if item.get("tu_khoa"):
            out["tu_khoa"] = list(item["tu_khoa"])
        return out

    def all_glossary_terms(self) -> list[dict[str, Any]]:
        """Trả về toàn bộ danh sách thuật ngữ chuẩn SGK trên RAM."""
        return [self._public_glossary_dict(item) for item in self._glossary_all]

    def get_lesson_glossary(self, bai_hoc: str) -> list[dict[str, Any]]:
        """Lấy danh sách thuật ngữ SGK đúng theo `bai_hoc` (Bài 16–32)."""
        lesson = normalize_lesson(bai_hoc)
        return [
            self._public_glossary_dict(item)
            for item in self._glossary_by_lesson.get(lesson, [])
        ]

    def _score_glossary_item(self, item: Mapping[str, Any], query: str, tokens: Sequence[str]) -> int:
        term_low = item["thuat_ngu"].lower()
        kw_joined = " ".join(item.get("tu_khoa") or ())
        defn_low = item["dinh_nghia_sgk"].lower()
        term_toks = item.get("_term_tokens")
        kw_toks = item.get("_kw_tokens")
        defn_toks = item.get("_defn_tokens")

        score = 0
        if _word_boundary_match(query, term_low, term_toks):
            score += 10
        if kw_joined and _word_boundary_match(query, kw_joined, kw_toks):
            score += 6
        if _word_boundary_match(query, defn_low, defn_toks):
            score += 4

        for tok in tokens:
            # DB-01: Cộng điểm độc lập trên cả 3 trường (không dùng elif làm rơi điểm)
            if _word_boundary_match(tok, term_low, term_toks):
                score += 3
            if kw_joined and _word_boundary_match(tok, kw_joined, kw_toks):
                score += 2
            if _word_boundary_match(tok, defn_low, defn_toks):
                score += 1
        return score

    def search_glossary(self, query: str, limit: int = 3) -> list[dict[str, Any]]:
        """Tìm nhanh thuật ngữ SGK theo ranh giới từ tiếng Việt/Python trên RAM (0-VRAM)."""
        q = str(query or "").strip().lower()
        if not q or limit <= 0:
            return []
        tokens = list(
            dict.fromkeys(t for t in _WORD_TOKEN_RE.findall(q) if len(t) >= 2)
        )
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in self._glossary_all:
            score = self._score_glossary_item(item, q, tokens)
            if score > 0:
                scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [self._public_glossary_dict(it) for _, it in scored[:limit]]

    def _open_readonly_connection(self) -> sqlite3.Connection:
        """
        Mở kết nối SQLite ở chế độ chỉ đọc chuẩn `pathname2url` -> `file:...?mode=ro` (`DB-02`).
        Tuyệt đối KHÔNG fallback sang kết nối đọc-ghi.
        """
        resolved = self.chroma_sqlite_path.resolve()
        url_path = urllib.request.pathname2url(str(resolved))
        uri = f"file:{url_path}?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=5.0)

    def _query_sqlite_lesson_chunks(self, lesson: str) -> list[dict[str, Any]]:
        """
        Truy vấn trực tiếp `chroma.sqlite3` thuần `sqlite3` (`?mode=ro`),
        lọc chính xác collection `langchain`, `nguon = 'SGK_Tin10_KNTT'` và `bai_hoc = lesson`.
        """
        with self._lock:
            if lesson in self._sgk_chunks_cache:
                return list(self._sgk_chunks_cache[lesson])

        if not self.chroma_sqlite_path.is_file():
            # DB-02: Không cache vĩnh viễn [] khi file tạm thời chưa tồn tại
            return []

        sql = """
            SELECT
                e.id AS internal_id,
                e.embedding_id,
                MAX(CASE WHEN m.key = 'bai_hoc' THEN m.string_value END) AS bai_hoc,
                MAX(
                    CASE
                        WHEN m.key = 'trang' THEN
                            CASE
                                WHEN m.int_value IS NOT NULL AND m.int_value > 0 THEN m.int_value
                                WHEN m.string_value GLOB '[1-9][0-9]*' AND length(m.string_value) > 0
                                    THEN CAST(m.string_value AS INTEGER)
                                ELSE NULL
                            END
                    END
                ) AS trang,
                MAX(CASE WHEN m.key = 'chroma:document' THEN m.string_value END) AS content
            FROM embeddings e
            JOIN segments seg ON e.segment_id = seg.id
            JOIN collections col ON seg.collection = col.id
            JOIN embedding_metadata m ON e.id = m.id
            WHERE col.name = ?
              AND e.id IN (
                  SELECT m1.id
                  FROM embedding_metadata m1
                  JOIN embedding_metadata m2 ON m1.id = m2.id
                  WHERE m1.key = 'nguon' AND m1.string_value = ?
                    AND m2.key = 'bai_hoc' AND m2.string_value = ?
              )
            GROUP BY e.id
            ORDER BY COALESCE(trang, 9999) ASC, e.id ASC
        """

        conn: Optional[sqlite3.Connection] = None
        chunks: list[dict[str, Any]] = []
        try:
            conn = self._open_readonly_connection()
            cur = conn.cursor()
            rows = cur.execute(
                sql, (_CHROMA_COLLECTION_NAME, _SGK_SOURCE_TAG, lesson)
            ).fetchall()
            for internal_id, emb_id, row_lesson, trang, content in rows:
                text = str(content or "").strip()
                if not text:
                    continue
                trang_int = int(trang) if (trang is not None and int(trang) > 0) else None
                citation = (
                    f"SGK Tin học 10 KNTT, {row_lesson or lesson}, trang {trang_int}"
                    if trang_int is not None
                    else f"SGK Tin học 10 KNTT, {row_lesson or lesson}"
                )
                chunks.append(
                    {
                        "internal_id": int(internal_id),
                        "chunk_id": str(emb_id),
                        "bai_hoc": str(row_lesson or lesson),
                        "trang": trang_int,
                        "content": text,
                        "sanitized_content": _sanitize_sgk_excerpt_for_tutor(text),
                        "citation": citation,
                    }
                )
        except sqlite3.Error as exc:
            logger.warning(
                "Lỗi đọc chỉ đọc chroma.sqlite3 cho %s: %s", lesson, exc
            )
            return []
        finally:
            if conn is not None:
                conn.close()

        with self._lock:
            self._sgk_chunks_cache[lesson] = chunks
            return list(chunks)

    def _fts5_rank_chunk_ids(
        self,
        lesson: str,
        keywords: Sequence[str],
    ) -> dict[int, float]:
        """
        Tận dụng chỉ mục FTS5 `embedding_fulltext_search` trong `chroma.sqlite3` (`DB-03`)
        để xếp hạng các chunk SGK liên quan nhất cho câu hỏi khái niệm.
        """
        if not keywords or not self.chroma_sqlite_path.is_file():
            return {}
        clean_terms: list[str] = []
        for kw in keywords:
            for tok in _WORD_TOKEN_RE.findall(str(kw or "").lower()):
                if len(tok) >= 2 and tok not in clean_terms:
                    clean_terms.append(tok)
        if not clean_terms:
            return {}

        fts_expr = " OR ".join(f'"{t}"' for t in clean_terms[:10])
        sql = """
            SELECT
                e.id,
                bm25(embedding_fulltext_search) AS rank_score
            FROM embedding_fulltext_search
            JOIN embeddings e ON embedding_fulltext_search.rowid = e.id
            JOIN segments seg ON e.segment_id = seg.id
            JOIN collections col ON seg.collection = col.id
            JOIN embedding_metadata m_src
                ON m_src.id = e.id AND m_src.key = 'nguon' AND m_src.string_value = ?
            JOIN embedding_metadata m_les
                ON m_les.id = e.id AND m_les.key = 'bai_hoc' AND m_les.string_value = ?
            WHERE col.name = ?
              AND embedding_fulltext_search MATCH ?
            ORDER BY rank_score ASC
            LIMIT 8
        """
        conn: Optional[sqlite3.Connection] = None
        scores: dict[int, float] = {}
        try:
            conn = self._open_readonly_connection()
            rows = conn.execute(
                sql, (_SGK_SOURCE_TAG, lesson, _CHROMA_COLLECTION_NAME, fts_expr)
            ).fetchall()
            for rank_idx, (internal_id, _bm25_val) in enumerate(rows):
                # BM25 càng âm càng khớp tốt; quy đổi sang điểm dương giảm dần theo thứ hạng
                scores[int(internal_id)] = float(max(1, 10 - rank_idx))
        except sqlite3.Error:
            return {}
        finally:
            if conn is not None:
                conn.close()
        return scores

    def get_lesson_sgk_chunks(
        self, bai_hoc: str, limit: int = 3
    ) -> list[dict[str, Any]]:
        """
        Trả về tối đa `limit` đoạn kiến thức SGK Tin học 10 KNTT theo đúng `bai_hoc`.
        Đảm bảo 0-VRAM và < 10 ms.
        """
        lesson = normalize_lesson(bai_hoc)
        if limit <= 0:
            return []
        chunks = self._query_sqlite_lesson_chunks(lesson)
        out: list[dict[str, Any]] = []
        for c in chunks[:limit]:
            d = dict(c)
            d.pop("internal_id", None)
            out.append(d)
        return out

    def get_conceptual_cue(
        self,
        bai_hoc: str,
        keywords: Optional[Sequence[str]] = None,
        max_chars: int = 500,
    ) -> dict[str, Any]:
        """
        Tạo gói gợi mở khái niệm SGK gọn nhẹ phục vụ Tầng 1–2 của Gia sư Socratic:
        - Khớp ranh giới từ + FTS5 ranking (`DB-01`, `DB-03`).
        - Lọc sạch code giải mẫu (`phantichnt.py`, `def ...`, `= input(...)`) khỏi `sgk_excerpt`.
        - Chia ngân sách ký tự rạch ròi giữa Glossary và Trích SGK để thẻ `[Trích SGK...]`
          không bao giờ bị cắt cụt ở cuối (`DB-01`).
        """
        lesson = normalize_lesson(bai_hoc)
        kw_list = [
            str(k).strip().lower()
            for k in (keywords or ())
            if str(k or "").strip()
        ]
        kw_word_tokens = list(
            dict.fromkeys(
                tok
                for kw in kw_list
                for tok in _WORD_TOKEN_RE.findall(kw)
                if len(tok) >= 2
            )
        )

        raw_lesson_glossary = list(self._glossary_by_lesson.get(lesson, []))
        if kw_list and raw_lesson_glossary:
            joined_q = " ".join(kw_list)
            raw_lesson_glossary.sort(
                key=lambda g: self._score_glossary_item(g, joined_q, kw_word_tokens),
                reverse=True,
            )
        selected_glossary = [
            self._public_glossary_dict(g) for g in raw_lesson_glossary[:2]
        ]
        if not selected_glossary and kw_list:
            selected_glossary = self.search_glossary(" ".join(kw_list), limit=2)

        all_chunks = self._query_sqlite_lesson_chunks(lesson)
        best_chunk: Optional[dict[str, Any]] = None
        if all_chunks:
            if kw_list:
                fts_scores = self._fts5_rank_chunk_ids(lesson, kw_list)

                def _chunk_relevance(c: Mapping[str, Any]) -> tuple[float, int]:
                    clean_txt = str(c.get("sanitized_content") or c.get("content") or "")
                    tok_set = _tokenize_words(clean_txt)
                    boundary_hits = sum(
                        1
                        for tok in kw_word_tokens
                        if _word_boundary_match(tok, clean_txt, tok_set)
                    )
                    fts_bonus = fts_scores.get(int(c.get("internal_id", -1)), 0.0)
                    non_code_bonus = 1 if clean_txt and clean_txt != "[Ví dụ mã minh họa trong SGK]" else 0
                    return (fts_bonus + boundary_hits * 2.0, non_code_bonus)

                best_chunk = max(all_chunks, key=_chunk_relevance)
            else:
                best_chunk = next(
                    (
                        c
                        for c in all_chunks
                        if c.get("sanitized_content")
                        and c["sanitized_content"] != "[Ví dụ mã minh họa trong SGK]"
                    ),
                    all_chunks[0],
                )

        citation = (
            best_chunk["citation"]
            if best_chunk
            else (
                f"SGK Tin học 10 KNTT, {lesson}, trang {selected_glossary[0]['trang']}"
                if selected_glossary and selected_glossary[0].get("trang")
                else f"SGK Tin học 10 KNTT, {lesson}"
            )
        )

        # DB-01: Chia ngân sách ký tự rạch ròi trước khi ghép để không bao giờ cắt cụt thẻ trích dẫn SGK
        total_budget = max(120, int(max_chars))
        citation_prefix = f"Trích SGK ({citation}): "
        if selected_glossary and best_chunk:
            glossary_budget = min(220, int(total_budget * 0.46))
            excerpt_budget = max(
                60, total_budget - glossary_budget - len(citation_prefix) - 4
            )
        elif selected_glossary:
            glossary_budget = total_budget
            excerpt_budget = 0
        else:
            glossary_budget = 0
            excerpt_budget = max(60, total_budget - len(citation_prefix))

        raw_excerpt = (
            str(best_chunk.get("sanitized_content") or _sanitize_sgk_excerpt_for_tutor(best_chunk["content"]))
            if best_chunk
            else ""
        )
        sgk_excerpt = (
            _truncate_clean(raw_excerpt, max_chars=excerpt_budget)
            if (raw_excerpt and excerpt_budget > 0)
            else ""
        )

        glossary_parts: list[str] = []
        if selected_glossary and glossary_budget > 0:
            per_term_budget = max(60, (glossary_budget - 3) // len(selected_glossary))
            for g in selected_glossary:
                page_part = f" (tr. {g['trang']})" if g.get("trang") else ""
                entry_str = f"{g['thuat_ngu']}{page_part}: {g['dinh_nghia_sgk']}"
                glossary_parts.append(_truncate_clean(entry_str, per_term_budget))
        glossary_block = _truncate_clean(" | ".join(glossary_parts), glossary_budget)

        final_parts: list[str] = []
        if glossary_block:
            final_parts.append(glossary_block)
        if sgk_excerpt:
            final_parts.append(f"{citation_prefix}{sgk_excerpt}")

        prompt_snippet = " | ".join(final_parts)
        return {
            "bai_hoc": lesson,
            "glossary_terms": selected_glossary,
            "sgk_excerpt": sgk_excerpt,
            "citation": citation,
            "prompt_snippet": prompt_snippet,
        }


__all__ = ["SGKStore", "_sanitize_sgk_excerpt_for_tutor"]

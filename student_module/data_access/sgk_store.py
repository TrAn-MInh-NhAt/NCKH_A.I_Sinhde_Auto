# -*- coding: utf-8 -*-
"""
Zero-VRAM SGK Store (`sgk_store.py`):
Đọc trực tiếp `data/grounded_glossary.json` (25 thuật ngữ chuẩn SGK) và
`data/chroma_db_v2/chroma.sqlite3` bằng thuần Python stdlib `sqlite3`.

ĐẢM BẢO:
- 0 MB VRAM (tuyệt đối KHÔNG nhập chromadb, langchain hay gọi nomic-embed-text).
- Chỉ truy vấn các đoạn có `nguon = 'SGK_Tin10_KNTT'` (không bao giờ trộn đề tham khảo).
- Độ trễ tra cứu < 10 ms.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional, Sequence

from student_module.schemas.normalizer import normalize_lesson

_SGK_SOURCE_TAG = "SGK_Tin10_KNTT"


def _truncate_clean(text: str, max_chars: int) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(0, max_chars - 3)].rstrip() + "..."


class SGKStore:
    """
    Kho đọc tri thức SGK Tin học 10 (Kết nối tri thức) 0-VRAM:
    - Tải `grounded_glossary.json` lên RAM ngay khi khởi tạo.
    - Truy vấn thẳng bảng `embeddings` & `embedding_metadata` của `chroma.sqlite3`
      và cache theo từng bài học `Bài 16`–`Bài 32`.
    """

    def __init__(
        self,
        glossary_path: Path | str,
        chroma_sqlite_path: Path | str,
    ) -> None:
        self.glossary_path = Path(glossary_path)
        self.chroma_sqlite_path = Path(chroma_sqlite_path)
        self._glossary_all: list[dict[str, Any]] = []
        self._glossary_by_lesson: dict[str, list[dict[str, Any]]] = {}
        self._sgk_chunks_cache: dict[str, list[dict[str, Any]]] = {}
        self._load_glossary()

    def _load_glossary(self) -> None:
        if not self.glossary_path.is_file():
            return
        with self.glossary_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, list):
            return

        for entry in data:
            if not isinstance(entry, dict):
                continue
            item = {
                "thuat_ngu": str(entry.get("thuat_ngu", "")).strip(),
                "dinh_nghia_sgk": str(entry.get("dinh_nghia_sgk", "")).strip(),
                "bai_hoc": str(entry.get("bai_hoc", "")).strip(),
                "trang": entry.get("trang", ""),
            }
            if not item["thuat_ngu"]:
                continue
            self._glossary_all.append(item)
            if item["bai_hoc"]:
                self._glossary_by_lesson.setdefault(item["bai_hoc"], []).append(item)

    def all_glossary_terms(self) -> list[dict[str, Any]]:
        """Trả về toàn bộ danh sách thuật ngữ chuẩn SGK trên RAM."""
        return [dict(item) for item in self._glossary_all]

    def get_lesson_glossary(self, bai_hoc: str) -> list[dict[str, Any]]:
        """Lấy danh sách thuật ngữ SGK đúng theo `bai_hoc` (Bài 16–32)."""
        lesson = normalize_lesson(bai_hoc)
        return [dict(item) for item in self._glossary_by_lesson.get(lesson, [])]

    def search_glossary(self, query: str, limit: int = 3) -> list[dict[str, Any]]:
        """Tìm nhanh thuật ngữ SGK theo từ khóa tiếng Việt/Python trên RAM (0-VRAM)."""
        q = str(query or "").strip().lower()
        if not q or limit <= 0:
            return []
        tokens = [t for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]+", q) if len(t) >= 2]
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in self._glossary_all:
            term_low = item["thuat_ngu"].lower()
            defn_low = item["dinh_nghia_sgk"].lower()
            score = 0
            if q in term_low:
                score += 10
            elif q in defn_low:
                score += 5
            for tok in tokens:
                if tok in term_low:
                    score += 3
                elif tok in defn_low:
                    score += 1
            if score > 0:
                scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [dict(it) for _, it in scored[:limit]]

    def _query_sqlite_lesson_chunks(self, lesson: str) -> list[dict[str, Any]]:
        """
        Truy vấn trực tiếp `chroma.sqlite3` thuần `sqlite3` (chỉ đọc),
        lọc chính xác `nguon = 'SGK_Tin10_KNTT'` và `bai_hoc = lesson`.
        """
        if lesson in self._sgk_chunks_cache:
            return self._sgk_chunks_cache[lesson]

        if not self.chroma_sqlite_path.is_file():
            self._sgk_chunks_cache[lesson] = []
            return []

        sql = """
            SELECT
                e.embedding_id,
                MAX(CASE WHEN m.key = 'bai_hoc' THEN m.string_value END) AS bai_hoc,
                MAX(CASE WHEN m.key = 'trang' THEN COALESCE(m.int_value, CAST(m.string_value AS INTEGER)) END) AS trang,
                MAX(CASE WHEN m.key = 'chroma:document' THEN m.string_value END) AS content
            FROM embeddings e
            JOIN embedding_metadata m ON e.id = m.id
            WHERE e.id IN (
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
            try:
                uri = f"file:{self.chroma_sqlite_path.as_posix()}?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            except sqlite3.Error:
                conn = sqlite3.connect(str(self.chroma_sqlite_path), timeout=5.0)

            cur = conn.cursor()
            rows = cur.execute(sql, (_SGK_SOURCE_TAG, lesson)).fetchall()
            for emb_id, row_lesson, trang, content in rows:
                text = str(content or "").strip()
                if not text:
                    continue
                page_str = str(trang) if trang is not None else ""
                citation = (
                    f"SGK Tin học 10 KNTT, {row_lesson or lesson}, trang {page_str}"
                    if page_str
                    else f"SGK Tin học 10 KNTT, {row_lesson or lesson}"
                )
                chunks.append(
                    {
                        "chunk_id": str(emb_id),
                        "bai_hoc": str(row_lesson or lesson),
                        "trang": int(trang) if trang is not None else None,
                        "content": text,
                        "citation": citation,
                    }
                )
        finally:
            if conn is not None:
                conn.close()

        self._sgk_chunks_cache[lesson] = chunks
        return chunks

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
        return [dict(c) for c in chunks[:limit]]

    def get_conceptual_cue(
        self,
        bai_hoc: str,
        keywords: Optional[Sequence[str]] = None,
        max_chars: int = 500,
    ) -> dict[str, Any]:
        """
        Tạo gói gợi mở khái niệm SGK gọn nhẹ (<= ~160 tokens) phục vụ Tầng 1–2
        của Gia sư Socratic và DeterministicTemplateAdapter (0-VRAM).
        """
        lesson = normalize_lesson(bai_hoc)
        kw_tokens = [
            str(k).strip().lower()
            for k in (keywords or ())
            if str(k or "").strip()
        ]

        lesson_glossary = self.get_lesson_glossary(lesson)
        if kw_tokens and lesson_glossary:
            lesson_glossary.sort(
                key=lambda g: sum(
                    2 if kw in g["thuat_ngu"].lower() else (1 if kw in g["dinh_nghia_sgk"].lower() else 0)
                    for kw in kw_tokens
                ),
                reverse=True,
            )
        selected_glossary = lesson_glossary[:2]
        if not selected_glossary and kw_tokens:
            selected_glossary = self.search_glossary(" ".join(kw_tokens), limit=2)

        all_chunks = self._query_sqlite_lesson_chunks(lesson)
        best_chunk: Optional[dict[str, Any]] = None
        if all_chunks:
            if kw_tokens:
                best_chunk = max(
                    all_chunks,
                    key=lambda c: sum(
                        1 for kw in kw_tokens if kw in c["content"].lower()
                    ),
                )
            else:
                best_chunk = all_chunks[0]

        sgk_excerpt = (
            _truncate_clean(best_chunk["content"], max_chars=max(120, max_chars // 2))
            if best_chunk
            else ""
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

        snippet_parts: list[str] = []
        for g in selected_glossary:
            page_part = f" (tr. {g['trang']})" if g.get("trang") else ""
            snippet_parts.append(
                f"{g['thuat_ngu']}{page_part}: {g['dinh_nghia_sgk']}"
            )
        if sgk_excerpt and not snippet_parts:
            snippet_parts.append(sgk_excerpt)
        elif sgk_excerpt:
            snippet_parts.append(f"Trích SGK ({citation}): {sgk_excerpt}")

        prompt_snippet = _truncate_clean(" | ".join(snippet_parts), max_chars=max_chars)
        return {
            "bai_hoc": lesson,
            "glossary_terms": selected_glossary,
            "sgk_excerpt": sgk_excerpt,
            "citation": citation,
            "prompt_snippet": prompt_snippet,
        }


__all__ = ["SGKStore"]

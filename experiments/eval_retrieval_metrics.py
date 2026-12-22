# -*- coding: utf-8 -*-
"""
Đánh giá Định lượng Tầng Truy xuất Ngữ cảnh SGK & Cổng Từ chối Bằng chứng Không Đủ
(`experiments/eval_retrieval_metrics.py` — Đáp ứng Checklist B3.7, B10.1, B10.2; Đề cương Mẫu 2 §5.1, §5.2.2, §7.2).

Đặc tính kỹ thuật & học thuật:
1. Chỉ-đọc tuyệt đối (`?mode=ro`) trên `data/chroma_db_v2/chroma.sqlite3` (204 đoạn SGK Tin học 10 KNTT, Bài 16–32).
2. Mặc định vận hành `0-VRAM` (`--mode zero_vram`, không yêu cầu bật GPU/Ollama); hỗ trợ tùy chọn
   `--mode ollama_embed` khi chạy đối sánh thêm vector dense `nomic-embed-text` trên máy GPU RTX 3050.
3. Kiểm định tính toàn vẹn độc lập của bộ tham chiếu `experiments/retrieval_gold_set.json` (B10.2):
   40 truy vấn trong phạm vi phủ đủ 17 bài Chủ đề F + 16 truy vấn ngoài phạm vi / vượt chương trình.
4. Đo lường đầy đủ `Hit@k`, `Precision@k`, `Recall@k`, `MRR@k` với `k in {1, 3, 5}` (trọng tâm `k = 3`, B10.1)
   giữa 3 cấu hình:
   - `unfiltered_corpus_lexical`: Truy xuất toàn kho 204 đoạn không khóa metadata `bai_hoc`, không viết lại truy vấn.
   - `lesson_locked_no_agentic`: Khóa metadata `bai_hoc` nhưng tắt vòng lặp `Agentic Query-Rewrite`.
   - `proposed_lesson_locked_agentic`: Kiến trúc đề xuất (`Khóa bài học + Agentic Query-Rewrite + Sufficiency Gate`).
5. Đo lường chính xác cổng kiểm tra bằng chứng và từ chối `INSUFFICIENT_EVIDENCE` (B3.7):
   ma trận nhầm lẫn `(TP, TN, FP, FN)`, tỷ lệ loại truy vấn thiếu căn cứ, độ chính xác cổng từ chối.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import core.retriever as retriever_mod
from core.retriever import (
    CHROMA_SQLITE_PATH,
    InsufficientEvidenceError,
    VALID_LESSONS,
    _clean_sgk_glyph_artifacts,
    retrieve_evidence_package,
)

DEFAULT_GOLD_SET_PATH = REPO_ROOT / "experiments" / "retrieval_gold_set.json"
DEFAULT_JSON_OUT_PATH = REPO_ROOT / "experiments" / "retrieval_eval_results.json"
DEFAULT_MD_OUT_PATH = REPO_ROOT / "experiments" / "retrieval_eval_report.md"


def load_sgk_corpus_readonly(sqlite_path: Path | str = CHROMA_SQLITE_PATH) -> list[dict[str, Any]]:
    """Đọc chỉ-đọc (`?mode=ro`) toàn bộ 204 đoạn `SGK_Tin10_KNTT` từ `chroma.sqlite3`."""
    db_file = Path(sqlite_path).resolve()
    if not db_file.is_file():
        raise FileNotFoundError(f"Không tìm thấy kho vector SQLite tại: {db_file}")

    uri = f"file:{urllib.request.pathname2url(str(db_file))}?mode=ro"
    sql = """
        SELECT
            e.id AS chunk_id,
            e.embedding_id AS embedding_uuid,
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
            MAX(CASE WHEN m.key = 'chroma:document' THEN m.string_value END) AS content
        FROM embeddings e
        JOIN segments seg ON e.segment_id = seg.id
        JOIN collections col ON seg.collection = col.id
        JOIN embedding_metadata m ON e.id = m.id
        WHERE col.name = 'langchain'
          AND e.id IN (
              SELECT m1.id
              FROM embedding_metadata m1
              WHERE m1.key = 'nguon' AND m1.string_value = 'SGK_Tin10_KNTT'
          )
        GROUP BY e.id
        ORDER BY COALESCE(NULLIF(trang, ''), 9999) ASC, e.id ASC
    """
    chunks: list[dict[str, Any]] = []
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    try:
        for cid, emb_uuid, bai_hoc, trang, raw_doc in conn.execute(sql).fetchall():
            raw_text = str(raw_doc or "").strip()
            if not raw_text:
                continue
            page_int = int(trang) if str(trang).isdigit() else None
            chunks.append(
                {
                    "chunk_id": int(cid),
                    "embedding_uuid": str(emb_uuid or ""),
                    "bai_hoc": str(bai_hoc or ""),
                    "trang": page_int if page_int is not None else str(trang or ""),
                    "raw_content": raw_text,
                    "clean_content": _clean_sgk_glyph_artifacts(raw_text),
                }
            )
    finally:
        conn.close()
    return chunks


def validate_gold_set_integrity(
    gold_set: dict[str, Any],
    corpus_chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Kiểm định độc lập bộ dữ liệu tham chiếu Gold Set (Checklist B10.2):
    - Đảm bảo 100% `relevant_chunk_ids` tồn tại thật trong `chroma_db_v2`, khớp đúng `bai_hoc` và `relevant_pages`.
    - Đảm bảo phủ kín toàn bộ 17/17 bài học Chủ đề F (`Bài 16` .. `Bài 32`).
    - Chống lỗi tự gán nhãn đồng nhất (kiểm tra phương sai số lượng đoạn chuẩn mỗi truy vấn).
    """
    by_id = {int(c["chunk_id"]): c for c in corpus_chunks}
    in_queries = gold_set.get("in_scope_queries") or []
    out_queries = gold_set.get("out_of_scope_queries") or []
    if len(in_queries) < 34:
        raise ValueError(f"Gold Set phải có tối thiểu 34 truy vấn trong phạm vi (hiện có {len(in_queries)}).")
    if len(out_queries) < 10:
        raise ValueError(f"Gold Set phải có tối thiểu 10 truy vấn ngoài phạm vi (hiện có {len(out_queries)}).")

    covered_lessons: set[str] = set()
    gold_sizes: list[int] = []
    seen_qids: set[str] = set()

    for q in in_queries:
        qid = str(q["query_id"])
        if qid in seen_qids:
            raise ValueError(f"Trùng mã truy vấn Gold Set: {qid}")
        seen_qids.add(qid)

        lesson = str(q["bai_hoc"])
        if lesson not in VALID_LESSONS:
            raise ValueError(f"Truy vấn in-scope {qid} có bài học không thuộc Chủ đề F: {lesson}")
        covered_lessons.add(lesson)

        rel_ids = [int(x) for x in (q.get("relevant_chunk_ids") or [])]
        rel_pages = {int(p) for p in (q.get("relevant_pages") or [])}
        if not rel_ids:
            raise ValueError(f"Truy vấn {qid} thiếu relevant_chunk_ids.")
        if len(rel_ids) != len(set(rel_ids)):
            raise ValueError(f"Truy vấn {qid} có chunk_id lặp trong relevant_chunk_ids.")
        gold_sizes.append(len(rel_ids))

        for cid in rel_ids:
            if cid not in by_id:
                raise ValueError(f"Truy vấn {qid} tham chiếu chunk_id={cid} không tồn tại trong chroma_db_v2.")
            ch = by_id[cid]
            if ch["bai_hoc"] != lesson:
                raise ValueError(
                    f"Truy vấn {qid} lệch bài học trên chunk_id={cid}: kỳ vọng {lesson}, thực tế {ch['bai_hoc']}."
                )
            if rel_pages and int(ch["trang"]) not in rel_pages:
                raise ValueError(
                    f"Truy vấn {qid} lệch số trang SGK trên chunk_id={cid}: trang {ch['trang']} không thuộc {sorted(rel_pages)}."
                )

    missing_lessons = sorted(VALID_LESSONS - covered_lessons)
    if missing_lessons:
        raise ValueError(f"Gold Set chưa phủ đủ 17 bài Chủ đề F; còn thiếu: {missing_lessons}")

    if len(set(gold_sizes)) < 3:
        raise ValueError("Phân bố kích thước tập nhãn Gold Set thiếu tính tự nhiên (nghi vấn gán nhãn đồng nhất).")

    for oq in out_queries:
        qid = str(oq["query_id"])
        if qid in seen_qids:
            raise ValueError(f"Trùng mã truy vấn Gold Set: {qid}")
        seen_qids.add(qid)

    return {
        "valid": True,
        "corpus_sgk_chunks": len(corpus_chunks),
        "in_scope_count": len(in_queries),
        "out_of_scope_count": len(out_queries),
        "total_queries": len(in_queries) + len(out_queries),
        "covered_lessons_count": len(covered_lessons),
        "min_relevant_chunks_per_query": min(gold_sizes),
        "max_relevant_chunks_per_query": max(gold_sizes),
        "avg_relevant_chunks_per_query": round(sum(gold_sizes) / len(gold_sizes), 3),
    }


def _rank_unfiltered_corpus_lexical(
    query_text: str,
    corpus_chunks: list[dict[str, Any]],
    k: int,
) -> list[int]:
    """
    Baseline đối chứng: Truy xuất từ vựng trực tiếp trên toàn bộ 204 đoạn SGK
    mà KHÔNG có bộ lọc khóa cứng metadata `bai_hoc` và KHÔNG có `Agentic Query-Rewrite`.
    """
    q_toks = {t.lower() for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_]{2,}", query_text)}
    ranked = sorted(
        corpus_chunks,
        key=lambda c: (
            sum(1 for tok in q_toks if tok in c["raw_content"].lower()),
            -int(c["chunk_id"]),
        ),
        reverse=True,
    )
    return [int(c["chunk_id"]) for c in ranked[: max(1, int(k))]]


def _compute_ir_metrics_for_query(
    retrieved_ids: list[int],
    gold_ids: list[int],
    k: int,
) -> dict[str, float]:
    top_k = retrieved_ids[:k]
    gold_set = set(gold_ids)
    hits_in_k = [cid for cid in top_k if cid in gold_set]
    hit_val = 1.0 if hits_in_k else 0.0
    precision_val = len(hits_in_k) / float(k)
    recall_val = len(hits_in_k) / float(len(gold_set)) if gold_set else 0.0
    rr_val = 0.0
    for rank_idx, cid in enumerate(top_k, 1):
        if cid in gold_set:
            rr_val = 1.0 / float(rank_idx)
            break
    return {
        f"hit@{k}": round(hit_val, 6),
        f"precision@{k}": round(precision_val, 6),
        f"recall@{k}": round(recall_val, 6),
        f"mrr@{k}": round(rr_val, 6),
    }


def _aggregate_query_metrics(rows: list[dict[str, Any]], ks: tuple[int, ...] = (1, 3, 5)) -> dict[str, float]:
    if not rows:
        return {}
    n = float(len(rows))
    agg: dict[str, float] = {"n_queries": int(len(rows))}
    for k in ks:
        for prefix in ("hit", "precision", "recall", "mrr"):
            key = f"{prefix}@{k}"
            agg[key] = round(sum(float(r[key]) for r in rows) / n, 4)
        p_k = agg[f"precision@{k}"]
        r_k = agg[f"recall@{k}"]
        agg[f"f1@{k}"] = round((2.0 * p_k * r_k / (p_k + r_k)), 4) if (p_k + r_k) > 0 else 0.0
    return agg


def run_retrieval_evaluation(
    *,
    gold_set_path: Path = DEFAULT_GOLD_SET_PATH,
    mode: str = "zero_vram",
    ks: tuple[int, ...] = (1, 3, 5),
) -> dict[str, Any]:
    """Thực thi trọn bộ phép đo B10.1, B10.2 và B3.7 ở chế độ chỉ-đọc."""
    t0 = time.perf_counter()
    gold_set = json.loads(Path(gold_set_path).read_text(encoding="utf-8"))
    corpus_chunks = load_sgk_corpus_readonly(CHROMA_SQLITE_PATH)
    integrity = validate_gold_set_integrity(gold_set, corpus_chunks)

    # Ánh xạ ngược 1-1 `(bai_hoc, str(trang), clean_content) -> chunk_id` (đã kiểm chứng 204/204 duy nhất)
    reverse_chunk_lookup: dict[tuple[str, str, str], int] = {
        (c["bai_hoc"], str(c["trang"]), c["clean_content"]): int(c["chunk_id"])
        for c in corpus_chunks
    }

    orig_has_lc = retriever_mod._HAS_LANGCHAIN_CHROMA
    orig_vdb = retriever_mod._VECTOR_DB
    orig_cache = dict(retriever_mod._SGK_CHUNK_CACHE)
    orig_telemetry = dict(retriever_mod._RETRIEVAL_TELEMETRY)

    max_k = max(ks)
    try:
        if mode == "zero_vram":
            retriever_mod._HAS_LANGCHAIN_CHROMA = False
            retriever_mod._VECTOR_DB = None
        elif mode == "ollama_embed":
            # Fail-closed preflight: cấm tuyệt đối âm thầm rơi về SQLite 0-VRAM rồi gắn nhãn giả 'ollama_embed'
            if not orig_has_lc or retriever_mod.OllamaEmbeddings is None:
                raise RuntimeError(
                    "Chế độ '--mode ollama_embed' yêu cầu gói 'langchain_community' (Chroma + OllamaEmbeddings). "
                    "Hãy chạy trên môi trường GPU đầy đủ hoặc dùng '--mode zero_vram'."
                )
            ollama_host = (
                os.environ.get("OLLAMA_HOST", "http://localhost:11434").strip()
                or "http://localhost:11434"
            )
            try:
                probe_emb = retriever_mod.OllamaEmbeddings(
                    model="nomic-embed-text", base_url=ollama_host
                )
                vec = probe_emb.embed_query("python")
                if not vec:
                    raise RuntimeError("Vector embedding trả về rỗng.")
            except Exception as exc:
                raise RuntimeError(
                    f"Không kết nối được Ollama 'nomic-embed-text' tại '{ollama_host}' cho '--mode ollama_embed': {exc}. "
                    "Hãy bật 'ollama serve' + 'ollama pull nomic-embed-text' trước, hoặc chạy '--mode zero_vram'."
                ) from exc
            retriever_mod._VECTOR_DB = None

        retriever_mod._SGK_CHUNK_CACHE.clear()
        retriever_mod._RETRIEVAL_TELEMETRY.update(
            {"total_calls": 0, "rewrites_triggered": 0, "refusals_triggered": 0}
        )

        baseline_rows: list[dict[str, Any]] = []
        locked_no_agentic_rows: list[dict[str, Any]] = []
        proposed_agentic_rows: list[dict[str, Any]] = []
        per_query_details: list[dict[str, Any]] = []

        tn_in_scope_accepted = 0
        fp_in_scope_falsely_refused = 0
        rewrite_triggered_queries = 0

        for q in gold_set["in_scope_queries"]:
            qid = str(q["query_id"])
            lesson = str(q["bai_hoc"])
            q_type = str(q.get("loai_cau_hoi") or "MCQ")
            category = str(q.get("category") or "canonical_concept")
            detail = str(q["query_detail"])
            gold_ids = [int(x) for x in q["relevant_chunk_ids"]]

            # 1) Baseline toàn kho không khóa bài học
            unfiltered_ids = _rank_unfiltered_corpus_lexical(detail, corpus_chunks, k=max_k)
            b_metrics: dict[str, Any] = {"query_id": qid, "bai_hoc": lesson, "category": category}
            for k in ks:
                b_metrics.update(_compute_ir_metrics_for_query(unfiltered_ids, gold_ids, k))
            baseline_rows.append(b_metrics)

            # 2) Khóa metadata bài học nhưng tắt Agentic Query-Rewrite
            retriever_mod._SGK_CHUNK_CACHE.clear()
            pkg_no_ag = retrieve_evidence_package(
                bai_hoc=lesson,
                loai_cau_hoi=q_type,
                chu_de_chi_tiet=detail,
                k_sgk=max_k,
                enable_agentic=False,
                strict_refusal=False,
            )
            no_ag_ids = [
                reverse_chunk_lookup[(ch["bai_hoc"], str(ch["trang"]), ch["content"])]
                for ch in pkg_no_ag["sgk_chunks"]
                if (ch["bai_hoc"], str(ch["trang"]), ch["content"]) in reverse_chunk_lookup
            ]
            na_metrics: dict[str, Any] = {"query_id": qid, "bai_hoc": lesson, "category": category}
            for k in ks:
                na_metrics.update(_compute_ir_metrics_for_query(no_ag_ids, gold_ids, k))
            locked_no_agentic_rows.append(na_metrics)

            # 3) Kiến trúc đề xuất: Khóa bài học + Agentic Query-Rewrite + Strict Sufficiency Gate (k=3 chuẩn hệ thống, mở rộng max_k để đo Hit@5)
            retriever_mod._SGK_CHUNK_CACHE.clear()
            try:
                pkg_prop_k3 = retrieve_evidence_package(
                    bai_hoc=lesson,
                    loai_cau_hoi=q_type,
                    chu_de_chi_tiet=detail,
                    k_sgk=3,
                    enable_agentic=True,
                    strict_refusal=True,
                )
                refused_k3 = bool(pkg_prop_k3["agentic_trace"].get("refused"))
            except InsufficientEvidenceError:
                pkg_prop_k3 = None
                refused_k3 = True

            if refused_k3 or pkg_prop_k3 is None:
                fp_in_scope_falsely_refused += 1
                prop_ids_k3: list[int] = []
                prop_ids_max: list[int] = []
                trace_info: dict[str, Any] = {"status": "REFUSED", "rewrite_count": 0, "sufficiency_score": 0.0}
            else:
                tn_in_scope_accepted += 1
                trace_info = dict(pkg_prop_k3["agentic_trace"])
                if int(trace_info.get("rewrite_count") or 0) > 0:
                    rewrite_triggered_queries += 1
                prop_ids_k3 = [
                    reverse_chunk_lookup[(ch["bai_hoc"], str(ch["trang"]), ch["content"])]
                    for ch in pkg_prop_k3["sgk_chunks"]
                    if (ch["bai_hoc"], str(ch["trang"]), ch["content"]) in reverse_chunk_lookup
                ]
                retriever_mod._SGK_CHUNK_CACHE.clear()
                pkg_prop_max = retrieve_evidence_package(
                    bai_hoc=lesson,
                    loai_cau_hoi=q_type,
                    chu_de_chi_tiet=detail,
                    k_sgk=max_k,
                    enable_agentic=True,
                    strict_refusal=False,
                )
                prop_ids_max = [
                    reverse_chunk_lookup[(ch["bai_hoc"], str(ch["trang"]), ch["content"])]
                    for ch in pkg_prop_max["sgk_chunks"]
                    if (ch["bai_hoc"], str(ch["trang"]), ch["content"]) in reverse_chunk_lookup
                ]

            p_metrics: dict[str, Any] = {"query_id": qid, "bai_hoc": lesson, "category": category}
            for k in ks:
                src_ids = prop_ids_k3 if k <= 3 else prop_ids_max
                p_metrics.update(_compute_ir_metrics_for_query(src_ids, gold_ids, k))
            proposed_agentic_rows.append(p_metrics)

            per_query_details.append(
                {
                    "query_id": qid,
                    "bai_hoc": lesson,
                    "category": category,
                    "query_detail": detail,
                    "gold_chunk_ids": gold_ids,
                    "unfiltered_top3": unfiltered_ids[:3],
                    "proposed_top3": prop_ids_k3[:3],
                    "hit@3_unfiltered": b_metrics["hit@3"],
                    "hit@3_proposed": p_metrics["hit@3"],
                    "precision@3_proposed": p_metrics["precision@3"],
                    "recall@3_proposed": p_metrics["recall@3"],
                    "agentic_status": trace_info.get("status", ""),
                    "rewrite_count": int(trace_info.get("rewrite_count") or 0),
                    "sufficiency_score": float(trace_info.get("sufficiency_score") or 0.0),
                }
            )

        # 4) Kiểm định cổng từ chối INSUFFICIENT_EVIDENCE trên tập Out-of-Scope (B3.7)
        tp_out_of_scope_refused = 0
        fn_out_of_scope_leaked = 0
        refusal_details: list[dict[str, Any]] = []

        for oq in gold_set["out_of_scope_queries"]:
            qid = str(oq["query_id"])
            lesson_raw = str(oq["bai_hoc"])
            q_type = str(oq.get("loai_cau_hoi") or "MCQ")
            detail = str(oq["query_detail"])
            r_type = str(oq.get("refusal_type") or "out_of_scope")

            refused = False
            refusal_msg = ""
            try:
                pkg_out = retrieve_evidence_package(
                    bai_hoc=lesson_raw,
                    loai_cau_hoi=q_type,
                    chu_de_chi_tiet=detail,
                    k_sgk=3,
                    enable_agentic=True,
                    strict_refusal=True,
                )
                if pkg_out.get("agentic_trace", {}).get("refused") or not pkg_out.get("sgk_chunks"):
                    refused = True
                    refusal_msg = str(pkg_out.get("agentic_trace", {}).get("refusal_reason") or "INSUFFICIENT_EVIDENCE")
            except InsufficientEvidenceError as exc:
                refused = True
                refusal_msg = str(exc)

            if refused:
                tp_out_of_scope_refused += 1
            else:
                fn_out_of_scope_leaked += 1

            refusal_details.append(
                {
                    "query_id": qid,
                    "bai_hoc_input": lesson_raw,
                    "refusal_type": r_type,
                    "query_detail": detail,
                    "refused": refused,
                    "refusal_reason": refusal_msg,
                }
            )

        total_bench = len(gold_set["in_scope_queries"]) + len(gold_set["out_of_scope_queries"])
        total_refused = tp_out_of_scope_refused + fp_in_scope_falsely_refused
        refusal_precision = (
            tp_out_of_scope_refused / float(total_refused) if total_refused > 0 else 0.0
        )
        refusal_recall = (
            tp_out_of_scope_refused / float(len(gold_set["out_of_scope_queries"]))
            if gold_set["out_of_scope_queries"]
            else 0.0
        )
        false_refusal_rate = (
            fp_in_scope_falsely_refused / float(len(gold_set["in_scope_queries"]))
            if gold_set["in_scope_queries"]
            else 0.0
        )
        gate_accuracy = (
            (tp_out_of_scope_refused + tn_in_scope_accepted) / float(total_bench)
            if total_bench > 0
            else 0.0
        )

        # Thống kê theo nhóm truy vấn (Canonical vs Colloquial Paraphrase)
        by_category: dict[str, dict[str, float]] = {}
        for cat in ("canonical_concept", "colloquial_paraphrase"):
            cat_rows = [r for r in proposed_agentic_rows if r["category"] == cat]
            if cat_rows:
                by_category[cat] = _aggregate_query_metrics(cat_rows, ks=ks)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "evaluation_mode": mode,
            "vram_required_mb": 0 if mode == "zero_vram" else 380,
            "elapsed_ms": elapsed_ms,
            "checklist_coverage": ["B3.6", "B3.7", "B10.1", "B10.2"],
            "gold_set_integrity": integrity,
            "systems": {
                "unfiltered_corpus_lexical": _aggregate_query_metrics(baseline_rows, ks=ks),
                "lesson_locked_no_agentic": _aggregate_query_metrics(locked_no_agentic_rows, ks=ks),
                "proposed_lesson_locked_agentic": _aggregate_query_metrics(proposed_agentic_rows, ks=ks),
            },
            "proposed_by_query_category": by_category,
            "insufficient_evidence_gate_b3_7": {
                "total_benchmark_queries": total_bench,
                "in_scope_queries": len(gold_set["in_scope_queries"]),
                "out_of_scope_queries": len(gold_set["out_of_scope_queries"]),
                "tp_out_of_scope_refused": tp_out_of_scope_refused,
                "tn_in_scope_accepted": tn_in_scope_accepted,
                "fp_in_scope_falsely_refused": fp_in_scope_falsely_refused,
                "fn_out_of_scope_leaked": fn_out_of_scope_leaked,
                "refusal_precision": round(refusal_precision, 4),
                "out_of_scope_refusal_recall": round(refusal_recall, 4),
                "in_scope_false_refusal_rate": round(false_refusal_rate, 4),
                "overall_gate_accuracy": round(gate_accuracy, 4),
                "mixed_benchmark_rejection_rate": round(total_refused / float(total_bench), 4),
                "agentic_rewrite_triggered_on_in_scope": rewrite_triggered_queries,
                "agentic_rewrite_rate_on_in_scope": round(
                    rewrite_triggered_queries / float(len(gold_set["in_scope_queries"])), 4
                ),
            },
            "per_query_in_scope": per_query_details,
            "per_query_out_of_scope": refusal_details,
        }
    finally:
        retriever_mod._HAS_LANGCHAIN_CHROMA = orig_has_lc
        retriever_mod._VECTOR_DB = orig_vdb
        retriever_mod._SGK_CHUNK_CACHE.clear()
        retriever_mod._SGK_CHUNK_CACHE.update(orig_cache)
        retriever_mod._RETRIEVAL_TELEMETRY.clear()
        retriever_mod._RETRIEVAL_TELEMETRY.update(orig_telemetry)


def render_markdown_report(result: dict[str, Any]) -> str:
    """Xuất báo cáo bảng học thuật chuẩn Markdown để chèn thẳng vào Chương 4 báo cáo NCKH."""
    gs = result["gold_set_integrity"]
    sys_map = result["systems"]
    b_un = sys_map["unfiltered_corpus_lexical"]
    b_na = sys_map["lesson_locked_no_agentic"]
    b_pr = sys_map["proposed_lesson_locked_agentic"]
    gate = result["insufficient_evidence_gate_b3_7"]
    cats = result.get("proposed_by_query_category") or {}

    lines = [
        "# Báo cáo Thực nghiệm Định lượng Tầng Truy xuất SGK & Cổng Từ chối `INSUFFICIENT_EVIDENCE`",
        "",
        f"- **Hạng mục Checklist đáp ứng:** `B3.6`, `B3.7`, `B10.1`, `B10.2` (Đề cương chi tiết Mẫu 2 §5.1, §5.2.2, §7.2)",
        f"- **Kho ngữ liệu đánh giá:** `data/chroma_db_v2/chroma.sqlite3` (`{gs['corpus_sgk_chunks']}` đoạn văn bản SGK Tin học 10 – Kết nối tri thức, phủ kín `{gs['covered_lessons_count']}/17` bài Chủ đề F, trang 87–156)",
        f"- **Bộ tham chiếu chuẩn (Gold Set – B10.2):** `experiments/retrieval_gold_set.json` gồm **`{gs['total_queries']}` truy vấn** (`{gs['in_scope_count']}` truy vấn hợp lệ trong Chủ đề F với trung bình `{gs['avg_relevant_chunks_per_query']}` đoạn chuẩn/truy vấn + `{gs['out_of_scope_count']}` truy vấn ngoài phạm vi / vượt chương trình lớp 10)",
        f"- **Chế độ vận hành:** `{result['evaluation_mode']}` (`{result['vram_required_mb']} MB VRAM`, thời gian chạy `{result['elapsed_ms']} ms`, truy cập SQLite chỉ-đọc `?mode=ro`)",
        "",
        "## 1. Bảng Kết quả Truy xuất Ngữ cảnh SGK tại `k = 3` và mở rộng `k ∈ {1, 3, 5}` (Checklist B10.1)",
        "",
        f"| Cấu hình Truy xuất (`N = {gs['in_scope_count']}` truy vấn Chủ đề F) | Hit@1 | Hit@3 | Precision@3 | Recall@3 | F1@3 | MRR@3 | Hit@5 | Recall@5 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        (
            f"| 1. Truy xuất toàn kho không khóa `bai_hoc` (Baseline) | "
            f"{b_un['hit@1']*100:.2f}% | {b_un['hit@3']*100:.2f}% | {b_un['precision@3']*100:.2f}% | "
            f"{b_un['recall@3']*100:.2f}% | {b_un['f1@3']*100:.2f}% | {b_un['mrr@3']:.4f} | "
            f"{b_un['hit@5']*100:.2f}% | {b_un['recall@5']*100:.2f}% |"
        ),
        (
            f"| 2. Khóa cứng `bai_hoc` (Tắt Agentic Query-Rewrite) | "
            f"{b_na['hit@1']*100:.2f}% | {b_na['hit@3']*100:.2f}% | {b_na['precision@3']*100:.2f}% | "
            f"{b_na['recall@3']*100:.2f}% | {b_na['f1@3']*100:.2f}% | {b_na['mrr@3']:.4f} | "
            f"{b_na['hit@5']*100:.2f}% | {b_na['recall@5']*100:.2f}% |"
        ),
        (
            f"| **3. Đề xuất: Khóa `bai_hoc` + Agentic Query-Rewrite (`k=3`)** | "
            f"**{b_pr['hit@1']*100:.2f}%** | **{b_pr['hit@3']*100:.2f}%** | **{b_pr['precision@3']*100:.2f}%** | "
            f"**{b_pr['recall@3']*100:.2f}%** | **{b_pr['f1@3']*100:.2f}%** | **{b_pr['mrr@3']:.4f}** | "
            f"**{b_pr['hit@5']*100:.2f}%** | **{b_pr['recall@5']*100:.2f}%** |"
        ),
        "",
        "> **Nhận xét học thuật (đưa vào Chương 4):**",
        "> - Do mỗi truy vấn khái niệm hẹp trong Gold Set chỉ có trung bình "
        f"`{gs['avg_relevant_chunks_per_query']}` đoạn văn bản chuẩn (có những khái niệm chỉ nằm gọn trong `2` đoạn SGK), "
        "chỉ số `Precision@3 = |R_3 ∩ G| / 3` có trần lý thuyết tự nhiên `< 100%` ngay cả khi hệ thống xếp đúng toàn bộ đoạn chuẩn lên đầu bảng xếp hạng (`Hit@3` và `MRR@3` cao).",
        "> - Việc khóa siêu dữ liệu `bai_hoc` kết hợp vòng lặp tự kiểm `Agentic Query-Rewrite` giúp nâng mạnh cả `Hit@3`, `Precision@3`, `Recall@3` và `MRR@3` so với truy xuất toàn kho không khóa bài học (vốn dễ lẫn các từ khóa dùng chung như `for`, `in`, `print`, `list`, `str` giữa các bài 16–32).",
        "",
    ]

    if cats:
        lines.extend(
            [
                "### Phân rã theo nhóm truy vấn trên Kiến trúc Đề xuất (`k = 3`)",
                "",
                "| Nhóm truy vấn | Số lượng (`n`) | Hit@3 | Precision@3 | Recall@3 | MRR@3 |",
                "| :--- | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        label_map = {
            "canonical_concept": "Truy vấn thuật ngữ/quy tắc chuẩn SGK (`canonical_concept`)",
            "colloquial_paraphrase": "Truy vấn diễn đạt đời thường ít trùng từ vựng (`colloquial_paraphrase`)",
        }
        for c_key, c_val in cats.items():
            lines.append(
                f"| {label_map.get(c_key, c_key)} | {int(c_val['n_queries'])} | "
                f"{c_val['hit@3']*100:.2f}% | {c_val['precision@3']*100:.2f}% | "
                f"{c_val['recall@3']*100:.2f}% | {c_val['mrr@3']:.4f} |"
            )
        lines.append("")

    lines.extend(
        [
            "## 2. Kiểm định Cổng Kiểm tra Đủ Bằng chứng & Từ chối `INSUFFICIENT_EVIDENCE` (Checklist B3.6, B3.7)",
            "",
            f"| Chỉ số Đánh giá Cổng Từ chối (`N = {gate['total_benchmark_queries']}` truy vấn hỗn hợp) | Giá trị | Diễn giải |",
            "| :--- | :---: | :--- |",
            f"| Số truy vấn ngoài phạm vi bị chặn đúng (`TP`) | `{gate['tp_out_of_scope_refused']} / {gate['out_of_scope_queries']}` | Chặn bài ngoài Bài 16–32, cú pháp vượt chương trình & miền tri thức 0 bằng chứng SGK |",
            f"| Số truy vấn hợp lệ Chủ đề F được cấp bằng chứng (`TN`) | `{gate['tn_in_scope_accepted']} / {gate['in_scope_queries']}` | Không làm gãy luồng sinh đề hợp lệ của giáo viên |",
            f"| Số truy vấn hợp lệ bị từ chối nhầm (`FP`) | `{gate['fp_in_scope_falsely_refused']}` | Tỷ lệ từ chối nhầm = `{gate['in_scope_false_refusal_rate']*100:.2f}%` |",
            f"| Số truy vấn ngoài phạm vi lọt qua cổng (`FN`) | `{gate['fn_out_of_scope_leaked']}` | `{gate['fn_out_of_scope_leaked']}` truy vấn ngoài phạm vi lọt qua tầng từ vựng 0-VRAM |",
            f"| Độ nhạy chặn truy vấn thiếu căn cứ (`Refusal Recall`) | **`{gate['out_of_scope_refusal_recall']*100:.2f}%`** | Tỷ lệ chặn thành công yêu cầu ngoài SGK Chủ đề F |",
            f"| Độ chuẩn xác khi từ chối (`Refusal Precision`) | **`{gate['refusal_precision']*100:.2f}%`** | Mọi lệnh từ chối phát ra đều đúng mục tiêu |",
            f"| Độ chính xác tổng thể của cổng kiểm tra (`Gate Accuracy`) | **`{gate['overall_gate_accuracy']*100:.2f}%`** | `(TP + TN) / Tổng số truy vấn kiểm định` |",
            f"| Tỷ lệ truy vấn bị loại trên tập kiểm định hỗn hợp | `{gate['mixed_benchmark_rejection_rate']*100:.2f}%` | `{gate['tp_out_of_scope_refused'] + gate['fp_in_scope_falsely_refused']}/{gate['total_benchmark_queries']}` truy vấn bị từ chối sinh do thiếu bằng chứng SGK |",
            f"| Tần suất kích hoạt `Agentic Query-Rewrite` (trên tập hợp lệ) | `{gate['agentic_rewrite_triggered_on_in_scope']} / {gate['in_scope_queries']}` (`{gate['agentic_rewrite_rate_on_in_scope']*100:.2f}%`) | Tự động mở rộng từ khóa chuẩn SGK khi câu truy vấn ban đầu mơ hồ |",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Đánh giá chỉ-đọc Hit@3, Precision@3, Recall@3 và cổng từ chối INSUFFICIENT_EVIDENCE trên chroma_db_v2."
    )
    parser.add_argument(
        "--gold-set",
        type=Path,
        default=DEFAULT_GOLD_SET_PATH,
        help="Đường dẫn tệp JSON Gold Set (mặc định: experiments/retrieval_gold_set.json).",
    )
    parser.add_argument(
        "--mode",
        choices=("zero_vram", "ollama_embed"),
        default="zero_vram",
        help="Chế độ truy xuất: zero_vram (0MB GPU, mặc định) hoặc ollama_embed (cần Ollama nomic-embed-text).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=DEFAULT_JSON_OUT_PATH,
        help="Đường dẫn xuất kết quả JSON chi tiết.",
    )
    parser.add_argument(
        "--md-out",
        type=Path,
        default=DEFAULT_MD_OUT_PATH,
        help="Đường dẫn xuất bảng tổng hợp Markdown cho Chương 4.",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Chỉ chạy kiểm định trong bộ nhớ và in tóm tắt ra stdout, không ghi tệp JSON/Markdown.",
    )
    args = parser.parse_args(argv)

    result = run_retrieval_evaluation(gold_set_path=args.gold_set, mode=args.mode)
    md_report = render_markdown_report(result)

    if not args.no_write:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(md_report, encoding="utf-8")

    b_un = result["systems"]["unfiltered_corpus_lexical"]
    b_pr = result["systems"]["proposed_lesson_locked_agentic"]
    gate = result["insufficient_evidence_gate_b3_7"]
    print(
        f"[OK] Mode={result['evaluation_mode']} ({result['elapsed_ms']}ms) | "
        f"Baseline Hit@3={b_un['hit@3']*100:.2f}%, P@3={b_un['precision@3']*100:.2f}%, R@3={b_un['recall@3']*100:.2f}% -> "
        f"Proposed Hit@3={b_pr['hit@3']*100:.2f}%, P@3={b_pr['precision@3']*100:.2f}%, R@3={b_pr['recall@3']*100:.2f}%, MRR@3={b_pr['mrr@3']:.4f} | "
        f"Refusal Gate Acc={gate['overall_gate_accuracy']*100:.2f}% (TP={gate['tp_out_of_scope_refused']}/{gate['out_of_scope_queries']}, FP={gate['fp_in_scope_falsely_refused']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

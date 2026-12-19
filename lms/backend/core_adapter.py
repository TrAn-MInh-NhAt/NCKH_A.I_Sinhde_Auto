"""Lớp bọc chỉ-đọc kết nối tới lõi AI tại D:\\AI_Agent_NCKH (không bao giờ ghi file vào thư mục lõi)."""

from __future__ import annotations

import copy
import os
import sys
import threading
from pathlib import Path
from typing import Any

import requests

from backend.config import CORE_AI_DIR, EXPORTS_DIR, OLLAMA_HOST, STORAGE_DIR

# Khóa độc quyền mọi tác vụ gọi Ollama / lõi AI để bảo vệ RTX 3050 4GB VRAM
_CORE_GPU_LOCK = threading.Lock()
_CORE_IMPORTED = False
_CORE_IMPORT_ERROR = ""
_CACHED_BP_COUNT: int | None = None
_CACHED_MODES: list[str] | None = None


def _ensure_core_loaded() -> bool:
    """Nạp mô-đun lõi chỉ-đọc và chuyển hướng toàn bộ file ghi runtime sang D:\\TinHoc10_LMS\\storage\\."""
    global _CORE_IMPORTED, _CORE_IMPORT_ERROR
    if _CORE_IMPORTED:
        return True
    if not CORE_AI_DIR.exists():
        _CORE_IMPORT_ERROR = f"Không tìm thấy thư mục lõi AI tại {CORE_AI_DIR}"
        return False

    core_str = str(CORE_AI_DIR)
    if core_str not in sys.path:
        sys.path.insert(0, core_str)

    try:
        import core.exam_assembler as exam_assembler
        import core.concept_mutator as concept_mutator

        # Chuyển hướng file lịch sử runtime sang storage của LMS -> 0 ghi vào D:\AI_Agent_NCKH\data\
        exam_assembler.RECENT_BLUEPRINTS_PATH = str(STORAGE_DIR / "lms_recent_blueprints.json")
        concept_mutator.RECENT_CONCEPTS_PATH = str(STORAGE_DIR / "lms_recent_concepts.json")
        _CORE_IMPORTED = True
        _CORE_IMPORT_ERROR = ""
        return True
    except Exception as exc:
        _CORE_IMPORT_ERROR = str(exc)
        return False


def get_core_status() -> dict[str, Any]:
    """Trả về trạng thái kết nối lõi D:\\AI_Agent_NCKH, số Blueprint (không chạy Sandbox) và Ollama."""
    global _CACHED_BP_COUNT, _CACHED_MODES
    loaded = _ensure_core_loaded()
    bp_count = _CACHED_BP_COUNT or 0
    supported_modes = _CACHED_MODES or ["neuro_symbolic"]
    if loaded and _CACHED_BP_COUNT is None:
        try:
            from core.symbolic_engine import _build_registry

            reg = _build_registry()
            bp_count = len({fn for fns in reg.values() for fn in fns})
            _CACHED_BP_COUNT = bp_count
        except Exception:
            bp_count = 0
        try:
            import inspect
            from core.exam_assembler import assemble_exam

            if "generation_mode" in inspect.signature(assemble_exam).parameters:
                supported_modes = ["neuro_symbolic", "seed_mutation", "dynamic_batch"]
            _CACHED_MODES = supported_modes
        except Exception:
            pass

    ollama_ok = False
    ollama_models: list[str] = []
    try:
        resp = requests.get(f"{OLLAMA_HOST}/api/tags", timeout=1.5)
        if resp.status_code == 200:
            ollama_ok = True
            ollama_models = [
                str(m.get("name", ""))
                for m in (resp.json().get("models") or [])
                if isinstance(m, dict)
            ]
    except Exception:
        ollama_ok = False

    return {
        "core_dir": str(CORE_AI_DIR),
        "core_available": loaded,
        "core_error": _CORE_IMPORT_ERROR,
        "blueprint_count": bp_count,
        "supported_modes": supported_modes,
        "ollama_host": OLLAMA_HOST,
        "ollama_online": ollama_ok,
        "ollama_models": ollama_models,
        "gpu_lock_busy": _CORE_GPU_LOCK.locked(),
    }


def build_specs_from_preset(
    preset: str,
    lessons: list[str] | None = None,
    counts: dict[str, int] | None = None,
    levels: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, float] | None, int]:
    """Sinh danh sách specs đầu vào chuẩn cho `assemble_exam` từ Preset hoặc Custom."""
    all_lessons = [f"Bài {i}" for i in range(16, 33)]
    pool = [x.strip() for x in (lessons or []) if x.strip()] or all_lessons
    lv_pool = [x.strip().upper() for x in (levels or []) if x.strip().upper() in ("NB", "TH", "VD")] or ["NB", "TH", "VD"]

    p = str(preset or "45p").strip().lower()
    if p == "15p":
        cnt = {"MCQ": 12, "TRUE_FALSE": 3, "SHORT_ANSWER": 2, "ESSAY_CODE": 1}
        points = {"MCQ": 0.25, "TRUE_FALSE": 1.0, "SHORT_ANSWER": 1.0, "ESSAY_CODE": 2.0}
        duration = 15
    elif p == "custom" and isinstance(counts, dict):
        cnt = {
            "MCQ": max(0, int(counts.get("MCQ", 8))),
            "TRUE_FALSE": max(0, int(counts.get("TRUE_FALSE", 4))),
            "SHORT_ANSWER": max(0, int(counts.get("SHORT_ANSWER", 4))),
            "ESSAY_CODE": max(0, int(counts.get("ESSAY_CODE", 2))),
        }
        points = None
        duration = 45
    else:
        # 45 phút chuẩn 18 câu = 10.0 điểm (8 MCQ*0.25 + 4 TF*1.0 + 4 SA*0.5 + 2 EC*1.0)
        cnt = {"MCQ": 8, "TRUE_FALSE": 4, "SHORT_ANSWER": 4, "ESSAY_CODE": 2}
        points = {"MCQ": 0.25, "TRUE_FALSE": 1.0, "SHORT_ANSWER": 0.5, "ESSAY_CODE": 1.0}
        duration = 45

    specs: list[dict[str, Any]] = []
    cursor = 0
    for q_type in ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE"):
        for k in range(cnt.get(q_type, 0)):
            if q_type == "MCQ":
                lv = lv_pool[0] if k < max(1, cnt[q_type] // 2) else lv_pool[min(1, len(lv_pool) - 1)]
            elif q_type == "ESSAY_CODE":
                lv = "VD" if "VD" in lv_pool else lv_pool[-1]
            else:
                lv = lv_pool[k % len(lv_pool)]
            specs.append({
                "bai_hoc": pool[cursor % len(pool)],
                "loai_cau_hoi": q_type,
                "muc_do": lv,
            })
            cursor += 1
    return specs, points, duration


def generate_exam_via_core(
    *,
    specs: list[dict[str, Any]],
    point_overrides: dict[str, float] | None = None,
    llm_config: dict[str, Any] | None = None,
    generation_mode: str = "neuro_symbolic",
    progress_callback=None,
) -> dict[str, Any]:
    """Gọi `core.exam_assembler.assemble_exam` chỉ-đọc (enable_logging=False, giữ lock VRAM)."""
    if not _ensure_core_loaded():
        raise RuntimeError(f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}")

    from core.exam_assembler import assemble_exam

    with _CORE_GPU_LOCK:
        return assemble_exam(
            specs=specs,
            enable_logging=False,
            progress_callback=progress_callback,
            use_neuro_symbolic=True,
            point_overrides=point_overrides,
            llm_config=llm_config,
            generation_mode=generation_mode,
        )


def regenerate_single_question_via_core(
    *,
    lesson: str,
    q_type: str,
    cognitive_level: str = "TH",
    used_blueprint_ids: set[str] | None = None,
    llm_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sinh lại riêng 1 câu hỏi chuẩn qua lõi AI (enable_logging=False)."""
    if not _ensure_core_loaded():
        raise RuntimeError(f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}")

    from core.generator import generate_question

    with _CORE_GPU_LOCK:
        return generate_question(
            bai_hoc=lesson,
            loai_cau_hoi=q_type,
            muc_do=cognitive_level,
            enable_logging=False,
            used_blueprint_ids=used_blueprint_ids or set(),
            use_neuro_symbolic=True,
            llm_config=llm_config,
        )


def export_exam_docx_via_core(
    exam_pkg: dict[str, Any],
    filename: str,
    *,
    ten_ky_thi: str = "ĐỀ KIỂM TRA TIN HỌC 10 – CHỦ ĐỀ F",
    thoi_gian: str = "45 phút (không kể thời gian phát đề)",
    include_answers: bool = True,
) -> Path:
    """Xuất tệp Word `.docx` vào `D:\\TinHoc10_LMS\\storage\\exports\\`."""
    if not _ensure_core_loaded():
        raise RuntimeError(f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}")

    from core.exam_assembler import export_exam_to_docx

    out_path = EXPORTS_DIR / filename
    with _CORE_GPU_LOCK:
        export_exam_to_docx(
            exam_pkg=exam_pkg,
            output_path=str(out_path),
            ten_ky_thi=ten_ky_thi,
            thoi_gian=thoi_gian,
            include_answers=include_answers,
        )
    return out_path


def parse_uploaded_exam_file(filepath: str) -> list[dict[str, Any]]:
    """Dùng trực tiếp hàm bóc tách chỉ-đọc trong `core.exam_importer` mà không ghi vào lõi."""
    if not _ensure_core_loaded():
        raise RuntimeError(f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}")

    from core.exam_importer import _parse_docx_file, _parse_json_file, _parse_text_content

    ext = Path(filepath).suffix.lower()
    if ext == ".json":
        return _parse_json_file(filepath)
    if ext == ".docx":
        return _parse_docx_file(filepath)
    if ext in (".txt", ".md"):
        text = Path(filepath).read_text(encoding="utf-8", errors="ignore")
        return _parse_text_content(text)
    raise ValueError("Chỉ hỗ trợ nạp các định dạng tệp: .docx, .json, .txt, .md")


def retrieve_sgk_snippets_readonly(lesson: str) -> list[dict[str, str]]:
    """Truy xuất chỉ-đọc các đoạn trích dẫn SGK từ `chroma_db_v2` (an toàn nếu Ollama tắt)."""
    if not _ensure_core_loaded():
        return []
    try:
        from core.retriever import retrieve_evidence_package

        with _CORE_GPU_LOCK:
            pkg = retrieve_evidence_package(
                bai_hoc=lesson,
                loai_cau_hoi="MCQ",
                muc_do="TH",
                max_context_tokens=450,
            )
        out: list[dict[str, str]] = []
        for ch in (pkg.get("sgk_chunks") or [])[:4]:
            out.append({
                "bai_hoc": str(ch.get("bai_hoc") or lesson),
                "trang": str(ch.get("trang") or ""),
                "content": str(ch.get("content") or "").strip(),
            })
        return out
    except Exception:
        return []


def build_quick_practice_question(
    lesson: str,
    cognitive_level: str = "TH",
    q_type: str = "MCQ",
) -> dict[str, Any]:
    """Sinh nhanh 1 câu hỏi tự luyện đã kiểm chứng Sandbox (0ms GPU, thuần Symbolic Engine)."""
    if not _ensure_core_loaded():
        raise RuntimeError(f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}")

    from core.symbolic_engine import build_verified_skeleton

    skel = build_verified_skeleton(
        bai_hoc=lesson,
        loai_cau_hoi=q_type,
        muc_do=cognitive_level,
    )
    q = copy.deepcopy(skel.get("question_json") or {})
    return {
        "lesson": skel.get("bai_hoc") or lesson,
        "q_type": q_type,
        "cognitive_level": cognitive_level,
        "blueprint_id": skel.get("blueprint_id", ""),
        "question_json": q,
        "verified_explanation": skel.get("verified_explanation") or q.get("giai_thich", ""),
        "verified_tf_explanations": skel.get("verified_tf_explanations") or {},
    }


def test_cloud_connection_via_core(llm_config: dict[str, Any]) -> dict[str, Any]:
    if not _ensure_core_loaded():
        return {"ok": False, "message": f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}"}
    from core.generator import test_cloud_api_connection

    return test_cloud_api_connection(llm_config)


def list_cloud_models_via_core(llm_config: dict[str, Any]) -> dict[str, Any]:
    if not _ensure_core_loaded():
        return {"ok": False, "models": [], "message": f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}"}
    from core.generator import list_cloud_models

    return list_cloud_models(llm_config)

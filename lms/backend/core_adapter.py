"""Lớp bọc chỉ-đọc kết nối tới lõi AI tại D:\\AI_Agent_NCKH (không bao giờ ghi file vào thư mục lõi)."""

from __future__ import annotations

import copy
import ipaddress
import os
import socket
import sys
import threading
import urllib.parse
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


class SSRFBlockedError(ValueError):
    """Ngoại lệ chặn SSRF khi Base URL Cloud API dùng HTTP hoặc trỏ tới IP nội bộ/loopback/metadata."""


def _is_forbidden_ssrf_ip(ip_str: str) -> bool:
    clean_ip = str(ip_str or "").split("%", 1)[0].strip()
    addr = ipaddress.ip_address(clean_ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )


def validate_safe_public_https_url(base_url: str) -> str:
    """Kiểm định chống SSRF thuần stdlib (0 nạp chromadb/langchain) cho tầng FastAPI trước khi xếp hàng đợi."""
    raw = str(base_url or "").strip()
    if not raw:
        raise SSRFBlockedError("SSRF_BLOCKED: Base URL của Cloud API đang để trống.")
    parsed = urllib.parse.urlparse(raw)
    if (parsed.scheme or "").lower() != "https":
        raise SSRFBlockedError("SSRF_BLOCKED: Base URL của Cloud API bắt buộc sử dụng giao thức HTTPS.")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("SSRF_BLOCKED: Base URL không được phép nhúng thông tin xác thực.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("SSRF_BLOCKED: Base URL thiếu tên miền hợp lệ.")
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise SSRFBlockedError("SSRF_BLOCKED: Cổng kết nối trong Base URL không hợp lệ.") from exc
    if port < 1 or port > 65535:
        raise SSRFBlockedError("SSRF_BLOCKED: Cổng kết nối trong Base URL nằm ngoài miền 1..65535.")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(
        (".local", ".internal", ".localhost", ".lan", ".home.arpa")
    ):
        raise SSRFBlockedError(f"SSRF_BLOCKED: Từ chối kết nối tới máy chủ nội bộ '{host}'.")
    try:
        if _is_forbidden_ssrf_ip(host):
            raise SSRFBlockedError(f"SSRF_BLOCKED: Địa chỉ IP '{host}' thuộc dải nội bộ/loopback/metadata bị cấm.")
        return raw.rstrip("/")
    except ValueError as exc:
        if isinstance(exc, SSRFBlockedError):
            raise
    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        addr_infos = []
    for _family, _socktype, _proto, _canon, sockaddr in addr_infos:
        resolved_ip = str(sockaddr[0]) if sockaddr else ""
        if resolved_ip:
            try:
                if _is_forbidden_ssrf_ip(resolved_ip):
                    raise SSRFBlockedError(
                        f"SSRF_BLOCKED: Tên miền '{host}' phân giải ra địa chỉ nội bộ/loopback '{resolved_ip}' bị cấm."
                    )
            except ValueError as exc:
                if isinstance(exc, SSRFBlockedError):
                    raise
    return raw.rstrip("/")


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
    """Trả về trạng thái kết nối lõi AI, số Blueprint (0 nạp chromadb/langchain_community) và Ollama."""
    global _CACHED_BP_COUNT, _CACHED_MODES
    core_exists = CORE_AI_DIR.exists() and (CORE_AI_DIR / "core" / "symbolic_engine.py").is_file()
    if core_exists and str(CORE_AI_DIR) not in sys.path:
        sys.path.insert(0, str(CORE_AI_DIR))
    bp_count = _CACHED_BP_COUNT or 0
    supported_modes = _CACHED_MODES or ["neuro_symbolic"]
    core_err = _CORE_IMPORT_ERROR if not core_exists else ""
    if not core_exists and not core_err:
        core_err = f"Không tìm thấy thư mục lõi AI tại {CORE_AI_DIR}"
    if core_exists and _CACHED_BP_COUNT is None:
        try:
            from core.symbolic_engine import _build_registry

            reg = _build_registry()
            bp_count = len({fn for fns in reg.values() for fn in fns})
            _CACHED_BP_COUNT = bp_count
        except Exception as exc:
            bp_count = 0
            core_err = str(exc)
        try:
            asm_path = CORE_AI_DIR / "core" / "exam_assembler.py"
            if asm_path.is_file() and "generation_mode" in asm_path.read_text(encoding="utf-8", errors="ignore"):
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
        "core_available": bool(core_exists and bp_count > 0),
        "core_error": core_err,
        "blueprint_count": bp_count,
        "supported_modes": supported_modes,
        "ollama_host": OLLAMA_HOST,
        "ollama_online": ollama_ok,
        "ollama_models": ollama_models,
        "gpu_lock_busy": _CORE_GPU_LOCK.locked(),
    }


def _load_legal_presets_from_ma_tran() -> dict[str, dict[str, Any]]:
    """
    Đọc động 3 Preset pháp quy chuẩn 10.0 điểm từ `data/ma_tran_de.json`:
    - `45p` -> `PRESET_1_45PHUT_CV7991` (19 câu, 70% TNKQ / 30% Tự luận — CV 7991/BGDĐT-GDTrH)
    - `15p` -> `PRESET_2_15PHUT_TT22` (8 câu, 6 MCQ + 2 Đúng/Sai, 0 Tự luận dài — TT 22/2021/TT-BGDĐT)
    - `tn_thpt` / `50p` -> `PRESET_3_TN_THPT_QD764` (28 câu, 24 MCQ + 4 Đúng/Sai CS/ICT — QĐ 764/QĐ-BGDĐT)
    """
    import json

    ma_tran_file = CORE_AI_DIR / "data" / "ma_tran_de.json"
    out: dict[str, dict[str, Any]] = {}
    if not ma_tran_file.is_file():
        return out
    try:
        data = json.loads(ma_tran_file.read_text(encoding="utf-8"))
        for item in data.get("presets_ma_tran_10_diem") or []:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or "").strip().upper()
            if pid == "PRESET_1_45PHUT_CV7991":
                out["45p"] = item
                out["preset_1_45phut_cv7991"] = item
            elif pid == "PRESET_2_15PHUT_TT22":
                out["15p"] = item
                out["preset_2_15phut_tt22"] = item
            elif pid == "PRESET_3_TN_THPT_QD764":
                out["tn_thpt"] = item
                out["50p"] = item
                out["qd764"] = item
                out["preset_3_tn_thpt_qd764"] = item
    except Exception:
        return {}
    return out


def build_specs_from_preset(
    preset: str,
    lessons: list[str] | None = None,
    counts: dict[str, int] | None = None,
    levels: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, float] | None, int]:
    """Sinh danh sách specs đầu vào chuẩn pháp quy từ `data/ma_tran_de.json` hoặc Custom."""
    all_lessons = [f"Bài {i}" for i in range(16, 33)]
    custom_lessons = [x.strip() for x in (lessons or []) if x.strip()]
    pool = custom_lessons or all_lessons
    lv_pool = [x.strip().upper() for x in (levels or []) if x.strip().upper() in ("NB", "TH", "VD")] or ["NB", "TH", "VD"]

    p = str(preset or "45p").strip().lower()
    legal_map = _load_legal_presets_from_ma_tran()

    if p != "custom" and p in legal_map:
        p_obj = legal_map[p]
        raw_specs = copy.deepcopy(p_obj.get("specs") or [])
        pts_raw = p_obj.get("diem_theo_loai")
        points = {str(k): float(v) for k, v in pts_raw.items()} if isinstance(pts_raw, dict) else None
        dur_str = str(p_obj.get("thoi_gian") or "")
        duration = 15 if "15" in dur_str else (50 if "50" in dur_str else 45)
        if custom_lessons:
            for idx, sp in enumerate(raw_specs):
                sp["bai_hoc"] = custom_lessons[idx % len(custom_lessons)]
        if raw_specs:
            return raw_specs, points, duration

    if p == "custom" and isinstance(counts, dict):
        cnt = {
            "MCQ": max(0, int(counts.get("MCQ", 8))),
            "TRUE_FALSE": max(0, int(counts.get("TRUE_FALSE", 4))),
            "SHORT_ANSWER": max(0, int(counts.get("SHORT_ANSWER", 4))),
            "ESSAY_CODE": max(0, int(counts.get("ESSAY_CODE", 2))),
        }
        points = None
        duration = 45
    elif p == "15p":
        cnt = {"MCQ": 6, "TRUE_FALSE": 2, "SHORT_ANSWER": 0, "ESSAY_CODE": 0}
        points = {"MCQ": 1.0, "TRUE_FALSE": 2.0, "SHORT_ANSWER": 0.5, "ESSAY_CODE": 1.0}
        duration = 15
    elif p in ("tn_thpt", "50p", "qd764"):
        cnt = {"MCQ": 24, "TRUE_FALSE": 4, "SHORT_ANSWER": 0, "ESSAY_CODE": 0}
        points = {"MCQ": 0.25, "TRUE_FALSE": 1.0, "SHORT_ANSWER": 0.5, "ESSAY_CODE": 1.0}
        duration = 50
    else:
        # Chuẩn CV 7991 (70% TNKQ / 30% Tự luận): 12 MCQ*0.25 + 4 TF*1.0 + 3 EC*1.0 = 19 câu (10.0đ)
        cnt = {"MCQ": 12, "TRUE_FALSE": 4, "SHORT_ANSWER": 0, "ESSAY_CODE": 3}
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
    """Gọi `core.exam_assembler.assemble_exam` chỉ-đọc (enable_logging=False, giữ lock VRAM liên tiến trình)."""
    if not _ensure_core_loaded():
        raise RuntimeError(f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}")

    from core.exam_assembler import assemble_exam
    from core.retriever import reentrant_vram_guard

    with _CORE_GPU_LOCK, reentrant_vram_guard():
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
    """Sinh lại riêng 1 câu hỏi chuẩn qua lõi AI (enable_logging=False, khóa VRAM liên tiến trình)."""
    if not _ensure_core_loaded():
        raise RuntimeError(f"Không nạp được lõi AI: {_CORE_IMPORT_ERROR}")

    from core.generator import generate_question
    from core.retriever import reentrant_vram_guard

    with _CORE_GPU_LOCK, reentrant_vram_guard():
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
    """
    Truy xuất chỉ-đọc các đoạn trích dẫn SGK từ `chroma.sqlite3` qua `SGKStore` 0-VRAM
    (hoạt động tức thì kể cả khi Ollama tắt, không nạp `chromadb`/`langchain`, tự lọc sạch nhiễu `"6DL" -> "Sai"`).
    """
    try:
        from student_module.config import load_config
        from student_module.data_access.sgk_store import SGKStore
        from student_module.schemas.normalizer import clean_sgk_ocr_artifacts

        cfg = load_config(repo_root=CORE_AI_DIR)
        store = SGKStore(
            glossary_path=cfg.glossary_path,
            chroma_sqlite_path=cfg.chroma_sqlite_path,
        )
        chunks = store.get_lesson_sgk_chunks(lesson, limit=4)
        if chunks:
            return [
                {
                    "bai_hoc": str(ch.get("bai_hoc") or lesson),
                    "trang": str(ch.get("trang") or ""),
                    "content": clean_sgk_ocr_artifacts(str(ch.get("content") or "").strip()),
                }
                for ch in chunks
            ]
    except Exception:
        pass

    if not _ensure_core_loaded():
        return []
    try:
        from core.retriever import reentrant_vram_guard, retrieve_evidence_package
        from student_module.schemas.normalizer import clean_sgk_ocr_artifacts

        with _CORE_GPU_LOCK, reentrant_vram_guard():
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
                "content": clean_sgk_ocr_artifacts(str(ch.get("content") or "").strip()),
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

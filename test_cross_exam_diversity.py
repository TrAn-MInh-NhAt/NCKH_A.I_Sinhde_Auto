# -*- coding: utf-8 -*-
import os
import sys
import json
import time
import tempfile

sys.path.insert(0, ".")

import core.exam_assembler as exam_assembler
from core.exam_assembler import assemble_exam, export_exam_to_docx
from core.retriever import get_exam_matrix


def _verify_single_preset(preset: dict, recent_path: str) -> None:
    preset_id = preset.get("id", "UNKNOWN")
    preset_name = preset.get("ten_hien_thi", preset_id)
    preset_specs = preset.get("specs", [])
    point_overrides = preset.get("diem_theo_loai")
    expected_n = len(preset_specs)

    print("\n======================================================================")
    print(f"KIỂM THỬ PRESET: {preset_name} ({expected_n} câu - 10.0 điểm)")
    print("======================================================================")

    if os.path.exists(recent_path):
        os.remove(recent_path)

    # 1. SINH ĐỀ 1
    print(f"\n>>> ĐANG SINH MÃ ĐỀ 1 ({expected_n} CÂU - 10.0 ĐIỂM)...")
    t0 = time.time()
    exam_1 = assemble_exam(
        specs=preset_specs,
        enable_logging=False,
        use_neuro_symbolic=True,
        point_overrides=point_overrides,
    )
    t1_elapsed = round(time.time() - t0, 2)

    items_1 = exam_1.get("items", [])
    bp_1 = [it.get("blueprint_id", "") for it in items_1]
    lessons_1 = [it.get("bai_hoc", "") for it in items_1]
    print(
        f"[KẾT QUẢ ĐỀ 1] Số câu: {len(items_1)}/{expected_n} | Điểm: {exam_1.get('tong_diem')}đ | Thời gian: {t1_elapsed}s"
    )
    print(f"Blueprints Đề 1 ({len(bp_1)}): {bp_1}")
    print(f"Bài học Đề 1: {sorted(set(lessons_1))}")

    assert len(items_1) == expected_n, f"[{preset_id}] Đề 1 không đủ {expected_n} câu: {len(items_1)}"
    assert exam_1.get("tong_diem") == 10.0, f"[{preset_id}] Đề 1 không đạt 10.0đ: {exam_1.get('tong_diem')}"

    assert os.path.exists(recent_path), "recent_blueprints.json chưa được tạo!"
    with open(recent_path, "r", encoding="utf-8") as f:
        recent_data = json.load(f)
    recent_list_1 = recent_data.get("recent_blueprints", [])
    print(f"[RECENT_BLUEPRINTS] Đã lưu {len(recent_list_1)} ID sau Đề 1.")

    # Kiểm chứng xuất Word (.docx) kèm bảng đặc tả YCCĐ & phân rã a/b/c/d
    docx_bytes = export_exam_to_docx(
        exam_1,
        ten_ky_thi=preset.get("tieu_de_in", "ĐỀ KIỂM TRA CHỦ ĐỀ F"),
        thoi_gian=preset.get("thoi_gian", "45 phút"),
        include_answers=True,
    )
    assert isinstance(docx_bytes, (bytes, bytearray)) and len(docx_bytes) > 2000, (
        f"[{preset_id}] Xuất Word (.docx) thất bại hoặc rỗng!"
    )

    # 2. SINH ĐỀ 2
    print(f"\n>>> ĐANG SINH MÃ ĐỀ 2 ({expected_n} CÂU - 10.0 ĐIỂM)...")
    t0_2 = time.time()
    exam_2 = assemble_exam(
        specs=preset_specs,
        enable_logging=False,
        use_neuro_symbolic=True,
        point_overrides=point_overrides,
    )
    t2_elapsed = round(time.time() - t0_2, 2)

    items_2 = exam_2.get("items", [])
    bp_2 = [it.get("blueprint_id", "") for it in items_2]
    lessons_2 = [it.get("bai_hoc", "") for it in items_2]
    print(
        f"[KẾT QUẢ ĐỀ 2] Số câu: {len(items_2)}/{expected_n} | Điểm: {exam_2.get('tong_diem')}đ | Thời gian: {t2_elapsed}s"
    )
    print(f"Blueprints Đề 2 ({len(bp_2)}): {bp_2}")
    print(f"Bài học Đề 2: {sorted(set(lessons_2))}")

    assert len(items_2) == expected_n, f"[{preset_id}] Đề 2 không đủ {expected_n} câu: {len(items_2)}"
    assert exam_2.get("tong_diem") == 10.0, f"[{preset_id}] Đề 2 không đạt 10.0đ: {exam_2.get('tong_diem')}"

    # 3. ĐỐI CHIẾU ĐỘ TRÙNG LẶP BLUEPRINT GIỮA 2 ĐỀ
    overlap = set(bp_1) & set(bp_2)
    overlap_rate = len(overlap) / float(expected_n)
    print(
        f"\n--> [{preset_id}] ĐỐI CHIẾU TRÙNG LẶP: {len(overlap)}/{expected_n} câu trùng blueprint ({overlap_rate:.1%})"
    )
    if overlap:
        print(f"Các blueprint bị trùng: {overlap}")

    assert overlap_rate < 0.15, (
        f"[{preset_id}] Tỷ lệ trùng blueprint vượt quá 15%: {overlap_rate:.1%} ({len(overlap)} câu)"
    )

    # 4. KIỂM TRA LỜI GIẢI THÍCH, TRÍCH DẪN SGK & THỨ TỰ PHẦN CHUNG / ĐỊNH HƯỚNG (QĐ 764)
    prompt_leak_cues = ["chép nguyên văn", "bằng chứng sgk ở trên", "câu hỏi:", "bằng chứng sgk:"]

    for exam_idx, items in [(1, items_1), (2, items_2)]:
        if preset_id == "PRESET_3_TN_THPT_QD764":
            tf_tracks = [it.get("phan_nhanh") for it in items if it.get("loai_cau_hoi") == "TRUE_FALSE"]
            assert tf_tracks == [
                "PHAN_CHUNG",
                "PHAN_CHUNG",
                "DINH_HUONG_CS_ICT",
                "DINH_HUONG_CS_ICT",
            ], f"[{preset_id}] Đề {exam_idx}: Thứ tự Phần chung / Phần định hướng CS-ICT bị xáo trộn: {tf_tracks}"
        for i, it in enumerate(items, 1):
            q = it.get("question_json", {})
            loai = it.get("loai_cau_hoi")
            cite = str(q.get("trich_dan_sgk", "")).lower()

            for cue in prompt_leak_cues:
                assert cue not in cite, (
                    f"[{preset_id}] Đề {exam_idx} Câu {i}: Trích dẫn SGK còn sót prompt leak: '{cue}' trong '{cite}'"
                )

            if loai in ("MCQ", "SHORT_ANSWER"):
                gt = str(q.get("giai_thich", "")).strip()
                assert len(gt) >= 15, f"[{preset_id}] Đề {exam_idx} Câu {i}: Thiếu hoặc giải thích quá ngắn: '{gt}'"
            elif loai == "ESSAY_CODE":
                tc = q.get("tieu_chi_cham_diem", [])
                tc_str = " ".join(tc) if isinstance(tc, list) else str(tc)
                gt = str(q.get("giai_thich", "")).strip() or tc_str
                assert len(gt) >= 15, f"[{preset_id}] Đề {exam_idx} Câu {i}: Thiếu tiêu chí chấm/giải thích: '{gt}'"
            elif loai == "TRUE_FALSE":
                for k in ("a", "b", "c", "d"):
                    gt_k = str(q.get(k, {}).get("giai_thich", "")).strip()
                    assert len(gt_k) >= 15, f"[{preset_id}] Đề {exam_idx} Câu {i} ({k}): Thiếu giải thích ý {k}: '{gt_k}'"


def run_test():
    print("======================================================================")
    print("KIỂM THỬ TÍNH ĐA DẠNG XUYÊN ĐỀ TRÊN CẢ 3 CHUẨN KHẢO THÍ (CV 7991 / TT 22 / QĐ 764)")
    print("======================================================================")

    matrix = get_exam_matrix()
    presets = matrix.get("presets_ma_tran_10_diem", [])
    assert len(presets) >= 3, f"Kỳ vọng tối thiểu 3 Preset chuẩn pháp quy, thực tế có {len(presets)}"

    orig_recent_path = exam_assembler.RECENT_BLUEPRINTS_PATH
    with tempfile.TemporaryDirectory() as tmp_dir:
        isolated_recent_path = os.path.join(tmp_dir, "recent_blueprints.json")
        exam_assembler.RECENT_BLUEPRINTS_PATH = isolated_recent_path
        try:
            for preset in presets:
                _verify_single_preset(preset, isolated_recent_path)
        finally:
            exam_assembler.RECENT_BLUEPRINTS_PATH = orig_recent_path

    print("\n✅ TẤT CẢ 3 PRESET (CV 7991 45p / TT 22 15p / QĐ 764 TN THPT) ĐỀU ĐẠT 10.0Đ, OVERLAP < 15%, 0 PROMPT LEAKS & XUẤT DOCX HỢP LỆ!")
    print("✅ TEST THÀNH CÔNG VƯỢT MỨC MONG ĐỢI!")


if __name__ == "__main__":
    run_test()

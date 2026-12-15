# -*- coding: utf-8 -*-
"""
PoolBuildOracle (`pool_build_oracle.py` — AG-05 & AG-06):
Hệ thống sinh và kiểm chứng bộ ca kiểm thử thực thi (Executable Test-Suite Oracle)
cho toàn bộ 36 Blueprint `ESSAY_CODE` trong `core.symbolic_engine._build_registry()`.

ĐẢM BẢO:
1. Mỗi biến thể `ESSAY_CODE` có tối thiểu `2 visible_tests` + `>= 4 hidden_tests`
   (tổng `>= 6` ca kiểm thử phủ điển hình, giá trị biên, đột biến nhánh và chống hardcode).
2. Đầu ra chuẩn (`expected_stdout` / `expected_return`) được trích xuất bằng cách
   thực thi thật `dap_an_mau` qua `SubprocessSandbox` — tuyệt đối không tin `sandbox_stdout` đơn lẻ.
3. Kiểm chứng chéo (Cross-Verification): mọi bộ test sinh ra bắt buộc chấm `dap_an_mau` đạt
   `PASS (raw_score == 1.0)` VÀ đánh trượt mã giả mạo hardcode (`raw_score < 1.0`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

from student_module.sandbox.ast_gate import SecurityASTGate
from student_module.sandbox.auto_grader import AutoGrader
from student_module.sandbox.executor import SandboxExecutor, SubprocessSandbox
from student_module.schemas.models import CanonicalQuestion, TestCase


@dataclass(frozen=True)
class BlueprintOracleSpec:
    """Đặc tả sinh ca kiểm thử cho 1 Blueprint `ESSAY_CODE`."""

    blueprint_id: str
    bai_hoc: str
    grading_mode: str  # "legacy_var_override" | "function_call" | "stdin_stdout"
    entry_function: str = ""
    input_var_names: tuple[str, ...] = ()
    match_mode: str = "exact_trimmed"
    float_rel_tol: float = 1e-4
    float_abs_tol: float = 1e-5
    ast_rubric_checks: Mapping[str, Any] = field(default_factory=dict)
    build_inputs_fn: Optional[
        Callable[[Mapping[str, Any], random.Random], tuple[list[dict[str, Any]], list[dict[str, Any]]]]
    ] = None


def _extract_int_after(pattern: str, text: str, default: int) -> int:
    m = re.search(pattern, text)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return default
    return default


def _extract_target_char(code: str, yeu_cau: str) -> str:
    m = re.search(r"ch\s*==\s*['\"]([a-zA-Z0-9])['\"]", code)
    if m:
        return m.group(1).lower()
    m2 = re.search(r"kí tự\s*['\"]([a-zA-Z0-9])['\"]", yeu_cau)
    if m2:
        return m2.group(1).lower()
    return "a"


def _standardize_raw_pack_if_needed(raw_pack: dict[str, Any]) -> dict[str, Any]:
    """
    Chuẩn hóa nhẹ các blueprint nhúng hằng số trực tiếp hoặc thiếu mô tả biến đầu vào
    để học sinh có hợp đồng biến đầu vào rõ ràng 100% mà không chạm vào `core/`.
    """
    bp_id = str(raw_pack.get("blueprint_id", "")).strip().upper()
    q_json = raw_pack.get("question_json")
    if isinstance(q_json, Mapping):
        target_q = dict(q_json)
        wrapped = True
    else:
        target_q = dict(raw_pack)
        wrapped = False

    code = str(target_q.get("dap_an_mau") or "")
    tinh_huong = str(target_q.get("tinh_huong") or "")
    yeu_cau = str(target_q.get("yeu_cau_hoc_sinh") or "")

    if bp_id == "EC_WHILE_LIMIT":
        target_val = _extract_int_after(r"while\s+S\s*<=\s*(\d+)", code, 50)
        if "nguong" not in code:
            code = re.sub(
                r"while\s+S\s*<=\s*\d+\s*:",
                "while S <= nguong:",
                code,
                count=1,
            )
            code = f"nguong = {target_val}\n" + code
            target_q["dap_an_mau"] = code
        if "nguong" not in tinh_huong:
            tinh_huong = (
                f"{tinh_huong.rstrip('.')} (cho trước biến nguong = {target_val})."
            )
            target_q["tinh_huong"] = tinh_huong
        if "nguong" not in yeu_cau:
            yeu_cau = (
                "Viết chương trình Python dùng vòng lặp while với biến nguong đã cho "
                "để tìm và in ra giá trị k nhỏ nhất sao cho tổng 1 + 2 + ... + k vượt "
                "ngưỡng nguong, cùng với tổng tích lũy đạt được."
            )
            target_q["yeu_cau_hoc_sinh"] = yeu_cau

    elif bp_id == "EC_BANK_INTEREST":
        if "von" not in yeu_cau or "lai_suat" not in yeu_cau:
            target_q["yeu_cau_hoc_sinh"] = (
                f"{yeu_cau.rstrip('.')} (sử dụng hai biến cho trước von và lai_suat)."
            )

    elif bp_id == "EC_SAFE_DIV_DEBUG":
        if "Khong chia duoc cho 0" not in yeu_cau:
            target_q["yeu_cau_hoc_sinh"] = (
                "Viết chương trình Python sử dụng danh sách ds và biến so_chia đã cho: "
                "kiểm tra nếu so_chia != 0 thì tính và in ra sum(ds) / so_chia, "
                "ngược lại in ra 'Khong chia duoc cho 0'."
            )

    out = dict(raw_pack)
    if wrapped:
        out["question_json"] = target_q
    else:
        out.update(target_q)
    return out


# ==============================================================================
# HÀM SINH THAM SỐ (2 VISIBLE + >= 4 HIDDEN) CHO TOÀN BỘ 36 BLUEPRINT ESSAY_CODE
# ==============================================================================

def _gen_bmi(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"can_nang": 55, "chieu_cao": 1.65}},   # Binh_Thuong
        {"var_overrides": {"can_nang": 45, "chieu_cao": 1.70}},   # Gay
    ]
    hid = [
        {"var_overrides": {"can_nang": 80, "chieu_cao": 1.70}},   # Thua_Can
        {"var_overrides": {"can_nang": 100.0, "chieu_cao": 2.0}},  # Bien chinh xac nhi phan 25.0 -> Thua_Can
        {"var_overrides": {"can_nang": 74.0, "chieu_cao": 2.0}},   # Bien chinh xac nhi phan 18.5 -> Binh_Thuong
        {"var_overrides": {"can_nang": rng.randint(46, 85), "chieu_cao": rng.choice([1.50, 1.60, 1.75])}},
    ]
    return vis, hid


def _gen_electricity_bill(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"so_kwh": 60}},
        {"var_overrides": {"so_kwh": 35}},
    ]
    hid = [
        {"var_overrides": {"so_kwh": 0}},
        {"var_overrides": {"so_kwh": 50}},   # Bien <= 50
        {"var_overrides": {"so_kwh": 51}},   # Bien > 50
        {"var_overrides": {"so_kwh": 95 + rng.randint(1, 45)}},
    ]
    return vis, hid


def _gen_water_bill(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"m3": 15}},
        {"var_overrides": {"m3": 8}},
    ]
    hid = [
        {"var_overrides": {"m3": 10}},   # Bien bac 1
        {"var_overrides": {"m3": 20}},   # Bien bac 2
        {"var_overrides": {"m3": 21}},   # Bien bac 3
        {"var_overrides": {"m3": 25 + rng.randint(2, 18)}},
    ]
    return vis, hid


def _gen_grade_class(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"dtb": 8.4}},
        {"var_overrides": {"dtb": 7.0}},
    ]
    hid = [
        {"var_overrides": {"dtb": 8.0}},   # Bien Gioi
        {"var_overrides": {"dtb": 6.5}},   # Bien Kha
        {"var_overrides": {"dtb": 5.0}},   # Bien Trung_Binh
        {"var_overrides": {"dtb": round(rng.uniform(3.2, 4.9), 1)}},  # Chua_Dat
    ]
    return vis, hid


def _gen_triangle_check(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"a": 3, "b": 4, "c": 5}},
        {"var_overrides": {"a": 2, "b": 3, "c": 7}},
    ]
    k = rng.randint(4, 9)
    hid = [
        {"var_overrides": {"a": 1, "b": 2, "c": 3}},   # Suy bien a + b == c -> Khong_Hop_Le
        {"var_overrides": {"a": 10, "b": 4, "c": 5}},  # Suy bien a > b + c -> Khong_Hop_Le
        {"var_overrides": {"a": 5, "b": 12, "c": 13}},
        {"var_overrides": {"a": k, "b": k + 1, "c": k + 2}},
    ]
    return vis, hid


def _gen_leap_year(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"nam": 2024}},
        {"var_overrides": {"nam": 2025}},
    ]
    hid = [
        {"var_overrides": {"nam": 2000}},  # Chia het 400 -> Nam_Nhuan
        {"var_overrides": {"nam": 1900}},  # Chia het 100 nhung khong 400 -> Nam_Thuong
        {"var_overrides": {"nam": 2100}},  # Nam_Thuong
        {"var_overrides": {"nam": 2028 + 4 * rng.randint(1, 6)}},  # Nam_Nhuan
    ]
    return vis, hid


def _gen_taxi_fare(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"km": 5}},
        {"var_overrides": {"km": 12}},
    ]
    hid = [
        {"var_overrides": {"km": 1}},    # Bien <= 1
        {"var_overrides": {"km": 10}},   # Bien <= 10
        {"var_overrides": {"km": 11}},   # Bien > 10
        {"var_overrides": {"km": 16 + rng.randint(1, 14)}},
    ]
    return vis, hid


def _gen_perfect_squares(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [4, 10, 9, 15, 16, 20]}},
        {"var_overrides": {"ds": [2, 3, 5, 7, 11]}},
    ]
    extra_sq = rng.choice([25, 36, 49, 64, 81])
    hid = [
        {"var_overrides": {"ds": [1]}},
        {"var_overrides": {"ds": [0, 1, 4, 25, 100]}},
        {"var_overrides": {"ds": [8, 12, 18, 24, 32]}},
        {"var_overrides": {"ds": [extra_sq, extra_sq + 2, 9, 49, 50]}},
    ]
    return vis, hid


def _gen_while_limit(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"nguong": 50}},
        {"var_overrides": {"nguong": 15}},
    ]
    hid = [
        {"var_overrides": {"nguong": 1}},    # Bien S=1<=1 -> tiep tuc S=3, k-1=2
        {"var_overrides": {"nguong": 10}},   # Bien 1+2+3+4=10 <= 10 -> S=15, k-1=5
        {"var_overrides": {"nguong": 100}},
        {"var_overrides": {"nguong": 60 + rng.randint(5, 80)}},
    ]
    return vis, hid


def _gen_bank_interest(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"von": 10_000_000, "lai_suat": 0.05}},
        {"var_overrides": {"von": 20_000_000, "lai_suat": 0.06}},
    ]
    hid = [
        {"var_overrides": {"von": 5_000_000, "lai_suat": 0.0}},
        {"var_overrides": {"von": 15_000_000, "lai_suat": 0.12}},
        {"var_overrides": {"von": 30_000_000, "lai_suat": 0.045}},
        {"var_overrides": {"von": rng.randint(8, 25) * 1_000_000, "lai_suat": 0.05}},
    ]
    return vis, hid


def _gen_avg_score(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"diem": [7, 8, 9, 8, 10]}},
        {"var_overrides": {"diem": [6, 7, 8]}},
    ]
    hid = [
        {"var_overrides": {"diem": [9]}},
        {"var_overrides": {"diem": [7, 7, 8]}},  # 22/3 = 7.33
        {"var_overrides": {"diem": [5, 6, 9, 10, 8, 7]}},
        {"var_overrides": {"diem": [rng.randint(5, 10) for _ in range(5)]}},
    ]
    return vis, hid


def _gen_temp_filter(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"nhiet_do": [28, 31, 33, 29, 35]}},
        {"var_overrides": {"nhiet_do": [25, 27, 30, 29]}},  # Bien 30 khong vuot
    ]
    hid = [
        {"var_overrides": {"nhiet_do": [30, 30, 30]}},      # 0 ngay > 30
        {"var_overrides": {"nhiet_do": [31, 32, 36, 40]}},  # Tat ca > 30
        {"var_overrides": {"nhiet_do": [30, 31]}},
        {"var_overrides": {"nhiet_do": [rng.randint(27, 36) for _ in range(6)]}},
    ]
    return vis, hid


def _gen_max_value(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"A": [15, 42, 8, 91, 56]}},
        {"var_overrides": {"A": [23, 11, 19, 7]}},
    ]
    hid = [
        {"var_overrides": {"A": [-15, -4, -29, -8]}},  # Bat loi khoi tao max_val = 0
        {"var_overrides": {"A": [37]}},                # Danh sach 1 phan tu
        {"var_overrides": {"A": [5, 12, 18, 99]}},     # Max o cuoi
        {"var_overrides": {"A": [rng.randint(-20, 120) for _ in range(6)]}},
    ]
    return vis, hid


def _gen_second_largest(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [65, 80, 95, 70, 88]}},
        {"var_overrides": {"ds": [10, 30, 20]}},
    ]
    base = rng.randint(40, 70)
    hid = [
        {"var_overrides": {"ds": [95, 95, 88, 70]}},   # Co phan tu max trung nhau
        {"var_overrides": {"ds": [12, 45]}},           # 2 phan tu khac nhau
        {"var_overrides": {"ds": [-10, -3, -7, -3]}},  # So am + trung max
        {"var_overrides": {"ds": [base, base + 15, base + 5, base + 22]}},
    ]
    return vis, hid


def _gen_filter_revenue(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"doanh_so": [2500, 3200, 4100, 1800, 3000]}},
        {"var_overrides": {"doanh_so": [1500, 2200, 2999]}},
    ]
    hid = [
        {"var_overrides": {"doanh_so": [3000]}},                   # Bien >= 3000 -> 1
        {"var_overrides": {"doanh_so": [2999, 3000, 3001]}},       # Bien sat nguong
        {"var_overrides": {"doanh_so": [3500, 4200, 5000, 6100]}},
        {"var_overrides": {"doanh_so": [rng.randint(20, 50) * 100 for _ in range(6)]}},
    ]
    return vis, hid


def _gen_even_idx_sum(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [10, 25, 30, 45, 50, 65]}},
        {"var_overrides": {"ds": [5, 100, 7]}},
    ]
    hid = [
        {"var_overrides": {"ds": [42]}},                  # 1 phan tu chi so 0
        {"var_overrides": {"ds": [2, 99, 4, 88]}},        # Do dai chan
        {"var_overrides": {"ds": [-5, 10, 15, 20, -3]}},  # Co so am + do dai le
        {"var_overrides": {"ds": [rng.randint(1, 30) for _ in range(6)]}},
    ]
    return vis, hid


def _gen_first_neg_idx(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [8, 14, -5, 11]}},
        {"var_overrides": {"ds": [3, 7, 12]}},
    ]
    hid = [
        {"var_overrides": {"ds": [-9, 4, -2]}},        # So am ngay chi so 0 + nhieu so am (kiem tra break)
        {"var_overrides": {"ds": [0, 5, 0, -1]}},      # 0 khong phai so am, am o cuoi
        {"var_overrides": {"ds": [1, -4, -8, -12]}},   # Phai dung o index 1
        {"var_overrides": {"ds": [rng.randint(1, 9), rng.randint(2, 9), -rng.randint(1, 9), 5]}},
    ]
    return vis, hid


def _gen_is_sorted_asc(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [2, 5, 8, 12, 19]}},
        {"var_overrides": {"ds": [3, 9, 4, 15, 8]}},
    ]
    start = rng.randint(1, 15)
    hid = [
        {"var_overrides": {"ds": [7]}},                  # 1 phan tu -> Tang_Dan
        {"var_overrides": {"ds": [2, 5, 5, 10]}},        # Phan tu bang nhau -> khong giam -> Tang_Dan
        {"var_overrides": {"ds": [1, 4, 8, 12, 11]}},    # Giam o cap cuoi cung
        {"var_overrides": {"ds": [start, start + 3, start + 7, start + 12]}},
    ]
    return vis, hid


def _gen_even_odd_split(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [4, 7, 12, 15, 18, 23]}},
        {"var_overrides": {"ds": [1, 3, 5, 9]}},
    ]
    hid = [
        {"var_overrides": {"ds": [0, 2, 4, 6]}},        # Co so 0 chan
        {"var_overrides": {"ds": [-4, 3, 10, -7]}},     # Co so nguyen am
        {"var_overrides": {"ds": [11, 22]}},
        {"var_overrides": {"ds": [rng.randint(1, 40) for _ in range(6)]}},
    ]
    return vis, hid


def _gen_even_odd_list_split(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [3, 8, 12, 17, 20, 25]}},
        {"var_overrides": {"ds": [2, 4, 6]}},
    ]
    hid = [
        {"var_overrides": {"ds": [1, 5, 9]}},           # chan rong []
        {"var_overrides": {"ds": [0, -3, 14, -8, 7]}},  # 0 va so am
        {"var_overrides": {"ds": [99]}},
        {"var_overrides": {"ds": [rng.randint(1, 50) for _ in range(5)]}},
    ]
    return vis, hid


def _gen_count_max_freq(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [10, 8, 10, 7, 9, 10]}},
        {"var_overrides": {"ds": [5, 9, 6, 8]}},
    ]
    top = rng.randint(11, 25)
    hid = [
        {"var_overrides": {"ds": [7, 7, 7, 7]}},        # Tat ca bang nhau
        {"var_overrides": {"ds": [-5, -2, -8, -2]}},    # So am
        {"var_overrides": {"ds": [15]}},                # 1 phan tu
        {"var_overrides": {"ds": [top, top - 3, top, top - 1, top]}},
    ]
    return vis, hid


def _gen_count_char(ctx: Mapping[str, Any], rng: random.Random):
    ch = _extract_target_char(
        str(ctx.get("dap_an_mau", "")),
        str(ctx.get("yeu_cau_hoc_sinh", "")),
    )
    up = ch.upper()
    other = "z" if ch != "z" else "x"
    vis = [
        {"var_overrides": {"s": f"Hoc sinh {up}{ch} {ch}n"}},
        {"var_overrides": {"s": f"{other * 5} 123"}},
    ]
    rep = rng.randint(2, 5)
    hid = [
        {"var_overrides": {"s": ""}},
        {"var_overrides": {"s": f"{up}{up}{ch}"}},                  # Kiem tra khong phan biet hoa thuong
        {"var_overrides": {"s": f"Python_{ch}_Tin10_{up}_KNTT"}},
        {"var_overrides": {"s": " ".join([f"{up}bc{ch}"] * rep)}},
    ]
    return vis, hid


def _gen_count_vowels(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"s": "Hoc lap trinh Python"}},
        {"var_overrides": {"s": "AEIOU aeiou"}},
    ]
    n_rep = rng.randint(2, 4)
    hid = [
        {"var_overrides": {"s": "BCDFGH 2026"}},   # 0 nguyen am
        {"var_overrides": {"s": ""}},              # Xau rong
        {"var_overrides": {"s": "Tin Hoc 10 Ket Noi Tri Thuc"}},
        {"var_overrides": {"s": "Python AI " * n_rep}},
    ]
    return vis, hid


def _gen_rev_string(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"s": "DaNang2026"}},
        {"var_overrides": {"s": "Python"}},
    ]
    suffix = rng.randint(100, 999)
    hid = [
        {"var_overrides": {"s": "A"}},             # 1 ky tu
        {"var_overrides": {"s": ""}},              # Xau rong
        {"var_overrides": {"s": "abca"}},
        {"var_overrides": {"s": f"TinHoc{suffix}"}},
    ]
    return vis, hid


def _gen_norm_fullname(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ho_ten": "  tin   hoc   muoi  "}},
        {"var_overrides": {"ho_ten": "kET   nOi  tRI   tHuC"}},
    ]
    idx = rng.randint(1, 9)
    hid = [
        {"var_overrides": {"ho_ten": "   PYTHON   "}},
        {"var_overrides": {"ho_ten": "lap   trinh   co   ban"}},
        {"var_overrides": {"ho_ten": "  khoa  HOC   may   TINH  "}},
        {"var_overrides": {"ho_ten": f"  bai   tap   so{idx}  "}},
    ]
    return vis, hid


def _gen_func_rect(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"call_args": [6, 4]},
        {"call_args": [5, 3]},
    ]
    d = rng.randint(7, 15)
    r = rng.randint(2, 9)
    hid = [
        {"call_args": [1, 1]},
        {"call_args": [10, 2]},
        {"call_args": [8, 8]},
        {"call_args": [d, r]},
    ]
    return vis, hid


def _gen_func_password(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"call_args": ["Admin2026"]},
        {"call_args": ["Tin10"]},
    ]
    extra = "K" * rng.randint(8, 12)
    hid = [
        {"call_args": ["1234567"]},    # Bien 7 -> False
        {"call_args": ["12345678"]},   # Bien 8 -> True
        {"call_args": [""]},           # Rong -> False
        {"call_args": [extra]},
    ]
    return vis, hid


def _gen_func_prime(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"call_args": [7]},
        {"call_args": [9]},
    ]
    prime_cand = rng.choice([13, 17, 19, 23, 29, 31])
    hid = [
        {"call_args": [1]},            # Bien 1 -> False
        {"call_args": [2]},            # So nguyen to chan duy nhat -> True
        {"call_args": [0]},            # Bien <= 0 -> False
        {"call_args": [25]},           # Binh phuong so nguyen to (bat loi range thieu +1) -> False
        {"call_args": [prime_cand]},
    ]
    return vis, hid


def _gen_circle_area(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"call_args": [3]},
        {"call_args": [5]},
    ]
    r_rand = rng.randint(4, 12)
    hid = [
        {"call_args": [1]},
        {"call_args": [0]},
        {"call_args": [10]},
        {"call_args": [r_rand]},
    ]
    return vis, hid


def _gen_is_perfect_num(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"call_args": [6]},
        {"call_args": [12]},
    ]
    non_perf = rng.choice([14, 18, 20, 24, 30])
    hid = [
        {"call_args": [28]},           # True
        {"call_args": [1]},            # Bien 1 -> False
        {"call_args": [496]},          # True
        {"call_args": [non_perf]},     # False
    ]
    return vis, hid


def _gen_password_strength(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"call_args": ["Python2026"]},
        {"call_args": ["admin"]},
    ]
    num_suf = rng.randint(10, 99)
    hid = [
        {"call_args": ["abcdefgh"]},       # Du 8 ky tu nhung khong co so -> False
        {"call_args": ["12345678"]},       # Du 8 ky tu nhung khong co chu -> False
        {"call_args": ["Abc1234"]},        # Co ca chu va so nhung 7 ky tu -> False
        {"call_args": [f"TinHoc{num_suf}"]},  # Du 8 ky tu + chu + so -> True
    ]
    return vis, hid


def _gen_safe_div_debug(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [12, 18, 24, 30], "so_chia": 2}},
        {"var_overrides": {"ds": [10, 20, 30], "so_chia": 0}},
    ]
    v = rng.randint(4, 15) * 2
    hid = [
        {"var_overrides": {"ds": [0, 0, 0], "so_chia": 5}},
        {"var_overrides": {"ds": [15, 25], "so_chia": 0}},
        {"var_overrides": {"ds": [9, 6, 12], "so_chia": 3}},
        {"var_overrides": {"ds": [v, v + 4, v + 8], "so_chia": 4}},
    ]
    return vis, hid


def _gen_min_div5(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"ds": [10, 15, 7, 25, 33, 40]}},
        {"var_overrides": {"ds": [12, 8, 21, 5]}},
    ]
    m_val = rng.randint(1, 6) * 5
    hid = [
        {"var_overrides": {"ds": [3, 7, 11, 14]}},        # 0 so chia het cho 5
        {"var_overrides": {"ds": [-15, 0, 10, 4]}},       # Co 0 va so am chia het cho 5
        {"var_overrides": {"ds": [25]}},                  # 1 phan tu
        {"var_overrides": {"ds": [m_val, m_val + 3, m_val + 10, 2]}},
    ]
    return vis, hid


def _gen_str_digits(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"s": "HS2026_K10A1"}},
        {"var_overrides": {"s": "PYTHON_KNTT"}},
    ]
    n_digits = rng.randint(3, 7)
    hid = [
        {"var_overrides": {"s": ""}},
        {"var_overrides": {"s": "0123456789"}},
        {"var_overrides": {"s": "Tin10_Bai31"}},
        {"var_overrides": {"s": "ID_" + ("8" * n_digits)}},
    ]
    return vis, hid


def _gen_words_longer(ctx: Mapping[str, Any], rng: random.Random):
    k_val = _extract_int_after(r"\bk\s*=\s*(\d+)", str(ctx.get("dap_an_mau", "")), 4)
    short_w = "a" * max(1, k_val - 1)
    exact_w = "b" * k_val
    long_w = "c" * (k_val + 2)
    vis = [
        {"var_overrides": {"cau": "Lap trinh Python giup hoc sinh ren luyen"}},
        {"var_overrides": {"cau": f"{short_w} {exact_w} {long_w}"}},
    ]
    rep = rng.randint(2, 5)
    hid = [
        {"var_overrides": {"cau": f"{exact_w} {exact_w}"}},       # Bien len == k -> 0
        {"var_overrides": {"cau": ""}},                           # Cau rong -> 0
        {"var_overrides": {"cau": " ".join([long_w] * 4)}},       # Tat ca > k -> 4
        {"var_overrides": {"cau": " ".join([long_w] * rep + [short_w])}},
    ]
    return vis, hid


def _gen_keyword_freq(ctx: Mapping[str, Any], rng: random.Random):
    vis = [
        {"var_overrides": {"van_ban": "Hoc Python rat vui. python la ngon ngu pho bien."}},
        {"var_overrides": {"van_ban": "Tin hoc lop 10 Ket noi tri thuc."}},
    ]
    rep = rng.randint(2, 4)
    hid = [
        {"var_overrides": {"van_ban": ""}},
        {"var_overrides": {"van_ban": "PYTHON python! Python,"}},
        {"var_overrides": {"van_ban": "Lap trinh py va thon khac python"}},
        {"var_overrides": {"van_ban": " ".join(["Python"] * rep + ["Tin10"])}},
    ]
    return vis, hid


BLUEPRINT_ORACLE_SPECS: dict[str, BlueprintOracleSpec] = {
    "EC_BMI_CALC": BlueprintOracleSpec(
        blueprint_id="EC_BMI_CALC",
        bai_hoc="Bài 18",
        grading_mode="legacy_var_override",
        input_var_names=("can_nang", "chieu_cao"),
        ast_rubric_checks={"require_branch": True},
        build_inputs_fn=_gen_bmi,
    ),
    "EC_ELECTRICITY_BILL": BlueprintOracleSpec(
        blueprint_id="EC_ELECTRICITY_BILL",
        bai_hoc="Bài 19",
        grading_mode="legacy_var_override",
        input_var_names=("so_kwh",),
        ast_rubric_checks={"require_branch": True},
        build_inputs_fn=_gen_electricity_bill,
    ),
    "EC_WATER_BILL": BlueprintOracleSpec(
        blueprint_id="EC_WATER_BILL",
        bai_hoc="Bài 19",
        grading_mode="legacy_var_override",
        input_var_names=("m3",),
        ast_rubric_checks={"require_branch": True},
        build_inputs_fn=_gen_water_bill,
    ),
    "EC_GRADE_CLASS": BlueprintOracleSpec(
        blueprint_id="EC_GRADE_CLASS",
        bai_hoc="Bài 19",
        grading_mode="legacy_var_override",
        input_var_names=("dtb",),
        ast_rubric_checks={"require_branch": True},
        build_inputs_fn=_gen_grade_class,
    ),
    "EC_TRIANGLE_CHECK": BlueprintOracleSpec(
        blueprint_id="EC_TRIANGLE_CHECK",
        bai_hoc="Bài 19",
        grading_mode="legacy_var_override",
        input_var_names=("a", "b", "c"),
        ast_rubric_checks={"require_branch": True},
        build_inputs_fn=_gen_triangle_check,
    ),
    "EC_LEAP_YEAR": BlueprintOracleSpec(
        blueprint_id="EC_LEAP_YEAR",
        bai_hoc="Bài 19",
        grading_mode="legacy_var_override",
        input_var_names=("nam",),
        ast_rubric_checks={"require_branch": True},
        build_inputs_fn=_gen_leap_year,
    ),
    "EC_TAXI_FARE": BlueprintOracleSpec(
        blueprint_id="EC_TAXI_FARE",
        bai_hoc="Bài 19",
        grading_mode="legacy_var_override",
        input_var_names=("km",),
        ast_rubric_checks={"require_branch": True},
        build_inputs_fn=_gen_taxi_fare,
    ),
    "EC_PERFECT_SQUARES": BlueprintOracleSpec(
        blueprint_id="EC_PERFECT_SQUARES",
        bai_hoc="Bài 20",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_perfect_squares,
    ),
    "EC_WHILE_LIMIT": BlueprintOracleSpec(
        blueprint_id="EC_WHILE_LIMIT",
        bai_hoc="Bài 21",
        grading_mode="legacy_var_override",
        input_var_names=("nguong",),
        ast_rubric_checks={"require_while": True},
        build_inputs_fn=_gen_while_limit,
    ),
    "EC_BANK_INTEREST": BlueprintOracleSpec(
        blueprint_id="EC_BANK_INTEREST",
        bai_hoc="Bài 21",
        grading_mode="legacy_var_override",
        input_var_names=("von", "lai_suat"),
        ast_rubric_checks={"require_while": True},
        build_inputs_fn=_gen_bank_interest,
    ),
    "EC_AVG_SCORE": BlueprintOracleSpec(
        blueprint_id="EC_AVG_SCORE",
        bai_hoc="Bài 22",
        grading_mode="legacy_var_override",
        input_var_names=("diem",),
        float_abs_tol=1e-2,
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_avg_score,
    ),
    "EC_TEMP_FILTER": BlueprintOracleSpec(
        blueprint_id="EC_TEMP_FILTER",
        bai_hoc="Bài 22",
        grading_mode="legacy_var_override",
        input_var_names=("nhiet_do",),
        ast_rubric_checks={"require_loop": True, "require_branch": True},
        build_inputs_fn=_gen_temp_filter,
    ),
    "EC_MAX_VALUE": BlueprintOracleSpec(
        blueprint_id="EC_MAX_VALUE",
        bai_hoc="Bài 22",
        grading_mode="legacy_var_override",
        input_var_names=("A",),
        ast_rubric_checks={"require_loop": True, "forbidden_calls": ["max"]},
        build_inputs_fn=_gen_max_value,
    ),
    "EC_SECOND_LARGEST": BlueprintOracleSpec(
        blueprint_id="EC_SECOND_LARGEST",
        bai_hoc="Bài 22",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        build_inputs_fn=_gen_second_largest,
    ),
    "EC_FILTER_REVENUE": BlueprintOracleSpec(
        blueprint_id="EC_FILTER_REVENUE",
        bai_hoc="Bài 22",
        grading_mode="legacy_var_override",
        input_var_names=("doanh_so",),
        ast_rubric_checks={"require_loop": True, "require_branch": True},
        build_inputs_fn=_gen_filter_revenue,
    ),
    "EC_EVEN_IDX_SUM": BlueprintOracleSpec(
        blueprint_id="EC_EVEN_IDX_SUM",
        bai_hoc="Bài 22",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_even_idx_sum,
    ),
    "EC_FIRST_NEG_IDX": BlueprintOracleSpec(
        blueprint_id="EC_FIRST_NEG_IDX",
        bai_hoc="Bài 22",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        ast_rubric_checks={"require_loop": True, "require_branch": True},
        build_inputs_fn=_gen_first_neg_idx,
    ),
    "EC_IS_SORTED_ASC": BlueprintOracleSpec(
        blueprint_id="EC_IS_SORTED_ASC",
        bai_hoc="Bài 22",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        ast_rubric_checks={"require_loop": True, "require_branch": True},
        build_inputs_fn=_gen_is_sorted_asc,
    ),
    "EC_EVEN_ODD_SPLIT": BlueprintOracleSpec(
        blueprint_id="EC_EVEN_ODD_SPLIT",
        bai_hoc="Bài 23",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_even_odd_split,
    ),
    "EC_EVEN_ODD_LIST_SPLIT": BlueprintOracleSpec(
        blueprint_id="EC_EVEN_ODD_LIST_SPLIT",
        bai_hoc="Bài 23",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_even_odd_list_split,
    ),
    "EC_COUNT_MAX_FREQ": BlueprintOracleSpec(
        blueprint_id="EC_COUNT_MAX_FREQ",
        bai_hoc="Bài 23",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        build_inputs_fn=_gen_count_max_freq,
    ),
    "EC_COUNT_CHAR": BlueprintOracleSpec(
        blueprint_id="EC_COUNT_CHAR",
        bai_hoc="Bài 24",
        grading_mode="legacy_var_override",
        input_var_names=("s",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_count_char,
    ),
    "EC_COUNT_VOWELS": BlueprintOracleSpec(
        blueprint_id="EC_COUNT_VOWELS",
        bai_hoc="Bài 24",
        grading_mode="legacy_var_override",
        input_var_names=("s",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_count_vowels,
    ),
    "EC_REV_STRING": BlueprintOracleSpec(
        blueprint_id="EC_REV_STRING",
        bai_hoc="Bài 24",
        grading_mode="legacy_var_override",
        input_var_names=("s",),
        ast_rubric_checks={
            "require_loop": True,
            "forbidden_calls": ["reversed"],
            "forbid_neg_step_slice": True,
        },
        build_inputs_fn=_gen_rev_string,
    ),
    "EC_NORM_FULLNAME": BlueprintOracleSpec(
        blueprint_id="EC_NORM_FULLNAME",
        bai_hoc="Bài 25",
        grading_mode="legacy_var_override",
        input_var_names=("ho_ten",),
        build_inputs_fn=_gen_norm_fullname,
    ),
    "EC_FUNC_RECT": BlueprintOracleSpec(
        blueprint_id="EC_FUNC_RECT",
        bai_hoc="Bài 26",
        grading_mode="function_call",
        entry_function="tinh_hcn",
        ast_rubric_checks={
            "require_def": True,
            "required_functions": ["tinh_hcn"],
            "expected_arg_count": 2,
            "require_return": True,
        },
        build_inputs_fn=_gen_func_rect,
    ),
    "EC_FUNC_PASSWORD": BlueprintOracleSpec(
        blueprint_id="EC_FUNC_PASSWORD",
        bai_hoc="Bài 26",
        grading_mode="function_call",
        entry_function="kiem_tra_mat_khau",
        ast_rubric_checks={
            "require_def": True,
            "required_functions": ["kiem_tra_mat_khau"],
            "expected_arg_count": 1,
            "require_return": True,
        },
        build_inputs_fn=_gen_func_password,
    ),
    "EC_FUNC_PRIME": BlueprintOracleSpec(
        blueprint_id="EC_FUNC_PRIME",
        bai_hoc="Bài 26",
        grading_mode="function_call",
        entry_function="la_so_nguyen_to",
        ast_rubric_checks={
            "require_def": True,
            "required_functions": ["la_so_nguyen_to"],
            "expected_arg_count": 1,
            "require_return": True,
        },
        build_inputs_fn=_gen_func_prime,
    ),
    "EC_CIRCLE_AREA": BlueprintOracleSpec(
        blueprint_id="EC_CIRCLE_AREA",
        bai_hoc="Bài 26",
        grading_mode="function_call",
        entry_function="hinh_tron",
        float_abs_tol=1e-2,
        ast_rubric_checks={
            "require_def": True,
            "required_functions": ["hinh_tron"],
            "expected_arg_count": 1,
            "require_return": True,
        },
        build_inputs_fn=_gen_circle_area,
    ),
    "EC_IS_PERFECT_NUM": BlueprintOracleSpec(
        blueprint_id="EC_IS_PERFECT_NUM",
        bai_hoc="Bài 26",
        grading_mode="function_call",
        entry_function="la_so_hoan_hao",
        ast_rubric_checks={
            "require_def": True,
            "required_functions": ["la_so_hoan_hao"],
            "expected_arg_count": 1,
            "require_return": True,
        },
        build_inputs_fn=_gen_is_perfect_num,
    ),
    "EC_PASSWORD_STRENGTH": BlueprintOracleSpec(
        blueprint_id="EC_PASSWORD_STRENGTH",
        bai_hoc="Bài 27",
        grading_mode="function_call",
        entry_function="kiem_tra_mat_khau",
        ast_rubric_checks={
            "require_def": True,
            "required_functions": ["kiem_tra_mat_khau"],
            "expected_arg_count": 1,
            "require_return": True,
        },
        build_inputs_fn=_gen_password_strength,
    ),
    "EC_SAFE_DIV_DEBUG": BlueprintOracleSpec(
        blueprint_id="EC_SAFE_DIV_DEBUG",
        bai_hoc="Bài 29",
        grading_mode="legacy_var_override",
        input_var_names=("ds", "so_chia"),
        ast_rubric_checks={"require_branch": True},
        build_inputs_fn=_gen_safe_div_debug,
    ),
    "EC_MIN_DIV5": BlueprintOracleSpec(
        blueprint_id="EC_MIN_DIV5",
        bai_hoc="Bài 31",
        grading_mode="legacy_var_override",
        input_var_names=("ds",),
        ast_rubric_checks={"require_loop": True, "require_branch": True},
        build_inputs_fn=_gen_min_div5,
    ),
    "EC_STR_DIGITS": BlueprintOracleSpec(
        blueprint_id="EC_STR_DIGITS",
        bai_hoc="Bài 31",
        grading_mode="legacy_var_override",
        input_var_names=("s",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_str_digits,
    ),
    "EC_WORDS_LONGER": BlueprintOracleSpec(
        blueprint_id="EC_WORDS_LONGER",
        bai_hoc="Bài 31",
        grading_mode="legacy_var_override",
        input_var_names=("cau",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_words_longer,
    ),
    "EC_KEYWORD_FREQ": BlueprintOracleSpec(
        blueprint_id="EC_KEYWORD_FREQ",
        bai_hoc="Bài 32",
        grading_mode="legacy_var_override",
        input_var_names=("van_ban",),
        ast_rubric_checks={"require_loop": True},
        build_inputs_fn=_gen_keyword_freq,
    ),
}


class PoolBuildOracle:
    """
    Trình tạo và kiểm chứng Oracle ca kiểm thử thực thi cho 36 Blueprint `ESSAY_CODE`.
    """

    def __init__(
        self,
        sandbox: Optional[SandboxExecutor] = None,
        ast_gate: Optional[SecurityASTGate] = None,
    ) -> None:
        self.ast_gate = ast_gate or SecurityASTGate()
        self.sandbox = sandbox or SubprocessSandbox(ast_gate=self.ast_gate)
        self.grader = AutoGrader(sandbox=self.sandbox, ast_gate=self.ast_gate)

    @staticmethod
    def supports_blueprint(blueprint_id: str) -> bool:
        return str(blueprint_id or "").strip().upper() in BLUEPRINT_ORACLE_SPECS

    def build_tests_for_raw_pack(
        self,
        raw_pack: Mapping[str, Any],
        *,
        seed: Optional[int] = None,
    ) -> dict[str, Any]:
        """
        Nhận 1 gói câu hỏi thô từ `core.symbolic_engine`, chạy `dap_an_mau` qua
        `SubprocessSandbox` trên `2 visible + >= 4 hidden` bộ tham số để thu chân lý
        đầu ra thực tế, và trả về bản sao `raw_pack` đã gắn đầy đủ `visible_tests`,
        `hidden_tests`, `grading_mode`, `entry_function`, `input_var_names`, `ast_rubric_checks`.
        """
        standardized = _standardize_raw_pack_if_needed(dict(raw_pack))
        q_json = standardized.get("question_json")
        if not isinstance(q_json, Mapping):
            q_json = standardized

        bp_id = str(
            standardized.get("blueprint_id") or q_json.get("blueprint_id") or ""
        ).strip().upper()
        spec = BLUEPRINT_ORACLE_SPECS.get(bp_id)
        if spec is None or spec.build_inputs_fn is None:
            raise KeyError(f"Blueprint '{bp_id}' chưa có trong BLUEPRINT_ORACLE_SPECS.")

        dap_an_mau = str(q_json.get("dap_an_mau") or "").strip()
        if not dap_an_mau:
            raise ValueError(f"Blueprint '{bp_id}' thiếu dap_an_mau để chạy Oracle.")

        if seed is None:
            digest = hashlib.sha256(
                f"{bp_id}|{q_json.get('tinh_huong', '')}|{dap_an_mau}".encode("utf-8")
            ).digest()
            seed = int.from_bytes(digest[:8], "big")
        rng = random.Random(seed)

        ctx = {
            "blueprint_id": bp_id,
            "dap_an_mau": dap_an_mau,
            "tinh_huong": str(q_json.get("tinh_huong") or ""),
            "yeu_cau_hoc_sinh": str(q_json.get("yeu_cau_hoc_sinh") or ""),
        }
        vis_specs, hid_specs = spec.build_inputs_fn(ctx, rng)
        if len(vis_specs) < 2 or len(hid_specs) < 4:
            raise ValueError(
                f"Blueprint '{bp_id}' phải có >= 2 visible và >= 4 hidden test specs."
            )

        bai_hoc = str(
            standardized.get("bai_hoc") or q_json.get("bai_hoc") or spec.bai_hoc
        ).strip()
        allow_global = bai_hoc in ("Bài 28", "Bài 31", "Bài 32")

        visible_tests: list[dict[str, Any]] = []
        hidden_tests: list[dict[str, Any]] = []

        for is_hidden, raw_list, out_list, prefix in (
            (False, vis_specs, visible_tests, "vis"),
            (True, hid_specs, hidden_tests, "hid"),
        ):
            for idx, item_in in enumerate(raw_list, start=1):
                stdin_val = str(item_in.get("stdin", ""))
                call_args = list(item_in.get("call_args") or [])
                call_kwargs = dict(item_in.get("call_kwargs") or {})
                var_overrides = dict(item_in.get("var_overrides") or {})

                run_res = self.sandbox.run_code(
                    dap_an_mau,
                    stdin=stdin_val,
                    timeout_sec=2.0,
                    entry_function=(
                        spec.entry_function
                        if spec.grading_mode == "function_call"
                        else None
                    ),
                    call_args=call_args,
                    call_kwargs=call_kwargs,
                    var_overrides=var_overrides,
                    allowed_imports=("math",),
                    allow_global=allow_global,
                    allow_try_except=False,
                    forbid_neg_step_slice=bool(
                        spec.ast_rubric_checks.get("forbid_neg_step_slice", False)
                    ),
                )
                if run_res.status != "PASS":
                    raise RuntimeError(
                        f"Oracle chạy dap_an_mau thất bại cho '{bp_id}' "
                        f"({prefix}_{idx}): {run_res.status} - {run_res.sanitized_error_msg}"
                    )

                tc_obj = TestCase(
                    name=f"{prefix}_{idx}",
                    stdin=stdin_val,
                    expected_stdout=(
                        None
                        if spec.grading_mode == "function_call"
                        else run_res.stdout.strip()
                    ),
                    call_args=tuple(call_args),
                    call_kwargs=call_kwargs,
                    expected_return=(
                        run_res.return_value
                        if spec.grading_mode == "function_call"
                        else None
                    ),
                    var_overrides=var_overrides,
                    is_hidden=is_hidden,
                    match_mode=spec.match_mode,
                    float_rel_tol=spec.float_rel_tol,
                    float_abs_tol=spec.float_abs_tol,
                )
                out_list.append(tc_obj.to_dict())

        standardized["grading_mode"] = spec.grading_mode
        standardized["entry_function"] = spec.entry_function
        standardized["input_var_names"] = list(spec.input_var_names)
        standardized["ast_rubric_checks"] = dict(spec.ast_rubric_checks)
        standardized["visible_tests"] = visible_tests
        standardized["hidden_tests"] = hidden_tests
        standardized["allow_try_except"] = False
        if isinstance(standardized.get("question_json"), Mapping):
            q_copy = dict(standardized["question_json"])
            q_copy["visible_tests"] = visible_tests
            q_copy["hidden_tests"] = hidden_tests
            q_copy["grading_mode"] = spec.grading_mode
            q_copy["entry_function"] = spec.entry_function
            q_copy["input_var_names"] = list(spec.input_var_names)
            q_copy["ast_rubric_checks"] = dict(spec.ast_rubric_checks)
            standardized["question_json"] = q_copy
        return standardized

    @staticmethod
    def build_hardcode_spoof_mutant(canonical_item: CanonicalQuestion) -> str:
        """
        Tạo mã giả mạo (hardcode kết quả ca hiển thị đầu tiên) nhưng thỏa mãn khung cú pháp
        cơ bản để chứng minh bộ `hidden_tests` đánh trượt 100% gian lận hardcode.
        """
        pub = canonical_item.public
        first_vis = pub.visible_tests[0] if pub.visible_tests else None
        if pub.grading_mode == "function_call" and pub.entry_function:
            arg_count = int(
                canonical_item.secret.ast_rubric_checks.get("expected_arg_count", 1) or 1
            )
            params = ", ".join(f"p{i}" for i in range(arg_count))
            spoof_ret = repr(first_vis.expected_return) if first_vis else "None"
            return f"def {pub.entry_function}({params}):\n    return {spoof_ret}\n"
        spoof_out = (
            first_vis.expected_stdout
            if (first_vis and first_vis.expected_stdout is not None)
            else "0"
        )
        return f"for _i in range(1):\n    if True:\n        print({spoof_out!r})\n"

    def _synthesize_generic_custom_tests(
        self,
        canonical: CanonicalQuestion,
        normalizer: Any,
    ) -> Optional[CanonicalQuestion]:
        """
        Sinh và kiểm chứng bộ test thực thi (2 visible + 4 hidden) từ biến gán đầu bài của
        câu ESSAY_CODE tự soạn bởi Giáo viên (ngoài 36 Blueprint chuẩn, VD: `ca_ban = [4, 6, 3, 5]`).
        Fail-closed: trả về None nếu không trích xuất được biến đầu vào hoặc không vượt qua kiểm chứng chéo.
        """
        import ast

        code = str(canonical.secret.dap_an_mau or "").strip()
        if not code:
            return None
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return None

        # Tìm gán hằng đầu tiên ở mức module làm biến đầu vào (ưu tiên list/int/float/str không phải biến tích lũy 0/'')
        candidate_var: Optional[str] = None
        base_val: Any = None
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                vname = stmt.targets[0].id
                try:
                    lit = ast.literal_eval(stmt.value)
                except Exception:
                    continue
                if isinstance(lit, list) and len(lit) >= 1:
                    candidate_var = vname
                    base_val = lit
                    break
                if candidate_var is None and isinstance(lit, (int, float, str)) and lit not in (0, 0.0, "", False, True):
                    candidate_var = vname
                    base_val = lit

        if candidate_var is None:
            return None

        variants: list[Any] = [base_val]
        if isinstance(base_val, list):
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in base_val):
                variants.extend(
                    [
                        [x + 3 for x in base_val],
                        [x * 2 + 1 for x in base_val],
                        [0 for _ in base_val],
                        [-abs(int(x)) - 2 for x in base_val],
                        [42, 17, 99, 5],
                    ]
                )
            else:
                variants.extend(
                    [
                        list(reversed(base_val)) + base_val[:1],
                        ["python", "tin10"],
                        ["a", "b", "c", "d"],
                        ["ket_noi"],
                        ["2026", "cntt"],
                    ]
                )
        elif isinstance(base_val, int):
            variants.extend([base_val + 5, base_val * 3 + 1, 1, 0, base_val + 17])
        elif isinstance(base_val, float):
            variants.extend([round(base_val + 2.5, 2), round(base_val * 2.0, 2), 1.5, 10.0, round(base_val + 7.25, 2)])
        elif isinstance(base_val, str):
            variants.extend([base_val + "_2", "Python Tin 10", "abc xyz", "12345", "ket noi tri thuc"])
        else:
            return None

        vis_tests: list[dict[str, Any]] = []
        hid_tests: list[dict[str, Any]] = []
        distinct_outputs: set[str] = set()
        for idx, val in enumerate(variants[:6]):
            run_res = self.sandbox.run_code(
                code,
                var_overrides={candidate_var: val},
                allowed_imports=canonical.public.allowed_imports,
                allow_global=canonical.public.allow_global,
                allow_try_except=canonical.public.allow_try_except,
            )
            if run_res.status != "PASS":
                return None
            out_s = run_res.stdout.strip()
            distinct_outputs.add(out_s)
            tc_dict = {
                "name": f"vis_{idx + 1}" if idx < 2 else f"hid_{idx - 1}",
                "is_hidden": idx >= 2,
                "var_overrides": {candidate_var: val},
                "expected_stdout": out_s,
            }
            if idx < 2:
                vis_tests.append(tc_dict)
            else:
                hid_tests.append(tc_dict)

        if len(vis_tests) < 2 or len(hid_tests) < 4 or len(distinct_outputs) < 2:
            return None

        raw_pack = {
            "id": canonical.public.item_id,
            "blueprint_id": canonical.public.blueprint_id,
            "bai_hoc": canonical.public.bai_hoc,
            "muc_do": canonical.public.muc_do,
            "loai_cau_hoi": "ESSAY_CODE",
            "chi_bao_NLc": list(canonical.public.chi_bao_NLc),
            "grading_mode": "legacy_var_override",
            "input_var_names": [candidate_var],
            "visible_tests": vis_tests,
            "hidden_tests": hid_tests,
            "question_json": {
                "tinh_huong": canonical.public.tinh_huong,
                "yeu_cau_hoc_sinh": canonical.public.yeu_cau_hoc_sinh,
                "dap_an_mau": code,
                "giai_thich": canonical.secret.verified_explanation,
                "tieu_chi_cham_diem": list(canonical.secret.tieu_chi_cham_diem),
                "trich_dan_sgk": canonical.secret.trich_dan_sgk,
            },
        }
        rebuilt: CanonicalQuestion = normalizer.normalize_item(raw_pack, usage_scope="PRACTICE")
        ref_diag = self.grader.grade_submission(rebuilt, rebuilt.secret.dap_an_mau)
        if ref_diag.status != "PASS" or ref_diag.raw_score < 1.0:
            return None
        spoof_diag = self.grader.grade_submission(rebuilt, self.build_hardcode_spoof_mutant(rebuilt))
        if spoof_diag.status == "PASS" and spoof_diag.raw_score >= 1.0:
            return None
        return rebuilt

    def attach_tests_to_canonical(
        self,
        canonical: CanonicalQuestion,
        normalizer: Optional[Any] = None,
    ) -> Optional[CanonicalQuestion]:
        """
        Thử bổ sung bộ test Oracle cho một `CanonicalQuestion` `ESSAY_CODE` chưa có test
        (hỗ trợ cả 36 Blueprint chuẩn lẫn câu tự soạn có biến gán đầu bài hợp lệ).
        """
        if normalizer is None:
            from student_module.config import StudentModuleConfig
            from student_module.schemas.normalizer import SchemaNormalizer

            cfg = StudentModuleConfig.from_env()
            normalizer = SchemaNormalizer(cfg.ma_tran_path, cfg.glossary_path)

        bp_id = canonical.public.blueprint_id.strip().upper()
        if not self.supports_blueprint(bp_id):
            return self._synthesize_generic_custom_tests(canonical, normalizer)
        raw_pack = {
            "id": canonical.public.item_id,
            "blueprint_id": bp_id,
            "bai_hoc": canonical.public.bai_hoc,
            "muc_do": canonical.public.muc_do,
            "loai_cau_hoi": "ESSAY_CODE",
            "chi_bao_NLc": list(canonical.public.chi_bao_NLc),
            "question_json": {
                "tinh_huong": canonical.public.tinh_huong,
                "yeu_cau_hoc_sinh": canonical.public.yeu_cau_hoc_sinh,
                "dap_an_mau": canonical.secret.dap_an_mau,
                "giai_thich": canonical.secret.verified_explanation,
                "tieu_chi_cham_diem": list(canonical.secret.tieu_chi_cham_diem),
                "trich_dan_sgk": canonical.secret.trich_dan_sgk,
            },
        }
        return self.attach_tests_and_verify(raw_pack, normalizer)

    def attach_tests_and_verify(
        self,
        raw_pack: Mapping[str, Any],
        normalizer: Any,
        *,
        seed: Optional[int] = None,
    ) -> CanonicalQuestion:
        """
        Gắn bộ test Oracle vào `raw_pack`, chuẩn hóa thành `CanonicalQuestion` và chạy
        kiểm chứng chéo bắt buộc:
        1. `dap_an_mau` đạt `PASS` với `raw_score == 1.0`.
        2. Mã giả mạo hardcode bị đánh trượt (`status != 'PASS'` hoặc `raw_score < 1.0`).
        """
        enriched = self.build_tests_for_raw_pack(raw_pack, seed=seed)
        canonical: CanonicalQuestion = normalizer.normalize_item(
            enriched, usage_scope="PRACTICE"
        )
        ref_diag = self.grader.grade_submission(canonical, canonical.secret.dap_an_mau)
        if ref_diag.status != "PASS" or ref_diag.raw_score < 1.0:
            raise RuntimeError(
                f"Kiểm chứng Oracle thất bại cho '{canonical.public.blueprint_id}': "
                f"dap_an_mau chỉ đạt status={ref_diag.status}, score={ref_diag.raw_score}, "
                f"violations={ref_diag.ast_rubric_violations}, err={ref_diag.sanitized_error_msg}"
            )

        spoof_code = self.build_hardcode_spoof_mutant(canonical)
        spoof_diag = self.grader.grade_submission(canonical, spoof_code)
        if spoof_diag.status == "PASS" and spoof_diag.raw_score >= 1.0:
            raise RuntimeError(
                f"Bộ test Oracle của '{canonical.public.blueprint_id}' không chặn được mã hardcode!"
            )
        return canonical

    def verify_all_symbolic_ec_blueprints(
        self,
        normalizer: Any,
        *,
        max_workers: int = 4,
    ) -> dict[str, Any]:
        """
        Quét toàn bộ hàm `ESSAY_CODE` trong `core.symbolic_engine._build_registry()`,
        kiểm chứng 100% (36/36) blueprint qua `SubprocessSandbox` thật.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from core import symbolic_engine

        started = time.perf_counter()
        registry = symbolic_engine._build_registry()
        seen_bps: dict[str, dict[str, Any]] = {}
        failures: list[dict[str, Any]] = []

        tasks: list[tuple[int, str, Any, dict[str, Any]]] = []
        for (lesson_num, q_type), fns in sorted(registry.items()):
            if q_type != "ESSAY_CODE":
                continue
            for fn in fns:
                raw_sample = fn()
                bp_id = str(raw_sample.get("blueprint_id", "")).strip().upper()
                tasks.append((lesson_num, bp_id, fn, raw_sample))

        def _verify_one(entry: tuple[int, str, Any, dict[str, Any]]) -> tuple[str, Optional[dict[str, Any]], Optional[dict[str, Any]]]:
            lesson_num, bp_id, fn, raw_sample = entry
            try:
                canonical = self.attach_tests_and_verify(
                    raw_sample, normalizer, seed=202600 + lesson_num
                )
                return (
                    bp_id,
                    {
                        "blueprint_id": bp_id,
                        "bai_hoc": canonical.public.bai_hoc,
                        "grading_mode": canonical.public.grading_mode,
                        "visible_count": len(canonical.public.visible_tests),
                        "hidden_count": len(canonical.secret.hidden_tests),
                        "reference_pass": True,
                        "hardcode_rejected": True,
                    },
                    None,
                )
            except Exception as exc:
                return (
                    bp_id,
                    None,
                    {
                        "blueprint_id": bp_id,
                        "lesson_num": lesson_num,
                        "fn_name": getattr(fn, "__name__", ""),
                        "error": str(exc),
                    },
                )

        workers = max(1, int(max_workers))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_verify_one, item) for item in tasks]
            for fut in as_completed(futures):
                bp_id, ok_rec, err_rec = fut.result()
                if ok_rec is not None:
                    seen_bps[bp_id] = ok_rec
                if err_rec is not None:
                    failures.append(err_rec)

        missing_specs = sorted(set(BLUEPRINT_ORACLE_SPECS) - set(seen_bps))
        elapsed_sec = round(time.perf_counter() - started, 3)
        return {
            "total_verified": len(seen_bps),
            "expected_total": len(BLUEPRINT_ORACLE_SPECS),
            "all_passed": len(failures) == 0
            and len(missing_specs) == 0
            and len(seen_bps) == len(BLUEPRINT_ORACLE_SPECS),
            "missing_specs": missing_specs,
            "failures": failures,
            "elapsed_sec": elapsed_sec,
            "details": [seen_bps[k] for k in sorted(seen_bps)],
        }


def verify_all_symbolic_ec_blueprints(
    normalizer: Optional[Any] = None,
    *,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Hàm tiện ích mức mô-đun kiểm chứng toàn bộ 36/36 Blueprint ESSAY_CODE trên SubprocessSandbox thật."""
    if normalizer is None:
        from student_module.config import StudentModuleConfig
        from student_module.schemas.normalizer import SchemaNormalizer

        cfg = StudentModuleConfig.from_env()
        normalizer = SchemaNormalizer(
            ma_tran_path=cfg.ma_tran_path,
            glossary_path=cfg.glossary_path,
        )
    return PoolBuildOracle().verify_all_symbolic_ec_blueprints(
        normalizer, max_workers=max_workers
    )


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Kiểm chứng PoolBuildOracle trên toàn bộ 36 Blueprint ESSAY_CODE."
    )
    parser.add_argument(
        "--verify-all",
        action="store_true",
        help="Chạy xác thực 36/36 Blueprint ESSAY_CODE qua SubprocessSandbox thật.",
    )
    args = parser.parse_args(argv)

    from student_module.config import StudentModuleConfig
    from student_module.schemas.normalizer import SchemaNormalizer

    cfg = StudentModuleConfig.from_env()
    normalizer = SchemaNormalizer(
        ma_tran_path=cfg.ma_tran_path,
        glossary_path=cfg.glossary_path,
    )
    oracle = PoolBuildOracle()

    if args.verify_all:
        report = oracle.verify_all_symbolic_ec_blueprints(normalizer)
        print(
            json.dumps(
                {
                    "total_verified": report["total_verified"],
                    "expected_total": report["expected_total"],
                    "all_passed": report["all_passed"],
                    "missing_specs": report["missing_specs"],
                    "failures": report["failures"],
                    "elapsed_sec": report["elapsed_sec"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if report["all_passed"] else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))

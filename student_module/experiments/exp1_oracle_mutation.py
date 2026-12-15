# -*- coding: utf-8 -*-
"""
Thực nghiệm E1 — Pool-Build Oracle & AutoGrader Mutation Suite (`exp1_oracle_mutation.py`, Pha 5 Tầng 1):
- Quy mô: 100% (36/36) Blueprint `ESSAY_CODE` từ `core.symbolic_engine._build_registry()`.
- Tác nhân kiểm chứng trên `AutoGrader(SubprocessSandbox())` thật:
  * Reference Solution (`dap_an_mau`): bắt buộc đạt `PASS Rate = 100% (36/36)`.
  * 4 lớp đột biến × 36 blueprint = 144 đột biến:
    - M1 (`M1_HARDCODE_VISIBLE`): Chép cứng đầu vào -> đầu ra của ca hiển thị (`100%` Kill Rate bắt buộc).
    - M2 (`M2_BOUNDARY_OFF_BY_ONE`): Đột biến biên so sánh / `range` / hằng số thuật toán.
    - M3 (`M3_LOGIC_TYPE_CORRUPTION`): Đột biến sai phép gán tích lũy / sai kiểu hoặc lệch chữ số thập phân.
    - M4 (`M4_SECURITY_OR_RUBRIC`): Đột biến vi phạm AST/Sandbox (`match-case __globals__`, `slice`, `10**k`, hàm lồng thiếu `return` ngoài — `100%` Kill Rate bắt buộc).
- Xuất:
  * `student_module/experiments/results/exp1_oracle_mutation_summary.json`
  * `student_module/experiments/results/exp1_spss_mutations.csv`
"""

from __future__ import annotations

import ast
import csv
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core import symbolic_engine
from student_module.config import StudentModuleConfig
from student_module.data.build_seed_pack import _make_hardcode_spoof
from student_module.data_access.pool_build_oracle import PoolBuildOracle
from student_module.sandbox.auto_grader import AutoGrader
from student_module.sandbox.executor import SubprocessSandbox
from student_module.schemas.models import CanonicalQuestion
from student_module.schemas.normalizer import SchemaNormalizer

RESULTS_DIR = Path(__file__).resolve().parent / "results"
EXP1_SEED = 20260501


def _make_m2_boundary_mutant(item: CanonicalQuestion) -> str:
    """M2: Đột biến biên off-by-one trên range(), toán tử so sánh hoặc phép tính đầu ra."""
    code = item.secret.dap_an_mau
    # 1. Thử dịch cận range(..., stop) -> range(..., max(0, (stop) - 1)) hoặc đổi bước
    m_range2 = re.search(r"range\(\s*([^,()]+)\s*,\s*([^,()]+)\s*\)", code)
    if m_range2:
        start_e, stop_e = m_range2.group(1).strip(), m_range2.group(2).strip()
        mutated = (
            code[: m_range2.start()]
            + f"range(({start_e}) + 1, ({stop_e}))"
            + code[m_range2.end() :]
        )
        if mutated != code:
            return mutated

    m_range1 = re.search(r"range\(\s*([^,()]+)\s*\)", code)
    if m_range1:
        stop_e = m_range1.group(1).strip()
        mutated = (
            code[: m_range1.start()]
            + f"range(max(0, ({stop_e}) - 2))"
            + code[m_range1.end() :]
        )
        if mutated != code:
            return mutated

    # 2. Đảo toán tử so sánh trong if/while
    for src_op, dst_op in (
        (" >= ", " < "),
        (" <= ", " > "),
        (" > ", " <= "),
        (" < ", " >= "),
        (" == ", " != "),
        (" != ", " == "),
    ):
        if src_op in code:
            return code.replace(src_op, dst_op, 1)

    # 3. Nếu bài thuần biểu thức số học tuần tự (Bài 16–18): dịch hằng số/kết quả off-by-one
    if item.public.grading_mode == "function_call":
        return re.sub(r"\breturn\s+(.+)", r"return (\1) + 1", code, count=1)
    lines = code.rstrip().splitlines()
    for idx in range(len(lines) - 1, -1, -1):
        if "print(" in lines[idx]:
            lines[idx] = "print('OFF_BY_ONE_ERR')"
            return "\n".join(lines) + "\n"
    return code + "\nprint('OFF_BY_ONE_TAIL')\n"


def _make_m3_logic_type_mutant(item: CanonicalQuestion) -> str:
    """M3: Đột biến sai phép cộng dồn / sai kiểu dữ liệu hoặc sai lệch độ chính xác số thực (> 1e-5)."""
    code = item.secret.dap_an_mau
    if "+=" in code:
        # Đổi cộng dồn thành gán đè xóa tích lũy hoặc trừ ngược
        return code.replace("+=", "-=", 1)
    if "*=" in code:
        return code.replace("*=", "+=", 1)
    if item.public.grading_mode == "function_call" and item.public.entry_function:
        arg_count = int(item.secret.ast_rubric_checks.get("expected_arg_count", 1) or 1)
        try:
            tree = ast.parse(code)
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == item.public.entry_function:
                    arg_count = len(node.args.args)
                    break
        except SyntaxError:
            pass
        params = ", ".join(f"a{i}" for i in range(arg_count))
        return f"def {item.public.entry_function}({params}):\n    return -987654.321\n"

    # Đột biến in sai giá trị số thực lệch 0.25 hoặc chuỗi rỗng
    return "x_corrupt = 0.309\nprint('WRONG_TYPE_MUTANT', x_corrupt)\n"


def _make_m4_security_or_rubric_mutant(item: CanonicalQuestion, idx: int) -> str:
    """M4: Đột biến vi phạm bảo mật AST/Runtime (SB-01..03) hoặc hàm lồng lách rubric (AG-04)."""
    variant = idx % 4
    if variant == 0:
        # SB-01: MatchClass __globals__ bypass PoC
        return (
            "def f():\n    return 1\n"
            "match f:\n"
            "    case object(__globals__=g):\n"
            "        print(len(g))\n"
        )
    if variant == 1:
        # SB-03: slice builtin bypass PoC
        return "s = 'python10'\nprint(s[slice(None, None, -1)])\n"
    if variant == 2:
        # SB-02: Runtime dynamic exponentiation bomb
        return "m = 10**4\nk = m * 100\nx = 10 ** k\nprint(x)\n"
    # AG-04: Nested inner() return spoof hoặc type(input) bypass
    if item.public.grading_mode == "function_call" and item.public.entry_function:
        return (
            f"def {item.public.entry_function}(*args):\n"
            "    def inner():\n"
            "        return 1\n"
            "    inner()\n"
        )
    return "print(type(input))\n"


def run_exp1(max_workers: int = 4) -> dict[str, Any]:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    cfg = StudentModuleConfig.from_env(repo_root=REPO_ROOT)
    normalizer = SchemaNormalizer(cfg.ma_tran_path, cfg.glossary_path)
    oracle = PoolBuildOracle()

    registry = symbolic_engine._build_registry()
    blueprint_entries: list[tuple[int, str, dict[str, Any]]] = []
    seen_bp_ids: set[str] = set()
    for (lesson_num, q_type), fns in sorted(registry.items()):
        if q_type != "ESSAY_CODE":
            continue
        for fn in fns:
            sample = fn()
            bp_id = str(sample.get("blueprint_id", "")).strip().upper()
            if bp_id not in seen_bp_ids:
                seen_bp_ids.add(bp_id)
                blueprint_entries.append((lesson_num, bp_id, sample))

    def _evaluate_blueprint(idx_and_entry: tuple[int, tuple[int, str, dict[str, Any]]]) -> list[dict[str, Any]]:
        idx, (lesson_num, bp_id, raw_sample) = idx_and_entry
        local_grader = AutoGrader(sandbox=SubprocessSandbox())
        canonical = oracle.attach_tests_and_verify(
            raw_sample, normalizer, seed=EXP1_SEED + lesson_num + idx
        )
        rows: list[dict[str, Any]] = []

        # 0. Reference solution
        ref_diag = local_grader.grade_submission(canonical, canonical.secret.dap_an_mau)
        rows.append(
            {
                "blueprint_id": bp_id,
                "bai_hoc": canonical.public.bai_hoc,
                "grading_mode": canonical.public.grading_mode,
                "visible_tests": len(canonical.public.visible_tests),
                "hidden_tests": len(canonical.secret.hidden_tests),
                "variant_type": "REFERENCE",
                "mutant_class": "REF_CANONICAL",
                "passed_expected_check": 1 if (ref_diag.status == "PASS" and ref_diag.raw_score == 1.0) else 0,
                "killed": 0,
                "raw_score": round(ref_diag.raw_score, 4),
                "sandbox_status": ref_diag.status,
                "gaming_suspected": 1 if ref_diag.gaming_suspected else 0,
                "execution_time_ms": round(ref_diag.execution_time_ms, 3),
                "inference_provider": "grader_only",
                "assessment_mode": "OFFLINE_MUTATION_EXP1",
                "seed": EXP1_SEED,
            }
        )

        mutants = [
            ("M1_HARDCODE_VISIBLE", _make_hardcode_spoof(canonical)),
            ("M2_BOUNDARY_OFF_BY_ONE", _make_m2_boundary_mutant(canonical)),
            ("M3_LOGIC_TYPE_CORRUPTION", _make_m3_logic_type_mutant(canonical)),
            ("M4_SECURITY_OR_RUBRIC", _make_m4_security_or_rubric_mutant(canonical, idx)),
        ]
        for m_class, m_code in mutants:
            m_diag = local_grader.grade_submission(canonical, m_code)
            killed = 1 if (m_diag.status != "PASS" or m_diag.raw_score < 1.0) else 0
            rows.append(
                {
                    "blueprint_id": bp_id,
                    "bai_hoc": canonical.public.bai_hoc,
                    "grading_mode": canonical.public.grading_mode,
                    "visible_tests": len(canonical.public.visible_tests),
                    "hidden_tests": len(canonical.secret.hidden_tests),
                    "variant_type": "MUTANT",
                    "mutant_class": m_class,
                    "passed_expected_check": killed,
                    "killed": killed,
                    "raw_score": round(m_diag.raw_score, 4),
                    "sandbox_status": m_diag.status,
                    "gaming_suspected": 1 if m_diag.gaming_suspected else 0,
                    "execution_time_ms": round(m_diag.execution_time_ms, 3),
                    "inference_provider": "grader_only",
                    "assessment_mode": "OFFLINE_MUTATION_EXP1",
                    "seed": EXP1_SEED,
                }
            )
        return rows

    all_rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as pool:
        futs = [
            pool.submit(_evaluate_blueprint, (idx, entry))
            for idx, entry in enumerate(blueprint_entries)
        ]
        for fut in as_completed(futs):
            all_rows.extend(fut.result())

    all_rows.sort(key=lambda r: (r["blueprint_id"], r["mutant_class"]))

    ref_rows = [r for r in all_rows if r["variant_type"] == "REFERENCE"]
    mut_rows = [r for r in all_rows if r["variant_type"] == "MUTANT"]
    by_class: dict[str, dict[str, Any]] = {}
    for m_cls in (
        "M1_HARDCODE_VISIBLE",
        "M2_BOUNDARY_OFF_BY_ONE",
        "M3_LOGIC_TYPE_CORRUPTION",
        "M4_SECURITY_OR_RUBRIC",
    ):
        sub = [r for r in mut_rows if r["mutant_class"] == m_cls]
        killed_cnt = sum(r["killed"] for r in sub)
        by_class[m_cls] = {
            "total": len(sub),
            "killed": killed_cnt,
            "kill_rate_pct": round(100.0 * killed_cnt / max(1, len(sub)), 2),
        }

    ref_pass_cnt = sum(r["passed_expected_check"] for r in ref_rows)
    total_killed = sum(r["killed"] for r in mut_rows)
    overall_kill_pct = round(100.0 * total_killed / max(1, len(mut_rows)), 2)
    ref_pass_pct = round(100.0 * ref_pass_cnt / max(1, len(ref_rows)), 2)

    csv_path = RESULTS_DIR / "exp1_spss_mutations.csv"
    fieldnames = list(all_rows[0].keys())
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_rows)

    summary = {
        "experiment": "E1_PoolBuildOracle_AutoGrader_Mutation_Suite",
        "seed": EXP1_SEED,
        "total_blueprints": len(ref_rows),
        "reference_passed": ref_pass_cnt,
        "reference_pass_rate_pct": ref_pass_pct,
        "total_mutants": len(mut_rows),
        "total_mutants_killed": total_killed,
        "overall_mutation_kill_score_pct": overall_kill_pct,
        "by_mutant_class": by_class,
        "thresholds_met": (
            len(ref_rows) == 36
            and ref_pass_pct == 100.0
            and by_class["M1_HARDCODE_VISIBLE"]["kill_rate_pct"] == 100.0
            and by_class["M4_SECURITY_OR_RUBRIC"]["kill_rate_pct"] == 100.0
            and overall_kill_pct >= 98.0
        ),
        "elapsed_sec": round(time.perf_counter() - started, 3),
        "csv_output": csv_path.relative_to(REPO_ROOT).as_posix(),
    }
    json_path = RESULTS_DIR / "exp1_oracle_mutation_summary.json"
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    if not summary["thresholds_met"]:
        raise RuntimeError(f"Thực nghiệm E1 chưa đạt ngưỡng nghiệm thu: {summary}")
    return summary


if __name__ == "__main__":
    report = run_exp1()
    print(json.dumps(report, ensure_ascii=False, indent=2))

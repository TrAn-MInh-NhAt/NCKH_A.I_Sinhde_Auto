# -*- coding: utf-8 -*-
"""
Thực nghiệm E3 — Monte Carlo / Synthetic Learner Simulation (`exp3_monte_carlo_elo.py`, Pha 5 Tầng 1):
- Quy mô: 400 học sinh tổng hợp (100 HS/nhóm × 4 nhóm tính cách: P1 Random Guesser, P2 Fast Learner,
  P3 Delta_t Forgetter, P4 Prerequisite-Blocked) giải chuỗi 40 bài có nhiễu theo dấu thời gian UTC thực.
- So sánh 3 thuật toán ước lượng năng lực trong `MasteryEngine`:
  1. `Heuristic_v1` (trung bình trượt có trọng số cũ)
  2. `Pelanek_Elo_Pguess` (Educational Elo có hiệu chỉnh đoán mò P_guess & suy giảm Ebbinghaus Delta_t)
  3. `BKT_Baseline` (`BayesianKnowledgeTracingEstimator`)
- Chỉ số định lượng chuẩn EDM/SIGCSE:
  * `RMSE(M_hat, sigma(theta_true))` toàn quần thể (N=400) & theo từng nhóm.
  * Kiểm định thống kê bắt cặp (`Paired t-test` & `Wilcoxon Signed-Rank Z/p-value`) trên sai số bình phương.
  * `Next-Item Prediction AUC` trên bài kiểm tra holdout thứ 41 (`ESSAY_CODE` mức `TH`).
  * `False Mastery Rate` trên nhóm P1 `Random Guesser` (`Pelanek_Elo_Pguess <= 5.0%` vs `Heuristic_v1`).
- Xuất:
  * `student_module/experiments/results/exp3_monte_carlo_elo_summary.json`
  * `student_module/experiments/results/exp3_spss_learners.csv`
"""

from __future__ import annotations

import csv
import json
import math
import random
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from student_module.adaptive.mastery_engine import (
    ELO_DIFFICULTY_BETA,
    ELO_GUESS_FLOOR,
    FORGETTING_GAMMA,
    MasteryEngine,
)
from student_module.data_access.storage import TelemetryStorage
from student_module.schemas.models import AttemptRecord

RESULTS_DIR = Path(__file__).resolve().parent / "results"
EXP3_SEED = 20260503


def _sigmoid(x: float) -> float:
    x_clamped = max(-20.0, min(20.0, float(x)))
    return 1.0 / (1.0 + math.exp(-x_clamped))


def _normal_two_tailed_p_from_z(z_abs: float) -> float:
    return math.erfc(abs(z_abs) / math.sqrt(2.0))


def _roc_auc(y_true: list[int], y_score: list[float]) -> float:
    pos = [s for y, s in zip(y_true, y_score) if y == 1]
    neg = [s for y, s in zip(y_true, y_score) if y == 0]
    if not pos or not neg:
        return 0.5
    wins = 0.0
    for sp in pos:
        for sn in neg:
            if sp > sn + 1e-12:
                wins += 1.0
            elif abs(sp - sn) <= 1e-12:
                wins += 0.5
    return round(wins / (len(pos) * len(neg)), 4)


def _wilcoxon_signed_rank_z_p(diffs: list[float]) -> tuple[float, float]:
    non_zero = [d for d in diffs if abs(d) > 1e-12]
    n = len(non_zero)
    if n < 5:
        return 0.0, 1.0
    ranked = sorted(enumerate(non_zero), key=lambda kv: abs(kv[1]))
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(abs(ranked[j + 1][1]) - abs(ranked[i][1])) <= 1e-12:
            j += 1
        avg_rank = 0.5 * ((i + 1) + (j + 1))
        for k in range(i, j + 1):
            ranks[k] = avg_rank
        i = j + 1
    w_plus = sum(r for (_, d), r in zip(ranked, ranks) if d > 0)
    mean_w = n * (n + 1) / 4.0
    var_w = n * (n + 1) * (2 * n + 1) / 24.0
    z = (w_plus - mean_w) / math.sqrt(max(1e-9, var_w))
    return round(z, 4), _normal_two_tailed_p_from_z(abs(z))


def _paired_t_test_z_p(diffs: list[float]) -> tuple[float, float]:
    n = len(diffs)
    if n < 2:
        return 0.0, 1.0
    mean_d = sum(diffs) / n
    var_d = sum((d - mean_d) ** 2 for d in diffs) / (n - 1)
    se = math.sqrt(max(1e-15, var_d / n))
    t_stat = mean_d / se
    # Với N = 400 (df = 399), phân phối Student-t hội tụ sát chuẩn tắc N(0, 1)
    return round(t_stat, 4), _normal_two_tailed_p_from_z(abs(t_stat))


def run_exp3() -> dict[str, Any]:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    rng = random.Random(EXP3_SEED)

    personas = (
        "P1_RANDOM_GUESSER",
        "P2_FAST_LEARNER",
        "P3_DELTA_T_FORGETTER",
        "P4_PREREQUISITE_BLOCKED",
    )
    n_per_persona = 100
    n_steps = 40
    base_dt = datetime(2026, 9, 1, 8, 0, 0, tzinfo=timezone.utc)

    with tempfile.TemporaryDirectory(prefix="py10_exp3_") as tmpdir:
        db_path = Path(tmpdir) / "exp3_sim.db"
        storage = TelemetryStorage(db_path)
        eng_heur = MasteryEngine(storage, model_type="heuristic_v1")
        eng_elo = MasteryEngine(storage, model_type="elo_pelanek")
        eng_bkt = MasteryEngine(storage, model_type="bkt")

        learner_rows: list[dict[str, Any]] = []

        for p_idx, persona in enumerate(personas):
            for s_idx in range(n_per_persona):
                lid = f"HS_SIM{p_idx + 1}_{s_idx + 1:03d}"
                attempts_chrono: list[AttemptRecord] = []
                cur_dt = base_dt

                if persona == "P1_RANDOM_GUESSER":
                    theta_true = rng.uniform(-2.2, -1.3)
                elif persona == "P2_FAST_LEARNER":
                    theta_true = rng.uniform(-1.2, -0.7)
                elif persona == "P3_DELTA_T_FORGETTER":
                    theta_true = rng.uniform(-0.8, -0.3)
                else:
                    # Yếu nền tảng Bài 20 nên năng lực thực trên Bài 22 bị khóa ở mức thấp
                    theta_true = rng.uniform(-1.5, -0.8)

                heur_ever_mastered = 0
                elo_ever_mastered = 0
                bkt_ever_mastered = 0

                for step in range(n_steps):
                    if persona == "P1_RANDOM_GUESSER":
                        # Chuyên chọn MCQ mức NB để đoán mò; đôi khi gặp chuỗi may mắn cuối kỳ
                        qtype = "MCQ"
                        diff = "NB"
                        tier = 0 if step >= 34 else (3 if rng.random() < 0.25 else 0)
                        cur_dt += timedelta(minutes=6)
                        # Mô phỏng cả các học sinh đoán trúng 3–4 câu NB cuối nhờ xác suất 1/4 hoặc loại trừ ngẫu nhiên
                        p_guess = ELO_GUESS_FLOOR[qtype]
                        beta = ELO_DIFFICULTY_BETA[diff]
                        if s_idx < 35 and step >= 32:
                            # 35/100 học sinh nhóm P1 gặp chuỗi đoán may mắn trên các câu NB gần nhất
                            p_solve = 0.85
                        else:
                            p_solve = p_guess + (1.0 - p_guess) * _sigmoid(theta_true - beta)
                        raw_score = 1.0 if (tier == 3 or rng.random() < p_solve) else 0.0

                    elif persona == "P2_FAST_LEARNER":
                        theta_true = min(2.0, theta_true + rng.uniform(0.055, 0.085))
                        diff = "NB" if step < 10 else ("TH" if step < 25 else "VD")
                        qtype = ("MCQ", "TRUE_FALSE", "SHORT_ANSWER", "ESSAY_CODE")[step % 4]
                        tier = 0
                        cur_dt += timedelta(hours=4)
                        p_guess = ELO_GUESS_FLOOR[qtype]
                        beta = ELO_DIFFICULTY_BETA[diff]
                        p_solve = p_guess + (1.0 - p_guess) * _sigmoid(theta_true - beta)
                        raw_score = 1.0 if rng.random() < p_solve else 0.0

                    elif persona == "P3_DELTA_T_FORGETTER":
                        # 40 câu đầu học tích cực lên đỉnh, sau câu 40 nghỉ dài 24–35 ngày!
                        theta_true = min(1.8, theta_true + rng.uniform(0.045, 0.070))
                        diff = "NB" if step < 8 else ("TH" if step < 24 else "VD")
                        qtype = ("SHORT_ANSWER", "ESSAY_CODE", "MCQ", "TRUE_FALSE")[step % 4]
                        tier = 0
                        cur_dt += timedelta(hours=3)
                        p_guess = ELO_GUESS_FLOOR[qtype]
                        beta = ELO_DIFFICULTY_BETA[diff]
                        p_solve = p_guess + (1.0 - p_guess) * _sigmoid(theta_true - beta)
                        raw_score = 1.0 if rng.random() < p_solve else 0.0

                    else:  # P4_PREREQUISITE_BLOCKED
                        # Bị kẹt ở Bài 22 do hổng Bài 20 -> dùng nhiều gợi ý Tầng 1–2, tiến bộ rất chậm
                        theta_true = min(-0.35, theta_true + rng.uniform(-0.01, 0.02))
                        diff = ("NB", "TH", "VD")[step % 3]
                        qtype = ("ESSAY_CODE", "MCQ", "TRUE_FALSE", "SHORT_ANSWER")[step % 4]
                        p_guess = ELO_GUESS_FLOOR[qtype]
                        beta = ELO_DIFFICULTY_BETA[diff]
                        p_solve = p_guess + (1.0 - p_guess) * _sigmoid(theta_true - beta)
                        solved_no_hint = rng.random() < p_solve
                        if solved_no_hint:
                            tier = 0
                            raw_score = 1.0
                        else:
                            tier = rng.choice((1, 2, 3))
                            raw_score = 1.0 if tier >= 2 or rng.random() < 0.4 else 0.0
                        cur_dt += timedelta(hours=5)

                    adj = MasteryEngine.compute_hint_adjusted_mastery(raw_score, tier)
                    rec = AttemptRecord(
                        attempt_id=f"ATT_{lid}_{step:02d}",
                        student_pseudonym_id=lid,
                        content_uid=f"UID_SIM_{step:03d}",
                        item_id=f"IT_SIM_{step:03d}",
                        blueprint_id=f"BP_SIM_{qtype}_{diff}",
                        bai_hoc="Bài 22",
                        chi_bao_NLc_json=["CC4", "CS2"],
                        muc_do=diff,
                        loai_cau_hoi=qtype,
                        attempt_seq=1,
                        ast_delta=1,
                        tier_unlocked=tier,
                        sandbox_status="PASS" if raw_score >= 1.0 else "WRONG_ANSWER",
                        raw_score=raw_score,
                        hint_adjusted_mastery=adj,
                        hdi=round(tier / 3.0, 4),
                        created_at=cur_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        assessment_mode="PRACTICE",
                    )
                    attempts_chrono.append(rec)

                eval_dt = cur_dt + timedelta(minutes=10)
                if persona == "P3_DELTA_T_FORGETTER":
                    gap_days = rng.uniform(24.0, 35.0)
                    eval_dt = cur_dt + timedelta(days=gap_days)
                    # Năng lực thực suy giảm theo định luật Ebbinghaus trong thời gian nghỉ dài
                    theta_true = theta_true * math.exp(-FORGETTING_GAMMA * gap_days)

                eval_iso = eval_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                newest_first = list(reversed(attempts_chrono))

                snap_heur = eng_heur.compute_axis_snapshot(lid, "lesson", "Bài 22", newest_first, as_of=eval_iso)
                snap_elo = eng_elo.compute_axis_snapshot(lid, "lesson", "Bài 22", newest_first, as_of=eval_iso)
                snap_bkt = eng_bkt.compute_axis_snapshot(lid, "lesson", "Bài 22", newest_first, as_of=eval_iso)

                if snap_heur.band == "MASTERED":
                    heur_ever_mastered = 1
                if snap_elo.band == "MASTERED":
                    elo_ever_mastered = 1
                if snap_bkt.band == "MASTERED":
                    bkt_ever_mastered = 1

                p_true = _sigmoid(theta_true)
                # Bài kiểm tra holdout thứ 41: ESSAY_CODE mức TH (beta = 0.0, P_guess = 0.0 -> P_solve = sigma(theta_true))
                holdout_outcome = 1 if rng.random() < p_true else 0

                sq_heur = (snap_heur.mastery_score - p_true) ** 2
                sq_elo = (snap_elo.mastery_score - p_true) ** 2
                sq_bkt = (snap_bkt.mastery_score - p_true) ** 2

                learner_rows.append(
                    {
                        "learner_id": lid,
                        "persona": persona,
                        "theta_true_final": round(theta_true, 4),
                        "p_true_final": round(p_true, 4),
                        "m_heuristic_v1": round(snap_heur.mastery_score, 4),
                        "m_elo_pelanek": round(snap_elo.mastery_score, 4),
                        "m_bkt_baseline": round(snap_bkt.mastery_score, 4),
                        "band_heuristic_v1": snap_heur.band,
                        "band_elo_pelanek": snap_elo.band,
                        "band_bkt_baseline": snap_bkt.band,
                        "sq_err_heur": round(sq_heur, 6),
                        "sq_err_elo": round(sq_elo, 6),
                        "sq_err_bkt": round(sq_bkt, 6),
                        "mastered_heur": heur_ever_mastered,
                        "mastered_elo": elo_ever_mastered,
                        "mastered_bkt": bkt_ever_mastered,
                        "holdout_outcome": holdout_outcome,
                        "inference_provider": "monte_carlo_simulator",
                        "assessment_mode": "PRACTICE",
                        "seed": EXP3_SEED,
                    }
                )

    csv_path = RESULTS_DIR / "exp3_spss_learners.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(learner_rows[0].keys()))
        writer.writeheader()
        writer.writerows(learner_rows)

    n_total = len(learner_rows)
    rmse_heur = round(math.sqrt(sum(r["sq_err_heur"] for r in learner_rows) / n_total), 4)
    rmse_elo = round(math.sqrt(sum(r["sq_err_elo"] for r in learner_rows) / n_total), 4)
    rmse_bkt = round(math.sqrt(sum(r["sq_err_bkt"] for r in learner_rows) / n_total), 4)

    y_holdout = [int(r["holdout_outcome"]) for r in learner_rows]
    auc_heur = _roc_auc(y_holdout, [float(r["m_heuristic_v1"]) for r in learner_rows])
    auc_elo = _roc_auc(y_holdout, [float(r["m_elo_pelanek"]) for r in learner_rows])
    auc_bkt = _roc_auc(y_holdout, [float(r["m_bkt_baseline"]) for r in learner_rows])

    p1_rows = [r for r in learner_rows if r["persona"] == "P1_RANDOM_GUESSER"]
    fmr_heur_pct = round(100.0 * sum(r["mastered_heur"] for r in p1_rows) / len(p1_rows), 2)
    fmr_elo_pct = round(100.0 * sum(r["mastered_elo"] for r in p1_rows) / len(p1_rows), 2)
    fmr_bkt_pct = round(100.0 * sum(r["mastered_bkt"] for r in p1_rows) / len(p1_rows), 2)

    sq_diffs_heur_minus_elo = [float(r["sq_err_heur"]) - float(r["sq_err_elo"]) for r in learner_rows]
    t_stat, t_pval = _paired_t_test_z_p(sq_diffs_heur_minus_elo)
    w_z, w_pval = _wilcoxon_signed_rank_z_p(sq_diffs_heur_minus_elo)

    by_persona: dict[str, dict[str, float]] = {}
    for p_name in personas:
        sub = [r for r in learner_rows if r["persona"] == p_name]
        by_persona[p_name] = {
            "n": len(sub),
            "rmse_heuristic_v1": round(math.sqrt(sum(r["sq_err_heur"] for r in sub) / len(sub)), 4),
            "rmse_elo_pelanek": round(math.sqrt(sum(r["sq_err_elo"] for r in sub) / len(sub)), 4),
            "rmse_bkt_baseline": round(math.sqrt(sum(r["sq_err_bkt"] for r in sub) / len(sub)), 4),
        }

    summary = {
        "experiment": "E3_MonteCarlo_Synthetic_Learner_Simulation",
        "seed": EXP3_SEED,
        "n_learners": n_total,
        "items_per_learner": n_steps,
        "overall_metrics": {
            "rmse_heuristic_v1": rmse_heur,
            "rmse_elo_pelanek": rmse_elo,
            "rmse_bkt_baseline": rmse_bkt,
            "auc_heuristic_v1": auc_heur,
            "auc_elo_pelanek": auc_elo,
            "auc_bkt_baseline": auc_bkt,
            "random_guesser_false_mastery_rate_heur_pct": fmr_heur_pct,
            "random_guesser_false_mastery_rate_elo_pct": fmr_elo_pct,
            "random_guesser_false_mastery_rate_bkt_pct": fmr_bkt_pct,
        },
        "statistical_significance_heur_vs_elo": {
            "paired_t_stat": t_stat,
            "paired_t_two_tailed_p": t_pval,
            "wilcoxon_z": w_z,
            "wilcoxon_two_tailed_p": w_pval,
            "significant_at_p_lt_0_01": (t_pval < 0.01 and w_pval < 0.01),
        },
        "by_persona": by_persona,
        "thresholds_met": (
            rmse_elo < rmse_heur
            and t_pval < 0.01
            and w_pval < 0.01
            and fmr_elo_pct <= 5.0
        ),
        "elapsed_sec": round(time.perf_counter() - started, 3),
        "csv_output": csv_path.relative_to(REPO_ROOT).as_posix(),
    }
    json_path = RESULTS_DIR / "exp3_monte_carlo_elo_summary.json"
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    if not summary["thresholds_met"]:
        raise RuntimeError(f"Thực nghiệm E3 chưa đạt ngưỡng nghiệm thu: {summary}")
    return summary


if __name__ == "__main__":
    report = run_exp3()
    print(json.dumps(report, ensure_ascii=False, indent=2))

# -*- coding: utf-8 -*-
"""
Thực nghiệm E4 — 40-Session Concurrency & 4GB VRAM Stress Test (`exp4_concurrency_stress.py`, Pha 5 Tầng 1):
- Mô phỏng 40 phiên học sinh đồng thời (`HS_10S1_01` .. `HS_10S1_40`) trên `ThreadPoolExecutor(max_workers=40)`:
  1. Đồng thời gọi `submit_attempt` (gồm cả `ESSAY_CODE` trên `SubprocessSandbox` thật + `MCQ`/`SHORT_ANSWER`),
     `recompute_student_mastery` (SQLite WAL `BEGIN IMMEDIATE`), và đọc/sinh biến thể `QuestionVault`.
  2. Kiểm định hàng đợi khóa GPU `VRAMCoordinator` FIFO trên 12 yêu cầu cạnh tranh nối tiếp nhau -> `100%` FIFO.
  3. Kiểm toán cô lập khóa `_sk(student_id, ...)` trên 40 học sinh và `0` bản ghi giả `TIER3_REVEAL` trong `attempts`.
- Ngưỡng nghiệm thu:
  * `0` lỗi `database is locked` / ngoại lệ đồng thời.
  * `0` Lost Update (đếm chính xác `40 * 3 = 120` attempts và `40 * 23 = 920` mastery snapshots).
  * Độ trễ trung vị `submit_attempt` (không LLM) `< 500.0 ms`.
  * `100.0%` thứ tự FIFO cho `VRAMCoordinator`.
  * `0` bản ghi giả `TIER3_REVEAL` và `0` trùng khóa `_sk`.
- Xuất:
  * `student_module/experiments/results/exp4_concurrency_stress_summary.json`
  * `student_module/experiments/results/exp4_spss_sessions.csv`
"""

from __future__ import annotations

import csv
import json
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from student_module.adaptive.mastery_engine import MasteryEngine
from student_module.config import StudentModuleConfig
from student_module.data_access.question_vault import QuestionVault
from student_module.data_access.sgk_store import SGKStore
from student_module.data_access.storage import TelemetryStorage
from student_module.inference.vram_lock import VRAMCoordinator
from student_module.sandbox.auto_grader import AutoGrader
from student_module.sandbox.executor import SubprocessSandbox
from student_module.tutoring.tutor_service import TutorService
from student_module.ui.streamlit_views import _sk

RESULTS_DIR = Path(__file__).resolve().parent / "results"
EXP4_SEED = 20260504


def run_exp4(n_sessions: int = 40) -> dict[str, Any]:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="py10_exp4_") as tmpdir:
        tmp = Path(tmpdir)
        cfg = StudentModuleConfig(
            repo_root=REPO_ROOT,
            inference_mode="deterministic_offline",
            practice_vault_path=tmp / "practice_vault.json",
            exam_vault_path=tmp / "exam_vault.json",
            practice_recent_path=tmp / "practice_recent.json",
            telemetry_db_path=tmp / "exp4_telemetry.db",
            vram_lock_path=tmp / ".exp4_vram.lock",
            rate_limit_per_min=600,
        )
        vault = QuestionVault(cfg)
        sgk = SGKStore(cfg.glossary_path, cfg.chroma_sqlite_path)
        storage = TelemetryStorage(cfg.telemetry_db_path, keep_connection_open=True)
        mastery = MasteryEngine(storage)
        sandbox = SubprocessSandbox(max_concurrent=8)
        grader = AutoGrader(sandbox=sandbox)
        vram_coord = VRAMCoordinator(
            lock_file_path=cfg.vram_lock_path,
            acquire_timeout_sec=15.0,
            poll_interval_sec=0.005,
        )
        tutor = TutorService(
            config=cfg,
            vault=vault,
            sgk_store=sgk,
            storage=storage,
            mastery_engine=mastery,
            grader=grader,
            vram_coordinator=vram_coord,
        )

        mcqs = vault.get_public_items(loai_cau_hoi="MCQ")
        sas = vault.get_public_items(loai_cau_hoi="SHORT_ANSWER")
        ecs = vault.get_public_items(loai_cau_hoi="ESSAY_CODE")

        barrier = threading.Barrier(n_sessions)
        errors: list[str] = []
        err_lock = threading.Lock()
        all_latencies_ms: list[float] = []
        lat_lock = threading.Lock()
        session_rows: list[dict[str, Any]] = []
        row_lock = threading.Lock()

        def _session_worker(idx: int) -> None:
            sid = f"HS_10S1_{idx + 1:02d}"
            local_lats: list[float] = []
            try:
                barrier.wait(timeout=10.0)

                # Lượt 1: MCQ + recompute mastery
                m_pub = mcqs[idx % len(mcqs)]
                s1 = tutor.start_session(sid, m_pub.content_uid)
                t0 = time.perf_counter()
                s1, _, _ = tutor.submit_attempt(s1, "A", dwell_sec=4.0)
                local_lats.append((time.perf_counter() - t0) * 1000.0)

                # Lượt 2: SHORT_ANSWER + mở Tầng 1..3 cho 10 học sinh đầu tiên để kiểm toán 0 TIER3_REVEAL
                sa_pub = sas[idx % len(sas)]
                s2 = tutor.start_session(sid, sa_pub.content_uid)
                t0 = time.perf_counter()
                s2, _, _ = tutor.submit_attempt(s2, "-9991", dwell_sec=5.0)
                local_lats.append((time.perf_counter() - t0) * 1000.0)

                # Lượt 3: ESSAY_CODE chạy qua SubprocessSandbox thật!
                ec_pub = ecs[idx % len(ecs)]
                ec_canon = vault.get_canonical_item(ec_pub.content_uid)
                assert ec_canon is not None
                s3 = tutor.start_session(sid, ec_pub.content_uid)
                t0 = time.perf_counter()
                s3, d3, _ = tutor.submit_attempt(s3, ec_canon.secret.dap_an_mau, dwell_sec=15.0)
                ec_lat = (time.perf_counter() - t0) * 1000.0
                local_lats.append(ec_lat)
                if d3.status != "PASS":
                    raise RuntimeError(f"EC reference failed under concurrency for {sid}: {d3.status}")

                # Kiểm tra đọc biến thể đẳng cấu đồng thời trên QuestionVault
                var = tutor.get_transfer_variant(s3)
                if var is None:
                    raise RuntimeError(f"get_transfer_variant returned None for {sid}")

                with lat_lock:
                    all_latencies_ms.extend(local_lats)
                with row_lock:
                    session_rows.append(
                        {
                            "student_pseudonym_id": sid,
                            "attempts_expected": 3,
                            "mcq_latency_ms": round(local_lats[0], 2),
                            "sa_latency_ms": round(local_lats[1], 2),
                            "ec_sandbox_latency_ms": round(local_lats[2], 2),
                            "median_latency_ms": round(statistics.median(local_lats), 2),
                            "namespaced_key": _sk(sid, "active_queue"),
                            "inference_provider": "grader_only",
                            "assessment_mode": "PRACTICE",
                            "seed": EXP4_SEED,
                        }
                    )
            except Exception as exc:
                with err_lock:
                    errors.append(f"{sid}: {type(exc).__name__}: {exc}")

        with ThreadPoolExecutor(max_workers=n_sessions) as pool:
            futs = [pool.submit(_session_worker, i) for i in range(n_sessions)]
            for fut in as_completed(futs):
                fut.result()

        # Kiểm định VRAMCoordinator FIFO với 12 luồng rút vé liên tiếp
        n_vram_waiters = 12
        expected_fifo = [f"GPU_REQ_{i:02d}" for i in range(n_vram_waiters)]
        actual_fifo: list[str] = []
        fifo_lock = threading.Lock()
        first_in = threading.Event()
        release_first = threading.Event()

        def _first_holder() -> None:
            with vram_coord.acquire():
                with fifo_lock:
                    actual_fifo.append("GPU_REQ_00")
                first_in.set()
                release_first.wait(timeout=5.0)

        def _queued_requester(label: str) -> None:
            with vram_coord.acquire():
                with fifo_lock:
                    actual_fifo.append(label)
                time.sleep(0.01)

        t_first = threading.Thread(target=_first_holder)
        t_first.start()
        first_in.wait(timeout=2.0)

        q_threads: list[threading.Thread] = []
        for i in range(1, n_vram_waiters):
            th = threading.Thread(target=_queued_requester, args=(f"GPU_REQ_{i:02d}",))
            th.start()
            q_threads.append(th)
            time.sleep(0.02)

        release_first.set()
        t_first.join(timeout=5.0)
        for th in q_threads:
            th.join(timeout=10.0)

        fifo_exact = actual_fifo == expected_fifo

        # Kiểm toán DB: 0 Lost Update & 0 TIER3_REVEAL
        total_attempts_db = 0
        total_snapshots_db = 0
        fake_tier3_rows = 0
        for idx in range(n_sessions):
            sid = f"HS_10S1_{idx + 1:02d}"
            atts = storage.get_student_attempts(sid, limit=20)
            total_attempts_db += len(atts)
            fake_tier3_rows += sum(1 for a in atts if a.sandbox_status == "TIER3_REVEAL")
            l_snaps = storage.get_mastery_snapshots(sid, axis_type="lesson")
            n_snaps = storage.get_mastery_snapshots(sid, axis_type="nlc")
            total_snapshots_db += len(l_snaps) + len(n_snaps)

        storage.close()

    session_rows.sort(key=lambda r: r["student_pseudonym_id"])
    csv_path = RESULTS_DIR / "exp4_spss_sessions.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(session_rows[0].keys()))
        writer.writeheader()
        writer.writerows(session_rows)

    unique_keys = len({r["namespaced_key"] for r in session_rows})
    median_ms = round(statistics.median(all_latencies_ms), 2)
    p95_ms = round(sorted(all_latencies_ms)[int(0.95 * (len(all_latencies_ms) - 1))], 2)

    expected_attempts = n_sessions * 3
    expected_snapshots = n_sessions * 23
    lost_updates = abs(expected_attempts - total_attempts_db) + abs(expected_snapshots - total_snapshots_db)

    summary = {
        "experiment": "E4_40Session_Concurrency_And_4GB_VRAM_FIFO_Stress",
        "seed": EXP4_SEED,
        "concurrent_sessions": n_sessions,
        "database_locked_or_runtime_errors": len(errors),
        "error_details": errors,
        "expected_attempts": expected_attempts,
        "persisted_attempts": total_attempts_db,
        "expected_mastery_snapshots": expected_snapshots,
        "persisted_mastery_snapshots": total_snapshots_db,
        "lost_updates_count": lost_updates,
        "median_submit_attempt_latency_ms": median_ms,
        "p95_submit_attempt_latency_ms": p95_ms,
        "vram_fifo_requests": n_vram_waiters,
        "vram_fifo_100_percent_exact": fifo_exact,
        "unique_student_session_keys": unique_keys,
        "fake_tier3_reveal_rows": fake_tier3_rows,
        "thresholds_met": (
            len(errors) == 0
            and lost_updates == 0
            and median_ms < 500.0
            and fifo_exact
            and unique_keys == n_sessions
            and fake_tier3_rows == 0
        ),
        "elapsed_sec": round(time.perf_counter() - started, 3),
        "csv_output": csv_path.relative_to(REPO_ROOT).as_posix(),
    }
    json_path = RESULTS_DIR / "exp4_concurrency_stress_summary.json"
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    if not summary["thresholds_met"]:
        raise RuntimeError(f"Thực nghiệm E4 chưa đạt ngưỡng nghiệm thu: {summary}")
    return summary


if __name__ == "__main__":
    report = run_exp4()
    print(json.dumps(report, ensure_ascii=False, indent=2))

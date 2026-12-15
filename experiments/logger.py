import contextlib
import csv
import json
import os
import tempfile
import threading
from datetime import datetime
from typing import Any

if os.name == "nt":
    import msvcrt
else:
    import fcntl

# Định vị thư mục chuẩn (tương đối theo gốc repo)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPERIMENTS_DIR = os.path.join(BASE_DIR, "experiments")
LOG_CSV_PATH = os.path.join(EXPERIMENTS_DIR, "system_logs.csv")
PENDING_MERGE_PATH = os.path.join(EXPERIMENTS_DIR, "system_logs_pending_merge.jsonl")

CSV_COLUMNS = [
    "timestamp",
    "bai_hoc",
    "muc_do",
    "loai_cau_hoi",
    "rule_pass",
    "sandbox_verified",
    "fuzzy_score",
    "retry_count",
    "latency_sec",
    "trang_thai_duyet",
    "inference_provider",
]

_LOGGER_LOCK = threading.RLock()


@contextlib.contextmanager
def _cross_process_csv_lock(target_path: str):
    lock_path = f"{target_path}.lock"
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(lock_path, flags, 0o600)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\x00")
        if os.name == "nt":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def _normalize_row(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "timestamp": str(raw.get("timestamp", "")),
        "bai_hoc": str(raw.get("bai_hoc", "")),
        "muc_do": str(raw.get("muc_do", "")),
        "loai_cau_hoi": str(raw.get("loai_cau_hoi", "")).upper(),
        "rule_pass": raw.get("rule_pass", False),
        "sandbox_verified": raw.get("sandbox_verified", False),
        "fuzzy_score": raw.get("fuzzy_score", 0.0),
        "retry_count": raw.get("retry_count", 0),
        "latency_sec": raw.get("latency_sec", 0.0),
        "trang_thai_duyet": str(raw.get("trang_thai_duyet", "CHO_DUYET")),
        "inference_provider": str(raw.get("inference_provider") or "local_ollama"),
    }


def _atomic_write_csv_rows(target_path: str, rows: list[dict[str, Any]]) -> None:
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".sys_logs_", suffix=".csv.tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            for r in rows:
                writer.writerow(_normalize_row(r))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _read_existing_rows_unlocked(csv_path: str) -> list[dict[str, str]]:
    if not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0:
        return []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        out: list[dict[str, str]] = []
        for r in reader:
            clean = {k: v for k, v in r.items() if k is not None}
            clean.setdefault("inference_provider", "local_ollama")
            out.append(clean)
        return out


def _enqueue_pending_action(action: dict[str, Any]) -> None:
    os.makedirs(EXPERIMENTS_DIR, exist_ok=True)
    with open(PENDING_MERGE_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(action, ensure_ascii=False) + "\n")
        fh.flush()


def _drain_pending_into_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    if not os.path.exists(PENDING_MERGE_PATH) or os.path.getsize(PENDING_MERGE_PATH) == 0:
        return rows, False
    changed = False
    try:
        with open(PENDING_MERGE_PATH, "r", encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return rows, False

    for ln in lines:
        try:
            evt = json.loads(ln)
        except json.JSONDecodeError:
            continue
        op = evt.get("op")
        if op == "append" and isinstance(evt.get("row"), dict):
            rows.append(_normalize_row(evt["row"]))
            changed = True
        elif op == "update_status":
            ts = str(evt.get("timestamp", ""))
            st = str(evt.get("trang_thai_duyet", "DA_DUYET"))
            for r in reversed(rows):
                if r.get("timestamp") == ts:
                    r["trang_thai_duyet"] = st
                    changed = True
                    break
    return rows, changed


def _ensure_csv_exists() -> None:
    os.makedirs(EXPERIMENTS_DIR, exist_ok=True)
    if not os.path.exists(LOG_CSV_PATH) or os.path.getsize(LOG_CSV_PATH) == 0:
        _atomic_write_csv_rows(LOG_CSV_PATH, [])


def log_generation_event(
    bai_hoc: str,
    muc_do: str,
    loai_cau_hoi: str,
    rule_pass: bool,
    sandbox_verified: bool,
    fuzzy_score: float,
    retry_count: int,
    latency_sec: float,
    trang_thai_duyet: str = "CHO_DUYET",
    timestamp: str | None = None,
    inference_provider: str = "local_ollama",
) -> dict[str, Any]:
    """
    Ghi một dòng thông số thực nghiệm (kèm `inference_provider`) vào `experiments/system_logs.csv`
    theo cơ chế ghi nguyên tử có khóa tệp; nếu tệp đích đang bị Excel khóa ngoài OS, xếp vào
    `system_logs_pending_merge.jsonl` và tự động gộp lại ở lượt ghi kế tiếp (`NCKH-08`, `STOR-05`).
    """
    ts = timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = {
        "timestamp": ts,
        "bai_hoc": str(bai_hoc),
        "muc_do": str(muc_do),
        "loai_cau_hoi": str(loai_cau_hoi).upper(),
        "rule_pass": bool(rule_pass),
        "sandbox_verified": bool(sandbox_verified),
        "fuzzy_score": round(float(fuzzy_score), 3),
        "retry_count": int(retry_count),
        "latency_sec": round(float(latency_sec), 2),
        "trang_thai_duyet": str(trang_thai_duyet),
        "inference_provider": str(inference_provider or "local_ollama"),
    }
    with _LOGGER_LOCK:
        with _cross_process_csv_lock(LOG_CSV_PATH):
            try:
                existing: list[dict[str, Any]] = [
                    dict(r) for r in _read_existing_rows_unlocked(LOG_CSV_PATH)
                ]
                existing, drained = _drain_pending_into_rows(existing)
                existing.append(row)
                _atomic_write_csv_rows(LOG_CSV_PATH, existing)
                if drained and os.path.exists(PENDING_MERGE_PATH):
                    try:
                        os.remove(PENDING_MERGE_PATH)
                    except OSError:
                        pass
            except PermissionError:
                _enqueue_pending_action({"op": "append", "row": row})
                print(
                    f"   ⚠️ system_logs.csv đang bị khóa (Excel đang mở) -> đã xếp hàng chờ tự gộp tại {PENDING_MERGE_PATH}",
                    flush=True,
                )
    return row


def update_approval_status(timestamp: str, trang_thai_duyet: str = "DA_DUYET") -> bool:
    """Cập nhật nguyên tử trạng thái phê duyệt của dòng log theo timestamp (khi Giáo viên bấm Phê duyệt)."""
    with _LOGGER_LOCK:
        with _cross_process_csv_lock(LOG_CSV_PATH):
            try:
                if not os.path.exists(LOG_CSV_PATH) and not os.path.exists(PENDING_MERGE_PATH):
                    return False
                rows: list[dict[str, Any]] = [
                    dict(r) for r in _read_existing_rows_unlocked(LOG_CSV_PATH)
                ]
                rows, drained = _drain_pending_into_rows(rows)
                updated = False
                for r in reversed(rows):
                    if r.get("timestamp") == timestamp:
                        r["trang_thai_duyet"] = trang_thai_duyet
                        updated = True
                        break
                if updated or drained:
                    _atomic_write_csv_rows(LOG_CSV_PATH, rows)
                    if drained and os.path.exists(PENDING_MERGE_PATH):
                        try:
                            os.remove(PENDING_MERGE_PATH)
                        except OSError:
                            pass
                return updated
            except PermissionError:
                _enqueue_pending_action(
                    {
                        "op": "update_status",
                        "timestamp": timestamp,
                        "trang_thai_duyet": trang_thai_duyet,
                    }
                )
                return True


def read_logs() -> list[dict[str, str]]:
    """Đọc toàn bộ lịch sử log thực nghiệm (kèm gộp nguyên tử không mất bản ghi nếu có hàng đợi chờ)."""
    with _LOGGER_LOCK:
        with _cross_process_csv_lock(LOG_CSV_PATH):
            try:
                rows: list[dict[str, Any]] = [
                    dict(r) for r in _read_existing_rows_unlocked(LOG_CSV_PATH)
                ]
            except PermissionError:
                rows = []
            rows, drained = _drain_pending_into_rows(rows)
            if drained:
                try:
                    _atomic_write_csv_rows(LOG_CSV_PATH, rows)
                    if os.path.exists(PENDING_MERGE_PATH):
                        os.remove(PENDING_MERGE_PATH)
                except OSError:
                    pass
            return [{k: str(v) for k, v in _normalize_row(r).items()} for r in rows]


if __name__ == "__main__":
    _ensure_csv_exists()
    print(f"Logger sẵn sàng tại: {LOG_CSV_PATH} | Cột: {CSV_COLUMNS} | Số dòng hiện có: {len(read_logs())}")

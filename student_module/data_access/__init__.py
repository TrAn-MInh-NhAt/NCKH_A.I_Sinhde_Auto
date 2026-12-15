# -*- coding: utf-8 -*-
"""Gói data_access: Dual-Vault, Zero-VRAM SGKStore và SQLite WAL TelemetryStorage."""

from student_module.data_access.question_vault import (
    ContaminationError,
    QuestionVault,
    atomic_write_json,
    atomic_write_text,
    cross_process_file_lock,
)
from student_module.data_access.sgk_store import SGKStore
from student_module.data_access.storage import (
    RateLimitExceededError,
    SCHEMA_USER_VERSION,
    SlidingWindowRateLimiter,
    TelemetryStorage,
    hash_access_secret,
    verify_access_secret,
)

__all__ = [
    "ContaminationError",
    "QuestionVault",
    "RateLimitExceededError",
    "SCHEMA_USER_VERSION",
    "SGKStore",
    "SlidingWindowRateLimiter",
    "TelemetryStorage",
    "atomic_write_json",
    "atomic_write_text",
    "cross_process_file_lock",
    "hash_access_secret",
    "verify_access_secret",
]

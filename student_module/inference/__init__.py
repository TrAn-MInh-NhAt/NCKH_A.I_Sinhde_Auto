# -*- coding: utf-8 -*-
"""Gói suy luận Dual-Profile, điều phối 4GB VRAM và tường lửa Redaction PII."""

from student_module.inference.adapter import (
    MAX_PROMPT_TOKENS,
    DeterministicTemplateAdapter,
    InferenceAdapter,
    OllamaLocalAdapter,
    PrivacyRedactedAPIAdapter,
    build_socratic_messages,
    create_inference_adapter,
    estimate_tokens,
)
from student_module.inference.redactor import PayloadRedactor, scrub_vietnamese_pii
from student_module.inference.vram_lock import VRAMCoordinator, VRAMLockTimeoutError

__all__ = [
    "MAX_PROMPT_TOKENS",
    "VRAMCoordinator",
    "VRAMLockTimeoutError",
    "PayloadRedactor",
    "scrub_vietnamese_pii",
    "InferenceAdapter",
    "DeterministicTemplateAdapter",
    "OllamaLocalAdapter",
    "PrivacyRedactedAPIAdapter",
    "build_socratic_messages",
    "create_inference_adapter",
    "estimate_tokens",
]

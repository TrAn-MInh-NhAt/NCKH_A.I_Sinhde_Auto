# -*- coding: utf-8 -*-
"""Gói cầu nối REST API FastAPI (`student_module/api`) tích hợp vào `TinHoc10_LMS`."""

from student_module.api.lms_bridge_router import (
    LMSStudentBridge,
    clean_sgk_ocr_artifacts,
    get_lms_student_bridge,
    reset_lms_student_bridge_for_tests,
    resolve_student_pseudonym,
    router,
)

__all__ = [
    "LMSStudentBridge",
    "clean_sgk_ocr_artifacts",
    "get_lms_student_bridge",
    "reset_lms_student_bridge_for_tests",
    "resolve_student_pseudonym",
    "router",
]

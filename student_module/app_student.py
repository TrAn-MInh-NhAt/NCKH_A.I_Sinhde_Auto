# -*- coding: utf-8 -*-
"""
Điểm khởi chạy độc lập (Standalone Entrypoint) cho Phân hệ Học sinh Tin học 10.

Chạy từ thư mục gốc kho mã nguồn `NCKH_A.I_Sinhde_Auto`:
    streamlit run student_module/app_student.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Bảo đảm thư mục gốc repo nằm trong sys.path khi chạy `streamlit run student_module/app_student.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import streamlit as st

from student_module.config import load_config
from student_module.ui.streamlit_views import render_student_portal


def main() -> None:
    st.set_page_config(
        page_title="Gia sư Python 10 — Socratic 3 Tầng & Cá nhân hóa NLc",
        page_icon="🎓",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    cfg = load_config(repo_root=_REPO_ROOT)
    render_student_portal(vram_lock=None, repo_root=_REPO_ROOT, config=cfg)


if __name__ == "__main__":
    main()

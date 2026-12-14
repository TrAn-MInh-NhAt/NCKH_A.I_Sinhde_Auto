# -*- coding: utf-8 -*-
"""
student_module: Phân hệ Học sinh Độc lập (Ý tưởng 2 + Ý tưởng 6)
cho dự án NCKH_A.I_Sinhde_Auto (Tin học 10 - Chủ đề F, Bài 16–32).

Gói này hoàn toàn độc lập với mã nguồn phân hệ Giáo viên (v3.0.0) và không
yêu cầu chỉnh sửa bất kỳ tệp gốc nào để chạy độc lập hoặc kiểm thử.
"""

from student_module.config import StudentModuleConfig, load_config, load_dotenv_file

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "StudentModuleConfig",
    "load_config",
    "load_dotenv_file",
]

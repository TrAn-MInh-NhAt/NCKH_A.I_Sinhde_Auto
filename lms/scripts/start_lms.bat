@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0.."
title TinHoc10 LMS - Khoa Toan Tin UED
if exist "..\python_portable\python.exe" (
    "..\python_portable\python.exe" -u scripts\launch_lms.py
) else if exist "python_portable\python.exe" (
    "python_portable\python.exe" -u scripts\launch_lms.py
) else if exist "..\venv\Scripts\python.exe" (
    "..\venv\Scripts\python.exe" -u scripts\launch_lms.py
) else if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" -u scripts\launch_lms.py
) else (
    python -u scripts\launch_lms.py
)
echo.
pause

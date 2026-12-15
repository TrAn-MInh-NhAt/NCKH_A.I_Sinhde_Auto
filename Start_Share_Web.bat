@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title AI Sinh De Tin 10 - Chia Se Cong Khai (Cloudflare Tunnel)
if exist ".\venv\Scripts\python.exe" (
    .\venv\Scripts\python.exe -u launch_public.py
) else (
    python -u launch_public.py
)
echo.
pause

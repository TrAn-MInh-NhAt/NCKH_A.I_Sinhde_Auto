@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Dong goi TinHoc10 LMS Portable
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0packaging\build_portable.ps1"
echo.
pause

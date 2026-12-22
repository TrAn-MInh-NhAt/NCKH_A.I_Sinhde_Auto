@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title Cai dat Local AI (Ollama + llama3.2_tinhoc10) - TinHoc10 LMS

echo ============================================================================
echo   CAI DAT LOCAL AI CUC BO (OLLAMA + LLAMA3.2_TINHOC10 + NOMIC-EMBED-TEXT)
echo   Chay 100%% offline tren may ca nhan (khuyen nghi GPU >= 4GB VRAM)
echo ============================================================================
echo.

set "OLLAMA_EXE="
where ollama >nul 2>&1
if %ERRORLEVEL%==0 (
    for /f "delims=" %%I in ('where ollama') do set "OLLAMA_EXE=%%I"
)
if not defined OLLAMA_EXE (
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA_EXE=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
)
if not defined OLLAMA_EXE (
    if exist "%ProgramFiles%\Ollama\ollama.exe" set "OLLAMA_EXE=%ProgramFiles%\Ollama\ollama.exe"
)

if not defined OLLAMA_EXE (
    echo [1/4] May tinh chua cai Ollama. Dang tai bo cai chinh thuc...
    powershell -NoProfile -Command "try { Invoke-WebRequest -Uri 'https://ollama.com/download/OllamaSetup.exe' -OutFile '$env:TEMP\OllamaSetup.exe' -UseBasicParsing; exit 0 } catch { exit 1 }"
    if exist "%TEMP%\OllamaSetup.exe" (
        echo      Dang mo trinh cai dat OllamaSetup.exe. Hay bam Install va doi hoan tat...
        start /wait "" "%TEMP%\OllamaSetup.exe"
    ) else (
        echo [LOI] Khong tai duoc OllamaSetup.exe. Hay tai thu cong tai https://ollama.com/download
        pause
        exit /b 1
    )
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA_EXE=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
)

if not defined OLLAMA_EXE (
    echo [CANH BAO] Khong tim thay ollama.exe sau khi cai. Hay khoi dong lai may hoac mo Ollama thu cong.
    pause
    exit /b 1
)

echo [1/4] Da tim thay Ollama: "%OLLAMA_EXE%"
echo [2/4] Dang kiem tra & bat dich vu Ollama cuc bo...
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:11434/api/tags' -UseBasicParsing -TimeoutSec 2; exit 0 } catch { exit 1 }"
if not %ERRORLEVEL%==0 (
    start "" /B "%OLLAMA_EXE%" serve >nul 2>&1
    timeout /t 4 /nobreak >nul
)

echo [3/4] Dang tai mo hinh nen tang (llama3.2:latest va nomic-embed-text:latest)...
echo       (Chi tai 1 lan duy nhat ~2.3 GB, vui long giu ket noi mang...)
"%OLLAMA_EXE%" pull llama3.2:latest
if not %ERRORLEVEL%==0 (
    echo [LOI] Tai llama3.2:latest that bai! Kiem tra mang hoac dung luong o C.
    pause
    exit /b 1
)
"%OLLAMA_EXE%" pull nomic-embed-text:latest
if not %ERRORLEVEL%==0 (
    echo [LOI] Tai nomic-embed-text:latest that bai!
    pause
    exit /b 1
)

echo [4/4] Dang tao mo hinh chuyen biet Tin hoc 10 (llama3.2_tinhoc10) tu Modelfile...
"%OLLAMA_EXE%" create llama3.2_tinhoc10 -f "%~dp0Modelfile"
if not %ERRORLEVEL%==0 (
    echo [LOI] Khong tao duoc model llama3.2_tinhoc10!
    pause
    exit /b 1
)

echo.
echo ============================================================================
echo   HOAN TAT CAI DAT LOCAL AI! Ban co the mo Start_TinHoc10_LMS.bat ngay.
echo ============================================================================
set /p RUN_NOW="Ban co muon mo TinHoc10 LMS ngay bay gio khong? (Y/N): "
if /I "%RUN_NOW%"=="Y" (
    call "%~dp0Start_TinHoc10_LMS.bat"
)

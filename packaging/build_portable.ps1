# ==============================================================================
# Kịch bản đóng gói TinHoc10 LMS Portable (Chạy trực tiếp trên mọi máy Windows)
# Tạo thư mục dist\TinHoc10_LMS_Portable\ + tệp nén dist\TinHoc10_LMS_Portable.zip
# ==============================================================================

param(
    [switch]$SkipZip
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DistRoot = Join-Path $RepoRoot "dist"
$PkgDir   = Join-Path $DistRoot "TinHoc10_LMS_Portable"
$ZipPath  = Join-Path $DistRoot "TinHoc10_LMS_Portable.zip"
$CacheDir = Join-Path $PSScriptRoot ".cache"
$PyEmbedZip = Join-Path $CacheDir "python-3.11.9-embed-amd64.zip"
$GetPipPy   = Join-Path $CacheDir "get-pip.py"
$PyDir      = Join-Path $PkgDir "python_portable"

New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
New-Item -ItemType Directory -Force -Path $DistRoot | Out-Null

Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host "  DONG GOI TINHOC10 LMS PORTABLE (CHAY LOCAL KHONG CAN PYTHON)" -ForegroundColor Cyan
Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host "[1/6] Kiem tra & tai Python 3.11.9 Embeddable + get-pip.py..."

if (-not (Test-Path $PyEmbedZip)) {
    Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip" -OutFile $PyEmbedZip -UseBasicParsing
}
if (-not (Test-Path $GetPipPy)) {
    Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $GetPipPy -UseBasicParsing
}

Write-Host "[2/6] Tao thu muc sach tai $PkgDir ..."
if (Test-Path $PkgDir) {
    Remove-Item -Recurse -Force $PkgDir
}
New-Item -ItemType Directory -Force -Path $PkgDir | Out-Null
New-Item -ItemType Directory -Force -Path $PyDir | Out-Null

Expand-Archive -Path $PyEmbedZip -DestinationPath $PyDir -Force

# Cấu hình python311._pth cho phép site-packages + import core/, student_module/, lms/
$PthFile = Join-Path $PyDir "python311._pth"
@"
python311.zip
.
Lib\site-packages
..
..\lms
import site
"@ | Set-Content -Path $PthFile -Encoding ASCII

$PyExe = Join-Path $PyDir "python.exe"

Write-Host "[3/6] Cai dat pip va thu vien runtime vao python_portable..."
& $PyExe $GetPipPy --no-warn-script-location
if ($LASTEXITCODE -ne 0) { throw "Cai pip that bai!" }

$PortableReqs = Join-Path $PSScriptRoot "requirements-portable.txt"
& $PyExe -m pip install --no-cache-dir --no-warn-script-location -r $PortableReqs
if ($LASTEXITCODE -ne 0) { throw "Cai thu vien portable that bai!" }

Write-Host "[4/6] Sao chep ma nguon sach & du lieu kien thuc..."

function Copy-CleanTree {
    param([string]$Src, [string]$Dst)
    if (-not (Test-Path $Src)) { return }
    New-Item -ItemType Directory -Force -Path $Dst | Out-Null
    $null = robocopy $Src $Dst /E /XD __pycache__ .pytest_cache .venv venv .git tools exports uploads /XF *.pyc *.pyo *.db *.db-wal *.db-shm *.lock *.log .env .secret_key tunnel_state.json
    if ($LASTEXITCODE -gt 7) { throw "Robocopy that bai tai $Src (code $LASTEXITCODE)" }
}

Copy-CleanTree (Join-Path $RepoRoot "core") (Join-Path $PkgDir "core")
Copy-CleanTree (Join-Path $RepoRoot "lms") (Join-Path $PkgDir "lms")
Copy-CleanTree (Join-Path $RepoRoot "student_module") (Join-Path $PkgDir "student_module")

# Không copy bộ tests lớn của student_module nếu muốn gọn nhẹ, nhưng giữ lại __init__ không lỗi
$StuTests = Join-Path $PkgDir "student_module\tests"
if (Test-Path $StuTests) { Remove-Item -Recurse -Force $StuTests }

# Sao chép data cần thiết (ChromaDB v2 sạch, từ điển, ma trận, mẫu đề)
$DataSrc = Join-Path $RepoRoot "data"
$DataDst = Join-Path $PkgDir "data"
New-Item -ItemType Directory -Force -Path $DataDst | Out-Null
Copy-CleanTree (Join-Path $DataSrc "chroma_db_v2") (Join-Path $DataDst "chroma_db_v2")
Copy-CleanTree (Join-Path $DataSrc "sample_exams") (Join-Path $DataDst "sample_exams")
foreach ($f in @("grounded_glossary.json", "ma_tran_de.json", "exam_templates.json")) {
    $fp = Join-Path $DataSrc $f
    if (Test-Path $fp) { Copy-Item $fp -Destination (Join-Path $DataDst $f) -Force }
}
"[]" | Set-Content -Path (Join-Path $DataDst "recent_blueprints.json") -Encoding UTF8
"[]" | Set-Content -Path (Join-Path $DataDst "recent_concepts.json") -Encoding UTF8

# Sao chép experiments/logger tối thiểu để core.exam_assembler import không lỗi (không copy log cá nhân)
$ExpDst = Join-Path $PkgDir "experiments"
New-Item -ItemType Directory -Force -Path $ExpDst | Out-Null
if (Test-Path (Join-Path $RepoRoot "experiments\__init__.py")) {
    Copy-Item (Join-Path $RepoRoot "experiments\__init__.py") -Destination $ExpDst -Force
} else {
    "" | Set-Content -Path (Join-Path $ExpDst "__init__.py") -Encoding UTF8
}
Copy-Item (Join-Path $RepoRoot "experiments\logger.py") -Destination $ExpDst -Force

# Đảm bảo cấu trúc storage sạch trong lms/
New-Item -ItemType Directory -Force -Path (Join-Path $PkgDir "lms\storage\exports") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $PkgDir "lms\storage\uploads") | Out-Null
"" | Set-Content -Path (Join-Path $PkgDir "lms\storage\exports\.gitkeep") -Encoding ASCII
"" | Set-Content -Path (Join-Path $PkgDir "lms\storage\uploads\.gitkeep") -Encoding ASCII

# Công cụ Cloudflare (tùy chọn chia sẻ Internet cho học sinh)
$ToolsSrc = Join-Path $RepoRoot "tools\cloudflared.exe"
if (Test-Path $ToolsSrc) {
    New-Item -ItemType Directory -Force -Path (Join-Path $PkgDir "tools") | Out-Null
    Copy-Item $ToolsSrc -Destination (Join-Path $PkgDir "tools\cloudflared.exe") -Force
}

# Tệp gốc & khởi chạy 1-click
foreach ($rootFile in @("Modelfile", ".env.example", "LICENSE", "README.md", "Start_TinHoc10_LMS.bat", "Cai_Dat_Local_AI.bat")) {
    $rf = Join-Path $RepoRoot $rootFile
    if (Test-Path $rf) { Copy-Item $rf -Destination (Join-Path $PkgDir $rootFile) -Force }
}

# Tạo file hướng dẫn nhanh ngay ngoài thư mục giải nén
@"
TINHOC10 LMS - BAN CHAY PORTABLE CUC BO (KHONG CAN CAI PYTHON)
Don vi: Khoa Toan - Tin, Truong Dai hoc Su pham - Dai hoc Da Nang
Nhom tac gia: Tran Minh Nhat, Pham Ky Hai, Nguyen Huu Loc | GVHD: TS. Doan Duy Binh
================================================================================

HUONG DAN SU DUNG TRONG 2 BUOC:

1. CHAY WEB CUC BO NGAY LAP TUC:
   - Nhap dup file: Start_TinHoc10_LMS.bat
   - Trinh duyet se tu dong mo tai: http://127.0.0.1:8000
   - He thong da co san:
     + Giao vien (mac dinh): gv.tinhoc@tinhoc10.edu.vn / Teacher@123 (TS. Doan Duy Binh)
     + Hoc sinh mau       : hs01@tinhoc10.edu.vn / Student@123 (Ma lop 10A1: TIN10A1)
     + Quan tri (Admin)   : admin@tinhoc10.edu.vn / Admin@123
   - Khi co mang, link Cloudflare cho hoc sinh vao lam tu xa cung se tu dong
     dang ky trong nen va tu copy vao Clipboard (chi can Ctrl + V de gui).

2. BAT CHAY LOCAL AI 100% OFFLINE (LAN DAU TREN MAY MOI):
   - Neu may ban chua cai Ollama hoac chua co model llama3.2_tinhoc10:
     Nhap dup file: Cai_Dat_Local_AI.bat
     (Tu dong cai Ollama + tai llama3.2, nomic-embed-text + tao llama3.2_tinhoc10).
   - Neu may khong co GPU manh: van dung ngay duoc 157 Blueprints offline trong
     Studio hoac chon tuy chon phu Cloud API (nhap API Key theo phien).
"@ | Set-Content -Path (Join-Path $PkgDir "HUONG_DAN_CHAY_NHANH.txt") -Encoding UTF8

Write-Host "[5/6] Kiem thu chay thu truc tiep bang python_portable..."
Push-Location (Join-Path $PkgDir "lms")
try {
    $env:LMS_DISABLE_TUNNEL = "1"
    $env:PYTHONUTF8 = "1"
    $smoke = @'
import sys
from fastapi.testclient import TestClient
from core.symbolic_engine import _build_registry
from backend.main import app
from backend.core_adapter import get_core_status
from backend.code_grader import run_student_code_isolated

reg = _build_registry()
bp_cnt = len({fn for fns in reg.values() for fn in fns})
assert bp_cnt == 157, f"Unexpected blueprints: {bp_cnt}"

st = get_core_status()
assert st["core_available"] and st["blueprint_count"] == 157, st

sb = run_student_code_isolated("import math\nprint(int(math.sqrt(144)))", "")
assert sb["ok"] and sb["stdout"].strip() == "12", sb

with TestClient(app) as c:
    h = c.get("/api/health")
    assert h.status_code == 200, h.text
    r = c.post("/api/auth/login", json={"email": "gv.tinhoc@tinhoc10.edu.vn", "password": "Teacher@123"})
    assert r.status_code == 200, r.text
    expected_name = "TS. \u0110o\u00e0n Duy B\u00ecnh"
    assert r.json()["user"]["full_name"] == expected_name, r.json()
    ex_res = c.get("/api/exams")
    assert ex_res.status_code == 200 and ex_res.json()["exams"], ex_res.text
    ex_id = ex_res.json()["exams"][0]["id"]
    a4 = c.get(f"/api/exams/{ex_id}/preview-a4")
    assert a4.status_code == 200 and "S\u1ede GI\u00c1O D\u1ee4C" in a4.text, a4.status_code
print("PORTABLE_SMOKE_TEST_OK: blueprints=", bp_cnt)
'@
    $smoke | & $PyExe -
    if ($LASTEXITCODE -ne 0) { throw "Smoke test ban Portable that bai!" }
} finally {
    Pop-Location
    Remove-Item Env:\LMS_DISABLE_TUNNEL -ErrorAction SilentlyContinue
}

# Xóa CSDL tạo ra lúc smoke test để máy người tải về luôn sạch từ đầu
Get-ChildItem (Join-Path $PkgDir "lms\storage") -Filter "lms.db*" | Remove-Item -Force -ErrorAction SilentlyContinue
Get-ChildItem (Join-Path $PkgDir "lms\storage") -Filter "*.json" | Remove-Item -Force -ErrorAction SilentlyContinue

$FolderMB = [math]::Round(((Get-ChildItem $PkgDir -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
Write-Host "      -> Dung luong thu muc Portable: $FolderMB MB" -ForegroundColor Green

if (-not $SkipZip) {
    Write-Host "[6/6] Dang nen thanh $ZipPath ..."
    if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
    Compress-Archive -Path $PkgDir -DestinationPath $ZipPath -CompressionLevel Optimal
    $ZipMB = [math]::Round(((Get-Item $ZipPath).Length / 1MB), 1)
    Write-Host "==============================================================" -ForegroundColor Green
    Write-Host "  DONG GOI THANH CONG!" -ForegroundColor Green
    Write-Host "  Thu muc chay thu : $PkgDir ($FolderMB MB)" -ForegroundColor Green
    Write-Host "  File ZIP gui di  : $ZipPath ($ZipMB MB)" -ForegroundColor Green
    Write-Host "==============================================================" -ForegroundColor Green
}

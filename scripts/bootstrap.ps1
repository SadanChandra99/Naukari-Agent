# Naukri Agent - one-click start for Windows.  Modes: app (default), ui (UI only), container (backend container + UI on this PC). Needs NOTHING pre-installed (no Python, no Node, no admin rights).
# Downloads a private copy of Python 3.12 (via the small `uv` tool) into .runtime\, builds .venv, then runs scripts\launch.py
# (packages, Chromium, access token, free port, opens your browser). Run it by double-clicking start.bat.
param([ValidateSet('app', 'ui', 'container')] [string] $Mode = 'app', [Parameter(ValueFromRemainingArguments = $true)] $Rest)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is ~50x faster without the progress bar
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch { }   # TLS 1.2 for old Windows PowerShell

function Say($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Fail($m) {
    Write-Host ""
    Write-Host "ERROR: $m" -ForegroundColor Red
    Write-Host "       If this keeps happening: check your internet / VPN / proxy / antivirus, then run start.bat again." -ForegroundColor Yellow
    Write-Host "       Docker works too:  docker compose up -d   (see docs\DOCKER.md)" -ForegroundColor Yellow
    exit 1
}

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Rt = Join-Path $Root '.runtime'
New-Item -ItemType Directory -Force $Rt | Out-Null
# everything the app installs stays inside this folder; a Python from somewhere else on the PC is never used (that is what broke before)
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Rt 'python'
$env:UV_CACHE_DIR = Join-Path $Rt 'uv-cache'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_NO_PROGRESS = '1'

# ---- 1. uv (single small .exe) ----------------------------------------------------------------------------------------
$Uv = Join-Path $Rt 'uv\uv.exe'
if (-not (Test-Path $Uv)) {
    $arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    $target = if ($arch -eq 'ARM64') { 'aarch64-pc-windows-msvc' } else { 'x86_64-pc-windows-msvc' }
    $url = "https://github.com/astral-sh/uv/releases/latest/download/uv-$target.zip"
    Say "Downloading the Python installer tool (one time, ~20 MB)"
    $zip = Join-Path $Rt 'uv.zip'
    $tmp = Join-Path $Rt 'uv-tmp'
    try {
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
        Expand-Archive -Path $zip -DestinationPath $tmp -Force
        $found = Get-ChildItem -Path $tmp -Recurse -Filter 'uv.exe' | Select-Object -First 1
        if (-not $found) { throw 'uv.exe was not in the download' }
        New-Item -ItemType Directory -Force (Split-Path $Uv) | Out-Null
        Copy-Item $found.FullName $Uv -Force
    } catch { Fail "could not download the Python installer tool ($($_.Exception.Message)). URL: $url" }
    finally { Remove-Item -Force -ErrorAction SilentlyContinue $zip; Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmp }
}

# ---- UI-only modes (start-ui.bat / start-container.bat): no virtual environment or packages needed (standard library only) ----
if ($Mode -ne 'app') {
    $env:PYTHONUTF8 = '1'
    $env:NAUKRI_UV = $Uv
    $flag = @(); if ($Mode -eq 'container') { $flag = @('--container') }
    & $Uv run --no-project --python 3.12 (Join-Path $Root 'scripts\ui_server.py') @flag @Rest
    exit $LASTEXITCODE
}

# ---- 2. private Python 3.12 + virtual environment ---------------------------------------------------------------------
$Vpy = Join-Path $Root '.venv\Scripts\python.exe'
$good = $false
if (Test-Path $Vpy) {
    try { & $Vpy -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (3, 14) else 1)" 2>$null; $good = ($LASTEXITCODE -eq 0) } catch { $good = $false }
}
if (-not $good) {
    if (Test-Path (Join-Path $Root '.venv')) { Say "Removing a broken or wrong-version .venv"; Remove-Item -Recurse -Force (Join-Path $Root '.venv') }
    Say "Setting up Python 3.12 (one time, ~30 MB)"
    & $Uv venv --seed --python 3.12 (Join-Path $Root '.venv')
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Vpy)) { Fail "could not set up Python 3.12" }
}

# ---- 3. hand over to the launcher (packages, Chromium, token, port, browser) ------------------------------------------
$env:PYTHONUTF8 = '1'
& $Vpy (Join-Path $Root 'scripts\launch.py') @Rest
exit $LASTEXITCODE

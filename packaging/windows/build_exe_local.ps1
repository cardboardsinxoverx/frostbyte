# =============================================================================
# Build the FrostByte Windows .exe LOCALLY (on a Windows box / VM) — no GitHub
# Actions minutes. Mirrors .github/workflows/build-windows.yml step-for-step:
#   1. create/reuse a win-64 conda env `fb` from environment.yml
#   2. add the vendored wheels + conda-pack
#   3. conda-pack the env -> fb-env.tar
#   4. assemble build\FrostByte\{env,app} + launch/finalize .bat
#   5. compile the installer with Inno Setup -> dist\FrostByte-<ver>-Setup.exe
#
# PREREQUISITES (install once on the VM):
#   * A conda front-end. Easiest is Miniforge (gives conda + mamba):
#       winget install -e --id CondaForge.Miniforge3
#     or micromamba (single binary):  https://mamba.readthedocs.io (Windows)
#   * Inno Setup 6 (the .exe compiler):
#       winget install -e --id JRSoftware.InnoSetup
#   * Git and the built-in `tar` (Windows 10 1803+ ships tar). Run this from the
#     repo root in a "Miniforge Prompt" or any shell where conda is on PATH.
#
# USAGE (from the repo root):
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build_exe_local.ps1
#   # add  -Recreate  to rebuild the conda env from scratch
# =============================================================================
param([switch]$Recreate)
$ErrorActionPreference = "Stop"

$Repo = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location $Repo
$EnvName = "fb"

# --- pick a conda front-end (micromamba > mamba > conda) ---------------------
$Conda = @("micromamba","mamba","conda") |
    Where-Object { Get-Command $_ -ErrorAction SilentlyContinue } | Select-Object -First 1
if (-not $Conda) {
    Write-Error @"
No conda front-end found. Install one, then re-run:
  winget install -e --id CondaForge.Miniforge3      (recommended: conda + mamba)
  # or micromamba: https://mamba.readthedocs.io/en/latest/installation/micromamba-installation.html
"@
    exit 1
}
Write-Host "[*] conda front-end: $Conda"

# --- locate Inno Setup's compiler -------------------------------------------
$Iscc = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
if (-not (Test-Path $Iscc)) {
    $alt = Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"
    if (Test-Path $alt) { $Iscc = $alt }
}
if (-not (Test-Path $Iscc)) {
    Write-Error "Inno Setup 6 (ISCC.exe) not found. Install it:  winget install -e --id JRSoftware.InnoSetup"
    exit 1
}
Write-Host "[*] Inno Setup: $Iscc"

function Invoke-InEnv { & $Conda run -n $EnvName @args; if ($LASTEXITCODE) { throw "command failed in env: $args" } }

# CRITICAL: keep the user's per-user site-packages out of every python/pip
# below -- with user site visible, pip reports env-missing packages as
# "already satisfied" and silently skips installing them INTO the env.
$env:PYTHONNOUSERSITE = "1"

# --- 1. env from environment.yml --------------------------------------------
$envList = (& $Conda env list) -join "`n"
$have = $envList -match "(?m)[\\/ ]$EnvName(\s|$|[\\/])"
if ($Recreate -and $have) {
    Write-Host "[*] -Recreate: removing '$EnvName'..."
    & $Conda env remove -n $EnvName -y 2>$null; $have = $false
}
if ($have) {
    # Do NOT blindly reuse: a stale env silently ships broken products. Sync it
    # to the current environment.yml -- still fast when nothing changed.
    Write-Host "[1/5] syncing existing '$EnvName' env to environment.yml (use -Recreate for a clean rebuild)..."
    if ($Conda -eq "conda") { & conda env update -n $EnvName -f environment.yml }
    else { & $Conda install -y -n $EnvName -f environment.yml }
    if ($LASTEXITCODE) { throw "env sync failed" }
    # The conda front-ends can skip the yml's pip: section on an existing env.
    $pipReqs = Invoke-InEnv python packaging/env_pip_list.py
    if ($pipReqs) { Invoke-InEnv python -s -m pip install -q @($pipReqs) }
} else {
    Write-Host "[1/5] creating '$EnvName' env from environment.yml (one-time, a few GB)..."
    if ($Conda -eq "conda") { & conda env create -n $EnvName -f environment.yml }
    else { & $Conda create -y -n $EnvName -f environment.yml }
    if ($LASTEXITCODE) { throw "env create failed" }
}

# --- 2. conda-pack + vendored wheels ----------------------------------------
Write-Host "[2/5] adding conda-pack + vendored wheels..."
& $Conda install -n $EnvName -y conda-pack; if ($LASTEXITCODE) { throw "conda-pack install failed" }
$wheels = Get-ChildItem "packaging\wheels\*.whl" -ErrorAction SilentlyContinue
if ($wheels) { Invoke-InEnv python -s -m pip install --no-deps @($wheels.FullName) }
# QtWebEngine BINDINGS: --no-deps is load-bearing (with deps this wheel pulls
# the whole pip PyQt6-Qt6 stack over the conda Qt). See environment.yml.
Invoke-InEnv python -s -m pip install -q --no-deps -r packaging\webengine-requirements.txt
if ($LASTEXITCODE) { throw "PyQt6-WebEngine install failed" }
# Fail fast if the bindings can't load. The GUI's import is guarded (browser
# fallback), so check_env_imports can NOT catch a broken WebEngine -- this
# explicit import is the only gate (caught missing qt6-positioning on Linux).
Invoke-InEnv python -s -c "import PyQt6.QtWebEngineWidgets"
if ($LASTEXITCODE) { throw "PyQt6.QtWebEngineWidgets failed to import in the env" }
# Fail fast if any product script imports something this env doesn't have.
Invoke-InEnv python -s packaging/check_env_imports.py

# --- 3. conda-pack ----------------------------------------------------------
Write-Host "[3/5] packing the environment -> fb-env.tar ..."
$Prefix = (Invoke-InEnv python -c "import sys; print(sys.prefix)").Trim()
Invoke-InEnv conda-pack -p $Prefix -o fb-env.tar --format tar --ignore-missing-files --n-threads -1 --force

# --- 4. assemble the build tree (env + app + launchers) ---------------------
Write-Host "[4/5] assembling build tree..."
Remove-Item -Recurse -Force build -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force build\FrostByte\env, build\FrostByte\app, dist | Out-Null
# Clear old installers so the FrostByte-*-Setup.exe wildcard is unambiguous.
Remove-Item -Force dist\FrostByte-*-Setup.exe -ErrorAction SilentlyContinue
# Use a temp tar file (NOT a PowerShell pipe — PS mangles binary streams).
# core.autocrlf=false keeps the app tree byte-identical to the .deb's (LF), which
# app updates rely on -- see the same step in .github/workflows/build-windows.yml.
git -c core.autocrlf=false archive -o app.tar HEAD
tar -xf app.tar -C build\FrostByte\app
Remove-Item app.tar
tar -xf fb-env.tar -C build\FrostByte\env
& "$PSScriptRoot\make_app_exe.ps1" -EnvDir build\FrostByte\env `
    -Icon icons\app\frostbyte.ico -Version (Get-Content VERSION -Raw)
Copy-Item packaging\windows\launch.bat       build\FrostByte\
Copy-Item packaging\windows\finalize_env.bat  build\FrostByte\

# --- 5. compile the installer -----------------------------------------------
Write-Host "[5/5] compiling the installer with Inno Setup..."
& $Iscc packaging\windows\frostbyte.iss
if ($LASTEXITCODE) { throw "ISCC failed" }

Write-Host ""
Write-Host "[OK] done. Installer(s):"
Get-ChildItem dist\FrostByte-*-Setup.exe | ForEach-Object { Write-Host "   " $_.FullName }

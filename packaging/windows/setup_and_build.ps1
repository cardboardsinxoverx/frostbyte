# =============================================================================
# FrostByte — Windows one-command setup + build (Oracle VirtualBox / any Win box)
#
# Does EVERYTHING needed to produce dist\FrostByte-<ver>-Setup.exe:
#   1. installs the tools if missing (Git, GitHub CLI, Miniforge, Inno Setup)
#   2. signs you into GitHub (one time, opens a browser)
#   3. clones the private repo to C:\frostbyte (or updates it if already there)
#   4. runs the local .exe builder (build_exe_local.ps1)
#
# FIRST TIME — grab just this one file (no clone needed):
#   In the VM browser, open the repo -> packaging/windows/setup_and_build.ps1
#   -> "Download raw file". Then in PowerShell run:
#     powershell -ExecutionPolicy Bypass -File $HOME\Downloads\setup_and_build.ps1
#
# EVERY BUILD AFTER THAT (pulls latest + rebuilds):
#     powershell -ExecutionPolicy Bypass -File C:\frostbyte\packaging\windows\setup_and_build.ps1
#
# Options:  -RepoDir <path>   where to clone (default C:\frostbyte)
#           -Branch <name>    branch to build (default installer-build)
#           -Recreate         rebuild the conda env from scratch
#
# NOTE: winget-installed tools sometimes aren't on PATH until PowerShell is
# reopened. If the script says a tool "isn't on PATH yet", just close this
# PowerShell window, open a new one, and run the command again — it's safe to
# re-run (it skips what's already installed and picks up where it left off).
# =============================================================================
param(
    [string]$RepoDir = "C:\frostbyte",
    [string]$Branch  = "installer-build",
    [switch]$Recreate
)
$ErrorActionPreference = "Stop"
$RepoSlug = "cardboardsinxoverx/frostbyte"

function Refresh-Path {
    $m = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $u = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$m;$u"
}

function Ensure-WingetPackage($cmd, $id, [string[]]$extraPaths = @()) {
    if ($cmd -and (Get-Command $cmd -ErrorAction SilentlyContinue)) { return $true }
    Write-Host "[setup] installing $id ..."
    winget install -e --id $id --accept-package-agreements --accept-source-agreements --silent
    Refresh-Path
    foreach ($p in $extraPaths) { if (Test-Path $p) { $env:Path = "$p;$env:Path" } }
    if ($cmd -and -not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        Write-Warning "$cmd was installed but isn't on PATH in this session yet."
        Write-Warning "CLOSE this PowerShell, open a NEW one, and re-run the same command."
        return $false
    }
    return $true
}

if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Error "winget not found. Update 'App Installer' from the Microsoft Store, then re-run."
    exit 1
}

# --- 1. tools ---------------------------------------------------------------
$ok = $true
$ok = (Ensure-WingetPackage "git" "Git.Git") -and $ok
$ok = (Ensure-WingetPackage "gh"  "GitHub.cli") -and $ok
# Miniforge gives conda; it doesn't auto-add to PATH, so seed its dirs.
$mf = Join-Path $env:USERPROFILE "miniforge3"
$ok = (Ensure-WingetPackage "conda" "CondaForge.Miniforge3" @("$mf\condabin", "$mf\Scripts")) -and $ok
# Inno Setup: check for the compiler exe rather than a command name.
$iscc = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
if (-not (Test-Path $iscc)) { $ok = (Ensure-WingetPackage $null "JRSoftware.InnoSetup") -and $ok }
# Make sure conda is reachable this session even if it was pre-installed.
if (-not (Get-Command conda -ErrorAction SilentlyContinue)) {
    foreach ($p in @("$mf\condabin", "$mf\Scripts")) { if (Test-Path $p) { $env:Path = "$p;$env:Path" } }
}
if (-not $ok) { Write-Warning "Reopen PowerShell and re-run to continue."; exit 1 }

# --- 2. GitHub auth (one time) ----------------------------------------------
$authed = $false
try { gh auth status 1>$null 2>$null; if ($LASTEXITCODE -eq 0) { $authed = $true } } catch {}
if (-not $authed) {
    Write-Host "[setup] signing in to GitHub (a browser will open)..."
    gh auth login
    if ($LASTEXITCODE) { Write-Error "GitHub sign-in did not complete."; exit 1 }
}

# --- 3. clone or update the repo --------------------------------------------
if (Test-Path (Join-Path $RepoDir ".git")) {
    Write-Host "[repo] updating existing clone at $RepoDir ..."
    git -C $RepoDir fetch origin
    git -C $RepoDir checkout $Branch
    git -C $RepoDir pull --ff-only origin $Branch
} else {
    Write-Host "[repo] cloning $RepoSlug -> $RepoDir ..."
    gh repo clone $RepoSlug $RepoDir -- -b $Branch
    if ($LASTEXITCODE) { Write-Error "clone failed"; exit 1 }
}

# --- 4. build the installer -------------------------------------------------
$builder = Join-Path $RepoDir "packaging\windows\build_exe_local.ps1"
$buildArgs = @()
if ($Recreate) { $buildArgs += "-Recreate" }
Write-Host "[build] running the .exe builder..."
& powershell -ExecutionPolicy Bypass -File $builder @buildArgs
if ($LASTEXITCODE) { Write-Error "build failed"; exit 1 }

Write-Host ""
Write-Host "[DONE] Installer is in $RepoDir\dist :"
Get-ChildItem (Join-Path $RepoDir "dist\FrostByte-*-Setup.exe") | ForEach-Object { Write-Host "   " $_.FullName }
Write-Host ""
Write-Host "To publish it to the GitHub Releases page, run:"
Write-Host "   gh release upload installer-latest-windows $RepoDir\dist\FrostByte-*-Setup.exe --clobber"

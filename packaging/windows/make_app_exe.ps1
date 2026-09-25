# ============================================================================
# FrostByte.exe -- the name Task Manager shows.
#
# Windows names a process after its .exe and describes it with the File
# description stamped inside that file. The app used to start as the bundled
# pythonw.exe, so Task Manager showed "Python" -- the main window and every
# background lane alike, since lanes start with sys.executable. This copies
# pythonw.exe to FrostByte.exe in the env root and stamps it with FrostByte's
# name, icon and version; launch.bat starts the app with it, and the lanes
# follow because sys.executable is now FrostByte.exe. The result is one
# expandable "FrostByte" entry, the way Chrome's processes group under Chrome.
#
# It stays a working interpreter because it sits beside python3xx.dll and Lib\
# in the env root, which is where Python looks for its home. Nothing on Linux
# needs this: fb_sources.name_process renames the process there at runtime,
# which Windows has no equivalent for.
#
# Run by both build paths (.github/workflows/build-windows.yml and
# build_exe_local.ps1) after the packed env is extracted into the build tree.
# ============================================================================
param(
    [Parameter(Mandatory)][string]$EnvDir,
    [Parameter(Mandatory)][string]$Icon,
    [Parameter(Mandatory)][string]$Version
)
$ErrorActionPreference = "Stop"

$src = Join-Path $EnvDir "pythonw.exe"
$dst = Join-Path $EnvDir "FrostByte.exe"
if (-not (Test-Path $src)) { throw "no pythonw.exe in $EnvDir" }
Copy-Item $src $dst -Force

# rcedit is Electron's resource editor, pinned to one release.
$rcedit = Join-Path ([IO.Path]::GetTempPath()) "rcedit-x64-2.0.0.exe"
if (-not (Test-Path $rcedit)) {
    Invoke-WebRequest -UseBasicParsing -OutFile $rcedit `
        -Uri "https://github.com/electron/rcedit/releases/download/v2.0.0/rcedit-x64.exe"
}

# A Windows file version is four numbers; VERSION is three.
$v = ($Version.Trim() -replace '[^0-9.].*$', '')
$fileVer = (@($v.Split('.') + @('0', '0', '0', '0'))[0..3]) -join '.'

& $rcedit $dst `
    --set-icon $Icon `
    --set-version-string FileDescription "FrostByte" `
    --set-version-string ProductName "FrostByte" `
    --set-version-string CompanyName "cardboardbox" `
    --set-version-string InternalName "FrostByte" `
    --set-version-string OriginalFilename "FrostByte.exe" `
    --set-file-version $fileVer `
    --set-product-version $Version.Trim()
if ($LASTEXITCODE) { throw "rcedit failed ($LASTEXITCODE)" }

$desc = (Get-Item $dst).VersionInfo.FileDescription
if ($desc -ne "FrostByte") { throw "FrostByte.exe describes itself as '$desc'" }
Write-Host "[*] $dst  ($desc $fileVer)"

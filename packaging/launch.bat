@echo off
REM ==========================================================================
REM FrostByte launcher (Windows).
REM Target of the Start-Menu shortcut. Starts the GUI with pythonw.exe (no
REM console window) inside an isolated runtime, mirroring launch.sh.
REM ==========================================================================
setlocal

REM This .bat is installed at <prefix>\Scripts\frostbyte.bat -> PREFIX=<prefix>
set "PREFIX=%~dp0.."

if not defined FROSTBYTE_HOME set "FROSTBYTE_HOME=%PREFIX%\share\frostbyte"
REM See packaging\windows\launch.bat: fb_relaunch restarts through the
REM launcher, so the launcher has to say where it is.
set "FROSTBYTE_LAUNCHER=%~f0"

REM Isolation: ignore %APPDATA%\Python user site-packages (also -s below).
set "PYTHONNOUSERSITE=1"

REM GUI launches products by relative name -> run from the app dir.
cd /d "%FROSTBYTE_HOME%"
start "" "%PREFIX%\pythonw.exe" -s "%FROSTBYTE_HOME%\frostbyte_gui.py" %*

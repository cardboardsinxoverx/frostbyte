@echo off
REM ==========================================================================
REM FrostByte launcher (Windows) — installed at %LOCALAPPDATA%\FrostByte\.
REM Starts the GUI with pythonw.exe (no console window) from the bundled env,
REM isolated from any user site-packages. Output goes to a user-writable folder
REM (fb_paths sends it to Documents\FrostByte when installed).
REM ==========================================================================
setlocal

set "ROOT=%~dp0"
set "FROSTBYTE_HOME=%ROOT%app"
set "PYTHONNOUSERSITE=1"

REM GUI launches products by relative name -> run from the app dir.
cd /d "%FROSTBYTE_HOME%"
start "" "%ROOT%env\pythonw.exe" -s "%FROSTBYTE_HOME%\frostbyte_gui.py" %*

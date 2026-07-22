@echo off
REM ==========================================================================
REM FrostByte launcher (Windows) — installed at %LOCALAPPDATA%\FrostByte\.
REM Starts the GUI with pythonw.exe (no console window) from the bundled env,
REM isolated from any user site-packages. Output goes to a user-writable folder
REM (fb_paths sends it to Documents\FrostByte when installed).
REM ==========================================================================
setlocal

set "ROOT=%~dp0"
set "ENV=%ROOT%env"
set "FROSTBYTE_HOME=%ROOT%app"
set "PYTHONNOUSERSITE=1"

REM The env is conda-packed and launched WITHOUT conda activation, so the
REM native-library dirs conda normally puts on PATH are missing. Without them
REM Windows can't locate eccodes.dll / PROJ / GDAL / imagemagick / ffmpeg /
REM curl (all live in env\Library\bin), and GRIB decode dies with
REM "Cannot find the ecCodes library". Prepend the standard conda dirs here.
set "PATH=%ENV%;%ENV%\Library\mingw-w64\bin;%ENV%\Library\usr\bin;%ENV%\Library\bin;%ENV%\Scripts;%ENV%\bin;%PATH%"
REM eccodes looks for its GRIB definitions relative to the DLL; pin it too so a
REM relocated env can't miss them.
set "ECCODES_DEFINITION_PATH=%ENV%\Library\share\eccodes\definitions"
set "ECCODES_SAMPLES_PATH=%ENV%\Library\share\eccodes\samples"

REM GUI launches products by relative name -> run from the app dir.
cd /d "%FROSTBYTE_HOME%"
start "" "%ENV%\pythonw.exe" -s "%FROSTBYTE_HOME%\frostbyte_gui.py" %*

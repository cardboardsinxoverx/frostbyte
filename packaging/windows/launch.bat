@echo off
REM ==========================================================================
REM FrostByte launcher (Windows) — installed at %LOCALAPPDATA%\FrostByte\.
REM Starts the GUI with pythonw.exe (no console window) from the bundled env,
REM isolated from any user site-packages. Output goes to a user-writable folder
REM (fb_paths sends it to Documents\FrostByte when installed).
REM
REM WHICH COPY OF THE APP. The installed tree (app\) belongs to the installer,
REM which rewrites it on every upgrade. App updates (fb_appupdate.py) are
REM complete trees of their own in app-versions\, and fb_launchpick.py -- run
REM from the INSTALLED tree, so an update can never rewrite the rule that lets
REM it run -- says which one starts. Any doubt means the installed copy.
REM ==========================================================================
setlocal

set "ROOT=%~dp0"
set "ENV=%ROOT%env"
set "BASE_APP=%ROOT%app"
REM The installed tree, whichever tree runs (fb_paths and fb_appupdate read it).
set "FROSTBYTE_BASE_HOME=%BASE_APP%"
REM A per-user install: this whole folder is the user's, so app updates live
REM beside the installed tree. Exported so the app writes them exactly here.
if not defined FROSTBYTE_APP_VERSIONS set "FROSTBYTE_APP_VERSIONS=%ROOT%app-versions"
REM How the app restarts itself into a newly-installed build (or a downloaded
REM app update): fb_relaunch re-runs THIS file rather than pythonw.exe, so the
REM PATH and eccodes exports below -- and the pick -- are rebuilt by the new
REM build instead of being inherited from this one.
set "FROSTBYTE_LAUNCHER=%~f0"
set "PYTHONNOUSERSITE=1"

REM Force UTF-8 for the interpreter + all child products. Windows' legacy
REM console encoding is cp1252 ('charmap'), which can't encode the emoji many
REM products print in status lines (e.g. U+1F680 rocket) -> a product would
REM crash with UnicodeEncodeError mid-render and never save its PNG. UTF-8 mode
REM also fixes the GUI's own capture_output subprocess decodes. No-op on Linux
REM (already UTF-8), so it stays parallel with the .deb launcher's behaviour.
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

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

REM Pick the tree to start (see fb_launchpick.py). No parenthesized blocks
REM here: a ")" in the install path (a user name like "Sam (Work)") would end
REM one early. The picker gets the paths as arguments and answers with a bare
REM version number, so no path ever passes through a console code page.
set "APP=%BASE_APP%"
if defined FROSTBYTE_NO_APP_UPDATES goto :start
if not exist "%FROSTBYTE_APP_VERSIONS%\current.json" goto :start
set "PICK="
for /f "usebackq delims=" %%P in (`""%ENV%\python.exe" -I -S "%BASE_APP%\core\fb_launchpick.py" "%FROSTBYTE_APP_VERSIONS%" "%BASE_APP%""`) do set "PICK=%%P"
if not defined PICK goto :start
if not exist "%FROSTBYTE_APP_VERSIONS%\%PICK%\frostbyte_gui.py" goto :start
set "APP=%FROSTBYTE_APP_VERSIONS%\%PICK%"

:start
set "FROSTBYTE_HOME=%APP%"
REM GUI launches products by relative name -> run from the app dir.
cd /d "%FROSTBYTE_HOME%"
REM FrostByte.exe is pythonw.exe renamed and stamped (make_app_exe.ps1), so Task
REM Manager shows "FrostByte" rather than "Python" -- lanes too, since they start
REM with sys.executable. pythonw.exe is the fallback for an env built without it.
set "PYEXE=%ENV%\FrostByte.exe"
if not exist "%PYEXE%" set "PYEXE=%ENV%\pythonw.exe"
start "" "%PYEXE%" -s "%FROSTBYTE_HOME%\frostbyte_gui.py" %*

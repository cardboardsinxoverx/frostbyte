@echo off
REM ==========================================================================
REM FrostByte install-time env finalize (invoked from the Inno [Run] step).
REM
REM Relocates the conda-packed environment with conda-unpack. The env is NOT
REM conda-activated at install time, so the native runtime DLLs it depends on --
REM VCRUNTIME140.dll and the rest of the VC++ runtime, which live in the env
REM root / Library\bin and are NOT present on a clean Windows box -- aren't on
REM the loader's search path. Run directly, conda-unpack.exe (itself linked
REM against the VC++ runtime, and sitting in Scripts\ away from those DLLs) dies
REM with "VCRUNTIME140.dll was not found". python.exe survives only because it
REM sits next to those DLLs in the env root.
REM
REM Prepend the same conda dirs launch.bat uses so the loader finds them, then
REM relocate. Keep this PATH in sync with launch.bat.
REM ==========================================================================
setlocal
set "ENV=%~dp0env"
set "PATH=%ENV%;%ENV%\Library\mingw-w64\bin;%ENV%\Library\usr\bin;%ENV%\Library\bin;%ENV%\Scripts;%ENV%\bin;%PATH%"
"%ENV%\Scripts\conda-unpack.exe"
exit /b %ERRORLEVEL%

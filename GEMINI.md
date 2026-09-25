# GEMINI.md — standing rules for audits of FrostByte

FrostByte is Evan J. Lane's desktop weather workstation (PyQt6 + QtWebEngine, matplotlib/cartopy
engines, WebGL globes). Evan is a retired Marine and a trained METOC forecaster, so don't explain
meteorology to him. Write in US English.

**Your role here is audit and triage.** Find problems, verify them, and write them up. Don't edit code
unless Evan asks for it in the current session. Claude implements the fixes and then answers each finding
in the same notes file. Read the previous notes first: `docs/notes/CODEBASE_AUDIT_AND_BUGS_2026-09-25.md`
(Parts 5, 6, 7, 9, 11, 13 and 15 are the responses to earlier passes).

## Layout facts (verify before contradicting)
- `frostbyte_gui.py` (the launcher) and `fb_sources.py` live at the root. Source lives in the **twelve**
  folders listed in `fb_sources.FOLDERS`: `core look feeds wxmath engine products tropical gui web ai
  rota tools`. Module names are flat on purpose: `import sat`, not `import engine.sat`.
- The GUI launches scripts by path through `SCRIPT_FILES` in `frostbyte_gui.py`. Heavy work runs in
  **lanes**, separate processes started through `core/fb_limits.start_lane`.
- `tropical/tropical_core.py` already holds the code the ATL/EPAC basins share. Its docstring explains
  what may move there and what may not.
- Plumbing that already exists in `core/`: `fb_memwatch` (including `pin_mmap_threshold`, called at GUI
  boot), `fb_limits` (lanes, cross-lane budget), `fb_owned` (helpers die with the app), `fb_nomads`
  (machine-wide NOMADS rate budget), `fb_errlog`. And in `gui/`: `fb_figcapture` (detaches captured
  figures from pyplot). Check these before proposing new mechanisms.
- Dev interpreter: `.venv-1/bin/python3`. Other sessions edit this tree concurrently, so cite
  **function names**, not line numbers.

## Before you call something a bug
1. **Scope.** A name bound inside a `def` is local. Only module-level rebinding shadows an import.
2. **pyplot vs. the OO API.** Only `plt.figure()` / `plt.subplots()` register in `Gcf` and need
   `plt.close`. A bare `Figure()` + `FigureCanvasAgg` is collected by the garbage collector.
3. **Qt ownership.** A QObject built with a parent dies with that parent. Read the constructor call.
4. **Laziness.** Check whether the operation really defers. xarray arithmetic on a non-dask array
   computes eagerly. cfgrib reopens by path for each read and holds no file descriptor. A 15-line script
   against a real file settles it.
5. **Who reads it after.** Before proposing "just close it," find every reader after the block. A dataset
   returned or handed to a plotter after its file closes is still in use.
6. **Cache bounds.** Say which order an eviction follows. FIFO on a hot memo evicts the hottest entry; use LRU.
7. **Measure.** Report RSS, time and counts together with the exact command that produced them.
   Otherwise label the number an estimate.
8. **Measure an import against what the script already loads.** An import the script's stack already
   pulls in costs about 0 s. Only a light script importing a heavy stack is worth fixing.
9. **Cite names that exist.** Check every function, method and file name against the tree before writing
   it down.
10. **A move plan covers dependencies as well as methods.** List the module-level names the moved code
    reads, and every `monkeypatch.setattr(frostbyte_gui, …)` target a move would silently disconnect.
    Follow dependencies **transitively**. Rebase anything built from `__file__`. Re-point a test's patch
    in the **same step** as the move that would disconnect it. `from X import Y` bindings never see a patch
    on X. A function that writes `global X` takes X's home with it, so every other reader of X moves
    too or reads it through the new module. A module can't import one that a later slice creates.
    Optional imports keep their `try:` guard.

## Before you call a file dead
Check (a) its mtime (anything written today is live), (b) `crontab -l`, (c) `packaging/` (installer
builds consume `fb-env.tar.gz`), (d) `SCRIPT_FILES`, and (e) a repo-wide grep. The logs in the root
(`goes_prefetch.log`, `fbyt_verify.log`, `watch_wpac.log`) are live cron and watcher output.
**Never delete anything yourself.** List the candidates and let Evan decide.

## Crashes
- **Exit 139 after "N passed"** is a segfault at shutdown, not a test failure. `faulthandler` can't see
  it. Read the native stack with `coredumpctl info <pid>`.
- **`H5FD_fileobj_close` in the stack** means an h5py file opened on a Python file object was never
  closed. Look for `xr.open_dataset(<file object>, engine="h5netcdf")` or `h5py.File(<file object>)`
  outside a `with`, especially on daemon threads.
- **Rank risks by what actually crashed:** `journalctl -t systemd-coredump --since <date>`.
- **Read the whole stack.** The bottom frames say *when* it crashed: `cleanup_on_exit` or
  `__run_exit_handlers` means interpreter exit, not something the user did.
- **Line crash dates up against `git log`.** Crashes that stop at a commit are probably already fixed.
- **Check that a proposed guard can see the failure.** `sip.isdeleted()` can't see a C++ object freed
  behind its wrapper.

## Running anything
- **Tests:** `scripts/run_tests_per_module.sh -j 1`. It runs one module per process, because a test that
  builds a `WeatherLauncherApp` costs about 5 GB, and two in one process abort. Tests force Qt offscreen.
  Some GUI tests flip live Auto switches and start real builds.
- **Anything heavy** (the full suite, a real render, a model fetch, a GUI launch): ask Evan first so he
  can close FrostByte. Run one at a time, never in parallel (a `MemoryMax` cap applies per scope, and
  parallel scopes have OOM-killed his session). Cap the run:
  `systemd-run --user --scope -p MemoryMax=24G -p MemorySwapMax=0 …`.
- **Never `import frostbyte_gui` inside the running app.** That loads a second launcher.
- **Never kill FrostByte by process group.** A menu-launched instance shares the desktop session's group.

## Writing it up
- Add your findings to `docs/notes/` as a new dated file, or as a new Part in the current audit file.
  Give each finding: the location by function name, the mechanism, the evidence (commands and output),
  and a proposed fix.
- Don't invent contact details, emails or placeholder identities in proposed code. Use the identity the
  code already uses, or leave the field for Evan.

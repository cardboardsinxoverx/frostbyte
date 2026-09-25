# FrostByte Codebase Audit & Bug Report (2026-09-25)

> **STATUS (updated 2026-09-25 by Claude, after checking every claim against the code):**
> 5 of the 8 Part 1 findings were real and are fixed (#3, #4, #6, #7, #8 — #4/#6/#7/#8 are all in
> `products/frostbyte.py`). Findings #1, #2 and #5 were **not bugs**; #1 got a cosmetic rename anyway.
> Part 2: scripts, backups, the VS Code `.deb` and the CRTM tarball are deleted; the 7z archive moved to
> `/mnt/overflow/frostbyte_archive/`. The logs and `fb-env.tar.gz` were **wrongly** listed as dead and stay.
> Most of Part 3's risk claims don't match the code (see 5.3). **Read Part 5 before the next audit pass.**
> Later passes: Part 6 (Gemini's second pass: 1 real leak fixed, 1 partly real) and Part 7 (a full-suite run
> found an HDF5 crash-at-exit in `sat.py`; fixed, and the neighboring reads were tightened).
> Part 8 (Gemini's third pass) is answered in Part 9: the two satellite paths now close their datasets; the
> other three items needed no code change.

## Executive Summary

This audit assesses the entire `/mnt/fast/frostbyte_project` codebase (487 Python files across 9 domain folders, totaling ~420,000 lines of Python code). 

Per the user's explicit directive:
1. **No directory reorganization is requested**; the 12-folder layout established on 2026-09-22 (`gui/`, `engine/`, `products/`, `tropical/`, `feeds/`, `web/`, `wxmath/`, `core/`, `rota/`) remains the permanent structure.
2. **Primary focus is on actionable bugs, memory leaks, resource management, and dead/redundant scripts** (e.g., `skewt (1).py`, one-off CRTM fix scripts, stale archives).

---

## Part 1: High-Priority Bugs & Memory Handling Upgrades

### 1. The `nc` Namespace Shadowing Bug (Crash Risk)
* **Locations**:
  * `tropical/tropical_atl.py#L4491`
  * `tropical/tropical_epac.py#L4649`
  * `tropical/tropical_wpac.py#L6205`
* **Root Cause**:
  Each basin script imports `netCDF4 as nc` at the top level. Later, inside the legend formatting block, a loop executes:
  ```python
  for nc in (6, 5, 4, 3, 2):
      legend = ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.30), ncol=nc, **_leg_kw)
      fig.canvas.draw()
  ```
  This loop variable `nc` binds to an integer (`2`), **overwriting and destroying the `nc` (`netCDF4`) module reference in module scope**.
* **Impact**:
  Any downstream or repeated call referencing `nc.Dataset(...)` raises:
  `AttributeError: 'int' object has no attribute 'Dataset'`.
* **Remedy**:
  Rename the loop control variable from `nc` to `ncol` or `_nc`.

---

### 2. Matplotlib Figure & Artist Leaks in Main GUI & Web Viewers
* **Locations**:
  * `frostbyte_gui.py#L20424-L20598` (`_compose_globe_print`)
  * `frostbyte_gui.py#L20607-L20625` (`_keep_mesoanalysis_preview`)
  * `frostbyte_gui.py#L13099-L13117` (`ProductWindow._drop`)
  * `web/fb_live_sky.py#L203-L220`
  * `web/fb_meso_global.py`
* **Root Cause**:
  1. In `_compose_globe_print`, a standalone `Figure` and `FigureCanvasAgg` are created to composite headers, legends, coordinate labels, and border frames onto the globe image. Following `fig.savefig()`, `fig.clear()` and `plt.close(fig)` are **never called**.
  2. In `ProductWindow._drop`, when slides are evicted from the 12-slide product deck, `w.canvas.close()` is called on the widget, but the underlying `_Slide.fig` is never cleared via `fig.clf()` or `fig.clear()`.
  3. Matplotlib figures maintain internal references to artists, axes, line collections, transforms, and RGBA raster buffers, preventing garbage collection.
* **Impact**:
  Repeatedly printing globes or paging through live figures causes permanent resident heap growth in the GUI process.
* **Remedy**:
  Wrap all figure composition paths in `try ... finally: fig.clf(); plt.close(fig)`. Explicitly clear `s.fig.clf()` in `ProductWindow._drop`.

---

### 3. Unbounded Terminal Buffers in `JobCard` (GUI Process Memory Bloat)
* **Location**:
  * `frostbyte_gui.py#L5219-L5288`
* **Root Cause**:
  Each active and completed job card instantiates a `QPlainTextEdit` terminal widget (`self.log`) to display streaming stdout/stderr from worker processes. It appends text on every stdout line:
  ```python
  self.log.moveCursor(QTextCursor.MoveOperation.End)
  self.log.insertPlainText(text)
  self.log.ensureCursorVisible()
  ```
  However, it **never sets `setMaximumBlockCount`**.
* **Impact**:
  Verbose worker scripts (GRIB2 downloads, raw satellite calibration, NWP model runs outputting >10,000 lines) force Qt's `QTextDocument` layout engine to retain every block and font layout structure indefinitely. Over an extended session with multiple job cards, this consumes hundreds of megabytes of heap.
* **Remedy**:
  Add `self.log.setMaximumBlockCount(2500)` during `JobCard.__init__`.

---

### 4. The 284 MB "Ghost Dependency" Startup Penalty in `products/frostbyte.py`
* **Location**:
  * `products/frostbyte.py#L46-L123`
* **Root Cause**:
  `products/frostbyte.py` unconditionally imports 15+ heavy C/Fortran/Cython-backed packages:
  * `cartopy`, `cartopy.crs`, `cartopy.feature`, `cartopy.io.shapereader`
  * `cmocean`
  * `erddapy`, `ERDDAP`
  * `geopandas`
  * `matplotlib`, `matplotlib.pyplot`, `matplotlib.colors`, `matplotlib.patches`, etc.
  * `astropy.coordinates`, `astropy.time`
  * `metpy`, `metpy.units`, `metpy.calc`, `metpy.plots`, `metpy.interpolate`
  * `siphon.simplewebservice.wyoming`, `IAStateUpperAir`, `TDSCatalog`, `NCSS`
  * `scipy`, `scipy.signal`, `scipy.interpolate`, `scipy.spatial`
  * `shapely.geometry`, `shapely.ops`
  * `ephem`, `psutil`, `fuzzywuzzy`, `xarray`
  
  **None of these packages are used anywhere in the file.** They are leftover imports from before plotting routines were extracted into `obs_meteogram.py` and `radar_mrms.py`.
* **Impact**:
  * `python3 products/frostbyte.py --help` takes **3.76 seconds** and consumes **283,684 KB (~284 MB) of RAM**.
  * A simple CLI query like `frostbyte.py utc` or `frostbyte.py convert 100 f c` suffers this massive startup delay and memory allocation.
* **Remedy**:
  * Remove all unused import statements.
  * Delete lines 147–281 (135 lines of dead Matplotlib theme/glass styling functions that are never invoked).
  * Startup time will drop from **3.76s to <0.15s**, and RSS memory will drop from **284 MB to ~25 MB** (>90% reduction).

---

### 5. QtWebEngine / Chromium Backing Store Retain Cycles in `ProductWindow`
* **Location**:
  * `frostbyte_gui.py#L6421-L6463` & `frostbyte_gui.py#L13089-L13094`
* **Root Cause**:
  When interactive HTML documents (like 3D storm globes or mesoanalysis web views) are displayed in `ProductWindow`, `view, page = make_web_view(menu=True)` is called and stored as `view._fb_page = page`. When the slide is dropped via `_drop()`, only `deleteLater()` is invoked on the view. The underlying Chromium page and GPU render process retain the tile texture backing store.
* **Remedy**:
  In `ProductWindow._drop()`, explicitly call `w.setPage(None)` and `page.deleteLater()` before scheduling the view for deletion.

---

### 6. Missing User-Agent in NWS API Calls
* **Location**:
  * `products/frostbyte.py#L532` (`run_alerts`)
* **Root Cause**:
  `requests.get(alerts_url, timeout=10)` is invoked without specifying a custom `User-Agent` header.
* **Impact**:
  The NOAA National Weather Service (NWS) API specification strictly requires a unique application identifier and contact email in the `User-Agent`. Requests sent with default Python `requests` user agents are frequently throttled or rejected with HTTP 403 Forbidden by Akamai CDN edges.
* **Remedy**:
  Supply `headers={'User-Agent': 'FrostbyteWeatherTool/1.0 (contact@frostbyte.local)'}` across all NWS API calls.

---

### 7. Root Logger Contamination
* **Location**:
  * `products/frostbyte.py#L133`
* **Root Cause**:
  Executing `logging.basicConfig(level=logging.DEBUG, ...)` reconfigures the global root logger to `DEBUG`.
* **Impact**:
  Third-party modules (`urllib3.connectionpool`, `PIL.PngImagePlugin`, `asyncio`) leak internal diagnostic messages to stderr on every command:
  ```text
  2026-09-25 07:50:33,729 DEBUG urllib3.connectionpool Starting new HTTPS connection (1): aviationweather.gov:443
  ```
* **Remedy**:
  Set `level=logging.INFO` or `level=logging.WARNING` for the root logger, configuring `DEBUG` solely on a dedicated child logger (`logging.getLogger("frostbyte")`).

---

### 8. Async / Sync Mismatch and Quota Traps in `run_forecast`
* **Location**:
  * `products/frostbyte.py#L562-L637`
* **Root Cause**:
  `run_forecast` is defined as `async def run_forecast(args)` and spawned with `asyncio.run()`, but mixes `aiohttp` calls with blocking synchronous `requests.get` at line 625.
  Furthermore, line 586 hardcodes GeoNames `username=freeuser`, which is consistently exhausted and fails ZIP code lookups. Line 602 uses `Nominatim(user_agent="weather_script_user")`, risking OpenStreetMap IP bans.
* **Remedy**:
  Standardize on synchronous `requests`, replace the broken GeoNames endpoint with a reliable static ZIP/station lookup or NWS geocoding endpoint, and handle missing zones cleanly.

---

## Part 2: Obsolete, Duplicate & Stale File Inventory (~50.2 GB)

The root directory contains over **50.18 GB** of obsolete tarballs, test logs, and duplicate scripts that can be safely removed or relocated to cold storage:

| File / Pattern | Size / Lines | Status & Recommended Action |
| :--- | :--- | :--- |
| **`skewt (1).py`** | 1,402 lines (71 KB) | **Useless Duplicate**: Older unorganized snapshot of `products/skewt.py`. **Delete**. |
| **`skewt (2).py`** | 1,310 lines (67 KB) | **Useless Duplicate**: Secondary legacy snapshot of Skew-T engine. **Delete**. |
| **`fix_crtm_*.py` (22 files)** | ~4,200 lines total | **Obsolete Scaffolding**: 22 separate one-off repair scripts created during historic CRTM coefficient debugging (`fix_crtm_crawler.py`, `fix_crtm_tarball.py`, `fix_crtm_rescue.py`, etc.). **Delete**. |
| **`probe_*.py` (10 files)** | ~380 lines total | **Scratch Exploration**: Ad-hoc scripts (`probe_hafs_grib.py`, `probe_isatss.py`, `probe_himawari_s3.py`, etc.). **Delete**. |
| **`*.bak` files in root (5 files)** | ~1.4 MB | **Dead Backups**: `sat.py.bak_citystates`, `tropical_atl.py.*.bak`, `tropical_wpac.py.bak`, `weather_maps.py.bak`. **Delete**. |
| **`frostbyte_output_archive_2026-08-01.7z`** | **47.57 GB** | **Stale Archive**: Massive static output archive consuming nearly 48 GB of root disk space. **Move to external storage or delete**. |
| **`crtm_v2.3.0.tar.gz`** | **2.47 GB** | **Upstream Source**: Upstream CRTM source archive. **Move to cold storage**. |
| **`fb-env.tar.gz`** | **1.10 GB** | **Stale Environment Backup**: Stale conda environment bundle. **Move to cold storage or delete**. |
| **`code_1.128.1-..._amd64.deb`** | **196.7 MB** | **VS Code Package**: Stray Debian package installer left in root. **Delete**. |
| **Root Logs (`*.log`)** | **~30.2 MB** | **Dead Run Logs**: `goes_prefetch.log` (19.5 MB), `fbyt_verify.log` (7.0 MB), `watch_wpac.log` (3.8 MB). **Delete**. |

---

## Part 3: Architecture & Codebase Assessment

### 1. Quick Metrics
* **Total Codebase Scale**: 487 Python files across 9 domain folders, totaling **~420,000 lines of Python code**.
* **Primary Responsibilities**:
  * **Application Shell & Dispatcher**: `frostbyte_gui.py` (46,436 lines) + `gui/` (61,665 lines) — Main PyQt6 GUI shell, tab management, job queues, and interactive dialogs.
  * **Meteorological Rendering Engines**: `engine/` (117,563 lines) — Synoptic weather maps, NWP forecast models, radar Level II analysis, satellite calibration.
  * **Tropical Cyclone Cluster**: `tropical/` (53,582 lines) — A-Deck/B-Deck ingestion, track splines, multi-model spaghetti, and storm intensity guidance.
  * **Web & Interactive Globes**: `web/` (45,774 lines) — WebGL 3D storm globes, live sky ephemeris, and interactive mesoanalysis panes.
  * **Products & Feeds**: `products/` (32,332 lines) + `feeds/` (23,944 lines) — Observational data, METAR/TAF, SPC convective outlooks, buoy feeds.
  * **Plumbing & Concurrency Guardrails**: `core/` (17,717 lines) — `fb_limits` (cgroup v2 scopes), `fb_memwatch` (heap/RSS monitoring), and `fb_owned` (orphan process cleanup).

### 2. Triage Verdict
* **Preserve 12-Folder Layout**: No directory reorganization is needed. The current separation (`gui/`, `engine/`, `tropical/`, `feeds/`, `products/`, etc.) is logically sound.
* **Internal Monolith Refactoring Priority**:
  1. **`frostbyte_gui.py` (46,436 lines)**: Contains `WeatherLauncherApp` with 795 methods in a single class. Individual tabs (Radar, Tropics, Satellite, Model Ensembles) can be extracted into modular tab controllers under `gui/tabs/` without modifying the root launcher contract.
  2. **The Tropical Basin Triplet (`tropical_atl.py`, `tropical_epac.py`, `tropical_wpac.py`)**: Contains ~14,000 lines of copy-pasted plotting, spline, and parsing routines that should share a unified engine in `tropical/tropical_core.py`.

### 3. Seams & Decoupling Boundaries
* **UI Tab Definitions vs. Runner Engine**: Each tab in `frostbyte_gui.py` constructs its own ribbon, buttons, comboboxes, and runner handlers. These tabs have zero dependencies on each other and can be extracted as separate `QWidget` tab plugins.
* **Worker Execution Contract**: The `PROGRESS <frac> <msg>` and `ANIM_*` stdout protocol cleanly decouples the GUI runner (`ScriptRunner`) from the engine scripts.
* **Tropical Basin Config vs. Rendering**: The only differences between `tropical_atl.py`, `tropical_epac.py`, and `tropical_wpac.py` are the bounding coordinate extents, active storm feed endpoints (NHC vs. JTWC), and basin nomenclature. All spline math and plotting are identical.

### 4. Coupling & Concurrency Risks
* **Cgroup Sibling vs. Child Concurrency**: Transient systemd scopes run as siblings in `app.slice`. If multiple batch jobs run simultaneously without coordination, aggregate host memory can spike before soft limits engage.
* **Boto3 Client Thread Contention in `sat.py`**: When fetching geostationary GOES-16/18/19 ABI chunks across multiprocessing workers, shared botocore sessions can experience socket timeouts; each subprocess must maintain its own isolated session pool.
* **Glibc Sliding Mmap Threshold**: Without `fb_memwatch.pin_mmap_threshold()`, Python processes that allocate large raster arrays never return freed heap back to the OS.

---

## Part 4: Target Cleaned-Up Structure & Modularization Roadmap

```text
/mnt/fast/frostbyte_project/
├── frostbyte_gui.py               # Main launcher entrypoint (delegates tab builders)
├── core/                          # Plumbing (fb_limits, fb_memwatch, fb_owned, etc.)
├── engine/                        # Core meteorological engines (weather_maps, forecast_maps, sat, etc.)
├── feeds/                         # Ingestion feeds (NOAA, AWC, COD, NOMADS, etc.)
├── gui/                           # Extracted Qt components & dialogs
│   ├── tabs/                      # [Future Refactor] Modular tab controllers
│   │   ├── tab_radar.py
│   │   ├── tab_satrad.py
│   │   ├── tab_tropics.py
│   │   └── tab_models.py
│   ├── fb_mapwin.py
│   └── sector_map.py
├── products/                      # Lightweight product CLI utilities
│   ├── frostbyte.py               # Cleaned CLI tool (~450 LOC, zero ghost dependencies)
│   └── obs_meteogram.py
├── tropical/                      # Hurricane tools (unified via tropical_core.py)
├── web/                           # WebGL globes and browser assets
├── wxmath/                        # Thermodynamic and kinematic math
│
└── [SCRIPTS IDENTIFIED FOR IMMEDIATE DELETION]
    ├── skewt (1).py & skewt (2).py
    ├── fix_crtm_*.py (22 files)
    ├── probe_*.py (10 files)
    ├── *.bak files (5 files)
    └── *.log files (goes_prefetch.log, etc.)
```

---

## Part 5: Resolution & Notes for the Next Audit (Claude, 2026-09-25)

Everything below was checked against branch `installer-build` at `815a59f`; the fixes landed as
`8197ea7` (pushed). Line numbers in this report have already shifted; cite **function
names**, not line numbers — other sessions edit this tree concurrently.

### 5.1 Part 1, finding by finding

| # | Finding | Verdict | What was done / why |
| :--- | :--- | :--- | :--- |
| 1 | `nc` shadows netCDF4 | **Not a bug** | The loop is inside `async def create_intensity_plot(...)` in all three basin files, so `nc` is a **function local**; the module-level `nc` is untouched. Also, nothing in those files ever calls `nc.<anything>` — the netCDF4 import is unused. Loop variable renamed to `_leg_ncol` anyway, for readability. |
| 2 | Figure leaks in `_compose_globe_print` / `_keep_mesoanalysis_preview` / `ProductWindow._drop` / `web/fb_live_sky.py` / `web/fb_meso_global.py` | **Not a bug** | `_compose_globe_print` builds `matplotlib.figure.Figure(...)` + `FigureCanvasAgg` — the OO API. Such a figure is **never registered with pyplot's `Gcf`**, so nothing holds it once the function returns and the garbage collector takes it (figure↔canvas is a cycle, so it's GC rather than refcount, but it is collected); `plt.close(fig)` on it is a no-op. `_keep_mesoanalysis_preview` doesn't own the figure it's handed. Live slide figures are detached from pyplot at capture time by `gui/fb_figcapture.py` (`Gcf.destroy_fig`), so dropping the slide drops the last reference. The two `web/` citations don't hold either: `fb_live_sky.py` lines 203–220 are a legend-kwargs dict and the start of `class SkyClock` (no figure at all), and both files build their figures with OO `Figure()`, never pyplot. `fb_meso_global` also runs as its own lane process now, which exits after each build. |
| 3 | `JobCard.log` unbounded | **Real — fixed** | `self.log.setMaximumBlockCount(5000)` in `JobCard.__init__`. 5000 rather than 2500 because `_collect_job_logs` ships the whole card log in the diagnostics bundle; the failure journal only keeps the last 60 lines. Verified: 7000 lines in → blocks 2001–6999 kept. The "hundreds of MB" impact was never measured, and the dock already caps the card count (`self._job_max = 12`). |
| 4 | Ghost imports in `products/frostbyte.py` | **Real — fixed** | Heavy imports and the unused glass/theme block removed; module now imports `argparse`, `datetime`, `logging`, `math`, `re`, `sys`, `time`, `zoneinfo`, `requests`. `geopy` and `matplotlib.path` import lazily where used. Measured here: `utc` **2.3 s → 0.09 s**, max RSS ~31 MB. It matters because the GUI spawns this file (`SCRIPT_FILES["main_cli"]`) for METAR/TAF/mets/alerts/forecast/utc. The meteogram command still works: `obs_meteogram.py` sets its own theme and imports. The stray startup warnings about `./shapefiles/…` and `./icons` (relative paths, nothing used them) are gone too. |
| 5 | QWebEngine page retained after `_drop` | **Not a bug** | `make_web_view` builds the page as `_FBWebPage(prof, view)` — the **view is the page's Qt parent**, so `view.deleteLater()` destroys the page with it. `view._fb_page` only exists to keep a Python owner (see the `make_web_view` docstring). The proposed `setPage(None)` + `page.deleteLater()` adds nothing the parent/child teardown doesn't already do. |
| 6 | No User-Agent on NWS calls | **Real — fixed** | `NWS_HEADERS` on alerts, `/points`, and the tgftp zone text; Nominatim gets the same `USER_AGENT`. Don't propose placeholder contacts like `contact@frostbyte.local` — a fake contact is worse than none. |
| 7 | Root logger at DEBUG | **Real — fixed** | `basicConfig(level=logging.INFO)`; the unused `WeatherScript` logger was dropped. |
| 8 | Async/sync mix, dead GeoNames account | **Real — fixed, and worse than reported** | `run_forecast` is plain synchronous `requests` now. The `username=freeuser` GeoNames lookup meant **ZIP-code forecasts mostly failed outright**; ZIPs now go to Nominatim's structured `postalcode` search (no key). Verified live: `30120`, `Cartersville, GA`, `KJFK`. |

### 5.2 Part 2, file by file

| Item | Outcome |
| :--- | :--- |
| `skewt (1).py`, `skewt (2).py`, 22× `fix_crtm_*.py`, 10× `probe_*.py`, 5× `*.bak` | Deleted (39 files; none referenced by code, packaging or cron). |
| `code_1.128.1-…_amd64.deb` | Deleted — VS Code 1.139 is already installed. |
| `crtm_v2.3.0.tar.gz` | Deleted; the unpacked `CRTM/` tree stays. |
| `frostbyte_output_archive_2026-08-01.7z` | Moved to `/mnt/overflow/frostbyte_archive/`. |
| `goes_prefetch.log`, `fbyt_verify.log` | **Kept — these are live.** Cron appends to them every 10 min and every 3 h (see `crontab -l`). |
| `watch_wpac.log` | **Kept — live**, written by `watch_wpac.sh`. |
| `fb-env.tar.gz` | **Kept — not stale.** It is the conda-pack output of `packaging/linux/build_deb_local.sh` (and the Windows builder); it was written the day before this audit. |

### 5.3 Part 3 claims that don't hold

* **"Boto3 client thread contention in `sat.py`"** — no project code imports `boto3` or `botocore`. `engine/sat.py` fetches with `requests.Session` and `ThreadPoolExecutor`. There is nothing to fix.
* **"Without `fb_memwatch.pin_mmap_threshold()` …"** — it already exists and is called at GUI boot (`frostbyte_gui.py`, near the top, before the heavy imports), with a test (`core/test_memwatch.py`) pinning that order. Any "add this" suggestion needs to say *which other process* is missing it and show its RSS.
* **Folder count** — there are **twelve** source folders, listed in `fb_sources.FOLDERS`: `core, look, feeds, wxmath, engine, products, tropical, gui, web, ai, rota, tools`. The report lists nine and misses `look/`, `ai/` and `tools/`.
* **"Tropical basin files differ only in extents and endpoints"** — wrong, and so was Claude's first answer to it. **`tropical/tropical_core.py` already exists** (3,017 lines, 70 functions): it holds everything ATL and EPAC shared byte-for-byte *and* resolved to the same globals, which leaves 17 and 19 top-level functions in the twins. `draw_geo_labels`/`create_plot` stayed behind on purpose because they read per-basin globals (`GEO_LABELS`, `TRACK_ERROR_NM`); the module docstring explains the rule. WPAC (74 functions) is mostly standalone and imports four helpers from core. Any further consolidation starts from that docstring's rule.
* **Cgroup siblings** — lanes already go through `fb_limits.start_lane`, which registers each one for a cross-lane budget (`may_start_lane`) that the background rotas check before starting work. Clicked builds skip that budget **on purpose**: a user's request never waits on background work. Read `core/fb_limits.py` before raising this again.

### 5.4 What the next audit needs to do differently

1. **Check scope before calling something "shadowing."** A name bound inside a `def` is local. Only module-level (column-0) rebinding shadows an import.
2. **Tell pyplot figures from OO figures.** Only `plt.figure()` / `plt.subplots()` register in `Gcf` and can leak without `plt.close`. `Figure()` + `FigureCanvasAgg` cannot.
3. **Check Qt ownership.** A QObject built with a parent is destroyed with that parent. Look at the constructor arguments before claiming a retain cycle.
4. **Before calling a file dead,** check (a) its mtime, (b) `crontab -l`, (c) `packaging/`, (d) `SCRIPT_FILES` in `frostbyte_gui.py`, which is how the GUI spawns scripts, and (e) a repo-wide grep. Files written today are live.
5. **Measure memory claims or label them estimates.** "Hundreds of MB" with no measurement gets treated as a guess.
6. **Check for existing mechanisms** (`fb_memwatch`, `fb_limits`, `fb_owned`, `fb_figcapture`, `fb_nomads`) before proposing new ones. Most of the plumbing Part 3 asks for already exists in `core/`.
7. **Report exact commands for timings.** Your `--help` at 3.76 s and our `utc` at 2.3 s can't be reconciled without knowing the command, the interpreter, and what else was running.
8. **Constraints on any fix you propose:** a test that builds a `WeatherLauncherApp` costs ~5 GB, so GUI suites run one pytest module per process. Tests force Qt offscreen. Nothing inside the running app may `import frostbyte_gui` (it loads a second launcher). Heavy builds run one at a time, never in parallel.
9. **Don't invent contact details** (`contact@frostbyte.local`) in proposed headers. Point at the identity the codebase already uses, or leave the field for the maintainer to fill in.

### 5.5 Still open (not bugs, not actioned)

* The Part 4 roadmap (splitting `frostbyte_gui.py` into `gui/tabs/`). It's a refactor proposal and goes through the separate triage → extraction workflow. (The `tropical_core.py` half is already done; see 5.3.)
* `tropical_*.py` still carry an unused `import netCDF4 as nc`. It's harmless and was left for whoever next touches those imports.
* `products/frostbyte.py` has an unused `utc_parser` variable (ruff F841) that predates this audit. It's harmless.

---

## Part 6: Second Pass (Gemini) and Its Resolution (Claude, 2026-09-25)

Gemini's second pass agreed with the Part 5 verdicts, raised three new findings (A–C), and corrected
Claude's tropical claim (D). One correction to its reconciliation: `Figure()` objects are freed by the
**cyclic** garbage collector (figure↔canvas reference each other), not by plain refcounting. The
flat-RSS measurement it reports is the right evidence either way.

| # | Finding | Verdict | What was done / why |
| :--- | :--- | :--- | :--- |
| A | Wave GRIB2 temp file / unclosed cfgrib dataset (`tropical_atl/epac/wpac`, wave block) | **Mostly not a bug; one real side effect, fixed** | Tested with a real GRIB2 file. (1) `(_h * 3.28084)` is xarray arithmetic on a non-dask array, so it **computes eagerly**: the field is an in-memory `ndarray` before the `finally` removes the file, and reading it after the delete works. (2) cfgrib **does not hold the file open**: it reopens by path for each read (`cfgrib/messages.py`, `with open(self.filestream.path, "rb")`), and `/proc/self/fd` shows no handle on the GRIB before or after `ds.close()`. So the Windows `WinError 32` scenario doesn't happen. (3) What *does* happen: with the default `indexpath`, cfgrib writes `<tmp>.grib2.<hash>.idx` beside the temp file, and nothing removed it. Fix, in all three basins: `backend_kwargs={'indexpath': ''}` (the repo's existing convention; see `radar_mrms.py`, `fb_gfsbox.py`, `hafs_moisture.py`), plus `ds = None` before the `try` and `ds.close()` in the `finally`. |
| B | `_MAP_MEMO` in `engine/radar_nexrad.py` never evicts | **Real — fixed** | The disk memos were pruned to `_MAP_MEMO_KEEP` (24), but the dict wasn't. It is now LRU: `_map_layers` pops the entry and re-inserts it on every use, and evicts the least recently used entry above 24. Verified: 30 windows → 24 kept; touching the oldest one and adding a new one evicts the next-oldest instead. Gemini's proposed fix evicted in insertion order, which would have thrown out a window that is still in use. |
| C | `requests.Session()` never closed in `sat.py` (`fetch_himawari_geocolor`, `fetch_tc_realtime_floater`) | **Hygiene, not a bug — left alone** | Both sessions are function locals. They become unreachable when the function returns, and their pools close when they are collected. No leak accumulates across calls. Wrapping them in `with` would re-indent two long functions in a file other sessions edit, for no measurable gain. |
| D | `tropical_core.py` already exists | **Gemini is right** | Part 5.3 and 5.5 corrected above. |

### Also checked during this pass
* `/tmp/fb_mrms_*.grib2.gz` (86 files, ~144 MB on the day) looks like litter but isn't: it's `radar_mrms`'s deliberate slot cache, which prunes itself on a 6-hour lifetime (`radar_mrms.py`, the `fb_mrms_` prefix sweep).

### Notes for the next pass
* **Test lazy-loading claims.** Check whether an operation actually defers (xarray arithmetic on a non-dask array doesn't) and whether the backend holds a handle (cfgrib doesn't). A 15-line script with a real GRIB file settles it.
* **When proposing a cache bound, say what order it evicts in.** FIFO on a memo that gets hit again and again evicts the hottest entry.

---

## Part 7: Full Test Suite and the HDF5 Exit Crash (Claude, 2026-09-25)

### 7.1 The run
`scripts/run_tests_per_module.sh -j 1`: every module in its own process, one at a time, inside a
`systemd-run --user --scope -p MemoryMax=24G -p MemorySwapMax=0` cap, with FrostByte closed.
**239 modules: 238 passed, none of them on a retry.** One failed twice: `gui/test_satrad_rail.py`.
All 31 of its tests passed, then the process exited with **139 (SIGSEGV)**.

### 7.2 Diagnosis
Standalone runs reproduced it about half the time. `faulthandler` printed nothing, so the crash happened
after Python had finalized. The native stack from `coredumpctl info` was:

```text
__run_exit_handlers -> H5_term_library -> H5F_term_package -> H5I_clear_type
  -> H5F__close_cb -> ... -> H5FD_close -> h5py.h5fd.H5FD_fileobj_close -> (python3)
```

HDF5's own `atexit` was closing an h5py file that had been opened **through a Python file object**. Closing
it calls back into Python, which was already gone. A spy on the test run showed the source:
`sector_map._start_meso_fetch` runs `sat.live_meso_sectors` on daemon threads (twice per run). That
function opened each GOES meso granule with `xr.open_dataset(s3file, engine="h5netcdf")` and **never
closed the dataset**, so the h5py handle outlived the S3 file object it reads through. A fetch still in
flight when pytest exited left the handle for HDF5's atexit to close.

Commit `815a59f` had already stubbed `sat.live_storm_sectors` in this test for "exit 139 after 31 passes".
That was the same symptom, but it missed this second live fetch.

### 7.3 Fixes
| Commit | Change |
| :--- | :--- |
| `45c31ee` | `sat.live_meso_sectors`: the dataset opens in the same `with` as the S3 file, so it closes first. Checked live: both GOES-East floaters still locate. `gui/test_satrad_rail.py` stubs `live_meso_sectors` beside the existing `live_storm_sectors` stub, so the test no longer touches the network. Result: **6 of 6 clean runs** after the change, against 1 crash in 2 before. |
| `d359b3c` | The other `h5netcdf`-over-a-file-object reads **whose data is all consumed inside the block** now close on every path: `load_glm_flashes` (a granule that raised mid-read used to skip `g.close()`), `_isatss_mosaic_from_urls` (each tile closes in a `finally`), and `_composite_fetch_side` (it returns only materialized arrays, the projection and a time string). Checked against live S3: composite G19 CONUS C13; GLM with 16 granules plus a deliberately bad URL; an ISatSS 6-tile C13 crop. The `sat.py` test modules pass. |

**Deliberately left alone:** `sat()`'s single-band S3 read and `_fetch_goes_mcmip_rgb`. Both hand `ds` on to
`plot_goes` **after** the `with` block, so closing it inside would change what the plotter can read, on the most-used
satellite products. The crash record (7.4) shows no render process ever crashing this way. If this is
revisited, the fix is to materialize exactly what `plot_goes` reads and then close. Don't just `.load()`
the whole dataset: a full-disk MCMIP holds 16 bands.

### 7.4 Crash census (`journalctl -t systemd-coredump`, 2026-09-01 → 09-25)
517 core dumps. Grouped by the first non-libc frame:

| Count | Signature | Source |
| ---: | :--- | :--- |
| ~300 | `QMessageLogger::fatal` | Earlier Claude sessions' ad-hoc test runs and scratch scripts (`test_nexrad_panes`, `test_specialty_merge`, `qtreal.py`, …), not FrostByte itself. None since 09-23, and none in the 7.1 run. |
| 65 | node `OOMErrorHandler` | Node tooling, not FrostByte. |
| 36 | `QWebEnginePage::setVisible` | Qt/WebEngine teardown in test or scratch processes. Not investigated. |
| **7** | **`H5FD_fileobj_close`** | **All** of them are `test_satrad_rail` runs or in-process GUI screenshot scripts, which is the meso-floater path fixed in `45c31ee`. **None** came from a `sat.py` render process. |

### 7.5 Notes for the next pass
* **An exit code of 139 after "N passed" is a teardown crash, not a test failure.** Read the native stack
  (`coredumpctl info <pid>`); `faulthandler` can't see a crash after finalization.
* **`H5FD_fileobj_close` in a core means an h5py file opened on a Python file object was never closed.**
  Look for `xr.open_dataset(<file object>, engine="h5netcdf")` or `h5py.File(<file object>)` without a `with`,
  especially on daemon threads.
* **Use the crash journal to rank risks.** One grep of `journalctl -t systemd-coredump` shows which
  processes actually crash and how often. That beats reasoning about which ones might.
* **Before "just close it," check who reads the object after the block.** A dataset returned or passed
  on after its file closes is still in use.

---

## Part 8: Third Pass (Gemini, 2026-09-25) — Static Import Audit, Satellite Dataset Readers, WebEngine Crash Forensics & GUI Split Plan

This pass addresses the four tasks requested in the 2026-09-25 roadmap under the rules of `GEMINI.md`. All investigations were strictly read-only; no benchmarks or destructive tests were run.

### 8.1 Slow Startup: Static Audit of Unused Module-Level Imports in `SCRIPT_FILES`

`frostbyte_gui.py:SCRIPT_FILES` defines 274 script mappings. An AST scan (`ruff check --select=F401`) of all unique existing target files revealed **41 non-state script modules** and **36 state-map families** carrying unused imports at module scope.

#### High-Impact Candidates (Heavy Libraries Imported at Module Level):
1. **`products/skewt.py` (10 unused imports)**:
   - Line 406: `from siphon.simplewebservice.wyoming import WyomingUpperAir`. Siphon is an exceptionally heavy dependency (pulls in `protobuf`, `beautifulsoup4`, `requests`, etc.). Lines 1202 and 1264 explain that Wyoming was replaced by direct requests, but the top-level import remained.
   - Also unused at module level: `metpy.plots.add_metpy_logo`, `metpy.plots.wx_symbols.sky_cover`, `scipy.interpolate.interp1d`, `random`.
2. **`tropical/tropical_atl.py` & `tropical/tropical_epac.py` (45 unused imports each)**:
   - When Atlantic and East Pacific were refactored to delegate to `tropical_core.py`, ~35 re-exported constants and helpers (`_US_ROAD_GEOMS`, `_ICON_CACHE`, `_NHC_TEXT_MEMO`, `LAND_EDGE`, `FROSTBYTE_ICON`, `ROAD_COLOR`, etc.) remained in the twin basin files without being referenced.
   - Also unused at module level: `cartopy.io.shapereader`, `netCDF4`, `scipy.spatial.QhullError`, `scipy.optimize.brentq`.
3. **`tropical/tropical_outlook_atl.py` (7 unused imports)**:
   - Imports `requests`, `bs4.BeautifulSoup`, `xml.etree.ElementTree`, `textwrap`, `math` at module scope without using them.
4. **`engine/sat.py` (6 unused imports)**:
   - `cartopy`, `metpy.plots.ctables.registry`, `itertools.product`, `glob.glob`, `token`, `matplotlib.patches.Rectangle`.
5. **`tropical/tropical_wpac.py` (5 unused imports)**:
   - `gzip`, `scipy.spatial.QhullError`, `matplotlib.patches.Rectangle`, `netCDF4`.
6. **`state_maps/` batch scripts (72 files)**:
   - All 36 `state_maps/*_wx.py` files import `scipy.ndimage`, `descartes.PolygonPatch`, `mpl_toolkits.axes_grid1.make_axes_locatable`, and `shapely.geometry.MultiPolygon` (27 unused imports each).
   - All 36 `state_maps/*_wx_fcst.py` files import `scipy.interpolate.griddata`, `unlzw3`, `shutil`, `zipfile`, and `xarray.backends.NetCDF4DataStore` (9 unused imports each).

*Note: In accordance with `GEMINI.md`, import timings for these scripts are deferred until scheduled with Evan.*

---

### 8.2 Safe Closure of the Two Satellite Paths in `engine/sat.py`

In Part 7, `sat()`'s single-band S3 read and `_fetch_goes_mcmip_rgb` were left open because `ds` was handed downstream to `plot_goes()`.

#### Exact Inventory of Fields Read from `ds` by `plot_goes()`:
An AST inspection of `plot_goes(ds, arr, var_name, ...)` confirms that **`plot_goes` never reads imagery data variables from `ds`**. The data arrays are already extracted before `plot_goes` is called (`arr = var.metpy.quantify().load()` in `sat()`, and `rgb` array in `_fetch_goes_mcmip_rgb`).

`plot_goes` touches `ds` strictly for geometry metadata (lines 4900–4938):
1. **Projection**:
   - `ds['geostationary'].metpy.cartopy_crs` OR `ds['geospatial_lat_lon_ids'].metpy.cartopy_crs` OR `ds[arr.attrs.get('grid_mapping')]`
2. **Coordinates**:
   - `ds['x']` and `ds['y']` (or `ds['longitude']` and `ds['latitude']`)
3. **Units Attribute**:
   - `ds.x.units` (checked for `'rad'` to scale by `perspective_point_height`)
4. **Bounds**:
   - Extents calculated via `float(x.min())`, `float(x.max())`, `float(y.min())`, `float(y.max())`

#### Safe Closure Blueprint:
Instead of passing the entire unclosed `ds` out of the S3 file context, `sat()` and `_fetch_goes_mcmip_rgb()` can selectively load only these metadata variables inside the `with _fh as f:` block:
```python
# Inside `with _fh as f:`
x_coord = ds['x'].load()
y_coord = ds['y'].load()
proj = ds['geostationary'].metpy.cartopy_crs if 'geostationary' in ds else ...
# ds can now be cleanly closed before exiting the `with` block!
```
Passing `(x_coord, y_coord, proj)` or a minimal 2-variable Dataset allows `ds.close()` to run immediately without loading unneeded bands (avoiding the 16-band full-disk memory trap).

---

### 8.3 Forensic Analysis of the 36 `QWebEnginePage::setVisible` Crashes

We queried `journalctl -t systemd-coredump --since "2026-09-01"` and cross-referenced all 36 core dumps triggering `_ZN14QWebEnginePage10setVisibleEb`.

#### Crash Distribution by Executable:
* **16 crashes**: `pytest gui/test_sky_in_tab.py`
* **19 crashes**: Claude ad-hoc exploration scratchpads (`shot_rails.py`, `panel_probe*.py`, `b_crash.py`, `smoke_sky_tab.py`, `shot.py`, `shot2.py`, `probe_bar.py`, `probe_page.py`, `host_proof.py`, `proof_jobsbar.py`, `probe_floaters.py`)
* **1 crash**: `python3 frostbyte_gui.py` (PID 100210, on Mon 2026-09-21 11:05:37 EDT)

#### Disassembly and Crash Mechanism:
Disassembling `_ZN14QWebEnginePage10setVisibleEb` in `.venv-1/.../libQt6WebEngineCore.so.6`:
```asm
0x0542966c <+12>: mov 0x10(%rdi),%rbp   # rbp = this->d_ptr
0x05429670 <+16>: mov 0x10(%rbp),%rdi   # CRASH: dereferencing rbp (d_ptr)
```
The crash occurs at offset `+16` due to a null or dangling `d_ptr` on `QWebEnginePage`.

#### Call Chain (Common to all 36 dumps):
```text
#24 QWidgetPrivate::handleClose (or QWidgetPrivate::hide_helper)
#20 QWidgetPrivate::setVisible(false)
#10-#19 QWidgetPrivate::hideChildren()
#4  sipQWebEngineView::hideEvent(QHideEvent*)
#3  QWebEnginePage::setVisible(false)  <-- SIGSEGV (offset +16)
```

#### Diagnosis:
1. When a parent window or tab closes or hides, Qt's `QWidgetPrivate::hideChildren()` delivers `QHideEvent` to every child widget.
2. `QWebEngineView::hideEvent` unconditionally delegates to `page()->setVisible(false)`.
3. If `page` was already deleted, unparented, or partially torn down by garbage collection / `deleteLater()` while the view widget remained in the hierarchy, `page()` returns a dangling pointer whose C++ destructor has already destroyed `d_ptr`.
4. **App Impact**: This can hit the live application whenever a top-level window containing a web view closes (`QWidgetPrivate::handleClose`), as evidenced by PID 100210.
5. **Remedy**: Subclass or wrap `QWebEngineView.hideEvent` in `make_web_view()` to ensure it only calls `super().hideEvent(event)` if `self.page()` is non-null and not marked as deleted (`sip.isdeleted(self.page())`).

---

### 8.4 Grounded Split Plan for `frostbyte_gui.py` (46,443 LOC)

`frostbyte_gui.py` remains a 46k-line monolithic shell because 8 primary tabs and their runners are defined inside `WeatherLauncherApp`.

#### Target Module Layout under `gui/tabs/`:
```text
gui/tabs/
├── __init__.py
├── tab_state_maps.py       # setup_state_maps_tab (~1,800 LOC)
├── tab_mesoanalysis.py     # setup_mesoanalysis_tab (~3,100 LOC)
├── tab_satrad.py           # setup_satrad_tab (~6,000 LOC: Satellite & Radar split)
├── tab_specialty.py        # setup_specialty_tab (~10,000 LOC: Tropics, Models, Space)
├── tab_preview.py          # _build_preview_tab (~900 LOC: Preview & product dock)
├── tab_utilities.py        # setup_utilities_tab (~1,800 LOC: Obs, text tools)
├── tab_settings.py         # setup_settings_tab (~2,300 LOC: Settings, preferences)
└── tab_guides.py           # setup_guides_tab (~800 LOC: Weather School, documentation)
```

#### Decoupling Seams & Rules (Conforming to `GEMINI.md`):
1. **Attribute Preservation**: External tests (`test_app_shell.py`, `test_product_bar.py`, `test_mapwin.py`) access attributes directly on the window (e.g. `win.radar_nexrad_box`, `win.nexrad_viewer`, `win._tab_pages`). Each tab module controller must accept `app` and attach its widgets directly to `app`.
2. **No Circular Imports**: Nothing inside `gui/tabs/` may `import frostbyte_gui` (to avoid launching a second app). The tab builders take `(app, container)` as arguments.
3. **Borrowed Methods**: Standalone test suites (`test_codmodels_host`, `test_fan_rota`) borrow methods like `_maybe_boxology` onto dummy hosts. These must remain at module level in `frostbyte_gui.py` or be cleanly re-exported.
4. **Outcome**: Moves ~27,000 lines out of `frostbyte_gui.py`, leaving the core launcher at ~15,000 lines (window framing, menu ribbon, global runner dispatch, and cgroup process lifecycle).

---

## Part 9: Resolution of Part 8 (Claude, 2026-09-25)

| Part 8 item | Verdict | What was done / why |
| :--- | :--- | :--- |
| **8.1** Unused imports in `SCRIPT_FILES` scripts | **Accurate list; not worth changing** | Import cost was measured **on top of the stack these scripts already load** (numpy, xarray, matplotlib, cartopy, metpy): siphon's Wyoming module adds **0.072 s**, bs4 0.022 s, netCDF4 0.004 s, descartes and unlzw3 0.003 s, and `scipy.spatial/optimize/ndimage/interpolate` 0.000 s (already loaded). `products/frostbyte.py` was different: a *text* CLI loading a whole plotting stack it never used, which cost 2.2 s. Removing the names Gemini found would touch ~80 files, including 72 generated state-map scripts, to save hundredths of a second. The `tropical_core` names in the ATL/EPAC twins cost nothing, because `tropical_core` is imported anyway. "Siphon is an exceptionally heavy dependency" doesn't survive measurement. |
| **8.2** Close `ds` in `sat()` and `_fetch_goes_mcmip_rgb` | **Inventory correct; implemented** | Gemini's list of what `plot_goes` reads is right. It missed that `sat()` itself reads `ds.attrs['time_coverage_start']` and `ds.time` after the block, but those are attributes and coordinates too. All of them are in memory once the file is open, so the simple form is enough: `with _fh as f, xr.open_dataset(f, …) as _raw:`, with no need to copy out x/y/proj first. **Checked on the real code path without rendering:** `sat()` run with `plot_goes` swapped for a stub that performs exactly `plot_goes`'s `ds` reads, for IR channel 14 and the Nighttime Microphysics RGB (202) over `southeast`. Both reached the stub with the right projection, extents and timestamp, and `h5py.h5f.get_obj_ids(OBJ_FILE)` returned **0** open files. **Finding:** the *old* code also had 0 open files at that point, so this path wasn't leaking in practice. The change makes the close deterministic, including when a read raises. The `sat` test modules and `test_satrad_rail` pass. |
| **8.3** `QWebEnginePage::setVisible` crashes | **Real crash, already fixed; the proposed remedy wouldn't work** | The dates settle it. All 16 `test_sky_in_tab` crashes fall within 09-23 09:38–10:07, the debugging session that ended in commit `a6fd0eb` (10:13), where `conftest.pytest_unconfigure` releases the web profile the way the app's `__main__` does. There have been **none since**, and the 7.1 full run was clean. The one app crash (PID 100210, 09-21 11:05) wasn't "a window closing": frames #33–#37 are `QWidget::~QWidget` ← `sipQMainWindow` dtor ← `cleanup_qobject` ← `sip_api_visit_wrappers` ← **`cleanup_on_exit`**, i.e. PyQt destroying the main window **at interpreter exit**, after the event loop had ended. That is the teardown-order bug `_release_web_profile` (views before profile, 09-17) and the 09-21 exit rework (`30f09f0`: `end_with`, `mark_closing`, lanes stopped) are there for. The app has 4 core dumps this month (09-07 ×2, 09-18, 09-21) and none since the rework. **Proposed guard rejected:** once the C++ page is freed, `view.page()` wraps the dangling pointer in a fresh sip wrapper, which `sip.isdeleted()` reports as alive. The guard can't detect the case it's meant for, and every view would need a Python `hideEvent` override. If it recurs, capture the stack and check which view was missed by `_release_web_profile`'s `app.allWidgets()` sweep. Also, `make_web_view` lives in `frostbyte_gui.py`; there is no `gui/web_view.py`. |
| **8.4** `frostbyte_gui.py` split plan | **Direction fine; names and sizes wrong** | From the AST (`WeatherLauncherApp`: 795 methods, 29,107 lines): `setup_satrad_tab` and `setup_specialty_tab` **don't exist**. The real large builders are `setup_specialty_plots_tab` (1,647 lines), `setup_regional_maps_tab` (1,232, **missing from the plan**), `_build_satellite_card` (634), `setup_settings_tab` (615) and `_build_radar_card` (452). The per-tab figures in 8.4 (for example "state maps ~1,800", where the method is 255 lines) must count each tab's helper methods as well, but the plan doesn't say which ones. A usable plan has to list, per target module, **the methods that move**, found by call graph from each `setup_*` builder, plus the methods tests borrow onto stand-in hosts. Left for the separate triage → extraction workflow. |

### Notes for the next pass
* **Measure import cost relative to what the script already loads.** A module that the rest of the stack already pulls in costs nothing to import again.
* **Read the whole native stack, not just the top frames.** The bottom frames say *when* it crashed: `cleanup_on_exit` / `__run_exit_handlers` mean interpreter exit, not user action.
* **Line crash dates up against `git log`.** A cluster of crashes that stops at a commit is probably a bug that has already been fixed.
* **Check that a proposed guard can see the failure it's meant to catch.** `sip.isdeleted` can't see a C++ object that was freed behind its wrapper.
* **Cite names that exist.** Check function and file names against the tree (`gui/web_view.py`, `setup_satrad_tab`).

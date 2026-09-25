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
> Part 10 (Gemini's split plan) is answered in Part 11: the inventory checks out exactly, but it needs a
> Phase 0 before any tab can move.
> Part 12 (Gemini's Phase 0 plan) is answered in Part 13: the grouping is sound, but the step order would run
> the suite with test patches disconnected, and Phase 0 is ~10,400 lines, not a re-export.
> Part 14 (Gemini's revised Phase 0) is answered in Part 15: close to executable. It needs the web-profile
> singleton moved as a unit, two slice-order fixes, and the guarded imports carried over.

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

---

## Part 10: Grounded AST Split Plan for `frostbyte_gui.py` (Gemini, 2026-09-25)

This split plan was generated by an exact AST traversal of `WeatherLauncherApp` and all 152 git-tracked test modules. Every method name, line count, call connection, and test dependency is taken directly from the AST. Nothing is estimated.

### 10.1 Metric Totals and High-Level Architecture

- **Total `frostbyte_gui.py` line count**: 46,443 LOC
  - Module imports, `SCRIPT_FILES` (~274 script mappings), themes, icons, and standalone UI classes (`ProductWindow`, `SatradGlobe`, `MesoPanel`, `CommandPalette`, `ElidedLabel`, `PreviewLabel`, etc.): lines 1–17,124 (~17,120 LOC)
  - `WeatherLauncherApp` class definition: lines 17,125–46,227 (**795 methods**, **26,462 LOC**)
  - Bootstrap, QApplication setup, profile release, and exit handlers: lines 46,228–46,443 (~215 LOC)
- **Target Architecture**:
  - Extract **615 methods (20,923 LOC)** into **9 tab modules** under `gui/tabs/`
  - Extract **34 cross-tab helper methods (786 LOC)** into `gui/tabs/shared_tab_helpers.py`
  - Retain **146 core methods (4,753 LOC)** in `frostbyte_gui.py` for window framing, process/lane execution, AI discussion orchestration, product window docking, UI state persistence, navigation, and shortcuts.

| Target Module | Primary Builder / Entry | Methods | Exact LOC | Key Responsibilities |
| :--- | :--- | ---: | ---: | :--- |
| [`gui/tabs/tab_preview.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_preview.py) | `_build_preview_tab` | 1 | 40 | Preview Tab |
| [`gui/tabs/tab_state_maps.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_state_maps.py) | `setup_state_maps_tab` | 27 | 719 | State Maps Tab |
| [`gui/tabs/tab_mesoanalysis.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_mesoanalysis.py) | `setup_mesoanalysis_tab` | 50 | 1,769 | Mesoanalysis Tab (Global Analysis & Point Inspector) |
| [`gui/tabs/tab_regional_maps.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_regional_maps.py) | `setup_regional_maps_tab` | 119 | 5,064 | Regional Maps Tab (Mesoanalysis > Products) |
| [`gui/tabs/tab_satrad.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_satrad.py) | `setup_sat_radar_tab` | 147 | 4,240 | Satellite & Radar Tab |
| [`gui/tabs/tab_specialty.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_specialty.py) | `setup_specialty_plots_tab` | 158 | 5,885 | Specialty Plots Tab |
| [`gui/tabs/tab_utilities.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_utilities.py) | `setup_utilities_tab` | 46 | 1,043 | Utilities Tab |
| [`gui/tabs/tab_guides.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_guides.py) | `setup_guides_tab` | 6 | 326 | Guides Tab |
| [`gui/tabs/tab_settings.py`](file:///mnt/fast/frostbyte_project/gui/tabs/tab_settings.py) | `setup_settings_tab` | 61 | 1,837 | Settings Tab |
| [`gui/tabs/shared_tab_helpers.py`](file:///mnt/fast/frostbyte_project/gui/tabs/shared_tab_helpers.py) | *(shared helpers)* | 34 | 786 | Cross-tab foldable rails, saved-look switches, rail containers, inspection bridges |
| [`frostbyte_gui.py`](file:///mnt/fast/frostbyte_project/frostbyte_gui.py) *(Core Shell)* | `__init__` / runners | 146 | 4,753 | Window framing, lane/process dispatch, product window, UI state, navigation |
| **TOTAL** | | **795** | **26,462** | *(100% of all WeatherLauncherApp methods accounted for)* |

---

### 10.2 Exact Method Inventory per Tab Module

#### 10.2.1 `gui/tabs/tab_preview.py` (Preview Tab)
- **Total Size**: 1 methods, **40 LOC**
- **Methods Read/Borrowed in Tests**: 0 methods
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_build_preview_tab` | 40 | 17596 | — |

#### 10.2.2 `gui/tabs/tab_state_maps.py` (State Maps Tab)
- **Total Size**: 27 methods, **719 LOC**
- **Methods Read/Borrowed in Tests**: 2 methods
  - Test dependencies:
    - `_on_state_detail` (15 LOC) accessed in: `feeds/test_state_and_sites.py`
    - `on_generate_state_spc` (10 LOC) accessed in: `gui/test_recent_products.py`
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_arm_state` | 6 | 26250 | — |
  | `_build_state_picker_panel` | 68 | 25092 | — |
  | `_city7day_state_code` | 2 | 25709 | — |
  | `_climrep_state_code` | 2 | 25784 | — |
  | `_mark_engine_availability` | 28 | 25679 | — |
  | `_on_state_action` | 52 | 25241 | — |
  | `_on_state_detail` | 15 | 25161 | `test_state_and_sites.py` |
  | `_refresh_city7day_cities` | 10 | 25712 | — |
  | `_refresh_climrep_stations` | 13 | 25787 | — |
  | `_show_city_obs` | 30 | 25210 | — |
  | `_show_state_alerts` | 32 | 25177 | — |
  | `on_generate_city7day` | 60 | 25723 | — |
  | `on_generate_climate_report` | 10 | 25801 | — |
  | `on_generate_ndfd_map` | 6 | 25595 | — |
  | `on_generate_state_ceil` | 8 | 25658 | — |
  | `on_generate_state_ero` | 11 | 25667 | — |
  | `on_generate_state_map` | 3 | 25550 | — |
  | `on_generate_state_md` | 6 | 25641 | — |
  | `on_generate_state_spc` | 10 | 25602 | `test_recent_products.py` |
  | `on_generate_state_vis` | 9 | 25648 | — |
  | `on_generate_state_wwa` | 6 | 25613 | — |
  | `on_generate_state_wwaadv` | 9 | 25631 | — |
  | `on_generate_state_wwanc` | 10 | 25620 | — |
  | `on_ndfd_map_pick` | 9 | 42335 | — |
  | `on_specialty_map_pick` | 40 | 42345 | — |
  | `on_state_map_pick` | 9 | 42325 | — |
  | `setup_state_maps_tab` | 255 | 25294 | — |

#### 10.2.3 `gui/tabs/tab_mesoanalysis.py` (Mesoanalysis Tab (Global Analysis & Point Inspector))
- **Total Size**: 50 methods, **1,769 LOC**
- **Methods Read/Borrowed in Tests**: 31 methods
  - Test dependencies:
    - `_focus_drifted` (30 LOC) accessed in: `web/test_globe_overlays.py`
    - `_globe_auto_done` (10 LOC) accessed in: `gui/test_mapwin.py`
    - `_globe_auto_frames` (44 LOC) accessed in: `core/test_lane_limits.py`, `gui/test_globe_timebrowse.py`
    - `_globe_auto_tick` (84 LOC) accessed in: `core/test_lane_limits.py`, `gui/test_globe_timebrowse.py`
    - `_globe_book_result` (29 LOC) accessed in: `gui/test_mapwin.py`
    - `_globe_frame_is_archive` (17 LOC) accessed in: `gui/test_globe_timebrowse.py`
    - `_globe_loop_frames` (13 LOC) accessed in: `core/test_lane_limits.py`, `gui/test_globe_timebrowse.py`
    - `_globe_overlay_tick` (55 LOC) accessed in: `web/test_globe_overlays.py`
    - `_globe_watch_build` (56 LOC) accessed in: `gui/test_mapwin.py`
    - `_mapwin_global` (101 LOC) accessed in: `gui/test_mapwin.py`
    - `_mapwin_globe` (163 LOC) accessed in: `gui/test_mapwin.py`
    - `_mapwin_globe_frame_build` (75 LOC) accessed in: `gui/test_globe_timebrowse.py`
    - `_mapwin_globe_frame_list` (36 LOC) accessed in: `gui/test_globe_timebrowse.py`
    - `_mapwin_globe_frame_path` (21 LOC) accessed in: `gui/test_globe_timebrowse.py`, `gui/test_meso_browse.py`
    - `_mapwin_globe_newest` (31 LOC) accessed in: `gui/test_globe_timebrowse.py`, `gui/test_mapwin.py`, `web/test_storm_globe_gui.py`
    - `_mapwin_globe_product_path` (21 LOC) accessed in: `gui/test_globe_timebrowse.py`, `gui/test_mapwin.py`
    - `_mapwin_globe_reopen` (9 LOC) accessed in: `gui/test_mapwin.py`
    - `_mapwin_script` (6 LOC) accessed in: `gui/test_globe_print.py`, `gui/test_mapwin.py`, `gui/test_mapwin_shipped.py`, `gui/test_meso_globe_menu.py`, `web/test_globe_overlays.py`
    - `_mapwin_web_view` (16 LOC) accessed in: `gui/test_mapwin.py`, `gui/test_mapwin_shipped.py`
    - `_meso_menu_generate` (31 LOC) accessed in: `gui/test_meso_globe_menu.py`
    - `_meso_menu_spec` (35 LOC) accessed in: `gui/test_meso_globe_menu.py`
    - `_meso_open_row` (12 LOC) accessed in: `gui/test_meso_globe_menu.py`
    - `_meso_point_dossier` (47 LOC) accessed in: `gui/test_meso_point.py`
    - `_meso_point_window` (8 LOC) accessed in: `gui/test_map_point.py`, `gui/test_meso_point.py`
    - `_meso_read_discussion` (45 LOC) accessed in: `gui/test_meso_globe_menu.py`
    - `_on_map_point` (65 LOC) accessed in: `gui/test_map_point.py`
    - `_on_meso_detail` (100 LOC) accessed in: `gui/test_meso_globe_menu.py`, `gui/test_meso_point.py`
    - `_start_overlay_fetch` (40 LOC) accessed in: `web/test_globe_overlays.py`
    - `globe_feeds_down` (11 LOC) accessed in: `gui/test_meso_browse.py`
    - `globe_overlay_json` (7 LOC) accessed in: `gui/test_globe_timebrowse.py`, `gui/test_meso_browse.py`
    - `is_seed_globe` (6 LOC) accessed in: `gui/test_globe_in_tab.py`, `gui/test_mapwin.py`, `gui/test_meso_browse.py`
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_adopt_overlay_bundle` | 22 | 24028 | — |
  | `_baked_pages_refreshed` | 12 | 23573 | — |
  | `_focus_drifted` | 30 | 23956 | `test_globe_overlays.py` |
  | `_globe_auto_done` | 10 | 23749 | `test_mapwin.py` |
  | `_globe_auto_frames` | 44 | 23690 | `test_lane_limits.py`, `test_globe_timebrowse.py` |
  | `_globe_auto_tick` | 84 | 23586 | `test_lane_limits.py`, `test_globe_timebrowse.py` |
  | `_globe_book_result` | 29 | 23760 | `test_mapwin.py` |
  | `_globe_build_watchdog` | 18 | 23671 | — |
  | `_globe_frame_is_archive` | 17 | 24581 | `test_globe_timebrowse.py` |
  | `_globe_loop_frames` | 13 | 23735 | `test_lane_limits.py`, `test_globe_timebrowse.py` |
  | `_globe_overlay_done` | 52 | 24051 | — |
  | `_globe_overlay_path` | 2 | 23889 | — |
  | `_globe_overlay_tick` | 55 | 23892 | `test_globe_overlays.py` |
  | `_globe_watch_build` | 56 | 23790 | `test_mapwin.py` |
  | `_globe_watch_done` | 10 | 23847 | — |
  | `_goto_meso_browse` | 7 | 21572 | — |
  | `_mapwin_global` | 101 | 21744 | `test_mapwin.py` |
  | `_mapwin_globe` | 163 | 21580 | `test_mapwin.py` |
  | `_mapwin_globe_frame_build` | 75 | 24658 | `test_globe_timebrowse.py` |
  | `_mapwin_globe_frame_list` | 36 | 24621 | `test_globe_timebrowse.py` |
  | `_mapwin_globe_frame_path` | 21 | 24599 | `test_globe_timebrowse.py`, `test_meso_browse.py` |
  | `_mapwin_globe_newest` | 31 | 21902 | `test_globe_timebrowse.py`, `test_mapwin.py`, `test_storm_globe_gui.py` |
  | `_mapwin_globe_product_path` | 21 | 24544 | `test_globe_timebrowse.py`, `test_mapwin.py` |
  | `_mapwin_globe_reopen` | 9 | 24734 | `test_mapwin.py` |
  | `_mapwin_render` | 25 | 24953 | — |
  | `_mapwin_script` | 6 | 24946 | `test_globe_print.py`, `test_mapwin.py`, `test_mapwin_shipped.py`, `test_meso_globe_menu.py`, `test_globe_overlays.py` |
  | `_mapwin_web_view` | 16 | 21846 | `test_mapwin.py`, `test_mapwin_shipped.py` |
  | `_meso_boot_detail` | 15 | 28428 | — |
  | `_meso_capture_view` | 5 | 38811 | — |
  | `_meso_menu_generate` | 31 | 38779 | `test_meso_globe_menu.py` |
  | `_meso_menu_point_products` | 52 | 38717 | — |
  | `_meso_menu_show` | 8 | 38770 | — |
  | `_meso_menu_spec` | 35 | 38580 | `test_meso_globe_menu.py` |
  | `_meso_open_row` | 12 | 38817 | `test_meso_globe_menu.py` |
  | `_meso_point_dossier` | 47 | 38830 | `test_meso_point.py` |
  | `_meso_point_window` | 8 | 38454 | `test_map_point.py`, `test_meso_point.py` |
  | `_meso_read_discussion` | 45 | 38878 | `test_meso_globe_menu.py` |
  | `_on_map_point` | 65 | 38463 | `test_map_point.py` |
  | `_on_meso_detail` | 100 | 38616 | `test_meso_globe_menu.py`, `test_meso_point.py` |
  | `_open_globe_window` | 38 | 21863 | — |
  | `_pick_locator_region` | 30 | 18281 | — |
  | `_refresh_baked_pages` | 14 | 23558 | — |
  | `_show_locator_map` | 48 | 18312 | — |
  | `_start_overlay_fetch` | 40 | 23987 | `test_globe_overlays.py` |
  | `_watch_alerts_tick` | 22 | 22370 | — |
  | `globe_feeds_down` | 11 | 24532 | `test_meso_browse.py` |
  | `globe_overlay_json` | 7 | 23871 | `test_globe_timebrowse.py`, `test_meso_browse.py` |
  | `globe_overlay_wake` | 9 | 23879 | — |
  | `is_seed_globe` | 6 | 24525 | `test_globe_in_tab.py`, `test_mapwin.py`, `test_meso_browse.py` |
  | `setup_mesoanalysis_tab` | 156 | 21415 | — |

#### 10.2.4 `gui/tabs/tab_regional_maps.py` (Regional Maps Tab (Mesoanalysis > Products))
- **Total Size**: 119 methods, **5,064 LOC**
- **Methods Read/Borrowed in Tests**: 58 methods
  - Test dependencies:
    - `_ana_aim` (25 LOC) accessed in: `gui/test_codmodels_host.py`, `rota/test_ana_rota.py`
    - `_ana_build` (51 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`, `gui/test_user_products_gui.py`
    - `_ana_candidates` (35 LOC) accessed in: `rota/test_ana_rota.py`
    - `_ana_command` (69 LOC) accessed in: `gui/test_meso_products_layout.py`, `rota/test_ana_rota.py`
    - `_ana_done` (70 LOC) accessed in: `core/test_app_exit.py`, `rota/test_ana_rota.py`
    - `_ana_is_polar` (7 LOC) accessed in: `gui/test_meso_products_layout.py`
    - `_ana_lookup` (10 LOC) accessed in: `rota/test_ana_rota.py`
    - `_ana_spec` (19 LOC) accessed in: `rota/test_ana_rota.py`
    - `_ana_state` (44 LOC) accessed in: `gui/test_codmodels_host.py`, `rota/test_ana_rota.py`
    - `_ana_tick` (55 LOC) accessed in: `rota/test_ana_rota.py`
    - `_analysis_row_groups` (19 LOC) accessed in: `gui/test_meso_products_layout.py`
    - `_conus_sector_items` (4 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fan_aim` (64 LOC) accessed in: `gui/test_codmodels_host.py`, `gui/test_fan_pause.py`, `gui/test_fan_switch.py`
    - `_fan_blend_twin` (57 LOC) accessed in: `engine/test_fan_idle_fill.py`
    - `_fan_build` (113 LOC) accessed in: `engine/test_fan_live_frames.py`, `engine/test_fan_rota.py`, `gui/test_codmodels_host.py`, `gui/test_meso_products_layout.py`
    - `_fan_complaint` (27 LOC) accessed in: `gui/test_fan_switch.py`, `rota/test_ana_rota.py`
    - `_fan_done` (154 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_codmodels_host.py`, `gui/test_fan_pause.py`, `gui/test_fan_switch.py`, `gui/test_meso_products_layout.py`
    - `_fan_index` (11 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fan_index_path` (6 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fan_keep_s` (23 LOC) accessed in: `engine/test_fan_idle_fill.py`
    - `_fan_lookup` (36 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fan_next_piece` (62 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fan_read` (67 LOC) accessed in: `engine/test_fan_live_frames.py`, `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`, `gui/test_windows_shapes.py`
    - `_fan_refresh_s` (6 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fan_register` (140 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fan_register_live` (26 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fan_say_failed` (30 LOC) accessed in: `gui/test_fan_switch.py`
    - `_fan_tick` (119 LOC) accessed in: `engine/test_fan_idle_fill.py`, `engine/test_fan_rota.py`, `gui/test_codmodels_host.py`, `gui/test_fan_pause.py`, `gui/test_fan_switch.py`, `gui/test_meso_products_layout.py`
    - `_fan_watchdog` (24 LOC) accessed in: `gui/test_codmodels_host.py`
    - `_fcst_anim_spec` (136 LOC) accessed in: `engine/test_fan_idle_fill.py`, `engine/test_fan_rota.py`, `gui/test_codmodels_host.py`, `gui/test_meso_products_layout.py`, `gui/test_product_bar.py`, `gui/test_user_products_gui.py`
    - `_fcst_blend_argv` (37 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `_fcst_blend_base` (25 LOC) accessed in: `engine/test_fan_rota.py`
    - `_fcst_blend_reach` (26 LOC) accessed in: `engine/test_fan_rota.py`
    - `_fcst_effective_max` (33 LOC) accessed in: `gui/test_codmodels_host.py`, `gui/test_meso_products_layout.py`
    - `_fcst_is_polar` (8 LOC) accessed in: `gui/test_codmodels_host.py`
    - `_fcst_models_for` (32 LOC) accessed in: `engine/test_fan_rota.py`
    - `_fcst_native_step` (11 LOC) accessed in: `gui/test_codmodels_host.py`
    - `_fcst_region_args` (66 LOC) accessed in: `engine/test_fan_rota.py`
    - `_fcst_script_cmd` (17 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_user_products_gui.py`
    - `_fcst_swap_catalog` (16 LOC) accessed in: `gui/test_user_products_gui.py`
    - `_fcst_world_sector` (17 LOC) accessed in: `engine/test_fan_rota.py`
    - `_follow_fcst_step` (19 LOC) accessed in: `gui/test_codmodels_host.py`
    - `_mapwin_in_products` (42 LOC) accessed in: `gui/test_meso_products_layout.py`
    - `_maybe_boxology` (9 LOC) accessed in: `gui/test_meso_products_layout.py`
    - `_pick_model_mode` (11 LOC) accessed in: `gui/test_meso_products_layout.py`
    - `_refresh_fcst_caps` (25 LOC) accessed in: `gui/test_codmodels_host.py`
    - `_reset_fcst_runs` (15 LOC) accessed in: `gui/test_codmodels_host.py`
    - `_save_fan_prebuild_pref` (48 LOC) accessed in: `gui/test_fan_switch.py`
    - `_still_of_fan` (24 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_codmodels_host.py`
    - `on_conus_find_result` (7 LOC) accessed in: `gui/test_app_shell.py`
    - `on_conus_save_result` (21 LOC) accessed in: `gui/test_app_shell.py`
    - `on_refresh_runs` (143 LOC) accessed in: `gui/test_codmodels_host.py`
    - `on_run_conus` (56 LOC) accessed in: `gui/test_meso_products_layout.py`, `gui/test_recent_products.py`
    - `on_run_eu` (13 LOC) accessed in: `rota/test_ana_rota.py`
    - `on_run_fcst` (42 LOC) accessed in: `engine/test_fan_rota.py`, `gui/test_meso_products_layout.py`
    - `on_run_global` (21 LOC) accessed in: `gui/test_meso_products_layout.py`
    - `run_fan_loop` (70 LOC) accessed in: `engine/test_fan_rota.py`
    - `setup_regional_maps_tab` (1232 LOC) accessed in: `gui/test_product_bar.py`
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_ana_aim` | 25 | 23291 | `test_codmodels_host.py`, `test_ana_rota.py` |
  | `_ana_build` | 51 | 23373 | `test_fan_rota.py`, `test_meso_products_layout.py`, `test_user_products_gui.py` |
  | `_ana_candidates` | 35 | 23154 | `test_ana_rota.py` |
  | `_ana_command` | 69 | 23048 | `test_meso_products_layout.py`, `test_ana_rota.py` |
  | `_ana_done` | 70 | 23474 | `test_app_exit.py`, `test_ana_rota.py` |
  | `_ana_is_polar` | 7 | 33233 | `test_meso_products_layout.py` |
  | `_ana_lookup` | 10 | 23190 | `test_ana_rota.py` |
  | `_ana_polar_cmd` | 8 | 33217 | — |
  | `_ana_polar_groups` | 5 | 33227 | — |
  | `_ana_read` | 10 | 23425 | — |
  | `_ana_row` | 15 | 23118 | — |
  | `_ana_say_failed` | 37 | 23436 | — |
  | `_ana_spec` | 19 | 23134 | `test_ana_rota.py` |
  | `_ana_state` | 44 | 23201 | `test_codmodels_host.py`, `test_ana_rota.py` |
  | `_ana_tick` | 55 | 23317 | `test_ana_rota.py` |
  | `_ana_unaim` | 16 | 23246 | — |
  | `_analysis_row_groups` | 19 | 33565 | `test_meso_products_layout.py` |
  | `_arm_analysis_row` | 103 | 24841 | — |
  | `_build_model_browser` | 204 | 25862 | — |
  | `_build_region_picker_panel` | 89 | 26147 | — |
  | `_conus_sector_items` | 4 | 32332 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_conus_sector_label` | 16 | 24762 | — |
  | `_fan_aim` | 64 | 22305 | `test_codmodels_host.py`, `test_fan_pause.py`, `test_fan_switch.py` |
  | `_fan_blend_twin` | 57 | 33849 | `test_fan_idle_fill.py` |
  | `_fan_build` | 113 | 22576 | `test_fan_live_frames.py`, `test_fan_rota.py`, `test_codmodels_host.py`, `test_meso_products_layout.py` |
  | `_fan_complaint` | 27 | 22786 | `test_fan_switch.py`, `test_ana_rota.py` |
  | `_fan_current` | 30 | 21989 | — |
  | `_fan_done` | 154 | 22870 | `test_fan_rota.py`, `test_codmodels_host.py`, `test_fan_pause.py`, `test_fan_switch.py`, `test_meso_products_layout.py` |
  | `_fan_generate` | 45 | 33907 | — |
  | `_fan_index` | 11 | 21952 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_fan_index_path` | 6 | 21945 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_fan_keep_s` | 23 | 22188 | `test_fan_idle_fill.py` |
  | `_fan_lookup` | 36 | 22212 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_fan_next_piece` | 62 | 22513 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_fan_on_run` | 22 | 21965 | — |
  | `_fan_read` | 67 | 22690 | `test_fan_live_frames.py`, `test_fan_rota.py`, `test_meso_products_layout.py`, `test_windows_shapes.py` |
  | `_fan_refresh_s` | 6 | 22181 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_fan_register` | 140 | 22040 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_fan_register_live` | 26 | 22758 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_fan_say_failed` | 30 | 22814 | `test_fan_switch.py` |
  | `_fan_serve` | 51 | 22253 | — |
  | `_fan_skips` | 18 | 22021 | — |
  | `_fan_tick` | 119 | 22393 | `test_fan_idle_fill.py`, `test_fan_rota.py`, `test_codmodels_host.py`, `test_fan_pause.py`, `test_fan_switch.py`, `test_meso_products_layout.py` |
  | `_fan_unaim` | 27 | 23263 | — |
  | `_fan_watchdog` | 24 | 22845 | `test_codmodels_host.py` |
  | `_fcst_anim_spec` | 136 | 33712 | `test_fan_idle_fill.py`, `test_fan_rota.py`, `test_codmodels_host.py`, `test_meso_products_layout.py`, `test_product_bar.py`, `test_user_products_gui.py` |
  | `_fcst_blend_argv` | 37 | 33134 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `_fcst_blend_base` | 25 | 33108 | `test_fan_rota.py` |
  | `_fcst_blend_note` | 27 | 33018 | — |
  | `_fcst_blend_reach` | 26 | 33060 | `test_fan_rota.py` |
  | `_fcst_blend_region` | 13 | 33046 | — |
  | `_fcst_effective_max` | 33 | 34173 | `test_codmodels_host.py`, `test_meso_products_layout.py` |
  | `_fcst_is_polar` | 8 | 33258 | `test_codmodels_host.py` |
  | `_fcst_model_for` | 10 | 33007 | — |
  | `_fcst_models_for` | 32 | 32956 | `test_fan_rota.py` |
  | `_fcst_native_step` | 11 | 34283 | `test_codmodels_host.py` |
  | `_fcst_region_args` | 66 | 33645 | `test_fan_rota.py` |
  | `_fcst_run_is_synoptic` | 10 | 33097 | — |
  | `_fcst_script_cmd` | 17 | 33267 | `test_fan_rota.py`, `test_user_products_gui.py` |
  | `_fcst_subcommand_now` | 9 | 33087 | — |
  | `_fcst_swap_catalog` | 16 | 33628 | `test_user_products_gui.py` |
  | `_fcst_world_sector` | 17 | 32989 | `test_fan_rota.py` |
  | `_follow_fcst_step` | 19 | 34295 | `test_codmodels_host.py` |
  | `_mapwin_in_products` | 42 | 24792 | `test_meso_products_layout.py` |
  | `_maybe_boxology` | 9 | 32357 | `test_meso_products_layout.py` |
  | `_maybe_calibrated` | 6 | 32455 | — |
  | `_maybe_itcz` | 7 | 32337 | — |
  | `_maybe_metar_plots` | 9 | 32367 | — |
  | `_maybe_roads` | 11 | 32345 | — |
  | `_mb_mode_shown` | 15 | 26104 | — |
  | `_meso_grid_columns` | 44 | 25817 | — |
  | `_meso_product_label` | 12 | 24779 | — |
  | `_name_region_map_toggle` | 9 | 26082 | — |
  | `_on_conus_sector_change` | 6 | 33609 | — |
  | `_on_fcst_mode` | 12 | 33445 | — |
  | `_on_fcst_model_change` | 18 | 34315 | — |
  | `_on_fcst_region_change` | 35 | 33529 | — |
  | `_on_fcst_sector_change` | 11 | 33616 | — |
  | `_pick_model_mode` | 11 | 26092 | `test_meso_products_layout.py` |
  | `_pin_cycle` | 15 | 20079 | — |
  | `_read_fhr` | 16 | 32781 | — |
  | `_refresh_fcst_caps` | 25 | 34207 | `test_codmodels_host.py` |
  | `_reset_fcst_runs` | 15 | 33285 | `test_codmodels_host.py` |
  | `_run_polar_disc` | 16 | 33241 | — |
  | `_run_us_sector` | 19 | 32544 | — |
  | `_save_fan_prebuild_pref` | 48 | 36523 | `test_fan_switch.py` |
  | `_severe_calibration_state` | 25 | 32391 | — |
  | `_still_of_fan` | 24 | 20053 | `test_fan_rota.py`, `test_codmodels_host.py` |
  | `_swap_row_catalog` | 23 | 33585 | — |
  | `_sync_fcst_model_rows` | 19 | 34233 | — |
  | `_sync_fcst_run_enabled` | 12 | 34253 | — |
  | `_sync_hatch_enabled` | 12 | 32377 | — |
  | `_sync_sev_calibrated_enabled` | 37 | 32417 | — |
  | `_toggle_product_rows` | 14 | 26067 | — |
  | `_update_fcst_hint` | 60 | 33468 | — |
  | `on_au_domain_map` | 11 | 42252 | — |
  | `on_conus_find_result` | 7 | 32621 | `test_app_shell.py` |
  | `on_conus_past_sector_map` | 10 | 42241 | — |
  | `on_conus_save_result` | 21 | 32629 | `test_app_shell.py` |
  | `on_conus_sector_map` | 10 | 42230 | — |
  | `on_fcst_domain_map` | 13 | 42282 | — |
  | `on_refresh_runs` | 143 | 33301 | `test_codmodels_host.py` |
  | `on_run_antarctica` | 8 | 32667 | — |
  | `on_run_antarctica_polar` | 21 | 44440 | — |
  | `on_run_arctic` | 8 | 32676 | — |
  | `on_run_arctic_polar` | 21 | 44462 | — |
  | `on_run_atl` | 12 | 32462 | — |
  | `on_run_au` | 15 | 32651 | — |
  | `on_run_conus` | 56 | 32487 | `test_meso_products_layout.py`, `test_recent_products.py` |
  | `on_run_conus_past` | 56 | 32564 | — |
  | `on_run_cpac` | 14 | 32737 | — |
  | `on_run_epac` | 14 | 32722 | — |
  | `on_run_eu` | 13 | 32752 | `test_ana_rota.py` |
  | `on_run_fcst` | 42 | 34024 | `test_fan_rota.py`, `test_meso_products_layout.py` |
  | `on_run_global` | 21 | 32685 | `test_meso_products_layout.py` |
  | `on_run_mideast` | 14 | 32766 | — |
  | `on_run_wpac` | 14 | 32707 | — |
  | `run_fan_loop` | 70 | 33953 | `test_fan_rota.py` |
  | `setup_regional_maps_tab` | 1232 | 26296 | `test_product_bar.py` |

#### 10.2.5 `gui/tabs/tab_satrad.py` (Satellite & Radar Tab)
- **Total Size**: 147 methods, **4,240 LOC**
- **Methods Read/Borrowed in Tests**: 50 methods
  - Test dependencies:
    - `_apply_fbmw_availability` (72 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_apply_mw_availability` (174 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_current_product_code` (13 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_current_region` (4 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_nexrad_check_prod` (11 LOC) accessed in: `engine/test_nexrad_rail.py`
    - `_nexrad_family` (12 LOC) accessed in: `engine/test_nexrad_panes.py`, `engine/test_nexrad_rail.py`
    - `_nexrad_fps_value` (5 LOC) accessed in: `engine/test_radar_nexrad.py`
    - `_nexrad_open_saved` (12 LOC) accessed in: `engine/test_nexrad_tools.py`
    - `_nexrad_panel_args` (23 LOC) accessed in: `engine/test_nexrad_overlay.py`, `engine/test_nexrad_panes.py`
    - `_nexrad_panel_refresh` (40 LOC) accessed in: `engine/test_nexrad_rail.py`, `gui/test_nexrad_catchup.py`
    - `_nexrad_panel_reload` (68 LOC) accessed in: `engine/test_nexrad_rail.py`, `gui/test_nexrad_catchup.py`, `gui/test_nexrad_zoom.py`
    - `_nexrad_panes_reload` (39 LOC) accessed in: `engine/test_nexrad_panes.py`
    - `_nexrad_placefiles_status` (8 LOC) accessed in: `gui/test_placefile_pane.py`
    - `_nexrad_probe_newest` (12 LOC) accessed in: `engine/test_nexrad_rail.py`
    - `_nexrad_product_codes` (3 LOC) accessed in: `engine/test_nexrad_panes.py`, `web/test_satrad_loop_panel.py`
    - `_nexrad_product_label` (20 LOC) accessed in: `engine/test_nexrad_rail.py`, `engine/test_nexrad_tools.py`, `gui/test_nexrad_catchup.py`
    - `_nexrad_save` (59 LOC) accessed in: `engine/test_nexrad_tools.py`, `engine/test_radar_nexrad.py`
    - `_nexrad_save_placefiles` (10 LOC) accessed in: `gui/test_placefile_pane.py`
    - `_nexrad_stop_proc` (12 LOC) accessed in: `engine/test_nexrad_rail.py`
    - `_nexrad_thr_for` (7 LOC) accessed in: `engine/test_nexrad_panes.py`
    - `_nexrad_tilt` (7 LOC) accessed in: `engine/test_nexrad_rail.py`
    - `_on_globe_sector_pick` (25 LOC) accessed in: `gui/test_satrad_globe.py`
    - `_on_nexrad_motion` (40 LOC) accessed in: `engine/test_nexrad_panes.py`
    - `_on_nexrad_pane_picked` (7 LOC) accessed in: `engine/test_nexrad_panes.py`
    - `_on_nexrad_panel_finished` (14 LOC) accessed in: `engine/test_nexrad_rail.py`, `gui/test_nexrad_zoom.py`
    - `_on_nexrad_panel_output` (36 LOC) accessed in: `engine/test_radar_nexrad.py`, `gui/test_nexrad_zoom.py`, `gui/test_windows_shapes.py`
    - `_on_nexrad_placefiles` (10 LOC) accessed in: `gui/test_placefile_pane.py`
    - `_on_nexrad_threshold` (22 LOC) accessed in: `engine/test_nexrad_panes.py`
    - `_on_radar_panel_pick` (38 LOC) accessed in: `engine/test_nexrad_rail.py`, `gui/test_satrad_globe.py`
    - `_on_sat_panel_pick` (15 LOC) accessed in: `gui/test_satrad_globe.py`, `gui/test_satrad_rail.py`
    - `_on_sat_storms_located` (7 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_open_nexrad_placefiles` (24 LOC) accessed in: `gui/test_placefile_pane.py`
    - `_pick_nexrad_l2` (4 LOC) accessed in: `engine/test_nexrad_panes.py`
    - `_pick_nexrad_panes` (22 LOC) accessed in: `engine/test_nexrad_panes.py`
    - `_pick_nexrad_product` (38 LOC) accessed in: `engine/test_nexrad_panes.py`, `engine/test_nexrad_rail.py`
    - `_pick_nexrad_tilt` (38 LOC) accessed in: `engine/test_nexrad_panes.py`, `engine/test_nexrad_rail.py`
    - `_radar_boot_stages` (28 LOC) accessed in: `engine/test_nexrad_rail.py`
    - `_satrad_warm_start` (54 LOC) accessed in: `gui/test_satrad_globe.py`
    - `_selected_sat_style` (10 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_selected_source` (12 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_selected_storm_arg` (5 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_set_radar_mode` (22 LOC) accessed in: `engine/test_nexrad_rail.py`
    - `_set_satrad_loop` (47 LOC) accessed in: `gui/test_satrad_rail.py`
    - `_set_satrad_view` (17 LOC) accessed in: `gui/test_satrad_globe.py`
    - `_sync_mw_platforms` (36 LOC) accessed in: `gui/test_satrad_rail.py`
    - `on_run_radar` (21 LOC) accessed in: `engine/test_nexrad_rail.py`, `gui/test_satrad_rail.py`
    - `on_run_sat` (3 LOC) accessed in: `gui/test_satrad_rail.py`
    - `on_run_sat_anim` (13 LOC) accessed in: `gui/test_satrad_rail.py`
    - `satrad_generate` (10 LOC) accessed in: `gui/test_satrad_rail.py`
    - `satrad_warm_running` (5 LOC) accessed in: `gui/test_satrad_globe.py`
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_aim_sat_storm` | 35 | 31873 | — |
  | `_aim_satrad_globe` | 12 | 28702 | — |
  | `_apply_fbmw_availability` | 72 | 31266 | `test_satrad_rail.py` |
  | `_apply_mw_availability` | 174 | 31339 | `test_satrad_rail.py` |
  | `_build_loop_dials` | 111 | 29432 | — |
  | `_build_radar_card` | 452 | 29710 | — |
  | `_build_satellite_card` | 634 | 28770 | — |
  | `_bump_dead_mw_selection` | 34 | 31514 | — |
  | `_carried_sat_product` | 24 | 30956 | — |
  | `_check_mw_selection` | 45 | 31719 | — |
  | `_current_product_code` | 13 | 30916 | `test_satrad_rail.py` |
  | `_current_region` | 4 | 30911 | `test_satrad_rail.py` |
  | `_generate_anim_label` | 10 | 27860 | — |
  | `_mw_age_class` | 5 | 31631 | — |
  | `_mw_age_min` | 15 | 31671 | — |
  | `_mw_age_str` | 8 | 31710 | — |
  | `_mw_class_age` | 12 | 31618 | — |
  | `_mw_dot` | 21 | 31687 | — |
  | `_mw_quiet_classes` | 26 | 31643 | — |
  | `_mw_row_class` | 5 | 31637 | — |
  | `_mw_sensor_class` | 5 | 31611 | — |
  | `_mw_tick` | 17 | 31097 | — |
  | `_nexrad_active_pane` | 5 | 30356 | — |
  | `_nexrad_apply_floors` | 9 | 30530 | — |
  | `_nexrad_arm_xsect` | 62 | 45112 | — |
  | `_nexrad_aspect` | 3 | 30553 | — |
  | `_nexrad_boot_detail` | 10 | 28462 | — |
  | `_nexrad_boot_warm` | 5 | 28502 | — |
  | `_nexrad_catch_up` | 22 | 45080 | — |
  | `_nexrad_check_prod` | 11 | 30238 | `test_nexrad_rail.py` |
  | `_nexrad_family` | 12 | 30413 | `test_nexrad_panes.py`, `test_nexrad_rail.py` |
  | `_nexrad_fps_value` | 5 | 45449 | `test_radar_nexrad.py` |
  | `_nexrad_load_site` | 4 | 45107 | — |
  | `_nexrad_open_saved` | 12 | 45307 | `test_nexrad_tools.py` |
  | `_nexrad_pane_count` | 3 | 30343 | — |
  | `_nexrad_pane_h` | 3 | 30557 | — |
  | `_nexrad_pane_hint_text` | 8 | 30372 | — |
  | `_nexrad_pane_prods` | 8 | 30347 | — |
  | `_nexrad_panel_args` | 23 | 30561 | `test_nexrad_overlay.py`, `test_nexrad_panes.py` |
  | `_nexrad_panel_landed` | 9 | 28508 | — |
  | `_nexrad_panel_refresh` | 40 | 45026 | `test_nexrad_rail.py`, `test_nexrad_catchup.py` |
  | `_nexrad_panel_reload` | 68 | 44957 | `test_nexrad_rail.py`, `test_nexrad_catchup.py`, `test_nexrad_zoom.py` |
  | `_nexrad_panes_reload` | 39 | 30679 | `test_nexrad_panes.py` |
  | `_nexrad_placefiles_status` | 8 | 30670 | `test_placefile_pane.py` |
  | `_nexrad_probe_newest` | 12 | 45067 | `test_nexrad_rail.py` |
  | `_nexrad_product_codes` | 3 | 29698 | `test_nexrad_panes.py`, `test_satrad_loop_panel.py` |
  | `_nexrad_product_label` | 20 | 45320 | `test_nexrad_rail.py`, `test_nexrad_tools.py`, `test_nexrad_catchup.py` |
  | `_nexrad_save` | 59 | 45247 | `test_nexrad_tools.py`, `test_radar_nexrad.py` |
  | `_nexrad_save_pane_prods` | 6 | 30362 | — |
  | `_nexrad_save_placefiles` | 10 | 30659 | `test_placefile_pane.py` |
  | `_nexrad_site_now` | 2 | 45104 | — |
  | `_nexrad_spawn` | 10 | 45341 | — |
  | `_nexrad_stop_proc` | 12 | 45460 | `test_nexrad_rail.py` |
  | `_nexrad_storms_reload` | 40 | 45368 | — |
  | `_nexrad_storms_stop` | 12 | 45409 | — |
  | `_nexrad_thr_box_sync` | 42 | 30443 | — |
  | `_nexrad_thr_for` | 7 | 30435 | `test_nexrad_panes.py` |
  | `_nexrad_thr_slider_follow` | 10 | 30486 | — |
  | `_nexrad_thr_vals` | 8 | 30426 | — |
  | `_nexrad_tilt` | 7 | 30250 | `test_nexrad_rail.py` |
  | `_nexrad_tip_key` | 6 | 29703 | — |
  | `_nexrad_tool` | 71 | 45175 | — |
  | `_on_basin_change` | 7 | 31949 | — |
  | `_on_globe_sector_pick` | 25 | 28676 | `test_satrad_globe.py` |
  | `_on_map_popout` | 20 | 27964 | — |
  | `_on_nexrad_fps` | 4 | 45455 | — |
  | `_on_nexrad_glm` | 5 | 30585 | — |
  | `_on_nexrad_motion` | 40 | 30263 | `test_nexrad_panes.py` |
  | `_on_nexrad_pane_picked` | 7 | 30404 | `test_nexrad_panes.py` |
  | `_on_nexrad_panel_finished` | 14 | 45510 | `test_nexrad_rail.py`, `test_nexrad_zoom.py` |
  | `_on_nexrad_panel_output` | 36 | 45473 | `test_radar_nexrad.py`, `test_nexrad_zoom.py`, `test_windows_shapes.py` |
  | `_on_nexrad_placefiles` | 10 | 30648 | `test_placefile_pane.py` |
  | `_on_nexrad_shape` | 12 | 30540 | — |
  | `_on_nexrad_storms` | 14 | 45353 | — |
  | `_on_nexrad_storms_finished` | 2 | 45446 | — |
  | `_on_nexrad_storms_output` | 23 | 45422 | — |
  | `_on_nexrad_thr_slider` | 9 | 30497 | — |
  | `_on_nexrad_threshold` | 22 | 30507 | `test_nexrad_panes.py` |
  | `_on_radar_continent_changed` | 2 | 30888 | — |
  | `_on_radar_panel_pick` | 38 | 28731 | `test_nexrad_rail.py`, `test_satrad_globe.py` |
  | `_on_radar_region_changed` | 15 | 30891 | — |
  | `_on_sat_change` | 13 | 30930 | — |
  | `_on_sat_panel_pick` | 15 | 28715 | `test_satrad_globe.py`, `test_satrad_rail.py` |
  | `_on_sat_storm_text` | 5 | 31849 | — |
  | `_on_sat_storms_located` | 7 | 31855 | `test_satrad_rail.py` |
  | `_on_sector_change` | 5 | 30944 | — |
  | `_open_nexrad_3d` | 31 | 30616 | — |
  | `_open_nexrad_placefiles` | 24 | 30591 | `test_placefile_pane.py` |
  | `_pick_nexrad_count` | 12 | 30225 | — |
  | `_pick_nexrad_l2` | 4 | 30258 | `test_nexrad_panes.py` |
  | `_pick_nexrad_panes` | 22 | 30381 | `test_nexrad_panes.py` |
  | `_pick_nexrad_product` | 38 | 30186 | `test_nexrad_panes.py`, `test_nexrad_rail.py` |
  | `_pick_nexrad_tilt` | 38 | 30304 | `test_nexrad_panes.py`, `test_nexrad_rail.py` |
  | `_populate_radar_regions` | 20 | 30799 | — |
  | `_push_loop_to_maps` | 11 | 29558 | — |
  | `_radar_boot_detail` | 7 | 28454 | — |
  | `_radar_boot_stages` | 28 | 28473 | `test_nexrad_rail.py` |
  | `_radar_is_world` | 7 | 30824 | — |
  | `_radar_region_key` | 3 | 30820 | — |
  | `_refresh_fbmw_availability` | 46 | 31219 | — |
  | `_refresh_mw_availability` | 97 | 31115 | — |
  | `_refresh_storm_label` | 7 | 31841 | — |
  | `_restore_map_popouts` | 30 | 27916 | — |
  | `_run_radar` | 20 | 44936 | — |
  | `_run_radar_world` | 16 | 45525 | — |
  | `_run_sat_product` | 90 | 34352 | — |
  | `_sat_boot_detail` | 9 | 28444 | — |
  | `_sat_info` | 3 | 30907 | — |
  | `_satrad_first_lon` | 17 | 39278 | — |
  | `_satrad_warm_done` | 10 | 39416 | — |
  | `_satrad_warm_said` | 43 | 39354 | — |
  | `_satrad_warm_start` | 54 | 39296 | `test_satrad_globe.py` |
  | `_save_map_popouts` | 16 | 27947 | — |
  | `_selected_basin` | 2 | 31933 | — |
  | `_selected_mw_platform` | 4 | 31586 | — |
  | `_selected_mw_row` | 18 | 31591 | — |
  | `_selected_sat_style` | 10 | 31814 | `test_satrad_rail.py` |
  | `_selected_source` | 12 | 31936 | `test_satrad_rail.py` |
  | `_selected_storm_arg` | 5 | 31957 | `test_satrad_rail.py` |
  | `_set_radar_mode` | 22 | 30163 | `test_nexrad_rail.py` |
  | `_set_radar_region` | 15 | 30832 | — |
  | `_set_satrad_loop` | 47 | 29570 | `test_satrad_rail.py` |
  | `_set_satrad_view` | 17 | 39528 | `test_satrad_globe.py` |
  | `_storm_combo_label` | 8 | 31864 | — |
  | `_sync_floater_basins` | 23 | 31909 | — |
  | `_sync_glm_enabled` | 16 | 31765 | — |
  | `_sync_loop_dials` | 13 | 29544 | — |
  | `_sync_mw_platforms` | 36 | 31549 | `test_satrad_rail.py` |
  | `_sync_radar_panel` | 13 | 28541 | — |
  | `_sync_sat_panel` | 21 | 28519 | — |
  | `_sync_storm_picker_visibility` | 15 | 31825 | — |
  | `_wire_map_generate` | 23 | 27871 | — |
  | `on_next_passes` | 31 | 31782 | — |
  | `on_run_radar` | 21 | 44914 | `test_nexrad_rail.py`, `test_satrad_rail.py` |
  | `on_run_sat` | 3 | 34334 | `test_satrad_rail.py` |
  | `on_run_sat_anim` | 13 | 34338 | `test_satrad_rail.py` |
  | `refresh_storms` | 37 | 31963 | — |
  | `satrad_base_ready` | 5 | 39398 | — |
  | `satrad_generate` | 10 | 27895 | `test_satrad_rail.py` |
  | `satrad_generate_anim` | 7 | 27906 | — |
  | `satrad_warm_detail` | 4 | 39404 | — |
  | `satrad_warm_progress` | 6 | 39409 | — |
  | `satrad_warm_resume` | 8 | 39455 | — |
  | `satrad_warm_running` | 5 | 39427 | `test_satrad_globe.py` |
  | `satrad_warm_yield` | 21 | 39433 | — |
  | `setup_sat_radar_tab` | 190 | 27639 | — |
  | `update_sat_products` | 66 | 30981 | — |

#### 10.2.6 `gui/tabs/tab_specialty.py` (Specialty Plots Tab)
- **Total Size**: 158 methods, **5,885 LOC**
- **Methods Read/Borrowed in Tests**: 56 methods
  - Test dependencies:
    - `_aim_time_series` (50 LOC) accessed in: `gui/test_specialty_merge.py`
    - `_airsig_window` (8 LOC) accessed in: `feeds/test_airsig_live.py`
    - `_apply_active_storm` (31 LOC) accessed in: `gui/test_specialty_rail.py`, `tropical/test_trop_auto.py`, `web/test_storm_globe_gui.py`
    - `_apply_specialty_mode` (72 LOC) accessed in: `web/test_storm_globe_gui.py`
    - `_enable_tropical_globe` (34 LOC) accessed in: `gui/test_globe_in_tab.py`, `gui/test_sky_in_tab.py`
    - `_layout_web_tabs` (67 LOC) accessed in: `gui/test_globe_in_tab.py`
    - `_metar_covered` (14 LOC) accessed in: `gui/test_station_models.py`
    - `_metar_refresh` (46 LOC) accessed in: `gui/test_station_models.py`
    - `_metar_wanted_ids` (19 LOC) accessed in: `gui/test_station_models.py`
    - `_normalize_storm_id` (23 LOC) accessed in: `tropical/test_trop_auto.py`, `tropical/test_tropmodels_host.py`
    - `_on_globe_point` (23 LOC) accessed in: `gui/test_globe_in_tab.py`
    - `_on_specialty_action` (139 LOC) accessed in: `feeds/test_airsig_live.py`, `feeds/test_state_and_sites.py`
    - `_on_specialty_detail` (28 LOC) accessed in: `feeds/test_airsig_live.py`, `feeds/test_state_and_sites.py`
    - `_on_specialty_picked` (16 LOC) accessed in: `web/test_storm_globe_gui.py`
    - `_on_specialty_view` (6 LOC) accessed in: `gui/test_station_models.py`
    - `_refresh_storm_products_btn` (23 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_rehome_specialty_map` (73 LOC) accessed in: `gui/test_sky_in_tab.py`, `gui/test_specialty_rail.py`
    - `_run_active_row` (7 LOC) accessed in: `gui/test_sky_in_tab.py`
    - `_set_active_run_row` (16 LOC) accessed in: `gui/test_sky_in_tab.py`, `gui/test_specialty_rail.py`
    - `_set_hydro_view` (16 LOC) accessed in: `gui/test_specialty_rail.py`
    - `_space_sky_host` (45 LOC) accessed in: `gui/test_sky_in_tab.py`
    - `_specialty_airsig_hazards` (67 LOC) accessed in: `feeds/test_airsig_live.py`
    - `_specialty_airsig_legend` (13 LOC) accessed in: `feeds/test_airsig_live.py`
    - `_specialty_fir_lines` (11 LOC) accessed in: `feeds/test_airsig_live.py`
    - `_specialty_goto` (9 LOC) accessed in: `gui/test_sky_in_tab.py`, `web/test_storm_globe_gui.py`
    - `_specialty_skewt_dots` (54 LOC) accessed in: `feeds/test_state_and_sites.py`
    - `_specialty_station_obs` (18 LOC) accessed in: `gui/test_station_models.py`
    - `_specialty_storm_dots` (49 LOC) accessed in: `feeds/test_airsig_live.py`, `web/test_storm_globe_gui.py`
    - `_specialty_storms_refresh` (34 LOC) accessed in: `feeds/test_airsig_live.py`, `web/test_storm_globe.py`
    - `_start_globe_page` (8 LOC) accessed in: `gui/test_globe_in_tab.py`
    - `_storm_globe_auto_tick` (17 LOC) accessed in: `gui/test_globe_in_tab.py`
    - `_storm_globe_boot_detail` (14 LOC) accessed in: `gui/test_globe_in_tab.py`
    - `_storm_product_kind` (35 LOC) accessed in: `web/test_storm_globe_gui.py`
    - `_storm_text_request` (53 LOC) accessed in: `feeds/test_airsig_live.py`
    - `_sun_map_utc` (24 LOC) accessed in: `gui/test_sky_in_tab.py`
    - `_trop_auto_credit_command` (31 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_trop_auto_done` (51 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_trop_auto_fetch_storms` (42 LOC) accessed in: `core/test_app_exit.py`, `tropical/test_trop_auto.py`
    - `_trop_auto_ledger` (7 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_trop_auto_log` (15 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_trop_auto_plan` (9 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_trop_auto_start` (9 LOC) accessed in: `core/test_app_exit.py`, `tropical/test_trop_auto.py`
    - `_trop_auto_storms_ready` (63 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_trop_auto_tick` (79 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_trop_auto_toggled` (22 LOC) accessed in: `tropical/test_trop_auto.py`
    - `_tropical_globe` (25 LOC) accessed in: `gui/test_globe_in_tab.py`
    - `on_hydro_gauge_map` (15 LOC) accessed in: `gui/test_specialty_rail.py`
    - `on_open_storm_products` (17 LOC) accessed in: `web/test_storm_globe_gui.py`
    - `on_run_astro` (41 LOC) accessed in: `engine/test_astro_interactive.py`, `gui/test_sky_in_tab.py`
    - `on_run_live_sky` (29 LOC) accessed in: `web/test_live_sky.py`
    - `on_run_space_dash` (3 LOC) accessed in: `gui/test_sky_in_tab.py`
    - `on_run_space_globe` (3 LOC) accessed in: `gui/test_sky_in_tab.py`
    - `on_run_space_sky` (3 LOC) accessed in: `gui/test_sky_in_tab.py`
    - `on_run_sun_map` (21 LOC) accessed in: `gui/test_sky_in_tab.py`
    - `on_storm_globe` (22 LOC) accessed in: `gui/test_globe_in_tab.py`, `web/test_storm_globe_gui.py`
    - `storm_products` (55 LOC) accessed in: `web/test_storm_globe_gui.py`
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_ago` | 9 | 43055 | — |
  | `_aim_time_series` | 50 | 38045 | `test_specialty_merge.py` |
  | `_airsig_refresh` | 30 | 38300 | — |
  | `_airsig_window` | 8 | 38445 | `test_airsig_live.py` |
  | `_apply_active_storm` | 31 | 43083 | `test_specialty_rail.py`, `test_trop_auto.py`, `test_storm_globe_gui.py` |
  | `_apply_hydro_view` | 18 | 39787 | — |
  | `_apply_specialty_mode` | 72 | 37795 | `test_storm_globe_gui.py` |
  | `_arm_named_run_row` | 10 | 39748 | — |
  | `_ask_run_anyway` | 11 | 21207 | — |
  | `_bathy_is_route` | 10 | 43804 | — |
  | `_bathy_pane_widget` | 19 | 39806 | — |
  | `_build_run_bar` | 22 | 40058 | — |
  | `_build_specialty_picker_panel` | 90 | 37704 | — |
  | `_build_specialty_rail` | 115 | 40155 | — |
  | `_damage_globe_host` | 51 | 44269 | — |
  | `_damage_globe_kw` | 22 | 44246 | — |
  | `_damage_sync_globe` | 18 | 44227 | — |
  | `_damage_window` | 17 | 44190 | — |
  | `_date_btn` | 27 | 43202 | — |
  | `_enable_tropical_globe` | 34 | 39242 | `test_globe_in_tab.py`, `test_sky_in_tab.py` |
  | `_fill_recon_missions` | 32 | 43432 | — |
  | `_give_row_a_generate` | 42 | 39912 | — |
  | `_goto_polar_tab` | 10 | 42264 | — |
  | `_hydro_map` | 26 | 39676 | — |
  | `_hydro_map_host` | 23 | 39703 | — |
  | `_hydro_map_hosted` | 4 | 39671 | — |
  | `_layout_web_tabs` | 67 | 28327 | `test_globe_in_tab.py` |
  | `_meso_run` | 48 | 43626 | — |
  | `_metar_covered` | 14 | 38183 | `test_station_models.py` |
  | `_metar_refresh` | 46 | 38136 | `test_station_models.py` |
  | `_metar_station_codes` | 19 | 38025 | — |
  | `_metar_wanted_ids` | 19 | 38116 | `test_station_models.py` |
  | `_normalize_storm_id` | 23 | 42549 | `test_trop_auto.py`, `test_tropmodels_host.py` |
  | `_on_bathy_map_action` | 29 | 43902 | — |
  | `_on_globe_point` | 23 | 38987 | `test_globe_in_tab.py` |
  | `_on_hydro_panel_pick` | 20 | 39727 | — |
  | `_on_specialty_action` | 139 | 39066 | `test_airsig_live.py`, `test_state_and_sites.py` |
  | `_on_specialty_detail` | 28 | 38348 | `test_airsig_live.py`, `test_state_and_sites.py` |
  | `_on_specialty_picked` | 16 | 38331 | `test_storm_globe_gui.py` |
  | `_on_specialty_point` | 9 | 39011 | — |
  | `_on_specialty_view` | 6 | 38198 | `test_station_models.py` |
  | `_preflight_then_spaghetti` | 74 | 21132 | — |
  | `_refresh_storm_products_btn` | 23 | 43030 | `test_trop_auto.py` |
  | `_register_run_row` | 26 | 39885 | — |
  | `_rehome_run_row` | 32 | 39955 | — |
  | `_rehome_specialty_map` | 73 | 40081 | `test_sky_in_tab.py`, `test_specialty_rail.py` |
  | `_run_active_row` | 7 | 40050 | `test_sky_in_tab.py` |
  | `_run_basin_env` | 22 | 43747 | — |
  | `_run_recon_query` | 62 | 43352 | — |
  | `_set_active_run_row` | 16 | 40006 | `test_sky_in_tab.py`, `test_specialty_rail.py` |
  | `_set_hydro_view` | 16 | 39770 | `test_specialty_rail.py` |
  | `_show_report` | 22 | 43329 | — |
  | `_show_site_obs` | 67 | 38377 | — |
  | `_skewt_station_code` | 8 | 42417 | — |
  | `_space_sky_host` | 45 | 39618 | `test_sky_in_tab.py` |
  | `_space_view` | 32 | 39826 | — |
  | `_specialty_airsig_hazards` | 67 | 38206 | `test_airsig_live.py` |
  | `_specialty_airsig_legend` | 13 | 38274 | `test_airsig_live.py` |
  | `_specialty_fir_lines` | 11 | 38288 | `test_airsig_live.py` |
  | `_specialty_goto` | 9 | 39047 | `test_sky_in_tab.py`, `test_storm_globe_gui.py` |
  | `_specialty_set_wide` | 37 | 40279 | — |
  | `_specialty_show_map` | 10 | 39759 | — |
  | `_specialty_skewt_dots` | 54 | 37969 | `test_state_and_sites.py` |
  | `_specialty_station_obs` | 18 | 38097 | `test_station_models.py` |
  | `_specialty_storm_dots` | 49 | 37869 | `test_airsig_live.py`, `test_storm_globe_gui.py` |
  | `_specialty_storms_refresh` | 34 | 37919 | `test_airsig_live.py`, `test_storm_globe.py` |
  | `_start_bathy_server` | 47 | 43815 | — |
  | `_start_globe_page` | 8 | 39233 | `test_globe_in_tab.py` |
  | `_storm_globe_auto_tick` | 17 | 28395 | `test_globe_in_tab.py` |
  | `_storm_globe_boot_detail` | 14 | 28413 | `test_globe_in_tab.py` |
  | `_storm_product_kind` | 35 | 42938 | `test_storm_globe_gui.py` |
  | `_storm_text_request` | 53 | 38933 | `test_airsig_live.py` |
  | `_sun_map_utc` | 24 | 44415 | `test_sky_in_tab.py` |
  | `_sync_run_bar` | 26 | 40023 | — |
  | `_tc_discussion_ready` | 9 | 42657 | — |
  | `_track_table_html` | 62 | 42804 | — |
  | `_track_table_ready` | 28 | 42774 | — |
  | `_trop_auto_book_killed` | 15 | 24136 | — |
  | `_trop_auto_credit` | 24 | 24209 | — |
  | `_trop_auto_credit_command` | 31 | 24177 | `test_trop_auto.py` |
  | `_trop_auto_done` | 51 | 24473 | `test_trop_auto.py` |
  | `_trop_auto_fetch_storms` | 42 | 24268 | `test_app_exit.py`, `test_trop_auto.py` |
  | `_trop_auto_ledger` | 7 | 24375 | `test_trop_auto.py` |
  | `_trop_auto_log` | 15 | 24161 | `test_trop_auto.py` |
  | `_trop_auto_output` | 23 | 24234 | — |
  | `_trop_auto_plan` | 9 | 24383 | `test_trop_auto.py` |
  | `_trop_auto_say` | 7 | 24152 | — |
  | `_trop_auto_start` | 9 | 24258 | `test_app_exit.py`, `test_trop_auto.py` |
  | `_trop_auto_storms_ready` | 63 | 24311 | `test_trop_auto.py` |
  | `_trop_auto_tick` | 79 | 24393 | `test_trop_auto.py` |
  | `_trop_auto_toggled` | 22 | 24113 | `test_trop_auto.py` |
  | `_tropical_globe` | 25 | 39206 | `test_globe_in_tab.py` |
  | `_tropical_globe_host` | 40 | 39577 | — |
  | `_update_cross_anim_info` | 16 | 42469 | — |
  | `_wire_date_entry` | 20 | 43153 | — |
  | `_wire_storm_sync` | 12 | 43140 | — |
  | `_wire_storm_validation` | 24 | 43115 | — |
  | `_wire_time_entry` | 27 | 43174 | — |
  | `on_check_recon` | 5 | 43415 | — |
  | `on_cross_route_map` | 12 | 42296 | — |
  | `on_hydro_gauge_map` | 15 | 44129 | `test_specialty_rail.py` |
  | `on_meso_find_cycles` | 49 | 43564 | — |
  | `on_meteogram_map` | 7 | 42309 | — |
  | `on_open_bathy_map` | 38 | 43863 | — |
  | `on_open_storm_products` | 17 | 43065 | `test_storm_globe_gui.py` |
  | `on_pick_active_storm` | 83 | 42667 | — |
  | `on_pick_tc_storm` | 42 | 43230 | — |
  | `on_planned_recon` | 5 | 43421 | — |
  | `on_recon_find_missions` | 60 | 43465 | — |
  | `on_run_7day_outlook` | 18 | 43675 | — |
  | `on_run_airsigmet` | 8 | 42539 | — |
  | `on_run_anomaly` | 14 | 44015 | — |
  | `on_run_astro` | 41 | 44321 | `test_astro_interactive.py`, `test_sky_in_tab.py` |
  | `on_run_atl_shear` | 15 | 43694 | — |
  | `on_run_bathy` | 35 | 43932 | — |
  | `on_run_cfs_maps` | 47 | 44030 | — |
  | `on_run_cfs_plume` | 22 | 44078 | — |
  | `on_run_climate` | 15 | 43999 | — |
  | `on_run_cross_section` | 52 | 42486 | — |
  | `on_run_damage` | 18 | 44208 | — |
  | `on_run_dryair` | 3 | 43735 | — |
  | `on_run_dust` | 3 | 43739 | — |
  | `on_run_fcst_meteogram` | 10 | 43977 | — |
  | `on_run_gefs_plume` | 10 | 43988 | — |
  | `on_run_gfswave` | 32 | 43770 | — |
  | `on_run_hydro` | 14 | 44101 | — |
  | `on_run_hydro_gauge` | 12 | 44116 | — |
  | `on_run_live_sky` | 29 | 44363 | `test_live_sky.py` |
  | `on_run_meso` | 4 | 43614 | — |
  | `on_run_meteogram` | 8 | 43968 | — |
  | `on_run_ocean_heat` | 3 | 43731 | — |
  | `on_run_radio_hf` | 9 | 42196 | — |
  | `on_run_recon` | 26 | 43526 | — |
  | `on_run_skewt` | 20 | 42426 | — |
  | `on_run_snow` | 28 | 44145 | — |
  | `on_run_space_dash` | 3 | 42188 | `test_sky_in_tab.py` |
  | `on_run_space_globe` | 3 | 42184 | `test_sky_in_tab.py` |
  | `on_run_space_sky` | 3 | 42192 | `test_sky_in_tab.py` |
  | `on_run_space_wx` | 16 | 42146 | — |
  | `on_run_space_wx_chart` | 10 | 42163 | — |
  | `on_run_sst_anomaly` | 4 | 43726 | — |
  | `on_run_sst_currents` | 15 | 43710 | — |
  | `on_run_steering` | 3 | 43743 | — |
  | `on_run_sun_map` | 21 | 44393 | `test_sky_in_tab.py` |
  | `on_run_tc_ace` | 36 | 42619 | — |
  | `on_run_tc_diag` | 17 | 42601 | — |
  | `on_run_tc_discussion` | 55 | 43273 | — |
  | `on_run_tropical` | 27 | 42573 | — |
  | `on_run_windrose` | 18 | 42450 | — |
  | `on_skewt_map_pick` | 23 | 42206 | — |
  | `on_storm_globe` | 22 | 42867 | `test_globe_in_tab.py`, `test_storm_globe_gui.py` |
  | `on_track_table` | 22 | 42751 | — |
  | `on_windrose_map` | 7 | 42317 | — |
  | `run_meso_loop` | 6 | 43619 | — |
  | `setup_specialty_plots_tab` | 1647 | 40498 | — |
  | `storm_products` | 55 | 42974 | `test_storm_globe_gui.py` |
  | `toggle_skewt_fields` | 18 | 42386 | — |
  | `validate_cross_section_loc` | 7 | 25081 | — |

#### 10.2.7 `gui/tabs/tab_utilities.py` (Utilities Tab)
- **Total Size**: 46 methods, **1,043 LOC**
- **Methods Read/Borrowed in Tests**: 2 methods
  - Test dependencies:
    - `on_run_metar` (10 LOC) accessed in: `gui/test_recent_products.py`
    - `on_run_taf` (6 LOC) accessed in: `gui/test_recent_products.py`
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_calc_guard` | 6 | 45688 | — |
  | `_convert_unit` | 2 | 45956 | — |
  | `_field_num` | 12 | 45579 | — |
  | `_mb` | 3 | 46008 | — |
  | `_on_convert_category` | 13 | 45942 | — |
  | `_pil_code` | 6 | 45572 | — |
  | `_safe_mgrs` | 7 | 45874 | — |
  | `_scan_tree_async` | 24 | 46012 | — |
  | `_tree_size` | 17 | 45989 | — |
  | `_watch_job` | 6 | 46182 | — |
  | `_wx_text_job` | 8 | 45562 | — |
  | `on_adeck_check` | 11 | 46217 | — |
  | `on_cache_prune` | 65 | 46046 | — |
  | `on_cache_scan` | 2 | 46037 | — |
  | `on_calc_coords` | 15 | 45857 | — |
  | `on_calc_dest` | 20 | 45836 | — |
  | `on_calc_nav` | 18 | 45817 | — |
  | `on_calc_time` | 54 | 45886 | — |
  | `on_calc_time_now` | 3 | 45882 | — |
  | `on_calc_weather` | 94 | 45695 | — |
  | `on_calc_wind` | 26 | 45790 | — |
  | `on_convert_swap` | 6 | 45959 | — |
  | `on_list_marine_offices` | 3 | 45669 | — |
  | `on_list_nws_offices` | 6 | 45625 | — |
  | `on_open_cache_folder` | 2 | 46043 | — |
  | `on_output_prune` | 66 | 46112 | — |
  | `on_output_scan` | 2 | 46040 | — |
  | `on_run_alerts` | 6 | 45542 | — |
  | `on_run_buoy` | 17 | 45632 | — |
  | `on_run_convert` | 19 | 45966 | — |
  | `on_run_datastatus` | 3 | 45680 | — |
  | `on_run_forecast` | 6 | 45549 | — |
  | `on_run_marine` | 5 | 45663 | — |
  | `on_run_metar` | 10 | 44884 | `test_recent_products.py` |
  | `on_run_mets` | 6 | 44902 | — |
  | `on_run_nws_text` | 13 | 45611 | — |
  | `on_run_pirep` | 15 | 45595 | — |
  | `on_run_raob` | 6 | 45673 | — |
  | `on_run_ship` | 12 | 45650 | — |
  | `on_run_taf` | 6 | 44895 | `test_recent_products.py` |
  | `on_run_utc` | 2 | 45556 | — |
  | `on_watch_add` | 18 | 46198 | — |
  | `on_watch_check` | 2 | 46195 | — |
  | `on_watch_list` | 2 | 46189 | — |
  | `on_watch_vars` | 2 | 46192 | — |
  | `setup_utilities_tab` | 396 | 44487 | — |

#### 10.2.8 `gui/tabs/tab_guides.py` (Guides Tab)
- **Total Size**: 6 methods, **326 LOC**
- **Methods Read/Borrowed in Tests**: 0 methods
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_export_weather_school` | 24 | 37509 | — |
  | `_open_doc` | 21 | 21031 | — |
  | `_open_skewt_guide` | 5 | 21059 | — |
  | `_open_weather_school` | 7 | 17713 | — |
  | `_show_guide` | 35 | 17637 | — |
  | `setup_guides_tab` | 234 | 35461 | — |

#### 10.2.9 `gui/tabs/tab_settings.py` (Settings Tab)
- **Total Size**: 61 methods, **1,837 LOC**
- **Methods Read/Borrowed in Tests**: 13 methods
  - Test dependencies:
    - `_live_job_count` (8 LOC) accessed in: `gui/test_restart_button.py`
    - `_note_rolled_back` (16 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_on_update_done` (28 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_on_update_link` (11 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_on_update_plan` (38 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_on_update_progress` (11 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_on_update_result` (8 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_refresh_app_update_state` (39 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_restart_app` (79 LOC) accessed in: `gui/test_restart_button.py`
    - `_scan_tree` (18 LOC) accessed in: `gui/test_codmodels_host.py`
    - `_set_update_link` (19 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_start_app_update` (32 LOC) accessed in: `core/test_appupdate_gui.py`
    - `_undo_app_update` (26 LOC) accessed in: `core/test_appupdate_gui.py`
- **Complete Method Inventory**:
  | Method Name | LOC | Line # | Test References |
  | :--- | ---: | ---: | :--- |
  | `_browse_output_dir` | 7 | 36645 | — |
  | `_check_updates_clicked` | 2 | 37029 | — |
  | `_clear_anthropic_key` | 10 | 37673 | — |
  | `_clear_pps` | 3 | 35433 | — |
  | `_clear_settings` | 12 | 35402 | — |
  | `_download_local_model` | 47 | 36409 | — |
  | `_export_diagnostics` | 32 | 37476 | — |
  | `_gpu_note` | 12 | 36593 | — |
  | `_has_anthropic_key` | 2 | 37594 | — |
  | `_live_job_count` | 8 | 37372 | `test_restart_button.py` |
  | `_local_model_choice_text` | 7 | 36457 | — |
  | `_move_tree` | 55 | 36851 | — |
  | `_nested` | 7 | 36741 | — |
  | `_note_rolled_back` | 16 | 37354 | `test_appupdate_gui.py` |
  | `_offer_app_update` | 38 | 37154 | — |
  | `_offer_cancel_update` | 13 | 37238 | — |
  | `_offer_installer` | 18 | 37042 | — |
  | `_offer_output_migration` | 53 | 36749 | — |
  | `_on_update_done` | 28 | 37252 | `test_appupdate_gui.py` |
  | `_on_update_link` | 11 | 37142 | `test_appupdate_gui.py` |
  | `_on_update_plan` | 38 | 37083 | `test_appupdate_gui.py` |
  | `_on_update_progress` | 11 | 37226 | `test_appupdate_gui.py` |
  | `_on_update_result` | 8 | 36991 | `test_appupdate_gui.py` |
  | `_open_batches_dialog` | 5 | 36929 | — |
  | `_plan_app_update` | 14 | 37061 | — |
  | `_refresh_app_update_state` | 39 | 37287 | `test_appupdate_gui.py` |
  | `_refresh_batches_status` | 18 | 36935 | — |
  | `_refresh_local_ai_status` | 72 | 36336 | — |
  | `_refresh_output_status` | 20 | 36907 | — |
  | `_refresh_prefetch_status` | 14 | 37534 | — |
  | `_refresh_scratch_status` | 28 | 20824 | — |
  | `_reset_output_dir` | 4 | 36700 | — |
  | `_restart_app` | 79 | 37381 | `test_restart_button.py` |
  | `_restore_local_model_combo` | 10 | 36471 | — |
  | `_save_ai_backend` | 20 | 36502 | — |
  | `_save_anthropic_key` | 25 | 37597 | — |
  | `_save_frost_pref` | 7 | 36615 | — |
  | `_save_gpu_pref` | 8 | 36606 | — |
  | `_save_local_model_name` | 19 | 36482 | — |
  | `_save_output_dir` | 46 | 36653 | — |
  | `_save_pps` | 17 | 35415 | — |
  | `_save_prefetch_pref` | 20 | 36572 | — |
  | `_save_preview_pref` | 16 | 36623 | — |
  | `_save_update_check_pref` | 11 | 36955 | — |
  | `_scan_tree` | 18 | 36721 | `test_codmodels_host.py` |
  | `_selected_local_model` | 5 | 36465 | — |
  | `_set_update_link` | 19 | 37122 | `test_appupdate_gui.py` |
  | `_show_update_result` | 28 | 37000 | — |
  | `_staged_update_version` | 5 | 37281 | — |
  | `_start_app_update` | 32 | 37193 | `test_appupdate_gui.py` |
  | `_start_output_migration` | 46 | 36803 | — |
  | `_start_prefetch_worker` | 44 | 37549 | — |
  | `_start_update_check` | 23 | 36967 | — |
  | `_toggle_anthropic_visibility` | 4 | 37696 | — |
  | `_toggle_secret_visibility` | 4 | 36312 | — |
  | `_undo_app_update` | 26 | 37327 | `test_appupdate_gui.py` |
  | `_update_anthropic_status` | 11 | 37684 | — |
  | `_update_eum_status` | 9 | 35451 | — |
  | `_update_pps_status` | 13 | 35437 | — |
  | `_update_size_note` | 5 | 37077 | — |
  | `setup_settings_tab` | 615 | 35696 | — |

---

### 10.3 Cross-Tab Shared Helpers (`gui/tabs/shared_tab_helpers.py`)

These **34 methods (786 LOC)** are called across multiple tabs and represent shared UI mechanisms. Moving them into `gui/tabs/shared_tab_helpers.py` avoids duplication and prevents circular dependencies between tabs.

| Shared Method | LOC | Line # | Accessed by Tabs | Tests Reading / Borrowing |
| :--- | ---: | ---: | :--- | :--- |
| `_apply_satrad_view` | 30 | 39546 | Shared UI / Cross-tab bridge | `test_satrad_globe.py` |
| `_collapsify_rail` | 63 | 40376 | Shared UI / Cross-tab bridge | — |
| `_enable_satrad_globe` | 26 | 39464 | Shared UI / Cross-tab bridge | — |
| `_ensure_visible` | 11 | 18554 | Shared UI / Cross-tab bridge | — |
| `_fit_specialty_rails` | 57 | 40440 | Shared UI / Cross-tab bridge | — |
| `_fit_to_rail` | 62 | 27576 | Shared UI / Cross-tab bridge | — |
| `_flash_row` | 9 | 39037 | Shared UI / Cross-tab bridge | `test_specialty_rail.py` |
| `_flash_widget` | 16 | 18566 | Shared UI / Cross-tab bridge | — |
| `_fmt_bytes` | 5 | 36714 | Shared UI / Cross-tab bridge | `test_codmodels_host.py` |
| `_has_eumetsat_creds` | 2 | 34720 | Shared UI / Cross-tab bridge | — |
| `_is_section_header` | 5 | 40361 | Shared UI / Cross-tab bridge | — |
| `_make_interactive_switch` | 14 | 21275 | Shared UI / Cross-tab bridge | — |
| `_make_rail` | 19 | 27555 | Shared UI / Cross-tab bridge | — |
| `_make_saved_look_combo` | 27 | 21312 | Shared UI / Cross-tab bridge | — |
| `_map_point_window` | 7 | 38529 | Shared UI / Cross-tab bridge | `test_map_point.py` |
| `_on_region_picked` | 38 | 26257 | Shared UI / Cross-tab bridge | `test_meso_products_layout.py` |
| `_open_output_folder` | 17 | 19841 | Shared UI / Cross-tab bridge | — |
| `_push_satrad_sectors` | 12 | 28663 | Shared UI / Cross-tab bridge | — |
| `_rail_sections` | 15 | 40317 | Shared UI / Cross-tab bridge | `test_specialty_rail.py` |
| `_read_fps` | 6 | 32798 | Shared UI / Cross-tab bridge | — |
| `_rehome_satrad_globe` | 31 | 39496 | Shared UI / Cross-tab bridge | `test_product_bar.py` |
| `_reveal_in_file_browser` | 48 | 20982 | Shared UI / Cross-tab bridge | `test_nexrad_tools.py` |
| `_satrad_page_key` | 4 | 39491 | Shared UI / Cross-tab bridge | — |
| `_satrad_sector_payload` | 99 | 28563 | Shared UI / Cross-tab bridge | `test_satrad_globe.py` |
| `_scroll_row_into_view` | 15 | 39021 | Shared UI / Cross-tab bridge | — |
| `_set_interactive` | 12 | 21290 | Shared UI / Cross-tab bridge | — |
| `_set_section_chevron` | 8 | 40367 | Shared UI / Cross-tab bridge | `test_specialty_rail.py` |
| `_show_html` | 39 | 17673 | Shared UI / Cross-tab bridge | — |
| `_show_model_browser` | 26 | 26120 | Shared UI / Cross-tab bridge | `test_mapwin_shipped.py`, `test_meso_products_layout.py` |
| `_storm_text_window` | 8 | 38924 | Shared UI / Cross-tab bridge | — |
| `_unfold_sections` | 26 | 40333 | Shared UI / Cross-tab bridge | — |
| `saved_look` | 9 | 21340 | Shared UI / Cross-tab bridge | `test_fan_rota.py`, `test_mapwin.py`, `test_meso_products_layout.py`, `test_trop_auto.py` |
| `set_saved_look` | 15 | 21350 | Shared UI / Cross-tab bridge | `test_mapwin.py`, `test_meso_products_layout.py` |
| `validate_icao` | 5 | 25075 | Shared UI / Cross-tab bridge | — |

#### Shared Helper Categories:
1. **Foldable Rail UI Helpers** (`_flash_row`, `_is_section_header`, `_rail_sections`, `_set_section_chevron`, `_unfold_sections`, `_scroll_row_into_view`, `_collapsify_rail`, `_ensure_visible`, `_flash_widget`): Shared across `tab_state_maps`, `tab_regional_maps`, and `tab_specialty`.
2. **Saved-Look & Interactive Switches** (`_make_interactive_switch`, `_make_saved_look_combo`, `saved_look`, `set_saved_look`, `_read_fps`, `_set_interactive`): Shared across `tab_regional_maps` and `tab_specialty`.
3. **Rail Container Construction** (`_make_rail`, `_fit_to_rail`, `_fit_specialty_rails`): Sizing and layout mechanics shared across `tab_satrad` and `tab_specialty`.
4. **Cross-Tab Inspection Bridges** (`_show_model_browser`, `_on_region_picked`, `_storm_text_window`): Bridge methods invoked by Mesoanalysis right-click context menu to switch to Regional Model Browser or Tropical Discussion.
5. **Satellite/Radar Globe Display & Viewport** (`_rehome_satrad_globe`, `_satrad_page_key`, `_enable_satrad_globe`, `_satrad_sector_payload`, `_push_satrad_sectors`, `_apply_satrad_view`): Shared between `tab_satrad`, web tabs, and specialty plots.
6. **General Dialog & Formatting Helpers** (`_open_output_folder`, `_reveal_in_file_browser`, `validate_icao`, `_has_eumetsat_creds`, `_show_html`, `_map_point_window`, `_fmt_bytes`).

---

### 10.4 Core App Shell & Common Runners Retained in `frostbyte_gui.py`

The remaining **146 methods (4,753 LOC)** form the backbone of the workstation and remain on `WeatherLauncherApp` (or clean shell mixins):

1. **Window Lifecycle & Framing (18 methods, ~1,120 LOC)**:
   - `__init__`, `closeEvent`, `eventFilter`, `_init_ui`, `_apply_default_geometry`, `_build_menu_bar`, `_build_toolbar`, `_build_ribbon`, `_build_status_bar`, etc.
2. **Lane / Runner Execution & Process Management (13 methods, ~480 LOC)**:
   - `_spawn_job`, `_spawn_lane`, `_start_lane`, `run_simple_script`, `_attach_runner`, `_dispatch_to_card`, `_run_interactive`, `_open_interactive`, `_kill_job`, `_cancel_job`, `_kill_all_jobs`, `_on_job_finished`, `_clear_finished_jobs`.
3. **AI Discussion Engine (7 methods, ~240 LOC)**:
   - `_run_ai`, `_narrated`, `_draft_text`, `_revise_turn`, `_review_discussion`, `_spawn_from_draft`, `_progress_sink`.
4. **Jobs Dock UI (16 methods, ~235 LOC)**:
   - `_make_jobs_toggle`, `_set_jobs_collapsed`, `_update_jobs_ui`, `_make_job_card`, `_close_job_card`, `_prune_jobs`, `_jobs_toggle_style`, `_update_jobs_toggle_text`, `_apply_jobs_visibility`, `_flash_jobs_toggle`, `_remove_job_card`, `_update_jobs_placeholder`, `_is_card_valid`, `_job_title`, `_job_error`, `_duration_estimate`, `_refresh_status`, `_toggle_jobs_dock`.
5. **Product Window & Preview Routing (31 methods, ~1,150 LOC)**:
   - `_product_window`, `_open_product_popup`, `_reopen_last_products`, `_route_preview_batch`, `_give_back_if_empty`, `_on_anim_result`, `_on_text_result`, `_view_host`, `_remember_tagged`, `_sync_products_btn`, `_job_out_root`, `_is_preview_path`, `_preview_paths`, `_keep_preview`, `_sweep_preview_scratch`, `_clear_preview_scratch`, `_empty_scratch`, `_collect_job_logs`, `_run_gis_export`, `explain_image`, `_explain_meta`, `_show_point_inspect_menu`, `_create_sounding_at`, `_create_point_sounding_at`, `_create_meteogram_at`, `_jump_to_tagged_result`, `_tagged_slide`, `_current_result_path`, `_open_parent_product_folder`, `_sync_product_window`, `_forget_popup`, `_reveal_view_host`, `_newest_output_file`, `_newest_saved_path`, `_product_folder_for`, `_keep_anim_frame`, `_keep_globe_capture`, `_keep_globe_print`, `_keep_loop_frames`, `_keep_mesoanalysis_preview`, `_latlon_from_sidecar`, `_run_companions`, `_save_done`, `_save_full`, `_save_read`, `_capture_scratch_path`, `_copy_loop_frames`.
6. **UI State Persistence & Presets (18 methods, ~360 LOC)**:
   - `_capture_ui_state`, `_restore_ui_state`, `_apply_ui_state`, `_ui_state_path`, `_ui_state_slots`, `_ui_state_attr_names`, `_ui_state_kind`, `_ui_state_subtab_of`, `_ui_state_migrate_paths`, `_save_ui_state`, `_rebuild_presets_menu`, `_apply_preset`, `_save_preset`, `_delete_preset`, `_ui_state_layout_slot`, `_ui_state_step`, `_ui_state_from_positional`, `_ui_state_owned_elsewhere`, `_ui_state_widgets`, `_manage_presets_dialog`, `_my_products_dialog`, `_save_preset_dialog`.
7. **Global Navigation, Shortcuts & Command Palette (24 methods, ~520 LOC)**:
   - `_goto_tab`, `_tab_name`, `_sub_tab_name`, `_reveal_subtabs`, `_cycle_tab`, `_init_tab_text_colors`, `_apply_tab_icons`, `_install_shortcuts`, `_shortcut_table`, `_build_product_index`, `_install_product_helper`, `_refresh_chips`, `_refresh_ai_controls`, `_install_recent_tracking`, `_push_recent`, `_reveal_entry`, `_apply_palette_args`, `_open_palette`, `_palette_ask_ai`, `_resolve_ai_picks`, `_open_user_guide`, `_open_theory`, `_show_shortcuts`, `_refresh_product_helper`, `_update_product_helper`, `_recording_handler`, `_mk_entry`, `_mk_fcst_reveal`, `_mk_region_reveal`, `_mk_simple_reveal`, `_reset_slow_startup_bird`.
8. **Background Services (1 method, 318 LOC)**:
   - `prewarm_imagery` (background cache warming for satellite, radar, tropical, space, and mesoanalysis globes).

---

### 10.5 Stand-in Host & Borrowed Method Preservation

The AST audit identified key test suites that instantiate bare `QWidget` hosts and borrow methods directly from `WeatherLauncherApp`: 

1. **[`engine/test_fan_rota.py`](file:///mnt/fast/frostbyte_project/engine/test_fan_rota.py)**:
   - Borrows: `_ana_build`, `_conus_sector_items`, `_fan_tick`, `_still_of_fan`, `closeEvent`
   - Reads class attributes: `_FCST_CMD`, `_FCST_MODEL_ARG`, `_HRRR_OFF_THREDDS`
   - **Preservation Strategy**: When `_ana_build`, `_conus_sector_items`, `_fan_tick`, `_still_of_fan` move to `gui/tabs/tab_regional_maps.py`, `frostbyte_gui.py` must either re-export them on `WeatherLauncherApp` (`WeatherLauncherApp._fan_tick = tab_regional_maps._fan_tick`) or alias them so test fixtures importing `W = frostbyte_gui.WeatherLauncherApp` continue to borrow them unaltered.
2. **[`gui/test_codmodels_host.py`](file:///mnt/fast/frostbyte_project/gui/test_codmodels_host.py)**:
   - Borrows: `_scan_tree`, `_empty_scratch`, `_clear_preview_scratch`, `_is_preview_path`, `_job_out_root`, `_fmt_bytes`, `_fcst_native_step`, `_fcst_effective_max`, `_follow_fcst_step`, `_refresh_fcst_caps`, `_reset_fcst_runs`, `on_refresh_runs`, `_fan_aim`, `_fan_build`, `_fan_done`, `_fan_tick`, `_fan_watchdog`
   - Reads class attributes: `_FCST_MODEL_STEP`, `_MIGRATE_SCAN_SECONDS`
   - **Preservation Strategy**: Retain scratch/preview helpers on `WeatherLauncherApp` (or re-export), and re-export the forecast/fan methods from `tab_regional_maps.py`.
3. **[`tropical/test_tropmodels_host.py`](file:///mnt/fast/frostbyte_project/tropical/test_tropmodels_host.py)**:
   - Borrows: `_normalize_storm_id = staticmethod(WeatherLauncherApp._normalize_storm_id)`
   - **Preservation Strategy**: `_normalize_storm_id` is a static method in `gui/tabs/tab_specialty.py`; maintain `WeatherLauncherApp._normalize_storm_id = staticmethod(tab_specialty._normalize_storm_id)`.
4. **[`gui/test_placefile_pane.py`](file:///mnt/fast/frostbyte_project/gui/test_placefile_pane.py)**:
   - Accesses: `_nexrad_placefiles_status`, `_nexrad_save_placefiles`, `_on_nexrad_placefiles`, `_open_nexrad_placefiles` (moves to `gui/tabs/tab_satrad.py`).
5. **[`web/test_satrad_loop_panel.py`](file:///mnt/fast/frostbyte_project/web/test_satrad_loop_panel.py)**:
   - Reads class attributes: `NEXRAD_IMAGE_COUNTS`, `NEXRAD_PANE_COUNTS`, `NEXRAD_PANE_DEFAULTS`, `NEXRAD_PRODUCT_MENU`, `NEXRAD_THR_FAMILIES`
   - Calls: `_load_settings`, `_nexrad_product_codes`, `_update_config`.
6. **Direct Window Attribute Access (`win.<widget>`)**:
   - External tests inspect widgets directly on `win` (e.g. `win.radar_nexrad_box`, `win.nexrad_viewer`, `win.meso_subtabs`, `win.locator_btn`, `win.preview_empty`, `win.saved_look_combo`).
   - **Invariant**: Each tab builder function `setup_*_tab(app, container)` must attach all created widgets directly to `app` (e.g., `app.radar_nexrad_box = ...`). No widget is hidden inside an opaque tab encapsulation.

---

### 10.6 Phased Extraction Roadmap

Extraction should proceed in 4 phases, smallest and most isolated first:

1. **Phase 1: Self-Contained Leaf Tabs (4 modules, 80 methods, ~2,128 LOC)**
   - `tab_preview.py` (1 method, 40 LOC)
   - `tab_guides.py` (6 methods, 326 LOC)
   - `tab_state_maps.py` (27 methods, 719 LOC)
   - `tab_utilities.py` (46 methods, 1,043 LOC)
2. **Phase 2: Settings & UI Helpers (2 modules, 95 methods, ~2,623 LOC)**
   - `shared_tab_helpers.py` (34 methods, 786 LOC)
   - `tab_settings.py` (61 methods, 1,837 LOC)
3. **Phase 3: Regional Maps & Mesoanalysis (2 modules, 169 methods, ~6,833 LOC)**
   - `tab_mesoanalysis.py` (50 methods, 1,769 LOC)
   - `tab_regional_maps.py` (119 methods, 5,064 LOC: fan rota, model browser, forecast runners)
4. **Phase 4: Heavy Visualizers (2 modules, 305 methods, ~10,125 LOC)**
   - `tab_satrad.py` (147 methods, 4,240 LOC: satellite & radar cards, NEXRAD, microwave)
   - `tab_specialty.py` (158 methods, 5,885 LOC: tropical, aviation/skewt, space/astro, climate, hydro, seabed, snow, damage)

---

## Part 11: Review of the Part 10 Split Plan (Claude, 2026-09-25)

### 11.1 What checks out: the inventory is exact
Checked mechanically against the AST of `WeatherLauncherApp` (lines 17,121–46,227, 795 methods, no name
defined twice):
* Every one of the **649** methods in the 10.2/10.3 tables exists, **with the stated line number and LOC**
  (0 mismatches).
* **No method is assigned to two modules.**
* The **146** class methods in no table are the ones 10.4 keeps in the shell, so all 795 are accounted for.
* None of the moved methods uses zero-argument `super()` (which would break outside a class body) or
  name-mangled `__attrs`. Only one names `WeatherLauncherApp` directly. 29 are `staticmethod` and 9 are
  `classmethod`, and those need re-attaching with the same decorator.

This is the first plan in this file that can be executed as written, as far as *which methods go where*.

### 11.2 What's missing: Phase 0, the names the methods depend on
10.5 says tab modules must never import `frostbyte_gui`, which is right. But the moved methods read
**156 names defined in `frostbyte_gui.py` itself**, not bound locally:
* **70 module-level functions**, mostly the widget helpers: `_btn` 130 uses, `_entry` 97, `_combo` 91,
  `_hrow` 75, `_caption` 59, `C` 52, `_bold` 49, `_switch` 33, `_section_header` 26, `_grouped_picker`,
  `_show_only_when`, `_set_valid`, `_menu_btn`, `us_sector_key`, and more.
* **66 constants**: `PAD_M` 113, `SCRIPT_FILES` 83, `PREVIEW_ROOT` 26, `PAD_S`, and more.
* **20 classes**, for example `_LazyCompleter`.

**218 of the 649 moved methods use at least one.** Without somewhere importable for these names, no tab
module can be written. So the first step, before Phase 1, has to be:
> **Phase 0:** move the module-level widget helpers (`_btn`, `_entry`, `_combo`, `_hrow`, `_caption`, `_bold`,
> `_switch`, `_section_header`, `C`, `PAD_*`, …) and the shared constants/classes into importable modules
> under `gui/`. `frostbyte_gui` keeps re-exporting them under their old names. Then the tab modules import
> from those modules, never from `frostbyte_gui`.

The measurement script is in this session's history. Re-derive it with an AST walk: for each moved method, the
`Load` names that are defined at `frostbyte_gui` module level and not bound in the method.

### 11.3 The hazard the plan doesn't mention: tests that patch `frostbyte_gui` globals
**27 test files** use `monkeypatch.setattr(frostbyte_gui, "<NAME>", …)`. The most common targets are
`PREVIEW_ROOT` (33), `_may_start_lane` (15), `_nhc_cone` (9), `SEED_GLOBE_DIR` (8), `_fetch_jtwc_tcfa` (7),
`_start_lane` (5), `_zone_cache` (5), and the SPC/WPC fetchers.

A method that moves to `gui/tabs/x.py` and binds `from somewhere import PREVIEW_ROOT` **no longer sees
the patch**. The test keeps passing or failing for the wrong reason, and a test that patched
`PREVIEW_ROOT` to a temp directory **writes into Evan's real preview folder**. Nothing flags it. Every
moved name that a test patches needs:
1. **one owning module**, which the tests are re-pointed at;
2. moved code that reads it **as an attribute of that module at call time** (`fb_paths.PREVIEW_ROOT`),
   never through a `from … import` binding.

Include that list in the plan: each patched name, its owner, and the test files to update.

### 11.4 Smaller corrections
* The `file:///mnt/fast/…` links in 10.1 only work on this machine. Relative paths work everywhere.
* 10.5's "re-export on `WeatherLauncherApp`" is right, and must keep the decorator:
  `WeatherLauncherApp._normalize_storm_id = staticmethod(tab_specialty._normalize_storm_id)`. A moved
  helper that reads a **class** attribute (`self._FCST_MODEL_STEP`) keeps working on the stand-in hosts
  only while the test host defines that attribute. Check each borrowed method for class-attribute reads.

### 11.5 Verdict
The *what moves where* is done and verified. Before anyone extracts anything, the plan needs a **Phase 0**
(11.2) and a **patched-globals map** (11.3). Both are read-only analyses, and a good next pass for Gemini
(write them as Part 12).


---

## Part 12: Phase 0 Plan & Patched-Globals Map (Gemini, 2026-09-25)

This pass delivers the two prerequisite specifications identified in Part 11 before any tab extraction (Phases 1–4) can begin:
1. **The Phase 0 Dependency Plan**: An exhaustive AST inventory of every one of the **156 names** defined in `frostbyte_gui.py` that the Part 10 moved methods read, grouped into cohesive target modules under `gui/` (and `core/` for paths/scripts), with `frostbyte_gui.py` re-exporting them.
2. **The Patched-Globals Map**: An exact census of every name monkeypatched on `frostbyte_gui` across all git-tracked tests, the module that must own it, the call-time attribute-access rule required for moved code, and the test files to update.

---

### 12.1 Phase 0 Plan: The 156 Shared Dependencies

#### 12.1.1 Inventory Summary & Architectural Seams

An AST walk of all **649 methods** extracted in Part 10 reveals that **218 methods** read at least one name defined at the top level of `frostbyte_gui.py`. In total, exactly **156 distinct `frostbyte_gui`-defined names** are read:
- **70 module-level functions** (e.g. `_btn` [130 uses], `_entry` [97], `_combo` [91], `_hrow` [75], `_caption` [59], `C` [52], `_bold` [49], `_switch` [33], `_section_header` [26], `_grouped_picker` [13], `_set_valid` [9], `_show_only_when` [9], `_menu_btn` [8], `_nexrad_l2` [8], `us_sector_key` [7]).
- **66 constants and module-level variables** (e.g. `PAD_M` [113 uses], `SCRIPT_FILES` [83], `PREVIEW_ROOT` [26], `PAD_S` [12], `FAN_FAIL_COOLDOWN_S` [4], `FAN_MAX_FRAMES` [4], `SUBH_STEP_MIN` [4], `SUBH_LAST_H` [4], `CITY7_ENGINES` [3], `PAD_L` [3], `GLOBE_FAIL_COOLDOWN_S` [3], `GLOBE_REFRESH_S` [3], `FAN_BUILD_DEADLINE_S` [3], `NEXRAD_L2_TILTS` [3], `GUIDES_DIR` [3]).
- **20 classes** (e.g. `_LazyCompleter` [9 uses], `PointWindow` [3], `RangeSlider` [3], `SatRadGlobePanel` [3], `HtmlWindow` [2], `ProductRenderWorker` [1], `NexradSiteViewer` [1], `StormGlobeWindow` [1], `AirSigmetWindow` [1], `DamageGlobePanel` [1], `SpaceViewPanel` [1], `BathyMapPane` [1], `ServedPageWindow` [1], `WebPageBridge` [1], `GuideDialog` [1], `ManageBatchesDialog` [1], `StormTextWindow` [1], `PreviewLabel` [1], `_UiPolish` [1], `WeatherLauncherApp` [1]).

#### 12.1.2 Re-Export & Import Rules (Conforming to `GEMINI.md`)
1. **Re-Export Contract on `frostbyte_gui.py`**:
   `frostbyte_gui.py` imports every moved helper, class, and constant from its new home under `gui/` or `core/` (e.g. `from gui.fb_widgets import _btn, _combo, PAD_M, C`). Any script or test that accesses `frostbyte_gui._btn` continues to work seamlessly without breakage.
2. **Strict Tab Import Isolation**:
   No tab module under `gui/tabs/*.py` may ever `import frostbyte_gui` (avoiding launching a second app shell or triggering circular imports). Tab modules import strictly from the specialized helper modules under `gui/` or `core/`.

---

#### 12.1.3 Complete Inventory Grouped by Target Module

#### Group 1: `gui/fb_widgets.py` (Core UI Controls & Layout Builders — 27 names)
Holds widget constructors, common input builders, styling constants, and interactive slider/completion widgets:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `C` | function | L721 | 52 (13) | `shared_tab_helpers`, `tab_regional_maps`, `tab_satrad`, `tab_settings`, `tab_specialty`, `tab_utilities` |
| `PAD_XS` | constant | L743 | 2 (1) | `tab_mesoanalysis` |
| `PAD_S` | constant | L744 | 12 (3) | `shared_tab_helpers`, `tab_specialty`, `tab_state_maps` |
| `PAD_M` | constant | L745 | 113 (12) | `shared_tab_helpers`, `tab_guides`, `tab_regional_maps`, `tab_satrad`, `tab_settings`, `tab_specialty`, `tab_state_maps`, `tab_utilities` |
| `PAD_L` | constant | L746 | 3 (2) | `tab_settings`, `tab_state_maps` |
| `_UiPolish` | class | L1015 | 1 (1) | `tab_settings` |
| `_btn_grid` | function | L1107 | 4 (1) | `tab_state_maps` |
| `_card_group` | function | L1126 | 5 (1) | `tab_state_maps` |
| `RangeSlider` | class | L5411 | 3 (2) | `tab_regional_maps`, `tab_specialty` |
| `PreviewLabel` | class | L5557 | 1 (1) | `tab_preview` |
| `_hrow` | function | L11466 | 75 (6) | `tab_regional_maps`, `tab_satrad`, `tab_settings`, `tab_specialty` |
| `_bold` | function | L11506 | 49 (6) | `tab_regional_maps`, `tab_satrad`, `tab_specialty`, `tab_utilities` |
| `_section_header` | function | L11545 | 26 (8) | `tab_guides`, `tab_regional_maps`, `tab_specialty`, `tab_state_maps`, `tab_utilities` |
| `_set_valid` | function | L11575 | 9 (3) | `tab_specialty` |
| `_friendly_date` | function | L11590 | 3 (2) | `tab_specialty` |
| `_LazyCompleter` | class | L11632 | 9 (1) | `tab_specialty` |
| `_engine_choice` | function | L11798 | 3 (3) | `tab_specialty`, `tab_state_maps` |
| `_combo` | function | L11824 | 91 (7) | `tab_regional_maps`, `tab_satrad`, `tab_settings`, `tab_specialty`, `tab_state_maps`, `tab_utilities` |
| `_code_combo` | function | L11839 | 5 (2) | `tab_satrad`, `tab_specialty` |
| `_combo_code` | function | L11856 | 6 (6) | `tab_satrad`, `tab_specialty` |
| `_show_only_when` | function | L11862 | 9 (1) | `tab_specialty` |
| `_caption` | function | L11899 | 59 (1) | `tab_specialty` |
| `_grouped_picker` | function | L11914 | 13 (1) | `tab_regional_maps` |
| `_entry` | function | L11968 | 97 (5) | `tab_regional_maps`, `tab_satrad`, `tab_settings`, `tab_specialty`, `tab_utilities` |
| `_btn` | function | L11981 | 130 (17) | `tab_guides`, `tab_mesoanalysis`, `tab_regional_maps`, `tab_satrad`, `tab_settings`, `tab_specialty`, `tab_state_maps`, `tab_utilities` |
| `_menu_btn` | function | L12005 | 8 (1) | `tab_state_maps` |
| `_switch` | function | L12029 | 33 (8) | `shared_tab_helpers`, `tab_regional_maps`, `tab_satrad`, `tab_settings`, `tab_specialty`, `tab_state_maps`, `tab_utilities` |

---

#### Group 2: `gui/fb_subwindows.py` (Secondary Windows, Panels & View Bridges — 16 names)
Holds standalone popouts, interactive inspection panes, WebEngine bridges, and product workers:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `ProductRenderWorker` | class | L5031 | 1 (1) | `tab_mesoanalysis` |
| `GuideDialog` | class | L5749 | 1 (1) | `tab_guides` |
| `make_web_view` | function | L6427 | 2 (2) | `tab_mesoanalysis`, `tab_satrad` |
| `HtmlWindow` | class | L6927 | 2 (2) | `shared_tab_helpers`, `tab_mesoanalysis` |
| `StormTextWindow` | class | L7093 | 1 (1) | `shared_tab_helpers` |
| `PointWindow` | class | L7195 | 3 (3) | `shared_tab_helpers`, `tab_mesoanalysis` |
| `AirSigmetWindow` | class | L7489 | 1 (1) | `tab_specialty` |
| `StormGlobeWindow` | class | L7607 | 1 (1) | `tab_specialty` |
| `DamageGlobePanel` | class | L8328 | 1 (1) | `tab_specialty` |
| `SpaceViewPanel` | class | L8452 | 1 (1) | `tab_specialty` |
| `SatRadGlobePanel` | class | L9301 | 3 (2) | `shared_tab_helpers`, `tab_satrad` |
| `ServedPageWindow` | class | L11271 | 1 (1) | `tab_specialty` |
| `WebPageBridge` | class | L11340 | 1 (1) | `tab_specialty` |
| `BathyMapPane` | class | L11358 | 1 (1) | `tab_specialty` |
| `ManageBatchesDialog` | class | L14245 | 1 (1) | `tab_settings` |
| `NexradSiteViewer` | class | L15782 | 1 (1) | `tab_satrad` |

---

#### Group 3: `gui/fb_model_fan.py` (Regional Maps & Model Fan Rota — 52 names)
Holds NWP model fan timing constants, sector mappings, animation encoding helpers, and rota process tracking:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `USER_PRODUCT_MARK` | constant | L243 | 1 (1) | `tab_regional_maps` |
| `user_fcst_items` | function | L246 | 1 (1) | `tab_regional_maps` |
| `user_fcst_args` | function | L257 | 2 (2) | `tab_regional_maps` |
| `BOXOLOGY_CMDS` | constant | L2819 | 1 (1) | `tab_regional_maps` |
| `_fan_is_aimed` | function | L2964 | 1 (1) | `tab_regional_maps` |
| `_ana_click_in_flight` | function | L2978 | 1 (1) | `tab_regional_maps` |
| `_fan_click_in_flight` | function | L2984 | 1 (1) | `tab_regional_maps` |
| `_fan_clock_tick` | function | L3072 | 1 (1) | `tab_regional_maps` |
| `_fan_release_parked` | function | L3117 | 1 (1) | `tab_regional_maps` |
| `_fan_park` | function | L3154 | 2 (2) | `tab_regional_maps` |
| `_fan_expire_parked` | function | L3245 | 1 (1) | `tab_regional_maps` |
| `_fan_unpark` | function | L3263 | 4 (2) | `tab_regional_maps` |
| `_fan_leading_run` | function | L3343 | 2 (1) | `tab_regional_maps` |
| `_fan_note_recent` | function | L3459 | 2 (2) | `tab_regional_maps` |
| `_fan_card_model` | function | L3487 | 2 (2) | `tab_regional_maps` |
| `_fan_idle` | function | L3539 | 4 (1) | `tab_regional_maps` |
| `_charts_click_in_flight` | function | L3574 | 2 (2) | `tab_mesoanalysis`, `tab_specialty` |
| `_charts_side` | function | L3583 | 1 (1) | `tab_regional_maps` |
| `_ana_last_line` | function | L3590 | 1 (1) | `tab_regional_maps` |
| `_ana_clock_tick` | function | L3601 | 1 (1) | `tab_regional_maps` |
| `FAN_REFRESH_S` | constant | L3675 | 1 (1) | `tab_regional_maps` |
| `FAN_DEFAULT_REFRESH_S` | constant | L3676 | 1 (1) | `tab_regional_maps` |
| `_fan_cadence` | function | L3683 | 1 (1) | `tab_regional_maps` |
| `FAN_BUILD_DEADLINE_S` | constant | L3711 | 3 (2) | `tab_regional_maps` |
| `FAN_FAIL_COOLDOWN_S` | constant | L3715 | 4 (1) | `tab_regional_maps` |
| `FAN_BEHIND_WAIT_S` | constant | L3721 | 2 (1) | `tab_regional_maps` |
| `FAN_CHUNK` | constant | L3727 | 1 (1) | `tab_regional_maps` |
| `FAN_CHUNK_LATER` | constant | L3741 | 2 (1) | `tab_regional_maps` |
| `SUBH_FAN_CMDS` | constant | L3748 | 2 (2) | `tab_regional_maps` |
| `SUBH_STEP_MIN` | constant | L3749 | 4 (1) | `tab_regional_maps` |
| `SUBH_LAST_H` | constant | L3750 | 4 (1) | `tab_regional_maps` |
| `WINDOW_FLOOR` | constant | L3799 | 2 (2) | `tab_regional_maps` |
| `HREF_PRODUCTS` | constant | L4210 | 1 (1) | `tab_regional_maps` |
| `FCST_FIRST_HOUR` | constant | L4251 | 1 (1) | `tab_regional_maps` |
| `FAN_CADENCE` | constant | L4252 | 1 (1) | `tab_regional_maps` |
| `SREF_PRODUCTS` | constant | L4267 | 1 (1) | `tab_regional_maps` |
| `model_product_gap` | function | L4336 | 2 (2) | `tab_regional_maps` |
| `US_OCONUS_SECTORS` | constant | L4448 | 2 (2) | `tab_regional_maps` |
| `US_OCONUS_MODELS` | constant | L4460 | 2 (1) | `tab_regional_maps` |
| `US_OCONUS_CAM` | constant | L4466 | 2 (2) | `tab_regional_maps` |
| `WORLD_FCST_MODELS` | constant | L4477 | 1 (1) | `tab_regional_maps` |
| `WORLD_FCST_SECTORS` | constant | L4478 | 1 (1) | `tab_regional_maps` |
| `WORLD_FCST_AU` | constant | L4482 | 1 (1) | `tab_regional_maps` |
| `us_sector_key` | function | L4486 | 7 (7) | `tab_regional_maps` |
| `FAN_MAX_FRAMES` | constant | L4493 | 4 (3) | `tab_regional_maps` |
| `LOOP_FPS_MAX` | constant | L4500 | 2 (2) | `tab_regional_maps`, `tab_specialty` |
| `LOOP_FPS_MIN` | constant | L4500 | 2 (2) | `tab_regional_maps`, `tab_specialty` |
| `FAN_SETTLE_S` | constant | L4505 | 2 (2) | `tab_regional_maps` |
| `ANA_BUILD_DEADLINE_S` | constant | L4509 | 2 (1) | `tab_regional_maps` |
| `fan_key` | function | L12078 | 1 (1) | `tab_regional_maps` |
| `anim_frame_labels` | function | L12123 | 1 (1) | `tab_regional_maps` |
| `encode_loop_mp4` | function | L12683 | 1 (1) | `tab_regional_maps` |

---

#### Group 4: `gui/fb_nexrad_l2.py` (NEXRAD Level 2 & Radar Helpers — 14 names)
Holds radar tilts, moment configurations, analysis types, and viewer generation functions:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `_nexrad_view` | function | L15443 | 1 (1) | `tab_satrad` |
| `_nexrad_floor_of` | function | L15469 | 1 (1) | `tab_satrad` |
| `_nexrad_save_view` | function | L15477 | 1 (1) | `tab_satrad` |
| `NEXRAD_L2_MOMENTS` | constant | L15698 | 1 (1) | `tab_satrad` |
| `NEXRAD_L2_TILTS` | constant | L15701 | 3 (3) | `tab_satrad` |
| `NEXRAD_L2_ANALYSIS` | constant | L15706 | 1 (1) | `tab_satrad` |
| `_NEXRAD_L2_FAMILY` | constant | L15710 | 1 (1) | `tab_satrad` |
| `_nexrad_l2_code` | function | L15716 | 2 (2) | `tab_satrad` |
| `_nexrad_l2` | function | L15724 | 8 (8) | `tab_satrad` |
| `_nexrad_motion_spec` | function | L15737 | 2 (2) | `tab_satrad` |
| `_nexrad_xsect_moment` | function | L15753 | 1 (1) | `tab_satrad` |
| `_nexrad_motion_key` | function | L15763 | 1 (1) | `tab_satrad` |
| `_nexrad_render_jobs` | function | L15770 | 1 (1) | `tab_satrad` |
| `_SAT_BIRD_TIPS` | constant | L17109 | 1 (1) | `tab_satrad` |

---

#### Group 5: `gui/fb_specialty_data.py` (Specialty, Aviation, Marine & Tropical Data — 19 names)
Holds domain freshness constants, basin mappings, and station/airport menu lookups:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `_BASIN_SLUGS` | constant | L2825 | 1 (1) | `tab_specialty` |
| `_SSTA_MODES` | constant | L2826 | 2 (2) | `tab_specialty` |
| `PLUME_MODELS` | constant | L4310 | 1 (1) | `tab_specialty` |
| `plume_command` | function | L4313 | 1 (1) | `tab_specialty` |
| `SPECIALTY_STORMS_FRESH_S` | constant | L4537 | 1 (1) | `tab_specialty` |
| `AIRSIG_FRESH_S` | constant | L4543 | 1 (1) | `tab_specialty` |
| `METAR_FRESH_S` | constant | L4549 | 1 (1) | `tab_specialty` |
| `METAR_MAX_IDS` | constant | L4554 | 1 (1) | `tab_specialty` |
| `METAR_NEW_IDS_SLACK` | constant | L4558 | 1 (1) | `tab_specialty` |
| `PREVIEW_RUN_STAMP` | constant | L4575 | 1 (1) | `tab_specialty` |
| `STORM_PRODUCT_STALE_S` | constant | L4586 | 1 (1) | `tab_specialty` |
| `_read_remarks` | function | L7450 | 2 (2) | `tab_mesoanalysis`, `tab_specialty` |
| `_damage_region_labels` | function | L8317 | 1 (1) | `tab_specialty` |
| `_damage_region_key` | function | L8321 | 1 (1) | `tab_specialty` |
| `_airport_items` | function | L11729 | 5 (1) | `tab_specialty` |
| `_route_airport_items` | function | L11736 | 2 (1) | `tab_specialty` |
| `_world_airport_items` | function | L11749 | 1 (1) | `tab_specialty` |
| `_sounding_items` | function | L11761 | 1 (1) | `tab_specialty` |
| `CITY7_ENGINES` | constant | L11788 | 3 (3) | `tab_specialty`, `tab_state_maps` |

---

#### Group 6: `gui/fb_globe_browse.py` (Globe Browsing & Seeds — 10 names)
Holds 3D globe refresh intervals, watchdog deadlines, and seed-handling helpers:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `_reload_reskinned_panes` | function | L3617 | 1 (1) | `tab_mesoanalysis` |
| `GLOBE_REFRESH_S` | constant | L3652 | 3 (2) | `tab_mesoanalysis` |
| `GLOBE_BUILD_DEADLINE_S` | constant | L3661 | 2 (1) | `tab_mesoanalysis` |
| `GLOBE_FAIL_COOLDOWN_S` | constant | L4516 | 3 (2) | `tab_mesoanalysis` |
| `GLOBE_FAIL_COOLDOWN_MAX_S` | constant | L4517 | 1 (1) | `tab_mesoanalysis` |
| `GLOBE_OVERLAY_REFRESH_S` | constant | L4525 | 2 (2) | `tab_mesoanalysis` |
| `_meso_global_script` | function | L4988 | 1 (1) | `tab_mesoanalysis` |
| `_lane_error` | function | L4994 | 1 (1) | `tab_mesoanalysis` |
| `seed_globe` | function | L5647 | 1 (1) | `tab_mesoanalysis` |
| `is_seed_globe` | function | L5656 | 1 (1) | `tab_mesoanalysis` |

---

#### Group 7: `gui/fb_guides_data.py` (User Guides & Reference Manuals — 6 names)
Holds guide directory paths, PDF locations, and page enumerations:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `GUIDES_DIR` | constant | L5619 | 3 (2) | `tab_guides` |
| `SKEWT_GUIDE_PDF` | constant | L5678 | 1 (1) | `tab_guides` |
| `_guide_pages` | function | L5681 | 1 (1) | `tab_guides` |
| `_guide_pdf` | function | L5686 | 1 (1) | `tab_guides` |
| `RGB_GUIDES` | constant | L5704 | 1 (1) | `tab_guides` |
| `BAND_GUIDES` | constant | L5729 | 1 (1) | `tab_guides` |

---

#### Group 8: `gui/fb_utilities_data.py` (Utilities Lookups — 3 names)
Holds PIL message headers and timezone selections:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `_NWS_PILS` | constant | L2885 | 1 (1) | `tab_utilities` |
| `_MARINE_PILS` | constant | L2906 | 1 (1) | `tab_utilities` |
| `_TIMEZONE_CHOICES` | constant | L2920 | 1 (1) | `tab_utilities` |

---

#### Group 9: `core/fb_paths.py` (Centralized Path Authority — 3 names)
Consolidates workstation file paths alongside `OUTPUT_DIR` and `CACHE_DIR`:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `PREVIEW_ROOT` | constant | L2961 | 26 (21) | `tab_mesoanalysis`, `tab_regional_maps`, `tab_satrad`, `tab_settings` |
| `PREVIEW_KEEP_DAYS` | constant | L3647 | 2 (2) | `tab_settings` |
| `SEED_GLOBE_DIR` | constant | L5643 | 1 (1) | `tab_mesoanalysis` |

---

#### Group 10: `core/fb_scripts.py` (Script Registry & Synonym Lookups — 2 names)
Holds the central 274-script dispatch mapping:

| Name | Kind | Definition | Reads (Methods) | Consuming Tab Modules |
| :--- | :--- | :--- | ---: | :--- |
| `PLAIN_ENGLISH` | constant | L1922 | 1 (1) | `tab_mesoanalysis` |
| `SCRIPT_FILES` | constant | L2477 | 83 (76) | `tab_mesoanalysis`, `tab_regional_maps`, `tab_satrad`, `tab_specialty`, `tab_state_maps`, `tab_utilities` |

---

#### Group 11: Specialized Plumbing & App Shell Names (4 names)
Dedicated helpers bound to infrastructure or self-references:

| Name | Kind | Definition | Reads (Methods) | Target Module | Rationale |
| :--- | :--- | :--- | ---: | :--- | :--- |
| `_journal` | function | L291 | 3 (3) | `gui/fb_journal.py` | Safe wrapper around `fb_errlog.record` |
| `SAVED_LOOKS` | constant | L2839 | 1 (1) | `gui/tabs/shared_tab_helpers.py` | Consumed strictly by `_make_saved_look_combo` |
| `WeatherLauncherApp` | class | L17121 | 1 (1) | `frostbyte_gui.py` | Shell class referenced by `tab_regional_maps` |
| `_queue_restart` | function | L46243 | 2 (1) | `gui/tabs/tab_settings.py` | Application relaunch trigger for settings |

---

### 12.2 Patched-Globals Map & Safe Monkeypatch Architecture

#### 12.2.1 The Silent Disconnect Hazard
When a test executes `monkeypatch.setattr(frostbyte_gui, "NAME", mock_val)`, Python mutates the dictionary of `sys.modules["frostbyte_gui"]`.
If extracted code in `gui/tabs/tab_x.py` executed:
```python
from gui.fb_paths import PREVIEW_ROOT  # BUG: Binds local name at import time!
```
The moved method would evaluate its own module-local `PREVIEW_ROOT` reference, completely ignoring the test's monkeypatch. A test redirecting `PREVIEW_ROOT` to `tmp_path` would silently write real scratch files into Evan's personal cache directory.

**The Architectural Rule for Moved Code**:
1. Every monkeypatched global has **exactly one owning module**.
2. Moved code must **always read the name as an attribute of the owning module at call time** (e.g. `fb_paths.PREVIEW_ROOT`, `fb_limits.may_start_lane(who=...)`), never via a direct `from ... import` binding.
3. Tests monkeypatching these globals are re-pointed directly to the owning module (or monkeypatch both during transition).

---

#### 12.2.2 Exact Census of Module-Level Globals Patched on `frostbyte_gui`

An exhaustive AST audit of all 242 git-tracked test files identified **27 test files** that monkeypatch attributes on `frostbyte_gui`. Here is the complete census of every monkeypatched global, its owning module, the call-time read pattern, and the test files to update:

| Global Name | Patches (Files) | Owning Module | Call-Time Read Pattern in Moved Code | Test Files to Update (Line Numbers) |
| :--- | :--- | :--- | :--- | :--- |
| **`PREVIEW_ROOT`** | 36 (18) | `core/fb_paths.py` | `fb_paths.PREVIEW_ROOT` | `core/test_lane_limits.py` (L418)<br>`engine/test_fan_idle_fill.py` (L229, L252)<br>`engine/test_fan_rota.py` (L157)<br>`gui/test_app_shell.py` (L253)<br>`gui/test_codmodels_host.py` (L209, L397, L679, L938, L980)<br>`gui/test_globe_in_tab.py` (L391, L413)<br>`gui/test_globe_timebrowse.py` (L402, L440, L654)<br>`gui/test_interactive_button.py` (L224)<br>`gui/test_mapwin.py` (L1950, L2214, L2233)<br>`gui/test_mapwin_shipped.py` (L422)<br>`gui/test_meso_products_layout.py` (L739, L797, L1183)<br>`gui/test_product_bar.py` (L393, L907, L1103)<br>`gui/test_run_companions.py` (L49)<br>`gui/test_sky_in_tab.py` (L486, L1322)<br>`rota/test_ana_rota.py` (L185)<br>`tropical/test_tropmodels_host.py` (L80)<br>`web/test_skewt_web.py` (L230)<br>`web/test_storm_globe_gui.py` (L288, L308, L820, L1199) |
| **`_may_start_lane`** | 16 (9) | `core/fb_limits.py` | `fb_limits.may_start_lane(who=...)` | `core/test_lane_limits.py` (L423)<br>`engine/test_fan_idle_fill.py` (L86)<br>`engine/test_fan_rota.py` (L660, L687, L714)<br>`gui/test_codmodels_host.py` (L402)<br>`gui/test_fan_pause.py` (L98)<br>`gui/test_fan_switch.py` (L90)<br>`gui/test_meso_products_layout.py` (L740, L803, L1979)<br>`rota/test_ana_rota.py` (L186, L264)<br>`tropical/test_tropmodels_host.py` (L232, L246, L258) |
| **`_start_lane`** | 10 (7) | `core/fb_limits.py` | `fb_limits.start_lane(...)` | `core/test_lane_limits.py` (L420)<br>`engine/test_fan_rota.py` (L182, L783, L878, L958)<br>`engine/test_nexrad_panes.py` (L180)<br>`gui/test_codmodels_host.py` (L399)<br>`gui/test_mapwin_shipped.py` (L398)<br>`gui/test_meso_products_layout.py` (L1146)<br>`web/test_satrad_loop_panel.py` (L941) |
| **`SEED_GLOBE_DIR`** | 8 (4) | `core/fb_paths.py` | `fb_paths.SEED_GLOBE_DIR` | `gui/test_globe_in_tab.py` (L390, L412, L429)<br>`gui/test_globe_timebrowse.py` (L442)<br>`gui/test_mapwin.py` (L1949, L2004, L2239)<br>`gui/test_mapwin_shipped.py` (L424) |
| **`_fan_tree`** | 3 (2) | `gui/fb_model_fan.py` | `fb_model_fan._fan_tree(pid)` | `engine/test_fan_idle_fill.py` (L171)<br>`gui/test_fan_pause.py` (L101, L221) |
| **`_journal`** | 3 (1) | `gui/fb_journal.py` | `fb_journal._journal(where, ...)` | `rota/test_ana_rota.py` (L552, L569, L591) |
| **`fb_errlog`** | 2 (1) | `frostbyte_gui.py` | `frostbyte_gui.fb_errlog` | `core/test_app_exit.py` (L270, L305) |
| **`_meso_global_script`** | 1 (1) | `gui/fb_globe_browse.py` | `fb_globe_browse._meso_global_script()` | `gui/test_mapwin.py` (L2099) |
| **`signal`** | 1 (1) | `frostbyte_gui.py` | `signal` (used in shell exit) | `gui/test_job_cancel.py` (L88) |

---

#### 12.2.3 Disambiguation of Test Alias Collisions (Part 11 Clarification)

Part 11 noted monkeypatch counts for `_nhc_cone (9)`, `_fetch_jtwc_tcfa (7)`, `_zone_cache (5)`, and the SPC/WPC fetchers. Our exact AST verification demonstrates that **none of these names exist in `frostbyte_gui.py`**. They are test-fixture alias collisions where tests imported domain modules under short letters (`G` and `W`):

1. **`_nhc_cone` (9 patches) & `_fetch_jtwc_tcfa` (7 patches)**:
   - **File**: `web/test_storm_globe.py` (lines 110, 299, 317, 336, 353, 1308, 1330, 1374, 1463, 1567, 1644, 1713, 4641, 4655, 4669, 4710)
   - **True Target**: Line 43 of `web/test_storm_globe.py` executes `import fb_storm_globe as G`. The test patches `G._nhc_cone` and `G._fetch_jtwc_tcfa` on `fb_storm_globe`, **not** on `frostbyte_gui`.
2. **`_zone_cache` (5 patches)**:
   - **Files**: `feeds/test_wwa_zone_cache.py` (L134), `state_maps/test_state_map_family.py` (L490), `web/test_globe_overlays.py` (L570, L580, L585).
   - **True Target**: The tests execute `import wwa_overlay as W` and patch `W._zone_cache`.
3. **SPC / WPC Fetchers (16 patches)**:
   - **File**: `web/test_globe_overlays.py` (lines 700–703, 754–757, 775–778, 800–803).
   - **True Target**: Patches `fetch_spc_watches`, `fetch_spc_mcds`, `fetch_wpc_mpds`, and `fetch_spc_outlook` on `wwa_overlay as W`.

*Verdict*: These domain modules already own their respective functions. They are unaffected by the GUI split and require no test modifications.

---

#### 12.2.4 Classes and Submodules Patched via `frostbyte_gui`

| Target Expression | Patches (Files) | True Owning Component | Action Required |
| :--- | :--- | :--- | :--- |
| **`frostbyte_gui.fb_paths.OUTPUT_DIR`** | 21 (8) | `core/fb_paths.py` | Update tests to `monkeypatch.setattr(fb_paths, "OUTPUT_DIR", ...)` directly. Moved code must read `fb_paths.OUTPUT_DIR` at call time. |
| **`G.WeatherLauncherApp._meso_menu_show`** | 9 (1) | `gui/tabs/tab_mesoanalysis.py` | `WeatherLauncherApp._meso_menu_show` is re-exported on `WeatherLauncherApp`. Patches on the class succeed. |
| **`frostbyte_gui.StormGlobeWindow.*`** | 9 (1) | `gui/fb_subwindows.py` | Re-exported on `frostbyte_gui`. Patches on `StormGlobeWindow` (`show`, `raise_`, `rebuild`) succeed. |
| **`frostbyte_gui.QFileDialog.getExistingDirectory`** | 3 (2) | `PyQt6.QtWidgets.QFileDialog` | Re-pointed or monkeypatched via `PyQt6.QtWidgets.QFileDialog`. |
| **`frostbyte_gui.fb_relaunch.spawn`** | 3 (1) | `core/fb_relaunch.py` | Re-pointed to `fb_relaunch.spawn`. |
| **`G.ScriptRunner.start`** | 2 (2) | `frostbyte_gui.ScriptRunner` | `ScriptRunner` remains in `frostbyte_gui.py` (Part 10.4 runner). |
| **`G.os.kill`** | 2 (2) | `os.kill` | Patched via standard `os.kill`. |
| **`G.threading.Thread`** | 2 (1) | `threading.Thread` | Stand-in host test; re-pointed to `threading.Thread`. |
| **`G.QMessageBox.*`** | 3 (3) | `PyQt6.QtWidgets.QMessageBox` | Re-pointed to `PyQt6.QtWidgets.QMessageBox`. |
| **`G.QTimer`** | 2 (1) | `PyQt6.QtCore.QTimer` | `test_trop_auto.py` (L651, L1036): update test to `monkeypatch.setattr(PyQt6.QtCore, "QTimer", ...)` (matching its existing `QProcess` patch). |
| **`frostbyte_gui.shutil.copy2`** | 2 (1) | `shutil.copy2` | Re-pointed to `shutil.copy2`. |
| **`G.WeatherLauncherApp._run_ai`** | 2 (1) | `frostbyte_gui.WeatherLauncherApp` | Retained in shell (Part 10.4). |
| **`G.CommandPalette.exec`** | 1 (1) | `frostbyte_gui.CommandPalette` | Retained in shell (Part 10.4). |

---

### 12.3 Phase 0 Execution Sequence

1. **Step 0.1: Create Helper Modules under `gui/` and `core/`**:
   Extract the 156 names into their target modules (`gui/fb_widgets.py`, `gui/fb_subwindows.py`, `gui/fb_model_fan.py`, `gui/fb_nexrad_l2.py`, `gui/fb_specialty_data.py`, `gui/fb_globe_browse.py`, `gui/fb_guides_data.py`, `gui/fb_utilities_data.py`, `gui/fb_journal.py`, and `core/fb_paths.py`).
2. **Step 0.2: Re-Export on `frostbyte_gui.py`**:
   Import all 156 names at `frostbyte_gui.py` module level (`from gui.fb_widgets import _btn, _combo, PAD_M, C; ...`).
3. **Step 0.3: Baseline Test Suite Run**:
   Run the full test suite (`scripts/run_tests_per_module.sh -j 1`) to verify 100% zero-regression before touching any tab methods.
4. **Step 0.4: Safe Monkeypatch Migration**:
   Update the 18 test files monkeypatching `PREVIEW_ROOT` and the 9 test files monkeypatching `_may_start_lane` to patch the authoritative module attributes (`fb_paths.PREVIEW_ROOT`, `fb_limits.may_start_lane`).
5. **Proceed to Phase 1**:
   Begin modular tab extractions starting with the leaf tabs (`tab_preview.py`, `tab_guides.py`, `tab_state_maps.py`, `tab_utilities.py`).

---

## Part 13: Review of Part 12 (Claude, 2026-09-25)

### 13.1 Where Part 12 corrects Part 11
**12.2.3 is right, and Part 11's 11.3 list was wrong.** Claude's census matched `G.`/`W.` without resolving
which module each alias names. `_nhc_cone`, `_fetch_jtwc_tcfa`, `_zone_cache` and the SPC/WPC fetchers are
patched on `fb_storm_globe` and `wwa_overlay`, not `frostbyte_gui`. Re-counted with aliases resolved per
scope, **26 test files** patch `frostbyte_gui` (not 27): `PREVIEW_ROOT` 36 patches in 18 files,
`_may_start_lane` in about 10, `_start_lane` in 7, `SEED_GLOBE_DIR` in 4, plus the smaller ones
12.2.2/12.2.4 list. The hazard 11.3 describes stands; its example names did not.

### 13.2 Phase 0 is a ~10,400-line move, not a re-export
The 153 names the moved methods read directly (156 in Part 12, which also counts `WeatherLauncherApp` and a
few others) have dependencies of their own. The transitive closure is **226 module-level names and ~10,400
lines**, mostly the big window classes (`SatRadGlobePanel`, `SpaceViewPanel`, `StormGlobeWindow`,
`NexradSiteViewer`, `HtmlWindow`, …). None of them refers back to `WeatherLauncherApp`, so there's no import
cycle, which is good. But "Step 0.1: extract the 156 names" has to move all 226, and 12.1's module grouping
must cover the extra 70.

### 13.3 The step order runs the suite with patches disconnected
Step 0.3 (full suite) comes **after** the move (0.1/0.2) and **before** re-pointing the patches (0.4). At
least **24** Phase 0 names read a global that tests patch on `frostbyte_gui`, including:
* **`PREVIEW_ROOT`:** `SatRadGlobePanel`, `SpaceViewPanel`, `StormGlobeWindow`, `_fan_recent_path`
* **`_start_lane` / `_may_start_lane`:** `SatRadGlobePanel`, `SpaceViewPanel`, `StormGlobeWindow`, `_fan_idle`
* **`SEED_GLOBE_DIR`:** `seed_globe`, `is_seed_globe`
* **`QTimer` / `QMessageBox` / `QFileDialog`:** `HtmlWindow`, `NexradSiteViewer`, `ZoomPanImage`, `_LazyCompleter`, `_UiPolish`, `ManageBatchesDialog`

Once those move, a test that patches `frostbyte_gui.PREVIEW_ROOT` to its tmp dir no longer reaches them,
and the Step 0.3 run can write into the real preview folder. It's the exact hazard 12.2 warns about,
triggered by the plan's own ordering. **Each move and the re-pointing of the tests it disconnects must happen
in the same step**, with the suite run after both.

### 13.4 Fixes that wouldn't take effect
* **Re-pointing a patch to `PyQt6.QtCore.QTimer` doesn't reach code that did
  `from PyQt6.QtCore import QTimer`.** That binding was made at import time. The same goes for `QMessageBox`
  and `QFileDialog`. Either the test patches the name **in the module that uses it** (`fb_subwindows.QTimer`),
  or the moved code reads `QtCore.QTimer` at call time. (`G.os.kill`, `G.shutil.copy2` and
  `G.threading.Thread` are different: they patch the shared module object, so they keep working.)
* **`_start_lane` / `_may_start_lane` aren't plain `fb_limits` functions.** `frostbyte_gui` imports them
  with **fallback stubs** for when `fb_limits` fails to import. Calling `fb_limits` directly from moved code
  drops the fallback, and patching `fb_limits.may_start_lane` changes it for every caller, not only the GUI's.
  Their owner should be one GUI-side module that keeps the try/except and the stubs. Tests patch that module.

### 13.5 Smaller corrections
* **`__file__`:** six closure members build paths from it: `DOCS_DIR`, `GUIDES_DIR`, `SEED_GLOBE_DIR`,
  `SatRadGlobePanel`, `StormGlobeWindow`, `_meso_global_script`. Today `__file__` is the repo root's
  `frostbyte_gui.py`. Moved into `core/` or `gui/`, the same expression silently points one folder down.
  Re-base them on `fb_sources.ROOT` (or `fb_paths.BASE_DIR`, which honors `FROSTBYTE_HOME`).
* **Imports are flat.** Step 0.2's `from gui.fb_widgets import …` would fail. Source folders go on
  `sys.path` by name (`fb_sources.FOLDERS`), so it's `from fb_widgets import …` (GEMINI.md, "Layout facts").
* **"Zero-regression" is a result, not a property of a plan.** Say what the suite must show, and in what
  order.

### 13.6 Verdict
The grouping in 12.1 and the patched-globals census in 12.2 (with 13.1's recount) are usable. Before
execution, the plan needs:
1. module groups covering the full 226-name closure;
2. an order where each move ships with its test re-pointing;
3. the Qt-name, lane-gate and `__file__` fixes from 13.4 and 13.5.

These are all edits to Part 12, not new analysis.


---

## Part 14: Revised Phase 0 Plan — Transitive Closure, Atomic Move Slices & Guardrail Hardening (Gemini, 2026-09-25)

This revision incorporates the corrections and refinements established in Part 13:
1. **Transitive Closure Coverage**: Expands Phase 0 from the 156 directly-read names to the complete **226 module-level names (~10,400 LOC)** required so extracted modules have zero unresolved references back to `frostbyte_gui.py`.
2. **Atomic Slices & Test Re-Pointing**: Abandons the monolithic "move all then test" ordering in favor of **10 atomic slices**. In each slice, moving code, re-exporting, and re-pointing the tests it disconnects happen together, followed immediately by running that slice's test modules.
3. **Hardened Guardrails (from 13.4–13.5)**:
   - **Qt Dynamic Binding**: Moved code reads Qt classes via call-time attribute lookup on the module namespace (`QtCore.QTimer.singleShot`, `QtWidgets.QMessageBox.critical`, `QtWidgets.QFileDialog.getExistingDirectory`) rather than import-time bare names, so test monkeypatches always take effect.
   - **`gui/fb_lane_gate.py`**: Owns `_start_lane` and `_may_start_lane` while preserving their `try...except ImportError` fallback stubs and QProcessEnvironment handling. Tests monkeypatch `fb_lane_gate`.
   - **`__file__` Re-basing**: Replaces `os.path.dirname(__file__)` across the closure (`DOCS_DIR`, `GUIDES_DIR`, `SEED_GLOBE_DIR`, `SatRadGlobePanel`, `StormGlobeWindow`, `_meso_global_script`) with `fb_paths.BASE_DIR` / `fb_sources.ROOT`.
   - **Flat Import Compliance**: All imports follow the flat 12-folder layout (`from fb_widgets import _btn`, NOT `from gui.fb_widgets import _btn`).

---

### 14.1 Complete Transitive Closure Inventory (226 Names, ~10,400 LOC)

The transitive closure of all module-level names required by the Part 10 methods encompasses 226 names and 10,406 LOC. They are grouped into 11 target modules:

| Target Module | Role & Contents | Names | Exact LOC | Key Members |
| :--- | :--- | ---: | ---: | :--- |
| **`gui/fb_lane_gate.py`** | Lane runner stubs & cross-lane budget gate | 4 | 41 | `_start_lane`, `_may_start_lane`, `_wrap_command`, `_child_env` |
| **`gui/fb_widgets.py`** | UI controls, input builders, layouts, styling, themes | 36 | 898 | `_btn`, `_entry`, `_combo`, `_hrow`, `_caption`, `_bold`, `_switch`, `_section_header`, `_LazyCompleter`, `RangeSlider`, `PreviewLabel`, `_FrostBurst`, `C`, `PAD_*` |
| **`gui/fb_subwindows.py`** | Secondary windows, WebEngine bridges, product workers, panels | 23 | 7,225 | `SatRadGlobePanel`, `SpaceViewPanel`, `StormGlobeWindow`, `NexradSiteViewer`, `HtmlWindow`, `PointWindow`, `AirSigmetWindow`, `DamageGlobePanel`, `ZoomPanImage`, `PopsOut`, `make_web_view`, `ProductRenderWorker` |
| **`gui/fb_model_fan.py`** | Model fan rota timing, queue management, forecast commands, gap logic | 93 | 1,072 | `FAN_*`, `SUBH_*`, `US_OCONUS_*`, `WORLD_FCST_*`, `PARCEL_CMDS`, `GAP_WHY_*`, `_fan_idle`, `_fan_unpark`, `_fan_tree`, `us_sector_key` |
| **`gui/fb_nexrad_l2.py`** | NEXRAD Level 2 moments, tilts, analysis, linked panes | 18 | 313 | `NEXRAD_L2_*`, `_nexrad_l2`, `_nexrad_view`, `_NexradLinkedPane`, `_nexrad_motion_spec` |
| **`gui/fb_specialty_data.py`** | Domain freshness, basin slugs, airports, soundings, damage regions | 23 | 136 | `AIRSIG_FRESH_S`, `METAR_*`, `_BASIN_SLUGS`, `_SSTA_MODES`, `_airport_items`, `_damage_region_labels`, `CITY7_ENGINES` |
| **`gui/fb_globe_browse.py`** | 3D globe refresh intervals, watchdog deadlines, seed helpers | 16 | 99 | `GLOBE_REFRESH_S`, `GLOBE_BUILD_DEADLINE_S`, `seed_globe`, `is_seed_globe`, `_meso_global_script` |
| **`gui/fb_guides_data.py`** | User guides, tutorial PDFs, page enumerations | 6 | 55 | `GUIDES_DIR`, `SKEWT_GUIDE_PDF`, `RGB_GUIDES`, `BAND_GUIDES`, `_guide_pages`, `_guide_pdf` |
| **`gui/fb_utilities_data.py`** | NWS PILs, marine PILs, timezone choices | 3 | 35 | `_NWS_PILS`, `_MARINE_PILS`, `_TIMEZONE_CHOICES` |
| **`core/fb_paths.py`** | Central path authority for scratch, cache and asset roots | 4 | 5 | `PREVIEW_ROOT`, `PREVIEW_KEEP_DAYS`, `SEED_GLOBE_DIR`, `DOCS_DIR` |
| **`core/fb_scripts.py`** | Central script dispatch table and search synonyms | 2 | 511 | `SCRIPT_FILES`, `PLAIN_ENGLISH` |
| **`gui/fb_journal.py`** | Crash & diagnostic error recording wrapper | 1 | 12 | `_journal` (delegates to `fb_errlog.record`) |
| **`gui/tabs/shared_tab_helpers.py`** | Saved look presets definition | 1 | 1 | `SAVED_LOOKS` |
| **`gui/tabs/tab_settings.py`** | Application restart queue trigger | 1 | 3 | `_queue_restart` |
| **TOTAL** | | **226** | **10,406** | *(100% of closure accounted for, 0 unresolved dependencies)* |

---

### 14.2 Detailed Member Census by Target Module

#### 14.2.1 `gui/fb_lane_gate.py` (4 names, 41 LOC)
*Keeps fallback stubs so the GUI degrades gracefully if `fb_limits` is unavailable:*
- `_start_lane` (func, L152, 16 LOC) — Spawns lane child process with thread-pinning and env inheritance.
- `_may_start_lane` (func, L171, 3 LOC) — Cross-lane concurrency budget check.
- `_wrap_command` (func, L149, 3 LOC) — Systemd scope/cgroup wrapper.
- `_child_env` (func, L168, 3 LOC) — Process environment constructor.

#### 14.2.2 `gui/fb_widgets.py` (36 names, 898 LOC)
*UI construction primitives, custom widgets, and theme layout:*
- Functions (22): `_btn` (L11981, 24 LOC), `_entry` (L11968, 13 LOC), `_combo` (L11824, 15 LOC), `_hrow` (L11466, 24 LOC), `_caption` (L11899, 12 LOC), `_bold` (L11506, 17 LOC), `_switch` (L12029, 23 LOC), `_section_header` (L11545, 12 LOC), `_grouped_picker` (L11914, 54 LOC), `_set_valid` (L11575, 15 LOC), `_show_only_when` (L11862, 19 LOC), `_menu_btn` (L12005, 24 LOC), `_combo_code` (L11856, 6 LOC), `_code_combo` (L11839, 17 LOC), `_btn_grid` (L1107, 19 LOC), `_card_group` (L1126, 21 LOC), `_friendly_date` (L11590, 14 LOC), `_engine_choice` (L11798, 8 LOC), `_rule` (L751, 11 LOC), `_amp` (L11490, 14 LOC), `_parse_latlon` (L11619, 11 LOC), `_style_combo_popup` (L11806, 16 LOC), `_find_ffmpeg` (L12671, 10 LOC).
- Constants (9): `C` (L721, 11 LOC), `PAD_XS` (L743), `PAD_S` (L744), `PAD_M` (L745), `PAD_L` (L746), `CAPTION_MIN_W` (L11911), `_BRAND_FALLBACK` (L698), `_THEME` (L710).
- Classes (5): `_UiPolish` (L1015, 60 LOC), `_LazyCompleter` (L11632, 96 LOC), `RangeSlider` (L5411, 145 LOC), `PreviewLabel` (L5557, 59 LOC), `_FrostBurst` (L901, 112 LOC).

#### 14.2.3 `gui/fb_subwindows.py` (23 names, 7,225 LOC)
*Top-level window popouts, WebEngine containers, inspection panels, and workers:*
- Panel / Window Classes (14): `SatRadGlobePanel` (L9301, 1,970 LOC), `SpaceViewPanel` (L8452, 850 LOC), `StormGlobeWindow` (L7607, 721 LOC), `NexradSiteViewer` (L15782, 1,327 LOC), `ZoomPanImage` (L14830, 611 LOC), `PopsOut` (L6597, 327 LOC), `PointWindow` (L7195, 255 LOC), `HtmlWindow` (L6927, 166 LOC), `DamageGlobePanel` (L8328, 124 LOC), `AirSigmetWindow` (L7489, 118 LOC), `BathyMapPane` (L11358, 108 LOC), `ServedPageWindow` (L11271, 69 LOC), `StormTextWindow` (L7093, 102 LOC), `GuideDialog` (L5749, 101 LOC), `ManageBatchesDialog` (L14245, 120 LOC), `ProductBar` (L6524, 71 LOC).
- Functions & Workers (7): `make_web_view` (L6427, 44 LOC), `_fb_web_profile` (L512, 19 LOC), `web_page_for` (L6471, 23 LOC), `keep_to_output` (L6496, 26 LOC), `_blank_capture` (L7585, 20 LOC), `WebPageBridge` (L11340, 18 LOC), `ProductRenderWorker` (L5031, 38 LOC).

#### 14.2.4 `gui/fb_model_fan.py` (93 names, 1,072 LOC)
*Fan rota cadence, process hierarchy management, and model forecast command mappings:*
- Timing & Cadence Constants (14): `FAN_REFRESH_S` (L3675), `FAN_DEFAULT_REFRESH_S` (L3676), `FAN_BUILD_DEADLINE_S` (L3711), `FAN_FAIL_COOLDOWN_S` (L3715), `FAN_BEHIND_WAIT_S` (L3721), `FAN_CHUNK` (L3727), `FAN_CHUNK_LATER` (L3741), `FAN_MAX_FRAMES` (L4493), `FAN_SETTLE_S` (L4505), `FAN_CADENCE` (L4252), `FAN_PARK_MAX_S` (L3242), `FAN_RECENT_MAX` (L3417), `_FAN_RECENT_HOME` (L3418), `FAN_REFRESH_ARG` (L3680).
- Subh & Window Constants (5): `SUBH_FAN_CMDS` (L3748), `SUBH_STEP_MIN` (L3749), `SUBH_LAST_H` (L3750), `WINDOW_FLOOR` (L3799), `ANA_BUILD_DEADLINE_S` (L4509).
- Model Commands & Sectors (24): `US_OCONUS_SECTORS` (L4448), `US_OCONUS_MODELS` (L4460), `US_OCONUS_CAM` (L4466), `WORLD_FCST_MODELS` (L4477), `WORLD_FCST_SECTORS` (L4478), `WORLD_FCST_AU` (L4482), `FCST_FIRST_HOUR` (L4251), `HREF_PRODUCTS` (L4210), `SREF_PRODUCTS` (L4267), `PARCEL_CMDS` (L3826), `LAYER_CAPE_CMDS` (L3836), `CAM_IMAGERY_CMDS` (L3839), `HRRR_FIELD_CMDS` (L3841), `CEIL_CMDS` (L3853), `VIS_CMDS` (L3854), `CPRECIP_CMDS` (L3865), `GUST_CMDS` (L3875), `DUST_CMDS` (L3876), `ENS_SPREAD_CMDS` (L4185), `ENS_CAM_CMDS` (L4186), `ENS_MEMBER_CMDS` (L4191), `ENS_SPREAD_MODELS` (L4197), `ENS_MEMBER_MODELS` (L4199), `ENS_CAM_MODEL` (L4200), `HREF_MODEL` (L4209), `HREF_CMDS` (L4245), `SREF_MODEL` (L4266), `SREF_CMDS` (L4299), `BOXOLOGY_CMDS` (L2819), `USER_PRODUCT_MARK` (L243), `LOOP_FPS_MIN` (L4500), `LOOP_FPS_MAX` (L4500).
- Gap & Model Availability (7): `MODEL_CANNOT` (L4011), `FCST_MODEL_ORDER` (L4015), `GAP_WHY` (L4028), `GAP_WHY_DEFAULT` (L4057), `GAP_WHY_PAIR` (L4063), `model_can_draw` (L4161), `model_product_gap` (L4336).
- Process Tree & Rota Functions (30): `_fan_pid` (L2991), `_fan_model_of` (L2998), `_fan_tree` (L3091), `_fan_signal_under` (L3107), `_fan_is_aimed` (L2964), `_ana_click_in_flight` (L2978), `_fan_click_in_flight` (L2984), `_fan_clock_tick` (L3072), `_fan_release_parked` (L3117), `_fan_park` (L3154), `_fan_drop_parked` (L3212), `_fan_expire_parked` (L3245), `_fan_unpark` (L3263), `_fan_rewrite_fhr` (L3326), `_fan_leading_run` (L3343), `_fan_next_of` (L3361), `_fan_recent_path` (L3421), `_fan_recent` (L3431), `_fan_note_recent` (L3459), `_fan_card_model` (L3487), `_fan_is_blend` (L3496), `_fan_idle_queue` (L3506), `_fan_idle` (L3539), `_fan_cadence` (L3683), `_charts_click_in_flight` (L3574), `_charts_side` (L3583), `_ana_last_line` (L3590), `_ana_clock_tick` (L3601), `user_fcst_items` (L246), `user_fcst_args` (L257), `us_sector_key` (L4486), `fan_key` (L12078), `anim_frame_labels` (L12123), `encode_loop_mp4` (L12683), `_name_list` (L4328).

#### 14.2.5 `gui/fb_nexrad_l2.py` (18 names, 313 LOC)
*NEXRAD Level 2 moments, tilts, linked panes, and render wrappers:*
- Constants (5): `NEXRAD_L2_MOMENTS` (L15698), `NEXRAD_L2_TILTS` (L15701), `NEXRAD_L2_ANALYSIS` (L15706), `_NEXRAD_L2_FAMILY` (L15710), `_SAT_BIRD_TIPS` (L17109).
- Classes (1): `_NexradLinkedPane` (L15489, 185 LOC).
- Functions (12): `_nexrad_view` (L15443), `_nexrad_floor_of` (L15469), `_nexrad_save_view` (L15477), `_nexrad_frame_pixmap` (L15450), `_nexrad_l2_code` (L15716), `_nexrad_l2` (L15724), `_nexrad_motion_spec` (L15737), `_nexrad_xsect_moment` (L15753), `_nexrad_motion_key` (L15763), `_nexrad_render_jobs` (L15770), `_nexrad_pane_tag` (L15676), `_place_pane_tag` (L15688).

#### 14.2.6 `gui/fb_specialty_data.py` (23 names, 136 LOC)
*Specialty freshness thresholds, airport lists, soundings, and basin mappings:*
- Constants (13): `AIRSIG_FRESH_S` (L4543), `METAR_FRESH_S` (L4549), `METAR_MAX_IDS` (L4554), `METAR_NEW_IDS_SLACK` (L4558), `_BASIN_SLUGS` (L2825), `_SSTA_MODES` (L2826), `SPECIALTY_STORMS_FRESH_S` (L4537), `PREVIEW_RUN_STAMP` (L4575), `PLUME_MODELS` (L4310), `STORM_PRODUCT_STALE_S` (L4586), `CITY7_ENGINES` (L11788), `DAMAGE_GLOBE_FRESH_S` (L8286), `DAMAGE_REGIONS` (L8301).
- Functions (10): `_airport_items` (L11729), `_route_airport_items` (L11736), `_world_airport_items` (L11749), `_sounding_items` (L11761), `_read_remarks` (L7450), `_damage_region_labels` (L8317), `_damage_region_key` (L8321), `plume_command` (L4313), `_obs_kind_label` (L7464), `_fmt_u` (L7479).

#### 14.2.7 `gui/fb_globe_browse.py` (16 names, 99 LOC)
*3D globe intervals, seeds, and overlay refresh mechanisms:*
- Constants (8): `GLOBE_REFRESH_S` (L3652), `GLOBE_BUILD_DEADLINE_S` (L3661), `GLOBE_FAIL_COOLDOWN_S` (L4516), `GLOBE_FAIL_COOLDOWN_MAX_S` (L4517), `GLOBE_OVERLAY_REFRESH_S` (L4525), `STORM_GLOBE_FRESH_S` (L4531), `_INTERACTIVE_RE` (L4604), `_VIEWER_TITLE_RE` (L4607).
- Functions (8): `seed_globe` (L5647), `is_seed_globe` (L5656), `_meso_global_script` (L4988), `_lane_error` (L4994), `_reload_reskinned_panes` (L3617), `_resolve_interactive_pages` (L4670), `_PRODUCT_MODULES` (L5008), `_import_product` (L5011).

#### 14.2.8 `gui/fb_guides_data.py` (6 names, 55 LOC)
- Constants (4): `GUIDES_DIR` (L5619), `SKEWT_GUIDE_PDF` (L5678), `RGB_GUIDES` (L5704), `BAND_GUIDES` (L5729).
- Functions (2): `_guide_pages` (L5681), `_guide_pdf` (L5686).

#### 14.2.9 `gui/fb_utilities_data.py` (3 names, 35 LOC)
- Constants (3): `_NWS_PILS` (L2885), `_MARINE_PILS` (L2906), `_TIMEZONE_CHOICES` (L2920).

#### 14.2.10 `core/fb_paths.py` (4 names, 5 LOC)
- Constants (4): `PREVIEW_ROOT` (L2961), `PREVIEW_KEEP_DAYS` (L3647), `SEED_GLOBE_DIR` (L5643), `DOCS_DIR` (L5671).

#### 14.2.11 `core/fb_scripts.py` (2 names, 511 LOC)
- Constants (2): `SCRIPT_FILES` (L2477, 500 LOC), `PLAIN_ENGLISH` (L1922, 11 LOC).

#### 14.2.12 Infrastructure & Mixins (3 names)
- `_journal` (L291, 12 LOC) → `gui/fb_journal.py`
- `SAVED_LOOKS` (L2839, 1 LOC) → `gui/tabs/shared_tab_helpers.py`
- `_queue_restart` (L46243, 3 LOC) → `gui/tabs/tab_settings.py`

---

### 14.3 Hardened Guardrails & Implementation Standards

1. **Qt Dynamic Binding Resolution (Fixing 13.4)**:
   In all moved modules (`fb_widgets.py`, `fb_subwindows.py`, `fb_model_fan.py`, etc.), Qt classes are imported as modules and dereferenced at call time:
   ```python
   from PyQt6 import QtCore, QtWidgets
   
   # Correct: Dynamic attribute lookup catches test monkeypatches
   QtCore.QTimer.singleShot(ms, fn)
   QtWidgets.QMessageBox.critical(parent, title, text)
   QtWidgets.QFileDialog.getExistingDirectory(parent, caption, directory)
   ```
   *Never* execute `from PyQt6.QtCore import QTimer` inside moved code.

2. **`gui/fb_lane_gate.py` Wrapper (Fixing 13.4)**:
   The lane runner functions must maintain their fallback stubs:
   ```python
   # gui/fb_lane_gate.py
   try:
       from fb_limits import start_lane as _start_lane, may_start_lane as _may_start_lane
       from fb_limits import wrap_command as _wrap_command, child_env as _child_env
   except Exception:
       def _start_lane(proc, program, arguments=None, env=None, **_kw): ...
       def _may_start_lane(*_a, **_kw): return True
       def _wrap_command(cmd, **_kw): return list(cmd)
       def _child_env(base=None, **_kw): return dict(os.environ if base is None else base)
   ```
   All moved code and launcher runners call `fb_lane_gate._start_lane` and `fb_lane_gate._may_start_lane`.

3. **`__file__` Re-basing to `fb_paths.BASE_DIR` (Fixing 13.5)**:
   Every asset and script lookup expression using `__file__` is updated:
   - `GUIDES_DIR = os.path.join(fb_paths.BASE_DIR, "GUIDES")`
   - `DOCS_DIR = os.path.join(fb_paths.BASE_DIR, "docs")`
   - `SEED_GLOBE_DIR = os.path.join(fb_paths.BASE_DIR, "web", "globe_seeds")`
   - `_THEME_FILE = os.path.join(fb_paths.BASE_DIR, "frostbyte_theme.json")`
   - `_APP_ICON_DIR = os.path.join(fb_paths.BASE_DIR, "icons", "app")`
   - `SatRadGlobePanel`: `fb_paths.BASE_DIR / "engine" / ...`
   - `StormGlobeWindow`: `fb_paths.BASE_DIR / "web" / ...`
   - `_meso_global_script`: returns `os.path.join(fb_paths.BASE_DIR, "web", "fb_meso_global.py")`

4. **Flat Imports (Fixing 13.5)**:
   Because `fb_sources.FOLDERS` installs `core`, `gui`, `engine`, `web`, etc. onto `sys.path`, all inter-module imports are flat:
   `from fb_widgets import _btn` (NOT `from gui.fb_widgets import _btn`).

---

### 14.4 Atomic Phase 0 Slices & Coupled Test Migration

To eliminate the silent test disconnect hazard (where tests run with unpatched globals), each move slice ships **in the same commit** as re-pointing the tests it disconnects, verified by running that slice's specific test module.

```text
Slice 0.1: Paths & Journal    --> Re-point PREVIEW_ROOT & SEED_GLOBE_DIR tests --> Run path & lane tests
Slice 0.2: Lane Gate          --> Re-point _start_lane & _may_start_lane tests   --> Run lane tests
Slice 0.3: Scripts & Lookups  --> Re-point SCRIPT_FILES & GUIDES tests           --> Run packaging/gui tests
Slice 0.4: Widgets & Polish   --> Re-point QTimer/UiPolish tests                 --> Run widget/polish tests
Slice 0.5: Specialty Data     --> Re-point basin/metar tests                     --> Run feed tests
Slice 0.6: NEXRAD L2 Data     --> Re-point radar pane tests                      --> Run nexrad tests
Slice 0.7: Globe Browse       --> Re-point _meso_global_script tests             --> Run globe tests
Slice 0.8: Model Fan Rota     --> Re-point _fan_tree tests                       --> Run fan tests
Slice 0.9: Subwindows         --> Re-point StormGlobeWindow & dialog tests       --> Run subwindow tests
Slice 0.10: Verification      --> Run full test suite                            --> 239 passed baseline
```

#### Slice 0.1: Path Authority (`core/fb_paths.py`) & Journal (`gui/fb_journal.py`)
- **Code Moves**: Add `PREVIEW_ROOT`, `PREVIEW_KEEP_DAYS`, `SEED_GLOBE_DIR`, `DOCS_DIR` to `core/fb_paths.py`. Extract `_journal` to `gui/fb_journal.py`.
- **Re-exports on `frostbyte_gui.py`**:
  ```python
  import fb_paths
  PREVIEW_ROOT = fb_paths.PREVIEW_ROOT
  SEED_GLOBE_DIR = fb_paths.SEED_GLOBE_DIR
  import fb_journal
  _journal = fb_journal._journal
  ```
- **Tests Re-pointed**:
  - `PREVIEW_ROOT` (18 files): Update monkeypatches to `monkeypatch.setattr(fb_paths, "PREVIEW_ROOT", ...)` in `core/test_lane_limits.py`, `engine/test_fan_idle_fill.py`, `engine/test_fan_rota.py`, `gui/test_app_shell.py`, `gui/test_codmodels_host.py`, `gui/test_globe_in_tab.py`, `gui/test_globe_timebrowse.py`, `gui/test_interactive_button.py`, `gui/test_mapwin.py`, `gui/test_mapwin_shipped.py`, `gui/test_meso_products_layout.py`, `gui/test_product_bar.py`, `gui/test_run_companions.py`, `gui/test_sky_in_tab.py`, `rota/test_ana_rota.py`, `tropical/test_tropmodels_host.py`, `web/test_skewt_web.py`, `web/test_storm_globe_gui.py`.
  - `SEED_GLOBE_DIR` (4 files): Update to `monkeypatch.setattr(fb_paths, "SEED_GLOBE_DIR", ...)` in `gui/test_globe_in_tab.py`, `gui/test_globe_timebrowse.py`, `gui/test_mapwin.py`, `gui/test_mapwin_shipped.py`.
  - `_journal` (1 file): Update to `monkeypatch.setattr(fb_journal, "_journal", ...)` in `rota/test_ana_rota.py`.
- **Validation**: `.venv-1/bin/python3 -m pytest core/test_lane_limits.py gui/test_globe_timebrowse.py rota/test_ana_rota.py -q`

#### Slice 0.2: GUI Lane Gate (`gui/fb_lane_gate.py`)
- **Code Moves**: Extract `_start_lane`, `_may_start_lane`, `_wrap_command`, `_child_env` to `gui/fb_lane_gate.py`.
- **Re-exports on `frostbyte_gui.py`**:
  ```python
  import fb_lane_gate
  _start_lane = fb_lane_gate._start_lane
  _may_start_lane = fb_lane_gate._may_start_lane
  _wrap_command = fb_lane_gate._wrap_command
  _child_env = fb_lane_gate._child_env
  ```
- **Tests Re-pointed**:
  - `_may_start_lane` (9 files): Update to `monkeypatch.setattr(fb_lane_gate, "_may_start_lane", ...)` in `core/test_lane_limits.py`, `engine/test_fan_idle_fill.py`, `engine/test_fan_rota.py`, `gui/test_codmodels_host.py`, `gui/test_fan_pause.py`, `gui/test_fan_switch.py`, `gui/test_meso_products_layout.py`, `rota/test_ana_rota.py`, `tropical/test_tropmodels_host.py`.
  - `_start_lane` (7 files): Update to `monkeypatch.setattr(fb_lane_gate, "_start_lane", ...)` in `core/test_lane_limits.py`, `engine/test_fan_rota.py`, `engine/test_nexrad_panes.py`, `gui/test_codmodels_host.py`, `gui/test_mapwin_shipped.py`, `gui/test_meso_products_layout.py`, `web/test_satrad_loop_panel.py`.
- **Validation**: `.venv-1/bin/python3 -m pytest core/test_lane_limits.py engine/test_fan_rota.py gui/test_fan_pause.py -q`

#### Slice 0.3: Central Script Registry & Static Guides Lookups
- **Code Moves**: Extract `SCRIPT_FILES`, `PLAIN_ENGLISH` to `core/fb_scripts.py`. Extract `_NWS_PILS`, `_MARINE_PILS`, `_TIMEZONE_CHOICES` to `gui/fb_utilities_data.py`. Extract `GUIDES_DIR`, `SKEWT_GUIDE_PDF`, `RGB_GUIDES`, `BAND_GUIDES`, `_guide_pages`, `_guide_pdf` to `gui/fb_guides_data.py` (re-basing `GUIDES_DIR` on `fb_paths.BASE_DIR`).
- **Re-exports on `frostbyte_gui.py`**: Flat re-exports of all 11 names.
- **Validation**: `.venv-1/bin/python3 -m pytest gui/test_wx_text.py core/test_packaging.py -q`

#### Slice 0.4: UI Widget Primitives & Layout Builders (`gui/fb_widgets.py`)
- **Code Moves**: Extract 36 names (`_btn`, `_entry`, `_combo`, `_hrow`, `_caption`, `_bold`, `_switch`, `_section_header`, `_LazyCompleter`, `RangeSlider`, `PreviewLabel`, `_FrostBurst`, `C`, `PAD_*`, `_UiPolish`, etc.) to `gui/fb_widgets.py`. Ensure Qt calls dereference `QtCore.QTimer` and `QtCore.Qt` dynamically.
- **Re-exports on `frostbyte_gui.py`**: Flat re-exports of all 36 names.
- **Tests Re-pointed**: `gui/test_ui_polish.py` (test imports `_UiPolish` from `fb_widgets`).
- **Validation**: `.venv-1/bin/python3 -m pytest gui/test_ui_polish.py gui/test_interactive_button.py -q`

#### Slice 0.5: Specialty, Aviation, Marine & Tropical Data (`gui/fb_specialty_data.py`)
- **Code Moves**: Extract 23 names (`_BASIN_SLUGS`, `_SSTA_MODES`, `PLUME_MODELS`, `plume_command`, `SPECIALTY_STORMS_FRESH_S`, `AIRSIG_FRESH_S`, `METAR_*`, `PREVIEW_RUN_STAMP`, `STORM_PRODUCT_STALE_S`, `_airport_items`, `_damage_region_labels`, `CITY7_ENGINES`, `DAMAGE_REGIONS`, etc.) to `gui/fb_specialty_data.py`.
- **Re-exports on `frostbyte_gui.py`**: Flat re-exports of all 23 names.
- **Validation**: `.venv-1/bin/python3 -m pytest feeds/test_state_and_sites.py feeds/test_airsig_live.py tropical/test_basin_env.py -q`

#### Slice 0.6: NEXRAD Level 2 Helpers & Panes (`gui/fb_nexrad_l2.py`)
- **Code Moves**: Extract 18 names (`NEXRAD_L2_*`, `_nexrad_l2`, `_nexrad_view`, `_NexradLinkedPane`, `_nexrad_motion_spec`, etc.) to `gui/fb_nexrad_l2.py`.
- **Re-exports on `frostbyte_gui.py`**: Flat re-exports of all 18 names.
- **Validation**: `.venv-1/bin/python3 -m pytest engine/test_nexrad_rail.py engine/test_nexrad_panes.py engine/test_radar_nexrad.py -q`

#### Slice 0.7: 3D Globe Browsing & Seed Infrastructure (`gui/fb_globe_browse.py`)
- **Code Moves**: Extract 16 names (`GLOBE_REFRESH_S`, `GLOBE_BUILD_DEADLINE_S`, `seed_globe`, `is_seed_globe`, `_meso_global_script`, etc.) to `gui/fb_globe_browse.py`. Re-base `_meso_global_script` and `seed_globe` on `fb_paths.BASE_DIR`.
- **Re-exports on `frostbyte_gui.py`**: Flat re-exports of all 16 names.
- **Tests Re-pointed**: `gui/test_mapwin.py` (L2099: update `_meso_global_script` monkeypatch to `fb_globe_browse`).
- **Validation**: `.venv-1/bin/python3 -m pytest gui/test_meso_browse.py gui/test_globe_in_tab.py -q`

#### Slice 0.8: Model Forecast Fan Rota Engine (`gui/fb_model_fan.py`)
- **Code Moves**: Extract 93 names (`FAN_*`, `SUBH_*`, `US_OCONUS_*`, `WORLD_FCST_*`, `PARCEL_CMDS`, `GAP_WHY_*`, `_fan_idle`, `_fan_unpark`, `_fan_tree`, `us_sector_key`, etc.) to `gui/fb_model_fan.py`. Ensure calls to `fb_paths.PREVIEW_ROOT` and `fb_lane_gate._may_start_lane` dereference attributes at call time.
- **Re-exports on `frostbyte_gui.py`**: Flat re-exports of all 93 names.
- **Tests Re-pointed**:
  - `engine/test_fan_idle_fill.py` (L171: update `_fan_tree` monkeypatch to `fb_model_fan`).
  - `gui/test_fan_pause.py` (L101, L221: update `_fan_tree` monkeypatch to `fb_model_fan`).
- **Validation**: `.venv-1/bin/python3 -m pytest engine/test_fan_rota.py engine/test_fan_idle_fill.py gui/test_fan_pause.py gui/test_fan_switch.py -q`

#### Slice 0.9: Secondary Subwindows, WebEngine Panes & Dialogs (`gui/fb_subwindows.py`)
- **Code Moves**: Extract 23 names (~7,225 LOC: `SatRadGlobePanel`, `SpaceViewPanel`, `StormGlobeWindow`, `NexradSiteViewer`, `HtmlWindow`, `PointWindow`, `AirSigmetWindow`, `DamageGlobePanel`, `ZoomPanImage`, `PopsOut`, `make_web_view`, `ProductRenderWorker`, etc.) to `gui/fb_subwindows.py`.
- **Re-base `__file__`**: Update `SatRadGlobePanel` and `StormGlobeWindow` script paths to use `fb_paths.BASE_DIR`.
- **Qt Dynamic Binding**: Ensure all dialog and message calls use `QtWidgets.QMessageBox.critical` and `QtWidgets.QFileDialog.getExistingDirectory` dynamically.
- **Re-exports on `frostbyte_gui.py`**: Flat re-exports of all 23 names.
- **Tests Re-pointed**:
  - `web/test_storm_globe_gui.py` (update `StormGlobeWindow` method monkeypatches).
  - `tropical/test_trop_auto.py` (L651, L1036: ensure `QTimer` patch intercepts `QtCore.QTimer`).
- **Validation**: `.venv-1/bin/python3 -m pytest gui/test_mapwin.py gui/test_satrad_globe.py web/test_storm_globe_gui.py -q`

#### Slice 0.10: Full Test Suite Baseline Run
- **Execution**: Run the full test suite in sequence under resource constraints:
  ```bash
  systemd-run --user --scope -p MemoryMax=24G -p MemorySwapMax=0 scripts/run_tests_per_module.sh -j 1
  ```
- **Success Criterion**:
  - Exactly **239 modules passed**, 0 failed, 0 retried, and 0 exit 139 segfaults.
  - Zero files created in live user directories (`~/Documents/FrostByte`, `~/.cache/preview`).
  - Clean git diff with `frostbyte_gui.py` reduced by ~10,400 LOC and zero broken imports.

---

### 14.5 Verdict & Handoff to Phase 1

With Phase 0 specified down to individual slices, transitive closure members, and coupled test re-pointings:
1. No test will run against disconnected monkeypatches.
2. No code moved into `gui/` will suffer from `__file__` path drift or import-time Qt shadow traps.
3. Every moved method in the Part 10 tab controllers can import directly from its dedicated domain module using clean, flat imports.
4. Once Slice 0.10 passes cleanly, Phase 1 (extraction of `tab_preview.py`, `tab_guides.py`, `tab_state_maps.py`, and `tab_utilities.py`) can proceed with 100% mechanical predictability.

---

## Part 15: Review of Part 14 (Claude, 2026-09-25)

### 15.1 Coverage: checks out
All 231 names in 14.2 exist at `frostbyte_gui` module level (`LOOP_FPS_MIN, LOOP_FPS_MAX` are one tuple
assignment, line 4500). None is listed twice. A **scope-accurate** closure (a name counts only if it's not
bound locally, with `global` statements honored) finds the plan complete apart from 15.2 and 15.3.
*(A looser first pass that also walked into `try:` bodies reported "84 missing". That was noise:
locals such as `app`, `key`, `n` and names reached only through shadowed parameters. It isn't a finding.)*

### 15.2 Must fix: the web-profile singleton has to move as a unit
Part 14 moves `_fb_web_profile` to `fb_subwindows` and never mentions **`_FB_WEB_PROFILE`** or
**`_release_web_profile`**. `_fb_web_profile` stores the profile with `global _FB_WEB_PROFILE`. Once it
lives in `fb_subwindows`, that global is `fb_subwindows._FB_WEB_PROFILE`. `_release_web_profile`, which
stays in `frostbyte_gui` (called by `__main__` after `app.exec()` and by `conftest.pytest_unconfigure`),
would read **`frostbyte_gui._FB_WEB_PROFILE`, which is always `None`**. It would return `False` and release nothing.

That silently switches off the teardown-order fix behind Part 9's 8.3. GUI suites would go back to exiting
139 in `QWebEnginePage::setVisible` (`test_sky_in_tab` did it about one run in two before `a6fd0eb`), and the
app could crash at quit again. **Move `_FB_WEB_PROFILE`, `_fb_web_profile` and `_release_web_profile`
together** into one module, with `frostbyte_gui` re-exporting `_release_web_profile`. Slice 0.9 should prove
it: after building one view, `frostbyte_gui._release_web_profile()` returns `True`.

The same rule applies to any other function that writes a module global with `global X`: X moves with it,
and every other reader of X moves too or reads it through the new module.

### 15.3 Must fix: two slices depend on a later slice
A slice's new module can't import a module that doesn't exist yet, and it must not import `frostbyte_gui`:
* **`_engine_choice` (slice 0.4, `fb_widgets`) reads `CITY7_ENGINES` (slice 0.5, `fb_specialty_data`).**
  Put `_engine_choice` in slice 0.5, or `CITY7_ENGINES` in 0.4.
* **`_NexradLinkedPane` (slice 0.6, `fb_nexrad_l2`) calls `NexradSiteViewer._fmt_valid` (slice 0.9,
  `fb_subwindows`).** Move `_NexradLinkedPane` in slice 0.9, or lift `_fmt_valid` into a plain function in
  `fb_nexrad_l2`.

### 15.4 Should state: guarded optional imports travel with the code
Moved names read optional modules that `frostbyte_gui` imports inside `try:` with a fallback:
`HAVE_WEBENGINE`, `QWebEngineView`, `QWebEngineProfile`, `QWebChannel` (`SatRadGlobePanel`,
`SpaceViewPanel`, `BathyMapPane`, `ServedPageWindow`, `make_web_view`, `_fb_web_profile`), and `fb_airsig_live`,
`fb_ana_rota`, `fb_platform`, `fb_recipes`, `fb_user_products`, `fb_errlog`. Each new module has to repeat
the same guarded import and the same `None` fallback. A plain `import` turns a feature that degrades
gracefully into an import error that takes down the whole GUI on a stripped install.

### 15.5 Checked and fine
* `_journal` → `fb_journal`: the crash handler `test_app_exit` guards (`install_qt_excepthook`) uses
  `fb_errlog` directly and stays in the shell, so its `fb_errlog = None` patch still protects the real journal.
  The three `_journal` patches in `test_ana_rota` are already in slice 0.1.
* The 14.3 guardrails (Qt names read at call time, lane stubs kept, `__file__` re-based on `fb_paths.BASE_DIR`,
  flat imports) are the right ones.

### 15.6 Verdict
With 15.2 and 15.3 applied and 15.4 written into the standards, Phase 0 is **ready to implement**. Per the
workflow in `GEMINI.md`, Claude implements it: one slice per commit, with the targeted tests after each slice
and the full per-module suite after slices 0.4, 0.8 and 0.9 (the big ones), each run with FrostByte closed.

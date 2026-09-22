# Comprehensive Architectural Refactoring Audit: FrostByte Codebase (2026-09-22)

This document contains the complete architectural analysis, triage verdicts, decoupling seams, state coupling risks, and target directory/file trees for the major monolithic files across `/mnt/fast/frostbyte_project` (over **135,000 lines of Python code** in 12 files).

Per project instructions, this is strictly an **architectural assessment and structural plan**; no destination code or folders have been modified, created, or rewritten.

---

## Executive Monolith Summary

| Component / Monolith | Line Count | Architectural Role | Triage Verdict |
| :--- | :--- | :--- | :--- |
| **`frostbyte_gui.py`** | 43,331 | Main PyQt6 Desktop Application & Multi-Tab Shell | **Split into Package** (Top Priority) |
| **`weather_maps.py`** | 24,670 | Synoptic Analysis, Blending, Thermodynamics & Glass Styling | **Split into Package** (Top Priority) |
| **`sector_map.py`** | 13,838 | Interactive Satellite & Radar Dialogs, GraphicsViews & Loops | **Split into Package** |
| **`forecast_maps.py`** | 10,416 | Multi-Model NWP Forecast Ingestion & Blending Pipelines | **Split into Package** |
| **`sat.py`** | 9,568 | Geostationary Ingestion (ABI/AHI/SEVIRI), GLM & Calibration | **Split into Package** |
| **Tropical Cluster** (`tropical_{core,atl,epac,wpac}`) | 22,296 | Hurricane Tracking, Track Splines, Spaghetti & Intensity | **Consolidate & Unify** (Eliminates ~14k duplicate lines) |
| **`astro.py`** | 6,798 | Ephemeris Math, Planetary Disk Rendering & Sky Projections | **Split into Package** |
| **`tc_discussion.py`** | 4,059 | AI Storm Discussion (LLM Prompts, Vision Analysis & Cards) | **Split into Submodules** |
| **`fb_mapwin.py`** | 4,383 | Mesoanalysis Parameter Rail & Globe Web Bridge | **Split into Submodules** |
| **`state maps/` Boilerplate** (150+ files) | ~1,800 | 11-line per-state wrapper scripts | **Replace with Single Registry Runner** |

---

## 1. The Application Shell Monolith: `frostbyte_gui.py`

### 1. Quick Metrics
* **Total Line Count**: 43,331 lines (~2.16 MB).
* **Key External Dependencies**: `PyQt6` (`QtWidgets`, `QtCore`, `QtGui`, `sip`, optional `QtWebEngineWidgets`), `matplotlib` (`FigureCanvasQTAgg`, `patheffects`, `mcolors`), `PIL` (Image, ImageQt), `psutil`, `numpy`, `requests`, `subprocess`, `threading`, `queue`.
* **Primary Responsibilities**: Houses the global application shell (`WeatherLauncherApp(QMainWindow)`, lines 15,806–43,145 — alone over **27,300 lines**). Coordinates 8 primary tab builders, 25+ embedded dialogs, subprocess streaming (`ScriptRunner`, `ProductRenderWorker`), interactive inspection windows (`PointWindow`, `AirSigmetWindow`, `HtmlWindow`), background AI workers (`AiWorker`), and the slide preview deck (`ProductWindow`, `AnimPlayer`).

### 2. Triage Verdict
* **Verdict**: **SPLIT INTO DEDICATED PACKAGE (`frostbyte_gui/`)**.
* **Why**: At 43,300 lines in a single file, Python LSP indexing and static analysis regularly time out. Over 27,000 lines belong to one monolithic subclass (`WeatherLauncherApp`) where tab setup, subprocess execution, settings serialization, window geometry restoration, and plotting logic are tightly interwoven.

### 3. Seams & Boundaries
1. **Application Shell & Lifecycle (`app/`)**: Window creation, splash screen sync, `WA_DontShowOnScreen` handling, system tray, crash diagnostics (`fb_watchdog`), menu bars, and clean teardown.
2. **Subprocess & Job Execution (`jobs/`)**: `ScriptRunner`, `ProductRenderWorker`, `JobCard`, `AiWorker`, and process stream parsing (`PROGRESS`, `ANIM_*`).
3. **Tab Controllers (`tabs/`)**: Each of the 8 main tabs is self-contained:
   - `state_maps_tab.py`: State and county picker panels, hazard chips, SPC/WPC integration.
   - `mesoanalysis_tab.py`: Model browser, hour ladders, prefetch controls, and blend rotas.
   - `satrad_tab.py`: GOES/Himawari/Meteosat cards, NEXRAD dual-pol controls, WWA warnings.
   - `specialty_tab.py`: Tropical storms, damage LSRs, SNODAS snow, hydro, bathy, space weather, skew-t.
   - `preview_tab.py`: `ProductWindow`, slide deck, `AnimPlayer`, full-screen view.
   - `utilities_tab.py`: METAR/TAF, PIREP, NWS text AFD, buoy/ship marine tables, unit conversions.
   - `guides_tab.py`: PDF viewer and course index.
   - `settings_tab.py`: Config persistence, API keys, local LLM selection, and themes.
4. **Standalone Dialogs & Viewers (`dialogs/`)**: `CommandPalette`, `AddWatchDialog`, `ManageBatchesDialog`, `ServedPageWindow`, `PointWindow`.
5. **Custom UI Widgets & Polish (`widgets/`)**: `FitRow`, `_FrostBurst`, `_UiPolish`, `RangeSlider`, `ZoomPanImage`, `ElidedLabel`.

### 4. Coupling & Risks
* **Shared Widget State via Layout Paths**: The picker state engine (`_save_picker_state`) traverses widget hierarchies by their layout object names. Extracting tabs into separate widget classes must preserve child widget hierarchy names to prevent orphaning users' saved settings.
* **Owner References (`self._owner`)**: Subordinate dialogs and panels reach directly into `WeatherLauncherApp` via `self._owner._keep_globe_capture`, `_owner._flash_status`, etc. These should be refactored into typed signals or explicit controller interfaces.
* **Qt Event Filter Thread Safety**: `_UiPolish.eventFilter` intercepts C++ polish events. All item delegate mutations must remain deferred via `QTimer.singleShot(0, ...)` with `sip.isdeleted` guards to prevent segmentation faults.

### 5. Proposed Structure
```
frostbyte_gui/
├── __init__.py                     # Exposes main() and WeatherLauncherApp shim
├── main_window.py                  # WeatherLauncherApp shell (window chrome, ribbon, tabs container)
├── config.py                       # Settings persistence, config_dir, geometry save/restore
├── jobs/                           # Background execution
│   ├── runner.py                   # ScriptRunner, ProductRenderWorker
│   ├── cards.py                    # JobCard widget, progress/ETA formatting
│   └── ai_worker.py                # AiWorker QThread
├── widgets/                        # Reusable Qt components
│   ├── polish.py                   # _UiPolish, _FrostBurst
│   ├── layouts.py                  # FitRow layout engine
│   ├── sliders.py                  # RangeSlider
│   └── image_view.py               # ZoomPanImage, ElidedLabel
├── dialogs/                        # Standalone windows
│   ├── command_palette.py          # CommandPalette (Ctrl+K)
│   ├── watches.py                  # AddWatchDialog, ManageWatchesDialog
│   ├── batches.py                  # ManageBatchesDialog
│   └── inspectors.py               # PointWindow, AirSigmetWindow, HtmlWindow
├── deck/                           # Product output & preview
│   ├── product_window.py           # ProductWindow
│   └── anim_player.py              # AnimPlayer
└── tabs/                           # Dedicated tab implementations
    ├── base.py                     # BaseTabController
    ├── state_maps.py               # State Maps tab
    ├── mesoanalysis.py             # Mesoanalysis tab
    ├── satrad.py                   # Satellite & Radar tab
    ├── specialty.py                # Specialty Plots tab
    ├── preview.py                  # Preview tab
    ├── utilities.py                # Utilities & Converters tab
    ├── guides.py                   # Guides tab
    └── settings.py                 # Settings tab
```

---

## 2. The Synoptic Engine: `weather_maps.py` (24,670 lines)

### 1. Quick Metrics
* **Total Line Count**: 24,670 lines (~1.26 MB).
* **Key External Dependencies**: `cartopy` (`crs`, `feature`, `shapereader`), `matplotlib` (`Agg`, `pyplot`, `mcolors`, `patheffects`), `metpy` (`calc`, `plots`, `units`), `numpy`, `scipy` (`ndimage`, `interpolate`, `cKDTree`), `skimage` (`morphology.h_maxima`), `siphon` (`TDSCatalog`), `netCDF4`, `geopandas`, `shapely`.
* **Primary Responsibilities**: Real-time CONUS analysis; multi-sensor assimilation (RAP, HRRR, RTMA, GFS, METARs, NDBC buoys, NOAA MapServices REST vectors, GLM lightning); atmospheric parcel thermodynamics (Bolton 1980 CAPE/CIN/DCAPE); jet streak identification; "FrostByte Glass" cartography.

### 2. Triage Verdict
* **Verdict**: **SPLIT INTO DEDICATED PACKAGE (`weather_maps/`)**.
* **Why**: At ~25,000 lines, 10 downstream scripts (`forecast_maps.py`, `atl_weather_maps.py`, `epac_weather_maps.py`, etc.) import and mutate its globals. Ingestion, parcel thermodynamics, Cartopy transforms, UI styling, and multiprocessing are flattened together, making isolated unit testing impossible.

### 3. Seams & Boundaries
1. **Remote Ingestion (`ingestion/`)**: THREDDS NCSS scraper (`thredds.py`), AWC METAR CSV stream (`metar.py`), NDBC buoy client (`buoys.py`), NOAA IDP REST front/outlook vectors (`vectors.py`).
2. **Atmospheric Physics (`diagnostics/`)**: Vectorized parcel thermodynamics (`thermo.py`), frontogenesis & kinematic vorticity/shear (`kinematics.py`), hypsometric MSLP reduction (`hypsometry.py`), jet core classification & ITCZ tracing (`features.py`).
3. **Data Assimilation (`blending/`)**: Cressman-style surface observation nudging (`assimilation.py`), distance-weighted spatial model feathering (`model_blend.py`).
4. **FrostByte Glass Rendering (`rendering/`)**: Cartopy projection builders (`basemap.py`), glass frames & header banners (`theme.py`), colormap normalization (`colormaps.py`), contrast wind barbs & isobars (`primitives.py`).
5. **Product Pipelines (`products/`)**: Surface MSLP/temp/dewpoint/flight category (`surface.py`), standard upper-air levels 200–925 hPa (`upper_air.py`), specialty overlays (`specialty.py`).

### 4. Coupling & Risks
* **Mutable Global State (`wm.EXTENT`)**: `EXTENT` is a mutable module-level list modified in-place by `apply_sector()` and reset by downstream scripts (`wm.EXTENT[:] = ...`). Concurrency during multi-process rendering requires isolating extent into an explicit request context.
* **Global Matplotlib State**: Relies heavily on `plt.figure()`. Submodules must transition to explicit Figure/Axes references to prevent figure leaks during batch runs.
* **Downstream Regional Script Dependencies**: 9 external scripts import `weather_maps as wm`. A root compatibility shim `weather_maps.py` must re-export all legacy functions and map `EXTENT` accessors.

### 5. Proposed Structure
```
weather_maps/
├── __init__.py                     # Backward-compatible facade re-exporting all legacy symbols
├── cli.py                          # CLI argument parsing, sector resolution, animations
├── context.py                      # Request context: Extent, AnalysisDateTime, OutputDir
├── ingestion/                      # Remote data acquisition
│   ├── thredds.py                  # NCSS client, catalog scraper
│   ├── metar.py                    # AWC METAR parser
│   ├── buoys.py                    # NDBC marine buoy parser
│   └── noaa_vectors.py             # SPC outlooks, WPC fronts, ERO mapserver REST
├── diagnostics/                    # Atmospheric mathematics
│   ├── thermo.py                   # Bolton parcel integration, CAPE, CIN, DCAPE
│   ├── kinematics.py               # Vorticity, convergence, bulk shear, SRH, TFP
│   ├── hypsometry.py               # Terrain-adjusted MSLP reduction
│   └── features.py                 # Jet classification (AJ/PFJ/STJ), ITCZ tracing
├── blending/                       # Assimilation & interpolation
│   ├── assimilation.py             # Cressman observation nudging
│   └── model_blend.py              # Multi-tier RAP/HRRR/RTMA/GFS feathering
├── rendering/                      # Visual presentation
│   ├── theme.py                    # Glass panels, banners, tray boxes
│   ├── colormaps.py                # Normalized ramps (temperature, dewpoint, smoke)
│   ├── basemap.py                  # Cartopy features, roads, city labels
│   └── primitives.py               # Isobars, isotherms, contrast barbs, station models
└── products/                       # Concrete product pipelines
    ├── surface.py                  # MSLP, 2m temp, dewpoint, winds, flight category
    ├── upper_air.py                # 200/250/300/500/700/850/925 hPa isobaric maps
    └── specialty.py                # GLM lightning density, HRRR smoke, SPC outlooks
```

---

## 3. The Interactive Cartography Monolith: `sector_map.py` & `fb_mapwin.py`

### 1. Quick Metrics
* **Total Line Count**: `sector_map.py` (13,838 lines) + `fb_mapwin.py` (4,383 lines) = **18,221 lines**.
* **Key External Dependencies**: `PyQt6` (`QtWidgets`, `QtGui`, `QtCore`), `cartopy`, `matplotlib`, `numpy`, `PIL`, `s3fs`, `boto3`, `requests`.
* **Primary Responsibilities**: Interactive multi-projection map dialogs and embedded tab panels. Implements custom `QGraphicsView` pan/zoom canvases, rubber-band coordinate bounding, COD Nexlab-style animation loops (`MapPlayerControls`), S3 floater detection, RainViewer mosaic streaming, and the Mesoanalysis parameter rail (`MesoPanel`).

### 2. Triage Verdict
* **Verdict**: **SPLIT INTO COHESIVE MAPPING PACKAGE (`frostbyte_map/`)**.
* **Why**: `_BaseMapDialog` in `sector_map.py` spans over **4,700 lines**, conflating shapefile loading, Web Mercator projection transformations, canvas painting, mouse event handling, and remote S3 floater polling.

### 3. Seams & Boundaries
1. **Interactive Canvas & Primitives (`canvas/`)**: `SectorMapView(QGraphicsView)`, rubber-band drag boxes, coordinate projection transformations (`proj_transform.py`), and `QGraphicsItem` primitives (`SectorBoxItem`, `StationDotItem`, `MesoFootprintItem`).
2. **Loop Controls & Scrubbing (`player/`)**: `MapPlayerControls`, frame slider scrubbing, play/pause timers, stride stepping, and live timestamp readouts.
3. **Imagery Fetching & Multi-Frame Caching (`imagery/`)**: `_MapImageryMixin`, RAMMB SLIDER tile walker, RainViewer radar compositor, and in-memory frame cache.
4. **Base & Concrete Map Dialogs (`dialogs/`)**: Decouple `_BaseMapDialog` into a lean base class, with specialized subclasses:
   - `sat_dialog.py`: SatSectorMapDialog (floater tracking, pass panel).
   - `radar_dialog.py`: RadarMapDialog (NEXRAD sites, WWA alert polygons).
   - `specialized.py`: `StationMapDialog`, `NexradSiteMapDialog`, `HydroMapDialog`.
5. **Embedded Tab Panels (`panels/`)**: `_EmbeddedMixin`, `SatSectorMapPanel`, `RadarMapPanel`, and `MesoPanel` (from `fb_mapwin.py`).

### 4. Coupling & Risks
* **C++ Deleted Object Signals**: Background threads (`_start_meso_fetch`) must strictly guard signal emissions with `getattr(self, "_alive", False)` and exception catches to avoid crashes when dialogs are closed during network fetches.
* **Dual Keeper Protocol**: As resolved in our earlier bug fix, `MesoPanel` must preserve compatibility for both `_keep_globe_capture(pm, label, where)` and `_keep_globe_print(bundle, label, where)`.

### 5. Proposed Structure
```
frostbyte_map/
├── __init__.py                     # Re-exports SectorMapView, dialogs, and panels
├── canvas/
│   ├── view.py                     # SectorMapView (pan, zoom, mouse coordinates)
│   ├── items.py                    # SectorBoxItem, StationDotItem, MesoFootprintItem
│   └── projections.py              # Map projection warps (EPSG:4326 <-> WebMercator)
├── player/
│   └── controls.py                 # MapPlayerControls (play, scrub, stride, speed)
├── imagery/
│   ├── mixin.py                    # _MapImageryMixin
│   ├── slider_fetch.py             # RAMMB SLIDER satellite tile retrieval
│   └── radar_fetch.py              # RainViewer composite radar mosaic retrieval
├── dialogs/
│   ├── base.py                     # _BaseMapDialog
│   ├── sat_map.py                  # SatSectorMapDialog
│   ├── radar_map.py                # RadarMapDialog
│   └── station_map.py              # StationMapDialog, NexradSiteMapDialog, HydroMapDialog
└── panels/
    ├── embedded.py                 # _EmbeddedMixin
    ├── sat_panel.py                # SatSectorMapPanel
    ├── radar_panel.py              # RadarMapPanel
    └── meso_panel.py               # MesoPanel (extracted from fb_mapwin.py)
```

---

## 4. The NWP Forecast Monolith: `forecast_maps.py` (10,416 lines)

### 1. Quick Metrics
* **Total Line Count**: 10,416 lines (~504 KB).
* **Key External Dependencies**: Direct reliance on `weather_maps as wm` (>250 calls), `eccodes` / `pygrib`, `netCDF4`, `siphon`, `numpy`, `scipy`, `matplotlib`, `cartopy`.
* **Primary Responsibilities**: Ingestion of multi-model NWP runs (GFS, NAM, NAM3k, HRRR, ECMWF, RRFS, ICON) across F000–F384; the "FrostByte Blend" composite engine; algorithmic front synthesis (Hewson 1998 baroclinic detection); winter snowfall integration (10:1 and Kuchera ratios).

### 2. Triage Verdict
* **Verdict**: **SPLIT INTO DEDICATED PACKAGE (`forecast_maps/`)**.
* **Why**: 10,400 lines mixes binary GRIB2 decoders, meteorological front physics, winter accumulation formulas, 7 disparate model web adapters, and CLI animation loops. Low-level GRIB downloading code is currently duplicated between `weather_maps` and `forecast_maps` due to circular import restrictions.

### 3. Seams & Boundaries
1. **Model Ingestion Adapters (`models/`)**: Standard interface `ForecastModelAdapter`:
   - `gfs.py`, `nam.py`, `nam_nest.py`, `hrrr.py`, `ecmwf.py`, `rrfs.py`, `icon.py`.
2. **GRIB & NCSS Decoders (`io/`)**: In-memory `netCDF4.Dataset` stream parsing (`ncss.py`), `eccodes` GRIB2 message decoding (`grib.py`), NOMADS CGI filter querying (`nomads.py`).
3. **Scientific Forecast Diagnostics (`diagnostics/`)**:
   - `front_synthesis.py`: Algorithmic Hewson front locator (TFP zero-crossings and $\theta_e$ advection).
   - `precip_accums.py`: Bucket differencing and step accumulations.
   - `winter_wx.py`: Profile-integrated Kuchera snowfall ratio, 10:1 snow, freezing rain accumulation.
4. **Forecast Blending (`blending/`)**: `blend_tier.py`: Feathering high-resolution CAMs (RRFS/HRRR) over global GFS base runs.
5. **Product Renderers (`products/`)**: Surface forecast maps, upper-air forecast levels, precipitation/reflectivity, winter weather.

### 4. Coupling & Risks
* **Tight Coupling to `weather_maps`**: `forecast_maps.py` currently monkey-patches `wm.fetch_upper_air_model` and directly mutates `wm.EXTENT` and `wm.RUN_STAMP_HOOK`. Decoupling `weather_maps` into clean libraries resolves this friction.
* **GRIB In-Memory Decoding Thread Safety**: `eccodes` and `netCDF4` C-libraries are not thread-safe. Model fetching and decoding must run inside process-based worker pools.

### 5. Proposed Structure
```
forecast_maps/
├── __init__.py                     # Exposes main forecast entry points
├── cli.py                          # Argument parsing, --fhr, --run
├── runner.py                       # Process worker pool, animation encoding
├── io/
│   ├── grib.py                     # eccodes/pygrib decoder
│   ├── nomads.py                   # NOMADS CGI grib-filter queries
│   └── ncss.py                     # netCDF4 stream parser
├── models/                         # Concrete model adapters
│   ├── base.py                     # ForecastModelAdapter ABC
│   ├── gfs.py                      # GFS 0.25° adapter
│   ├── nam.py                      # NAM 12 km adapter
│   ├── nam_nest.py                 # NAM 3 km Nest adapter
│   ├── hrrr.py                     # HRRR 2.5 km adapter
│   ├── ecmwf.py                    # ECMWF IFS Open Data adapter
│   └── rrfs.py                     # RRFS 3 km / 2.5 km adapter
├── diagnostics/
│   ├── front_synthesis.py          # Hewson 1998 algorithmic front synthesis
│   ├── precip_accums.py            # QPF bucket differencing
│   ├── winter_wx.py                # 10:1, Kuchera ratio snowfall, freezing rain
│   └── cam_imagery.py              # Simulated reflectivity & simulated IR/WV
├── blending/
│   └── blend_tier.py               # FrostByte Blend CAM tier feathering
└── products/
    ├── surface.py                  # Forecast MSLP, temps, winds, fronts
    ├── upper_air.py                # Forecast isobaric heights, winds, vorticity
    ├── precip.py                   # QPF accumulation maps & simulated radar
    └── winter.py                   # Snowfall, ice accumulation, snow depth
```

---

## 5. The Remote Sensing Monolith: `sat.py` (9,568 lines)

### 1. Quick Metrics
* **Total Line Count**: 9,568 lines (~514 KB).
* **Key External Dependencies**: `s3fs` (`boto3`/`botocore`), `xarray`, `netCDF4`, `pyproj`, `cartopy`, `matplotlib`, `PIL`, `scipy`, `multiprocessing`, `ffmpeg`.
* **Primary Responsibilities**: Ingestion of GOES ABI, Himawari AHI, and EUMETSAT SEVIRI data; dual-bird CONUS composite mosaicing; physical radiometry (Planck inversion, solar zenith $\mu_0$ angle, Dvorak BD enhancement); multi-band RGB compositing; time-windowed GLM lightning; multi-process MP4 animation.

### 2. Triage Verdict
* **Verdict**: **SPLIT INTO DEDICATED PACKAGE (`frostbyte_sat/`)**.
* **Why**: Combines low-level AWS S3 chunk streaming, EUMETSAT Data Tailor REST API throttling, raw Planck radiometry, Highway shapefile loading, and GLM processing into one 9,500-line file.

### 3. Seams & Boundaries
1. **Remote Ingestion Providers (`providers/`)**: `goes.py` (AWS S3 ABI buckets), `himawari.py` (S3 ISatSS & CIRA SLIDER tiles), `eumetsat.py` (Data Tailor REST API with $\le 3$ active job throttling), `rammb.py` (floater retrieval).
2. **Calibration & Radiometry (`calibration.py`)**: SEVIRI Planck brightness temperature inversion, full-disk solar zenith angle ($\mu_0$) grids, reflectance conversions, Dvorak BD lookup curves. Pure NumPy math with zero graphics dependencies.
3. **RGB Compositing (`rgb_recipes.py`)**: Channel normalized array algebra (Day Cloud Phase, Night Microphysics, Vis+IR Sandwich, Dust, Airmass).
4. **Geostationary Coordinate Geometry (`projections.py`)**: Coordinate transformations, sweep parameters (`sweep='x'` for GOES vs. `sweep='y'` for SEVIRI/AHI), crop bounding, and antimeridian unwrapping.
5. **Overlays (`overlays/`)**: `glm.py` (GLM S3 retrieval, 300s windowing, age colorization), `roads.py` (highways and Interstate shields), `gazetteer.py` (city labels).

### 4. Coupling & Risks
* **`s3fs` Event Loop Deadlock**: `s3fs.S3FileSystem(anon=True)` maintains a process-level event loop. In multi-process animation rendering, using standard `fork` on Linux causes immediate deadlocks; `multiprocessing.get_context("spawn")` must be strictly enforced.
* **`netCDF4` Thread Safety**: NetCDF4/HDF5 C-libraries are not thread-safe. Thread pools opening NetCDF files cause segmentation faults. Parallel I/O must remain process-isolated.

### 5. Proposed Structure
```
frostbyte_sat/
├── __init__.py                     # Re-exports sat() and sat_animate()
├── cli.py                          # Argparse CLI, exit codes
├── animation.py                    # ProcessPoolExecutor, BLAS pinning, ffmpeg
├── floater.py                      # Floater resolution, dead reckoning (dr_advance)
├── projections.py                  # Geostationary coordinate geometry & sweep parameters
├── calibration.py                  # Planck BT, solar zenith mu0, Dvorak BD curve
├── rgb_recipes.py                  # Standardized RGB composite channel arithmetic
├── providers/
│   ├── base.py                     # BaseSatelliteProvider
│   ├── goes.py                     # AWS S3 GOES ABI & dual-bird mosaic
│   ├── himawari.py                 # AWS S3 ISatSS & CIRA SLIDER tiles
│   ├── eumetsat.py                 # Data Tailor API, rate-limiting, slot cache
│   └── rammb.py                    # RAMMB TC floater fetcher
└── overlays/
    ├── glm.py                      # GLM flash S3 fetch & age binning
    ├── radar.py                    # NOAA MRMS composite blend
    ├── roads.py                    # Highway vectors & interstate shields
    └── gazetteer.py                # City labeling & population filtering
```

---

## 6. The Tropical Cluster Monolith: `tropical_{core,atl,epac,wpac}` & `tc_discussion.py`

### 1. Quick Metrics
* **Total Line Count**:
  - `tropical_atl.py`: 5,804 lines
  - `tropical_epac.py`: 5,962 lines
  - `tropical_wpac.py`: 7,523 lines
  - `tropical_core.py`: 3,007 lines
  - `tc_discussion.py`: 4,059 lines
  - **Total**: **26,355 lines** across 5 files.
* **Key External Dependencies**: `requests`, `aiohttp`, `pandas`, `numpy`, `matplotlib`, `cartopy`, `shapely` (`STRtree`), `scipy`, `netCDF4`, `PIL`, `fb_llm`.
* **Primary Responsibilities**: Complete tropical cyclone tracking, advisory ingestion (NHC TCP/TCM and JTWC text bulletins), ATCF a/b-deck parsing, model consensus calculations, cone of uncertainty generation, wind radii contouring, and AI-generated forecast discussions.

### 2. Triage Verdict
* **Verdict**: **CONSOLIDATE INTO UNIFIED PACKAGE (`tropical/`) & REFACTOR `tc_discussion/`**.
* **Why (Highest ROI Refactoring in the Project)**:
  - **14,000+ Duplicate Lines**: `tropical_atl.py`, `tropical_epac.py`, and `tropical_wpac.py` each contain copy-pasted ~2,000-line `create_plot` functions, ~500-line `create_intensity_plot` functions, and ~600-line spaghetti orchestrators.
  - `tropical_wpac.py` was never connected to `tropical_core.py` and maintains its own copy of the core utility library.
  - Unifying the basin engines will immediately eliminate ~14,000 redundant lines and halt ongoing code drift between basins.

### 3. Seams & Boundaries
1. **Basin Configuration vs. Unified Engine**:
   - Parameterize basin differences into a `BasinConfig` dataclass:
     - Error tables: `TRACK_ERROR_NM` (NHC Atlantic vs. NHC East Pacific vs. JTWC climo).
     - Geographic gazetteer: `GEO_LABELS`, regional bounds, landmarks.
     - Satellite background provider: GOES-East vs. GOES-West vs. Himawari.
     - Issuing agency: NHC (Miami) vs. CPHC (Honolulu) vs. JTWC (Pearl Harbor).
     - Wind-pressure equations: Dvorak Atlantic vs. Atkinson-Holliday (WPAC).
2. **Unified Renderers**:
   - `TropicalEngine.render_track_map(...)` (replaces 3x duplicate `create_plot`).
   - `IntensityPlotter.render_intensity(...)` (replaces 3x duplicate `create_intensity_plot`).
3. **Advisory & Guidance Parsers (`parsers/`)**: `atcf.py` (a/b-decks), `nhc_bulletin.py` (TCP/TCM prose), `jtwc_bulletin.py` (JTWC warning prose), `kmz.py` (official cones).
4. **AI Discussion Seams (`tc_discussion/`)**:
   - `vision/`: NRL microwave pass extraction and CIRA SLIDER IR/WV floater vision analysis.
   - `env_diagnostics.py`: GFS GRIB subsetting, annulus mean calculations (shear, SST, mid-level RH, steering flow).
   - `generator.py`: Prompt formulation and `fb_llm` completion.
   - `renderers/`: Matplotlib discussion card graphic, text pack, and social pack.

### 4. Coupling & Risks
* **JTWC Missing `OFCL` in a-decks**: Unlike NHC, JTWC does not include official forecast tracks in automated a-decks; they reside strictly in human-written warning text. The parser must retain specialized JTWC text extraction.
* **180° Dateline Discontinuities**: Western and Central Pacific storms cross the 180° antimeridian. Unwrapping algorithms (`_unwrap_lons_to_ref`) must be strictly preserved to prevent horizontal streak artifacts.
* **Circular Import (`sat.py` $\leftrightarrow$ `tropical_wpac.py`)**: `sat.py` dynamically imports `from tropical_wpac import draw_geo_labels`. Moving labels to `tropical.config` cleanly severs this circularity.

### 5. Proposed Structure
```
tropical/
├── __init__.py                     # Unified TropicalEngine API
├── config.py                       # BasinConfig dataclass & registries (ATL, EPAC, CPAC, WPAC, NIO, SH)
├── engine.py                       # Unified TropicalEngine (replaces 3x duplicate create_plot)
├── intensity.py                    # Unified IntensityPlotter (replaces 3x duplicate create_intensity_plot)
├── consensus.py                    # Consensus forecast math, spread scope
├── wind_radii.py                   # Willoughby & Rahn profile, quadrant nesting
├── parsers/
│   ├── atcf.py                     # a-deck and b-deck parsing & deduplication
│   ├── nhc_bulletin.py             # NHC TCP, TCM text bulletins
│   ├── jtwc_bulletin.py            # JTWC warning prose parser
│   └── kmz.py                      # KMZ cone polygon parser
├── fetchers/
│   ├── models.py                   # NOMADS HAFS nests, GFS tracker, COAMPS-TC
│   ├── ocean.py                    # RTOFS ocean currents cache, ECMWF wave
│   └── background.py               # Satellite background fetchers
└── marine.py                       # Marine Key Messages visualization

tc_discussion/
├── __init__.py
├── cli.py                          # CLI interface, argument parser
├── gather.py                       # ATCF decks, spliced a-decks, SHIPS diagnostics
├── env_diagnostics.py              # GFS GRIB subsetting, annulus sampling (shear, SST, RH)
├── vision/
│   ├── microwave.py                # NRL tcweb pass identification & vision LLM call
│   └── infrared.py                 # CIRA SLIDER IR/WV floater crop & vision LLM call
├── generator.py                    # Prompt construction & fb_llm completion
└── renderers/
    ├── card.py                     # Discussion graphic card PNG (Matplotlib)
    ├── text.py                     # Sectioned markdown/text and bundle JSON exporter
    └── social.py                   # X/Twitter thread packager

# Backward-compatibility shims (zero breaking changes for existing scripts/GUI):
├── tropical_atl.py                 # Lightweight 30-line shim -> TropicalEngine(BasinConfig.ATLANTIC)
├── tropical_epac.py                # Lightweight 30-line shim -> TropicalEngine(BasinConfig.EAST_PACIFIC)
├── tropical_wpac.py                # Lightweight 30-line shim -> TropicalEngine(BasinConfig.WEST_PACIFIC)
└── tropical_core.py                # Re-exports common utilities from tropical/
```

---

## 7. The Ephemeris & Night Sky Monolith: `astro.py` (6,798 lines)

### 1. Quick Metrics
* **Total Line Count**: 6,798 lines (~314 KB).
* **Key External Dependencies**: `numpy`, `matplotlib`, `PIL`, `scipy`, `requests`.
* **Primary Responsibilities**: Complete procedural astronomical calculation and visualization engine: celestial ephemeris, twilight calculations, star catalog rendering, procedural lunar surface synthesis, solar corona texture sampling, planetary disk drawing, and interactive sky chart projection. Contains **zero classes** (pure procedural script with over 120 functions).

### 2. Triage Verdict
* **Verdict**: **SPLIT INTO DEDICATED PACKAGE (`frostbyte_astro/`)**.
* **Why**: Combines pure mathematical orbital ephemeris, procedural texture synthesis, image sampling, and Matplotlib interactive sky projections in a single 6,800-line script.

### 3. Seams & Boundaries
1. **Orbital Mechanics & Ephemeris (`ephemeris/`)**: Solar/lunar positions, twilight equations (`twilight_figure_bg`), planet coordinates, moon illumination phase calculation.
2. **Procedural & Texture Synthesis (`textures/`)**: Lunar basis synthesis (`_make_lunar_basis`, `_lunar_texture`), solar surface synthesis (`_sun_surface`), solar corona sampling (`_corona_map`).
3. **Cartographic Sky Projections (`projection/`)**: Stereographic/zenith sky projection, star magnitude-to-alpha mappings, constellation line rendering.
4. **Rendering & Interactive Tooltips (`rendering/`)**: Glass headers (`draw_glass_astro_header`), hover tooltips (`attach_hover_tooltips`), planetary disk markers (`planet_marker_size`).

### 4. Proposed Structure
```
frostbyte_astro/
├── __init__.py                     # Re-exports top-level generate_sky_map()
├── cli.py                          # CLI options, observer coordinates, date/time
├── ephemeris/
│   ├── solar.py                    # Solar position, dusk/dawn, twilight calculations
│   ├── lunar.py                    # Lunar position, phase angles, illumination
│   └── planetary.py                # Planetary orbits, angular diameters, magnitudes
├── textures/
│   ├── moon.py                     # Procedural lunar basis & texture sampling
│   ├── sun.py                      # Solar disc & corona map sampling
│   └── stars.py                    # Star color, magnitude scaling, alpha curves
├── projection/
│   └── sky_chart.py                # Stereographic dome projection, horizon sizing
└── rendering/
    ├── glass.py                    # FrostByte glass panels, headers, gel bars
    └── interactive.py              # Figure scroll viewer, hover tooltips
```

---

## 8. Repetitive Wrapper Scripts: `state maps/` (150+ files)

### 1. Quick Metrics
* **Total Line Count**: ~1,800 lines across 150+ files.
* **Pattern**: Scripts such as `al_ceil.py`, `ga_ceil.py`, `tx_spc.py`, `ca_wpc.py` are **11-line boilerplate wrappers**:
  ```python
  from state_ceil import generate_state_ceil
  if __name__ == "__main__":
      generate_state_ceil("al")
  ```

### 2. Triage Verdict
* **Verdict**: **CONSOLIDATE INTO DYNAMIC RUNNER (`state_runner.py`)**.
* **Why**: 150 individual files clutter the repository, pollute test collection, and create unnecessary packaging overhead.

### 3. Proposed Resolution
* Replace the 150 static files with a single generic dispatcher:
  ```bash
  python -m state_maps.cli --state al --product ceil
  ```
* Retain backward compatibility via a dynamic `__getattr__` module shim or lightweight generated entry points if external shell scripts require direct script execution.

---

## Architectural Refactoring Roadmap (Recommended Phasing)

```
Phase 1: Foundation & Test Harness Isolation (Completed in current session)
  ├── conftest.py isolated FROSTBYTE_CONFIG_DIR & FROSTBYTE_CACHE
  └── Automated test suite running in hermetic sandboxes

Phase 2: Tropical Cluster Consolidation (Highest ROI: eliminates ~14k lines)
  ├── Create tropical/ package with BasinConfig dataclass
  ├── Extract unified TropicalEngine and IntensityPlotter
  └── Turn tropical_atl, tropical_epac, tropical_wpac into backward-compatible 30-line shims

Phase 3: Atmospheric Physics & Cartography Separation (weather_maps & forecast_maps)
  ├── Extract diagnostics/ (thermodynamics, kinematics, front synthesis) into pure math modules
  ├── Extract rendering/ (glass theme, colormaps, Cartopy basemaps)
  ├── Extract models/ adapters for GFS, NAM, HRRR, ECMWF, RRFS
  └── Maintain weather_maps.py and forecast_maps.py compatibility facades

Phase 4: Remote Sensing & Mapping Engine Decomposition
  ├── Extract frostbyte_sat/ (providers, calibration, GLM overlays)
  └── Extract frostbyte_map/ (canvas, loop controls, base dialogs, MesoPanel)

Phase 5: Application Shell Decomposition (frostbyte_gui.py)
  ├── Extract jobs/, dialogs/, and widgets/
  └── Extract 8 tab controllers into individual modules under frostbyte_gui/tabs/
```

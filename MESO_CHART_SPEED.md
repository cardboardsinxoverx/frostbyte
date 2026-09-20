# Mesoanalysis Charts speed (living notes)

Evan asked Grok (2026-09-20) to keep pushing Charts › Products › Analysis and
Forecast load times without undoing Claude's 0590d77 work, and to keep this
file current because free-mode sessions die mid-task.

Python: `/mnt/fast/frostbyte_project/.venv-1/bin/python3`
Branch: `installer-build` (ahead of origin; do not touch other sessions'
uncommitted files: `frostbyte_gui.py`, `fb_meso_global.py`, `fb_climo.py`, …)

## Already in (Claude, 0590d77 — do not regress)

- `fb_ncss_cache.py`: analysis NCSS replies + latest-run memo on disk
- RRFS: parallel byte ranges + worked-tier npz
- RTMA: server `horizStride=3` (bit-identical blend)
- `fb_geoclip.py`: land/ocean cut to frame; counties kept whole (MetPy
  shapefile was ~6.7 s of a 17.8 s chart)
- `_stash_geo`: `ax.apply_aspect()` instead of a full canvas draw
- sat.py roads load lazily
- Forecast fans: `fb_ecmwf_open`, THREDDS window disk cache, next-piece prefetch

Measured after that (SE sector): 500wv 7.6 s, mslp 18–20 s, sbcape 4.1 s.
Forecast GFS 12-block 21.5 → 14.7 s.

## Still slow when this file was opened

| Symptom | Cause | Plan |
|---|---|---|
| Cold NAM 12 km window ~80 s at UCAR | NAM RH sits on a different vertical-level set. Code still sent one mixed NCSS request, waited for the 400, then re-asked per variable. MODELS note already said humidity is downloaded separately. | Split RH off the core vars **up front**. Download the two groups side by side (UCAR will serve 3 windows at once; parse stays on the main thread). |
| Surface blend ~7 s CPU, every surface-family chart | Each analysis chart is a new process. RAP/RTMA/RRFS bytes were cached; the Delaunay + LinearND interpolator was not. Identical inputs, same hour, same sector. | Disk-cache the blended grids (`ana-sfcblend` npz), same `fetch_once` inflight-wait as RRFS. Kill switch `FB_SFC_BLEND_CACHE=0`. |
| Adapter `_polite_get_data` sleeps 1.2 s even on a cache hit | Copied into every regional adapter. CachedNCSS is already behind `latest_dataset`. | Left for a later pass (many files; other sessions may be in them). |
| Globe still calls `fetch_hrrr_sfc` | Same stride trick as RTMA. | Out of this Charts-tab pass unless it is cheap and isolated. |
| FAN_CHUNK stays 12 | Launcher edit + 5 GB launcher-tier suite. | Do not touch. |

## This session (2026-09-20, Grok)

### 1. NAM / UCAR isobaric groups — done, tests passed

- `MODELS['nam']['rh_own_levels'] = True`
- `_iso_request_groups(level)` builds the NCSS groups **before** any request
- `_thredds_load` no longer burns a doomed mixed request on NAM
- `_ncss_prefetch` downloads pending groups with up to 3 workers (`FB_NCSS_PARALLEL`, default 3; `1` is serial)
- GFS still one combined group (no extra round trip)
- HRRR still splits HGT onto its own level set, as before
- Parse stays on the main thread (netCDF4 is not thread-safe; a parallel
  Dataset() in the test mock segfaulted until the mock was locked)

### 2. Surface blend disk cache — done, tests passed

- `blend_surface_models` looks up `ana-sfcblend` keyed by hour, extent, res,
  hires flag, and a fingerprint of the caller-supplied RAP/HRRR/RTMA/GFS arrays
- Hit restores the seven grids + `_SFC_BLEND_TAG` and skips RRFS fetch + Delaunay
- Off under pytest unless `fb_ncss_cache.FORCE_IN_TESTS` (same rule as NCSS)
- `FB_SFC_BLEND_CACHE=0` restores the old path
- `test_geoclip.py` still passes (cache is off under pytest there)

### Tests run this session

```
.venv-1/bin/python3 -m pytest -o addopts="" -rfE \
  test_fan_prefetch.py test_sfc_blend_cache.py test_geoclip.py
# 27 passed (Grok); after the review pass: see below
```

Also previously green in the same tree: `test_ncss_cache.py`, `test_global_blend.py`.

Files touched (leave other sessions' dirty files alone):
`forecast_maps.py`, `weather_maps.py`, `test_fan_prefetch.py`,
`test_sfc_blend_cache.py`, this file.

### 3. Not done yet

- Adapter 1.2 s polite sleep on cache hits (copied into every regional
  adapter; skip unless those files are quiet)
- Globe `fetch_hrrr_sfc` stride (Browse, not Charts)
- First fan piece still serial against UCAR for **levels** (thickness is
  1000/500/… each a window; next-*piece* prefetch already exists)
- Cold NAM still pays UCAR's cut time for two windows in parallel (~tens of
  seconds), just not the doomed 400 + per-variable storm
- Two surface charts that miss the blend cache together both compute; first
  store wins (no inflight-wait wrap)

## Review of the Grok session (Claude, 2026-09-20, same day)

Both changes hold up against the real servers, which the mocks could not show:

- NAM split, live and cold (`temp700 --model nam --fhr 0-33/3 --animate`):
  the 700 hPa window took 19 s (two windows side by side) instead of ~81 s;
  first frame 25 s instead of 99 s; no "different vertical levels" fallback
  fired, so height/wind/temperature really do share one level set.
- Surface blend cache: computed 5.99 s, from disk 0.02 s, all seven grids
  bit-identical (same dtype, no masked arrays). Forecast frames do not go
  through it (checked: no entries written), so nothing is wasted on frames
  that are only ever rendered once.

Two bugs found and fixed:

1. **A kept blend dropped "RRFS RUN 12Z" off the chart header.** The blend
   fetches its own 3 km rung, and that fetch is what registers the source
   with `fb_banner`. On a hit the fetch was skipped, so a chart still drawn
   from the RRFS stopped crediting it. The labels the blend registers are now
   stored beside the grids (`sources`) and registered again on a hit, in
   order. An entry without them (the first format) is recomputed, never
   served. Tests: `test_a_kept_blend_still_signs_the_header`,
   `test_an_entry_without_its_sources_is_blended_again`.
   **Rule for any future cache that skips a fetch: replay what the fetch
   told the banner.** `_UA_SOURCE_TAG`, `_UA_OMEGA` and `FRAME_MODEL_SWAP`
   are the same trap on the upper-air side.
2. **`test_fan_prefetch.py` took pytest down with a bus error, about one run
   in seven.** The stand-in server built its netCDF reply inside
   `get_data_raw`, which now runs on the prefetch workers. The `_NC_LOCK`
   serialized the workers against each other but not against the main
   thread's netCDF work or a Dataset being garbage-collected there. The
   stand-in now answers with a token and `_open_token` turns it into a
   Dataset only on the main thread, and ASSERTS that. 12 of 12 clean runs
   under the same memory cap that crashed. Production was never at risk: the
   workers there only do HTTP.

Also: the "Cached ... reply was written before the run finished posting;
downloading it again" line no longer prints for a reply the prefetch pulled a
moment ago (it was neither cached nor downloaded again).

### Added in the same pass: WPC chart layers, read once

Sampling a warm surface chart after the blend cache: 5.5 s of 11.1 s was
`fetch_and_plot_wpc_fronts` + `fetch_and_plot_wpc_pressure_centers`. Six
layers for one, four for the other, THREE THE SAME, ten HTTPS requests one
after another, for a chart WPC redraws every three hours.
`wm._wpc_chart_layers`: each layer once per process, all of them side by side,
a good reply kept 10 min on disk (`fb_ncss_cache.memo_*`); a failure is never
remembered. Same 29 frontal features and 13 centers drawn.

**Surface MSLP, SE sector, warm: 139 s (morning) -> 18-20 s (0590d77) -> 7.0 s.**

## Ideas, ranked by what the sampler says is left

Measured on warm charts, lane conditions, after everything above.

### DONE the same day (Claude): idea 1, and a hazard found on the way

**Upper-air interpolation kept** (`wm._interp_upper_to_grid` is now a wrapper
over `_interp_upper_to_grid_work`; entries in `ana-uainterp`, 2 h).
Keyed by a sha1 of EVERY array the gridder reads plus the mesh, so a hit is
the same numbers: RAP base 0.87 s -> 0.02 s, RRFS tier 1.31 s -> 0.02 s, all
six arrays identical (dtype and the boolean coverage included); a miss costs
+0.04-0.16 s to hash and store. Whole charts, SE sector, warm, pixel-identical
with the cache off vs on (0 of ~2.0 M pixels, four charts):

    wind500 6.4 -> 4.3 s    vort500 6.6 -> 4.5 s
    wind850 3.7 s   rh850 3.8 s   omega700 4.3 s   (second chart of a level)

Analysis only (`FORECAST_HOUR == 0`), meshes up to 600k cells, never a failed
result, `FB_UA_INTERP_CACHE=0` is the old path, off under pytest. Because the
key is the VALUES, `rh700` reused the RAP grid the omega chart had made even
though its RAP bytes came from a different (5-variable) reply. Tests:
`test_ua_interp_cache.py` (8).

**Hazard fixed in `fb_ncss_cache.fetch_once`:** the Charts page kills a lane
the moment the reader picks another product. A lane killed mid-download left
its `.fetching` marker, and the chart the reader had just asked for -- wanting
the same RTMA box -- would have waited out `INFLIGHT_WAIT_S` (150 s) on a
download nobody was making. The marker already held its maker's pid; a waiter
now checks that pid is alive (POSIX only: `os.kill(pid, 0)` TERMINATES a
process on Windows, so there the clock still decides) and takes over at once.
Test: `test_a_marker_whose_maker_was_killed_is_not_waited_on`.

1. ~~**Keep the upper-air interpolation**~~ DONE, see above. (the mirror of the surface blend
   cache). `_interp_upper_to_grid` + `interp` are 2.4 s of a 6.2 s `wind500`
   (39%), twice per chart (RAP, then the RRFS tier), and ~45 of the catalog's
   upper-air charts share a level with another chart in the same hour (500 mb
   has seven, 850 mb eleven). Cache THAT function, not
   `blend_upper_air_models`: it is pure (arrays in, arrays out), so there is
   no banner, omega or model-swap side channel to replay. Key on a real hash
   of the input arrays (sha1 of 8 MB is ~10 ms), not samples. Only when
   `FORECAST_HOUR == 0`: a forecast frame is rendered once and its entry
   would never be read. Expect 6.2 -> ~3.8 s.
2. **A warm render process (fork-per-chart "zygote").** What is left of a
   small chart is mostly not the chart: interpreter + imports 1.3 s, first
   draw building county/state paths ~1 s, fonts. `sbcape` is 4.1 s and well
   over half of it is that. A parent that has imported the engine once and
   forks a child per chart gives every chart warm imports and warm path
   caches with full state isolation (the child exits). It is the structural
   answer to "COD already has it": ~2.5 s off every one of the rota's ~127
   charts an hour, and a clicked unbuilt chart in ~1.5-4 s. Needs: a handoff
   at the very top of `weather_maps.py` (before the heavy imports), the
   client's stdout passed to the child so the lane's parser is unchanged, the
   child killed when the client dies (re-aim kills the client), exit on any
   source mtime change (or a stale zygote runs OLD code after an update), an
   idle timeout, and ~700 MB resident. Its own session; do not bolt it on.
### DONE (Claude, 2026-09-20, third commit of the day on this): idea 3

**Cold inputs fetched side by side** -- `wm._prefetch_start` / `_prefetch_join`
/ `_prefetch_surface_inputs`. A FORKED child per input runs the real fetcher,
which leaves its reply in the disk cache; the parent joins the child on the
first line of that same fetcher and reads the reply from disk. Nothing is
passed back, so the banner, the log lines and the failure paths stay the
parent's own. Surface pipelines (six of them) fork RTMA + GFS fringe + RRFS
surface while the parent fetches the RAP; `blend_upper_air_models` forks the
RRFS level while the parent fetches the RAP level.

Measured cold on sectors nobody had opened, roles swapped to cancel the
sector, UCAR FAST that afternoon (RTMA 3 s; it was 30 s in the morning):

    surface "inputs + blend done":  serial 23.8 / 25.0 / 25.2 s
                                    side by side 16.2 / 16.9 / 18.3 s
    upper air, two cold levels:     24.9 -> 21.8 s

The gain is bounded by the SHORTER leg, so it is ~7-8 s on a fast-server day
and would have been ~35 s on the morning's numbers (7 + 30 + 6 + 22 s in a row
against the longest of them). Warm charts are unchanged (CPU 5.7 s both ways):
a child that finishes leaves a hint for the hour and a hinted job is not
forked again. A chart made through the forked path is pixel-identical to the
plain one (0 of 2,534,543). SIGKILL the parent mid-fetch: all three children
gone within 1.5 s, no marker left, the next chart of that sector did not wait.
Analysis + live + native fetchers only; `FB_PARALLEL_FETCH=0` is the old way.
Tests: `test_parallel_fetch.py` (12, real forks).

**For the thread building the warm render process (idea 2):** these children
call `_frame_worker_dies_with(os.getppid())`, so they die with whichever
process forked them -- inside a warm parent's per-chart child that is the
chart child, which is right. They `os._exit`, so they never run the parent's
atexit handlers or flush its buffers. They write nothing to fd 1/2 (dup2'd to
/dev/null) -- if the warm design passes the client's stdout by SCM_RIGHTS,
that still holds. And a warm parent must notice that `weather_maps.py`
changed under it today (several times): check mtimes per request.

3. ~~**Cold hour: fetch the independent inputs side by side.**~~ DONE, see above. The first
   surface chart of an hour still pays RAP + RTMA + GFS + RRFS one after
   another (~35 s of waiting; RTMA alone ~30 s of UCAR cutting the box).
   Threads are out (the fetchers parse netCDF), but a FORKED child per fetcher
   is safe and has precedent (`_start_next_piece_prefetch`): fork children
   for RTMA / GFS fringe / RRFS, fetch RAP in the parent, `waitpid` each child
   right where its data is wanted, then read the cache. Cold wait becomes the
   max, not the sum: ~52 -> ~38 s surface, ~34 -> ~20 s upper-air. The four
   surface pipelines repeat the same four fetch lines; one helper serves all.
4. **First forecast block: levels side by side.** Grok's `_ncss_prefetch`
   already downloads a level's groups in parallel; a multi-level product
   (thickness 1000+500, lapse rates 700+500, shear) still asks level by
   level. Learn the levels instead of tabulating them: write
   `{product: [levels]}` to a small memo when a product finishes, and on the
   next run prefetch every known level's groups at the first `_thredds_load`.
   Saves (levels - 1) x 7-30 s on a cold first block.
5. **Later fan blocks of 24.** Block overhead is now ~5.6 s of ~15 s; 24-frame
   blocks after the first would take ~20% off a long fan. Launcher edit
   (`_fan_next_piece`), needs an app restart and the 5 GB launcher-tier suite
   (`test_meso_products_layout` pins `FAN_CHUNK`).
6. Small ones: inflight-wait on the blend cache (two charts missing together
   both compute); the adapters' 1.2 s polite sleep on a cache hit; HRRR
   `horizStride` for the globe; `_pane_trim` re-encodes the PNG savefig just
   encoded (~0.3 s a frame; save the intermediate at compress_level 1).

## START HERE for idea 2 (the warm render process) -- handoff, 2026-09-20

Evan wants this next, in its own session. Nothing of it exists yet.

**Why it is the biggest lever left.** Measured on a warm `sbcape` (SE sector,
lane conditions) with `scripts/chart_speed/`: 3.3-3.5 s total, of which
~1.0 s is imports (`weather_maps` 0.83 s + `sat` 0.15 s; a bare
`import weather_maps, sat` is 1.34 s wall) and ~0.9 s is the FIRST draw
building the county paths (a second draw of the same figure is 0.2 s). So
about 2 s of a 3.5 s chart is not the chart. The rota renders ~127 of these an
hour, each a new Python process.

**The shape.** A parent that has imported the engine once and FORKS a child
per chart: the child gets warm imports and warm caches for free and full state
isolation for free (it exits), so none of `weather_maps`' globals (`EXTENT`,
`ANALYSIS_DT`, `FORECAST_HOUR`, fb_banner's source list, fb_softfail's ledger)
need to be made re-entrant. `render_hours` already forks frame workers off a
warm parent this way, so fork-after-import is proven safe in this engine.
Pre-warming the county/state paths in the parent for the sector being walked
is what turns the 0.9 s into ~0.

**Facts a new session would otherwise rediscover:**
- Lanes are spawned by `frostbyte_gui._ana_build` / `_fan_build` through
  `fb_limits.start_lane(proc, program, args, env=...)`: a QProcess running
  `python weather_maps.py <args>` with `FROSTBYTE_OUTPUT=<preview scratch>`,
  `FB_LITE=1`, `FB_PANE=1` (the fan lane adds `FB_NO_MP4`, `FB_FRAMES_LIVE`,
  `FB_FAN_NEXT`). BLAS/OpenMP are pinned BY ENV and the child is reniced to 10
  on `started`, BY PID -- a forked grandchild would not be reniced by the
  launcher, so the warm parent must nice itself, and it must have been started
  with the pins (OpenBLAS reads them at load).
- The launcher reads the lane's MERGED stdout: `fb_ana_rota.reported()` wants
  the `✅ Saved: <path>` lines, `_fan_read` wants `ANIM_RUN` / `ANIM_HOURS` /
  `ANIM_FRAME`. The child's output has to reach that same pipe unchanged.
- The launcher KILLS lanes routinely: `_ana_aim` / `_fan_aim` on every pick of
  another product (`proc.kill()`), the watchdogs, the Pre-build switch, and
  closeEvent. Whatever is forked must die when the process the launcher
  started dies. See the `.fetching` marker bug above for what forgetting this
  costs, and memory note "the app that will not die".
- `frostbyte_gui.py` usually has other sessions' uncommitted hunks in it. The
  least invasive design needs NO launcher change: the handoff goes at the very
  top of `weather_maps.py`, before the heavy imports (they start at line 11;
  `if __name__ == "__main__":` is at the bottom, ~line 24114): if a warm
  parent is listening (a unix socket under the cache dir), send it argv + env
  + cwd, pass stdout/stderr by SCM_RIGHTS, wait for the exit code, exit with
  it; if none is listening, start one detached and render normally THIS time.
  The client stays the process the launcher owns, so kill/watchdog/budget
  accounting are untouched; the parent watches the client's socket and kills
  the child when it closes.
- STALE CODE is the failure with no symptom: a warm parent started before an
  edit (or an app update) would go on rendering with the old engine. It must
  check the mtimes of the engine files on every request and exit when any
  changed. Also an idle timeout (~10 min) and one parent per (interpreter,
  engine script).
- Memory: ~700 MB resident for the parent. This machine has had RAM incidents
  (memory notes "GUI lane resource ceilings", "capped GUI runs"): run proofs
  under `systemd-run --user --scope -p MemoryMax=...`, never a second GUI.
- Adapters (`eu_weather_maps.py` and friends) and `forecast_maps.py` import
  `weather_maps` and patch its fetchers; start with `weather_maps.py` alone
  (the CONUS analysis rota is the 127-chart case) and leave the rest on the
  normal path until it is proven.
- Tests must not leave a parent running or talk to a real one: gate the
  handoff off under `PYTEST_CURRENT_TEST` and behind `FB_WARM_RENDER=0`.

**How to prove it:** same chart through both roads, pixel-compared below the
header (the header carries a clock; analysis `mslp` also ingests live obs, so
control with a same-mode back-to-back run first), plus `timed.py` wall/CPU,
plus a kill test: start a chart, SIGKILL the client, confirm the child is gone
within a second and no `.fetching` marker or half-written PNG is left.

**Measuring tools now in the repo** (`scripts/chart_speed/`, each with usage
in its docstring): `timed.py` (lane conditions, wall vs CPU -- look at this
FIRST), `sampler.py` (where the wall time goes, network waits included),
`feat_time.py` (each base-map layer's draw and every full-figure draw).

## How to verify in the running app

Engine edits are picked up by the next lane process; no relaunch needed
unless the launcher itself changed (it did not).

```bash
cd /mnt/fast/frostbyte_project
.venv-1/bin/python3 -m pytest -o addopts="" -rfE \
  test_fan_prefetch.py test_sfc_blend_cache.py test_ncss_cache.py test_geoclip.py
# 13 + 5 + 11 + 12 = 41 passed after the review pass. Also green, one module
# per process under MemoryMax=8G: test_sfc_analysis (93), test_products_extra
# (48), test_meso_global (97), test_check_scripts (13), test_pane_look (11).
```

Lane-level (nice 10, real network; do not launch a second GUI):

- Forecast NAM 12 km, any upper-air product, first hour of a cold 12-h piece
- Analysis surface family: mslp then temp then dewpoint on the same sector/hour
  (second and third should skip "Blending Unified Surface Models")

## Kill switches

| Env | Default | Effect |
|---|---|---|
| `FB_SFC_BLEND_CACHE=0` | on | old blend every chart |
| `FB_UA_INTERP_CACHE=0` | on | upper-air gridder runs every chart |
| `FB_PARALLEL_FETCH=0` | on | cold inputs fetched one after another |
| `FB_NCSS_PARALLEL=1` | 3 | serial NCSS downloads (groups still split) |
| `FB_GEOCLIP=0` | on | Claude's base-map cache off |
| `FROSTBYTE_FCST_CACHE=off` | on | all forecast/analysis disk cache off |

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
| FAN_CHUNK stays 12 | Launcher edit + 5 GB launcher-tier suite. | Was "do not touch"; Evan asked for it on 2026-09-20 and it is done (idea 5 below). |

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
2. ~~**A warm render process (fork-per-chart "zygote").**~~ DONE, see above:
   `fb_warm.py`, `sbcape --sector se` 3.6 -> 1.6 s on the rota's ~127 charts
   an hour, both roads byte-identical. It came in at 206 MB, not the ~700 MB
   guessed here, and the saving is 2.0 s rather than 2.5 s.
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
4. ~~**First forecast block: levels side by side.**~~ DONE, see below: a
   cold thickness piece shows its first frame at 17.3 s instead of 25.0 s.
   The memo turned out to be the right road, and thickness reads THREE
   levels (500, 850, 1000), not the two guessed here.
5. ~~**Later fan blocks of 24.**~~ DONE, see below. The first piece stays
   twelve hours -- that is the one being waited for.
6. Small ones: inflight-wait on the blend cache (two charts missing together
   both compute); the adapters' 1.2 s polite sleep on a cache hit; HRRR
   `horizStride` for the globe; `_pane_trim` re-encodes the PNG savefig just
   encoded (~0.3 s a frame; save the intermediate at compress_level 1).

### DONE (Claude, 2026-09-20, own session): idea 2, the warm render process

`fb_warm.py`, plus a fourteen-line hook at the top of `weather_maps.py` and
`test_warm_render.py` (20). No launcher change: `fb_limits.start_lane`,
`_ana_aim`'s `proc.kill()`, the watchdogs and the cross-lane budget are all
untouched, because the process the launcher starts is still the process that
holds the lane's pipe and still exits with the chart's code. It just does not
do the rendering.

**What it is.** A parent imports the engine once and FORKS a child per chart.
The client sends argv, cwd, the environment and its own scheduling priority
over a unix socket in the cache dir, passes stdin/stdout/stderr by SCM_RIGHTS
so the chart writes down the lane's own pipe, and waits for the exit code. The
parent never renders anything itself -- it only pre-warms the base map (below)
-- so every child is forked from the same clean post-import state and none of
the engine's globals had to be made re-entrant.

**Measured, `sbcape --sector se`, lane conditions:**

    cold process, as it was                3.6 s   (0.99 s of it imports)
    warm parent, base map not yet warmed   2.4 s
    warm parent, sector pre-warmed         1.5-1.6 s

So **3.6 -> 1.6 s, 2.0 s off every chart**, about 56%. `cpu 0.2s` against
`wall 1.6s` in `timed.py` is the giveaway that the work happened elsewhere.
The rota renders ~127 charts an hour.

Where the 2.0 s comes from, measured with `scripts/chart_speed/feat_time.py`
on two charts in one process: imports 0.99 s, and the first draw 1.11 s
against 0.30 s for the second -- of which `us_counties` alone is 0.89 s
against 0.12 s. Those paths are cached against the IDENTITY of the geometry
objects fb_geoclip hands back, which is why a second chart in the same process
gets them free and a child forked from an import-only parent does not.

**Pre-warming.** After forking a chart, the parent draws THAT sector's base map
into a throwaway figure (`prewarm`): `_draw_geo_features` on a bare
PlateCarree axes, terrain off, figure closed. It fills only pure caches
(`_COUNTY_FEATURES`, `fb_geoclip._FEATURES` and each `KeptFeature._memo`,
cartopy's geometry-to-path cache, matplotlib's fonts). Everything a base-map
draw could otherwise reach -- `_PENDING_GEO`, `EXTENT`, fb_softfail's ledger,
fb_banner's `_SOURCES`/`_SOURCE_USES`/`_STAMP` -- is snapshotted and put back,
contents included, lists in place. A warm-up CHART in the parent would have
been the same trap as a cache that skips the fetch which signs the header:
one chart's sources on every header the parent ever served.

**Correctness.** Same chart down both roads, rendered inside the same minute:
**byte-identical**, whole frame, header included -- `sbcape se`, `wind500 ne`,
`mslp se` (surface blend, live obs and WPC fronts), `vort500 splains`. Across
a minute boundary the only difference is the valid-time stamp in the header
(`1618Z · 1218 EDT` vs `1617Z · 1217 EDT`, ~440 px); below the header, 0 of
~2.3 M pixels, always. A parent that had served `ne`, then `se`, then `ne`
again leaked nothing between them.

**Two bugs it had, both found by running it rather than by reading it:**

1. **Every chart the parent served was filed under `output/fb_warm/`.** It
   rendered, it was correct, it was where nobody looks.
   `weather_maps.OUTPUT_DIR` is `fb_paths.output_dir(create=False)` at MODULE
   level, and that names the folder from `__main__.__file__` -- which in the
   parent is fb_warm. Fixed by taking the engine's identity (`sys.argv`,
   `__main__.__file__`) BEFORE importing it, so every import-time constant is
   right and the children inherit it. Pinned by
   `test_the_chart_is_named_after_the_engine_not_the_parent`.
   **Rule for anything that imports an engine to run it: a script's name is
   read at import, not at save.**
2. **`print` does not follow a dup2.** dup2'ing the client's descriptors onto
   0/1/2 is not enough on its own: `print` writes to the OBJECT `sys.stdout`,
   and a parent started under anything that replaced it would send every
   status line somewhere else -- the lane would see an empty pipe and the rota
   would book a failure. `_become_stdio` rebinds `sys.stdout`/`sys.stderr` onto
   the descriptors and repoints any logging handler still holding the old one.

**Kept safe:**

- **Stale code.** The parent stamps the mtime and size of the engine and of
  every FrostByte module it has imported, re-reads them before every job, and
  on any change stops being findable, finishes the charts already forked, and
  exits. The client reads the refusal as "nobody took it" and renders the
  chart itself, with the code on disk. Proven by editing `fb_warm.py` under a
  running parent mid-session.
- **A killed lane.** The parent watches the client's socket; end-of-file means
  the launcher killed the lane, and the chart is SIGKILLed. Measured: the
  chart was gone **52 ms** after the client was killed, with no half-written
  PNG and no `.fetching` marker left. It composes with idea 3: a COLD chart
  forked three fetch children of its own inside the parent's child, and
  killing the lane took all four, parent still healthy, no orphans. The other
  direction is `_frame_worker_dies_with`, the frame pool's own helper: if the
  parent dies, its charts go with it.
- **The environment is part of the parent's identity**, with the interpreter
  and the engine. Modules read the environment AS THEY IMPORT -- `fb_paths`
  fixes OUTPUT_DIR when it loads -- and a forked child cannot undo that. A
  lane whose environment differs anywhere that could matter gets its own
  parent rather than a wrong one. Over-signing costs one cold render;
  under-signing would file charts into the user's real output folder.
- **Memory.** 206 MB imported, 247 MB with five sectors warm, ~8 MB a sector
  after that; the ceiling is SPC's eleven sectors plus CONUS. At most two
  parents alive at once across all keys (`FB_WARM_MAX`), and a client past the
  ceiling just renders its own chart. A parent exits after 10 min idle, or 3
  min if it never served anything (a chart typed at a shell should not leave
  200 MB sitting there). Dead parents' sockets are swept by the next client.
- **Tests.** Off under pytest and behind `FB_WARM_RENDER=0`; the suite runs
  its own parent over a stub engine in a scratch folder. Verified the suite
  leaves no parent running and never touches the real cache dir.

**Left undone, deliberately:**

- Only `weather_maps.py` run as `__main__` hands off. `forecast_maps.py` and
  the regional adapters import weather_maps and patch its fetchers; they stay
  on the normal path until this is proven in daily use. The fan lane is
  therefore untouched.
- The pre-warm runs on the accept loop, so a request landing during one waits
  for it (~1 s, once per sector). The rota is serial per lane, so in practice
  the next request arrives after the current chart.
- Nothing starts a parent at app launch. The first chart of a session pays the
  old price and starts one for the rest.

### DONE (Claude, 2026-09-20, later the same day): ideas 4 and 5

Evan: "1. Multi-level forecast products ... 2. Later fan blocks of 24 frames."

#### 4. A product's levels come down together

`_ncss_prefetch` grew an `ahead=` argument: the OTHER levels this product is
about to want join the same pool, behind the one it is asking for now, so one
`_thredds_load` pays for every window the product needs. Which levels those
are is LEARNED, not tabulated -- `_levels_learn` writes them to
`fcst-levels:<model>:<product>` in fb_ncss_cache's memo, `_levels_ahead`
spends the hint on the first level of the process and never again. The memo
is REPLACED by what a run read, never added to, so a level a pipeline stops
reading is forgotten in one run rather than asked for until the cache ages
out. `FB_LEVEL_PREFETCH=0` is the old road.

The next-piece child (idea 3's neighbor) does not need the memo: frame 0 told
it which levels it read, so `_prefetch_child` seeds them (`_levels_seed`) and
its windows come down together too.

**Does UCAR actually cut two windows at once?** Measured before trusting it:
the same two cold GFS 12-hour windows (1000 and 500 hPa, ~2.5 MB each) asked
for on two threads or one after the other, six pairs alternating over half an
hour --

    side by side   7.6  7.7  7.7  11.9  13.0  17.8   mean 10.9 s
    one at a time  8.1  13.4 13.9 17.4  19.7  23.3   mean 16.0 s

Yes: wall becomes the longest leg rather than the sum. A request costs about
what it costs alone while the server is loaded (7-17 s); when the server is
FAST (4 s a window) two at once cost ~7.5 s each, so the win narrows to
nothing there -- but it never reversed in any sample.

**End to end**, `thickness --model gfs --fhr N-N+11/3 --animate` under
`timed.py`, two adjacent cold windows of the same pinned cycle, lane
conditions. Thickness reads three levels, and it read them 500, then 1000,
then 850, each after the last:

    one at a time  windows at 1.8-4.7, 5.2-9.5, 13.0-19.5 s
                   first frame 25.0 s, four-frame piece 33.8 s wall / 27.8 cpu
    side by side   "downloading 3 500 + 850 + 1000 hPa windows side by side"
                   all three in by 12.5 s (the 2nd and 3rd take 0.02 s each)
                   first frame 17.3 s, four-frame piece 27.8 s wall / 28.3 cpu

**7.7 s off the first frame of a cold piece, and the CPU is unchanged** --
the difference is all waiting. Every cold piece pays this, not only the
first: each piece is a new process with its own window.

**A bug the mocks could not show, found by running it.** The memo of a
two-level product ended up holding ONE level. `_levels_learn` compared what
the run had read against the copy of the memo read at startup, which the
first write did not move, so the second level's write looked like a no-op:
every run then guessed one level short and the run after it repaired the
memo, forever. The process's own copy now moves with the memo.
**Rule: a cache read once per process and written more than once has to
update the copy it compares against.** Pinned by
`test_the_levels_are_learned_when_they_come_down_together` (which fails
without the fix).

#### 5. A fan piece is twelve hours, then twenty-four

`FAN_CHUNK_LATER = 24` beside `FAN_CHUNK`, and `_fan_next_piece` picks which:
twelve while the grid is empty, twenty-four once it has something in it. The
first piece is the one a person is waiting for; every piece after it is
filling in a grid they can already read, and the frames inside a piece are
filed AS THEY LAND (`ANIM_FRAME`, `_fan_register_live`), so a longer piece is
not a longer dark spell -- only half as many startups. At ~5.6 s of startup
against ~15 s of frames, a 65-hour fan goes from six of them to three.

`FB_FAN_NEXT` had to move with it: the hint names the window the NEXT run
will be asked for, and the next run is a later piece by definition, so the
hint is now `FAN_CHUNK_LATER` long. The two are worked out by different
slices of the same list (`missing[:chunk]` and `missing[chunk:...]`), which
is exactly the pair that drifts -- `test_the_hint_is_the_window_the_next_piece_asks_for`
lands a piece and reads the next one's `--fhr` back off the rota rather than
pinning a string.

**This one needs an app restart**: it is a launcher change, and the running
app holds the old numbers.

Nothing else keys off the piece length. `fb_codmodels.PROXY_BATCH` (16) makes
a 24-frame piece two proxy lanes instead of one, which is what it is for;
`FAN_BUILD_DEADLINE_S` is three hours, against ~16 minutes for a 24-frame
piece.

**Files:** `forecast_maps.py`, `frostbyte_gui.py`, `fb_codmodels.py`,
`test_fan_prefetch.py` (+9 = 22), `test_fan_rota.py` (+1 = 37),
`test_meso_products_layout.py` (+1 = 81). Left uncommitted: other sessions
have hunks in `frostbyte_gui.py` and a staged `test_vis.py`.

## Measuring tools

`scripts/chart_speed/`, each with its usage in its docstring:

| Tool | What it answers |
|---|---|
| `timed.py` | What a chart costs under lane conditions, **wall against CPU** — look at this FIRST: 139 s of wall and 29 s of CPU is a chart asleep on a socket, and a profiler would have sent you optimizing matplotlib |
| `sampler.py` | Where the wall time goes, by the deepest function of ours, network waits included |
| `feat_time.py` | Each base-map layer's draw, and every full-figure draw |
| `pixcmp.py` | Two charts compared, whole frame and below the header — how a change that is only meant to make a chart faster is proved not to have changed it |

## FrostByte Blend on the overview (Grok, 2026-09-21)

Saved forecast sector is **United States Overview**. On that sector the
blend was dropping `--blend` and drawing plain GFS, while the slider still
said "RRFS 3 km over the GFS". Alaska/Hawaii/Puerto Rico asked for the
blend but the tier read the CONUS RRFS file, because the domain was chosen
from the base model and the GFS has none.

Now a normal product on every United States sector is `--model gfs --blend`.
The tier uses that sector's own RRFS grid (Alaska, Hawaii, Puerto Rico);
the overview lays ALL FOUR RRFS grids over the GFS, one after another (CONUS,
Alaska, Hawaii, Puerto Rico -- `rrfs_more` on the sector, `_tier_domains`,
`_each_tier`), on every blend road: single fields, accumulations, the 10 m
wind pair, the five-field surface, and the upper-air tiers. One grid failing
costs that grid alone. `wm.feather_tier_2d` takes a base that is already the
display mesh as it is, so the fourth grid is not the fourth smoothing of the
first. HRRR-only products (simulated satellite, the parcel
family) stay off those sectors — the HRRR file is CONUS.

Simulated reflectivity is the blend's one tier-alone product (the GFS has no
honest radar to lay it over), and on the overview it resolved to `--model
rrfs`, which `_apply_sector` refused: no one RRFS domain frames that box. It
drew nothing, and said so only in the lane's log. The engine now lets a
`_BLEND_TIER_ALONE` product through there and draws each of the four grids
on its own native mesh (`_mosaic_domains`) -- radar where the RRFS reaches,
blank between, the same truth it tells on CONUS. Wind arrows are thinned to 46
across the FRAME rather than per mesh, or Hawaii's box is solid arrows. Every other
product on `--model rrfs --sector us` is still refused.

Dev tree only until the app is rebuilt. Launch:

```bash
cd /mnt/fast/frostbyte_project
.venv-1/bin/python3 frostbyte_gui.py
```

The menu icon runs `/opt/frostbyte`, which does not have this or the
download-scheduler changes.

## Model download scheduler (Grok, 2026-09-21)

Evan: switching models should pause the one that was downloading and start
the one now on screen, and idle time should keep downloading. It was hard
to tell whether the model on screen was the one on the wire.

**What was true.** The forecast rota only builds the recipe on the card.
Looking at a model is what keeps that model going. A switch KILLED the
piece in flight (frames already filed stayed; the rest of that window was
lost). When the model on screen was complete, the lane stopped. The sentence
that another model was downloading lived on the Build button's tooltip.

**What it does now.**

- A switch SIGSTOPs the piece in flight (`_fan_park`) and starts the model
  on screen. Switching back SIGCONTs that process instead of starting over.
- One frozen process. A third switch drops the oldest paused one (kill, not
  a failure) and remembers it; idle time continues from its next piece
  (`_fan_later` / `_fan_next_of`), without moving the card's combos.
- When the model on screen is complete, `_fan_idle` resumes the paused one.
- Leaving Forecast still takes the forecast piece off the wire (pause, or
  kill if it has no pid yet) so Analysis gets the link. It stays paused
  until you are back on Forecast and the model there is caught up.
- A stopped process does not hold a lane slot (`fb_limits.note_paused`).
- The pause reaches the whole piece, not one pid. The engine forks a frame
  pool and a child that downloads the NEXT piece's windows; a lane has no
  process group, so `_fan_tree` walks the children (psutil) and they are
  stopped and continued with it. SIGSTOP on the engine alone left that child
  on the wire.
- A paused piece is ended where nothing would ever resume it: closing the
  app and switching the background rota off both go through
  `_fan_release_parked`. A stopped process never exits by itself, and it is
  on no `_*_proc` attribute for the teardown loop to find.
- A piece that dies while paused (OOM) loses its park record in `_fan_done`
  and the model is set aside for idle time. A resume never signals pid 0.
- The line under the hour grid (`#why`) names the model actually
  downloading, with a clock and the engine's last line. The Build button
  reads "downloading NAM…" when that is the one on screen. If another model
  is the idle fill, the line says this model is complete.

**Needs an app restart.** This is launcher code (`frostbyte_gui.py`).

Tests: `test_fan_pause.py` (10), plus `test_fan_switch.py`, `test_fan_rota.py`,
`test_codmodels_host.py` — 97 passed.

## Model loops into MP4s (Claude, 2026-09-21)

Evan: "speed up the rendering of model loops into mp4 files". A Make-the-loop
is a full `--animate` render at 3600 px (the rota's pane frames are never
served for it), so the time is frames first, MP4 second. On a warm cache a
GFS frame was 3-5 s, of which: the gridder's Delaunay of the same model grid
(~0.4 s, again for every level and omega), the PNG at zlib level 6 (0.4-1.4
s), and the terrain overlay re-read and re-shaded (~0.2 s). Then libx264
medium, 2-5 s after the last frame.

- `fb_anim.py`: one home for every model loop's ffmpeg line (forecast_maps,
  weather_maps `--past`, the ten regional adapters, the GUI's served fan).
  veryfast CRF 16 instead of medium CRF 18: same PSNR against the frames, 2x
  faster, files 17-22 % bigger. Frame size rounded UP to even and padded (an
  odd frame used to be resampled a row smaller). `frame_pngs()` writes the
  frames of a multi-hour run at zlib level 2: lossless, 8-11 % bigger.
- `wm._ua_mesh`: the triangulation + coverage mask kept for IDENTICAL arrays
  (np.array_equal), inherited by the pool across the fork. A GFS gridder
  call 580 -> 52 ms, output bit-identical.
- `fb_topo._SHADE_MEMO`: the last terrain overlay, one entry.

Frames compared with pixcmp.py: 0 of 8,247,600 px differ, every frame.
25-frame loops, warm cache, interleaved x3 against a symlink overlay of the
old code: GFS wind300 25.3 -> 18.8 s, GFS vort500 32.3 -> 24.8 s. Surface
products (mslp family) are UCAR-bound, 11-30 s a frame; a whole-window
surface request measured SLOWER (120 s for F000-F072) than per-hour requests
spread over the pool, so that road was left alone. More than six frame
workers measured 5-25 % (noisy) and costs memory; not changed. Tests:
`test_loop_speed.py` (11).

## How to verify in the running app

Engine edits are picked up by the next lane process. Launcher edits
(`frostbyte_gui.py`, the model page) need a restart of the app.

```bash
cd /mnt/fast/frostbyte_project
.venv-1/bin/python3 -m pytest -o addopts="" -rfE \
  test_fan_prefetch.py test_sfc_blend_cache.py test_ncss_cache.py test_geoclip.py \
  test_parallel_fetch.py test_ua_interp_cache.py test_gfs_hour_ladder.py
# 22 + 5 + 11 + 12 + 12 + 8 + 4 = 74. Also green, one module per process under
# MemoryMax=8G (and XDG_CONFIG_HOME at a scratch dir, or a GUI suite restores
# Evan's own pickers): test_meso_products_layout (81), test_fan_rota (37),
# test_codmodels_host (43), test_ana_rota (30), test_products_extra (48),
# test_boxfcst (31), test_fan_live_frames + test_anim_frame_sidecars (10),
# test_sfc_analysis (93), test_meso_global (97), test_check_scripts (13),
# test_pane_look (11).
```

The warm render process, which has no GUI side at all:

```bash
.venv-1/bin/python3 -m pytest -o addopts="" -rfE test_warm_render.py   # 20
# by hand: the parent is started by the first chart and is not needed to
# READ one, so just run the same chart twice in one shell and watch the wall
# time fall. `timed.py`'s `cpu` is the tell -- it drops to ~0.2 s, because
# the work is no longer in this process's tree.
FROSTBYTE_OUTPUT=/tmp/x FB_LITE=1 FB_PANE=1 FB_WARM_LOG=1 \
  .venv-1/bin/python3 scripts/chart_speed/timed.py \
  .venv-1/bin/python3 weather_maps.py sbcape --sector se --no-roads
# the parent for the CURRENT environment, if there is one:
.venv-1/bin/python3 -c "import fb_warm,os;print(open(fb_warm._lock_path(\
  fb_warm.identity(os.path.abspath('weather_maps.py')))).read())"
```

Lane-level (nice 10, real network; do not launch a second GUI):

- Forecast NAM 12 km, any upper-air product, first hour of a cold 12-h piece
- Analysis surface family: mslp then temp then dewpoint on the same sector/hour
  (second and third should skip "Blending Unified Surface Models")
- A multi-level product twice, over two cold windows of one pinned cycle: the
  second says "downloading 3 500 + 850 + 1000 hPa windows side by side" and
  shows its first frame ~8 s sooner. What it learned in between:

```bash
.venv-1/bin/python3 -c "import fb_fcst_cache as fc,glob,json,os;\
print([json.load(open(p))for p in glob.glob(os.path.join(fc.CACHE_ROOT,\
'ana-latest','*.json'))if'fcst-levels'in open(p).read()])"
```

- The fan rota, after an app RESTART: piece 1 of an empty fan is twelve hours,
  piece 2 onward twenty-four (the lane's `--fhr`, and `FB_FAN_NEXT` on the
  piece before it, say the same window)

## Kill switches

| Env | Default | Effect |
|---|---|---|
| `FB_SFC_BLEND_CACHE=0` | on | old blend every chart |
| `FB_UA_INTERP_CACHE=0` | on | upper-air gridder runs every chart |
| `FB_PARALLEL_FETCH=0` | on | cold inputs fetched one after another |
| `FB_WARM_RENDER=0` | on | no warm parent; every chart is its own process |
| `FB_WARM_MAX=N` | 2 | warm parents allowed alive at once, all keys |
| `FB_WARM_LOG=1` | off | the parent says what it takes, declines and kills |
| `FB_NCSS_PARALLEL=1` | 3 | serial NCSS downloads (groups still split) |
| `FB_LEVEL_PREFETCH=0` | on | a multi-level product asks level by level again |
| `FB_GEOCLIP=0` | on | Claude's base-map cache off |
| `FROSTBYTE_FCST_CACHE=off` | on | all forecast/analysis disk cache off |
| `FB_ANIM_FAST=0` | on | loop frames at zlib 6, MP4 back to libx264 medium CRF 18 |
| `FB_UA_MESH_CACHE=0` | on | the gridder triangulates on every call again |

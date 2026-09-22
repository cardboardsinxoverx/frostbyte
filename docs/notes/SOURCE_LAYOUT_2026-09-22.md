# The source reorg, 2026-09-22

The repo root held **480 tracked files**. It holds **22**. Nothing about how a
module is imported or spelled changed — `import weather_maps` still means
`weather_maps` — only the folder each file sits in.

## Where things went

| Folder | What is in it | Files |
| --- | --- | ---: |
| *(root)* | `frostbyte_gui.py`, `fb_sources.py`, `conftest.py`, the config files, the cron shell scripts | 22 |
| `core/` | The app's own plumbing: paths, limits, logging, updates, the watchdog, the warm render process | 49 |
| `look/` | The house style: watermark, banner, glass cards, key bands, terrain, the data bar | 23 |
| `feeds/` | Remote data in, and the caches under it: METAR, alerts, AIR/SIGMET, LSRs, TAFs, OISST, GRIB archives | 47 |
| `wxmath/` | The meteorology, as functions: parcel math, air mass, surface analysis, pressure centers, boxology | 23 |
| `engine/` | The big renderers every product sits on: `weather_maps`, `forecast_maps`, `sat`, the radars, the regional analysis maps, `astro` | 75 |
| `products/` | One product, one script: snow, waves, hydro, climate, skew-T, meteograms, SST, space weather | 46 |
| `tropical/` | The hurricane suite: the basin engines, the TC products, FBYT, the outlooks and shear charts | 47 |
| `gui/` | Qt. Everything here imports PyQt6: `sector_map`, `fb_mapwin`, the picker maps, the NEXRAD pane | 61 |
| `web/` | What the browser views are built from: the globes, the meso/model/space/track pages, the asset baker | 41 |
| `ai/` | The optional language-model features: `fb_llm`, the TC and city discussions, the auto-briefing | 10 |
| `rota/` | What the app builds on its own, in the background | 4 |
| `tools/` | Developer and build-time scripts: the guide builders, the shapefile shrinker, CRTM setup | 16 |
| `state_maps/` | Was `state maps/`. The space in the directory name is gone; every file inside kept its name | 215 |

Tests moved with the module they cover, which is the convention `pytest.ini`
already described. `test_sat.py` is in `engine/` because `sat.py` is. The two
that test the root harness itself — `test_check_scripts.py` and
`test_collection.py` — stayed beside `conftest.py`.

`docs/notes/reorg_manifest_2026-09-22.tsv` is the full move log, old path to
new path, all 444 of them.

## Why the module names stayed flat

FrostByte runs its work as **scripts, by path**. `SCRIPT_FILES` maps a product
to `engine/weather_maps.py` and the launcher spawns it. `fb_warm` rewrites
`sys.modules["__main__"].__file__` to an engine path and forks. The installed
launcher `cd`s to the app root and runs `frostbyte_gui.py`. `git archive HEAD`
is what ships, so the tracked layout *is* the installed layout.

Turning the tree into dotted packages — `from fb.engine import weather_maps`,
`python -m fb.engine.weather_maps` — would mean rewriting that execution
model, not moving files. So the folders are **source roots**, the way
`state maps/` had always been one: `state_flightcat.py` has put the project
root on `sys.path` since long before this reorg. The reorg generalized that
one file's habit into `fb_sources.py` and gave every module the same block.

## How a script finds the source folders

Every module starts with the portable-paths block, which walks up from its own
directory until it finds `fb_sources.py`, puts that directory on `sys.path`
and imports it. Importing it adds the twelve source folders. A module that is
only ever imported needs nothing — whoever started the process has already
done this.

`core/fb_launchpick.py` is the one exception and carries no block. The
launcher runs it with `-I -S` from the *installed* tree before it knows which
tree to start, precisely so a bad app update cannot break the rule that
rejects it; importing `fb_sources` would put that guarantee behind a second
file existing. `test_launchpick_imports_nothing_local` holds it to that.

`state_maps/` is deliberately **off** `sys.path`. It carries its own
`crtm_helper.py` and `pyCRTM.py`, which shadow the ones in `tools/` for its own
scripts — and that shadowing is correct only because those scripts put their
own directory first themselves.

## What holds it together

`core/test_sources_layout.py`:

* every folder `fb_sources.FOLDERS` names exists;
* **no two folders hold the same module name** — `sys.path` order would
  otherwise silently decide what `import fb_paths` meant;
* `state_maps/` never reaches `sys.path`;
* `fb_sources.source()` finds a module in every folder, and refuses anything
  that is not ours rather than handing back a site-packages path;
* `fb_launchpick.py` imports nothing local;
* every module in a source folder carries the portable-paths block.

## The one new call

`fb_sources.source("sat")` returns the absolute path to `engine/sat.py`, by
module name, without importing it. Call sites that read a module's source
rather than import it — `sector_map`'s AST extraction of the sector boxes, the
GUI spawning a product — used to spell this `os.path.join(HERE, "sat.py")`
back when `HERE` was the root and every module sat in it. Asking `fb_sources`
instead means a module can move folders again without those call sites being
quietly wrong.

## This release installs; it does not update in place

`packaging/runtime_epoch.txt` gains **epoch 2**. The launchers now start
`core/fb_launchpick.py`, and an install on epoch 1 looks for that file in the
app root — so an in-place app update would leave it unable to decide which
tree to start. The epoch check is exactly what prevents that: an epoch-1
install is offered this release as an **installer** instead.
`fb_appupdate.parse_manifest` requires the new path for the same reason.

Nothing else about updates changed, and epoch 1 rows stay untouched.

## One bug this turned up

`fb_mapwin._engine_table` reads the engines' own sector tables by path and
returns `{}` when it cannot read one — so a stale path did not raise anywhere.
`where_box` simply answered `None`, and Mesoanalysis › Browse quietly stopped
turning the globe to any sector at all. `test_meso_browse` failed on
`('United States', 'CONUS')`, which is how it was found. It now resolves the
engine through `fb_sources.source()`.

## What deliberately did not move

The cron shell scripts stayed in the root. `watch_locations.sh` is installed
into the user's crontab by the Location watches dialog, and `watch_adeck.sh` /
`watch_wpac.sh` are in the dev box's crontab. Moving them would break those
entries on the next app update, for a tidier listing and nothing else.

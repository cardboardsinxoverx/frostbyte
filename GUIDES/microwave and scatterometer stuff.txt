# Plan: Passive-microwave & scatterometer TC sensor products (NRL tcweb) via a companion module

## Context

`sat.py` (3,222 lines / 155 KB) already handles GEO imagery (GOES ABI, Himawari AHI/SLIDER, EUMETSAT SEVIRI) and storm-centered GeoColor floaters. It has **no passive-microwave, sounder, scatterometer, or rain products** — the imagery forecasters actually use to see convective structure *through* the cirrus canopy (89/91 GHz ice scattering, the 37 GHz RI-precursor ring, ASCAT surface winds, etc.).

The user wants these added for TC analysis, but explicitly does **not** want `sat.py` to grow further — so the new capability lands in a **companion module `sat_tcweb.py`** that `sat.py` imports and dispatches to. Data comes from NRL's public GeoIPS tcweb4 JSON API (discovered this session, no auth). The user also wants a **"next expected scans" predictor** (decided: pyephem TLE propagation, since NRL's own overpass endpoint is empty for every active storm) and in-code sensor documentation (they weren't taught what each channel does).

Decisions locked with the user: **expose the full tcweb taxonomy**, and **build the pyephem TLE overpass predictor**.

## Data source (verified this session)

Base: `https://science.nrlmry.navy.mil/geoips/prod_api/tcweb4`
- `GET /active-storms` → GeoJSON FeatureCollection; each feature `properties` has `storm_id` (e.g. `wp092026`, or long-form `wp9720262026070606` for invests), `storm_name`, `center_latitude`, `center_longitude`, `vmax`, `sub_basin`, `storm_type`.
- `GET /products/summary/<STORM_ID>` → nested `platforms[] → sensors[] → products[]`, each with `count` + `latest_datetime`. Drives "what's fresh".
- `GET /products/<year>?storm_id=<id>&product=<P>&platform=<plat>&sensor=<s>&offset=&limit=` → paginated records; each has `product_url`, `product_date`, `platform`, `sensor`, `product`, `resolution`, `coverage`.
- `product_url` returns a **pre-annotated storm-centered image** (verified 1559×1591 `image/webp`, carries its own coastlines/grid/colorbar/title).
- `GET /overpass/<STORM_ID>` → intended next-pass table, but **empty for every active storm probed** → not used.

Full taxonomy to expose (grouped in the module's catalog):
- **MW imagers** (SSMIS F16/F17/F18, AMSR2 gcom-w1, GMI, MWI wsfm): `89V 89H 91H 89H-Physical 91H-Physical 89HW 91HW 89pct 91pct color89 color91`, `37V 37H 37H-Physical 37H-Legacy 37pct color37`.
- **MW sounders** (ATMS npp/noaa-20/21, MHS metop-b/c): `183-1H 183-3H 190V 157V 165H 150H`, `TB50 TB89 TB165 TB180 TB325-1`.
- **Scatterometer** (ASCAT metop-b/c, SMAP, SMOS): `windspeed nrcs` (+ `ascatuhr` variants).
- **Rain**: `Rain` (IMERG), `RainRate` (AMSU-A/MHS).
- **GEO passthrough** (ABI/AHI, storm-centered from NRL): `GeoColor Infrared Infrared-Gray IR-BD Visible WV WV-Upper WV-Lower Overshooting-Top TrueColor Night-Vis*`.

## New file: `sat_tcweb.py`

Imported by `sat.py`. Reuses `requests`, `PIL`, `numpy`, `matplotlib`, and `ephem` (all present in `.venv-1`; **no new dependency**). Key pieces:

1. **`PRODUCT_CATALOG`** — dict keyed by NRL product string → `{group, freq, short_label, description, default_platforms}`. Descriptions are the sensor guide (89 GHz = ice scattering/deep convection; 37 GHz = liquid-water/low-level ring RI precursor; 183 GHz = WV sounding; pct = polarization-corrected; ASCAT = surface winds; etc.). Exposed as `SENSOR_GUIDE` for GUI tooltips and a `--list-products` CLI dump.

2. **NRL client**:
   - `resolve_storm(query, basin=None)` → match a user designation (`WP092026`, `09W`, invest `97W`, or explicit NRL id) against `/active-storms`; return `{id, name, lat, lon, vmax, basin}`. Independent of Tropycal.
   - `product_summary(storm_id)` → availability tree.
   - `latest_product(storm_id, product, platform=None, sensor=None, offset=0)` → newest matching record (auto-pick freshest platform when unspecified); `requests.Session` with the `Mozilla/5.0 Frostbyte/1.0` UA used elsewhere; returns `None` on failure.
   - `download_image(record)` → `PIL.Image` RGB (webp-capable).

3. **`plot_tcweb_product(pil_img, record, storm, output_path_preview, output_path_archive=None)`** — framed passthrough mirroring `plot_tc_realtime_floater` in `sat.py:2316` (image axes sized to aspect, `FIG_BG_COLOR`/`GLASS_ACCENT` border, `_frost_title_header`). Title e.g. `BAVI — AMSR2 89 GHz color (GCOM-W1)` + valid time. No cartopy.

4. **`predict_overpasses(lat, lon, horizon_h=24, platforms=None)`** — pyephem TLE predictor:
   - `PLATFORM_TLE` config maps NRL platform → NORAD catalog id + `swath_km` + carried MW sensor(s) (DMSP SSMIS ~1700 km; AMSR2 ~1450; GMI ~885, incl 65°; ATMS ~2200; MHS ~2180; ASCAT dual ~550 km with nadir gap → flagged; SMAP ~1000; SMOS ~1200; WSF-M/MWI best-effort).
   - Fetch TLEs from Celestrak (`gp.php?CATNR=<id>&FORMAT=TLE`), cache in `data/tcweb_tle_cache.json` with a daily refresh + graceful fallback to cache if offline.
   - `ephem.readtle` → step the horizon at ~30–60 s, compute sub-satellite lat/lon, great-circle distance to storm center; a pass = contiguous window with distance < `swath_km/2 + margin`; report per platform: next window start/closest-approach/end and whether center is likely in-swath (ASCAT nadir-gap caveat noted).
   - Returned as a list of dicts; a formatter prints a table for CLI/GUI.

5. **`render(region, product, storm_query, basin, output_path, archive, offset)`** — top-level entry `sat.py` calls; resolves storm → latest record → download → plot; prints `Success: …` **only when an image was actually written** (avoids the repo's known "prints Success on failure" quirk).

## `sat.py` integration (minimal, additive)

- `import sat_tcweb` (lazy/inside the branch to avoid import cost on unrelated runs).
- Add region key **`tcweb_floater`** to `valid_regions` (`sat.py:2369`).
- In `sat()`, add an early dispatch branch (near the floater block ~`sat.py:2514`): `if region == "tcweb_floater": return sat_tcweb.render(...)` using a new string param `mw_product` + `storm_id`/`basin`/`frame_offset`/`archive`.
- Add `sat()` kwarg `mw_product: str = None`; thread it through `sat_animate` too.
- CLI (`sat.py:3116+`): add `--mw-product`, `--mw-platform`, and standalone `--overpass` / `--list-products` actions (mirroring the existing `--list-storms` early-exit pattern at `sat.py:3152`). Pass `--mw-product` into `sat()`/`sat_animate` alongside the existing `--slider-product` wiring at `sat.py:3179`.

Animation: MW passes are discrete (not a smooth loop), so `tcweb_floater` renders the **latest** frame; `--frames` steps back through the last N records via `offset` (reusing the offset param) rather than a time cadence.

## GUI integration (`frostbyte_gui.py`)

- In `_build_satellite_card` (`frostbyte_gui.py:1462` `SATELLITES` dict): add a bird **"Passive Microwave (NRL TC)"** whose sectors map display names to the single region `tcweb_floater`, with a `prods` dict mapping friendly labels → NRL product strings (grouped: MW imager / sounder / scatterometer / rain / GEO). Mirrors the `slider_floater_prods` string-product pattern (`frostbyte_gui.py:1460`).
- Treat `tcweb_floater` as a floater in `on_run_sat` (`frostbyte_gui.py:1910`): require a selected storm, and pass the product via a new `--mw-product` flag (parallel to the `--slider-product`/`prod_pos="2"` handling at `frostbyte_gui.py:1919-1922`); add it to the floater set at lines 1941/1958 so basin/storm/source rows enable.
- Optional (nice-to-have, same card): an "⧗ Next passes" button that runs `sat.py --overpass --storm <id>` and shows the predicted table; product tooltips sourced from `sat_tcweb.SENSOR_GUIDE`.

## Verification

- **Module unit**, no GUI: `./.venv-1/bin/python3 -c "import sat_tcweb; ..."` — `resolve_storm('BAVI')`, `product_summary`, `latest_product(..., 'color89')`, `download_image`, assert a real image writes.
- **CLI single frame**: `./.venv-1/bin/python3 sat.py tcweb_floater 2 mw.jpg --storm WP092026 --mw-product color89` → inspect `mw.jpg` (frosted 89 GHz composite of BAVI). Repeat for `37V`, `color37`, `windspeed`, `183-1H` to cover each group.
- **Overpass predictor**: `./.venv-1/bin/python3 sat.py --overpass --storm WP092026` → table of next DMSP/AMSR2/GMI/ATMS/MHS/ASCAT passes; sanity-check cadence (~1–3 h between passes across the constellation) and that sun-sync birds cluster near fixed local times.
- **Product docs**: `./.venv-1/bin/python3 sat.py --list-products` prints the sensor guide.
- **GUI**: launch `frostbyte_gui.py`, pick the new bird, a fresh product, BAVI, Generate → image renders; confirm existing GOES/Himawari/SEVIRI birds are unaffected.
- Use `wp092026` (Typhoon BAVI) as the primary test storm (rich MW coverage right now); `wp9720262026070606` (the user's invest) as the long-id case.

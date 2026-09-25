# The Meso Globe — session record, 29 Aug 2026

One day's work on the `installer-build` branch: the Mesoanalysis tab went
from "a stitch button that pastes 29 chart screenshots together in half an
hour" to a globe-first instrument — every product of the panel built as a
pannable, spinnable, theme-aware data page in minutes, refreshed
continuously in the background, with the drawn PlateCarree charts demoted to
an explicit create action. This file is the map of what changed, why, and
where the bodies are buried.

---

## The architecture that everything else follows

**Python computes, the browser draws** (`fb_meso_web`'s founding rule). A
build blends the fields with the engine's own functions, ships them as
quantized arrays plus geometry (contours, axes, obs, centers — polylines and
points, never pixels), and the viewer (`gui_web/meso_globe.html`, baked
self-contained by `fb_web_assets`) paints them. Measured founding numbers:
the global blend was ~2.5 min of the world chart's time; matplotlib's
tracing/rasterizing was the other 17+. We kept the first number and deleted
the second.

**One body of meteorology.** Anything scientific the globe shows is the
chart's own code, reached one of three ways:
1. **A seam**: the compute half extracted into a function both callers use —
   `jet_core_analysis` (classification, vortex firewall, gradient-wind
   gates, core seeding), `trace_jet_axes` (the per-seed streamplot, dedupe,
   clip, arrows — chart passes its real axes and keeps every artist;
   the globe passes a throwaway axes and harvests geometry),
   `upper_air_height_levels` (the dam ladders), `streak_base` (the masked
   streak field, now computed inside `jet_core_analysis`).
2. **A runtime table**: `wm.CAPE_KINDS`, `wm.TROPO_SPEC` — read live, so a
   retuned ladder appears on the globe without a code change.
3. **A tripwired copy**: where the literals live inside a drawing function
   nobody wanted refactored twice in one day (`UA_PRODUCTS` triples, the WV
   simulation nodes, the vort-max filter, the surface ladders),
   `test_meso_global` pins every copied literal against the engine source.
   A retuned chart breaks the *test*, never the map.

**The engine is borrowed, never kept.** Every builder runs inside
`reset_engine()` / `finally: reset_engine()`. In-app builds share the one
engine and serialize on `_globe_busy` (the queue holds, never drops);
the background refresher instead runs `python fb_meso_global.py <sub>
<out_dir>` in a subprocess — its own interpreter, its own engine, zero
contention with chart renders.

---

## What the globe pages carry

Every page is one self-contained HTML (no CDN, no sidecar, mails fine):

- **Fill** — the product field quantized over the chart's own ladder span,
  painted through the chart's own colormap sampled at emit time (`cool` for
  wind, seismic for vorticity, the GA temp ramp for surface, the custom WV
  palette, `get_cape_cmap()` for the thermo family...). Sub-threshold CAPE
  masks out exactly as the charts mask it.
- **Height/isobar contours** as geometry, on the chart's ladders, labeled
  in dam or mb, rung-thinned by zoom (12 dam at world scale → the full
  4-dam ladder zoomed in).
- **Jet layers** (wind300/200): black-cased class-colored traced axes with
  downstream arrowheads, sparse `jet_streak_levels` streak rings in the
  chart's grays, jet-max stars (seeded stars always; the axis-budget's
  demoted stars wait for zoom).
- **Wind barbs** drawn client-side from the shipped u/v (zero payload),
  WMO-correct, SH-flipped, each on its station's local compass so they
  point true on the sphere and the polar discs. Fill-only products
  (CAPE, PWAT, ducting) ship no u/v — no fake calm in the readout.
- **The measured world** (surface analysis): NDBC buoys/C-MAN + the global
  AWC METAR cache, assimilated INTO the grids by `ingest_surface_obs`
  exactly as the chart does, and also shipped as points — zoom-gated
  station models (dot, barb, red temp, green dewpoint, pressure).
  Field-derived H/L centers harvested from `mark_pressure_centers`.
- **Political borders** from the same Natural Earth cache the charts use —
  countries always, states/provinces under 70° spans.
- **The colorbar** — the chart's discrete-band legend built from the
  ladder in `fmeta.ticks`, label beneath, theme-framed.
- **The theme** — `frostbyte_theme.json` tokens baked into every payload;
  edit the JSON, the next map restyles with the app.
- **Hover readout** answers from the arrays, smallest tile first, and
  names which model answered ("CONUS · NAM 3 km/GFS").

### Resolution (the inset system)

The world tile ships at the blend's full 0.25° (resolution outranks
payload). Each build also re-blends **CONUS and Europe on their own extents
at 0.1°**, where the NAM 3 km nest and ICON-EU genuinely land detail, and
ships them as inset tiles at a 0.1° wire. The stitched-map machinery
(feathered seams where a bigger tile backs an edge, smallest-tile-first
hover) makes them zoom-reveal sharpness with no seams. The surface build
adds a CONUS inset from the CONUS models; Europe's surface source is GFS
itself, so none is pretended.

### Projections

A global payload opens **orthographic** — drag to spin, scroll in past a
sector-sized span and it glides into flat PlateCarree centered under the
cursor; scroll out, orbit returns. **N / S** open the actual npolar/spolar
disc framings: NorthPolarStereo / SouthPolarStereo, pole centered, rim at
50°, cartopy's own orientation, drag-to-rotate = the products' `--lon0`,
hard circular clip like `set_boundary(circle)`. The blend runs to ±89.5°
so the discs have no hole at the pole (the world *chart's* ±85 is a frame
choice, untouched).

---

## The GUI now

- **Region defaults to Global**; the globe pane is the Mesoanalysis main
  view, embedded in the panel (same stack as the chart pane), landed on the
  newest build during boot behind the splash. The old separate globe window
  survives only as the no-WebEngine fallback; its Save-to-output button
  moved into the pane (previews sweep after 3 days; saved copies land in
  `output/globe/<YYYYMMDD>/`).
- **A parameter click shows that product's globe** (newest build instantly,
  else the build starts). **🗺 Chart** creates the flat PlateCarree render
  on demand — charts are made, not browsed into. Forecast-tab clicks and
  unsupported products keep the chart path.
- **🧵 Last** reopens the newest built page of any product. **🌐 Global**
  force-rebuilds the checked one. **🔁 Auto** (on by default) is the
  constant refresher: once a minute it finds the stalest product (the one
  you're watching jumps the rota), rebuilds anything older than ~45 min in
  a subprocess, and redraws the pane in place if that product is on screen.
  Cold start warms the cache once; after that nothing is ever stale and
  nothing ever waits.
- RAP-only chart products whose globe form exists (the 925 suite) stay
  clickable on GFS sectors, tooltip naming which half is gated. Buttons
  with no path at all (the RAP-native shear ladder) grey out as ever.
- The model combo **parks** the user's choice while a GFS-only domain
  forces GFS, restoring it when a capable domain returns (opening on
  Global used to trample the FrostByte Blend for the session).
- The globe **holds the stack against background paints** — warm chart,
  prefetch, queued fan frames land underneath; only a deliberate chart ask
  swaps the pane. (The first cut keyed this on the session-wide
  `_user_clicked` and lost the view to any prefetch after your first
  click of the day.)

## Product coverage

| Family | Products | Path |
|---|---|---|
| Jets | wind300, wind200 | dual blend + full jet block (seams) |
| Upper air | winds 500/850/925, vort500, temp 500/700/850, RH ×5, fronto700, dewpoints, advections, divcon300 | `UA_PRODUCTS` table → engine derivations |
| Simulated WV | 500wv | the chart's RH→brightness-temp fallback + vort-max X's |
| Surface | mslp, surfdew, surfrh | CONUS trio + GFS fringe blend + obs; H/L, isobars |
| Misc | pwat (tiered HRRR>RAP>GFS + GOES TPW), thickness (dual blend) | dedicated builders |
| Thermo | sbcape, mlcape, mucape, ncape, dcape, cape3, muli, tropo | layer fields preferred, computed parcels fallback (GFS catalog) |
| Composites | scp, scplm, sigtor, sigtorf; mueshear/mleshear/sbshear (CAPE fill; shear barbs remain chart-only, said on the source line) | `compute_composites` / parcel fields |

Files land as `global_<sub>.html` (jets: `global_<mb>mb.html`) in the dated
`globe/` folder, preview and kept alike.

## Also in this session

- The **stitch**: seams feathered like the engine's blends (union-backed
  edges), dated preview path, Save button, 🧵 Last — then the *option*
  retired in favor of 🌐 Global (machinery kept and tested for a future
  deep-analysis entry point). The hour-fan **loop player** (another
  session's work) landed in the same first commit.
- **Mid-stitch close fix**: the QThread parented to the window was
  destroyed under its running OS thread and wedged the terminal; workers
  are daemon threads now, `BaseException`-hardened.
- **Every tropical section reaches the equator** (ATL 5N→0, AU −5→0,
  Caribbean 9N→0; fetch pads cross the line; picker follows engines).
- **The `_d_deg` lesson**: an extraction left one dangling name and the
  chart silently lost every layer past it (exit 0, tail looked clean).
  The required gate for jet-block changes is now the **artist census** —
  full captured log (with a logging handler; the redirect alone misses
  `logging.error`) plus counts of barbs/arrows/streamlines/labels on the
  rendered figure. Memory saved: verify charts by census, not exit code.

## Verification norms established today

- Chart-side changes: artist census + full-log error scan, never tails.
- Viewer changes: pixel probes in the real browser (ramp endpoints, rim
  fill, limb cleanliness, HUD text), console-error sweeps, synthetic
  payload fixtures (red-tile-over-blue for feathering).
- Copied literals: tripwire tests against the engine source.
- Suites: `test_mapwin` (~230), `test_meso_web` (~35), `test_meso_global`
  (~30), plus `test_jets` / `test_global_blend` / `test_itcz_axis`.

## Measured builds (live, today)

| Build | Time | Notes |
|---|---|---|
| wind300 full jets | 4.2–4.5 min | 20 traced axes, ~470 streak rings, ~95 stars |
| vort500 | 3.1 min | seismic both ends |
| 500wv | 1.4 min | 265 vort maxima |
| mslp surface | 2.3 min | 5,909 obs shipped, 137 H/L |
| temp850 + insets | 3.3 min | NAM/ICON-EU insets at 0.1°, 9.4 MB |

## Open threads

- mueshear/mleshear/sbshear barbs (the chart's inline effective-shear
  layer) — fill-only on the globe for now.
- Thermo/composite regional insets (profile stacks at 0.1° are pricey).
- More regions for the *regional* adapters (S Asia, Africa, E Asia,
  S America) — the world adapter question, still parked.
- VOS ship obs: no engine feed exists; buoys/C-MAN + METARs cover today.
- The installed app trails the dev tree until the next installer build.

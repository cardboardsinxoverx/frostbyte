# Boxology, measured — and AIR-MASS ORIGIN

Session record, 2026-09-18. Commits `9786af2` … `99d9dd4` on `installer-build`.

This covers three separate things that turned out to be one thing:

1. **What the boxology is actually worth**, measured against real GFS grids
   rather than asserted. Two good results and one that kills the obvious
   product.
2. **AIR-MASS ORIGIN**, the product those measurements do support, on three
   surfaces (standalone PNG, regional engine chart, Mesoanalysis globe).
3. **A flag audit** of `forecast_maps.py`, which found one real silent drop.

The reason they belong together: the measurement told us which product to
build. The forecast chart everyone reaches for first is three times too strong;
the transport chart is faithful. Everything downstream follows from that.

---

## 1. The measurements

Harness: `boxology_verify.py`. Run it rather than trusting these numbers on a
different pattern — they are one cycle (GFS 2026-09-18 00Z, CONUS window,
cos(lat)-weighted, 70% coverage). The *ranking* held at every smoothing scale
from 40 to 330 km; the magnitudes are one day.

### 1a. Fidelity — does reading it off two contour families measure the advection?

Yes, and well.

| Compared against | corr | slope |
|---|---|---|
| Model's own full-wind layer-mean advection | **+0.934** | 0.716 |
| Model 500 mb advection | +0.921 | **1.036** |
| Model 850 mb advection | +0.870 | 0.752 |
| Model 700 mb advection | +0.812 | 0.758 |
| Model 1000 mb advection | +0.664 | **0.319** |

Advecting wind, rms m/s: boxology V₀ **7.39**, model layer-mean 8.16, model
1000 mb **5.22**, 850 mb **7.20**, 700 mb 10.06, 500 mb 15.63.

**The identity's own corollary shows up in the data.** Every level's
geostrophic wind differs from V₀ only by a multiple of the thermal wind, and
the thermal wind cannot advect thickness — so the geostrophic thickness
advection is *the same at every level*. The boxology should therefore match
**any** level's advection, and match it best wherever the real wind is closest
to geostrophic. It does: slope 1.04 against 500 mb, 0.75 against 850, and only
0.32 against 1000 — the level friction ruins. Its V₀ is essentially the model's
850 mb wind, the first level above the friction layer.

That is the strongest result in the set and it is a prediction of the
derivation, not a fit.

### 1b. Attribution — is that advection the local tendency?

No, and not nearly. Centered 6-hour thickness tendency about the analysis hour:

| Smoothing | boxology vs tendency | model's true adv vs tendency | boxology vs true adv |
|---|---|---|---|
| 42 km | r +0.503, slope **0.310** | r +0.407, slope 0.327 | r +0.939, slope 0.720 |
| 83 km | r +0.493, slope 0.302 | r +0.396, slope 0.321 | r +0.946, slope 0.715 |
| 166 km | r +0.442, slope 0.262 | r +0.338, slope 0.272 | r +0.933, slope 0.687 |
| 333 km | r +0.336, slope 0.181 | r +0.202, slope 0.153 | r +0.902, slope 0.640 |

Advection over-predicts the actual change by **more than three times**, steady
across scales. About two thirds of every advective signal is cancelled —
adiabatic cooling from the ascent the warm advection itself forces. This is a
property of the atmosphere, not a defect of the technique: the model's own
full-wind advection is cancelled just as hard (slope 0.33).

**The pleasant surprise inside it.** The boxology's *geostrophic* advection
tracks the net tendency **better** than the model's total advection does
(+0.50 against +0.41). Restricting the identity to the geostrophic wind is not
a compromise — the ageostrophic advection it omits is disproportionately the
part that gets adiabatically cancelled, so throwing it away moves the answer
*toward* the truth. Worth a paragraph in the paper.

### 1c. Consequence — the kinematic forecast

| Lead | RMSE (dam) | persistence | **SS** | scaled by | SS scaled | coverage |
|---|---|---|---|---|---|---|
| +6 h | 2.23 | 1.69 | **−0.742** | 0.22 | +0.116 | 70% |
| +12 h | 4.48 | 3.28 | **−0.868** | 0.11 | +0.048 | 67% |
| +24 h | 7.73 | 4.25 | **−2.315** | 0.04 | +0.010 | 64% |

Persistence wins at every lead. The scaled column is a *measurement of what
calibration would buy*, and it is deliberately **not applied anywhere** — a
coefficient regressed against GFS is exactly the corrected guess `fb_boxology`
refuses when it fades rather than applying a gradient-wind ratio.

### 1d. The vertical-motion idea, tested and not supported

Thresholding warm advection as a "lift zone" was tested directly against the
model's own ω:

| ω level | corr(boxology A, ascent) | corr(−∇²A, ascent) |
|---|---|---|
| 850 mb | +0.030 | +0.017 |
| 700 mb | +0.092 | +0.030 |
| 500 mb | +0.087 | +0.045 |

The model's own true advection against ω700 is +0.117. So pointwise, at 0.25°,
this is not a usable ascent diagnostic either way. Note also that the
Laplacian form is *worse*, not better — in the QG omega equation the Laplacian
acts on both the forcing and ω and largely cancels under inversion, so ω goes
with the advection directly rather than with its Laplacian.

### 1e. What this means for the three "make it a forecast" ideas

All three are weaker than they sound:

- **QG lift zones** — not supported by 1d.
- **Evolving soundings / SRH** — circular. The advection is *diagnosed from*
  the thermal wind, so the veer with height is the input, not an output. Using
  it to forecast an SRH change double-counts the same information. Running the
  boxology on a *model forecast* chart is legitimate and now wired, but it
  diagnoses the model's own future state and carries nothing the model did not
  already have.
- **Kinematic temperature trending** — wrong by a factor of ~3.2, per 1b/1c.

---

## 2. What was built

### Modules

| File | What it is |
|---|---|
| `fb_boxfcst.py` | The trajectory operator. Semi-Lagrangian back-trajectories down the isobar channels, premise-aware. |
| `fb_airmass.py` | Bergeron classification, anticyclonic basin segmentation, modification. |
| `boxology_verify.py` | The harness that produced §1. Prints the losing row on purpose. |
| `boxology_origin.py` | The chart. One renderer, two data paths. |

### Surfaces

| Surface | How to run it |
|---|---|
| Standalone PNG | `boxology_origin.py --window conus\|europe\|wpac\|atlantic [--hours N]` |
| Charts page (Mesoanalysis › Products) | **on the 1000-500 mb Thickness chart** — `weather_maps.py thickness` carries the trails, codes, hatching and boxes by default on the CONUS analysis; `--no-origin` is the classic chart |
| Study chart (CLI only) | `weather_maps.py boxorigin` — CONUS engine, `--sector`, `--past`; no GUI row |
| Mesoanalysis globe | **layers on the 1000-500 mb Thickness page** — tick "Air-mass trails (boluses)" and "Air-mass codes" in the viewer's own rack |

**Both surfaces merged (2026-09-18).** AIR-MASS ORIGIN was its own globe
product for one afternoon, which bought two nearly identical 26 MB pages — each
paying its own multi-minute blend — to show one field with and without an
overlay. The thickness page carries both readings now and the viewer switches
them, which is also why there is no Browse rail row: it is not a globe product,
so a row would grey out the moment `supports()` was asked, and a dead button is
what `CATEGORIES` exists not to have.

The Charts page followed the same day, for the same reason. The "Air-Mass
Origin" row is gone (it had also been offered on every region and the forecast
side, where no engine parsed the subcommand); `run_thickness_pipeline` blends
a box `ORIGIN_PAD_DEG` wider than it draws and hands
`boxology_origin.draw_layers` the wide grid, so `render()` and the thickness
chart share one copy of the drawing. The layers bring the boxology boxes with
them. `weather_maps.DRAW_ORIGIN` is **off** as a module default — that is what
the adapters and `forecast_maps` inherit, and none has been proven against the
wide fetch — and `main()` turns it on; a forecast frame never draws it.

**Air-mass codes ride their high's H, at the hip.** The code beside a stamped
H is the code of the patch that H stands in. No stamp is added for an in-frame
maximum the finder declined; membership comes from the pressure field (the
anticyclone basin). When a patch's high is off the chart its pressure is not
ours to print, so the body of that air gets a bare **H** over an italic *u* —
once per high (`GHOST_MERGE_DEG`), however many patches it owns.

The CONUS regional run comes out on **RAP + NAM 3 km**, not GFS — that is the
point of a regional chart. Verified: blended `[-155, -36.5, -10, 80]` to draw
`[-125, -66.5, 20, 50]`, grid 910×1195, 55 trails, 5 air-mass patches.
Globe: 324 trails, 35 codes, 23 modifying, 25 MB page.

### The bolus

The quantum has a name. A **box** is the geometry — the quadrilateral two
isobars and two thickness lines cut out of the chart. A **bolus** is the fixed
amount of airmass change that box carries. Keeping them apart *is* the
technique's central claim: the box's area runs from 40 km to 500 km across
while the bolus inside it does not vary at all.

One bolus = one isobar interval × one thickness interval = **6 dam = 2.96 K**
of layer-mean temperature on the house ladder (`K_PER_DAM` = 0.4929 K/dam).

Borrowed from medicine, where a bolus is a discrete dose delivered all at once
by a flow — the wind administers them. `fb_boxfcst.advance()` returns
`boluses` beside `boxes`; they are the same number and both names are kept,
because a box is a thing on the chart you can point at and a bolus is the
amount it delivered.

### What the chart shows

- **Fill** — 1000–500 thickness, muted to 0.30 alpha; background, not subject.
- **Boxes** — `fb_boxology`'s own shading, same call the thickness chart makes.
- **Trails** — back-trajectories, coloured by bolus count, cased, arrowhead on
  every one. Strongest dozen carry their number.
- **Hatching** — where the technique declined, because the premise failed
  *somewhere along that air's path*.
- **H/L** — from this chart's own MSLP, not the WPC feed.
- **Air-mass codes** — one per homogeneous patch, tied in gold to the other
  patches of the same anticyclone when they differ.
- **Caveat** — "TRANSPORT, NOT A FORECAST" as the key band's title, where it
  cannot be hidden.

Isobars at **2 mb** and thickness at **6 dam**, both passed through to the box
shading, because `fb_boxology` cuts its boxes against those intervals and a
chart drawing one while shading another shades boxes that are not on it.

---

## 3. The air-mass classification, and four corrections

This is the part most worth reading, because every error was a *category*
error that produced a beautiful, meteorologically impossible chart with no
exception anywhere.

**Thermal axis is a measurement.** 1000–500 thickness *is* layer-mean
temperature, so A/P/T comes off it directly, on edges that are the chart's own
bold contours:

| Class | Thickness | Lower edge as layer-mean T |
|---|---|---|
| A Arctic | < 528 dam | — |
| P Polar | 528 – 570 | −12.9 °C |
| T Tropical | 570 – 588 | +7.8 °C |
| E Equatorial | ≥ 588 | +16.7 °C |

540 sits *inside* P on purpose. It is the rain/snow line, so putting it inside
the polar class means the rain/snow decision lives entirely within P —
tropical air never snows, arctic air always does, and the marginal zone is the
actual forecast problem. Moving the A/P edge to 540 would make that line a
class boundary and collapse exactly the ambiguity a forecaster is paid to
resolve. cA and mA fall out for free.

Fixed edges are season- and latitude-blind either way: 546 dam is tropical air
over Alaska in January and polar air over Florida in July. The classical
scheme has the same problem. `fb_airmass.anomaly_edges()` exists for a caller
that would rather classify against a zonal median, and is deliberately not
wired in — it answers a different question.

**Moisture axis is not a local quantity at all.** This took two wrong answers.

- PWAT cannot separate m from c: saturation vapour pressure runs away with
  temperature, so cold air is dry by construction and the threshold
  re-derives the thermal axis.
- **Relative humidity cannot either**, which is less obvious and was the
  first implementation. RH asks "is this air moist for its own temperature" —
  a real question, a different one. On a live chart it put **mP over the
  Dakotas and cT over the Gulf of Mexico**.

m/c says where the air **formed**, and no field at a point answers a question
about somewhere else. It now comes from a **48-hour back-trajectory's
residence over water**, which is the prefix's definition.
`fb_boxfcst.advance(along=…)` averages a field along each path without storing
it, so that runs on a full mesh. The cost is stated: it leans on the
frozen-pattern assumption well past the 12 hours the bolus counts are verified
over, and is acceptable only because the question is the coarse binary "ocean
or continent," where a few hundred km of path error rarely flips the answer.

**k/w is local and is measured as such** — the air mass against the ground
beneath it, in potential temperature. The bands are **asymmetric**: the free
atmosphere is statically stable by definition, so a symmetric ±1 K test called
three quarters of a real chart 'w'. Measured distribution of
θ(2 m) − θ(850 mb) over CONUS: median −4.6 K (land −3.4, water −5.4, water
5th percentile −12.1). So k at **> +1 K** (7.2% of area) and w at **< −10 K**
(5.2%), nothing in between. θ(sfc) > θ(850) is algebraically the ~13 K
surface-minus-850 rule every lake-effect forecaster already uses.

It earns its keep: the Pacific high's southern flank came back **mTw** — warm
maritime air over the cold California Current, the advection-fog and marine
stratus regime, found by the threshold rather than placed by hand.

**An air mass is a circulation, not a threshold.** Segmenting the classified
field by code split one body of air at exactly the boundary where it was
modifying — the cT over Texas and the mT over the Atlantic are one air mass
going around one ridge. Air masses are now anticyclonic **basins** (steepest
ascent on MSLP with pointer jumping, scipy only, tie-broken by index because a
quantized field's flat crest otherwise makes every plateau cell its own peak
and one high comes back as two).

**And the label must match the code where it is written.** Labelling per
basin-and-surface took the code holding the most of a *flank* and wrote it at
that flank's *geometric centre* — and a flank running 25–50 °N holds both
polar and tropical air, so the mode said polar and the centre landed in the
tropical part: **mP written at 572.9 dam**. The geometry is now a connected
component of the code field, within which the code is constant by
construction, making a mismatch unrepresentable. Verified against the grid:
zero mismatches where there were two.

Also dropped: forcing codes to match the surface beneath them. mP comes ashore
in Oregon every winter and cP sitting on Lake Superior as cPk *is* the
lake-effect setup. The prefix says where air formed, not where it is.

**Labels never go near a LOW.** A low is where air masses converge — the
occlusion is the one place cP, mP and mT all meet — so there is no single air
mass to name. A **high** is not excluded: a high *is* an air mass. Two keep-out
parts: the label must stand outside the hatching (which already excludes tight
lows via the curvature taper), plus an explicit radius per stamped L for the
broad weak lows that never trip a Rossby threshold.

---

## 4. Silent failures found, and what each teaches

Every one of these produced a clean exit and a plausible chart. That is the
theme.

| Failure | How it hid | Lesson |
|---|---|---|
| `forecast_maps.py all` with `--jobs > 1` dropped `--boxology` and `--temp-stamps` | Worked with `--jobs 1`; child subprocesses start from a fresh import with every `DRAW_*` at default | A flag whose effect depends on an unrelated parallelism setting. Forwarding now lives in one helper with a guard that reads the parser's own flags. |
| `--temp-stamps` silently dropped the METAR half at F>0 | Chart still came back covered in model numbers | Deliberate inertness must be **said out loud**, the way the WPC fronts already log a skip line. Silence is the defect. |
| H/L stamps vanished over CONUS but not the Pacific | `fb_gfsbox` returns a monotonic longitude axis but not one convention — 190…320 for CONUS, 78…180 for wpac — and `fb_pressure_centers` compares against the frame with plain arithmetic | Normalise the coordinate convention at the boundary, before anything downstream sees it. |
| H/L prominence threshold pinned at its cap | Sized off the *range* of the field it was handed, which was the wide fetch box (47 hPa) not the drawn frame (20 hPa) | A helper that auto-scales off its input needs the input it was meant to see. |
| wpac window silently truncated at 180° | `fb_gfsbox` clamps its subset to ±180; the chart would have drawn a frame to 208° with no data behind half of it, every parcel there "off the chart" | Assert that the box asked for is the box received. |
| Globe trails silently absent | `advance()` grew a `boluses` key, `trajectories()` did not; the builder's own soft-fail turned the `KeyError` into one log line | A soft-fail that swallows a `KeyError` hides a wiring bug as a data problem. |
| Product missing from the Browse rail | A globe product needs registering in **three** places — `fb_mapwin.CATEGORIES` (Browse's own table), `frostbyte_gui._ANALYSIS_CMD` (the Products catalog) and `fb_meso_global.supports()`. Wiring two of three left the rail with one fewer button, which looks exactly like a product nobody added. | Count the surfaces before claiming a feature is wired. |
| Classification smoothing a quarter of intended on the regional grid | Fixed at 8 **cells** = 2.0° on the globe's 0.25° mesh but 0.79° on the RAP/NAM ~0.1° blend | "Synoptic" is a distance. Express scale lengths in degrees when a renderer serves more than one grid. |
| Label budget starved by pressure stamps | Seeding the collision keep-out with H/L positions also spent `LABEL_TOP`, so nine stamps left three bolus numbers | A keep-out list and a budget counter are different things. |

`MSLP_SIGMA` deliberately stays in **cells**, and there is a test saying why:
it is matched to what `draw_isobars` smooths before it draws, whatever the
grid, and `fb_boxology`'s contract is to shade what is *drawn*.

---

## 5. Verification

100 new tests, `ruff` clean.

| Module | Tests | What it pins |
|---|---|---|
| `test_boxfcst.py` | 30 | The integrator against arithmetic; isobar conservation; second-order convergence; the premise travelling with the parcel. |
| `test_airmass.py` | 28 | Which axis a local field may set; one label per air mass; asymmetric k/w; basin segmentation. |
| `test_boxology_origin.py` | 36 | Window geometry; the coordinate convention; one renderer two paths; the wire channels. |
| `test_globe_origin.py` | 6 | The viewer actually **draws** it — canvas ops censused through `fb_headless.js`. |

Three things worth noting about method:

- **The trajectory tests were mutation-tested.** The first pass passed
  vacuously against both an arrival-only taper and an Euler step. The
  isobar-conservation invariant (a back-trajectory must land on the isobar it
  left) and an order-of-accuracy check now fail all three mutations. Euler at
  the same substep count is ~400× worse on that invariant.
- **The globe is verified by counting marks, not by screenshot.** A screenshot
  of a globe is a judgement call about a sphere; "seven trails stroked in the
  warm colour and six codes filled as text" is a number.
- **Drift guards where a fact lives in three files.** The globe product's
  label, its subcommand and `fb_meso_global.supports()` are in three different
  files, so a test asserts all three agree — a rename would otherwise grey the
  button out with no error anywhere.

---

## 6. Open items

- **Speed.** Two rounds of this. The classification pass was 44.5 s of the
  ~54 on a global mesh and is now 5.5 s, because it runs on a 0.5° coarsening
  whose detail its own 2° smoothing was discarding anyway; the drawn trails
  keep the full grid, since their bolus counts are printed numbers. What
  remains is the GRIB blend, shared with every globe product. A regional
  `boxorigin` additionally blends a 30°-wider box than anything else in the
  engine (~50 s) plus trajectory work — fine for a background rota lane, slow
  for a click. Levers left: cache the blend per cycle, or cut the look-back
  to 24 h.
- **Three API keys still need rotating** — unrelated, carried over from the
  pre-release audit.
- **Paper figures.** §1a is the result to lead with, and Fig 2/3 renders are
  still owed against `fb_boxology`.
- **Not attempted:** the diabatic residual as its own product. §1b says
  two thirds of the advective signal is unexplained by advection; that
  residual is where the modification actually lives, and nothing here
  measures it as a field.

## 7. Provenance

```
99d9dd4  weather_maps: AIR-MASS ORIGIN as a regional chart subcommand
637d437  globe: census the marks AIR-MASS ORIGIN actually lays down
bb406b7  globe: AIR-MASS ORIGIN as its own product in Mesoanalysis > Surface
a33a01e  boxology: the quantum is a BOLUS
99fc57b  boxology_origin: arrowheads on every trail, big enough to read
6976e6d  airmass: the label must match the code where it is written
cf161de  airmass: the Bergeron label, and the three ways I had the unit wrong
3570f96  boxology_origin: H/L stamps, and the two silent bugs they exposed
4ef016a  boxology: AIR-MASS ORIGIN, the product the measurement actually supports
9786af2  boxology: the trajectory, what it measures, and the flags that were dropped
```

Reproduce §1 with:

```bash
.venv-1/bin/python3 boxology_verify.py --json out.json
```

# Porting a state to the current map suite

A ported state map (`state maps/<ab>_wx.py`) is ~5,100 lines, and the ported
states differ from each other by roughly 150. Almost all of a new state is the
template; the rest is that state's own cartography. These scripts do the
mechanical part and check the part that can be got wrong.

```bash
scripts/state_port/build_state.sh KS Kansas      # validate, derive, inject, compile
scripts/state_port/render_all.sh KS              # render it and say what it drew
```

Then add it to `SCRIPT_FILES` and `combo_states` in `frostbyte_gui.py`.

## Read this before adding a state

**Three of the state-specific fields fail silently.** They do not raise, the
script still exits 0, and it still writes a plausible-looking PNG. They are the
reason this tooling exists:

| Field | What happens if you leave the template's value |
|---|---|
| `states = [...]` | The IEM fetch list. Texas asking for Carolina METARs means every `CITIES` lookup misses and the map draws **zero city cards** — on a 14 MB image that otherwise looks finished. |
| `target_rivers` | A label whitelist. Texas goes looking for the Congaree and the Wateree and labels nothing. |
| `load_nws_zone_lookup(state=...)` | Caches the wrong state's NWS alert zones. |

The first one is only visible by comparing against a known-good state. If a new
map looks right but feels empty, render an already-ported state and diff the
`Fetched N cities` line.

`build_state.sh` sets all three (the first two from `state_meta.json`) and fails
the build if South-Carolina-only content survives.

## What is state-specific

`inject_state.py` replaces exactly these; everything else comes from the template.

- `MAP_EXTENT` and the figure canvas
- `CITIES`, `SILENT_STATIONS` — in-state stations and the out-of-state pins that
  keep the interpolation from curling at the border
- `CUSTOM_LAYOUTS`, `GLOW_CITIES`, `INTERSTATE_LOCS`
- `target_rivers`, `states`, the NWS zone default

**The canvas is computed, not chosen.** The map axes sit in a fixed slot
(0.83 x 0.74 of the figure) and cartopy draws PlateCarree at equal aspect, so the
figure has to carry the extent's own lon/lat ratio or the map letterboxes inside
its slot. `inject_state.canvas_for()` derives it — do not hand-set `figsize`.

**`CUSTOM_LAYOUTS['pos']` is inert in the current suite.** Cards are seeded on the
station dot with an interior-biased alignment and then moved by the bounded
placer; `pos` is not read. What IS live in that table is `'ha'` and *membership* —
a city absent from `CUSTOM_LAYOUTS` draws no card at all, so every city needs an
entry even though its `pos` does nothing.

The values are still generated and kept: they are hand-tuned and would be the
starting point if the anchor is ever wired back up. `validate_state.py` still
checks them for collisions for that reason. Note that if you do re-enable it,
~35 anchors across the ported states currently sit closer to a *neighbouring*
city's dot than their own, so it would need retuning first.

Two older modules — `ga_wx.py` and `se_conus_wx.py` — do honour `pos`, feeding it
straight to the `AnnotationBbox` anchor. They are not part of the ported suite;
do not assume the suite's behaviour applies to them.

Tuning `pos` will not move a label. Card collisions are the bounded placer's
problem, not this table's.

## Config format

One file per state in `configs/`. `configs/tx.json` is the worked reference.
`rivers` and `data_states` come from `state_meta.json` and are merged in at build
time, so per-state configs do not carry them.

## Validation

`validate_state.py` runs before anything is written to a `.py` file:

- every ICAO exists in the live IEM ASOS network — a station that does not report
  is a hole in the field, not an error
- config coordinates agree with IEM's to 0.05 deg
- every station sits inside `MAP_EXTENT`
- `CITIES` / `CUSTOM_LAYOUTS` / `GLOW_CITIES` name sets line up
- label anchors are inside the extent and no two collide

That last check polices `pos`, which is inert today — it is kept so the table
stays coherent if `pos` is ever wired back up.

## Choosing the cartography

What the validator cannot judge:

- **Extent** should hold the whole state with ~0.3–0.6 deg of margin. Watch the
  aspect: Illinois at 0.85 renders *portrait* while every other state is
  landscape, which is a problem if the maps share a broadcast slot.
- **Cities** should cover the state's distinct regions. A quadrant with no
  station is a quadrant where the analysis invents weather — that is what the
  Stockton, Susanville, Ely, Clinton and Monticello additions were for. Do not
  spend two dots on one metro (Illinois had O'Hare and Midway, 25 km apart).
- **Interstates** feed `fb_shields` as `fallback_locs` for the *interstate* tier
  only, and the label is whatever digits are in the key. Do not put US routes in
  it: `"US 2"` becomes an interstate shield reading `2`.

## Files

| | |
|---|---|
| `build_state.sh` | the entry point — validate, derive, inject, compile, leak-check |
| `render_all.sh` | render N states at a time (default 3) and report each |
| `derive_state.py` | mechanical renames from a ported template |
| `inject_state.py` | swaps in the state's cartography; computes the canvas |
| `validate_state.py` | ground-truths a config against IEM before it is used |
| `state_meta.json` | per-state rivers + IEM fetch list |
| `configs/*.json` | the 15 states ported in `93dfde7` / `eeff988` |

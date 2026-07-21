# FrostByte GUI — Code Review & Improvement Plan

A review of `frostbyte_gui.py` (1,589 lines). The tool is solid: the thread→Tkinter
handoff via `.after(0, ...)` is correct, the `PROGRESS` / `ANIM_*` stdout-marker
protocol is a clean contract, and the `RUN_GENERATION` guard that stops a stale
animation loop from clobbering a fresh static plot is a genuinely nice touch.

Most of what follows is consolidation and a few real bugs — not a rewrite.
Items are ordered by payoff. Each has the *why* and a concrete change.

---

## Tier 1 — Real bugs (fix first)

### 1.1 Dead duplicate function in `on_run_skewt`
`plot()` (defined ~line 1234) is never called. The live path is
`fetch_and_plot` → `build_gui` (line 1178+). `plot()` is ~45 lines that
re-implement the same window/canvas/toolbar setup and will silently rot out of
sync with the real one. **Delete `plot()` entirely.**

### 1.2 Hardcoded absolute output path
```python
OUTPUT_DIR = "/media/evan/Main/frostbyte/frostbyte_project/output"   # line 57
```
Breaks on any other machine, user, or disk. Anchor it to the script instead:
```python
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.environ.get(
    "FROSTBYTE_OUTPUT",
    os.path.join(BASE_DIR, "output"),
)
```
Bonus: this lets you override it with an env var for testing without editing code.

### 1.3 `lstrip('K')` over-strips the ICAO
```python
args = [icao.upper().lstrip('K'), time_val]          # lines 1165, 1172
```
`lstrip('K')` removes **every** leading `K`, so `KKIC` → `IC`. Strip only the
single CONUS prefix:
```python
station = icao.upper()
station = station[1:] if station.startswith('K') else station
```

### 1.4 Silent `except` blocks
A bare `except:` at line 188 and many `except Exception: pass` swallow real
errors and make field debugging painful. At minimum log them:
```python
except Exception as e:
    log(f"[warn] {e}\n")
```
Keep the swallow only where a failure is truly cosmetic (e.g. `after_cancel`).

---

## Tier 2 — High-payoff structural cleanups (no behavior change)

### 2.1 Guard against overlapping runs
Nothing disables the **Generate** buttons while a script is running, so rapid
clicks launch several subprocesses that all fight over the one progress bar,
preview, and log. `RUN_GENERATION` only protects the *animation*, not general
re-entrancy.

Add a simple busy lock and toggle button state around a run:
```python
def _set_running(self, running: bool):
    self._busy = running
    state = "disabled" if running else "normal"
    for b in self._run_buttons:        # collect every Generate/Run/Plot button
        b.configure(state=state)
```
Call `_set_running(True)` at launch and `_set_running(False)` on completion
(inside the UI-thread completion handler). A **Cancel** button can then call
`process.terminate()` on the tracked subprocess.

### 2.2 Collapse the triple-duplicated map config
The 12-item map-type list **and** the label→subcommand `cmd_map` are copy-pasted
across `on_run_atl`, `on_run_conus`, and `on_run_au`. Define once at module level:
```python
PRESSURE_LEVELS = [
    "Surface Analysis (MSLP)", "300 mb Wind Speed", "300 mb Divergence/Convergence",
    "500 mb Wind Speed", "500 mb Relative Vorticity", "500 mb Water Vapor & Vorticity",
    "700 mb Relative Humidity", "700 mb Frontogenesis", "850 mb Wind Speed",
    "850 mb Dewpoint", "850 mb Moisture Advection", "850 mb Temp Advection",
]

MAP_SUBCOMMAND = {
    "Surface Analysis (MSLP)": "mslp", "300 mb Wind Speed": "wind300",
    "300 mb Divergence/Convergence": "divcon300", "500 mb Wind Speed": "wind500",
    "500 mb Relative Vorticity": "vort500", "500 mb Water Vapor & Vorticity": "500wv",
    "700 mb Relative Humidity": "rh700", "700 mb Frontogenesis": "fronto700",
    "850 mb Wind Speed": "wind850", "850 mb Dewpoint": "dew850",
    "850 mb Moisture Advection": "mAdv850", "850 mb Temp Advection": "tAdv850",
}
```
Note the one real difference: ATL maps surface analysis to `mslp_temp`, the
others to `mslp`. Keep that as a per-tab override rather than three near-identical
dicts. Every combobox then uses `values=PRESSURE_LEVELS`.

### 2.3 Make the runner a method
`run_script_in_thread(...)` is called ~25 times, always with the same four
widgets (`self.status_label, self.progress, self.log_textbox, self.preview_label`).
Make it a method that pulls them from `self`:
```python
def run_script(self, command, output_image_name=None, anim_callback=None):
    ...   # same body, references self.status_label etc.
```
Every call site shrinks from
`run_script_in_thread(cmd, self.status_label, self.progress, self.log_textbox, self.preview_label, "x.png")`
to
`self.run_script(cmd, "x.png")`.

### 2.4 Replace stdout-scraping with one explicit marker
Output discovery currently greps stdout for things like `✅ Generated …`
(lines 190-205) — emoji- and phrasing-dependent and easy to break. You already
have a marker protocol; extend it. Have **every** script print one line:
```
OUTPUT_FILE /abs/path/to/result.png
```
Then in the runner, capture it the same way you capture `ANIM_FRAMES_DIR`:
```python
out = _grab("OUTPUT_FILE")
if out and os.path.exists(out):
    show_preview(out)
```
Delete the `cross_section.png` / `DYNAMIC_CONUS` regex branches entirely.

### 2.5 Extract the duplicated preview-scaling math
The 400-tall / 850-wide fit logic appears in both `_execute` (lines 207-228) and
`_anim_load` (lines 780-793). Pull it into one helper:
```python
def fit_size(w, h, max_w=850, max_h=400):
    scale = min(max_w / w, max_h / h)
    return (int(w * scale), int(h * scale))
```
(Also fixes a subtle asymmetry: the current code only checks `new_width_h > 850`
rather than fitting both dimensions.)

---

## Tier 3 — Polish & longer-term

- **Split the file.** 1,589 lines in one module is a lot. A natural split:
  `config.py` (SCRIPT_FILES, constants), `runner.py` (`run_script` + markers),
  `anim_player.py` (the `_anim_*` methods as a small mixin/class), and one module
  per tab. Each becomes independently testable.
- **Dead imports.** `from numpy.random import choice` (line 15) appears unused;
  prune it and any others (`asyncio` is only used in the skew-T path — confirm).
- **Credential storage.** You already note creds are plaintext JSON. For a shared
  build, consider the `keyring` package (OS keychain) with the JSON file as a
  fallback. For personal use, current approach is fine.
- **Window sizing.** Main window is fixed `900x900` with no `minsize`. Consider
  `self.minsize(800, 700)` so tabs don't clip when resized.
- **Centralize validation.** ICAO / lat-lon / date checks are scattered across
  handlers. A small `validators.py` (or a few static methods) keeps messages
  consistent and handlers thin.
- **Keyboard shortcuts.** Binding `<Return>` in entry-driven tabs (METAR, TAF,
  forecast) to trigger the adjacent Run button is a cheap UX win.

---

## Quick-win checklist (≈ an afternoon)

- [ ] Delete dead `plot()` in `on_run_skewt`
- [ ] Make `OUTPUT_DIR` relative / env-overridable
- [ ] Fix `lstrip('K')` → single-prefix strip
- [ ] Hoist `PRESSURE_LEVELS` + `MAP_SUBCOMMAND` to module constants
- [ ] Convert `run_script_in_thread` to `self.run_script`
- [ ] Disable Generate buttons while a run is active
- [ ] Add `OUTPUT_FILE` marker; delete preview regex branches
- [ ] Extract `fit_size()` helper
- [ ] Prune unused imports

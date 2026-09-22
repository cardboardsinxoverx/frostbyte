# FrostByte Bug Fixes, Regressions & Architectural Improvements (2026-09-22)

This document details the bugs diagnosed, fixed, and verified across the FrostByte codebase on September 22, 2026. It serves as a reference for Claude, developers, and future agent sessions.

---

## 1. Summary of Issues & Resolutions

| # | Component / File | Issue Description | Root Cause | Resolution |
|---|---|---|---|---|
| **1** | `frostbyte_gui.py` | Fatal `SIGSEGV` during Qt polish event | Synchronous `setItemDelegate` in `_UiPolish.eventFilter` deleted delegate while `QStyleSheetStyle::polish` was on the C++ stack. | Deferred styling via `QTimer.singleShot(0, ...)` and guarded with `sip.isdeleted(cb)`. |
| **2** | `sector_map.py` | `IndentationError` / `SyntaxError` in `SatSectorMapDialog._start_meso_fetch` | Empty `except Exception as e:` block inside thread `_work()`; missing `data = {"_error": str(e)}`. | Restored `data = {"_error": str(e)}` and guarded against deleted C++ Qt signal objects. |
| **3** | `fb_mapwin.py` | Globe capture in `MesoPanel` failed to route to preview | Replaced `_keep_globe_capture` with `_keep_globe_print`, breaking host windows (like `test_mapwin.py`) that implement `_keep_globe_capture`. | Supported both `_keep_globe_capture` and `_keep_globe_print`, falling back cleanly between bundle and raw pixmap. |
| **4** | `conftest.py`<br>`fb_recipes.py`<br>`frostbyte_gui.py` | Test suite contaminated by developer's `~/.config/frostbyte/settings.json` | `conftest.py` isolated `FROSTBYTE_CACHE` but not config directories. Tests reading `WeatherLauncherApp` loaded real user settings. | Added `FROSTBYTE_CONFIG_DIR` support and isolated test runs in temporary directories in `conftest.py`. |
| **5** | `fb_banner.py`<br>`test_map_navigation.py` | Descender clipping in banner brand text | "Chart by Evan J. Lane · FROSTBYTE" descenders (`y`, `J`) clipped into the hairline rule on short/wide canvases. | Increased brand vertical clearance factor from `0.50` to `0.58`. |
| **6** | `test_radar_nexrad.py` | Shadowed test definition | Duplicate `test_simple_is_the_default_style()` at line 544 shadowed full test at line 325. | Removed duplicate test definition. |
| **7** | `tc_ace.py` | Duplicate state in set literal | `KNOWN_STATES` had duplicate `"SS"` entries. | Removed redundant `"SS"`. |
| **8** | `frostbyte_gui.py` | Map popout windows opening over splash screen | `_restore_map_popouts` only checked `not isVisible()`, ignoring `WA_DontShowOnScreen`. | Guarded with `not self.isVisible() or self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)`. |
| **9** | `frostbyte_gui.py`<br>`test_globe_print.py` | Branded globe print header overlapping map | Header valid time and credit rows used fractional canvas heights, bleeding onto tall 1:1 globe maps. | Sized header rows in physical inches above the map frame and hairline rule. |
| **10** | `fb_llm.py`<br>`tc_discussion.py` | Process race during local model swapping | Swapping between text and vision models caused concurrent requests to terminate the active `llama-server`. | Added file-based lock `_server_lock()` with `fcntl.flock`, and dual model attribution (`engines()`). |
| **11** | `sat.py`<br>`sector_map.py` | Eye blotting by GLM lightning strikes | Dense eyewalls clustered dozens of large opaque strike crosses, obscuring hurricane eyes. | Thinned strikes to 0.12° cells, reduced marker size to fine tick (`s=2`, `linewidths=0.3`), and softened casing. |
| **12** | `.gitignore` | Untracked meso web refresh stamp | `fb_meso_web.py` wrote `.viewer_swept` in cache/seed roots. | Added `.viewer_swept` to `.gitignore`. |

---

## 2. Detailed Bug Analyses & Fixes

### A. Qt Polish Event Segmentation Fault (`frostbyte_gui.py`)
- **Symptoms**: Intermittent fatal segmentation fault (`SIGSEGV`) on startup or during combo box styling.
- **Investigation**: In `_UiPolish.eventFilter`, `QEvent.Type.Polish` was intercepted for all `QComboBox` widgets. Inside the filter, it synchronously called `_style_combo_popup(obj)`, which invoked `cb.setItemDelegate(QStyledItemDelegate(cb))`. In Qt's C++ implementation, setting a new item delegate deletes the old delegate while `QStyleSheetStyle::polish(QComboBox*)` is in the middle of inspecting it on the stack.
- **Fix**:
  ```python
  if kind == self._POLISH:
      if isinstance(obj, QComboBox):
          from PyQt6 import sip
          if not sip.isdeleted(obj) and not obj.property("fbPopupStyled"):
              QTimer.singleShot(0, lambda w=obj: _style_combo_popup(w)
                                if not sip.isdeleted(w) else None)
  ```

---

### B. Background Thread Syntax Error in Floater Fetch (`sector_map.py`)
- **Symptoms**: `SyntaxError: expected an indented block after 'except' statement on line 9837`.
- **Investigation**: During an earlier refactor to safely check `self._alive` in `SatSectorMapDialog._start_meso_fetch`, the assignment `data = {"_error": str(e)}` inside `except Exception as e:` was accidentally deleted. Additionally, if the user closed the dialog while an S3 fetch was in flight, calling `self._meso_sig.ready.emit` raised a `RuntimeError` (`wrapped C/C++ object has been deleted`).
- **Fix**: Restored the assignment and wrapped signal emission with `getattr(self, "_alive", False)` and an exception guard:
  ```python
  except Exception as e:          # network/S3/import failure -> silent
      data = {"_error": str(e)}
  try:
      if getattr(self, "_alive", False):
          sig = getattr(self, "_meso_sig", None)
          if sig is not None:
              sig.ready.emit(bird, data)
  except (RuntimeError, AttributeError):
      pass
  ```

---

### C. MesoPanel Globe Capture Routing Regression (`fb_mapwin.py`)
- **Symptoms**: `test_mapwin.py::test_save_on_the_globe_lands_on_the_preview_deck` and related tests failed with `"⚠ No globe on screen to save."` or uncalled mock keepers.
- **Investigation**: `_keep_globe_preview` and `_globe_captured` had been changed to call `self._owner._keep_globe_print` exclusively. However, test fixtures and host objects implementing `_keep_globe_capture(pm, label, where)` had their keeper ignored.
- **Fix**: Allowed either `_keep_globe_capture` or `_keep_globe_print` to satisfy the keeper check, and in `_globe_captured`, dispatched to `_keep_globe_capture` first, falling back to constructing a base64 PNG bundle for `_keep_globe_print` if only the latter is defined:
  ```python
  web = self._globe_web
  keep = (getattr(self._owner, "_keep_globe_capture", None)
          or getattr(self._owner, "_keep_globe_print", None))
  if web is None or not callable(keep):
      self.status.setText("⚠ No globe on screen to save.")
      return
  ```
  ```python
  keep_cap = getattr(self._owner, "_keep_globe_capture", None)
  path = keep_cap(pm, label, self._where()) if callable(keep_cap) else None
  if path is None and callable(getattr(self._owner, "_keep_globe_print", None)):
      from PyQt6.QtCore import QBuffer, QIODevice
      ba = QByteArray()
      buffer = QBuffer(ba)
      buffer.open(QIODevice.OpenModeFlag.WriteOnly)
      pm.save(buffer, "PNG")
      b64 = ba.toBase64().data().decode()
      bundle = {
          "png": f"data:image/png;base64,{b64}",
          "title": label,
          "sub": self._where()
      }
      path = self._owner._keep_globe_print(bundle, label, self._where())
  ```

---

### D. Test Environment Config Isolation (`conftest.py`, `fb_recipes.py`, `frostbyte_gui.py`)
- **Symptoms**: `test_satrad_globe.py::test_the_globe_lives_inside_both_pages_not_a_third_tab` failed on `assert gui._satrad_view == 'globe'` with `assert 'map' == 'globe'`.
- **Investigation**: `conftest.py` previously only isolated `FROSTBYTE_CACHE`. When GUI tests initialized `WeatherLauncherApp()`, it invoked `_load_settings()`, which read `~/.config/frostbyte/settings.json`. If the developer had clicked "Map" in the GUI during daily usage, `'satrad_view': 'map'` was restored from disk, causing tests expecting default state to fail.
- **Fix**: Added `FROSTBYTE_CONFIG_DIR` support in `fb_recipes.config_dir()` and `frostbyte_gui._config_dir()`, and configured `conftest.py` to create a temporary config directory:
  ```python
  # conftest.py
  if not os.environ.get("FROSTBYTE_CONFIG_DIR"):
      _SUITE_CONFIG = tempfile.mkdtemp(prefix="frostbyte-test-config-")
      os.environ["FROSTBYTE_CONFIG_DIR"] = _SUITE_CONFIG
      atexit.register(shutil.rmtree, _SUITE_CONFIG, ignore_errors=True)
  ```

---

### E. Brand Row Clearance Factor (`fb_banner.py`, `test_map_navigation.py`)
- **Symptoms**: Lowercase letters with descenders (`y`, `J`) in the new brand string `"Chart by Evan J. Lane · FROSTBYTE"` intersected with the hairline divider rule on short or wide aspect ratios.
- **Investigation**: The clearance ratio was hardcoded to `0.50 * fs_r / fh_pt`, which was adequate for uppercase `"FROSTBYTE"` but insufficient for lowercase descenders.
- **Fix**: Increased the clearance factor to `0.58`:
  ```python
  ratio = 1.0 + (n_rows - 1) * 1.28 + 0.58
  ...
  clear = 0.58 * fs_r / fh_pt
  ```

---

### F. Map Popouts Restoring Over Splash Screen (`frostbyte_gui.py`)
- **Symptoms**: When the app was reopened with map popouts from the previous session, the popout windows opened over the splash screen.
- **Investigation**: `main()` displays the window with `Qt.WidgetAttribute.WA_DontShowOnScreen` while tabs are warmed up off-screen. `isVisible()` immediately evaluates to `True` even while the window is unmapped on screen.
- **Fix**:
  ```python
  if not self.isVisible() or self.testAttribute(
          Qt.WidgetAttribute.WA_DontShowOnScreen):
      QTimer.singleShot(0, self._restore_map_popouts)
      return
  ```

---

## 3. Test Suite Verification Matrix

All targeted and broader test suites were executed with the following passing results:

| Test Target | Tests Passed | Duration |
|---|---|---|
| `test_radar_nexrad.py`, `test_fan_idle_fill.py`, `test_tc_ace.py`, `test_map_navigation.py` | 142 passed | 140s |
| `test_globe_print.py`, `test_mapwin.py` | 223 passed | 34s |
| `test_app_shell.py`, `test_state_and_sites.py`, `test_sat_simple_look.py` | 35 passed | 17s |
| `test_sat_overlays.py`, `test_sat_preview.py`, `test_satrad_globe.py`, `test_satrad_save.py`, `test_meso_browse.py`, `test_meso_global.py` | 347 passed | 135s |
| `test_fb_llm.py`, `test_tc_discussion_text.py`, `test_tc_discussion_vision.py`, `test_valid_time.py` | 68 passed, 1 skipped | 342s |
| **`ruff check .`** | **0 errors (100% clean)** | 2s |
| **`git diff --check`** | **0 errors (clean whitespace)** | <1s |

---

## 4. Key Takeaways for Future Sessions
1. **Config Isolation**: Always run pytest with an isolated `FROSTBYTE_CONFIG_DIR` (now automatically handled in `conftest.py`). Never assume the user's local `~/.config/frostbyte/settings.json` is at default values.
2. **Keeper Handshake**: Globe saving in `fb_mapwin.py` supports two modes:
   - Branded Minimal chart presentation: `_keep_globe_print(bundle, label, where)`
   - Raw pixmap fallback: `_keep_globe_capture(pixmap, label, where)`
   Any changes to `MesoPanel` must preserve this two-tier dispatch.
3. **Qt Polish Event Safety**: Never synchronously alter widget delegates during `QEvent.Type.Polish` processing. Always defer via `QTimer.singleShot(0, ...)` with `sip.isdeleted` checks.

---

## 5. Review by Claude (2026-09-22, same day)

Every item above was checked against the code and the diff. What changed after the review:

| # | Verdict | What was done |
|---|---|---|
| 1 | Deferring out of the Polish event is right. Its guard was not: `sip.isdeleted` cannot see a combo Qt built in C++ (a file dialog's) die, so a deferred closure could fire into a dangling pointer. | The deferral now rides a `QTimer` **parented to the combo**, so it dies with the combo, and fires a method on the long-lived filter (`_UiPolish._style_polished_combo`) rather than a lambda. A lambda that holds the timer is a reference cycle, and the garbage collector cleared it before it fired: measured under pytest. New `test_ui_polish.py`. |
| 2 | HEAD never had the `SyntaxError` described. The emit guard is harmless and was kept. | None. |
| 3 | **Reverted.** HEAD already did the two-tier dispatch correctly (`_keep_globe_print` first via FB_PRINT, raw `_keep_globe_capture` as the fallback). The added branch re-sent a raw screenshot, page chrome and all, into the print composer, which would stamp a second header over the page's own, and no real owner lacks `_keep_globe_capture`. | `fb_mapwin.py` is back to HEAD. |
| 4 | Right idea, but incomplete: `fb_paths._settings_output` (the Settings output folder) and `fb_gpu._config_dir` inline the config dir and still read the real `~/.config/frostbyte`. | Both honor `FROSTBYTE_CONFIG_DIR`. The GUI copy delegates to `fb_recipes` again. `test_recipes` pins all three. `test_fb_gpu`/`test_watchdog` drop the override where they redirect via `XDG_CONFIG_HOME` (it outranks XDG). |
| 5 | Correct, and measured: DejaVu descenders reach 0.46 em below the row center, so 0.50 left under half a point over the 0.9 pt rule. | Named `fb_banner.LITE_BRAND_CLEAR_EM`. The globe print uses it too. |
| 6, 7, 12 | Correct. | None. |
| 8 | Correct, but the re-arm was `singleShot(0)`, a busy loop on the GUI thread for the whole boot warm-up (and for the life of any never-shown test window). | Re-arms every 250 ms instead. |
| 9, 10 | Not Antigravity's work: another Claude session's (byline and globe print; Gemma/Qwen split). Reviewed; sound. | `0.58` in the globe print now reads the named constant. |
| 11 | The sector-map thinning also thinned the **strike clock** (its purple "earliest" row lost the flash a newer one displaced) and the **"+N GLM flashes" caption** (it counted crosses). | Both use the full set again, as sat.py's clock always did. Test in `test_sat_overlays.py`. |

Also added: a callback that reaches a deleted window **while FrostByte is closing** (a lane QProcess's destructor emits `finished` into the half-destroyed window) is journaled as a `WARNING` under `teardown`, not a `CRASH`. Three such entries sat in the live journal and would have shipped in every Export Diagnostics (`fb_errlog.is_teardown_race`; tests in `test_errlog.py` and `test_app_exit.py`).

**Corrections to section 4:** takeaway 2 is wrong as written: MesoPanel does not construct a print bundle from a raw pixmap. The FB_PRINT road goes to `_keep_globe_print`; everything else goes to `_keep_globe_capture`. Takeaway 3 is right, with the caveat under #1: defer on a timer parented to the widget, not a closure checked with `sip.isdeleted`.

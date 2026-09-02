"""Interactive Skew-T export: the payload has to survive a real sounding, and
the button has to know when there is nothing to open.

THE BUGS THESE PIN.

1. NaN is not JSON. A sounding hands one over from half a dozen places — a site
   missing from the STATIONS table has a NaN latitude, SHARPpy flags a missing
   parcel level with -9999.0 and a failed one with a MaskedConstant. The first
   real run of this export died on `Out of range float values are not JSON
   compliant: nan` from the station latitude, which is a field nobody thought
   to sanitize because it is metadata, not data. So the guard is a recursive
   pass over the whole payload rather than a check per field.

2. The viewer file is only written when the plot run reaches the export, and it
   lands beside the PNG under the same stem. That stem is the whole contract:
   the preview bar's Interactive button is offered for the slide on screen by
   looking for it, and shows itself only when it is really there. Clicking
   through to an empty web pane reads as a broken product rather than a step
   that has not happened yet.
"""
import json
import os
import re

# Qt first, and at module scope: the platform plugin has to be picked before
# anything imports frostbyte_gui, and the QApplication has to exist before the
# first widget. Building it inside a test aborts the interpreter instead of
# failing it. Same order test_ui_state.py uses.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QPushButton        # noqa: E402
import frostbyte_gui                                         # noqa: E402

import numpy as np                                           # noqa: E402
import pytest                                                # noqa: E402

import fb_skewt_web                                          # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])


# ---------------------------------------------------------------------------
# Payload
# ---------------------------------------------------------------------------
def _levels(n=6):
    p = [1000.0 - 100 * i for i in range(n)]
    z = [100.0 + 900 * i for i in range(n)]
    t = [25.0 - 6 * i for i in range(n)]
    td = [20.0 - 8 * i for i in range(n)]
    u = [5.0 + i for i in range(n)]
    v = [-3.0 - i for i in range(n)]
    return p, z, t, td, u, v


def _payload(**over):
    p, z, t, td, u, v = _levels()
    kw = dict(meta={"station": "KFFC"}, p=p, z=z, t=t, td=td, u_kt=u, v_kt=v)
    kw.update(over)
    return fb_skewt_web.build_payload(**kw)


def test_nan_never_reaches_the_json():
    """Every shape a missing value arrives in becomes null, wherever it sits."""
    p, z, t, td, u, v = _levels()
    td[2] = float("nan")                       # a gap in the middle of a column
    pay = _payload(
        meta={"station": "KFFC", "lat": float("nan"), "lon": -84.6},
        td=td,
        parcels={"sb": {"cape": 1200.0, "cin": np.float64("nan"),
                        "lcl": -9999.0, "lfc": np.ma.masked, "el": 14000.0}},
        storm={"rm": (12.0, float("nan")), "lm": (18.0, -4.0), "mw": None},
        eil={"pbot": 950.0, "ptop": float("nan")})

    blob = json.dumps(fb_skewt_web._clean(pay), allow_nan=False)   # must not raise
    assert "NaN" not in blob and "Infinity" not in blob

    assert pay["meta"]["lat"] is None and pay["meta"]["lon"] == -84.6
    assert pay["levels"]["td"][2] is None
    assert pay["parcels"]["sb"]["cin"] is None      # NaN
    assert pay["parcels"]["sb"]["lcl"] is None      # SHARPpy's -9999 flag
    assert pay["parcels"]["sb"]["lfc"] is None      # a MaskedConstant
    assert pay["parcels"]["sb"]["cape"] == 1200.0
    assert pay["storm"]["rm"] is None               # half a vector is no vector
    assert pay["storm"]["lm"] == [18.0, -4.0]
    assert pay["storm"]["mw"] is None
    assert pay["eil"] is None                       # a one-sided layer is no layer


def test_levels_without_pressure_or_temperature_are_dropped():
    """The viewer loops over the profile without guarding every element, so a
    level it cannot place on the diagram must not be in the payload at all."""
    p, z, t, td, u, v = _levels()
    p[1] = float("nan")
    t[3] = float("nan")
    pay = _payload(p=p, t=t)
    cols = pay["levels"]
    assert len(cols["p"]) == 4
    assert all(x is not None for x in cols["p"])
    assert all(x is not None for x in cols["t"])
    assert len(set(len(c) for c in cols.values())) == 1     # columns stay aligned


def test_write_viewer_bakes_a_readable_payload(tmp_path):
    """The written file is self-contained: no sidecar JSON, no fetch, and the
    payload parses straight back out of the page."""
    pay = _payload(indices=[{"group": "Thermodynamic", "label": "PWAT",
                             "value": "2.15 inch", "color": "#6BCB77"}])
    out = fb_skewt_web.write_viewer(pay, str(tmp_path / "s.html"))
    html = open(out, encoding="utf-8").read()

    assert fb_skewt_web.PLACEHOLDER not in html
    blob = re.search(r'<script id="fb-sounding" type="application/json">(.*?)</script>',
                     html, re.S).group(1)
    back = json.loads(blob)
    assert back["meta"]["station"] == "KFFC"
    assert len(back["levels"]["p"]) == 6
    assert back["indices"][0]["label"] == "PWAT"
    assert "http://" not in html and "https://" not in html.replace("http://www.w3.org", "")


def test_a_script_tag_in_the_payload_cannot_break_out():
    """Station text is not ours to trust; a closing script tag inside the JSON
    would end the block early and leave the rest of the payload as markup."""
    pay = _payload(meta={"station": "</script><b>x</b>"})
    out = fb_skewt_web.write_viewer(pay, "/tmp/fb_skewt_escape_test.html")
    try:
        html = open(out, encoding="utf-8").read()
        blob = re.search(r'<script id="fb-sounding" type="application/json">(.*?)</script>',
                         html, re.S).group(1)
        assert json.loads(blob)["meta"]["station"] == "</script><b>x</b>"
    finally:
        os.unlink(out)


# ---------------------------------------------------------------------------
# The ported thermodynamics
# ---------------------------------------------------------------------------
_JS_CASES = [(1000, 25, 20), (950, 22, 18), (850, 12, 8), (700, 2, -6),
             (500, -15, -30), (300, -45, -60), (1013, 30, 24), (925, 18, 17),
             (600, -8, -25), (200, -58, -75)]

_JS_HARNESS = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const m = html.match(/\/\* --- FB-THERMO-START ---[\s\S]*?\/\* --- FB-THERMO-END --- \*\//);
if (!m) { console.error('thermo block not found'); process.exit(2); }
eval(m[0].replace(/\bconst\b/g, 'var'));
const out = JSON.parse(process.argv[3]).map(function (c) {
  const d = drylift(c[0], c[1], c[2]);
  return {theta: theta(c[0], c[1]), lcltemp: lcltemp(c[1], c[2]),
          drylift_p: d[0], drylift_t: d[1], wobf: wobf(c[1]),
          wetlift: wetlift(c[0], c[1], Math.max(100, c[0] - 300)),
          vappres: vappres(c[1]), mixratio: mixratio(c[0], c[1]),
          virtemp: virtemp(c[0], c[1], c[2]), wetbulb: wetbulb(c[0], c[1], c[2]),
          thetae: thetae(c[0], c[1], c[2]), thetaw: thetaw(c[0], c[1], c[2]),
          relh: relh(c[0], c[1], c[2])};
});
process.stdout.write(JSON.stringify(out));
"""


def test_viewer_thermodynamics_still_match_sharppy(tmp_path):
    """The viewer lifts its own parcels, and the numbers it puts beside the
    figure's have to come from the same physics. Its thermo block is a port of
    sharptab.thermo — Wobus moist adiabat, Bolton LCL, the lot — so run both
    and diff them. A drift here is invisible in the browser and shows up as the
    interactive CAPE quietly disagreeing with the printed one.

    Skipped where node is missing; this is a developer check, not a runtime
    dependency (the viewer needs no toolchain at all)."""
    import shutil
    import subprocess

    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("node not installed")

    import sharppy.sharptab.thermo as th

    harness = tmp_path / "h.js"
    harness.write_text(_JS_HARNESS, encoding="utf-8")
    page = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "gui_web", "skewt_viewer.html")
    res = subprocess.run([node, str(harness), page, json.dumps(_JS_CASES)],
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    js = json.loads(res.stdout)

    for (p, t, td), got in zip(_JS_CASES, js):
        want = {
            "theta": th.theta(p, t), "lcltemp": th.lcltemp(t, td),
            "drylift_p": th.drylift(p, t, td)[0],
            "drylift_t": th.drylift(p, t, td)[1],
            "wobf": th.wobf(t), "wetlift": th.wetlift(p, t, max(100.0, p - 300)),
            "vappres": th.vappres(t), "mixratio": th.mixratio(p, t),
            "virtemp": th.virtemp(p, t, td), "wetbulb": th.wetbulb(p, t, td),
            "thetae": th.thetae(p, t, td), "thetaw": th.thetaw(p, t, td),
            "relh": th.relh(p, t, td),
        }
        for name, ref in want.items():
            assert got[name] == pytest.approx(float(ref), abs=1e-6), \
                f"{name} at p={p} t={t} td={td}"


# ---------------------------------------------------------------------------
# GUI wiring
# ---------------------------------------------------------------------------
_win = None


def window():
    """The main window, built once and shared — it costs seconds to build."""
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
    return _win


def _sounding(tmp_path, stem="skewt_KFFC_12Z", viewer=True):
    """A plotted sounding on disk: the PNG, and beside it the viewer the run
    would have written."""
    png = tmp_path / f"{stem}.png"
    png.write_bytes(b"png")
    if viewer:
        (tmp_path / f"{stem}.html").write_text("<html></html>", encoding="utf-8")
    return str(png)


def test_the_button_is_hidden_until_a_slide_has_an_interactive_copy(tmp_path):
    """Bug 2. Most products never write one, and the sounding has none until it
    has been plotted — an empty deck, and a product without a viewer, must both
    leave the button away rather than opening an empty web pane."""
    win = window()
    win._refresh_web_btn(None)                      # empty deck
    assert win.deck_web_btn.isHidden() is True
    assert win._deck_web_page is None
    win._open_deck_web()                            # a no-op, not a traceback

    win._refresh_web_btn(_sounding(tmp_path, "surface_conus", viewer=False))
    assert win.deck_web_btn.isHidden() is True


def test_the_slide_on_screen_finds_its_viewer_beside_it(tmp_path):
    """The button belongs to the RESULT, not to the run that made it: it reads
    the sounding on screen and finds the viewer under the same stem, which is
    the pairing _keep_preview also relies on."""
    win = window()
    png = _sounding(tmp_path)
    try:
        win._refresh_web_btn(png)
        assert win._deck_web_page == str(tmp_path / "skewt_KFFC_12Z.html")
        assert "skewt_KFFC_12Z" in win.deck_web_btn.toolTip()
    finally:
        win._refresh_web_btn(None)


def test_paging_to_a_product_without_a_viewer_takes_the_button_away(tmp_path):
    """A deck holds whatever has been run. Stepping off the sounding onto a map
    that has no interactive copy must not leave the previous one's button —
    and its page — sitting there to be opened."""
    win = window()
    win._refresh_web_btn(_sounding(tmp_path))
    assert win._deck_web_page is not None

    win._refresh_web_btn(_sounding(tmp_path, "surface_conus", viewer=False))
    assert win.deck_web_btn.isHidden() is True
    assert win._deck_web_page is None


def test_the_deck_lights_the_button_for_a_real_sounding_slide(tmp_path):
    """End to end through the deck: a Skew-T run's PNG arrives as a slide and
    the preview bar offers its interactive copy without anyone telling it the
    product was a sounding."""
    win = window()
    png = _sounding(tmp_path, "skewt_FFC_HRRR_Analysis")
    try:
        win._on_image_result(png, "skewt · FFC")
        assert win.deck_web_btn.isHidden() is False
        assert win._deck_web_page.endswith("skewt_FFC_HRRR_Analysis.html")
    finally:
        win._result_clear()


def test_the_saved_sounding_takes_its_viewer_with_it(tmp_path, monkeypatch):
    """With preview-first on, the sounding is written into the scratch and only
    reaches the output tree when 💾 Save copies it — and the sweep deletes
    whatever is left behind. 💾 Save finds the viewer by stem, so this is what
    couples emit()'s naming to _keep_preview's lookup: name the HTML anything
    other than the PNG's stem and the interactive copy silently stops being
    kept. Nothing else would notice.
    """
    scratch, out = tmp_path / "scratch", tmp_path / "out"
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(scratch))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(out))
    run_dir = scratch / "skewt" / "20260817"
    run_dir.mkdir(parents=True)

    # The run: skewt.py saves skewt_<title>.png and hands emit() the same stem.
    stem = "skewt_FFC_HRRR_Analysis_0_hr_(2026_08_17_06Z)"
    png = run_dir / f"{stem}.png"
    png.write_bytes(b"png")
    p, z, t, td, u, v = _levels()
    fb_skewt_web.emit(str(run_dir), stem, meta={"station": "FFC"},
                      p=p, z=z, t=t, td=td, u_kt=u, v_kt=v,
                      png_name=png.name)

    kept = frostbyte_gui.WeatherLauncherApp._keep_preview(str(png))

    assert kept == str(out / "skewt" / "20260817" / f"{stem}.png")
    assert (out / "skewt" / "20260817" / f"{stem}.html").exists(), \
        "the interactive sounding was left in the scratch for the sweep"

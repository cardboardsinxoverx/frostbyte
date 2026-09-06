"""The Satellite & Radar globe: the mesoanalysis globe's idea on the
imagery tab.

THE RULES THESE PIN.

1. IMAGERY MODE IS THE PICTURE, NOT A VEIL. The mesoanalysis globe's
   satellite layer is cloud-as-transparency over an analysis; the imagery
   tab's is the full-color GeoColor mosaic, opaque, the product itself.
   Same disks, same windows, same nadir merge, same limb taper -- one
   geometry, two readings -- and the wire says which it is (`opaque`), so
   the viewer draws the picture at 100% and the veil at the house 85%.

2. THE PAGE IS CHROME AND THE SKY IS LIVE. fb_sat_globe bakes a page with
   no weather in it at all; everything worth looking at arrives through
   window.FB_OVERLAY on its own clock. A page that carried imagery would
   peg a ten-minute feed to a page rebuild.

3. THE TWO PANES DO NOT SHARE A BUNDLE. The meso pane's overlay.json is
   cloud mode; this pane's satrad_overlay.json is imagery mode. Adopting
   the other's file would drape the wrong reading without a fetch ever
   failing.

4. THE GLOBE SUB-TAB IS APPENDED, NOT INSERTED. Picker-state persistence
   keys widgets by their page's index in the QTabWidget; a Globe page at
   index 0 would land every saved satellite value on the radar pickers.
   Globe-first is done by making it CURRENT, not first.

Three layers of test, the split test_globe_overlays uses: BUILDER (Python,
no network), VIEWER (the emitted page under node), PANEL (Qt, offscreen).
"""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from unittest import mock

# Qt first, at module scope, exactly as test_globe_overlays does it: the
# platform has to be chosen before frostbyte_gui imports, and Qt aborts the
# interpreter -- not the test -- when it cannot get one.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib                                        # noqa: E402
matplotlib.use("Agg")
import numpy as np                                       # noqa: E402
import pytest                                            # noqa: E402

import fb_globe_overlays as GO                           # noqa: E402
import fb_sat_globe                                      # noqa: E402
# At module scope, before ANY QApplication can exist: QtWebEngine must be
# imported first or it refuses to load at all, and pytest collects modules
# in file order -- an import left inside a fixture ran after another
# module's collection had already made the application, and every panel
# test errored instead of running (test_storm_globe_gui's own lesson).
import frostbyte_gui                                     # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")

_APP = None            # the QApplication, kept alive -- see the panel tests


# ---------------------------------------------------------------------------
# The builder: the imagery mosaic
# ---------------------------------------------------------------------------
class _FakeSM:
    """sector_map with two birds and no network: one SLIDER disk that
    answers red, one EUMETView disk that answers blue. Enough overlap that
    the nadir merge has a seam to decide."""

    _SLIDER_GEO = {"goes-19": {"lon": -75.2},
                   "meteosat-0deg": {"lon": 0.0}}
    _SANDWICH_PARTS = {"goes-19": ("geocolor", "band_13")}
    _EUMETVIEW_LAYERS = {
        "meteosat-0deg": ("mtg_fd:rgb_geocolour", "", "MTG-I GeoColour",
                          "", 10)}
    _DISKS = {"goes-19": (-152.0, 2.0, -81.0, 81.0),
              "meteosat-0deg": (-79.0, 79.0, -81.0, 81.0)}

    def __init__(self):
        self.slider_calls = []
        self.eumet_calls = []

    def geo_disk_extent(self, sat_id, trim=None):
        return self._DISKS.get(sat_id)

    def _slider_warp(self, sat_id, extent, out_w, out_h, max_tiles=12,
                     product="geocolor", ts_override=None,
                     sector="full_disk"):
        self.slider_calls.append((sat_id, product, sector))
        rgba = np.zeros((out_h, out_w, 4), dtype="uint8")
        rgba[..., 0] = 200
        rgba[..., 1] = 30
        rgba[..., 2] = 30
        rgba[..., 3] = 255
        return rgba, "2026-09-06 12:00 UTC"

    @staticmethod
    def _eumetview_clamp(w, h):
        return w, h

    def _eumetview_walk(self, cfg, extent, w, h, sat_id):
        self.eumet_calls.append((sat_id, cfg))
        rgba = np.zeros((h, w, 4), dtype="uint8")
        rgba[..., 2] = 220
        rgba[..., 3] = 255
        return rgba, datetime(2026, 9, 6, 12, 10), "GeoColour"


@pytest.fixture
def sm(monkeypatch):
    fake = _FakeSM()
    monkeypatch.setitem(sys.modules, "sector_map", fake)
    return fake


def _px(sheet, ext, ppd, lon, lat):
    return sheet[int(round((ext[3] - lat) * ppd)),
                 int(round((lon - ext[0]) * ppd))]


def test_the_imagery_mosaic_is_the_full_picture_not_a_veil(sm):
    """Warm ground vanishes from the cloud mosaic by design; here it is the
    point of the layer. Inside a disk the mosaic is the feed's own pixels at
    full opacity, and ground no bird covers stays transparent rather than
    being invented."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, got, stamps, fits, cov = GO._imagery_mosaic(ext, 2.0)
    assert sorted(got) == ["goes-19", "meteosat-0deg"]
    assert fits == {}, "an imagery mosaic has no luminance fit to make"
    goes = _px(sheet, ext, 2.0, -75.0, 0.0)
    met = _px(sheet, ext, 2.0, 0.0, 0.0)
    empty = _px(sheet, ext, 2.0, 140.0, 0.0)
    assert goes[3] == 255 and goes[0] > 150 > goes[2], \
        "GOES ground is not the feed's own pixels at full opacity"
    assert met[3] == 255 and met[2] > 150 > met[0], \
        "Meteosat ground is not its own rendering"
    assert empty[3] == 0, "ground no bird covers was invented"
    # the SLIDER half was asked for GeoColor off the full disk
    assert ("goes-19", "geocolor", "full_disk") in sm.slider_calls


def test_the_imagery_seam_is_the_nadir_merge_not_paint_order(sm):
    """GOES is written first and must still lose the ground the Meteosat is
    closer to -- the cloud mosaic's rule, kept: the seam sits where the two
    disks are equally foreshortened."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, _got, _st, _f, _cov = GO._imagery_mosaic(ext, 2.0)
    near_met = _px(sheet, ext, 2.0, -20.0, 0.0)     # 20 from MET, 55 from GOES
    near_goes = _px(sheet, ext, 2.0, -60.0, 0.0)    # 15 from GOES, 60 from MET
    assert near_met[2] > 150 > near_met[0], "the far bird kept the pixel"
    assert near_goes[0] > 150 > near_goes[2], "the near bird lost its own"


def test_the_imagery_limb_fades_like_the_cloud_layers(sm):
    """The outer ring of a disk is smeared, foreshortened imagery whichever
    reading is taken off it. Between the fade's two rails the alpha is
    partial; past the far rail the pixel is gone."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, _got, _st, _f, _cov = GO._imagery_mosaic(
        ext, 2.0, birds=["goes-19"])
    mid = _px(sheet, ext, 2.0, -75.0, 64.0)         # ~64 deg from nadir
    gone = _px(sheet, ext, 2.0, -75.0, 78.0)        # past the 70-deg rail
    assert 0 < mid[3] < 255, "the limb is not fading"
    assert gone[3] == 0, "the far limb still drew"


def test_the_meteosats_ride_their_own_full_colour_view(sm):
    """No GeoColor exists for them, and no fit is honest here -- each bird is
    asked for its own day/night rendering through the cfg sector_map itself
    declares, so a layer rename upstream lands in one place."""
    GO._imagery_mosaic([-180.0, 180.0, -85.0, 85.0], 2.0,
                       birds=["meteosat-0deg"])
    assert sm.eumet_calls, "the Meteosat was never asked"
    sid, cfg = sm.eumet_calls[0]
    assert sid == "meteosat-0deg"
    assert cfg == _FakeSM._EUMETVIEW_LAYERS["meteosat-0deg"]


def test_imagery_mode_ships_opaque_full_colour_sheets(sm):
    """The wire says what the layer IS: `opaque` is what the viewer reads to
    draw the picture at 100%, and the PNG keeps its color -- a grey+alpha
    encode (the cloud sheet's trade) would throw the imagery away."""
    import base64
    import io
    from PIL import Image
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY)
    assert out["opaque"] is True
    assert out["mode"] == GO.SAT_MODE_IMAGERY
    assert out["label"] == "GeoColor imagery"
    assert out["valid"] == "2026-09-06 12:10 UTC"
    assert "fitted" not in out["source"]
    back = np.asarray(Image.open(io.BytesIO(
        base64.b64decode(out["sheets"][0]["img"]))).convert("RGBA"))
    px = back[170, 210]                    # lon -75, lat 0 at 2 px/deg
    assert px[0] > 150 > px[2], "the mosaic came back colorless"


def test_cloud_mode_is_untouched_by_the_new_flag():
    """The mesoanalysis globe's layer must not grow an opaque switch it
    never asked for -- its bundle stays exactly what it was."""
    def _mosaic(extent, ppd, max_tiles=12, birds=None, fits=None):
        w, h = GO._sheet_size(extent, ppd)
        return (np.zeros((h, w, 4), "uint8"), ["goes-19"], ["00:00 UTC"],
                {}, np.ones((h, w), "float32"))

    with mock.patch.object(GO, "_cloud_mosaic", _mosaic):
        out = GO.satellite()
    assert out["label"] == "Cloud tops (IR window)"
    assert "opaque" not in out and "mode" not in out


def test_an_imagery_fine_sheet_missing_a_bird_is_still_dropped(sm):
    """The coverage guard is the flow's, not the cloud mosaic's: a fine
    imagery sheet that lost a bird would read as bare ground at exactly the
    zoom someone went there to look, so it is dropped the same way."""
    calls = []
    real = GO._imagery_mosaic

    def _mosaic(extent, ppd, max_tiles=12, birds=None, fits=None,
                product=GO.IMAGERY_PRODUCT):
        got = real(extent, ppd, max_tiles=max_tiles, birds=birds,
                   fits=fits, product=product)
        calls.append(extent)
        if len(calls) > 1:              # the focus pass: half the ground
            sheet, birds_got, stamps, fits2, cov = got
            cov = cov.copy()
            cov[:, cov.shape[1] // 2:] = 0.0
            return sheet, birds_got, stamps, fits2, cov
        return got

    with mock.patch.object(GO, "_imagery_mosaic", _mosaic):
        out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                           focus=[-100, -80, 30, 45])
    assert len(calls) == 2, "the focus pass never ran"
    assert len(out["sheets"]) == 1, "a half-blind fine sheet was shipped"


def test_the_bundle_carries_the_sat_mode_through():
    seen = {}

    def _sat(extent, product=None, ppd=None, focus=None, mode=None):
        seen["mode"] = mode
        return {"label": "x", "sheets": [], "valid": "", "source": "",
                "birds": []}

    with mock.patch.object(GO, "satellite", _sat):
        GO.bundle(want=("sat",), sat_mode=GO.SAT_MODE_IMAGERY)
    assert seen["mode"] == GO.SAT_MODE_IMAGERY


def test_the_cli_speaks_imagery(tmp_path):
    """The panel fetches through the CLI, so --sat-mode has to reach
    bundle() -- and the default stays cloud, because the meso launcher's
    argv predates the flag."""
    seen = {}

    def _bundle(extent=None, want=(), sat_product=None, sat_ppd=None,
                radar_ppd=None, focus=None, sat_mode=None):
        seen["mode"] = sat_mode
        return {"built": "2026-09-06T00:00:00Z"}

    out = tmp_path / "b.json"
    with mock.patch.object(GO, "bundle", _bundle):
        GO.main([str(out), "--want", "sat", "--sat-mode", "imagery"])
        assert seen["mode"] == GO.SAT_MODE_IMAGERY
        GO.main([str(out), "--want", "sat"])
        assert seen["mode"] == GO.SAT_MODE_CLOUD


# ---------------------------------------------------------------------------
# The page builder
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def satpage(tmp_path_factory):
    return fb_sat_globe.emit(str(tmp_path_factory.mktemp("srg")))


def test_the_page_is_chrome_and_carries_no_weather(satpage):
    """Rule 2. The page frames the planet with nothing on it -- no tiles,
    the bare-relief flag up -- because everything live arrives on the
    overlay wire. A page that baked imagery in would go stale in ten
    minutes and cost a 17 MB rebuild to freshen."""
    with open(satpage, encoding="utf-8") as fh:
        html = fh.read()
    i = html.index('<script type="application/json" id="fb-data">')
    j = html.index("</script>", i)
    data = json.loads(html[i:j].split(">", 1)[1])
    assert data["tiles"] == []
    assert data["meta"]["bare_relief"] is True
    assert data["meta"]["title"] == "Satellite & Radar — Live"
    assert "sat" not in data and "overlays" not in data
    # baked self-contained like every globe: the coast net is in the page,
    # not a placeholder waiting for one
    assert "var COAST" in html and "__FB_COAST_JS__" not in html


# ---------------------------------------------------------------------------
# The viewer, censused under node
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


IMG_BUNDLE = {
    "built": "2026-09-06T12:10:00Z",
    "sat": {"label": "GeoColor imagery", "valid": "12:10 UTC",
            "source": "CIRA SLIDER", "mode": "imagery", "opaque": True,
            "birds": ["goes-19"],
            "sheets": [{"img": "AAAA", "extent": [-180, 180, -85, 85],
                        "valid": "12:10 UTC", "source": "world"}]},
    "radar": {"label": "Base reflectivity", "valid": "12:12 UTC",
              "source": "MRMS",
              "sheets": [{"img": "BBBB", "extent": [-180, 180, -85, 85],
                          "valid": "12:12 UTC", "source": "RainViewer"}]},
}


def _run(page, script, width=1280, height=800):
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      var self = this;
      this.onload = null; this.onerror = null;
      this.width = 1440; this.height = 680;
      Object.defineProperty(this, 'src', {set: function () {
        if (self.onload) self.onload();
      }});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    const BUNDLE = %s;
    function rack() {
      var m = r.el('lay').innerHTML.match(/data-k="([a-z]+)"/g) || [];
      return m.map(x => x.slice(8, -1));
    }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(page)), width, height,
           json.dumps(IMG_BUNDLE), script)
    res = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_bare_page_opens_as_a_globe_and_takes_the_bundle(satpage):
    """A payload with no tiles frames the PLANET (the viewer's own
    tile-less rule), so the page opens orthographic -- and the live bundle
    installs into it exactly as it does over an analysis."""
    got = _run(satpage, """
      const mode = r.window.FB_BENCH(1).mode;
      const state = r.window.FB_OVERLAY(BUNDLE);
      const dead = (r.el('lay').innerHTML.match(
          /class="dead"[^>]*data-k="([a-z]+)"/g) || [])
          .map(x => x.match(/data-k="([a-z]+)"/)[1]);
      console.log(JSON.stringify({mode: mode, state: state,
                                  rows: rack(), dead: dead}));
    """)
    assert got["mode"] == "ortho"
    assert got["state"]["sat"] == "12:10 UTC"
    assert got["state"]["radar"] == "12:12 UTC"
    assert "sat" in got["rows"] and "radar" in got["rows"]
    # the sheets-shaped bundle is the modern wire; keying the radar row on
    # the legacy single-picture `.img` gave every LIVE bundle a dead
    # disabled row -- echoes on the map the rack refused to switch off
    assert "radar" not in got["dead"], "a live radar bundle drew a dead row"


def test_an_opaque_layer_composites_at_full_alpha(satpage):
    """Rule 1's viewer half. The bundle says the imagery IS the product,
    and the viewer believes it: 1.0 where the cloud veil draws at the house
    0.85 -- and only for the layer that said so."""
    got = _run(satpage, """
      r.window.FB_OVERLAY(BUNDLE);
      const opaque = {sat: r.window.FB_OV_ALPHA('sat'),
                      radar: r.window.FB_OV_ALPHA('radar')};
      const veil = BUNDLE.sat;
      delete veil.opaque; delete veil.mode;
      r.window.FB_OVERLAY(BUNDLE);
      const cloud = {sat: r.window.FB_OV_ALPHA('sat')};
      console.log(JSON.stringify({opaque: opaque, cloud: cloud}));
    """)
    assert got["opaque"]["sat"] == 1
    assert got["opaque"]["radar"] == 0.92, "opacity leaked across layers"
    assert got["cloud"]["sat"] == 0.85


def test_the_rack_names_the_layer_for_what_it_is(satpage):
    got = _run(satpage, """
      r.window.FB_OVERLAY(BUNDLE);
      console.log(JSON.stringify(
          {html: r.el('lay').innerHTML.indexOf('GeoColor imagery') >= 0}));
    """)
    assert got["html"], "the rack row does not say what the satellite shows"


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def started(monkeypatch):
    """Every QProcess this module might start, RECORDED rather than run --
    a panel test must not spawn a real five-bird mosaic build."""
    from PyQt6.QtCore import QProcess
    seen = []
    monkeypatch.setattr(QProcess, "start",
                        lambda self, *a: seen.append(tuple(a)))
    return seen


@pytest.fixture(scope="module")
def panel():
    """One SatRadGlobePanel, no launcher: unlike the meso pane it is
    self-contained -- its loop, its bundle file and its switches all live on
    the widget, which is the point the twin note in its docstring makes."""
    global _APP
    from PyQt6.QtWidgets import QApplication
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    _APP = QApplication.instance() or QApplication(["frostbyte-tests"])
    return frostbyte_gui.SatRadGlobePanel()


@pytest.fixture
def sent(panel, monkeypatch):
    seen = []

    def _run(js, cb=None):
        seen.append(js)
        if cb is not None:
            cb(None)
        return True

    monkeypatch.setattr(panel, "_run_js", _run)
    return seen


def test_the_imagery_tab_opens_with_the_sky_on(panel):
    """The OPPOSITE default from the meso pane's all-off switches, on
    purpose: there the overlays decorate an analysis someone chose; here
    the imagery and the echoes ARE the tab. Hazards stay opt-in -- a
    US-only feed on a worldwide instrument."""
    assert panel.wanted() == ("sat", "radar")
    assert not panel.sw_nws.isChecked()


def test_the_fetch_speaks_imagery_and_keeps_its_own_bundle(panel, started):
    """Rules 1 and 3 at the panel's mouth: the subprocess argv carries
    --sat-mode imagery, and the bundle path is satrad_overlay.json -- never
    the meso pane's overlay.json, which holds the other reading."""
    try:
        panel._start_fetch(("sat", "radar"), panel._bundle_path(),
                           [-100.0, -80.0, 30.0, 45.0], True)
        assert started, "no fetch was started"
        _exe, argv = started[-1]
        assert "--sat-mode" in argv and "imagery" in argv
        assert "--focus" in argv
        assert os.path.basename(panel._bundle_path()) == "satrad_overlay.json"
    finally:
        panel._proc = None


def test_a_fresh_aimed_bundle_is_not_refetched(panel, started):
    panel._start_fetch(("sat",), panel._bundle_path(), None, False)
    assert not started, "a fresh bundle with an unmoved view refetched"
    assert panel._proc is None


def test_the_drift_test_is_the_launchers(panel):
    """First look always fetches; standing still does not; zooming past the
    ratio does -- the meso loop's exact policy, on this pane's own memory."""
    box = [-100.0, -80.0, 30.0, 45.0]
    panel._focus = None
    assert panel._drifted(box) is True, "the first look did not fetch"
    panel._focus = list(box)
    assert panel._drifted(box) is False
    assert panel._drifted([-99.0, -81.0, 30.5, 44.5]) is False
    assert panel._drifted([-95.0, -85.0, 34.0, 41.0]) is True, "a zoom hid"
    assert panel._drifted(None) is False
    panel._focus = None


def test_a_switch_drives_the_viewers_layers_hard(panel, sent):
    """A real gesture overrules a rack choice; the NWS switch fans out to
    the four hazard layers exactly as the meso panel's does."""
    panel.sw_nws.blockSignals(True)     # drive the handler, not the widget
    try:
        panel._on_toggled("nws", True)
    finally:
        panel.sw_nws.blockSignals(False)
    for layer in ("wwa", "spcww", "disc", "otlk"):
        assert [j for j in sent if "'%s', true" % layer in j], layer
    assert not [j for j in sent if ", true, true" in j], "the gesture was soft"


def test_the_re_arm_is_soft(panel, sent):
    panel._push_layers()
    assert [j for j in sent if "'sat', true, true)" in j]
    assert [j for j in sent if "'wwa', false, true)" in j]
    assert not [j for j in sent if "'sat', true);" in j]


def test_the_bundle_push_escapes_the_script_closer(panel, tmp_path,
                                                   monkeypatch, sent):
    """The blob is pasted into a <script>-hosted call; a '</' in a headline
    would end the element early. The meso loop's rule, kept."""
    p = tmp_path / "satrad_overlay.json"
    p.write_text('{"sat": {"label": "a</script>b", "sheets": []}}')
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    panel._fetch_done(("sat",), 0, [-100.0, -80.0, 30.0, 45.0])
    assert "</" not in panel._blob.replace("<\\/", "")
    assert panel._have == ("sat",)
    assert panel._focus == [-100.0, -80.0, 30.0, 45.0]
    assert [j for j in sent if "FB_OVERLAY(" in j]
    panel._blob, panel._have, panel._focus, panel._stamp = "", (), None, None


# ---------------------------------------------------------------------------
# The tab
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def gui():
    global _APP
    from PyQt6.QtWidgets import QApplication
    _APP = QApplication.instance() or QApplication(["frostbyte-tests"])
    return frostbyte_gui.WeatherLauncherApp()


def test_the_globe_sub_tab_is_appended_current_and_lazy(gui):
    """Rule 4, plus the two boot rules: the tab OPENS on the globe without
    reordering the pages the state file keys by index, and no
    QWebEngineView exists until _enable_satrad_globe says the window is up
    -- construction must stay cheap for every test that builds a launcher
    and never looks at this tab."""
    sub = gui.satrad_subtabs
    names = [sub.tabText(i).replace("&", "") for i in range(sub.count())]
    assert names == ["Satellite", "Radar", "Globe"], \
        "the saved picker-state paths key on the first two indexes"
    assert sub.currentIndex() == names.index("Globe")
    assert gui.satrad_globe is None, "a web view was built mid-construction"
    import frostbyte_gui
    assert "Globe" in frostbyte_gui.SATRAD_SUBTAB_HINTS

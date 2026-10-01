"""The analysis rota: the Charts page's Analysis side, already made.

Evan, 2026-09-18: "i want the products produced from the analysis charts tab
to be shown in the same tab here. also, I'd like if it were something that
was automatically made like the globe analysis and forecast charts".

Two tiers, both cheap. fb_ana_rota is plain bookkeeping and is tested as
such. The lane (frostbyte_gui._ana_*) is tested on a stand-in owner that
BORROWS the launcher's methods — no launcher, no subprocess: _ana_build is
the seam, and every test here is about what reaches it, or does not.
"""
# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QComboBox, QWidget       # noqa: E402

import frostbyte_gui as G                                          # noqa: E402
import fb_ana_rota as R                                            # noqa: E402
import fb_codmodels                                                # noqa: E402


# ---------------------------------------------------------------------------
# the bookkeeping
# ---------------------------------------------------------------------------
def _eng(script):
    """The engine-wide epoch mark `script` carries, or "" — read off the
    rota's own table so a bump does not rewrite these tests."""
    mark = R.SCRIPT_EPOCH.get(script)
    return f" @{script}-{mark}" if mark else ""


def test_the_key_is_the_command_without_the_interpreter():
    a = R.key(["/venv/bin/python3", "/x/weather_maps.py", "temp850", "--sector", "NW"])
    b = R.key(["/usr/bin/python", "/y/weather_maps.py", "temp850", "--sector", "NW"])
    assert a == b == ("weather_maps.py temp850 --sector NW @all-" + R.EPOCH_ALL
                      + _eng("weather_maps.py"))
    assert R.key(["py", "weather_maps.py", "temp850"]) != a, "the sector fell out of the key"
    assert R.key([]) == ""


def test_what_was_made_is_read_from_the_childs_own_lines():
    log = ("fetching RAP…\n✅ Map Saved: /p/a.png\nnoise .png\n"
           "✅ Generated /p/b.png\n✅ Map Saved: /p/a.png\n")
    assert R.reported(log) == ["/p/a.png", "/p/b.png"]


def test_a_chart_is_filed_found_and_goes_stale(tmp_path):
    root = str(tmp_path)
    png = tmp_path / "wind300.png"
    png.write_bytes(b"x")
    assert R.register(root, "k", [str(png)], label="300 mb Wind Speed", now=1000.0)
    assert R.lookup(root, "k")["paths"] == [str(png)]
    assert R.lookup(root, "k", max_age=3600, now=2000.0) is not None
    assert R.lookup(root, "k", max_age=3600, now=1000.0 + 3601) is None, "never goes stale"
    assert R.lookup(root, "k") is not None, "a stale chart is still a chart to look at"
    png.unlink()
    assert R.lookup(root, "k") is None, "a record outlived its file"


def test_a_build_that_made_nothing_files_nothing(tmp_path):
    assert R.register(str(tmp_path), "k", ["/nowhere/a.png"]) is None
    assert R.register(str(tmp_path), "k", []) is None
    assert R.load(str(tmp_path)) == {}


def test_the_next_chart_is_the_first_stale_one_not_cooling(tmp_path):
    root = str(tmp_path)
    png = tmp_path / "a.png"
    png.write_bytes(b"x")
    R.register(root, "fresh", [str(png)], now=1000.0)
    cands = [("fresh", 1), ("cooling", 2), ("stale", 3)]
    fails = {"cooling": (1, 5000.0)}
    assert R.pick(cands, root, 3600, fails=fails, now=1100.0) == ("stale", 3)
    assert R.pick(cands, root, 3600, fails=fails, now=6000.0) == ("fresh", 1)
    assert R.pick([("fresh", 1)], root, 3600, now=1100.0) is None


def test_a_never_built_chart_goes_before_a_stale_one_and_stalest_first(tmp_path):
    """The walk is the row's whole catalog, longer than a refresh: "first
    stale in order" would re-render the head hourly and never reach the tail."""
    root = str(tmp_path)
    png = tmp_path / "a.png"
    png.write_bytes(b"x")
    R.register(root, "screen", [str(png)], now=9000.0)
    R.register(root, "old", [str(png)], now=2000.0)
    R.register(root, "older", [str(png)], now=1000.0)
    cands = [("screen", 0), ("old", 1), ("older", 2), ("never", 3)]
    assert R.pick(cands, root, 3600, now=9100.0) == ("never", 3)
    assert R.pick(cands[:3], root, 3600, now=9100.0) == ("older", 2)
    # ...but the chart ON SCREEN outranks both.
    assert R.pick(cands, root, 3600, now=99000.0) == ("screen", 0)


# ---------------------------------------------------------------------------
# the lane
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Page:
    def __init__(self):
        self._mode = "Analysis"
        self.refreshed = 0
        self.said = []

    def _region_spec(self):
        return ("eu", "EU", "EU")

    def refresh(self):
        self.refreshed += 1

    def _say(self, text):
        self.said.append(text)


class Owner(QWidget):
    """One analysis row and the launcher's own lane methods."""
    _MESO_MENU_ROWS = {"eu": ("eu_map_group", "eu_map_type", "on_run_eu")}
    for _n in ("_spawn_job", "_error", "_ana_command", "_ana_row", "_ana_spec",
               "_ana_candidates", "_ana_lookup", "_ana_state", "_ana_aim",
               "_ana_tick", "_ana_done", "_ana_read", "_ana_say_failed",
               "_fan_complaint"):
        # Off __dict__, not getattr: _fan_complaint is a @staticmethod, and
        # getattr hands back the bare function — which a class body then
        # binds as an ordinary method, so `self` arrives as its first
        # argument. test_fan_rota.Card borrows the same way for the same
        # reason.
        locals()[_n] = G.WeatherLauncherApp.__dict__[_n]
    del _n

    def __init__(self):
        super().__init__()
        self.eu_map_group = QComboBox(self)
        self.eu_map_group.addItems(["Upper Air"])
        self.eu_map_type = QComboBox(self)
        self.eu_map_type.addItems(["300 mb Wind Speed", "500 mb Wind Speed",
                                   "No Such Chart"])
        self.moves = []
        self.eu_map_type.currentTextChanged.connect(self.moves.append)
        self.model_browser = Page()
        self.fan_prebuild_enabled = True
        self._runners = set()
        self._recent_pending = None
        self.built = []
        self.cards = []

    def _make_job_card(self, *a, **k):          # a real run would make one
        self.cards.append(a)
        raise AssertionError("the rota started a JOB")

    def on_run_eu(self):
        sub = {"300 mb Wind Speed": "wind300",
               "500 mb Wind Speed": "wind500"}.get(self.eu_map_type.currentText())
        if sub is None:
            self._error("Script not found: nothing")
            return
        self._spawn_job(["py", "eu_weather_maps.py", sub],
                        output_image_name="DYNAMIC_CONUS")

    def _ana_build(self, spec):
        self.built.append(spec)
        self._ana_proc = object()
        self._ana_spec_now = spec
        self._ana_out = []


@pytest.fixture
def owner(app, tmp_path, monkeypatch):
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(G, "_may_start_lane", lambda *a, **k: True)
    monkeypatch.setattr(G.QMessageBox, "critical",
                        lambda *a, **k: pytest.fail("the rota raised a dialog"))
    return Owner()


def _land(owner, tmp_path, name="eu_wind300.png", code=0):
    """The lane in flight finishes, having saved `name`."""
    spec = owner._ana_spec_now
    png = tmp_path / name
    png.write_bytes(b"x")
    owner._ana_out = [f"✅ Map Saved: {png}\n"]
    owner._ana_done(spec, code, owner._ana_proc)
    return png


def test_asking_a_row_for_its_command_runs_nothing_and_moves_nothing(owner):
    assert owner._ana_command("eu") == ["py", "eu_weather_maps.py", "wind300"]
    assert owner._ana_command("eu", "500 mb Wind Speed") == \
        ["py", "eu_weather_maps.py", "wind500"]
    assert owner._ana_command("eu", "No Such Chart") is None, "and no dialog"
    assert owner.eu_map_type.currentText() == "300 mb Wind Speed"
    assert owner.moves == [] and owner.cards == []
    assert owner._cmd_capture is None, "capture left on: the next Generate would run nothing"


def test_a_pick_builds_the_chart_on_screen_at_once(owner):
    owner._ana_aim()
    assert [b["label"] for b in owner.built] == ["300 mb Wind Speed"]
    assert owner.built[0]["key"] == ("eu_weather_maps.py wind300 @all-"
                                     + R.EPOCH_ALL + " @"
                                     + R.CHART_EPOCH["wind300"])
    assert owner._ana_state()[0] == "building"


def test_the_queued_sentence_does_not_name_the_same_chart_twice(owner):
    """The lane is on this product for another sector or row: the keys
    differ, the names do not, and "Rendering Surface Analysis first; Surface
    Analysis is next" read as a stammer (Evan's screen, 2026-10-01)."""
    owner._ana_aim()
    busy = dict(owner._ana_spec_now)
    owner._ana_spec_now = dict(busy, key=busy["key"] + " --sector se")
    word, said = owner._ana_state()
    assert word == "queued"
    assert said == "Rendering another 300 mb Wind Speed first; this one is next."
    owner._ana_spec_now = dict(busy, key="other", label="500 mb Wind Speed")
    assert owner._ana_state()[1] == ("Rendering 500 mb Wind Speed first; "
                                     "300 mb Wind Speed is next.")


def test_a_click_builds_with_the_switch_off_but_the_walk_does_not(owner, tmp_path):
    owner.fan_prebuild_enabled = False
    owner._ana_tick()
    assert owner.built == [], "off means off"
    owner._ana_aim()
    assert [b["label"] for b in owner.built] == ["300 mb Wind Speed"]
    _land(owner, tmp_path)
    owner._ana_tick(asked=True)
    assert len(owner.built) == 1, "with the switch off the rota walked the group anyway"


def test_a_landed_chart_is_what_the_page_shows_and_the_walk_goes_on(owner, tmp_path):
    owner._ana_aim()
    png = _land(owner, tmp_path)
    assert owner._ana_lookup()["paths"] == [str(png)]
    assert owner.model_browser.refreshed >= 1, "the page never heard it landed"
    assert owner._ana_state()[0] == "fresh"
    owner._ana_aim()
    assert len(owner.built) == 1, "a current chart was rendered again on a click"
    # the background tick: the row has to be settled first, then the NEXT of
    # the group is built — the list the reader clicks down
    owner._ana_seen = (owner._ana_spec()["key"], time.time() - G.FAN_SETTLE_S - 1)
    owner._ana_tick()
    assert [b["label"] for b in owner.built] == ["300 mb Wind Speed", "500 mb Wind Speed"]


def test_generate_renders_a_current_chart_again(owner, tmp_path):
    owner._ana_aim()
    _land(owner, tmp_path)
    owner._ana_aim(force=True)
    assert [b["label"] for b in owner.built] == ["300 mb Wind Speed"] * 2


def test_a_pick_is_built_even_when_every_background_slot_is_taken(owner, monkeypatch):
    """0.5.0, first launch of the installed app: the tropical tracker and two
    globe builders held all three slots, the pick was refused on the count,
    nothing asked again as a click, and the page sat empty saying the chart
    'renders in the background'. The walk still waits its turn."""
    asked_as = []

    def full(*_a, **kw):
        asked_as.append(kw.get("who"))
        return False
    monkeypatch.setattr(G, "_may_start_lane", full)
    owner._ana_tick()
    owner._ana_seen = (owner._ana_seen[0], 0.0)          # settled
    owner._ana_tick()
    assert owner.built == [], "the background walk ignored a full budget"
    assert asked_as == ["analysis"], "the walk must ask by name, to take its turn"
    owner._ana_aim()
    assert [b["label"] for b in owner.built] == ["300 mb Wind Speed"]
    assert owner._ana_state()[0] == "building"


def test_the_users_own_run_and_a_busy_lane_are_not_raced(owner):
    owner._runners = {object()}
    owner._ana_aim()
    assert owner.built == []
    assert owner._ana_state()[0] == "user_run"
    owner._runners = set()
    owner._ana_aim()
    owner._ana_tick(asked=True)
    assert len(owner.built) == 1, "a second lane was started beside the first"


def test_exit_zero_with_no_chart_cools_down_instead_of_looping(owner):
    owner._ana_aim()
    spec, proc = owner._ana_spec_now, owner._ana_proc
    owner._ana_out = ["rendered fine, honest\n"]
    owner._ana_done(spec, 0, proc)
    assert owner._ana_lookup() is None
    assert owner._ana_state()[0] == "cooldown"
    owner._ana_tick(asked=True)
    assert [b["label"] for b in owner.built][1:] == ["500 mb Wind Speed"], \
        "the same empty render was started again instead of the next chart"


# ---------------------------------------------------------------------------
# the page's host
# ---------------------------------------------------------------------------
class HostOwner(QWidget):
    _MAPWIN_REGION_ROW = G.WeatherLauncherApp._MAPWIN_REGION_ROW
    _MESO_MENU_ROWS = {"eu": ("eu_map_group", "eu_map_type", "on_run_eu")}

    def __init__(self, png):
        super().__init__()
        self.eu_map_group = QComboBox(self)
        self.eu_map_group.addItems(["Upper Air"])
        self.eu_map_type = QComboBox(self)
        self.eu_map_type.addItems(["300 mb Wind Speed"])
        self.fcst_region = QComboBox(self)
        self.fcst_region.addItems(["CONUS", "EU"])
        self.fcst_region.setCurrentText("EU")
        self._meso_row_groups = {"eu": {"Upper Air": ["300 mb Wind Speed"]}}
        self.png = png
        self.aimed = []
        self.ran = 0
        self.kept = []

    def on_run_eu(self):
        self.ran += 1

    def _ana_lookup(self, fresh=False):
        return {"paths": [self.png], "at": 0.0, "label": ""} if self.png else None

    def _ana_aim(self, force=False):
        self.aimed.append(force)

    def _ana_state(self):
        return ("building", "Rendering 300 mb Wind Speed…") if not self.png else ("fresh", "")

    def _keep_preview(self, path):
        self.kept.append(path)
        return "/out/eu/" + os.path.basename(path)


def test_the_page_shows_the_rotas_chart_and_never_presses_the_rows_generate(app, tmp_path):
    png = tmp_path / "eu_wind300.png"
    png.write_bytes(b"x")
    o = HostOwner(None)
    mb = fb_codmodels.ModelBrowser(o)
    mb._pick_mode("Analysis")
    assert o.aimed == [False] and o.ran == 0, "a pick pressed the row's Generate"
    st = mb.payload()
    assert st["built"] == {} and st["building"].startswith("Rendering")
    assert "Preview" not in st["empty"] and "Rendering" in st["empty"]

    o.png = str(png)
    st = mb.payload()
    assert list(st["built"]) == ["0"]
    assert st["built"]["0"].startswith("file://") and "?v=" in st["built"]["0"], \
        "a chart re-rendered under the same name would sit behind the old pixels"
    assert st["building"] == ""

    mb.apply_event({"kind": "generate", "what": "analysis"})
    assert o.aimed == [False, True] and o.ran == 0, \
        "the Analysis side's Generate ran a job instead of the lane"
    mb.apply_event({"kind": "save", "hour": 0})
    assert o.kept == [str(png)], "💾 on the Analysis side kept nothing"


def test_the_walk_is_the_whole_catalog_not_just_the_open_group(owner):
    """Evan, 2026-09-18: "i meant ALL of the analysis here. not just the
    first product that happens to be there"."""
    owner._meso_row_groups = {"eu": {
        "Upper Air": ["300 mb Wind Speed", "500 mb Wind Speed"],
        "Surface": ["Far Chart"],
        "Severe 14-Day": ["Never Walked"]}}
    sub = {"Far Chart": "far", "Never Walked": "never"}
    inner = owner.on_run_eu

    def on_run_eu():
        name = owner.eu_map_type.currentText()
        if name in sub:
            owner._spawn_job(["py", "eu_weather_maps.py", sub[name]],
                             output_image_name="DYNAMIC_CONUS")
        else:
            inner()
    owner.on_run_eu = on_run_eu
    labels = [c["label"] for c in owner._ana_candidates()]
    assert labels == ["300 mb Wind Speed", "500 mb Wind Speed", "Far Chart"]
    # The lent label went back, and nobody heard the combo move.
    items = [owner.eu_map_type.itemText(i)
             for i in range(owner.eu_map_type.count())]
    assert "Far Chart" not in items and owner.moves == []
    assert owner.eu_map_type.currentText() == "300 mb Wind Speed"


class UsPage(Page):
    def _region_spec(self):
        return ("conus", "CONUS", "CONUS")


class UsOwner(Owner):
    """The United States row, whose catalog moves with its SECTOR: RAP's
    whole list inside the CONUS box, the GFS adapter's shorter one on
    Alaska, Hawaii, Puerto Rico and the overview. The real
    _analysis_row_groups decides which, borrowed like the lane methods."""
    _MESO_MENU_ROWS = {"conus": ("conus_map_group", "conus_map_type",
                                 "on_run_conus")}
    _ANA_POLAR_SCRIPT = G.WeatherLauncherApp._ANA_POLAR_SCRIPT
    for _n in ("_analysis_row_groups", "_ana_is_polar"):
        locals()[_n] = G.WeatherLauncherApp.__dict__[_n]
    del _n
    RAP_ONLY = {"700-500 mb Lapse Rate": "lr75",
                "Sfc-6 km Bulk Shear": "shear6"}
    BOTH = {"300 mb Wind Speed": "wind300", "Surface Analysis (MSLP)": "mslp"}

    def __init__(self):
        super().__init__()
        self.model_browser = UsPage()
        self.conus_map_group = QComboBox(self)
        self.conus_map_group.addItems(["Upper Air"])
        self.conus_map_type = QComboBox(self)
        self.conus_map_type.addItems(["300 mb Wind Speed"])
        self.conus_sector = QComboBox(self)
        self.conus_sector.addItems(["CONUS", "Alaska"])
        self._conus_groups = {
            "conus": {"Upper Air": ["300 mb Wind Speed",
                                    "700-500 mb Lapse Rate"],
                      "Surface": ["Surface Analysis (MSLP)"],
                      "Wind Shear": ["Sfc-6 km Bulk Shear"]},
            "us": {"Upper Air": ["300 mb Wind Speed"],
                   "Surface": ["Surface Analysis (MSLP)"]}}
        # The TABLE of what the row can hold is RAP's, as the launcher's is.
        self._meso_row_groups = {"conus": self._conus_groups["conus"]}

    def set_sector(self, name):
        """The sector moves and the combo is put on the open group of the
        catalog it now offers, as _swap_row_catalog does on the real row."""
        self.conus_sector.setCurrentText(name)
        self.conus_map_type.clear()
        self.conus_map_type.addItems(
            self._analysis_row_groups("conus")["Upper Air"])

    def on_run_conus(self):
        # Like the real handler: outside the box, ANY pick goes to the
        # adapter with the same subcommand name, and the adapter's argparse
        # is the first thing to say it has no such chart.
        name = self.conus_map_type.currentText()
        sub = {**self.RAP_ONLY, **self.BOTH}[name]
        script = ("us_weather_maps.py"
                  if G.us_sector_key(self.conus_sector.currentText())
                  else "weather_maps.py")
        self._spawn_job(["py", script, sub], output_image_name="DYNAMIC_CONUS")


def test_a_us_sector_outside_the_box_walks_the_adapters_list_not_raps(
        app, tmp_path, monkeypatch):
    """Sept. 20-27: 938 lanes died on us_weather_maps.py "invalid choice"
    (98 RAP-only charts: lapse rates, the shear ladder, outlooks, WWA...)
    because the walk read the row's static CONUS table while its sector was
    Alaska. It must walk what the row offers NOW."""
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    o = UsOwner()
    o.set_sector("Alaska")
    asked = [(c["command"][1], c["label"]) for c in o._ana_candidates()]
    assert asked == [("us_weather_maps.py", "300 mb Wind Speed"),
                     ("us_weather_maps.py", "Surface Analysis (MSLP)")], asked
    # Back inside the box the whole RAP list is walked again.
    o.set_sector("CONUS")
    labels = {c["label"] for c in o._ana_candidates()}
    assert set(o.RAP_ONLY) <= labels


# ---------------------------------------------------------------------------
# a chart whose PICTURE changed under an unchanged command line
# ---------------------------------------------------------------------------
def test_a_chart_that_changed_carries_its_epoch_in_both_keys():
    """2026-09-19: the thickness chart gained the boxes and the air-mass
    origin layers in every region and at every forecast hour, with no change
    to any argv. Frames rendered before that must stop answering for it --
    for a fan pinned with --run they would have answered for ever."""
    _all = "@all-" + R.EPOCH_ALL          # the mark EVERY chart carries
    mark = _all + " @" + R.CHART_EPOCH["thickness"]
    ana = R.key(["/py", "/x/atl_weather_maps.py", "thickness"])
    assert ana == "atl_weather_maps.py thickness " + mark
    fan = G.fan_key(["/py", "/x/atl_weather_maps.py", "thickness",
                     "--fhr", "0-36/3", "--animate", "--fps", "8"])
    assert fan == "atl_weather_maps.py thickness " + mark
    pinned = G.fan_key(["/py", "/x/forecast_maps.py", "thickness", "--model",
                        "gfs", "--run", "2026091812", "--fhr", "0-36/3"])
    # ...and that engine's OWN mark rides in front of the chart's, so the
    # tail this checks is the two together
    fcst_mark = (_all + _eng("forecast_maps.py")
                 + " @" + R.CHART_EPOCH["thickness"])
    assert pinned.endswith(fcst_mark) and "--run" in pinned.split(), \
        "a pinned fan is still read as pinned (_fan_keep_s splits the key)"
    # a chart with no entry of its own carries the shared mark, and whatever
    # its ENGINE carries (see SCRIPT_EPOCH), and nothing else
    assert R.key(["/py", "/x/weather_maps.py", "temp850"]) == \
        "weather_maps.py temp850 " + _all + _eng("weather_maps.py")
    assert G.fan_key(["/py", "/x/forecast_maps.py", "vort500", "--model", "gfs",
                      "--fhr", "0-36/3"]) == ("forecast_maps.py vort500 "
                                              "--model gfs " + _all
                                              + _eng("forecast_maps.py"))
    # ...and a command with no script in it is not a chart at all
    assert R.epoch([]) == [] and R.key([]) == ""
    # every chart whose H/L stamps changed that day is on the list: the surface
    # chart, and the four forecast products that draw the stamped MSLP overlay
    import inspect

    import forecast_maps as fm
    for sub in ("mslp", "slpprecip", "cprecip", "ceil", "vis"):
        assert sub in R.CHART_EPOCH, sub
    for run in (fm.run_slpprecip, fm.run_cprecip, fm.run_ceil, fm.run_vis):
        assert "_draw_mslp_overlay(" in inspect.getsource(run)


def test_one_engines_chart_can_move_without_the_others_that_share_its_name():
    """2026-09-19, the same morning: the CONUS surface FORECAST turned out to
    have no H/L stamps at all (forecast_maps.run_mslp drew the isobars and
    never asked for centers), so the "mslp" bump above had retired its frames
    for a chart that had not changed, and Evan opened a fan of eighty-eight
    bare hours: "nothings here". Twelve engines answer to "mslp". Retiring the
    one that changed must not retire the eleven that did not -- they had just
    been rebuilt once that day already."""
    import inspect

    import forecast_maps as fm
    own = ("@all-" + R.EPOCH_ALL + _eng("forecast_maps.py")
           + " @" + R.CHART_EPOCH["forecast_maps.py:mslp"])
    shared = "@all-" + R.EPOCH_ALL + " @" + R.CHART_EPOCH["mslp"]
    assert own != shared
    fcst = ["/py", "/x/forecast_maps.py", "mslp", "--model", "gfs"]
    assert R.key(fcst) == "forecast_maps.py mslp --model gfs " + own
    assert G.fan_key(fcst + ["--fhr", "0-36/3", "--animate"]) == \
        "forecast_maps.py mslp --model gfs " + own
    # the engines that share the word keep the chart mark they had (their own
    # engine mark, if any, rides in front of it)
    for script in ("atl_weather_maps.py", "weather_maps.py", "us_weather_maps.py"):
        assert R.key(["/py", "/x/" + script, "mslp"]) == (
            script + " mslp @all-" + R.EPOCH_ALL + _eng(script)
            + " @" + R.CHART_EPOCH["mslp"])
    assert G.fan_key(["/py", "/x/eu_weather_maps.py", "mslp", "--fhr", "0-36/3"]) \
        == "eu_weather_maps.py mslp " + shared
    # and an engine's own CHART entry never leaks onto another subcommand of
    # it -- the engine-wide mark rides every one of them, which is the point
    # of it being engine-wide
    assert R.epoch(["/py", "/x/forecast_maps.py", "vort500"]) == \
        ["@all-" + R.EPOCH_ALL, _eng("forecast_maps.py").strip()]
    # WHY the frames had to go: the chart stamps now. After the isobars, whose
    # note on the axes is what turns the closed-isobar rule on; before the
    # cities, whose names move off a stamp.
    draw = inspect.getsource(fm.run_mslp)
    at = draw.index("wm.mark_pressure_centers(ax, grid_x, grid_y, g_p")
    assert draw.index("wm.draw_isobars(") < at < draw.index("wm.draw_major_cities(")


def test_an_engine_can_retire_its_whole_catalog_without_touching_another():
    """2026-09-19: weather_maps' CONUS blend swapped its 3 km rung to the
    RRFS — the NAM nest aloft, the HRRR at the surface — so every native
    CONUS analysis is drawn off a different model than the frames on disk,
    and no other engine's is. Forty subcommands in CHART_EPOCH would be forty
    chances to forget one; EPOCH_ALL would re-render the world to fix North
    America. SCRIPT_EPOCH is the third size."""
    assert R.SCRIPT_EPOCH.get("weather_maps.py"), \
        "the CONUS engine's catalog moved and nothing says so"
    mark = _eng("weather_maps.py")
    # it rides EVERY chart that engine draws, whatever the subcommand...
    for sub in ("mslp", "wind300", "surfrh", "theta_e850"):
        assert R.key(["/py", "/x/weather_maps.py", sub]).endswith(mark) or \
            mark in R.key(["/py", "/x/weather_maps.py", sub]), sub
    # ...and on the fan side too, which reads the same table
    assert mark in G.fan_key(["/py", "/x/weather_maps.py", "wind300",
                              "--fhr", "0-36/3", "--animate"])
    # ...and on no other engine, including the ones whose NAME contains it
    for other in ("us_weather_maps.py", "eu_weather_maps.py",
                  "atl_weather_maps.py", "forecast_maps.py"):
        assert mark not in R.key(["/py", "/x/" + other, "mslp"]), other


# ---------------------------------------------------------------------------
# 2026-09-20 — the Analysis side of "its not saying whats wrong either": a
# render that produced no chart, and a row that will not give a command
# ---------------------------------------------------------------------------
def _fail_with(owner, tmp_path, log, code=0):
    """The lane in flight finishes having saved nothing, narrating `log`."""
    spec = owner._ana_spec_now
    owner._ana_out = [log]
    owner._ana_done(spec, code, owner._ana_proc)
    return spec


ENGINE_SAID = ("2026-09-20 05:40:01,001 INFO fetching RAP\n"
               "2026-09-20 05:40:22,009 ERROR The RAP has not posted an "
               "analysis for this hour yet; try the hour before it.\n")


def test_a_render_that_made_no_chart_says_what_the_engine_said(owner, tmp_path):
    """Exit 0 with no ✅ line is a failure, and it used to be a silent one:
    the pane went on saying "300 mb Wind Speed renders in the background and
    appears here" while the rota sat out its cooldown. The engine's own
    sentence is what the reader never had."""
    owner._ana_aim()
    _fail_with(owner, tmp_path, ENGINE_SAID)
    assert owner.model_browser.said, "the page was told nothing"
    assert "RAP has not posted" in owner.model_browser.said[-1]

    # ...and it goes on saying it while the cooldown runs, because that is
    # the whole time the reader is looking at an empty pane.
    word, sentence = owner._ana_state()
    assert word == "cooldown"
    assert "RAP has not posted" in sentence and "tries again in" in sentence

    # A render that works clears it.
    owner._ana_aim(force=True)
    _land(owner, tmp_path)
    assert owner._ana_state()[0] == "fresh"
    assert not owner._ana_failed_why


def test_a_render_with_nothing_to_quote_still_says_it_failed(owner, tmp_path):
    """An engine that dies without a word is still an answer — and a worse
    one, so the page must not go quiet for it."""
    owner._ana_aim()
    _fail_with(owner, tmp_path, "some narration and then nothing\n", code=1)
    assert "rendered no chart" in owner.model_browser.said[-1]
    assert "exit 1" in owner._ana_state()[1]


def test_only_the_chart_on_screen_is_said_but_all_of_it_is_journalled(
        owner, tmp_path, monkeypatch):
    """The walk covers the whole catalog, so a failure three groups down is
    not news anyone asked for — the page speaks for the chart it is showing.
    The JOURNAL takes every one of them: who is looking decides what is said,
    not what a bug report may contain."""
    filed = []
    monkeypatch.setattr(G, "_journal",
                        lambda where, msg, **k: filed.append((where, msg)))
    owner._ana_aim()
    spec = owner._ana_spec_now
    owner.eu_map_type.setCurrentText("500 mb Wind Speed")   # the reader moved
    owner._ana_out = [ENGINE_SAID]
    owner._ana_done(spec, 0, owner._ana_proc)
    assert not owner.model_browser.said, "spoke for a chart nobody is on"
    assert filed and "RAP has not posted" in filed[-1][1]
    assert filed[-1][0] == "analysis: 300 mb Wind Speed"


def test_a_row_that_will_not_give_a_command_says_why(owner, monkeypatch):
    """The row refuses through _error, which the rota intercepts so no dialog
    is raised — and the sentence used to end there as one INFO line, leaving
    the page promising a chart the rota could not even ask for."""
    filed = []
    monkeypatch.setattr(G, "_journal",
                        lambda where, msg, **k: filed.append((where, msg)))
    owner.eu_map_type.setCurrentText("No Such Chart")
    assert owner._ana_spec() is None
    word, sentence = owner._ana_state()
    assert word == "refused"
    assert sentence == "Script not found: nothing"
    assert filed and filed[-1][1] == "Script not found: nothing"

    # ...and a row that CAN answer leaves no stale reason behind it.
    owner.eu_map_type.setCurrentText("300 mb Wind Speed")
    assert owner._ana_spec() is not None
    assert owner._ana_state()[0] != "refused"
    assert not owner._ana_why


def test_a_standing_refusal_is_filed_once_not_once_a_lap(owner, monkeypatch):
    """The walk asks the row for EVERY label in its catalog, and the page
    asks again on every refresh. A row that always refuses would otherwise
    file the same line a few hundred times an hour and bury everything else
    in the journal."""
    filed = []
    monkeypatch.setattr(G, "_journal",
                        lambda where, msg, **k: filed.append((where, msg)))
    owner.eu_map_type.setCurrentText("No Such Chart")
    for _ in range(25):
        owner._ana_spec()
        owner._ana_state()
    assert len(filed) == 1, filed

    # ...and a DIFFERENT reason from the same row is news again.
    owner.on_run_eu = lambda: owner._error("The RAP feed is unreachable")
    owner._ana_spec()
    assert len(filed) == 2
    assert filed[-1][1] == "The RAP feed is unreachable"


# _fan_complaint is shared by both rotas (_fan_say_failed / _ana_say_failed);
# it is exercised here because this is where the engines that trip its
# awkward cases live.
@pytest.mark.parametrize("log,want", [
    # what an engine says on purpose
    ("2026-09-20 05:40:01,001 INFO fetching RAP\n"
     "2026-09-20 05:40:22,009 ERROR The RAP has not posted this hour yet.\n",
     "The RAP has not posted this hour yet."),
    # ...the last one, where it says several
    ("2026-09-20 05:40:01,001 ERROR first\n"
     "2026-09-20 05:40:02,001 ERROR second\n", "second"),
    # a WRONG COMMAND, which never reaches the logger at all — and is our
    # bug rather than the weather's, so it is the one most worth surfacing
    ("usage: eu_weather_maps.py [-h] {mslp,wind300}\n"
     "eu_weather_maps.py: error: argument command: invalid choice: 'thetae850'\n",
     "argument command: invalid choice: 'thetae850'"),
    # a traceback: the worst case, and still better than silence
    ("Traceback (most recent call last):\n"
     "  File \"weather_maps.py\", line 9312, in run_mslp\n"
     "KeyError: 'Pressure_reduced_to_MSL_msl'\n",
     "KeyError: 'Pressure_reduced_to_MSL_msl'"),
    # ...and nothing quotable is "" — the caller says exit code instead
    ("rendering\nstill rendering\n", ""),
    ("", ""),
])
def test_the_engines_own_sentence_is_what_gets_quoted(owner, log, want):
    assert owner._fan_complaint(log.splitlines()) == want

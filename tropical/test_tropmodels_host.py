"""fb_tropmodels.TropicalModelBrowser on a bare owner — the cheap tier (see
test_codmodels_host.py for why): the page's state, its picks landing on the
launcher's meso_* widgets, the rota's gates, and the child's lines filed as
they arrive. No launcher, no browser, no network, no subprocess."""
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
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QComboBox, QLineEdit, QWidget   # noqa: E402

import frostbyte_gui as G                                                  # noqa: E402
import fb_tm_rota                                                          # noqa: E402
import fb_tropmodels                                                       # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Owner(QWidget):
    _normalize_storm_id = staticmethod(G.WeatherLauncherApp._normalize_storm_id)

    def __init__(self):
        super().__init__()

        def combo(items, current=None, editable=False):
            c = QComboBox(self)
            c.setEditable(editable)
            c.addItems(items)
            if current:
                c.setCurrentText(current)
            return c
        self.meso_storm = QLineEdit("WP242026", self)
        self.meso_model = combo([m + s for s in ("", "-Parent")
                                 for m, _k in fb_tm_rota.MODELS], "HAFS-A")
        self.meso_product = combo([lab for lab, _k in fb_tm_rota.PRODUCTS])
        self.meso_cycle = combo(["latest"])
        self.meso_fhr = combo([str(h) for h in range(0, 127, 6)], editable=True)
        self.meso_rng = G.RangeSlider(0, 126, 6)
        self.meso_fps = QLineEdit("8", self)
        self.meso_anim = G._switch("Animate")
        self._trop_auto_storms = [("WP242026", "DUJUAN", 60), ("AL072026", "GRETA", 45)]
        self._trop_auto_storms_at = 1.0
        self._runners = set()
        self.trop_models_prebuild = True
        self.ran = []
        self.loops = []
        self.kept = []

    def on_run_meso(self):
        self.ran.append((self.meso_cycle.currentText(), self.meso_fhr.currentText(),
                         self.meso_anim.isChecked()))

    def run_meso_loop(self, lo=None, hi=None, step=None, fps=None):
        self.loops.append((lo, hi, step, fps))

    def _update_config(self, **kv):
        self.saved = kv

    def _keep_anim_frame(self, path, label=""):
        self.kept.append((path, label))
        return path


@pytest.fixture
def host(app, tmp_path, monkeypatch):
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    owner = Owner()
    tm = fb_tropmodels.TropicalModelBrowser(owner)
    tm._owner_keep = owner
    yield tm
    tm.shutdown()


def _land(tm, tmp_path, run, hours, product="mslp_wind10"):
    k = fb_tm_rota.key("WP242026", "hfsa", "storm", product)
    fb_tm_rota.note_run(str(tmp_path), k, run, asked_latest=True)
    for h in hours:
        p = tmp_path / f"{product}_{run}_f{h:03d}.png"
        p.write_bytes(b"x" * 5000)
        fb_tm_rota.register(str(tmp_path), k, run, h, str(p))


def test_the_page_is_the_charts_page_with_its_furniture_renamed(host):
    s = host.payload()
    assert s["map"] is False and s["light_png"] is True
    assert "modes" not in s, \
        "the Analysis/Forecast pair left the page; there is nothing to hide"
    assert s["labels"]["brand"] == "Tropical Models" and s["labels"]["region"] == "Storm"
    assert s["region"] == "DUJUAN (WP242026)"
    assert [r["label"] for r in s["regions"]] == ["DUJUAN (WP242026)", "GRETA (AL072026)"]
    assert s["sector_label"] == "Domain" and s["sector"] == "Storm nest"
    assert [m["name"] for m in s["models"]] == ["HAFS-A", "HAFS-B", "HWRF", "HMON"]
    assert s["hours"][:3] == [0, 6, 12] and s["hours"][-1] == 126
    assert s["built"] == {} and "rota renders" in s["empty"]
    assert host.PAGE_FILE != fb_tropmodels.ModelBrowser.PAGE_FILE


def test_built_hours_show_under_the_run_the_engine_named(host, tmp_path):
    _land(host, tmp_path, "2026091806", [0, 6])
    s = host.payload()
    assert sorted(s["built"]) == ["0", "6"] and s["run_stamp"] == "2026091806"
    assert s["key"].endswith("|2026091806")
    assert [i["label"] for i in s["runs"]["items"]] == ["Latest", "20260918 06Z"]
    assert s["runs"]["current"] == "Latest"


def test_a_storm_with_no_id_says_why(host):
    host._owner.meso_storm.setText("")
    s = host.payload()
    assert "Pick a storm" in s["why"] and s["hours"] == []


def test_picks_land_on_the_launchers_widgets(host):
    o = host._owner
    host.apply_event({"kind": "region", "value": "GRETA (AL072026)"})
    assert o.meso_storm.text() == "AL072026"
    host.apply_event({"kind": "model", "value": "HAFS-B"})
    host.apply_event({"kind": "sector", "value": "Parent (synoptic)"})
    assert o.meso_model.currentText() == "HAFS-B-Parent"
    host.apply_event({"kind": "model", "value": "HMON"})
    assert o.meso_model.currentText() == "HMON-Parent"          # the domain survives
    host.apply_event({"kind": "param", "group": "Surface", "label": "Simulated IR"})
    assert o.meso_product.currentText() == "Simulated IR"
    host.apply_event({"kind": "step", "value": "3"})
    host.apply_event({"kind": "window", "lo": 0, "hi": 48})
    assert host.payload()["hours"] == list(range(0, 49, 3))
    host.apply_event({"kind": "run", "value": "20260918 00Z"})
    assert host.payload()["runs"]["current"] == "20260918 00Z"
    host.apply_event({"kind": "run", "value": "Latest"})
    assert host._pin == ""


def test_on_demand_runs_the_launchers_own_meso_model(host, tmp_path):
    _land(host, tmp_path, "2026091806", [0, 6])
    host.payload()
    host.apply_event({"kind": "generate", "what": "still", "hour": 6})
    host.apply_event({"kind": "generate", "what": "fan"})
    assert host._owner.ran == [("20260918 06Z", "6", False), ("20260918 06Z", "6", True)]


def test_a_picked_loop_is_made_as_asked_and_moves_nothing(host, tmp_path):
    """The loop maker on this page is the Charts page's — the same web page
    with its furniture renamed — so a pick here goes the same way: to a run
    of its own, not through the row's range slider, which is the window the
    page is browsing."""
    _land(host, tmp_path, "2026091806", [0, 6])
    host.payload()
    host.apply_event({"kind": "generate", "what": "fan", "lo": 12, "hi": 48,
                      "step": 12, "fps": 5})
    assert host._owner.loops == [(12, 48, 12, 5)]
    assert host._owner.ran == [], "the row's own Generate ran as well"
    assert host._owner.meso_rng.get() == (0, 126), "the page's window moved"


def test_the_loop_maker_is_told_this_pages_cadence_and_rate(host):
    host._step = "3"
    host._owner.meso_fps.setText("15")
    st = host.payload()
    assert st["fan_step"] == 3 and st["fps"] == "15"


def test_save_keeps_the_frame_on_screen(host, tmp_path):
    _land(host, tmp_path, "2026091806", [12])
    host.payload()
    host.apply_event({"kind": "save", "hour": 12})
    assert host._owner.kept and host._owner.kept[0][1] == "F012"


def test_the_switch_is_the_pages_and_is_saved(host):
    host.apply_event({"kind": "fan", "value": False})
    assert host._owner.trop_models_prebuild is False
    assert host._owner.saved == {"trop_models_prebuild": False}
    assert host.payload()["rota"] == "off"


def _arm(host, monkeypatch):
    """Let tick() through its under-pytest guard, with the lane stubbed."""
    jobs = []
    host._test_lane = True
    monkeypatch.setattr(host, "_build", jobs.append)
    return jobs


def test_the_rota_builds_the_page_first_then_walks_the_catalog(host, tmp_path, monkeypatch):
    jobs = _arm(host, monkeypatch)
    host.tick()                                   # first look only notes the recipe
    assert jobs == []
    host.tick(asked=True)
    assert jobs[-1]["product"] == "mslp_wind10" and jobs[-1]["run_token"] == "latest"
    assert jobs[-1]["hours"] == fb_tm_rota.ladder(0, 126, 6)[:fb_tm_rota.CHUNK]
    _land(host, tmp_path, "2026091806", fb_tm_rota.ladder(0, 126, 6))
    host.tick(asked=True)
    assert jobs[-1]["product"] == "mslp_pwat" and jobs[-1]["run_token"] == "2026091806"


def test_the_rota_takes_no_for_an_answer(host, monkeypatch):
    jobs = _arm(host, monkeypatch)
    o = host._owner
    o._runners = {object()}
    host.tick(asked=True)
    o._runners = set()
    o.trop_models_prebuild = False
    host.tick()
    o.trop_models_prebuild = True
    o.meso_storm.setText("EP012026")             # nobody is warning on it
    host._seen = ("EP012026|hfsa|storm|mslp_wind10", 1.0)
    host.tick()
    assert jobs == []
    host.tick(asked=True)                         # ...but a click is a click
    assert len(jobs) == 1


def test_a_pick_is_built_when_every_background_slot_is_taken(host, monkeypatch):
    """The Charts page's bug, on this page too: a pick put to a full budget
    is refused, and no tick is coming that asks again as a pick."""
    jobs = _arm(host, monkeypatch)
    names = []
    monkeypatch.setattr(G, "_may_start_lane",
                        lambda *a, **k: names.append(k.get("who")) and False)
    host.tick()                                   # notes the recipe
    host._seen = (host._seen[0], 1.0)             # settled long ago
    host.tick()
    assert jobs == [] and names == ["tropmodels"], "the walk must wait its turn, by name"
    host.tick(asked=True)
    assert len(jobs) == 1, "a pick was refused by the background budget"


def test_a_pick_carries_its_later_pieces_past_the_budget(host, monkeypatch):
    """A pick started its first piece as a click and left the rest to the
    budget -- the Charts page's bug (frostbyte_gui._fan_is_aimed), here too."""
    jobs = _arm(host, monkeypatch)
    monkeypatch.setattr(G, "_may_start_lane", lambda *a, **k: False)   # full
    spec, _ = host._spec()
    host._seen = (spec["key"], 0.0)               # _aim's mark: a pick
    host.tick()                                   # _done's follow-on
    assert len(jobs) == 1, "a picked product's next piece waited on the budget"


def test_one_build_press_is_the_whole_window(host, tmp_path, monkeypatch):
    """↻ Build pledges the product: the piece after the pressed one is
    started by _done's plain tick, which a full budget (or Auto-update off)
    used to refuse -- a press per piece."""
    jobs = _arm(host, monkeypatch)
    monkeypatch.setattr(G, "_may_start_lane", lambda *a, **k: False)
    host._owner.trop_models_prebuild = False
    host.apply_event({"kind": "build"})
    assert host._pledged
    host.tick()                                   # the follow-on: asked=False
    assert len(jobs) == 1, "a pressed product's next piece waited on the budget"
    _land(host, tmp_path, "2026091806", fb_tm_rota.ladder(0, 126, 6))
    host.tick()
    assert len(jobs) == 1 and not host._pledged, "a whole window kept its pledge"


def test_the_childs_lines_are_filed_as_they_arrive(host, tmp_path):
    spec, _ = host._spec()
    host._job = dict(spec, run_token="latest", hours=[0, 6], got=set(), run_said="")
    p = tmp_path / "f000.png"
    p.write_bytes(b"x" * 5000)
    host._take(f"FAN_RUN 2026091806\nANIM_FRAME 0 0 {p}\nANIM_FR")
    assert host._job["got"] == {0}
    s = host.payload()
    assert list(s["built"]) == ["0"] and s["run_stamp"] == "2026091806"
    host._done(0)
    idx = fb_tm_rota.load(str(tmp_path))[spec["key"]]
    assert "6" in idx["runs"]["2026091806"]["tried"]          # held, not re-asked at once


def test_a_lane_that_makes_nothing_cools_down(host):
    spec, _ = host._spec()
    host._job = dict(spec, run_token="latest", hours=[0], got=set(), run_said="")
    host._done(0)
    assert host._fails[spec["key"]][1] > 0
    assert host.payload()["rota"] == "cooldown"


def test_prebuilt_frames_wear_the_in_app_look_and_on_demand_is_the_broadcast_one(host):
    """Evan, 2026-09-18: the Charts look is "the default within the app for
    those models, and then people can make the broadcast version separately"."""
    assert fb_tropmodels.LANE_ENV.get("FB_LITE") == "1"
    labels = host.payload()["labels"]
    assert "broadcast" in labels["quiet"] and "broadcast" in labels["genhour"].lower()
    # ...and the launcher's own Generate is not one of the Minimal-look scripts,
    # so on_run_meso keeps the plate whatever the Saved look dropdown says
    assert "meso_wpac.py" not in G._MINIMAL_LOOK_SCRIPTS


def test_the_engine_draws_the_slim_header_only_when_lite(monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import meso_wpac
    fig = plt.figure(figsize=(6, 6))
    ax = fig.add_axes([0.05, 0.05, 0.85, 0.85])
    monkeypatch.setattr(meso_wpac, "_lite", lambda: True)
    plated = []
    monkeypatch.setattr(meso_wpac, "_frost_title_header", lambda *a, **k: plated.append(a))
    meso_wpac._header(ax, "HAFS-A — DUJUAN · Sfc MSLP + 10-m wind (F012)", "init 06z · valid 1800Z")
    assert not plated and len(fig.axes) == 1, "the in-app look grew an emblem or a plate"
    assert any("DUJUAN" in t.get_text() for t in fig.texts)
    monkeypatch.setattr(meso_wpac, "_lite", lambda: False)
    meso_wpac._header(ax, "t", "b")
    assert plated, "the broadcast version lost its plate"
    plt.close(fig)


def test_the_slim_header_moves_the_hour_into_the_blue_row(monkeypatch):
    """Evan, 2026-09-19: "i decided to put the forecast hour in the blue text
    part, can you remove it from the white text part of the title"."""
    import meso_wpac
    top, bottom = meso_wpac._hour_to_blue_row(
        "HAFS-A \u2014 DUJUAN \u00b7 Sfc MSLP + 10-m wind (F012)",
        "init 06z Sep 18 \u00b7 valid 1800Z Sep 18 2026")
    assert "F012" not in top and top.endswith("10-m wind")
    assert bottom == ("init 06z Sep 18 \u00b7 FH012 \u00b7 "
                      "valid 1800Z Sep 18 2026"), "after the init it counts from"
    # the cross section says more after the valid time, and keeps saying it
    _, xs = meso_wpac._hour_to_blue_row(
        "HAFS-A \u2014 DUJUAN W-E cross section (F108)",
        "init 06z \u00b7 valid 1800Z \u00b7 RH fill \u00b7 \u03b8e contours")
    assert xs.startswith("init 06z \u00b7 FH108 \u00b7 valid") and xs.endswith("contours")
    # an analysis frame has no hour to move and is left exactly as it was
    assert meso_wpac._hour_to_blue_row("HAFS-A \u2014 DUJUAN (analysis)", "init 06z") \
        == ("HAFS-A \u2014 DUJUAN (analysis)", "init 06z")


# ---------------------------------------------------------------------------
# no run posted is not a failure (2026-09-28: HAFS-B never ran on invest EP91,
# and the rota filed "made nothing" as a warning every half hour)
# ---------------------------------------------------------------------------
def test_no_run_posted_is_said_plainly_and_not_warned(host, caplog):
    spec, _ = host._spec()
    host._job = dict(spec, run_token="latest", hours=[0], got=set(), run_said="")
    with caplog.at_level("INFO", logger="fb_tropmodels"):
        host._done(fb_tropmodels.NO_RUN_EXIT)
    assert host._fails[spec["key"]][1] > 0, "it still waits before asking again"
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    s = host.payload()
    assert s["rota"] == "cooldown" and "NOMADS has no" in s["rota_hint"]
    # A real failure afterwards is a failure again, and says so.
    host._job = dict(spec, run_token="latest", hours=[0], got=set(), run_said="")
    with caplog.at_level("INFO", logger="fb_tropmodels"):
        host._done(1)
    assert [r for r in caplog.records if r.levelname == "WARNING"]
    assert "NOMADS has no" not in host.payload()["rota_hint"]


@pytest.fixture
def wpac(monkeypatch):
    """meso_wpac with NOMADS stubbed: no budget waits, no retry sleeps, no
    b-deck fetch -- only the HEADs the test answers."""
    import meso_wpac
    monkeypatch.setattr(meso_wpac, "_throttle", lambda: None)
    monkeypatch.setattr(meso_wpac.time, "sleep", lambda s: None)
    monkeypatch.setattr(meso_wpac, "_first_guess", lambda sid: (None, None, None))
    monkeypatch.setattr(meso_wpac, "_blocked", [False])
    return meso_wpac


class _Head:
    def __init__(self, code):
        self.status_code, self.headers = code, {}


def _fan(wpac, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["meso_wpac.py", "fan", "EP912026", "hfsb",
                                      "mslp_wind10", "latest", "0,3,6"])
    with pytest.raises(SystemExit) as ex:
        wpac.main()
    return ex.value.code, capsys.readouterr().out


def test_the_script_tells_no_run_from_no_answer(wpac, monkeypatch, capsys):
    assert fb_tropmodels.NO_RUN_EXIT == wpac.EXIT_NOTHING
    # NOMADS answers, and has nothing: a finished run with nothing to make.
    monkeypatch.setattr(wpac.requests, "head", lambda *a, **k: _Head(404))
    code, out = _fan(wpac, monkeypatch, capsys)
    assert code == wpac.EXIT_NOTHING
    assert f"NOTHING_TO_MAKE {wpac.NOTHING_SAID}" in out and "CYCLES none" in out

    # NOMADS does not answer at all: that is not "no run", it is a failure.
    def _down(*a, **k):
        raise OSError("connection reset")
    monkeypatch.setattr(wpac.requests, "head", _down)
    code, out = _fan(wpac, monkeypatch, capsys)
    assert code == 1 and "SCRIPT FAILED" in out
    assert "CYCLES" not in out and "NOTHING_TO_MAKE" not in out

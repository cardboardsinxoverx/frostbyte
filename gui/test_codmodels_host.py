"""fb_codmodels.ModelBrowser as a HOST, on a bare owner.

test_meso_products_layout.py drives the host through a whole
WeatherLauncherApp (five gigabytes, a minute to build) and proves the page
and the card agree. This tier is the cheap one: a stub owner carrying only
the pickers the host reads, so the host's own plumbing can be pinned —
coalesced refreshes, the load handler's probe, a crashed renderer, a bake
that fails, the proxy lane's gates, the rota's refusals — without a
launcher and without a browser (a QWebEngineProfile built mid-suite
SIGABRTs; the page is proved under node in test_model_page.py).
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
import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox,   # noqa: E402
                             QLineEdit, QRadioButton, QWidget)

import frostbyte_gui as G                                          # noqa: E402
import fb_codmodels                                                # noqa: E402
import fb_model_web                                                # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Owner(QWidget):
    """The Products card, reduced to the attributes the host reads."""
    _MAPWIN_REGION_ROW = G.WeatherLauncherApp._MAPWIN_REGION_ROW
    _FCST_MODEL_NOTES = getattr(G.WeatherLauncherApp, "_FCST_MODEL_NOTES", {})
    _MESO_MENU_ROWS = getattr(G.WeatherLauncherApp, "_MESO_MENU_ROWS", {})
    # The blend's own rule and the constants it reads, straight off the
    # launcher: the page asks which models a region can be drawn with
    # (_models -> _fcst_models_for), and the caps ask how far the blend
    # goes. A stand-in that answers neither aborts the process rather than
    # failing a test -- an AttributeError raised inside a Qt slot is not
    # catchable by pytest.
    for _n in ("_FCST_BLEND_LABEL", "_FCST_BLEND_NEAR", "_FCST_BLEND_FAR",
               "_FCST_BLEND_BASE", "_fcst_blend_argv",
               "_FCST_OCONUS_MODELS", "_RRFS_BLEND_MAX", "_BLEND_HRRR_ONLY",
               "_FCST_BLEND_EU_MAX", "_FCST_BLEND_OCONUS_MAX",
               "_HRRR_HOURLY_MAX", "_HRRR_SYNOPTIC_MAX", "_HRRR_OFF_THREDDS",
               "_FCST_POLAR", "_FCST_POLAR_SCRIPT", "_FCST_POLAR_CMD",
               "_FCST_REGION_SCRIPT", "_FCST_CMD", "_fcst_is_polar",
               "_fcst_script_cmd", "_fcst_models_for", "_fcst_model_for",
               "_fcst_world_sector", "_fcst_blend_region", "_fcst_blend_reach", "_fcst_blend_note",
               "_fcst_subcommand_now", "_fcst_run_is_synoptic",
               "_fcst_blend_base"):
        if _n in G.WeatherLauncherApp.__dict__:
            locals()[_n] = G.WeatherLauncherApp.__dict__[_n]
    del _n

    def __init__(self):
        super().__init__()
        self.aims = 0
        self.runs_listed = []
        self.generated = 0
        self.loops = []
        self.built = []
        self.pieces = []
        self.swapped = None
        self.kept = []

        def combo(items, current=None):
            c = QComboBox(self)
            c.addItems(items)
            if current:
                c.setCurrentText(current)
            return c
        self.fcst_region = combo(["CONUS", "EU", "AU", "GLOBAL"])
        self.fcst_sector = combo(["CONUS", "NW", "MW"])
        self.fcst_au_domain = combo(["Australia", "Tasmania"])
        self.fcst_model = combo(["FrostByte Blend", "GFS", "NAM", "HRRR"], "GFS")
        self.fcst_run = combo(["Latest"])
        self.fcst_map_group = combo(["Surface", "Upper Air"])
        self.fcst_map_type = combo(["Surface Forecast (MSLP)", "500 mb Relative Vorticity"])
        self.fcst_step = combo(["1", "3", "6", "12", "24"], "6")
        self.fcst_rng = G.RangeSlider(0, 384, 6)
        self.fcst_rng.set_handles(0, 48)
        self.fcst_fronts = QCheckBox(self)
        self.fan_prebuild = QCheckBox(self)
        self.fan_prebuild.setChecked(True)
        self.fan_prebuild.toggled.connect(
            lambda on: setattr(self, "fan_prebuild_enabled", bool(on)))
        self.fcst_still = QRadioButton(self)
        self.fcst_anim = QRadioButton(self)
        self.fcst_anim.setChecked(True)
        self.fcst_fhr = QLineEdit("0", self)
        self._FCST_MODEL_MAX = {"FrostByte Blend": 384, "GFS": 384, "NAM": 84, "HRRR": 48}
        self._fcst_run_stamps = {}
        self.fan_prebuild_enabled = True
        self._fan_proc = None
        self._fan_spec = None
        self._fan_fail = {}
        self._runners = set()
        self._meso_row_groups = {"conus": {"Surface": ["Surface Analysis (MSLP)"]}}
        self.warm = None                 # what _fan_lookup answers
        self.frames_cap = None           # override the recipe's frame count

    def _fcst_groups(self, code):
        return {"Surface": ["Surface Forecast (MSLP)"], "Upper Air": ["500 mb Relative Vorticity"]}

    def _fcst_effective_max(self):
        return 384

    def _fcst_anim_spec(self, a=None, b=None):
        lo, hi = self.fcst_rng.get()
        if a is not None:
            lo, hi = a, b
        step = int(self.fcst_step.currentText())
        sub = "mslp" if "MSLP" in self.fcst_map_type.currentText() else "vort500"
        run = self._fcst_run_stamps.get(self.fcst_run.currentText())
        cmd = ["py", "forecast_maps.py", sub, "--model", self.fcst_model.currentText().lower(),
               "--fhr", f"{lo}-{hi}/{step}", "--animate", "--fps", "8"]
        if run:
            cmd += ["--run", run]
        hours = list(range(lo, hi + 1, step))
        return {"command": cmd, "key": G.fan_key(cmd), "frames": self.frames_cap or len(hours),
                "hours": hours, "step": step, "fps": 8,
                "label": f"{self.fcst_map_type.currentText()} — F{lo:03d}–F{hi:03d}"}, None

    def _fan_lookup(self, key):
        return self.warm

    def _fan_next_piece(self, spec):
        warm = self.warm or {"hours": {}, "skip": set()}
        missing = [h for h in spec["hours"] if h not in warm["hours"]]
        if not missing:
            return None
        piece = dict(spec, hours=missing[:12], frames=len(missing[:12]))
        self.pieces.append(piece)
        return piece

    def _fan_build(self, spec):
        self.built.append(spec)

    def _fan_aim(self):
        self.aims += 1

    def on_run_fcst(self):
        self.generated += 1

    def run_fan_loop(self, lo=None, hi=None, step=None, fps=None, look=None):
        self.loops.append((lo, hi, step, fps))
        self.loop_looks = getattr(self, "loop_looks", []) + [look]

    def on_refresh_runs(self, select_newest=True, quiet=False):
        self.runs_listed.append(select_newest)
        self.quiet_asks = getattr(self, "quiet_asks", []) + [quiet]

    def _show_model_browser(self, on):
        self.swapped = on

    def _keep_anim_frame(self, path, label=""):
        self.kept.append((path, label))
        return "/out/kept.png"


class FakeView:
    """A QWebEngineView's doors, recorded: page().runJavaScript, the URL it
    was pointed at, and whether it is on screen. `answers` is what the
    probe says back."""
    def __init__(self, answers=True):
        self.js = []
        self.urls = []
        self.answers = answers
        self._page = self
        self.visible = True

    def setVisible(self, on):
        self.visible = bool(on)

    def isVisible(self):
        return self.visible

    def page(self):
        return self

    def runJavaScript(self, js, cb=None):
        self.js.append(js)
        if cb is not None:
            cb(self.answers)

    def setUrl(self, url):
        self.urls.append(url.toString())

    def pushes(self):
        return [j for j in self.js if "FB_SET(" in j]


@pytest.fixture
def host(app, tmp_path, monkeypatch):
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path / "preview"))
    owner = Owner()
    mb = fb_codmodels.ModelBrowser(owner)
    return owner, mb


def _frames(tmp_path, hours):
    """Frames on disk the way the engine leaves them: an anim folder named
    for the product, so a sidecar one directory up is found by that prefix."""
    from PyQt6.QtGui import QImage
    d = (tmp_path / "preview" / "forecast_maps" / "20260916"
         / "anim_fcst_gfs_mslp_20260916120000")
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    for i, h in enumerate(hours):
        img = QImage(8, 6, QImage.Format.Format_RGB32)
        img.fill(0x101010 * (i + 1))
        p = d / f"frame_{i:03d}.png"
        assert img.save(str(p))
        out[h] = str(p)
    return out


# ---------------------------------------------------------------------------
def test_refresh_is_coalesced_to_one_push_per_turn(host, app):
    """A product pick moves the group combo and then the product combo; the
    half-way state (the group's first product) is nothing the page should
    ever see, let alone start decoding frames for. Every refresh() in one
    turn of the event loop adds up to ONE payload."""
    owner, mb = host
    n = []
    orig = mb.payload
    mb.payload = lambda: n.append(1) or orig()
    for _ in range(5):
        mb.refresh()
    assert n == [], "refresh() computed the state before the turn ended"
    app.processEvents()
    assert len(n) == 1, "five refreshes in one turn must be one payload"
    mb.refresh(now=True)
    assert len(n) == 2, "now=True is the immediate path"


def test_the_payload_says_what_the_rota_is_doing(host, tmp_path):
    owner, mb = host
    st = mb.payload()
    assert st["rota"] == "idle" and "background" in st["rota_hint"]
    owner.fan_prebuild_enabled = False
    assert mb.payload()["rota"] == "off"
    owner.fan_prebuild_enabled = True
    owner.frames_cap = 385
    st = mb.payload()
    assert st["rota"] == "over_cap" and "narrow" in st["rota_hint"].lower()
    owner.frames_cap = None
    owner._runners = {1}
    assert mb.payload()["rota"] == "user_run"
    owner._runners = set()
    owner._fan_fail = {owner._fcst_anim_spec()[0]["key"]: (1, time.time() + 600)}
    st = mb.payload()
    assert st["rota"] == "cooldown" and "min" in st["rota_hint"]
    owner._fan_fail = {}
    owner._fan_proc = object()
    owner._fan_spec = dict(owner._fcst_anim_spec()[0], hours=[0, 6])
    st = mb.payload()
    assert st["rota"] == "building" and st["building"] == "building 2 hours…"
    owner._fan_spec = {"key": "other", "label": "Other"}
    assert mb.payload()["rota"] == "busy"
    owner._fan_proc = None
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours), "skip": set(), "fps": 8, "age": 1}
    assert mb.payload()["rota"] == "whole"


def test_between_pieces_a_carried_fan_does_not_invite_a_press(host, monkeypatch):
    """One piece has landed, the lane is empty for a second, hours are still
    missing, and every background slot is taken. The page used to read that
    as "Every background lane is busy ... ↻ Build does not wait" with the
    button lit -- an invitation to press for a fan that a pick or a press was
    already carrying (Evan, 2026-09-19: "i still have to click the build
    button more than once")."""
    import fb_limits
    owner, mb = host
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda *a, **k: False)
    key = owner._fcst_anim_spec()[0]["key"]
    owner._fan_seen = (key, 1.0)              # the rota's own find: it waits
    st = mb.payload()
    assert st["rota"] == "budget" and not st["building"]
    owner._fan_seen = (key, 0.0)              # a pick
    st = mb.payload()
    assert st["rota"] == "queued" and st["building"] == "next piece…", st
    assert "nothing to press" in st["rota_hint"]
    owner._fan_seen = (key, 1.0)
    owner._fan_pledged = {key}                # a press
    assert mb.payload()["rota"] == "queued"
    owner._fan_pledged = set()


def test_build_goes_through_the_rotas_chunker_and_gates(host, tmp_path, monkeypatch):
    import fb_limits
    owner, mb = host
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:3]), "skip": set(), "fps": 8, "age": 1}
    mb.apply_event({"kind": "build"})
    assert owner.built and owner.built[-1] is owner.pieces[-1], \
        "↻ Build must hand the rota the next PIECE, not the whole window"
    assert owner.built[-1]["hours"] == hours[3:]
    assert owner.aims == 1
    assert mb.payload()["status"].startswith("building 6 hours")
    # the refusals — the same ones _fan_tick keeps
    owner.built.clear()
    owner.frames_cap = 385
    mb.apply_event({"kind": "build"})
    assert not owner.built and "over the" in mb.payload()["status"]
    owner.frames_cap = None
    owner._runners = {1}
    mb.apply_event({"kind": "build"})
    assert not owner.built and "own run" in mb.payload()["status"]
    owner._runners = set()
    # ...but NOT the lane budget: a press is a person, and "every lane is
    # busy, try again shortly" is true for minutes after every launch.
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: False)
    mb.apply_event({"kind": "build"})
    assert owner.built and "busy" not in mb.payload()["status"], \
        "↻ Build was refused by the background budget"
    owner.built.clear()
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    owner.warm = {"hours": _frames(tmp_path, hours), "skip": set(), "fps": 8, "age": 1}
    mb.apply_event({"kind": "build"})
    assert not owner.built and "Every hour" in mb.payload()["status"]


class RotaOwner(Owner):
    """The stub card with the rota's REAL lane on it — aim, tick, build and
    finish — so what one press of ↻ Build starts is counted at the lane
    rather than at a stub that only records being asked."""
    W = G.WeatherLauncherApp
    _fan_aim = W._fan_aim
    _fan_tick = W._fan_tick
    _fan_build = W._fan_build
    _fan_done = W._fan_done
    _fan_watchdog = W._fan_watchdog
    _job_out_root = W._job_out_root


def test_build_says_only_what_the_rota_will_do(host, tmp_path, monkeypatch):
    """With Auto-update off the rota's aim and tick both return at their
    gate, so '↻ Build' on a product while another fan renders said
    'starting on this product…' and started nothing, and a built piece said
    'the rest follow piece by piece' when none would. And the over-cap hint
    offered '↻ Build for the next piece', which Build refuses."""
    import fb_limits
    owner, mb = host
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    owner.fan_prebuild_enabled = False
    owner._fan_proc = object()
    owner._fan_spec = {"key": "other", "label": "500 mb Relative Vorticity"}
    mb.apply_event({"kind": "build"})
    st = mb.payload()["status"]
    assert st == "starting on this product…"
    owner._fan_proc = owner._fan_spec = None
    mb.apply_event({"kind": "build"})
    st = mb.payload()["status"]
    # One press is the whole fan now (the pledge _fan_tick reads), switch on
    # or off -- so "the rest follow" is what the rota WILL do, and "press
    # again" is a thing nobody is asked for any more.
    assert "follow piece by piece" in st and "again" not in st, st
    assert owner._fan_pledged, "the press did not pledge the fan to the rota"
    owner.fan_prebuild_enabled = True
    mb.apply_event({"kind": "build"})
    assert "follow piece by piece" in mb.payload()["status"]
    owner._fan_proc = object()
    owner._fan_spec = {"key": "other", "label": "500 mb Relative Vorticity"}
    mb.apply_event({"kind": "build"})
    assert mb.payload()["status"] == "starting on this product…"
    owner._fan_proc = owner._fan_spec = None
    owner.frames_cap = 385
    st = mb.payload()
    assert st["rota"] == "over_cap" and "Build" not in st["rota_hint"], st["rota_hint"]


def test_one_build_press_starts_one_render_and_a_stale_finish_is_ignored(
        app, tmp_path, monkeypatch):
    """With Pre-build on and the lane idle, ↻ Build aimed the rota — whose
    tick started the piece — and then started the same piece again. Two
    identical renders, and the first to finish deleted the other's live
    process, because _fan_done read _fan_proc rather than the process that
    had finished."""
    import fb_limits
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path / "preview"))
    lanes = []
    monkeypatch.setattr(G, "_start_lane",
                        lambda proc, prog, args=None, env=None, **k:
                        lanes.append((proc, list(args or []))))
    monkeypatch.setattr(G, "_may_start_lane", lambda *a, **k: True)
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    owner = RotaOwner()
    mb = fb_codmodels.ModelBrowser(owner)
    assert owner.fan_prebuild_enabled and owner._fan_proc is None

    mb.apply_event({"kind": "build"})
    assert len(lanes) == 1, f"one press started {len(lanes)} renders"
    running = owner._fan_proc
    assert running is lanes[0][0], "the lane's process is not the one started"
    assert "building" in mb.payload()["status"]

    # Whoever asks second is told no, at the lane itself.
    owner._fan_build(owner.pieces[-1])
    assert len(lanes) == 1 and owner._fan_proc is running

    # A finish from a process that is no longer the lane's leaves the
    # rendering piece alone.
    from PyQt6.QtCore import QProcess
    stale = QProcess(owner)
    owner._fan_done(owner.pieces[-1], 0, stale)
    assert owner._fan_proc is running, "a stale finish cleared the live piece"
    assert owner._fan_spec is not None

    # With Pre-build off the aim declines, and the press still builds once.
    owner._fan_proc = None
    owner._fan_spec = None
    owner.fan_prebuild_enabled = False
    lanes.clear()
    mb.apply_event({"kind": "build"})
    assert len(lanes) == 1, "with the rota off, ↻ Build must still build"
    owner._fan_proc = None


def test_the_load_handler_probes_before_it_pushes_and_carries_the_hour(host, tmp_path):
    """FB_SET does not exist before the page has loaded — and a page that
    loaded but is not this page (an old file, a blank document after a
    crash) takes a push in silence. So the handler asks first, and the first
    push says which hour the page had."""
    owner, mb = host
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:4]), "skip": set(), "fps": 8, "age": 1}
    mb.refresh(now=True)
    mb._hour = 12
    view = FakeView(answers=True)
    view.visible = False                    # made hidden, as _ensure_web does
    mb.web = view
    mb._page_path = "/nowhere/model_page.html"
    mb._web_loaded(True)
    assert view.js[0] == "typeof window.FB_SET === 'function'"
    assert mb._web_ready
    assert view.visible and mb.stage.isHidden(), \
        "the view goes on screen only once the page has answered"
    assert len(view.pushes()) == 1
    st = json.loads(view.pushes()[0].split("FB_SET(", 1)[1][:-2])
    assert st["view"] == {"hour": 12}, "the page must come back on the hour it had"
    assert sorted(int(h) for h in st["built"]) == hours[:4]
    # a page with no FB_SET is not pushed into, and is forgotten
    mb.web = FakeView(answers=False)
    mb._web_ready = False
    mb._page_path = "/nowhere/model_page.html"
    mb._web_loaded(True)
    assert not mb._web_ready and not mb.web.pushes()
    assert mb._page_path is None and "not the Charts page" in mb.stage.text()
    # a failed load forgets the page: the next refresh bakes it again
    mb._web_loaded(False)
    assert mb._page_path is None and not mb.stage.isHidden()
    assert "failed" in mb.stage.text() and not mb.web.visible


def test_a_crashed_renderer_is_said_and_reloaded(host, app):
    owner, mb = host
    view = FakeView()
    mb.web = view
    mb._sync_web(mb.payload())                     # baked and loading
    mb._web_loaded(True)
    assert mb._web_ready and len(view.urls) == 1
    page = mb._page_path
    mb._page_crashed("Crashed", 9)
    assert not mb._web_ready and mb._last_push is None
    assert "crashed" in mb.stage.text() and not mb.stage.isHidden()
    assert not view.visible, "a dead renderer stayed on screen"
    assert mb._reload_timer.isActive(), "the reload was not scheduled"
    # Waiting on the clock, a refresh does not reload it.
    mb.refresh(now=True)
    assert len(view.urls) == 1
    mb._reload_page()                               # the clock runs out
    assert len(view.urls) == 2 and mb._page_path == page, \
        "the page on disk is still good; only its renderer died"
    mb._web_loaded(True)
    assert mb._web_ready and view.visible


def test_a_renderer_that_cannot_start_is_not_reloaded_in_a_hot_loop(
        host, app, monkeypatch):
    """Where a renderer cannot start at all, each reload failed as fast as it
    was made — about 250 a second, a rebaked page and a WARNING each time, on
    the GUI thread, until the app was killed. Reloads wait 2, 10, then 60
    seconds; a fourth failure inside five minutes stops them, says so, and
    showing the page again tries afresh."""
    owner, mb = host
    view = FakeView()
    mb.web = view
    bakes = []
    real_emit = fb_model_web.emit
    monkeypatch.setattr(fb_model_web, "emit",
                        lambda out, st: bakes.append(out) or real_emit(out, st))
    mb._sync_web(mb.payload())
    assert len(view.urls) == 1 and len(bakes) == 1
    waits = []
    for attempt in range(3):
        # the renderer dies, and the load it was making fails with it
        mb._page_crashed("AbnormalTerminationStatus", 1002)
        mb._web_loaded(False)
        assert mb._reload_timer.isActive()
        waits.append(mb._reload_timer.interval() // 1000)
        for _ in range(50):                         # a busy card meanwhile
            mb.refresh(now=True)
        assert len(view.urls) == 1 + attempt, "a refresh reloaded a page that is down"
        mb._reload_page()                           # the clock runs out
        assert len(view.urls) == 2 + attempt
    assert waits == [2, 10, 60], waits
    mb._page_crashed("AbnormalTerminationStatus", 1002)
    assert mb._gave_up and not mb._reload_timer.isActive()
    assert "keeps failing" in mb.stage.text() and not mb.stage.isHidden()
    baked = len(bakes)
    mb._reload_page()
    for _ in range(50):
        mb.refresh(now=True)
    assert len(view.urls) == 4, "it went on reloading after giving up"
    assert len(bakes) == baked, "it went on rewriting the page after giving up"

    # Showing this half again is the "try again" the stage offers.
    from PyQt6.QtGui import QShowEvent
    mb._shown = True                                # shown before, not first
    mb.showEvent(QShowEvent())
    mb._poll.stop()
    assert len(view.urls) == 5 and not mb._gave_up
    mb._web_loaded(True)
    assert mb._web_ready and view.visible and mb.stage.isHidden()
    mb.showEvent(QShowEvent())                      # a page that is up is left be
    mb._poll.stop()
    assert len(view.urls) == 5

    # ...and so is a page that never answered, which is otherwise only said.
    mb._sync_web(dict(mb.payload(), label="changed"))   # push, not a load
    mb._web_ready = False
    mb._load_overdue()
    assert "has not answered" in mb.stage.text() and len(view.urls) == 5
    mb.showEvent(QShowEvent())
    mb._poll.stop()
    assert len(view.urls) == 6, "swapping back did not try the page again"


def test_a_bake_that_fails_is_said_once(host, monkeypatch, tmp_path):
    owner, mb = host
    calls = []
    monkeypatch.setattr(fb_model_web, "emit", lambda out, st: calls.append(out) or None)
    mb.web = FakeView()
    mb._sync_web(mb.payload())
    mb._sync_web(mb.payload())
    assert len(calls) == 1, "a failing bake was retried on every refresh"
    assert mb._page_failed == fb_model_web.template_sig()
    assert "could not be built" in mb.stage.text() and not mb.stage.isHidden()
    assert not mb.web.urls, "a page that failed to bake was still loaded"


def test_a_good_bake_loads_once_and_then_pushes(host, tmp_path):
    owner, mb = host
    view = FakeView()
    mb.web = view
    mb._sync_web(mb.payload())
    assert len(view.urls) == 1 and view.urls[0].endswith("_model_page/model_page.html")
    assert os.path.exists(mb._page_path)
    assert not mb._web_ready, "a freshly loaded page is not ready until the handler says so"
    assert not view.visible and "Loading" in mb.stage.text(), \
        "while the page loads the stage must say so, not sit dark"
    assert mb._watchdog.isActive(), "nothing would say if the page never answered"
    mb._web_loaded(True)
    assert view.visible and not mb._watchdog.isActive()
    n = len(view.pushes())
    mb._sync_web(mb.payload())
    assert len(view.urls) == 1, "the page was reloaded for a push"
    assert len(view.pushes()) == n, "an unchanged state was pushed again"
    owner.fcst_map_type.setCurrentText("500 mb Relative Vorticity")
    mb._sync_web(mb.payload())
    assert len(view.pushes()) == n + 1


def test_the_proxy_lane_waits_for_the_page_and_the_budget_and_retries_once(
        host, tmp_path, monkeypatch):
    import fb_limits
    owner, mb = host
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    lanes = []
    monkeypatch.setattr(fb_limits, "start_lane",
                        lambda proc, prog, args, **k: lanes.append(list(args)))
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:4]), "skip": set(), "fps": 8, "age": 1}
    mb.payload()
    mb._ensure_proxies()
    assert not lanes, "a proxy lane started for a page nobody is looking at"
    mb.web = FakeView()
    mb._ensure_proxies()
    assert not lanes, "a proxy lane started for a page made but not on screen"
    monkeypatch.setattr(mb, "isVisible", lambda: True)
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: False)
    mb._ensure_proxies()
    assert not lanes and mb._proxy_hold_until > time.time(), "the cross-lane budget was ignored"
    mb._proxy_hold_until = 0
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    mb._ensure_proxies()
    assert len(lanes) == 1 and lanes[0][1] == "--proxy" and len(lanes[0]) == 2 + 4
    asked = set(mb._proxy_asked)
    # the lane fails: tried once more after a pause, then left as PNGs
    mb._proxies_done(1)
    assert mb._proxy_hold_until > time.time() and not mb._proxy_asked
    assert mb._proxy_failed == asked
    mb._proxy_hold_until = 0
    mb._ensure_proxies()
    assert len(lanes) == 2
    mb._proxies_done(1)
    assert mb._proxy_asked == asked, "a twice-failed batch must not be asked for a third time"
    mb._proxy_hold_until = 0
    mb._ensure_proxies()
    assert len(lanes) == 2


def test_a_proxy_lane_that_cannot_start_does_not_block_every_later_one(
        host, tmp_path, monkeypatch, app):
    """A lane that fails to START emits errorOccurred and never `finished`.
    Only `finished` was heard, so _proxy_proc stayed set on the dead process
    and no proxy lane ran again that session. And a finish from a lane that
    has already been booked leaves the lane after it alone."""
    import fb_limits
    owner, mb = host
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    started = []

    def start(proc, prog, args, **k):
        started.append(proc)
        proc.start(str(tmp_path / "no-such-interpreter"), list(args))
    monkeypatch.setattr(fb_limits, "start_lane", start)
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:2]), "skip": set(), "fps": 8, "age": 1}
    mb.payload()
    mb.web = FakeView()
    monkeypatch.setattr(mb, "isVisible", lambda: True)
    mb._ensure_proxies()
    assert len(started) == 1 and mb._proxy_proc is started[0]
    deadline = time.time() + 5
    while mb._proxy_proc is not None and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert mb._proxy_proc is None, "a lane that never started still holds the slot"
    assert not mb._proxy_asked, "its frames were never handed back for a retry"
    mb._proxy_hold_until = 0
    monkeypatch.setattr(fb_limits, "start_lane",
                        lambda proc, prog, args, **k: started.append(proc))
    mb._ensure_proxies()
    assert len(started) == 2 and mb._proxy_proc is started[1], \
        "no proxy lane ran again after one failed to start"
    live = mb._proxy_proc
    mb._proxies_done(0, started[0])                 # a stale finish
    assert mb._proxy_proc is live, "a stale finish cleared the running lane"


def test_clearing_the_preview_scratch_tells_the_model_page(app, tmp_path, monkeypatch):
    """The fan frames the page draws live in the preview scratch. Cleared
    from Settings, the page kept its lit squares — every one a file that
    was gone — until a refresh that, with the rota off, might never come."""
    W = G.WeatherLauncherApp
    root = tmp_path / "preview"
    (root / "forecast_maps").mkdir(parents=True)
    (root / "forecast_maps" / "frame_000.png").write_bytes(b"x" * 10)
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(root))
    monkeypatch.setattr(G.QMessageBox, "question",
                        staticmethod(lambda *a, **k: G.QMessageBox.StandardButton.Yes))

    class Now:
        def __init__(self, target=None, daemon=None):
            self.target = target

        def start(self):
            self.target()
    monkeypatch.setattr(G.threading, "Thread", Now)
    refreshed = []

    class Card(QWidget):
        _is_preview_path = staticmethod(W._is_preview_path)
        _fmt_bytes = staticmethod(W._fmt_bytes)
        _scan_tree = classmethod(W._scan_tree.__func__)
        _MIGRATE_SCAN_SECONDS = W._MIGRATE_SCAN_SECONDS
        _empty_scratch = staticmethod(W._empty_scratch)
        _clear_preview_scratch = W._clear_preview_scratch

        def __init__(self):
            super().__init__()
            self._job_cards, self._results = [], []
            self._scratch_clear_btn = QCheckBox(self)
            self.scratch_status_label = QLineEdit(self)
            self.sig_invoke = type("Sig", (), {"emit": staticmethod(lambda fn: fn())})()
            self.model_browser = type("MB", (), {"refresh": lambda _s: refreshed.append(1)})()

        def _update_deck_nav(self):
            pass

        def _refresh_scratch_status(self):
            pass

        def _flash_status(self, *_a):
            pass

        def _error(self, *_a, **_k):
            pass
    Card()._clear_preview_scratch()
    assert not (root / "forecast_maps").exists(), "precondition: the scratch was cleared"
    assert refreshed, "the model page was not told the frames it draws are gone"


class ViewWidget(QWidget):
    """A real widget standing in for the QWebEngineView _ensure_web makes:
    it can be laid out and shown, and its page() is a recording FakeView."""
    def __init__(self):
        super().__init__()
        self._fake = FakeView()
        self.urls = self._fake.urls

    def page(self):
        return self._fake

    def setUrl(self, url):
        self._fake.setUrl(url)


def test_a_page_made_under_the_splash_polls_and_proxies_only_once_shown(
        host, tmp_path, monkeypatch, app):
    """The app opens on Browse; the model page is made and loaded under the
    splash and may not be looked at all session. Its 60 ms poll was started
    as the view was made and ran on the GUI thread from boot, and the load
    handler started a proxy lane for it at boot. Both wait for the page to be
    on screen, and both stop with it."""
    import fb_limits
    owner, mb = host
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    lanes = []
    monkeypatch.setattr(fb_limits, "start_lane",
                        lambda proc, prog, args, **k: lanes.append(list(args)))
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    view = ViewWidget()
    monkeypatch.setattr(mb, "_make_view", lambda: view)
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:3]), "skip": set(), "fps": 8, "age": 1}
    mb.prewarm()                                    # under the splash
    assert mb.web is view and len(view.urls) == 1
    mb._web_loaded(True)                            # the page answers
    assert mb._web_ready
    assert not mb._poll.isActive(), "the poll runs for a page nobody has looked at"
    assert not lanes, "a proxy lane started at boot"
    mb.resize(640, 480)
    mb.show()                                       # Products, at last
    app.processEvents()
    try:
        assert mb._poll.isActive(), "the poll did not start with the page on screen"
        assert len(lanes) == 1, "the page on screen did not ask for its proxies"
    finally:
        mb.hide()
        app.processEvents()
    assert not mb._poll.isActive()


def test_a_typed_window_snaps_to_the_step_it_is_for(host):
    """The card's slider was built with a 6-hour step and never told another,
    so the page's 'From 1 To 17, every 1 h' (skipping the analysis hour)
    silently became 0-18, and 'From 3 To 45, every 3 h' became 0-48 — the
    grid, the rota and Generate all used the wrong window."""
    owner, mb = host
    mb.apply_event({"kind": "step", "value": "1"})
    mb.apply_event({"kind": "window", "lo": 1, "hi": 17})
    assert owner.fcst_rng.get() == (1, 17)
    assert mb.payload()["hours"] == list(range(1, 18))
    mb.apply_event({"kind": "step", "value": "3"})
    mb.apply_event({"kind": "window", "lo": 3, "hi": 45})
    assert owner.fcst_rng.get() == (3, 45)
    mb.apply_event({"kind": "step", "value": "6"})
    mb.apply_event({"kind": "window", "lo": 1, "hi": 17})
    assert owner.fcst_rng.get() == (0, 18), "at every 6 h the window still lands on the 6-hour ladder"


def test_generate_says_what_it_makes(host, tmp_path):
    owner, mb = host
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:3]), "skip": set(), "fps": 8, "age": 1}
    mb.refresh(now=True)
    mb._hour = 12                                      # the hour on screen
    mb.apply_event({"kind": "generate", "what": "still", "hour": 18})
    assert owner.generated == 1
    assert owner.fcst_still.isChecked() and owner.fcst_fhr.text() == "18"
    assert mb.payload()["output"] == {"mode": "still", "fhr": "18"}
    mb.apply_event({"kind": "generate", "what": "fan"})
    assert owner.generated == 2 and owner.fcst_anim.isChecked()
    assert mb.payload()["output"]["mode"] == "fan"
    mb.apply_event({"kind": "generate", "what": "still"})     # no hour: the one on screen
    assert owner.fcst_fhr.text() == "12"


def test_a_still_off_the_page_is_the_cycle_the_page_is_showing(host, tmp_path):
    """2026-09-24: a loop made off the 00Z GFS on the page came back as the
    06Z, because the card's recipe is Latest. "Generate F255 as a file" went
    the same road. With the fan on the page naming its cycle, the still is
    the fan's own command for that hour pinned to it (as 💾 Save's is); with
    no cycle named it is the card's still, as it always was."""
    owner, mb = host
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:3]), "skip": set(),
                  "fps": 8, "age": 1, "run": "2026092400"}
    owner._still_of_fan = staticmethod(G.WeatherLauncherApp._still_of_fan)
    spawned = []
    owner._spawn_job = lambda cmd, **kw: spawned.append(cmd)
    mb.refresh(now=True)
    mb.apply_event({"kind": "generate", "what": "still", "hour": 18})
    assert owner.generated == 0, "the card's Latest still ran"
    assert len(spawned) == 1
    cmd = spawned[0]
    assert cmd[cmd.index("--run") + 1] == "2026092400"
    assert cmd[cmd.index("--fhr") + 1] == "18" and "--animate" not in cmd
    assert owner.fcst_still.isChecked() and owner.fcst_fhr.text() == "18", \
        "the card no longer says what was made"

    owner.warm = dict(owner.warm, run="")
    mb.apply_event({"kind": "generate", "what": "still", "hour": 12})
    assert owner.generated == 1 and len(spawned) == 1


def test_a_picked_loop_is_asked_for_as_a_loop_of_its_own(host, tmp_path):
    """The page's loop maker names the frames and the frame rate. That goes
    to the launcher's run_fan_loop — one recipe, made once — and NOT through
    the card's window, which has a fan on it that the reader is browsing and
    the rota is filling."""
    owner, mb = host
    owner.fcst_rng.set_handles(0, 48)
    mb.refresh(now=True)
    mb.apply_event({"kind": "generate", "what": "fan", "lo": 12, "hi": 36,
                    "step": 12, "fps": 24})
    assert owner.loops == [(12, 36, 12, 24)]
    assert owner.generated == 0, "the card's Generate ran a second time"
    assert owner.fcst_anim.isChecked(), "the card does not say it made a loop"
    assert owner.fcst_rng.get() == (0, 48) and owner.fcst_step.currentText() == "6", \
        "one MP4 moved the fan on the page"


def test_the_page_is_told_the_fans_cadence_and_the_cards_rate(host):
    """What the loop maker's own pickers are built from: multiples of the
    fan's step (which is the FAN's, not the card's hour combo — a sub-hourly
    fan counts minutes), and the card's frames per second."""
    owner, mb = host
    owner.fcst_fps = QLineEdit("12", owner)
    st = mb.payload()
    assert st["fan_step"] == 6 and st["fps"] == "12"


def test_runs_are_listed_without_pinning_the_newest(host):
    """The page is asking to SEE the cycles; the card's own ⟳ pins the
    newest, which would change the recipe under the fan on screen."""
    owner, mb = host
    mb.apply_event({"kind": "runs_open"})
    assert owner.runs_listed == [False]
    mb.apply_event({"kind": "runs_open"})
    assert owner.runs_listed == [False], "the same model's cycles were listed twice"
    mb.apply_event({"kind": "runs_open", "force": True})
    assert owner.runs_listed == [False, False]
    owner.fcst_run.addItems(["12Z Wed 16 Sep"])
    mb.apply_event({"kind": "model", "value": "NAM"})
    mb.apply_event({"kind": "runs_open"})
    assert owner.runs_listed == [False, False], "a list already there is not fetched again"
    owner.fcst_run.clear()
    owner.fcst_run.addItems(["Latest"])
    mb.apply_event({"kind": "region", "value": "Europe"})       # the card resets its list
    mb.apply_event({"kind": "region", "value": "United States"})
    mb.apply_event({"kind": "runs_open"})
    assert owner.runs_listed == [False, False, False]


class RunsCard(Owner):
    """The stub card with the launcher's REAL run listing and caps on it; the
    NOMADS listing itself is faked at subprocess.run."""
    W = G.WeatherLauncherApp
    on_refresh_runs = W.on_refresh_runs
    _reset_fcst_runs = W._reset_fcst_runs
    _refresh_fcst_caps = W._refresh_fcst_caps
    _fcst_effective_max = W._fcst_effective_max

    def __init__(self):
        super().__init__()
        from PyQt6.QtWidgets import QPushButton
        self.fcst_run_btn = QPushButton(self)
        self.errors = []
        self.sig_invoke = type("Sig", (), {"emit": staticmethod(lambda fn: fn())})()
        self.fcst_run.currentTextChanged.connect(lambda _t: self._refresh_fcst_caps())

    def _update_fcst_hint(self):
        pass

    def _error(self, msg, title="Error"):
        self.errors.append(msg)


def _listing(monkeypatch, lines, err=""):
    """Fake the `forecast_maps.py runs` subprocess, and hold the worker
    thread so a test can look at the card WHILE the list is being fetched."""
    import subprocess
    import types
    held = []
    monkeypatch.setattr(G.subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        stdout="".join(f"RUN {s} {lab}\n" for s, lab in lines), stderr=err, returncode=0))

    class Held:
        def __init__(self, target=None, daemon=None):
            self.target = target

        def start(self):
            held.append(self.target)
    monkeypatch.setattr(G.threading, "Thread", Held)
    assert subprocess.run is G.subprocess.run
    return held


def test_listing_the_cycles_again_keeps_the_pinned_run(app, tmp_path, monkeypatch):
    """'↻ list the cycles again' on the page cleared the list to 'Loading…'
    and refilled it with 'Latest' at the top, all under blockSignals: the
    pinned cycle was dropped from the recipe, silently, and the slider kept
    the pinned 12Z run's F048 over a Latest HRRR that reaches F018 — hours the
    rota then asked for and skip-listed. The pin stays through the fetch and
    after it, and a cycle that is no longer posted gives Latest's reach."""
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path / "preview"))
    monkeypatch.setitem(G.SCRIPT_FILES, "fcst_maps", G.__file__)
    card = RunsCard()
    card.fcst_model.addItems(["HRRR"])
    card.fcst_model.setCurrentText("HRRR")
    card._fcst_run_stamps = {"12Z Wed 16 Sep": "2026091612", "11Z Wed 16 Sep": "2026091611"}
    card.fcst_run.addItems(["12Z Wed 16 Sep", "11Z Wed 16 Sep"])
    card.fcst_run.setCurrentText("12Z Wed 16 Sep")
    card.fcst_rng.set_range(0, 48)
    card.fcst_rng.set_handles(0, 48)
    mb = fb_codmodels.ModelBrowser(card)
    pinned = card._fcst_anim_spec()[0]["key"]
    posted = [("2026091613", "13Z Wed 16 Sep"), ("2026091612", "12Z Wed 16 Sep")]
    held = _listing(monkeypatch, posted)

    mb.apply_event({"kind": "runs_open", "force": True})
    assert len(held) == 1
    assert card.fcst_run.currentText() == "12Z Wed 16 Sep" and \
        card._fcst_anim_spec()[0]["key"] == pinned, "the pin was dropped while the list was fetched"
    assert mb.payload()["runs"]["loading"], "the page was not told the list is being fetched"
    held.pop()()                                     # the list lands
    assert card.fcst_run.currentText() == "12Z Wed 16 Sep", "listing the cycles unpinned the run"
    assert card._fcst_anim_spec()[0]["key"] == pinned
    assert [card.fcst_run.itemText(i) for i in range(card.fcst_run.count())] == \
        ["Latest", "13Z Wed 16 Sep", "12Z Wed 16 Sep"]
    assert card.fcst_rng.get() == (0, 48) and not mb.payload()["runs"]["loading"]

    # The pinned cycle has aged off NOMADS: Latest, with Latest's reach.
    held = _listing(monkeypatch, [("2026091614", "14Z Wed 16 Sep")])
    mb.apply_event({"kind": "runs_open", "force": True})
    held.pop()()
    assert card.fcst_run.currentText() == "Latest"
    assert card.fcst_rng.get() == (0, 18), "the slider kept a pinned synoptic run's F048 over Latest"
    assert not card.errors


def test_a_failed_cycle_listing_is_said_in_the_run_panel_not_a_dialog(app, tmp_path, monkeypatch):
    """Opening Select Run offline, or with NOMADS past its timeout, ended in a
    modal critical dialog some minutes later over whatever the reader was
    doing. The page's listing is quiet: the panel says it and offers another
    try, a pinned run and its list stay, and the card's own ⟳ still says it
    out loud."""
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path / "preview"))
    monkeypatch.setitem(G.SCRIPT_FILES, "fcst_maps", G.__file__)
    card = RunsCard()
    mb = fb_codmodels.ModelBrowser(card)
    held = _listing(monkeypatch, [], err="Traceback...\nURLError: timed out")
    mb.apply_event({"kind": "runs_open"})
    held.pop()()
    assert not card.errors, "a glance at Select Run popped a modal dialog"
    runs = mb.payload()["runs"]
    assert "timed out" in runs["error"] and runs["items"] == [{"label": "Latest", "stamp": ""}]
    # a pinned run survives a failed listing, list and all
    card._fcst_run_stamps = {"12Z Wed 16 Sep": "2026091612"}
    card.fcst_run.addItems(["12Z Wed 16 Sep"])
    card.fcst_run.setCurrentText("12Z Wed 16 Sep")
    held = _listing(monkeypatch, [], err="URLError: timed out")
    mb.apply_event({"kind": "runs_open", "force": True})
    assert mb.payload()["runs"]["error"] == "", "an old error outlived a new try"
    held.pop()()
    assert card.fcst_run.currentText() == "12Z Wed 16 Sep" and card.fcst_run.count() == 2
    assert card.fcst_run_btn.isEnabled()
    # the card's own ⟳ is a command, and says so
    held = _listing(monkeypatch, [], err="URLError: timed out")
    card.on_refresh_runs()
    held.pop()()
    assert card.errors and "timed out" in card.errors[-1]
    # a listing that lands after the model moved does not fill the new model's list
    held = _listing(monkeypatch, [("2026091612", "12Z Wed 16 Sep")])
    mb.apply_event({"kind": "runs_open", "force": True})
    card._reset_fcst_runs()                          # the model changed meanwhile
    held.pop()()
    assert [card.fcst_run.itemText(i) for i in range(card.fcst_run.count())] == ["Latest"]
    assert card.fcst_run_btn.isEnabled()


class StepCard(Owner):
    """The stub card with the launcher's REAL step-follows-the-model rule."""
    W = G.WeatherLauncherApp
    _FCST_MODEL_STEP = W._FCST_MODEL_STEP
    _fcst_native_step = W._fcst_native_step
    _follow_fcst_step = W._follow_fcst_step

    def __init__(self):
        super().__init__()
        self.fcst_model.addItems(["ECMWF", "AIGFS"])
        self._fcst_step_model = ("GFS", 3)
        self.fcst_step.setCurrentText("3")
        self.fcst_model.currentTextChanged.connect(lambda _t: self._follow_fcst_step())


def test_a_model_switch_puts_step_on_the_new_models_cadence(app):
    """Evan, 2026-09-24: GFS on Step 3 → HRRR left Step on 3, so the hourly
    model played every third hour — the same bug as the hour cap that did
    not follow a short model to a long one. The step follows the model both
    ways; a region switch that keeps the model keeps the reader's step."""
    card = StepCard()
    mb = fb_codmodels.ModelBrowser(card)
    mb.apply_event({"kind": "model", "value": "HRRR"})
    assert card.fcst_step.currentText() == "1", "3-hourly GFS → HRRR kept Step 3"
    assert mb.payload()["step"] == "1", "the page's Step box did not follow"
    mb.apply_event({"kind": "model", "value": "AIGFS"})
    assert card.fcst_step.currentText() == "6"
    mb.apply_event({"kind": "model", "value": "GFS"})
    assert card.fcst_step.currentText() == "3"
    card.fcst_step.setCurrentText("12")              # the reader's own pick
    card._follow_fcst_step()                         # a region/sector pass
    assert card.fcst_step.currentText() == "12", "a pass with no model change moved the step"
    # the Blend is its fine tier: hourly over CONUS, 3-hourly on the ICON tiers
    mb.apply_event({"kind": "model", "value": "FrostByte Blend"})
    assert card.fcst_step.currentText() == "1"
    card.fcst_region.setCurrentText("EU")
    card._follow_fcst_step()
    assert card.fcst_step.currentText() == "3"


def test_the_run_stamp_comes_from_the_card_or_the_sidecar(host, tmp_path):
    owner, mb = host
    hours = owner._fcst_anim_spec()[0]["hours"]
    frames = _frames(tmp_path, hours[:2])
    # the frame's own sidecar, as the engine copies it beside the frame
    with open(frames[0] + ".geo.json", "w", encoding="utf-8") as f:
        json.dump({"axes_px": [1, 1, 7, 5], "extent": [-130, -60, 20, 55],
                   "run": "2026091612"}, f)
    owner.warm = {"hours": frames, "skip": set(), "fps": 8, "age": 1}
    st = mb.payload()
    assert st["run_stamp"] == "2026091612", \
        "'Latest' must still say which cycle it turned out to be"
    assert st["geo"]["native"] == [8, 6]
    # the run the index holds (the engine's ANIM_RUN) outranks the sidecar
    owner.warm = dict(owner.warm, run="2026091618")
    assert mb.payload()["run_stamp"] == "2026091618"
    owner.fcst_run.addItems(["06Z Wed 16 Sep"])
    owner._fcst_run_stamps = {"06Z Wed 16 Sep": "2026091606"}
    mb.apply_event({"kind": "run", "value": "06Z Wed 16 Sep"})
    st = mb.payload()
    assert st["run_stamp"] == "2026091606"
    assert st["runs"]["items"][1] == {"label": "06Z Wed 16 Sep", "stamp": "2026091606"}


def test_regions_with_domains_offer_them_as_the_second_picker(host):
    owner, mb = host
    st = mb.payload()
    assert st["sector_label"] == "Sector" and [s["label"] for s in st["sectors"]] == ["CONUS", "NW", "MW"]
    mb.apply_event({"kind": "region", "value": "Australia"})
    st = mb.payload()
    assert owner.fcst_region.currentText() == "AU"
    assert st["sector_label"] == "Domain"
    assert [s["label"] for s in st["sectors"]] == ["Australia", "Tasmania"]
    mb.apply_event({"kind": "sector", "value": "Tasmania"})
    assert owner.fcst_au_domain.currentText() == "Tasmania"
    assert mb.payload()["sector"] == "Tasmania"
    mb.apply_event({"kind": "region", "value": "Global"})
    assert mb.payload()["sectors"] == []


def test_the_analysis_side_shows_the_sector_its_chart_is_drawn_from(host):
    """The analysis row's sector combo is out of sight and restored from the
    saved pickers; the page once offered no Sector on this side, so "United
    States" stood over a Southeast chart with nothing to change it."""
    owner, mb = host
    owner.conus_sector = QComboBox(owner)
    owner.conus_sector.addItems(["CONUS", "NW", "SE"])
    owner.conus_sector.setCurrentText("SE")         # as the saved pickers left it
    owner.au_domain = QComboBox(owner)
    owner.au_domain.addItems(["AU", "SY"])
    aimed = []
    owner._ana_aim = lambda force=False: aimed.append(owner.conus_sector.currentText())
    mb.apply_event({"kind": "mode", "value": "Analysis"})
    st = mb.payload()
    assert st["sector_label"] == "Sector" and st["sector"] == "SE"
    assert [s["label"] for s in st["sectors"]] == ["CONUS", "NW", "SE"]
    key_se, aims = st["key"], owner.aims
    mb.apply_event({"kind": "sector", "value": "CONUS"})
    assert owner.conus_sector.currentText() == "CONUS"
    assert owner.fcst_sector.currentText() == "CONUS", "the forecast card's is its own"
    assert aimed[-1] == "CONUS", "the analysis rota renders the sector picked"
    assert owner.aims == aims, "no fan changed: the fan rota is not re-aimed"
    assert mb.payload()["key"] != key_se, "another sector is another chart"
    mb.apply_event({"kind": "region", "value": "Australia"})
    st = mb.payload()
    assert st["sector_label"] == "Domain"
    assert [s["label"] for s in st["sectors"]] == ["AU", "SY"]


def test_fronts_and_the_prebuild_switch_are_the_cards(host):
    owner, mb = host
    st = mb.payload()
    assert st["fronts"] == {"on": False, "enabled": True}
    mb.apply_event({"kind": "fronts", "value": True})
    assert owner.fcst_fronts.isChecked() and mb.payload()["fronts"]["on"]
    owner.fcst_map_type.setCurrentText("500 mb Relative Vorticity")
    assert not mb.payload()["fronts"]["enabled"], "fronts ride the surface chart only"
    assert mb.payload()["fan_enabled"]
    mb.apply_event({"kind": "fan", "value": False})
    assert not owner.fan_prebuild.isChecked() and not mb.payload()["fan_enabled"]
    assert mb.payload()["rota"] == "off"


def test_saving_keeps_the_frame_and_the_map_swap_is_the_owners(host, tmp_path):
    owner, mb = host
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:3]), "skip": set(), "fps": 8, "age": 1}
    mb.refresh(now=True)
    mb.apply_event({"kind": "save", "hour": 6})
    assert owner.kept == [(owner.warm["hours"][6], "F006")]
    assert "Saved F006" in mb.payload()["status"]
    mb.apply_event({"kind": "map"})
    assert owner.swapped is False
    mb.apply_event({"kind": "no such kind"})              # an older page's word: ignored


def test_a_repeated_answer_is_said_again_and_an_old_one_never(host, tmp_path, app):
    """The push is deduplicated and the page flashed only a changed string,
    so pressing D twice on the same hour showed 'Saving F006…' and then
    nothing. And the status was never cleared: a page baked with it, or
    loaded again after a crash, flashed the hours-old 'Saved F006' as news."""
    owner, mb = host
    hours = owner._fcst_anim_spec()[0]["hours"]
    owner.warm = {"hours": _frames(tmp_path, hours[:3]), "skip": set(), "fps": 8, "age": 1}
    mb.refresh(now=True)
    mb.apply_event({"kind": "save", "hour": 6})      # said before the page is up
    view = FakeView()
    mb.web = view
    mb._sync_web(mb.payload())
    with open(mb._page_path, encoding="utf-8") as fh:
        assert "Saved F006" not in fh.read(), "a status was baked into the page on disk"
    mb._web_loaded(True)

    def last():
        return json.loads(view.pushes()[-1].split("FB_SET(", 1)[1][:-2])
    assert last()["status"].startswith("💾 Saved F006"), "a status said while loading was lost"
    n = len(view.pushes())
    mb.apply_event({"kind": "save", "hour": 6})
    mb.refresh(now=True)
    mb.apply_event({"kind": "save", "hour": 6})
    mb.refresh(now=True)
    said = [json.loads(j.split("FB_SET(", 1)[1][:-2]) for j in view.pushes()[n:]]
    saves = [st for st in said if st["status"].startswith("💾 Saved F006")]
    assert len(saves) == 2, "the same answer twice reached the page once"
    assert saves[0].get("status_seq") != saves[1].get("status_seq")
    # the renderer dies and the page comes back: nothing old is news
    mb._page_crashed("Crashed", 9)
    mb._reload_page()
    mb._web_loaded(True)
    assert last()["status"] == "", "a page loaded again was handed an old status"
    app.processEvents()


def test_a_page_that_never_answers_is_said_not_shown_dark(host, monkeypatch):
    """The failure Evan met first: a pane of bare theme background and no
    word why. If the page has not answered within the watchdog, the stage
    says so and points at the way back."""
    owner, mb = host
    view = FakeView()
    mb.web = view
    mb._sync_web(mb.payload())
    assert not view.visible
    mb._load_overdue()
    assert not mb.stage.isHidden() and "has not answered" in mb.stage.text()
    assert not view.visible
    mb._web_loaded(True)                    # late is still an answer
    assert view.visible and mb.stage.isHidden()
    mb._load_overdue()                      # the watchdog firing late is a no-op
    assert view.visible and mb.stage.isHidden()


def test_the_splash_bakes_and_loads_the_page_before_anyone_looks(host):
    """Evan: "the splash screen should have this loaded. that's the point in
    the splash screen." prewarm() makes and loads the page without waiting
    for a showEvent; page_ready() is the splash's predicate and turns true
    only when the page has answered."""
    owner, mb = host
    assert mb.page_ready(), "with no view to wait for, the splash must not wait"
    view = FakeView()
    mb.web = view
    assert not mb.page_ready()
    mb.prewarm()
    assert mb._shown, "a prewarmed page must count as shown, or the first show re-bakes it"
    assert len(view.urls) == 1 and view.urls[0].endswith("model_page.html")
    assert not view.visible and "Loading" in mb.stage.text()
    assert not mb.page_ready(), "ready before the page answered"
    mb._web_loaded(True)
    assert mb.page_ready() and view.visible and mb.stage.isHidden()


def test_the_f1_sheet_lists_the_model_page_and_globe_keys():
    """F1 said D draws on the globe and nothing about the model page, where
    one D writes a 7 MB PNG into the output folder, and it left out the
    globe's other pencil keys."""
    class Win:
        tabs = type("T", (), {"count": staticmethod(lambda: 5)})()

        def __getattr__(self, name):
            return lambda *a, **k: None
    rows = dict(G.WeatherLauncherApp._shortcut_table(Win()))
    page = dict((k, what) for k, what, _fn in rows["On the Charts page"])
    assert "output folder" in page["D"] and "Space" in page and "M" in page
    globe = [k for k, _what, _fn in rows["On the globe"]]
    assert "A / T / M / E" in globe and "Ctrl+Z / Ctrl+Y" in globe
    assert all(fn is None for _k, _w, fn in rows["On the Charts page"]), \
        "a page key was bound as a window-wide shortcut"


def test_the_host_reaches_the_running_launcher_never_a_second_copy(host, monkeypatch):
    """The app runs as __main__, so `import frostbyte_gui` from inside it
    executes a SECOND copy of the launcher module — and that copy's
    make_web_view built a second QWebEngineProfile on the same store, which
    is what ate 37 GB three times on 2026-09-16. The host must resolve the
    launcher through the OWNER's module and only fall back to the imported
    module for a stub owner."""
    import sys
    import types
    owner, mb = host
    # a stub owner (this test's Owner) has no launcher module: the real one
    assert fb_codmodels._gui(owner) is G
    # an owner built by the running launcher — whatever its module is called
    fake = types.ModuleType("frostbyte_main_for_test")
    fake.PREVIEW_ROOT = G.PREVIEW_ROOT
    fake.FAN_MAX_FRAMES = 7
    fake.make_web_view = lambda menu=False: (FakeView(), object())
    monkeypatch.setitem(sys.modules, fake.__name__, fake)
    Launched = type("Launched", (Owner,), {"__module__": fake.__name__})
    launched = Launched()
    assert fb_codmodels._gui(launched) is fake
    mb2 = fb_codmodels.ModelBrowser(launched)
    launched.frames_cap = 8
    assert mb2.payload()["rota"] == "over_cap", "the cap must come from the launcher's own module"
    import re
    src = open(fb_codmodels.__file__, encoding="utf-8").read()
    body = src.split("def _gui(", 1)[0]          # statements, not the prose about them
    assert not re.search(r"(?m)^\s*(import frostbyte_gui\b|from frostbyte_gui\s+import)", body), \
        "the host imports the launcher outside _gui's last-resort fallback"


# ---------------------------------------------------------------------------
# The polar regions are the round charts
# ---------------------------------------------------------------------------
def test_a_polar_region_is_the_round_chart_and_offers_no_sector(host):
    """Evan, 2026-09-16: Antarctica off the region map drew the Peninsula
    sector — "next to useless". It led with POLAR after that; on 2026-09-20
    the plate-carrée sectors were deleted outright ("they're useless lol"),
    so a polar region has no second picker at all and the page draws none."""
    owner, mb = host
    owner.fcst_region.addItems(["ARCTIC", "ANTARCTICA"])
    assert not hasattr(owner, "fcst_ant_domain")
    assert not hasattr(owner, "fcst_arc_domain")
    for label, code in (("Antarctica", "ANTARCTICA"), ("Arctic", "ARCTIC")):
        mb.apply_event({"kind": "region", "value": label})
        assert owner.fcst_region.currentText() == code
        st = mb.payload()
        assert st["sectors"] == [] and st["sector"] == "", st


def test_the_launcher_puts_the_page_on_an_analysis_without_aiming_the_rota(host):
    """Browse's 🗺 Chart in Products arms a region's ANALYSIS row, and the
    page has to stand on that row, or its Generate runs the forecast card.
    That handoff asked for no forecast, so the rota is left alone: aiming it
    kills a piece in flight and starts a render.

    A region picked on the page's ANALYSIS side does not aim the forecast
    either (Evan, 2026-09-21: "if i click off something then it needs to
    stop loading that" -- the WPac MSLP fan built past the budget under a
    thickness he was waiting on). Stepping onto Forecast aims it, and a
    region picked there aims, as it always did."""
    owner, mb = host
    owner.eu_map_group = QComboBox(owner)
    owner.eu_map_group.addItems(["Upper Air"])
    owner.eu_map_type = QComboBox(owner)
    owner.eu_map_type.addItems(["300 mb Wind Speed"])
    assert mb._mode == "Forecast"
    assert mb.show_analysis("Europe", status="EU analysis. Press Generate.")
    assert owner.fcst_region.currentText() == "EU"
    assert owner.aims == 0, "the handoff re-aimed the forecast rota"
    st = mb.payload()
    assert (st["mode"], st["region"], st["product"]) == \
        ("Analysis", "Europe", "300 mb Wind Speed")
    assert st["status"] == "EU analysis. Press Generate."
    assert mb._row()[1] is owner.eu_map_type
    assert mb.show_analysis("Atlantis") is False
    assert owner.fcst_region.currentText() == "EU"
    mb.apply_event({"kind": "region", "value": "United States"})
    assert owner.aims == 0, "a region picked on Analysis aimed the forecast"
    mb._pick_mode("Forecast")
    assert owner.aims == 1, "stepping onto Forecast did not aim its fan"
    mb.apply_event({"kind": "region", "value": "Europe"})
    assert owner.aims == 2, "a region picked on Forecast stopped aiming"


def test_leaving_a_side_stops_what_it_was_rendering(host, monkeypatch):
    """Evan, 2026-09-21: "if i click off something then it needs to stop
    loading that". Stepping onto Analysis drops the forecast fan's aim and
    its piece in flight; stepping onto Forecast drops the analysis build."""
    owner, mb = host
    calls = []
    monkeypatch.setattr(owner, "_fan_unaim", lambda: calls.append("fan"),
                        raising=False)
    monkeypatch.setattr(owner, "_ana_unaim", lambda: calls.append("ana"),
                        raising=False)
    mb._pick_mode("Analysis")
    assert calls == ["fan"]
    mb._pick_mode("Forecast")
    assert calls == ["fan", "ana"]


def test_a_background_fan_sits_out_while_the_page_is_on_analysis():
    """The fan rota's gate: nothing starts from a tick while the reader is on
    the Analysis side, and a background lane waits behind a clicked chart."""
    class Page:
        _mode = "Analysis"

    class O:
        model_browser = Page()
    o = O()
    assert G._charts_side(o) == "Analysis"
    assert not G._charts_click_in_flight(o)
    o._ana_proc, o._ana_build_asked = object(), True
    assert G._charts_click_in_flight(o)
    o._ana_build_asked = False            # the background walk, not a click
    assert not G._charts_click_in_flight(o)


class PolarCard(QWidget):
    """The forecast card's recipe methods, borrowed off the real window, on
    only the widgets they read — the launcher itself is five gigabytes."""
    W = G.WeatherLauncherApp
    for _n in ("_FCST_POLAR", "_FCST_POLAR_SCRIPT", "_FCST_POLAR_CMD",
               "_FCST_REGION_SCRIPT", "_FCST_CMD", "_fcst_is_polar",
               "_fcst_script_cmd", "_fcst_region_args", "_fcst_anim_spec",
               "_FCST_BLEND_LABEL", "_FCST_OCONUS_MODELS",
               "_fcst_models_for", "_fcst_model_for", "_fcst_blend_region",
               "_fcst_world_sector", "_FCST_MODEL_ARG", "_read_fps", "_maybe_boxology", "_maybe_roads",
               "_maybe_temp_stamps"):
        locals()[_n] = W.__dict__[_n]
    del _n

    def __init__(self):
        super().__init__()

        def combo(items, cur):
            c = QComboBox(self)
            c.addItems(items)
            c.setCurrentText(cur)
            return c
        self.fcst_region = combo(["ANTARCTICA", "ARCTIC"], "ANTARCTICA")
        # No domain combos: the polar sectors were deleted on 2026-09-20.
        self.fcst_model = combo(["GFS"], "GFS")
        self.fcst_map_type = combo(["500 mb Relative Vorticity",
                                    "300 mb Wind Speed"],
                                   "500 mb Relative Vorticity")
        self.fcst_step = combo(["6"], "6")
        self.fcst_rng = G.RangeSlider(0, 384, 6)
        self.fcst_rng.set_handles(0, 48)
        self.fcst_fps = QLineEdit("8", self)
        self.fcst_fronts = QCheckBox(self)
        self.regional_roads = QCheckBox(self)     # off -> --no-roads


def test_a_polar_region_only_ever_runs_the_circumpolar_engine(app):
    """Both poles are the disc, with no way back to a plate-carrée sector:
    the sectors were deleted on 2026-09-20, so there is no domain combo to
    read and no --domain in the recipe."""
    card = PolarCard()
    spec, why = card._fcst_anim_spec()
    assert why is None, why
    argv = spec["command"][1:]
    assert os.path.basename(argv[0]) == "antarctica_polar.py"
    assert argv[1] == "z500" and argv[2:4] == ["--fhr", "0-48/6"]
    assert "--domain" not in argv and "--no-roads" not in argv, \
        "the disc engine's argparse takes neither"
    card.fcst_region.setCurrentText("ARCTIC")
    card.fcst_map_type.setCurrentText("300 mb Wind Speed")
    spec, _ = card._fcst_anim_spec()
    assert os.path.basename(spec["command"][1]) == "arctic_polar.py"
    assert spec["command"][2] == "jet300"
    assert "--domain" not in spec["command"][1:]
    assert card._fcst_is_polar("ARCTIC") and card._fcst_is_polar("ANTARCTICA")


def test_every_polar_label_is_a_product_the_disc_engines_draw():
    import arctic_polar
    import antarctica_polar
    for mod in (arctic_polar, antarctica_polar):
        for label, prod in G.WeatherLauncherApp._FCST_POLAR_CMD.items():
            assert prod in mod.PRODUCTS, (mod.__name__, label, prod)


def test_a_page_that_recovered_starts_its_count_afresh(host, app, monkeypatch):
    """The give-up is for a renderer that CANNOT come up. A page that loaded,
    answered and stayed up for a while before crashing again (an OOM kill on a
    busy machine, three times in five minutes) is a page that works, and the
    fourth crash must not stop it for the rest of the session."""
    owner, mb = host
    view = FakeView()
    mb.web = view
    clock = [1000.0]
    monkeypatch.setattr(fb_codmodels.time, "time", lambda: clock[0])
    mb._sync_web(mb.payload())
    for n in range(5):
        mb._web_loaded(True)
        assert mb._web_ready
        clock[0] += mb.PAGE_STABLE_S + 5            # up, and in use, for a while
        mb._page_crashed("Killed", 9)
        assert not mb._gave_up, f"gave up on crash {n + 1} of a page that kept recovering"
        assert mb._reload_timer.interval() == 2000, "a recovered page waits the first step"
        clock[0] += 3
        mb._reload_page()
    # ...while crashes that come faster than the page can settle still count
    # (the last recovered crash is the first of them) and still give up.
    waits = []
    for _ in range(3):
        mb._web_loaded(True)
        clock[0] += 1                                # up for a second, no more
        mb._page_crashed("Killed", 9)
        if mb._gave_up:
            break
        waits.append(mb._reload_timer.interval() // 1000)
        clock[0] += 1
        mb._reload_page()
    assert waits == [10, 60], waits
    assert mb._gave_up, "crashes faster than the page can settle never gave up"


def test_save_hour_routes_to_preview_tab(host, tmp_path):
    """Saving an hour from the model page copies the frame to the output folder
    and routes it directly to the Preview tab."""
    owner, mb = host
    frame = tmp_path / "frame_012.png"
    frame.write_bytes(b"PNG...")
    mb._frames = {12: str(frame)}
    dest_path = tmp_path / "out_012.png"
    dest_path.write_bytes(b"PNG...")

    saved_pop = []
    owner._keep_anim_frame = lambda path, label: str(dest_path)
    owner._open_product_popup = lambda paths, title: saved_pop.append((paths, title))

    mb._save_hour(12)
    assert len(saved_pop) == 1
    assert saved_pop[0][0] == [str(dest_path)]
    assert "F012" in saved_pop[0][1]


def test_saving_a_pane_frame_renders_the_hour_again_at_full_size(host,
                                                                tmp_path):
    """The page's frames are drawn for its pane (fb_pane: about 2000 px, the
    type enlarged to be read at 630 px of height) -- the right picture to look
    at and the wrong one to keep. Evan, 2026-09-19, the same hour he asked for
    them: "i want to keep the big size for the rendered or saved product
    though. im not sure if that's possible without rerendering it via a python
    command". It is not, so that is what Save does: the FAN'S OWN command for
    that one hour, pinned to the cycle the frame on screen came out of, and
    the page says so while it waits. Nothing is copied."""
    import json
    owner, mb = host
    frame = tmp_path / "frame_004.png"
    frame.write_bytes(b"PNG...")
    (tmp_path / "frame_004.png.geo.json").write_text(json.dumps(
        {"axes_px": [1, 2, 3, 4], "extent": [0, 1, 2, 3], "look": "pane"}))
    mb._frames = {12: str(frame)}
    owner.warm = {"hours": {12: str(frame)}, "skip": set(),
                  "run": "2026091900"}
    asked, copied, popped = [], [], []
    owner._keep_anim_frame = lambda *a: copied.append(a) or "x"
    owner._open_product_popup = lambda paths, title: popped.append((paths, title))
    owner._still_of_fan = staticmethod(G.WeatherLauncherApp._still_of_fan)
    owner._save_full = lambda cmd, done: asked.append((cmd, done)) or True

    mb._save_hour(12)
    assert not copied, "a picture drawn for a 630 px pane was filed as the product"
    assert len(asked) == 1
    cmd, done = asked[0]
    assert cmd[cmd.index("--fhr") + 1] == "12"
    assert "--animate" not in cmd and "--fps" not in cmd
    assert cmd[cmd.index("--run") + 1] == "2026091900", \
        "the saved chart must be off the cycle that was on screen"
    assert "full size" in mb._status and "Rendering F012" in mb._status
    assert "15 s" not in mb._status, "no promised number: the page keeps time instead"
    assert mb._save_clock is not None and mb._save_clock.isActive()

    out = tmp_path / "fcst_gfs_mslp_f012.png"
    out.write_bytes(b"PNG...")
    done(str(out), "")
    assert "Saved F012 at full size in 0:0" in mb._status
    assert mb._save_clock is None
    assert popped == [([str(out)], "Model Frame (F012)")]
    done(None, "the render exited 1")
    assert "Could not save F012" in mb._status and "exited 1" in mb._status

    # one at a time: the lane says no, and the page says why
    owner._save_full = lambda cmd, done: False
    mb._save_hour(12)
    assert "one at a time" in mb._status


def test_a_frame_that_is_a_product_is_still_copied(host, tmp_path):
    """A frame made before the pane look, or by an engine that does not draw
    it, IS the product: it says nothing in its sidecar, and Save copies it the
    way it always did, without a render."""
    owner, mb = host
    frame = tmp_path / "frame_012.png"
    frame.write_bytes(b"PNG...")
    mb._frames = {12: str(frame)}
    rendered = []
    owner._save_full = lambda *a: rendered.append(a) or True
    owner._keep_anim_frame = lambda path, label: str(frame)
    owner._open_product_popup = lambda *a: None
    mb._save_hour(12)
    assert not rendered and "Saved F012" in mb._status


def test_a_copied_analysis_chart_lands_on_preview_too(host, tmp_path):
    """Evan, 2026-09-21, on the Arctic 300 mb chart: "why doesnt clicking
    save not show this in the preview tab". An analysis chart not drawn for
    the pane (the polar disc, the OCONUS adapters) is copied rather than
    re-rendered, and that branch filed it in the tree without docking it --
    the one save of three that never reached Preview."""
    owner, mb = host
    mb._mode = "Analysis"
    frame = tmp_path / "arc_polar_jet300.png"
    frame.write_bytes(b"PNG...")
    dest = tmp_path / "out" / "arc_polar_jet300.png"
    dest.parent.mkdir()
    dest.write_bytes(b"PNG...")
    mb._frames = {0: str(frame)}
    popped = []
    owner._save_full = lambda *a: True
    owner._keep_preview = lambda path: str(dest)
    owner._open_product_popup = lambda paths, title: popped.append((paths, title))
    mb._save_hour(0)
    assert "Saved" in mb._status
    assert popped == [([str(dest)], "Analysis chart")]


# ---------------------------------------------------------------------------
# 2026-09-20 — "its not saying whats wrong either or even letting me know it
# wont build": the model row dims what cannot draw the picked product
# ---------------------------------------------------------------------------
def _ens_row(owner, product):
    owner._FCST_MODEL_MAX = dict(owner._FCST_MODEL_MAX,
                                 **{"GEFS Ensemble": 384, "GEPS Ensemble": 384,
                                    "AIGEFS": 384, "RRFS Ensemble": 60})
    if owner.fcst_map_type.findText(product) < 0:
        owner.fcst_map_type.addItem(product)
    owner.fcst_map_type.setCurrentText(product)


def test_the_model_row_dims_what_cannot_draw_this_product(host):
    """The Ensemble group is two different ensembles' work. Picking a
    mean-and-spread chart leaves the three ensembles that post a spread
    pressable and dims the rest; picking a paintball leaves the RRFS
    Ensemble. A dimmed button carries the reason in its own tip, so the
    answer is on screen before anything is pressed."""
    owner, mb = host
    _ens_row(owner, "500 mb Height Mean & Spread")
    live = {m["name"]: m for m in mb._models() if not m["off"]}
    assert set(live) == {"GEFS Ensemble", "GEPS Ensemble", "AIGEFS"}
    off = {m["name"]: m for m in mb._models() if m["off"]}
    assert "GEFS Ensemble" in off["GFS"]["tip"], off["GFS"]["tip"]

    _ens_row(owner, "Updraft Helicity Paintball")
    live = {m["name"]: m for m in mb._models() if not m["off"]}
    assert set(live) == {"RRFS Ensemble"}

    # ...and the storm-scale ensemble is the one dimmed on an ordinary chart:
    # five runs drawn together is not a forecast to ask one product of.
    owner.fcst_map_type.setCurrentText("500 mb Relative Vorticity")
    off = {m["name"] for m in mb._models() if m["off"]}
    assert off == {"RRFS Ensemble"}

    # The same row answers for every other by-design gap, not only the
    # ensembles: simulated radar is a convection-allowing model's picture.
    _ens_row(owner, "Simulated Reflectivity (HRRR/NAM3k)")
    dim = {m["name"]: m for m in mb._models() if m["off"]}
    assert "GFS" in dim and "convection" in dim["GFS"]["tip"], dim.get("GFS")
    assert not any(m["off"] for m in mb._models() if m["name"] == "HRRR")


def test_the_analysis_side_keeps_every_model(host):
    """_models is shared with the Analysis side, which has no forecast
    product to judge a model against — every button stays as it was."""
    owner, mb = host
    _ens_row(owner, "500 mb Height Mean & Spread")
    mb._mode = "Analysis"
    assert not any(m["off"] for m in mb._models())


def test_the_analysis_pane_prints_the_reason_the_rota_gives(host):
    """The Analysis side's empty pane is the rota's sentence (rota_hint), so
    a refusal or a failed render reaches the reader through the same slot
    that used to say only "<product> renders in the background and appears
    here" — which, for a chart the rota could not even ask for, it never
    would (frostbyte_gui._ana_state)."""
    owner, mb = host
    mb.apply_event({"kind": "mode", "value": "Analysis"})
    owner._ana_state = lambda: ("refused", "Script not found: nothing")
    st = mb.payload()
    assert st["empty"] == "Script not found: nothing"
    assert st["rota"] == "refused"
    assert not st["building"], "a refusal is not a render in flight"

    owner._ana_state = lambda: ("cooldown", "The RAP has not posted an "
                                            "analysis for this hour yet. "
                                            "The rota tries again in 8 min.")
    assert "RAP has not posted" in mb.payload()["empty"]

    # ...and with nothing wrong, the slot says what it always said.
    owner._ana_state = lambda: ("idle", "")
    assert "appears here" in mb.payload()["empty"]


# ---------------------------------------------------------------------------
# HREF and SREF (2026-09-28): their product groups only while they are the
# model; their buttons always work, landing on their nearest own chart; and
# leaving goes back to the chart before
# ---------------------------------------------------------------------------
class EnsCard(Owner):
    GROUPS = {"Surface": ["Surface Forecast (MSLP)", "2 m Temperature"],
              "Precip & Clouds": ["Total Precip Accumulation",
                                  "Simulated Reflectivity (HRRR/NAM3k)"],
              "HREF": list(G.HREF_PRODUCTS),
              "SREF": list(G.SREF_PRODUCTS)}

    def __init__(self):
        super().__init__()
        self.fcst_model.clear()
        self.fcst_model.addItems(["RRFS", "HRRR", "HREF", "SREF", "GFS"])
        self.fcst_model.setCurrentText("RRFS")
        self._FCST_MODEL_MAX = {"RRFS": 60, "HRRR": 48, "HREF": 48,
                                "SREF": 87, "GFS": 384}
        self.fcst_map_group.clear()
        self.fcst_map_group.addItems(list(self.GROUPS))
        self.fcst_map_type.clear()
        self.fcst_map_type.addItems([i for v in self.GROUPS.values() for i in v])
        self.fcst_map_group.setCurrentText("Precip & Clouds")
        self.fcst_map_type.setCurrentText("Simulated Reflectivity (HRRR/NAM3k)")

    def _fcst_groups(self, code):
        return dict(self.GROUPS)


@pytest.fixture
def ens(app, tmp_path, monkeypatch):
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path / "preview"))
    owner = EnsCard()
    return owner, fb_codmodels.ModelBrowser(owner)


def test_the_ensembles_own_groups_show_only_on_their_model(ens):
    owner, mb = ens
    groups = [c["group"] for c in mb._catalog()]
    assert "HREF" not in groups and "SREF" not in groups, groups
    owner.fcst_model.setCurrentText("HREF")
    groups = [c["group"] for c in mb._catalog()]
    assert "HREF" in groups and "SREF" not in groups, groups


def test_the_href_button_works_from_any_chart_and_says_where_it_goes(ens):
    owner, mb = ens
    m = {x["name"]: x for x in mb._models()}
    assert not m["HREF"]["off"], "HREF was dim, the only way in its own group"
    assert m["HREF"]["tip"] == "Switches to HREF PMM Composite Reflectivity."
    assert not m["SREF"]["off"]


def test_into_href_and_back_again(ens):
    owner, mb = ens
    mb._pick_model("HREF")
    assert owner.fcst_model.currentText() == "HREF"
    assert owner.fcst_map_group.currentText() == "HREF"
    assert owner.fcst_map_type.currentText() == "HREF PMM Composite Reflectivity"
    # every other model is a way back, to the chart before HREF
    m = {x["name"]: x for x in mb._models()}
    assert not m["RRFS"]["off"], m["RRFS"]["tip"]
    mb._pick_model("RRFS")
    assert owner.fcst_model.currentText() == "RRFS"
    assert owner.fcst_map_group.currentText() == "Precip & Clouds"
    assert owner.fcst_map_type.currentText() == "Simulated Reflectivity (HRRR/NAM3k)"


def test_a_counterpart_is_the_nearest_chart_of_their_own():
    href, sref = list(G.HREF_PRODUCTS), list(G.SREF_PRODUCTS)
    assert fb_codmodels._counterpart("Total Precip Accumulation", href) == "HREF PMM 1-h QPF"
    assert fb_codmodels._counterpart("2 m Temperature", sref) == "SREF Mean 2 m Temperature"
    assert fb_codmodels._counterpart("0-3 km Storm-Relative Helicity", sref) \
        == "SREF Prob 0-3 km SRH ≥ 200"
    assert fb_codmodels._counterpart("500 mb Relative Vorticity", href) == href[0]

"""The forecast card's fan rota and Generate, on a card made of the real
methods and only the widgets they read.

test_meso_products_layout.py drives the same code through a whole
WeatherLauncherApp (five gigabytes, a minute to build). This tier borrows the
launcher's own recipe and rota methods onto a bare QWidget, the way
test_codmodels_host.PolarCard does, so each rule here runs in milliseconds and
without a lane: _start_lane is always stubbed, and nothing renders.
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

W = G.WeatherLauncherApp


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _Page:
    """The model page, as far as the rota talks to it."""
    def __init__(self):
        self.refreshes = 0

    def refresh(self, now=False):
        self.refreshes += 1


class Card(QWidget):
    """The forecast card with the launcher's REAL recipe, rota and Generate
    methods on it."""
    for _n in ("_FCST_POLAR", "_FCST_POLAR_SCRIPT", "_FCST_POLAR_CMD",
               "_FCST_REGION_SCRIPT", "_FCST_CMD", "_FCST_MODEL_ARG",
               "_FCST_BLEND_LABEL", "_FCST_BLEND_NEAR", "_FCST_BLEND_FAR",
               "_FCST_OCONUS_MODELS", "_RRFS_BLEND_MAX", "_BLEND_HRRR_ONLY",
               "_FCST_BLEND_BASE", "_fcst_blend_argv", "_BLEND_TIER_ALONE",
               "_FCST_BLEND_EU_MAX", "_FCST_BLEND_OCONUS_MAX",
               "_fcst_models_for", "_fcst_model_for", "_fcst_blend_region",
               "_fcst_world_sector",
               "_fcst_blend_reach", "_fcst_subcommand_now",
               "_fcst_run_is_synoptic",
               "_HRRR_HOURLY_MAX", "_HRRR_SYNOPTIC_MAX", "_HRRR_OFF_THREDDS",
               "_HRRR_LATENCY_H", "_CONUS_SECTORS", "_fcst_is_polar",
               "_fcst_script_cmd",
               "_fcst_region_args", "_fcst_blend_base", "_fcst_anim_spec",
               "_read_fps", "_read_fhr", "_maybe_boxology", "_maybe_roads",
               "_maybe_temp_stamps",
               "on_run_fcst", "_fan_generate", "run_fan_loop", "_pin_cycle",
               "_fan_index_path", "_fan_index", "_fan_on_run",
               "_fan_current", "_fan_skips", "_fan_register", "_fan_keep_s",
               "_fan_register_live", "_fan_refresh_s", "_fan_lookup",
               "_fan_next_piece", "_fan_build", "_fan_read", "_fan_watchdog",
               "_fan_done", "_fan_complaint", "_fan_say_failed",
               "_fan_serve", "_job_out_root", "_saved_look_env",
               "saved_look", "_FAN_SERVED_MP4_NOTE"):
        if _n in W.__dict__:
            locals()[_n] = W.__dict__[_n]
    del _n

    def __init__(self):
        super().__init__()

        def combo(items, cur):
            c = QComboBox(self)
            c.addItems(items)
            c.setCurrentText(cur)
            return c
        self.fcst_region = combo(["CONUS", "ATL", "GLOBAL"], "CONUS")
        # The whole list the card offers, so a sector outside the CONUS
        # box (Alaska, Hawaii...) can be set here the way it is on the card.
        self.fcst_sector = combo(W._conus_sector_items(), "CONUS")
        self.fcst_ant_domain = combo(["POLAR", "AP"], "POLAR")
        self.fcst_arc_domain = combo(["POLAR", "GR"], "POLAR")
        self.fcst_au_domain = combo(["AU"], "AU")
        self.fcst_model = combo(["FrostByte Blend", "GFS", "NAM", "NAM 3km",
                                 "HRRR", "ECMWF"], "GFS")
        self.fcst_run = combo(["Latest"], "Latest")
        self.fcst_map_type = combo(["500 mb Relative Vorticity",
                                    "Surface Forecast (MSLP)"],
                                   "500 mb Relative Vorticity")
        self.fcst_step = combo(["1", "3", "6", "12"], "6")
        self.fcst_rng = G.RangeSlider(0, 384, 6)
        self.fcst_rng.set_handles(0, 24)
        self.fcst_fps = QLineEdit("8", self)
        self.fcst_fhr = QLineEdit("24", self)
        self.fcst_fronts = QCheckBox(self)
        self.regional_roads = QCheckBox(self)
        self.regional_roads.setChecked(True)
        self.fcst_still = QRadioButton(self)
        self.fcst_anim = QRadioButton(self)
        self.fcst_still.setChecked(True)
        self._fcst_run_stamps = {}
        self._saved_look_pref = "minimal"
        self.preview_first = True
        self.fan_prebuild_enabled = True
        self._fan_proc = None
        self._fan_spec = None
        self._fan_fail = {}
        self._fan_seen = (None, 0.0)
        self._runners = set()
        self.model_browser = _Page()
        self.spawned = []
        self.served = []
        self.flashes = []
        self.errors = []
        self.ticks = 0

    # the launcher's surroundings, recorded rather than run
    def _spawn_job(self, command, output_image_name=None, want_anim=False,
                   **_kw):
        self.spawned.append((list(command), want_anim))

    def _on_anim_result(self, *a, **k):
        self.served.append((a, k))

    def _flash_status(self, text, *_a, **_k):
        self.flashes.append(text)

    def _error(self, text):
        self.errors.append(text)

    def _fan_tick(self, asked=False):
        self.ticks += 1

    def _run_ai(self, fn, on_done):
        on_done(fn())                      # the worker thread, inline


class _Proc:
    """What _fan_done asks of the lane's process."""
    def deleteLater(self):
        pass


@pytest.fixture
def card(app, tmp_path, monkeypatch):
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path / "preview"))
    return Card()


def _frames(tmp_path, name, n):
    from PyQt6.QtGui import QImage
    d = tmp_path / "preview" / "forecast_maps" / "20260917" / name
    d.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        img = QImage(8, 6, QImage.Format.Format_RGB32)
        img.fill(0x101010 * (i + 1))
        assert img.save(str(d / f"frame_{i:03d}.png"))
    return d


# ---------------------------------------------------------------------------
# e5cc2df5 — the rota writes into the scratch whatever "preview first" says
# ---------------------------------------------------------------------------
def test_the_rota_writes_into_the_scratch_with_preview_first_off(card,
                                                                 monkeypatch):
    """Settings' "preview first" decides where a person's OWN run goes. With
    it off _job_out_root() says the output tree, and the rota took its root
    from there: up to sixty-five unrequested charts per recipe filed into
    output/forecast/<date> every cycle."""
    seen = {}
    monkeypatch.setattr(
        G, "_start_lane",
        lambda proc, program, args=None, env=None, **k: seen.update(
            env=dict(env or {})))
    card.preview_first = False
    assert card._job_out_root() is None, "the switch no longer means this"
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    card._fan_build(spec)
    card._fan_proc = None
    assert seen, "the lane never started"
    assert seen["env"].get("FROSTBYTE_OUTPUT") == G.PREVIEW_ROOT, \
        "with preview first off the rota wrote into the real output tree"
    assert os.path.isdir(G.PREVIEW_ROOT)


# ---------------------------------------------------------------------------
# 6064cfd2 — every ending of a piece reaches the page
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("ending", ["failed", "killed_aimed_away"])
def test_a_piece_that_did_not_land_still_refreshes_the_page(card, ending):
    """The page said "building 9 hours…" with ↻ Build disabled while the
    piece ran, and only a landed piece pushed a new state. A failure, a
    watchdog kill or the Pre-build switch turned off left it saying so until
    someone touched a picker: the page has no timer that asks again."""
    spec, _why = card._fcst_anim_spec()
    proc = _Proc()
    card._fan_proc, card._fan_spec = proc, spec
    card._fan_out, card._fan_hours, card._fan_live = [], [], {}
    card._fan_run = ""
    card._fan_seen = (spec["key"] if ending == "failed" else "elsewhere", 0.0)
    card._fan_done(spec, 1, proc)
    assert card._fan_proc is None
    assert card.model_browser.refreshes >= 1, \
        f"a {ending} piece never told the page the lane was free"
    if ending == "failed":
        assert card._fan_fail.get(spec["key"]), "the failure was not booked"


# ---------------------------------------------------------------------------
# 9d3003b4 — a regional piece that cannot be paired is not "Pre-built"
# ---------------------------------------------------------------------------
def _lane_ending(card, spec, lines, announced=None, hours=None):
    proc = _Proc()
    card._fan_proc, card._fan_spec = proc, spec
    card._fan_out = list(lines)
    card._fan_hours = list(hours or [])
    card._fan_live = dict(announced or {})
    card._fan_run = "2026091700"
    card._fan_seen = (spec["key"], 0.0)
    return proc


def test_an_announced_regional_piece_files_every_hour_it_placed(card,
                                                                tmp_path):
    """ATL's first piece: F000's still has no _fNNN tag, so the narration
    names only the later hours, and one frame (F018) did not render. The
    count could not be paired, nothing was filed, and the rota flashed
    "Pre-built" and rendered the same piece again, every lap. The adapter now
    announces each frame it placed (ANIM_FRAME), and those are filed as they
    are."""
    card.fcst_region.setCurrentText("ATL")
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert "atl_weather_maps.py" in spec["key"]
    hours = spec["hours"]                          # 0, 6, 12, 18, 24
    d = _frames(tmp_path, "anim_atl_vort500_20260917", 4)
    placed = [0, 6, 12, 24]                        # F018 failed
    announced = {h: str(d / f"frame_{i:03d}.png")
                 for i, h in enumerate(placed)}
    proc = _lane_ending(card, spec, [f"ANIM_FRAMES_DIR {d}"], announced,
                        hours=[6, 12, 24])         # all the tags could say
    card._fan_done(spec, 0, proc)
    warm = card._fan_lookup(spec["key"])
    assert warm, "an announced piece filed nothing"
    assert warm["hours"] == {h: announced[h] for h in placed}
    assert warm["skip"] == {18}, \
        "only the hour that did not come back is skipped"
    assert card.flashes and "Pre-built" in card.flashes[-1]
    assert not card._fan_fail.get(spec["key"])
    assert card._fan_next_piece(spec) is None or \
        card._fan_next_piece(spec)["hours"][0] != hours[0], \
        "the rota went back for the piece it had just filed"


def test_a_piece_nothing_of_which_can_be_paired_cools_down_quietly(card,
                                                                  tmp_path):
    """No announcements and a count that does not match the ladder: nothing
    can be put on an hour. That is a failure as far as the rota goes — no
    "Pre-built" flash, no straight-back-for-the-next-piece, and a cooldown
    so the same piece is not rendered again next minute."""
    card.fcst_region.setCurrentText("ATL")
    spec, _why = card._fcst_anim_spec()
    d = _frames(tmp_path, "anim_atl_vort500_short", 4)   # 5 asked, 4 made
    proc = _lane_ending(card, spec, [f"ANIM_FRAMES_DIR {d}"],
                        hours=[6, 12, 24])
    card._fan_done(spec, 0, proc)
    assert card._fan_lookup(spec["key"]) is None
    assert not [f for f in card.flashes if "Pre-built" in f], \
        "a piece that filed nothing was announced as pre-built"
    cool = card._fan_fail.get(spec["key"])
    assert cool and cool[1] > time.time(), "no cooldown was booked"
    assert spec["key"] not in card._fan_index(), \
        "hours the model posted went into the skip list"


# ---------------------------------------------------------------------------
# 214aadd1 — a fan pinned to one cycle does not expire on the model's clock
# ---------------------------------------------------------------------------
def _age_hours(card, key, seconds):
    """Put every hour (and skip) of `key` `seconds` into the past."""
    idx = card._fan_index()
    rec = idx[key]
    then = time.time() - seconds
    rec["stamps"] = {h: then for h in rec["stamps"]}
    rec["built"] = then
    with open(card._fan_index_path(), "w", encoding="utf-8") as f:
        json.dump(idx, f)


def test_a_pinned_cycle_stays_built_past_the_models_cadence(card, tmp_path):
    """Pin NAM 3km 12Z: an hour after each hour was built it stopped being
    served, the page's grid went dark from F000, and the rota rendered the
    same finished run again, once an hour, for as long as it stayed pinned.
    A cycle that is pinned never changes."""
    card.fcst_model.setCurrentText("NAM 3km")
    card.fcst_run.addItem("16 Sep 12Z")
    card._fcst_run_stamps = {"16 Sep 12Z": "2026091612"}
    card.fcst_run.setCurrentText("16 Sep 12Z")
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert "--run" in spec["key"].split()
    hours = spec["hours"]
    d = _frames(tmp_path, "anim_fcst_nam3k_pinned", len(hours))
    assert card._fan_register(spec["key"], str(d), 8,
                              command=spec["command"], hours=hours,
                              asked=hours, run="2026091612") == "filed"
    _age_hours(card, spec["key"], 5 * card._fan_refresh_s())
    warm = card._fan_lookup(spec["key"])
    assert warm and sorted(warm["hours"]) == hours, \
        "a pinned run's hours aged out on the model's hourly cadence"
    assert card._fan_next_piece(spec) is None, \
        "the rota was about to render a finished pinned run again"
    # another piece of the same pinned fan keeps the old hours beside it
    e = _frames(tmp_path, "anim_fcst_nam3k_pinned_b", 1)
    card._fan_register_live(spec["key"], 30, str(e / "frame_000.png"),
                            run="2026091612")
    assert sorted(card._fan_lookup(spec["key"])["hours"]) == hours + [30]

    # 'Latest' still ages on the cadence: a newer cycle is due by then.
    card.fcst_run.setCurrentText("Latest")
    latest, _why = card._fcst_anim_spec()
    assert "--run" not in latest["key"].split()
    f = _frames(tmp_path, "anim_fcst_nam3k_latest", len(hours))
    card._fan_register(latest["key"], str(f), 8, command=latest["command"],
                       hours=hours, asked=hours, run="2026091612")
    _age_hours(card, latest["key"], 2 * card._fan_refresh_s())
    assert card._fan_lookup(latest["key"]) is None


# ---------------------------------------------------------------------------
# 6bc7ab45 — the Blend sends a lead past F018 to HRRR only where HRRR has it
# ---------------------------------------------------------------------------
def _model(argv):
    return argv[argv.index("--model") + 1]


@pytest.fixture
def clock(monkeypatch):
    """Set the wall clock's UTC hour (datetime.datetime.now), for code that
    reads it."""
    import datetime as _dt

    class _At(_dt.datetime):
        hour_now = 0

        @classmethod
        def now(cls, tz=None):
            return _dt.datetime(2026, 9, 17, cls.hour_now, 5, tzinfo=tz)
    monkeypatch.setattr(_dt, "datetime", _At)
    return _At


def test_the_blend_does_not_follow_the_clock(card, clock):
    """At 02/08/14/20Z the blend sent leads 19-48 to HRRR for EVERY product.
    forecast_maps drops HRRR past F018 for anything on the THREDDS feed, so a
    500 mb vorticity F036 failed at 02Z and worked at 03Z, and a 0-36 fan's
    recipe key flipped between --model gfs and --model hrrr with the clock,
    orphaning the fan that was built.

    The blend is a COMPOSITE now (2026-09-19): --model gfs --blend, the
    engine laying the RRFS 3 km over the GFS and feathering the seam. The
    RRFS is offered on the 00/06/12/18Z cycles only and all four reach F060,
    so F036 is the blend at every hour of the day -- and the guarantee this
    test was written for is the one still being made: one recipe is one
    command, all day, whatever the wall clock says."""
    card.fcst_model.setCurrentText("FrostByte Blend")
    card.fcst_map_type.setCurrentText("500 mb Relative Vorticity")
    card.fcst_rng.set_handles(0, 36)
    keys = set()
    for hour in range(24):
        clock.hour_now = hour
        assert card._fcst_blend_argv(36) == ("gfs", True), \
            f"vort500 F036 moved with the clock at {hour:02d}Z"
        spec, _why = card._fcst_anim_spec()
        keys.add(spec["key"])
        assert "--blend" in spec["command"]
        card.fcst_fhr.setText("36")
        card.fcst_still.setChecked(True)
        card.on_run_fcst()
        assert _model(card.spawned[-1][0]) == "gfs"
        assert "--blend" in card.spawned[-1][0]
    assert len(keys) == 1, f"one recipe, {len(keys)} keys over a day: {keys}"
    # ...and it goes exactly as far as the RRFS does. Past that the rule
    # still answers (a window can arrive from a preset or a settings file),
    # and the slider is capped so the pickers themselves cannot ask.
    assert card._fcst_blend_reach("CONUS", "vort500") == 60
    assert card._fcst_blend_argv(60) == ("gfs", True)
    assert card._fcst_blend_argv(61) == ("gfs", False), "past the tier"


def test_the_blend_keeps_the_hrrr_for_what_the_rrfs_cannot_draw(card):
    """The RRFS replaced the HRRR as the blend's 3 km rung, but not for the
    products it has no field for: the parcel and shear family (no profile
    stack on the RRFS in forecast_maps' table) and the simulated satellite
    (no BRTMP/SBT in the RRFS CONUS files at all). Those keep the HRRR --
    and with it the HRRR's two horizons: F018 off the THREDDS feed, F048 out
    of the NOMADS files and only off a pinned 00/06/12/18Z run, because
    'Latest' resolves to the newest cycle, usually an hourly one."""
    card.fcst_model.setCurrentText("FrostByte Blend")
    assert "simsat" in card._BLEND_HRRR_ONLY
    assert "eshear" in card._BLEND_HRRR_ONLY and "scp" in card._BLEND_HRRR_ONLY
    assert "refc" not in card._BLEND_HRRR_ONLY, "the RRFS does carry REFC"
    assert card._fcst_blend_base(36, "simsat") == "gfs", "Latest is not a synoptic run"
    assert card._fcst_blend_reach("CONUS", "simsat") == 18
    card._fcst_run_stamps = {"17 Sep 12Z": "2026091712",
                             "17 Sep 13Z": "2026091713"}
    card.fcst_run.addItems(list(card._fcst_run_stamps))
    card.fcst_run.setCurrentText("17 Sep 12Z")
    assert card._fcst_blend_base(36, "simsat") == "hrrr"
    assert card._fcst_blend_reach("CONUS", "simsat") == 48
    assert card._fcst_blend_argv(36, "vort500") == ("gfs", True)
    card.fcst_run.setCurrentText("17 Sep 13Z")
    assert card._fcst_blend_base(36, "simsat") == "gfs"
    # read off the card when the caller does not name the product
    card.fcst_run.setCurrentText("17 Sep 12Z")
    card.fcst_map_type.addItem("Simulated IR Satellite (HRRR/NAM3k)")
    card.fcst_map_type.setCurrentText("Simulated IR Satellite (HRRR/NAM3k)")
    assert card._fcst_blend_base(36) == "hrrr"


def test_the_blend_outside_conus_is_the_icon_tier_and_rides_the_argv(card):
    """An OCONUS adapter takes no --model and never will, so the blend out
    there is the ICON tier switched on over the same GFS frame. It has to be
    IN THE RECIPE: the rota keys a built fan on its argv, and an environment
    switch is invisible to that -- a blend frame and a plain GFS frame of the
    same product and hour would file under one key and answer for each other.

    And it goes only as far as its tier: ICON-EU to F120 in Europe, ICON to
    F180 everywhere else, which is what the hour slider is capped at."""
    card.fcst_region.setCurrentText("ATL")
    card.fcst_model.setCurrentText("GFS")
    assert "--blend" not in card._fcst_region_args("ATL", 24)
    card.fcst_model.setCurrentText("FrostByte Blend")
    args = card._fcst_region_args("ATL", 24)
    assert "--blend" in args
    assert "--model" not in args, "the adapters take no model"
    assert card._fcst_blend_reach("ATL") == 180
    assert card._fcst_blend_reach("EU") == 120
    # ...and the two keys differ, which is the whole point of the flag
    card.fcst_rng.set_handles(0, 24)
    card.fcst_anim.setChecked(True)
    blended = card._fcst_anim_spec()[0]["key"]
    card.fcst_model.setCurrentText("GFS")
    plain = card._fcst_anim_spec()[0]["key"]
    assert blended != plain and "--blend" in blended.split()



def test_a_global_model_outside_conus_is_forecast_maps_on_the_regions_box(card):
    """Evan, 2026-09-21, on an East Pacific jet chart with the ECMWF button
    dark: "shouldnt the ECMWF cover this part of earth too". The GFS and the
    Blend stay on the region's adapter; any other global model is
    forecast_maps with --model and the region's WORLD_SECTORS key, and every
    key the launcher can send is one the engine takes."""
    import forecast_maps as fm
    card.fcst_region.setCurrentText("ATL")
    assert "ECMWF" in card._fcst_models_for("ATL")
    assert "CFS" in card._fcst_models_for("ATL")
    assert "NAM" not in card._fcst_models_for("ATL")
    card.fcst_model.setCurrentText("ECMWF")
    script, _cmd = card._fcst_script_cmd("ATL")
    assert os.path.basename(script) == "forecast_maps.py"
    args = card._fcst_region_args("ATL", 24)
    assert args[:4] == ["--model", "ecmwf", "--sector", "atl"], args
    card.fcst_model.setCurrentText("GFS")
    assert card._fcst_world_sector("ATL") is None
    assert "--model" not in card._fcst_region_args("ATL", 24)
    sent = set(G.WORLD_FCST_SECTORS.values()) | set(G.WORLD_FCST_AU.values())
    assert sent <= set(fm.WORLD_SECTORS), sent - set(fm.WORLD_SECTORS)
    engine_ok = {k for k in fm._US_OCONUS_MODELS}
    assert {card._FCST_MODEL_ARG[m] for m in G.WORLD_FCST_MODELS
            if m != card._FCST_BLEND_LABEL} <= engine_ok

def test_the_blends_off_thredds_list_is_the_engines():
    import forecast_maps as fm
    engine = {c for c in fm.COMMANDS if fm._hrrr_off_thredds(c)}
    assert engine <= W._HRRR_OFF_THREDDS, engine - W._HRRR_OFF_THREDDS
    assert all(fm._hrrr_off_thredds(c) for c in W._HRRR_OFF_THREDDS)


def test_the_conus_blend_steps_hourly_but_not_where_its_gfs_cannot(card):
    """Evan, 2026-09-28: "i thought the RRFS would give it one step instead
    of three steps until 60 hours out". The page asked the Blend for every
    hour and the engine drew every third, so two squares in three stayed
    dark. The engine reads the GFS's hours between UCAR's steps off NOMADS
    now (forecast_maps.GFS_HOURLY), except on the products whose GFS road is
    UCAR's alone -- and those fans step every third hour, so they do not ask
    for hours the engine can only decline."""
    import forecast_maps as fm
    assert G.BLEND_3H == fm._GFS_HOURLY_NO
    card.fcst_region.setCurrentText("CONUS")
    card.fcst_model.setCurrentText("FrostByte Blend")
    card.fcst_map_type.setCurrentText("Surface Forecast (MSLP)")
    card.fcst_step.setCurrentText("1")
    card.fcst_anim.setChecked(True)
    card.fcst_rng.set_handles(0, 6)
    spec = card._fcst_anim_spec()[0]
    assert "--blend" in spec["command"]
    assert spec["hours"] == list(range(0, 7))
    card.fcst_map_type.addItem("24-h Snowfall (10:1)")
    card.fcst_map_type.setCurrentText("24-h Snowfall (10:1)")
    card.fcst_rng.set_handles(0, 36)
    spec = card._fcst_anim_spec()[0]
    assert "--blend" in spec["command"]
    assert spec["hours"] == list(range(24, 37, 3))
    # ...and the HRRR, which posts that product hourly, still steps hourly
    card.fcst_model.setCurrentText("HRRR")
    card.fcst_rng.set_handles(24, 30)
    assert card._fcst_anim_spec()[0]["hours"] == list(range(24, 31))


# ---------------------------------------------------------------------------
# d24edf2c — a still at F-hr 0 is F000
# ---------------------------------------------------------------------------
def test_a_still_at_hour_zero_is_hour_zero(card):
    """Typing 0 (or pressing Generate this hour on the model page's F000
    square, which types it) drew F024: 0 read back as an empty box, and an
    empty box means the default. The hint beside the box said the run's own
    time; the chart was valid a day later."""
    card.fcst_still.setChecked(True)
    card.fcst_fhr.setText("0")
    card.on_run_fcst()
    argv = card.spawned[-1][0]
    assert argv[argv.index("--fhr") + 1] == "0", "F-hr 0 did not draw F000"
    # an empty box is still the default
    card.fcst_fhr.setText("")
    card.on_run_fcst()
    argv = card.spawned[-1][0]
    assert argv[argv.index("--fhr") + 1] == "24"
    # a list that starts at 0 was always fine, and stays so
    card.fcst_fhr.setText("0,24")
    card.on_run_fcst()
    argv = card.spawned[-1][0]
    assert argv[argv.index("--fhr") + 1] == "0,24"
    assert not card.errors


# ---------------------------------------------------------------------------
# 4f27cc51 — the warm fan answers only a Generate in the look it was drawn in
# ---------------------------------------------------------------------------
def _whole_fan(card, tmp_path):
    spec, _why = card._fcst_anim_spec()
    d = _frames(tmp_path, "anim_fcst_gfs_vort500_whole", len(spec["hours"]))
    assert card._fan_register(spec["key"], str(d), 8, command=spec["command"],
                              hours=spec["hours"], asked=spec["hours"],
                              run="2026091700") == "filed"
    return spec


def test_a_broadcast_generate_renders_instead_of_serving_minimal_frames(
        card, tmp_path):
    """The rota's frames are always the minimal look, and the recipe key is
    argv, which carries no look. With Saved look on Broadcast (the default),
    Browse hours was answered with plate-less, watermark-less frames."""
    _whole_fan(card, tmp_path)
    card.fcst_anim.setChecked(True)
    card._saved_look_pref = "tv"
    card.on_run_fcst()
    assert not card.served, "a Broadcast Generate got the rota's minimal frames"
    assert card.spawned and card.spawned[-1][1], "it did not render the loop"

    card.spawned.clear()
    card._saved_look_pref = "minimal"
    card.on_run_fcst()
    assert card.served and not card.spawned, \
        "a Minimal Generate paid for a render the rota had already made"


def test_a_served_fan_comes_with_its_mp4(card, tmp_path):
    """Generate the loop + MP4 answered by a pre-built fan used to hand back
    the frames and a box saying there was no MP4 (Evan, 2026-09-21). The
    frames are on disk, so the MP4 is encoded from them."""
    if not G._find_ffmpeg():
        pytest.skip("no ffmpeg on this machine")
    spec = _whole_fan(card, tmp_path)
    card.fcst_anim.setChecked(True)
    card._saved_look_pref = "minimal"
    card.on_run_fcst()
    assert card.served and not card.spawned
    args, _kw = card.served[-1]
    mp4, note = args[3], args[4]
    assert mp4 and os.path.getsize(mp4) > 0 and not note, \
        f"the served loop came back without its MP4: {note!r}"
    assert args[1] == len(spec["hours"])
    assert "MP4 encoded" in card.flashes[-1]


def test_the_loop_maker_picks_its_own_look(card, tmp_path):
    """The loop-maker's Look buttons: Minimal serves the warm fan (with its
    MP4) even with Saved look on Broadcast, Broadcast renders, Both does
    one of each — and the Saved look is left where it was."""
    if not G._find_ffmpeg():
        pytest.skip("no ffmpeg on this machine")
    spec = _whole_fan(card, tmp_path)
    lo, hi = spec["hours"][0], spec["hours"][-1]
    card._saved_look_pref = "tv"
    card.run_fan_loop(lo=lo, hi=hi, fps=4, look="minimal")
    assert card.served and not card.spawned, "Minimal did not serve the fan"
    assert card.served[-1][0][3], "the minimal loop came without its MP4"
    assert card.saved_look() == "tv", "the loop moved the Saved look"

    card.served.clear()
    card.run_fan_loop(lo=lo, hi=hi, fps=4, look="both")
    assert len(card.served) == 1 and len(card.spawned) == 1, \
        "Both did not make one loop of each look"
    assert card.spawned[-1][1], "the broadcast half was not a loop"
    assert card.saved_look() == "tv"

    card.served.clear()
    card.spawned.clear()
    card._saved_look_pref = "minimal"
    card.run_fan_loop(lo=lo, hi=hi, fps=4, look="tv")
    assert card.spawned and not card.served, "Broadcast served minimal frames"
    assert card.saved_look() == "minimal"


def test_no_hand_run_loop_is_filed_for_the_page(card, tmp_path, monkeypatch):
    """A person's own Browse hours run used to be filed under the rota's
    recipe key when it was Minimal, because that was then the same picture the
    rota made. The page's fans are the PANE look now (fb_pane: 0.7 of the
    plate's inches, drawn to be read in a 630 px pane), and a person's loop
    is the 3600 px product in either Saved look ("i want to keep the big size
    for the rendered or saved product", Evan, 2026-09-19). Filed under the
    fan's key it would reach the page as twelve frames of eight-pixel type
    among the readable ones, so no loop a person runs is filed there."""
    import sys
    for n in ("_attach_runner",):
        monkeypatch.setattr(Card, n, W.__dict__[n], raising=False)
    card._job_title = lambda cmd: "loop"
    card._route_preview_batch = card._preview_reset = lambda *a, **k: None
    card._on_text_result = card._job_error = lambda *a, **k: None
    card._open_interactive = lambda *a, **k: None
    monkeypatch.setattr(G.ScriptRunner, "start", lambda self: self._execute())
    frames = tmp_path / "anim_hand"
    frames.mkdir()
    for i in range(2):
        (frames / f"frame_{i:03d}.png").write_bytes(b"\x89PNG")
    eng = tmp_path / "forecast_maps.py"          # a governed engine's name
    eng.write_text(
        "print('ANIM_RUN 2026091700', flush=True)\n"
        f"print('ANIM_FRAMES_DIR {frames}')\n"
        "print('ANIM_FRAME_COUNT 2')\n"
        "print('ANIM_FPS 8')\n"
        "print('ANIM_MP4 NONE', flush=True)\n", encoding="utf-8")

    class _JobCard:
        runner = None

        def append_log(self, *_a):
            pass
        clear_log = set_status = set_progress = mark_done = append_log

        def add_interactive(self, *_a):
            pass

    cmd = [sys.executable, str(eng), "vort500", "--fhr", "0-6/6", "--animate"]
    for look, filed in (("tv", False), ("minimal", False)):
        card._saved_look_pref = look
        card.served.clear()
        card._attach_runner(_JobCard(), cmd, None, True)
        assert card.served, "the loop never came back"
        args, _kw = card.served[-1]
        assert bool(args[8]) is filed, \
            f"a {look} loop was {'not ' if filed else ''}filed under the recipe"


# ---------------------------------------------------------------------------
# d3bd2d85 — the fan rota takes its turn at the lane budget
# ---------------------------------------------------------------------------
def test_the_fan_rota_asks_for_its_turn_only_with_a_piece_to_build(card,
                                                                  tmp_path,
                                                                  monkeypatch):
    """Rotas take turns for a free slot (fb_limits.may_start_lane(who=)), so
    a tick that asks and then builds nothing wastes a turn another rota was
    waiting for; and a person's click is not asked of the budget at all --
    answered on the count alone, it was refused on a full machine with no
    tick coming that would ask again as a click (0.5.0, the empty page)."""
    asked, built = [], []
    monkeypatch.setattr(G, "_may_start_lane",
                        lambda *a, **k: asked.append(k.get("who")) or True)
    card._fan_build = lambda spec: built.append(spec)
    spec, _why = card._fcst_anim_spec()
    card._fan_seen = (spec["key"], 1.0)   # found by the rota, long settled
    W._fan_tick(card)
    assert asked == ["fan"] and len(built) == 1
    W._fan_tick(card, asked=True)
    assert asked == ["fan"] and len(built) == 2, \
        "a click was put to the budget: a full machine refuses it for good"
    asked.clear()
    built.clear()
    _whole_fan(card, tmp_path)
    W._fan_tick(card)
    assert not built and not asked, "a tick with nothing to build took a turn"


# ---------------------------------------------------------------------------
# one press of ↻ Build is the whole fan
# ---------------------------------------------------------------------------
def test_one_build_press_carries_every_piece_past_the_budget_and_the_switch(
        card, tmp_path, monkeypatch):
    """↻ Build pledges the fan (fb_codmodels._build_fan -> _fan_pledged). The
    piece AFTER the pressed one is started by _fan_done's plain tick, and as
    a background tick it was refused by a full lane budget (or by Auto-update
    being off): a 129-hour GFS fan took a press per twelve hours."""
    built = []
    monkeypatch.setattr(G, "_may_start_lane", lambda *a, **k: False)   # full
    card._fan_build = lambda spec: built.append(spec)
    card.fan_prebuild_enabled = False
    spec, _why = card._fcst_anim_spec()
    W._fan_tick(card)
    assert not built, "off and unpressed, yet it built"
    card._fan_pledged = {spec["key"]}
    W._fan_tick(card)                  # the follow-on tick: asked=False
    assert len(built) == 1, "a pledged fan's next piece waited on the budget"
    built.clear()
    _whole_fan(card, tmp_path)
    W._fan_tick(card)
    assert not built and not card._fan_pledged, \
        "a whole fan kept its pledge"


def test_a_pick_carries_every_piece_past_the_budget_too(card, tmp_path,
                                                        monkeypatch):
    """The installed 0.5.1, 2026-09-19, read off its own lane: piece 1 of a
    PICKED fan landed at 01:43:45 and nothing followed until Evan pressed
    ↻ Build 24 s later ("i still have to click the build button more than
    once"); the piece after that, pledged by the press, started within two
    seconds. A pick started its first piece as a click and left the rest to
    the budget, which a busy machine refuses. _fan_aim's mark -- (key, 0.0)
    -- now carries the fan as a pledge does, for as long as it stays the
    product on screen and Pre-build is on."""
    built = []
    monkeypatch.setattr(G, "_may_start_lane", lambda *a, **k: False)   # full
    card._fan_build = lambda spec: built.append(spec)
    spec, _why = card._fcst_anim_spec()
    card._fan_seen = (spec["key"], 0.0)          # _fan_aim: a person's pick
    W._fan_tick(card)                  # _fan_done's follow-on: asked=False
    assert len(built) == 1, "a picked fan's next piece waited on the budget"
    assert G._fan_is_aimed(card, spec["key"])
    # found by the rota itself: the budget still has its say
    built.clear()
    card._fan_seen = (spec["key"], 1.0)
    W._fan_tick(card)
    assert not built and not G._fan_is_aimed(card, spec["key"])
    # Pre-build off: a pick builds nothing; only a press pledges past it
    card._fan_seen = (spec["key"], 0.0)
    card.fan_prebuild_enabled = False
    W._fan_tick(card)
    assert not built and not G._fan_is_aimed(card, spec["key"])
    card._fan_pledged = {spec["key"]}
    assert G._fan_is_aimed(card, spec["key"])


# ---------------------------------------------------------------------------
# 2026-09-19 — "the products in the forecast tab ... load VERY slow"
# ---------------------------------------------------------------------------
def test_the_hint_is_the_window_the_next_piece_asks_for(card, tmp_path):
    """FB_FAN_NEXT is a PROMISE: the engine spends frame 0's idle minute
    pulling that window into the on-disk caches, and a window nobody then
    asks for is a download for nothing. So the hint is read back off the
    rota — land the first piece, ask for the next one, and the --fhr it
    carries is the one the piece before it named. The two are worked out by
    different slices (missing[:chunk] and missing[chunk:...]), which is
    exactly the pair that drifts when the piece length changes."""
    card.fcst_rng.set_handles(0, 144)              # 25 hours at the 6 h step
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    piece = card._fan_next_piece(spec)
    assert piece["next_fhr"], "no hint to check"
    d = _frames(tmp_path, "anim_hint", len(piece["hours"]))
    card._fan_register(piece["key"], str(d), 8, command=piece["command"],
                       hours=piece["hours"], asked=piece["hours"])
    after = card._fan_next_piece(spec)
    assert after is not None, "the rota thought a part-built fan was whole"
    cmd = after["command"]
    assert cmd[cmd.index("--fhr") + 1] == piece["next_fhr"], \
        f"the engine prefetched {piece['next_fhr']} and was then asked for " \
        f"{cmd[cmd.index('--fhr') + 1]}"
    assert len(after["hours"]) == len(spec["hours"]) - len(piece["hours"])


def test_a_piece_names_the_piece_after_it_and_the_lane_is_told(card,
                                                               monkeypatch):
    """Every piece of a fan opened the same way: frame 0 alone in the engine's
    parent, waiting half a minute on UCAR for its windows, then eleven frames
    through the pool while the PARENT idled. The rota now names the piece
    after this one (the --fhr it will be asked with) and the lane carries it
    as FB_FAN_NEXT, so the engine spends that idle time fetching it into the
    on-disk caches (forecast_maps._start_next_piece_prefetch). Measured: a
    GFS piece that opens on its data is 45 s with first light at 17 s, not
    73 s and 45 s."""
    card.fcst_rng.set_handles(0, 144)              # 25 hours at the 6 h step
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    piece = card._fan_next_piece(spec)
    assert piece["hours"] == list(range(0, 67, 6))
    # ...the rest of the fan: a piece after the first is FAN_CHUNK_LATER
    # hours, and the hint has to name what that run will really ask for
    # (test_the_hint_is_the_window_the_next_piece_asks_for).
    assert piece["next_fhr"] == "72-144/6", piece.get("next_fhr")
    seen = {}
    monkeypatch.setattr(
        G, "_start_lane",
        lambda proc, program, args=None, env=None, **k: seen.update(
            env=dict(env or {})))
    card._fan_build(piece)
    card._fan_proc = None
    assert seen["env"].get("FB_FAN_NEXT") == "72-144/6"
    # The hint is not part of the recipe: the key still names the PRODUCT.
    assert "72-144" not in piece["key"] and "FB_FAN_NEXT" not in " ".join(
        piece["command"])
    # The last piece has nothing after it, and says nothing.
    card.fcst_rng.set_handles(0, 24)
    spec, _why = card._fcst_anim_spec()
    last = card._fan_next_piece(spec)
    assert "next_fhr" not in last
    seen.clear()
    card._fan_build(last)
    card._fan_proc = None
    assert "FB_FAN_NEXT" not in seen["env"]


def test_a_lost_hour_is_asked_for_again_and_a_declined_one_is_not(card,
                                                                  tmp_path):
    """A throttled ECMWF fan, 2026-09-19: ten hours the model posts (F003,
    F009, F012, ...) failed to render and were filed as hours "this model
    does not post" -- dark squares under that caption for six hours. Any hour
    asked for and not returned was read that way. The engine now says which
    hours it set out to render (ANIM_HOURS), so an hour it DECLINED (off the
    model's ladder) is skipped at once, as before, and an hour it TRIED and
    lost is asked for again -- once; a second loss is skipped, or an hour
    that can never render would stall the fan on one piece for ever."""
    card.fcst_step.setCurrentText("3")
    card.fcst_rng.set_handles(0, 12)               # asked: 0 3 6 9 12
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert spec["hours"] == [0, 3, 6, 9, 12]
    d = _frames(tmp_path, "anim_fcst_gfs_vort500_a", 3)
    landed = {0: str(d / "frame_000.png"), 6: str(d / "frame_002.png"),
              12: str(d / "frame_004.png")}
    for h, p in landed.items():                    # frame_<index>.png
        if not os.path.exists(p):
            os.replace(str(d / "frame_001.png"), p)
    proc = _lane_ending(card, spec, [f"ANIM_FRAMES_DIR {d}"], landed)
    card._fan_tried = [0, 6, 9, 12]                # F003 declined, F009 tried
    card._fan_done(spec, 0, proc)
    warm = card._fan_lookup(spec["key"])
    assert sorted(warm["hours"]) == [0, 6, 12]
    assert warm["skip"] == {3}, \
        "a declined hour is skipped; a lost one must be asked for again"
    nxt = card._fan_next_piece(spec)
    assert nxt is not None and nxt["hours"][0] == 9, \
        "the hour the render lost was never asked for again"
    # ...and lost a second time, it joins the skips: the fan is whole.
    proc = _lane_ending(card, spec, [f"ANIM_FRAMES_DIR {d}"], landed)
    card._fan_tried = [9, 12]
    card._fan_done(spec, 0, proc)
    assert card._fan_lookup(spec["key"])["skip"] == {3, 9}
    assert card._fan_next_piece(spec) is None
    # An engine that does not say what it tried is judged the old way.
    card.fcst_map_type.setCurrentText("Surface Forecast (MSLP)")
    spec2, _why = card._fcst_anim_spec()
    assert spec2["key"] != spec["key"]
    proc = _lane_ending(card, spec2, [f"ANIM_FRAMES_DIR {d}"], landed)
    card._fan_done(spec2, 0, proc)                 # no ANIM_HOURS heard
    assert card._fan_lookup(spec2["key"])["skip"] == {3, 9}


def test_the_lane_hears_the_hours_the_engine_tried(card):
    class _P:
        def __init__(self, text):
            self._t = text.encode()

        def readAllStandardOutput(self):
            return self._t
    spec, _why = card._fcst_anim_spec()
    card._fan_spec, card._fan_out, card._fan_hours = spec, [], []
    card._fan_live, card._fan_run, card._fan_tried = {}, "", None
    card._fan_read(_P("ANIM_RUN 2026091900\nANIM_HOURS 144,150,156\n"))
    assert card._fan_run == "2026091900"
    assert card._fan_tried == [144, 150, 156]


# ---------------------------------------------------------------------------
# 2026-09-19 — "its hard to read the town names" / "keep the big size for the
# rendered or saved product": the page's frames are the pane look (fb_pane)
# ---------------------------------------------------------------------------
def test_the_fan_lane_asks_for_the_pane_look_and_files_it_apart(card,
                                                               monkeypatch):
    """A product is an 18-inch poster; fit by height into a 630 px pane its
    map came out 842 px wide and its town names under 8 px. The fan lane asks
    for frames drawn FOR the pane, and they are filed in an index of their
    own: a 3600 px frame under the same recipe key is a different picture,
    and the older "_fans.json" must not go on answering for it (for good, on
    a fan pinned to a run)."""
    seen = {}
    monkeypatch.setattr(
        G, "_start_lane",
        lambda proc, program, args=None, env=None, **k: seen.update(
            env=dict(env or {})))
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    card._fan_build(spec)
    card._fan_proc = None
    assert seen["env"].get("FB_PANE") == "1"
    assert seen["env"].get("FB_LITE") == "1"
    assert os.path.basename(card._fan_index_path()) == "_fans.pane.json"
    import fb_ana_rota
    assert fb_ana_rota.INDEX_NAME == "_analysis.pane.json"
    # ...and no key changed to do it
    assert "pane" not in spec["key"]


def test_the_analysis_lane_asks_for_the_pane_look_too():
    import inspect
    src = inspect.getsource(W._ana_build)
    assert '"FB_PANE": "1"' in src and '"FB_LITE": "1"' in src


def test_a_generate_is_never_answered_with_a_fan_drawn_for_the_pane(card,
                                                                    tmp_path):
    """The warm fan used to BE the product in the Minimal look, so a whole one
    answered a Generate without a render. A pane fan is about 2000 px across
    with its type enlarged: handed back as "your animation" it is not what a
    Generate makes ("i want to keep the big size for the rendered ...
    product"). A frame says which it is in its sidecar; one that does not say
    is the product it always was, and is still served."""
    card.fcst_anim.setChecked(True)
    card.fcst_rng.set_handles(0, 12)
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    d = _frames(tmp_path, "anim_fcst_gfs_vort500_pane", len(spec["hours"]))
    assert card._fan_register(spec["key"], str(d), 8, command=spec["command"],
                              hours=spec["hours"], run="2026091700") == "filed"
    card.on_run_fcst()
    assert card.served and not card.spawned, "a fan of PRODUCTS is still served"
    # the same fan, drawn for the pane
    for i in range(len(spec["hours"])):
        (d / f"frame_{i:03d}.png.geo.json").write_text(json.dumps(
            {"axes_px": [1, 2, 3, 4], "extent": [0, 1, 2, 3], "look": "pane"}))
    card.served.clear()
    card.on_run_fcst()
    assert card.spawned and not card.served, \
        "a Generate was answered with pictures drawn for a 630 px pane"


def test_the_still_of_a_fan_is_the_fans_own_command_for_one_hour():
    spec = {"command": ["py", "/x/forecast_maps.py", "thickness", "--model",
                        "gfs", "--sector", "cplains", "--fhr", "36-69/3",
                        "--boxology", "--no-roads", "--animate", "--fps", "2"]}
    cmd = W._still_of_fan(spec, 48, "2026091900")
    assert cmd == ["py", "/x/forecast_maps.py", "thickness", "--model", "gfs",
                   "--sector", "cplains", "--fhr", "48", "--boxology",
                   "--no-roads", "--run", "2026091900"]
    # a recipe that is already pinned keeps ITS run
    pinned = {"command": spec["command"][:5] + ["--run", "2026091812"]
              + spec["command"][5:]}
    cmd = W._still_of_fan(pinned, 48, "2026091900")
    assert cmd.count("--run") == 1 and "2026091812" in cmd
    # only forecast_maps takes --run; a run nobody named is not invented
    atl = {"command": ["py", "/x/atl_weather_maps.py", "mslp", "--fhr",
                       "0-36/6", "--animate"]}
    assert "--run" not in W._still_of_fan(atl, 12, "2026091900")
    assert "--run" not in W._still_of_fan(spec, 48, "")
    assert W._still_of_fan({}, 48) is None


def test_the_save_lane_reads_a_regional_surface_charts_saved_line(
        card, tmp_path, monkeypatch):
    """Every regional surface analysis logs "... surface analysis saved:
    <path>" in lower case, behind the logger's own prefix. The lane read only
    "Saved:", so a Save of the US Overview surface chart rendered the chart
    into the tree and then told the page nothing had been saved (Evan,
    2026-09-27)."""
    for n in ("_save_full", "_save_read", "_save_done"):
        monkeypatch.setattr(Card, n, W.__dict__[n], raising=False)
    monkeypatch.setattr(G, "_start_lane", lambda *a, **k: None)
    card._saved_look_pref = "minimal"
    got = []
    cmd = ["py", "/x/us_weather_maps.py", "mslp", "--sector", "us"]
    assert card._save_full(cmd, lambda p, why: got.append((p, why))) is True
    out = tmp_path / "us_us_mslp_temp_20260927_1150.png"
    out.write_bytes(b"\x89PNG")
    card._save_out = [
        "2026-09-27 07:50:19,113 INFO ✅ United States Overview surface "
        f"analysis saved: {out}",
        "• Pressure centers from the field: 8 H, 11 L (each inside a closed "
        "isobar)"]
    card._save_done(card._save_proc, 0, lambda p, why: got.append((p, why)))
    assert got == [(str(out), "")] and card._save_proc is None


def test_the_save_lane_renders_the_product_into_the_output_tree(card, tmp_path,
                                                                monkeypatch):
    """No FB_PANE and no scratch: this is the one run on the page that is FOR
    the tree. The engine's own "Saved:" line names what it wrote; a render
    that names nothing is a failure the page is told about, in words."""
    import fb_paths
    for n in ("_save_full", "_save_read", "_save_done"):
        monkeypatch.setattr(Card, n, W.__dict__[n], raising=False)
    seen = {}
    monkeypatch.setattr(
        G, "_start_lane",
        lambda proc, program, args=None, env=None, **k: seen.update(
            program=program, args=list(args or []), env=dict(env or {})))
    card._saved_look_pref = "minimal"
    got = []
    cmd = ["py", "/x/forecast_maps.py", "mslp", "--model", "gfs", "--fhr", "12"]
    assert card._save_full(cmd, lambda p, why: got.append((p, why))) is True
    assert seen["args"] == cmd[1:]
    assert "FB_PANE" not in seen["env"], "the saved chart would be the pane look"
    assert seen["env"]["FROSTBYTE_OUTPUT"] == fb_paths.OUTPUT_DIR
    # The look IS a property of the render (2026-09-20): Save makes the one
    # the dropdown asks for and nothing else. For a day a run wrote both and
    # the dropdown chose which was opened, which is how a Save on Minimal came
    # back as a broadcast plate whenever the twin was not there yet.
    assert seen["env"].get("FB_LITE") == "1", \
        "Save on Minimal rendered the broadcast plate"
    # one at a time
    assert card._save_full(cmd, lambda *a: got.append(a)) is False
    out = tmp_path / "fcst_gfs_mslp_f012.png"
    out.write_bytes(b"\x89PNG")
    proc = card._save_proc
    card._save_out = ["fetching...", f"✅ Saved: {out}", "done"]
    card._save_done(proc, 0, lambda p, why: got.append((p, why)))
    assert got == [(str(out), "")] and card._save_proc is None
    # a render that wrote nothing
    assert card._save_full(cmd, lambda *a: None) is True
    proc = card._save_proc
    card._save_out = ["Traceback ..."]
    card._save_done(proc, 1, lambda p, why: got.append((p, why)))
    assert got[-1][0] is None and "exited 1" in got[-1][1]
    # ...and the other look asks nothing of the child either.
    card._saved_look_pref = "tv"
    assert card._save_full(cmd, lambda *a: None) is True
    assert "FB_LITE" not in seen["env"] and "FB_PANE" not in seen["env"]
    card._save_proc = None
    # ...and the lane is one the app tears down when it closes
    import inspect
    assert '"_save_proc"' in inspect.getsource(W.closeEvent)


def test_the_blends_rrfs_rung_is_only_what_the_engine_will_draw_on_it(card):
    """The blend picking a rung the engine refuses is not a wrong-looking
    chart, it is NO chart. So this list is checked against forecast_maps
    itself rather than against a memory of it: whatever the engine skips for
    --model rrfs, the blend must not send there."""
    import forecast_maps as fm
    engine_skips = set(fm._PROFILE_CMDS) | {"sbcape", "mlcape", "mucape",
                                            "shear1", "shear3", "simwv",
                                            "smoke", "smokecol", "simsat"}
    missing = engine_skips - set(card._BLEND_HRRR_ONLY)
    assert not missing, f"the blend would hand the RRFS: {sorted(missing)}"
    # ...and run_ceil's gate is a list of model names; the blend may only
    # send it a model that is on it.
    import inspect
    gate = inspect.getsource(fm.run_ceil)
    assert "'rrfs'" not in gate.split("logging.error")[0], \
        "run_ceil learned the RRFS — take 'ceil' out of _BLEND_HRRR_ONLY"
    assert "ceil" in card._BLEND_HRRR_ONLY and "vis" in card._BLEND_HRRR_ONLY
    # what IS left on the RRFS is the app's own answer for it: upper air,
    # surface, precip, reflectivity, gusts
    for sub in ("vort500", "mslp", "ptotal", "p6", "gust", "thickness"):
        assert sub not in card._BLEND_HRRR_ONLY, sub
        assert card._fcst_blend_argv(48, sub) == ("gfs", True), sub
    # ...except where the base has no honest field to lay the tier over. The
    # GFS parameterizes its convection, so the engine refuses reflectivity on
    # it outright and the blend draws that product as the RRFS alone.
    import forecast_maps as fm2
    assert card._BLEND_TIER_ALONE == fm2._BLEND_TIER_ALONE, \
        "the two sides disagree about which products are the tier alone"
    assert card._fcst_blend_argv(48, "refc") == ("rrfs", False)
    assert "_need_cam(" in inspect.getsource(fm2.run_refc)


# ---------------------------------------------------------------------------
# Generate the loop + MP4, for the frames the reader picked
# ---------------------------------------------------------------------------
def test_a_picked_loop_is_its_own_recipe_and_moves_nothing(card, tmp_path):
    """The Charts page's loop maker hands over four numbers — first frame,
    last frame, cadence, frame rate. They make ONE recipe; the card's window,
    step and FPS box are where they were, so the fan the page is browsing and
    the rota filling it are untouched by an MP4 of part of it."""
    card.fcst_rng.set_handles(0, 48)
    card.fcst_anim.setChecked(True)
    card.run_fan_loop(lo=12, hi=36, step=12, fps=3)
    cmd, anim = card.spawned[-1]
    assert anim, "a loop was not asked for as a loop"
    assert cmd[cmd.index("--fhr") + 1] == "12-36/12"
    assert cmd[cmd.index("--fps") + 1] == "3"
    assert list(card.fcst_rng.get()) == [0, 48], "the fan's window moved"
    assert card.fcst_step.currentText() == "6" and card.fcst_fps.text() == "8", \
        "the card's own step and frame rate were rewritten by one loop"


def test_the_whole_fan_picked_frame_by_frame_is_still_the_warm_fan(card, tmp_path):
    """A window is a RANGE and a fan is the frames inside it: 0-24/6 and the
    maker's own "F000 to F024, every 6 h" are the same five frames. Asked for
    by its frames, the whole fan has to stay the recipe the rota filed, or a
    loop of everything would render a fan that is already on disk."""
    spec = _whole_fan(card, tmp_path)
    card.fcst_anim.setChecked(True)
    card.run_fan_loop(lo=spec["hours"][0], hi=spec["hours"][-1], step=6, fps=8)
    assert card.served and not card.spawned, \
        "the loop maker could not find the fan the rota had already built"

    # ...and a different frame rate over the same frames is the same fan,
    # played at the rate that was asked for.
    card.served.clear()
    card.run_fan_loop(lo=spec["hours"][0], hi=spec["hours"][-1], step=6, fps=4)
    args, _kw = card.served[-1]
    assert not card.spawned, "changing the frame rate threw away a warm fan"
    assert str(args[2]) == "4", "the served loop plays at the rota's rate, not the reader's"


def test_a_rendered_loop_is_the_cycle_the_page_is_showing(card, tmp_path):
    """2026-09-24: "im viewing 00z GFS here and went to make an mp4... and it
    gave me an mp4 of the 06Z GFS instead". The page's frames are the pane
    look, so a loop off them is RENDERED -- and the card's recipe says Latest,
    which had moved on. The render is pinned to the cycle the fan on the page
    came out of; with nothing filed there is no cycle to pin, and it stays
    Latest."""
    card.fcst_anim.setChecked(True)
    card.run_fan_loop(lo=12, hi=36, step=6, fps=8)
    cmd, _anim = card.spawned[-1]
    assert "--run" not in cmd, "a loop with no fan behind it was pinned"

    spec = _whole_fan(card, tmp_path)                   # filed off 2026091700
    assert "--run" not in spec["command"], "the card's recipe is not Latest"
    card._saved_look_pref = "tv"                        # so it has to render
    for lo, hi in ((12, 36), (spec["hours"][0], spec["hours"][-1])):
        card.spawned.clear()
        card.run_fan_loop(lo=lo, hi=hi, step=6, fps=8)
        cmd, anim = card.spawned[-1]
        assert anim and cmd[cmd.index("--run") + 1] == "2026091700", \
            f"the F{lo:03d}-F{hi:03d} loop was not the cycle on the page"
    assert "--run" not in card._fcst_anim_spec()[0]["command"], \
        "pinning one loop pinned the card's recipe"


def test_a_backwards_or_out_of_range_pick_is_made_sense_of(card, tmp_path):
    card.fcst_rng.set_handles(0, 48)
    card.fcst_anim.setChecked(True)
    card.run_fan_loop(lo=36, hi=12, step=6, fps=8)          # handed over backwards
    cmd, _anim = card.spawned[-1]
    assert cmd[cmd.index("--fhr") + 1] == "12-36/6"
    card.run_fan_loop(fps=6)                                # frames left to the fan
    cmd, _anim = card.spawned[-1]
    assert cmd[cmd.index("--fhr") + 1] == "0-48/6"
    assert cmd[cmd.index("--fps") + 1] == "6"

    # A RATE IS A WHOLE NUMBER OF FRAMES A SECOND, 1 to 10 (LOOP_FPS_MAX).
    # The box on the page will not send anything else; the clamp here is so
    # that nothing else can arrive by another road either.
    for asked, made in ((99, "10"), (0, "1"), (-3, "1"), (2.6, "2")):
        card.run_fan_loop(fps=asked)
        cmd, _anim = card.spawned[-1]
        assert cmd[cmd.index("--fps") + 1] == made, f"{asked} fps became {cmd[-1]}"


# ---------------------------------------------------------------------------
# 2026-09-20 — "this product wont build. its not saying whats wrong either or
# even letting me know it wont build, the build button just resets": the
# Ensemble group asked for on a model that has no ensemble in it
# ---------------------------------------------------------------------------
def _ens_card(card, product, model):
    """Put the card on one Ensemble-group product and one model."""
    if card.fcst_map_type.findText(product) < 0:
        card.fcst_map_type.addItem(product)
    if card.fcst_model.findText(model) < 0:
        card.fcst_model.addItem(model)
    card.fcst_map_type.setCurrentText(product)
    card.fcst_model.setCurrentText(model)


def test_an_ensemble_chart_on_a_single_run_is_refused_in_words(card):
    """500 mb Height Mean & Spread with GFS in the model row rendered
    NOTHING: forecast_maps says "a mean-and-spread chart needs an ensemble"
    and returns, so the piece exited 0, filed no frames, and the page went
    back to "No hour of this fan is built yet" with ↻ Build ready to do it
    again. The pair is refused before a lane is spent on it, and the refusal
    names the models that CAN draw it — it is what fb_codmodels prints in the
    empty pane (state["why"]) and what ↻ Build says back."""
    for product, sub in (("500 mb Height Mean & Spread", "spread500"),
                         ("MSLP Mean & Spread", "spreadmslp"),
                         ("850 mb Temp Mean & Spread", "spreadt850")):
        assert W._FCST_CMD[product] == sub
        for model in ("GFS", "ECMWF", "FrostByte Blend", "HRRR",
                      "RRFS Ensemble"):
            _ens_card(card, product, model)
            spec, why = card._fcst_anim_spec()
            assert spec is None, f"{product} on {model} should not be a recipe"
            assert "GEFS Ensemble" in why and product in why, why
        # ...and the three that post a spread beside their mean do build it.
        for model in ("GEFS Ensemble", "GEPS Ensemble", "AIGEFS"):
            _ens_card(card, product, model)
            spec, why = card._fcst_anim_spec()
            assert spec is not None, f"{product} on {model}: {why}"
            assert sub in spec["command"]


def test_a_paintball_needs_the_members_of_a_storm_scale_ensemble(card):
    """Updraft Helicity Paintball on anything but the RRFS Ensemble was the
    same silence (Evan, 2026-09-20). Each member's footprint in its own ink
    is not a chart one run can be asked for."""
    for product, sub in (("Reflectivity Paintball (40 dBZ)", "ensrefc"),
                         ("Updraft Helicity Paintball", "ensuh"),
                         ("QPF Mean & Wettest Member", "ensqpf"),
                         ("Max Gust (Any Member)", "ensgust")):
        assert W._FCST_CMD[product] == sub
        for model in ("GFS", "HRRR", "FrostByte Blend", "GEFS Ensemble"):
            _ens_card(card, product, model)
            spec, why = card._fcst_anim_spec()
            assert spec is None, f"{product} on {model} should not be a recipe"
            assert "RRFS Ensemble" in why and product in why, why
        _ens_card(card, product, "RRFS Ensemble")
        spec, why = card._fcst_anim_spec()
        assert spec is not None, f"{product} on the RRFS Ensemble: {why}"
        assert sub in spec["command"]
        assert "rrfsens" in spec["command"]


def test_the_storm_scale_ensemble_draws_its_four_and_nothing_else(card):
    """--model rrfsens on an ordinary product is the one case the engine
    already exits on (exit 1), which cost a lane and a cooldown per press.
    Refused here too, and the refusal points at the single-run RRFS."""
    _ens_card(card, "500 mb Relative Vorticity", "RRFS Ensemble")
    spec, why = card._fcst_anim_spec()
    assert spec is None
    assert "set the model to RRFS." in why, why


def test_generate_refuses_the_same_pair_the_fan_does(card):
    """The card's own Generate does not go through the recipe when it is
    making a still, so the gate sits above the still/animation fork: one
    frame of an ensemble chart off one run is the same empty answer as a fan
    of them."""
    _ens_card(card, "Updraft Helicity Paintball", "GFS")
    card.fcst_still.setChecked(True)
    card.fcst_anim.setChecked(False)
    card.errors = []
    card.spawned = []
    card.on_run_fcst()
    assert not card.spawned, "a still was started for a model with no members"
    assert card.errors and "RRFS Ensemble" in card.errors[-1], card.errors


# ---------------------------------------------------------------------------
# 2026-09-20 — "2m 24-h Max Temperature failed to build too": a fan that asks
# for hours its product cannot exist at
# ---------------------------------------------------------------------------
def test_a_window_product_starts_at_the_hour_it_first_exists(card):
    """A 24-h max-temperature frame covers the day ending at it, all of it
    inside this run — so F000 is not an early frame of it, it is no frame.
    The fan's hours came straight off the range slider, and the rota builds
    OLDEST FIRST: a 0–384 window asked for F000…F021 as its first piece,
    every hour of which the engine declines. The piece rendered nothing,
    exited 0, filed nothing, and the page went dark with ↻ Build ready to do
    it again. The window now starts at the floor."""
    if card.fcst_map_type.findText("2 m 24-h Max Temperature") < 0:
        card.fcst_map_type.addItem("2 m 24-h Max Temperature")
    card.fcst_map_type.setCurrentText("2 m 24-h Max Temperature")
    card.fcst_step.setCurrentText("6")
    card.fcst_rng.set_handles(0, 48)
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert spec["hours"] == [24, 30, 36, 42, 48]
    assert spec["command"][spec["command"].index("--fhr") + 1] == "24-48/6"

    # ...and a window that ENDS before the floor is not a fan of anything.
    card.fcst_rng.set_handles(0, 12)
    spec, why = card._fcst_anim_spec()
    assert spec is None
    assert "F024" in why and "24 hours ending at each frame" in why, why

    # An ordinary product is untouched: its F000 is a chart.
    card.fcst_map_type.setCurrentText("500 mb Relative Vorticity")
    card.fcst_rng.set_handles(0, 48)
    assert card._fcst_anim_spec()[0]["hours"][0] == 0


def test_the_window_floors_are_the_engines_own(card):
    """One table, mirrored — forecast_maps._WINDOW_FLOOR is where a window
    product's first hour is decided, and a copy that drifts is a fan of hours
    the engine declines (or, worse, a chart refused that would have drawn)."""
    import forecast_maps as F
    assert G.WINDOW_FLOOR == {k: need for k, (need, _menu)
                              in F._WINDOW_FLOOR.items()}


# ---------------------------------------------------------------------------
# 2026-09-27 — "why did it fail to make": an ECMWF AIFS Total Precip fan
# stopped at F066 for good, behind the F000 no run total has
# ---------------------------------------------------------------------------
def test_the_run_totals_are_the_engines_own(card):
    import forecast_maps as F
    assert G.NO_F000 == F._NO_F000
    assert G.NO_F000 <= set(F.COMMANDS)


def test_a_run_total_starts_one_step_in(card):
    """A run total at F000 is nothing accumulated: the engine declines it.
    The fan asked for it anyway, lost it, asked again alone -- and a lone
    hour comes padded with a built neighbour into a one-frame piece, which
    the engine called a failed animation. The fan cooled down and asked for
    F000 again, for ever. It now starts one step in, whatever the step."""
    if card.fcst_map_type.findText("Total Precip Accumulation") < 0:
        card.fcst_map_type.addItem("Total Precip Accumulation")
    card.fcst_map_type.setCurrentText("Total Precip Accumulation")
    card.fcst_step.setCurrentText("6")
    card.fcst_rng.set_handles(0, 24)
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert spec["hours"] == [6, 12, 18, 24]
    assert spec["command"][spec["command"].index("--fhr") + 1] == "6-24/6"
    card.fcst_step.setCurrentText("3")
    assert card._fcst_anim_spec()[0]["hours"][:2] == [3, 6]
    # ...and the rota's own piece, asked from F000 by an index filed before
    # this, is moved in the same way.
    piece, _why = card._fcst_anim_spec(a=0, b=6)
    assert piece["hours"][0] == 3


def test_a_lone_hour_lost_twice_is_filed_though_its_piece_failed(card,
                                                                 tmp_path):
    """The second half of the same stall, for any product and engine. A lost
    hour is asked for once more; alone, it is padded with a built neighbour
    (--animate needs a range). Lost again, the piece has ONE frame and the
    engines call that a failed animation -- and the failure path filed
    nothing, so the second loss that sends an hour to the skips was never
    counted and the next piece was the same one. What a failed piece DID
    place (announced as ANIM_FRAME) is filed now, and the fan moves on."""
    card.fcst_step.setCurrentText("6")
    card.fcst_rng.set_handles(0, 24)               # vorticity: F000 is a chart
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert spec["hours"] == [0, 6, 12, 18, 24]
    d = _frames(tmp_path, "anim_fcst_gfs_vort500_lone", 4)
    landed = {h: str(d / f"frame_{i:03d}.png")
              for i, h in enumerate([6, 12, 18, 24])}
    proc = _lane_ending(card, spec, [f"ANIM_FRAMES_DIR {d}"], landed)
    card._fan_tried = [0, 6, 12, 18, 24]           # F000 tried and lost
    card._fan_done(spec, 0, proc)
    assert card._fan_lookup(spec["key"])["skip"] == set()
    piece = card._fan_next_piece(spec)
    assert piece["hours"] == [0, 6], "the lone hour, padded"
    assert piece["key"] == spec["key"]
    # Lost again: one frame, exit 1, no manifest.
    d2 = _frames(tmp_path, "anim_fcst_gfs_vort500_lone2", 1)
    proc = _lane_ending(card, piece,
                        ["Animation produced fewer than 2 frames; "
                         "nothing to play."],
                        {6: str(d2 / "frame_000.png")})
    card._fan_tried = [0, 6]
    card._fan_done(piece, 1, proc)
    assert card._fan_fail.get(spec["key"]), "still a failure, still cooled"
    assert card._fan_lookup(spec["key"])["skip"] == {0}, \
        "the second loss was not counted"
    assert card._fan_next_piece(spec) is None, \
        "the fan went back for the hour it had lost twice"


# ---------------------------------------------------------------------------
# 2026-09-20 — "i'll keep poking around for failures": every by-design gap
# between a model and a product, said rather than rendered into nothing
# ---------------------------------------------------------------------------
def test_the_model_gaps_are_the_engines_own(card):
    """forecast_maps._unsupported_products() decides what a model has no road
    to, off that model's own traits; MODEL_CANNOT mirrors it so the launcher
    can refuse the pair before it spends a lane on it. A copy that drifted
    would refuse a chart that draws — worse than the silence it replaces — so
    every model's set is checked against the engine's own answer.

    The hour-dependent skips are not in the mirror and are not checked here:
    the sub-hourly fans have their own gate (SUBH_FAN_CMDS), the window
    products have theirs (WINDOW_FLOOR), and the air-quality horizons are a
    property of a FRAME, not of the pair."""
    import forecast_maps as F
    by_hour = (set(F._SUBH) | {"pm25", "ozone", "geosdust", "geosaod"}
               | set(F._WINDOW_FLOOR))
    for label, arg in W._FCST_MODEL_ARG.items():
        F.MODEL, F.FHR = arg, 24
        theirs = {c for c in F._unsupported_products()
                  if c in F.COMMANDS} - by_hour
        assert G.MODEL_CANNOT.get(label, frozenset()) == theirs, label
    # The blend is the one entry with no gap: it already resolves to the HRRR
    # for this whole list and to the RRFS alone for the simulated radar.
    assert not G.MODEL_CANNOT.get(G.WeatherLauncherApp._FCST_BLEND_LABEL)


def test_a_product_its_model_cannot_draw_is_refused_in_words(card):
    """Simulated radar on the GFS, smoke on anything but the HRRR, SBCAPE on
    the ECMWF: all of them rendered nothing and said nothing. Each is now a
    sentence that names what the chart needs and which models have it — and
    every model the sentence offers really can draw it."""
    for product, sub, model in (
            ("Simulated Reflectivity (HRRR/NAM3k)", "refc", "GFS"),
            ("Near-Surface Smoke (HRRR)", "smoke", "NAM 3km"),
            ("SB CAPE (Surface-Based)", "sbcape", "ECMWF"),
            ("Supercell Composite (RM)", "scp", "ICON"),
            # ...and the flight-category pair, whose gaps lived INSIDE the two
            # run functions until 2026-09-20 and so were in neither table: the
            # launcher offered both on every model, a lane was spent, the
            # engine said its sentence and filed nothing.
            ("Cloud Ceiling & Flight Category", "ceil", "ECMWF"),
            ("Surface Visibility & Fog", "vis", "GDPS"),
            # ...and the surface gust, whose model list lived inside
            # run_gust's own body the same way ("the gust chart runs on the
            # FrostByte Blend, the HRRR, the NAM 3 km and the GFS") until
            # 2026-09-20. Seven models on this row post no gust at all.
            ("10 m Wind Gusts", "gust", "AIGFS"),
            # ...and the two charts that stand on that gust, which are NOT
            # the same question: the dust collector falls back to the
            # sustained 10 m wind on the THREDDS road, so the NAM 12 km
            # draws both of these and no gust chart.
            ("Dust / Blowing Dust", "dust", "GEFS Ensemble"),
            ("Haboob Potential", "haboob", "AIGEFS"),
            # ...and the convective share of the rain, whose five separate
            # refusals were scattered down fetch_accum_precip's own dispatch
            # until 2026-09-20 and reached this table for only two of the
            # eight models they applied to.
            ("Convective Precip & MSLP", "cprecip", "NBM")):
        assert W._FCST_CMD[product] == sub
        _ens_card(card, product, model)
        spec, why = card._fcst_anim_spec()
        assert spec is None, f"{product} on {model} should not be a recipe"
        assert product in why and model in why, why
        offered = why.split("Set the model to ", 1)[1].rstrip(".")
        named = [m.strip() for m in offered.replace(" or ", ", ").split(",")
                 if m.strip() in G.FCST_MODEL_ORDER]
        assert named, why
        for m in named:
            assert sub not in G.MODEL_CANNOT.get(m, ()), \
                f"{why!r} offers {m}, which cannot draw {sub} either"

    # THE CEILING ON THE RRFS IS OUR GAP, NOT THE MODEL'S. Its files carry
    # both CEIL and HGT at cloud ceiling; the engine has no road to them yet
    # (forecast_maps._CEIL_NO_ROAD). The family sentence would say the field
    # does not exist, which about a 3 km model that resolves low stratus
    # better than anything else on the row is simply false — so this pair has
    # a sentence of its own, and it must not claim the RRFS has no ceiling.
    _ens_card(card, "Cloud Ceiling & Flight Category", "RRFS")
    why = card._fcst_anim_spec()[1]
    assert "carry one" in why, why
    assert "no cloud ceiling in" not in why, why

    # THE IFS'S GUST WAS OURS TOO, and is not a refusal any more: _gust_field
    # got an ECMWF branch on 2026-09-20 — the same 10fg fetch _dust_fields was
    # already making on this very model — so the pair draws and the sentence
    # that described the gap went with it. What is left to check is that the
    # launcher agrees the chart is offered at all.
    assert "gust" not in G.MODEL_CANNOT.get("ECMWF", ())
    assert ("gust", "ECMWF") not in G.GAP_WHY_PAIR
    # ...and the dust pair on the three feeds that DO post a gust and draw
    # the gust chart. Until 2026-09-20 _dust_fields had no branch for either
    # of them and every request fell into the ECMWF one below, so a GDPS dust
    # chart drew IFS fields under Canada's name.
    for _m in ("ICON", "GDPS", "RDPS"):
        _ens_card(card, "Dust / Blowing Dust", _m)
        why = card._fcst_anim_spec()[1]
        assert "posts one" in why and "gap is ours" in why, why

    # THE CONVECTIVE SHARE SPLITS THREE WAYS, and the family sentence -- "the
    # model's files here do not carry it" -- is true of only one of them.
    # A convection-allowing model has no parameterized convection to record,
    # which is a fact about the model and not an absence in its files...
    for _m in ("HRRR", "RRFS"):
        _ens_card(card, "Convective Precip & MSLP", _m)
        why = card._fcst_anim_spec()[1]
        assert "resolves its convection" in why, why
        assert "do not carry" not in why, why
    # ...and ICON DOES parameterize its convection and post the result, in
    # separate rain and snow parts this suite does not read, so that gap is
    # ours as much as the feed's.
    _ens_card(card, "Convective Precip & MSLP", "ICON")
    why = card._fcst_anim_spec()[1]
    assert "gap is ours" in why, why
    assert "do not carry" not in why, why
    # ...and the CFS is the model that came OFF this list the day the rest
    # went on it. It posts ACPCP in 6-hour buckets rather than as a run
    # total, which was a gap in the engine's bucket walk and not in the
    # files, so the walk got a convective variant and the chart draws.
    _ens_card(card, "Convective Precip & MSLP", "CFS")
    assert card._fcst_anim_spec()[0] is not None

    # ...and the NAM 12 km is the other half of that split: no gust chart,
    # both dust charts, because its road is the one with a fallback.
    _ens_card(card, "10 m Wind Gusts", "NAM")
    assert card._fcst_anim_spec()[0] is None
    for product in ("Dust / Blowing Dust", "Haboob Potential"):
        _ens_card(card, product, "NAM")
        spec, why = card._fcst_anim_spec()
        assert spec is not None, f"{product} on the NAM: {why}"

    # THE TWO ECMWF ENTRIES PART COMPANY ON THE CONVECTIVE SHARE, and this
    # is the one pair in the table where the KIND is the wrong question: the
    # IFS open data posts no 'cp' at any step and the AIFS posts one at every
    # step it posts a 'tp' (checked against the live indexes 2026-09-20). The
    # refusal asked the kind, so the machine-learned run was turned away for
    # the physical model's gap — offered, a lane spent, nothing filed.
    _ens_card(card, "Convective Precip & MSLP", "ECMWF")
    assert card._fcst_anim_spec()[0] is None
    _ens_card(card, "Convective Precip & MSLP", "ECMWF AIFS")
    spec, why = card._fcst_anim_spec()
    assert spec is not None, f"the AIFS posts cp and must draw it: {why}"
    assert "cprecip" in spec["command"] and "aifs" in spec["command"]
    # ...and the engine's own sentence for the IFS points at the AIFS beside
    # it rather than leaving the pair of them refused together.
    import forecast_maps as F
    F.MODEL = "ecmwf"
    assert "AIFS" in F._cprecip_gap(), F._cprecip_gap()
    F.MODEL = "aifs"
    assert F._cprecip_gap() is None
    F.MODEL = "gfs"          # the engine's MODEL is global; put it back

    # ...and the model row outside CONUS is not this row at all: the OCONUS
    # adapters take no --model and carry their own menu.
    card.fcst_region.setCurrentText("ATL")
    _ens_card(card, "Supercell Composite (RM)", "GFS")
    assert card._fcst_anim_spec()[0] is not None


# ---------------------------------------------------------------------------
# 2026-09-24 — ECMWF's two ensembles, read member by member (backlog item 8)
# ---------------------------------------------------------------------------
_ECENS_MODELS = (("ECMWF Ensemble", "ecens"), ("ECMWF AIFS Ensemble", "aifsens"))
_ECENS_PRODUCTS = (("24-h QPF Mean & Spread", "spreadqpf"),
                   ("24-h QPF ≥ 1 in Probability", "probqpf1"),
                   ("2 m Temp ≤ 32°F Probability", "probt32"),
                   ("10 m Wind ≥ 34 kt Probability", "probwind34"))


def test_the_ecmwf_ensembles_draw_the_ensemble_group(card):
    """Both are on the model row as ensembles, the way the GEFS and GEPS
    means are: they build the three mean-and-spread charts and the charts
    counted member by member, and the recipe carries their --model."""
    import forecast_maps as F
    for label, arg in _ECENS_MODELS:
        assert W._FCST_MODEL_ARG[label] == arg and arg in F.MODELS
        assert label in G.ENS_SPREAD_MODELS and label in G.ENS_MEMBER_MODELS
        assert label in G.FCST_MODEL_ORDER and label in G.US_OCONUS_MODELS
        for product, sub in ((("MSLP Mean & Spread", "spreadmslp"),)
                             + _ECENS_PRODUCTS):
            assert W._FCST_CMD[product] == sub
            _ens_card(card, product, label)
            spec, why = card._fcst_anim_spec()
            assert spec is not None, f"{product} on {label}: {why}"
            assert sub in spec["command"] and arg in spec["command"]
    # ...and every one of those charts is the engine's to draw on them
    assert G.ENS_MEMBER_CMDS | G.ENS_SPREAD_CMDS == set(F._ECENS_CMDS)


def test_a_chart_counted_by_member_needs_the_members(card):
    """The GEFS and the GEPS post a mean and a spread and nothing this suite
    reads member by member; a single run has neither. Refused in words that
    point at the two that can."""
    for product, sub in _ECENS_PRODUCTS:
        for model in ("GFS", "ECMWF", "GEFS Ensemble", "RRFS Ensemble"):
            _ens_card(card, product, model)
            spec, why = card._fcst_anim_spec()
            assert spec is None, f"{product} on {model} should not build"
            assert "ECMWF Ensemble" in why and product in why, why


def test_the_ecmwf_ensembles_draw_nothing_outside_the_group(card):
    """A thickness chart off fifty members' means is every field of every
    member every frame: refused, pointing at the deterministic run beside
    each ensemble -- or, where that run cannot draw it either, saying why."""
    for label, arg in _ECENS_MODELS:
        det = "ECMWF AIFS" if "AIFS" in label else "ECMWF"
        _ens_card(card, "500 mb Relative Vorticity", label)
        spec, why = card._fcst_anim_spec()
        assert spec is None
        assert f"set the model to {det}." in why, why
        _ens_card(card, "SB CAPE (Surface-Based)", label)
        spec, why = card._fcst_anim_spec()
        assert spec is None and "parcel" in why, why
        _ens_card(card, "Updraft Helicity Paintball", label)
        assert "RRFS Ensemble" in card._fcst_anim_spec()[1]


def test_the_plume_row_picks_its_ensemble():
    cmd = G.plume_command("KATL", "0-240/12", "ECMWF ENS")
    assert cmd[1] == G.SCRIPT_FILES["ecmwf_plume"]
    assert cmd[2:] == ["KATL", "--model", "ifs", "--hours", "0-240/12"]
    assert G.plume_command("KATL", "", "AIFS ENS")[-2:] == ["--model",
                                                           "aifs-ens"]
    gefs = G.plume_command("34/-84", "120", "GEFS")
    assert gefs[1] == G.SCRIPT_FILES["gefs_plume"] and "--model" not in gefs
    for label, sysn in G.PLUME_MODELS.items():
        if sysn:
            import fb_ecmwf_ens
            assert sysn in fb_ecmwf_ens.SYSTEMS, label


# ---------------------------------------------------------------------------
# 2026-09-24 — the HREF: NCEP's own ensemble products, a model of their own
# ---------------------------------------------------------------------------
def test_the_href_group_is_the_engines_own():
    """The launcher offers exactly the commands forecast_maps draws for the
    HREF, and steps a window on the cadence the engine snaps it to."""
    import forecast_maps as F
    assert frozenset(G.HREF_PRODUCTS.values()) == F._HREF_CMDS
    assert G.FAN_CADENCE == F._HREF_CADENCE
    assert W._FCST_MODEL_ARG[G.HREF_MODEL] == "href"
    for label, sub in G.HREF_PRODUCTS.items():
        assert W._FCST_CMD[label] == sub


def test_href_charts_draw_on_the_href_and_nothing_else(card):
    _ens_card(card, "HREF Prob Updraft Helicity ≥ 75", "HRRR")
    spec, why = card._fcst_anim_spec()
    assert spec is None and "Set the model to HREF." in why, why
    _ens_card(card, "500 mb Relative Vorticity", "HREF")
    spec, why = card._fcst_anim_spec()
    assert spec is None and "HRRR, RRFS or NAM 3km" in why, why
    # ...and the paintballs stay the RRFS Ensemble's
    _ens_card(card, "Updraft Helicity Paintball", "HREF")
    assert "RRFS Ensemble" in card._fcst_anim_spec()[1]


def test_an_href_fan_starts_at_f001_and_a_window_on_its_cadence(card):
    """The HREF posts no F000, and its 6-h window ends only every sixth hour:
    a 0-48 fan at Step 1 asks for F001-F048, and the 6-h QPF probability
    for F006, F012 ... F048 whatever the Step box says."""
    _ens_card(card, "HREF Prob Reflectivity ≥ 40 dBZ", "HREF")
    card.fcst_step.setCurrentText("1")
    card.fcst_rng.set_handles(0, 48)
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert spec["hours"][0] == 1 and spec["hours"][-1] == 48
    assert "href" in spec["command"]
    _ens_card(card, "HREF Prob 6-h QPF ≥ 2 in", "HREF")
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert spec["hours"] == [6, 12, 18, 24, 30, 36, 42, 48]
    assert spec["command"][spec["command"].index("--fhr") + 1] == "6-48/6"
    _ens_card(card, "HREF Prob 24-h QPF ≥ 3 in", "HREF")
    assert card._fcst_anim_spec()[0]["hours"] == [24, 30, 36, 42, 48]


# ---------------------------------------------------------------------------
# 2026-09-24 — the SREF: the HREF's elder, NCEP's own products at 16 km
# ---------------------------------------------------------------------------
def test_the_sref_group_is_the_engines_own():
    """The launcher offers exactly the commands forecast_maps draws for the
    SREF, and its windows are floors, not cadences."""
    import forecast_maps as F
    assert frozenset(G.SREF_PRODUCTS.values()) == F._SREF_CMDS
    assert not G.SREF_CMDS & set(G.FAN_CADENCE)
    assert W._FCST_MODEL_ARG[G.SREF_MODEL] == "sref"
    assert G.SREF_MODEL in G.ENS_SPREAD_MODELS
    for label, sub in G.SREF_PRODUCTS.items():
        assert W._FCST_CMD[label] == sub


def test_sref_charts_draw_on_the_sref_and_its_spread_too(card):
    _ens_card(card, "SREF Prob SBCAPE ≥ 1000", "NAM")
    spec, why = card._fcst_anim_spec()
    assert spec is None and "Set the model to SREF." in why, why
    _ens_card(card, "500 mb Relative Vorticity", "SREF")
    spec, why = card._fcst_anim_spec()
    assert spec is None and "NAM, RDPS or GFS" in why, why
    # the HREF's charts stay the HREF's
    _ens_card(card, "HREF Prob Updraft Helicity ≥ 75", "SREF")
    assert "Set the model to HREF." in card._fcst_anim_spec()[1]
    # ...and the mean & spread draws off the SREF's own spread file
    _ens_card(card, "500 mb Height Mean & Spread", "SREF")
    card.fcst_step.setCurrentText("3")
    card.fcst_rng.set_handles(0, 48)
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert "sref" in spec["command"]


def test_an_sref_window_starts_at_its_width(card):
    """A 24-h window has nothing behind it before F024; a plain field starts
    at the analysis."""
    _ens_card(card, "SREF Prob 24-h QPF ≥ 1 in", "SREF")
    card.fcst_step.setCurrentText("3")
    card.fcst_rng.set_handles(0, 48)
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert spec["hours"][0] == 24 and spec["hours"][-1] == 48
    _ens_card(card, "SREF Mean 2 m Temperature", "SREF")
    assert card._fcst_anim_spec()[0]["hours"][0] == 0


# ---------------------------------------------------------------------------
# 2026-10-01 — "its stuck loading": a piece whose cycle had not posted its
# far hours. The engine takes the newest cycle part-posted in a rota lane and
# says which hours were not there yet (ANIM_PENDING); those are a third
# state -- neither declined nor lost -- and are simply asked for again.
# ---------------------------------------------------------------------------
def test_an_hour_the_cycle_has_not_posted_is_neither_declined_nor_lost(card,
                                                                       tmp_path):
    card.fcst_step.setCurrentText("3")
    card.fcst_rng.set_handles(0, 12)               # asked: 0 3 6 9 12
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    d = _frames(tmp_path, "anim_fcst_gfs_vort500_p", 3)
    landed = {0: str(d / "frame_000.png"), 3: str(d / "frame_001.png"),
              6: str(d / "frame_002.png")}
    proc = _lane_ending(card, spec, [f"ANIM_FRAMES_DIR {d}"], landed)
    card._fan_tried = [0, 3, 6]                    # the cycle reached F006
    card._fan_pending = [9, 12]                    # ...and had not posted these
    card._fan_done(spec, 0, proc)
    warm = card._fan_lookup(spec["key"])
    assert sorted(warm["hours"]) == [0, 3, 6]
    assert warm["skip"] == set(), "an hour not posted yet was filed as declined"
    assert not (card._fan_index()[spec["key"]].get("fails") or {}), \
        "an hour not posted yet was counted as lost"
    nxt = card._fan_next_piece(spec)
    assert nxt is not None and nxt["hours"][0] == 9, \
        "the hours the cycle had not posted were not asked for again"


def test_the_lane_hears_the_hours_the_cycle_had_not_posted(card):
    class _P:
        def __init__(self, text):
            self._t = text.encode()

        def readAllStandardOutput(self):
            return self._t
    spec, _why = card._fcst_anim_spec()
    card._fan_spec, card._fan_out, card._fan_hours = spec, [], []
    card._fan_live, card._fan_run, card._fan_tried = {}, "", None
    card._fan_pending = None
    card._fan_read(_P("ANIM_RUN 2026100112\nANIM_HOURS 13,14,15\nANIM_PENDING 16,17\n"))
    assert card._fan_tried == [13, 14, 15]
    assert card._fan_pending == [16, 17]


# ---------------------------------------------------------------------------
# 2026-10-02 — a Southeast fan's card read "CONUS F000–F060"
# ---------------------------------------------------------------------------
def test_a_sector_pick_names_the_sector_in_the_fan_label(card):
    """The label is where the fan IS: the sector picked under CONUS, else
    the region. The argv already carried --sector se; only the words lied."""
    card.fcst_sector.setCurrentText("Southeast")
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    assert "--sector" in spec["command"]
    assert " — Southeast F" in spec["label"], spec["label"]
    card.fcst_sector.setCurrentText("CONUS")
    spec, _why = card._fcst_anim_spec()
    assert " — CONUS F" in spec["label"], spec["label"]


# ---------------------------------------------------------------------------
# 2026-10-02 — Generate names the window after its own, as the rota does
# ---------------------------------------------------------------------------
def test_generate_hands_the_engine_the_window_after_its_own(card, monkeypatch):
    """A hand Generate carried no FB_FAN_NEXT, so the engine's parent idled
    while its pool rendered. It names the same span again past its end,
    cut at the card's horizon, and nothing when there is no room."""
    spawned = []
    monkeypatch.setattr(card, "_spawn_job",
                        lambda cmd, **kw: spawned.append(kw.get("extra_env")))
    monkeypatch.setattr(card, "_fan_lookup", lambda key: None)
    card.fcst_rng.set_range(0, 84)
    card.fcst_rng.set_handles(0, 24)
    spec, why = card._fcst_anim_spec()
    assert spec is not None, why
    step = spec["step"]
    card._fan_generate(spec)
    assert spawned[-1] == {"FB_FAN_NEXT": f"{24 + step}-{48 + step}/{step}"}
    # one hour of room left: still a range (the engine clamps it)...
    card.fcst_rng.set_handles(48, 78)
    spec, _why = card._fcst_anim_spec()
    card._fan_generate(spec)
    assert spawned[-1] == {"FB_FAN_NEXT": f"{78 + step}-{78 + 2 * step}/{step}"}
    # ...and none when the window already reaches it
    card.fcst_rng.set_handles(60, 84)
    spec, _why = card._fcst_anim_spec()
    card._fan_generate(spec)
    assert spawned[-1] is None

"""The state-map family holds the same fixes in every state.

WHAT THIS PINS. Twenty-four states each ship a surface map (<ab>_wx.py; Georgia's
is ga_wx_old.py), an NDFD forecast map (<ab>_wx_fcst.py), a hazard map
(<ab>_wwa.py) and an SPC outlook map (<ab>_spc.py). They were ported from the
South Carolina files by scripts/state_port, so every fix to one of them is really
a fix to ninety-six files, and the way a fix goes missing is one state quietly
keeping the old code. Each check below reads every file in the family.

It reads the files and never imports them: importing a state map pulls in
cartopy, the radar stack and a network fetch at module level. (Same approach as
test_state_wwa_area.py.) Where behavior has to be run, a check compiles the one
small pure function it needs straight out of each file's source.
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
import ast
import glob
import os

import pytest

HERE = _fb_sources.ROOT
STATE_DIR = os.path.join(HERE, "state_maps")


def _kind(kind):
    files = sorted(os.path.basename(p)
                   for p in glob.glob(os.path.join(STATE_DIR, f"??_{kind}.py")))
    if kind == "wx":
        files.append("ga_wx_old.py")        # Georgia's live surface map
    return files


WWA, SPC, WX, FCST = _kind("wwa"), _kind("spc"), _kind("wx"), _kind("wx_fcst")
FAMILY = WWA + SPC + WX + FCST


def _tree(fname):
    with open(os.path.join(STATE_DIR, fname), encoding="utf-8") as f:
        return ast.parse(f.read())


def test_the_whole_family_is_here():
    # If a count drops, a file was renamed and the checks below quietly stopped
    # covering it.
    for files in (WWA, SPC, WX, FCST):
        assert len(files) == 24, files


def test_the_gui_launches_the_family_it_tests():
    """Every check here reads state_maps/; the launcher has to run those files.
    The 09-22 tree move pointed ga_ndfd_fcst at products/ga_wx_fcst.py, a
    stray CRTM test script of the same name: it exited 0 and drew no forecast
    map, and a registration check that only asks "does the path exist" passed."""
    with open(os.path.join(HERE, "frostbyte_gui.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    files = next(ast.literal_eval(n.value) for n in ast.walk(tree)
                 if isinstance(n, ast.Assign)
                 and getattr(n.targets[0], "id", "") == "SCRIPT_FILES")
    wrong = []
    for key_kind, kind, fnames in (("wwa", "wwa", WWA), ("spc", "spc", SPC),
                                   ("wx", "wx", WX), ("ndfd_fcst", "wx_fcst", FCST)):
        for fname in fnames:
            code = fname[:2]
            want = "state_maps/" + fname
            got = files.get(f"{code}_{key_kind}")
            if got != want:
                wrong.append(f"{code}_{key_kind} -> {got} (want {want})")
    assert not wrong, wrong


# ---------------------------------------------------------------------------
# A map that dies says so in its exit status                       (165145ac)
# ---------------------------------------------------------------------------
def _main_try(tree):
    for node in tree.body:
        if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and getattr(node.test.left, "id", "") == "__name__"):
            for stmt in node.body:
                if isinstance(stmt, ast.Try):
                    return stmt
    return None


def _exits_nonzero(stmt):
    """`raise SystemExit(n)` / `sys.exit(n)` with a nonzero literal, or a bare
    re-raise."""
    if isinstance(stmt, ast.Raise):
        if stmt.exc is None:
            return True
        call = stmt.exc
    elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        call = stmt.value
        if getattr(call.func, "attr", None) != "exit":
            return False
    else:
        return False
    if not isinstance(call, ast.Call):
        return False
    name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
    if name not in ("SystemExit", "exit"):
        return False
    return (len(call.args) == 1 and isinstance(call.args[0], ast.Constant)
            and call.args[0].value not in (0, None))


@pytest.mark.parametrize("fname", FAMILY)
def test_a_map_that_dies_does_not_exit_0(fname):
    """The launcher shows "Completed successfully." for returncode 0, and fb_batch
    and the rotas record a clean run. Every one of these mains used to catch
    Exception, log it and fall off the end -- exit 0, no image, no error box."""
    t = _main_try(_tree(fname))
    assert t is not None, f"{fname}: no try block under __main__"
    for h in t.handlers:
        caught = getattr(h.type, "id", None)
        if caught in ("Exception", "BaseException", "KeyboardInterrupt") or h.type is None:
            assert _exits_nonzero(h.body[-1]), (
                f"{fname}:{h.lineno} catches {caught} under __main__ and exits 0")


@pytest.mark.parametrize("fname", FCST)
def test_a_forecast_map_with_no_grids_does_not_exit_0(fname):
    """fetch_ndfd_data() failing is a map that was never drawn, the same as a
    crash, so the 'Maps not generated' branch has to leave a nonzero status."""
    t = _main_try(_tree(fname))
    found = False
    for node in ast.walk(t):
        if not isinstance(node, ast.If):
            continue
        msgs = [c.args[0].value for c in ast.walk(ast.Module(body=node.orelse, type_ignores=[]))
                if isinstance(c, ast.Call) and c.args and isinstance(c.args[0], ast.Constant)
                and isinstance(c.args[0].value, str)]
        if any("Maps not generated" in m for m in msgs):
            found = True
            assert any(_exits_nonzero(s) for s in node.orelse), (
                f"{fname}:{node.lineno} logs 'Maps not generated' and exits 0")
    assert found, f"{fname}: no 'Maps not generated' branch to check"


# ---------------------------------------------------------------------------
# Hazard chips: one shared placement, and a lost chip is recorded
#                                                       (66bcd35c, 26094b77)
# ---------------------------------------------------------------------------
def _function(tree, name):
    return next((n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name == name), None)


def _call_name(c):
    """'module.func' for a call like fb_softfail.note(...), else None."""
    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute):
        return f"{getattr(c.func.value, 'id', '?')}.{c.func.attr}"
    return None


def _calls(node):
    return {n for n in map(_call_name, ast.walk(node)) if n}


@pytest.mark.parametrize("fname", WWA)
def test_a_hazard_map_places_chips_with_the_shared_placer(fname):
    """The old per-file rule walked a colliding chip up the map, 0.63 deg off its
    box on Ohio; a state still carrying its own copy keeps doing that."""
    fn = _function(_tree(fname), "_label_alert_polygon")
    assert fn is not None, f"{fname}: no _label_alert_polygon"
    assert "state_hazard_chips.draw_chip" in _calls(fn), (
        f"{fname}: _label_alert_polygon does not place its chip through "
        "state_hazard_chips.draw_chip")


@pytest.mark.parametrize("fname", WWA)
def test_a_lost_hazard_chip_is_recorded_not_just_logged(fname):
    """A chip that raises used to leave a WARNING in the log and nothing in the
    softfail ledger or census -- exactly how every chip vanished before bc43bcd."""
    fn = _function(_tree(fname), "_label_alert_polygon")
    handlers = [h for t in ast.walk(fn) if isinstance(t, ast.Try) for h in t.handlers]
    assert handlers, f"{fname}: _label_alert_polygon has no handler"
    for h in handlers:
        body = ast.Module(body=h.body, type_ignores=[])
        recorded = _calls(body) & {"state_hazard_chips.note_lost_chip", "fb_softfail.note",
                                   "fb_softfail.note_current"}
        assert recorded, f"{fname}:{h.lineno} swallows a lost chip without recording it"


# ---------------------------------------------------------------------------
# One lost field is one lost layer, not one per city                (383a8e1c)
# ---------------------------------------------------------------------------
_NOTES = {"fb_softfail.note", "fb_softfail.note_current", "fb_softfail.note_cosmetic",
          "fb_softfail.note_cosmetic_current"}


@pytest.mark.parametrize("fname", FAMILY)
def test_no_loss_is_recorded_once_per_city(fname):
    """fb_softfail's census counts every record. A missing NDFD wind grid made
    each city's barb fail and record, so the exit line read '17 layers lost
    (wind barbs (forecast map))' for one field. Record after the city loop."""
    per_city = []
    for loop in ast.walk(_tree(fname)):
        if not isinstance(loop, ast.For):
            continue
        it = loop.iter
        if not (isinstance(it, ast.Call) and getattr(it.func, "attr", "") == "items"
                and getattr(it.func.value, "id", "") == "CITIES"):
            continue
        body = ast.Module(body=loop.body, type_ignores=[])
        if _calls(body) & _NOTES:
            per_city.append(loop.lineno)
    assert not per_city, f"{fname}: softfail records inside the CITIES loop at {per_city}"


@pytest.mark.parametrize("fname", FCST)
def test_a_forecast_map_still_records_lost_wind_barbs(fname):
    fn = _function(_tree(fname), "plot_forecast_map")
    names = [c.args[0].value for c in ast.walk(fn)
             if _call_name(c) in _NOTES and c.args and isinstance(c.args[0], ast.Constant)]
    assert names.count("wind barbs (forecast map)") == 1, (fname, names)


# ---------------------------------------------------------------------------
# The key names the urban footprint only on a map that drew one     (a48c3ed5)
# ---------------------------------------------------------------------------
SHARED_CHARTS = ["state_md.py", "state_ero.py", "state_flightcat.py"]


@pytest.mark.parametrize("fname", FAMILY + SHARED_CHARTS)
def test_no_key_hard_codes_an_urban_area_swatch(fname):
    """GDOT's urban layer is Georgia-only; the other 23 states return before
    drawing it, yet every key carried an 'Urban Area' swatch -- on a quiet day
    the WV hazard map's key was that one entry, for shading nowhere on the map.
    A key gets the swatch from fb_statekey.urban_area_handle(ax), which asks the
    map."""
    hard = [c.lineno for c in ast.walk(_tree(fname))
            if isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "Patch"
            and any(k.arg == "label" and isinstance(k.value, ast.Constant)
                    and k.value.value == "Urban Area" for k in c.keywords)]
    assert not hard, f"{fname}: 'Urban Area' swatch built unconditionally at {hard}"


@pytest.mark.parametrize("fname", WX + FCST)
def test_the_urban_layer_tags_what_it_draws(fname):
    """urban_area_handle finds the footprint by its gid, so the layer that draws
    it has to set one -- including the 23 copies that return before drawing, so
    wiring a real layer back in does not silently lose the key entry."""
    fn = _function(_tree(fname), "fetch_and_plot_gdot_urban_areas")
    polys = [c for c in ast.walk(fn)
             if isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "Polygon"]
    assert polys, f"{fname}: no urban footprint patch found"
    for c in polys:
        gid = [k for k in c.keywords if k.arg == "gid"]
        assert gid and ast.unparse(gid[0].value) == "fb_statekey.URBAN_GID", (
            f"{fname}:{c.lineno} draws an urban footprint the key cannot see")


def test_urban_area_handle_answers_from_what_the_map_drew():
    """(a48c3ed5) The helper every key asks."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.patches as mpatches
    import matplotlib.pyplot as plt

    import fb_statekey

    fig, ax = plt.subplots()
    try:
        ax.add_patch(mpatches.Polygon([(0, 0), (1, 0), (1, 1)], gid="something-else"))
        assert fb_statekey.urban_area_handle(ax) is None
        ax.add_patch(mpatches.Polygon([(0, 0), (1, 0), (0, 1)],
                                      gid=fb_statekey.URBAN_GID))
        handle = fb_statekey.urban_area_handle(ax)
        assert handle is not None and handle.get_label() == "Urban Area"
    finally:
        plt.close(fig)


# ---------------------------------------------------------------------------
# Forecast valid times read in the state's own zone                 (5af34cc3)
# ---------------------------------------------------------------------------
# A state split across zones reads in its capital's (FL, KS, NE, TN, TX).
ZONES = {
    "al": "America/Chicago", "ar": "America/Chicago", "ca": "America/Los_Angeles",
    "co": "America/Denver", "fl": "America/New_York", "ga": "America/New_York",
    "ia": "America/Chicago", "il": "America/Chicago", "ks": "America/Chicago",
    "la": "America/Chicago", "mn": "America/Chicago", "mo": "America/Chicago",
    "ms": "America/Chicago", "mt": "America/Denver", "nc": "America/New_York",
    "ne": "America/Chicago", "oh": "America/New_York", "ok": "America/Chicago",
    "pa": "America/New_York", "sc": "America/New_York", "tn": "America/Chicago",
    "tx": "America/Chicago", "va": "America/New_York", "wv": "America/New_York",
}
# What 1200Z on Tue 4 Aug 2026 is on each clock, and when that day's 4 PM
# high and next morning's 7 AM low fall, in UTC.
_LOCAL_12Z = {"America/New_York": "8 AM EDT", "America/Chicago": "7 AM CDT",
              "America/Denver": "6 AM MDT", "America/Los_Angeles": "5 AM PDT"}
_OFFSET_H = {"America/New_York": 4, "America/Chicago": 5, "America/Denver": 6,
             "America/Los_Angeles": 7}


def _clock_functions(fname):
    """The forecast map's clock functions, compiled from its own source without
    importing the module (which would fetch NDFD grids)."""
    from datetime import datetime, timedelta, timezone
    path = os.path.join(STATE_DIR, fname)
    with open(path, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    tz = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
              and getattr(n.targets[0], "id", "") == "STATE_TZ")
    ns = {"STATE_TZ": tz, "datetime": datetime, "timedelta": timedelta,
          "timezone": timezone}
    wanted = ("_state_clock", "_at_local_hour", "forecast_instants", "valid_time_label")
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), ns)
    missing = [w for w in wanted if w not in ns]
    assert not missing, f"{fname}: missing {missing}"
    return ns


@pytest.mark.parametrize("fname", FAMILY)
def test_no_state_map_hard_codes_utc_minus_5(fname):
    """timezone(timedelta(hours=-5)) labeled 'ET' was an hour off every summer
    and put Eastern times on California's highs ('7 AM ET' for 12Z)."""
    fixed = [n.lineno for n in ast.walk(_tree(fname))
             if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "timedelta"
             and any(k.arg == "hours" and isinstance(k.value, ast.UnaryOp)
                     and isinstance(k.value.op, ast.USub) for k in n.keywords)]
    assert not fixed, f"{fname}: fixed negative UTC offset at {fixed}"


@pytest.mark.parametrize("fname", FCST)
def test_a_forecast_map_labels_its_valid_time_on_its_own_clock(fname):
    from datetime import datetime
    ns = _clock_functions(fname)
    zone = ZONES[fname[:2]]
    assert ns["STATE_TZ"] == zone
    assert ns["valid_time_label"](datetime(2026, 8, 4, 12)) == "TUE AUG 04 " + _LOCAL_12Z[zone]


@pytest.mark.parametrize("fname", FCST)
def test_a_forecast_map_picks_the_afternoon_and_night_on_its_own_clock(fname):
    from datetime import datetime, timezone
    ns = _clock_functions(fname)
    off = _OFFSET_H[ZONES[fname[:2]]]
    day, night = ns["forecast_instants"](datetime(2026, 8, 4, 18, tzinfo=timezone.utc))
    assert day == datetime(2026, 8, 4, 16 + off)
    assert night == datetime(2026, 8, 5, 7 + off)


def test_the_day_rolls_over_at_11_pm_local_not_11_pm_eastern():
    """California at 9:30 PM PDT is still today; the fixed-ET clock called it
    12:30 AM and mapped tomorrow."""
    from datetime import datetime, timezone
    ns = _clock_functions("ca_wx_fcst.py")
    day, _ = ns["forecast_instants"](datetime(2026, 8, 5, 4, 30, tzinfo=timezone.utc))
    assert day == datetime(2026, 8, 4, 23)             # 4 PM PDT on the 4th
    day, _ = ns["forecast_instants"](datetime(2026, 8, 5, 6, 30, tzinfo=timezone.utc))
    assert day == datetime(2026, 8, 5, 23)             # 11:30 PM PDT: tomorrow


def test_standard_time_reads_as_standard_time():
    from datetime import datetime
    ns = _clock_functions("wv_wx_fcst.py")
    assert ns["valid_time_label"](datetime(2026, 1, 15, 12)) == "THU JAN 15 7 AM EST"


def test_the_pytz_fallback_keeps_the_offset_in_force_that_day(monkeypatch):
    """A Windows Python without tzdata has no zoneinfo database; the fallback is
    pytz, whose zones need localize() or they carry LMT. 8 Mar 2026 is the
    spring-forward day: 4 PM that afternoon is EDT (20Z), not EST."""
    import sys
    from datetime import datetime, timezone
    monkeypatch.setitem(sys.modules, "zoneinfo", None)      # import raises
    ns = _clock_functions("wv_wx_fcst.py")
    assert type(ns["_state_clock"]()).__module__.startswith("pytz")
    day, night = ns["forecast_instants"](datetime(2026, 3, 8, 14, tzinfo=timezone.utc))
    assert day == datetime(2026, 3, 8, 20)
    assert night == datetime(2026, 3, 9, 11)
    assert ns["valid_time_label"](datetime(2026, 3, 8, 20)) == "SUN MAR 08 4 PM EDT"


def test_the_porting_tools_carry_a_zone_for_every_state_they_build():
    import json
    meta_path = os.path.join(HERE, "scripts", "state_port", "state_meta.json")
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    for ab, entry in meta.items():
        if ab.startswith("_"):
            continue
        assert entry.get("tz") == ZONES[ab.lower()], ab
    with open(os.path.join(HERE, "scripts", "state_port", "inject_fcst.py"),
              encoding="utf-8") as f:
        assert "STATE_TZ" in f.read()


# ---------------------------------------------------------------------------
# Alert zones: one shared, persistent, parallel lookup              (d2f48d04)
# ---------------------------------------------------------------------------
def _strings(node):
    return [n.value for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)]


@pytest.mark.parametrize("fname", WX)
def test_no_surface_map_asks_the_zone_list_for_shapes(fname):
    """api.weather.gov/zones?area=<state> returns no geometry, so the bulk load
    always came back empty, cached {} (which the next run read as a miss), and
    every zone was then fetched one at a time on every run."""
    urls = [s for s in _strings(_tree(fname)) if s.startswith("https://api.weather.gov/zones?")]
    assert not urls, f"{fname} still bulk-loads the zone list"


@pytest.mark.parametrize("fname", WX)
def test_alert_zones_resolve_up_front_not_one_request_per_zone(fname):
    fn = _function(_tree(fname), "get_nws_alerts")
    assert fn is not None
    loops_that_fetch = [
        loop.lineno for loop in ast.walk(fn) if isinstance(loop, (ast.For, ast.While))
        and any(isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "get"
                and getattr(c.func.value, "id", "") == "requests" for c in ast.walk(loop))]
    nested = [n.name for n in ast.walk(fn) if isinstance(n, ast.FunctionDef) and n is not fn]
    assert not loops_that_fetch and not nested, (
        f"{fname}: get_nws_alerts fetches inside a loop {loops_that_fetch} / {nested}")
    assert "_resolve_zone_shapes" in {getattr(c.func, "id", "") for c in ast.walk(fn)
                                      if isinstance(c, ast.Call)}


@pytest.mark.parametrize("fname", WX)
def test_every_nws_request_names_the_app(fname):
    """The alerts GET sent no User-Agent and the zone GETs a placeholder contact,
    so throttling earned by one install landed on all of them."""
    tree = _tree(fname)
    text = " ".join(_strings(tree))
    for placeholder in ("my_weather_map", "contact@email.com"):
        assert placeholder not in text, fname
    fn = _function(tree, "get_nws_alerts")
    gets = [c for c in ast.walk(fn) if isinstance(c, ast.Call)
            and getattr(c.func, "attr", "") == "get" and getattr(c.func.value, "id", "") == "requests"]
    assert gets and all(any(k.arg == "headers" for k in c.keywords) for c in gets), fname


class _FakeSoftfail:
    def __init__(self):
        self.notes = []

    def note(self, name, exc=None, **ctx):
        self.notes.append((name, exc))


def _resolver(fname):
    """_resolve_zone_shapes compiled out of a surface map without importing the
    map (module-level network). The caller puts a stand-in wwa_overlay in
    sys.modules for its `import`."""
    import logging
    tree = _tree(fname)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == "_resolve_zone_shapes")
    ns = {"logging": logging, "fb_softfail": _FakeSoftfail()}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), fname, "exec"), ns)
    return ns


@pytest.mark.parametrize("fname", ["wv_wx.py", "mo_wx.py", "ga_wx_old.py"])
def test_zone_shapes_come_from_the_shared_cache_once(fname, monkeypatch):
    import sys
    import types
    calls = []
    fake = types.SimpleNamespace(
        zone_shapes=lambda ids: calls.append(list(ids)) or {z: f"shape:{z}" for z in ids
                                                            if z != "MOZ999"})
    monkeypatch.setitem(sys.modules, "wwa_overlay", fake)
    ns = _resolver(fname)
    lookup = {"MOZ001": "have"}
    ns["_resolve_zone_shapes"]({"MOZ001", "MOZ002", "MOC003", "MOZ999"}, lookup)
    assert calls == [["MOC003", "MOZ002", "MOZ999"]]      # one batch, only the misses
    assert lookup == {"MOZ001": "have", "MOZ002": "shape:MOZ002", "MOC003": "shape:MOC003"}
    ns["_resolve_zone_shapes"]({"MOZ001", "MOZ002"}, lookup)
    assert len(calls) == 1                                 # nothing missing, no call


def test_a_failed_zone_lookup_is_a_recorded_loss(monkeypatch):
    import sys
    import types

    def boom(ids):
        raise OSError("offline")
    fake = types.SimpleNamespace(zone_shapes=boom)
    monkeypatch.setitem(sys.modules, "wwa_overlay", fake)
    ns = _resolver("wv_wx.py")
    lookup = {}
    ns["_resolve_zone_shapes"]({"WVZ001"}, lookup)          # never raises
    assert lookup == {}
    assert [n for n, _ in ns["fb_softfail"].notes] == ["NWS alert zones"]


def test_wwa_overlay_zone_shapes_fetches_misses_once_and_keeps_them(monkeypatch, tmp_path):
    """The shared cache the state maps now use: a zone is fetched on the first
    run and read from disk after that; a zone the endpoint refuses is absent."""
    import json
    from unittest import mock

    import wwa_overlay as W

    monkeypatch.setattr(W, "_ZONE_CACHE_FILE", str(tmp_path / "nws_zone_geom.json"))
    monkeypatch.setattr(W, "_zone_cache", None)
    ring = [[-80.0, 38.0], [-79.5, 38.0], [-79.5, 38.5], [-80.0, 38.5], [-80.0, 38.0]]

    def fake_get(url, **kw):
        assert kw.get("headers", {}).get("User-Agent") == W.NWS_USER_AGENT
        r = mock.Mock()
        if url.endswith("/WVZ999"):
            r.status_code = 404
            return r
        r.status_code = 200
        r.json.return_value = {"geometry": {"type": "Polygon", "coordinates": [ring]}}
        return r

    with mock.patch.object(W.requests, "get", side_effect=fake_get) as got:
        shapes = W.zone_shapes(["WVZ001", "WVC003", "WVZ999"])
        assert sorted(shapes) == ["WVC003", "WVZ001"]
        assert shapes["WVZ001"].area == pytest.approx(0.25)
        urls = sorted(c.args[0] for c in got.call_args_list)
        assert urls[0].endswith("/county/WVC003") and urls[1].endswith("/forecast/WVZ001")
        n_first = got.call_count
        W.zone_shapes(["WVZ001", "WVC003"])
        assert got.call_count == n_first                    # served from the cache
    with open(tmp_path / "nws_zone_geom.json") as f:
        assert {"WVZ001", "WVC003"} <= set(json.load(f))


# ---------------------------------------------------------------------------
# The terrain raster arrives whole, through one fetcher             (8b882fa8)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fname", WX + FCST)
def test_terrain_relief_comes_through_the_shared_fetcher(fname):
    """48 copies of fetch_and_plot_topography each wrote the 324 MB zip and the
    700 MB tif straight to their final names, so a canceled unpack left a
    truncated tif that no later run would replace (test_relief_raster.py pins
    the fetcher itself)."""
    fn = _function(_tree(fname), "fetch_and_plot_topography")
    assert fn is not None, fname
    assert "fb_relief_raster.relief_tif" in _calls(fn), (
        f"{fname}: fetch_and_plot_topography does not fetch through fb_relief_raster")
    writers = [c.lineno for c in ast.walk(fn) if isinstance(c, ast.Call)
               and getattr(c.func, "id", "") == "open"
               and any(isinstance(a, ast.Constant) and "w" in str(a.value) for a in c.args[1:])]
    assert not writers, f"{fname}: still writes the raster itself at {writers}"
    assert not any("naturalearth" in s for s in _strings(fn)), fname

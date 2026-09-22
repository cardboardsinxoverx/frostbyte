"""fb_softfail: the ledger that makes a lost layer survive its own catch.

The module exists because a chart that loses its jet hatching still saves, still
exits 0, and still looks like a clean run. These tests pin the three properties
that claim rests on: a recorded loss does not change what the call site did
(swallowed stays swallowed, logged stays logged), a figure that lost something
gets a sidecar naming it, and a figure that lost nothing gets no file at all.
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
import subprocess
import sys

import pytest

import fb_softfail as sf


@pytest.fixture(autouse=True)
def _clean_ledger(monkeypatch):
    """Each test starts with an empty ledger and the module switched on --
    otherwise a stray FB_SOFTFAIL in the developer's environment silently turns
    every assertion here into a tautology."""
    monkeypatch.delenv("FB_SOFTFAIL", raising=False)
    monkeypatch.delenv("FB_STRICT_LAYERS", raising=False)
    sf.reset()
    sf._TOTALS.clear()
    sf._TOTALS.update({sf.LAYER: 0, sf.COSMETIC: 0})
    getattr(sf, "_LOST_NAMES", {}).clear()
    yield
    sf.reset()


# --- the context manager swallows exactly what the bare handler did ---------

def test_layer_swallows_like_except_pass():
    """The whole point: replacing `except Exception: pass` must not start
    letting exceptions through, or the first sweep takes down a rota."""
    with sf.layer("jet max hatching"):
        raise KeyError("u")
    assert sf.degraded()
    assert sf.entries()[0]["name"] == "jet max hatching"
    assert sf.entries()[0]["error"] == "KeyError: 'u'"


def test_layer_is_transparent_when_nothing_fails():
    ran = []
    with sf.layer("300 mb fill"):
        ran.append(True)
    assert ran == [True]
    assert sf.entries() == []
    assert not sf.degraded()


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_interrupts_are_not_soft_failures(exc):
    """Ctrl-C during a long render must still stop the render."""
    with pytest.raises(exc):
        with sf.layer("anything"):
            raise exc()
    assert sf.entries() == []


def test_cosmetic_records_without_degrading():
    """A barb without its contrast rim is still a barb. Recorded, not degraded."""
    with sf.cosmetic("barb rim"):
        raise ValueError("no path effects")
    assert sf.entries()[0]["kind"] == sf.COSMETIC
    assert not sf.degraded()


def test_context_is_carried_and_kept_json_clean():
    class Exotic:
        def __repr__(self):
            return "<Exotic>"
    with sf.layer("jet max hatching", level=300, sector="conus", obj=Exotic()):
        raise RuntimeError("boom")
    ctx = sf.entries()[0]["ctx"]
    assert ctx["level"] == 300 and ctx["sector"] == "conus"
    assert ctx["obj"] == "<Exotic>"
    json.dumps(sf.entries())          # must not raise


def test_where_points_at_the_call_site_not_the_ledger():
    """An entry whose 'where' says fb_softfail.py:NNN would be useless."""
    with sf.layer("x"):
        raise RuntimeError("boom")
    assert sf.entries()[0]["where"].startswith("test_softfail.py:")


# --- note(): the additive form for sites that already log -------------------

def test_note_records_without_touching_the_handler():
    try:
        raise OSError("connection reset")
    except Exception as e:                        # noqa: BLE001 - the shape under test
        sf.note("GOES background", e, band=14)
    e0 = sf.entries()[0]
    assert e0["kind"] == sf.LAYER
    assert e0["error"] == "OSError: connection reset"
    assert e0["ctx"]["band"] == 14
    assert e0["where"].startswith("test_softfail.py:")


def test_note_records_where_the_exception_was_raised():
    def inner():
        raise ZeroDivisionError("division by zero")
    try:
        inner()
    except Exception as e:                        # noqa: BLE001
        sf.note("thickness", e)
    assert sf.entries()[0]["raised"].startswith("test_softfail.py:")


# --- the sidecar ------------------------------------------------------------

def test_attach_writes_a_sidecar_naming_what_was_lost(tmp_path):
    out = tmp_path / "us_500wv_20260915.png"
    out.write_bytes(b"not really a png")
    with sf.layer("jet max hatching", level=300):
        raise KeyError("u")
    path = sf.attach(str(out))
    assert path == str(out) + ".softfail.json"
    doc = json.loads(open(path).read())
    assert doc["degraded"] is True
    assert doc["output"] == "us_500wv_20260915.png"
    assert [l["name"] for l in doc["lost"]] == ["jet max hatching"]


def test_a_clean_figure_writes_no_sidecar(tmp_path):
    """Absence of the file is the clean signal -- it makes `find -name
    '*.softfail.json'` an honest census instead of a list of every chart."""
    out = tmp_path / "clean.png"
    out.write_bytes(b"x")
    assert sf.attach(str(out)) is None
    assert list(tmp_path.glob("*.softfail.json")) == []


def test_attach_clears_so_the_next_figure_starts_clean(tmp_path):
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    a.write_bytes(b"x"); b.write_bytes(b"x")
    with sf.layer("first loss"):
        raise RuntimeError("boom")
    sf.attach(str(a))
    assert sf.entries() == []
    assert sf.attach(str(b)) is None


def test_cosmetic_only_figure_is_recorded_but_not_degraded(tmp_path):
    out = tmp_path / "c.png"
    out.write_bytes(b"x")
    with sf.cosmetic("spine accent"):
        raise RuntimeError("boom")
    doc = json.loads(open(sf.attach(str(out))).read())
    assert doc["degraded"] is False
    assert doc["lost"][0]["kind"] == sf.COSMETIC


def test_attach_never_raises_on_an_unwritable_path():
    """It lives on the save path; a chart that rendered must still be saved."""
    with sf.layer("x"):
        raise RuntimeError("boom")
    assert sf.attach("/proc/definitely/not/writable/x.png") is None


# --- switches ---------------------------------------------------------------

def test_fb_softfail_0_disables_recording(monkeypatch):
    monkeypatch.setenv("FB_SOFTFAIL", "0")
    with sf.layer("jet max hatching"):
        raise KeyError("u")
    assert sf.entries() == []
    assert not sf.degraded()


def test_disabled_still_swallows(monkeypatch):
    """Switching the ledger off must not change control flow either."""
    monkeypatch.setenv("FB_SOFTFAIL", "0")
    with sf.layer("x"):
        raise RuntimeError("boom")        # must not propagate


# --- the census -------------------------------------------------------------

def test_census_is_empty_when_nothing_was_lost():
    assert sf.census() == ""


def test_census_names_the_layers():
    for name in ("jet max hatching", "850 mb dewpoint fill"):
        with sf.layer(name):
            raise RuntimeError("boom")
    with sf.cosmetic("barb rim"):
        raise RuntimeError("boom")
    line = sf.census()
    assert "2 layers" in line and "1 cosmetic" in line
    assert "jet max hatching" in line and "850 mb dewpoint fill" in line


def test_census_still_names_the_layers_after_a_figure_is_saved(tmp_path):
    """attach() clears the pending ledger at every save. The exit line used to
    read its names from that ledger, so a product wired to write sidecars
    printed '2 layers lost' and named nothing."""
    out = tmp_path / "us_300jet_20260915.png"
    out.write_bytes(b"x")
    for name in ("jet max hatching", "850 mb dewpoint fill"):
        with sf.layer(name):
            raise RuntimeError("boom")
    sf.attach(str(out))
    line = sf.census()
    assert "2 layers lost" in line
    assert "jet max hatching" in line and "850 mb dewpoint fill" in line


def test_census_dedupes_before_it_trims():
    """Nine frames losing the same hatch, then a different layer: one name
    each, and the second is not hidden behind '...'."""
    for _ in range(9):
        with sf.layer("jet max hatching"):
            raise RuntimeError("boom")
    with sf.layer("300 mb streamlines"):
        raise RuntimeError("boom")
    line = sf.census()
    assert line == "10 layers lost (jet max hatching, 300 mb streamlines)", line


def test_a_worker_census_merges_into_the_parent():
    """The shape render_hours uses: a checkpoint, losses, since(), merge()."""
    with sf.layer("hour 0 hatch"):
        raise RuntimeError("boom")
    mark = sf.checkpoint()
    with sf.layer("jet max hatching"):
        raise RuntimeError("boom")
    with sf.cosmetic("barb rim"):
        raise RuntimeError("boom")
    delta = sf.since(mark)
    assert delta == {"totals": {sf.LAYER: 1, sf.COSMETIC: 1},
                     "names": {"jet max hatching": 1}}
    sf.merge(delta)
    assert sf.totals() == {sf.LAYER: 3, sf.COSMETIC: 2}
    assert sf.since(sf.checkpoint()) is None


def test_report_is_quiet_on_a_clean_run(capsys):
    assert sf.report() == 0
    assert capsys.readouterr().err == ""


def test_report_prints_the_census_and_stays_zero_by_default(capsys):
    with sf.layer("jet max hatching"):
        raise RuntimeError("boom")
    assert sf.report() == 0                  # rotas keep working
    assert "jet max hatching" in capsys.readouterr().err


def test_report_returns_1_under_strict(monkeypatch, capsys):
    monkeypatch.setenv("FB_STRICT_LAYERS", "1")
    with sf.layer("jet max hatching"):
        raise RuntimeError("boom")
    assert sf.report() == 1
    assert "FB_STRICT_LAYERS" in capsys.readouterr().err


def test_strict_ignores_cosmetic_losses(monkeypatch):
    monkeypatch.setenv("FB_STRICT_LAYERS", "1")
    with sf.cosmetic("barb rim"):
        raise RuntimeError("boom")
    assert sf.report() == 0


# --- the exit status, end to end -------------------------------------------

_PROBE = """
import sys
sys.path.insert(0, {root!r})
import fb_softfail
with fb_softfail.layer("jet max hatching"):
    raise KeyError("u")
print("chart saved")
"""


def _run_probe(env_extra):
    root = _fb_sources.ROOT
    env = dict(os.environ, **env_extra)
    env.pop("FB_SOFTFAIL", None)
    env.pop("FB_STRICT_LAYERS", None)
    env.update(env_extra)
    return subprocess.run([sys.executable, "-c", _PROBE.format(root=root)],
                          capture_output=True, text=True, env=env, timeout=120)


def test_process_exits_0_and_says_what_it_lost():
    """The default posture: publish the chart, and admit the gap."""
    p = _run_probe({})
    assert p.returncode == 0
    assert "chart saved" in p.stdout
    assert "jet max hatching" in p.stderr


def test_the_exit_line_names_the_script_not_misc(tmp_path):
    """report() runs at exit, after CPython has deleted __main__.__file__. The
    probe above runs `python -c`, which has no file to lose; a real product is
    a script, and every census line in the rota logs said 'misc'."""
    root = _fb_sources.ROOT
    script = tmp_path / "us_300jet_probe.py"
    script.write_text(_PROBE.format(root=root), encoding="utf-8")
    env = dict(os.environ)
    env.pop("FB_SOFTFAIL", None)
    env.pop("FB_STRICT_LAYERS", None)
    p = subprocess.run([sys.executable, str(script)], capture_output=True,
                       text=True, env=env, timeout=120)
    assert p.returncode == 0, p.stderr
    assert "us_300jet_probe: 1 layer lost (jet max hatching)" in p.stderr, p.stderr
    assert "misc" not in p.stderr


def test_process_exits_1_under_strict():
    p = _run_probe({"FB_STRICT_LAYERS": "1"})
    assert p.returncode == 1
    assert "chart saved" in p.stdout          # the work still happened
    assert "jet max hatching" in p.stderr


def test_strict_exit_still_flushes_buffered_logging(tmp_path):
    """os._exit skips every atexit handler still waiting, and logging's was
    registered first, so it was always still waiting. A buffered handler lost
    its tail on the one run that failed strictly."""
    root = _fb_sources.ROOT
    log = tmp_path / "product.log"
    script = tmp_path / "strict_probe.py"
    script.write_text(
        "import logging, logging.handlers, sys\n"
        f"sys.path.insert(0, {root!r})\n"
        f"target = logging.FileHandler({str(log)!r})\n"
        "logging.getLogger().addHandler(\n"
        "    logging.handlers.MemoryHandler(1000, target=target))\n"
        "logging.getLogger().setLevel(logging.INFO)\n"
        "import fb_softfail\n"
        "with fb_softfail.layer('jet max hatching'):\n"
        "    raise KeyError('u')\n"
        "logging.info('the last words of the run')\n", encoding="utf-8")
    env = dict(os.environ, FB_STRICT_LAYERS="1")
    env.pop("FB_SOFTFAIL", None)
    p = subprocess.run([sys.executable, str(script)], capture_output=True,
                       text=True, env=env, timeout=120)
    assert p.returncode == 1, p.stderr
    assert "the last words of the run" in log.read_text(), "the log lost its tail"


def test_strict_exit_does_not_print_an_ignored_exception():
    """sys.exit inside atexit is swallowed by CPython with a noisy traceback;
    the module uses os._exit for that reason. Pin it, because a refactor back
    to sys.exit would silently restore exit 0."""
    p = _run_probe({"FB_STRICT_LAYERS": "1"})
    assert "Exception ignored" not in p.stderr
    assert "SystemExit" not in p.stderr


# --- wired into the engine --------------------------------------------------
#
# The unit tests above prove the ledger works; these prove it is actually
# CONNECTED. Both halves are load-bearing -- a ledger nobody calls is worth
# nothing, and the wiring is one import line and one call that a refactor of
# weather_maps could drop without any test above noticing.

@pytest.fixture(scope="module")
def wm():
    return pytest.importorskip("weather_maps")


def test_save_map_buf_drops_the_sidecar_beside_the_png(wm, tmp_path):
    """save_map_buf is the choke point every jet writer routes through, so the
    hook there is what gives the whole wm family its census for free."""
    import io
    sf.reset()
    with sf.layer("jet max hatching", lon=-97.0, lat=35.0):
        raise KeyError("u")
    out = tmp_path / "us_300jet_20260915.png"
    wm.save_map_buf(io.BytesIO(b"\x89PNG not really"), str(out))
    side = out.with_name(out.name + ".softfail.json")
    assert side.exists(), "a degraded figure saved without its sidecar"
    doc = json.loads(side.read_text())
    assert doc["degraded"] is True
    assert doc["lost"][0]["name"] == "jet max hatching"
    assert doc["lost"][0]["ctx"] == {"lon": -97.0, "lat": 35.0}
    assert sf.entries() == [], "the ledger did not reset for the next figure"


def test_a_clean_save_leaves_no_sidecar(wm, tmp_path):
    import io
    sf.reset()
    out = tmp_path / "clean.png"
    wm.save_map_buf(io.BytesIO(b"\x89PNG"), str(out))
    assert list(tmp_path.glob("*.softfail.json")) == []


def test_frames_rendered_in_a_fork_pool_are_counted(wm, tmp_path, monkeypatch):
    """render_hours draws hour 0 here and the rest in a fork Pool, whose
    workers leave through os._exit and never run the exit census. A fan that
    lost the jet hatching on every hour used to report '1 layer lost'."""
    import multiprocessing as mp
    if "fork" not in mp.get_all_start_methods():
        pytest.skip("the frame pool is fork-only")
    monkeypatch.setenv("FROSTBYTE_FRAME_WORKERS", "3")
    hours = [0, 3, 6, 9, 12, 15, 18]

    def set_hour(h):
        set_hour.h = h

    def dispatch():
        with sf.layer("jet max hatching", fhr=set_hour.h):
            raise KeyError("u")
        with open(os.path.join(wm.OUTPUT_DIR, f"f{set_hour.h:03d}.png"), "wb") as fh:
            fh.write(b"\x89PNG")

    made = wm.render_hours(hours, set_hour, dispatch,
                           lambda i: str(tmp_path / f".stage-{i:03d}"))
    assert sorted(made) == list(range(len(hours)))
    assert sf.totals()[sf.LAYER] == len(hours), sf.totals()
    assert sf.census() == "7 layers lost (jet max hatching)"


def test_the_writers_that_bypass_save_map_buf_attach_their_sidecar():
    """forecast_maps' jets and surface charts, the upper-air pipeline and the
    polar finish write their PNG themselves. Without their own attach() the
    jet layer that motivated this module left no sidecar anywhere."""
    import ast
    root = _fb_sources.ROOT

    def attaches(path, func):
        tree = ast.parse(open(_fb_sources.source(path[:-3]),
                              encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == func:
                return any(isinstance(c, ast.Call)
                           and isinstance(c.func, ast.Attribute)
                           and c.func.attr == "attach"
                           for c in ast.walk(node))
        raise AssertionError(f"{path} has no {func}()")

    for path, func in (("forecast_maps.py", "run_wind300"),
                       ("forecast_maps.py", "run_wind200"),
                       ("forecast_maps.py", "_fcst_save_surface"),
                       ("forecast_maps.py", "run_mslp"),
                       ("weather_maps.py", "run_upper_air_pipeline"),
                       ("weather_maps.py", "generate_surface_rh_map"),
                       ("weather_maps.py", "generate_surface_dewpoint_map"),
                       ("antarctica_polar.py", "_finish")):
        assert attaches(path, func), f"{path}:{func} saves a chart with no sidecar"


def test_hatch_jet_max_records_instead_of_vanishing(wm):
    """The failure from the field: a jet max that cannot be hatched logs a
    warning and returns None, and the run goes on to exit 0. It must now also
    leave a trace naming the layer and where it died."""
    sf.reset()
    assert wm.hatch_jet_max(None, None, None, None, -97.0, 35.0, [50, 60],
                            'white') is None      # unchanged: still soft
    lost = sf.entries()
    assert [e["name"] for e in lost] == ["jet max hatching"]
    assert lost[0]["ctx"] == {"lon": -97.0, "lat": 35.0}
    assert lost[0]["raised"].startswith("weather_maps.py:")
    assert sf.degraded()


# --- the sweep holds -------------------------------------------------------

def test_no_layer_drawing_catch_swallows_in_silence():
    """The invariant the sweep established, stated so it cannot quietly rot.

    A broad handler whose try block draws a map layer and whose body is nothing
    but `pass` is a layer that can go missing with no trace anywhere -- not in
    the log, not in the sidecar, not in the exit status. 137 of those were
    converted to fb_softfail.note_current(); this fails if a new one appears.

    It deliberately does NOT object to broad handlers in general (there are
    ~7,000, and most are right). Only to the ones that draw and say nothing.
    """
    import ast
    import subprocess

    DRAW = {'contourf', 'contour', 'barbs', 'quiver', 'pcolormesh', 'imshow',
            'streamplot', 'add_feature', 'clabel', 'fill_between', 'scatter',
            'pcolor', 'tricontourf', 'tripcolor'}
    root = _fb_sources.ROOT
    listed = subprocess.check_output(['git', 'ls-files', '*.py'], text=True,
                                     cwd=root).split('\n')
    offenders = []
    for rel in listed:
        if not rel or os.path.basename(rel).startswith('test_'):
            continue
        path = os.path.join(root, rel)
        try:
            tree = ast.parse(open(path, encoding='utf-8', errors='replace').read())
        except Exception:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try):
                continue
            calls = {c.func.attr
                     for c in ast.walk(ast.Module(body=node.body, type_ignores=[]))
                     if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)}
            if not calls & DRAW:
                continue
            for h in node.handlers:
                t = h.type
                broad = t is None or (isinstance(t, ast.Name)
                                      and t.id in ('Exception', 'BaseException'))
                if not broad:
                    continue
                if all(isinstance(s, ast.Pass) for s in h.body):
                    offenders.append(f"{rel}:{h.lineno}")

    assert not offenders, (
        "these handlers swallow a failed map layer without recording it -- the "
        "chart saves, the run exits 0, and nothing anywhere says the layer is "
        "missing. Replace the `pass` with fb_softfail.note_current('<layer>') "
        "(or note_cosmetic_current if a reader would not miss it):\n  "
        + "\n  ".join(offenders[:40])
        + (f"\n  ... and {len(offenders) - 40} more" if len(offenders) > 40 else "")
    )

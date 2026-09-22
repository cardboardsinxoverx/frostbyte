"""The round POLAR disc engines (antarctica_polar.py, arctic_polar.py) as fan engines.

Since polar regions open on the circumpolar chart, the forecast card and the
fan rota run these two engines, and four things about them were wrong:

* Hours and runs. NCSS answers a time it doesn't carry with the nearest one
  it does, and the engines never read back what came. A 1-hour step drew
  F000's fields titled F001; a run still posting served its last hour under
  later labels. Every fetch also re-read latest.xml, so a cycle posting
  mid-animation moved later frames onto the new run under the old run's
  title and ANIM_RUN. Now: hours snap to the 3-hourly ladder up front, every
  fetch opens the resolved run's own catalog, and a reply from another hour
  or another run is refused.
* Two --animate runs of one product (the rota's piece and a person's
  Generate) shared the day folder, and each run's mtime collector swept up
  the other's PNGs: jumbled unlabeled loops, pieces announcing no frames.
  Now each hour renders into a private staging folder inside its own run's
  frames folder.
* Each frame was COPIED out of the day folder, leaving a 3 MB duplicate still
  behind it. Now it is moved, as forecast_maps does.
* A run that drew nothing exited 0, so a THREDDS outage read as success.

The engine subprocesses here run the real main() offline: the run resolver
and the product renderer are stand-ins (the renderer paints its hour into the
pixels so each frame can be checked against the hour it is announced as).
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
import re
import subprocess
import sys
import textwrap
import time
from datetime import datetime, timezone

import numpy as np
import pytest
from PIL import Image

ROOT = _fb_sources.ROOT
ENGINES = [("antarctica_polar", "antarctica_weather_maps", "ant_polar_"),
           ("arctic_polar", "arctic_weather_maps", "arc_polar_")]
RUN = datetime(2026, 9, 16, 18, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# hours, replies and the run pin (in process, no network)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("engine,adapter,prefix", ENGINES)
def test_hours_snap_to_the_three_hour_ladder(engine, adapter, prefix):
    import importlib
    mod = importlib.import_module(engine)
    assert mod._gfs_hours(list(range(0, 13))) == [0, 3, 6, 9, 12]
    assert mod._gfs_hours([0, 6, 12]) == [0, 6, 12]
    assert mod._gfs_hours([383, 384]) == [384]


def _reply(tmp_path, valid_hours_after_run, ref=RUN):
    """An NCSS-shaped netCDF reply: time1 + reftime in 'Hour since' units."""
    import netCDF4
    path = tmp_path / f"reply_{valid_hours_after_run}_{ref:%H}.nc"
    ds = netCDF4.Dataset(str(path), "w")
    ds.createDimension("time1", 1)
    units = f"Hour since {RUN:%Y-%m-%dT%H:%M:%SZ}"
    t = ds.createVariable("time1", "f8", ("time1",))
    t.units = units
    t[:] = [valid_hours_after_run]
    r = ds.createVariable("reftime", "f8", ())
    r.units = units
    r.assignValue((ref - RUN).total_seconds() / 3600.0)
    ds.createDimension("latitude", 2)
    ds.createDimension("longitude", 3)
    lat = ds.createVariable("latitude", "f4", ("latitude",))
    lat[:] = [-80.0, -79.75]
    lon = ds.createVariable("longitude", "f4", ("longitude",))
    lon[:] = [0.0, 0.25, 0.5]
    for name in ("Geopotential_height_isobaric", "u-component_of_wind_isobaric",
                 "v-component_of_wind_isobaric", "Pressure_reduced_to_MSL_msl"):
        v = ds.createVariable(name, "f4", ("time1", "latitude", "longitude"))
        v[:] = np.full((1, 2, 3), 5500.0 if name.startswith("Geo") else 100000.0)
    ds.close()
    return netCDF4.Dataset(str(path))


class _FakeQuery:
    def __getattr__(self, name):
        return lambda *a, **k: self


class _FakeNCSS:
    def __init__(self, reply):
        self.reply = reply

    def query(self):
        return _FakeQuery()

    def get_data(self, q):
        return self.reply


class _FakeDataset:
    def __init__(self, reply):
        self.reply = reply

    def subset(self):
        return _FakeNCSS(self.reply)


@pytest.fixture
def pinned(monkeypatch):
    """An engine module with its run resolved offline, and a record of which
    catalog each fetch opened."""
    import importlib
    import weather_maps as wm

    def make(engine, adapter, reply):
        mod = importlib.import_module(engine)
        ad = importlib.import_module(adapter)
        opened = []
        name = f"GFS_Global_0p25deg_{RUN:%Y%m%d_%H%M}.grib2"

        class _Cat:
            def __init__(self, url):
                self.datasets = [type("D", (), {"name": name})()]

        monkeypatch.setattr(mod, "TDSCatalog", _Cat)
        monkeypatch.setattr(ad, "RUN_DT", None)
        monkeypatch.setattr(mod, "_RUN_CAT", None)
        monkeypatch.setattr(ad, "REQUEST_GAP_S", 0.0)
        monkeypatch.setattr(wm, "latest_dataset",
                            lambda url: opened.append(url) or _FakeDataset(reply))
        monkeypatch.setattr(wm, "icon_polar_upper", lambda out, *a, **k: out)
        mod._CACHE.clear()
        mod._resolve_run()
        return mod, ad, opened
    return make


@pytest.mark.parametrize("engine,adapter,prefix", ENGINES)
def test_every_fetch_opens_the_resolved_runs_own_catalog(engine, adapter, prefix,
                                                         pinned, tmp_path):
    mod, ad, opened = pinned(engine, adapter, _reply(tmp_path, 3))
    assert ad.RUN_DT == RUN
    lat = -50.0 if engine.startswith("antarctica") else 50.0
    got = mod._fetch_isobaric(lat, 50000, datetime(2026, 9, 16, 21, tzinfo=timezone.utc))
    assert got is not None
    assert opened == [mod.GFS_CATALOG.replace(
        "latest.xml", "GFS_Global_0p25deg_20260916_1800.grib2/catalog.xml")], opened


@pytest.mark.parametrize("engine,adapter,prefix", ENGINES)
def test_a_reply_for_another_hour_is_refused(engine, adapter, prefix, pinned, tmp_path):
    """Asked for 19Z (F001), NCSS served 18Z (F000): measured on the live
    server 2026-09-17. The frame must not be drawn under the 19Z label."""
    mod, _ad, _opened = pinned(engine, adapter, _reply(tmp_path, 0))
    lat = -50.0 if engine.startswith("antarctica") else 50.0
    with pytest.raises(RuntimeError, match="no field valid 16 Sep 21Z"):
        mod._fetch_isobaric(lat, 50000, datetime(2026, 9, 16, 21, tzinfo=timezone.utc))
    with pytest.raises(RuntimeError, match="no field valid"):
        mod._fetch_surface(lat, datetime(2026, 9, 16, 21, tzinfo=timezone.utc))


@pytest.mark.parametrize("engine,adapter,prefix", ENGINES)
def test_a_reply_from_another_run_is_refused(engine, adapter, prefix, pinned, tmp_path):
    later = datetime(2026, 9, 17, 0, tzinfo=timezone.utc)
    mod, _ad, _opened = pinned(engine, adapter, _reply(tmp_path, 9, ref=later))
    lat = -50.0 if engine.startswith("antarctica") else 50.0
    with pytest.raises(RuntimeError, match="17 Sep 00Z GFS run"):
        mod._fetch_isobaric(lat, 50000, datetime(2026, 9, 17, 3, tzinfo=timezone.utc))


# ---------------------------------------------------------------------------
# the real main() in a subprocess: staging, move, exit status
# ---------------------------------------------------------------------------
_DRIVER = textwrap.dedent("""
    import os, sys, time
    from datetime import datetime, timezone
    sys.path.insert(0, {root!r})
    import importlib
    from PIL import Image
    mod = importlib.import_module({engine!r})
    ad = importlib.import_module({adapter!r})
    import weather_maps as wm
    RUN = datetime(2026, 9, 16, 18, tzinfo=timezone.utc)

    def resolve():
        ad.RUN_DT = RUN

    mod._resolve_run = resolve          # the engine's own resolver (new code)
    ad._resolve_run = resolve           # ...and the adapter's (old code)
    mode = os.environ["STUB_MODE"]

    def product(lat, lon0, valid_dt):
        time.sleep(float(os.environ.get("STUB_SLEEP", "0")))
        if mode == "fail":
            raise RuntimeError("THREDDS is down")
        h = mod._FHR
        out = os.path.join(wm.OUTPUT_DIR, {prefix!r} + os.environ["STUB_PRODUCT"]
                           + (f"_f{{h:03d}}" if h > 0 else "")
                           + f"_{{valid_dt:%Y%m%d_%H%MZ}}.png")
        Image.new("RGB", (32, 32), (h, 7, 7)).save(out)
        getattr(mod, "_SAVED", []).append(out)
        print(f"✅ Saved: {{out}}", flush=True)

    mod.PRODUCTS[os.environ["STUB_PRODUCT"]] = product
    sys.argv = [mod.__file__] + sys.argv[1:]
    mod.main()
""")


def _engine(tmp_path, engine, adapter, prefix, args, mode="ok", sleep=0.0,
            output=None, product="jet300"):
    driver = tmp_path / f"drive_{engine}.py"
    if not driver.exists():
        driver.write_text(_DRIVER.format(root=ROOT, engine=engine, adapter=adapter,
                                         prefix=prefix))
    env = dict(os.environ, STUB_MODE=mode, STUB_SLEEP=str(sleep), STUB_PRODUCT=product,
               FROSTBYTE_OUTPUT=str(output or tmp_path / "output"),
               FROSTBYTE_CACHE=str(tmp_path / "cache"),
               FB_NO_MP4="1", QT_QPA_PLATFORM="offscreen", FROSTBYTE_NO_CGROUP="1")
    return subprocess.Popen([sys.executable, str(driver)] + args, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)


def _frames(out):
    lines = out.splitlines()
    ann = [tuple(m.groups()) for m in
           (re.match(r"ANIM_FRAME (\d+) (\d+) (.+)$", ln) for ln in lines) if m]
    fdir = next((ln.split(" ", 1)[1] for ln in lines if ln.startswith("ANIM_FRAMES_DIR ")), None)
    return [(int(i), int(h), p) for i, h, p in ann], fdir


def _hour_in(path):
    return Image.open(path).getpixel((0, 0))[0]


@pytest.mark.parametrize("engine,adapter,prefix", ENGINES)
def test_two_runs_of_one_product_keep_their_own_frames(engine, adapter, prefix, tmp_path):
    """The rota's piece (F036-F045) and a person's Generate (F000-F009) of the
    same product, one second apart, into the same output tree."""
    shared = tmp_path / "output"
    rota = _engine(tmp_path, engine, adapter, prefix,
                   ["jet300", "--fhr", "36-45/3", "--animate"], sleep=1.5, output=shared)
    time.sleep(1.0)
    user = _engine(tmp_path, engine, adapter, prefix,
                   ["jet300", "--fhr", "0-9/3", "--animate"], sleep=1.5, output=shared)
    outs = {}
    for name, proc in (("rota", rota), ("user", user)):
        out, _ = proc.communicate(timeout=240)
        assert proc.returncode == 0, out[-2000:]
        outs[name] = out
    for name, want in (("rota", [36, 39, 42, 45]), ("user", [0, 3, 6, 9])):
        ann, fdir = _frames(outs[name])
        assert [h for _i, h, _p in ann] == want, f"{name}: announced {ann}"
        assert "ANIM_RUN 2026091618" in outs[name]
        for _i, h, path in ann:
            assert os.path.dirname(path) == fdir
            assert _hour_in(path) == h, f"{name}: {os.path.basename(path)} shows F{_hour_in(path):03d}, announced F{h:03d}"
        pngs = sorted(fn for fn in os.listdir(fdir) if fn.endswith(".png"))
        assert pngs == [f"frame_{k:03d}.png" for k in range(4)], f"{name}: {pngs}"
        leftovers = [fn for fn in os.listdir(fdir) if fn.startswith(".stage")]
        assert leftovers == [], leftovers
    day = os.path.dirname(_frames(outs["user"])[1])
    stills = [fn for fn in os.listdir(day) if fn.startswith(prefix)]
    assert stills == [], f"duplicate stills left beside the frames: {stills}"


@pytest.mark.parametrize("engine,adapter,prefix", ENGINES)
def test_a_one_hour_step_draws_only_hours_gfs_posts(engine, adapter, prefix, tmp_path):
    proc = _engine(tmp_path, engine, adapter, prefix, ["z500", "--fhr", "0-6/1", "--animate"],
                   product="z500")
    out, _ = proc.communicate(timeout=180)
    assert proc.returncode == 0, out[-2000:]
    ann, _fdir = _frames(out)
    assert [h for _i, h, _p in ann] == [0, 3, 6], ann


@pytest.mark.parametrize("engine,adapter,prefix", ENGINES)
def test_nothing_drawn_is_not_success(engine, adapter, prefix, tmp_path):
    still = _engine(tmp_path, engine, adapter, prefix, ["z500", "--fhr", "24"],
                    mode="fail", product="z500")
    loop = _engine(tmp_path, engine, adapter, prefix, ["z500", "--fhr", "0-12/6", "--animate"],
                   mode="fail", product="z500")
    ok = _engine(tmp_path, engine, adapter, prefix, ["z500", "--fhr", "24"], product="z500")
    for proc, want in ((still, 1), (loop, 1), (ok, 0)):
        out, _ = proc.communicate(timeout=180)
        assert proc.returncode == want, out[-2000:]

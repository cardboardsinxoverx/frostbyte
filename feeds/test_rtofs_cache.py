"""A shared RTOFS cache is only ever a whole file -- in EVERY copy of the fetch.

WHAT THIS PINS. An RTOFS surface file is 100-200 MB, and it is cached under one
name that several products read: every reader trusts any copy over 10 MB and
under 12 hours old, so a download streamed straight into that name IS the file
the next reader opens, and a truncated one stuck for the next 12 hours.

There are TWO of those files, and the same pasted fetch writes both:

  * cache/rtofs_today.nc -- tropical_core (the basin trackers, and
    tropical_wpac through it), atl_sst_currents (the Atlantic, East Pacific and
    West Pacific "SST & currents" charts, which the tropical auto-build's `sst`
    row runs) and weather_maps. The fix landed in tropical_core alone, so the
    race stayed live from the other two: the auto-build's tracker beside a
    person's chart.
  * cache/state_maps/rtofs_today.nc -- all twenty-four state surface maps
    (fetch_ncom_data), one copy each, ported from sc_wx.py. A batch run or two
    Generates are two of them at once.

Each group gets the same three scenarios, plus a census so a copy cannot be
added -- or ported -- without the rule.

Nothing here reaches the network: a stand-in requests.Session answers the HEAD
and streams a body of its own. The state maps are never imported either (that
pulls in cartopy and the radar stack); their one function is compiled straight
out of each file's source, the way test_state_map_family does it.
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
import importlib
import os
import types

import pytest

# Every module with its own RTOFS fetch. tropical_wpac is deliberately absent:
# it imports tropical_core's (test_tropical_core pins that).
MODULES = ("tropical_core", "atl_sst_currents", "weather_maps")

EXTENT = [-80, -60, 20, 30]          # a stretch of the Atlantic; any box will do

# Kept small on purpose. What is under test is which PATH bytes are written to,
# not how many: a realistic 200 MB body would be written twelve times over (the
# fetch tries four filenames across three days) for the same answer.
TOTAL, SENT = 1_000_000, 600_000


class _ShortSession:
    """HEAD says TOTAL bytes are coming; GET delivers SENT of them and stops."""

    headers = {}

    def head(self, url, timeout=None):
        return types.SimpleNamespace(status_code=200,
                                     headers={"Content-Length": str(TOTAL)})

    def get(self, url, stream=False, timeout=None):
        body = b"x" * SENT
        return types.SimpleNamespace(
            status_code=200,
            iter_content=lambda chunk_size=8192: iter(
                [body[i:i + chunk_size] for i in range(0, len(body), chunk_size)]))


class _RacingSession:
    """Another product finishes its own download while this one is starting,
    and then this one's connection drops."""

    headers = {}

    def __init__(self, path):
        self.path = path

    def head(self, url, timeout=None):
        return types.SimpleNamespace(status_code=200,
                                     headers={"Content-Length": str(TOTAL)})

    def get(self, url, stream=False, timeout=None):
        with open(self.path, "wb") as fh:
            fh.write(b"netcdf-ish" * 100)
        raise OSError("connection reset by peer")


@pytest.fixture(params=MODULES)
def rtofs(request, monkeypatch, tmp_path):
    """(module, the shared cache path) with the cache in a throwaway folder."""
    mod = importlib.import_module(request.param)
    monkeypatch.setattr(mod.fb_paths, "CACHE_DIR", str(tmp_path))
    return mod, os.path.join(str(tmp_path), "rtofs_today.nc")


def _parts(path):
    d = os.path.dirname(path)
    return [f for f in os.listdir(d) if f.endswith(".part")]


def test_a_short_download_never_lands_in_the_shared_cache(rtofs, monkeypatch):
    mod, path = rtofs
    monkeypatch.setattr(mod.requests, "Session", lambda: _ShortSession())
    assert mod.fetch_ocean_currents(EXTENT) == (None,) * 6
    assert not os.path.exists(path), "a truncated download was left as the cache"
    assert not _parts(path), "the part file was left behind"


def test_a_cached_file_that_will_not_open_is_thrown_away(rtofs):
    """A corrupt file big enough and new enough to be trusted was read, failed,
    and stayed -- so every product sharing the cache lost SST and currents for
    the next twelve hours."""
    mod, path = rtofs
    with open(path, "wb") as fh:
        fh.truncate(11_000_000)                # fresh, over 10 MB, not netCDF
    assert mod.fetch_ocean_currents(EXTENT) == (None,) * 6
    assert not os.path.exists(path)


def test_a_failed_download_leaves_another_process_copy_alone(rtofs, monkeypatch):
    """The cache is shared, so a download that fails may only take its own
    part file with it: deleting the path took a whole file another product had
    just finished (or was reading) with it."""
    mod, path = rtofs
    monkeypatch.setattr(mod.requests, "Session",
                        lambda: _RacingSession(path))
    mod.fetch_ocean_currents(EXTENT)
    assert os.path.exists(path), \
        "a failed download deleted the copy another process had put there"
    assert not _parts(path)


# How a module writing the trackers' shared file names it. The 24 state surface
# maps carry the same fetch against a file of their OWN
# (cache/state_maps/rtofs_today.nc, `cache_folder` there), so they are not part
# of this family and are not counted here.
_SHARED_PATH = 'os.path.join(cache_dir, "rtofs_today.nc")'


def test_every_writer_of_the_shared_cache_moves_a_whole_file_into_place():
    """The census the checks above cannot do: a fourth copy of this fetch has to
    keep the same rule, and a copy is made by pasting, not by importing."""
    here = _fb_sources.ROOT
    found, offenders = [], []
    candidates = []
    for folder in _fb_sources.FOLDERS:
        candidates += glob.glob(os.path.join(here, folder, "*.py"))
    for path in sorted(candidates):
        name = os.path.basename(path)
        if name.startswith("test_"):
            continue
        with open(path, encoding="utf-8", errors="replace") as fh:
            src = fh.read()
        if _SHARED_PATH not in src:
            continue
        found.append(name)
        if "with open(temp_file, 'wb')" in src or 'with open(temp_file, "wb")' in src:
            offenders.append(f"{name} streams the download into the shared path")
        elif "os.replace(part_file, temp_file)" not in src:
            offenders.append(f"{name} never moves a finished part file into place")
    assert sorted(found) == sorted(m + ".py" for m in MODULES), found
    assert not offenders, "; ".join(offenders)


# ---------------------------------------------------------------------------
# The state surface maps' own copy of the same file
# ---------------------------------------------------------------------------
HERE = _fb_sources.ROOT
STATE_DIR = os.path.join(HERE, "state_maps")
# Georgia's live surface map is ga_wx_old.py; the other 23 are <ab>_wx.py.
STATE_MAPS = sorted(
    [os.path.basename(p) for p in glob.glob(os.path.join(STATE_DIR, "??_wx.py"))]
    + ["ga_wx_old.py"])


def _state_fetch(fname, cache_dir, session=None):
    """`fname`'s fetch_ncom_data, compiled out of its source with a namespace
    of its own: the state's CACHE_DIR pointed at `cache_dir`, and requests
    answered by `session`. Importing the module instead would pull in cartopy,
    the radar stack and a module-level fetch."""
    import logging
    from datetime import datetime, timedelta, timezone

    import numpy as np

    with open(os.path.join(STATE_DIR, fname), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    fn = next(n for n in tree.body
              if isinstance(n, ast.FunctionDef) and n.name == "fetch_ncom_data")
    ns = {"os": os, "logging": logging, "np": np, "datetime": datetime,
          "timedelta": timedelta, "timezone": timezone,
          "CACHE_DIR": str(cache_dir),
          "requests": types.SimpleNamespace(Session=lambda: session)}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), fname, "exec"), ns)
    return ns["fetch_ncom_data"]


def test_the_whole_state_family_is_here():
    # If this count drops, a file was renamed and the checks below quietly
    # stopped covering it.
    assert len(STATE_MAPS) == 24, STATE_MAPS


@pytest.mark.parametrize("fname", STATE_MAPS)
def test_a_state_maps_short_download_never_lands_in_the_cache(fname, tmp_path):
    fetch = _state_fetch(fname, tmp_path, _ShortSession())
    path = os.path.join(str(tmp_path), "rtofs_today.nc")
    assert fetch(EXTENT) == (None,) * 6
    assert not os.path.exists(path), "a truncated download was left as the cache"
    assert not _parts(path), "the part file was left behind"


@pytest.mark.parametrize("fname", STATE_MAPS)
def test_a_state_maps_cached_file_that_will_not_open_goes(fname, tmp_path):
    path = os.path.join(str(tmp_path), "rtofs_today.nc")
    with open(path, "wb") as fh:
        fh.truncate(11_000_000)                # fresh, over 10 MB, not netCDF
    assert _state_fetch(fname, tmp_path)(EXTENT) == (None,) * 6
    assert not os.path.exists(path)


@pytest.mark.parametrize("fname", STATE_MAPS)
def test_a_state_maps_failed_download_leaves_the_other_maps_copy(fname, tmp_path):
    path = os.path.join(str(tmp_path), "rtofs_today.nc")
    _state_fetch(fname, tmp_path, _RacingSession(path))(EXTENT)
    assert os.path.exists(path), \
        "a failed download deleted the copy another state map had put there"
    assert not _parts(path)


def test_every_state_map_moves_a_whole_file_into_place():
    """The census over the family: one fix here is really twenty-four, and the
    way one goes missing is a state quietly keeping the old code. sc_wx.py is
    also scripts/state_port's template, so its copy is what the next state
    ported inherits."""
    offenders = []
    for fname in STATE_MAPS:
        with open(os.path.join(STATE_DIR, fname), encoding="utf-8") as fh:
            src = fh.read()
        if "rtofs_today.nc" not in src:
            offenders.append(f"{fname} has no RTOFS fetch to check")
        elif "with open(temp_file, 'wb')" in src:
            offenders.append(f"{fname} streams the download into the shared path")
        elif "os.replace(part_file, temp_file)" not in src:
            offenders.append(f"{fname} never moves a finished part file into place")
    assert not offenders, "; ".join(offenders)


# ---------------------------------------------------------------------------
# ...and the file that DOES land is the one the reader wanted
# ---------------------------------------------------------------------------
def _rtofs_bytes(tmp_path):
    """A tiny but real RTOFS-shaped netCDF: the variable names the fetches look
    for, over the box EXTENT asks about. The checks above only ever prove what
    does NOT land, and the move into place is the step they cannot see."""
    import netCDF4 as nc
    import numpy as np

    path = os.path.join(str(tmp_path), "seed.nc")
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("lat", 40)
        ds.createDimension("lon", 60)
        lat = ds.createVariable("lat", "f4", ("lat",))
        lon = ds.createVariable("lon", "f4", ("lon",))
        lat[:] = np.linspace(10.0, 40.0, 40)
        lon[:] = np.linspace(260.0, 320.0, 60)          # 0-360, as RTOFS posts
        for name, value in (("sst", 28.0), ("water_u", 0.4),
                            ("water_v", -0.2), ("salinity", 36.0)):
            var = ds.createVariable(name, "f4", ("lat", "lon"))
            var[:] = np.full((40, 60), value, dtype="f4")
    with open(path, "rb") as fh:
        blob = fh.read()
    os.remove(path)
    return blob


class _WholeSession:
    """Serves `blob` complete, with a Content-Length that matches it."""

    headers = {}

    def __init__(self, blob):
        self.blob = blob

    def head(self, url, timeout=None):
        return types.SimpleNamespace(
            status_code=200, headers={"Content-Length": str(len(self.blob))})

    def get(self, url, stream=False, timeout=None):
        return types.SimpleNamespace(
            status_code=200,
            iter_content=lambda chunk_size=8192: iter(
                [self.blob[i:i + chunk_size]
                 for i in range(0, len(self.blob), chunk_size)]))


def test_a_whole_download_lands_and_reads(rtofs, monkeypatch, tmp_path):
    mod, path = rtofs
    blob = _rtofs_bytes(tmp_path)
    monkeypatch.setattr(mod.requests, "Session", lambda: _WholeSession(blob))
    lats, lons, temp, u, v, _sal = mod.fetch_ocean_currents(EXTENT)
    assert lats is not None and temp is not None
    assert os.path.getsize(path) == len(blob)      # the whole file, in place
    assert not _parts(path)


@pytest.mark.parametrize("fname", ["sc_wx.py", "ga_wx_old.py", "tx_wx.py"])
def test_a_state_maps_whole_download_lands_and_reads(fname, tmp_path):
    """Three of the twenty-four: the copies are byte-identical (the census
    above is what holds that), and one real netCDF per file is not free."""
    blob = _rtofs_bytes(tmp_path)
    fetch = _state_fetch(fname, tmp_path, _WholeSession(blob))
    lats, lons, temp, u, v, _sal = fetch(EXTENT)
    path = os.path.join(str(tmp_path), "rtofs_today.nc")
    assert lats is not None and temp is not None
    assert os.path.getsize(path) == len(blob)
    assert not _parts(path)

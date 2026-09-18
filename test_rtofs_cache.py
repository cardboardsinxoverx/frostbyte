"""The shared RTOFS cache is only ever a whole file -- in EVERY copy of the fetch.

WHAT THIS PINS. cache/rtofs_today.nc holds one 100-200 MB RTOFS surface file,
and three modules download it: tropical_core (the basin trackers, and
tropical_wpac through it), atl_sst_currents (the Atlantic, East Pacific and
West Pacific "SST & currents" products, which the tropical auto-build's `sst`
row runs) and weather_maps. Every reader trusts any copy over 10 MB and under
12 hours old, so a download streamed straight into that path IS the file a
concurrent reader opens -- the auto-build's tracker beside a person's chart --
and a truncated one stuck for the next 12 hours.

The fix for that landed in tropical_core alone, so the same race stayed live
from the other two. These checks run the same three scenarios against each
copy, plus a census over the tree so a fourth copy cannot arrive without one.

They never reach the network: a stand-in requests.Session answers the HEAD and
streams a body of its own.
"""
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
    here = os.path.dirname(os.path.abspath(__file__))
    found, offenders = [], []
    for path in sorted(glob.glob(os.path.join(here, "*.py"))):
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

"""fb_ncss_cache: the analysis engines' model reads, kept on disk.

No network: siphon's catalog and NCSS client are stood in for, and the cache
root is a scratch folder (the module refuses the real one under pytest)."""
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
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import fb_fcst_cache
import fb_ncss_cache as nc


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_fcst_cache, "CACHE_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", False)
    monkeypatch.setattr(nc, "FORCE_IN_TESTS", True)
    nc.REQUESTS.clear()
    return tmp_path


def _reply(valid, shape=(3, 4)):
    """Bytes of a small netCDF4 reply valid at `valid`."""
    import netCDF4
    ds = netCDF4.Dataset("reply.nc", "w", memory=1024)
    ds.createDimension("time", 1)
    ds.createDimension("y", shape[0])
    ds.createDimension("x", shape[1])
    t = ds.createVariable("time", "f8", ("time",))
    t.units = "Hour since 2026-09-20T00:00:00Z"
    t[:] = [(valid - datetime(2026, 9, 20, tzinfo=timezone.utc))
            .total_seconds() / 3600.0]
    v = ds.createVariable("Temperature_isobaric", "f4", ("time", "y", "x"))
    v[:] = np.arange(shape[0] * shape[1], dtype="f4").reshape((1,) + shape)
    return bytes(ds.close())


class _Resp:
    def __init__(self, content):
        self.content = content


class _FakeNCSS:
    made = 0

    def __init__(self, url, replies):
        type(self).made += 1
        self.url, self.variables = url, {"Temperature_isobaric"}
        self.unit_handler = None
        self._replies, self.asked = replies, []

    def get_query(self, query):
        self.asked.append(query)
        return _Resp(self._replies.pop(0))


def _owner(monkeypatch, replies, name="RR_CONUS_13km_20260920_1300.grib2"):
    """A LatestDataset whose catalog and NCSS client are stand-ins."""
    import siphon.catalog
    import siphon.ncss

    class _DS:
        ncss_service_names = ("NetcdfSubset",)
        access_urls = {"NetcdfSubset": "https://example.invalid/ncss/" + name}

        def __str__(self):
            return name

    class _Cat:
        opened = 0

        def __init__(self, url):
            type(self).opened += 1
            self.datasets = [_DS()]

    clients = []

    def make(url):
        clients.append(_FakeNCSS(url, replies))
        return clients[-1]

    monkeypatch.setattr(siphon.catalog, "TDSCatalog", _Cat)
    monkeypatch.setattr(siphon.ncss, "NCSS", make)
    return _Cat, clients


def _query(ncss, level=50000, when=None):
    q = ncss.query()
    q.lonlat_box(north=55, south=15, east=-60, west=-130)
    q.accept("netcdf4")
    q.variables("Temperature_isobaric", "u-component_of_wind_isobaric",
                "Geopotential_height_isobaric")
    q.vertical_level([level])
    if when is not None:
        q.time(when)
    return q


def test_the_real_cache_is_never_touched_under_pytest(monkeypatch):
    """A memo left by one test run would answer the next run's stubbed
    network, so the module is off under pytest unless a test opts in."""
    monkeypatch.setattr(nc, "FORCE_IN_TESTS", False)
    assert os.environ.get("PYTEST_CURRENT_TEST")
    assert nc.enabled() is False
    assert nc.memo_get("anything", 60.0) is None


def test_hour_bucket_is_the_nearest_hour():
    at = lambda h, m: datetime(2026, 9, 20, h, m, tzinfo=timezone.utc)  # noqa: E731
    assert nc.hour_bucket(at(13, 29)) == "2026092013"
    assert nc.hour_bucket(at(13, 31)) == "2026092014"
    assert nc.hour_bucket(at(23, 45)) == "2026092100"


def test_second_open_asks_the_network_nothing(scratch, monkeypatch):
    now = datetime.now(timezone.utc)
    valid = (now + timedelta(minutes=30)).replace(minute=0, second=0,
                                                  microsecond=0)
    cat, clients = _owner(monkeypatch, [_reply(valid)])
    url = "https://example.invalid/RAP/latest.xml"

    ds = nc.latest_dataset(url)
    assert str(ds) == ds.name == "RR_CONUS_13km_20260920_1300.grib2"
    ncss = ds.subset()
    assert "Temperature_isobaric" in ncss.variables
    data = ncss.get_data(_query(ncss))
    assert data.variables["Temperature_isobaric"].shape == (1, 3, 4)
    assert [r[0] for r in nc.REQUESTS] == ["latest", "dataset", "data"]

    # ...and again, as the next chart's process would: nothing is asked.
    nc.REQUESTS.clear()
    ds2 = nc.latest_dataset(url)
    ncss2 = ds2.subset()
    assert "Temperature_isobaric" in ncss2.variables
    again = ncss2.get_data(_query(ncss2))
    assert nc.REQUESTS == []
    assert cat.opened == 1 and len(clients) == 1
    np.testing.assert_array_equal(
        again.variables["Temperature_isobaric"][:],
        data.variables["Temperature_isobaric"][:])


def test_the_key_does_not_depend_on_set_order(scratch, monkeypatch):
    """siphon keeps a query's variables in a SET, so str(query) orders them
    differently in every process. A key made of that string is one only the
    process that wrote it can find -- which is what the first version did."""
    _owner(monkeypatch, [])
    ncss = nc.latest_dataset("https://example.invalid/x/latest.xml").subset()
    a = _query(ncss)
    b = ncss.query()
    b.vertical_level([50000])
    b.variables("Geopotential_height_isobaric")
    b.accept("netcdf4")
    b.variables("u-component_of_wind_isobaric", "Temperature_isobaric")
    b.lonlat_box(north=55, south=15, east=-60, west=-130)
    assert ncss._key(a)[0] == ncss._key(b)[0]
    assert ncss._key(a)[0] != ncss._key(_query(ncss, level=85000))[0]


def test_a_reply_for_the_wrong_hour_is_only_believed_briefly(scratch,
                                                              monkeypatch):
    """NCSS answers an hour it does not have with the nearest one. A run
    still posting says 12Z when asked for 13Z; keeping that for good would
    pin the chart to it after 13Z had posted."""
    now = datetime.now(timezone.utc)
    want = (now + timedelta(minutes=30)).replace(minute=0, second=0,
                                                 microsecond=0)
    stale = _reply(want - timedelta(hours=2))
    right = _reply(want)
    _owner(monkeypatch, [stale, right])
    ncss = nc.latest_dataset("https://example.invalid/y/latest.xml").subset()
    ncss.get_data(_query(ncss))
    assert [r[0] for r in nc.REQUESTS].count("data") == 1
    ncss.get_data(_query(ncss))              # young: still believed
    assert [r[0] for r in nc.REQUESTS].count("data") == 1

    monkeypatch.setattr(nc, "NEAR_MISS_TTL_S", 0.0)
    got = ncss.get_data(_query(ncss))        # old enough: asked again
    assert [r[0] for r in nc.REQUESTS].count("data") == 2
    assert nc.reply_valid_times(got) == [want]
    monkeypatch.setattr(nc, "NEAR_MISS_TTL_S", 0.0)
    ncss.get_data(_query(ncss))              # the right hour is kept for good
    assert [r[0] for r in nc.REQUESTS].count("data") == 2


def test_a_near_miss_past_its_belief_asks_the_servers_clock_before_its_bytes(
        scratch, monkeypatch):
    """Ten minutes on, the kept 20Z reply is still the nearest hour the
    server has until the 21Z analysis posts. Its dataset description says
    so in a few KB; the reply is 54 MB (RTMA, 2026-10-01). So the clock is
    asked first, and the bytes only once it has moved on."""
    now = datetime.now(timezone.utc)
    want = (now + timedelta(minutes=30)).replace(minute=0, second=0,
                                                 microsecond=0)
    held = want - timedelta(hours=2)
    stale = _reply(held)
    right = _reply(want)
    _cat, clients = _owner(monkeypatch, [stale, right])
    ncss = nc.latest_dataset("https://example.invalid/y/latest.xml").subset()
    ncss.get_data(_query(ncss))
    assert [r[0] for r in nc.REQUESTS].count("data") == 1

    class _Meta:
        time_span = {"begin": "2026-01-01T00:00:00Z",
                     "end": held.strftime("%Y-%m-%dT%H:%M:%SZ")}
    for c in clients:
        c.metadata = _Meta()
    monkeypatch.setattr(_FakeNCSS, "metadata", _Meta(), raising=False)
    monkeypatch.setattr(nc, "NEAR_MISS_TTL_S", 0.0)
    got = ncss.get_data(_query(ncss))          # the clock says: nothing newer
    assert [r[0] for r in nc.REQUESTS].count("data") == 1
    assert nc.reply_valid_times(got) == [held]

    _Meta.time_span = {"begin": "2026-01-01T00:00:00Z",
                       "end": want.strftime("%Y-%m-%dT%H:%M:%SZ")}
    got = ncss.get_data(_query(ncss))          # it moved on: asked again
    assert [r[0] for r in nc.REQUESTS].count("data") == 2
    assert nc.reply_valid_times(got) == [want]


def test_gfs_steps_are_three_hours_wide():
    want = datetime(2026, 9, 20, 13, tzinfo=timezone.utc)

    class Q:
        time_query = {}

    class D:
        def __init__(self, raw):
            self._d = nc._open(raw)
            self.variables = self._d.variables

    twelve = D(_reply(want - timedelta(hours=1)))
    assert nc.believable(twelve, Q(), "GFS_Global_0p25deg_20260920_0600.grib2",
                         "2026092013", written_at=0.0, now=1e9)
    assert not nc.believable(twelve, Q(), "RR_CONUS_13km_20260920_1200.grib2",
                             "2026092013", written_at=0.0, now=1e9)


def test_a_reply_that_is_not_netcdf_is_never_kept(scratch, monkeypatch):
    import siphon.ncss
    _owner(monkeypatch, [b"<html>busy</html>", b"<html>busy</html>"])
    seen = []
    monkeypatch.setattr(siphon.ncss, "response_handlers",
                        lambda resp, units: seen.append(resp.content) or "parsed")
    ncss = nc.latest_dataset("https://example.invalid/z/latest.xml").subset()
    assert ncss.get_data(_query(ncss)) == "parsed"
    assert ncss.get_data(_query(ncss)) == "parsed"
    assert len(seen) == 2                      # asked both times, kept neither
    kept = [f for _r, _d, fs in os.walk(scratch) for f in fs
            if f.endswith(".nc")]
    assert kept == []


def test_a_second_process_waits_for_the_first_ones_download(scratch):
    """The marker a download leaves is what stops the rota, the fan lane and
    a globe builder each pulling the same RAP level in the same minute."""
    k = fb_fcst_cache.key("ana-ncss", "2026092013", "ncss", {"q": 1}, ext="nc")
    path = fb_fcst_cache.local_path(k)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".fetching", "w") as f:
        f.write("1")

    import threading

    def land():
        time.sleep(0.4)
        fb_fcst_cache.store(k, b"x" * 200)
        os.remove(path + ".fetching")

    threading.Thread(target=land).start()
    calls = []
    raw, hit = nc.fetch_once(k, lambda: calls.append(1) or b"mine" * 50)
    assert hit is True and raw == b"x" * 200 and calls == []


def test_a_marker_left_by_a_kill_does_not_block_anyone(scratch, monkeypatch):
    k = fb_fcst_cache.key("ana-ncss", "2026092013", "ncss", {"q": 2}, ext="nc")
    path = fb_fcst_cache.local_path(k)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".fetching", "w") as f:
        f.write("1")
    old = time.time() - nc.INFLIGHT_STALE_S - 5
    os.utime(path + ".fetching", (old, old))
    raw, hit = nc.fetch_once(k, lambda: b"m" * 100)
    assert (raw, hit) == (b"m" * 100, False)
    assert not os.path.exists(path + ".fetching")


def test_analysis_entries_live_for_hours_not_days(scratch):
    """fb_fcst_cache keeps a forecast cycle two days; an analysis is of no use
    once its hour has gone, and its boxes are large."""
    ana = os.path.join(scratch, "ana-ncss", "2026092010")   # 2 h life
    fc = os.path.join(scratch, "gfs", "2026092006")
    for d in (ana, fc):
        os.makedirs(d)
        with open(os.path.join(d, "entry.nc"), "wb") as f:
            f.write(b"x" * 100)
        four_hours = time.time() - 4 * 3600
        os.utime(os.path.join(d, "entry.nc"), (four_hours, four_hours))
    fb_fcst_cache.prune()
    assert not os.path.exists(os.path.join(ana, "entry.nc"))
    assert os.path.exists(os.path.join(fc, "entry.nc"))


def test_arrays_round_trip_with_absent_fields(scratch):
    d = {"lat": np.arange(6.0).reshape(2, 3), "hgt": np.ones((2, 3)),
         "rh": None}
    back = nc.arrays_unpack(nc.arrays_pack(d), ("lat", "hgt", "rh", "u"))
    np.testing.assert_array_equal(back["lat"], d["lat"])
    assert back["rh"] is None and back["u"] is None


def test_a_marker_whose_maker_was_killed_is_not_waited_on(scratch):
    """The Charts page kills a lane when the reader picks something else. A
    lane killed mid-download leaves its marker, and the chart the reader just
    asked for -- wanting the same box -- used to wait out INFLIGHT_WAIT_S
    (150 s) on a download nobody was making."""
    import subprocess
    import sys
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()                                   # a pid that is no longer live
    k = fb_fcst_cache.key("ana-ncss", "2026092013", "ncss", {"q": 3}, ext="nc")
    path = fb_fcst_cache.local_path(k)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".fetching", "w") as f:
        f.write(str(gone.pid))
    t0 = time.time()
    raw, hit = nc.fetch_once(k, lambda: b"m" * 100)
    assert (raw, hit) == (b"m" * 100, False)
    assert time.time() - t0 < 2.0, "waited on a dead process's marker"

    # ...and a marker whose maker IS alive is still waited on
    k2 = fb_fcst_cache.key("ana-ncss", "2026092013", "ncss", {"q": 4}, ext="nc")
    p2 = fb_fcst_cache.local_path(k2)
    with open(p2 + ".fetching", "w") as f:
        f.write(str(os.getpid()))
    import threading

    def land():
        time.sleep(0.4)
        fb_fcst_cache.store(k2, b"y" * 200)
        os.remove(p2 + ".fetching")

    threading.Thread(target=land).start()
    raw, hit = nc.fetch_once(k2, lambda: b"never" * 40)
    assert hit is True and raw == b"y" * 200

"""A fan piece opens on its data: the engine half (forecast_maps).

Evan, 2026-09-19: "the products in the forecast tab of the charts section in
mesoanalysis load VERY slow". Measured that morning, a GFS thickness piece
(twelve hours) was 73 s and showed its first hour at 45 s: frame 0 sat alone
in the parent for half a minute while UCAR cut three 12-hour windows, five
cores idle behind it, and then the pool rendered eleven frames in under
thirty seconds while the PARENT idled. None of those windows was kept, so the
vorticity fan a minute later paid for the same 500 mb window again.

What this pins, with no network and no fork:
  * an isobaric NCSS reply is kept on disk and found again without a request,
    but only when it COVERS what was asked (a cycle mid-post answers short);
  * a feed that carries RH is not asked for the two fields that only rebuild
    it;
  * a series already on disk is found without opening UCAR's catalog;
  * the engine says which hours it will try (ANIM_HOURS);
  * the child that fetches the NEXT piece replays what frame 0 read -- the
    THREDDS levels over the next window, ECMWF's messages at the same steps
    RELATIVE to each hour -- and there is no child when there is no hint.
test_fan_rota.py has the launcher's half (the hint, and what ANIM_HOURS is
for); test_ecmwf_open.py the ECMWF fetcher.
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
import threading
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import forecast_maps as fm

# netCDF4 IS NOT THREAD-SAFE, AND NEITHER IS THIS FILE ALLOWED TO PRETEND.
# forecast_maps downloads isobaric windows on worker threads and parses them
# on the main one (_ncss_prefetch). A stand-in server that BUILT its netCDF
# reply inside get_data_raw was building it on those workers: a lock around
# the build serialized the workers against each other, but not against the
# main thread's own netCDF work or a Dataset being garbage-collected there,
# and the file took the whole pytest run down with a bus error about one run
# in seven (2026-09-20). So the stand-in answers with a TOKEN -- what was
# asked, as plain bytes -- and the token becomes a Dataset only where the
# engine parses it, which _open_token insists is the main thread. That is the
# engine's own rule, now held by a test rather than by a comment.
_TOKEN = b"FAKE-NCSS:"
_REAL_OPEN = fm._open_nc_bytes


def _reply_token(hours, names):
    body = json.dumps({"hours": list(hours), "names": list(names)}).encode()
    return _TOKEN + body + b" " * 2048       # past the cache's min_bytes


def _open_token(raw):
    assert threading.current_thread() is threading.main_thread(), \
        "a netCDF reply was parsed off the main thread"
    raw = bytes(raw)
    if not raw.startswith(_TOKEN):
        return _REAL_OPEN(raw)
    spec = json.loads(raw[len(_TOKEN):])
    return _REAL_OPEN(_nc_bytes(spec["hours"], spec["names"]))


RUN = datetime(2026, 9, 19, 0, tzinfo=timezone.utc)
CORE = list(fm._ISO_CORE) + [fm._ISO_RH, fm._ISO_Q, fm._ISO_DPT]


def _nc_bytes(hours, names):
    """An NCSS-shaped reply: a time axis and a field per name."""
    import netCDF4
    assert threading.current_thread() is threading.main_thread()
    ds = netCDF4.Dataset("reply.nc", mode="w", memory=4096)
    ds.createDimension("time", len(hours))
    ds.createDimension("y", 3)
    ds.createDimension("x", 4)
    tv = ds.createVariable("time", "f8", ("time",))
    tv.units = "hours since 2026-09-19T00:00:00Z"
    tv[:] = list(hours)
    ds.createVariable("lat", "f4", ("y",))[:] = [30.0, 35.0, 40.0]
    ds.createVariable("lon", "f4", ("x",))[:] = [-100.0, -95.0, -90.0, -85.0]
    for n in names:
        v = ds.createVariable(n, "f4", ("time", "y", "x"))
        v[:] = np.ones((len(hours), 3, 4), dtype="f4")
    return bytes(ds.close())


class _Query:
    def __init__(self):
        self.asked = {}

    def __getattr__(self, name):
        def rec(*a, **k):
            self.asked[name] = a or k
            return self
        return rec


class FakeUCAR:
    """TDSCatalog(url).datasets[0].subset() -> this. Counts what it costs."""
    def __init__(self, variables, reply_hours):
        self.variables = set(variables)
        self.reply_hours = reply_hours
        self.catalog_opens = 0
        self.requests = []
        self.at = []                 # the level each request cut, in order
        self.datasets = [self]

    def __call__(self, _url):
        self.catalog_opens += 1
        return self

    def subset(self):
        return self

    def query(self):
        return _Query()

    def get_data_raw(self, q):
        names = list(q.asked["variables"])
        self.requests.append(names)
        lv = q.asked.get("vertical_level")
        self.at.append(int(lv[0][0]) if lv else None)
        return _reply_token(self.reply_hours, names)


@pytest.fixture
def gfs(tmp_path, monkeypatch):
    import fb_fcst_cache
    monkeypatch.setattr(fb_fcst_cache, "CACHE_ROOT", str(tmp_path / "fc"))
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", False)
    monkeypatch.setattr(fm, "MODEL", "gfs")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "RUN_PIN", None)
    monkeypatch.setattr(fm, "_PIN_CAT", None)
    monkeypatch.setattr(fm, "VALID_DT", None)
    monkeypatch.setattr(fm, "HOURS_SPAN", (RUN + timedelta(hours=36),
                                           RUN + timedelta(hours=69)))
    monkeypatch.setattr(fm, "_TR_CACHE", {})
    monkeypatch.setattr(fm, "_S2D_CACHE", {})
    monkeypatch.setattr(fm, "_DS_VARS", {})
    monkeypatch.setattr(fm, "_NCSS_RAW", {})
    monkeypatch.setattr(fm, "_open_nc_bytes", _open_token)
    monkeypatch.setattr(fm, "_throttle", lambda: None)
    # what this product is known to read, and what it has read (_levels_*)
    monkeypatch.setattr(fm, "COMMAND", "thickness")
    monkeypatch.setattr(fm, "_LEVELS_MEMO", None)
    monkeypatch.setattr(fm, "_LEVELS_SEEN", [])
    monkeypatch.setattr(fm, "_LEVELS_ASKED", False)
    monkeypatch.delenv("FB_LEVEL_PREFETCH", raising=False)

    def ucar(variables=CORE[:5], reply_hours=range(36, 70, 3)):
        u = FakeUCAR(variables, list(reply_hours))
        monkeypatch.setattr(fm, "TDSCatalog", u)
        return u
    return ucar


def test_an_isobaric_window_is_kept_and_found_without_a_request(gfs):
    u = gfs()
    data, used = fm._ncss_fetch(CORE, 50000, "range")
    assert len(u.requests) == 1
    # RH is on this feed, so the two fields that only rebuild it are not cut
    assert fm._ISO_RH in used
    assert fm._ISO_Q not in u.requests[0] and fm._ISO_DPT not in u.requests[0]
    # ...the next process: no catalog, no request, the same fields
    u2 = gfs()
    data2, used2 = fm._ncss_fetch(CORE, 50000, "range")
    assert (u2.catalog_opens, u2.requests) == (0, [])
    assert sorted(used2) == sorted(used)
    assert len(fm._ncss_times(data2)) == 12
    # another level, another window: each its own entry
    fm._ncss_fetch(CORE, 85000, "range")
    assert len(u2.requests) == 1


def test_a_feed_without_rh_still_gets_its_fallback(gfs):
    u = gfs(variables=list(fm._ISO_CORE) + [fm._ISO_DPT])     # HRRR's feed
    _data, used = fm._ncss_fetch(CORE, 50000, "range")
    assert fm._ISO_DPT in used and fm._ISO_DPT in u.requests[0]


def test_a_window_that_stops_short_is_not_kept(gfs):
    """A cycle still posting answers a window with the hours it has. Kept,
    that reply would pin every later fan to a run that stopped at F048."""
    u = gfs(reply_hours=range(36, 49, 3))
    fm._ncss_fetch(CORE, 50000, "range")
    u2 = gfs()                                     # an hour later: all posted
    data, _used = fm._ncss_fetch(CORE, 50000, "range")
    assert len(u2.requests) == 1, "the short reply was served from disk"
    assert len(fm._ncss_times(data)) == 12
    assert len(u.requests) == 1


def test_an_hour_is_only_kept_when_it_is_that_hour(gfs, monkeypatch):
    monkeypatch.setattr(fm, "HOURS_SPAN", None)
    want = RUN + timedelta(hours=60)
    gfs(reply_hours=[54])                          # NCSS's nearest: not it
    fm._ncss_fetch(CORE, 50000, want)
    u2 = gfs(reply_hours=[60])
    fm._ncss_fetch(CORE, 50000, want)
    assert len(u2.requests) == 1, "the wrong hour was kept and served"
    u3 = gfs(reply_hours=[60])
    fm._ncss_fetch(CORE, 50000, want)
    assert u3.requests == []


def test_a_series_on_disk_is_found_without_opening_the_catalog(gfs):
    """The series path opened UCAR's catalog and dataset description BEFORE
    looking at its own disk cache -- two round trips, one second to twenty,
    on a piece whose every reply was already cached."""
    names = ["Pressure_reduced_to_MSL_msl"]
    u = gfs(variables=CORE[:5] + names)
    got = fm._thredds_series(names)
    assert got is not None and got["var"] == names[0]
    assert u.catalog_opens >= 1 and len(u.requests) == 1
    # the next process
    fm._S2D_CACHE.clear()
    fm._DS_VARS.clear()
    u2 = gfs(variables=CORE[:5] + names)
    assert fm._thredds_series(names) is not None
    assert (u2.catalog_opens, u2.requests) == (0, [])
    # a name the kept list does not have is looked for on the live feed (a
    # cycle still posting grows new variables), and then remembered
    late = ["Total_precipitation_surface_Mixed_intervals_Accumulation"]
    fm._S2D_CACHE.clear()
    u3 = gfs(variables=CORE[:5] + names + late)
    assert fm._thredds_series(late) is not None
    assert u3.catalog_opens >= 1
    assert late[0] in fm._ds_variables()


def test_gfs_is_still_one_isobaric_group(gfs):
    """An extra round trip for humidity on the GFS would be a regression."""
    gfs()
    groups, hgt_here, hgt_lv = fm._iso_request_groups(50000)
    assert hgt_lv is None and hgt_here is True
    assert len(groups) == 1
    assert fm._ISO_RH in groups[0] and "Geopotential_height_isobaric" in groups[0]


def test_a_blend_tier_over_alaska_reads_the_alaska_file(monkeypatch):
    """The blend's base is the GFS, which has no domain, so the RRFS tier
    was reading the CONUS file over Alaska. The sector remembers which
    RRFS grid covers it, and the tier fetch uses that file."""
    when = RUN + timedelta(hours=12)
    monkeypatch.setattr(fm, "VALID_DT", when)
    monkeypatch.setattr(fm, "MODEL", "gfs")
    monkeypatch.setattr(fm, "MODEL_DOMAIN", None)
    monkeypatch.setattr(fm, "SECTOR_RRFS_DOM", "ak")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "FHR", 12)
    monkeypatch.setattr(fm, "_tier_run_for", lambda model, valid: (RUN, 6))
    with fm._as_tier("rrfs") as on:
        assert on
        assert fm.MODEL == "rrfs" and fm.MODEL_DOMAIN == "ak"
        assert fm._md()["file_tpl"].endswith(".ak.grib2")
    assert fm.MODEL == "gfs" and fm.MODEL_DOMAIN is None


def test_the_overview_lays_every_rrfs_grid(monkeypatch):
    """Evan, 2026-09-21: "does that not cover alaska and hawaii as well? i
    thought the RRFS did". NOMADS posts it as four files, and the overview
    holds all four: the tier is fetched once per grid, each as its own file,
    and one grid failing costs that grid alone."""
    when = RUN + timedelta(hours=12)
    monkeypatch.setattr(fm, "VALID_DT", when)
    monkeypatch.setattr(fm, "MODEL", "gfs")
    monkeypatch.setattr(fm, "BLEND", True)
    monkeypatch.setattr(fm, "COMMAND", "mslp")
    monkeypatch.setattr(fm, "MODEL_DOMAIN", None)
    monkeypatch.setattr(fm, "SECTOR_RRFS_DOM", None)
    monkeypatch.setattr(fm, "SECTOR_RRFS_MORE", ("ak", "hi", "pr"))
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "FHR", 12)
    monkeypatch.setattr(fm, "_tier_run_for", lambda model, valid: (RUN, 6))
    assert fm._tier_domains() == (None, "ak", "hi", "pr")
    read, laid = [], []

    def fetch():
        if fm.MODEL == "rrfs":
            read.append(fm._md()["file_tpl"].rsplit(".", 2)[-2])
            if fm.MODEL_DOMAIN == "hi":
                raise OSError("not posted yet")
        return (fm.MODEL, fm.MODEL_DOMAIN), None, None

    def feather(base, tier, extent, res=None):
        laid.append(tier[0])
        return ("mesh", "gy", "gx", 0.2)

    monkeypatch.setattr(fm.wm, "feather_tier_2d", feather)
    monkeypatch.setattr(fm, "_note_blend", lambda share: None)
    out = fm.tiered_2d(fetch)
    assert read == ["conus", "ak", "hi", "pr"]
    assert laid == [("rrfs", None), ("rrfs", "ak"), ("rrfs", "pr")]
    assert out[0] == "mesh"
    assert fm.MODEL == "gfs" and fm.MODEL_DOMAIN is None
    # ...and one grid everywhere else.
    monkeypatch.setattr(fm, "SECTOR_RRFS_MORE", ())
    monkeypatch.setattr(fm, "SECTOR_RRFS_DOM", "ak")
    assert fm._tier_domains() == ("ak",)


def test_a_second_grid_does_not_smooth_the_first():
    """The overview feathers four grids in turn, each over the last answer.
    That answer is already the display mesh, and is taken as it is: put
    through the regrid again it would be blurred once per grid after it."""
    import numpy as np
    ext = [-130.0, -60.0, 20.0, 60.0]
    la, lo = np.meshgrid(np.arange(15, 66, 1.0), np.arange(-135, -54, 1.0),
                         indexing="ij")
    base = (np.zeros_like(la), la, lo)

    def patch(w, e, s_, n_, val):
        y, x = np.meshgrid(np.arange(s_, n_, 0.25), np.arange(w, e, 0.25),
                           indexing="ij")
        rng = np.random.default_rng(3)
        return (val + rng.normal(0, 1.0, y.shape), y, x)

    f1, gy, gx, share1 = fm.wm.feather_tier_2d(
        base, patch(-120, -100, 30, 45, 50.0), ext, res=0.25)
    f2, gy2, gx2, share2 = fm.wm.feather_tier_2d(
        (f1, gy, gx), patch(-80, -70, 25, 35, 80.0), ext, res=0.25)
    assert share1 > 0 and share2 > 0
    first = (gx > -118) & (gx < -102) & (gy > 32) & (gy < 43)
    assert np.array_equal(f2[first], f1[first]), "untouched, not re-smoothed"
    second = (gx > -78) & (gx < -72) & (gy > 27) & (gy < 33)
    assert f2[second].mean() > 70 and abs(f2[first].mean() - 50) < 2


def test_the_radar_alone_walks_the_rest_of_the_grids(monkeypatch):
    monkeypatch.setattr(fm, "MODEL", "rrfs")
    monkeypatch.setattr(fm, "MODEL_DOMAIN", None)
    monkeypatch.setattr(fm, "SECTOR_RRFS_MORE", ("ak", "hi", "pr"))
    seen = []
    for dom in fm._mosaic_domains():
        seen.append((dom, fm.MODEL_DOMAIN))
    assert seen == [("ak", "ak"), ("hi", "hi"), ("pr", "pr")]
    assert fm.MODEL_DOMAIN is None
    monkeypatch.setattr(fm, "MODEL", "gfs")
    assert list(fm._mosaic_domains()) == [], "a global model has one grid"


def test_the_blends_radar_draws_on_the_overview(monkeypatch):
    """No one RRFS domain frames the overview, so the RRFS is refused there
    -- except for the product whose chart IS a partial frame. The blend's
    simulated radar is the tier alone, and refused it drew nothing at all."""
    monkeypatch.setattr(fm, "MODEL", "rrfs")
    monkeypatch.setattr(fm, "MODEL_DOMAIN", None)
    monkeypatch.setattr(fm, "SECTOR_RRFS_DOM", None)
    monkeypatch.setattr(fm, "SECTOR_RRFS_MORE", ())
    monkeypatch.setattr(fm.wm, "apply_sector", lambda *a, **k: None)
    box = dict(fm.BOX)
    try:
        monkeypatch.setattr(fm, "COMMAND", "mslp")
        assert not fm._apply_sector("us"), "a half-drawn MSLP is not a chart"
        monkeypatch.setattr(fm, "COMMAND", "refc")
        assert fm._apply_sector("us")
        assert fm.MODEL_DOMAIN is None, "the CONUS file first"
        assert fm.SECTOR_RRFS_MORE == ("ak", "hi", "pr"), "then the rest"
        assert fm._md()["file_tpl"].endswith(".conus.grib2")
    finally:
        fm.BOX.clear()
        fm.BOX.update(box)


def test_nam_does_not_ask_humidity_with_the_core(gfs, monkeypatch):
    """NAM RH sits on its own vertical-level set. The mixed request 400s,
    and waiting for that was the ~80 s cold window."""
    monkeypatch.setattr(fm, "MODEL", "nam")
    groups, _here, _lv = fm._iso_request_groups(50000)
    assert fm.MODELS["nam"]["rh_own_levels"] is True
    assert len(groups) == 2
    core, rh = groups
    assert "Geopotential_height_isobaric" in core
    assert fm._ISO_RH not in core
    assert fm._ISO_RH in rh
    assert "Geopotential_height_isobaric" not in rh

    mixed = []

    class StrictNAM(FakeUCAR):
        def get_data_raw(self, q):
            names = list(q.asked["variables"])
            has_z = "Geopotential_height_isobaric" in names
            has_rh = fm._ISO_RH in names
            if has_z and has_rh:
                mixed.append(names)
                raise RuntimeError("different vertical levels")
            return super().get_data_raw(q)

    u = StrictNAM(set(CORE), list(range(0, 13)))
    monkeypatch.setattr(fm, "TDSCatalog", u)
    monkeypatch.setattr(fm, "HOURS_SPAN", (RUN, RUN + timedelta(hours=12)))
    monkeypatch.setattr(fm, "_TR_CACHE", {})
    entry = fm._thredds_load(50000)
    assert mixed == [], mixed
    assert entry is not None
    assert "Geopotential_height_isobaric" in entry["fields"]
    assert fm._ISO_RH in entry["fields"]
    # two groups, not one doomed ask plus seven singles
    assert len(u.requests) == 2, u.requests


# ---------------------------------------------------------------------------
# a multi-level product's levels, side by side
# ---------------------------------------------------------------------------
def test_a_products_levels_come_down_together(gfs):
    """Thickness reads 1000 and 500. It used to wait out one window, render
    nothing, then wait out the other -- 7-30 s each at UCAR. Told what it
    read last time, it asks for both at the first level it wants."""
    u = gfs()
    fm._LEVELS_MEMO = [50000, 100000]              # what the last run read
    entry = fm._thredds_load(100000)
    assert entry is not None
    assert sorted(u.at) == [50000, 100000], u.at
    # ...and the second level is then in hand: no request, no catalog
    before = (len(u.requests), u.catalog_opens)
    entry2 = fm._thredds_load(50000)
    assert entry2 is not None
    assert (len(u.requests), u.catalog_opens) == before, \
        "the level the prefetch pulled was downloaded again"


def test_the_hint_is_spent_on_the_first_level_only(gfs):
    """One shot per process. After the first level, whatever is left came
    with it or is already in hand -- asking again would re-ask for a window
    another level is at that moment downloading."""
    u = gfs()
    fm._LEVELS_MEMO = [50000, 70000, 100000]
    fm._thredds_load(100000)
    n = len(u.requests)
    fm._TR_CACHE.clear()                           # a level wanted afresh
    fm._NCSS_RAW.clear()
    fm._thredds_load(85000)                        # not in the memo at all
    assert [lv for lv in u.at[n:]] == [85000], u.at[n:]


def test_the_old_road_is_one_level_at_a_time(gfs):
    """FB_LEVEL_PREFETCH=0."""
    u = gfs()
    fm._LEVELS_MEMO = [50000, 100000]
    import os
    os.environ["FB_LEVEL_PREFETCH"] = "0"
    try:
        fm._thredds_load(100000)
    finally:
        del os.environ["FB_LEVEL_PREFETCH"]
    assert u.at == [100000], u.at


def test_a_guess_never_asks_for_a_level_already_in_hand(gfs):
    u = gfs()
    fm._thredds_load(50000)                        # nothing learned yet
    assert u.at == [50000]
    fm._LEVELS_ASKED = False                       # a fresh run, same process
    fm._LEVELS_MEMO = [50000, 100000]
    fm._thredds_load(100000)
    assert sorted(u.at) == [50000, 100000], \
        "the level already in _TR_CACHE was fetched a second time"


def test_nam_splits_humidity_off_every_level_it_pulls_ahead(gfs, monkeypatch):
    """The two roads meet: a model whose humidity sits on its own level set,
    and a product that wants two levels. Four windows, no mixed request."""
    monkeypatch.setattr(fm, "MODEL", "nam")
    monkeypatch.setattr(fm, "HOURS_SPAN", (RUN, RUN + timedelta(hours=12)))
    mixed = []

    class StrictNAM(FakeUCAR):
        def get_data_raw(self, q):
            names = list(q.asked["variables"])
            if ("Geopotential_height_isobaric" in names
                    and fm._ISO_RH in names):
                mixed.append(names)
                raise RuntimeError("different vertical levels")
            return super().get_data_raw(q)

    u = StrictNAM(set(CORE), list(range(0, 13)))
    monkeypatch.setattr(fm, "TDSCatalog", u)
    fm._LEVELS_MEMO = [50000, 100000]
    assert fm._thredds_load(100000) is not None
    assert mixed == [], mixed
    assert sorted(u.at) == [50000, 50000, 100000, 100000], u.at


# ---------------------------------------------------------------------------
# ...learned, not tabulated
# ---------------------------------------------------------------------------
@pytest.fixture
def memo(gfs, monkeypatch):
    """The same stand-in UCAR, with the small on-disk memo turned on."""
    import fb_ncss_cache as nc
    monkeypatch.setattr(nc, "FORCE_IN_TESTS", True)
    return gfs


def test_what_a_product_reads_is_learned_from_the_run(memo, monkeypatch):
    import fb_ncss_cache as nc
    u = memo()
    fm._thredds_load(100000)
    fm._thredds_load(50000)
    assert sorted(u.at) == [50000, 100000], "nothing to learn from"
    assert nc.memo_get(fm._levels_memo_name(), fm._LEVELS_TTL_S) == \
        [50000, 100000], "the memo was left holding half the product"
    # the next process of the same product, same model
    monkeypatch.setattr(fm, "_LEVELS_MEMO", None)
    monkeypatch.setattr(fm, "_LEVELS_SEEN", [])
    monkeypatch.setattr(fm, "_LEVELS_ASKED", False)
    monkeypatch.setattr(fm, "_TR_CACHE", {})
    assert fm._levels_known() == [50000, 100000]
    assert fm._levels_ahead(100000) == [50000]
    # ...and another product has learned nothing from this one
    monkeypatch.setattr(fm, "COMMAND", "vort500")
    monkeypatch.setattr(fm, "_LEVELS_MEMO", None)
    assert fm._levels_known() == []


def test_the_levels_are_learned_when_they_come_down_together(memo):
    """The write that got this wrong live (2026-09-20). With the hint in
    hand the second level is in memory already, so the two learns land in
    the same millisecond -- and the memo has to end up holding both."""
    import fb_ncss_cache as nc
    nc.memo_put(fm._levels_memo_name(), [50000, 100000])
    u = memo()
    fm._thredds_load(100000)                       # pulls 500 alongside it
    fm._thredds_load(50000)
    assert sorted(u.at) == [50000, 100000]
    assert nc.memo_get(fm._levels_memo_name(), fm._LEVELS_TTL_S) == \
        [50000, 100000], \
        "a run that read two levels taught the next one to expect one"


def test_a_level_a_product_stopped_reading_is_forgotten(memo, monkeypatch):
    """The memo is REPLACED by what the run read. A union would go on asking
    for a window the pipeline dropped for as long as the cache lives."""
    import fb_ncss_cache as nc
    nc.memo_put(fm._levels_memo_name(), [50000, 100000])
    memo()
    assert fm._levels_known() == [50000, 100000]
    fm._thredds_load(50000)                        # this run reads one level
    monkeypatch.setattr(fm, "_LEVELS_MEMO", None)
    assert fm._levels_known() == [50000]


def test_the_child_says_the_levels_it_is_about_to_read(gfs, monkeypatch):
    """The next-piece child does not need the memo: frame 0 told it."""
    gfs()
    monkeypatch.setattr(fm, "_thredds_load", lambda lv: None)
    fm._prefetch_child(list(range(72, 106, 3)), [50000, 100000], [], [], 36)
    assert fm._LEVELS_MEMO == [50000, 100000]


def test_the_engine_says_which_hours_it_will_try():
    import inspect
    src = inspect.getsource(fm.main)
    said = src.find('print("ANIM_HOURS "')
    assert 0 <= said < src.find("made = wm.render_hours("), \
        "the rota must hear the ladder before the first frame"


# ---------------------------------------------------------------------------
# the child that fetches the next piece
# ---------------------------------------------------------------------------
def test_no_hint_no_child(gfs, monkeypatch):
    gfs()
    monkeypatch.setattr(fm.os, "fork", lambda: pytest.fail("forked"))
    fm._TR_CACHE[("gfs", 50000)] = {}
    assert fm._start_next_piece_prefetch("", "thickness", 36) is None
    fm._TR_CACHE.clear()                           # a hint, nothing to replay
    assert fm._start_next_piece_prefetch("72-105/3", "thickness", 36) is None


def test_the_child_asks_for_the_same_levels_over_the_next_window(gfs,
                                                                monkeypatch):
    gfs()
    loaded, series = [], []
    monkeypatch.setattr(fm, "_thredds_load",
                        lambda lv: loaded.append((lv, fm.HOURS_SPAN)))
    monkeypatch.setattr(
        fm, "_thredds_series",
        lambda names, need_bounds=False, stride=None, vlevel=None:
        series.append((names, need_bounds, stride, vlevel, fm.HOURS_SPAN)))
    nxt = (RUN + timedelta(hours=72), RUN + timedelta(hours=105))
    fm._prefetch_child(list(range(72, 106, 3)), [50000, 100000],
                       [("gfs", ("Pressure_reduced_to_MSL_msl",), 1, False,
                         None)], [], 36)
    assert loaded == [(50000, nxt), (100000, nxt)]
    assert series == [(["Pressure_reduced_to_MSL_msl"], False, 1, None, nxt)]


def test_the_child_replays_ecmwf_requests_relative_to_each_hour(monkeypatch):
    """Frame 0 (F138) read its own step and, for the rain, the step BEFORE
    it. Over the next piece that is each hour's own step and the one before
    THAT on the model's ladder -- six hours back past F144, not three."""
    import fb_ecmwf_open
    asked = []
    monkeypatch.setattr(fm, "MODEL", "ecmwf")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fb_ecmwf_open, "fetch",
                        lambda run, fhr, sels: asked.append((fhr, sels)))
    pl = [dict(param="gh", levtype="pl", levelist="500")]
    tp = [dict(param="tp", levtype="sfc")]
    fm._prefetch_child([144, 150, 156], [], [],
                       [(138, pl), (138, tp), (135, tp)], 138)
    def flat(pairs):
        return sorted((f, json.dumps(s, sort_keys=True)) for f, s in pairs)
    assert flat(asked) == flat([(144, pl), (144, tp), (141, tp),
                                (150, pl), (150, tp), (144, tp),
                                (156, pl), (156, tp), (150, tp)])


def test_q_is_only_asked_for_when_the_level_has_no_rh(monkeypatch):
    import fb_ecmwf_open
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    ents = [dict(param="r", levtype="pl", levelist="500"),
            dict(param="gh", levtype="pl", levelist="50")]
    monkeypatch.setattr(fb_ecmwf_open, "index", lambda run, fhr: ents)
    assert fm._ecmwf_level_has(60, "r", "500")
    assert not fm._ecmwf_level_has(60, "r", "50")

    def down(run, fhr):
        raise RuntimeError("no index")
    monkeypatch.setattr(fb_ecmwf_open, "index", down)
    assert not fm._ecmwf_level_has(60, "r", "500"), \
        "an unreadable index asks for the fallback too, as it always did"


def test_the_forecast_cache_has_a_ceiling(tmp_path, monkeypatch):
    """ECMWF's messages are the whole planet each, about a megabyte: 1.2 GB
    for one thickness fan. Age alone (48 h) would let a few products over a
    few cycles take tens of GB, so past a ceiling the least recently used
    entries go -- but never what the last ten minutes touched, which is a fan
    being built right now."""
    import os
    import time
    import fb_fcst_cache as fc
    monkeypatch.setattr(fc, "CACHE_ROOT", str(tmp_path / "fc"))
    monkeypatch.setattr(fc, "DISABLED", False)
    monkeypatch.setattr(fc, "_pruned", True)       # no sweep on store
    monkeypatch.setattr(fc, "MAX_BYTES", 5000)
    now = time.time()
    keys = []
    for i in range(8):                             # 8 x 1000 B, oldest first
        k = fc.key("ecmwf", "2026091900", "msg", {"i": i}, "grib2")
        assert fc.store(k, b"x" * 1000)
        os.utime(fc.local_path(k), (now - 7200 + i * 60,) * 2)
        keys.append(k)
    fresh = fc.key("ecmwf", "2026091900", "msg", {"i": "now"}, "grib2")
    assert fc.store(fresh, b"y" * 1000)            # touched just now
    n, freed = fc.prune()
    left = [k for k in keys if fc.lookup(k) is not None]
    assert (n, freed) == (5, 5000), "back under 80% of the ceiling"
    assert left == keys[5:], "the least recently used went first"
    assert fc.lookup(fresh) is not None
    # nothing old enough to spare: a build in flight is never cut into
    monkeypatch.setattr(fc, "MAX_BYTES", 1000)
    for k in keys[5:]:
        os.utime(fc.local_path(k), None)
    assert fc.prune() == (0, 0)

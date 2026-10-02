"""RAP and RTMA are fetched as whole domains and cut at home.

Every chart asked UCAR for its own box, and the reply cache keys on the
exact query: one RTMA cut (36-46 s) per distinct box per hour, and the
globe's Refresh never found the chart's reply (2026-10-01). One ask from
every caller now; the caller's box is cut out of the reply afterwards, so
the blends see the points they always did.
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
import numpy as np

import weather_maps as wm


def _mesh():
    """A curvilinear CONUS-ish grid, the way a Lambert feed arrives."""
    j, i = np.mgrid[0:60, 0:90]
    lat = 16.0 + 0.7 * j + 0.02 * i
    lon = -140.0 + 0.9 * i - 0.03 * j
    return lat, lon


def test_the_crop_keeps_every_point_in_the_box_and_cuts_the_rest():
    lat, lon = _mesh()
    d = {"lat": lat, "lon": lon, "temp": lat * 2.0, "u": lon * 0.5,
         "pressure": np.full_like(lat, 1013.0), "_stride": 3, "pwat": None}
    bbox = [20.0, 50.0, -133.0, -58.5]                 # s, n, w, e: CONUS + 8
    c = wm._crop_grid_dict(d, bbox)
    assert c["lat"].shape[0] < lat.shape[0] and c["lat"].shape[1] < lon.shape[1]
    inbox = (lat >= 20.0) & (lat <= 50.0) & (lon >= -133.0) & (lon <= -58.5)
    assert inbox.sum() == ((c["lat"] >= 20.0) & (c["lat"] <= 50.0)
                           & (c["lon"] >= -133.0) & (c["lon"] <= -58.5)).sum(), \
        "a point inside the asked-for box was cut away"
    for k in ("temp", "u", "pressure"):
        assert c[k].shape == c["lat"].shape
    assert c["_stride"] == 3 and c["pwat"] is None
    # a box that holds the grid is the grid
    assert wm._crop_grid_dict(d, [-90.0, 90.0, -180.0, 180.0]) is d


def test_rtma_and_rap_ask_for_their_whole_domain_and_hand_back_the_box(monkeypatch):
    asked = []
    lat, lon = _mesh()

    class _Var:
        def __init__(self, a):
            self._a = a

        def __getitem__(self, k):
            return self._a

    class _Data:
        def __init__(self):
            self.variables = {
                "lat": _Var(lat), "lon": _Var(lon),
                "Temperature_height_above_ground": _Var(lat * 0 + 290.0),
                "Dewpoint_temperature_height_above_ground": _Var(lat * 0 + 280.0),
                "u-component_of_wind_height_above_ground": _Var(lat * 0 + 3.0),
                "v-component_of_wind_height_above_ground": _Var(lat * 0 + 1.0),
                "Pressure_reduced_to_MSL_msl": _Var(lat * 0 + 101300.0),
                "Geopotential_height_surface": _Var(lat * 0 + 100.0),
                "Relative_humidity_height_above_ground": _Var(lat * 0 + 50.0),
            }

    class _Query:
        def lonlat_box(self, **kw):
            asked.append(kw)

        def accept(self, *_a):
            pass

        def add_lonlat(self, *_a):
            pass

        def variables(self, *_a):
            pass

        def add_query_parameter(self, **_k):
            pass

        def time(self, *_a):
            pass

    class _NCSS:
        variables = set(_Data().variables)

        def query(self):
            return _Query()

        def get_data(self, q):
            return _Data()
    monkeypatch.setattr(wm, "_tds_subset", lambda url: _NCSS())
    monkeypatch.setattr(wm, "_prefetch_join", lambda name: None)
    monkeypatch.setattr(wm, "ANALYSIS_DT", None)
    ext = [-97.25, -76.5, 24.25, 38.5]                 # a sector
    r = wm.fetch_rtma_sfc(ext)
    assert asked[-1] == wm._domain_ask(wm.RTMA_DOMAIN_BOX)
    assert r is not None and r["lat"].shape[0] < lat.shape[0], "the sector got the whole domain"
    assert r["lat"].min() <= 24.25 - 8.0 + 1.0 and r["lat"].max() >= 38.5 + 8.0 - 1.0
    r2 = wm.fetch_rap_full(ext)
    assert asked[-1] == wm._domain_ask(wm.RAP_DOMAIN_BOX)
    assert r2 is not None and r2["temp"].shape == r2["lat"].shape
    # two callers, two boxes, ONE ask: the reply cache's key is the same
    wm.fetch_rtma_sfc([-180.0, 180.0, -89.5, 89.5])
    assert asked[-1] == asked[-3]

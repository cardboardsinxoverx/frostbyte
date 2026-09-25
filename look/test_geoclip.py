"""The base map's shapes, kept (fb_geoclip), and the other per-process costs
taken out of a Charts-page render on 2026-09-20: the RTMA box thinned by the
server, the RRFS level read as side-by-side ranges, sat.py's road lists read
when a road is first drawn."""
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
import pytest
from shapely.geometry import LineString, Polygon, box

import cartopy.crs as ccrs
import cartopy.feature as cfeature

import fb_geoclip


class _Base(cfeature.Feature):
    """A feature over fixed shapes that counts how often it is read."""

    def __init__(self, geoms):
        super().__init__(ccrs.PlateCarree())
        self._geoms, self.reads = list(geoms), 0

    def geometries(self):
        self.reads += 1
        return iter(self._geoms)


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_geoclip, "CACHE_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_geoclip, "ENABLED", True)
    monkeypatch.setattr(fb_geoclip, "_FEATURES", {})
    monkeypatch.setattr(fb_geoclip, "_source_stamp", lambda *a, **k: "stamp")
    return tmp_path


CONTINENT = Polygon([(-170, 5), (-50, 5), (-50, 80), (-170, 80)])
FRAME = (-97.25, -76.5, 24.25, 38.5)


def test_a_fill_is_cut_to_the_frame_and_still_covers_it(scratch):
    base = _Base([CONTINENT])
    feat = fb_geoclip.KeptFeature(base, "land", "10m")
    got = list(feat.intersecting_geometries(FRAME))
    assert len(got) == 1
    view = box(FRAME[0], FRAME[2], FRAME[1], FRAME[3])
    assert got[0].contains(view)                 # every pixel still filled
    assert got[0].area < CONTINENT.area / 10     # ...by far less polygon
    # the new edges lie OUTSIDE the view, by the margin
    x0, y0, x1, y1 = got[0].bounds
    assert x0 < FRAME[0] and x1 > FRAME[1] and y0 < FRAME[2] and y1 > FRAME[3]


def test_the_same_objects_come_back_on_every_draw(scratch):
    """cartopy keeps a projected path against the geometry's IDENTITY. MetPy's
    county feature handed back new objects on each call, so 1,275 counties
    were read, projected and pathed on every one of a figure's three draws."""
    feat = fb_geoclip.kept(_Base([LineString([(-90, 30), (-80, 35)])]),
                           "us_counties", "5m", category=None)
    a = list(feat.intersecting_geometries(FRAME))
    b = list(feat.intersecting_geometries(FRAME))
    assert a and all(x is y for x, y in zip(a, b))


def test_the_next_process_reads_the_cut_not_the_shapefile(scratch):
    first = _Base([CONTINENT])
    list(fb_geoclip.KeptFeature(first, "land", "10m")
         .intersecting_geometries(FRAME))
    assert first.reads == 1
    second = _Base([CONTINENT])
    got = list(fb_geoclip.KeptFeature(second, "land", "10m")
               .intersecting_geometries(FRAME))
    assert second.reads == 0 and len(got) == 1
    assert got[0].contains(box(FRAME[0], FRAME[2], FRAME[1], FRAME[3]))


def test_kept_lines_are_not_cut(scratch):
    """A dotted state line takes its dash phase from where its path starts:
    cutting it would move every dot on the chart."""
    line = LineString([(-170, 30), (-50, 30)])
    feat = fb_geoclip.kept(_Base([line]), "admin_1", "10m")
    got = list(feat.intersecting_geometries(FRAME))
    assert len(got) == 1 and got[0].equals(line)
    assert got[0].length == pytest.approx(line.length)


def test_a_frame_too_wide_or_wrapped_is_cartopys_own_answer(scratch):
    base = _Base([CONTINENT])
    feat = fb_geoclip.KeptFeature(base, "land", "110m")
    plain = _Base([CONTINENT])
    for extent in ((-180.0, 180.0, -89.5, 89.5),      # the planet
                   (150.0, 210.0, 10.0, 40.0),        # past the dateline
                   None):
        got = list(feat.intersecting_geometries(extent))
        want = list(plain.intersecting_geometries(extent))
        assert len(got) == len(want)
        assert all(g.equals(w) for g, w in zip(got, want))   # whole, uncut
    assert list(feat.intersecting_geometries(
        (-180.0, 180.0, -89.5, 89.5)))[0].equals(CONTINENT)
    assert list(scratch.iterdir()) == []              # nothing kept


def test_a_refreshed_shapefile_is_cut_again(scratch, monkeypatch):
    list(fb_geoclip.KeptFeature(_Base([CONTINENT]), "land", "10m")
         .intersecting_geometries(FRAME))
    monkeypatch.setattr(fb_geoclip, "_source_stamp", lambda *a, **k: "newer")
    again = _Base([CONTINENT])
    list(fb_geoclip.KeptFeature(again, "land", "10m")
         .intersecting_geometries(FRAME))
    assert again.reads == 1


def test_switched_off_is_the_plain_feature(monkeypatch):
    monkeypatch.setattr(fb_geoclip, "ENABLED", False)
    base = _Base([CONTINENT])
    assert fb_geoclip.kept(base, "x", "10m") is base
    assert isinstance(fb_geoclip.fill("land", "110m"),
                      cfeature.NaturalEarthFeature)


# ------------------------------------------------ the engine's other halves
def _cloud(n_lat, n_lon, value):
    lat, lon = np.meshgrid(np.linspace(24.0, 39.0, n_lat),
                           np.linspace(-98.0, -76.0, n_lon), indexing="ij")
    return {"lat": lat, "lon": lon,
            "temp": value + lat - 30.0 + 0.1 * (lon + 90.0),
            "dewpoint": value - 10.0 + 0.2 * (lat - 30.0),
            "u": np.full_like(lat, 5.0), "v": np.full_like(lat, -3.0),
            "pressure": np.full_like(lat, 1015.0)}


def test_a_box_the_server_thinned_is_not_thinned_again(monkeypatch):
    """fetch_rtma_sfc asks for every third point (horizStride); the blend
    used to take [::3, ::3] of whatever it was handed. '_stride' on the dict
    is what makes the two the same cloud of points."""
    import weather_maps as wm
    ext = [-97.25, -76.5, 24.25, 38.5]
    monkeypatch.setattr(wm, "EXTENT", list(ext))
    rap = _cloud(20, 30, 70.0)
    full = _cloud(91, 121, 72.0)
    thinned = {k: v[::3, ::3] for k, v in full.items()}
    thinned["_stride"] = 3
    a = wm.blend_surface_models(rap, None, full, ext, hires=False)
    b = wm.blend_surface_models(rap, None, thinned, ext, hires=False)
    for x, y in zip(a[2:], b[2:]):
        np.testing.assert_array_equal(np.asarray(x), np.asarray(y))


def test_rtma_is_asked_for_every_third_point(monkeypatch):
    import weather_maps as wm
    asked = {}

    class _Q:
        def __getattr__(self, name):
            def call(*a, **k):
                asked.setdefault(name, []).append((a, k))
                return self
            return call

    class _NCSS:
        variables = {"Temperature_Analysis_height_above_ground"}

        def query(self):
            return _Q()

        def get_data(self, q):
            raise RuntimeError("far enough")

    monkeypatch.setattr(wm, "_tds_subset", lambda url: _NCSS())
    assert wm.fetch_rtma_sfc([-97.25, -76.5, 24.25, 38.5]) is None
    assert asked["add_query_parameter"] == [((), {"horizStride": 3})]


def test_an_rrfs_level_is_read_as_ranges_side_by_side(monkeypatch):
    """NOMADS meters each connection (~0.27 MB/s, 2026-09-20): one range from
    the first wanted message to the last was 10.6 MB and 39 s, and half of it
    was fields lying between that nobody asked for."""
    import weather_maps as wm
    idx = "\n".join([
        "1:0:d=2026092009:HGT:500 mb:4 hour fcst:",
        "2:100:d=2026092009:TMP:500 mb:4 hour fcst:",
        "3:250:d=2026092009:DPT:500 mb:4 hour fcst:",
        "4:400:d=2026092009:UGRD:500 mb:4 hour fcst:",
        "5:600:d=2026092009:HGT:700 mb:4 hour fcst:"])
    ranges = []

    class R:
        def __init__(self, text="", content=b""):
            self.text, self.content = text, content

        def raise_for_status(self):
            pass

    def get(url, timeout=0, headers=None):
        if url.endswith(".idx"):
            return R(text=idx)
        ranges.append(headers["Range"])
        return R(content=headers["Range"].encode() + b";")

    monkeypatch.setattr(wm.requests, "get", get)
    blob, n = wm._rrfs_messages(
        "https://example.invalid/f.grib2",
        lambda v, l: l == "500 mb" and v in ("HGT", "TMP", "UGRD"))
    assert n == 3
    assert sorted(ranges) == ["bytes=0-99", "bytes=100-249", "bytes=400-599"]
    # ...joined in FILE order whatever order the downloads finished in
    assert blob == b"bytes=0-99;bytes=100-249;bytes=400-599;"


def test_road_lists_are_read_when_first_looked_at():
    import sat
    reads = []
    roads = sat._LazyGeoms(lambda: reads.append(1) or ["a", "b"], "test roads")
    assert reads == []                       # importing costs nothing
    assert bool(roads) and len(roads) == 2 and list(roads) == ["a", "b"]
    assert tuple(roads) == ("a", "b") and roads[0] == "a"
    assert reads == [1]                      # ...and it is read once
    broken = sat._LazyGeoms(lambda: 1 / 0, "missing shapefile")
    assert not broken and list(broken) == []
    assert isinstance(sat.GLOBAL_ROAD_GEOMS, sat._LazyGeoms)
    assert isinstance(sat.GLOBAL_MAJOR_ROAD_GEOMS, sat._LazyGeoms)


def test_wpc_chart_layers_are_asked_for_once_and_side_by_side(tmp_path,
                                                              monkeypatch):
    """Fronts read six layers of WPC's chart service and the pressure centers
    four, three of them the same: ten requests one after another, 5.5 s of an
    11 s surface chart (2026-09-20)."""
    import fb_fcst_cache
    import fb_ncss_cache as nc
    import weather_maps as wm
    monkeypatch.setattr(fb_fcst_cache, "CACHE_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", False)
    monkeypatch.setattr(nc, "FORCE_IN_TESTS", True)
    monkeypatch.setattr(wm, "_WPC_LAYERS", {})
    asked, down = [], {4}

    class R:
        def __init__(self, layer):
            self.status_code = 503 if layer in down else 200
            self._layer = layer

        def json(self):
            return {"features": [{"layer": self._layer}]}

    def get(url, timeout=0):
        layer = int(url.split("/MapServer/")[1].split("/")[0])
        asked.append(layer)
        return R(layer)

    monkeypatch.setattr(wm.requests, "get", get)
    fronts = wm._wpc_chart_layers([1, 2, 3, 4, 5, 6], also=(0,))
    assert sorted(asked) == [0, 1, 2, 3, 4, 5, 6]
    assert fronts[1] == (200, {"features": [{"layer": 1}]})
    assert fronts[4] == (503, None)               # said, not hidden
    centers = wm._wpc_chart_layers([0, 1, 2, 3])
    assert sorted(asked) == [0, 1, 2, 3, 4, 5, 6], "a layer was asked for twice"
    assert centers[0][0] == 200 and centers[3][1] == {"features": [{"layer": 3}]}

    # a failure is not remembered: whoever comes next asks again
    down.clear()
    assert wm._wpc_chart_layers([4])[4] == (200, {"features": [{"layer": 4}]})
    assert asked.count(4) == 2

    # ...and the next chart's process finds the good replies on disk
    monkeypatch.setattr(wm, "_WPC_LAYERS", {})
    del asked[:]
    again = wm._wpc_chart_layers([1, 2, 3, 4, 5, 6], also=(0,))
    assert asked == [] and again[6][0] == 200

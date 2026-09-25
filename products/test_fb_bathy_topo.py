"""Land splice: tile addressing, the three-way verdict, and the truth table.

Offline by design. Everything here either exercises pure logic or replaces
fb_bathy_topo.sample_points with a stub, so the suite never depends on the
Copernicus bucket being reachable or on what is cached on this machine.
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
import pytest

import fb_bathy_sources as src
import fb_bathy_topo as topo


# --------------------------------------------------------------------------
# tile addressing
# --------------------------------------------------------------------------


@pytest.mark.parametrize("lat,lon,expect", [
    (29, 50, "Copernicus_DSM_COG_10_N29_00_E050_00_DEM"),
    (0, 0, "Copernicus_DSM_COG_10_N00_00_E000_00_DEM"),
    (-34, 18, "Copernicus_DSM_COG_10_S34_00_E018_00_DEM"),
    (36, -122, "Copernicus_DSM_COG_10_N36_00_W122_00_DEM"),
    (-1, -1, "Copernicus_DSM_COG_10_S01_00_W001_00_DEM"),
])
def test_tile_id(lat, lon, expect):
    assert topo._tile_id(lat, lon) == expect


@pytest.mark.parametrize("lat,lon,expect", [
    (29.23, 50.31, (29, 50)),
    (-0.5, -0.5, (-1, -1)),          # floor, not truncation, south and west
    (36.6, -121.89, (36, -122)),
    (10.0, 190.0, (10, -170)),       # tiles are named on -180..180
])
def test_tile_corner(lat, lon, expect):
    assert topo._tile_corner(lat, lon) == expect


# --------------------------------------------------------------------------
# the three-way verdict
# --------------------------------------------------------------------------


def test_verdict_is_three_way_not_two():
    """None and sea are different answers and must not collapse together."""
    assert topo.is_land(42.0) and not topo.is_sea(42.0)
    assert topo.is_sea(0.0) and not topo.is_land(0.0)
    assert topo.is_sea(0.2) and not topo.is_land(0.2)      # inside the eps band
    assert not topo.is_land(None) and not topo.is_sea(None)


def test_clean_keeps_sea_zero_and_drops_the_rest():
    vals = np.array([-32767.0, 0.0, 0.3, 12.0, -80.0, 1e6], dtype="float32")
    got = topo._clean(vals, -32767.0)
    assert np.isnan(got[0])                     # declared nodata
    assert got[1] == 0.0                        # flattened sea survives as zero
    assert got[2] == pytest.approx(0.3)
    assert got[3] == pytest.approx(12.0)
    # Land below sea level is refused rather than passed through: negative means
    # depth downstream, and a dry basin would arrive there as water.
    assert np.isnan(got[4])
    assert np.isnan(got[5])


# --------------------------------------------------------------------------
# the splice truth table
# --------------------------------------------------------------------------


def _sample(elev, res=405.0):
    """One entry shaped the way sample_points builds them."""
    return {**src._describe(elev), "source": "NOAA NCEI DEM global mosaic",
            "source_id": "ncei_global_mosaic", "resolution_deg": 0.00417,
            "resolution_m": res}


def _splice(monkeypatch, coarse, heights):
    """Run _splice_land over parallel lists of coarse samples and GLO-30 heights."""
    monkeypatch.setattr(topo, "ENABLED", True)
    monkeypatch.setattr(topo, "sample_points", lambda coords: list(heights))
    out = list(coarse)
    src._splice_land([[50.0, 29.0]] * len(out), out)
    return out


def test_coarse_land_plus_topo_land_is_refined(monkeypatch):
    out = _splice(monkeypatch, [_sample(21.7)], [63.4])
    assert out[0]["elevation_m"] == pytest.approx(63.4)
    assert out[0]["source_id"] == "cop30"
    assert out[0]["resolution_m"] < 45.0
    assert out[0]["refined_from"]["kind"] == "refined"
    assert out[0]["refined_from"]["elevation_m"] == pytest.approx(21.7)


def test_coarse_water_plus_topo_land_is_promoted(monkeypatch):
    """A 405 m cell that averaged an islet away into apparent shallow water."""
    out = _splice(monkeypatch, [_sample(-8.4)], [15.0])
    assert out[0]["is_land"] is True
    assert out[0]["depth_m"] is None
    assert out[0]["refined_from"]["kind"] == "promoted"


def test_coarse_land_plus_topo_sea_goes_to_the_waterline(monkeypatch):
    """The needle case: a mixed coastal cell reported as tens of metres of land."""
    out = _splice(monkeypatch, [_sample(21.7)], [0.0])
    assert out[0]["elevation_m"] == 0.0
    assert out[0]["depth_m"] is None                  # never a depth of zero
    assert out[0]["refined_from"]["kind"] == "waterline"


def test_coarse_water_is_never_overwritten(monkeypatch):
    """GLO-30 has no depths, so water is the one thing it must not touch."""
    out = _splice(monkeypatch, [_sample(-31.0)], [0.0])
    assert out[0]["elevation_m"] == pytest.approx(-31.0)
    assert out[0]["source_id"] == "ncei_global_mosaic"
    assert "refined_from" not in out[0]


def test_no_opinion_leaves_the_coarse_answer(monkeypatch):
    out = _splice(monkeypatch, [_sample(21.7)], [None])
    assert out[0]["elevation_m"] == pytest.approx(21.7)
    assert "refined_from" not in out[0]


def test_deep_water_is_not_even_probed(monkeypatch):
    """Below LAND_SEARCH_MIN_M nothing can turn out to be an island."""
    seen = []
    monkeypatch.setattr(topo, "ENABLED", True)
    monkeypatch.setattr(topo, "sample_points",
                        lambda coords: seen.append(coords) or [None] * len(coords))
    out = [_sample(-3000.0)]
    src._splice_land([[50.0, 29.0]], out)
    assert seen == []


def test_cudem_is_not_downgraded(monkeypatch):
    """2.8 m CUDEM land must survive contact with 30 m GLO-30."""
    seen = []
    monkeypatch.setattr(topo, "ENABLED", True)
    monkeypatch.setattr(topo, "sample_points",
                        lambda coords: seen.append(coords) or [99.0] * len(coords))
    out = [_sample(5.8, res=2.8)]
    src._splice_land([[-121.89, 36.60]], out)
    assert seen == []                                  # never even asked
    assert out[0]["elevation_m"] == pytest.approx(5.8)
    assert out[0]["resolution_m"] == pytest.approx(2.8)


def test_nodata_sample_is_still_probed(monkeypatch):
    """A hole in the mosaic may well be dry ground."""
    out = _splice(monkeypatch, [{**src._describe(None), "source": None,
                                 "source_id": None, "resolution_deg": None,
                                 "resolution_m": None}], [7.5])
    assert out[0]["elevation_m"] == pytest.approx(7.5)
    assert out[0]["refined_from"]["kind"] == "refined"


def test_disabled_is_a_complete_no_op(monkeypatch):
    monkeypatch.setattr(topo, "ENABLED", False)
    monkeypatch.setattr(topo, "sample_points",
                        lambda coords: pytest.fail("must not be called"))
    out = [_sample(21.7)]
    src._splice_land([[50.0, 29.0]], out)
    assert out[0]["source_id"] == "ncei_global_mosaic"


# --------------------------------------------------------------------------
# grid path
# --------------------------------------------------------------------------

# Small enough that a 2-cell-wide test grid lands well inside
# GRID_TOPO_MAX_CELL_M — at this latitude 0.002 deg over 2 cells is about 97 m.
# A degree-wide box would be turned away by the cell-size gate before any of
# the splice logic below ever ran.
FINE_BBOX = (50.0, 29.0, 50.002, 29.002)


def test_grid_splice_moves_land_and_leaves_water_alone(monkeypatch):
    arr = np.array([[-31.0, -8.0], [5.0, 40.0]], dtype="float32")
    fine = np.array([[0.0, 12.0], [0.0, 55.0]], dtype="float32")
    monkeypatch.setattr(topo, "ENABLED", True)
    monkeypatch.setattr(topo, "fetch_grid", lambda bbox, w, h: fine)
    monkeypatch.setattr(src, "_grid_is_coarse", lambda arr, bbox: True)

    out, n = src._splice_land_grid(arr, FINE_BBOX)
    assert out[0][0] == pytest.approx(-31.0)      # deep water untouched
    assert out[0][1] == pytest.approx(12.0)       # islet the coarse cell lost
    # A grid does NOT move the waterline: the coarse fringe keeps its own value
    # rather than becoming a band of zero or of nodata around every coast.
    assert out[1][0] == pytest.approx(5.0)
    assert out[1][1] == pytest.approx(55.0)
    assert n == 2


def test_grid_splice_skipped_when_box_is_already_fine(monkeypatch):
    arr = np.array([[5.0, 40.0]], dtype="float32")
    monkeypatch.setattr(topo, "ENABLED", True)
    monkeypatch.setattr(src, "_grid_is_coarse", lambda arr, bbox: False)
    monkeypatch.setattr(topo, "fetch_grid",
                        lambda *a: pytest.fail("must not be fetched"))
    out, n = src._splice_land_grid(arr, FINE_BBOX)
    assert n == 0
    assert np.array_equal(out, arr)


def test_grid_splice_skipped_when_cells_are_coarser_than_the_topo(monkeypatch):
    """A whole-sea view gains nothing from 30 m data averaged down to 5 km."""
    arr = np.array([[5.0, 40.0]], dtype="float32")
    monkeypatch.setattr(topo, "ENABLED", True)
    monkeypatch.setattr(src, "_grid_is_coarse",
                        lambda *a: pytest.fail("must not be probed"))
    monkeypatch.setattr(topo, "fetch_grid",
                        lambda *a: pytest.fail("must not be fetched"))
    out, n = src._splice_land_grid(arr, (50.0, 29.0, 51.0, 30.0))
    assert n == 0
    assert np.array_equal(out, arr)


def test_grid_probe_points_are_land_and_spread(monkeypatch):
    arr = np.full((10, 10), -20.0, dtype="float32")
    arr[0, 0] = 5.0
    arr[9, 9] = 7.0
    arr[4, 4] = 3.0
    pts = src._grid_probe_points(arr, (50.0, 29.0, 51.0, 30.0), limit=3)
    assert len(pts) == 3
    # North-up: row 0 is the northern edge, so the first pick is the top-left.
    assert pts[0][0] < pts[-1][0] and pts[0][1] > pts[-1][1]


def test_grid_probe_points_empty_without_land():
    arr = np.full((4, 4), -20.0, dtype="float32")
    assert src._grid_probe_points(arr, (50.0, 29.0, 51.0, 30.0)) == []

"""The house barb count: every surface chart carries the thickness chart's
number of barbs across the map, whatever the map's width or its grid."""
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

import weather_maps as wm

EXTENTS = {
    "conus":    [-125.0, -66.5, 20.0, 50.0],
    "overview": [-170.0, -52.0, 7.0, 75.0],    # us_weather_maps 'us'
    "atlantic": [-100.0, -16.0, 0.0, 50.0],
    "europe":   [-25.0, 45.0, 35.0, 71.0],
    "sector":   [-98.0, -78.0, 28.0, 40.0],    # an SPC zoom, 0.05 deg blend
    "hawaii":   [-163.0, -152.0, 16.5, 24.5],
}


@pytest.fixture
def extent_restored():
    saved = list(wm.EXTENT)
    yield
    wm.EXTENT[:] = saved


@pytest.mark.parametrize("name", sorted(EXTENTS))
def test_a_surface_chart_spaces_its_barbs_like_the_thickness_chart(
        name, extent_restored):
    """The thickness chart runs sector_barb_skip(24) on the blend grid; a
    surface chart on an adapter's own 0.1 deg mesh lands within a cell of the
    same spacing in degrees. The overview used to run a fixed 13: ninety
    barbs across, where the thickness chart puts about 24."""
    ext = EXTENTS[name]
    wm.EXTENT[:] = ext
    thickness_deg = wm.sector_barb_skip(24) * wm.blend_grid_res()
    mesh = np.arange(ext[0] - 0.5, ext[1] + 0.5, 0.1)
    ours_deg = wm.standard_barb_skip(mesh, ext) * 0.1
    assert abs(ours_deg - thickness_deg) <= 0.1 + 1e-9, (ours_deg, thickness_deg)
    across = (ext[1] - ext[0]) / ours_deg
    assert 20 <= across <= 28


@pytest.mark.parametrize("name", sorted(EXTENTS))
def test_the_surface_chart_carries_twice_the_thickness_charts_barbs(
        name, extent_restored):
    """Evan, 2026-09-27, at the thickness count on the Overview: "maybe
    like... double the wind barbs on the surface map". Twice the barbs on
    the map, not twice across (that is four times)."""
    ext = EXTENTS[name]
    mesh = np.arange(ext[0] - 0.5, ext[1] + 0.5, 0.1)
    lat = np.arange(ext[2] - 0.5, ext[3] + 0.5, 0.1)

    def count(skip):
        return len(mesh[::skip]) * len(lat[::skip])

    thick = count(wm.standard_barb_skip(mesh, ext))
    sfc = count(wm.surface_barb_skip(mesh, ext))
    # stride rounding on a small box (Hawaii: 3 vs 5 cells) moves it a little
    assert 1.6 <= sfc / thick <= 2.8, (name, sfc, thick)


def test_the_grids_own_step_is_read(extent_restored):
    """A 0.05 deg sector blend and a 0.1 deg adapter mesh give the same
    spacing in degrees, 2-D meshes read along a row, and the default extent
    is EXTENT."""
    ext = EXTENTS["sector"]
    wm.EXTENT[:] = ext
    lon05 = np.arange(ext[0], ext[1], 0.05)
    lon10 = np.arange(ext[0], ext[1], 0.1)
    gx, _gy = np.meshgrid(lon10, np.arange(ext[2], ext[3], 0.1))
    assert (wm.standard_barb_skip(lon05) * 0.05
            == pytest.approx(wm.standard_barb_skip(gx) * 0.1, abs=0.051))
    assert wm.standard_barb_skip(gx) == wm.standard_barb_skip(gx, ext)


def test_a_grid_with_no_step_falls_back_to_the_thickness_rule(extent_restored):
    wm.EXTENT[:] = EXTENTS["conus"]
    assert wm.standard_barb_skip(np.array([5.0])) == wm.sector_barb_skip(24)

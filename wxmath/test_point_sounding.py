"""A Skew-T at a coordinate: the parts that are arithmetic, not a download.

THE BUG THIS PINS. An isobaric column stops at 1000 hPa, and anywhere near sea
level the SURFACE pressure is higher than that — Berlin's is 1014 hPa. The
surface level spliced onto the bottom of the column needs a terrain height, and
the first implementation got it by interpolating the column's own geopotential
heights to the surface pressure. `np.interp` does not extrapolate: it CLAMPS.
So below the deepest level it returned the 1000 hPa height — 170 m at Berlin,
for terrain nearer 40 — and the spliced surface level came out ABOVE the level
above it. That inverts the height axis at the bottom of the sounding, and every
AGL-referenced quantity (0-1 km shear, SRH, LCL height) is then integrated over
a column that folds back on itself. The values still look like numbers.

The fix steps down hypsometrically instead. These tests cover that, the
coordinate parsing that decides whether an argument is a point at all, and the
model-coverage rule — none of which need the network.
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
import math

import numpy as np
import pytest

import fb_point_sounding as fps


# ---------------------------------------------------------------------------
# Is this argument a coordinate?
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text,expect", [
    ("34.257,-85.165", (34.257, -85.165)),
    ("34.257, -85.165", (34.257, -85.165)),
    ("  34.257,-85.165  ", (34.257, -85.165)),
    ("(34.257,-85.165)", (34.257, -85.165)),
    ("34.257/-85.165", (34.257, -85.165)),
    ("52.5,13.4", (52.5, 13.4)),
])
def test_a_coordinate_parses(text, expect):
    got = fps.parse_point(text)
    assert got is not None
    assert got[0] == pytest.approx(expect[0])
    assert got[1] == pytest.approx(expect[1])


@pytest.mark.parametrize("text", [
    "KATL", "RMG", "FFC", "12Z", "analysis", "", None,
    "34.257", "a,b", "34.257,-85.165,200", "999,-85",
])
def test_a_station_code_is_not_a_coordinate(text):
    """The whole routing rule: anything that is not a lat,lon must fall through
    to the station path untouched. A station code that parsed as a point would
    silently switch products."""
    assert fps.parse_point(text) is None


def test_longitude_is_wrapped_to_180():
    assert fps.parse_point("52.5,193.4")[1] == pytest.approx(-166.6)


# ---------------------------------------------------------------------------
# The label
# ---------------------------------------------------------------------------
def test_the_point_label_is_filename_safe():
    """skewt.py builds `skewt_<title>.png` out of this, so a degree sign, a
    comma or a slash in here ends up in a filename."""
    label = fps.format_point(34.257, -85.165)
    assert label == "34.26N 85.17W"
    assert not (set(label) & set("°,/\\:*?\"<>|"))
    assert label.isascii()


def test_the_label_names_the_right_hemispheres():
    assert fps.format_point(-33.9, 151.2) == "33.90S 151.20E"


# ---------------------------------------------------------------------------
# Which model covers the point
# ---------------------------------------------------------------------------
def test_rap_is_preferred_where_it_reaches():
    assert fps.model_for(34.257, -85.165) == "rap"


def test_gfs_carries_everywhere_else():
    assert fps.model_for(52.5, 13.4) == "gfs"          # Berlin
    assert fps.model_for(-33.9, 151.2) == "gfs"        # Sydney


def test_an_explicit_model_outside_its_grid_is_refused():
    """Quietly upgrading RAP to GFS would hand back a sounding from a different
    model than the one on the menu item that was clicked."""
    with pytest.raises(ValueError, match="does not cover"):
        fps.model_for(52.5, 13.4, "rap")


def test_hrrr_is_not_offered():
    """Its THREDDS feed carries five isobaric levels — enough for a cross
    section's flight levels, not for a sounding."""
    assert "hrrr" not in fps.MODELS
    with pytest.raises(ValueError):
        fps.model_for(34.257, -85.165, "hrrr")


# ---------------------------------------------------------------------------
# Terrain height under the spliced surface level
# ---------------------------------------------------------------------------
# A plausible column: 1000 hPa down to 700 hPa with real-ish thicknesses.
_P = np.array([700.0, 850.0, 925.0, 1000.0])
_Z = np.array([3100.0, 1500.0, 800.0, 120.0])


def test_a_surface_inside_the_column_interpolates():
    z = fps._surface_height(_P, _Z, 990.0, 20.0, 15.0)
    assert 120.0 < z < 800.0


def test_a_surface_below_the_column_does_not_clamp():
    """THE REGRESSION. 1014 hPa is deeper than the 1000 hPa bottom level, so
    the terrain is BELOW the 1000 hPa height — not equal to it."""
    z = fps._surface_height(_P, _Z, 1014.0, 18.9, 13.0)
    assert z < 120.0, "clamped to the 1000 hPa height instead of stepping down"
    # ~8 m per hPa near the surface; 14 hPa deeper is roughly 115 m lower.
    assert z == pytest.approx(120.0 - 115.0, abs=25.0)


def test_the_step_down_is_monotonic_in_pressure():
    """Deeper surface pressure must mean lower ground, always."""
    heights = [fps._surface_height(_P, _Z, p, 18.0, 12.0)
               for p in (1000.0, 1005.0, 1010.0, 1020.0, 1030.0)]
    assert heights == sorted(heights, reverse=True)


def test_a_missing_surface_temperature_still_returns_a_sane_height():
    """The near-surface fields are fetched separately and can fail on their
    own; the splice falls back to a standard-atmosphere temperature rather
    than to nothing."""
    z = fps._surface_height(_P, _Z, 1014.0, None, None)
    assert math.isfinite(z)
    assert z < 120.0


def test_the_surface_height_never_inverts_the_column():
    """The property the bug violated, stated directly: whatever the surface
    pressure, the spliced level has to sit below the level above it."""
    for p_sfc in np.arange(960.0, 1041.0, 5.0):
        z = fps._surface_height(_P, _Z, float(p_sfc), 20.0, 16.0)
        above = np.interp(-p_sfc, -_P[::-1], _Z[::-1])
        assert z <= above + 1e-6, f"surface at {p_sfc} hPa rose above the column"

"""Geometry checks for astro.py's global daylight/twilight map (`sunmap`).

Validates the ephem sub-solar point and the vectorised solar-altitude grid that
drive the twilight shading -- no plotting, so it stays fast and headless. Run:
    .venv/bin/python -m pytest test_sunmap.py -q
"""
from datetime import datetime, timezone

import numpy as np
import pytest

import astro


def _utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


def test_subsolar_declination_seasons():
    """Sub-solar latitude == the Sun's declination: ~+20° in late July,
    ~−23° near the January solstice, ~0° at an equinox."""
    _, lat_jul = astro._subsolar_point(_utc(2026, 7, 21, 12))
    assert 19.0 < lat_jul < 21.5

    _, lat_jan = astro._subsolar_point(_utc(2026, 1, 5, 12))
    assert -23.5 < lat_jan < -21.0

    # March 2026 equinox is ~Mar 20 14:46 UTC; at 12:00 UTC dec is within ~0.2°.
    slon_eq, lat_eq = astro._subsolar_point(_utc(2026, 3, 20, 12))
    assert abs(lat_eq) < 1.0
    # At an equinox 12:00 UTC solar noon sits near the prime meridian (offset
    # only by the equation of time, a few degrees).
    assert -8.0 < slon_eq < 8.0


def test_subsolar_longitude_tracks_utc_hour():
    """Solar noon marches ~15°/hour westward: the sub-solar longitude 6 h later
    should be ~90° further west (wrap-aware)."""
    lon0, _ = astro._subsolar_point(_utc(2026, 6, 1, 6))
    lon6, _ = astro._subsolar_point(_utc(2026, 6, 1, 12))
    dlon = ((lon6 - lon0 + 180.0) % 360.0) - 180.0
    assert -95.0 < dlon < -85.0


def test_altitude_grid_extremes_and_antisolar():
    """Grid max altitude hits ~90° at the sub-solar point and its exact
    antipode (antisolar) is the minimum, ~−90°; the field is centrosymmetric."""
    when = _utc(2026, 7, 21, 11)
    gx, gy, alt, slon, slat = astro._solar_altitude_grid(when, step=0.25)
    assert alt.max() > 89.5          # nearest node within 0.18° of overhead
    assert alt.min() < -89.5
    # The brightest node sits at (≈slon, ≈slat).
    iy, ix = np.unravel_index(np.argmax(alt), alt.shape)
    assert abs(gx[iy, ix] - slon) < 0.5
    assert abs(gy[iy, ix] - slat) < 0.5


def test_illuminated_hemisphere_is_half_the_globe():
    """The Sun lights exactly half the sphere at any instant: the AREA-weighted
    (cos-lat) daylit fraction must be ~0.5 regardless of season."""
    for when in (_utc(2026, 7, 21, 11), _utc(2026, 1, 5, 3), _utc(2026, 3, 20, 18)):
        gx, gy, alt, _, _ = astro._solar_altitude_grid(when, step=0.5)
        w = np.cos(np.radians(gy))
        frac = float(w[alt >= 0.0].sum() / w.sum())
        assert 0.48 < frac < 0.52, f"daylit fraction {frac:.3f} at {when}"


def test_altitude_matches_direct_ephem_observer():
    """The vectorised altitude must agree with a full per-point ephem Observer
    solve (geometric, refraction off) at scattered probe locations."""
    import ephem

    when = _utc(2026, 9, 10, 15, 30)
    gx, gy, alt, _, _ = astro._solar_altitude_grid(when, step=0.5)
    sun = ephem.Sun()
    for lat, lon in [(0.0, 0.0), (51.5, -0.1), (-33.9, 151.2), (35.0, 139.0),
                     (-70.0, 0.0), (64.0, -147.0)]:
        obs = ephem.Observer()
        obs.lat, obs.lon, obs.elevation = str(lat), str(lon), 0
        obs.pressure = 0                       # geometric, matches the grid
        obs.date = ephem.Date(when)
        sun.compute(obs)
        ref = np.degrees(float(sun.alt))
        # nearest grid node
        iy = int(round((lat + 90.0) / 0.5))
        ix = int(round((lon + 180.0) / 0.5))
        got = alt[iy, ix]
        assert abs(got - ref) < 0.6, f"({lat},{lon}) grid {got:.2f} vs ephem {ref:.2f}"


if __name__ == "__main__":
    import sys
    sys.exit(pytest.main([__file__, "-q"]))

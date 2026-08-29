"""The one-blend global view: the field without the chart.

THE RULES THESE PIN.

1. It is the ENGINE'S global sector, not a private one. build_tile re-targets
   through us_weather_maps' own apply_sector/_apply_region_patches, so what
   "global" means — the extent, the GFS base, the tier ladder — is stated in
   exactly one place and this path cannot drift from the drawn world chart.

2. The engine is BORROWED, never kept. weather_maps is process state shared
   with every chart render; build_tile must reset it on the way in and on
   every way out, success or failure.

3. No field is an ERROR, not a placeholder. A fabricated calm world looks
   plausible on screen, which is exactly why it must never exist.
"""
import json
import re

import numpy as np
import pytest

import fb_meso_global
import weather_maps as wm


def _world(nx=41, ny=21, u_ms=15.0):
    """A synthetic blend result over the global box, in the m/s the real
    blend returns (the chart converts to knots later — see
    generate_upper_air_map — and so does fb_meso_web.tile)."""
    lon = np.linspace(-180.0, 180.0, nx)
    lat = np.linspace(-85.0, 85.0, ny)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, u_ms)
    v = np.zeros_like(gx)
    z = np.zeros_like(gx)
    return gx, gy, z, u, v, z, z


def test_build_tile_runs_the_engines_own_global_sector(monkeypatch):
    seen = {}

    def fake_blend(level, extent):
        seen["level"] = level
        seen["extent"] = list(extent)
        return _world()

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    tile = fb_meso_global.build_tile(30000)
    assert seen["level"] == 30000
    # the extent came through apply_sector(GLOBAL_SECTOR), not a local copy
    assert seen["extent"] == [-180.0, 180.0, -85.0, 85.0]
    assert tile["name"] == fb_meso_global.GLOBAL_TILE_NAME
    ext = tile["extent"]
    assert ext[0] == -180.0 and ext[1] == 180.0


def test_the_field_survives_in_knots_within_a_knot(monkeypatch):
    """15 m/s in, ~29 kt out through the quantized wire — the same
    m/s-at-the-blend contract the drawn chart relies on."""
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world(u_ms=15.0))
    t = fb_meso_global.build_tile(30000)
    s = t["speed"]
    assert s is not None
    q = np.frombuffer(__import__("base64").b64decode(s["b64"]),
                      dtype="uint8").astype("float64")
    kt = s["lo"] + (q[q > 0] - 1) / 254.0 * (s["hi"] - s["lo"])
    assert abs(float(np.median(kt)) - 15.0 * 1.943844) < 1.0


def test_the_engine_is_reset_on_success_and_on_failure(monkeypatch):
    """Rule 2: a global build that leaves its tier ladder behind would
    silently re-blend the next regional chart (the leak test_global_blend
    pins for the drawn path)."""
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world())
    fb_meso_global.build_tile(30000)
    assert tuple(wm.UA_EXTRA_TIERS or ()) == ()

    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: (None,) * 7)
    with pytest.raises(RuntimeError, match="no field"):
        fb_meso_global.build_tile(30000)
    assert tuple(wm.UA_EXTRA_TIERS or ()) == ()


def test_emit_names_the_file_beside_the_stitch(tmp_path, monkeypatch):
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world())
    out = fb_meso_global.emit(str(tmp_path), 30000)
    assert out.endswith("global_300mb.html")
    data = json.loads(re.search(r'id="fb-data">(.*?)</script>',
                                open(out, encoding="utf-8").read(),
                                re.S).group(1).replace("<\\/", "</"))
    assert len(data["tiles"]) == 1
    assert data["meta"]["title"] == "Global 300 mb Wind"

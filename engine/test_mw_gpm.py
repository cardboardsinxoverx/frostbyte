"""The conical imagers for FrostByte Microwave (mw_gpm.py), offline.

The 1C files are synthetic, laid out as the L1C ATBD documents them (swath
groups S1..Sn, each with Latitude, Longitude and Tc[scan, pixel, channel],
missing = -9999.9), and NASA PPS is a stub session. They pin the plumbing;
the first real file (python engine/mw_gpm.py probe) is the check on the
layout itself.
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
import io
import math
import os
from datetime import datetime, timedelta, timezone

import h5py
import numpy as np
import pytest

import mw_gpm as G
import mw_raw as M

UTC = timezone.utc
_GMI = "/1C/GMI/1C.GPM.GMI.XCAL2016-C.20260923-S083500-E083959.V07A.RT-H5"


def _gmi_file(lat0=16.0, lon0=-102.0):
    """A GMI 1C segment over (lat0, lon0): S1 with 9 channels, 221 pixels a
    scan ~5 km apart, scans ~13 km apart; a cold 89 GHz ring and warm 37 GHz
    rain ring 50 km out, ocean polarized the way the real one is."""
    ns, npx = 180, 221
    x = (np.arange(npx) - 110) * 5.0
    y = (np.arange(ns) - 90) * 13.0
    X, Y = np.meshgrid(x, y)
    lat = lat0 + Y / 111.195
    lon = lon0 + X / (111.195 * math.cos(math.radians(lat0)))
    ring = np.exp(-((np.hypot(X, Y) - 50.0) / 15.0) ** 2)
    tc = np.zeros((ns, npx, 9), np.float32)
    tc[..., 5] = 205 + 60 * ring           # 37V: rain emission
    tc[..., 6] = 145 + 110 * ring          # 37H
    tc[..., 7] = 278 - 70 * ring           # 89V: ice scattering
    tc[..., 8] = 250 - 45 * ring           # 89H
    tc[90, 100:110, :] = -9999.9           # missing pixels mid-swath
    buf = io.BytesIO()
    with h5py.File(buf, "w") as h:
        g = h.create_group("S1")
        g["Latitude"] = lat.astype(np.float32)
        g["Longitude"] = lon.astype(np.float32)
        g["Tc"] = tc
        g2 = h.create_group("S2")          # present, unused here
        g2["Latitude"] = lat.astype(np.float32)
        g2["Longitude"] = lon.astype(np.float32)
        g2["Tc"] = np.full((ns, npx, 4), 260.0, np.float32)
    return buf.getvalue()


class _Resp:
    def __init__(self, status, text="", content=b""):
        self.status_code, self.text, self.content = status, text, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class _PPS:
    """A stand-in for the PPS server: wildcard listings and file bytes."""

    def __init__(self, files):
        self.files, self.asked = files, []

    def get(self, url, timeout=None):
        self.asked.append(url)
        if "*" in url:
            day = url.split("*")[1]
            hits = [p for p in self.files if day in p]
            return _Resp(200, "\n".join(hits)) if hits else _Resp(404)
        path = url.split("/text", 1)[1]
        return _Resp(200, content=self.files[path])


@pytest.fixture
def pps(monkeypatch, tmp_path):
    monkeypatch.setattr(G, "CACHE_DIR", str(tmp_path / "gpm"))
    monkeypatch.setattr(G, "_LISTS", {})
    monkeypatch.setenv("PPS_EMAIL", "evan@example.com")
    server = _PPS({_GMI: _gmi_file()})
    monkeypatch.setattr(G, "_session", lambda: server)
    return server


def test_a_1c_name_says_who_and_when():
    sat, sensor, s, e = G.parse_name(_GMI)
    assert (sat, sensor) == ("GPM", "GMI")
    assert s == datetime(2026, 9, 23, 8, 35, tzinfo=UTC)
    assert e == datetime(2026, 9, 23, 8, 39, 59, tzinfo=UTC)
    # An orbit that runs past midnight ends the next day.
    _, _, s, e = G.parse_name("1C.F17.SSMIS.XCAL2016-V.20260923-S231500-E005959.V07A.RT-H5")
    assert e - s == timedelta(hours=1, minutes=44, seconds=59)


def test_the_credential_is_the_registered_email(monkeypatch):
    monkeypatch.setenv("PPS_EMAIL", " evan@example.com ")
    assert G.credential() == "evan@example.com"
    monkeypatch.delenv("PPS_EMAIL")
    monkeypatch.setattr(G, "credential", lambda: None)
    assert not G.available()


def test_a_pass_is_found_fetched_once_and_read(pps):
    t = datetime(2026, 9, 23, 8, 37, tzinfo=UTC)
    assert G.files_for_pass("GPM", t) == [_GMI]
    sw = G.load_pass("GPM", t, 16.0, -102.0, half_deg=6.0)
    assert sw["sensor"] == "GMI" and set(sw["bands"]) == {"89", "37"}
    lat, lon, v, h = sw["bands"]["89"]
    assert len(lat) == len(v) > 1000
    assert np.nanmin(v) < 215 and np.isnan(v).any(), "fill -> NaN"
    fetched = [u for u in pps.asked if "*" not in u]
    G.load_pass("GPM", t, 16.0, -102.0, half_deg=6.0)
    assert [u for u in pps.asked if "*" not in u] == fetched, "fetched twice"


def test_the_pct_cancels_the_ocean_and_keeps_the_ice():
    v, h = np.array([275.0, 220.0]), np.array([245.0, 200.0])
    p = G.pct(v, h, "89")
    assert abs(p[0] - (1.818 * 275 - 0.818 * 245)) < 1e-9
    assert p[1] < p[0]
    assert abs(G.pct(np.array([210.0]), np.array([150.0]), "37")[0]
               - (2.18 * 210 - 1.18 * 150)) < 1e-9


def test_the_color_composite_is_red_where_the_ice_is():
    v = np.array([[278.0, 205.0]])
    h = np.array([[250.0, 190.0]])
    rgba = G.color_rgb(v, h, "89")
    assert rgba.shape == (1, 2, 4)
    assert rgba[0, 1, 0] > rgba[0, 0, 0], "more ice, more red"
    assert (rgba[..., 3] == 1).all()
    rgba = G.color_rgb(np.array([[np.nan]]), np.array([[250.0]]), "89")
    assert rgba[0, 0, 3] == 0


def test_a_gmi_pass_draws_its_products(pps, tmp_path, monkeypatch):
    import fb_banner
    monkeypatch.setattr(fb_banner, "LITE", True)
    t = datetime(2026, 9, 23, 8, 37, tzinfo=UTC)
    sw = G.load_pass("GPM", t, 16.0, -102.0, half_deg=6.0)
    lats, lons = M.grid_box(16.0, -102.0, half_deg=6.0, px=240)
    for prod in ("89", "89pct", "37pct"):
        g = M.product_grid(sw, prod, lats, lons)
        assert g.ndim == 2 and M.has_data(g), prod
    rgb = M.product_grid(sw, "color37", lats, lons)
    assert rgb.shape == (240, rgb.shape[1], 4)
    assert M.product_grid(sw, "183-1", lats, lons) is None, "not a GMI channel"
    g166 = M.product_grid(sw, "165", lats, lons)          # GMI's 166 GHz V
    assert g166.ndim == 2 and abs(np.nanmean(g166) - 260.0) < 1e-3
    assert M.product_label(sw, "165") == "166 GHz V"
    gh = M.product_grid(sw, "89H", lats, lons)
    gv = M.product_grid(sw, "89", lats, lons)
    assert np.nanmean(gh) < np.nanmean(gv), "H is the colder polarization"
    assert M.product_label(sw, "89H") == "89 GHz H"
    assert M.product_label(sw, "89pct") == "89 GHz PCT"
    out = str(tmp_path / "c37.png")
    info = M.render_pass(sw, "color37", out, "ep172026", "POLO", 16.0,
                         -102.0, half_deg=6.0, dpi=30, underlay=False,
                         grid=(lats, lons, rgb))
    assert info["coldest"] is None and info["platform_label"] == "GPM"
    assert os.path.getsize(out) > 3000


def test_ssmis_calls_its_89_what_it_is():
    sw = {"sensor": "SSMIS", "bands": {}}
    assert M.product_label(sw, "89") == "91 GHz V"
    assert M.product_label(sw, "color89") == "91 GHz color"


def test_without_pps_the_composites_say_what_they_need(monkeypatch, capsys):
    monkeypatch.setattr(M, "gpm_ready", lambda: False)
    monkeypatch.setattr(M, "find_passes", lambda *a, **k: [
        dict(platform="noaa-20", closest=datetime(2026, 9, 23, 8, 40,
                                                  tzinfo=UTC),
             lat=16.0, lon=-102.0, min_dist_km=100.0, label="NOAA-20")])
    monkeypatch.setattr(M, "storm_name", lambda sid: "POLO")
    assert M.build("ep172026", ["color37"]) == []
    out = capsys.readouterr().out
    assert "NASA PPS registration" in out


def test_which_birds_make_what():
    assert M.can_make("noaa-20", "89") and not M.can_make("noaa-20", "89pct")
    assert M.can_make("GPM", "color37") and M.can_make("GPM", "165")
    assert not M.can_make("GPM", "183-1") and M.can_make("F17", "183-1")
    assert M.can_make("metop-c", "89") and not M.can_make("metop-c", "89pct")
    assert M.can_make("wsfm", "color37") and not M.can_make("wsfm", "165")
    assert M.sensor_of("F17") == "SSMIS" and M.sensor_of("npp") == "ATMS"


def test_the_scan_ends_are_trimmed(pps):
    """The outermost footprints of a conical scan come in warm and noisy
    and drew a line down the swath edge; two are dropped off each end."""
    t = datetime(2026, 9, 23, 8, 37, tzinfo=UTC)
    raw = G.fetch(_GMI)
    lat, lon, v, h = G.read_band(raw, "GMI", "89", 16.0, -102.0, 30.0)
    assert len(v) == 180 * (221 - 2 * G.EDGE_TRIM)


def test_nrl_drops_the_conical_passes_only_with_pps(monkeypatch):
    """With a PPS registration FrostByte draws GMI / AMSR3 / MWI / SSMIS /
    MHS itself, so NRL's page drops those -- product by product, keeping
    what FrostByte does not make (MWI wind speed, MHS 190 GHz)."""
    import sat_tcweb as T
    monkeypatch.setattr(G, "available", lambda: True)
    rec = lambda sensor, prod: {"sensor": sensor, "product": prod}
    assert T.frostbyte_draws(rec("mwi", "color37"))
    assert T.frostbyte_draws(rec("gmi", "89H-Physical"))
    assert T.frostbyte_draws(rec("ssmis", "color91"))
    assert T.frostbyte_draws(rec("mhs", "157V"))
    assert not T.frostbyte_draws(rec("mwi", "windspeed"))
    assert not T.frostbyte_draws(rec("mhs", "190V"))
    assert not T.frostbyte_draws(rec("ssmis", "150H"))
    assert not T.frostbyte_draws(rec("ascatuhr", "windspeed"))
    monkeypatch.setattr(G, "available", lambda: False)
    assert not T.frostbyte_draws(rec("mwi", "color37")), "no PPS: NRL keeps it"
    assert T.frostbyte_draws(rec("atms", "89V")), "ATMS needs no account"

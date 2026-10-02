"""nexrad_nowcast: the newest scan carried forward on the motion the last
scans show. A blob that walks east across three synthetic scans is where
the walk says it will be an hour on; a lone scan is carried unmoved and
says so; the polar frame keeps the blob's strength; the panel serves the
leads it has and draws the ones it lacks, keyed by the scan they start
from."""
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
import os
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import nexrad_nowcast as NC

T0 = datetime(2026, 9, 30, 2, 0, tzinfo=timezone.utc)


def _scan(cx, cy, valid, peak=55.0, sigma_km=8.0):
    """A radial dict: a Gaussian blob at (cx, cy) km on a 0.5 deg x 1 km
    scan out to 230 km."""
    az = np.arange(721, dtype=float) * 0.5
    rng = np.arange(231, dtype=float)
    a = np.radians((az[:-1] + 0.25))[:, None]
    r = (rng[:-1] + 0.5)[None, :]
    x, y = r * np.sin(a), r * np.cos(a)
    z = peak * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * sigma_km ** 2))
    data = np.ma.masked_less(z.astype(np.float32), 5.0)
    return dict(kind="radial", az=az, rng=rng, data=data, rf=None, el=0.5,
                valid=valid, lat=35.23, lon=-101.71)


def _centroid(grid):
    m = grid >= 20.0
    yy, xx = np.nonzero(m)
    x = (xx.mean() + 0.5) * NC.GRID_KM - NC.GRID_HALF_KM
    y = NC.GRID_HALF_KM - (yy.mean() + 0.5) * NC.GRID_KM
    return x, y


def test_a_walking_blob_is_carried_where_the_walk_says():
    # 3 km east and 1 km north every 5 minutes: 0.6 / 0.2 km per minute.
    scans = [(T0 + timedelta(minutes=5 * k),
              _scan(-30.0 + 3.0 * k, 10.0 + 1.0 * k,
                    T0 + timedelta(minutes=5 * k))) for k in range(4)]
    g = NC.to_grid(scans[-1][1])
    cx, cy = _centroid(g)
    assert (cx, cy) == pytest.approx((-21.0, 13.0), abs=0.8)
    assert g.max() == pytest.approx(55.0, abs=1.5)
    frames, info = NC.nowcast(scans)
    assert [f[0] for f in frames] == [scans[-1][0] + timedelta(minutes=m)
                                      for m in NC.LEADS_MIN]
    assert not info["still"] and info["scans"] == 4
    d, kt = info["motion"]
    assert kt == pytest.approx(math.hypot(0.6, 0.2) * NC.KT_PER_KMMIN,
                               rel=0.25)
    assert d == pytest.approx((math.degrees(math.atan2(0.6, 0.2)) + 180) % 360,
                              abs=15)
    plus30 = NC.to_grid(frames[5][1])
    x, y = _centroid(plus30)
    assert (x, y) == pytest.approx((-21.0 + 18.0, 13.0 + 6.0), abs=3.0)
    assert plus30.max() == pytest.approx(55.0, abs=3.0)
    assert "+30 min" in frames[5][1]["bar"] and "kt" in frames[5][1]["bar"]
    assert frames[5][1]["valid"] == scans[-1][0] + timedelta(minutes=30)


def test_one_scan_or_a_still_scope_is_carried_unmoved_and_says_so():
    one = [(T0, _scan(0.0, 40.0, T0))]
    frames, info = NC.nowcast(one, leads=(5, 10))
    assert info["still"] and len(frames) == 2
    assert "carried unmoved" in frames[0][1]["bar"]
    g0 = NC.to_grid(one[0][1])
    assert _centroid(NC.to_grid(frames[1][1])) == pytest.approx(
        _centroid(g0), abs=0.6)
    assert NC.nowcast([]) == ([], {"scans": 0, "base": None, "motion": None,
                                   "still": True})
    # An empty scope: no block has echo, no motion.
    empty = dict(_scan(0.0, 40.0, T0), data=np.ma.masked_all((720, 230)))
    _f, info = NC.nowcast([(T0, empty), (T0 + timedelta(minutes=5), empty)],
                          leads=(5,))
    assert info["still"]


def test_the_panel_serves_the_leads_it_has_and_draws_the_rest(monkeypatch,
                                                              tmp_path):
    import radar_nexrad as rn
    said = []
    monkeypatch.setattr(rn, "_say", lambda tag, *p: said.append(
        (tag, " ".join(map(str, p)))))
    monkeypatch.setattr(rn, "panel_dir", lambda icao, code: str(tmp_path))
    files = [(f"Level3_AMA_N0B_20260930_02{m:02d}.nids", f"http://x/{m}")
             for m in (40, 45, 50)]
    monkeypatch.setattr(rn, "recent_nexrad_files",
                        lambda icao, code, n, **kw: list(files))
    monkeypatch.setattr(rn, "download_nids",
                        lambda url, fname, icao, code, **kw: fname)
    monkeypatch.setattr(rn, "read_level3", lambda path: _scan(
        -30.0 + 3.0 * (int(path[-9:-5]) - 240) / 5, 10.0,
        rn._parse_valid(path)))
    monkeypatch.setattr(rn, "_HAVE_WWA", False)
    drawn = []

    def fake_render(icao, code, ready, *a, **kw):
        outs = []
        for valid, job, out in ready:
            assert isinstance(job, rn.NowcastJob)
            assert job.decoded()["valid"] == valid
            open(out, "wb").write(b"png")
            drawn.append(valid)
            rn._say("PANEL_FRAME", valid.isoformat(), out)
            outs.append(out)
        return outs
    monkeypatch.setattr(rn, "_panel_render", fake_render)
    n = rn.panel("KAMA", "NOWC", 3)
    base = datetime(2026, 9, 30, 2, 50, tzinfo=timezone.utc)
    assert n == 3
    assert drawn == [base + timedelta(minutes=m) for m in (5, 10, 15)]
    frames = [t for tag, t in said if tag == "PANEL_FRAME"]
    assert [t.split(" ")[0] for t in frames] == [
        (base + timedelta(minutes=m)).isoformat() for m in (5, 10, 15)]
    assert any("kt" in t for tag, t in said if tag == "PANEL_NOTE")
    # Asked again before a new scan: replayed, nothing drawn.
    said.clear()
    drawn.clear()
    assert rn.panel("KAMA", "NOWC", 3) == 3
    assert drawn == [] and len([1 for tag, _t in said
                                if tag == "PANEL_FRAME"]) == 3
    # Every slot names the scan it starts from, not its own time alone.
    assert all(os.path.basename(p).startswith("kama_nowc_20260930_0250_f")
               for p in os.listdir(tmp_path))

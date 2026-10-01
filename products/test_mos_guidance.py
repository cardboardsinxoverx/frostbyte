#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
test_mos_guidance — the MOS chart draws what it was handed, offline.

A synthetic bundle (the shape fb_mos.guidance_bundle returns) goes through
generate() for one category guidance (MAV) and one value guidance (NBS),
and the saved figure is checked by census rather than by exit code: the
engine family's soft error handling has shipped gutted charts that "ran
fine" before. The house background and watermark are drawn as in
production; fb_watermark's texture no longer costs ~800 MB at save time.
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
import os
from datetime import datetime, timedelta, timezone

import pytest

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt                              # noqa: E402

import fb_mos                                                # noqa: E402
import mos_guidance as G                                     # noqa: E402

RUN = datetime(2026, 9, 30, 6, tzinfo=timezone.utc)


def _rows(model, step, n, **extra):
    out = []
    for i in range(n):
        t = RUN + timedelta(hours=6 + step * i)
        r = {"model": model, "station": "KDSM",
             "runtime_utc": RUN.strftime("%Y-%m-%dT%H:%M:00.000"),
             "ftime_utc": t.strftime("%Y-%m-%dT%H:%M:00.000"),
             "tmp": 60 + i % 8, "dpt": 55 + i % 5, "wsp": 5 + i % 7,
             "wdr": (180 + 20 * i) % 360}
        for k, fn in extra.items():
            v = fn(i, t)
            if v is not None:
                r[k] = v
        out.append(r)
    return out


def _six(val):
    return lambda i, t: val(i) if t.hour % 6 == 0 else None


MAV_ROWS = _rows(
    "GFS", 3, 21,
    cld=lambda i, t: ("OV", "BK", "SC", "FW", "CL")[i % 5],
    cig=lambda i, t: 1 + i % 8, vis=lambda i, t: 1 + i % 7,
    obv=lambda i, t: "BR", typ=lambda i, t: "R ",
    p06=_six(lambda i: 10 * (i % 10)), q06=_six(lambda i: i % 6),
    t06=_six(lambda i: f"{i % 20}/{i % 5}"),
    n_x=lambda i, t: 70 if t.hour == 0 else (50 if t.hour == 12 else None))

NBS_ROWS = _rows(
    "NBS", 3, 23,
    sky=lambda i, t: (i * 13) % 101, gst=lambda i, t: 10 + i % 9,
    tsd=lambda i, t: 2, dsd=lambda i, t: 2, t03=lambda i, t: i % 30,
    cig=lambda i, t: (-88 if i > 12 else 4 + i), vis=lambda i, t: 20 + 5 * i,
    p06=_six(lambda i: 90 - 4 * i), q06=_six(lambda i: 3 * i),
    t06_2=_six(lambda i: i), lcb=lambda i, t: 4 + i,
    txn=lambda i, t: 72 if t.hour == 0 else (48 if t.hour == 12 else None))


def _raw():
    times = [RUN + timedelta(hours=h) for h in range(0, 75)]
    return {"model": "gfs", "label": "GFS", "site": "KDSM", "run": RUN,
            "distance_km": 0.0, "pinned": True,
            "series": {"times": times,
                       "tmpf": [62 + (h % 24) / 3 for h in range(75)],
                       "dwpf": [55.0] * 75, "wspd_kt": [8.0] * 75,
                       "wdir": [200.0] * 75, "p01_in": [0.02] * 75,
                       "sky_pct": [70.0] * 75, "vis_mi": [None] * 75}}


def _obs():
    return [{"time": RUN + timedelta(hours=h), "tmpf": 61.0 + h,
             "dwpf": 56.0, "wspd": 7.0, "wgst": 15.0 if h == 3 else None,
             "wdir": 190.0, "cig_ft": 800.0, "vis_mi": 3.0, "fltcat": "IFR",
             "name": "Des Moines Intl, IA, US"} for h in range(1, 5)]


def _bundle(rows, guidance, raw=True, obs=True):
    b = fb_mos.bulletin(rows, guidance, lon=-93.65)
    return {"station": "KDSM", "lat": 41.53, "lon": -93.65, "bulletin": b,
            "raw": _raw() if raw else None, "obs": _obs() if obs else []}


@pytest.fixture
def census(monkeypatch):
    """Run generate() and keep the figure it saved, for counting."""
    kept = {}
    real = G.plt.close

    def keep(fig=None):
        if fig is not None:
            kept["fig"] = fig
        return real(fig)
    monkeypatch.setattr(G.plt, "close", keep)
    return kept


def _texts(fig):
    out = []
    for ax in fig.axes:
        out += [t.get_text() for t in ax.texts]
    return out


def test_mav_draws_every_layer(tmp_path, census, capsys):
    path = G.generate(_bundle(MAV_ROWS, "MAV"), str(tmp_path / "mav.png"))
    assert os.path.getsize(path) > 50_000
    assert f"✅ Saved: {path}" in capsys.readouterr().out
    fig = census["fig"]
    texts = _texts(fig)
    for code in ("X/N", "TMP", "DPT", "CLD", "WDR", "WSP", "P06", "Q06",
                 "T06", "CIG", "VIS", "OBV"):
        assert code in texts, f"bulletin row {code} missing"
    # four panels + the flight ribbon + table + key + the banner spacer
    assert len([a for a in fig.axes if a.get_visible()]) >= 7
    temp = fig.axes[0]
    assert len(temp.lines) >= 4, "MOS T/Td and raw T/Td"
    assert any(c.get_offsets().shape[0] == 4 for c in temp.collections), \
        "the METAR dots"
    labels = [t.get_text() for t in temp.get_legend().get_texts()]
    assert "MAV temperature" in labels and "GFS raw" in labels
    wind = fig.axes[1]
    assert any(type(c).__name__ == "Barbs" for c in wind.collections)
    # the WDR row writes the bulletin's two digits
    assert "02" in texts or "04" in texts


def test_nbs_draws_its_spread_and_amounts(tmp_path, census):
    G.generate(_bundle(NBS_ROWS, "NBS"), str(tmp_path / "nbs.png"))
    fig = census["fig"]
    texts = _texts(fig)
    for code in ("TXN", "TSD", "SKY", "GST", "T03", "T06", "CIG", "VIS",
                 "LCB"):
        assert code in texts, f"bulletin row {code} missing"
    assert "−88" in texts, "unlimited ceiling is written as the bulletin does"
    temp = fig.axes[0]
    assert any(type(c).__name__ in ("PolyCollection", "FillBetweenPolyCollection")
               for c in temp.collections), "the ±1σ band"
    labels = [t.get_text() for t in temp.get_legend().get_texts()]
    assert "±1σ (NBM)" in labels


def test_guidance_without_ceilings_has_no_ribbon(tmp_path, census):
    rows = [dict(r) for r in MAV_ROWS]
    for r in rows:
        r.pop("cig", None)
        r.pop("vis", None)
    G.generate(_bundle(rows, "MAV", raw=False, obs=False),
               str(tmp_path / "bare.png"))
    fig = census["fig"]
    ylabels = [a.get_ylabel() for a in fig.axes]
    assert "Flight\ncategory" not in ylabels


def test_the_chart_stands_without_raw_or_obs(tmp_path, census):
    G.generate(_bundle(MAV_ROWS, "MAV", raw=False, obs=False),
               str(tmp_path / "alone.png"))
    labels = [t.get_text() for t in census["fig"].axes[0].get_legend()
              .get_texts()]
    assert not any("raw" in l for l in labels)


def test_a_station_with_no_bulletin_exits_nonzero(monkeypatch, capsys):
    def nope(*a, **k):
        raise fb_mos.MOSError("No GFS MOS (MAV) for KZZZ.")
    monkeypatch.setattr(G.fb_mos, "guidance_bundle", nope)
    assert G.main(["KZZZ"]) == 1
    assert "❌ No GFS MOS (MAV) for KZZZ." in capsys.readouterr().out


def test_a_bad_raw_model_is_refused():
    with pytest.raises(SystemExit):
        G.main(["KDSM", "--raw", "ecmwf"])

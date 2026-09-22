#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_space_web.py — the Space & Astro tab, as pages instead of pictures.

Four rows in that tab, three pages out of it, and the split is not
arbitrary — it is what the DATA is:

    the globe      aurora, MUF, foF2, D-RAP.  Four global scalar fields on
                   one lat/lon grid.  A field on a sphere is what the
                   mesoanalysis viewer already flies, so these ship as
                   layer-tagged tiles into gui_web/meso_globe.html and cost
                   almost no new code.  The aurora "polar disc" the tab
                   renders as a PNG is not a product here, it is where the
                   camera happens to be pointed — press N and you are
                   looking at it, and you can spin off it.

    the dashboard  X-ray, Kp, solar wind, protons, NOAA scales, band
                   ratings.  Time series and status, no geography at all.
                   A globe would be a lie about the shape of this data, so
                   it gets its own page (gui_web/space_wx.html).

    the sky        the Live Sky dome, coupled to an earth.  See
                   fb_space_sky.py — it is a big enough idea to keep out of
                   this file.

WHY THE FIELDS BELONG TOGETHER ON ONE GLOBE
-------------------------------------------
Because the questions cross. "Is the aurora going to be overhead" and "is
the D-region eating my 40 m" are the same solar event read through two
instruments, and on the drawn products they are two PNGs you hold up next
to each other. As layers on one sphere they are a radio button apart, over
the same coastlines, at the same zoom, with the terminator in the same
place — and the terminator is what ties them, because D-RAP absorption is a
DAYSIDE effect and the aurora is a nightside one.

WHAT STAYS IN PYTHON
--------------------
The same rule fb_meso_web states and for the same reason: Python computes,
the browser draws. Every fetcher, every grid, every colormap here is the
one the drawn chart uses — imported from space_wx and radio_hf rather than
reimplemented, so a ramp that changes on the chart changes here. The one
thing the browser is trusted with is INTERPOLATION: the subsolar track is
sampled by ephem in this module and handed over as a table, and the page
walks it. That is arithmetic between two known points, not astronomy.

    python fb_space_web.py <out_dir> [layer ...]   # prints GLOBE_READY <path>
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

import logging
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np

import fb_meso_web
import fb_web_assets

logger = logging.getLogger(__name__)

BASENAME = "space_astro_globe"

# The layers the rack offers, in the order it offers them. Rank rather than
# dict order because the viewer sorts the menu by `layer_rank` (the tiles
# themselves are sorted by area for painting, which would otherwise decide
# the menu order — see meso_globe.html's buildRack).
LAYERS = ("aurora", "muf", "fof2", "drap")
# what to call each feed when it has to be named to a reader
LAYER_NAMES = {"aurora": "OVATION aurora", "muf": "MUF", "fof2": "foF2",
               "drap": "D-RAP"}

# How finely the subsolar track is sampled for the page's terminator, and
# how far either side of the build it runs. Ten minutes is far finer than
# it needs to be: the subsolar point moves 2.5 degrees of longitude in that
# time along a path whose curvature is a season long, so linear
# interpolation between two samples is wrong by well under a thousandth of
# a degree. It is cheap (289 pairs, ~7 KB) and it means the scrub can go
# anywhere in the window without asking Python anything.
SUN_STEP_MIN = 10
SUN_SPAN_H = 24


def _ramp(cmap, n=32):
    """A matplotlib colormap as the viewer's RGB stop list."""
    return [[int(round(c * 255)) for c in cmap(t)[:3]]
            for t in np.linspace(0.0, 1.0, n)]


# ====================================================================
# THE SUBSOLAR TRACK
# ====================================================================
def sun_track(t0=None, span_h=SUN_SPAN_H, step_min=SUN_STEP_MIN):
    """Where the Sun is overhead, sampled over ±`span_h` about `t0`.

    ephem answers this, not a series expansion in the page, for the reason
    every other number in the suite comes from Python: there is one
    ephemeris in this app and the sky panels are drawn from it. What the
    page gets is a table and a rule for reading between its entries.

    Returned as {"t0": epoch seconds, "step": seconds, "sub": [[lat, lon],
    ...]} with longitude UNWRAPPED — it decreases monotonically at ~0.25
    deg/min, and a table that jumped +360 in the middle would have the
    viewer interpolate a body streaking backwards across the map every
    24 h. The page takes it mod 360 after interpolating instead.
    """
    import ephem
    t0 = t0 or datetime.now(timezone.utc)
    n = int(2 * span_h * 60 / step_min) + 1
    start = t0 - timedelta(hours=span_h)
    obs = ephem.Observer()
    obs.pressure = 0
    sun = ephem.Sun()
    out, prev = [], None
    for i in range(n):
        when = start + timedelta(minutes=i * step_min)
        obs.date = ephem.Date(when.replace(tzinfo=None))
        sun.compute(obs)
        # The subsolar point: declination is the latitude outright, and the
        # longitude is where the Greenwich hour angle puts it.
        gha = float(obs.sidereal_time()) - float(sun.ra)
        lat = float(sun.dec) * 180.0 / np.pi
        lon = -(gha * 180.0 / np.pi)
        lon = (lon + 180.0) % 360.0 - 180.0
        if prev is not None:                 # unwrap, see the docstring
            while lon - prev > 180.0:
                lon -= 360.0
            while prev - lon > 180.0:
                lon += 360.0
        prev = lon
        out.append([round(lat, 4), round(lon, 4)])
    return {"t0": int(start.replace(tzinfo=timezone.utc).timestamp()),
            "step": int(step_min * 60),
            "now": int(t0.replace(tzinfo=timezone.utc).timestamp()),
            "sub": out}


# ====================================================================
# WHAT IS COMING, AS OPPOSED TO WHAT IS HERE
# ====================================================================
# THE ONE THING THE OVAL CANNOT TELL YOU. OVATION is a nowcast, and it is
# already driven by the solar wind — so putting Bz beside it as a second
# opinion would be double-counting the same measurement. What the wind adds
# is TIME: it is measured at L1, a million and a half kilometres upstream,
# and SWPC publishes both when it was measured and when it will arrive.
# Right now that gap is around fifty minutes. So this answers "is it about
# to get better or worse", which the oval structurally cannot.
#
# The index is the NEWELL COUPLING FUNCTION (Newell et al. 2007),
#
#     dPhi_MP/dt  =  v^(4/3) . Bt^(2/3) . sin^(8/3)(theta_c / 2)
#
# and it is used here rather than Bz alone for a specific reason: it is the
# same quantity OVATION is driven by. So "the coupling is climbing" is a
# statement about the model's own input, not a parallel forecast of our own
# invention — and Bz alone would miss both a fast stream with a weak field
# and a slow one with a strong one.
SWPC_PROPAGATED = "/products/geospace/propagated-solar-wind.json"

# How far back the trend is measured. An hour is long enough to see a real
# turn and short enough that a turn does not get averaged away by the calm
# that preceded it.
LEAD_TREND_MIN = 60


def solar_wind_lead():
    """The solar wind at L1, when it lands, and which way the coupling is
    going. None when the feed does not answer.

    Never fatal, like every other feed on these pages: a sky with no
    forecast line on it is still a sky.
    """
    import space_wx
    try:
        d = space_wx._swx_get_json(SWPC_PROPAGATED)
    except Exception as e:                                     # noqa: BLE001
        logger.info("solar wind: %s", e)
        return None
    if not d or not isinstance(d[0], list):
        return None
    hdr = [str(c).strip() for c in d[0]]
    ix = {c: i for i, c in enumerate(hdr)}
    need = ("time_tag", "speed", "density", "by", "bz", "bt",
            "propagated_time_tag")
    if any(c not in ix for c in need):
        logger.info("solar wind: the feed's columns moved (%s)", hdr)
        return None

    def _num(row, key):
        try:
            v = float(row[ix[key]])
            return v if np.isfinite(v) else None
        except Exception:                                      # noqa: BLE001
            return None

    rows = []
    for r in d[1:]:
        t = space_wx._swx_iso(r[ix["time_tag"]])
        ta = space_wx._swx_iso(r[ix["propagated_time_tag"]])
        v = _num(r, "speed"); by = _num(r, "by"); bz = _num(r, "bz")
        if t is None or v is None or by is None or bz is None:
            continue
        rows.append({"t": t, "arr": ta, "v": v, "by": by, "bz": bz,
                     "bt": _num(r, "bt"), "n": _num(r, "density")})
    if not rows:
        return None

    def coupling(r):
        """Newell 2007, in its own arbitrary units. The clock angle is
        measured from NORTHWARD, so a due-south field is pi and drives
        hardest — which is the whole asymmetry the sin^(8/3) encodes."""
        theta = np.arctan2(r["by"], r["bz"])
        bt = np.hypot(r["by"], r["bz"])
        return (abs(r["v"]) ** (4.0 / 3.0) * bt ** (2.0 / 3.0)
                * abs(np.sin(theta / 2.0)) ** (8.0 / 3.0))

    now_c = coupling(rows[-1])
    cutoff = rows[-1]["t"] - timedelta(minutes=LEAD_TREND_MIN)
    prior = [coupling(r) for r in rows if r["t"] < cutoff] or \
            [coupling(r) for r in rows[:max(1, len(rows) // 2)]]
    base = float(np.mean(prior))
    last = rows[-1]
    lead = None
    if last["arr"] is not None:
        lead = (last["arr"] - datetime.now(timezone.utc)).total_seconds() / 60.0
    return {
        "bz": round(last["bz"], 2),
        "bt": round(last["bt"], 2) if last["bt"] is not None else None,
        "speed": round(last["v"], 0),
        "density": round(last["n"], 2) if last["n"] is not None else None,
        "coupling": round(float(now_c), 1),
        "baseline": round(base, 1),
        # >1 rising, <1 easing. Guarded against a dead-calm baseline, where
        # a ratio is meaningless and any south turn is a big one.
        "trend": round(float(now_c / base), 2) if base > 1e-6 else None,
        "measured": last["t"].strftime("%d %b %H%MZ"),
        "arrives": (last["arr"].strftime("%d %b %H%MZ")
                    if last["arr"] is not None else None),
        "lead_min": round(lead) if lead is not None else None,
        # AND THE ARRIVAL AS AN INSTANT, because "arriving in 50 min" is a
        # countdown and the page it is baked into stays open for hours. A
        # formatted string can only be read; this can be counted down, and
        # the sky page does, so the heading cannot go on promising a
        # landing that happened while the reader was looking at it.
        "arrives_at": (last["arr"].timestamp()
                       if last["arr"] is not None else None),
    }


# ====================================================================
# THE FIELD LAYERS
# ====================================================================
def aurora_tile():
    """OVATION aurora probability, as the globe's aurora layer.

    The feed is a 1-degree world grid already — the polar discs the drawn
    product makes are a PROJECTION of this, not a different dataset, which
    is exactly why one globe layer replaces both hemispheres' PNGs.

    Zero is shipped as no-data rather than as the bottom of the ramp. Over
    most of the planet the OVATION probability is a flat 0 %, and painting
    that would put a dark green wash over the whole earth to say "no
    aurora here" — the chart draws from 2 % up for the same reason.
    """
    import space_wx
    d = space_wx.fetch_ovation()
    if d is None:
        return None
    prob = np.asarray(d["prob"], dtype="float64")          # (181, 360)
    # The feed runs lon 0..359; the viewer's world is -180..180, so roll the
    # prime meridian to the middle rather than shipping a tile whose extent
    # straddles the dateline.
    prob = np.roll(prob, 180, axis=1)
    prob = np.concatenate([prob, prob[:, :1]], axis=1)     # close the seam
    gx, gy = np.meshgrid(np.arange(-180.0, 180.1, 1.0),
                         np.arange(-90.0, 91.0, 1.0))
    fld = np.where(prob < 1.0, np.nan, prob)
    # THE EQUATOR IS NOT AURORAL. OVATION's file carries a few percent
    # along its latitude 0 and -1 rows on most days -- an artifact of the
    # feed, hundreds of cells at 2-3 % with nothing between there and 45
    # degrees -- and the drawn product never showed it because its polar
    # discs stop at 50. The globe shows the whole planet, and drew a green
    # arc through Bogota. No oval reaches within ten degrees of the
    # equator; nothing real is lost.
    fld = np.where(np.abs(gy) < 10.0, np.nan, fld)
    if not np.isfinite(fld).any():
        # A genuinely quiet planet still deserves the layer, or the rack
        # row disappears on the calmest days and the reader is left
        # wondering whether the feed broke.
        fld = np.where(prob < 0.0, np.nan, prob)
    src = "NOAA SWPC OVATION Prime"
    if d.get("stale"):
        src += " (cached)"
    t = fb_meso_web.tile(
        gx, gy, None, None,
        name="Aurora probability",
        source=src,
        step_deg=1.0,
        field=fld,
        fmeta={"label": "Aurora probability (%)", "lo": 0.0, "hi": 100.0,
               "ramp": _ramp(space_wx.get_aurora_cmap(), 48),
               "alpha": 0.85,
               "ticks": [float(v) for v in space_wx.AURORA_LEVELS]})
    t["layer"] = "aurora"
    t["layer_label"] = "\U0001f7e2 Aurora"
    t["layer_rank"] = 0
    t["valid"] = _stamp(d.get("fcst_dt"))
    return t


def _kc2g_tile(kind):
    """MUF(3000) or foF2 from the kc2g/IRI-2020 nowcast.

    radio_hf reconstructs the field from the published iso-contours; that
    reconstruction is the product, so it is imported rather than repeated —
    a smoothing constant that changes there must change here.
    """
    import radio_hf
    spec = radio_hf.KC2G_SPEC[kind]
    feats, stale = radio_hf._fetch_kc2g(spec["stem"])
    if feats is None:
        return None
    gx, gy, fld = radio_hf._kc2g_field(feats)
    lv = [float(v) for v in spec["levels"]]
    src = "prop.kc2g.com — GIRO ionosondes in IRI-2020"
    if stale:
        src += " (cached)"
    t = fb_meso_web.tile(
        gx, gy, None, None,
        name=spec["title"],
        source=src,
        step_deg=1.0,
        field=fld,
        fmeta={"label": spec["label"], "lo": lv[0], "hi": lv[-1],
               "ramp": _ramp(radio_hf.get_hf_cmap(), 48),
               "alpha": 0.85, "ticks": lv})
    # The band edges are the only contours worth drawing on these: a reader
    # is not asking "what is the MUF", they are asking "is 20 m open", and
    # that is one line. The rest of the ladder is the fill's job.
    t["iso"] = _iso_lines(gx, gy, fld, spec["band_edges"])
    t["iso_unit"] = "MHz"
    t["iso_step"] = None
    t["iso_label"] = "Band edges"
    t["layer"] = kind
    t["layer_label"] = ("\U0001f4fb MUF(3000)" if kind == "muf"
                        else "\U0001f4e1 foF2")
    t["layer_rank"] = 1 if kind == "muf" else 2
    t["valid"] = _stamp(datetime.now(timezone.utc))
    return t


def drap_tile():
    """SWPC D-RAP: the highest frequency the D region is absorbing.

    Masked below 1 MHz like the chart. Everywhere quiet reads 0, and a
    world painted in the bottom of a blackout ramp would say "absorption
    everywhere" when it means the opposite.
    """
    import radio_hf
    d = radio_hf._fetch_drap()
    if d is None:
        return None
    lats = np.asarray(d["lats"], dtype="float64")
    grid = np.asarray(d["grid"], dtype="float64")
    # ASCENDING LATITUDE, because the viewer assumes it. SWPC's ASCII grid
    # runs north to south, and a tile whose extent reads 89..-89 is drawn
    # by the sheet path with row 0 at the SOUTHERN edge: an R-scale event
    # over Denver painted over the South Pacific. Quiet days hid it, since
    # a quiet grid ships fieldless.
    if len(lats) > 1 and lats[0] > lats[-1]:
        lats = lats[::-1]
        grid = grid[::-1]
    gx, gy = np.meshgrid(np.asarray(d["lons"], dtype="float64"), lats)
    fld = np.where(grid < 1.0, np.nan, grid)
    lv = [1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 7.0, 10.0, 15.0, 20.0, 25.0, 30.0]
    # A QUIET PLANET IS AN ANSWER, and it is the usual one — most days the
    # whole grid is under the 1 MHz mask. The layer still ships, still
    # switches, and paints nothing, because nothing IS what is being
    # absorbed; what it must not do is look like a feed that failed. So the
    # name carries the verdict, and the tile goes out fieldless rather than
    # washing the earth in the bottom of a blackout ramp to say "no
    # blackout".
    quiet = not np.isfinite(fld).any()
    name = ("HF radio blackout — none in progress" if quiet
            else "HF radio blackout")
    src = "NOAA SWPC D-RAP (DRAP2) — " + str(d.get("xray", ""))
    if d.get("stale"):
        src += " (cached)"
    t = fb_meso_web.tile(
        gx, gy, None, None,
        name=name,
        source=src,
        step_deg=1.0,
        field=(None if quiet else fld),
        fmeta={"label": "Highest affected frequency (MHz)",
               "lo": lv[0], "hi": lv[-1],
               "ramp": _ramp(radio_hf.get_drap_cmap(), 48),
               "alpha": 0.85, "ticks": lv})
    t["iso"] = [] if quiet else _iso_lines(gx, gy, fld, [5.0, 15.0])
    t["iso_unit"] = "MHz"
    t["iso_label"] = "Absorption edges"
    t["layer"] = "drap"
    t["layer_label"] = ("\U0001f4a5 HF blackout · quiet" if quiet
                        else "\U0001f4a5 HF blackout")
    t["layer_rank"] = 3
    t["valid"] = _stamp(d.get("valid_dt"))
    return t


def _iso_lines(gx, gy, fld, levels, key=None):
    """Contours of a field as lon/lat runs the viewer can stroke.

    The storm globe's tracer, not a second one: it traces with contourpy on
    the thinned grid and simplifies by SHAPE rather than by stride, which is
    the difference between a band edge that keeps its bends and one that
    reads as a polygon when you scroll in. Borrowed rather than copied for
    the reason this suite borrows everything — a fix to how a contour is
    described should not have to be made twice.
    """
    try:
        import fb_storm_globe
        return fb_storm_globe._iso_lines(gx, gy, fld,
                                        [float(v) for v in levels],
                                        step_deg=1.0, key=key)
    except Exception as e:                                     # noqa: BLE001
        logger.info("space globe: contours skipped (%s)", e)
        return []


def _stamp(dt):
    """A feed's valid time in the suite's stamp form, or ''."""
    try:
        return dt.strftime("%d %b %Y %H%MZ")
    except Exception:                                          # noqa: BLE001
        return ""


_BUILDERS = {"aurora": aurora_tile,
             "muf": lambda: _kc2g_tile("muf"),
             "fof2": lambda: _kc2g_tile("fof2"),
             "drap": drap_tile}


# ====================================================================
# THE PAGE
# ====================================================================
def build_payload(want=LAYERS, progress=None):
    """Every layer that answered, plus the terminator table and the chrome.

    A feed that is down is ABSENT, not empty: the rack builds its menu from
    the tiles that arrived, so a dead OVATION means no aurora row rather
    than a row that paints nothing. The page is still worth opening on the
    other three.
    """
    want = [w for w in (want or LAYERS) if w in _BUILDERS]
    tiles = []
    missing = []
    for i, key in enumerate(want):
        if progress:
            progress(0.1 + 0.7 * i / max(len(want), 1), f"Fetching {key}…")
        try:
            t = _BUILDERS[key]()
        except Exception as e:                                 # noqa: BLE001
            logger.warning("space globe: %s failed (%s)", key, e)
            missing.append(key)
            continue
        if t is None:
            logger.warning("space globe: %s unavailable", key)
            missing.append(key)
            continue
        tiles.append(t)
    if not tiles:
        raise RuntimeError("no Space & Astro feed answered — nothing to build")
    if progress:
        progress(0.85, "Computing the terminator…")
    # THE SOURCE LINE CREDITS WHAT ARRIVED, AND NAMES WHAT DID NOT. A
    # constant line naming all four feeds over a page missing one of them
    # was the only place the reader could have learned it, and it said the
    # opposite; the dashboard already counts its feeds on its footer, and
    # this is the globe's version of the same honesty.
    seen = []
    for t in tiles:
        s = str(t.get("source") or "").replace(" (cached)", "")
        if s and s not in seen:
            seen.append(s)
    source = " · ".join(seen + ["subsolar track by PyEphem"])
    if missing:
        source += " · not answering: " + ", ".join(
            LAYER_NAMES.get(k, k) for k in missing)
    meta = {
        "title": "Space & Astro — Aurora, HF Propagation & the Terminator",
        "source": source,
        # the feeds that did not answer, by key, for the panel and the tests
        "missing": missing,
        "valid": datetime.now(timezone.utc).strftime("%d %b %Y %H%MZ"),
        # The terminator layer. Its presence is what turns the switch on in
        # the viewer — a page built without a track simply has no sun row.
        "sun": sun_track(),
        # THE RELIEF IS THE GROUND AT EVERY ZOOM. The first cut argued the
        # other way -- that these products are read against darkness -- and
        # then shipped the relief anyway, because every globe does; so the
        # whole planet showed terrain under the oval while scrolling in over
        # a continent turned the earth black with coastlines on it, and
        # "None (terrain)" showed none. One ground, everywhere the field is
        # absent, is what the viewer's bare_relief does and what the storm
        # and imagery globes already ask for. The oval at 0.85 and the
        # night wash go over it the same at every zoom.
        "bare_relief": True,
        # This globe's own sketch shelf: every globe page shares one
        # file:// localStorage, and without a key of its own it opened
        # wearing the Mesoanalysis globe's pencil marks (see _skKey in
        # meso_globe.html).
        "sketch_key": "space",
    }
    try:
        import fb_meso_global
        meta = fb_meso_global._relief_meta(meta)
    except Exception as e:                                     # noqa: BLE001
        logger.info("space globe: terrain base unavailable (%s)", e)
    return fb_web_assets.clean({
        "meta": meta,
        "theme": fb_meso_web.theme(),
        "tiles": sorted(tiles, key=lambda t: -t["area"]),
    })


def emit(out_dir, basename=BASENAME, want=LAYERS, progress=None):
    """Write `<out_dir>/<basename>.html` and return the path."""
    os.makedirs(out_dir, exist_ok=True)
    return fb_meso_web.write_viewer(
        build_payload(want, progress),
        os.path.join(out_dir, basename + ".html"))


# ====================================================================
# THE DASHBOARD
# ====================================================================
# Which N0NBH index tiles the page shows, and in what order — the drawn
# bands panel's own left column (space_wx.render_bands), so the two say the
# same things in the same order.
DASH_INDICES = [("Solar flux", "solarflux", ""),
                ("Sunspots", "sunspots", ""),
                ("A-index", "aindex", ""),
                ("K-index", "kindex", ""),
                ("X-ray", "xray", ""),
                ("Proton flux", "protonflux", ""),
                ("Solar wind", "solarwind", " km/s"),
                ("Bz (IMF)", "magneticfield", " nT"),
                ("Aurora", "aurora", "")]

# The bands the ratings grid has rows for, day and night. N0NBH keys them by
# the label it publishes, so these ARE the feed's names and not a prettier
# set of our own — a renamed band would otherwise silently read blank.
DASH_BANDS = ["80m-40m", "30m-20m", "17m-15m", "12m-10m"]


def _ms(dt):
    """A datetime on the wire as epoch milliseconds, which is what a
    JavaScript Date takes. None stays None."""
    try:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:                                          # noqa: BLE001
        return None


def _f(v, nd):
    """A float for the wire, or None where the feed had nothing."""
    try:
        f = float(v)
    except Exception:                                          # noqa: BLE001
        return None
    return round(f, nd) if np.isfinite(f) else None


def _series(pair, keep=None):
    """A (times, values) fetch as {"t": [...], "v": [...]}, or None.

    `keep` thins to at most that many points. The X-ray feed is a sample a
    minute over six hours and the page draws it into a panel a few hundred
    pixels wide, so shipping all of it is bytes nobody can see; the thinning
    keeps the LAST point exactly, because the last point is the one the
    status strip reads the current flare class off.
    """
    if not pair:
        return None
    ts, vs = pair
    if not len(ts):
        return None
    idx = range(len(ts))
    if keep and len(ts) > keep:
        step = int(np.ceil(len(ts) / float(keep)))
        idx = list(range(0, len(ts) - 1, step)) + [len(ts) - 1]
    # SIGNIFICANT FIGURES, NOT DECIMAL PLACES. Six decimals is plenty for a
    # wind speed and nothing at all for an X-ray flux: a B3 day is 3e-7
    # W/m2, which rounds to 0.0 and vanishes from a log axis -- the GOES
    # panel drew one dash at C while the chip beside it said B3.4. Five
    # significant figures keep every feed's shape at a sixth of the bytes
    # a raw double costs.
    return {"t": [_ms(ts[i]) for i in idx],
            "v": [(None if not np.isfinite(vs[i]) else float("%.5g" % float(vs[i])))
                  for i in idx]}


def kp_forecast_rows(kpfc):
    """SWPC's 3-day Kp table as the page's forecast bars.

    THE FEED'S 'observed' COLUMN IS A WORD -- 'observed', 'estimated' or
    'predicted' -- and bool() of any word is True, so every row was flagged
    observed and the page's forecast loop, which skips observed rows, drew
    nothing: three empty days behind the '+3 d forecast' button. Only the
    rows SWPC calls observed are; the current day's 'estimated' periods are
    a forecast too and go on the page as one, with the word itself alongside
    for anyone who wants to tell them apart.
    """
    import space_wx
    fc = []
    for r in (kpfc or []):
        word = str(r.get("observed") or "").strip().lower()
        fc.append({"t": _ms(r.get("t")), "kp": r.get("kp"),
                   "observed": word == "observed",
                   "status": word or None,
                   "color": space_wx._kp_color(float(r.get("kp") or 0))})
    return fc


def dashboard_payload(progress=None):
    """Every space-weather feed the drawn dashboard reads, as one wire object.

    Same fetchers, same classification, same colours: space_wx is imported
    rather than re-implemented, so the page and the PNG cannot disagree
    about what a C1.4 is or what colour a G3 wears. Every feed is optional
    and a dead one leaves its panel to say so — which is the drawn
    dashboard's rule too ("a missing one leaves its panel annotated but
    never aborts the render").
    """
    import space_wx
    if progress:
        progress(0.15, "Fetching GOES X-ray / Kp…")
    xray = space_wx.fetch_xray()
    kp1m = space_wx.fetch_kp_1m()
    kpfc = space_wx.fetch_kp_forecast()
    if progress:
        progress(0.40, "Fetching solar wind / protons…")
    wind = space_wx.fetch_solar_wind()
    prot = space_wx.fetch_protons()
    if progress:
        progress(0.65, "Fetching NOAA scales / N0NBH…")
    scales = space_wx.fetch_scales()
    n0 = space_wx.fetch_n0nbh()

    # ---- the status strip: the six NOAA scales, coloured as the chart ----
    strip = []
    for letter, nm in (("R", "Radio blackouts"), ("S", "Solar radiation"),
                       ("G", "Geomagnetic storms")):
        blk = (scales or {}).get(letter) if scales else None
        sc = blk.get("Scale") if isinstance(blk, dict) else None
        code = (letter + str(int(float(sc)))) if sc not in (None, "") \
            else letter + "?"
        strip.append({"letter": letter, "name": nm, "code": code,
                      "text": (blk or {}).get("Text", "") if isinstance(blk, dict)
                              else "",
                      "color": space_wx._scale_color(
                          sc if sc not in (None, "") else 0)})

    # ---- what it is doing RIGHT NOW, for the chips over the panels ------
    now = {}
    if xray and len(xray[1]):
        now["flare"] = space_wx.flare_class(xray[1][-1])
        now["xray"] = float(xray[1][-1])
    if kp1m and len(kp1m[1]):
        kv = float(kp1m[1][-1])
        now["kp"] = round(kv, 2)
        now["kp_color"] = space_wx._kp_color(kv)
    if wind and len(wind.get("speed", [])):
        now["speed"] = round(float(wind["speed"][-1]), 1)
        now["bz"] = round(float(wind["bz"][-1]), 2)
    if prot and len(prot[1]):
        now["proton"] = float(prot[1][-1])

    # ---- the Kp forecast, as bars beside the observed trace -------------
    fc = kp_forecast_rows(kpfc)

    # ---- N0NBH: the index tiles and the day/night band grid -------------
    idx = [{"label": lab, "value": (n0 or {}).get(key), "unit": unit}
           for lab, key, unit in DASH_INDICES]
    grid = []
    for b in DASH_BANDS:
        row = {"band": b}
        for when in ("day", "night"):
            row[when] = ((n0 or {}).get("bands") or {}).get((b, when))
        grid.append(row)
    vhf = [{"what": k[0], "where": k[1], "rating": v}
           for k, v in sorted(((n0 or {}).get("vhf") or {}).items())]

    return fb_web_assets.clean({
        "meta": {
            "title": "Space Weather — Solar Wind, Kp, X-ray & HF Bands",
            "subtitle": ("NOAA SWPC (GOES X-ray, planetary Kp, propagated "
                         "solar wind, integral protons, R/S/G scales) · "
                         "band conditions by N0NBH"),
            "stamp": datetime.now(timezone.utc).strftime("%d %b %Y %H%MZ"),
            "updated": (n0 or {}).get("updated") or "",
        },
        "theme": fb_meso_web.theme(),
        "scales": strip,
        "now": now,
        "series": {
            # 6 h of X-ray at a sample a minute thins hard and loses nothing
            # a panel this size could draw; Kp is one value per minute over
            # a week, which is the same story.
            "xray": _series(xray, keep=420),
            "kp": _series(kp1m, keep=420),
            "proton": _series(prot, keep=360),
            # `t`, not `times` — and every value nullable: the propagated
            # feed carries NaN wherever ACE/DSCOVR dropped a cadence, and a
            # NaN through JSON becomes the token `NaN`, which is not JSON
            # and takes the whole page down with a parse error. None is,
            # and the page's line() lifts the pen on it.
            "wind": ({"t": [_ms(t) for t in wind["t"]],
                      "speed": [_f(v, 1) for v in wind["speed"]],
                      "bz": [_f(v, 2) for v in wind["bz"]]}
                     if wind else None),
        },
        "kp_forecast": fc,
        "indices": idx,
        "bands": grid,
        "vhf": vhf,
    })


def emit_dashboard(out_dir, basename="space_wx", progress=None):
    """Write `<out_dir>/<basename>.html` and return the path."""
    os.makedirs(out_dir, exist_ok=True)
    return fb_web_assets.bake(
        os.path.join(fb_web_assets.WEB_DIR, "space_wx.html"),
        os.path.join(out_dir, basename + ".html"),
        dashboard_payload(progress), "__FB_SPACEWX_DATA__")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _out = sys.argv[1] if len(sys.argv) > 1 else "."
    _rest = sys.argv[2:]

    def _say(f, msg):
        print(f"PROGRESS {f:.2f} {msg}", flush=True)

    def _done(path):
        # TWO LINES, for two readers. GLOBE_READY is what a caller driving
        # this as a subprocess parses; the globe marker is what the GUI's
        # ScriptRunner watches for (_INTERACTIVE_RE), and printing it is the
        # whole of the integration — the job card grows a button that opens
        # the page in the in-app browser pane, exactly as every other
        # emitted viewer in the suite does.
        print("GLOBE_READY " + path, flush=True)
        print("\U0001f310 Interactive: " + path, flush=True)
        return path

    if _rest and _rest[0] in ("swx", "dashboard"):
        _done(emit_dashboard(_out, progress=_say))
    else:
        _want = [a for a in _rest if a in _BUILDERS] or LAYERS
        _done(emit(_out, want=_want, progress=_say))

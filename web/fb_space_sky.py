#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_space_sky.py — the Live Sky, as a dome with an earth beside it.

WHAT THIS IS FOR
----------------
fb_live_sky puts the sky over ONE spot on a clock. That is the right
product and this is not a replacement for it. What a browser buys is the
thing the Qt panel cannot do at all: move the observer. Click anywhere on
the earth and the whole sky re-solves for that spot, instantly, with no
round trip — so "what does tonight look like from Reykjavik, and from here,
and from the boat" is three clicks rather than three renders.

The two halves share one clock and one place. Scrub the rail and the
terminator sweeps the earth while the sky turns above it; drop the pin
somewhere else and both answer for there. That coupling IS the product:
the Sun's position is one fact, and the dome and the globe are two
readings of it — a poster of the sky and a poster of the day/night map
cannot be held against each other, and these two cannot be pulled apart.

HOW THE ASTRONOMY GETS THERE, AND WHY IT IS SHAPED THIS WAY
-----------------------------------------------------------
The suite's rule is Python computes and the browser draws (fb_meso_web
says it at length). Taken literally that would mean shipping az/alt for
every body — and az/alt is exactly what cannot travel here, because it is
a function of the observer, and the observer is the thing the reader is
allowed to move.

So the split is made one step further up, where it is still honest:

    PYTHON (PyEphem)     where each body IS -- right ascension and
                         declination, sampled across the window. Plus the
                         Moon's phase and limb angle, each planet's
                         magnitude and apparent size, and the star and
                         deep-sky catalogs astro.py already carries.

    THE BROWSER          RA/Dec + observer + sidereal time -> az/alt, and
                         az/alt -> the dome. That is spherical trigonometry
                         on positions someone else computed: no ephemeris,
                         no orbital elements, nothing that can drift out of
                         step with the charts because there is nothing in
                         it to be right or wrong about.

The ECLIPSE lands on the same side of that line, and for the same reason.
Whether the Moon is in front of the Sun is a question about where you are
standing -- the lunar parallax is a degree, more than the Moon's own width,
so one observer's eclipse is another's ordinary noon -- and the observer is
the thing the reader is allowed to move. So the page finishes it, from
astro.detect_eclipses ported line for line, and test_space_web holds the two
implementations against each other on a real eclipse for three observers.
The lunar case is the opposite (a lunar eclipse looks the same worldwide)
and is worked fully geocentric there, exactly as astro works it here.

RA and Dec are what a star catalog has always been published in, for the
same reason: they do not depend on where you are standing. Sampling them
every twenty minutes is far finer than it needs to be for everything but
the Moon, which moves half a degree an hour and is still inside a
thousandth of a degree under linear interpolation.

    python fb_space_sky.py <out_dir> [location] [YYYYMMDD] [HH:MM]
                                                 # prints GLOBE_READY <path>

The date and time are the Astro row's two boxes, and they mean here what
they mean on the poster: the LOCATION'S OWN clock, localized against the
requested date so its offset and daylight saving are that date's. Leave
them out and the window centres on now. They are classified by shape rather
than by position, exactly as astro.py classifies its own extras, so the
order they arrive in does not matter and neither does which of them is
missing.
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
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np

import fb_meso_web
import fb_web_assets

logger = logging.getLogger(__name__)

BASENAME = "live_sky"

# The sampled window. Twenty minutes over two days is 145 samples per body;
# with ten bodies that is a few tens of kilobytes and it buys a rail that
# can be dragged anywhere across a whole night without a round trip. The
# Moon is the fastest thing on it at ~0.55 deg/h, so a 20-minute chord
# departs from the arc by well under an arcsecond.
SKY_STEP_MIN = 20
SKY_SPAN_H = 24

# The planets the dome draws, with the inks the solar-system panels use.
# Taken from fb_live_sky.SkyModel so the two agree on what colour Mars is.
PLANETS = [("Mercury", "#B0B0B0"), ("Venus", "#EEDD82"), ("Mars", "#FF6B6B"),
           ("Jupiter", "#FFA500"), ("Saturn", "#FFD700"),
           ("Uranus", "#00FFFF"), ("Neptune", "#4D96FF")]


def _grid(t0=None, span_h=SKY_SPAN_H, step_min=SKY_STEP_MIN):
    """The sample times, and the epoch/step the page reads them back with."""
    t0 = t0 or datetime.now(timezone.utc)
    # WHOLE SECONDS. The clock this returns is integer epochs and the samples
    # are computed at `t0` itself, so a t0 carrying microseconds advertises an
    # instant it did not sample -- by up to a second.
    #
    # That is invisible for everything that was here first: the Moon moves a
    # ten-thousandth of a degree in a second. It is not invisible for the
    # ISS, which moves nearly a fifth of a degree of azimuth in one, and it
    # showed up as the page disagreeing with ephem by 0.18 deg while matching
    # it exactly at now + 1 s.
    t0 = t0.replace(microsecond=0)
    start = t0 - timedelta(hours=span_h)
    n = int(2 * span_h * 60 / step_min) + 1
    times = [start + timedelta(minutes=i * step_min) for i in range(n)]
    # THE SIDEREAL ANCHOR. Turning RA/Dec into az/alt needs local sidereal
    # time, and the page could compute Greenwich mean sidereal time from a
    # polynomial — but that is the one bit of real astronomy that would then
    # live in JavaScript. So ephem is asked for GMST once, at t0, and the
    # page propagates it linearly at the sidereal rate. Over the ±24 h the
    # window covers, the linear term is exact to the precision anyone can
    # see: the quadratic in the full GMST series contributes under a
    # millisecond of angle across a century.
    import ephem
    _o = ephem.Observer()
    _o.lat, _o.lon = "0", "0"
    _o.date = ephem.Date(t0.replace(tzinfo=None))
    gmst0 = float(_o.sidereal_time()) * 180.0 / np.pi
    return times, {
        "t0": int(start.replace(tzinfo=timezone.utc).timestamp()),
        "step": int(step_min * 60),
        "now": int(t0.replace(tzinfo=timezone.utc).timestamp()),
        "n": n,
        # degrees of GMST at `now`, and how fast it runs (deg per solar day)
        "gmst0": round(gmst0, 6),
        "gmst_rate": 360.98564736629,
    }


# One astronomical unit in Earth radii — what turns ephem's earth_distance
# into the units a parallax correction wants.
_AU_ER = 23454.8

# The baked naked-eye catalogue (scripts/bake_star_catalog.py). Absent on a
# tree that has never run the bake, and the page degrades to the named stars
# alone rather than failing — same rule fb_web_assets applies to a missing
# shapefile cache.
CATALOG = os.path.join(_fb_sources.ROOT,
                       "catalogs", "bsc5.npz")

# How many colours the field is drawn in. The page gets a PALETTE and one
# index per star instead of a colour per star: 8,400 hex strings is 75 KB of
# wire for a distinction the eye cannot make, and B-V is a smooth axis that
# 32 stops cover to well inside a just-noticeable difference.
CI_STOPS = 32


def _bv_rgb(bv):
    """B-V colour index to an RGB triple, through the star's temperature.

    Real colour from a real measurement, which is the whole reason the
    catalogue's B-V column is worth carrying: astro.py colours its named
    stars from a hand table (STAR_COLOR) and falls back to a magnitude fade
    for the rest, and a magnitude fade is not a colour — it makes faint
    stars bluish because they are faint, which is not a thing.

    Ballesteros (2012) for B-V -> effective temperature, then a blackbody
    approximation for temperature -> RGB. Stars with no B-V (244 of them,
    mostly close doubles the catalogue could not separate photometrically)
    come in as NaN and get the middle of the ramp rather than a guess.
    """
    bv = np.asarray(bv, dtype="float64")
    out = np.empty(bv.shape + (3,), dtype="float64")
    good = np.isfinite(bv)
    b = np.clip(np.where(good, bv, 0.65), -0.4, 2.0)
    t = 4600.0 * (1.0 / (0.92 * b + 1.7) + 1.0 / (0.92 * b + 0.62))
    t = np.clip(t, 1700.0, 40000.0) / 100.0
    # Helland's piecewise fit to the Planck locus, vectorised.
    r = np.where(t <= 66, 255.0,
                 329.698727446 * np.power(np.maximum(t - 60, 1e-6), -0.1332047592))
    g = np.where(t <= 66,
                 99.4708025861 * np.log(np.maximum(t, 1e-6)) - 161.1195681661,
                 288.1221695283 * np.power(np.maximum(t - 60, 1e-6), -0.0755148492))
    bl = np.where(t >= 66, 255.0,
                  np.where(t <= 19, 0.0,
                           138.5177312231 * np.log(np.maximum(t - 10, 1e-6))
                           - 305.0447927307))
    # LIFTED TOWARD WHITE. A literal blackbody puts a K star at a saturated
    # orange, and that is not what a K star looks like at second magnitude
    # through an eye whose colour vision has mostly switched off -- the sky
    # reads as a bowl of coloured beads. Two thirds of the way to white is
    # where the tint still says "that one is red" without the field turning
    # into confetti.
    lift = 0.62
    out[..., 0] = np.clip(r, 0, 255) * (1 - lift) + 255 * lift
    out[..., 1] = np.clip(g, 0, 255) * (1 - lift) + 255 * lift
    out[..., 2] = np.clip(bl, 0, 255) * (1 - lift) + 255 * lift
    return out


def star_field(ephem, obs, skip_ra=(), skip_dec=(), catalog=CATALOG):
    """The naked-eye field, precessed to the observer's date and stripped of
    the stars the NAMED catalogue already draws.

    De-duplicated HERE rather than at bake time, because which stars are
    named is astro.py's business: adding a constellation would otherwise
    mean re-baking a star catalogue. The named ones are removed from the
    field instead of the other way round -- they carry the poster's own ink
    and its labels, and the asterism segments end on them.

    Returns None where the bake has never been run, and the page draws the
    named stars alone.
    """
    if not os.path.exists(catalog):
        logger.warning("star field: %s missing — run "
                       "scripts/bake_star_catalog.py", catalog)
        return None
    z = np.load(catalog)
    ra_j2000 = z["ra"].astype("float64")
    dec_j2000 = z["dec"].astype("float64")
    mag = z["mag"].astype("float64")
    bv = z["bv"].astype("float64")

    # --- drop what the named catalogue already has ------------------------
    # By POSITION and not by name: the BSC identifies stars by HR number and
    # Bayer designation, astro.py by proper name, and matching those two
    # strings is a losing game ("h+Chi Per", "NaviCas").
    #
    # SIX ARCMINUTES, and the tightness is the point. Both catalogues are
    # J2000 positions of the same stars, so they agree to arcseconds and the
    # radius only has to beat hand-entry rounding. Half a degree -- which is
    # what this started at, reasoning that wider is safer -- removed 154
    # stars for 119 names, because it also swallowed the close companions
    # that make a naked-eye pair worth looking at. Mizar is named; Alcor is
    # twelve arcminutes away and is not, and a "safe" radius deleted it.
    if len(skip_ra):
        sra = np.radians(np.asarray(skip_ra, dtype="float64") * 15.0)
        sdec = np.radians(np.asarray(skip_dec, dtype="float64"))
        cra = np.radians(ra_j2000 * 15.0)
        cdec = np.radians(dec_j2000)
        keep = np.ones(len(mag), dtype=bool)
        for i in range(len(sra)):
            cosd = (np.sin(cdec) * np.sin(sdec[i]) +
                    np.cos(cdec) * np.cos(sdec[i]) * np.cos(cra - sra[i]))
            keep &= cosd < np.cos(np.radians(0.1))
        ra_j2000, dec_j2000 = ra_j2000[keep], dec_j2000[keep]
        mag, bv = mag[keep], bv[keep]

    # --- precess, the same way the named catalogue is precessed ------------
    ra_a = np.empty(len(mag)); dec_a = np.empty(len(mag))
    for i in range(len(mag)):
        ra_a[i], dec_a[i] = _apparent(ephem, obs, ra_j2000[i], dec_j2000[i])

    # --- colours, as a palette plus an index -------------------------------
    rgb = _bv_rgb(bv)
    order = np.argsort(np.where(np.isfinite(bv), bv, 0.65))
    ranks = np.empty(len(bv), dtype="int64")
    ranks[order] = np.arange(len(bv))
    ci = np.minimum((ranks * CI_STOPS) // max(len(bv), 1), CI_STOPS - 1)
    pal = []
    for k in range(CI_STOPS):
        sel = ci == k
        c = rgb[sel].mean(axis=0) if sel.any() else np.array([255.0] * 3)
        pal.append("#%02x%02x%02x" % tuple(int(round(v)) for v in c))
    return {
        "ra": [round(float(v), 4) for v in ra_a],
        "dec": [round(float(v), 4) for v in dec_a],
        "mag": [round(float(v), 2) for v in mag],
        "ci": [int(v) for v in ci],
        "pal": pal,
        "limit": float(np.nanmax(mag)) if len(mag) else 0.0,
    }


def _apparent(ephem, obs, ra_h, dec_deg):
    """A J2000 catalog position as apparent RA/Dec (hours, degrees) at the
    observer's date: precession, nutation and annual aberration, from the
    same library everything else here is computed with."""
    st = ephem.FixedBody()
    st._ra = ephem.hours(str(float(ra_h)))
    st._dec = ephem.degrees(str(float(dec_deg)))
    st._epoch = ephem.J2000
    st.compute(obs)
    return (float(st.g_ra) * 12.0 / np.pi, float(st.g_dec) * 180.0 / np.pi)


# WHERE THE AURORA ACTUALLY IS, in kilometres above the ground.
#
# This is the whole reason the oval can be drawn on a horizon at all. The
# emission is not on the map, it is a hundred kilometres up — which is why
# a photographer in North Dakota can shoot an oval whose FOOTPRINT is over
# Manitoba, six hundred kilometres away, and get a green band sitting on
# their northern horizon. Put the emission on the ground instead and the
# same oval would be below the horizon and invisible, which is the failure
# this constant exists to avoid.
#
# The band is real physics rather than a look: green 557.7 nm atomic oxygen
# peaks near 100-150 km, and the red 630 nm line comes from thinner air
# above it, 200 km and up. So a curtain has genuine vertical extent, and
# drawing it as a sheet at one height is what makes an aurora look like a
# painted stripe instead of something you are standing under.
AURORA_BASE_KM = 100.0
AURORA_TOP_KM = 250.0

# The faintest OVATION probability worth shipping. Below a couple of percent
# the grid is a haze of ones and zeros over most of the planet, and it costs
# wire and draw calls to say "no aurora here" in eight thousand places.
AURORA_MIN_P = 3.0

# How finely the oval travels. OVATION is a 1-degree grid; the page draws a
# curtain segment per cell, and at high latitude 1 degree of longitude is a
# few tens of kilometres — far finer than a curtain's own structure and far
# finer than anything this projection resolves. Every 2nd longitude halves
# the payload and the draw for no visible difference.
AURORA_LON_STEP = 2

# HOW FAR FROM THE REAL NOW A PAGE MAY BE CENTRED AND STILL CARRY THE
# NOWCASTS. The oval and the L1 stream exist for one time, the present, and
# nothing on the wire can say where the oval was last Tuesday or will be in
# 2028. A page pinned further off than this (the Astro row's Date box, which
# persists across launches) gets neither, and says so, rather than painting
# tonight's aurora over another night. Three hours is the page's own fade
# window for the oval (drawAurora), so a page close enough to draw it at all
# still gets it.
NOWCAST_S = 3 * 3600


def aurora_oval():
    """The OVATION oval as a sparse list, or None.

    Sparse because it IS sparse: the auroral oval is a ring a few degrees
    wide and the rest of the 181x360 grid is zero. Shipping the whole array
    would be 65,160 numbers to describe a few thousand that matter.

    NEVER FATAL. This is the one thing on the page that needs a network, and
    a sky with no aurora on it is still a sky — the page simply does not
    draw the layer, exactly as it does not draw a star catalogue that was
    never baked.
    """
    try:
        import space_wx
        d = space_wx.fetch_ovation()
    except Exception as e:                                     # noqa: BLE001
        logger.info("live sky: no aurora (%s)", e)
        return None
    if d is None:
        return None
    prob = np.asarray(d["prob"], dtype="float64")          # (181, 360)
    lats, lons, ps = [], [], []
    for j in range(prob.shape[0]):
        row = prob[j]
        for i in range(0, prob.shape[1], AURORA_LON_STEP):
            v = row[i]
            if v < AURORA_MIN_P:
                continue
            lats.append(j - 90)                            # row 0 is -90
            # the feed runs 0..359; the page works in -180..180
            lons.append(i if i <= 180 else i - 360)
            ps.append(int(round(v)))
    if not ps:
        # A genuinely quiet planet. Shipped as an EMPTY oval rather than as
        # None, so the page can tell "no aurora tonight" from "the feed did
        # not answer" -- and say so.
        logger.info("live sky: the oval is quiet")
    kp = None
    try:
        kp = space_wx.fetch_kp()
    except Exception:                                          # noqa: BLE001
        pass
    return {"lat": lats, "lon": lons, "p": ps,
            "base_km": AURORA_BASE_KM, "top_km": AURORA_TOP_KM,
            "step": AURORA_LON_STEP,
            "kp": (round(float(kp), 2) if kp is not None else None),
            "valid": _stamp(d.get("fcst_dt")),
            # the same instant as an epoch, which is what the page measures
            # the oval's age from -- not from the instant the page is
            # centred on, which is a different thing on a pinned page
            "valid_at": _epoch(d.get("fcst_dt")),
            "stale": bool(d.get("stale"))}


def _epoch(dt):
    """A feed's valid time as whole UTC seconds, or None."""
    try:
        return int(dt.timestamp())
    except Exception:                                          # noqa: BLE001
        return None


def _stamp(dt):
    """A feed's valid time in the suite's stamp form, or ''."""
    try:
        return dt.strftime("%d %b %Y %H%MZ")
    except Exception:                                          # noqa: BLE001
        return ""


def _unwrap(vals, period):
    """A cyclic series made monotonic so the page can interpolate it.

    Right ascension runs 0..24 h and wraps; a table that jumped from 23.9
    back to 0.1 between two samples would have the viewer draw the body
    sprinting backwards across the sky once a day. Unwrapped here and taken
    modulo there — the same trick fb_space_web's subsolar longitude uses,
    and for the same reason.
    """
    out, prev = [], None
    for v in vals:
        v = float(v)
        if prev is not None:
            while v - prev > period / 2:
                v -= period
            while prev - v > period / 2:
                v += period
        prev = v
        out.append(v)
    return out


def resolve(location=None):
    """`location` as (lat, lon, label), or None.

    Through astro.resolve_location, so an ICAO, a place name and a
    "34.1/-84.8" pair all mean here what they mean in every other row of
    the tab -- and so a location that does not resolve fails the same way.
    """
    if not location:
        return None
    try:
        import astro
        lat, lon, label, _slug = astro.resolve_location(location)
        return float(lat), float(lon), str(label)
    except Exception as e:                                     # noqa: BLE001
        logger.warning("live sky: cannot resolve %r (%s)", location, e)
        return None


def when(location=None, date_str=None, time_str=None):
    """The Astro row's Date/Time boxes as the UTC instant the window centres
    on, or None for "now".

    Read through astro.local_when, which is the same function the poster
    resolves those boxes with -- so a date the poster draws and a date this
    refuses cannot happen, and neither can the two landing an hour apart
    across a daylight-saving boundary.

    The location is needed because the boxes are LOCAL: "14:00" typed
    against YSSY is two in the afternoon in Sydney. One that will not
    resolve leaves the clock at Greenwich rather than refusing the page,
    which is the same call the rest of this module makes about a location it
    cannot place -- the sky still answers for the whole planet.
    """
    if not (date_str or time_str):
        return None
    import astro
    where = resolve(location)
    lat, lon = (where[0], where[1]) if where else (0.0, 0.0)
    if where is None and location:
        logger.info("live sky: %r did not resolve, so %s %s is read as UTC",
                    location, date_str or "", time_str or "")
    local, _tz, _name = astro.local_when(lat, lon, date_str, time_str)
    return local.astimezone(timezone.utc)


# The ISS moves nearly four degrees a MINUTE against the stars, so it cannot
# ride the twenty-minute grid the planets do -- two samples apart it has
# crossed most of the sky. It gets its own, finer one.
#
# 60 s is not a guess. Linear interpolation of an arc of angle t departs from
# it by about t^2/8, so a tenth of a degree of error allows a step of about
# 6.8 degrees, which at the ISS's rate is a little under two minutes. A
# minute leaves a comfortable margin and costs 2881 samples -- about seventy
# kilobytes on an eleven-megabyte page, which is nothing for the one body
# people go outside to look at.
ISS_STEP_S = 60

# WGS-84, for turning a satellite's height above the ellipsoid into the
# geocentric distance the page's parallax subtraction wants.
_A_EQ = 6378137.0
_B_POL = 6356752.314245


def iss_track(ephem, times):
    """The ISS as geocentric RA/Dec across the window, on its own clock.

    None when there is no current TLE -- CelesTrak may be unreachable and the
    cache may be cold, and a sky with no ISS in it is a sky, while a sky with
    yesterday's ISS in it is a lie about where to look. astro owns the fetch,
    the cache and the offline fallback (get_iss_tle); this only samples.

    GEOCENTRIC with the distance, like everything else here, and it matters
    more here than anywhere: the station is 1.066 Earth radii out, so the
    parallax between two observers is most of the sky. Shipping one
    observer's topocentric position would be wrong for everyone else by
    degrees rather than by the arcminutes the Moon costs.
    """
    import astro
    try:
        tle = astro.get_iss_tle()
    except Exception as e:                                     # noqa: BLE001
        logger.info("live sky: no ISS TLE (%s)", e)
        return None
    if not tle:
        return None
    try:
        sat = ephem.readtle(*tle)
    except Exception as e:                                     # noqa: BLE001
        logger.warning("live sky: the ISS TLE would not parse (%s)", e)
        return None

    start, end = times[0], times[-1]
    n = int((end - start).total_seconds() // ISS_STEP_S) + 1
    obs = ephem.Observer()
    obs.pressure = 0
    obs.lat, obs.lon = "0", "0"
    ra, dec, er = [], [], []
    for i in range(n):
        when = start + timedelta(seconds=i * ISS_STEP_S)
        obs.date = ephem.Date(when.replace(tzinfo=None))
        try:
            sat.compute(obs)
        except Exception:                                      # noqa: BLE001
            return None            # a TLE propagated far past its epoch
        ra.append(float(sat.g_ra) * 12.0 / np.pi)
        dec.append(float(sat.g_dec) * 180.0 / np.pi)
        # ephem gives a satellite's ELEVATION ABOVE THE ELLIPSOID in metres,
        # not an earth_distance in AU like a planet -- and the page wants the
        # geocentric distance, which is that elevation plus the Earth's own
        # radius AT THE SUB-SATELLITE LATITUDE.
        #
        # Not plus the equatorial radius. The difference between the two is
        # up to 21 km, which sounds like nothing and is a quarter of a degree
        # of sky: at LEO the observer's own radius is most of the baseline,
        # so a 0.3% error in where the orbit sits is a 0.3% error in a
        # parallax the size of the sky. Measured against ephem's own
        # topocentric answer from Sydney it was 0.25 deg out that way and
        # 0.02 deg out this way.
        sl = float(sat.sublat)
        cs, sn = np.cos(sl), np.sin(sl)
        r_lat = np.sqrt(((_A_EQ ** 2 * cs) ** 2 + (_B_POL ** 2 * sn) ** 2)
                        / ((_A_EQ * cs) ** 2 + (_B_POL * sn) ** 2))
        er.append(float(r_lat + float(sat.elevation)) / _A_EQ)
    return {
        "name": "ISS",
        "color": "#FFFFFF",
        "kind": "sat",
        "t0": int(start.replace(tzinfo=timezone.utc).timestamp()),
        "step": ISS_STEP_S,
        "n": n,
        "ra": [round(v, 6) for v in _unwrap(ra, 24.0)],
        "dec": [round(v, 5) for v in dec],
        "er": [round(v, 5) for v in er],
    }


def sky_payload(t0=None, progress=None, location=None):
    """Every moving thing in RA/Dec across the window, plus the fixed sky.

    NOTHING IN THE ASTRONOMY KNOWS WHERE THE OBSERVER IS, which is the
    point: this same payload answers for every spot on the planet, and the
    page is what turns it into a horizon.

    `location` therefore does not change one number here. It sets where the
    page OPENS -- the pin the earth starts with and the horizon the first
    frame is drawn for -- and the reader can still drag it anywhere. That
    separation is worth keeping: it means the tab can open on the user's own
    sky without the payload becoming specific to it, and a page mailed to
    someone else is still a page about the whole planet.
    """
    import ephem
    times, clock = _grid(t0)
    obs = ephem.Observer()
    obs.pressure = 0                      # geometric, matching the poster
    obs.lat, obs.lon = "0", "0"           # RA/Dec is observer-independent

    if progress:
        progress(0.15, "Sampling the Sun and Moon…")

    def _track(body_factory, extras=()):
        """One body's GEOCENTRIC apparent RA/Dec across the window, its
        distance in Earth radii, and whatever else it is asked for.

        GEOCENTRIC, not topocentric, and the distance rides along so the
        page can finish the job. ephem's `.ra`/`.dec` after compute(obs)
        are topocentric — for the observer that was passed in — and this
        payload has to answer for an observer the reader has not chosen
        yet. Shipping one observer's topocentric Moon and reading it from
        another spot on the planet is wrong by the lunar parallax, which
        is up to a degree: measured against ephem it put the Moon 0.66°
        out, more than its own diameter.

        So `.g_ra`/`.g_dec` (apparent, of date, from the Earth's centre)
        travel instead, with the distance, and the page subtracts the
        observer's own position vector — which is vector arithmetic on a
        position someone else computed, not an ephemeris. Everything but
        the Moon has a parallax under a hundredth of a degree; it is done
        uniformly because a rule with one exception in it is a rule
        somebody will get wrong later.
        """
        b = body_factory()
        g = body_factory()          # the same body, computed GEOCENTRICALLY
        ra, dec, dist, more = [], [], [], {k: [] for k in extras}
        for when in times:
            when_e = ephem.Date(when.replace(tzinfo=None))
            obs.date = when_e
            b.compute(obs)
            ra.append(float(b.g_ra) * 12.0 / np.pi)          # hours
            dec.append(float(b.g_dec) * 180.0 / np.pi)       # degrees
            # THE DISTANCE HAS TO MATCH THE DIRECTION, and `.g_ra`/`.g_dec`
            # above are geocentric while `.earth_distance` after
            # compute(observer) is TOPOCENTRIC -- it moves by a whole Earth
            # radius between an observer under the Moon and one with it on
            # the horizon. Shipping the two together handed the page a
            # geocentric direction with somebody else's topocentric distance
            # on it, and the page then subtracted the observer a second time.
            #
            # It hid well: the direction error is that fraction of the
            # parallax, a hundredth of a degree, which nothing on a sky view
            # can show. What cannot hide is the SIZE derived from it, because
            # total-versus-annular is decided by a one-percent margin between
            # two apparent radii and this was worth up to 1.7%.
            #
            # A bare date is what asks ephem for the geocentric number, so
            # that is what the distance is taken from.
            g.compute(when_e)
            dist.append(float(getattr(g, "earth_distance", 0.0)) * _AU_ER)
            for k in extras:
                more[k].append(float(getattr(b, k)))
        out = {"ra": [round(v, 6) for v in _unwrap(ra, 24.0)],
               "dec": [round(v, 6) for v in dec],
               # FOUR PLACES, not one. A tenth of an Earth radius is 640 km,
               # which is 0.17% of the Moon's distance -- and the page reads
               # the Moon's apparent SIZE off this, where 0.17% is wider than
               # the whole margin between a total eclipse and an annular one.
               "er": [round(v, 4) for v in dist]}
        for k in extras:
            out[k] = [round(v, 4) for v in more[k]]
        return out

    sun = _track(ephem.Sun, ("size",))
    sun["name"] = "Sun"
    sun["color"] = "#FFD54A"
    moon = _track(ephem.Moon, ("size", "phase"))
    moon["name"] = "Moon"
    moon["color"] = "#E8EEF5"

    # The Moon's PHASE is drawn, not just labelled, so the page needs which
    # way the lit limb points. That is the Sun-Moon position angle, and it
    # is worked out here for the same reason everything else is: it is
    # astronomy, and astro.py already has the rule the poster draws by.
    if progress:
        progress(0.35, "Sampling the planets…")
    planets = []
    for name, col in PLANETS:
        p = _track(getattr(ephem, name), ("size", "mag"))
        p["name"] = name
        p["color"] = col
        planets.append(p)

    # 99942 APOPHIS, which is a planet as far as this page is concerned: a
    # solar-system body whose geocentric RA/Dec is worth sampling every
    # twenty minutes and whose parallax the page subtracts like any other.
    # astro's own two-body elements, so the poster and the page cannot put
    # the same rock in two places. (astro also has a Horizons refinement for
    # the 2029 flyby, where two-body degrades badly; that is a fetch per
    # instant and does not belong on a track.)
    if progress:
        progress(0.55, "Sampling Apophis…")
    import astro as _astro
    try:
        neo = _track(_astro.make_apophis, ("mag",))
        neo["name"] = "Apophis"
        neo["color"] = _astro.APOPHIS_COLOR
        neo["kind"] = "neo"
    except Exception as e:                                     # noqa: BLE001
        logger.warning("live sky: Apophis not sampled (%s)", e)
        neo = None

    if progress:
        progress(0.58, "Fetching the ISS…")
    iss = iss_track(ephem, times)

    if progress:
        progress(0.60, "Baking the star catalog…")
    # precess to the middle of the window, so the worst error either end is
    # half a day of nutation — far below anything the page can draw
    obs.date = ephem.Date(times[len(times) // 2].replace(tzinfo=None))
    # ---- the fixed sky: catalogs astro.py already owns --------------------
    import astro
    names = sorted(astro.STAR_DATA)
    sidx = {nm: i for i, nm in enumerate(names)}
    # PRECESSED TO DATE, not shipped as the J2000 the catalog is written in.
    # The page turns RA/Dec into a horizon with sidereal time OF DATE, and
    # feeding J2000 coordinates into that is a quarter-century of precession
    # out — measured against ephem, Polaris landed 0.13° off. One ephem
    # compute per star fixes it at build time and takes nutation and
    # aberration along with it; doing it in the page would mean a precession
    # matrix in JavaScript, which is exactly the kind of astronomy this
    # split exists to keep out of there.
    star_ra, star_dec = [], []
    for n in names:
        star_ra.append(_apparent(ephem, obs, *astro.STAR_DATA[n][:2])[0])
        star_dec.append(_apparent(ephem, obs, *astro.STAR_DATA[n][:2])[1])
    stars = {
        "name": names,
        "ra": [round(v, 6) for v in star_ra],
        "dec": [round(v, 6) for v in star_dec],
        "mag": [round(float(astro.STAR_DATA[n][2]), 2) for n in names],
        # astro.star_color answers in 0..1 RGB (it is a matplotlib call);
        # the page wants hex. Taken through the SAME function the poster
        # draws with rather than a lookup of our own, so a star that is
        # blue-white on the chart is blue-white here.
        "color": ["#%02x%02x%02x" % tuple(
            int(round(c * 255))
            for c in astro.star_color(n, astro.STAR_DATA[n][2]))
            for n in names],
    }
    # Asterism segments as INDEX PAIRS into that catalog rather than as
    # coordinates: the endpoints are stars the page already has, and
    # shipping their positions a second time would let the lines and the
    # stars disagree about where a star is.
    lines = []
    for cname, (anchor, segs) in astro.CONSTELLATIONS.items():
        pairs = [[sidx[a], sidx[b]] for a, b in segs
                 if a in sidx and b in sidx]
        if pairs:
            lines.append({"name": cname,
                          "anchor": sidx.get(anchor, pairs[0][0]),
                          "seg": pairs})
    # THE ECLIPTIC, as apparent RA/Dec at the same epoch. On a sky drawn
    # from 119 named stars this is the single most informative line
    # available: every planet rides within a few degrees of it, so it turns
    # a scatter of dots into a road with things on it, and it is where you
    # look for the ones this catalog has not got. Sampled in Python through
    # ephem's own ecliptic conversion rather than from an obliquity
    # constant in the page — same rule as everything else.
    ecl = []
    for lam in range(0, 361, 5):
        # FLOATS, not strings. PyEphem reads a string angle as DEGREES and
        # a float as RADIANS, so passing str(radians) quietly built an
        # ecliptic that only reached 2.5 degrees of declination instead of
        # 23.4 — a line across the sky in roughly the right place and
        # unmistakably the wrong shape.
        e = ephem.Ecliptic(float(lam * np.pi / 180.0), 0.0, epoch=obs.date)
        eq = ephem.Equatorial(e, epoch=obs.date)
        ecl.append([round(float(eq.ra) * 12.0 / np.pi, 5),
                    round(float(eq.dec) * 180.0 / np.pi, 5)])

    # THE FIELD BEHIND THE CONSTELLATIONS. astro.py's 119 named stars are
    # the ones with labels, inks and asterism lines on them; this is
    # everything else the eye can see, so the horizon view reads as a sky
    # rather than as a scatter of dots with names on. Passed the named
    # positions so it can take them out of itself.
    field = star_field(ephem, obs,
                       [astro.STAR_DATA[n][0] for n in names],
                       [astro.STAR_DATA[n][1] for n in names])

    dso = []
    for k, v in sorted(astro.DEEP_SKY.items()):
        ra_a, dec_a = _apparent(ephem, obs, v[0], v[1])
        dso.append({"name": k, "ra": round(ra_a, 6), "dec": round(dec_a, 6),
                    "kind": v[2], "mag": float(v[3]), "dist": v[4],
                    "short": v[5]})

    import fb_space_web
    # THE NOWCASTS ONLY TRAVEL WITH A PAGE ABOUT NOW. See NOWCAST_S: a sky
    # pinned to another date got the oval OVATION published at build time,
    # and the page (measuring its age from the pinned instant) drew it as
    # current -- a full aurora over a 2028 night, animated from today's Bz.
    nowcast = abs(clock["now"] - time.time()) <= NOWCAST_S
    aurora = wind = None
    if nowcast:
        if progress:
            progress(0.78, "Fetching the auroral oval…")
        aurora = aurora_oval()
        if progress:
            progress(0.82, "Reading the solar wind at L1…")
        wind = fb_space_web.solar_wind_lead()
    else:
        logger.info("live sky: centred %.1f h from now, so no aurora or "
                    "solar-wind nowcast on it",
                    (clock["now"] - time.time()) / 3600.0)

    if progress:
        progress(0.85, "Computing the terminator…")
    where = resolve(location)

    # THE SKYLINE, for the spot the page opens on.
    #
    # This is the one layer here that is NOT about the whole planet, and it
    # is the one the module header's rule cannot cover. Everything else
    # travels because it answers for every observer; a terrain horizon
    # answers for one, and there is no version of it that does not.
    #
    # So it is baked for where the page OPENS, and the page falls back to a
    # flat horizon when the reader drags the pin away from it -- honestly
    # flat, rather than drawing this ridge somewhere it is not.
    #
    # That leaves the moved pin with no terrain, which is the half of this
    # still to build: the panel can compute a fresh profile and push it in
    # the way the Satellite & Radar globe is fed its imagery. Until then the
    # feature is whole for the location the page was built for, which is the
    # one the reader opens on.
    horizon = None
    if where:
        if progress:
            progress(0.88, "Reading the terrain horizon…")
        try:
            import fb_horizon
            horizon = fb_horizon.skyline(where[0], where[1])
        except Exception as e:                                 # noqa: BLE001
            logger.warning("live sky: no terrain horizon (%s)", e)
    return fb_web_assets.clean({
        "meta": {
            "title": ("Live Sky — " + where[2] if where
                      else "Live Sky — the dome and the earth on one clock"),
            "subtitle": ("Positions by PyEphem · star, asterism and deep-sky "
                         "catalogs from astro.py · click the earth to move "
                         "the observer"),
            "stamp": datetime.now(timezone.utc).strftime("%d %b %Y %H%MZ"),
        },
        # Where the page OPENS, not what it is about -- see the docstring.
        # Absent when nothing resolved, and the page keeps its own default
        # rather than being handed a lat/lon nobody asked for.
        "observer": ({"lat": round(where[0], 4), "lon": round(where[1], 4),
                      "label": where[2]} if where else None),
        "theme": fb_meso_web.theme(),
        "clock": clock,
        "sun": sun,
        "moon": moon,
        "planets": planets,
        # The near-Earth asteroid and the station. Either may be absent -- a
        # dead CelesTrak or an ephem that will not read the elements -- and
        # the page simply has one fewer thing in it, which is the rule the
        # aurora and the solar wind already follow.
        "neo": neo,
        "iss": iss,
        # THE GEOSTATIONARY BIRDS, AS SUB-LONGITUDES AND NOT AS POSITIONS.
        #
        # This is the clearest case in the whole payload for the split the
        # module header argues. Where a geostationary satellite appears is
        # PURELY a function of where you are standing -- astro's
        # geostationary_look is closed-form trigonometry on the observer's
        # latitude and the difference in longitude, with no ephemeris in it
        # at all. Precomputing az/el here would bake in one observer for the
        # one kind of object whose whole interest is that the answer moves
        # when you do: the reader drags the pin to Reykjavik and GOES-E drops
        # under the horizon, which is the fact worth knowing.
        "geosats": [{"name": n, "lon": lon, "color": c}
                    for n, lon, c in getattr(_astro, "GEOSTATIONARY_SATS", ())],
        "stars": stars,
        "asterisms": lines,
        "field": field,
        "aurora": aurora,
        # What is still upstream — the half-hour of warning the oval itself
        # cannot give. See fb_space_web.solar_wind_lead.
        "wind": wind,
        # Whether the two above were even asked for. False on a page centred
        # too far from now to carry them, so the page can say "not on this
        # page" instead of "the feed did not answer".
        "nowcast": nowcast,
        "ecliptic": ecl,
        "dso": dso,
        # The ground as it actually stands at the opening location; None when
        # the DEM would not come, and the page draws the flat line it always
        # did. See fb_horizon for what a 60-arc-second grid can and cannot
        # see, and which way it errs.
        "horizon": horizon,
        # The subsolar track the globe half draws its terminator from — the
        # SAME table and the same builder the Space & Astro globe uses, so
        # the two pages cannot put the terminator in different places.
        "solar": fb_space_web.sun_track(t0),
    })


def _countries_js():
    """fb_web_assets.borders_js with the state/province tier left empty.

    The sky's small earth draws the country lines (BORDERS0) and nothing
    else; BORDERS1 is 4.7 MB of admin-1 polygons that every hourly build
    wrote and every load parsed for nobody. The variable is still declared,
    empty, so the page shape the other viewers share does not change.
    """
    js = fb_web_assets.borders_js()
    head, sep, _states = js.partition("var BORDERS1 = ")
    return (head if sep else js) + "var BORDERS1 = [];"


def emit(out_dir, basename=BASENAME, t0=None, progress=None, location=None):
    """Write `<out_dir>/<basename>.html` and return the path."""
    os.makedirs(out_dir, exist_ok=True)
    return fb_web_assets.bake(
        os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
        os.path.join(out_dir, basename + ".html"),
        sky_payload(t0, progress, location), "__FB_SKY_DATA__",
        assets={"__FB_COAST_JS__": fb_web_assets.coastline_js(),
                "__FB_BORDERS_JS__": _countries_js(),
                # The Sun's and the Moon's real surfaces, and the corona a
                # totality shows -- the same images astro.py draws the poster's
                # glyphs from. See fb_web_assets.sky_textures_js.
                fb_web_assets.SKY_TEX_TOKEN: fb_web_assets.sky_textures_js()})


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _out = sys.argv[1] if len(sys.argv) > 1 else "."
    # Classified by SHAPE, not by position -- a caller that has a date but no
    # location must not have to pass an empty string to keep the slots in
    # line, and astro.py already reads its own extras this way.
    _loc = _date = _time = None
    for _extra in sys.argv[2:]:
        _extra = (_extra or "").strip()
        if re.match(r"^([01]?[0-9]|2[0-3]):[0-5][0-9]$", _extra):
            _time = _extra
        elif (re.match(r"^\d{8}$", _extra)
              or re.match(r"^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$", _extra)):
            _date = _extra
        elif _extra:
            _loc = _extra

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

    _done(emit(_out, t0=when(_loc, _date, _time), progress=_say,
               location=_loc))

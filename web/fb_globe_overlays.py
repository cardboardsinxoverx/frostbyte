#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_globe_overlays.py — the sky and the hazards, over the data globe.

Why this is a separate module from the globe itself
---------------------------------------------------
fb_meso_global builds a MODEL ANALYSIS: a blended field valid at one time,
minutes of fetching and deriving, rebuilt on the 45-minute rota that suits
RAP/HRRR/GFS. Satellite is a new frame every ten minutes, radar every two,
and an NWS warning is issued the moment it is issued. Baking those into the
globe payload would peg the freshest data in the suite to the staleness of
the slowest, and would re-emit a 20 MB page to move a thunderstorm warning.

So the overlays travel on their OWN wire and their own clock. This module
answers the four questions a mesoanalysis wants drawn over the model --

    what do the clouds look like        satellite()
    where is it actually raining        radar()
    what has the NWS got out            nws()
    what did the ANALYST draw           sfc()

-- as one JSON bundle the loaded viewer takes through window.FB_OVERLAY,
without rebuilding or reloading the page under it. The panel's switches
drive which of the four are asked for; the launcher re-asks on a short
timer (see frostbyte_gui._globe_overlay_tick).

Nothing here is new meteorology, and that is deliberate. Every pixel and
every polygon comes from the SAME fetchers the rendered products draw
from:

    satellite   the IR window off all five geostationary birds, as CLOUD:
                sector_map's SLIDER counts turned to kelvin where the feed
                carries them, and the Meteosats' EUMETView rendering fitted
                onto those over the ground they share
    radar       radar_world (RainViewer worldwide) under
                radar_mrms.panel_frames (the US mosaics), both colored
                through radar_mrms.colorize_field so one colortable
                serves both halves and the globe matches the drawn
                radar products
    hazards     wwa_overlay.fetch_alerts / fetch_spc_watches /
                fetch_spc_mcds / fetch_wpc_mpds / fetch_spc_outlook --
                the polygons and the colors the WWA, Mesoscale Discussion
                and severe-outlook charts use,
                shipped as GEOMETRY rather than as a picture, so the
                browser draws them at whatever zoom you are at and the
                hover can name the one under the cursor.
    analysis    fb_sfc_analysis -- the WPC/OPC/NHC unified surface
                analysis out of its own coded bulletin, plus TAFB's
                tropical wave axes and ITCZ / monsoon trough read from
                the Tropical Weather Discussions, WFO Guam's west
                Pacific monsoon trough read from its own, in the drawn
                charts' own front colors; and, over the basins no desk
                publishes, weather_maps.locate_itcz reading a global
                GFS 850 hPa analysis -- the sector charts' own detector,
                shipped apart from the hand analysis and labelled apart

Wire format
-----------
    {"sat":   {"label": "Cloud tops (IR window)", "valid": "...",
               "source": "...", "birds": [...],
               "sheets": [{"img": <b64 png>, "extent": [w,e,s,n],
                           "valid": "...", "source": "..."}, ...]},
     "radar": {"label": ..., "valid": ..., "source": ...,
               "sheets": [...]},
     "nws":   {"alerts": [{event, color, headline, id, rings:[[[lon,lat]..]]}],
               "watches": [...], "mcds": [...], "mpds": [...],
               "outlooks": [{day, cat, label, color, rank, valid, rings}],
               "valid": "...", "extent": [...]},
     "sfc":   {"fronts": [{kind, pts:[[lon,lat]..]}], "centers": [...],
               "waves": [{lon, lat0, lat1, open}],
               "itcz": [{kind, pts, src: "tafb"|"guam"|"gfs",
                          anchors, fit: "gfs" -- an analyzed run drawn
                          between its own stated positions at the field's
                          resolution, `anchors` being what the desk wrote}],
               "storms": [...], "sym": {hu/ts/td: <b64 png>},
               "colors": {...}, "valid": "09Z 9 Sep",
               "tafb": "06Z 9 Sep", "guam": "00Z 9 Sep" (or ""),
               "model": "06Z 9 Sep",
               "source": "..."},
     "built": "2026-09-05T20:44:00Z"}

Any of the three may be absent (not asked for) or None (asked for and the
upstream was down). Those are different answers and the viewer says so
differently -- a missing layer has no switch, a failed one has a dead one.

Run it standalone to build a bundle for the launcher to push:

    python fb_globe_overlays.py OUT.json --want sat,radar,nws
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

import base64
import io
import json
import logging
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np

log = logging.getLogger(__name__)

# The world the globe frames when nobody names a smaller box. Latitude stops
# at 85: the disks reach 72.7 and RainViewer's Mercator tiles stop at 85,
# so a taller sheet is rows of transparent bytes.
WORLD_EXTENT = [-180.0, 180.0, -85.0, 85.0]

# Pixels per degree, per SHEET.
#
# A layer is not one picture. It is a coarse WORLD sheet plus whatever finer
# sheets cover part of it -- the same smallest-tile-wins arrangement
# fb_meso_web uses for its regional insets, and for the same reason: a single
# world sheet fine enough for a US radar mosaic would be 14,000 px across,
# and one coarse enough to ship squeezed the 1 km MRMS grid to 12 km cells
# and let RainViewer's blocks show through its clear air. So the world stays
# coarse, the mosaics ship at their own resolution over their own boxes, and
# the viewer samples the smallest sheet that covers each pixel.
#
# The globe draws its disc at about 3 px/deg at world scale, so the WORLD
# numbers are already finer than the orbiting view resolves; the sector view
# is what the fine sheets are for.
SAT_PPD = 6.0             # the cloud sheet, world
RADAR_PPD = 8.0           # RainViewer worldwide (capped at its own zoom)
# RainViewer's own ceiling since its 2026-01-01 cut-back is zoom 7, which is
# 256 px a tile over 360/2^7 degrees. The focus sheet is never built finer
# than the zoom the tile budget actually bought, so this is only the roof.
RADAR_NATIVE_PPD = 256.0 * 2 ** 7 / 360.0
MRMS_PPD = 48.0           # the US mosaics, whole, at ~2.3 km a cell

# WHERE THE FINE SHEETS STOP BEING WORTH MORE PIXELS.
#
# A focus sheet is not sized in px/deg at all -- it is sized to the BOX IN
# VIEW, because the number of pixels worth shipping is a property of the pane
# they are going to be drawn in and not of the ground they cover. Fixed at 24
# px/deg it was upsampling a 6 km source over a tight sector and, over a wide
# one, refused outright (see FOCUS_MAX_SPAN_DEG) -- which is what put an 18 km
# world sheet under a 100-degree view and made the cloud look like Lego.
#
# So: enough pixels to fill the pane at 1.8x, which is the zoom that triggers
# a refetch anyway (frostbyte_gui.OVERLAY_FOCUS_ZOOM), capped at what the
# instrument actually resolves. Past that cap there is nothing left to fetch:
# SLIDER's full-disk pyramid tops out at zoom 3, which IS the 2 km band --
# 5424 px across a 143-degree disk, 37.9 px/deg, measured not assumed.
SAT_FOCUS_PX = 2800.0
# What the CLOUD layer resolves: band_13's full-disk pyramid stops at zoom 3,
# 5424 px across a 143-degree disk. Measured, not assumed.
SAT_NATIVE_PPD = 37.9
# ...and what the IMAGERY layer resolves, which is not the same number and was
# wearing this one. GeoColor publishes a whole extra level (zoom 4, 10848 px
# across the same disk -- probed against the service 2026-09-07, see
# sector_map._SLIDER_MAX_ZOOM), so the imagery globe was being held to the
# band's 2 km when its own feed carries 1 km. That ceiling is exactly what a
# reader hits when they scroll in and the picture stops getting better.
IMAGERY_NATIVE_PPD = 75.9

# Tiles a fine sheet may pull PER BIRD. Twelve is what the world pass uses and
# it is the wrong number here: reaching zoom 3 over a sector-sized box takes
# 16 (Himawari) to 20 (GOES-18) of them, so twelve quietly settled for zoom 2
# and half the resolution. Only the birds whose disk touches the box pay it,
# and only when the view has moved -- see frostbyte_gui._focus_drifted.
#
# Forty-eight now that GeoColor's zoom 4 is reachable: a level deeper is four
# times the tiles for the same ground, so 24 would have let the imagery ask
# for 76 px/deg and quietly settle for 38 -- the same trap twelve was. At 48 a
# box up to about 45 degrees across reaches zoom 4 (a 30-degree box is ~16
# tiles a bird, a 45-degree one ~25), and past that the budget steps back down
# on its own, which is the right answer anyway: SAT_FOCUS_PX caps what a wide
# view asks for below what zoom 3 already delivers.
SAT_FOCUS_TILES = 48

# The most a sheet may be on a side, whatever ppd and extent ask for. A
# tight sector at a high ppd would otherwise try to allocate a sheet the
# viewer cannot decode.
MAX_SHEET_PX = 6000

# THE SATELLITE LAYER IS CLOUD, NOT A PICTURE OF THE EARTH.
#
# The first cut draped GeoColor -- the whole scene, land and ocean included --
# over the analysis, which buried it: a temperature fill under an opaque
# photograph of the ground is two maps and neither is readable. (Evan, looking
# at it: "can't you just get the cloud imagery from the satellite instead of
# the entire image".)
#
# So the layer is the IR WINDOW, made TRANSPARENT WHERE THE SCENE IS WARM.
# That is what an overlay wants and it is not a trick: brightness temperature
# is the measurement, and a warm pixel is the ground showing through. Cloud
# comes out solid, clear air comes out empty, and the analysis underneath
# keeps reading.
#
# AND IT IS DRAWN NEUTRAL, not in the suite's 'ch 14' enhancement it first
# wore. The enhancement is a rainbow keyed to temperature, and so is the fill
# it lands on -- two rainbow temperature scales on one map, on different
# quantities, in different units, sharing no colour meaning. Evan, looking at
# it over a 2 m temperature field: "the colored IR doesn't match well with the
# temp fill", and "it's only showing the colorful parts of the IR band" --
# which is the same fault seen from the other side. The table runs grey
# through the warm half, and grey at a tenth opacity over a saturated fill is
# invisible, so the only cloud that survived the trip was the part the table
# had painted.
#
# Neutral fixes both at once. There is exactly ONE colour-coded quantity on
# the map again -- the analysis -- and the cloud is what cloud looks like from
# orbit: a grey veil where it is thin and mid-level, white and opaque where
# the tops are cold. Height still reads, off brightness and opacity together,
# the way it reads off every plain IR image ever put in front of a forecaster.
# See _cloud_rgba.
#
# The honest limit of a single window channel: with no clear-sky reference it
# cannot separate LOW cloud from warm ground, so stratus and shallow cumulus
# come through faint. Mid and high cloud -- the half a mesoanalysis is read
# against -- come through solid. Every IR overlay in the trade makes the same
# trade for the same reason.
#
# All five birds ride. Three of them hand over calibrated counts; the two
# Meteosats hand over a picture, and are fitted onto the other three's
# temperatures across the ground they share (_fit_luma_to_bt). Measured at
# the handover on 2026-09-05, GOES-19 and MTG differed by 1.3 points of
# cloud fraction across their seam -- against 8.4 points between GOES-18 and
# GOES-19, which are the same instrument calibrated the same way. The fitted
# join is not the loose one.
SAT_DEFAULT_PRODUCT = "ir"

# THE OTHER SATELLITE LAYER: THE PICTURE ITSELF.
#
# Everything above is the MESOANALYSIS tab's satellite -- cloud as a veil
# over a field, because there the analysis is the product and an opaque
# photograph would bury it. The Satellite & Radar tab wants the opposite
# reading of the same five disks: the imagery IS the product, full color,
# opaque, the ground included -- GeoColor from the birds that publish it and
# each Meteosat's own full-color rendering -- with nothing underneath but
# the relief base. Same disks, same windows, same nadir merge, same limb
# taper; only what is read off the feed changes. See _imagery_mosaic.
SAT_MODE_CLOUD = "cloud"
SAT_MODE_IMAGERY = "imagery"
# What the SLIDER birds are asked for in imagery mode. GeoColor rather than
# a bare band because it is the one product that reads as a map around the
# clock -- its night side is its own IR-derived cloud over city lights, so
# the mosaic does not go black behind the terminator.
IMAGERY_PRODUCT = "geocolor"
# ...and the OTHER imagery worth draping: Evan's own composite. "it wasn't
# an exact composite like my already built composites though, that would
# be cool" -- the Sandwich (card code 204), GeoColor with the house IR
# enhancement over the cold tops, blended in sector_map from two pyramids.
# The globe reaches it through the same _slider_warp router the sector map
# uses, so the blend is HIS blend, not a likeness of it. The Meteosats
# have no sandwich (no counts to tint with) and keep their own day/night
# views, which the per-bird source line says honestly.
IMAGERY_SANDWICH = "sandwich"


def _imagery_resolve(product):
    """(slider product, wire token, label, cache tag) for an imagery ask.

    The cache TAG is the part that must not be forgotten: the pyramid
    tiles, the world sheets and the loop frames are all keyed by it, and
    one shared tag would hand a GeoColor fallback tile to a Sandwich view
    and call it cached."""
    if product in (None, "", SAT_DEFAULT_PRODUCT, IMAGERY_PRODUCT):
        return IMAGERY_PRODUCT, IMAGERY_PRODUCT, "GeoColor imagery", "img"
    if product in (IMAGERY_SANDWICH, "204", "fb_sandwich"):
        import sector_map as SM
        return (SM._SLIDER_SANDWICH, IMAGERY_SANDWICH,
                "Sandwich (Vis + IR)", "imgsw")
    # Every other channel the flat map's Satellite card knows — the RGB
    # recipes and the raw bands — off the SAME code -> label table it
    # reads (sector_map._SLIDER_BY_CODE), so this page's dropdown can
    # never show a name the flat map wouldn't. The CODE rides through as
    # `product` unchanged, not a resolved SLIDER id: which real product a
    # code means is per-bird (Himawari's own band numbering, a Meteosat's
    # narrower EUMETView menu), and that resolution now happens downstream
    # in _imagery_mosaic, once per bird, rather than once here for every
    # bird alike.
    code = str(product)
    import sector_map as SM
    hit = getattr(SM, "_SLIDER_BY_CODE", {}).get(code)
    if hit is not None:
        # "t": the thermal bands are drawn on FrostByte's scale since
        # 2026-09-24 (sector_map._thermal_lut), and a sheet cached under
        # the old tag wears CIRA's colors under the new key.
        thermal = hit[0] in getattr(SM, "_SLIDER_THERMAL", ())
        return code, code, hit[1], "img" + "".join(
            c for c in code if c.isalnum()) + ("t" if thermal else "")
    return product, str(product), "Imagery · " + str(product), \
        "img" + "".join(c for c in str(product) if c.isalnum())

# THE LOOP: the same sky, a few frames back.
#
# A satellite page is read in motion -- the loop is how a forecaster tells
# growth from drift -- so a bundle can carry FRAMES behind the live sheets:
# `sat.frames` / `radar.frames`, oldest first, each one world sheet on the
# same extent, with the live top-level sheets serving as the newest frame.
# Every frame is a ten-minute BUCKET measured back from the newest whole
# bucket, and both layers are built against the same buckets, so the cloud
# at frame -3 and the echoes at frame -3 are the same minute of sky --
# nearest_mrms_url exists for exactly this pairing and says so.
#
# Ten minutes because that is the full-disk scan cadence of the SLIDER
# birds and the spacing of RainViewer's own past list.
#
# ONE CLOCK PER LOOP, the flat map's rule (sector_map.loop_plan) on the
# globe. Evan, 2026-09-29: "not all clouds in a satellite loop are animated
# the same, some clouds move smoother than others." Measured on real world
# sheets, a bird's share stood 100% still between frames while the rest
# moved, three ways: Meteosat-9 scans every 15 minutes, so a 10-minute loop
# held its Indian Ocean one bucket in three; CIRA's band_13 full-disk lists
# miss about one slot in twenty per bird, and the bucket repeated that
# bird's last scan; and the rota builds a bucket ten minutes after it opens,
# before most birds have published it, then kept whatever was newest for
# 48 hours. His call, put to him as a question:
#   * a loop steps on the slowest PAINTING bird's cadence -- 30 minutes
#     whenever Meteosat-9's share is in view, 10 otherwise (_loop_clock);
#   * a bucket plays only when every bird painting the view has its OWN
#     scan in it; one that does not is dropped, whether the scan never
#     happened or is not out yet, and the loop reaches back past it rather
#     than repeat a share (_imagery_frames).
LOOP_STEP_MIN = 10
# How near a bird's scan must sit to a bucket to be that bucket's own:
# half a step, so the previous scan (a full step back) never passes.
LOOP_OWN_SLACK_MIN = 5
# A bucket in the past never changes, so built frames are CACHED per bucket
# (see _frame_cache_read): a five-minute refresh rebuilds the bucket the
# clock just opened, not fifty minutes of satellite. Three hours of keep is
# well past the longest loop anyone asks for.
FRAME_CACHE_MAX_AGE_S = 3 * 3600
# The farthest a "nearest" MRMS file may sit from its bucket before the
# frame goes without a mosaic: past this the file describes a different
# sky, and RainViewer's estimate underneath is the honest answer.
MRMS_FRAME_SLACK_S = 1800


def _loop_anchor():
    """The newest whole LOOP_STEP_MIN bucket, naive UTC -- what every back
    frame is measured from, so two layers built seconds apart agree about
    which minute of sky frame -3 is."""
    now = datetime.now(timezone.utc).replace(tzinfo=None, second=0,
                                             microsecond=0)
    return now - timedelta(minutes=now.minute % LOOP_STEP_MIN)


def _scan_dt(ts):
    """A scan stamp as naive UTC to the minute, or None. Takes the shapes
    the feeds hand back: a datetime, a SLIDER slot int (20260929083020), or
    a sheet stamp ("2026-09-29 08:30 UTC")."""
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts.replace(tzinfo=None, second=0, microsecond=0)
    s = str(ts).strip()
    for fmt, n in (("%Y-%m-%d %H:%M", 16), ("%Y%m%d%H%M", 12)):
        try:
            return datetime.strptime(s[:n], fmt)
        except ValueError:
            continue
    return None


# WHICH SCAN EACH BIRD PAINTED, beside the sheet rather than in the mosaic's
# tuple -- _sheet_values_note's arrangement, for its reason: the tuple is the
# shape a dozen callers and test doubles unpack. {sat id: scan datetime},
# plus the Meteosats whose scan was their feed's newest when fetched (still
# possibly ingesting; see _frame_scan_record).
_SHEET_SCANS = {}


def _sheet_scans_note(sheet, scans, fresh=()):
    import weakref
    key = id(sheet)

    def _gone(_ref, key=key):
        _SHEET_SCANS.pop(key, None)
    _SHEET_SCANS[key] = (weakref.ref(sheet, _gone), dict(scans),
                         sorted(fresh))


def _sheet_scans(sheet, got=(), stamps=()):
    """({sat id: scan}, [fresh ids]) for a mosaic's sheet. A mosaic that
    noted nothing (a test double) is read off its own got/stamps, which
    pair one to one whenever every bird stamped."""
    hit = _SHEET_SCANS.get(id(sheet))
    if hit is not None and hit[0]() is sheet:
        return hit[1], hit[2]
    if len(got) == len(stamps):
        return {g: _scan_dt(s) for g, s in zip(got, stamps)}, []
    return {}, []


def _frame_scan_record(scans, fresh, at):
    """What rides a cached frame so a later pass can judge it: each bird's
    scan, which of them are this bucket's OWN, and which were a feed's
    newest when fetched -- those play, and are rebuilt once the feed has
    moved past them, so a raster fetched mid-ingest cannot stand for the
    frame's 48 hours."""
    own = sorted(b for b, t in scans.items()
                 if t is not None
                 and abs((t - at).total_seconds()) < LOOP_OWN_SLACK_MIN * 60)
    return {"scans": {b: (t.strftime("%Y%m%d%H%M") if t else None)
                      for b, t in sorted(scans.items())},
            "own": own, "fresh": sorted(fresh)}


def _bird_cadence(SM, sat_id, product):
    """Minutes between one bird's scans on the feed this product reads: a
    SLIDER full disk is 10; a Meteosat is its layer table's slot minutes."""
    cfg = _met_cfg(SM, sat_id, product)
    if cfg is not None:
        try:
            return max(1, int(cfg[4]))
        except (TypeError, ValueError, IndexError):
            pass
    return LOOP_STEP_MIN


def _met_cfg(SM, sat_id, product):
    """The EUMETView cfg a Meteosat is read with for `product` --
    _imagery_mosaic's own routing -- or None for a SLIDER bird."""
    layers = getattr(SM, "_EUMETVIEW_LAYERS", {}) or {}
    cfg = layers.get(sat_id)
    if cfg is None:
        return None
    sandwich = (product == getattr(SM, "_SLIDER_SANDWICH", "fb_sandwich"))
    router = getattr(SM, "_eumetview_cfg_for", None)
    if not sandwich and router is not None:
        try:
            routed, _u = router(sat_id, product)
        except Exception:                                      # noqa: BLE001
            routed = None
        if routed is not None:
            cfg = routed
    return cfg


def _loop_clock(painting, product):
    """The loop's step in minutes: the least common multiple of the painting
    birds' cadences and LOOP_STEP_MIN -- 30 whenever Meteosat-9 (15) paints,
    10 otherwise. Every painting bird has a scan of its own on each tick."""
    import sector_map as SM
    step = LOOP_STEP_MIN
    for sid in painting or ():
        step = math.lcm(step, _bird_cadence(SM, sid, product))
    return step


def _loop_painting(view, birds):
    """The birds whose share of the picture the reader is looking at: the
    feathered merge's own question (_birds_needed) over the page's view box,
    or every bird when there is no box to ask about."""
    birds = list(birds or ())
    if not view:
        return birds
    try:
        need = _birds_needed(list(view)[:4], birds)
    except Exception:                                          # noqa: BLE001
        need = []
    return need or birds


def _met_layers(SM, sat_id, product):
    """Every EUMETView layer a Meteosat's share of a frame is drawn from."""
    cfg = _met_cfg(SM, sat_id, product)
    if cfg is None:
        return []
    out = [cfg[0]] + ([cfg[1]] if cfg[1] else [])
    if product == getattr(SM, "_SLIDER_SANDWICH", "fb_sandwich"):
        ir = _met_ir_birds().get(sat_id)
        if ir:
            out.append(ir[0])
    return out


def _met_newest(SM, sat_id, product):
    """The OLDEST of the newest-ingested times across the layers a Meteosat's
    share is drawn from (every one of them has to have the scan), or None
    when EUMETView cannot say."""
    look = getattr(SM, "_eumetview_newest", None)
    if look is None:
        return None
    newest = None
    for layer in _met_layers(SM, sat_id, product):
        try:
            t = look(layer)
        except Exception:                                      # noqa: BLE001
            t = None
        if t is None:
            return None
        newest = t if newest is None or t < newest else newest
    return newest


def _scan_published(SM, sat_id, product, at):
    """Has `sat_id` published its OWN scan for bucket `at` on the feed this
    product reads? True, False, or None when the feed cannot say (a slot
    list that did not answer, EUMETView's capabilities unreachable) -- which
    the caller builds anyway and lets the frame's own record decide.

    SLIDER: the slot list has a slot within LOOP_OWN_SLACK_MIN of the
    bucket; the Sandwich needs its GeoColor base's slot as well as the IR
    one, because the base is aged onto the IR and a base a scan behind
    leaves most of the share standing still under a moving tint. Meteosat:
    the bucket is on the bird's own cadence and its layers have ingested
    it -- asked of the capabilities, because the WMS answers a time it does
    not have with the scan before it."""
    cfg = _met_cfg(SM, sat_id, product)
    if cfg is not None:
        step = _bird_cadence(SM, sat_id, product)
        if (at.hour * 60 + at.minute) % step:
            return False
        newest = _met_newest(SM, sat_id, product)
        return None if newest is None else at <= newest
    sandwich = (product == getattr(SM, "_SLIDER_SANDWICH", "fb_sandwich"))
    resolve = getattr(SM, "_slider_product_for", None)
    pid = (product if sandwich or resolve is None
           else resolve(sat_id, product)[0])
    lists = [pid]
    parts = (getattr(SM, "_SANDWICH_PARTS", {}) or {}).get(sat_id)
    if sandwich and parts:
        lists.append(parts[0])
    latest = getattr(SM, "_slider_latest_ts", None)
    if latest is None:
        return None
    for p in lists:
        try:
            slots = latest(sat_id, product=p, sector="full_disk")
        except Exception:                                      # noqa: BLE001
            slots = None
        if not slots:
            return None
        if not any(t is not None and abs((t - at).total_seconds())
                   < LOOP_OWN_SLACK_MIN * 60
                   for t in (_scan_dt(s) for s in slots)):
            return False
    return True


def _frame_cache_read(cache_dir, name, extent, ppd):
    """A cached loop frame, or None. The extent and ppd it was built for
    ride the file and must match -- a cache is a memo, never an answer to
    a different question."""
    if not cache_dir:
        return None
    try:
        with open(os.path.join(cache_dir, name + ".json"),
                  "r", encoding="utf-8") as fh:
            rec = json.load(fh)
        if rec.get("ppd") != round(float(ppd), 3):
            return None
        if rec.get("extent") != [round(float(v), 3) for v in extent]:
            return None
        fr = rec.get("frame")
        return fr if fr and fr.get("sheets") else None
    except (OSError, ValueError):
        return None


def _frame_cache_write(cache_dir, name, extent, ppd, frame):
    if not cache_dir:
        return
    try:
        os.makedirs(cache_dir, exist_ok=True)
        tmp = os.path.join(cache_dir, name + ".part")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"ppd": round(float(ppd), 3),
                       "extent": [round(float(v), 3) for v in extent],
                       "frame": frame}, fh, separators=(",", ":"))
        os.replace(tmp, os.path.join(cache_dir, name + ".json"))
    except OSError as e:
        log.warning("frame cache: could not keep %s (%s)", name, e)


# THE FOCUS PYRAMID — how SLIDER does it, adapted to a globe.
#
# Looked at their client (2026-09-07): there is no bespoke image sized to
# your view anywhere in it. There is a fixed pyramid of 678 px tiles
# addressed [zoom, y, x]; getTilesToLoadRotated hands back only the tiles
# the viewport touches at the current zoom; the tiles are plain <img src>
# swaps, so the BROWSER'S URL CACHE makes a pan re-use everything it
# already has; and translateTileNumber falls back to a coarser level so
# there is always something on screen while the finer tiles arrive.
#
# What we were doing was the opposite of all of that: one warped sheet cut
# to the exact box in view, at a resolution picked as a compromise for that
# box, thrown away and rebuilt from scratch the moment the view moved
# (Evan: "it just takes forever ... and ONLY for the spot on the screen ...
# i suggest not downloading a simple resolution and trying to make it one
# size fits all").
#
# So the focus is a pyramid on a FIXED lat/lon lattice now. Tiles land on
# the same boundaries every time, which is the whole point: pan a little
# and the tiles you already built are still the tiles you need, and only
# the newly exposed ones cost anything. Each level has its own resolution,
# so nothing is a one-size compromise -- you get the level your zoom
# earns, and the coarse world sheet underneath is the fallback the finer
# ones land on top of.
#
# 120 degrees at level 0 divides 360 exactly, and doubling four times ends
# at 15-degree tiles of 1024 px = 68 px/deg, which is as close to
# GeoColor's own 76 as a power-of-two ladder gets without asking the feed
# for detail it does not have.
FOCUS_TILE_PX = 1024
FOCUS_L0_DEG = 120.0
# Level 4 exists for the ground NOAA STAR resolves (see STAR_NATIVE_PPD);
# everywhere else the native cap keeps the pyramid at 3, where SLIDER's
# own feed runs out.
FOCUS_MAX_LEVEL = 4
# The most tiles one view may build. A view needing more than this is
# zoomed far enough out that the level below covers it at a quarter the
# cost -- the same trade SLIDER's tile budget makes.
FOCUS_TILE_BUDGET = 12

# THE WORLD BASE: the whole planet off the lattice, not one coarse sheet.
#
# Under every fine sheet there has always been ONE world picture at
# SAT_PPD, and on an imagery globe that sheet is what you are looking at
# the moment you spin somewhere new, zoom out, or drift past the edge of
# the focus box. At 6 px/deg it is 2160 px of planet, so a pane showing 24
# px/deg upsamples it FOUR TIMES -- which is the Lego the reader keeps
# being handed however much high-resolution data was fetched, because the
# data was never the thing they were looking at.
#
# It cannot simply be built finer. One 16 px/deg world sheet is 5760x2720,
# and the world pass that fills it is already 26 s of a 46 s fetch; seven
# times the pixels would be paid on every refresh, for ground nobody is
# reading.
#
# So the base comes off the SAME LATTICE the focus does, at level 1 --
# 60-degree tiles at 17.07 px/deg, eighteen of which cover the earth. The
# whole point is that these are the tiles the background warm ALREADY
# builds and caches (fb_globe_overlays.prewarm walks the lattice coarsest
# first, so level 1 is the first thing it finishes and the last thing it
# needs to redo). Shipping them costs no fetch at all: they are read from
# disk, and any tile that is missing simply falls through to the coarse
# world sheet exactly as before.
#
# Net effect: 2.85x the linear resolution over the ENTIRE globe, for the
# price of reading eighteen files -- and it is uniform, so the picture no
# longer gets abruptly worse the moment the view leaves the focus box.
WORLD_BASE_LEVEL = 1


def _focus_level_ppd(z):
    return FOCUS_TILE_PX / (FOCUS_L0_DEG / (2 ** z))


def _tile_cached(cache_dir, tag, z, tx, ty, bucket):
    """Is this exact tile already on disk for this scan bucket?

    Deliberately a bare stat and not a _frame_cache_read: this is asked
    once per candidate tile per level while the budget walks down the
    pyramid, and the answer only has to be good enough to decide whether a
    FETCH is owed. A file that turns out to be stale or malformed is
    caught by the real read a moment later and simply gets built."""
    if not cache_dir:
        return False
    return os.path.exists(os.path.join(
        cache_dir, "tile_%s_%d_%d_%d_%s.json" % (tag, z, tx, ty, bucket)))


def _tiles_to_build(box, z, cache_dir, tag, bucket):
    """How many of level `z`'s tiles over `box` are NOT already built."""
    return sum(0 if _tile_cached(cache_dir, tag, z, tx, ty, bucket) else 1
               for tx, ty in _focus_tiles_for(box, z))


def _focus_level(span, native):
    """The pyramid level a view `span` degrees across wants: the coarsest
    one at least as sharp as the pane can show, never finer than the feed
    resolves."""
    want = min(float(native), max(SAT_PPD, SAT_FOCUS_PX / max(span, 1e-6)))
    best = 0
    for z in range(FOCUS_MAX_LEVEL + 1):
        ppd = _focus_level_ppd(z)
        if ppd > float(native) * 1.05:
            break
        best = z
        if ppd >= want:
            break
    return best


def _focus_tile_box(z, tx, ty):
    """The lon/lat box of one pyramid tile, on the fixed lattice."""
    d = FOCUS_L0_DEG / (2 ** z)
    lon0 = -180.0 + tx * d
    lat1 = 90.0 - ty * d
    return [lon0, lon0 + d, lat1 - d, lat1]


def _focus_tiles_for(box, z):
    """Every tile of level `z` the view `box` touches, as (tx, ty)."""
    d = FOCUS_L0_DEG / (2 ** z)
    tx0 = int(math.floor((box[0] + 180.0) / d))
    tx1 = int(math.floor((box[1] + 180.0 - 1e-9) / d))
    ty0 = int(math.floor((90.0 - box[3]) / d))
    ty1 = int(math.floor((90.0 - box[2] - 1e-9) / d))
    out = []
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            out.append((tx, ty))
    return out


def _cov_pack(cov):
    """A coverage plane as a 1-degree-cell bitmap on the wire to disk.

    The world mosaic's coverage is what the focus guard compares against
    (see satellite), so a CACHED world sheet has to carry it or the guard
    silently stops guarding. Full resolution it is megabytes of float; at
    one cell per degree it is 64 KB beside a 5 MB sheet and plenty exact
    for a fraction over a box."""
    a = np.asarray(cov)
    h = min(180, a.shape[0])
    w = min(360, a.shape[1])
    ys = (np.arange(h) * a.shape[0] // h).clip(0, a.shape[0] - 1)
    xs = (np.arange(w) * a.shape[1] // w).clip(0, a.shape[1] - 1)
    small = (a[np.ix_(ys, xs)] > 0).astype("uint8")
    return {"w": int(w), "h": int(h),
            "b": base64.b64encode(small.tobytes()).decode("ascii")}


def _cov_unpack(rec):
    try:
        raw = base64.b64decode(rec["b"])
        return np.frombuffer(raw, dtype="uint8").reshape(
            int(rec["h"]), int(rec["w"])).astype("float32")
    except Exception:                                          # noqa: BLE001
        return None


# A tile only ages out once nothing is refreshing that ground at all --
# superseded ones are dropped by POSITION instead (see _frame_cache_prune),
# which is what keeps the cache to one globe's worth however long the warm
# runs. Six hours is the floor for ground the warm has stopped reaching.
TILE_CACHE_MAX_AGE_S = 6 * 3600


def _birds_needed(box, birds, step=2.0):
    """Which of `birds` (the world's answered set) a tile over `box` NEEDS:
    the ones the feathered merge would give weight to somewhere in it.

    Not "whose disk reaches the box". A disk reaches 81 degrees from its
    nadir and the merge stops listening long before that: past
    LIMB_FADE_DEG the picture is faded out, and behind the closest bird
    by more than FEATHER_DEG its weight is nil (_imagery_mosaic). So MTG
    at 0E "sees" the South Atlantic tile at 120W-60W and contributes not
    one pixel to it, and a tile without it is whole. Asking the merge's
    own question -- on a coarse grid, the same great-circle distance
    _nadir_score uses -- is what keeps this from refusing tiles over a
    bird's dead fringe, and from ever letting one through that is missing
    a bird the reader would have seen."""
    if not birds:
        return []
    try:
        import sector_map as SM
        geo = getattr(SM, "_SLIDER_GEO", {}) or {}
    except Exception:                                          # noqa: BLE001
        return []
    lons_s = {}
    for sid in birds:
        try:
            lons_s[sid] = float(geo[sid]["lon"])
        except (KeyError, TypeError, ValueError):
            continue
    if not lons_s:
        return []
    b = [float(v) for v in box[:4]]
    nx = max(2, int(math.ceil((b[1] - b[0]) / step)) + 1)
    ny = max(2, int(math.ceil((b[3] - b[2]) / step)) + 1)
    lons = np.linspace(b[0], b[1], nx)[None, :]
    lats = np.linspace(b[3], b[2], ny)[:, None]
    coslat = np.cos(np.radians(lats))
    dist = {}
    for sid, lon_s in lons_s.items():
        dlon = np.abs(((lons - lon_s + 180.0) % 360.0) - 180.0)
        c = coslat * np.cos(np.radians(dlon))
        dist[sid] = np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))
    best = np.minimum.reduce([np.where(d < LIMB_FADE_DEG[1], d, 1e9)
                              for d in dist.values()])
    out = []
    for sid in birds:
        d = dist.get(sid)
        if d is None:
            continue
        if bool(np.any((d < LIMB_FADE_DEG[1]) & (d <= best + FEATHER_DEG))):
            out.append(sid)
    return out


def _tile_birds(rec):
    """The birds a cached tile record was built from, or None when the
    record is too old to say. New records carry `birds` outright; older
    ones are read off the sheet's own source line, which has always named
    them."""
    birds = rec.get("birds") if isinstance(rec, dict) else None
    if isinstance(birds, (list, tuple)):
        return {str(b) for b in birds}
    sheets = (rec.get("sheets") or []) if isinstance(rec, dict) else []
    src = str((sheets[0] if sheets else {}).get("source") or "")
    if not src:
        return None
    known = set()
    try:
        import sector_map as SM
        known |= set(getattr(SM, "_SLIDER_GEO", {}).keys())
        known |= set(getattr(SM, "_EUMETVIEW_LAYERS", {}).keys())
    except Exception:                                          # noqa: BLE001
        pass
    return {sid for sid in known if sid in src}


def _tile_stands(rec, box, birds, cov=None, ext=None):
    """Is this cached tile still a picture of the world it would sit on?

    THE OUTAGE TILE. EUMETView went down for an hour on 2026-09-25; the
    world sheet and the warm's tiles built in that hour carried the SLIDER
    birds alone, honestly. When the Meteosats came back the next world
    sheet had them -- and the warm, judging its tiles by AGE, called the
    outage-era ones fresh for another half hour (two hours over
    Meteosat-only ground) and kept shipping them over a world that now
    knew better. On the page a tile wins over the world sheet wherever
    it has pixels, so the reader saw GOES-19's limb-tapered picture
    ending in a hard line against the world's Meteosat rendering, and
    then watched the view sharpen on top of it.

    So a tile is judged against the world it is about to be drawn on:
    every bird the world answered with whose disk reaches this box must
    be among the birds the tile was built from, and -- when both sides
    can say -- the tile must cover the box as fully as the world does
    (the build-time guard, re-asked at read time against TODAY'S world).
    A tile that fails is not shipped and is not fresh, which is the same
    as it never having been built: the world sheet shows through until
    the warm rebuilds it, and the warm rebuilds it next."""
    if not birds or not isinstance(rec, dict):
        return True
    need = _birds_needed(box, birds)
    if not need:
        return True
    have = _tile_birds(rec)
    if have is None:
        return True                 # too old to say; the age rule stands
    if any(b not in have for b in need):
        return False
    cover = rec.get("cover")
    if cover is not None and cov is not None and ext is not None:
        try:
            if float(cover) + FOCUS_COVER_SLACK < _plane_cover(
                    cov, ext, list(box)):
                return False
        except (TypeError, ValueError):
            pass
    return True


def _tile_newest(cache_dir, tag, z, tx, ty, box, ppd, birds=None, cov=None,
                 ext=None):
    """The newest cached tile for one place on the lattice, WHATEVER SCAN
    BUCKET it came from, or None.

    `birds` (the world's answered set, with its `cov` and `ext`) turns on
    _tile_stands: a tile missing a bird the world has is skipped, and an
    older complete one behind it is taken instead.

    This is what lets the globe be sharp everywhere. A tile is pinned to a
    ten-minute bucket because that is when the imagery changes, and if
    that were also the only tile anyone could read, then "sharp
    everywhere" would mean rebuilding the entire planet every ten minutes
    -- which cannot be done and is not even wanted. Nobody browsing the
    South Atlantic needs it to be the current scan; they need it to be
    THERE and to say when it is from (every sheet carries its own valid
    stamp, so it does).

    So: the view in front of the reader is built fresh against the current
    bucket, and everywhere else falls back to the newest tile on hand.
    """
    if not cache_dir:
        return None
    import glob
    pat = os.path.join(cache_dir, "tile_%s_%d_%d_%d_*.json" % (tag, z, tx, ty))
    try:
        names = sorted(glob.glob(pat))
    except OSError:
        return None
    for path in reversed(names):          # the bucket sorts as a timestamp
        stem = os.path.basename(path)[:-len(".json")]
        rec = _frame_cache_read(cache_dir, stem, box, ppd)
        if rec is not None:
            if not _tile_stands(rec, box, birds, cov, ext):
                continue
            sh = (rec.get("sheets") or [None])[0]
            if sh is not None:
                # WHICH SCAN THIS IS, said out loud. The bucket lives in the
                # file name and nowhere inside the record, which was fine
                # while the viewer keyed its sheets by where they sat on the
                # globe -- and is not fine now that it keys them by what
                # they contain, so that a tile from a new scan is never
                # drawn as if it were the old one. Stamped here off the name
                # we just read, so a tile the warm cached weeks ago still
                # ships with its scan on it.
                sh["bucket"] = stem.rsplit("_", 1)[-1]
                return sh
    return None


def _frame_cache_prune(cache_dir):
    """Drop what nothing can read again.

    Tiles are pruned BY POSITION rather than by age: once a newer tile
    lands at the same place on the lattice, _tile_newest will always take
    that one, so the older file is dead the moment it is superseded. That
    is what bounds the cache to ONE GLOBE'S worth however long the warm
    runs -- a hundred-odd tiles, not a hundred every ten minutes -- and it
    is what makes a globe-wide warm affordable at all.
    """
    if not cache_dir:
        return
    import time as _t
    now = _t.time()
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return

    def _place(fn):
        """(place, bucket) for a tile file — everything but the trailing
        bucket names where it sits."""
        if not (fn.startswith("tile_") and fn.endswith(".json")):
            return None
        stem = fn[:-len(".json")].rsplit("_", 1)
        return tuple(stem) if len(stem) == 2 else None

    newest = {}
    for fn in names:
        got = _place(fn)
        if got and (got[0] not in newest or got[1] > newest[got[0]]):
            newest[got[0]] = got[1]
    for fn in names:
        p = os.path.join(cache_dir, fn)
        got = _place(fn)
        try:
            if got is not None:
                if newest.get(got[0]) != got[1]:
                    os.unlink(p)           # superseded where it stands
                    continue
                cap = TILE_CACHE_MAX_AGE_S
            elif fn.startswith("sat_") or fn.startswith("satf_"):
                cap = SAT_FRAME_KEEP_S
            else:
                cap = FRAME_CACHE_MAX_AGE_S
            if now - os.path.getmtime(p) > cap:
                os.unlink(p)
        except OSError:
            pass

# Where the cloud fades in and where it goes solid, in degrees C.
#
# Anchored on the enhancement rather than picked: sat._goes_ir_wv_cmap
# ('ch 14') runs plain grey down to about -20 and turns COLOURED below it,
# which is the table's own statement about where a top stops being warm scene
# and starts being cloud worth reading a height off. So -20 sits in the
# MIDDLE of the ramp: the grey band above it is a faint veil (mid cloud, and
# brighter the colder it gets), and everything the table colours is at least
# half solid.
#
# CLOUD_WHITE_C is the other end -- where the veil finishes going white. It
# is not where the alpha ramp ends, and it must not be: past CLOUD_SOLID_C
# opacity has nothing left to say, and if brightness stopped there too then
# every top from a fair-weather anvil to an overshoot would be the same flat
# grey. -75 is the enhancement's own black-to-white turn, which is where the
# rendered products stop having anything colder to distinguish either.
#
# The first cut put the clear end at +10 and washed the whole planet grey --
# most of the ocean poleward of the subtropics is colder than that, and so is
# any land at night. A CLEAR END BELOW ZERO is what keeps this an overlay
# instead of a second opaque map.
#
# The honest residue: a single window channel has no clear-sky reference, so
# where the SURFACE is genuinely this cold -- the polar night, a high winter
# plateau -- it is drawn as though it were cloud. That is a property of IR
# imagery, not of this code, and it is why the layer is named for what it
# measures.
CLOUD_CLEAR_C = -5.0      # colder than the sky around it, or colder than this
CLOUD_SOLID_C = -35.0     # colder than this: fully opaque on temperature alone
CLOUD_WHITE_C = -75.0     # ...and this is where it finishes going white
# Where the brightness ramp STARTS, which is not where the opacity ramp does.
# Warm low cloud has to be drawn in the grey it deserves once the clear-sky
# test has found it (below), and at -5 it would have come out at the floor.
CLOUD_LUMA_WARM_C = 25.0

# THE WARM HALF OF THE BAND: CLOUD IS WHAT IS COLDER THAN ITS OWN SKY.
#
# Everything above is an ABSOLUTE test, and an absolute test can only ever
# have the cold half of the band. Evan, on the second cut: "you're still only
# getting the upper half of the IR band (temperature)". He is right, and the
# reason is not a threshold that needs moving:
#
#     tropical trade cumulus tops       +14 C
#     clear North Atlantic sea surface  +15 C   (measured, same hour)
#
# No absolute number separates those. Move the clear end warm enough to draw
# the cumulus and the whole mid-latitude ocean paints as cloud; leave it cold
# and every low cloud on the planet is invisible. That is why the first cut
# "washed the planet grey" and why this one showed only high cloud: the same
# wall, hit from either side.
#
# What separates them is the SCENE AROUND THEM. A clear-sky reference -- the
# warm envelope of the neighbourhood -- makes cumulus a 12 K depression and
# open ocean a 0 K one, wherever on the planet either sits. See _clear_sky_bt.
CLOUD_DEP_MIN_K = 5.0     # colder than its own sky by this much: cloud
CLOUD_DEP_SOLID_K = 25.0  # ...and by this much: fully opaque
# The grey a top just cold enough to draw comes in at, on 0..1. Not black:
# the veil sits over a saturated analysis, and a dark one reads as a shadow
# on the fill rather than as cloud over it.
CLOUD_MIN_LUMA = 0.58
# Opacity is bent toward the faint end (a < 1 lifts it). The complaint this
# answers is that thin cloud never arrived, and a linear ramp spends half its
# range under 50% alpha where a saturated fill simply eats it.
CLOUD_ALPHA_GAMMA = 0.75

def _sat_birds():
    """The geostationary birds, in sector_map's own order.

    READ from that table rather than restated here: it is what the live
    satellite map warps against, and a second copy of a sub-satellite
    longitude is exactly the drift this suite keeps warning about. Five of
    them today -- GOES-19 and -18, Himawari, and the two Meteosats -- which
    between them ring the planet from about 72 S to 72 N.
    """
    import sector_map as SM
    return list(SM._SLIDER_GEO)


def _now_z():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sheet_size(extent, ppd):
    """(w, h) for a sheet spanning `extent` at `ppd`, capped both ways."""
    w = int(round(abs(extent[1] - extent[0]) * ppd))
    h = int(round(abs(extent[3] - extent[2]) * ppd))
    w, h = max(16, w), max(16, h)
    if max(w, h) > MAX_SHEET_PX:
        s = MAX_SHEET_PX / float(max(w, h))
        w, h = max(16, int(w * s)), max(16, int(h * s))
    return w, h


def _sheet(arr, extent, valid="", source="", quantize=False, gray=False,
           photo=False):
    """One sheet on the wire: a plate-carree picture and the box it covers.

    An EMPTY sheet is still a sheet. That matters most for the US mosaics: a
    domain with nothing raining in it is MRMS saying "clear here", and the
    viewer has to be able to lay that over RainViewer's estimate rather than
    fall through to it. "No echoes" and "no answer" are different, and only
    the caller knows which this is.
    """
    img = _png_b64(arr, quantize, gray, photo)
    if img is None:
        return None
    out = {"img": img, "extent": [round(float(v), 4) for v in extent],
           "valid": str(valid or ""), "source": str(source or "")}
    val = _val_b64(_sheet_values(arr))
    if val is not None:
        out["val"] = val
    return out


# THE NUMBERS BEHIND A SATELLITE SHEET, for the colorbar's hover marker.
#
# The imagery ships as lossy photographs, and the IR table repeats its
# colors (white at -110 C and again at -15, black at -75 and +26), so the
# page cannot read a temperature back out of a pixel. A sheet whose colors
# stand for one measured number -- a thermal band, the Sandwich's tint --
# therefore carries that number beside the picture as `val`: the
# brightness temperature as a GVAR count (the 8 bits SLIDER itself ships,
# _counts_from_bt) in grey, alpha where there is a number, as lossless
# grey+alpha PNG.
#
# AT HALF RESOLUTION, every second pixel each way (Evan, 2026-09-28,
# choosing between half and full: "do the half resolution one"). A
# quarter of the pixels is about 40% of the photograph's bytes on the wire
# where full resolution was the photograph's size again; the marker is a
# reading, and a reading a pixel over at 2 km is still the top under the
# cursor.
#
# The mosaic hands the numbers over beside the array it returns rather
# than in its tuple (_sheet_values_note): every caller already passes that
# array straight to _sheet, and the tuple is the shape a dozen callers and
# test doubles unpack.
SAT_VALUE_STEP = 2
_SHEET_VALUES = {}


def _sheet_values_note(sheet, bt_c):
    """Remember `bt_c` (H, W float32 C, NaN where nothing was measured) as
    the numbers behind the picture `sheet`, for as long as it lives."""
    import weakref
    key = id(sheet)

    def _gone(_ref, key=key):
        _SHEET_VALUES.pop(key, None)
    _SHEET_VALUES[key] = (weakref.ref(sheet, _gone), bt_c)


def _sheet_values(arr):
    hit = _SHEET_VALUES.get(id(arr))
    if hit is None or hit[0]() is not arr:
        return None
    return hit[1]


def _val_b64(bt_c):
    """The `val` layer for a sheet's numbers, or None when there are none."""
    if bt_c is None:
        return None
    sub = np.asarray(bt_c, dtype="float32")[::SAT_VALUE_STEP,
                                            ::SAT_VALUE_STEP]
    ok = np.isfinite(sub)
    if not ok.any():
        return None
    counts = np.round(_counts_from_bt(np.where(ok, sub, 0.0) + 273.15))
    a = np.zeros(sub.shape + (4,), dtype="uint8")
    a[..., 0] = a[..., 1] = a[..., 2] = counts.astype("uint8")
    a[..., 3] = np.where(ok, 255, 0).astype("uint8")
    return _png_b64(np.ascontiguousarray(a), gray=True)


def _product_has_values(product):
    """Do this imagery product's sheets carry `val` layers: the Sandwich
    (its tint is the window channel's) and the thermal bands."""
    if product == "fb_sandwich":
        return True
    try:
        import sector_map as SM
        return (SM._slider_product_for("goes-19", product)[0]
                in SM._SLIDER_THERMAL)
    except Exception:                                          # noqa: BLE001
        return False


def _bird_values(SM, sat_id, pid, win, wpx, hpx, max_tiles, ts_try,
                 ts_str):
    """(brightness temperature C, measured) behind a SLIDER bird's picture
    of a thermal band over this window, or None: the counts its palette
    index carries, which is exactly what sector_map._thermal_lut drew the
    picture from. Pinned to the slot the picture came from, so a scan
    published between the two reads cannot put one moment's numbers under
    another's colors."""
    if pid not in getattr(SM, "_SLIDER_THERMAL", ()):
        return None
    if (sat_id, pid, "full_disk") in getattr(SM, "_slider_unpaletted", ()):
        return None                     # CIRA's picture: no counts under it
    try:
        slot = ts_try
        if slot is None and ts_str:
            slot = SM._slider_nearest_ts(sat_id, pid, SM._slot_of(ts_str),
                                         sector="full_disk")
        got = SM._slider_warp_counts(sat_id, win, wpx, hpx,
                                     max_tiles=max_tiles, product=pid,
                                     ts_override=slot, sector="full_disk")
    except Exception as e:                                     # noqa: BLE001
        log.warning("imagery: %s counts for the colorbar unavailable (%s)",
                    sat_id, e)
        return None
    if got is None:
        return None
    counts, ok, _ts = got
    return ((np.asarray(SM._ir_bt_from_counts(counts)) - 273.15
             ).astype("float32"), np.asarray(ok, dtype=bool))


# HOW SHARP THE PHOTOGRAPHIC SHEETS MAY BE, AND WHAT PAYS FOR IT.
#
# The whole bundle crosses to the page as ONE runJavaScript call, so bytes
# are not a tidiness concern here -- they are the ceiling on resolution.
# Every px/deg the imagery gains costs bytes as the SQUARE, so the encoder
# is what decides how sharp the globe is allowed to be.
#
# PNG was the wrong container for this content and had been since the
# imagery mode was added. PNG is lossless and predicts each row from the
# last, which is superb on the radar's fifteen flat colours and close to
# worthless on a photograph of cloud: measured on a real Sandwich tile
# (1024x1024, 2026-09-07) it spent 2.68 MB and 458 ms. The same tile as
# WebP at quality 92 is 0.56 MB and 55 ms -- 4.8x smaller and 8x faster to
# write, which buys both a sharper globe AND a quicker warm sweep.
#
# WHY 92, AND WHY THE LOSS IS ACCEPTABLE HERE WHEN IT IS NOT FOR RADAR.
# WebP's lossy mode subsamples chroma, so its error does not fall much
# below an RMS of ~10 counts however high the quality goes (measured
# 11.2 at q80, 10.1 at q98) -- that error lives entirely in the
# single-pixel speckle at the edges of the Sandwich enhancement, and at
# 2x magnification the round trip is not tellable from the original. What
# it must never touch is a CATEGORICAL picture, where a smeared colour is
# a misread number: the radar sheets keep their exact palette PNG, and so
# does the grey cloud veil, whose two-channel encoding is already smaller
# than WebP would make it.
WEBP_QUALITY = 92
# libwebp's speed/size dial. 2 is the knee: 0-2 all land within a percent
# of the same bytes, 4 doubles the time and 6 costs 6x for nothing.
WEBP_METHOD = 2


def _png_b64(arr, quantize=False, gray=False, photo=False):
    """An (H, W, 4) uint8 sheet as base64, or None if it is malformed.

    `photo` ships it as WebP, which is what every full-colour SATELLITE
    sheet wants and what nothing else does -- see WEBP_QUALITY above.
    `gray` ships it as grey+alpha PNG, which is exact for a sheet whose
    three colour channels already carry the same number (the cloud layer)
    and wrong for anything else. `quantize` folds the picture onto a
    255-color adaptive palette plus one transparent index --
    fb_meso_web.axes_image's trade, for the same reason and with the same
    caveat: it is very nearly lossless on banded data (a radar colortable
    has fifteen colors in it) and visibly banded on a photograph, so the
    satellite sheet does not take it.

    The viewer sniffs which container came back rather than being told
    (see meso_globe.html's decoder), so a cache holding tiles written
    before this moved to WebP keeps decoding alongside the new ones.
    """
    from PIL import Image
    a = np.asarray(arr, dtype="uint8")
    if a.ndim != 3 or a.shape[2] != 4:
        return None
    if not (a[..., 3] > 0).any():
        # Wholly transparent, and encoded anyway -- see _sheet. A picture
        # of nothing is a few hundred bytes either way.
        quantize = photo = False
    img = Image.fromarray(a, "RGBA")
    if photo:
        buf = io.BytesIO()
        try:
            img.save(buf, format="WEBP", quality=WEBP_QUALITY,
                     method=WEBP_METHOD)
        except Exception as e:                                 # noqa: BLE001
            # A Pillow built without WebP would otherwise take the whole
            # globe down; a fatter sheet is a much smaller problem.
            log.warning("webp encode unavailable (%s) -- falling back to "
                        "PNG, which ships a coarser globe", e)
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    if quantize:
        # Alpha survives as a palette index: quantize the RGB, then punch the
        # transparent pixels back out. Straight P-mode conversion of an RGBA
        # image drops alpha to black, which would paint a black world under
        # the echoes.
        clear = a[..., 3] == 0
        p = img.convert("RGB").convert("P", palette=Image.ADAPTIVE, colors=255)
        idx = np.asarray(p)
        idx = np.where(clear, 255, np.minimum(idx, 254)).astype("uint8")
        pal = list(p.getpalette() or [])[:255 * 3]
        pal += [0] * (255 * 3 - len(pal)) + [0, 0, 0]
        out = Image.fromarray(idx, "P")
        out.putpalette(pal)
        out.info["transparency"] = 255
        buf = io.BytesIO()
        out.save(buf, format="PNG", optimize=True, transparency=255)
    elif gray:
        # GREY + ALPHA, two channels instead of four. Not a compression
        # trick: the cloud sheet IS grey now (see _cloud_rgba), so three
        # identical colour channels are three copies of the same number.
        # Lossless, decodes to the same pixels, and measured at 65% of the
        # RGBA encoding of the same sheet -- which is most of what the finer
        # focus sheet costs to ship.
        buf = io.BytesIO()
        Image.fromarray(np.dstack([a[..., 0], a[..., 3]]), "LA").save(
            buf, format="PNG", optimize=True)
    else:
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _wrap_into(sheet, extent, src, src_extent, score=None, src_score=None):
    """Blit `src` (an RGBA array on `src_extent`) into `sheet` on `extent`,
    wrapping across the antimeridian and honoring a per-pixel score.

    Both grids are plate-carrée at the SAME pixels per degree -- the callers
    snap every window to the sheet's own lattice -- so this is a slice, not
    a resample. That matters for more than speed: resampling a satellite
    disk twice (once out of the geostationary projection, once onto a world
    sheet) softens the limb where it is already worst.

    `score` is the sheet's running "how good is the pixel already there"
    array and `src_score` this source's; lower wins. Pass neither for a
    plain paint-over.
    """
    H, W = sheet.shape[0], sheet.shape[1]
    sh, sw = src.shape[0], src.shape[1]
    ppd_x = W / float(extent[1] - extent[0])
    ppd_y = H / float(extent[3] - extent[2])
    # Top-left of the source in sheet pixels. Latitude is north-down.
    y0 = int(round((extent[3] - src_extent[3]) * ppd_y))
    x0f = (src_extent[0] - extent[0]) * ppd_x
    x0 = int(round(x0f))
    for j0 in range(0, sh):
        j = y0 + j0
        if j < 0 or j >= H:
            continue
        # Column indices, wrapped. Done as one modulo per row rather than a
        # loop: a world sheet is 1440 columns and this runs five times.
        cols = (np.arange(sw) + x0) % W if (extent[1] - extent[0]) >= 359.9 \
            else np.arange(sw) + x0
        keep = (cols >= 0) & (cols < W)
        cols = cols[keep]
        row = src[j0][keep]
        alive = row[:, 3] > 0
        if src_score is not None and score is not None:
            alive &= src_score[j0][keep] < score[j, cols]
        if not alive.any():
            continue
        sel = cols[alive]
        sheet[j, sel] = row[alive]
        if src_score is not None and score is not None:
            score[j, sel] = src_score[j0][keep][alive]


# ---------------------------------------------------------------------------
# Satellite
# ---------------------------------------------------------------------------
def _nadir_score(extent, w, h, sat_lon):
    """Angular distance from a bird's sub-satellite point, per pixel, in
    degrees -- the merge rule where two disks overlap.

    Nadir distance and not "whichever bird was fetched last": the birds
    overlap by thirty-odd degrees of longitude, and the overlap is exactly
    where each one's imagery is worst. Taking the closer bird puts the seam
    where the two are equally foreshortened, which is the only place it does
    not read as a step in the cloud field.
    """
    lons = np.linspace(extent[0], extent[1], w)[None, :]
    lats = np.linspace(extent[3], extent[2], h)[:, None]
    dlon = np.abs(((lons - sat_lon + 180.0) % 360.0) - 180.0)
    # Great-circle distance to (0, sat_lon). Cheap and exact enough: the
    # comparison only has to order two birds, not measure either.
    c = (np.cos(np.radians(lats)) * np.cos(np.radians(dlon)))
    return np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))


# How much of a fetched disk may be blank before the slot is judged
# mid-publish. See _published.
BLANK_ROW_LIMIT = 0.06
# How many slots back to walk looking for a whole one. The full disk scans
# every 10 minutes, so three is half an hour -- past that the imagery is
# stale enough that no imagery is the more honest answer.
SLOT_WALKBACK = 3


def _ir_birds():
    """{sat id: window-channel product} for the birds whose feed carries
    CALIBRATED COUNTS, read off sector_map's own table.

    Three of the five: GOES-19, GOES-18 and Himawari come off CIRA SLIDER as
    palette PNGs whose index is still the McIDAS brightness count, so
    sector_map._ir_bt_from_counts turns them back into kelvin. The two
    Meteosats come off EUMETView, which serves finished pictures -- see
    _met_ir_birds for how they are brought onto the same temperature scale.
    """
    import sector_map as SM
    return {sid: parts[1] for sid, parts in SM._SANDWICH_PARTS.items()}


def _met_ir_birds():
    """{sat id: (greyscale IR layer, slot minutes)} for the Meteosats.

    Both entries are DERIVED from sector_map's own EUMETView tables -- the
    layer is what its product code 14 (the IR window) resolves to, and the
    cadence is the bird's declared slot length -- so a layer rename lands in
    one place.

    The STYLE is deliberately dropped. sector_map asks GeoServer for MTG's
    enhanced style so the satellite map's Meteosat half matches SLIDER's
    colouring; this layer wants the opposite. A styled raster's luminance is
    not monotone in temperature (a colour ramp goes up and down), and
    luminance is exactly what the fit below reads. Unstyled, GeoServer serves
    the plain grey default -- verified 2026-09-05, channel spread 0.00 on
    both birds -- where cold is bright and the scale is a line.
    """
    import sector_map as SM
    out = {}
    for sid, cfg in SM._EUMETVIEW_LAYERS.items():
        hit = SM._EUMETVIEW_BY_CODE.get(sid, {}).get("14")
        if hit is None:
            continue
        layer = hit[0]
        if isinstance(layer, tuple):
            layer = layer[0]                   # the bare layer, no style
        out[sid] = (layer, cfg[4])
    return out


# The quantile ladder the Meteosat luminance fit is measured on, and the
# guards it is refused under. Same shape as sector_map._level_to, which
# matches one RENDERING to another between two quantiles; this goes one level
# further and maps a rendering onto TEMPERATURE, so it is fitted across a
# ladder rather than two points and checked for sign.
_FIT_Q = (2.0, 5.0, 10.0, 25.0, 50.0, 75.0, 90.0, 95.0, 98.0)
_FIT_MIN_PX = 2000        # too little shared ground to fit anything on
_FIT_MIN_SPREAD = 8.0     # a flat raster, or a scene with no range in it
# Kelvin per count. Cold is BRIGHT on a greyscale IR, so the slope must be
# NEGATIVE -- a positive one means the layer is not what this assumes and the
# fit is refused rather than inverted. The magnitude bounds are the full
# 0-255 ramp spanning somewhere between 30 and 300 K; measured 2026-09-05,
# MTG came out at -0.50 and MSG at -0.34, comfortably inside.
_FIT_SLOPE_LIMITS = (-1.2, -0.12)
# How strongly the rendering and the measurement have to DISAGREE in sign
# before the fit is believed. This is the orientation test, and it cannot be
# done on the fit itself: the quantiles are paired inverted by construction,
# so a slope comes out negative whichever way round the layer actually runs,
# and a sign check on it can never fail. The correlation over the shared
# pixels is the thing that knows -- strongly negative for the greyscale IR
# this reads, near zero for a raster of somewhere else or some other time,
# positive for a layer where warm is bright. Measured live 2026-09-05: MTG
# against GOES-19 came back at -0.88 and MSG/IODC against Himawari at -0.69,
# the weaker one being twenty minutes off its neighbour's frame.
_FIT_MIN_CORR = -0.5

# Where a disk stops being worth believing, in degrees of ground from the
# sub-satellite point.
#
# LIMB COOLING is the reason. At a grazing view angle the window channel is
# looking through far more atmosphere than it does at nadir, so the measured
# temperature falls by tens of kelvin with no cloud involved -- and this
# layer turns temperature into colour and opacity, so the outer ring of every
# disk came back as a bright orange arc of cloud that is not there (seen at
# 65-75 N on the first five-bird mosaic, 2026-09-05).
#
# Faded rather than cut, and over twelve degrees rather than at a line: a hard
# edge would trade a false arc for a real one, and confidence in the pixel
# genuinely falls off gradually. Where two birds overlap this costs nothing --
# the nadir merge was already giving the pixel to the closer one. What it does
# cost is the poles, which no geostationary bird sees well and none of them
# can cover for each other on.
LIMB_FADE_DEG = (58.0, 70.0)


def _limb_taper(nadir):
    """Alpha weight from a nadir-distance field: 1 inside, 0 past the limb."""
    lo, hi = LIMB_FADE_DEG
    return np.clip((hi - np.asarray(nadir)) / max(hi - lo, 1e-6), 0.0, 1.0)


def _fit_luma_to_bt(bt, luma, both):
    """(a, b) mapping a greyscale IR rendering's luminance onto brightness
    temperature, fitted over ground it SHARES with a calibrated bird, or None.

    Why fitted and not baked: the two Meteosat feeds are different
    instruments rendered by a WMS on its own stretch, and measured against
    their calibrated neighbours on 2026-09-05 they came out at different
    slopes -- MTG -0.50 K/count against GOES-19, MSG -0.34 against Himawari.
    One constant would have been wrong for one of them, and a stretch that
    changes upstream would go on being wrong silently. Fitting live costs
    nothing: the overlap is ground both sheets were being fetched for
    anyway.

    QUANTILES, not pixels. The two frames are a scan cycle apart, so a cloud
    has moved a pixel or two between them and a per-pixel regression would
    be fitting that displacement as much as the ramp. Their DISTRIBUTIONS
    over the same box describe the same scene regardless -- the same reason
    sector_map._level_to matches its halves on quantiles.

    Paired inverted, cold against bright, because that is the convention a
    greyscale IR image is drawn to; the sign check below is what makes that
    an assertion rather than an assumption.
    """
    n = int(np.count_nonzero(both))
    if n < _FIT_MIN_PX:
        return None
    b = np.asarray(bt, dtype="float64")[both]
    lu = np.asarray(luma, dtype="float64")[both]
    if b.std() < 1e-6 or lu.std() < 1e-6:
        return None
    corr = float(np.corrcoef(b, lu)[0, 1])
    if not (corr <= _FIT_MIN_CORR):
        log.warning("satellite: a luminance fit correlated at %+.2f against "
                    "its calibrated neighbour (wanted <= %.2f) -- the layer "
                    "is not the plain grey ramp this reads, or the two "
                    "frames are not the same scene; left out",
                    corr, _FIT_MIN_CORR)
        return None
    qb = np.percentile(b, _FIT_Q)
    ql = np.percentile(lu, _FIT_Q)[::-1]       # cold BT <-> bright luma
    if (qb.max() - qb.min()) < _FIT_MIN_SPREAD:
        return None
    if (ql.max() - ql.min()) < _FIT_MIN_SPREAD:
        return None
    a, c = np.polyfit(ql, qb, 1)
    if not (np.isfinite(a) and np.isfinite(c)):
        return None
    _fit_luma_to_bt.corr = corr        # what the caller logs
    if not (_FIT_SLOPE_LIMITS[0] <= a <= _FIT_SLOPE_LIMITS[1]):
        log.warning("satellite: a luminance fit came back at %.3f K/count, "
                    "outside %s -- the layer is not the plain grey ramp this "
                    "reads, so it is left out", a, _FIT_SLOPE_LIMITS)
        return None
    return float(a), float(c)


def _published(counts, ok):
    """Is this disk a FINISHED frame, or one caught mid-publish?

    SLIDER writes a timeslot's tiles progressively, and a slot whose tiles
    are missing 404s -- which _slider_fetch_tiles already catches and walks
    back from. This is the other failure, the one it cannot see: the tiles
    are all there and some of them hold a partially composited scene. It
    arrives as bands of a single flat value across the disk (observed
    2026-09-05 on goes-19: black rows, a red single-channel stripe and a
    white wedge inside an otherwise correct frame), and on the count plane
    that reads as whole rows of ZERO.

    Count 0 is not a temperature anyone scans: _ir_bt_from_counts puts it at
    +57 C, warmer than any surface on the disk. An entire row of it inside
    the valid footprint is an artifact by construction. Rows are counted
    rather than pixels because the corruption arrives in scan lines.
    """
    c = np.asarray(counts)
    good = np.asarray(ok, dtype=bool)
    rows = good.sum(axis=1)
    live = rows > (0.25 * c.shape[1])       # rows with a real span of disk
    if not live.any():
        return False                        # nothing came back at all
    dead = ((c == 0) & good).sum(axis=1)
    blank = (dead[live] >= rows[live] - 1).mean()
    return bool(blank <= BLANK_ROW_LIMIT)


# The clear-sky reference is a morphological CLOSING of the scene's warm
# envelope, and the operator is the whole argument.
#
# A closing fills cold features SMALLER than its element with the warmth
# around them, and leaves larger structure exactly where it was. Cloud is the
# small thing; terrain and coastlines are the large ones, and they are cold
# and warm for reasons that have nothing to do with weather.
#
# The first cut used a plain maximum filter -- grow the warm envelope until it
# escapes the cloud -- and it works beautifully over water and is a disaster
# over land. Measured at 1.5 degrees of reach: the whole of Queensland drew as
# cloud at local noon, with a bright false rim tracing the Gulf of
# Carpentaria, because a windowed maximum next to hot land reads cool water as
# a depression. The Andes drew as a permanent white ridge for the same reason
# at 4 degrees. A closing at 2 leaves both of them alone.
#
# 2 degrees is what the pair of failures allows. Larger recovers more of a
# solid stratocumulus deck (whose interior has no warm neighbour to find) and
# starts filling across mountain ranges; smaller keeps every ridge and loses
# the decks. Cellular decks come through either way -- open and closed cells
# both leave warm gaps well inside 2 degrees, which is exactly the scale a
# closing is built to reach into.
CLEAR_SKY_BLOCK_DEG = 0.25    # the envelope is taken per block, then closed
CLEAR_SKY_CLOSE_DEG = 2.0     # ...with an element this wide


# How much of a bird's window may be an exactly-flat saturated field
# before the slot is judged mid-publish. Measured on the live tear
# (goes-18 GeoColor 20260907085022): the wedge held 21% of the window at
# pure white; the clean slots either side held 0.0%. Real overcast and
# ice are bright but never EXACTLY one value over a twelfth of a disk.
TORN_FLAT_LIMIT = 0.08


def _torn_picture(rgba):
    """Is this PICTURE a mid-publish frame? _published's tear, read off
    the pixels instead of the count plane -- the imagery path has no
    counts to read.

    The artifact is a POLYGON of one flat saturated value (the white
    wedge -- seen twice on the live globe, and Evan knows it from the
    feed itself: "the GOES has been doing that"), not full scan rows, so
    a row test misses it. This one asks: what fraction of the window is
    EXACTLY flat (identical to its right and down neighbours) AND
    saturated -- pure white, or a pure single channel (the red-stripe
    variant)? Genuinely black regions are exempt: GeoColor's night ocean
    away from any lights is legitimately flat black, and flagging it
    would walk back every quiet Pacific night forever."""
    ok = rgba[..., 3] > 0
    n_ok = int(ok.sum())
    if n_ok < 1000:
        return False                 # nothing to judge; the caller's None case
    px = rgba[..., :3].astype("int16")
    same = (np.all(px[:, 1:] == px[:, :-1], axis=2)[1:, :]
            & np.all(px[1:, :] == px[:-1, :], axis=2)[:, 1:]
            & ok[1:, 1:])
    sub = px[1:, 1:]
    white = np.all(sub >= 250, axis=2)
    stripe = (np.max(sub, axis=2) >= 250) & (np.min(sub, axis=2) <= 5)
    torn = same & (white | stripe)
    return bool(torn.sum() / float(n_ok) > TORN_FLAT_LIMIT)


def _torn_frame(SM, sat_id, slider_pid, rgba, win, wpx, hpx, max_tiles,
                ts_override):
    """_torn_picture, except for the thermal bands sector_map draws on
    FrostByte's own scale (sector_map._SLIDER_THERMAL). Those are read off
    their COUNTS, so the count plane's own test (_published) is the honest
    one -- and the picture test is the wrong one there: the WV table is
    pure red to yellow from -15 C up and the IR one runs through pure red
    and green, flat and saturated exactly where a dry slot or a warm deck
    is, which _torn_picture would walk back as a mid-publish frame. The
    count plane is the tiles the picture was just drawn from, so this is a
    re-warp out of the tile cache, not a second download."""
    if slider_pid not in getattr(SM, "_SLIDER_THERMAL", ()):
        return _torn_picture(rgba)
    try:
        got = SM._slider_warp_counts(sat_id, win, wpx, hpx,
                                     max_tiles=max_tiles, product=slider_pid,
                                     ts_override=ts_override,
                                     sector="full_disk")
    except Exception:                                          # noqa: BLE001
        got = None
    if got is None:
        return False                 # the picture landed; nothing to judge
    return not _published(got[0], got[1])


def _clear_sky_bt(bt_c, ok, ppd):
    """The temperature this scene would read with no cloud in it, in C.

    Block maxima (the warm envelope, robust to a cold pixel or two), closed
    against an element a couple of degrees across, smoothed, and put back on
    the pixel grid. None if scipy is not here to do the morphology, which
    leaves the caller on the absolute test alone.
    """
    try:
        from scipy.ndimage import grey_closing, uniform_filter, zoom
    except ImportError:                                     # pragma: no cover
        log.warning("satellite: no scipy, so the cloud layer keeps only the "
                    "cold half of the band")
        return None
    b = max(1, int(round(CLEAR_SKY_BLOCK_DEG * float(ppd))))
    H, W = bt_c.shape
    # A sentinel rather than NaN: a block-wise nanmax over a sheet that runs
    # past the limb is all-NaN slices by the thousand, and each one is a
    # RuntimeWarning on the subprocess's stderr.
    void = -1e30
    a = np.pad(np.where(np.asarray(ok, dtype=bool), bt_c, void),
               ((0, (-H) % b), (0, (-W) % b)), constant_values=void)
    coarse = a.reshape(a.shape[0] // b, b, a.shape[1] // b, b).max(axis=(1, 3))
    live = coarse > (void / 2.0)
    if not live.any():
        return None
    # Blocks with nothing in them (past the limb, outside the fetched block)
    # take the scene's median rather than its warmest: a hole must not be able
    # to invent a warm reference and paint the ground beside it as cloud.
    coarse = np.where(live, coarse, float(np.median(coarse[live])))
    # Off the block's REAL ground size, not the nominal one: a block is a whole
    # number of pixels, so at 6 px/deg it is a third of a degree and at 38 it
    # is a quarter. The element is two degrees of ground either way, which is
    # the only version of it the argument above is about.
    n = max(1, int(round(CLEAR_SKY_CLOSE_DEG / (b / float(ppd)))))
    coarse = grey_closing(coarse, size=n, mode="nearest")
    coarse = uniform_filter(coarse, size=3, mode="nearest")
    out = zoom(coarse, (a.shape[0] / coarse.shape[0],
                        a.shape[1] / coarse.shape[1]), order=1, mode="nearest")
    return out[:H, :W]


def _cloud_rgba(bt_c, ok, ppd=None):
    """A brightness-temperature field (degrees C) as CLOUD: neutral grey to
    white, transparent to opaque, both read off the temperature.

    OPACITY IS THE WARMER OF TWO TESTS, and it takes two because one cannot
    cover the band. Against its own sky: colder than the clear-sky reference
    by CLOUD_DEP_MIN_K, which is what finds the warm half -- trade cumulus, a
    stratocumulus deck, fog -- wherever on the planet it sits. And against
    the thermometer: colder than CLOUD_CLEAR_C outright, which needs no
    reference and so still answers where the reference cannot be trusted,
    inside a storm shield with no clear sky in reach of it. `ppd` is what the
    first test costs; without it only the second runs.

    BRIGHTNESS IS SEPARATE FROM BOTH, and ends somewhere else again. Opacity
    is finished at CLOUD_SOLID_C, where a top stops being something you can
    see the ground through; brightness goes on to CLOUD_WHITE_C, which is
    what keeps a -70 top distinguishable from a -40 one after opacity has run
    out of range.

    Neutral, not the 'ch 14' enhancement -- see the note above the
    thresholds. What the enhancement was doing here was putting a second
    rainbow temperature scale on a map that already had one, and the half of
    it that is grey was being eaten by the fill underneath.

    Taking TEMPERATURE rather than counts is what lets the Meteosats, whose
    feed has no counts, arrive on the same scale and wear the same greys
    (see _fit_luma_to_bt).
    """
    bt_c = np.asarray(bt_c, dtype="float64")
    a = np.clip((CLOUD_CLEAR_C - bt_c)
                / max(CLOUD_CLEAR_C - CLOUD_SOLID_C, 1e-6), 0.0, 1.0)
    if ppd:
        bg = _clear_sky_bt(bt_c, ok, ppd)
        if bg is not None:
            dep = np.clip((bg - bt_c - CLOUD_DEP_MIN_K)
                          / max(CLOUD_DEP_SOLID_K - CLOUD_DEP_MIN_K, 1e-6),
                          0.0, 1.0)
            a = np.maximum(a, dep)
    a = a ** CLOUD_ALPHA_GAMMA
    a = np.where(np.asarray(ok, dtype=bool), a, 0.0)
    lum = np.clip((CLOUD_LUMA_WARM_C - bt_c)
                  / max(CLOUD_LUMA_WARM_C - CLOUD_WHITE_C, 1e-6), 0.0, 1.0)
    lum = CLOUD_MIN_LUMA + (1.0 - CLOUD_MIN_LUMA) * lum ** 0.85
    out = np.zeros(bt_c.shape + (4,), dtype="uint8")
    g = np.clip(lum * 255.0 + 0.5, 0, 255).astype("uint8")
    out[..., 0] = out[..., 1] = out[..., 2] = g
    out[..., 3] = np.clip(a * 255.0 + 0.5, 0, 255).astype("uint8")
    return out


def _fetch_ir(SM, sat_id, win, wpx, hpx, product, max_tiles):
    """One bird's window channel on `win`, as (bt_c, ok, ts), walking back
    through timeslots until a frame arrives that is actually finished."""
    slots = None
    for attempt in range(SLOT_WALKBACK):
        ts_override = None
        if attempt:
            if slots is None:
                slots = SM._slider_latest_ts(sat_id, product=product,
                                             sector="full_disk") or []
            if attempt >= len(slots):
                break
            ts_override = slots[attempt]
        got = SM._slider_warp_counts(sat_id, win, wpx, hpx,
                                     max_tiles=max_tiles, product=product,
                                     ts_override=ts_override,
                                     sector="full_disk")
        if got is None:
            continue
        counts, ok, ts = got
        if _published(counts, ok):
            return SM._ir_bt_from_counts(counts) - 273.15, ok, ts
        log.warning("satellite: %s slot %s came back mid-publish; "
                    "falling back a scan", sat_id, ts or "latest")
    return None


def _fetch_met_ir(SM, sat_id, win, wpx, hpx, layer, step, at=None):
    """One Meteosat's greyscale IR on `win`, as (luma, ok, ts).

    Through sector_map's own slot walk rather than a clock: EUMETView
    answers a slot it has not published yet with an empty raster, and a
    half-ingested one renders with granule-shaped holes, both of which
    _eumetview_walk already knows how to step back from. It is handed a cfg
    with no NIGHT layer, which is what makes it return the raster straight
    instead of compositing a day/night view -- an IR window channel has no
    night side to fill.

    `at` pins the scan to a loop bucket the way the color view's is (see
    _eumet_frame_at) -- the Euro sandwich's tint has to ride the same
    minute as the base it tints.
    """
    w, h = SM._eumetview_clamp(wpx, hpx)
    cfg = (layer, "", "IR", "", step)
    if at is not None:
        got = _eumet_frame_at(SM, cfg, win, w, h, at)
    else:
        got = SM._eumetview_walk(cfg, win, w, h, sat_id)
    if got is None:
        return None
    rgba, when, _label = got
    if rgba.shape[0] != hpx or rgba.shape[1] != wpx:
        lo = np.linspace(win[0], win[1], rgba.shape[1])
        la = np.linspace(win[3], win[2], rgba.shape[0])
        rgba = SM.resample_rgba_to_extent(rgba, lo, la, win, wpx, hpx)
        if rgba is None:
            return None
    luma = rgba[..., :3].astype("float32").mean(axis=2)
    ok = rgba[..., 3] > 0
    return luma, ok, when.strftime("%Y-%m-%d %H:%M UTC")


def _wrap_plane(plane, extent, src, valid, src_extent, op="set"):
    """_wrap_into's sibling for a SCALAR (or stacked) field: fold `src`
    into `plane` wherever `valid`, on the same snapped lattice, wrapping
    at the antimeridian exactly as the picture blit does.

    `op` is how it folds. "set" records what a calibrated bird measured
    so the Meteosats can be fitted against it; "min" and "add" are the
    feathered merge's two reductions (the closest-nadir plane, then the
    weighted accumulation -- see _imagery_mosaic). `valid` may be None
    when every source pixel counts."""
    H, W = plane.shape[0], plane.shape[1]
    sh, sw = src.shape[0], src.shape[1]
    ppd_y = H / float(extent[3] - extent[2])
    ppd_x = W / float(extent[1] - extent[0])
    y0 = int(round((extent[3] - src_extent[3]) * ppd_y))
    x0 = int(round((src_extent[0] - extent[0]) * ppd_x))
    world = (extent[1] - extent[0]) >= 359.9
    cols_all = np.arange(sw) + x0
    if world:
        cols_all = cols_all % W
    for j0 in range(sh):
        j = y0 + j0
        if j < 0 or j >= H:
            continue
        keep = (cols_all >= 0) & (cols_all < W)
        cols = cols_all[keep]
        v = valid[j0][keep] if valid is not None \
            else np.ones(cols.shape, dtype=bool)
        if not v.any():
            continue
        sel, row = cols[v], src[j0][keep][v]
        if op == "min":
            plane[j, sel] = np.minimum(plane[j, sel], row)
        elif op == "add":
            # np.add.at, not +=: a wrapped window can land two source
            # columns on one sheet column, and fancy-index += keeps only
            # the last write.
            np.add.at(plane, (j, sel), row)
        else:
            plane[j, sel] = row


def _wrap_gather(plane, extent, shape, src_extent):
    """The inverse read: `plane`'s values under a window, as a
    window-shaped array -- with the same wrapping, which is why this is
    not a slice. Ground the window covers that falls off the plane comes
    back as the fill (the plane's dtype max matters to nobody; callers
    pass planes seeded with their own neutral value)."""
    H, W = plane.shape[0], plane.shape[1]
    sh, sw = int(shape[0]), int(shape[1])
    out = np.full((sh, sw), np.inf, dtype=plane.dtype)
    ppd_y = H / float(extent[3] - extent[2])
    ppd_x = W / float(extent[1] - extent[0])
    y0 = int(round((extent[3] - src_extent[3]) * ppd_y))
    x0 = int(round((src_extent[0] - extent[0]) * ppd_x))
    world = (extent[1] - extent[0]) >= 359.9
    cols_all = np.arange(sw) + x0
    if world:
        cols_all = cols_all % W
    keep = (cols_all >= 0) & (cols_all < W)
    cols = cols_all[keep]
    for j0 in range(sh):
        j = y0 + j0
        if j < 0 or j >= H:
            continue
        out[j0][keep] = plane[j, cols]
    return out


def _plane_window(plane, extent, win):
    """The slice of `plane` that `win` covers, as (view, y0, x0). None when
    the window falls off the plane -- which a wrapped one can, and there is
    nothing to fit against there."""
    H, W = plane.shape
    ppd_y = H / float(extent[3] - extent[2])
    ppd_x = W / float(extent[1] - extent[0])
    y0 = int(round((extent[3] - win[3]) * ppd_y))
    x0 = int(round((win[0] - extent[0]) * ppd_x))
    return y0, x0


def _bird_window(SM, sat_id, ext, ppd_x, ppd_y):
    """One bird's disk, clipped to the sheet in latitude and SNAPPED to the
    sheet's pixel lattice so the blit is a slice and two birds' windows share
    a grid where they overlap. Longitude is left unwrapped -- a disk centred
    on 140E runs past the antimeridian, the warp is happy with lon > 180,
    and _wrap_into puts the pixels back.

    Returns (win, wpx, hpx) or None where the disk misses the sheet. Shared
    by both mosaics -- the cloud field and the full imagery are different
    readings of the same five disks, and the geometry of where each disk
    lands must not be able to drift between them."""
    disk = SM.geo_disk_extent(sat_id)
    if disk is None:
        return None
    lat0 = max(min(disk[2], disk[3]), min(ext[2], ext[3]))
    lat1 = min(max(disk[2], disk[3]), max(ext[2], ext[3]))
    if lat1 - lat0 < 1.0:
        return None
    if (ext[1] - ext[0]) < 359.9:
        # THE DISK GOES INTO THE BOX'S FRAME FIRST. Both are already
        # unwrapped -- geo_disk_extent files Himawari's at 69..212 and
        # GOES-18's at -208..-66, and a Pacific view reports itself at
        # -200..-100 -- so the two can describe overlapping ground and
        # still fail to overlap as numbers. One turn of the planet, taken
        # from the middles, and they compare.
        k = round((((ext[0] + ext[1]) / 2.0)
                   - ((disk[0] + disk[1]) / 2.0)) / 360.0)
        d0, d1 = disk[0] + k * 360.0, disk[1] + k * 360.0
        lo0, lo1 = max(d0, ext[0]), min(d1, ext[1])
        if lo1 - lo0 < 1.0:
            return None
    else:
        lo0, lo1 = disk[0], disk[1]
    x0 = math.floor((lo0 - ext[0]) * ppd_x)
    x1 = math.ceil((lo1 - ext[0]) * ppd_x)
    y0 = math.floor((ext[3] - lat1) * ppd_y)
    y1 = math.ceil((ext[3] - lat0) * ppd_y)
    win = [ext[0] + x0 / ppd_x, ext[0] + x1 / ppd_x,
           ext[3] - y1 / ppd_y, ext[3] - y0 / ppd_y]
    wpx, hpx = int(x1 - x0), int(y1 - y0)
    if wpx < 8 or hpx < 8:
        return None
    return win, wpx, hpx


def _cloud_mosaic(extent, ppd, max_tiles=12, birds=None, fits=None):
    """Every available bird's cloud field over `extent`, merged onto one
    plate-carree sheet by nadir distance. Returns (rgba, [ids], [stamps]).

    TWO PASSES, and the order is the point.

    First the birds whose feed carries calibrated counts -- GOES-19, GOES-18,
    Himawari -- which give brightness temperature outright. What they measure
    is kept in a temperature plane alongside the picture.

    Then the two Meteosats, whose feed is a rendered greyscale IR with no
    counts in it. Each is fitted onto that plane over the ground it SHARES
    with a calibrated neighbour (see _fit_luma_to_bt) and converted, so it
    joins the mosaic on the same temperature scale, wearing the same
    enhancement and masked by the same thresholds. Both have real overlap to
    fit on: MTG's disk reaches 71W against GOES-19's 3W, and MSG/IODC's
    reaches 117E against Himawari's 69E.

    The plane is written by the CALIBRATED birds only. Fitting one Meteosat
    against the other would chain two estimates and compound their error,
    and neither needs it.

    A bird that fails is SKIPPED, not fatal: a mosaic missing the Indian
    Ocean is still a mosaic, and the alternative is no cloud at all because
    one pyramid was mid-publish.

    `fits` supplies luminance fits made on another mosaic, used where this
    one cannot make its own -- a fit is a property of the bird's RENDERING,
    not of the box, and a tight view over Europe has no calibrated bird
    inside it to fit against. Returns the fits it made alongside the sheet
    so a caller can hand them on, and a COVERAGE fraction so it can tell a
    complete sheet from one with a bird missing out of it.
    """
    import sector_map as SM
    ext = list(extent)
    W, H = _sheet_size(ext, ppd)
    sheet = np.zeros((H, W, 4), dtype="uint8")
    score = np.full((H, W), 1e9, dtype="float32")
    bt_plane = np.full((H, W), np.nan, dtype="float32")
    # WHICH GROUND A BIRD ACTUALLY CLAIMED, as opposed to which ground came
    # out cloudy. The sheet cannot answer that -- transparent means "clear
    # here" and "nobody looked" alike -- and the difference decides whether
    # a fine sheet is safe to lay over a coarse one. See satellite().
    cov = np.zeros((H, W), dtype="float32")
    ppd_x = W / float(ext[1] - ext[0])
    ppd_y = H / float(ext[3] - ext[2])
    got, stamps, made = [], [], {}

    def _window(sat_id):
        return _bird_window(SM, sat_id, ext, ppd_x, ppd_y)

    def _place(sat_id, bt_c, ok, ts, keep_plane):
        nadir = _nadir_score(win, wpx, hpx, SM._SLIDER_GEO[sat_id]["lon"])
        # The sheet's own scale, so the clear-sky element is two degrees of
        # GROUND however fine this sheet happens to be. Both axes because a
        # window is snapped to the sheet lattice and they agree to a pixel.
        rgba = _cloud_rgba(bt_c, ok, ppd=(ppd_x + ppd_y) / 2.0)
        # The limb fades out rather than ending in a bright false arc; see
        # LIMB_FADE_DEG. Applied to the PICTURE only -- the temperature plane
        # keeps what was measured, because a limb pixel is still a fine
        # anchor for a fit even where it is not worth drawing.
        rgba[..., 3] = (rgba[..., 3].astype("float32")
                        * _limb_taper(nadir)).astype("uint8")
        _wrap_into(sheet, ext, rgba, win, score, nadir)
        if keep_plane:
            _wrap_plane(bt_plane, ext, bt_c, ok, win)
        _wrap_plane(cov, ext, np.ones(bt_c.shape, dtype="float32"), ok, win)
        got.append(sat_id)
        if ts:
            stamps.append(str(ts))

    want = list(birds) if birds is not None else None
    # ---- pass one: the calibrated birds --------------------------------
    table = _ir_birds()
    for sat_id, product in table.items():
        if want is not None and sat_id not in want:
            continue
        w = _window(sat_id)
        if w is None:
            continue
        win, wpx, hpx = w
        try:
            out = _fetch_ir(SM, sat_id, win, wpx, hpx, product, max_tiles)
        except Exception as e:                                 # noqa: BLE001
            log.warning("satellite: %s unavailable (%s)", sat_id, e)
            continue
        if out is None:
            log.warning("satellite: %s returned nothing usable", sat_id)
            continue
        bt_c, ok, ts = out
        _place(sat_id, bt_c, ok, ts, True)

    # ---- pass two: the Meteosats, fitted onto what pass one measured ----
    for sat_id, (layer, step) in _met_ir_birds().items():
        if want is not None and sat_id not in want:
            continue
        w = _window(sat_id)
        if w is None:
            continue
        win, wpx, hpx = w
        try:
            out = _fetch_met_ir(SM, sat_id, win, wpx, hpx, layer, step)
        except Exception as e:                                 # noqa: BLE001
            log.warning("satellite: %s unavailable (%s)", sat_id, e)
            continue
        if out is None:
            log.warning("satellite: %s returned no frame", sat_id)
            continue
        luma, ok, ts = out
        y0, x0 = _plane_window(bt_plane, ext, win)
        ref = bt_plane[max(0, y0):y0 + hpx, max(0, x0):x0 + wpx]
        sub = ok[max(0, -y0):max(0, -y0) + ref.shape[0],
                 max(0, -x0):max(0, -x0) + ref.shape[1]]
        lum = luma[max(0, -y0):max(0, -y0) + ref.shape[0],
                   max(0, -x0):max(0, -x0) + ref.shape[1]]
        fit = None
        if ref.size and sub.shape == ref.shape:
            fit = _fit_luma_to_bt(ref, lum, sub & np.isfinite(ref))
        if fit is not None:
            made[sat_id] = fit
            log.info("satellite: %s fitted at %.3f K/count, offset %.1f C "
                     "(r=%+.2f over the shared ground)", sat_id, fit[0],
                     fit[1], getattr(_fit_luma_to_bt, "corr", float("nan")))
        else:
            # No calibrated bird inside THIS box -- which is the normal case
            # for a tight view over Europe. A fit made on the world mosaic
            # describes the same rendering and carries over.
            fit = (fits or {}).get(sat_id)
            if fit is None:
                log.warning("satellite: %s has no calibrated overlap to fit "
                            "against and no fit to inherit; left out", sat_id)
                continue
            log.info("satellite: %s using the world mosaic's fit", sat_id)
        a, c = fit
        _place(sat_id, a * luma.astype("float64") + c, ok, ts, False)

    return sheet, got, stamps, made, cov


def _slider_slot_at(SM, sat_id, product, at):
    """The newest published SLIDER timeslot at or before `at` (naive UTC),
    with a minute of slack for the scan stamp, or None. What pins a bird
    into a loop bucket: the slot list is the feed's own word on what
    exists, so a bucket the bird never scanned simply goes without it."""
    slots = SM._slider_latest_ts(sat_id, product=product,
                                 sector="full_disk") or []
    target = int((at + timedelta(minutes=1)).strftime("%Y%m%d%H%M%S"))
    past = [s for s in slots if s <= target]
    return max(past) if past else None


def _eumet_frame_at(SM, cfg, win, wpx, hpx, at):
    """One Meteosat slot pinned near `at`: the bird's own cadence floors
    the target, and a slot that has not landed (or landed with
    granule-shaped holes) falls back one scan rather than failing the
    frame. Returns (rgba, when, label) like _eumetview_walk, or None."""
    step = int(cfg[4])
    when = at.replace(second=0, microsecond=0)
    when = when.replace(minute=(when.minute // step) * step)
    best = None
    for i in range(3):
        w_try = when - timedelta(minutes=step * i)
        got = SM._eumetview_frame(cfg, win, wpx, hpx, w_try)
        if got is None:
            continue
        arr, label = got
        cov = float((arr[..., 3] > 0).mean())
        if cov >= 0.25:
            return arr, w_try, label
        if best is None or cov > best[3]:
            best = (arr, w_try, label, cov)
    return best[:3] if best else None


# "remember college of dupage AND NOAA's satellite view is mixed in too.
# can't you get the nice resolution sat imagery from NOAA and combine that
# with slider?" -- NOAA STAR's CDN serves the ABI CONUS and PACUS GeoColor
# as whole half-kilometre-class frames (sector_map._star_conus_warp), about
# twice the linear detail SLIDER's full-disk pyramid tops out at. Where a
# window is being built finer than this, the STAR frame is laid over the
# SLIDER base inside its domain -- and under the sandwich it is tinted by
# the same counts first, so the sharper base wears the same product.
STAR_MIN_PPD = 45.0
# What the STAR feed resolves, for the pyramid's level pick: twice
# SLIDER's measured GeoColor native, which is what lets a view over its
# ground earn level 4 (136 px/deg) while the rest of the planet stays
# capped where SLIDER runs out.
STAR_NATIVE_PPD = 2 * IMAGERY_NATIVE_PPD


def _star_ground(box):
    """Does `box` overlap any bird's STAR CONUS domain? Gates the deep
    pyramid level and the warm's deepest sweep to ground the sharper feed
    exists for. One turn of the planet is allowed for, PACUS-style."""
    import sector_map as SM
    for sid in getattr(SM, "_STAR_DIRS", {}):
        dom = SM.star_domain_extent(sid)
        if dom is None:
            continue
        k = round((((box[0] + box[1]) / 2.0)
                   - ((dom[0] + dom[1]) / 2.0)) / 360.0)
        d0, d1 = dom[0] + k * 360.0, dom[1] + k * 360.0
        if (min(box[1], d1) - max(box[0], d0) > 0.5
                and min(box[3], dom[3]) - max(box[2], dom[2]) > 0.5):
            return True
    return False


def _star_overlay(SM, sat_id, rgba, win, wpx, hpx, product, at, max_tiles):
    """The bird's window with NOAA STAR's sharper frame laid over the
    ground it covers, or the window untouched when STAR has nothing --
    every failure leaves the SLIDER base standing, so the mix can only
    ever add detail."""
    try:
        got = SM._star_conus_warp(sat_id, win, wpx, hpx, at=at)
    except Exception as e:                                     # noqa: BLE001
        log.warning("imagery: %s STAR frame unavailable (%s)", sat_id, e)
        return rgba
    if got is None:
        return rgba
    srgba, _sts = got
    sok = srgba[..., 3] > 0
    if not sok.any():
        return rgba
    if product == getattr(SM, "_SLIDER_SANDWICH", "fb_sandwich"):
        # The sharper base wears the SAME product: tinted through
        # sector_map's own blend by the bird's counts, pinned to the same
        # bucket when the frame is. No tint, no paste -- plain GeoColor
        # inside a sandwich would read as a hole in the enhancement.
        ts_pin = None
        if at is not None:
            try:
                ts_pin = _slider_slot_at(
                    SM, sat_id, SM._SANDWICH_PARTS[sat_id][1], at)
            except Exception:                                  # noqa: BLE001
                return rgba
        try:
            got3 = SM._slider_warp_counts(
                sat_id, win, wpx, hpx, max_tiles=max_tiles,
                product=SM._SANDWICH_PARTS[sat_id][1],
                ts_override=ts_pin, sector="full_disk")
        except Exception:                                      # noqa: BLE001
            got3 = None
        if got3 is None:
            return rgba
        counts, cok, _cts = got3
        blended = SM._sandwich_blend(srgba, counts,
                                     np.asarray(cok, dtype=bool) & sok)
        if blended is None:
            return rgba
        srgba = blended
    out = rgba.copy()
    out[sok] = srgba[sok]
    return out


# How wide the crossfade between two overlapping birds runs, in degrees of
# NADIR-DISTANCE margin. The seam sits where two disks are equally
# foreshortened, and the old winner-take-all handoff drew it as a hard
# vertical line -- two different renderings meeting at a step ("work on
# the composites, i want everything to blend in"). Within this margin of
# the closest bird's nadir distance the losers keep a linearly fading
# share instead, which puts about five degrees of gradual mix on either
# side of an equatorial seam. Ten and not thirty: both birds are still
# well inside their credible view through the band (the limb fade does
# not even begin until 58), and a wide feather would smear a sharp bird
# with a foreshortened one far from the seam.
FEATHER_DEG = 10.0


def _counts_from_bt(bt_k):
    """SLIDER's 8-bit IR count for a brightness temperature in kelvin --
    the exact inverse of sector_map._ir_bt_from_counts' GVAR curve
    (continuous at 242 K: both halves meet on count 176). It exists so a
    FITTED Meteosat temperature can be handed to sector_map._sandwich_blend
    as counts and wear the SAME tint the SLIDER birds do: one color table,
    one pair of feather constants, nothing restated to drift."""
    b = np.asarray(bt_k, dtype=np.float32)
    return np.clip(np.where(b < 242.0, 418.0 - b, (330.0 - b) * 2.0),
                   0.0, 255.0)


def _imagery_mosaic(extent, ppd, max_tiles=12, birds=None, fits=None,
                    product=IMAGERY_PRODUCT, at=None):
    """Every available bird's FULL-COLOR imagery over `extent`, merged onto
    one plate-carree sheet, FEATHERED where disks overlap.

    `at` pins the mosaic to a moment (naive UTC): each SLIDER bird takes
    its own newest slot at or before it and each Meteosat its own floored
    scan, which is how a loop bucket holds one minute of sky rather than
    "whatever was newest while this frame happened to build". None keeps
    today's behavior -- every feed's latest.

    The imagery twin of _cloud_mosaic, and deliberately the same shape:
    returns (sheet, got, stamps, fits, cov) so satellite() can run either
    mosaic through one flow.

    TWO FEEDS, ONE PICTURE. The SLIDER birds are asked for `product`
    (GeoColor unless a caller says otherwise); the Meteosats have no
    GeoColor, so each is asked for its own full-color day/night view --
    MTG's GeoColour, MSG's Natural Color over its IR night fill -- through
    the same _eumetview_walk the sector map trusts to step back from a
    half-published slot.

    THE SANDWICH CROSSES THE SEAM. When `product` is the sandwich, each
    Meteosat's greyscale IR is fetched alongside its color view, fitted
    onto the brightness-temperature plane the SLIDER birds measured
    (_fit_luma_to_bt -- the cloud layer's own bridge), inverted back to
    counts and run through sector_map._sandwich_blend, so the Euro half
    wears the very tint the GOES half does ("the sandwich doesn't wanna
    work for the euro sat"). The fit is returned in the fits dict and
    inherited by tiles with no calibrated bird in the box, exactly as the
    cloud layer's is.

    THE MERGE IS A FEATHER, not a handoff. Every bird's pixel weight is
    its limb-tapered alpha times a linear ramp on how far its nadir
    distance sits behind the closest bird's (FEATHER_DEG); the sheet is
    the weight-normalized blend. Away from the seams one weight is 1 and
    the rest are 0, which is the old behavior to the pixel; through a
    seam the two renderings crossfade instead of meeting at a step.

    The SLIDER half walks back from a torn slot exactly as the count
    plane's guard does, judged off the pixels (_torn_picture): the tile
    cache made "a torn frame is a ten-minute blemish" false, because a
    torn slot baked into a cached tile outlives its own healing upstream.
    """
    import sector_map as SM
    ext = list(extent)
    W, H = _sheet_size(ext, ppd)
    sheet = np.zeros((H, W, 4), dtype="uint8")
    cov = np.zeros((H, W), dtype="float32")
    sandwich = (product == getattr(SM, "_SLIDER_SANDWICH", "fb_sandwich"))
    bt_plane = np.full((H, W), np.nan, dtype="float32") if sandwich else None
    ppd_x = W / float(ext[1] - ext[0])
    ppd_y = H / float(ext[3] - ext[2])
    got, stamps, made, placed = [], [], {}, []
    scans, fresh = {}, set()

    def _place(sat_id, rgba, ts, win, wpx, hpx, vals=None, scan=None):
        """`vals`: (brightness temperature C, measured) on the window's
        grid -- the numbers behind this bird's share of the picture, when
        its colors have one (see _sheet_values). `scan`: the scan this
        share really is when the stamp alone would overstate it (a tint
        that fell back a scan); the stamp's own minute otherwise."""
        scans[sat_id] = scan if scan is not None else _scan_dt(ts)
        nadir = _nadir_score(win, wpx, hpx, SM._SLIDER_GEO[sat_id]["lon"])
        ok = rgba[..., 3] > 0
        # The same limb fade the cloud layer wears, for the same reason:
        # the outer ring of a disk is smeared, foreshortened imagery, and
        # where two birds overlap the closer one carries the blend anyway.
        rgba = rgba.copy()
        rgba[..., 3] = (rgba[..., 3].astype("float32")
                        * _limb_taper(nadir)).astype("uint8")
        placed.append((rgba, nadir.astype("float32"), win, vals))
        _wrap_plane(cov, ext, np.ones(ok.shape, dtype="float32"), ok, win)
        got.append(sat_id)
        if ts:
            stamps.append(str(ts))

    want = list(birds) if birds is not None else None
    # ---- the SLIDER birds: GeoColor (or the caller's product) ----------
    for sat_id in _ir_birds():
        if want is not None and sat_id not in want:
            continue
        w = _bird_window(SM, sat_id, ext, ppd_x, ppd_y)
        if w is None:
            continue
        win, wpx, hpx = w
        # THE PER-BIRD RESOLVE. `product` is a card CODE now (or the
        # Sandwich sentinel, or plain GeoColor), and which SLIDER product
        # a code means can differ by bird -- Himawari's own band numbers,
        # a code with no equivalent anywhere falling back to GeoColor
        # (_slider_product_for, the flat map's own router). The Sandwich
        # sentinel is left untouched: it is not a card code to look up,
        # it is what _slider_warp itself special-cases into the blend.
        # getattr rather than a plain call: a test double standing in for
        # sector_map (gui/test_satrad_globe.py's _FakeSM) answers for the
        # SLIDER/EUMETView calls this function already made and has no
        # reason to also carry the flat map's own routing table, so it
        # keeps passing `product` straight through, exactly as every
        # caller here did before this router existed.
        resolve_pid = getattr(SM, "_slider_product_for", None)
        slider_pid = (product if sandwich or resolve_pid is None
                     else resolve_pid(sat_id, product)[0])
        ts_override = None
        if at is not None:
            try:
                ts_override = _slider_slot_at(SM, sat_id, slider_pid, at)
            except Exception as e:                             # noqa: BLE001
                log.warning("imagery: %s slot list unavailable (%s)",
                            sat_id, e)
                continue
            if ts_override is None:
                log.info("imagery: %s has nothing published at %s", sat_id,
                         at)
                continue
        out, slots = None, None
        for attempt in range(SLOT_WALKBACK):
            ts_try = ts_override
            if attempt:
                # WALK BACK from a torn slot, the count plane's own cure
                # (_published / _fetch_ir) on the picture path. The old
                # theory -- a torn frame is a ten-minute blemish the next
                # refresh replaces -- died with the tile cache: a torn
                # slot baked into a cached tile outlives its own healing
                # upstream, which is the white wedge that kept coming
                # back.
                if slots is None:
                    try:
                        slots = SM._slider_latest_ts(
                            sat_id, product=slider_pid,
                            sector="full_disk") or []
                    except Exception:                          # noqa: BLE001
                        slots = []
                    if ts_override is not None and ts_override in slots:
                        slots = [t for t in slots if t <= ts_override]
                if attempt >= len(slots):
                    break
                ts_try = slots[attempt]
            try:
                got2 = SM._slider_warp(sat_id, win, wpx, hpx,
                                       max_tiles=max_tiles,
                                       product=slider_pid,
                                       ts_override=ts_try,
                                       sector="full_disk")
            except Exception as e:                             # noqa: BLE001
                log.warning("imagery: %s unavailable (%s)", sat_id, e)
                break
            if got2 is None:
                continue
            if _torn_frame(SM, sat_id, slider_pid, got2[0], win, wpx, hpx,
                           max_tiles, ts_try):
                log.warning("imagery: %s slot %s came back mid-publish; "
                            "falling back a scan", sat_id,
                            ts_try or "latest")
                out = out or None
                continue
            out = got2
            break
        if out is None:
            log.warning("imagery: %s returned nothing usable", sat_id)
            continue
        rgba, ts = out
        if (sat_id in getattr(SM, "_STAR_DIRS", {})
                and wpx / max(win[1] - win[0], 1e-6) >= STAR_MIN_PPD
                and product in (IMAGERY_PRODUCT,
                                getattr(SM, "_SLIDER_SANDWICH",
                                        "fb_sandwich"))):
            rgba = _star_overlay(SM, sat_id, rgba, win, wpx, hpx,
                                 product, at, max_tiles)
        vals = None
        if bt_plane is None:
            vals = _bird_values(SM, sat_id, slider_pid, win, wpx, hpx,
                                max_tiles, ts_try, ts)
        if bt_plane is not None and sat_id in SM._SANDWICH_PARTS:
            # Keep what this bird MEASURED alongside what it drew: the
            # sandwich's own IR counts, refetched off the disk-cached
            # tiles the blend just used, so the Meteosats below have a
            # calibrated plane to be fitted against -- _cloud_mosaic's
            # arrangement, on the imagery path.
            try:
                got3 = SM._slider_warp_counts(
                    sat_id, win, wpx, hpx, max_tiles=max_tiles,
                    product=SM._SANDWICH_PARTS[sat_id][1],
                    ts_override=ts_try, sector="full_disk")
            except Exception as e:                             # noqa: BLE001
                got3 = None
                log.warning("imagery: %s counts unavailable for the fit "
                            "plane (%s)", sat_id, e)
            if got3 is not None:
                counts, cok, _cts = got3
                bt_c = SM._ir_bt_from_counts(counts) - 273.15
                cok = np.asarray(cok, dtype=bool)
                _wrap_plane(bt_plane, ext, bt_c, cok, win)
                # ...and it is the very number the tint was drawn from:
                # what the colorbar's marker reads back
                vals = (np.asarray(bt_c, dtype="float32"), cok)
        _place(sat_id, rgba, ts, win, wpx, hpx, vals=vals)

    # ---- the Meteosats: each bird's own full-color view ----------------
    for sat_id, cfg in SM._EUMETVIEW_LAYERS.items():
        if want is not None and sat_id not in want:
            continue
        # A code with an EUMETView equivalent for THIS bird routes to it
        # (_eumetview_cfg_for, the flat map's own per-code router); one
        # with none falls back to the bird's default day/night view, same
        # as it always has. Left alone under the Sandwich, which is not a
        # code to route -- _met_sandwich below reads this bird's default
        # view and tints it itself. getattr for the same reason as the
        # SLIDER loop's own resolve: a lighter test double for sector_map
        # need not carry this router to keep answering for what it always
        # answered for.
        router = getattr(SM, "_eumetview_cfg_for", None)
        if not sandwich and router is not None:
            routed, _unavail = router(sat_id, product)
            if routed is not None:
                cfg = routed
        w = _bird_window(SM, sat_id, ext, ppd_x, ppd_y)
        if w is None:
            continue
        win, wpx, hpx = w
        try:
            cw, ch = SM._eumetview_clamp(wpx, hpx)
            if at is None:
                walked = SM._eumetview_walk(cfg, win, cw, ch, sat_id)
            else:
                walked = _eumet_frame_at(SM, cfg, win, cw, ch, at)
        except Exception as e:                                 # noqa: BLE001
            log.warning("imagery: %s unavailable (%s)", sat_id, e)
            continue
        if walked is None:
            log.warning("imagery: %s returned no frame", sat_id)
            continue
        rgba, when, _label = walked
        if rgba.shape[0] != hpx or rgba.shape[1] != wpx:
            lo = np.linspace(win[0], win[1], rgba.shape[1])
            la = np.linspace(win[3], win[2], rgba.shape[0])
            rgba = SM.resample_rgba_to_extent(rgba, lo, la, win, wpx, hpx)
            if rgba is None:
                continue
        met_vals, ir_scan = {}, {}
        if sandwich:
            rgba = _met_sandwich(SM, sat_id, rgba, win, wpx, hpx,
                                 bt_plane, ext, fits, made, at,
                                 vals_out=met_vals, scan_out=ir_scan)
        # The share is as old as the older of its two halves: a tint read
        # off the scan before is a share that did not move.
        scan = _scan_dt(when)
        tint = _scan_dt(ir_scan.get(sat_id))
        if scan is not None and tint is not None and tint < scan:
            scan = tint
        if at is not None and scan is not None:
            newest = _met_newest(SM, sat_id, product)
            if newest is not None and scan >= newest:
                fresh.add(sat_id)
        _place(sat_id, rgba, when.strftime("%Y-%m-%d %H:%M UTC"),
               win, wpx, hpx, vals=met_vals.get(sat_id), scan=scan)

    # ---- the feathered merge -------------------------------------------
    # Two reductions over the placed windows: first the closest claimed
    # nadir distance per sheet pixel, then each bird's weighted pixels
    # accumulated against it. See the docstring; away from every seam this
    # reproduces the old winner-take-all to the pixel.
    if placed:
        best = np.full((H, W), 1e9, dtype="float32")
        for rgba, nadir, win, _v in placed:
            eff = np.where(rgba[..., 3] > 0, nadir, np.float32(1e9))
            _wrap_plane(best, ext, eff, None, win, op="min")
        rgb_sum = np.zeros((H, W, 3), dtype="float32")
        w_sum = np.zeros((H, W), dtype="float32")
        numbered = any(v is not None for _r, _n, _w, v in placed)
        if numbered:
            v_sum = np.zeros((H, W), dtype="float32")
            v_w = np.zeros((H, W), dtype="float32")
        for rgba, nadir, win, vals in placed:
            a = rgba[..., 3].astype("float32") / 255.0
            bw = _wrap_gather(best, ext, nadir.shape, win)
            u = np.clip((bw + FEATHER_DEG - nadir) / FEATHER_DEG,
                        0.0, 1.0) * a
            _wrap_plane(rgb_sum, ext,
                        rgba[..., :3].astype("float32") * u[..., None],
                        None, win, op="add")
            _wrap_plane(w_sum, ext, u, None, win, op="add")
            if numbered and vals is not None \
                    and vals[0].shape == u.shape:
                # the SAME weight the color got, so through a seam the
                # number crossfades exactly as the picture does
                uv = u * vals[1]
                _wrap_plane(v_sum, ext,
                            np.where(vals[1], vals[0], 0.0) * uv,
                            None, win, op="add")
                _wrap_plane(v_w, ext, uv, None, win, op="add")
        live = w_sum > 1e-4
        sheet[..., :3] = np.where(
            live[..., None],
            rgb_sum / np.maximum(w_sum, 1e-6)[..., None] + 0.5,
            0.0).astype("uint8")
        sheet[..., 3] = np.where(
            live, np.clip(w_sum, 0.0, 1.0) * 255.0 + 0.5, 0.0
        ).astype("uint8")
        if numbered:
            # A pixel reads a number only where MOST of its color came
            # from birds with numbers behind them: where a picture-only
            # bird (a Meteosat's own rendering of a band) carries the
            # blend, the colorbar says nothing rather than quote the
            # other bird's temperature for somebody else's pixel.
            measured = live & (v_w >= 0.5 * w_sum) & (v_w > 1e-4)
            _sheet_values_note(sheet, np.where(
                measured, v_sum / np.maximum(v_w, 1e-6),
                np.nan).astype("float32"))

    _sheet_scans_note(sheet, scans, fresh)
    return sheet, got, stamps, made, cov


def _met_sandwich(SM, sat_id, rgba, win, wpx, hpx, bt_plane, ext, fits,
                  made, at, vals_out=None, scan_out=None):
    """One Meteosat's color view, sandwiched -- or returned untouched when
    the tint cannot be honestly made.

    The chain: the bird's plain grey IR window (_fetch_met_ir), fitted
    onto the calibrated plane the SLIDER pass measured (or inheriting the
    world mosaic's fit where this box has no calibrated bird in it),
    inverted to GVAR counts, and handed to sector_map._sandwich_blend so
    the tint is THE tint. Any link missing -- no IR frame, no fit, sat.py
    unreachable -- and the plain view stands, which is what the sandwich
    already did for these birds and is always honest."""
    table = _met_ir_birds()
    if sat_id not in table:
        return rgba
    layer, step = table[sat_id]
    try:
        out = _fetch_met_ir(SM, sat_id, win, wpx, hpx, layer, step, at=at)
    except Exception as e:                                     # noqa: BLE001
        log.warning("imagery: %s greyscale IR unavailable (%s)", sat_id, e)
        return rgba
    if out is None:
        log.warning("imagery: %s greyscale IR returned no frame; the "
                    "sandwich stays plain there", sat_id)
        return rgba
    luma, ok, _ts = out
    if scan_out is not None:
        scan_out[sat_id] = _ts          # which scan the tint was read off
    fit = None
    if bt_plane is not None:
        ref = _wrap_gather(bt_plane, ext, luma.shape, win)
        both = ok & np.isfinite(ref)
        fit = _fit_luma_to_bt(ref, luma, both)
    if fit is not None:
        made[sat_id] = fit
        log.info("imagery: %s fitted at %.3f K/count, offset %.1f C for "
                 "the sandwich tint", sat_id, fit[0], fit[1])
    else:
        fit = (fits or {}).get(sat_id)
        if fit is None:
            log.warning("imagery: %s has no calibrated overlap to fit "
                        "against and no fit to inherit; the sandwich "
                        "stays plain there", sat_id)
            return rgba
    a, c = fit
    bt_k = a * luma.astype("float64") + c + 273.15
    counts = _counts_from_bt(bt_k)
    blended = SM._sandwich_blend(rgba, counts, ok)
    if blended is not None and vals_out is not None:
        # the fitted temperature the tint was drawn from, back through the
        # same GVAR curve the tint read it with -- what the marker says
        vals_out[sat_id] = (
            (np.asarray(SM._ir_bt_from_counts(counts)) - 273.15
             ).astype("float32"), np.asarray(ok, dtype=bool))
    return rgba if blended is None else blended


def _build_focus_tile(name, box, ppd, mosaic, fits, cov, ext, cache_dir,
                      src_of, imagery, max_tiles, birds=None):
    """One pyramid tile: built, checked against the world's coverage, and
    cached under its own place on the lattice. None when it could not be
    built or should not be trusted.

    Shared by the view-driven pyramid and the whole-globe prewarm so there
    is one definition of what a tile IS -- including the guard, which is
    the part that must not diverge: ground a tile never looked at reads as
    CLEAR SKY to the viewer, not as unknown, so a tile that lost a bird has
    to be dropped rather than drawn.
    """
    try:
        sheet, got, stamps, _f, tcov = mosaic(box, ppd, max_tiles)
    except Exception as e:                                     # noqa: BLE001
        log.warning("focus tile %s failed (%s)", name, e)
        return None
    if not got or tcov is None:
        return None
    want = _plane_cover(cov, ext, box)
    have = float((tcov > 0).mean())
    if have + FOCUS_COVER_SLACK < want:
        log.warning("focus tile %s covered %.0f%% against the world's %.0f%% "
                    "— a bird is missing from it, so it is dropped rather "
                    "than drawn as clear sky", name, have * 100, want * 100)
        return None
    # ...and BY NAME, not only by area: a bird the world answered with
    # whose disk reaches this box has to be in the tile, or the tile is
    # a picture of an outage and must not be cached as if it were the
    # sky (see _tile_stands). Coverage alone let a GOES-19-only tile
    # through wherever the missing Meteosat's ground was mostly under
    # GOES-19's own disk.
    missing = [b for b in _birds_needed(box, birds) if b not in got]
    if missing:
        log.warning("focus tile %s is missing %s, which the world has; "
                    "dropped rather than cached as the sky",
                    name, ", ".join(missing))
        return None
    sh = _sheet(sheet, box, max(stamps) if stamps else "", src_of(got),
                gray=not imagery, photo=imagery)
    if sh is None:
        return None
    # The tile's own name ends in the scan bucket it was built against, and
    # that is the one thing about it the viewer cannot work out for itself
    # -- see _tile_newest, which stamps the cached ones off the same
    # trailing field for the same reason.
    sh["bucket"] = name.rsplit("_", 1)[-1]
    # The record says WHAT IT WAS BUILT FROM and how much of its box that
    # covered, so the next world sheet can judge it (_tile_stands).
    _frame_cache_write(cache_dir, name, box, ppd,
                       {"valid": sh.get("valid", ""), "sheets": [sh],
                        "birds": list(got), "cover": round(have, 4)})
    return sh


def recode_cache(cache_dir, progress=None):
    """Re-encode every PHOTOGRAPHIC sheet in the frame cache as WebP.

    A migration, not a rota. The imagery tiles used to be written as
    optimized PNG and a warmed cache holds hundreds of them; left alone
    they would keep shipping at four to five times the bytes until each
    one's scan bucket happened to roll, which for the deep levels is
    never (a level-3 tile is rebuilt only when someone looks at that
    ground). One pass converts them in place -- decode, re-encode, write
    back -- and afterwards the whole cache is on the cheap container.

    Only `img`-tagged records are touched: the cloud veil's grey PNG and
    the radar's exact palette must not become lossy. Returns
    (converted, bytes_saved). Safe to re-run -- a sheet already on WebP is
    recognised by its magic and skipped."""
    import glob
    if not cache_dir or not os.path.isdir(cache_dir):
        return 0, 0
    names = sorted(glob.glob(os.path.join(cache_dir, "*.json")))
    hit = saved = 0
    for i, path in enumerate(names):
        base = os.path.basename(path)
        # tile_img..., world_img..., satf_img... -- the imagery tags only
        if "_img" not in base:
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            continue
        sheets = ((rec.get("frame") or {}).get("sheets") or [])
        touched = False
        for sh in sheets:
            b64 = sh.get("img") or ""
            if not b64 or b64[0] == "U":
                continue                     # already WebP (RIFF)
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(base64.b64decode(b64)))
                arr = np.asarray(im.convert("RGBA"))
                new = _png_b64(arr, photo=True)
            except Exception:                              # noqa: BLE001
                continue
            if not new or len(new) >= len(b64):
                continue                     # no win: leave it alone
            saved += (len(b64) - len(new)) * 3 // 4
            sh["img"] = new
            touched = True
        if not touched:
            continue
        try:
            tmp = path[:-len(".json")] + ".part"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rec, fh, separators=(",", ":"))
            os.replace(tmp, path)
            hit += 1
        except OSError:
            continue
        if progress is not None and hit % 10 == 0:
            progress(i + 1, len(names))
    log.info("frame cache: re-encoded %d records, %.1f MB smaller",
             hit, saved / 1e6)
    return hit, saved


def _world_lattice(ext, cache_dir, tag, level=WORLD_BASE_LEVEL, birds=None,
                   cov=None):
    """Every level-`level` tile of the whole world that is already built,
    newest scan first, as wire sheets. Never builds one. See _world_base
    for the same read with its census.

    Read-only on purpose. This runs inside the reader's own fetch, and the
    thing it must not do is turn "draw the globe" into "go and mosaic the
    planet" -- the warm's job is to have these ready, and where it has not
    got to yet the coarse world sheet is still underneath. So a cold cache
    costs nothing here and a warm one costs eighteen file reads.

    Clipped to `ext` so a caller working a sub-window of the planet still
    gets tiles that line up with its own sheet."""
    return _world_base(ext, cache_dir, tag, birds, cov, level)[0]


def _world_base(ext, cache_dir, tag, birds=None, cov=None,
                level=WORLD_BASE_LEVEL):
    """The world's base tiles, with the census the panel holds the
    sharpening on: (sheets, have, want).

    `want` is every lattice tile some bird the world answered with can
    see; `have` is how many of those are on disk AND still stand against
    that world (_tile_stands). "The full globe has loaded" means the two
    are equal -- Evan: "DO NOT SHARPEN IMAGES UNTIL THE FULL GLOBE HAS
    LOADED" -- and until they are, the builder says so in `sat.base` and
    the panel builds the base rather than the view."""
    out, have, want = [], 0, 0
    for tx, ty in _focus_tiles_for(list(WORLD_EXTENT), level):
        box = _focus_tile_box(level, tx, ty)
        box = [max(box[0], ext[0]), min(box[1], ext[1]),
               max(box[2], ext[2]), min(box[3], ext[3])]
        if box[1] - box[0] < 0.25 or box[3] - box[2] < 0.25:
            continue
        if min(abs(box[2]), abs(box[3])) > PREWARM_MAX_LAT:
            continue                          # the warm never builds it
        wanted = bool(_birds_needed(box, birds)) if birds else False
        if wanted:
            want += 1
        if not cache_dir:
            continue
        sh = _tile_newest(cache_dir, tag, level, tx, ty, box,
                          _focus_level_ppd(level), birds=birds, cov=cov,
                          ext=ext)
        if sh is not None:
            out.append(sh)
            if wanted:
                have += 1
    return out, have, want


def _focus_pyramid(focus, ext, cov, mosaic, native, cache_dir, bucket,
                   tag, max_tiles=SAT_FOCUS_TILES, max_level=None,
                   cached_only=False, birds=None):
    """The focus, as tiles off a fixed lattice rather than one bespoke
    sheet. Returns [sheet, ...] finest-last, or [] when the view does not
    earn any.

    Each tile is built once and CACHED under its own (level, x, y, scan
    bucket) name, so panning re-uses every tile it already has and only
    the newly exposed ones cost a fetch -- SLIDER's arrangement, and the
    reason its viewer feels instant where ours felt like it never
    finished. `mosaic(box, ppd)` builds one; `cov` is the world sheet's
    coverage, which each tile is still checked against so a tile that
    lost a bird is dropped rather than drawn as clear sky."""
    span = max(abs(focus[1] - focus[0]), abs(focus[3] - focus[2]))
    z = _focus_level(span, native)
    while z > 0 and _tiles_to_build(focus, z, cache_dir, tag,
                                    bucket) > FOCUS_TILE_BUDGET:
        # Too many tiles for one view: a level down is a quarter of them
        # and, at this span, detail the pane cannot show anyway.
        #
        # COUNTED AS TILES STILL TO BUILD, not as tiles touched, and the
        # difference is most of what "it never gets sharper" was. The
        # budget exists to bound a FETCH -- a handful of HTTPS round trips
        # per tile -- and a tile already sitting in the frame cache costs
        # none of that. Counting it anyway meant the warm could fill the
        # whole planet to level 3 and 4 (measured 2026-09-07: 237 tiles at
        # z3, 111 at z4 on disk) and the view would still step itself down
        # to level 2 and ship 34 px/deg, because eighteen level-3 tiles
        # were "over budget" when seventeen of them were free. The reader
        # paid for the detail and then was not shown it.
        z -= 1
    if max_level is not None:
        z = min(z, int(max_level))
        if z < 0:
            return []
    if _focus_level_ppd(z) <= SAT_PPD * 1.5:
        return []                  # the world sheet already reads this well

    def _collect(level, any_bucket=False):
        """(cached sheets, tiles still to build) for one pyramid level.

        `any_bucket` takes the newest tile at each place whatever scan it
        came from -- what the fallback stage reads, so ground the warm
        filled in twenty minutes ago is still sharp ground rather than
        nothing. The view's own fetch stays on the current bucket."""
        lppd = _focus_level_ppd(level)
        have, need = [], []
        for tx, ty in _focus_tiles_for(focus, level):
            box = _focus_tile_box(level, tx, ty)
            box = [max(box[0], ext[0]), min(box[1], ext[1]),
                   max(box[2], ext[2]), min(box[3], ext[3])]
            if box[1] - box[0] < 0.25 or box[3] - box[2] < 0.25:
                continue
            name = "tile_%s_%d_%d_%d_%s" % (tag, level, tx, ty, bucket)
            if any_bucket:
                sh = _tile_newest(cache_dir, tag, level, tx, ty, box, lppd,
                                  birds=birds, cov=cov, ext=ext)
                if sh is not None:
                    have.append(sh)
                    continue
                need.append((name, box))
                continue
            hit = _frame_cache_read(cache_dir, name, box, lppd)
            if hit is not None and not _tile_stands(hit, box, birds, cov,
                                                    ext):
                hit = None              # an outage tile: rebuilt, not read
            if hit is not None:
                sh = (hit.get("sheets") or [None])[0]
                if sh is not None:
                    sh["bucket"] = bucket     # the name's own trailing field
                    have.append(sh)
                    continue
            need.append((name, box))
        return have, need

    if cached_only:
        # THE FIRST STAGE SERVES WHATEVER IS ALREADY BUILT, and walks DOWN
        # the pyramid to find it -- SLIDER's translateTileNumber, which
        # shows a coarser level rather than nothing while the finer tiles
        # are still arriving. Zooming in is the case that matters: the
        # level you have just asked for is empty by definition, and the
        # wider view you came from is sitting in the cache one or two
        # levels down. Asking only about the target level (which is what
        # this did first) found nothing every time and shipped the 6
        # px/deg world sheet on its own.
        for level in range(z, -1, -1):
            if _focus_level_ppd(level) <= SAT_PPD * 1.5:
                break
            have, _need = _collect(level, any_bucket=True)
            if have:
                return have
        return []
    ppd = _focus_level_ppd(z)
    out, todo = _collect(z)

    def _one(job):
        name, box = job
        return _build_focus_tile(
            name, box, ppd, lambda b, p, t: mosaic(b, p, t), None, cov, ext,
            cache_dir,
            _imagery_source if tag.startswith("img") else _sat_source,
            tag.startswith("img"), max_tiles, birds=birds)

    # IN PARALLEL, because the cost is latency and not arithmetic: a tile
    # is a handful of HTTPS round trips to CIRA and then a warp that takes
    # a moment. Four at a time -- sector_map's own semaphore is what keeps
    # the total number of connections to a public service polite, so this
    # only decides how many tiles are in flight behind it.
    #
    # PLAIN THREADS, joined here, rather than a ThreadPoolExecutor: the
    # executor registers a global atexit hook that joins its workers during
    # interpreter shutdown, and in the GUI test process that lands in the
    # middle of Qt's own teardown and turns a WebEngine warning into an
    # abort. Nothing here outlives this call.
    if todo:
        import threading
        done = [None] * len(todo)

        def _run(i):
            done[i] = _one(todo[i])

        threads = [threading.Thread(target=_run, args=(i,), daemon=True)
                   for i in range(len(todo))]
        live = []
        for t in threads:
            t.start()
            live.append(t)
            if len(live) >= 4:
                live.pop(0).join()
        for t in threads:
            t.join()
        out.extend([sh for sh in done if sh is not None])
    return out


# The pixel budget of one LOOP frame's fine sheet, per axis. Half the live
# sheet's SAT_FOCUS_PX: a loop is read in motion and there are up to six of
# these riding the wire at once, so each costs a quarter of what one live
# sheet does -- and the hold frame at the end of every pass is the live
# pyramid at its full budget anyway.
FRAME_FOCUS_PX = 1400.0
# How many UNCACHED loop buckets one builder run will construct. A 96-frame
# ask on a cold cache is hours of mosaics; eight per pass keeps every fetch
# bounded at a couple of minutes while the loop deepens refresh over
# refresh -- the rota answer, not the hold-the-line one.
FRAME_BUILD_BUDGET = 12
# How many loop buckets build AT ONCE. A bucket is twenty seconds and
# nearly all of it is waiting on somebody else's server -- five birds
# fetched one after another, each a handful of small tiles -- and no two
# buckets share a byte, because a bucket is a different minute of sky. Run
# in a line, forty-seven of them are a quarter of an hour; three abreast
# they are five minutes, at the same width the view's own tile fetches
# already go out at. Plain joined threads, for _focus_pyramid's reason.
FRAME_WORKERS = 3

# WHO IS LISTENING FOR FRAMES. main() points this at stdout when the panel
# asked for a staged build, and each loop bucket is then announced the
# moment its cache file is written ("FRAME sat 202609180910") instead of
# the page hearing about all of them together when the whole pass ends --
# which, at a dozen buckets a pass, was four minutes of a counter that did
# not move. The panel reads the bucket off the cache and hands it to the
# page while the next one is still building. None: nobody is, say nothing.
_frame_announce = None


def _announce_frame(kind, bucket):
    fn = _frame_announce
    if fn is None:
        return
    try:
        fn(kind, bucket)
    except Exception:                                          # noqa: BLE001
        pass
# How many back frames ride IN the bundle. A frame is 5-8 MB of encoded
# sheets and the whole bundle crosses the wire as ONE runJavaScript call;
# eight keeps that call at the size the six-frame loop already proved out,
# and the panel streams the older cached frames onto the page in small
# chunks through FB_FRAMES_MORE instead (SatRadGlobePanel._push_more_frames).
FRAME_EMBED_MAX = 8
# How long the SATELLITE loop's bucket files live. Three hours covered a
# six-frame loop; a 96-frame 2n loop is 32 hours of sky, and its buckets
# are exactly the thing the long loop is built out of. Radar keeps the
# short horizon -- its sources cannot reach that far back anyway.
SAT_FRAME_KEEP_S = 48 * 3600


def _sandwich_colorbar():
    """The sandwich's temperature key: {img, ticks, title} for the wire,
    baked from sat.py's own color table and norm so the scale on the map
    edge IS the product's -- the same import _sandwich_blend leans on,
    for the same no-drift reason. Runs -110 C (top) down to the cold
    start, which is exactly the span the tint paints; warmer than that
    the map is GeoColor and a bar would be describing pixels it does not
    color. None when sat.py is unreachable, and the layer simply ships
    without a key."""
    try:
        import sat as _sat
        cmap, norm = _sat._goes_ir_wv_cmap("ch 14")[:2]
        top, bottom = -110.0, float(_sat.SANDWICH_COLD_START_C)
        bt = np.linspace(top, bottom, 256)
        col = (np.asarray(cmap(norm(bt)))[:, :3] * 255.0 + 0.5).astype("uint8")
        strip = np.dstack([np.repeat(col[:, None, :], 8, axis=1),
                           np.full((256, 8, 1), 255, dtype="uint8")])
        img = _png_b64(strip)
        if img is None:
            return None
        ticks = [[round((t - top) / (bottom - top), 4), str(int(t))]
                 for t in range(-100, int(bottom) + 1, 20)]
        return {"img": img, "ticks": ticks, "title": "°C"}
    except Exception as e:                                     # noqa: BLE001
        log.warning("imagery key unavailable (%s)", e)
        return None


def _flat_colorbar_key(pid, label):
    """{img, ticks, title} for the wire, for a raw band or a calibrated
    RGB pick -- the imagery twin of _sandwich_colorbar, baked off
    sector_map._flat_colorbar_spec instead of a hand-kept scale, so a
    channel the flat map already draws a key for (band_13's IR ramp,
    band_12's ozone ladder, the reflective bands' brightness bar) gets
    the identical one here rather than this page inventing its own.

    Only the "bar" readings translate: a scene-key legend (the RGB
    recipes' color chips) has no bar to bake a strip out of, and this
    page has no chip-legend widget to draw one in, so those quietly ship
    without a key -- exactly how GeoColor itself has always shipped
    without one. None on any failure, same as _sandwich_colorbar."""
    try:
        import sector_map as SM
        spec = SM._flat_colorbar_spec(pid, label)
        if spec is None or spec[0] != "bar":
            return None
        _kind, cmap, norm, ticks, ticklabels, title = spec
        lo, hi = float(norm.vmin), float(norm.vmax)
        vals = np.linspace(lo, hi, 256)
        col = (np.asarray(cmap(norm(vals)))[:, :3] * 255.0 + 0.5).astype("uint8")
        strip = np.dstack([np.repeat(col[:, None, :], 8, axis=1),
                           np.full((256, 8, 1), 255, dtype="uint8")])
        img = _png_b64(strip)
        if img is None:
            return None
        span = (hi - lo) or 1.0
        wire_ticks = [[round((float(t) - lo) / span, 4), str(tl)]
                      for t, tl in zip(ticks, ticklabels)]
        return {"img": img, "ticks": wire_ticks, "title": title}
    except Exception as e:                                     # noqa: BLE001
        log.warning("imagery key unavailable (%s)", e)
        return None


def _radar_colorbar():
    """The radar layer's dBZ ladder, colored through the SAME
    colorize_field every sheet on the wire goes through, so the bar
    cannot disagree with the pixels beside it."""
    try:
        import radar_mrms as RM
        bounds, _table, scale = RM._panel_palette(RM.DEFAULT_PRODUCT)
        lo, hi = float(bounds[0]), float(bounds[-1])
        # up to, not onto, the top bound: at it the table turns to its
        # over color, which the bar's point carries instead
        vals = np.linspace(hi - 0.01, lo, 256).astype("float32")
        v = vals if scale in (1.0, 0, None) else vals / float(scale)
        rgba = RM.colorize_field(v[:, None], RM.DEFAULT_PRODUCT)
        img = _png_b64(np.repeat(rgba, 8, axis=1))
        if img is None:
            return None
        t0 = int(math.ceil(lo / 10.0)) * 10
        ticks = [[round((hi - t) / (hi - lo), 4), str(int(t))]
                 for t in range(t0, int(hi) + 1, 10)]
        return {"img": img, "ticks": ticks, "title": "dBZ",
                "over": getattr(RM, "_DBZ_OVER", None)}
    except Exception as e:                                     # noqa: BLE001
        log.warning("radar key unavailable (%s)", e)
        return None


# How many times one bucket is built in all. A frame is rebuilt when a
# bird now painting the view lacked its own scan and that scan is out
# (frames built for one view carry the other birds' newest-at-the-time,
# and Meteosat-9 runs ~85 minutes behind the clock), and once when a
# provisional Meteosat raster's final one lands -- build, final, a view
# change or two. Past this a slot that stays torn stops costing a mosaic
# every pass. A scan that never happened is not retried at all: its slot
# list says so (_scan_published).
FRAME_REBUILD_TRIES = 4
# How many times one pass plans again after built buckets came back held
# (see _imagery_frames' rounds). Each round is a wait on the network, and
# a hole is rare -- one bucket in nine on a Sandwich loop at worst.
FRAME_PLAN_ROUNDS = 3


def _imagery_frames(extent, ppd, n_back, birds=None, max_tiles=12,
                    product=IMAGERY_PRODUCT, cache_dir=None, tag="img",
                    focus=None, focus_ppd=None, focus_tiles=SAT_FOCUS_TILES,
                    cov=None, fits=None, stride=1, painting=None, clock=None):
    """The imagery sheets BEHIND the live one, oldest first: one world
    mosaic per bucket on the loop's CLOCK (`clock` minutes, LOOP_STEP_MIN
    unless the caller's _loop_clock says 30), each bird pinned to its own
    newest slot at or before that bucket (see _imagery_mosaic's `at`).
    Cached per bucket -- a bucket in the past never changes, so a refresh
    only ever builds the one the clock just opened. A bucket that fails or
    has no published imagery is simply absent: a shorter loop beats an
    invented frame.

    ONE CLOCK, EVERY SHARE MOVING (see LOOP_STEP_MIN). `painting` is the
    birds whose share the reader is looking at (_loop_painting); a bucket
    PLAYS only when each of them painted its OWN scan into it, which every
    frame records beside its sheets (_frame_scan_record). One that did not
    is HELD: never shown, and the walk reaches one step further back
    instead, so the loop keeps its length and takes a longer step where a
    feed has a hole -- the flat map's own answer to CIRA's missing slots.
    A held bucket is not built at all while a painting bird's slot list or
    EUMETView's capabilities say its scan is not out (_scan_published); a
    frame that was built short is rebuilt, up to FRAME_REBUILD_TRIES builds
    in all, once the scan it lacked is out; a Meteosat raster that was its
    feed's newest when fetched plays, and is rebuilt once the feed has
    moved past it. `painting` None asks every bird in the frame.

    `focus` (+ `focus_ppd`) rides a FINE sheet on each frame over just that
    box, pinned to the same bucket -- the loop's answer to "it's able to
    play blocky imagery": a zoomed view used to swap its pyramid tiles for
    6 px/deg world frames the moment ▶ ran, so the closer you looked the
    worse the motion got. The fine sheet is cached per bucket like the
    world one, under its own name, and _frame_cache_read's extent/ppd
    guard is what retires it when the view moves. It is gated on `cov`
    exactly as the live focus sheets are: a frame that lost a bird over
    the box would play its ground as CLEAR SKY over the world sheet, so
    that frame stays world-only instead. A fine half is also only worn
    when its birds painted the same scans the world sheet did.

    `stride` spaces the buckets -- NEXLAB's frame interval, in steps of
    the clock: 2 is every second one, and a 96-frame 2n loop on the
    ten-minute clock is 32 hours of sky. Bucket names stay TRUE to the
    bucket, so an All loop, a 2n loop and a 30-minute loop share every
    frame they have in common.

    A LONG loop is not built in one sitting. At most FRAME_BUILD_BUDGET
    uncached buckets are built per call, NEWEST first (the frames closest
    to now are the ones a forecaster reads hardest), and the rest stay
    absent until the next refresh builds the next few -- the loop
    DEEPENS across the session's own rota instead of pinning one fetch
    for an hour. Cached buckets always ride, however many.

    Returns (frames, report), where the report is {want, have, built}: what
    the dial asked for, how many buckets are ready, and how many of them
    this pass paid for. The caller cannot count any of that off the frames
    it gets back -- only the newest FRAME_EMBED_MAX ride the bundle -- and
    the panel needs all three to know whether to chain another pass, sit
    still because the feed has no more to give, or start playing.
    """
    import sector_map as SM
    anchor = _loop_anchor()
    stride = max(1, int(stride or 1))
    clock = max(1, int(clock or LOOP_STEP_MIN))
    step = clock * stride
    # the newest tick of the clock strictly before the live anchor, then a
    # whole step back from the anchor as the ten-minute loop always was
    since = anchor.hour * 60 + anchor.minute
    first = anchor - timedelta(minutes=(since % clock or clock)
                               + clock * (stride - 1))
    want_fine = focus is not None and bool(focus_ppd)
    paint = None if painting is None else list(painting)
    fine_paint = (None if paint is None or not want_fine
                  else (_birds_needed(focus, paint) or paint))

    def _plays(rec, need):
        """Did every bird in `need` (every bird in the frame, for None)
        paint its own scan into the frame this record describes?"""
        if not isinstance(rec, dict):
            return False
        own = set(rec.get("own") or ())
        need = need if need is not None else list(rec.get("scans") or ())
        return all(b in own for b in need)

    published = {}

    def _ready(t, need):
        """No painting bird is KNOWN not to have its own scan out yet --
        an unanswered list is not a no; the frame's record will say."""
        for b in (need if need is not None else ()):
            if (b, t) not in published:
                try:
                    published[(b, t)] = _scan_published(SM, b, product, t)
                except Exception:                              # noqa: BLE001
                    published[(b, t)] = None
            if published[(b, t)] is False:
                return False
        return True

    def _moved_on(rec, need):
        """A painting Meteosat's raster was its feed's newest when fetched
        and the feed has since ingested past it: rebuild off the final."""
        scans = rec.get("scans") or {}
        for b in rec.get("fresh") or ():
            if need is not None and b not in need:
                continue
            newest = _met_newest(SM, b, product)
            scan = _scan_dt(scans.get(b))
            if newest is not None and scan is not None and newest > scan:
                return True
        return False

    def _tries(frame):
        try:
            return int(((frame or {}).get("scan") or {}).get("tries") or 0)
        except (TypeError, ValueError):
            return 0

    # THE PLAN FIRST, in one thread: which buckets play as they are, which
    # the budget is spent on -- NEWEST first, world sheets before fine
    # halves, because a loop with every frame soft plays and a loop with
    # four sharp frames and nothing behind them does not -- and which are
    # held. Deciding here rather than in the workers is what keeps the
    # budget a number instead of a race.
    frames, built, slots, olds = {}, 0, [], {}
    # how far back the walk may reach past held buckets: the newest few
    # wait on the slowest feed's publishing, and a Sandwich loses about
    # one bucket in nine to CIRA's missing band_13 slots
    reach = n_back + 8 + n_back // 4
    i = claimed = 0

    def _walk():
        """Plan onward from where the walk stopped until the dial's places
        are claimed or the reach runs out; the jobs it bought."""
        nonlocal i, built, claimed
        bought = []
        while i < reach and claimed < n_back:
            target = first - timedelta(minutes=step * i)
            i += 1
            bucket = target.strftime("%Y%m%d%H%M")
            frame = _frame_cache_read(
                cache_dir, "sat_%s_%s" % (tag, bucket), extent, ppd)
            rec = frame.get("scan") if frame is not None else None
            plays = _plays(rec, paint)
            # `claims`: does this bucket take one of the dial's places? One
            # that plays does, and so -- on the feeds' word that its scans
            # are out -- does one about to be built, never built or built
            # short. A build that comes back held gives its place back, and
            # the next round reaches past it.
            claims = plays
            if frame is None or rec is None:
                # never built -- or built before frames said which scans
                # they hold, so it cannot say whether it plays: built when
                # it can be
                redo = claims = _ready(target, paint)
            elif _tries(frame) >= FRAME_REBUILD_TRIES:
                redo = False
            elif not plays:
                redo = claims = _ready(target, paint)
            else:
                redo = _moved_on(rec, paint)
            if plays:
                frames[bucket] = {"world": frame, "fine": None}
            if redo and built < FRAME_BUILD_BUDGET:
                built += 1
                bought.append((target, bucket, True, want_fine))
                olds[bucket] = frame
            if claims:
                # ...including a bucket the budget ran out on: it keeps its
                # place in the loop and the next pass builds it, as it
                # always has
                claimed += 1
            if claims or redo:
                slots.append(target)
            # else HELD: a painting bird has no scan of its own here (not
            # out yet, or never made) -- the loop steps past it
        return bought

    def _fine_for(target, rec, jobs):
        """The cached fine half that matches this world frame, else -- when
        the budget allows -- a job to build one."""
        nonlocal built
        bucket = target.strftime("%Y%m%d%H%M")
        fine = _frame_cache_read(
            cache_dir, "satf_%s_%s" % (tag, bucket), focus, focus_ppd)
        if fine is not None and not _fine_matches(fine, rec["world"],
                                                  fine_paint):
            fine = None
        rec["fine"] = fine
        if fine is None and built < FRAME_BUILD_BUDGET:
            # an already-cached world may spend budget on its missing fine
            # half; past the budget the frame plays world-only
            built += 1
            jobs.append((target, bucket, False, True))

    def _job(target, bucket, need_world, need_fine):
        rec = frames.get(bucket) or {"world": None, "fine": None}
        if need_world:
            name = "sat_%s_%s" % (tag, bucket)
            try:
                sheet, got, stamps, _f, _cov = _imagery_mosaic(
                    extent, ppd, max_tiles=max_tiles, birds=birds,
                    product=product, at=target, fits=fits)
            except Exception as e:                             # noqa: BLE001
                log.warning("imagery frames: %s failed (%s)", name, e)
                return
            if not got:
                return
            sh = _sheet(sheet, extent, max(stamps) if stamps else "",
                        _imagery_source(got), photo=True)
            if sh is None:
                return
            scans, fresh = _sheet_scans(sheet, got, stamps)
            srec = _frame_scan_record(scans, fresh, target)
            old = olds.get(bucket)
            srec["tries"] = _tries(old) + 1
            world = {"valid": sh["valid"], "sheets": [sh], "scan": srec}
            if (old is not None and _plays(old.get("scan"), paint)
                    and not _plays(srec, paint)):
                # the rebuild came back short where the frame it was
                # replacing played: keep that one, and count the attempt
                world = dict(old, scan=dict(old["scan"],
                                            tries=srec["tries"]))
            _frame_cache_write(cache_dir, name, extent, ppd, world)
            if not _plays(world.get("scan"), paint):
                held = sorted(set(paint if paint is not None
                                  else scans) - set(world["scan"]["own"]))
                log.info("imagery frames: bucket %s held -- %s painted no "
                         "scan of its own into it", bucket,
                         ", ".join(held) or "a bird")
                frames.pop(bucket, None)
                return
            rec = {"world": world, "fine": None}
            frames[bucket] = rec
            # said BEFORE the fine half is attempted: the world sheet is a
            # playable frame by itself, and the fine half is another
            # network build the page has no reason to wait behind
            _announce_frame("sat", bucket)
        if need_fine and rec["world"] is not None:
            ffr = _focus_frame(focus, focus_ppd, target, birds,
                               focus_tiles, product, cov, extent, fits=fits,
                               need=fine_paint)
            if ffr is not None and _fine_matches(ffr, rec["world"],
                                                 fine_paint):
                _frame_cache_write(cache_dir, "satf_%s_%s" % (tag, bucket),
                                   focus, focus_ppd, ffr)
                rec["fine"] = ffr
                _announce_frame("sat", bucket)

    def _run(jobs):
        if not jobs:
            return
        import threading
        queue = list(jobs)                           # newest first
        lock = threading.Lock()

        def _worker():
            while True:
                with lock:
                    if not queue:
                        return
                    job = queue.pop(0)
                try:
                    _job(*job)
                except Exception as e:                         # noqa: BLE001
                    log.warning("imagery frames: bucket %s failed (%s)",
                                job[1], e)

        threads = [threading.Thread(target=_worker, daemon=True)
                   for _ in range(max(1, min(FRAME_WORKERS, len(jobs))))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    # IN ROUNDS. A bucket the feeds said was out can still come back HELD
    # (a torn slot walked back a scan), and its place in the dial goes
    # back: while the budget lasts the walk carries on past it and builds
    # the next one, so the loop keeps its length on the pass that found
    # the hole rather than the one after.
    for _round in range(FRAME_PLAN_ROUNDS):
        start = len(slots)
        jobs = _walk()
        if want_fine:
            rebuilding = {b for _t, b, w, _f in jobs if w}
            for target in slots[start:]:
                bucket = target.strftime("%Y%m%d%H%M")
                if bucket in frames and bucket not in rebuilding:
                    _fine_for(target, frames[bucket], jobs)
        _run(jobs)
        playing = sum(1 for t in slots if t.strftime("%Y%m%d%H%M") in frames)
        if (playing >= n_back or i >= reach or not jobs
                or built >= FRAME_BUILD_BUDGET):
            break
        claimed = playing           # the held ones gave their places back

    # ...and a retry that came good may have made one too many: the newest
    # n_back that play are the loop
    slots.sort(reverse=True)
    keep = {t.strftime("%Y%m%d%H%M") for t in
            [t for t in slots if t.strftime("%Y%m%d%H%M") in frames]
            [:n_back]}
    for bucket, rec in list(frames.items()):
        world, fine = rec.get("world"), rec.get("fine")
        if world is None or bucket not in keep:
            del frames[bucket]
            continue
        # A FRAME IS ITS BUCKET, not its valid stamp. The stamp is whatever
        # the birds published and on a quiet feed two frames wear the same
        # one -- two live world sheets already do -- and the viewer merges,
        # dedupes and re-sorts frames across refreshes and streamed chunks
        # by that identity: keyed on the stamp, one of a matching pair
        # silently vanished from the loop. Stamped from the plan rather
        # than read back off the record, because a bucket cached before
        # any of this exists has nothing in it to read. The scan record
        # stays in the cache: it is the builder's to judge, not the page's.
        frame = {k: v for k, v in world.items() if k != "scan"}
        frame["bucket"] = bucket
        if fine is not None:
            # ...and WHICH BOX the fine half was built over. A frame
            # carrying only the world sheet matches no view in particular
            # and says nothing; one that rode a fine sheet is sharp for
            # exactly this box and soft anywhere else, which is what lets
            # the page tell a loop that is sharp for the view in front of
            # the reader from one built for where they used to be looking.
            frame = {"valid": max(world.get("valid", ""),
                                  fine.get("valid", "")),
                     "bucket": bucket,
                     "focus": [round(float(v), 3) for v in focus],
                     "sheets": list(world["sheets"]) + fine["sheets"]}
        frames[bucket] = frame
    out = [frames[t.strftime("%Y%m%d%H%M")] for t in reversed(slots)
           if t.strftime("%Y%m%d%H%M") in frames]
    if len(out) < n_back:
        log.info("imagery frames: %d of %d buckets ready on the %d-minute "
                 "clock; the rest build across the coming refreshes",
                 len(out), n_back, clock)
    _frame_cache_prune(cache_dir)
    # `sharp`: how many of them carry a fine half for the box asked for --
    # None when no box was, so "nothing to sharpen" and "nothing sharpened
    # yet" cannot be mistaken for each other. The loop fills with world
    # sheets first, so `have` reaching `want` is no longer the end of the
    # work, and the panel chains sharpening passes off this number.
    sharp = (sum(1 for f in out if f.get("focus")) if want_fine else None)
    return out, {"want": n_back, "have": len(out), "built": built,
                 "sharp": sharp}


def _fine_matches(fine, world, need):
    """Does a fine half show the same minute of sky as its world sheet --
    the birds painting the box on the very scans the world frame holds?
    A half from before frames kept scan records cannot say, and is built
    again rather than guessed at."""
    fs = (fine or {}).get("scan")
    ws = (world or {}).get("scan")
    if not isinstance(fs, dict) or not isinstance(ws, dict):
        return False
    need = need if need is not None else list(fs.get("scans") or ())
    own = set(fs.get("own") or ())
    fsc, wsc = fs.get("scans") or {}, ws.get("scans") or {}
    return all(b in own and fsc.get(b) == wsc.get(b) for b in need)


def frame_focus_ppd(box, ppd=SAT_PPD):
    """The resolution a loop frame's FINE half is built at over `box`, or
    None when the view is wide enough that the world frame already is the
    picture and no fine half is built at all.

    ONE answer, asked from two places. The builder asks it to decide what
    to build; the panel asks it to decide what to tell the page to expect.
    When only the builder knew, a wide view was promised sharpened frames
    that nothing was ever going to make, and the page counted "Sharpening
    the loop for this view... 1/48" at a finished loop for as long as the
    tab stayed open.

    The bar is twice the world sheet, where it used to be half as much
    again: a fine half is a second network build per bucket, and under 2x
    the reader cannot tell the two apart in a picture that is moving."""
    if not box:
        return None
    try:
        span = max(float(box[1]) - float(box[0]),
                   float(box[3]) - float(box[2]), 1e-6)
    except (TypeError, ValueError, IndexError):
        return None
    fppd = min(IMAGERY_NATIVE_PPD, FRAME_FOCUS_PX / span)
    return fppd if fppd >= 2.0 * float(ppd) else None


def _focus_frame(focus, focus_ppd, target, birds, max_tiles, product,
                 cov, ext, fits=None, need=None):
    """One loop bucket's fine sheet over the focus box, or None -- split
    out so the cache read above stays the fast path. `need`: the birds
    painting the box, each of which must have painted its own scan (see
    _imagery_frames); None asks every bird in the sheet."""
    try:
        fsheet, fgot, fstamps, _f, fcov = _imagery_mosaic(
            focus, focus_ppd, max_tiles=max_tiles, birds=birds,
            product=product, at=target, fits=fits)
    except Exception as e:                                     # noqa: BLE001
        log.warning("imagery frames: focus %s failed (%s)",
                    target.strftime("%H%M"), e)
        return None
    if not fgot or fcov is None:
        return None
    if cov is not None:
        want = _plane_cover(cov, ext, focus)
        have = float((fcov > 0).mean())
        if have + FOCUS_COVER_SLACK < want:
            log.warning("imagery frames: bucket %s covered %.0f%% of the "
                        "box against the world's %.0f%% -- a bird is "
                        "missing, so that frame plays coarse",
                        target.strftime("%H%M"), have * 100, want * 100)
            return None
    fsh = _sheet(fsheet, focus, max(fstamps) if fstamps else "",
                 _imagery_source(fgot), photo=True)
    if fsh is None:
        return None
    scans, fresh = _sheet_scans(fsheet, fgot, fstamps)
    srec = _frame_scan_record(scans, fresh, target)
    held = [b for b in (need if need is not None else scans)
            if b not in srec["own"]]
    if held:
        log.info("imagery frames: bucket %s's fine half held -- %s painted "
                 "no scan of its own over the box", target.strftime("%H%M"),
                 ", ".join(held))
        return None
    return {"valid": fsh["valid"], "sheets": [fsh], "scan": srec}


def _sat_source(got):
    """Which birds, and WHOSE feed each came off. Two services now, and the
    difference is not cosmetic: the SLIDER half is calibrated counts and the
    EUMETView half is a rendering fitted onto them (_fit_luma_to_bt), which
    is worth saying on a map that is read as a temperature."""
    cira = [b for b in got if b in _ir_birds()]
    eumet = [b for b in got if b in _met_ir_birds()]
    bits = []
    if cira:
        bits.append("CIRA SLIDER · " + ", ".join(cira))
    if eumet:
        bits.append("EUMETView · " + ", ".join(eumet) + " (fitted)")
    return "  ·  ".join(bits)


def _imagery_source(got):
    """The imagery mosaic's source line: the same two services, without the
    "(fitted)" caveat -- nothing is fitted here, each half is its own
    finished rendering and the seam says so honestly."""
    import sector_map as SM
    cira = [b for b in got if b in _ir_birds()]
    eumet = [b for b in got if b in SM._EUMETVIEW_LAYERS]
    bits = []
    if cira:
        bits.append("CIRA SLIDER · " + ", ".join(cira))
    if eumet:
        bits.append("EUMETView · " + ", ".join(eumet))
    return "  ·  ".join(bits)


def _focus_ppd(box, world_ppd=SAT_PPD, native=SAT_NATIVE_PPD):
    """How fine to build the sheet over `box`: enough to fill the pane at the
    zoom that would refetch it anyway, capped at what the source resolves.
    See SAT_FOCUS_PX.

    `native` is that cap and it belongs to the FEED, not to this rule --
    SLIDER's full-disk pyramid for the cloud, RainViewer's tile ceiling for
    the echoes, and the radar path narrows it again to whatever zoom the
    budget actually bought (see _rainviewer_sheet)."""
    span = max(abs(box[1] - box[0]), abs(box[3] - box[2]), 1e-6)
    return min(native, max(world_ppd, SAT_FOCUS_PX / span))


# How far from the equator a prewarm bothers going. The geostationary ring
# sees to about 81 degrees and the limb taper has given up well before
# that, so a tile centred past this is a tile that would come back empty
# and be rebuilt empty on the next pass.
PREWARM_MAX_LAT = 72.0
# How stale a tile may be before the warm rebuilds it. The warm's job is
# to make the whole globe SHARP, not to hold it all at the current scan --
# nothing can, and nobody browsing the South Atlantic needs it to be (the
# sheet carries its own valid stamp either way). So ground that already
# has a reasonably recent tile is left alone and the warm spends its time
# going DEEPER, or filling in ground that has none at all.
PREWARM_FRESH_S = 30 * 60
# ...except ground only the METEOSATS see (about 3W-69E: Europe, Africa,
# the western Indian Ocean), which holds its tiles four times longer. The
# SLIDER half of a sweep is warp work over a disk-cached tile pyramid; the
# EUMETView half is a rendered WMS that takes seconds per picture and is
# someone else's public service, so a standing rota re-drawing it every
# half hour would be most of the sweep and most of the bandwidth for the
# ground least likely to be under the reader's eye. Sharp everywhere is
# the promise ("i dont want it to sharpen based on what the user is
# looking at"); the CURRENT minute everywhere is not -- the view fetch
# still refreshes whatever ground is actually being read.
PREWARM_MET_FRESH_S = 2 * 3600


def _tile_is_fresh(cache_dir, tag, z, tx, ty, within=PREWARM_FRESH_S,
                   box=None, birds=None, cov=None, ext=None):
    """Does this place on the lattice already hold a tile younger than
    `within`? Read off the BUCKET in the filename rather than the file's
    mtime: the bucket is the minute of sky the tile shows, which is the
    thing the warm is deciding about.

    ...and one that STANDS against the world (`box`, `birds`, `cov`,
    `ext` given): a young tile built through a bird's outage is not fresh
    once the bird is back, however young it is -- see _tile_stands. That
    is what turns the warm into the thing that repairs the base."""
    if not cache_dir:
        return False
    import glob
    try:
        names = glob.glob(os.path.join(
            cache_dir, "tile_%s_%d_%d_%d_*.json" % (tag, z, tx, ty)))
    except OSError:
        return False
    if not names:
        return False
    newest = max(os.path.basename(n)[:-len(".json")].rsplit("_", 1)[-1]
                 for n in names)
    try:
        when = datetime.strptime(newest, "%Y%m%d%H%M")
    except ValueError:
        return False
    if (_loop_anchor() - when).total_seconds() >= within:
        return False
    if box is not None and birds:
        rec = _frame_cache_read(cache_dir,
                                "tile_%s_%d_%d_%d_%s" % (tag, z, tx, ty,
                                                         newest),
                                box, _focus_level_ppd(z))
        if rec is not None and not _tile_stands(rec, box, birds, cov, ext):
            log.info("prewarm: tile z%d %d/%d is missing a bird the world "
                     "has; rebuilding it", z, tx, ty)
            return False
    return True


# How long ONE warm tile may wait on EUMETView. The builder's process-wide
# budget (--eumetview-budget, 30 s) is a reader's clock: a pane is waiting
# on that pass. The warm is nobody's wait, and under a single 30 s clock
# for a sweep of hundreds of tiles every Meteosat read after the first
# few timed out -- so every Meteosat-ground tile the sweep built after
# that came out with the bird missing, and stayed cached that way for two
# hours (PREWARM_MET_FRESH_S). Each tile gets its own clock instead: two
# birds, two pictures each under the Sandwich, at ~9 s a picture.
PREWARM_EUMET_TILE_S = 90.0

# WHAT A LAUNCH WILL OPEN ON. The splash holds for the world base (level 1,
# eighteen tiles), and the warm judged it by the rota's clock -- thirty
# minutes -- so every relaunch more than half an hour after the last warm
# rebuilt most of the base under the splash: 119 s of a 231 s launch on
# 2026-09-28, between relaunches ten and twenty minutes apart. What the
# splash is FOR is a globe that is whole ("DO NOT SHARPEN IMAGES UNTIL THE
# FULL GLOBE HAS LOADED"), and a complete base an hour old is whole; the
# current scan is the warm's job, and it carries on doing it behind the open
# window. So a launch opens on a base whose every tile STANDS (_tile_stands:
# every bird the world has) and is younger than this -- twice it over the
# Meteosat-only ground, whose rota clock is already four times longer. A
# first launch of the day, a missing tile or a tile short of a bird still
# waits under the splash as before.
PREWARM_BOOT_FRESH_S = 2 * 3600


def _base_will_do(cache_dir, tag, cells, within_of, got, cov, ext):
    """(True, oldest age in s) when every level-1 cell in `cells` -- (tx, ty,
    box) -- holds a standing tile younger than within_of(box); else (False,
    None)."""
    import glob
    oldest = 0.0
    for tx, ty, box in cells:
        if not _tile_is_fresh(cache_dir, tag, WORLD_BASE_LEVEL, tx, ty,
                              within=within_of(box), box=box, birds=got,
                              cov=cov, ext=ext):
            return False, None
        names = glob.glob(os.path.join(
            cache_dir, "tile_%s_%d_%d_%d_*.json" % (tag, WORLD_BASE_LEVEL,
                                                    tx, ty)))
        newest = max(os.path.basename(n)[:-len(".json")].rsplit("_", 1)[-1]
                     for n in names)
        age = (_loop_anchor()
               - datetime.strptime(newest, "%Y%m%d%H%M")).total_seconds()
        oldest = max(oldest, age)
    return True, oldest


def prewarm(extent=None, mode=SAT_MODE_IMAGERY, ppd=SAT_PPD, levels=2,
            cache_dir=None, product=SAT_DEFAULT_PRODUCT, birds=None,
            max_tiles=SAT_FOCUS_TILES, stop=None, progress=None,
            first=None, level_done=None, eumet_tile_s=None,
            boot_fresh=None, base_ok=None):
    """Build the pyramid over the WHOLE GLOBE, into the cache.

    The focus pyramid only ever built the ground someone was looking at,
    so the first look anywhere new was the coarse world sheet and a wait
    (Evan, on a blocky North Pacific: "please do that for the entire
    globe"). This walks the lattice instead and fills it in, coarsest
    level first, so wherever the reader goes next the tiles are already
    there and the chooser's coarse stage has something sharp to show
    immediately.

    Coarsest FIRST on purpose: level 0 is six tiles and lifts the whole
    planet off the 6 px/deg world sheet in a couple of minutes, and every
    level after that is a refinement on top of a globe that already reads.
    A run that is cut short (see `stop`) has therefore always improved the
    map uniformly rather than sharpening one corner of it.

    `stop()` is polled between tiles and ends the walk when it returns
    true -- the launcher yields to a real, reader-driven fetch this way.
    Returns how many tiles were built.

    `first` is a (lon, lat) to fill OUTWARD FROM -- "can you focus on
    loading just the satellite that comes up at first?" The session opens
    looking at one bird's ground (the Satellite card's current bird), so
    within each level the tiles nearest that point build first and the far
    side of the planet builds last. A warm cut short has then sharpened
    the ground the reader is actually facing, not Greenwich-first in
    lattice order.
    """
    imagery = (mode == SAT_MODE_IMAGERY)
    tag = "img" if imagery else "cloud"
    if imagery:
        product, _token, _label, tag = _imagery_resolve(product)
    src_of = _imagery_source if imagery else _sat_source

    def _mosaic(box, box_ppd, tiles, fits=None):
        if imagery:
            return _imagery_mosaic(box, box_ppd, max_tiles=tiles,
                                   birds=birds, fits=fits, product=product)
        return _cloud_mosaic(box, box_ppd, max_tiles=tiles, birds=birds,
                             fits=fits)

    ext = list(extent or WORLD_EXTENT)
    import sector_map as SM

    def _slider_sees(box):
        """Does any calibrated bird's disk reach this tile? Decides which
        freshness clock it lives on -- see PREWARM_MET_FRESH_S. Probed at
        4 px/deg: _bird_window refuses windows under 8 px, and a deep
        tile at 1 px/deg sits exactly on that rail."""
        for sid in _ir_birds():
            if _bird_window(SM, sid, box, 4.0, 4.0) is not None:
                return True
        return False

    # A LAUNCH may open on the base already on disk (PREWARM_BOOT_FRESH_S),
    # judged against the newest world on disk too -- which birds it had and
    # where each one reaches -- so the answer costs no network at all: the
    # live world pass below was 25 s of a launch on its own. Nothing cached
    # (a first launch) is simply no answer, and the walk below is the wait.
    if boot_fresh and level_done is not None:
        _w, c_got, _st, _f, c_cov = _world_pass(
            ext, ppd, _mosaic, src_of, imagery, cache_dir, 12,
            any_bucket=True, tag=tag)
        if c_got and c_cov is not None:
            d = FOCUS_L0_DEG / (2 ** WORLD_BASE_LEVEL)
            base = []
            for ty in range(int(math.ceil(180.0 / d))):
                for tx in range(int(round(360.0 / d))):
                    b = _focus_tile_box(WORLD_BASE_LEVEL, tx, ty)
                    if min(abs(b[2]), abs(b[3])) > PREWARM_MAX_LAT:
                        continue
                    b = [max(b[0], ext[0]), min(b[1], ext[1]),
                         max(b[2], ext[2]), min(b[3], ext[3])]
                    # ground no bird gives the merge any weight has no
                    # tile to wait for -- the warm builds nothing there
                    if (b[1] - b[0] >= 0.25 and b[3] - b[2] >= 0.25
                            and _birds_needed(b, c_got)):
                        base.append((tx, ty, b))
            ok, oldest = _base_will_do(
                cache_dir, tag, base,
                lambda b: (boot_fresh if _slider_sees(b) else 2 * boot_fresh),
                c_got, c_cov, ext)
            if ok:
                log.info("prewarm: the base on disk will do to open on "
                         "(oldest tile %.0f min); refreshing it behind the "
                         "window", oldest / 60.0)
                if base_ok:
                    base_ok(oldest)
                level_done(WORLD_BASE_LEVEL, 0)

    world, got, _stamps, fits, cov = _world_pass(
        ext, ppd, _mosaic, src_of, imagery, cache_dir, 12, tag=tag)
    if not got or cov is None:
        log.warning("prewarm: no world pass to measure coverage against")
        return 0

    bucket = _loop_anchor().strftime("%Y%m%d%H%M")
    built = 0
    # The per-tile EUMETView clock (see PREWARM_EUMET_TILE_S); None when
    # the caller set no budget at all, which is the products' own patience.
    reclock = getattr(SM, "eumetview_budget_process", None) \
        if eumet_tile_s else None
    for z in range(0, int(levels) + 1):
        if _focus_level_ppd(z) <= SAT_PPD * 1.5:
            continue               # no sharper than the world sheet already
        d = FOCUS_L0_DEG / (2 ** z)
        n = 0
        cells = [(tx, ty)
                 for ty in range(int(math.ceil(180.0 / d)))
                 for tx in range(int(round(360.0 / d)))]
        if first is not None:
            flon, flat = float(first[0]), float(first[1])

            def _near(cell):
                b = _focus_tile_box(z, cell[0], cell[1])
                clon = (b[0] + b[1]) / 2.0
                clat = (b[2] + b[3]) / 2.0
                dlon = abs(((clon - flon + 180.0) % 360.0) - 180.0)
                return math.hypot(dlon, clat - flat)

            cells.sort(key=_near)
        for seen, (tx, ty) in enumerate(cells):
            if stop is not None and stop():
                log.info("prewarm: stopped after %d tiles", built)
                return built
            if progress:
                # Per TILE, not per level. The splash waits on this walk now
                # (frostbyte_gui.prewarm_imagery), and a bar that moves once
                # every eighteen tiles is a bar that looks hung.
                progress(z, seen, len(cells), built)
            box = _focus_tile_box(z, tx, ty)
            if min(abs(box[2]), abs(box[3])) > PREWARM_MAX_LAT:
                continue           # no bird sees it
            box = [max(box[0], ext[0]), min(box[1], ext[1]),
                   max(box[2], ext[2]), min(box[3], ext[3])]
            if box[1] - box[0] < 0.25 or box[3] - box[2] < 0.25:
                continue
            if z >= 4 and (product not in (IMAGERY_PRODUCT, "fb_sandwich")
                           or not _star_ground(box)):
                continue       # only NOAA STAR's ground resolves this deep
            name = "tile_%s_%d_%d_%d_%s" % (tag, z, tx, ty, bucket)
            within = (PREWARM_FRESH_S if _slider_sees(box)
                      else PREWARM_MET_FRESH_S)
            if _tile_is_fresh(cache_dir, tag, z, tx, ty, within=within,
                              box=box, birds=got, cov=cov, ext=ext):
                continue
            if reclock is not None:
                try:
                    reclock(float(eumet_tile_s))
                except Exception:                              # noqa: BLE001
                    reclock = None
            sh = _build_focus_tile(
                name, box, _focus_level_ppd(z),
                lambda b, p, t: _mosaic(b, p, t, fits=fits),
                fits, cov, ext, cache_dir, src_of, imagery, max_tiles,
                birds=got)
            if sh is not None:
                built += 1
                n += 1
        log.info("prewarm: level %d (%.0f px/deg) — %d new tiles",
                 z, _focus_level_ppd(z), n)
        if progress:
            progress(z, len(cells), len(cells), built)
        if level_done:
            # Level WORLD_BASE_LEVEL finishing is the moment the globe has a
            # sharp base EVERYWHERE, which is the thing worth holding a
            # splash screen for. Every level after it only deepens ground
            # the reader may never look at, and is left to run behind the
            # open window.
            level_done(z, built)
    return built


def _world_newest(cache_dir, tag, ext, ppd):
    """The newest cached world record whatever bucket it came from.

    The fallback stage's world sheet. Its whole job is to be INSTANT --
    it is what goes up while the real pass is still fetching -- and
    rebuilding the five-bird world mosaic because the scan bucket happened
    to roll a minute ago costs half a minute and answers a question nobody
    asked. The sheet carries its own valid stamp, so an older one is
    honest rather than wrong."""
    if not cache_dir:
        return None
    import glob
    try:
        names = sorted(glob.glob(
            os.path.join(cache_dir, "world_%s_*.json" % tag)))
    except OSError:
        return None
    for path in reversed(names):
        stem = os.path.basename(path)[:-len(".json")]
        rec = _frame_cache_read(cache_dir, stem, ext, ppd)
        if rec is not None and rec.get("cov"):
            sh = (rec.get("sheets") or [None])[0]
            if sh is not None:
                # The one place an OLDER bucket can reach the wire as the
                # live world sheet, so it is also the one place the stamp
                # cannot be taken from the current anchor: it comes off the
                # file name, which is the only record of which scan this is.
                sh["bucket"] = stem.rsplit("_", 1)[-1]
            return rec
    return None


def _world_pass(ext, ppd, mosaic, src_of, imagery, cache_dir, max_tiles,
                any_bucket=False, tag=None):
    """The coarse world sheet, CACHED PER SCAN BUCKET, as
    (sheet, birds, stamps, fits, coverage).

    Measured on the live feeds: the world mosaic is 26 s of the 46 s an
    imagery pass costs -- five birds' tiles for a planet that has not
    changed since the last fetch -- while the focus tiles, the only part a
    moved view invalidates, are the rest. Rebuilding both on every pan
    paid the expensive half again for nothing and the fetch routinely
    could not finish before the view moved and restarted it. The reader's
    symptom was that radar (whose mosaics ship whole at their own
    resolution regardless) sharpened and the satellite never did.

    Keyed on the ten-minute scan bucket, the cadence the birds publish at,
    so it is rebuilt when there is new imagery to rebuild it from and
    reused when there is not. The record carries the COVERAGE plane too,
    because the focus tiles are checked against it (see _focus_pyramid)
    and a cached world without it would silently stop guarding them.
    """
    if tag is None:
        tag = "img" if imagery else "cloud"
    bucket = _loop_anchor().strftime("%Y%m%d%H%M")
    name = "world_%s_%s" % (tag, bucket)
    hit = _frame_cache_read(cache_dir, name, ext, ppd)
    if hit is None and any_bucket:
        hit = _world_newest(cache_dir, tag, ext, ppd)
    if hit is not None and hit.get("cov"):
        world = (hit.get("sheets") or [None])[0]
        cov = _cov_unpack(hit["cov"])
        got = list(hit.get("birds") or [])
        if world is not None and cov is not None and got:
            # The fits ride the record like the coverage does: a focus
            # tile with no calibrated bird in its box inherits the world
            # mosaic's fit, and a cached world that answered {} was
            # quietly starving every such tile until the next full build.
            fits = {str(k): tuple(float(x) for x in v)
                    for k, v in (hit.get("fits") or {}).items()
                    if isinstance(v, (list, tuple)) and len(v) == 2}
            # A record read under this bucket's own name IS this bucket;
            # one the fallback stage dug out of an older file has already
            # been stamped with the bucket it really is (_world_newest), and
            # setdefault is what keeps that truth rather than overwriting it
            # with the clock.
            world.setdefault("bucket", bucket)
            return world, got, list(hit.get("stamps") or []), fits, cov
    if any_bucket:
        # The fallback stage never builds. If there is nothing cached at
        # all this is a genuinely cold start, and the real pass behind it
        # is the answer.
        return None, [], [], {}, None
    sheet, got, stamps, fits, cov = mosaic(ext, ppd, max_tiles)
    if not got:
        return None, [], [], {}, None
    # The cloud sheet is grey by construction and ships as grey+alpha; the
    # imagery is a photograph and ships full RGBA -- quantizing would band
    # it, and grey would throw the color away.
    world = _sheet(sheet, ext, max(stamps) if stamps else "",
                   src_of(got), gray=not imagery, photo=imagery)
    if world is not None:
        _frame_cache_write(cache_dir, name, ext, ppd,
                           {"valid": world.get("valid", ""),
                            "sheets": [world], "birds": got,
                            "stamps": stamps, "cov": _cov_pack(cov),
                            "fits": {k: list(v)
                                     for k, v in (fits or {}).items()}})
        world["bucket"] = bucket        # AFTER the write: the record is
                                        # keyed by bucket already, and the
                                        # stamp is for the wire
    return world, got, stamps, fits, cov


def satellite(extent=None, product=SAT_DEFAULT_PRODUCT, ppd=SAT_PPD,
              birds=None, max_tiles=12, focus=None, focus_ppd=None,
              focus_tiles=SAT_FOCUS_TILES, mode=SAT_MODE_CLOUD,
              frames=1, frame_cache=None, focus_max_level=None,
              focus_cached_only=False, frame_stride=1):
    """The sky over `extent`, as one or more plate-carree sheets.

    `frames` > 1 (imagery mode only) adds `frames - 1` world sheets BEHIND
    the live one -- `sat.frames`, oldest first, one per LOOP_STEP_MIN
    bucket, cached in `frame_cache` -- which is what the viewer's loop
    plays. The live sheets stay the newest frame, so a bundle without
    frames is exactly what it always was.

    A coarse WORLD sheet always, and -- when `focus` names a box small enough
    to be worth it -- a second, much finer sheet over just that ground. The
    world sheet is what the spinning globe reads; the focus sheet is what a
    zoomed sector reads, and shipping both is how the layer stays crisp
    where you are looking without paying for 14,000 px of planet.

    `mode` picks the reading. SAT_MODE_CLOUD (the default, the mesoanalysis
    globe's layer) is the IR window as a translucent veil -- transparent
    where the scene is warm, so the analysis under it keeps reading.
    SAT_MODE_IMAGERY is the Satellite & Radar globe's: the full-color
    picture itself, opaque, shipped with an `opaque` flag so the viewer
    draws it as the product rather than as an 85% veil. Same disks, same
    windows, same merge; see _imagery_mosaic for what changes.

    Returns the wire dict, or None when nothing came back at all.
    """
    imagery = (mode == SAT_MODE_IMAGERY)
    token, label, tag = product, "", ("img" if imagery else "cloud")
    if imagery:
        product, token, label, tag = _imagery_resolve(product)
    src_of = _imagery_source if imagery else _sat_source

    def _mosaic(box, box_ppd, tiles, fits=None):
        if imagery:
            return _imagery_mosaic(box, box_ppd, max_tiles=tiles,
                                   birds=birds, fits=fits, product=product)
        return _cloud_mosaic(box, box_ppd, max_tiles=tiles, birds=birds,
                             fits=fits)

    ext = list(extent or WORLD_EXTENT)
    world, got, stamps, fits, cov = _world_pass(
        ext, ppd, _mosaic, src_of, imagery, frame_cache, max_tiles,
        any_bucket=focus_cached_only, tag=tag)
    if not got:
        return None
    sheets = []
    if world is not None:
        sheets.append(world)
    # ...and the whole planet at level 1 on top of it, from cache. The
    # viewer resolves smallest-sheet-wins, so these sit under every focus
    # tile and over the coarse world sheet without anything having to say
    # so. See WORLD_BASE_LEVEL.
    base_have = base_want = 0
    if imagery:
        lattice, base_have, base_want = _world_base(ext, frame_cache, tag,
                                                    got, cov)
        sheets.extend(lattice)
    fx = _clip_focus(focus, ext) if focus is not None else None
    if focus is not None:
        # Each reading against ITS OWN feed's ceiling: the cloud veil is
        # band_13 (zoom 3), the imagery is GeoColor (zoom 4, twice the
        # ground resolution). One shared constant here is what pinned the
        # picture to the band's limit.
        native = IMAGERY_NATIVE_PPD if imagery else SAT_NATIVE_PPD
        # ...and over ground NOAA STAR resolves, the ceiling is STAR's:
        # the view can earn the level SLIDER alone could not fill.
        if (imagery and fx is not None
                and product in (IMAGERY_PRODUCT, "fb_sandwich")
                and _star_ground(fx)):
            native = STAR_NATIVE_PPD
        # A PYRAMID ON A FIXED LATTICE, not a sheet cut to this view -- see
        # _focus_pyramid, and SLIDER's own arrangement above it. Each tile
        # is checked against the world's coverage and cached under its own
        # name, so a pan re-uses every tile it already has.
        #
        # `focus_ppd` still forces one bespoke sheet, because a caller that
        # names a resolution is asking for exactly that (the tests do).
        if fx is not None and focus_ppd:
            try:
                fsheet, fgot, fstamps, _fm, fcov = _mosaic(
                    fx, focus_ppd, focus_tiles, fits=fits)
            except Exception as e:                             # noqa: BLE001
                log.warning("satellite: the focus sheet failed (%s)", e)
                fgot, fcov = [], None
            if fgot and fcov is not None:
                want = _plane_cover(cov, ext, fx)
                have = float((fcov > 0).mean())
                if have + FOCUS_COVER_SLACK < want:
                    log.warning("satellite: the focus sheet covered %.0f%% "
                                "of its box against the world's %.0f%% -- a "
                                "bird is missing from it, so it is dropped "
                                "rather than drawn as clear sky",
                                have * 100, want * 100)
                else:
                    fine = _sheet(fsheet, fx,
                                  max(fstamps) if fstamps else "",
                                  src_of(fgot), gray=not imagery,
                                  photo=imagery)
                    if fine is not None:
                        sheets.append(fine)
                        stamps += fstamps
                        got = sorted(set(got) | set(fgot))
        elif fx is not None:
            def _tile_mosaic(box, box_ppd, tiles):
                return _mosaic(box, box_ppd, tiles, fits=fits)

            for sh in _focus_pyramid(
                    fx, ext, cov, _tile_mosaic, native, frame_cache,
                    _loop_anchor().strftime("%Y%m%d%H%M"),
                    tag, focus_tiles,
                    max_level=focus_max_level,
                    cached_only=focus_cached_only, birds=got):
                sheets.append(sh)
                if sh.get("valid"):
                    stamps.append(sh["valid"])
    if not sheets:
        return None
    if imagery:
        out = {"label": label,
               "valid": max(stamps) if stamps else "",
               "source": src_of(got),
               "birds": got, "sheets": sheets,
               # What the viewer reads to draw this at full alpha: the
               # picture is the product here, not a veil over one -- and
               # the token the panel reads back to know WHICH imagery the
               # bundle wears, so a style change registers as stale.
               "mode": SAT_MODE_IMAGERY, "opaque": True, "product": token,
               # THE BASE CENSUS: how many world-base tiles this world
               # wants and how many stand. The panel sharpens nothing
               # until they agree (SatRadGlobePanel._base_complete).
               "base": {"want": int(base_want), "have": int(base_have)}}
        if product == "fb_sandwich":
            key = _sandwich_colorbar()
            if key:
                out["key"] = key
        elif product != IMAGERY_PRODUCT:
            # A card code past Sandwich/GeoColor: a raw band or a
            # calibrated RGB gets the flat map's own key when it has one
            # (see _flat_colorbar_key); a chip-legend recipe or an
            # unrecognized code simply ships without one, same as
            # GeoColor always has.
            key = _flat_colorbar_key(product, label)
            if key:
                out["key"] = key
        if out.get("key") and _product_has_values(product):
            # the sheets' `val` layers are GVAR counts: how the page turns
            # one back into the temperature the bar is marked in
            out["key"]["decode"] = "gvar"
        if frames and int(frames) > 1 and not focus_cached_only:
            # ...but NEVER ON THE CACHE-ONLY PASS. That stage's whole job is
            # to be on screen in well under a second out of tiles already on
            # disk, and a loop ask was making it wait on the network build
            # of the back buckets first -- the instant stage held hostage to
            # the slow one, which is the exact thing splitting them in two
            # was meant to stop. The frames ride the fine bundle behind it,
            # by which time the reader is already looking at something.
            #
            # The loop follows the zoom: each back bucket gets a fine sheet
            # over the focus box too, at the frame budget's own resolution,
            # skipped when the view barely outzooms the world frame anyway.
            fppd = frame_focus_ppd(fx, ppd)
            # ONE CLOCK FOR WHAT IS ON SCREEN. The page's view box as it
            # came, not the clipped focus -- a wide view has no fine sheet
            # but still shows somebody's share -- decides which birds paint
            # and so how fast the loop may step (see LOOP_STEP_MIN).
            paint = _loop_painting(focus, got)
            clock = _loop_clock(paint, product)
            back, report = _imagery_frames(
                ext, ppd, int(frames) - 1, birds=birds,
                max_tiles=max_tiles, product=product,
                cache_dir=frame_cache, tag=tag,
                focus=fx if fppd else None,
                focus_ppd=fppd,
                focus_tiles=focus_tiles, cov=cov,
                fits=fits, stride=frame_stride, painting=paint,
                clock=clock)
            if back:
                # A LONG loop does not all ride the bundle: the newest
                # FRAME_EMBED_MAX come here and the panel streams the
                # older cached buckets onto the page behind them.
                out["frames"] = back[-FRAME_EMBED_MAX:]
            # THE LOOP REPORT, which is the only honest answer to "how far
            # along is this loop". Nobody downstream can count it off the
            # bundle: only the newest few frames are in there, the rest are
            # streamed off the cache afterwards, and a pass that built
            # nothing at all looks exactly like a pass that had everything
            # already. So the builder says it plainly -- how many the dial
            # asked for, how many exist, how many this pass paid to build --
            # and the panel reads that to decide whether to chain another
            # pass, to stop asking because the feed has no more to give, or
            # to let the page start playing. `have` counts the LIVE sheets
            # as the newest frame, because that is what the page plays them
            # as; `focus` is the box the fine halves were built over, or
            # None when the frames are world-only and match no view.
            #
            # `buckets` is the loop, exactly: every bucket that plays for
            # this view, oldest first, embedded or not. The panel streams
            # those and no others, and the page drops any frame it is
            # holding that is not among them -- the frames of a ten-minute
            # loop once the view has turned to Meteosat-9's thirty, a
            # bucket a newly painting bird has no scan in. `clock` is the
            # step in minutes, before the stride.
            out["loop"] = {
                "want": int(frames),
                "have": report["have"] + 1,
                "built": report["built"],
                "sharp": (report["sharp"] + 1
                          if report.get("sharp") is not None else None),
                "anchor": _loop_anchor().strftime("%Y%m%d%H%M"),
                "stride": max(1, int(frame_stride or 1)),
                "clock": clock,
                "buckets": [f["bucket"] for f in back],
                "focus": ([round(float(v), 3) for v in fx]
                          if fppd else None)}
        return out
    return {"label": "Cloud tops (IR window)",
            "valid": max(stamps) if stamps else "",
            "source": _sat_source(got),
            "birds": got, "sheets": sheets}


# How much less ground a fine sheet may cover than the coarse one before it
# is judged to be missing a bird rather than merely edged differently. The
# two are on different lattices, so their limbs land a pixel apart.
FOCUS_COVER_SLACK = 0.03


def _plane_cover(cov, extent, box):
    """What fraction of `box` the coverage plane says a bird claimed."""
    H, W = cov.shape
    y0, x0 = _plane_window(cov, extent, box)
    ppd_y = H / float(extent[3] - extent[2])
    ppd_x = W / float(extent[1] - extent[0])
    y1 = y0 + max(1, int(round((box[3] - box[2]) * ppd_y)))
    x1 = x0 + max(1, int(round((box[1] - box[0]) * ppd_x)))
    sub = cov[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]
    return float((sub > 0).mean()) if sub.size else 0.0


# The most ground a FOCUS sheet is worth building for. Past this the view is
# most of a hemisphere, the fine sheet is three birds' worth of tiles every
# refresh, and the ppd it would be built at has fallen back to the world
# sheet's anyway.
#
# It was 90, which is a narrower view than it sounds: a Pacific sector from
# the dateline to Baja is 100 degrees across, and it was getting no fine
# sheet at all -- an 18 km world sheet under a view at 17 px/deg, which is
# what "the satellite layer looks blocky" turned out to be. The sizing rule
# now bounds the cost on its own (SAT_FOCUS_PX pixels, whatever the span), so
# this is left with one job: refuse the DISCS.
#
# 135 is chosen against them and not by taste. A sphere or a polar cap
# answers FB_VIEW with the ground inside a 70-degree radius of whatever faces
# the reader -- 140 degrees across, by construction, at every zoom -- and it
# draws that disc at about 3 px/deg. A fine sheet there would be six times
# the pixels the projection can put on screen, fetched from three birds,
# every refresh, to be downsampled away. Anything below this is a flat
# sector, where the pane is linear and the pixels land.
FOCUS_MAX_SPAN_DEG = 135.0


def _clip_focus(focus, extent):
    """A caller's focus box, clipped to `extent` and refused when it is too
    big to be worth a second sheet or too small to be a box.

    LONGITUDE IS NOT CLAMPED against a world extent, and that is the
    dateline. The flat view keeps one continuous longitude frame and pans
    without wrapping (meso_globe's `view.lon0 -= dlon`), so a Pacific sector
    reports as -200..-100 -- the same ground as 160..260, and as good a
    description of it. Folded into [-180, 180] that box came back as its own
    COMPLEMENT, 260 degrees wide, which FOCUS_MAX_SPAN_DEG then refused: the
    view most in need of a fine sheet was the one that could never be given
    one. Everything downstream is already happy past the antimeridian --
    _window puts each disk in the box's frame, _wrap_into blits in it, and
    the viewer draws in it (see frameLon).
    """
    try:
        f = [float(v) for v in focus[:4]]
    except (TypeError, ValueError):
        return None
    la0 = max(min(f[2], f[3]), min(extent[2], extent[3]))
    la1 = min(max(f[2], f[3]), max(extent[2], extent[3]))
    lo0, lo1 = min(f[0], f[1]), max(f[0], f[1])
    if (extent[1] - extent[0]) < 359.9:
        # A regional ask is a real edge: bring the box into the extent's own
        # turn of the planet, then clip to it.
        c = (extent[0] + extent[1]) / 2.0
        k = round((c - (lo0 + lo1) / 2.0) / 360.0)
        lo0, lo1 = lo0 + k * 360.0, lo1 + k * 360.0
        lo0 = max(lo0, min(extent[0], extent[1]))
        lo1 = min(lo1, max(extent[0], extent[1]))
    if lo1 - lo0 < 0.5 or la1 - la0 < 0.5:
        return None
    if (lo1 - lo0) > FOCUS_MAX_SPAN_DEG or (la1 - la0) > FOCUS_MAX_SPAN_DEG:
        return None
    return [lo0, lo1, la0, la1]


# ---------------------------------------------------------------------------
# Radar
# ---------------------------------------------------------------------------
def _rainviewer_sheet(extent, ppd, pick=None):
    """RainViewer's worldwide composite over `extent`, in the SUITE'S
    reflectivity colors -- decoded back to dBZ and re-colored through
    radar_mrms.colorize_field rather than draped as RainViewer ships it, so
    a 50 dBZ core is the same red here as on the drawn radar products and as
    in the US half of this very sheet.

    `pick` is (host, frame-record) for a SPECIFIC frame off the manifest's
    past list -- the loop's way in. Without it the newest frame is fetched,
    manifest and all, exactly as before."""
    import radar_world as RW
    import radar_mrms as RM
    import sector_map as SM
    if pick is None:
        man = RW.fetch_manifest()
        host = man["host"]
        frames = (man.get("radar") or {}).get("past") or []
        if not frames:
            return None
        last = frames[-1]
    else:
        host, last = pick
    # RainViewer's own tiles stop at Mercator's 85 and its coverage stops at
    # 72 N / 60 S; asking past that is rows of nothing.
    #
    # The longitude clamp also lands on a focus box that crosses the
    # antimeridian, and that is the right answer here rather than a lost one:
    # radar_world stitches by tile index and clamps to the pyramid, so there
    # is no wrapped fetch to be had. The fine sheet then covers the side of
    # the dateline it could reach and the world sheet keeps the rest --
    # which is what the layering is for.
    box = [max(-179.9, extent[0]), min(179.9, extent[1]),
           max(-60.0, extent[2]), min(72.0, extent[3])]
    if box[1] - box[0] < 1.0 or box[3] - box[2] < 1.0:
        return None
    z = RW._pick_zoom(box, region=None, n_frames=1)
    lon_c, lat_c, dbz = RW.fetch_frame_grid(host, last["path"], box, z)
    rgba = RM.colorize_field(dbz)
    # NEVER FINER THAN WHAT CAME BACK. _pick_zoom takes the highest zoom whose
    # tile count fits the budget, so the source resolution is a property of
    # the box, not of this constant: the world lands on zoom 3 (5.7 px/deg)
    # and a sector on 5 or better. Asking for 8 px/deg of a 5.7 px/deg answer
    # is a third more bytes carrying nothing, and asking for 10 of a sector's
    # 23 is throwing most of it away.
    w, h = _sheet_size(box, min(float(ppd), (256.0 * 2 ** z) / 360.0))
    out = SM.resample_rgba_to_extent(rgba, lon_c, lat_c, box, w, h)
    if out is None:
        return None
    ts = datetime.fromtimestamp(int(last.get("time", 0)), timezone.utc)
    return out, box, ts.strftime("%Y-%m-%d %H:%M UTC")


def _mrms_sheets(extent, ppd=MRMS_PPD):
    """The US mosaics, one SHEET PER DOMAIN on its own box at its own
    resolution.

    Not folded into the world sheet, and that is the whole point. MRMS is a
    1 km gauge-corrected mosaic; resampled onto an 8 px/deg world grid it
    became 12 km cells, and -- worse -- its clear air is transparent, so
    RainViewer's coarse estimate went on showing THROUGH the mosaic
    everywhere it was not raining. What you got was neither product.

    As its own sheet on its own box, MRMS is the complete answer over its own
    ground: the viewer samples the smallest sheet covering a pixel, so inside
    a mosaic's footprint the mosaic decides, echo and clear air alike, and
    RainViewer covers only what MRMS never claimed.

    Each domain ships WHOLE, not clipped to the view. The first cut narrowed
    them to the box in view to save pixels, which put a rectangular seam
    across the middle of CONUS -- MRMS inside it, RainViewer's blocks outside
    -- and moved that seam every time the map was panned. A whole domain at
    this resolution is a couple of hundred kilobytes, which is a great deal
    cheaper than a boundary that is not a real one.
    """
    import radar_mrms as RM
    import sector_map as SM
    out = []
    for domain, bounds in RM.MRMS_DOMAIN_BOUNDS:
        lo0, lo1 = max(bounds[0], extent[0]), min(bounds[1], extent[1])
        la0, la1 = max(bounds[2], extent[2]), min(bounds[3], extent[3])
        if lo1 - lo0 < 0.5 or la1 - la0 < 0.5:
            continue
        box = [lo0, lo1, la0, la1]
        try:
            frames = RM.panel_frames(box, n_frames=1, domain=domain)
        except Exception as e:                                 # noqa: BLE001
            log.warning("radar: MRMS %s unavailable (%s)",
                        domain or "CONUS", e)
            continue
        if not frames:
            continue
        lon_c, lat_c, rgba, ts = frames[-1]
        w, h = _sheet_size(box, ppd)
        arr = SM.resample_rgba_to_extent(rgba, lon_c, lat_c, box, w, h)
        if arr is not None:
            out.append((arr, box, ts, "MRMS " + (domain or "CONUS")))
    return out


def _mrms_frame_sheets(extent, when, ppd=MRMS_PPD):
    """The US mosaics nearest ONE moment, a sheet per domain -- the loop's
    _mrms_sheets. `when` is naive UTC; nearest_mrms_url wants it aware and
    is the blessed road here (its own docstring: "time-match a radar
    overlay to each satellite animation frame's scan time"). A file
    farther than MRMS_FRAME_SLACK_S from the bucket is left out rather
    than drawn as that minute's sky. download_and_unzip is slot-cached on
    disk, so a bucket costs its decode once even before the frame cache."""
    import radar_mrms as RM
    import sector_map as SM
    aware = when.replace(tzinfo=timezone.utc)
    out = []
    for domain, bounds in RM.MRMS_DOMAIN_BOUNDS:
        lo0, lo1 = max(bounds[0], extent[0]), min(bounds[1], extent[1])
        la0, la1 = max(bounds[2], extent[2]), min(bounds[3], extent[3])
        if lo1 - lo0 < 0.5 or la1 - la0 < 0.5:
            continue
        box = [lo0, lo1, la0, la1]
        try:
            url, fname = RM.nearest_mrms_url(RM.DEFAULT_PRODUCT, aware,
                                             domain)
            ts = RM._parse_valid_time(fname)
            if ts is None or abs((ts - aware).total_seconds()) \
                    > MRMS_FRAME_SLACK_S:
                continue
            lon_c, lat_c, rgba = RM.panel_frame_grid(
                RM.download_and_unzip(url), box)
        except Exception as e:                                 # noqa: BLE001
            log.warning("radar frames: MRMS %s at %s unavailable (%s)",
                        domain or "CONUS", when, e)
            continue
        w, h = _sheet_size(box, ppd)
        arr = SM.resample_rgba_to_extent(rgba, lon_c, lat_c, box, w, h)
        if arr is not None:
            out.append((arr, box, ts.strftime("%Y-%m-%d %H:%M UTC"),
                        "MRMS " + (domain or "CONUS")))
    return out


def _radar_frames(extent, ppd, mrms_ppd, n_back, world=True, mrms=True,
                  cache_dir=None, stride=1, buckets=None):
    """The radar sheets behind the live ones, oldest first, TIME-MATCHED
    to the same LOOP_STEP_MIN buckets the imagery frames use -- so frame
    -3's echoes and frame -3's cloud are the same minute of sky. Cached
    per bucket like the imagery's. A bucket where neither half answered is
    absent rather than empty: "no data for that minute" must not read as
    "clear worldwide".

    `buckets` ("YYYYmmddHHMM", oldest first) is the sky's own loop when the
    same bundle carries one (sat.loop.buckets): the page pairs the layers
    by bucket, and a sky stepping on thirty minutes, or past a bucket it
    held, would otherwise find echoes for only some of its frames. Without
    it the radar counts its own ten-minute buckets back from the anchor.

    Budgeted exactly as the imagery frames are: at most FRAME_BUILD_BUDGET
    uncached buckets per call, and the ones it spends that budget on are
    the NEWEST it is missing, the rest left for the coming refreshes to
    deepen. Radar was the unbudgeted half, which on a 96-frame dial meant
    one fetch sat there pulling ninety-five worldwide composites while the
    satellite -- whose own budget had long since returned -- was on the
    page waiting for it. Newest for the second reason as well: the
    satellite is filling its buckets from that same end, so the two halves
    of a frame land together rather than a loop apart.

    CHOSEN newest first and then BUILT oldest first, which is not
    pedantry. Which buckets to spend the budget on is a question about the
    loop; the order the fetches go out in is a question about the feed,
    and RainViewer's manifest is a timeline -- walking it forwards is how
    every other reader of it walks it, and it keeps a torn slot's
    neighbours either side of it rather than scattered through the pass."""
    import radar_world as RW
    host, past = None, []
    if world:
        try:
            man = RW.fetch_manifest()
            host = man["host"]
            past = (man.get("radar") or {}).get("past") or []
        except Exception as e:                                 # noqa: BLE001
            log.warning("radar frames: manifest unavailable (%s)", e)
    anchor = _loop_anchor()
    stride = max(1, int(stride or 1))
    targets = [anchor - timedelta(minutes=LOOP_STEP_MIN * stride * i)
               for i in range(n_back, 0, -1)]        # oldest first
    if buckets is not None:
        told = []
        for b in buckets:
            try:
                told.append(datetime.strptime(str(b), "%Y%m%d%H%M"))
            except ValueError:
                continue
        targets = sorted(told)[-n_back:] if n_back > 0 else []
    frames, todo = {}, []
    for target in reversed(targets):                 # newest first
        bucket = target.strftime("%Y%m%d%H%M")
        frame = _frame_cache_read(cache_dir, "radar_" + bucket, extent, ppd)
        if frame is not None:
            frames[bucket] = frame       # cached buckets always ride
        elif len(todo) < FRAME_BUILD_BUDGET:
            todo.append(target)          # ...and these are this pass's few
    def _one(target):
        bucket = target.strftime("%Y%m%d%H%M")
        name = "radar_" + bucket
        sheets, stamps = [], []
        if host and past:
            epoch = int(target.replace(tzinfo=timezone.utc).timestamp())
            near = min(past,
                       key=lambda f: abs(int(f.get("time", 0)) - epoch))
            if abs(int(near.get("time", 0)) - epoch) <= LOOP_STEP_MIN * 60:
                try:
                    got = _rainviewer_sheet(extent, ppd, pick=(host, near))
                except Exception as e:                         # noqa: BLE001
                    log.warning("radar frames: %s worldwide failed (%s)",
                                name, e)
                    got = None
                if got is not None:
                    arr, box, ts = got
                    sh = _sheet(arr, box, ts, "RainViewer worldwide",
                                quantize=True)
                    if sh is not None:
                        sheets.append(sh)
                        stamps.append(ts)
        if mrms:
            for arr, box, ts, srcname in _mrms_frame_sheets(
                    extent, target, mrms_ppd):
                sh = _sheet(arr, box, ts, srcname, quantize=True)
                if sh is not None:
                    sheets.append(sh)
                    if ts:
                        stamps.append(str(ts))
        if not sheets:
            return
        frame = {"valid": max(stamps) if stamps else "", "sheets": sheets}
        _frame_cache_write(cache_dir, name, extent, ppd, frame)
        frames[bucket] = frame
        _announce_frame("radar", bucket)

    # FRAME_WORKERS abreast, the imagery frames' way and for their reason:
    # a bucket is four or five seconds of waiting on a tile host, and a
    # dozen of them in a line was the last minute of every pass. The queue
    # still goes out OLDEST FIRST, so the timeline is still walked forwards
    # -- three readers a few frames apart rather than one.
    queue = sorted(todo)
    if queue:
        import threading
        lock = threading.Lock()

        def _worker():
            while True:
                with lock:
                    if not queue:
                        return
                    target = queue.pop(0)
                try:
                    _one(target)
                except Exception as e:                         # noqa: BLE001
                    log.warning("radar frames: bucket %s failed (%s)",
                                target.strftime("%H%M"), e)

        threads = [threading.Thread(target=_worker, daemon=True)
                   for _ in range(max(1, min(FRAME_WORKERS, len(queue))))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    out = []
    for t in targets:
        bucket = t.strftime("%Y%m%d%H%M")
        frame = frames.get(bucket)
        if frame is None:
            continue
        # Its bucket rides it, the imagery frames' identity for the imagery
        # frames' reason: the page merges and dedupes both layers' frames by
        # this field, and two radar composites ten minutes apart on a quiet
        # night can easily wear the same stamp.
        frame["bucket"] = bucket
        out.append(frame)
    _frame_cache_prune(cache_dir)
    return out


def radar(extent=None, ppd=RADAR_PPD, world=True, mrms=True,
          mrms_ppd=MRMS_PPD, focus=None, frames=1, frame_cache=None,
          frame_stride=1, buckets=None):
    """Where it is raining, as a coarse worldwide sheet plus the US mosaics
    at their own resolution over their own boxes.

    `frames` > 1 adds `frames - 1` back frames (`radar.frames`, oldest
    first), time-matched to the imagery loop's buckets -- see
    _radar_frames, which `buckets` (the sky's sat.loop.buckets) hands the
    sky's own list. The live sheets stay the newest frame.

    Both halves wear the SAME colortable -- RainViewer is decoded back to dBZ
    and re-coloured through radar_mrms.colorize_field -- so a 50 dBZ core is
    the same red on either side of a mosaic's edge, and on the rendered radar
    products beside them.

    Either half may be missing: MRMS only exists over its five domains, and a
    globe of Europe is RainViewer's whole answer. Returns None when neither
    came back.

    `focus` adds a third thing: the worldwide composite AGAIN, over just the
    box in view. That is not the same picture twice. RainViewer's tiles are
    picked by tile budget, so a whole-world ask lands on zoom 3 -- 20 km a
    cell, which is a squall line as one fat pixel -- while the same fetch
    over a sector reaches zoom 5 or better and resolves the line. Outside the
    five MRMS domains that coarse sheet was the ONLY answer, so a European or
    Australian view was reading radar at four times the cell size a US one
    got. It is appended before the mosaics and so stays under them: MRMS is
    still the whole truth over its own ground (see _mrms_sheets).
    """
    ext = list(extent or WORLD_EXTENT)
    sheets, sources, stamps = [], [], []
    if world:
        try:
            got = _rainviewer_sheet(ext, ppd)
        except Exception as e:                                 # noqa: BLE001
            log.warning("radar: worldwide composite unavailable (%s)", e)
            got = None
        if got is not None:
            arr, box, ts = got
            sh = _sheet(arr, box, ts, "RainViewer worldwide", quantize=True)
            if sh is not None:
                sheets.append(sh)
                sources.append("RainViewer worldwide")
                stamps.append(ts)
        fx = _clip_focus(focus, ext) if focus is not None else None
        if fx is not None:
            try:
                got = _rainviewer_sheet(
                    fx, _focus_ppd(fx, ppd, RADAR_NATIVE_PPD))
            except Exception as e:                             # noqa: BLE001
                log.warning("radar: the focus sheet failed (%s)", e)
                got = None
            if got is not None:
                arr, box, ts = got
                sh = _sheet(arr, box, ts, "RainViewer worldwide",
                            quantize=True)
                if sh is not None:
                    sheets.append(sh)
                    stamps.append(ts)
    if mrms:
        for arr, box, ts, name in _mrms_sheets(ext, mrms_ppd):
            sh = _sheet(arr, box, ts, name, quantize=True)
            if sh is None:
                continue
            sheets.append(sh)
            sources.append(name)
            if ts:
                stamps.append(str(ts))
    if not sheets:
        return None
    out = {"label": "Base reflectivity",
           "valid": max(stamps) if stamps else "",
           "source": " · ".join(sources),
           "sheets": sheets}
    key = _radar_colorbar()
    if key:
        out["key"] = key
    if frames and int(frames) > 1:
        back = _radar_frames(ext, ppd, mrms_ppd, int(frames) - 1,
                             world=world, mrms=mrms, cache_dir=frame_cache,
                             stride=frame_stride, buckets=buckets)
        if back:
            # CAPPED LIKE THE SATELLITE'S, and for a reason that only shows
            # up when the two disagree. The viewer aligns radar from the END
            # of its list, so a dial deep enough to give radar more frames
            # than the satellite had left the satellite FROZEN on its oldest
            # frame for the surplus steps while the echoes moved underneath
            # it -- a loop that reads as a rendering fault and is really an
            # off-by-a-few. min() rather than the ceiling alone, because a
            # six-frame loop must still ship five back frames and not eight.
            out["frames"] = back[-min(int(frames) - 1, FRAME_EMBED_MAX):]
    return out


# ---------------------------------------------------------------------------
# The NWS half: hazards as GEOMETRY
# ---------------------------------------------------------------------------
# How much of a polygon survives onto the wire. 0.02 deg is about two
# kilometres: a warning box keeps its shape and a county-shaped advisory
# keeps its county, because their edges are surveyed straight lines that
# Douglas-Peucker keeps exactly. Same tolerance fb_meso_global's contour
# tracer settles on and for the same reason: past this the browser is
# drawing vertices it cannot distinguish.
HAZARD_TOL_DEG = 0.02
# ...except the coastal tropical family, whose seaward edge IS the
# coastline. The base map draws that coastline at full 10m fidelity now,
# and against it a Hurricane Watch thinned to 2 km visibly wanders on and
# off the island it covers. 0.001 deg is about 110 m -- under the NWS zone
# mesh's own vertex spacing (~150 m median on the coastal zones), so what
# the zone endpoint drew is what ships. The family is wwa_overlay's
# COASTAL_TC_EVENTS, the same set that routes these alerts to zone
# geometry in the first place -- one decision, held in one place.
HAZARD_TOL_TROPICAL_DEG = 0.001


def _thin_ring(ring, tol=HAZARD_TOL_DEG):
    """A closed lon/lat ring, decimated by perpendicular distance.

    Douglas-Peucker without shapely: this module is imported by a launcher
    subprocess whose whole point is to be lighter than the plotting stack
    (see wwa_overlay's own note on why fb_alerts_live exists), and a
    forty-line recursion is cheaper than a geometry dependency.
    """
    # Three decimals, ~110 m: the default thinning works to 2 km, so a
    # fourth decimal is a digit of noise on every vertex and a fifth of the
    # wire on a national feed. At the tropical tolerance the grid and the
    # thinning are the same 110 m, and a coastline quantized to its own
    # tolerance staircases -- there the fourth decimal is signal.
    nd = 3 if tol >= 0.01 else 4
    pts = [(round(float(p[0]), nd), round(float(p[1]), nd)) for p in ring
           if p is not None and len(p) >= 2]
    if len(pts) < 4:
        return pts

    def _rdp(seq):
        if len(seq) < 3:
            return seq
        (x0, y0), (x1, y1) = seq[0], seq[-1]
        dx, dy = x1 - x0, y1 - y0
        den = math.hypot(dx, dy)
        worst, wi = -1.0, 0
        for i in range(1, len(seq) - 1):
            x, y = seq[i]
            d = (abs(dy * x - dx * y + x1 * y0 - y1 * x0) / den if den > 1e-12
                 else math.hypot(x - x0, y - y0))
            if d > worst:
                worst, wi = d, i
        if worst <= tol:
            return [seq[0], seq[-1]]
        return _rdp(seq[:wi + 1])[:-1] + _rdp(seq[wi:])

    sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))
    out = _rdp(pts)
    return out if len(out) >= 3 else pts


def _rings_wire(rings, tol=HAZARD_TOL_DEG):
    out = []
    for r in rings or []:
        thin = _thin_ring(r, tol)
        if len(thin) >= 3:
            out.append([[p[0], p[1]] for p in thin])
    return out


def _polys_wire(rings, holes, tol=HAZARD_TOL_DEG):
    """(rings, holes) thinned for the wire, kept ALIGNED: holes[i] belongs to
    rings[i], and a polygon whose exterior thins away takes its holes with
    it. A hole finer than the tolerance vanishes -- at 2 km that is a hole
    the reader could not see -- but the ones the marine unions make (the
    Kauai waters ring their island) survive, so the browser can leave the
    island out of the fill instead of painting it as covered."""
    outr, outh = [], []
    for i, r in enumerate(rings or []):
        thin = _thin_ring(r, tol)
        if len(thin) < 3:
            continue
        hs = []
        for h in ((holes[i] if holes and i < len(holes) else []) or []):
            th = _thin_ring(h, tol)
            if len(th) >= 3:
                hs.append([[p[0], p[1]] for p in th])
        outr.append([[p[0], p[1]] for p in thin])
        outh.append(hs)
    return outr, outh


def _spc_stamp(s):
    """'202609061200' -> '12Z 6 Sep': the outlook feed's own VALID format,
    worded the way weather_maps._fmt_spc_time words it on the drawn outlook
    charts, so the globe's key line and the chart header read the same."""
    try:
        dt = datetime.strptime(str(s), "%Y%m%d%H%M")
        return f"{dt:%H}Z {dt.day} {dt:%b}"
    except (TypeError, ValueError):
        return ""


def nws(extent=None, timeout=25, statements=True):
    """Everything the National Weather Service has out over `extent`, as
    colored polygons the browser draws.

    Five feeds, the five the drawn hazard charts carry:

        alerts    every active watch / warning / advisory / statement, in
                  wwa_overlay's own color decision (decide_alert_color), so
                  a Tornado Warning is the same red here as on the WWA chart
        watches   the SPC's severe/tornado watch parallelograms
        mcds      SPC Mesoscale Discussions
        mpds      WPC Mesoscale Precipitation Discussions
        outlooks  the SPC categorical convective outlooks, days 1-3, in
                  SPC's own published fills -- the forecast CONTEXT the
                  four live families above happen inside

    US-only, because the feeds are: `extent` defaults to the box the NWS
    actually issues over rather than the world, so a global overlay is not
    136 alerts filtered against a planet. A failure in any one feed logs
    and leaves that list empty -- four hazard layers beat none.
    """
    import wwa_overlay as W
    # The NWS's own reach: CONUS, Alaska, Hawaii, the territories and the
    # offshore marine zones. A world extent narrows to this rather than
    # asking the feed about the Indian Ocean.
    us = [-180.0, -60.0, 5.0, 75.0]
    ext = list(extent or us)
    if (ext[1] - ext[0]) > 179.0:
        ext = us
    out = {"alerts": [], "watches": [], "mcds": [], "mpds": [],
           "outlooks": [],
           "extent": [round(float(v), 3) for v in ext], "valid": ""}
    try:
        alerts, valid = W.fetch_alerts(ext, timeout=timeout,
                                       statements=statements)
        out["valid"] = valid
        for a in alerts:
            event = a.get("event", "")
            rings, holes = _polys_wire(a.get("rings"), a.get("holes"),
                                       HAZARD_TOL_TROPICAL_DEG
                                       if event in W.COASTAL_TC_EVENTS
                                       else HAZARD_TOL_DEG)
            if not rings:
                continue
            tier = W.alert_tier(event)
            out["alerts"].append({
                "event": event,
                "color": a.get("color", "#FFFFFF"),
                "sev": a.get("severity", ""),
                "id": a.get("id", ""),
                "headline": a.get("headline", ""),
                "office": a.get("office", ""),
                "zone": bool(a.get("zone")),
                "tier": tier,
                # The VTEC-ish code the drawn chart stamps a warning box
                # with ("TO.W", "SV.W"), from wwa_overlay's own table -- so
                # the globe's chips read the same as the chart's and the
                # abbreviation is never re-derived in JavaScript.
                "stamp": (W._stamp_text(event)
                          if tier == W.TIER_WARNING else ""),
                # A Statement is informational and sub-warning: the chart
                # says so with a dashed outline (STATEMENT_DASH), and so
                # does the globe.
                "dash": bool(W._is_statement(event)),
                "rings": rings,
                # Interior rings, aligned by index with `rings`, shipped only
                # when one survived the thinning: the national feed is ~250
                # alerts and all but the annular marine unions would pay wire
                # for stacks of empty lists.
                **({"holes": holes} if any(holes) else {}),
            })
    except Exception as e:                                     # noqa: BLE001
        log.warning("nws: active alerts unavailable (%s)", e)
    try:
        feats = W.fetch_spc_watches()
        for feat in feats:
            rings = [r for r in W._geojson_rings(feat.get("geometry"))
                     if len(r) >= 3 and W._ring_hits_extent(r, ext)]
            if not rings:
                continue
            rec = W._watch_record(feat.get("properties", {}) or {})
            rec["rings"] = _rings_wire(rings)
            out["watches"].append(rec)
    except Exception as e:                                     # noqa: BLE001
        log.warning("nws: SPC watches unavailable (%s)", e)
    for key, fetch, color, tagfmt in (
            ("mcds", W.fetch_spc_mcds, W.MD_COLOR, "MD %s"),
            ("mpds", W.fetch_wpc_mpds, W.MPD_COLOR, "MPD %s")):
        try:
            for feat in fetch():
                rings = [r for r in W._geojson_rings(feat.get("geometry"))
                         if len(r) >= 3 and W._ring_hits_extent(r, ext)]
                if not rings:
                    continue
                p = feat.get("properties", {}) or {}
                num = str(p.get("product_num") or p.get("number") or
                          p.get("num") or "").strip()
                # Identity beyond the number: the IEM product id is what the
                # launcher fetches the discussion's own TEXT by when the
                # right-click menu offers to read it, and the SPC's watch
                # confidence is the one number the polygon is usually being
                # hovered to learn.
                pid = str(p.get("product_id") or "").strip()
                try:
                    conf = int(float(p.get("watch_confidence") or 0))
                except (TypeError, ValueError):
                    conf = 0
                out[key].append({
                    "num": num, "color": color,
                    "label": (tagfmt % num) if num else tagfmt.split(" ")[0],
                    "concerning": str(p.get("concerning", "") or "").strip(),
                    "rings": _rings_wire(rings),
                    **({"pid": pid} if pid else {}),
                    **({"conf": conf} if conf else {}),
                })
        except Exception as e:                                 # noqa: BLE001
            log.warning("nws: %s unavailable (%s)", key, e)
    # The categorical outlooks, days 1-3. The .lyr feed is LAYERED -- each
    # category's polygon still contains the higher ones nested inside it --
    # so the wire keeps them sorted low risk to high per day and the viewer
    # paints in list order, which reproduces SPC's own chart the same way
    # the drawn outlook products do. The feed's own fill hex rides each
    # feature; OUTLOOK_CATS only speaks when a feature arrives bare.
    try:
        for day in (1, 2, 3):
            for feat in W.fetch_spc_outlook(day):
                p = feat.get("properties", {}) or {}
                cat = str(p.get("LABEL") or "").strip().upper()
                if cat not in W.OUTLOOK_CATS:
                    continue     # a sig-file style placeholder, not a band
                long_lbl, fb_fill, rank = W.OUTLOOK_CATS[cat]
                rings, holes = [], []
                for poly in W._geojson_polys(feat.get("geometry")):
                    if len(poly[0]) >= 3 and \
                            W._ring_hits_extent(poly[0], ext):
                        rings.append(poly[0])
                        holes.append(poly[1:])
                rings, holes = _polys_wire(rings, holes)
                if not rings:
                    continue
                out["outlooks"].append({
                    "day": day, "cat": cat,
                    "label": str(p.get("LABEL2") or long_lbl),
                    "color": str(p.get("fill") or fb_fill),
                    "rank": rank,
                    "valid": _spc_stamp(p.get("VALID")),
                    "expire": _spc_stamp(p.get("EXPIRE")),
                    "rings": rings,
                    **({"holes": holes} if any(holes) else {}),
                })
        out["outlooks"].sort(key=lambda o: (o["day"], o["rank"]))
    except Exception as e:                                     # noqa: BLE001
        log.warning("nws: SPC outlooks unavailable (%s)", e)
    return out


# ---------------------------------------------------------------------------
# The bundle
# ---------------------------------------------------------------------------
WANTS = ("sat", "radar", "nws", "sfc")


def sfc(timeout=25):
    """The hand surface analysis -- fronts, tropical waves, the ITCZ /
    monsoon trough, the live tropical cyclones -- as geometry, plus the
    detected belt over the basins no desk publishes coordinates for.

    A thin wrapper on fb_sfc_analysis for the same reason `nws` is one on
    wwa_overlay: the parsing is its own subject with its own tests, and this
    module's job is to put layers on one wire. Unlike the raster halves it
    ignores `focus` entirely -- forty kilobytes of polyline is already crisp
    at every zoom the page has.

    The detector half costs a global GFS 850 hPa GRIB (about 1.9 MB) and the
    weather_maps import, which is why fb_sfc_analysis keeps its build on
    disk for twenty minutes rather than paying that on the bundle's own
    five-minute rota.
    """
    import fb_sfc_analysis
    return fb_sfc_analysis.analysis(timeout=timeout)


def bundle(extent=None, want=WANTS, sat_product=SAT_DEFAULT_PRODUCT,
           sat_ppd=SAT_PPD, radar_ppd=RADAR_PPD, focus=None,
           sat_mode=SAT_MODE_CLOUD, frames=1, frame_cache=None,
           focus_max_level=None, focus_cached_only=False, frame_stride=1):
    """The four overlays as one wire object. A layer that was not asked
    for is ABSENT; one that was asked for and failed is None. The viewer
    reads the difference -- no switch versus a dead switch.

    `focus` is the box the reader is actually looking at. The raster layers
    add a second, much finer sheet over it; the hazards and the surface
    analysis ignore it, being geometry that is already crisp at any zoom.

    `sat_mode` is which satellite the bundle carries: the mesoanalysis
    globe's translucent cloud veil (the default), or the Satellite & Radar
    globe's full-color opaque imagery (SAT_MODE_IMAGERY).

    `frames` > 1 makes it a LOOP bundle: both raster layers carry that
    many time-matched frames counting the live one (imagery mode only for
    the satellite half), built through the per-bucket cache in
    `frame_cache`."""
    want = tuple(w for w in (want or ()) if w in WANTS)
    if focus_cached_only:
        # THE CACHE-ONLY BUNDLE IS CACHE-ONLY ACROSS THE BOARD. Its one
        # job is to be on screen in well under a second; the first cut
        # only made the SATELLITE cache-only and still ran the full radar
        # and hazards builds, which made the "instant" stage half a minute
        # -- and, on a cold cache, wrote {"sat": null} to disk and pushed
        # it, which blanked the pane and poisoned the bundle the next boot
        # adopts. A layer with nothing cached is OMITTED, never null: the
        # panel merges this bundle over whatever the page already holds,
        # and an omitted key leaves the old layer standing.
        want = tuple(w for w in want if w == "sat")
    out = {"built": _now_z()}
    if focus is not None:
        out["focus"] = [round(float(v), 3) for v in focus[:4]]
    if "sat" in want:
        try:
            got_sat = satellite(extent, product=sat_product, ppd=sat_ppd,
                                focus=focus, mode=sat_mode,
                                frames=frames, frame_cache=frame_cache,
                                focus_max_level=focus_max_level,
                                focus_cached_only=focus_cached_only,
                                frame_stride=frame_stride)
            if got_sat is not None or not focus_cached_only:
                out["sat"] = got_sat
            _frame_cache_prune(frame_cache)
        except Exception as e:                                 # noqa: BLE001
            log.warning("overlay: satellite failed (%s)", e)
            if not focus_cached_only:
                # a REAL fetch that failed is a dead switch; a cache probe
                # that failed is simply nothing to show
                out["sat"] = None
    if "radar" in want:
        try:
            # The MOSAICS still ship whole at their own resolution, focus or
            # not -- there is no seam for a box to move around (see
            # _mrms_sheets). The focus buys the worldwide composite a finer
            # zoom over the ground in view, which is the only radar there is
            # outside the five domains.
            # ...on the SKY's buckets when this bundle has a sky loop: the
            # page pairs the two by bucket (see _radar_frames)
            sky = ((out.get("sat") or {}).get("loop") or {}).get("buckets")
            out["radar"] = radar(extent, ppd=radar_ppd, focus=focus,
                                 frames=frames, frame_cache=frame_cache,
                                 frame_stride=frame_stride, buckets=sky)
        except Exception as e:                                 # noqa: BLE001
            log.warning("overlay: radar failed (%s)", e)
            out["radar"] = None
    if "nws" in want:
        try:
            out["nws"] = nws(extent)
        except Exception as e:                                 # noqa: BLE001
            log.warning("overlay: NWS hazards failed (%s)", e)
            out["nws"] = None
    if "sfc" in want:
        try:
            out["sfc"] = sfc()
        except Exception as e:                                 # noqa: BLE001
            log.warning("overlay: surface analysis failed (%s)", e)
            out["sfc"] = None
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="Build the globe's satellite / radar / NWS overlay "
                    "bundle as JSON.")
    ap.add_argument("out", help="where to write the JSON bundle")
    ap.add_argument("--want", default=",".join(WANTS),
                    help="comma list of sat,radar,nws,sfc (default: all four)")
    ap.add_argument("--extent", nargs=4, type=float,
                    metavar=("W", "E", "S", "N"),
                    help="lon/lat box (default: the world)")
    ap.add_argument("--sat-product", default=SAT_DEFAULT_PRODUCT,
                    help="SLIDER product code for the satellite layer")
    ap.add_argument("--sat-mode", default=SAT_MODE_CLOUD,
                    choices=(SAT_MODE_CLOUD, SAT_MODE_IMAGERY),
                    help="the satellite reading: the mesoanalysis globe's "
                         "translucent cloud veil, or the Satellite & Radar "
                         "globe's full-color opaque imagery")
    ap.add_argument("--sat-ppd", type=float, default=SAT_PPD)
    ap.add_argument("--radar-ppd", type=float, default=RADAR_PPD)
    ap.add_argument("--focus", nargs=4, type=float,
                    metavar=("W", "E", "S", "N"),
                    help="the box in view; the raster layers add a finer "
                         "sheet over it")
    ap.add_argument("--frames", type=int, default=1,
                    help="build a LOOP bundle carrying this many "
                         "time-matched frames counting the live one "
                         "(default 1: no loop)")
    ap.add_argument("--frame-stride", type=int, default=1,
                    help="buckets between loop frames -- NEXLAB's frame "
                         "interval: 2 is every second ten-minute scan")
    ap.add_argument("--prewarm-first", nargs=2, type=float, default=None,
                    metavar=("LON", "LAT"),
                    help="fill outward from this point, so a warm cut short "
                         "has sharpened the ground the session opens facing")
    ap.add_argument("--prewarm-boot-fresh", type=float, default=None,
                    metavar="SECONDS",
                    help="with --prewarm: say the world base is ready at once "
                         "(WARM_BASE_OK, WARM_LEVEL) when every level-1 tile "
                         "on disk stands and is younger than this (twice it "
                         "over Meteosat-only ground), then refresh it anyway "
                         "-- what a launch opens on; see PREWARM_BOOT_FRESH_S")
    ap.add_argument("--prewarm", type=int, default=None, metavar="LEVEL",
                    help="build the pyramid over the WHOLE GLOBE up to this "
                         "level, into --frame-cache, and write no bundle: "
                         "the background warm that makes any view land on "
                         "tiles that are already there")
    ap.add_argument("--stage", action="store_true",
                    help="announce the bundle in stages on stdout, each of "
                         "them a whole picture: with --focus, the tiles "
                         "already cached over that box (STAGE coarse "
                         "<path>); with --frames, the live sky alone before "
                         "the back frames (STAGE live <path>); then the "
                         "full bundle (STAGE fine <path>)")
    ap.add_argument("--skip-live", action="store_true",
                    help="with --stage and --frames: go straight to the "
                         "back frames. For a CHAINED loop pass, whose live "
                         "sky went up a pass ago -- paying the whole live "
                         "stage again before every dozen buckets was a "
                         "minute of nothing per pass")
    ap.add_argument("--frame-cache", default=None,
                    help="directory the per-bucket loop frames are memoized "
                         "in, so a refresh only builds the newest bucket")
    ap.add_argument("--eumetview-budget", type=float, default=30.0,
                    help="seconds this pass will wait on EUMETView in total "
                         "(0 = wait as long as it takes, the product "
                         "renders' own behaviour)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(message)s")
    # A READER IS WAITING ON THIS PASS. Everything this builder makes goes
    # straight onto a live pane, so the slowest upstream gets a clock: see
    # sector_map.eumetview_budget_process. A Meteosat that does not answer
    # inside it is left out of this picture and comes back on the next
    # pass, from cache, in seconds -- which is the trade the world sheet
    # wants (measured: a cold pass was 94 s, 60 of them a single IODC read
    # that timed out and was thrown away).
    if a.eumetview_budget > 0:
        try:
            import sector_map as _SM
            _SM.eumetview_budget_process(a.eumetview_budget)
        except Exception:                                    # noqa: BLE001
            pass                      # an older sector_map: the old patience

    def _write(payload):
        tmp = a.out + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, separators=(",", ":"))
        os.replace(tmp, a.out)

    if a.prewarm is not None:
        # SPOKEN ALOUD ON STDOUT, because the splash screen is listening.
        # Evan: "i want it to load DURING THE SPLASH SCREEN. not some fake
        # it says its loading in the splash screen and there's no time
        # added to the loading session." A warm that only logged could be
        # started under the splash but never WAITED on, so the splash was
        # telling the truth about having started something and nothing
        # about whether it had finished -- and the globe came up coarse
        # anyway. These two lines are what let the launcher hold the door
        # until the world actually has a base under it.
        last = [0.0]

        def _say(z, done, total, built):
            now = time.time()
            if done and done < total and now - last[0] < 0.25:
                return                       # a line per tile, not per poll
            last[0] = now
            print("WARM %d %d %d %d" % (z, done, total, built), flush=True)

        def _level(z, built):
            print("WARM_LEVEL %d %d" % (z, built), flush=True)

        def _base_ok(oldest_s):
            print("WARM_BASE_OK %d" % int(round(oldest_s / 60.0)), flush=True)

        n = prewarm(extent=a.extent, mode=a.sat_mode, ppd=a.sat_ppd,
                    levels=a.prewarm, cache_dir=a.frame_cache,
                    product=a.sat_product, first=a.prewarm_first,
                    progress=_say, level_done=_level,
                    boot_fresh=a.prewarm_boot_fresh, base_ok=_base_ok,
                    eumet_tile_s=(PREWARM_EUMET_TILE_S
                                  if a.eumetview_budget > 0 else None))
        print("WARM_DONE %d" % n, flush=True)
        log.info("prewarm: %d new tiles", n)
        # ...and, ONCE per cache, convert whatever the old PNG encoder left
        # behind. AFTER the warm and after WARM_DONE, so it can never be on
        # the splash's critical path: by here the launcher has long since
        # opened. A warmed cache holds hundreds of records and the deep
        # levels are rebuilt only when someone looks at that ground, so
        # without this pass they would ship at four to five times the bytes
        # essentially forever. Measured on Evan's cache: 538 records, 643 MB
        # saved, 42 s. The marker keeps it to one run.
        mark = os.path.join(a.frame_cache or ".", ".webp_recoded")
        if a.frame_cache and not os.path.exists(mark):
            try:
                hit, saved = recode_cache(a.frame_cache)
                with open(mark, "w", encoding="utf-8") as fh:
                    fh.write("%d %d\n" % (hit, saved))
            except Exception:                                # noqa: BLE001
                log.exception("frame cache: re-encode pass failed")
        _frame_cache_prune(a.frame_cache)
        return 0
    want = tuple(w.strip() for w in a.want.split(","))
    kw = dict(extent=a.extent, want=want, sat_product=a.sat_product,
              sat_ppd=a.sat_ppd, radar_ppd=a.radar_ppd, focus=a.focus,
              sat_mode=a.sat_mode, frames=a.frames,
              frame_cache=a.frame_cache, frame_stride=a.frame_stride)
    # A COARSE PASS FIRST, out of the cache alone.
    #
    # SLIDER's translateTileNumber shows a coarser level while the finer
    # tiles are still arriving, so there is never a moment with nothing on
    # screen. This is that, on a one-shot builder: a first bundle carrying
    # only tiles ALREADY on disk -- a wider view built earlier, the last
    # visit to this ground -- written and announced immediately, then the
    # real pass behind it. It costs nothing it would not have spent anyway
    # (the world sheet it also needs is cached per scan bucket), and where
    # the cache is empty it simply ships the world sheet and says so.
    if a.stage and a.focus:
        try:
            first = bundle(focus_cached_only=True, **kw)
            if first.get("sat"):
                # Its own file, NOT a.out: the coarse bundle is partial by
                # design, and a crash between the stages must not leave it
                # as the bundle the next boot adopts.
                part = a.out + ".coarse"
                with open(part + ".part", "w", encoding="utf-8") as fh:
                    json.dump(first, fh, separators=(",", ":"))
                os.replace(part + ".part", part)
                print("STAGE coarse " + part, flush=True)
            else:
                log.info("the coarse stage has nothing cached to show")
        except Exception as e:                                 # noqa: BLE001
            log.warning("the coarse stage failed (%s)", e)
    if a.stage:
        # Each loop bucket is said aloud as it lands (see _frame_announce).
        global _frame_announce
        import threading
        _say = threading.Lock()

        def _say_frame(kind, bucket):
            with _say:
                print("FRAME %s %s" % (kind, bucket), flush=True)
        _frame_announce = _say_frame
    if a.stage and a.frames > 1 and not a.skip_live:
        # THE LIVE FRAME OUTRANKS THE LOOP. A loop ask used to hold the
        # sharp live view hostage to every back bucket -- minutes of
        # fetches the reader never asked to wait on ("a frame can't loop
        # until it's clear"). So: one full live pass first, announced the
        # moment it is written, and the loop pass deepens BEHIND a pane
        # that is already sharp. The satellite half of the second pass is
        # cache reads (the world sheet and the pyramid tiles are keyed per
        # bucket); only radar's quick single-zoom sheets are paid twice.
        try:
            live = bundle(**{**kw, "frames": 1})
            if live.get("sat"):
                part = a.out + ".live"
                with open(part + ".part", "w", encoding="utf-8") as fh:
                    json.dump(live, fh, separators=(",", ":"))
                os.replace(part + ".part", part)
                print("STAGE live " + part, flush=True)
        except Exception as e:                                 # noqa: BLE001
            log.warning("the live stage failed (%s)", e)
    data = bundle(**kw)
    _write(data)
    loop = (data.get("sat") or {}).get("loop")
    if loop:
        # SPOKEN ALOUD ON STDOUT, for the reason the warm's WARM lines are:
        # something is listening. "How far along is this loop" cannot be
        # counted off the file that was just written -- only the newest few
        # frames ride it and the rest are streamed off the cache afterwards
        # -- and a pass that built nothing because the feed has nothing
        # more to give looks, from the outside, exactly like a pass that
        # found everything already cached. The builder is the only thing
        # that can tell those apart, so it says so: have, want, built.
        print("FRAMES %d %d %d" % (int(loop.get("have") or 0),
                                   int(loop.get("want") or 0),
                                   int(loop.get("built") or 0)), flush=True)
    if a.stage:
        print("STAGE fine " + a.out, flush=True)
    def _census(v):
        """One layer, counted in ITS OWN units. Three shapes ride this
        bundle and they have nothing in common to count: a raster layer is
        sheets and kilobytes, the hazards are polygons per feed, and the
        hand analysis is lines per family. Told apart by the shape itself,
        so a layer added later either declares one or says so."""
        if "sheets" in v:
            return (" + ".join(f"{sh['source'] or 'sheet'} "
                               f"{len(sh['img']) // 1024} KB"
                               for sh in v["sheets"])
                    + (f" + {len(v['frames'])} back frames"
                       if v.get("frames") else ""))
        if "fronts" in v:
            belt = v.get("itcz", []) or []
            det = sum(1 for z in belt if z.get("src") == "gfs")
            fit = sum(1 for z in belt if z.get("fit"))
            fr = v.get("fronts") or []
            fill = sum(1 for f in fr if f.get("at"))
            detf = sum(1 for f in fr if f.get("src") == "gfs")
            return (f"{len(fr) - detf} fronts/troughs"
                    + (f" ({fill} from {v['valid_fill']})"
                       if fill and v.get("valid_fill") else "")
                    + (f" + {detf} detected" if detf else "") + ", "
                    f"{len(v.get('centers', []))} centers, "
                    f"{len(v.get('waves', []))} tropical waves, "
                    f"{len(belt) - det} ITCZ runs analyzed"
                    + (f" ({fit} fitted to the field)" if fit else "")
                    + (f" + {det} detected" if det else "") + ", "
                    f"{len(v.get('storms', []))} storms"
                    + (f" · {v['valid']}" if v.get("valid") else ""))
        return (f"{len(v.get('alerts', []))} alerts, "
                f"{len(v.get('watches', []))} watches, "
                f"{len(v.get('mcds', []))} MD, "
                f"{len(v.get('mpds', []))} MPD, "
                f"{len(v.get('outlooks', []))} outlook bands")

    for k in WANTS:
        v = data.get(k, "absent")
        log.info("%s: %s", k,
                 "not asked" if v == "absent" else
                 "unavailable" if v is None else _census(v))
    log.info("wrote %s (%.1f MB)", a.out, os.path.getsize(a.out) / 1e6)
    return 0


if __name__ == "__main__":
    sys.exit(main())

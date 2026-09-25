#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Every storm report on one globe — what happened, as data.

Why this exists
---------------
damage_reports.py draws the same reports onto a plate, and a plate is the
right answer for something that leaves the app. It is the wrong answer for
the question a forecaster actually asks about reports, which is never "how
many" — it is "what does THAT one say".

A storm report is a point with a paragraph attached. Somebody stood there and
typed "TREES DOWN ACROSS HWY 45, ONE ON A HOUSE, NO INJURIES"; the dot on a
PNG throws that away and keeps the coordinate. So the reports go on the
sphere the same way the storms and the analysis do — as geometry the browser
draws and a click can interrogate — and the remark, the office, the source
and the magnitude come back on the click.

It is the third payload to ride gui_web/meso_globe.html, after the
mesoanalysis fields (fb_meso_global) and the tropical systems
(fb_storm_globe), and it follows their founding rule exactly: Python fetches
and normalizes, the browser draws, nothing here rasterizes anything.

A GLOBE FOR A CONTINENT-SHAPED DATASET
    The live reports are United States only, because the feeds are, and the
    surveys are North American: the NWS toolkit south of the border and the
    Northern Tornadoes Project north of it (see fb_lsr). The obvious
    objection is that a CONUS rectangle would do. It would not. The offices
    that file these reports run from Guam at 146E to Anchorage at 171W by
    way of San Juan and Pago Pago — a span no flat map of the United States
    holds, and one that a sphere holds without argument. Spin it to Europe
    and there is nothing there, which is the honest thing for it to show.

TWO STAGES, for the reason the storm globe has two
    Stage one is the report feed: one HTTP call, on the page in a second or
    two. Stage two is the Damage Assessment Toolkit — a paged ArcGIS query
    for survey points and rated tornado tracks, which takes as long as it
    takes. The launcher opens the first and swaps the second into the live
    page underneath the reader, so the camera never moves.

    python fb_damage_globe.py <out_dir> [--hours N] [--day YYYYMMDD]
                                        [--source lsr|spc] [--no-surveys]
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
import sys
import logging
from datetime import datetime, timedelta, timezone

import fb_lsr
import fb_meso_web
import fb_web_assets

logger = logging.getLogger("fb_damage_globe")

# How much of the recent past the globe opens on. A day is the convective
# unit and the window every severe product is kept in; long enough that an
# overnight event is still on the map at breakfast, short enough that the
# page is about today.
DEFAULT_HOURS = 24

# How far back the survey half reaches. Surveys are filed days after the
# event and keep being revised for weeks, so a window that only covered the
# report window would be empty on almost every run.
SURVEY_DAYS = 21


def _as_dt(d):
    """A date as an aware UTC datetime. The survey feeds are addressed by
    calendar day and `fb_lsr.reports` reasons in instants."""
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def say(msg):
    """The narration the launcher reads off stdout — same prefix contract as
    the storm globe's, so the status line needs no second parser."""
    print(f"damage globe: {msg}", flush=True)


def _wire(rep):
    """One report as the viewer wants it: short keys, no empty fields, the
    time as a string.

    Trimmed rather than shipped whole because a busy convective day is a
    couple of thousand of these and most carry no county, no office and no
    magnitude — and an empty string repeated four thousand times is a
    hundred kilobytes of nothing on the wire.
    """
    out = {"k": rep["kind"], "y": round(rep["lat"], 4),
           "x": round(rep["lon"], 4)}
    when = rep.get("when")
    if when:
        out["t"] = when.strftime("%Y-%m-%dT%H:%MZ")
    if rep.get("mag") is not None:
        out["m"] = rep["mag"]
        out["u"] = rep.get("unit") or ""
    for src, dst in (("place", "p"), ("county", "c"), ("state", "s"),
                     ("wfo", "w"), ("source", "o"), ("text", "d"),
                     ("typetext", "tt"), ("ef", "ef")):
        val = rep.get(src)
        if val:
            out[dst] = val
    if fb_lsr.significant(rep):
        out["sig"] = 1
    for src, dst in (("injuries", "inj"), ("deaths", "dea")):
        if rep.get(src):
            out[dst] = rep[src]
    return out


def _wire_track(trk):
    out = {"ef": trk.get("ef") or "EFU",
           "pts": [[round(c[0], 4), round(c[1], 4)] for c in trk["path"]]}
    when = trk.get("when")
    if when:
        out["t"] = when.strftime("%Y-%m-%dT%H:%MZ")
    for src, dst in (("length_mi", "len"), ("width_yd", "wid"),
                     ("maxwind", "mw"), ("injuries", "inj"),
                     ("deaths", "dea"), ("wfo", "w"), ("text", "d")):
        val = trk.get(src)
        if val:
            out[dst] = val
    return out


def build_payload(hours=DEFAULT_HOURS, day=None, source="lsr", surveys=True,
                  kinds=None, progress=None):
    """The globe's data: every report in the window, and the surveys behind
    them where the toolkit has any.

    `day` is an SPC convective day (a date), which overrides `hours`: a
    report map of "the 11th" means 12Z to 12Z and never a calendar day.
    """
    if day is not None:
        start = datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)
        end = start + timedelta(days=1)
        words = f"convective day {start:%d %b %Y} (12Z–12Z)"
    else:
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        words = f"past {hours} h"

    say(f"asking what has been reported ({words})")
    reps = fb_lsr.reports(source, start, end, kinds=kinds)
    counts = fb_lsr.tally(reps)
    say(f"{counts['total']} reports")

    tracks, survey_pts = [], []
    if surveys:
        say("asking the damage surveys")
        s0 = (start - timedelta(days=SURVEY_DAYS)).date()
        s1 = end.date() + timedelta(days=1)
        # BOTH COUNTRIES' SURVEYS, on one globe. The NWS toolkit and the
        # Northern Tornadoes Project are separate services run by separate
        # organizations, and a corridor that crosses the border is one storm
        # -- so the globe carries both and the EF colors are shared (see
        # fb_lsr._ef_word). Either being down is not the other's problem,
        # which is why they are tried separately.
        for feed in fb_lsr.SURVEY_SOURCES:
            try:
                tracks += fb_lsr.tracks(feed, s0, s1)
                # The survey POINTS ride the same list as the reports,
                # tagged by their own feed, so one drawing path and one hit
                # test serve both -- a survey point is a report with a
                # rating on it.
                survey_pts += fb_lsr.reports(feed, _as_dt(s0), _as_dt(s1))
            except Exception as e:                         # noqa: BLE001
                logger.warning("damage globe: %s surveys unavailable (%s)",
                               feed, e)
        say(f"{len(tracks)} rated tracks, {len(survey_pts)} survey points")

    feed = fb_lsr.SOURCE_LABEL.get(source, source)
    meta = {
        "title": "Storm Reports & Damage Surveys — United States",
        "source": feed + (" · NWS Damage Assessment Toolkit · Northern "
                          "Tornadoes Project"
                          if tracks or survey_pts else ""),
        "valid": f"{words}  ·  built {datetime.now(timezone.utc):%d %b %Y %H%MZ}",
        # A report map is mostly EMPTY ground, and empty ground is the
        # answer here rather than a gap in an analysis: no reports in
        # Nevada means nothing was reported in Nevada. Same switch the
        # storm globe throws over bare ocean, for the same reason.
        "bare_relief": True,
        # The page reads this to know it is a reports payload -- which rack
        # to build, which hit test to run -- rather than inferring it from
        # the presence of a list, which would make an empty quiet day look
        # like a mesoanalysis.
        "reports_page": True,
        "window": {"start": start.strftime("%Y-%m-%dT%H:%MZ"),
                   "end": end.strftime("%Y-%m-%dT%H:%MZ"), "words": words},
        # The families this payload actually carries, with the label, the
        # color and the count each. The viewer builds its rack and its key
        # FROM this rather than from a table of its own: a hazard added in
        # fb_lsr must not need a second edit in JavaScript to appear.
        "hazards": [
            dict(key=k, label=fb_lsr.HAZARDS[k]["label"],
                 color=fb_lsr.HAZARDS[k]["color"], tip=fb_lsr.HAZARDS[k]["tip"],
                 rank=fb_lsr.HAZARDS[k]["rank"], n=counts.get(k, 0))
            for k in sorted(fb_lsr.HAZARDS,
                            key=lambda k: fb_lsr.HAZARDS[k]["rank"])],
        "ef_colors": fb_lsr.EF_COLORS,
        # The size ramps, per family, so the viewer can grow a dot with its
        # magnitude without a second copy of the severe criteria in
        # JavaScript. Same rule as the hazard table above: fb_lsr owns the
        # thresholds and the page is told them.
        "mag_units": {k: {"floor": v["floor"], "big": v["big"],
                          "unit": v["unit"]}
                      for k, v in fb_lsr.MAG_UNITS.items()},
        "counts": {"reports": counts["total"], "sig": counts["sig"],
                   "tracks": len(tracks), "surveys": len(survey_pts)},
        # Reports are a US dataset on a world globe, so the page opens
        # looking at the country rather than at whatever longitude the
        # viewer defaults to. Alaska and Puerto Rico are inside this; Guam
        # is not, and spinning is how you get there.
        "aim": [-127.0, -65.0, 23.0, 51.0],
    }
    try:
        import fb_meso_global
        meta = fb_meso_global._relief_meta(meta)
    except Exception as e:                                 # noqa: BLE001
        logger.info("damage globe: terrain base unavailable (%s)", e)

    wire = [_wire(r) for r in reps]
    # Survey points last so they draw UNDER the live reports: the report is
    # what happened and the survey is the footnote to it, and at county zoom
    # a thousand rated structures would otherwise bury the tornado report
    # they belong to.
    wire += [dict(_wire(p), survey=1) for p in survey_pts]

    return fb_web_assets.clean({
        "meta": meta,
        "theme": fb_meso_web.theme(),
        "tiles": [],
        "reports": wire,
        "tracks": [_wire_track(t) for t in tracks],
    })


def write_payload(payload, out_dir, basename="damage_globe"):
    """Bake `payload` into `<out_dir>/<basename>.html`; returns the path."""
    os.makedirs(out_dir, exist_ok=True)
    return fb_meso_web.write_viewer(
        payload, os.path.join(out_dir, basename + ".html"))


def emit(out_dir, basename="damage_globe", **kw):
    """Write `<out_dir>/<basename>.html` and return the path."""
    return write_payload(build_payload(**kw), out_dir, basename)


def _parse_day(text):
    return datetime.strptime(text, "%Y%m%d").date() if text else None


if __name__ == "__main__":
    # The launcher's entry point: a SUBPROCESS build, so a paged ArcGIS
    # query never blocks the GUI's event loop.
    #
    #   python fb_damage_globe.py <out_dir> [--hours N] [--day YYYYMMDD]
    #                                       [--source lsr|spc] [--no-surveys]
    #
    # The default run prints the path TWICE, exactly as the storm globe
    # does: once with the reports alone, which is one HTTP call and a second
    # or two, and again with the damage surveys folded in. The launcher
    # opens the first and swaps the second into the live page, so the globe
    # is up while the toolkit is still being paged.
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    out = sys.argv[1]
    args = sys.argv[2:]

    def _opt(flag, cast=str, default=None):
        return cast(args[args.index(flag) + 1]) if flag in args else default

    kw = dict(hours=_opt("--hours", int, DEFAULT_HOURS),
              day=_parse_day(_opt("--day")),
              source=_opt("--source", str, "lsr"))
    pay = build_payload(surveys=False, **kw)
    print("GLOBE_READY " + write_payload(pay, out), flush=True)
    if "--no-surveys" not in args:
        print("GLOBE_FULL " + write_payload(build_payload(**kw), out),
              flush=True)

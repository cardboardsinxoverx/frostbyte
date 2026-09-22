#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte valid-time stamps -- the Z time, and the time on your watch.

Every map in the wm family announces itself the same way: a title, and a valid
time in Zulu. Zulu is the right clock for the meteorology -- it is what the
model wrote, what the sounding was released on, and what you brief in -- and it
is the wrong one for the person holding the chart, who has to do the arithmetic
in their head every single time to answer "is that this afternoon or tomorrow
morning?".

So the header stamp now carries BOTH, plus the two fields a bare "18:00Z" never
had and that anyone reading a saved PNG a week later needs:

    Tue 25 Aug 2026 · 1800Z · 1300 CDT
    ^^^ ^^^^^^^^^^^   ^^^^^   ^^^^^^^^
    day  date, year    Zulu   local, and which zone that is

WHICH LOCAL ZONE
----------------
This machine's. Not the map domain's -- a Southern Plains chart and a West
Pacific chart both get read at the same desk, and a stamp that silently
switched to JST because the domain moved would be a stamp you have to check
before you trust. One clock, the one on the wall behind you, named explicitly
so it cannot be mistaken for the Z time.

The local half is DROPPED when this box runs on UTC: repeating the same digits
under a second name is noise, and a machine set to UTC has already answered the
question.

WHICH DATE THE WEEKDAY BELONGS TO
---------------------------------
The Zulu one, always -- that is the authoritative clock on a weather chart. The
local half normally shows time and zone only, and adds its OWN weekday exactly
when the two dates disagree (0000Z Wednesday is Tuesday evening in CONUS),
because that is the case where one date on the line would be wrong for half of
it:

    Wed 26 Aug 2026 · 0000Z · Tue 1900 CDT

WHY A REWRITE RATHER THAN A NEW ARGUMENT
----------------------------------------
weather_maps.draw_glass_map_header is the one seam every wm-family product
passes through -- CONUS, the SPC sector zooms the Mesoanalysis tab browses, the
eight regional adapters, forecast_maps, the state maps, the cross-sections --
and it is handed the valid time already FORMATTED, by about forty call sites.
Threading a datetime through all of them to reformat it at the far end would be
forty chances to pass the wrong one.

`enrich` instead reads the string it is given. It rewrites a Z time in place
and leaves everything else exactly as it found it, so the subtitles that are
not times at all (the space-weather dashboards, the HF band plates) pass
through untouched, and a caller that appends its own words to the time
("... 1800Z valid") keeps them. Nothing here invents an instant: the only
thing it can do to a chart is restate the one the chart already announced.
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

import re
from datetime import datetime, timezone

# The Z-time shapes the engines actually build with strftime: '%d %B %Y %H:%MZ'
# almost everywhere, '%d %b %Y %HZ' in a couple of places, and the same again
# without the colon. Deliberately anchored on the day-month-year-hour RUN of
# fields rather than on a bare "1800Z" -- a lone Z hour in the middle of a
# subtitle is somebody's sentence, not a stamp we own.
_STAMP_RE = re.compile(
    r'\b(?P<day>\d{1,2})\s+(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<year>\d{4})\s+'
    r'(?P<hour>\d{1,2})(?::?(?P<minute>\d{2}))?\s*Z(?![A-Za-z])')

SEP = ' · '            # the interpunct the rest of the header furniture uses


def _month(name):
    """Month number from a full or abbreviated name, or None."""
    for text, fmt in ((name, '%B'), (name[:3], '%b')):
        try:
            return datetime.strptime(text, fmt).month
        except ValueError:
            continue
    return None


def _zone_label(when_local):
    """Short zone name for the local half ('CDT').

    Windows hands back 'Central Daylight Time' where Linux gives 'CDT'; a
    header has no room for the sentence, so a multi-word name is initialed
    down to the abbreviation it already is everywhere else."""
    name = when_local.strftime('%Z') or ''
    if ' ' in name:
        initials = ''.join(w[0] for w in name.split() if w[:1].isupper())
        return initials or name
    return name


def format_stamp(when_utc, tz=None):
    """The house valid-time line for an instant. `tz` defaults to this
    machine's zone; pass one explicitly in tests so the expected string does
    not depend on where the suite runs."""
    if when_utc.tzinfo is None:
        when_utc = when_utc.replace(tzinfo=timezone.utc)
    else:
        when_utc = when_utc.astimezone(timezone.utc)
    out = when_utc.strftime('%a %d %b %Y') + SEP + when_utc.strftime('%H%MZ')

    local = when_utc.astimezone(tz)
    if local.utcoffset() == when_utc.utcoffset():
        # This box is on UTC: the local half would be the same digits again.
        return out
    zone = _zone_label(local)
    day = '' if local.date() == when_utc.date() else local.strftime('%a ')
    return (out + SEP + day + local.strftime('%H%M')
            + (' ' + zone if zone else ''))


def enrich(text, tz=None):
    """Rewrite the first Z time in `text` as the full house stamp.

    Returns `text` unchanged when nothing in it parses as one, which is the
    common case for the non-time subtitles that reach the same header. Also
    idempotent: its own output no longer matches, so a figure that passes
    through the header twice does not grow a second local time."""
    if not text:
        return text

    def _sub(m):
        month = _month(m.group('mon'))
        if month is None:
            return m.group(0)
        try:
            when = datetime(int(m.group('year')), month, int(m.group('day')),
                            int(m.group('hour')), int(m.group('minute') or 0),
                            tzinfo=timezone.utc)
        except ValueError:                            # 31 February, hour 25
            return m.group(0)
        return format_stamp(when, tz)

    try:
        return _STAMP_RE.sub(_sub, str(text), count=1)
    except Exception:                                         # noqa: BLE001
        return text

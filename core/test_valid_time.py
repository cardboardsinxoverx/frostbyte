"""The valid time on a chart, and who yields when the row is full.

THE PROBLEM THIS PINS.

Every map in the wm family announced its valid time as a bare Zulu stamp --
"25 AUGUST 2026 18:00Z". That is the right clock for the meteorology and an
incomplete answer for the person reading the chart, who wants to know which
day of the week that is and what time it is where they are sitting without
doing the arithmetic. fb_valid_time.enrich rewrites it in place, at the one
seam every one of those products passes through
(weather_maps.draw_glass_map_header).

Making that string half again as long puts it in competition for the header row
it shares, so the second half of this file pins the ORDER OF YIELDING, which is
the whole design decision:

  * the valid time never gives ground -- a trimmed time is one you have to
    guess at, and guessing is the thing the stamp exists to stop;
  * the source chip gives ground first and degrades well by design: it drops
    whole sources off the end and the run that carries the field survives;
  * the byline goes entirely rather than crowd the time -- the emblem in the
    bezel already says whose chart this is;
  * the title shrinks, then ellipsizes, as it always did.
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
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")

import cartopy.crs as ccrs                                    # noqa: E402
import matplotlib.pyplot as plt                               # noqa: E402
import pytest                                                 # noqa: E402

import fb_banner                                              # noqa: E402
import fb_valid_time as vt                                    # noqa: E402
import weather_maps as wm                                     # noqa: E402

CHICAGO = ZoneInfo("America/Chicago")
Z18 = "25 August 2026 18:00Z"          # a Tuesday afternoon, CDT
BUSY_STAMP = "RAP RUN 18Z · HRRR RUN 18Z · RTMA · METAR · NDBC"
LONG_TITLE = ("United States Overview Surface Analysis — MSLP, Temperature "
              "& Winds (GFS/ICON Blend)")


# ---------------------------------------------------------------------------
# The stamp itself
# ---------------------------------------------------------------------------
def test_the_stamp_answers_all_four_questions():
    """Weekday, date, year, Zulu, local time, and WHICH zone that local time
    is -- an unnamed local time is worse than none."""
    assert vt.enrich(Z18, CHICAGO) == "Tue 25 Aug 2026 · 1800Z · 1300 CDT"


def test_the_weekday_belongs_to_the_zulu_date():
    """Z is the authoritative clock, so the leading weekday is the Z one. The
    local half carries its own only when the two dates disagree -- otherwise
    one date on the line would be wrong for half of it."""
    assert (vt.enrich("26 August 2026 00:00Z", CHICAGO)
            == "Wed 26 Aug 2026 · 0000Z · Tue 1900 CDT")


def test_a_utc_box_is_not_told_the_time_twice():
    """On a machine set to UTC the local half is the same digits under a
    second name."""
    assert vt.enrich(Z18, timezone.utc) == "Tue 25 Aug 2026 · 1800Z"


@pytest.mark.parametrize("text", [
    "25 August 2026 18:00Z",     # '%d %B %Y %H:%MZ' -- almost every call site
    "25 Aug 2026 18:00Z",        # '%d %b %Y %H:%MZ'
    "25 August 2026 1800Z",      # no colon
    "25 Aug 2026 18Z",           # '%d %b %Y %HZ'
])
def test_every_shape_the_engines_build_is_read(text):
    assert vt.enrich(text, CHICAGO) == "Tue 25 Aug 2026 · 1800Z · 1300 CDT"


def test_the_words_around_the_time_survive():
    """forecast_maps qualifies the stamp with a word of its own; rewriting the
    time must not eat it."""
    assert (vt.enrich("valid " + Z18, CHICAGO)
            == "valid Tue 25 Aug 2026 · 1800Z · 1300 CDT")
    assert vt.enrich(Z18 + " valid", CHICAGO).endswith("1300 CDT valid")


@pytest.mark.parametrize("text", [
    "HF Band Conditions",              # space_wx hands the header a subtitle
    "FrostByte Space Weather Dashboard",
    "",
    "31 February 2026 12:00Z",         # parses as fields, is not a date
    "25 August 2026 34:00Z",           # nor an hour
])
def test_anything_that_is_not_a_valid_time_is_left_alone(text):
    """The same header takes subtitles that are not times at all. Nothing here
    may invent an instant -- it can only restate one the chart announced."""
    assert vt.enrich(text, CHICAGO) == text


def test_it_does_not_stamp_itself_twice():
    """A figure that passes the header twice must not grow a second local
    time."""
    once = vt.enrich(Z18, CHICAGO)
    assert vt.enrich(once, CHICAGO) == once


def test_a_long_windows_zone_name_is_initialed():
    """Windows says 'Central Daylight Time' where Linux says 'CDT'; the header
    has no room for the sentence."""
    assert vt._zone_label(datetime(2026, 8, 25, 13, tzinfo=CHICAGO)) == "CDT"
    verbose = type("Verbose", (), {
        "strftime": lambda self, fmt: "Central Daylight Time"})()
    assert vt._zone_label(verbose) == "CDT"


# ---------------------------------------------------------------------------
# The header row it has to share
# ---------------------------------------------------------------------------
@pytest.fixture
def chicago_box():
    """Run the header as if this machine were in Chicago, so the expected
    string does not depend on where the suite runs."""
    was = os.environ.get("TZ")
    os.environ["TZ"] = "America/Chicago"
    time.tzset()
    try:
        yield
    finally:
        if was is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = was
        time.tzset()


def header(figwidth, figheight=None, title=LONG_TITLE, stamp=BUSY_STAMP,
           lite=False):
    """Draw one real map header and return its texts as
    (x0, x1, y0, y1, text-object), left to right, in figure fractions."""
    fig = plt.figure(figsize=(figwidth, figheight or figwidth * 0.62))
    ax = fig.add_axes([0.06, 0.16, 0.88, 0.75],
                      projection=ccrs.PlateCarree())
    ax.set_extent([-105, -85, 28, 42])
    was_lite, fb_banner.LITE = fb_banner.LITE, lite
    try:
        fb_banner.set_stamp(stamp)
        wm.draw_glass_map_header(fig, title, Z18, 0.06, 0.88, ax=ax)
        fig.canvas.draw()
        r = fig.canvas.get_renderer()
        inv = fig.transFigure.inverted()
        out = []
        for t in fig.texts:
            bb = t.get_window_extent(renderer=r)
            out.append((inv.transform((bb.x0, 0))[0],
                        inv.transform((bb.x1, 0))[0],
                        inv.transform((0, bb.y0))[1],
                        inv.transform((0, bb.y1))[1], t))
        return sorted(out, key=lambda e: (e[0], e[1]))
    finally:
        fb_banner.LITE = was_lite
        plt.close(fig)


def _find(texts, needle):
    hits = [t for t in texts if needle in t[-1].get_text()]
    assert hits, f"{needle!r} is not on the header: " \
                 f"{[t[-1].get_text() for t in texts]}"
    return hits[0]


def test_the_header_carries_the_full_stamp(chicago_box):
    """The integration: a product hands the header the Z time it always did,
    and the chart comes out with the whole thing."""
    assert (_find(header(18), "1800Z")[-1].get_text()
            == "TUE 25 AUG 2026 · 1800Z · 1300 CDT")


@pytest.mark.parametrize("figwidth", [18, 12, 9, 7, 6, 5])
def test_the_valid_time_is_never_what_gets_trimmed(chicago_box, figwidth):
    """The chip's source list is the thing that gives -- it is built to lose
    its tail and keep the run that carries the field."""
    t = _find(header(figwidth), "1800Z")[-1]
    assert "…" not in t.get_text(), f"the time was trimmed at {figwidth} in"
    assert t.get_text().endswith("CDT")


@pytest.mark.parametrize("figwidth", [18, 12, 9, 7, 6, 5])
def test_nothing_on_the_sub_bar_prints_through_the_time(chicago_box, figwidth):
    """Whatever else shares the sub-bar at this width, it starts after the
    time ends. Compared row by row: the wrapped title rows live on the bar
    above and are allowed to be as wide as they like."""
    texts = header(figwidth)
    _x0, x1, y0, y1, _t = _find(texts, "1800Z")
    for a0, _a1, b0, b1, other in texts:
        if other.get_text().startswith("TUE 25 AUG"):
            continue                                   # the time itself
        if b1 <= y0 or b0 >= y1:
            continue                                   # a different row
        assert a0 >= x1 - 1e-6, \
            f"{other.get_text()!r} overlaps the valid time at {figwidth} in"


def test_the_credit_stands_down_before_the_time_does(chicago_box):
    """A wide product keeps both; a narrow one keeps the time. The byline is a
    credit, the valid time is information."""
    assert any("created by" in t[-1].get_text() for t in header(18))
    assert not any("created by" in t[-1].get_text() for t in header(7))


@pytest.mark.parametrize("figwidth", [18, 14, 12, 9, 7])
def test_the_lite_title_never_runs_under_the_longer_stamp(chicago_box,
                                                          figwidth):
    """The in-app header (the Mesoanalysis tab's) puts the title and the stamp
    on ONE row, so a stamp half again as long is exactly where this collides.
    The stamp shrinks to its floor, then the title shrinks, then it trims."""
    # FROSTBYTE is the header's second row (2026-09-19) and was never in this
    # collision; what shares the FIRST row is the title and the stamp.
    texts = [t for t in header(figwidth, lite=True)
             if t[-1].get_text() not in (fb_banner.LITE_BRAND, "FROSTBYTE")]
    assert len(texts) == 2
    (_t0, t1, *_a), (s0, _s1, *_b) = texts
    assert t1 <= s0, f"title overruns the stamp at {figwidth} in"


def test_the_legacy_gel_bar_drops_its_byline_too(chicago_box):
    """FB_BANNER_THEME=0's stacked layout shares one row between the valid
    time and the byline. Same call as the banner's: the credit goes."""
    was, wm.BANNER_THEME = wm.BANNER_THEME, False
    try:
        texts = header(7, title="Analysis " * 12)
        assert any("1800Z" in t[-1].get_text() for t in texts)
        assert not any("created by" in t[-1].get_text() for t in texts)
    finally:
        wm.BANNER_THEME = was

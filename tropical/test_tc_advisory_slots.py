"""test_tc_advisory_slots.py — which NHC/CPHC bulletin a storm's products quote.

NHC and CPHC rotate each basin's advisory text through five fixed product slots, and a
slot keeps serving its last bulletin until a new storm claims it. That makes a storm's
DEAD page outlive it: on 3 Sep 2026 Hurricane Lowell (EP122026) had a live advisory 29
in one slot while the last bulletin NHC issued before handing it to CPHC — advisory 11,
30 Aug — still sat in another. The fetcher took the first slot that carried the storm id,
so every Lowell product quoted the dead bulletin for four days: title, footer byline,
valid time, the cone's staleness gate, and the a-deck reconcile oracle (which, pinned to
a cycle four days stale, silently passed everything it was supposed to catch).

The handoff also breaks the shortcut of reading the region off the ATCF id. A storm keeps
its 'EP' number for life when it crosses 140W, but CPHC Honolulu takes over issuing for
it — so an EP id can be served from the CP slots, credited to Honolulu, and stamped in
Hawaii time. These tests pin all three: freshest-slot-wins, both offices scanned, and the
byline/zone read off the bulletin instead of guessed from the prefix.

No network: the slot sweep is driven through a fake requests.Session.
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

import pytest

import tropical_epac as E


# --- bulletin fixtures ------------------------------------------------------------
# Trimmed to the header block the parsers actually read.

def _tcp(name, cls, num, office, when, sid="EP122026", extra=""):
    house = ("Central Pacific Hurricane Center Honolulu HI" if office == "CPHC"
             else "National Hurricane Center Miami FL")
    issued = ("Issued by NWS National Hurricane Center Miami FL\n"
              if office == "CPHC" else "")
    return (f"<html><body><pre>\nBULLETIN\n{cls} {name} Advisory Number  {num}\n"
            f"NWS {house}   {sid}\n{issued}{when}\n{extra}</pre></body></html>")


# Lowell as NHC left it: the last E-Pac bulletin before the 140W handoff.
LOWELL_OLD = _tcp("Lowell", "Tropical Storm", "11", "NHC", "1100 PM HST Sat Aug 29 2026")
# Lowell as CPHC now issues it, four days and eighteen advisories later.
LOWELL_NOW = _tcp("Lowell", "Hurricane", "29", "CPHC", "500 AM HST Thu Sep 03 2026")
# An unrelated storm parked in another slot -- must never match.
OTHER = _tcp("Karina", "Hurricane", "29", "NHC", "500 AM HST Thu Sep 03 2026",
             sid="EP112026")


class _Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status


class _FakeSession:
    """Stands in for requests.Session, serving a fixed slot -> page map."""

    def __init__(self, pages):
        self.pages, self.headers, self.asked = pages, {}, []

    def update(self, _):            # headers.update(...)
        pass

    def get(self, url, timeout=None):
        slot = re.search(r'/text/([A-Z0-9]+)\.shtml', url).group(1)
        self.asked.append(slot)
        page = self.pages.get(slot)
        return _Resp(page, 200) if page is not None else _Resp("Not Found", 404)


@pytest.fixture
def slots(monkeypatch):
    """Install a fake slot map and clear the fetch memo around each test."""
    holder = {}

    def _install(pages):
        sess = _FakeSession(pages)
        sess.headers = sess
        monkeypatch.setattr(E.requests, "Session", lambda: sess)
        holder["sess"] = sess
        return sess

    E._NHC_TEXT_MEMO.clear()
    yield _install
    E._NHC_TEXT_MEMO.clear()


# --- the advisory number is the freshness key -------------------------------------

@pytest.mark.parametrize("text, want", [
    ("Hurricane Lowell Advisory Number  29\nNWS Central Pacific", (29, "")),
    ("Tropical Storm Foo Advisory Number  11\nNWS National", (11, "")),
    ("Tropical Storm Foo Intermediate Advisory Number  11A\nNWS National", (11, "A")),
    ("Special Advisory Number  7B\nNWS National", (7, "B")),
    ("a page with no advisory on it at all", (-1, "")),
])
def test_adv_sort_key_reads_the_number(text, want):
    assert E._adv_sort_key(text) == want


def test_adv_sort_key_does_not_swallow_the_NWS_line():
    """'ADVISORY NUMBER 11\\nNWS ...' must not parse as advisory '11N'.

    Allowing space between the number and its intermediate letter picks up the 'N' of the
    NWS line that follows every plain number -- which would sort a real intermediate 11A
    BEHIND its own parent advisory, exactly inverting the order these keys exist to give.
    """
    plain = E._adv_sort_key("Advisory Number  11\nNWS National Hurricane Center")
    inter = E._adv_sort_key("Intermediate Advisory Number  11A\nNWS National Hurricane Center")
    nxt = E._adv_sort_key("Advisory Number  12\nNWS National Hurricane Center")
    assert plain == (11, "")
    assert plain < inter < nxt


# --- the slot sweep ---------------------------------------------------------------

def test_freshest_slot_wins_not_the_first(slots):
    """The Lowell bug: a dead advisory 11 sits in a lower-numbered slot than the live 29."""
    slots({"MIATCPEP2": LOWELL_OLD, "MIATCPEP4": LOWELL_NOW, "MIATCPEP1": OTHER})
    got = E.parse_nhc_tcp(E.fetch_nhc_tcp("EP122026"))
    assert got["adv_nr"] == "29"


def test_every_slot_is_swept_even_after_a_match(slots):
    """Stopping at the first hit is what froze Lowell; the sweep must not short-circuit."""
    sess = slots({"MIATCPEP2": LOWELL_OLD, "MIATCPEP4": LOWELL_NOW})
    E.fetch_nhc_tcp("EP122026")
    assert sess.asked.index("MIATCPEP2") < sess.asked.index("MIATCPEP4")
    assert len([s for s in sess.asked if s.startswith("MIATCPEP")]) == 5


def test_an_EP_storm_also_scans_the_CP_office(slots):
    """Past 140W a storm keeps its EP id but CPHC issues for it under HFO...CP slots."""
    sess = slots({"HFOTCPCP4": LOWELL_NOW})
    got = E.parse_nhc_tcp(E.fetch_nhc_tcp("EP122026"))
    assert got["adv_nr"] == "29"
    assert any(s.startswith("HFOTCPCP") for s in sess.asked)


def test_a_slot_serving_another_storm_never_matches(slots):
    slots({"MIATCPEP1": OTHER, "MIATCPEP2": LOWELL_OLD})
    assert E.parse_nhc_tcp(E.fetch_nhc_tcp("EP122026"))["adv_nr"] == "11"


def test_no_slot_serving_this_storm_returns_None(slots):
    slots({"MIATCPEP1": OTHER})
    assert E.fetch_nhc_tcp("EP122026") is None


def test_a_JTWC_basin_is_not_asked_for_at_all(slots):
    """WPac is JTWC's; NHC has no product slot for it, so no request should go out."""
    sess = slots({"MIATCPEP4": LOWELL_NOW})
    assert E.fetch_nhc_tcp("WP092026") is None
    assert sess.asked == []


def test_the_sweep_is_memoized_per_storm_and_kind(slots):
    sess = slots({"MIATCPEP4": LOWELL_NOW})
    E.fetch_nhc_tcp("EP122026")
    first = len(sess.asked)
    E.fetch_nhc_tcp("EP122026")
    assert len(sess.asked) == first, "second call re-swept instead of using the memo"
    E.fetch_nhc_tcm("EP122026")
    assert len(sess.asked) > first, "TCM must not be served the TCP's memo entry"


def test_a_dead_slot_does_not_hide_a_live_one(slots):
    """A 404 or a raising slot is skipped, not treated as the end of the sweep."""
    class _Boom(_FakeSession):
        def get(self, url, timeout=None):
            if "EP3" in url:
                raise OSError("connection reset")
            return super().get(url, timeout)

    sess = _Boom({"MIATCPEP2": LOWELL_OLD, "MIATCPEP4": LOWELL_NOW})
    sess.headers = sess
    E._NHC_TEXT_MEMO.clear()
    E.requests.Session = lambda: sess
    try:
        assert E.parse_nhc_tcp(E.fetch_nhc_tcp("EP122026"))["adv_nr"] == "29"
    finally:
        E._NHC_TEXT_MEMO.clear()


# --- who issued it, and in whose time zone ----------------------------------------

def test_the_bulletin_names_its_own_office(slots):
    slots({"MIATCPEP4": LOWELL_NOW})
    pub = E.parse_nhc_tcp(E.fetch_nhc_tcp("EP122026"))
    assert pub["office"] == "CPHC"
    assert E._advisory_office("EP122026", pub) == "CPHC"
    assert E._OFFICE_AGENCY["CPHC"] == "NWS CPHC HONOLULU"


def test_the_backup_issuer_does_not_steal_the_byline(slots):
    """When CPHC is down NHC issues FOR them, adding a second office line to the bulletin.

    The responsible office is still CPHC -- the first line, not the typist's."""
    slots({"MIATCPEP4": LOWELL_NOW})
    assert "Issued by NWS National Hurricane Center" in LOWELL_NOW
    assert E.parse_nhc_tcp(E.fetch_nhc_tcp("EP122026"))["office"] == "CPHC"


def test_an_NHC_bulletin_stays_NHC(slots):
    slots({"MIATCPEP2": LOWELL_OLD})
    assert E.parse_nhc_tcp(E.fetch_nhc_tcp("EP122026"))["office"] == "NHC"


@pytest.mark.parametrize("sid, want", [("CP012026", "CPHC"), ("EP122026", "NHC"),
                                       ("AL052026", "NHC")])
def test_office_falls_back_to_the_prefix_with_no_bulletin(sid, want):
    assert E._advisory_office(sid, None) == want


def test_valid_string_quotes_the_bulletins_own_zone():
    from datetime import datetime, timezone
    t = datetime(2026, 9, 3, 15, 0, tzinfo=timezone.utc)
    # Lowell's advisory is stamped HST; the 'EP' prefix would have guessed Pacific time.
    assert E._advisory_valid_str(t, "EP122026", tz_abbr="HST").startswith("5:00 AM HST")
    assert E._advisory_valid_str(t, "EP122026").startswith("8:00 AM PDT")


def test_a_stamped_zone_is_never_re_derived_through_DST():
    """NHC stamps a storm off western Mexico 'MST' year-round -- Mexico dropped DST in 2022.

    Routing that abbreviation through a zone NAME (America/Denver) relabels it 'MDT' on a
    September date and contradicts the bulletin the product is quoting."""
    from datetime import datetime, timezone
    t = datetime(2026, 9, 3, 15, 0, tzinfo=timezone.utc)
    out = E._advisory_valid_str(t, "EP132026", tz_abbr="MST")
    assert "MST" in out and "MDT" not in out
    assert out.startswith("8:00 AM MST")


def test_a_zulu_stamped_advisory_shows_plain_UTC():
    from datetime import datetime, timezone
    t = datetime(2026, 9, 3, 15, 0, tzinfo=timezone.utc)
    assert E._advisory_valid_str(t, "AL052026", tz_abbr="Z") == "1500 UTC Thu Sep 03 2026"


def test_no_advisory_time_renders_nothing():
    assert E._advisory_valid_str(None, "EP122026") == ""


# --- OFCL vs OFCI: which official line a product draws ----------------------------
#
# The same class of bug one layer down. NHC's a-deck carries the official forecast twice:
# OFCL is what the advisory just published, OFCI is that forecast INTERPOLATED -- the
# previous cycle's OFCL shifted onto this synoptic hour and nudged to the current
# intensity, carried so the consensus aids have an official member to average. Pooling
# them and keeping whichever came first in the file handed OFCI every tau past 12 h, and
# the storm globe drew a six-hour-old forecast under the current advisory's name: Lowell
# came out a Cat 2 on day 5 where advisory 29 said Cat 3.

import tc_discussion as D


def _rows(tech, cycle, points):
    return [{"tech": tech, "cycle": cycle, "tau": tau, "lat": lat, "lon": lon,
             "vmax": v, "rad": 34, "quads": [0, 0, 0, 0]}
            for tau, lat, lon, v in points]


CYCLE = "2026090312"
# Lowell, advisory 29: holds Cat 4, eases to 100 kt (Cat 3) at day 5.
OFCL_PTS = [(0, 13.4, -156.7, 120), (72, 15.1, -163.2, 120),
            (96, 17.6, -162.9, 115), (120, 22.7, -162.0, 100)]
# The interpolated aid: a touch weaker and short of it -- 93 kt is a Cat 2.
OFCI_PTS = [(0, 13.4, -156.7, 120), (72, 15.1, -163.6, 115),
            (96, 17.5, -163.6, 108), (120, 21.4, -162.9, 93)]


def test_the_published_forecast_beats_the_interpolated_aid():
    """OFCI is listed FIRST in the real a-deck, so file order must not decide this."""
    deck = _rows("OFCI", CYCLE, OFCI_PTS) + _rows("OFCL", CYCLE, OFCL_PTS)
    got = {p["tau_h"]: p["vmax_kt"] for p in D.official_forecast(deck, CYCLE)}
    assert got[120] == 100, "day 5 came from OFCI -- the globe would say Cat 2"
    assert [got[t] for t in (0, 72, 96, 120)] == [120, 120, 115, 100]


def test_the_whole_track_comes_from_one_tech():
    """Never splice the two: a track half-published, half-interpolated is neither."""
    deck = _rows("OFCI", CYCLE, OFCI_PTS) + _rows("OFCL", CYCLE, OFCL_PTS)
    lons = {p["tau_h"]: round(p["lon"], 1) for p in D.official_forecast(deck, CYCLE)}
    assert lons[72] == -163.2 and lons[120] == -162.0, "positions mixed OFCI into OFCL"


def test_OFCI_still_carries_the_gap_after_a_synoptic_hour():
    """Right after 12Z the aids land before the official forecast does; OFCI is then
    the best official line available and must not be discarded."""
    deck = _rows("OFCI", CYCLE, OFCI_PTS)
    got = {p["tau_h"]: p["vmax_kt"] for p in D.official_forecast(deck, CYCLE)}
    assert got[120] == 93, "OFCI fallback lost -- an OFCL-less cycle draws no forecast"


def test_the_day_five_category_is_the_advisorys():
    deck = _rows("OFCI", CYCLE, OFCI_PTS) + _rows("OFCL", CYCLE, OFCL_PTS)
    day5 = D.official_forecast(deck, CYCLE)[-1]
    assert "3" in day5["category"], f"day 5 read {day5['category']!r}, not the advisory's Cat 3"

#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
test_storm_globe — the worldwide tropical picker, payload and viewer.

Two halves, tested the way the rest of the web work is tested (see
test_meso_global's header on tripwires and test_track_web's on the node
harness):

  * PYTHON  — the geometry fb_storm_globe puts on the wire. Every fetch is
              stubbed, because what is being checked is the SHAPE the map
              gets, not whether NHC's server was up when the suite ran. The
              parts that talk to the network are exercised against captured
              deck text instead.
  * VIEWER  — the emitted page run under gui_web/fb_headless.js, censused on
              what it actually drew. A layer switch is only real if the
              context ops change, which is the same standard the jet block's
              artist census holds the charts to: a run can exit clean and
              still have drawn nothing.

The one rule this file is most concerned with: NOTHING here may change what
a mesoanalysis payload does. The storm layers ride the SAME viewer, and the
last section pins that a field page is drawn exactly as before.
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
import json
import os
import shutil
import subprocess

import pytest

import fb_meso_web
import fb_storm_globe as G

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


# ---------------------------------------------------------------------------
# Fixtures: real ATCF text, small enough to read
# ---------------------------------------------------------------------------
def _bdeck():
    """A best track with the wind-radii repeats a real b-deck carries: three
    rows per fix, one per threshold, identical position and intensity."""
    rows = []
    for h, (lat, lon, vmax) in enumerate([
            (150, 600, 45), (155, 610, 60), (162, 622, 80), (170, 634, 95)]):
        for rad, quads in ((34, (120, 100, 80, 90)),
                           (50, (60, 50, 40, 45)),
                           (64, (30, 25, 0, 20))):
            rows.append(
                "AL, 05, 20260828{:02d}, , BEST,   0, {}N, {}W, {}, 970, HU, "
                "{:2d}, NEQ, {:4d}, {:4d}, {:4d}, {:4d}, 1010, 200, 25, 0, 0, "
                "L, 0, , 0, 0".format(
                    h * 6, lat, lon, vmax, rad, *quads))
    return "\n".join(rows)


def _adeck(hours_old=3):
    """An a-deck cycle with an official track, two deterministic aids, a
    consensus and a four-member ensemble.

    The cycle is stamped relative to NOW rather than frozen, because the
    builder withholds a forecast older than two warning cycles (see the
    Dolly section) -- a hardcoded 2026-08-28 date made every one of these
    fixtures a stale forecast the moment the suite outlived it.
    """
    from datetime import datetime, timedelta, timezone
    cyc = (datetime.now(timezone.utc)
           - timedelta(hours=hours_old)).strftime("%Y%m%d%H")
    rows = []
    for tau, lat, lon, vmax in ((0, 170, 634, 95), (12, 178, 648, 100),
                                (24, 186, 663, 105), (48, 203, 690, 95)):
        # A real OFCL row carries the forecast WIND FIELD too: 34/50/64 kt
        # quadrant radii past the stable prefix. The envelope is built from
        # them, so a fixture without them exercises only the fallback.
        rows.append("AL, 05, {}, 03, OFCL, {:3d}, {}N, {}W, {}, 960, HU, "
                    "34, NEQ, {:4d}, {:4d}, {:4d}, {:4d}, 1010, 200, 25"
                    .format(cyc, tau, lat, lon, vmax,
                            90 - tau // 2, 150 - tau // 2,
                            70 - tau // 3, 110 - tau // 3))
        for tech, dlat in (("AVNO", 2), ("EMX", -3), ("TVCN", 0),
                           ("AP01", 5), ("AP02", -5), ("AP03", 8),
                           ("AC00", 1)):
            rows.append(
                "AL, 05, {}, 03, {}, {:3d}, {}N, {}W, {}, 960, HU"
                .format(cyc, tech, tau, lat + dlat, lon, vmax))
    # CARQ is the analysis, not a forecast -- it must not become a "member"
    rows.append("AL, 05, {}, 03, CARQ,   0, 170N, 634W, 95, 960, HU".format(cyc))
    return "\n".join(rows)


@pytest.fixture
def stubbed(monkeypatch):
    """fb_storm_globe with every network call answered from the fixtures."""
    import tc_discussion as td
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: _bdeck())
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: _adeck())
    monkeypatch.setattr(td, "spliced_adeck", lambda sid: (None, None, None))
    monkeypatch.setattr(G, "_nhc_cone", lambda sid, adv="": ([], None))
    monkeypatch.setattr(G, "_jtwc_forecast", lambda sid, basin: ([], None))
    return G


def _sys(sid="AL052026", basin="AL", invest=False):
    return {"id": sid, "name": "TEST", "agency": "NHC", "basin": basin,
            "cls": "HU", "lat": None, "lon": None, "vmax": None, "mslp": None,
            "mdir": None, "mkt": None, "adv": "", "invest": invest}


# ---------------------------------------------------------------------------
# The wire: geometry, not pictures
# ---------------------------------------------------------------------------
def test_the_best_track_collapses_the_wind_radii_repeats(stubbed):
    """A b-deck carries one row per threshold. Drawn raw, a mature hurricane's
    track is three coincident polylines and its casing goes three times as
    dark; the fix count must be the number of FIXES."""
    st = _sys()
    G.storm_layers(st)
    assert len(st["hist"]) == 4, st["hist"]
    assert [p[2] for p in st["hist"]] == [45, 60, 80, 95]


def test_the_track_carries_its_intensity_for_coloring(stubbed):
    """Each history point is [lon, lat, vmax] -- the viewer colors the segment
    by the intensity the storm HAD there, which is the reason to draw a track
    rather than describe one."""
    st = _sys()
    G.storm_layers(st)
    for lon, lat, vmax in st["hist"]:
        assert -180 <= lon <= 180 and -90 <= lat <= 90
        assert vmax is None or 0 < vmax < 200


def test_wind_radii_come_off_the_latest_fix_only(stubbed):
    """All three thresholds, from the newest fix, with an unanalyzed quadrant
    absent rather than zero (tc_discussion._col's rule)."""
    st = _sys()
    G.storm_layers(st)
    assert sorted(st["radii"]) == ["34", "50", "64"]
    assert st["radii"]["34"] == [120, 100, 80, 90]
    # the 64 kt SW quadrant is padded 0 in the fixture: "not measured"
    assert st["radii"]["64"][2] is None


def test_the_storm_reports_which_way_it_is_going(stubbed):
    """meso_globe's hover line has read st.mdir / st.mkt since it was
    written and nothing ever set them, so every system on the globe gave its
    position and its intensity and stayed silent about its motion — the one
    thing a track is watched FOR.

    Derived the way a forecaster derives it: bearing and rate between the
    last two analyzed fixes. The fixture runs north and west at six-hourly
    steps, so the answer is a northwesterly heading at a plausible rate."""
    st = _sys()
    G.storm_layers(st)
    assert st["mdir"] in ("NW", "WNW", "NNW"), st["mdir"]
    assert 8 < st["mkt"] < 25, st["mkt"]
    assert 270 < st["mdeg"] < 340, st["mdeg"]


def test_a_gap_in_the_deck_reports_no_motion_rather_than_a_stale_one(stubbed,
                                                                    monkeypatch):
    """Two fixes a day apart average away the very thing the reader wants
    (which way it is going NOW). Better to say nothing than to publish a
    number that looks current and is not."""
    rows = _bdeck().splitlines()
    # keep the first fix's rows and the last fix's rows: 18 h apart
    keep = [r for r in rows if "2026082800" in r or "2026082818" in r]
    import tc_discussion as td
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: "\n".join(keep))
    st = _sys()
    G.storm_layers(st)
    assert st.get("mdir") is None and st.get("mkt") is None, (
        "an 18-hour gap was reported as present motion: %r"
        % ({k: st.get(k) for k in ("mdir", "mkt")},))


def test_every_forecast_point_carries_the_wind_field_forecast_for_it(stubbed):
    """The cone says where the centre might go; it says nothing about how
    big the storm will be, and two systems can share a cone while putting
    damaging wind over quite different amounts of water. NHC forecasts the
    radii tau by tau, so each forecast point carries its own."""
    st = _sys()
    G.storm_layers(st)
    assert st["fcst"], "no forecast to hang a wind field on"
    withr = [p for p in st["fcst"] if p["radii"]]
    assert withr, "not one forecast point carried radii"
    for p in withr:
        assert sorted(p["radii"]) == ["34"], (
            "the fixture publishes only the 34 kt row: %r" % (p["radii"],))
        assert len(p["radii"]["34"]) == 4, p["radii"]
        assert any(p["radii"]["34"]), "an all-zero quadrant set is not a field"
    # ...and the wind field SHRINKS along this fixture's track, which is the
    # whole reason to draw it per tau rather than once at the current fix.
    first, last = withr[0]["radii"]["34"], withr[-1]["radii"]["34"]
    assert sum(last) < sum(first), (first, last)


def test_the_feed_position_is_backfilled_from_the_deck(stubbed):
    """A system the feeds gave no position (a fresh invest, or a tcweb entry
    mid-update) still lands on the map if its b-deck has a fix."""
    st = _sys()
    G.storm_layers(st)
    assert st["lat"] == 17.0 and st["lon"] == -63.4
    assert st["vmax"] == 95


def test_carq_is_not_a_guidance_member(stubbed):
    """CARQ is where the storm IS at the cycle. Counting it as a forecast puts
    a one-point 'member' on every storm and inflates the spread."""
    st = _sys()
    G.storm_layers(st)
    assert "CARQ" not in [m["tech"] for m in st["members"]]


def test_members_are_classified_structurally_not_by_whitelist(stubbed):
    """The bug this rule replaced: a whitelist of model names drew NOTHING for
    a West Pacific typhoon whose public deck carried only ensembles. Members
    are recognized by ATCF's trailing-digits convention instead."""
    st = _sys()
    G.storm_layers(st)
    kinds = {m["tech"]: m["kind"] for m in st["members"]}
    assert kinds["AP01"] == "ens" and kinds["AC00"] == "ens"
    assert kinds["AVNO"] == "det" and kinds["EMX"] == "det"
    assert kinds["TVCN"] == "cons"
    assert "OFCL" not in kinds, "the official track is not one of its own aids"


def test_a_three_letter_nest_stays_deterministic():
    """COAMPS-TC's CHP2..CHP7 nests end in a digit and are NOT ensembles."""
    assert G._tech_kind("CHP2") == "det"
    assert G._tech_kind("AP07") == "ens"


def test_the_official_forecast_rides_the_wire_in_taus(stubbed):
    st = _sys()
    G.storm_layers(st)
    assert [p["tau"] for p in st["fcst"]] == [0, 12, 24, 48]
    assert st["fcst"][0]["lat"] == 17.0


def test_a_dateline_crosser_stays_one_continuous_line():
    """ATCF stores East longitude past the dateline as (E - 360). Drawn raw a
    West Pacific track stretches clear across the map -- the same unwrap
    fb_track_web makes, for the same reason."""
    pts = G._unwrap([(178.0, 20.0), (179.5, 21.0), (-179.0, 22.0),
                     (-177.0, 23.0)])
    steps = [abs(pts[i + 1][0] - pts[i][0]) for i in range(len(pts) - 1)]
    assert max(steps) < 180, pts
    assert max(p[0] for p in pts) > 180


# ---------------------------------------------------------------------------
# Stale forecasts: the Dolly bug
# ---------------------------------------------------------------------------
def _aged_adeck(hours_old, lat=15.6, lon=-48.5):
    """An a-deck whose only OFCL cycle is `hours_old` hours behind now."""
    from datetime import datetime, timedelta, timezone
    cyc = (datetime.now(timezone.utc)
           - timedelta(hours=hours_old)).strftime("%Y%m%d%H")
    rows = []
    for tau in (0, 12, 24, 36):
        for tech in ("OFCL", "AVNO", "EMX", "AP01"):
            rows.append("AL, 04, {}, 03, {}, {:3d}, {}N, {}W, 35, 1008, LO"
                        .format(cyc, tech, tau,
                                int(round((lat + tau * 0.05) * 10)),
                                int(round(abs(lon - tau * 0.35) * 10))))
    return "\n".join(rows)


def test_a_forecast_the_agency_stopped_issuing_is_not_drawn(monkeypatch):
    """THE DOLLY BUG, live on 2026-08-30. NHC had stopped advising AL042026
    -- a remnant low the NRL feed still carried -- so the newest OFCL in its
    a-deck was the FINAL advisory and <sid>_5day_latest.zip was the last
    cone ever drawn for it. Both were served as current: a forecast track
    and a cone eleven degrees of longitude behind a storm that had gone on
    without them, with nothing in the payload saying they were old.

    A warning cycle is six hours. Past two of them a forecast is history,
    and a map that draws history as a forecast is worse than one that draws
    neither."""
    import tc_discussion as td
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: _bdeck())
    monkeypatch.setattr(td, "spliced_adeck", lambda sid: (None, None, None))
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: _aged_adeck(45))
    monkeypatch.setattr(G, "_jtwc_forecast", lambda sid, basin: ([], None))
    cone_asked = []
    monkeypatch.setattr(G, "_nhc_cone",
                        lambda sid, adv="": cone_asked.append(sid) or ([], None))
    st = _sys("AL042026", "AL")
    G.storm_layers(st)
    assert st["fcst"] == [], "a 45-hour-old forecast was drawn as current"
    assert st["cone"] == [], "a cone was drawn with no forecast under it"
    assert not cone_asked, ("the last-published cone was fetched anyway; "
                            "_5day_latest never expires")
    why = st.get("no_fcst", "")
    assert "last forecast" in why and " h ago" in why, why


def test_a_current_forecast_is_still_drawn(monkeypatch):
    """The gate has to let the ordinary case through untouched."""
    import tc_discussion as td
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: _bdeck())
    monkeypatch.setattr(td, "spliced_adeck", lambda sid: (None, None, None))
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: _aged_adeck(3, 17.0, -63.4))
    monkeypatch.setattr(G, "_nhc_cone", lambda sid, adv="": ([], None))
    st = _sys("AL042026", "AL")
    G.storm_layers(st)
    assert len(st["fcst"]) >= 3, st["fcst"]
    assert st["cone"], "a current forecast got no cone"
    assert "no_fcst" not in st


def test_a_forecast_that_starts_somewhere_else_is_not_drawn(monkeypatch):
    """The geometric backstop, for what the clock cannot catch: a deck can
    post a fresh cycle whose OFCL still begins at the last analyzed
    position. Whatever the header says, a forecast whose hour-0 is nowhere
    near the storm is not describing this storm's future -- and that is the
    shape the bug actually took on screen."""
    import tc_discussion as td
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: _bdeck())
    monkeypatch.setattr(td, "spliced_adeck", lambda sid: (None, None, None))
    # fresh cycle, but anchored 11 degrees of longitude east of the fix
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: _aged_adeck(2, 15.6, -48.5))
    monkeypatch.setattr(G, "_nhc_cone", lambda sid, adv="": ([], None))
    st = _sys("AL042026", "AL")
    G.storm_layers(st)          # the b-deck puts the storm at 17.0N 63.4W
    assert st["fcst"] == [], "a detached forecast was drawn"
    assert "nm from the current fix" in st.get("no_fcst", ""), st.get("no_fcst")


# ---------------------------------------------------------------------------
# The OFCI gap: between a synoptic hour and its OFCL
# ---------------------------------------------------------------------------
def _gap_cycles():
    from datetime import datetime, timedelta, timezone
    old = (datetime.now(timezone.utc).replace(minute=0, second=0,
                                              microsecond=0)
           - timedelta(hours=8))
    return old, old + timedelta(hours=6)


def _ofcl_pos(tau):
    """The fixture OFCL's position at `tau` h: 20.0N 150.0W, running
    north-northwest at a steady clip."""
    return 20.0 + tau * 0.1, -(150.0 + tau * 0.2)


def _gap_adeck(with_ofcl=True):
    """What the a-deck holds from ~H+1 to ~H+3 after a synoptic hour: the
    previous cycle's OFCL, with NHC's radii out to 120 h, and the new
    cycle's OFCI only, which is that forecast re-interpolated one step on
    and carries radii only to 72 h (blank rows past it, as the real deck
    has them)."""
    old, new = _gap_cycles()
    rows = []

    def row(cyc, tech, tau, lat, lon, q):
        rows.append("EP, 17, {}, 03, {}, {:3d}, {}N, {}W, 90, 960, HU, "
                    "34, NEQ, {:4d}, {:4d}, {:4d}, {:4d}, 1010, 200, 25"
                    .format(cyc.strftime("%Y%m%d%H"), tech, tau,
                            int(round(lat * 10)), int(round(-lon * 10)),
                            *q))
    taus = (0, 12, 24, 36, 48, 60, 72, 96, 120)
    if with_ofcl:
        for tau in taus:
            row(old, "OFCL", tau, *_ofcl_pos(tau), (100, 100, 100, 100))
    for tau in taus:
        # the old forecast shifted six hours on, and a tail it cannot fill
        lat, lon = _ofcl_pos(min(tau + 6, 120))
        row(new, "OFCI", tau, lat, lon,
            (90, 90, 90, 90) if tau <= 72 else (0, 0, 0, 0))
    return "\n".join(rows)


def _gap_bdeck():
    """The analysis at the new synoptic hour, where the OFCL put the storm
    for it."""
    _old, new = _gap_cycles()
    lat, lon = _ofcl_pos(6)
    return "\n".join(
        "EP, 17, {}, , BEST,   0, {}N, {}W, 90, 960, HU, {:2d}, NEQ, "
        "{:4d}, {:4d}, {:4d}, {:4d}, 1010, 200, 25, 0, 0, E, 0, , 0, 0"
        .format(new.strftime("%Y%m%d%H"), int(round(lat * 10)),
                int(round(-lon * 10)), rad, *q)
        for rad, q in ((34, (80, 70, 60, 50)), (50, (40, 35, 30, 25))))


def test_an_ofci_only_cycle_does_not_replace_the_ofcl_in_effect():
    """POLO and NOLO, 2026-09-29 12-15Z. The 12Z cycle held OFCI and no
    OFCL, and the globe drew the OFCI: POLO's line stopped on the left wall
    of NHC's cone two degrees short of its tip, and NOLO's day-4 and day-5
    points lost their rings (OFCI carries radii only to 72 h). At 15Z OFCL
    landed and both came back, so every six hours they came and went. The
    forecast in effect is the older cycle's OFCL, the one the cone is."""
    import tc_discussion as td
    old, _new = _gap_cycles()
    rows = td.parse_atcf(_gap_adeck())
    pts, cyc = G._forecast_track(rows)
    assert cyc == old, "the OFCI-only cycle stood in for the OFCL in effect"
    assert [p["tau_h"] for p in pts][-2:] == [96, 120]
    radii = G._ofcl_radii(rows, cyc, 34)
    assert radii.get(96) and radii.get(120), "day 4-5 wind field missing"


def test_ofci_is_still_the_last_resort():
    """A deck with no OFCL in reach still draws its OFCI rather than no
    official line at all."""
    import tc_discussion as td
    _old, new = _gap_cycles()
    pts, cyc = G._forecast_track(td.parse_atcf(_gap_adeck(with_ofcl=False)))
    assert cyc == new and len(pts) >= 2


def test_the_gap_draws_the_ofcl_from_the_fix_with_its_whole_wind_field(
        monkeypatch):
    """End to end through storm_layers: the line is the OFCL's, hour 0 sits
    on the newer fix with the ANALYZED wind field there (not the OFCL's
    six-hour-old hour 0), and every forecast point to 120 h has rings."""
    import tc_discussion as td
    _old, new = _gap_cycles()
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: _gap_bdeck())
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: _gap_adeck())
    monkeypatch.setattr(td, "spliced_adeck", lambda sid: (None, None, None))
    monkeypatch.setattr(G, "_nhc_cone", lambda sid, adv="": ([], None))
    monkeypatch.setattr(G, "_jtwc_forecast", lambda sid, basin: ([], None))
    lat, lon = _ofcl_pos(6)
    st = _sys("EP172026", "EP")
    st.update(lat=lat, lon=lon, vmax=90.0,
              fix_t=new.strftime("%Y-%m-%dT%H:%M:%S.000Z"))
    G.storm_layers(st)
    assert "no_fcst" not in st, st.get("no_fcst")
    taus = [p["tau"] for p in st["fcst"]]
    assert taus == [0, 12, 24, 36, 48, 60, 72, 96, 120], taus
    assert (st["fcst"][0]["lat"], st["fcst"][0]["lon"]) == (lat, lon)
    assert st["fcst"][0]["radii"]["34"] == [80.0, 70.0, 60.0, 50.0]
    assert st["fcst"][0]["radii"]["50"] == [40.0, 35.0, 30.0, 25.0]
    for p in st["fcst"][1:]:
        assert p["radii"].get("34") == [100.0] * 4, p
    assert "r34_hold" not in st, "the envelope held radii NHC forecast"


def test_the_anchor_is_measured_at_the_fixes_own_hour():
    """With the older OFCL drawn through the gap, the fix is six hours
    newer than its hour 0. A storm moving 50 kt is 300 nm from that hour 0
    and would have lost its line for the whole gap; measured where the
    forecast put it for the fix's hour it is on the line. A forecast that
    really is somewhere else is still refused."""
    fc = [{"tau_h": 0, "lat": 30.0, "lon": -70.0},
          {"tau_h": 12, "lat": 36.0, "lon": -60.0}]
    lat, lon = G._track_at(fc, 6)
    assert G._haversine_nm(30.0, -70.0, lat, lon) > G.FORECAST_ANCHOR_NM
    assert G._forecast_is_current(fc, 6.0, lat, lon)[0] is False
    assert G._forecast_is_current(fc, 6.0, lat, lon, lead_h=6.0) == (True, "")
    ok, why = G._forecast_is_current(fc, 6.0, 20.0, -90.0, lead_h=6.0)
    assert not ok and "nm from the current fix" in why


def test_the_anchor_crosses_the_dateline_the_short_way():
    fc = [{"tau_h": 0, "lat": 20.0, "lon": 179.0},
          {"tau_h": 12, "lat": 20.0, "lon": -179.0}]
    lat, lon = G._track_at(fc, 6)
    assert abs(((lon + 180.0) % 360.0) - 180.0) > 179.9, lon


def test_a_stale_plume_is_withheld_and_said_so(monkeypatch):
    """Dolly's models kept running twenty hours after the last advisory, so
    the clock alone let a plume through that started where the storm had
    been the previous evening. The guidance gets both gates the official
    forecast gets."""
    import tc_discussion as td
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: _bdeck())
    monkeypatch.setattr(td, "spliced_adeck", lambda sid: (None, None, None))
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: _aged_adeck(45))
    monkeypatch.setattr(G, "_jtwc_forecast", lambda sid, basin: ([], None))
    monkeypatch.setattr(G, "_nhc_cone", lambda sid, adv="": ([], None))
    st = _sys("AL042026", "AL")
    G.storm_layers(st)
    assert st["members"] == [], "a stale plume was drawn"
    assert st.get("guidance_stale_h"), st


def test_the_distance_gate_measures_real_nautical_miles():
    """One degree of latitude is 60 nm, and the cone radii depend on it."""
    assert 59 < G._haversine_nm(0.0, 0.0, 1.0, 0.0) < 61
    assert 640 < G._haversine_nm(15.0, -48.5, 17.0, -63.4) < 900


# ---------------------------------------------------------------------------
# What the agency wrote
# ---------------------------------------------------------------------------
def test_the_warning_agency_comes_from_the_basin_not_the_feed():
    """THE BUG. `agency` recorded which FEED a system turned up in, and the
    NRL worldwide list carries Atlantic and East Pacific invests as well as
    storms NHC has stopped advising (AL042026 DOLLY, a remnant low). Every
    one of those came back tagged JTWC, so right-clicking a system in the
    Caribbean offered to ask Pearl Harbor about it.

    Warning responsibility is geography, so that is where it is read from."""
    assert G.warning_agency("AL") == "NHC"
    assert G.warning_agency("EP") == "NHC"
    assert G.warning_agency("WP") == "JTWC"
    assert G.warning_agency("IO") == "JTWC"
    assert G.warning_agency("SH") == "JTWC"
    # Honolulu, not Miami: TWOCP is a different office's product
    assert G.warning_agency("CP") == "CPHC"
    # an id we cannot place names nobody rather than the wrong one
    assert G.warning_agency("ZZ") == ""
    assert G.warning_agency(None) == ""


def test_an_atlantic_system_off_the_nrl_feed_is_still_nhcs(monkeypatch):
    """Dolly's exact shape: found only in the NRL list, but an Atlantic
    system all the same. The feed is recorded separately, because "not in
    NHC's active list" is the explanation for a storm with a track and no
    forecast."""
    import tc_discussion as td
    import sat_tcweb
    monkeypatch.setattr(td, "list_active_storms", lambda timeout=20: [])
    monkeypatch.setattr(sat_tcweb, "active_storms", lambda: [
        {"id": "al042026", "name": "dolly", "lat": 17.9, "lon": -64.1,
         "vmax": 30, "type": "DB", "basin": "ATL"},
        {"id": "wp202026", "name": "bang-lang", "lat": 33.3, "lon": 167.3,
         "vmax": 45, "type": "TS", "basin": "WPAC"}])
    # advised_only=False: this is about how a system is ATTRIBUTED, and
    # Dolly is exactly the system the advised filter now removes.
    got = {s["id"]: s for s in G.active_systems(advised_only=False)}
    assert got["AL042026"]["agency"] == "NHC", (
        "an Atlantic storm was attributed to JTWC")
    assert got["AL042026"]["feed"] == "NRL"
    assert got["WP202026"]["agency"] == "JTWC"


def test_the_text_products_follow_the_basin_too(monkeypatch):
    """The label and the fetch have to agree: an Atlantic system must not be
    asked of JTWC even when its dict still carries the feed's old tag."""
    urls = _text_stubs(monkeypatch, two=_BODY, warn=_BODY, reas=_BODY)
    st = dict(_sys("AL972026", "AL", invest=True), agency="JTWC")
    got = G.official_text(st)
    assert [p["title"] for p in got] == ["Tropical Weather Outlook"]
    assert any("MIATWOAT" in u for u in urls), urls
    assert all("JTWC" not in p["source"] for p in got), got


def _text_stubs(monkeypatch, adv="", disc="", warn="", reas="", two="",
                abpw=""):
    import tc_discussion as td
    urls = []

    def _fetch(url, timeout=20):
        urls.append(url)
        if "MIATWO" in url or "TWOCP" in url:
            return two
        if url == "DISC":
            return disc
        if url == "ADV":
            return adv
        return ""
    monkeypatch.setattr(td, "fetch_advisory_text", _fetch)
    monkeypatch.setattr(td, "fetch_jtwc_warning",
                        lambda sid, timeout=20: warn)
    monkeypatch.setattr(td, "fetch_official_reasoning",
                        lambda sid, ag, storm=None, timeout=20: reas)
    monkeypatch.setattr(G, "_fetch_jtwc_outlook",
                        lambda url, timeout=20: abpw)
    return urls


_BODY = ("WTNT34 KNHC 301455\nTCPAT4\n\nBULLETIN\n" + "X" * 200)


def test_an_nhc_storm_gets_the_discussion_and_the_advisory(monkeypatch):
    _text_stubs(monkeypatch, adv=_BODY, disc=_BODY.replace("TCPAT4", "TCDAT4"))
    st = dict(_sys("AL052026", "AL"), agency="NHC",
              adv_url="ADV", disc_url="DISC")
    got = G.official_text(st)
    assert [p["title"] for p in got] == ["Forecast Discussion",
                                         "Public Advisory"]
    assert all(p["source"] == "NHC / NWS" for p in got)
    assert all(p["age_h"] is not None for p in got), "no product age shown"


def test_a_jtwc_storm_gets_the_reasoning_and_the_warning(monkeypatch):
    _text_stubs(monkeypatch, warn=_BODY, reas=_BODY)
    st = dict(_sys("WP202026", "WP"), agency="JTWC")
    got = G.official_text(st)
    assert [p["title"] for p in got] == ["Prognostic Reasoning", "Warning"]
    assert all(p["source"] == "JTWC" for p in got)


def test_an_invest_gets_the_basin_outlook(monkeypatch):
    """An invest IS the outlook's subject -- that prose is the only official
    thing written about it -- so a right-click must not come back empty."""
    _text_stubs(monkeypatch, two=_BODY, abpw=_BODY)
    atl = dict(_sys("AL972026", "AL", invest=True), agency="NHC")
    assert [p["title"] for p in G.official_text(atl)] == [
        "Tropical Weather Outlook"]
    wpac = dict(_sys("WP922026", "WP", invest=True), agency="JTWC")
    assert [p["title"] for p in G.official_text(wpac)] == [
        "Significant Tropical Weather Advisory"]


def test_the_jtwc_outlook_is_the_one_that_covers_the_system():
    """JTWC issues TWO bulletins and they split by geography, not by
    hemisphere: ABPW10 is the Western AND South Pacific, ABIO10 is the
    Indian Ocean, and the Southern Hemisphere is cut at 135E between them.
    Serving ABPW10 to everything handed a Bay of Bengal invest a West
    Pacific bulletin that does not mention it."""
    assert "abpw" in G.jtwc_outlook_url("WP", 140.0)
    assert "abio" in G.jtwc_outlook_url("IO", 88.0)
    # the Southern Hemisphere, either side of the cut
    assert "abio" in G.jtwc_outlook_url("SH", 60.0), "S Indian Ocean"
    assert "abpw" in G.jtwc_outlook_url("SH", 160.0), "S Pacific, west half"
    assert "abpw" in G.jtwc_outlook_url("SH", -150.0), "S Pacific, east half"
    # an unplaceable system falls to the bigger box rather than raising
    assert "abpw" in G.jtwc_outlook_url("SH", None)


def test_a_storm_with_nothing_out_falls_back_to_the_outlook(monkeypatch):
    _text_stubs(monkeypatch, two=_BODY)
    st = dict(_sys("AL052026", "AL"), agency="NHC",
              adv_url="ADV", disc_url="DISC")      # both come back empty
    assert [p["title"] for p in G.official_text(st)] == [
        "Tropical Weather Outlook"]


def test_the_web_pages_navigation_is_stripped_off_the_product():
    """The NHC text pages are HTML around a <pre>, and the wrapper's
    navigation survives the tag strip and lands above the WMO header."""
    got = G._clean_product("en Espanol\n\n193 \nABNT20 KNHC 301136\n"
                           "TWOAT \n\nTropical Weather Outlook\n" + "Y" * 60)
    assert got.startswith("ABNT20 KNHC 301136"), got[:40]


def test_a_product_too_short_to_be_one_is_not_shown(monkeypatch):
    """An error page or a stub that fetched 200 is not a discussion."""
    _text_stubs(monkeypatch, adv="404 Not Found", disc="", two="")
    st = dict(_sys("AL052026", "AL"), agency="NHC",
              adv_url="ADV", disc_url="DISC")
    assert G.official_text(st) == []


# ---------------------------------------------------------------------------
# The cone
# ---------------------------------------------------------------------------
def test_the_swept_cone_widens_with_lead_time():
    """A cone is the envelope of the track-error circles. Whatever else is
    true of it, it cannot be narrower at 120 h than at 12 h."""
    fcst = [{"tau_h": t, "lon": -60.0, "lat": 20.0 + t * 0.06}
            for t in (0, 24, 48, 72, 96, 120)]
    ring = G._swept_cone(fcst, "AL")
    assert len(ring) > 20
    near = max(abs(p[0] + 60.0) for p in ring if p[1] < 22)
    far = max(abs(p[0] + 60.0) for p in ring if p[1] > 26)
    assert far > near * 1.5, (near, far)


def test_the_swept_cone_is_smooth_not_cornered():
    """A JTWC warning gives four points across five days; sweeping circles off
    four points draws a four-cornered cone that reads as a claim about where
    the track bends. The centerline is resampled first."""
    coarse = [{"tau_h": 0, "lon": 140.0, "lat": 15.0},
              {"tau_h": 48, "lon": 138.0, "lat": 22.0},
              {"tau_h": 120, "lon": 133.0, "lat": 31.0}]
    ring = G._swept_cone(coarse, "WP")
    assert len(ring) >= 40, f"only {len(ring)} vertices: the sweep is cornered"


def _inside(pt, poly):
    """Ray-casting point-in-polygon, for the envelope's containment tests."""
    x, y = pt
    n, c, j = len(poly), False, len(poly) - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and \
                (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            c = not c
        j = i
    return c


def test_the_envelope_does_not_collapse_where_the_radii_stop():
    """THE BUG Evan caught on the map: at Cat 2 intensity near the end of
    the cone the envelope was TOUCHING the cone instead of standing well
    outside it.

    NHC forecasts the wind field to 72 h and the track to 120. Past 72 h
    the OFCL rows still exist but every quadrant is blank -- and blank was
    being read as "no 34 kt wind" rather than "not forecast this far", so
    the envelope shrank to the cone across the last two days, exactly where
    the storm was strongest. EP122026 grew to 83 nm at 72 h and then to
    nothing at 96.

    A row with SOME quadrants blank is a different thing and still counts:
    at EP112026's tau 60 the northeast really had gone to nothing while the
    other three ran 85-124 nm.
    """
    rows = []
    cyc = "2026083018"
    real = {0: (60, 180, 90, 160), 24: (40, 150, 85, 140),
            48: (20, 120, 85, 130), 72: (10, 110, 85, 120)}
    for tau in (0, 24, 48, 72, 96, 120):
        q = real.get(tau)
        tail = ("34, NEQ, %4d, %4d, %4d, %4d" % q if q
                else "34, NEQ,    0,    0,    0,    0")
        rows.append("EP, 12, %s, 03, OFCL, %3d, %dN, %dW, 90, 960, HU, %s, "
                    "1010, 200" % (cyc, tau, 130 + tau // 4,
                                   1400 + tau * 2, tail))
    # one PARTIALLY blank row must survive with its zero intact
    rows.append("EP, 12, %s, 03, OFCL,  36, 135N, 1472W, 90, 960, HU, "
                "34, NEQ,    0,  140,   85,  135, 1010, 200" % cyc)
    import tc_discussion as td
    parsed = td.parse_atcf("\n".join(rows))
    cycle = parsed[0]["cycle"]
    r34 = G._ofcl_radii(parsed, cycle, 34)
    assert sorted(r34) == [0, 24, 36, 48, 72], (
        "the blank far-out rows were kept, or a partly blank one was "
        "dropped: %r" % (sorted(r34),))
    assert r34[36][0] == 0.0, "a real analyzed zero was thrown away"
    # and the size is HELD past the last forecast rather than going to zero
    assert G._quad_at(r34, 120, 135.0) == G._quad_at(r34, 72, 135.0) > 0


def test_the_envelope_contains_the_cone_end_to_end():
    """The invariant, tested by containment and not by bounding boxes: the
    envelope is the cone widened by the wind field, so every point of the
    cone is inside it -- including behind the storm, which is where the
    first cut closed on a straight chord and left the whole rear of the
    wind field outside."""
    fcst = [{"tau_h": t, "lon": -60.0 - t * 0.12, "lat": 20.0 + t * 0.05}
            for t in (0, 12, 24, 36, 48, 72, 96, 120)]
    r34 = {t: [60.0, 180.0, 90.0, 160.0] for t in (0, 24, 48, 72)}
    cone = G._swept_cone(fcst, "AL")
    env = G._wind_envelope(fcst, "AL", r34)
    outside = [p for p in cone if not _inside(p, env)]
    assert not outside, (
        "%d of %d cone points fell outside the envelope, worst near %r"
        % (len(outside), len(cone), outside[0]))


def test_the_envelope_wraps_the_rear_of_the_wind_field():
    """A storm running west-northwest with 180 nm of reach to its southeast
    has most of its wind field BEHIND it. Closing the envelope on a chord
    across the centre left all of that outside."""
    fcst = [{"tau_h": t, "lon": -60.0 - t * 0.1, "lat": 20.0}
            for t in (0, 24, 48)]          # due west
    r34 = {t: [0.0, 200.0, 0.0, 0.0] for t in (0, 24, 48)}   # SE only
    env = G._wind_envelope(fcst, "AL", r34)
    # a point southeast of and BEHIND the start must be enclosed
    behind = (-59.0, 18.5)
    assert _inside(behind, env), (
        "the wind field behind the storm is outside the envelope")


def test_the_34kt_envelope_is_wider_than_the_cone_it_wraps():
    """The cone says where the CENTRE may go; the wind field reaches past
    the centre by the forecast radii. Adding them is where tropical-storm-
    force winds could occur if the track verifies anywhere inside its own
    cone -- so the envelope contains the cone by construction, and if it
    ever does not, the arithmetic is wrong."""
    fcst = [{"tau_h": t, "lon": -60.0 - t * 0.1, "lat": 20.0 + t * 0.06}
            for t in (0, 24, 48, 72, 96, 120)]
    r34 = {t: [90.0, 120.0, 80.0, 100.0] for t in (0, 24, 48, 72, 96, 120)}
    cone = G._swept_cone(fcst, "AL")
    env = G._wind_envelope(fcst, "AL", r34)
    assert len(env) >= 40, env
    cl = [p[0] for p in cone]
    el = [p[0] for p in env]
    ct = [p[1] for p in cone]
    et = [p[1] for p in env]
    assert min(el) < min(cl) and max(el) > max(cl), (
        "the envelope is not wider than the cone in longitude")
    assert min(et) < min(ct) and max(et) > max(ct), (
        "the envelope is not wider than the cone in latitude")


def test_the_envelope_is_asymmetric_when_the_wind_field_is():
    """60 nm northeast and 180 southeast is a real forecast, and an
    envelope that averages the two throws away the thing a forecaster
    right-clicked to find out."""
    fcst = [{"tau_h": t, "lon": -60.0, "lat": 20.0 + t * 0.08}
            for t in (0, 24, 48)]          # heading due north
    wide_e = {t: [0.0, 200.0, 0.0, 0.0] for t in (0, 24, 48)}   # SE only
    env = G._wind_envelope(fcst, "AL", wide_e)
    east = max(p[0] for p in env) + 60.0
    west = -60.0 - min(p[0] for p in env)
    assert east > west * 1.8, (
        "a one-sided wind field came out symmetric: E %.1f W %.1f"
        % (east, west))


def test_a_0_to_360_cone_does_not_blow_up_the_envelope():
    """CPHC's cone package writes east of the dateline as 0-360 while the
    track is -180..180. Read raw, every cone vertex sat 360 degrees from the
    centerline, and NOLO's envelope came back with latitudes of +-500 --
    dashed chords across the whole Pacific. The cone's frame must not
    matter: the same cone shifted by 360 gives the same envelope."""
    fcst = [{"tau_h": t, "lon": -164.2 - t * 0.115, "lat": 21.7 + t * 0.027}
            for t in (0, 12, 24, 36, 48, 72, 96, 120)]
    r34 = {t: [120.0, 100.0, 80.0, 100.0] for t in (0, 12, 24, 36, 48)}
    cone = G._swept_cone(fcst, "EP")
    cone360 = [[x + 360.0, y] for x, y in cone]
    env = G._wind_envelope(fcst, "EP", r34, cone=cone)
    env360 = G._wind_envelope(fcst, "EP", r34, cone=cone360)
    assert env, "no envelope at all"
    assert all(-90.0 <= p[1] <= 90.0 for p in env360), (
        "latitudes off the planet: %r" % (
            (min(p[1] for p in env360), max(p[1] for p in env360)),))
    assert env360 == env, "the cone's longitude frame changed the envelope"


def test_no_radii_means_no_envelope():
    """A system nobody has sized gets no claim about its wind field."""
    fcst = [{"tau_h": t, "lon": -60.0, "lat": 20.0 + t * 0.05}
            for t in (0, 24, 48)]
    assert G._wind_envelope(fcst, "AL", {}) == []
    assert G._wind_envelope([], "AL", {0: [50.0] * 4}) == []
    assert G._wind_envelope(fcst, "ZZ", {0: [50.0] * 4}) == []


def test_the_quadrants_are_atcfs_own_and_interpolate():
    """ATCF order is NE, SE, SW, NW clockwise from north, and the values sit
    at the quadrant centres — so due east is halfway between NE and SE."""
    r = {0: [100.0, 200.0, 0.0, 0.0]}
    assert abs(G._quad_at(r, 0, 45.0) - 100.0) < 1e-6, "NE centre"
    assert abs(G._quad_at(r, 0, 135.0) - 200.0) < 1e-6, "SE centre"
    assert abs(G._quad_at(r, 0, 90.0) - 150.0) < 1e-6, "due east, halfway"
    assert abs(G._quad_at(r, 0, 225.0)) < 1e-6, "SW, nothing there"
    assert G._quad_at({}, 0, 0.0) == 0.0


def test_the_envelope_says_whose_radii_it_used(stubbed, monkeypatch):
    """NHC forecasts the wind field tau by tau; the JTWC basins publish no
    OFCL row at all, so the latest ANALYZED radii are carried forward --
    which is what the decks themselves fall back to. Which one was used is
    a different claim and the payload has to say so."""
    st = _sys("AL052026", "AL")
    G.storm_layers(st)
    assert st["r34"], "an NHC storm with forecast radii got no envelope"
    assert st["r34_src"] == "forecast", st["r34_src"]


def test_a_basin_with_no_forecast_radii_persists_the_analyzed_ones(
        stubbed, monkeypatch):
    """The JTWC basins publish no OFCL row at all, so there are no forecast
    radii to sweep. The latest ANALYZED radii are carried forward instead --
    which is exactly what the decks fall back to ("INITIAL WIND RADII BASIS:
    PERSISTENCE") -- and the payload says which it used, because a persisted
    wind field is a weaker claim than a forecast one."""
    import tc_discussion as td
    st = _sys("WP122026", "WP")
    st["lat"], st["lon"] = 17.0, -63.4     # where the fixture b-deck is
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: None)
    monkeypatch.setattr(
        G, "_jtwc_forecast",
        lambda sid, basin: ([{"tau_h": t, "lon": -63.4 - t * 0.05,
                              "lat": 17.0 + t * 0.05, "vmax_kt": 60}
                             for t in (0, 24, 48)], 1.0))
    G.storm_layers(st)
    assert st["r34"], "no envelope at all where radii were analyzed"
    assert st["r34_src"] == "persist", st["r34_src"]


def test_no_forecast_means_no_cone():
    assert G._swept_cone([], "AL") == []
    assert G._swept_cone([{"tau_h": 0, "lon": 0.0, "lat": 0.0}], "AL") == []


def test_an_unknown_basin_gets_no_invented_cone():
    """A cone is a specific probabilistic claim. Where there is no error table
    for the basin, the honest answer is no cone -- not a guessed one."""
    fcst = [{"tau_h": t, "lon": 0.0, "lat": float(t)} for t in (0, 24, 48)]
    assert G._swept_cone(fcst, "ZZ") == []


def test_the_swept_cone_is_labeled_approximate(stubbed, monkeypatch):
    """Where NHC publishes no cone GIS the map sweeps its own, and it must
    never present as NHC's: the payload says which it is and the viewer draws
    the approximate one dashed."""
    import tc_discussion as td
    st = _sys("WP122026", "WP")
    # The fixture b-deck and a-deck are both Atlantic. This storm is in the
    # West Pacific, so its own deck has to be empty (which is the real case
    # -- the public mirror carries no OFCL for a JTWC basin) and its
    # position has to be where its warning puts it, or the anchor gate
    # rightly refuses a forecast starting an ocean away.
    st["lat"], st["lon"] = 15.0, 140.0
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: None)
    monkeypatch.setattr(
        G, "_jtwc_forecast",
        lambda sid, basin: ([{"tau_h": t, "lon": 140.0 - t * 0.03,
                              "lat": 15.0 + t * 0.08, "vmax_kt": 70}
                             for t in (0, 24, 48, 72)], 1.0))
    G.storm_layers(st)
    assert st["cone"], "the JTWC basins would otherwise get no cone at all"
    assert st["cone_src"] == "approx"


# ---------------------------------------------------------------------------
# The environment menu
# ---------------------------------------------------------------------------
def test_the_derived_layers_use_the_engines_own_units():
    """A TRIPWIRE, in test_meso_global's sense. weather_maps.compute_vorticity
    and compute_divergence both end `* 1e5`, so their output is already in
    10^-5 s^-1 and this map must not rescale it. The first cut guessed the
    units from the data's magnitude -- a heuristic that silently multiplies
    a physical field by a hundred thousand when it guesses wrong."""
    import inspect
    import weather_maps as wm
    for fn in (wm.compute_vorticity, wm.compute_divergence):
        src = inspect.getsource(fn)
        assert "* 1e5" in src, (
            f"{fn.__name__} no longer returns 10^-5 s^-1; the globe's "
            "vorticity and divergence ladders are stated in those units")
    # and the ladders themselves are the charts', not invented here
    import fb_meso_global as fg
    assert fg.UA_PRODUCTS["vort500"][4:] == (-20, 20)
    assert fg.UA_PRODUCTS["divcon300"][4:] == (-15, 15)


def test_every_advertised_layer_can_be_built(monkeypatch):
    """Each entry in the rack has to correspond to a field that actually
    comes out of the subset -- a chip that switches to a blank planet is
    worse than no chip."""
    import numpy as np
    ny, nx = 40, 80
    lat = np.linspace(-80, 80, ny)
    lon = np.linspace(-180, 177, nx)
    gx, gy = np.meshgrid(lon, lat)
    g = {"lat": lat, "lon": lon, "cycle": None}
    for lv in G.GFS_LEVELS:
        g[f"u{lv}"] = np.full((ny, nx), 10.0 + lv / 100.0)
        g[f"v{lv}"] = np.full((ny, nx), 5.0) + gy * 0.1
    g["rh700"] = np.clip(60.0 + gy, 0, 100)
    g["pwat"] = np.abs(50.0 - gy)
    g["prmsl"] = 101300.0 + gy * 10.0
    built = {}
    for key, chip, label in G.ENV_SPECS:
        t = G._gfs_env_tile(key, label, g)
        assert t is not None, f"{key} could not be built from a full subset"
        assert t["layer"] == key and t["fld"], key
        assert t["fmeta"]["label"], key
        assert t["fmeta"]["hi"] > t["fmeta"]["lo"], key
        built[key] = t
    # MSLP is read off its contours, not its colour
    assert built["mslp"]["iso"], "MSLP shipped no isobars"
    keyed = [l for l in built["mslp"]["iso"] if l.get("key")]
    assert keyed, ("no reference isobar was flagged -- a key level that is "
                   "not ON the ladder is never traced, so it never draws")
    # and it has to sit on the 4 mb ladder the charts step
    assert all(abs((l["v"] - 940.0) % 4.0) < 1e-6 for l in keyed), keyed


def test_the_wind_layers_ship_their_own_vector():
    """Shear, mid shear, steering, vorticity and outflow carry the vector
    that belongs to them as barbs (u/v), named per tile; a shear vector is
    not moving air, so it is kept out of the animated flow. The scalar
    layers stay fill-only."""
    import numpy as np
    ny, nx = 20, 40
    lat = np.linspace(-80, 80, ny)
    lon = np.linspace(-180, 177, nx)
    g = {"lat": lat, "lon": lon, "cycle": None}
    for lv in G.GFS_LEVELS:
        g[f"u{lv}"] = np.full((ny, nx), 10.0 + lv / 100.0)
        g[f"v{lv}"] = np.full((ny, nx), 5.0)
    g["rh700"] = np.full((ny, nx), 60.0)
    g["pwat"] = np.full((ny, nx), 40.0)
    g["prmsl"] = np.full((ny, nx), 101300.0)
    want = {"shear": ("200–850 mb shear", False),
            "midshear": ("500–850 mb shear", False),
            "steer": ("mean flow", True),
            "vort850": ("850 mb wind", True),
            "divg200": ("200 mb wind", True)}
    for key, _chip, label in G.ENV_SPECS:
        t = G._gfs_env_tile(key, label, g)
        if key in want:
            name, moves = want[key]
            assert t.get("u") and t.get("v"), key
            assert name in t["barbs"], (key, t["barbs"])
            assert (t.get("flow") is not False) == moves, key
        else:
            assert not t.get("u") and "barbs" not in t, key


def test_a_layer_whose_field_is_missing_is_not_offered():
    """A partial subset must drop the layers it cannot feed rather than
    shipping an empty tile the rack still advertises."""
    import numpy as np
    lat = np.linspace(-80, 80, 20)
    lon = np.linspace(-180, 177, 40)
    g = {"lat": lat, "lon": lon, "cycle": None,
         "u850": np.zeros((20, 40)), "v850": np.zeros((20, 40))}
    assert G._gfs_env_tile("vort850", "x", g) is not None
    for key in ("shear", "midshear", "steer", "tpw", "dryair", "divg200",
                "mslp"):
        assert G._gfs_env_tile(key, "x", g) is None, key


# ---------------------------------------------------------------------------
# The genesis outlook's motion arrows
# ---------------------------------------------------------------------------
def _gtwo_zip(lines_reversed=False, line_basin="Atlantic", line_area="2",
              texts=None):
    """A miniature gtwo_shapefiles.zip: two basins, both numbering their
    areas from 1, with one motion line -- and, when `texts` names them, the
    outlook text files the real zip ships beside the shapes."""
    shapefile = pytest.importorskip("shapefile")
    import io
    import zipfile

    def _pack(name, kind, writer_fn):
        shp, dbf, shx = io.BytesIO(), io.BytesIO(), io.BytesIO()
        w = shapefile.Writer(shp=shp, dbf=dbf, shx=shx, shapeType=kind)
        w.field("BASIN", "C", 20)
        w.field("AREA", "C", 4)
        w.field("PROB2DAY", "C", 8)
        w.field("PROB7DAY", "C", 8)
        writer_fn(w)
        w.close()
        return {f"{name}.shp": shp.getvalue(), f"{name}.dbf": dbf.getvalue(),
                f"{name}.shx": shx.getvalue()}

    def _areas(w):
        w.poly([[[-70.0, 18.0], [-60.0, 18.0], [-60.0, 24.0], [-70.0, 24.0],
                 [-70.0, 18.0]]])
        w.record("Atlantic", "2", "20", "40")
        w.poly([[[-110.0, 8.0], [-100.0, 8.0], [-100.0, 14.0],
                 [-110.0, 14.0], [-110.0, 8.0]]])
        w.record("Pacific", "1", "70", "90")

    def _points(w):
        w.point(-65.9, 18.5)
        w.record("Atlantic", "2", "20", "40")
        w.point(-104.1, 10.7)     # Pacific area 1 -- the collision case
        w.record("Pacific", "1", "70", "90")

    def _lines(w):
        track = [[-65.9, 18.5], [-68.0, 19.8], [-71.7, 21.0]]
        w.line([list(reversed(track)) if lines_reversed else track])
        w.record(line_basin, line_area, "20", "40")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for files in (_pack("gtwo_areas_x", shapefile.POLYGON, _areas),
                      _pack("gtwo_points_x", shapefile.POINT, _points),
                      _pack("gtwo_lines_x", shapefile.POLYLINE, _lines)):
            for n, b in files.items():
                zf.writestr(n, b)
        for n, body in (texts or {}).items():
            zf.writestr(n, body)
    return buf.getvalue()


@pytest.fixture
def gtwo(monkeypatch):
    """genesis_areas() answered from a synthetic GTWO zip."""
    def _make(**kw):
        import requests

        class _R:
            status_code = 200
            content = _gtwo_zip(**kw)
        monkeypatch.setattr(requests, "get",
                            lambda *a, **k: _R())
        return G.genesis_areas()
    return _make


def test_the_outlook_carries_nhcs_own_motion_arrow(gtwo):
    """NHC draws an arrow from the X to the area a disturbance is expected
    to move into. It ships in the same zip as the polygons and is the only
    motion the map may claim."""
    got = gtwo()
    assert len(got["lines"]) == 1
    ln = got["lines"][0]
    assert ln["basin"] == "Atlantic" and ln["area"] == "2"
    assert len(ln["pts"]) >= 2


def test_the_arrow_points_downstream_whichever_way_it_was_stored(gtwo):
    """NHC's vertex order is not guaranteed. An arrow drawn backwards says
    the disturbance is heading for where it already is, so the end nearest
    the X is the tail."""
    fwd = gtwo()["lines"][0]["pts"]
    rev = gtwo(lines_reversed=True)["lines"][0]["pts"]
    for pts in (fwd, rev):
        # the X sits at -65.9, 18.5; the head belongs at the far end
        assert abs(pts[0][0] + 65.9) < 0.5, pts[0]
        assert abs(pts[-1][0] + 71.7) < 0.5, pts[-1]


def test_an_arrow_is_oriented_by_its_own_basins_x(gtwo):
    """NHC numbers areas per basin, so '1' is a Gulf disturbance AND one off
    Mexico on the same day. Keyed on the bare number, a Pacific X decided
    which way an Atlantic arrow pointed."""
    got = gtwo(lines_reversed=True, line_basin="Atlantic", line_area="1")
    ln = got["lines"][0]
    # Atlantic has no area 1 here, so nothing orients it -- and crucially
    # the PACIFIC area 1 X must not have been used to flip it
    assert abs(ln["pts"][0][0] + 71.7) < 0.5, (
        "a Pacific X reoriented an Atlantic arrow: %r" % (ln["pts"][0],))


def test_an_area_nhc_left_unmarked_gets_no_arrow(gtwo, monkeypatch):
    """The rule the drawn outlook states and this must not break: they
    publish a line when they mean it, most areas ship none, and anything
    synthesized in its place is a forecast movement NHC never issued."""
    got = gtwo()
    marked = {(ln["basin"], ln["area"]) for ln in got["lines"]}
    assert ("Pacific", "1") not in marked
    assert len(got["lines"]) < len(got["areas"]), (
        "an arrow was invented for an unmarked area")


# ---------------------------------------------------------------------------
# What the outlook SAYS about each area
# ---------------------------------------------------------------------------
# The Pacific text as it came inside the live zip on 2026-09-16 (a US
# Government product), trimmed to two of its three areas.
_TWO_PAC = """ZCZC MIATWOEP ALL
TTAA00 KNHC DDHHMM

Tropical Weather Outlook
NWS National Hurricane Center Miami FL
Issued by the NWS Weather Prediction Center College Park MD
1100 AM PDT Wed Sep 16 2026

For the eastern and central North Pacific east of 180 longitude:

1. Northwestern Mexico:
An area of low pressure has moved inland over the western 
portions of Sonora during the last few hours.  While development 
chances have ended, the risk of heavy rains and flash flooding 
continues to portions of Sonora and into the Southwestern deserts of 
the United States. 
* Formation chance through 48 hours...low...near 0 percent.
* Formation chance through 7 days...low...near 0 percent.

2. Southwest of Southwestern Mexico:
An area of low pressure could form well offshore of southwestern 
Mexico within the next few days.  Environmental conditions appear 
conducive for some gradual development, and this system could 
become a tropical depression early next week while it moves slowly 
northwestward or northward.
* Formation chance through 48 hours...low...near 0 percent.
* Formation chance through 7 days...medium...60 percent.


Forecaster Gallina/Blake
"""

# Shaped like an Atlantic outlook on a busy day: an Active Systems preamble
# that is not an area, and a High Seas note after the last one that is not
# part of it.
_TWO_ATL = """ZCZC MIATWOAT ALL
TTAA00 KNHC DDHHMM

Tropical Weather Outlook
NWS National Hurricane Center Miami FL
200 AM EDT Thu Sep 17 2026

For the North Atlantic...Caribbean Sea and the Gulf of America:

Active Systems:
The National Hurricane Center is issuing advisories on a hurricane
over the central subtropical Atlantic.

1. Central Subtropical Atlantic (AL98):
A small area of low pressure located several hundred miles east of 
Bermuda has become better defined over the last 24 hours. 
* Formation chance through 48 hours...low...20 percent.
* Formation chance through 7 days...low...30 percent.

2. Eastern Tropical Atlantic:
A tropical wave is forecast to move off the west coast of Africa
by the end of the week.
* Formation chance through 48 hours...low...near 0 percent.
* Formation chance through 7 days...low...20 percent.

High Seas Forecasts issued by the National Weather Service can be
found under AWIPS header NFDHSFAT1, WMO header FZNT01 KWBC.

$$
Forecaster Beven
"""


def test_the_outlook_text_is_read_by_area_number():
    """The zip's copy of the outlook is the only one that numbers its
    paragraphs, and the number is what ties a paragraph to its polygon."""
    got = G.outlook_paragraphs(_TWO_PAC)
    assert got["product"] == "MIATWOEP" and got["basin"] == "Pacific"
    assert sorted(got["areas"]) == ["1", "2"]
    two = got["areas"]["2"]
    assert two["title"] == "Southwest of Southwestern Mexico"
    assert two["body"].startswith("An area of low pressure could form")
    assert two["body"].splitlines()[-1] == (
        "* Formation chance through 7 days...medium...60 percent.")
    assert got["office"] == [
        "NWS National Hurricane Center Miami FL",
        "Issued by the NWS Weather Prediction Center College Park MD"]
    assert got["forecaster"] == "Gallina/Blake"
    assert got["scope"].startswith("For the eastern and central North Pacific")


def test_the_outlooks_local_time_is_turned_into_utc():
    """1100 AM PDT is 18Z, 200 AM EDT is 06Z -- the page ages the paragraph
    off this, so a wrong zone is a paragraph reading hours fresher or
    staler than it is."""
    assert G.outlook_paragraphs(_TWO_PAC)["issued"] == "2026-09-16T18:00Z"
    assert G.outlook_paragraphs(_TWO_ATL)["issued"] == "2026-09-17T06:00Z"
    assert G._local_to_iso("1200", "AM", "HST", "Sep", "16", "2026") == (
        "2026-09-16T10:00Z")
    assert G._local_to_iso("1200", "PM", "EDT", "Sep", "16", "2026") == (
        "2026-09-16T16:00Z")
    assert G._local_to_iso("800", "AM", "XYZ", "Sep", "16", "2026") == ""


def test_an_area_paragraph_stops_where_the_area_does():
    """Neither the Active Systems preamble nor the High Seas note after the
    last area is any area's words."""
    got = G.outlook_paragraphs(_TWO_ATL)
    assert sorted(got["areas"]) == ["1", "2"]
    assert got["areas"]["1"]["title"] == "Central Subtropical Atlantic (AL98)"
    assert "High Seas" not in got["areas"]["2"]["body"]
    assert "advisories on" not in got["areas"]["1"]["body"]
    assert got["forecaster"] == "Beven"


# 2026-08-31 00Z (the archived zip's two_atl_text_202608302354.rtf, area 2
# trimmed): AL97 written in two paragraphs, the second opening with its
# number again and carrying the watch/warning and recon words and the odds.
_TWO_ATL_SPLIT = """ZCZC MIATWOAT ALL
TTAA00 KNHC DDHHMM

Tropical Weather Outlook
NWS National Hurricane Center Miami FL
800 PM EDT Sun Aug 30 2026

For the North Atlantic...Caribbean Sea and the Gulf of America:

1. Northern Gulf of America (AL97):
An area of low pressure located over the northern Gulf of America,
about 125 miles south of the coast of southeastern Louisiana,
continues to become better defined, and the associated shower and
thunderstorm activity is gradually increasing. Continued gradual
development is expected as the low moves slowly west-northwestward,
and a short-lived tropical depression or tropical storm is likely to
form before the system reaches the Upper Texas or southwestern
Louisiana coasts on Tuesday or Tuesday night.

1. Interests along the southwest Louisiana and Upper Texas coasts
should monitor the progress of this system, as tropical storm
watches or warnings could be required for portions of the area later
tonight or Monday morning. Regardless of development, this system is
expected to bring locally heavy rainfall to portions of the Upper
Texas and southwestern Louisiana coasts during the next several
days. An Air Force Reserve reconnaissance aircraft is scheduled to
investigate the low-pressure area on Monday morning.
* Formation chance through 48 hours...high...70 percent.
* Formation chance through 7 days...high...70 percent.

2. Near Puerto Rico and the Virgin Islands (Remnants of Dolly):
A strong tropical wave, the remnants of Tropical Storm Dolly, is
producing an area of showers and thunderstorms from Puerto Rico
eastward across the Virgin Islands and the northern Leeward Islands.
* Formation chance through 48 hours...low...near 0 percent.
* Formation chance through 7 days...low...20 percent.


Forecaster Kelly
"""

# 2025-07-23 00Z (two_pac_text_202507222345.rtf): the odds split off after a
# blank line under a repeated "1.".
_TWO_PAC_SPLIT = """ZCZC MIATWOEP ALL
TTAA00 KNHC DDHHMM

Tropical Weather Outlook
NWS National Hurricane Center Miami FL
500 PM PDT Tue Jul 22 2025

For the eastern and central North Pacific east of 180 longitude:

1. Well Southeast of the Hawaiian Islands:
An area of low pressure is expected to form well southeast of the
Hawaiian Islands this weekend.  Thereafter, some gradual development
is possible as the system moves generally westward at 10 to 15 mph.

1. * Formation chance through 48 hours...low...near 0 percent.
* Formation chance through 7 days...low...20 percent.


Forecaster Papin/Gibbs
"""


def test_an_area_written_in_two_paragraphs_keeps_both_and_its_odds():
    """On a landfall day NHC writes an area in two paragraphs, the second
    repeating the number. The card calls its text verbatim, so the watch
    and recon words and both odds lines have to be in it -- they were cut
    off at the blank line."""
    got = G.outlook_paragraphs(_TWO_ATL_SPLIT)
    assert sorted(got["areas"]) == ["1", "2"]
    one = got["areas"]["1"]
    assert one["title"] == "Northern Gulf of America (AL97)"
    lines = one["body"].splitlines()
    assert lines[0].startswith("An area of low pressure located over")
    assert "" in lines, "the paragraph break is gone"
    assert lines[lines.index("") + 1] == (
        "Interests along the southwest Louisiana and Upper Texas coasts"), (
        "the repeated '1.' was left on the second paragraph")
    assert "An Air Force Reserve reconnaissance aircraft" in one["body"]
    assert lines[-2:] == [
        "* Formation chance through 48 hours...high...70 percent.",
        "* Formation chance through 7 days...high...70 percent."]
    assert got["areas"]["2"]["body"].startswith("A strong tropical wave")

    pac = G.outlook_paragraphs(_TWO_PAC_SPLIT)["areas"]["1"]["body"]
    assert pac.splitlines()[-2:] == [
        "* Formation chance through 48 hours...low...near 0 percent.",
        "* Formation chance through 7 days...low...20 percent."]


def test_an_rtf_outlook_is_read_as_its_words():
    """The zip names these files .rtf and ships plain text. Should a real
    RTF ever arrive under that name, it is stripped to its words."""
    rtf = ("{\\rtf1\\ansi{\\fonttbl\\f0\\fmodern Courier;}\\f0 "
           + _TWO_PAC.replace("\n", "\\par\n") + "}")
    got = G.outlook_paragraphs(rtf)
    assert got["areas"]["2"]["title"] == "Southwest of Southwestern Mexico"
    assert "\\" not in got["areas"]["2"]["body"]


def test_genesis_areas_carry_their_words(gtwo):
    """Each shape learns where its paragraph is (`tkey`) and which office's
    outlook a right-click should ask for (`atcf`)."""
    got = gtwo(texts={"two_atl_text_202609161757.rtf": _TWO_ATL,
                      "two_pac_text_202609161757.rtf": _TWO_PAC})
    assert sorted(got["text"]) == ["Atlantic", "Pacific"]
    by = {(a["basin"], a["area"]): a for a in got["areas"]}
    assert by[("Atlantic", "2")]["tkey"] == "Atlantic"
    assert by[("Atlantic", "2")]["atcf"] == "AL"
    assert by[("Pacific", "1")]["tkey"] == "Pacific"
    assert by[("Pacific", "1")]["atcf"] == "EP"
    assert {p["tkey"] for p in got["points"]} == {"Atlantic", "Pacific"}


def _pacific_west_of_140(text_product):
    """A Central Pacific area whose polygon averages EAST of 140W and whose
    X sits WEST of it, and the Pacific text the zip carried with it."""
    texts = {}
    if text_product:
        texts["Pacific"] = {"product": text_product, "basin": "Pacific",
                            "areas": {"2": {"title": "Central Pacific",
                                            "body": "words"}}}
    return {"areas": [{"basin": "Pacific", "area": "2",
                       "pts": [[-145.0, 10.0], [-128.0, 10.0],
                               [-128.0, 14.0], [-145.0, 14.0]]}],
            "points": [{"basin": "Pacific", "area": "2", "lon": -142.0,
                        "lat": 12.0}],
            "text": texts}


def test_nhcs_pacific_words_are_credited_to_nhc_west_of_140w_too():
    """Since 2025 the zip's one Pacific text is MIATWOEP, "east of 180
    longitude", numbered across the eastern and central Pacific. A card
    west of 140W quoting it said CPHC over NHC Miami's words and fetched
    HFOTWOCP -- unnumbered, another office -- on a right-click."""
    gt = _pacific_west_of_140("MIATWOEP")
    G._tie_words_to_shapes(gt)
    for shape in gt["areas"] + gt["points"]:
        assert shape["tkey"] == "Pacific"
        assert (shape["office"], shape["atcf"]) == ("NHC", "EP"), shape


def test_an_area_and_its_x_name_the_same_office():
    """With no words to go on the water decides -- and it is the X's water
    for both, not the X's for one and the polygon's mean for the other."""
    gt = _pacific_west_of_140(None)
    G._tie_words_to_shapes(gt)
    got = {(sh["office"], sh["atcf"]) for sh in gt["areas"] + gt["points"]}
    assert got == {("CPHC", "CP")}
    gt = _pacific_west_of_140("HFOTWOCP")
    gt["text"]["Pacific"]["basin"] = "Central Pacific"
    G._tie_words_to_shapes(gt)
    assert {(sh["office"], sh["atcf"]) for sh in gt["areas"]} == {
        ("CPHC", "CP")}


def test_the_outlook_card_names_the_office_the_builder_stamped(page):
    got = _run(page, _POINT + """
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.gtwo.areas[0].atcf = "CP"; d.gtwo.points[0].atcf = "CP";
      d.gtwo.areas[0].office = "NHC"; d.gtwo.points[0].office = "NHC";
      r.window.FB_LOAD(d);
      %s
      at('click', 640, 400);
      console.log(JSON.stringify((r.window.FB_GENESIS_CARD() || {}).html));
    """ % _AIM_NHC)
    assert '<span class="ga">NHC</span>' in got


def test_an_area_never_borrows_another_basins_paragraph(gtwo):
    """NHC numbers per basin: "1" is a Gulf low and a Mexican one on the
    same day. With only the Atlantic text in the zip, the Pacific's area 1
    gets NO words -- not the Atlantic's paragraph 1."""
    got = gtwo(texts={"two_atl_text_202609161757.rtf": _TWO_ATL})
    pac = [a for a in got["areas"] if a["basin"] == "Pacific"][0]
    assert pac["tkey"] == ""
    atl = [a for a in got["areas"] if a["basin"] == "Atlantic"][0]
    assert atl["tkey"] == "Atlantic"


def test_a_zip_without_text_still_draws_its_areas(gtwo):
    got = gtwo()
    assert got["text"] == {}
    assert got["areas"] and all(a["tkey"] == "" for a in got["areas"])


def test_a_jtwc_ring_is_a_true_circle_about_the_bulletins_point():
    """The bulletin gives a point; the ring is the West Pacific chart's
    2.3 degrees about it, as a real circle on the sphere."""
    ring = G._nm_ring(135.0, 15.0, G.JTWC_RING_NM)
    assert ring[0] == ring[-1] and len(ring) == 49
    for lon, lat in ring:
        assert abs(G._haversine_nm(15.0, 135.0, lat, lon)
                   - G.JTWC_RING_NM) < 1.0


def test_a_ring_across_the_date_line_stays_one_ring():
    """Folded at 180 a ring round an invest at 179E is two slivers, and a
    polygon filled from both spans the planet."""
    ring = G._nm_ring(179.0, 10.0, G.JTWC_RING_NM)
    assert max(p[0] for p in ring) > 180.0
    assert all(abs(b[0] - a[0]) < 10.0 for a, b in zip(ring, ring[1:]))


def test_jtwc_areas_are_both_bulletins_suspect_areas(monkeypatch):
    """Everything JTWC is still watching, from both bulletins, as rings
    with their paragraphs -- and nothing it has stopped watching."""
    import test_jtwc_stwa as T
    texts = {"abpwweb": T.ALERT_AND_CANCEL_2024,
             "abioweb": T.INDIAN_OCEAN_2022}
    monkeypatch.setattr(
        G, "_fetch_jtwc_outlook",
        lambda url, timeout=20: texts[url.rsplit("/", 1)[-1][:7]])
    # 99W is HIGH, so its alert is asked for: answered empty, never online
    monkeypatch.setattr(G, "_fetch_jtwc_tcfa", lambda url, timeout=20: "")
    got = G.jtwc_areas()
    assert sorted(got["bulletins"]) == ["ABIO10", "ABPW10"]
    assert got["bulletins"]["ABPW10"]["issued"] == "2024-12-22T03:30Z"
    assert got["bulletins"]["ABPW10"]["reissued"] is True
    by = {a["invest"]: a for a in got["areas"]}
    assert sorted(by) == ["98W", "99W"], "a dropped invest was drawn"
    hi = by["99W"]
    assert hi["potential"] == "HIGH" and hi["tcfa"] == "WTPN21 PGTW 220330"
    assert hi["key"] == "ABPW10 1.B.(2)" and hi["basin"] == "WP"
    assert hi["text"].startswith("AN AREA OF CONVECTION (INVEST 99W)")
    assert len(hi["pts"]) == 49
    assert by["98W"]["potential"] == "LOW" and by["98W"]["tcfa"] == ""


def test_a_bulletin_that_did_not_come_back_is_absent_not_empty(monkeypatch):
    """"JTWC has nothing out" and "JTWC did not answer" are different facts,
    and `bulletins` is how the page tells them apart."""
    import test_jtwc_stwa as T
    monkeypatch.setattr(
        G, "_fetch_jtwc_outlook",
        lambda url, timeout=20: T.QUIET_2026 if "abio" in url else "")
    monkeypatch.setattr(G, "_fetch_jtwc_tcfa", lambda url, timeout=20: "")
    got = G.jtwc_areas()
    assert got["areas"] == []
    assert sorted(got["bulletins"]) == ["ABIO10"]


def test_the_alert_box_is_the_box_jtwc_draws():
    """"WITHIN 130 NM EITHER SIDE OF A LINE FROM 15.7N 141.7E TO 16.1N
    137.8E" (99W, 2020-10-27). JTWC's own graphic draws a rotated rectangle
    with the line down its middle and its SHORT sides on the two points;
    its corners, read off that graphic, are pinned here."""
    ring, axis = G._tcfa_box(((15.7, 141.7), (16.1, 137.8)), 130)
    assert axis[0] == [141.7, 15.7] and axis[-1] == [137.8, 16.1]
    corners = [ring[0], ring[12], ring[13], ring[25]]
    assert ring[0] == ring[-1], "the box is not closed"
    jtwc_gif = [(141.4, 13.5), (137.55, 13.95), (138.05, 18.25), (142.0, 17.8)]
    for (lon, lat), (glon, glat) in zip(corners, jtwc_gif):
        assert G._haversine_nm(lat, lon, glat, glon) < 25.0, (
            "corner (%.2f, %.2f) is off JTWC's (%.2f, %.2f)"
            % (lon, lat, glon, glat))
    # each corner sits exactly the stated distance off its end of the line
    for (lon, lat), (alon, alat) in ((ring[0], axis[0]), (ring[25], axis[0]),
                                     (ring[12], axis[-1]),
                                     (ring[13], axis[-1])):
        assert abs(G._haversine_nm(lat, lon, alat, alon) - 130.0) < 1.0


def test_a_box_across_the_date_line_stays_one_box():
    ring, axis = G._tcfa_box(((10.0, 178.5), (12.0, -178.0)), 120)
    assert max(p[0] for p in ring) > 180.0
    for pts in (ring, axis):
        assert all(abs(b[0] - a[0]) < 10.0 for a, b in zip(pts, pts[1:]))


def _jtwc_pair(monkeypatch, stwa, tcfa):
    """JTWC's two feeds answered from text: the bulletin, and whatever sits
    at the invest's alert address."""
    asked = []
    monkeypatch.setattr(G, "_fetch_jtwc_outlook",
                        lambda url, timeout=20: stwa if "abpw" in url else "")

    def _tcfa(url, timeout=20):
        asked.append(url)
        return tcfa
    monkeypatch.setattr(G, "_fetch_jtwc_tcfa", _tcfa)
    return asked


def _utc(*a):
    from datetime import datetime, timezone
    return datetime(*a, tzinfo=timezone.utc)


def test_the_alert_the_bulletin_points_at_is_drawn(monkeypatch):
    """99W, 2020-10-27: the bulletin rates it HIGH and cites WTPN21 PGTW
    271100; that alert is fetched from the invest's own address and rides
    beside the ring, tied to it."""
    import test_jtwc_stwa as T
    asked = _jtwc_pair(monkeypatch, T.STWA_99W_2020, T.TCFA_99W_2020)
    got = G.jtwc_areas(now=_utc(2020, 10, 27, 12))
    assert asked == ["https://www.metoc.navy.mil/jtwc/products/wp9920web.txt"]
    assert len(got["alerts"]) == 1
    al = got["alerts"][0]
    area = got["areas"][0]
    assert area["alert"] == al["key"] and al["area"] == area["key"]
    assert al["header"] == "WTPN21 PGTW 271100"
    assert (al["issued"], al["expires"]) == ("2020-10-27T11:00Z",
                                             "2020-10-28T11:00Z")
    assert (al["shape"], al["width_nm"]) == ("line", 130)
    assert al["line"] == [[141.7, 15.7], [137.8, 16.1]]
    assert al["center"] == [141.4, 15.8]
    assert len(al["pts"]) == 27 and len(al["axis"]) == 13
    assert al["summary"].startswith("FORMATION OF A SIGNIFICANT")
    assert al["expiry"].startswith("THIS ALERT WILL BE REISSUED")


def test_an_alert_past_its_own_time_is_not_drawn(monkeypatch):
    import test_jtwc_stwa as T
    _jtwc_pair(monkeypatch, T.STWA_99W_2020, T.TCFA_99W_2020)
    assert G.jtwc_areas(now=_utc(2020, 11, 3, 12))["alerts"] == []


def test_an_earlier_invests_alert_under_the_same_number_is_not_drawn(
        monkeypatch):
    """JTWC reuses 90-99 all season, and an alert's stamps have no month.
    The file at 99W's address holding an alert from a DIFFERENT 99W -- an
    older issue, or one somewhere else -- must not become this 99W's box."""
    import test_jtwc_stwa as T
    older = T.TCFA_99W_2020.replace("WTPN21 PGTW 271100",
                                    "WTPN21 PGTW 151100")
    _jtwc_pair(monkeypatch, T.STWA_99W_2020, older)
    assert G.jtwc_areas(now=_utc(2020, 10, 27, 12))["alerts"] == [], (
        "an alert older than the one the bulletin cites was drawn")
    elsewhere = (T.TCFA_99W_2020
                 .replace("15.7N 141.7E TO 16.1N 137.8E",
                          "25.7N 161.7E TO 26.1N 157.8E")
                 .replace("NEAR 15.8N 141.4E", "NEAR 25.8N 161.4E"))
    _jtwc_pair(monkeypatch, T.STWA_99W_2020, elsewhere)
    assert G.jtwc_areas(now=_utc(2020, 10, 27, 12))["alerts"] == [], (
        "an alert for a disturbance 1,200 nm away was drawn")


def test_an_alert_whose_subject_names_another_invest_is_still_drawn(
        monkeypatch):
    """JTWC has typed "(INVEST 95W)" over an alert about 96W, fetched from
    96W's own address, its center on 96W's position."""
    import test_jtwc_stwa as T
    typo = T.TCFA_99W_2020.replace("ALERT (INVEST 99W)", "ALERT (INVEST 98W)")
    _jtwc_pair(monkeypatch, T.STWA_99W_2020, typo)
    assert len(G.jtwc_areas(now=_utc(2020, 10, 27, 12))["alerts"]) == 1
    # ...but not when the SUBJ is the only invest and the center is not this
    # disturbance's (the 450 nm test alone would have let this one through)
    moved = (typo.replace("2. REMARKS: THE AREA OF CONVECTION (INVEST 99W)",
                          "2. REMARKS: THE AREA OF CONVECTION")
                 .replace("NEAR 15.8N 141.4E. THE SYSTEM",
                          "NEAR 17.8N 139.4E. THE SYSTEM"))
    _jtwc_pair(monkeypatch, T.STWA_99W_2020, moved)
    assert G.jtwc_areas(now=_utc(2020, 10, 27, 12))["alerts"] == []


def test_the_alert_settles_a_hemisphere_the_bulletin_mistyped(monkeypatch):
    """93P, 2025-02-22: "IS NOW LOCATED NEAR 14.9S 149.W", 261 nm east-
    northeast of Cairns. 149W is in the South Pacific too, so the bulletin
    alone cannot say which letter is wrong -- and the ring went to Tahiti
    and the alert box, 3,500 nm from it, was thrown away. The alert's own
    center says which: the ring moves to it and the box is drawn."""
    import test_jtwc_stwa as T
    stwa = (T.SOUTH_PACIFIC_2021
            .replace("NOW LOCATED NEAR 16.9S 148.5E",
                     "NOW LOCATED NEAR 16.9S 148.5W")
            .replace("UPGRADED TO MEDIUM", "UPGRADED TO HIGH"))
    monkeypatch.setattr(G, "_fetch_jtwc_outlook",
                        lambda url, timeout=20: stwa if "abpw" in url else "")
    monkeypatch.setattr(G, "_fetch_jtwc_tcfa",
                        lambda url, timeout=20: T.TCFA_RADIUS_2021)
    got = G.jtwc_areas(now=_utc(2021, 2, 28, 14))
    area = got["areas"][0]
    assert area["invest"] == "99P"
    assert (area["lat"], area["lon"]) == (-16.9, 148.5)
    assert area["placed"] == "corrected" and area["typed"] == [-16.9, -148.5]
    ring_lon = sum(p[0] for p in area["pts"]) / len(area["pts"])
    assert abs(ring_lon - 148.5) < 1.0, "the ring stayed where the typo put it"
    assert len(got["alerts"]) == 1 and area["alert"] == got["alerts"][0]["key"]


def test_the_jtwc_card_says_where_the_ring_is_and_why(page):
    """A ring that is not on the paragraph's own figures says so under the
    verbatim text, with the figures, so a reader comparing the two is not
    left wondering which is wrong."""
    got = _run(page, _POINT + """
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.jtwc.areas[0].placed = "corrected";
      d.jtwc.areas[0].typed = [15.0, -135.0];
      r.window.FB_LOAD(d);
      %s
      at('click', 640, 400);
      const one = (r.window.FB_GENESIS_CARD() || {}).html || "";
      r.fire('keydown', {key: 'Escape'});
      d.jtwc.areas[0].placed = "previous";
      d.jtwc.areas[0].typed = [15.0, 35.0];
      r.window.FB_LOAD(d);
      at('click', 640, 400);
      const two = (r.window.FB_GENESIS_CARD() || {}).html || "";
      console.log(JSON.stringify({one: one, two: two}));
    """ % _AIM_JTWC)
    assert ("ringed at 15.0N 135.0E: the paragraph\u2019s 15.0N 135.0W has a "
            "hemisphere letter mistyped") in got["one"]
    assert ("this bulletin\u2019s current one, 15.0N 35.0E, is outside the "
            "Western North Pacific") in got["two"]


def test_an_alert_file_the_server_dates_before_the_citation_is_not_drawn(
        monkeypatch):
    """The DDHHMM window alone lets through an earlier invest's alert whose
    stamp lands within the hour before the one the bulletin cites -- 98W's
    June and August 2022 alerts were 186 nm apart. The file's Last-Modified
    dates it outright."""
    import fb_jtwc_stwa
    import test_jtwc_stwa as T
    url = "https://www.metoc.navy.mil/jtwc/products/wp9920web.txt"
    recycled = T.TCFA_99W_2020.replace("WTPN21 PGTW 271100",
                                       "WTPN21 PGTW 271030")
    _jtwc_pair(monkeypatch, T.STWA_99W_2020, recycled)
    monkeypatch.setattr(fb_jtwc_stwa, "_MODIFIED", {})
    assert len(G.jtwc_areas(now=_utc(2020, 10, 27, 12))["alerts"]) == 1, (
        "with no Last-Modified the window rule alone decides, as before")
    monkeypatch.setitem(fb_jtwc_stwa._MODIFIED, url, _utc(2020, 8, 27, 10, 35))
    assert G.jtwc_areas(now=_utc(2020, 10, 27, 12))["alerts"] == [], (
        "a file posted two months before the bulletin was drawn")
    # the alert the bulletin cites, posted when it was issued, still is
    _jtwc_pair(monkeypatch, T.STWA_99W_2020, T.TCFA_99W_2020)
    monkeypatch.setitem(fb_jtwc_stwa._MODIFIED, url,
                        _utc(2020, 10, 27, 10, 58))
    assert len(G.jtwc_areas(now=_utc(2020, 10, 27, 12))["alerts"]) == 1


def test_fetch_url_keeps_the_products_last_modified(monkeypatch):
    import types
    import requests
    import fb_jtwc_stwa
    import test_jtwc_stwa as T
    url = "https://www.metoc.navy.mil/jtwc/products/wp9926web.txt"
    headers = {"Last-Modified": "Wed, 26 Aug 2026 08:15:09 GMT"}
    monkeypatch.setattr(fb_jtwc_stwa, "_MODIFIED", {})
    monkeypatch.setattr(requests, "get", lambda *a, **k: types.SimpleNamespace(
        status_code=200, text=T.TCFA_99W_2020, headers=headers))
    assert fb_jtwc_stwa.fetch_url(url, "FORMATION ALERT")
    assert fb_jtwc_stwa.last_modified(url) == _utc(2026, 8, 26, 8, 15, 9)
    headers.clear()
    assert fb_jtwc_stwa.fetch_url(url, "FORMATION ALERT")
    assert fb_jtwc_stwa.last_modified(url) is None, "a stale date was kept"


def test_a_cancelled_alert_is_not_drawn(monkeypatch):
    import test_jtwc_stwa as T
    cancel = T.TCFA_CANCEL_2021.replace("93S", "99W")
    _jtwc_pair(monkeypatch, T.STWA_99W_2020, cancel)
    assert G.jtwc_areas(now=_utc(2020, 10, 27, 12))["alerts"] == []


def test_a_high_area_whose_paragraph_cites_no_alert_still_gets_its_box(
        monkeypatch):
    """HIGH means an alert is out, and a bulletin has shipped HIGH with the
    alert only on its REF line and never in the paragraph. The alert is
    still fetched and matched by time and place."""
    import test_jtwc_stwa as T
    uncited = T.STWA_99W_2020.replace(
        " SEE REF B (WTPN21 PGTW 271100) FOR FURTHER DETAILS.", "")
    assert "WTPN21" not in uncited.split("RMKS/")[1]
    _jtwc_pair(monkeypatch, uncited, T.TCFA_99W_2020)
    got = G.jtwc_areas(now=_utc(2020, 10, 27, 12))
    assert len(got["alerts"]) == 1 and got["areas"][0]["tcfa"] == ""


def test_the_box_right_click_brings_the_alert_ahead_of_the_bulletin(
        monkeypatch):
    urls = _text_stubs(monkeypatch, abpw=_BODY)
    monkeypatch.setattr(G, "_fetch_jtwc_tcfa",
                        lambda url, timeout=20: _BODY.replace(
                            "WTNT34 KNHC", "WTPN21 PGTW"))
    ask = {"id": "JTWC TCFA 99W", "name": "INVEST 99W", "agency": "JTWC",
           "basin": "WP", "invest": True, "outlook": True, "lon": 141.4,
           "tcfa_url": "https://www.metoc.navy.mil/jtwc/products/wp9920web.txt"}
    assert [p["title"] for p in G.official_text(ask)] == [
        "Formation Alert", "Significant Tropical Weather Advisory"]


def _invest(sid, lon=None, born="2026-09-15T00:00Z"):
    st = _sys(sid, sid[:2], invest=True)
    st.update(lon=lon, born=born, name="INVEST")
    return st


def test_an_invest_no_agency_still_names_is_not_live():
    """IO942026: NRL still listed 94A after JTWC's ABIO10 said NONE, so the
    auto-build gave it a tracker that fetched for minutes and made nothing
    and a shear trend that failed every 45 minutes, and the globe drew it."""
    jtwc = {"areas": [{"invest": "97W"}],
            "bulletins": {"ABIO10": {"issued": "2026-09-16T18:00Z"},
                          "ABPW10": {"issued": "2026-09-16T06:00Z"}}}
    gtwo = {"text": {"Atlantic": {
        "issued": "2026-09-17T06:00Z",
        "areas": {"1": {"title": "Central Subtropical Atlantic (AL98)",
                        "body": "..."}}}}}
    systems = [_sys("AL052026"),
               _invest("IO942026", lon=65.0),             # JTWC: NONE
               _invest("WP972026", lon=140.0),            # JTWC names 97W
               _invest("AL982026"),                       # NHC names AL98
               _invest("AL972026"),                       # NHC does not
               # opened after the outlook was written: it cannot be in it
               _invest("AL992026", born="2026-09-17T06:30Z"),
               # no Pacific text came back: nothing can be said about it
               _invest("EP902026"),
               # the South Indian Ocean answers to ABIO10 west of 135E
               _invest("SH912026", lon=80.0)]
    got = [st["id"] for st in G.drop_unnamed_invests(systems, gtwo=gtwo,
                                                     jtwc=jtwc)]
    assert got == ["AL052026", "WP972026", "AL982026", "AL992026",
                   "EP902026"]


def test_an_outlook_that_did_not_come_back_drops_nothing():
    systems = [_invest("IO942026", lon=65.0), _invest("AL972026")]
    got = G.drop_unnamed_invests(systems, gtwo={"text": {}},
                                 jtwc={"areas": [], "bulletins": {}})
    assert [st["id"] for st in got] == ["IO942026", "AL972026"]


def test_nrl_invest_ids_carry_the_hour_they_were_opened(monkeypatch):
    import tc_discussion as td
    import sat_tcweb
    monkeypatch.setattr(td, "list_active_storms", lambda timeout=20: [])
    monkeypatch.setattr(sat_tcweb, "active_storms", lambda: [
        {"id": "al9820262026091612", "name": "INVEST", "lat": 32.8,
         "lon": -58.2, "vmax": 25, "type": "DB"},
        {"id": "wp242026", "name": "DUJUAN", "lat": 21.9, "lon": 150.4,
         "vmax": 50, "type": "TS"}])
    got = {st["id"]: st for st in G.active_systems()}
    assert got["AL982026"]["born"] == "2026-09-16T12:00Z"
    assert got["WP242026"]["born"] == ""


def test_the_globe_does_not_draw_an_invest_jtwc_has_dropped(stubbed,
                                                            monkeypatch):
    import test_jtwc_stwa as T
    monkeypatch.setattr(G, "active_systems", lambda timeout=25: [
        _sys("AL052026", "AL"), _invest("IO942026", lon=65.0)])
    monkeypatch.setattr(G, "genesis_areas",
                        lambda timeout=25: {"areas": [], "points": [],
                                            "lines": [], "text": {}})
    monkeypatch.setattr(
        G, "_fetch_jtwc_outlook",
        lambda url, timeout=20: (T.QUIET_2026 if "abio" in url
                                 else T.ALERT_AND_CANCEL_2024))
    monkeypatch.setattr(G, "_fetch_jtwc_tcfa", lambda url, timeout=20: "")
    monkeypatch.setattr(G, "env_tiles", lambda **k: [])
    pay = G.build_payload(env=False, decks=True)
    assert [st["id"] for st in pay["storms"]] == ["AL052026"]
    assert pay["meta"]["counts"]["invests"] == 0


def test_live_systems_is_the_list_without_the_dead_invests(monkeypatch):
    """18 Sep 2026: NHC dropped AL98 for AL99. NRL listed both, the 14:30Z
    outlook named AL99 alone, the storm globe's page drew AL99 alone -- and
    the Specialty hub's pickable dots and the surface analysis's symbols,
    which read active_systems() raw, still showed AL98."""
    monkeypatch.setattr(G, "active_systems", lambda timeout=25: [
        _sys("WP242026", "WP"),
        _invest("AL982026", born="2026-09-16T12:00Z"),
        _invest("AL992026", born="2026-09-17T12:00Z")])
    monkeypatch.setattr(G, "genesis_areas", lambda timeout=25: {"text": {
        "Atlantic": {"issued": "2026-09-18T14:30Z", "areas": {"1": {
            "title": "Eastern Subtropical Atlantic (AL99)",
            "body": "Showers and thunderstorms are becoming better organized."}}}}})
    assert [st["id"] for st in G.live_systems()] == ["WP242026", "AL992026"]
    # the outlook did not come back: it cannot say, and the invest stays
    monkeypatch.setattr(G, "genesis_areas", lambda timeout=25: {"text": {}})
    assert "AL982026" in [st["id"] for st in G.live_systems()]

    def boom(*a, **k):
        raise RuntimeError("feed down")
    monkeypatch.setattr(G, "drop_unnamed_invests", boom)
    assert len(G.live_systems()) == 3, "a failed filter must not cost a live storm"


def test_every_drawer_of_live_storms_reads_the_filtered_list():
    """The two that did not, by name: a new caller of active_systems() that
    draws or builds from it belongs here too."""
    import inspect
    import fb_sfc_analysis
    assert "live_systems(" in inspect.getsource(fb_sfc_analysis.storms)
    import frostbyte_gui
    src = inspect.getsource(frostbyte_gui.WeatherLauncherApp._specialty_storms_refresh)
    assert "live_systems()" in src and "active_systems()" not in src.replace(
        "not active_systems", "")


# ---------------------------------------------------------------------------
# The payload
# ---------------------------------------------------------------------------
@pytest.fixture
def payload(stubbed, monkeypatch):
    """A two-storm world with an invest and a genesis area, no fields."""
    monkeypatch.setattr(G, "active_systems",
                        lambda timeout=25: [_sys("AL052026", "AL"),
                                            _sys("WP122026", "WP"),
                                            _sys("AL972026", "AL",
                                                 invest=True)])
    monkeypatch.setattr(
        G, "genesis_areas",
        lambda timeout=25: {
            "areas": [{"pts": [[-40.0, 12.0], [-30.0, 12.0], [-30.0, 18.0],
                               [-40.0, 18.0]], "d2": 20, "d7": 60,
                       "basin": "Atlantic"}],
            "points": [{"lon": -35.0, "lat": 15.0, "d2": 0, "d7": 0,
                        "basin": "Atlantic"}]})
    # JTWC's outlook read for real, off a real bulletin -- never off JTWC's
    # server in the middle of a test run
    import test_jtwc_stwa as T
    monkeypatch.setattr(
        G, "_fetch_jtwc_outlook",
        lambda url, timeout=20: (T.ALERT_AND_CANCEL_2024 if "abpw" in url
                                 else ""))
    monkeypatch.setattr(G, "_fetch_jtwc_tcfa", lambda url, timeout=20: "")
    monkeypatch.setattr(G, "env_tiles", lambda which=(), progress=None: [])
    return G.build_payload(env=False, decks=True)


def test_the_payload_is_json_clean(payload):
    """A NaN reaching the page is not JSON and takes the whole map down with
    it -- every number goes through _f for exactly that reason.

    Walked structurally rather than grepped: the terrain rides as base64 and
    the letters N-a-N turn up in it by chance about as often as any other
    three, so a substring test fails on a perfectly good payload."""
    import math

    def walk(o, where="payload"):
        if isinstance(o, float):
            assert math.isfinite(o), f"{where} is {o}"
        elif isinstance(o, dict):
            for k, v in o.items():
                walk(v, f"{where}.{k}")
        elif isinstance(o, (list, tuple)):
            for i, v in enumerate(o):
                walk(v, f"{where}[{i}]")

    walk(payload)
    json.dumps(payload, allow_nan=False)      # the encoder's own verdict


def test_the_payload_says_it_is_a_picker(payload):
    """meta.pick is what arms the viewer's click; without it the globe is a
    map you can read and not one you can pick from."""
    assert payload["meta"]["pick"] is True
    assert payload["meta"]["counts"] == {"storms": 2, "invests": 1,
                                         "areas": 1, "jtwc": 2, "tcfa": 0}


def test_bare_relief_is_asked_for_by_the_storm_page_only(payload):
    """The mesoanalysis rule is that ground with no tile stays background, so
    an un-built region reads as ABSENT. A storm map inverts it -- bare ocean
    is the answer there -- and it has to say so rather than the viewer
    guessing from the payload's shape."""
    assert payload["meta"]["bare_relief"] is True
    # and the field pages never set it, so the mesoanalysis rule stands
    plain = fb_meso_web.payload([], meta={"title": "x"})
    assert "bare_relief" not in plain["meta"]


def test_invests_are_flagged_for_the_launcher(payload):
    """TC Discussion covers named systems but not invests, and the launcher
    already keys on the 90-series. The map has to carry the same flag."""
    inv = [s for s in payload["storms"] if s["invest"]]
    assert [s["id"] for s in inv] == ["AL972026"]


def test_the_theme_rides_every_payload(payload):
    assert payload["theme"]["ramp"], "an emit without the suite's look"


def test_jtwcs_outlook_rides_the_payload(payload):
    """The JTWC basins' genesis layer ships beside NHC's."""
    jt = payload["jtwc"]
    assert [a["invest"] for a in jt["areas"]] == ["98W", "99W"]
    assert "ABPW10" in jt["bulletins"]
    assert "JTWC outlooks" in payload["meta"]["source"]


# ---------------------------------------------------------------------------
# The viewer, censused under node
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


def _run(html_path, script, width=1280, height=800):
    """Run `script` against the emitted page with the viewer loaded as `r`.
    Prints JSON; returns it."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    // The relief is a data: URI decoded through an Image, which the harness
    // has no decoder for -- so the terrain never lands and every assertion
    // below is about the GEOMETRY drawn over it.
    global.Image = function () {
      this.onload = null; this.onerror = null;
      Object.defineProperty(this, 'src', {set: function () {}});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    const CAT = ["#00BFFF","#00FA9A","#FFD700","#FFA500","#FF4500",
                 "#DA70D6","#000000"];
    function reset() { r.el('cv')._ctx.ops.length = 0; }
    function census() {
      const ops = r.ops('cv');
      return {
        markers: ops.filter(o => o.op === 'fill' && CAT.includes(o.fill)).length,
        track:   ops.filter(o => o.op === 'stroke' && CAT.includes(o.stroke)).length,
        // The cone's own line: white at 1.5 px. Colour alone is not a
        // signature -- the key isotherm's casing is the same white, three
        // times as wide -- so the width is part of the test.
        cone:    ops.filter(o => o.op === 'stroke' &&
                                 o.stroke === 'rgba(255,255,255,.85)' &&
                                 Math.abs(o.lw - 1.5) < 0.01).length,
        ens:     ops.filter(o => o.op === 'stroke' &&
                                 o.stroke === 'rgba(235,245,255,.42)').length,
        det:     ops.filter(o => o.op === 'stroke' &&
                                 o.stroke === 'rgba(200,215,235,.75)').length,
        cons:    ops.filter(o => o.op === 'stroke' && o.stroke === '#41E4FF').length,
        // NHC's areas wash at .20 and JTWC's rings at .16, in the same
        // three colors (and cyan for a subtropical ring)
        gtwo:    ops.filter(o => o.op === 'fill' &&
                                 /^rgba\\((255,69,0|255,149,0|255,214,64),\\.20\\)$/
                                   .test(String(o.fill))).length,
        // JTWC's alert box, and the line down its middle: its crimson, at
        // each one's weight
        tcfa:    ops.filter(o => o.op === 'stroke' && o.stroke === '#FF5C8A' &&
                                 Math.abs(o.lw - 3.0) < 0.01).length,
        tcfaAxis: ops.filter(o => o.op === 'stroke' && o.stroke === '#FF5C8A' &&
                                  Math.abs(o.lw - 1.5) < 0.01).length,
        jtwc:    ops.filter(o => o.op === 'fill' &&
                                 /^rgba\\((255,69,0|255,149,0|255,214,64|0,229,255),\\.16\\)$/
                                   .test(String(o.fill))).length,
        labels:  ops.filter(o => o.op === 'fillText').map(o => String(o.args[0])),
        dashed:  ops.filter(o => o.op === 'setLineDash' &&
                                 (o.args[0] || []).length).length,
      };
    }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(html_path)), width, height,
           script)
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """A storm page with everything on it: two named systems with tracks,
    forecasts, cones and a mixed guidance set, an invest, a genesis area, and
    two switchable environment fields."""
    import numpy as np
    lon = np.arange(-180, 180, 2.0)
    lat = np.arange(-70, 70, 2.0)
    gx, gy = np.meshgrid(lon, lat)

    def _field(label, key, lo, hi, color):
        t = fb_meso_web.tile(
            gx, gy, None, None, name=label, source="fixture",
            field=np.hypot(gx / 40.0, gy / 20.0) * (hi - lo) / 4.0 + lo,
            fmeta={"label": label, "lo": lo, "hi": hi,
                   "ramp": [color, color], "ticks": [lo, hi]},
            step_deg=2.0)
        t["layer"] = key
        t["layer_label"] = label.split()[0]
        return t

    def _iso(levels, key=26.0):
        """A few whole-world isolines, as the SST tile ships them -- with
        the builder's key line flagged the way fb_storm_globe flags 26 C."""
        out = []
        for v in levels:
            ln = {"v": float(v),
                  "pts": [[float(x), float(v) - 10.0]
                          for x in range(-170, 175, 5)]}
            if abs(float(v) - key) < 1e-6:
                ln["key"] = True
            out.append(ln)
        return out

    def _storm(sid, name, lon0, lat0, invest=False):
        return {
            "id": sid, "name": name, "agency": "NHC", "basin": sid[:2],
            "cls": "HU", "lat": lat0, "lon": lon0, "vmax": 95, "mslp": 960,
            "mdir": "WNW", "mkt": 12, "adv": "3", "invest": invest,
            "cycle": "28/18Z",
            "hist": [[lon0 - i * 1.5, lat0 - i * 0.9, 50 + i * 12]
                     for i in range(5)][::-1],
            # ...each with the wind field forecast FOR it, shrinking with
            # tau, which is what makes drawing them per tau worth doing
            "fcst": [{"tau": t, "lon": lon0 + t * 0.04, "lat": lat0 + t * 0.05,
                      "vmax": 95,
                      "radii": ({"34": [120 - t, 100 - t, 80 - t, 90 - t]}
                                if t < 72 else {})}
                     for t in (0, 24, 48, 72)],
            "cone": [[lon0 - 3, lat0 - 2], [lon0 + 5, lat0 + 3],
                     [lon0 + 4, lat0 + 6], [lon0 - 5, lat0 + 2]],
            "cone_src": "NHC" if sid.startswith("AL") else "approx",
            "r34": [[lon0 - 6, lat0 - 4], [lon0 + 8, lat0 + 5],
                    [lon0 + 7, lat0 + 9], [lon0 - 8, lat0 + 4]],
            "r34_src": "forecast",
            "members": [
                {"tech": "AVNO", "kind": "det",
                 "pts": [[lon0, lat0], [lon0 + 3, lat0 + 4]]},
                {"tech": "TVCN", "kind": "cons",
                 "pts": [[lon0, lat0], [lon0 + 2, lat0 + 4]]},
                {"tech": "AP01", "kind": "ens",
                 "pts": [[lon0, lat0], [lon0 + 4, lat0 + 5]]},
                {"tech": "AP02", "kind": "ens",
                 "pts": [[lon0, lat0], [lon0 + 1, lat0 + 5]]},
            ],
            "radii": {"34": [120, 100, 80, 90], "50": [60, 50, 40, 45],
                      "64": [30, 25, None, 20]},
        }

    # 99W's alert box, built the way the builder builds one
    _box = G._tcfa_box(((15.0, 136.0), (16.0, 131.0)), 120)
    sst_tile = _field("Sea Surface Temperature (°C)", "sst", 0, 34,
                      [40, 90, 160])
    sst_tile["iso"] = _iso(range(0, 34, 2))
    sst_tile["iso_unit"] = "°C"
    pay = {
        "meta": {"title": "Tropical Systems — Worldwide", "source": "fixture",
                 "valid": "28 Aug 2026 1800Z", "bare_relief": True,
                 "pick": True,
                 "counts": {"storms": 2, "invests": 1, "areas": 1}},
        "theme": fb_meso_web.theme(),
        "tiles": [sst_tile,
                  _field("200–850 mb Shear (kt)", "shear", 0, 40,
                         [200, 90, 40])],
        "storms": [_storm("AL052026", "TESTA", -60.0, 20.0),
                   _storm("AL062026", "TESTB", -40.0, 14.0),
                   _storm("AL972026", "INVEST", -25.0, 11.0, invest=True)],
        "gtwo": {"areas": [{"pts": [[-45.0, 5.0], [-35.0, 5.0], [-35.0, 9.0],
                                    [-45.0, 9.0]],
                            "d2": 20, "d7": 70, "r2": "low", "r7": "high",
                            "basin": "Atlantic", "area": "1",
                            "tkey": "Atlantic", "atcf": "AL"}],
                 "points": [{"lon": -50.0, "lat": 7.0, "d2": 0, "d7": 0,
                             "r2": "low", "r7": "high",
                             "basin": "Atlantic", "area": "1",
                             "tkey": "Atlantic", "atcf": "AL"}],
                 "lines": [{"pts": [[-50.0, 7.0], [-44.0, 6.5], [-40.0, 6.0]],
                            "basin": "Atlantic", "area": "1"}],
                 "text": {"Atlantic": {
                     "product": "MIATWOAT", "basin": "Atlantic",
                     "office": ["NWS National Hurricane Center Miami FL"],
                     "issued_local": "200 PM EDT Fri Aug 28 2026",
                     "issued": "2026-08-28T18:00Z",
                     "scope": "For the North Atlantic",
                     "forecaster": "Beven",
                     "areas": {"1": {
                         "title": "Central Tropical Atlantic",
                         "body": ("A tropical wave is producing a broad area "
                                  "of\nshowers and <thunderstorms>.\n"
                                  "* Formation chance through 48 hours"
                                  "...low...20 percent.\n"
                                  "* Formation chance through 7 days"
                                  "...high...70 percent.")}}}}},
        "jtwc": {"areas": [{
                     "key": "ABPW10 1.B.(2)", "bulletin": "ABPW10",
                     "para": "1.B.(2)", "region": "Western North Pacific",
                     "basin": "WP", "invest": "99W", "kind": "tropical",
                     "lon": 135.0, "lat": 15.0, "placed": "current",
                     "potential": "HIGH", "trend": "upgraded",
                     "tcfa": "WTPN21 PGTW 281530",
                     "pts": G._nm_ring(135.0, 15.0, G.JTWC_RING_NM),
                     "text": ("AN AREA OF CONVECTION (INVEST 99W) HAS "
                              "PERSISTED NEAR 15.0N\n135.0E. THE POTENTIAL "
                              "FOR THE DEVELOPMENT OF A SIGNIFICANT\n"
                              "TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS IS "
                              "UPGRADED TO HIGH."),
                     "alert": "ABPW10 1.B.(2) TCFA"}],
                 "alerts": [{
                     "key": "ABPW10 1.B.(2) TCFA", "area": "ABPW10 1.B.(2)",
                     "invest": "99W", "region": "Western North Pacific",
                     "basin": "WP", "bulletin": "ABPW10",
                     "header": "WTPN21 PGTW 281530",
                     "issued": "2026-08-28T15:30Z",
                     "expires": "2026-08-29T15:30Z",
                     "reissued": False, "corrected": False,
                     "shape": "line", "width_nm": 120,
                     "line": [[136.0, 15.0], [131.0, 16.0]], "point": [],
                     "center": [135.0, 15.0],
                     "motion": "MOVING WESTWARD AT 10 KNOTS",
                     "winds": "20 TO 25 KNOTS", "window": "12 TO 24 HOURS",
                     "pts": _box[0], "axis": _box[1],
                     "summary": ("FORMATION OF A SIGNIFICANT TROPICAL CYCLONE "
                                 "IS POSSIBLE WITHIN\n120 NM EITHER SIDE OF A "
                                 "LINE FROM 15.0N 136.0E TO 16.0N 131.0E\n"
                                 "WITHIN THE NEXT 12 TO 24 HOURS."),
                     "expiry": ("THIS ALERT WILL BE REISSUED, UPGRADED TO "
                                "WARNING OR CANCELLED BY\n291530Z."),
                     "url": ("https://www.metoc.navy.mil/jtwc/products/"
                             "wp9926web.txt")}],
                 "bulletins": {"ABPW10": {
                     "header": "ABPW10 PGTW 281530",
                     "issued": "2026-08-28T15:30Z",
                     "valid": ["2026-08-28T15:30Z", "2026-08-29T06:00Z"],
                     "reissued": True, "corrected": False}}},
    }
    out = tmp_path_factory.mktemp("sg") / "storm_globe.html"
    return fb_meso_web.write_viewer(pay, str(out))


def test_cat_5_is_the_suites_own_black(page):
    """fb_track_web.CATEGORY_COLORS and tropical_atl.get_category_color both
    give Cat 5 black. The first cut here substituted a magenta of its own,
    which is exactly the hand-copied drift the suite keeps warning about --
    a dot on the globe has to be the colour the drawn map gives the same
    storm.

    Black on a dark map only works if the CASING flips, so that is pinned
    too: light ink under the dark fill, dark ink under the bright ones."""
    got = _run(page, r"""
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.storms[0].vmax = 145;          // Cat 5
      d.storms[0].hist = [[-62,19,150],[-61,19.5,148],[-60,20,145]];
      d.storms[1].vmax = 90;           // Cat 2, for the contrast
      r.window.FB_LOAD(d);
      const ops = r.ops('cv');
      const black = ops.filter(o => o.op === 'fill' && o.fill === '#000000');
      // the ring/segment stroked immediately around a black fill
      const lightCase = ops.filter(o => o.op === 'stroke' &&
        String(o.stroke).indexOf('rgba(255,255,255') === 0).length;
      const darkCase = ops.filter(o => o.op === 'stroke' &&
        String(o.stroke).indexOf('rgba(0,0,0') === 0).length;
      console.log(JSON.stringify({black: black.length,
                                  light: lightCase, dark: darkCase}));
    """)
    assert got["black"] > 0, "no Cat 5 was drawn in the suite's black"
    assert got["light"] > 0, "a black storm was cased in black"
    assert got["dark"] > 0, "the bright categories lost their dark casing"


def test_the_globe_opens_with_the_systems_on_it(page):
    got = _run(page, "console.log(JSON.stringify(census()));")
    assert got["markers"] >= 2, "no cyclone glyphs were drawn"
    assert got["track"] >= 4, "the best track is not colored by intensity"
    assert got["cone"] >= 1
    assert got["gtwo"] == 1


def test_the_labels_name_the_systems(page):
    got = _run(page, "console.log(JSON.stringify(census().labels));")
    joined = " ".join(got)
    assert "TESTA" in joined and "TESTB" in joined


def test_the_plume_is_off_until_it_is_asked_for(page):
    """Three guidance classes ship with every storm and a map that opened
    with all of them on would be a ball of string. They are switches."""
    got = _run(page, """
      const a = census();
      reset(); r.window.FB_LAYER('ens', true);  const b0 = census();
      reset(); r.window.FB_LAYER('det', true);  const c0 = census();
      reset(); r.window.FB_LAYER('cons', true); const d0 = census();
      console.log(JSON.stringify([a.ens, b0.ens, c0.det, d0.cons]));
    """)
    off, ens, det, cons = got
    assert off == 0, "the ensemble drew before anyone asked for it"
    assert ens > 0 and det > 0 and cons > 0


def test_every_layer_switch_changes_what_is_drawn(page):
    """The census IS the test: a switch that flips a flag and draws the same
    frame is a switch that does nothing, and it would look fine."""
    got = _run(page, """
      const on = census();
      reset(); r.window.FB_LAYER('storms', false); const noStorm = census();
      r.window.FB_LAYER('storms', true);
      reset(); r.window.FB_LAYER('cone', false); const noCone = census();
      r.window.FB_LAYER('cone', true);
      reset(); r.window.FB_LAYER('gtwo', false); const noG = census();
      // Storm NAMES, not every string on the canvas: the colorbar keeps
      // labeling its own field whatever the storms are doing.
      const named = t => t.filter(x => /TEST|INVEST/.test(x)).length;
      console.log(JSON.stringify({on: [on.markers, on.cone, on.gtwo],
        noStorm: [noStorm.markers, noStorm.track, named(noStorm.labels)],
        noCone: noCone.cone, noG: noG.gtwo}));
    """)
    assert got["on"][0] > 0 and got["on"][1] > 0 and got["on"][2] > 0
    assert got["noStorm"] == [0, 0, 0], "storms off still drew storms"
    assert got["noCone"] == 0
    assert got["noG"] == 0


def test_a_dateline_storms_track_survives_the_deep_zoom(page):
    """The storm layer is the one geometry on this page that is UNWRAPPED —
    _unwrap puts a West Pacific track in one continuous frame, so 175E to
    175W ships as 175 .. 185. The sphere's trigonometry does not care, and
    the wheel now NEVER leaves the sphere (Evan, 2026-09-06: "i want it a
    GLOBE completely" — the storm page's glide into the flat sector went
    the way the field globe's already had). So the claim this pins moved
    with the behavior: twenty notches deep over the dateline, the page is
    still orthographic and the unwrapped track still draws on screen, in
    its category colors, with the intensity each vertex carries.
    """
    got = _run(page, """
      const cv = r.el('cv');
      // CAT is already declared by the harness preamble
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.storms = [{
        id:"WP992026", name:"DATELINE", agency:"JTWC", basin:"WP", cls:"TS",
        lat:38.0, lon:-178.0, vmax:55, mslp:990, invest:false,
        hist:[[174,36,40],[178,37,45],[182,38,55]],
        fcst:[], cone:[], cone_src:"", members:[], radii:{}}];
      d.gtwo = {areas:[], points:[], lines:[]};
      r.window.FB_LOAD(d);
      function track() {
        const ops = r.ops('cv');
        let pend = [], on = 0, all = 0;
        for (const o of ops) {
          if (o.op === 'moveTo' || o.op === 'lineTo') pend.push(o.args);
          else if (o.op === 'stroke' && CAT.includes(o.stroke)) {
            for (const a of pend) {
              all++;
              if (a[0] >= 0 && a[0] <= 1280 && a[1] >= 0 && a[1] <= 800) on++;
            }
            pend = [];
          } else if (o.op === 'beginPath') pend = [];
        }
        return {on: on, all: all};
      }
      // ASK FOR A FRAME, don't push a switch and hope. Pushing a layer
      // where it already is repaints nothing (meso_globe's setLayer), so
      // FB_LAYER('names', true) over names-already-on cleared the ops and
      // recorded an empty frame -- every count below came back 0. FB_DRAW
      // is the page's own "paint me one, now", added for exactly these
      // callers.
      function frame() {
        r.el('cv')._ctx.ops.length = 0;
        r.window.FB_DRAW();
        return track();
      }
      const sphere = frame();
      // spin to face the dateline, release the drag, then scroll DEEP —
      // the wheel must keep the sphere the whole way down
      // a drag turns the sphere by pixels / radius: 533 px was measured on
      // a disc of 368 px (0.46 of an 800 px pane), so scale it to the one
      // this page fits now
      const g0 = r.window.FB_GLOBE_CENTER();
      const dx = Math.round(533 * g0[2] / 368);
      cv.dispatch('mousedown', {clientX: 200, clientY: 400});
      cv.dispatch('mousemove', {clientX: 200 + dx, clientY: 400});
      r.fire('mouseup', {});
      const facing = frame();
      // Every notch repaints on the spot, and the recorder keeps every op of
      // every frame: twenty notches deep is some twelve million ops, about
      // 2.8 GB, more than the heap node sizes for itself under a 9 GB memory
      // cap. Only the last frame is measured, so forget each one as it lands.
      // the disc's center, not the pane's: the globe sits above a bottom
      // band when the colorbar cannot fit beside it (meso_globe globeBand)
      const cy = r.window.FB_GLOBE_CENTER()[1];
      for (var i = 0; i < 20; i++) {
        cv.dispatch('wheel', {deltaY: -120, clientX: 640, clientY: cy,
                              preventDefault: function () {}});
        r.reset();
      }
      const deep = frame();
      cv.dispatch('mousemove', {clientX: 640, clientY: cy});
      console.log(JSON.stringify({sphere: sphere, facing: facing,
                                  deep: deep,
                                  view: r.window.FB_VIEW(),
                                  hud: r.el('hud').textContent.slice(0, 30)}));
    """)
    assert "DATELINE" in got["hud"], (
        "the test never reached the storm: %r" % (got["hud"],))
    assert got["sphere"]["on"] > 0 and got["facing"]["on"] > 0
    assert got["view"]["mode"] == "ortho", (
        "twenty notches in and the storm page stopped being a globe: %r"
        % (got["view"],))
    # the colored segments still exist at all -- inFrame must copy the whole
    # vertex, because the third element is the intensity each one is drawn in
    assert got["deep"]["all"] > 0, (
        "the track's intensity was lost at depth, so nothing drew in "
        "its category color")
    assert got["deep"]["on"] > 0, (
        "the dateline track projected entirely off-screen: %r" % (got,))


def test_the_motion_arrow_is_drawn_with_a_head(page):
    """The shaft alone reads as a boundary; the head is what makes it a
    forecast of movement. It goes on the last visible segment so it lands
    where NHC put it, not where the polyline was thinned to."""
    got = _run(page, """
      function reset() { r.el('cv')._ctx.ops.length = 0; }
      function amber() {
        const ops = r.ops('cv');
        return {shaft: ops.filter(o => o.op === 'stroke' &&
                                       o.stroke === '#FFB020' &&
                                       Math.abs(o.lw - 2.2) < 0.01).length,
                head: ops.filter(o => o.op === 'fill' &&
                                      o.fill === '#FFB020').length};
      }
      const on = amber();
      reset(); r.window.FB_LAYER('gtwo', false); const off = amber();
      console.log(JSON.stringify({on: on, off: off}));
    """)
    assert got["on"]["shaft"] > 0, "no motion arrow was drawn"
    assert got["on"]["head"] > 0, "the arrow has no head"
    assert got["off"] == {"shaft": 0, "head": 0}, (
        "the arrow outlived the genesis switch")


def test_genesis_areas_survive_the_storm_switch(page):
    """They are a different claim about a different thing -- switching the
    cyclones off must not take the outlook with them."""
    got = _run(page, """
      r.window.FB_LAYER('gtwo', true);
      reset(); r.window.FB_LAYER('storms', false);
      console.log(JSON.stringify(census().gtwo));
    """)
    assert got == 1


def test_the_environment_fill_is_one_of_two_not_both(page):
    """Two fields ship. Painting both would stack an SST map under a shear
    map and call the result neither, so the tiles are a switched set."""
    got = _run(page, """
      function bar() {
        return census().labels.filter(t => /Temperature|Shear/.test(t));
      }
      const sst = bar();
      reset(); r.window.FB_LAYER('env', 'shear'); const sh = bar();
      reset(); r.window.FB_LAYER('env', 'none');  const none = bar();
      console.log(JSON.stringify([sst, sh, none]));
    """)
    sst, shear, none = got
    assert sst and "Temperature" in sst[0], sst
    assert shear and "Shear" in shear[0], shear
    assert none == [], "env=none still painted a field"


def test_the_chosen_field_survives_a_staged_rebuild(page):
    """THE BUG. The build ships twice — systems first with no fields, the
    fields folded in a minute later — so a payload with no layered tiles is
    NOT the reader choosing terrain. The old code let one write
    LY.env = "none" and guarded the restore on a flag that latched true
    after the first full build, so every Refresh knocked the ocean off and
    stage two decided the reader had wanted it off. It stayed off.

    LY.env is intent now: only an explicit pick writes it."""
    got = _run(page, """
      const full = JSON.parse(r.doc.getElementById('fb-data').textContent);
      const bare = JSON.parse(JSON.stringify(full));
      bare.tiles = [];                    // exactly what stage one ships
      const env = () => r.window.FB_LAYER().env;
      const seq = {};
      seq.first = env();
      r.window.FB_LOAD(bare);  seq.midRefresh = env();
      r.window.FB_LOAD(full);  seq.afterRefresh = env();
      r.window.FB_LAYER('env', 'shear');
      r.window.FB_LOAD(bare);  r.window.FB_LOAD(full);
      seq.keptChoice = env();
      r.window.FB_LAYER('env', 'none');
      r.window.FB_LOAD(bare);  r.window.FB_LOAD(full);
      seq.keptNone = env();
      console.log(JSON.stringify(seq));
    """)
    assert got["first"] == "sst"
    assert got["midRefresh"] == "sst", (
        "a field-less stage overwrote the reader's choice")
    assert got["afterRefresh"] == "sst", (
        "the overlay never came back after a refresh: %r" % (got,))
    assert got["keptChoice"] == "shear", (
        "a deliberate pick was lost across a rebuild: %r" % (got,))
    assert got["keptNone"] == "none", (
        "an explicit 'terrain' was overridden: %r" % (got,))


def test_the_rack_shows_what_is_painted_not_what_is_wanted(page):
    """Intent and reality differ while a rebuild is in flight. The radio has
    to say terrain when terrain is what is on the map, or it points at a
    field nobody can see."""
    got = _run(page, """
      const full = JSON.parse(r.doc.getElementById('fb-data').textContent);
      const bare = JSON.parse(JSON.stringify(full));
      bare.tiles = [];
      function checked() {
        const m = /data-v="([a-z]*)" data-t="radio"><input type="radio"[^>]*checked/
                  .exec(r.el('lay').innerHTML);
        return m ? m[1] : null;
      }
      r.window.FB_LOAD(bare);
      const during = [checked(), r.window.FB_LAYER().env];
      r.window.FB_LOAD(full);
      const after = [checked(), r.window.FB_LAYER().env];
      console.log(JSON.stringify({during: during, after: after}));
    """)
    assert got["during"] == ["none", "sst"], (
        "the rack advertised a field that was not on the map: %r" % (got,))
    assert got["after"] == ["sst", "sst"], got


def test_sst_is_what_a_tropical_map_opens_on(page):
    """Tiles are ordered by AREA for painting, so 'the first tagged tile'
    would let whichever field covered more of the planet decide the opening
    view. The water is what this map is read over."""
    got = _run(page, "console.log(JSON.stringify(r.window.FB_LAYER().env));")
    assert got == "sst"


def test_the_34kt_envelope_draws_under_the_cone_and_switches(page):
    """It wears the 34 kt ring's own yellow so the pair reads as one claim
    about one wind speed, and it sits BENEATH the cone because the cone is
    the tighter and more authoritative claim."""
    got = _run(page, """
      function reset() { r.el('cv')._ctx.ops.length = 0; }
      function env() {
        const ops = r.ops('cv');
        return {line: ops.filter(o => o.op === 'stroke' &&
                                      o.stroke === '#FFD400' &&
                                      Math.abs(o.lw - 1.9) < 0.01).length,
                fill: ops.filter(o => o.op === 'fill' &&
                                 String(o.fill).indexOf('255,212,0') > 0).length,
                // where the envelope sits relative to the cone in paint order
                firstEnv: ops.findIndex(o => o.op === 'stroke' &&
                          o.stroke === '#FFD400' &&
                          Math.abs(o.lw - 1.9) < 0.01),
                firstCone: ops.findIndex(o => o.op === 'stroke' &&
                          o.stroke === 'rgba(255,255,255,.85)' &&
                          Math.abs(o.lw - 1.5) < 0.01)};
      }
      // Switch first, THEN clear and ask for a frame: a push that changes
      // nothing paints nothing (see the dateline test), and r34 opens on.
      r.window.FB_LAYER('r34', true);
      reset(); r.window.FB_DRAW(); const on = env();
      r.window.FB_LAYER('r34', false);
      reset(); r.window.FB_DRAW(); const off = env();
      console.log(JSON.stringify({on: on, off: off}));
    """)
    assert got["on"]["line"] > 0, "no 34 kt envelope was drawn"
    assert got["on"]["fill"] > 0, "the envelope has no wash"
    assert got["off"]["line"] == 0, "the envelope outlived its switch"
    assert got["on"]["firstEnv"] < got["on"]["firstCone"], (
        "the envelope painted over the cone rather than under it")


def test_the_radii_ladder_is_yellow_orange_red(page):
    """34 / 50 / 64 kt, and none of them in a colour the intensity legend
    already owns. tropical_atl rings 34 kt #FFD400 and 64 kt #FF3B3B; the
    50 kt rung takes the shear ladder's orange between them."""
    got = _run(page, r"""
      r.el('cv')._ctx.ops.length = 0;
      r.window.FB_LAYER('radii', true);
      const ops = r.ops('cv');
      const seen = {};
      ['#FFD400','#FF9500','#FF3B3B'].forEach(c => {
        seen[c] = ops.filter(o => o.op === 'stroke' && o.stroke === c).length;
      });
      // the TS green must not be carrying a wind radius any more
      seen.green = ops.filter(o => o.op === 'stroke' &&
                                   o.stroke === '#00FA9A' &&
                                   Math.abs(o.lw - 1.3) < 0.01).length;
      console.log(JSON.stringify(seen));
    """)
    assert got["#FFD400"] > 0 and got["#FF9500"] > 0 and got["#FF3B3B"] > 0, got
    assert got["green"] == 0, (
        "34 kt is still drawn in the intensity legend's TS green")


def test_an_approximate_cone_is_drawn_dashed(page):
    """A swept cone is not NHC's cone, and the map must not let the two look
    alike: NHC's is solid, a cone this module swept itself is dashed.

    IT USED TO PIN NEITHER HALF. The assertion was `census().dashed > 0`,
    which counts every setLineDash with a pattern anywhere in the frame --
    and the shared fixture has no approximate cone in it at all. Every
    storm on it is an AL id and the builder reads `"NHC" if
    sid.startswith("AL") else "approx"`, so all three cones are NHC's and
    all three are correctly solid. The count came back positive off the
    forecast tracks and the hazard lines, and it would have stayed
    positive with every cone on the page drawn solid -- more so now that
    the state boundaries are dash-dot too.

    So the storm carries its own cone_src here rather than borrowing the
    fixture's, and the two are measured AGAINST EACH OTHER in one frame:
    the dash that was in force when each cone's own line (white, 1.5 px)
    was stroked. One storm swept, one from NHC, one frame, and the pattern
    has to tell them apart.
    """
    got = _run(page, """
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.storms[0].cone_src = "NHC";      // TESTA, as the fixture has it
      d.storms[1].cone_src = "approx";   // TESTB, swept by this module
      d.storms[2].invest = false;        // keep the invest's cone out of it
      d.storms[2].cone = [];
      r.window.FB_LOAD(d);
      r.window.FB_LAYER('cone', true);
      reset(); r.window.FB_DRAW();
      let dash = [], hits = [];
      for (const o of r.ops('cv')) {
        if (o.op === 'setLineDash') dash = o.args[0] || [];
        else if (o.op === 'stroke' && o.stroke === 'rgba(255,255,255,.85)'
                 && Math.abs(o.lw - 1.5) < 0.01) hits.push(dash.slice());
      }
      console.log(JSON.stringify(hits));
    """)
    assert len(got) == 2, ("expected one cone per storm, got %r" % (got,))
    solid = [h for h in got if not h]
    dashed = [h for h in got if h]
    assert len(dashed) == 1, (
        "the swept cone was drawn solid, like NHC's: %r" % (got,))
    assert len(solid) == 1, (
        "NHC's own cone was drawn dashed, like a swept one: %r" % (got,))


def test_the_terrain_carries_the_map_when_the_fill_is_off(page):
    """The bug this pins, at both depths.

    The mesoanalysis viewer only ever paints ground UNDER a field: fieldRGBA
    answers from the tile stack, and the composite sheet is built out of
    tiles. Switch a storm page's environment fill off and there are no tiles
    at all -- so the first cut opened on coastlines over black, with the
    relief decoded, in memory, and never asked for.

    The sphere's value path has to reach the ground on its own, at world
    scale and zoomed sixteen notches deep (the wheel keeps the sphere now;
    the glide is gone). `drawImage` is the tell: it is the blit at the end
    of drawOrthoField, and with no tiles and no terrain there is nothing
    to blit.
    """
    got = _run(page, """
      const cv = r.el('cv');
      function blits() {
        return r.ops('cv').filter(o => o.op === 'drawImage').length;
      }
      function reset() { cv._ctx.ops.length = 0; }
      r.window.FB_LAYER('env', 'none');
      reset(); r.window.FB_DRAW();
      const ortho = blits();
      // scroll DEEP — the page must still be the sphere down there. Each
      // notch repaints, so the recorder is cleared as they land (see the
      // dateline test): sixteen deep frames kept is near two gigabytes.
      for (var i = 0; i < 16; i++) {
        cv.dispatch('wheel', {deltaY: -120, clientX: 470, clientY: 540,
                              preventDefault: function () {}});
        r.reset();
      }
      reset(); r.window.FB_DRAW();                  // force one clean frame
      const deep = blits();
      r.window.FB_LAYER('env', 'sst');
      reset(); r.window.FB_DRAW();
      const withFill = blits();
      console.log(JSON.stringify({ortho: ortho, deep: deep,
                                  mode: r.window.FB_VIEW().mode,
                                  withFill: withFill}));
    """)
    assert got["ortho"] > 0, "the sphere painted nothing with the fill off"
    assert got["mode"] == "ortho", (
        "sixteen notches in and the storm page left the sphere: %r"
        % (got["mode"],))
    assert got["deep"] > 0, "the deep sphere painted nothing with the fill off"
    assert got["withFill"] > 0, "switching a field back on stopped the paint"


def test_the_pick_is_held_until_it_is_collected(page):
    """The launcher POLLS the page. A pick has to survive until Qt asks for
    it -- a page-ready race can only ever lose a click -- and it must be
    handed over exactly once so a pick cannot be applied twice."""
    got = _run(page, """
      const before = r.window.FB_TAKE_PICK();
      console.log(JSON.stringify([before]));
    """)
    assert got == [None]


def test_right_clicking_a_system_asks_for_the_agencys_words(page):
    """The map can say where a storm is and how far apart the models are; it
    cannot say the center is exposed to the southwest. That is in the
    discussion, and the discussion is a right-click from the dot.

    Handed over exactly once, like the pick: the launcher POLLS, and a
    request collected twice would open the same window twice."""
    got = _run(page, """
      const cv = r.el('cv');
      let spot = null;
      outer:
      for (var y = 20; y < 780; y += 7) {
        for (var x = 20; x < 1260; x += 7) {
          cv.dispatch('mousemove', {clientX: x, clientY: y});
          if (r.el('hud').textContent.indexOf('right-click') >= 0) {
            spot = [x, y]; break outer;
          }
        }
      }
      let prevented = false;
      cv.dispatch('contextmenu', {clientX: spot[0], clientY: spot[1],
                                  preventDefault: function () {
                                    prevented = true;
                                  }});
      const first = r.window.FB_TAKE_TEXT();
      const second = r.window.FB_TAKE_TEXT();
      console.log(JSON.stringify({spot: spot, prevented: prevented,
                                  first: first, second: second,
                                  hud: r.el('hud').textContent}));
    """)
    assert got["spot"], "no system was reachable with the pointer"
    assert got["prevented"], ("the browser's own context menu would open "
                              "over the map")
    first = got["first"]
    assert first and first["id"], first
    assert "agency" in first and "disc_url" in first, (
        "the request has to carry what the fetch needs: %r" % (first,))
    assert got["second"] is None, "the request was handed over twice"
    assert "asking" in got["hud"], got["hud"]


# ---------------------------------------------------------------------------
# The outlook areas are things with words behind them
# ---------------------------------------------------------------------------
# JS shared by the tests below: frame one area so its middle is the middle
# of the canvas, then point at it.
_AIM_NHC = "r.window.FB_AIM(-45, -35, 5, 9);"      # the fixture's area 1
_AIM_JTWC = "r.window.FB_AIM(130, 140, 10, 20);"   # 99W's ring
_POINT = """
      const cv = r.el('cv');
      function at(ev, x, y, extra) {
        cv.dispatch(ev, Object.assign({clientX: x, clientY: y,
                                       preventDefault: function () {}},
                                      extra || {}));
      }
"""


def test_the_jtwc_rings_draw_and_switch(page):
    """JTWC's suspect areas are drawn where the bulletin put them, and the
    rack's switch takes them off -- a switch the census cannot see move is
    a switch that does nothing."""
    got = _run(page, """
      reset(); %s
      const on = census().jtwc;
      reset(); r.window.FB_LAYER('jtwc', false);
      const off = census().jtwc;
      r.window.FB_LAYER('jtwc', true);
      console.log(JSON.stringify({on: on, off: off,
                                  rack: r.el('lay').innerHTML}));
    """ % _AIM_JTWC)
    assert got["on"] >= 1, "the JTWC ring was not drawn"
    assert got["off"] == 0, "the ring outlived its switch"
    assert "JTWC outlook" in got["rack"] and "NHC outlook" in got["rack"]


def test_the_rack_counts_nhc_areas_not_their_pieces(page):
    """The rack counted every polygon ring plus every X, so an area drawn
    with its X read 2 and a night with three areas out read 5 against
    NHC's own graphic. One area, however many pieces it is drawn in."""
    got = _run(page, """
      const html = fs.readFileSync(%s, 'utf8');
      const p = JSON.parse(html.match(
        /<script type="application\\/json" id="fb-data">([\\s\\S]*?)<\\/script>/)[1]);
      function count() {
        const m = r.el('lay').innerHTML.match(
          /data-k="gtwo"[^>]*>(?:(?!<\\/label>)[\\s\\S])*?<span class="cnt">(\\d+)<\\/span>/);
        return m ? +m[1] : 1;
      }
      const fixture = count();
      // area 1 again as a second ring, and a second area drawn with its X
      const a1 = p.gtwo.areas[0];
      p.gtwo.areas.push(Object.assign({}, a1, {pts: a1.pts.map(
        q => [q[0] + 12, q[1]])}));
      p.gtwo.areas.push(Object.assign({}, a1, {area: '2', pts: a1.pts.map(
        q => [q[0] + 30, q[1] + 3])}));
      p.gtwo.points.push(Object.assign({}, p.gtwo.points[0], {area: '2'}));
      r.window.FB_LOAD(p);
      console.log(JSON.stringify({fixture: fixture, busy: count(),
        pieces: p.gtwo.areas.length + p.gtwo.points.length}));
    """ % json.dumps(str(page)))
    assert got["fixture"] == 1, got      # one area and its X
    assert got["pieces"] == 5 and got["busy"] == 2, got


def test_hovering_an_nhc_area_names_it_without_losing_the_readout(page):
    """The areas are large, so the SST under the pointer is still the
    reading: the area rides on the END of the line, with its odds and the
    click that reads it."""
    got = _run(page, _POINT + """
      %s
      at('mousemove', 640, 400);
      console.log(JSON.stringify({hud: r.el('hud').textContent,
                                  cursor: cv.style.cursor}));
    """ % _AIM_NHC)
    assert "NHC outlook area 1" in got["hud"], got["hud"]
    assert "7 day 70% high" in got["hud"], got["hud"]
    assert "click to read it" in got["hud"], got["hud"]
    assert got["hud"].index("NHC outlook") > 5, (
        "the area replaced the field readout instead of riding after it")
    assert got["cursor"] == "pointer"


def test_clicking_an_nhc_area_opens_what_nhc_wrote(page):
    """THE ASK. Click the area NHC circled and read the paragraph NHC wrote
    about it -- from the same issue as the shape, under NHC's name and the
    issue time. The click is a READ: it must not re-aim the rows or drop
    the storm being worked."""
    got = _run(page, _POINT + """
      %s
      at('click', 640, 400);
      const card = r.window.FB_GENESIS_CARD();
      console.log(JSON.stringify({
        card: card, shown: r.el('gcard').style.display,
        point: r.window.FB_TAKE_POINT(), pick: r.window.FB_TAKE_PICK(),
        hud: r.el('hud').textContent}));
    """ % _AIM_NHC)
    card = got["card"]
    assert card, "no card opened on the area"
    assert card["keys"][0].startswith("NHC|Atlantic|1|"), card["keys"]
    html = card["html"]
    assert "Tropical Weather Outlook" in html
    assert "Central Tropical Atlantic" in html
    assert "A tropical wave is producing a broad area of showers" in html, (
        "the teletype line breaks were not taken out of the prose")
    assert "Formation chance through 7 days...high...70 percent." in html
    assert "200 PM EDT Fri Aug 28 2026" in html and "Beven" in html
    assert got["shown"] == "block"
    assert got["point"] is None and got["pick"] is None, (
        "reading an area re-aimed the rows")
    assert "reading NHC outlook area 1" in got["hud"], got["hud"]


def test_the_card_shows_the_offices_words_escaped(page):
    """Verbatim means as TEXT: a "<" in a product must not become markup."""
    got = _run(page, _POINT + """
      %s
      at('click', 640, 400);
      console.log(JSON.stringify(r.window.FB_GENESIS_CARD().html));
    """ % _AIM_NHC)
    assert "&lt;thunderstorms&gt;" in got and "<thunderstorms>" not in got


def test_clicking_a_jtwc_ring_opens_the_bulletin_paragraph(page):
    got = _run(page, _POINT + """
      %s
      at('mousemove', 640, 400);
      const hud = r.el('hud').textContent;
      at('click', 640, 400);
      console.log(JSON.stringify({hud: hud,
                                  card: r.window.FB_GENESIS_CARD()}));
    """ % _AIM_JTWC)
    assert "JTWC INVEST 99W" in got["hud"] and "HIGH within 24 h" in got["hud"]
    card = got["card"]
    assert card and card["keys"][0].startswith("JTWC|ABPW10 1.B.(2)|")
    html = card["html"]
    assert "Significant Tropical Weather Advisory" in html
    assert "INVEST 99W" in html and "Western North Pacific" in html
    assert ">HIGH<" in html and "upgraded" in html
    assert "Formation Alert out" in html and "WTPN21 PGTW 281530" in html
    assert ("AN AREA OF CONVECTION (INVEST 99W) HAS PERSISTED NEAR 15.0N "
            "135.0E.") in html
    assert "ABPW10 PGTW 281530" in html and "reissued" in html
    assert "paragraph 1.B.(2)" in html


def test_the_open_card_lights_the_shape_it_is_about(page):
    got = _run(page, _POINT + """
      %s
      reset(); r.window.FB_DRAW();
      function lit() {
        return r.ops('cv').filter(o => o.op === 'stroke' &&
                                       o.stroke === 'rgba(255,255,255,.9)' &&
                                       Math.abs(o.lw - 4.4) < 0.01).length;
      }
      const before = lit();
      reset(); at('click', 640, 400);
      const open = lit();
      reset(); r.fire('keydown', {key: 'Escape'});
      const shut = lit();
      console.log(JSON.stringify({before: before, open: open, shut: shut,
                                  card: r.window.FB_GENESIS_CARD()}));
    """ % _AIM_NHC)
    assert got["before"] == 0
    assert got["open"] >= 1, "the area its card is about did not light up"
    assert got["card"] is None, "Esc did not put the card away"
    assert got["shut"] == 0


def test_a_click_on_open_water_puts_the_card_away(page):
    got = _run(page, _POINT + """
      %s
      at('click', 640, 400);
      const opened = !!r.window.FB_GENESIS_CARD();
      at('click', 640, 90);          // north of the area, still on the disc
      console.log(JSON.stringify({opened: opened,
                                  card: r.window.FB_GENESIS_CARD(),
                                  point: r.window.FB_TAKE_POINT()}));
    """ % _AIM_NHC)
    assert got["opened"]
    assert got["card"] is None
    assert got["point"], "the open-water click stopped aiming the rows"


def test_right_clicking_an_outlook_area_asks_for_the_whole_outlook(page):
    """The card is the paragraph from the issue that drew the shape; the
    right-click is the office's WHOLE product, fetched now, through the
    same window a storm's discussion opens in."""
    got = _run(page, _POINT + """
      %s
      at('contextmenu', 640, 400);
      const nhc = r.window.FB_TAKE_TEXT();
      %s
      at('contextmenu', 640, 400);
      const jtwc = r.window.FB_TAKE_TEXT();
      console.log(JSON.stringify({nhc: nhc, jtwc: jtwc,
                                  again: r.window.FB_TAKE_TEXT()}));
    """ % (_AIM_NHC, _AIM_JTWC))
    nhc, jtwc = got["nhc"], got["jtwc"]
    assert nhc["agency"] == "NHC" and nhc["basin"] == "AL"
    assert nhc["invest"] is True and nhc["outlook"] is True
    assert nhc["name"] == "Central Tropical Atlantic" and nhc["id"]
    assert jtwc["agency"] == "JTWC" and jtwc["basin"] == "WP"
    assert jtwc["invest"] is True and jtwc["lon"] == 135.0
    assert jtwc["name"] == "INVEST 99W"
    assert got["again"] is None, "the request was handed over twice"


def test_the_whole_outlook_request_fetches_the_basins_outlook(monkeypatch):
    """What the page sends for an area is exactly an invest-shaped ask, and
    official_text answers it with the right basin's outlook."""
    urls = _text_stubs(monkeypatch, two=_BODY, abpw=_BODY)
    nhc = {"id": "NHC area 2", "name": "Southwest of Southwestern Mexico",
           "agency": "NHC", "basin": "EP", "invest": True, "outlook": True}
    assert [p["title"] for p in G.official_text(nhc)] == [
        "Tropical Weather Outlook"]
    assert any("MIATWOEP" in u for u in urls), urls
    jt = {"id": "JTWC 1.B.(2)", "name": "INVEST 99W", "agency": "JTWC",
          "basin": "WP", "invest": True, "outlook": True, "lon": 135.0}
    assert [p["title"] for p in G.official_text(jt)] == [
        "Significant Tropical Weather Advisory"]


def test_a_rebuild_keeps_the_card_and_a_new_outlook_closes_it(page):
    """The card is rebuilt from the payload by key. The same outlook landing
    again (the twenty-minute rebuild) keeps it open; a NEW issue closes it,
    because a newer outlook's area 1 may be another disturbance."""
    got = _run(page, _POINT + """
      %s
      at('click', 640, 400);
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      r.window.FB_LOAD(JSON.parse(JSON.stringify(d)));
      const same = r.window.FB_GENESIS_CARD();
      d.gtwo.text.Atlantic.issued = "2026-08-29T00:00Z";
      r.window.FB_LOAD(d);
      console.log(JSON.stringify({same: same,
                                  newer: r.window.FB_GENESIS_CARD(),
                                  shown: r.el('gcard').style.display}));
    """ % _AIM_NHC)
    assert got["same"], "a rebuild of the same outlook closed the card"
    assert got["newer"] is None, "a new outlook left an old paragraph open"
    assert got["shown"] == "none"


def test_an_area_whose_words_did_not_come_says_so(page):
    """No paragraph under the number: the card shows the odds the shape
    itself carries and says the words did not come -- it does not borrow
    another area's."""
    got = _run(page, _POINT + """
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.gtwo.areas[0].tkey = ""; d.gtwo.points[0].tkey = "";
      r.window.FB_LOAD(d);
      %s
      at('click', 640, 400);
      console.log(JSON.stringify(r.window.FB_GENESIS_CARD().html));
    """ % _AIM_NHC)
    assert "did not come with this area" in got
    assert "70%" in got and "Central Tropical Atlantic" not in got


def test_a_switched_off_outlook_cannot_be_clicked(page):
    """Only what is drawn answers the pointer."""
    got = _run(page, _POINT + """
      r.window.FB_LAYER('gtwo', false);
      %s
      at('click', 640, 400);
      console.log(JSON.stringify(r.window.FB_GENESIS_CARD()));
    """ % _AIM_NHC)
    assert got is None


def test_an_older_payloads_area_still_asks_the_right_office(page):
    """A payload built before the areas carried `atcf` must not send an
    Atlantic area's right-click to JTWC by way of its id."""
    got = _run(page, _POINT + """
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      delete d.gtwo.areas[0].atcf; delete d.gtwo.points[0].atcf;
      r.window.FB_LOAD(d);
      %s
      at('contextmenu', 640, 400);
      console.log(JSON.stringify(r.window.FB_TAKE_TEXT()));
    """ % _AIM_NHC)
    assert got["basin"] == "AL" and got["agency"] == "NHC", got


_AIM_BOX_WEST = "r.window.FB_AIM(131, 133, 14.8, 16.8);"   # in the box, off 99W's ring


def test_the_formation_alert_box_draws_and_switches(page):
    got = _run(page, """
      reset(); r.window.FB_AIM(128, 140, 9, 22);
      const c = census();
      reset(); r.window.FB_LAYER('tcfa', false);
      const c2 = census();
      r.window.FB_LAYER('tcfa', true);
      console.log(JSON.stringify({on: [c.tcfa, c.tcfaAxis],
                                  off: [c2.tcfa, c2.tcfaAxis],
                                  rack: r.el('lay').innerHTML}));
    """)
    assert got["on"][0] >= 1, "the alert box was not drawn"
    assert got["on"][1] >= 1, "the line down its middle was not drawn"
    assert got["off"] == [0, 0], "the box outlived its switch"
    assert "JTWC alerts" in got["rack"]


def test_hovering_the_box_names_the_alert(page):
    got = _run(page, _POINT + """
      %s
      at('mousemove', 640, 400);
      console.log(JSON.stringify(r.el('hud').textContent));
    """ % _AIM_BOX_WEST)
    assert "JTWC formation alert" in got and "INVEST 99W" in got, got
    assert "runs to 291530Z" in got, got


def test_clicking_in_the_box_reads_the_alert_and_then_its_invest(page):
    """The alert's statement is the box; JTWC's discussion of the invest is
    in the bulletin. A click anywhere in the box reads both -- the alert
    first, because the box is what was clicked."""
    got = _run(page, _POINT + """
      %s
      at('click', 640, 400);
      console.log(JSON.stringify(r.window.FB_GENESIS_CARD()));
    """ % _AIM_BOX_WEST)
    assert got, "no card opened in the box"
    keys = got["keys"]
    assert len(keys) == 2, keys
    assert keys[0].startswith("TCFA|ABPW10 1.B.(2) TCFA|"), keys
    assert keys[1].startswith("JTWC|ABPW10 1.B.(2)|"), keys
    html = got["html"]
    assert html.index("Tropical Cyclone Formation Alert") < html.index(
        "Significant Tropical Weather Advisory")
    assert ("FORMATION OF A SIGNIFICANT TROPICAL CYCLONE IS POSSIBLE WITHIN "
            "120 NM EITHER SIDE OF A LINE FROM 15.0N 136.0E TO 16.0N 131.0E")\
        in html
    assert "reissued, upgraded or canceled by 291530Z" in html
    assert "WTPN21 PGTW 281530" in html


def test_a_click_on_the_ring_inside_the_box_still_opens_on_the_ring(page):
    got = _run(page, _POINT + """
      %s
      at('click', 640, 400);
      console.log(JSON.stringify(r.window.FB_GENESIS_CARD().keys));
    """ % _AIM_JTWC)
    assert got[0].startswith("JTWC|ABPW10 1.B.(2)|"), got
    assert any(k.startswith("TCFA|") for k in got), (
        "the ring sits inside its alert box, and the card left the box out")


def test_right_clicking_the_box_asks_for_the_alert_itself(page):
    got = _run(page, _POINT + """
      %s
      at('contextmenu', 640, 400);
      const box = r.window.FB_TAKE_TEXT();
      %s
      at('contextmenu', 640, 400);
      const ring = r.window.FB_TAKE_TEXT();
      console.log(JSON.stringify({box: box, ring: ring}));
    """ % (_AIM_BOX_WEST, _AIM_JTWC))
    url = "https://www.metoc.navy.mil/jtwc/products/wp9926web.txt"
    for which in ("box", "ring"):
        ask = got[which]
        assert ask["tcfa_url"] == url, (which, ask)
        assert ask["agency"] == "JTWC" and ask["basin"] == "WP", ask
        assert ask["invest"] is True and ask["lon"] == 135.0, ask
    assert got["box"]["id"] == "JTWC TCFA 99W"


def test_a_layer_with_options_wears_a_gear(page):
    """Some layers have more to say than on/off, and their choices belong
    UNDER the layer they belong to rather than flattened into the same list
    — where "Hour + wind" reads as a layer of its own and the rack grows a
    row for every option in the payload.

    The rack's markup is the assertion: the gear is emitted for exactly the
    layers that have options and for no others. (The drawer's open/close is
    a DOM gesture; the node stub does not query markup it did not parse at
    load, so the OPTIONS are exercised through their effect on the drawing
    in the tests below.)"""
    got = _run(page, """
      const html = r.el('lay').innerHTML;
      const keys = [];
      const re = /data-g="([^"]+)"/g;
      let m;
      while ((m = re.exec(html))) keys.push(m[1]);
      console.log(JSON.stringify({keys: keys,
                                  hasSub: html.indexOf('class="sub"') >= 0}));
    """)
    assert sorted(got["keys"]) == ["fcst", "fradii", "radii"], got["keys"]
    assert not got["hasSub"], "an option drawer was open before any gear click"


def test_the_forecast_dot_can_say_the_intensity_forecast_for_it(page):
    """"48h" says WHEN. "48h · 95kt" says what you are being TOLD — which is
    the question a forecast dot is there to answer. Off, hour, or hour and
    wind, from the forecast layer's own gear.

    The setting is a STRING among booleans, so it needs setLayer's otlkday
    branch rather than its `!!val` default: without one the rack drove an
    option that read back as `true` and changed nothing on the map."""
    got = _run(page, """
      function hours() {
        return r.ops('cv').filter(o => o.op === 'fillText')
                .map(o => String(o.args[0])).filter(t => /^\\d+h/.test(t));
      }
      // The hour labels are gated on the drawn span, and on the SPHERE that
      // is not the view's degree width -- a 20-degree box is still a
      // 60-plus-degree span of visible globe. Frame it tight enough to earn
      // them, and re-aim for each reading because FB_LAYER only repaints
      // when the value it is handed actually changes.
      function frame(mode) {
        r.window.FB_LAYER('fcstlbl', mode);
        reset(); r.window.FB_AIM(-64, -56, 18, 26);
        return hours();
      }
      console.log(JSON.stringify({tau: frame('tau'), wind: frame('wind'),
                                  off: frame('off'),
                                  state: r.window.FB_LAYER().fcstlbl}));
    """)
    assert got["tau"], "no forecast hour labels even framed tight"
    assert all("kt" not in t for t in got["tau"]), got["tau"]
    assert got["wind"] and all("kt" in t for t in got["wind"]), got["wind"]
    assert got["off"] == [], got["off"]
    assert got["state"] == "off", (
        "the setting came back coerced to a boolean: %r" % (got["state"],))


def test_the_radii_gear_picks_which_thresholds_are_drawn(page):
    """The wind-radii layers draw three nested quadrant sets at once, which
    is a lot of ink when the question is only "where is hurricane-force
    wind?". The gear's thresholds answer that: each is its own switch, and
    turning them all off leaves the layer on with nothing to say."""
    got = _run(page, """
      const RAD = {'34': '#FFD400', '50': '#FF9500', '64': '#FF3B3B'};
      function rings(key) {
        return r.ops('cv').filter(o => o.op === 'stroke' &&
                                       o.stroke === RAD[key]).length;
      }
      // the analyzed rings, alone: the 34 kt ENVELOPE shares the 34 kt
      // colour on purpose, so it has to be out of the way
      r.window.FB_LAYER('r34', false);
      r.window.FB_LAYER('radii', true);
      function frame() { reset(); r.window.FB_AIM(-70, -50, 12, 30); }
      frame();
      const all = [rings('34'), rings('50'), rings('64')];
      r.window.FB_LAYER('rad50', false);
      r.window.FB_LAYER('rad64', false);
      frame();
      const only34 = [rings('34'), rings('50'), rings('64')];
      r.window.FB_LAYER('rad34', false);
      frame();
      const none = rings('34') + rings('50') + rings('64');
      console.log(JSON.stringify({all: all, only34: only34, none: none}));
    """)
    assert all(n > 0 for n in got["all"]), (
        "all three thresholds should draw by default: %r" % (got["all"],))
    assert got["only34"][0] > 0, got["only34"]
    assert got["only34"][1] == 0 and got["only34"][2] == 0, (
        "50 and 64 kt kept drawing with their switches off: %r"
        % (got["only34"],))
    assert got["none"] == 0, "the layer drew with every threshold off"


def test_clicking_a_system_pins_its_vitals(page):
    """The hover line answers "what is this?" for whatever is under the
    cursor and is gone the moment it moves. A click PINS the system you are
    working on: winds, pressure, motion and position as a labelled block
    that holds still while you go and look at something else.

    Labelled, not a sentence: these four get read off one at a time, and a
    sentence makes you hunt for each."""
    got = _run(page, """
      const cv = r.el('cv');
      let spot = null;
      outer:
      for (var y = 20; y < 780; y += 7) {
        for (var x = 20; x < 1260; x += 7) {
          cv.dispatch('mousemove', {clientX: x, clientY: y});
          if (r.el('hud').textContent.indexOf('right-click') >= 0) {
            spot = [x, y]; break outer;
          }
        }
      }
      const before = r.el('vitals').innerHTML;
      cv.dispatch('click', {clientX: spot[0], clientY: spot[1]});
      const pinned = r.el('vitals').innerHTML;
      const shown = r.el('vitals').style.display;
      // ...and it survives the pointer wandering off the system
      cv.dispatch('mousemove', {clientX: 5, clientY: 5});
      const after = r.el('vitals').innerHTML;
      console.log(JSON.stringify({before: before, shown: shown,
                                  pinned: pinned, after: after}));
    """)
    assert not got["before"], "the plate was filled before anything was picked"
    assert got["shown"] != "none", "the vitals never came up"
    for label in ("WINDS", "PRESSURE", "MOTION", "POSITION"):
        assert label in got["pinned"], (label, got["pinned"])
    assert "95 kt" in got["pinned"] and "960 hPa" in got["pinned"], got["pinned"]
    assert "WNW at 12 kt" in got["pinned"], got["pinned"]
    assert got["after"] == got["pinned"], (
        "the pinned vitals followed the pointer away")


def test_feed_strings_reach_the_plates_as_text_not_markup(page):
    """The storm's name, class, motion, id, cycle and agency come off
    NHC/NRL/ATCF feeds, the rack's field names off the payload, the key
    line's valid times off the overlay wire -- and all three plates are
    built as markup in a file:// page. The outlook cards already escape
    what they show; these did not."""
    got = _run(page, """
      const html = fs.readFileSync(%s, 'utf8');
      const p = JSON.parse(html.match(
        /<script type="application\\/json" id="fb-data">([\\s\\S]*?)<\\/script>/)[1]);
      p.storms.forEach(function (s) {
        s.name = '<img src=x onerror=alert(1)>'; s.cls = 'HU<b>';
        s.mdir = 'W&<i>'; s.cycle = '28/18Z<u>'; s.agency = 'NHC<s>';
        s.id = s.id + '<em>';
      });
      p.tiles[0].layer_label = '<script>SST';
      r.window.FB_LOAD(p);
      r.window.FB_OVERLAY({sfc: {fronts: [], centers: [], waves: [],
                                 itcz: [], storms: [], sym: {},
                                 valid: '06Z <b>9 Sep</b>', valid_fill: '',
                                 tafb: '', model: '', source: 'fixture',
                                 colors: {}}});
      r.window.FB_LAYER('fronts', true);
      const cv = r.el('cv');
      let spot = null;
      outer:
      for (var y = 20; y < 780; y += 7) {
        for (var x = 20; x < 1260; x += 7) {
          cv.dispatch('mousemove', {clientX: x, clientY: y});
          if (r.el('hud').textContent.indexOf('right-click') >= 0) {
            spot = [x, y]; break outer;
          }
        }
      }
      cv.dispatch('click', {clientX: spot[0], clientY: spot[1]});
      console.log(JSON.stringify({vitals: r.el('vitals').innerHTML,
                                  rack: r.el('lay').innerHTML,
                                  keys: r.el('keys').innerHTML}));
    """ % json.dumps(str(page)))
    v = got["vitals"]
    for raw in ("<img", "<b>", "<i>", "<u>", "<s>", "<em>"):
        assert raw not in v, (raw, v)
    assert "&lt;img src=x onerror=alert(1)&gt;" in v, v
    assert "HU&lt;b&gt;" in v and "W&amp;&lt;i&gt; at 12 kt" in v, v
    assert "&lt;u&gt;" in v and "NHC&lt;s&gt;" in v, v
    assert "<script>" not in got["rack"] and "&lt;script&gt;SST" in got["rack"]
    assert "<b>9 Sep</b>" not in got["keys"], got["keys"]


def test_the_forecast_wind_field_draws_dashed_along_the_track(page):
    """The advisory forecasts the SIZE of the storm as well as its track,
    and the cone says nothing about it. Off by default — it is a lot of ink
    — and dashed when it is on, because the whole difference between these
    rings and the analyzed ones is observed versus forecast."""
    got = _run(page, """
      const RAD = ['#FF3B3B', '#FF9500', '#FFD400'];
      function rings() {
        return r.ops('cv').filter(o => o.op === 'stroke' &&
                                       RAD.includes(o.stroke)).length;
      }
      // The 34 kt ENVELOPE is drawn in the 34 kt ring's own colour on
      // purpose (same threshold, same claim), so it has to be off or it
      // counts as rings that were never drawn.
      r.window.FB_LAYER('r34', false);
      r.window.FB_LAYER('radii', false);
      reset(); r.window.FB_LAYER('fradii', false);
      const off = rings();
      reset(); r.window.FB_LAYER('fradii', true);
      const on = rings();
      const dashed = r.ops('cv').filter(o => o.op === 'setLineDash' &&
                                             (o.args[0] || []).length).length;
      console.log(JSON.stringify({off: off, on: on, dashed: dashed}));
    """)
    assert got["off"] == 0, "the forecast wind field drew with its switch off"
    assert got["on"] > 0, "switching it on drew nothing"
    assert got["dashed"] > 0, "the forecast rings drew solid, like analyzed ones"


def test_hour_zero_is_not_drawn_twice_around_the_storm(page):
    """The payload now starts the official track AT the storm's own fix, so
    tau 0 lands under the glyph — and its dashed rings would be a copy of the
    ANALYZED wind field already drawn there, two near-identical sets of arcs
    beating against each other around the centre. The analysis wins; the
    dashed hour-0 ring only draws when the analyzed one is off."""
    got = _run(page, """
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.storms = [d.storms[0]];              // one storm, so the count is one
      r.window.FB_LOAD(d);
      // drawRadii dashes 5,4 -- and so does an ordinary isoline (the key
      // one draws solid), so the fill's contours come off first or they
      // are counted as wind rings.
      r.window.FB_LAYER('iso', false);
      function dashed() {
        return r.ops('cv').filter(o => o.op === 'setLineDash' &&
                                       String(o.args[0]) === '5,4').length;
      }
      // ONE frame per count. A layer push can repaint more than once, and
      // these numbers are compared against each other -- FB_BENCH(1) is
      // exactly one draw().
      function frame() { reset(); r.window.FB_BENCH(1); return dashed(); }
      r.window.FB_LAYER('radii', false);
      r.window.FB_LAYER('fradii', false); const none = frame();
      r.window.FB_LAYER('fradii', true);  const alone = frame();
      r.window.FB_LAYER('radii', true);   const both = frame();
      const taus = d.storms[0].fcst.filter(p => p.radii &&
                                           Object.keys(p.radii).length).length;
      console.log(JSON.stringify({none: none, alone: alone, both: both,
                                  taus: taus}));
    """)
    assert got["taus"] >= 2, "the fixture has no forecast wind field to draw"
    assert got["none"] == 0, ("something other than the wind rings is dashing "
                              "5,4 -- the count below is not theirs", got)
    assert got["alone"] == got["taus"], (
        "with the analyzed rings off, every forecast tau including hour 0 "
        "should draw its own", got)
    assert got["both"] == got["taus"] - 1, (
        "hour 0 drew a dashed copy of the analyzed wind field on top of it",
        got)


def test_the_marker_says_which_hour_it_is_for(page):
    """Three clocks on one map is fine as long as the map says so. The fix
    time rides the payload and the readouts date the position with it."""
    got = _run(page, """
      const cv = r.el('cv');
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.storms[0].fix_t = '2026-09-08T09:00:00.000Z';
      r.window.FB_LOAD(d);
      let hud = '';
      for (var y = 20; y < 780 && !hud; y += 7)
        for (var x = 20; x < 1260 && !hud; x += 7) {
          cv.dispatch('mousemove', {clientX: x, clientY: y});
          const t = r.doc.getElementById('hud').textContent || '';
          if (t.indexOf('TESTA') >= 0) hud = t;
        }
      console.log(JSON.stringify({hud: hud}));
    """)
    assert "08/0900Z" in got["hud"], (
        "the readout gives the position without the hour it was fixed at",
        got["hud"])


def test_the_map_offers_the_right_office(page):
    """What the hud says before the fetch. An Atlantic system read off the
    NRL feed used to be offered as a JTWC warning; the phrasing follows the
    payload's basin-derived agency now, and an invest is offered the basin
    outlook because that is the only prose written about one."""
    got = _run(page, """
      const cv = r.el('cv');
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.storms[0].agency = 'NHC';  d.storms[0].basin = 'AL';
      d.storms[0].feed = 'NRL';
      d.storms[2].agency = 'NHC';  d.storms[2].basin = 'AL';
      d.storms[2].invest = true;
      r.window.FB_LOAD(d);
      const seen = {};
      for (var y = 20; y < 780; y += 7) {
        for (var x = 20; x < 1260; x += 7) {
          cv.dispatch('mousemove', {clientX: x, clientY: y});
          const t = r.el('hud').textContent;
          if (t.indexOf('TESTA') >= 0 && !seen.named) seen.named = t;
          if (t.indexOf('AL972026') >= 0 && !seen.invest) seen.invest = t;
        }
      }
      console.log(JSON.stringify(seen));
    """)
    assert "NHC's discussion" in got["named"], got["named"]
    assert "JTWC" not in got["named"], (
        "an Atlantic system was offered a JTWC warning: %r" % (got["named"],))
    assert "not in NHC's active list" in got["named"], got["named"]
    assert "the basin outlook" in got["invest"], got["invest"]


def test_right_clicking_bare_ocean_asks_for_nothing(page):
    """A right-click that hits no system must not queue a request -- and
    must still say what the gesture is for."""
    got = _run(page, """
      const cv = r.el('cv');
      cv.dispatch('contextmenu', {clientX: 5, clientY: 5,
                                  preventDefault: function () {}});
      console.log(JSON.stringify({req: r.window.FB_TAKE_TEXT(),
                                  hud: r.el('hud').textContent}));
    """)
    assert got["req"] is None
    assert "right-click a system" in got["hud"], got["hud"]


def test_the_readout_says_why_a_forecast_is_missing(page):
    """A map that is missing something and a map that has DECIDED something
    look identical unless it says so. When the builder withholds a stale or
    detached forecast, the storm carries the reason and the hover shows it."""
    got = _run(page, """
      const cv = r.el('cv');
      // give one system the flag the builder sets on a withheld forecast
      const d = JSON.parse(r.doc.getElementById('fb-data').textContent);
      d.storms[0].no_fcst = 'last forecast 45 h ago';
      d.storms[0].guidance_stale_h = 26.5;
      r.window.FB_LOAD(d);
      let hud = '';
      outer:
      for (var y = 20; y < 780; y += 7) {
        for (var x = 20; x < 1260; x += 7) {
          cv.dispatch('mousemove', {clientX: x, clientY: y});
          const t = r.el('hud').textContent;
          if (t.indexOf('TESTA') >= 0) { hud = t; break outer; }
        }
      }
      console.log(JSON.stringify(hud));
    """)
    assert "no current forecast" in got, got
    assert "45 h ago" in got, got
    assert "guidance 26.5 h stale" in got, got


def test_wind_radii_skip_the_quadrant_nobody_analyzed(page):
    """ATCF pads an unanalyzed radius with zero, and tc_discussion._col
    collapses that to None. Drawing it pinches the ring to the center and
    claims calm where nothing was measured.

    Counted per threshold and by LINE WIDTH: the ladder is yellow, orange,
    red -- tropical_atl's own #FFD400 and #FF3B3B for the two rings it
    draws, the shear ladder's orange between them. The first cut put 34 kt
    in the intensity legend's TS green, which is two different meanings
    wearing one colour on the same map. The fixture gives all three systems
    4 + 4 + 3 analyzed quadrants; the missing one is the 64 kt southwest.
    """
    got = _run(page, """
      reset(); r.window.FB_LAYER('radii', true);
      const ops = r.ops('cv');
      function n(color, lw) {
        return ops.filter(o => o.op === 'stroke' && o.stroke === color &&
                               Math.abs(o.lw - lw) < 0.01).length;
      }
      console.log(JSON.stringify(
        {kt34: n('#FFD400', 1.3), kt50: n('#FF9500', 1.6),
         kt64: n('#FF3B3B', 2.0),
         // the envelope shares the 34 kt yellow on purpose; it is told
         // apart by width (1.9, dashed) and must not be counted as a ring
         envelope: n('#FFD400', 1.9)}));
    """)
    assert got["kt34"] == 3 * 4, got
    assert got["kt50"] == 3 * 4, got
    assert got["kt64"] == 3 * 3, ("the unanalyzed 64 kt quadrant was drawn "
                                  "as a zero-radius arc: %r" % (got,))
    assert got["envelope"] > 0, "the envelope stopped being distinguishable"


# ---------------------------------------------------------------------------
# Zoom: the bug that made the fill disappear
# ---------------------------------------------------------------------------
def test_zooming_in_never_grows_the_render_buffer_past_the_screen(page):
    """THE BUG. drawOrthoField sized its buffer to the DISC -- 2R on a side
    -- and inverse-projected every pixel of it. R has no upper bound, so
    scrolling in walked the buffer from 1104 square to the 4096 clamp: a
    67 MB ImageData and 16.7 million inversions for a frame of which barely
    two million pixels were ever on screen. Measured in node it went from
    340 ms to 1.4 s a frame on the way there, and past it the fill simply
    stopped arriving -- "the SSTs disappear as I zoom in".

    The buffer is the disc clipped to the CANVAS now, so the work is
    bounded by the pane at every zoom. This asserts the bound, because the
    symptom (a frame that never lands) is not something a test can wait
    for.
    """
    got = _run(page, """
      const cv = r.el('cv');
      let sizes = [];
      const mk = H.Ctx.prototype.createImageData;
      H.Ctx.prototype.createImageData = function (w, h) {
        sizes.push([w, h]); return mk.call(this, w, h);
      };
      const seen = [];
      for (var n = 0; n < 7; n++) {
        for (var i = 0; i < 3; i++) {
          // the ops recorder retains every moveTo/lineTo it sees; with the
          // full political/hydro layer stack that is real memory across
          // seven un-cleared repaints, and this test only ever reads
          // `sizes`, so the geography census is dead weight here.
          r.el('cv')._ctx.ops.length = 0;
          cv.dispatch('wheel', {deltaY: -120, clientX: 700, clientY: 400,
                                preventDefault: function () {}});
        }
        sizes = [];
        r.settle();                        // the full-quality repaint
        var mx = 0;
        for (var k = 0; k < sizes.length; k++)
          mx = Math.max(mx, sizes[k][0], sizes[k][1]);
        seen.push(mx);
      }
      console.log(JSON.stringify(seen));
    """, width=1900, height=1000)
    assert got, "no frames were rendered while zooming"
    assert max(got) <= 1900, (
        "the render buffer outgrew the 1900x1000 pane: %r" % (got,))
    # and it must not creep: the last frames are no bigger than the first
    assert got[-1] <= max(got[0], 1900), got


def test_the_fill_still_answers_after_zooming_in(page):
    """The other half of the same bug: a bounded buffer is no good if the
    field stops being sampled. After a deep zoom the map must still paint
    its fill and still report the product under the cursor."""
    got = _run(page, """
      const cv = r.el('cv');
      for (var i = 0; i < 24; i++) {
        // same dead-weight-ops issue as the buffer-size test above: only
        // the LAST frame's ops matter here (the blit count after settling),
        // so clear between ticks rather than retain all 24 coarse repaints.
        r.el('cv')._ctx.ops.length = 0;
        cv.dispatch('wheel', {deltaY: -120, clientX: 640, clientY: 400,
                              preventDefault: function () {}});
      }
      r.settle();
      cv.dispatch('mousemove', {clientX: 640, clientY: 400});
      const hud = r.el('hud').textContent;
      const blits = r.ops('cv').filter(o => o.op === 'drawImage').length;
      console.log(JSON.stringify({hud: hud, blits: blits}));
    """)
    assert got["blits"] > 0, "nothing was painted after the zoom"
    assert "Temperature" in got["hud"], (
        "the fill stopped answering under the cursor: %r" % (got["hud"],))


# ---------------------------------------------------------------------------
# Isotherms and the reference frame
# ---------------------------------------------------------------------------
def test_the_sst_page_carries_isotherms_and_they_switch(page):
    """The fill says roughly how warm; the lines are what a gradient, an
    eddy or a cold wake is actually read off. Shipped as geometry on the
    chart's own 2 C interval, drawn thin and dashed over the fill."""
    got = _run(page, """
      function iso() {
        return r.ops('cv').filter(o => o.op === 'stroke' &&
                                       o.stroke === 'rgba(10,14,20,.85)').length;
      }
      function reset() { r.el('cv')._ctx.ops.length = 0; }
      const cv = r.el('cv');
      // zoom in a little so the rung thinning relaxes; every notch repaints,
      // and only the settled frame is read
      for (var i = 0; i < 6; i++) {
        cv.dispatch('wheel', {deltaY: -120, clientX: 640, clientY: 400,
                              preventDefault: function () {}});
        r.reset();
      }
      reset(); r.settle(); const on = iso();
      reset(); r.window.FB_LAYER('iso', false); const off = iso();
      reset(); r.window.FB_LAYER('iso', true);  const back = iso();
      reset(); r.window.FB_LAYER('env', 'shear'); const shear = iso();
      console.log(JSON.stringify([on, off, back, shear]));
    """)
    on, off, back, shear = got
    assert on > 0, "the SST page drew no isotherms"
    assert off == 0 and back > 0, (on, off, back)
    assert shear == 0, "the shear field grew isotherms it does not have"


def test_the_key_isotherm_survives_the_zoom_thinning(page):
    """26 C is the line a tropical map exists to be read against, and at
    world scale the rung thinning drops every second isotherm. The builder
    flags it (the threshold is meteorology, so Python decides which line it
    is) and the viewer never thins a flagged line, draws it solid where the
    rest are dashed, and names it at every zoom."""
    got = _run(page, r"""
      const ops = r.ops('cv');
      const key = ops.filter(o => o.op === 'stroke' &&
                                  o.stroke === 'rgba(8,11,16,.95)').length;
      const plain = ops.filter(o => o.op === 'stroke' &&
                                    o.stroke === 'rgba(10,14,20,.85)').length;
      const named = ops.filter(o => o.op === 'fillText' &&
                                    /^26°C$/.test(String(o.args[0]))).length;
      console.log(JSON.stringify({key: key, plain: plain, named: named}));
    """)
    assert got["key"] > 0, "the 26 C line was thinned away at world scale"
    assert got["plain"] > 0, "the ordinary isotherms stopped drawing"
    assert got["named"] > 0, "the key isotherm was drawn but never named"


@pytest.fixture(scope="module")
def sfc_page(tmp_path_factory):
    """A SURFACE page: the mesoanalysis globe's own isobar and isotherm
    families, on a small enough frame that the viewer opens already zoomed
    past the rung thinning. Same template as the storm page, a different
    line treatment on it -- which is the thing under test."""
    import numpy as np
    import fb_meso_global as MG
    lon = np.arange(-100.0, -80.0, 0.25)
    lat = np.arange(30.0, 45.0, 0.25)
    gx, gy = np.meshgrid(lon, lat)
    g_p = 1013.0 - 20.0 * np.exp(
        -(((gx + 90.0) / 6.0) ** 2 + ((gy - 37.0) / 4.0) ** 2))
    temp = 40.0 + (gy - gy.min()) / (gy.max() - gy.min()) * 45.0
    t = fb_meso_web.tile(
        gx, gy, np.zeros_like(gx), np.zeros_like(gx),
        name="Probe", source="probe",
        hgt_lines=MG._mslp_lines(gx, gy, g_p), hgt_unit="mb",
        iso=MG._sfc_isotherms(gx, gy, temp), iso_unit="\u00b0F",
        iso_step=MG.SFC_ISOTHERM_STEP,
        field=temp,
        fmeta={"label": "2 m Temperature (\u00b0F)", "lo": MG.SFC_TEMP_LO,
               "hi": MG.SFC_TEMP_HI, "ramp": MG._ga_temp_ramp(),
               "ticks": [float(v) for v in range(-40, 121, 10)]},
        step_deg=0.25)
    d = tmp_path_factory.mktemp("sfc")
    return fb_meso_web.emit(str(d), "sfc", [t],
                            meta={"title": "probe", "source": "probe",
                                  "valid": "now"})


def test_the_surface_isotherms_wear_the_charts_own_treatment(sfc_page):
    """draw_labeled_isotherms inverted against every other contour family
    on the page: the line and its number take the colour of that value on
    the fill's colorbar, and the casing is WHITE.

    Which is not a style preference. A fixed ink disappears at one end or
    the other of a ramp running violet through deep red, and an isotherm
    that vanishes over the ground it describes is worth nothing. So the
    census is on the COLOURS: every core a hex the builder computed, every
    number drawn in its own line's hex, and no dash under any of them --
    the dashed dark line is the SST page's family and must not leak into
    this one."""
    got = _run(sfc_page, r"""
      const ops = r.ops('cv');
      const hex = /^#[0-9a-f]{6}$/i;
      const txt = o => String(o.args[0]);
      const cores = ops.filter(o => o.op === 'stroke' && hex.test(String(o.stroke))
                                 && Math.abs(o.lw - 0.9) < 0.01);
      console.log(JSON.stringify({
        cores: cores.map(o => o.stroke),
        casings: ops.filter(o => o.op === 'stroke'
                              && o.stroke === 'rgba(255,255,255,.85)'
                              && Math.abs(o.lw - 2.0) < 0.01).length,
        labels: ops.filter(o => o.op === 'fillText' && /\u00b0F$/.test(txt(o)))
                   .map(o => [txt(o), String(o.fill)]),
        sstDark: ops.filter(o => o.op === 'stroke' &&
                                 o.stroke === 'rgba(10,14,20,.85)').length,
        isobars: ops.filter(o => o.op === 'fillText' && / mb$/.test(txt(o)))
                    .length,
      }));
    """)
    assert got["cores"], "no isotherm drew in its colorbar colour"
    assert got["casings"] >= len(got["cores"]), \
        "an isotherm core drew without its white casing"
    assert got["sstDark"] == 0, \
        "the SST page's dark dashed family leaked onto the surface chart"
    assert got["labels"], "the isotherms drew but were never named"
    for text, fill in got["labels"]:
        assert fill in got["cores"], \
            f"{text} was set in {fill}, which is not one of its line's colours"
    assert got["isobars"], "the isobars stopped labelling themselves"


def test_the_sst_isotherms_keep_their_own_look(page):
    """The two families share one channel and must not share a look: a
    line with no colour on it is still the SST page's thin dark dashed
    isotherm, not a colourless version of the surface chart's."""
    got = _run(page, r"""
      const ops = r.ops('cv');
      const hex = /^#[0-9a-f]{6}$/i;
      console.log(JSON.stringify({
        dark: ops.filter(o => o.op === 'stroke' &&
                              o.stroke === 'rgba(10,14,20,.85)').length,
        coloured: ops.filter(o => o.op === 'stroke' && hex.test(String(o.stroke))
                                && Math.abs(o.lw - 0.9) < 0.01).length,
      }));
    """)
    assert got["dark"] > 0, "the SST isotherms stopped drawing"
    assert got["coloured"] == 0, \
        "the surface chart's coloured family leaked onto the SST page"


def test_the_rung_thinning_counts_in_the_ladders_own_step(sfc_page):
    """At world scale the rungs pack solid and every second one drops. Which
    ones drop has to be counted in the LADDER'S step: the old rule divided
    by a hardcoded 2, so on a 5 degF ladder -40/-35/-30 scored -20/-18/-15
    and the survivors were an arbitrary subset that reshuffled with the
    zoom instead of a clean every-other-rung."""
    import json as _json
    import re as _re
    d = _json.loads(_re.search(r'id="fb-data">(.*?)</script>',
                               open(sfc_page, encoding="utf-8").read(),
                               _re.S).group(1).replace("<\\/", "</"))
    t = [x for x in d["tiles"] if x.get("iso")][0]
    assert t["iso_step"] == 5.0 and t["iso_unit"] == "\u00b0F"
    # Every rung is a multiple of the step, so halving the ladder by
    # round(v / step) % 2 keeps a strictly alternating set.
    vals = sorted({l["v"] for l in t["iso"]})
    kept = [v for v in vals if not round(v / t["iso_step"]) % 2]
    assert kept, "the thinning kept nothing"
    assert all(abs(b - a) == 2 * t["iso_step"]
               for a, b in zip(kept, kept[1:])), kept


def test_the_graticule_is_dashed_and_says_where_it_is(page):
    """An unlabeled grid on a sphere you can spin tells you a line is there
    and nothing about where you are. Marks ride the centre cross -- meridians
    along the parallel you face, parallels along the meridian you face --
    because the first cut put them on the limb, crowded and half clipped."""
    got = _run(page, r"""
      const txt = r.ops('cv').filter(o => o.op === 'fillText')
                             .map(o => String(o.args[0]));
      const marks = txt.filter(t => /^(EQ|180|\d+[NSEW])$/.test(t));
      const dashed = r.ops('cv').filter(
        o => o.op === 'setLineDash' && (o.args[0] || []).length).length;
      console.log(JSON.stringify({marks: marks, dashed: dashed}));
    """)
    assert len(got["marks"]) >= 6, got["marks"]
    assert got["dashed"] > 0, "the graticule is not dashed"
    # both families, and named in whole degrees rather than tenths
    assert any(m.endswith(("N", "S")) or m == "EQ" for m in got["marks"])
    assert any(m.endswith(("E", "W")) or m == "180" for m in got["marks"])
    assert not any("." in m for m in got["marks"]), got["marks"]


def test_the_marks_thin_out_rather_than_pile_up(page):
    """Near a pole every meridian wants the same corner, and zoomed in the
    ladder tightens. Either way the marks must not stack on each other."""
    got = _run(page, r"""
      const cv = r.el('cv');
      function marks() {
        return r.ops('cv').filter(o => o.op === 'fillText')
                 .map(o => String(o.args[0]))
                 .filter(t => /^(EQ|180|\d+[NSEW])$/.test(t));
      }
      function reset() { r.el('cv')._ctx.ops.length = 0; }
      const world = marks();
      // Each notch repaints; kept, twenty deep frames overrun a 2 GB node
      // heap (see the dateline test). Only the settled frame is read.
      for (var i = 0; i < 20; i++) {
        cv.dispatch('wheel', {deltaY: -120, clientX: 640, clientY: 400,
                              preventDefault: function () {}});
        r.reset();
      }
      // the last coarse wheel frame is queued for the next animation frame
      // (motionDraw); draw it, THEN clear, so only the settled frame is read
      r.frames();
      reset(); r.settle();
      const zoomed = marks();
      console.log(JSON.stringify({world: world.length, zoomed: zoomed.length,
                                  dupWorld: world.length - new Set(world).size,
                                  dupZoom: zoomed.length - new Set(zoomed).size}));
    """)
    assert got["dupWorld"] == 0, "a gridline was labeled twice at world scale"
    assert got["dupZoom"] == 0, "a gridline was labeled twice zoomed in"
    assert got["zoomed"] >= 2, (
        "the zoomed frame kept almost no reference marks: %r" % (got,))


# ---------------------------------------------------------------------------
# The rule this whole file exists to protect
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def field_page(tmp_path_factory):
    """An ordinary mesoanalysis payload: one global field tile, no storms."""
    import numpy as np
    lon = np.arange(-180, 180, 2.0)
    lat = np.arange(-80, 80, 2.0)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, 20.0)
    v = np.full(gx.shape, 5.0)
    t = fb_meso_web.tile(gx, gy, u, v, name="Global", source="fixture",
                         step_deg=2.0)
    out = tmp_path_factory.mktemp("fg") / "global_300mb.html"
    return fb_meso_web.emit(str(out.parent), "global_300mb", [t],
                            meta={"title": "Global 300 mb Wind",
                                  "source": "fixture", "valid": "now"})


def test_a_field_page_has_no_storm_layer_at_all(field_page):
    """The storm block rides the SAME viewer. Every entry point in it must be
    inert on a payload that has no storms -- not merely harmless.

    The RACK is no longer the test for that. It used to be: a field page had
    nothing to switch, so the rack stayed hidden and "hidden" stood in for
    "no storm layer". The live overlays and the field-fill switch gave a
    field page things of its own to switch (see test_globe_overlays), so the
    rack opens on both kinds of page now and the test asks the question it
    always meant: are there STORM rows in it, and does the storm block draw
    anything.
    """
    got = _run(field_page, """
      console.log(JSON.stringify({
        rows: (r.el('lay').innerHTML.match(/data-k="([a-z]+)"/g) || [])
                .map(x => x.slice(8, -1)),
        layer: typeof r.window.FB_LAYER,
        pick: r.window.FB_TAKE_PICK(),
        markers: census().markers,
        gtwo: census().gtwo,
      }));
    """)
    storm_rows = {"env", "storms", "invest", "hist", "fcst", "cone", "r34",
                  "radii", "cons", "det", "ens", "gtwo", "names"}
    assert not storm_rows & set(got["rows"]), got["rows"]
    assert got["pick"] is None
    assert got["markers"] == 0 and got["gtwo"] == 0


def test_a_field_page_still_draws_its_field_and_bar(field_page):
    got = _run(field_page, """
      const ops = r.ops('cv');
      console.log(JSON.stringify({
        text: ops.filter(o => o.op === 'fillText').length,
        strokes: ops.filter(o => o.op === 'stroke').length,
      }));
    """)
    assert got["strokes"] > 50, "the coastlines and graticule stopped drawing"


def test_the_field_page_keeps_absent_ground_absent(field_page):
    """The mesoanalysis rule, pinned: bare_relief is opt-in, so a stitched
    page still reads an un-built region as absent rather than as ground."""
    html = open(field_page, encoding="utf-8").read()
    tag = '<script type="application/json" id="fb-data">'
    i = html.index(tag) + len(tag)
    blob = json.loads(html[i:html.index("</script>", i)].replace("<\\/", "</"))
    assert "bare_relief" not in blob["meta"]


# --------------------------------------------------------------------------
# a system nobody is warning on is not a system
# --------------------------------------------------------------------------
def _feeds(monkeypatch, nhc, nrl):
    import tc_discussion as td
    import sat_tcweb
    monkeypatch.setattr(td, "list_active_storms", lambda timeout=20: nhc)
    monkeypatch.setattr(sat_tcweb, "active_storms", lambda: nrl)


DOLLY = {"id": "al042026", "name": "dolly", "lat": 17.9, "lon": -64.1,
         "vmax": 30, "type": "DB", "basin": "ATL"}
EDOUARD = {"id": "AL052026", "name": "Edouard", "lat": 26.0, "lon": -94.0,
           "vmax_kt": 35, "classification": "TS"}


def test_a_storm_nhc_has_stopped_advising_is_not_drawn(monkeypatch):
    """THE BUG. NHC issued Dolly's final advisory and then took down the 30%
    regeneration area, so she had no NHC product of any kind — and the globe
    still drew her at 30 kt beside Edouard on the strength of the NRL
    catalog alone. A remnant that might come back is what the genesis layer
    is for; one nobody writes about at all is neither."""
    _feeds(monkeypatch, [EDOUARD], [DOLLY])
    ids = {s["id"] for s in G.active_systems()}
    assert "AL052026" in ids
    assert "AL042026" not in ids, "a storm with no advisory is not a system"


def test_the_dropped_system_is_still_reachable_when_asked_for(monkeypatch):
    """The filter is a default, not a deletion — anything that genuinely
    wants the raw union of the feeds can still have it."""
    _feeds(monkeypatch, [EDOUARD], [DOLLY])
    got = {s["id"]: s for s in G.active_systems(advised_only=False)}
    assert set(got) == {"AL052026", "AL042026"}
    assert got["AL042026"]["advised"] is False
    assert got["AL052026"]["advised"] is True


def test_an_invest_is_never_judged_by_this(monkeypatch):
    """An invest reaches us only through NRL and is classed DB — the exact
    shape the filter drops. It is a genesis candidate with its own layer and
    its own toggle, not a storm nobody is warning on."""
    _feeds(monkeypatch, [], [
        {"id": "ep952026", "name": "invest", "lat": 12.0, "lon": -110.0,
         "vmax": 30, "type": "DB"},
        {"id": "wp942026", "name": "invest", "lat": 8.0, "lon": 130.0,
         "vmax": 35, "type": "MD"}])
    ids = {s["id"] for s in G.active_systems()}
    assert ids == {"EP952026", "WP942026"}


def test_a_jtwc_storm_under_warning_survives_the_nrl_only_test(monkeypatch):
    """The authoritative test — 'not in NHC's list' — would delete every
    W. Pacific storm alive, because none of them ever reach that list."""
    _feeds(monkeypatch, [], [
        {"id": "wp202026", "name": "bang-lang", "lat": 33.3, "lon": 167.3,
         "vmax": 45, "type": "TS"},
        {"id": "wp212026", "name": "etau", "lat": 20.0, "lon": 140.0,
         "vmax": 65, "type": "TY"}])
    ids = {s["id"] for s in G.active_systems()}
    assert ids == {"WP202026", "WP212026"}, \
        "JTWC basins are judged on class, not on NHC's list"


def test_a_dead_jtwc_system_goes_too(monkeypatch):
    """SAUDEL's shape: a JTWC storm NRL has downgraded to a disturbance."""
    _feeds(monkeypatch, [], [
        {"id": "wp172026", "name": "saudel", "lat": 15.0, "lon": 125.0,
         "vmax": 25, "type": "DB"}])
    assert G.active_systems() == []


def test_the_classes_that_mean_nobody_is_warning():
    for cls in ("DB", "LO", "EX", "DS"):
        assert not G.is_advised({"basin": "WP", "feed": "NRL", "cls": cls})
    # A monsoon depression is a live shape, not a death certificate.
    assert G.is_advised({"basin": "WP", "feed": "NRL", "cls": "MD"})
    for cls in ("TD", "TS", "TY", "STY", "HU"):
        assert G.is_advised({"basin": "WP", "feed": "NRL", "cls": cls})


def test_an_nhc_basin_is_judged_on_the_advisory_not_the_class():
    """A storm can be a weakening 30-kt DB and still be advised — what
    settles it in NHC's basins is whether NHC is still writing about it."""
    assert G.is_advised({"basin": "AL", "feed": "NHC", "cls": "DB"})
    assert not G.is_advised({"basin": "AL", "feed": "NRL", "cls": "TS"})


# ---------------------------------------------------------------------------
# fbExportPNG — the pixels the GUI's capture buttons actually keep
#
# The Mesoanalysis pane's 💾 Save (Minimal) and the Tropical tab's
# 📸 Screenshot both ask the PAGE for its picture rather than grabbing the
# widget, so what this function draws IS the saved product. It re-draws the
# two DOM plates onto the canvas, and it knew only the field page's: every
# tropical capture came back wearing a jet key it had never drawn, and
# without the ladder that says what the dots mean.
# ---------------------------------------------------------------------------
def _export(html_path, width=1280, height=800):
    """Run fbExportPNG and census the canvas it composed onto.

    The out-canvas is made with document.createElement and never enters the
    document, so it cannot be reached with r.el() -- the factory is wrapped
    to catch it on the way past."""
    return _run(html_path, """
      const made = [];
      const orig = r.doc.createElement.bind(r.doc);
      r.doc.createElement = function (tag) {
        const e = orig(tag);
        if (String(tag).toLowerCase() === 'canvas') made.push(e);
        return e;
      };
      const url = r.window.fbExportPNG();
      const ops = made.length ? made[made.length - 1].getContext('2d').ops : [];
      console.log(JSON.stringify({
        url: typeof url,
        canvases: made.length,
        text: ops.filter(o => o.op === 'fillText').map(o => String(o.args[0])),
        swatches: ops.filter(o => o.op === 'fillRect').map(o => String(o.fill)),
        cases: ops.filter(o => o.op === 'strokeRect').map(o => String(o.stroke)),
        copied: ops.filter(o => o.op === 'drawImage').length,
      }));
    """, width, height)


def test_the_export_carries_the_map_and_its_title(page):
    got = _export(page)
    assert got["url"] == "string", "the export handed back nothing to save"
    assert got["canvases"] == 1, "the export did not compose onto a canvas"
    assert got["copied"] == 1, "the map itself was never drawn into the export"
    assert any("Tropical" in t or "Global" in t for t in got["text"]), got["text"]


def test_a_storm_export_carries_the_category_ladder_not_the_jet_key(page):
    """THE BUG. A tropical capture is read for what its dots mean, and the
    ladder is the only thing on the page that says so. The jet key it used
    to get instead is not merely the wrong legend -- it is a legend for
    three lines the storm page does not draw."""
    got = _export(page)
    for cat in ("TD", "TS", "Cat 1", "Cat 3", "Cat 5"):
        assert cat in got["text"], f"{cat} missing from the saved key"
    for jet in ("AJ", "PFJ", "STJ", "superposed"):
        assert jet not in got["text"], f"the storm capture wears the {jet} key"
    assert "#000000" in got["swatches"], "no Cat 5 swatch in the ladder"
    assert any("230,240,250" in c for c in got["cases"]), \
        "the black Cat 5 swatch lost the light casing that survives a dark map"


@pytest.fixture(scope="module")
def jet_page(tmp_path_factory):
    """field_page with a traced jet axis: the 300 / 200 mb analysis."""
    import numpy as np
    lon = np.arange(-180, 180, 2.0)
    lat = np.arange(-80, 80, 2.0)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, 20.0)
    v = np.full(gx.shape, 5.0)
    t = fb_meso_web.tile(gx, gy, u, v, name="Global", source="fixture",
                         step_deg=2.0,
                         axes=[{"pts": [[-110.0, 40.0], [-100.0, 42.0]],
                                "cls": "PFJ"}])
    out = tmp_path_factory.mktemp("jg") / "global_300mb.html"
    return fb_meso_web.emit(str(out.parent), "global_300mb", [t],
                            meta={"title": "Global 300 mb Wind",
                                  "source": "fixture", "valid": "now"})


def test_a_field_export_still_carries_the_jet_key(jet_page, field_page):
    """The other half of the branch: nothing about the storm page may cost
    the jet analysis capture the legend it has always had -- and a field
    page that traced no axes (the Satellite & Radar globe) wears none, as
    on screen (Evan, 2026-09-25)."""
    got = _export(jet_page)
    for jet in ("AJ", "PFJ", "STJ", "superposed"):
        assert jet in got["text"], f"the field capture lost the {jet} key"
    assert "Cat 1" not in got["text"], "a field page grew a hurricane ladder"
    bare = _export(field_page)["text"]
    for jet in ("AJ", "PFJ", "STJ", "superposed"):
        assert jet not in bare, f"a page with no jet axes exported a {jet} key"


def test_the_export_leaves_the_interaction_hints_out(page):
    """"drag to spin" shares #keys with the ladder on screen. It is how you
    drive the view, not part of what the view says, and it has no business
    in a filed picture."""
    joined = " ".join(_export(page)["text"]).lower()
    for hint in ("drag to spin", "stays the globe", "right-click",
                 "click a system"):
        assert hint not in joined, f"the saved picture tells the reader to {hint!r}"


# ---------------------------------------------------------------------------
# Contour resolution
#
# Two knobs that were being spent as one. `step_deg` is the grid a contour is
# TRACED on and decides how much shape the line can have at all; the vertex
# thinning is how finely that shape is then described. The first cut traced
# the isobars at 1 degree off a 0.25 degree GFS field and then dropped every
# other vertex — coarse twice over, and visibly faceted the moment the viewer
# scrolls into the flat sector.
# ---------------------------------------------------------------------------
def _straight_then_bent(n=200):
    """A polyline that runs dead straight and then turns hard. A stride
    treats both halves alike; a shape-aware thinner should not."""
    import numpy as np
    xs = np.linspace(0.0, 10.0, n)
    ys = np.where(xs < 5.0, 0.0, (xs - 5.0) ** 2 * 0.4)
    return np.column_stack([xs, ys])


def test_simplify_spends_its_vertices_on_the_bends():
    """THE POINT of replacing seg[::2]. Half an isobar's vertices sit on
    straight runs across an ocean, where they describe nothing."""
    import math
    import numpy as np
    seg = _straight_then_bent()
    kept = G._simplify(seg, 0.03)
    assert len(kept) < len(seg), "nothing was simplified"
    flat = sum(1 for p in kept if p[0] < 5.0)
    bent = sum(1 for p in kept if p[0] >= 5.0)
    assert bent > flat * 2, (
        f"{flat} vertices on the straight half vs {bent} on the bend — the "
        "thinning is still blind to shape")
    # and the line it keeps has to still BE the line: every traced vertex
    # within the tolerance of the SIMPLIFIED POLYLINE (not of its nearest
    # kept vertex — that measures spacing, not fidelity)
    def _dist_to_poly(pt, poly):
        best = float("inf")
        for a, b in zip(poly, poly[1:]):
            vx, vy = b[0] - a[0], b[1] - a[1]
            L = vx * vx + vy * vy
            t = 0.0 if L < 1e-15 else max(0.0, min(
                1.0, ((pt[0] - a[0]) * vx + (pt[1] - a[1]) * vy) / L))
            best = min(best, math.hypot(pt[0] - (a[0] + t * vx),
                                        pt[1] - (a[1] + t * vy)))
        return best
    worst = max(_dist_to_poly(p, kept) for p in seg)
    assert worst <= 0.031, f"the simplified line left the traced one by {worst}"


def test_simplify_never_returns_a_stub():
    """A contour too short to survive simplification is kept as traced —
    better a four-point line than a two-point one that draws as a chord."""
    import numpy as np
    tiny = np.array([[0.0, 0.0], [0.1, 0.02], [0.2, 0.0], [0.1, -0.02],
                     [0.0, 0.0]])
    assert len(G._simplify(tiny, 5.0)) >= 4


def _fine_grid():
    """A 0.25 degree pressure field with a trough NARROWER THAN A DEGREE in
    it — the feature a 1 degree trace cannot see because it never samples
    it."""
    import numpy as np
    lon = np.arange(120.0, 140.0, 0.25)
    lat = np.arange(10.0, 30.0, 0.25)
    gx, gy = np.meshgrid(lon, lat)
    base = 1012.0 + (gy - 20.0) * 0.4
    trough = -18.0 * np.exp(-(((gx - 130.0) / 0.35) ** 2))
    return gx, gy, base + trough


def test_a_feature_narrower_than_a_degree_is_traced():
    """A 0.35 degree trough. At the old 1 degree step the contour generator
    saw at most one sample across it."""
    gx, gy, fld = _fine_grid()
    coarse = G._iso_lines(gx, gy, fld, [1000.0], step_deg=1.0)
    fine = G._iso_lines(gx, gy, fld, [1000.0], step_deg=0.5, simplify_deg=0.03)
    cv = sum(len(l["pts"]) for l in coarse)
    fv = sum(len(l["pts"]) for l in fine)
    assert fv > cv * 1.5, (
        f"0.5 deg trace gave {fv} vertices against {cv} at 1 deg — the finer "
        "step is not reaching the contour generator")


def test_the_isobar_ladder_and_its_key_line_survive_the_finer_trace():
    """Resolution is not allowed to cost the meteorology: still the charts'
    4 mb ladder, still 1012 flagged as the reference line."""
    import numpy as np
    gx, gy, fld = _fine_grid()
    lines = G._iso_lines(gx, gy, fld, np.arange(940.0, 1061.0, 4.0),
                         step_deg=0.5, key=1012.0, simplify_deg=0.03)
    vals = sorted({l["v"] for l in lines})
    assert vals, "no isobars traced at all"
    assert all(abs(v % 4.0) < 1e-6 for v in vals), vals
    keyed = [l for l in lines if l.get("key")]
    assert keyed and all(abs(l["v"] - 1012.0) < 1e-6 for l in keyed)


# ---------------------------------------------------------------------------
# The swept shapes: smoothness measured, not counted
#
# "Smooth" is a property of the TURN at each vertex, so that is what these
# assert. A vertex count can be met by a shape that still has four corners in
# it; a turn-angle bound cannot.
# ---------------------------------------------------------------------------
def _jtwc_shaped():
    """What a JTWC warning actually gives: a handful of points across 5 days."""
    return [{"tau_h": 0, "lon": 140.0, "lat": 15.0},
            {"tau_h": 24, "lon": 139.2, "lat": 18.4},
            {"tau_h": 48, "lon": 138.0, "lat": 22.0},
            {"tau_h": 72, "lon": 136.1, "lat": 26.0},
            {"tau_h": 120, "lon": 133.0, "lat": 31.0}]


def _turns(ring):
    """Every interior turn in a ring, in degrees."""
    import math as _m
    out = []
    for i in range(1, len(ring) - 1):
        ax, ay = ring[i][0] - ring[i - 1][0], ring[i][1] - ring[i - 1][1]
        bx, by = ring[i + 1][0] - ring[i][0], ring[i + 1][1] - ring[i][1]
        na, nb = _m.hypot(ax, ay), _m.hypot(bx, by)
        if na < 1e-9 or nb < 1e-9:
            out.append(0.0)
            continue
        c = max(-1.0, min(1.0, (ax * bx + ay * by) / (na * nb)))
        out.append(_m.degrees(_m.acos(c)))
    return out


def _assert_smooth(ring, what):
    """A swept shape is smooth when its outline has no CHORD in it.

    Not a turn-angle bound: the shapes are unions of per-point reach now, so
    a vertex-to-vertex angle measures the union's discretization rather than
    anything a reader sees, and a cone legitimately comes to a point at the
    storm (its radius at tau 0 is zero). What a reader does see is a long
    straight edge cutting across a curve — the signature of both defects
    this file records, the reversed centerline and the after-the-fact
    repair. So that is what is asserted."""
    frac = _longest_chord_fraction(ring)
    # 15%, not 10%: a swath around a nearly straight track has a genuinely
    # straight flank, and the simplifier collapses it to one long edge. The
    # guard is for an edge that CUTS ACROSS the shape, which runs far higher
    # than that; the tight assertions on this behaviour are the containment
    # and standoff tests, which say what the shape must be rather than what
    # its vertices must not do.
    assert frac < 0.15, (
        f"{what}: one edge carries {frac*100:.0f}% of the outline — that is "
        "a chord across the shape, not a step around it")


def test_the_swept_cone_has_no_chord_across_it():
    ring = G._swept_cone(_jtwc_shaped(), "WP")
    assert len(ring) >= 30, f"only {len(ring)} vertices"
    _assert_smooth(ring, "cone")


def test_the_wind_envelope_has_no_chord_across_it():
    radii = {0: (120, 100, 80, 90), 24: (130, 110, 85, 95),
             48: (140, 120, 90, 100), 72: (150, 130, 95, 110),
             120: (160, 140, 100, 120)}
    ring = G._wind_envelope(_jtwc_shaped(), "WP", radii)
    assert len(ring) >= 30, f"only {len(ring)} vertices"
    _assert_smooth(ring, "34 kt envelope")


def test_densifying_follows_the_bend_instead_of_cutting_it():
    """WHY the centerline is still resampled, now that consecutive shapes are
    joined by capsules. The capsule between two fixes is straight-sided, so a
    sweep off the raw fixes cuts the CHORD of every bend the track makes —
    five fixes, four straight flanks. Splining puts the shapes on the curve,
    and the flanks follow it.

    Measured on the outline rather than on area: the area between a chord and
    its arc is small (a tenth of a percent here) while the shape difference
    is the whole point."""
    from shapely.geometry import Polygon
    fc = _jtwc_shaped()
    raw_pts = [[p["lon"], p["lat"]] for p in fc]
    raw_taus = [float(p["tau_h"]) for p in fc]
    coarse = G._sweep(raw_pts, raw_taus, lambda _i, _t, _b: 60.0)
    fine_pts, fine_taus = G._densify(fc)
    fine = G._sweep(fine_pts, fine_taus, lambda _i, _t, _b: 60.0)
    c_edge = _longest_chord_fraction(coarse)
    f_edge = _longest_chord_fraction(fine)
    assert f_edge < c_edge * 0.8, (
        f"densifying barely changed the outline ({c_edge*100:.1f}% -> "
        f"{f_edge*100:.1f}% worst edge) — the flanks are still chords")
    # and it may only ever ADD: a bend cut by a chord is area the sweep owes
    assert Polygon(fine).area >= Polygon(coarse).area


def test_the_centerline_curves_through_the_fixes_instead_of_cornering():
    """THE FIX behind both of the above. Resampling a piecewise-linear track
    only puts more vertices on the straight bits — the heading is constant
    inside a segment and jumps at every forecast point, so the offset wall
    jumped with it. The centerline is splined through the fixes now."""
    import math as _m
    fc = _jtwc_shaped()
    pts, taus = G._densify(fc)
    head = []
    for i in range(len(pts) - 1):
        head.append(_m.degrees(_m.atan2(pts[i + 1][0] - pts[i][0],
                                        pts[i + 1][1] - pts[i][1])))
    jumps = [abs(b - a) for a, b in zip(head, head[1:])]
    assert max(jumps) < 6.0, (
        f"the heading jumps {max(jumps):.1f} deg — the centerline is still "
        "turning corners at the forecast points")
    # and it still goes exactly where the agency said it would
    for p in fc:
        d = min(_m.hypot(q[0] - p["lon"], q[1] - p["lat"]) for q in pts)
        assert d < 1e-6, f"the spline missed the {p['tau_h']} h fix by {d}"


def test_the_spline_does_not_overshoot_the_track():
    """Centripetal Catmull-Rom, not uniform: the taus are unevenly spaced
    (12-hourly to 72 h, then a 48-hour jump), which is exactly where the
    uniform variety loops. A cone with a loop in it is worse than corners."""
    fc = _jtwc_shaped()
    pts, _ = G._densify(fc)
    lons = [p["lon"] for p in fc]
    lats = [p["lat"] for p in fc]
    pad = 0.5
    assert min(p[0] for p in pts) > min(lons) - pad
    assert max(p[0] for p in pts) < max(lons) + pad
    assert min(p[1] for p in pts) > min(lats) - pad
    assert max(p[1] for p in pts) < max(lats) + pad


def test_both_swept_shapes_share_one_centerline():
    """They are drawn on top of each other. A resolution change that reached
    only one would put a smooth envelope around a faceted cone, so they take
    the same densifier and the same cap count."""
    fc = _jtwc_shaped()
    pts, taus = G._densify(fc)
    assert len(pts) == len(taus)
    # 120 h at _SWEEP_STEP_H, plus the final point
    assert len(pts) == int(120 / G._SWEEP_STEP_H) + 1, len(pts)
    assert taus[0] == 0.0 and taus[-1] == 120.0


def test_a_single_point_forecast_still_yields_nothing_rather_than_raising():
    assert G._swept_cone([{"tau_h": 0, "lon": 140.0, "lat": 15.0}], "WP") == []
    assert G._wind_envelope([{"tau_h": 0, "lon": 140.0, "lat": 15.0}], "WP",
                            {0: (10, 10, 10, 10)}) == []


# ---------------------------------------------------------------------------
# The basketball court
#
# Evan, looking at a live map: "what are these areas? looks like a basketball
# court". They were 34 kt envelopes, drawn inside out.
#
# The envelope is anchored at the latest advisory fix rather than at the
# deck's hour 0, because NHC draws its cone from that fix and the two must
# not disagree near the storm. But the fix is NEWER IN TIME than hour 0, and
# a quick mover can already be past its own hour-3 point. Replacing the
# position and keeping that point makes the centerline's first leg run
# BACKWARDS: every bearing taken off it reverses, the walls swap sides, the
# rear cap is drawn across the front, and the ring crosses itself. The two
# chords closing the crossing are the straight edges — the court.
#
# Seen live on KARINA, whose fix sat 54 nm ALONG-TRACK of its own OFCL hour 0.
# ---------------------------------------------------------------------------
def _karina():
    """KARINA's real geometry on 05 Sep 2026, the shape that showed it."""
    fcst = [{"tau_h": 0, "lon": -142.2, "lat": 21.2},
            {"tau_h": 3, "lon": -142.5, "lat": 21.4},
            {"tau_h": 12, "lon": -143.3, "lat": 21.9},
            {"tau_h": 24, "lon": -144.9, "lat": 22.6},
            {"tau_h": 36, "lon": -146.4, "lat": 23.1},
            {"tau_h": 48, "lon": -148.0, "lat": 23.5},
            {"tau_h": 60, "lon": -149.6, "lat": 24.0},
            {"tau_h": 72, "lon": -151.2, "lat": 24.6}]
    fix = {"lon": -143.0, "lat": 21.7}          # 54 nm along-track of hour 0
    return fcst, fix


def _anchored(fcst, fix):
    """The production anchor, not a copy of it. This used to re-implement
    the four lines storm_layers ran inline; they now live in one function
    that the drawn track and the envelope both go through, and a test that
    kept its own copy would be pinning the shape of code nothing runs."""
    return G._anchor_at_fix(fcst, fix["lat"], fix["lon"])


def test_the_anchor_drops_the_fix_it_has_already_passed():
    fcst, fix = _karina()
    kept = _anchored(fcst, fix)
    assert [p["tau_h"] for p in kept] == [0, 12, 24, 36, 48, 60, 72], \
        "the overtaken hour-3 point is still on the centerline"


def test_the_anchored_centerline_runs_forward():
    """The whole defect in one number: the first leg's heading."""
    import math
    fcst, fix = _karina()
    kept = _anchored(fcst, fix)
    clat = math.cos(math.radians(fix["lat"]))

    def hd(a, b):
        return (math.degrees(math.atan2((b["lon"] - a["lon"]) * clat,
                                        b["lat"] - a["lat"])) + 360) % 360
    track = hd(fcst[0], fcst[-1])
    first = hd(kept[0], kept[1])
    off = abs((first - track + 180) % 360 - 180)
    assert off < 45, (
        f"the first leg heads {first:.0f} deg against a track running "
        f"{track:.0f} deg — it is running backwards again")


def test_a_forecast_the_fix_has_not_overtaken_is_left_alone():
    """The common case: the fix is beside hour 0, not past hour 3. Nothing
    may be dropped, or the envelope loses its near-storm detail."""
    fcst, _ = _karina()
    kept = _anchored(fcst, {"lon": -142.3, "lat": 21.35})
    assert [p["tau_h"] for p in kept] == [p["tau_h"] for p in fcst]


def test_dropping_never_leaves_less_than_a_line():
    """An envelope needs two points. A fix past EVERY forecast point must
    give back the forecast rather than nothing."""
    fcst = [{"tau_h": 0, "lon": -140.0, "lat": 20.0},
            {"tau_h": 12, "lon": -140.5, "lat": 20.3},
            {"tau_h": 24, "lon": -141.0, "lat": 20.6}]
    kept = _anchored(fcst, {"lon": -145.0, "lat": 23.0})
    assert len(kept) >= 2


def _crosses(ring):
    """Does this closed ring intersect itself? The court's straight edges are
    the two chords that close a crossing, so this is the symptom itself."""
    def seg(a, b, c, d):
        def o(p, q, r):
            v = ((q[1] - p[1]) * (r[0] - q[0]) - (q[0] - p[0]) * (r[1] - q[1]))
            return 0 if abs(v) < 1e-12 else (1 if v > 0 else 2)
        o1, o2, o3, o4 = o(a, b, c), o(a, b, d), o(c, d, a), o(c, d, b)
        return o1 != o2 and o3 != o4
    n = len(ring)
    for i in range(n):
        a, b = ring[i], ring[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue                       # they share the closing vertex
            c, dd = ring[j], ring[(j + 1) % n]
            if seg(a, b, c, dd):
                return (i, j)
    return None


def test_the_envelope_ring_does_not_cross_itself():
    fcst, fix = _karina()
    radii = {0: (110, 90, 70, 80), 12: (115, 95, 72, 84), 24: (120, 100, 75, 88),
             36: (125, 105, 78, 92), 48: (130, 110, 80, 96),
             60: (135, 115, 82, 100), 72: (140, 120, 85, 104)}
    ring = G._wind_envelope(_anchored(fcst, fix), "EP", radii)
    assert len(ring) > 60
    hit = _crosses(ring)
    assert hit is None, (
        f"the envelope crosses itself at segments {hit} — that is the "
        "basketball court, drawn inside out")


def test_the_envelope_reaches_behind_the_storm():
    """The wind field BEHIND the centre. It used to be a cap walked off the
    heading, and on a reversed heading it landed across the FRONT — which is
    what put a lobe on the wrong side of every storm. The union has no cap
    to orient: the shape at the current position carries the storm's own
    34 kt reach in every direction, so this asks the shape directly."""
    import math
    from shapely.geometry import Polygon, LineString
    fcst, fix = _karina()
    reach = 110.0
    radii = {t: (reach, reach, reach, reach)
             for t in (0, 12, 24, 36, 48, 60, 72)}
    kept = _anchored(fcst, fix)
    ring = G._wind_envelope(kept, "EP", radii)
    P = Polygon(ring)
    clat = math.cos(math.radians(fix["lat"]))
    track = (math.degrees(math.atan2((fcst[-1]["lon"] - fcst[0]["lon"]) * clat,
                                     fcst[-1]["lat"] - fcst[0]["lat"])) + 360) % 360
    rear = math.radians((track + 180) % 360)
    ray = LineString([(fix["lon"], fix["lat"]),
                      (fix["lon"] + math.sin(rear) * 12 / clat,
                       fix["lat"] + math.cos(rear) * 12)])
    hit = ray.intersection(P.boundary)
    pts = [hit] if hit.geom_type == "Point" else list(getattr(hit, "geoms", []))
    assert pts, "the envelope does not reach behind the storm at all"
    back = max(math.hypot((q.x - fix["lon"]) * clat, q.y - fix["lat"])
               for q in pts if q.geom_type == "Point") * 60.0
    assert back > reach * 0.75, (
        f"the envelope reaches only {back:.0f} nm behind the storm on a "
        f"{reach:.0f} nm wind field — the rear of the field is missing")


# ---------------------------------------------------------------------------
# The other way a swept shape crosses itself
#
# Not a bad centerline (that is _drop_overtaken above) but the construction
# itself. Walking a boundary out one side of a track and back down the other
# draws the swept region correctly only while the track is straighter than
# the offset is wide -- and a 130 kt hurricane carries 150 nm of 34 kt wind
# and turns through 60 degrees in twelve hours. The walls lapped, the ring
# came back a bowtie, and repairing that after the fact cut a straight chord
# across the shape: which is how KARINA and MARIE ended up with an envelope
# sitting INSIDE the cone it is supposed to contain.
#
# Both shapes are unions of per-point reach now (_sweep), so there are no
# walls to cross. These pin that, and pin the chord that used to be left
# behind by the repair.
# ---------------------------------------------------------------------------
def _longest_chord_fraction(ring):
    """The longest edge as a fraction of the whole perimeter. A repair chord
    across a swept shape is a single edge carrying a big slice of it; every
    honest edge is one step of the outline."""
    import math as _m
    n = len(ring)
    seg = [_m.hypot(ring[(i + 1) % n][0] - ring[i][0],
                    ring[(i + 1) % n][1] - ring[i][1]) for i in range(n)]
    total = sum(seg) or 1.0
    return max(seg) / total


def test_a_sharply_recurving_storm_gets_a_simple_envelope():
    """LOWELL's shape: a big wind field on a track that turns hard right at
    hour 0. The walked ring bowties; what ships must not."""
    from shapely.geometry import Polygon
    fcst = [{"tau_h": 0, "lon": -162.4, "lat": 13.4},
            {"tau_h": 12, "lon": -163.4, "lat": 13.8},
            {"tau_h": 24, "lon": -164.1, "lat": 14.6},
            {"tau_h": 36, "lon": -164.2, "lat": 15.7},
            {"tau_h": 48, "lon": -163.8, "lat": 17.0},
            {"tau_h": 72, "lon": -162.6, "lat": 19.7},
            {"tau_h": 120, "lon": -160.5, "lat": 25.6}]
    radii = {p["tau_h"]: (150, 130, 110, 130) for p in fcst}
    ring = G._wind_envelope(fcst, "EP", radii)
    assert len(ring) > 40
    assert Polygon(ring).is_valid, "a 130 kt recurver still ships a bowtie"
    assert _crosses(ring) is None


def test_the_cone_takes_the_same_repair():
    """It is the same offset construction, so it has the same failure and
    must have the same guard — a cone with a loop in it is worse than one
    with corners."""
    from shapely.geometry import Polygon
    fcst = [{"tau_h": 0, "lon": 140.0, "lat": 15.0},
            {"tau_h": 12, "lon": 138.5, "lat": 15.4},
            {"tau_h": 24, "lon": 137.4, "lat": 16.6},
            {"tau_h": 36, "lon": 137.2, "lat": 18.4},
            {"tau_h": 48, "lon": 138.0, "lat": 20.4},
            {"tau_h": 120, "lon": 143.0, "lat": 28.0}]
    ring = G._swept_cone(fcst, "WP")
    assert len(ring) > 40
    assert Polygon(ring).is_valid


# ---------------------------------------------------------------------------
# The 34 kt danger swath is the DRAWN PRODUCT's layer
#
# tropical_atl/_epac/_wpac have drawn this all along -- "34-kt Wind Danger
# Area (FrostByte swath)", the cyan dashed outline on the cone-forecast PNG --
# and the globe was computing a weaker version of the same claim beside it.
# Evan, comparing the two: "yes it is correct here. just copy what this does."
#
# So it was copied, constant for constant. These are the tripwires that keep
# it copied: the sizing numbers are read straight back out of the product
# modules by AST (no import -- those pull in cartopy and matplotlib, and this
# module is the light half of the build on purpose).
# ---------------------------------------------------------------------------
def _module_const(path, name):
    """One module-level literal, read without importing the module."""
    import ast
    tree = ast.parse(open(_fb_sources.source(path[:-3]),
                          encoding="utf-8").read())
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return ast.literal_eval(node.value)
    raise AssertionError(f"{path} no longer defines {name}")


@pytest.mark.parametrize("basin,module", [
    ("AL", "tropical_atl.py"), ("EP", "tropical_epac.py"),
    ("CP", "tropical_epac.py"), ("WP", "tropical_wpac.py"),
    ("IO", "tropical_wpac.py"), ("SH", "tropical_wpac.py"),
])
def test_the_swath_table_matches_the_drawn_products(basin, module):
    """The globe and the PNG must pad the same layer by the same amount.
    They had already drifted several nm apart by lead time before this."""
    theirs = _module_const(module, "TRACK_ERROR_NM")
    mine = G._SWATH_ERR_NM[basin]
    assert mine == theirs, (
        f"{basin}: the globe's swath table and {module}'s TRACK_ERROR_NM "
        f"disagree — {sorted(set(mine.items()) ^ set(theirs.items()))}")


@pytest.mark.parametrize("module", ["tropical_atl.py", "tropical_epac.py",
                                    "tropical_wpac.py"])
def test_the_swath_sizing_constants_match_the_drawn_products(module):
    assert G._SWATH_BASE_NM == _module_const(module, "SWATH_BASE_BUFFER_NM")
    assert G._SWATH_ERROR_SCALE == _module_const(module, "DANGER_ERROR_SCALE")


def test_the_swath_is_not_the_cone_table():
    """Two tables that sound like one quantity. A future tidy-up that
    collapses them puts the swath back on cone-sized padding, which is the
    bug this whole section exists for."""
    assert G._SWATH_ERR_NM["EP"] != G._CONE_NM["EP"]


def test_the_swath_stands_off_the_cone_it_is_drawn_around():
    """THE COMPLAINT, as a number. Evan: "the 34 knot wind contour should be
    a persistent distance away from the cone, how could the storm go full
    left and it still have no 34 kt wind impacts on that side".

    It could not, and the swath must never touch the cone: a centre anywhere
    on that boundary still blows 34 kt for its own radius beyond it, plus the
    fixed standoff, plus the scaled position error."""
    from shapely.geometry import Polygon, Point
    fcst = [{"tau_h": t, "lon": -143.0 - t * 0.11, "lat": 21.7 + t * 0.04}
            for t in (0, 12, 24, 36, 48, 60, 72)]
    radii = {t: (120, 110, 110, 110) for t in (0, 12, 24, 36, 48, 60, 72)}
    cone = G._swept_cone(fcst, "EP")
    ring = G._wind_envelope(fcst, "EP", radii, cone=cone)
    assert ring and cone
    P, C = Polygon(ring), Polygon(cone)
    assert P.contains(C), "the swath does not even contain the cone"
    gaps = [Point(p).distance(P.boundary) * 60.0
            for p in cone[::max(1, len(cone) // 120)]]
    assert min(gaps) > 60.0, (
        f"the swath comes within {min(gaps):.0f} nm of the cone edge — it is "
        "restating the cone rather than standing off it")


def test_a_weakening_storm_still_gets_a_swath():
    """Past the hour it drops below 34 kt the wind radii are zero, and the
    swath there is pure position uncertainty — it must not pinch shut, which
    is what a wind-radius-only construction would do."""
    from shapely.geometry import Polygon
    fcst = [{"tau_h": t, "lon": -143.0 - t * 0.11, "lat": 21.7 + t * 0.04}
            for t in (0, 12, 24, 36, 48, 60, 72)]
    radii = {0: (120, 110, 110, 110), 12: (110, 100, 100, 100),
             24: (90, 80, 80, 80), 36: (60, 50, 50, 50),
             48: (0, 0, 0, 0), 60: (0, 0, 0, 0), 72: (0, 0, 0, 0)}
    ring = G._wind_envelope(fcst, "EP", radii)
    assert ring
    P = Polygon(ring)
    assert P.is_valid
    far = fcst[-1]
    from shapely.geometry import Point
    assert P.contains(Point(far["lon"], far["lat"])), \
        "the swath pinched shut where the storm stops being a tropical storm"


# ---------------------------------------------------------------------------
# Three clocks, one map
#
# Evan, on a live page: "can you get the mslp and the initial cyclone spot
# synchronized? also it doesn't look like lowell is plotted on the initial
# spot, it looks like its name and wind is marked on the 2nd plot".
#
# EP122026 LOWELL, 08 Sep 2026 0927Z, running 18 kt north of Hawaii. Three
# different hours were drawn as one picture:
#
#   19.5N  the GFS 00Z ANALYSIS low, under an f000 fill nine hours old
#   21.1N  the 06Z b-deck fix, where the best track stopped and where the
#          OFCL hour-0 dot sat with the hour-0 wind field around it
#   21.9N  the 09Z advisory fix, carrying the glyph, the name and "95kt"
#
# Every one of them was correct and the map was wrong: the pressure centre
# sat 150 nm from the storm it belonged to, and the labelled cyclone looked
# like the second point on its own forecast.
#
# The fills are now asked for at the hour the map is valid at, and hour 0 --
# which is a FIX, not a forecast -- is the marker's.
# ---------------------------------------------------------------------------
def _lowell():
    """LOWELL's real geometry that morning."""
    fcst = [{"tau_h": 0, "lon": -161.0, "lat": 21.1, "vmax_kt": 95},
            {"tau_h": 12, "lon": -160.6, "lat": 24.0, "vmax_kt": 78},
            {"tau_h": 24, "lon": -161.0, "lat": 26.2, "vmax_kt": 61},
            {"tau_h": 36, "lon": -162.4, "lat": 27.6, "vmax_kt": 53}]
    hist = [[-162.9, 17.0, 100.0], [-162.2, 18.0, 95.0],
            [-161.5, 19.5, 95.0], [-161.0, 21.1, 95.0]]
    return fcst, hist, (21.9, -160.8, 95.0)


def test_the_environment_fill_is_valid_when_the_map_is(monkeypatch, tmp_path):
    """THE FIRST HALF OF THE COMPLAINT. A cycle becomes a candidate three and
    a half hours after its own hour, so f000 of the newest one is between
    3.5 and 9.5 hours old the whole time it is newest — and the storms on top
    of it are current. The hour asked for is the hour the map is FOR."""
    from datetime import datetime, timezone
    import requests
    asked = []

    class _Refused:
        status_code, content = 404, b""

    monkeypatch.setattr(G, "_gfs_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(requests, "get",
                        lambda url, **kw: asked.append(url) or _Refused())
    now = datetime(2026, 9, 8, 9, 41, tzinfo=timezone.utc)
    assert G._gfs_fields(now=now) is None          # every candidate refused
    files = [u.split("&file=")[1].split("&")[0] for u in asked]
    assert files[0] == "gfs.t06z.pgrb2.0p25.f003", (
        f"the first thing asked for is {files[0]} — 06Z f003 is the run hour "
        "that lands on 09Z, which is when this map is valid")
    # the analyses are the BACKSTOP, not the first answer: an older cycle
    # timed onto the map beats a newer one three hours behind it
    timed = [f for f in files if not f.endswith("f000")]
    assert files.index("gfs.t06z.pgrb2.0p25.f000") > len(timed) - 1
    assert "gfs.t00z.pgrb2.0p25.f009" in files, \
        "the previous run was never offered the hour that lands on 09Z"


def test_the_fill_hour_is_snapped_to_the_advisory_clock():
    """Not to the minute. GFS 0.25 posts hourly, but chasing the clock hour
    by hour refetches fifteen megabytes for a synchronization the advisories
    themselves do not have — they come on threes, and so does this."""
    from datetime import datetime, timezone

    def at(h, m):
        return G._env_valid_at(datetime(2026, 9, 8, h, m, tzinfo=timezone.utc))
    assert at(9, 41).hour == 9 and at(9, 41).minute == 0
    assert at(10, 20).hour == 9
    assert at(13, 5).hour == 12
    assert all(t.hour % G.ENV_STEP_H == 0 for t in (at(0, 5), at(7, 59),
                                                    at(20, 30)))


def test_the_fill_is_built_for_the_hour_the_STORMS_are_at():
    """A MARKER IS NEVER IN THE FUTURE. Snapping the wall clock to the
    nearest three hours asked, at 1353Z, for a field valid 1500Z — and put a
    1500Z pressure centre beside a marker on the 1200Z fix: three hours
    apart again, the other way. The newest fix on the map is the hour, and
    with nothing to go on the clock rounds DOWN."""
    from datetime import datetime, timezone
    now = datetime(2026, 9, 8, 13, 53, tzinfo=timezone.utc)
    assert G._env_valid_at(now, ["2026-09-08T12:00:00.000Z"]).hour == 12
    # the NEWEST of them, not the first
    assert G._env_valid_at(now, ["2026-09-08T09:00:00.000Z",
                                 "2026-09-08T12:00:00.000Z"]).hour == 12
    # nothing usable: down to the step, never up
    assert G._env_valid_at(now).hour == 12
    assert G._env_valid_at(now, ["", None, "not a time"]).hour == 12
    assert G._env_valid_at(datetime(2026, 9, 8, 14, 59,
                                    tzinfo=timezone.utc)).hour == 12


def test_the_fills_are_aimed_at_the_storms_the_page_carries(monkeypatch):
    """...and the fix times actually reach the fetch. add_env is the path
    that matters: the launcher builds the storms first, puts them on screen,
    and folds the fields in afterwards off the payload alone."""
    seen = {}
    monkeypatch.setattr(G, "_gfs_fields",
                        lambda timeout=180, now=None, fixes=():
                        seen.setdefault("fixes", list(fixes)) and None)
    monkeypatch.setattr(G, "sst_tile", lambda: None)
    G.add_env({"tiles": [], "storms": [
        {"id": "EP122026", "fix_t": "2026-09-08T12:00:00.000Z"},
        {"id": "WP222026", "fix_t": ""}]})
    assert seen.get("fixes") == ["2026-09-08T12:00:00.000Z"], seen


def test_the_layer_says_which_run_and_which_hour(monkeypatch):
    """A fill that is no longer always an analysis owes the reader both: the
    run that made it, and the hour it describes."""
    import numpy as np
    from datetime import datetime, timedelta, timezone
    ny, nx = 30, 60
    cyc = datetime(2026, 9, 8, 6, tzinfo=timezone.utc)
    g = {"lat": np.linspace(-80, 80, ny), "lon": np.linspace(-180, 177, nx),
         "prmsl": np.full((ny, nx), 101300.0), "cycle": cyc, "fhr": 3,
         "valid": cyc + timedelta(hours=3)}
    t = G._gfs_env_tile("mslp", "MSLP", g)
    assert "06Z f003" in t["source"], t["source"]
    assert "valid 08 Sep 09Z" in t["source"], t["source"]


def test_the_forecast_starts_where_the_storm_is():
    """THE SECOND HALF. NHC advises on threes and writes the b-deck on sixes,
    so the OFCL hour-0 position is routinely a fix older than the marker.
    Drawn as it came, the map had an unlabelled dot at hour 0 and the named
    glyph a step further along — which is exactly what it looked like."""
    fcst, _, (lat, lon, vmax) = _lowell()
    kept = G._anchor_at_fix(fcst, lat, lon, vmax)
    assert (kept[0]["lat"], kept[0]["lon"]) == (lat, lon), \
        "hour 0 is still on the deck's fix, half a step behind the storm"
    assert kept[0]["vmax_kt"] == vmax, \
        "the initial dot carries the previous cycle's intensity"
    assert [p["tau_h"] for p in kept[1:]] == [12, 24, 36], \
        "a later tau moved — those are NHC's and are not ours to touch"
    assert fcst[0]["lat"] == 21.1, "the caller's forecast was mutated"


def test_a_fix_beside_hour_zero_moves_nothing():
    """On the synoptic hours the two are the same fix rounded twice — both
    feeds report to a tenth of a degree — and the line must not jitter on
    the difference."""
    fcst, _, _ = _lowell()
    kept = G._anchor_at_fix(fcst, 21.12, -161.02, 95.0)      # under 2 nm
    assert (kept[0]["lat"], kept[0]["lon"]) == (21.1, -161.0)


def test_a_three_hourly_step_is_not_rounding():
    """...and the bar is low enough to catch one. EP132026 MARIE, ambling at
    8 kt, put its 09Z advisory 24 nm from its own 06Z hour 0: a real step,
    and a visible gap between the glyph and the dot."""
    fcst, _, _ = _lowell()
    kept = G._anchor_at_fix(fcst, 21.4, -160.75, 95.0)
    assert (kept[0]["lat"], kept[0]["lon"]) == (21.4, -160.75), \
        "a slow storm's three-hourly step read as rounding noise"


def test_the_best_track_runs_up_to_the_marker():
    """The same split from behind: the drawn history stopped at the last
    b-deck fix and left the glyph hanging off the end of its own line."""
    _, hist, (lat, lon, vmax) = _lowell()
    out = G._join_fix(hist, lat, lon, vmax)
    assert out[-1] == [lon, lat, vmax]
    assert out[:-1] == hist, "the b-deck's own fixes were disturbed"


def test_a_feed_position_behind_the_deck_is_not_appended():
    """Guarded on direction, not on trust. A stale feed position appended to
    a newer deck draws the last leg backwards."""
    _, hist, _ = _lowell()
    assert G._join_fix(hist, 19.4, -161.6, 95.0) == hist


def test_a_dateline_crossers_fix_joins_its_own_frame():
    """_bdeck_track unwraps the track past 180 to keep it continuous. A raw
    feed longitude appended to that would draw a segment right around the
    world."""
    hist = [[178.0, 12.0, 55.0], [179.4, 12.8, 60.0], [180.6, 13.4, 65.0]]
    out = G._join_fix(hist, 14.0, -178.4, 70.0)     # the feed's raw longitude
    assert out[-1][0] == pytest.approx(181.6), out[-1]
    assert abs(out[-1][0] - hist[-1][0]) < 5.0, \
        "the last leg jumps most of the way around the world"


def test_the_newer_of_the_two_fixes_owns_the_marker(stubbed, monkeypatch):
    """The feed is usually ahead of the deck, but not always — a b-deck
    posted while the next advisory is being written leads instead, and the
    marker follows whichever fix is actually newer."""
    from datetime import datetime, timedelta, timezone
    st = _sys()
    st["lat"], st["lon"] = 12.0, -50.0            # a plainly older advisory
    st["fix_t"] = (datetime.now(timezone.utc)
                   - timedelta(days=400)).strftime("%Y-%m-%dT%H:%M:%SZ")
    G.storm_layers(st)
    assert (st["lat"], st["lon"]) == (17.0, -63.4), \
        "the marker stayed on an advisory the b-deck has overtaken"
    assert st["fix_t"].startswith("2026-08-28T18"), st["fix_t"]


def test_a_current_advisory_keeps_the_marker(stubbed):
    """...and the common case is untouched: an advisory newer than the deck
    is the position, which is the whole reason the feed is read at all."""
    from datetime import datetime, timezone
    st = _sys()
    st["lat"], st["lon"] = 17.4, -63.6
    st["fix_t"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    G.storm_layers(st)
    assert (st["lat"], st["lon"]) == (17.4, -63.6)
    assert st["hist"][-1] == [-63.6, 17.4, 95.0], \
        "the track did not run up to the advisory fix"


def test_the_marker_carries_the_hour_it_is_for(monkeypatch):
    """The stamp itself has to reach the wire, or the readout cannot say
    which clock the position is on."""
    import tc_discussion as td
    monkeypatch.setattr(td, "list_active_storms", lambda timeout=25: [
        {"id": "ep122026", "name": "LOWELL", "classification": "HU",
         "lat": 21.9, "lon": -160.8, "vmax_kt": 95, "mslp_mb": 963,
         "last_update": "2026-09-08T09:00:00.000Z", "advisory": "049"}])
    monkeypatch.setattr(G, "warning_agency", lambda b: "NHC")
    import sat_tcweb
    monkeypatch.setattr(sat_tcweb, "active_storms", lambda: [])
    got = G.active_systems()
    assert got[0]["fix_t"] == "2026-09-08T09:00:00.000Z"


# ---------------------------------------------------------------------------
# The cone belongs to an advisory, and advisories have letters
#
# Evan, on the next build: "now the cone lags behind the initial point".
#
# EP122026 LOWELL again, 1301Z. Everything else on the map was on the 1200Z
# fix — the marker, the best track, the forecast's hour 0 — and the cone was
# the one drawn from the 0900Z position, 60 nm to the south. It was not a
# stale download: NHC had published ep122026_5day_049A.zip at 1200Z with the
# cone redrawn, and the builder asked for ep122026_5day_049.zip. It stripped
# the "A" out of advisory 049A to make the filename, got a 200 from a real
# file three hours older, and never fell through to _latest, which was the
# right package all along.
#
# An intermediate advisory is an advisory. Its letter is part of its name.
# ---------------------------------------------------------------------------
def test_the_advisory_letter_survives_into_the_filename():
    """049A is not 049. They are three hours and sixty miles apart."""
    assert G._adv_slug("049a") == "049A"
    assert G._adv_slug("049A") == "049A"
    assert G._adv_slug("49") == "049"
    assert G._adv_slug("9") == "009"
    # ...and nothing that is not an advisory number becomes one
    assert G._adv_slug("") == "" and G._adv_slug(None) == ""
    assert G._adv_slug("ADV 3") == ""


def test_the_cone_is_asked_for_by_the_advisory_that_is_on_the_map(monkeypatch):
    """The numbered package first — it is the cone belonging to the very
    advisory the marker came from — and _latest only as the fallback."""
    import requests
    asked = []

    class _Refused:
        status_code, content = 404, b""

    monkeypatch.setattr(requests, "get",
                        lambda url, **kw: asked.append(url) or _Refused())
    assert G._nhc_cone("EP122026", "049a") == ([], None)
    names = [u.rsplit("/", 1)[-1] for u in asked]
    assert names == ["ep122026_5day_049A.zip", "ep122026_5day_latest.zip"], \
        names


def test_a_cone_that_is_not_drawn_from_this_fix_says_so(stubbed, monkeypatch):
    """Some lag is normal — the best track is fixed on the synoptic sixes and
    a cone is published with an advisory, so a storm being analyzed but not
    re-advised has moved on. What the map may not do is draw the two as one
    claim: the package carries the position it was drawn from, so this is
    measured rather than assumed."""
    st = _sys()
    st["lat"], st["lon"] = 17.0, -63.4
    monkeypatch.setattr(G, "_nhc_cone",
                        lambda sid, adv="": ([[-64, 16], [-62, 16], [-62, 18]],
                                             [-64.4, 16.6]))   # ~70 nm back
    G.storm_layers(st)
    assert st["cone_src"] == "NHC"
    assert st.get("cone_lag_nm") and 60 < st["cone_lag_nm"] < 80, \
        st.get("cone_lag_nm")


def test_a_cone_drawn_from_this_fix_says_nothing(stubbed, monkeypatch):
    """...and the normal case stays quiet. A note on every storm is a note
    nobody reads."""
    st = _sys()
    st["lat"], st["lon"] = 17.0, -63.4
    monkeypatch.setattr(G, "_nhc_cone",
                        lambda sid, adv="": ([[-64, 16], [-62, 16], [-62, 18]],
                                             [-63.4, 17.0]))
    G.storm_layers(st)
    assert st["cone_src"] == "NHC" and not st.get("cone_lag_nm")


def test_a_package_without_a_track_layer_still_ships_its_cone(stubbed,
                                                              monkeypatch):
    """The origin is a CHECK, not a requirement. A package that does not
    carry one draws its cone unremarked, the way every package did before
    the check existed."""
    st = _sys()
    st["lat"], st["lon"] = 17.0, -63.4
    monkeypatch.setattr(G, "_nhc_cone",
                        lambda sid, adv="": ([[-64, 16], [-62, 16], [-62, 18]],
                                             None))
    G.storm_layers(st)
    assert st["cone"] and st["cone_src"] == "NHC"
    assert not st.get("cone_lag_nm")


# ---------------------------------------------------------------------------
# 2026-09-21: three ways the globe drew a storm wrong at once
# ---------------------------------------------------------------------------
def _recurving():
    """POLO (EP172026) off its 06Z OFCL: east first, then back northwest."""
    return [{"tau_h": t, "lat": la, "lon": lo, "vmax_kt": 40}
            for t, la, lo in ((0, 15.5, -104.0), (3, 15.5, -103.8),
                              (12, 15.5, -103.1), (24, 15.3, -102.5),
                              (36, 15.3, -102.0), (48, 15.9, -102.4),
                              (60, 16.6, -103.0), (72, 17.5, -104.1),
                              (96, 18.7, -106.6), (120, 19.8, -109.0))]


def test_a_recurving_forecast_keeps_its_last_days():
    """Only the LEADING overtaken points come off. The first cut judged
    every tau against the first leg's heading, so a track that turns back
    lost its day-4 and day-5 points and NHC's cone ran two days past the
    end of the line drawn inside it (Polo, Odalys and Fay, 2026-09-21)."""
    kept = G._anchor_at_fix(_recurving(), 15.5, -103.8, 40.0)
    taus = [p["tau_h"] for p in kept]
    assert taus[-2:] == [96, 120], taus
    assert taus == [0, 12, 24, 36, 48, 60, 72, 96, 120], taus


def test_the_public_deck_is_not_shadowed_by_an_older_archive(monkeypatch):
    """The assembled archive ADDS aids; it never stands in for a newer
    official forecast the public deck already has."""
    import tc_discussion as td
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: _bdeck())
    monkeypatch.setattr(td, "fetch_adeck",
                        lambda sid: _aged_adeck(3, 17.0, -63.4))
    old = _aged_adeck(9, 16.4, -61.4).replace("AP01", "HFSA")
    monkeypatch.setattr(td, "spliced_adeck", lambda sid: (old, 1.0, "x.dat"))
    monkeypatch.setattr(G, "_nhc_cone", lambda sid, adv="": ([], None))
    st = _sys("AL042026", "AL")
    G.storm_layers(st)
    assert st["fcst"], st.get("no_fcst")
    assert st["fcst"][-1]["lon"] == -76.0, \
        "the archive's older cycle was drawn over the public deck's newer one"


def test_a_recycled_invests_old_best_track_is_not_drawn(monkeypatch):
    """WP912026 on 2026-09-21: the b-deck still held August's 91W, and its
    last fix was joined to today's invest by a 1,500 nm line."""
    import tc_discussion as td
    monkeypatch.setattr(td, "fetch_bdeck", lambda sid: _bdeck())
    monkeypatch.setattr(td, "fetch_adeck", lambda sid: "")
    monkeypatch.setattr(td, "spliced_adeck", lambda sid: (None, None, None))
    monkeypatch.setattr(G, "_jtwc_forecast", lambda sid, basin: ([], None))
    st = _sys("AL912026", "AL", invest=True)
    st.update(lat=11.3, lon=-30.0, vmax=15.0)     # far from the deck's 17N 63W
    G.storm_layers(st)
    assert st["hist"] == [], st["hist"]
    assert (st["lat"], st["lon"], st["vmax"]) == (11.3, -30.0, 15.0)
    # ...and a deck that IS this storm is still drawn, up to the marker.
    st = _sys("AL052026", "AL")
    st.update(lat=17.2, lon=-63.6, vmax=95.0)
    G.storm_layers(st)
    assert len(st["hist"]) >= 4

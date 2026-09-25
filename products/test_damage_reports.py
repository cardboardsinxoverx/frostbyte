"""Storm reports and damage surveys: the reader, the plates, and the globe.

Evan, 2026-09-20: "i want to create a tab for damage reports for severe
weather in my specialty plots tab ... like the mesoanalysis with the globe
... then i want to also be able to produce separate png charts".

What these pin, and why each one is here rather than being obvious:

1. THE FAMILY RULES ARE ORDERED, and the order is the whole trick. "MARINE
   TSTM WIND" has to reach the thunderstorm rule before any bare wind rule
   and "NON-TSTM WND GST" has to reach the non-convective rule before
   either, or a downburst and a gradient gust end up the same color.

2. THE CONVECTIVE DAY IS NOT A CALENDAR DAY. SPC's file for the 19th runs
   12Z on the 19th to 12Z on the 20th, so an 0002 row belongs to the 20th —
   and a window ending at exactly 12Z must not drag in the next day's file.
   Both of those were real bugs in this code before these tests existed.

3. A CIRCLE IS A CIRCLE. The density product counts reports within 25
   statute miles, and a degree of longitude is 79 km at 45N — so an
   uncorrected box reaches nearly twice as far east-west as north-south and
   the map shows ellipses that are an artifact of the arithmetic.

4. THE DATELINE IS REAL HERE. Alaska files reports at -171 and Guam at
   +146, in the same feed, on the same day. Any view holding both has
   W > E, and the obvious `w <= lon <= e` is false for every point in it.

5. THE VIEWER DRAWS WHAT THE PAYLOAD SAYS. The hazard table, the magnitude
   ladders and the EF colors all ride the wire from fb_lsr — a family added
   there must appear on the globe with no second edit in JavaScript.

6. THE GUI'S REGION LIST MIRRORS THE ENGINE'S. It is mirrored rather than
   imported so the launcher does not pull cartopy to fill a combo; this is
   the net under that.

No network: every feed is fed from a fixture.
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
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fb_lsr                                              # noqa: E402

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


@pytest.fixture(autouse=True)
def _no_cache(tmp_path, monkeypatch):
    """Every test gets its own cache root. Without this a fixture written by
    one test is served to the next one, and a test that asserts on a fetch
    passes because of a file a different test left behind."""
    monkeypatch.setattr(fb_lsr, "CACHE_DIR", str(tmp_path / "lsr"))


# A default that an explicit None can still override. `when=None` has to
# mean "a real report nobody could time", which is a case with its own test —
# and `when or <default>` quietly turned it back into a timed one.
_UNSET = object()


def _rep(kind, lat=32.0, lon=-90.0, mag=None, unit="", when=_UNSET, **kw):
    if when is _UNSET:
        when = datetime(2026, 3, 11, 18, 0, tzinfo=timezone.utc)
    return fb_lsr.norm(kind=kind, lat=lat, lon=lon, mag=mag, unit=unit,
                       when=when, feed="lsr", **kw)


# ===========================================================================
# 1 — the family rules
# ===========================================================================
@pytest.mark.parametrize("typetext,want", [
    ("TORNADO", "torn"), ("LANDSPOUT", "torn"), ("WATERSPOUT", "torn"),
    ("FUNNEL CLOUD", "torn"),
    ("TSTM WND DMG", "wind"), ("TSTM WND GST", "wind"),
    # the qualifier cases: each has to reach its own rule before a looser
    # one that would also match
    ("MARINE TSTM WIND", "wind"),
    ("NON-TSTM WND GST", "nonconv"), ("NON-TSTM WND DMG", "nonconv"),
    ("HIGH WIND", "nonconv"), ("DUST STORM", "nonconv"),
    ("HAIL", "hail"), ("MARINE HAIL", "hail"),
    ("FLASH FLOOD", "flood"), ("FLOOD", "flood"), ("COASTAL FLOOD", "flood"),
    ("STORM SURGE", "flood"), ("DEBRIS FLOW", "flood"),
    ("HEAVY RAIN", "rain"), ("RAIN", "rain"),
    ("SNOW", "winter"), ("HEAVY SNOW", "winter"), ("FREEZING RAIN", "winter"),
    ("BLIZZARD", "winter"), ("AVALANCHE", "winter"),
    ("LIGHTNING", "other"), ("DENSE FOG", "other"), ("WILDFIRE", "other"),
])
def test_a_report_lands_in_the_right_family(typetext, want):
    assert fb_lsr.family(typetext) == want


def test_an_unknown_report_type_is_kept_rather_than_dropped():
    """An office that starts reporting something new shows up as a purple
    dot somebody asks about, not as silence."""
    assert fb_lsr.family("SOMETHING NOBODY HAS TYPED BEFORE") == "other"
    assert "other" in fb_lsr.HAZARDS


def test_significant_severe_follows_spcs_thresholds():
    assert fb_lsr.significant(_rep("hail", mag=2.00, unit="in"))
    assert not fb_lsr.significant(_rep("hail", mag=1.75, unit="in"))
    assert fb_lsr.significant(_rep("wind", mag=75.0, unit="mph"))
    assert not fb_lsr.significant(_rep("wind", mag=74.0, unit="mph"))


def test_a_tornado_report_is_never_called_significant():
    """An LSR carries no rating — the rating comes from a survey days
    later — so calling a tornado significant at report time would be
    inventing the EF number the DAT feed exists to supply."""
    assert not fb_lsr.significant(_rep("torn", mag=3.0))
    assert "torn" not in fb_lsr.SIGNIFICANT


def test_units_fold_however_the_office_typed_them():
    """The same feed carries MPH, mph and Inch in one day's reports."""
    assert fb_lsr.fold_unit("MPH") == "mph"
    assert fb_lsr.fold_unit("Inch") == "in"
    assert fb_lsr.norm(kind="hail", when=None, lat=1, lon=1,
                       unit="INCHES")["unit"] == "in"


# ===========================================================================
# 2 — the convective day
# ===========================================================================
_SPC_CSV = (
    "Time,F_Scale,Location,County,State,Lat,Lon,Comments\n"
    "1730,UNK,3 N FOO,BAR,MS,32.10,-88.40,TORNADO REPORTED\n"
    "Time,Speed,Location,County,State,Lat,Lon,Comments\n"
    "2300,76,ANYTOWN,BAZ,AL,33.00,-87.00,TREES DOWN\n"
    "0002,UNK,LATE PLACE,QUX,GA,34.00,-84.00,AFTER MIDNIGHT\n"
    "Time,Size,Location,County,State,Lat,Lon,Comments\n"
    "2100,275,HAILTOWN,QUUX,TN,35.00,-86.00,BASEBALL\n"
    "1900,100,SMALLHAIL,CORGE,KY,37.00,-85.00,QUARTER\n"
)


@pytest.fixture
def spc_day(monkeypatch):
    calls = []

    def fake_get(url, **kw):
        calls.append(url)

        class R:
            status_code = 200
            text = _SPC_CSV
        return R()

    monkeypatch.setattr(fb_lsr.requests, "get", fake_get)
    return calls


def test_the_convective_day_starts_at_12z_not_at_midnight():
    """06Z on the 20th belongs to the 19th's convective day, and getting
    that backwards silently asks for the wrong file."""
    assert fb_lsr.spc_day(datetime(2026, 5, 20, 6, tzinfo=timezone.utc)) \
        == date(2026, 5, 19)
    assert fb_lsr.spc_day(datetime(2026, 5, 20, 12, tzinfo=timezone.utc)) \
        == date(2026, 5, 20)


def test_a_report_before_12z_belongs_to_the_second_calendar_day(spc_day):
    reps = fb_lsr.fetch_spc(date(2026, 5, 19))
    late = [r for r in reps if r["place"] == "LATE PLACE"][0]
    assert late["when"] == datetime(2026, 5, 20, 0, 2, tzinfo=timezone.utc)
    early = [r for r in reps if r["place"] == "3 N FOO"][0]
    assert early["when"] == datetime(2026, 5, 19, 17, 30, tzinfo=timezone.utc)


def test_spc_hail_is_hundredths_of_an_inch_and_unk_is_not_a_number(spc_day):
    reps = fb_lsr.fetch_spc(date(2026, 5, 19))
    by_place = {r["place"]: r for r in reps}
    assert by_place["HAILTOWN"]["mag"] == pytest.approx(2.75)
    assert by_place["SMALLHAIL"]["mag"] == pytest.approx(1.00)
    # "UNK" in the Speed column is not a wind speed
    assert by_place["LATE PLACE"]["mag"] is None
    assert fb_lsr.significant(by_place["HAILTOWN"])
    assert fb_lsr.significant(by_place["ANYTOWN"])       # 76 mph


def test_a_window_ending_at_12z_does_not_drag_in_the_next_day(spc_day):
    """`end` is exclusive, and on this feed a 12Z boundary is the boundary
    BETWEEN two convective days. Asking spc_day() about it returns the one
    that has only just begun — a whole extra day of reports, every one of
    them outside the window. It is what made a 19 May chart report that its
    reports ran to the 21st."""
    start = datetime(2026, 5, 19, 12, tzinfo=timezone.utc)
    fb_lsr.reports("spc", start, start + timedelta(days=1))
    assert len(spc_day) == 1, f"fetched {len(spc_day)} days for a one-day window"


def test_every_source_honors_the_window_not_just_the_one_the_server_filters(
        spc_day):
    """SPC publishes whole convective days and the DAT is asked by calendar
    date, so both hand back reports either side of what was asked for."""
    start = datetime(2026, 5, 19, 12, tzinfo=timezone.utc)
    got = fb_lsr.reports("spc", start, start + timedelta(hours=6))
    assert got, "the 1730Z report should be inside a 12Z-18Z window"
    assert all(start <= r["when"] < start + timedelta(hours=6) for r in got)
    assert not [r for r in got if r["place"] == "LATE PLACE"]


def test_a_report_with_no_time_is_kept(monkeypatch):
    """A real report somebody could not time. Dropping it would be
    inventing a reason it did not happen."""
    untimed = _rep("wind", when=None)
    monkeypatch.setattr(fb_lsr, "fetch_lsr", lambda *a, **k: [untimed])
    got = fb_lsr.reports("lsr", datetime(2026, 1, 1, tzinfo=timezone.utc),
                         datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert len(got) == 1


# ===========================================================================
# 3 — the box, and the dateline
# ===========================================================================
def test_a_box_across_the_antimeridian_still_holds_its_points():
    """Alaska reports at -171 and Guam at +146 in the same feed, so any view
    that holds both has W > E. fb_gfsbox learned this on fetch boxes; this
    is the drawing side of it."""
    pacific = [140.0, -160.0, 10.0, 60.0]       # wraps
    assert fb_lsr.in_box(146.0, 13.5, pacific)      # Guam
    assert fb_lsr.in_box(-171.0, 60.0, pacific)     # the western Aleutians
    assert not fb_lsr.in_box(-90.0, 32.0, pacific)  # Mississippi


def test_a_plain_box_is_unaffected():
    conus = [-125.0, -66.5, 23.5, 50.0]
    assert fb_lsr.in_box(-90.0, 32.0, conus)
    assert not fb_lsr.in_box(146.0, 13.5, conus)
    assert not fb_lsr.in_box(-90.0, 60.0, conus)


def test_a_magnitude_floor_never_deletes_the_hazards_that_have_none(
        monkeypatch):
    """A floor of 1.0 in must not silently delete every tornado report."""
    reps = [_rep("torn"), _rep("hail", mag=0.75, unit="in"),
            _rep("hail", mag=2.0, unit="in")]
    monkeypatch.setattr(fb_lsr, "fetch_lsr", lambda *a, **k: reps)
    got = fb_lsr.reports("lsr", datetime(2026, 3, 11, tzinfo=timezone.utc),
                         datetime(2026, 3, 12, tzinfo=timezone.utc),
                         min_mag=1.0)
    kinds = sorted(r["kind"] for r in got)
    assert kinds == ["hail", "torn"], kinds


# ===========================================================================
# 3b — Canada
# ===========================================================================
def test_a_canadian_rating_is_spelled_the_way_an_american_one_is():
    """The NTP stores a rating as a NUMBER where the DAT stores a string.
    A Canadian EF2 and an American EF2 are the same rating and must not draw
    in different colors on one map."""
    assert fb_lsr._ef_word(2) == "EF2"
    assert fb_lsr._ef_word(0) == "EF0"
    assert fb_lsr._ef_word(None) == "EFU"
    assert fb_lsr._ef_word("") == "EFU"
    assert fb_lsr._ef_word(2) in fb_lsr.EF_COLORS


def test_unrated_surveys_land_in_one_bucket(monkeypatch):
    """The toolkit writes an unrated survey as "N/A", as an empty string and
    as nothing at all, and a legend built from the raw values grew an "N/A"
    row and an "EFU" row that meant the same thing. "TSTM/Wind" is NOT
    folded in — it is a real answer, not a missing one."""
    def fake(base, layer, date_field, start, end, **kw):
        return [{"properties": {"efscale": v, "windspeed": "70",
                                "stormdate": 1710590400000},
                 "geometry": {"coordinates": [-90.0, 35.0]}}
                for v in ("N/A", "", None, "EFU", "TSTM/Wind", "EF2")]

    monkeypatch.setattr(fb_lsr, "_arcgis_query", fake)
    got = fb_lsr.fetch_dat(date(2026, 3, 16), date(2026, 3, 18))
    seen = sorted({r["ef"] for r in got})
    assert seen == ["EF2", "EFU", "TSTM/Wind"], seen


def test_every_source_has_a_label_and_only_the_surveys_claim_to_be_surveys():
    """One table, so the launcher, the plates and the globe cannot describe
    the same fetch three different ways."""
    assert set(fb_lsr.SOURCE_LABEL) == set(fb_lsr.SOURCES)
    assert set(fb_lsr.SURVEY_SOURCES) <= set(fb_lsr.SOURCES)
    assert "lsr" not in fb_lsr.SURVEY_SOURCES
    for feed in fb_lsr.SURVEY_SOURCES:
        assert "urvey" in fb_lsr.SOURCE_LABEL[feed] or "Tornado" in \
            fb_lsr.SOURCE_LABEL[feed]


def test_the_tracks_door_dispatches_by_feed_and_never_raises(monkeypatch):
    """A chart asks for tracks over a window; it does not have to know that
    the United States publishes them through a service run by the NWS and
    Canada through one run by a university."""
    seen = []
    monkeypatch.setattr(fb_lsr, "fetch_dat_tracks",
                        lambda a, b, **k: seen.append("dat") or [])
    monkeypatch.setattr(fb_lsr, "fetch_ntp_tracks",
                        lambda a, b, **k: seen.append("ntp") or [])
    d0 = datetime(2026, 3, 1, tzinfo=timezone.utc)
    d1 = datetime(2026, 3, 2, tzinfo=timezone.utc)
    fb_lsr.tracks("dat", d0, d1)
    fb_lsr.tracks("ntp", d0, d1)
    fb_lsr.tracks("lsr", d0, d1)
    assert seen == ["dat", "ntp", "dat"]
    # a feed with no tracks answers with none rather than raising
    assert fb_lsr.tracks("nothing-like-this", d0, d1) == []


# ===========================================================================
# 4 — the plates
# ===========================================================================
@pytest.fixture(scope="module")
def dr():
    return pytest.importorskip("damage_reports")


def test_the_sector_boxes_come_from_the_engine_that_owns_them(dr):
    """ONE set of sector names: this tab's Southeast is the analysis tab's
    Southeast, and stays that way when one of them moves."""
    wm = pytest.importorskip("weather_maps")
    for key, (label, extent) in wm.SPC_SECTORS.items():
        assert key in dr.REGIONS, f"{key} missing from the reports regions"
        assert dr.REGIONS[key][0] == label
        assert list(dr.REGIONS[key][1]) == list(extent)


def test_the_canadian_boxes_hold_the_ground_the_surveys_cover(dr):
    """Most of Canada has never had a surveyed tornado in it, which is why
    the two boxes that hold the record sit beside the national one."""
    assert fb_lsr.in_box(-79.4, 43.7, dr.REGIONS["onqc"][1])       # Toronto
    assert fb_lsr.in_box(-97.1, 49.9, dr.REGIONS["prairies"][1])   # Winnipeg
    assert fb_lsr.in_box(-79.4, 43.7, dr.REGIONS["canada"][1])
    # and North America has to hold BOTH countries, because one squall line
    # is an NWS report on one side of Lake Erie and an NTP survey on the
    # other
    assert fb_lsr.in_box(-83.0, 42.0, dr.REGIONS["namer"][1])      # Detroit
    assert fb_lsr.in_box(-83.0, 42.3, dr.REGIONS["namer"][1])      # Windsor
    assert fb_lsr.in_box(-149.9, 61.2, dr.REGIONS["namer"][1])     # Anchorage


def test_the_offshore_boxes_hold_the_places_that_actually_file_reports(dr):
    """Guam and American Samoa both file LSRs and neither is inside any
    existing table's view — which is the reason these boxes exist."""
    for key, lon, lat in (("guam", 144.8, 13.5), ("samoa", -170.7, -14.3),
                          ("prcarib", -66.1, 18.4), ("alaska", -149.9, 61.2),
                          ("hawaii", -157.8, 21.3)):
        assert fb_lsr.in_box(lon, lat, dr.REGIONS[key][1]), key


def test_the_three_ways_of_asking_for_a_window_are_different_windows(dr):
    class A:
        day = "20260311"
        hours = None
        days = None
    start, end, words = dr.resolve_window(A)
    assert start == datetime(2026, 3, 11, 12, tzinfo=timezone.utc)
    assert end - start == timedelta(days=1)
    assert "12Z" in words

    A.day, A.hours = "", 6
    start, end, _ = dr.resolve_window(A)
    assert end - start == timedelta(hours=6)

    A.hours, A.days = None, 30
    start, end, _ = dr.resolve_window(A)
    assert end - start == timedelta(days=30)


def test_the_hazard_shorthands(dr):
    class A:
        hazards = "severe"
    assert dr._hazards(A) == list(fb_lsr.SEVERE)
    A.hazards = "all"
    assert set(dr._hazards(A)) == set(fb_lsr.HAZARDS)
    A.hazards = "torn,hail"
    assert dr._hazards(A) == ["torn", "hail"]
    A.hazards = "nonsense"
    with pytest.raises(SystemExit):
        dr._hazards(A)


def test_report_density_counts_inside_spcs_own_radius(dr):
    """25 statute miles — the radius SPC verifies outlooks against, and the
    one severe_verify.py scores the 14-day product on."""
    reps = [_rep("wind", lat=35.0, lon=-97.0)]
    lons, lats, count = dr.report_density(reps, [-99.0, -95.0, 33.0, 37.0],
                                          dx=0.05)
    j = int(np.argmin(np.abs(lats - 35.0)))
    i = int(np.argmin(np.abs(lons + 97.0)))
    assert count[j, i] == 1
    # a point just outside the radius is not counted; just inside, it is
    far = int(np.argmin(np.abs(lats - (35.0 + 45.0 / dr.KM_PER_DEG))))
    near = int(np.argmin(np.abs(lats - (35.0 + 30.0 / dr.KM_PER_DEG))))
    assert count[far, i] == 0
    assert count[near, i] == 1


def test_the_density_disc_is_round_and_not_an_ellipse(dr):
    """A degree of longitude is 79 km at 45N, so an uncorrected degree box
    reaches nearly twice as far east-west as north-south."""
    reps = [_rep("wind", lat=45.0, lon=-95.0)]
    lons, lats, count = dr.report_density(reps, [-98.0, -92.0, 43.0, 47.0],
                                          dx=0.02)
    j = int(np.argmin(np.abs(lats - 45.0)))
    i = int(np.argmin(np.abs(lons + 95.0)))
    # half-widths in KILOMETRES, north-south and east-west through the centre
    ns = count[:, i].sum() * 0.02 * dr.KM_PER_DEG / 2
    ew = (count[j, :].sum() * 0.02 * dr.KM_PER_DEG
          * np.cos(np.radians(45.0)) / 2)
    assert ns == pytest.approx(dr.RADIUS_KM, rel=0.05)
    assert ew == pytest.approx(dr.RADIUS_KM, rel=0.05), "the disc is an ellipse"


def test_two_reports_in_one_place_read_as_two(dr):
    reps = [_rep("wind", lat=35.0, lon=-97.0),
            _rep("hail", lat=35.0, lon=-97.0, mag=1.5, unit="in")]
    _lons, _lats, count = dr.report_density(reps, [-98.0, -96.0, 34.0, 36.0],
                                            dx=0.05)
    assert count.max() == 2


def test_every_product_is_reachable_from_the_cli(dr):
    assert set(dr.RENDERERS) == {"reports", "density", "tracks", "timeline"}


# ===========================================================================
# 5 — the globe payload
# ===========================================================================
def test_the_wire_drops_the_fields_a_report_does_not_carry():
    """A busy convective day is a couple of thousand of these and most carry
    no county, no office and no magnitude."""
    G = pytest.importorskip("fb_damage_globe")
    bare = G._wire(_rep("torn"))
    assert "m" not in bare and "c" not in bare and "w" not in bare
    assert bare["k"] == "torn" and "t" in bare
    full = G._wire(_rep("hail", mag=2.5, unit="in", county="Bar", wfo="JAN",
                        text="BASEBALL HAIL"))
    assert full["m"] == 2.5 and full["c"] == "Bar" and full["sig"] == 1
    assert full["d"] == "BASEBALL HAIL"


def test_the_hazard_table_rides_the_wire_rather_than_living_in_the_viewer():
    """fb_lsr owns which families exist and what each draws in; a copy in
    the JavaScript is a copy that goes out of step the first time one is
    added."""
    src = open(os.path.join(HERE, "gui_web", "meso_globe.html"),
               encoding="utf-8").read()
    for key in fb_lsr.HAZARDS:
        assert fb_lsr.HAZARDS[key]["color"] not in src, (
            f"{key}'s color is hardcoded in the viewer")


# ===========================================================================
# 6 — the launcher's mirror
# ===========================================================================
def test_the_gui_region_picker_matches_the_engines_table(dr):
    """Mirrored rather than imported so the launcher does not pull cartopy
    to fill a combo. This is the net under that."""
    gui = pytest.importorskip("frostbyte_gui")
    keys = [k for k, _label in gui.DAMAGE_REGIONS]
    assert sorted(keys) == sorted(dr.REGIONS), (
        "the picker and the engine disagree about which boxes exist")
    for key, label in gui.DAMAGE_REGIONS:
        assert dr.REGIONS[key][0] == label, key
    assert gui._damage_region_key("Southeast") == "se"
    assert gui._damage_region_key("nothing named this") == "conus"


# ===========================================================================
# 6b — what the globe gets asked for
#
# Built with __new__ and its fields set by hand, deliberately: every one of
# these is argument logic, and standing up a real panel to reach it would
# cost a QWebEngineView, a web process and a 20 MB page for four string
# comparisons. (GUI cost is real here — see the note in test_globe_in_tab.)
# ===========================================================================
@pytest.fixture
def panel():
    gui = pytest.importorskip("frostbyte_gui")
    p = gui.DamageGlobePanel.__new__(gui.DamageGlobePanel)
    p._hours, p._day, p._source = 24, "", "lsr"
    p._surveys, p._stale_window = True, False
    return p


def test_a_day_wins_over_a_rolling_window(panel):
    """They are two ways of asking and the builder takes both, so sending
    both would let its argument order decide which the reader meant."""
    panel.set_window(hours=48, day="20260311")
    args = panel.build_args("OUT")
    assert "--day" in args and "20260311" in args
    assert "--hours" not in args
    panel.set_window(day="")
    assert "--hours" in panel.build_args("OUT")


def test_set_window_only_reports_a_real_change(panel):
    """A picker that fires on every repaint must not start a subprocess each
    time."""
    assert panel.set_window(hours=48) is True
    assert panel.set_window(hours=48) is False
    assert panel.set_window() is False


def test_a_window_asked_for_off_screen_is_still_outstanding(panel):
    """The immediate rebuild is gated on the panel being visible, so a
    picker moved from another sub-tab would otherwise be silently dropped —
    the globe left showing a window nobody asked for, with nothing on screen
    saying so."""
    assert panel._stale_window is False
    panel.set_window(hours=168)
    assert panel._stale_window is True, "the ask went nowhere"
    # ...and it survives a second no-op change rather than being cleared
    panel.set_window(hours=168)
    assert panel._stale_window is True


def test_a_fixed_day_is_worth_keeping_much_longer_than_a_rolling_window(panel):
    """A fixed day never changes again; a rolling window is being added to
    while you look at it."""
    rolling = panel.fresh_s()
    panel.set_window(day="20260311")
    assert panel.fresh_s() > rolling * 4


def test_the_survey_feeds_never_reach_the_globes_report_half():
    """Picking a survey source on the rail says which surveys the PLATE
    should draw. The globe draws both at once and the surveys are its second
    stage either way, so it would have nothing to put in its first."""
    gui = pytest.importorskip("frostbyte_gui")
    for label, key in gui.WeatherLauncherApp._DAMAGE_SOURCE.items():
        assert key in fb_lsr.SOURCES, label
    surveys = [k for k in gui.WeatherLauncherApp._DAMAGE_SOURCE.values()
               if k in fb_lsr.SURVEY_SOURCES]
    assert surveys, "no survey source is offered at all"


# ===========================================================================
# 7 — the viewer, driven headless
# ===========================================================================
def _node():
    return shutil.which("node") or shutil.which("nodejs")


@pytest.fixture(scope="module")
def reports_page(tmp_path_factory):
    """A baked globe carrying one report of each of five families, one of
    them significant severe, and one rated tornado track."""
    G = pytest.importorskip("fb_damage_globe")
    fb_meso_web = pytest.importorskip("fb_meso_web")
    fb_web_assets = pytest.importorskip("fb_web_assets")

    reps = [_rep("torn", lat=32.1, lon=-88.4, typetext="TORNADO",
                 place="3 N Foo", county="Bar", state="MS", wfo="JAN",
                 source="Trained Spotter", text="TREES DOWN ON HWY 45"),
            _rep("hail", lat=33.0, lon=-90.0, mag=2.75, unit="in",
                 typetext="HAIL"),
            _rep("wind", lat=31.5, lon=-89.0, mag=80.0, unit="mph",
                 typetext="TSTM WND DMG"),
            _rep("flood", lat=30.5, lon=-91.0, typetext="FLASH FLOOD"),
            _rep("winter", lat=45.0, lon=-93.0, mag=6.0, unit="in",
                 typetext="SNOW")]
    counts = fb_lsr.tally(reps)
    meta = {
        "title": "Reports", "source": "test", "valid": "now",
        "bare_relief": True, "reports_page": True,
        "hazards": [dict(key=k, label=fb_lsr.HAZARDS[k]["label"],
                         color=fb_lsr.HAZARDS[k]["color"],
                         rank=fb_lsr.HAZARDS[k]["rank"], n=counts.get(k, 0))
                    for k in sorted(fb_lsr.HAZARDS,
                                    key=lambda k: fb_lsr.HAZARDS[k]["rank"])],
        "ef_colors": fb_lsr.EF_COLORS,
        "mag_units": {k: {"floor": v["floor"], "big": v["big"],
                          "unit": v["unit"]}
                      for k, v in fb_lsr.MAG_UNITS.items()},
        "counts": {"reports": counts["total"], "sig": counts["sig"],
                   "tracks": 1, "surveys": 0}}
    payload = fb_web_assets.clean({
        "meta": meta, "theme": fb_meso_web.theme(), "tiles": [],
        "reports": [G._wire(r) for r in reps],
        "tracks": [{"ef": "EF3", "pts": [[-88.5, 32.0], [-88.2, 32.15],
                                         [-87.9, 32.3]], "dea": 2}]})
    return G.write_payload(payload, str(tmp_path_factory.mktemp("rp")),
                           "reports")


def _drive(page, script, width=1280, height=800):
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      this.onload = null; this.onerror = null;
      Object.defineProperty(this, 'src', {set: function () {}});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: %d, height: %d});
    const cv = r.el('cv');
    const W = r.window;
    W.FB_AIM(-126, -66, 24, 50);
    function paint() { cv._ctx.ops.length = 0; W.FB_BENCH(1);
                       return cv._ctx.ops; }
    function dots(color) {
      return paint().filter(o => o.op === 'arc' && String(o.fill) === color);
    }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(page)), width, height, script)
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=300)
    assert res.returncode == 0, res.stderr[-3000:]
    return json.loads(res.stdout)


def test_the_severe_families_draw_and_the_quiet_ones_wait_to_be_asked(
        reports_page):
    """A convective day carries four hundred rain-gauge reports and three
    tornadoes. A page that opened with all of them would bury the three."""
    got = _drive(reports_page, """
      const out = {};
      for (const [k, c] of [['torn', '#FF2D2D'], ['wind', '#3FA7FF'],
                            ['hail', '#39D353'], ['flood', '#2ECC9B'],
                            ['winter', '#9BB8FF']])
        out[k] = dots(c).length;
      W.FB_LAYER('rp_flood', true);
      out.floodAfter = dots('#2ECC9B').length;
      console.log(JSON.stringify(out));
    """)
    assert got["torn"] and got["wind"] and got["hail"], "severe did not draw"
    assert got["flood"] == 0 and got["winter"] == 0, "the quiet families drew"
    assert got["floodAfter"] == 1, "the switch did not turn one on"


def test_significant_severe_is_ringed_rather_than_merely_larger(reports_page):
    """At world zoom a size ramp cannot separate a 2 in stone from a 1.25 in
    one, and the 2 in stone is the story."""
    got = _drive(reports_page, """
      const rings = () => paint().filter(
        o => o.op === 'stroke'
             && String(o.stroke).indexOf('rgba(255,255,255,.9') === 0).length;
      const on = rings();
      W.FB_LAYER('rpsig', false);
      const off = rings();
      console.log(JSON.stringify({on: on, off: off}));
    """)
    assert got["on"] == 2, "the 2.75 in hail and the 80 mph gust want rings"
    assert got["off"] == 0


def test_a_rated_track_draws_in_its_ef_color_over_a_casing(reports_page):
    """An EF0 green on a green field is a line nobody sees."""
    got = _drive(reports_page, """
      const ops = paint();
      console.log(JSON.stringify({
        ef3: ops.filter(o => o.op === 'stroke'
                             && String(o.stroke) === '#E74C3C').length,
        cased: ops.filter(o => o.op === 'stroke'
                               && String(o.stroke) === 'rgba(0,0,0,.75)').length
      }));
    """)
    assert got["ef3"] == 1
    assert got["cased"] >= 1, "no dark casing under the track"


def test_the_readout_carries_the_office_own_words(reports_page):
    """A storm report is a point with a PARAGRAPH attached, and the
    paragraph is the whole reason this is a globe rather than a PNG."""
    got = _drive(reports_page, """
      const ops = paint();
      const hit = ops.filter(o => o.op === 'arc' && String(o.fill) === '#FF2D2D')[0];
      cv.dispatch('mousemove', {clientX: hit.args[0], clientY: hit.args[1]});
      console.log(JSON.stringify({hud: String(r.el('hud').textContent || '')}));
    """)
    hud = got["hud"]
    assert "TORNADO" in hud
    assert "3 N Foo" in hud and "Bar Co" in hud and "MS" in hud
    assert "JAN" in hud and "Trained Spotter" in hud
    assert "TREES DOWN ON HWY 45" in hud, "the remark did not reach the readout"
    # one Z, not two: the payload's stamp already carries it
    assert "ZZ" not in hud


def test_a_right_click_on_a_report_opens_the_whole_report(reports_page):
    """Evan: right-clicking a report "just says explaining lat/lon". The
    click fell through to the Mesoanalysis's explain-this-point ask, which
    only the Mesoanalysis pane ever collects -- so the damage globe waited
    on it forever. A report page answers with the report itself."""
    got = _drive(reports_page, """
      const ops = paint();
      const hit = ops.filter(o => o.op === 'arc' && String(o.fill) === '#FF2D2D')[0];
      cv.dispatch('contextmenu', {clientX: hit.args[0], clientY: hit.args[1],
                                 preventDefault() {}});
      const card = W.FB_GENESIS_CARD();
      const hud = String(r.el('hud').textContent || '');
      const asked = W.FB_TAKE_DETAIL();
      const ringed = paint().filter(o => o.op === 'stroke'
          && String(o.stroke) === 'rgba(0,191,255,.95)').length;
      cv.dispatch('contextmenu', {clientX: 5, clientY: 5, preventDefault() {}});
      console.log(JSON.stringify({card: card, hud: hud, asked: asked,
          ringed: ringed, after: W.FB_GENESIS_CARD(),
          hudAfter: String(r.el('hud').textContent || '')}));
    """)
    assert got["card"], "no card opened"
    html = got["card"]["html"]
    for want in ("TORNADO", "3 N Foo", "Bar Co", "WFO JAN",
                 "Trained Spotter", "TREES DOWN ON HWY 45"):
        assert want in html, want
    assert "explaining" not in got["hud"]
    assert got["asked"] is None, "a report page queued a point ask"
    assert got["ringed"] == 1, "the carded report is not ringed on the map"
    # empty ground puts it away and says what to click instead
    assert got["after"] is None
    assert "explaining" not in got["hudAfter"]
    assert "click a report" in got["hudAfter"]


def test_a_left_click_on_a_report_opens_it_too(reports_page):
    """Evan: the dots "can be difficult to click on". A left click on one
    did nothing at all -- only a right click opened it -- which reads as a
    dot you missed."""
    got = _drive(reports_page, """
      const hit = dots('#FF2D2D')[0];
      cv.dispatch('click', {clientX: hit.args[0], clientY: hit.args[1]});
      const card = W.FB_GENESIS_CARD();
      cv.dispatch('click', {clientX: 5, clientY: 5});
      console.log(JSON.stringify({card: card, after: W.FB_GENESIS_CARD()}));
    """)
    assert got["card"] and "TORNADO" in got["card"]["html"]
    assert got["after"] is None, "a click on ground left the card up"


# The armed ring: the white one drawReports puts on the hovered report.
_ARMED = """
      const armed = () => paint().filter(o => o.op === 'stroke'
          && String(o.stroke) === 'rgba(255,255,255,.95)').length;
      const hit = dots('#FF2D2D')[0];
      const x = hit.args[0], y = hit.args[1];
      const at = dx => cv.dispatch('mousemove', {clientX: x + dx, clientY: y});
"""


def test_a_near_miss_arms_the_report_and_a_resting_hand_keeps_it(
        reports_page):
    """Evan: the dot "goes from highlighting ... to not highlighting without
    moving the cursor". A 5 px target round a 4 px dot has an edge a resting
    hand wobbles across; the reach is wider now, and once armed a report
    holds its ring until the pointer is well clear of it."""
    got = _drive(reports_page, _ARMED + """
      at(8);   const near = armed();
      at(15);  const held = armed();
      at(60);  const gone = armed();
      at(15);  const fresh = armed();
      console.log(JSON.stringify({near, held, gone, fresh}));
    """)
    assert got["near"] == 1, "8 px off the dot did not arm it"
    assert got["held"] == 1, "a small drift dropped the armed report"
    assert got["gone"] == 0, "moving well away left the ring up"
    # the give is for the report already armed; approaching from outside,
    # 15 px is still a miss
    assert got["fresh"] == 0


def test_a_rebuild_landing_under_a_resting_pointer_keeps_the_ring(
        reports_page):
    """A rolling window rebuilds every twelve minutes and the surveys fold
    in once more; each lands through FB_LOAD, and each used to take the
    ring off the dot the pointer was sitting on."""
    got = _drive(reports_page, _ARMED + """
      at(0);   const before = armed();
      W.FB_LOAD(JSON.parse(r.el('fb-data').textContent));
      const after = armed();
      console.log(JSON.stringify({before, after}));
    """)
    assert got["before"] == 1
    assert got["after"] == 1, "a payload swap dropped the armed report"


def test_the_rack_is_built_from_the_payloads_own_hazard_table(reports_page):
    """A family added in fb_lsr appears with its label and its count without
    a second edit in the viewer — and a family with no reports in the window
    is left out, because a switch for a hazard that did not happen is a
    switch that can only ever do nothing."""
    got = _drive(reports_page, """
      console.log(JSON.stringify({rack: String(r.el('lay').innerHTML || '')}));
    """)
    rack = got["rack"]
    for key in ("rp_torn", "rp_wind", "rp_hail", "rp_flood", "rp_winter"):
        assert f'data-k="{key}"' in rack, key
    assert 'data-k="rp_rain"' not in rack, "a family with no reports got a row"
    assert "Rated tornado tracks" in rack
    assert 'data-k="rpsig"' in rack and 'data-k="rpmag"' in rack


def test_a_page_with_no_field_gives_its_borders_the_ink(reports_page):
    """These weights were tuned against a painted analysis. On bare terrain
    a 1.2 px cyan line at 0.38 alpha is a line that is technically drawn and
    practically not there — which is what Evan was looking at when he asked
    for state boundaries that were already on the map."""
    got = _drive(reports_page, """
      const ops = paint();
      const dashdot = ops.filter(o => o.op === 'setLineDash'
        && JSON.stringify(o.args[0]) === '[6,3,1.5,3]');
      const after = ops.indexOf(dashdot[0]);
      const stroke = ops.slice(after).filter(o => o.op === 'stroke')[0];
      console.log(JSON.stringify({dashdot: dashdot.length,
                                  lw: stroke ? stroke.lw : null,
                                  ink: stroke ? String(stroke.stroke) : null}));
    """)
    assert got["dashdot"] == 1, "states and provinces were not drawn"
    # Over a field the weights are 1.2 (close) and 0.9 (wide); bare ground
    # multiplies both by 1.5, so anything above 1.2 is the bare branch and
    # nothing in the field branch can reach it. Asserted as the boundary
    # rather than as one number because which of the two applies depends on
    # the span, and the span depends on the window the harness opens.
    assert got["lw"] and got["lw"] > 1.2, (
        "the state line is still at its over-a-field weight")
    # ...and the ALPHA is the half that actually made them invisible.
    alpha = float(str(got["ink"]).rstrip(")").split(",")[-1])
    assert alpha >= 0.65, f"state lines still drawing at alpha {alpha}"

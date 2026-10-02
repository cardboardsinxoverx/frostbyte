"""The HAND surface analysis: fronts, tropical waves, the ITCZ, over the globe.

THE RULES THESE PIN.

1. The fronts are the ANALYSIS, not the Day 1 forecast chart. weather_maps'
   ArcGIS feed is a forecast product whose own extent stops at 10N; this layer
   reads the coded surface bulletin, which is the unified analysis WPC, OPC,
   NHC/TAFB and HFO drew together, and it reaches the tropics.

2. Nothing is invented. A tropical wave is drawn where TAFB said its axis was
   and over the band TAFB said it spanned -- and where the desk stated only one
   end, that end is marked open and drawn faded rather than squared off at a
   latitude nobody wrote.

3. The prose is read one sentence at a time. Every TWD paragraph carries the
   axis and then the convection around it, in the same words; reading one
   sentence too far turns a basin-long wave into a five-degree stub sitting
   inside its own thunderstorms.

4. Colours come off the wire, and the wire's colours are the CHARTS'. The globe
   and the drawn surface chart must not disagree about what blue means, so the
   palette is pinned against weather_maps here rather than hand-copied and
   left to drift.

Three layers of test, the split test_globe_overlays.py uses: BUILDER (Python,
no network), VIEWER (the emitted page under node), PANEL (the Qt switch,
offscreen).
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

import fb_sfc_analysis as SA

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


@pytest.fixture(autouse=True)
def _keep_the_apps_cache_out_of_this(monkeypatch, tmp_path):
    """No test writes the app's own cache. A built analysis is kept on disk
    for twenty minutes, so a half-fixture parked there by a test run would
    be the next globe's surface analysis -- fronts from September the 9th
    over whatever the reader opens tomorrow."""
    monkeypatch.setattr(SA, "CACHE_FILE", str(tmp_path / "sfc_cache.json"))


# ---------------------------------------------------------------------------
# Fixtures: real products, trimmed. Verbatim bytes, because the whole subject
# here is whether these exact shapes read -- a paraphrased bulletin would
# test the paraphrase.
# ---------------------------------------------------------------------------
CODSUS_02 = """000
ASUS02 KWBC 090600
CODSUS

CODED SURFACE FRONTAL POSITIONS
NWS WEATHER PREDICTION CENTER COLLEGE PARK MD
323 AM EDT WED SEP 09 2026

VALID 090906Z
HIGHS 1022 3851065 1018 4120910 1029 4411103 1028 4621139 1020 3571122 1019
7080969 1026 4381189
LOWS 1016 3921095 1016 4201045 1014 3751016 1012 3930964 1008 3421144 1013
4610967 1000 6751331
COLD 5080886 4710906 4470932 4280960
OCFNT 5580889 5310879 5070886
STNRY 5390824 5400825 5570855 5660883 5620902 5520917
COLD 5520917 5300932 5110950 4980975
WARM 4480786 4680798 5130807 5270814 5380826
TROF 4010934 3980916 4080895 4250888
STNRY 3920674 3920674 3970697 4030708 4140719
"""

# An OFF-HOUR issuance, the 09Z shape: North America re-analyzed, the rest
# of the hemisphere not looked at. Two features, both well inside the 06Z
# bulletin above, so its padded reach (CODSUS_SEAM_DEG) runs 110W-95W and
# 35N-50N and everything the 06Z drew outside that box is ground this one
# never covered.
CODSUS_REDUCED = """000
ASUS02 KWBC 090900
CODSUS

CODED SURFACE FRONTAL POSITIONS
NWS WEATHER PREDICTION CENTER COLLEGE PARK MD
603 AM EDT WED SEP 09 2026

VALID 090909Z
HIGHS 1022 4001050
COLD 4501000 4401020 4301040
"""

# The same analysis in the whole-degree coding. Same hour, same features --
# which is exactly why it is a FALLBACK and never a supplement.
CODSUS_01 = """000
ASUS01 KWBC 090724
CODSUS

CODED SURFACE FRONTAL POSITIONS
NWS WEATHER PREDICTION CENTER COLLEGE PARK MD
323 AM EDT WED SEP 09 2026

VALID 090906Z
HIGHS 1022 38106 1018 4191 1029 44110
COLD 5189 4791 4593 4396
"""

TWD_ATL = """000
AXNT20 KNHC 090830
TWDAT

Tropical Weather Discussion
NWS National Hurricane Center Miami FL
1215 UTC Wed Sep 9 2026

Tropical Weather Discussion for North America, Central America
Gulf of America, Caribbean Sea, northern sections of South
America, and Atlantic Ocean to the African coast from the
Equator to 31N. The following information is based on satellite
imagery, weather observations, radar and meteorological analysis.

Based on 0600 UTC surface analysis and satellite imagery through
0830 UTC.

...TROPICAL WAVES...

A tropical wave has its axis near 20W north of 03N, moving
westward at 10 to 15 kt. Scattered moderate and isolated strong
convection is noted from 10N to 17N and E of 23W.

A tropical wave has its axis near 53W from 02N to 18N, moving
westward at about 15 to 20 kt. Scattered showers are noted along
the wave axis.

A central Atlantic tropical wave has its axis near 64W from 19N
southward, moving westward at 10 to 15 kt. Scattered moderate
convection is noted from 10N to 16N between 60W and 64W.

...MONSOON TROUGH/ITCZ...

The monsoon trough enters the Atlantic near 20N17W, and continues
southwestward to 10N32W. The ITCZ continues from 10N32W to
09N51W. Aside from convection noted in the tropical waves section
above, scattered moderate and isolated strong convection is noted
from 05N to 10N between 33W and 40W.

...GULF OF AMERICA...

A stationary front extends across the eastern waters.
"""

TWD_EPAC = """000
AXPZ20 KNHC 090948
TWDEP

Tropical Weather Discussion
NWS National Hurricane Center Miami FL
1005 UTC Wed Sep 9 2026

Tropical Weather Discussion for the eastern Pacific Ocean from
03.4S to 30N, east of 120W including the Gulf of California, and
from the Equator to 30N, between 120W and 140W.

Based on 0600 UTC surface analysis and satellite imagery through
0930 UTC.

...TROPICAL WAVES...

A tropical wave is along 84W north of 03N through Costa Rica,
Nicaragua and E Honduras. The wave is moving westward at 10 to
15 kt. Scattered moderate to strong convecton is from 02N to 08N
E of 90W.

...INTERTROPICAL CONVERGENCE ZONE/MONSOON TROUGH...

The monsoon trough axis extends from 09N85W to 07N100W to Invest
EP96 1007 mb low pressure near 16N112W to 13N127W and beyond
09N140W. Scattered moderate isolated strong convection is active
from 12N to 18N between 122W and 131W, and from 01N to 09N W of
125W.
"""

# WFO Guam writes the west Pacific monsoon trough by ISLAND on some days.
# The parser has to come back empty on those rather than turning the one
# stray coordinate into a line.
TWD_GUAM = """000
AXPQ20 PGUM 090110
TWDPQ

Tropical Weather Discussion for the Western North Pacific between
the Equator and 25N from 130E to 180.

...OTHER WEATHER SYSTEMS...

MONSOON TROUGH...
The monsoon trough enters our Area of Responsibility (AOR) near
13N130E, extending both northeast and out of our region, as well
as southeast through Yap. From there, the trough turns west-
northwest through Chuuk, Pohnpei, and Kosrae, and then west
through Majuro and past the Dateline.
"""

# ...and on most days by position: the 27 Sep 2026 00Z issuance, verbatim
# through the trough section and the header that ends it. The col branch
# doubles back to 13N130E, and the circulation "just south of the trough
# near 11.9N 157.2E" is not a point on the axis.
TWD_GUAM_POS = """000
AXPQ20 PGUM 270006
TWDPQ

Tropical Weather Discussion
National Weather Service Tiyan GU
1006 AM ChST Sun Sep 27 2026

Tropical Weather Discussion for the Western North Pacific between
the Equator and 25N from 130E to 180. The following information is
based on recent satellite imagery/data, weather observations, radar,
and meteorological analysis.

...SPECIAL FEATURES...

None.

...OTHER WEATHER SYSTEMS...

MONSOON TROUGH...
The monsoon trough enters Guam's AOR at 20N130E and extends
southeast through a col at 18N132E. It then continues to 13N130E,
turning east and passes through Guam to 14N160E, turning east-
southeast to 12N170E, to exit the AOR at 9N180. This position is
about 1 degree further south than yesterday, but, the trough looks
to perhaps be in the stalling process. A low-level circulation
looks to be trying to form just south of the trough near 11.9N
157.2E.

SURFACE TROUGHS...
A surface trough stretches from near 11N166E to near 19N167E.

$$
"""




def _as_products(fn):
    """A (text, issued)-returning fake, adapted to the `products` seam every
    fetch now goes through: latest_product is products(back=1)[0], and the
    coded-bulletin road reads several issuances -- a fake that answers one
    is a fake that answers the newest, with nothing older behind it."""
    def fake(wmo, timeout=20, back=1):
        text, issued = fn(wmo, timeout=timeout)
        return [(text, issued)] if text else []
    return fake


def _issued(text):
    """The issuance datetime the API would have handed us with `text` --
    day and time off the WMO header, which is where they agree."""
    from datetime import datetime, timezone
    hdr = text.split("\n")[1].split()[-1]
    return datetime(2026, 9, int(hdr[:2]), int(hdr[2:4]), int(hdr[4:6]),
                    tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# The coded surface bulletin
# ---------------------------------------------------------------------------
def test_the_two_codings_decode_to_the_same_analysis():
    """ASUS02 codes tenths of a degree and ASUS01 the same features rounded
    to whole ones. Both have to read, and they have to AGREE -- which is why
    one is a fallback for the other and never an addition to it."""
    hi = SA.parse_codsus(CODSUS_02)
    lo = SA.parse_codsus(CODSUS_01)
    assert hi["centers"][0] == {"kind": "H", "lon": -106.5, "lat": 38.5,
                                "mb": 1022}
    assert lo["centers"][0] == {"kind": "H", "lon": -106.0, "lat": 38.0,
                                "mb": 1022}
    cold_hi = [f for f in hi["fronts"] if f["kind"] == "cold"][0]
    cold_lo = [f for f in lo["fronts"] if f["kind"] == "cold"][0]
    assert cold_hi["pts"][0] == [-88.6, 50.8]
    assert cold_lo["pts"][0] == [-89.0, 51.0]


def test_every_front_family_the_bulletin_codes_arrives():
    got = SA.parse_codsus(CODSUS_02)
    kinds = sorted({f["kind"] for f in got["fronts"]})
    assert kinds == ["cold", "ocfnt", "stnry", "trof", "warm"]
    assert all(len(f["pts"]) >= 2 for f in got["fronts"])
    assert len(got["fronts"]) == 7


def test_a_wrapped_pressure_pair_is_not_two_phantom_centres():
    """ASUS02 runs its HIGHS list past the line width and picks it up in
    column 1: '... 1023 3841067 1017' / '4130915 1018 ...'. Read a line at a
    time and that trailing 1017 has no point to pair with, so it decodes as
    a centre of its own at 10N 17W -- four phantom systems in the middle of
    the Atlantic, which is what the first cut drew."""
    got = SA.parse_codsus(CODSUS_02)
    assert len(got["centers"]) == 14, [c for c in got["centers"]]
    assert all("mb" in c for c in got["centers"]), \
        "a centre with no pressure is half a pair read as a whole one"
    assert not [c for c in got["centers"]
                if abs(c["lat"] - 10.0) < 0.01 and c["lon"] > -30.0]


def test_the_shared_vertex_where_two_fronts_meet_is_not_a_zero_length_step():
    """A stationary front handing off to a cold front writes the shared point
    twice. A zero-length segment is a wasted pip on every symbol the browser
    walks."""
    got = SA.parse_codsus(CODSUS_02)
    st = [f for f in got["fronts"] if f["kind"] == "stnry"][-1]
    assert st["pts"][0] == [-67.4, 39.2]
    assert len(st["pts"]) == 4, "the repeated vertex survived"
    assert st["pts"][1] == [-69.7, 39.7], "the wrong vertex was dropped"


def test_the_valid_hour_is_the_bulletins_and_the_date_is_the_issuances():
    """'VALID 090906Z' -- the first four digits are not unambiguous from one
    issuance (on 9 September every reading is 0909, whichever pair is the
    day). The analysis HOUR is, and the date the API already told us."""
    got = SA.parse_codsus(CODSUS_02, _issued(CODSUS_02))
    assert got["valid"].hour == 6 and got["valid"].day == 9
    assert SA._stamp(got["valid"]) == "06Z 9 Sep"


def test_an_analysis_hour_ahead_of_its_own_bulletin_steps_back_a_day():
    """A 23Z analysis carried by an 0100Z bulletin is yesterday's 23Z. The
    alternative is a surface chart stamped twenty-two hours in the future."""
    from datetime import datetime, timezone
    issued = datetime(2026, 9, 9, 1, 0, tzinfo=timezone.utc)
    at = SA._codsus_valid("VALID 090923Z\n", issued)
    assert (at.day, at.hour) == (8, 23)


def test_a_bulletin_that_will_not_read_keeps_the_issuance_rather_than_guess():
    from datetime import datetime, timezone
    issued = datetime(2026, 9, 9, 1, 0, tzinfo=timezone.utc)
    assert SA._codsus_valid("no valid line here", issued) == issued


# ---------------------------------------------------------------------------
# The bulletin's domain alternates; the newest issuance is filled beyond
# its reach from the last one that looked further
# ---------------------------------------------------------------------------
def _fill_fixture():
    newest = SA.parse_codsus(CODSUS_REDUCED, _issued(CODSUS_REDUCED))
    older = SA.parse_codsus(CODSUS_02, _issued(CODSUS_02))
    return newest, older


def test_a_reduced_issuance_is_filled_from_the_last_one_that_reached_further():
    """The 09Z bulletin re-analyzes North America; the eastern Atlantic and
    the Arctic still have the 06Z analysis because nobody re-drew them. So
    the map keeps the 09Z features where 09Z looked and takes 06Z's beyond,
    and every filled feature says which hour it is."""
    newest, older = _fill_fixture()
    merged, filled_from = SA.fill_beyond(newest, [older])
    assert filled_from == older["valid"]
    kinds = [f["kind"] for f in merged["fronts"]]
    # the newest's own front first, unstamped -- it IS the analysis hour
    assert kinds[0] == "cold" and "at" not in merged["fronts"][0]
    filled = [f for f in merged["fronts"] if f.get("at")]
    assert filled, "nothing came in from beyond the newest's reach"
    assert {f["at"] for f in filled} == {"06Z 9 Sep"}
    # the 06Z stationary front at 39N 67-72W is far east of the reach: whole
    east = [f for f in filled if f["kind"] == "stnry"
            and all(p[0] > -75.0 for p in f["pts"])]
    assert east and len(east[0]["pts"]) == 4


def test_a_feature_inside_the_newest_reach_is_not_brought_back():
    """The 06Z high at 38.5N 106.5W sits inside the 09Z reach. The 09Z desk
    analyzed that ground and drew its own high; resurrecting the older one
    beside it would be two highs for one ridge."""
    newest, older = _fill_fixture()
    merged, _ = SA.fill_beyond(newest, [older])
    highs = [c for c in merged["centers"] if c["kind"] == "H"]
    # the newest's own high, unstamped, and never the 06Z one at 106.5W
    own = [c for c in highs if "at" not in c]
    assert len(own) == 1 and own[0]["lon"] == -105.0
    assert not any(abs(c["lon"] + 106.5) < 0.01 for c in highs), \
        "the older high inside the reach was resurrected"
    # ...while the 06Z highs and lows outside the reach do come in, stamped
    assert all(c.get("at") == "06Z 9 Sep" for c in highs if c is not own[0])
    assert any(c.get("at") and c["lat"] > 60.0
               for c in merged["centers"] if c["kind"] == "L")


def test_a_front_across_the_seam_is_clipped_at_it():
    """Kept whole, the inner part runs through re-analyzed ground; dropped
    whole, the outer part vanishes for three hours. Clipped, both facts are
    told: the 06Z cold front from 55.2N to 49.8N crosses the 50N edge of the
    reach, and only its three outer vertices ride."""
    newest, older = _fill_fixture()
    merged, _ = SA.fill_beyond(newest, [older])
    clipped = [f for f in merged["fronts"] if f.get("at") and f["kind"] == "cold"
               and abs(f["pts"][0][1] - 55.2) < 0.01]
    assert clipped, "the seam-crossing front was dropped whole"
    assert [p[1] for p in clipped[0]["pts"]] == [55.2, 53.0, 51.1]


def test_a_hemispheric_issuance_fills_nothing():
    """At a main synoptic hour the newest bulletin reaches everywhere, and
    an older reduced one has nothing to add -- so nothing is added, and the
    key line has no second hour to show."""
    older, newest = _fill_fixture()          # the 06Z one is the newest here
    merged, filled_from = SA.fill_beyond(newest, [older])
    assert filled_from is None
    assert not any(f.get("at") for f in merged["fronts"])
    assert len(merged["fronts"]) == len(newest["fronts"])


def test_the_fill_stops_at_the_first_issuance_that_adds_anything():
    """The hemispheric issuances cover the world, so one fill is the whole
    fill. Reading on would stack a third hour against the second."""
    newest, older = _fill_fixture()
    third = SA.parse_codsus(CODSUS_02.replace("VALID 090906Z", "VALID 090900Z"),
                            _issued(CODSUS_02))
    merged, filled_from = SA.fill_beyond(newest, [older, third])
    assert filled_from == older["valid"]
    assert {f["at"] for f in merged["fronts"] if f.get("at")} == {"06Z 9 Sep"}


def test_the_build_reads_several_issuances_and_stamps_both_hours(monkeypatch):
    def fake(wmo, timeout=20, back=1):
        if wmo != "ASUS02":
            return []
        return [(CODSUS_REDUCED, _issued(CODSUS_REDUCED)),
                (CODSUS_02, _issued(CODSUS_02))][:back]

    monkeypatch.setattr(SA, "products", fake)
    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: None)
    got = SA.analysis(want_storms=False, want_model=False, fresh_s=0)
    assert got["valid"] == "09Z 9 Sep"
    assert got["valid_fill"] == "06Z 9 Sep"
    assert "06Z 9 Sep beyond" in got["source"]
    assert any(f.get("at") == "06Z 9 Sep" for f in got["fronts"])


# ---------------------------------------------------------------------------
# TAFB: the waves and the belt
# ---------------------------------------------------------------------------
def test_a_wave_band_is_read_from_the_axis_sentence_and_not_the_convection():
    """"...axis near 20W north of 03N, moving westward. Scattered convection
    is noted from 10N to 17N" is a wave from 3N to the top of the domain with
    weather in its middle -- not a wave from 10N to 17N."""
    waves = SA.parse_waves(TWD_ATL, "atlantic")
    by_lon = {w["lon"]: w for w in waves}
    assert sorted(by_lon) == [-64.0, -53.0, -20.0]
    assert (by_lon[-20.0]["lat0"], by_lon[-20.0]["lat1"]) == (3.0, 31.0)


def test_a_wave_written_with_both_ends_is_drawn_between_them_and_closed():
    w = {x["lon"]: x for x in SA.parse_waves(TWD_ATL, "atlantic")}[-53.0]
    assert (w["lat0"], w["lat1"]) == (2.0, 18.0)
    assert "open" not in w, "TAFB stated both ends; nothing here is open"


def test_an_unstated_end_runs_to_the_analyzed_domain_and_says_it_is_open():
    """'north of 03N' has no top, and TAFB's top is the edge of the area
    TAFB analyzes -- read out of the discussion's own opening sentence, not
    assumed. The end is flagged so the viewer can fade it instead of drawing
    a terminus nobody wrote."""
    atl = {w["lon"]: w for w in SA.parse_waves(TWD_ATL, "atlantic")}
    assert atl[-20.0]["open"] == "n" and atl[-20.0]["lat1"] == 31.0
    assert atl[-64.0]["open"] == "s" and atl[-64.0]["lat0"] == 0.0
    # ...and both say they ran to the edge, which is what the viewer fades
    assert atl[-20.0]["edge"] == "n" and atl[-64.0]["edge"] == "s"
    assert "edge" not in {w["lon"]: w for w in
                          SA.parse_waves(TWD_ATL, "atlantic")}[-53.0]
    # ...and the East Pacific desk's own domain is 03.4S to 30N, not 31N
    bare = TWD_EPAC.replace(" through Costa Rica,\nNicaragua and E Honduras", "")
    assert bare != TWD_EPAC
    epac = {w["lon"]: w for w in SA.parse_waves(bare, "epac")}
    assert epac[-84.0]["open"] == "n" and epac[-84.0]["lat1"] == 30.0


def _twd_wave(sentence, wmo="AXPZ20"):
    """One TAFB discussion carrying one wave paragraph, the shape of the
    fixtures above, so a wording can be pinned without a whole product."""
    head = TWD_EPAC if wmo == "AXPZ20" else TWD_ATL
    pre = head.split("...TROPICAL WAVES...")[0]
    return pre + "...TROPICAL WAVES...\n\n" + sentence + "\n"


def test_an_open_end_the_desk_hands_to_a_place_stops_at_the_place():
    """"north of 03N through Costa Rica, Nicaragua and E Honduras" is a wave
    that ends in Honduras, not one that crosses Cuba and the Gulf to 30N.
    The end stays OPEN -- the place is written, its latitude is not -- but
    it no longer runs to the edge, so the viewer fades only its last
    stretch rather than the whole of it."""
    epac = {w["lon"]: w for w in SA.parse_waves(TWD_EPAC, "epac")}
    w = epac[-84.0]
    assert (w["lat0"], w["lat1"]) == (3.0, SA.WAVE_PLACES["e honduras"])
    assert w["open"] == "n" and "edge" not in w

    # the live 17 Sep AXPZ20 wording the audit caught drawn solid to 28N
    got = SA.parse_waves(_twd_wave(
        "A tropical wave has its axis near 99W/100W, from 06N northward to\n"
        "southern Mexico, moving westward at 10 to 15 kt."), "epac")
    assert [(g["lat0"], g["lat1"], g["open"]) for g in got] == \
        [(6.0, SA.WAVE_PLACES["southern mexico"], "n")]

    # ...and the Caribbean's south-open shape, going the other way
    got = SA.parse_waves(_twd_wave(
        "A tropical wave is along 75W, south of 21N and extends southward\n"
        "into central Colombia, moving westward at 15-20 kt.", "AXNT20"),
        "atlantic")
    assert [(g["lat0"], g["lat1"], g["open"]) for g in got] == \
        [(SA.WAVE_PLACES["central colombia"], 21.0, "s")]


def test_where_a_wave_is_heading_is_not_how_far_its_axis_reaches():
    """"moving westward toward Central America" is the motion clause. The
    axis still runs to the domain edge, and says so."""
    got = SA.parse_waves(_twd_wave(
        "A tropical wave is along 80W, south of 20N, moving westward at\n"
        "15 kt toward Central America.", "AXNT20"), "atlantic")
    assert [(g["lat0"], g["lat1"], g.get("edge")) for g in got] == \
        [(0.0, 20.0, "s")]


def test_a_wave_the_desk_says_is_analyzed_along_a_meridian_is_read():
    """The 27 Sep 2026 17Z AXNT20's one wave, verbatim. The participle
    between "is" and "along" hid it, and the globe struck out the Tropical
    waves row on a day TAFB had analyzed one."""
    got = SA.parse_waves(_twd_wave(
        "A tropical wave is analyzed along 69W, south of 16N, moving west\n"
        "at 10 to 15 kt. No significant convection is depicted over water\n"
        "at this time near this wave.", "AXNT20"), "atlantic")
    assert [(g["lon"], g["lat0"], g["lat1"], g["open"]) for g in got] == \
        [(-69.0, 0.0, 16.0, "s")]


def test_the_abbreviated_S_of_is_read_as_south_of():
    """TAFB writes "S of 20N" on a busy day. Read as nothing, the wave was
    drawn across the whole domain with both ends open."""
    got = SA.parse_waves(_twd_wave(
        "A tropical wave is along 54W, S of 20N, moving west at 10 to 15\n"
        "kt.", "AXNT20"), "atlantic")
    assert [(g["lat0"], g["lat1"], g["open"]) for g in got] == \
        [(0.0, 20.0, "s")]


def test_a_wave_both_discussions_list_is_drawn_once(monkeypatch):
    """A wave crossing Central America is in AXNT20 over the Caribbean side
    and in AXPZ20 over the Pacific side. Concatenated, it was two axes on
    one meridian; it is one wave over both bands, and an end one desk
    stated stays stated."""
    atl = _twd_wave("A tropical wave is along 84W from 18N southward into\n"
                    "Panama, moving westward at 10 to 15 kt.", "AXNT20")

    def fake(wmo, timeout=20):
        return {"AXNT20": (atl, _issued(TWD_ATL)),
                "AXPZ20": (TWD_EPAC, _issued(TWD_EPAC))}[wmo]

    monkeypatch.setattr(SA, "latest_product", fake)
    waves, _belts, _at, got = SA.tafb()
    assert got == ["AXNT20", "AXPZ20"]
    at84 = [w for w in waves if abs(w["lon"] + 84.0) <= 2.0]
    assert len(at84) == 1, at84
    w = at84[0]
    assert (w["lat0"], w["lat1"]) == (3.0, 18.0)
    assert "open" not in w and "edge" not in w, w
    # waves a basin apart are not twins
    assert SA._merge_twin_waves([
        {"lon": -84.0, "lat0": 3.0, "lat1": 15.0, "basin": "epac", "text": ""},
        {"lon": -80.0, "lat0": 8.0, "lat1": 18.0, "basin": "atlantic",
         "text": ""}]) != []
    assert len(SA._merge_twin_waves([
        {"lon": -84.0, "lat0": 3.0, "lat1": 15.0, "basin": "epac", "text": ""},
        {"lon": -80.0, "lat0": 8.0, "lat1": 18.0, "basin": "atlantic",
         "text": ""}])) == 2


def test_the_belt_splits_where_the_desk_splits_it():
    """The Atlantic monsoon trough hands off to the ITCZ at a shared vertex,
    and the chart draws two labelled lines. So does this."""
    belts = SA.parse_itcz(TWD_ATL, "atlantic")
    kinds = [b["kind"] for b in belts]
    assert kinds == ["monsoon", "itcz"]
    assert all(b["src"] == "tafb" for b in belts), \
        "a desk's line has to be tellable from a detected one"
    assert belts[0]["pts"] == [[-17.0, 20.0], [-32.0, 10.0]]
    assert belts[1]["pts"] == [[-32.0, 10.0], [-51.0, 9.0]]


def test_the_belt_runs_through_the_low_the_desk_ran_it_through():
    """"...to 07N100W to Invest EP96 1007 mb low pressure near 16N112W to
    13N127W..." is one chain. The low is a vertex of the trough because TAFB
    wrote it as one."""
    belts = SA.parse_itcz(TWD_EPAC, "epac")
    assert len(belts) == 1 and belts[0]["kind"] == "monsoon"
    assert belts[0]["pts"] == [[-85.0, 9.0], [-100.0, 7.0], [-112.0, 16.0],
                               [-127.0, 13.0], [-140.0, 9.0]]


def test_convection_prose_contributes_no_positions():
    """"from 05N to 10N between 33W and 40W" is four bare coordinates and not
    one position. Requiring both halves of a fix is what keeps the weather
    around the belt out of the belt."""
    belts = SA.parse_itcz(TWD_ATL, "atlantic")
    for b in belts:
        for p in b["pts"]:
            assert not (p[0] in (-33.0, -40.0) and p[1] in (5.0, 10.0))


def _twd_belt(body, wmo="AXPZ20"):
    """One TAFB discussion whose belt section is `body`."""
    head = TWD_EPAC if wmo == "AXPZ20" else TWD_ATL
    pre = head.split("...TROPICAL WAVES...")[0]
    return (pre + "...INTERTROPICAL CONVERGENCE ZONE/MONSOON TROUGH...\n\n"
            + body + "\n")


def test_a_convection_sentence_that_names_the_itcz_is_not_a_second_belt():
    """"...within 90 nm of a line from 08N40W to 06N50W along the ITCZ" is
    two full positions in a sentence that names the ITCZ -- and it is the
    weather, not the axis. Only the clause before the weather words is a
    position report; a sentence that states the axis and THEN its weather
    keeps the axis."""
    belts = SA.parse_itcz(_twd_belt(
        "The ITCZ extends from 09N30W to 08N38W. Scattered moderate\n"
        "convection is within 90 nm of a line from 08N40W to 06N50W along\n"
        "the ITCZ. The ITCZ continues from 08N38W to 07N55W, with isolated\n"
        "showers within 60 nm of 05N52W and 06N54W.", "AXNT20"), "atlantic")
    assert [b["pts"] for b in belts] == [
        [[-30.0, 9.0], [-38.0, 8.0]],
        [[-38.0, 8.0], [-55.0, 7.0]]], belts


def test_a_trough_the_desk_breaks_is_drawn_broken():
    """"...to 16N118W, and from 12N125W to 15N140W" is two lines with a gap
    the desk left, and "then continues SW of T.S. Norbert from 12N120W"
    goes round a storm. Chained through, the parser drew a trough across
    both gaps -- and the storm title's periods cut the sentence, so the
    half past Norbert named no trough and was dropped. "It resumes from"
    carries on the trough the sentence before named."""
    runs = lambda t: [b["pts"] for b in SA.parse_itcz(_twd_belt(t), "epac")]
    assert runs("The monsoon trough extends from 08N78W to 09N85W to "
                "10N110W to 16N118W, and from 12N125W to 15N140W.") == [
        [[-78.0, 8.0], [-85.0, 9.0], [-110.0, 10.0], [-118.0, 16.0]],
        [[-125.0, 12.0], [-140.0, 15.0]]]
    assert runs("The monsoon trough extends from 09N84W to 07N100W to\n"
                "10N111W, then continues SW of T.S. Norbert from 12N120W to\n"
                "10N140W.") == [
        [[-84.0, 9.0], [-100.0, 7.0], [-111.0, 10.0]],
        [[-120.0, 12.0], [-140.0, 10.0]]]
    got = SA.parse_itcz(_twd_belt(
        "The monsoon trough extends from 10N85W to 09N116W. It resumes\n"
        "from 13N128W to 13N139W. Scattered moderate convection is noted\n"
        "from 05N to 10N between 90W and 100W."), "epac")
    assert [(b["kind"], b["pts"]) for b in got] == [
        ("monsoon", [[-85.0, 10.0], [-116.0, 9.0]]),
        ("monsoon", [[-128.0, 13.0], [-139.0, 13.0]])]
    # ...and a "from" that restarts on the vertex it stopped at is no gap
    assert runs("The monsoon trough extends from 10N85W to 09N100W, then "
                "from 09N100W to 08N120W.") == [
        [[-85.0, 10.0], [-100.0, 9.0], [-120.0, 8.0]]]


def test_the_valid_time_is_the_chart_the_discussion_read_not_its_own_clock():
    """TAFB writes AXNT20 at 0830Z off the 0600Z analysis. Stamping the waves
    08Z would put them ninety minutes ahead of the fronts beside them."""
    at = SA.twd_valid(TWD_ATL, _issued(TWD_ATL))
    assert (at.hour, at.minute) == (6, 0)
    assert SA._stamp(at) == "06Z 9 Sep"


def test_the_west_pacific_discussion_yields_nothing_rather_than_islands():
    """WFO Guam writes its trough as 'through Chuuk, Pohnpei, and Kosrae' on
    some days. A parser that turned island names into a polyline would be
    inventing positions -- so a day written that way is no line, from either
    parser, whatever its one stray coordinate."""
    assert "AXPQ20" not in SA.TWD_WMO
    assert SA.parse_itcz(TWD_GUAM, "wpac") == []
    assert SA.parse_waves(TWD_GUAM, "wpac") == []
    assert SA.parse_guam(TWD_GUAM) == []


# --- WFO Guam ----------------------------------------------------------------
def test_guam_s_trough_is_read_position_by_position():
    """Every position on the axis in the order written -- the col branch that
    doubles back included, and "9N180" with no E or W on it -- and not the
    circulation the section locates "just south of the trough", nor the
    SURFACE TROUGHS section after it."""
    (run,) = SA.parse_guam(TWD_GUAM_POS)
    assert run["pts"] == [[130.0, 20.0], [132.0, 18.0], [130.0, 13.0],
                          [160.0, 14.0], [170.0, 12.0], [180.0, 9.0]]
    assert (run["src"], run["kind"], run["basin"]) == \
        ("guam", "monsoon", "west pacific")


def _guam(sentences):
    head = TWD_GUAM_POS.split("MONSOON TROUGH...")[0]
    return head + "MONSOON TROUGH...\n" + sentences + "\n\n$$\n"


def test_guam_s_shorthand_is_read_and_its_typos_are_not():
    """The desk's own ways of writing a position, off the 23 Jul - 27 Sep 2026
    issuances: the date line by latitude, an exit beyond the domain's top,
    an east longitude with the E left off. And the two typos that month --
    "185N130E" and "6N1277E" -- are no position at all."""
    (run,) = SA.parse_guam(_guam(
        "The monsoon trough enters Guam's AOR at 13N140, and extends east-\n"
        "northeast to 94W. From Bang-lang, the trough turns ESE, crossing\n"
        "the Date Line near 7N."))
    assert run["pts"] == [[140.0, 13.0], [180.0, 7.0]]
    (run,) = SA.parse_guam(_guam(
        "The weakening monsoon trough enters the region near 24N130E,\n"
        "extending E into Invest 93W, then turns NE beyond 25N near 148E."))
    assert run["pts"] == [[130.0, 24.0], [148.0, 25.0]]
    assert SA.parse_guam(_guam(
        "The monsoon trough enters the region near 185N130E, extending to\n"
        "a broad circulation near 6N1277E.")) == []


def test_guam_s_positions_that_are_not_the_axis_are_left_out():
    """A bounding line, a forecast, an "It" the desk glosses as something
    else, a squall line, and anything past the date line."""
    assert SA.parse_guam(_guam(
        "The monsoon trough continues to weaken. It's currently positioned\n"
        "north of a line from 8N130E to 20N162E.")) == []
    (run,) = SA.parse_guam(_guam(
        "The monsoon trough enters the AOR at 15N130E and passes a col near\n"
        "13N156E. It then continues east-southeast, exiting the AOR at\n"
        "8N180. It (the moisture ribbon) then extends northward to near\n"
        "25N171E. A squall line extends from 15N131E to 16N136E. Overall,\n"
        "the monsoon trough looks to reorientate near 10N over the next few\n"
        "days, before a disturbance currently near 8N172W drags it north."))
    assert run["pts"] == [[130.0, 15.0], [156.0, 13.0], [180.0, 8.0]]


def test_a_stray_full_stop_only_continues_the_axis():
    """"...to 92C near 13N178E. before exiting Guam's AOR at 12N180." is one
    sentence cut in two; a lower-case fragment after a sentence about
    something else is not the trough's."""
    (run,) = SA.parse_guam(_guam(
        "Today, it enters Guam's AOR near 10N130 and extends to near Yap at\n"
        "10N138E. It curves northeast to 92C near 13N178E. before exiting\n"
        "Guam's AOR at 12N180. This pattern looks to continue. that's\n"
        "currently located near 10N170W."))
    assert run["pts"] == [[130.0, 10.0], [138.0, 10.0], [178.0, 13.0],
                          [180.0, 12.0]]


def test_a_stale_guam_discussion_hands_the_west_pacific_back(monkeypatch):
    """Guam writes about once a day. A discussion older than GUAM_MAX_AGE_H
    is a day behind the field it would be drawn on, and the detector keeps
    the ground."""
    from datetime import timedelta
    issued = _issued(TWD_GUAM_POS)
    monkeypatch.setattr(SA, "latest_product",
                        lambda wmo, timeout=20: (TWD_GUAM_POS, issued))
    runs, at = SA.guam(now=issued + timedelta(hours=12))
    assert at == issued and len(runs) == 1
    assert SA.guam(now=issued + timedelta(
        hours=SA.GUAM_MAX_AGE_H + 1)) == ([], None)
    # ...and a day written in islands hands it back too
    monkeypatch.setattr(SA, "latest_product",
                        lambda wmo, timeout=20: (TWD_GUAM, _issued(TWD_GUAM)))
    assert SA.guam(now=_issued(TWD_GUAM)) == ([], None)


# ---------------------------------------------------------------------------
# The belt where no desk analyzes it
# ---------------------------------------------------------------------------
def _box_lons(box):
    """A detector box's longitude span in SIGNED degrees, as one or two
    intervals -- two when it crosses the antimeridian."""
    w, e = box[0], box[1]
    if e <= 180.0:
        return [(w, e)]
    return [(w, 180.0), (-180.0, e - 360.0)]


def test_the_detector_boxes_do_not_overlap_the_desks():
    """Two magenta lines through one ITCZ is worse than one, and a reader
    would have no way to tell which was drawn and which was computed. So the
    detector starts where TAFB stops -- 140W in the Pacific, and below the
    equator where the desks do not claim."""
    for basin, box in SA.DETECTOR_BOXES:
        for lo, hi in _box_lons(box):
            for name, dom in SA.TAFB_DOMAINS:
                lon_hit = lo < dom[1] and hi > dom[0]
                lat_hit = box[2] < dom[3] and box[3] > dom[2]
                assert not (lon_hit and lat_hit), \
                    f"{basin} {box} overlaps the {name} desk {dom}"


def test_the_detector_boxes_reach_the_belt_the_desks_leave_out():
    """The complement has to actually be covered, or the point of the
    exercise is lost: the Indian Ocean, both sides of the dateline, and the
    southern hemisphere all have to fall inside a box."""
    def covered(lon, lat):
        for _b, box in SA.DETECTOR_BOXES:
            if not (box[2] <= lat <= box[3]):
                continue
            for lo, hi in _box_lons(box):
                if lo <= lon <= hi:
                    return True
        return False

    assert covered(75.0, 12.0), "the Indian Ocean monsoon trough"
    assert covered(150.0, 8.0), "the west Pacific"
    assert covered(-170.0, 6.0), "the central Pacific, past the dateline"
    assert covered(-150.0, 5.0), "the belt between the dateline and 140W"
    assert covered(170.0, -10.0), "the SPCZ"
    assert covered(80.0, -12.0), "the south Indian convergence"


def test_a_box_across_the_seam_is_handed_over_as_a_monotonic_mesh():
    """locate_itcz walks the mesh one meridian at a time and spans its axis
    between the frame's first and last longitude. A box rolled the wrong way
    round the 0/360 seam would hand it a frame that runs backwards."""
    import numpy as np
    lon1d = np.arange(0.0, 360.0, 0.25)
    lat1d = np.arange(30.0, -30.25, -0.25)
    u = np.zeros((lat1d.size, lon1d.size))
    cut = SA._submesh(lon1d, lat1d, u, u, (145.0, 240.0, -25.0, 0.0))
    lons = cut[0][0]
    assert np.all(np.diff(lons) > 0), "the sub-mesh runs backwards"
    assert lons.min() <= 145.0 and lons.max() >= 240.0
    assert cut[1][:, 0].min() <= -25.0 and cut[1][:, 0].max() >= 0.0


def test_an_axis_across_the_dateline_is_cut_there_for_the_wire():
    """A single polyline that jumps from 179.9 to -179.9 draws correctly on
    the sphere and runs off the edge of the flat map. Two runs draw
    correctly on both."""
    import numpy as np
    xs = np.arange(150.0, 210.0, 0.5)       # 150E across the antimeridian
    ys = np.full(xs.shape, 8.0)
    runs = SA._wrap_runs(xs, ys)
    assert len(runs) == 2, [len(r) for r in runs]
    assert max(p[0] for p in runs[0]) <= 180.0
    assert min(p[0] for p in runs[1]) >= -180.0
    assert all(-180.0 <= p[0] <= 180.0 for r in runs for p in r)


def test_the_two_pieces_of_a_dateline_cut_meet_on_the_line():
    """Cut between two vertices and no more, the segment that spanned the
    antimeridian was lost: the west Pacific belt broke 27 km short of 180 on
    every analysis. Each piece now ends ON the line, at the latitude the cut
    segment crosses it -- going east and going west, since a front's vertex
    order is its orientation and runs either way."""
    import numpy as np
    xs = np.array([178.9, 179.78, 180.49, 181.3])       # 180.49 is -179.51
    ys = np.array([-37.3, -37.11, -37.09, -37.0])
    east = SA._wrap_runs(xs, ys)
    assert len(east) == 2
    lat = -37.11 + (180.0 - 179.78) / (180.49 - 179.78) * (-37.09 + 37.11)
    assert east[0][-1] == [180.0, round(lat, 2)], east[0]
    assert east[1][0] == [-180.0, round(lat, 2)], east[1]

    west = SA._wrap_runs(xs[::-1], ys[::-1])
    assert west[0][-1] == [-180.0, round(lat, 2)], west[0]
    assert west[1][0] == [180.0, round(lat, 2)], west[1]
    # the order of travel survives the cut
    assert west[0][0][0] < 0 and west[1][-1][0] > 0

    # a vertex the thinning would have dropped next to the line still
    # leaves the run ending on it
    tight = SA._wrap_runs(np.array([179.0, 179.995, 180.6]),
                          np.array([10.0, 10.0, 10.0]))
    assert tight[0][-1] == [180.0, 10.0], tight


def test_a_belt_that_does_not_cross_the_seam_stays_one_run():
    import numpy as np
    xs = np.arange(60.0, 100.0, 0.5)
    runs = SA._wrap_runs(xs, np.full(xs.shape, 12.0))
    assert len(runs) == 1 and len(runs[0]) > 10


def test_the_detector_reads_a_reversal_and_says_the_line_is_the_models():
    """A monsoon reversal put into a synthetic 850 mesh -- westerlies south
    of 12N, easterlies north of it -- comes back as a run tagged `gfs`, so
    the viewer can draw it apart from what a forecaster drew."""
    import numpy as np
    lon1d = np.arange(0.0, 360.0, 0.25)
    lat1d = np.arange(30.0, -30.25, -0.25)
    lon2d, lat2d = np.meshgrid(lon1d, lat1d)
    u = np.where(lat2d < 12.0, 8.0, -8.0)
    v = np.zeros_like(u)
    runs, at = SA.detect_itcz(mesh=(lon1d, lat1d, u, v, None),
                              boxes=(("north indian",
                                      (40.0, 105.0, 0.0, 25.0)),))
    assert runs, "a textbook reversal produced no axis"
    for r in runs:
        assert r["src"] == "gfs" and r["kind"] == "itcz"
        assert r["basin"] == "north indian"
        lats = [p[1] for p in r["pts"]]
        assert 10.0 < sum(lats) / len(lats) < 14.0, lats[:5]
    assert at is None


# --- One belt, whatever the boxes are shaped like -------------------------
# The detector's boxes are cut at the equator to stay off TAFB's ground. The
# BELT is not: it sits north of the line over the Indian Ocean in September and
# south of it in January, and a map that draws one of each is saying it cannot
# tell which.
INDIAN_BOXES = (("north indian", (40.0, 105.0, 0.0, 25.0)),
                ("south indian", (40.0, 120.0, -25.0, 0.0)))


def _belt_at(lat2d, axis, conv, shear=6.0):
    """One trade-confluence belt, localised in latitude so two of them can be
    superposed without either's flanks reaching the other. The shear is the
    same on both -- DETECTION sees only that, so both belts are found -- and
    only the convergence differs, which is what the weighing reads."""
    import numpy as np
    env = np.exp(-((lat2d - axis) / 6.0) ** 2)
    lean = np.tanh((lat2d - axis) / 3.0) * env
    # the u lean flips with the hemisphere: cyclonic is du/dy < 0 in the
    # north and > 0 in the south
    return (5.0 * np.exp(-((lat2d - axis) / 4.0) ** 2)
            - np.sign(axis) * shear * lean, -conv * lean)


def _two_belt_mesh(north=5.0, south=1.2, north_lon=None, south_lon=None):
    """A GFS-shaped global mesh (0.25 deg, north-to-south) carrying a belt at
    10N and another at 8S. `north`/`south` are how hard the trades converge on
    each; a `*_lon` window confines one of them to those longitudes and leaves
    a plain trade current everywhere else."""
    import numpy as np
    lon = np.arange(0.0, 360.0, 0.25)
    lat = np.arange(30.0, -30.25, -0.25)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, -9.0)
    v = np.zeros(gx.shape)
    for axis, conv, win in ((10.0, north, north_lon), (-8.0, south, south_lon)):
        bu, bv = _belt_at(gy, axis, conv)
        inside = np.ones(gx.shape, dtype=bool) if win is None else \
            ((gx >= win[0]) & (gx <= win[1]))
        u = u + np.where(inside, bu, 0.0)
        v = v + np.where(inside, bv, 0.0)
    return {"lon": lon, "lat": lat, "u": u, "v": v,
            "t": np.full(gx.shape, 295.0), "rh": np.full(gx.shape, 60.0),
            "prmsl": np.full(gx.shape, 1012.0), "valid": None}


def _belt_runs(mesh, boxes=INDIAN_BOXES):
    import numpy as np
    runs, _ = SA.detect_itcz(mesh=(mesh["lon"], mesh["lat"], mesh["u"],
                                   mesh["v"], None), boxes=boxes)
    return [(r["basin"], float(np.mean([p[1] for p in r["pts"]])))
            for r in runs]


def test_both_sides_of_the_equator_are_read_before_one_is_chosen():
    """The fixture's own premise: two boxes, two axes, both real enough to
    detect. What follows is about WHICH ONE IS DRAWN, not about detection."""
    import numpy as np
    found = []
    for basin, box in INDIAN_BOXES:
        mesh = _two_belt_mesh()
        cut = SA._submesh(mesh["lon"], mesh["lat"], mesh["u"], mesh["v"], box)
        import weather_maps as wm
        for xs, ys in wm.locate_itcz(*cut, extent=list(box)) or []:
            found.append((basin, float(np.mean(ys))))
    assert len(found) == 2, found
    assert found[0][1] > 5.0 and found[1][1] < -5.0, found


def test_a_belt_read_from_both_sides_is_still_one_belt():
    """September: the trades pile into the northern trough and the southern
    one is a leftover. One line."""
    got = _belt_runs(_two_belt_mesh(north=5.0, south=1.2))
    assert len(got) == 1, got
    assert got[0][0] == "north indian" and got[0][1] > 5.0


def test_the_season_decides_which_side_of_the_line_the_belt_is_on():
    """January, in the same code: the belt is the southern one, and nothing
    about the rule says 'north'."""
    got = _belt_runs(_two_belt_mesh(north=1.2, south=5.0))
    assert len(got) == 1, got
    assert got[0][0] == "south indian" and got[0][1] < -5.0


def test_two_belts_over_different_oceans_are_two_features():
    """The rule is about one STRETCH of the world read twice, not about the
    hemispheres: a northern belt over the Indian Ocean and a southern one
    over the Pacific share no meridians and are both drawn. (The Pacific one
    arrives as two wire runs, because its box crosses the dateline and the
    wire is cut there -- see _wrap_runs.)"""
    mesh = _two_belt_mesh(north=5.0, south=5.0,
                          north_lon=(40.0, 105.0), south_lon=(150.0, 235.0))
    got = _belt_runs(mesh, boxes=(INDIAN_BOXES[0],
                                  ("south pacific",
                                   (145.0, 240.0, -25.0, 0.0))))
    assert {b for b, _ in got} == {"north indian", "south pacific"}, got
    assert any(lat > 5.0 for _, lat in got), got
    assert any(lat < -5.0 for _, lat in got), got


def test_a_belt_that_cannot_be_weighed_is_still_drawn(monkeypatch):
    """A belt too many is a worse map than a belt unweighed; no belt at all
    is worse than either."""
    import weather_maps as wm

    def boom(*a, **k):
        raise RuntimeError("no score today")

    monkeypatch.setattr(wm, "trough_score", boom)
    got = _belt_runs(_two_belt_mesh(north=5.0, south=1.2))
    assert len(got) == 2, got


# --- The analyzed belt, drawn at the field's resolution --------------------
# TAFB's sentences carry the ITCZ as two or three coordinates. Ruling straight
# lines between them draws a belt nobody analyzed -- and on a globe, a leg 28
# degrees long drawn as one screen segment does not even lie on the sphere.
ATL_BELT = [[-17.0, 20.0], [-32.0, 10.0], [-51.0, 9.0]]   # TWD_ATL's own


def _belt_mesh(pts=ATL_BELT, bow=2.0):
    """A GFS-shaped global mesh (0.25 deg, latitude north-to-south) carrying
    one trade-confluence belt that passes THROUGH the stated positions and
    bows north between them. Outside their longitudes the flow is an
    unremarkable trade current with no axis in it, so the detector boxes --
    none of which is the Atlantic -- find nothing to draw."""
    import numpy as np
    lon = np.arange(0.0, 360.0, 0.25)
    lat = np.arange(30.0, -30.25, -0.25)
    gx, gy = np.meshgrid(lon, lat)
    sx = ((gx + 180.0) % 360.0) - 180.0
    xs = np.array([p[0] for p in pts], dtype="float64")
    ys = np.array([p[1] for p in pts], dtype="float64")
    o = np.argsort(xs)
    xs, ys = xs[o], ys[o]
    k = np.clip(np.searchsorted(xs, sx, side="right") - 1, 0, len(xs) - 2)
    t = np.clip((sx - xs[k]) / np.maximum(xs[k + 1] - xs[k], 1e-9), 0.0, 1.0)
    axis = np.interp(sx, xs, ys) + bow * np.sin(np.pi * t)
    inside = (sx >= xs[0]) & (sx <= xs[-1])
    u = np.where(inside, -8.0 * np.tanh((gy - axis) / 3.0), -8.0)
    v = np.where(inside, -5.0 * np.tanh((gy - axis) / 3.0), 0.0)
    return {"lon": lon, "lat": lat, "u": u, "v": v,
            "t": np.full(gx.shape, 295.0), "rh": np.full(gx.shape, 60.0),
            "prmsl": np.full(gx.shape, 1012.0), "valid": None}


def test_the_cut_for_an_analyzed_run_comes_back_in_the_desks_own_frame():
    """The desks write 32W; the GFS grid calls it 328. The fit is handed the
    run and the mesh in ONE frame or it is fitting a line somewhere else."""
    import numpy as np
    cut = SA._belt_cut(_belt_mesh(), ATL_BELT)
    lon2d, lat2d = cut[0], cut[1]
    lons = lon2d[0, :]
    assert np.all(np.diff(lons) > 0), "the cut runs backwards"
    assert lons.min() <= -51.0 and lons.max() >= -17.0
    assert lons.min() >= -51.0 - SA.BELT_FIT_PAD_DEG - 0.5
    assert lat2d[:, 0].min() <= 9.0 and lat2d[:, 0].max() >= 20.0


def test_an_analyzed_run_is_drawn_between_the_positions_it_states():
    """The fitted line carries the field's resolution, keeps the desk's
    positions, and says on the wire what shaped the rest of it."""
    import numpy as np
    run = {"kind": "monsoon", "pts": [p[:] for p in ATL_BELT],
           "basin": "atlantic", "src": "tafb"}
    got = SA.fit_belts([run], _belt_mesh())[0]
    assert got["fit"] == "gfs" and got["anchors"] == ATL_BELT
    assert got["kind"] == "monsoon" and got["src"] == "tafb"
    assert len(got["pts"]) > 100, len(got["pts"])
    drawn = np.array(got["pts"])
    for lon, lat in ATL_BELT:
        near = np.argsort(np.abs(drawn[:, 0] - lon))[:2]
        assert abs(np.interp(lon, np.sort(drawn[near, 0]),
                             drawn[near[np.argsort(drawn[near, 0])], 1])
                   - lat) < 0.1, (lon, lat)
    # ...and it bowed toward the trough rather than ruling between them
    mid = drawn[(drawn[:, 0] > -30.0) & (drawn[:, 0] < -20.0)]
    ruled = np.interp(mid[:, 0], [-32.0, -17.0], [10.0, 20.0])
    assert (mid[:, 1] - ruled).max() > 1.0


def test_a_detected_run_is_not_refitted():
    """The detector already read this field at its own resolution; running a
    fit over its output would be answering a question nobody asked."""
    run = {"kind": "itcz", "pts": [[150.0, 8.0], [170.0, 9.0]],
           "basin": "west pacific", "src": "gfs"}
    assert SA.fit_belts([run], _belt_mesh()) == [run]


def test_a_run_the_mesh_cannot_answer_for_keeps_the_desks_line():
    """No fit, no `fit` key, and the straight line the desk wrote -- which is
    the literal claim, and honest."""
    mesh = _belt_mesh()
    mesh["lat"] = mesh["lat"][:4]           # a mesh with nothing in it
    mesh["u"], mesh["v"] = mesh["u"][:4], mesh["v"][:4]
    run = {"kind": "monsoon", "pts": [p[:] for p in ATL_BELT],
           "basin": "atlantic", "src": "tafb"}
    got = SA.fit_belts([run], mesh)[0]
    assert got == run and "anchors" not in got


def test_a_belt_written_across_the_seam_is_left_as_the_desk_wrote_it():
    run = {"kind": "itcz", "pts": [[170.0, 8.0], [-170.0, 9.0]],
           "basin": "atlantic", "src": "tafb"}
    assert SA._belt_cut(_belt_mesh(), run["pts"]) is None
    assert SA.fit_belts([run], _belt_mesh()) == [run]


def test_the_build_fits_the_analyzed_belt_and_says_so(monkeypatch):
    """End to end: the discussion's own sentences, the same GRIB both
    detectors read, and a source line that tells the reader the model had a
    hand in the line TAFB drew."""
    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: _belt_mesh())
    monkeypatch.setattr(SA, "products", _as_products(
        lambda wmo, timeout=20: (TWD_ATL, _issued(TWD_ATL))
        if wmo == "AXNT20" else (None, None)))
    got = SA.analysis(want_storms=False, fresh_s=0)
    belts = [z for z in got["itcz"] if z["src"] == "tafb"]
    assert belts and all(z.get("fit") == "gfs" for z in belts), belts
    assert all(len(z["pts"]) > len(z["anchors"]) for z in belts)
    assert "between TAFB's own positions" in got["source"]
    assert json.dumps(got)              # it has to survive the wire


# --- The seams between boxes -------------------------------------------------
def _det(pts, basin="west pacific"):
    return {"kind": "itcz", "pts": [list(p) for p in pts], "basin": basin,
            "src": "gfs"}


def _line(x0, x1, lat, step=0.25):
    import numpy as np
    return [[round(float(x), 2), lat] for x in np.arange(x0, x1 + 1e-9, step)]


def test_the_detected_belt_bends_onto_the_desks_end_at_140w():
    """The 27 Sep 2026 12Z seam: TAFB carried the monsoon trough into its
    boundary low at 11N140W, and the detector's line arrived at 140.6W a
    couple of degrees off. The desk's position stands; the model's line
    bends onto it over a taper, and the rest of it does not move."""
    import numpy as np
    desk = {"kind": "monsoon", "basin": "epac", "src": "tafb",
            "pts": [[-124.0, 17.0], [-130.0, 11.0], [-140.0, 11.0]]}
    det = _det(_line(-180.0, -140.6, 13.9))
    got = SA.join_belt_seams([desk, det])
    assert got[0] == desk, "a desk's run is never moved"
    pts = np.asarray(got[1]["pts"])
    assert pts[-1].tolist() == [-140.0, 11.0]
    assert (pts[:, 0] <= -140.0).all()
    # ...the far end is where the detector put it
    assert np.allclose(pts[pts[:, 0] < -160.0, 1], 13.9)
    # ...and the bend never climbs faster than the frame span may drift
    dy = np.abs(np.diff(pts[:, 1])) / np.maximum(np.diff(pts[:, 0]), 1e-6)
    assert dy.max() <= SA.SEAM_TAPER_SLOPE + 0.05


def test_two_detected_belts_meet_halfway_across_their_box_edge():
    """The north Indian and west Pacific boxes split at 105E, over land the
    belt crosses without noticing. Neither side is the analysis, so each
    bends half the step and they share one point on the seam."""
    ni = _det(_line(40.75, 104.25, 16.9), "north indian")
    wp = _det(_line(105.75, 180.0, 11.6))
    a, b = SA.join_belt_seams([ni, wp])
    assert a["pts"][-1] == b["pts"][0] == [105.0, 14.25]
    assert a["pts"][0] == [40.75, 16.9] and b["pts"][-1] == [180.0, 11.6]


def test_a_seam_leaves_the_desks_breaks_and_two_features_alone():
    """TAFB's own gaps are the analysis ("it resumes south of Odalys"), and
    two ends further apart than SEAM_JOIN_MAX_DEG are two features."""
    east = {"kind": "monsoon", "basin": "epac", "src": "tafb",
            "pts": [[-101.0, 12.0], [-107.0, 14.0]]}
    west = {"kind": "monsoon", "basin": "epac", "src": "tafb",
            "pts": [[-108.0, 16.0], [-120.0, 17.0]]}
    assert SA.join_belt_seams([east, west]) == [east, west]
    far = _det(_line(105.75, 180.0, 16.9 - SA.SEAM_JOIN_MAX_DEG - 1.0))
    ni = _det(_line(40.75, 104.25, 16.9), "north indian")
    assert SA.join_belt_seams([ni, far]) == [ni, far]
    # ...and a dateline cut, which already shares its vertex, is not a seam
    w = _det(_line(170.0, 180.0, 8.0))
    e = _det(_line(-180.0, -170.0, 8.0))
    assert SA.join_belt_seams([w, e]) == [w, e]


def test_the_build_joins_the_belt_across_the_desks_edge(monkeypatch):
    """End to end through analysis(): whatever the detector found west of
    140W ends ON the desk's 140W position."""
    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: _belt_mesh())
    monkeypatch.setattr(SA, "products", _as_products(
        lambda wmo, timeout=20: (TWD_EPAC, _issued(TWD_EPAC))
        if wmo == "AXPZ20" else (None, None)))
    monkeypatch.setattr(SA, "detect_itcz", lambda **k: (
        [_det(_line(-180.0, -140.6, 12.0))], None))
    got = SA.analysis(want_storms=False, fresh_s=0)
    ends = [p for z in got["itcz"] if z["src"] == "tafb"
            for p in z["pts"] if p[0] == -140.0]
    assert ends == [[-140.0, 9.0]], "the fixture's belt ends at 09N140W"
    (det,) = [z for z in got["itcz"] if z["src"] == "gfs"]
    assert det["pts"][-1] == [-140.0, 9.0]
    assert det["pts"][0] == [-180.0, 12.0]


def _wp_detected(lat=13.0, bow=0.0):
    """The detector's west Pacific belt as the wire carries it: 105.75E to
    140.75W at `lat`, bowed `bow` deg north around 155E, cut at the date
    line."""
    import numpy as np
    xs = np.arange(105.75, 219.26, 0.25)
    ys = lat + bow * np.exp(-((xs - 155.0) / 8.0) ** 2)
    west = [[round(float(x), 2), round(float(y), 2)]
            for x, y in zip(xs, ys) if x <= 180.0]
    east = [[round(float(x) - 360.0, 2), round(float(y), 2)]
            for x, y in zip(xs, ys) if x >= 180.0]
    east[0][0] = -180.0
    return [_det(west), _det(east)]


def test_guam_s_positions_are_drawn_on_the_model_s_trough():
    """Two positions fifty degrees apart, and the trough bowing four degrees
    north between them (the 24 Sep "passing over the Marianas" day): the
    line meets both positions exactly and follows the model's bow between
    them, where a ruled line would sit four degrees south of it."""
    import numpy as np
    det = _wp_detected(lat=11.0, bow=4.0)
    run = {"kind": "monsoon", "basin": "west pacific", "src": "guam",
           "pts": [[130.0, 11.5], [180.0, 10.5]]}
    (got,) = SA.draw_on_field([run], det, None)
    assert got["anchors"] == run["pts"] and got["fit"] == "gfs"
    pts = np.asarray(got["pts"])
    assert pts[0].tolist() == [130.0, 11.5] and pts[-1].tolist() == [180.0,
                                                                     10.5]
    curve = SA._belt_curve(det, "west pacific")
    mid = float(np.interp(155.0, pts[:, 0], pts[:, 1]))
    assert abs(mid - float(np.interp(155.0, *curve))) < 0.3
    assert mid > 14.0, "the ruled line would be at 11.0N here"


def test_a_position_the_model_is_nowhere_near_is_drawn_as_the_desk_wrote_it():
    """Guam's 27 Sep col branch, 20N130E to 18N132E, is seven degrees off
    the model's axis: another branch, so that leg stays straight."""
    run = {"kind": "monsoon", "basin": "west pacific", "src": "guam",
           "pts": [[130.0, 20.0], [140.0, 19.0]]}
    (got,) = SA.draw_on_field([run], _wp_detected(lat=12.0), None)
    assert got["pts"] == run["pts"] and "fit" not in got


def test_the_detector_gives_guam_its_ground_and_meets_it_at_both_ends():
    """Once Guam has analyzed the trough, the detected line inside 130E-180
    goes; what is left joins Guam's west end at 130E -- the 13N vertex the
    belt continues from, not the col branch's 20N -- and its east end across
    the date line, where the next detected run starts on -180."""
    guam = {"kind": "monsoon", "basin": "west pacific", "src": "guam",
            "pts": [[130.0, 20.0], [132.0, 18.0], [130.0, 13.0],
                    [160.0, 14.0], [180.0, 9.0]]}
    det = SA.yield_to_desk(_wp_detected(lat=12.0), SA.GUAM_DOMAIN)
    assert all(not (130.0 <= (x + 360.0 if x < 0 else x) <= 180.0)
               for z in det for x, _ in z["pts"])
    got = SA.join_belt_seams([guam] + det)
    assert got[0] == guam
    west, east = got[1]["pts"], got[2]["pts"]
    assert west[-1] == [130.0, 13.0]
    assert east[0] == [-180.0, 9.0] and east[-1] == [-140.75, 12.0]


def test_the_build_reads_guam_and_says_so(monkeypatch):
    """End to end: Guam's run on the wire with its positions as anchors, its
    clock on `guam`, its name on the source line, and the detector nowhere
    inside its domain."""
    import numpy as np
    issued = _issued(TWD_GUAM_POS)
    monkeypatch.setattr(SA, "products", _as_products(
        lambda wmo, timeout=20: (TWD_GUAM_POS, issued)
        if wmo == "AXPQ20" else (None, None)))
    monkeypatch.setattr(SA, "datetime", type("dt", (SA.datetime,), {
        "now": staticmethod(lambda tz=None: issued)}))
    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: _belt_mesh())
    monkeypatch.setattr(SA, "detect_itcz",
                        lambda **k: (_wp_detected(lat=13.0), None))
    got = SA.analysis(want_storms=False, fresh_s=0)
    (g,) = [z for z in got["itcz"] if z["src"] == "guam"]
    assert g["anchors"][0] == [130.0, 20.0] and g["anchors"][-1] == [180.0,
                                                                     9.0]
    assert got["guam"] == "00Z 27 Sep"
    assert "WFO Guam tropical weather discussion (AXPQ20)" in got["source"]
    inside = [x for z in got["itcz"] if z["src"] == "gfs"
              for x, y in z["pts"]
              if 130.0 < (x + 360.0 if x < 0 else x) < 180.0]
    assert inside == []
    assert np.isfinite(np.asarray(g["pts"], dtype=float)).all()
    assert json.dumps(got)


def _front_mesh():
    """A GFS-shaped global grid (0.25 deg, latitude NORTH-TO-SOUTH) carrying
    one textbook Southern Ocean cold front at 40S across the south pacific
    box: warm air to the north, a cyclonic (clockwise) shear across it, a
    southerly blowing the cold air north. With a meander, because the
    detector rightly refuses a dead-straight line."""
    import numpy as np
    lon = np.arange(0.0, 360.0, 0.25)
    lat = np.arange(90.0, -90.25, -0.25)
    gx, gy = np.meshgrid(lon, lat)
    axis = -40.0 + 1.5 * np.sin(2.0 * np.pi * gx / 20.0)
    step = np.tanh((gy - axis) / 1.5)
    t = 283.0 + 8.0 * step                    # warmer north
    u = 6.0 * step                            # du/dy > 0: cyclonic down there
    v = np.full(gx.shape, 5.0)                # southerly: cold advection
    rh = np.full(gx.shape, 60.0)
    p = np.full(gx.shape, 1016.0)
    return {"lon": lon, "lat": lat, "u": u, "v": v, "t": t, "rh": rh,
            "prmsl": p, "valid": None}


def test_the_front_boxes_never_enter_the_coded_bulletins_domain():
    """The bulletin runs 180W to Greenwich, equator to pole. A detected
    front inside that would be a second line beside an analyst's, and the
    reader would have no way to tell which was which."""
    for basin, (w, e, s, n) in SA.FRONT_BOXES:
        if n > 0.0:
            # a northern box has to sit entirely east of Greenwich
            assert 0.0 <= w < e <= 180.0, (basin, w, e)
        else:
            assert n <= -10.0, (basin, n)


def test_a_southern_front_is_detected_and_says_it_is_the_models():
    runs, at = SA.detect_fronts(mesh=_front_mesh(),
                                boxes=(("south pacific",
                                        (180.0, 280.0, -70.0, -10.0)),))
    assert runs, "a textbook Southern Ocean cold front was not found"
    for r in runs:
        assert r["src"] == "gfs" and r["basin"] == "south pacific"
        assert r["kind"] in ("cold", "warm", "stnry", "ocfnt"), r["kind"]
        assert all(-180.0 <= p[0] <= 180.0 for p in r["pts"])
        assert abs(sum(p[1] for p in r["pts"]) / len(r["pts"]) + 40.0) < 2.5
    assert {r["kind"] for r in runs} == {"cold"}
    assert at is None


def test_a_detected_front_is_oriented_with_the_warm_air_on_its_left():
    """The pips go on the left of travel, on the charts and on the globe
    alike, and a cold front's point into the warm air -- north of the line
    down there. So the run has to travel EAST."""
    runs, _ = SA.detect_fronts(mesh=_front_mesh(),
                               boxes=(("south pacific",
                                       (180.0, 280.0, -70.0, -10.0)),))
    for r in runs:
        assert r["pts"][-1][0] > r["pts"][0][0], r["pts"][:2]


# --- Where the 850 hPa level is underground ---------------------------------
# Over an ice sheet or a plateau the model's 850 hPa temperature is a
# lapse-rate extrapolation, and the rim of it is a standing thermal step that
# clears the gradient gate and the wind-shift gate alike -- the 1219 km
# "stationary front" along the Wilkes Land coast was one. detect_fronts builds
# a coverage mask from the surface pressure and hands it to the detector as
# `cover`. These lay the textbook front above under a plateau.
SOUTH_PACIFIC_FRONTS = (("south pacific", (180.0, 280.0, -70.0, -10.0)),)
PLATEAU_RIM_E = 230.0     # the plateau is everything west of this, 0..360


def _front_mesh_over(sfcp):
    """_front_mesh with a surface pressure in it. `sfcp` is in hPa: a number
    for the whole grid, or a function of the 0..360 longitude mesh."""
    import numpy as np
    mesh = _front_mesh()
    gx, _ = np.meshgrid(mesh["lon"], mesh["lat"])
    mesh["sfcp"] = (sfcp(gx) if callable(sfcp)
                    else np.full(gx.shape, float(sfcp)))
    return mesh


def test_a_front_running_onto_a_plateau_stops_at_the_plateau_edge():
    """West of the rim the ground is at 700 hPa, so the 850 hPa temperature
    there describes no air mass. The front over the open ocean east of the
    rim is still drawn up to the rim: the mask cuts the line, it does not
    throw the whole line away. And no vertex of it lies over the plateau."""
    import numpy as np
    rim = PLATEAU_RIM_E - 360.0                 # the wire's signed frame
    plain, _ = SA.detect_fronts(mesh=_front_mesh(),
                                boxes=SOUTH_PACIFIC_FRONTS)
    assert len(plain) == 1, plain
    plain_lons = [p[0] for p in plain[0]["pts"]]
    assert min(plain_lons) < rim - 40.0, "premise: unmasked, it crosses it"

    runs, _ = SA.detect_fronts(
        mesh=_front_mesh_over(
            lambda lon: np.where(lon < PLATEAU_RIM_E, 700.0, 1000.0)),
        boxes=SOUTH_PACIFIC_FRONTS)
    assert len(runs) == 1, runs
    lons = [p[0] for p in runs[0]["pts"]]
    assert min(lons) >= rim, \
        f"drawn {rim - min(lons):.2f} deg onto the plateau"
    assert min(lons) < rim + 1.0, \
        f"stopped {min(lons) - rim:.2f} deg short of the plateau edge"
    assert abs(max(lons) - max(plain_lons)) < 0.5, \
        "the end over the open ocean moved"
    assert runs[0]["kind"] == "cold"


def test_where_850_is_underground_everywhere_no_front_is_drawn():
    """The whole box on a plateau, and a surface one hPa short of the level:
    either way the 850 hPa field is extrapolated everywhere, and the
    textbook front in it is not a front."""
    for hpa in (700.0, SA.ITCZ_LEVEL_HPA - 1.0):
        runs, _ = SA.detect_fronts(mesh=_front_mesh_over(hpa),
                                   boxes=SOUTH_PACIFIC_FRONTS)
        assert runs == [], (hpa, runs)


def test_a_mesh_without_surface_pressure_detects_what_it_always_did():
    """The tests' own mesh, and any fetch from before the surface pressure
    was asked for, carry no sfcp. That has to mean no mask, not an empty
    one. And a mask that is true everywhere (the ground below the 850 hPa
    level in every cell, even by one hPa) must change nothing at all."""
    plain, _ = SA.detect_fronts(mesh=_front_mesh(),
                                boxes=SOUTH_PACIFIC_FRONTS)
    assert len(plain) == 1, plain
    for hpa in (1000.0, SA.ITCZ_LEVEL_HPA + 1.0):
        runs, _ = SA.detect_fronts(mesh=_front_mesh_over(hpa),
                                   boxes=SOUTH_PACIFIC_FRONTS)
        assert runs == plain, hpa


# --- The seams between the front boxes --------------------------------------
# The boxes tile the world, and _locate_fronts masks FRONT_EDGE_DEG off every
# extent it is given, so a front lying across a seam used to come out severed,
# each half classified and oriented on its own. detect_fronts widens each box
# over the neighbor it abuts (_widen), gives each run back to the box its
# middle lies in (_owns), and drops a run that lies on top of another one
# (_drop_seam_twins).



def test_a_front_across_a_seam_is_drawn_once_and_meets_itself_there():
    """Two boxes each own their own copy of a front long on both sides of
    their seam, and each copy used to keep its reach past the seam: ~6.6
    degrees of the same front stroked twice, with two pip walks. Each copy
    now stops on the seam, where the other one starts."""
    import numpy as np
    boxes = (("south indian", (20.0, 100.0, -70.0, -10.0)),
             ("australia", (100.0, 180.0, -70.0, -10.0)))
    runs, _ = SA.detect_fronts(mesh=_front_mesh(), boxes=boxes)
    west = [r for r in runs if r["basin"] == "south indian"]
    east = [r for r in runs if r["basin"] == "australia"]
    assert west and east, runs
    # nothing drawn twice: no run reaches past the seam into the other box
    assert max(p[0] for r in west for p in r["pts"]) <= 100.0
    assert min(p[0] for r in east for p in r["pts"]) >= 100.0
    # ...and nothing lost at it: the two meet on the seam, end to start
    # (the front travels east, warm air on its left)
    w_end = max((r["pts"][-1] for r in west), key=lambda p: p[0])
    e_start = min((r["pts"][0] for r in east), key=lambda p: p[0])
    assert w_end[0] == 100.0 and e_start[0] == 100.0, (w_end, e_start)
    assert abs(w_end[1] - e_start[1]) < 0.3, (w_end, e_start)
    # ...while the reach into ground nobody else draws is still what the
    # widening buys: the same front stopped at 103E is owned by the west
    # box alone, and keeps its three degrees past the seam
    m = _front_mesh()
    gx, gy = np.meshgrid(m["lon"], m["lat"])
    win = 0.5 * (np.tanh(gx - 60.0) - np.tanh(gx - 103.0))
    step = np.tanh((gy + 40.0 - 1.5 * np.sin(2.0 * np.pi * gx / 20.0)) / 1.5)
    m["t"] = 283.0 + 8.0 * step * win
    m["u"] = 6.0 * step * win
    short, _ = SA.detect_fronts(mesh=m, boxes=boxes)
    assert [r["basin"] for r in short] == ["south indian"], short
    assert max(p[0] for p in short[0]["pts"]) > 102.0, short


def _front_mesh_with_low(axis_lat, low):
    """_front_mesh with its front moved to `axis_lat` and one closed MSLP
    low dug at `low` (lon 0-360, lat), 14 hPa deep."""
    import numpy as np
    m = _front_mesh()
    gx, gy = np.meshgrid(m["lon"], m["lat"])
    axis = axis_lat + 1.5 * np.sin(2.0 * np.pi * gx / 20.0)
    step = np.tanh((gy - axis) / 1.5)
    m["t"] = 283.0 + 8.0 * step
    m["u"] = 6.0 * step
    lx, ly = low
    d2 = ((((gx - lx + 180.0) % 360.0) - 180.0) * np.cos(np.radians(ly))) ** 2 \
        + (gy - ly) ** 2
    m["prmsl"] = 1016.0 - 14.0 * np.exp(-d2 / 8.0)
    return m


def test_a_front_anchored_only_by_a_subtropical_heat_low_is_not_drawn():
    """forecast_maps keeps a front with a closed low near one end, and the
    Sahel, Sudan and Angola heat lows pass that all summer: a warm front
    along the Sahel, a cold one down the Angolan coast. A low equatorward of
    FRONT_ANCHOR_LAT_MIN no longer anchors one; a cyclone poleward of it
    still does, in the same place."""
    box = (("south pacific", (180.0, 280.0, -70.0, -10.0)),)
    heat, _ = SA.detect_fronts(mesh=_front_mesh_with_low(-22.0, (185.0, -15.0)),
                               boxes=box)
    assert heat == [], heat
    cyclone, _ = SA.detect_fronts(
        mesh=_front_mesh_with_low(-22.0, (185.0, -30.0)), boxes=box)
    assert cyclone and {r["kind"] for r in cyclone} == {"cold"}, cyclone


_BELT_NI = {"kind": "itcz", "src": "gfs", "basin": "north indian",
            "pts": [[float(x), 20.0 + 3.0 * ((x - 40.0) / 65.0)]
                    for x in range(40, 106, 5)]}


def test_a_detected_front_on_the_belt_is_the_belt_read_twice():
    """The 16 Sep 18Z Arabian Sea: a GFS 'stationary front' along the GFS
    north indian belt at a median 0.58 deg -- and a cold front down
    peninsular India on the monsoon side of it. Both are the trough. A
    front poleward of the belt, and anything an analyst drew, stay."""
    on_belt = {"kind": "stnry", "src": "gfs", "basin": "europe & africa",
               "pts": [[x, 20.0 + 3.0 * ((x - 40.0) / 65.0) - 0.5]
                       for x in (46.0, 50.0, 55.0, 60.0, 64.0)]}
    monsoon_side = {"kind": "cold", "src": "gfs", "basin": "europe & africa",
                    "pts": [[77.0, 18.7], [76.0, 16.0], [75.0, 13.5],
                            [74.0, 11.2]]}
    poleward = {"kind": "cold", "src": "gfs", "basin": "europe & africa",
                "pts": [[60.0, 38.0], [64.0, 34.0], [68.0, 31.0]]}
    analyzed = {"kind": "stnry", "pts": on_belt["pts"]}
    got = SA._drop_fronts_on_belts(
        [on_belt, monsoon_side, poleward, analyzed], [_BELT_NI])
    assert got == [poleward, analyzed], got
    # no belt on the map, nothing to weigh against
    assert SA._drop_fronts_on_belts([on_belt], []) == [on_belt]


def test_the_build_weighs_the_detected_fronts_against_every_belt(monkeypatch):
    on_belt = {"kind": "stnry", "src": "gfs", "basin": "europe & africa",
               "pts": [[50.0, 20.5], [55.0, 20.7], [60.0, 21.0]]}
    far = {"kind": "cold", "src": "gfs", "basin": "south pacific",
           "pts": [[-150.0, -45.0], [-140.0, -40.0]]}
    monkeypatch.setattr(SA, "products", lambda wmo, timeout=20, back=1: [])
    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: _front_mesh())
    monkeypatch.setattr(SA, "detect_itcz", lambda **k: ([_BELT_NI], None))
    monkeypatch.setattr(SA, "detect_fronts", lambda **k: ([on_belt, far], None))
    got = SA.analysis(want_storms=False, fresh_s=0)
    assert got["fronts"] == [far], got["fronts"]
    assert got["itcz"] == [_BELT_NI]


def test_the_build_fetches_the_gfs_once_for_both_detectors(monkeypatch):
    calls = []

    def fake_fields(**k):
        calls.append(1)
        return _front_mesh()

    monkeypatch.setattr(SA, "_gfs_fields", fake_fields)
    monkeypatch.setattr(SA, "products", lambda wmo, timeout=20, back=1: [])
    got = SA.analysis(want_storms=False, fresh_s=0)
    assert calls == [1], "one GRIB feeds both detectors"
    assert any(f.get("src") == "gfs" for f in got["fronts"])


def test_a_dead_grib_leaves_the_hand_analysis_standing(monkeypatch):
    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: None)
    runs, at = SA.detect_itcz()
    assert runs == [] and at is None


def test_the_detector_can_be_left_out_entirely(monkeypatch):
    """--no-detector, and the panel's own way of asking for the hand
    analysis alone: no GRIB is fetched at all."""
    asked = []
    monkeypatch.setattr(SA, "_gfs_fields",
                        lambda **k: asked.append(1) or None)
    monkeypatch.setattr(SA, "products", _as_products(
        lambda wmo, timeout=20: (CODSUS_02, _issued(CODSUS_02))
        if wmo == "ASUS02" else (None, None)))
    got = SA.analysis(want_storms=False, want_model=False, fresh_s=0)
    assert asked == [], "a caller that said no still paid for a GRIB"
    assert got["fronts"] and got["itcz"] == []


def test_an_unposted_run_is_walked_back_rather_than_decoded(monkeypatch):
    """NOMADS answers an unposted cycle with a short HTML notice on a 200.
    Handing that to cfgrib is a corrupt-file traceback; the fix is to check
    that what came back is a GRIB before believing it."""
    seen = []

    class _R:
        status_code = 200
        content = b"<html>data file is not present</html>"

    def fake_get(url, params=None, **kw):
        seen.append(params["dir"])
        return _R()

    monkeypatch.setattr(SA.requests, "get", fake_get)
    from datetime import datetime, timezone
    at = datetime(2026, 9, 9, 11, 30, tzinfo=timezone.utc)
    assert SA._gfs_850(now=at) is None
    assert len(seen) == SA.GFS_CYCLES_BACK
    assert seen[0].endswith("/06/atmos"), seen[0]
    assert seen[1].endswith("/00/atmos"), seen[1]


# ---------------------------------------------------------------------------
# The palette, pinned against the charts
# ---------------------------------------------------------------------------
def test_the_front_palette_is_the_surface_charts_own():
    """A TRIPWIRE, the same family test_meso_global uses on the upper-air
    triples: the colours here are copies of weather_maps' own front styling,
    and a retuned chart has to break this test rather than let the globe and
    the chart drift into disagreeing about what blue means."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.colors as mcolors
    import weather_maps as wm

    def hexof(name):
        return mcolors.to_hex(name).upper()

    src = open(_fb_sources.source("weather_maps"), encoding="utf-8").read()
    assert "if 'COLD' in ft: return front(ColdFront, 'blue'" in src
    assert "elif 'WARM' in ft: return front(WarmFront, 'red'" in src
    assert "elif 'OCCL' in ft: return front(OccludedFront, 'purple'" in src
    assert "return dashed('#FF8C00')" in src
    assert SA.FRONT_COLORS["cold"] == hexof("blue")
    assert SA.FRONT_COLORS["warm"] == hexof("red")
    assert SA.FRONT_COLORS["stnry"] == hexof("red")
    assert SA.STNRY_ALT == hexof("blue")
    assert SA.FRONT_COLORS["ocfnt"] == hexof("purple")
    assert SA.FRONT_COLORS["trof"] == "#FF8C00"
    assert SA.CENTER_COLORS == {"H": hexof("blue"), "L": hexof("red")}
    assert SA.ITCZ_COLOR == wm.ITCZ_COLOR
    assert SA.ITCZ_DASHES == wm._itcz_dashes()


# ---------------------------------------------------------------------------
# The storm symbols
# ---------------------------------------------------------------------------
def test_the_symbol_reads_the_wind_and_the_class_and_the_stronger_wins():
    """NHC ships an intensity and the NRL catalog sometimes ships only a
    class. A system is not demoted because the feed that found it is the one
    with less to say about it."""
    assert SA.symbol_for(95, "HU") == "hu"
    assert SA.symbol_for(45, "TS") == "ts"
    assert SA.symbol_for(25, "TD") == "td"
    assert SA.symbol_for(0, "TY") == "hu", "a class with no wind still counts"
    assert SA.symbol_for(70, "") == "hu", "a wind with no class still counts"
    assert SA.symbol_for(0, "DB") == "td"
    assert SA.symbol_for(None, None) == "td"


def test_the_symbols_are_the_drawn_products_own_artwork():
    """The same three PNGs tropical_outlook_atl stamps -- scaled, not
    redrawn. An approximation of a logo is a different logo."""
    import base64
    import io
    from PIL import Image
    SA._SYM_CACHE = None
    try:
        got = SA.symbols(px=32)
    finally:
        SA._SYM_CACHE = None
    assert sorted(got) == ["hu", "td", "ts"]
    for key, b64 in got.items():
        im = Image.open(io.BytesIO(base64.b64decode(b64)))
        assert im.height == 32
        src = Image.open(os.path.join(HERE, "icons", SA.SYMBOL_FILES[key]))
        assert abs(im.width / im.height - src.width / src.height) < 0.05


# ---------------------------------------------------------------------------
# The wire
# ---------------------------------------------------------------------------
def test_a_dead_feed_leaves_every_other_family_standing(monkeypatch):
    """Four independent products behind one switch. TAFB going quiet must not
    take the fronts off the map, and a coded bulletin that will not fetch must
    not take the tropics off it."""
    def only_codsus(wmo, timeout=20):
        if wmo == "ASUS02":
            return CODSUS_02, _issued(CODSUS_02)
        raise RuntimeError("upstream is down")

    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: None)
    monkeypatch.setattr(SA, "products", _as_products(only_codsus))
    got = SA.analysis(want_storms=False, fresh_s=0)
    assert got["fronts"] and got["centers"]
    assert got["waves"] == [] and got["itcz"] == []
    assert "ASUS02" in got["source"] and "TAFB" not in got["source"]


def test_the_whole_analysis_ships_one_shape_with_every_key_present(monkeypatch):
    """An empty list is an ANSWER -- 'the desks drew none' -- and the viewer
    reads it differently from a missing key. So every family is always there."""
    def fake(wmo, timeout=20):
        return ({"ASUS02": (CODSUS_02, _issued(CODSUS_02)),
                 "AXNT20": (TWD_ATL, _issued(TWD_ATL)),
                 "AXPZ20": (TWD_EPAC, _issued(TWD_EPAC))}
                .get(wmo, (None, None)))

    monkeypatch.setattr(SA, "products", _as_products(fake))
    got = SA.analysis(want_storms=False, want_model=False, fresh_s=0)
    assert set(got) >= {"fronts", "centers", "waves", "itcz", "storms",
                        "sym", "valid", "tafb", "model", "source", "colors"}
    assert len(got["waves"]) == 4 and len(got["itcz"]) == 3
    # the two clocks, kept apart: the bulletin's hour and the chart TAFB read
    assert got["valid"] == "06Z 9 Sep" and got["tafb"] == "06Z 9 Sep"
    assert json.dumps(got)          # it has to survive the wire


def test_a_recent_build_is_reused_rather_than_refetched(monkeypatch,
                                                        tmp_path):
    """The overlay bundle rebuilds every five minutes because radar does.
    This product moves every three HOURS, and the builder is a fresh
    subprocess each time -- so the reuse has to live on disk or it never
    happens at all."""
    calls = []

    def fake(wmo, timeout=20):
        calls.append(wmo)
        return ({"ASUS02": (CODSUS_02, _issued(CODSUS_02))}
                .get(wmo, (None, None)))

    monkeypatch.setattr(SA, "products", _as_products(fake))
    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: None)
    monkeypatch.setattr(SA, "CACHE_FILE", str(tmp_path / "sfc.json"))
    first = SA.analysis(want_storms=False)
    assert calls, "the first build has nothing to reuse"
    calls.clear()
    again = SA.analysis(want_storms=False)
    assert calls == [], "a fresh build on disk was refetched anyway"
    assert again["fronts"] == first["fronts"]
    SA.analysis(want_storms=False, fresh_s=0)
    assert calls, "--now has to reach the wire"


def test_a_corrupt_cache_costs_one_fetch_and_not_a_traceback(monkeypatch,
                                                             tmp_path):
    bad = tmp_path / "sfc.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(SA, "CACHE_FILE", str(bad))
    monkeypatch.setattr(SA, "_gfs_fields", lambda **k: None)
    monkeypatch.setattr(SA, "products", _as_products(
        lambda wmo, timeout=20: (CODSUS_02, _issued(CODSUS_02))
        if wmo == "ASUS02" else (None, None)))
    assert SA.analysis(want_storms=False)["fronts"]


def test_the_cache_lives_in_the_per_user_cache_dir_not_beside_the_code(
        tmp_path):
    """An installed app's code dir is read-only (/opt/frostbyte/app in the
    .deb). A cache rooted there is never written, so every overlay
    subprocess paid the whole 25-60 s build again. The fixture above
    replaces CACHE_FILE for every other test, which is exactly why this one
    asks a fresh interpreter where the module puts it."""
    import sys
    env = dict(os.environ, FROSTBYTE_CACHE=str(tmp_path / "usercache"))
    got = subprocess.run(
        [sys.executable, "-c",
         "import fb_sources; fb_sources.install(); "
         "import fb_sfc_analysis as SA, fb_paths as P; "
         "print(SA.CACHE_FILE); print(P.CACHE_DIR)"],
        cwd=HERE, env=env, capture_output=True, text=True, timeout=120)
    assert got.returncode == 0, got.stderr
    cache_file, cache_dir = got.stdout.split("\n")[:2]
    assert cache_dir == str(tmp_path / "usercache")
    assert cache_file == os.path.join(cache_dir, "sfc_analysis.json")
    assert not cache_file.startswith(os.path.join(HERE, "cache")), cache_file


def test_a_write_that_dies_midway_leaves_the_last_build_readable(
        monkeypatch, tmp_path):
    """The cache is replaced whole, never rewritten in place. Two overlay
    subprocesses can build in the same minute, and a reader landing on a
    file the writer had truncated got torn JSON, missed, and paid for a
    third build. A dump that fails halfway is the same moment frozen: the
    reader must still find the previous build, and no temporary is left."""
    monkeypatch.setattr(SA, "CACHE_FILE", str(tmp_path / "sfc.json"))
    good = {"fronts": [{"kind": "cold", "pts": [[0, 40], [5, 42]]}],
            "built_with": {"storms": True, "model": True}}
    SA._keep(good)
    assert SA._cached(600) == good

    class _Unserializable:
        pass

    # json.dump streams: the opening of the object is written before it
    # reaches the value it cannot encode
    SA._keep({"fronts": [{"kind": "cold"}, _Unserializable()]})
    assert SA._cached(600) == good, \
        "a failed write destroyed the build a reader was about to use"
    assert os.listdir(tmp_path) == ["sfc.json"], os.listdir(tmp_path)


def test_a_build_is_reused_only_by_a_caller_that_asked_for_the_same_layers(
        monkeypatch, tmp_path):
    """One cache file serves every caller. A `--no-detector` run must not
    strip the app's GFS fronts and belts for twenty minutes, and a caller
    that said no to the detector must not be handed its output."""
    calls = []

    def fake(wmo, timeout=20):
        calls.append(wmo)
        return ({"ASUS02": (CODSUS_02, _issued(CODSUS_02))}
                .get(wmo, (None, None)))

    fields = []
    monkeypatch.setattr(SA, "products", _as_products(fake))
    monkeypatch.setattr(SA, "_gfs_fields",
                        lambda **k: fields.append(1) or _front_mesh())
    monkeypatch.setattr(SA, "CACHE_FILE", str(tmp_path / "sfc.json"))

    bare = SA.analysis(want_storms=False, want_model=False)
    assert fields == [] and not any(f.get("src") == "gfs"
                                    for f in bare["fronts"])
    # the app's own call, inside the twenty minutes: a different ask
    full = SA.analysis(want_storms=False)
    assert fields == [1], "the hand-analysis-only build was served to the app"
    assert any(f.get("src") == "gfs" for f in full["fronts"])
    # ...and the reverse
    calls.clear()
    again = SA.analysis(want_storms=False, want_model=False)
    assert calls, "a caller that said no to the detector got its output"
    assert not any(f.get("src") == "gfs" for f in again["fronts"])
    # the same ask twice is still one build
    calls.clear()
    SA.analysis(want_storms=False, want_model=False)
    assert calls == []


def test_the_bundle_carries_the_layer_and_a_failure_is_a_dead_switch(
        monkeypatch):
    import fb_globe_overlays as GO
    assert "sfc" in GO.WANTS
    monkeypatch.setattr(SA, "analysis",
                        lambda **k: (_ for _ in ()).throw(RuntimeError("x")))
    got = GO.bundle(want=("sfc",))
    assert got["sfc"] is None, "a failed fetch is a dead switch, not a gap"


# ---------------------------------------------------------------------------
# The viewer, censused under node
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """A plain mesoanalysis page -- one global wind tile, no storms."""
    import matplotlib
    matplotlib.use("Agg")
    import numpy as np
    import fb_meso_web
    lon = np.arange(-180, 180, 4.0)
    lat = np.arange(-80, 80, 4.0)
    gx, gy = np.meshgrid(lon, lat)
    u = 20 + 30 * np.cos(np.radians(gy * 2))
    t = fb_meso_web.tile(gx, gy, u, np.zeros_like(u), name="Global",
                         source="fixture", step_deg=4.0)
    out = tmp_path_factory.mktemp("sfc")
    return fb_meso_web.emit(str(out), "sfc", [t],
                            meta={"title": "Surface fixture",
                                  "source": "fixture", "valid": "09 Sep 06Z"})


def _wire():
    """The bundle the viewer tests drive, built by the real parsers off the
    real fixtures -- so a parse that changes shape breaks the drawing tests
    too, instead of leaving them agreeing with a hand-written stub."""
    coded = SA.parse_codsus(CODSUS_02, _issued(CODSUS_02))
    waves = (SA.parse_waves(TWD_ATL, "atlantic")
             + SA.parse_waves(TWD_EPAC, "epac"))
    belts = (SA.parse_itcz(TWD_ATL, "atlantic")
             + SA.parse_itcz(TWD_EPAC, "epac"))
    # ...plus the detector's half, which the viewer has to draw and label
    # apart from TAFB's. Two runs because the Pacific belt crosses the
    # dateline and the wire cuts it there (see _wrap_runs).
    belts = belts + [
        {"kind": "itcz", "src": "gfs", "basin": "west pacific",
         "pts": [[140.0, 9.0], [160.0, 10.5], [179.9, 11.0]]},
        {"kind": "itcz", "src": "gfs", "basin": "west pacific",
         "pts": [[-179.9, 11.0], [-160.0, 9.5], [-141.0, 7.0]]},
    ]
    # ...and one DETECTED front, forecast_maps' reading of the GFS over a
    # basin no desk analyzes -- the viewer has to draw it apart from the
    # analysts' (hollow pips), name it apart, and fold it under its rung.
    fronts = coded["fronts"] + [
        {"kind": "cold", "src": "gfs", "basin": "south pacific",
         "pts": [[-150.0, -45.0], [-146.0, -43.0], [-142.0, -41.0],
                 [-138.0, -39.5]]}]
    return {"fronts": fronts, "centers": coded["centers"],
            "waves": waves, "itcz": belts,
            "storms": [{"id": "AL072026", "name": "GABRIELLE", "lon": -52.0,
                        "lat": 21.0, "vmax": 95, "mslp": 962, "cls": "HU",
                        "invest": False, "sym": "hu"}],
            "sym": {"hu": "AAAA", "ts": "BBBB", "td": "CCCC"},
            "valid": "06Z 9 Sep", "valid_fill": "", "tafb": "06Z 9 Sep",
            "model": "06Z 9 Sep", "source": "fixture",
            "colors": {"front": dict(SA.FRONT_COLORS),
                       "stnry_alt": SA.STNRY_ALT,
                       "center": dict(SA.CENTER_COLORS),
                       "wave": SA.WAVE_COLOR, "itcz": SA.ITCZ_COLOR,
                       "itcz_dash": list(SA.ITCZ_DASHES)}}


@pytest.fixture(scope="module")
def stamped(tmp_path_factory):
    """A page whose PAYLOAD already carries H/L centres of its own -- what
    the Surface Analysis globe ships (fb_meso_global._pressure_centers on
    the MSLP blend). The double-stamp tests need both stamp paths in one
    frame, which the plain fixture has only one of."""
    import matplotlib
    matplotlib.use("Agg")
    import numpy as np
    import fb_meso_web
    lon = np.arange(-180, 180, 4.0)
    lat = np.arange(-80, 80, 4.0)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, 20.0)
    t = fb_meso_web.tile(
        gx, gy, u, np.zeros_like(u), name="Global", source="fixture",
        step_deg=4.0,
        # one right on top of the fixture's storm, one well clear of it,
        # and a HIGH on top of it too -- a ridge beside a storm is a
        # different feature and has to survive
        centers=[{"k": "L", "lon": -52.4, "lat": 21.3, "mb": 1004},
                 {"k": "L", "lon": -30.0, "lat": 45.0, "mb": 992},
                 {"k": "H", "lon": -52.0, "lat": 21.0, "mb": 1024}])
    out = tmp_path_factory.mktemp("sfcstamp")
    return fb_meso_web.emit(str(out), "sfcstamp", [t],
                            meta={"title": "Stamp fixture",
                                  "source": "fixture", "valid": "09 Sep 06Z"})


def _run(page, script, width=1280, height=800):
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      var self = this;
      this.onload = null; this.onerror = null;
      this.width = 64; this.height = 64;
      Object.defineProperty(this, 'src', {set: function () {
        if (self.onload) self.onload();
      }});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    const SFC = %s;
    function reset() { r.el('cv')._ctx.ops.length = 0; }
    function ops() { return r.ops('cv'); }
    function strokes(color) {
      return ops().filter(o => o.op === 'stroke' && o.stroke === color).length;
    }
    function fills(color) {
      return ops().filter(o => o.op === 'fill' && o.fill === color).length;
    }
    function texts() {
      return ops().filter(o => o.op === 'fillText').map(o => String(o.args[0]));
    }
    function rack() {
      var m = r.el('lay').innerHTML.match(/data-k="([a-z0-9]+)"/g) || [];
      return m.map(x => x.slice(8, -1));
    }
    function on(keys) { keys.forEach(k => r.window.FB_LAYER(k, true)); }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(page)), width, height,
           json.dumps(_wire()), script)
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_rack_grows_five_rows_off_one_fetch(page):
    """One question at the panel's altitude, five at the map's: a reader who
    wants the tropical waves without a hemisphere of fronts unticks four."""
    got = _run(page, """
      const before = rack();
      r.window.FB_OVERLAY({sfc: SFC});
      console.log(JSON.stringify({before: before, after: rack(),
                                  state: r.window.FB_OVERLAY_STATE()}));
    """)
    assert "fronts" not in got["before"]
    assert got["after"][-5:] == ["fronts", "hl", "waves", "itcz", "tcsym"]
    assert got["state"]["sfc"] == "06Z 9 Sep"


def test_a_dead_analysis_feed_gets_a_dead_row_not_a_missing_one(page):
    """'TAFB analyzed no waves today' and 'the fetch died' are different
    facts, and the reader has to be able to tell them apart."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: null});
      var m = r.el('lay').innerHTML.match(
                /class="dead"[^>]*data-k="([a-z]+)"/g) || [];
      console.log(JSON.stringify({dead: m.map(x => x.match(
                    /data-k="([a-z]+)"/)[1]),
                  state: r.window.FB_OVERLAY_STATE()}));
    """)
    assert set(got["dead"]) >= {"fronts", "hl", "waves", "itcz", "tcsym"}
    assert got["state"]["sfc"] == "dead"


def test_the_fronts_draw_in_the_charts_colours_and_stop_when_switched_off(
        page):
    """Blue cold, red warm, purple occluded, orange dashed trough -- and the
    pips are FILLED, which is the whole difference between a front and a
    line the same colour."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['fronts']);
      reset(); r.window.FB_BENCH(1);
      const lit = {blue: strokes('#0000FF'), red: strokes('#FF0000'),
                   purple: strokes('#800080'), trof: strokes('#FF8C00'),
                   pips: fills('#0000FF') + fills('#FF0000')
                         + fills('#800080')};
      r.window.FB_LAYER('fronts', false);
      reset(); r.window.FB_BENCH(1);
      console.log(JSON.stringify({lit: lit,
        off: strokes('#0000FF') + strokes('#FF0000') + strokes('#800080')
             + strokes('#FF8C00')}));
    """)
    assert got["lit"]["blue"] and got["lit"]["red"]
    assert got["lit"]["purple"] and got["lit"]["trof"]
    assert got["lit"]["pips"] > 10, "the fronts came out as plain lines"
    assert got["off"] == 0, "a switched-off layer is still on the map"


def test_a_wave_with_an_unstated_end_is_drawn_faded_over_that_run(page):
    """The wave is really there and the desk really did not say where it
    stops. A solid terminus would claim something nobody wrote."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['waves']);
      reset(); r.window.FB_BENCH(1);
      console.log(JSON.stringify({
        solid: strokes('#FFE300'),
        faded: ops().filter(o => o.op === 'stroke' &&
                 /255,\\s*227,\\s*0/.test(String(o.stroke))).length,
        labels: texts().filter(t => t === 'TROPICAL WAVE').length}));
    """)
    assert got["faded"], "an open-ended wave drew solid to a latitude nobody set"
    assert got["solid"], "the stated run of an open wave never drew"
    assert got["labels"] >= 3


def test_an_end_that_runs_to_the_domain_edge_fades_over_all_of_it(page):
    """"north of 03N" names no top, so the desk's domain edge is only where
    the drawing has to stop. Solid to two degrees short of it claimed 26
    degrees of axis nobody wrote. The whole stretch fades now, from full
    strength at the stated end; an end the desk handed to a place keeps the
    short fade, and nothing about a closed wave changes."""
    got = _run(page, """
      function wave(w) {
        var S = JSON.parse(JSON.stringify(SFC));
        S.waves = [w];
        r.window.FB_OVERLAY({sfc: S});
        on(['waves']);
        reset(); r.window.FB_BENCH(1);
        var yel = ops().filter(o => o.op === 'stroke' &&
          (o.stroke === '#FFE300' || /255,\\s*227,\\s*0/.test(String(o.stroke))));
        var alphas = {};
        yel.forEach(o => {
          var m = /,\\s*([0-9.]+)\\)$/.exec(String(o.stroke));
          alphas[m ? (+m[1]).toFixed(3) : 'solid'] = 1;
        });
        return Object.keys(alphas).sort();
      }
      console.log(JSON.stringify({
        edge: wave({lon: -30, lat0: 3, lat1: 31, open: 'n', edge: 'n',
                    basin: 'atlantic', text: ''}),
        place: wave({lon: -30, lat0: 3, lat1: 15, open: 'n',
                     basin: 'atlantic', text: ''}),
        closed: wave({lon: -30, lat0: 3, lat1: 15, basin: 'atlantic',
                      text: ''})}));
    """)
    assert "solid" not in got["edge"], \
        "an axis whose top nobody wrote still drew a solid run: %r" % got
    assert len([a for a in got["edge"] if a != "0.450"]) >= 6, got
    assert got["place"] == ["0.450", "solid"], got
    assert got["closed"] == ["solid"], got


def test_the_belt_wears_the_wmo_dash_and_says_which_half_it_is(page):
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['itcz']);
      reset(); r.window.FB_BENCH(1);
      const dash = ops().filter(o => o.op === 'setLineDash' &&
                     (o.args[0] || []).length === 6).length;
      console.log(JSON.stringify({dash: dash, rose: strokes('#FF2E9A'),
                                  labels: texts().filter(
                                    t => /ITCZ|MONSOON/.test(t))}));
    """)
    assert got["dash"] and got["rose"]
    assert "ITCZ" in got["labels"] and "MONSOON TROUGH" in got["labels"]


def test_the_detected_belt_is_drawn_and_named_apart_from_the_desks(page):
    """Same feature, same colour, same WMO dash -- and a thinner line with
    "(GFS)" on it, because a diagnosis is a weaker claim than an analysis
    and the map has to let the reader see which one they are reading."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['itcz']);
      reset(); r.window.FB_BENCH(1);
      const lab = texts().filter(t => /ITCZ|MONSOON/.test(t));
      const rose = ops().filter(o => o.op === 'stroke' &&
                     o.stroke === '#FF2E9A').map(o => o.lw);
      console.log(JSON.stringify({labels: lab, widths: rose}));
    """)
    assert "ITCZ (GFS)" in got["labels"], got["labels"]
    assert "ITCZ" in got["labels"] and "MONSOON TROUGH" in got["labels"]
    # the detected runs stroke thinner than the analyzed ones
    assert len(set(got["widths"])) == 2, got["widths"]


def test_the_detected_half_can_be_switched_off_under_the_belt(page):
    """One layer, one setting inside it -- the SPC outlook's day-rung rule.
    A reader who wants only what a forecaster drew unticks the rung and the
    analyzed runs stay."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['itcz']);
      const withDet = rack();
      reset(); r.window.FB_BENCH(1);
      const bothLabels = texts().filter(t => /ITCZ|MONSOON/.test(t));
      r.window.FB_LAYER('itczgfs', false);
      reset(); r.window.FB_BENCH(1);
      const handLabels = texts().filter(t => /ITCZ|MONSOON/.test(t));
      r.window.FB_LAYER('itcz', false);
      console.log(JSON.stringify({rack: withDet, both: bothLabels,
                                  hand: handLabels, folded: rack()}));
    """)
    assert "itczgfs" in got["rack"], got["rack"]
    assert "ITCZ (GFS)" in got["both"]
    assert "ITCZ (GFS)" not in got["hand"], "the detector kept drawing"
    assert "MONSOON TROUGH" in got["hand"], "the analysis went with it"
    assert "itczgfs" not in got["folded"], \
        "the rung stayed open under a switched-off belt"


def _fitted_run():
    """One analyzed run as the builder now ships it: the desk's stated
    positions in `anchors`, and `pts` the same belt drawn between them at the
    field's resolution -- bowed two degrees north at the middle of each leg,
    which is the detail a ruled line throws away."""
    import numpy as np
    anchors = [[-17.0, 20.0], [-32.0, 10.0], [-51.0, 9.0]]
    xs = np.array([p[0] for p in anchors])
    ys = np.array([p[1] for p in anchors])
    arc = np.r_[0.0, np.cumsum(np.hypot(np.diff(xs), np.diff(ys)))]
    ss = np.arange(0.0, arc[-1] + 0.25, 0.25)
    k = np.clip(np.searchsorted(arc, ss, side="right") - 1, 0, len(arc) - 2)
    t = np.clip((ss - arc[k]) / (arc[k + 1] - arc[k]), 0.0, 1.0)
    pts = [[round(float(x), 2), round(float(y + 2.0 * np.sin(np.pi * b)), 2)]
           for x, y, b in zip(np.interp(ss, arc, xs),
                              np.interp(ss, arc, ys), t)]
    return {"kind": "monsoon", "src": "tafb", "basin": "atlantic",
            "fit": "gfs", "anchors": anchors, "pts": pts}


def test_the_analyzed_belt_is_drawn_between_the_points_the_desk_gave(page):
    """A bulletin gives the belt as three coordinates because teletype
    cannot carry a curve. Under the GFS rung the globe draws the line the
    field says runs between them; without it, the three coordinates and the
    ruled lines between them -- the literal claim, and nothing added."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: Object.assign({}, SFC,
        {itcz: [%s], fronts: [], waves: [], storms: []})});
      on(['itcz']);
      function belt() {
        var v = 0, run = 0, o = ops();
        for (var i = 0; i < o.length; i++) {
          if (o[i].op === 'beginPath') run = 0;
          else if (o[i].op === 'lineTo') run++;
          else if (o[i].op === 'stroke' && o[i].stroke === '#FF2E9A') v += run;
        }
        return v;
      }
      reset(); r.window.FB_BENCH(1);
      const fit = {verts: belt(), rack: rack(),
                   at: r.window.FB_SFC_AT(-24.5, 16.6),
                   named: texts().filter(t => /MONSOON/.test(t)).length};
      r.window.FB_LAYER('itczgfs', false);
      reset(); r.window.FB_BENCH(1);
      const bare = {verts: belt(), at: r.window.FB_SFC_AT(-24.5, 16.6),
                    named: texts().filter(t => /MONSOON/.test(t)).length};
      console.log(JSON.stringify({fit: fit, bare: bare}));
    """ % json.dumps(_fitted_run()))
    assert got["fit"]["verts"] > 100, got["fit"]["verts"]
    assert got["bare"]["verts"] == 2, "the bare analysis is its own points"
    assert got["fit"]["named"] == 1 and got["bare"]["named"] == 1
    # the rung is the fit's switch too, so it opens with no detector at all
    assert "itczgfs" in got["fit"]["rack"]
    assert got["fit"]["at"] == ("Monsoon trough (TAFB)  \u00b7  drawn between "
                               "its stated positions on GFS 850 hPa")
    assert got["bare"]["at"] == "Monsoon trough (TAFB)"


def test_the_hover_says_which_line_it_is(page):
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['itcz']);
      console.log(JSON.stringify({
        desk: r.window.FB_SFC_AT(-42, 9.5),
        model: r.window.FB_SFC_AT(160, 10.5)}));
    """)
    assert got["desk"] == "ITCZ (TAFB)"
    assert "GFS 850 hPa" in got["model"] and "not analyzed" in got["model"]


def test_guam_s_trough_is_named_for_its_desk_and_dated_by_its_own_clock(page):
    """Guam's line says whose it is under the cursor and on the rack, and
    its hour goes on the key line beside TAFB's -- Guam writes once a day,
    so its trough can be most of a day older than the rest of the analysis.
    A Guam hour with no Guam line on the map is not claimed."""
    (g,) = SA.draw_on_field(SA.parse_guam(TWD_GUAM_POS),
                            _wp_detected(lat=13.5), None)
    got = _run(page, """
      const G = %s;
      r.window.FB_OVERLAY({sfc: Object.assign({}, SFC, {guam: "00Z 27 Sep"})});
      on(['itcz']);
      const bare = r.el('keys').innerHTML;
      r.window.FB_OVERLAY({sfc: Object.assign({}, SFC, {
        guam: "00Z 27 Sep", itcz: SFC.itcz.concat([G])})});
      console.log(JSON.stringify({
        bare: bare, keys: r.el('keys').innerHTML,
        hover: r.window.FB_SFC_AT(145.0, 13.5),
        rack: r.el('lay').textContent || r.el('lay').innerHTML}));
    """ % json.dumps(g))
    assert got["hover"].startswith("Monsoon trough (WFO Guam)"), got["hover"]
    assert "WFO Guam 00Z 27 Sep" in got["keys"] and "TAFB" in got["keys"]
    assert "WFO Guam" not in got["bare"]
    assert "Guam" in got["rack"], got["rack"]


def test_the_key_line_names_the_models_hour_only_where_the_model_draws(page):
    """The model's hour belongs on the key line only while a DETECTED line
    is on the map. Two rungs can put one there -- the belt's and the
    fronts' -- so this drives the belt's with the fronts' held off, and the
    stamp has to come and go with it alone."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['fronts']);
      r.window.FB_LAYER('frontsgfs', false);
      const fronts = r.el('keys').innerHTML;
      on(['itcz']);
      const belt = r.el('keys').innerHTML;
      r.window.FB_LAYER('itczgfs', false);
      console.log(JSON.stringify({fronts: fronts, belt: belt,
                                  hand: r.el('keys').innerHTML}));
    """)
    assert "GFS 850 hPa" not in got["fronts"]
    assert "GFS 850 hPa 06Z 9 Sep" in got["belt"]
    assert "GFS 850 hPa" not in got["hand"]


def test_a_detected_front_is_drawn_hollow_and_named_as_the_models(page):
    """Same colours, same pips, HOLLOW: the classic weak-claim symbol, and
    the one distinction that survives every zoom. The hover says which
    model drew it, and the rung under Fronts takes it off alone."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['fronts']);
      reset(); r.window.FB_BENCH(1);
      const hollow = fills('rgba(8,11,16,.55)');
      const solid = fills('#0000FF');
      const rackOn = rack();
      const named = r.window.FB_SFC_AT(-146.0, -43.0);
      r.window.FB_LAYER('frontsgfs', false);
      reset(); r.window.FB_BENCH(1);
      const hollowOff = fills('rgba(8,11,16,.55)');
      const namedOff = r.window.FB_SFC_AT(-146.0, -43.0);
      const solidOff = fills('#0000FF');
      r.window.FB_LAYER('fronts', false);
      console.log(JSON.stringify({hollow: hollow, solid: solid, rack: rackOn,
                                  named: named, hollowOff: hollowOff,
                                  namedOff: namedOff, solidOff: solidOff,
                                  folded: rack()}));
    """)
    assert got["hollow"] > 0, "the detected front's pips were filled solid"
    assert got["solid"] > 0, "the analysts' cold fronts lost their pips"
    assert "frontsgfs" in got["rack"]
    assert got["named"] == "Cold front  \u00b7  GFS 850 hPa detector, not analyzed"
    assert got["hollowOff"] == 0, "the rung did not take the detector off"
    assert got["namedOff"] is None
    assert got["solidOff"] > 0, "the rung took the analysts' fronts with it"
    assert "frontsgfs" not in got["folded"], \
        "the rung stayed open under a switched-off Fronts"


def test_the_detected_fronts_put_the_models_hour_on_the_key_line(page):
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['fronts']);
      const withDet = r.el('keys').innerHTML;
      r.window.FB_LAYER('frontsgfs', false);
      console.log(JSON.stringify({withDet: withDet,
                                  hand: r.el('keys').innerHTML}));
    """)
    assert "GFS 850 hPa 06Z 9 Sep" in got["withDet"]
    assert "GFS 850 hPa" not in got["hand"]


def test_the_key_line_and_the_hover_carry_the_filled_in_hour(page):
    """A 09Z build over a 06Z-filled Atlantic has two analysis hours on it,
    and the map says both: the key line names the second, and hovering a
    filled-in front names its own."""
    got = _run(page, """
      const wire = JSON.parse(JSON.stringify(SFC));
      wire.valid = '09Z 9 Sep'; wire.valid_fill = '06Z 9 Sep';
      wire.fronts.push({kind: 'cold', at: '06Z 9 Sep',
                        pts: [[-30.0, 40.0], [-28.0, 42.0], [-26.0, 44.0]]});
      r.window.FB_OVERLAY({sfc: wire});
      on(['fronts']);
      console.log(JSON.stringify({keys: r.el('keys').innerHTML,
                                  filled: r.window.FB_SFC_AT(-28.0, 42.0),
                                  own: r.window.FB_SFC_AT(-88.6, 50.8)}));
    """)
    assert "surface analysis 09Z 9 Sep (06Z 9 Sep beyond)" in got["keys"]
    assert got["filled"] == "Cold front  \u00b7  06Z 9 Sep"
    assert got["own"] == "Cold front"


def test_a_bundle_built_before_the_detector_is_read_as_the_desks(page):
    """A run with no `src` came off a wire that predates this, and it is
    TAFB's. The twenty-minute cache means one really can arrive."""
    got = _run(page, """
      const old = JSON.parse(JSON.stringify(SFC));
      old.itcz = old.itcz.filter(z => z.src !== 'gfs')
                         .map(function (z) { delete z.src; return z; });
      r.window.FB_OVERLAY({sfc: old});
      on(['itcz']);
      r.window.FB_LAYER('itczgfs', false);
      reset(); r.window.FB_BENCH(1);
      console.log(JSON.stringify({labels: texts().filter(
        t => /ITCZ|MONSOON/.test(t))}));
    """)
    assert "MONSOON TROUGH" in got["labels"], \
        "an unlabelled run was taken for the detector's and hidden"


def test_the_centres_stamp_blue_h_and_red_l(page):
    """The letter IS the centre, so its colour is the claim: a red H would
    read as a low to anyone who has ever opened a surface chart."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['hl']);
      reset(); r.window.FB_BENCH(1);
      function letter(ch) {
        return ops().filter(o => o.op === 'fillText' && o.args[0] === ch)
                    .map(o => String(o.fill));
      }
      console.log(JSON.stringify({H: letter('H'), L: letter('L')}));
    """)
    assert got["H"] and set(got["H"]) == {"#0000FF"}
    assert got["L"] and set(got["L"]) == {"#FF0000"}


def test_a_live_storm_blits_the_products_own_symbol(page):
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['tcsym']);
      reset(); r.window.FB_BENCH(1);
      console.log(JSON.stringify({
        images: ops().filter(o => o.op === 'drawImage').length,
        named: texts().filter(t => /^GABRIELLE/.test(t))}));
    """)
    # the label carries NHC's own central pressure, because the L stamps
    # that used to carry a number here are suppressed under the glyph
    assert got["images"] >= 1
    assert got["named"] == ["GABRIELLE  \u00b7  962 mb"], got["named"]


def test_a_tropical_low_is_stamped_once_and_the_symbol_is_the_mark(stamped):
    """The payload stamps a red L from the MSLP field, the coded bulletin
    stamps another from the analysis, and NHC's glyph marks the same
    system -- three marks and two pressures for one storm. The glyph wins;
    a HIGH beside the storm is a different feature and stays."""
    got = _run(stamped, """
      const wire = JSON.parse(JSON.stringify(SFC));
      // a coded low right under the fixture's storm, and one well clear
      wire.centers = [{kind: 'L', lon: -51.8, lat: 20.7, mb: 1002},
                      {kind: 'L', lon: -30.0, lat: 45.0, mb: 992}];
      r.window.FB_OVERLAY({sfc: wire});
      on(['hl', 'tcsym']);
      reset(); r.window.FB_BENCH(1);
      function letters(ch) {
        return ops().filter(o => o.op === 'fillText' && o.args[0] === ch)
                    .length;
      }
      const withSym = {L: letters('L'), H: letters('H'),
                       name: texts().filter(t => /GABRIELLE/.test(t))};
      r.window.FB_LAYER('tcsym', false);
      reset(); r.window.FB_BENCH(1);
      console.log(JSON.stringify({withSym: withSym,
                                  noSym: {L: letters('L'),
                                          H: letters('H')}}));
    """)
    # away from the storm: one payload L + one coded L, both still drawn
    assert got["withSym"]["L"] == 2, got["withSym"]
    # ...and the two that sat on the storm are gone, while the high stays
    assert got["noSym"]["L"] == 4, got["noSym"]
    assert got["withSym"]["H"] == got["noSym"]["H"] == 1
    # the number the letters carried is not lost
    assert got["withSym"]["name"] == ["GABRIELLE  ·  962 mb"], \
        got["withSym"]["name"]


def test_a_low_nowhere_near_a_storm_is_untouched(stamped):
    """The suppression is two degrees, not a basin: an analyzed low four
    and a half degrees from a storm is a different low and keeps its
    stamp. Counted by the COLOUR of the letter -- the coded centres wear
    the chart's #FF0000 and the payload's field-derived ones their own
    #ff5252, so the two stamp paths can be told apart in one census."""
    got = _run(stamped, """
      function codedL() {
        return ops().filter(o => o.op === 'fillText' && o.args[0] === 'L'
                            && String(o.fill) === '#FF0000').length;
      }
      const near = JSON.parse(JSON.stringify(SFC));
      near.centers = [{kind: 'L', lon: -51.9, lat: 21.4, mb: 1002}];
      r.window.FB_OVERLAY({sfc: near});
      on(['hl', 'tcsym']);
      reset(); r.window.FB_BENCH(1);
      const onTop = codedL();
      const far = JSON.parse(JSON.stringify(SFC));
      far.centers = [{kind: 'L', lon: -52.0, lat: 25.5, mb: 1002}];
      r.window.FB_OVERLAY({sfc: far});
      on(['hl', 'tcsym']);
      reset(); r.window.FB_BENCH(1);
      console.log(JSON.stringify({onTop: onTop, clear: codedL()}));
    """)
    assert got["onTop"] == 0, "the low under the storm kept its letter"
    assert got["clear"] == 1, "a separate low four degrees away lost its"


def test_the_hover_names_what_the_analyst_drew(page):
    """A front is hovered by putting the cursor ON it -- distance to the
    line, not containment, because a line has no inside."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['fronts', 'waves', 'itcz', 'tcsym']);
      console.log(JSON.stringify({
        wave: r.window.FB_SFC_AT(-53, 10),
        belt: r.window.FB_SFC_AT(-42, 9.5),
        cold: r.window.FB_SFC_AT(-88.6, 50.8),
        storm: r.window.FB_SFC_AT(-52, 21),
        empty: r.window.FB_SFC_AT(70, -55)}));
    """)
    assert got["wave"].startswith("Tropical wave")
    assert "ITCZ" in got["belt"]
    assert got["cold"] == "Cold front"
    assert "GABRIELLE" in got["storm"] and "95 kt" in got["storm"]
    assert got["empty"] is None


def test_a_layer_that_is_off_is_not_hovered_either(page):
    """The readout answers for what is ON THE MAP. Naming a front nobody can
    see is the map claiming a line it did not draw."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      console.log(JSON.stringify({off: r.window.FB_SFC_AT(-88.6, 50.8)}));
    """)
    assert got["off"] is None


def test_the_key_line_carries_both_clocks(page):
    """The coded bulletin is 3-hourly and TAFB writes off the 6-hourly
    chart, so the fronts and the waves beside them are routinely different
    hours. A map that showed one time would invite dating the other by it."""
    got = _run(page, """
      r.window.FB_OVERLAY({sfc: SFC});
      on(['fronts']);
      const fronts = r.el('keys').innerHTML;
      on(['waves']);
      console.log(JSON.stringify({fronts: fronts,
                                  both: r.el('keys').innerHTML}));
    """)
    assert "surface analysis 06Z 9 Sep" in got["fronts"]
    assert "TAFB" not in got["fronts"], \
        "the waves were credited before they were switched on"
    assert "TAFB 06Z 9 Sep" in got["both"]


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------
def test_the_switch_opens_off_and_drives_five_viewer_layers():
    """A switch that starts on is a switch that fetches for someone who
    never asked -- and one gesture at the panel has to arm all five families
    on the map, or the reader ticks a box and nothing appears."""
    import fb_mapwin
    import fb_globe_overlays as GO
    assert fb_mapwin.MesoPanel.OVERLAY_LAYERS["sfc"] == (
        "fronts", "hl", "waves", "itcz", "tcsym")
    assert set(fb_mapwin.MesoPanel.OVERLAY_LAYERS) == set(GO.WANTS)

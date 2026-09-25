"""wx_text: the parsers behind the marine and aviation text tools.

NO NETWORK IN HERE. What these pin is the shape-reading, which is where this
kind of tool actually breaks: NDBC's ship page carries one <pre> block per hour
and a parser that grabs the first one silently drops two thirds of the reports,
and the buoy feeds use two different column orders for the same fields (PTDY
sits after VIS in realtime2 and before ATMP in latest_obs). Both of those are
wrong-answer bugs, not crashes, so they need fixtures rather than a live fetch.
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
import wx_text as T


# A trimmed copy of the real page: two hourly blocks, the header and units
# rows, a dashed rule, the trailing count line, and rows with missing fields.
SHIP_PAGE = """
<p class="obs-count">4 observations from 08/13/2026 0900 GMT to 08/13/2026 1012 GMT</p>
<pre class="wide-content"><span class="obshdr">SHIP    HOUR  LAT    LON WDIR  WSPD   GST  WVHT   DPD   PRES  PTDY  ATMP  WTMP  DEWP   VIS
 ID    (GMT)               &deg;T   m/s   m/s     m   sec     mb    mb    &deg;C    &deg;C    &deg;C    km
-------------------------------------------------------------------------------</span>
<span>SHIP     10  50.5 -129.8  300   8.8     -     -     - 1016.0  -0.3  13.9  16.3     -     -</span>
<span>WDC8912  10  31.2  -80.4  180  10.3  12.9   2.5     8 1015.2  +0.4  25.1  27.0  23.0    10</span>
2 ship observations reported for 1000 GMT
</pre>
<pre class="wide-content"><span class="obshdr">SHIP    HOUR  LAT    LON WDIR  WSPD   GST  WVHT   DPD   PRES  PTDY  ATMP  WTMP  DEWP   VIS
 ID    (GMT)               &deg;T   m/s   m/s     m   sec     mb    mb    &deg;C    &deg;C    &deg;C    km
-------------------------------------------------------------------------------</span>
<span>SHIP      9  30.9  -80.1  170   9.3     -     -     - 1015.9  +0.1  25.4     -     -     -</span>
<span>ELXY5     9 -33.9  151.2  250  15.4  18.0   3.1    10 1008.4  -1.2  14.0  17.5  11.0    20</span>
2 ship observations reported for 0900 GMT
</pre>
"""


def test_ship_parser_reads_every_hourly_block_not_just_the_first():
    """The bug this exists to prevent: NDBC posts one <pre> per hour, so a
    first-block-only parser loses most of the reports without erroring."""
    rows = T._parse_ship_obs(SHIP_PAGE)
    assert len(rows) == 4
    assert {r["hour"] for r in rows} == {9.0, 10.0}


def test_ship_parser_keeps_call_signs_and_anonymous_ships_apart():
    rows = T._parse_ship_obs(SHIP_PAGE)
    ids = [r["ship"] for r in rows]
    assert "SHIP" in ids and "WDC8912" in ids and "ELXY5" in ids


def test_ship_parser_maps_the_columns_to_the_right_fields():
    rows = T._parse_ship_obs(SHIP_PAGE)
    ship = next(r for r in rows if r["ship"] == "WDC8912")
    assert (ship["lat"], ship["lon"]) == (31.2, -80.4)
    assert ship["wdir"] == 180 and ship["wspd"] == 10.3
    assert ship["gst"] == 12.9 and ship["wvht"] == 2.5
    assert ship["pres"] == 1015.2 and ship["ptdy"] == 0.4
    assert ship["atmp"] == 25.1 and ship["wtmp"] == 27.0 and ship["dewp"] == 23.0


def test_ship_parser_reads_a_dash_as_missing_not_as_zero():
    """A calm-looking zero where the sensor simply did not report is the exact
    error that puts a fake 0-knot wind on a chart."""
    rows = T._parse_ship_obs(SHIP_PAGE)
    anon = next(r for r in rows if r["ship"] == "SHIP" and r["hour"] == 10)
    assert anon["gst"] is None and anon["wvht"] is None and anon["dewp"] is None
    assert anon["wspd"] == 8.8


def test_ship_parser_skips_the_header_units_and_count_lines():
    rows = T._parse_ship_obs(SHIP_PAGE)
    assert all(r["ship"] not in ("SHIP_ID", "ID", "-------") for r in rows)
    assert all(-90 <= r["lat"] <= 90 for r in rows)


def test_ship_parser_keeps_the_southern_hemisphere():
    rows = T._parse_ship_obs(SHIP_PAGE)
    syd = next(r for r in rows if r["ship"] == "ELXY5")
    assert syd["lat"] < 0 and syd["lon"] > 0


def test_ship_parser_returns_nothing_rather_than_guessing_on_junk():
    assert T._parse_ship_obs("<html><body>no pre blocks here</body></html>") == []


# latest_obs.txt: two comment rows then fixed columns. PTDY is column 16 here,
# BETWEEN pressure and air temperature — not where realtime2 puts it.
LATEST_OBS = """#STN       LAT      LON  YYYY MM DD hh mm WDIR WSPD   GST WVHT  DPD APD MWD   PRES  PTDY  ATMP  WTMP  DEWP  VIS   TIDE
#text      deg      deg   yr mo day hr mn degT  m/s   m/s   m   sec sec degT   hPa   hPa  degC  degC  degC  nmi     ft
41008    31.400  -80.866 2026 08 13 10 00 280   8.0  10.0   MM  MM   MM  MM 1014.3  +0.3  27.0    MM  25.4   MM     MM
44013    42.346  -70.651 2026 08 13 09 50 210   5.0   7.0  0.9   6   MM 200 1016.1  -0.2  21.0  19.4  18.0   MM     MM
"""


def test_latest_obs_columns_land_in_the_right_fields():
    rows = T._parse_latest_obs(LATEST_OBS)
    assert len(rows) == 2
    row = next(r for r in rows if r["stn"] == "41008")
    assert (row["lat"], row["lon"]) == (31.4, -80.866)
    assert row["wdir"] == 280 and row["wspd"] == 8.0 and row["gst"] == 10.0
    assert row["pres"] == 1014.3 and row["ptdy"] == 0.3
    assert row["atmp"] == 27.0 and row["dewp"] == 25.4
    assert row["wtmp"] is None, "MM must read as missing, not as a temperature"


def test_latest_obs_computes_an_age_from_the_stamp():
    rows = T._parse_latest_obs(LATEST_OBS)
    assert all(r["age_min"] is not None for r in rows)
    a = next(r for r in rows if r["stn"] == "41008")
    b = next(r for r in rows if r["stn"] == "44013")
    assert b["age_min"] > a["age_min"], "the older report must read as older"


def test_latest_obs_ignores_comment_rows_and_short_lines():
    assert T._parse_latest_obs("#header only\n\n41008 1 2\n") == []


# --- PIREP decode ---------------------------------------------------------
def test_pirep_decode_expands_the_fields_people_squint_at():
    line = ("ASE UA /OV DBL099045/TM 1016/FL235/TP B763/SK BKN/TB LGT/IC NEG"
            "/RM DURD. ZDVWC-26")
    out = T._decode_pirep(line)
    assert "FL235" in out and "23,500 ft" in out
    assert "B763" in out
    assert "turbulence light" in out
    assert "icing none" in out
    assert "sky broken" in out


def test_pirep_decode_says_nothing_about_fields_that_are_not_there():
    out = T._decode_pirep("DEN UA /OV RY35R/TM 0946/FL070/TP B763")
    assert "FL070" in out and "B763" in out
    assert "turbulence" not in out and "icing" not in out


def test_pirep_decode_is_silent_on_a_line_it_cannot_read():
    assert T._decode_pirep("this is not a pirep") == ""


# --- small shared helpers -------------------------------------------------
def test_age_reads_in_the_unit_that_suits_the_number():
    assert T._age_str(45) == "45 min"
    assert T._age_str(180) == "3.0 h"
    assert "d" in T._age_str(60 * 50)
    assert T._age_str(None) == "—"


def test_missing_values_are_none_and_real_zeros_survive():
    assert T._num("MM") is None and T._num("-") is None and T._num("") is None
    assert T._num("0.0") == 0.0
    assert T._num("not a number") is None


def test_the_product_menu_is_pils_with_explanations():
    codes = [c for c, _ in T.PRODUCT_TYPES]
    assert "AFD" in codes and "HSF" in codes and "TCD" in codes
    assert all(len(c) == 3 and c.isupper() for c in codes)
    assert all(blurb for _c, blurb in T.PRODUCT_TYPES)
    assert set(T.MARINE_TYPES) <= set(codes)

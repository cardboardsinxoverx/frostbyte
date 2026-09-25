"""The remarks group of a METAR, read into rows.

WHAT THIS IS FOR. The tail of a surface observation is where the decisive
numbers live -- the three-hour pressure tendency, the peak wind, the precise
temperature, what has fallen since 12Z, which sensor is out -- and none of
it survives into a plotted station model. It is also the least legible text
in American weather: `58009` and `T02440217` are unreadable at a glance and
completely determined once you know the code tables.

So the rule these tests hold to is: expand what is OPAQUE, label what is
merely TERSE, and NEVER drop a token silently. A decoder sitting underneath
a verbatim product must not be able to imply the remarks held less than they
did, so anything without a handler comes back under "not decoded" where a
reader can see the gap.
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
import fb_metar_rmk as R


def _d(remarks):
    """Decode a bare remarks string as though it followed RMK."""
    return dict(R.decode("METAR KXYZ 041155Z 00000KT 10SM CLR 20/10 A3000 "
                         "RMK " + remarks))


# ---------------------------------------------------------------------------
# finding the remarks at all
# ---------------------------------------------------------------------------
def test_a_report_with_no_remarks_decodes_to_nothing():
    """Not to a guess. A bare tail is an altimeter setting, not remarks."""
    assert R.decode("METAR KLZU 041056Z 00000KT 10SM CLR 22/ A3007") == []
    assert R.decode("") == []


def test_only_the_current_report_is_read():
    """A column of reports arrives as one blob; the rows under a report must
    describe THAT report."""
    rows = dict(R.decode("METAR KATL 041152Z 18003KT A3005 RMK SLP162\n"
                         "METAR KATL 041052Z 18003KT A3004 RMK SLP159"))
    assert rows["sea level pressure"] == "1016.2 mb"


def test_the_segment_can_be_handed_over_on_its_own():
    rows = dict(R.decode("RMK AO2 SLP163"))
    assert rows["sea level pressure"] == "1016.3 mb"


# ---------------------------------------------------------------------------
# the coded numeric groups -- the reason the module exists
# ---------------------------------------------------------------------------
def test_sea_level_pressure_picks_the_right_thousand():
    """SLPppp carries the last three digits only; 500 and up belongs to the
    900s. Getting this backwards moves a 996 mb low to 1096."""
    assert _d("SLP963")["sea level pressure"] == "996.3 mb"
    assert _d("SLP163")["sea level pressure"] == "1016.3 mb"
    assert _d("SLP002")["sea level pressure"] == "1000.2 mb"


def test_the_precise_temperature_group_carries_a_sign():
    rows = _d("T10281033")
    assert "-2.8 °C" in rows["temperature (to 0.1°)"]
    assert "-3.3 °C" in rows["dewpoint (to 0.1°)"]
    # Read in °F as well: the station model beside it is plotted in °F, and
    # a reader must not have to convert to compare the two.
    assert "27.0 °F" in rows["temperature (to 0.1°)"]


def test_a_report_with_no_dewpoint_reads_the_temperature_alone():
    rows = _d("T0222")
    assert "22.2 °C" in rows["temperature (to 0.1°)"]
    assert "dewpoint (to 0.1°)" not in rows


def test_the_pressure_tendency_gives_both_the_amount_and_the_shape():
    """5appp is the densest group in the report: `a` is the SHAPE of the
    three-hour change and the digits are its size. Either alone is half an
    answer -- 0.4 mb says nothing about a front, and "falling" says nothing
    about how hard."""
    rows = _d("58009")
    assert rows["3 h pressure change"] == "-0.9 mb"
    assert "falling faster" in rows["3 h tendency"]
    assert _d("52009")["3 h pressure change"] == "+0.9 mb"
    assert _d("54000")["3 h pressure change"] == "0.0 mb"
    assert "the same as 3 h ago" in _d("54000")["3 h tendency"]


def test_the_six_and_twenty_four_hour_extremes():
    assert "32.8 °C" in _d("10328")["6 h maximum"]
    assert "27.2 °C" in _d("20272")["6 h minimum"]
    rows = _d("400461006")
    assert "4.6 °C" in rows["24 h maximum"]
    assert "-0.6 °C" in rows["24 h minimum"]


def test_precipitation_groups_including_a_trace_and_an_unmeasured_one():
    assert _d("P0034")["precipitation this hour"] == "0.34 in"
    assert _d("P0000")["precipitation this hour"] == "a trace"
    assert _d("60112")["precipitation, 3 or 6 h"] == "1.12 in"
    assert _d("70012")["precipitation, 24 h"] == "0.12 in"
    # The gauge saying it could not measure is not the same as zero.
    assert "indeterminate" in _d("6////")["precipitation, 3 or 6 h"]


def test_the_snow_groups_are_read_in_their_own_units():
    """Depth on the ground is whole inches; the 93x groups are tenths."""
    assert _d("4/012")["snow on the ground"] == "12 in"
    assert _d("931006")["snowfall, 6 h"] == "0.6 in"
    assert _d("933012")["water in the snow on the ground"] == "1.2 in"


def test_the_snow_depth_group_is_not_mistaken_for_the_extremes_group():
    """Both start with 4. `4/012` is a depth and `400461006` is a pair of
    temperatures, and confusing them would report 12 inches of snow as 4.6
    degrees."""
    rows = _d("4/012 400461006")
    assert rows["snow on the ground"] == "12 in"
    assert "24 h maximum" in rows


def test_the_cloud_type_group():
    rows = _d("8/6//")
    assert "stratus" in rows["low cloud"]
    assert "middle cloud" not in rows and "high cloud" not in rows


def test_the_station_type_and_sunshine():
    assert "without" in _d("AO1")["station type"]
    assert "with a precipitation discriminator" in _d("AO2")["station type"]
    assert "123 minutes" in _d("98123")["sunshine"]


# ---------------------------------------------------------------------------
# the phrase groups
# ---------------------------------------------------------------------------
def test_the_peak_wind_and_the_wind_shift():
    assert _d("PK WND 29045/1532")["peak wind"] == "290° at 45 kt at 15:32Z"
    # A two-digit time group is minutes past the report's own hour.
    assert ":32" in _d("PK WND 29045/32")["peak wind"]
    rows = _d("WSHFT 1520 FROPA")
    assert "15:20Z" in rows["wind shift"]
    assert "frontal passage" in rows["wind shift"]


def test_precipitation_timing_keeps_each_kind_on_its_own_clock():
    """One token can carry several: rain and snow with different times is
    the whole point of the group."""
    said = _d("-RAB12E45SNB20")["timing"]
    assert "light rain began :12, ended :45" in said
    assert "snow began :20" in said


def test_a_bare_thunderstorm_is_a_thunderstorm_not_a_descriptor():
    """TS is both a descriptor and a phenomenon. Read as a descriptor with
    nothing after it, `TSB05` becomes a thunderstorm with an unnamed
    something in it."""
    assert _d("TSB05E30")["timing"] == "thunderstorm began :05, ended :30"
    assert "showery rain" in _d("SHRAB05E20")["timing"]


def test_lightning_is_expanded_with_its_frequency_and_bearing():
    said = _d("FRQ LTGICCG DSNT NE")["lightning"]
    assert "frequent" in said and "in-cloud" in said
    assert "cloud-to-ground" in said and "northeast" in said


def test_what_is_in_sight_carries_its_bearing_and_a_sector_reads_as_one():
    said = _d("TS OHD MOV E CB DSNT NE-SE")["in sight from the station"]
    assert "thunderstorm overhead moving east" in said
    assert "cumulonimbus distant northeast to southeast" in said


def test_a_cloud_with_nowhere_attached_is_not_swallowed():
    """CB on its own is not a location remark, and inventing a bearing for
    it would be worse than leaving it in plain sight."""
    assert "CB" in _d("CB SLP163")["not decoded"]


def test_the_terse_groups_are_labelled_rather_than_rewritten():
    """`013V017` is opaque; `1/2V2` is not. One gets spelled out, the other
    gets a label saying what it is."""
    assert _d("CIG 013V017")["variable ceiling"] == "1300 to 1700 ft"
    assert _d("VIS 1/2V2")["visibility (remark)"] == "1/2V2"
    assert _d("TWR VIS 2 1/2")["visibility from the tower"] == "2 1/2 SM"


def test_a_tower_visibility_does_not_eat_the_group_after_it():
    rows = _d("TWR VIS 2 SLP163")
    assert rows["visibility from the tower"] == "2 SM"
    assert rows["sea level pressure"] == "1016.3 mb"


def test_a_second_ceiling_needs_a_runway_to_be_one():
    assert _d("CIG 004 RWY35L")["ceiling elsewhere on the field"] == \
        "400 ft at RWY35L"
    # Without one, the digits are not a located ceiling and must not
    # silently consume whatever followed them.
    assert _d("CIG 004 SLP163")["sea level pressure"] == "1016.3 mb"


def test_the_sensor_flags_gather_into_one_row():
    said = _d("RVRNO PWINO FZRANO TSNO")["sensors"]
    for want in ("runway visual range", "present-weather", "freezing-rain",
                 "lightning detector"):
        assert want in said
    assert _d("$")["maintenance"]


def test_rapid_pressure_change_and_the_other_plain_flags():
    assert _d("PRESFR")["pressure"] == "falling rapidly"
    assert _d("PRESRR")["pressure"] == "rising rapidly"
    assert "not reaching the ground" in _d("VIRGA")["virga"]
    assert _d("SNINCR 2/10")["snow increasing rapidly"] == \
        "up 2 in in the past hour; 10 in on the ground"
    assert _d("GR 1 3/4")["hailstone size"] == "1 3/4 in across"


def test_the_layer_remark_reads_each_deck_and_its_eighths():
    """Canadian and Mexican stations append what each LAYER holds, which is
    the one thing a sky condition group cannot say -- BKN030 is cumulative
    coverage, `SC1CI7` is one eighth of stratocumulus under seven of
    cirrus."""
    said = _d("SC1CI7")["cloud layers"]
    assert "stratocumulus 1/8" in said and "cirrus 7/8" in said
    assert "altocumulus, a trace" in _d("AC TR")["cloud layers"]
    assert "fog 2/8" in _d("FG2ST5SC1")["cloud layers"]


def test_the_nato_colour_state():
    """A military field states the ceiling-and-visibility pair a pilot is
    cleared against; the word alone means nothing without the pair."""
    assert "2500 ft" in _d("BLU")["colour state"]
    assert "8 km" in _d("BLU")["colour state"]
    assert "better than blue" in _d("BLU+")["colour state"]
    assert "below amber" in _d("RED")["colour state"]
    assert "closed" in _d("BLACKBLU")["colour state"]


def test_density_altitude():
    assert _d("DENSITY ALT 8300FT")["density altitude"] == "8300 ft"


def test_a_group_the_station_could_not_supply_or_only_estimated():
    """VIS heads a group of its own, so 'VIS MISG' must not be read as a
    visibility whose value is the word MISG."""
    assert _d("VIS MISG CLD MISG")["not supplied"] == "visibility; cloud"
    assert _d("WIND EST")["estimated"] == "wind"
    assert "visibility (remark)" not in _d("VIS MISG")


def test_an_obscuring_layer_in_the_remarks():
    assert _d("FG FEW000")["obscuring layer"] == \
        "a few-eighths layer at the surface"
    assert "1500 ft" in _d("BKN015")["obscuring layer"]


def test_a_tendency_the_barograph_could_not_give():
    assert "not available" in _d("5////")["3 h tendency"]
    assert "3 h pressure change" not in _d("5////")


def test_a_variable_visibility_keeps_its_range():
    assert _d("VIS VRB 3/4-1 1/4")["visibility (remark)"] == "VRB 3/4-1 1/4"


def test_a_frequency_word_carries_onto_what_it_qualifies():
    assert _d("ISOL CI")["in sight from the station"] == "isolated cirrus"
    assert "frequent cumulonimbus distant" in \
        _d("FRQ CB DSNT NE")["in sight from the station"]


def test_bare_weather_stands_alone_but_a_bare_cloud_does_not():
    """A weather abbreviation names a condition and is complete on its own;
    a cloud abbreviation names a thing that still needs a place."""
    assert _d("FG")["in sight from the station"] == "fog"
    assert _d("HZY")["in sight from the station"] == "haze"
    assert "CI" in _d("CI SLP163")["not decoded"]


# ---------------------------------------------------------------------------
# the promise that nothing disappears
# ---------------------------------------------------------------------------
def test_a_token_with_no_handler_is_shown_rather_than_dropped():
    rows = _d("AO2 CIGRAG WHATEVER SLP163")
    assert rows["not decoded"] == "CIGRAG WHATEVER"
    assert rows["sea level pressure"] == "1016.3 mb", \
        "an unknown token derailed the rest of the parse"


def test_junk_never_raises():
    for bad in (None, 3, [], "RMK " + "/" * 200, "RMK T99999999 5XXXX 4/"):
        R.decode(bad)


def test_the_rows_come_back_in_reading_order_not_transmission_order():
    """The two pressures belong together and the two temperatures belong
    together, whatever order the observer sent them in."""
    keys = [k for k, _v in R.decode("RMK T02440217 SLP163 AO2 58009")]
    assert keys.index("station type") == 0
    assert keys.index("sea level pressure") < keys.index("3 h tendency")
    assert keys.index("3 h tendency") < keys.index("temperature (to 0.1°)")

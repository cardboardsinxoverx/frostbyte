"""fb_wxmath: the derived-quantity math behind the Utilities calculators.

WHAT THESE TESTS ARE FOR. Every function in fb_wxmath returns a plausible-
looking float for any input, so the failure mode is not a crash — it is a
number that is quietly wrong. The heat index at 90 °F and 70 % RH is 105 °F on
the published NWS table whether or not the regression was transcribed
correctly, so the coefficients are checked against that table rather than
against themselves.

The MGRS cases matter most. fb_bathy_location.py declined to implement MGRS
precisely because a wrong 100 km lettering scheme puts you kilometers off with
no error raised, so the grid references here are real ones for landmarks in
five different zones — including both of the zone exceptions (Norway, Svalbard)
and a southern-hemisphere point, which is where an offset bug would show.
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
import math
from datetime import datetime, timezone

import pytest

import fb_wxmath as W


# --- thermodynamics -------------------------------------------------------
@pytest.mark.parametrize("temp_f,rh,expect", [
    (90, 70, 105),      # straight off the NWS heat index chart
    (95, 50, 107),
    (100, 40, 109),
    (86, 90, 105),
])
def test_heat_index_matches_the_published_nws_table(temp_f, rh, expect):
    """Tolerance is 2 °F on purpose. The Rothfusz regression is an approximation
    OF the Steadman table the chart is drawn from, and the NWS quotes it as good
    to about ±1.3 °F — so a cell or two disagreeing by a degree is the published
    behavior, while a transcribed coefficient would be off by tens of degrees."""
    hi, _note = W.heat_index_f(temp_f, rh)
    assert abs(hi - expect) <= 2.0, f"{temp_f}F/{rh}% gave {hi:.1f}, table says {expect}"


def test_heat_index_says_so_when_it_does_not_apply():
    """A 60 °F morning has no heat index. Returning one anyway, unlabeled, is
    how a number nobody should use ends up in a brief."""
    hi, note = W.heat_index_f(60, 80)
    assert note
    assert abs(hi - 60) < 6


@pytest.mark.parametrize("temp_f,mph,expect", [
    (0, 15, -19),       # NWS wind chill chart
    (20, 20, 4),
    (-10, 30, -39),
    (40, 10, 34),
])
def test_wind_chill_matches_the_published_nws_table(temp_f, mph, expect):
    wc, _ = W.wind_chill_f(temp_f, mph)
    assert abs(wc - expect) <= 1.0, f"{temp_f}F/{mph}mph gave {wc:.1f}, table says {expect}"


def test_wind_chill_refuses_outside_its_envelope():
    warm, note = W.wind_chill_f(70, 20)
    assert warm == 70 and note
    calm, note = W.wind_chill_f(20, 2)
    assert calm == 20 and note


def test_dewpoint_and_rh_are_inverses():
    for t in (-20, 0, 15, 30, 40):
        for rh in (10, 45, 80, 99):
            td = W.dewpoint_c(t, rh)
            assert abs(W.rh_from_dewpoint(t, td) - rh) < 0.1


def test_dewpoint_equals_temperature_at_saturation():
    assert abs(W.dewpoint_c(18.0, 100.0) - 18.0) < 0.05


def test_wet_bulb_sits_between_dewpoint_and_temperature():
    """The physical constraint that catches a transcription error: the wet bulb
    is always at or below the dry bulb and at or above the dew point."""
    for t in (5, 15, 25, 35):
        for rh in (20, 50, 80, 95):
            tw, _ = W.wet_bulb_c(t, rh)
            assert W.dewpoint_c(t, rh) - 0.4 <= tw <= t + 0.1


def test_wet_bulb_against_stulls_own_example():
    """Stull 2011 works T = 20 °C, RH = 50 % through the fit and gets 13.7 °C."""
    tw, _ = W.wet_bulb_c(20.0, 50.0)
    assert abs(tw - 13.7) < 0.3


def test_apparent_temperature_picks_the_right_index():
    assert W.apparent_temp(95, 60, 5)[1] == "heat index"
    assert W.apparent_temp(20, 60, 15)[1] == "wind chill"
    assert W.apparent_temp(65, 60, 5)[1] == "ambient"


# --- pressure and altitude ------------------------------------------------
def test_a_standard_atmosphere_station_reduces_to_exactly_1013():
    """The definition of an altimeter setting, and the tightest available check
    on the pair: at any elevation, an ISA station pressure must give 1013.25."""
    for elev_m in (0, 500, 1609, 3000):
        isa = 1013.25 * (1 - 2.25577e-5 * elev_m) ** 5.25588
        assert abs(W.station_to_altimeter(isa, elev_m) - 1013.25) < 0.02


def test_altimeter_and_station_pressure_round_trip():
    for elev_m in (0, 250, 1609, 4000):
        for alt in (985.0, 1013.25, 1035.0):
            back = W.station_to_altimeter(W.altimeter_to_station(alt, elev_m), elev_m)
            assert abs(back - alt) < 1e-6


def test_sea_level_pressure_exceeds_station_pressure_aloft():
    slp = W.sea_level_pressure(840.0, 1600.0, 20.0)
    assert 1000.0 < slp < 1030.0
    assert abs(W.sea_level_pressure(1013.0, 0.0, 20.0) - 1013.0) < 0.01


def test_pressure_altitude_is_the_altimeter_offset_rule():
    assert abs(W.pressure_altitude_ft(29.92, 5000) - 5000) < 1
    assert abs(W.pressure_altitude_ft(29.42, 5000) - 5500) < 1


def test_density_altitude_on_a_hot_day_at_a_high_field():
    """Denver-ish: station pressure 24.45 inHg (about 5,400 ft), 95 °F.

    Checked against the independent rule of thumb — pressure altitude plus
    120 ft per °C of ISA deviation — which puts this case near 9,200 ft. The
    exact formula reads a few hundred feet lower because the 120 ft rule is a
    linearization that runs high once the deviation gets big, so the assertion
    is a band that both methods sit inside rather than a single number."""
    da = W.density_altitude_ft(24.45, 95)
    assert 8500 < da < 9400, da


def test_density_altitude_equals_field_elevation_in_standard_conditions():
    assert abs(W.density_altitude_ft(29.92, 59.0)) < 100


# --- wind -----------------------------------------------------------------
def test_wind_straight_down_the_runway_is_all_headwind():
    r = W.wind_components(90, 90, 20)
    assert abs(r["headwind"] - 20) < 1e-9
    assert abs(r["crosswind"]) < 1e-9


def test_wind_off_the_tail_reads_as_a_tailwind():
    r = W.wind_components(90, 270, 15)
    assert r["along_label"] == "tailwind"
    assert abs(r["along_mag"] - 15) < 1e-9


def test_crosswind_side_is_named_correctly():
    """Landing on 09 with the wind from 180 puts it on the right side."""
    r = W.wind_components(90, 180, 20)
    assert r["cross_label"] == "from the right"
    assert abs(r["cross_mag"] - 20) < 1e-9
    assert W.wind_components(90, 0, 20)["cross_label"] == "from the left"


def test_forty_five_degrees_off_splits_the_components():
    r = W.wind_components(90, 135, 20)
    assert abs(r["along_mag"] - 20 * math.cos(math.radians(45))) < 1e-6
    assert abs(r["cross_mag"] - 20 * math.sin(math.radians(45))) < 1e-6


def test_uv_components_use_the_meteorological_sign_convention():
    """A wind FROM the north blows toward the south: v is negative."""
    u, v = W.uv_from_wind(0, 10)
    assert abs(u) < 1e-9 and abs(v + 10) < 1e-9
    u, v = W.uv_from_wind(270, 10)      # from the west -> u positive
    assert abs(u - 10) < 1e-9 and abs(v) < 1e-9


def test_wind_vector_round_trips():
    for d in (0, 45, 137, 270, 359):
        u, v = W.uv_from_wind(d, 17.5)
        back_d, back_s = W.wind_from_uv(u, v)
        assert abs(back_s - 17.5) < 1e-9
        assert abs((back_d - d + 180) % 360 - 180) < 1e-6


# --- geodesy --------------------------------------------------------------
def test_lax_to_jfk_is_the_published_great_circle_distance():
    r = W.great_circle(33.9425, -118.4081, 40.6413, -73.7781)
    assert abs(r["nm"] - 2144) < 15, r


def test_a_degree_of_latitude_is_sixty_nautical_miles():
    """The definition the nautical mile came from — good to a few tenths of a
    percent anywhere, and a check that no unit slipped in the conversion."""
    r = W.great_circle(30.0, -80.0, 31.0, -80.0)
    assert abs(r["nm"] - 60) < 0.5


def test_bearings_are_reciprocal_along_a_meridian():
    r = W.great_circle(10.0, 0.0, 40.0, 0.0)
    assert abs(r["initial_bearing"]) < 0.01 or abs(r["initial_bearing"] - 360) < 0.01
    assert abs(r["final_bearing"]) < 0.01 or abs(r["final_bearing"] - 360) < 0.01


def test_destination_point_inverts_the_great_circle():
    start = (25.7617, -80.1918)         # Miami
    for brg, dist in ((45, 300), (180, 1200), (287, 45)):
        lat, lon = W.destination_point(*start, brg, dist)
        back = W.great_circle(*start, lat, lon)
        assert abs(back["nm"] - dist) < 0.5
        assert abs((back["initial_bearing"] - brg + 180) % 360 - 180) < 0.1


def test_great_circle_crosses_the_dateline_without_going_the_long_way():
    r = W.great_circle(35.0, 179.0, 35.0, -179.0)
    assert r["nm"] < 120, r["nm"]


# --- coordinates ----------------------------------------------------------
@pytest.mark.parametrize("text", [
    "33.7490, -84.3880",
    "33.7490 -84.3880",
    "33.7490N 84.3880W",
    "33 44 56.4 N, 084 23 16.8 W",
    "N33 44.94 W084 23.28",
    "33°44'56.4\"N 084°23'16.8\"W",
    "334456N0842317W",
])
def test_every_way_a_position_gets_written_parses_the_same(text):
    lat, lon = W.parse_latlon(text)
    assert abs(lat - 33.7490) < 0.001, text
    assert abs(lon + 84.3880) < 0.001, text


def test_southern_and_eastern_hemispheres_keep_their_signs():
    lat, lon = W.parse_latlon("33.8568S 151.2153E")
    assert lat < 0 and lon > 0
    lat, lon = W.parse_latlon("33 51 24 S, 151 12 55 E")
    assert abs(lat + 33.8568) < 0.01 and abs(lon - 151.2153) < 0.01


def test_a_position_that_cannot_be_read_raises_instead_of_guessing():
    for bad in ("", "nowhere", "91.0, 0.0", "12 34 56"):
        with pytest.raises(ValueError):
            W.parse_latlon(bad)


def test_formatters_round_trip_through_the_parser():
    lat, lon = 33.7490, -84.3880
    for text in (W.format_dd(lat, lon), W.format_dms(lat, lon),
                 W.format_ddm(lat, lon)):
        back_lat, back_lon = W.parse_latlon(text)
        assert abs(back_lat - lat) < 0.001, text
        assert abs(back_lon - lon) < 0.001, text


# --- MGRS -----------------------------------------------------------------
# Real grid references for landmarks, one per zone case that a lettering bug
# would break differently: the standard case, the odd/even row offset, both
# zone exceptions, and the southern hemisphere.
@pytest.mark.parametrize("name,lat,lon,expect_prefix", [
    ("Washington Monument", 38.8895, -77.0353, "18S UJ"),
    ("Empire State Building", 40.7484, -73.9857, "18T WL"),
    ("Eiffel Tower", 48.8584, 2.2945, "31U DQ"),
    ("Pearl Harbor", 21.3649, -157.9507, "4Q FJ"),
    ("Sydney Opera House", -33.8568, 151.2153, "56H LH"),
    ("Bergen, Norway", 60.3913, 5.3221, "32V KN"),          # zone 32 exception
    ("Longyearbyen, Svalbard", 78.2232, 15.6267, "33X WG"),  # Svalbard exception
])
def test_mgrs_grid_squares_match_the_real_references(name, lat, lon, expect_prefix):
    got = W.to_mgrs(lat, lon)
    assert got.startswith(expect_prefix), f"{name}: {got} should start {expect_prefix}"


def test_the_norway_and_svalbard_zone_exceptions_are_applied():
    assert W.utm_zone(60.3913, 5.3221) == 32      # would be 31 without the rule
    assert W.utm_zone(78.2232, 15.6267) == 33     # would be 34 without the rule
    assert W.utm_zone(38.8895, -77.0353) == 18    # ordinary case still ordinary


def test_mgrs_round_trips_to_within_its_own_precision():
    for lat, lon in ((38.8895, -77.0353), (-33.8568, 151.2153),
                     (21.3649, -157.9507), (60.3913, 5.3221),
                     (0.5, -50.0), (-15.0, 30.0)):
        back = W.from_mgrs(W.to_mgrs(lat, lon))
        d = W.great_circle(lat, lon, *back)
        assert d["nm"] * 1852 < 2.0, (lat, lon, back)


def test_a_known_reference_resolves_to_the_right_landmark():
    """18S UJ 23383 06479 is the Washington Monument."""
    lat, lon = W.from_mgrs("18SUJ2338306479")
    assert abs(lat - 38.8895) < 0.002 and abs(lon + 77.0353) < 0.002


def test_coarse_references_keep_their_meaning():
    """Fewer digits is a bigger square, not a different place."""
    lat, lon = 38.8895, -77.0353
    for precision, tolerance_m in ((5, 2), (4, 20), (3, 200), (2, 2000), (1, 20000)):
        back = W.from_mgrs(W.to_mgrs(lat, lon, precision))
        assert W.great_circle(lat, lon, *back)["nm"] * 1852 < tolerance_m * 1.5


def test_a_malformed_reference_is_refused():
    for bad in ("", "18S", "18SUJ123", "18SIJ2338306479", "99SUJ1234"):
        with pytest.raises(ValueError):
            W.from_mgrs(bad)


def test_parse_latlon_recognizes_mgrs():
    lat, lon = W.parse_latlon("18S UJ 23383 06479")
    assert abs(lat - 38.8895) < 0.002


# --- time -----------------------------------------------------------------
def test_dtg_formats_the_way_a_message_is_stamped():
    dt = datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc)
    assert W.format_dtg(dt) == "131200Z AUG 26"


def test_dtg_parses_every_form_that_shows_up_in_traffic():
    now = datetime(2026, 8, 20, 18, 0, tzinfo=timezone.utc)
    assert W.parse_dtg("131200ZAUG26", now) == datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc)
    assert W.parse_dtg("131200Z AUG 26", now) == datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc)
    assert W.parse_dtg("131200Z", now) == datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc)


def test_a_dtg_from_the_future_is_read_as_last_month():
    """A message stamped day 31 arriving on the 2nd came from last month."""
    now = datetime(2026, 8, 2, 6, 0, tzinfo=timezone.utc)
    assert W.parse_dtg("311200Z", now) == datetime(2026, 7, 31, 12, 0, tzinfo=timezone.utc)


def test_dtg_round_trips():
    dt = datetime(2026, 3, 5, 23, 45, tzinfo=timezone.utc)
    assert W.parse_dtg(W.format_dtg(dt).replace(" ", ""), dt) == dt


def test_an_impossible_dtg_raises():
    for bad in ("", "9999", "131299ZAUG26", "321200ZAUG26", "131200ZFOO26"):
        with pytest.raises(ValueError):
            W.parse_dtg(bad)


def test_synoptic_cycle_rounds_down_to_the_last_cycle():
    now = datetime(2026, 8, 13, 5, 30, tzinfo=timezone.utc)
    assert W.synoptic_cycle(now).hour == 0
    assert W.synoptic_cycle(now, every_hours=12).hour == 0
    assert W.synoptic_cycle(datetime(2026, 8, 13, 13, 5, tzinfo=timezone.utc)).hour == 12


def test_the_posting_lag_keeps_you_off_a_cycle_that_is_not_out_yet():
    """0330Z with a four-hour lag is still working 18Z, not 00Z."""
    now = datetime(2026, 8, 13, 3, 30, tzinfo=timezone.utc)
    cycle = W.synoptic_cycle(now, every_hours=6, lag_hours=4)
    assert (cycle.hour, cycle.day) == (18, 12)


def test_cycle_age_is_measured_in_hours():
    now = datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc)
    assert abs(W.cycle_age_hours(datetime(2026, 8, 13, 6, 0), now) - 6.0) < 1e-6

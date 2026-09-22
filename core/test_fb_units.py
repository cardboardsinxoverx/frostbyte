"""fb_units: the converter table after it moved out of frostbyte.py.

The move was not a refactor for its own sake — the old table was a hand-written
dict of one-way pairs, so `convert 1013 mb pa` answered "Unsupported conversion"
for a conversion that plainly is supported, and the GUI could not read the unit
list at all without importing cartopy. These tests pin both halves: every pair
inside a category works in both directions, and the compatibility table
frostbyte.py still imports behaves the way its callers expect.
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
import pytest

import fb_units as U


def test_every_pair_inside_a_category_converts_both_ways():
    """The property the old pair table did not have, checked exhaustively."""
    for cat, units in U.categories().items():
        for a in units:
            for b in units:
                out = U.convert(100.0, a, b)
                back = U.convert(out, b, a)
                assert abs(back - 100.0) < 1e-6, f"{cat}: {a}->{b} did not round-trip"


@pytest.mark.parametrize("value,frm,to,expect", [
    (100, "C", "F", 212.0),
    (32, "F", "C", 0.0),
    (0, "C", "K", 273.15),
    (1013.25, "MB", "INHG", 29.9213),
    (1013.25, "MB", "PA", 101325.0),         # the pair the old table refused
    (29.92, "INHG", "MB", 1013.21),
    (50, "KT", "MPH", 57.539),
    (1, "NM", "FT", 6076.115),
    (1, "MI", "FT", 5280.0),
    (1, "FATHOM", "FT", 6.0),
    (1, "ACRE", "FT^2", 43560.0),
    (6400, "MIL", "DEG", 360.0),             # NATO mil, not the milliradian
])
def test_known_conversions(value, frm, to, expect):
    assert abs(U.convert(value, frm, to) - expect) < abs(expect) * 1e-4 + 1e-6


def test_the_millibar_and_the_hectopascal_are_the_same_number():
    assert U.convert(1013.25, "MB", "HPA") == 1013.25


def test_units_are_recognized_however_they_are_typed():
    for spelling in ("kt", "KT", "kts", "knots", "Knots"):
        assert abs(U.convert(10, spelling, "MPH") - 11.5078) < 1e-3
    for spelling in ("mb", "MB", "millibars", "hPa"):
        assert abs(U.convert(1000, spelling, "PA") - 100000.0) < 1e-6


def test_crossing_categories_says_which_two_things_you_mixed():
    with pytest.raises(ValueError) as e:
        U.convert(50, "KT", "KG")
    assert "speed" in str(e.value).lower() and "mass" in str(e.value).lower()


def test_an_unknown_unit_names_the_alternatives():
    """The old message was 'Unsupported conversion or units', which did not say
    which half was wrong or what would have worked."""
    with pytest.raises(ValueError) as e:
        U.convert(50, "KT", "bananas")
    msg = str(e.value)
    assert "bananas" in msg and "KT" in msg and "MPH" in msg


def test_temperature_refuses_a_non_temperature_partner():
    with pytest.raises(ValueError) as e:
        U.convert(50, "C", "KT")
    assert "temperature" in str(e.value).lower()


def test_categories_are_ordered_with_the_weather_ones_first():
    cats = list(U.categories())
    assert cats[:3] == ["Temperature", "Speed", "Pressure"]
    assert all(U.categories()[c] for c in cats), "no category may be empty"


def test_every_unit_has_a_plain_english_label():
    """The label is what turns a combo box of KT/NM/INHG into a usable menu."""
    for units in U.categories().values():
        for unit in units:
            assert U.label(unit) != unit, f"{unit} has no label"


def test_the_compatibility_table_still_answers_the_way_frostbyte_calls_it():
    """frostbyte.py does conversion_factors[FROM][TO](value); that has to keep
    working, and now covers pairs the hand-written table was missing."""
    table = U.conversion_factors
    assert abs(table["C"]["F"](100) - 212.0) < 1e-9
    assert abs(table["MB"]["PA"](1013.25) - 101325.0) < 1e-6
    assert abs(table["KT"]["M/S"](10) - 5.144444) < 1e-4
    assert abs(table["HP_TO_TORQUE"](200, 4000) - 262.6) < 1e-6
    assert abs(table["TORQUE_TO_HP"](262.6, 4000) - 200.0) < 1e-6


def test_the_trig_helpers_the_old_table_carried_are_still_there():
    assert abs(U.conversion_factors["SIN_DEG"][""](30) - 0.5) < 1e-9
    assert abs(U.conversion_factors["COS_DEG"][""](60) - 0.5) < 1e-9

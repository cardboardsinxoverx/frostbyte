#!/usr/bin/env python3
"""fb_units.py — the unit table, moved out of frostbyte.py so the GUI can read it.

WHY IT MOVED. The Convert utility was three blind text boxes: type a value, a
from-unit and a to-unit, and find out by trial whether the app knew them. The
menu was in a dict inside frostbyte.py, and frostbyte.py imports cartopy,
geopandas, matplotlib and metpy at module scope — so the GUI could not read the
list of units without paying five seconds and a few hundred megabytes to learn
that KT converts to MPH. Here, it is an import with no dependencies.

WHY IT IS FACTORS AND NOT PAIRS. The original was a nested dict of explicit
pairs, which made most of the table one-way: MB knew how to become INHG and
nothing else, so `convert 1013 mb pa` answered "Unsupported conversion" for a
conversion that is obviously supported. Every unit here carries one number —
its size in the category's base unit — so every pair inside a category works,
in both directions, and adding a unit adds a line rather than a row and a
column. Temperature is the exception the physics forces: its conversions are
affine, not scaling, so it gets functions.

frostbyte.py still imports `conversion_factors` from here and still behaves the
way it did, so anything scripted against the CLI keeps working.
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

# --------------------------------------------------------------------------
# unit -> (category, size in the category's base unit)
# Base units: meter, m/s, hPa, m^2, liter, kilogram, joule, watt, newton,
# newton-meter, degree.
# --------------------------------------------------------------------------
UNITS = {
    # length (base: meter). The astronomical three live here too — they are
    # lengths, and keeping them in the same category is what lets you ask for
    # light years in nautical miles, which is silly and correct.
    "M": ("Distance", 1.0),
    "KM": ("Distance", 1000.0),
    "CM": ("Distance", 0.01),
    "MM": ("Distance", 0.001),
    "IN": ("Distance", 0.0254),
    "FT": ("Distance", 0.3048),
    "YD": ("Distance", 0.9144),
    "MI": ("Distance", 1609.344),
    "NM": ("Distance", 1852.0),
    "FATHOM": ("Distance", 1.8288),
    "AU": ("Distance", 1.495978707e11),
    "LY": ("Distance", 9.4607304725808e15),
    "PC": ("Distance", 3.0856775814913673e16),

    # speed (base: m/s)
    "M/S": ("Speed", 1.0),
    "KT": ("Speed", 0.5144444444),
    "MPH": ("Speed", 0.44704),
    "KPH": ("Speed", 0.2777777778),
    "FT/S": ("Speed", 0.3048),

    # pressure (base: hPa, which is the millibar — the same number, and the
    # reason MB and HPA are both here pointing at 1.0)
    "HPA": ("Pressure", 1.0),
    "MB": ("Pressure", 1.0),
    "PA": ("Pressure", 0.01),
    "KPA": ("Pressure", 10.0),
    "BAR": ("Pressure", 1000.0),
    "ATM": ("Pressure", 1013.25),
    "INHG": ("Pressure", 33.8638866667),
    "MMHG": ("Pressure", 1.3332236842),
    "PSI": ("Pressure", 68.9475729318),

    # area (base: m^2)
    "M^2": ("Area", 1.0),
    "KM^2": ("Area", 1e6),
    "FT^2": ("Area", 0.09290304),
    "MI^2": ("Area", 2589988.110336),
    "ACRE": ("Area", 4046.8564224),
    "HA": ("Area", 10000.0),

    # volume (base: liter)
    "L": ("Volume", 1.0),
    "ML": ("Volume", 0.001),
    "M^3": ("Volume", 1000.0),
    "FT^3": ("Volume", 28.316846592),
    "GAL_US": ("Volume", 3.785411784),
    "GAL_IMP": ("Volume", 4.54609),
    "QT_US": ("Volume", 0.946352946),
    "BBL": ("Volume", 158.987294928),

    # mass (base: kilogram)
    "KG": ("Mass", 1.0),
    "G": ("Mass", 0.001),
    "LB": ("Mass", 0.45359237),
    "OZ": ("Mass", 0.028349523125),
    "TON_US": ("Mass", 907.18474),
    "TONNE": ("Mass", 1000.0),

    # energy (base: joule)
    "J": ("Energy", 1.0),
    "KJ": ("Energy", 1000.0),
    "CAL": ("Energy", 4.184),
    "KCAL": ("Energy", 4184.0),
    "BTU": ("Energy", 1055.05585262),
    "KWH": ("Energy", 3.6e6),
    "EV": ("Energy", 1.602176634e-19),

    # power (base: watt)
    "W": ("Power", 1.0),
    "KW": ("Power", 1000.0),
    "HP": ("Power", 745.6998715823),

    # force (base: newton)
    "N": ("Force", 1.0),
    "LBF": ("Force", 4.4482216153),

    # torque (base: newton-meter)
    "N_M": ("Torque", 1.0),
    "LB_FT": ("Torque", 1.3558179483),

    # angle (base: degree)
    "DEG": ("Angle", 1.0),
    "RAD": ("Angle", 57.29577951308232),
    "MIL": ("Angle", 0.05625),          # NATO mil: 6400 to the circle
}

# Temperature is affine, so it cannot be a factor. To and from Celsius.
_TEMP = {
    "C": (lambda c: c, lambda c: c),
    "F": (lambda f: (f - 32.0) * 5.0 / 9.0, lambda c: c * 9.0 / 5.0 + 32.0),
    "K": (lambda k: k - 273.15, lambda c: c + 273.15),
    "R": (lambda r: (r - 491.67) * 5.0 / 9.0, lambda c: (c + 273.15) * 9.0 / 5.0),
}

# What each unit is called in words, for a menu that does not assume you
# already know that PC is a parsec and MIL is a NATO mil.
LABELS = {
    "M": "meters", "KM": "kilometers", "CM": "centimeters",
    "MM": "millimeters", "IN": "inches", "FT": "feet", "YD": "yards",
    "MI": "statute miles", "NM": "nautical miles", "FATHOM": "fathoms",
    "AU": "astronomical units", "LY": "light years", "PC": "parsecs",
    "M/S": "meters per second", "KT": "knots", "MPH": "miles per hour",
    "KPH": "kilometers per hour", "FT/S": "feet per second",
    "HPA": "hectopascals", "MB": "millibars", "PA": "pascals",
    "KPA": "kilopascals", "BAR": "bars", "ATM": "atmospheres",
    "INHG": "inches of mercury", "MMHG": "millimeters of mercury",
    "PSI": "pounds per square inch",
    "M^2": "square meters", "KM^2": "square kilometers",
    "FT^2": "square feet", "MI^2": "square miles", "ACRE": "acres",
    "HA": "hectares",
    "L": "liters", "ML": "milliliters", "M^3": "cubic meters",
    "FT^3": "cubic feet", "GAL_US": "US gallons", "GAL_IMP": "imperial gallons",
    "QT_US": "US quarts", "BBL": "barrels (oil)",
    "KG": "kilograms", "G": "grams", "LB": "pounds", "OZ": "ounces",
    "TON_US": "short tons", "TONNE": "metric tons",
    "J": "joules", "KJ": "kilojoules", "CAL": "calories",
    "KCAL": "kilocalories", "BTU": "British thermal units",
    "KWH": "kilowatt hours", "EV": "electron volts",
    "W": "watts", "KW": "kilowatts", "HP": "horsepower",
    "N": "newtons", "LBF": "pounds force",
    "N_M": "newton meters", "LB_FT": "pound feet",
    "DEG": "degrees", "RAD": "radians", "MIL": "mils (NATO, 6400)",
    "C": "degrees Celsius", "F": "degrees Fahrenheit",
    "K": "kelvin", "R": "degrees Rankine",
}

CATEGORY_ORDER = ["Temperature", "Speed", "Pressure", "Distance", "Area",
                  "Volume", "Mass", "Energy", "Power", "Force", "Torque",
                  "Angle"]


def categories():
    """{category: [unit, …]} in menu order — what the GUI builds its combos from."""
    out = {"Temperature": list(_TEMP)}
    for unit, (cat, _f) in UNITS.items():
        out.setdefault(cat, []).append(unit)
    return {c: out[c] for c in CATEGORY_ORDER if c in out}


def category_of(unit):
    unit = _norm(unit)
    if unit in _TEMP:
        return "Temperature"
    return UNITS.get(unit, (None, None))[0]


def label(unit):
    unit = _norm(unit)
    return LABELS.get(unit, unit)


def _norm(unit):
    """Accept mb, MB, hPa, m/s, deg C … as the same unit."""
    u = str(unit).strip().upper().replace(" ", "")
    u = u.replace("°", "").replace("DEG_", "").replace("DEGREE", "")
    aliases = {
        "MILLIBAR": "MB", "MILLIBARS": "MB", "HECTOPASCAL": "HPA",
        "KNOT": "KT", "KNOTS": "KT", "KTS": "KT", "NMI": "NM",
        "MPS": "M/S", "MS": "M/S", "KMH": "KPH", "KM/H": "KPH",
        "MILE": "MI", "MILES": "MI", "FOOT": "FT", "FEET": "FT",
        "INCH": "IN", "INCHES": "IN", "METER": "M", "METERS": "M",
        "METRE": "M", "METRES": "M", "POUND": "LB", "POUNDS": "LB",
        "CELSIUS": "C", "FAHRENHEIT": "F", "KELVIN": "K", "RANKINE": "R",
        "NM^2": "NM", "IN_HG": "INHG", "INHG.": "INHG", "MM_HG": "MMHG",
        "SQFT": "FT^2", "SQM": "M^2", "M2": "M^2", "KM2": "KM^2",
        "FT2": "FT^2", "MI2": "MI^2", "M3": "M^3", "FT3": "FT^3",
        "NM/H": "KT",
    }
    return aliases.get(u, u)


def convert(value, from_unit, to_unit):
    """Convert between any two units in the same category. -> float

    Raises ValueError naming the units that ARE available in the category when
    the pair does not work, because "Unsupported conversion" told you nothing
    about which half of the request was the problem."""
    value = float(value)
    frm, to = _norm(from_unit), _norm(to_unit)
    if frm == to:
        return value
    if frm in _TEMP or to in _TEMP:
        if frm not in _TEMP or to not in _TEMP:
            other = to if frm in _TEMP else frm
            raise ValueError(
                f"{other} is not a temperature — temperature converts only "
                f"among {', '.join(_TEMP)}")
        return _TEMP[to][1](_TEMP[frm][0](value))
    if frm not in UNITS:
        raise ValueError(f"unknown unit {from_unit!r}. {_hint(to)}")
    if to not in UNITS:
        raise ValueError(f"unknown unit {to_unit!r}. {_hint(frm)}")
    cat_a, fac_a = UNITS[frm]
    cat_b, fac_b = UNITS[to]
    if cat_a != cat_b:
        raise ValueError(
            f"{frm} is {cat_a.lower()} and {to} is {cat_b.lower()} — there is "
            f"no conversion between them")
    return value * fac_a / fac_b


def _hint(known_unit):
    """What else is in the category of the unit we DID recognize."""
    cat = category_of(known_unit)
    if not cat:
        return "Units are things like KT, MPH, MB, INHG, FT, NM, C, F."
    peers = categories().get(cat, [])
    return f"{cat} units: {', '.join(peers)}"


def horsepower_to_torque(hp, rpm):
    """Kept from the original table. Not weather, but it shipped, and something
    of Evan's may be scripted against `convert 1 <hp> <rpm>`."""
    return (float(hp) * 5252.0) / float(rpm)


def torque_to_horsepower(torque, rpm):
    return (float(torque) * float(rpm)) / 5252.0


def _build_compat_table():
    """The old nested {from: {to: callable}} dict, rebuilt from the factors.

    frostbyte.py's run_convert() looks up `conversion_factors[from][to]`, so
    this keeps that code path working untouched — and incidentally fills in
    every pair the hand-written table was missing."""
    table = {}
    for unit, (cat, _f) in UNITS.items():
        peers = {u for u, (c, _) in UNITS.items() if c == cat and u != unit}
        table[unit] = {p: (lambda v, a=unit, b=p: convert(v, a, b)) for p in peers}
    for unit in _TEMP:
        table[unit] = {p: (lambda v, a=unit, b=p: convert(v, a, b))
                       for p in _TEMP if p != unit}
    # The trig helpers the original table carried, verbatim in behavior.
    table["SIN_DEG"] = {"": lambda x: math.sin(math.radians(x))}
    table["COS_DEG"] = {"": lambda x: math.cos(math.radians(x))}
    table["TAN_DEG"] = {"": lambda x: math.tan(math.radians(x))}
    table["HP_TO_TORQUE"] = horsepower_to_torque
    table["TORQUE_TO_HP"] = torque_to_horsepower
    return table


conversion_factors = _build_compat_table()

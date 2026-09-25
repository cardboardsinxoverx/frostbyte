"""Station name resolution: whichever of a site's names you type has to reach
the same row of the table.

THE BUG THIS PINS. `$skewt KFFC 12Z` plotted Peachtree City's balloon perfectly
and titled it "Skew-T Log-P Diagram - Latitude: nan, Longitude: nan". The fetch
worked because skewt_raob_sites.idents() hands each feed the name it wants
(SPC's is 'FFC'), but every TABLE lookup downstream was still done with the
string the user typed — and STATIONS is keyed 'FFC', not 'KFFC'. So:

  * STATIONS.get('KFFC') missed, and the fallback read the coordinates off the
    DataFrame, where only Wyoming ever puts them — SPC and IEM send levels
    only. That is where the NaN came from.
  * NaN then formatted straight into the axes title and shipped on the PNG,
    because nothing checked before printing it.
  * station_location_label('KFFC') missed the same way and fell through to the
    raw code, so the header badge read "KFFC" instead of "Peachtree City, GA".

One alias index fixes all three. The NaN guard on the title stays anyway: a
station nothing can place is a real case (an unlisted international site) and
must print no clause rather than a broken one.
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
import numpy as np
import pandas as pd
import pytest

import skewt


# ---------------------------------------------------------------------------
# Name resolution
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("typed,expect", [
    ("FFC", "FFC"),       # the key itself
    ("KFFC", "FFC"),      # the launch site's ICAO — the reported bug
    ("kffc", "FFC"),      # and it is not case sensitive
    ("KEY", "EYW"),       # SPC's file name for Key West, which is not the ICAO
    ("KATL", "ATL"),      # a plain airport, via the BUFKIT id
    ("OUN", "OUN"),       # an NWS office files under its bare code
    ("KOUN", "OUN"),
    ("YPPH", "YPPH"),     # outside the US the key IS the ICAO
])
def test_canonical_station_resolves_every_name_a_site_answers_to(typed, expect):
    assert skewt.canonical_station(typed) == expect


def test_an_unknown_code_comes_back_unchanged():
    """Callers use the result as a label, so it must never come back None."""
    assert skewt.canonical_station("ZZZZ") == "ZZZZ"


def test_the_alias_index_never_shadows_a_real_station():
    """An SPC id is usually the ICAO minus its K, which collides with bare codes
    that are already somebody else's key. A code in STATIONS always wins."""
    for code in skewt.STATIONS:
        assert skewt.canonical_station(code) == code


# ---------------------------------------------------------------------------
# Coordinates
# ---------------------------------------------------------------------------
def test_coordinates_resolve_through_an_icao():
    """The reported bug: these came back NaN and printed as such."""
    lat, lon = skewt.station_coordinates("KFFC")
    assert (lat, lon) == skewt.station_coordinates("FFC")
    assert lat == pytest.approx(33.35, abs=0.01)      # the launch point,
    assert lon == pytest.approx(-84.56, abs=0.01)     # not Atlanta's airport


def test_coordinates_are_never_nan():
    """NaN is the shape the bug took. Whatever else this returns, not that."""
    for code in ("KFFC", "FFC", "YPPH", "ZZZZ", ""):
        lat, lon = skewt.station_coordinates(code)
        assert lat is None or np.isfinite(lat)
        assert lon is None or np.isfinite(lon)


def test_the_sounding_supplies_coordinates_no_table_has():
    """Wyoming's page carries the launch point in its header, and for an
    international site nothing here has heard of that is the only coordinate in
    the building. SPC and IEM send levels only — hence the None below."""
    df = pd.DataFrame({"pressure": [1000.0], "temperature": [20.0],
                       "latitude": [-31.93], "longitude": [115.98]})
    assert skewt.station_coordinates("ZZZZ", df) == (-31.93, 115.98)

    levels_only = pd.DataFrame({"pressure": [1000.0], "temperature": [20.0]})
    assert skewt.station_coordinates("ZZZZ", levels_only) == (None, None)


def test_a_table_hit_beats_the_dataframe():
    """The table has the launch point; a feed may report the airport."""
    df = pd.DataFrame({"pressure": [1000.0], "latitude": [0.0], "longitude": [0.0]})
    assert skewt.station_coordinates("KFFC", df)[0] == pytest.approx(33.35, abs=0.01)


def test_nothing_knows_gives_none_not_nan():
    assert skewt.station_coordinates("ZZZZ") == (None, None)


# ---------------------------------------------------------------------------
# What lands on the PNG
# ---------------------------------------------------------------------------
def test_title_carries_the_coordinates_when_there_are_some():
    assert skewt.diagram_title(33.35, -84.56) == \
        "Skew-T Log-P Diagram - Latitude: 33.35, Longitude: -84.56"


@pytest.mark.parametrize("lat,lon", [
    (None, None),
    (None, -84.56),
    (33.35, None),
    (float("nan"), float("nan")),      # the exact string that shipped
    (33.35, float("nan")),
])
def test_title_says_nothing_rather_than_nan(lat, lon):
    assert skewt.diagram_title(lat, lon) == "Skew-T Log-P Diagram"
    assert "nan" not in skewt.diagram_title(lat, lon).lower()


def test_header_badge_resolves_through_an_icao_too():
    """Same missed lookup, same fix — the badge read "KFFC" before."""
    assert skewt.station_location_label("KFFC") == "Peachtree City, GA"
    assert skewt.station_location_label("KFFC") == skewt.station_location_label("FFC")

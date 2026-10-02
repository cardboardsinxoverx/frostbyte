"""With the station models up (--metar-plots), the gridded wind barbs, the
lattice temperature stamps and the county lines stand down for them
(weather_maps.stations_carry, 2026-10-01). Without them every layer draws as
before. The ten regional adapters gate the same two layers through the same
helper."""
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
from unittest import mock

_here = _os.path.dirname(_os.path.abspath(__file__))

import pytest

import weather_maps as wm

ADAPTERS = ['us', 'eu', 'cpac', 'au', 'antarctica', 'atl', 'arctic',
            'mideast', 'epac']
ADAPTER_FILES = [_os.path.join(_here, f'{a}_weather_maps.py') for a in ADAPTERS]
ADAPTER_FILES.append(_os.path.join(_here, 'weather_maps_wpac.py'))


def test_nothing_stands_down_without_station_models(monkeypatch):
    monkeypatch.setattr(wm, '_METAR_PLOTS', False)
    assert not any(wm.stations_carry(k) for k in ('barbs', 'stamps', 'counties'))


def test_the_three_layers_stand_down_with_station_models(monkeypatch):
    monkeypatch.setattr(wm, '_METAR_PLOTS', True)
    assert all(wm.stations_carry(k) for k in ('barbs', 'stamps', 'counties'))
    # ...and nothing else does: the isobars, isotherms and fronts are the chart.
    assert not wm.stations_carry('isobars')


def test_counties_are_not_drawn_under_station_models(monkeypatch):
    monkeypatch.setattr(wm, '_METAR_PLOTS', True)
    monkeypatch.setattr(wm, 'DRAW_US_COUNTIES', True)
    ax = mock.MagicMock()
    wm._draw_us_counties(ax, extent=(-97.25, -76.5, 24.25, 38.5))
    ax.add_feature.assert_not_called()


@pytest.mark.parametrize('path', ADAPTER_FILES,
                         ids=[_os.path.basename(p) for p in ADAPTER_FILES])
def test_every_regional_surface_analysis_gates_barbs_and_stamps(path):
    src = open(path, encoding='utf-8').read()
    assert src.count("not wm.stations_carry('barbs')") == 1, path
    assert src.count("not wm.stations_carry('stamps')") == 1, path


def test_the_conus_surface_analysis_gates_barbs_and_stamps():
    src = open(wm.__file__, encoding='utf-8').read()
    assert "and not stations_carry('barbs'):" in src
    assert "and not stations_carry('stamps'):" in src


# --- the county tiers (2026-10-01): the shared geography pass draws counties
# only at the tight zoom; a hazard chart (subject=True) or an explicit extent
# keeps them on a sector view; CONUS-wide stays bare unless an extent says so.
SECTOR = (-97.25, -76.5, 24.25, 38.5)      # the Southeast, 20.75 deg
TIGHT = (-90.0, -80.0, 30.0, 36.0)         # 10 deg
CONUS = (-125.0, -66.0, 24.0, 50.0)        # 59 deg


def _axes_showing(extent):
    ax = mock.MagicMock()
    ax.get_extent.return_value = extent
    return ax


@pytest.fixture
def county_feature(monkeypatch):
    monkeypatch.setattr(wm, '_METAR_PLOTS', False)
    monkeypatch.setattr(wm, 'DRAW_US_COUNTIES', True)
    monkeypatch.setattr(wm, '_county_feature', lambda scale: object())


def test_the_shared_pass_leaves_a_sector_bare(county_feature):
    ax = _axes_showing(SECTOR)
    wm._draw_us_counties(ax)
    ax.add_feature.assert_not_called()


def test_the_shared_pass_draws_counties_at_the_tight_zoom(county_feature):
    ax = _axes_showing(TIGHT)
    wm._draw_us_counties(ax)
    assert ax.add_feature.called


def test_a_hazard_chart_keeps_its_counties_on_a_sector(county_feature):
    ax = _axes_showing(SECTOR)
    wm._draw_us_counties(ax, subject=True)
    assert ax.add_feature.called


def test_an_explicit_extent_keeps_its_counties_on_a_sector(county_feature):
    ax = _axes_showing(SECTOR)
    wm._draw_us_counties(ax, extent=SECTOR)
    assert ax.add_feature.called


def test_conus_wide_stays_bare_even_as_the_subject(county_feature):
    ax = _axes_showing(CONUS)
    wm._draw_us_counties(ax, subject=True)
    ax.add_feature.assert_not_called()


def test_the_wwa_and_md_charts_say_counties_are_the_subject():
    src = open(wm.__file__, encoding='utf-8').read()
    assert src.count("_draw_us_counties(ax, subject=True)") == 2

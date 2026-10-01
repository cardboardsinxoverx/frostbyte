"""With the station models up (--metar-plots), the gridded wind barbs, the
lattice temperature stamps and the county lines stand down for them
(weather_maps.stations_carry, 2026-10-01). Without them every layer draws as
before. The ten regional adapters gate the same two layers through the same
helper."""
import os as _os, sys as _sys
from unittest import mock

_here = _os.path.dirname(_os.path.abspath(__file__))
_fb_root = _os.path.dirname(_here)
for _p in (_fb_root, _here):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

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

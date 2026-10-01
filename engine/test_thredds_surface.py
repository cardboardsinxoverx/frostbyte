"""The THREDDS surface charts read their fields as windowed series.

_thredds_surface used to issue one NCSS request a frame for the whole CONUS
BOX at the model's native mesh -- 40 MB and ~48 s on the HRRR, paid by every
frame worker (2026-10-01: a sector fan lit one square every few minutes). It
now reads each field through _thredds_series: the sector box, the model
stride, the animation window once per piece, kept on disk, sliced per frame;
the windows come down side by side and the prefetch child replays them.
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
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import forecast_maps as fm

RUN = datetime(2026, 10, 1, 7, tzinfo=timezone.utc)
HRRR_NAMES = {           # the live NOAAPort feed, 2026-10-01: no 2 m RH
    'Temperature_height_above_ground',
    'Dewpoint_temperature_height_above_ground',
    'u-component_of_wind_height_above_ground',
    'v-component_of_wind_height_above_ground',
    'Pressure_reduced_to_MSL_msl',
}


def _entry(var, hours):
    """A _thredds_series reply: record i holds the value i for ``var``'s
    first letter, on a 4x6 mesh."""
    ny, nx = 4, 6
    lon, lat = np.meshgrid(np.linspace(-98, -76, nx), np.linspace(24, 38, ny))
    fields = np.stack([np.full((ny, nx), float(h), dtype='float32')
                       for h in hours])
    return {'var': var, 'times': [RUN + timedelta(hours=h) for h in hours],
            'bounds': None, 'fields': fields, 'lat2d': lat, 'lon2d': lon}


@pytest.fixture
def hrrr_piece(monkeypatch):
    """forecast_maps aimed at an HRRR F001-F018 piece, UCAR unreachable."""
    monkeypatch.setattr(fm, 'MODEL', 'hrrr')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'HOURS_SPAN', (RUN + timedelta(hours=1),
                                           RUN + timedelta(hours=18)))
    monkeypatch.setattr(fm, 'FHR', 6)
    monkeypatch.setattr(fm, 'VALID_DT', RUN + timedelta(hours=6))
    monkeypatch.setattr(fm, '_ds_variables', lambda fresh=False: set(HRRR_NAMES))
    monkeypatch.setattr(fm, '_active_catalog', lambda: 'cat://hrrr')
    monkeypatch.setattr(fm, '_series_prefetch', lambda specs: None)
    fm._SFC_CHECKED.clear()

    class NoUCAR:
        def __init__(self, *a, **k):
            raise AssertionError("the surface fetch opened UCAR's catalog itself")
    monkeypatch.setattr(fm, 'TDSCatalog', NoUCAR)
    calls = []

    def fake_series(varnames, need_bounds=False, stride=None, vlevel=None):
        calls.append((tuple(varnames), need_bounds, stride, vlevel))
        var = fm._find_var(HRRR_NAMES, varnames)
        return None if var is None else _entry(var, range(1, 19))
    monkeypatch.setattr(fm, '_thredds_series', fake_series)
    return calls


def test_each_surface_field_is_a_pinned_windowed_series(hrrr_piece):
    raw = fm._thredds_surface([-97.25, -76.5, 24.25, 38.5])
    asked = {c[0][0]: c for c in hrrr_piece}
    # 2 m fields pinned at 2 m, the wind at 10 m, the MSLP unpinned
    assert asked['Temperature_height_above_ground'][3] == 2.0
    assert asked['Dewpoint_temperature_height_above_ground'][3] == 2.0
    assert asked['u-component_of_wind_height_above_ground'][3] == 10.0
    assert asked['v-component_of_wind_height_above_ground'][3] == 10.0
    assert asked['Pressure_reduced_to_MSL_msl'][3] is None
    # instantaneous series (the window, not the whole posted axis)
    assert all(c[1] is False for c in hrrr_piece)
    # the F006 record, sliced out of the window
    for k in ('t_k', 'dp_k', 'u_ms', 'v_ms', 'p_pa'):
        assert raw[k].shape == (4, 6)
        assert float(raw[k][0, 0]) == 6.0
    assert raw['rh'] is None                     # the feed has no 2 m RH...
    assert not any(c[0] == ('Relative_humidity_height_above_ground',)
                   for c in hrrr_piece)         # ...and it was not asked for
    assert raw['lat2d'].shape == raw['lon2d'].shape == (4, 6)


def test_an_hour_the_run_does_not_reach_is_a_skipped_frame(hrrr_piece, monkeypatch):
    monkeypatch.setattr(fm, 'FHR', 24)
    monkeypatch.setattr(fm, 'VALID_DT', RUN + timedelta(hours=24))
    with pytest.raises(RuntimeError, match=r"F024 .* is not in this run .* skipping frame"):
        fm._thredds_surface([-97.25, -76.5, 24.25, 38.5])


def test_a_missing_name_rereads_the_catalog_once_per_process(monkeypatch, hrrr_piece):
    reads = []

    def ds_vars(fresh=False):
        reads.append(fresh)
        return set(HRRR_NAMES)
    monkeypatch.setattr(fm, '_ds_variables', ds_vars)
    fm._SFC_CHECKED.clear()
    for _ in range(3):                      # three frames of one worker
        fm._thredds_surface([-97.25, -76.5, 24.25, 38.5])
    assert reads.count(True) == 1, reads


def test_series_prefetch_pulls_side_by_side_and_series_consumes_them(monkeypatch, tmp_path):
    """Two pending series -> two parallel pulls into _S2D_RAW; _thredds_series
    then decodes those bytes instead of asking UCAR again, and files them."""
    import fb_fcst_cache
    monkeypatch.setattr(fb_fcst_cache, 'DISABLED', False)
    monkeypatch.setattr(fb_fcst_cache, 'CACHE_ROOT', str(tmp_path))
    monkeypatch.setattr(fm, 'MODEL', 'hrrr')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'HOURS_SPAN', (RUN + timedelta(hours=1),
                                           RUN + timedelta(hours=18)))
    monkeypatch.setattr(fm, 'VALID_DT', RUN + timedelta(hours=6))
    monkeypatch.setattr(fm, '_ds_variables', lambda fresh=False: set(HRRR_NAMES))
    monkeypatch.setattr(fm, '_active_catalog', lambda: 'cat://hrrr')
    monkeypatch.setattr(fm, '_fetch_box',
                        lambda cushion=1.5: dict(north=40, south=22.75,
                                                 west=-98.75, east=-75))
    monkeypatch.setenv('FB_NCSS_PARALLEL', '3')
    fm._S2D_RAW.clear()
    fm._S2D_CACHE.clear()

    pulls = []

    class FakeDS:
        variables = set(HRRR_NAMES)

        def query(self):
            class Q:
                def __getattr__(self, name):          # every query setter
                    return lambda *a, **k: None
            return Q()

        def get_data_raw(self, q):
            return b'RAW' + bytes(1100)      # past the cache's 1 KB floor

    class FakeCat:
        def __init__(self, url):
            pulls.append(url)
            self.datasets = [type('D', (), {'subset': lambda self_: FakeDS()})()]
    monkeypatch.setattr(fm, 'TDSCatalog', FakeCat)

    decoded = []

    def fake_open(raw):
        decoded.append(raw)
        import netCDF4
        # a real netCDF the decoder can read: one var, 18 times, a 2x3 mesh
        tf = str(tmp_path / f'r{len(decoded)}.nc')
        ds = netCDF4.Dataset(tf, 'w')
        ds.createDimension('time', 18)
        ds.createDimension('y', 2)
        ds.createDimension('x', 3)
        t = ds.createVariable('time', 'f8', ('time',))
        t.units = f'hours since {RUN:%Y-%m-%d %H:%M:%S}'
        t[:] = np.arange(1, 19)
        ds.createVariable('lat', 'f4', ('y', 'x'))[:] = np.ones((2, 3)) * 30
        ds.createVariable('lon', 'f4', ('y', 'x'))[:] = np.ones((2, 3)) * -85
        for var in HRRR_NAMES:
            v = ds.createVariable(var, 'f4', ('time', 'y', 'x'))
            v[:] = np.arange(1, 19)[:, None, None]
        ds.close()
        return netCDF4.Dataset(tf), None
    monkeypatch.setattr(fm, '_open_nc_bytes', fake_open)

    t_spec = (['Temperature_height_above_ground'], None, 2.0)
    p_spec = (['Pressure_reduced_to_MSL_msl'], None, None)
    fm._series_prefetch([t_spec, p_spec])
    assert len(pulls) == 2 and len(fm._S2D_RAW) == 2

    e = fm._thredds_series(t_spec[0], need_bounds=False, vlevel=2.0)
    assert e is not None and e['fields'].shape == (18, 2, 3)
    assert len(pulls) == 2                       # no third trip to UCAR
    assert len(fm._S2D_RAW) == 1                 # the pull was consumed...
    assert any(p.suffix == '.nc' for p in tmp_path.rglob('ncss-*.nc'))  # ...and filed
    # a second ask for a series already pulled or cached does not pull again
    fm._series_prefetch([t_spec, p_spec])
    assert len(pulls) == 2

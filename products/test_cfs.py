"""CFSv2 seasonal products: the logic that decides WHAT gets fetched and WHAT
it is differenced against.

Offline by design. The rendering is checked by running the products; what is
pinned here is the arithmetic underneath them, because every one of these is a
mistake that produces a plausible-looking chart with the wrong numbers on it:

  * a lead index off by one silently differences September against October's
    normal, which on a seasonal map reads as a perfectly believable anomaly;
  * a member whose init month differs from the ensemble's (an ensemble
    assembled across a month boundary) needs ITS OWN climatology, not the
    newest member's;
  * the .idx parser has to survive the sub-message rows (36.1/36.2) that share
    one offset in the CFS flux files, or every byte range after them is wrong;
  * the Niño box has to be weighted by latitude and masked to water.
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
import pytest
import xarray as xr

import cfs_common as C


# ---------------------------------------------------------------- months ---
def test_add_months_crosses_the_year():
    assert C.add_months("202608", 1) == "202609"
    assert C.add_months("202611", 2) == "202701"
    assert C.add_months("202601", -1) == "202512"
    assert C.add_months("202612", 8) == "202708"


def test_month_diff_is_the_lead_index():
    assert C.month_diff("202608", "202609") == 1
    assert C.month_diff("202612", "202703") == 3
    assert C.month_diff("202609", "202608") == -1


def test_season_label_is_the_three_letter_code():
    assert C.season_label(["202609", "202610", "202611"]) == "SON 2026"
    assert C.season_label(["202612", "202701", "202702"]) == "DJF 2027"
    # A span that isn't a season falls back to a plain range rather than
    # inventing a code.
    assert "–" in C.season_label(["202609", "202610"])


# ------------------------------------------------------------- idx parse ---
FLUX_IDX = """1:0:d=2026080600:UFLX:surface:0-1 month ave fcst:
31:1977015:d=2026080600:PRATE:surface:0-1 month ave fcst:
36.1:2137354:d=2026080600:UGRD:10 m above ground:0-1 month ave fcst:
36.2:2137354:d=2026080600:VGRD:10 m above ground:0-1 month ave fcst:
37:2287793:d=2026080600:TMP:2 m above ground:0-1 month ave fcst:
38:2352588:d=2026080600:SPFH:2 m above ground:0-1 month ave fcst:
"""


def test_parse_idx_reads_var_level_and_extent():
    rows = C.parse_idx(FLUX_IDX)
    by_key = {(v, lv): (off, end) for off, v, lv, _tr, end in rows}
    off, end = by_key[('TMP', '2 m above ground')]
    assert off == 2287793
    assert end == 2352587            # runs to the byte before the next record


def test_parse_idx_survives_shared_offset_submessages():
    """36.1 and 36.2 share an offset. If the end of a record were taken from
    the literal next line, the UGRD record would come out zero-length and the
    range GET would return nothing decodable."""
    rows = C.parse_idx(FLUX_IDX)
    ugrd = [r for r in rows if r[1] == 'UGRD'][0]
    off, end = ugrd[0], ugrd[4]
    assert off == 2137354
    assert end == 2287792            # skips the twin, ends at the NEXT offset
    assert end > off


def test_parse_idx_last_record_is_open_ended():
    rows = C.parse_idx(FLUX_IDX)
    assert rows[-1][4] is None       # None -> 'bytes=off-' (to EOF)


def test_parse_idx_ignores_junk_lines():
    assert C.parse_idx("not an idx line\n\n") == []


# --------------------------------------------------------- upload extent ---
TS_IDX_PARTIAL = """1:0:d=2026080618:TMP:surface:6 hour fcst:
2:84421:d=2026080618:TMP:surface:12 hour fcst:
3:159636:d=2026080618:TMP:surface:1080 hour fcst:
"""
TS_IDX_COMPLETE = TS_IDX_PARTIAL + \
    "4:240000:d=2026080618:TMP:surface:7176 hour fcst:\n"


def test_idx_max_step_reports_how_far_the_upload_reached():
    """THE BUG THIS PINS. A CFS time-series file is uploaded over ~an hour and
    its .idx grows with it, so a run that has only posted six weeks advertises a
    perfectly well-formed index covering six weeks. Taking that at face value
    produced a six-week chart labelled as a 26-week one. The last record's
    forecast hour is the only honest completeness signal."""
    assert C.idx_max_step(TS_IDX_PARTIAL) == 1080          # ~6 weeks
    assert C.idx_max_step(TS_IDX_COMPLETE) == 7176         # the full 9 months
    assert C.idx_max_step(TS_IDX_PARTIAL) < 26 * 168       # short of a request
    assert C.idx_max_step(TS_IDX_COMPLETE) >= 26 * 168


def test_idx_max_step_ignores_monthly_average_timeranges():
    """The monthly files say '0-1 month ave fcst', which carries no forecast
    hour — it must not be misread as an hour count."""
    assert C.idx_max_step(FLUX_IDX) == 0


# ----------------------------------------------------------- climatology ---
def test_field_spec_units_convert_to_plot_units():
    """The GRIB is Kelvin and kg/m²/s; the plots are °C and mm/day. The
    climatology offsets have to agree with those conversions or the anomaly is
    off by 273 K / a factor of 86400."""
    assert C.FIELDS['t2m']['to_plot'](np.array([273.15])) == pytest.approx([0.0])
    assert C.FIELDS['prate']['to_plot'](np.array([1.0])) == pytest.approx([86400.0])
    # tmp2m/tmpsfc climatology files are Kelvin -> shifted; prate is already
    # mm/day in the CPC file -> not scaled.
    assert C.FIELDS['t2m']['clim_offset'] == -273.15
    assert C.FIELDS['prate']['clim_offset'] == 0.0


def test_z500_has_no_model_climatology():
    """CPC publishes no CFSv2 climatology for heights, which is what sends
    z500 down the reanalysis-fallback path (and earns it the caveat chip)."""
    assert C.FIELDS['z500']['nmme'] is None
    assert C.FIELDS['t2m']['nmme'] == 'tmp2m'
    assert C.FIELDS['sst']['nmme'] == 'tmpsfc'


def _fake_clim(value):
    """A 1° global climatology field holding one constant."""
    lat = np.arange(-90, 91, 1.0)
    lon = np.arange(0, 360, 1.0)
    return xr.DataArray(np.full((lat.size, lon.size), float(value)),
                        coords={'latitude': lat, 'longitude': lon},
                        dims=('latitude', 'longitude'))


def _fake_member(init, lead, value):
    """One member on a coarse model-like grid, in plot units."""
    lat = np.arange(-88, 89, 2.0)
    lon = np.arange(0, 360, 2.0)
    da = xr.DataArray(np.full((lat.size, lon.size), float(value)),
                      coords={'latitude': lat, 'longitude': lon},
                      dims=('latitude', 'longitude'))
    return dict(init=init, member=1, lead=lead, data=da)


def test_member_anomaly_uses_that_members_own_init_month_and_lead(monkeypatch):
    """The pin that matters most. Two members from either side of a month
    boundary target the SAME month at DIFFERENT leads, and each has to be
    differenced against its own (init month, lead) normal."""
    from datetime import datetime, timezone
    seen = []

    def fake_clim(field, init_month, lead):
        seen.append((field, init_month, lead))
        # Distinct normals so a mix-up shows up in the anomaly value.
        return _fake_clim(10.0 if (init_month, lead) == (8, 1) else 30.0)

    monkeypatch.setattr(C, 'cfs_climatology', fake_clim)

    aug = datetime(2026, 8, 31, 0, tzinfo=timezone.utc)   # Sep target = lead 1
    sep = datetime(2026, 9, 1, 0, tzinfo=timezone.utc)    # Sep target = lead 0
    a = C.member_anomaly('t2m', _fake_member(aug, 1, 25.0))
    b = C.member_anomaly('t2m', _fake_member(sep, 0, 25.0))

    assert ('t2m', 8, 1) in seen and ('t2m', 9, 0) in seen
    assert float(a.mean()) == pytest.approx(15.0, abs=1e-6)   # 25 - 10
    assert float(b.mean()) == pytest.approx(-5.0, abs=1e-6)   # 25 - 30


def _fake_member_with_stamps(init, lead, value):
    """A member carrying the scalar coords cfgrib attaches to every GRIB
    record (time/step/valid_time/surface), as the real fetch path produces."""
    m = _fake_member(init, lead, value)
    m['data'] = m['data'].assign_coords(
        time=np.datetime64(init.replace(tzinfo=None), 'ns'),
        step=np.timedelta64(0, 'ns'), surface=0.0)
    return m


def test_masked_members_from_different_inits_still_concat(monkeypatch):
    """THE BUG THIS PINS. The land mask is fetched from ONE member and carries
    that member's `time`. xarray drops a conflicting scalar coord in a binary
    op, so `anom.where(mask)` silently stripped `time` from every member whose
    init differed from the mask's — leaving an ensemble half with `time` and
    half without, which xr.concat then refuses outright. Invisible while every
    member came from one cycle-day; a hard failure the moment the walk-back
    crossed midnight, i.e. at exactly the long leads that need the lagged
    members most."""
    from datetime import datetime, timezone
    monkeypatch.setattr(C, 'cfs_climatology', lambda *a, **k: _fake_clim(10.0))
    land = _fake_clim(0.0).assign_coords(          # mask from the NEWEST member
        time=np.datetime64('2026-08-07T00:00:00', 'ns'), surface=0.0)
    members = [
        _fake_member_with_stamps(datetime(2026, 8, 7, tzinfo=timezone.utc), 1, 25.0),
        _fake_member_with_stamps(datetime(2026, 8, 6, tzinfo=timezone.utc), 1, 26.0),
        _fake_member_with_stamps(datetime(2026, 8, 5, tzinfo=timezone.utc), 1, 27.0),
    ]
    anoms = [C.member_anomaly('sst', m, land=land) for m in members]
    coordsets = {tuple(sorted(a.coords)) for a in anoms}
    assert len(coordsets) == 1, f"members disagree on coords: {coordsets}"
    assert coordsets.pop() == ('latitude', 'longitude')
    stacked = xr.concat(anoms, dim='_mem').mean('_mem')       # must not raise
    assert float(stacked.mean()) == pytest.approx(16.0, abs=1e-6)


def test_bare_strips_only_the_scalar_metadata():
    da = _fake_clim(1.0).assign_coords(
        time=np.datetime64('2026-08-07T00:00:00', 'ns'), surface=0.0)
    out = C._bare(da)
    assert tuple(sorted(out.coords)) == ('latitude', 'longitude')
    assert out.shape == da.shape                  # data untouched


def test_member_anomaly_refuses_a_field_with_no_model_climatology(monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(C, 'cfs_climatology', lambda *a, **k: None)
    m = _fake_member(datetime(2026, 8, 6, tzinfo=timezone.utc), 1, 5600.0)
    with pytest.raises(ValueError):
        C.member_anomaly('z500', m)


# -------------------------------------------------------------- box mean ---
def test_box_mean_is_latitude_weighted():
    """A cosine-weighted mean over a band has to weight the equator above the
    edges; a plain mean would report a different number for the same field."""
    lat = np.arange(-10, 11, 1.0)
    lon = np.arange(180, 241, 1.0)
    # Field that varies only with latitude, symmetric about the equator.
    vals = np.tile((np.abs(lat) / 10.0)[:, None], (1, lon.size))
    da = xr.DataArray(vals, coords={'latitude': lat, 'longitude': lon},
                      dims=('latitude', 'longitude'))
    weighted = C.box_mean(da, (-5.0, 5.0, 190.0, 240.0))
    plain = float(da.sel(latitude=slice(-5, 5),
                         longitude=slice(190, 240)).mean())
    assert weighted < plain          # equator (value 0) carries more weight
    assert 0.0 < weighted < 0.5


def test_box_mean_drops_land_when_masked():
    lat = np.arange(-10, 11, 1.0)
    lon = np.arange(180, 241, 1.0)
    da = xr.DataArray(np.full((lat.size, lon.size), 2.0),
                      coords={'latitude': lat, 'longitude': lon},
                      dims=('latitude', 'longitude'))
    # Half the box is land, and the land half holds a wild "skin temperature".
    da = da.copy()
    da.values[:, :30] = 50.0
    land = xr.DataArray(np.concatenate([np.ones((lat.size, 30)),
                                        np.zeros((lat.size, lon.size - 30))],
                                       axis=1),
                        coords={'latitude': lat, 'longitude': lon},
                        dims=('latitude', 'longitude'))
    assert C.box_mean(da, (-5.0, 5.0, 190.0, 240.0), land=land) == \
        pytest.approx(2.0, abs=1e-6)


def test_nino_boxes_match_the_published_definitions():
    assert C.NINO_BOXES['3.4'] == (-5.0, 5.0, 190.0, 240.0)   # 5S-5N, 170W-120W
    assert C.NINO_BOXES['4'] == (-5.0, 5.0, 160.0, 210.0)     # 5S-5N, 160E-150W
    assert C.NINO_BOXES['1+2'] == (-10.0, 0.0, 270.0, 280.0)  # 10S-0, 90W-80W


# ------------------------------------------------------------- lon wrap ----
def test_wrap_lon_closes_the_globe():
    """Without the wrap column, interpolating a 0-359 field onto a finer grid
    NaNs the strip between the last source longitude and 360."""
    da = _fake_clim(1.0)
    wrapped = C._wrap_lon(da)
    assert float(wrapped.longitude[-1]) == pytest.approx(360.0)
    assert wrapped.sizes['longitude'] == da.sizes['longitude'] + 1


def test_wrap_lon_leaves_a_regional_field_alone():
    lat = np.arange(-10, 11, 1.0)
    lon = np.arange(180, 241, 1.0)          # a sector, not a globe
    da = xr.DataArray(np.zeros((lat.size, lon.size)),
                      coords={'latitude': lat, 'longitude': lon},
                      dims=('latitude', 'longitude'))
    assert C._wrap_lon(da).sizes['longitude'] == lon.size


# --------------------------------------------------- observed Niño series ---
WEEKLY_SAMPLE = """ Weekly SST data starts week centered on 2Sept1981

                Nino1+2      Nino3        Nino34        Nino4
 Week          SST SSTA     SST SSTA     SST SSTA     SST SSTA
 06JAN2021     23.1-0.8     24.7-0.8     25.5-1.1     27.1-1.2
 29JUL2026     25.4 4.1     28.3 2.8     29.4 2.3     29.7 1.0
"""


def test_weekly_parser_survives_runtogether_negative_anomalies():
    """THE BUG THIS PINS. CPC prints a negative weekly anomaly flush against
    the SST before it — '23.1-0.8' is two numbers. Splitting the row on
    whitespace yields four tokens instead of eight, so every box after the
    first silently reads the wrong column and the plume's observed tail plots
    a different Niño region than its label claims."""
    import cfs_plume as P
    assert len(" 06JAN2021     23.1-0.8     24.7-0.8".split()) < 5   # the trap
    _d, v = P.parse_weekly(WEEKLY_SAMPLE, '3.4')
    assert list(np.round(v, 2)) == [-1.1, 2.3]


def test_weekly_parser_uses_the_weekly_column_order():
    """Monthly runs 1+2, 3, 4, 3.4 (3.4 LAST); weekly runs 1+2, 3, 34, 4 (3.4
    THIRD). Reusing the monthly indices here would put Niño-4 on a chart
    labelled Niño-3.4."""
    import cfs_plume as P
    latest = {b: P.parse_weekly(WEEKLY_SAMPLE, b)[1][-1]
              for b in ('1+2', '3', '3.4', '4')}
    assert latest == pytest.approx({'1+2': 4.1, '3': 2.8, '3.4': 2.3, '4': 1.0})
    # ... and the two files genuinely disagree about where 3.4 lives.
    assert P._OBS_PAIR_WEEKLY['3.4'] == 2
    assert P._OBS_COL['3.4'] == 9


def test_weekly_parser_ignores_headers_and_junk():
    import cfs_plume as P
    d, v = P.parse_weekly("header text\n\n  not a row\n", '3.4')
    assert d == [] and v.size == 0


def test_weekly_dates_parse_as_week_centres():
    import cfs_plume as P
    d, _v = P.parse_weekly(WEEKLY_SAMPLE, '3.4')
    assert [x.strftime("%Y-%m-%d") for x in d] == ["2021-01-06", "2026-07-29"]


# ------------------------------------------------------------ map wiring ---
def test_map_targets_span_the_requested_season():
    import cfs_maps as M
    from datetime import datetime, timezone
    cyc = datetime(2026, 8, 6, 12, tzinfo=timezone.utc)
    assert M.targets_for(cyc, 1, 1) == ["202609"]
    assert M.targets_for(cyc, 1, 3) == ["202609", "202610", "202611"]
    assert M.targets_for(cyc, 0, 1) == ["202608"]      # the partial init month


def test_map_period_label_flags_the_partial_init_month():
    import cfs_maps as M
    from datetime import datetime, timezone
    cyc = datetime(2026, 8, 6, 12, tzinfo=timezone.utc)
    assert "PARTIAL" in M._period_label(cyc, ["202608"], 0)
    assert "PARTIAL" not in M._period_label(cyc, ["202609"], 1)
    assert "SON 2026" in M._period_label(
        cyc, ["202609", "202610", "202611"], 1)


def test_every_map_region_has_an_extent_and_a_name():
    import cfs_maps as M
    for key, spec in M.REGIONS.items():
        assert len(spec['extent']) == 4, key
        assert spec['name'], key
        # Polar keys have to exist in anomaly_maps too — that module's own
        # REGIONS is what _make_disc reads its geometry from.
        if spec.get('polar'):
            import anomaly_maps
            assert key in anomaly_maps.REGIONS, key


def test_auto_scale_picks_a_rung_that_covers_the_field():
    import cfs_maps as M
    small = np.full((10, 10), 0.4)
    big = np.full((10, 10), 3.9)
    assert M._auto_scale('t2m', small)[0] <= 2
    assert M._auto_scale('t2m', big)[0] >= 4
    # An all-NaN field falls back to the top rung instead of raising.
    assert M._auto_scale('t2m', np.full((4, 4), np.nan)) == \
        M.SPEC['t2m']['ladder'][-1]

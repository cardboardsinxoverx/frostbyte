"""FrostByte — a Skew-T anywhere, not only where BUFKIT has a site.

WHY THIS EXISTS. Every sounding FrostByte could draw was anchored to a BUFKIT
site: `skewt.py` fetches a site's profile, and the mesoanalysis right-click
snapped the point you actually clicked to the nearest one — up to 250 km away,
and *nothing at all* outside CONUS, because BUFKIT is a US product. Right-click
over the North Sea on the Europe sector and the honest answer was "no site
within range." That is a strange thing for a workbench that just drew you a
500 mb chart of the place.

So this module reads the model column at the coordinate itself, off the same
THREDDS/NCSS servers `cross_section.py` already uses, and hands back the tidy
DataFrame `skewt.py` plots. Same plot, same parameters, arbitrary location.

WHAT IT IS NOT. This does not replace the BUFKIT path and should not. A BUFKIT
profile is written on the model's NATIVE levels — tens of them stacked through
the boundary layer, which is where the cap, the inversion and the parcel's fate
actually live. What NCSS serves is the ISOBARIC column: 25 hPa apart, roughly
ten levels in the lowest 250 hPa. For CAPE, CIN and inversion structure the
BUFKIT sounding is the better instrument, and where one is close by it is the
one to read. This is for everywhere else, and for when you mean THIS point
rather than the airport an hour up the road.

THE SURFACE IS GRAFTED ON, AND IT HAS TO BE. An isobaric column has no surface.
Its lowest above-ground level is wherever the next 25 hPa boundary happens to
fall — at Rome, Georgia the surface is 989 hPa and the lowest GFS level above
it is 975 hPa, so a "surface based" parcel would start 350 m up, in air that
has already been lifted. Measured that way SBCAPE read 10 J/kg on a profile
whose real value was near 700. So the 2 m temperature, the 2 m dewpoint and the
10 m wind are fetched separately and spliced onto the bottom of the column at
the surface pressure. Without that this module would produce plausible-looking
soundings with badly wrong parcel numbers, which is worse than producing none.

WHY NOT HRRR. Its THREDDS feed carries five isobaric levels for these fields —
enough for the cross-section's flight levels, not remotely enough for a
sounding. RAP covers North America at 13 km; GFS covers the planet. Those two.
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
import io
import logging
import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

log = logging.getLogger("fb_point_sounding")

# The isobaric fields a Skew-T needs, and the surface fields spliced under them.
# Deliberately NOT imported from cross_section.MODELS: that table is tuned for a
# cross-section (it carries HRRR, which is unusable here, and none of the 2 m /
# 10 m fields the surface splice depends on). The catalog URLs are the same
# THREDDS collections.
_ISOBARIC = ('Geopotential_height_isobaric', 'Temperature_isobaric',
             'u-component_of_wind_isobaric', 'v-component_of_wind_isobaric')

MODELS = {
    # RAP first: 13 km beats a quarter degree wherever it reaches, and it runs
    # hourly. Its THREDDS grid covers most of North America, not just CONUS.
    'rap': {
        'catalog': 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/catalog.xml',
        'title': 'RAP 13 km',
        # Inset from the true grid edge: a column pulled from the outermost
        # rows is boundary-relaxation zone, not a forecast worth reading.
        'bounds': (17.0, 57.0, -139.0, -58.0),
    },
    'gfs': {
        'catalog': 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/catalog.xml',
        'title': 'GFS 0.25°',
        'bounds': None,                       # global
    },
}
MODEL_ORDER = ('rap', 'gfs')

_NCSS_CACHE = {}


def model_for(lat, lon, want=None):
    """The best model covering a point: RAP where it reaches, else GFS.

    `want` names one explicitly and is returned as-is when it covers the point,
    so an explicit choice is honored rather than quietly upgraded — but a
    request for RAP over Norway still has to fail loudly rather than hand back
    a column from the edge of its grid."""
    if want:
        want = want.lower()
        if want not in MODELS:
            raise ValueError(f"No point soundings from {want.upper()}; "
                             f"choose from {', '.join(m.upper() for m in MODEL_ORDER)}.")
        if not _covers(want, lat, lon):
            raise ValueError(
                f"{MODELS[want]['title']} does not cover "
                f"{format_point(lat, lon)}.")
        return want
    for mdl in MODEL_ORDER:
        if _covers(mdl, lat, lon):
            return mdl
    return 'gfs'


def _covers(model, lat, lon):
    b = MODELS[model]['bounds']
    if b is None:
        return True
    lat_min, lat_max, lon_min, lon_max = b
    lon180 = ((float(lon) + 180.0) % 360.0) - 180.0
    return lat_min <= float(lat) <= lat_max and lon_min <= lon180 <= lon_max


def format_point(lat, lon):
    """A coordinate as a forecaster writes it. Doubles as the station label on
    the plot header AND, through the title, as part of the saved filename —
    which is why it carries no degree sign, comma or slash: skewt.py builds
    `skewt_<title>.png` out of this, and a file called
    `skewt_34.26°N,_85.17°W_...png` is a thing no shell pipeline wants to
    meet."""
    return (f"{abs(lat):.2f}{'N' if lat >= 0 else 'S'} "
            f"{abs(lon):.2f}{'E' if lon >= 0 else 'W'}")


def parse_point(text):
    """'34.257,-85.165' -> (34.257, -85.165), or None if it isn't a coordinate.

    This is what lets `skewt.py` take a coordinate anywhere it takes a station
    code, without a separate flag: a token with a comma and two numbers in
    range is a point, and everything else is a station."""
    if text is None:
        return None
    raw = str(text).strip().strip('()')
    for sep in (',', '/'):
        if sep in raw:
            bits = [b.strip() for b in raw.split(sep)]
            if len(bits) != 2:
                return None
            try:
                lat, lon = float(bits[0]), float(bits[1])
            except ValueError:
                return None
            if -90.0 <= lat <= 90.0 and -360.0 <= lon <= 360.0:
                return lat, ((lon + 180.0) % 360.0) - 180.0
            return None
    return None


# ===========================================================================
# FETCH
# ===========================================================================
def _ncss(model):
    """The model's 'Best' NCSS endpoint, resolved once per process.

    The catalog round trip is a second or two and the endpoint does not move
    within a run; a plume of forecast hours would otherwise pay for it once
    per hour requested."""
    if model in _NCSS_CACHE:
        return _NCSS_CACHE[model]
    from siphon.catalog import TDSCatalog
    from siphon.ncss import NCSS
    cat = TDSCatalog(MODELS[model]['catalog'])
    # 'Best' merges every retained run onto one valid-time axis, so a single
    # query resolves analysis and forecast alike.
    best = next((n for n in cat.datasets if 'Best' in n), None)
    ds = cat.datasets[best] if best else list(cat.datasets.values())[0]
    _NCSS_CACHE[model] = NCSS(ds.access_urls['NetcdfSubset'])
    return _NCSS_CACHE[model]


def _point_query(ncss, lat, lon, when, variables):
    """One NCSS point request. `variables` must share a vertical geometry —
    NCSS refuses to write a 2 m field and an isobaric column into the same
    netCDF file ('variables with different feature types'), which is why the
    surface splice below asks for its fields one at a time."""
    import xarray as xr
    q = ncss.query()
    q.lonlat_point(float(lon), float(lat))
    q.time(when.replace(tzinfo=None) if when.tzinfo else when)
    q.variables(*variables).accept('netcdf4')
    return xr.open_dataset(io.BytesIO(ncss.get_data_raw(q)))


def _first(ds, name):
    """The value of a point variable, taking the LOWEST level when the server
    returns several. GFS answers a 2 m temperature request with 2/80/100 m and
    a 10 m wind request with seven heights; the bottom one is the one being
    asked for."""
    arr = np.asarray(ds[name].values, dtype=float).reshape(-1)
    arr = arr[np.isfinite(arr)]
    return float(arr[0]) if arr.size else None


def _surface_level(ncss, lat, lon, when):
    """Surface pressure, and the 2 m / 10 m state to splice onto the column.

    Returns (p_sfc_hpa, level_dict_or_None). The pressure is worth having on
    its own even when the near-surface fields fail: it is what trims the
    below-ground levels off the bottom of an isobaric column.
    """
    p_sfc = None
    try:
        ds = _point_query(ncss, lat, lon, when, ['Pressure_surface'])
        pa = _first(ds, 'Pressure_surface')
        p_sfc = pa / 100.0 if pa else None
    except Exception as e:                                # noqa: BLE001
        log.info("no surface pressure at the point (%s); keeping every "
                 "isobaric level", type(e).__name__)

    # One request per field: they sit at different heights above ground, and
    # NCSS treats each height as its own feature type.
    got = {}
    for key, name in (('t', 'Temperature_height_above_ground'),
                      ('rh', 'Relative_humidity_height_above_ground'),
                      ('u', 'u-component_of_wind_height_above_ground'),
                      ('v', 'v-component_of_wind_height_above_ground')):
        try:
            got[key] = _first(_point_query(ncss, lat, lon, when, [name]), name)
        except Exception as e:                            # noqa: BLE001
            log.info("surface field %s unavailable (%s)", name, type(e).__name__)
            got[key] = None

    if p_sfc is None or got.get('t') is None or got.get('rh') is None:
        # Without a surface temperature there is nothing to splice. The column
        # still plots; its parcel numbers are the ones the lowest isobaric
        # level supports, which is what the docstring warns about.
        return p_sfc, None

    from metpy.units import units
    import metpy.calc as mpcalc
    t_c = got['t'] - 273.15
    rh = min(max(got['rh'], 1.0), 100.0)
    td_c = float(mpcalc.dewpoint_from_relative_humidity(
        t_c * units.degC, rh * units.percent).m)
    return p_sfc, {'pressure': p_sfc, 'temperature': t_c,
                   'dewpoint': min(td_c, t_c),
                   'u': got.get('u') or 0.0, 'v': got.get('v') or 0.0}


# Dry gas constant and gravity, for the hypsometric step below the column.
_RD = 287.05
_G = 9.80665


def _surface_height(p_hpa, z_m, p_sfc, t_c=None, td_c=None):
    """Terrain height at the point, from the column's own geopotential heights.

    RAP's feed carries no Geopotential_height_surface, and the column already
    knows the answer — the height at which its own pressure reaches the surface
    value. Above the deepest level that is a log-p interpolation.

    BELOW it, it has to be an extrapolation, and that case is the COMMON one:
    the isobaric column stops at 1000 hPa, and anywhere near sea level the
    surface pressure is higher than that. Interpolating there silently clamps
    to the 1000 hPa height — at Berlin that returned 170 m for terrain that is
    nearer 40, which is not merely wrong but INVERTED: the spliced surface
    level would sit above the level above it, and every AGL quantity measured
    against that column (0-1 km shear, SRH, LCL height) would be measured off a
    height axis that runs backwards. So step down hypsometrically instead,
    over virtual temperature, which is what actually sets thickness."""
    order = np.argsort(p_hpa)
    p_sorted, z_sorted = p_hpa[order], z_m[order]
    if p_sfc <= p_sorted[-1]:
        return float(np.interp(math.log(p_sfc), np.log(p_sorted), z_sorted))

    p_ref, z_ref = float(p_sorted[-1]), float(z_sorted[-1])
    tv_k = None
    if t_c is not None:
        try:
            from metpy.units import units
            import metpy.calc as mpcalc
            if td_c is not None:
                w = mpcalc.mixing_ratio_from_relative_humidity(
                    p_sfc * units.hPa, t_c * units.degC,
                    mpcalc.relative_humidity_from_dewpoint(
                        t_c * units.degC, td_c * units.degC))
                tv_k = float(mpcalc.virtual_temperature(
                    t_c * units.degC, w).to('kelvin').m)
            else:
                tv_k = t_c + 273.15
        except Exception as e:                            # noqa: BLE001
            log.debug("virtual temperature for the surface step failed: %s", e)
    if tv_k is None or not math.isfinite(tv_k):
        tv_k = 288.15
    return z_ref - (_RD * tv_k / _G) * math.log(p_sfc / p_ref)


def point_profile(lat, lon, model=None, fhr=0, when=None):
    """The model column at (lat, lon), as skewt.py's DataFrame.

    Returns (df, valid_time, model_used). The frame carries exactly what the
    Skew-T and `fb_sounding.parameters` read: pressure(hPa) height(m)
    temperature(C) dewpoint(C) u/v(m/s) DRCT SKNT, plus latitude/longitude so
    `skewt.station_coordinates` can place a point that has no station entry.
    """
    mdl = model_for(lat, lon, model)
    if when is None:
        when = datetime.now(timezone.utc) + timedelta(hours=int(fhr or 0))
    ncss = _ncss(mdl)

    ds = _point_query(ncss, lat, lon, when, list(_ISOBARIC) + [_rh_var(mdl)])
    p_hpa = np.asarray(ds['altitude'].values, dtype=float) / 100.0
    t_c = np.asarray(ds['Temperature_isobaric'].values, dtype=float) - 273.15
    u = np.asarray(ds['u-component_of_wind_isobaric'].values, dtype=float)
    v = np.asarray(ds['v-component_of_wind_isobaric'].values, dtype=float)
    z_m = np.asarray(ds['Geopotential_height_isobaric'].values, dtype=float)
    td_c = _dewpoint_column(ds, mdl, t_c)

    valid = _valid_time(ds, when)

    rows = {'pressure': p_hpa, 'height': z_m, 'temperature': t_c,
            'dewpoint': np.minimum(td_c, t_c), 'u': u, 'v': v}
    df = pd.DataFrame(rows)

    p_sfc, sfc = _surface_level(ncss, lat, lon, when)
    if p_sfc is not None:
        # Below-ground levels are extrapolated fiction under terrain; a Skew-T
        # that plots them shows a profile continuing into the dirt.
        keep = df['pressure'] <= p_sfc + 0.1
        if keep.any():
            df = df[keep]
        if sfc is not None:
            sfc['height'] = _surface_height(p_hpa, z_m, p_sfc,
                                            sfc['temperature'], sfc['dewpoint'])
            df = pd.concat([df, pd.DataFrame([sfc])], ignore_index=True)

    df = (df.dropna(subset=['pressure', 'temperature'])
            .sort_values('pressure', ascending=False)
            .drop_duplicates(subset='pressure')
            .reset_index(drop=True))
    if len(df) < 5:
        raise ValueError(
            f"{MODELS[mdl]['title']} returned only {len(df)} usable levels at "
            f"{format_point(lat, lon)} — not a plottable sounding.")

    # Sorted by descending pressure, height must strictly INCREASE. Nothing in
    # the isobaric column can break that, but the spliced surface level is
    # computed rather than served, so it is the one row that could: a bad
    # terrain height would fold the height axis back on itself and every
    # AGL-referenced parameter would be integrated over it. Drop the splice
    # rather than plot a column that disagrees with itself.
    z = df['height'].to_numpy(dtype=float)
    if len(z) > 1 and z[1] <= z[0]:
        log.warning("surface splice at %.1f hPa came out at %.0f m, at or "
                    "above the %.0f hPa level's %.0f m — dropping it; the "
                    "sounding starts at the lowest isobaric level instead",
                    df['pressure'].iloc[0], z[0],
                    df['pressure'].iloc[1], z[1])
        df = df.iloc[1:].reset_index(drop=True)

    df['SKNT'] = np.hypot(df['u'], df['v']) * 1.943844
    df['DRCT'] = (270.0 - np.degrees(np.arctan2(df['v'], df['u']))) % 360.0
    df['latitude'] = float(lat)
    df['longitude'] = float(lon)
    log.info("%s point column at %s: %d levels, valid %s",
             MODELS[mdl]['title'], format_point(lat, lon), len(df),
             valid.strftime('%Y-%m-%d %HZ'))
    return df, valid, mdl


def _rh_var(model):
    return 'Relative_humidity_isobaric'


def _dewpoint_column(ds, model, t_c):
    """Dewpoint for the column. Both models here carry isobaric RH; the
    conversion is MetPy's so it matches every other moisture number in the
    suite."""
    from metpy.units import units
    import metpy.calc as mpcalc
    rh = np.asarray(ds['Relative_humidity_isobaric'].values, dtype=float)
    rh = np.clip(rh, 1.0, 100.0)
    return np.asarray(mpcalc.dewpoint_from_relative_humidity(
        t_c * units.degC, rh * units.percent).m, dtype=float)


def _valid_time(ds, fallback):
    """The valid time the server actually served, not the one asked for. The
    'Best' collection snaps a request to its nearest available hour, and the
    plot header has to say which hour that was."""
    try:
        raw = np.asarray(ds['time'].values).reshape(-1)[0]
        return pd.Timestamp(raw).to_pydatetime().replace(tzinfo=timezone.utc)
    except Exception:                                     # noqa: BLE001
        return fallback if fallback.tzinfo else fallback.replace(
            tzinfo=timezone.utc)


def main(argv=None):
    import argparse
    import json
    ap = argparse.ArgumentParser(
        description="Model sounding column at an arbitrary lat/lon")
    ap.add_argument("point", help="lat,lon (e.g. 34.257,-85.165)")
    ap.add_argument("--model", default=None, choices=list(MODELS))
    ap.add_argument("--fhr", type=int, default=0)
    ap.add_argument("--params", action="store_true",
                    help="also print severe parameters via fb_sounding")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    pt = parse_point(a.point)
    if pt is None:
        ap.error(f"'{a.point}' is not a lat,lon pair")
    df, valid, mdl = point_profile(pt[0], pt[1], a.model, a.fhr)
    print(f"{MODELS[mdl]['title']} at {format_point(*pt)} — "
          f"valid {valid:%Y-%m-%d %HZ}, {len(df)} levels")
    print(df[['pressure', 'height', 'temperature', 'dewpoint',
              'SKNT', 'DRCT']].to_string(
        index=False, float_format=lambda x: f"{x:8.1f}"))
    if a.params:
        import fb_sounding
        print(json.dumps(fb_sounding.parameters(df), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

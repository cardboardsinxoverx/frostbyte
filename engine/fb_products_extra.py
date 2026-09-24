"""The COD-menu products every GFS regional engine shares, stated once.

Evan, 2026-09-19, laid College of DuPage's model menus beside FrostByte's and
asked for the rows we did not carry. The single-level upper-air ones are the
same chart in every region -- one level of the blend through the engine's own
run_upper_air_pipeline -- and the ten regional engines each keep a private
run_<product> wrapper per chart, which is ten places to forget one. So the
NEW rows live in this table and each engine takes them with two lines:

    fb_products_extra.register(COMMANDS, _pipe, 'GFS Analysis — Europe: ')
    ... for name, help_text in [...] + fb_products_extra.parser_entries():

weather_maps.py (CONUS analysis) and forecast_maps.py keep literal wrappers of
their own on purpose: fb_meso_global's tripwire test reads the engine source
for each (level, variable, cmap) triple, and a table it cannot read is a
triple nothing pins. test_products_extra pins THIS table to those wrappers.

No engine import in here, so a test can read the table without a display or a
network.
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

# subcommand: (level_pa, variable, cmap, title tail, colorbar label,
#              levels as a callable, --help text)
UA_EXTRA = {
    'wind700': (70000, 'wind_speed', 'YlGn',
                '700-hPa Wind Speeds and Heights', 'Wind Speed (knots)',
                lambda: np.arange(20, 121, 10), '700 hPa wind speed'),
    'temp925': (92500, 'temperature', 'RdYlBu_r',
                '925-hPa Temperature and Heights', 'Temperature (°C)',
                lambda: np.arange(-24, 37, 3), '925 hPa temperature'),
    'tAdv700': (70000, 'temp_advection', 'RdBu_r',
                '700-hPa Temperature Advection and Heights',
                'Temperature Advection (K/hour)',
                lambda: np.arange(-3, 3.01, 0.25),
                '700 hPa temperature advection'),
    'vort700': (70000, 'vorticity', 'seismic',
                '700-hPa Relative Vorticity and Heights',
                'Vorticity ($10^{-5}$ s$^{-1}$)',
                lambda: np.linspace(-20, 20, 41),
                '700 hPa relative vorticity'),
    'vort850': (85000, 'vorticity', 'seismic',
                '850-hPa Relative Vorticity and Heights',
                'Vorticity ($10^{-5}$ s$^{-1}$)',
                lambda: np.linspace(-20, 20, 41),
                '850 hPa relative vorticity'),
    'omega500': (50000, 'vertical_velocity', 'RdBu',
                 '500-hPa Vertical Velocity and Heights',
                 'Vertical Velocity (\u03bcb/s, negative = ascent)',
                 lambda: np.linspace(-30, 30, 31),
                 '500 hPa vertical velocity (model omega)'),
    'omega700': (70000, 'vertical_velocity', 'RdBu',
                 '700-hPa Vertical Velocity and Heights',
                 'Vertical Velocity (\u03bcb/s, negative = ascent)',
                 lambda: np.linspace(-30, 30, 31),
                 '700 hPa vertical velocity (model omega)'),
    'omega850': (85000, 'vertical_velocity', 'RdBu',
                 '850-hPa Vertical Velocity and Heights',
                 'Vertical Velocity (\u03bcb/s, negative = ascent)',
                 lambda: np.linspace(-30, 30, 31),
                 '850 hPa vertical velocity (model omega)'),
    'hgtanom500': (50000, 'height_anomaly', 'RdBu_r',
                   '500-hPa Height Anomaly and Heights',
                   'Height Anomaly (dam, vs 1991-2020 daily mean)',
                   lambda: np.arange(-30, 31, 3),
                   '500 hPa height anomaly (vs 1991-2020 daily mean)'),
    'tanom850': (85000, 'temp_anomaly', 'RdBu_r',
                 '850-hPa Temperature Anomaly and Heights',
                 'Temperature Anomaly (\u00b0C, vs 1991-2020 daily mean)',
                 lambda: np.arange(-20, 21, 2),
                 '850 hPa temperature anomaly (vs 1991-2020 daily mean)'),
    'fronto850': (85000, 'frontogenesis', 'RdBu_r',
                  '850-hPa Frontogenesis and Heights',
                  'Frontogenesis (K/100km/3hr)',
                  lambda: np.linspace(-8, 8, 41), '850 hPa frontogenesis'),
}


# NASA GEOS's dust tracer (fb_geos) is GLOBAL, so every regional engine gets
# it -- and it is nobody's upper-air pipeline. The engine's own frame, hour
# and title habits are read off the module its _pipe lives in (every adapter
# carries FHR, VALID_DT, _fx_title and _fhr_tag under those names; the frame
# is wm.EXTENT, which each sets before it draws).
GEOS_EXTRA = {
    'geosdust': ('Surface Dust Concentration',
                 'NASA GEOS dust tracer: surface dust concentration'),
    'geosaod': ('Dust Optical Depth',
                'NASA GEOS dust tracer: dust optical depth'),
}


def geos_title(fx_title, prefix, tail):
    """'GFS Analysis — Mideast: ' -> 'NASA GEOS — Mideast: ...'; at a
    forecast hour the engine's own 'GFS F024 Forecast' becomes 'NASA GEOS
    Forecast' -- the F-number it carries is the GFS run's, and this chart is
    drawn for the VALID TIME from a run of its own (named in the source
    note)."""
    import re
    t = fx_title(prefix + tail)
    t = re.sub(r'^GFS F\d+ Forecast', 'NASA GEOS Forecast', t)
    return re.sub(r'^GFS Analysis', 'NASA GEOS', t)


def _geos_runner(pipe, prefix, sub):
    def run():
        import re
        import weather_maps as wm
        g = pipe.__globals__
        title = geos_title(g['_fx_title'], prefix, GEOS_EXTRA[sub][0])
        m = re.search(r'\u2014 ([^:]+):', title)
        slug = re.sub(r'[^a-z0-9]+', '', (m.group(1) if m else 'region').lower())
        fhr = int(g.get('FHR') or 0)
        valid = g.get('VALID_DT') if fhr > 0 else None
        wm.geos_dust_chart(sub, title, f"{sub}_{slug}{g['_fhr_tag']()}",
                           valid=valid)
    return run


# FORECAST SNOWFALL for the regional engines, under the CONUS engine's own
# subcommand names (forecast_maps sn24 / sntot / snk24 / snktot) so one GUI
# table serves both. The arithmetic is snow_maps' (GFS buckets x ratio x the
# model's snow fraction); the frame and the hour are the engine's.
SNOW_EXTRA = {
    # sub: (ratio, hours back or None for the whole run, title tail, help)
    'sn24': ('ten', 24, '24-h Snowfall (10:1)',
             'GFS 24-h snowfall ending at the forecast hour, 10:1'),
    'sntot': ('ten', None, 'Total Snowfall (10:1)',
              'GFS snowfall since the run began, 10:1'),
    'snk24': ('kuchera', 24, '24-h Snowfall (Kuchera)',
              'GFS 24-h snowfall ending at the forecast hour, Kuchera ratio'),
    'snktot': ('kuchera', None, 'Total Snowfall (Kuchera)',
               'GFS snowfall since the run began, Kuchera ratio'),
}


def _snow_runner(pipe, prefix, sub):
    def run():
        import logging
        import re
        import weather_maps as wm
        g = pipe.__globals__
        ratio, back, tail, _help = SNOW_EXTRA[sub]
        fhr = int(g.get('FHR') or 0)
        if fhr <= 0 or g.get('VALID_DT') is None:
            # INFO, as the CONUS engine says it: in a loop from hour 0 this
            # is the expected first frame, not a failure
            logging.info("    F000 skipped \u2014 snowfall is a forecast sum, "
                         "and at the analysis there is nothing to add up yet.")
            return
        title = g['_fx_title'](prefix + tail)
        m = re.search(r'\u2014 ([^:]+):', title)
        slug = re.sub(r'[^a-z0-9]+', '', (m.group(1) if m else 'region').lower())
        wm.regional_snowfall_chart(ratio, back, g['VALID_DT'], title,
                                   f"{sub}_{slug}{g['_fhr_tag']()}")
    return run


# The 500wv chart in the other two water-vapor bands (weather_maps.WV_BANDS):
# the engine's OWN run_500wv, with the band switched for the one chart, so
# each region keeps its bird, its title and its file tag.
WV_EXTRA = {
    '500wvup': (8, 'Upper-level WV (6.2 um) + 500mb heights / vort max'),
    '500wvlo': (10, 'Low-level WV (7.3 um) + 500mb heights / vort max'),
}


def _wv_runner(run_500wv, band):
    def run():
        import weather_maps as wm
        return wm.run_wv_band(band, run_500wv)
    return run


# Deep-layer (200-850 hPa) shear, the tropical-cyclone chart: two levels, so
# not a UA_EXTRA row -- weather_maps.run_dlshear_pipeline draws it, under
# forecast_maps' own subcommand name.
DLS_EXTRA = {
    'dlshear': ('200-850 hPa Deep-Layer Shear & 200-hPa Heights',
                '200-850 hPa deep-layer shear (tropical cyclone favorability)'),
}


def _dls_runner(pipe, prefix, sub):
    def run():
        import re
        import weather_maps as wm
        g = pipe.__globals__
        title = g['_fx_title'](prefix + DLS_EXTRA[sub][0])
        m = re.search(r'\u2014 ([^:]+):', title)
        slug = re.sub(r'[^a-z0-9]+', '', (m.group(1) if m else 'region').lower())
        # the frame's valid time on a fan; None = the engine's analysis stamp
        wm.run_dlshear_pipeline(title, f"dl_shear_{slug}{g['_fhr_tag']()}",
                                run_date=g.get('VALID_DT'))
    return run


def _runner(pipe, prefix, spec):
    level, variable, cmap, tail, cb_label, levels, _help = spec

    def run():
        pipe(level, variable, cmap, prefix + tail, cb_label, levels())
    return run


def register(commands, pipe, prefix):
    """Add every UA_EXTRA product the engine does not already draw to its
    COMMANDS table. `pipe` is the engine's own _pipe (so the forecast hour,
    the region patch and the file tag are the engine's), `prefix` the front
    of its titles ('GFS Analysis — Europe: '). A product the engine
    already has keeps the engine's own wrapper."""
    for sub, spec in UA_EXTRA.items():
        if sub not in commands:
            commands[sub] = _runner(pipe, prefix, spec)
    for sub in GEOS_EXTRA:
        if sub not in commands:
            commands[sub] = _geos_runner(pipe, prefix, sub)
    for sub in SNOW_EXTRA:
        if sub not in commands:
            commands[sub] = _snow_runner(pipe, prefix, sub)
    for sub in DLS_EXTRA:
        if sub not in commands:
            commands[sub] = _dls_runner(pipe, prefix, sub)
    if '500wv' in commands:
        for sub, (band, _help) in WV_EXTRA.items():
            if sub not in commands:
                commands[sub] = _wv_runner(commands['500wv'], band)
    return commands


def parser_entries(have=()):
    """[(subcommand, help)] for the engine's subparser loop, less any it
    names itself."""
    return ([(sub, spec[6]) for sub, spec in UA_EXTRA.items()
             if sub not in set(have)]
            + [(sub, spec[1]) for sub, spec in GEOS_EXTRA.items()
               if sub not in set(have)]
            + [(sub, spec[3]) for sub, spec in SNOW_EXTRA.items()
               if sub not in set(have)]
            + [(sub, spec[1]) for sub, spec in DLS_EXTRA.items()
               if sub not in set(have)]
            + [(sub, spec[1]) for sub, spec in WV_EXTRA.items()
               if sub not in set(have)])

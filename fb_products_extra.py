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
import numpy as np

# subcommand: (level_pa, variable, cmap, title tail, colorbar label,
#              levels as a callable, --help text)
UA_EXTRA = {
    'wind700': (70000, 'wind_speed', 'YlOrBr',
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
    return commands


def parser_entries(have=()):
    """[(subcommand, help)] for the engine's subparser loop, less any it
    names itself."""
    return [(sub, spec[6]) for sub, spec in UA_EXTRA.items()
            if sub not in set(have)]

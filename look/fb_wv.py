"""The water-vapor enhancement, stated once for every WV picture FrostByte
draws: the Satellite page (sat.py) and the 500wv charts (weather_maps).

Three bands, ABI numbering (AHI shares it): 8 = upper (6.2 um), 9 = mid
(6.9 um), 10 = lower (7.3 um). Evan, 2026-09-24: "i wanted upper and lower
water vapor options on the satellite product".

One ramp for all three -- red, yellow, blue, white through the clear air,
then green, teal and light blue up the cloud tops -- but the CLEAR-AIR nodes
move with the band. Clear sky reads about 9 C colder at 6.2 um and about 9 C
warmer at 7.3 um than at 6.9 um (GOES-18 over the EPac, 2026-09-24), so on
the 6.9 table the lower band was a sheet of yellow and orange with its dry
slots gone. The cloud-top nodes are the same for every band.

No engine import in here: sat.py and weather_maps both load it.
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

# band: (name, wavelength, clear-air nodes red/yellow/blue/white in C)
BANDS = {
    8: ('Upper-Level WV', '6.2µm', (-10.0, -24.5, -39.0, -56.0)),
    9: ('Mid-Level WV', '6.9µm', (0.0, -15.5, -30.0, -47.0)),
    10: ('Lower-Level WV', '7.3µm', (3.0, -6.5, -21.0, -40.0)),
}
CLOUD_NODES = (-75.0, -100.0, -109.0)
_COLORS = [(1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 1.0, 1.0),
           (0.0, 0.5, 0.0), (0.0, 1.0, 1.0), (0.5, 0.5, 1.0)]   # warm -> cold


def levels(band=9):
    """The seven node temperatures, warm to cold."""
    return np.array(list(BANDS.get(band, BANDS[9])[2]) + list(CLOUD_NODES))


def palette(band=9):
    """(levels warm->cold, colormap, norm) for `band`."""
    from matplotlib.colors import LinearSegmentedColormap, Normalize
    lv = levels(band)
    nodes = np.flip((lv - lv.min()) / (lv.max() - lv.min()))
    nodes[0], nodes[-1] = 0.0, 1.0
    cmap = LinearSegmentedColormap.from_list(
        'custom_wv_cmap', list(zip(nodes, _COLORS[::-1])))
    return lv, cmap, Normalize(vmin=lv.min(), vmax=lv.max())


def tick_labels(ticks):
    return [f'{t:g}' for t in ticks]


def band_of_name(text):
    """8 / 9 / 10 for a product name that is a water-vapor picture, else
    None. The mid band keeps every spelling sat.py has always keyed on."""
    t = (text or '').lower()
    if ('ch 8 ' in t or 'wv 6.2' in t or 'upper-level wv' in t):
        return 8
    if ('ch 10 ' in t or 'wv 7.3' in t or 'lower-level wv' in t):
        return 10
    if ('ch 9' in t or 'wv 6.9' in t or 'water vapor' in t or 'wv (' in t):
        return 9
    return None

"""Analytic sanity tests for the fixed derivative kernels in weather_maps.py.
Runs the functions on synthetic flows with known exact answers, on BOTH
south->north and north->south latitude orderings."""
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
import sys, types, logging
import numpy as np

logging.disable(logging.CRITICAL)

# --- Import just the math from weather_maps.py without triggering heavy deps ---
import re
src = open(_fb_sources.source("weather_maps")).read()

ns = {'np': np, 'logging': logging}
# constants
for name in ['EARTH_RADIUS', 'G', 'RD', 'LAPSE_RATE']:
    m = re.search(rf'^{name}\s*=\s*(.+)$', src, re.M)
    if m:
        ns[name] = eval(m.group(1), {'np': np})
if 'EARTH_RADIUS' not in ns:
    ns['EARTH_RADIUS'] = 6371000.0
    print('note: EARTH_RADIUS not found at module level, using 6371000.0')

from scipy.ndimage import gaussian_filter
ns['gaussian_filter'] = gaussian_filter

def grab(fn_name):
    m = re.search(rf'^def {fn_name}\(.*?(?=^def |\Z)', src, re.M | re.S)
    exec(m.group(0), ns)

for f in ['get_dlon_dlat', '_lat_row_sign', '_nan_gaussian',
          'compute_vorticity', 'compute_advection', 'compute_divergence',
          'frontogenesis_700hPa']:
    grab(f)

R = ns['EARTH_RADIUS']

def make_grid(flip=False):
    """Small equator-adjacent grid so cos(lat)~1. Returns 2D lat/lon and y (m)."""
    lon = np.arange(0.0, 4.01, 0.1)
    lat = np.arange(-2.0, 2.01, 0.1)
    if flip:
        lat = lat[::-1]
    LON, LAT = np.meshgrid(lon, lat)
    x = R * np.cos(np.deg2rad(LAT)) * np.deg2rad(LON)
    y = R * np.deg2rad(LAT)
    return LON, LAT, x, y

def interior(a):
    return a[5:-5, 5:-5]

fails = 0
def check(name, got, want, tol):
    global fails
    err = np.nanmax(np.abs(interior(got) - want))
    ok = err < tol
    print(f"{'PASS' if ok else 'FAIL'}  {name:52s} max|err|={err:.3e} (want {want:+.4g})")
    if not ok: fails += 1

for flip, tag in [(False, 'S->N rows'), (True, 'N->S rows')]:
    LON, LAT, x, y = make_grid(flip)

    # 1) Solid-body rotation: u=-Wy, v=+Wx  ->  zeta = 2W (units 1e-5 s^-1 in output)
    W = 1e-5
    u, v = -W * y, W * x
    zeta = ns['compute_vorticity'](u, v, LAT, LON)
    check(f'vorticity solid-body rotation ({tag})', zeta, 2 * W * 1e5, 2e-2)

    # 2) Divergence: u=Dx, v=Dy -> div = 2D
    D = 1e-5
    div = ns['compute_divergence'](D * x, D * y, LAT, LON)
    check(f'divergence radial flow      ({tag})', div, 2 * D * 1e5, 2e-2)

    # 3) Advection: phi = g*y, v = +5 m/s -> V.grad(phi) = 5g
    g = 1e-5  # K/m
    adv = ns['compute_advection'](g * y, np.zeros_like(y), np.full_like(y, 5.0), LAT, LON)
    check(f'advection northward wind    ({tag})', adv, 5 * g, 1e-7)

    # 4) Frontogenesis: theta gradient in y squeezed by confluent flow.
    #    v = -a*y (convergence), theta = th0 + gam*y
    #    F = |gam| * a  ->  * 1e5 * 10800 in output units.
    #    Feed T that yields this theta at 700 hPa: T = theta / (1000/700)^0.2854
    a = 1e-5           # s^-1
    gam = 1e-5         # K/m  (1 K / 100 km)
    theta = 290.0 + gam * y
    T_k = theta / (100000.0 / 70000.0) ** 0.2854
    F = ns['frontogenesis_700hPa'](T_k, np.zeros_like(y), -a * y, LAT, LON,
                                   level_pa=70000, smooth_sigma=0.0)
    want = gam * a * 1e5 * 10800
    check(f'frontogenesis confluence    ({tag})', F, want, want * 0.02)

    # 5) Frontolysis (divergent flow should give NEGATIVE F of same magnitude)
    F2 = ns['frontogenesis_700hPa'](T_k, np.zeros_like(y), +a * y, LAT, LON,
                                    level_pa=70000, smooth_sigma=0.0)
    check(f'frontolysis  diffluence     ({tag})', F2, -want, want * 0.02)

    # 6) Shear case: theta gradient in y, pure shear u = s*y.
    #    F = -(1/|gam|) * gam*0*(...) ... exact: dT_dx=0 -> only -(dT_dy^2 * dv_dy)
    #    with v=0 -> F must be ZERO under pure zonal shear (rotation of gradient
    #    doesn't change |grad| at t=0 for gradient purely in y? No: cross term
    #    needs dT_dx too, which is 0). Expected F = 0.
    s = 2e-5
    F3 = ns['frontogenesis_700hPa'](T_k, s * y, np.zeros_like(y), LAT, LON,
                                    level_pa=70000, smooth_sigma=0.0)
    check(f'frontogenesis pure shear    ({tag})', F3, 0.0, want * 0.02)

print('\nCeltic-vs-Kelvin autodetect:')
LON, LAT, x, y = make_grid(False)
theta = 290.0 + 1e-5 * y
T_k = theta / (100000.0 / 70000.0) ** 0.2854
Fk = ns['frontogenesis_700hPa'](T_k, np.zeros_like(y), -1e-5 * y, LAT, LON, smooth_sigma=0.0)
Fc = ns['frontogenesis_700hPa'](T_k - 273.15, np.zeros_like(y), -1e-5 * y, LAT, LON, smooth_sigma=0.0)
d = np.nanmax(np.abs(interior(Fk) - interior(Fc)))
print(f"{'PASS' if d < 1e-6 else 'FAIL'}  Kelvin vs Celsius input agreement           max|diff|={d:.3e}")
fails += 0 if d < 1e-6 else 1

sys.exit(1 if fails else 0)

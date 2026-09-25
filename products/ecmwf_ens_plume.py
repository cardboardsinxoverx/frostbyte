"""FrostByte — ECMWF Ensemble Plume Meteogram (IFS ENS or AIFS ENS).

The GEFS plume's companion for ECMWF's ensembles: every member's temperature,
wind, run-total precipitation and MSLP at one point, with the 10–90% and
25–75% envelopes and the mean over the spaghetti (and the control dashed, on
the AIFS ENS, which posts one). Same panels, same look, same climatology band
as products/gefs_plume_meteogram.py, whose drawing pieces this borrows.

DATA — ECMWF open data, member by member (feeds/fb_ecmwf_ens). THE COST IS
THE POINT OF THIS DOCSTRING: a member's field is a whole CCSDS-packed global
message (0.5–0.8 MB) and no byte range holds one point of it, so a plume pays
for the full message of every member, field and step it draws:

    steps x members x 5 fields x ~0.65 MB  ->  0-240/12: 21 x 50 x 5 = ~3.4 GB

That is why the default is 12-hourly to F240 rather than the GEFS plume's
6-hourly to F240 (twice that), why only four panels' worth of fields are read
(2t, 10u/10v, tp, msl -- no dewpoint, no CAPE), and why each member is
reduced to its few numbers at the point and dropped before the next is
decoded. What IS kept is those numbers, per step (fb_fcst_cache, 48 h): a
second plume at the same place, or a longer one, fetches only the steps it
has not seen.

USAGE:
  python3 ecmwf_ens_plume.py KATL [--hours 0-240/12] [--model ifs|aifs-ens]
  python3 ecmwf_ens_plume.py 34.16/-84.79 --model aifs-ens --hours 0-360/12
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
import argparse
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.patheffects as pe

import fb_ecmwf_ens as E
import gefs_plume_meteogram as GP
from forecast_meteogram import (
    GLASS_ACCENT, FIG_BG_COLOR, TEXT_OUTLINE, draw_frostbyte_header,
    style_legend,
)

log = logging.getLogger("ecmwf_ens_plume")

PARAMS = ('2t', '10u', '10v', 'tp', 'msl')
MB_PER_MESSAGE = 0.65          # measured on the 2026-09-24 00Z files
DEFAULT_HOURS = '0-240/12'
LATENCY_H = {'ifs': 8, 'aifs-ens': 6}

OUTPUT_DIR = GP.OUTPUT_DIR


def resolve_cycle(name, pin=None, now=None):
    """The pinned run, or the newest one whose step 0 is posted."""
    if pin:
        return datetime.strptime(str(pin), '%Y%m%d%H').replace(
            tzinfo=timezone.utc)
    sd = E.system(name)
    now = now or datetime.now(timezone.utc)
    for back in range(0, 3):
        day = now - timedelta(days=back)
        for hh in sorted(sd['cycles'], reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=LATENCY_H.get(name, 8)):
                continue
            if E.posted(run, name):
                return run
    raise RuntimeError(f"No recent {sd['label']} run is posted on any "
                       f"open-data mirror.")


def plume_hours(spec, name):
    """The hours asked for, snapped onto the system's ladder (duplicates
    dropped). A lone number is a horizon, as on the GEFS plume, but 12-hourly
    here (see the docstring)."""
    spec = str(spec or DEFAULT_HOURS).strip()
    if spec.lstrip('+').isdigit():
        spec = f"0-{int(spec)}/12"
    ladder = E.ladder(name)
    out = set()
    for h in GP._parse_hours(spec, cap=max(ladder)):
        out.add(min(ladder, key=lambda s: (abs(s - h), s)))
    return sorted(out)


def estimate_mb(n_steps, name):
    return n_steps * E.n_members(name) * len(PARAMS) * MB_PER_MESSAGE


def fetch_plume(lat, lon, name, hours, run, fetch=None, progress=True):
    """{'fhrs', 'members', '2t', '10u', ...: (n_members, n_steps) float32}
    in the files' own units after fb_ecmwf_ens (K, m/s, mm run total, Pa).
    Members that answered at no step at all are dropped."""
    steps = plume_hours(hours, name)
    if len(steps) < 2:
        raise ValueError(f"--hours {hours!r} gives {len(steps)} step(s); a "
                         f"plume needs at least two.")
    nums = [n for _f, n in E.members(name)]
    row = {n: i for i, n in enumerate(nums)}
    arr = {p: np.full((len(nums), len(steps)), np.nan, np.float32)
           for p in PARAMS}
    for si, st in enumerate(steps):
        try:
            got, vals = E.point_step(run, name, st, PARAMS, [(lat, lon)],
                                     fetch=fetch)
        except Exception as e:                                # noqa: BLE001
            # a run still posting has its far steps missing: the plume
            # draws as far as the run has gone, and says where it stopped
            log.warning("F%03d: %s", st, str(e)[:160])
            got, vals = [], None
        for mi, n in enumerate(got):
            for pi, p in enumerate(PARAMS):
                arr[p][row[n], si] = vals[mi, pi, 0]
        if progress:
            print(f"PROGRESS {(si + 1) / len(steps):.3f} "
                  f"{E.system(name)['label']} plume F{st:03d} "
                  f"({len(got)} members)", flush=True)
    keep = [i for i in range(len(nums)) if np.isfinite(arr['2t'][i]).any()]
    out = {p: a[keep] for p, a in arr.items()}
    out['members'] = np.asarray([nums[i] for i in keep])
    out['fhrs'] = np.asarray(steps)
    out['cycle'] = run
    out['valid'] = [run + timedelta(hours=int(h)) for h in steps]
    return out


def panels(P):
    """(member, step) series in display units."""
    return {
        "Temperature (°F)": (P['2t'] - 273.15) * 9.0 / 5.0 + 32.0,
        "Wind (mph)": np.hypot(P['10u'], P['10v']) * 2.23694,
        # tp is each member's RUN total already: no summing of buckets
        "Cumulative precip (in)": np.nan_to_num(P['tp'], nan=0.0) / 25.4,
        "MSLP (hPa)": P['msl'] / 100.0,
    }


def generate_plume(P, lat, lon, name, loc_label=None, output=None):
    series = panels(P)
    times = P['valid']
    members = [int(m) for m in P['members']]
    control_idx = members.index(0) if 0 in members else None
    try:
        climo = GP._climo_band(lat, lon, times)
    except Exception:                                         # noqa: BLE001
        climo = None
    order = list(series)
    colors = {"Temperature (°F)": "#ff7043", "Wind (mph)": "#00BFFF",
              "Cumulative precip (in)": "#5b8def", "MSLP (hPa)": "#c58cff"}
    fig = plt.figure(figsize=(18, 15), facecolor=FIG_BG_COLOR)
    gs_ = fig.add_gridspec(len(order), 1, hspace=0.14, left=0.07, right=0.965,
                           top=0.915, bottom=0.06)
    axes = []
    for i, key in enumerate(order):
        ax = fig.add_subplot(gs_[i], sharex=axes[0] if axes else None)
        axes.append(ax)
        ax.set_facecolor('#20262F')
        for sp in ax.spines.values():
            sp.set_color(GLASS_ACCENT)
        ax.tick_params(colors='white', labelsize=9)
        ax.grid(True, color='#3A4450', linewidth=0.6, alpha=0.7)
        if key == "Temperature (°F)" and climo is not None:
            lo, hi, mn = climo
            ax.fill_between(times, lo, hi, color='#9aa7b8', alpha=0.16,
                            zorder=0.3, linewidth=0,
                            label='Normal range (1991–2020)')
            ax.plot(times, mn, color='#c8d2df', alpha=0.7, linewidth=1.2,
                    linestyle=(0, (1, 1.5)), zorder=0.5, label='Normal mean')
        GP._plume_panel(ax, times, series[key], control_idx, colors[key],
                        fill_lo_hi=(key != "Cumulative precip (in)"),
                        show_median=(key == "Cumulative precip (in)"))
        ax.set_ylabel(key, color='#00BFFF', fontsize=11, fontweight='bold',
                      path_effects=[pe.withStroke(linewidth=2.5,
                                                  foreground='black'),
                                    pe.Normal()])
        if i == 0:
            style_legend(ax.legend(loc='upper left', fontsize=9, ncol=3))
        if key in ("Cumulative precip (in)", "Wind (mph)"):
            ax.set_ylim(bottom=0)
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter('%a\n%m/%d %HZ'))
    axes[-1].xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=12))
    for lb in axes[-1].get_xticklabels():
        lb.set_color('white')

    hemi_ns, hemi_ew = ('N' if lat >= 0 else 'S'), ('E' if lon >= 0 else 'W')
    where = loc_label or f"{abs(lat):.2f}°{hemi_ns}, {abs(lon):.2f}°{hemi_ew}"
    label = E.system(name)['label']
    draw_frostbyte_header(
        fig, f"ECMWF {label} Plume — {where}   ·   "
             f"{P['cycle']:%Y-%m-%d %HZ} cycle   ·   {len(members)} members",
        x0=0.07, x1=0.965, band_bottom=0.95)
    fig.text(0.07, 0.93, "Shaded = 10–90% & 25–75% inter-member spread   ·   "
             "bold = ensemble mean   ·   dotted = precip median"
             + ("   ·   dashed white = control" if control_idx is not None
                else "")
             + "   ·   ECMWF open data (CC BY 4.0)",
             fontsize=10, color=GLASS_ACCENT, fontweight='bold',
             path_effects=TEXT_OUTLINE, ha='left', va='center')

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    if output is None:
        tag = (loc_label or f"{lat:.2f}_{lon:.2f}").replace('/', '_') \
            .replace(' ', '')
        output = os.path.join(OUTPUT_DIR,
                              f"ecmwf_{name.replace('-', '')}_plume_{tag}.png")
    base, ext = os.path.splitext(output)
    final = f"{base}_{P['cycle']:%Y%m%d%H}Z{ext or '.png'}"
    if GP.draw_dynamic_background:
        GP.draw_dynamic_background(fig, panels=axes)
    plt.savefig(final, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Saved: {final}")
    return final


def main(argv=None):
    p = argparse.ArgumentParser(
        description="FrostByte ECMWF ensemble plume meteogram.")
    p.add_argument('location', help="ICAO (KATL) or lat/lon (34.16/-84.79)")
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--model', default='ifs', choices=sorted(E.SYSTEMS),
                   help="ifs (IFS ENS, 50 members) or aifs-ens (AIFS ENS, 51)")
    p.add_argument('--hours', default=DEFAULT_HOURS,
                   help=f"forecast-hour spec (default {DEFAULT_HOURS})")
    p.add_argument('--run', default=None, help="pin cycle YYYYMMDDHH")
    args = p.parse_args(argv)

    lat, lon, label = GP.parse_location(args.location)
    run = resolve_cycle(args.model, args.run)
    steps = plume_hours(args.hours, args.model)
    log.info("%s plume at %.3f/%.3f (%s), %s run, F%03d-F%03d, %d steps: "
             "up to ~%.1f GB from the open data (less for steps already "
             "on disk)", E.system(args.model)['label'], lat, lon,
             label or '-', f"{run:%Y-%m-%d %HZ}", steps[0], steps[-1],
             len(steps), estimate_mb(len(steps), args.model) / 1000.0)
    P = fetch_plume(lat, lon, args.model, args.hours, run)
    generate_plume(P, lat, lon, args.model, loc_label=label,
                   output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()

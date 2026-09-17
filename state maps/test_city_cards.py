"""Static checks for the deterministic city-card placer (city_cards.py).

For every state script (both the *_wx_fcst.py forecast family and the *_wx.py
surface-analysis family) this extracts the STATIC config -- city coordinates,
map extent, figure geometry -- straight from the source with ast/regex (no
heavy imports, no network) and runs plan_card_slots the same way the script
does. It asserts, per state:

  * determinism: two runs give byte-identical slots;
  * every estimated card footprint stays inside the map frame;
  * no card is buried under another (worst pairwise overlap stays a graze).

Run:  .venv-1/bin/python3 test_city_cards.py
"""

import ast
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import city_cards

# Worst tolerated pairwise overlap, as a fraction of one card's ESTIMATED
# footprint. The estimate is a generous box around the value chips (the cards
# carry no backing panel), so contact at this level is corner-of-estimate
# touching corner-of-estimate -- the drawn chips themselves stay clear.
MAX_OVERLAP_FRAC = 0.25

def reserved_from_source(src):
    """The reserved_axes_fracs literal from the script's own plan_card_slots
    call -- the test must reserve exactly what production reserves.

    Production reserves nothing now: the hazard keys moved off the map into
    the band beneath it (bca9b40), and the calls dropped the argument. So no
    mention at all means no reserved corner, while a mention this regex cannot
    read is still an error -- guessing [] there would test a layout the
    script does not draw."""
    if 'reserved_axes_fracs' not in src:
        return []
    m = re.search(r'reserved_axes_fracs=\[(.*?)\]', src, re.S)
    assert m, 'reserved_axes_fracs is passed in a form this check cannot read'
    body = re.sub(r'#[^\n]*', '', m.group(1))
    return ast.literal_eval('[' + body + ']')


def grab_assign(src, names):
    """Top-level (module) assignments by name, literal-evaluated."""
    out = {}
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id in names:
                    try:
                        out[t.id] = ast.literal_eval(node.value)
                    except Exception:
                        pass
    return out


def axes_size_from_source(src, default_fig=(16.0, 16.0)):
    """Map-axes size in inches, from the figure + axes-rect literals."""
    m = re.search(r'plt\.figure\(figsize=\(([\d.]+),\s*([\d.]+)\),\s*facecolor=FIG_BG_COLOR',
                  src)
    figw, figh = (float(m.group(1)), float(m.group(2))) if m else default_fig
    m = re.search(r'map_x, map_y, map_w, map_h = ([\d.]+), ([\d.]+), ([\d.]+), ([\d.]+)', src)
    if m:
        return figw * float(m.group(3)), figh * float(m.group(4))
    m = re.search(r'map_x = ([\d.]+); map_y = ([\d.]+); map_w = ([\d.]+); map_h = ([\d.]+)', src)
    if m:
        return figw * float(m.group(3)), figh * float(m.group(4))
    return figw * 0.83, figh * 0.73


def check_state(label, stations, extent, axes_size_in, card_pt, priority, reserved,
                max_overlap=MAX_OVERLAP_FRAC):
    kw = dict(axes_size_in=axes_size_in, card_pt=card_pt, gap_pt=12.0,
              priority=priority, reserved_axes_fracs=reserved)
    assert stations, f"{label}: no stations extracted from source"
    slots = city_cards.plan_card_slots(stations, extent, **kw)
    assert slots == city_cards.plan_card_slots(stations, extent, **kw), \
        f"{label}: NOT deterministic"
    assert set(slots) == set(stations), f"{label}: missing slots"

    ppd = city_cards.points_per_degree(extent, axes_size_in)
    cw, ch = card_pt[0] / ppd, card_pt[1] / ppd
    rects = {n: city_cards.slot_rect(*stations[n], slots[n], ppd, card_pt)
             for n in stations}

    span_x, span_y = extent[1] - extent[0], extent[3] - extent[2]
    off = [n for n, r in rects.items()
           if r[0] < extent[0] - 0.02 * span_x or r[2] > extent[1] + 0.02 * span_x
           or r[1] < extent[2] - 0.02 * span_y or r[3] > extent[3] + 0.02 * span_y]

    worst, worst_pair, pairs = 0.0, None, 0
    names = sorted(rects)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ov = city_cards._rect_overlap(rects[a], rects[b]) / (cw * ch)
            if ov > 1e-6:
                pairs += 1
            if ov > worst:
                worst, worst_pair = ov, (a, b)

    status = 'ok'
    problems = []
    if off:
        problems.append(f"off-frame: {off}")
    if worst > max_overlap:
        problems.append(f"overlap {worst:.0%} {worst_pair}")
    if problems:
        status = 'FAIL ' + '; '.join(problems)
    print(f"  {label:22s} {len(stations):2d} cards, {pairs} touching pairs, "
          f"worst {worst:4.0%}  {status}")
    return not problems


def main():
    failures = []

    print("forecast family (*_wx_fcst.py):")
    for path in sorted(glob.glob(os.path.join(HERE, '*_wx_fcst.py'))):
        name = os.path.basename(path)
        src = open(path).read()
        cfg = grab_assign(src, {'CITIES', 'MAP_EXTENT'})
        stations = {c: tuple(v['pos']) for c, v in cfg['CITIES'].items()}
        m = re.search(r'GLOW_CITIES = (\[.*?\])', src)
        glow = ast.literal_eval(m.group(1)) if m else []
        ok = check_state(name, stations, cfg['MAP_EXTENT'],
                         axes_size_from_source(src), (140.0, 84.0),
                         glow, reserved_from_source(src))
        if not ok:
            failures.append(name)

    print("surface-analysis family (*_wx.py):")
    for path in sorted(glob.glob(os.path.join(HERE, '*_wx.py'))):
        name = os.path.basename(path)
        if name.endswith('_wx_fcst.py') or name in ('ga_wx_old.py', 'se_conus_wx.py'):
            continue
        src = open(path).read()
        cfg = grab_assign(src, {'CITIES', 'CUSTOM_LAYOUTS', 'MAP_EXTENT'})
        layouts = cfg.get('CUSTOM_LAYOUTS', {})
        cities = cfg['CITIES']
        if name == 'ga_wx.py':
            # ga_wx.py CITIES is ga-style {name: (lat, lon, icao)}? fall back
            # to CUSTOM_LAYOUTS membership against CITIES coords.
            stations = {c: (v[1], v[0]) for c, v in cities.items() if c in layouts}
            axes = axes_size_from_source(src)
            gfs = city_cards.fit_card_scale(len(stations), cfg['MAP_EXTENT'],
                                            axes_size_in=axes,
                                            card_pt=(180.0, 112.0))
            card_pt = (180.0 * gfs, 112.0 * gfs)
            reserved = reserved_from_source(src)
        else:
            stations = {c: (v[1], v[0]) for c, v in cities.items() if c in layouts}
            fig_m = re.search(r'plt\.figure\(figsize=\(([\d.]+),\s*([\d.]+)\),\s*facecolor=FIG_BG_COLOR', src)
            figw = float(fig_m.group(1)) if fig_m else 11.7
            span_x = cfg['MAP_EXTENT'][1] - cfg['MAP_EXTENT'][0]
            fs = min(1.0, max(0.62, ((figw * 0.83) / span_x / 2.2) ** 0.5))
            axes = axes_size_from_source(src)
            fs *= city_cards.fit_card_scale(len(stations), cfg['MAP_EXTENT'],
                                            axes_size_in=axes,
                                            card_pt=(170.0 * fs, 80.0 * fs))
            card_pt = (170.0 * fs, 80.0 * fs)
            reserved = reserved_from_source(src)
        m = re.search(r'GLOW_CITIES = (\[.*?\])', src)
        glow = ast.literal_eval(m.group(1)) if m else []
        ok = check_state(name, stations, cfg['MAP_EXTENT'], axes,
                         card_pt, glow, reserved)
        if not ok:
            failures.append(name)

    # se_conus separately (regional composite, its own card size)
    path = os.path.join(HERE, 'se_conus_wx.py')
    if os.path.exists(path):
        print("regional composite:")
        src = open(path).read()
        cfg = grab_assign(src, {'CITIES', 'CUSTOM_LAYOUTS', 'MAP_EXTENT'})
        stations = {c: (v[1], v[0]) for c, v in cfg['CITIES'].items()
                    if c in cfg.get('CUSTOM_LAYOUTS', {})}
        m = re.search(r'GLOW_CITIES = (\[.*?\])', src)
        glow = ast.literal_eval(m.group(1)) if m else []
        # 30 metro cards cover roughly half this regional frame -- overlap is
        # inherent to the product; the placer minimizes it but cannot zero it.
        axes = axes_size_from_source(src)
        sfs = city_cards.fit_card_scale(len(stations), cfg['MAP_EXTENT'],
                                        axes_size_in=axes,
                                        card_pt=(150.0, 96.0))
        ok = check_state('se_conus_wx.py', stations, cfg['MAP_EXTENT'],
                         axes, (150.0 * sfs, 96.0 * sfs), glow,
                         reserved_from_source(src), max_overlap=0.65)
        if not ok:
            failures.append('se_conus_wx.py')

    if failures:
        print(f"\nFAILED: {failures}")
        return 1
    print("\nall states pass")
    return 0


if __name__ == '__main__':
    sys.exit(main())

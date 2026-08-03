"""
Deterministic station-card placement for the FrostByte state maps.

This replaces the runtime collision solvers (smart_placement.py and the
per-script _resolve_text_collisions variants). Those moved cards around based
on each card's RENDERED size, which changes with the day's data -- so the same
city's card landed somewhere different on every run, and dense clusters could
push a card far from its dot.

This module ports the sat.py city-label philosophy to the station cards
instead: a card's position is a pure function of the STATIC station geometry
and the map frame -- never of the weather data or the drawn card size -- so a
card sits in the same spot on every run, adjacent to its own station dot.

How a slot is chosen (all in map degrees, all static):
  * Each station offers 8 compass slots hugging its dot, plus two outer rings
    of 16 bearings pushed out by ~60% of a card diagonal per ring. The outer
    rings cost extra, so a card only leaves its dot when a tight cluster
    (stations closer together than a card is wide) forces it -- and a pushed
    card gets a dotted leader line back to its dot, so it still reads as that
    station's card.
  * Stations are processed in a fixed order -- caller-supplied priority names
    first (the big "glow" cities keep their pick), then the most edge-pinned
    stations, then north-to-south -- and each greedily takes the best slot.
  * A slot is scored by: estimated-footprint overlap with cards already
    placed and with the reserved legend corners (dominant), any spill outside
    the frame (near-forbidden), distance from the dot, pointing inland when
    the station hugs an edge, pointing away from close neighbors, and a fixed
    compass preference (N first: the classic card-above-the-dot look).
  * Refinement passes then let each station re-pick against the FINAL layout
    (a greedy early pick can graze a later neighbor's corner); a move is only
    accepted when it strictly improves, so it always converges.
  * The footprint is a fixed per-map estimate (a typical card's size in
    points, converted through the axes geometry), NOT the drawn card -- that
    is what makes the layout identical run to run.
"""

import math

# Compass slot -> (unit direction, box_alignment). box_alignment is the point
# ON THE CARD (in box fractions) that lands at the anchor+offset, so e.g. 'N'
# pins the card's bottom-center just above the dot and the card grows upward.
_COMPASS = {
    'N':  ((0.0, 1.0),  (0.5, 0.0)),
    'NE': ((1.0, 1.0),  (0.0, 0.0)),
    'E':  ((1.0, 0.0),  (0.0, 0.5)),
    'SE': ((1.0, -1.0), (0.0, 1.0)),
    'S':  ((0.0, -1.0), (0.5, 1.0)),
    'SW': ((-1.0, -1.0), (1.0, 1.0)),
    'W':  ((-1.0, 0.0), (1.0, 0.5)),
    'NW': ((-1.0, 1.0), (1.0, 0.0)),
}

# Fixed tie-break preference: card above the dot reads best, sides next,
# below last (it can sit on the dot's wind barb).
_PREFERENCE = ('N', 'NE', 'NW', 'E', 'W', 'SE', 'SW', 'S')

_OUTER_BEARINGS = 16     # ring resolution for the pushed-out tiers
_PUSH_FRAC = 0.6         # ring step, as a fraction of the card diagonal

# Cost weights. One card burying another reads as a bug -- the chips are
# opaque, so the one underneath is simply gone -- while a card on a dotted
# leader reads as deliberate broadcast styling. So overlap is priced
# near-forbidden and four escape rings are offered instead: a card takes ring 1
# over a ~1.5% graze and even the far fourth ring over a ~10% burial.
# Off-frame stays the one thing dearer than overlap.
_W_OVERLAP = 24.0               # per fraction of card area overlapped
_W_OFFFRAME = 80.0              # per fraction of card area outside the frame
_TIER_COST = (0.0, 0.35, 0.8, 1.5, 2.4)   # hugging, then rings 1-4
_W_INTERIOR = 0.9               # edge-pinned stations want their card inland
_W_NEIGHBOR = 0.6               # clustered stations fan their cards apart
_W_PREF = 0.02                  # per step down the fixed bearing preference


def _unit(vx, vy):
    n = math.hypot(vx, vy)
    return (vx / n, vy / n) if n > 1e-9 else (0.0, 0.0)


def _rect_overlap(a, b):
    """Overlap area of two [x0, y0, x1, y1] rects (0 if disjoint)."""
    dx = min(a[2], b[2]) - max(a[0], b[0])
    dy = min(a[3], b[3]) - max(a[1], b[1])
    return dx * dy if (dx > 0 and dy > 0) else 0.0


def _candidates(card_pt, gap_pt):
    """The full static candidate list, one entry per (bearing, ring):
    (label, tier, box_alignment, offset_pt, unit_direction, pref_rank)."""
    out = []
    for rank, d in enumerate(_PREFERENCE):
        (ux, uy), align = _COMPASS[d]
        s = 0.7071 if (ux and uy) else 1.0
        out.append((d, 0, align, (ux * gap_pt * s, uy * gap_pt * s),
                    _unit(ux, uy), rank))
    diag = math.hypot(card_pt[0], card_pt[1])
    push = _PUSH_FRAC * diag
    # Outer bearings sweep from north, alternating east/west so the fixed
    # preference order stays "up first, sideways next, down last".
    for tier in range(1, len(_TIER_COST)):
        r = gap_pt + tier * push
        for k in range(_OUTER_BEARINGS):
            step = ((k + 1) // 2) * (2.0 * math.pi / _OUTER_BEARINGS)
            ang = math.pi / 2.0 + (step if k % 2 else -step)
            ux, uy = math.cos(ang), math.sin(ang)
            out.append((f'r{tier}b{k}', tier, (0.5, 0.5), (ux * r, uy * r),
                        (ux, uy), k))
    return out


def slot_rect(lon, lat, slot, ppd, card_pt):
    """Estimated card footprint [x0, y0, x1, y1] in degrees for a chosen (or
    candidate) slot at station (lon, lat). Shared with the placement test."""
    cw, ch = card_pt[0] / ppd, card_pt[1] / ppd
    bx, by = slot['box_alignment']
    ox, oy = slot['xybox']
    x0 = lon + ox / ppd - bx * cw
    y0 = lat + oy / ppd - by * ch
    return [x0, y0, x0 + cw, y0 + ch]


def points_per_degree(extent, axes_size_in):
    """Points of drawn map per degree, for an equal-aspect (PlateCarree) map
    letterboxed into an axes of `axes_size_in` inches. Static geometry only."""
    span_x = max(extent[1] - extent[0], 1e-9)
    span_y = max(extent[3] - extent[2], 1e-9)
    return 72.0 * min(axes_size_in[0] / span_x, axes_size_in[1] / span_y)


def fit_card_scale(n_cards, extent, ax=None, axes_size_in=None,
                   card_pt=(150.0, 108.0), max_fill=0.40, floor=0.72):
    """Density fit: the font-scale factor (<= 1) that keeps `n_cards` cards of
    estimated size `card_pt` under `max_fill` of the drawn map's area, floored
    so a very crowded state shrinks a notch rather than becoming unreadable.
    Pure static geometry -- same every run -- so callers fold it into their
    card font scale and the estimate together, and a state that is over
    capacity at full size (GA's big cards, 60% of the frame) gets the room
    the no-burying layout needs."""
    if not n_cards:
        return 1.0
    if axes_size_in is None:
        if ax is None:
            raise ValueError("fit_card_scale needs ax or axes_size_in")
        fw, fh = ax.figure.get_size_inches()
        pos = ax.get_position()
        axes_size_in = (pos.width * fw, pos.height * fh)
    ppd = points_per_degree(extent, axes_size_in)
    map_area = (extent[1] - extent[0]) * ppd * (extent[3] - extent[2]) * ppd
    fill = n_cards * card_pt[0] * card_pt[1] / max(map_area, 1e-9)
    if fill <= max_fill:
        return 1.0
    return max(floor, math.sqrt(max_fill / fill))


def plan_card_slots(stations, extent, ax=None, axes_size_in=None,
                    card_pt=(150.0, 108.0), gap_pt=12.0,
                    priority=(), reserved_axes_fracs=(),
                    margin_frac=0.012):
    """Assign every station a slot for its card.

    stations:  {name: (lon, lat)} -- the station dots.
    extent:    [lon_min, lon_max, lat_min, lat_max] of the map.
    ax:        the map axes; used only for its static size (figsize x axes
               rect). Pass axes_size_in=(w_in, h_in) instead to run without
               matplotlib (the placement test does).
    card_pt:   estimated (width, height) of a card in points. An estimate on
               purpose: using the drawn size would make placement follow the
               day's data.
    gap_pt:    dot-to-card gap in points (clears the dot + its wind barb).
    priority:  names placed first, in order (the GLOW cities keep their pick).
    reserved_axes_fracs: (x0, y0, x1, y1) axes-fraction rects cards must
               avoid -- the fixed legend corners.
    Returns {name: {'dir', 'tier', 'box_alignment', 'xybox'}} with xybox in
    points, ready for make_card_annotation().
    """
    if not stations:
        return {}
    if axes_size_in is None:
        if ax is None:
            raise ValueError("plan_card_slots needs ax or axes_size_in")
        fw, fh = ax.figure.get_size_inches()
        pos = ax.get_position()
        axes_size_in = (pos.width * fw, pos.height * fh)

    lon_min, lon_max, lat_min, lat_max = extent
    span_x = max(lon_max - lon_min, 1e-9)
    span_y = max(lat_max - lat_min, 1e-9)
    ppd = points_per_degree(extent, axes_size_in)
    cw, ch = card_pt[0] / ppd, card_pt[1] / ppd
    margin = margin_frac * min(span_x, span_y)
    frame = [lon_min + margin, lat_min + margin,
             lon_max - margin, lat_max - margin]
    card_area = cw * ch
    cands = _candidates(card_pt, gap_pt)

    # Reserved legend corners, converted from axes fractions of the DRAWN map
    # to degrees. The drawn map fills the frame extent by construction.
    reserved = [[lon_min + r[0] * span_x, lat_min + r[1] * span_y,
                 lon_min + r[2] * span_x, lat_min + r[3] * span_y]
                for r in reserved_axes_fracs]

    def edge_closeness(lon, lat):
        """0 at the map center -> 1 at the frame edge."""
        fx = abs((lon - lon_min) / span_x - 0.5) * 2.0
        fy = abs((lat - lat_min) / span_y - 0.5) * 2.0
        return max(fx, fy)

    # Fixed processing order: priority names first, then most edge-pinned
    # (fewest workable slots), then north-to-south / west-to-east.
    names = [n for n in priority if n in stations]
    rest = [n for n in stations if n not in names]
    rest.sort(key=lambda n: (-round(edge_closeness(*stations[n]), 3),
                             -stations[n][1], stations[n][0]))
    names += rest

    # Per-station soft-cost fields, computed once (static geometry).
    reach = 2.0 * math.hypot(cw, ch)
    soft = {}
    for name, (lon, lat) in stations.items():
        interior = _unit(((lon_min + lon_max) / 2.0 - lon) / span_x,
                         ((lat_min + lat_max) / 2.0 - lat) / span_y)
        edge_w = edge_closeness(lon, lat) ** 2
        # Repulsion away from close neighbors (closer -> stronger), so a tight
        # pair like Macon / Robins AFB throws its cards to opposite sides.
        rx = ry = 0.0
        for other, (olon, olat) in stations.items():
            if other == name:
                continue
            dist = math.hypot(lon - olon, lat - olat)
            if dist < reach:
                w = 1.0 - dist / reach
                ux, uy = _unit((lon - olon) / span_x, (lat - olat) / span_y)
                rx += ux * w
                ry += uy * w
        soft[name] = (interior, edge_w, _unit(rx, ry), min(math.hypot(rx, ry), 1.0))

    def cand_slot(c):
        return {'dir': c[0], 'tier': c[1], 'box_alignment': c[2], 'xybox': c[3]}

    def slot_cost(name, c, obstacles):
        lon, lat = stations[name]
        interior, edge_w, rep, rep_mag = soft[name]
        du = c[4]
        rect = slot_rect(lon, lat, cand_slot(c), ppd, card_pt)
        off = (card_area - _rect_overlap(rect, frame)) / card_area
        ov = sum(_rect_overlap(rect, p) for p in obstacles) / card_area
        return (_W_OVERLAP * ov +
                _W_OFFFRAME * off +
                _TIER_COST[c[1]] +
                _W_INTERIOR * edge_w * (1.0 - (du[0] * interior[0] + du[1] * interior[1])) +
                _W_NEIGHBOR * rep_mag * (1.0 - (du[0] * rep[0] + du[1] * rep[1])) +
                _W_PREF * c[5])

    def best_slot(name, obstacles):
        best = None
        for c in cands:
            cost = slot_cost(name, c, obstacles)
            if best is None or cost < best[1] - 1e-12:
                best = (c, cost)
        return best

    # Greedy first pass: each station takes the best slot against everything
    # already placed.
    chosen = {}
    placed = []
    for name in names:
        c, _ = best_slot(name, reserved + placed)
        chosen[name] = c
        lon, lat = stations[name]
        placed.append(slot_rect(lon, lat, cand_slot(c), ppd, card_pt))

    # Refinement: re-pick each slot against the FINAL layout (a greedy early
    # pick can graze a later neighbor's corner). Only strict improvements are
    # accepted, so this converges and never worsens the layout.
    for _ in range(8):
        changed = False
        for name in names:
            others = [slot_rect(*stations[o], cand_slot(chosen[o]), ppd, card_pt)
                      for o in names if o != name]
            cur = slot_cost(name, chosen[name], reserved + others)
            c, cost = best_slot(name, reserved + others)
            if c is not chosen[name] and cost < cur - 1e-9:
                chosen[name] = c
                changed = True
        if not changed:
            break

    # Pair rescue: a mutually-overlapped pair can be a two-body equilibrium
    # the one-at-a-time pass cannot leave (each card's best lone move still
    # collides with the other). For each still-overlapping pair, worst first,
    # search BOTH cards' candidate sets jointly (~48 x 48) against the rest of
    # the layout and take the best combination. Deterministic, bounded.
    def rect_of(name):
        return slot_rect(*stations[name], cand_slot(chosen[name]), ppd, card_pt)

    for _ in range(6):
        worst, pair = 0.0, None
        for i, a in enumerate(names):
            ra = rect_of(a)
            for b in names[i + 1:]:
                ov = _rect_overlap(ra, rect_of(b)) / card_area
                if ov > worst:
                    worst, pair = ov, (a, b)
        if pair is None or worst < 0.02:
            break
        a, b = pair
        others = reserved + [rect_of(o) for o in names if o not in pair]
        best = None
        for ca in cands:
            ra = slot_rect(*stations[a], cand_slot(ca), ppd, card_pt)
            cost_a = slot_cost(a, ca, others)
            for cb in cands:
                rb = slot_rect(*stations[b], cand_slot(cb), ppd, card_pt)
                cost = (cost_a + slot_cost(b, cb, others) +
                        _W_OVERLAP * _rect_overlap(ra, rb) / card_area)
                if best is None or cost < best[2] - 1e-12:
                    best = (ca, cb, cost)
        cur = (slot_cost(a, chosen[a], others) + slot_cost(b, chosen[b], others) +
               _W_OVERLAP * worst)
        if best[2] < cur - 1e-9:
            chosen[a], chosen[b] = best[0], best[1]
        else:
            break

    return {name: cand_slot(c) for name, c in chosen.items()}


def make_card_annotation(offsetbox, lonlat, slot, zorder=26):
    """Build the dot-anchored AnnotationBbox for a card. A card pushed to an
    outer ring (tier >= 1, only under cluster pressure) gets a dotted leader
    line back to its station dot, in the classic broadcast style. A missing
    slot (station not planned) falls back to hugging the dot from the north.

    The card carries NO backing panel. A panel around the whole card adds a
    second rectangle outline on top of the value chips' own rims, and on a
    busy map those competing edges read as clutter. Separation comes from the
    chips themselves instead -- opaque fills and a drop shadow per chip (see
    each script's get_text_props), which lifts them off radar and terrain
    without drawing a single extra line."""
    from matplotlib.offsetbox import AnnotationBbox
    import matplotlib.patheffects as pe
    if not slot:
        (ux, uy), align = _COMPASS['N']
        slot = {'tier': 0, 'box_alignment': align, 'xybox': (0.0, 12.0)}
    arrowprops = None
    if slot.get('tier', 0) >= 1:
        arrowprops = dict(
            arrowstyle='-', linestyle=':', linewidth=2.0, color='black',
            shrinkA=0.0, shrinkB=4.0,
            path_effects=[pe.withStroke(linewidth=4, foreground='white',
                                        alpha=0.7), pe.Normal()])
    return AnnotationBbox(offsetbox, lonlat, xybox=slot['xybox'],
                          xycoords='data', boxcoords='offset points',
                          box_alignment=slot['box_alignment'],
                          frameon=False, pad=0.0, zorder=zorder,
                          arrowprops=arrowprops)


def thin_by_spacing(stations, extent, ax=None, axes_size_in=None,
                    min_sep_pt=17.0, key=None):
    """Thin a dense point field to at most one point per `min_sep_pt` of DRAWN
    map, and return the kept subset.

    The mesonet chip field runs from ~200 stations in a sparse state to ~1400
    in California, and the plotted chip is the same size either way -- so the
    dense states paint a solid mat of chips that buries the base map and
    competes with the station cards, while the sparse ones look right. Spacing
    the cut in POINTS rather than degrees means the on-screen density is the
    same everywhere: a state only loses chips if it actually had them stacked.

    Deterministic -- points are sorted before bucketing, so the same input
    always yields the same subset. `key` extracts (lat, lon) from an item;
    the default reads dict entries the mesonet lists use.
    """
    if not stations:
        return stations
    if key is None:
        def key(s):
            return (s['lat'], s['lon'])
    if axes_size_in is None:
        if ax is None:
            raise ValueError("thin_by_spacing needs ax or axes_size_in")
        fw, fh = ax.figure.get_size_inches()
        pos = ax.get_position()
        axes_size_in = (pos.width * fw, pos.height * fh)

    ppd = points_per_degree(extent, axes_size_in)
    cell = min_sep_pt / ppd          # bucket edge, in degrees
    if cell <= 0:
        return stations

    ordered = sorted(stations, key=lambda s: (round(key(s)[0], 6),
                                              round(key(s)[1], 6)))
    # Greedy min-distance, with a spatial hash so the neighbour test stays O(1).
    # One-per-bucket alone is not enough: two points either side of a shared
    # bucket edge can be arbitrarily close, which is exactly how the stacked
    # pairs survived. Buckets are min_sep wide, so any point closer than
    # min_sep must fall in this bucket or one of the eight around it.
    grid = {}
    kept = []
    sep2 = cell * cell
    for s in ordered:
        lat, lon = key(s)
        bi, bj = int(math.floor(lat / cell)), int(math.floor(lon / cell))
        clash = False
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for (olat, olon) in grid.get((bi + di, bj + dj), ()):
                    if (lat - olat) ** 2 + (lon - olon) ** 2 < sep2:
                        clash = True
                        break
                if clash:
                    break
            if clash:
                break
        if clash:
            continue
        grid.setdefault((bi, bj), []).append((lat, lon))
        kept.append(s)
    return kept

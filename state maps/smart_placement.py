"""
Candidate-slot label placement for the GA weather map.

Drop-in replacement for `_resolve_text_collisions`. Instead of nudging boxes
around with continuous repulsion (which oscillates and never converges in dense
clusters), this evaluates a fixed set of candidate positions per label and picks
the best collision-free one, hardest-to-place labels first. It is deterministic,
converges in a single pass, and treats the map frame + legend corners as
hard "no-go" zones so boxes can't run off the image or onto the legends.

All geometry is done in DISPLAY (pixel) space so it is isotropic — no more
"0.5 degree leash" that means different things in x and y.
"""

import numpy as np
from matplotlib.offsetbox import AnnotationBbox


# ----------------------------------------------------------------------
# small rectangle helpers (everything is [x0, y0, x1, y1] in display px)
# ----------------------------------------------------------------------
def _rect_from_extent(ext):
    return [ext.x0, ext.y0, ext.x1, ext.y1]


def _overlap_area(a, b, pad=0.0):
    """Overlap area of two rects, inflating each by `pad` px. 0 if disjoint."""
    ax0, ay0, ax1, ay1 = a[0] - pad, a[1] - pad, a[2] + pad, a[3] + pad
    bx0, by0, bx1, by1 = b
    dx = min(ax1, bx1) - max(ax0, bx0)
    dy = min(ay1, by1) - max(ay0, by0)
    if dx <= 0 or dy <= 0:
        return 0.0
    return dx * dy


def _inside(rect, frame):
    """True if rect is fully inside frame."""
    return (rect[0] >= frame[0] and rect[1] >= frame[1] and
            rect[2] <= frame[2] and rect[3] <= frame[3])


def _centered_rect(cx, cy, w, h):
    return [cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0]


def _display_box(item, renderer):
    """Window extent in display coords for Text / AnnotationBbox / Patch."""
    try:
        return _rect_from_extent(item.get_window_extent(renderer=renderer))
    except Exception:
        # Fallback for patches that don't implement get_window_extent cleanly
        try:
            tb = item.get_path().get_extents()
            disp = item.get_transform().transform(
                [(tb.x0, tb.y0), (tb.x1, tb.y1)])
            x0, y0 = disp[0]
            x1, y1 = disp[1]
            return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
        except Exception:
            return None


# ----------------------------------------------------------------------
# main entry point
# ----------------------------------------------------------------------
def resolve_label_placement(
    fig, ax, items,
    margin_px=8,            # keep this many px between any box and the frame edge
    pad_px=6,               # min gap enforced between any two boxes
    n_directions=16,        # candidate ring resolution around each station
    radius_steps=(0.55, 0.9, 1.35, 1.9, 2.6),  # ring radii (× base offset)
    w_station=1.0,          # cost weight: distance of box from its station
    w_pref=0.7,             # cost weight: distance of box from your hand-tuned pos
    base_floor=0.6,         # min candidate-ring radius as fraction of box diagonal
    base_cap=None,          # max candidate-ring radius as fraction of box diagonal (None = uncapped)
    keep_preferred_if_clear=True,
    reserved_axes_fracs=None,
    refine_passes=1,
    verbose=False,
):
    """
    items: list of dicts {'item': artist, 'fixed': bool}. Movable items
           (fixed=False) should be AnnotationBbox and SHOULD carry:
              artist.anchor   = (lon, lat)  -> station the label belongs to
              artist.leader_line (optional) -> dotted line to update
           If artist.anchor is missing it's read from the leader line origin,
           and failing that from the box's current position.

    reserved_axes_fracs: list of (x0, y0, x1, y1) rectangles in AXES-FRACTION
           (0..1) that boxes must avoid — use this to fence off your legends.
           Defaults below match the three corner legends on the GA map; tune to
           taste. Set to [] to disable.
    """
    if not items:
        return

    if reserved_axes_fracs is None:
        reserved_axes_fracs = [
            (0.575, 0.795, 1.0, 1.0),   # upper-right: static symbol key
            (0.0, 0.93, 0.175, 1.0),    # upper-left: Active Alerts box
            (0.0, 0.0, 0.205, 0.175),   # lower-left: Station Flight Rules box
        ]

    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
    except Exception:
        return

    # --- frame (allowed region) in display coords, shrunk by margin ---
    fext = ax.get_window_extent(renderer=renderer)
    frame = [fext.x0 + margin_px, fext.y0 + margin_px,
             fext.x1 - margin_px, fext.y1 - margin_px]

    # --- static forbidden rects: legend corners + every fixed item ---
    forbidden = []
    for (fx0, fy0, fx1, fy1) in reserved_axes_fracs:
        (dx0, dy0) = ax.transAxes.transform((fx0, fy0))
        (dx1, dy1) = ax.transAxes.transform((fx1, fy1))
        forbidden.append([min(dx0, dx1), min(dy0, dy1),
                          max(dx0, dx1), max(dy0, dy1)])

    for entry in items:
        if entry.get('fixed', False):
            box = _display_box(entry['item'], renderer)
            if box is not None:
                forbidden.append(box)

    # --- gather movable labels ---
    movers = []
    for entry in items:
        if entry.get('fixed', False):
            continue
        art = entry['item']
        box = _display_box(art, renderer)
        if box is None:
            continue
        w = box[2] - box[0]
        h = box[3] - box[1]

        # current (preferred) box center in display coords
        if isinstance(art, AnnotationBbox):
            pref_disp = ax.transData.transform(art.xy)
        else:
            pref_disp = ax.transData.transform(art.get_position())

        # anchor (station) in display coords
        anchor = getattr(art, 'anchor', None)
        if anchor is None and hasattr(art, 'leader_line'):
            xd = art.leader_line.get_xdata()
            yd = art.leader_line.get_ydata()
            anchor = (xd[0], yd[0])
        if anchor is None:
            anchor = art.xy if isinstance(art, AnnotationBbox) else art.get_position()
        anchor_disp = ax.transData.transform(anchor)

        movers.append({
            'art': art, 'w': w, 'h': h,
            'pref': np.array(pref_disp, dtype=float),
            'anchor': np.array(anchor_disp, dtype=float),
        })

    if not movers:
        return

    # --- place hardest first: densest neighbourhoods, then biggest boxes ---
    def density(m):
        return sum(1 for o in movers
                   if o is not m and np.hypot(*(o['anchor'] - m['anchor'])) < 140)
    movers.sort(key=lambda m: (density(m), m['w'] * m['h']), reverse=True)

    placed = list(forbidden)        # rects already occupied
    assignments = {}                # id(art) -> chosen center (display)

    def candidates(m):
        """Yield candidate centers (display coords), best-intent first."""
        diag = np.hypot(m['w'], m['h'])
        pa = np.hypot(*(m['pref'] - m['anchor']))      # hand-tuned distance
        if base_cap is not None:
            pa = min(pa, base_cap * diag)              # don't let a far pref fling the ring out
        base = max(pa, base_floor * diag)              # ...but always clear the dot
        pref_dir = m['pref'] - m['anchor']
        nrm = np.hypot(*pref_dir)
        start_ang = np.arctan2(pref_dir[1], pref_dir[0]) if nrm > 1e-6 else 0.0

        # 1) the user's hand-tuned spot first
        yield m['pref']
        # 2) a ring, swept outward from the preferred direction
        for r in radius_steps:
            for k in range(n_directions):
                # alternate +/- around the preferred bearing so we stay close to intent
                step = ((k + 1) // 2) * (2 * np.pi / n_directions)
                ang = start_ang + (step if k % 2 else -step)
                cx = m['anchor'][0] + base * r * np.cos(ang)
                cy = m['anchor'][1] + base * r * np.sin(ang)
                yield np.array([cx, cy])

    def cost(m, center):
        return (w_station * np.hypot(*(center - m['anchor'])) +
                w_pref * np.hypot(*(center - m['pref'])))

    def best_slot(m, occupied):
        best, best_cost = None, None
        soft_best, soft_cost = None, None   # least-bad fallback if nothing is clean
        for c in candidates(m):
            rect = _centered_rect(c[0], c[1], m['w'], m['h'])
            if not _inside(rect, frame):
                continue  # never allow off-frame
            ov = sum(_overlap_area(rect, p, pad=pad_px) for p in occupied)
            cst = cost(m, c)
            if ov == 0:
                if best_cost is None or cst < best_cost:
                    best, best_cost = c, cst
            penalised = cst + ov * 5.0
            if soft_cost is None or penalised < soft_cost:
                soft_best, soft_cost = c, penalised
        if best is not None:
            return best, True
        return soft_best, False

    for m in movers:
        c, clean = best_slot(m, placed)
        if c is None:
            c = m['pref']            # absolute last resort
        if keep_preferred_if_clear and clean:
            # if the original preferred slot itself is clean, keep it verbatim
            pref_rect = _centered_rect(m['pref'][0], m['pref'][1], m['w'], m['h'])
            if _inside(pref_rect, frame) and \
               sum(_overlap_area(pref_rect, p, pad=pad_px) for p in placed) == 0:
                c = m['pref']
        assignments[id(m['art'])] = c
        placed.append(_centered_rect(c[0], c[1], m['w'], m['h']))

    # --- optional refinement: re-seat each label against the FINAL layout ---
    for _ in range(max(0, refine_passes)):
        changed = False
        for m in movers:
            others = [r for k, r in
                      ((id(o['art']), _centered_rect(*assignments[id(o['art'])],
                                                     o['w'], o['h']))
                       for o in movers) if k != id(m['art'])]
            c, clean = best_slot(m, forbidden + others)
            if c is not None:
                old = assignments[id(m['art'])]
                if np.hypot(*(c - old)) > 0.5:
                    assignments[id(m['art'])] = c
                    changed = True
        if not changed:
            break

    # --- write positions back to the artists + fix the leader lines ---
    inv = ax.transData.inverted()
    for m in movers:
        c = assignments[id(m['art'])]
        new_xy = inv.transform(c)
        art = m['art']
        try:
            if isinstance(art, AnnotationBbox):
                art.xy = (new_xy[0], new_xy[1])
            else:
                art.set_position((new_xy[0], new_xy[1]))
            if hasattr(art, 'leader_line'):
                ln = art.leader_line
                xd, yd = ln.get_xdata(), ln.get_ydata()
                ln.set_xdata([xd[0], new_xy[0]])
                ln.set_ydata([yd[0], new_xy[1]])
        except Exception:
            pass

    if verbose:
        # report any residual overlaps so you can see it actually worked
        rects = [_centered_rect(*assignments[id(m['art'])], m['w'], m['h'])
                 for m in movers]
        bad = 0
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                if _overlap_area(rects[i], rects[j]) > 1:
                    bad += 1
        offframe = sum(0 if _inside(r, frame) else 1 for r in rects)
        print(f"[placement] {len(movers)} labels, "
              f"{bad} residual overlaps, {offframe} off-frame")


# ----------------------------------------------------------------------
# bounded placer — honours hand-tuned positions, cannot fly labels away
# ----------------------------------------------------------------------
def place_city_labels(
    fig, ax, items,
    margin_px=8,               # keep this many px between any card and the frame
    pad_px=5,                  # min gap enforced between two cards
    max_shift_frac=0.6,        # HARD cap: a card may move at most this × its own
                               # display diagonal away from its hand-tuned spot
    # Nudge radii as fractions of the cap. The two fine leading steps matter:
    # without them the SMALLEST possible move is 0.3*cap, so a card with a
    # sliver of overlap (e.g. grazing a legend) jumps a huge distance instead
    # of sliding over by a few pixels.
    radius_steps=(0.08, 0.16, 0.3, 0.5, 0.7, 0.85, 1.0),
    n_directions=24,           # ring resolution
    reserved_axes_fracs=None,  # legend corners to avoid (axes-fraction rects)
    refine_passes=3,           # re-seat passes against the final layout (declump)
    verbose=False,
):
    """Deterministic, hard-capped placement for the GA town cards.

    Unlike resolve_label_placement (which builds a candidate ring around the
    *station* and can fling a big card far enough to land in the wrong region),
    this seeds each card at its PREFERRED position — art.xy, set to the
    hand-tuned CUSTOM_LAYOUTS spot — and only nudges it a small, hard-capped
    amount to clear overlaps. The cap is `max_shift_frac` × the card's own
    display diagonal, so a south-GA town's card can never drift up to north GA.

    items: [{'item': artist, 'fixed': bool}]. Movable cards (fixed=False) are
    AnnotationBbox seeded at their preferred position and should carry
    `artist.anchor = (lon, lat)` (the station dot) and, optionally,
    `artist.leader_line` (redrawn from the dot to the final card position).
    """
    if not items:
        return

    if reserved_axes_fracs is None:
        reserved_axes_fracs = [
            (0.575, 0.795, 1.0, 1.0),   # upper-right: static symbol key
            (0.0, 0.0, 0.205, 0.175),   # lower-left: Station Flight Rules box
        ]

    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
    except Exception:
        return

    fext = ax.get_window_extent(renderer=renderer)
    frame = [fext.x0 + margin_px, fext.y0 + margin_px,
             fext.x1 - margin_px, fext.y1 - margin_px]

    # Clip the allowed frame to the DRAWN MAP data area. Cartopy letterboxes the
    # geographic map inside the axes rect (dead #333 background fills the slack),
    # so the axes window extent alone would let a card drift off the map into
    # that gray margin. Intersecting with the projected data-extent bbox
    # guarantees every placed card stays over the actual map imagery.
    try:
        ext = ax.get_extent()   # (lon_min, lon_max, lat_min, lat_max) in data crs
        corners = ax.transData.transform([(ext[0], ext[2]), (ext[1], ext[3])])
        mb = [min(corners[0][0], corners[1][0]), min(corners[0][1], corners[1][1]),
              max(corners[0][0], corners[1][0]), max(corners[0][1], corners[1][1])]
        frame = [max(frame[0], mb[0] + margin_px), max(frame[1], mb[1] + margin_px),
                 min(frame[2], mb[2] - margin_px), min(frame[3], mb[3] - margin_px)]
    except Exception:
        pass

    # static obstacles: legend corners + every fixed item (station dots, silent labels)
    forbidden = []
    forbidden_src = []          # parallel labels, only consumed by FB_PLACE_DEBUG
    for (fx0, fy0, fx1, fy1) in reserved_axes_fracs:
        (dx0, dy0) = ax.transAxes.transform((fx0, fy0))
        (dx1, dy1) = ax.transAxes.transform((fx1, fy1))
        forbidden.append([min(dx0, dx1), min(dy0, dy1),
                          max(dx0, dx1), max(dy0, dy1)])
        forbidden_src.append('reserved-rect')
    for entry in items:
        if entry.get('fixed', False):
            b = _display_box(entry['item'], renderer)
            if b is not None:
                forbidden.append(b)
                forbidden_src.append(type(entry['item']).__name__)

    # movable cards, each seeded at its preferred (hand-tuned) position. We work
    # in the box's *center* (from its rendered extent), and remember the offset
    # between that center and the artist's own xy so this is correct whether the
    # card is centered on xy or left/right-aligned to it (box_alignment).
    movers = []
    for entry in items:
        if entry.get('fixed', False):
            continue
        art = entry['item']
        box = _display_box(art, renderer)
        if box is None:
            continue
        w, h = box[2] - box[0], box[3] - box[1]
        box_center = np.array([(box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0], float)
        xy_data = art.xy if isinstance(art, AnnotationBbox) else art.get_position()
        xy_disp = np.array(ax.transData.transform(xy_data), float)
        offset = box_center - xy_disp                 # box center relative to art.xy
        anchor_data = getattr(art, 'anchor', None)
        if anchor_data is None:
            anchor_data = xy_data
        anchor = np.array(ax.transData.transform(anchor_data), float)
        movers.append({'art': art, 'w': w, 'h': h,
                       'pref': box_center, 'anchor': anchor, 'offset': offset})

    if not movers:
        return

    # place the most crowded cards first (they have the least freedom)
    def density(m):
        return sum(1 for o in movers
                   if o is not m and np.hypot(*(o['pref'] - m['pref'])) < 160)
    movers.sort(key=lambda m: (density(m), m['w'] * m['h']), reverse=True)

    def candidates(m):
        """Preferred spot first, then rings strictly within the hard cap."""
        cap = max_shift_frac * np.hypot(m['w'], m['h'])
        yield m['pref']
        for r in radius_steps:
            for k in range(n_directions):
                ang = 2.0 * np.pi * k / n_directions
                yield m['pref'] + cap * r * np.array([np.cos(ang), np.sin(ang)])

    import os as _os
    if _os.environ.get('FB_PLACE_DEBUG'):
        for m in movers:
            pr = _centered_rect(m['pref'][0], m['pref'][1], m['w'], m['h'])
            hits = [(round(_overlap_area(pr, f, pad=pad_px)), s)
                    for f, s in zip(forbidden, forbidden_src)
                    if _overlap_area(pr, f, pad=pad_px) > 0]
            hits.sort(reverse=True)
            inside = _inside(pr, frame)
            print(f"[place-debug] pref inside_frame={inside} "
                  f"ov_total={sum(h[0] for h in hits)} hits={hits[:6]}")

    placed = list(forbidden)
    for m in movers:
        best, best_key = None, None
        for c in candidates(m):
            rect = _centered_rect(c[0], c[1], m['w'], m['h'])
            if not _inside(rect, frame):
                continue
            ov = sum(_overlap_area(rect, p, pad=pad_px) for p in placed)
            key = (ov, float(np.hypot(*(c - m['pref']))))  # least overlap, then least shift
            if best_key is None or key < best_key:
                best, best_key = c, key
            if ov == 0 and best_key[1] == 0.0:
                break                       # preferred spot is already clean
        if best is None:                    # nothing fit inside the frame -> stay put
            best = m['pref']
        m['final'] = best
        placed.append(_centered_rect(best[0], best[1], m['w'], m['h']))

    # --- refinement: re-seat each still-overlapping card against the FINAL
    #     layout so an early, greedily-placed card can't permanently block a
    #     later one. Only accept a move that STRICTLY reduces its overlap, so
    #     this always converges (and never makes the map worse). ---
    for _ in range(max(0, refine_passes)):
        changed = False
        for m in movers:
            obstacles = forbidden + [
                _centered_rect(o['final'][0], o['final'][1], o['w'], o['h'])
                for o in movers if o is not m]
            cur_rect = _centered_rect(m['final'][0], m['final'][1], m['w'], m['h'])
            cur_ov = sum(_overlap_area(cur_rect, p, pad=pad_px) for p in obstacles)
            if cur_ov == 0:
                continue
            best, best_key = None, None
            for c in candidates(m):
                rect = _centered_rect(c[0], c[1], m['w'], m['h'])
                if not _inside(rect, frame):
                    continue
                ov = sum(_overlap_area(rect, p, pad=pad_px) for p in obstacles)
                key = (ov, float(np.hypot(*(c - m['pref']))))
                if best_key is None or key < best_key:
                    best, best_key = c, key
                if ov == 0 and best_key[1] == 0.0:
                    break
            if best is not None and best_key[0] < cur_ov:
                m['final'] = best
                changed = True
        if not changed:
            break

    # write positions back + redraw leader lines from the station dot. m['final']
    # is the desired box CENTER; back out the artist's xy via the stored offset so
    # box_alignment is honoured, and aim the leader line at the box center.
    inv = ax.transData.inverted()
    for m in movers:
        center_disp = m['final']
        art = m['art']
        try:
            art_xy = inv.transform(center_disp - m['offset'])
            if isinstance(art, AnnotationBbox):
                art.xy = (art_xy[0], art_xy[1])
            else:
                art.set_position((art_xy[0], art_xy[1]))
            if hasattr(art, 'leader_line'):
                center_data = inv.transform(center_disp)
                ln = art.leader_line
                xd, yd = ln.get_xdata(), ln.get_ydata()
                ln.set_xdata([xd[0], center_data[0]])
                ln.set_ydata([yd[0], center_data[1]])
        except Exception:
            pass

    if verbose:
        rects = [_centered_rect(m['final'][0], m['final'][1], m['w'], m['h'])
                 for m in movers]
        bad = sum(1 for i in range(len(rects)) for j in range(i + 1, len(rects))
                  if _overlap_area(rects[i], rects[j]) > 1)
        print(f"[place_city_labels] {len(movers)} cards, {bad} residual overlaps, "
              f"shift capped at {max_shift_frac:.2f}× box diagonal")

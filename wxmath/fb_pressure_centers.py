"""H/L pressure-centre stamps, derived from the pressure field a chart already has.

WHY THIS EXISTS AS ITS OWN MODULE.

The H/L stamps used to come from one place: WPC's national ArcGIS feed
(natl_fcst_wx_chart). That feed is North America, current issuance only — so
every OCONUS region, every forecast hour and every archived hour drew isobars
with no centre marked on them at all. On a STATE-scale map it fails for a third
reason: a single state is a few degrees across and usually has no WPC centre
inside it, so those charts almost never showed one either.

Deriving the centres from the pressure grid the chart is already holding fixes
all three, and it has to be available to two trees that share no code — the
regional engine (weather_maps) and the standalone state maps — so it lives here
rather than in either of them.

SCALE IS THE WHOLE PROBLEM. A CONUS chart and a Georgia chart want different
numbers for every knob: 5 deg is a sensible separation between two synoptic
centres and larger than the entire state of Georgia. Every threshold below is
therefore derived from the DOMAIN SPAN unless the caller pins it, so one
function behaves at 70 deg and at 4.

Two mistakes this is deliberately shaped around, both found by testing:

  * PROMINENCE must be measured over a wider window than DETECTION. Measured
    over the same radius, a broad synoptic low rises barely a hPa before the
    window ends and fails its own test — the deeper the system, the wider it
    is, so the naive version rejects exactly the centres that matter most.
  * EDGE cells must be excluded. maximum_filter pads at the array boundary, so
    every corner cell is trivially a local extremum and stamps an H on the map
    frame. A centre that near the edge also cannot be shown to be closed, which
    is why a hand analyst does not label one there either.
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
import logging

import cartopy.crs as ccrs
import matplotlib.patheffects as pe
import numpy as np
from scipy.ndimage import gaussian_filter, maximum_filter, minimum_filter


# The classic colours: red L, blue H.
HL_COLORS = {'L': '#FF3B30', 'H': '#2E7DFF'}

# Knobs as a FRACTION of the domain span, with absolute floors and caps so a
# hemispheric chart does not get a 30-deg separation and a county-scale one does
# not get a 0.2-deg one. The defaults reproduce the synoptic behaviour on a
# CONUS-width chart (span ~70 deg -> neigh 5.0, prom 12.0, edge 3.0, sep 6.0).
_CONUS_SPAN = 70.0            # the span the synoptic numbers were tuned on
NEIGH_FRAC, NEIGH_MIN, NEIGH_MAX = 5.0 / _CONUS_SPAN, 0.8, 5.0    # detection
PROM_FRAC, PROM_MIN, PROM_MAX = 12.0 / _CONUS_SPAN, 2.0, 12.0     # prominence
EDGE_FRAC, EDGE_MIN, EDGE_MAX = 3.0 / _CONUS_SPAN, 0.25, 3.0      # frame keep-out
SEP_FRAC, SEP_MIN, SEP_MAX = 6.0 / _CONUS_SPAN, 1.0, 6.0          # stamp spacing

# How far the centre has to stand out from the air around it. Also scaled: a
# state-scale frame may hold only the flank of a system, where the whole
# in-frame range is a couple of hPa, and a fixed 2 hPa bar would stamp nothing.
# 0.12 rather than something larger because on a SMALL frame the prominence
# WINDOW is necessarily a big fraction of the domain, so a centre cannot rise
# as far inside it before the window runs out of map. A Georgia-scale low of
# 9 hPa clears 1.6 hPa over its 2-deg window; a stricter bar rejected it.
PROM_HPA_MAX = 2.0
PROM_HPA_FRAC_OF_RANGE = 0.12


def _scaled(span, frac, lo, hi):
    return float(min(max(span * frac, lo), hi))


# ---------------------------------------------------------------------------
# THE CLOSED-ISOBAR RULE
# ---------------------------------------------------------------------------
# Evan, 2026-09-19, at a tropical Atlantic thickness chart carrying fifteen
# H and L stamps over a pressure field four millibars deep: "there should only
# be a high or low stamp inside a closed contour line or isobar". That is the
# hand analyst's rule, and it is the right one: a center is a closed
# circulation, and what shows a circulation is closed on a chart is an isobar
# that closes around it. A local extremum is only a bump -- the flat summer
# tropics are full of them, and half of them are terrain showing through the
# sea-level reduction.
#
# The smallest ring that counts, as a fraction of the frame's span. A peak a
# tenth of a millibar over a drawn level is circled by a ring two cells
# across, which nobody reading the chart would call an isobar; the test then
# looks to the next level out instead of passing on a technicality.
MIN_RING_FRAC = 0.012
# How far below its contour's own extreme a center may sit and still own it.
# A finder that smooths harder than the chart contours lands a cell or two
# off the drawn peak; anything further down is a shoulder of someone else's
# high, inside that high's isobar rather than its own.
PEAK_TOL_HPA = 0.5
# THE EXCEPTION, his too, an hour later, at a 1039 mb high over Quebec with
# three isobars wrapped around it and no H, because every one of them left the
# top of the frame: "make an exception if the isobars are cut off by the image".
# A caller holding pressure data PAST the frame should simply test closure out
# there (hand this function the wide field and no extent), which is an answer
# rather than an exception. One that holds only its own frame passes
# cut_ok=True, and a ring cut by the edge then counts while it is still
# COMPACT -- no more than this fraction of the frame. That is what separates
# a high sitting on the border from a bump in the flat tropics, whose
# "enclosing isobar" is cut by the image too, after wandering across half of
# it.
CUT_MAX_FRAC = 0.10

# THE TERRAIN GUARD. Sea-level pressure over high ground is an extrapolation
# through rock, and what it produces is centers locked to the terrain: a
# closed ring that traces the range it sits on, real as a contour and
# meaningless as a circulation. The closed-isobar rule passes every one of
# them -- Guatemala's highlands, the Hindu Kush, the Ethiopian plateau and
# Greenland's ice were all stamped H on the first charts it ran on -- so Evan
# asked for a guard (2026-09-19).
#
# A flat cutoff cannot be it. Measured on a half-degree mean of the ground
# under real stamps: Guatemala's bogus high stands at 1,541 m, and the
# Oregon-Nevada high on the chart he approved the day before at 1,619; the
# Great Basin, home of a classic and entirely real winter high, is at 1,900.
# What separates them is SIZE. A terrain bump owns a ring the size of its
# range and then the next isobar out belongs to something else; a real high
# owns ring after ring, out to ten degrees across.
#
#   above TERRAIN_HARD_M            never stamped: Tibet, the Altiplano, the
#                                   ice sheets, the spine of the Rockies and
#                                   the Hindu Kush, where the plateau is as
#                                   wide as any high and size proves nothing
#   TERRAIN_SOFT_M .. HARD          stamped only when the LARGEST closed ring
#                                   it still owns is TERRAIN_RING_DEG across
#                                   (a true distance: cosine of latitude in)
#   below TERRAIN_SOFT_M            untouched
#
# Lows as well as highs: the reduction is no better at one than the other.
# The ground is read off a TERRAIN_SMOOTH_DEG mean, because a stamp's own
# cell is a summit or a valley by luck (Guatemala's was 3,499 m).
TERRAIN_SOFT_M = 1500.0
TERRAIN_HARD_M = 2500.0
TERRAIN_RING_DEG = 4.0
TERRAIN_SMOOTH_DEG = 0.5


def closed_isobar_filter(centers, field, levels, grid_x, grid_y, extent=None,
                         peak_tol=PEAK_TOL_HPA, min_ring_frac=MIN_RING_FRAC,
                         cut_ok=False, cut_max_frac=CUT_MAX_FRAC,
                         span_deg=None, elev_m=None):
    """The members of ``centers`` that stand inside a CLOSED drawn isobar.

    ``field`` is the pressure surface AS CONTOURED (smoothed the way the
    chart's isobars were) and ``levels`` the levels drawn, so the test is
    made against the lines a reader can see. ``centers`` are dicts carrying
    'kind' ('H' or 'L') and either grid indices 'j', 'i' or 'lon', 'lat'.

    A high passes when the region at or above some drawn level, connected to
    it, (1) lies wholly inside the frame -- a contour that runs off the chart
    is not closed on it, and every contour outside that one runs off too --
    (2) is big enough to be seen as a ring (MIN_RING_FRAC), and (3) has this
    center as its peak: a shoulder inside a bigger high's isobar has no
    isobar of its own. Lows mirror it. One stamp per closed contour, the most
    extreme.

    ``extent`` is the box a contour has to close inside: the chart's frame,
    or None for the whole grid -- which is how a caller holding data past its
    frame lets an isobar close out there. ``cut_ok`` lets a ring the box cuts
    count while it stays compact (see CUT_MAX_FRAC); such a survivor carries
    'cut': True. ``span_deg`` is the span of the IMAGE when that is not the
    box: the smallest ring that counts is sized to what a reader can see, so
    a wide field must not raise it. ``elev_m`` is the ground on the same
    mesh, meters, and turns the terrain guard on (see TERRAIN_SOFT_M); None
    -- offline, or a caller with no DEM -- simply skips it.

    Returns the survivors in their original order, each with 'closed' set to
    the level of the isobar that encloses it. Raises nothing the caller must
    handle beyond what numpy raises on a malformed grid; callers run it
    inside their own soft catch.
    """
    from scipy.ndimage import binary_erosion, find_objects, label

    f = np.asarray(field, dtype=float)
    gx = np.asarray(grid_x, dtype=float)
    gy = np.asarray(grid_y, dtype=float)
    lv = np.unique(np.asarray(levels, dtype=float))
    lv = lv[np.isfinite(lv)]
    if not centers or lv.size == 0 or f.ndim != 2 or f.shape != gx.shape:
        return []
    if extent is None:
        extent = [float(np.nanmin(gx)), float(np.nanmax(gx)),
                  float(np.nanmin(gy)), float(np.nanmax(gy))]
    frame = ((gx >= extent[0]) & (gx <= extent[1])
             & (gy >= extent[2]) & (gy <= extent[3]))
    fin = np.isfinite(f)
    # One cell in from the frame, from the array's own edge, and from any
    # hole in the data: a region reaching that ring has a contour that leaves
    # the chart, or stops where the field does.
    inner = binary_erosion(frame & fin, border_value=0)
    span = float(span_deg) if span_deg else max(
        float(extent[1]) - float(extent[0]),
        float(extent[3]) - float(extent[2]))
    cell = (abs(float(np.nanmean(np.diff(gy[:, 0]))))
            * abs(float(np.nanmean(np.diff(gx[0, :])))))
    min_cells = max(4.0, 0.25 * np.pi * (min_ring_frac * span) ** 2
                    / max(cell, 1e-9))
    cut_cells = float(cut_max_frac) * float(frame.sum())
    lat1, lon1 = gy[:, 0], gx[0, :]
    ground = None
    if elev_m is not None:
        try:
            e = np.asarray(elev_m, dtype=float)
            if e.shape == f.shape:
                d_lat = abs(float(np.nanmean(np.diff(gy[:, 0])))) or 0.25
                ground = gaussian_filter(np.where(np.isfinite(e) & (e > 0), e, 0.0),
                                         sigma=max(0.5, TERRAIN_SMOOTH_DEG / d_lat))
        except Exception:
            ground = None
    # True area per cell, in square degrees of LATITUDE, for the ring's size.
    cell_area = cell * np.cos(np.radians(np.clip(gy, -89.0, 89.0)))
    labeled = {}                       # (kind, level) -> (labels, slices)

    def _region(kind, level, j, i):
        key = (kind, float(level))
        if key not in labeled:
            lab, _n = label(fin & ((f >= level) if kind == 'H' else (f <= level)))
            labeled[key] = (lab, find_objects(lab))
        lab, boxes = labeled[key]
        cid = int(lab[j, i])
        if cid == 0:
            return None, None, 0
        box = boxes[cid - 1]
        return box, lab[box] == cid, cid

    best = {}                          # (kind, level, region) -> (value, n)
    closed_at = {}
    for n, c in enumerate(centers):
        kind = str(c.get('kind'))
        if kind not in ('H', 'L'):
            continue
        if 'j' in c and 'i' in c:
            j, i = int(c['j']), int(c['i'])
        else:
            j = int(np.argmin(np.abs(lat1 - float(c['lat']))))
            i = int(np.argmin(np.abs(lon1 - float(c['lon']))))
        v = float(f[j, i])
        if not np.isfinite(v):
            continue
        ladder = lv[lv < v - 1e-6][::-1] if kind == 'H' else lv[lv > v + 1e-6]
        for level in ladder:           # innermost contour first
            box, region, cid = _region(kind, level, j, i)
            if region is None:
                break
            size = int(region.sum())
            cut = bool((region & ~inner[box]).any())
            if cut and not (cut_ok and size <= cut_cells):
                break                  # runs off the chart; so does every outer one
            if size < min_cells:
                if cut:
                    break              # a sliver on the border is evidence of nothing
                continue               # too small to read as a ring; look outward
            vals = f[box][region]
            peak = float(vals.max() if kind == 'H' else vals.min())
            if abs(peak - v) > peak_tol:
                break                  # a shoulder of the center that owns this ring
            if cut:
                # The exception is for a center ON the chart whose isobars
                # the image cuts. A high past the edge also leaves a compact
                # sliver of ring in the corner, with pressure still rising
                # where the data stops: its extreme is on the rim.
                where = np.argmax(vals) if kind == 'H' else np.argmin(vals)
                if not inner[box][region][where]:
                    break
            if ground is not None and ground[j, i] >= TERRAIN_SOFT_M:
                if ground[j, i] >= TERRAIN_HARD_M:
                    break
                # The largest ring this center still owns, walking outward.
                across, at = 0.0, list(ladder).index(level)
                for outer in ladder[at:]:
                    obox, oreg, _oc = _region(kind, outer, j, i)
                    if oreg is None or (oreg & ~inner[obox]).any():
                        break
                    ovals = f[obox][oreg]
                    opeak = float(ovals.max() if kind == 'H' else ovals.min())
                    if abs(opeak - v) > peak_tol:
                        break
                    across = 2.0 * np.sqrt(float(cell_area[obox][oreg].sum()) / np.pi)
                if across < TERRAIN_RING_DEG:
                    break              # a ring the size of the range it sits on
            key = (kind, float(level), cid)
            rank = v if kind == 'H' else -v
            if key not in best or rank > best[key][0]:
                best[key] = (rank, n)
            closed_at[n] = (float(level), cut)
            break
    keep = {n for _rank, n in best.values()}
    return [dict(c, closed=closed_at[n][0], cut=closed_at[n][1])
            for n, c in enumerate(centers) if n in keep]


# How far in from the frame the hunt stops once the closed-isobar rule is on,
# as a share of the keep-out the prominence rule uses. That keep-out (3 deg on
# a CONUS-width chart) exists because a center near the edge "cannot be shown
# to be closed"; the rule now shows exactly that, one way or the other, and
# its cut-isobar exception is no use to a center the hunt never reaches.
CLOSED_EDGE_SHARE = 0.35


def drawn_isobars(ax, mslp_hpa):
    """(contoured field, drawn levels) when THIS pressure field was contoured
    on ``ax`` by the house isobar drawer, else None.

    weather_maps.draw_isobars leaves a note on the axes (``_fb_isobars``):
    what it was handed, what it contoured after smoothing, and the levels it
    drew after extending the ladder. A chart that stamps its centers next gets
    the closed-isobar rule with no change at its call site -- and a chart
    that contoured HEIGHTS, or another pressure field, or drew nothing, does
    not match and keeps the prominence rule alone. That is every state map:
    a frame a few degrees across holds the flank of a system and no closed
    isobar at all, which is what the prominence rule was built for.
    """
    note = getattr(ax, '_fb_isobars', None)
    if not isinstance(note, dict):
        return None
    try:
        field = np.asarray(note['field'], dtype=float)
        levels = np.asarray(note['levels'], dtype=float)
        p = np.asarray(mslp_hpa, dtype=float)
        if field.shape != p.shape or levels.size == 0:
            return None
        if note.get('raw') is not mslp_hpa:
            raw = np.asarray(note['raw'], dtype=float)
            if raw.shape != p.shape or not np.allclose(
                    raw[::7, ::7], p[::7, ::7], equal_nan=True):
                return None
        return field, levels
    except Exception:
        return None


def mark_pressure_centers(ax, grid_x, grid_y, mslp_hpa, extent=None,
                          neigh_deg=None, prom_hpa=None, prom_deg=None,
                          sep_deg=None, edge_deg=None, fontsize=None,
                          zorder=16.0, value=True, on_place=None,
                          on_centers=None):
    """Stamp H/L at the highs and lows of a pressure field. Returns the count.

    `extent` is [W, E, S, N] and is what every threshold scales off; pass it
    whenever the axes' own extent is not the frame you mean. Any knob given
    explicitly is used as-is.

    `on_place` is an optional callback handed the [(lon, lat), ...] of the
    stamps, so a caller with a label-collision registry can feed it (the
    regional engine registers them exactly like the jet-max stars, which is how
    city names learn to dodge them).

    `on_centers` is handed the same stamps as full dicts -- kind ('H'/'L'),
    lon, lat, val, prom -- for a caller that has to tell a high from a low.

    Never raises. It runs inside the draw path of every surface product, and a
    chart with no H/L on it is a far better outcome than no chart.
    """
    try:
        if mslp_hpa is None:
            return 0
        p = np.asarray(mslp_hpa, dtype=float)
        gx = np.asarray(grid_x, dtype=float)
        gy = np.asarray(grid_y, dtype=float)
        if p.shape != gx.shape or p.ndim != 2 or not np.isfinite(p).any():
            return 0
        if extent is None:
            extent = list(ax.get_extent(ccrs.PlateCarree()))
        span = max(float(extent[1]) - float(extent[0]),
                   float(extent[3]) - float(extent[2]))
        if not np.isfinite(span) or span <= 0:
            return 0

        neigh_deg = neigh_deg or _scaled(span, NEIGH_FRAC, NEIGH_MIN, NEIGH_MAX)
        prom_deg = prom_deg or _scaled(span, PROM_FRAC, PROM_MIN, PROM_MAX)
        edge_deg = edge_deg if edge_deg is not None else \
            _scaled(span, EDGE_FRAC, EDGE_MIN, EDGE_MAX)
        sep_deg = sep_deg or _scaled(span, SEP_FRAC, SEP_MIN, SEP_MAX)
        if fontsize is None:
            fontsize = float(min(15.0, max(9.0, 4.5 + 0.15 * span)))
        # The isobars this chart drew of this very field, if it drew any:
        # then a center has to stand inside a closed one (see drawn_isobars).
        drawn = drawn_isobars(ax, mslp_hpa)
        if drawn is not None:
            edge_deg = min(edge_deg, max(EDGE_MIN, CLOSED_EDGE_SHARE * edge_deg))

        lat1, lon1 = gy[:, 0], gx[0, :]
        d_deg = 0.5 * (abs(float(np.nanmean(np.diff(lat1)))) +
                       abs(float(np.nanmean(np.diff(lon1)))))
        if not np.isfinite(d_deg) or d_deg <= 0:
            return 0

        if prom_hpa is None:
            # Scaled to what the frame actually holds, capped at the synoptic
            # 2 hPa: a small domain may only contain a system's flank.
            rng = float(np.nanmax(p) - np.nanmin(p))
            prom_hpa = float(min(PROM_HPA_MAX,
                                 max(0.4, rng * PROM_HPA_FRAC_OF_RANGE)))

        # Smooth before hunting extrema: an unsmoothed analysis grid carries
        # gridpoint-scale noise that yields a dozen "centres" inside one low.
        ps = gaussian_filter(np.nan_to_num(p, nan=float(np.nanmean(p))),
                             sigma=max(1.0, 1.0 / d_deg))
        n = max(int(round(neigh_deg / d_deg)), 3)
        m = max(int(round(prom_deg / d_deg)), n + 2)
        hi = (maximum_filter(ps, size=n) == ps)
        lo = (minimum_filter(ps, size=n) == ps)
        rim_hi = maximum_filter(ps, size=m)
        rim_lo = minimum_filter(ps, size=m)

        cand = []
        for kind, sel in (('H', hi), ('L', lo)):
            for j, i in zip(*np.where(sel)):
                lon_v, lat_v = float(gx[j, i]), float(gy[j, i])
                if not (extent[0] + edge_deg <= lon_v <= extent[1] - edge_deg
                        and extent[2] + edge_deg <= lat_v <= extent[3] - edge_deg):
                    continue
                v = float(ps[j, i])
                prom = (v - float(rim_lo[j, i])) if kind == 'H' \
                    else (float(rim_hi[j, i]) - v)
                if not np.isfinite(prom) or prom < prom_hpa:
                    continue
                cand.append({'kind': kind, 'lon': lon_v, 'lat': lat_v,
                             'val': v, 'prom': prom})

        if drawn is not None and cand:
            cand = _closed_only(cand, drawn, gx, gy, extent, d_deg, neigh_deg)

        cand.sort(key=lambda c: -c['prom'])
        kept = []
        for c in cand:
            if any(np.hypot((c['lon'] - k['lon']) *
                            np.cos(np.deg2rad(0.5 * (c['lat'] + k['lat']))),
                            c['lat'] - k['lat']) < sep_deg for k in kept):
                continue
            kept.append(c)

        if drawn is not None and kept:
            # A center this near the edge is new (CLOSED_EDGE_SHARE): draw
            # its two lines of type whole, just inside.
            try:
                ax.apply_aspect()
                bb = ax.get_position()
                fw, fh = ax.figure.get_size_inches()
                pad_y = 1.25 * fontsize * (extent[3] - extent[2]) / max(bb.height * fh * 72.0, 1e-6)
                pad_x = 1.6 * fontsize * (extent[1] - extent[0]) / max(bb.width * fw * 72.0, 1e-6)
                for c in kept:
                    c['lon'] = float(np.clip(c['lon'], extent[0] + pad_x, extent[1] - pad_x))
                    c['lat'] = float(np.clip(c['lat'], extent[2] + pad_y, extent[3] - pad_y))
            except Exception:
                pass

        for c in kept:
            txt = c['kind'] + (f"\n{int(round(c['val']))}" if value else '')
            ax.text(c['lon'], c['lat'], txt, color=HL_COLORS[c['kind']],
                    fontsize=fontsize, fontweight='bold', ha='center',
                    va='center', linespacing=0.95, zorder=zorder,
                    clip_on=True, transform=ccrs.PlateCarree(),
                    path_effects=[pe.withStroke(linewidth=2.4,
                                                foreground='black'),
                                  pe.Normal()])
        if kept and callable(on_place):
            try:
                on_place([(c['lon'], c['lat']) for c in kept])
            except Exception:
                pass
        if kept and callable(on_centers):
            # The same stamps with their KIND and central value, for a caller
            # that has to treat highs and lows differently. boxology_origin
            # needs exactly that: a high IS an air mass (the Bermuda high is
            # mT incarnate) and can be labelled, while a low is where air
            # masses converge and has no single one to name -- so it keeps an
            # air-mass label out rather than attracting one. on_place cannot
            # serve that, and widening its tuples would break every existing
            # caller, so this is a second callback rather than a changed one.
            try:
                on_centers([dict(c) for c in kept])
            except Exception:
                pass
        if kept:
            print(f"• Pressure centers from the field: "
                  f"{sum(1 for c in kept if c['kind'] == 'H')} H, "
                  f"{sum(1 for c in kept if c['kind'] == 'L')} L"
                  + (" (each inside a closed isobar)" if drawn is not None else ""))
        return len(kept)
    except Exception as e:
        logging.warning(f"Pressure-center stamps skipped ({e})")
        return 0


def _closed_only(cand, drawn, gx, gy, extent, d_deg, neigh_deg):
    """``cand`` (mark_pressure_centers' prominent extrema) cut down to the
    ones inside a closed drawn isobar, each moved onto the contoured
    surface's own extremum.

    THE MOVE COMES FIRST, and is most of the work. The hunt smooths to about
    a degree so one low does not yield a dozen centers; the isobars are
    contoured off a field smoothed a third as hard. So a candidate stands a
    few cells off the drawn center -- far enough, around a tight low, to be
    outside its innermost ring, and to read several millibars shallower than
    the isobar it is supposed to be inside ("984" printed in a 980 ring).
    Position and value both come off the surface the reader is looking at.
    """
    field, levels = drawn
    half = max(2, int(round(0.5 * neigh_deg / d_deg)))
    moved, seen = [], set()
    for c in cand:
        j = int(np.argmin(np.abs(gy[:, 0] - c['lat'])))
        i = int(np.argmin(np.abs(gx[0, :] - c['lon'])))
        j0, j1 = max(0, j - half), min(field.shape[0], j + half + 1)
        i0, i1 = max(0, i - half), min(field.shape[1], i + half + 1)
        win = field[j0:j1, i0:i1]
        if not np.isfinite(win).any():
            continue
        k = np.nanargmax(win) if c['kind'] == 'H' else np.nanargmin(win)
        dj, di = np.unravel_index(int(k), win.shape)
        jj, ii = j0 + int(dj), i0 + int(di)
        if (c['kind'], jj, ii) in seen:
            continue
        seen.add((c['kind'], jj, ii))
        moved.append(dict(c, j=jj, i=ii, lon=float(gx[jj, ii]),
                          lat=float(gy[jj, ii]), val=float(field[jj, ii])))
    inside = [c for c in moved
              if extent[0] <= c['lon'] <= extent[1] and extent[2] <= c['lat'] <= extent[3]]
    elev = None
    try:
        import fb_boxology
        elev = fb_boxology.sample_dem(gx, gy)
    except Exception:
        elev = None
    whole = closed_isobar_filter(inside, field, levels, gx, gy,
                                 extent=list(extent), elev_m=elev)
    got = {(c['j'], c['i']) for c in whole}
    rest = [c for c in inside if (c['j'], c['i']) not in got]
    if rest:
        whole += closed_isobar_filter(rest, field, levels, gx, gy,
                                      extent=list(extent), cut_ok=True,
                                      elev_m=elev)
    logging.info(f"Pressure centers: {len(whole)} of {len(cand)} prominent "
                 f"extrema stand inside a closed isobar.")
    return whole


def mark_pressure_centers_from_da(ax, da, extent=None, **kw):
    """mark_pressure_centers for an xarray MSLP DataArray, as the state maps
    and the forecast suite hold it.

    Does the three things every caller would otherwise repeat: finds the
    coordinate names (Herbie grids carry longitude/latitude, others x/y),
    promotes 1-D axes to a mesh, and converts PASCALS to hPa. The unit test is
    the value itself rather than an attribute, because half these grids arrive
    with no units attribute at all and a 101325 plotted as a millibar reading
    is a chart nobody can use.
    """
    try:
        if da is None:
            return 0
        da = da.squeeze()
        try:
            lons, lats = da.longitude, da.latitude
        except AttributeError:
            try:
                lons, lats = da.x, da.y
            except AttributeError:
                return 0
        lons = np.asarray(getattr(lons, 'values', lons), dtype=float)
        lats = np.asarray(getattr(lats, 'values', lats), dtype=float)
        vals = np.asarray(getattr(da, 'values', da), dtype=float)
        if lons.ndim == 1 and lats.ndim == 1:
            lons, lats = np.meshgrid(lons, lats)
        lons = np.where(lons > 180.0, lons - 360.0, lons)
        if np.nanmax(vals) > 2000.0:          # pascals, not millibars
            vals = vals / 100.0
        return mark_pressure_centers(ax, lons, lats, vals, extent=extent, **kw)
    except Exception as e:
        logging.warning(f"Pressure-center stamps skipped ({e})")
        return 0


# --- "did the WPC fetch actually put a centre ON this map?" -----------------
#
# Every copy of the WPC stamper queries a 15-degree buffer around the frame and
# then CLAMPS each centre it finds to the frame edge:
#
#     plot_lon = max(xmin, min(lon_sys, xmax))
#
# That is deliberate -- an off-map low still steers your weather, and the edge
# stamp says which way to look. But it means "the fetch drew something" is not
# the same question as "this chart has a centre analysis", and on a state-scale
# frame it is almost never the same answer: WPC nearly always has SOMETHING
# within 15 degrees of a state, so a plain did-it-draw test made the derived
# fallback dead code exactly where it was needed most.
#
# These two let a caller ask the real question. Snapshot before the fetch, then
# count what it added that landed INSIDE the frame rather than pinned to its
# rim.
FRAME_MARGIN_FRAC = 0.02      # inside the frame by this much of the span


def artist_snapshot(ax):
    """Identity of everything on the axes now, so a later call can tell what a
    fetch added. Ids, not the artists themselves -- nothing here should keep a
    figure alive."""
    try:
        return {id(a) for a in list(ax.texts) + list(ax.artists)}
    except Exception:
        return set()


def added_in_frame(ax, before, extent, margin_frac=FRAME_MARGIN_FRAC):
    """How many artists added since `before` sit INSIDE `extent`.

    A centre clamped to the edge lands exactly on xmin/xmax/ymin/ymax, so the
    margin is what separates "on this map" from "pinned to its rim". Handles
    both shapes the WPC stampers emit: a plain Text, and an AnnotationBbox
    (icon + label), whose position is on .xy.
    """
    try:
        mx = (float(extent[1]) - float(extent[0])) * margin_frac
        my = (float(extent[3]) - float(extent[2])) * margin_frac
        n = 0
        for a in list(ax.texts) + list(ax.artists):
            if id(a) in before:
                continue
            pos = None
            for attr in ('get_position', 'xy', 'xybox'):
                try:
                    v = getattr(a, attr)
                    pos = v() if callable(v) else v
                    if pos is not None and len(pos) == 2:
                        break
                except Exception:
                    pos = None
            if pos is None:
                continue
            try:
                x, y = float(pos[0]), float(pos[1])
            except (TypeError, ValueError):
                continue
            if (extent[0] + mx < x < extent[1] - mx
                    and extent[2] + my < y < extent[3] - my):
                n += 1
        return n
    except Exception:
        return 0

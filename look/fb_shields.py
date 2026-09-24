"""Highway route-marker placement, off the real route geometry -- shared by
every FrostByte map that stamps shields.

WHY THIS MODULE EXISTS
Each map used to carry its own hand-typed table of shield anchor points (sat.py
spanned CONUS, every state map had a per-state list). Two problems came with
that: an anchor is only ever as accurate as the eye that typed it, so at sector
zoom the shields visibly floated off their highway; and when a shield collided
with a city name or another shield the placer *nudged it sideways*, pushing it
further into open country.

The fix is that the answer was already on disk. The TIGER primary-roads file the
maps draw carries RTTYP == 'I' with FULLNAME like 'I- 20' (sometimes directional,
'W I- 20'), so the true geometry of every Interstate is right there. Index it
once by route number and a shield can be interpolated ONTO the line the map
actually draws -- and when a spot is blocked the shield slides ALONG ITS OWN
HIGHWAY to the next candidate instead of being nudged off it.

The old tables stay wired in as `fallback_locs`: a bundle whose shapefile is
missing degrades to exactly the behaviour it had before.

    from fb_shields import place_shields
    for kind, label, lon, lat in place_shields(extent, sep, avoid_boxes=boxes,
                                               fallback_locs=INTERSTATE_LOCS):
        ...stamp the fb_signs artwork for `kind` at (lon, lat)...

Two classes are placed: Interstates everywhere, and U.S. routes once the view is
zoomed in far enough to want them (see US_MAX_SPAN). Placement only -- the icon
artwork lives in fb_signs and the number's size stays with the caller, because
the state maps, satellite frames and analysis charts each size their shields
differently.

`draw_road_net` is the other half of that bargain: a marker is only honest if the
road under it is the one being drawn, so the same module that indexes the routes
draws the net. On a zoomed view it draws the per-state TIGER detail where a
state's file is installed and Natural Earth's 10m roads outside it, with the
handover on the state line (see `covered_area`).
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
import os
import re
import sys

import cartopy.io.shapereader as shpreader


def _resource_dir():
    """Directory holding READ-ONLY bundled assets (mirrors sat._resource_dir so a
    frozen build finds the shapefile in _MEIPASS / the exe folder)."""
    if getattr(sys, 'frozen', False):
        return getattr(sys, '_MEIPASS',
                       os.path.dirname(os.path.abspath(sys.executable)))
    return _fb_sources.ROOT


INTERSTATES_SHP = os.path.join(_resource_dir(), 'shapefiles',
                               'tl_2023_us_primaryroads.shp')

# How each route class is spelled in the TIGER file. Leading zeros are stripped
# so 'I- 05' and 'I- 5' index together.
#   interstate  RTTYP 'I', FULLNAME 'I- 20' / 'W I- 20' / 'I- 285'
#   us          RTTYP 'U', FULLNAME 'US Hwy 41' / 'US Hwy 287'
# State routes (RTTYP 'S', 'State Hwy 99' / 'State Rte 401') are deliberately
# NOT here: the record doesn't say WHICH state, so picking the right marker
# means a point-in-polygon lookup and 50 different shield shapes.
ROUTE_KINDS = {
    'interstate': ('I', re.compile(r'\bI-\s*0*(\d{1,3})\b')),
    'us': ('U', re.compile(r'\bUS Hwy\s*0*(\d{1,3})\b')),
}

_ROUTES = {}            # {kind: {'20': [LineString, ...]}}, built on first use

# Per-class marker budget. Interstates get two markers a route because they're
# the skeleton a reader navigates by; US routes get one, and a ceiling on top of
# that, because with the detail net indexed a state box has ~25 of them and the
# reference layer would end up shouting over the weather.
KIND_LIMITS = {
    'interstate': {'max_per_route': 2, 'max_markers': None},
    'us': {'max_per_route': 1, 'max_markers': 16},
}

# --- Per-state detail net ---------------------------------------------------
# tl_2023_us_primaryroads is MTFCC S1100 only -- TIGER's road DESIGN class,
# limited-access or divided. That is not a ranking of routes: US 41 is in it,
# but only the freeway-grade pieces (Chicago, south Florida, seven miles near
# Valdosta), because through most of Georgia it runs as a surface arterial and
# lives in S1200. So the national file alone can't mark the old US routes that
# the Interstates were built alongside.
#
# The per-state PRISECROADS files carry both classes. Dropping any
# tl_<fips>_prisecroads.shp into shapefiles/ opts that state in: on a view tight
# enough to want the detail, its secondary net becomes drawable AND indexable,
# and because the markers come off the same geometry the map draws, a shield
# still lands exactly on its line. Nothing to configure -- discovery is by
# filename, and the bbox comes free out of the .shp header.
DETAIL_MAX_SPAN = 10.0  # same gate as the US tier: state box / sub-sector

_STATE_FILES = None     # [(path, (x0, y0, x1, y1)), ...]
_DETAIL = {}            # path -> {'geoms': {...}, 'routes': {kind: {...}}}


def _state_files():
    """Per-state PRISECROADS shapefiles present, with their bounds.

    The bbox is read straight out of the .shp header (bytes 36-68 are xmin,
    ymin, xmax, ymax as little-endian doubles), so working out which states a
    view touches costs no geometry parsing at all."""
    global _STATE_FILES
    if _STATE_FILES is not None:
        return _STATE_FILES
    import glob
    import struct
    out = []
    for path in sorted(glob.glob(os.path.join(os.path.dirname(INTERSTATES_SHP),
                                              'tl_*_prisecroads.shp'))):
        try:
            with open(path, 'rb') as fh:
                fh.seek(36)
                x0, y0, x1, y1 = struct.unpack('<4d', fh.read(32))
            out.append((path, (x0, y0, x1, y1)))
        except Exception as e:                                 # noqa: BLE001
            logging.warning(f"Skipping unreadable roads file {path} ({e})")
    _STATE_FILES = out
    return out


def _detail(path):
    """Load one state's detail file once: the S1200 secondary geometry (with
    bounds, for cheap view filtering) and a route index built from that same
    secondary tier. S1100 is deliberately NOT re-indexed here -- the national
    file already has it, and indexing it twice would double-count a route's
    visible length when the two are merged."""
    if path in _DETAIL:
        return _DETAIL[path]
    kept = _detail_disk(path)
    if kept is not None:
        _DETAIL[path] = kept
        return kept
    geoms, idx = [], {k: {} for k in ROUTE_KINDS}
    try:
        for rec in shpreader.Reader(path).records():
            g = rec.geometry
            if g is None:
                continue
            secondary = rec.attributes.get('MTFCC') == 'S1200'
            rttyp = rec.attributes.get('RTTYP')
            # DRAW the US routes only. The secondary tier also carries every
            # state route and named local arterial ('Peachtree St'); drawing all
            # of it buries a weather map in city streets, and makes the border
            # with a state that has no detail file read as a data error rather
            # than a change of scale. US routes alone come out about as dense as
            # the Natural Earth net that fills in around them.
            #
            # Only the S1200 half of a US route is here; its freeway-grade
            # stretches are S1100 and come out of the national file instead
            # (see draw_road_net), so neither tier is drawn twice.
            if secondary and rttyp == 'U':
                geoms.append((g, g.bounds))
            name = rec.attributes.get('FULLNAME') or ''
            for kind, (want, pat) in ROUTE_KINDS.items():
                if rttyp != want or not secondary:
                    continue
                m = pat.search(name)
                if m:
                    idx[kind].setdefault(m.group(1), []).append(g)
    except Exception as e:                                     # noqa: BLE001
        logging.warning(f"Detail road file unusable ({path}: {e})")
        geoms, idx = [], {k: {} for k in ROUTE_KINDS}
        _DETAIL[path] = {'geoms': geoms, 'routes': idx}
        return _DETAIL[path]
    _DETAIL[path] = {'geoms': geoms, 'routes': idx}
    _detail_disk(path, _DETAIL[path])
    return _DETAIL[path]


# What _detail keeps of a state file, kept on disk too: reading every record
# of the TIGER file to pick out its US routes was ~1 s for the seven states
# under one NEXRAD window, paid again by every lane that draws roads, where
# the pickle loads in ~20 ms (2026-09-24). Keyed on the file's size and
# mtime; bump the epoch when _detail changes what it keeps. The folder is
# the app's own cache, written only by this function.
_DETAIL_EPOCH = 1


def _detail_disk(path, value=None):
    """The kept form of `path` from disk (value None), or `value` written
    there. None on any miss or failure -- the caller parses the file."""
    import pickle
    try:
        import fb_paths
        st = os.stat(path)
        d = os.path.join(fb_paths.CACHE_DIR, "roads_detail")
        name = (f"{os.path.splitext(os.path.basename(path))[0]}"
                f"-{st.st_size}-{st.st_mtime_ns}-e{_DETAIL_EPOCH}.pkl")
        slot = os.path.join(d, name)
        if value is None:
            with open(slot, 'rb') as fh:
                got = pickle.load(fh)
            return got if isinstance(got, dict) and 'geoms' in got else None
        os.makedirs(d, exist_ok=True)
        tmp = f"{slot}.{os.getpid()}.tmp"
        with open(tmp, 'wb') as fh:
            pickle.dump(value, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, slot)
    except Exception:                                          # noqa: BLE001
        return None
    return None


# FIPS -> state name, for turning an installed tl_<fips>_prisecroads.shp into
# the polygon it covers. Only the states anyone has installed get looked up.
_FIPS_NAME = {
    '01': 'Alabama', '02': 'Alaska', '04': 'Arizona', '05': 'Arkansas',
    '06': 'California', '08': 'Colorado', '09': 'Connecticut', '10': 'Delaware',
    '11': 'District of Columbia', '12': 'Florida', '13': 'Georgia',
    '15': 'Hawaii', '16': 'Idaho', '17': 'Illinois', '18': 'Indiana',
    '19': 'Iowa', '20': 'Kansas', '21': 'Kentucky', '22': 'Louisiana',
    '23': 'Maine', '24': 'Maryland', '25': 'Massachusetts', '26': 'Michigan',
    '27': 'Minnesota', '28': 'Mississippi', '29': 'Missouri', '30': 'Montana',
    '31': 'Nebraska', '32': 'Nevada', '33': 'New Hampshire', '34': 'New Jersey',
    '35': 'New Mexico', '36': 'New York', '37': 'North Carolina',
    '38': 'North Dakota', '39': 'Ohio', '40': 'Oklahoma', '41': 'Oregon',
    '42': 'Pennsylvania', '44': 'Rhode Island', '45': 'South Carolina',
    '46': 'South Dakota', '47': 'Tennessee', '48': 'Texas', '49': 'Utah',
    '50': 'Vermont', '51': 'Virginia', '53': 'Washington',
    '54': 'West Virginia', '55': 'Wisconsin', '56': 'Wyoming',
}

_COVERED = {}           # frozenset(fips) -> prepared union polygon


def covered_area(paths):
    """Prepared union of the states whose detail files are installed.

    The point of it: where a state has a file the map draws TIGER, and where it
    doesn't the map keeps drawing Natural Earth. Testing against the state
    POLYGON (not the file's bounding box, which overlaps its neighbours) puts
    that handover on the state line, where a change of source reads as a change
    of scale instead of a hole in the data. None if the states layer is
    unavailable -- callers then just skip the Natural Earth fill."""
    import re as _re
    fips = frozenset(m.group(1) for m in
                     (_re.search(r'tl_\d{4}_(\d{2})_prisecroads', p) for p in paths)
                     if m)
    if not fips:
        return None
    if fips in _COVERED:
        return _COVERED[fips]
    want = {_FIPS_NAME.get(f) for f in fips} - {None}
    poly = None
    try:
        from shapely.ops import unary_union
        from shapely.prepared import prep
        shp = shpreader.natural_earth(resolution='10m', category='cultural',
                                      name='admin_1_states_provinces_lakes')
        geoms = [r.geometry for r in shpreader.Reader(shp).records()
                 if r.attributes.get('name') in want and r.geometry is not None]
        if geoms:
            poly = prep(unary_union(geoms))
    except Exception as e:                                     # noqa: BLE001
        logging.warning(f"State coverage polygons unavailable ({e}); "
                        "Natural Earth roads will be skipped where TIGER draws.")
    _COVERED[fips] = poly
    return poly


def detail_sources(extent, max_span=DETAIL_MAX_SPAN):
    """State detail files worth loading for `extent` -- none once the view is
    wider than `max_span`, where the extra net is clutter and cost, not detail."""
    lon_min, lon_max, lat_min, lat_max = extent
    if (lon_max - lon_min) > max_span:
        return []
    return [p for p, b in _state_files()
            if not (b[2] < lon_min or b[0] > lon_max
                    or b[3] < lat_min or b[1] > lat_max)]


def detail_road_geoms(extent, max_span=DETAIL_MAX_SPAN):
    """Secondary-road geometry covering `extent`, view-filtered. Empty when the
    view is too wide or no state file covers it."""
    lon_min, lon_max, lat_min, lat_max = extent
    pad = 0.25
    out = []
    for path in detail_sources(extent, max_span):
        out.extend(g for g, b in _detail(path)['geoms']
                   if not (b[2] < lon_min - pad or b[0] > lon_max + pad
                           or b[3] < lat_min - pad or b[1] > lat_max + pad))
    return out


def _line_parts(geom):
    """Flatten a shapely result to its LineString pieces (a clip can return a
    LineString, a MultiLineString, or a GeometryCollection with stray points)."""
    if geom is None or geom.is_empty:
        return []
    gt = geom.geom_type
    if gt == 'LineString':
        return [geom]
    if gt in ('MultiLineString', 'GeometryCollection'):
        out = []
        for g in geom.geoms:
            out.extend(_line_parts(g))
        return out
    return []


def routes(kind='interstate', extent=None):
    """Route number -> the TIGER lines that ARE that route, for one class. Built
    once per class and cached for the process; {} on any failure, which sends
    callers to their legacy table.

    Pass `extent` on a zoomed view and any per-state detail file covering it is
    merged in, so a route that runs as a surface arterial (most old US routes)
    is marked over its whole length instead of just its freeway-grade pieces."""
    if kind not in _ROUTES:
        rttyp, pat = ROUTE_KINDS[kind]
        found = {}
        try:
            for rec in shpreader.Reader(INTERSTATES_SHP).records():
                if rec.attributes.get('RTTYP') != rttyp or rec.geometry is None:
                    continue
                m = pat.search(rec.attributes.get('FULLNAME') or '')
                if m:
                    found.setdefault(m.group(1), []).append(rec.geometry)
        except Exception as e:                                 # noqa: BLE001
            logging.warning(f"{kind} route index unavailable ({e}); shields "
                            "fall back to the legacy anchor table.")
            found = {}
        _ROUTES[kind] = found
    base = _ROUTES[kind]
    extra = [_detail(p)['routes'].get(kind, {})
             for p in (detail_sources(extent) if extent else [])]
    if not any(extra):
        return base
    merged = {num: list(lines) for num, lines in base.items()}
    for d in extra:
        for num, lines in d.items():
            merged.setdefault(num, []).extend(lines)
    return merged


def interstate_routes():
    """Back-compat alias for the Interstate index."""
    return routes('interstate')


def shield_tracks(extent, max_per_route=2, aux_max_span=15.0, kind='interstate'):
    """Per-route shield candidates, in placement priority order.

    Returns [(route_label, [(lon, lat), ...]), ...] where the coordinate list
    walks ALONG the route -- middle of the visible run first, then thirds, then
    the outer fifths -- so a blocked shield slides down its own highway. An
    empty list means there is no index and the caller should use its table.

    `aux_max_span` gates 3-digit auxiliaries (beltways, spurs, connectors) to
    views at least that tight in longitude: on a national map they pile up in
    the cities and crowd out the trunks, on a state map they're the point."""
    idx = routes(kind, extent=extent)
    if not idx:
        return []
    from shapely.geometry import box as _box
    from shapely.ops import linemerge
    lon_min, lon_max, lat_min, lat_max = extent
    view = _box(lon_min, lat_min, lon_max, lat_max)
    span = lon_max - lon_min
    allow_aux = span <= aux_max_span
    ranked = []
    for num, lines in idx.items():
        if len(num) > 2 and not allow_aux:
            continue
        parts = []
        for g in lines:
            if g.intersects(view):
                parts.extend(_line_parts(g.intersection(view)))
        if not parts:
            continue
        runs = _line_parts(linemerge(parts)) if len(parts) > 1 else parts
        runs.sort(key=lambda ln: ln.length, reverse=True)
        visible = sum(ln.length for ln in runs)
        # Pick the runs this route gets a shield on. TIGER carries a divided
        # highway as TWO lines (one per carriageway), so the two longest runs of
        # a route are usually the same stretch of road twice -- requiring
        # daylight between their midpoints is what stops both shields landing on
        # the same spot and one of them being dropped as a collision.
        picks, mids = [], []
        for ln in runs:
            if len(picks) >= max_per_route:
                break
            if ln.length < span * 0.04:      # a stub clipping the view corner
                continue
            mid = ln.interpolate(0.5, normalized=True)
            if any(mid.distance(m) < span * 0.20 for m in mids):
                continue
            picks.append(ln)
            mids.append(mid)
        if not picks:
            continue
        if len(picks) == 1 and picks[0].length > span * 0.5:
            # One long unbroken run across the view: space two shields along it
            # instead of settling for a single mid-route marker.
            anchors = [(picks[0], (0.28, 0.18, 0.38, 0.10)),
                       (picks[0], (0.72, 0.82, 0.62, 0.90))]
        else:
            anchors = [(ln, (0.5, 0.35, 0.65, 0.2, 0.8, 0.12, 0.88))
                       for ln in picks]
        for ln, fracs in anchors:
            ranked.append((visible, num,
                           [tuple(ln.interpolate(f, normalized=True).coords[0])
                            for f in fracs]))
    # Trunks first, then by how much of the route is actually on screen, so the
    # highways that define the view claim their slot before a corner-clipper.
    ranked.sort(key=lambda t: (len(t[1]) > 2, -t[0]))
    return [(num, spots) for (_v, num, spots) in ranked]


_NE_ROADS = None


def _ne_roads():
    """(geometry, bounds, type) for Natural Earth's 10m major/secondary roads,
    read ONCE. The state maps used to re-read the whole global file per figure;
    an animation pays that per frame."""
    global _NE_ROADS
    if _NE_ROADS is not None:
        return _NE_ROADS
    out = []
    try:
        shp = shpreader.natural_earth(resolution='10m', category='cultural',
                                      name='roads')
        for rec in shpreader.Reader(shp).records():
            t = rec.attributes.get('type')
            if t in ('Major Highway', 'Secondary Highway') and rec.geometry:
                out.append((rec.geometry, rec.geometry.bounds, t))
    except Exception as e:                                     # noqa: BLE001
        logging.warning(f"Natural Earth road net unavailable ({e})")
    _NE_ROADS = out
    return out


def draw_road_net(ax, extent, major_color, secondary_color, zorder=3.0,
                  major_lw=1.5, secondary_lw=1.0, alpha=1.0, clip_patch=None,
                  max_span=DETAIL_MAX_SPAN,
                  casing_color='white', casing_extra=1.4):
    """Draw the highway reference net for a zoomed US view, TIGER first.

    The state maps used to draw Natural Earth's 10m roads while the shields were
    placed on TIGER geometry -- two different sources, so a marker could sit
    beside its own line. This draws the SAME geometry the placer indexes: the
    per-state primary+secondary file where one covers the view, Natural Earth
    only as the fallback for a state whose file isn't installed.

    Each tier is drawn as a two-pass line: a wider `casing_color` stroke first,
    then the colour itself on top, so the net reads as an outlined road rather
    than a bare stroke. The state maps run a dark-red major tier over hillshaded
    terrain, county lines and radar fill, where an un-cased line muddies into
    the background -- the white casing is what separates it. Pass
    casing_color=None for the old bare-line look.

    Returns the artists added, already clipped if `clip_patch` was given."""
    import cartopy.crs as ccrs
    lon_min, lon_max, lat_min, lat_max = extent
    added = []

    def _add(geoms, color, lw):
        if not geoms:
            return
        # Casing goes on FIRST and slightly under: same geometry, wider stroke.
        # Sub-zorder rather than relying on insertion order, so a caller that
        # draws the tiers out of order still gets the colour on top.
        if casing_color:
            c = ax.add_geometries(geoms, ccrs.PlateCarree(), facecolor='none',
                                  edgecolor=casing_color, linewidth=lw + casing_extra,
                                  zorder=zorder - 0.01, alpha=alpha)
            if clip_patch is not None:
                c.set_clip_path(clip_patch)
            added.append(c)
        p = ax.add_geometries(geoms, ccrs.PlateCarree(), facecolor='none',
                              edgecolor=color, linewidth=lw, zorder=zorder,
                              alpha=alpha)
        if clip_patch is not None:
            p.set_clip_path(clip_patch)
        added.append(p)

    sources = detail_sources(extent, max_span)
    covered = covered_area(sources) if sources else None
    major, minor = [], []

    if sources:
        pad = 0.25
        for path in sources:
            minor.extend(g for g, b in _detail(path)['geoms']
                         if not (b[2] < lon_min - pad or b[0] > lon_max + pad
                                 or b[3] < lat_min - pad or b[1] > lat_max + pad))

    # --- Natural Earth 10m roads: the whole view when no state file applies,
    #     otherwise only OUTSIDE the states TIGER is covering, so a view that
    #     spills into a neighbouring state doesn't go blank there.
    for g, b, t in _ne_roads():
        if not (b[0] <= lon_max and b[2] >= lon_min
                and b[1] <= lat_max and b[3] >= lat_min):
            continue
        if covered is not None and covered.intersects(g.representative_point()):
            continue                    # TIGER is drawing this stretch already
        (major if t == 'Major Highway' else minor).append(g)

    def _in_view(num_lines):
        return [g for g in num_lines
                if not (g.bounds[2] < lon_min or g.bounds[0] > lon_max
                        or g.bounds[3] < lat_min or g.bounds[1] > lat_max)]

    if sources:
        # The primary tier for a detail view comes from the national file the
        # whole suite already draws -- one source of truth for the Interstates.
        for num_lines in routes('interstate').values():
            major.extend(_in_view(num_lines))

    # The national file's US routes, on any view tight enough that the placer
    # will be marking them. It carries the freeway-grade half of a route and the
    # per-state detail carries the surface half, because a US route changes
    # design class along its length -- US 41 is a surface arterial through most
    # of Georgia and freeway-grade near Valdosta. Drawing only the detail tier
    # leaves those stretches as gaps in a road that still gets a shield; and
    # where a view spills into a state with no detail file (a Pennsylvania map
    # reaching into Maryland) the route vanishes entirely from under its own
    # marker, which is the exact case a reference layer exists to prevent. The
    # index the placer reads is national, so the net it's checked against has to
    # be too.
    if (lon_max - lon_min) <= US_MAX_SPAN:
        for num_lines in routes('us').values():
            minor.extend(_in_view(num_lines))

    # Two batched calls, not one per record: projecting thousands of segments
    # one artist at a time is what dominates the render.
    _add(minor, secondary_color, secondary_lw)
    _add(major, major_color, major_lw)
    return added


def legacy_tracks(locs, extent, nudges, per_side_median=False,
                  split_lon=-100.0, split_lat=40.0):
    """Waypoint-table fallback in the same (label, spots) shape: the table's own
    anchors, with the old off-road nudge ring as their alternate spots. Table
    order is priority order, and suffixed keys ('75N', '85SC') that only exist
    to de-dupe per-state anchors draw as their digits.

    `per_side_median` is the national-table rule sat.py used: mark each route at
    most TWICE, following the Interstate numbering convention -- EVEN routes run
    E-W so they get one shield each side of `split_lon`, ODD routes run N-S so
    they get one each side of `split_lat` -- picking the anchor nearest that
    side's median so it lands on a representative stretch, not the route's tip.
    A per-state table is small and hand-curated, so it leaves this off and every
    anchor in view is a candidate."""
    lon_min, lon_max, lat_min, lat_max = extent

    def _median_pick(side_pts, k):
        vals = sorted(p[k] for p in side_pts)
        med = vals[len(vals) // 2]
        return min(side_pts, key=lambda p: abs(p[k] - med))

    tracks = []
    for route_key, coords_list in locs.items():
        label = ''.join(filter(str.isdigit, route_key))
        if not label:
            continue
        pts = [(lon, lat) for (lon, lat) in coords_list
               if lon_min <= lon <= lon_max and lat_min <= lat <= lat_max]
        if per_side_median and pts:
            if int(label) % 2 == 0:         # E-W -> split on longitude
                sides = ([p for p in pts if p[0] < split_lon],
                         [p for p in pts if p[0] >= split_lon])
                pts = [_median_pick(s, 0) for s in sides if s]
            else:                           # N-S -> split on latitude
                sides = ([p for p in pts if p[1] < split_lat],
                         [p for p in pts if p[1] >= split_lat])
                pts = [_median_pick(s, 1) for s in sides if s]
        for (lon, lat) in pts:
            tracks.append((label, [(lon + dx, lat + dy) for (dx, dy) in nudges]))
    return tracks


def default_nudges(sep):
    """The historical off-road nudge ring, sized to a map's shield spacing. Only
    the legacy path uses it -- geometry-placed shields slide along their route."""
    return [(0, 0), (sep * .7, 0), (-sep * .7, 0), (0, sep * .7), (0, -sep * .7),
            (sep * .6, sep * .6), (-sep * .6, sep * .6),
            (sep * .6, -sep * .6), (-sep * .6, -sep * .6),
            (sep * 1.5, 0), (-sep * 1.5, 0), (0, sep * 1.5), (0, -sep * 1.5)]


# The U.S.-route tier is a ZOOM-GATED addition, not a second permanent layer.
# Ungated it doubles the marker count on a national chart and the reference net
# starts competing with the weather for attention, which is the opposite of what
# a reference layer is for. 10 deg of longitude is about a state box or an SPC
# sub-sector -- the zoom where "which highway is that" is a question worth
# answering. Interstates are always placed FIRST, so a US marker only ever takes
# space the Interstate net didn't want.
#
# It was 8, which is a Georgia or an Alabama but NOT a Florida (8.4), a
# Tennessee (9.55) or a North Carolina (9.6) -- those three states' own maps
# fell the wrong side of their own gate and got neither the US net nor its
# markers, purely for being wide. 10 covers a state box whatever its shape, and
# costs about 3000 extra line segments and a tenth of a second, the same as the
# states that already qualified. It stays well under a regional view like
# se_conus (21.5 deg), where the US tier really would be noise.
US_MAX_SPAN = 10.0


def place_shields(extent, sep, avoid_boxes=None, fallback_locs=None,
                  max_per_route=2, aux_max_span=15.0, nudges=None,
                  fallback_per_side_median=False, edge_pad=None,
                  kinds=('interstate', 'us'), us_max_span=US_MAX_SPAN):
    """Collision-resolved marker positions for `extent`, as
    [(kind, label, lon, lat), ...] -- `kind` tells the caller which shield
    artwork to stamp ('interstate' -> FHWA M1-1, 'us' -> M1-4).

    `sep`          minimum shield-to-shield spacing in degrees (callers derive it
                   from their own drawn icon size). PlateCarree keeps
                   1 deg lon == 1 deg lat on-screen, so a plain radius is isotropic.
    `avoid_boxes`  (cx, cy, half_w, half_h) rectangles in degrees a shield must
                   not land inside -- the maps pass their city name boxes.
    `fallback_locs` the caller's legacy INTERSTATE_LOCS, used only if the route
                   index can't be built (Interstates only -- the tables never
                   had US routes in them).
    `kinds`        route classes to place, in priority order.
    `us_max_span`  widest view (degrees of longitude) that still gets US routes.

    `edge_pad`     keep-out margin at the frame in degrees (default ~half a
                   shield), so an icon centred on a route that only clips the
                   corner of the view doesn't hang off the edge of the map.

    Placement is greedy in priority order and every class shares one collision
    set; a route whose whole visible run is crowded is dropped rather than
    shoved somewhere it doesn't belong."""
    lon_min, lon_max, lat_min, lat_max = extent
    avoid_boxes = avoid_boxes or []
    pad = 0.45 * sep if edge_pad is None else edge_pad
    lon_min, lon_max = lon_min + pad, lon_max - pad
    lat_min, lat_max = lat_min + pad, lat_max - pad
    placed = []

    def _clear(lo, la):
        return all((lo - px) ** 2 + (la - py) ** 2 >= sep * sep
                   for px, py in placed)

    def _off_labels(lo, la):
        return all(abs(lo - cx) >= hw or abs(la - cy) >= hh
                   for (cx, cy, hw, hh) in avoid_boxes)

    out = []
    for kind in kinds:
        if kind == 'us' and (extent[1] - extent[0]) > us_max_span:
            continue
        lim = KIND_LIMITS.get(kind, {})
        tracks = shield_tracks(extent, aux_max_span=aux_max_span, kind=kind,
                               max_per_route=lim.get('max_per_route',
                                                     max_per_route))
        budget = lim.get('max_markers')
        if not tracks and kind == 'interstate' and fallback_locs:
            tracks = legacy_tracks(fallback_locs, extent,
                                   nudges or default_nudges(sep),
                                   per_side_median=fallback_per_side_median)
        for label, spots in tracks:
            spot = next((s for s in spots
                         if lon_min <= s[0] <= lon_max
                         and lat_min <= s[1] <= lat_max
                         and _clear(*s) and _off_labels(*s)), None)
            if spot is None:
                continue
            placed.append(spot)
            out.append((kind, label, spot[0], spot[1]))
            if budget is not None:
                budget -= 1
                if budget <= 0:
                    break
    return out

"""fb_airmass.py — the Bergeron air-mass label, read off the two fields a
thickness chart already carries, and the MODIFICATION a trajectory reveals.

WHAT THIS IS. The classical classification every forecaster is taught at
Keesler: a thermal letter for the source region's temperature (A arctic,
P polar, T tropical, E equatorial) and a lower-case prefix for its moisture
(m maritime, c continental). This module classifies a grid, segments it into
the contiguous air masses on it, and says which of those are MODIFYING --
which is the thing a forecaster says out loud: cP becoming mP over the Lakes.

THE TWO AXES ARE NOT EQUALLY WELL MEASURED HERE, and it matters which is which.

  THERMAL is a measurement. The 1000-500 hPa thickness IS the layer-mean
  temperature of the whole lower atmosphere (fb_boxfcst.K_PER_DAM: 0.493 K per
  dam), so reading A/P/T off thickness is not a proxy for anything -- it is the
  quantity, in the units the chart is already contoured in. The class edges
  below are deliberately the chart's OWN bold lines (528 / 540 / 570), so a
  reader can see the line and the label agree instead of taking the label on
  faith.

  MOISTURE IS NOT A LOCAL QUANTITY AT ALL, and two wrong answers had to be
  tried before that landed. m/c says where the air mass FORMED -- over ocean
  or over continent -- and no field measured at a point can answer a question
  about somewhere else.

    * PWAT cannot: saturation vapour pressure runs away with temperature, so
      cold air holds little water however long it sat on an ocean.
      Thresholding absolute moisture re-derives the thermal axis and calls it
      the moisture axis.
    * Relative humidity cannot either, which is less obvious and was the first
      implementation. RH asks "is this air moist for its own temperature",
      which is a real question but a different one. On a live chart it put mP
      over the Dakotas and cT over the Gulf of Mexico -- both geographically
      impossible, and both the same category error (Evan, 2026-09-18).

  What CAN answer it is a trajectory. ``maritime_from_history`` takes the
  fraction of a long back-trajectory the air spent over water, which is the
  prefix's definition rather than a proxy for it, and
  ``fb_boxfcst.advance(along=<land/sea mask>)`` computes exactly that. The
  cost is honest and stated: it needs a multi-day look-back, well past the 12
  hours that module's box counts are verified over. It is acceptable here
  because the question is the coarse binary "ocean or continent", where a few
  hundred kilometres of path error rarely changes the answer.

  THE k/w SUFFIX, by contrast, IS local and is measured as such -- the air
  mass against the ground beneath it, in potential temperature. See
  ``stability_suffix``. It is also the mechanism behind modification: cP
  becomes mP by crossing water as cPk, heated and moistened from below.

WHAT THE THRESHOLDS CANNOT DO, said plainly. A fixed thickness edge is
season- and latitude-blind: 546 dam is a tropical air mass over Alaska in
January and a polar one over Florida in July. The classical scheme has the
same problem and forecasters carry the correction in their heads. Nothing here
pretends otherwise -- the numbers are stated on the chart so the reader can
apply their own judgement, and ``anomaly_edges`` exists for a caller that
would rather classify against a zonal mean than against a constant.

ONE LABEL PER AIR MASS, AND MODIFICATION IS ABOUT THE SURFACE UNDERNEATH.
Two corrections from Evan, 2026-09-18, and both changed the design.

  A code goes in the MIDDLE OF ITS AIR MASS, once, the way a surface analysis
  writes it -- not once per trajectory. ``regions()`` segments the classified
  field into contiguous bodies of air and hands back one interior point each.
  Labelling every trajectory scattered a dozen copies of the same fact across
  one airstream and said nothing about its extent.

  And an air mass MODIFIES when it moves off the surface that made it onto a
  different one -- cP crossing the Lakes or the Gulf Stream, heated and
  moistened from below. One sitting wholly over land, or wholly over water, is
  not modifying whatever its trajectories are doing; it is being itself. So
  the test in ``modification()`` is geometric: a region lying ACROSS the coast,
  with a real fraction of its area on each side. The trajectories only say
  which WAY it is going, which is what orients the arrow.

WHAT A TRAJECTORY'S TWO ENDS SAY INSTEAD, and it is a different fact.
``transition()`` compares the class at a trajectory's departure and arrival
points, and a difference there is ADVECTIVE SUBSTITUTION -- one air mass
replacing another over a fixed point, which is what a frontal passage is. It
is not modification, and the function says "replacing" rather than "becoming"
so the two cannot be read as the same thing. True diabatic modification is in
the residual advection cannot explain; boxology_verify measures how large that
residual is (about two thirds of any advective signal).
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

# Thermal class edges in 1000-500 hPa thickness, dam. These ARE the chart's
# own accented contours -- fb_meso_global draws 528 purple, 540 blue, 570
# orange -- chosen so the label can be checked against a line the reader can
# already see. 540 is not a class edge but the rain/snow line inside P, kept
# here because a P air mass either side of it behaves very differently.
THERMAL_EDGES = (528.0, 570.0)
THERMAL_CODES = ('A', 'P', 'T')
THERMAL_NAMES = {'A': 'Arctic', 'P': 'Polar', 'T': 'Tropical',
                 'E': 'Equatorial'}

# Equatorial, for completeness: above this thickness the air is not simply
# "very tropical", it is the deep tropics, where fb_boxology has already
# stopped speaking (its geostrophic premise fades out below 20 degrees).
EQUATORIAL_EDGE = 588.0

# Moisture edge in mean relative humidity through the lower layer, percent.
# 50% is the conventional dividing line between a moist and a dry air mass and
# it is a CONVENTION, not a measurement -- the honest thing a threshold can be.
MOIST_EDGE = 50.0
# Fraction of a long back-trajectory spent over water to earn the maritime
# prefix. THIS is what m/c is judged on -- see maritime_from_history.
MARITIME_FRAC = 0.5
MOISTURE_CODES = ('c', 'm')
MOISTURE_NAMES = {'c': 'continental (dry)', 'm': 'maritime (moist)'}

# Below this the label is withheld entirely. A classification is a statement
# about an air mass, and the deep tropics have no air-mass boundaries to speak
# of in these terms -- the same latitude belt fb_boxology masks.
LAT_FLOOR = 12.0


def thermal_class(thk_dam, edges=THERMAL_EDGES):
    """A / P / T (/ E) from 1000-500 hPa thickness, as an array of codes.

    Thickness is the layer-mean temperature, so this is the classification's
    own quantity rather than a stand-in for it.
    """
    t = np.asarray(thk_dam, dtype='float64')
    out = np.full(t.shape, '', dtype='<U1')
    lo, hi = float(edges[0]), float(edges[1])
    out[t < lo] = 'A'
    out[(t >= lo) & (t < hi)] = 'P'
    out[t >= hi] = 'T'
    out[t >= EQUATORIAL_EDGE] = 'E'
    out[~np.isfinite(t)] = ''
    return out


def moisture_class(rh_pct, edge=MOIST_EDGE):
    """m / c from RELATIVE humidity, never from absolute moisture.

    See the module docstring: a PWAT threshold re-derives the thermal axis and
    calls it moisture, because cold air cannot hold water however maritime its
    history. RH asks the question the prefix actually means.
    """
    r = np.asarray(rh_pct, dtype='float64')
    out = np.full(r.shape, '', dtype='<U1')
    out[r >= float(edge)] = 'm'
    out[r < float(edge)] = 'c'
    out[~np.isfinite(r)] = ''
    return out


# The k/w suffix's neutral band, in kelvin of potential temperature. Inside it
# the low levels are neither being heated nor stabilized enough to say, and the
# suffix is simply left off -- the same refusal-to-guess the rest of this suite
# keeps.
# ASYMMETRIC ON PURPOSE, and the asymmetry is physics rather than taste. The
# free atmosphere is statically stable almost everywhere -- potential
# temperature increases with height by definition outside a mixed layer -- so
# measured over a real CONUS analysis the median of this difference is about
# -4.6 K and a symmetric +/-1 K band calls three quarters of the map 'w'. A
# suffix that is on every label is not a suffix.
#
# k at +1 K is the loaded one and stays tight: theta(surface) exceeding
# theta(850) is ALGEBRAICALLY the ~13 K surface-minus-850 rule every
# lake-effect forecaster already uses, and it covers about 7% of a chart --
# exactly the destabilizing ground worth flagging.
#
# w only past -10 K, where the stability is not merely the atmosphere's
# default but a real warm-over-cold inversion: the marine-stratus and
# advection-fog case, about 5% of a chart, and it is where the cold-water
# columns sit (their 5th percentile measured -12 K). Between the two the
# suffix is left OFF, which is the honest reading of an ordinary profile.
KW_MARGIN_K = 1.0
KW_MARGIN_W = 10.0
KW_MARGIN = KW_MARGIN_K          # back-compatible alias
KAPPA = 0.2857          # R_d / c_p, for the potential-temperature reduction
KW_NAMES = {'k': 'colder than the surface (heated from below, destabilizing)',
            'w': 'warmer than the surface (stable, fog / stratus)'}


def theta(t_k, p_hpa):
    """Potential temperature, K. Removes the height difference so a surface
    value and an 850 value can be compared at all."""
    return (np.asarray(t_k, dtype='float64')
            * (1000.0 / np.asarray(p_hpa, dtype='float64')) ** KAPPA)


def stability_suffix(theta_sfc, theta_air, margin_k=KW_MARGIN_K,
                     margin_w=KW_MARGIN_W):
    """k / w / '' -- is the air mass colder or warmer than the surface it is on?

    THE CLASSICAL SUFFIX, and unlike the m/c prefix it IS a local measurement:
    it asks about the air and the ground beneath it right here, not about where
    the air came from. Compared in POTENTIAL temperature, or the 1.5 km of
    height between the two levels would swamp the signal and call every air
    mass on Earth 'w'.

    k (air colder than the surface) is the operationally loaded one: the air is
    being heated from below, so the layer destabilizes -- lake-effect snow,
    open-water convection, a gusty well-mixed boundary layer. w is the
    opposite: stable, and the fog and stratus case.

    THE TWO BANDS ARE NOT THE SAME WIDTH; see KW_MARGIN_K / KW_MARGIN_W for
    why. An ordinary stable profile earns no suffix at all, because it is what
    the atmosphere does by default and says nothing about the air mass.

    This is also the MECHANISM behind modification. A cP air mass becomes mP
    because it crosses water as cPk, heated and moistened from below; the
    suffix is what says that is happening, while modification() says where the
    geometry allows it.
    """
    d = np.asarray(theta_sfc, dtype='float64') - np.asarray(theta_air,
                                                            dtype='float64')
    out = np.full(d.shape, '', dtype='<U1')
    out[d > float(margin_k)] = 'k'
    out[d < -float(margin_w)] = 'w'
    out[~np.isfinite(d)] = ''
    return out


def maritime_from_history(water_frac, maritime_frac=MARITIME_FRAC):
    """m / c from the fraction of the air's recent life spent over WATER.

    THIS IS THE PREFIX'S ACTUAL DEFINITION, and the reason ``moisture_class``
    below is not used for it any more. m/c says where an air mass FORMED.
    Relative humidity says what the air is like now, and reading the prefix off
    humidity produced "mP" over the Dakotas and "cT" over the Gulf of Mexico --
    both geographically impossible, and both the same category error: a local
    instantaneous property standing in for a source-region one (Evan,
    2026-09-18). No field at a point can answer where air came from. A
    trajectory can.

    Fed by fb_boxfcst.advance(along=<land/sea mask>), whose `along_mean` is
    exactly this fraction. NaN in gives '' out, so a parcel whose trajectory
    could not be traced far enough gets no prefix rather than a guessed one.
    """
    f = np.asarray(water_frac, dtype='float64')
    out = np.full(f.shape, '', dtype='<U1')
    out[f >= float(maritime_frac)] = 'm'
    out[f < float(maritime_frac)] = 'c'
    out[~np.isfinite(f)] = ''
    return out


def classify_history(thk_dam, water_frac, lat=None, edges=THERMAL_EDGES,
                     maritime_frac=MARITIME_FRAC):
    """The Bergeron code with the prefix taken from the air's HISTORY.

    The classification this module is actually for: thermal letter off
    thickness (a measurement), m/c off a long trajectory's residence over
    water (the definition). See maritime_from_history for why the obvious
    alternative is wrong.
    """
    th = thermal_class(thk_dam, edges)
    mo = maritime_from_history(water_frac, maritime_frac)
    out = np.char.add(mo, th)
    out[(th == '') | (mo == '')] = ''
    if lat is not None:
        out[np.abs(np.asarray(lat, dtype='float64')) < LAT_FLOOR] = ''
    return out


def classify(thk_dam, rh_pct, lat=None, edges=THERMAL_EDGES,
             moist_edge=MOIST_EDGE):
    """The Bergeron code with the prefix read off LOCAL humidity.

    SUPERSEDED, and kept only because ``moisture_class`` is a legitimate
    "is this air moist for its temperature" question in its own right. It is
    NOT the m/c prefix: humidity at a point cannot say where an air mass
    formed, and using it here labelled the Dakotas maritime and the Gulf of
    Mexico continental. Use ``classify_history``.

    ``lat`` (optional) withholds the label inside LAT_FLOOR, the belt where
    fb_boxology's own premise has already faded out and where these categories
    stop describing anything.
    """
    th = thermal_class(thk_dam, edges)
    mo = moisture_class(rh_pct, moist_edge)
    out = np.char.add(mo, th)
    out[(th == '') | (mo == '')] = ''
    if lat is not None:
        out[np.abs(np.asarray(lat, dtype='float64')) < LAT_FLOOR] = ''
    return out


def name_for(code):
    """'cP' -> 'continental Polar'. '' -> ''. For a readout or a legend."""
    code = str(code or '')
    if len(code) != 2:
        return ''
    m, t = code[0], code[1]
    if m not in MOISTURE_NAMES or t not in THERMAL_NAMES:
        return ''
    return f"{MOISTURE_NAMES[m].split(' (')[0]} {THERMAL_NAMES[t]}"


def transition(upstream_code, here_code):
    """What a trajectory's two ends say, as a dict per parcel.

    THE ARGUMENTS ARE NAMED BY PLACE, NOT BY TIME, on purpose. A
    back-trajectory hands back a DEPARTURE point and an ARRIVAL point, and
    "from/to" is ambiguous across the two readings: the departure point is
    where the air came from in space, but it is the air that arrives LATER in
    time, while the arrival point holds the air that is here NOW and is about
    to be replaced. Calling them from/to is how a chart ends up labelled
    backwards -- so `upstream_code` is the class at fb_boxfcst's departure
    point and `here_code` is the class at the node.

    THE ARROW READS DOWNSTREAM -- along the flow, the way the jet goes
    (Evan, 2026-09-18) -- so `code` is upstream first: "cP->mT" is cP air
    heading into where mT is standing. The alternative was time order (here,
    then what is coming), and downstream wins for a reason stronger than
    taste: a chart draws this trajectory with an ARROWHEAD at the arrival end,
    so a label running the other way would contradict its own graphic. Text
    and picture have to point the same direction. `text` stays in the active
    voice and is unambiguous either way.

    Returns {'code', 'kind', 'text'} where kind is one of:

        'carried'    same class both ends -- the air mass is being carried
                     past, not changing character
        'thermal'    the thermal letter changed (P -> T): a different air mass
                     is arriving
        'moisture'   the prefix changed (c -> m): ditto, on the other axis
        'both'       both changed

    ONE THING THIS IS NOT, and the reason `kind` is spelled out rather than
    left to the reader: a class change here is ADVECTIVE SUBSTITUTION -- one
    air mass replacing another over a fixed point, which is what a frontal
    passage is. It is NOT diabatic modification, the cP that warms and
    moistens crossing the Lakes. That is the part advection cannot explain,
    and neither can this. 'text' therefore reads "cP replacing mT", never
    "cP becoming mT".
    """
    up, here = str(upstream_code or ''), str(here_code or '')
    if len(up) != 2 or len(here) != 2:
        return {'code': '', 'kind': '', 'text': ''}
    if up == here:
        return {'code': here, 'kind': 'carried',
                'text': f"{here} carried through"}
    kind = ('both' if up[0] != here[0] and up[1] != here[1]
            else 'moisture' if up[0] != here[0] else 'thermal')
    # DOWNSTREAM order, matching the arrowhead the chart draws on this trail.
    return {'code': f"{up}→{here}", 'kind': kind,
            'text': f"{up} replacing {here}"}


# An air-mass REGION has to be big enough to be an air mass. On a 0.25-degree
# grid a genuine one runs many hundreds of kilometres across; a 40-cell speck
# where the RH wobbled over a threshold is a contour artifact, and labelling it
# puts a "cT" on a chart in a place no forecaster would ever write one.
MIN_REGION_CELLS = 600

# MODIFICATION, the way it actually happens: an air mass modifies when it moves
# off the surface that made it onto a different one -- cP crossing the Lakes or
# the Gulf Stream, heated and moistened from below (Evan, 2026-09-18). An air
# mass sitting wholly over land, or wholly over water, is not modifying; it is
# being itself. The signature is therefore a region STRADDLING the coast, and
# these are the fractions that count as straddling rather than as a region
# whose edge merely clips a bay.
STRADDLE_MIN = 0.18


def regions(codes, min_cells=MIN_REGION_CELLS, within=None):
    """Contiguous air masses, one entry each -- not one per grid point.

    ONE LABEL PER AIR MASS is the whole point (Evan, 2026-09-18). An air mass
    is a body of air, so a chart writes its code once, in the middle of it, the
    way a surface analysis does -- not once per trajectory, which scatters a
    dozen copies of the same fact across one airstream and tells the reader
    nothing about its extent.

    Returns a list of dicts, largest first:
        code    str        the Bergeron code
        mask    bool array the region
        cells   int        its size
        lon_i,  lat_i      an INTERIOR point to write the label at

    The label point is the deepest cell of a distance transform, not the
    centroid: an air mass wrapped around a ridge is a crescent, and a
    crescent's centroid is outside it -- which would print "mT" in the middle
    of the cP next door.

    ``within`` (optional bool array) keeps regions whose label point is inside
    the drawn frame; a region labelled out in the fetch margin is a label
    nobody can see attached to ground nobody is looking at.
    """
    from scipy.ndimage import distance_transform_edt, label as _label

    c = np.asarray(codes)
    out = []
    for code in sorted(set(c.ravel().tolist())):
        if not code:
            continue
        lab, n = _label(c == code)
        for k in range(1, n + 1):
            m = lab == k
            cells = int(m.sum())
            if cells < int(min_cells):
                continue
            # The label point is the deepest cell of the region's ALLOWED part,
            # not of the whole region. Taking the deepest cell of the region and
            # then testing it against `within` threw away every air mass that
            # extends past the frame -- and those are the big ones, so a chart
            # whose census said four air masses drew two labels. Size is still
            # the region's real size; only the placement is restricted.
            allowed = m if within is None else (m & np.asarray(within, bool))
            if not allowed.any():
                continue
            d = distance_transform_edt(allowed)
            j, i = np.unravel_index(int(np.argmax(d)), d.shape)
            out.append({'code': str(code), 'mask': m, 'cells': cells,
                        'lat_i': int(j), 'lon_i': int(i)})
    out.sort(key=lambda r: -r['cells'])
    return out


def anticyclone_basins(mslp_hpa, sigma=0.0):
    """Which HIGH each grid point's air belongs to. Returns a label array.

    THE UNIT OF AN AIR MASS IS A CIRCULATION, NOT A THRESHOLD (Evan,
    2026-09-18). Segmenting the classified field by code -- which is what
    ``regions`` does -- splits one body of air at exactly the m/c boundary,
    and that boundary is not a frontier between two air masses: it is where
    the one air mass is MODIFYING. On a live chart it cut the subtropical
    ridge in half and labelled the Texas side cT and the Atlantic side mT as
    though they were strangers, when they are the same air going around the
    same high.

    So the segmentation follows the pressure pattern instead. Every point
    walks uphill to a local maximum of MSLP and is labelled by the maximum it
    reaches, which partitions the map into the highs' domains of influence --
    each one a body of air, with its code free to vary inside it. It also
    squares the earlier rule: a high IS an air mass, which is why lows are the
    thing an air-mass label keeps away from.

    Steepest ascent with pointer jumping rather than a watershed library: it
    is a dozen lines of numpy, needs no dependency the suite does not already
    have, and the definition is legible in the code instead of behind an API.
    """
    from scipy.ndimage import gaussian_filter

    p = np.asarray(mslp_hpa, dtype='float64')
    if sigma:
        p = gaussian_filter(p, sigma=sigma)
    nrow, ncol = p.shape
    idx = np.arange(p.size).reshape(p.shape)
    # Padded with -inf so the frame edge is downhill from everywhere: without
    # it a rolled view wraps east into west, which on a REGIONAL chart joins
    # two unrelated highs across the frame.
    pp = np.pad(p, 1, mode='constant', constant_values=-np.inf)
    ii = np.pad(idx, 1, mode='constant', constant_values=-1)
    best, bestv = idx.copy(), p.copy()
    for dj in (-1, 0, 1):
        for di in (-1, 0, 1):
            if dj == 0 and di == 0:
                continue
            q = pp[1 + dj:1 + dj + nrow, 1 + di:1 + di + ncol]
            qi = ii[1 + dj:1 + dj + nrow, 1 + di:1 + di + ncol]
            # TIE-BROKEN BY INDEX, and it is not a nicety. A strict `>` leaves
            # every cell of a flat plateau as its own local maximum, so a ridge
            # crest two cells wide became two basins and one high came back as
            # two air masses -- and GRIB fields are quantized, so plateaus are
            # common rather than pathological. Preferring the larger flat index
            # on a tie funnels a whole plateau to one representative.
            m = (q > bestv) | ((q == bestv) & (qi > best))
            bestv = np.where(m, q, bestv)
            best = np.where(m, qi, best)
    # Pointer jumping: after k doublings every cell points at its basin's peak.
    f = best.ravel().astype(np.int64)
    for _ in range(int(np.ceil(np.log2(max(p.size, 2)))) + 1):
        f = f[f]
    return f.reshape(p.shape)


def basin_airmasses(codes, mslp_hpa, water=None, min_cells=MIN_REGION_CELLS,
                    within=None, sigma=0.0, straddle_min=STRADDLE_MIN):
    """Air masses as HOMOGENEOUS patches of code, grouped by anticyclone.

    THE ONE INVARIANT THIS HAS TO KEEP: the code written at a point is the
    code AT that point. Everything else here is in service of that, because
    every version that broke it produced a chart that looked right and was
    not.

    Two earlier designs, and why each failed:

      * SEGMENT BY CODE ALONE (``regions``) loses the air mass. It splits one
        body of air at exactly the m/c boundary, and that boundary is where
        the air mass is modifying rather than a frontier between two of them:
        "the cT over texas is modifying into mT over the atlantic, its the
        same high pressure" (Evan, 2026-09-18).
      * SEGMENT BY BASIN AND SURFACE labels each flank with the code holding
        the most of it, and then writes that code at the flank's GEOMETRIC
        centre. A flank running from 25 to 50 N holds both polar and tropical
        air; the mode says polar, the centre lands in the tropical part, and
        the chart says mP over 573 dam. Evan again: "you labeled something mP
        above 570 dam near cali".

    So the geometry is a connected component of the code field -- within which
    the code is constant by construction, making a mismatch impossible -- and
    the anticyclonic BASIN is carried alongside as an id rather than used to
    cut anything. Patches sharing a basin are one air mass; where their codes
    differ, that air mass is modifying, and a caller ties them together.

    Note what this deliberately does NOT forbid: a maritime code over land, or
    a continental one over water. Both are correct Bergeron -- mP comes ashore
    in Oregon every winter, and cP sitting on Lake Superior as cPk is the
    lake-effect setup itself. The prefix describes where air FORMED, not where
    it is now, and an earlier version that forced codes to match the surface
    beneath them was over-correcting.

    Returns a list of dicts, largest first:
        code       str         constant over this patch
        basin      int         which anticyclone holds most of it
        modifying  bool        another patch in the same basin has another code
        surface    str         'land' / 'water', whichever holds more of it
        mask       bool array  the patch
        cells      int
        lat_i,     lon_i       an interior point, inside the patch
    """
    from scipy.ndimage import distance_transform_edt, label as _label

    c = np.asarray(codes)
    lab = anticyclone_basins(mslp_hpa, sigma=sigma)
    w = None if water is None else np.asarray(water, dtype=bool)
    out = []
    for code in sorted(set(c.ravel().tolist())):
        if not code:
            continue
        comp, n = _label(c == code)
        for k in range(1, n + 1):
            m = comp == k
            cells = int(m.sum())
            if cells < int(min_cells):
                continue
            # The label point is the deepest cell of the patch's ALLOWED part,
            # so a patch reaching past the frame is still labelled where it
            # can be seen instead of being dropped.
            allowed = m if within is None else (m & np.asarray(within, bool))
            if not allowed.any():
                continue
            d = distance_transform_edt(allowed)
            j, i = np.unravel_index(int(np.argmax(d)), d.shape)
            keys, counts = np.unique(lab[m], return_counts=True)
            surf = ''
            if w is not None:
                wf = float(np.count_nonzero(w & m)) / float(cells)
                surf = 'water' if wf >= 0.5 else 'land'
            out.append({'code': str(code),
                        'basin': int(keys[int(np.argmax(counts))]),
                        'modifying': False, 'surface': surf,
                        'mask': m, 'cells': cells,
                        'lat_i': int(j), 'lon_i': int(i)})
    # One air mass, more than one character: the patches sharing an
    # anticyclone whose codes disagree are that air mass modifying.
    seen = {}
    for e in out:
        seen.setdefault(e['basin'], set()).add(e['code'])
    for e in out:
        e['modifying'] = len(seen[e['basin']]) > 1
    out.sort(key=lambda r: -r['cells'])
    return out


def surface_split(mask, water):
    """(water fraction, land fraction) of one region. NaNs where unknowable."""
    m = np.asarray(mask, dtype=bool)
    if water is None or not m.any():
        return (np.nan, np.nan)
    w = np.asarray(water, dtype=bool)
    f = float(np.count_nonzero(w & m)) / float(np.count_nonzero(m))
    return (f, 1.0 - f)


def modification(region, water, onto=None, straddle_min=STRADDLE_MIN):
    """Is this air mass MODIFYING, and into what?

    The test is Evan's, and it is the physical one: an air mass modifies where
    it has moved off the surface that made it onto a different one, so it shows
    up as a region lying across the coast rather than wholly on one side. A
    region entirely over land or entirely over water gets no arrow -- it is not
    changing character, whatever its trajectories are doing.

    ``onto`` optionally says which way the air is actually travelling -- 'water'
    or 'land', from the trajectories crossing the region -- and is what decides
    the arrow's direction. Without it the straddle alone is reported and the
    modified class is left blank, because "this air mass is half over water"
    does not by itself say whether it is arriving or leaving.

    Returns {'straddling', 'water_frac', 'onto', 'code', 'text'} where `code`
    is '' or e.g. 'cP\u2192mP'.
    """
    wf, lf = surface_split(region.get('mask'), water)
    src = str(region.get('code') or '')
    res = {'straddling': False, 'water_frac': wf, 'onto': onto,
           'code': '', 'text': ''}
    if not np.isfinite(wf) or len(src) != 2:
        return res
    res['straddling'] = bool(wf >= straddle_min and lf >= straddle_min)
    if not res['straddling'] or onto not in ('water', 'land'):
        return res
    # The moisture prefix follows the surface the air is moving ONTO: water
    # feeds it from below (c -> m), continent starves it (m -> c). The thermal
    # letter is left alone -- a cP crossing the Lakes is warming, but not by a
    # whole Bergeron class in the hours this chart covers, and inventing a
    # thermal jump here would be the kind of corrected guess the rest of this
    # suite refuses.
    want = 'm' if onto == 'water' else 'c'
    if src[0] == want:
        return res                     # already that; nothing to become
    res['code'] = f"{src}\u2192{want}{src[1]}"
    res['text'] = (f"{src} modifying over "
                   f"{'water' if onto == 'water' else 'land'}")
    return res


def anomaly_edges(thk_dam, lat2d, span_deg=10.0):
    """Thermal edges as a LATITUDE-VARYING pair, for a caller that wants the
    season and latitude out of the answer.

    The fixed edges above cannot know that 546 dam is tropical over Alaska and
    polar over Florida. This returns the zonal median thickness banded by
    latitude, from which a caller can classify against "warm or cold for this
    latitude today" instead of against a constant. Offered rather than used:
    an anomaly classification answers a different question from the classical
    one, and mixing them silently would be worse than either.
    """
    thk = np.asarray(thk_dam, dtype='float64')
    lat = np.asarray(lat2d, dtype='float64')
    out = np.full(thk.shape, np.nan)
    lo = np.floor(np.nanmin(lat) / span_deg) * span_deg
    hi = np.ceil(np.nanmax(lat) / span_deg) * span_deg
    for band in np.arange(lo, hi, span_deg):
        m = (lat >= band) & (lat < band + span_deg)
        if m.any() and np.isfinite(thk[m]).any():
            out[m] = np.nanmedian(thk[m])
    return out


def tally(codes, weights=None):
    """Area fraction per class code, for a readout line. '' is excluded."""
    c = np.asarray(codes)
    w = (np.ones(c.shape) if weights is None
         else np.asarray(weights, dtype='float64'))
    ok = (c != '') & np.isfinite(w) & (w > 0)
    if not ok.any():
        return {}
    total = float(np.sum(w[ok]))
    return {str(k): float(np.sum(w[ok & (c == k)]) / total)
            for k in sorted(set(c[ok].tolist()))}

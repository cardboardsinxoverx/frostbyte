"""fb_airmass: the two axes, and which of them a local field is allowed to set.

WHAT THESE PIN, and the reason the list is shaped this way: every bug this
module has had was a category error rather than an arithmetic one, and none of
them produced an exception. A chart came back beautiful and meteorologically
impossible, which is the worst failure mode a classifier has.

  * The m/c prefix was first read off relative humidity. That put mP over the
    Dakotas and cT over the Gulf of Mexico -- both geographically impossible,
    because m/c says where the air FORMED and RH says what it is like now
    (Evan, 2026-09-18). So the tests assert the prefix comes from HISTORY, and
    that the superseded local-field path is not what `classify_history` calls.
  * Labels were placed once per trajectory, scattering a dozen copies of one
    fact across one airstream. One label per air mass, in the middle of it.
  * The open ocean came apart into three separately labelled bodies wherever
    the field wobbled across a class edge. An air mass is a synoptic object.
  * And the k/w band was symmetric, which called three quarters of a real
    chart 'w' -- the free atmosphere is stable by default, so a symmetric test
    measures the atmosphere's normal state and not the air mass.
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
import pytest

import fb_airmass as am


# --------------------------------------------------------------------------
# The thermal axis: a measurement, tied to the chart's own lines
# --------------------------------------------------------------------------

def test_thermal_edges_are_the_charts_own_bold_contours():
    """The class edges have to be lines the reader can already see.

    fb_meso_global draws 528 and 570 accented; a classification on private
    thresholds could not be checked against the chart it sits on.
    """
    assert am.THERMAL_EDGES == (528.0, 570.0)
    thk = np.array([[500.0, 527.9, 528.0, 569.9, 570.0, 600.0]])
    assert am.thermal_class(thk)[0].tolist() == ['A', 'A', 'P', 'P', 'T', 'E']
    # A NaN is withheld, never bucketed.
    assert am.thermal_class(np.array([[np.nan]]))[0, 0] == ''


def test_thermal_class_is_monotone_in_thickness():
    """Colder air can never come back as a warmer class."""
    thk = np.linspace(480.0, 620.0, 400).reshape(1, -1)
    order = {'A': 0, 'P': 1, 'T': 2, 'E': 3}
    seq = [order[c] for c in am.thermal_class(thk)[0]]
    assert seq == sorted(seq)


# --------------------------------------------------------------------------
# The moisture axis: history, not a local field
# --------------------------------------------------------------------------

def test_the_prefix_comes_from_residence_over_water():
    frac = np.array([[0.0, 0.49, 0.5, 1.0, np.nan]])
    assert am.maritime_from_history(frac)[0].tolist() == ['c', 'c', 'm', 'm', '']


def test_an_untraceable_parcel_gets_no_prefix_rather_than_a_guess():
    """NaN in, '' out. A trajectory that could not be traced far enough has
    not said where its air formed, and 'c' is not the safe default -- it is a
    claim."""
    out = am.classify_history(np.array([[540.0]]), np.array([[np.nan]]))
    assert out[0, 0] == ''


def test_classify_history_does_not_use_the_local_humidity_path():
    """THE BUG. The prefix must not be readable off a field at a point.

    Asserted on the source rather than the output because the failure was a
    wiring choice, not a number: `classify` (RH-based) and `classify_history`
    (trajectory-based) return the same SHAPE of answer, so a caller wired to
    the wrong one produces a chart that looks entirely correct and puts
    maritime air over Nebraska.
    """
    import inspect
    src = inspect.getsource(am.classify_history)
    assert 'maritime_from_history' in src
    assert 'moisture_class' not in src
    # ...and the superseded path has to say so, so nobody wires back to it.
    assert 'SUPERSEDED' in (am.classify.__doc__ or '')


def test_a_maritime_and_a_continental_polar_differ_only_in_prefix():
    thk = np.array([[540.0, 540.0]])
    out = am.classify_history(thk, np.array([[0.9, 0.1]]))
    assert out[0].tolist() == ['mP', 'cP']
    assert am.name_for('mP') == 'maritime Polar'
    assert am.name_for('cT') == 'continental Tropical'
    assert am.name_for('') == '' and am.name_for('zz') == ''


def test_the_tropics_are_withheld():
    """Inside fb_boxology's own belt these categories describe nothing."""
    lat = np.array([[5.0, 45.0]])
    out = am.classify_history(np.array([[578.0, 578.0]]),
                              np.array([[0.9, 0.9]]), lat=lat)
    assert out[0, 0] == '' and out[0, 1] == 'mT'


# --------------------------------------------------------------------------
# The k/w suffix: local, and asymmetric for a physical reason
# --------------------------------------------------------------------------

def test_theta_removes_the_height_between_the_two_levels():
    assert float(am.theta(288.0, 1000.0)) == pytest.approx(288.0, abs=1e-9)
    # 850 mb air at 273 K is potentially WARMER than 288 K surface air; a
    # comparison in raw temperature would have the sign backwards.
    assert float(am.theta(273.0, 850.0)) > 285.0


def test_the_k_band_is_the_lake_effect_rule_in_disguise():
    """theta(sfc) > theta(850) IS the ~13 K surface-minus-850 rule.

    Worth pinning because it is the whole justification for a tight k
    threshold: the number is not invented here, it is the one every
    lake-effect forecaster already uses, arrived at from the other direction.
    """
    t850 = 288.0
    th850 = float(am.theta(t850, 850.0))
    # The surface temperature at which theta ties: about 13.6 K warmer.
    tie = th850
    assert tie - t850 == pytest.approx(13.6, abs=0.4)
    assert am.stability_suffix(np.array([tie + 2.0]), np.array([th850]))[0] == 'k'
    assert am.stability_suffix(np.array([tie - 2.0]), np.array([th850]))[0] == ''


def test_the_suffix_bands_are_asymmetric_and_leave_ordinary_air_bare():
    """THE BUG. A symmetric band called three quarters of a real chart 'w'.

    Measured over a live CONUS analysis the median of theta(2m) - theta(850)
    is about -4.6 K, because the free atmosphere is statically stable by
    definition outside a mixed layer. A suffix that is on every label is not a
    suffix -- so an ordinary stable profile has to come back bare.
    """
    assert am.KW_MARGIN_W > am.KW_MARGIN_K
    ordinary = np.array([-4.6])         # the measured median
    assert am.stability_suffix(ordinary, np.zeros(1))[0] == ''
    assert am.stability_suffix(np.array([-12.0]), np.zeros(1))[0] == 'w'
    assert am.stability_suffix(np.array([+2.0]), np.zeros(1))[0] == 'k'
    assert am.stability_suffix(np.array([np.nan]), np.zeros(1))[0] == ''


# --------------------------------------------------------------------------
# One label per air mass
# --------------------------------------------------------------------------

def _two_blobs(gap=14):
    """Two big separated cP bodies with an mT sea between them."""
    codes = np.full((80, 200), 'mT', dtype='<U2')
    codes[10:70, 10:70] = 'cP'
    codes[10:70, 70 + gap:130 + gap] = 'cP'
    return codes


def test_regions_finds_one_body_per_air_mass_not_one_per_point():
    regs = am.regions(_two_blobs(), min_cells=500)
    cp = [r for r in regs if r['code'] == 'cP']
    assert len(cp) == 2, "two separated bodies must be two regions"
    assert all(r['cells'] >= 500 for r in regs)
    assert regs == sorted(regs, key=lambda r: -r['cells'])


def test_a_speck_is_not_an_air_mass():
    """The over-fragmentation guard: a few cells where a field wobbled across
    a class edge is a contour artifact, and labelling it writes a 'cT' where
    no forecaster would."""
    codes = np.full((60, 60), 'mT', dtype='<U2')
    codes[30:33, 30:33] = 'cP'          # 9 cells
    assert [r['code'] for r in am.regions(codes, min_cells=600)] == ['mT']


def test_the_label_point_is_inside_its_own_region():
    """A crescent's centroid is outside it, which would print one air mass's
    code in the middle of the one next door."""
    codes = np.full((80, 80), 'mT', dtype='<U2')
    yy, xx = np.mgrid[0:80, 0:80]
    r = np.hypot(yy - 40, xx - 40)
    codes[(r < 34) & (r > 20) & (yy < 55)] = 'cP'      # a crescent
    regs = [g for g in am.regions(codes, min_cells=300) if g['code'] == 'cP']
    assert regs, "the crescent should be big enough to label"
    g = regs[0]
    assert bool(g['mask'][g['lat_i'], g['lon_i']]), \
        "the label point fell outside its own air mass"


def test_a_region_reaching_past_the_frame_is_still_labelled_inside_it():
    """THE BUG. The label point is the deepest cell of the region's ALLOWED
    part, not of the whole region.

    Taking the deepest cell of the region and then testing it against the
    frame threw away every air mass extending past the edge -- and those are
    the big ones, so a chart whose census listed four air masses drew two.
    """
    codes = np.full((80, 200), 'mT', dtype='<U2')
    within = np.zeros_like(codes, dtype=bool)
    within[:, 150:] = True              # only the right-hand strip is visible
    regs = am.regions(codes, min_cells=500, within=within)
    assert len(regs) == 1
    assert regs[0]['lon_i'] >= 150, "the label must sit where it can be seen"
    assert regs[0]['cells'] == codes.size, "size is the region's real size"


# --------------------------------------------------------------------------
# Modification: about the surface underneath, not about the trajectory
# --------------------------------------------------------------------------

def _region(rows=40, cols=40):
    return {'code': 'cP', 'mask': np.ones((rows, cols), dtype=bool)}


def test_an_air_mass_wholly_over_one_surface_is_not_modifying():
    """Evan, 2026-09-18: it only modifies if it is half over land and half
    over water. One sitting wholly on either side is being itself."""
    allland = np.zeros((40, 40), dtype=bool)
    allsea = np.ones((40, 40), dtype=bool)
    for w in (allland, allsea):
        m = am.modification(_region(), w, onto='water')
        assert m['straddling'] is False
        assert m['code'] == ''


def test_a_straddling_air_mass_modifies_toward_the_surface_it_moves_onto():
    water = np.zeros((40, 40), dtype=bool)
    water[:, :20] = True                        # half and half
    onto_sea = am.modification(_region(), water, onto='water')
    assert onto_sea['straddling'] is True
    assert onto_sea['code'] == 'cP→mP'
    assert 'over water' in onto_sea['text']
    # ...and the other way starves it.
    onto_land = am.modification({'code': 'mP', 'mask': np.ones((40, 40), bool)},
                                water, onto='land')
    assert onto_land['code'] == 'mP→cP'
    # Air already matching the surface it is moving onto has nothing to become.
    assert am.modification(_region(), water, onto='land')['code'] == ''


def test_a_straddle_with_no_measured_direction_gets_no_arrow():
    """Geometry alone cannot say whether the air is arriving over the water or
    leaving it, and the arrow is meaningless without that."""
    water = np.zeros((40, 40), dtype=bool)
    water[:, :20] = True
    m = am.modification(_region(), water, onto=None)
    assert m['straddling'] is True and m['code'] == ''


def test_modification_survives_a_missing_land_sea_mask():
    m = am.modification(_region(), None, onto='water')
    assert m['code'] == '' and not m['straddling']


# --------------------------------------------------------------------------
# A trajectory's two ends are a DIFFERENT fact
# --------------------------------------------------------------------------

def test_a_class_change_along_a_trajectory_is_substitution_not_modification():
    """The wording is load-bearing: 'replacing', never 'becoming'.

    A class change between a trajectory's ends is one air mass moving over
    another -- a frontal passage. Modification is diabatic and lives in the
    residual advection cannot explain.
    """
    t = am.transition('cP', 'mT')
    assert t['kind'] == 'both'
    assert 'replacing' in t['text'] and 'becoming' not in t['text']
    assert am.transition('cP', 'cP')['kind'] == 'carried'
    assert am.transition('mP', 'cP')['kind'] == 'moisture'
    assert am.transition('mP', 'mT')['kind'] == 'thermal'


def test_the_transition_arrow_reads_downstream():
    """Along the flow, the way the jet goes (Evan, 2026-09-18) -- so the text
    runs the same direction as the arrowhead a chart draws on that trail. A
    label pointing against its own graphic is worse than either convention."""
    assert am.transition('cP', 'mT')['code'] == 'cP→mT'
    assert am.transition('', 'mT')['code'] == ''


def test_tally_is_an_area_census_that_ignores_the_unlabelled():
    codes = np.array([['cP', 'cP', 'mT', '']])
    w = np.ones((1, 4))
    t = am.tally(codes, w)
    assert t == {'cP': pytest.approx(2 / 3), 'mT': pytest.approx(1 / 3)}
    assert am.tally(np.array([['']]), np.ones((1, 1))) == {}


# --------------------------------------------------------------------------
# An air mass is a CIRCULATION, labelled one flank at a time
# --------------------------------------------------------------------------
# Three corrections landed here, all of them from Evan on 2026-09-18 and all of
# them about the same underlying mistake -- segmenting by the CODE rather than
# by the body of air:
#
#   1. "its the same high pressure" -- the cT over Texas and the mT over the
#      Atlantic are one air mass going around one ridge, and code-segmentation
#      split it at exactly the boundary where it is modifying.
#   2. "those cant be separate air masses" -- the open ocean came apart
#      wherever the field wobbled across a class edge.
#   3. "its not maritime over land" -- one label per basin sat at the basin's
#      geometric middle and led with whichever code happened to dominate, so a
#      maritime code landed over Texas.

def _one_high(nx=160, ny=80, water_east_of=0.6):
    x = np.linspace(0, 1, nx)
    y = np.linspace(0, 1, ny)
    X, Y = np.meshgrid(x, y)
    mslp = 1010.0 + 14.0 * np.exp(-((X - 0.5) ** 2 + (Y - 0.5) ** 2) / 0.05)
    water = X > water_east_of
    return mslp, water, X


def test_one_high_is_one_basin():
    """The unit of an air mass is the anticyclone, so one high is one body."""
    mslp, _w, _X = _one_high()
    assert len(np.unique(am.anticyclone_basins(mslp))) == 1


def test_a_plateau_does_not_split_a_high_in_two():
    """THE BUG. A strict `>` left every cell of a flat crest its own local
    maximum, so a two-cell ridge came back as two air masses -- and GRIB
    fields are quantized, so plateaus are ordinary rather than pathological."""
    x = np.linspace(0, 1, 60)
    X, Y = np.meshgrid(x, x)
    mslp = 1000.0 + 20.0 * np.exp(-((X - 0.5) ** 2 + (Y - 0.5) ** 2) / 0.05)
    mslp = np.minimum(mslp, 1018.0)      # clip the crest into a plateau
    assert (mslp == 1018.0).sum() > 16, "the test needs a real plateau"
    assert len(np.unique(am.anticyclone_basins(mslp))) == 1


def test_each_flank_is_labelled_on_its_own_ground():
    """THE correction. A maritime code can only appear over water and a
    continental one over land, by construction rather than by luck."""
    mslp, water, X = _one_high()
    codes = np.where(water, 'mT', 'cT').astype('<U2')
    flanks = am.basin_airmasses(codes, mslp, water=water, min_cells=300)
    assert len(flanks) == 2
    by_surface = {f['surface']: f for f in flanks}
    assert by_surface['land']['code'] == 'cT'
    assert by_surface['water']['code'] == 'mT'
    # ...and each label point stands on the surface its own code names.
    assert not water[by_surface['land']['lat_i'], by_surface['land']['lon_i']]
    assert water[by_surface['water']['lat_i'], by_surface['water']['lon_i']]


def test_the_two_flanks_of_one_ridge_share_a_basin_and_say_they_are_modifying():
    mslp, water, X = _one_high()
    codes = np.where(water, 'mT', 'cT').astype('<U2')
    flanks = am.basin_airmasses(codes, mslp, water=water, min_cells=300)
    assert len({f['basin'] for f in flanks}) == 1, "one high, one basin id"
    assert all(f['modifying'] for f in flanks)


def test_a_uniform_air_mass_is_not_modifying():
    """Both flanks agreeing is one air mass being itself, arrow or no arrow."""
    mslp, water, _X = _one_high()
    codes = np.full(mslp.shape, 'mT', dtype='<U2')
    flanks = am.basin_airmasses(codes, mslp, water=water, min_cells=300)
    assert flanks and not any(f['modifying'] for f in flanks)


def test_a_sliver_of_coast_is_not_a_flank():
    """A basin barely clipping the sea gets one label, not two."""
    mslp, _w, X = _one_high()
    water = X > 0.985                     # a hair of ocean at the edge
    codes = np.where(water, 'mT', 'cT').astype('<U2')
    flanks = am.basin_airmasses(codes, mslp, water=water, min_cells=300)
    assert [f['surface'] for f in flanks] == ['land']
    assert not flanks[0]['modifying']


def test_no_single_arrow_per_basin_survives():
    """The superseded single-arrow labeller is GONE, not deprecated.

    It ordered a basin's two codes into one arrow, which is the one thing that
    cannot be done: an anticyclone modifies both ways on opposite flanks, so
    whichever direction it chose read backwards half the time. Leaving it
    importable would leave the trap importable.
    """
    assert not hasattr(am, 'basin_label')

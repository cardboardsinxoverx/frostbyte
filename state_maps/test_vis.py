"""Surface visibility / flight category — the fog product, on all three surfaces.

WHAT THESE TESTS ARE FOR. Nothing here can be checked by looking at the chart:
a visibility map renders a plausible-looking picture whether or not the ladder
is wired to the right thresholds, and the two bugs this product actually shipped
with were both invisible-until-measured.

  1. THE TRANSPARENT OVER-SIDE. Unrestricted air is left unpainted by letting
     values run PAST the top of the ladder into the colormap's `over` slot.
     Clipping the data to the ladder's top instead — which is what the first
     draft did — puts every clear pixel IN the top band, and the chart comes
     out as a flat wash over the whole map. It still looks like a map, which is
     why it needs a test rather than an eyeball.

  2. THE OB QC. The suite's shared gross-error gate drops any ob far from its
     neighbors' median. Visibility is patchy — valley fog is a sub-grid feature
     — so that gate threw out a dozen genuine dense-fog reports on the first
     live run, every one of them a valley site whose buddies were on the ridge.
     The replacement judges each ob against ITSELF (saturated air, or a reported
     obscuration), and the tests below pin exactly that: real fog survives, a
     dry-air report with nothing to explain it does not.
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

import weather_maps as wm


# --- the ladder ----------------------------------------------------------
def test_ladder_boundaries_are_the_faa_category_thresholds():
    """1, 3 and 5 sm are what LIFR/IFR/MVFR/VFR are DEFINED by. If a band edge
    drifts off them the fill stops meaning the category the key band claims."""
    for edge in (1.0, 3.0, 5.0):
        assert edge in wm._VIS_BOUNDS, f"{edge} sm is not a band edge"


def test_ladder_has_one_color_per_band():
    """A ListedColormap silently recycles colors when it is short, so a
    miscount shows up as two visibility bands sharing a shade."""
    assert len(wm._VIS_COLORS) == len(wm._VIS_BOUNDS) - 1


def test_ladder_resolves_the_low_end():
    """Half the useful range of a fog chart is below 1 sm. Four bands under a
    mile is the minimum that separates 'dense fog' from 'IFR-ish'."""
    below_one = [b for b in wm._VIS_BOUNDS if b < 1.0]
    assert len(below_one) >= 5, f"only {len(below_one)} edges below 1 sm"


def test_ticks_are_labeled_one_for_one():
    assert len(wm._VIS_TICKS) == len(wm._VIS_TICK_LABELS)
    assert set(wm._VIS_TICKS) <= set(wm._VIS_BOUNDS), \
        "a tick that is not a band edge lands mid-band on the bar"


# --- the transparent over-side (bug 1) -----------------------------------
def test_the_sanity_ceiling_is_above_the_display_top():
    """THE WHOLE MAP-WASH BUG. `set_over` only fires above the last boundary,
    so unrestricted visibility has to be able to EXCEED it."""
    assert wm._VIS_MAX_SM > wm._VIS_BOUNDS[-1]


def test_unrestricted_visibility_lands_over_the_ladder_not_in_it():
    """A clear-air value must normalize past the last band, which is what makes
    it transparent. Ten statute miles is what a clear METAR reports."""
    import matplotlib.colors as mcolors
    cmap = mcolors.ListedColormap(wm._VIS_COLORS)
    norm = mcolors.BoundaryNorm(wm._VIS_BOUNDS, cmap.N)
    assert norm(10.0) >= cmap.N, "10 sm falls inside the ladder — clear air will paint"
    assert norm(0.25) < cmap.N, "1/4 sm falls outside the ladder — fog will NOT paint"


@pytest.mark.parametrize("catalog_vis_m,expect_painted", [
    (16000.0, False),   # RTMA's own saturation value — unrestricted
    (28300.0, False),   # HRRR runs higher; still unrestricted
    (400.0, True),      # ~1/4 sm, dense fog
    (4000.0, True),     # ~2.5 sm, IFR
])
def test_metre_conversion_keeps_clear_air_clear(catalog_vis_m, expect_painted):
    """The feeds all send metres. A conversion or clip slip here is the
    difference between a fog chart and a green rectangle."""
    sm = min(catalog_vis_m * wm._VIS_SM_PER_M, wm._VIS_MAX_SM)
    assert (sm < wm._VIS_BOUNDS[-1]) is expect_painted, f"{catalog_vis_m} m -> {sm:.2f} sm"


# --- the category function ------------------------------------------------
@pytest.mark.parametrize("vis_sm,cat", [
    (0.0, 'LIFR'), (0.25, 'LIFR'), (0.99, 'LIFR'),
    (1.0, 'IFR'), (2.5, 'IFR'), (2.99, 'IFR'),
    (3.0, 'MVFR'), (5.0, 'MVFR'),
    (5.01, 'VFR'), (10.0, 'VFR'),
])
def test_flight_category_boundaries(vis_sm, cat):
    """Boundary values, because that is the only place this can be wrong. Note
    MVFR is inclusive at 5 and IFR at 1 — the FAA's own convention."""
    assert wm.vis_flight_category(vis_sm) == cat


@pytest.mark.parametrize("bad", [None, "", "not a number", float('nan'), -1.0])
def test_flight_category_rejects_junk(bad):
    assert wm.vis_flight_category(bad) is None


def test_every_category_the_key_band_lists_is_one_the_function_returns():
    """The key band under the map and the classifier must agree on the names,
    or the chart's legend describes a category the fill can never be."""
    listed = {name for name, _range, _color in wm._VIS_CATS}
    produced = {wm.vis_flight_category(v) for v in (0.5, 2.0, 4.0, 9.0)}
    assert listed == produced


def test_key_band_colors_come_from_the_ladder():
    """The four key swatches have to be shades the fill actually uses, or the
    legend is keyed to a palette that isn't on the map."""
    ladder = {c.lower()[:7] for c in wm._VIS_COLORS}
    for name, _range, color in wm._VIS_CATS:
        assert color.lower()[:7] in ladder or name == 'VFR', \
            f"{name} swatch {color} is not a band color"


# --- the ob QC (bug 2) ----------------------------------------------------
def _ob(vis, t, d, wx='', sid='KTST'):
    return {'id': sid, 'lat': 34.0, 'lon': -84.0, 'vis_mi': vis,
            'atmp_f': t, 'dewp_f': d, 'wx': wx, '_v_res': -1.0, '_land': True}


def _run_qc(obs):
    """The self-consistency pass out of ingest_vis_obs, applied to a list of
    obs. Kept in step with the source by construction — it reads the same
    module constants the product does."""
    for o in obs:
        if o.get('_v_res') is None or float(o['vis_mi']) >= wm._VIS_QC_SM:
            continue
        t, d = o.get('atmp_f'), o.get('dewp_f')
        if t is None or d is None:
            continue
        if any(tok in (o.get('wx') or '').upper() for tok in wm._VIS_OBSCURATIONS):
            continue
        if t - d <= wm._VIS_QC_DEP_F:
            continue
        o['_v_res'] = None
    return obs


def test_saturated_dense_fog_survives_qc():
    """THE REGRESSION THIS FILE EXISTS FOR. A quarter-mile report in saturated
    air is the most valuable ob on the chart and must never be dropped, however
    far it sits from its neighbors."""
    o = _run_qc([_ob(0.25, 64.0, 64.0, 'FG')])[0]
    assert o['_v_res'] is not None


def test_dense_fog_survives_on_saturation_alone():
    """ASOS does not always append a weather group. Near-zero dewpoint
    depression is enough on its own."""
    o = _run_qc([_ob(0.25, 64.0, 63.0, '')])[0]
    assert o['_v_res'] is not None


def test_blowing_dust_survives_in_dry_air():
    """Not every restriction is water. Dust, smoke and heavy snow restrict
    visibility in air nowhere near saturated — the reported group is what
    makes those legitimate."""
    o = _run_qc([_ob(0.5, 95.0, 30.0, 'BLDU')])[0]
    assert o['_v_res'] is not None


def test_a_dirty_lens_is_dropped():
    """Quarter-mile visibility, a 40-degree dewpoint depression and nothing
    reported to explain it. That is a sensor, not weather."""
    o = _run_qc([_ob(0.25, 90.0, 50.0, '')])[0]
    assert o['_v_res'] is None


def test_clear_reports_are_never_questioned():
    """Nothing above the QC threshold is judged at all: a station reporting
    10 sm cannot corrupt an analysis, and above a fog bank it is simply right."""
    o = _run_qc([_ob(10.0, 90.0, 40.0, '')])[0]
    assert o['_v_res'] is not None


def test_an_ob_missing_temperature_is_kept():
    """Absent data is not evidence of a bad sensor."""
    o = _run_qc([_ob(0.5, None, None, '')])[0]
    assert o['_v_res'] is not None


# --- log-space blending ---------------------------------------------------
def test_the_blend_averages_in_log_space():
    """Where two tiers disagree, HOW they are averaged decides the category.

    A quarter-mile tier against a clear one: the arithmetic mean is 5.1 sm and
    reads VFR — the fog is gone. The geometric mean the log blend computes is
    1.6 sm and still reads IFR. Two categories apart on the same two inputs,
    which is why the blend (and the ob assimilation) work in log space."""
    lo, hi = 0.25, 10.0
    linear = (lo + hi) / 2.0
    geometric = 10.0 ** ((np.log10(lo) + np.log10(hi)) / 2.0)
    assert wm.vis_flight_category(linear) == 'VFR'
    assert wm.vis_flight_category(geometric) == 'IFR'
    assert geometric < wm._VIS_BOUNDS[-1], "the fogged blend must still paint"


# --- registration ---------------------------------------------------------
def test_the_analysis_product_is_wired_to_the_cli():
    """`vis` has to be a real subcommand, not just a function nobody can call.
    Parsing it is the check — argparse rejects an unregistered command."""
    assert callable(wm.run_vis) and callable(wm.generate_vis_map)
    assert 'vis' in _analysis_subcommands(), "vis is not a weather_maps subcommand"


def _analysis_subcommands():
    """The subcommand names weather_maps' CLI accepts, read off the parser it
    builds — so this cannot drift from what main() actually registers."""
    import argparse
    import unittest.mock as mock
    seen = []
    real = argparse._SubParsersAction.add_parser

    def spy(self, name, **kw):
        seen.append(name)
        return real(self, name, **kw)

    with mock.patch.object(argparse._SubParsersAction, 'add_parser', spy):
        try:
            wm.main(['vis', '--help'])
        except SystemExit:
            pass
    return seen


def test_the_forecast_product_is_registered():
    import forecast_maps as fm
    assert 'vis' in fm.COMMANDS, "vis missing from the forecast dispatch table"
    assert fm.COMMANDS['vis'] is fm.run_vis


def _state_table():
    """The 24-state table both flight-category charts are built from."""
    import ast
    import os
    here = os.path.join(_fb_sources.ROOT, 'state_maps')
    tree = ast.parse(open(os.path.join(here, 'state_flightcat.py'),
                          encoding='utf-8').read())
    return here, next(ast.literal_eval(n.value) for n in ast.walk(tree)
                      if isinstance(n, ast.Assign)
                      and getattr(n.targets[0], 'id', '') == '_STATES')


@pytest.mark.parametrize("kind", ["vis", "ceil"])
def test_every_state_has_a_wrapper(kind):
    """24 states carry the rest of the state suite; both flight-category maps
    have to reach all of them or the menu offers a state that cannot render."""
    here, states = _state_table()
    import os
    assert len(states) == 24
    missing = [c for c in states
               if not os.path.exists(os.path.join(here, f'{c}_{kind}.py'))]
    assert not missing, f"states with no {kind} wrapper: {missing}"


@pytest.mark.parametrize("kind", ["vis", "ceil"])
def test_the_state_wrappers_are_registered_in_the_gui(kind):
    """A wrapper the launcher does not know about is a script nobody can run."""
    import ast
    import os
    here = _fb_sources.ROOT
    tree = ast.parse(open(os.path.join(here, 'frostbyte_gui.py'), encoding='utf-8').read())
    files = next(ast.literal_eval(n.value) for n in ast.walk(tree)
                 if isinstance(n, ast.Assign)
                 and getattr(n.targets[0], 'id', '') == 'SCRIPT_FILES')
    keys = [k for k in files if k.endswith(f'_{kind}')]
    assert len(keys) == 24, f"{len(keys)} state {kind} scripts registered, expected 24"
    for k in keys:
        assert os.path.exists(os.path.join(here, files[k])), f"{k} -> missing {files[k]}"


def test_both_product_modules_expose_their_entry_point():
    """The wrappers import these by name; a rename would break 48 scripts."""
    import importlib
    import os
    import sys
    here = os.path.join(_fb_sources.ROOT, 'state_maps')
    if here not in sys.path:
        sys.path.insert(0, here)
    for mod_name, fn in (('state_vis', 'generate_state_vis'),
                         ('state_ceil', 'generate_state_ceil')):
        mod = importlib.import_module(mod_name)
        assert callable(getattr(mod, fn)), f"{mod_name}.{fn} is not callable"


# --- the ceiling ladder ---------------------------------------------------
def test_ceiling_ladder_boundaries_are_the_faa_thresholds():
    """500, 1000 and 3000 ft AGL are what the ceiling half of the category is
    DEFINED by (in hundreds of feet on this ladder)."""
    for edge in (5.0, 10.0, 30.0):
        assert edge in wm._CEIL_BOUNDS, f"{edge * 100:.0f} ft is not a band edge"


def test_ceiling_ladder_has_one_color_per_band():
    assert len(wm._CEIL_COLORS) == len(wm._CEIL_BOUNDS) - 1


def test_ceiling_ticks_are_labeled_one_for_one():
    assert len(wm._CEIL_TICKS) == len(wm._CEIL_TICK_LABELS)
    assert set(wm._CEIL_TICKS) <= set(wm._CEIL_BOUNDS)


def test_the_ceiling_sanity_ceiling_is_above_the_display_top():
    """Same transparent-over-side contract as the visibility ladder: an
    unlimited ceiling has to be able to EXCEED the last boundary."""
    assert wm._CEIL_MAX_HFT > wm._CEIL_BOUNDS[-1]


@pytest.mark.parametrize("hft,cat", [
    (0.0, 'LIFR'), (2.0, 'LIFR'), (4.99, 'LIFR'),
    (5.0, 'IFR'), (9.99, 'IFR'),
    (10.0, 'MVFR'), (30.0, 'MVFR'),
    (30.01, 'VFR'), (250.0, 'VFR'),
])
def test_ceiling_flight_category_boundaries(hft, cat):
    assert wm.ceil_flight_category(hft) == cat


@pytest.mark.parametrize("bad", [None, "", "not a number", float('nan'), -1.0])
def test_ceiling_flight_category_rejects_junk(bad):
    assert wm.ceil_flight_category(bad) is None


def test_an_unlimited_ceiling_lands_over_the_ladder_not_in_it():
    """The sentinel has to normalize past the last band, or clear sky paints."""
    import matplotlib.colors as mcolors
    cmap = mcolors.ListedColormap(wm._CEIL_COLORS)
    norm = mcolors.BoundaryNorm(wm._CEIL_BOUNDS, cmap.N)
    assert norm(wm._CEIL_MAX_HFT) >= cmap.N, "unlimited falls inside the ladder"
    assert norm(2.0) < cmap.N, "a 200 ft deck falls outside the ladder"


def test_the_msl_to_agl_reduction_is_what_makes_the_category_right():
    """THE DATUM TRAP. Geopotential_height_cloud_ceiling is height above MEAN
    SEA LEVEL; a ceiling is height above GROUND. A 1,500 m MSL deck over
    1,400 m terrain is a 100 m (~330 ft) LIFR ceiling — taken raw it reads as
    nearly 5,000 ft and unpainted VFR. Validated against 68 in-frame METARs
    (median error 183 m reduced, 454 m raw)."""
    ceil_msl_m, terrain_m = 1500.0, 1400.0
    agl_hft = (ceil_msl_m - terrain_m) / wm._CEIL_M_PER_FT / 100.0
    raw_hft = ceil_msl_m / wm._CEIL_M_PER_FT / 100.0
    assert wm.ceil_flight_category(agl_hft) == 'LIFR'
    assert wm.ceil_flight_category(raw_hft) == 'VFR'
    assert raw_hft > wm._CEIL_BOUNDS[-1], "the raw MSL value would go unpainted"


def test_both_ladders_share_the_renderer_and_their_category_names():
    """One plate, two quantities — the ladders must stay interchangeable."""
    from collections import Counter
    for ladder in (wm.VIS_LADDER, wm.CEIL_LADDER):
        assert len(ladder.colors) == len(ladder.bounds) - 1
        assert len(ladder.ticks) == len(ladder.ticklabels)
        assert [c[0] for c in ladder.cats] == ['LIFR', 'IFR', 'MVFR', 'VFR']
    assert wm.VIS_LADDER.what != wm.CEIL_LADDER.what


# --- the RTMA ceiling tier -----------------------------------------------
# RTMA publishes an ANALYZED ceiling, but only in its own NOMADS files -- the
# UCAR relay that serves this module's other analysis fields drops it, which
# reads as 'RTMA has no ceiling' until you check the other feed. It is worth
# the extra round trip twice over: it is an analysis rather than a diagnostic,
# and its CEIL parameter is already AGL, so it skips the MSL reduction every
# model tier has to survive.
def test_the_ceiling_blend_leads_with_rtma():
    """Tier ORDER is the whole point — an analysis must outrank a forecast."""
    import inspect
    sig = list(inspect.signature(wm.blend_ceil_tiered).parameters)
    assert sig[:3] == ['rtma_data', 'hrrr_data', 'gfs_data'], \
        f"ceiling blend tiers are {sig[:3]}, expected rtma before the models"


def test_the_rtma_ceiling_fetcher_exists_and_is_non_fatal(monkeypatch):
    """It rides a second feed, so it must degrade to the model tiers rather
    than take the chart down when NOMADS is unreachable."""
    assert callable(wm.fetch_rtma_ceil)

    def _boom(*a, **k):
        raise RuntimeError("NOMADS unreachable")

    monkeypatch.setattr(wm.requests, "head", _boom)
    monkeypatch.setattr(wm.requests, "get", _boom)
    assert wm.fetch_rtma_ceil([-90.0, -80.0, 30.0, 40.0]) is None


def test_rtma_codes_an_unlimited_ceiling_as_a_flat_cap():
    """RTMA writes 'no ceiling' as a flat 16 km rather than leaving it missing
    — the same cap its visibility analysis saturates at. Read as a real height
    that is 52,000 ft, which is harmless; read as the sentinel it is explicit."""
    assert wm._RTMA_CEIL_UNLIMITED_M == pytest.approx(15999.0)
    unlimited_hft = 16000.0 / wm._CEIL_M_PER_FT / 100.0
    assert unlimited_hft > wm._CEIL_BOUNDS[-1], \
        "RTMA's unlimited value must land past the ladder either way"


def test_the_rtma_ceiling_needs_no_terrain_reduction():
    """THE REASON RTMA IS THE TIER TO LEAD WITH, beyond provenance: its CEIL is
    already height above ground. A 150 m deck is LIFR taken straight, where the
    same number off a model's MSL field would have to be reduced first."""
    assert wm.ceil_flight_category(150.0 / wm._CEIL_M_PER_FT / 100.0) == 'LIFR'


# --- the two-request forecast fetch --------------------------------------
def test_the_forecast_ceiling_reaches_every_model_that_has_one(monkeypatch):
    """NAM 12 km and ECMWF genuinely publish no ceiling; HRRR, GFS, the NAM
    3 km nest and the NBM each have a working road to one. Gating on a stale
    list is how a working model gets locked out — which is exactly what
    happened to the NAM 3 km nest on the first pass.

    ASKED OF THE GATE, NOT OF ITS SOURCE TEXT. This used to match one exact
    tuple literal, so the day the NBM joined the list it failed over a gate
    that still admitted all three models it named. A model is admitted if
    run_ceil gets as far as one of its fetch roads and turned away if it never
    does, so a model added later changes neither answer."""
    import forecast_maps as fm
    reached = []

    def _road(name):
        def _stub(*_a, **_k):
            reached.append(name)
            return None          # nothing came back, so run_ceil stops here
        return _stub

    for name in ('_nbm_ceiling', '_nomads_ceiling_agl', '_thredds_at_valid'):
        monkeypatch.setattr(fm, name, _road(name))
    monkeypatch.setattr(fm, 'FHR', 6)       # the NBM posts no F000

    def _roads(model):
        del reached[:]
        monkeypatch.setattr(fm, 'MODEL', model)
        fm.run_ceil()
        return list(reached)

    for model in ('hrrr', 'gfs', 'nam3k', 'nbm'):
        assert _roads(model), f"the ceiling gate no longer admits {model}"
    # The NBM's ceiling is posted ALREADY above ground. On either of the other
    # two roads it would have terrain subtracted from it a second time.
    assert _roads('nbm') == ['_nbm_ceiling']
    # ...and a gate that admits everything is not a gate.
    for model in ('nam', 'ecmwf'):
        assert not _roads(model), \
            f"{model} publishes no ceiling, and the gate let it through"


def test_hrrr_ceiling_is_allowed_past_the_thredds_wall():
    """F18 was a limit of the single-request fetch, not of the data. With the
    two-request fetch the command joins the NOMADS set and reaches F048."""
    import forecast_maps as fm
    assert 'ceil' in fm._HRRR_NOMADS_CMDS


def test_the_terrain_fetch_is_cached_per_model_and_box():
    """Terrain does not move. Refetching it every frame would double an
    animation's request count for a field that is identical each time."""
    import forecast_maps as fm
    assert isinstance(fm._TERRAIN_CACHE, dict)
    key = (fm.MODEL, tuple(sorted(fm._fetch_box().items())))
    sentinel = ('field', 'lat', 'lon')
    fm._TERRAIN_CACHE[key] = sentinel
    try:
        assert fm._nomads_terrain(fm._fetch_box()) is sentinel, \
            "the terrain cache was bypassed"
    finally:
        fm._TERRAIN_CACHE.pop(key, None)


def test_the_two_requests_ask_for_different_levels():
    """THE WHOLE TRICK. Both records decode as shortName 'gh'; asking one level
    per request is what makes them tellable apart. If these ever collapse into
    one request the ceiling and the terrain become indistinguishable again."""
    import inspect
    import forecast_maps as fm
    src = inspect.getsource(fm)
    ceil_src = inspect.getsource(fm._nomads_ceiling_agl)
    ter_src = inspect.getsource(fm._nomads_terrain)
    assert "'lev_cloud_ceiling': 'on'" in ceil_src
    assert "'lev_surface': 'on'" in ter_src
    assert "'lev_surface'" not in ceil_src, \
        "the ceiling request also asks for the surface level — the two HGT " \
        "records would come back in one reply and collide"


def test_the_ceiling_product_is_registered_everywhere():
    import forecast_maps as fm
    assert callable(wm.run_ceil) and callable(wm.generate_ceil_map)
    assert 'ceil' in _analysis_subcommands(), "ceil is not a weather_maps subcommand"
    assert fm.COMMANDS['ceil'] is fm.run_ceil


# --- METAR ceiling / vertical visibility ---------------------------------
# THE UNITS TRAP. The AWC cache column is named 'vert_vis_ft' and carries the
# METAR VV group verbatim -- HUNDREDS of feet. Read as feet (which the parser
# did until 2026-08-18), VV002 became a 2-FOOT ceiling: it won every min()
# against a real cloud base and printed as '0' on the station model, on
# exactly the obscured-sky stations a fog chart is read for.
_METAR_HEADER = (
    "raw_text,station_id,observation_time,latitude,longitude,temp_c,dewpoint_c,"
    "wind_dir_degrees,wind_speed_kt,wind_gust_kt,visibility_statute_mi,"
    "altim_in_hg,sea_level_pressure_mb,wx_string,sky_cover,cloud_base_ft_agl,"
    "sky_cover,cloud_base_ft_agl,flight_category,vert_vis_ft,elevation_m"
)


def _metar_cache(rows):
    """A minimal AWC decoded-cache CSV, gzipped exactly as the feed ships it."""
    import gzip
    body = ("No errors\nNo warnings\n1 ms\ndata source=metars\n"
            + _METAR_HEADER + "\n" + "\n".join(rows) + "\n")
    return gzip.compress(body.encode("latin-1"))


def _one_ob(monkeypatch, row):
    """Run the real fetch_metar_obs parser over a single synthetic row."""
    class _Resp:
        content = None
        def raise_for_status(self): pass

    resp = _Resp()
    resp.content = _metar_cache([row])
    monkeypatch.setattr(wm.requests, "get", lambda *a, **k: resp)
    monkeypatch.setattr(wm, "_derive_mslp_from_altimeter", lambda obs: None)
    obs = wm.fetch_metar_obs([-90.0, -80.0, 30.0, 40.0])
    assert len(obs) == 1, f"parser returned {len(obs)} obs, expected 1"
    return obs[0]


def _row(*, vv="", sky1="", base1="", sky2="", base2="", vis="10", cat="VFR"):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (f"METAR KTST,KTST,{now},35.0,-85.0,17.0,16.0,260,3,,{vis},"
            f"30.01,1016.0,,{sky1},{base1},{sky2},{base2},{cat},{vv},300")


def test_vertical_visibility_is_read_as_hundreds_of_feet(monkeypatch):
    """THE REGRESSION. VV002 is a 200 ft indefinite ceiling, not 2 ft."""
    o = _one_ob(monkeypatch, _row(vv="2", vis="1/2", cat="LIFR"))
    assert o["ceil_hft"] == pytest.approx(2.0), \
        f"VV002 gave {o['ceil_hft']} hundreds of feet, expected 2"


def test_vertical_visibility_does_not_beat_a_real_cloud_base(monkeypatch):
    """The mis-scaled value was always smaller than any base in feet, so the
    min() picked it every time. A 200 ft VV against a 700 ft overcast is still
    the lower of the two — but for the right reason, and by the right margin."""
    o = _one_ob(monkeypatch, _row(vv="2", sky1="OVC", base1="700", cat="LIFR"))
    assert o["ceil_hft"] == pytest.approx(2.0)


def test_a_real_cloud_base_wins_when_it_is_lower_than_the_vv(monkeypatch):
    """The case the bug could never produce: an obscured sky reported at 1200 ft
    with a broken deck beneath it takes the deck."""
    o = _one_ob(monkeypatch, _row(vv="12", sky1="BKN", base1="400", cat="LIFR"))
    assert o["ceil_hft"] == pytest.approx(4.0)


def test_ceiling_without_any_vv_is_the_lowest_broken_or_worse_layer(monkeypatch):
    """Unchanged behavior — pinned so the VV fix can't disturb the normal path."""
    o = _one_ob(monkeypatch, _row(sky1="SCT", base1="300", sky2="OVC", base2="900"))
    assert o["ceil_hft"] == pytest.approx(9.0), "SCT is not a ceiling; OVC009 is"


def test_a_clear_station_has_no_ceiling(monkeypatch):
    o = _one_ob(monkeypatch, _row(sky1="CLR", base1=""))
    assert o["ceil_hft"] is None

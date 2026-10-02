"""ECMWF's ensembles read member by member (fb_ecmwf_ens, forecast_maps'
ecens / aifsens, the ECMWF plume), against a synthetic THREE-member stack of
real GRIB2 messages minted with eccodes. No network: every fetch here is a
stand-in that serves those messages the way fb_ecmwf_open.fetch would."""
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
from datetime import datetime, timezone

import numpy as np
import pytest

eccodes = pytest.importorskip("eccodes")

import fb_ecmwf_ens as E                                     # noqa: E402

RUN = datetime(2026, 9, 24, 0, tzinfo=timezone.utc)
NI, NJ = 8, 5                    # a 2 x 1 degree patch at 0.25 deg
LAT0, LON0 = 40.0, 275.0         # its NW corner (275 E = 85 W)


def _msg(short, number, step, vals, level=None):
    """One real GRIB2 ensemble message on the little grid."""
    ec = eccodes
    g = ec.codes_grib_new_from_samples(
        'regular_ll_pl_grib2' if level else 'regular_ll_sfc_grib2')
    try:
        ec.codes_set(g, 'productDefinitionTemplateNumber',
                     11 if short == 'tp' else 1)
        ec.codes_set(g, 'typeOfEnsembleForecast', 3 if number else 1)
        ec.codes_set(g, 'numberOfForecastsInEnsemble', 51)
        ec.codes_set(g, 'perturbationNumber', number)
        for k, v in dict(Ni=NI, Nj=NJ,
                         latitudeOfFirstGridPointInDegrees=LAT0,
                         longitudeOfFirstGridPointInDegrees=LON0,
                         latitudeOfLastGridPointInDegrees=LAT0 - (NJ - 1) * .25,
                         longitudeOfLastGridPointInDegrees=LON0 + (NI - 1) * .25,
                         iDirectionIncrementInDegrees=0.25,
                         jDirectionIncrementInDegrees=0.25).items():
            ec.codes_set(g, k, v)
        ec.codes_set(g, 'shortName', short)
        if short == 'tp':
            ec.codes_set(g, 'stepRange', f'0-{step}')
        else:
            ec.codes_set(g, 'step', step)
        if level:
            ec.codes_set(g, 'level', int(level))
        ec.codes_set_values(g, np.asarray(vals, dtype=float).ravel())
        return ec.codes_get_message(g)
    finally:
        ec.codes_release(g)


def _field(seed, base, amp):
    rng = np.random.default_rng(seed)
    return (base + amp * rng.standard_normal((NJ, NI))).astype(np.float32)


class Stack:
    """Three members' worth of fields, served like fb_ecmwf_open.fetch.

    ``posted`` maps (number, step, POSTED shortName, level|None) -> values;
    every call is recorded so a test can see what was asked for at once."""

    def __init__(self, posted):
        self.posted = posted
        self.calls = []

    def __call__(self, run, fhr, selectors, stream='oper', ftype='fc',
                 keep=True):
        self.calls.append(dict(step=int(fhr), sels=[dict(s) for s in
                                                     selectors],
                               stream=stream, ftype=ftype, keep=keep))
        out = []
        for sel in selectors:
            num = int(sel.get('number', 0))
            lev = sel.get('levelist')
            key = (num, int(fhr), sel['param'], lev)
            if key in self.posted:
                out.append(_msg(sel['param'], num, int(fhr),
                                self.posted[key], level=lev))
        if not out:
            raise RuntimeError(f"No index entries matched {selectors}")
        return b''.join(out)


@pytest.fixture
def three(monkeypatch):
    """A three-member system shaped like the IFS ENS (members 1-3 in one
    'ef' file, tp in metres) and one shaped like the AIFS ENS (control +
    two, cf/pf files, z for gh, tp in mm)."""
    monkeypatch.setitem(E.SYSTEMS, 'test3', dict(
        E.SYSTEMS['ifs'], label='TEST ENS', files=(('ef', (1, 2, 3)),)))
    monkeypatch.setitem(E.SYSTEMS, 'testai', dict(
        E.SYSTEMS['aifs-ens'], label='TEST AI',
        files=(('cf', (0,)), ('pf', (1, 2)))))
    monkeypatch.setattr(E, 'fb_fcst_cache', None)     # no disk unless asked
    return None


# ---------------------------------------------------------------------------
# the accumulator
# ---------------------------------------------------------------------------
def test_the_running_mean_spread_and_counts_are_numpys():
    stack = [_field(s, 101000.0, 400.0) for s in (1, 2, 3)]
    acc = E.Accum(stack[0].shape, (('ge', 101000.0), ('le', 100800.0)))
    for x in stack:
        acc.add(x)
    a = np.stack(stack).astype(np.float64)
    assert acc.n == 3
    assert acc.mean.dtype == np.float32 and acc.counts.dtype == np.uint8
    np.testing.assert_allclose(acc.mean, a.mean(0), rtol=0, atol=0.02)
    np.testing.assert_allclose(acc.std(), a.std(0, ddof=1), rtol=1e-4,
                               atol=0.05)
    np.testing.assert_array_equal(acc.counts[0], (a >= 101000.0).sum(0))
    np.testing.assert_array_equal(acc.counts[1], (a <= 100800.0).sum(0))


def test_one_member_has_no_spread_and_a_wrong_shape_is_refused():
    acc = E.Accum((2, 2))
    acc.add(np.ones((2, 2)))
    assert not acc.std().any()
    with pytest.raises(ValueError):
        acc.add(np.ones((3, 2)))
    with pytest.raises(ValueError):
        E.Accum((2, 2), (('eq', 1.0),))


def test_a_reduction_survives_the_disk():
    acc = E.Accum((NJ, NI), (('ge', 0.5),))
    for s in (1, 2, 3):
        acc.add(_field(s, 0.0, 1.0))
    red = E.Reduced(acc.mean, acc.std(), acc.counts, acc.n, acc.thresholds,
                    np.linspace(40, 39, NJ), np.linspace(275, 276.75, NI))
    back = E.Reduced.from_bytes(red.to_bytes())
    assert back.n == 3 and back.thresholds == (('ge', 0.5),)
    # kept to 12 mantissa bits: a relative 1.2e-4, and the counts exactly
    np.testing.assert_allclose(back.mean, red.mean, rtol=2.5e-4, atol=0)
    np.testing.assert_allclose(back.std, red.std, rtol=2.5e-4, atol=0)
    np.testing.assert_array_equal(back.prob(0), red.prob(0))
    assert set(np.unique(back.prob(0))) <= {0.0, np.float32(100 / 3),
                                            np.float32(200 / 3), 100.0}


def test_grooming_rounds_low_bits_only():
    x = np.float32([101325.3, 5712.61, 0.0, -3.7e-3, np.nan, np.inf])
    g = E.groom(x)
    fin = np.isfinite(x)
    np.testing.assert_allclose(g[fin], x[fin], rtol=2.5e-4, atol=0)
    assert np.isnan(g[4]) and np.isinf(g[5]) and g[2] == 0.0
    assert (g.view(np.uint32)[fin] & np.uint32(0x7FF)).max() == 0


def test_concatenated_messages_split_on_their_own_lengths():
    a = _msg('msl', 1, 24, _field(1, 1e5, 100))
    b = _msg('2t', 2, 24, _field(2, 280, 3))
    assert E.split_messages(a + b) == [a, b]
    assert E.split_messages(b'') == []


# ---------------------------------------------------------------------------
# streaming a stack
# ---------------------------------------------------------------------------
def test_three_members_reduce_to_their_mean_spread_and_probability(three):
    mem = {n: _field(n, 101000.0, 500.0) for n in (1, 2, 3)}
    stack = Stack({(n, 24, 'msl', None): v for n, v in mem.items()})
    red = E.reduce(RUN, 'test3', [(24, 'msl', 'sfc', None)],
                   lambda d: d[(24, 'msl', None)], tag='msl',
                   thresholds=(('ge', 101000.0),), fetch=stack, batch=6)
    a = np.stack(list(mem.values())).astype(np.float64)
    assert red.n == 3
    np.testing.assert_allclose(red.mean, a.mean(0), atol=0.05)
    np.testing.assert_allclose(red.std, a.std(0, ddof=1), rtol=1e-4,
                               atol=0.05)
    np.testing.assert_allclose(red.prob(0),
                               100.0 * (a >= 101000.0).mean(0), atol=1e-3)
    # the grid came off the messages, in scan order
    np.testing.assert_allclose(red.lat, LAT0 - 0.25 * np.arange(NJ))
    np.testing.assert_allclose(red.lon % 360, LON0 + 0.25 * np.arange(NI))
    # ensemble files, never kept, never the oper stream
    assert all(c['stream'] == 'enfo' and c['ftype'] == 'ef'
               and c['keep'] is False for c in stack.calls)


def test_never_more_than_a_batch_of_members_is_asked_for_or_held(three):
    """The rule the whole module is for: members are fetched a batch at a
    time and each is handed over alone -- with batch=1, one number per
    request and one member's fields per step of the loop."""
    stack = Stack({(n, 24, '2t', None): _field(n, 285.0, 2.0)
                   for n in (1, 2, 3)})
    seen = []
    for n, fields in E.iter_members(RUN, 'test3', [(24, '2t', 'sfc', None)],
                                    fetch=stack, batch=1):
        assert list(fields) == [(24, '2t', None)]
        seen.append(n)
    assert seen == [1, 2, 3]
    assert [sorted({s['number'] for s in c['sels']}) for c in stack.calls] \
        == [['1'], ['2'], ['3']]
    stack.calls.clear()
    list(E.iter_members(RUN, 'test3', [(24, '2t', 'sfc', None)],
                        fetch=stack, batch=2))
    assert max(len(c['sels']) for c in stack.calls) == 2


def test_a_24h_window_is_each_members_own_difference(three):
    """The QPF quantity: each member's run total at F minus its own at F-24,
    in mm (the IFS posts metres). Step 0 is zero and is never asked for."""
    tot = {n: np.abs(_field(n, 0.02, 0.01)) for n in (1, 2, 3)}      # m
    early = {n: tot[n] * 0.4 for n in (1, 2, 3)}
    posted = {(n, 48, 'tp', None): tot[n] for n in tot}
    posted.update({(n, 24, 'tp', None): early[n] for n in early})
    stack = Stack(posted)
    derive = lambda d: np.maximum(d[(48, 'tp', None)] - d[(24, 'tp', None)],
                                  0.0)
    red = E.reduce(RUN, 'test3', [(48, 'tp', 'sfc', None),
                                  (24, 'tp', 'sfc', None)],
                   derive, tag='qpf24', thresholds=(('ge', 12.7),),
                   fetch=stack)
    want = np.stack([(tot[n] - early[n]) * 1000.0 for n in (1, 2, 3)])
    np.testing.assert_allclose(red.mean, want.mean(0), rtol=1e-4, atol=1e-3)
    # F024 - F000: step 0 is zeros, and not one request asks for it
    stack.calls.clear()
    red0 = E.reduce(RUN, 'test3', [(24, 'tp', 'sfc', None),
                                   (0, 'tp', 'sfc', None)],
                    lambda d: d[(24, 'tp', None)] - d[(0, 'tp', None)],
                    tag='qpf24', fetch=stack)
    assert {c['step'] for c in stack.calls} == {24}
    np.testing.assert_allclose(
        red0.mean, np.stack([early[n] * 1000 for n in early]).mean(0),
        rtol=1e-4, atol=1e-3)


def test_the_aifs_control_has_no_number_and_its_z_is_a_height(three):
    """The AIFS ENS posts its control in a 'cf' file with no member number,
    and geopotential rather than height: asked for gh, the stream fetches z
    and hands back metres."""
    z = {n: _field(n, 5700.0, 30.0) * E.G0 for n in (0, 1, 2)}
    stack = Stack({(n, 24, 'z', '500'): v for n, v in z.items()})
    red = E.reduce(RUN, 'testai', [(24, 'gh', 'pl', 500)],
                   lambda d: d[(24, 'gh', '500')], tag='spread500',
                   fetch=stack)
    assert red.n == 3
    np.testing.assert_allclose(
        red.mean, np.stack([v / E.G0 for v in z.values()]).mean(0),
        atol=0.01)
    cf = [c for c in stack.calls if c['ftype'] == 'cf']
    pf = [c for c in stack.calls if c['ftype'] == 'pf']
    assert cf and all('number' not in s for c in cf for s in c['sels'])
    assert pf and all(s['param'] == 'z' and s['levelist'] == '500'
                      for c in pf for s in c['sels'])


def test_a_member_short_of_a_field_is_left_out_not_zeroed(three):
    posted = {(n, 24, '10u', None): _field(n, 5, 2) for n in (1, 2, 3)}
    posted.update({(n, 24, '10v', None): _field(n + 9, 5, 2)
                   for n in (1, 3)})                     # member 2: no v
    red = E.reduce(RUN, 'test3', [(24, '10u', 'sfc', None),
                                  (24, '10v', 'sfc', None)],
                   lambda d: np.hypot(d[(24, '10u', None)],
                                      d[(24, '10v', None)]),
                   tag='wind10', fetch=Stack(posted))
    assert red.n == 2


def test_fewer_than_two_members_is_an_error(three):
    stack = Stack({(1, 24, 'msl', None): _field(1, 1e5, 10)})
    with pytest.raises(RuntimeError, match="fewer than two"):
        E.reduce(RUN, 'test3', [(24, 'msl', 'sfc', None)],
                 lambda d: d[(24, 'msl', None)], tag='msl', fetch=stack)


def test_the_reduction_is_kept_and_the_members_are_not(three, monkeypatch,
                                                       tmp_path):
    import fb_fcst_cache as C
    monkeypatch.setattr(C, 'DISABLED', False)
    monkeypatch.setattr(C, 'CACHE_ROOT', str(tmp_path))
    monkeypatch.setattr(E, 'fb_fcst_cache', C)
    stack = Stack({(n, 24, 'msl', None): _field(n, 1e5, 50)
                   for n in (1, 2, 3)})
    args = (RUN, 'test3', [(24, 'msl', 'sfc', None)],
            lambda d: d[(24, 'msl', None)])
    first = E.reduce(*args, tag='msl', fetch=stack)
    asked = len(stack.calls)
    again = E.reduce(*args, tag='msl', fetch=stack)
    assert len(stack.calls) == asked, "a kept reduction was streamed again"
    np.testing.assert_allclose(first.mean, again.mean, rtol=2.5e-4)
    kept = [p for p in tmp_path.rglob('*') if p.is_file()]
    assert len(kept) == 1 and kept[0].suffix == '.npz'
    # a different threshold set is a different reduction
    E.reduce(*args, tag='msl', thresholds=(('ge', 1e5),), fetch=stack)
    assert len(stack.calls) > asked


def test_a_point_is_every_members_value_at_its_nearest_cell(three):
    posted = {}
    for n in (1, 2, 3):
        for p, base in (('2t', 290.0), ('msl', 1e5)):
            posted[(n, 12, p, None)] = _field(n * 7 + len(p), base, 3.0)
    lat, lon = 39.5, -84.3            # row 2, column 3 of the patch
    nums, vals = E.point_step(RUN, 'test3', 12, ('2t', 'msl'), [(lat, lon)],
                              fetch=Stack(posted), cache=False)
    assert nums == [1, 2, 3] and vals.shape == (3, 2, 1)
    for mi, n in enumerate(nums):
        assert vals[mi, 0, 0] == pytest.approx(posted[(n, 12, '2t', None)][2, 3])
        assert vals[mi, 1, 0] == pytest.approx(
            posted[(n, 12, 'msl', None)][2, 3], rel=1e-6)


def test_the_ladders_are_the_posted_ones():
    assert E.ladder('ifs')[:3] == [0, 3, 6] and 144 in E.ladder('ifs')
    assert 147 not in E.ladder('ifs') and E.ladder('ifs')[-1] == 360
    assert E.ladder('aifs-ens') == list(range(0, 361, 6))
    assert E.n_members('ifs') == 50 and E.n_members('aifs-ens') == 51
    assert E.members('aifs-ens')[0] == ('cf', 0)


# ---------------------------------------------------------------------------
# forecast_maps: the two models and what they draw
# ---------------------------------------------------------------------------
@pytest.fixture
def F():
    import forecast_maps as F
    keep = F.MODEL
    yield F
    F.MODEL = keep


def test_the_two_ensembles_are_ecmwf_rows_that_read_members(F):
    for key, sysn in (('ecens', 'ifs'), ('aifsens', 'aifs-ens')):
        md = F.MODELS[key]
        assert md['kind'] == 'ecmwf' and md['ens_system'] == sysn
        assert md['product'] == E.system(sysn)['product']
        assert md['n_members'] == E.n_members(sysn)
        assert key in F._US_OCONUS_MODELS
    assert F.MODELS['aifsens']['step_h'] == 6
    assert set(F._ECENS_CMDS) <= set(F.COMMANDS)
    assert set(F._SPREAD) <= F._ECENS_CMDS


def test_every_chart_quantity_derives_per_member(F):
    rng = np.random.default_rng(3)
    u, v = rng.standard_normal((2, 3, 4)).astype(np.float32)
    needs, derive = F._ecens_needs('wind10', 36)
    assert [n[1] for n in needs] == ['10u', '10v']
    np.testing.assert_allclose(
        derive({(36, '10u', None): u, (36, '10v', None): v}), np.hypot(u, v))
    needs, derive = F._ecens_needs('qpf24', 36)
    assert [(n[0], n[1]) for n in needs] == [(36, 'tp'), (12, 'tp')]
    got = derive({(36, 'tp', None): np.float32([1, 5]),
                  (12, 'tp', None): np.float32([2, 1])})
    np.testing.assert_array_equal(got, [0, 4])       # never negative
    needs, derive = F._ecens_needs('spread500', 36)
    assert needs == [(36, 'gh', 'pl', 500)]
    # every probability chart's threshold is one its quantity carries
    for cmd, (qty, k, _what) in F._ECENS_PROB.items():
        assert k < len(F._ECENS_THRESHOLDS[qty]), cmd
    for cmd in ('spreadqpf', 'probqpf05', 'probqpf1', 'probqpf2'):
        assert F._WINDOW_FLOOR[cmd][0] == 24
        assert not F._WINDOW_FLOOR[cmd][1].endswith('accumulation')


def _reduced(F):
    """A global-ish reduction on a 1 deg grid over the CONUS box."""
    lat = np.arange(60.0, 15.0, -1.0)
    lon = np.arange(220.0, 310.0, 1.0)
    shape = (lat.size, lon.size)
    rng = np.random.default_rng(5)
    mean = (10 + 5 * rng.random(shape)).astype(np.float32)
    counts = rng.integers(0, 4, (3,) + shape).astype(np.uint8)
    return E.Reduced(mean, (mean * 0.3).astype(np.float32), counts, 3,
                     F._ECENS_THRESHOLDS['qpf24'], lat, lon)


def test_a_probability_chart_draws_the_members_share(F, monkeypatch):
    drawn = {}
    red = _reduced(F)
    monkeypatch.setattr(F, 'MODEL', 'ecens')
    monkeypatch.setattr(F, 'FHR', 48)
    monkeypatch.setattr(F, '_ecens_reduce',
                        lambda qty, fhr: drawn.update(qty=qty, fhr=fhr) or red)

    class _Ax:
        def contourf(self, lo, la, z, **k):
            drawn['fill'] = np.ma.filled(z, np.nan)
            drawn['levels'] = k['levels']
            return object()

        def contour(self, *a, **k):
            drawn['lines'] = k['levels']
            return type('cs', (), {'collections': []})()

        def clabel(self, *a, **k):
            return []
    monkeypatch.setattr(F, '_open_chart', lambda: (object(), _Ax(), None))
    monkeypatch.setattr(F, '_glass_cbar', lambda *a, **k: None)
    monkeypatch.setattr(F, '_finish_chart',
                        lambda fig, ax, tray, title, tag, src_line=None,
                        stamps=None:
                        drawn.update(title=title, tag=tag, src=src_line))
    F.run_probqpf1()
    assert drawn['qty'] == 'qpf24' and drawn['fhr'] == 48
    assert drawn['tag'] == 'fcst_ecens_probqpf1_f048'
    assert '1.00 in' in drawn['title'] and 'F024' in drawn['title']
    assert '3 members' in drawn['src']
    assert drawn['levels'][-1] == 100
    assert np.nanmax(drawn['fill']) <= 100.0


def test_the_mean_and_spread_charts_draw_off_the_members(F, monkeypatch):
    """The GEFS's own mean-and-spread chart, fed by the stream instead of a
    spread file -- and the QPF one, mean filled and spread as lines."""
    drawn = []
    red = _reduced(F)
    monkeypatch.setattr(F, 'MODEL', 'aifsens')
    monkeypatch.setattr(F, 'FHR', 48)
    monkeypatch.setattr(F, '_ecens_reduce', lambda qty, fhr: red)

    class _Ax:
        def contourf(self, lo, la, z, **k):
            assert np.shape(z) == np.shape(la) == np.shape(lo)
            return object()

        def contour(self, lo, la, z, **k):
            drawn.append(('lines', list(k['levels'])))
            return type('cs', (), {'collections': []})()

        def clabel(self, *a, **k):
            return []
    monkeypatch.setattr(F, '_open_chart', lambda: (object(), _Ax(), None))
    monkeypatch.setattr(F, '_glass_cbar', lambda *a, **k: None)
    monkeypatch.setattr(F, '_finish_chart',
                        lambda fig, ax, tray, title, tag, src_line=None,
                        stamps=None:
                        drawn.append((title, tag, src_line)))
    F.run_spreadmslp()
    F.run_spreadqpf()
    charts = [d for d in drawn if d[0] != 'lines']
    assert [c[1] for c in charts] == ['fcst_aifsens_spreadmslp_f048',
                                      'fcst_aifsens_spreadqpf_f048']
    assert all('3 members' in c[2] for c in charts)
    assert 'F024' in charts[1][0]


def test_a_short_window_and_a_single_run_draw_nothing(F, monkeypatch):
    calls = []
    monkeypatch.setattr(F, '_ecens_reduce', lambda *a: calls.append(a))
    monkeypatch.setattr(F, 'MODEL', 'ecens')
    monkeypatch.setattr(F, 'FHR', 12)
    F.run_spreadqpf()
    F.run_probqpf2()
    monkeypatch.setattr(F, 'MODEL', 'gfs')
    monkeypatch.setattr(F, 'FHR', 48)
    F.run_probt32()
    assert calls == []


def test_the_ensembles_carry_their_deterministic_twins_gaps(F):
    for ens, det in (('ecens', 'ecmwf'), ('aifsens', 'aifs')):
        F.MODEL = det
        want = F._unsupported_products()
        F.MODEL = ens
        assert F._unsupported_products() == want, ens


# ---------------------------------------------------------------------------
# the plume
# ---------------------------------------------------------------------------
def test_the_plume_snaps_its_hours_and_says_what_it_costs():
    import ecmwf_ens_plume as P
    assert P.plume_hours('48', 'ifs') == [0, 12, 24, 36, 48]
    assert P.plume_hours('0-12/5', 'aifs-ens') == [0, 6, 12]
    assert P.plume_hours('140-156/2', 'ifs')[-2:] == [150, 156]
    gb = P.estimate_mb(len(P.plume_hours(P.DEFAULT_HOURS, 'ifs')), 'ifs')
    assert 2500 < gb < 4500


def test_the_plume_is_every_member_at_the_point(monkeypatch, three):
    import ecmwf_ens_plume as P
    posted = {}
    for st in (0, 6):
        for n in (1, 2, 3):
            for p, base in (('2t', 290), ('10u', 4), ('10v', -3),
                            ('tp', 0.004 * st), ('msl', 1.01e5)):
                posted[(n, st, p, None)] = np.full((NJ, NI), base + n,
                                                   np.float32)
    monkeypatch.setattr(E, 'ladder', lambda name: [0, 6, 12])
    out = P.fetch_plume(39.5, -84.3, 'test3', '0-6/6', RUN,
                        fetch=Stack(posted), progress=False)
    assert list(out['members']) == [1, 2, 3]
    assert out['2t'].shape == (3, 2)
    assert out['2t'][0, 1] == pytest.approx(291)
    # tp: zeros at step 0 (never asked for), metres -> mm after
    assert not out['tp'][:, 0].any()
    assert out['tp'][1, 1] == pytest.approx((0.024 + 2) * 1000.0, rel=1e-5)
    s = P.panels(out)
    assert s['MSLP (hPa)'][0, 0] == pytest.approx(1010.01, abs=0.01)

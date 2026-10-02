"""The NOMADS roads for the 3 km models fetch less and fetch ahead.

2026-10-01, NAM nest and RRFS surface fans at ~17-25 s a frame in the
workers: the surface fetch asked the grib filter for the whole CONUS box
(18.5 MB, ~20 s a frame) and cropped at home; the .idx road pulled its four
or five ranges one after another, each behind the request gap; and the
next-piece prefetch child replayed THREDDS windows and ECMWF requests but
nothing for a NOMADS model, so every piece started cold.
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
from datetime import datetime, timezone

import pytest

import forecast_maps as fm

RUN = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)


class _Stop(Exception):
    pass


def test_the_surface_fetch_asks_the_filter_for_the_sector(monkeypatch):
    monkeypatch.setattr(fm, 'MODEL', 'nam3k')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 3)
    sector = dict(north=40.0, south=22.75, west=-98.75, east=-75.0)
    monkeypatch.setattr(fm, '_fetch_box', lambda cushion=1.5: dict(sector))
    asked = []

    def grib(params, fhr, box=None):
        asked.append((fhr, box, params))
        raise _Stop()
    monkeypatch.setattr(fm, '_nomads_grib', grib)
    with pytest.raises(_Stop):
        fm._nomads_surface([-97.25, -76.5, 24.25, 38.5])
    assert asked and asked[0][0] == 3
    assert asked[0][1] == sector, "the filter was asked for the whole CONUS box"
    assert asked[0][2]['var_PRMSL'] == 'on'


def _multirange_server(seen, total=1200):
    """A fake requests.get that answers a multi-range ask the way NOMADS does
    (206 multipart/byteranges, probed 2026-10-02): each part is 'GRIB' then
    filler, the open-ended range runs to `total`."""
    class R:
        def __init__(self, hdr):
            seen.append(hdr)
            spans = []
            for s in hdr[len('bytes='):].split(','):
                a, b = s.strip().split('-')
                spans.append((int(a), int(b) if b else total - 1))
            if len(spans) == 1:
                a, b = spans[0]
                self.status_code, self.headers = 206, {'Content-Type': 'application/octet-stream'}
                self.content = b'GRIB' + b'x' * (b - a + 1 - 4)
                return
            self.status_code = 206
            self.headers = {'Content-Type': 'multipart/byteranges; boundary=B0UND'}
            body = b''
            for a, b in spans:
                body += (b'\r\n--B0UND\r\nContent-Range: bytes %d-%d/%d\r\n\r\n'
                         % (a, b, total)) + b'GRIB' + b'x' * (b - a + 1 - 4)
            self.content = body + b'\r\n--B0UND--\r\n'

        def raise_for_status(self):
            pass

        def close(self):
            pass

    def get(url, timeout=None, headers=None, stream=False):
        return R(headers['Range'])
    return get


def test_one_files_ranges_come_down_as_one_request(monkeypatch):
    """The NOMADS gate meters requests: a file's spans ride ONE multi-range
    GET and come back in job order, the open-ended last one included."""
    seen = []
    monkeypatch.setattr(fm.requests, 'get', _multirange_server(seen))
    monkeypatch.setattr(fm, '_IDX_MULTI_OK', True)
    jobs = [('u', 100, 200), ('u', 500, 900), ('u', 1000, None)]
    out = fm._idx_pull_spans(jobs)
    assert seen == ['bytes=100-199, 500-899, 1000-']
    assert [len(o) for o in out] == [100, 400, 200]
    assert all(o.startswith(b'GRIB') for o in out)
    assert fm._IDX_MULTI_OK


def test_two_files_spans_are_one_request_each(monkeypatch):
    seen = []
    monkeypatch.setattr(fm.requests, 'get', _multirange_server(seen))
    monkeypatch.setattr(fm, '_IDX_MULTI_OK', True)
    out = fm._idx_pull_spans([('u', 100, 200), ('v', 0, 50), ('u', 500, 900)])
    assert sorted(seen) == ['bytes=0-49', 'bytes=100-199, 500-899']
    assert [len(o) for o in out] == [100, 50, 400]


def test_a_server_that_will_not_do_multirange_gets_one_range_a_request(monkeypatch):
    seen = []

    class R:                       # a whole-file 200: must not be read
        status_code = 200
        headers = {'Content-Type': 'application/octet-stream'}

        def __init__(self, hdr):
            self.hdr = hdr
            self.content = b'GRIB' + hdr.encode()

        def raise_for_status(self):
            pass

        def close(self):
            pass

    def get(url, timeout=None, headers=None, stream=False):
        seen.append(headers['Range'])
        r = R(headers['Range'])
        if ',' not in headers['Range']:
            r.status_code = 206
        return r
    monkeypatch.setattr(fm.requests, 'get', get)
    monkeypatch.setattr(fm, '_IDX_MULTI_OK', True)
    jobs = [('u', 100, 200), ('u', 500, 900), ('u', 1000, None)]
    out = fm._idx_pull_spans(jobs)
    assert [o[4:].decode() for o in out] == ['bytes=100-199', 'bytes=500-899', 'bytes=1000-']
    assert seen == ['bytes=100-199, 500-899, 1000-',
                    'bytes=100-199', 'bytes=500-899', 'bytes=1000-']
    assert not fm._IDX_MULTI_OK, "the refusal is remembered"
    seen.clear()
    fm._idx_pull_spans(jobs)
    assert seen == ['bytes=100-199', 'bytes=500-899', 'bytes=1000-'], \
        "a second file asks one range at a time from the start"


def test_split_byteranges_reads_each_parts_content_range():
    body = (b'\r\n--AB\r\nContent-Range: bytes 10-13/100\r\n\r\nGRIB'
            b'\r\n--AB\r\nContent-Range: bytes 90-99/100\r\n\r\n0123456789'
            b'\r\n--AB--\r\n')
    assert fm._split_byteranges(body, 'AB') == [
        (10, 13, 100, b'GRIB'), (90, 99, 100, b'0123456789')]


def test_a_frames_recorded_fields_come_down_together(monkeypatch):
    """After frame 0, a worker's first .idx-road request at an hour pulls
    EVERY field frame 0 recorded for that model at that hour, one request a
    file, and files each under its own key: the other fetchers hit disk."""
    monkeypatch.setattr(fm, 'MODEL', 'rrfs')
    monkeypatch.setattr(fm, 'MODEL_DOMAIN', None)
    monkeypatch.setattr(fm, 'GFS_HOURLY_ON', False)
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 6)
    monkeypatch.setattr(fm, '_IDX_BATCHED', set())
    fm._NOMADS_REQS.clear()
    A = {'var_PRMSL': 'on', 'lev_mean_sea_level': 'on', '_t': 'batch-a'}
    B = {'var_HGT': 'on', 'lev_500_mb': 'on', 'lev_1000_mb': 'on', '_t': 'batch-b'}
    plans = {'batch-a': [('u', 100, 200)],
             'batch-b': [('u', 5_000_000, 5_000_100), ('v', 0, 50)]}
    monkeypatch.setattr(fm, '_idx_plan', lambda p, fhr: list(plans[p['_t']]))
    pulls = []

    def pull(jobs):
        pulls.append(list(jobs))
        return [b'GRIB' + b'x' * (end - off - 4) for _u, off, end in jobs]
    monkeypatch.setattr(fm, '_idx_pull_spans', pull)
    # frame 0 asked for both at its own hour
    fm._note_nomads_request(A, 6, None)
    fm._note_nomads_request(B, 6, None)
    assert fm._nomads_grib_blob(A, 6) == b'GRIB' + b'x' * 96
    assert pulls == [[('u', 100, 200), ('u', 5_000_000, 5_000_100), ('v', 0, 50)]], \
        "one pull, every span of the hour, in file order"
    assert fm._nomads_grib_blob(B, 6) == (b'GRIB' + b'x' * 96) + (b'GRIB' + b'x' * 46)
    assert len(pulls) == 1, "the second field was on disk"
    fm._NOMADS_REQS.clear()


def test_the_index_is_read_once_a_machine(monkeypatch):
    import uuid
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, '_IDX_TEXT', {})
    calls = []

    class R:
        text = '1:0:d=2026070112:TMP:2 m above ground:anl:\n2:100:d=2026070112:PRMSL:mean sea level:anl:\n'

        def raise_for_status(self):
            pass

    def get(url, timeout=None, **k):
        calls.append(url)
        return R()
    monkeypatch.setattr(fm.requests, 'get', get)
    url = f'https://nomads.example/{uuid.uuid4().hex}/f.grib2'
    rows = fm._idx_entries(url)
    assert [r[0] for r in rows] == ['TMP', 'PRMSL'] and rows[0][3] == 100
    fm._IDX_TEXT.clear()                      # another process
    assert fm._idx_entries(url) == rows
    assert calls == [url + '.idx'], "the second read came off disk"


def test_the_prefetch_child_asks_the_tier_under_the_tier(monkeypatch):
    """A Blend piece's prefetch replays the base's requests on the hourly
    GFS road and the tier's under the tier; before, the child replayed
    frame 0's records under whatever model the parent was left on."""
    import contextlib
    monkeypatch.setattr(fm, 'MODEL', 'gfs')
    monkeypatch.setattr(fm, 'MODEL_DOMAIN', None)
    monkeypatch.setattr(fm, 'BLEND', True)
    monkeypatch.setattr(fm, 'COMMAND', 'slpprecip')
    monkeypatch.setattr(fm, 'BLEND_TIER_MODEL', 'rrfs')
    monkeypatch.setattr(fm, '_TIER_DEPTH', 0)
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 6)
    monkeypatch.setattr(fm, 'FHR_UNIT', 'h')
    monkeypatch.setattr(fm, 'GFS_HOURLY_ON', False)

    @contextlib.contextmanager
    def as_tier(model, dom=None):
        save = (fm.MODEL, fm.FHR, fm.GFS_HOURLY_ON)
        fm.MODEL, fm.FHR, fm.GFS_HOURLY_ON = model, fm.FHR + 6, False
        try:
            yield True
        finally:
            fm.MODEL, fm.FHR, fm.GFS_HOURLY_ON = save
    monkeypatch.setattr(fm, '_as_tier', as_tier)
    got = []
    monkeypatch.setattr(fm, '_nomads_grib_blob',
                        lambda params, fhr, box=None: got.append((fm._model_tag(), fhr, params['v'])))
    plan = {'gfs.1h': [(0, {'v': 'base'}, None)], 'rrfs': [(0, {'v': 'tier'}, None), (-1, {'v': 'tier-1'}, None)]}
    fm._prefetch_child([7], [], [], [], 6, plan)
    assert got == [('gfs.1h', 7, 'base'), ('rrfs', 13, 'tier'), ('rrfs', 12, 'tier-1')]
    assert (fm.FHR, fm.GFS_HOURLY_ON) == (6, False), "the child put the hour back"


def test_frame_zeros_nomads_requests_are_replayed_for_the_next_piece(monkeypatch):
    monkeypatch.setattr(fm, 'MODEL', 'rrfs')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 6)
    fm._NOMADS_REQS.clear()
    box = dict(north=40.0, south=22.75, west=-98.75, east=-75.0)
    # what a frame asked for: its own hour, the hour six back (a bucket
    # difference), a run-total bucket, and ONE hour's own window
    fm._note_nomads_request({'var_TMP': 'on', 'lev_2_m_above_ground': 'on'}, 6, box)
    fm._note_nomads_request({'var_APCP': 'on', 'lev_surface': 'on'}, 0, None)
    fm._note_nomads_request({'var_APCP': 'on', 'lev_surface': 'on',
                             '_time_re': r'^0-\d+ (hour|day) acc'}, 6, None)
    fm._note_nomads_request({'var_APCP': 'on', 'lev_surface': 'on',
                             '_time_re': r'^0-6 hour acc fcst$'}, 6, None)
    fm._note_nomads_request({'var_TMP': 'on', 'lev_2_m_above_ground': 'on'}, 6, box)  # twice: once
    nm = fm._nomads_replayable()
    assert [d for d, _p, _b in nm] == [0, -6, 0, 0]
    assert not any('0-6 hour' in str(p.get('_time_re')) for _d, p, _b in nm), \
        "an hour's own window was replayed as that hour's"
    assert nm[3][1]['_time_rel'] == ['^', (-6, 0, 'hour'), ' fcst$'], \
        "the window went relative to its hour"

    got = []
    monkeypatch.setattr(fm, '_nomads_grib_blob',
                        lambda params, fhr, box=None: got.append(
                            (fhr, params.get('var_TMP', params.get('var_APCP')), box,
                             params.get('_time_re'), '_time_rel' in params)))
    fm._prefetch_child([7, 8], [], [], [], 6, nm)
    assert [g[:3] for g in got] == [
        (7, 'on', box), (1, 'on', None), (7, 'on', None), (7, 'on', None),
        (8, 'on', box), (2, 'on', None), (8, 'on', None), (8, 'on', None)]
    assert got[3][3] == '^1-7 hour acc fcst$' and got[7][3] == '^2-8 hour acc fcst$', \
        "the window was spelled for each hour"
    assert not any(g[4] for g in got), "the template never reaches a fetcher"


def test_a_nomads_model_with_requests_recorded_gets_a_prefetch_child(monkeypatch):
    """_start_next_piece_prefetch used to return None for every NOMADS model
    (nothing replayable); with frame 0's requests on record it forks."""
    monkeypatch.setattr(fm, 'MODEL', 'nam3k')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 1)
    monkeypatch.setattr(fm, '_PREFETCH_PID', None)
    fm._NOMADS_REQS.clear()
    monkeypatch.setattr(fm, '_preflight_hours', lambda hours, command: list(hours))
    forked = []
    monkeypatch.setattr(fm.os, 'fork', lambda: forked.append(1) or 4242)
    assert fm._start_next_piece_prefetch('13-24/1', 'mslp', 1) is None
    fm._note_nomads_request({'var_TMP': 'on'}, 1, None)
    assert fm._start_next_piece_prefetch('13-24/1', 'mslp', 1) == 4242
    assert forked == [1]
    fm._PREFETCH_PID = None


# ---------------------------------------------------------------------------
# 2026-10-01, "its stuck loading": a 24-hour RRFS piece resolved 'Latest' to
# the 06Z because the 12Z had posted through F033, not F036 -- and the rota,
# refusing to splice two runs, waited ten minutes, twice, with twenty-one of
# the hours on the wire. A rota lane now takes the newest cycle part-posted.
# ---------------------------------------------------------------------------
class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 10, 1, 14, 31, tzinfo=timezone.utc)


def _posting(monkeypatch, posted_12z_through):
    """NOMADS as it stood: the 12Z posted through `posted_12z_through`, the
    06Z whole. Returns the list of hours probed."""
    probed = []

    class R:
        def __init__(self, code):
            self.status_code = code

    def head(url, timeout=None, allow_redirects=True):
        import re
        m = re.search(r'/(\d{2})/rrfs\.t\d{2}z\.prslev\.3km\.f(\d{3})', url)
        hh, fhr = int(m.group(1)), int(m.group(2))
        probed.append((hh, fhr))
        if hh == 12:
            return R(200 if fhr <= posted_12z_through else 404)
        return R(200)
    monkeypatch.setattr(fm.requests, 'head', head)
    monkeypatch.setattr(fm, 'datetime', _Clock)
    monkeypatch.setattr(fm, 'MODEL', 'rrfs')
    monkeypatch.setattr(fm, 'RUN_DT', None)
    monkeypatch.setattr(fm, '_throttle', lambda: None)
    return probed


def test_a_rota_lane_takes_the_newest_cycle_part_posted(monkeypatch):
    probed = _posting(monkeypatch, 33)
    monkeypatch.setenv('FB_FRAMES_LIVE', '1')
    fm._nomads_resolve_run(36, first_fhr=13)
    assert fm.RUN_DT.hour == 12 and fm.RUN_DT.day == 1
    assert fm.POSTED_TO == 33
    assert len([p for p in probed if p[0] == 12]) <= 8, probed   # a binary search, not a walk


def test_outside_a_lane_latest_is_still_the_cycle_that_has_the_last_hour(monkeypatch):
    _posting(monkeypatch, 33)
    monkeypatch.delenv('FB_FRAMES_LIVE', raising=False)
    fm._nomads_resolve_run(36, first_fhr=13)
    assert fm.RUN_DT.hour == 6 and fm.POSTED_TO is None


def test_a_lane_whose_first_hour_is_not_posted_either_falls_back(monkeypatch):
    _posting(monkeypatch, 33)
    monkeypatch.setenv('FB_FRAMES_LIVE', '1')
    fm._nomads_resolve_run(57, first_fhr=34)
    assert fm.RUN_DT.hour == 6 and fm.POSTED_TO is None


def test_a_whole_cycle_is_taken_whole(monkeypatch):
    _posting(monkeypatch, 60)
    monkeypatch.setenv('FB_FRAMES_LIVE', '1')
    fm._nomads_resolve_run(36, first_fhr=13)
    assert fm.RUN_DT.hour == 12 and fm.POSTED_TO is None


def test_a_window_is_spelled_for_the_hour_it_is_asked_at():
    rel = fm._time_re_relative(r'^6-12 hour acc fcst$', 12)
    assert rel == ['^', (-6, 0, 'hour'), ' fcst$']
    assert fm._time_re_at(rel, 30) == '^24-30 hour acc fcst$'
    # the HREF's day alternative only where both ends fall on whole days
    rel = fm._time_re_relative(fm._href_window_re(24, 24), 24)
    assert fm._time_re_at(rel, 48) == '^(24-48 hour acc|1-2 day acc)'
    assert fm._time_re_at(rel, 36) == '^(12-36 hour acc|(?!))'
    import re
    assert re.search(fm._time_re_at(rel, 36), '12-36 hour acc fcst')
    assert not re.search(fm._time_re_at(rel, 36), '0-1 day acc fcst')
    # the run total names no hour and is left alone
    assert fm._time_re_relative(r'^0-\d+ (hour|day) acc', 12) is None
    assert fm._time_re_relative(None, 12) is None


def test_a_recorded_window_is_batched_under_the_fetchers_own_key(monkeypatch):
    monkeypatch.setattr(fm, 'MODEL', 'rrfs')
    monkeypatch.setattr(fm, 'MODEL_DOMAIN', None)
    monkeypatch.setattr(fm, 'GFS_HOURLY_ON', False)
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 6)
    monkeypatch.setattr(fm, '_IDX_BATCHED', set())
    fm._NOMADS_REQS.clear()
    A = {'var_PRMSL': 'on', 'lev_mean_sea_level': 'on', '_t': 'win-a'}
    W = {'var_APCP': 'on', 'lev_surface': 'on', '_time_re': r'^5-6 hour acc fcst$', '_t': 'win-w'}
    plans = {'win-a': [('u', 100, 200)], 'win-w': [('u', 5_000_300, 5_000_400)]}
    seen_plans = []

    def plan(p, fhr):
        seen_plans.append(p.get('_time_re'))
        return list(plans[p['_t']])
    monkeypatch.setattr(fm, '_idx_plan', plan)
    pulls = []

    def pull(jobs):
        pulls.append(list(jobs))
        return [b'GRIB' + b'x' * (end - off - 4) for _u, off, end in jobs]
    monkeypatch.setattr(fm, '_idx_pull_spans', pull)
    fm._note_nomads_request(A, 6, None)
    fm._note_nomads_request(W, 6, None)
    assert fm._NOMADS_REQS[1][1]['_time_rel'] == ['^', (-1, 0, 'hour'), ' fcst$']
    # the worker drawing F009 asks for the same window at ITS hour
    fm.FHR = 9
    assert fm._nomads_grib_blob(A, 9) == b'GRIB' + b'x' * 96
    assert pulls == [[('u', 100, 200), ('u', 5_000_300, 5_000_400)]]
    assert '^8-9 hour acc fcst$' in seen_plans, "the window was spelled for F009"
    W9 = dict(W, _time_re=r'^8-9 hour acc fcst$')
    assert fm._nomads_grib_blob(W9, 9) == b'GRIB' + b'x' * 96
    assert len(pulls) == 1, "the F009 window was filed under the fetcher's key"
    fm._NOMADS_REQS.clear()


def test_the_prefetch_child_is_every_animated_runs_not_only_the_rotas(monkeypatch):
    """The frame hook that starts the next piece's data was installed only
    under FB_FRAMES_LIVE, so a hand run with FB_FAN_NEXT set never
    prefetched. The hook is always on; only the move-and-announce is the
    rota's. And the app's own process is never forked."""
    import inspect
    src = inspect.getsource(fm.main)
    assert "on_frame=_live_frame)" in src
    assert "on_frame=_live_frame if live else None" not in src
    monkeypatch.setattr(fm, 'MODEL', 'nam3k')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 1)
    monkeypatch.setattr(fm, '_PREFETCH_PID', None)
    monkeypatch.setattr(fm, '_preflight_hours', lambda hours, command: list(hours))
    monkeypatch.setattr(fm.os, 'fork', lambda: (_ for _ in ()).throw(AssertionError("forked the app")))
    fm._NOMADS_REQS.clear()
    fm._note_nomads_request({'var_TMP': 'on'}, 1, None)
    monkeypatch.setenv('FROSTBYTE_APP_PID', str(fm.os.getpid()))
    assert fm._start_next_piece_prefetch('13-24/1', 'mslp', 1) is None
    fm._NOMADS_REQS.clear()


# ---------------------------------------------------------------------------
# 2026-10-02 — "pulling any model is slow": a Southeast NAM-nest fan pulled
# its two height levels CONUS-wide (14 MB each, 28 of its ~32 MB an hour),
# and a frame's nine filter requests went down one at a time.
# ---------------------------------------------------------------------------
def test_the_upper_air_fetch_asks_the_filter_for_the_sector(monkeypatch):
    monkeypatch.setattr(fm, 'MODEL', 'nam3k')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 3)
    sector = dict(north=40.0, south=22.75, west=-98.75, east=-75.0)
    monkeypatch.setattr(fm, '_fetch_box', lambda cushion=1.5: dict(sector))
    asked = []

    def grib(params, fhr, box=None):
        asked.append((fhr, box, params))
        raise _Stop()
    monkeypatch.setattr(fm, '_nomads_grib', grib)
    fm.fetch_nomads_upper(50000)          # Pa; the fetcher logs a failure and returns None
    assert asked and asked[0][1] == sector, "a height level was pulled CONUS-wide"
    assert asked[0][2]['var_HGT'] == 'on'


def _grib_msg(payload):
    # padded past the cache's junk floor (64 bytes): a real message is kilobytes
    payload = payload.ljust(80, b'.')
    body = b'GRIB' + b'\x00\x00\x02\x02' + (16 + len(payload) + 4).to_bytes(8, 'big')
    return body + payload + b'7777'


def test_split_grib_messages_walks_the_indicator_lengths():
    a, b = _grib_msg(b'A' * 10), _grib_msg(b'B' * 3)
    assert fm._split_grib_messages(a + b) == [a, b]
    assert fm._split_grib_messages(a + b'junk') is None
    assert fm._split_grib_messages(b'') == []


def _filter_batch_stage(monkeypatch, sector, tag):
    monkeypatch.setattr(fm, 'MODEL', 'nam3k')
    monkeypatch.setattr(fm, 'MODEL_DOMAIN', None)
    monkeypatch.setattr(fm, 'GFS_HOURLY_ON', False)
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 6)
    monkeypatch.setattr(fm, '_IDX_BATCHED', set())
    fm._NOMADS_REQS.clear()
    rows = [('HGT', '1000 mb', 0, 100, '6 hour fcst', ''),
            ('TMP', '1000 mb', 100, 100, '6 hour fcst', ''),
            ('PRMSL', 'mean sea level', 200, 100, '6 hour fcst', ''),
            ('HGT', '500 mb', 300, 100, '6 hour fcst', ''),
            ('TMP', '500 mb', 400, None, '6 hour fcst', '')]
    monkeypatch.setattr(fm, '_idx_entries', lambda url: rows)
    # `tag` keeps one test's keys off another's: the suite shares a cache
    A = {'var_PRMSL': 'on', 'lev_mean_sea_level': 'on', '_t': f'cgi-a-{tag}'}
    B = {'var_HGT': 'on', 'lev_500_mb': 'on', 'lev_1000_mb': 'on', '_t': f'cgi-b-{tag}'}
    fm._note_nomads_request(A, 6, sector)
    fm._note_nomads_request(B, 6, sector)
    msgs = {'HGT1000': _grib_msg(b'h1000'), 'PRMSL': _grib_msg(b'prmsl'),
            'HGT500': _grib_msg(b'h500')}
    return A, B, msgs


def test_a_frames_filter_requests_go_down_as_one_and_split_by_the_index(monkeypatch):
    sector = dict(north=40.0, south=22.75, west=-98.75, east=-75.0)
    A, B, msgs = _filter_batch_stage(monkeypatch, sector, 'split')
    fetched = []

    def fetch(params):
        fetched.append(params)
        return msgs['HGT1000'] + msgs['PRMSL'] + msgs['HGT500']   # file order
    monkeypatch.setattr(fm, '_filter_fetch', fetch)
    assert fm._nomads_grib_blob(A, 6, box=sector) == msgs['PRMSL']
    assert len(fetched) == 1
    u = fetched[0]
    assert {k for k, v in u.items() if k.startswith(('var_', 'lev_')) and v == 'on'} == \
        {'var_PRMSL', 'var_HGT', 'lev_mean_sea_level', 'lev_500_mb', 'lev_1000_mb'}
    assert (u['leftlon'], u['rightlon'], u['toplat'], u['bottomlat']) == (-98.75, -75.0, 40.0, 22.75)
    assert fm._nomads_grib_blob(B, 6, box=sector) == msgs['HGT1000'] + msgs['HGT500']
    assert len(fetched) == 1, "the heights were on disk, in file order"
    fm._NOMADS_REQS.clear()


def test_a_filter_reply_of_the_wrong_count_is_not_split(monkeypatch):
    sector = dict(north=40.0, south=22.75, west=-98.75, east=-75.0)
    A, B, msgs = _filter_batch_stage(monkeypatch, sector, 'short')
    fetched = []

    def fetch(params):
        fetched.append(params)
        if 'var_HGT' in params and 'var_PRMSL' in params:
            return msgs['HGT1000'] + msgs['PRMSL']        # one short: not ours to split
        return msgs['PRMSL'] if 'var_PRMSL' in params else msgs['HGT1000'] + msgs['HGT500']
    monkeypatch.setattr(fm, '_filter_fetch', fetch)
    assert fm._nomads_grib_blob(A, 6, box=sector) == msgs['PRMSL']
    assert fm._nomads_grib_blob(B, 6, box=sector) == msgs['HGT1000'] + msgs['HGT500']
    assert len(fetched) == 3, "the union, then each field on its own"
    fm._NOMADS_REQS.clear()


# ---------------------------------------------------------------------------
# 2026-10-02 — "trim the upper air pull to just the heights"
# ---------------------------------------------------------------------------
def test_the_thickness_lines_pull_heights_alone(monkeypatch):
    monkeypatch.setattr(fm, 'MODEL', 'nam3k')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 3)
    monkeypatch.setattr(fm, '_fetch_box', lambda cushion=1.5: dict(north=40.0, south=22.75, west=-98.75, east=-75.0))
    asked = []

    def grib(params, fhr, box=None):
        asked.append(params)
        raise _Stop()
    monkeypatch.setattr(fm, '_nomads_grib', grib)
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', ('hgt',))
    fm.fetch_nomads_upper(50000)
    on = {k for k, v in asked[0].items() if k.startswith('var_') and v == 'on'}
    assert on == {'var_HGT'}, on
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', None)
    fm.fetch_nomads_upper(50000)
    on = {k for k, v in asked[1].items() if k.startswith('var_') and v == 'on'}
    assert on == {'var_HGT', 'var_TMP', 'var_UGRD', 'var_VGRD', 'var_RH'}, on


def test_the_thickness_overlay_raises_the_channel_around_its_own_calls(monkeypatch):
    seen = []

    def blend(level, extent):
        seen.append((level, fm.wm.UA_WANT_FIELDS))
        return (None,) * 7
    monkeypatch.setattr(fm.wm, 'blend_upper_air_models', blend)
    monkeypatch.setattr(fm, '_level_ok', lambda *a: True)
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', None)
    assert fm._overlay_thickness_lines(None) is False
    assert seen == [(50000, ('hgt',)), (100000, ('hgt',))]
    assert fm.wm.UA_WANT_FIELDS is None, "the channel was left raised"


# ---------------------------------------------------------------------------
# 2026-10-02 — "trim the GFS THREDDS pull to just the heights too"
# ---------------------------------------------------------------------------
_Z = 'Geopotential_height_isobaric'


def test_the_gfs_window_is_heights_alone_under_the_channel(monkeypatch):
    monkeypatch.setattr(fm, 'MODEL', 'gfs')
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', None)
    groups, here, _lv = fm._iso_request_groups(50000)
    assert here and any('Temperature_isobaric' in g for g in groups)
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', ('hgt',))
    assert fm._iso_request_groups(50000)[0] == [[_Z]]


class _NC:
    def __init__(self, names, nt=2):
        import numpy as np
        self.variables = {n: np.zeros((nt, 1, 3, 4), 'float32') for n in names}
        self.variables['lat'] = np.array([30.0, 31.0, 32.0])
        self.variables['lon'] = np.array([-100.0, -99.0, -98.0, -97.0])


def test_a_heights_only_window_never_answers_a_full_ask(monkeypatch):
    from datetime import timedelta
    monkeypatch.setattr(fm, 'MODEL', 'gfs')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'VALID_DT', None)
    monkeypatch.setattr(fm, 'HOURS_SPAN', (RUN, RUN + timedelta(hours=6)))
    monkeypatch.setattr(fm, '_TR_CACHE', {})
    monkeypatch.setattr(fm, '_TR_CACHE_HGT', {})
    monkeypatch.setattr(fm, '_ncss_prefetch', lambda *a, **k: None)
    monkeypatch.setattr(fm, '_levels_ahead', lambda level: [])
    monkeypatch.setattr(fm, '_levels_learn', lambda level: None)
    monkeypatch.setattr(fm, '_ncss_times', lambda data: [RUN, RUN + timedelta(hours=3)])
    asked = []

    def ncss(group, level, time_sel):
        asked.append(list(group))
        return _NC(group), list(group)
    monkeypatch.setattr(fm, '_ncss_fetch', ncss)
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', ('hgt',))
    entry = fm._thredds_load(50000)
    assert set(entry['fields']) == {_Z} and asked == [[_Z]]
    assert ('gfs', 50000) in fm._TR_CACHE_HGT and ('gfs', 50000) not in fm._TR_CACHE
    assert fm._thredds_load(50000) is entry, "a second heights-only ask is served from memory"
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', None)
    full = fm._thredds_load(50000)
    assert 'Temperature_isobaric' in full['fields'], "a full ask was answered with heights alone"
    assert len(asked) == 2 and 'Temperature_isobaric' in asked[1]
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', ('hgt',))
    assert fm._thredds_load(50000) is full, "a full window answers a heights-only ask"


def test_the_thredds_upper_fetch_stands_in_zeros_for_heights_alone(monkeypatch):
    import numpy as np
    from datetime import timedelta
    monkeypatch.setattr(fm, 'MODEL', 'gfs')
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'FHR', 3)
    monkeypatch.setattr(fm, 'VALID_DT', RUN + timedelta(hours=3))
    entry = {'times': [RUN, RUN + timedelta(hours=3)],
             'fields': {_Z: np.full((2, 3, 4), 5500.0, 'float32')},
             'lat2d': np.zeros((3, 4)), 'lon2d': np.zeros((3, 4))}
    monkeypatch.setattr(fm, '_thredds_load', lambda level: entry)
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', ('hgt',))
    out = fm.fetch_thredds_upper(50000)
    assert out['hgt'].shape == (3, 4) and float(out['hgt'][0, 0]) == 5500.0
    for k in ('temp', 'u', 'v', 'rh'):
        assert out[k] is not None and not np.any(out[k]), k


def test_heights_alone_on_a_level_the_feed_does_not_post_still_bracket(monkeypatch):
    """HRRR posts no 925 hPa HGT; a full ask log-p interpolates it from the
    1000/850 bracket. A heights-only ask (wm.UA_WANT_FIELDS) requests
    nothing else at 925, so the reply had NO fields and the bracket branch
    (gated on fields) was skipped: _thredds_load returned None, silently.
    The bracket replies are the whole answer there: heights, time axis and
    grid all come off them."""
    import numpy as np
    from datetime import timedelta
    monkeypatch.setattr(fm, 'MODEL', 'hrrr')
    monkeypatch.setattr(fm, 'MODEL_DOMAIN', None)
    monkeypatch.setattr(fm, 'RUN_DT', RUN)
    monkeypatch.setattr(fm, 'VALID_DT', None)
    monkeypatch.setattr(fm, 'HOURS_SPAN', (RUN, RUN + timedelta(hours=6)))
    monkeypatch.setattr(fm, '_TR_CACHE', {})
    monkeypatch.setattr(fm, '_TR_CACHE_HGT', {})
    monkeypatch.setattr(fm, '_ncss_prefetch', lambda *a, **k: None)
    monkeypatch.setattr(fm, '_levels_ahead', lambda level: [])
    monkeypatch.setattr(fm, '_levels_learn', lambda level: None)
    monkeypatch.setattr(fm, '_ncss_times', lambda data: [RUN, RUN + timedelta(hours=3)])
    asked = []

    def ncss(group, level, time_sel):
        asked.append((list(group), level))
        nc = _NC(group)
        nc.variables[_Z][:] = {100000: 100.0, 85000: 1500.0}[level]
        return nc, list(group)
    monkeypatch.setattr(fm, '_ncss_fetch', ncss)
    monkeypatch.setattr(fm.wm, 'UA_WANT_FIELDS', ('hgt',))
    entry = fm._thredds_load(92500)
    assert entry is not None, "heights alone at 925 came back as nothing"
    assert sorted(lv for _g, lv in asked) == [85000, 100000], asked
    assert all(g == [_Z] for g, _lv in asked), "a heights-only ask pulled more"
    z = entry['fields'][_Z]
    assert z.shape == (2, 3, 4) and entry['times'] == [RUN, RUN + timedelta(hours=3)]
    w = np.log(100000 / 92500.0) / np.log(100000 / 85000.0)
    assert abs(float(z[0, 0, 0]) - ((1 - w) * 100.0 + w * 1500.0)) < 0.01
    assert entry['lat2d'].shape == (3, 4) and float(entry['lon2d'][0, 0]) == -100.0
    assert ('hrrr', 92500) in fm._TR_CACHE_HGT

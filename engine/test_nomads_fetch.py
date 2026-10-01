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


def test_idx_ranges_come_down_side_by_side_in_offset_order(monkeypatch):
    seen = []

    class R:
        def __init__(self, hdr):
            self.content = b'GRIB' + hdr.encode()

        def raise_for_status(self):
            pass

    def get(url, timeout=None, headers=None):
        seen.append(headers['Range'])
        return R(headers['Range'])
    monkeypatch.setattr(fm.requests, 'get', get)
    jobs = [('u', 100, 200), ('u', 500, 900), ('u', 1000, None)]
    out = fm._idx_pull_spans(jobs)
    assert [o[4:].decode() for o in out] == ['bytes=100-199', 'bytes=500-899', 'bytes=1000-']
    assert sorted(seen) == sorted(['bytes=100-199', 'bytes=500-899', 'bytes=1000-'])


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
    assert [d for d, _p, _b in nm] == [0, -6, 0]
    assert not any('0-6 hour' in str(p.get('_time_re')) for _d, p, _b in nm), \
        "an hour's own window was replayed for other hours"

    got = []
    monkeypatch.setattr(fm, '_nomads_grib_blob',
                        lambda params, fhr, box=None: got.append((fhr, params.get('var_TMP', params.get('var_APCP')), box)))
    fm._prefetch_child([7, 8], [], [], [], 6, nm)
    assert got == [(7, 'on', box), (1, 'on', None), (7, 'on', None),
                   (8, 'on', box), (2, 'on', None), (8, 'on', None)]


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

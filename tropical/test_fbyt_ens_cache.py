"""FBYT-ens caches its member frames per GEFS cycle: a rerun, or a storm whose box a
cached one covers, reads disk instead of spending ~340 NOMADS hits."""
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
from datetime import datetime

import pytest

import fbyt_ensemble as fe

CYC = datetime(2026, 9, 24, 6)
FAKE = b'GRIB' + b'\0' * 4000


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv('FB_FBYT_ENS_CACHE', str(tmp_path))
    monkeypatch.setattr(fe, '_decode_grib', lambda content, want_surface=False: {'n': len(content)})
    return tmp_path


def test_snapped_box_always_covers_the_storm():
    for lat, lon in [(16.8, -104.4), (14.9, -156.2), (29.8, -41.2), (-15.3, 120.1),
                     (24.99, -95.01), (15.0, -105.0)]:
        assert fe._contains(fe._snapped(lat, lon), fe._bounds(lat, lon)), (lat, lon)


def test_nearby_positions_share_one_key():
    # a storm drifting a couple of degrees between reruns keeps hitting the same cache
    assert fe._snapped(16.8, -104.4) == fe._snapped(17.9, -102.6)


def test_box_key_round_trips():
    for b in [fe._snapped(16.8, -104.4), fe._snapped(-15.3, 120.1), fe._snapped(-40, 20)]:
        assert fe._parse_key(fe._box_key(b)) == b


def test_download_is_cached_and_a_rerun_reads_disk(cache, monkeypatch):
    box = fe._snapped(16.8, -104.4)
    calls = []

    def download(*a, **k):
        calls.append(a[1:3])
        return FAKE
    monkeypatch.setattr(fe, '_download_member_frame', download)
    assert fe._fetch_member_frame(CYC, 'p05', 48, box, {}) == {'n': len(FAKE)}
    assert fe._fetch_member_frame(CYC, 'p05', 48, box, {}) == {'n': len(FAKE)}
    assert calls == [('p05', 48)]                      # the second came off disk


def test_a_covering_cached_box_is_reused(cache):
    big = fe._snapped(16.8, -104.4)
    fe._write_cached(fe._frame_path(CYC, big, 'c00_f120.grib2'), FAKE)
    need = fe._bounds(18.0, -100.0)                      # a neighbor inside that box
    assert fe._pick_box(CYC, need, fe._snapped(18.0, -100.0)) == big
    far = fe._bounds(14.9, -156.2)                       # EP15, 50 degrees away
    assert fe._pick_box(CYC, far, fe._snapped(14.9, -156.2)) == fe._snapped(14.9, -156.2)


def test_junk_on_disk_is_refetched(cache, monkeypatch):
    box = fe._snapped(16.8, -104.4)
    path = fe._frame_path(CYC, box, 'c00_f000.grib2')
    fe._write_cached(path, b'<html>holding page</html>' * 200)
    monkeypatch.setattr(fe, '_download_member_frame', lambda *a, **k: FAKE)
    assert fe._fetch_member_frame(CYC, 'c00', 0, box, {}) == {'n': len(FAKE)}
    assert open(path, 'rb').read() == FAKE


def test_prune_keeps_the_newest_cycles(cache):
    for c in ('2026092312', '2026092318', '2026092400', '2026092406'):
        (cache / c).mkdir()
    fe._prune_cache(keep=2)
    assert sorted(p.name for p in cache.iterdir()) == ['2026092400', '2026092406']

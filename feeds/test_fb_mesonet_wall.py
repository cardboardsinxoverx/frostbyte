"""IEM's currents table is 50 MB; a pass gives up on the wall clock.

The per-read timeout let a server trickling a megabyte a second hold a
globe build 50 s before the connection broke anyway (2026-10-01). Past
FETCH_WALL_S the download is abandoned and the stale table stands in.
"""
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
import json
import time

import pytest

import fb_mesonet as M


class _Slow:
    def __init__(self, chunks, dt):
        self._c, self._dt = chunks, dt

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        for c in self._c:
            time.sleep(self._dt)
            yield c


def test_a_trickling_download_is_abandoned_on_the_wall_clock(monkeypatch):
    monkeypatch.setattr(M.requests, "get",
                        lambda *a, **k: _Slow([b"x" * 1000] * 50, 0.02))
    with pytest.raises(TimeoutError):
        M._download("u", wall_s=0.1)


def test_a_quick_download_is_parsed_whole(monkeypatch):
    body = json.dumps({"data": [{"a": 1}]}).encode()
    monkeypatch.setattr(M.requests, "get",
                        lambda *a, **k: _Slow([body[:5], body[5:]], 0.0))
    assert M._download("u", wall_s=5.0) == {"data": [{"a": 1}]}


def test_past_the_wall_the_stale_table_stands_in(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(M, "_memo", {"t": 0.0, "recs": None})
    stale = [{"id": "X", "net": "SYNOP", "lat": 1.0, "lon": 2.0, "ts": 0, "t": 50.0, "d": 40.0}]
    M._write_disk(stale)
    import os
    old = time.time() - 2 * M.CACHE_TTL_S          # stale, but inside STALE_OK_S
    os.utime(M._cache_path(), (old, old))
    monkeypatch.setattr(M, "FETCH_WALL_S", 0.05)
    monkeypatch.setattr(M.requests, "get",
                        lambda *a, **k: _Slow([b"x" * 1000] * 50, 0.02))
    assert M.currents() == stale


def test_a_caller_does_not_wait_out_a_pull_someone_else_has_in_flight(tmp_path, monkeypatch):
    """The globe starts the pull on a thread at the top of its build; the
    obs pass that arrives while it crawls waits WAIT_S, not the wall."""
    import threading
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(M, "_memo", {"t": 0.0, "recs": None})
    stale = [{"id": "Y", "net": "RWIS", "lat": 1.0, "lon": 2.0, "ts": 0, "t": 51.0, "d": 41.0}]
    M._write_disk(stale)
    import os
    old = time.time() - 2 * M.CACHE_TTL_S
    os.utime(M._cache_path(), (old, old))
    assert M._memo_lock.acquire(timeout=1)          # someone is mid-pull
    try:
        t0 = time.time()
        got = M.currents(wait_s=0.2)
        assert time.time() - t0 < 2.0
        assert got == stale
    finally:
        M._memo_lock.release()
    # ...and across processes: a held machine lock is not waited out either
    holder = M._MachineLock()
    holder.__enter__()
    try:
        other = M._MachineLock(wait_s=0.2)
        other.__enter__()
        assert not other.held
        other.__exit__(None, None, None)
    finally:
        holder.__exit__(None, None, None)

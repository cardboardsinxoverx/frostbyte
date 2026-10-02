"""IEM's currents table: a chart never waits for it.

The whole table is 54 MB served slowly; pulled in one request on a chart's
critical path it held every surface chart 45 s and then failed (2026-10-01,
all afternoon). Now a chart draws with the table on disk, a pull a network
at a time runs in a process of its own, and only a chart that finds nothing
usable waits -- briefly -- for that pull to publish something.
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


def _table(tmp_path, monkeypatch, recs, age_s):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(M, "_memo", {"t": 0.0, "recs": None})
    M._write_disk(recs)
    import os
    old = time.time() - age_s
    os.utime(M._cache_path(), (old, old))


def test_a_stale_table_stands_in_at_once_and_the_pull_goes_to_the_background(
        tmp_path, monkeypatch):
    stale = [{"id": "X", "net": "SYNOP", "lat": 1.0, "lon": 2.0, "ts": 0, "t": 50.0, "d": 40.0}]
    _table(tmp_path, monkeypatch, stale, 2 * M.CACHE_TTL_S)   # inside STALE_OK_S
    kicked = []
    monkeypatch.setattr(M, "_kick", lambda force=False: kicked.append(1) or True)
    monkeypatch.setattr(M.requests, "get",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("a chart downloaded")))
    t0 = time.time()
    assert M.currents() == stale
    assert time.time() - t0 < 1.0
    assert kicked == [1]


def test_a_fresh_table_starts_no_pull(tmp_path, monkeypatch):
    fresh = [{"id": "F", "net": "RWIS", "lat": 1.0, "lon": 2.0, "ts": 0, "t": 50.0, "d": 40.0}]
    _table(tmp_path, monkeypatch, fresh, 10.0)
    monkeypatch.setattr(M, "_kick", lambda force=False: (_ for _ in ()).throw(AssertionError("kicked")))
    assert M.currents() == fresh


def test_with_nothing_usable_a_caller_waits_briefly_for_the_pull_to_publish(
        tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(M, "_memo", {"t": 0.0, "recs": None})
    landed = [{"id": "L", "net": "HADS", "lat": 1.0, "lon": 2.0, "ts": 0, "t": 50.0, "d": 40.0}]

    def puller():
        time.sleep(0.3)
        M._write_disk(landed)
    monkeypatch.setattr(M, "_kick", lambda force=False: threading.Thread(target=puller).start() or True)
    t0 = time.time()
    assert M.currents(wait_s=5.0) == landed
    assert time.time() - t0 < 3.0
    # ...and gives up, empty, when nothing lands
    import os
    os.remove(M._cache_path())
    monkeypatch.setattr(M, "_memo", {"t": 0.0, "recs": None})
    monkeypatch.setattr(M, "_kick", lambda force=False: True)
    assert M.currents(wait_s=0.3) == []


def test_the_pull_is_a_network_at_a_time_and_a_failure_keeps_its_last_answer(
        tmp_path, monkeypatch):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    now = time.time()
    rec = lambda i, net, lat: {"id": i, "net": net, "name": "", "lat": lat, "lon": 2.0, "ts": now, "t": 50.0, "d": 40.0}
    # The last pull: two networks, one of them about to fail, one too old to keep.
    M._publish({"IA_RWIS": {"t": now - 60, "recs": [rec("OLDIA", "RWIS", 41.0)]},
                "TX_DCP": {"t": now - 2 * M.STALE_OK_S, "recs": [rec("OLDTX", "HADS", 30.0)]}})
    asked = []

    def fake_pull(net, wall_s=None):
        asked.append(net)
        if net == "IA_RWIS":
            raise OSError("connection broke")
        if net == "TX_DCP":
            return [rec("TX1", "HADS", 30.0), rec("TX2", "HADS", 30.001)]   # same spot: one kept
        return [rec("W1", "SYNOP", 50.0)]
    monkeypatch.setattr(M, "_pull_network", fake_pull)
    pulled, failed = M.pull(nets=["IA_RWIS", "TX_DCP", "WMO_BUFR_SRF"], threads=2)
    assert (pulled, failed) == (2, 1)
    assert asked[0] == "WMO_BUFR_SRF", "the big network is submitted first"
    by = M._read_by_network()
    assert set(by) == {"IA_RWIS", "TX_DCP", "WMO_BUFR_SRF"}
    assert [r["id"] for r in by["IA_RWIS"]["recs"]] == ["OLDIA"], "the failed network keeps its last answer"
    ids = sorted(r["id"] for r in M._read_disk(60))
    assert "OLDIA" in ids and "W1" in ids and "OLDTX" not in ids
    assert len([i for i in ids if i.startswith("TX")]) == 1, "two networks' stations on one spot are one"
    import json
    st = json.load(open(M._status_path()))
    assert st["pulled"] == 2 and st["failed"] == 1 and st["networks"] == 3


def test_the_pull_honors_its_wall_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(M, "_pull_network", lambda net, wall_s=None: time.sleep(0.2) or [])
    pulled, failed = M.pull(nets=["A", "B", "C", "D", "E", "F"], threads=1, wall_s=0.3)
    assert failed >= 2 and pulled + failed == 6


def test_the_network_list_is_the_dcp_and_rwis_of_every_state_plus_the_fixed_few(
        tmp_path, monkeypatch):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": i} for i in
                             ("IA_ASOS", "IA_DCP", "IA_RWIS", "IA_COOP", "KCCI",
                              "WMO_BUFR_SRF", "MX_NL_DCP", "SCAN")]}
    monkeypatch.setattr(M.requests, "get", lambda *a, **k: R())
    ids = M.network_ids()
    assert ids == sorted({"IA_DCP", "IA_RWIS", "WMO_BUFR_SRF", "MX_NL_DCP",
                          "SCAN", "USCRN", "ISUSM"})
    # kept on disk: the next ask is answered without IEM
    monkeypatch.setattr(M.requests, "get", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert M.network_ids() == ids
    # ...and with IEM down and the list old, the old list; with none, the fixed few
    assert M.network_ids(force=True) == ids
    import os
    os.remove(M._networks_path())
    assert M.network_ids() == list(M.FIXED_NETWORKS)


def test_a_network_request_asks_for_that_network_and_recent_obs_only():
    url = M._network_url("IA_RWIS")
    assert url.startswith(M.IEM_CURRENTS) and "network=IA_RWIS" in url
    assert "minutes=%d" % M.RECENT_MIN in url


def test_the_background_pull_leaves_at_once_when_another_holds_the_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(M, "pull", lambda *a, **k: (_ for _ in ()).throw(AssertionError("pulled twice")))
    holder = M._MachineLock()
    holder.__enter__()
    try:
        assert M.main(["--pull"]) == 0
    finally:
        holder.__exit__(None, None, None)


def test_a_kick_is_throttled_and_never_happens_under_pytest(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    assert M._kick() is False            # PYTEST_CURRENT_TEST is set
    assert not M._kicked_recently()
    import os
    os.makedirs(str(tmp_path), exist_ok=True)
    open(M._kick_path(), "w").write("1")
    assert M._kicked_recently()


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

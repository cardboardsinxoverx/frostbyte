"""Validate the FBYT-e ECMWF open-data fail-fast + mirror-fallback path
(fbyt_e.py: _ecmwf_failfast, _retrieve, _retrieve_any).

The live spaghetti run only ever exercises the happy path (the ECMWF portal
serves every frame first-try), so the failure logic -- fail fast on a 429 and
fall through to the AWS/Google mirrors -- goes untested there. This forces each
failure condition deterministically.

Run (offline, instant):   ./.venv-1/bin/python3 test_fbyt_e_failover.py
Run (also hit a mirror):  ./.venv-1/bin/python3 test_fbyt_e_failover.py --live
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
import sys
import time
import logging
import datetime as dt

logging.disable(logging.CRITICAL)

import fbyt_e as fe

try:
    import pytest
    # A live test downloads a real GRIB frame. Under pytest it runs only with
    # --live or FROSTBYTE_LIVE_TESTS=1 (see conftest.py); as a script, main()
    # has its own --live switch.
    live = pytest.mark.live
except ImportError:                  # script mode in an env with no pytest
    def live(fn):
        return fn

_RESULTS = []
# main() turns this on. Run as a script, every check prints and main() turns
# the tally into the exit code. Under pytest nothing reads the tally, so a
# failed check has to raise, or the test passes whatever the check found.
_SCRIPT = False


def check(name, cond, detail=""):
    _RESULTS.append(bool(cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))
    if not cond and not _SCRIPT:
        raise AssertionError(name + (f"  --  {detail}" if detail else ""))


def _now_cyc():
    return fe._newest_00_12z(dt.datetime.now(dt.timezone.utc))


def test_failfast_patches_and_injects():
    """_ecmwf_failfast must patch the module-level download/robust the client
    imported, inject the fail-fast retry kwargs, and restore on exit."""
    print("== 1. _ecmwf_failfast patches, injects fail-fast kwargs, and restores ==")
    import ecmwf.opendata.client as cm
    real_dl, real_robust = cm.download, cm.robust
    captured = {}
    def fake_orig_dl(urls, target=None, **kw):
        captured.update(kw); captured['urls'] = urls; captured['target'] = target
        return 42
    cm.download = fake_orig_dl                     # stand in for the real multiurl download
    try:
        with fe._ecmwf_failfast():
            check("download name is wrapped inside the block", cm.download is not fake_orig_dl)
            # call it the way ecmwf.opendata.client._download does
            cm.download(["http://x"], target="/tmp/x", verify=True, session=None,
                        accept_ranges=True, accept_multiple_ranges=True)
        check("download name restored after the block", cm.download is fake_orig_dl)
    finally:
        cm.download, cm.robust = real_dl, real_robust
    check("injects maximum_retries (was 500)", captured.get('maximum_retries') == fe._MAX_TRIES,
          f"maximum_retries={captured.get('maximum_retries')}")
    check("injects retry_after (was 120)", captured.get('retry_after') == fe._RETRY_AFTER_S,
          f"retry_after={captured.get('retry_after')}")
    check("injects socket timeout", captured.get('timeout') == fe._READ_TIMEOUT_S,
          f"timeout={captured.get('timeout')}")


def test_retrieve_any_fallback_order():
    """_retrieve_any walks the mirrors in order, stops at the first success, and
    reports (None, None) only when every mirror fails."""
    print("== 2. _retrieve_any mirror fallback ordering (offline, fake clients) ==")
    tried = []
    real_retrieve = fe._retrieve
    def fake_retrieve(client, cyc, params, step, levelist=None, timeout=fe._PER_DL_TIMEOUT_S):
        tried.append(client)
        return None if client == 'BAD' else f'/tmp/fake_{client}'
    fe._retrieve = fake_retrieve
    try:
        tried.clear()
        path, name = fe._retrieve_any([('ecmwf', 'BAD'), ('aws', 'AWSOK'), ('google', 'GOOGOK')],
                                      _now_cyc(), ['u', 'v'], 0)
        check("ecmwf fails -> falls through to aws", (name == 'aws' and path == '/tmp/fake_AWSOK'),
              f"source={name}")
        check("stops at first success (google not tried)", 'GOOGOK' not in tried, f"tried={tried}")

        tried.clear()
        path2, name2 = fe._retrieve_any([('ecmwf', 'BAD'), ('aws', 'BAD'), ('google', 'BAD')],
                                        _now_cyc(), ['u', 'v'], 0)
        check("all mirrors fail -> (None, None)", (path2, name2) == (None, None))
        check("all three mirrors were attempted", tried == ['BAD', 'BAD', 'BAD'], f"tried={tried}")
    finally:
        fe._retrieve = real_retrieve


def test_retrieve_bounded_and_error_safe():
    """_retrieve must never propagate a transfer error, and must return within
    its wall-clock cap even if the client hangs (the daemon-thread guard)."""
    print("== 3. _retrieve swallows errors and is time-bounded (offline, fake clients) ==")
    class RaisingClient:
        def retrieve(self, **kw):
            raise RuntimeError("HTTP 429 throttled")
    class HangingClient:
        def retrieve(self, **kw):
            time.sleep(30)                         # simulate a stalled transfer
    r = fe._retrieve(RaisingClient(), _now_cyc(), ['u', 'v'], 0)
    check("a raising client -> None (error swallowed, not propagated)", r is None)
    t0 = time.time()
    r2 = fe._retrieve(HangingClient(), _now_cyc(), ['u', 'v'], 0, timeout=2.0)
    dt_s = time.time() - t0
    check("a stalled transfer -> None within the wall-clock cap", r2 is None and dt_s < 5.0,
          f"returned in {dt_s:.1f}s (cap 2.0s)")


@live
def test_live_forced_fallback():
    """--live only: force the ECMWF portal to 'fail' and prove a mirror actually
    serves a real GRIB frame over the network."""
    print("== 4. LIVE forced fallback: pretend the ECMWF portal 429s, prove a mirror serves it ==")
    from ecmwf.opendata import Client
    real_retrieve = fe._retrieve
    clients = [(s, Client(source=s, model='ifs', resol='0p25', infer_stream_keyword=True))
               for s in fe.SOURCES]
    name_by_id = {id(c): n for n, c in clients}
    def forced_retrieve(client, cyc, params, step, levelist=None, timeout=fe._PER_DL_TIMEOUT_S):
        if name_by_id.get(id(client)) == 'ecmwf':
            print("     [sim] ECMWF portal FORCED-FAIL (simulating a 429 throttle)")
            return None
        return real_retrieve(client, cyc, params, step, levelist=levelist, timeout=timeout)
    fe._retrieve = forced_retrieve
    try:
        with fe._ecmwf_failfast():
            path, name = fe._retrieve_any(clients, _now_cyc(), ['u', 'v'], 0, levelist=fe.UV_LEVELS)
        check("with ecmwf down, a mirror served a real frame", path is not None and name in ('aws', 'google'),
              f"source={name}")
        if path:
            import os
            check("the mirror frame is a non-empty GRIB", os.path.getsize(path) > 0,
                  f"{os.path.getsize(path)} bytes from {name}")
            fe._safe_unlink(path)
    finally:
        fe._retrieve = real_retrieve


def main():
    global _SCRIPT
    _SCRIPT = True
    live = '--live' in sys.argv[1:]
    test_failfast_patches_and_injects()
    test_retrieve_any_fallback_order()
    test_retrieve_bounded_and_error_safe()
    if live:
        test_live_forced_fallback()
    else:
        print("== 4. LIVE forced fallback: skipped (pass --live to hit a mirror over the network) ==")
    n_ok, n = sum(_RESULTS), len(_RESULTS)
    print(f"\n==== {n_ok}/{n} checks passed{'' if live else ' (offline)'} ====")
    return 0 if n_ok == n else 1


if __name__ == '__main__':
    sys.exit(main())

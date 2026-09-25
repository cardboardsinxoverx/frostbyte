"""fb_nomads: one NOMADS budget shared by every process, and a hold any of them can set."""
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
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

_WORKER = r"""
import sys, time, threading
sys.path.insert(0, sys.argv[2])
import fb_nomads
out, lk = open(sys.argv[1], 'w'), threading.Lock()
def w():
    for _ in range(4):
        fb_nomads.acquire()
        with lk:
            out.write(f"{time.time():.4f}\n")
ts = [threading.Thread(target=w) for _ in range(3)]
[t.start() for t in ts]; [t.join() for t in ts]
"""


def _env(tmp_path, rps):
    env = dict(os.environ)
    env['FB_NOMADS_GATE'] = str(tmp_path / 'gate')
    env['FB_NOMADS_RPS'] = str(rps)
    return env


def test_processes_share_one_rate(tmp_path):
    # Three processes x three threads: the machine, not each process, gets the rate.
    env = _env(tmp_path, 10)
    procs = [subprocess.Popen([sys.executable, '-c', _WORKER, str(tmp_path / f's{i}'), HERE],
                              env=env) for i in range(3)]
    assert all(p.wait(60) == 0 for p in procs)
    t = sorted(float(x) for i in range(3) for x in open(tmp_path / f's{i}'))
    assert len(t) == 36
    gaps = [b - a for a, b in zip(t, t[1:])]
    assert min(gaps) > 0.09                      # 0.1 s slots, a little timer slack


def test_hold_pauses_other_processes(tmp_path):
    env = _env(tmp_path, 10)
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import fb_nomads\n"
            "print(fb_nomads.hold(1.5), fb_nomads.hold(0.5))")
    out = subprocess.run([sys.executable, '-c', code, HERE], env=env,
                         capture_output=True, text=True, timeout=30).stdout.split()
    assert out == ['True', 'False']              # a shorter hold never shortens a longer one
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import fb_nomads\n"
            "t = time.time(); fb_nomads.acquire(); print(time.time() - t)")
    waited = float(subprocess.run([sys.executable, '-c', code, HERE], env=env,
                                  capture_output=True, text=True, timeout=30).stdout)
    assert 0.8 < waited < 2.0


def test_unwritable_gate_degrades_to_local_pacing(tmp_path):
    env = _env(tmp_path, 10)
    env['FB_NOMADS_GATE'] = '/proc/nope/gate'
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import fb_nomads\n"
            "t = time.time()\n"
            "for _ in range(4): fb_nomads.acquire()\n"
            "print(time.time() - t)")
    r = subprocess.run([sys.executable, '-c', code, HERE], env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert float(r.stdout) > 0.25                # still paced, never raised


_HOOKED = r"""
import sys, time
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import fb_sources; fb_sources.install()        # installs the hooks, as every script does
import requests, fb_nomads

class Instant(requests.adapters.BaseAdapter):   # no network: answer at once
    def send(self, request, **kw):
        r = requests.models.Response()
        r.status_code, r.url, r._content, r.request = 200, request.url, b'', request
        return r
    def close(self):
        pass

s = requests.Session()
s.mount('https://', Instant())
def timed(fn, n):
    t = time.time()
    for _ in range(n):
        fn()
    return time.time() - t
nomads = timed(lambda: s.get('https://nomads.ncep.noaa.gov/cgi-bin/x.pl'), 5)
other = timed(lambda: s.get('https://www.weather.gov/'), 5)
def prepaid():
    fb_nomads.acquire()
    s.get('https://nomads.ncep.noaa.gov/pub/')
paid = timed(prepaid, 5)
print(round(nomads, 3), round(other, 3), round(paid, 3))
"""


def test_hook_paces_requests_to_nomads_only(tmp_path):
    env = _env(tmp_path, 10)
    root = os.path.dirname(HERE)
    out = subprocess.run([sys.executable, '-c', _HOOKED, root, HERE], env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    nomads, other, paid = map(float, out.stdout.split())
    assert nomads > 0.35             # 5 hits, 0.1 s slots
    assert other < 0.2               # other hosts never wait
    assert 0.4 < paid < 0.8          # acquire() + its request = ONE slot, not two


def test_hooks_do_not_import_requests(tmp_path):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import fb_sources; "
            "fb_sources.install(); print('requests' in sys.modules, 'aiohttp' in sys.modules)")
    out = subprocess.run([sys.executable, '-c', code, os.path.dirname(HERE)],
                         env=_env(tmp_path, 10), capture_output=True, text=True, timeout=30)
    assert out.stdout.split() == ['False', 'False'], out.stderr


_NOTICE = r"""
import sys
sys.path.insert(0, sys.argv[1])
import fb_nomads
fb_nomads._notice(10, 0, False)      # 10 s, nothing of ours ahead: someone else's doing
fb_nomads._notice(11, 0, False)      # the same stretch: already said
fb_nomads._notice(10, 40, False)     # 40 of ours ahead at 4/s = our own queue: silent
fb_nomads._notice(30, 0, True)       # a throttle hold, past the earlier line
"""


def test_only_outside_delays_are_announced(tmp_path):
    out = subprocess.run([sys.executable, '-c', _NOTICE, HERE], env=_env(tmp_path, 4),
                         capture_output=True, text=True, timeout=30)
    lines = [ln for ln in out.stderr.splitlines() if ln.strip()]
    assert len(lines) == 2, out.stderr
    assert lines[0].startswith("Waiting on NOAA: about 10 s \u2014 other FrostByte jobs")
    assert "2 requests a second" in lines[0]          # the explanation, once
    assert lines[1].startswith("Waiting on NOAA: about 30 s \u2014 NOAA asked FrostByte")
    assert "2 requests a second" not in lines[1]


def test_wait_seconds_reads_only_its_own_line():
    import importlib
    sys.path.insert(0, HERE)
    fb_nomads = importlib.import_module('fb_nomads')
    assert fb_nomads.wait_seconds("Waiting on NOAA: about 12 s \u2014 other jobs.") == 12.0
    assert fb_nomads.wait_seconds("  Waiting on NOAA: about 3 s\n") == 3.0
    assert fb_nomads.wait_seconds("Waiting on NOAA's reply") is None
    assert fb_nomads.wait_seconds("[DEBUG] FBYT-ens: HTTP 302") is None

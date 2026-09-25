"""
fb_nomads.py -- one NOMADS request budget for the whole machine
================================================================

NOMADS throttles per IP at roughly 120 hits/min and answers a client that goes over
with a 302 to an HTML holding page (the filter CGIs) or a 403 on everything. Several
modules paced themselves sensibly -- meso_wpac at 0.6 s a hit, cfs_common at 1.8/s,
FBYT-ens at its own gate -- but each paced only ITSELF. With the app running, a storm
fan lane and the GEFS ensemble ran side by side at ~3.5 req/s combined, and FBYT-ens
logged a 302 on nearly every member, every run.

acquire() books the next request slot in one small file shared by every FrostByte
process on the machine (and every thread in each), under a file lock, then sleeps
until that slot. hold(s) pushes every process's next slot at least `s` seconds out:
a throttle seen by any client pauses them all, since the block is on the IP, not on
whoever noticed it.

install_hooks() -- run by fb_sources.install(), so every FrostByte process gets it --
makes this automatic: requests, urllib and aiohttp each wait for a slot before any
request to nomads.ncep.noaa.gov, whichever module sent it. Each library is patched
when it's first imported, never imported for the patch's sake. A caller that already
took a slot itself (FBYT-ens' gate, meso_wpac, cfs_common) isn't charged twice: its
acquire() pre-pays the thread's next request. The GUI's main thread books a slot but
never sleeps on it -- a frozen window is worse than a rare throttle.

A job held up by SOMEONE ELSE -- another FrostByte job on the wire, or a throttle hold
-- prints one plain-English line to stderr: "Waiting on NOAA: about 12 s — ...".
Subprocess job cards merge stderr and the in-process tee catches it, so both reach
JobCard.append_log, which turns it into the card's status (wait_seconds() is the
parser) and puts the old status back when the wait is over. A job's own queue (ten
ensemble workers lined up at 1.8/s) is ordinary pacing and says nothing.

Never raises. If the gate file can't be opened or locked it degrades to pacing this
process alone, which is what every caller did before.

Knobs: FB_NOMADS_RPS (aggregate ceiling, default 1.8 -- under the 2/s limit with
room for a stray probe), FB_NOMADS_GATE (gate file path), FB_NOMADS_HOOK=0 (no hooks).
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
import os
import sys
import threading
import time

try:
    import fcntl as _fcntl
except ImportError:                  # Windows
    _fcntl = None
try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None


def _rps():
    try:
        return max(0.1, float(os.environ.get('FB_NOMADS_RPS', '') or 1.8))
    except ValueError:
        return 1.8


def _gate_path():
    p = os.environ.get('FB_NOMADS_GATE')
    if p:
        return p
    try:
        import fb_paths
        base = fb_paths.CACHE_DIR
    except Exception:
        base = os.path.join(os.path.expanduser('~'), '.cache', 'frostbyte')
    return os.path.join(base, 'nomads_gate')


_LOCAL = threading.Lock()            # the fallback, and the in-process half on Windows
_local_state = [0.0, 0.0]            # next_slot, hold_until (fallback only)
_MAX_AHEAD_S = 600.0                 # a slot further out than this is a stale/clock-jumped file


def _read(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    raw = os.read(fd, 64).decode('ascii', 'replace').split()
    try:
        return float(raw[0]), float(raw[1])
    except (IndexError, ValueError):
        return 0.0, 0.0


def _write(fd, next_slot, hold_until):
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, f"{next_slot:.3f} {hold_until:.3f}\n".encode('ascii'))


def _locked(update):
    """Run update(next_slot, hold_until, now) -> (next_slot, hold_until, result) under the
    machine-wide lock; fall back to the process lock if the file route fails."""
    fd = None
    try:
        path = _gate_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        # flock locks per open file description, so each call's own os.open also
        # serializes threads of this process. msvcrt locks per handle: add _LOCAL.
        if _fcntl is not None:
            _fcntl.flock(fd, _fcntl.LOCK_EX)
            local = None
        elif _msvcrt is not None:
            local = _LOCAL
            local.acquire()
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                _msvcrt.locking(fd, _msvcrt.LK_LOCK, 1)
            except Exception:
                local.release()
                raise
        else:
            raise OSError('no file lock')
        try:
            ns, hu = _read(fd)
            ns, hu, result = update(ns, hu, time.time())
            _write(fd, ns, hu)
            return result
        finally:
            if _fcntl is not None:
                _fcntl.flock(fd, _fcntl.LOCK_UN)
            else:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
                finally:
                    local.release()
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass
            fd = None
        with _LOCAL:
            ns, hu, result = update(_local_state[0], _local_state[1], time.time())
            _local_state[0], _local_state[1] = ns, hu
            return result
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass


_tls = threading.local()
NOTICE_S = 4.0                       # an outside delay this long is worth telling the user
REPEAT_S = 60.0                      # ...and once said, not again for this long
WAIT_PREFIX = "Waiting on NOAA: about "
_note_lock = threading.Lock()
_pending = [0]                       # this process's callers queued for a slot right now
_announced_until = [0.0]
_explained = [False]


def _book():
    """Reserve the next machine-wide slot. -> (seconds until it, True if a hold set it)."""
    gap = 1.0 / _rps()

    def book(ns, hu, now):
        if ns > now + _MAX_AHEAD_S:
            ns = 0.0
        if hu > now + _MAX_AHEAD_S:
            hu = 0.0
        slot = max(now, ns, hu)
        return slot + gap, hu, (slot, hu >= slot > now)

    slot, held = _locked(book)
    return max(0.0, slot - time.time()), held


def _queue_in():
    with _note_lock:
        ahead = _pending[0]
        _pending[0] += 1
    return ahead


def _queue_out():
    with _note_lock:
        _pending[0] = max(0, _pending[0] - 1)


def _notice(wait, ahead, held):
    """Say so when the wait is someone else's doing: more than this process's own
    queue (`ahead` callers before it) explains, or a throttle hold."""
    own = ahead / _rps()
    if wait - own < NOTICE_S:
        return
    now = time.time()
    with _note_lock:
        # A busy stretch is one condition, not one per request: an ensemble that
        # shared the wire for five minutes printed the same line every ten seconds.
        if now < _announced_until[0] + REPEAT_S and not held:
            return
        if held and now + wait <= _announced_until[0]:
            return                   # the hold is already covered by what we said
        _announced_until[0] = now + wait
        first = not _explained[0]
        _explained[0] = True
    why = ("NOAA asked FrostByte to slow down, so every download is paused"
           if held else "other FrostByte jobs are downloading from NOAA too")
    line = f"{WAIT_PREFIX}{wait:.0f} s \u2014 {why}."
    if first:
        line += (" NOAA's NOMADS server allows about 2 requests a second per computer;"
                 " this job carries on by itself.")
    try:
        print(line, file=sys.stderr, flush=True)
    except Exception:
        pass


def wait_seconds(text):
    """The seconds a "Waiting on NOAA" line announces, or None if `text` isn't one.
    For whatever shows a job's output (JobCard) to turn the line into a status."""
    t = (text or '').strip()
    if not t.startswith(WAIT_PREFIX):
        return None
    try:
        return float(t[len(WAIT_PREFIX):].split(None, 1)[0])
    except (IndexError, ValueError):
        return None


def _on_gui_thread():
    return ('PyQt6.QtWidgets' in sys.modules
            and threading.current_thread() is threading.main_thread())


def acquire():
    """Block until this caller may send one NOMADS request. Returns seconds waited.
    Pre-pays this thread's next hooked request, so it isn't charged a second slot."""
    ahead = _queue_in()
    try:
        wait, held = _book()
        _tls.prepaid = True
        if wait > 0 and not _on_gui_thread():
            _notice(wait, ahead, held)
            time.sleep(wait)
            return wait
        return 0.0
    finally:
        _queue_out()


async def acquire_async():
    """acquire() for coroutines: waits with asyncio.sleep, never blocks the loop."""
    import asyncio
    ahead = _queue_in()
    try:
        wait, held = _book()
        if wait > 0:
            _notice(wait, ahead, held)
            await asyncio.sleep(wait)
        return wait
    finally:
        _queue_out()


def hold(seconds):
    """Pause every NOMADS client on the machine for at least `seconds` from now.
    Returns True if this call extended the hold (False: one already covered it)."""
    def extend(ns, hu, now):
        until = now + float(seconds)
        if until <= hu:
            return ns, hu, False
        return ns, until, True

    return _locked(extend)


def held_for():
    """Seconds left on the current machine-wide hold (0 if none)."""
    return _locked(lambda ns, hu, now: (ns, hu, max(0.0, hu - now)))


# ------------------------------- library hooks -----------------------------------------
_HOST = 'nomads.ncep.noaa.gov'


def is_nomads(url):
    from urllib.parse import urlsplit
    try:
        host = urlsplit(str(url)).hostname or ''
    except Exception:
        return False
    return host == _HOST or host.endswith('.' + _HOST)


def _charge():
    """The hooked-request half of acquire(): use a pre-paid slot if there is one."""
    if getattr(_tls, 'prepaid', False):
        _tls.prepaid = False
        return
    acquire()
    _tls.prepaid = False


def _patch_requests(mod):
    cls = mod.Session
    if getattr(cls.request, '_fb_nomads', False):
        return
    orig = cls.request

    def request(self, method, url, *a, **kw):
        if is_nomads(url):
            _charge()
        return orig(self, method, url, *a, **kw)
    request._fb_nomads = True
    cls.request = request


def _patch_urllib(mod):
    cls = mod.OpenerDirector
    if getattr(cls.open, '_fb_nomads', False):
        return
    orig = cls.open

    def open(self, fullurl, *a, **kw):
        if is_nomads(getattr(fullurl, 'full_url', fullurl)):
            _charge()
        return orig(self, fullurl, *a, **kw)
    open._fb_nomads = True
    cls.open = open


def _patch_aiohttp(mod):
    cls = mod.ClientSession
    if getattr(cls._request, '_fb_nomads', False):
        return
    orig = cls._request

    async def _request(self, method, str_or_url, *a, **kw):
        if is_nomads(str_or_url):
            await acquire_async()
        return await orig(self, method, str_or_url, *a, **kw)
    _request._fb_nomads = True
    cls._request = _request


_PATCHES = {'requests.sessions': _patch_requests,
            'urllib.request': _patch_urllib,
            'aiohttp.client': _patch_aiohttp}


def _apply(name):
    try:
        _PATCHES[name](sys.modules[name])
    except Exception as e:           # a library upgrade renamed something: run unpaced
        print(f"[NOMADS] could not pace {name} ({type(e).__name__}: {e})",
              file=sys.stderr)


class _PatchOnImport:
    """Patch a target module right after it first executes, so installing the hooks
    never imports requests/aiohttp into a process that doesn't use them."""

    def find_spec(self, name, path=None, target=None):
        if name not in _PATCHES:
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, 'find_spec'):
                continue
            spec = finder.find_spec(name, path, target)
            if spec is not None:
                break
        else:
            return None
        loader = spec.loader
        if loader is None or not hasattr(loader, 'exec_module'):
            return spec
        orig_exec = loader.exec_module

        class _Loader:
            def create_module(self, spec_):
                return loader.create_module(spec_)

            def exec_module(self, module):
                orig_exec(module)
                _apply(name)

            def __getattr__(self, attr):      # get_source, get_data, ... -> the real loader
                return getattr(loader, attr)
        spec.loader = _Loader()
        return spec


_installed = [False]


def install_hooks():
    """Pace every requests/urllib/aiohttp call to NOMADS in this process. Idempotent."""
    if _installed[0] or os.environ.get('FB_NOMADS_HOOK', '1') == '0':
        return
    _installed[0] = True
    for name in _PATCHES:
        if name in sys.modules:
            _apply(name)
    if not any(isinstance(f, _PatchOnImport) for f in sys.meta_path):
        sys.meta_path.insert(0, _PatchOnImport())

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

A wait long enough to notice prints one plain-English line to stderr (job logs merge
it), so a paused build says why instead of looking hung.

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
NOTICE_S = 8.0                       # a wait this long gets a line in the job log
_noticed = [False]


def _book():
    """Reserve the next machine-wide slot. -> seconds until it (0 if now)."""
    gap = 1.0 / _rps()

    def book(ns, hu, now):
        if ns > now + _MAX_AHEAD_S:
            ns = 0.0
        if hu > now + _MAX_AHEAD_S:
            hu = 0.0
        slot = max(now, ns, hu)
        return slot + gap, hu, slot

    return max(0.0, _locked(book) - time.time())


def _notice(wait):
    if wait >= NOTICE_S and not _noticed[0]:
        _noticed[0] = True
        try:
            print(f"[NOMADS] Waiting {wait:.0f}s for a download slot: NOAA's NOMADS server "
                  f"allows about 2 requests a second per computer, and other FrostByte "
                  f"jobs are downloading too. This job continues on its own.",
                  file=sys.stderr, flush=True)
        except Exception:
            pass


def _on_gui_thread():
    return ('PyQt6.QtWidgets' in sys.modules
            and threading.current_thread() is threading.main_thread())


def acquire():
    """Block until this caller may send one NOMADS request. Returns seconds waited.
    Pre-pays this thread's next hooked request, so it isn't charged a second slot."""
    wait = _book()
    _tls.prepaid = True
    if wait > 0 and not _on_gui_thread():
        _notice(wait)
        time.sleep(wait)
        return wait
    return 0.0


async def acquire_async():
    """acquire() for coroutines: waits with asyncio.sleep, never blocks the loop."""
    import asyncio
    wait = _book()
    if wait > 0:
        _notice(wait)
        await asyncio.sleep(wait)
    return wait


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

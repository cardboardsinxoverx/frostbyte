#!/usr/bin/env python3
"""fb_owned.py — FrostByte's helper processes end with the app that started them.

THE PROBLEM. Some helpers are detached on purpose. The warm render parent
(fb_warm) starts in a session of its own so a finished lane cannot take it
down, and llama-server does the same so a killed job group cannot pull it out
from under a request still using it. Both are then reparented to init. The
app's exit path stops its lanes and kills each lane's process TREE, and a
reparented helper is in no tree the app can walk, so every exit left one
behind: an fb:warm holding ~250 MB for ten more minutes (2026-09-25), a
llama-server holding ~19 GB for hours (2026-09-24), and whatever an app that
crashed or was killed never got the chance to stop.

THE RULE. The app writes its own pid into the environment (claim()) before it
spawns anything. Every process it starts inherits that, and so does
everything THOSE start, however detached they get: the variable rides the
environment, not the process tree. So:

* on exit the app ends every helper that carries its pid (reap());
* on launch it ends every helper whose app is gone (sweep_orphans()) -- the
  crash / SIGKILL / OOM case, where no exit path ran;
* a long-lived helper that can check for itself does (owner_gone()), so
  fb_warm leaves within a second of the app instead of idling out.

Only our own kinds of process are ever touched: an fb:<script>, a Python
interpreter, llama-server or ffmpeg. A file manager or browser the app opened
also inherits the variable, and closing FrostByte must not close those. A
FrostByte app is never a helper, not even a relaunched one that inherited the
old app's pid. Linux only (it reads /proc); elsewhere every call is a no-op.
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
import signal
import time

__all__ = ["ENV", "claim", "owner", "owner_gone", "helpers", "reap",
           "sweep_orphans"]

ENV = "FROSTBYTE_APP_PID"

# Executables that are ours to end, besides a Python interpreter and anything
# fb_sources.name_process has renamed `fb:<script>`.
_OWN_EXES = ("llama-server", "ffmpeg")


def claim():
    """Mark every process started from now on as this app's. Call once, from
    the app's own launch, before anything is spawned. os.environ writes go
    through putenv, so QProcessEnvironment.systemEnvironment() (the lanes)
    sees it as well as subprocess does."""
    os.environ[ENV] = str(os.getpid())


def owner():
    """The app pid this process was started under, or None."""
    try:
        return int(os.environ.get(ENV, ""))
    except ValueError:
        return None


def _read(pid, name):
    try:
        with open("/proc/%d/%s" % (pid, name), "rb") as f:
            return f.read()
    except OSError:
        return None


def _owner_of(pid):
    env = _read(pid, "environ")
    if not env:
        return None
    key = ENV.encode() + b"="
    for item in env.split(b"\0"):
        if item.startswith(key):
            try:
                return int(item[len(key):])
            except ValueError:
                return None
    return None


def _is_app(pid):
    """A FrostByte launcher, dev tree or installed."""
    comm = (_read(pid, "comm") or b"").strip()
    if comm == b"frostbyte":
        return True
    return b"frostbyte_gui" in (_read(pid, "cmdline") or b"")


def _is_ours(pid):
    comm = (_read(pid, "comm") or b"").strip().decode("utf-8", "replace")
    if comm.startswith("fb:"):
        return True
    try:
        exe = os.path.basename(os.readlink("/proc/%d/exe" % pid))
    except OSError:
        argv0 = (_read(pid, "cmdline") or b"").split(b"\0")[0]
        exe = os.path.basename(argv0.decode("utf-8", "replace"))
    exe = exe.replace(" (deleted)", "")
    return exe.startswith("python") or exe in _OWN_EXES


def _alive(pid):
    return os.path.isdir("/proc/%d" % pid)


def owner_gone():
    """True when this process was started by a FrostByte app that has since
    exited. False when it is still up, or when there never was one (a chart
    typed at a shell has no app to outlive)."""
    app = owner()
    if app is None or app == os.getpid():
        return False
    return not (_alive(app) and _is_app(app))


def helpers(app=None, orphans_only=False):
    """Pids of our helper processes: those started under `app`, or under any
    app when it is None; with `orphans_only`, only those whose app is gone."""
    if not os.path.isdir("/proc"):
        return []
    me = os.getpid()
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == me:
            continue
        o = _owner_of(pid)
        if o is None or (app is not None and o != app):
            continue
        if orphans_only and _alive(o) and _is_app(o):
            continue
        if _is_app(pid) or not _is_ours(pid):
            continue
        found.append(pid)
    return found


def _end(pids, grace):
    if not pids:
        return []
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        pids = [p for p in pids if _alive(p) and not _zombie(p)]
        if not pids:
            return []
        time.sleep(0.05)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return pids


def _zombie(pid):
    stat = _read(pid, "stat") or b""
    # "pid (comm) S ...": the state follows the LAST ')' (comm may hold one)
    tail = stat.rsplit(b")", 1)[-1].split()
    return bool(tail) and tail[0] == b"Z"


def reap(grace=2.0):
    """End every helper this app started. Called on the way out, after the
    lanes are stopped. SIGTERM first (fb_warm and llama-server both clean up
    on it), SIGKILL whatever is still there after `grace`. Returns the pids it
    found."""
    pids = helpers(app=os.getpid())
    _end(list(pids), grace)
    return pids


def sweep_orphans(grace=2.0):
    """End helpers left by an app that is gone. Called at launch; safe while
    other FrostByte apps run, whose helpers are left alone."""
    pids = helpers(orphans_only=True)
    _end(list(pids), grace)
    return pids

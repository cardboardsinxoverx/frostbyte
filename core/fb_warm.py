#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""The warm render process: one parent that has imported the engine, and a
forked child per chart.

WHY. A small chart run from a lane is mostly not the chart. Measured on a warm
`sbcape --sector se`, lane conditions, 2026-09-20:

    interpreter + `import weather_maps, sat`   0.99 s
    first chart in the process                 2.38 s   <- 0.89 s of it is the
    second chart in the same process           1.08 s      county paths alone
    third                                      1.15 s

So a cold process spends 3.37 s where a warm one spends 1.10 s, and the
difference is entirely setup: imports, then cartopy projecting 1,275 county
polygons into paths on the first draw. The Charts page's analysis rota renders
~127 of these an hour, each one a brand new Python process paying both again.
COD serves charts it has already rendered; this is the nearest thing to that
setup which still renders on demand.

THE SHAPE. A parent imports the engine ONCE and forks a child per chart. The
child gets warm imports and warm caches for free, and full state isolation for
free -- it exits when the chart is saved, so none of the engine's globals
(EXTENT, ANALYSIS_DT, FORECAST_HOUR, fb_banner's source list, fb_softfail's
ledger) have to be made re-entrant, which is the trap a long-lived renderer
would walk into. `render_hours` and forecast_maps' next-piece prefetch already
fork off a warm parent, so fork-after-import is proven in this engine.

The client is the process the LAUNCHER started. It does not hand the job over
and leave: it stays, holding the lane's pipe, until the chart is done, and
exits with the child's exit code. So every accounting the launcher does --
`proc.kill()` on a re-aim, the watchdogs, the cross-lane budget, `finished` --
is untouched, and `fb_limits.start_lane` needs no change at all. What the
parent owes in return is that the child dies when that client dies, which it
watches for on the socket (see `_reap`).

WHAT IS DELIBERATELY NOT DONE HERE. The parent never renders a chart itself.
It pre-warms the base map's paths (`prewarm`) and nothing else, because a chart
drawn in the parent would leave its sources in fb_banner and its residue in
every global, and every child forked afterwards would inherit that one chart's
leftovers -- the same trap as a blend cache that skips the fetch which signs
the header (MESO_CHART_SPEED.md, review of 2026-09-20).

TURNING IT OFF. `FB_WARM_RENDER=0` in the environment, and it is off under
pytest unless a test asks for it by hand. There is no third state: with no
parent listening, `handoff()` returns and the chart renders where it always
did.

Run the parent by hand with:

    .venv-1/bin/python3 fb_warm.py --serve weather_maps.py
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

import errno
import hashlib
import json
import os
import socket
import struct
import sys

__all__ = ["handoff", "serve", "prewarm", "socket_path", "identity"]

# Bumped when the wire format changes. A parent of another version declines
# rather than misreading a request; the client then renders it itself.
PROTOCOL = 1

# A parent this idle is not being used by a rota, and 700 MB is too much to
# hold on a machine that has had memory incidents. Restarting costs one cold
# chart.
IDLE_EXIT_S = 600.0
# A parent that has served NOTHING was started by a chart typed at a shell, not
# by a rota. It goes sooner.
UNUSED_EXIT_S = 180.0
# How many parents may be alive at once, across every key. One is ~210 MB
# resident after its imports, and the environment signature means a lane that
# differs in a single variable asks for a parent of its own: three of them
# stacked up within a minute the first time this was run against real shells
# (2026-09-20). Past the ceiling a chart simply renders itself, which is what
# it did before any of this existed. `FB_WARM_MAX` overrides.
MAX_PARENTS = 2
# How long the client waits to be told yes or no. The parent answers before it
# forks, so this is milliseconds in practice; the bound is only so a wedged
# parent costs a chart a moment rather than the whole run.
ACCEPT_WAIT_S = 5.0
CONNECT_WAIT_S = 1.0

# Environment variables that cannot change what an import does, so two lanes
# differing only in these share a parent. Everything else is signed (see
# `identity`): under-signing is a wrong chart, over-signing is one extra cold
# render, and only one of those is a bug.
_ENV_IGNORED = frozenset((
    "_", "PWD", "OLDPWD", "SHLVL", "COLUMNS", "LINES", "TERM",
    "FB_WARM_RENDER", "FB_WARM_LOG", "FB_WARM_KEY",
))


def _off():
    return os.environ.get("FB_WARM_RENDER", "").strip().lower() in (
        "0", "off", "no", "false")


def _under_pytest():
    return ("PYTEST_CURRENT_TEST" in os.environ
            or "pytest" in sys.modules)


def _usable():
    """POSIX with fork and unix sockets. Windows has neither; there the
    handoff is simply never attempted and nothing about a chart changes."""
    return (hasattr(os, "fork") and hasattr(socket, "AF_UNIX")
            and hasattr(socket, "CMSG_SPACE"))


def identity(engine, env=None):
    """The key a parent and a client must agree on to be the same thing.

    The interpreter, the engine script, the protocol, and a signature of the
    environment. The environment is in there because modules read it AT IMPORT
    and a forked child cannot undo that: `fb_paths` captures FROSTBYTE_OUTPUT
    and computes OUTPUT_DIR/CACHE_DIR when it loads, and a parent started
    without the lane's output var would file every chart it served into the
    user's real output folder instead of the preview scratch -- exactly the
    failure `fb_limits.start_lane` documents. Signing the environment makes
    that unrepresentable: a client whose environment differs in any way that
    could matter gets its own parent, or starts one.
    """
    env = os.environ if env is None else env
    sig = hashlib.sha1()
    sig.update(b"fbwarm\0")
    sig.update(struct.pack("<I", PROTOCOL))
    sig.update(os.path.realpath(sys.executable).encode("utf-8", "replace"))
    sig.update(b"\0")
    sig.update(os.path.realpath(engine).encode("utf-8", "replace"))
    for k in sorted(k for k in env if k not in _ENV_IGNORED):
        sig.update(b"\0")
        sig.update(str(k).encode("utf-8", "replace"))
        sig.update(b"=")
        sig.update(str(env[k]).encode("utf-8", "replace"))
    return sig.hexdigest()[:16]


def _passed_key():
    """The identity _spawn_parent already computed and handed this process
    via FB_WARM_KEY, or None (unset, or not identity()'s own shape -- 16 hex
    digits -- in which case it is never trusted, only ignored: a malformed
    value here must fall back to computing one, not become a path)."""
    v = os.environ.get("FB_WARM_KEY", "")
    return v if len(v) == 16 and all(c in "0123456789abcdef" for c in v) else None


def _warm_dir():
    import fb_paths
    d = os.path.join(fb_paths.CACHE_DIR, "warm")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


def socket_path(key):
    # Unix socket paths are capped near 108 bytes, which a long cache path on
    # an installed app can reach on its own. The name stays short; if the
    # directory alone is already too long the handoff just never happens.
    return os.path.join(_warm_dir(), "r%s.sock" % key)


def _lock_path(key):
    return os.path.join(_warm_dir(), "r%s.lock" % key)


# ---------------------------------------------------------------------------
# the client: the process the launcher started
# ---------------------------------------------------------------------------

def handoff(engine=None, argv=None, spawn=True):
    """Give this command line to a warm parent and exit with its result.

    Returns -- having done nothing at all -- when there is no parent to take
    it, when the platform has no fork, or when it is switched off. The caller
    then renders the chart itself, which is the path every chart took before
    this file existed. It never raises: a chart is not worth losing to an
    optimization, so every failure here falls back to rendering.
    """
    if _off() or _under_pytest() or not _usable():
        return None
    try:
        engine = os.path.abspath(engine or sys.argv[0])
        argv = list(sys.argv[1:] if argv is None else argv)
        key = identity(engine)
        code = _submit(socket_path(key), engine, argv)
        if code is None:
            if spawn:
                _spawn_parent(engine, key)
            return None
            # ... and the caller renders this one itself, warming nothing but
            # the disk caches the new parent will inherit anyway.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    except SystemExit:
        raise
    except BaseException:                                     # noqa: BLE001
        return None


def _submit(path, engine, argv, fds=(0, 1, 2)):
    """Send the job. The child's exit code, or None if nobody took it.

    `fds` is what the chart will write down; the default is this process's own
    stdin/stdout/stderr, which is the whole point. It is a parameter so a test
    can hand over a pipe and read what the chart said."""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError:
        return None
    try:
        s.settimeout(CONNECT_WAIT_S)
        try:
            s.connect(path)
        except (FileNotFoundError, ConnectionRefusedError, OSError):
            return None                     # nobody listening, or a dead sock
        req = json.dumps({
            "protocol": PROTOCOL,
            "engine": engine,
            "argv": argv,
            "cwd": os.getcwd(),
            "env": dict(os.environ),
            "pid": os.getpid(),
            "nice": _my_nice(),
        }).encode("utf-8")
        # stdin/stdout/stderr go with it. The lane reads its child's MERGED
        # stdout and parses "✅ Saved:", ANIM_RUN, ANIM_FRAME out of it, so the
        # render has to write down THIS process's pipe, not a copy of it and
        # not the parent's. SCM_RIGHTS is what makes the file descriptor in
        # the child the same open file as the one the launcher is reading.
        fds = list(fds)
        s.sendmsg([struct.pack("<I", len(req)), req],
                  [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                    b"".join(struct.pack("i", fd) for fd in fds))])
        s.settimeout(ACCEPT_WAIT_S)
        verdict = _recv_exactly(s, 1)
        if verdict != b"A":
            return None                     # declined: stale, busy, or older
        # From here the chart is the parent's. This process does nothing but
        # hold the lane's pipe open and wait, which is what makes the kill
        # accounting work: the launcher still kills a process that is the
        # lane, and the parent notices this socket close.
        s.settimeout(None)
        head = _recv_exactly(s, 5)
        if not head or head[:1] != b"X":
            # The parent died mid-render. The chart is gone and half of it may
            # be on disk; report a failed run rather than re-rendering into a
            # lane that has moved on.
            return 1
        return struct.unpack("<i", head[1:])[0]
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def _my_nice():
    """This process's scheduling priority, to be passed on to the chart.

    The launcher gives a lane nice 10 after it starts, by pid. The chart is
    forked by the parent, which that renice never reached, so the value has to
    travel with the job."""
    try:
        return os.getpriority(os.PRIO_PROCESS, 0)
    except (AttributeError, OSError):
        return None


def _recv_exactly(sock, n):
    buf = b""
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except (socket.timeout, OSError):
            return b""
        if not chunk:
            return b""
        buf += chunk
    return buf


def _sweep():
    """Count the parents that are alive, and clear up after the ones that are
    not. Returns the live count.

    A parent holds an exclusive lock on its `.lock` file for as long as it
    runs, so the lock is the census: a file this process CAN lock belongs to
    nobody, and its socket -- left behind whenever a parent was killed rather
    than allowed to close, which is every SIGKILL -- is swept with it. Without
    that, a client would go on finding dead sockets and paying a failed
    connection for each.
    """
    import fcntl
    live = 0
    try:
        names = os.listdir(_warm_dir())
    except OSError:
        return 0
    for name in names:
        if not name.endswith(".lock"):
            continue
        lock = os.path.join(_warm_dir(), name)
        try:
            fh = open(lock, "a+b")
        except OSError:
            continue
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            live += 1                     # somebody is holding it: a parent
            fh.close()
            continue
        try:                              # nobody home; take the leavings
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            for stale in (lock, lock[:-5] + ".sock"):
                try:
                    os.unlink(stale)
                except OSError:
                    pass
        finally:
            fh.close()
    return live


def _max_parents():
    try:
        return max(0, int(os.environ.get("FB_WARM_MAX", "").strip()
                          or MAX_PARENTS))
    except ValueError:
        return MAX_PARENTS


def _spawn_parent(engine, key):
    """Start a parent for next time, detached, and do not wait for it.

    Started with THIS process's environment, which is the environment its key
    was computed from -- see `identity`. Nothing of this process's stdio goes
    with it: the parent's own fd 1 and 2 are /dev/null (or a log when
    FB_WARM_LOG is set), so nothing it ever says can land in a lane's pipe and
    be parsed as a chart's output.
    """
    import subprocess
    if _sweep() >= _max_parents():
        return None
    lock = _lock_path(key)
    try:                     # one starter wins; the rest render and move on
        import fcntl
        fh = open(lock, "a+b")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return None      # a parent is already up, or already starting
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()
    except ImportError:
        pass
    log = os.environ.get("FB_WARM_LOG", "").strip()
    if log:
        sink = open(os.path.join(_warm_dir(), "r%s.log" % key), "ab", 0)
    else:
        sink = subprocess.DEVNULL
    try:
        subprocess.Popen(
            [sys.executable, _fb_sources.source("fb_warm"),
             "--serve", engine],
            stdin=subprocess.DEVNULL, stdout=sink, stderr=sink,
            cwd=os.path.dirname(os.path.abspath(engine)),
            start_new_session=True,
            # FB_WARM_KEY: this process already computed `key`; the spawned
            # one binds under it directly instead of recomputing its own
            # (see serve()'s _passed_key() and its comment for why that
            # independent recomputation was the actual bug here).
            env=dict(os.environ, FB_WARM_RENDER="0", FB_WARM_KEY=key))
    except OSError:
        return None
    finally:
        if sink not in (subprocess.DEVNULL,):
            try:
                sink.close()
            except OSError:
                pass
    return True


# ---------------------------------------------------------------------------
# the parent: imports once, forks per chart, and never renders anything itself
# ---------------------------------------------------------------------------

def _engine_stamp(engine_path=None):
    """(path -> mtime_ns, size) for every FrostByte source this process has
    imported.

    Stale code is the failure with no symptom. A parent started before an edit
    -- or before an app update -- would go on serving charts drawn by the OLD
    engine, and the only sign would be that a fix did not take. So the parent
    re-reads this before every job and stands down the moment any of it moved,
    rather than trying to reload anything: a process that has imported 300
    modules cannot honestly reload one of them, and the cheap, correct answer
    is to stop being the parent and let the next chart start a fresh one.
    """
    import fb_paths
    base = os.path.realpath(fb_paths.BASE_DIR)
    stamp = {}
    paths = [engine_path] if engine_path else []
    # The engine script is stamped whatever tree it sits in. Everything else
    # is taken from what has been imported, which is the honest list: the
    # parent holds ~300 modules and any one of them could be the file that
    # was edited.
    for mod in list(sys.modules.values()):
        path = getattr(mod, "__file__", None)
        if path:
            paths.append(path)
    for path in paths:
        try:
            real = os.path.realpath(path)
            st = os.stat(real)
        except OSError:
            continue
        if real not in stamp and (
                real == os.path.realpath(engine_path or "\0")
                or real.startswith(base + os.sep)):
            stamp[real] = (st.st_mtime_ns, st.st_size)
    return stamp


def _stale(stamp):
    """The files that changed since `stamp` was taken, newly missing included."""
    moved = []
    for path, was in stamp.items():
        try:
            st = os.stat(path)
            now = (st.st_mtime_ns, st.st_size)
        except OSError:
            now = None
        if now != was:
            moved.append(path)
    return moved


class _Job(object):
    __slots__ = ("pid", "conn", "sector")

    def __init__(self, pid, conn, sector):
        self.pid, self.conn, self.sector = pid, conn, sector


def serve(engine_path):
    """Be the warm parent for `engine_path` until idle, stale, or killed."""
    import fcntl
    import select
    import time

    engine_path = os.path.abspath(engine_path)
    sys.path.insert(0, os.path.dirname(engine_path))
    name = os.path.splitext(os.path.basename(engine_path))[0]
    # Look like the engine BEFORE importing it, because the engine reads what
    # the running script is called while it loads: `weather_maps.OUTPUT_DIR`
    # is `fb_paths.output_dir(create=False)` at module level, and that names
    # the folder from `__main__.__file__`. Left as fb_warm, every chart the
    # parent served was filed under output/fb_warm/ instead of
    # output/weather_maps/ -- it rendered, it was correct, it was in the wrong
    # place, and only an end-to-end run showed it (2026-09-20). Setting it
    # here fixes it for every import-time constant at once; a child inherits
    # the corrected value.
    sys.argv = [engine_path]
    try:
        sys.modules["__main__"].__file__ = engine_path
    except Exception:                                         # noqa: BLE001
        pass
    engine = __import__(name)          # imported as a MODULE: `__name__` is not
                                       # "__main__", so the engine's own handoff
                                       # hook and its main() both stay asleep.
    stamp = _engine_stamp(engine_path)
    # The caller (handoff() -> _spawn_parent()) already computed this from
    # ITS OWN process's environment and is about to poll for a listener at
    # exactly that path; recomputing it here independently needs THIS fresh
    # interpreter's os.environ to agree with theirs in every hashed variable
    # (identity()'s docstring), which turned out not to be a safe bet -- a
    # real CI runner reproduced the two disagreeing, every time, though nothing
    # here looked machine-specific. _spawn_parent hands it over via
    # FB_WARM_KEY so this never has to be recomputed at all; a manual `fb_warm
    # --serve <engine>` (this file's own docstring) has no caller to be
    # handed one by, so that path is kept as the fallback.
    key = _passed_key() or identity(engine_path)
    lock, path = _lock_path(key), socket_path(key)

    fh = open(lock, "a+b")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0                       # another parent has this key; stand down
    try:
        os.unlink(path)                # ours now: clear whatever died holding it
    except OSError:
        pass
    try:                               # who to look for in `ps`, and in a test
        fh.seek(0)
        fh.truncate()
        fh.write(("%d\n" % os.getpid()).encode("ascii"))
        fh.flush()
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(16)
    os.chmod(path, 0o600)
    _log("parent up: %s (pid %d)" % (path, os.getpid()))

    jobs, started, born, last = {}, 0, time.time(), time.time()
    draining = False
    try:
        while True:
            timeout = 0.02 if jobs else 1.0
            watch = [c.conn for c in jobs.values()] + [srv]
            try:
                readable, _, _ = select.select(watch, [], [], timeout)
            except (OSError, select.error) as e:
                if getattr(e, "errno", None) == errno.EINTR:
                    continue
                raise
            if srv in readable:
                moved = [] if draining else _stale(stamp)
                if moved:
                    # Stop taking work and stop being findable, but stay up
                    # until the charts already forked are saved: their code is
                    # the code they were forked with, and killing them would
                    # lose renders the rota has already been told are running.
                    _log("engine changed (%s); draining" %
                         os.path.basename(moved[0]))
                    draining = True
                    _unpublish(path)
                    _take(srv, engine, engine_path, jobs, stamp, decline=True)
                else:
                    job = _take(srv, engine, engine_path, jobs, stamp,
                                decline=draining)
                    if job is not None:
                        jobs[job.pid] = job
                        started += 1
                        last = time.time()
                        # The chart is already rendering; this is for the ones
                        # behind it. Bounded to about a second (see prewarm),
                        # because the next request waits on this loop.
                        prewarm(engine, job.sector)
            for conn in readable:
                if conn is srv:
                    continue
                # A client only ever writes once. Anything readable on it now
                # is its end going away -- the launcher killed the lane (a
                # re-aim, a watchdog, the app closing). The chart it asked for
                # is nobody's: kill it before it renders into a file the
                # reader has moved on from, and before it holds a lane budget
                # slot nobody is counting.
                for pid, job in list(jobs.items()):
                    if job.conn is conn:
                        _log("client for pid %d went away; killing it" % pid)
                        _kill(pid)
            for pid, code in _collect(jobs):
                job = jobs.pop(pid, None)
                if job is not None:
                    _finish(job, code)
                last = time.time()
            if draining and not jobs:
                return 0
            # Started under a FrostByte app that has since exited: nobody is
            # left to send charts, and nothing else will end this process
            # (it is in its own session, reparented to init). Go now rather
            # than idle out. Charts in flight belonged to that app's lanes.
            if _app_gone():
                _log("the app that started this is gone; going")
                return 0
            if not jobs:
                idle = time.time() - last
                if idle > IDLE_EXIT_S or (
                        not started and time.time() - born > UNUSED_EXIT_S):
                    _log("idle %.0fs after %d charts; going" % (idle, started))
                    return 0
    finally:
        _unpublish(path)
        for pid in list(jobs):
            _kill(pid)
        try:
            srv.close()
        except OSError:
            pass
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()
        except OSError:
            pass


def _app_gone():
    try:
        import fb_owned
        return fb_owned.owner_gone()
    except Exception:                                         # noqa: BLE001
        return False


def _unpublish(path):
    """Take the socket out of the filesystem so no new client finds us."""
    try:
        os.unlink(path)
    except OSError:
        pass


def _kill(pid):
    import signal
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _collect(jobs):
    """(pid, exit code) for every child that has finished."""
    done = []
    while jobs:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if not pid:
            break
        if os.WIFEXITED(status):
            code = os.WEXITSTATUS(status)
        elif os.WIFSIGNALED(status):
            code = -os.WTERMSIG(status)
        else:
            code = 1
        done.append((pid, code))
    return done


def _finish(job, code):
    try:
        job.conn.sendall(b"X" + struct.pack("<i", int(code)))
    except OSError:
        pass
    try:
        job.conn.close()
    except OSError:
        pass


def _take(srv, engine, engine_path, jobs, stamp, decline=False):
    """Accept one job, answer yes or no, and fork the chart. The `_Job`, or
    None when the request was declined or malformed.

    `decline` says no to whatever comes in, which is how a draining parent
    answers a client that had already connected: telling it no at once costs
    that chart nothing, where letting it time out would cost it the wait."""
    try:
        conn, _ = srv.accept()
    except OSError:
        return None
    fds, job = [], None
    try:
        conn.settimeout(ACCEPT_WAIT_S)
        req, fds = _read_request(conn)
        if decline or req is None or req.get("protocol") != PROTOCOL or (
                os.path.realpath(req.get("engine") or "")
                != os.path.realpath(engine_path)):
            conn.sendall(b"N")
            return None
        conn.sendall(b"A")
        conn.settimeout(None)
        sector = _sector_of(req.get("argv") or [])
        sys.stdout.flush()
        sys.stderr.flush()
        pid = os.fork()
        if pid == 0:
            _be_the_chart(engine, engine_path, req, fds, conn, srv, jobs)
            os._exit(70)                       # _be_the_chart never returns
        job = _Job(pid, conn, sector)
        return job
    except OSError:
        return None
    finally:
        if job is None:
            # Declined, or it fell over. The connection is ours to close --
            # only a job that was handed over keeps it, to be answered on and
            # watched for the client going away.
            try:
                conn.close()
            except OSError:
                pass
        # The parent hands the lane's pipe to the child and keeps no copy: a
        # descriptor held here would keep the launcher's pipe open after the
        # chart was done, and a lane that never sees end-of-file is a lane the
        # rota waits on forever.
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass


def _read_request(conn):
    """The JSON request and the three descriptors that came with it."""
    space = socket.CMSG_SPACE(3 * struct.calcsize("i"))
    data, ancdata, _flags, _addr = conn.recvmsg(4, space)
    if len(data) < 4:
        return None, []
    fds = []
    import array
    for level, ctype, cdata in ancdata:
        if level == socket.SOL_SOCKET and ctype == socket.SCM_RIGHTS:
            arr = array.array("i")
            arr.frombytes(cdata[:len(cdata) - (len(cdata) % arr.itemsize)])
            fds.extend(arr)
    n = struct.unpack("<I", data)[0]
    if n > 4 * 1024 * 1024:
        return None, fds
    body = _recv_exactly(conn, n)
    if len(body) != n:
        return None, fds
    try:
        return json.loads(body.decode("utf-8")), fds
    except ValueError:
        return None, fds


def _be_the_chart(engine, engine_path, req, fds, conn, srv, jobs):
    """The child. Becomes the render the client asked for; never returns."""
    code = 1
    try:
        # Everything that belongs to somebody else goes first: the listening
        # socket, and every OTHER client's connection and pipe. A chart still
        # holding another lane's stdout would keep that lane looking alive
        # long after it had finished.
        try:
            srv.close()
        except OSError:
            pass
        for job in list(jobs.values()):
            try:
                job.conn.close()
            except OSError:
                pass
        for i, fd in enumerate(fds[:3]):
            if fd != i:
                os.dup2(fd, i)
        for fd in fds:
            if fd > 2:
                try:
                    os.close(fd)
                except OSError:
                    pass
        _become_stdio()
        # Show as the engine it now is, not as the parent it forked from.
        _fb_sources.name_process(
            os.path.splitext(os.path.basename(engine_path))[0])
        try:
            conn.close()
        except OSError:
            pass
        # A chart is killed by killing the lane, and the lane is the client.
        # This covers the other direction: if the PARENT dies, the chart it
        # forked goes with it instead of rendering on, reparented to init,
        # outside every budget. Same helper the frame pool uses.
        try:
            engine._frame_worker_dies_with(os.getppid())
        except Exception:                                     # noqa: BLE001
            pass
        os.environ.clear()
        os.environ.update(req.get("env") or {})
        try:
            os.chdir(req.get("cwd") or os.getcwd())
        except OSError:
            pass
        # `fb_limits.start_lane` renices the lane BY PID once it is up, which
        # reaches the client and nothing forked over here. Rather than assume
        # the lane value, take the priority the launcher actually gave this
        # job's client, so a chart costs the desktop exactly what it did
        # before.
        nice = req.get("nice")
        if nice is not None and hasattr(os, "setpriority"):
            try:
                os.setpriority(os.PRIO_PROCESS, 0, int(nice))
            except (OSError, ValueError):
                pass
        argv = list(req.get("argv") or [])
        sys.argv = [engine_path] + argv
        # The parent already set this before importing (see `serve`), which is
        # what makes the import-time constants right. Setting it again costs
        # nothing and keeps the child correct if it is ever forked from a
        # parent that did not.
        try:
            sys.modules["__main__"].__file__ = engine_path
        except Exception:                                     # noqa: BLE001
            pass
        code = engine.main(argv)
        # A chart says how it went by exiting, not by returning; most return
        # None. Anything that is not a number means it got to the end without
        # raising, which is a chart that rendered -- reading it as a failure
        # would make the rota discard work it had just done.
        try:
            code = 0 if code is None else int(code)
        except (TypeError, ValueError):
            code = 0
    except SystemExit as e:
        code = 0 if e.code is None else (
            e.code if isinstance(e.code, int) else 1)
    except BaseException:                                     # noqa: BLE001
        import traceback
        traceback.print_exc()
        code = 1
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:                                     # noqa: BLE001
            pass
        os._exit(code)


def _become_stdio():
    """Point `sys.stdout` / `sys.stderr` at descriptors 1 and 2.

    The dup2 above is not enough on its own. `print` writes to the PYTHON
    OBJECT `sys.stdout`, and that object is only the same thing as descriptor
    1 while nobody has replaced it -- a parent started under a harness that
    captures output has a sys.stdout backed by something else entirely, and
    every line a chart printed would go there instead of down the lane's pipe.
    Rebinding here makes the chart's output follow the descriptors it was
    handed however the parent was started.

    Buffering is left to match what a fresh process would do on the same kind
    of file, which for a lane is a pipe: block-buffered out, line-buffered
    err. The engine flushes its own status lines (`print(..., flush=True)`),
    which is what the rota's parser reads.
    """
    import io
    for fd, name, line_buffered in ((1, "stdout", False), (2, "stderr", True)):
        try:
            was = getattr(sys, name, None)
            raw = io.FileIO(fd, "w", closefd=False)
            buf = io.BufferedWriter(raw)
            new = io.TextIOWrapper(buf, encoding="utf-8", errors="replace",
                                   line_buffering=line_buffered,
                                   write_through=line_buffered)
            setattr(sys, name, new)
            setattr(sys, "__%s__" % name, new)
            # logging was configured when the ENGINE was imported, in the
            # parent, and its handler is holding whatever sys.stderr was then.
            # Anything still pointing at the old object would log into the
            # parent rather than into the lane's log.
            import logging
            for h in list(logging.root.handlers):
                if getattr(h, "stream", None) is was:
                    h.stream = new
        except Exception:                                     # noqa: BLE001
            pass


def _sector_of(argv):
    for i, a in enumerate(argv):
        if a == "--sector" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--sector="):
            return a.split("=", 1)[1]
    return None


def _log(msg):
    if os.environ.get("FB_WARM_LOG", "").strip():
        sys.stderr.write("fb_warm: %s\n" % msg)
        sys.stderr.flush()


# ---------------------------------------------------------------------------
# pre-warming the base map
# ---------------------------------------------------------------------------
#
# Imports are only half of what a cold chart pays. The other half is the FIRST
# draw: cartopy reading the kept county and state shapes off disk and
# projecting 1,275 polygons into paths. On `sbcape --sector se` that is 0.89 s
# of the first chart in a process and 0.12 s of every one after it, because
# the projected paths are cached against the IDENTITY of the geometry objects
# and fb_geoclip hands back the same objects every time.
#
# A child forked from a parent that has only imported still pays it. So the
# parent draws the base map -- and nothing else -- once per sector, into a
# throwaway figure it immediately closes. What that fills is caches, all of
# them pure: weather_maps._COUNTY_FEATURES, fb_geoclip._FEATURES and each
# KeptFeature._memo, cartopy's geometry-to-path cache, matplotlib's fonts.
#
# What it must NOT leave behind is chart state, which is why `_SNAPSHOT` is
# explicit and `test_warm_render` compares the engine's whole module namespace
# across a pre-warm. Terrain is switched off for it: the shading is fetched
# per extent and would put an unbounded download inside the accept loop, and
# the parent has to be back for the next request in about a second.

_WARMED = []
# Dropping a sector from this list does not give the memory back -- the county
# geometry is held by fb_geoclip's memo and cartopy's path cache, not by us --
# so a low cap would only buy re-warming the same sector again. What actually
# bounds the parent is that `_extent_for` answers for SPC's eleven sectors and
# full CONUS and nothing else: measured 2026-09-20, 206 MB imported, 247 MB
# with five sectors warm, about 8 MB a sector after that.
_WARM_KEEP = 16

# (module name, attribute) for every piece of state a base-map draw could
# reach. Lists and dicts are copied, so a restore puts back the container's
# CONTENTS as well as the name.
_SNAPSHOT = (
    ("weather_maps", "_PENDING_GEO"),
    ("weather_maps", "EXTENT"),
    ("weather_maps", "SECTOR_KEY"),
    ("weather_maps", "SECTOR_LABEL"),
    ("weather_maps", "DRAW_TERRAIN"),
    ("fb_softfail", "_TOTALS"),
    ("fb_banner", "_SOURCES"),
    ("fb_banner", "_SOURCE_USES"),
    ("fb_banner", "_STAMP"),
    ("fb_banner", "LAST_BOTTOM"),
    ("fb_banner", "_TWIN_BUF"),
)


def _snapshot():
    out = []
    for mod_name, attr in _SNAPSHOT:
        mod = sys.modules.get(mod_name)
        if mod is None or not hasattr(mod, attr):
            continue
        val = getattr(mod, attr)
        if isinstance(val, list):
            val = list(val)
        elif isinstance(val, dict):
            val = dict(val)
        out.append((mod, attr, val))
    return out


def _restore(snap):
    for mod, attr, val in snap:
        try:
            cur = getattr(mod, attr, None)
            if isinstance(cur, list) and isinstance(val, list):
                cur[:] = val           # adapters bind to the list, not the name
            elif isinstance(cur, dict) and isinstance(val, dict):
                cur.clear()
                cur.update(val)
            else:
                setattr(mod, attr, val)
        except Exception:                                     # noqa: BLE001
            pass


def _extent_for(engine, sector):
    """The lon/lat box a job will draw, or None when it is not one we warm."""
    try:
        if sector:
            entry = engine.SPC_SECTORS.get(str(sector).strip().lower())
            return list(entry[1]) if entry else None
        return list(engine._DEFAULT_EXTENT)
    except Exception:                                         # noqa: BLE001
        return None


def prewarm(engine, sector):
    """Draw the base map for `sector` into a throwaway figure. True if it ran.

    Called in the parent AFTER the child for that job is already forked and
    rendering, so the chart that paid for the miss does not also wait for the
    warming; it is the charts behind it that collect.
    """
    extent = _extent_for(engine, sector)
    if extent is None:
        return False
    tag = tuple(round(float(v), 3) for v in extent)
    if tag in _WARMED:
        return False
    snap = _snapshot()
    ok = False
    try:
        import cartopy.crs as ccrs
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        engine.DRAW_TERRAIN = False
        fig = plt.figure(figsize=(6, 4), dpi=72)
        try:
            ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
            ax.set_extent(extent, crs=ccrs.PlateCarree())
            engine._draw_geo_features(ax)
            fig.canvas.draw()
            ok = True
        finally:
            plt.close(fig)
    except Exception as e:                                    # noqa: BLE001
        _log("pre-warm of %s skipped (%s)" % (sector or "conus", e))
    finally:
        _restore(snap)
    if ok:
        _WARMED.append(tag)
        while len(_WARMED) > _WARM_KEEP:
            _WARMED.pop(0)
    return ok


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] != "--serve" or len(argv) < 2:
        sys.stderr.write(__doc__.strip().splitlines()[-1] + "\n")
        return 2
    if not _usable():
        return 2
    try:
        return serve(argv[1]) or 0
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())

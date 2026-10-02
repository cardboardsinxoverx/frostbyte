"""Kernel-enforced resource ceilings for FrostByte jobs (cgroup v2, via
`systemd-run --user --scope`).

Wrapping a render command in a transient scope caps the WHOLE job tree -- the
parent script PLUS every frame-pool worker it spawns share one cgroup -- at a
hard MemoryMax. cgroup memory accounting is RSS + page cache and the kernel
RECLAIMS clean page cache before it ever OOM-kills, so (unlike RLIMIT_AS, which
counts virtual address space and spuriously kills numpy/cartopy mmap arenas)
this bounds real memory without breaking scientific code. If a job's total
footprint blows the cap, the kernel OOM-kills a process INSIDE the scope -- a
frame worker, whose death drops sat.py to its existing sequential fallback --
instead of the OOM killer picking off the desktop, the GUI, or another job.

MemoryHigh adds a soft throttle: the kernel starts aggressively reclaiming (and
stalling the cgroup) as it approaches MemoryHigh, usually heading off the hard
kill entirely. CPUQuota caps aggregate CPU so a fan-out can't peg every core.

Degrades to a NO-OP (returns the bare command) whenever a scope can't be
launched -- systemd-run missing, or no user D-Bus session (a cron shell without
XDG_RUNTIME_DIR / DBUS_SESSION_BUS_ADDRESS; see the cron-env gotcha) -- so
callers may wrap unconditionally. Set FROSTBYTE_NO_CGROUP=1 to force-disable.

Kill semantics are preserved: `--scope` runs the payload as a direct child of
systemd-run (no setsid), so a caller that Popens this with start_new_session=True
still has pgid==systemd-run.pid and os.killpg() reaches systemd-run, the payload,
and its pool workers. The emptied scope is then auto-collected (--collect).

A SCOPE IS A SIBLING, NOT A CHILD. A user scope lands in app.slice next to the
scope of whoever asked for it, never inside it. So when FrostByte itself was
started under a cap -- the capped proof launch, `systemd-run --user --scope
-p MemoryMax=8G ... frostbyte_gui.py` -- a wrapped render used to leave that
cap for a fresh scope sized at 82% of RAM, and a proof run that clicked
Generate could still take the machine down. wrap_command therefore leaves the
command bare whenever an enclosing cgroup already caps memory at or below what
the scope would: the render stays in the caller's cgroup and inside its cap.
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
import shutil
import subprocess
import functools
import logging


def _total_ram_gb():
    try:
        import psutil
        return psutil.virtual_memory().total / 2 ** 30
    except Exception:
        try:
            return os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2 ** 30
        except Exception:
            return 8.0


def _avail_ram_gb():
    """What the kernel says it could give out right now, or None."""
    try:
        import psutil
        return psutil.virtual_memory().available / 2 ** 30
    except Exception:
        return None


def _cores():
    return os.cpu_count() or 4


# What a lane leaves for everything else when it is sized off free memory:
# the desktop, the app's own growth, the next lane's start.
LANE_HEADROOM_GB = float(os.environ.get("FROSTBYTE_LANE_HEADROOM_GB", "2"))


@functools.lru_cache(maxsize=1)
def why_no_scopes():
    """'' when a `--user --scope` can actually be launched right now, else the
    plain-English reason it cannot. Cached: the probe runs a real (empty)
    scope, which is cheap but not free. fb_platform's capability line reads
    this, so a diagnostic says the same thing the renders experienced."""
    if os.environ.get("FROSTBYTE_NO_CGROUP"):
        return "FROSTBYTE_NO_CGROUP is set, so jobs run without a memory or CPU ceiling."
    if not shutil.which("systemd-run"):
        return ("systemd-run isn't available, so jobs run without a memory or "
                "CPU ceiling.")
    # user scopes talk to the per-user systemd over the session bus; a bare cron
    # shell usually has neither of these set and the probe below would hang/fail.
    if not (os.environ.get("XDG_RUNTIME_DIR") or
            os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        return ("There is no user D-Bus session here (XDG_RUNTIME_DIR and "
                "DBUS_SESSION_BUS_ADDRESS are unset, as in a cron shell), so "
                "jobs run without a memory or CPU ceiling.")
    try:
        r = subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet", "--collect", "/bin/true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        if r.returncode == 0:
            return ""
        why = "it exited %d" % r.returncode
    except Exception as e:                                   # noqa: BLE001
        why = "it could not run (%s)" % e
    return ("A test `systemd-run --user --scope` failed (%s) -- usually no "
            "per-user systemd instance, as in a container or WSL -- so jobs "
            "run without a memory or CPU ceiling." % why)


def scopes_available():
    """True iff a `--user --scope` can actually be launched right now."""
    return not why_no_scopes()


def _parse_bytes(spec):
    """'37.7G' / '2048M' / '2147483648' -> bytes; None for 'infinity' or junk."""
    try:
        text = str(spec).strip().upper()
        if not text or text in ("INFINITY", "MAX"):
            return None
        scale = {"K": 2 ** 10, "M": 2 ** 20, "G": 2 ** 30, "T": 2 ** 40}.get(text[-1])
        if scale:
            return int(float(text[:-1]) * scale)
        return int(float(text))
    except (TypeError, ValueError):
        return None


def enclosing_memory_max(proc_cgroup="/proc/self/cgroup", root="/sys/fs/cgroup"):
    """The tightest memory.max, in bytes, over this process's cgroup (v2) and
    every cgroup above it; None when nothing above us caps memory or cgroup v2
    is not a thing here (Windows, macOS, a v1-only host)."""
    try:
        with open(proc_cgroup, encoding="utf-8") as fh:
            rel = next((ln[3:].strip() for ln in fh if ln.startswith("0::")), None)
    except OSError:
        return None
    if not rel:
        return None
    tightest = None
    path = rel
    while True:
        try:
            with open(os.path.join(root, path.lstrip("/"), "memory.max"),
                      encoding="utf-8") as fh:
                raw = fh.read().strip()
            if raw != "max":
                tightest = int(raw) if tightest is None else min(tightest, int(raw))
        except (OSError, ValueError):
            pass            # the root cgroup has no memory.max; nor does v1
        if path in ("/", ""):
            break
        path = os.path.dirname(path)
    return tightest


def default_limits(profile="default"):
    """Sensible ceilings derived from the box.

    `profile` is accepted from the callers that tell an animation from a single
    chart ("anim" / "default"), and today both get the same ceilings: the CPU
    quota below is the utilization contract for every render, and the memory
    cap is a whole-machine guard either way.

    MemorySwapMax=0 is deliberate and load-bearing: with swap enabled, MemoryMax
    alone is escapable (a runaway just spills to swap and thrashes the box), and
    MemoryHigh's throttle can *livelock* a job whose growth is anonymous memory
    (numpy RGBA canvases / interp grids -- most of FrostByte's footprint -- with
    nothing reclaimable). Empirically, MemoryMax + MemorySwapMax=0 is the combo
    that gives a prompt, clean in-cgroup OOM-kill (measured ~0.1 s) so the job's
    existing sequential fallback / death-recovery kicks in and the desktop lives.
    MemoryHigh is intentionally omitted from the defaults for that reason (pass
    it via `limits=` only where the footprint is known to be page-cache heavy)."""
    ram = _total_ram_gb()
    cores = _cores()
    mem_max = max(3.0, ram * 0.82)               # hard backstop ~82% of RAM
    # ...and no more than the box can actually give right now. 82% of RAM
    # is no guard when other holders already have most of it: on 2026-10-02
    # a 5 GB globe lane tipped a 46 GB box whose model server, system
    # monitor and stale sessions held ~30 GB, and the OOM killer took the
    # desktop apart instead. Sized off free memory at launch, a lane that
    # outgrows what was there dies inside its own scope.
    avail = _avail_ram_gb()
    if avail is not None:
        mem_max = max(3.0, min(mem_max, avail - LANE_HEADROOM_GB))
    # ~75% of the box (900% on 12 cores). This is the utilization CONTRACT for
    # renders: sat.py's animation pool fans out wide enough to fill it (its
    # small-region fan-out may briefly want one core per frame) and this quota
    # is what actually holds the aggregate at ~75% so the desktop keeps 3 cores.
    cpu_pct = max(100, round(cores * 75))
    return {
        "MemoryMax": f"{mem_max:.1f}G",
        "MemorySwapMax": "0",
        "CPUQuota": f"{cpu_pct}%",
    }


def wrap_command(cmd, profile="default", limits=None, name=None):
    """Return `cmd` (an argv list) prefixed with a resource-capped systemd-run
    scope, or `cmd` unchanged if scopes aren't available. `limits` overrides
    individual properties (e.g. {"MemoryMax": "20G"}).

    Also unchanged when this process already runs under a memory cap at least
    as tight as the scope's: a new scope would be a SIBLING of ours and escape
    that cap (see the module docstring), while a bare child stays inside it."""
    cmd = list(cmd)
    if not scopes_available():
        return cmd
    lim = default_limits(profile)
    if limits:
        lim.update(limits)
    enclosing = enclosing_memory_max()
    wanted = _parse_bytes(lim.get("MemoryMax"))
    if enclosing is not None and (wanted is None or enclosing <= wanted):
        logging.debug("fb_limits: already capped at %.1f GB; the job stays in "
                      "this cgroup rather than a sibling scope", enclosing / 2 ** 30)
        return cmd
    argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
    if name:
        argv += ["--unit", name]
    for k, v in lim.items():
        argv += ["-p", f"{k}={v}"]
    argv += ["--"]
    logging.debug("fb_limits: wrapping in scope %s", lim)
    return argv + cmd


# ---------------------------------------------------------------------------
# Thread ceilings for child processes.
#
# The lesson this section generalizes was learned twice already, inside two
# products that fan out on their own (sat._pin_worker_blas_threads and
# forecast_maps' `--jobs` pool): a fresh Python that imports numpy starts an
# OpenBLAS pool of ONE THREAD PER CORE -- 12 on this box -- whether or not it
# ever does a matrix multiply worth threading. FrostByte's renders are
# griddata / cartopy / network bound, not BLAS bound, so those 11 extra threads
# buy nothing; they spin-wait, and when several children run at once the box
# ends up with children * 12 runnable threads fighting over 12 cores.
#
# The GUI's background lanes never got the lesson. Each lane is independently
# allowed one child, and there are a dozen lanes, so a busy app can hold five
# or six renders at once -- ~70 threads -- which is what pegs every core while
# the useful work sits waiting on NOMADS.
#
# Measured on one `fb_meso_global.py mslp` build: 110.6 s of CPU unpinned
# against 89.6 s pinned, for the same product. The work does not get slower;
# the box stops burning a fifth of its CPU on contention.
#
# setdefault, not assignment: an explicit override in the environment (or a
# product that has already pinned itself) wins.
# ---------------------------------------------------------------------------

_THREAD_VARS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")

# Background renders run at background priority so a fan-out never costs the
# desktop its responsiveness. Same value ChartJob has always used.
LANE_NICE = 10


# Variables a spawned render must never inherit. FB_STRICT_LAYERS makes a
# product exit 1 when it loses a layer (see fb_softfail), which is for a proof
# run typed at a shell. The GUI and the batch runner read exit 1 as "Failed."
# and discard the chart the run did write, so a shell that exported it and
# then launched the app must not hand it on.
_NOT_INHERITED = ("FB_STRICT_LAYERS",)


def child_env(base=None, threads=1):
    """`base` (default: this process's environment) with the BLAS/OpenMP thread
    ceilings pinned to `threads`. Returns a plain dict, ready for Popen(env=)."""
    env = dict(os.environ if base is None else base)
    for var in _THREAD_VARS:
        env.setdefault(var, str(threads))
    for var in _NOT_INHERITED:
        env.pop(var, None)
    return env


def qt_environment(threads=1):
    """The same ceilings as a QProcessEnvironment, for a QProcess lane."""
    from PyQt6.QtCore import QProcessEnvironment
    qenv = QProcessEnvironment.systemEnvironment()
    for var in _THREAD_VARS:
        if not qenv.contains(var):
            qenv.insert(var, str(threads))
    for var in _NOT_INHERITED:
        qenv.remove(var)
    return qenv


_SAID = set()


def _say_once(key, msg, *args):
    """A platform gap is worth one line in the log, not one per lane."""
    if key not in _SAID:
        _SAID.add(key)
        logging.info(msg, *args)


def renice(pid, value=LANE_NICE):
    """Drop `pid` to background priority. Returns True if that happened.

    POSIX has nice. Windows has none -- os.setpriority does not exist there,
    and swallowing that AttributeError left every lane on the .exe at normal
    priority, competing with the GUI thread on the laptops most users have.
    There the value maps onto a priority class through psutil (already a
    dependency): BELOW_NORMAL for an ordinary lane, IDLE from 15 up."""
    try:
        pid, value = int(pid), int(value)
    except (ValueError, TypeError):
        return False
    setpriority = getattr(os, "setpriority", None)
    if setpriority is not None:
        try:
            setpriority(os.PRIO_PROCESS, pid, value)
            return True
        except (AttributeError, OSError):
            return False          # the child already exited, or not permitted
    try:
        import psutil
        if value >= 15:
            cls = psutil.IDLE_PRIORITY_CLASS
        elif value > 0:
            cls = psutil.BELOW_NORMAL_PRIORITY_CLASS
        else:
            cls = psutil.NORMAL_PRIORITY_CLASS
    except (ImportError, AttributeError):
        _say_once("renice", "fb_limits: no way to lower a process's priority on "
                  "this platform; background jobs run at normal priority")
        return False
    try:
        psutil.Process(pid).nice(cls)
        return True
    except Exception:                                        # noqa: BLE001
        return False              # the child already exited, or access denied


def start_lane(proc, program, arguments=None, threads=1, nice=LANE_NICE,
               env=None):
    """Start a background QProcess lane under FrostByte's resource ceilings.

    Does what every lane used to do by hand (`proc.start(program, args)`) plus
    the things none of them did: pins the child's BLAS/OpenMP pools so one
    lane means roughly one core, drops the child to background priority (a
    priority class on Windows), and turns a failed start into a `finished`
    (see _finish_on_failed_start).

    The renice rides on the `started` signal rather than a waitForStarted():
    QProcess.start() is asynchronous and the pid isn't known until the child is
    up, and blocking the GUI thread to learn it would trade one stall for
    another. The child spends a few milliseconds at normal priority; nothing
    that matters happens in them.

    Every ceiling is applied defensively and independently. The one thing this
    function owes its caller is the start(): a lane that cannot be pinned still
    has to run, and the GUI's tests hand it stand-in process objects that
    implement start() and nothing else.

    `env` is extra variables for the child, merged OVER the thread ceilings.
    A lane needs it whenever the thing it spawns has to be told where to write:
    the GUI's ScriptRunner sets FROSTBYTE_OUTPUT to route a run into the
    preview scratch, and a rota that skips it silently files what nobody asked
    for into the user's real output folder. Setting the environment is what
    start() does here, so it could not be done by the caller afterwards."""
    try:
        qenv = qt_environment(threads)
        for k, v in (env or {}).items():
            qenv.insert(str(k), str(v))
        proc.setProcessEnvironment(qenv)
    except Exception:            # not a QProcess, or Qt isn't importable here
        logging.debug("fb_limits: no thread ceiling on this lane", exc_info=True)
    if nice is not None:
        try:
            # Qt6 has no setChildProcessModifier in PyQt, so this is post-spawn.
            proc.started.connect(lambda p=proc, n=nice: renice(p.processId(), n))
        except Exception:
            logging.debug("fb_limits: no renice on this lane", exc_info=True)
    _finish_on_failed_start(proc, program)
    proc.start(program, list(arguments or []))
    try:
        _LANES.add(proc)          # for the cross-lane budget; see may_start_lane
    except TypeError:
        pass                      # a stand-in that can't be weak-referenced
    return proc


def _finish_on_failed_start(proc, program):
    """Make a lane that never starts still deliver `finished`.

    A QProcess that fails to START (the interpreter gone mid-upgrade, a spawn
    refused under memory or fd pressure, an antivirus lock on Windows) emits
    errorOccurred(FailedToStart) and never `finished`. Every rota holds its
    child in an attribute that only its finished handler clears, so one
    failed start wedged that rota for the session: each later tick said a
    build was already running, and the watchdogs' kill() on a process that
    is not running emits nothing. Here the failure is logged and `finished`
    is emitted by hand (-1, CrashExit), so the rota books its ordinary failed
    run and its cooldown.

    A caller that connected errorOccurred itself before starting the lane
    (the Space panel does) already handles this; it gets the log line and no
    second completion."""
    try:
        import weakref
        from PyQt6.QtCore import QProcess, QTimer
        handled = proc.receivers(proc.errorOccurred) > 0
        ref = weakref.ref(proc)
    except Exception:
        return                    # not a QProcess: a test's stand-in

    def _on_error(err):
        if err != QProcess.ProcessError.FailedToStart:
            return                # Crashed and the rest are followed by finished
        p = ref()
        try:
            detail = p.errorString() if p is not None else ""
        except RuntimeError:
            detail = ""
        logging.warning("fb_limits: %s failed to start%s", program,
                        f" ({detail})" if detail else "")
        if handled:
            return

        def _emit():
            q = ref()
            if q is None:
                return
            try:
                q.finished.emit(-1, QProcess.ExitStatus.CrashExit)
            except RuntimeError:
                pass              # the C++ half went first; nobody to tell

        # Deferred: the error can be raised inside start(), before a caller
        # that connects `finished` after start_lane() returns has done so.
        QTimer.singleShot(0, _emit)

    try:
        proc.errorOccurred.connect(_on_error)
    except Exception:
        logging.debug("fb_limits: no start-failure hook on this lane", exc_info=True)


# How many stderr lines one lane may put into the app's log (relay_stderr). A
# warm through an outage warns once for every tile it cannot build, and a
# planet swept to level 4 is hundreds of tiles.
RELAY_CAP = 400

# An INFO or DEBUG record, with or without a timestamp in front of it: what a
# quiet relay leaves out.
_ROUTINE = None


def relay_stderr(proc, tag, quiet=False, cap=RELAY_CAP):
    """Echo a background lane's stderr into the app's log, a line at a time,
    as ``[tag +12s] line`` -- the seconds since the relay was attached, which
    is the lane's start.

    A QProcess keeps its stderr to itself unless someone reads it. The globe's
    imagery builders log every tile they could not make there (one that
    failed, came in short, or lacked a bird the world has), and nothing read
    it, so a launch that sat out the whole world-base leash left no word of
    why: 2026-09-29, 0.6.2 on the Windows-on-ARM runner.

    The app's log is its own printed output -- nothing below WARNING reaches
    it through logging (see frostbyte_gui._trop_auto_log) -- so this prints,
    flushed. `quiet` leaves out the child's INFO and DEBUG records and keeps
    its warnings, errors and tracebacks, for lanes that run every few minutes
    and would otherwise bury the log in their routine. Past `cap` lines the
    rest are counted, and the count is said when the lane ends.

    Duck-typed, like start_lane: a stand-in with no stderr signal is left
    alone."""
    global _ROUTINE
    import re
    import time
    import weakref
    if _ROUTINE is None:
        _ROUTINE = re.compile(r"^[\d\-:,. T]*(?:INFO|DEBUG)\b")
    try:
        ref = weakref.ref(proc)
        ready, done = proc.readyReadStandardError, proc.finished
    except Exception:
        return
    st = {"buf": b"", "n": 0, "dropped": 0, "t0": time.monotonic()}

    def _say(raw):
        line = raw.decode("utf-8", "replace").rstrip()
        if not line or (quiet and _ROUTINE.match(line)):
            return
        if st["n"] >= cap:
            st["dropped"] += 1
            return
        st["n"] += 1
        print("[%s +%.0fs] %s" % (tag, time.monotonic() - st["t0"], line),
              flush=True)

    def _read():
        p = ref()
        if p is None:
            return
        try:
            data = st["buf"] + bytes(p.readAllStandardError())
        except RuntimeError:
            return                       # the process object is already gone
        *lines, st["buf"] = data.split(b"\n")
        for raw in lines:
            _say(raw)

    def _end(*_args):
        _read()
        rest, st["buf"] = st["buf"], b""
        _say(rest)
        if st["dropped"]:
            print("[%s] ... and %d more line(s) not shown"
                  % (tag, st["dropped"]), flush=True)
            st["dropped"] = 0

    try:
        ready.connect(_read)
        done.connect(_end)
    except Exception:
        logging.debug("fb_limits: no stderr relay on this lane", exc_info=True)


# ---------------------------------------------------------------------------
# How many background renders may be in flight AT ONCE, across all lanes.
#
# Every lane in the GUI already refuses to start a second child while its own
# is running. Nothing counted ACROSS lanes, and there are a dozen of them --
# the globe rota, the overlay rota, the tropical rota, two satellite prewarms,
# the time rail, the radar panel -- so "one each" adds up to a dozen renders,
# and one `fb_meso_global` build peaks at 3.6 GB on its own.
#
# The count is taken from the live QProcess objects rather than kept in a
# counter, deliberately. A counter that is incremented on start and decremented
# on `finished` leaks a slot every time a child dies in a way that doesn't
# deliver that signal (a killed lane, a torn-down panel, a crash during
# app teardown), and a leaked slot in a budget like this one is permanent: the
# rotas would go quiet for the rest of the session and the products Evan
# expects to already be made would silently stop being made. Asking each
# process whether it is still running has no such state to corrupt -- a lane
# that vanished is simply not counted, and a garbage-collected one drops out
# of the WeakSet by itself.
#
# This is a floor on politeness, not a scheduler: a lane that is refused a slot
# does not queue, it just declines this tick and asks again on the next one.
# Which means every caller MUST be a rota with another tick coming. A one-shot
# (the boot warm, a reader's click) is never gated -- being told "not now" with
# nobody to ask again is indistinguishable from being broken.
# ---------------------------------------------------------------------------

import weakref

_LANES = weakref.WeakSet()
# A fan the reader left mid-piece is SIGSTOP'd, not killed, so the window
# UCAR is already cutting is not thrown away. Qt still reports that process
# as Running. It must not hold a lane slot: the model now on screen has to
# be able to start, and the stopped one resumes when the page is idle.
_PAUSED = weakref.WeakSet()


def note_paused(proc, paused):
    """Count `proc` as stopped (True) or running (False) for the lane budget."""
    try:
        if paused:
            _PAUSED.add(proc)
        else:
            _PAUSED.discard(proc)
    except TypeError:
        pass


def is_paused(proc):
    return proc in _PAUSED


def lane_slots():
    """Concurrent background renders allowed. FROSTBYTE_LANE_SLOTS overrides.

    Sized off memory first, because that is the binding constraint: renders
    peak in the multiple gigabytes and the GUI itself is holding a few. One
    slot per 12 GB, never more than a quarter of the cores, and always at
    least one -- a budget of zero would mean nothing ever builds."""
    override = os.environ.get("FROSTBYTE_LANE_SLOTS")
    if override:
        try:
            return max(1, int(override))
        except ValueError:
            logging.warning("fb_limits: bad FROSTBYTE_LANE_SLOTS %r", override)
    return max(1, min(int(_total_ram_gb() // 12), _cores() // 4))


def lanes_running():
    """How many lane children started by `start_lane` are alive right now."""
    n = 0
    for proc in list(_LANES):
        if proc in _PAUSED:
            continue
        try:
            # QProcess.ProcessState.NotRunning == 0
            if int(proc.state().value) != 0:
                n += 1
        except Exception:
            pass          # C++ half already gone, or not a QProcess at all
    return n


# TAKING TURNS. A budget alone decides HOW MANY renders run, not WHOSE turn
# it is, so the slot went to whichever rota happened to tick first after one
# freed. The fan rota asks again 1.5 s after each piece lands and the globe
# rota is never idle; on a machine with one slot the tropical build's once-a-
# minute tick almost never landed in the gap, and "products should already be
# made" never happened on the Tropical tab. So a rota that names itself (`who`)
# and is refused is remembered, and a free slot goes to the rotas refused
# longest ago first. A rota that has stopped asking -- it found nothing to do,
# or its switch went off -- is forgotten after WAIT_FORGET_S: half again the
# longest rota tick (60 s), so a rota still asking is never dropped and one
# that has stopped holds the queue for a minute and a half at most.
#
# A caller that does NOT name itself (a status line reading the budget, a
# button a person pressed) is answered on the count alone, as before: a click
# never waits behind the background.
WAIT_FORGET_S = 90
_WAITING = {}                # who -> (refused first at, asked last at)


def may_start_lane(slots=None, who=None):
    """True if a background rota may start a child right now.

    Callers must be able to take no for an answer and try again later; see the
    note above. Returns True on anything unexpected -- a budget that fails
    closed would stop the app building products, which is a worse bug than the
    one it is guarding against.

    `who` names the rota asking, and makes it take its turn: see TAKING TURNS
    above. Ask only when there is something to start -- a granted turn that
    starts nothing is a turn wasted until the next tick."""
    try:
        limit = lane_slots() if slots is None else max(1, int(slots))
        free = limit - lanes_running()
    except Exception:
        logging.debug("fb_limits: lane budget unavailable", exc_info=True)
        return True
    if who is None:
        return free > 0
    import time
    now = time.monotonic()
    for name, (_first, last) in list(_WAITING.items()):
        if now - last > WAIT_FORGET_S:
            _WAITING.pop(name, None)
    mine = _WAITING.get(who)
    first = mine[0] if mine else now
    ahead = sum(1 for name, (since, _last) in _WAITING.items()
                if name != who and since < first)
    if free > ahead:
        _WAITING.pop(who, None)
        return True
    _WAITING[who] = (first, now)
    return False


# ---------------------------------------------------------------------------
# Ending lanes at the end of a session.
#
# QUIET, then dead. A lane's finished() is connected to the rota or panel that
# started it, and at the end of a session those are being torn down: a
# finished() delivered after its widgets are gone raises (a deleted QTimer, a
# deleted radar pane), and the crash handler's modal box then held a closed
# FrostByte open. Qt kills a still-running QProcess itself when it destroys
# one, with every signal still connected, so a lane has to be stopped BEFORE
# that: signals disconnected first, then killed, then reaped.
# ---------------------------------------------------------------------------
_LANE_SIGNALS = ("finished", "readyReadStandardOutput",
                 "readyReadStandardError", "errorOccurred", "started")


def stop_lanes(procs=None, wait_ms=3000):
    """Kill running lanes without a word from any of them.

    `procs` is any iterable of QProcess; None means every lane start_lane has
    started that is still alive. Each is disconnected, then killed; then all
    get `wait_ms` between them to be reaped. Returns how many were killed."""
    import time
    live = []
    for proc in list(_LANES if procs is None else procs):
        try:
            if int(proc.state().value) == 0:          # NotRunning
                continue
        except Exception:
            continue          # C++ half already gone, or not a QProcess
        for name in _LANE_SIGNALS:
            try:
                getattr(proc, name).disconnect()
            except Exception:
                pass          # nothing connected to that one
        try:
            proc.kill()
        except Exception:
            continue
        live.append(proc)
    deadline = time.monotonic() + max(0, wait_ms) / 1000.0
    for proc in live:
        left = int((deadline - time.monotonic()) * 1000)
        try:
            proc.waitForFinished(max(1, left))
        except Exception:
            pass
    return len(live)

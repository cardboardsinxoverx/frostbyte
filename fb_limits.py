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
"""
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


def _cores():
    return os.cpu_count() or 4


@functools.lru_cache(maxsize=1)
def scopes_available():
    """True iff a `--user --scope` can actually be launched right now. Cached:
    the probe runs a real (empty) scope, which is cheap but not free."""
    if os.environ.get("FROSTBYTE_NO_CGROUP"):
        return False
    if not shutil.which("systemd-run"):
        return False
    # user scopes talk to the per-user systemd over the session bus; a bare cron
    # shell usually has neither of these set and the probe below would hang/fail.
    if not (os.environ.get("XDG_RUNTIME_DIR") or
            os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        return False
    try:
        r = subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet", "--collect", "/bin/true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def default_limits(profile="default"):
    """Sensible ceilings derived from the box. `profile` only nudges the CPU
    share; the memory cap is a whole-machine guard either way.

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
    individual properties (e.g. {"MemoryMax": "20G"})."""
    cmd = list(cmd)
    if not scopes_available():
        return cmd
    lim = default_limits(profile)
    if limits:
        lim.update(limits)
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


def child_env(base=None, threads=1):
    """`base` (default: this process's environment) with the BLAS/OpenMP thread
    ceilings pinned to `threads`. Returns a plain dict, ready for Popen(env=)."""
    env = dict(os.environ if base is None else base)
    for var in _THREAD_VARS:
        env.setdefault(var, str(threads))
    return env


def qt_environment(threads=1):
    """The same ceilings as a QProcessEnvironment, for a QProcess lane."""
    from PyQt6.QtCore import QProcessEnvironment
    qenv = QProcessEnvironment.systemEnvironment()
    for var in _THREAD_VARS:
        if not qenv.contains(var):
            qenv.insert(var, str(threads))
    return qenv


def renice(pid, value=LANE_NICE):
    """Drop `pid` to background priority. No-op where that isn't a thing."""
    try:
        os.setpriority(os.PRIO_PROCESS, int(pid), int(value))
    except (AttributeError, OSError, ValueError, TypeError):
        pass


def start_lane(proc, program, arguments=None, threads=1, nice=LANE_NICE,
               env=None):
    """Start a background QProcess lane under FrostByte's resource ceilings.

    Does what every lane used to do by hand (`proc.start(program, args)`) plus
    the two things none of them did: pins the child's BLAS/OpenMP pools so one
    lane means roughly one core, and drops the child to background priority.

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
    proc.start(program, list(arguments or []))
    try:
        _LANES.add(proc)          # for the cross-lane budget; see may_start_lane
    except TypeError:
        pass                      # a stand-in that can't be weak-referenced
    return proc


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

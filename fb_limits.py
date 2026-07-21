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

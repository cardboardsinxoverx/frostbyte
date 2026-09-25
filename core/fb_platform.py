"""FrostByte — what this machine can actually do, and portable ways to do it.

FrostByte grew up on one Linux desktop, so a handful of capabilities are wired
straight to Linux plumbing: `systemd-run` for per-job memory and CPU ceilings,
`crontab` for scheduled location watches, `notify-send` for desktop alerts,
`/proc` for a once-per-boot marker. None of that exists on Windows, and the
failure modes differ in the worst possible way: some degrade silently (jobs run
with no memory cap) while others raise from inside a button handler (crontab).

This module is the single place that answers "can I?" so features can gate
themselves honestly, plus portable implementations of the things that HAVE a
real cross-platform equivalent. Two of those turned out to be better on Linux
too — `psutil.boot_time()` beats parsing /proc, and it is one code path instead
of two.

WHAT HAS NO EQUIVALENT, and is therefore a capability flag rather than a
shim: per-job resource ceilings. Windows can do this properly through Job
Objects (CreateJobObject + JobObjectExtendedLimitInformation), but that needs
pywin32, which is not currently a dependency. Until it is, `can_limit_jobs()`
returns False on Windows and the caller degrades to an unbounded run — the same
thing it already did, just now knowingly and visibly.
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
import shutil
import logging
import subprocess

log = logging.getLogger("fb_platform")

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

# Windows needs this on every subprocess or a console window flashes up in the
# user's face for each spawned job. Zero elsewhere so callers can pass it
# unconditionally.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def exe(name):
    """Executable basename for this OS ('llama-server' -> 'llama-server.exe')."""
    return f"{name}.exe" if IS_WINDOWS else name


# ===========================================================================
# CAPABILITIES
# ===========================================================================
def can_limit_jobs():
    """True when a spawned job can be given a hard memory/CPU ceiling.

    Linux only, and only with a user D-Bus session — a cron shell without one
    has no `systemd-run --user`. Asks fb_limits, the module that actually wraps
    the jobs, so the capability line can never claim ceilings the renders in
    the same session did not get (it used to check only that the binary was
    on PATH).
    """
    if not IS_LINUX:
        return False
    try:
        import fb_limits
        return bool(fb_limits.scopes_available())
    except Exception:                                 # noqa: BLE001
        return False        # without fb_limits nothing wraps a job at all


def scheduler():
    """Name of the OS task scheduler this build can drive, or None.

    'cron' and 'schtasks' are both implemented in `schedule_hourly()`; anything
    else returns None so the caller disables its scheduling UI instead of
    offering a button that raises.
    """
    if IS_LINUX or IS_MAC:
        return "cron" if shutil.which("crontab") else None
    if IS_WINDOWS:
        return "schtasks" if shutil.which("schtasks") else None
    return None


def can_schedule():
    return scheduler() is not None


def why_no_scheduler():
    """Plain-English reason for a disabled scheduling control."""
    if can_schedule():
        return ""
    if IS_WINDOWS:
        return ("Scheduled alerts need the Windows Task Scheduler (schtasks), "
                "which isn't available here.")
    return ("Scheduled alerts need cron, which isn't installed on this system. "
            "You can still run a check manually.")


def why_no_job_limits():
    if can_limit_jobs():
        return ""
    if IS_WINDOWS:
        return ("Per-job memory and CPU ceilings are Linux-only (systemd). Jobs "
                "on Windows run unbounded — a very large render can use as much "
                "memory as it wants.")
    if not IS_LINUX:
        return ("Per-job memory and CPU ceilings are Linux-only (systemd), so "
                "jobs run without one here.")
    try:
        import fb_limits
        why = fb_limits.why_no_scopes()
    except Exception:                                 # noqa: BLE001
        why = ""
    return why or ("systemd-run isn't available, so jobs run without a memory "
                   "or CPU ceiling.")


# ===========================================================================
# BOOT MARKER  (replaces /proc/sys/kernel/random/boot_id)
# ===========================================================================
def boot_id():
    """A value that changes on reboot and not otherwise, on any OS.

    Used for once-per-boot work (cache pruning). `psutil.boot_time()` is a
    float that is stable within a boot and different across boots, which is the
    entire requirement — and psutil is already a dependency, so this replaces
    the /proc read on Linux as well rather than branching.
    """
    try:
        import psutil
        return str(int(psutil.boot_time()))
    except Exception:
        pass
    try:                                    # last resort, Linux only
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except OSError:
        return None


# ===========================================================================
# NOTIFICATIONS  (replaces notify-send)
# ===========================================================================
def notify(title, body, urgency="normal"):
    """Best-effort desktop notification. Returns True if one was raised.

    Deliberately never raises and never blocks for long: this is called from a
    scheduled watch check, where a missing notifier must not take down the
    check that produced the alert. When nothing works the message still goes to
    stdout, so a cron log keeps the information.
    """
    cmds = []
    if IS_LINUX:
        if shutil.which("notify-send"):
            cmds.append(["notify-send", "-u", urgency, title, body])
    elif IS_MAC:
        cmds.append(["osascript", "-e",
                     f'display notification {body!r} with title {title!r}'])
    elif IS_WINDOWS:
        # PowerShell toast via the WinRT API. Verbose, but it needs no extra
        # package — anything nicer (windows-toasts, plyer) is a new dependency
        # for one notification.
        ps = (
            "[Windows.UI.Notifications.ToastNotificationManager, "
            "Windows.UI.Notifications, ContentType=WindowsRuntime] > $null; "
            "$t=[Windows.UI.Notifications.ToastNotificationManager]::"
            "GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$n=$t.GetElementsByTagName('text'); "
            f"$n.Item(0).AppendChild($t.CreateTextNode({_ps_quote(title)})) > $null; "
            f"$n.Item(1).AppendChild($t.CreateTextNode({_ps_quote(body)})) > $null; "
            "[Windows.UI.Notifications.ToastNotificationManager]::"
            "CreateToastNotifier('FrostByte').Show("
            "[Windows.UI.Notifications.ToastNotification]::new($t))")
        cmds.append(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps])

    for cmd in cmds:
        try:
            subprocess.run(cmd, check=True, timeout=20,
                           creationflags=NO_WINDOW,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception as e:                        # noqa: BLE001
            log.debug("notifier %s failed: %s", cmd[0], e)
    print(f"[notify] {title}: {body}", flush=True)
    return False


def _ps_quote(s):
    """Single-quoted PowerShell literal; internal quotes are doubled."""
    return "'" + str(s).replace("'", "''") + "'"


# ===========================================================================
# SCHEDULING  (cron / schtasks)
# ===========================================================================
def schedule_hourly(task_name, command, marker=None):
    """Install `command` to run hourly. Returns (ok, message).

    `marker` is the comment/tag used to find and remove the entry later; it
    defaults to the task name. Both backends are idempotent — installing twice
    replaces rather than duplicates, because a user who clicks Enable twice
    should not get two alerts an hour.
    """
    marker = marker or task_name
    sch = scheduler()
    if sch is None:
        return False, why_no_scheduler()
    if sch == "cron":
        try:
            cur = subprocess.run(["crontab", "-l"], capture_output=True,
                                 text=True).stdout
            kept = [ln for ln in cur.splitlines() if marker not in ln]
            kept.append(f"0 * * * * {command}  # {marker}")
            subprocess.run(["crontab", "-"], input="\n".join(kept) + "\n",
                           text=True, check=True)
            return True, "Hourly check installed in your crontab."
        except Exception as e:                        # noqa: BLE001
            return False, f"Could not update crontab: {e}"
    try:
        subprocess.run(["schtasks", "/Create", "/F", "/SC", "HOURLY",
                        "/TN", task_name, "/TR", command],
                       check=True, capture_output=True, text=True,
                       creationflags=NO_WINDOW)
        return True, "Hourly check installed in Task Scheduler."
    except Exception as e:                            # noqa: BLE001
        return False, f"Could not create the scheduled task: {e}"


def schedule_daily(task_name, command, hour, minute=0, marker=None):
    """Install `command` to run once a day at hour:minute. Returns (ok, message).

    The daily sibling of schedule_hourly, for scheduled product batches: a
    morning brief is wanted at 0600, not twenty-four times a day. Same
    contract — `marker` finds the entry again, and installing twice replaces
    rather than duplicates.

    The time is local to the machine, which is what a user setting "06:00"
    means. Both backends interpret it that way natively, so no conversion here.
    """
    marker = marker or task_name
    try:
        hour, minute = int(hour), int(minute)
    except (TypeError, ValueError):
        return False, "The time of day must be numeric."
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return False, "The time of day must be between 00:00 and 23:59."
    sch = scheduler()
    if sch is None:
        return False, why_no_scheduler()
    if sch == "cron":
        try:
            cur = subprocess.run(["crontab", "-l"], capture_output=True,
                                 text=True).stdout
            kept = [ln for ln in cur.splitlines() if marker not in ln]
            kept.append(f"{minute} {hour} * * * {command}  # {marker}")
            subprocess.run(["crontab", "-"], input="\n".join(kept) + "\n",
                           text=True, check=True)
            return True, f"Installed in your crontab: daily at {hour:02d}:{minute:02d}."
        except Exception as e:                        # noqa: BLE001
            return False, f"Could not update crontab: {e}"
    try:
        subprocess.run(["schtasks", "/Create", "/F", "/SC", "DAILY",
                        "/ST", f"{hour:02d}:{minute:02d}",
                        "/TN", task_name, "/TR", command],
                       check=True, capture_output=True, text=True,
                       creationflags=NO_WINDOW)
        return True, f"Installed in Task Scheduler: daily at {hour:02d}:{minute:02d}."
    except Exception as e:                            # noqa: BLE001
        return False, f"Could not create the scheduled task: {e}"


def unschedule(task_name, marker=None):
    """Remove what `schedule_hourly` or `schedule_daily` installed.

    Returns (ok, message).
    """
    marker = marker or task_name
    sch = scheduler()
    if sch is None:
        return False, why_no_scheduler()
    if sch == "cron":
        try:
            cur = subprocess.run(["crontab", "-l"], capture_output=True,
                                 text=True).stdout
            kept = [ln for ln in cur.splitlines() if marker not in ln]
            subprocess.run(["crontab", "-"], input="\n".join(kept) + "\n",
                           text=True, check=True)
            return True, "Removed from your crontab."
        except Exception as e:                        # noqa: BLE001
            return False, f"Could not update crontab: {e}"
    try:
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", task_name],
                       check=True, capture_output=True, text=True,
                       creationflags=NO_WINDOW)
        return True, "Scheduled task removed."
    except Exception as e:                            # noqa: BLE001
        return False, f"Could not delete the scheduled task: {e}"


# ===========================================================================
# USER DATA DIR  (where big downloads belong — never the install dir)
# ===========================================================================
def user_data_dir(app="frostbyte"):
    """Per-user writable directory for downloaded data.

    The local model is ~4.9 GB and lands wherever this points. It must NOT be
    the install directory: on Windows that is Program Files, and although the
    installer elevates, the APP does not — an admin account still runs
    non-elevated, so a runtime download there fails. Same story for a .deb
    under /usr/lib.
    """
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    elif IS_MAC:
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        base = (os.environ.get("XDG_DATA_HOME")
                or os.path.join(os.path.expanduser("~"), ".local", "share"))
    return os.path.join(base, app)


def summary():
    """One-line capability report, for logs and the Settings tab."""
    return (f"platform={sys.platform} job_limits={can_limit_jobs()} "
            f"scheduler={scheduler()} data_dir={user_data_dir()}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(summary())
    print("boot_id:", boot_id())
    print("exe('llama-server'):", exe("llama-server"))
    if "--notify" in sys.argv:
        print("notify raised:", notify("FrostByte", "Capability self-test."))

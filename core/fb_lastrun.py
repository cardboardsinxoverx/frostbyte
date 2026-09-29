"""fb_lastrun.py — did the last launch come up, and if it did not, what do we know?

THE PROBLEM. 2026-09-29: a tester's FrostByte put its loading screen up on a
Surface Pro and then vanished, launch after launch. Nobody could say why.
The evidence mostly existed. fb_watchdog's log catches a Python traceback, a
Qt fatal message and (faulthandler) a crash below Python, and Windows keeps
its own record of every program that crashes. But the log sat in
%APPDATA%\\frostbyte\\logs where nobody knew to look, Export Diagnostics never
carried it, and a launch that dies on the loading screen never reaches the
Export Diagnostics button anyway. So nothing reached Evan.

WHAT THIS DOES. Every launch keeps a small record, <config>/launch_state.json:
its pid, version, and how far the boot has got (fb_splash reports each stage
here as it opens it). The record says "up" once the window is on screen and
"closed" once the app has ended properly. Each stage also prints a line to the
log with the app's memory and the machine's free memory, so a log that stops
dead says where, and how full the machine was.

The NEXT launch reads the record before anything else happens (fb_watchdog
calls begin() before it rotates the log). A record still at "booting", owned by
a process that is gone, is a launch that died while starting. That launch gets
a report in <config>/crash-reports/: the stage it reached, how it ended, what
Windows logged about it (Application Error / Application Hang / Windows Error
Reporting, and Smart App Control or Defender blocks naming FrostByte), this
machine's processor, memory and graphics, and the end of its log. The same
goes into the error journal, and offer() puts it in front of the person on the
boot window, with a button that saves the diagnostics zip — before this
launch gets to the point where the last one died.

A launch that came up and later ended without closing (a crash mid-session, a
forced end, a power cut) gets the report and a journal warning, but no box:
that one is as likely to be a shutdown as a bug.

WHAT IT CANNOT DO. Say why. It records the evidence; the cause comes from
reading it. Offscreen runs (the test suites, launch proofs) are never recorded
and never judged. Everything here is best effort: no failure in this module may
stop the app from starting.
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

import atexit
import datetime as dt
import glob
import json
import os
import platform
import re
import subprocess
import sys
import sysconfig
import time

STATE_FILE = "launch_state.json"
REPORT_DIR = "crash-reports"
KEEP_REPORTS = 10
# How much of the dead launch's log a report carries. A native crash leaves its
# faulthandler block at the very end, and a Python one its traceback, so the
# tail is the part that matters.
LOG_TAIL_BYTES = 96 * 1024
LOG_TAIL_LINES = 250
JOURNAL_TAIL_LINES = 60
# Reading Windows' logs happens before the loading screen appears (only on the
# launch after a crash), so it gets a budget: a query normally takes well under
# a second.
EVENT_TIMEOUT_S = 4.0
EVENT_BUDGET_S = 8.0
MAX_EVENTS = 12

_T0 = time.monotonic()
_REC = {}              # this launch's record; the file is a copy of it
_ARMED = False
_PENDING = None        # what begin() found about the last launch, for offer()

_HOW = {
    "booting": (
        "It stopped with no exit of any kind recorded: something ended it "
        "from outside, or it crashed below Python -- in Qt, the web engine, a "
        "graphics driver or a library DLL. A crash like that usually leaves a "
        "\"Windows fatal exception\" or \"Fatal Python error\" block at the "
        "end of the log below, and Windows' own record of it above."),
    "exited_booting": (
        "Python exited while the app was still starting -- usually an error "
        "the app did not catch. Its traceback is normally the last thing in "
        "the log below."),
    "forced": (
        "FrostByte's watchdog ended it after it stopped answering a request "
        "to close."),
    "up": (
        "It was running and ended without closing: a crash, a forced end "
        "(Task Manager, kill, logging off) or a power loss."),
}


# --- where things live ------------------------------------------------------
def _config_dir():
    """fb_recipes.config_dir(), with its rule inlined as a fallback: this runs
    before almost anything else is imported."""
    try:
        import fb_recipes
        return fb_recipes.config_dir()
    except Exception:                                   # noqa: BLE001
        cfg = os.path.expanduser(os.environ.get("FROSTBYTE_CONFIG_DIR", "").strip())
        if cfg:
            return cfg
        if sys.platform.startswith("win"):
            base = os.environ.get("APPDATA") or os.path.expanduser("~")
        elif sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~"), "Library",
                                "Application Support")
        else:
            base = os.environ.get("XDG_CONFIG_HOME") or \
                os.path.join(os.path.expanduser("~"), ".config")
        return os.path.join(base, "frostbyte")


def state_path():
    return os.path.join(_config_dir(), STATE_FILE)


def report_dir():
    return os.path.join(_config_dir(), REPORT_DIR)


def reports(newest_first=True):
    """The saved reports, newest first."""
    paths = glob.glob(os.path.join(report_dir(), "*.txt"))
    return sorted(paths, key=_mtime, reverse=newest_first)


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _offscreen():
    """A run with nothing on screen: the test suites and launch proofs. Never
    recorded, so one killed mid-boot can't greet the next real launch."""
    return os.environ.get("QT_QPA_PLATFORM", "").startswith(("offscreen",
                                                             "minimal"))


# --- the record -------------------------------------------------------------
def _read(path=None):
    try:
        with open(path or state_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write(data, path=None):
    path = path or state_path()
    tmp = "%s.tmp-%d" % (path, os.getpid())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _own_ctime():
    """This process's start time as the OS has it -- what a later launch
    compares against, because a pid alone gets reused."""
    try:
        import psutil
        return psutil.Process().create_time()
    except Exception:                                   # noqa: BLE001
        return None


def _version():
    try:
        import fb_version
        return fb_version.version() or "dev"
    except Exception:                                   # noqa: BLE001
        return "dev"


def _fresh(log_file=""):
    now = time.time()
    return {"pid": os.getpid(), "started": now, "ctime": _own_ctime(),
            "version": _version(), "state": "booting", "stage": "startup",
            "stage_text": "", "stage_s": 0.0, "log": log_file or "",
            "tree": os.environ.get("FROSTBYTE_HOME") or _fb_root,
            "exe": sys.executable}


def _update(**fields):
    """Merge `fields` into this launch's record and write it -- unless a NEWER
    launch owns the file now (a second FrostByte, or the one a restart
    started): the newest launch's record is the one worth keeping."""
    if not _ARMED:
        return False
    _REC.update(fields)
    cur = _read()
    if cur and cur.get("pid") != _REC.get("pid") \
            and _num(cur.get("started")) > _num(_REC.get("started")):
        return False
    return _write(_REC)


def _alive(rec):
    """Is the process that wrote `rec` still running? Then it is busy, not
    dead. Its start time has to agree too, because Windows reuses pids fast."""
    try:
        pid = int(rec.get("pid"))
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        import psutil
    except Exception:                                   # noqa: BLE001
        psutil = None
    if psutil is not None:
        try:
            born = psutil.Process(pid).create_time()
        except Exception:                               # noqa: BLE001
            return False
        if rec.get("ctime") is not None:
            return abs(born - _num(rec.get("ctime"))) < 2.0
        # No recorded start time: the record is written a few seconds after
        # the process starts (more on a slow machine).
        return 0.0 <= _num(rec.get("started")) - born < 120.0
    if os.name == "nt":
        return False          # never os.kill on Windows: that is TerminateProcess
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def judge(prev):
    """What the last launch's record says became of it: None when there is
    nothing to report, "boot" when it never finished starting, "session" when
    it came up and ended without closing."""
    if not isinstance(prev, dict):
        return None
    state = prev.get("state")
    if state not in ("booting", "exited_booting", "forced", "up"):
        return None          # closed, cancelled, exited, or not a record
    if _alive(prev):
        return None
    if state == "forced":
        return "boot" if prev.get("forced_while") == "booting" else "session"
    return "session" if state == "up" else "boot"


# --- this machine -----------------------------------------------------------
_MACHINES = {0x014C: "x86", 0x8664: "x64", 0xAA64: "ARM64", 0x01C4: "ARM"}
_ARCH_NAMES = {"amd64": "x64", "x86_64": "x64", "x64": "x64", "aarch64": "ARM64",
               "arm64": "ARM64", "x86": "x86", "i386": "x86", "i686": "x86"}


def native_arch():
    """The CPU's own architecture. On Windows this sees through x64 emulation
    (IsWow64Process2); platform.machine() may or may not, by Python version."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            fn = k32.IsWow64Process2
            fn.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.USHORT),
                           ctypes.POINTER(wintypes.USHORT))
            fn.restype = wintypes.BOOL
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            proc, native = wintypes.USHORT(0), wintypes.USHORT(0)
            if fn(k32.GetCurrentProcess(), ctypes.byref(proc),
                  ctypes.byref(native)):
                return _MACHINES.get(native.value, hex(native.value))
        except Exception:                               # noqa: BLE001
            pass
        if os.environ.get("PROCESSOR_IDENTIFIER", "").upper().startswith("ARM"):
            return "ARM64"
    m = platform.machine().lower()
    return _ARCH_NAMES.get(m, m or "unknown")


def build_arch():
    """The architecture this Python was built for (what FrostByte runs as)."""
    plat = sysconfig.get_platform().lower()      # win-amd64, linux-x86_64, ...
    return _ARCH_NAMES.get(plat.rsplit("-", 1)[-1].replace("win32", "x86"),
                           plat)


def _winreg_value(path, name):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except Exception:                                   # noqa: BLE001
        return None


def _os_line():
    if os.name == "nt":
        cur = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        name = _winreg_value(cur, "ProductName") or "Windows"
        disp = _winreg_value(cur, "DisplayVersion") or ""
        build = _winreg_value(cur, "CurrentBuildNumber") or ""
        ubr = _winreg_value(cur, "UBR")
        try:
            # ProductName still says "Windows 10" on Windows 11.
            if int(build) >= 22000:
                name = name.replace("Windows 10", "Windows 11")
        except (TypeError, ValueError):
            pass
        b = "build %s%s" % (build, ".%s" % ubr if ubr is not None else "") \
            if build else ""
        return " ".join(p for p in (name, disp, "(%s)" % b if b else "") if p)
    return platform.platform()


def _cpu_name():
    if os.name == "nt":
        name = _winreg_value(
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            "ProcessorNameString")
        return " ".join(str(name).split()) if name else ""
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, _, val = line.partition(":")
                if key.strip() in ("model name", "Model", "Hardware"):
                    return " ".join(val.split())
    except OSError:
        pass
    return platform.processor()


def _cpu_line():
    native, build = native_arch(), build_arch()
    name = _cpu_name()
    line = "%s · %s" % (name, native) if name else native
    if native != build and native != "unknown":
        line += " -- FrostByte's %s build is running under emulation" % build
    return line


def _memory():
    """(total, available) in GB, or None."""
    try:
        import psutil
        vm = psutil.virtual_memory()
        return vm.total / 2 ** 30, vm.available / 2 ** 30
    except Exception:                                   # noqa: BLE001
        pass
    try:
        info = {}
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                k, _, v = line.partition(":")
                info[k] = float(v.split()[0]) / 2 ** 20
        return info["MemTotal"], info["MemAvailable"]
    except Exception:                                   # noqa: BLE001
        return None


def _gpus():
    out = []
    if os.name == "nt":
        cls = (r"SYSTEM\CurrentControlSet\Control\Class"
               r"\{4d36e968-e325-11ce-bfc1-08002be10318}")
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls) as root:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(root, i)
                    except OSError:
                        break
                    i += 1
                    if not sub.isdigit():
                        continue
                    desc = _winreg_value(cls + "\\" + sub, "DriverDesc")
                    ver = _winreg_value(cls + "\\" + sub, "DriverVersion")
                    if desc:
                        out.append("%s (driver %s)" % (desc, ver) if ver
                                   else str(desc))
        except Exception:                               # noqa: BLE001
            pass
    else:
        for card in sorted(glob.glob("/sys/class/drm/card[0-9]*")):
            if "-" in os.path.basename(card):
                continue                                # a connector, not a card
            dev = os.path.join(card, "device")
            try:
                ids = []
                for f in ("vendor", "device"):
                    with open(os.path.join(dev, f)) as fh:
                        ids.append(fh.read().strip().replace("0x", ""))
                driver = os.path.basename(os.path.realpath(
                    os.path.join(dev, "driver")))
                out.append("%s %s" % (driver, ":".join(ids)))
            except OSError:
                continue
    seen = []
    for g in out:
        if g not in seen:
            seen.append(g)
    return seen


def _app_control():
    """Smart App Control blocks unsigned programs and DLLs outright, and a
    new Windows 11 machine can have it on. FrostByte is unsigned."""
    v = _winreg_value(r"SYSTEM\CurrentControlSet\Control\CI\Policy",
                      "VerifiedAndReputablePolicyState")
    if v is None:
        return ""
    return {0: "Smart App Control off",
            1: "Smart App Control ON (it blocks unsigned programs and DLLs)",
            2: "Smart App Control in evaluation mode"}.get(
                int(v), "Smart App Control state %s" % v)


def facts():
    """[(label, text)] about this machine, for a report and the log. Every
    probe is guarded; a fact that can't be read is left out."""
    rows = []
    for label, probe in (("system", _os_line), ("processor", _cpu_line)):
        try:
            rows.append((label, probe()))
        except Exception:                               # noqa: BLE001
            pass
    mem = _memory()
    if mem:
        rows.append(("memory", "%.1f GB, %.1f GB free now" % mem))
    try:
        gpus = _gpus()
        if gpus:
            rows.append(("graphics", "; ".join(gpus)))
    except Exception:                                   # noqa: BLE001
        pass
    if os.name == "nt":
        try:
            sac = _app_control()
            if sac:
                rows.append(("app control", sac))
        except Exception:                               # noqa: BLE001
            pass
    rows.append(("python", "%s (%s build)" % (platform.python_version(),
                                             build_arch())))
    return [(k, v) for k, v in rows if v]


def machine_line():
    return "  ·  ".join(v for _, v in facts())


def _mem_now():
    try:
        import psutil
        vm = psutil.virtual_memory()
        return {"app_gb": round(psutil.Process().memory_info().rss / 2 ** 30, 3),
                "free_gb": round(vm.available / 2 ** 30, 2),
                "total_gb": round(vm.total / 2 ** 30, 2)}
    except Exception:                                   # noqa: BLE001
        return None


def _mem_text(mem):
    if not isinstance(mem, dict):
        return ""
    try:
        app = float(mem["app_gb"])
        app = "%.1f GB" % app if app >= 1 else "%.0f MB" % (app * 1024)
        return "app %s · %.1f of %.1f GB free" % (
            app, mem["free_gb"], mem["total_gb"])
    except (KeyError, TypeError, ValueError):
        return ""


# --- what Windows saw -------------------------------------------------------
_EVENT_HEAD = re.compile(r"(?m)^Event\[\d+\]:[ \t]*\r?$")
_EVENT_QUERIES = (
    ("Application",
     "Provider[@Name='Application Error' or @Name='Application Hang' "
     "or @Name='Windows Error Reporting']"),
    # Smart App Control / WDAC refusing a file FrostByte tried to load.
    ("Microsoft-Windows-CodeIntegrity/Operational",
     "(EventID=3033 or EventID=3077)"),
    # Defender finding something (a false positive; see README's known issues).
    ("Microsoft-Windows-Windows Defender/Operational",
     "(EventID=1116 or EventID=1117)"),
)


def split_events(text):
    """wevtutil's /f:text output, one string per event."""
    return [p.strip("\r\n") for p in _EVENT_HEAD.split(text or "") if p.strip()]


def _wevtutil(channel, where, back_ms, timeout):
    query = "*[System[%s and TimeCreated[timediff(@SystemTime) <= %d]]]" % (
        where, back_ms)
    try:
        p = subprocess.run(
            ["wevtutil", "qe", channel, "/q:" + query, "/f:text", "/rd:true",
             "/c:40"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:                                   # noqa: BLE001
        return ""
    raw = p.stdout or b""
    if p.returncode != 0 or not raw:
        return ""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in raw[:64]:
        return raw.decode("utf-16", "replace")
    return raw.decode("utf-8", "replace")


def windows_events(since, timeout=EVENT_TIMEOUT_S):
    """[(log, event text)] that name FrostByte, logged since `since` (epoch
    seconds; five minutes of slack either side), newest first. Windows only;
    reading these logs needs no administrator."""
    if os.name != "nt":
        return []
    back_s = min(30 * 86400.0, max(600.0, time.time() - _num(since) + 300.0))
    deadline = time.monotonic() + EVENT_BUDGET_S
    out = []
    for channel, where in _EVENT_QUERIES:
        left = deadline - time.monotonic()
        if left < 0.5:
            break
        text = _wevtutil(channel, where, int(back_s * 1000), min(timeout, left))
        for block in split_events(text):
            if "frostbyte" in block.lower():
                lines = block.splitlines()
                out.append((channel, "\n".join(lines[:40])))
        if len(out) >= MAX_EVENTS:
            break
    return out[:MAX_EVENTS]


# --- the report -------------------------------------------------------------
_HEADER_RE = re.compile(r"(?m)^=== FrostByte .*?pid=(\d+)\b.*$")


def log_tail(path, pid=None, max_bytes=LOG_TAIL_BYTES, max_lines=LOG_TAIL_LINES):
    """The end of `path`, starting at launch `pid`'s own header when the tail
    reaches back that far (one file can hold several launches: a second
    FrostByte appends to the first one's log)."""
    if not path:
        return ""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            raw = fh.read()
    except OSError:
        return ""
    text = raw.decode("utf-8", "replace")
    if pid is not None:
        mine = [m.start() for m in _HEADER_RE.finditer(text)
                if m.group(1) == str(pid)]
        if mine:
            text = text[mine[-1]:]
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])


def _stamp(epoch):
    try:
        return dt.datetime.fromtimestamp(float(epoch)).strftime(
            "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError, OverflowError):
        return "an unknown time"


def _scrub(text):
    try:
        import fb_errlog
        return fb_errlog.scrub(text)
    except Exception:                                   # noqa: BLE001
        return text


def _stage_phrase(prev):
    text = str(prev.get("stage_text") or "").strip()
    key = str(prev.get("stage") or "startup")
    return "%s [%s]" % (text, key) if text else "[%s]" % key


def build_report(prev, kind, log_text="", events=()):
    """The text of a report on the launch `prev` describes."""
    title = ("the last launch did not finish starting" if kind == "boot"
             else "the last session ended without closing")
    state = prev.get("state")
    how = _HOW.get("up" if kind == "session" and state != "forced" else state,
                   _HOW["booting"])
    if state == "forced" and prev.get("why"):
        how += " (%s)" % prev.get("why")
    lines = [
        "FrostByte -- %s" % title,
        "=" * 64,
        "written      %s, by the launch after it" % _stamp(time.time()),
        "launch       FrostByte %s, started %s, pid %s" % (
            prev.get("version") or "?", _stamp(prev.get("started")),
            prev.get("pid")),
    ]
    if kind == "boot":
        lines.append("got as far   %s, %.0f s after it started" % (
            _stage_phrase(prev), _num(prev.get("stage_s"))))
        lines.append("             (the loading screen was still up; the "
                     "window never opened)")
    else:
        lines.append("came up      %.0f s after it started" % _num(
            prev.get("up_s")))
    mem = _mem_text(prev.get("mem"))
    if mem:
        lines.append("memory then  %s" % mem)
    if prev.get("flags") is not None:
        lines.append("web views    %s" % (prev.get("flags") or
                                          "(no Chromium flags: GPU allowed)"))
    lines.append("app          %s" % prev.get("tree", ""))
    lines += ["", "How it ended", "-" * 64, how, "", "This computer", "-" * 64]
    lines += ["  %-12s %s" % (k, v) for k, v in facts()]
    if os.name == "nt":
        lines += ["", "What Windows recorded about FrostByte since it started",
                  "-" * 64]
        if events:
            for channel, text in events:
                lines += ["[%s]" % channel, text, ""]
        else:
            lines.append("nothing: no crash, hang or block naming FrostByte "
                         "in the Application, Code Integrity or Defender logs")
    lines += ["", "The end of that launch's log (%s)" % (prev.get("log") or
                                                        "no log recorded"),
              "-" * 64, log_text or "(empty: nothing was written to it)", ""]
    return _scrub("\n".join(lines))


def _prune(keep=KEEP_REPORTS):
    for old in reports()[keep:]:
        try:
            os.remove(old)
        except OSError:
            pass


def _file_report(prev, kind, log_file):
    """Write the report on launch `prev` and journal it. Returns its path."""
    log_text = log_tail(prev.get("log") or log_file, prev.get("pid"))
    events = windows_events(prev.get("started")) if os.name == "nt" else []
    text = build_report(prev, kind, log_text, events)
    try:
        born = dt.datetime.fromtimestamp(_num(prev.get("started"), time.time()))
    except (OverflowError, OSError, ValueError):
        born = dt.datetime.now()
    name = "%s-%s.txt" % (born.strftime("%Y%m%d-%H%M%S"),
                          "startup" if kind == "boot" else "session")
    path = os.path.join(report_dir(), name)
    try:
        os.makedirs(report_dir(), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        path = ""
    _prune()

    if kind == "boot":
        msg = ("The last launch (FrostByte %s, started %s) closed while it "
               "was starting, at %s, %.0f s in." % (
                   prev.get("version") or "?", _stamp(prev.get("started")),
                   _stage_phrase(prev), _num(prev.get("stage_s"))))
    else:
        msg = ("The last session (FrostByte %s, started %s) ended without "
               "closing." % (prev.get("version") or "?",
                             _stamp(prev.get("started"))))
    detail = []
    if path:
        detail.append("report: %s" % path)
    detail += ["%s: %s" % (k, v) for k, v in facts()[:4]]
    for channel, ev in events[:2]:
        detail += ["", "[%s]" % channel, ev]
    tail = log_text.splitlines()[-JOURNAL_TAIL_LINES:]
    if tail:
        detail += ["", "end of its log:"] + tail
    try:
        import fb_errlog
        fb_errlog.record("startup" if kind == "boot" else "last session", msg,
                         detail="\n".join(detail),
                         level="CRASH" if kind == "boot" else "WARNING")
    except Exception:                                   # noqa: BLE001
        pass
    return path


# --- this launch --------------------------------------------------------------
def begin(log_file=None):
    """Judge the last launch, file what it left, and start this launch's
    record. Call once, early, BEFORE fb_watchdog rotates the log: `log_file`
    is where the last launch wrote. Returns the report's path, or ""."""
    global _ARMED, _PENDING
    if _ARMED or _offscreen():
        return ""
    report = ""
    try:
        prev = _read()
        kind = judge(prev)
        if kind:
            report = _file_report(prev, kind, log_file)
            _PENDING = {"kind": kind, "report": report,
                        "stage": _stage_phrase(prev),
                        "stage_text": str(prev.get("stage_text") or ""),
                        "stage_s": _num(prev.get("stage_s")),
                        "started": _num(prev.get("started")),
                        "version": prev.get("version") or "?"}
    except Exception:                                   # noqa: BLE001
        report = ""
    _REC.clear()
    _REC.update(_fresh(log_file))
    _ARMED = True
    _write(_REC)
    try:
        atexit.register(_at_exit)
    except Exception:                                   # noqa: BLE001
        pass
    return report


def _say(line):
    """A line in the log (stderr is the log when it is captured)."""
    try:
        print(line, file=sys.stderr, flush=True)
    except Exception:                                   # noqa: BLE001
        pass


def announce():
    """This machine, once, at the top of the launch's log."""
    if not _ARMED:
        return
    _say("[FrostByte] this computer: %s" % machine_line())
    if _PENDING:
        _say("[FrostByte] %s -- report: %s" % (
            "the last launch did not finish starting"
            if _PENDING["kind"] == "boot"
            else "the last session ended without closing",
            _PENDING.get("report") or "(could not be written)"))


def stage(key, text=None):
    """The boot has entered stage `key` (fb_splash's stable stage names)."""
    if not _ARMED:
        return
    t = time.monotonic() - _T0
    mem = _mem_now()
    if _REC.get("state") == "booting":
        _update(stage=str(key)[:80], stage_text=str(text or "")[:200],
                stage_s=round(t, 1), mem=mem,
                flags=os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS"))
    _say("[boot] %6.1f s  %-12s %s%s" % (
        t, key, text or "", "  (%s)" % _mem_text(mem) if mem else ""))


def up():
    """The window is on screen: the boot is over."""
    if not _ARMED:
        return
    t = time.monotonic() - _T0
    mem = _mem_now()
    _update(state="up", up_s=round(t, 1), mem=mem,
            flags=os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS"))
    _say("[boot] %6.1f s  up -- the window is on screen%s" % (
        t, "  (%s)" % _mem_text(mem) if mem else ""))


def closed(how="closed"):
    """The app ended the way it is meant to (how="cancelled": the user closed
    the loading screen)."""
    if not _ARMED:
        return
    _update(state="cancelled" if how == "cancelled" else "closed",
            ended_s=round(time.monotonic() - _T0, 1))


def forced(why=""):
    """fb_watchdog is about to end the process by force."""
    if not _ARMED:
        return
    _update(forced_while=_REC.get("state"), state="forced", why=str(why)[:200])


def _at_exit():
    """Python is exiting without closed() having run."""
    state = _REC.get("state")
    if state == "booting":
        _update(state="exited_booting")
    elif state == "up":
        _update(state="exited")


def pending():
    """What begin() found about the last launch, or None."""
    return dict(_PENDING) if _PENDING else None


# --- the box on the loading screen -------------------------------------------
def offer(parent=None):
    """Tell the person the last launch died while starting, before this one
    gets as far, and let them save a diagnostics zip. Only for a launch that
    died while starting. Returns "saved", "continue", or None (nothing
    shown)."""
    info = _PENDING
    if not info or info.get("kind") != "boot":
        return None
    try:
        from PyQt6.QtWidgets import QMessageBox
    except Exception:                                   # noqa: BLE001
        return None
    try:
        where = info.get("stage_text") or "starting up"
        where = where.rstrip(".…").rstrip()
        when = _stamp(info.get("started"))
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("FrostByte")
        box.setText("FrostByte didn't finish starting last time.")
        box.setInformativeText(
            "The launch at %s closed on its own while it was on the loading "
            "screen, at “%s”, %.0f seconds in.\n\n"
            "A report on it was saved. If this keeps happening, save a "
            "diagnostics file and send it with your report: it shows how "
            "far the launch got, what this computer is, and what %s "
            "recorded about the crash. Nothing is sent anywhere by itself."
            % (when, where, _num(info.get("stage_s")),
               "Windows" if os.name == "nt" else "the app"))
        try:
            with open(info.get("report") or "", encoding="utf-8") as fh:
                box.setDetailedText(fh.read()[:20000])
        except OSError:
            pass
        save = box.addButton("Save a Diagnostics File…",
                             QMessageBox.ButtonRole.ActionRole)
        go = box.addButton("Start FrostByte", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(go)
        box.exec()
        if box.clickedButton() is save:
            return "saved" if save_bundle(parent) else "continue"
    except Exception:                                   # noqa: BLE001
        return None
    return "continue"


def save_bundle(parent=None):
    """Ask where, write fb_diag's zip there without importing the heavy
    libraries (one of them may be what crashed), and show it. Returns the
    path, or ""."""
    try:
        from PyQt6.QtWidgets import QFileDialog, QMessageBox
        from PyQt6.QtCore import QStandardPaths
        import fb_diag
    except Exception:                                   # noqa: BLE001
        return ""
    base = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DesktopLocation) or \
        os.path.expanduser("~")
    path, _ = QFileDialog.getSaveFileName(
        parent, "Save diagnostics file",
        os.path.join(base, fb_diag.default_filename()), "Zip archive (*.zip)")
    if not path:
        return ""
    if not path.lower().endswith(".zip"):
        path += ".zip"
    try:
        fb_diag.write_bundle(path, import_modules=False,
                             extra="saved from the loading screen, after a "
                                   "launch that did not finish starting")
    except Exception as e:                              # noqa: BLE001
        QMessageBox.warning(parent, "FrostByte",
                            "Could not write the diagnostics file:\n%s" % e)
        return ""
    reveal(path)
    return path


def reveal(path):
    """Show `path` in the file manager, selected where the platform can."""
    try:
        if os.name == "nt":
            subprocess.Popen('explorer /select,"%s"' % os.path.normpath(path))
            return True
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        return QDesktopServices.openUrl(
            QUrl.fromLocalFile(os.path.dirname(path)))
    except Exception:                                   # noqa: BLE001
        return False


if __name__ == "__main__":                 # what would a report say about now?
    print(machine_line())
    prev = _read()
    print("last launch record:", json.dumps(prev, indent=1) if prev else None)
    print("verdict:", judge(prev))

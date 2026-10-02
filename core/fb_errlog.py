"""fb_errlog.py — the app's own record of what went wrong, kept so that
Export Diagnostics has something to export.

THE PROBLEM. fb_diag already bundles the version, the system, the redacted
settings and the logs of the job cards STILL ON SCREEN. That last clause is
most of the gap: a job card that was closed, a background rota lane that
failed at 3 a.m., an engine that declined a product and returned quietly, a
traceback that went to a terminal nobody was watching — none of it survives
to the moment someone presses the button. Evan, 2026-09-20: "I'll need these
errors to be able to be wrapped up and sent via the Export Diagnostics button
in Settings. That really goes for any error or problem in the app too."

So this module is a journal. Everything that goes wrong is appended to one
file under the config directory, it survives restarts, and fb_diag reads it.

WHAT GETS IN, and how it gets in without a call at every site:

  * every logging record at WARNING or above, from anywhere in the process —
    which is most of it, because the rotas, the lanes and the workers all
    narrate their failures through `logging` already (install_logging);
  * every unhandled Python exception, on the GUI thread and on any other
    (install_excepthook / install_threading_hook), with its traceback;
  * Qt's own critical and fatal messages (install_qt_handler);
  * and the handful of places that show a person an error without logging it
    — the modal dialogs, a failed job card, a fan piece that came back with
    nothing — which call record() directly.

WHAT NEVER GETS IN. The same rule fb_diag keeps: credentials. An error
message is prose and can carry anything, including the URL that failed with
the API key still in its query string, so every line is scrubbed on the way
in (scrub()). Scrubbing on the way IN rather than on the way out is
deliberate — the file on disk is the thing someone might mail, and it should
never have held the secret in the first place.

NOTHING HERE TOUCHES THE NETWORK. The journal is a local file; what happens
to a bundle is the user's call, as it always was.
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
import datetime as dt
import json
import os
import re
import sys
import threading
import traceback

try:
    import fb_recipes
except ImportError:                                    # noqa: BLE001
    fb_recipes = None

# How much of the journal is kept. Two limits, because each answers a
# different failure: MAX_BYTES stops a loop that logs a warning per frame from
# filling the disk, and KEEP_LINES is what is left after a trim — enough to
# cover a long session and the one before it, small enough to read.
MAX_BYTES = 2 * 1024 * 1024
KEEP_LINES = 4000
# ...and the memory the app can show without reading the file back.
RING = 400

_LOCK = threading.RLock()
_RING = []
_INSTALLED = set()
_STATS = {"records": 0, "dropped": 0}

# A message repeated forever is one fact, not a thousand. The same (where,
# message) arriving again inside this many seconds is counted, not written;
# the count lands with the next distinct line.
_REPEAT_WINDOW_S = 60.0
_LAST = {"key": None, "at": 0.0, "n": 0}


# --- scrubbing -------------------------------------------------------------
# Each pattern keeps the shape of what it found (so "my key doesn't work" is
# still diagnosable) and drops the value. Broad on purpose, like fb_diag's
# denylist: a secret that is not matched is a secret that ships.
_SCRUBBERS = (
    # key=... / token: "..." / "api_key": "..." in prose, JSON or a query string
    (re.compile(r"""((?:api[_-]?key|access[_-]?key|secret|token|password|
                      passwd|credential|auth|bearer)
                     \s*["']?\s*[:=]\s*["']?)
                    ([^\s"'&,;}\]]{4,})""",
                re.IGNORECASE | re.VERBOSE), r"\1<redacted>"),
    # Anthropic keys carry their own prefix and show up in tracebacks
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "<redacted>"),
    # Authorization: Bearer <jwt-ish>
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
     "Bearer <redacted>"),
)


def scrub(text):
    """`text` with anything that looks like a credential taken out."""
    out = str(text or "")
    for rx, repl in _SCRUBBERS:
        try:
            out = rx.sub(repl, out)
        except Exception:                              # noqa: BLE001
            pass                                       # never fail on prose
    return out


# --- where the journal lives ----------------------------------------------
def path():
    """The journal file. Under the config directory beside settings.json, so
    it is in the place a user already knows to look and the place fb_diag
    already reads from."""
    base = (fb_recipes.config_dir() if fb_recipes is not None
            else os.path.join(os.path.expanduser("~"), ".config", "frostbyte"))
    return os.path.join(base, "errors.jsonl")


def _trim(fh_path):
    """Keep the TAIL. An old error explains less than a recent one, and a
    journal that stops accepting new lines when it fills is a journal that
    misses the failure someone is reporting."""
    try:
        with open(fh_path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        keep = lines[-KEEP_LINES:]
        with open(fh_path, "w", encoding="utf-8") as fh:
            fh.write(f'{{"t": "{dt.datetime.now().isoformat(timespec="seconds")}"'
                     f', "lvl": "NOTE", "where": "fb_errlog", "msg": '
                     f'"journal trimmed to the newest {len(keep)} entries"}}\n')
            fh.writelines(keep)
    except OSError:
        pass


# --- the one way in --------------------------------------------------------
def record(where, message, detail="", level="ERROR"):
    """File one thing that went wrong. Never raises, never blocks on anything
    but its own lock: this is called from exception handlers, from a logging
    handler and from Qt's message handler, and a journal that can throw is a
    crash inside the crash."""
    try:
        now = dt.datetime.now()
        entry = {"t": now.isoformat(timespec="seconds"),
                 "lvl": str(level or "ERROR").upper()[:8],
                 "where": scrub(str(where or "app"))[:120],
                 "msg": scrub(str(message or "")).strip()[:2000]}
        det = scrub(str(detail or "")).strip()
        if det:
            entry["detail"] = det[:8000]
        with _LOCK:
            _STATS["records"] += 1
            key = (entry["where"], entry["msg"])
            stamp = now.timestamp()
            if key == _LAST["key"] and stamp - _LAST["at"] < _REPEAT_WINDOW_S:
                # The same complaint again, at once. Counted; the count is
                # carried out by the next distinct line.
                _LAST["n"] += 1
                _LAST["at"] = stamp
                _STATS["dropped"] += 1
                return
            if _LAST["n"]:
                entry["after_repeats"] = _LAST["n"]
            _LAST.update(key=key, at=stamp, n=0)
            _RING.append(entry)
            del _RING[:-RING]
            _append(entry)
    except Exception:                                  # noqa: BLE001
        pass


def _append(entry):
    p = path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.exists(p) and os.path.getsize(p) > MAX_BYTES:
            _trim(p)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass                        # a journal is never worth a second error


def note_exception(exc_type, exc, tb, where="unhandled", level="CRASH"):
    """File a traceback the way record() files a sentence."""
    try:
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
    except Exception:                                  # noqa: BLE001
        detail = ""
    record(where, f"{getattr(exc_type, '__name__', exc_type)}: {exc}",
           detail=detail, level=level)


def is_teardown_race(exc_type, exc):
    """A callback that reached a Qt object mid-destruction: the RuntimeError
    PyQt raises for "wrapped C/C++ object of type X has been deleted". At
    shutdown that is expected. Closing the window deletes its children, a
    QProcess child's destructor kills the lane and emits finished, and the
    lane's handler calls back into a window that is half gone. It still gets
    filed, but as a WARNING, so Export Diagnostics does not call a clean
    close a crash."""
    return (isinstance(exc_type, type) and issubclass(exc_type, RuntimeError)
            and "has been deleted" in str(exc))


# --- reading it back -------------------------------------------------------
def entries(limit=None):
    """Every journalled entry, oldest first — the file, plus anything this
    session has in hand that the file could not take."""
    out = []
    try:
        with open(path(), "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    out.append({"t": "", "lvl": "RAW", "where": "journal",
                                "msg": line})
    except OSError:
        with _LOCK:
            out = list(_RING)
    return out[-limit:] if limit else out


def as_text(limit=None):
    """The journal as something a person reads — what goes in the bundle."""
    rows = entries(limit)
    if not rows:
        return "No errors or warnings have been recorded.\n"
    out = []
    for e in rows:
        head = (f"{e.get('t', ''):<20} {str(e.get('lvl', '')):<8} "
                f"[{e.get('where', '')}] {e.get('msg', '')}")
        if e.get("after_repeats"):
            head += f"  (the line before it repeated {e['after_repeats']}x)"
        out.append(head)
        det = e.get("detail")
        if det:
            out += ["      " + ln for ln in str(det).splitlines()]
    return "\n".join(out) + "\n"


def summary():
    """One line per level, for report.txt — 'how bad is it' at a glance."""
    rows = entries()
    if not rows:
        return "  none recorded"
    counts = {}
    for e in rows:
        counts[str(e.get("lvl", "?"))] = counts.get(str(e.get("lvl", "?")), 0) + 1
    span = f"{rows[0].get('t', '?')} .. {rows[-1].get('t', '?')}"
    return ("\n".join(f"  {lvl:<8} {n}" for lvl, n in sorted(counts.items()))
            + f"\n  spanning {span}")


def clear():
    """Start a fresh journal — after a bundle has been sent, say."""
    with _LOCK:
        _RING.clear()
        _LAST.update(key=None, at=0.0, n=0)
        try:
            os.remove(path())
        except OSError:
            pass


# --- the hooks -------------------------------------------------------------
def install_logging(level=None):
    """Send every WARNING-or-worse logging record to the journal.

    THE STDERR HANDLER IS NOT OPTIONAL. With no handlers on the root logger,
    Python falls back to `logging.lastResort`, which prints WARNING+ to stderr
    as the bare message — which is what this app's terminal output HAS BEEN,
    since nothing here calls basicConfig. Adding a handler of our own turns
    that fallback off, so the terminal would go quiet the day the journal
    arrived. One is added back, with the same bare format, so the terminal
    shows exactly what it always did.
    """
    import logging
    if "logging" in _INSTALLED:
        return
    level = logging.WARNING if level is None else level
    root = logging.getLogger()
    # A module-scope logging.disable(CRITICAL) (a test module, a quiet child
    # that imported one) is process-wide and sits above every handler: with
    # it left standing the journal would ship empty. The journal is the
    # reason to lift it.
    if logging.root.manager.disable > level:
        logging.disable(logging.NOTSET)

    class _Journal(logging.Handler):
        def emit(self, rec):
            try:
                detail = ""
                if rec.exc_info:
                    detail = "".join(traceback.format_exception(*rec.exc_info))
                record(rec.name if rec.name != "root" else
                       f"{os.path.basename(rec.pathname)}:{rec.lineno}",
                       rec.getMessage(), detail=detail, level=rec.levelname)
            except Exception:                          # noqa: BLE001
                pass

    root.addHandler(_Journal(level=level))
    # ...and the terminal, exactly as lastResort had it.
    stream = logging.StreamHandler()
    stream.setLevel(level)
    stream.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(stream)
    if root.level > level:
        root.setLevel(level)
    _INSTALLED.add("logging")


def install_excepthook():
    """Journal every unhandled exception, then hand it on to whatever hook
    was already there — frostbyte_gui installs one that keeps the app alive
    (install_qt_excepthook), and this must not replace it."""
    if "excepthook" in _INSTALLED:
        return
    previous = sys.excepthook

    def _hook(exc_type, exc, tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            note_exception(exc_type, exc, tb, where="unhandled")
        previous(exc_type, exc, tb)

    sys.excepthook = _hook
    _INSTALLED.add("excepthook")


def install_threading_hook():
    """...and the same for a thread that dies. A worker thread's traceback
    goes to stderr and nowhere else by default, which for a background lane
    means nowhere at all."""
    if "threading" in _INSTALLED or not hasattr(threading, "excepthook"):
        return
    previous = threading.excepthook

    def _hook(args):
        if not issubclass(args.exc_type, SystemExit):
            note_exception(args.exc_type, args.exc_value, args.exc_traceback,
                           where=f"thread {getattr(args.thread, 'name', '?')}")
        previous(args)

    threading.excepthook = _hook
    _INSTALLED.add("threading")


def install_qt_handler():
    """Qt's own critical and fatal messages.

    Warnings are deliberately left out: QtWebEngine narrates at warning level
    per page load, and a journal that is 95% "js console" is one nobody reads
    to the end.
    """
    if "qt" in _INSTALLED:
        return
    try:
        from PyQt6.QtCore import (qInstallMessageHandler, QtMsgType)
    except Exception:                                  # noqa: BLE001
        return
    previous = [None]

    def _handler(mode, context, message):
        try:
            if mode in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                where = "Qt"
                fn = getattr(context, "file", None)
                if fn:
                    where = f"Qt {os.path.basename(str(fn))}:" \
                            f"{getattr(context, 'line', 0)}"
                record(where, message,
                       level="FATAL" if mode == QtMsgType.QtFatalMsg
                       else "ERROR")
        except Exception:                              # noqa: BLE001
            pass
        if callable(previous[0]):
            previous[0](mode, context, message)

    previous[0] = qInstallMessageHandler(_handler)
    _INSTALLED.add("qt")


def note_session():
    """Mark where one run of the app starts.

    The journal outlives the process, so a bundle routinely spans three or
    four launches. Without a line between them, a warning from Tuesday's
    build reads as if it came from the one being reported — and which version
    it came out of is the first thing anyone asks."""
    try:
        import platform
        try:
            import fb_version
            ver = fb_version.version() or "dev"
        except Exception:                              # noqa: BLE001
            ver = "dev"
        record("fb_errlog", f"session started — FrostByte {ver} on "
                            f"{platform.platform()}, python "
                            f"{sys.version.split()[0]}", level="NOTE")
    except Exception:                                  # noqa: BLE001
        pass


def install():
    """All four, in the order that matters least. Idempotent, so a test or a
    second entry point can call it without doubling every line."""
    first = "logging" not in _INSTALLED
    install_logging()
    install_excepthook()
    install_threading_hook()
    install_qt_handler()
    if first:
        note_session()


if __name__ == "__main__":                             # read it from a terminal
    if len(sys.argv) > 1 and sys.argv[1] == "clear":
        clear()
        print("journal cleared")
    else:
        print(f"journal: {path()}")
        print(summary())
        print()
        print(as_text(limit=50), end="")

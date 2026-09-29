"""fb_watchdog.py — keep a record of how FrostByte died, and make sure it can.

Three failures with one root cause: when the GUI stops answering there is
nothing on disk that says why, and no polite way to end it.

  * NOTHING TO READ. A relaunched instance is detached from the terminal that
    started it — fb_relaunch.spawn() passes start_new_session=True so the new
    build survives the old one exiting — so its stdout and stderr point at a
    pty that dies with the window the user closes. Measured on a wedged
    instance: fds 0/1/2 all read `/dev/pts/0 (deleted)`. Every print, every Qt
    warning and every traceback that instance produced went into a dead
    terminal.

  * NOTHING TO ASK. The GUI installed no faulthandler, so a main thread stuck
    in C++ could not be made to say where. The only tool that worked was
    `sudo py-spy dump`, which needs a password the user may not be at the desk
    to type.

  * NOTHING TO KILL IT WITH POLITELY. That same detachment puts the process in
    its own session, so Ctrl-C never reaches it (Ctrl-C signals the terminal's
    foreground process group, which this process left) and closing the window
    never reaches it either (SIGHUP goes to the pty's session, and it is not in
    it). `kill` worked only because no handler was installed — the default
    action did it.

THE ORDER OF THE DAY. That last point is a trap for this module, and the
reason it is written the way it is: naively installing a Python SIGTERM
handler that calls app.quit() would REMOVE the one thing that reliably worked.
A Python-level handler runs between bytecodes, and a wedged main thread never
gets between two bytecodes; a queued quit() needs an event loop that is by
definition not turning. The app would have become genuinely unkillable.

So the handler here never relies on the wedged thread:

    signal -> (C level) a byte on a socketpair -> a plain daemon thread

The reaper thread is ordinary Python and is never the thread that is stuck, so
it always runs. It asks Qt to close, and then it does NOT trust the answer: if
the process is still alive `grace` seconds later, it dumps every thread's
Python stack to the log and takes the process group down. A second signal skips
the waiting. The result is strictly better than the default action — the app
closes cleanly when it can, dies when it cannot, and either way leaves a
traceback behind saying which.

Everything here is guarded: no failure in this module may stop the GUI from
starting, and none of it installs anything when imported rather than run.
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

import faulthandler
import os
import signal
import socket
import sys
import threading
import time
import datetime as dt

# How many previous runs' logs to keep beside the current one.
KEEP_LOGS = 5

# The live log's size cap. Rotation is per launch, so a session that runs for
# days (or a memory watch dumping stacks) grew one file without limit. Past
# this, the log is copy-truncated into the generations, like any rota log.
LOG_CAP_MB = 50
LOG_CAP_CHECK_S = 60

_LOG_FP = None
_LOG_PATH = ""
_STDIO_CAPTURED = False
_INSTALLED = False
_PINNED_SOCKETS = ()        # a GC'd socketpair closes the wakeup fd: keep refs
_QUIT = threading.Event()   # a watched signal asked FrostByte to close
_CAP_LOCK = threading.Lock()  # one log rotation at a time; see cap_log

# The signals worth catching. SIGHUP included deliberately: an instance still
# attached to a terminal SHOULD go down with it, and going down cleanly beats
# being killed mid-write -- unless whoever started it asked otherwise; see
# install_signals on a signal that arrives already ignored.
_WATCHED = tuple(s for s in (getattr(signal, n, None)
                             for n in ("SIGINT", "SIGTERM", "SIGHUP"))
                 if s is not None)


def _stamp():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _signame(num):
    try:
        return signal.Signals(num).name
    except ValueError:
        return "signal %d" % num


def _config_dir():
    """The per-user config dir — fb_recipes owns the definition.

    Imported here rather than at module scope because this module is loaded
    before anything else in the app and must not drag a dependency into that
    position; the inline fallback keeps it working if fb_recipes is missing.
    """
    try:
        import fb_recipes
        return fb_recipes.config_dir()
    except Exception:
        if sys.platform.startswith("win"):
            base = os.environ.get("APPDATA") or os.path.expanduser("~")
        elif sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~"), "Library",
                                "Application Support")
        else:
            base = os.environ.get("XDG_CONFIG_HOME") or \
                os.path.join(os.path.expanduser("~"), ".config")
        d = os.path.join(base, "frostbyte")
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            d = os.path.abspath(".")
        return d


def _rotate(path, keep=KEEP_LOGS):
    """frostbyte.log -> .1 -> .2 ... so the run that wedged is still there
    after the restart that follows it."""
    if not os.path.exists(path):
        return
    try:
        oldest = "%s.%d" % (path, keep)
        if os.path.exists(oldest):
            os.remove(oldest)
        for n in range(keep - 1, 0, -1):
            src = "%s.%d" % (path, n)
            if os.path.exists(src):
                os.replace(src, "%s.%d" % (path, n + 1))
        os.replace(path, path + ".1")
    except OSError:
        pass            # a log we cannot rotate is not worth failing over


_HEADER = "=== FrostByte "


def _header_only(path, limit=16 * 1024):
    """True when `path` holds nothing but launch headers.

    That is what a run with a terminal leaves behind: its output went to the
    terminal, so the file got the header and nothing else. Rotating one of
    those spent a generation on 64 bytes, and five quick relaunches (a proof
    run, a capped launch, a dev launch) pushed the log of the run that wedged
    off the end -- the one log this module exists to keep."""
    try:
        if os.path.getsize(path) > limit:
            return False
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]
    except OSError:
        return False
    return all(ln.startswith(_HEADER) for ln in lines)


def log_path():
    """Where this run is writing, or "" if the log could not be opened."""
    return _LOG_PATH


def log_file():
    """Where open_log() writes -- and so where the LAST launch wrote, until
    open_log() rotates it to .1."""
    return os.path.join(_config_dir(), "logs", "frostbyte.log")


def open_log():
    """Open (and rotate) this run's log. Idempotent; returns the path or ""."""
    global _LOG_FP, _LOG_PATH
    if _LOG_FP is not None:
        return _LOG_PATH
    try:
        path = log_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if _header_only(path):
            # Nothing but a previous launch's header: reuse the file rather
            # than spend a generation on it.
            open(path, "w").close()
        else:
            _rotate(path)
        # Line buffered on purpose: a block-buffered log loses its last and
        # most interesting 8KB exactly when the process is killed.
        fp = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    except Exception:
        return ""
    _LOG_FP, _LOG_PATH = fp, path
    try:
        fp.write("\n%s%s  pid=%d  %s\n"
                 % (_HEADER, _stamp(), os.getpid(), " ".join(sys.argv[:3])))
    except Exception:
        pass
    return _LOG_PATH


def cap_log(max_mb=LOG_CAP_MB):
    """Copy-truncate this run's log into the generations once it is larger
    than `max_mb`. Returns True if it did.

    Copy-truncate, not a rename, because fds 1 and 2 are dup2'd onto the file
    (capture_stdio): they follow the inode, and every write after a rename
    would land in the rotated copy. The file is open for append, so writes
    after the truncate start again at the top. The part of the run that moved
    is frostbyte.log.1, and a header line says so.

    Two threads call this (the log-cap thread, and the memory watch right
    after a dump); one rotation at a time, and a caller that finds another
    one under way simply leaves it to finish."""
    if _LOG_FP is None or not _LOG_PATH:
        return False
    if not _CAP_LOCK.acquire(blocking=False):
        return False
    try:
        return _cap_log_locked(max_mb)
    finally:
        _CAP_LOCK.release()


def _cap_log_locked(max_mb):
    try:
        if os.fstat(_LOG_FP.fileno()).st_size <= max_mb * 2 ** 20:
            return False
        _LOG_FP.flush()
        import fb_logrotate
        if not fb_logrotate.rotate(_LOG_PATH, max_mb=max_mb, keep=KEEP_LOGS):
            return False
    except Exception:
        return False
    try:
        _LOG_FP.write("\n=== FrostByte %s  pid=%d  continued (the earlier part of "
                      "this run is %s.1)\n"
                      % (_stamp(), os.getpid(), os.path.basename(_LOG_PATH)))
    except Exception:
        pass
    return True


def _start_log_cap():
    """A daemon thread that keeps the captured log under LOG_CAP_MB."""
    def _run():
        while True:
            time.sleep(LOG_CAP_CHECK_S)
            cap_log()
    try:
        threading.Thread(target=_run, name="fb-logcap", daemon=True).start()
    except Exception:
        pass


def _has_terminal():
    """Is there a terminal a human might actually be reading?

    Not `isatty`: the question is whether this process still has a CONTROLLING
    terminal, which is precisely what setsid() takes away and precisely what
    separates a dev run from a relaunched one. Opening /dev/tty is the direct
    test — it fails with ENXIO when there is no controlling terminal, which is
    the detached case even though the pty's fds are still nominally open.
    """
    if os.name == "nt":
        try:
            return bool(sys.__stdout__ is not None and sys.__stdout__.isatty())
        except Exception:
            return False
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return False
    os.close(fd)
    return True


def capture_stdio(force=False):
    """Point stdout/stderr at the log when there is no terminal to print to.

    Left alone when a terminal is there — the dev tree's console is where the
    output belongs, and quietly swallowing it would be its own bug. Redirected
    at the FILE DESCRIPTOR, not by swapping sys.stdout, so that Qt's and
    Chromium's own writes to fd 2 land in the log too; they are the half of the
    output that a Python-level tee would miss.

    Qt only writes to fd 2 when it believes a console is attached. On Windows
    under pythonw (how the .exe starts) there is none, and Qt's default
    message handler sends every warning -- a WebEngine page's JS errors
    included -- to OutputDebugString, where no log ever sees it. So a capture
    also sets QT_FORCE_STDERR_LOGGING before the QApplication exists (Qt reads
    it once), which keeps those lines in the log on every platform. Reasoned
    from the Qt and UCRT sources; not yet run on Windows.
    """
    global _STDIO_CAPTURED
    if _STDIO_CAPTURED or (not force and _has_terminal()):
        return ""
    if not open_log():
        return ""
    try:
        fd = _LOG_FP.fileno()
        os.dup2(fd, 1)
        os.dup2(fd, 2)
    except OSError:
        return ""
    os.environ.setdefault("QT_FORCE_STDERR_LOGGING", "1")
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        try:
            if stream is None:
                # pythonw / a fully detached start: there is no wrapper at all.
                setattr(sys, name, os.fdopen(1 if name == "stdout" else 2, "w",
                                             encoding="utf-8",
                                             errors="replace", buffering=1))
            elif hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace",
                                   line_buffering=True)
        except Exception:
            pass
    _STDIO_CAPTURED = True
    return _LOG_PATH


def install_faulthandler():
    """Fatal signals write a Python traceback; SIGUSR1 dumps on demand.

    `kill -USR1 <pid>` on a wedged FrostByte appends every thread's Python
    stack to the log — no debugger, no ptrace, no password. That is the tool
    that was missing when the main thread was found spinning at 100% with
    nothing to say about where.
    """
    if not open_log():
        return ""
    try:
        faulthandler.enable(file=_LOG_FP, all_threads=True)
    except Exception:
        pass
    sig = getattr(signal, "SIGUSR1", None)
    if sig is not None:
        try:
            faulthandler.register(sig, file=_LOG_FP, all_threads=True,
                                  chain=False)
        except Exception:
            pass
    return _LOG_PATH


def dump_stacks(note=""):
    """Every thread's Python stack, into the log."""
    if _LOG_FP is None:
        return
    try:
        _LOG_FP.write("\n--- %s  %s ---\n" % (_stamp(), note))
        _LOG_FP.flush()
        faulthandler.dump_traceback(file=_LOG_FP, all_threads=True)
        _LOG_FP.flush()
    except Exception:
        pass


def _note(msg):
    line = "[FrostByte] %s %s" % (_stamp(), msg)
    try:
        print(line, file=sys.stderr, flush=True)
    except Exception:
        pass
    # When stdio is captured, stderr IS the log — printing again would double it.
    if _LOG_FP is not None and not _STDIO_CAPTURED:
        try:
            _LOG_FP.write(line + "\n")
            _LOG_FP.flush()
        except Exception:
            pass


def kill_descendants():
    """SIGKILL every process this one started, however deep, and nothing else.
    Returns True if it could tell which those were.

    Ownership used to be inferred from the process group, which is wrong both
    ways. Started from the desktop menu, the app shares the session manager's
    group, so it never led one and the forced exit stranded every lane and
    render. Started through Restart, it does lead its group -- and so does
    anything xdg-open handed a file to (gio starts the viewer in the caller's
    group), so the forced exit took the user's video player or PDF viewer down
    with it. The process TREE is the honest answer: what is still our
    descendant we started, and a viewer whose launcher already returned has
    been reparented away. The list is taken before anything dies, because a
    killed parent's children are reparented too. psutil works the same on
    Windows, which has no process groups to signal."""
    try:
        import psutil
        victims = psutil.Process().children(recursive=True)
    except Exception:
        return False
    for proc in victims:
        try:
            proc.kill()
        except Exception:
            pass
    return True


def _die(why):
    """Last resort: say why, leave the stacks behind, and go — with the
    children, so a forced exit never strands the QtWebEngine renderers or a
    half-finished fb_globe_overlays run."""
    _note("%s — dumping stacks and exiting now" % why)
    lastrun = sys.modules.get("fb_lastrun")
    if lastrun is not None:
        try:
            lastrun.forced(why)
        except Exception:
            pass
    dump_stacks("forced exit: %s" % why)
    try:
        if _LOG_FP is not None:
            _LOG_FP.flush()
            os.fsync(_LOG_FP.fileno())
    except Exception:
        pass
    try:
        if not kill_descendants():
            # No psutil: fall back to the group, and only when we LEAD it
            # (after start_new_session we do). Sharing a group makes it
            # someone else's to kill, so then we just leave.
            if hasattr(os, "killpg") and os.getpgid(0) == os.getpid():
                os.killpg(0, signal.SIGKILL)
    except Exception:
        pass
    os._exit(1)


def quit_requested():
    """True once a watched signal has asked FrostByte to close.

    For the boot window. Its waits run nested event loops BEFORE app.exec(),
    and in Qt 6 QCoreApplication.quit() does nothing until exec() is running,
    so the quit the reaper queues is dropped there: a logout during a cold
    start sat out the whole grace period and was SIGKILLed with a stack dump.
    fb_splash polls this beside its own cancel flag and unwinds the boot."""
    return _QUIT.is_set()


def _ask_qt_to_quit(app):
    """Thread-safe quit request. invokeMethod queues it onto the GUI thread;
    calling app.quit() from here directly would not be safe.

    With a main window registered (end_with) the request CLOSES that window
    instead, and end_with ends the app. In Qt 6, quit() closes the windows in
    no set order and gives up at the first one that refuses, and a popped-out
    radar pane refuses every close (it goes back to its tab instead). With the
    pane closed ahead of the launcher, a logout sat out the whole grace period
    and was SIGKILLed with the session unsaved. The launcher's own closeEvent
    runs first this way, and it is the one that saves."""
    try:
        from PyQt6.QtCore import QMetaObject, Qt
        win = main_window()
        if win is not None:
            QMetaObject.invokeMethod(win, "close",
                                     Qt.ConnectionType.QueuedConnection)
        else:
            QMetaObject.invokeMethod(app, "quit",
                                     Qt.ConnectionType.QueuedConnection)
        return True
    except Exception:
        return False


# The window whose close ends FrostByte, and the filter watching it. Kept at
# module scope: an event filter nobody references is collected, and then it
# watches nothing.
_END_WITH = None
_CLOSING = threading.Event()


def end_with(window, app):
    """Closing `window` ends FrostByte: always, at once, whatever else is up.

    Qt's own rule (quitOnLastWindowClosed) is the wrong thing for a launcher
    to trust. On 2026-09-21 an installed 0.5.4 ran for two hours after Evan
    closed its window, invisible, building storm trackers, globe refreshes and
    forecast frames until a SIGTERM ended it. Measured on Qt 6.11
    (test_app_exit.py):

    * it never fires while a window WITHOUT a parent is visible, even a
      minimized one, or the crash handler's own "Something went wrong" box;
    * the quit it arranges is a POSTED event, and Qt throws it away again if
      any window at all is shown before it is delivered: a tooltip, a message
      box, a pane popping back into its tab. Nothing asks a second time. Qt
      only checks when a top-level window closes, and none is left to close.

    So the window's own Close decides. An event filter sees it, and one turn
    of the event loop later -- closeEvent can still refuse (a folder move asks
    first) -- a window that is no longer visible means the close went through.
    Every other window is then closed through its own closeEvent (a
    popped-out pane goes home, the Live Sky stops its render thread) and the
    event loop is told to exit. exit(), never quit(): in Qt 6 quit() is a
    request that any window's closeEvent can turn down.

    Call it just before app.exec(), not while the boot splash is up: exit()
    outside exec() makes every nested event loop return at once until exec()
    starts (measured), which would cut the boot's waits short.
    """
    global _END_WITH
    try:
        import weakref
        from PyQt6.QtCore import QObject, QEvent, QTimer
    except Exception:
        return False

    class _EndWith(QObject):
        def __init__(self):
            super().__init__()
            self.window = weakref.ref(window)
            self.app = app

        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Close and not _CLOSING.is_set():
                QTimer.singleShot(0, self._after_close)
            return False

        def _after_close(self):
            win = self.window()
            try:
                if win is not None and win.isVisible():
                    return                  # closeEvent said no
            except RuntimeError:
                pass                        # already destroyed: closed
            _CLOSING.set()
            try:
                self.app.closeAllWindows()
            except Exception:
                pass
            self.app.exit(0)

    try:
        watcher = _EndWith()
        window.installEventFilter(watcher)
    except Exception:
        return False
    _END_WITH = watcher
    return True


def main_window():
    """The window end_with was given, while it exists; else None."""
    watcher = _END_WITH
    if watcher is None:
        return None
    return watcher.window()


def closing():
    """True once FrostByte is on its way out: the main window is closed (or
    gone), a watched signal asked it to close, or the event loop has returned
    (mark_closing). The crash handler reads it, because a modal box that late
    is the one thing that can hold the process open. GUI thread only."""
    if _CLOSING.is_set() or _QUIT.is_set():
        return True
    win = main_window()
    try:
        # Hidden means closed: end_with is registered after the boot, and
        # nothing in the app hides the launcher any other way. This covers
        # the one event-loop turn between the close and end_with's exit.
        return win is not None and not win.isVisible()
    except RuntimeError:
        return True                         # the launcher is already gone


def mark_closing():
    """Say the event loop is over. Called by __main__ once app.exec() returns."""
    _CLOSING.set()


def install_signals(app, grace=8.0):
    """SIGINT/SIGTERM/SIGHUP close FrostByte, and always end it.

    Returns True when the handler is in place. POSIX only — the whole problem
    is POSIX-shaped, and set_wakeup_fd's Windows form needs a socket handle
    rather than an fd.
    """
    global _INSTALLED, _PINNED_SOCKETS
    if _INSTALLED or os.name == "nt" or not _WATCHED:
        return False
    try:
        r, w = socket.socketpair()
        r.setblocking(True)
        w.setblocking(False)
        # The C-level handler writes the signal number here. This is the part
        # that works while the main thread is wedged: it happens in the kernel's
        # delivery path, not in the interpreter.
        signal.set_wakeup_fd(w.fileno(), warn_on_full_buffer=False)

        def _noop(_signum, _frame):
            """Nothing to do here, and that is the point.

            set_wakeup_fd only writes for signals that have a PYTHON handler
            installed, so one must exist; but anything it did would have to
            wait for the interpreter, which is the wait we are avoiding. The
            reaper thread does the work.
            """

        for s in _WATCHED:
            # A signal that is already ignored was ignored ON PURPOSE by
            # whoever started us: `nohup` sets SIGHUP to SIG_IGN, a shell's
            # background job ignores SIGINT. Installing a handler would undo
            # that, and `nohup python3 frostbyte_gui.py &` closed with its
            # terminal. The POSIX convention is to leave those alone.
            if signal.getsignal(s) is signal.SIG_IGN:
                continue
            signal.signal(s, _noop)
    except Exception as e:                                     # noqa: BLE001
        _note("signal handler unavailable: %r" % (e,))
        return False
    _PINNED_SOCKETS = (r, w)

    def _force_after(seconds, name):
        # If the clean quit works, the process exits and this daemon thread
        # goes with it — the sleep returning IS the failure signal.
        time.sleep(seconds)
        _die("%s: still here %.0fs after being asked to close" % (name, seconds))

    def _reaper():
        first = True
        while True:
            try:
                data = r.recv(1)
            except OSError:
                return
            if not data:
                return
            num = data[0]
            if num not in _WATCHED:
                continue          # set_wakeup_fd carries every signal, not ours
            name = _signame(num)
            if first:
                first = False
                _note("%s — closing FrostByte (send it again to force)" % name)
                _QUIT.set()
                if not _ask_qt_to_quit(app):
                    _die("%s: no Qt application to close" % name)
                threading.Thread(target=_force_after, args=(grace, name),
                                 name="fb-force", daemon=True).start()
            else:
                _die("%s again" % name)

    threading.Thread(target=_reaper, name="fb-signals", daemon=True).start()
    _INSTALLED = True
    return True


def install_early():
    """stdio + faulthandler, before anything else has printed a word.

    First of all, fb_lastrun reads the LAST launch's record: a launch that
    died on the loading screen gets its report written from this log while
    the log is still frostbyte.log, before open_log() rotates it away."""
    try:
        import fb_lastrun
        fb_lastrun.begin(log_file())
    except Exception:
        fb_lastrun = None
    open_log()
    if capture_stdio():
        # Only a captured log is where the output goes; a terminal run's log
        # holds a header and the odd note.
        _start_log_cap()
    install_faulthandler()
    if fb_lastrun is not None:
        try:
            fb_lastrun.announce()           # this machine, atop the log
        except Exception:
            pass
    return _LOG_PATH

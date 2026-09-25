"""fb_relaunch.py — start FrostByte again from whatever is on disk right now.

WHY THIS EXISTS. Every way FrostByte gets updated writes new files under a
running process that will never read them: `dpkg -i` replaces /opt/frostbyte,
the Inno installer replaces %LOCALAPPDATA%\\FrostByte, and a dev checkout
changes the tree the app was launched from. Python imported the old modules at
startup and holds them for the life of the process, so the new build does
nothing at all until the app is stopped and started again — and the app gives
you no way to do that from inside it. Quitting and finding the launcher again
also throws away the session: the pickers you had set, which maps were popped
out, which products were recent. All of that is saved on close and restored on
launch, so a restart that goes out through the normal close path keeps it. That
is the whole feature: same session, new code.

WHAT IT DOES NOT DO. It does not download, install, unpack or verify anything —
see fb_updates for the same boundary and the same reason. The user installs the
new .deb/.exe (or pulls the dev tree) their own way; this only starts the app
again afterwards, which is the one step they cannot do from inside the app.

THE LAUNCHER IS PREFERRED OVER `sys.executable`, and that is the point rather
than a detail. Both installed launchers do real work before they reach Python:
they set FROSTBYTE_HOME, force PYTHONNOUSERSITE, and — on Windows — build the
PATH that lets the conda env find eccodes/PROJ/GDAL at all, plus the eccodes
definition paths. Re-running `sys.executable` inherits the environment THIS
process was started with, which is the OLD launcher's decisions. If an update
moves the env or adds a library directory, only going back through the launcher
picks that up, and a build that has to be launched twice to work is exactly the
failure this feature exists to avoid. The launchers export FROSTBYTE_LAUNCHER
for this, so nothing has to be guessed; the path guesses below are only for
installs that predate that.

NOTHING OVERLAPS, DELIBERATELY. The GUI keeps a persistent on-disk
QWebEngineProfile (the Weather School's progress lives in it), and Chromium
takes a lock on that directory. Two FrostBytes pointed at one profile is a
fight over that lock, so the new process must not start until the old one is
gone. `spawn()` is therefore called AFTER Qt has shut down, from the bottom of
frostbyte_gui's __main__ — not from the button handler.

WHY NOT os.execv. It looks like the right primitive (the image is replaced, so
there is no overlap by construction) and is the wrong one here: QtWebEngine
leaves zygote and renderer children that would be re-parented onto a process
image that has no idea it is supposed to reap them, and Windows has no real
execv — Python emulates it by spawning and exiting, which is what this module
does explicitly and with the flags a detached GUI child actually needs.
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
import subprocess
import sys

try:
    import fb_version
except Exception:                                        # noqa: BLE001
    fb_version = None

# Set in the child's environment so the new instance can say, in one status
# line, that it came up from a restart rather than from a cold launch. Read and
# popped by the GUI so nothing further down the tree inherits it.
RELAUNCHED_ENV = "FROSTBYTE_RELAUNCHED"

# The version at the moment this module was first imported — i.e. the build the
# running process actually loaded. fb_version.version() re-reads VERSION off
# disk on every call, so once an installer has written a new tree underneath us
# the running app already reports the NEW number; without this snapshot there
# is nothing left to compare it against. Imported by frostbyte_gui at startup,
# which is what makes "at import" mean "at launch".
VERSION_AT_LAUNCH = (fb_version.version() if fb_version else None)

# The arguments FrostByte was started with, kept before Qt or anything else can
# rewrite sys.argv. Both launchers forward "$@"/%*, so a restart forwards them
# too and the app comes back the way it was started.
ARGS_AT_LAUNCH = list(sys.argv[1:])


def app_dir():
    """The directory the app's source lives in — where an update writes.

    Same rule fb_paths uses (FROSTBYTE_HOME when a launcher set one, else this
    file's own directory), spelled out here rather than imported so this module
    stays testable on its own.
    """
    return os.environ.get("FROSTBYTE_HOME") or \
        _fb_sources.ROOT


def gui_script():
    """Absolute path to the GUI entry point, rebuilt from app_dir() each call.

    Not remembered from sys.argv[0], which may be a path relative to a working
    directory nobody kept, and not remembered at all — an update rewrites this
    file in place, and the whole point is to run the one that is there now.
    """
    return os.path.join(app_dir(), "frostbyte_gui.py")


def _runnable(path):
    """True when `path` is a file this module could actually start.

    A .bat/.cmd carries no execute bit and never needs one — it is handed to
    the command processor, not exec'd — so the bit is only required of the
    shell script. Checked rather than assumed because the fallback (start the
    interpreter directly) is a working app, and launching nothing is not: a
    launcher that has been deleted, or shipped without its mode, must not take
    the restart down with it.
    """
    if not os.path.isfile(path):
        return False
    if path.lower().endswith((".bat", ".cmd")):
        return True
    return os.name == "nt" or os.access(path, os.X_OK)


def launcher():
    """The installed launcher script, or None on a dev checkout.

    FROSTBYTE_LAUNCHER is authoritative when the launcher exported it. The
    candidates after it are the known install layouts, in the order they are
    distinguishable, so an install made before launchers exported anything is
    still restarted through its launcher rather than around it:

        /opt/frostbyte/app        -> /opt/frostbyte/frostbyte        (.deb)
        <root>\\app               -> <root>\\launch.bat              (Inno)
        <prefix>/share/frostbyte  -> <prefix>/bin/frostbyte          (constructor)
        <prefix>\\share\\frostbyte -> <prefix>\\Scripts\\frostbyte.bat (constructor)
    """
    named = (os.environ.get("FROSTBYTE_LAUNCHER") or "").strip()
    if named and _runnable(named):
        return os.path.abspath(named)
    home = os.environ.get("FROSTBYTE_HOME")
    if not home:
        return None                 # dev tree: there is no launcher to prefer
    up = os.path.dirname(os.path.abspath(home))
    up2 = os.path.dirname(up)
    for cand in (os.path.join(up, "frostbyte"),
                 os.path.join(up, "launch.bat"),
                 os.path.join(up, "launch.sh"),
                 os.path.join(up2, "bin", "frostbyte"),
                 os.path.join(up2, "Scripts", "frostbyte.bat"),
                 os.path.join(up2, "Scripts", "launch.bat")):
        if _runnable(cand):
            return cand
    return None


def command(args=None):
    """The argv that starts FrostByte again. Never raises.

    Through the installed launcher when there is one (see the module notes),
    otherwise the interpreter that is running us against the GUI script — which
    is the dev-tree case, and there `sys.executable` IS the environment.

    A .bat is run through the command processor explicitly rather than left to
    CreateProcess's own batch handling, so the call is the same shape whatever
    the launcher turns out to be.
    """
    args = list(ARGS_AT_LAUNCH if args is None else args)
    lnc = launcher()
    if lnc:
        if lnc.lower().endswith((".bat", ".cmd")):
            comspec = os.environ.get("COMSPEC") or "cmd.exe"
            return [comspec, "/c", lnc] + args
        return [lnc] + args
    # -s mirrors both launchers: ignore ~/.local (or %APPDATA%) site-packages so
    # a user's own install of tropycal/cartopy cannot shadow the bundled one.
    # Taken from the running interpreter's flags rather than hardcoded, so a
    # dev run that deliberately left it off is reproduced as it was.
    flags = ["-s"] if sys.flags.no_user_site else []
    return [sys.executable] + flags + [gui_script()] + args


def describe():
    """One short line naming what a restart will run, for the confirm dialog.

    Built from the same resolution `command()` uses rather than by reading an
    argv back, so the dialog cannot name one thing while the spawn runs
    another. Takes no command for that reason.
    """
    lnc = launcher()
    if lnc:
        return lnc
    cmd = command()
    return f"{os.path.basename(cmd[0])} {os.path.basename(gui_script())}".strip()


def newer_build_on_disk():
    """(launched_version, on_disk_version) when an update has already landed.

    None when they match, when either is unreadable, or when there is no
    fb_version — i.e. this only ever speaks up to report a real difference. A
    dev tree usually does NOT move VERSION, so "no difference" is not "nothing
    to pick up"; the caller must not word it that way.
    """
    if fb_version is None:
        return None
    now = fb_version.version()
    was = VERSION_AT_LAUNCH
    if not now or not was or now == was:
        return None
    return (was, now)


def child_env(env=None):
    """The environment for the new instance: ours, plus the restart marker."""
    out = dict(os.environ if env is None else env)
    out[RELAUNCHED_ENV] = "1"
    return out


def took_restart_marker():
    """True once, in a process that was started by spawn().

    Popped rather than read: every product render this app spawns inherits the
    environment, and none of them is a restarted FrostByte.
    """
    return os.environ.pop(RELAUNCHED_ENV, "") == "1"


def spawn(cmd=None, cwd=None, env=None):
    """Start the new instance, detached, and return its Popen.

    Detached in the OS sense on both platforms: the child must survive this
    process exiting a moment later, must not take our SIGINT/Ctrl-C, and must
    not be waited on by anyone. Raises RuntimeError with something a user can
    act on when the thing it would run is not there — which is what a
    half-finished install looks like from here.
    """
    if cmd is None:
        # What must exist is what command() would pick, which is knowable
        # without parsing an argv that also carries pass-through arguments.
        # An explicitly supplied cmd is the caller's to vouch for.
        cmd = command()
        target = launcher() or gui_script()
        if not os.path.exists(target):
            raise RuntimeError(f"nothing to start — {target} is missing")
    else:
        cmd = list(cmd)
    if cwd is None:
        # The launchers cd here before running Python because the GUI starts
        # its product scripts by relative name; the direct-python path has to
        # honor the same contract.
        cwd = app_dir()
    kw = {}
    if os.name == "nt":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        kw["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, cwd=cwd, env=child_env(env), **kw)

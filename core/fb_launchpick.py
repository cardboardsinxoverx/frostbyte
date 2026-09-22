"""fb_launchpick.py — which copy of FrostByte the launcher starts.

WHY THIS EXISTS. An app update (fb_appupdate) never writes into the installed
tree: /opt/frostbyte/app is root's, and on Windows the installer owns
<install dir>\\app and rewrites it on every upgrade. Updates land in a versions
folder of their own instead, and on every launch something has to decide
whether to start one of those or the installed copy. That is this file, and
nothing else.

IT RUNS FROM THE INSTALLED COPY, BEFORE THE APP, ON THE STANDARD LIBRARY ALONE.
Both launchers call

    <bundled python> -I -S <installed app>/fb_launchpick.py <versions dir> <installed app>

and read back one line. -I -S: no site-packages, no PYTHON* variables, no
user site -- nothing an update or the user's environment could slip in.
Because the INSTALLED copy is the one that runs, an app update can never
change this logic; only an installer can. That is the point: the rule that
decides whether an update may run must not be something an update rewrites.
The parts an update has to agree with -- the file names and the version rule
below -- are part of the runtime fingerprint
(packaging/make_app_update.py), so changing them forces an installer.

THE ANSWER is a version ("0.5.6"), meaning <versions dir>/0.5.6, or nothing,
meaning the installed copy. Every doubt answers nothing: no pointer, an
unreadable one, one written against a different installed version (an
installer has run since, and the installed copy may now be the newer one), a
tree that never finished verifying, one that failed to come up. The installed
copy always works, so a wrong "yes" is the only way this file can hurt
anyone. It never raises, always exits 0, and prints only ASCII -- the Windows
launcher reads the answer back through a console code page.

THE BOOT HANDSHAKE. A verified tree can still fail to START: an import the
runtime cannot satisfy, a bug that only shows on one machine. So a tree is on
probation until the GUI proves it came up:
  * each launch of an unproven tree is counted in <tree>/.fb_trying, along
    with when the first of them happened;
  * the GUI writes <tree>/.fb_booted once its window has been up for a while
    (fb_appupdate.mark_booted), which ends the probation for good;
  * boot_failed() decides, from those counts, when to give up on a tree. This
    file then writes <tree>/.fb_failed and starts the installed copy, and
    the GUI tells the user which update did not start (fb_appupdate.rolled_back).
"""
# NO portable-paths block here, unlike every other module in the tree. The
# launcher runs this file with `-I -S` from the INSTALLED copy, before it knows
# which tree to start, precisely so that a bad app update cannot break the rule
# that rejects it. Importing fb_sources would put that guarantee behind a
# second file existing. It imports the standard library and nothing else, and
# test_launchpick_imports_nothing_local holds it to that.
import json
import os
import re
import sys
import time

POINTER = "current.json"
READY = ".fb_ready"
TRYING = ".fb_trying"
BOOTED = ".fb_booted"
FAILED = ".fb_failed"

# Kept identical to fb_appupdate.VERSION_RE (test_appupdate checks). The
# answer becomes a folder name, so nothing that could be a separator or "..".
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?\Z")


def _read_json(path, limit=65536):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(limit + 1)
        if len(raw) > limit:
            return None
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _read_line(path, limit=256):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read(limit).strip().splitlines()
        return lines[0].strip() if lines else None
    except (OSError, UnicodeDecodeError):
        return None


def _write_json(path, data):
    """Best effort: a marker that cannot be written only means the handshake
    loses a step, and a launch must never fail over bookkeeping."""
    tmp = "%s.tmp-%d" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def boot_failed(first_try_age_s, attempts):
    """Give up on an update tree that has not proven it can start?

    Called only for a tree that has been launched before and has never
    written .fb_booted (the GUI writes it about 12 seconds after its window
    appears). True makes this launch start the installed copy instead, and
    marks the tree failed for good; False starts the tree again.

      first_try_age_s  seconds since the first unproven launch of this tree
      attempts         unproven launches so far, this one NOT counted (>= 1)

    What the two numbers look like in practice:
      * a crash on startup: the user relaunches, often within seconds, and
        every relaunch crashes the same way;
      * a double-click, or opening it again while the splash is still up: a
        second launch a few seconds after the first, of a tree that is fine;
      * quitting during the splash, before the 12-second mark: a healthy
        tree that simply never got the chance to prove itself.
    """
    # TODO(human): decide when an unproven update tree has failed.
    raise NotImplementedError("boot_failed: see the TODO(human) above")


def pick(versions_dir, base_app, now=None):
    """The version to start, or None for the installed copy. May raise; main()
    is the caller that must not."""
    now = time.time() if now is None else now
    ptr = _read_json(os.path.join(versions_dir, POINTER))
    if not ptr:
        return None
    version = ptr.get("version")
    if not isinstance(version, str) or not VERSION_RE.match(version):
        return None
    # Written against the installed tree that is there NOW? An installer run
    # since then changes VERSION, and its tree then wins until the app
    # re-checks what it has.
    installed = _read_line(os.path.join(base_app, "VERSION"))
    if not installed or ptr.get("base_version") != installed:
        return None
    tree = os.path.join(versions_dir, version)
    if not os.path.isfile(os.path.join(tree, READY)):
        return None
    if _read_line(os.path.join(tree, "VERSION")) != version:
        return None
    if not os.path.isfile(os.path.join(tree, "frostbyte_gui.py")):
        return None
    if os.path.exists(os.path.join(tree, FAILED)):
        return None
    if os.path.exists(os.path.join(tree, BOOTED)):
        return version

    trying_path = os.path.join(tree, TRYING)
    trying = _read_json(trying_path) or {}
    first, attempts = trying.get("first"), trying.get("attempts")
    if not isinstance(first, (int, float)) or isinstance(first, bool) \
            or not isinstance(attempts, int) or isinstance(attempts, bool) \
            or attempts < 0 or first > now:
        first, attempts = now, 0
    if attempts and boot_failed(now - first, attempts):
        _write_json(os.path.join(tree, FAILED),
                    {"version": version, "attempts": attempts,
                     "first_try": first, "gave_up": now})
        return None
    _write_json(trying_path, {"first": first, "attempts": attempts + 1})
    return version


def main(argv=None):
    argv = sys.argv if argv is None else argv
    try:
        choice = pick(argv[1], argv[2]) if len(argv) >= 3 else None
    except Exception:                                    # noqa: BLE001
        choice = None
    if choice and VERSION_RE.match(choice):
        try:
            sys.stdout.write(choice + "\n")
            sys.stdout.flush()
        except Exception:                                # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""fb_version.py — the app's version, read from the one file that defines it.

THE VERSION LIVES IN `VERSION` AT THE REPO ROOT, and nowhere else. Every
consumer derives from that single line:

  * this module               -> the GUI (title bar, Settings, update check)
  * packaging/windows/frostbyte.iss  -> AppVersion + the installer filename,
    read at compile time by the Inno preprocessor (FileOpen/FileRead)
  * packaging/linux/build_deb.sh     -> the .deb filename, and the `Version:`
    field substituted into DEBIAN/control (which ships an @VERSION@ placeholder
    precisely so a stale number cannot be shipped by accident)

That layout exists because the number used to be typed into four places and
drifted: README.md sat at 0.3.2 while the installers were building 0.3.6, so
the download instructions pointed at a release that no longer existed.

`VERSION` is tracked, so `git archive HEAD` stages it next to this file in both
installers and the lookup works identically from a dev checkout and an install.

WHEN THE FILE CANNOT BE READ we return None rather than guessing. A baked-in
fallback constant would just re-create the drift this module exists to prevent,
and every caller has a sane no-version behavior: the title bar drops the
suffix, and the update check disables itself (it has nothing to compare
against, so claiming "up to date" would be a lie). test_version.py asserts the
file is present and well-formed, so None never happens in a real build.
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
import re

__all__ = ["__version__", "version", "version_tuple", "is_newer"]

_VERSION_FILE = os.path.join(_fb_sources.ROOT, "VERSION")

# A release is MAJOR.MINOR.PATCH, optionally with a pre-release suffix
# (0.4.0-rc1). The suffix is carried around for display but ignored when
# ordering: an -rc is not worth a downgrade prompt in either direction.
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+.](.+))?$")


def version():
    """The running version as a string ("0.3.6"), or None if unreadable."""
    try:
        with open(_VERSION_FILE, "r", encoding="utf-8") as fh:
            raw = fh.read().strip()
    except OSError:
        return None
    return raw if raw and _VERSION_RE.match(raw) else None


def version_tuple(text=None):
    """(major, minor, patch) for ordering, or None if unparseable.

    `text` defaults to the running version. Accepts a leading "v" so a GitHub
    tag ("v0.3.7") can be passed straight in from the releases API.
    """
    if text is None:
        text = version()
    if not text:
        return None
    text = text.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    m = _VERSION_RE.match(text)
    if not m:
        return None
    return tuple(int(m.group(i)) for i in (1, 2, 3))


def is_newer(candidate, current=None):
    """True when `candidate` is a strictly newer release than `current`.

    Either side being unparseable means "we cannot tell", which is reported as
    False — the update check stays quiet rather than nagging on a version it
    does not understand.
    """
    a = version_tuple(candidate)
    b = version_tuple(current) if current is not None else version_tuple()
    if a is None or b is None:
        return False
    return a > b


__version__ = version()

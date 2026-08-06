"""Guards the single-source version wiring in fb_version.py.

The version used to be typed into four files and drifted -- README.md sat at
0.3.2 while the installers built 0.3.6, so the documented download did not
exist. VERSION at the repo root is now the only place it is written, and the
packaging files derive from it. These tests fail loudly if that comes undone,
including the two places that still carry a literal number for human readers.
"""
import os
import re

import pytest

import fb_version

HERE = os.path.dirname(os.path.abspath(__file__))


def _read(*parts):
    with open(os.path.join(HERE, *parts), "r", encoding="utf-8") as fh:
        return fh.read()


# --- the source of truth itself -------------------------------------------

def test_version_file_exists_and_parses():
    """fb_version returns None rather than guessing when VERSION is unreadable,
    so every other check here would vacuously pass if this one did not run."""
    assert fb_version.version() is not None, (
        "VERSION at the repo root is missing, empty or malformed -- "
        "fb_version.version() returned None, which disables the update check "
        "and drops the version from the GUI")
    assert fb_version.version_tuple() is not None


def test_version_file_holds_exactly_one_line():
    raw = _read("VERSION")
    assert len(raw.strip().splitlines()) == 1, "VERSION must be a single line"


# --- ordering, which the update check depends on --------------------------

@pytest.mark.parametrize("candidate,current,expected", [
    ("0.3.7", "0.3.6", True),
    ("0.4.0", "0.3.6", True),
    ("1.0.0", "0.9.9", True),
    ("0.3.6", "0.3.6", False),
    ("0.3.5", "0.3.6", False),
    ("0.3.10", "0.3.9", True),      # not string ordering
    ("0.10.0", "0.9.0", True),
    ("v0.3.7", "0.3.6", True),      # a GitHub tag, passed through as-is
    ("garbage", "0.3.6", False),    # unparseable: stay quiet, never nag
    ("", "0.3.6", False),
    ("0.3.7", "garbage", False),
])
def test_is_newer(candidate, current, expected):
    assert fb_version.is_newer(candidate, current) is expected


def test_prerelease_suffix_does_not_affect_ordering():
    assert fb_version.version_tuple("0.4.0-rc1") == (0, 4, 0)
    assert fb_version.is_newer("0.4.0-rc1", "0.3.6") is True
    assert fb_version.is_newer("0.4.0-rc1", "0.4.0") is False


# --- the derived consumers ------------------------------------------------

def test_deb_control_carries_the_placeholder_not_a_number():
    """build_deb.sh substitutes @VERSION@ and aborts if it survives. A literal
    number here is exactly the drift this whole arrangement removes."""
    control = _read("packaging", "linux", "control")
    version_line = next(ln for ln in control.splitlines()
                        if ln.startswith("Version:"))
    assert version_line.strip() == "Version: @VERSION@", (
        "packaging/linux/control must keep the @VERSION@ placeholder; "
        f"found {version_line!r}")


def test_inno_setup_reads_the_version_file():
    """The .iss must derive AppVer at compile time, not define a literal."""
    iss = _read("packaging", "windows", "frostbyte.iss")
    assert 'FileOpen("..\\..\\VERSION")' in iss, (
        "frostbyte.iss should read VERSION via the Inno preprocessor")
    assert not re.search(r'#define\s+AppVer\s+"\d', iss), (
        "frostbyte.iss defines a literal AppVer again -- it will drift")


def test_build_deb_reads_the_version_file():
    script = _read("packaging", "linux", "build_deb.sh")
    assert "/VERSION" in script
    assert "@VERSION@" in script, "the substitution step is missing"


def test_readme_txt_banner_matches_the_current_version():
    """README.txt ships to users post-install and states the version in its
    banner. It is plain text staged by `git archive`, so nothing substitutes
    into it -- this test is what keeps it honest."""
    current = fb_version.version()
    banner = _read("README.txt")[:600]
    assert f"Version {current}" in banner, (
        f"README.txt does not mention 'Version {current}' -- bump the banner "
        "to match VERSION")


def test_readme_md_pins_no_version():
    """The GitHub README points at the releases page instead of naming a build,
    so it cannot go stale. Catch a hardcoded installer filename creeping back."""
    readme = _read("README.md")
    stale = re.findall(r"FrostByte-\d+\.\d+\.\d+-Setup|frostbyte_\d+\.\d+\.\d+_amd64",
                       readme)
    assert not stale, (
        f"README.md names specific installer builds {stale} -- these go stale "
        "on every release; link the releases page instead")

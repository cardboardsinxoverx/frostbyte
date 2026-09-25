"""Guards the single-source version wiring in fb_version.py.

The version used to be typed into four files and drifted -- README.md sat at
0.3.2 while the installers built 0.3.6, so the documented download did not
exist. VERSION at the repo root is now the only place it is written, and the
packaging files derive from it. These tests fail loudly if that comes undone,
including the two places that still carry a literal number for human readers.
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

import pytest

import fb_version

HERE = _fb_sources.ROOT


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


# --- the releases the update check reads ----------------------------------
#
# fb_updates orders GitHub release tags against VERSION. That only works if a
# build actually leaves behind a tag a version parser can read, and if nothing
# else is allowed to take the /releases/latest slot away from it. Both installer
# workflows published only a rolling `installer-latest-<os>` tag for a while,
# which satisfies neither -- so every update check on every user's machine went
# quiet while four versions shipped. These tests are what makes that loud.

WORKFLOWS = [
    (".github/workflows/build-windows.yml", "installer-latest-windows"),
    (".github/workflows/build-linux.yml", "installer-latest-linux"),
]

VERSION_TAG = "v${{ steps.ver.outputs.v }}"
# Pre-releases a workflow may publish besides the version and rolling ones: a
# test build's page, which fb_updates never reads.
TEST_TAGS = {"installer-test-windows"}


def _publish_steps(path):
    """{tag_name: the step's `with:` block} for each release-publishing step."""
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load(_read(*path.split("/")))
    steps = [s for job in workflow["jobs"].values() for s in job["steps"]]
    return {s["with"]["tag_name"]: s["with"] for s in steps
            if str(s.get("uses", "")).startswith("softprops/action-gh-release")}


@pytest.mark.parametrize("path,rolling", WORKFLOWS)
def test_workflow_publishes_a_version_tagged_release(path, rolling):
    published = _publish_steps(path)
    versioned = [t for t in published if t != rolling and t not in TEST_TAGS]
    assert versioned, (
        f"{path} publishes only {rolling!r} -- that tag does not parse as a "
        "version, so fb_updates has nothing to compare and stays silent")
    for tag in versioned:
        assert tag == VERSION_TAG, (
            f"{path} publishes {tag!r}; the version tag must derive from "
            f"VERSION ({VERSION_TAG}) rather than be typed in")


@pytest.mark.parametrize("path,rolling", WORKFLOWS)
def test_rolling_installer_release_is_flagged_prerelease(path, rolling):
    """GitHub resolves /releases/latest to the newest non-draft, non-prerelease
    release. Unflagged, the rolling release wins that slot from the versioned
    one -- which is exactly how the check broke the first time."""
    published = _publish_steps(path)
    assert rolling in published, (
        f"{path} no longer publishes {rolling!r}; if that is deliberate, drop "
        "it from WORKFLOWS here too")
    assert published[rolling].get("prerelease") is True, (
        f"{rolling} in {path} is not marked prerelease -- it will take the "
        "/releases/latest slot from the versioned release and silence the "
        "update check")


@pytest.mark.parametrize("path,_rolling", WORKFLOWS)
def test_test_builds_are_flagged_prerelease(path, _rolling):
    """A test build's page must never take /releases/latest either."""
    for tag, step in _publish_steps(path).items():
        if tag in TEST_TAGS:
            assert step.get("prerelease") is True, (
                f"{tag} in {path} is not marked prerelease")


@pytest.mark.parametrize("path,_rolling", WORKFLOWS)
def test_every_publish_step_tags_the_commit_that_was_built(path, _rolling):
    """With no target_commitish, a tag the release creates lands on the
    default branch's head -- not on the commit the run checked out and
    packaged. v0.4.0 was dispatched from installer-build before the merge, and
    its tag sits on a master commit whose VERSION says 0.3.6."""
    published = _publish_steps(path)
    assert published, f"{path} has no release-publishing step"
    for tag, step in published.items():
        assert step.get("target_commitish") == "${{ github.sha }}", (
            f"{path}: the step publishing {tag!r} does not pin "
            "target_commitish to ${{ github.sha }}, so a new tag is created "
            "on the default branch instead of the built commit")


@pytest.mark.parametrize("path,_rolling", WORKFLOWS)
def test_workflow_derives_the_tag_from_the_version_file(path, _rolling):
    assert "< VERSION" in _read(*path.split("/")), (
        f"{path} should read the number out of VERSION; a literal here is the "
        "drift the whole arrangement exists to prevent")


def test_readme_md_pins_no_version():
    """The GitHub README points at the releases page instead of naming a build,
    so it cannot go stale. Catch a hardcoded installer filename creeping back."""
    readme = _read("README.md")
    stale = re.findall(r"FrostByte-\d+\.\d+\.\d+-Setup|frostbyte_\d+\.\d+\.\d+_amd64",
                       readme)
    assert not stale, (
        f"README.md names specific installer builds {stale} -- these go stale "
        "on every release; link the releases page instead")

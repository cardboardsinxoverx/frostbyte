"""Guards the release-picking half of fb_updates.

The check broke once already, and silently: both installer workflows published
a rolling `installer-latest-<os>` release, one of those held GitHub's "latest"
slot, and fb_updates read a tag ("installer-latest-linux") that no version
parser can order against VERSION. Every result was None, which is also what
"you are up to date" looks like, so nothing ever surfaced. The workflows no
longer do that -- test_version.py holds them to it -- and fb_updates now reads
the release LIST and takes the highest tag it can parse, so a stray release can
never re-break it.

THIS IS THE ONLY HOME FOR fb_updates COVERAGE. A smaller set of these lived in
test_recipes.py, stubbing `_fetch_latest` to exercise `check()`. That left the
half that actually broke -- picking a release out of what GitHub returns --
untested, and it is why the bug above shipped. Faking urlopen instead covers
both halves through the real code path, so there is no reason to keep two files.

Nothing here touches the network: urlopen is replaced with a canned payload, so
these run offline and cannot be flaked by GitHub rate limiting.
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
import json
import os
import urllib.error

import pytest

import fb_updates

REPO = "example/frostbyte"


class _FakeResponse:
    """Just enough of an http.client.HTTPResponse for a `with urlopen(...)`."""

    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _asset(name, state="uploaded"):
    return {"name": name, "state": state}


def _both_installers(tag):
    """The assets a release has once both installer workflows have run."""
    ver = tag.lstrip("vV")
    return [_asset(f"FrostByte-{ver}-Setup.exe"),
            _asset(f"frostbyte_{ver}_amd64.deb")]


def _release(tag, draft=False, prerelease=False, assets=None):
    return {"tag_name": tag,
            "html_url": f"https://example.invalid/releases/{tag}",
            "draft": draft,
            "prerelease": prerelease,
            "assets": _both_installers(tag) if assets is None else assets}


def _no_requests(req, timeout=None):
    """A urlopen that fails the test if the check reaches for the network."""
    raise AssertionError("the check made a request it had no need to make")


@pytest.fixture
def api(monkeypatch):
    """Serve a canned /releases payload; returns a setter for it."""
    monkeypatch.delenv("FROSTBYTE_NO_UPDATE_CHECK", raising=False)

    def _serve(payload):
        def _urlopen(req, timeout=None):
            if isinstance(payload, Exception):
                raise payload
            return _FakeResponse(payload)
        monkeypatch.setattr(fb_updates.urllib.request, "urlopen", _urlopen)

    return _serve


# --- picking a release out of the list ------------------------------------

def test_rolling_installer_tags_are_skipped_not_fatal(api):
    """THE REGRESSION. The unparseable tags used to be the answer; now they are
    passed over and the versioned release behind them is found."""
    api([_release("installer-latest-linux"),
         _release("installer-latest-windows"),
         _release("v0.3.7")])
    found = fb_updates.check(current="0.3.6", repo=REPO)
    assert found == {"version": "0.3.7",
                     "url": "https://example.invalid/releases/v0.3.7"}


def test_highest_version_wins_not_list_order(api):
    """The API orders by tag creation date, which stops matching release order
    the moment a patch is cut off an older branch after a newer one shipped."""
    api([_release("v0.3.5"), _release("v0.4.1"), _release("v0.3.9")])
    assert fb_updates.check(current="0.3.6", repo=REPO)["version"] == "0.4.1"


def test_drafts_and_prereleases_are_not_offered(api):
    api([_release("v0.9.0", draft=True),
         _release("v0.8.0", prerelease=True),
         _release("v0.3.7")])
    assert fb_updates.check(current="0.3.6", repo=REPO)["version"] == "0.3.7"


def test_no_parseable_release_stays_quiet(api):
    api([_release("installer-latest-linux"), _release("nightly")])
    assert fb_updates.check(current="0.3.6", repo=REPO) is None


def test_empty_release_list_stays_quiet(api):
    api([])
    assert fb_updates.check(current="0.3.6", repo=REPO) is None


def test_leading_v_is_stripped_for_display(api):
    api([_release("v1.0.0")])
    assert fb_updates.check(current="0.3.6", repo=REPO)["version"] == "1.0.0"


# --- a release has to carry this OS's installer ---------------------------
#
# v0.4.0 was published with only the .exe, and a .deb user was told it was
# available and sent to a page with nothing for them. The release that counts
# is the highest one with an installer for the OS doing the asking.

def test_linux_passes_over_a_release_with_no_deb(api):
    api([_release("v0.4.0", assets=[_asset("FrostByte-0.4.0-Setup.exe")]),
         _release("v0.3.9")])
    found = fb_updates.check(current="0.3.6", repo=REPO, platform="linux")
    assert found == {"version": "0.3.9",
                     "url": "https://example.invalid/releases/v0.3.9"}


def test_windows_passes_over_a_release_with_no_exe(api):
    api([_release("v0.4.1", assets=[_asset("frostbyte_0.4.1_amd64.deb")]),
         _release("v0.4.0")])
    found = fb_updates.check(current="0.3.6", repo=REPO, platform="win32")
    assert found["version"] == "0.4.0"


def test_only_the_other_os_installer_stays_quiet(api):
    api([_release("v0.4.0", assets=[_asset("FrostByte-0.4.0-Setup.exe")])])
    assert fb_updates.check(current="0.3.8", repo=REPO, platform="linux") is None


def test_release_with_no_assets_is_not_announced(api):
    api([_release("v0.4.0", assets=[])])
    assert fb_updates.check(current="0.3.8", repo=REPO, platform="win32") is None


def test_an_installer_still_uploading_does_not_count(api):
    """The release goes public before a near-gigabyte .exe finishes landing."""
    api([_release("v0.4.0",
                  assets=[_asset("FrostByte-0.4.0-Setup.exe", state="open")])])
    assert fb_updates.check(current="0.3.8", repo=REPO, platform="win32") is None


def test_an_os_with_no_installer_takes_any_release(api):
    """Nothing is built for a Mac, so no asset can be required there."""
    api([_release("v0.4.0", assets=[])])
    found = fb_updates.check(current="0.3.8", repo=REPO, platform="darwin")
    assert found["version"] == "0.4.0"


def test_default_platform_is_the_running_one(api, monkeypatch):
    """The GUI calls check() with no platform; it must still filter."""
    monkeypatch.setattr(fb_updates.sys, "platform", "linux")
    api([_release("v0.4.0", assets=[_asset("FrostByte-0.4.0-Setup.exe")])])
    assert fb_updates.check(current="0.3.8", repo=REPO) is None


@pytest.mark.parametrize("platform,suffix", [
    ("linux", "_amd64.deb"),
    ("win32", "-Setup.exe"),
    ("darwin", None),
])
def test_installer_suffix_per_platform(platform, suffix):
    assert fb_updates.installer_suffix(platform) == suffix


@pytest.mark.parametrize("path,platform", [
    (".github/workflows/build-linux.yml", "linux"),
    (".github/workflows/build-windows.yml", "win32"),
])
def test_suffix_matches_what_the_workflow_uploads(path, platform):
    """Renaming an installer in a workflow would silently make every release
    look like it has nothing for that OS; this holds the two together."""
    yaml = pytest.importorskip("yaml")
    here = _fb_sources.ROOT
    with open(os.path.join(here, *path.split("/")), encoding="utf-8") as fh:
        workflow = yaml.safe_load(fh)
    globs = [s["with"]["files"]
             for job in workflow["jobs"].values() for s in job["steps"]
             if str(s.get("uses", "")).startswith("softprops/action-gh-release")]
    assert globs, f"{path} publishes nothing"
    suffix = fb_updates.installer_suffix(platform)
    for pattern in globs:
        assert pattern.endswith(suffix), (
            f"{path} uploads {pattern!r}, which fb_updates would not recognize "
            f"as the {platform} installer (*{suffix})")


# --- the quiet paths ------------------------------------------------------

def test_up_to_date_returns_none(api):
    api([_release("v0.3.6")])
    assert fb_updates.check(current="0.3.6", repo=REPO) is None


def test_older_release_never_prompts_a_downgrade(api):
    api([_release("v0.3.5")])
    assert fb_updates.check(current="0.3.6", repo=REPO) is None


@pytest.mark.parametrize("code", [403, 404, 500])
def test_http_errors_are_silent(api, code):
    """404 is a private repo or no releases yet, 403 is rate limiting. Both are
    ordinary; neither is worth telling a user about."""
    api(urllib.error.HTTPError("u", code, "nope", {}, None))
    assert fb_updates.check(current="0.3.6", repo=REPO) is None


def test_offline_is_silent(api):
    api(urllib.error.URLError("no route to host"))
    assert fb_updates.check(current="0.3.6", repo=REPO) is None


def test_unexpected_payload_shape_is_silent(api):
    """A dict here would be /releases/latest's shape -- guards against the URL
    being switched back without the parsing following it."""
    api({"tag_name": "v0.4.0"})
    assert fb_updates.check(current="0.3.6", repo=REPO) is None


def test_unknown_running_version_asks_nothing(monkeypatch):
    """With no VERSION there is no way to tell whether a release is newer, and
    claiming one would nag someone already current. It must not spend a request
    working that out either -- there is nothing it could do with the answer."""
    monkeypatch.delenv("FROSTBYTE_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(fb_updates.urllib.request, "urlopen", _no_requests)
    assert fb_updates.check(current="", repo=REPO) is None


@pytest.mark.parametrize("value", ["1", "true", "yes", "TRUE"])
def test_env_kill_switch_skips_the_request(monkeypatch, value):
    """Disabled means disabled: a deployment that turned this off must not see
    the app call GitHub anyway."""
    monkeypatch.setenv("FROSTBYTE_NO_UPDATE_CHECK", value)
    monkeypatch.setattr(fb_updates.urllib.request, "urlopen", _no_requests)
    assert fb_updates.check(current="0.3.6", repo=REPO) is None
    assert fb_updates.disabled_by_env() is True


@pytest.mark.parametrize("value", ["", "0", "false", "no"])
def test_env_kill_switch_off_values_do_not_disable(monkeypatch, value):
    monkeypatch.setenv("FROSTBYTE_NO_UPDATE_CHECK", value)
    assert fb_updates.disabled_by_env() is False


# --- the link shown next to the notice ------------------------------------

def test_releases_url_is_the_repo_it_was_pointed_at():
    assert fb_updates.releases_url(REPO) == \
        "https://github.com/example/frostbyte/releases/latest"

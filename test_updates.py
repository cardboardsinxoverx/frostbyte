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
import json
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


def _release(tag, draft=False, prerelease=False):
    return {"tag_name": tag,
            "html_url": f"https://example.invalid/releases/{tag}",
            "draft": draft,
            "prerelease": prerelease}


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

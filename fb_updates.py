"""fb_updates.py — "is there a newer FrostByte?", answered from GitHub Releases.

WHY THIS EXISTS. Both installer workflows publish to the repo's Releases page,
but nothing told a user a new build was there. The beta is unsigned, so it is
not in any store and no updater watches it; someone who installed 0.3.2 stayed
on 0.3.2 until they thought to go look. Meanwhile the README they installed
from documented whatever version it was written against.

WHAT IT DOES NOT DO. It does not download, install, or modify anything. It
reads the latest release tag and hands back a version and a link — the user
decides. Downloading an executable on a user's behalf is exactly the behavior
their antivirus already distrusts about this app.

PRIVACY / OFFLINE. One unauthenticated GET to api.github.com, no query string,
nothing about the user in it. FrostByte needs the network to render anything at
all, so this adds no requirement — but every failure path (offline, rate
limited, GitHub down, unparseable reply) returns None and stays silent. The
check is opt-out in Settings and can be disabled outright for a deployment by
setting FROSTBYTE_NO_UPDATE_CHECK=1.

THE REPO HAS TO BE PUBLICLY READABLE FOR THIS TO SAY ANYTHING. GitHub answers
404 — not 403 — for a private repo hit without credentials, which is
indistinguishable from "no release published yet" and is treated the same way:
silence. So while the source repo is private, this check is a no-op on every
user's machine no matter how it is configured. Making it useful means
publishing the installers somewhere readable without a login, and pointing
FROSTBYTE_UPDATE_REPO ("owner/name") at that. Shipping a personal access token
to do it instead is not an option — a token in an installer is a published
token.

THREADS: `check()` is a blocking network round trip. Never call it on the Qt GUI
thread — frostbyte_gui runs it from a daemon thread at startup.
"""
import json
import logging
import os
import urllib.error
import urllib.request

import fb_version

log = logging.getLogger("fb_updates")

# Where releases are read from. Overridable without a rebuild so the installers
# can be published from a public mirror while the source repo stays private —
# see the note above about why that indirection is needed at all.
REPO = os.environ.get("FROSTBYTE_UPDATE_REPO", "").strip() \
    or "cardboardsinxoverx/frostbyte"

API_URL = "https://api.github.com/repos/{}/releases/latest"
RELEASES_URL = "https://github.com/{}/releases/latest"

# Short: this runs at startup, and a hung check must never be something the
# user notices. Failing quietly beats a slow answer nobody asked for.
TIMEOUT = 6


def releases_url(repo=REPO):
    """Where a user goes to get the new build. Always safe to show."""
    return RELEASES_URL.format(repo)


def disabled_by_env():
    """True when a deployment has turned the check off wholesale."""
    return str(os.environ.get("FROSTBYTE_NO_UPDATE_CHECK", "")).strip().lower() \
        not in ("", "0", "false", "no")


def _fetch_latest(repo, timeout):
    """The latest release's tag + page URL, or None. Never raises."""
    req = urllib.request.Request(
        API_URL.format(repo),
        headers={
            # GitHub asks for an explicit API version and a User-Agent; without
            # the latter the API answers 403.
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "FrostByte/{}".format(fb_version.version() or "dev"),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # 404 = no release published yet; 403 = rate limited (60/h per IP for
        # unauthenticated callers). Both are ordinary, neither is worth a
        # dialog.
        log.debug("update check: HTTP %s", e.code)
        return None
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
        log.debug("update check failed (%s: %s)", type(e).__name__, e)
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("draft") or payload.get("prerelease"):
        return None          # not something to point a beta user at
    tag = payload.get("tag_name") or payload.get("name")
    if not tag:
        return None
    return {"tag": str(tag), "url": payload.get("html_url") or releases_url(repo)}


def check(current=None, repo=REPO, timeout=TIMEOUT):
    """Return {"version", "url"} when a NEWER release exists, else None.

    None covers every "nothing to say" case — up to date, offline, rate
    limited, check disabled, or a version string neither side can parse. The
    caller shows a notice if and only if it gets a dict back, so there is no
    path where a failed check produces a wrong claim about being current.
    """
    if disabled_by_env():
        return None
    current = current if current is not None else fb_version.version()
    if not current:
        # We do not know what we are running, so "newer" is unanswerable.
        # Claiming an update here could nag someone already on the latest.
        log.debug("update check skipped: running version is unknown")
        return None
    latest = _fetch_latest(repo, timeout)
    if not latest:
        return None
    if not fb_version.is_newer(latest["tag"], current):
        return None
    tag = latest["tag"]
    return {"version": tag[1:] if tag[:1] in ("v", "V") else tag,
            "url": latest["url"]}


if __name__ == "__main__":                      # manual check from a terminal
    logging.basicConfig(level=logging.DEBUG)
    print("running:", fb_version.version())
    found = check()
    print("update:", found if found else "none (up to date, or check unavailable)")

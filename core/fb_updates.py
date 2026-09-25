"""fb_updates.py — "is there a newer FrostByte?", answered from GitHub Releases.

WHY THIS EXISTS. Both installer workflows publish to the repo's Releases page,
but nothing told a user a new build was there. The beta is unsigned, so it is
not in any store and no updater watches it; someone who installed 0.3.2 stayed
on 0.3.2 until they thought to go look. Meanwhile the README they installed
from documented whatever version it was written against.

WHAT IT DOES NOT DO. It does not download, install, or modify anything. It
reads the latest release tag and hands back a version and a link (and, when
asked, the release's asset list) — the user decides. Installing is
fb_appupdate's job, and only when the user says so; it fetches FrostByte's own
files, signed, and never an executable. Downloading an installer on a user's
behalf is exactly the behavior their antivirus already distrusts about this
app, so an update that needs one is still a link to the releases page.

PRIVACY / OFFLINE. One unauthenticated GET to api.github.com, no query string,
nothing about the user in it. FrostByte needs the network to render anything at
all, so this adds no requirement — but every failure path (offline, rate
limited, GitHub down, unparseable reply) returns None and stays silent. The
check is opt-out in Settings and can be disabled outright for a deployment by
setting FROSTBYTE_NO_UPDATE_CHECK=1.

THE REPO HAS TO BE PUBLICLY READABLE FOR THIS TO SAY ANYTHING. GitHub answers
404 — not 403 — for a private repo hit without credentials, which is
indistinguishable from "no release published yet" and is treated the same way:
silence. The source repo is private, so through 0.4.1 this check was a no-op
on every user's machine. Since 0.5.0 the installers are published from a
public repo that holds releases and nothing else (REPO below), and that is
what is read. Shipping a personal access token to read the private one instead
was never an option — a token in an installer is a published token.

WHAT COUNTS AS A RELEASE HERE. A published, non-draft, non-prerelease release
whose tag parses as MAJOR.MINOR.PATCH ("v0.3.7" or "0.3.7"). Anything else is
skipped, because a tag this cannot order against VERSION cannot answer "is that
newer than what I am running?". The installer workflows publish two releases per
build for exactly this reason: a versioned one the check reads, and a rolling
`installer-latest-<os>` one — flagged prerelease — that only exists to give the
docs a fixed download page URL.

It also has to carry THIS OS's installer. The two installers are built by two
separate, hand-dispatched workflows, and v0.4.0 went out with only the .exe: a
.deb user was told 0.4.0 was available and sent to a page with nothing to
install. So on Linux a release counts only once its .deb is attached, and on
Windows only once its Setup .exe is; the highest version that does, wins.

THREADS: `check()` is a blocking network round trip. Never call it on the Qt GUI
thread — frostbyte_gui runs it from a daemon thread at startup.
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
import logging
import os
import sys
import urllib.error
import urllib.request

import fb_version

log = logging.getLogger("fb_updates")

# Where releases are read from: the public installers repo, not the private
# source repo (see the note above). Still overridable without a rebuild.
REPO = os.environ.get("FROSTBYTE_UPDATE_REPO", "").strip() \
    or "cardboardsinxoverx/frostbyte-releases"

# The RELEASE LIST, not /releases/latest. Both are one request, but "latest" is
# whatever GitHub last flagged as such, and that is a race the installer
# workflows can lose: they also publish rolling `installer-latest-<os>`
# releases, and while those were not marked prerelease one of them held the
# "latest" slot and handed this module a tag no version parser can read. Every
# check then went quiet on a repo that had shipped four versions. The workflows
# no longer do that (see .github/workflows/build-*.yml), but reading the list
# and taking the highest tag we can actually parse means a stray release can
# never re-break the check -- unreadable tags are skipped, not tripped over.
LIST_URL = "https://api.github.com/repos/{}/releases?per_page=20"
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


def installer_suffix(platform=None):
    """How this OS's installer asset name ends, or None if none is built for it.

    The names come from the workflows' `files:` globs --
    frostbyte_<ver>_amd64.deb and FrostByte-<ver>-Setup.exe. None (a source
    checkout on a Mac, say) means no asset can be required, so any release
    counts, as it always did.
    """
    platform = sys.platform if platform is None else platform
    if platform.startswith("win"):
        return "-Setup.exe"
    if platform.startswith("linux"):
        return "_amd64.deb"
    return None


def _has_installer(rel, suffix):
    """True when the release carries a fully uploaded asset ending in `suffix`.

    The release is public while its asset is still uploading (the .exe is
    close to a gigabyte), and GitHub lists that asset with a state other than
    "uploaded" until it lands -- a link to it then is a link to nothing.
    """
    if suffix is None:
        return True
    for asset in rel.get("assets") or ():
        if not isinstance(asset, dict):
            continue
        if str(asset.get("name") or "").endswith(suffix) \
                and asset.get("state", "uploaded") == "uploaded":
            return True
    return False


def _fetch_latest(repo, timeout, platform=None):
    """The highest published version's tag + page URL, or None. Never raises.

    Only releases carrying this platform's installer are considered (see
    installer_suffix and the module notes).
    """
    suffix = installer_suffix(platform)
    req = urllib.request.Request(
        LIST_URL.format(repo),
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
        # 404 = private repo or no releases yet; 403 = rate limited (60/h per IP
        # for unauthenticated callers). Both are ordinary, neither is worth a
        # dialog.
        log.debug("update check: HTTP %s", e.code)
        return None
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
        log.debug("update check failed (%s: %s)", type(e).__name__, e)
        return None
    if not isinstance(payload, list):
        return None
    # Highest version wins, NOT first-in-the-list. The list comes back ordered
    # by tag creation date, which is not release order the moment a patch is cut
    # from an older branch after a newer one shipped.
    best = None
    for rel in payload:
        if not isinstance(rel, dict):
            continue
        if rel.get("draft") or rel.get("prerelease"):
            continue         # not something to point a beta user at
        tag = rel.get("tag_name") or rel.get("name")
        if not tag:
            continue
        parsed = fb_version.version_tuple(str(tag))
        if parsed is None:
            # A release whose tag is not a version -- a rolling installer tag,
            # or anything else someone publishes by hand. Not comparable, so it
            # is passed over rather than allowed to end the search.
            log.debug("update check: skipping unparseable tag %r", tag)
            continue
        if not _has_installer(rel, suffix):
            # Published for the other OS only (or still uploading). Skipped
            # rather than announced, so an older release that does carry this
            # OS's installer can still be the answer.
            log.debug("update check: %r has no *%s asset yet", tag, suffix)
            continue
        if best is None or parsed > best[0]:
            best = (parsed, {"tag": str(tag),
                             "url": rel.get("html_url") or releases_url(repo),
                             "assets": _uploaded_assets(rel),
                             "notes": str(rel.get("body") or "")})
    return best[1] if best else None


def _uploaded_assets(rel):
    """{name: {"url", "size"}} for the release's fully uploaded assets.

    What fb_appupdate needs to find the release's app update: the manifest,
    its signature and the packs, each by name. The download URL, not the API
    one -- it needs no Accept header and counts against no API rate limit.
    """
    out = {}
    for asset in rel.get("assets") or ():
        if not isinstance(asset, dict) or asset.get("state", "uploaded") != "uploaded":
            continue
        name, url = asset.get("name"), asset.get("browser_download_url")
        if isinstance(name, str) and isinstance(url, str):
            try:
                size = int(asset.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            out[name] = {"url": url, "size": size}
    return out


def check(current=None, repo=REPO, timeout=TIMEOUT, platform=None, detail=False):
    """Return {"version", "url"} when a NEWER release exists, else None.

    None covers every "nothing to say" case — up to date, offline, rate
    limited, check disabled, no installer for this OS yet, or a version string
    neither side can parse. The caller shows a notice if and only if it gets a
    dict back, so there is no path where a failed check produces a wrong claim
    about being current. `platform` defaults to sys.platform.

    `detail=True` adds "assets" ({name: {"url", "size"}}) and "notes" (the
    release's own text) -- what fb_appupdate.plan() reads the release from.
    """
    if disabled_by_env():
        return None
    current = current if current is not None else fb_version.version()
    if not current:
        # We do not know what we are running, so "newer" is unanswerable.
        # Claiming an update here could nag someone already on the latest.
        log.debug("update check skipped: running version is unknown")
        return None
    latest = _fetch_latest(repo, timeout, platform)
    if not latest:
        return None
    if not fb_version.is_newer(latest["tag"], current):
        return None
    tag = latest["tag"]
    found = {"version": tag[1:] if tag[:1] in ("v", "V") else tag,
             "url": latest["url"]}
    if detail:
        found["assets"] = latest.get("assets") or {}
        found["notes"] = latest.get("notes") or ""
    return found


if __name__ == "__main__":                      # manual check from a terminal
    logging.basicConfig(level=logging.DEBUG)
    print("running:", fb_version.version())
    found = check()
    print("update:", found if found else "none (up to date, or check unavailable)")

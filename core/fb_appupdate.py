"""fb_appupdate.py — update FrostByte's own files without an installer.

WHY THIS EXISTS. An installer is ~900 MB, and nearly all of it is the bundled
runtime — Python, Qt, cartopy, GDAL; 3.6 GB unpacked — which changes rarely.
What a release usually changes is FrostByte's own tree, and only a few MB of
that: 0.5.1 -> 0.5.4 was 164 files, ~50 MB compressed, 2.8 MB of it Python.
fb_updates already tells the user a release is out. This module fetches just
what changed, proves it came from the FrostByte release key, and lays the new
tree down beside the installed one, where the launcher starts it next time.

TWO LAYERS. An app update carries FrostByte's files and nothing else, so it
can only run on a runtime built for it. Every tree names its runtime epoch
(packaging/runtime_epoch.txt, bumped whenever the runtime or the launchers
change — test_appupdate enforces the bump), and an update applies only to an
install whose runtime has the same epoch. A release that moves the epoch
reaches older installs as an installer, exactly as every release did before.

WHAT IS NEVER TOUCHED. The installed tree — /opt/frostbyte/app, or
<install dir>\\app on Windows — is never written to. Everything this module
writes goes under the versions folder the launcher names
(FROSTBYTE_APP_VERSIONS), and the launcher decides at each start which tree
runs (fb_launchpick). Undo is deleting one small file; the installed copy is
always there to fall back to.

TRUST. An updater is, by design, a way to put code on every install, so the
chain is checked link by link and fails closed:
  * the manifest (every file's sha256 and size) must carry an Ed25519
    signature from a key in PUBLIC_KEYS — made by the release machine's key,
    which is never in the repo, a workflow or an installer;
  * a pack is trusted only once its bytes match the sha256 the SIGNED
    manifest gives it;
  * every file is hashed again as it is written, and must be listed, match
    its size, and live under a plain relative path — no links, no absolute
    or parent paths, nothing unlisted;
  * files reused from the tree already on disk are hashed too; one mismatch
    and the whole tree is rebuilt from the full pack instead.
No `cryptography` means no updates, never unverified ones.

WHERE THINGS LIVE (FROSTBYTE_APP_VERSIONS):
    current.json          the pointer the launcher reads (fb_launchpick)
    <version>/            a complete app tree, plus:
        .fb_manifest.json(.sig)  what it was verified against
        .fb_ready          written last: complete and verified
        .fb_trying / .fb_booted / .fb_failed   the launcher <-> GUI boot
                           handshake (fb_launchpick explains it)
    .staging-*, .download-*, .trash-*   in-flight work, swept on the next run

THREADS: plan() and stage() are network and disk work measured in seconds to
minutes. Never call them on the Qt GUI thread.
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
import base64
import binascii
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

try:
    import fb_version
except Exception:                                        # noqa: BLE001
    fb_version = None

log = logging.getLogger("fb_appupdate")

# The public halves of the release signing keys, by key id (the first 16 hex
# digits of the raw key's sha256 -- see key_id). A signature names the key it
# was made with, so a key can be added before it is used and retired after.
# `packaging/make_app_update.py keygen` prints the line to paste here.
PUBLIC_KEYS = {
    # The release key made 2026-09-21; its private half lives only on the
    # release machine (~/.config/frostbyte-release/app-update-ed25519.pem).
    "9e7975f665daa209": "97zBgxxbC75IDrrq4PNPvwPxBjHwr3S6yThwQYng5QE=",
}

FORMAT = 1
MANIFEST_NAME = "frostbyte-app-{version}.json"
SIG_SUFFIX = ".sig"
FULL_PACK_NAME = "frostbyte-app-{version}.tar.gz"
DELTA_PACK_NAME = "frostbyte-app-{old}-to-{new}.tar.gz"

EPOCH_FILE = "packaging/runtime_epoch.txt"
POINTER = "current.json"
READY = ".fb_ready"
TRYING = ".fb_trying"
BOOTED = ".fb_booted"
FAILED = ".fb_failed"
MANIFEST_COPY = ".fb_manifest.json"
LOCK = ".fb_update.lock"

# The same rule fb_launchpick applies before it will use a version as a
# folder name (test_appupdate keeps the two identical): digits, and an
# optional -rc1 style suffix. Nothing that could be a separator or "..".
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?\Z")
_SHA_RE = re.compile(r"^[0-9a-f]{64}\Z")

MAX_MANIFEST_BYTES = 8 << 20
MAX_SIG_BYTES = 4096
TIMEOUT = 30
_CHUNK = 1 << 20
# A lock older than this belongs to a FrostByte that died mid-update.
_STALE_LOCK_S = 2 * 3600

# Opens every URL this module fetches. Module-level so tests can serve local
# files instead of GitHub.
_urlopen = urllib.request.urlopen


class UpdateError(Exception):
    """An update could not be planned or installed. The message is written for
    the person using the app, and is shown to them as-is."""


class Canceled(UpdateError):
    """The user stopped the download."""


class _NeedFull(Exception):
    """A delta could not be completed from the tree on disk; use the full pack."""


# --- where things are ---------------------------------------------------------

def base_home():
    """The installed app tree, as the launcher named it, or None."""
    return os.environ.get("FROSTBYTE_BASE_HOME") or None


def versions_dir():
    """Where app updates live, as the launcher named it, or None."""
    return os.environ.get("FROSTBYTE_APP_VERSIONS") or None


def running_home():
    """The app tree this process is running from."""
    return os.environ.get("FROSTBYTE_HOME") or \
        _fb_sources.ROOT


def disabled_by_env():
    """True when FROSTBYTE_NO_APP_UPDATES is set to anything at all.

    Any value, including "0": the launchers test it the same way (batch has no
    sane string compare), and the two must never disagree about whether an
    update may run.
    """
    return bool(str(os.environ.get("FROSTBYTE_NO_APP_UPDATES", "")).strip())


def _read_line(path, limit=256):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read(limit).strip().splitlines()[0].strip()
    except (OSError, UnicodeDecodeError, IndexError):
        return None


def base_version():
    """VERSION of the installed tree, or None."""
    home = base_home()
    v = _read_line(os.path.join(home, "VERSION")) if home else None
    return v if v and VERSION_RE.match(v) else None


def running_version():
    """VERSION of the tree this process runs from, or None."""
    v = _read_line(os.path.join(running_home(), "VERSION"))
    return v if v and VERSION_RE.match(v) else None


def read_epochs(path):
    """[(epoch, fingerprint), ...] from a runtime_epoch.txt, oldest first."""
    rows = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split()
            rows.append((int(parts[0]), parts[1] if len(parts) > 1 else ""))
    return rows


def runtime_epoch(app_dir):
    """The runtime epoch a tree was built for (its epoch file's last row), or None."""
    try:
        rows = read_epochs(os.path.join(app_dir, *EPOCH_FILE.split("/")))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return rows[-1][0] if rows else None


def _in_versions(path):
    vers = versions_dir()
    if not vers or not path:
        return False
    try:
        a = os.path.normcase(os.path.realpath(path))
        b = os.path.normcase(os.path.realpath(vers))
        return os.path.commonpath([a, b]) == b and a != b
    except (OSError, ValueError):
        return False


def is_staged_run():
    """True when this process runs an app update rather than the installed tree."""
    return _in_versions(running_home())


def _ed25519():
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    return Ed25519PublicKey, InvalidSignature


def availability():
    """(True, "") when this copy can install app updates, else (False, why).

    `why` is a sentence for the Settings card, not a log line.
    """
    if disabled_by_env():
        return False, "App updates are turned off on this computer (FROSTBYTE_NO_APP_UPDATES)."
    base, vers = base_home(), versions_dir()
    if not base or not vers:
        return False, ("This copy of FrostByte wasn't started by an installed "
                       "launcher that knows about app updates — a dev checkout, "
                       "or an install from before app updates existed — so new "
                       "versions come as installers.")
    if base_version() is None or runtime_epoch(base) is None:
        return False, ("The installed copy doesn't say which version or runtime "
                       "it is, so an update can't be matched to it.")
    if not PUBLIC_KEYS:
        return False, "This build has no release key to check updates against."
    try:
        _ed25519()
    except Exception:                                    # noqa: BLE001
        return False, ("This install is missing the signature checker "
                       "(cryptography), so it can't verify an update.")
    try:
        os.makedirs(vers, exist_ok=True)
    except OSError:
        pass
    if not os.path.isdir(vers) or not os.access(vers, os.W_OK):
        return False, f"FrostByte can't write to {vers}, where updates are kept."
    return True, ""


# --- signatures and manifests -------------------------------------------------

def key_id(raw_public_key):
    """The id a signature names its key by: sha256 of the raw key, 16 hex digits."""
    return hashlib.sha256(raw_public_key).hexdigest()[:16]


def verify_manifest(data, sig_text, keys=None):
    """True only when `sig_text` is a valid signature of `data` by a known key.

    `sig_text` is one line, "ed25519:<key id>:<base64 signature>". Every
    malformed, unknown-key or wrong-signature case is plain False.
    """
    keys = PUBLIC_KEYS if keys is None else keys
    try:
        algo, kid, b64 = str(sig_text).strip().split(":", 2)
    except ValueError:
        return False
    if algo != "ed25519" or kid not in keys:
        return False
    try:
        Ed25519PublicKey, InvalidSignature = _ed25519()
    except Exception:                                    # noqa: BLE001
        return False
    try:
        raw = base64.b64decode(keys[kid], validate=True)
        sig = base64.b64decode(b64, validate=True)
        if key_id(raw) != kid:
            return False
        Ed25519PublicKey.from_public_bytes(raw).verify(sig, data)
        return True
    except (InvalidSignature, ValueError, binascii.Error, TypeError):
        return False


def safe_rel(path):
    """`path` as a plain relative posix path, or None when it is anything else.

    Rejects absolute paths, drive letters, backslashes, empty/"."/".."
    components, and the names this module keeps at the top of a tree (.fb_*).
    """
    if not isinstance(path, str) or not path or "\x00" in path or "\\" in path:
        return None
    if path.startswith("/") or ":" in path:
        return None
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    if parts[0].startswith(".fb_"):
        return None
    return path


def parse_manifest(data):
    """The manifest as a dict, checked field by field. Raises UpdateError.

    Only call this on bytes whose signature already verified: the checks here
    are about a well-formed release, not about trusting one.
    """
    try:
        m = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise UpdateError(f"The update's manifest can't be read ({e}).") from None
    bad = UpdateError("The update's manifest is not in a form this FrostByte understands.")
    if not isinstance(m, dict) or m.get("format") != FORMAT:
        raise bad
    if not isinstance(m.get("version"), str) or not VERSION_RE.match(m["version"]):
        raise bad
    if not isinstance(m.get("runtime_epoch"), int):
        raise bad
    files = m.get("files")
    if not isinstance(files, dict) or not files:
        raise bad
    clean = {}
    for rel, entry in files.items():
        if safe_rel(rel) is None or not isinstance(entry, list) or len(entry) != 3:
            raise bad
        sha, size, x = entry
        if not isinstance(sha, str) or not _SHA_RE.match(sha) \
                or not isinstance(size, int) or size < 0 or x not in (0, 1):
            raise bad
        clean[rel] = (sha, size, x)
    # core/fb_launchpick.py since the 2026-09-22 reorg. A pack that still
    # names it flat was built for runtime epoch 1, whose launcher looks for it
    # in the app root -- the epoch check turns that release into an installer
    # long before this, so the two spellings never have to coexist here.
    for must in ("VERSION", "frostbyte_gui.py", "core/fb_launchpick.py",
                 EPOCH_FILE):
        if must not in clean:
            raise bad
    packs = m.get("packs")
    if not isinstance(packs, list) or not packs:
        raise bad
    for p in packs:
        if not isinstance(p, dict):
            raise bad
        name, frm = p.get("name"), p.get("from")
        if not isinstance(name, str) or not name or "/" in name or "\\" in name:
            raise bad
        if frm is not None and (not isinstance(frm, str) or not VERSION_RE.match(frm)):
            raise bad
        if not isinstance(p.get("sha256"), str) or not _SHA_RE.match(p["sha256"]) \
                or not isinstance(p.get("size"), int) or p["size"] <= 0:
            raise bad
    if not any(p.get("from") is None for p in packs):
        raise bad                       # every release carries a full pack
    m["files"] = clean
    return m


# --- the pointer and the boot handshake -----------------------------------------

def _write_json(path, data):
    """Write `data` to `path` atomically (temp file + rename)."""
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def _read_json(path, limit=65536):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(limit + 1)
        if len(raw) > limit:
            return None
        d = json.loads(raw.decode("utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def pointer():
    """The launcher's pointer (current.json) as a dict, or None."""
    vers = versions_dir()
    if not vers:
        return None
    p = _read_json(os.path.join(vers, POINTER))
    if not p or not isinstance(p.get("version"), str) or not VERSION_RE.match(p["version"]):
        return None
    return p


def _pointer_tree():
    """(version, tree) the pointer names if it still matches the installed
    tree and the tree finished verifying — failed or not — else None."""
    p, vers = pointer(), versions_dir()
    if not p or not vers or p.get("base_version") != base_version():
        return None
    tree = os.path.join(vers, p["version"])
    if not os.path.isfile(os.path.join(tree, READY)):
        return None
    return p["version"], tree


def staged_version():
    """The version the launcher will start next time, when that is an update
    other than the one running now; else None."""
    pt = _pointer_tree()
    if not pt:
        return None
    version, tree = pt
    if os.path.exists(os.path.join(tree, FAILED)):
        return None
    return None if version == running_version() else version


def rolled_back():
    """The version the launcher gave up on (it never came up), or None."""
    pt = _pointer_tree()
    if not pt:
        return None
    version, tree = pt
    if os.path.exists(os.path.join(tree, FAILED)) and version != running_version():
        return version
    return None


def undo():
    """Forget the pointer: the next launch starts the installed tree.

    Returns the version that was pointed at, or None. The tree itself stays
    until the next update prunes it.
    """
    p, vers = pointer(), versions_dir()
    if not vers:
        return None
    with contextlib.suppress(OSError):
        os.remove(os.path.join(vers, POINTER))
    return p["version"] if p else None


def mark_booted():
    """Tell the launcher this update came up (see fb_launchpick). Never raises.

    Called by the GUI once its window has been up for a while. A no-op for
    the installed tree, which is never on probation.
    """
    try:
        home = running_home()
        if not is_staged_run() or not os.path.isfile(os.path.join(home, READY)):
            return False
        if not os.path.exists(os.path.join(home, BOOTED)):
            _write_json(os.path.join(home, BOOTED),
                        {"version": running_version(), "booted": _now_iso()})
        with contextlib.suppress(OSError):
            os.remove(os.path.join(home, TRYING))
        return True
    except Exception as e:                               # noqa: BLE001
        log.warning("could not mark this update as started: %s", e)
        return False


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# --- planning ---------------------------------------------------------------------

def _ua():
    v = fb_version.version() if fb_version else None
    return f"FrostByte/{v or 'dev'}"


def _fetch_small(url, limit, timeout=TIMEOUT):
    if not str(url).startswith("https://"):
        raise UpdateError("Refusing to fetch an update over anything but HTTPS.")
    req = urllib.request.Request(url, headers={"User-Agent": _ua()})
    try:
        with _urlopen(req, timeout=timeout) as r:
            data = r.read(limit + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UpdateError(f"Couldn't reach the releases page ({e}).") from None
    if len(data) > limit:
        raise UpdateError("An update file was far larger than it should be; not using it.")
    return data


def _sources():
    """Trees on disk an update could be built from, best first: (version, dir)."""
    out, seen = [], set()
    pt = _pointer_tree()
    cands = []
    if pt and not os.path.exists(os.path.join(pt[1], FAILED)):
        cands.append(pt)
    cands.append((running_version(), running_home()))
    if base_home():
        cands.append((base_version(), base_home()))
    for version, tree in cands:
        if not version or not tree:
            continue
        key = os.path.normcase(os.path.realpath(tree))
        if key in seen:
            continue
        seen.add(key)
        out.append((version, tree))
    return out


def plan(release, timeout=TIMEOUT):
    """What updating to `release` would take. Network: never on the GUI thread.

    `release` is fb_updates.check(detail=True)'s answer. Returns a dict whose
    "kind" is:
      "app"        an app update: "size" bytes to download (0 when the tree is
                   already here and only needs re-pointing)
      "ready"      already downloaded and verified; a restart switches to it
      "installer"  this one needs the installer ("reason" says why)
    Raises UpdateError when the release carries an app update that fails
    verification — that is never quietly turned into "use the installer".
    """
    version = release.get("version")
    info = {"version": version, "url": release.get("url"),
            "notes": release.get("notes") or ""}
    ok, why = availability()
    if not ok:
        return dict(info, kind="installer", reason=why)
    if not isinstance(version, str) or not VERSION_RE.match(version):
        return dict(info, kind="installer",
                    reason="The release's version number isn't one FrostByte can use.")
    assets = release.get("assets") or {}
    mname = MANIFEST_NAME.format(version=version)
    if mname not in assets or mname + SIG_SUFFIX not in assets:
        return dict(info, kind="installer",
                    reason="This release was published without an app update, "
                           "so it comes as an installer.")
    data = _fetch_small(assets[mname]["url"], MAX_MANIFEST_BYTES, timeout)
    sig = _fetch_small(assets[mname + SIG_SUFFIX]["url"], MAX_SIG_BYTES, timeout)
    if not verify_manifest(data, sig.decode("ascii", "replace")):
        log.warning("app update %s: manifest signature did not verify", version)
        raise UpdateError(
            f"The update to {version} is not signed by the FrostByte release "
            f"key, so FrostByte won't use it. Nothing was installed.")
    m = parse_manifest(data)
    if m["version"] != version:
        raise UpdateError(f"The update for {version} describes {m['version']} "
                          f"instead; not using it.")
    epoch = runtime_epoch(base_home())
    if m["runtime_epoch"] != epoch:
        return dict(info, kind="installer",
                    reason=f"FrostByte {version} is built for a newer runtime "
                           f"than this install has, so it comes as an installer "
                           f"(runtime {m['runtime_epoch']}; this install has {epoch}).")
    pt = _pointer_tree()
    if pt and pt[0] == version and version != running_version() \
            and not os.path.exists(os.path.join(pt[1], FAILED)):
        return dict(info, kind="ready")
    full = next(p for p in m["packs"] if p.get("from") is None)
    deltas = {p["from"]: p for p in m["packs"] if p.get("from")}
    pack, source = full, None
    for sv, tree in _sources():
        if sv in deltas:
            pack, source = deltas[sv], tree
            break
    for p in (pack, full):
        if p["name"] not in assets:
            if p is full:
                return dict(info, kind="installer",
                            reason="This release's app update is incomplete, "
                                   "so it comes as an installer.")
            pack, source = full, None
    final = os.path.join(versions_dir(), version)
    size = pack["size"]
    if _has_verified_copy(final, data):
        size = 0
    return dict(info, kind="app", manifest=m, manifest_bytes=data,
                sig=sig.decode("ascii"), pack=pack, full=full, source=source,
                urls={n: a["url"] for n, a in assets.items()}, size=size)


def _has_verified_copy(tree, manifest_bytes):
    """True when `tree` was already built and verified against these exact
    manifest bytes (and did not fail to start)."""
    if not os.path.isfile(os.path.join(tree, READY)) \
            or os.path.exists(os.path.join(tree, FAILED)):
        return False
    try:
        with open(os.path.join(tree, MANIFEST_COPY), "rb") as fh:
            return fh.read() == manifest_bytes
    except OSError:
        return False


# --- staging --------------------------------------------------------------------------

@contextlib.contextmanager
def _lock(vers):
    path = os.path.join(vers, LOCK)
    for attempt in (0, 1):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            break
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(path)
            except OSError:
                age = _STALE_LOCK_S
            if attempt or age < _STALE_LOCK_S:
                raise UpdateError("Another FrostByte window is already installing "
                                  "an update.") from None
            with contextlib.suppress(OSError):
                os.remove(path)
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        with contextlib.suppress(OSError):
            os.remove(path)


def _sweep(vers):
    """Remove what a crashed or canceled run left behind. Holding the lock
    means nothing else is working in here."""
    for name in os.listdir(vers):
        full = os.path.join(vers, name)
        if name.startswith((".staging-", ".trash-")):
            shutil.rmtree(full, ignore_errors=True)
        elif name.startswith((".download-", ".tmp-")):
            with contextlib.suppress(OSError):
                os.remove(full)


def prune(keep=()):
    """Delete update trees nobody will start: everything but `keep`, the
    pointer's tree and the running tree. Errors are ignored (on Windows a
    tree some leftover process still runs from cannot be deleted, and will
    be tried again next time)."""
    vers = versions_dir()
    if not vers or not os.path.isdir(vers):
        return
    keep = set(k for k in keep if k)
    p = pointer()
    if p:
        keep.add(p["version"])
    rv = running_version()
    if rv and is_staged_run():
        keep.add(rv)
    for name in os.listdir(vers):
        full = os.path.join(vers, name)
        if VERSION_RE.match(name) and name not in keep and os.path.isdir(full):
            if _in_versions(running_home()) and \
                    os.path.realpath(full) == os.path.realpath(running_home()):
                continue
            shutil.rmtree(full, ignore_errors=True)


def _check_space(vers, m, pack):
    need = sum(e[1] for e in m["files"].values()) + pack["size"] + (64 << 20)
    try:
        free = shutil.disk_usage(vers).free
    except OSError:
        return
    if free < need:
        raise UpdateError(f"Not enough free disk space for the update: it needs "
                          f"about {need >> 20} MB and {free >> 20} MB is free.")


def _download(url, dest, size, sha, progress, cancel):
    if not str(url).startswith("https://"):
        raise UpdateError("Refusing to fetch an update over anything but HTTPS.")
    req = urllib.request.Request(url, headers={"User-Agent": _ua()})
    h, n = hashlib.sha256(), 0
    try:
        with _urlopen(req, timeout=TIMEOUT) as r, open(dest, "wb") as out:
            while True:
                if cancel is not None and cancel.is_set():
                    raise Canceled("Update canceled.")
                chunk = r.read(_CHUNK)
                if not chunk:
                    break
                n += len(chunk)
                if n > size:
                    raise UpdateError("The download is larger than the release "
                                      "says it is; not using it.")
                h.update(chunk)
                out.write(chunk)
                if progress:
                    progress("download", n, size)
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"The download failed ({e}). Try again later.") from None
    if n != size or h.hexdigest() != sha:
        raise UpdateError("The download didn't match the release's checksum; "
                          "not using it. Try again later.")


def _dest(root, rel):
    return os.path.join(root, *rel.split("/"))


def _finish_file(path, x):
    if os.name != "nt":
        os.chmod(path, 0o755 if x else 0o644)


def _write_verified(src, dst, entry):
    """Copy the stream `src` to a NEW file `dst`, proving it is `entry`."""
    sha, size, x = entry
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    h, n = hashlib.sha256(), 0
    with open(dst, "xb") as out:
        while True:
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            n += len(chunk)
            if n > size:
                break
            h.update(chunk)
            out.write(chunk)
    if n != size or h.hexdigest() != sha:
        with contextlib.suppress(OSError):
            os.remove(dst)
        return False
    _finish_file(dst, x)
    return True


def _hash_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                return h.hexdigest()
            h.update(chunk)


def _extract(pack_path, tmp, files, progress, cancel):
    """Unpack `pack_path` into `tmp`, file by file, verifying as it goes.
    Returns the set of paths written."""
    written = set()
    try:
        tar = tarfile.open(pack_path, "r:*")
    except (tarfile.TarError, OSError) as e:
        raise UpdateError(f"The update pack can't be opened ({e}).") from None
    with tar:
        for member in tar:
            if cancel is not None and cancel.is_set():
                raise Canceled("Update canceled.")
            if member.isdir():
                continue
            rel = safe_rel(member.name)
            if not member.isfile() or rel is None:
                raise UpdateError(f"The update pack holds something that isn't a "
                                  f"plain file ({member.name!r}); not using it.")
            entry = files.get(rel)
            if entry is None or rel in written or member.size != entry[1]:
                raise UpdateError(f"The update pack doesn't match its manifest at "
                                  f"{rel!r}; not using it.")
            src = tar.extractfile(member)
            try:
                good = src is not None and _write_verified(src, _dest(tmp, rel), entry)
            except OSError as e:
                raise UpdateError(f"Couldn't write {rel!r} from the update ({e}).") from None
            if not good:
                raise UpdateError(f"{rel!r} in the update pack failed its "
                                  f"checksum; not using it.")
            written.add(rel)
            if progress:
                progress("unpack", len(written), len(files))
    return written


def _fill_from(source, tmp, missing, files, progress, cancel, done_before):
    """Take every `missing` file from the tree at `source`, proving each one.

    A tree this module wrote (under the versions folder) is hard-linked from
    where the filesystem allows it: those trees are never modified in place,
    so a shared inode is safe and saves a full copy per update. The installed
    tree is only ever copied — an installer may rewrite its files in place.
    """
    link_ok = _in_versions(source)
    done = done_before
    for rel in missing:
        if cancel is not None and cancel.is_set():
            raise Canceled("Update canceled.")
        entry = files[rel]
        src, dst = _dest(source, rel), _dest(tmp, rel)
        linked = False
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if link_ok:
                try:
                    os.link(src, dst)
                    linked = True
                except OSError:
                    linked = False
            if linked:
                ok = os.path.getsize(dst) == entry[1] and _hash_file(dst) == entry[0]
                if not ok:
                    os.remove(dst)
            else:
                with open(src, "rb") as fh:
                    ok = _write_verified(fh, dst, entry)
        except OSError:
            ok = False
        if not ok:
            raise _NeedFull(rel)
        if not linked:
            _finish_file(dst, entry[2])
        done += 1
        if progress:
            progress("copy", done, len(files))


def _assemble(plan_, pack, source, progress, cancel):
    """Build a complete, verified tree for `plan_` in a staging folder."""
    vers = versions_dir()
    m = plan_["manifest"]
    files = m["files"]
    tmp = tempfile.mkdtemp(prefix=f".staging-{m['version']}-", dir=vers)
    part = os.path.join(vers, ".download-" + pack["name"])
    try:
        _download(plan_["urls"][pack["name"]], part, pack["size"], pack["sha256"],
                  progress, cancel)
        written = _extract(part, tmp, files, progress, cancel)
        missing = [rel for rel in files if rel not in written]
        if missing:
            if pack.get("from") is None or not source:
                raise UpdateError("The full update pack is missing files; not using it.")
            _fill_from(source, tmp, missing, files, progress, cancel, len(written))
        return tmp
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        with contextlib.suppress(OSError):
            os.remove(part)


def _compile(tree):
    """Byte-compile the new tree now, so its first start is not a cold one.
    An optimization only: whatever is left uncompiled runs exactly the same."""
    flags = 0x08000000 if os.name == "nt" else 0        # CREATE_NO_WINDOW
    try:
        subprocess.run([sys.executable, "-s", "-m", "compileall", "-q", "-j0", tree],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=900, creationflags=flags, check=False)
    except Exception as e:                               # noqa: BLE001
        log.info("byte-compiling the update was skipped: %s", e)


def _install_tree(tmp, final, plan_):
    """Move a verified staging tree into place and mark it ready."""
    vers = versions_dir()
    with open(os.path.join(tmp, MANIFEST_COPY), "wb") as fh:
        fh.write(plan_["manifest_bytes"])
    with open(os.path.join(tmp, MANIFEST_COPY + SIG_SUFFIX), "w", encoding="ascii") as fh:
        fh.write(plan_["sig"].strip() + "\n")
    if os.path.exists(final):
        trash = tempfile.mkdtemp(prefix=".trash-", dir=vers)
        os.replace(final, os.path.join(trash, "old"))
        shutil.rmtree(trash, ignore_errors=True)
    os.replace(tmp, final)
    _compile(final)
    _write_json(os.path.join(final, READY),
                {"version": plan_["manifest"]["version"], "verified": _now_iso(),
                 "files": len(plan_["manifest"]["files"]),
                 "pack": plan_["pack"]["name"]})


def _point_at(version, pack_name):
    _write_json(os.path.join(versions_dir(), POINTER), {
        "version": version,
        "base_version": base_version(),
        "runtime_epoch": runtime_epoch(base_home()),
        "staged": _now_iso(),
        "pack": pack_name,
    })


def stage(plan_, progress=None, cancel=None):
    """Download, verify and install the update `plan()` described, and point
    the launcher at it. Returns the new tree's path. Never on the GUI thread.

    `progress(phase, done, total)` is called from this thread; phase is
    "download" (bytes), "unpack" or "copy" (files). `cancel` is a
    threading.Event; setting it stops the work and leaves nothing behind.
    Raises UpdateError (Canceled included) with a message for the user.
    """
    if plan_.get("kind") != "app":
        raise UpdateError("There is no app update to install.")
    ok, why = availability()
    if not ok:
        raise UpdateError(why)
    vers = versions_dir()
    m = plan_["manifest"]
    version = m["version"]
    final = os.path.join(vers, version)
    with _lock(vers):
        _sweep(vers)
        if _has_verified_copy(final, plan_["manifest_bytes"]):
            # Already here (downloaded before, then undone): prove it again and
            # point at it -- no download.
            if all(os.path.isfile(_dest(final, rel))
                   and _hash_file(_dest(final, rel)) == e[0]
                   for rel, e in m["files"].items()):
                _point_at(version, plan_["pack"]["name"])
                prune(keep=(version,))
                return final
        _check_space(vers, m, plan_["full"])
        try:
            tmp = _assemble(plan_, plan_["pack"], plan_.get("source"), progress, cancel)
        except _NeedFull as e:
            log.info("app update %s: %s differs on disk; using the full pack", version, e)
            tmp = _assemble(plan_, plan_["full"], None, progress, cancel)
        _install_tree(tmp, final, plan_)
        _point_at(version, plan_["pack"]["name"])
        prune(keep=(version,))
    log.info("app update %s is staged at %s", version, final)
    return final

#!/usr/bin/env python3
"""make_app_update.py — build, sign and check FrostByte's app updates.

WHAT AN APP UPDATE IS. An installer carries two things: the bundled runtime
(Python, Qt, cartopy, GDAL ... 3.6 GB unpacked) and FrostByte's own files
(the `git archive` tree, ~330 MB). Most releases change only the second, and
only a few MB of it. An app update is that tree described file by file in a
signed manifest, plus packs holding what changed since recent releases. The
running app (fb_appupdate) downloads the smallest pack that gets it there,
proves every file against the manifest, and the launcher (fb_launchpick)
starts the new tree next time. The runtime stays the one the installer put
down, which is why every manifest names a RUNTIME EPOCH (below).

WHAT A RELEASE PUBLISHES, next to the .deb and the .exe:

    frostbyte-app-<ver>.json              the manifest: each file's sha256 + size
    frostbyte-app-<ver>.json.sig          its Ed25519 signature
    frostbyte-app-<ver>.tar.gz            the whole tree, for when no delta fits
    frostbyte-app-<old>-to-<ver>.tar.gz   what changed since <old>, one per
                                          recent release that had a manifest

COMMANDS

    keygen       make the release signing key (once, ever); prints the line
                 to paste into fb_appupdate.PUBLIC_KEYS
    build        manifest + packs + signature from a staged tree (stage/)
    fingerprint  this checkout's runtime fingerprint, against the epoch file
    verify       check a manifest's signature against fb_appupdate's keys

    packaging/linux/build_deb_local.sh runs `build` after staging, so a normal
    release build produces these files in dist/ beside the .deb.

THE RUNTIME EPOCH. An app update only carries FrostByte's files, so it must
only reach installs whose runtime it was built for. RUNTIME_FILES below are
everything that decides that runtime -- the environment, the vendored wheels,
the launchers, the installer scripts and the workflows that build the env --
and packaging/runtime_epoch.txt pairs each epoch with their fingerprint.
test_appupdate fails the moment they drift apart, and `build` refuses to run,
so a runtime change cannot ship as an app update by accident: add a line with
the next epoch and the new fingerprint (`fingerprint` prints it), and the
release reaches older installs as an installer instead. Comment-only edits do
not count.

THE KEY lives outside the repo -- by default
~/.config/frostbyte-release/app-update-ed25519.pem, mode 600, or wherever
FROSTBYTE_UPDATE_KEY points. It never goes into git, a workflow, a secret
store or an installer: whoever holds it can put code on every install. Back it
up somewhere offline. Lose it and installs cannot take app updates again until
a release that trusts a new key is installed from its installer.
"""
import argparse
import base64
import gzip
import hashlib
import json
import os
import sys
import tarfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if REPO not in sys.path:
    sys.path.insert(0, REPO)
import fb_sources                              # noqa: E402  (REPO is on the path)
fb_sources.install()                           # ...now the source folders are too
import fb_appupdate as fau  # noqa: E402  (after the path fix above)

DEFAULT_KEY = os.environ.get("FROSTBYTE_UPDATE_KEY") or os.path.join(
    os.path.expanduser("~"), ".config", "frostbyte-release", "app-update-ed25519.pem")
DEFAULT_REPO = "cardboardsinxoverx/frostbyte-releases"

# Everything that decides the runtime an app update runs on. Globs are
# relative to the repo root. fb_launchpick.py is NOT here as a file: the
# launcher runs the INSTALLED copy of it, so what an update must agree with is
# its protocol (the file names and the version rule), which is fingerprinted
# on its own below -- tuning its boot policy is not a runtime change.
RUNTIME_FILES = (
    "environment.yml",
    "packaging/webengine-requirements.txt",
    "packaging/wheels/*.whl",
    "packaging/linux/frostbyte",
    "packaging/linux/postinst",
    "packaging/linux/prerm",
    "packaging/linux/build_deb.sh",
    "packaging/linux/build_deb_local.sh",
    "packaging/windows/launch.bat",
    "packaging/windows/finalize_env.bat",
    "packaging/windows/frostbyte.iss",
    "packaging/windows/build_exe_local.ps1",
    ".github/workflows/build-linux.yml",
    ".github/workflows/build-windows.yml",
)


def die(msg):
    print(f"make_app_update: {msg}", file=sys.stderr)
    sys.exit(1)


# --- the runtime fingerprint ------------------------------------------------------

def _normalized(rel, data):
    """`data` with what cannot change behavior taken out: blank lines and
    whole-line comments, in each file type's own comment syntax. A shebang
    stays; so does anything after code on the same line."""
    if rel.endswith(".whl"):
        return data
    ext = os.path.splitext(rel)[1].lower()
    keep = []
    for line in data.decode("utf-8", "replace").replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if not s:
            continue
        low = s.lower()
        if ext == ".iss":                       # ; comments; # is the preprocessor
            if s.startswith(";"):
                continue
        elif ext == ".bat":
            if low == "rem" or low.startswith(("rem ", "rem\t", "::", "@rem")):
                continue
        elif s.startswith("#") and not s.startswith("#!"):
            continue
        keep.append(line.rstrip())
    return "\n".join(keep).encode("utf-8")


def _launchpick_protocol(root):
    """The parts of fb_launchpick an update has to agree with, as text."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_fb_launchpick_fp", os.path.join(root, "core", "fb_launchpick.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    names = ("POINTER", "READY", "TRYING", "BOOTED", "FAILED")
    return repr(tuple(getattr(mod, n) for n in names) + (mod.VERSION_RE.pattern,))


def runtime_fingerprint(root=REPO):
    """16 hex digits that change when anything in RUNTIME_FILES really does."""
    import glob
    h = hashlib.sha256()
    for pattern in RUNTIME_FILES:
        hits = sorted(glob.glob(os.path.join(root, *pattern.split("/"))))
        if not hits and "*" not in pattern:
            raise FileNotFoundError(f"runtime file missing: {pattern}")
        for path in hits:
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            with open(path, "rb") as fh:
                body = _normalized(rel, fh.read())
            h.update(rel.encode() + b"\0" + hashlib.sha256(body).digest())
    h.update(b"fb_launchpick.py#protocol\0" + _launchpick_protocol(root).encode())
    return h.hexdigest()[:16]


def epoch_rows(root=REPO):
    return fau.read_epochs(os.path.join(root, *fau.EPOCH_FILE.split("/")))


# --- trees, packs, manifests -------------------------------------------------------

def scan_tree(stage):
    """{rel: (sha256, size, x)} for every file under `stage`.

    __pycache__ is skipped (postinst and fb_appupdate make their own). A
    symlink is an error: neither installer ships one and the updater cannot
    represent one.
    """
    files = {}
    for dirpath, dirnames, filenames in os.walk(stage):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, stage).replace(os.sep, "/")
            if os.path.islink(full):
                die(f"{rel} is a symlink; the app tree must not contain links")
            if name.endswith((".pyc", ".pyo")):
                continue
            if fau.safe_rel(rel) is None:
                die(f"{rel!r} is not a path an update can carry")
            st = os.stat(full)
            files[rel] = (fau._hash_file(full), st.st_size, 1 if st.st_mode & 0o111 else 0)
    return files


def write_pack(path, stage, rels, files, mtime):
    """A deterministic tar.gz of `rels` (sorted, fixed times and owners)."""
    raw = open(path, "wb")
    try:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=6,
                           mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for rel in sorted(rels):
                    sha, size, x = files[rel]
                    info = tarfile.TarInfo(rel)
                    info.size = size
                    info.mode = 0o755 if x else 0o644
                    info.mtime = mtime
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    with open(os.path.join(stage, *rel.split("/")), "rb") as fh:
                        tar.addfile(info, fh)
    finally:
        raw.close()
    return fau._hash_file(path), os.path.getsize(path)


def delta_rels(files, previous_files):
    """What a tree at `previous_files` lacks to become `files`: new files, and
    files whose content OR executable bit changed (a reused file keeps its
    old mode, so a mode change has to travel)."""
    out = []
    for rel, (sha, _size, x) in files.items():
        old = previous_files.get(rel)
        if old is None or old[0] != sha or old[2] != x:
            out.append(rel)
    return out


def sign(data, key_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    with open(key_path, "rb") as fh:
        key = serialization.load_pem_private_key(fh.read(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        die(f"{key_path} is not an Ed25519 key")
    raw = key.public_key().public_bytes(serialization.Encoding.Raw,
                                        serialization.PublicFormat.Raw)
    sig = base64.b64encode(key.sign(data)).decode("ascii")
    return f"ed25519:{fau.key_id(raw)}:{sig}\n"


# --- previous releases (the "from" side of each delta) -----------------------------------

def _get(url, limit):
    req = urllib.request.Request(url, headers={
        "User-Agent": "FrostByte-release-tool",
        "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{url} is larger than {limit} bytes")
    return data


def _load_previous(data, sig, where, keys):
    if not fau.verify_manifest(data, sig, keys=keys):
        print(f"  ! {where}: signature does not verify -- no delta from it")
        return None
    try:
        return fau.parse_manifest(data)
    except fau.UpdateError as e:
        print(f"  ! {where}: {e} -- no delta from it")
        return None


def fetch_previous(repo, count, current, keys):
    """Signed manifests of the `count` newest releases on `repo` older than
    `current`. Offline or rate-limited means no deltas, not a failed build."""
    import fb_version
    found = []
    try:
        rels = json.loads(_get(f"https://api.github.com/repos/{repo}/releases?per_page=30",
                               8 << 20).decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"  ! could not list {repo}'s releases ({e}); building without deltas")
        return found
    cur = fb_version.version_tuple(current)
    cands = []
    for rel in rels if isinstance(rels, list) else ():
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        v = str(rel.get("tag_name") or "")
        v = v[1:] if v[:1] in ("v", "V") else v
        vt = fb_version.version_tuple(v)
        if vt is None or cur is None or vt >= cur:
            continue
        assets = {a.get("name"): a.get("browser_download_url")
                  for a in rel.get("assets") or () if isinstance(a, dict)}
        name = fau.MANIFEST_NAME.format(version=v)
        if name in assets and name + fau.SIG_SUFFIX in assets:
            cands.append((vt, v, assets[name], assets[name + fau.SIG_SUFFIX]))
    for _vt, v, murl, surl in sorted(cands, reverse=True)[:count]:
        try:
            data = _get(murl, fau.MAX_MANIFEST_BYTES)
            sig = _get(surl, fau.MAX_SIG_BYTES).decode("ascii", "replace")
        except (urllib.error.URLError, OSError, ValueError) as e:
            print(f"  ! {v}: could not download its manifest ({e}) -- no delta from it")
            continue
        m = _load_previous(data, sig, v, keys)
        if m:
            found.append(m)
    return found


# --- commands --------------------------------------------------------------------------

def cmd_keygen(args):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    path = os.path.abspath(os.path.expanduser(args.key))
    if os.path.exists(path):
        die(f"{path} already exists -- refusing to replace a release key")
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    if os.name != "nt":
        os.chmod(d, 0o700)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    raw = key.public_key().public_bytes(serialization.Encoding.Raw,
                                        serialization.PublicFormat.Raw)
    kid, b64 = fau.key_id(raw), base64.b64encode(raw).decode("ascii")
    print(f"private key: {path}  (mode 600 -- back it up offline, never commit it)")
    print("public key, for fb_appupdate.PUBLIC_KEYS:")
    print(f'    "{kid}": "{b64}",')


def cmd_fingerprint(args):
    fp = runtime_fingerprint(REPO)
    rows = epoch_rows(REPO)
    last = rows[-1] if rows else (None, None)
    print(f"runtime fingerprint: {fp}")
    print(f"epoch file's last row: epoch {last[0]}  fingerprint {last[1]}")
    if last[1] == fp:
        print("in step -- nothing to bump")
        return 0
    nxt = (last[0] or 0) + 1
    print(f"OUT OF STEP: the runtime changed. Add this line to {fau.EPOCH_FILE}:")
    print(f"{nxt}  {fp}")
    return 1


def cmd_verify(args):
    with open(args.manifest, "rb") as fh:
        data = fh.read()
    with open(args.sig or args.manifest + fau.SIG_SUFFIX, "r", encoding="ascii") as fh:
        sig = fh.read()
    if not fau.verify_manifest(data, sig):
        print("SIGNATURE DOES NOT VERIFY against fb_appupdate.PUBLIC_KEYS")
        return 1
    m = fau.parse_manifest(data)
    print(f"OK: FrostByte {m['version']}, runtime epoch {m['runtime_epoch']}, "
          f"{len(m['files'])} files, packs: "
          + ", ".join(p["name"] for p in m["packs"]))
    return 0


def cmd_build(args):
    stage = os.path.abspath(args.stage)
    out = os.path.abspath(args.out)
    if not os.path.isfile(os.path.join(stage, "frostbyte_gui.py")):
        die(f"{stage} is not a staged app tree (no frostbyte_gui.py)")
    version = fau._read_line(os.path.join(stage, "VERSION"))
    if not version or not fau.VERSION_RE.match(version):
        die(f"{stage}/VERSION is missing or not a release version: {version!r}")
    epoch = fau.runtime_epoch(stage)
    if epoch is None:
        die(f"{stage} has no {fau.EPOCH_FILE}")
    stage_rows = fau.read_epochs(os.path.join(stage, *fau.EPOCH_FILE.split("/")))
    fp = runtime_fingerprint(REPO)
    if stage_rows[-1][1] != fp and not args.ignore_fingerprint:
        die(f"the runtime changed since epoch {epoch} (fingerprint {fp}, epoch "
            f"file says {stage_rows[-1][1]}). Bump {fau.EPOCH_FILE} -- run "
            f"`{os.path.relpath(__file__, REPO)} fingerprint` -- commit, restage.")
    key = os.path.abspath(os.path.expanduser(args.key))
    if not os.path.isfile(key):
        die(f"no signing key at {key} -- app update NOT built. (The installers "
            f"are unaffected; this only means the release will offer the "
            f"installer instead of an app update.)")
    keys = dict(fau.PUBLIC_KEYS)
    if args.trust_key:
        kid, _, b64 = args.trust_key.partition(":")
        keys[kid] = b64

    print(f"[app update] scanning {stage} ...")
    files = scan_tree(stage)
    for must in ("VERSION", "frostbyte_gui.py", "core/fb_launchpick.py", fau.EPOCH_FILE):
        if must not in files:
            die(f"the staged tree is missing {must}")
    mtime = int(args.mtime if args.mtime is not None else time.time())
    os.makedirs(out, exist_ok=True)

    previous = []
    for p in args.previous or ():
        with open(p, "rb") as fh:
            data = fh.read()
        with open(p + fau.SIG_SUFFIX, "r", encoding="ascii") as fh:
            sig = fh.read()
        m = _load_previous(data, sig, p, keys)
        if m:
            previous.append(m)
    if args.fetch_previous:
        print(f"[app update] looking for the last {args.fetch_previous} releases' "
              f"manifests on {args.repo} ...")
        previous += fetch_previous(args.repo, args.fetch_previous, version, keys)

    packs = []
    full_name = fau.FULL_PACK_NAME.format(version=version)
    sha, size = write_pack(os.path.join(out, full_name), stage, files, files, mtime)
    packs.append({"name": full_name, "from": None, "sha256": sha, "size": size})
    print(f"  {full_name:44s} {size / 1e6:8.1f} MB  ({len(files)} files)")
    seen = set()
    for pm in previous:
        old = pm["version"]
        if old == version or old in seen or pm["runtime_epoch"] != epoch:
            if pm["runtime_epoch"] != epoch:
                print(f"  - no delta from {old}: it was built for runtime "
                      f"{pm['runtime_epoch']}, this is {epoch}")
            continue
        seen.add(old)
        rels = delta_rels(files, pm["files"])
        name = fau.DELTA_PACK_NAME.format(old=old, new=version)
        sha, size = write_pack(os.path.join(out, name), stage, rels, files, mtime)
        packs.append({"name": name, "from": old, "sha256": sha, "size": size})
        print(f"  {name:44s} {size / 1e6:8.1f} MB  ({len(rels)} files changed)")

    manifest = {
        "format": fau.FORMAT,
        "app": "FrostByte",
        "version": version,
        "runtime_epoch": epoch,
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": {rel: list(e) for rel, e in sorted(files.items())},
        "packs": packs,
    }
    data = (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode("utf-8")
    fau.parse_manifest(data)                     # what every install will run
    sig = sign(data, key)
    if not fau.verify_manifest(data, sig, keys=keys):
        die("the signing key is not one fb_appupdate.PUBLIC_KEYS trusts -- every "
            "install would refuse this update. Paste the key's public line "
            "(from `keygen`) into fb_appupdate.PUBLIC_KEYS first.")
    mname = fau.MANIFEST_NAME.format(version=version)
    with open(os.path.join(out, mname), "wb") as fh:
        fh.write(data)
    with open(os.path.join(out, mname + fau.SIG_SUFFIX), "w", encoding="ascii") as fh:
        fh.write(sig)
    print(f"  {mname:44s} {len(data) / 1e3:8.1f} kB  (signed)")
    names = [mname, mname + fau.SIG_SUFFIX] + [p["name"] for p in packs]
    shown = os.path.relpath(out)
    if shown.startswith(".."):
        shown = out                      # outside the working dir: say it plainly
    print("[app update] done. Upload these with the installers:")
    print(f"  gh release upload v{version} -R {args.repo} \\")
    print("    " + " ".join(os.path.join(shown, n) for n in names))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen", help="make the release signing key (once)")
    k.add_argument("--key", default=DEFAULT_KEY)
    sub.add_parser("fingerprint", help="runtime fingerprint vs the epoch file")
    v = sub.add_parser("verify", help="check a manifest's signature")
    v.add_argument("manifest")
    v.add_argument("--sig")
    b = sub.add_parser("build", help="manifest, packs and signature from stage/")
    b.add_argument("--stage", default=os.path.join(REPO, "stage"))
    b.add_argument("--out", default=os.path.join(REPO, "dist"))
    b.add_argument("--key", default=DEFAULT_KEY)
    b.add_argument("--repo", default=DEFAULT_REPO)
    b.add_argument("--fetch-previous", type=int, default=3, metavar="N",
                   help="build deltas from the N newest releases that have "
                        "manifests (0: none)")
    b.add_argument("--previous", action="append", metavar="MANIFEST",
                   help="also build a delta from this local manifest (its .sig "
                        "beside it)")
    b.add_argument("--mtime", type=int, help=argparse.SUPPRESS)
    b.add_argument("--trust-key", help=argparse.SUPPRESS)     # tests: kid:b64
    b.add_argument("--ignore-fingerprint", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    return {"keygen": cmd_keygen, "fingerprint": cmd_fingerprint,
            "verify": cmd_verify, "build": cmd_build}[args.cmd](args) or 0


if __name__ == "__main__":
    sys.exit(main())

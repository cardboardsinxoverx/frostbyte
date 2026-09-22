"""App updates end to end: sign, build, plan, stage, pick, launch.

WHAT THIS PINS. fb_appupdate puts code on every install that says yes to it,
so the tests lean on the refusals: an unsigned or tampered manifest, a pack
with a path that climbs out, a link, a file the manifest does not list, a
file whose bytes do not match -- each must stop the update with nothing left
behind and nothing pointed at. Then the happy path the whole way through: a
real delta built by packaging/make_app_update.py from a previous release's
signed manifest, fetched through a stand-in for GitHub, staged, verified,
picked by fb_launchpick, and started by the real Linux launcher script.

No network, no Qt, no real release key: each test signs with a key it makes,
and fb_appupdate trusts only that key for the length of the test.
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
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import time

import pytest

import fb_appupdate as fau
import fb_launchpick
import fb_updates

REPO = _fb_sources.ROOT
sys.path.insert(0, os.path.join(REPO, "packaging"))
import make_app_update as mau                                   # noqa: E402

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization          # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import (   # noqa: E402
    Ed25519PrivateKey)


# --- helpers -------------------------------------------------------------------

class _Key:
    def __init__(self, tmp_path):
        self.key = Ed25519PrivateKey.generate()
        raw = self.key.public_key().public_bytes(serialization.Encoding.Raw,
                                                 serialization.PublicFormat.Raw)
        self.kid = fau.key_id(raw)
        self.b64 = base64.b64encode(raw).decode()
        self.path = str(tmp_path / "release-key.pem")
        with open(self.path, "wb") as fh:
            fh.write(self.key.private_bytes(serialization.Encoding.PEM,
                                            serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))

    def sign(self, data):
        return f"ed25519:{self.kid}:{base64.b64encode(self.key.sign(data)).decode()}\n"


@pytest.fixture
def key(tmp_path, monkeypatch):
    k = _Key(tmp_path)
    monkeypatch.setattr(fau, "PUBLIC_KEYS", {k.kid: k.b64})
    return k


def _tree(root, version, files, epoch=1):
    """An app tree: the files every manifest must list, plus `files`."""
    os.makedirs(root, exist_ok=True)
    base = {
        "VERSION": f"{version}\n",
        "frostbyte_gui.py": "print('gui')\n",
        "core/fb_launchpick.py": open(os.path.join(REPO, "core",
                                           "fb_launchpick.py")).read(),
        "packaging/runtime_epoch.txt": f"# test\n{epoch}  0000000000000000\n",
    }
    base.update(files)
    for rel, body in base.items():
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(body.encode() if isinstance(body, str) else body)
    return root


def _build(stage, out, key, previous=()):
    args = ["build", "--stage", stage, "--out", out, "--key", key.path,
            "--fetch-previous", "0", "--trust-key", f"{key.kid}:{key.b64}",
            "--ignore-fingerprint", "--mtime", "0"]
    for p in previous:
        args += ["--previous", p]
    assert mau.main(args) == 0
    return os.path.join(out, fau.MANIFEST_NAME.format(
        version=open(os.path.join(stage, "VERSION")).read().strip()))


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class _Server:
    """Stands in for GitHub: serves files by name, and remembers what was asked."""
    def __init__(self, monkeypatch):
        self.files, self.asked = {}, []
        monkeypatch.setattr(fau, "_urlopen", self._open)

    def add_dir(self, d):
        for name in os.listdir(d):
            self.files[name] = os.path.join(d, name)

    def _open(self, req, timeout=None):
        url = getattr(req, "full_url", req)
        name = url.rsplit("/", 1)[-1]
        self.asked.append(name)
        with open(self.files[name], "rb") as fh:
            return _Resp(fh.read())

    def release(self, version):
        return {"version": version, "url": f"https://example.invalid/v{version}",
                "notes": "What changed.",
                "assets": {n: {"url": f"https://example.invalid/dl/{n}",
                               "size": os.path.getsize(p)}
                           for n, p in self.files.items()}}


@pytest.fixture
def install(tmp_path, monkeypatch):
    """An installed 1.0.0: a base tree, a versions folder, the launcher's env."""
    base = _tree(str(tmp_path / "opt" / "app"), "1.0.0", {
        "product.py": "print('old')\n",
        "unchanged.py": "print('same')\n" * 200,
        "gone.py": "print('deleted in 1.0.1')\n",
        "tool.sh": "#!/bin/sh\necho hi\n",
        "data/table.csv": "a,b\n1,2\n",
    })
    os.chmod(os.path.join(base, "tool.sh"), 0o755)
    vers = str(tmp_path / "data" / "app-versions")
    monkeypatch.setenv("FROSTBYTE_BASE_HOME", base)
    monkeypatch.setenv("FROSTBYTE_HOME", base)
    monkeypatch.setenv("FROSTBYTE_APP_VERSIONS", vers)
    monkeypatch.delenv("FROSTBYTE_NO_APP_UPDATES", raising=False)
    return base, vers


def _release_101(tmp_path, key, base, server):
    """Build 1.0.0's manifest (the 'previous' release) and 1.0.1 with a delta."""
    out0 = str(tmp_path / "rel0")
    prev = _build(base, out0, key)
    stage1 = str(tmp_path / "stage1")
    shutil.copytree(base, stage1)
    _tree(stage1, "1.0.1", {"product.py": "print('new')\n",
                            "added/new_module.py": "X = 1\n"})
    os.remove(os.path.join(stage1, "gone.py"))
    out1 = str(tmp_path / "rel1")
    _build(stage1, out1, key, previous=[prev])
    server.add_dir(out1)
    return stage1


def _files(tree):
    """{rel: (sha256, x)} of a tree's app files: no __pycache__, and none of
    the .fb_* markers fb_appupdate keeps at the top of a staged tree."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(tree):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, tree).replace(os.sep, "/")
            if rel.startswith(".fb_") or name.endswith(".pyc"):
                continue
            out[rel] = (fau._hash_file(full), bool(os.stat(full).st_mode & stat.S_IXUSR))
    return out


def _same_tree(a, b):
    files = _files(a)
    assert files == _files(b)
    return files


# --- the two copies of the version rule and the marker names agree -----------------

def test_launchpick_and_appupdate_agree_on_the_protocol():
    assert fb_launchpick.VERSION_RE.pattern == fau.VERSION_RE.pattern
    for name in ("POINTER", "READY", "TRYING", "BOOTED", "FAILED"):
        assert getattr(fb_launchpick, name) == getattr(fau, name)


@pytest.mark.parametrize("v,ok", [
    ("0.5.6", True), ("10.20.30", True), ("1.2.3-rc1", True), ("1.2.3-rc.1", True),
    ("../x", False), ("1.2", False), ("1.2.3/..", False), ("1.2.3.", False),
    ("1.2.3-", False), (" 1.2.3", False), ("1.2.3\n", False), ("", False)])
def test_a_version_is_never_a_path(v, ok):
    assert bool(fau.VERSION_RE.match(v)) is ok


# --- the runtime epoch guard -----------------------------------------------------------

def test_the_runtime_epoch_is_current():
    """The runtime changed but the epoch did not -- an app update built now
    could land on installs whose runtime cannot run it. Add a row to
    packaging/runtime_epoch.txt with the next epoch and this fingerprint."""
    rows = mau.epoch_rows(REPO)
    fp = mau.runtime_fingerprint(REPO)
    assert rows, "packaging/runtime_epoch.txt has no rows"
    assert rows[-1][1] == fp, (
        f"runtime files changed: add the row `{rows[-1][0] + 1}  {fp}` to "
        f"packaging/runtime_epoch.txt (see its header)")


def test_epochs_only_go_up():
    epochs = [e for e, _fp in mau.epoch_rows(REPO)]
    assert epochs == sorted(set(epochs))


def test_comment_only_edits_do_not_move_the_fingerprint(tmp_path):
    for rel in mau.RUNTIME_FILES:
        if "*" in rel:
            continue
        src = os.path.join(REPO, *rel.split("/"))
        dst = os.path.join(tmp_path, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy(src, dst)
    # Into core/, where an app tree carries it -- runtime_fingerprint reads
    # the protocol out of that exact path.
    os.makedirs(os.path.join(tmp_path, "core"), exist_ok=True)
    shutil.copy(os.path.join(REPO, "core", "fb_launchpick.py"),
                os.path.join(tmp_path, "core"))
    before = mau.runtime_fingerprint(str(tmp_path))
    with open(os.path.join(tmp_path, "environment.yml"), "a") as fh:
        fh.write("\n# a note\n\n")
    assert mau.runtime_fingerprint(str(tmp_path)) == before
    with open(os.path.join(tmp_path, "environment.yml"), "a") as fh:
        fh.write("  - somethingnew\n")
    assert mau.runtime_fingerprint(str(tmp_path)) != before


# --- signatures --------------------------------------------------------------------------

def test_a_signature_verifies_and_a_tampered_manifest_does_not(key):
    data = b'{"x": 1}'
    sig = key.sign(data)
    assert fau.verify_manifest(data, sig)
    assert not fau.verify_manifest(b'{"x": 2}', sig)
    assert not fau.verify_manifest(data, sig.replace("ed25519", "rsa"))
    assert not fau.verify_manifest(data, "garbage")
    assert not fau.verify_manifest(data, "")


def test_a_key_the_app_does_not_list_is_refused(key, tmp_path):
    (tmp_path / "x").mkdir()
    stranger = _Key(tmp_path / "x")
    assert not fau.verify_manifest(b"data", stranger.sign(b"data"))


def test_the_real_release_key_is_listed():
    assert fau.PUBLIC_KEYS
    for kid, b64 in fau.PUBLIC_KEYS.items():
        assert fau.key_id(base64.b64decode(b64)) == kid


@pytest.mark.parametrize("path,ok", [
    ("a.py", True), ("dir/sub/a.py", True), ("/etc/passwd", False),
    ("../a", False), ("a/../b", False), ("a//b", False), ("./a", False),
    ("C:/x", False), ("a\\b", False), (".fb_ready", False), ("", False),
    ("x/.fb_ready", True)])
def test_only_plain_relative_paths_are_carried(path, ok):
    assert (fau.safe_rel(path) is not None) is ok


# --- building ------------------------------------------------------------------------------

def test_the_delta_carries_changed_and_new_files_only(tmp_path, key, install, monkeypatch):
    base, _vers = install
    server = _Server(monkeypatch)
    _release_101(tmp_path, key, base, server)
    delta = os.path.join(tmp_path, "rel1", "frostbyte-app-1.0.0-to-1.0.1.tar.gz")
    with tarfile.open(delta) as tar:
        names = sorted(tar.getnames())
    assert names == ["VERSION", "added/new_module.py", "product.py"]


def test_packs_are_reproducible(tmp_path, key, install):
    base, _ = install
    a = _build(base, str(tmp_path / "a"), key)
    b = _build(base, str(tmp_path / "b"), key)
    pa = json.load(open(a))["packs"]
    pb = json.load(open(b))["packs"]
    assert [p["sha256"] for p in pa] == [p["sha256"] for p in pb]


def test_build_refuses_a_key_the_app_would_refuse(tmp_path, key, install, monkeypatch):
    base, _ = install
    monkeypatch.setattr(fau, "PUBLIC_KEYS", {"0" * 16: key.b64})
    with pytest.raises(SystemExit):
        mau.main(["build", "--stage", base, "--out", str(tmp_path / "o"),
                  "--key", key.path, "--fetch-previous", "0",
                  "--ignore-fingerprint"])


# --- planning and staging: the happy path --------------------------------------------------

def test_update_through_a_delta_end_to_end(tmp_path, key, install, monkeypatch):
    base, vers = install
    server = _Server(monkeypatch)
    stage1 = _release_101(tmp_path, key, base, server)

    plan = fau.plan(server.release("1.0.1"))
    assert plan["kind"] == "app"
    assert plan["pack"]["from"] == "1.0.0"          # the delta, not the full tree
    assert 0 < plan["size"] < os.path.getsize(server.files["frostbyte-app-1.0.1.tar.gz"])

    seen = []
    tree = fau.stage(plan, progress=lambda *a: seen.append(a))
    assert tree == os.path.join(vers, "1.0.1")
    _same_tree(stage1, tree)
    assert not os.path.exists(os.path.join(tree, "gone.py"))
    assert os.stat(os.path.join(tree, "tool.sh")).st_mode & stat.S_IXUSR
    assert "frostbyte-app-1.0.1.tar.gz" not in server.asked   # never needed the full pack
    assert {p for p, *_ in seen} >= {"download", "unpack", "copy"}

    ptr = json.load(open(os.path.join(vers, fau.POINTER)))
    assert ptr["version"] == "1.0.1" and ptr["base_version"] == "1.0.0"
    assert fau.staged_version() == "1.0.1"
    assert fb_launchpick.pick(vers, base) == "1.0.1"
    # the installed tree was never touched
    assert open(os.path.join(base, "product.py")).read() == "print('old')\n"
    assert not [n for n in os.listdir(vers) if n.startswith(".")]


def test_a_changed_file_on_disk_falls_back_to_the_full_pack(tmp_path, key, install, monkeypatch):
    base, vers = install
    server = _Server(monkeypatch)
    stage1 = _release_101(tmp_path, key, base, server)
    with open(os.path.join(base, "unchanged.py"), "a") as fh:
        fh.write("# edited locally\n")
    tree = fau.stage(fau.plan(server.release("1.0.1")))
    _same_tree(stage1, tree)
    assert "frostbyte-app-1.0.1.tar.gz" in server.asked


def test_the_next_update_starts_from_the_staged_tree(tmp_path, key, install, monkeypatch):
    """Running 1.0.1 (an update), 1.0.2 arrives with a delta from 1.0.1: the
    delta is applied to the staged tree, hard-linked where it can be."""
    base, vers = install
    server = _Server(monkeypatch)
    _release_101(tmp_path, key, base, server)
    t1 = fau.stage(fau.plan(server.release("1.0.1")))
    monkeypatch.setenv("FROSTBYTE_HOME", t1)          # now running the update
    stage2 = str(tmp_path / "stage2")
    shutil.copytree(t1, stage2, ignore=shutil.ignore_patterns(".fb_*", "__pycache__"))
    _tree(stage2, "1.0.2", {"product.py": "print('newer')\n"})
    out2 = str(tmp_path / "rel2")
    _build(stage2, out2, key,
           previous=[os.path.join(tmp_path, "rel1", "frostbyte-app-1.0.1.json")])
    server.files = {}
    server.add_dir(out2)
    plan = fau.plan(server.release("1.0.2"))
    assert plan["pack"]["from"] == "1.0.1"
    t2 = fau.stage(plan)
    _same_tree(stage2, t2)
    a, b = os.path.join(t1, "unchanged.py"), os.path.join(t2, "unchanged.py")
    if os.stat(a).st_dev == os.stat(b).st_dev:
        assert os.path.samefile(a, b)                  # linked, not copied
    assert os.path.isdir(t1)                           # the running tree is kept


def test_a_manifest_for_another_runtime_means_the_installer(tmp_path, key, install, monkeypatch):
    base, _ = install
    server = _Server(monkeypatch)
    stage1 = str(tmp_path / "s")
    _tree(stage1, "1.0.1", {}, epoch=2)
    server.add_dir(os.path.dirname(_build(stage1, str(tmp_path / "o"), key)))
    plan = fau.plan(server.release("1.0.1"))
    assert plan["kind"] == "installer" and "runtime" in plan["reason"]


def test_a_release_without_an_app_update_means_the_installer(install, monkeypatch):
    plan = fau.plan({"version": "1.0.1", "url": "u", "assets": {}})
    assert plan["kind"] == "installer"


def test_a_copy_not_started_by_a_new_launcher_cannot_update(monkeypatch):
    for k in ("FROSTBYTE_BASE_HOME", "FROSTBYTE_APP_VERSIONS"):
        monkeypatch.delenv(k, raising=False)
    ok, why = fau.availability()
    assert not ok and "launcher" in why
    assert fau.plan({"version": "9.9.9", "assets": {}})["kind"] == "installer"


def test_the_kill_switch_turns_updates_off(install, monkeypatch):
    monkeypatch.setenv("FROSTBYTE_NO_APP_UPDATES", "1")
    assert not fau.availability()[0]


# --- planning and staging: the refusals ------------------------------------------------------

def _signed_release(tmp_path, key, server, version, files, pack_members):
    """A hand-made release whose full pack holds `pack_members`:
    [(name, bytes, kind)], kind in {"file", "symlink"}."""
    manifest_files = {}
    for rel, body in files.items():
        manifest_files[rel] = [hashlib.sha256(body).hexdigest(), len(body), 0]
    pack = tmp_path / fau.FULL_PACK_NAME.format(version=version)
    with tarfile.open(pack, "w:gz") as tar:
        for name, body, kind in pack_members:
            info = tarfile.TarInfo(name)
            if kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                tar.addfile(info)
            else:
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
    m = {"format": fau.FORMAT, "version": version, "runtime_epoch": 1,
         "files": manifest_files,
         "packs": [{"name": pack.name, "from": None,
                    "sha256": fau._hash_file(str(pack)),
                    "size": os.path.getsize(pack)}]}
    data = json.dumps(m).encode()
    mpath = tmp_path / fau.MANIFEST_NAME.format(version=version)
    mpath.write_bytes(data)
    (tmp_path / (mpath.name + fau.SIG_SUFFIX)).write_text(key.sign(data))
    for p in (pack, mpath, tmp_path / (mpath.name + fau.SIG_SUFFIX)):
        server.files[p.name] = str(p)
    return server.release(version)


def _must(tmp_path):
    return {"VERSION": b"1.0.1\n", "frostbyte_gui.py": b"x=1\n",
            "core/fb_launchpick.py": b"y=1\n",
            "packaging/runtime_epoch.txt": b"1  0000000000000000\n"}


@pytest.mark.parametrize("bad", ["climb", "absolute", "symlink", "unlisted",
                                 "wrong bytes", "wrong size"])
def test_a_hostile_pack_installs_nothing(tmp_path, key, install, monkeypatch, bad):
    base, vers = install
    server = _Server(monkeypatch)
    files = _must(tmp_path)
    members = [(rel, body, "file") for rel, body in files.items()]
    if bad == "climb":
        members.append(("../../escaped.py", b"evil", "file"))
    elif bad == "absolute":
        members.append(("/tmp/fb_appupdate_escaped.py", b"evil", "file"))
    elif bad == "symlink":
        members[0] = ("VERSION", b"", "symlink")
    elif bad == "unlisted":
        members.append(("extra.py", b"evil", "file"))
    elif bad == "wrong bytes":
        members[1] = ("frostbyte_gui.py", b"x=2\n", "file")
    elif bad == "wrong size":
        members[1] = ("frostbyte_gui.py", b"x=10\n", "file")
    plan = fau.plan(_signed_release(tmp_path, key, server, "1.0.1", files, members))
    with pytest.raises(fau.UpdateError):
        fau.stage(plan)
    assert not os.path.exists(os.path.join(vers, fau.POINTER))
    assert not os.path.exists(os.path.join(vers, "1.0.1"))
    assert [n for n in os.listdir(vers) if n != fau.LOCK] == []
    assert not os.path.exists(os.path.join(os.path.dirname(os.path.dirname(vers)), "escaped.py"))
    assert not os.path.exists("/tmp/fb_appupdate_escaped.py")


def test_a_bad_signature_is_refused_not_shrugged_off(tmp_path, key, install, monkeypatch):
    server = _Server(monkeypatch)
    release = _signed_release(tmp_path, key, server, "1.0.1", _must(tmp_path),
                              [(r, b, "file") for r, b in _must(tmp_path).items()])
    mname = fau.MANIFEST_NAME.format(version="1.0.1")
    with open(server.files[mname], "ab") as fh:
        fh.write(b" ")                                  # one byte after signing
    with pytest.raises(fau.UpdateError, match="not signed"):
        fau.plan(release)


def test_a_cancelled_download_leaves_nothing(tmp_path, key, install, monkeypatch):
    base, vers = install
    server = _Server(monkeypatch)
    _release_101(tmp_path, key, base, server)
    plan = fau.plan(server.release("1.0.1"))

    class _Now:
        def is_set(self):
            return True
    with pytest.raises(fau.Canceled):
        fau.stage(plan, cancel=_Now())
    assert [n for n in os.listdir(vers)] == []


def test_undo_forgets_the_pointer_and_keeps_the_installed_tree(tmp_path, key, install, monkeypatch):
    base, vers = install
    server = _Server(monkeypatch)
    _release_101(tmp_path, key, base, server)
    fau.stage(fau.plan(server.release("1.0.1")))
    assert fau.undo() == "1.0.1"
    assert fau.staged_version() is None
    assert fb_launchpick.pick(vers, base) is None
    # offered again, it is re-pointed without a download
    server.asked.clear()
    plan = fau.plan(server.release("1.0.1"))
    assert plan["kind"] == "app" and plan["size"] == 0
    fau.stage(plan)
    assert fau.staged_version() == "1.0.1"
    assert not [a for a in server.asked if a.endswith(".tar.gz")]


# --- the picker ----------------------------------------------------------------------------

@pytest.fixture
def picked(tmp_path):
    """A versions folder holding a verified 1.0.1 over an installed 1.0.0."""
    base = _tree(str(tmp_path / "app"), "1.0.0", {})
    vers = str(tmp_path / "vers")
    tree = _tree(os.path.join(vers, "1.0.1"), "1.0.1", {})
    open(os.path.join(tree, fb_launchpick.READY), "w").write("{}")
    with open(os.path.join(vers, fb_launchpick.POINTER), "w") as fh:
        json.dump({"version": "1.0.1", "base_version": "1.0.0"}, fh)
    return base, vers, tree


def test_pick_starts_a_verified_update(picked):
    base, vers, tree = picked
    assert fb_launchpick.pick(vers, base, now=1000.0) == "1.0.1"
    trying = json.load(open(os.path.join(tree, fb_launchpick.TRYING)))
    assert trying == {"first": 1000.0, "attempts": 1}


def test_pick_ignores_a_pointer_written_for_another_installed_version(picked):
    base, vers, _ = picked
    with open(os.path.join(base, "VERSION"), "w") as fh:
        fh.write("1.0.2\n")                            # an installer ran since
    assert fb_launchpick.pick(vers, base) is None


@pytest.mark.parametrize("damage", ["no ready", "failed", "wrong VERSION",
                                    "no gui", "climbing pointer", "garbage pointer"])
def test_pick_falls_back_on_any_doubt(picked, damage):
    base, vers, tree = picked
    if damage == "no ready":
        os.remove(os.path.join(tree, fb_launchpick.READY))
    elif damage == "failed":
        open(os.path.join(tree, fb_launchpick.FAILED), "w").write("{}")
    elif damage == "wrong VERSION":
        open(os.path.join(tree, "VERSION"), "w").write("1.0.9\n")
    elif damage == "no gui":
        os.remove(os.path.join(tree, "frostbyte_gui.py"))
    elif damage == "climbing pointer":
        json.dump({"version": "../1.0.1", "base_version": "1.0.0"},
                  open(os.path.join(vers, fb_launchpick.POINTER), "w"))
    elif damage == "garbage pointer":
        open(os.path.join(vers, fb_launchpick.POINTER), "w").write("{not json")
    assert fb_launchpick.pick(vers, base) is None


def test_a_proven_tree_is_always_started(picked):
    base, vers, tree = picked
    open(os.path.join(tree, fb_launchpick.BOOTED), "w").write("{}")
    json.dump({"first": 0, "attempts": 99},
              open(os.path.join(tree, fb_launchpick.TRYING), "w"))
    assert fb_launchpick.pick(vers, base, now=10 ** 9) == "1.0.1"


def test_the_picker_script_answers_one_line_and_never_fails(picked):
    base, vers, _ = picked
    script = os.path.join(REPO, "core", "fb_launchpick.py")
    r = subprocess.run([sys.executable, "-I", "-S", script, vers, base],
                       capture_output=True, text=True, timeout=60)
    assert (r.returncode, r.stdout, r.stderr) == (0, "1.0.1\n", "")
    for argv in ([], [vers], ["/nonexistent", "/nonexistent"]):
        r = subprocess.run([sys.executable, "-I", "-S", script, *argv],
                           capture_output=True, text=True, timeout=60)
        assert (r.returncode, r.stdout) == (0, "")


# --- the boot rule (fb_launchpick.boot_failed) ------------------------------------------------
# These pin what any sane rule must do, not the exact thresholds.
#
# boot_failed() is Evan's TODO(human) in fb_launchpick.py, not yet filled in
# (it raises NotImplementedError on purpose). The four tests below are
# marked xfail(strict=True) for exactly that reason: expected to fail with
# THAT error until he writes it, and `strict` turns an unexpected PASS into
# a failure too, so nobody can forget to pull the marker once it's real.
# Meanwhile fb_launchpick.main() already catches this and falls back to the
# installed copy (test_the_picker_script_answers_one_line_and_never_fails
# above pins that), so an app update stuck behind the TODO is safe, just
# overcautious: it will not survive a second unproven launch until this
# rule exists.
_BOOT_RULE_TODO = pytest.mark.xfail(
    raises=NotImplementedError, strict=True,
    reason="fb_launchpick.boot_failed is Evan's TODO(human); not written yet")


@_BOOT_RULE_TODO
def test_boot_rule_a_double_click_is_not_a_failure():
    assert fb_launchpick.boot_failed(3.0, 1) is False


@_BOOT_RULE_TODO
def test_boot_rule_a_tree_that_never_comes_up_is_given_up_on():
    assert fb_launchpick.boot_failed(24 * 3600.0, 5) is True


@_BOOT_RULE_TODO
def test_boot_rule_never_relents():
    """Once it gives up, more time or more failed launches never change its mind."""
    for age in (1.0, 10.0, 60.0, 300.0, 3600.0):
        for n in range(1, 7):
            if fb_launchpick.boot_failed(age, n):
                assert fb_launchpick.boot_failed(age * 2, n)
                assert fb_launchpick.boot_failed(age, n + 1)


@_BOOT_RULE_TODO
def test_pick_gives_up_on_a_tree_that_never_came_up(picked):
    base, vers, tree = picked
    json.dump({"first": 1000.0, "attempts": 5},
              open(os.path.join(tree, fb_launchpick.TRYING), "w"))
    assert fb_launchpick.pick(vers, base, now=1000.0 + 24 * 3600) is None
    assert os.path.exists(os.path.join(tree, fb_launchpick.FAILED))


# --- the real Linux launcher -------------------------------------------------------------------

_STUB_GUI = ("import json, os, sys\n"
             "print(json.dumps({'home': os.environ.get('FROSTBYTE_HOME'),\n"
             "  'base': os.environ.get('FROSTBYTE_BASE_HOME'),\n"
             "  'vers': os.environ.get('FROSTBYTE_APP_VERSIONS'),\n"
             "  'cwd': os.getcwd(), 'argv': sys.argv[1:]}))\n")


@pytest.fixture
def fake_opt(tmp_path):
    if os.name == "nt" or not shutil.which("bash"):
        pytest.skip("the .deb launcher is a bash script")
    root = tmp_path / "opt"
    (root / "env" / "bin").mkdir(parents=True)
    os.symlink(os.path.realpath(sys.executable), root / "env" / "bin" / "python")
    base = _tree(str(root / "app"), "1.0.0", {"frostbyte_gui.py": _STUB_GUI})
    shutil.copy(os.path.join(REPO, "packaging", "linux", "frostbyte"), root / "frostbyte")
    os.chmod(root / "frostbyte", 0o755)
    data = tmp_path / "data"
    vers = data / "app-versions"
    tree = _tree(str(vers / "1.0.1"), "1.0.1", {"frostbyte_gui.py": _STUB_GUI})
    open(os.path.join(tree, fb_launchpick.READY), "w").write("{}")
    open(os.path.join(tree, fb_launchpick.BOOTED), "w").write("{}")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "HOME": str(tmp_path / "home"), "FROSTBYTE_DATA": str(data)}
    return root, base, str(vers), tree, env


def _launch(root, env, *args):
    r = subprocess.run(["bash", str(root / "frostbyte"), *args], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def _point(vers, version, base_version):
    with open(os.path.join(vers, fb_launchpick.POINTER), "w") as fh:
        json.dump({"version": version, "base_version": base_version}, fh)


def test_launcher_starts_the_installed_tree_with_no_update(fake_opt):
    root, base, vers, _tree_, env = fake_opt
    got = _launch(root, env, "--flag")
    assert got["home"] == base and got["cwd"] == base and got["base"] == base
    assert got["vers"] == vers and got["argv"] == ["--flag"]


def test_launcher_starts_a_picked_update(fake_opt):
    root, base, vers, tree, env = fake_opt
    _point(vers, "1.0.1", "1.0.0")
    got = _launch(root, env)
    assert got["home"] == tree and got["cwd"] == tree and got["base"] == base


def test_launcher_kill_switch_and_stale_pointer(fake_opt):
    root, base, vers, _t, env = fake_opt
    _point(vers, "1.0.1", "1.0.0")
    assert _launch(root, dict(env, FROSTBYTE_NO_APP_UPDATES="1"))["home"] == base
    _point(vers, "1.0.1", "0.9.9")
    assert _launch(root, env)["home"] == base


def test_launcher_uses_the_xdg_data_dir_without_frostbyte_data(fake_opt, tmp_path):
    root, base, _v, _t, env = fake_opt
    env = {k: v for k, v in env.items() if k != "FROSTBYTE_DATA"}
    env["XDG_DATA_HOME"] = str(tmp_path / "xdg")
    got = _launch(root, env)
    assert got["vers"] == str(tmp_path / "xdg" / "FrostByte" / "app-versions")


def test_windows_launcher_asks_the_picker_from_the_installed_tree():
    """No Windows here to run it; pin the shape instead."""
    bat = open(os.path.join(REPO, "packaging", "windows", "launch.bat")).read()
    assert '"%BASE_APP%\\core\\fb_launchpick.py"' in bat
    assert '-I -S' in bat
    assert 'set "FROSTBYTE_BASE_HOME=%BASE_APP%"' in bat
    assert 'FROSTBYTE_APP_VERSIONS=%ROOT%app-versions' in bat
    assert 'set "FROSTBYTE_HOME=%APP%"' in bat
    # no ( ... ) blocks after the pick starts: a ")" in a path would end one
    pick = bat[bat.index('set "APP=%BASE_APP%"'):bat.index(":start")]
    assert "(" not in pick.replace("in (`", "").replace("`)", "")
    iss = open(os.path.join(REPO, "packaging", "windows", "frostbyte.iss")).read()
    assert '{app}\\app-versions' in iss


# --- fb_paths: an update tree must not become the data root ---------------------------------------

def _data_root(tmp_path, staged, extra):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path / "home"),
           "XDG_DATA_HOME": str(tmp_path / "xdg"),
           "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "FROSTBYTE_OUTPUT": str(tmp_path / "out"),
           "FROSTBYTE_HOME": str(staged)}
    env.update(extra)
    # The env is built from scratch on purpose -- this is about what fb_paths
    # resolves with nothing helping it -- so it has no PYTHONPATH from
    # conftest. cwd is the repo, which is where fb_sources.py is; it puts the
    # source folders on from there. FROSTBYTE_HOME still names the staged
    # tree, which is the thing under test.
    r = subprocess.run([sys.executable, "-c",
                        "import fb_sources; fb_sources.install(); "
                        "import fb_paths; print(fb_paths.DATA_ROOT)"],
                       cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip().splitlines()[-1]


def test_an_update_tree_does_not_become_the_data_root(tmp_path):
    staged = tmp_path / "vers" / "1.0.1"
    staged.mkdir(parents=True)
    base = tmp_path / "opt-app"
    base.mkdir()
    os.chmod(base, 0o555)
    try:
        with_base = _data_root(tmp_path, staged, {"FROSTBYTE_BASE_HOME": str(base)})
        without = _data_root(tmp_path, staged, {})
    finally:
        os.chmod(base, 0o755)
    assert not with_base.startswith(str(staged))
    assert without == str(staged)          # the old rule, which the fix exists for


# --- fb_updates hands over what plan() needs -----------------------------------------------------

def test_check_detail_carries_assets_and_notes(monkeypatch):
    latest = {"tag": "v9.9.9", "url": "https://r", "notes": "n",
              "assets": {"a.json": {"url": "https://d/a.json", "size": 3}}}
    monkeypatch.setattr(fb_updates, "_fetch_latest", lambda *a, **k: dict(latest))
    monkeypatch.delenv("FROSTBYTE_NO_UPDATE_CHECK", raising=False)
    assert fb_updates.check(current="1.0.0") == {"version": "9.9.9", "url": "https://r"}
    got = fb_updates.check(current="1.0.0", detail=True)
    assert got["assets"] == latest["assets"] and got["notes"] == "n"


def test_only_uploaded_assets_are_handed_over():
    rel = {"assets": [
        {"name": "a", "browser_download_url": "https://d/a", "size": 5, "state": "uploaded"},
        {"name": "b", "browser_download_url": "https://d/b", "size": 5, "state": "new"},
        {"name": "c", "size": 5},
        "junk"]}
    assert fb_updates._uploaded_assets(rel) == {"a": {"url": "https://d/a", "size": 5}}


def test_the_manifest_rejects_what_it_should(key):
    good = {"format": 1, "version": "1.0.1", "runtime_epoch": 1,
            "files": {r: ["0" * 64, 1, 0] for r in
                      ("VERSION", "frostbyte_gui.py", "core/fb_launchpick.py",
                       "packaging/runtime_epoch.txt")},
            "packs": [{"name": "p.tar.gz", "from": None, "sha256": "0" * 64, "size": 9}]}
    fau.parse_manifest(json.dumps(good).encode())
    for breakage in (
            lambda m: m.update(format=2),
            lambda m: m.update(version="../1"),
            lambda m: m["files"].update({"../x": ["0" * 64, 1, 0]}),
            lambda m: m["files"].pop("VERSION"),
            lambda m: m.update(packs=[dict(m["packs"][0], name="a/b")]),
            lambda m: m.update(packs=[dict(m["packs"][0], **{"from": "1.0.0"})]),
            lambda m: m["files"].update({"VERSION": ["xyz", 1, 0]})):
        bad = json.loads(json.dumps(good))
        breakage(bad)
        with pytest.raises(fau.UpdateError):
            fau.parse_manifest(json.dumps(bad).encode())


def test_mark_booted_writes_only_for_an_update_tree(tmp_path, monkeypatch):
    vers = tmp_path / "vers"
    tree = vers / "1.0.1"
    tree.mkdir(parents=True)
    (tree / "VERSION").write_text("1.0.1\n")
    (tree / fau.READY).write_text("{}")
    (tree / fau.TRYING).write_text('{"first": 1, "attempts": 1}')
    monkeypatch.setenv("FROSTBYTE_APP_VERSIONS", str(vers))
    monkeypatch.setenv("FROSTBYTE_HOME", str(tmp_path / "installed"))
    assert fau.mark_booted() is False
    monkeypatch.setenv("FROSTBYTE_HOME", str(tree))
    assert fau.mark_booted() is True
    assert (tree / fau.BOOTED).exists() and not (tree / fau.TRYING).exists()


def test_a_crashed_run_is_swept_and_a_live_lock_is_respected(tmp_path, install):
    _base, vers = install
    os.makedirs(os.path.join(vers, ".staging-1.0.1-abc"))
    open(os.path.join(vers, ".download-x.tar.gz"), "w").write("partial")
    with fau._lock(vers):
        fau._sweep(vers)
        with pytest.raises(fau.UpdateError, match="already installing"):
            with fau._lock(vers):
                pass
    assert os.listdir(vers) == []
    # a lock left by a FrostByte that died long ago does not block forever
    open(os.path.join(vers, fau.LOCK), "w").write("1")
    old = time.time() - 3 * 3600
    os.utime(os.path.join(vers, fau.LOCK), (old, old))
    with fau._lock(vers):
        pass

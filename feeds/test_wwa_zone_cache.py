"""The NWS zone-geometry cache has to be writable where the app is installed.

WHAT THIS PINS. wwa_overlay resolves every zone-based alert (the winter suite,
flood/heat/wind/marine, the coastal tropical products) to geometry through one
GET per zone, and keeps what it learns on disk, because zone shapes change a
few times a year. That file used to sit next to the code. In the .deb the code
is /opt/frostbyte/app, root-owned and read-only, so the save failed at DEBUG
and every process -- every NEXRAD panel lane on every site or product switch
-- crawled some 260 zones from api.weather.gov again before it drew a frame.
The cache belongs under fb_paths.CACHE_DIR like every other cache, and a save
that fails has to say so where someone will see it.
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
import shutil
import subprocess
import sys

import pytest

import wwa_overlay as W

HERE = _fb_sources.ROOT

_RING = [[-84.5, 33.5], [-84.0, 33.5], [-84.0, 34.0], [-84.5, 34.0],
         [-84.5, 33.5]]

# Run in a fresh interpreter from the copied app dir, so fb_paths resolves the
# installed layout from scratch: FROSTBYTE_HOME names a code dir it cannot
# write, and the writable root falls back to the per-user data dir.
_INSTALLED_PROBE = """
import json
from unittest import mock
import fb_sources                      # the app root, where the launcher cd'd
fb_sources.install()                   # ...and its source folders, as a boot does
import fb_paths
import wwa_overlay as W
ok = mock.Mock(status_code=200)
ok.json.return_value = {"geometry": {"type": "Polygon", "coordinates": [%s]}}
with mock.patch.object(W.requests, "get", return_value=ok):
    W._resolve_zone_geoms(["GAZ033"])
print(json.dumps({"here": W.HERE, "cache_dir": fb_paths.CACHE_DIR,
                  "zone_file": W._ZONE_CACHE_FILE}))
""" % json.dumps(_RING)


def _mpl_cache_dir(tmp_path):
    try:
        import matplotlib
        return matplotlib.get_cachedir()
    except Exception:                                    # noqa: BLE001
        return str(tmp_path / "mpl")


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions make the "
                    "read-only app dir; Windows installs are user-writable")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="root writes through a read-only directory")
def test_a_read_only_app_dir_still_keeps_the_zone_cache(tmp_path):
    """The .deb layout, reproduced: the two modules in a directory nobody can
    write, FROSTBYTE_HOME pointing at it, and a home of our own. The zone the
    probe resolves must land in fb_paths.CACHE_DIR, outside the app dir, and
    be there for the next run to read."""
    app = tmp_path / "app"
    app.mkdir()
    # The installed layout, not a flat pile: fb_sources.py in the app root and
    # each module under the folder it ships in. The probe runs with cwd here,
    # so these copies are what it imports, not the checkout's.
    shutil.copy2(os.path.join(_fb_sources.ROOT, "fb_sources.py"),
                 app / "fb_sources.py")
    for name in ("wwa_overlay", "fb_paths"):
        src = _fb_sources.source(name)
        folder = os.path.basename(os.path.dirname(src))
        (app / folder).mkdir(exist_ok=True)
        shutil.copy2(src, app / folder / (name + ".py"))
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("FROSTBYTE_", "XDG_"))
           and k not in ("PYTHONPATH", "PYTHONHOME")}
    env.update({
        "FROSTBYTE_HOME": str(app),
        "HOME": str(home),
        # Not a cache location: fb_paths makes the output folder at import,
        # and an installed app's default for it is the real ~/Documents.
        "FROSTBYTE_OUTPUT": str(tmp_path / "output"),
        # The fresh HOME would otherwise send matplotlib off to rebuild its
        # font cache, which is startup cost and nothing under test.
        "MPLCONFIGDIR": _mpl_cache_dir(tmp_path),
    })
    app.chmod(0o555)
    try:
        run = subprocess.run([sys.executable, "-c", _INSTALLED_PROBE],
                             cwd=app, env=env, capture_output=True,
                             text=True, timeout=240)
    finally:
        app.chmod(0o755)
    assert run.returncode == 0, run.stderr[-2000:]
    got = json.loads(run.stdout.strip().splitlines()[-1])
    assert os.path.realpath(got["here"]) == os.path.realpath(app), \
        "the probe imported the checkout's copy, not the installed one"
    cache_dir = os.path.realpath(got["cache_dir"])
    assert not cache_dir.startswith(os.path.realpath(app) + os.sep)
    assert cache_dir.startswith(os.path.realpath(home) + os.sep)
    assert os.path.dirname(os.path.realpath(got["zone_file"])) == cache_dir, \
        "the zone cache is not rooted at fb_paths.CACHE_DIR"
    assert os.path.isfile(got["zone_file"]), \
        "a read-only app dir stopped the zone cache from saving:\n" \
        + run.stderr[-2000:]
    with open(got["zone_file"]) as f:
        assert "GAZ033" in json.load(f)


def test_a_cache_that_cannot_be_saved_says_so_once(monkeypatch, tmp_path,
                                                   caplog):
    """A failed save is a WARNING, not DEBUG -- it means every later run
    fetches the same zones again -- and it is said once per process, not
    after every resolve a long-lived process makes."""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setattr(W, "_ZONE_CACHE_FILE",
                        str(blocker / "cache" / "nws_zone_geom.json"))
    monkeypatch.setattr(W, "_zone_cache", {"GAZ033": [[_RING]]})
    monkeypatch.setattr(W, "_zone_cache_save_warned", False, raising=False)
    with caplog.at_level(logging.DEBUG, logger="wwa_overlay"):
        W._save_zone_cache()
        W._save_zone_cache()
    loud = [r for r in caplog.records
            if r.name == "wwa_overlay" and r.levelno >= logging.WARNING]
    assert len(loud) == 1, [r.getMessage() for r in caplog.records]
    assert "nws_zone_geom.json" in loud[0].getMessage()

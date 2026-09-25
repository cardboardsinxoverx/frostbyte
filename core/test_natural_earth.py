"""Natural Earth downloads land whole, whichever process gets there first.

THE BUG THIS PINS. A first launch fetches ~220 MB of Natural Earth while four
or five lanes start at once. cartopy wrote the .shp and then its .dbf/.shx in
place, and decides a set is present by the .shp alone, so a lane arriving
mid-write read a half-written set and lost that basemap layer -- and a lane
killed mid-write left the broken set behind for every later process. The
only hook that pointed cartopy at bundled data ran in a frozen build, which
the installers are not.

cartopy_userconfig.py (picked up by cartopy itself, or late by fb_paths)
swaps in a downloader that stages every member and moves the .shp in last.
Each check runs in a child interpreter, because what cartopy does at import
is the thing under test; nothing touches the network.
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
import io
import os
import subprocess
import sys
import textwrap
import zipfile

import pytest

pytest.importorskip("cartopy")

HERE = _fb_sources.ROOT


def _zip(tmp_path, members=(".shp", ".shx", ".dbf", ".prj", ".cpg")):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for ext in members:
            zf.writestr(f"ne_10m_land{ext}", os.urandom(200_000))
    p = tmp_path / "ne_10m_land.zip"
    p.write_bytes(buf.getvalue())
    return str(p)


PROBE = textwrap.dedent("""
    import io, json, os, pathlib, sys
    {path_setup}
    import cartopy
    import cartopy.io
    from cartopy.io import shapereader
    {late_setup}
    cartopy.config["data_dir"] = pathlib.Path({data!r})
    cartopy.config["pre_existing_data_dir"] = pathlib.Path("")
    blob = open({zip!r}, "rb").read()
    cartopy.io.Downloader._urlopen = lambda self, url: io.BytesIO(blob)

    folder = pathlib.Path({data!r}) / "shapefiles" / "natural_earth" / "physical"
    seen = []                     # every moment a .shp stood beside a gap

    def check(what):
        shp = folder / "ne_10m_land.shp"
        if shp.exists():
            for ext in (".shx", ".dbf"):
                f = shp.with_suffix(ext)
                if not f.exists() or f.stat().st_size != 200_000:
                    seen.append(what + " left " + ext + " incomplete")

    real_write, real_replace = pathlib.Path.write_bytes, os.replace

    def write_bytes(self, data):
        n = real_write(self, data)
        check("write " + self.name)
        return n

    def replace(a, b):
        real_replace(a, b)
        check("replace " + os.path.basename(b))

    pathlib.Path.write_bytes = write_bytes
    os.replace = replace
    kind = type(cartopy.config["downloaders"][("shapefiles", "natural_earth")]).__name__
    error = ""
    try:
        got = shapereader.natural_earth("10m", "physical", "land")
    except Exception as e:
        got, error = None, type(e).__name__
    names = sorted(p.name for p in folder.iterdir()) if folder.exists() else []
    print(json.dumps({{"kind": kind, "gaps": seen, "got": str(got),
                       "error": error, "names": names}}))
""")


def _probe(tmp_path, zip_path, late=False):
    import json
    data = str(tmp_path / "cartopy")
    # The probe runs with PYTHONPATH stripped on purpose -- the whole point is
    # a process cartopy has not been told anything by -- so it cannot lean on
    # conftest's copy. It puts the source folders on by absolute path instead;
    # the root alone stopped being enough when fb_paths moved into core/.
    src_dirs = [HERE] + [os.path.join(HERE, f) for f in _fb_sources.FOLDERS]
    if late:
        # A "state_maps/" script: cartopy first, the app folders and fb_paths after.
        path_setup = ("sys.path = [p for p in sys.path "
                      f"if os.path.abspath(p or '.') not in {set(src_dirs)!r}]")
        late_setup = f"sys.path[:0] = {src_dirs!r}; import fb_paths"
        cwd = str(tmp_path)
    else:
        path_setup = f"sys.path[:0] = {src_dirs!r}"
        late_setup = ""
        cwd = HERE
    src = PROBE.format(path_setup=path_setup, late_setup=late_setup,
                       data=data, zip=zip_path)
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPATH", "CARTOPY_DATA_DIR", "FROSTBYTE_HOME")}
    r = subprocess.run([sys.executable, "-c", src], cwd=cwd, env=env,
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_no_process_ever_sees_a_shp_beside_a_half_written_set(tmp_path):
    got = _probe(tmp_path, _zip(tmp_path))
    assert got["kind"] == "AtomicNaturalEarth", got
    assert got["error"] == "", got
    assert got["gaps"] == [], got["gaps"]
    assert got["got"].endswith("ne_10m_land.shp")
    assert "ne_10m_land.dbf" in got["names"] and "ne_10m_land.shx" in got["names"]
    assert not [n for n in got["names"] if n.endswith(".part")], got["names"]


def test_a_download_that_dies_leaves_no_shp_to_trust(tmp_path):
    """A zip missing its .dbf stands in for a lane killed mid-download: the
    next process has to find NO .shp, so it downloads again."""
    got = _probe(tmp_path, _zip(tmp_path, members=(".shp", ".shx")))
    assert got["error"], got
    assert "ne_10m_land.shp" not in got["names"], got["names"]


def test_a_script_that_imported_cartopy_first_is_covered_by_fb_paths(tmp_path):
    got = _probe(tmp_path, _zip(tmp_path), late=True)
    assert got["kind"] == "AtomicNaturalEarth", got
    assert got["gaps"] == [], got["gaps"]


def test_a_bundled_natural_earth_folder_is_used_frozen_or_not(tmp_path, monkeypatch):
    import cartopy_userconfig as U
    from pathlib import Path
    (tmp_path / "cartopy_data").mkdir()
    monkeypatch.setenv("FROSTBYTE_HOME", str(tmp_path))
    cfg = U.update_config({"pre_existing_data_dir": Path(""), "downloaders": {}})
    assert cfg["pre_existing_data_dir"] == tmp_path / "cartopy_data"
    # An explicit CARTOPY_DATA_DIR (already in the config) wins.
    cfg = U.update_config({"pre_existing_data_dir": Path("/elsewhere"),
                           "downloaders": {}})
    assert cfg["pre_existing_data_dir"] == Path("/elsewhere")
    # No folder shipped: nothing changes.
    monkeypatch.setenv("FROSTBYTE_HOME", str(tmp_path / "nothing"))
    cfg = U.update_config({"pre_existing_data_dir": Path(""), "downloaders": {}})
    assert cfg["pre_existing_data_dir"] == Path("")


def test_a_downloader_someone_chose_is_left_alone():
    import cartopy_userconfig as U
    mine = object()
    cfg = U.update_config({"downloaders": {U.NE_KEY: mine}})
    assert cfg["downloaders"][U.NE_KEY] is mine

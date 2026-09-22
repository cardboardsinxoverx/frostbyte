"""Importing an engine does not make an empty dated folder in the user's output tree.

weather_maps resolved OUTPUT_DIR with fb_paths.output_dir() at import, and
output_dir() creates the folder -- named after __main__. Every raw lane that
imports the engine (fb_meso_global, fb_storm_globe, fb_globe_overlays, the GUI
itself) therefore left <root>/<lane>/<today>/ behind, empty, every day:
Evan's dev tree held 19 of them for fb_meso_global alone. tc_diagnostics,
tc_ace, tc_recon, radio_hf, space_wx and meso_wpac did the same through their
own module constants, and tc_surge and tc_shear_closeup through a default
argument, evaluated at import.

The path is still computed at import; the folder is made by whoever writes.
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
import subprocess
import sys
import textwrap
from datetime import datetime

ROOT = _fb_sources.ROOT


def _run_as(tmp_path, main_name, body):
    script = tmp_path / f"{main_name}.py"
    script.write_text(textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {ROOT!r})
    """) + textwrap.dedent(body))
    out = tmp_path / "output"
    env = dict(os.environ, FROSTBYTE_OUTPUT=str(out), QT_QPA_PLATFORM="offscreen",
               FROSTBYTE_CACHE=str(tmp_path / "cache"))
    proc = subprocess.run([sys.executable, str(script)], env=env, capture_output=True,
                          text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
    return out, proc.stdout


def test_output_dir_can_name_a_folder_without_making_it(tmp_path, monkeypatch):
    import fb_paths
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path))
    d = fb_paths.output_dir("probe", when="20260917", create=False)
    assert d == os.path.join(str(tmp_path), "probe", "20260917")
    assert not os.path.exists(d)
    assert fb_paths.output_dir("probe", when="20260917") == d and os.path.isdir(d)


def test_importing_the_engine_makes_no_folder(tmp_path):
    out, stdout = _run_as(tmp_path, "fb_lane_probe", """
        import weather_maps as wm
        print("OUT", wm.OUTPUT_DIR)
    """)
    today = datetime.now().strftime("%Y%m%d")
    assert f"OUT {os.path.join(str(out), 'fb_lane_probe', today)}" in stdout
    assert not os.path.exists(out / "fb_lane_probe"), \
        "an import left an empty dated folder in the output tree"


def test_the_engine_still_makes_the_folder_when_it_saves(tmp_path):
    out, _ = _run_as(tmp_path, "fb_save_probe", """
        import io, os
        from PIL import Image
        import weather_maps as wm
        buf = io.BytesIO()
        Image.new("RGB", (40, 30)).save(buf, "PNG")
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, "probe.png"))
        assert os.path.isfile(os.path.join(wm.OUTPUT_DIR, "probe.png"))
    """)
    today = datetime.now().strftime("%Y%m%d")
    assert (out / "fb_save_probe" / today / "probe.png").is_file()


def test_the_other_imported_products_make_no_folder_either(tmp_path):
    """Libraries the lanes pull in: tropical_shear_atl imports tc_diagnostics
    for its shear bins, which is how fb_storm_globe got a dated folder too.
    (tropical_atl/epac/wpac still resolve theirs at import.)"""
    out, _ = _run_as(tmp_path, "fb_storm_probe", """
        import inspect
        import tc_diagnostics, tc_ace, tc_recon, radio_hf, space_wx, meso_wpac
        import tc_surge, tc_shear_closeup
        for fn in (tc_surge.render_storm_surge, tc_shear_closeup.render_storm_shear_closeup):
            assert inspect.signature(fn).parameters["output_dir"].default is None
    """)
    assert not os.path.exists(out / "fb_storm_probe")

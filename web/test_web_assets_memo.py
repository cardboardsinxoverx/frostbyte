"""The geometry layers' JS is kept on disk between processes.

Every globe bake re-read and re-simplified the Natural Earth and Census
shapefiles: ~7 s a lane (2026-10-01). The finished strings are kept under
the cache, keyed by the code that made them; an empty build is never kept.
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

import fb_web_assets as A


def test_a_built_layer_is_read_from_disk_the_second_time(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "_memo_dir", lambda: str(tmp_path))
    monkeypatch.delenv("FB_WEB_ASSETS_MEMO", raising=False)
    calls = []

    def build():
        calls.append(1)
        return "var X = " + "[1,2,3]," * 1000 + ";"
    a = A._disk_memo("x", build)
    b = A._disk_memo("x", build)
    assert a == b and calls == [1], "the second ask rebuilt the layer"
    assert any(n.startswith("x-") and n.endswith(".js") for n in os.listdir(tmp_path))


def test_an_empty_build_is_not_kept_and_the_switch_turns_the_disk_off(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "_memo_dir", lambda: str(tmp_path))
    calls = []

    def empty():
        calls.append(1)
        return "var X = [];"
    A._disk_memo("x", empty)
    A._disk_memo("x", empty)
    assert calls == [1, 1] and not os.listdir(tmp_path)
    monkeypatch.setenv("FB_WEB_ASSETS_MEMO", "0")

    def big():
        calls.append(2)
        return "var Y = " + "[1]," * 5000 + ";"
    A._disk_memo("y", big)
    A._disk_memo("y", big)
    assert calls[-2:] == [2, 2] and not os.listdir(tmp_path)


def test_the_key_follows_the_code(monkeypatch):
    def one():
        return "a"

    def two():
        return "b"
    assert A._memo_sig(one) != A._memo_sig(two)

"""fb_web_assets.bake: a page is either the old one or the new one, never half.

Globe pages are ~20 MB, and the GUI opens the newest one by mtime and counts it
fresh for 45 minutes. A bake killed mid-write used to leave a truncated page
with the newest mtime -- broken on screen and too fresh to rebuild.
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
import builtins

import pytest

import fb_web_assets


def _template(tmp_path):
    tpl = tmp_path / "viewer.html"
    tpl.write_text("<html><head><title>FrostByte</title><style>__FB_CORE_CSS__"
                   "</style><script>__FB_CORE_JS__</script></head><body>"
                   "<script>const DATA = __FB_TEST_DATA__;</script></body></html>",
                   encoding="utf-8")
    return tpl


def test_bake_writes_the_page_and_leaves_no_temp_file(tmp_path):
    out = tmp_path / "out" / "meso_v3.html"
    fb_web_assets.bake(str(_template(tmp_path)), str(out), {"a": 1},
                       "__FB_TEST_DATA__")
    assert '{"a":1}' in out.read_text(encoding="utf-8").replace(" ", "")
    assert [p.name for p in out.parent.iterdir()] == ["meso_v3.html"]


def test_a_bake_killed_mid_write_leaves_the_old_page_whole(tmp_path, monkeypatch):
    out = tmp_path / "meso_v3.html"
    out.write_text("OLD PAGE, COMPLETE", encoding="utf-8")
    real_open = builtins.open

    class _DiesHalfway:
        def __init__(self, fh):
            self._fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()
            return False

        def write(self, text):
            self._fh.write(text[: len(text) // 2])
            self._fh.flush()
            raise OSError("killed during the write")

    def fake_open(path, mode="r", *a, **k):
        fh = real_open(path, mode, *a, **k)
        return _DiesHalfway(fh) if "w" in mode else fh

    monkeypatch.setattr(fb_web_assets, "open", fake_open, raising=False)
    with pytest.raises(OSError):
        fb_web_assets.bake(str(_template(tmp_path)), str(out), {"a": 1},
                           "__FB_TEST_DATA__")
    assert out.read_text(encoding="utf-8") == "OLD PAGE, COMPLETE"
    assert not list(tmp_path.glob("*.tmp")), "a half-written temp file was left behind"

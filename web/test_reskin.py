"""An upgrade reaches the pages already in the cache.

A baked globe page is the viewer and the data in one file. 0.5.1 moved the
FrostByte mark out from under the colorbar, and the installed app went on
drawing it under the colorbar: its cache held 89 pages baked by 0.5.0, each
with 0.5.0's viewer frozen inside. The dev tree never showed it, because there
a viewer edit is patched into the cached pages by hand.

fb_web_assets.reskin gives a baked page this build's viewer and keeps its
payload; fb_meso_web.refresh_pages sweeps a cache root once per viewer; the
launcher runs that as a lane after boot and reloads a pane whose page changed
beneath it.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                                  # noqa: E402

import fb_meso_web                                             # noqa: E402
import fb_web_assets as A                                      # noqa: E402

TAG = '<script type="application/json" id="fb-data">'
PAYLOAD = {"meta": {"title": "Global 1000-500 mb Thickness"},
           "tiles": [{"name": "a </script> in a name", "v": [1, 2, 3]}]}


def _template(tmp_path, name, body):
    p = tmp_path / name
    p.write_text("<html><head><title>FrostByte</title><style>%s</style></head>"
                 "<body>%s%s__DATA__</script><script>%s</script>"
                 "<script>%s</script></body></html>"
                 % (A.CORE_CSS_TOKEN, body, TAG, A.CORE_JS_TOKEN, "__EXTRA__"),
                 encoding="utf-8")
    return str(p)


@pytest.fixture
def two_viewers(tmp_path):
    old = _template(tmp_path, "old.html", "<i>mark bottom left</i>")
    new = _template(tmp_path, "new.html", "<i>mark bottom RIGHT</i>")
    return old, new


def _bake(template, out, extra="var X = 1;"):
    return A.bake(template, str(out), PAYLOAD, "__DATA__",
                  assets={"__EXTRA__": extra})


def test_a_reskinned_page_is_the_page_this_build_would_have_baked(
        tmp_path, two_viewers):
    old, new = two_viewers
    page = _bake(old, tmp_path / "page.html")
    want = open(_bake(new, tmp_path / "want.html"), encoding="utf-8").read()
    os.utime(page, (1_000_000_000, 1_000_000_000))

    shell = A._shell(new, "__DATA__", {"__EXTRA__": "var X = 1;"})
    assert A.reskin(page, shell) is True
    got = open(page, encoding="utf-8").read()
    assert got == want                      # byte for byte, title and all
    assert "bottom RIGHT" in got and "bottom left" not in got
    # the freshness brakes read mtime: the data is exactly as old as it was
    assert os.stat(page).st_mtime == 1_000_000_000
    # and a page that is already current is left alone
    assert A.reskin(page, shell) is False
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".tmp")]


def test_a_page_of_another_family_is_passed_over(tmp_path, two_viewers):
    _old, new = two_viewers
    other = tmp_path / "live_sky.html"
    other.write_text('<html><script id="fb-sky" type="application/json">{}'
                     "</script></html>", encoding="utf-8")
    before = other.read_bytes()
    shell = A._shell(new, "__DATA__", {"__EXTRA__": ""})
    assert A.reskin(str(other), shell) is False
    assert other.read_bytes() == before


def test_the_sweep_runs_once_per_viewer(tmp_path, two_viewers, monkeypatch):
    old, new = two_viewers
    monkeypatch.setattr(fb_meso_web, "PLACEHOLDER", "__DATA__")
    monkeypatch.setattr(fb_meso_web, "_assets",
                        lambda: {"__EXTRA__": "var X = 1;"})
    root = tmp_path / "preview"
    (root / "globe" / "20260918").mkdir(parents=True)
    pages = [_bake(old, root / "globe" / "20260918" / ("p%d.html" % i))
             for i in range(3)]
    current = _bake(new, root / "globe" / "now.html")
    (root / "globe" / "broken.html").write_bytes(b"\xff\xfe not a page")

    assert fb_meso_web.refresh_pages(str(root), template=new) == (3, 5)
    for p in pages + [current]:
        assert "bottom RIGHT" in open(p, encoding="utf-8").read()
    # swept: the next launch reads one small file, not the whole cache
    assert os.path.exists(root / fb_meso_web.SWEPT_STAMP)
    assert fb_meso_web.refresh_pages(str(root), template=new) == (0, 0)
    # ...until the viewer changes again
    newer = _template(tmp_path, "newer.html", "<i>mark somewhere else</i>")
    assert fb_meso_web.refresh_pages(str(root), template=newer) == (4, 5)


def test_the_real_template_reskins_to_what_it_bakes(tmp_path):
    """The shipped viewer, end to end: a page carrying some earlier viewer
    comes out identical to a fresh bake of the same payload."""
    fresh = fb_meso_web.write_viewer(PAYLOAD, str(tmp_path / "fresh.html"))
    want = open(fresh, encoding="utf-8").read()
    stale = tmp_path / "stale.html"
    assert want.count("bottom RIGHT, ABOVE") == 1      # the 0.5.1 mark
    stale.write_text(want.replace("bottom RIGHT, ABOVE", "bottom left, ABOVE"),
                     encoding="utf-8")
    assert stale.read_text(encoding="utf-8") != want
    root = tmp_path
    assert fb_meso_web.refresh_pages(str(root))[0] == 1
    assert stale.read_text(encoding="utf-8") == want


# ---------------------------------------------------------------------------
# The pane that was showing a page when it was re-skinned
# ---------------------------------------------------------------------------
def test_only_a_pane_whose_page_changed_beneath_it_is_reloaded(tmp_path):
    import frostbyte_gui as G
    from PyQt6.QtWidgets import QApplication, QWidget
    _app = QApplication.instance() or QApplication(["frostbyte-tests"])

    class Meso(QWidget):
        def __init__(self, parent, path, live):
            super().__init__(parent)
            self._globe_path, self._globe_sig, self.reloads = path, live, 0

        def _viewer_sig(self, path):
            return open(path).read()

        def _globe_reload_after_crash(self):
            self.reloads += 1

    class Storm(QWidget):
        def __init__(self, parent, path, live):
            super().__init__(parent)
            self._path, self._sig, self.reloads = path, live, 0

        def _viewer_sig(self, path):
            return open(path).read()

        def _reload_after_crash(self):
            self.reloads += 1

    a = tmp_path / "a.html"
    a.write_text("new viewer")
    b = tmp_path / "b.html"
    b.write_text("same viewer")
    top = QWidget()
    stale = Meso(top, str(a), "old viewer")
    current = Storm(top, str(b), "same viewer")
    unloaded = Storm(top, str(b), None)           # nothing on screen yet
    gone = Meso(top, str(tmp_path / "missing.html"), "old viewer")

    assert G._reload_reskinned_panes(top) == 1
    assert (stale.reloads, current.reloads, unloaded.reloads, gone.reloads) \
        == (1, 0, 0, 0)

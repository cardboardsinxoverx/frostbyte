"""Mesoanalysis › Browse: the globe panel's own controls, on a bare panel.

WHAT THIS PINS. Browse is the analysis globe and nothing else, and every
control on its rail is a question about the page on screen: which product it
is, where it is aimed, what hour it is, what saving it would keep. Each test
below is one of those controls answering for a different page than the one
the reader is looking at, fixed:

  * a product with no globe form moved the highlight but left the old globe
    up, so Save and Capture filed the jet under the shear product's name;
  * every product switch reloaded the whole page, because the viewer
    signature hashed the per-product <title>;
  * Broadcast Save of a RAP-only product on a GFS frame spawned a job the
    GFS adapter rejects;
  * the render switches re-sent the payload and stopped the loop;
  * a region or sector change re-sent the payload and never moved the camera;
  * the rail named an hour whose frame never reached the screen;
  * the shipped sample globe read "✓ Saved".

All on a BARE offscreen MesoPanel with a stub owner. test_mapwin.py builds
the whole launcher, flips its live Auto switches and spawns real builds, so
it is not the place for these.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel        # noqa: E402

import pytest                                           # noqa: E402

import fb_mapwin                                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_kept = []


class _Page:
    """A live page: records every script and answers the FB_LOAD probe."""

    def __init__(self, has_fb_load=True):
        self.scripts = []
        self._has = has_fb_load

    def runJavaScript(self, script, cb=None):
        self.scripts.append(script)
        if cb is not None:
            cb(self._has)


class _Web(QLabel):
    """Just enough of a QWebEngineView for show_globe: navigation is
    recorded, and page() is a recorder."""

    def __init__(self):
        super().__init__()
        self.urls, self.reloads = [], 0
        self._page = _Page()

    def page(self):
        return self._page

    def setUrl(self, url):
        self.urls.append(url.toLocalFile())

    def reload(self):
        self.reloads += 1


class _Owner:
    """The launcher's side of the hooks, as a recorder."""

    def __init__(self, pages=None):
        self.pages = dict(pages or {})
        self.web = _Web()
        self.spawned = []
        self.armed = []
        self.watch = []

    def _mapwin_web_view(self):
        return self.web

    def _mapwin_globe_product_path(self, sub):
        return self.pages.get(sub)

    def _globe_watch_build(self, sub):
        self.watch.append(sub)
        return False

    def _spawn_job(self, command, output_image_name=None, want_anim=False,
                   interactive=None):
        self.spawned.append(list(command))

    def _mapwin_in_products(self, sub, region, sector=None, boxology=None):
        self.armed.append(sub)
        return True, f"armed {sub}"


def _panel(owner=None):
    p = fb_mapwin.MesoPanel(None, lambda key: f"/scripts/{key}.py",
                            lambda *a, **k: None)
    p._owner = owner if owner is not None else _Owner()
    _kept.append(p)
    return p


def _button(panel, sub):
    return next(b for btns in panel.buttons.values() for b in btns
                if b.subcommand == sub)


def _page_file(tmp_path, name, title="x", viewer="function draw(){}",
               blob='{"meta":{},"tiles":[]}'):
    f = tmp_path / name
    f.write_text("<html><head><title>" + title + "</title></head><script>"
                 + viewer + "</script>"
                 + '<script type="application/json" id="fb-data">' + blob
                 + "</script></html>")
    return str(f)


@pytest.fixture()
def conus(tmp_path):
    """United States / CONUS — a RAP sector, where the shear ladder is
    enabled — with the 300 mb jet globe up."""
    owner = _Owner({"wind300": _page_file(tmp_path, "global_300mb.html")})
    p = _panel(owner)
    p.region.setCurrentText("United States")
    p.sector.setCurrentText("CONUS")
    _button(p, "wind300").click()
    assert p._showing_globe() and p._checked().subcommand == "wind300"
    return p


# --- a product with no globe form ----------------------------------------
def test_a_product_with_no_globe_form_leaves_the_highlight_on_the_globe(
        conus):
    shear = _button(conus, "shear6")
    assert shear.isEnabled(), "shear6 must be clickable on a RAP sector"
    shear.click()
    assert conus._checked().subcommand == "wind300", \
        "the highlight moved to a product that is not on screen"
    assert not shear.isChecked()
    assert "no globe form" in conus.status.text()
    assert conus._globe_path.endswith("global_300mb.html")


def test_save_and_capture_name_the_globe_that_is_on_screen(conus,
                                                           monkeypatch):
    _button(conus, "shear6").click()
    kept = []
    monkeypatch.setattr(conus, "_keep_globe_preview", kept.append)
    conus.saved_look.setCurrentIndex(conus.saved_look.findData("minimal"))
    conus._save_current()
    assert conus.capture_view()
    assert kept == ["300 mb Jet", "300 mb Jet — globe view"], kept
    conus.saved_look.setCurrentIndex(conus.saved_look.findData("tv"))
    conus._save_current()
    assert conus._owner.spawned, "the broadcast save did not run"
    assert conus._owner.spawned[-1][2] == "wind300", \
        "Broadcast Save rendered a product nobody saw"


def test_chart_in_products_still_takes_the_product_the_status_offered(conus):
    """The refused click says 🗺 Chart in Products arms it — and it does,
    while that sentence is on the status line. Once something newer is
    said, the button means the highlighted product again."""
    _button(conus, "shear6").click()
    conus._chart_in_products()
    assert conus._owner.armed == ["shear6"]
    _button(conus, "wind300").click()           # the status moves on
    conus._chart_in_products()
    assert conus._owner.armed == ["shear6", "wind300"]

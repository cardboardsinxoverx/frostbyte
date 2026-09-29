"""fb_tour on a stand-in window: every step walked, every way out taken.

No launcher (five gigabytes, a minute to build). The host here is a bare
QMainWindow carrying just the attributes the tour's steps name, laid out
roughly where the launcher puts them. What it cannot prove, that those
names are still the launcher's, test_launcher_still_names_every_target
reads out of frostbyte_gui.py's text instead of importing it.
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
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QRect, Qt                                 # noqa: E402
from PyQt6.QtGui import QKeySequence, QShortcut                    # noqa: E402
from PyQt6.QtTest import QTest                                     # noqa: E402
from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLabel,    # noqa: E402
                             QMainWindow, QPushButton, QTabWidget,
                             QVBoxLayout, QWidget)

import fb_tour                                                     # noqa: E402

TABS = ("State Maps", "Mesoanalysis", "Satellite & Radar", "Specialty Plots",
        "Preview", "Utilities", "Guides", "Settings")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Host(QMainWindow):
    """The launcher's shape, as far as the tour can see it."""

    def __init__(self, full=True):
        super().__init__()
        self.calls = []
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        header = QHBoxLayout()
        outer.addLayout(header)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        pages = {}
        for name in TABS:
            w = QWidget()
            QVBoxLayout(w).setContentsMargins(0, 0, 0, 0)
            self.tabs.addTab(w, name.replace("&", "&&"))
            pages[name] = w
        self.resize(1400, 900)
        if not full:
            return
        self._search_bar = QPushButton("Search maps…   Ctrl+K")
        header.addWidget(self._search_bar)
        chips = QWidget()
        self._chip_bar = QHBoxLayout(chips)
        self._chip_bar.addWidget(QPushButton("Surface Analysis (MSLP)"))
        header.addWidget(chips, 1)
        self._jobs_toggle = QPushButton("Jobs")
        header.addWidget(self._jobs_toggle)
        self._shortcuts_btn = QPushButton("?")
        header.addWidget(self._shortcuts_btn)

        self.meso_subtabs = QTabWidget()
        pages["Mesoanalysis"].layout().addWidget(self.meso_subtabs)
        browse = QWidget()
        QVBoxLayout(browse)
        self._meso = QLabel("the globe")
        self._meso.setMinimumSize(600, 500)
        browse.layout().addWidget(self._meso)
        self.meso_subtabs.addTab(browse, "Global Analysis")
        self._meso_products_page = QWidget()
        QVBoxLayout(self._meso_products_page)
        self.model_browser = QLabel("the Charts page")
        self._meso_products_page.layout().addWidget(self.model_browser)
        self.meso_subtabs.addTab(self._meso_products_page, "Products")
        corner = QWidget()
        cl = QHBoxLayout(corner)
        self._mb_mode_row = QWidget()
        ml = QHBoxLayout(self._mb_mode_row)
        ml.addWidget(QPushButton("Analysis"))
        ml.addWidget(QPushButton("Forecast"))
        cl.addWidget(self._mb_mode_row)
        self.locator_btn = QPushButton("Pick a point")
        cl.addWidget(self.locator_btn)
        self.meso_subtabs.setCornerWidget(corner)
        self._preview_view = QLabel("Products will appear here.")
        pages["Preview"].layout().addWidget(self._preview_view)

    def _goto_tab(self, name):
        if name == "Regional Maps":
            name = "Mesoanalysis"
            self.meso_subtabs.setCurrentWidget(self._meso_products_page)
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i).replace("&&", "&") == name:
                self.tabs.setCurrentIndex(i)

    def _goto_meso_browse(self):
        if hasattr(self, "meso_subtabs"):
            self.meso_subtabs.setCurrentIndex(0)
        self._goto_tab("Mesoanalysis")

    def _mapwin_in_products(self, subcommand, region, sector=None,
                            boxology=None):
        self.calls.append(("in_products", subcommand, region))
        return True, "Surface Analysis (MSLP) — CONUS analysis."

    def _flash_status(self, msg, seconds=6):
        self.calls.append(("flash", msg))


@pytest.fixture
def host(app):
    h = Host()
    h.show()
    QTest.qWait(20)
    yield h
    h.close()
    h.deleteLater()


def _settle():
    QTest.qWait(260)          # past the slide and the 150 ms re-place


def _mapped(host, w):
    return QRect(w.mapTo(host, w.rect().topLeft()), w.size())


def test_walks_every_step_and_finishes(host):
    ends = []
    tour = fb_tour.start(host, on_finish=ends.append)
    assert host._tour is tour
    seen = []
    for i, step in enumerate(fb_tour.STEPS):
        _settle()
        assert tour.index == i
        seen.append(step.key)
        card = tour.card_rect()
        assert tour.rect().contains(card), step.key
        hole = tour.target_rect()
        if step.target is None:
            assert hole is None, step.key
        else:
            assert hole is not None, f"{step.key}: nothing spotlit"
            h = hole.toAlignedRect()
            # Beside the spotlight whenever there is room for it; a spotlight
            # the size of a page takes the card inside it.
            if h.width() < tour.width() * 0.6 and h.height() < tour.height() * 0.6:
                assert not card.intersects(h), step.key
        if i < len(fb_tour.STEPS) - 1:
            tour.next()
    assert seen[0] == "welcome" and seen[-1] == "first_map"
    tour.next()                                       # Finish
    QTest.qWait(10)
    assert ends == ["done"]
    assert host._tour is None
    assert host.calls == []                           # Finish is not the action


def test_steps_spotlight_what_they_say(host):
    tour = fb_tour.start(host)
    by_key = {s.key: i for i, s in enumerate(fb_tour.STEPS)}

    def at(key):
        tour.go_to(by_key[key])
        _settle()
        return tour.target_rect().toAlignedRect()

    assert at("globe").contains(_mapped(host, host._meso))
    assert host.tabs.currentIndex() == TABS.index("Mesoanalysis")
    assert at("charts").contains(_mapped(host, host.model_browser))
    assert host.meso_subtabs.currentWidget() is host._meso_products_page
    assert at("preview").contains(_mapped(host, host._preview_view))
    assert host.tabs.tabText(host.tabs.currentIndex()) == "Preview"
    # Back on the globe for Pick a point, which only lives on its strip.
    assert at("point").contains(_mapped(host, host.locator_btn))
    assert host.meso_subtabs.currentIndex() == 0
    bar = host.tabs.tabBar()
    r = bar.tabRect(TABS.index("Settings"))
    settings = QRect(bar.mapTo(host, r.topLeft()), r.size())
    assert at("settings").contains(settings)
    assert at("search").contains(_mapped(host, host._search_bar))
    tour.close_tour()


def test_escape_leaves_and_says_so(host):
    ends = []
    tour = fb_tour.start(host, on_finish=ends.append)
    tour.next()
    _settle()
    QTest.keyClick(tour, Qt.Key.Key_Escape)
    QTest.qWait(10)
    assert ends == ["skipped"]
    assert host._tour is None


def test_arrow_keys_walk(host):
    tour = fb_tour.start(host)
    QTest.keyClick(tour, Qt.Key.Key_Right)
    QTest.keyClick(tour, Qt.Key.Key_Right)
    assert tour.index == 2
    QTest.keyClick(tour, Qt.Key.Key_Left)
    assert tour.index == 1
    tour.close_tour()


def test_window_shortcuts_do_not_fire_under_the_veil(host):
    fired = []
    sc = QShortcut(QKeySequence("Ctrl+K"), host)
    sc.activated.connect(lambda: fired.append(1))
    tour = fb_tour.start(host)
    host.activateWindow()
    QTest.qWait(20)
    tour.setFocus()
    QTest.keyClick(tour, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    assert fired == []
    tour.close_tour()


def test_clicks_do_not_reach_the_window(host):
    pressed = []
    host._jobs_toggle.clicked.connect(lambda: pressed.append(1))
    tour = fb_tour.start(host)
    _settle()
    QTest.mouseClick(tour, Qt.MouseButton.LeftButton,
                     pos=_mapped(host, host._jobs_toggle).center())
    assert pressed == []
    assert tour.index == 0
    tour.close_tour()


def test_second_start_brings_back_the_running_tour(host):
    a = fb_tour.start(host)
    b = fb_tour.start(host)
    assert a is b
    a.close_tour()


def test_last_card_action_closes_then_arms(host):
    ends = []
    tour = fb_tour.start(host, on_finish=ends.append)
    tour.go_to(len(fb_tour.STEPS) - 1)
    _settle()
    assert tour._act_btn.isVisible()
    assert tour._act_btn.text() == "Show me a surface map"
    QTest.mouseClick(tour._act_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(10)
    assert ends == ["done"]
    assert host.calls[0] == ("in_products", "mslp", "United States")
    assert host.calls[1][0] == "flash"


def test_action_hidden_without_a_charts_page(host):
    host.model_browser.setParent(None)
    host.model_browser = None
    tour = fb_tour.start(host)
    tour.go_to(len(fb_tour.STEPS) - 1)
    _settle()
    assert not tour._act_btn.isVisible()
    assert tour._next_btn.text() == "Finish"
    tour.close_tour()


def test_bare_window_still_tours(app):
    """Nothing the steps name exists but the tab strip: every card still
    shows, centered where its target is missing."""
    h = Host(full=False)
    h.show()
    QTest.qWait(20)
    ends = []
    tour = fb_tour.start(h, on_finish=ends.append)
    for step in fb_tour.STEPS:
        _settle()
        card = tour.card_rect()
        assert tour.rect().contains(card)
        if tour.target_rect() is None:
            assert abs(card.center().x() - tour.width() // 2) <= 2, step.key
        tour.next()
    QTest.qWait(10)
    assert ends == ["done"]
    h.close()


def test_popped_out_globe_falls_back_to_the_tab(host):
    host._meso.setParent(None)                 # its own window, as Pop out does
    host._meso.show()
    tour = fb_tour.start(host)
    tour.go_to(1)
    _settle()
    assert tour.step.key == "globe"
    assert tour.target_rect().toAlignedRect().contains(
        _mapped(host, host.meso_subtabs))
    tour.close_tour()
    host._meso.close()


def test_card_follows_a_resize(host):
    tour = fb_tour.start(host)
    tour.go_to(1)
    _settle()
    host.resize(1000, 700)
    _settle()
    assert tour.geometry() == host.rect()
    assert tour.rect().contains(tour.card_rect())
    tour.close_tour()


# ---------------------------------------------------------------------------
# Drift: the launcher still has what the steps name
# ---------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
_GUI = os.path.join(os.path.dirname(_HERE), "frostbyte_gui.py")
_TOUR = os.path.join(_HERE, "fb_tour.py")


def _read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def test_launcher_still_names_every_target():
    gui, tour = _read(_GUI), _read(_TOUR)
    attrs = set()
    for args in re.findall(r"\battr\(([^)]*)\)", tour):
        attrs |= set(re.findall(r'"(\w+)"', args))
    assert {"_meso", "_search_bar", "_jobs_toggle", "locator_btn"} <= attrs
    missing = [a for a in sorted(attrs)
               if not re.search(rf"self\.{a}\s*=", gui)]
    assert not missing, f"the tour points at attributes the launcher lost: {missing}"
    for m in ("_goto_tab", "_goto_meso_browse", "_mapwin_in_products",
              "_flash_status", "_start_tour", "_maybe_offer_tour"):
        assert re.search(rf"def {m}\(", gui), m
    for label in re.findall(r'\btab\("([^"]+)"\)', tour):
        assert f'"{label}"' in gui, label


def test_tour_text_matches_the_launcher():
    """What the cards state as fact, checked against the code that makes
    it so."""
    gui = _read(_GUI)
    body = " ".join(s.body for s in fb_tour.STEPS)
    assert "after three days" in body
    assert re.search(r"^PREVIEW_KEEP_DAYS = 3\b", gui, re.M)
    for page in ("General", "Keys && AI", "System"):
        assert f'_settings_page("{page}")' in gui, page
    # The tabs card names all eight, in the strip's order.
    tabs_card = next(s for s in fb_tour.STEPS if s.key == "tabs").body
    names = [t.replace("&", "&amp;") for t in TABS]
    pos = [tabs_card.index(n) for n in names]
    assert pos == sorted(pos)
    assert re.search(r'for name in \("State Maps", "Mesoanalysis",\s*'
                     r'"Satellite & Radar", "Specialty Plots",\s*'
                     r'"Preview", "Utilities", "Guides", "Settings"\)', gui)
    assert '"Show me a surface map"' in _read(_TOUR)
    assert "_MAPWIN_REGION_ROW = {" in gui
    assert '"United States": ("conus"' in gui

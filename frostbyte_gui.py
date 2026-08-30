#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte GUI — PyQt6 port of frostbyte_gui.py.

A faithful 1:1 migration of the customtkinter/tkinter launcher to PyQt6. Every
worker script is still driven exactly as before (same command lines, same
subprocess streaming + PROGRESS/ANIM_* parsing), so nothing on the meteorology
side changes. The only thing that changed is the toolkit:

    customtkinter widgets  -> Qt widgets styled by a QSS sheet built from the
                              same FrostByte color tokens
    tk .after() UI marshal -> Qt signals/slots (thread-safe queued connections)
    tk.Canvas RangeSlider  -> a QWidget with a custom paintEvent
    FigureCanvasTkAgg      -> FigureCanvasQTAgg (the live-figure viewer)

Run:  python3 frostbyte_gui_qt.py
Deps: pip install PyQt6   (matplotlib/Pillow already required by the project)
"""

import os

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_paths.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_paths

# Data-only NWS CLI site catalog (state -> climate-report stations). Guarded:
# a missing catalog only degrades the climate-report pickers, never the GUI.
try:
    import fb_cli_stations
except Exception:
    fb_cli_stations = None
# The city-poster catalog. Same deal: a missing catalog only empties the
# 7-day city pickers, it never stops the GUI from starting.
try:
    import fb_cities
except Exception:
    fb_cities = None
# --- end FrostByte paths ---
import re
import sys
import json
import time
import shlex
import atexit
import inspect
import logging
import shutil
import filecmp
import pathlib
import webbrowser
import signal
import threading
import subprocess
from tkinter import filedialog
try:
    # Kernel-enforced per-job memory/CPU ceiling (cgroup v2 scope). Degrades to a
    # no-op wrapper when unavailable, so a helper hiccup can never block a render.
    from fb_limits import wrap_command as _wrap_command
except Exception:
    def _wrap_command(cmd, **_kw):
        return list(cmd)
from datetime import datetime, timedelta, timezone

# matplotlib must resolve its Qt binding to PyQt6 for the embedded skew-T canvas.
os.environ.setdefault("QT_API", "pyqt6")

from PyQt6.QtCore import (Qt, QTimer, QObject, QSize, QRectF, QPointF, QEvent,
                          QThread, pyqtSignal, pyqtSlot, QUrl, QDate)
from PyQt6.QtGui import (QPixmap, QImage, QPainter, QColor, QPen, QBrush, QFont,
                         QTextCursor, QIcon, QCursor, QShortcut, QKeySequence)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton, QLineEdit,
    QComboBox, QCheckBox, QProgressBar, QPlainTextEdit, QTabWidget, QSlider,
    QScrollArea, QVBoxLayout, QHBoxLayout, QGridLayout, QSizePolicy, QMessageBox,
    QDialog, QRadioButton, QButtonGroup, QMenu, QListWidget, QListWidgetItem,
    QTextBrowser, QCompleter, QCalendarWidget, QWidgetAction,
    QInputDialog, QFileDialog, QSpinBox, QDialogButtonBox, QStackedWidget,
)

# Optional Claude-powered features (Explain-this-map, natural-language search).
# Guarded: fb_ai itself no-ops without a key, but a missing module must never
# take the GUI down.
try:
    import fb_ai
except Exception:
    fb_ai = None
# What this OS can actually do (job ceilings, task scheduling, notifications).
# Controls that depend on a capability gate themselves on this rather than
# raising from inside a click handler.
try:
    import fb_platform
except Exception:
    fb_platform = None
# The shipping version, saved presets/batches, the release check and the
# diagnostics bundle. All four are optional in the same sense as the modules
# around them: every call site treats None as "that feature is unavailable",
# so a stripped-down checkout still starts.
try:
    import fb_version
except Exception:
    fb_version = None
try:
    import fb_recipes
except Exception:
    fb_recipes = None
try:
    import fb_updates
except Exception:
    fb_updates = None
try:
    import fb_diag
except Exception:
    fb_diag = None
try:
    import fb_school_export
except Exception:
    fb_school_export = None
# The three picker maps (Regional / State / Specialty). Guarded like the rest:
# every panel builder returns early when this is None, and the tab is fully
# usable without it — the maps aim the rows, they never launch anything.
try:
    import fb_pickmap
    import fb_pickmap_data
    import fb_pickmap_geo
except Exception:
    fb_pickmap = fb_pickmap_data = fb_pickmap_geo = None
# City catalog for the 7-day poster pickers. Guarded like the rest: the call
# sites already read `if fb_cities else ...`, so a missing catalog degrades to
# the Georgia default instead of taking the window down.
try:
    import fb_cities
except Exception:
    fb_cities = None
# The engine layer under fb_ai — imported directly too, because the Settings
# page manages the local model (install state, download, engine preference)
# rather than any one AI feature.
try:
    import fb_llm
except Exception:
    fb_llm = None
# Run narration. A product spawned as a subprocess narrates over stdout and the
# job card's terminal picks it up for free; the draft/review loop runs the SAME
# product code in-process, where there is no stdout to read, so the card
# installs itself as fb_progress' sink instead. Guarded like the rest.
try:
    import fb_progress
except Exception:
    fb_progress = None

# QtWebEngine (in-app HTML/JS panes: Weather School, interactive products).
# Guarded: without it every HTML product falls back to the system browser, so
# the app runs fine on an env that lacks the bindings. NOTE Qt6 requires this
# import to happen BEFORE the QApplication is created — keep it module-level.
#
# The packaged env pairs conda-forge qt6-webengine (Chromium libs + helper +
# resources) with the pip bindings wheel installed --no-deps (see
# environment.yml). The pip bindings look for the helper/resources in the pip
# wheel layout, so point them at the conda layout when one exists. setdefault +
# existence-gated: a pip-wheel dev env (no conda layout) is untouched, and the
# Windows Library\ paths are simply skipped on Linux.
#
# QT_PLUGIN_PATH is in the same boat but for the WHOLE app, not just
# WebEngine: the conda pyqt6 build bakes a pip-layout qt.conf prefix
# (site-packages/PyQt6/Qt6 — empty in conda envs), and the conda-packed env
# is launched WITHOUT activation, so no activation script rescues it. Without
# this, QApplication dies with "no Qt platform plugin could be initialized"
# on a clean install.
for _wevar, _wecands in (
    ("QT_PLUGIN_PATH", (
        ("lib", "qt6", "plugins"),
        ("Library", "lib", "qt6", "plugins"),
        ("Library", "plugins"))),
    ("QT_QPA_PLATFORM_PLUGIN_PATH", (
        ("lib", "qt6", "plugins", "platforms"),
        ("Library", "lib", "qt6", "plugins", "platforms"),
        ("Library", "plugins", "platforms"))),
    ("QTWEBENGINEPROCESS_PATH", (
        ("lib", "qt6", "QtWebEngineProcess"),
        ("Library", "bin", "QtWebEngineProcess.exe"))),
    ("QTWEBENGINE_RESOURCES_PATH", (
        ("share", "qt6", "resources"),
        ("Library", "resources"))),
    ("QTWEBENGINE_LOCALES_PATH", (
        ("share", "qt6", "translations", "qtwebengine_locales"),
        ("Library", "translations", "qtwebengine_locales"))),
):
    if _wevar not in os.environ:
        for _wec in _wecands:
            _wep = os.path.join(sys.prefix, *_wec)
            if os.path.exists(_wep):
                os.environ[_wevar] = _wep
                break

# Chromium GPU compositing OFF for the embedded views.
#
# On AMD/radeonsi (reproduced on Polaris/RX 580, X11) QtWebEngine renders the
# page correctly in its own buffer and then fails to hand it to the compositor:
#
#     Failed to get native pixmap due to dma_buf acquisition failure.
#     Compositor returned null texture
#
# The widget paints ONE FLAT COLOUR -- every embedded map (the region, state and
# specialty pickers) comes up blank -- while the page itself is fine: its canvas
# reports painted, setMode is defined, the QWebChannel bridge is up. Grabbing the
# widget is what proves it: 1 unique colour without this flag, ~2100 with it.
#
# Nothing here needs the GPU: these are small static canvas maps and text panes,
# so disabling it costs nothing measurable and covers whatever hardware a beta
# user has. (--disable-gpu-compositing alone also cleared it on this box; the
# blanket flag is the safer default for unknown GPUs.) setdefault so a user can
# still override, and it MUST be set before the WebEngine import below.
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")

try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
    HAVE_WEBENGINE = True
except Exception:
    QWebEngineView = None
    QWebEngineProfile = None
    QWebEnginePage = None
    HAVE_WEBENGINE = False

# --- Boot window ------------------------------------------------------------
# Launched as the app (rather than imported), FrostByte puts a small themed
# loading window on screen HERE — before the expensive half of this module
# loads, before the eight tabs build, and before the Satellite & Radar panels
# reach out for their imagery — and opens the launcher only once all of that
# is done. This is the earliest point it can happen: QtWebEngineWidgets has to
# be imported ahead of the QApplication (above), and fb_splash.begin() is what
# creates the QApplication.
#
# Guarded twice over: no boot window when this module is imported, and a
# fb_splash that fails for any reason leaves _BOOT None, which every call site
# below treats as "start the app the old way".
_BOOT = None
if __name__ == "__main__":
    try:
        import fb_splash
        _BOOT = fb_splash.begin(sys.argv)
    except Exception as _boot_err:
        print(f"[FrostByte] boot window unavailable: {_boot_err}", file=sys.stderr)

# One named, on-disk web profile for every in-app pane.
#
# QWebEngineProfile.defaultProfile() is OFF-THE-RECORD (verified on Qt 6.11:
# isOffTheRecord() is True, storage path .../QtWebEngine/OffTheRecord). Pages
# get an in-memory localStorage, so setItem SUCCEEDS and is then thrown away
# with the process — which silently discarded the Weather School's lesson
# progress and its instructor-view toggle on every restart. A named profile is
# persistent by default, so this is the whole fix.
_FB_WEB_PROFILE = None


def _fb_web_profile():
    """Return the shared persistent profile, or None without QtWebEngine.

    The module-level reference is load-bearing: a garbage-collected profile
    takes every page built on it down too, so this must outlive the windows.
    """
    global _FB_WEB_PROFILE
    if _FB_WEB_PROFILE is None and QWebEngineProfile is not None:
        prof = QWebEngineProfile("frostbyte")
        # Keep it on the M.2 beside the rest of the cache rather than ~/.local.
        store = os.path.join(fb_paths.CACHE_DIR, "webstore")
        try:
            os.makedirs(store, exist_ok=True)
            prof.setPersistentStoragePath(store)
            prof.setCachePath(os.path.join(store, "http"))
        except Exception:
            pass  # a read-only cache dir is not worth failing the GUI over
        _FB_WEB_PROFILE = prof
    return _FB_WEB_PROFILE
# JS->Python bridge for embedded control panels (region picker). Ships in the
# base PyQt6 package, but guard anyway so a stripped env degrades cleanly.
try:
    from PyQt6.QtWebChannel import QWebChannel
except Exception:
    QWebChannel = None

# Fuzzy scoring for the Ctrl+K product search — stdlib only (no new deps).
import difflib

# Words that show up when someone DESCRIBES what they want but never in a
# product name — the signal that a Ctrl+K query is a question for Claude rather
# than a label to word-match. Deliberately excludes weather nouns: "storms" and
# "rain" appear in both kinds of query and would misfire.
_NL_INTENT_WORDS = frozenset("""
    will would should can could is are am do does did has have was were
    what whats what's why how when where which who whos who's
    my me mine we our us you your i im i'm
    going gonna get got need want expect expecting likely chance chances
    tomorrow today tonight yesterday now later week weekend
    near around here there outside safe dangerous worth
    tell show explain find looking look about
""".split())


def _looks_like_a_question(q, scored):
    """True when a Ctrl+K query reads as a description rather than a product
    name. Signals, cheapest first: nothing matched at all; it ends in a question
    mark; it is a long phrase (6+ words — nothing in the catalog is named that);
    it carries words that only appear in questions ("will it", "what's the",
    "near me"); or it is a multi-word query whose best match is weak.

    The 75.0 floor is measured, not guessed: real product-name queries score
    87-280 against this catalog ("hurricane cone atlantic" is the weakest at
    87.3) while off-catalog phrasings top out near 63 ("zzzqqq no matches at
    all"). It only applies at 3+ words, because plenty of legitimate one-word
    searches score below it ("flooding" is 44.6)."""
    if not scored:
        return True
    ql = q.lower().rstrip()
    if ql.endswith("?"):
        return True
    words = [w.strip(".,!?;:'\"") for w in ql.split()]
    if len(words) >= 6:
        return True
    if len(words) >= 4 and any(w in _NL_INTENT_WORDS for w in words):
        return True
    return len(words) >= 3 and scored[0][0] < 75.0

from PIL import Image

# The imports below are the slow ones (matplotlib and cartopy come in behind
# them), so each gets a line on the boot window on its way past. The fractions
# are an honest ordering of the work, not a timer — see fb_splash.
if _BOOT:
    _BOOT.step("Loading the interactive viewer…", 0.10,
               "interactive_viewer · matplotlib · numpy · Qt figure canvas")
# Interactive (live-figure) viewer + in-process product rendering.
import importlib.util
import traceback
from interactive_viewer import InteractiveViewer

if _BOOT:
    _BOOT.step("Loading the sector maps…", 0.30,
               "sector_map · cartopy coastlines · CONUS sector boxes · "
               "METAR/buoy/gauge catalogs")
# COD-NEXLAB-style clickable sector maps (hover to highlight, click to pick).
from sector_map import (SatSectorMapPanel, RadarMapPanel, StationMapDialog,
                        SimpleBoxMapDialog, ForecastDomainDialog,
                        NearestStationDialog, RouteMapDialog, StateMapDialog,
                        GaugeMapDialog, bird_preview_is_slow,
                        build_conus_sector_boxes, load_au_domains,
                        load_ant_domains, load_arc_domains)


# ============================================================================
# Theme — same tokens/JSON contract as the CTk version, minus customtkinter
# ============================================================================
_THEME_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "frostbyte_theme.json")

# Multi-resolution app icon (window title bar + taskbar). Generated under
# icons/app/ from the FrostByte emblem; resolved via __file__ so it works in
# both the dev tree and the packaged app.
_APP_ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "icons", "app")


def _app_icon():
    """Return the FrostByte QIcon with every generated size (empty if absent)."""
    ic = QIcon()
    for _s in (16, 24, 32, 48, 64, 128, 256, 512):
        _p = os.path.join(_APP_ICON_DIR, f"frostbyte_{_s}.png")
        if os.path.exists(_p):
            ic.addFile(_p, QSize(_s, _s))
    return ic

_BRAND_FALLBACK = {
    "bg": "#14161C", "surface": "#1C1F28", "surface_high": "#242835",
    "inset": "#0F1116", "border": "#2C3242", "border_muted": "#20242F",
    "accent": "#3E37B3", "accent_hover": "#4E46D4", "accent_active": "#5A52E0",
    "cyan": "#1FC4E8", "cyan_hover": "#2CD4F5", "cyan_bright": "#41E4FF",
    "terminal_bg": "#0B0D12", "terminal_fg": "#41E4FF",
    "text": "#E6E9F0", "text_muted": "#9AA3B4", "text_faint": "#6B7385",
    "success": "#5FD08A", "warning": "#E7B34D", "danger": "#E0685F",
    "slider_track": "#3A4152", "outline_btn_bg": "#182029",
    "outline_btn_hover": "#232D3A",
}

_THEME = {}
try:
    if os.path.exists(_THEME_FILE):
        with open(_THEME_FILE, "r", encoding="utf-8") as _f:
            _data = json.load(_f)
        # The CTk theme JSON keeps FrostByte brand tokens under a "FrostByte" block.
        _THEME = dict(_data.get("FrostByte", {})) if isinstance(_data, dict) else {}
except Exception as _theme_err:
    print(f"[FrostByte] Could not load theme '{_THEME_FILE}': {_theme_err}")


def C(token):
    """Return a FrostByte brand color from the loaded JSON theme, falling back to
    the baked-in palette if the theme lacks it."""
    val = _THEME.get(token)
    if val:
        return val
    return _BRAND_FALLBACK.get(token, "#FF00FF")


def _chevron_asset():
    """Path to the combo-box drop-down chevron, written to the cache on first
    use. Styling QComboBox::drop-down in QSS suppresses the platform arrow, and
    Qt does not honor the CSS transparent-border triangle trick (it paints a
    solid box), so the indicator has to come from an image. Returns a QSS-safe
    url() path, or "" if the cache is not writable — the caller then leaves the
    drop-down unstyled so the platform arrow comes back rather than nothing."""
    color = C('text_muted')
    path = os.path.join(fb_paths.CACHE_DIR, f"chevron_{color.lstrip('#')}.svg")
    try:
        if not os.path.isfile(path):
            os.makedirs(fb_paths.CACHE_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="10" '
                    'height="7" viewBox="0 0 10 7"><path d="M1 1.5 L5 5.5 L9 '
                    f'1.5" fill="none" stroke="{color}" stroke-width="1.6" '
                    'stroke-linecap="round" stroke-linejoin="round"/></svg>')
    except Exception:                                        # noqa: BLE001
        return ""
    return path.replace("\\", "/")


def build_stylesheet():
    """Assemble the app-wide QSS from the FrostByte color tokens. This is the Qt
    equivalent of the customtkinter theme: every widget class is styled once here
    so the whole app reads as one dark, cyan-accented system."""
    _chevron = _chevron_asset()
    # Every combo in the app is a picker; without an arrow a closed one reads as
    # a plain text box, and an editable one (the DTG zone) doubly so.
    _drop_down = f"""
    QComboBox::drop-down {{
        subcontrol-origin: padding; subcontrol-position: center right;
        border: none; width: 20px;
    }}
    QComboBox::down-arrow {{
        image: url({_chevron}); width: 10px; height: 7px; margin-right: 6px;
    }}
    """ if _chevron else ""
    return f"""
    QWidget {{
        background-color: {C('bg')};
        color: {C('text')};
        font-size: 12px;
    }}
    QToolTip {{
        background-color: {C('surface_high')};
        color: {C('text')};
        border: 1px solid {C('cyan')};
    }}
    QFrame#Card, QFrame#Surface {{
        background-color: {C('surface')};
        border-radius: 12px;
    }}
    QFrame#Inset {{
        background-color: {C('inset')};
        border-radius: 10px;
    }}
    QLabel {{ background: transparent; }}
    QLabel#Header {{ color: {C('cyan')}; font-size: 13px; font-weight: bold; }}
    QLabel#Muted {{ color: {C('text_muted')}; }}
    QLabel#Faint {{ color: {C('text_faint')}; }}

    QPushButton {{
        background-color: {C('accent')};
        color: {C('text')};
        border: none;
        border-radius: 6px;
        padding: 6px 12px;
        font-weight: bold;
    }}
    QPushButton:hover {{ background-color: {C('accent_hover')}; }}
    QPushButton:pressed {{ background-color: {C('accent_active')}; }}
    QPushButton:disabled {{ background-color: {C('surface_high')}; color: {C('text_faint')}; }}
    QPushButton#Outline {{
        background-color: {C('outline_btn_bg')};
        border: 1px solid {C('cyan')};
        color: {C('text')};
    }}
    QPushButton#Outline:hover {{ background-color: {C('outline_btn_hover')}; }}
    QPushButton#Ghost {{ background-color: transparent; color: {C('text_muted')}; }}
    QPushButton#Ghost:hover {{ background-color: {C('surface_high')}; }}
    QPushButton#Danger:hover {{ background-color: {C('danger')}; }}
    /* Mesoanalysis parameter buttons (fb_mapwin). A wall of thirty of these
       under the default accent fill reads as thirty active buttons, so the
       resting state is deliberately quiet and CHECKED is the loud one -- the
       highlighted parameter is how you keep your place while clicking around,
       which is most of what makes the SPC page usable. */
    QPushButton#Param {{
        background-color: {C('surface')};
        color: {C('text_muted')};
        border: 1px solid {C('border')};
        font-weight: normal;
        padding: 5px 8px;
    }}
    QPushButton#Param:hover {{
        background-color: {C('outline_btn_hover')};
        color: {C('text')};
        border: 1px solid {C('cyan')};
    }}
    QPushButton#Param:checked {{
        background-color: {C('accent')};
        color: {C('text')};
        border: 1px solid {C('cyan_bright')};
        font-weight: bold;
    }}
    QPushButton#Param:disabled {{
        background-color: transparent;
        color: {C('text_faint')};
        border: 1px solid {C('surface_high')};
    }}

    QLineEdit {{
        background-color: {C('surface')};
        color: {C('text')};
        border: 1px solid {C('border')};
        border-radius: 6px;
        padding: 5px 8px;
        selection-background-color: {C('accent')};
    }}
    QLineEdit:focus {{ border: 1px solid {C('cyan')}; }}
    QLineEdit:disabled {{ color: {C('text_faint')}; background-color: {C('inset')}; }}
    /* Live entry validation (see _set_valid): the fbValid dynamic property
       tints the border as the user types — danger for input that can't work,
       success for input a product will definitely accept. Focus keeps cyan
       priority via source order (later rules win on equal specificity). */
    QLineEdit[fbValid="bad"] {{ border: 1px solid {C('danger')}; }}
    QLineEdit[fbValid="good"] {{ border: 1px solid {C('success')}; }}
    QLineEdit[fbValid="bad"]:focus {{ border: 1px solid {C('danger')}; }}
    QLineEdit[fbValid="good"]:focus {{ border: 1px solid {C('success')}; }}

    QComboBox {{
        background-color: {C('surface')};
        color: {C('text')};
        border: 1px solid {C('border')};
        border-radius: 6px;
        padding: 4px 8px;
    }}
    QComboBox:disabled {{ color: {C('text_faint')}; background-color: {C('inset')}; }}
    {_drop_down}
    QComboBox QAbstractItemView {{
        background-color: {C('inset')};
        color: {C('text')};
        selection-background-color: {C('accent')};
        selection-color: {C('text')};
        border: 1px solid {C('border')};
        outline: none;
    }}

    QMenu {{
        background-color: {C('inset')};
        color: {C('text')};
        border: 1px solid {C('border')};
        border-radius: 6px;
        padding: 4px;
    }}
    QMenu::item {{
        padding: 5px 18px 5px 12px;
        border-radius: 4px;
    }}
    QMenu::item:selected {{
        background-color: {C('accent')};
        color: {C('text')};
    }}

    QCheckBox {{ background: transparent; color: {C('text')}; spacing: 6px; }}
    QCheckBox::indicator {{
        width: 34px; height: 18px; border-radius: 9px;
        background-color: {C('slider_track')};
        border: 1px solid {C('border')};
    }}
    QCheckBox::indicator:checked {{
        background-color: {C('cyan')};
        border: 1px solid {C('cyan')};
    }}
    QCheckBox:disabled {{ color: {C('text_faint')}; }}
    /* Gray the pill itself when disabled (a context-disabled toggle like the
       outlook-only Hatching switch must not sit bright-cyan while grayed). The
       :checked:disabled rule wins over :checked above via higher specificity. */
    QCheckBox::indicator:disabled,
    QCheckBox::indicator:checked:disabled {{
        background-color: {C('border_muted')};
        border: 1px solid {C('border')};
    }}

    QProgressBar {{
        background-color: {C('inset')};
        border: none;
        border-radius: 5px;
        height: 10px;
        text-align: center;
        color: transparent;
    }}
    QProgressBar::chunk {{ background-color: {C('cyan')}; border-radius: 5px; }}

    QPlainTextEdit#Terminal {{
        background-color: {C('terminal_bg')};
        color: {C('terminal_fg')};
        border: 1px solid {C('border')};
        border-radius: 6px;
        font-family: Consolas, "DejaVu Sans Mono", monospace;
        font-size: 11px;
    }}

    QTabWidget::pane {{
        background-color: {C('surface')};
        border: 1px solid {C('border')};
        border-radius: 8px;
    }}
    QTabBar::tab {{
        background-color: {C('inset')};
        /* No `color:` here on purpose — a QSS color on QTabBar::tab overrides
           QTabBar.setTabTextColor(), which would silently kill the Preview
           tab's "new imagery" cyan flash. The muted base color for unselected
           tabs is instead set programmatically (see _init_tab_text_colors);
           the :selected / :hover states below still theme their own text. */
        padding: 7px 14px;
        margin-right: 2px;
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
    }}
    QTabBar::tab:selected {{ background-color: {C('accent')}; color: {C('text')}; }}
    QTabBar::tab:hover {{ background-color: {C('accent_hover')}; color: {C('text')}; }}

    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ background: {C('inset')}; width: 12px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {C('slider_track')}; border-radius: 6px; min-height: 24px; }}
    QScrollBar:horizontal {{ background: {C('inset')}; height: 12px; margin: 0; }}
    QScrollBar::handle:horizontal {{ background: {C('slider_track')}; border-radius: 6px; min-width: 24px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}

    QSlider::groove:horizontal {{ height: 4px; background: {C('slider_track')}; border-radius: 2px; }}
    QSlider::handle:horizontal {{
        background: {C('cyan')}; width: 14px; margin: -6px 0; border-radius: 7px;
    }}
    QSlider::sub-page:horizontal {{ background: {C('cyan')}; border-radius: 2px; }}

    /* --- Navigation modernization additions (search palette + polish) --- */
    /* Hover/focus affordances so combos and buttons feel responsive and the
       keyboard-focused control is always obvious (mirrors QLineEdit:focus). */
    QComboBox:hover {{ border: 1px solid {C('border_muted')}; }}
    QComboBox:focus {{ border: 1px solid {C('cyan')}; }}
    QPushButton:focus {{ border: 1px solid {C('cyan_bright')}; }}

    /* Command palette (Ctrl+K) result list. */
    QListWidget#Palette {{
        background-color: {C('inset')};
        border: 1px solid {C('border')};
        border-radius: 10px;
        outline: none;
        padding: 4px;
    }}
    QListWidget#Palette::item {{
        border-radius: 6px;
        padding: 2px;
        margin: 1px 2px;
    }}
    QListWidget#Palette::item:selected {{ background-color: {C('accent')}; }}
    QLineEdit#PaletteSearch {{
        font-size: 15px;
        padding: 9px 12px;
        border: 1px solid {C('border')};
        border-radius: 8px;
    }}
    QLineEdit#PaletteSearch:focus {{ border: 1px solid {C('cyan')}; }}
    /* Top-of-window global search bar — looks like a search field, acts as the
       command-palette launcher. */
    QPushButton#SearchBar {{
        background-color: {C('inset')};
        border: 1px solid {C('border')};
        border-radius: 8px;
        color: {C('text_faint')};
        text-align: left;
        padding: 8px 12px;
        font-weight: normal;
    }}
    QPushButton#SearchBar:hover {{ border: 1px solid {C('cyan')}; color: {C('text_muted')}; }}
    QPushButton#SearchBar:focus {{ border: 1px solid {C('cyan')}; }}
    /* Section header accent tick + card-level plain-English hint. */
    QFrame#AccentTick {{ background-color: {C('cyan')}; border-radius: 1px; }}
    QLabel#SectionHint {{ color: {C('text_faint')}; font-size: 11px; }}
    QLabel#HelperStrip {{ color: {C('text_muted')}; font-size: 11px; padding: 2px 4px; }}
    """


# ============================================================================
# Navigation modernization — plain-English glossary, search keywords, and the
# small helpers behind the Ctrl+K command palette and tooltips. All pure data /
# stdlib; nothing here touches a widget, so it is safe module-level content.
#
# PLAIN_ENGLISH is keyed by the EXACT product-label strings the pickers use, so
# one dict feeds three consumers: (1) picker tooltips, (2) the helper strip,
# (3) the search index's keyword expansion (the gloss text is tokenized into
# searchable words, so a rich sentence like "...muggy, humid, heavy rain..."
# makes a jargon label findable by everyday words for free).
# ============================================================================
PLAIN_ENGLISH = {
    # ---- Surface ----
    "Surface Analysis (MSLP)": "The basic surface weather map: air pressure, highs and lows, and fronts right now.",
    "Surface Forecast (MSLP)": "The forecast surface map: where highs, lows and fronts are expected at a future hour.",
    "1000-500 mb Thickness": "A measure of how warm or cold the whole lower atmosphere is — the classic rain/snow line indicator.",
    "Precipitable Water (PWAT)": "Total moisture in the air column — high values mean muggy, humid air and heavy-rain or flooding potential.",
    "Surface 2 m Relative Humidity": "How humid the air is near the ground, as a percentage.",
    "Surface 2 m Dewpoint": "The near-ground dewpoint — how muggy or dry it feels; higher dewpoint = stickier air.",
    "Dust / Blowing Dust": "Where blowing dust or dust storms are likely.",
    "Dust / Shamal Potential": "Middle-East shamal wind dust-storm potential.",
    "Haboob Potential": "Potential for a haboob — a wall of dust kicked up by thunderstorm outflow.",
    "Near-Surface Smoke (HRRR)": "Wildfire smoke concentration near the ground (what you'd breathe / smell).",
    "Surface Visibility & Fog": "How far you can see at ground level, colored by flight category — where fog and haze are shutting visibility down.",
    "Cloud Ceiling & Flight Category": "How low the cloud deck is, colored by flight category — the other half of what makes conditions IFR.",
    "Column Smoke (HRRR)": "Wildfire smoke through the whole air column (hazy skies overhead).",
    # ---- Upper air ----
    "925 mb Relative Humidity": "Humidity just above the surface (about 2,500 ft up).",
    "925 mb Wind Speed": "Wind speed low in the atmosphere (about 2,500 ft up).",
    "925 mb Dewpoint": "Low-level moisture just above the surface (about 2,500 ft up).",
    "925 mb Temp Advection": "Warm or cold air being blown in low in the atmosphere.",
    "925 mb Moisture Advection": "Moisture being blown in low in the atmosphere — a heavy-rain ingredient.",
    "850 mb Temperature": "Temperature about 5,000 ft up — a common warm/cold-air-mass gauge.",
    "850 mb Dewpoint": "Moisture about 5,000 ft up — a key severe-storm and rain ingredient.",
    "850 mb Wind Speed": "Wind speed about 5,000 ft up (the low-level jet).",
    "850 mb Relative Humidity": "Humidity about 5,000 ft up.",
    "850 mb Moisture Advection": "Moisture being carried in about 5,000 ft up — fuels heavy rain and storms.",
    "850 mb Temp Advection": "Warm or cold air being carried in about 5,000 ft up.",
    "850 mb Frontogenesis": "Where fronts are strengthening about 5,000 ft up — banded rain/snow zones.",
    "700 mb Temperature": "Temperature about 10,000 ft up (a cap/lid indicator for storms).",
    "700 mb Relative Humidity": "Mid-level humidity about 10,000 ft up — cloud and rain layer.",
    "700 mb Frontogenesis": "Where fronts are strengthening in the mid-levels — heavy banded precip.",
    "500 mb Temperature": "Temperature halfway up the atmosphere (~18,000 ft) — cold pools aloft mean hail/storms.",
    "500 mb Wind Speed": "Winds halfway up the atmosphere — the steering flow for storm systems.",
    "500 mb Relative Vorticity": "Spin in the mid-atmosphere — troughs, ridges and storm-system energy.",
    "500 mb Water Vapor & Vorticity": "Mid-level moisture and spin together — the satellite water-vapor picture.",
    "500 mb Relative Humidity": "Humidity halfway up the atmosphere.",
    "300 mb Wind Speed": "Jet-stream-level winds high up (~30,000 ft) — the jet stream.",
    "300 mb Divergence/Convergence": "Where air spreads out high up (lift, favors storms) or piles up (sinking).",
    "300 mb Relative Humidity": "Humidity high in the atmosphere (cirrus level).",
    "200 mb Wind Speed": "Winds at the very top of the weather layer — the upper jet stream.",
    # ---- Instability / severe ----
    "SB CAPE (Surface-Based)": "Thunderstorm fuel for storms rooted at the ground — higher = more explosive potential.",
    "ML CAPE (Mixed-Layer)": "Thunderstorm fuel using a realistic near-ground air mix — a truer instability gauge.",
    "MU CAPE (Most-Unstable)": "Thunderstorm fuel for the most unstable air, even if it's elevated.",
    "0-3 km CAPE (3CAPE)": "Low-level thunderstorm fuel — tied to tornado and updraft strength near the ground.",
    "Normalized CAPE": "Thunderstorm fuel adjusted for storm depth — 'skinny' vs 'fat' instability.",
    "Downdraft CAPE (DCAPE)": "How strong thunderstorm downdrafts and damaging wind gusts could be.",
    "MU Lifted Index + Winds": "A quick stability number (negative = unstable / stormy) with winds.",
    "Effective Bulk Shear": "How much winds change with height in the storm layer — organizes supercells.",
    "Sfc-1 km Bulk Shear": "Low-level wind change with height — a tornado ingredient.",
    "Sfc-3 km Bulk Shear": "Wind change through the lowest 3 km — storm organization.",
    "Sfc-6 km Bulk Shear": "Wind change through 6 km — the classic supercell shear measure.",
    "Sfc-8 km Bulk Shear": "Deep-layer wind change through 8 km.",
    "Supercell Composite (RM)": "A combined index for right-moving supercell thunderstorm potential.",
    "Supercell Composite (LM)": "A combined index for left-moving supercell thunderstorm potential.",
    "Sig Tornado (Eff Layer)": "A combined index highlighting significant (strong) tornado potential.",
    "Sig Tornado (Fixed Layer)": "Significant-tornado index using fixed layers.",
    "MU CAPE / Eff Shear": "Instability and shear together — a severe-storm ingredients combo.",
    "ML CAPE / Eff Shear": "Realistic instability and shear together for severe potential.",
    "SB CAPE / 0-6km Shear": "Surface instability and deep shear — supercell ingredients at a glance.",
    "Tropo Ducting (VHF/UHF)": "Where the air will bend VHF/UHF radio and TV signals far beyond normal range (ham radio tropo).",
    # ---- Outlooks ----
    "SPC Convective Outlook (Day 1)": "Today's official severe-thunderstorm risk map from the Storm Prediction Center.",
    "SPC Convective Outlook (Day 2)": "Tomorrow's official severe-thunderstorm risk map.",
    "SPC Convective Outlook (Day 3)": "Day-3 official severe-thunderstorm risk map.",
    "SPC Tornado Outlook (Day 1)": "Today's official tornado probability map.",
    "SPC Tornado Outlook (Day 2)": "Tomorrow's official tornado probability map.",
    "SPC Hail Outlook (Day 1)": "Today's official large-hail probability map.",
    "SPC Hail Outlook (Day 2)": "Tomorrow's official large-hail probability map.",
    "SPC Wind Outlook (Day 1)": "Today's official damaging-wind probability map.",
    "SPC Wind Outlook (Day 2)": "Tomorrow's official damaging-wind probability map.",
    "SPC Severe Prob (Day 3)": "Day-3 overall severe-weather probability.",
    "WPC Excessive Rain (Day 1)": "Today's flash-flood / excessive-rainfall risk from the Weather Prediction Center.",
    "WPC Excessive Rain (Day 2)": "Tomorrow's flash-flood / excessive-rainfall risk.",
    "WPC Excessive Rain (Day 3)": "Day-3 flash-flood / excessive-rainfall risk.",
    "SPC Fire Wx Outlook (Day 1)": "Today's wildfire-weather (critical fire danger) risk map.",
    "CPC 6-10 Day Temp Outlook": "Will days 6-10 lean warmer or colder than normal?",
    "CPC 6-10 Day Precip Outlook": "Will days 6-10 lean wetter or drier than normal?",
    "CPC 8-14 Day Temp Outlook": "Will days 8-14 lean warmer or colder than normal?",
    "CPC 8-14 Day Precip Outlook": "Will days 8-14 lean wetter or drier than normal?",
    "Convective Hazards": "Live map of the thunderstorm hazards — tornado / severe watches and warnings, flash flood, Special Weather Statements — plus SPC watch outlines.",
    "Non-Convective W/W": "Live map of the synoptic watches and warnings — winter, heat and cold, wind, fire, marine, tropical, coastal.",
    "Advisories": "Live map of active NWS advisories — heat, fog, wind, air quality — split off the watch/warning chart so the broad areas don't bury the storm boxes.",
    "Mesoscale Discussions (SPC + WPC)": "SPC Mesoscale Discussions and WPC Mesoscale Precipitation Discussions, with a terminal summary.",
    # ---- 14-day GEFS severe ----
    "14-Day Severe: Any Severe": "Ensemble chance of any severe weather each day out to 14 days.",
    "14-Day Severe: Thunderstorms": "Ensemble thunderstorm chances each day out to 14 days.",
    "14-Day Severe: Tornado": "Ensemble tornado-environment chances out to 14 days.",
    "14-Day Severe: Hail": "Ensemble large-hail-environment chances out to 14 days.",
    "14-Day Severe: Damaging Wind": "Ensemble damaging-wind-environment chances out to 14 days.",
    "14-Day Severe: All Hazards": "All the 14-day severe hazards together.",
    # ---- Precip & clouds (forecast) ----
    "MSLP / Thickness / Precip": "Forecast pressure, warm/cold line, and where rain or snow falls.",
    "Convective Precip & MSLP": "Forecast thunderstorm/shower rainfall with the pressure pattern.",
    "Total Precip Accumulation": "Total forecast rain/snow added up over the whole forecast.",
    "6-h Precip Accumulation": "Forecast rain/snow in each 6-hour window.",
    "12-h Precip Accumulation": "Forecast rain/snow in each 12-hour window.",
    "24-h Precip Accumulation": "Forecast rain/snow totals each day (24 hours).",
    "Average Cloud Cover": "Forecast cloudiness — sunny vs overcast.",
    "Simulated Reflectivity (HRRR/NAM3k)": "What the weather radar is forecast to look like (simulated storms on radar).",
    "Simulated IR Satellite (HRRR/NAM3k)": "What the infrared satellite is forecast to look like (simulated cloud tops).",
    "Simulated Mid-Level WV (HRRR)": "Forecast water-vapor satellite view of mid-level moisture.",
    # ---- Specialty products (palette titles) ----
    "Radar (Rain & Storms)": "Live weather radar — where rain, snow and thunderstorms are right now.",
    "Satellite Imagery": "Live satellite views of clouds and storms (visible, infrared, water vapor).",
    "Lightning (GLM)": "Live satellite-detected lightning flashes.",
    "Storm Tracker / Hurricanes": "Track a hurricane or tropical storm — forecast cone, model spaghetti and history.",
    "Tropical Outlook (7-Day)": "Where new tropical storms or hurricanes may form over the next 7 days.",
    "Tropical Wind Shear": "Wind shear across a hurricane basin — high shear tears storms apart.",
    "Ocean Temps & Currents (SST)": "Sea-surface temperatures and currents — the warm water that fuels hurricanes.",
    "Hurricane Diagnostics": "Intensity and shear trend charts for an active tropical cyclone.",
    "Cumulative ACE (Season)": "How active the hurricane season has been — accumulated cyclone energy, storm by storm.",
    "Hurricane Hunter Recon": "Aircraft reconnaissance data and dropsondes from inside a storm.",
    "Skew-T Sounding": "A vertical profile of the atmosphere at one spot — temperature, moisture and winds with height.",
    "Cross-Section": "A vertical slice of the atmosphere along a line between points.",
    "Wind Rose": "How often the wind blows from each direction at a station.",
    "Meteogram (Observations)": "A timeline of recent observed weather at one station.",
    "Meteogram (Forecast)": "A timeline of the forecast weather at one point.",
    "Ensemble Plume (GEFS)": "Many model runs plotted together to show forecast confidence and spread.",
    "AIRMET / SIGMET (Aviation)": "Aviation hazard advisories — turbulence, icing, thunderstorms for pilots.",
    "Climate Indices (MJO/ENSO)": "Big-picture climate patterns like El Nino/La Nina, MJO, AO and NAO.",
    "Anomaly Maps": "How far above or below normal the weather is (departures from average).",
    "CFS Seasonal Outlook": "Next season's temperature, rain, ocean and pattern forecast from the CFS climate model.",
    "CFS ENSO / Point Outlook": "El Nino forecast tracks and a month-by-month outlook for one spot.",
    "Hydrology / Rivers": "River levels and streamflow — flooding and drought conditions.",
    "Single River Gauge": "Water level and flow history at one specific river gauge.",
    "Snow (Depth & Water)": "Snowpack: how deep the snow is and how much water it holds.",
    "Astronomy (Sun & Moon)": "Sunrise, sunset, moon phase, twilight and night-sky info for a location.",
    "Live Sky (animated dome)": "The sky over a location, moving as time passes — real time or sped up.",
    "Sun / Day-Night World Map": "A world map showing where it's day and night right now.",
    "Space Weather / Aurora": "Aurora (northern lights) forecast and solar/geomagnetic conditions.",
    "Space Weather Dashboard": "Solar wind, Kp index and other space-weather gauges at a glance.",
    "HF Radio Propagation": "Shortwave/ham-radio propagation — usable frequencies (MUF/foF2) and blackouts.",
    "Polar Chart (Antarctic)": "Round South-Polar view of Antarctic weather.",
    "Polar Chart (Arctic)": "Round North-Polar view of Arctic weather.",
    "Mesoscale (W. Pacific)": "Close-up mesoscale analysis for the West Pacific.",
    "Ocean Waves (GFS-Wave)": "Ocean wave heights and swell for marine/surf forecasts.",
    "Bathymetry (Seabed Depth)": "How deep the water is — seabed depth maps, profiles along a route, and area statistics.",
    # ---- State maps ----
    "State Weather Map": "A detailed current-conditions weather map for your state.",
    "State NDFD Forecast": "The official National Weather Service forecast (highs, lows, rain chances) for your state.",
    "State Severe Outlook (SPC Day 1)": "Today's severe-storm / fire-weather risk for your state.",
    "State Severe Outlook (SPC Day 2)": "Tomorrow's severe-storm / fire-weather risk for your state.",
    "State Severe Outlook (SPC Day 3)": "Day-3 severe-storm / fire-weather risk for your state.",
    "State Warnings & Alerts (WWA)": "Active convective hazards for your state — tornado / severe watches and warnings, flash flood, Special Weather Statements — plus SPC watch boxes.",
    "State Non-Convective W/W": "Active synoptic watches and warnings for your state — winter, heat and cold, wind, fire, marine, tropical.",
    "State Advisories": "Active advisories for your state — heat, fog, wind, air quality — on their own map.",
    "State Visibility & Fog": "How far you can see across your state right now, colored by flight category — where fog is down to a quarter mile and where it is not.",
    "State Ceiling": "How low the cloud deck is across your state, colored by flight category — the other half of what makes conditions IFR.",
    "State Excessive Rain (WPC Day 1)": "Today's flash-flood / excessive-rainfall risk for your state, from the Weather Prediction Center.",
    "State Excessive Rain (WPC Day 2)": "Tomorrow's flash-flood / excessive-rainfall risk for your state.",
    "State Excessive Rain (WPC Day 3)": "Day-3 flash-flood / excessive-rainfall risk for your state.",
    # ---- Utilities ----
    "Airport Weather (METAR)": "Current airport weather observation in aviation (METAR) format.",
    "Airport Forecast (TAF)": "Airport terminal aerodrome forecast (TAF) for pilots.",
    "State Alerts List": "A text list of active alerts for a state.",
    "Point Forecast": "The plain forecast for a city, ZIP or coordinates.",
    "World Times / Clock": "Zulu time, DTG and the current synoptic cycle, plus the "
                           "time in zones around the world with their offsets.",
    "Unit Converter": "Convert between weather units (temperature, wind, pressure, distance).",
}

# Supplemental everyday-word synonyms for products whose slang isn't already in
# the gloss above. The search index unions these with tokens from the label +
# gloss, so a beginner can find a jargon product by the word they'd actually type.
PRODUCT_SYNONYMS = {
    "Cumulative ACE (Season)": ["ace", "accumulated cyclone energy", "season activity", "hurricane season", "busy season"],
    "Precipitable Water (PWAT)": ["moisture", "humid", "muggy", "tropical moisture", "atmospheric river"],
    "Surface 2 m Dewpoint": ["muggy", "sticky", "humidity", "comfort"],
    "Surface Visibility & Fog": ["fog", "visibility", "vis", "mist", "haze",
                                 "flight", "category", "ifr", "lifr", "mvfr",
                                 "vfr", "aviation", "ceiling", "obscuration"],
    "Cloud Ceiling & Flight Category": ["ceiling", "cig", "cloud base", "deck",
                                        "stratus", "overcast", "flight",
                                        "category", "ifr", "lifr", "mvfr",
                                        "vfr", "aviation", "low clouds"],
    "1000-500 mb Thickness": ["rain snow line", "snow", "cold air"],
    "500 mb Relative Vorticity": ["trough", "ridge", "spin", "energy aloft"],
    "300 mb Wind Speed": ["jet stream", "upper winds"],
    "200 mb Wind Speed": ["jet stream"],
    "SB CAPE (Surface-Based)": ["instability", "thunderstorm fuel", "unstable"],
    "ML CAPE (Mixed-Layer)": ["instability", "unstable"],
    "MU CAPE (Most-Unstable)": ["instability", "elevated storms"],
    "Downdraft CAPE (DCAPE)": ["damaging wind", "gusts", "downburst"],
    "Sig Tornado (Eff Layer)": ["tornado", "twister"],
    "Effective Bulk Shear": ["supercell", "wind shear"],
    "SPC Convective Outlook (Day 1)": ["severe", "tornado", "thunderstorm", "risk", "storm chance"],
    "WPC Excessive Rain (Day 1)": ["flash flood", "flooding", "heavy rain"],
    "SPC Fire Wx Outlook (Day 1)": ["fire danger", "wildfire", "red flag"],
    "Convective Hazards": ["warnings", "alerts", "watch", "tornado warning", "severe thunderstorm", "flash flood", "wwa", "special weather statement", "sps", "strong thunderstorm", "convective"],
    "Non-Convective W/W": ["winter storm warning", "heat warning", "freeze", "wind warning", "red flag", "gale", "hurricane warning", "non-convective", "synoptic"],
    "Advisories": ["advisory", "advisories", "heat advisory", "dense fog", "wind advisory", "air quality"],
    "Mesoscale Discussions (SPC + WPC)": ["mesoscale discussion", "mcd", "mpd", "md", "spc discussion", "wpc discussion", "flash flood"],
    "Radar (Rain & Storms)": ["radar", "rain", "storms", "reflectivity", "precip", "nexrad",
                              "world", "global", "international", "europe", "japan"],
    "Satellite Imagery": ["satellite", "clouds", "goes", "himawari", "visible", "infrared"],
    "Storm Tracker / Hurricanes": ["hurricane", "typhoon", "cyclone", "tropical storm", "cone", "spaghetti", "track"],
    "Tropical Outlook (7-Day)": ["hurricane", "formation", "development", "tropical wave", "invest"],
    "Ocean Temps & Currents (SST)": ["ocean temperature", "warm water", "sea surface", "gulf stream"],
    "Skew-T Sounding": ["sounding", "balloon", "profile", "cap", "inversion"],
    "Ensemble Plume (GEFS)": ["spaghetti", "ensemble", "confidence", "spread"],
    "AIRMET / SIGMET (Aviation)": ["aviation", "pilot", "turbulence", "icing", "flying"],
    "Climate Indices (MJO/ENSO)": ["el nino", "la nina", "enso", "mjo", "oscillation", "teleconnection"],
    "CFS Seasonal Outlook": ["cfs", "cfsv2", "seasonal", "season", "outlook",
                             "months ahead", "long range", "climate forecast",
                             "winter outlook", "summer outlook", "hovmoller"],
    "CFS ENSO / Point Outlook": ["cfs", "cfsv2", "nino", "nino 3.4", "el nino",
                                 "la nina", "enso forecast", "seasonal plume",
                                 "seasonal outlook for"],
    "Hydrology / Rivers": ["river", "flood", "streamflow", "drought", "water level"],
    "Snow (Depth & Water)": ["snow", "snowpack", "snowfall", "winter", "swe"],
    "Astronomy (Sun & Moon)": ["sunrise", "sunset", "moon", "twilight", "night sky", "golden hour"],
    "Live Sky (animated dome)": ["live", "animated", "animation", "real time", "moving",
                                 "planetarium", "sky dome", "time lapse"],
    "Sun / Day-Night World Map": ["daylight", "day night", "terminator", "sunrise", "sunset"],
    "Space Weather / Aurora": ["aurora", "northern lights", "solar storm", "kp", "geomagnetic"],
    "HF Radio Propagation": ["ham radio", "shortwave", "propagation", "muf", "bands"],
    "Ocean Waves (GFS-Wave)": ["waves", "swell", "surf", "marine", "seas"],
    "Bathymetry (Seabed Depth)": ["depth", "seabed", "bathymetry", "sea floor",
                                  "ocean floor", "sounding", "contour", "how deep",
                                  "trench", "shelf", "profile"],
    "Airport Weather (METAR)": ["airport", "metar", "aviation", "observation"],
    "Airport Forecast (TAF)": ["airport", "taf", "aviation", "forecast"],
    "State NDFD Forecast": ["forecast", "highs", "lows", "temperature", "rain chance", "tomorrow"],
    "State Weather Map": ["state", "local", "radar", "current conditions"],
    "State Severe Outlook (SPC Day 1)": ["severe", "tornado", "thunderstorm", "storm risk", "spc"],
    "State Severe Outlook (SPC Day 2)": ["severe", "tornado", "thunderstorm", "storm risk", "spc"],
    "State Severe Outlook (SPC Day 3)": ["severe", "tornado", "thunderstorm", "storm risk", "spc"],
    "State Warnings & Alerts (WWA)": ["warnings", "alerts", "watch", "tornado warning",
                                      "special weather statement", "sps", "convective"],
    "State Non-Convective W/W": ["winter storm warning", "heat warning", "freeze",
                                 "wind warning", "red flag", "non-convective", "state"],
    "State Visibility & Fog": ["fog", "visibility", "vis", "mist", "haze",
                               "flight", "category", "ifr", "lifr", "mvfr",
                               "vfr", "aviation", "valley fog", "obscuration"],
    "State Ceiling": ["ceiling", "cig", "cloud base", "deck", "stratus",
                      "overcast", "flight", "category", "ifr", "lifr", "mvfr",
                      "vfr", "aviation", "low clouds"],
    "State Advisories": ["advisory", "advisories", "heat advisory", "dense fog",
                         "air quality", "state"],
    "State Excessive Rain (WPC Day 1)": ["flash flood", "flooding", "heavy rain",
                                         "excessive rainfall", "ero", "wpc"],
    "State Excessive Rain (WPC Day 2)": ["flash flood", "flooding", "heavy rain",
                                         "excessive rainfall", "ero", "wpc"],
    "State Excessive Rain (WPC Day 3)": ["flash flood", "flooding", "heavy rain",
                                         "excessive rainfall", "ero", "wpc"],
}

# Helper-strip text for tabs that have no single "current product" combo to
# describe. Only the Mesoanalysis tab's Products view carries the *_map_type
# pickers the strip was originally wired to, so without these the strip kept
# showing the last regional product no matter which tab you were on.
TAB_HINTS = {
    "State Maps": "State Maps — full state weather maps, NWS forecasts, SPC severe and "
                  "WPC excessive-rain outlooks, active alerts, and city posters.",
    "Satellite & Radar": "Satellite & Radar — live imagery pickers. Choose a sector "
                         "on the map (or the combos above it); the side pane previews "
                         "what that view looks like right now.",
    "Mesoanalysis": "Mesoanalysis — browse the analysis and forecast fields like the "
                    "SPC mesoanalysis page: pick a sector, then click parameters. "
                    "The Forecast tab's ▶ plays the hour fan as a loop, satellite-"
                    "bar style, and 🎞 Save loop sends it to the Preview deck. "
                    "The view is always the minimal look; 💾 Save (and the Products "
                    "view's Generate buttons) file a copy styled per the Saved-look "
                    "dropdown — Broadcast (TV) or Minimal.",
    "Preview": "Preview — finished maps and animation loops land here; use the player "
               "controls to step, loop or export frames.",
    "Utilities": "Utilities — text products and observations (METAR, TAF, PIREP, "
                 "discussions, buoys and ships), the feed-status board, the desk "
                 "calculators, and housekeeping for the cache and output folders.",
    "Guides": "Guides — the Weather School course plus the reading guides for satellite "
              "RGB products, radio weather and bathymetry.",
    "Settings": "Settings — API keys, defaults and preferences. Nothing here renders a map.",
}

# Same idea one level down for the Satellite & Radar child tabs.
SATRAD_SUBTAB_HINTS = {
    "Satellite": "Satellite — GOES / Himawari / Meteosat imagery and storm "
                 "floaters. Click a sector on the map (or use the combos); the "
                 "side pane previews that view live, and Generate renders the "
                 "full product or an animation.",
    "Radar": "Radar — NOAA MRMS mosaics for the US plus the RainViewer "
             "worldwide composite. Click a sector, split one with Sub-sectors, "
             "or SHIFT-drag a custom box; the side pane previews the echoes "
             "there right now.",
}

# Same idea one level down: the Specialty Plots tab is a strip of sub-tabs, each
# a different family of plots, so the strip follows the sub-tab selection.
SPECIALTY_SUBTAB_HINTS = {
    "Tropical": "Tropical — storm tracks and cones, spaghetti models, and TC "
                "diagnostics per basin.",
    "Aviation": "Aviation — Skew-T soundings (0-hour analysis, observed or "
                "model forecast) and model cross-sections along a route.",
    "Meteograms": "Meteograms — time series for one point: observed history, model "
                  "forecast, and GEFS ensemble plumes.",
    "Windrose": "Windrose — wind direction and speed climatology for a station.",
    "Space & Astro": "Space & Astro — sun/moon and twilight charts, the aurora polar "
                     "disc, space weather and HF propagation.",
    "Climate": "Climate — teleconnection indices, anomaly maps against normals, "
               "and CFSv2 seasonal outlooks out to nine months.",
    "Hydrology": "Hydrology — river flood and streamflow maps, plus single-gauge "
                 "hydrographs.",
    "Snow": "Snow — snow depth, snow water equivalent and snowfall analyses.",
}

# Curated starter set shown in the empty command palette (before typing).
COMMON_PRODUCTS = [
    "Radar (Rain & Storms)",
    "Convective Hazards",
    "State Weather Map",
    "SPC Convective Outlook (Day 1)",
    "24-h Precip Accumulation",
    "Surface Analysis (MSLP)",
    "Precipitable Water (PWAT)",
    "Storm Tracker / Hurricanes",
    "Satellite Imagery",
    "Ocean Waves (GFS-Wave)",
    "Space Weather / Aurora",
    "Astronomy (Sun & Moon)",
]

# Curated one-click starters for the chip row under the search bar. Shown to a
# fresh install (no launch history yet) and used to pad the row when the user
# has fewer recents than slots. Every title MUST exist in the product index and
# be runnable with its default picker settings (no ICAO / storm-id required).
QUICKSTART_PRODUCTS = [
    "Radar (Rain & Storms)",
    "Satellite Imagery",
    "Surface Analysis (MSLP)",
    "500 mb Relative Vorticity",
    "SB CAPE / 0-6km Shear",
]

# Plain-language translations for the common ways a render job dies. Matched
# top-down against the log tail (plus an "[exit N]" first line); first hit
# wins. The raw traceback stays available behind the dialog's Details button —
# this exists because a urllib stack trace reads as "the app is broken" to
# anyone who didn't build it, when 9 times out of 10 it's the data source.
_ERROR_PATTERNS = [
    # FIRST, deliberately: severe_outlook.py --calibrated exits 2 with a
    # specific, actionable message, and the generic classifiers below would
    # otherwise swallow it into "The job failed."
    (re.compile(r"no calibration file|calibration on disk was fitted on "
                r"recipe|no fitted curve at any lead", re.I),
     "The calibrated severe outlook has no calibration to plot.",
     "The calibrated product needs a fitted curve, and one either doesn't "
     "exist yet or was fitted on an older version of the probability recipe. "
     "Build the bank and fit it from a terminal:\n\n"
     "    python3 severe_verify.py backfill --start 20210301 "
     "--months 3 4 5 6 --every 3 --yes\n"
     "    python3 severe_calibrate.py fit\n\n"
     "The backfill is ~4.5 GB per cycle and re-runs past GEFS cycles into the "
     "verification bank; it prints an estimate and does nothing without "
     "--yes. Until then, run the same product with Calibrated switched off — "
     "that plots the raw ensemble member fraction."),
    (re.compile(r"Temporary failure in name resolution|getaddrinfo|"
                r"Name or service not known|NewConnectionError|"
                r"Network is unreachable|Connection refused", re.I),
     "Couldn't reach the data server.",
     "This is a connectivity problem, not a product problem — check the "
     "internet connection (or the source may be down) and run it again."),
    (re.compile(r"timed out|TimeoutError|ReadTimeout|Connection reset|"
                r"ConnectionResetError|RemoteDisconnected|IncompleteRead", re.I),
     "The data server was slow or dropped the connection mid-download.",
     "Usually transient on the source's side — try the run again in a few "
     "minutes."),
    (re.compile(r"HTTP Error 40[34]|status(?:\s+code)?[:=]?\s*40[34]|"
                r"\b40[34]\b.*(?:Forbidden|Not Found)|Not Found", re.I),
     "The data isn't posted (or isn't accessible) for the requested time.",
     "Model cycles and satellite slots lag real time — often by 1-4 hours. "
     "Try an earlier cycle/hour, or try again later. (A 403 on sub-hourly "
     "EUMETSAT imagery means the account lacks the NRT license.)"),
    (re.compile(r"\b429\b|Too Many Requests|status(?:\s+code)?[:=]?\s*503|"
                r"HTTP Error 503|Service Unavailable", re.I),
     "The data source is throttling or temporarily overloaded.",
     "Wait a few minutes and re-run — hammering it immediately usually "
     "extends the throttle."),
    (re.compile(r"Nothing to make: the forecast hours|"
                r"past the end of this .* run", re.I),
     "That forecast hour is further out than this model run goes.",
     "Short-range models (especially the HRRR) don't run as far into the "
     "future as the GFS or ECMWF, and off-hour runs are shorter still. The "
     "job's log says the last hour this run reaches — set the forecast hour "
     "at or below it, or switch to a longer-range model."),
    (re.compile(r"MemoryError|Cannot allocate memory|\[exit -9\]|"
                r"\[exit 137\]|Killed", re.I),
     "The render ran out of memory and was stopped.",
     "Close other running jobs (or other heavy apps) and run it again; for "
     "regional products, a smaller domain also helps."),
    (re.compile(r"ModuleNotFoundError|ImportError", re.I),
     "A Python package this product needs is missing from the environment.",
     "This is an install problem, not a data problem — reinstalling / "
     "updating the FrostByte environment should fix it."),
]

# Tab glyphs for the icon-polish pass (tab TEXT stays unchanged). No
# "Regional Maps" entry any more: the launcher merged into Mesoanalysis as
# its Products sub-tab.
TAB_GLYPH = {
    "State Maps": "🗺", "Mesoanalysis": "🧭",
    "Satellite & Radar": "🛰",
    "Specialty Plots": "📈",
    "Preview": "🖼", "Utilities": "🧰", "Settings": "⚙",
}

_SEARCH_STOP = {"the", "a", "an", "of", "and", "or", "to", "in", "on", "for",
                "with", "is", "are", "by", "at", "mb", "hpa"}


def _tokenize(text):
    """Lowercase word/number tokens, minus 1-char noise and stopwords."""
    if not text:
        return set()
    return {t for t in re.findall(r"[a-z0-9]+", str(text).lower())
            if len(t) > 1 and t not in _SEARCH_STOP}


def _accepted_arg_count(fn):
    """How many positional arguments `fn` will take, or None when it takes
    any number (*args) and the question doesn't apply. Used to keep a
    pass-through wrapper from forwarding a Qt signal argument the wrapped
    method never asked for."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return None
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return None
    return sum(1 for p in params
               if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD))


def _is_subsequence(sub, s):
    """True if every char of `sub` appears in order within `s`."""
    it = iter(s)
    return all(c in it for c in sub)


def _fuzzy_score(query, entry):
    """Rank a product-index entry against a typed query (stdlib only).

    Signals, strongest first: whole-query substring in the title, exact
    keyword-token hits, keyword substring hits, subsequence on the title, and a
    difflib typo-tolerant tiebreaker. Returns a float; callers keep entries
    above a small floor.
    """
    q = query.strip().lower()
    if not q:
        return 0.0
    title = entry["title"].lower()
    kw = entry["kw"]
    score = 0.0
    if q in title:
        score += 100.0 - title.index(q)
    for w in (t for t in re.findall(r"[a-z0-9]+", q) if len(t) > 1):
        if w in kw:
            score += 40.0
        elif any(w in k for k in kw):
            score += 18.0
        elif _is_subsequence(w, title):
            score += 8.0
    score += difflib.SequenceMatcher(None, q, title).ratio() * 20.0
    return score


def _emoji_icon(ch, px=18):
    """Rasterize an emoji/glyph onto a transparent pixmap for a tab icon."""
    pm = QPixmap(px, px)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    f = QFont()
    f.setPixelSize(int(px * 0.86))
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, ch)
    p.end()
    return QIcon(pm)


# --- Configuration (identical to the CTk version) ---------------------------
SCRIPT_FILES = {
    "ga_wx": "state maps/ga_wx_old.py",
    "ga_spc": "state maps/ga_spc.py",
    "ga_wwa": "state maps/ga_wwa.py",
    # State Mesoscale Discussions (SPC MCDs + WPC MPDs), framed on the state.
    "ga_md": "state maps/ga_md.py",
    "al_md": "state maps/al_md.py",
    "fl_md": "state maps/fl_md.py",
    "la_md": "state maps/la_md.py",
    "ms_md": "state maps/ms_md.py",
    "pa_md": "state maps/pa_md.py",
    "tn_md": "state maps/tn_md.py",
    "sc_md": "state maps/sc_md.py",
    "nc_md": "state maps/nc_md.py",
    # State surface visibility / flight category -- the fog chart.
    # Shared state_vis implementation; one thin wrapper per state.
    "ga_vis": "state maps/ga_vis.py",
    "fl_vis": "state maps/fl_vis.py",
    "al_vis": "state maps/al_vis.py",
    "ms_vis": "state maps/ms_vis.py",
    "la_vis": "state maps/la_vis.py",
    "pa_vis": "state maps/pa_vis.py",
    "tn_vis": "state maps/tn_vis.py",
    "sc_vis": "state maps/sc_vis.py",
    "nc_vis": "state maps/nc_vis.py",
    "ar_vis": "state maps/ar_vis.py",
    "ca_vis": "state maps/ca_vis.py",
    "co_vis": "state maps/co_vis.py",
    "il_vis": "state maps/il_vis.py",
    "ia_vis": "state maps/ia_vis.py",
    "ks_vis": "state maps/ks_vis.py",
    "mn_vis": "state maps/mn_vis.py",
    "mo_vis": "state maps/mo_vis.py",
    "mt_vis": "state maps/mt_vis.py",
    "ne_vis": "state maps/ne_vis.py",
    "oh_vis": "state maps/oh_vis.py",
    "ok_vis": "state maps/ok_vis.py",
    "tx_vis": "state maps/tx_vis.py",
    "va_vis": "state maps/va_vis.py",
    "wv_vis": "state maps/wv_vis.py",
    # State cloud ceiling / flight category. Shares state_flightcat
    # with the visibility chart; one thin wrapper per state.
    "ga_ceil": "state maps/ga_ceil.py",
    "fl_ceil": "state maps/fl_ceil.py",
    "al_ceil": "state maps/al_ceil.py",
    "ms_ceil": "state maps/ms_ceil.py",
    "la_ceil": "state maps/la_ceil.py",
    "pa_ceil": "state maps/pa_ceil.py",
    "tn_ceil": "state maps/tn_ceil.py",
    "sc_ceil": "state maps/sc_ceil.py",
    "nc_ceil": "state maps/nc_ceil.py",
    "ar_ceil": "state maps/ar_ceil.py",
    "ca_ceil": "state maps/ca_ceil.py",
    "co_ceil": "state maps/co_ceil.py",
    "il_ceil": "state maps/il_ceil.py",
    "ia_ceil": "state maps/ia_ceil.py",
    "ks_ceil": "state maps/ks_ceil.py",
    "mn_ceil": "state maps/mn_ceil.py",
    "mo_ceil": "state maps/mo_ceil.py",
    "mt_ceil": "state maps/mt_ceil.py",
    "ne_ceil": "state maps/ne_ceil.py",
    "oh_ceil": "state maps/oh_ceil.py",
    "ok_ceil": "state maps/ok_ceil.py",
    "tx_ceil": "state maps/tx_ceil.py",
    "va_ceil": "state maps/va_ceil.py",
    "wv_ceil": "state maps/wv_ceil.py",
    # State WPC Excessive Rainfall Outlook. One script per state; the day
    # (1/2/3) rides in as --day, the way the WWA split uses --non-convective.
    "ga_wpc": "state maps/ga_wpc.py",
    "al_wpc": "state maps/al_wpc.py",
    "fl_wpc": "state maps/fl_wpc.py",
    "la_wpc": "state maps/la_wpc.py",
    "ms_wpc": "state maps/ms_wpc.py",
    "pa_wpc": "state maps/pa_wpc.py",
    "tn_wpc": "state maps/tn_wpc.py",
    "sc_wpc": "state maps/sc_wpc.py",
    "nc_wpc": "state maps/nc_wpc.py",
    "al_wx": "state maps/al_wx.py",
    "fl_wx": "state maps/fl_wx.py",
    "fl_spc": "state maps/fl_spc.py",
    "fl_wwa": "state maps/fl_wwa.py",
    "fl_ndfd_fcst": "state maps/fl_wx_fcst.py",
    "la_spc": "state maps/la_spc.py",
    "la_wwa": "state maps/la_wwa.py",
    "la_ndfd_fcst": "state maps/la_wx_fcst.py",
    "ms_spc": "state maps/ms_spc.py",
    "ms_wwa": "state maps/ms_wwa.py",
    "ms_ndfd_fcst": "state maps/ms_wx_fcst.py",
    "al_spc": "state maps/al_spc.py",
    "al_wwa": "state maps/al_wwa.py",
    "al_ndfd_fcst": "state maps/al_wx_fcst.py",
    "la_wx": "state maps/la_wx.py",
    "ms_wx": "state maps/ms_wx.py",
    "pa_wx": "state maps/pa_wx.py",
    "pa_spc": "state maps/pa_spc.py",
    "pa_wwa": "state maps/pa_wwa.py",
    "pa_ndfd_fcst": "state maps/pa_wx_fcst.py",
    "tn_wx": "state maps/tn_wx.py",
    "tn_spc": "state maps/tn_spc.py",
    "tn_wwa": "state maps/tn_wwa.py",
    "tn_ndfd_fcst": "state maps/tn_wx_fcst.py",
    "sc_wx": "state maps/sc_wx.py",
    "sc_spc": "state maps/sc_spc.py",
    "sc_wwa": "state maps/sc_wwa.py",
    "sc_ndfd_fcst": "state maps/sc_wx_fcst.py",
    "nc_wx": "state maps/nc_wx.py",
    "nc_spc": "state maps/nc_spc.py",
    "nc_wwa": "state maps/nc_wwa.py",
    "nc_ndfd_fcst": "state maps/nc_wx_fcst.py",
    # City 7-day broadcast posters (shared engine lives in 7dayrome.py;
    # 7dayjax.py is a thin --city jax launcher of the same renderer).
    # Canonical entry: the shared engine, driven by --city from fb_cities. This
    # is what the GUI launches, so a new city needs no new file and no new key.
    "city7day": "state maps/7dayrome.py",
    # The original per-city launchers. Kept because they are shipped filenames
    # people may have scripted against; nothing in the GUI routes through them.
    "city7day_rome": "state maps/7dayrome.py",
    "city7day_jax": "state maps/7dayjax.py",
    "city7day_biloxi": "state maps/7daybiloxi.py",
    "city7day_atlanta": "state maps/7dayatlanta.py",
    "city7day_savannah": "state maps/7daysavannah.py",
    # Daily climate report — gauge-style NWS CLI posters, selectable by state
    # (one poster per CLI site; station catalog in fb_cli_stations.py).
    "climate_report": "climate_report.py",
    # Ported to the current suite (same base map, header and station cards as
    # GA/FL/AL/MS/LA), each with its full split suite: surface map, SPC outlook,
    # WWA alerts and NDFD forecast. Built by scripts/state_port — see the README
    # there before adding another, three of the state-specific fields fail
    # silently rather than raising.
    "tx_wx": "state maps/tx_wx.py",
    "tx_spc": "state maps/tx_spc.py",
    "tx_wwa": "state maps/tx_wwa.py",
    "tx_ndfd_fcst": "state maps/tx_wx_fcst.py",
    "ca_wx": "state maps/ca_wx.py",
    "ca_spc": "state maps/ca_spc.py",
    "ca_wwa": "state maps/ca_wwa.py",
    "ca_ndfd_fcst": "state maps/ca_wx_fcst.py",
    "mt_wx": "state maps/mt_wx.py",
    "mt_spc": "state maps/mt_spc.py",
    "mt_wwa": "state maps/mt_wwa.py",
    "mt_ndfd_fcst": "state maps/mt_wx_fcst.py",
    "mn_wx": "state maps/mn_wx.py",
    "mn_spc": "state maps/mn_spc.py",
    "mn_wwa": "state maps/mn_wwa.py",
    "mn_ndfd_fcst": "state maps/mn_wx_fcst.py",
    "ok_wx": "state maps/ok_wx.py",
    "ok_spc": "state maps/ok_spc.py",
    "ok_wwa": "state maps/ok_wwa.py",
    "ok_ndfd_fcst": "state maps/ok_wx_fcst.py",
    "va_wx": "state maps/va_wx.py",
    "va_spc": "state maps/va_spc.py",
    "va_wwa": "state maps/va_wwa.py",
    "va_ndfd_fcst": "state maps/va_wx_fcst.py",
    "wv_wx": "state maps/wv_wx.py",
    "wv_spc": "state maps/wv_spc.py",
    "wv_wwa": "state maps/wv_wwa.py",
    "wv_ndfd_fcst": "state maps/wv_wx_fcst.py",
    "ks_wx": "state maps/ks_wx.py",
    "ks_spc": "state maps/ks_spc.py",
    "ks_wwa": "state maps/ks_wwa.py",
    "ks_ndfd_fcst": "state maps/ks_wx_fcst.py",
    "ne_wx": "state maps/ne_wx.py",
    "ne_spc": "state maps/ne_spc.py",
    "ne_wwa": "state maps/ne_wwa.py",
    "ne_ndfd_fcst": "state maps/ne_wx_fcst.py",
    "co_wx": "state maps/co_wx.py",
    "co_spc": "state maps/co_spc.py",
    "co_wwa": "state maps/co_wwa.py",
    "co_ndfd_fcst": "state maps/co_wx_fcst.py",
    "mo_wx": "state maps/mo_wx.py",
    "mo_spc": "state maps/mo_spc.py",
    "mo_wwa": "state maps/mo_wwa.py",
    "mo_ndfd_fcst": "state maps/mo_wx_fcst.py",
    "ar_wx": "state maps/ar_wx.py",
    "ar_spc": "state maps/ar_spc.py",
    "ar_wwa": "state maps/ar_wwa.py",
    "ar_ndfd_fcst": "state maps/ar_wx_fcst.py",
    "ia_wx": "state maps/ia_wx.py",
    "ia_spc": "state maps/ia_spc.py",
    "ia_wwa": "state maps/ia_wwa.py",
    "ia_ndfd_fcst": "state maps/ia_wx_fcst.py",
    "il_wx": "state maps/il_wx.py",
    "il_spc": "state maps/il_spc.py",
    "il_wwa": "state maps/il_wwa.py",
    "il_ndfd_fcst": "state maps/il_wx_fcst.py",
    "oh_wx": "state maps/oh_wx.py",
    "oh_spc": "state maps/oh_spc.py",
    "oh_wwa": "state maps/oh_wwa.py",
    "oh_ndfd_fcst": "state maps/oh_wx_fcst.py",
    "tx_md": "state maps/tx_md.py",
    "tx_wpc": "state maps/tx_wpc.py",
    "ca_md": "state maps/ca_md.py",
    "ca_wpc": "state maps/ca_wpc.py",
    "mt_md": "state maps/mt_md.py",
    "mt_wpc": "state maps/mt_wpc.py",
    "mn_md": "state maps/mn_md.py",
    "mn_wpc": "state maps/mn_wpc.py",
    "ok_md": "state maps/ok_md.py",
    "ok_wpc": "state maps/ok_wpc.py",
    "va_md": "state maps/va_md.py",
    "va_wpc": "state maps/va_wpc.py",
    "wv_md": "state maps/wv_md.py",
    "wv_wpc": "state maps/wv_wpc.py",
    "ks_md": "state maps/ks_md.py",
    "ks_wpc": "state maps/ks_wpc.py",
    "ne_md": "state maps/ne_md.py",
    "ne_wpc": "state maps/ne_wpc.py",
    "co_md": "state maps/co_md.py",
    "co_wpc": "state maps/co_wpc.py",
    "mo_md": "state maps/mo_md.py",
    "mo_wpc": "state maps/mo_wpc.py",
    "ar_md": "state maps/ar_md.py",
    "ar_wpc": "state maps/ar_wpc.py",
    "ia_md": "state maps/ia_md.py",
    "ia_wpc": "state maps/ia_wpc.py",
    "il_md": "state maps/il_md.py",
    "il_wpc": "state maps/il_wpc.py",
    "oh_md": "state maps/oh_md.py",
    "oh_wpc": "state maps/oh_wpc.py",
    "ga_ndfd_fcst": "state maps/ga_wx_fcst.py",
    "atl_maps": "atl_weather_maps.py",
    "conus_maps": "weather_maps.py",
    "eu_maps": "eu_weather_maps.py",
    "au_maps": "au_weather_maps.py",
    "wpac_maps": "weather_maps_wpac.py",
    "epac_maps": "epac_weather_maps.py",
    "cpac_maps": "cpac_weather_maps.py",
    # GFS adapter for the US areas RAP cannot reach (Hawaii, Alaska,
    # Puerto Rico, and the whole-country overview). See us_weather_maps.py.
    "us_maps": "us_weather_maps.py",
    "mideast_maps": "mideast_weather_maps.py",
    "antarctica_maps": "antarctica_weather_maps.py",
    "antarctica_fcst": "antarctica_forecast_maps.py",
    "antarctica_polar": "antarctica_polar.py",
    "arctic_maps": "arctic_weather_maps.py",
    "arctic_fcst": "arctic_forecast_maps.py",
    "arctic_polar": "arctic_polar.py",
    "space_wx": "space_wx.py",
    "radio_hf": "radio_hf.py",
    "severe14": "severe_outlook.py",
    "fcst_maps": "forecast_maps.py",
    "trop_atl": "tropical_atl.py",
    "trop_epac": "tropical_epac.py",
    "trop_wpac": "tropical_wpac.py",
    "preflight_wpac": "preflight_wpac.py",
    "preflight_atl": "preflight_atl.py",
    "meso_wpac": "meso_wpac.py",
    "trop_outlook": "tropical_outlook_atl.py",
    "trop_outlook_epac": "tropical_outlook_epac.py",
    "trop_outlook_wpac": "tropical_outlook_wpac.py",
    "atl_shear": "tropical_shear_atl.py",
    "epac_shear": "tropical_shear_epac.py",
    "wpac_shear": "tropical_shear_wpac.py",
    "atl_sst_currents": "atl_sst_currents.py",
    "epac_sst_currents": "epac_sst_currents.py",
    "wpac_sst_currents": "wpac_sst_currents.py",
    "gfswave_maps": "gfswave_maps.py",
    "bathymetry": "bathymetry_maps.py",
    "skewt": "skewt.py",
    "astro": "astro.py",
    "windrose": "windrose.py",
    "cross_section": "cross_section.py",
    "airsigmet": "airsigmet_map.py",
    "sat": "sat.py",
    "radar": "radar_mrms.py",
    "radar_world": "radar_world.py",
    "main_cli": "frostbyte.py",
    "fcst_meteogram": "forecast_meteogram.py",
    "obs_meteogram": "obs_meteogram.py",
    "gefs_plume": "gefs_plume_meteogram.py",
    "climate_indices": "climate_indices.py",
    "anomaly_maps": "anomaly_maps.py",
    # CFSv2 seasonal outlooks — maps + Hovmoller (cfs_maps) and the ENSO plume
    # + point seasonal meteogram (cfs_plume); shared fetch layer in cfs_common.
    "cfs_maps": "cfs_maps.py",
    "cfs_plume": "cfs_plume.py",
    "hydro_maps": "hydro_maps.py",
    "snow_maps": "snow_maps.py",
    "gis_export": "gis_export.py",
    "auto_briefing": "auto_briefing.py",
    "locator": "locator_map.py",
    "tc_diag": "tc_diagnostics.py",
    "tc_ace": "tc_ace.py",
    "tc_discussion": "tc_discussion.py",
    # Render-only path for an approved city discussion (--from-json); the
    # unreviewed path runs inside the poster script instead.
    "city_discussion": "city_discussion.py",
    "tc_recon": "tc_recon.py",
    # Text products, marine observations and the feed-status board. Deliberately
    # a separate CLI from main_cli: frostbyte.py imports cartopy, geopandas and
    # matplotlib at module scope, which is four seconds of nothing before an
    # 8 KB forecast discussion can come back.
    "wx_text": "wx_text.py",
    "location_watch": "location_watch.py",
    "adeck_watch": "adeck_watch.py",
}

# The two looks a SAVED regional/mesoanalysis product can have — (label,
# value) pairs for the "Saved look" dropdown on the Mesoanalysis tab. The
# value is what settings.json stores and what decides the FB_LITE env; the
# label is display only. fb_mapwin.SAVED_LOOKS is the deliberate twin for the
# Browse strip's combo (this module must build the Products page even when
# fb_mapwin fails to import, so neither can own the constant for both); the
# two sync BY VALUE, so a label edit is cosmetic, not breaking.
SAVED_LOOKS = (("Broadcast (TV)", "tv"), ("Minimal", "minimal"))

# The engines whose SAVED files the dropdown governs: the wm family plus its
# satellites — everything the Mesoanalysis tab (Browse or Products) launches.
# Keyed by script basename so _saved_look_env can gate at the one place every
# static run passes through instead of threading a flag into a dozen
# on_run_* handlers. Products outside this set (state maps, tropical,
# specialty) keep their broadcast plate whatever the dropdown says — it is a
# regional-suite choice, not an app-wide theme.
_MINIMAL_LOOK_SCRIPTS = frozenset(
    os.path.basename(SCRIPT_FILES[k]) for k in (
        "conus_maps", "us_maps", "atl_maps", "epac_maps", "cpac_maps",
        "eu_maps", "mideast_maps", "wpac_maps", "au_maps",
        "arctic_maps", "arctic_fcst", "arctic_polar",
        "antarctica_maps", "antarctica_fcst", "antarctica_polar",
        "fcst_maps", "severe14",
    ))

# --- Utilities menus --------------------------------------------------------
# The NWS text products worth putting in a menu, and what they are. Any PIL the
# NWS issues works — the combo is editable — so this is the common set, not a
# whitelist. Kept beside the GUI rather than imported from wx_text so building
# the tab never depends on the fetch layer being importable.
_NWS_PILS = [
    ("AFD", "Area Forecast Discussion — the reasoning behind the forecast"),
    ("HWO", "Hazardous Weather Outlook — days 1-7 hazards"),
    ("SPS", "Special Weather Statement — sub-warning hazards now"),
    ("NOW", "Short Term Forecast — the next few hours"),
    ("ZFP", "Zone Forecast Product — the worded public forecast"),
    ("LSR", "Local Storm Report — what was observed on the ground"),
    ("PNS", "Public Information Statement — surveys, records, notices"),
    ("CLI", "Daily Climate Report — yesterday against the record"),
    ("RWR", "Regional Weather Roundup — a state's obs in one table"),
    ("RTP", "Regional Temperature/Precipitation table"),
    ("FWF", "Fire Weather Forecast"),
    ("ESF", "Hydrologic Outlook"),
    ("FFA", "Flood Watch"),
    ("SVS", "Severe Weather Statement — follow-ups on live warnings"),
    ("TCD", "Tropical Cyclone Discussion (NHC/CPHC)"),
    ("TCP", "Tropical Cyclone Public Advisory"),
    ("TCM", "Tropical Cyclone Forecast/Advisory — the numbers"),
    ("TWO", "Tropical Weather Outlook — 7-day formation odds"),
    ("TWD", "Tropical Weather Discussion — the whole basin"),
]
_MARINE_PILS = [
    ("CWF", "Coastal Waters Forecast"),
    ("NSH", "Nearshore Marine Forecast"),
    ("OFF", "Offshore Waters Forecast"),
    ("HSF", "High Seas Forecast"),
    ("MIM", "Marine Interpretation Message"),
    ("SMW", "Special Marine Warning"),
    ("MWS", "Marine Weather Statement"),
]

# Zones offered in the time card. 'local' resolves at conversion time to
# whatever the workstation is set to, which is the one people want most and the
# one an IANA list cannot name. The rest are the ones a US forecaster with an
# overseas beat actually reaches for; the combo is editable for the others.
_TIMEZONE_CHOICES = [
    "local", "UTC", "US/Eastern", "US/Central", "US/Mountain", "US/Pacific",
    "US/Alaska", "Pacific/Honolulu", "Europe/London", "Europe/Berlin",
    "Asia/Tokyo", "Asia/Manila", "Asia/Dubai", "Australia/Sydney",
]

try:
    import fb_units
    _UNIT_CATEGORIES = fb_units.categories()
except Exception:                                            # noqa: BLE001
    fb_units = None
    _UNIT_CATEGORIES = {}

# The desk math behind the calculator cards. Imported directly, not shelled
# out to: it is pure stdlib arithmetic with no network and no matplotlib, so a
# heat index answers in the time it takes to click the button.
try:
    import fb_wxmath
except Exception:                                            # noqa: BLE001
    fb_wxmath = None

# The output root as it stood at import. Settings → Output folder can move it
# mid-session, so anything that RUNS later must read fb_paths.OUTPUT_DIR rather
# than this constant, which does not follow the change.
OUTPUT_DIR = fb_paths.OUTPUT_DIR
try:
    os.makedirs(OUTPUT_DIR, exist_ok=True)
except OSError:
    pass

# --- Preview scratch --------------------------------------------------------
# Where a render lands while you are still deciding whether you want it. Runs
# write here instead of the output tree, the result deck shows them exactly as
# before, and 💾 Save copies the ones worth keeping across — same
# <product>/<YYYYMMDD>/<name> layout on both sides, so a save is a straight
# copy of the path relative to the root and the output tree only ever holds
# files someone asked to keep.
#
# It lives under the cache dir rather than the output tree deliberately: a
# scratch folder is not output, and putting it there would show up in the file
# browser next to the real thing (see the output-tree scheme).
PREVIEW_ROOT = os.path.join(fb_paths.CACHE_DIR, "preview")
# Unsaved renders older than this are swept at launch. Long enough to relaunch
# and still find yesterday's chart, short enough that the scratch never becomes
# a second output tree.
PREVIEW_KEEP_DAYS = 3

# How old a globe product may grow before the background refresher rebuilds
# it. 45 minutes rides the RAP/HRRR hourly cadence with headroom; GFS-driven
# products simply re-blend the same run until the next one lands.
GLOBE_REFRESH_S = 45 * 60

# The run stamp a product puts in a filename: the `_2026-08-19_061545` that
# save_frostbyte_figure appends to its dated copy, or the `_20260819_101935`
# city_discussion stamps a whole run's files with. Anchored on both sides so a
# plain date in a name (astro's `_20260810_0045`) is not mistaken for one.
PREVIEW_RUN_STAMP = re.compile(r"_(\d{4}-\d{2}-\d{2}_\d{6}|\d{8}_\d{6})(?=\.|_|$)")
# How far apart a stable copy and its dated twin may be written and still be
# read as the same run. They go down back-to-back inside one save call, so this
# only has to be wider than a slow disk -- wide enough to be sure, narrow enough
# that yesterday's leftover twin is never carried in place of today's.
PREVIEW_TWIN_WINDOW = 900

# How many dated folders "📁 Find my map" will step back through looking for one
# that actually holds a file, when there is no result on screen to answer with.
# A handful covers the empty folders a cancelled or failed run leaves behind
# without turning a button press into a walk of the whole tree.
_NEWEST_OUTPUT_TRIES = 8

# Products that ship a browser-side copy (the interactive Skew-T, meteogram,
# plume and track viewers) announce it on stdout the same way they announce the
# PNG. Keeping it to a marker line means a product opts in by printing one
# string, and the GUI needs no per-product table of which ones have an export.
#
# BOTH run paths need this: the static subprocess reads it off the pipe, and the
# in-process interactive renderer tees the product's stdout into the job card,
# where the same line arrives. A tropical run in Interactive mode still writes
# its track viewer — it just used to have no way to offer it.
_INTERACTIVE_RE = re.compile(r'🌐\s*Interactive:\s*(\S+\.html)')


def _anim_pad_filter(first_frame):
    """ffmpeg -vf for a frame set: even dimensions (libx264 refuses odd), and
    every frame scaled/padded onto the first one's canvas so a stray odd-sized
    frame cannot kill the encode. The same filter weather_maps'
    _finish_animation builds, computed with QImage instead of pyplot because
    this is the GUI and the frame is already a PNG on disk."""
    img = QImage(first_frame)
    if not img.isNull():
        w = img.width() - (img.width() % 2)
        h = img.height() - (img.height() % 2)
        if w > 0 and h > 0:
            return (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                    f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=#1A1A1A")
    return "pad=ceil(iw/2)*2:ceil(ih/2)*2"


def _encode_anim_mp4(frames_dir, frames, fps, vf):
    """Encode frame_%03d.png into anim.mp4, returning (mp4_path, note) --
    the encode half of weather_maps._finish_animation, minus the manifest
    print (the caller IS the GUI; there is no stdout pipe to announce on).
    No Qt in here, so it can run on a worker thread. A missing ffmpeg or a
    failed encode is a NOTE, not an error: the deck's flip-player runs off
    the frames alone, exactly as it does for an engine run whose encode
    failed."""
    exe = shutil.which("ffmpeg")
    if not exe:
        try:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return "", ("ffmpeg not found. Install ffmpeg, or: "
                        "pip install imageio-ffmpeg")
    mp4 = os.path.join(frames_dir, "anim.mp4")
    cmd = [exe, "-y", "-framerate", str(fps),
           "-i", os.path.join(frames_dir, "frame_%03d.png"),
           "-vf", vf, "-c:v", "libx264", "-crf", "18",
           "-pix_fmt", "yuv420p", mp4]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except Exception as e:
        err = (getattr(e, "stderr", "") or str(e)).strip()[-300:]
        return "", f"ffmpeg failed: {err}"
    return mp4, ""


def _resolve_interactive_pages(log_text):
    """Every interactive viewer a run reported, in save order, deduped and
    filtered to files that actually exist — a product that announced an export
    it did not finish would otherwise get a button onto an empty pane."""
    out, seen = [], set()
    for m in _INTERACTIVE_RE.finditer(log_text or ""):
        p = m.group(1).strip()
        if p not in seen and os.path.exists(p):
            seen.add(p)
            out.append(p)
    return out


# ============================================================================
# Script runner — the CTk run_script_in_thread, re-expressed with Qt signals.
# The subprocess-reading loop is byte-for-byte the same; only the UI marshaling
# changed (.after() -> emit). Signals cross threads via queued connections, so
# every slot runs on the GUI thread.
# ============================================================================
class ScriptRunner(QObject):
    sig_log = pyqtSignal(str)
    sig_status = pyqtSignal(str)
    sig_progress = pyqtSignal(float)
    sig_clear_log = pyqtSignal()
    sig_preview_reset = pyqtSignal()
    sig_preview_image = pyqtSignal(str)
    sig_preview_batch = pyqtSignal(list)   # every product path this run saved
    sig_preview_text = pyqtSignal(str)
    sig_anim = pyqtSignal(str, int, int, str, str)   # dir, count, fps, mp4, note
    sig_error_box = pyqtSignal(str)
    sig_interactive = pyqtSignal(list)     # emitted HTML viewers this run wrote
    sig_done = pyqtSignal(bool)

    def __init__(self, command, output_image_name=None, want_anim=False,
                 want_preview=True, out_root=None, extra_env=None):
        super().__init__()
        self.command = command
        self.output_image_name = output_image_name
        self.want_anim = want_anim
        self.want_preview = want_preview
        # Output root for THIS job. None = the product's own default (the real
        # output tree); the GUI passes the preview scratch when a render is
        # meant to be looked at before it is kept.
        self.out_root = out_root
        # Extra env for THIS job's subprocess — the Saved-look dropdown's
        # FB_LITE=1 rides in here (see _saved_look_env). None = nothing extra.
        self.extra_env = dict(extra_env) if extra_env else None
        self.process = None            # live Popen handle (its own process group)
        self.cancelled = False
        self._progress_re = re.compile(r'^PROGRESS\s+([0-9.]+)\s+(.*)$')

    def start(self):
        threading.Thread(target=self._execute, daemon=True).start()

    def kill_tree(self, sig=signal.SIGTERM):
        """Terminate the job's WHOLE process group — the script plus anything
        it spawned (frame-render pool workers, per-product children, resource
        trackers). Safe to call repeatedly / after the job already exited."""
        self.cancelled = True
        p = self.process
        if p is None or p.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(p.pid, sig)  # pgid == pid: start_new_session=True
            else:
                p.terminate()
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def _set_bar(self, v):
        self.sig_progress.emit(max(0.0, min(1.0, float(v))))

    def _resolve_products(self, log_text_pure):
        """Resolve the on-disk product path(s) this run created, in save order.

        A fixed output name is returned as-is. For DYNAMIC_CONUS we harvest EVERY
        product the script reported saving (each `✅ … .png` line), in order and
        de-duplicated, so the pop-out preview can cycle through all of them;
        scripts without ✅ markers fall back to a single best-match path."""
        name = self.output_image_name
        if name == "cross_section.png":
            m = re.findall(r'Cross-section plot saved to: (.*\.png)', log_text_pure)
            return [m[-1].strip()] if m else [name]
        if name != "DYNAMIC_CONUS":
            return [name]
        products, seen = [], set()
        for ln in log_text_pure.splitlines():
            hit = None
            for pat in (r'✅.*?Saved:\s*(\S+\.png)', r'✅\s*Generated\s+(\S+\.png)'):
                mm = re.search(pat, ln, re.IGNORECASE)
                if mm:
                    hit = mm.group(1).strip()
                    break
            if hit and hit not in seen:
                seen.add(hit)
                products.append(hit)
        if products:
            return products
        # Older scripts that don't print a ✅ marker: best single match.
        for pat in (r'✅.*?Saved:\s*(.*?\.png)', r'✅ Generated (.*?\.png)',
                    r'(?:Saved|Generated|saved to:).*?([^\s]+\.png)'):
            m = re.findall(pat, log_text_pure, re.IGNORECASE)
            if m:
                return [m[-1].strip()]
        return []

    def _resolve_interactive(self, log_text_pure):
        """Every interactive viewer this run reported. See the module-level
        _resolve_interactive_pages — the in-process renderer needs the same
        scrape, so the implementation is shared rather than living on whichever
        runner grew it first."""
        return _resolve_interactive_pages(log_text_pure)

    def _execute(self):
        _finstate = {"done": False}

        def finish(ok):
            if _finstate["done"]:
                return
            _finstate["done"] = True
            self.sig_done.emit(bool(ok))

        try:
            self._set_bar(0.0)
            self.sig_clear_log.emit()
            if self.want_preview:
                self.sig_preview_reset.emit()

            self.sig_status.emit("Launching...")
            self.sig_log.emit("FrostByte Terminal > " + " ".join(self.command) + "\n")
            self.sig_log.emit("=" * 60 + "\n")

            # PYTHONUTF8/IOENCODING: products print emoji in status lines; on a
            # Windows console (cp1252) that raises UnicodeEncodeError and kills
            # the render before it saves. Force UTF-8 stdout regardless of how
            # the GUI itself was launched. No-op on Linux (already UTF-8).
            child_env = {**os.environ, "PYTHONUNBUFFERED": "1",
                         "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
            # fb_paths reads this, so every product — the ones the GUI hands an
            # explicit --out and the ones that pick their own path — writes
            # under the same root without knowing anything about previewing.
            if self.out_root:
                child_env["FROSTBYTE_OUTPUT"] = self.out_root
            if self.extra_env:
                child_env.update(self.extra_env)
            # Wrap in a resource-capped cgroup scope so the whole job tree (this
            # script + every frame-pool worker) shares one hard MemoryMax and can
            # never OOM the desktop; no-op if scopes are unavailable. `--scope`
            # runs the payload as a direct child (no setsid), so pgid still == the
            # spawned pid and the killpg() path in kill_tree() is unchanged.
            run_command = _wrap_command(
                self.command, profile="anim" if self.want_anim else "default")
            # start_new_session: the job gets its own process group, so cancel /
            # app-close can kill the whole tree (pool workers included) at once.
            process = subprocess.Popen(
                run_command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                universal_newlines=True, env=child_env,
                start_new_session=(os.name == "posix"),
            )
            self.process = process
            # Renders run at background priority (inherited by every worker they
            # spawn later) so a 10-core animation doesn't freeze the desktop.
            try:
                os.setpriority(os.PRIO_PROCESS, process.pid, 10)
            except (AttributeError, OSError):
                pass

            stdout_lines = []
            seen_marker = False

            for raw in process.stdout:
                line = raw.rstrip("\n")
                if not line:
                    continue
                m = self._progress_re.match(line.strip())
                if m:
                    seen_marker = True
                    frac = float(m.group(1))
                    step = m.group(2).strip()
                    self._set_bar(frac)
                    self.sig_status.emit(step)
                    self.sig_log.emit(f"  -> {step}\n")
                    continue
                stdout_lines.append(line)
                self.sig_log.emit(line + "\n")
                if not seen_marker:
                    self._set_bar(min(0.85, 0.05 + len(stdout_lines) * 0.01))

            process.wait()
            returncode = process.returncode

            if returncode == 0:
                self._set_bar(1.0)
                self.sig_status.emit("Completed successfully.")
                self.sig_log.emit("\nSuccess.\n")
                finish(True)

                # Animation run: parse the ANIM_* manifest and hand off frames.
                if self.want_anim:
                    def _grab(tag):
                        for ln in stdout_lines:
                            if ln.startswith(tag + " "):
                                return ln[len(tag) + 1:].strip()
                        return None
                    fdir = _grab("ANIM_FRAMES_DIR")
                    cnt = _grab("ANIM_FRAME_COUNT")
                    afps = _grab("ANIM_FPS")
                    mp4 = _grab("ANIM_MP4")
                    note = _grab("ANIM_MP4_NOTE") or ""
                    if fdir and cnt and cnt.isdigit() and int(cnt) >= 2:
                        mp4 = "" if (not mp4 or mp4 == "NONE") else mp4
                        afps_i = int(afps) if (afps and afps.isdigit()) else 10
                        self.sig_anim.emit(fdir, int(cnt), afps_i, mp4, note)
                    else:
                        self.sig_log.emit("\nAnimation manifest missing/short; nothing to play.\n")
                    return

                # Interactive viewers are independent of the preview path: a
                # product can write one whether or not the GUI asked for a
                # preview, and a text-only run can still have produced one.
                _pages = self._resolve_interactive("\n".join(stdout_lines))
                if _pages:
                    self.sig_interactive.emit(_pages)

                if self.want_preview and self.output_image_name:
                    time.sleep(0.3)
                    log_text_pure = "\n".join(stdout_lines)
                    products = [p for p in self._resolve_products(log_text_pure)
                                if os.path.exists(p)]
                    if products:
                        # One batch per run: the GUI opens a single pop-out window
                        # listing EVERY product this script saved, so a tropical
                        # run's cone / spaghetti / shear / closeup can all be paged
                        # through — not just the last one detected.
                        self.sig_preview_batch.emit(products)
                    elif self.output_image_name == "DYNAMIC_CONUS":
                        self.sig_log.emit("\nNo output image detected in the run log "
                                          "(the run may have produced no products).\n")
                    else:
                        self.sig_log.emit(
                            f"\nPreview failed: {self.output_image_name} not found.\n")

                elif self.want_preview and stdout_lines:
                    self.sig_preview_text.emit("\n".join(stdout_lines))
            elif self.cancelled:
                self._set_bar(0.0)
                self.sig_status.emit("Canceled.")
                self.sig_log.emit("\nCanceled by user.\n")
                finish(False)
            else:
                self._set_bar(0.0)
                self.sig_status.emit("Failed.")
                finish(False)
                tail = "\n".join(stdout_lines[-25:]) if stdout_lines else "Unknown error."
                self.sig_log.emit(f"\nError (exit {returncode}):\n{tail}\n")
                # "[exit N]" header lets the friendly-error classifier see the
                # exit code (e.g. -9/137 = OOM-killed) even when the log tail
                # doesn't mention it; the raw tail rides along for Details.
                self.sig_error_box.emit(f"[exit {returncode}]\n{tail[-4000:]}")

        except FileNotFoundError:
            self._set_bar(0.0)
            self.sig_status.emit("Script not found.")
            finish(False)
            self.sig_log.emit(f"\nError: Script not found: {self.command[1]}\n")
            self.sig_error_box.emit(f"Script not found: {self.command[1]}")
        except Exception as e:
            self._set_bar(0.0)
            self.sig_status.emit("Unexpected error.")
            finish(False)
            self.sig_log.emit(f"\nError: {str(e)}\n")
            self.sig_error_box.emit(str(e))


# ============================================================================
# In-process product rendering — the mechanism behind "Interactive" mode.
# A worker script that implements `render_interactive(argv) -> list[Page]` is
# imported once and called off-thread; its live figures are handed to the shared
# InteractiveViewer. Scripts without the hook fall back to the static subprocess.
# ============================================================================
_PRODUCT_MODULES = {}


def _import_product(script_path):
    """Import a worker script as a module (cached), adding its folder to sys.path
    so the script's sibling imports resolve exactly as they do when it runs as a
    standalone script."""
    key = os.path.abspath(script_path)
    if key in _PRODUCT_MODULES:
        return _PRODUCT_MODULES[key]
    folder = os.path.dirname(key)
    if folder and folder not in sys.path:
        sys.path.insert(0, folder)
    name = "fbprod_" + re.sub(r"\W+", "_", os.path.splitext(os.path.basename(key))[0])
    spec = importlib.util.spec_from_file_location(name, key)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {script_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _PRODUCT_MODULES[key] = mod
    return mod


class ProductRenderWorker(QObject):
    sig_pages = pyqtSignal(object, str)    # list[Page], run_title
    sig_unsupported = pyqtSignal()         # no render_interactive hook -> fall back
    sig_error = pyqtSignal(str)
    sig_log = pyqtSignal(str)
    sig_interactive = pyqtSignal(list)     # browser-side viewers this run wrote

    def __init__(self, script_path, argv, run_title):
        super().__init__()
        self.script_path = script_path
        self.argv = list(argv)
        self.run_title = run_title
        # The teed stdout, kept so the interactive-viewer marker can be scraped
        # out of it once the render finishes.
        self._out = []

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        import contextlib
        # Importing a product resolves (and creates) its output folder as a
        # side effect, so even the import happens with fb_paths pointed at the
        # interactive scratch — looking at a chart must not leave an empty
        # dated folder in the output tree.
        try:
            import fb_figcapture
            paths = fb_figcapture.paths_to_scratch()
        except Exception:
            paths = contextlib.nullcontext()
        try:
            with paths:
                mod = _import_product(self.script_path)
        except Exception as e:
            self.sig_log.emit(f"Interactive import failed: {e}\n")
            self.sig_unsupported.emit()
            return
        hook = getattr(mod, "render_interactive", None)
        if not callable(hook):
            self.sig_unsupported.emit()
            return
        # Tee the product's own print()/[DEBUG] output into the job card so an
        # in-process render shows live progress instead of looking frozen. (Global
        # stdout redirect — interactive renders are user-driven and one at a time.)
        import io
        import contextlib

        class _Tee(io.TextIOBase):
            def __init__(self, emit):
                self._emit = emit

            def write(self, s):
                if s:
                    self._emit(s)
                return len(s)

        def _keep(s):
            # Buffer as well as forward: an in-process render still writes its
            # browser-side viewer, and the marker announcing it comes through
            # here rather than off a subprocess pipe.
            self._out.append(s)
            self.sig_log.emit(s)

        tee = _Tee(_keep)
        try:
            with contextlib.redirect_stdout(tee), contextlib.redirect_stderr(tee):
                pages = hook(self.argv)
            _pages = _resolve_interactive_pages("".join(self._out))
            if _pages:
                self.sig_interactive.emit(_pages)
            self.sig_pages.emit(pages, self.run_title)
        except BaseException:
            # BaseException, not Exception. An engine's main() can raise
            # SystemExit -- argparse does it on a bad flag, and a product does
            # it to bail out -- and SystemExit is NOT an Exception. Catching
            # only Exception let it kill the render thread with no signal
            # emitted at all, which strands the caller: the panel's _active
            # never clears, the queue never drains, and the status bar sits on
            # "1 queued" forever with nothing to say why.
            #
            # Every exit path has to emit a terminal signal. Whatever went
            # wrong, someone is waiting to be told it is over.
            self.sig_error.emit(traceback.format_exc())


# ============================================================================
# JobCard — one running/finished task (title + status + progress + terminal).
# ============================================================================
class JobCard(QFrame):
    request_close = pyqtSignal(object)
    sig_finished = pyqtSignal(bool)      # fires on every mark_done(ok)

    def __init__(self, title, closable=True):
        super().__init__()
        self.closable = closable
        self.done = False
        self.cancelled = False
        self._collapsed = False
        self.setObjectName("Surface")
        self._set_border(C("border"))

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 8)
        root.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.title_label = QLabel(title)
        self.title_label.setStyleSheet(f"color:{C('cyan')}; font-weight:bold; font-size:12px;")
        head.addWidget(self.title_label)
        self.status_label = QLabel("Launching…")
        self.status_label.setObjectName("Muted")
        self.status_label.setStyleSheet(f"color:{C('text_muted')}; font-size:11px;")
        head.addWidget(self.status_label)
        # "usually ~2 min" — filled from the duration ledger when this product
        # has run before, so a long render reads as expected, not frozen.
        self.eta_label = QLabel("")
        self.eta_label.setStyleSheet(f"color:{C('text_faint')}; font-size:11px; "
                                     f"font-style:italic;")
        head.addWidget(self.eta_label)
        head.addStretch(1)

        # Minimize (collapse) — a blue underscore. Plain ASCII so it renders in
        # every UI font. NOTE: padding MUST be zeroed here — the global
        # QPushButton rule sets padding:6px 12px, which on a 26px-wide fixed
        # button squeezes the glyph into a ~2px sliver (looked invisible).
        self.toggle_btn = QPushButton("_")
        self.toggle_btn.setToolTip("Minimize this job's terminal")
        self.toggle_btn.setFixedSize(26, 24)
        self.toggle_btn.setStyleSheet(
            "QPushButton {"
            f"  background:transparent; color:{C('cyan')}; font-weight:bold;"
            "   font-size:17px; padding:0; padding-bottom:5px; border-radius:5px;"
            "}"
            f"QPushButton:hover {{ background:{C('surface_high')}; }}")
        self.toggle_btn.clicked.connect(self._toggle)
        head.addWidget(self.toggle_btn)
        if closable:
            # Close — a red X. Plain ASCII for the same reason; same padding fix.
            self.close_btn = QPushButton("X")
            self.close_btn.setToolTip("Close / cancel this job")
            self.close_btn.setFixedSize(26, 24)
            self.close_btn.setStyleSheet(
                "QPushButton {"
                f"  background:transparent; color:{C('danger')}; font-weight:bold;"
                "   font-size:15px; padding:0; border-radius:5px;"
                "}"
                f"QPushButton:hover {{ background:{C('danger')}; color:#FFFFFF; }}")
            self.close_btn.clicked.connect(lambda: self.request_close.emit(self))
            head.addWidget(self.close_btn)
        root.addLayout(head)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFixedHeight(10)
        root.addWidget(self.progress)

        self.log = QPlainTextEdit()
        self.log.setObjectName("Terminal")
        self.log.setReadOnly(True)
        self.log.setFixedHeight(104)
        root.addWidget(self.log)

        # Row for the interactive viewers this run wrote. Hidden until a run
        # actually reports one, so a card for a product with no browser-side
        # copy looks exactly as it always has.
        self._web_host = QWidget()
        self._web_row = QHBoxLayout(self._web_host)
        self._web_row.setContentsMargins(0, 2, 0, 0)
        self._web_row.setSpacing(6)
        self._web_row.addStretch(1)          # buttons insert ahead of this
        self._web_host.hide()
        root.addWidget(self._web_host)
        self._web_pages = []

    def add_interactive(self, paths, opener):
        """Show a button per interactive viewer this run produced. `opener` is
        called with the path when one is clicked."""
        try:
            for p in paths:
                if p in self._web_pages:
                    continue
                self._web_pages.append(p)
                name = os.path.splitext(os.path.basename(p))[0]
                # The basename is the product's full slug (storm, cycle, tau);
                # a card is narrow, so lead with the verb and let the tooltip
                # carry the identity.
                btn = QPushButton("🌐 Interactive")
                btn.setToolTip(f"Open the interactive version of this product\n"
                               f"in a browser pane:\n    {name}")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setStyleSheet(
                    "QPushButton {"
                    f"  background:{C('outline_btn_bg')}; color:{C('cyan')};"
                    f"  border:1px solid {C('cyan')}; border-radius:5px;"
                    "   padding:2px 10px; font-size:11px; font-weight:bold;"
                    "}"
                    f"QPushButton:hover {{ background:{C('outline_btn_hover')}; }}")
                btn.clicked.connect(lambda _=False, path=p: opener(path))
                # Insert before the trailing stretch so a second viewer lands
                # next to the first rather than after the spacer.
                self._web_row.insertWidget(self._web_row.count() - 1, btn)
            if self._web_pages:
                self._web_host.show()
        except RuntimeError:
            pass

    def _set_border(self, color):
        try:
            self.setStyleSheet(f"QFrame#Surface {{ background-color:{C('surface')}; "
                               f"border:1px solid {color}; border-radius:10px; }}")
        except RuntimeError:
            pass

    # --- slots the ScriptRunner signals connect to ---
    def append_log(self, text):
        if getattr(self, "cancelled", False):
            return
        try:
            self.log.moveCursor(QTextCursor.MoveOperation.End)
            self.log.insertPlainText(text)
            self.log.ensureCursorVisible()
        except RuntimeError:
            pass

    def clear_log(self):
        if getattr(self, "cancelled", False):
            return
        try:
            self.log.clear()
        except RuntimeError:
            pass

    def set_status(self, text):
        if getattr(self, "cancelled", False):
            return
        try:
            self.status_label.setText(text)
        except RuntimeError:
            pass

    def set_progress(self, frac):
        if getattr(self, "cancelled", False):
            return
        try:
            if self.progress.maximum() == 0:      # leave busy mode before showing a value
                self.progress.setRange(0, 1000)
            self.progress.setValue(int(max(0.0, min(1.0, frac)) * 1000))
        except RuntimeError:
            pass

    def set_busy(self, busy):
        """Indeterminate 'working…' animation (for in-process renders that don't
        report step-by-step progress)."""
        if getattr(self, "cancelled", False):
            return
        try:
            if busy:
                self.progress.setRange(0, 0)      # Qt shows a sweeping busy bar
            else:
                self.progress.setRange(0, 1000)
        except RuntimeError:
            pass

    def _toggle(self):
        if getattr(self, "cancelled", False):
            return
        try:
            self._collapsed = not self._collapsed
            self.log.setVisible(not self._collapsed)
            # Underscore = minimize (expanded); '+' = restore (collapsed). Both ASCII.
            self.toggle_btn.setText("+" if self._collapsed else "_")
            self.toggle_btn.setToolTip(
                "Restore this job's terminal" if self._collapsed
                else "Minimize this job's terminal")
        except RuntimeError:
            pass

    def set_eta(self, text):
        if getattr(self, "cancelled", False):
            return
        try:
            self.eta_label.setText(text)
        except RuntimeError:
            pass

    def mark_done(self, ok):
        self.done = True
        if getattr(self, "cancelled", False):
            return
        try:
            self._set_border(C("success") if ok else C("danger"))
            self.sig_finished.emit(ok)
        except RuntimeError:
            pass


# ============================================================================
# RangeSlider — dual-handle forecast-hour window, custom-painted (the tk.Canvas
# widget re-expressed with QPainter). Drag either handle; 6-h snap.
# ============================================================================
class RangeSlider(QWidget):
    def __init__(self, lo=0, hi=126, step=6, width=185, height=34, accent=None):
        super().__init__()
        self._lo, self._hi, self._step = lo, hi, step
        self._a, self._b = lo, hi
        self._pad = 12
        self._accent = accent or C("cyan")
        self.setFixedSize(width, height)
        self._active = None
        self.changed = None    # optional callback fired after any handle move

    def _x(self, v):
        w = self.width()
        return self._pad + (v - self._lo) / max(self._hi - self._lo, 1) * (w - 2 * self._pad)

    def _v(self, x):
        w = self.width()
        f = (x - self._pad) / max(w - 2 * self._pad, 1)
        v = self._lo + f * (self._hi - self._lo)
        v = int(round(v / self._step)) * self._step
        return max(self._lo, min(self._hi, v))

    def mousePressEvent(self, ev):
        self._drag(ev.position().x())

    def mouseMoveEvent(self, ev):
        if ev.buttons() & Qt.MouseButton.LeftButton:
            self._drag(ev.position().x())

    def mouseReleaseEvent(self, ev):
        self._active = None

    def _drag(self, x):
        v = self._v(x)
        if self._active is None:
            self._active = "a" if abs(v - self._a) <= abs(v - self._b) else "b"
        if self._active == "a":
            self._a = min(v, self._b)
        else:
            self._b = max(v, self._a)
        self.update()
        if callable(self.changed):
            try:
                self.changed()
            except Exception:
                pass

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(C("surface")))
        # Grayed rendering when the widget is disabled (the forecast card's
        # Still/Animation mode toggle disables the inactive cluster).
        accent = self._accent if self.isEnabled() else C("slider_track")
        y = int(self.height() * 0.66)
        # track
        pen = QPen(QColor(C("slider_track")), 3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(self._pad, y, self.width() - self._pad, y)
        # active span
        xa, xb = self._x(self._a), self._x(self._b)
        pen = QPen(QColor(accent), 4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(int(xa), y, int(xb), y)
        # handles
        p.setBrush(QBrush(QColor(accent)))
        p.setPen(QPen(QColor("black"), 1))
        for x in (xa, xb):
            p.drawEllipse(QRectF(x - 6, y - 6, 12, 12))
        # label
        p.setPen(QPen(QColor(C("text") if self.isEnabled() else C("text_muted"))))
        f = QFont()
        f.setPointSize(8)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, self.width(), self.height() * 0.48),
                   Qt.AlignmentFlag.AlignCenter,
                   f"F{self._a:03d} – F{self._b:03d}")
        p.end()

    def get(self):
        return self._a, self._b

    def set_range(self, lo, hi, step=None):
        self._lo, self._hi = lo, hi
        if step:
            self._step = step
        snap = lambda v: int(round(v / self._step)) * self._step
        self._a = max(lo, min(snap(self._a), hi))
        self._b = max(self._a, min(snap(self._b), hi))
        self.update()


# ============================================================================
# PreviewLabel — shows a QPixmap fit-to-frame; rescales its stored source on
# resize. Animation frames are pushed directly (no source) so the flip-player
# never fights the static refit, matching the CTk pil_image=None guard.
# ============================================================================
class PreviewLabel(QLabel):
    def __init__(self, text=""):
        super().__init__(text)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(200, 200)
        self.setStyleSheet(f"color:{C('text_muted')};")
        self._src = None            # full-res QPixmap for static previews
        self.on_resized = None      # app hook: animation refit scheduling
        self.on_map_click = None    # app hook: (fx, fy) fractional src coords

    def set_source(self, pix):
        self._src = pix
        self._rescale()

    def mousePressEvent(self, ev):
        """Map a click on the displayed (letter-boxed, aspect-fit) pixmap back to
        fractional source-image coordinates and hand them to the app hook, so a
        georeferenced map can be click-inspected. Ignored for animation frames /
        text previews (no tracked source)."""
        if self._src is not None and self.on_map_click is not None:
            sw, sh = self._src.width(), self._src.height()
            lw, lh = self.width(), self.height()
            if sw and sh and lw and lh:
                scale = min(lw / sw, lh / sh)
                dw, dh = sw * scale, sh * scale
                ox, oy = (lw - dw) / 2.0, (lh - dh) / 2.0
                pos = ev.position()
                x, y = pos.x() - ox, pos.y() - oy
                if 0 <= x <= dw and 0 <= y <= dh:
                    self.on_map_click(x / dw, y / dh)
        super().mousePressEvent(ev)

    def clear_source(self, text=""):
        self._src = None
        self.setText(text)

    def set_frame(self, pix):
        """Animation frame: displayed as-is, not tracked for refit."""
        self._src = None
        super().setPixmap(pix)

    def _rescale(self):
        if self._src is None:
            return
        scaled = self._src.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
        super().setPixmap(scaled)

    def resizeEvent(self, ev):
        self._rescale()
        if self.on_resized is not None:
            self.on_resized()
        super().resizeEvent(ev)


# ============================================================================
# GuideDialog — the shared "how do I read this?" popup for the satellite RGB
# products. Shows the pre-rendered guide pages (built by make_rgb_guides.py /
# make_ntmicro_guide.py into GUIDES/) in a scroll view, with an Open-PDF button
# for the print/share copy. Buttons for every guide live on the Guides tab.
# ============================================================================
GUIDES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "GUIDES")

# Embedded web control panels (QWebEngineView-hosted HTML/JS UI, e.g. the
# Products view's clickable region picker). Separate from GUIDES: these are
# GUI chrome, not reference documents.
GUI_WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui_web")

# Bundled documentation PDFs, opened from the Jobs bar (see _open_user_guide /
# _open_theory). Built with Tectonic from docs/userguide and docs/theory.
DOCS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs")
USER_GUIDE_PDF = os.path.join(DOCS_DIR, "userguide", "frostbyte_userguide.pdf")
THEORY_PDF = os.path.join(DOCS_DIR, "theory", "frostbyte_theory.pdf")

# Skew-T field guide — a standalone 20-page PDF rather than the four-PNG page
# set the RGB guides use, so it opens straight in the OS viewer instead of
# going through GuideDialog. Lives in GUIDES/ with the other reading guides.
SKEWT_GUIDE_PDF = os.path.join(GUIDES_DIR, "skewt_guide.pdf")


def _guide_pages(base):
    """The four pre-rendered PNG pages for a reading guide (in GUIDES/)."""
    return [os.path.join(GUIDES_DIR, f"{base}_guide_p{n}.png") for n in range(1, 5)]


def _guide_pdf(base):
    """Print/share PDF for a reading guide. Prefer the copy the user keeps in
    docs/userguide/; fall back to the make_rgb_guides.py build outputs."""
    candidates = [
        os.path.join(DOCS_DIR, "userguide", f"{base}_guide.pdf"),
        os.path.join(GUIDES_DIR, f"{base}_guide.pdf"),
        os.path.join(GUIDES_DIR, "RGB sat guides", f"{base}_guide.pdf"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return candidates[0]


# Illustrated reading guides shown on the Guides tab, in the product-menu order
# (matches the RGB codes 201/202/203/205/206/207). Each entry is
# (base filename, button + window title, one-line tooltip). The `base` drives
# both the GUIDES/<base>_guide_p*.png pages and docs/userguide/<base>_guide.pdf.
RGB_GUIDES = [
    ("daycloudphase", "Day Cloud Phase RGB",
     "How to read the Day Cloud Phase RGB — cloud-top phase and height at a glance."),
    ("ntmicro", "Nighttime Microphysics RGB",
     "How to read the Nighttime Microphysics RGB — fog, low cloud, convection, "
     "and the gotchas."),
    ("fire", "Fire RGB (Day Land Cloud Fire)",
     "How to read the Fire RGB — active-fire hotspots, smoke, and burn scars."),
    ("sandwich", "Sandwich (Vis + IR)",
     "How to read the Sandwich product — visible texture blended with the IR "
     "cold-cloud tint for storm structure."),
    ("airmass", "Airmass RGB",
     "How to read the Airmass RGB — jet streaks, dry stratospheric intrusions, "
     "and potential vorticity."),
    ("dust", "Dust RGB (SAL — day & night)",
     "How to read the Dust RGB — the Saharan Air Layer and blowing dust, day and night."),
    ("dayconvection", "Day Convection RGB",
     "How to read the Day Convection RGB — updraft strength, glaciation, and "
     "severe-storm cues."),
]

# The 16 single-ABI-band reading guides (make_band_guides.py), in channel
# order. Same four-PNG page contract as RGB_GUIDES; base is band<NN> so
# _guide_pages / _guide_pdf resolve without special-casing. The short label is
# what the Guides tab grid shows -- sixteen full titles would not fit.
BAND_GUIDES = [
    (1,  "Blue",           "0.47 µm — aerosol, haze and the blue leg of true color."),
    (2,  "Red Visible",    "0.64 µm — the 0.5 km workhorse: cloud texture and structure."),
    (3,  "Veggie",         "0.86 µm — vegetation, flood extent and burn scars."),
    (4,  "Cirrus",         "1.37 µm — high cloud only; everything below is absorbed out."),
    (5,  "Snow/Ice",       "1.61 µm — liquid reflects, ice absorbs: the phase band."),
    (6,  "Particle Size",  "2.24 µm — droplet size, and daytime fire hot spots."),
    (7,  "Shortwave Win",  "3.9 µm — nighttime fog detection and hot spots."),
    (8,  "Upper WV",       "6.2 µm — upper-tropospheric moisture and jet dynamics."),
    (9,  "Mid WV",         "6.9 µm — the default water-vapor channel, mid-level flow."),
    (10, "Lower WV",       "7.3 µm — low-level moisture; feeds the Airmass difference."),
    (11, "Cloud-Top Phase","8.4 µm — nighttime phase discrimination and dust."),
    (12, "Ozone",          "9.6 µm — tropopause folds and stratospheric intrusion."),
    (13, "Clean Window",   "10.3 µm — the reference band for cloud-top temperature."),
    (14, "Longwave Window","11.2 µm — the heritage IR window behind Dvorak BD."),
    (15, "Dirty Window",   "12.3 µm — split-window moisture, dust and ash."),
    (16, "CO\u2082",           "13.3 µm — cloud-top height and pressure retrieval."),
]


class GuideDialog(QDialog):
    """Illustrated reading-guide popup, shared by every RGB product. Non-modal so
    it can sit next to a live loop; one cached instance per guide."""
    PAGE_W = 1120           # display width of each page image

    def __init__(self, title, pages, pdf_path, parent=None):
        super().__init__(parent)
        self._pdf_path = pdf_path
        self.setWindowTitle(f"{title} — how to read it")
        self.resize(self.PAGE_W + 60, 860)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        head = QHBoxLayout()
        heading = QLabel(f"{title} — reading guide")
        heading.setStyleSheet(f"color:{C('cyan')}; font-weight:bold; font-size:14px;")
        head.addWidget(heading)
        head.addStretch(1)
        head.addWidget(_btn("Open PDF", self._open_pdf, width=100, kind="outline"))
        lay.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("Inset")
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(6, 6, 6, 6)
        il.setSpacing(10)
        for p in pages:
            pix = QPixmap(p)
            if pix.isNull():
                continue
            pg = QLabel()
            pg.setPixmap(pix.scaledToWidth(self.PAGE_W,
                                           Qt.TransformationMode.SmoothTransformation))
            pg.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            il.addWidget(pg)
        il.addStretch(1)
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)

    def _open_pdf(self):
        try:
            if sys.platform.startswith("darwin"):
                subprocess.run(["open", self._pdf_path])
            elif os.name == "nt":
                os.startfile(self._pdf_path)  # type: ignore[attr-defined]
            else:
                subprocess.run(["xdg-open", self._pdf_path])
        except Exception:
            pass


def install_qt_excepthook():
    """Stop an unhandled Python exception from killing the whole app.

    PyQt6 changed this from PyQt5 and it is brutal: when an exception escapes a
    slot invoked from C++, PyQt6 calls qFatal() and the process takes SIGABRT.
    No traceback dialog, no chance to save — the window vanishes mid-render.
    That is how a forecast-discussion run took the GUI down with it.

    Installing a sys.excepthook changes the outcome entirely. Measured on this
    build: a plain exception raised inside a slot aborts with signal 6 when no
    hook is set, and returns cleanly when one is. So the hook is not decoration,
    it is the difference between "a feature failed" and "the app died".

    The traceback still goes to the terminal, unchanged, so nothing is hidden.

    NOTE it cannot catch everything: SystemExit bypasses sys.excepthook by
    design, which is why library code must raise real exceptions rather than
    SystemExit, and why AiWorker catches BaseException.
    """
    import traceback as _tb

    def _hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        _tb.print_exception(exc_type, exc, tb)
        try:
            from PyQt6.QtWidgets import QApplication as _QA, QMessageBox as _QMB
            if _QA.instance() is None:
                return
            where = ""
            for frame in reversed(_tb.extract_tb(tb)):
                if "frostbyte" in frame.filename or frame.filename.endswith(".py"):
                    where = f"\n\n{os.path.basename(frame.filename)}:{frame.lineno}"
                    break
            _QMB.critical(
                None, "Something went wrong",
                f"{exc_type.__name__}: {exc}{where}\n\n"
                "The app is still running — the full details are in the "
                "terminal. Whatever you were doing did not finish.")
        except Exception:                            # noqa: BLE001
            pass                                     # never fail inside the hook

    sys.excepthook = _hook


class AiWorker(QThread):
    """Runs one blocking fb_ai call off the GUI thread.

    fb_ai never raises (it returns None on every failure path), but a QThread
    that lets an exception escape run() prints to stderr and drops the signal,
    so catch anyway and deliver None. Callers keep a reference until `done`
    fires — a garbage-collected QThread takes the running call with it."""

    done = pyqtSignal(object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            result = self._fn()
        except BaseException as e:                   # noqa: BLE001
            # BaseException, not Exception, on purpose. city_discussion's
            # gather_standalone raises SystemExit for a bad city or an empty
            # NWS response — perfectly reasonable in a CLI, fatal here: it is
            # not an Exception, so it escapes the worker, and an exception
            # escaping a slot takes the whole GUI down (see install_qt_excepthook).
            print(f"[ai] worker failed: {type(e).__name__}: {e}", flush=True)
            result = None
        self.done.emit(result)


class ExplainDialog(QDialog):
    """Claude's read of the product PNG on screen.

    Non-modal on purpose: the whole point is to look at the map and the
    explanation side by side, so this must not block the Preview tab. One
    instance is cached and re-filled per explain, and it starts in a 'thinking'
    state so the round trip is visible rather than looking hung."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Explain this map")
        self.setModal(False)
        self.resize(560, 720)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        self._title = QLabel("")
        self._title.setStyleSheet("font-size:15px; font-weight:bold;")
        self._title.setWordWrap(True)
        lay.addWidget(self._title)

        self._body = QTextBrowser()
        self._body.setOpenExternalLinks(True)
        self._body.setStyleSheet(
            f"background:{C('inset')}; color:{C('text')}; "
            f"border:1px solid {C('border')}; border-radius:6px; padding:8px;")
        lay.addWidget(self._body, 1)

        self._footer = QLabel("")
        self._footer.setObjectName("Faint")
        self._footer.setWordWrap(True)
        lay.addWidget(self._footer)

    def show_pending(self, product_title):
        self._title.setText(product_title or "Product")
        self._body.setHtml(
            f"<p style='color:{C('text_muted')}'>Reading the map…</p>")
        self._footer.setText("Claude is looking at the image now — a few seconds.")
        self.show()
        self.raise_()
        self.activateWindow()

    def show_result(self, product_title, data):
        self._title.setText(product_title or "Product")
        cy, mut = C("cyan"), C("text_muted")
        parts = [f"<p style='font-size:13px;'><b>{_esc(data.get('headline',''))}</b></p>"]
        reading = data.get("reading") or []
        if reading:
            parts.append(f"<p style='color:{cy}; font-weight:bold; "
                         f"margin-bottom:2px;'>WHAT'S ON THE MAP</p><ul>")
            parts += [f"<li style='margin-bottom:5px;'>{_esc(r)}</li>" for r in reading]
            parts.append("</ul>")
        if data.get("so_what"):
            parts.append(f"<p style='color:{cy}; font-weight:bold; "
                         f"margin-bottom:2px;'>WHAT IT MEANS</p>"
                         f"<p>{_esc(data['so_what'])}</p>")
        if data.get("caveats"):
            parts.append(f"<p style='color:{cy}; font-weight:bold; "
                         f"margin-bottom:2px;'>WORTH KNOWING</p>"
                         f"<p style='color:{mut};'>{_esc(data['caveats'])}</p>")
        self._body.setHtml("".join(parts))
        self._footer.setText(
            f"{data.get('engine', 'Claude')} — read from the image only. "
            "An AI reading of a chart, not an official forecast; verify anything "
            "operational against NWS/SPC/NHC products.")
        self.show()
        self.raise_()

    def show_error(self, product_title, msg):
        self._title.setText(product_title or "Product")
        self._body.setHtml(f"<p style='color:{C('danger')};'>{_esc(msg)}</p>")
        self._footer.setText("")
        self.show()


def _esc(s):
    """Minimal HTML escape for model-authored text going into a QTextBrowser."""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _section_text(val):
    """One draft section as reviewable prose, whatever shape it came back in.

    City discussions return structured sections now — hazards as a list of
    {title, detail}, confidence as {periods, caveat}, key points as tiles —
    because the card lays them out as components. The reviewer still has to be
    able to READ them, and read them as sentences, so they are flattened here
    rather than being dumped as JSON at the person judging the writing.
    """
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, dict):
        if "periods" in val or "caveat" in val:          # forecast confidence
            lines = ["  · {} — {}".format(str(p.get("label", "")).strip(),
                                          str(p.get("level", "")).upper())
                     for p in (val.get("periods") or []) if isinstance(p, dict)]
            if str(val.get("caveat") or "").strip():
                lines.append(val["caveat"].strip())
            return "\n".join(lines)
        # A record — a hazard or a key point. Its human-readable fields, in
        # reading order, on one line; `kind` is an icon key, not prose.
        bits = [str(val[k]).strip() for k in ("label", "title", "text", "detail",
                                              "note")
                if str(val.get(k) or "").strip()]
        return " — ".join(bits)
    if isinstance(val, list):
        return "\n".join("  · " + _section_text(i) for i in val if i)
    return str(val)


def discussion_to_text(disc, sections):
    """A written discussion as plain reviewable text.

    `sections` is the module's [(key, label)] list. The X post pack, when the
    product has one, is appended with per-post character counts — the number you
    need to see before you paste it anywhere."""
    out = []
    for key, label in sections:
        body = _section_text(disc.get(key))
        if body:
            out += [label.upper(), body, ""]
    if disc.get("x_lead"):
        out += ["-" * 68, "X POST PACK", ""]
        lead = (disc.get("x_lead") or "").strip()
        out += [f"[post 1 — {len(lead)} chars]", lead, ""]
        for i, p in enumerate((disc.get("x_thread") or []), start=2):
            p = (p or "").strip()
            out += [f"[post {i} — {len(p)} chars]", p, ""]
        alt = (disc.get("alt_text") or "").strip()
        if alt:
            out += [f"[image alt text — {len(alt)} chars]", alt, ""]
    return "\n".join(out).strip()


class DiscussionReviewDialog(QDialog):
    """Read the draft, ask for changes, approve — then the image gets made.

    The draft is shown as text because that is what you are actually judging;
    the card is just this text in a frame. Notes go back to the model, which
    either applies the change or pushes back when the data will not carry it —
    so the reply panel is not decoration, it is where you find out that the
    thing you asked for was not supportable.

    The dialog owns no AI logic: `on_revise(note, done_cb)` is supplied by the
    window, which runs it off-thread."""

    def __init__(self, parent, title, text, engine="", on_revise=None,
                 parse_fn=None):
        super().__init__(parent)
        self.setWindowTitle(f"Review — {title}")
        self.setModal(True)
        self.resize(900, 800)
        self._on_revise = on_revise
        # parse_fn(edited_text) -> {section: prose}. When supplied, the draft
        # pane becomes editable and "Use my text" renders what is typed there
        # VERBATIM -- no model turn, so nothing can decline it. The model route
        # is still there for when you want it to do the rewriting.
        self._parse_fn = parse_fn
        self.approved = False
        self.edited = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        head = QLabel(f"{title}")
        head.setStyleSheet("font-size:15px; font-weight:bold;")
        head.setWordWrap(True)
        lay.addWidget(head)
        sub = QLabel(
            ("Edit the text directly, or ask for changes, then approve to render "
             "the image. Keep the [LABEL] lines — they are how the text is read "
             "back. Nothing is written to disk until you approve."
             if parse_fn is not None else
             "Read it, ask for any changes, then approve to render the image "
             "product. Nothing is written to disk until you approve."))
        sub.setObjectName("Muted"); sub.setWordWrap(True)
        lay.addWidget(sub)

        self.body = QPlainTextEdit()
        self.body.setReadOnly(parse_fn is None)
        self.body.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        f = QFont("DejaVu Sans"); f.setPointSize(10)
        self.body.setFont(f)
        self.body.setPlainText(text)
        # What the pane was last SHOWN. Anything different from this is the
        # user's typing, and approve must not throw it away -- see _approve.
        self._shown_text = text
        lay.addWidget(self.body, 1)

        self.reply = QLabel("")
        self.reply.setWordWrap(True)
        self.reply.setVisible(False)
        lay.addWidget(self.reply)

        lay.addWidget(QLabel("Ask for a change:"))
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText(
            "e.g. lead with the weekend storms instead of the heat · make post 1 "
            "shorter · say more about Thursday · drop the confidence section")
        self.note.setFixedHeight(72)
        lay.addWidget(self.note)

        row = QHBoxLayout()
        self.send_btn = _btn("Send to Claude", self._send, width=140)
        row.addWidget(self.send_btn)
        if parse_fn is not None:
            self.use_btn = _btn("Use my text", self._use_mine, width=130,
                                kind="outline")
            self.use_btn.setToolTip(
                "Render exactly what is in the box above — no AI turn, nothing "
                "to approve it. The card is stamped EDITED BY HUMAN. (Approve "
                "does this too whenever you have changed the text.)")
            row.addWidget(self.use_btn)
        self.status = QLabel(f"Engine: {engine}" if engine else "")
        self.status.setObjectName("Faint")
        row.addWidget(self.status, 1)
        self.approve_btn = _btn("Approve & make image", self._approve, width=190)
        row.addWidget(self.approve_btn)
        cancel = _btn("Cancel", self.reject, width=90, kind="outline")
        row.addWidget(cancel)
        lay.addLayout(row)

    # -- interaction -------------------------------------------------------
    def _use_mine(self):
        """Approve the text in the box as written, bypassing the model."""
        try:
            self.edited = self._parse_fn(self.body.toPlainText())
        except Exception as e:                                # noqa: BLE001
            self.reply.setVisible(True)
            self.reply.setStyleSheet(f"color:{C('danger')};")
            self.reply.setText(
                f"Could not read that back — {e}. The [LABEL] lines are how the "
                f"sections are found; if one is gone, its section is gone.")
            return
        if not self.edited:
            self.reply.setVisible(True)
            self.reply.setStyleSheet(f"color:{C('danger')};")
            self.reply.setText("No labelled sections found — nothing to render.")
            return
        self.approved = True
        self.accept()

    def _send(self):
        note = self.note.toPlainText().strip()
        if not note or self._on_revise is None:
            return
        self.send_btn.setEnabled(False)
        self.send_btn.setText("thinking…")
        self.approve_btn.setEnabled(False)
        self.reply.setVisible(True)
        self.reply.setStyleSheet(f"color:{C('text_muted')};")
        self.reply.setText("Reading your note against the data…")
        self._on_revise(note, self._revised)

    def _revised(self, result):
        """(text, verdict, response, engine) — or None when the call failed."""
        self.send_btn.setEnabled(True)
        self.send_btn.setText("Send to Claude")
        self.approve_btn.setEnabled(True)
        if not result:
            self.reply.setStyleSheet(f"color:{C('danger')};")
            self.reply.setText("That revision request failed — the draft above "
                               "is unchanged. Check the terminal log.")
            return
        text, verdict, response, engine = result
        colors = {"applied": C("success"),
                  "applied_with_changes": C("warning"),
                  "declined": C("danger")}
        labels = {"applied": "APPLIED",
                  "applied_with_changes": "APPLIED WITH CHANGES",
                  "declined": "DECLINED"}
        self.reply.setStyleSheet(f"color:{colors.get(verdict, C('text'))};")
        self.reply.setText(f"{labels.get(verdict, verdict.upper())} — {response}")
        # A declined request leaves the draft as it was, so only repaint the
        # body when something actually changed.
        if verdict != "declined":
            self.body.setPlainText(text)
            self._shown_text = text
        self.note.clear()
        if engine:
            self.status.setText(f"Engine: {engine}")

    def _approve(self):
        """Approve. If the pane is editable and its text has been changed, those
        edits ARE the approval -- parse them here too.

        This used to just accept, so an editable pane had the user's typing
        silently discarded unless they found the separate "Use my text" button:
        you would write a whole discussion, press the obvious button, and get the
        model's draft back. A pane you can type into has to honour what is in it
        no matter which way you approve; the other button is now only a shortcut
        that skips this check.
        """
        if self._parse_fn and self.body.toPlainText() != self._shown_text:
            self._use_mine()          # sets self.edited, or reports and stays open
            return
        self.approved = True
        self.accept()


class HtmlWindow(QDialog):
    """In-app browser pane (QWebEngineView) for local HTML/JS content — Weather
    School and the interactive regional/specialty product outputs. Non-modal so
    it can sit next to a live loop; callers cache one instance per document.
    Only constructed when HAVE_WEBENGINE is True — callers must check and fall
    back to webbrowser.open otherwise."""

    def __init__(self, title, path, parent=None, size=(1280, 860),
                 on_keep=None):
        super().__init__(parent)
        self._path = path
        self._mtime = None
        self._on_keep = on_keep
        self._keep_btn = None
        self.setWindowTitle(title)
        # Same reasoning as ServedPageWindow: a parented QDialog is a TRANSIENT
        # window, so most window managers give it no minimize button and pin it
        # above the main window. The Weather School is read for a long time
        # beside a running job, not dismissed like a dialog — ask for a real
        # top-level window with the full button set and its own taskbar entry.
        # Still parented, so it is destroyed with the main window.
        self.setWindowFlags(Qt.WindowType.Window
                            | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.resize(*size)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        # A document that can be KEPT (the stitched globe: a preview the
        # 3-day sweep will otherwise take) gets one button of chrome. Pages
        # that are already files someone owns (Weather School, kept products)
        # pass no hook and keep the bare pane this window has always been.
        if on_keep is not None:
            bar = QHBoxLayout()
            bar.setContentsMargins(8, 4, 8, 4)
            self._keep_btn = QPushButton("\U0001f4be Save to output folder")
            self._keep_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._keep_btn.setToolTip(
                "Copy this page into your output folder. Until then it lives "
                "in the preview scratch, which is swept after "
                f"{PREVIEW_KEEP_DAYS} days — closing this window does not "
                "delete it, but the sweep eventually will.")
            self._keep_btn.clicked.connect(self._keep_clicked)
            bar.addStretch(1)
            bar.addWidget(self._keep_btn)
            lay.addLayout(bar)
        self._view = QWebEngineView()
        # Persistent profile, so the Weather School's progress survives a
        # restart. self._page is held deliberately — a page whose only
        # reference is the C++ side gets collected out from under the view.
        _prof = _fb_web_profile()
        if _prof is not None and QWebEnginePage is not None:
            self._page = QWebEnginePage(_prof, self._view)
            self._view.setPage(self._page)
        lay.addWidget(self._view, 1)
        # A page that calls window.print() in QtWebEngine does NOT print: the
        # engine emits printRequested and expects the app to do the rendering.
        # Unhandled, the Weather School's Print / PDF button would look broken
        # in the very window most people read it in.
        try:
            self._view.page().printRequested.connect(self._print_requested)
        except Exception:                             # noqa: BLE001
            pass                                      # older Qt: browser path only
        self.reload_page()

    def _print_requested(self):
        """Render the page to a PDF the reader picks the location of.

        The page has to prepare itself first — reveal every lesson, open the
        collapsed math, redraw the canvas labs at paper width — and be put back
        afterwards. That handshake is driven from here rather than left to the
        page's own beforeprint/afterprint, because afterprint fires the moment
        window.print() returns, long before printToPdf has rendered anything.

        FBWS_PRINT.wantAll says which the reader asked for: the topbar button
        sets it (the whole course), a bare Ctrl-P leaves it false (the lesson
        on screen). A page with no FBWS_PRINT at all still prints as-is."""
        self._view.page().runJavaScript(
            "window.FBWS_PRINT ? (window.FBWS_PRINT.wantAll ? 1 : 0) : -1",
            self._print_to_pdf)

    def _print_to_pdf(self, want_all):
        if want_all is None:              # page went away mid-question
            want_all = -1
        page = self._view.page()

        def restore():
            page.runJavaScript("window.FBWS_PRINT && window.FBWS_PRINT.restore()")

        name = "FrostByte-Weather-School.pdf" if want_all == 1 else \
            os.path.splitext(os.path.basename(self._path))[0] + ".pdf"
        path, _ = QFileDialog.getSaveFileName(
            self, "Save as PDF", os.path.join(os.path.expanduser("~"), name),
            "PDF (*.pdf)")
        if not path:
            restore()
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"

        def done(written, ok):
            restore()
            try:
                page.pdfPrintingFinished.disconnect(done)
            except Exception:                         # noqa: BLE001
                pass
            if not ok:
                QMessageBox.warning(self, "Could not save the PDF",
                                    f"Nothing was written to:\n{written}")

        try:
            page.pdfPrintingFinished.connect(done)
        except Exception:                             # noqa: BLE001
            pass
        if want_all >= 0:
            page.runJavaScript("window.FBWS_PRINT.prepare(%s)"
                               % ("true" if want_all == 1 else "false"))
        # Ninety-odd labs redrawing at paper width: let the layout settle
        # before the renderer walks it.
        QTimer.singleShot(600 if want_all == 1 else 250,
                          lambda: page.printToPdf(path))

    def _keep_clicked(self):
        """Hand the current document to the keep hook. The hook returns the
        kept path (or raises), and the button reads ✓ Saved for THIS document
        — set_path re-arms it when a different one swaps in."""
        try:
            kept = self._on_keep(self._path)
        except OSError as e:
            QMessageBox.warning(self, "Could not save",
                                f"Nothing was copied:\n{e}")
            return
        if kept:
            self.set_keep_saved(True)

    def set_keep_saved(self, saved):
        """Reflect whether the current document already lives in the output
        tree — a page opened FROM the tree has nothing left to save, and a
        button offering to save it would imply it is at risk."""
        if self._keep_btn is None:
            return
        self._keep_btn.setText("✓ Saved" if saved
                               else "\U0001f4be Save to output folder")
        self._keep_btn.setEnabled(not saved)

    def set_path(self, path):
        """Point the pane at a DIFFERENT document. Callers that keep one window
        per kind rather than one per file (the interactive Skew-T, which
        repopulates the way the figure viewer does) use this; keying by path
        would otherwise leave a window per sounding open forever."""
        if os.path.abspath(path) != os.path.abspath(self._path):
            self._path = path
            self._mtime = None          # force the load; it is a new document
            # A new document has not been kept, whatever the last one was.
            # Callers that know better (the globe opener, on a path already
            # in the output tree) correct this right after.
            self.set_keep_saved(False)
        self.reload_page()

    def reload_page(self):
        """Load from disk, but only when the file actually changed — so
        re-opening a static page (Weather School) keeps the reader's place,
        while a product run that rewrites its HTML shows the fresh copy."""
        try:
            mtime = os.path.getmtime(self._path)
        except OSError:
            mtime = None
        if mtime is not None and mtime == self._mtime:
            return
        self._mtime = mtime
        self._view.setUrl(QUrl.fromLocalFile(os.path.abspath(self._path)))


class ServedPageWindow(QDialog):
    """In-app browser pane for a page served by a LOCAL SERVER we own, rather
    than a file on disk (HtmlWindow's job) — currently the interactive
    bathymetry map, which needs a live backend to answer depth queries.

    The window owns the server process for its lifetime and kills the whole
    process group when it closes. Anything less leaks a listening socket every
    time the user opens and closes the map, and the orphan outlives the GUI."""

    def __init__(self, title, url, proc, parent=None, size=(1360, 900),
                 bridge=None):
        super().__init__(parent)
        self._proc = proc
        self.setWindowTitle(title)
        # A parented QDialog is a TRANSIENT window: most window managers give
        # it no minimize button and keep it pinned above the main window. This
        # one is not a dialog in spirit — you leave the map open and work
        # beside it — so ask for a real top-level window with the full set of
        # buttons and its own taskbar entry. Still parented, so it is destroyed
        # with the main window.
        self.setWindowFlags(Qt.WindowType.Window
                            | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.resize(*size)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self._view = QWebEngineView()
        lay.addWidget(self._view, 1)
        # Channel BEFORE the page loads: the page's QWebChannel constructor
        # runs on its own load and finds nothing if we register afterwards —
        # the same ordering trap the region picker hit.
        self._bridge = bridge
        if bridge is not None and QWebChannel is not None:
            self._channel = QWebChannel(self._view.page())
            self._channel.registerObject("frostbyte", bridge)
            self._view.page().setWebChannel(self._channel)
        self._view.setUrl(QUrl(url))

    def stop_server(self):
        p, self._proc = self._proc, None
        if p is None or p.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(p.pid, signal.SIGTERM)   # pgid == pid: start_new_session
            else:
                p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    os.killpg(p.pid, signal.SIGKILL)
                else:
                    p.kill()
        except (OSError, ProcessLookupError):
            pass

    def closeEvent(self, ev):
        self.stop_server()
        super().closeEvent(ev)


class WebPageBridge(QObject):
    """QWebChannel endpoint for the one page FrostByte still hosts that has to
    talk back: the interactive bathymetry map (bathy_web), which is a real
    Leaflet app on a local server rather than a picture of one. It calls
    `frostbyte.action(json)` and we re-emit it as a Qt signal, so the page
    never holds a window reference.

    The three picker maps used to come through here too. They are QWidgets
    now (fb_pickmap.py) and hand their catalog entry straight to a slot —
    no channel, no JSON, and no page-ready race to lose a click to.
    """
    acted = pyqtSignal(str)

    @pyqtSlot(str)
    def action(self, payload):
        self.acted.emit(payload)


# small helpers to keep the tab builders readable ----------------------------
def _hrow(parent_layout, spacing=6):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(6, 4, 6, 4)
    h.setSpacing(spacing)
    parent_layout.addWidget(w)
    return h


def _bold(text):
    lab = QLabel(text)
    lab.setStyleSheet("font-weight:bold;")
    return lab


def _section_header(text, hint=None):
    """A card/section title with a cyan accent tick and an optional muted
    plain-English hint line beneath it. Deliberately distinct from the _bold
    row tags (CONUS / ATL / Skew-T …) so a genuine section title stands apart
    from the controls under it. Returns a QWidget ready to add to a layout."""
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(1)
    top = QHBoxLayout()
    top.setContentsMargins(0, 0, 0, 0)
    top.setSpacing(7)
    tick = QFrame()
    tick.setObjectName("AccentTick")
    tick.setFixedSize(3, 15)
    top.addWidget(tick)
    lab = QLabel(text)
    lab.setObjectName("Header")
    top.addWidget(lab)
    top.addStretch(1)
    v.addLayout(top)
    if hint:
        h = QLabel(hint)
        h.setObjectName("SectionHint")
        h.setWordWrap(True)
        v.addWidget(h)
    return w


def _set_valid(entry, state, why=""):
    """Tint a QLineEdit's border by validity: True good, False bad, None
    neutral (blank / still typing). Bad input swaps the tooltip for the
    reason; the field's own tooltip is stashed and restored on recovery."""
    want = "bad" if state is False else ("good" if state is True else "")
    if entry.property("fbValid") != want:
        entry.setProperty("fbValid", want)
        entry.style().unpolish(entry)
        entry.style().polish(entry)
    if entry.property("fbOrigTip") is None:
        entry.setProperty("fbOrigTip", entry.toolTip() or "")
    entry.setToolTip(why if state is False and why
                     else entry.property("fbOrigTip"))


def _friendly_date(text, fmt):
    """Parse loose date input and return it in `fmt`.

    Accepts the canonical form plus common variants (2026-07-30, 20260730,
    7/30, 7/30/2026), the words today / yesterday / tomorrow, and a signed
    day offset like -2 (two days ago). Year-less forms assume this year.
    Returns "" for blank, None when nothing parses."""
    t = (text or "").strip().lower()
    if not t:
        return ""
    from datetime import timedelta as _td
    now = datetime.now(timezone.utc)
    words = {"today": 0, "now": 0, "yesterday": -1, "tomorrow": 1}
    if t in words:
        return (now + _td(days=words[t])).strftime(fmt)
    if re.fullmatch(r"[+-]\d{1,3}", t):
        return (now + _td(days=int(t))).strftime(fmt)
    for f in (fmt, "%Y%m%d", "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y",
              "%m/%d", "%m-%d"):
        try:
            d = datetime.strptime(t, f)
            if "%y" not in f.lower():
                d = d.replace(year=now.year)
            return d.strftime(fmt)
        except ValueError:
            continue
    return None


def _parse_latlon(text):
    """(lat, lon) from '34.1/-84.8', '34.1, -84.8' or '34.1 -84.8'; None if
    the text isn't a plausible coordinate pair."""
    m = re.fullmatch(r"\s*(-?\d{1,2}(?:\.\d+)?)\s*[,/ ]\s*"
                     r"(-?\d{1,3}(?:\.\d+)?)\s*", text or "")
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if -90 <= lat <= 90 and -180 <= lon <= 360:
        return lat, lon
    return None


class _LazyCompleter(QObject):
    """Station autocomplete for a QLineEdit, built on FIRST FOCUS.

    Deliberately lazy: the airport catalog (airportsdata) takes ~1 s to load
    and app startup must stay light, so nothing happens until the user
    actually clicks into the field — then the catalog is built on a worker
    thread (owner._run_ai) and the completer attaches when it lands.

    Items are display strings like "KATL  Hartsfield-Jackson, Atlanta GA";
    matching is case-insensitive CONTAINS (typing a city works as well as a
    code), and a pick writes only the leading code token into the field.

    Once the catalog is in, the field also live-validates (_set_valid): a
    known code (or, when allow_latlon, a coordinate pair) tints good, a
    string no catalog code starts with tints bad, a partial prefix stays
    neutral. Before the catalog loads nothing is judged."""

    def __init__(self, entry, build_items, owner, allow_latlon=None):
        super().__init__(entry)
        self._entry = entry
        self._build = build_items
        self._owner = owner
        self._started = False
        self._codes = None
        self._prefixes = None
        # Default: fields whose placeholder mentions lat/lon accept pairs.
        if allow_latlon is None:
            allow_latlon = "lat" in (entry.placeholderText() or "").lower()
        self._allow_latlon = allow_latlon
        entry.installEventFilter(self)
        entry.textChanged.connect(self._validate)

    def eventFilter(self, obj, ev):
        if not self._started and ev.type() == QEvent.Type.FocusIn:
            self._started = True
            self._owner._run_ai(self._safe_build, self._attach)
        return False

    def _safe_build(self):
        try:
            return self._build() or []
        except Exception:                              # noqa: BLE001
            return []

    def _attach(self, items):
        if not items:
            return
        comp = QCompleter(items, self._entry)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        comp.setMaxVisibleItems(12)
        comp.activated.connect(self._picked)
        self._entry.setCompleter(comp)
        # Codes for live validation: exact set + every prefix (so partially
        # typed codes stay neutral rather than flashing bad per keystroke).
        self._codes = {i.split(" ")[0].upper() for i in items}
        self._prefixes = {c[:n] for c in self._codes
                          for n in range(1, len(c) + 1)}
        self._validate(self._entry.text())

    def _validate(self, text):
        if self._codes is None:
            return                                    # catalog not in yet
        t = (text or "").strip().upper()
        if not t:
            _set_valid(self._entry, None)
            return
        if self._allow_latlon and _parse_latlon(t) is not None:
            _set_valid(self._entry, True)
            return
        # Leading-K forgiveness both ways: the sounding catalog stores bare
        # codes (ABR) yet users type ICAO (KABR), and vice versa.
        cands = {t}
        if t.startswith("K"):
            cands.add(t[1:])
        else:
            cands.add("K" + t)
        if cands & self._codes:
            _set_valid(self._entry, True)
        elif cands & self._prefixes:
            _set_valid(self._entry, None)             # still typing
        else:
            _set_valid(self._entry, False,
                       "No station matches this — try a code (KATL) or "
                       "start typing a city name and pick from the list."
                       + ("\nA lat/lon pair like 34.1/-84.8 also works."
                          if self._allow_latlon else ""))

    def _picked(self, text):
        code = (text or "").split(" ")[0].strip()
        if code:
            # The completer inserts the full display string first; overwrite
            # with just the code once its own insertion has run.
            QTimer.singleShot(0, lambda: self._entry.setText(code))


def _airport_items():
    """US/CA METAR-ish airports as completer strings (sector_map's catalog)."""
    import sector_map as SM
    codes, names, _lats, _lons = SM._airport_catalog()
    return [f"{c}  {n}" for c, n in zip(codes, names)]


def _route_airport_items():
    """Worldwide METAR-ish airports, for the cross-section waypoint fields.

    Those fields feed cross_section.py, which resolves any ICAO through the AWC
    station lookup and cuts great-circle legs anywhere GFS reaches — and the
    route map is now a world map, so a drawn route can write YPPH into the End
    box. Validating that box against the US/CA catalog tinted it bad for a
    waypoint the picker itself had just chosen."""
    import sector_map as SM
    codes, names, _lats, _lons = SM._airport_catalog("world")
    return [f"{c}  {n}" for c, n in zip(codes, names)]


def _world_airport_items():
    """Worldwide ICAO catalog for the Astro field. astro.py resolves any ICAO
    on the planet via airportsdata, so validating this field against the US/CA
    METAR catalog flashed red on every foreign code (LEPA, YSSY, EGLL, ...)
    that the product itself was perfectly happy to render."""
    import airportsdata
    apts = airportsdata.load("ICAO")
    return [f"{code}  {a.get('name', '')} — {a.get('city', '')}, "
            f"{a.get('country', '')}"
            for code, a in sorted(apts.items())]


def _sounding_items():
    """Radiosonde sites + the ~1300 BUFKIT forecast sites from
    skewt_raob_sites.py / skewt_fcst_sites.py, radiosonde tagged (with the
    hours it launches at) so both networks are typeable and it's clear which
    ones an observed request can actually answer."""
    import sector_map as SM
    try:
        obs, _regions = SM.load_skewt_raob_sites()
    except Exception:                                  # noqa: BLE001
        obs = {}
    items = [f"{code}  {city} — radiosonde" + (f" {cyc}Z" if cyc else "")
             for code, (_la, _lo, city, _ic, cyc) in sorted(obs.items())]
    try:
        fcst, _regions = SM.load_skewt_fcst_sites()
        items += [f"{code}  {city}"
                  for code, (_la, _lo, city, _ic) in sorted(fcst.items())
                  if code not in obs]
    except Exception:                                  # noqa: BLE001
        pass
    return items


# Engines offered for the city 7-day AI discussion: (label, backend, model id).
# "Automatic" is fb_llm's own resolution — local first when it is installed,
# Claude otherwise. Naming an engine PINS it: fb_llm treats an explicit backend
# as an instruction and does not fall through, which is what makes running the
# same forecast through two of these a real comparison rather than a coin toss.
CITY7_ENGINES = (
    ("Automatic", None, None),
    ("Local model (offline)", "local", None),
    ("Claude Opus 5", "claude", "claude-opus-5"),
    ("Claude Opus 4.8", "claude", "claude-opus-4-8"),
    ("Claude Sonnet 5", "claude", "claude-sonnet-5"),
    ("Claude Haiku 4.5", "claude", "claude-haiku-4-5-20251001"),
)


def _engine_choice(label):
    """(backend, model_id) for a CITY7_ENGINES label; (None, None) if unknown."""
    for lbl, be, mid in CITY7_ENGINES:
        if lbl == label:
            return be, mid
    return None, None


def _combo(values=None, default=None, width=None, editable=False, on_change=None):
    cb = QComboBox()
    cb.setEditable(editable)
    if values:
        cb.addItems([str(v) for v in values])
    if default is not None:
        cb.setCurrentText(str(default))
    if width:
        cb.setFixedWidth(width)
    if on_change:
        cb.currentTextChanged.connect(on_change)
    return cb


def _grouped_picker(groups, group_width=96, item_width=190, popup_width=300,
                    glossary=None):
    """Two-stage product picker: a category combo driving a product combo,
    so long product menus stay short. `groups` is an ordered {category:
    [labels]} dict. Returns (cat_cb, prod_cb, set_groups); call
    set_groups(new_dict) to swap the whole catalog in place (the forecast
    card's region switch). The closed product box stays narrow — the popup
    list is widened so long labels read in full.

    `glossary` maps product label -> plain-English sentence; each popup item
    and the closed box get that sentence as a tooltip so a newcomer can hover
    a jargon product and learn what it shows. Defaults to the module-wide
    PLAIN_ENGLISH dict, so none of the ~9 existing call sites need to change;
    labels absent from the dict simply get no tooltip (same as before)."""
    gloss = PLAIN_ENGLISH if glossary is None else glossary
    cat = _combo(list(groups), width=group_width)
    prod = _combo(width=item_width)
    prod.view().setMinimumWidth(popup_width)
    state = {'groups': dict(groups)}

    def _repop(g):
        cur = prod.currentText()
        items = state['groups'].get(g, [])
        prod.blockSignals(True)
        prod.clear()
        prod.addItems(items)
        for i, it in enumerate(items):
            tip = gloss.get(it, "")
            if tip:
                prod.setItemData(i, tip, Qt.ItemDataRole.ToolTipRole)
        if cur in items:
            prod.setCurrentText(cur)
        prod.blockSignals(False)
        prod.setToolTip(gloss.get(prod.currentText(), ""))

    cat.currentTextChanged.connect(_repop)
    prod.currentTextChanged.connect(
        lambda t: prod.setToolTip(gloss.get(t, "")))

    def set_groups(new_groups):
        state['groups'] = dict(new_groups)
        curg = cat.currentText()
        cat.blockSignals(True)
        cat.clear()
        cat.addItems(list(new_groups))
        if curg in new_groups:
            cat.setCurrentText(curg)
        cat.blockSignals(False)
        _repop(cat.currentText())

    _repop(cat.currentText())
    return cat, prod, set_groups


def _entry(placeholder="", width=None, text=None, password=False):
    e = QLineEdit()
    if placeholder:
        e.setPlaceholderText(placeholder)
    if width:
        e.setFixedWidth(width)
    if text is not None:
        e.setText(str(text))
    if password:
        e.setEchoMode(QLineEdit.EchoMode.Password)
    return e


def _btn(text, on_click, width=None, kind="accent"):
    b = QPushButton(text)
    if kind == "outline":
        b.setObjectName("Outline")
    b.clicked.connect(on_click)
    # Use a MINIMUM width (not fixed) so bold labels like "Generate" can't get
    # clipped to "enerat" when the requested width is smaller than the text.
    if width:
        b.setMinimumWidth(width)
    return b


def _menu_btn(text, items, on_pick, width=None, kind="accent"):
    """A push-button that drops down a menu instead of firing one action.

    `items` is a list of (label, value) pairs; `on_pick(value)` runs when an
    item is chosen. Styled exactly like a normal _btn so it blends into the
    card, with the QMenu themed via the app QSS.
    """
    b = QPushButton(text)
    if kind == "outline":
        b.setObjectName("Outline")
    menu = QMenu(b)
    for label, value in items:
        act = menu.addAction(label)
        act.triggered.connect(lambda _checked=False, v=value: on_pick(v))
    b.setMenu(menu)
    b._fb_menu = menu          # keep a ref so it isn't GC'd
    if width:
        b.setMinimumWidth(width)
    return b


def _switch(text, width=None):
    c = QCheckBox(text)
    if width:
        c.setMinimumWidth(width)
    return c


def _load_pixmap(path):
    """Load `path` into a QPixmap, falling back to PIL for anything Qt's built-in
    loader chokes on. Returns a non-null QPixmap, or None if the load failed."""
    pix = QPixmap(path)
    if not pix.isNull():
        return pix
    try:
        img = Image.open(path).convert("RGBA")
        data = img.tobytes("raw", "RGBA")
        qimg = QImage(data, img.width, img.height, QImage.Format.Format_RGBA8888)
        return QPixmap.fromImage(qimg)
    except Exception:
        return None


# ============================================================================
# ProductPreviewWindow — a standalone, non-modal window showing the products of
# ONE script run. tropical_atl.py & friends emit many maps per run (cone,
# spaghetti, shear, closeup…); rather than dropping a single slide onto the
# Preview tab, each run pops one of these so you can page through EVERY product
# with ‹ ›, and GIS-export / reveal the one on screen. Clicking a georeferenced
# map offers point products, exactly like the Preview tab.
# ============================================================================
class ProductPreviewWindow(QWidget):
    _cascade = 0

    def __init__(self, owner, title, paths):
        super().__init__(owner, Qt.WindowType.Window)
        self.owner = owner
        self._paths = list(paths)
        self._idx = 0
        self._run_title = title or "Products"
        self.setObjectName("Surface")
        self.setStyleSheet(build_stylesheet())     # theme independent of parent
        self.resize(1100, 780)
        self.setMinimumSize(560, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # --- nav / action bar ------------------------------------------------
        bar = QFrame()
        bar.setObjectName("Inset")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(8, 4, 8, 4)
        bl.setSpacing(6)
        self.prev_btn = _btn("‹", self._prev, width=34)
        self.prev_btn.setToolTip("Previous product")
        self.counter = QLabel("0 / 0")
        self.counter.setFixedWidth(66)
        self.counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.next_btn = _btn("›", self._next, width=34)
        self.next_btn.setToolTip("Next product")
        self.name_lbl = QLabel("")
        self.name_lbl.setObjectName("Muted")
        self.gis_btn = _btn("⤓ GIS", self._gis, width=66, kind="outline")
        self.gis_btn.setToolTip("Export this map as GeoTIFF + KMZ + world file "
                                "(for QGIS / Google Earth)")
        self.explain_btn = _btn("✨ Explain", self._explain, width=88,
                                kind="outline")
        self.explain_btn.setToolTip(
            "Have Claude read this chart and explain what's on it, in plain "
            "language. Uses your Anthropic API key (a few cents).")
        self.folder_btn = _btn("📁 Folder", self._folder, width=88, kind="outline")
        self.folder_btn.setToolTip("Open the folder for this product, with the "
                                   "file selected")
        # One run, one decision: a stack of products (cone + spaghetti + shear +
        # closeup) is worth keeping or it isn't, and paging through four windows
        # pressing Save four times is not a choice anyone wants to make.
        self.save_btn = _btn("💾 Save all", self._save_all, width=96,
                             kind="outline")
        self.save_btn.setToolTip("Keep every product from this run: copy them "
                                 "into your output folder")
        self.save_btn.setVisible(bool(owner._preview_paths(paths)))
        bl.addWidget(self.prev_btn)
        bl.addWidget(self.counter)
        bl.addWidget(self.next_btn)
        bl.addSpacing(8)
        bl.addWidget(self.name_lbl, 1)
        bl.addWidget(self.explain_btn)
        bl.addWidget(self.gis_btn)
        bl.addWidget(self.save_btn)
        bl.addWidget(self.folder_btn)
        root.addWidget(bar)

        # --- image -----------------------------------------------------------
        self.label = PreviewLabel("")
        self.label.on_map_click = self._on_map_click
        root.addWidget(self.label, 1)

        # Cascade successive windows so a multi-basin run doesn't stack exactly.
        off = (ProductPreviewWindow._cascade % 6) * 30
        ProductPreviewWindow._cascade += 1
        try:
            g = owner.geometry()
            self.move(g.x() + 60 + off, g.y() + 60 + off)
        except Exception:
            pass

        self._render()

    # -- paging --------------------------------------------------------------
    def _prev(self):
        if self._idx > 0:
            self._idx -= 1
            self._render()

    def _next(self):
        if self._idx < len(self._paths) - 1:
            self._idx += 1
            self._render()

    def _current(self):
        if 0 <= self._idx < len(self._paths):
            return self._paths[self._idx]
        return None

    def _render(self):
        n = len(self._paths)
        path = self._current()
        self.counter.setText(f"{self._idx + 1} / {n}" if n else "0 / 0")
        self.prev_btn.setEnabled(self._idx > 0)
        self.next_btn.setEnabled(self._idx < n - 1)
        if not path:
            self.label.clear_source("No product on screen.")
            self.name_lbl.setText("")
            self.gis_btn.setEnabled(False)
            self.explain_btn.setEnabled(False)
            self.folder_btn.setEnabled(False)
            self.setWindowTitle(f"FrostByte — {self._run_title}")
            return
        self.name_lbl.setText(os.path.basename(path))
        pix = _load_pixmap(path)
        if pix is None:
            self.label.clear_source(f"Preview failed: {path}")
        else:
            self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.label.set_source(pix)
        clickable = os.path.exists(path + ".geo.json")
        self.label.setCursor(Qt.CursorShape.PointingHandCursor if clickable
                             else Qt.CursorShape.ArrowCursor)
        self.label.setToolTip(
            "Click anywhere on the map for a point forecast (plume / meteogram)"
            if clickable else "")
        self.gis_btn.setEnabled(clickable)
        # Explain needs a readable image, not a georeference — so it is live for
        # every product here. It is the one AI feature the bundled local model
        # cannot serve (text-only), hence the explicit "vision" task kind.
        self.explain_btn.setEnabled(os.path.exists(path) and fb_ai is not None
                                    and fb_ai.available("vision"))
        self.folder_btn.setEnabled(os.path.exists(path))
        self.setWindowTitle(
            f"FrostByte — {self._run_title}  ·  {os.path.basename(path)} "
            f"({self._idx + 1}/{n})")

    # -- actions -------------------------------------------------------------
    def _gis(self):
        self.owner._run_gis_export(self._current())

    def _explain(self):
        path = self._current()
        self.owner.explain_image(path, f"{self._run_title} — "
                                       f"{os.path.basename(path)}" if path else "")

    def _folder(self):
        path = self._current()
        if path and os.path.exists(path):
            self.owner._reveal_in_file_browser(path)

    def _save_all(self):
        """Keep this run's whole stack. The window then works off the kept
        copies, so Folder and GIS land in the output tree from here on."""
        kept = []
        for i, path in enumerate(self._paths):
            if not self.owner._is_preview_path(path):
                continue
            try:
                self._paths[i] = self.owner._keep_preview(path)
                kept.append(self._paths[i])
            except OSError as e:
                self.owner._error(f"Could not save to your output folder:\n{e}")
                break
        if kept:
            self.owner._last_product_batch = (self._run_title, list(self._paths))
            self.save_btn.setText("✓ Saved")
            self.save_btn.setEnabled(False)
            self.owner._flash_status(
                f"💾 Saved {len(kept)} product(s) to "
                f"{os.path.dirname(kept[0])}")
            self._render()

    def _on_map_click(self, fx, fy):
        ll = self.owner._latlon_from_sidecar(self._current(), fx, fy)
        if ll is not None:
            self.owner._show_point_inspect_menu(*ll)

    def keyPressEvent(self, ev):
        k = ev.key()
        if k in (Qt.Key.Key_Left, Qt.Key.Key_PageUp):
            self._prev()
        elif k in (Qt.Key.Key_Right, Qt.Key.Key_PageDown):
            self._next()
        elif k == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        self.owner._forget_popup(self)
        super().closeEvent(ev)


# ============================================================================
# Main window
# ============================================================================
class AddWatchDialog(QDialog):
    """Save a location watch at a clicked lat/lon: name + up to 3 threshold
    rules + a forecast window. Rules fire desktop notifications when the cron
    checker (watch_locations.sh) sees them cross."""
    OPS = [">", "<", ">=", "<="]

    def __init__(self, lat, lon, parent=None):
        super().__init__(parent)
        self.lat, self.lon = lat, lon
        self.setWindowTitle("Add location watch")
        self.resize(560, 360)
        import location_watch as lw
        self._lw = lw
        g = QGridLayout(self)
        hemi = (f"{abs(lat):.3f}°{'N' if lat >= 0 else 'S'}, "
                f"{abs(lon):.3f}°{'E' if lon >= 0 else 'W'}")
        row = 0
        title = QLabel(f"Watch a point forecast at  {hemi}")
        title.setStyleSheet(f"color:{C('cyan')}; font-weight:bold;")
        g.addWidget(title, row, 0, 1, 4); row += 1
        g.addWidget(QLabel("Name"), row, 0)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("e.g. Home, Cabin, Airport")
        g.addWidget(self.name_edit, row, 1, 1, 3); row += 1
        g.addWidget(QLabel("Forecast window (hours)"), row, 0)
        self.hours_edit = QLineEdit("48")
        self.hours_edit.setFixedWidth(70)
        g.addWidget(self.hours_edit, row, 1); row += 1
        g.addWidget(QLabel("Notify me when…"), row, 0, 1, 4); row += 1

        var_items = ["— (unused)"] + [f"{lab}" for (lab, _u, _f) in lw.VARS.values()]
        self._var_keys = [None] + list(lw.VARS.keys())
        self._units = [""] + [u for (_l, u, _f) in lw.VARS.values()]
        self.rule_rows = []
        for _ in range(3):
            var_cb = _combo(var_items, width=150)
            op_cb = _combo(self.OPS, width=60)
            val_edit = QLineEdit(); val_edit.setFixedWidth(80)
            unit_lbl = QLabel("")
            var_cb.currentIndexChanged.connect(
                lambda idx, u=unit_lbl: u.setText(self._units[idx] if 0 <= idx < len(self._units) else ""))
            g.addWidget(var_cb, row, 0); g.addWidget(op_cb, row, 1)
            g.addWidget(val_edit, row, 2); g.addWidget(unit_lbl, row, 3)
            self.rule_rows.append((var_cb, op_cb, val_edit)); row += 1

        btns = QHBoxLayout()
        btns.addWidget(_btn("Manage existing…", self._manage, width=130, kind="outline"))
        btns.addStretch(1)
        btns.addWidget(_btn("Cancel", self.reject, width=80, kind="outline"))
        btns.addWidget(_btn("Save watch", self._save, width=110))
        g.addLayout(btns, row, 0, 1, 4)

    def _save(self):
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Add watch", "Please give the watch a name.")
            return
        try:
            hours = max(1, min(156, int(self.hours_edit.text().strip() or "48")))
        except ValueError:
            QMessageBox.warning(self, "Add watch", "Hours must be a whole number.")
            return
        rules = []
        for var_cb, op_cb, val_edit in self.rule_rows:
            idx = var_cb.currentIndex()
            key = self._var_keys[idx] if 0 <= idx < len(self._var_keys) else None
            if not key:
                continue
            txt = val_edit.text().strip()
            if not txt:
                continue
            try:
                rules.append((key, op_cb.currentText(), float(txt)))
            except ValueError:
                QMessageBox.warning(self, "Add watch",
                                    f"'{txt}' isn't a number for {var_cb.currentText()}.")
                return
        if not rules:
            QMessageBox.warning(self, "Add watch", "Add at least one threshold rule.")
            return
        w = self._lw.add_watch(name, self.lat, self.lon, rules, hours)
        QMessageBox.information(
            self, "Watch saved",
            f"Watching '{w['name']}' at {w['lat']:.3f}, {w['lon']:.3f} with "
            f"{len(w['rules'])} rule(s).\n\nEnable hourly checks under "
            f"“Manage existing…” to get desktop alerts.")
        self.accept()

    def _manage(self):
        ManageWatchesDialog(self).exec()


class ManageWatchesDialog(QDialog):
    """List / remove saved watches, run a check now, and enable or disable the
    hourly cron that fires notifications."""
    CRON_MARK = "watch_locations.sh"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Location watches")
        self.resize(640, 440)
        import location_watch as lw
        self._lw = lw
        self._script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "watch_locations.sh")
        v = QVBoxLayout(self)
        self._list_area = QScrollArea(); self._list_area.setWidgetResizable(True)
        self._list_area.setObjectName("Inset")
        v.addWidget(self._list_area, 1)
        self._cron_lbl = QLabel("")
        self._cron_lbl.setObjectName("Muted")
        v.addWidget(self._cron_lbl)
        row = QHBoxLayout()
        row.addWidget(_btn("Check now", self._check_now, width=100, kind="outline"))
        row.addStretch(1)
        self._cron_btn = _btn("Enable hourly alerts", self._toggle_cron, width=170)
        row.addWidget(self._cron_btn)
        row.addWidget(_btn("Close", self.accept, width=80, kind="outline"))
        v.addLayout(row)
        self._refresh()

    def _refresh(self):
        inner = QWidget(); il = QVBoxLayout(inner)
        il.setContentsMargins(6, 6, 6, 6); il.setSpacing(6)
        il.setAlignment(Qt.AlignmentFlag.AlignTop)
        watches = self._lw.list_watches()
        if not watches:
            il.addWidget(QLabel("No watches yet — click a map and choose "
                                "“Watch this location…”."))
        for w in watches:
            roww = QFrame(); roww.setObjectName("Inset")
            hl = QHBoxLayout(roww); hl.setContentsMargins(8, 4, 8, 4)
            rules = ", ".join(self._lw._rule_label(r) for r in w["rules"])
            lbl = QLabel(f"<b>{w['name']}</b>  ({w['lat']:.2f}, {w['lon']:.2f}, "
                         f"{w['hours']} h)<br><span style='color:#8a94a6'>{rules}</span>")
            hl.addWidget(lbl, 1)
            hl.addWidget(_btn("Remove", lambda _=False, wid=w["id"]: self._remove(wid),
                              width=80, kind="outline"))
            il.addWidget(roww)
        self._list_area.setWidget(inner)
        self._update_cron_state()

    def _remove(self, wid):
        self._lw.remove_watch(wid)
        self._refresh()

    def _check_now(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            res = subprocess.run(
                [sys.executable, os.path.join(os.path.dirname(self._script),
                                              "location_watch.py"), "check"],
                capture_output=True, text=True, timeout=120)
            out = (res.stdout or "").strip() or "(no watches)"
        except Exception as e:                       # noqa: BLE001
            out = f"check failed: {e}"
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(self, "Watch check", out)

    # --- scheduled checks (user-initiated persistent config) ---
    # Was hardwired to crontab, which on Windows meant a button that looked
    # live and raised when pressed. fb_platform reports whether ANY scheduler
    # is drivable and implements cron / schtasks behind one call.
    _TASK_NAME = "FrostByteLocationWatch"

    def _cron_installed(self):
        if fb_platform is None or not fb_platform.can_schedule():
            return False
        try:
            if fb_platform.scheduler() == "cron":
                cur = subprocess.run(["crontab", "-l"], capture_output=True,
                                     text=True)
                return self.CRON_MARK in (cur.stdout or "")
            r = subprocess.run(["schtasks", "/Query", "/TN", self._TASK_NAME],
                               capture_output=True, text=True,
                               creationflags=fb_platform.NO_WINDOW)
            return r.returncode == 0
        except Exception:                            # noqa: BLE001
            return False

    def _update_cron_state(self):
        # No scheduler on this OS: say so plainly and disable, rather than
        # offering a control that can only fail.
        if fb_platform is None or not fb_platform.can_schedule():
            self._cron_btn.setEnabled(False)
            self._cron_btn.setText("Hourly alerts unavailable")
            why = (fb_platform.why_no_scheduler() if fb_platform else
                   "Scheduling isn't available on this system.")
            self._cron_btn.setToolTip(why)
            self._cron_lbl.setText(why + "  Manual checks still work.")
            return
        on = self._cron_installed()
        self._cron_btn.setEnabled(True)
        self._cron_btn.setText("Disable hourly alerts" if on else "Enable hourly alerts")
        where = ("cron job running watch_locations.sh"
                 if fb_platform.scheduler() == "cron" else
                 "Windows scheduled task")
        self._cron_lbl.setText(
            "Hourly background checks are ON — desktop alerts will fire when a "
            "rule crosses." if on else
            f"Background checks are OFF. Enable to get desktop alerts hourly "
            f"(installs a {where}).")

    def _toggle_cron(self):
        if fb_platform is None or not fb_platform.can_schedule():
            return
        if fb_platform.scheduler() != "cron":
            self._toggle_task_scheduler()
            return
        on = self._cron_installed()
        line = f"0 * * * * {self._script}"
        if on:
            if QMessageBox.question(self, "Disable alerts",
                                    "Remove the hourly watch cron job?") \
                    != QMessageBox.StandardButton.Yes:
                return
            try:
                cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
                kept = [ln for ln in (cur.stdout or "").splitlines()
                        if self.CRON_MARK not in ln]
                subprocess.run(["crontab", "-"], input="\n".join(kept) + "\n", text=True)
            except Exception as e:                   # noqa: BLE001
                QMessageBox.warning(self, "Cron", f"Could not update crontab:\n{e}")
        else:
            if QMessageBox.question(
                    self, "Enable alerts",
                    f"Install this hourly cron job?\n\n{line}") \
                    != QMessageBox.StandardButton.Yes:
                return
            try:
                cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
                existing = (cur.stdout or "") if cur.returncode == 0 else ""
                new = existing.rstrip("\n") + ("\n" if existing.strip() else "") + line + "\n"
                subprocess.run(["crontab", "-"], input=new, text=True)
            except Exception as e:                   # noqa: BLE001
                QMessageBox.warning(self, "Cron", f"Could not update crontab:\n{e}")
        self._update_cron_state()

    def _toggle_task_scheduler(self):
        """Windows half of the same toggle, via fb_platform (schtasks)."""
        on = self._cron_installed()
        verb = "Remove" if on else "Install"
        if QMessageBox.question(
                self, f"{verb} alerts",
                f"{verb} the hourly FrostByte location-watch task?") \
                != QMessageBox.StandardButton.Yes:
            return
        if on:
            ok, msg = fb_platform.unschedule(self._TASK_NAME)
        else:
            ok, msg = fb_platform.schedule_hourly(self._TASK_NAME, self._script)
        if not ok:
            QMessageBox.warning(self, "Scheduled task", msg)
        self._update_cron_state()


class ManageBatchesDialog(QDialog):
    """Build named sets of products and have the machine render them on a timer.

    THE JOB THIS DOES. A morning routine is a dozen products, each set up and
    launched by hand, every day, before you can look at any of them. A batch
    records those runs once and replays them unattended, so the maps are
    already in the output folder when you sit down.

    HOW A STEP GETS IN. Only by running the product first, then pressing "Add
    last run". That is deliberate: a batch step is the exact command the app
    just spawned (see fb_recipes for why commands and not picker state), and
    the honest way to record one is to watch a real run produce it. It also
    means every step in a batch is something the user has already seen work.

    SCHEDULING is delegated to fb_platform, which implements cron on Linux and
    schtasks on Windows behind one call, and reports when a machine has neither
    -- in which case the batch still runs fine from the Run now button.
    """

    # One scheduler entry per batch, tagged with the batch name so several can
    # coexist and each can be removed independently.
    TASK_PREFIX = "FrostByteBatch"

    def __init__(self, parent):
        super().__init__(parent)
        self.owner = parent
        self.setWindowTitle("Scheduled batches")
        self.resize(660, 520)
        v = QVBoxLayout(self)

        intro = QLabel(
            "A batch is a set of products the app renders for you, in order, "
            "with no one at the keyboard.\n\n"
            "Run a product the way you want it, then come back here and press "
            "Add last run — the batch replays that exact run. Give the batch a "
            "time and your machine renders it daily.")
        intro.setWordWrap(True)
        intro.setObjectName("Muted")
        v.addWidget(intro)

        v.addWidget(_bold("Batches"))
        self.batch_list = QListWidget()
        self.batch_list.currentItemChanged.connect(lambda *_: self._refresh_steps())
        v.addWidget(self.batch_list, 1)

        row = _hrow(v)
        row.addWidget(_btn("New batch…", self._new_batch, width=110))
        row.addWidget(_btn("Add last run", self._add_last_run, width=120))
        row.addWidget(_btn("Schedule…", self._set_schedule, width=110))
        row.addWidget(_btn("Run now", self._run_now, width=100))
        row.addStretch(1)
        rm = _btn("Remove batch", self._remove_batch, width=120)
        rm.setStyleSheet(f"background:{C('surface_high')};")
        row.addWidget(rm)

        v.addWidget(_bold("Steps in the selected batch"))
        self.step_list = QListWidget()
        v.addWidget(self.step_list, 1)

        row2 = _hrow(v)
        self.sched_lbl = QLabel("")
        self.sched_lbl.setObjectName("Muted")
        row2.addWidget(self.sched_lbl, 1)
        row2.addWidget(_btn("Remove step", self._remove_step, width=110,
                            kind="outline"))
        row2.addWidget(_btn("Close", self.accept, width=90, kind="outline"))

        self._reload()

    # --- data ------------------------------------------------------------
    def _batches(self):
        try:
            return fb_recipes.list_batches()
        except Exception:                               # noqa: BLE001
            return []

    def _selected(self):
        item = self.batch_list.currentItem()
        if item is None:
            return None
        return fb_recipes.get_batch(item.data(Qt.ItemDataRole.UserRole))

    def _reload(self, keep=None):
        keep = keep or (self.batch_list.currentItem().data(Qt.ItemDataRole.UserRole)
                        if self.batch_list.currentItem() else None)
        self.batch_list.clear()
        for b in self._batches():
            n = len(b["steps"])
            item = QListWidgetItem("{}   —   {} product{}, {}".format(
                b["name"], n, "" if n == 1 else "s",
                fb_recipes.describe_schedule(b.get("schedule"))))
            item.setData(Qt.ItemDataRole.UserRole, b["name"])
            self.batch_list.addItem(item)
            if b["name"] == keep:
                self.batch_list.setCurrentItem(item)
        if self.batch_list.currentItem() is None and self.batch_list.count():
            self.batch_list.setCurrentRow(0)
        self._refresh_steps()

    def _refresh_steps(self):
        self.step_list.clear()
        batch = self._selected()
        if batch is None:
            self.sched_lbl.setText(
                "No batch selected." if self.batch_list.count()
                else "No batches yet — press New batch to make one.")
            return
        for s in batch["steps"]:
            self.step_list.addItem(s.get("title") or "step")
        if not batch["steps"]:
            hint = QListWidgetItem(
                "(empty — run a product, then press Add last run)")
            hint.setFlags(Qt.ItemFlag.NoItemFlags)
            self.step_list.addItem(hint)
        self.sched_lbl.setText("This batch runs {}.".format(
            fb_recipes.describe_schedule(batch.get("schedule"))))

    # --- actions ---------------------------------------------------------
    def _new_batch(self):
        name, ok = QInputDialog.getText(
            self, "New batch",
            "Name this batch (for example: Morning brief).")
        name = name.strip() if ok else ""
        if not name:
            return
        if fb_recipes.get_batch(name) is not None:
            QMessageBox.information(self, "Batch exists",
                                    f"There is already a batch called “{name}”.")
            return
        try:
            fb_recipes.upsert_batch(name, [], None)
        except Exception as e:                          # noqa: BLE001
            QMessageBox.warning(self, "Batches", f"Could not create it:\n{e}")
            return
        self._reload(keep=name)

    def _add_last_run(self):
        batch = self._selected()
        if batch is None:
            QMessageBox.information(self, "Add last run",
                                    "Select a batch first (or create one).")
            return
        command = getattr(self.owner, "_last_run_command", None)
        if not command:
            QMessageBox.information(
                self, "Nothing to add",
                "Nothing has been run yet this session.\n\nRun the product the "
                "way you want it in the batch, then come back and press Add "
                "last run — the batch replays that exact run.")
            return
        title = getattr(self.owner, "_last_run_title", None) or "step"
        steps = list(batch["steps"])
        steps.append({"title": title, "command": list(command)})
        try:
            fb_recipes.upsert_batch(batch["name"], steps, batch.get("schedule"))
        except Exception as e:                          # noqa: BLE001
            QMessageBox.warning(self, "Batches", f"Could not save it:\n{e}")
            return
        self._reload(keep=batch["name"])

    def _remove_step(self):
        batch = self._selected()
        row = self.step_list.currentRow()
        if batch is None or row < 0 or row >= len(batch["steps"]):
            return
        steps = list(batch["steps"])
        steps.pop(row)
        try:
            fb_recipes.upsert_batch(batch["name"], steps, batch.get("schedule"))
        except Exception as e:                          # noqa: BLE001
            QMessageBox.warning(self, "Batches", f"Could not save it:\n{e}")
            return
        self._reload(keep=batch["name"])

    def _remove_batch(self):
        batch = self._selected()
        if batch is None:
            return
        if QMessageBox.question(
                self, "Remove batch",
                f"Remove the batch “{batch['name']}”?\n\nIts schedule is removed "
                f"too. Products already rendered are not touched.") \
                != QMessageBox.StandardButton.Yes:
            return
        # Pull the scheduler entry BEFORE the record goes, or the machine keeps
        # firing a batch that no longer exists (fb_batch would exit 2 daily).
        self._unschedule(batch["name"])
        try:
            fb_recipes.delete_batch(batch["name"])
        except Exception as e:                          # noqa: BLE001
            QMessageBox.warning(self, "Batches", f"Could not remove it:\n{e}")
        self._reload()

    def _run_now(self):
        """Run the batch through the same headless runner the scheduler uses,
        so Run now tests the real thing rather than a GUI-only shortcut."""
        batch = self._selected()
        if batch is None:
            return
        if not batch["steps"]:
            QMessageBox.information(self, "Empty batch",
                                    "This batch has no products in it yet.")
            return
        try:
            subprocess.Popen(self._runner_argv(batch["name"]),
                             cwd=fb_paths.BASE_DIR,
                             start_new_session=(os.name == "posix"))
        except Exception as e:                          # noqa: BLE001
            QMessageBox.warning(self, "Batches", f"Could not start it:\n{e}")
            return
        QMessageBox.information(
            self, "Batch started",
            f"“{batch['name']}” is rendering in the background.\n\n"
            f"It writes to your normal output folder and posts a desktop "
            f"notification when it finishes. Progress is logged to:\n"
            f"{os.path.join(fb_recipes.config_dir(), 'batch.log')}")

    # --- scheduling ------------------------------------------------------
    def _runner_argv(self, name):
        return [sys.executable,
                os.path.join(fb_paths.BASE_DIR, "fb_batch.py"),
                "--batch", name]

    def _task_name(self, name):
        # schtasks names cannot contain path separators; keep it conservative.
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", name)[:40] or "batch"
        return f"{self.TASK_PREFIX}_{safe}"

    def _unschedule(self, name):
        if fb_platform is None or not fb_platform.can_schedule():
            return
        try:
            fb_platform.unschedule(self._task_name(name),
                                   marker=self._task_name(name))
        except Exception:                               # noqa: BLE001
            pass

    def _set_schedule(self):
        batch = self._selected()
        if batch is None:
            return
        if fb_platform is None or not fb_platform.can_schedule():
            why = (fb_platform.why_no_scheduler() if fb_platform else
                   "Scheduling isn't available on this system.")
            QMessageBox.information(
                self, "Scheduling unavailable",
                f"{why}\n\nRun now still works, and so does running "
                f"fb_batch.py from a terminal.")
            return

        current = batch.get("schedule") if isinstance(batch.get("schedule"), dict) else {}
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Schedule “{batch['name']}”")
        dv = QVBoxLayout(dlg)
        lab = QLabel(
            "Render this batch once a day, at this local time.\n\n"
            "Pick a time when the machine is on and awake — a scheduled run "
            "that the computer sleeps through is simply skipped.")
        lab.setWordWrap(True)
        dv.addWidget(lab)
        trow = _hrow(dv)
        hour = QSpinBox(); hour.setRange(0, 23); hour.setValue(int(current.get("hour", 6)))
        minute = QSpinBox(); minute.setRange(0, 59); minute.setValue(int(current.get("minute", 0)))
        minute.setSingleStep(5)
        trow.addWidget(QLabel("Time")); trow.addWidget(hour)
        trow.addWidget(QLabel(":")); trow.addWidget(minute)
        trow.addStretch(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        # A third option, because "stop running this daily" is a thing the user
        # needs and is not the same as cancelling the dialog.
        off = buttons.addButton("Turn off", QDialogButtonBox.ButtonRole.DestructiveRole)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        off.clicked.connect(lambda: dlg.done(2))
        dv.addWidget(buttons)

        result = dlg.exec()
        if result == 2:                                  # Turn off
            self._unschedule(batch["name"])
            fb_recipes.set_batch_schedule(batch["name"], None)
            self._reload(keep=batch["name"])
            return
        if result != QDialog.DialogCode.Accepted:
            return

        hh, mm = hour.value(), minute.value()
        # Quote for the shell: cron runs the line through /bin/sh, and both the
        # install path and a batch name can contain spaces.
        argv = self._runner_argv(batch["name"])
        command = (" ".join(shlex.quote(a) for a in argv) if os.name == "posix"
                   else subprocess.list2cmdline(argv))
        ok, msg = fb_platform.schedule_daily(
            self._task_name(batch["name"]), command, hh, mm,
            marker=self._task_name(batch["name"]))
        if not ok:
            QMessageBox.warning(self, "Schedule", msg)
            return
        fb_recipes.set_batch_schedule(batch["name"], {"hour": hh, "minute": mm})
        self._reload(keep=batch["name"])
        QMessageBox.information(self, "Scheduled", msg)


class CommandPalette(QDialog):
    """Ctrl+K global product search.

    A frameless search field over a results list. Typing fuzzy-scores every
    entry in the app's product index (label + plain-English gloss + everyday
    synonyms); the empty state shows Recents then a curated Common set. Enter
    reveals-and-arms the product in its tab (navigates + sets the pickers +
    flashes it); Ctrl+Enter runs it immediately. The palette itself never runs
    scripts — it calls back into the owner's `on_choose(entry, launch)`.
    """

    FLOOR = 12.0            # minimum fuzzy score to show a typed match

    def __init__(self, parent, index, on_choose, on_ai=None):
        super().__init__(parent)
        self._index = index
        self._on_choose = on_choose
        # Optional natural-language fallback: on_ai(query, done_cb) hands the
        # query to Claude off-thread and calls done_cb(entries, note). None when
        # no API key is configured, in which case the palette behaves exactly as
        # it always has.
        self._on_ai = on_ai
        self._ai_busy = False
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.Dialog)
        self.setModal(True)
        self.setObjectName("PaletteRoot")
        self.setMinimumWidth(560)

        root = QFrame(self)
        root.setObjectName("Card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(8)

        self.search = QLineEdit()
        self.search.setObjectName("PaletteSearch")
        self.search.setPlaceholderText(
            "Search maps: try flooding, tornado, muggy, aurora, ham radio…"
            if on_ai is None else
            "Search maps, or just describe what you want to see…")
        self.search.setClearButtonEnabled(True)
        v.addWidget(self.search)

        self.results = QListWidget()
        self.results.setObjectName("Palette")
        self.results.setUniformItemSizes(False)
        self.results.setMinimumHeight(360)
        v.addWidget(self.results)

        hint = QLabel("Enter — open & set up   •   Ctrl+Enter — run now   •   "
                      "Esc — close   •   args work: “skewt KFFC”, “meso 09W”")
        hint.setObjectName("Faint")
        v.addWidget(hint)

        self.search.textChanged.connect(self._refilter)
        self.results.itemActivated.connect(lambda _it: self._choose(False))
        # Keep typing focus in the search box; route arrows/enter to the list.
        self.search.installEventFilter(self)

    # -- population --------------------------------------------------------
    def open_fresh(self):
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._refilter("")
        self.search.setFocus()

    def _add_header(self, text):
        it = QListWidgetItem(text)
        it.setFlags(Qt.ItemFlag.NoItemFlags)      # non-selectable caption
        f = it.font(); f.setBold(True); f.setPointSizeF(f.pointSizeF() - 0.5)
        it.setFont(f)
        it.setForeground(QColor(C("text_faint")))
        self.results.addItem(it)

    def _add_entry(self, entry):
        it = QListWidgetItem()
        it.setData(Qt.ItemDataRole.UserRole, entry)
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 5, 8, 5)
        lay.setSpacing(1)
        title = QLabel(entry["title"])
        title.setStyleSheet(f"color:{C('text')}; font-weight:bold;")
        sub_txt = entry.get("plain") or entry.get("sub", "")
        sub = QLabel(f"{entry['sub']}  —  {sub_txt}" if sub_txt else entry["sub"])
        sub.setStyleSheet(f"color:{C('text_faint')}; font-size:10px;")
        sub.setWordWrap(False)
        lay.addWidget(title)
        lay.addWidget(sub)
        it.setSizeHint(w.sizeHint())
        self.results.addItem(it)
        self.results.setItemWidget(it, w)

    def _first_selectable(self):
        for i in range(self.results.count()):
            it = self.results.item(i)
            if it.flags() & Qt.ItemFlag.ItemIsSelectable:
                return i
        return -1

    def _refilter(self, text=""):
        self.results.clear()
        q = (text or "").strip()
        if not q:
            by_title = {e["title"]: e for e in self._index}
            recents = [by_title[t] for t in getattr(self.parent(), "_recent_products", [])
                       if t in by_title]
            if recents:
                self._add_header("RECENT")
                for e in recents[:6]:
                    self._add_entry(e)
            self._add_header("COMMON")
            seen = {e["title"] for e in recents[:6]}
            for t in COMMON_PRODUCTS:
                if t in by_title and t not in seen:
                    self._add_entry(by_title[t])
        else:
            # Trailing tokens may be ARGUMENTS ("skewt KFFC", "meso 09W"):
            # score every entry on the best of the query with 0/1/2 trailing
            # tokens stripped, so an argument never sinks its own product.
            toks = q.split()
            variants = [q] + [" ".join(toks[:-n])
                              for n in (1, 2) if len(toks) > n]
            scored = [(max(_fuzzy_score(v, e) for v in variants), e)
                      for e in self._index]
            scored = [(s, e) for s, e in scored if s >= self.FLOOR]
            scored.sort(key=lambda se: se[0], reverse=True)
            # Word matching can only find products you can already NAME. When
            # the query reads like a question, hoist the AI row to the top and
            # preselect it, because the word matches below are noise: scoring a
            # sentence lights up half the catalog on filler words ("in", "the",
            # "storms") and does so with a HIGH top score, so neither score nor
            # match count separates a description from a product name.
            natural = self._on_ai is not None and _looks_like_a_question(q, scored)
            if not scored and self._on_ai is None:
                self._add_header("No matches — try a simpler word (rain, storm, snow, sun)")
            if natural:
                self._add_ai_row(q, preselect=True)
                if scored:
                    self._add_header("WORD MATCHES")
            for _s, e in scored[:12 if natural else 30]:
                self._add_entry(e)
            if self._on_ai is not None and not natural:
                self._add_ai_row(q)
            if natural:
                return                      # AI row is already the selection
        idx = self._first_selectable()
        if idx >= 0:
            self.results.setCurrentRow(idx)

    def _add_ai_row(self, query, preselect=False):
        it = QListWidgetItem()
        it.setData(Qt.ItemDataRole.UserRole, {"__ai__": True, "query": query})
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 5, 8, 5)
        lay.setSpacing(1)
        title = QLabel(f"✨  Ask Claude:  “{query}”")
        title.setStyleSheet(f"color:{C('cyan')}; font-weight:bold;")
        sub = QLabel("Describe what you want to see and Claude picks the charts")
        sub.setStyleSheet(f"color:{C('text_faint')}; font-size:10px;")
        lay.addWidget(title)
        lay.addWidget(sub)
        it.setSizeHint(w.sizeHint())
        self.results.addItem(it)
        self.results.setItemWidget(it, w)
        if preselect:
            self.results.setCurrentRow(self.results.count() - 1)

    def _add_note(self, text):
        """A wrapped, non-selectable caption line (Claude's note above picks)."""
        it = QListWidgetItem()
        it.setFlags(Qt.ItemFlag.NoItemFlags)
        w = QLabel(text)
        w.setWordWrap(True)
        w.setContentsMargins(8, 4, 8, 6)
        w.setStyleSheet(f"color:{C('text_muted')}; font-size:11px;")
        w.setFixedWidth(self.results.width() - 24 if self.results.width() > 60
                        else 520)
        it.setSizeHint(w.sizeHint())
        self.results.addItem(it)
        self.results.setItemWidget(it, w)

    def _ask_ai(self, query):
        """Hand the query to the owner's AI router and show a waiting state."""
        if self._on_ai is None or self._ai_busy:
            return
        self._ai_busy = True
        self.results.clear()
        self._add_header(f"ASKING CLAUDE — “{query}”")
        self._add_note("Reading your question against the product catalog…")
        self._on_ai(query, self._show_ai_results)

    def _show_ai_results(self, entries, note):
        """Owner callback (GUI thread) with resolved index entries + a note."""
        self._ai_busy = False
        # Closed (Esc) while the request was in flight — nothing to paint into.
        if not self.isVisible():
            return
        self.results.clear()
        self._add_header("CLAUDE'S PICKS")
        if note:
            self._add_note(note)
        if not entries:
            self._add_note("No usable match came back. Try naming a variable "
                           "(CAPE, shear, rainfall) or a plain word (flooding, "
                           "snow, wind).")
        for e in entries:
            self._add_entry(e)
        idx = self._first_selectable()
        if idx >= 0:
            self.results.setCurrentRow(idx)

    # -- interaction -------------------------------------------------------
    def _move(self, step):
        n = self.results.count()
        if not n:
            return
        row = self.results.currentRow()
        for _ in range(n):
            row = (row + step) % n
            it = self.results.item(row)
            if it.flags() & Qt.ItemFlag.ItemIsSelectable:
                self.results.setCurrentRow(row)
                return

    def _choose(self, launch):
        it = self.results.currentItem()
        if it is None or not (it.flags() & Qt.ItemFlag.ItemIsSelectable):
            return
        entry = it.data(Qt.ItemDataRole.UserRole)
        if entry is None:
            return
        # The AI row isn't a product — it re-populates this palette in place,
        # so the dialog must stay open.
        if entry.get("__ai__"):
            self._ask_ai(entry.get("query", ""))
            return
        args = self._trailing_args(self.search.text(), entry)
        self.accept()
        # Defer so the dialog is fully closed before we drive the main window.
        QTimer.singleShot(0, lambda: self._on_choose(entry, launch, args))

    def _trailing_args(self, query, entry):
        """Peel trailing tokens that played no part in matching `entry` —
        they're arguments ("skewt KFFC" -> "KFFC"). A token is peeled only
        while (a) at least one token remains, (b) the remainder still names
        the product on its own, and (c) the token isn't part of the
        product's own vocabulary. At most 3 tokens (a lat/lon pair is 2)."""
        toks = (query or "").split()
        kw = entry.get("kw") or set()
        args = []
        while len(toks) > 1 and len(args) < 3:
            t = toks[-1].lower()
            if t in kw:
                break
            if _fuzzy_score(" ".join(toks[:-1]), entry) < self.FLOOR:
                break
            args.insert(0, toks.pop())
        return " ".join(args)

    def eventFilter(self, obj, ev):
        if obj is self.search and ev.type() == QEvent.Type.KeyPress:
            key = ev.key()
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                self._move(1 if key == Qt.Key.Key_Down else -1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                launch = bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier)
                self._choose(launch)
                return True
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(obj, ev)


class WeatherLauncherApp(QMainWindow):
    # Marshals an arbitrary callable onto the GUI thread (replaces tk .after(0)).
    sig_invoke = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("FrostByte")
        self._apply_default_geometry()

        self.sig_invoke.connect(lambda fn: fn())
        self._runners = set()          # keep ScriptRunner refs alive
        self._ai_workers = set()       # keep in-flight AiWorker threads alive
        self._explain_dlg = None       # the one reusable ExplainDialog
        atexit.register(self._kill_all_jobs)   # belt-and-braces vs. closeEvent
        self._deck_web_page = None     # interactive copy of the slide on screen
        self._viewer = None            # the one reusable InteractiveViewer
        self._interactive_switches = []   # every switch onto the same mode
        self._saved_look_combos = []   # every combo onto the Saved-look choice

        # EUMETSAT bring-your-own-key credentials.
        self.eumetsat_key = ""
        self.eumetsat_secret = ""
        self.eumetsat_regions = set()
        # Anthropic bring-your-own-key (optional) for AI weather briefings.
        self.anthropic_key = ""
        self.briefing_model = "claude-opus-5"
        # Background satellite pre-fetch. OFF by default: it is real background
        # bandwidth on someone else's connection, so it stays a deliberate
        # opt-in rather than something an install turns on for you.
        self.goes_prefetch_enabled = False
        self._prefetch_stop = threading.Event()
        self._load_settings()
        # Resume warming if the user opted in on a previous run. Daemon thread,
        # no Qt calls, so it can start before the window is up without blocking
        # the UI coming together.
        if self.goes_prefetch_enabled:
            self._start_prefetch_worker()

        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(6)

        # Global product search bar — a click (or Ctrl+K) opens the command
        # palette that searches every map/plot by plain-English keyword. Sits
        # above the tabs so it's the first thing a newcomer sees; styled to
        # read as a search field rather than a button (#SearchBar QSS).
        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(6)
        self._search_bar = QPushButton("\U0001F50D   Search maps, storms, radar…        Ctrl+K")
        self._search_bar.setObjectName("SearchBar")
        self._search_bar.setCursor(Qt.CursorShape.PointingHandCursor)
        self._search_bar.clicked.connect(self._open_palette)
        search_row.addWidget(self._search_bar, 1)
        # Presets sit beside the search bar rather than in Settings: a preset is
        # something you reach for while setting up a product, and a control you
        # have to leave the product tab to find is a control nobody uses. The
        # menu is rebuilt on every open (aboutToShow) so a preset saved a moment
        # ago is in the list without any refresh plumbing.
        self._presets_btn = QPushButton("★  Presets")
        self._presets_btn.setObjectName("Outline")
        self._presets_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._presets_btn.setToolTip(
            "Save the way every picker is set right now under a name, and put "
            "it all back later in one click.")
        self._presets_menu = QMenu(self._presets_btn)
        self._presets_menu.aboutToShow.connect(self._rebuild_presets_menu)
        self._presets_btn.setMenu(self._presets_menu)
        self._presets_btn.setEnabled(fb_recipes is not None)
        search_row.addWidget(self._presets_btn)
        outer.addLayout(search_row)

        # Jump-to chips: the user's recent products (padded with the curated
        # QUICKSTART_PRODUCTS on a fresh install). Populated in _refresh_chips()
        # once the product index exists — a click reveals the tab and arms the
        # pickers but deliberately does NOT run, so a stray click can't fire a
        # job (and the forecaster still gets to set the hour/model first).
        chip_host = QWidget()
        self._chip_bar = QHBoxLayout(chip_host)
        self._chip_bar.setContentsMargins(2, 0, 2, 0)
        self._chip_bar.setSpacing(6)
        outer.addWidget(chip_host)

        # The window keeps the native OS title bar (minimize / maximize /
        # close); no in-app title strip is drawn above the tabs.
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)

        # Build tab pages. Every tab except Preview wraps its content in a
        # QScrollArea so the window's minimum height is driven by the scroll
        # viewport (small), NOT by the tallest tab's full content (Regional
        # Maps alone wants ~770 px, which — stacked on the Jobs dock — pushed
        # the whole window taller than a 1080 p screen and hung it off the
        # bottom). Content now scrolls when the window is short and shows in
        # full when it's tall. Setup methods keep adding to _tab_pages[name]'s
        # layout unchanged — that entry is the inner content widget.
        # Preview is deliberately NOT wrapped: its animation-refit logic
        # measures the live pane and it wants to fill every pixel.
        # Satellite & Radar IS wrapped like the rest even though its embedded
        # map panels want to fill the window -- widgetResizable still grows
        # the page to the viewport, so they DO fill; what the wrap prevents is
        # the page's large minimum reaching the window. A window whose
        # minimum height exceeds the screen makes the window manager drop the
        # native maximize button entirely (measured: unwrapped pushed the
        # window minimum to 1079x1093 vs 835x681).
        # No "Regional Maps" here any more: the launcher merged into the
        # Mesoanalysis tab as its Products sub-tab (setup_mesoanalysis_tab
        # builds the sub-tab scaffolding, and still registers the launcher's
        # content under _tab_pages["Regional Maps"] — that key names the
        # saved-picker state file's widgets, so it survives the merge).
        self._tab_pages = {}
        for name in ("State Maps", "Mesoanalysis",
                     "Satellite & Radar", "Specialty Plots",
                     "Preview", "Utilities", "Guides", "Settings"):
            host = QWidget()
            host_lay = QVBoxLayout(host)
            host_lay.setContentsMargins(0, 0, 0, 0)
            if name in ("Preview", "Mesoanalysis"):
                # Not wrapped, for the same reason: both want every pixel.
                # Preview's animation refit measures the live pane, and
                # Mesoanalysis's Browse view IS a big map -- a scroll viewport
                # would cap the chart at the viewport height and put a
                # scrollbar beside it. Its Products sub-page carries its OWN
                # scroll area instead (see setup_mesoanalysis_tab).
                host_lay.setContentsMargins(8, 8, 8, 8)
                content = host                     # used directly, no scroll
            else:
                scroll = QScrollArea()
                scroll.setWidgetResizable(True)    # content tracks viewport width
                content = QWidget()
                QVBoxLayout(content).setContentsMargins(8, 8, 8, 8)
                scroll.setWidget(content)
                host_lay.addWidget(scroll)
            # Qt reads a lone "&" as an Alt-mnemonic marker ("Satellite &
            # Radar" would render as "Satellite Radar" with R underlined), so
            # escape it for display; _tab_name() un-escapes for lookups.
            self.tabs.addTab(host, name.replace("&", "&&"))
            self._tab_pages[name] = content

        # --- Animation player state ---
        self._anim_frames = []      # display-scaled frames for the current box
        self._anim_paths = []       # source PNGs (full res) for refits
        self._anim_box = QSize(0, 0)
        self._anim_idx = 0
        self._anim_playing = False
        self._anim_fps = 5
        self._anim_mp4 = ""
        self._anim_mp4_note = ""
        self._anim_dir = ""

        # --- Result deck --------------------------------------------------
        # Every finished job result (static image, animation, or text) becomes
        # a slide instead of overwriting the pane, so concurrent jobs (e.g. a
        # satellite loop + a TC product) no longer clobber each other. The
        # top-of-preview ‹ › bar pages through them.
        self._results = []          # list of result descriptors (dicts)
        self._result_idx = -1       # index of the slide currently on screen
        self._deck_max = 12         # keep the newest N; oldest ages out

        # Static image products pop out into their own per-run window(s) rather
        # than the tab deck. Keep live refs so they aren't GC'd, plus the last
        # batch so "⧉ Products" can reopen it after it's been closed.
        self._product_popups = []
        self._last_product_batch = None    # (title, [paths])

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._anim_advance)
        # Debounced refit: rescale a loaded loop to the preview pane whenever
        # the pane's size changes (maximize, tab first shown, drag-resize).
        self._anim_refit_token = 0
        self._anim_refit_timer = QTimer(self)
        self._anim_refit_timer.setSingleShot(True)
        self._anim_refit_timer.timeout.connect(self._anim_refit)

        self._build_preview_tab()

        # --- Jobs dock -------------------------------------------------------
        jobs_header = QHBoxLayout()
        self._jobs_toggle = QPushButton()
        self._jobs_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._jobs_toggle.setStyleSheet(self._jobs_toggle_style(C("cyan")))
        self._jobs_toggle.clicked.connect(self._toggle_jobs_dock)
        jobs_header.addWidget(self._jobs_toggle)
        jobs_header.addStretch(1)
        # The Interactive toggle lives in the Storm Tracker row (built later in
        # setup_specialty_plots_tab); it's created there and stored on self.
        # One level up from the file: the product's own folder, holding every
        # dated run of it. This used to open the ROOT of the output tree and be
        # called "Open output folder", which is what people pressed when they
        # wanted their map — and the root is a hundred product folders none of
        # which is obviously theirs. The map itself is 📁 Find my map on the
        # Preview deck; this is the browse-around button, and says so.
        parent_btn = _btn("📁 Parent product folder",
                          self._open_parent_product_folder,
                          width=196, kind="outline")
        parent_btn.setToolTip(
            "Open the product folder for the result on screen — one level up "
            "from the map, so you see every dated run of that product. Nothing "
            "on screen: the product of your most recent saved result.\n"
            "For the map itself, use 📁 Find my map on the Preview deck; for the "
            "whole tree, Settings → Output folder → Open folder.")
        jobs_header.addWidget(parent_btn)
        jobs_header.addWidget(_btn("Clear finished", self._clear_finished_jobs,
                                   width=120, kind="outline"))
        # Bundled documentation — always one click away on every tab.
        jobs_header.addWidget(_btn("📕 User Guide", self._open_user_guide,
                                   width=120, kind="outline"))
        jobs_header.addWidget(_btn("📐 Theory & Math", self._open_theory,
                                   width=140, kind="outline"))
        outer.addLayout(jobs_header)

        # Always-on plain-English helper strip: shows what the currently
        # selected analysis/forecast product actually maps to, in one sentence,
        # so the jargon label above it stops being a mystery. Wired to the
        # *_map_type combos after the tabs are built (see _install_product_helper).
        self._pe_helper = QLabel(self._PE_HELPER_DEFAULT)
        self._pe_helper.setObjectName("HelperStrip")
        self._pe_helper.setWordWrap(True)
        outer.addWidget(self._pe_helper)

        self._jobs_scroll = QScrollArea()
        self._jobs_scroll.setWidgetResizable(True)
        self._jobs_scroll.setFixedHeight(230)
        self._jobs_scroll.setObjectName("Inset")
        dock = QWidget()
        self._jobs_layout = QVBoxLayout(dock)
        self._jobs_layout.setContentsMargins(6, 6, 6, 6)
        self._jobs_layout.setSpacing(6)
        self._jobs_hint = QLabel("No jobs yet — launch anything and it shows up here "
                                 "with its own progress bar and terminal.")
        self._jobs_hint.setStyleSheet(f"color:{C('text_faint')};")
        self._jobs_hint.setWordWrap(True)
        self._jobs_layout.addWidget(self._jobs_hint)
        self._jobs_layout.addStretch(1)
        self._jobs_scroll.setWidget(dock)
        outer.addWidget(self._jobs_scroll)

        self._job_cards = []
        self._job_max = 12
        self._set_jobs_collapsed(self._jobs_collapsed, save=False)

        self.setStyleSheet(build_stylesheet())
        self._init_tab_text_colors()

        # Before the tabs: the Generate buttons built below bind the handler
        # they find now, so the "used it" wrappers have to be in place first.
        self._install_recent_tracking()
        self.setup_state_maps_tab()
        # Mesoanalysis FIRST: it builds the Browse/Products sub-tab scaffolding
        # and registers the Products page as _tab_pages["Regional Maps"], which
        # setup_regional_maps_tab then fills.
        self.setup_mesoanalysis_tab()
        self.setup_regional_maps_tab()
        self.setup_sat_radar_tab()
        self.setup_specialty_plots_tab()
        self.setup_utilities_tab()
        self.setup_guides_tab()
        self.setup_settings_tab()

        # --- Navigation modernization wiring (all widgets now exist) ---------
        self._palette = None            # lazily built CommandPalette
        self._product_index = self._build_product_index()
        self._install_product_helper()
        self._apply_tab_icons()
        # Ctrl+K opens the global product search from anywhere in the window.
        self._palette_sc = QShortcut(QKeySequence("Ctrl+K"), self)
        self._palette_sc.activated.connect(self._open_palette)

        self._refresh_chips()
        # Every AI-gated control starts disabled unless a key is configured.
        self._refresh_ai_controls()
        # Restore last session's picker selections (combos/switches/station
        # fields) so regulars pick up exactly where they left off.
        self._restore_ui_state()
        self._reset_slow_startup_bird()
        # Sweep unsaved renders from previous sessions. Daemon thread, no Qt:
        # a scratch sweep is never a reason the window is slow to come up.
        threading.Thread(target=self._sweep_preview_scratch, daemon=True).start()

    # ----------------------------------------------------------------------
    # Preview tab (static image / animation player)
    # ----------------------------------------------------------------------
    def _build_preview_tab(self):
        page = self._tab_pages["Preview"]
        lay = page.layout()
        # Imagery wants every pixel: drop the shared 8px page padding down to a
        # sliver (the frame draws its own border, so it still reads as inset).
        lay.setContentsMargins(2, 2, 2, 2)
        frame = QFrame()
        frame.setObjectName("Surface")
        frame.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                            f"border:2px solid {C('accent')}; border-radius:10px; }}")
        self.preview_area = frame
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(4, 4, 4, 4)

        # --- Result deck nav bar: page through concurrent job results -------
        deck_bar = QFrame()
        deck_bar.setObjectName("Inset")
        dbl = QHBoxLayout(deck_bar)
        dbl.setContentsMargins(6, 3, 6, 3)
        dbl.setSpacing(6)
        # Always-available clickable basemap: drops a locator into the deck so
        # you can pick a point (briefing / meteogram / plume / gauge / watch)
        # WITHOUT having to render a product first just to get a map to click.
        self.deck_locator_btn = _btn("📍 Pick a point ▾", self._pick_locator_region,
                                     width=146, kind="outline")
        self.deck_locator_btn.setToolTip(
            "Open a clickable basemap (CONUS or World), then click anywhere on it "
            "to run a point product there (weather briefing, meteogram, GEFS "
            "plume, river gauge, or watch a location) — no need to make a product "
            "first")
        # Rendered products open in their own pop-out window; this reopens the
        # most recent run's window after it's been closed.
        self.deck_popout_btn = _btn("⧉ Products", self._reopen_last_products,
                                    width=104, kind="outline")
        self.deck_popout_btn.setToolTip("Reopen the most recent run's products in "
                                        "their own pop-out window")
        self.deck_popout_btn.setEnabled(False)
        self.deck_prev_btn = _btn("‹", self._result_prev, width=34)
        self.deck_prev_btn.setToolTip("Previous result (older)")
        self.deck_counter = QLabel("0 / 0")
        self.deck_counter.setFixedWidth(66)
        self.deck_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.deck_next_btn = _btn("›", self._result_next, width=34)
        self.deck_next_btn.setToolTip("Next result (newer)")
        self.deck_title = QLabel("")
        self.deck_title.setStyleSheet(f"color:{C('text_muted')};")
        self.deck_gis_btn = _btn("⤓ GIS", self.on_export_gis, width=66,
                                 kind="outline")
        self.deck_gis_btn.setToolTip("Export this map as GeoTIFF + KMZ + world "
                                     "file (for QGIS / Google Earth)")
        self.deck_gis_btn.setEnabled(False)
        # AI read of the chart on screen. Enabled only when an Anthropic key is
        # configured — the feature is optional and never a dead button.
        self.deck_explain_btn = _btn("✨ Explain", self.on_explain_map, width=88,
                                     kind="outline")
        self.deck_explain_btn.setEnabled(False)
        # Opens the file browser at the exact per-product/date subfolder holding
        # THIS slide's file (…/output/<product>/<YYYYMMDD>/), selecting the file
        # itself where the OS supports it — no more hunting from the root. Named
        # for the question people were actually asking when they pressed the
        # bottom bar's folder button and got a wall of product folders.
        self.deck_folder_btn = _btn("📁 Find my map", self._find_my_output,
                                    width=140, kind="outline")
        self.deck_folder_btn.setToolTip("Open the folder for this result — the "
                                        "specific product/date subfolder, with "
                                        "the file selected")
        self.deck_folder_btn.setEnabled(False)
        # The browser-side copy of the result on screen, for the products that
        # write one (the Skew-T, the meteograms, the plume and track pages).
        # It belongs here rather than beside the button that PLOTS the product:
        # this bar is where you act on the thing you are looking at, and the
        # interactive copy is the same sounding, not a second run.
        self.deck_web_btn = _btn("🌐 Interactive", self._open_deck_web,
                                 width=118, kind="outline")
        self.deck_web_btn.setVisible(False)
        # Renders land in the preview scratch; this is what puts one in the
        # output folder. Hidden entirely when preview-first is off — then a
        # render is already saved and a Save button would be a lie.
        self.deck_save_btn = _btn("💾 Save", self._save_current_result,
                                  width=84, kind="outline")
        self.deck_save_btn.setToolTip(
            "Keep this result: copy it into your output folder "
            "(product/date subfolder). Until you do, it lives in the preview "
            "scratch and is swept after a few days.")
        self.deck_save_btn.setEnabled(False)
        self.deck_close_btn = _btn("✕ this", self._result_remove_current,
                                   width=66, kind="outline")
        self.deck_close_btn.setToolTip("Remove the slide currently on screen")
        self.deck_clear_btn = _btn("Clear all", self._result_clear,
                                   width=80, kind="outline")
        self.deck_clear_btn.setToolTip("Drop every result slide")
        dbl.addWidget(self.deck_locator_btn)
        dbl.addWidget(self.deck_popout_btn)
        dbl.addSpacing(10)
        dbl.addWidget(self.deck_prev_btn)
        dbl.addWidget(self.deck_counter)
        dbl.addWidget(self.deck_next_btn)
        dbl.addSpacing(8)
        dbl.addWidget(self.deck_title, 1)
        dbl.addWidget(self.deck_explain_btn)
        dbl.addWidget(self.deck_gis_btn)
        dbl.addWidget(self.deck_web_btn)
        dbl.addWidget(self.deck_save_btn)
        dbl.addWidget(self.deck_folder_btn)
        dbl.addWidget(self.deck_close_btn)
        dbl.addWidget(self.deck_clear_btn)
        self._deck_bar = deck_bar
        fl.addWidget(deck_bar)

        self.preview_label = PreviewLabel(("Map preview will appear here.\n\n"
                            "Runs that make several products (e.g. a hurricane stack) "
                            "open in their own pop-out window;\n"
                            "⧉ Products reopens the last one."))
        self.preview_label.on_resized = self._anim_schedule_refit
        self.preview_label.on_map_click = self._on_preview_map_click

        # Text products (alerts, discussions, METAR/TAF …) get their own pane:
        # a QLabel just clips everything past the frame, so a long alert list
        # was unreadable below the fold. Read-only, so it scrolls and the text
        # can still be selected and copied.
        self.preview_text = QPlainTextEdit()
        self.preview_text.setReadOnly(True)
        self.preview_text.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        _pf = QFont("DejaVu Sans Mono")
        _pf.setStyleHint(QFont.StyleHint.Monospace)
        _pf.setPointSize(10)
        self.preview_text.setFont(_pf)
        self.preview_text.setStyleSheet(
            f"QPlainTextEdit {{ background:{C('surface')}; color:{C('text')}; "
            f"border:none; }}")

        # One pane visible at a time: the image/animation label, or the text
        # view. Stacked (not shown/hidden in place) so the label keeps its full
        # geometry for the animation refit math.
        self.preview_stack = QStackedWidget()
        self.preview_stack.addWidget(self.preview_label)
        self.preview_stack.addWidget(self.preview_text)
        fl.addWidget(self.preview_stack, 1)

        # Animation control bar (hidden until a loop loads).
        self.anim_controls = QFrame()
        self.anim_controls.setObjectName("Inset")
        acl = QHBoxLayout(self.anim_controls)
        acl.setContentsMargins(6, 4, 6, 4)
        self.play_btn = _btn("▶ Play", self._anim_toggle, width=84)
        acl.addWidget(self.play_btn)
        self.frame_count_label = QLabel("0/0")
        self.frame_count_label.setFixedWidth(46)
        acl.addWidget(self.frame_count_label)
        self.scrub = QSlider(Qt.Orientation.Horizontal)
        self.scrub.setRange(0, 1)
        self.scrub.valueChanged.connect(self._anim_scrub)
        acl.addWidget(self.scrub, 1)
        self.loop_check = _switch("Loop")
        self.loop_check.setChecked(True)
        acl.addWidget(self.loop_check)
        acl.addWidget(QLabel("Speed"))
        self.fps_slider = QSlider(Qt.Orientation.Horizontal)
        self.fps_slider.setRange(1, 30)
        self.fps_slider.setValue(5)
        self.fps_slider.setFixedWidth(92)
        self.fps_slider.valueChanged.connect(self._anim_set_fps)
        acl.addWidget(self.fps_slider)
        self.fps_label = QLabel("5 fps")
        self.fps_label.setFixedWidth(52)
        acl.addWidget(self.fps_label)
        self.mp4_btn = _btn("Open MP4", self._anim_open_mp4, width=90, kind="outline")
        acl.addWidget(self.mp4_btn)
        # The loop as a file you can send someone. An MP4 loses per-frame
        # control and a folder of PNGs loses the ordering and the timing;
        # this keeps both, in one file, with no player to install.
        self.loop_html_btn = _btn("🌐 Save loop", self._anim_save_html,
                                  width=110, kind="outline")
        self.loop_html_btn.setToolTip(
            "Save this loop as a single self-contained web page — scrub, step, "
            "rock, and blink any two frames against each other. Works with no "
            "network and nothing installed, so it can be emailed as-is.")
        acl.addWidget(self.loop_html_btn)
        fl.addWidget(self.anim_controls)
        self.anim_controls.setVisible(False)

        # (The product reading guides used to float here on the preview frame;
        # they now have their own buttons on the Guides tab — see setup_guides_tab.)
        lay.addWidget(frame, 1)
        self._update_deck_nav()

    def _show_guide(self, base, title):
        """Pop an illustrated RGB reading guide (pages built by make_rgb_guides.py /
        make_ntmicro_guide.py into GUIDES/). Non-modal so it can sit next to a live
        loop; one cached dialog per guide."""
        pages = _guide_pages(base)
        if not any(os.path.exists(p) for p in pages):
            # radiowx and bathy are typeset from docs/guides/*.tex in the
            # user-guide style; make_styled_guides.py rebuilds both and
            # installs the PDF + page PNGs into GUIDES/ itself.
            builder = ("make_styled_guides.py" if base in ("radiowx", "bathy")
                       else "make_band_guides.py" if base.startswith("band")
                       else "make_rgb_guides.py")
            self._info("Guide not built yet",
                       "The guide images are missing.\n\nBuild them once with:\n"
                       f"    python {builder}\n\n"
                       f"They land in {GUIDES_DIR}.")
            return
        dlgs = getattr(self, "_guide_dlgs", None)
        if dlgs is None:
            dlgs = self._guide_dlgs = {}
        dlg = dlgs.get(base)
        if dlg is None:
            dlg = dlgs[base] = GuideDialog(title, pages, _guide_pdf(base), self)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _show_html(self, path, title, key=None):
        """Open a local HTML/JS document in an in-app HtmlWindow (one cached
        window per key, like the guide dialogs). Falls back to the system
        browser when the env lacks QtWebEngine, so HTML products never hard-
        require the bindings."""
        if not os.path.exists(path):
            self._info(f"{title} not found",
                       f"The page is missing from the app folder.\n\n"
                       f"Expected it at:\n    {path}")
            return
        if HAVE_WEBENGINE:
            wins = getattr(self, "_html_wins", None)
            if wins is None:
                wins = self._html_wins = {}
            key = key or path
            win = wins.get(key)
            if win is None:
                win = wins[key] = HtmlWindow(title, path, self)
            else:
                win.setWindowTitle(title)
                win.set_path(path)
            win.show()
            # show() on an already-minimized window leaves it minimized, so
            # re-clicking the card would look like nothing happened. Clear only
            # the minimized bit, which restores a maximized window as maximized.
            if win.isMinimized():
                win.setWindowState(win.windowState()
                                   & ~Qt.WindowState.WindowMinimized)
            win.raise_()
            win.activateWindow()
            return
        try:
            opened = webbrowser.open(pathlib.Path(path).resolve().as_uri())
        except Exception:
            opened = False
        if not opened:
            self._info("Couldn't open a browser",
                       "No web browser could be launched. Open this file "
                       f"manually:\n    {path}")

    def _open_weather_school(self):
        """Weather School course page — in-app when QtWebEngine is present,
        default browser otherwise. Works offline from the installed app tree:
        one HTML file plus the JPEGs in GUIDES/school-img/ beside it. (The
        Save-a-copy button folds those in, for a copy that travels alone.)"""
        self._show_html(os.path.join(GUIDES_DIR, "weather-school.html"),
                        "FrostByte Weather School", key="weather-school")

    def _preview_avail(self):
        """Usable (w, h) inside the preview frame; falls back to the window size
        minus fixed chrome when the frame isn't laid out yet."""
        try:
            w, h = self.preview_area.width(), self.preview_area.height()
            if w > 80 and h > 80:
                return max(w - 20, 300), max(h - 20, 300)
        except Exception:
            pass
        try:
            tw, th = self.width(), self.height()
            if tw > 400 and th > 400:
                return max(tw - 60, 300), max(th - 360, 300)
        except Exception:
            pass
        return 1200, 650

    def _anim_target_box(self):
        """Box animation frames should fill: the preview label itself. When the
        Preview tab isn't laid out yet (job finished while another tab was
        current) fall back to the current page's geometry — the refit pass
        snaps frames to the exact size the moment the tab first shows."""
        ctrl_h = 0
        if not self.anim_controls.isVisible():
            ctrl_h = self.anim_controls.sizeHint().height() + 6
        lab = self.preview_label
        if lab.isVisible() and lab.width() > 80 and lab.height() > 80:
            return QSize(lab.width(), max(lab.height() - ctrl_h, 200))
        cur = self.tabs.currentWidget()
        if cur is not None and cur.width() > 300 and cur.height() > 300:
            # page margins (2+2) + frame border (2+2) + frame margins (4+4)
            return QSize(max(cur.width() - 16, 300),
                         max(cur.height() - 16 - ctrl_h, 300))
        aw, ah = self._preview_avail()
        return QSize(aw, max(ah - ctrl_h, 300))

    def _preview_reset(self):
        # A new job STARTING must not wipe results already in the deck — that
        # was the old single-pane clobber. Only show the placeholder when the
        # deck is genuinely empty (first run, or after Clear all).
        if self._results:
            return
        self._anim_reset()
        self._preview_show_label()
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.clear_source(("Map preview will appear here.\n\n"
                            "Runs that make several products (e.g. a hurricane stack) "
                            "open in their own pop-out window;\n"
                            "⧉ Products reopens the last one."))
        self._update_deck_nav()

    def _preview_show_label(self):
        """Bring the image/animation pane forward (the text pane covers it)."""
        try:
            self.preview_stack.setCurrentWidget(self.preview_label)
        except (AttributeError, RuntimeError):
            pass

    # -- result deck: one slide per finished job, arrow-navigable ------------
    def _on_image_result(self, path, title="", tag=None):
        self._push_result({"kind": "image", "path": path, "title": title, "tag": tag})

    def _on_text_result(self, text, title=""):
        self._push_result({"kind": "text", "text": text, "title": title})

    def _on_anim_result(self, frames_dir, count, fps, mp4_path, mp4_note, title="",
                        tag=None):
        self._push_result({"kind": "anim", "dir": frames_dir, "count": count,
                           "fps": fps, "mp4": mp4_path, "note": mp4_note,
                           "title": title, "tag": tag})

    def _push_result(self, desc):
        """Append a new result as a slide. First result (or one landing on an
        empty deck) is shown immediately; otherwise we STAY on the slide the
        user is viewing and just badge/flash that a newer one arrived."""
        was_empty = not self._results
        old_idx = self._result_idx
        self._results.append(desc)
        dropped = 0
        while len(self._results) > self._deck_max:
            self._results.pop(0)
            dropped += 1
        if was_empty:
            self._result_idx = 0
            self._render_current(flash=True)
            return
        new_idx = old_idx - dropped
        if new_idx < 0:
            # The slide you were viewing just aged out of the capped deck;
            # land on the new oldest rather than a stale index.
            self._result_idx = 0
            self._render_current(flash=False)
        else:
            # "Stay put, badge it": keep the current slide on screen (a playing
            # loop keeps playing), bump the counter, pulse the tab.
            self._result_idx = new_idx
            self._update_deck_nav()
        self.flash_preview_tab()

    def _render_current(self, flash=False):
        """Paint whatever slide _result_idx points at (placeholder if empty)."""
        if not (0 <= self._result_idx < len(self._results)):
            self._anim_reset()
            self._preview_show_label()
            self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.preview_label.clear_source(("Map preview will appear here.\n\n"
                            "Runs that make several products (e.g. a hurricane stack) "
                            "open in their own pop-out window;\n"
                            "⧉ Products reopens the last one."))
            self._update_deck_nav()
            return
        desc = self._results[self._result_idx]
        kind = desc.get("kind")
        if kind == "anim":
            self._render_anim(desc)
        elif kind == "image":
            self._anim_reset()
            self._render_image(desc)
        else:
            self._anim_reset()
            self._render_text(desc)
        if flash:
            self.flash_preview_tab()
        self._update_deck_nav()

    def _render_image(self, desc):
        self._preview_show_label()
        path = desc.get("path", "")
        pix = _load_pixmap(path)
        if pix is None:
            self.preview_label.clear_source(f"Preview failed: {path}")
            return
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.set_source(pix)
        # Enable click-to-inspect + GIS export when this map carries a
        # georeference sidecar.
        self._preview_geo_path = path
        clickable = bool(path) and os.path.exists(path + ".geo.json")
        self.preview_label.setCursor(
            Qt.CursorShape.PointingHandCursor if clickable
            else Qt.CursorShape.ArrowCursor)
        self.preview_label.setToolTip(
            "Click anywhere on the map for a point forecast (plume / meteogram)"
            if clickable else "")
        if hasattr(self, "deck_gis_btn"):
            self.deck_gis_btn.setEnabled(clickable)

    def _on_preview_map_click(self, fx, fy):
        """A click on the preview at fractional source coords (fx, fy). If the
        shown map has a georeference sidecar and the click landed inside the map
        axes (not the margins/colorbar), convert to lat/lon and offer point
        products there."""
        ll = self._latlon_from_sidecar(getattr(self, "_preview_geo_path", None),
                                       fx, fy)
        if ll is not None:
            self._show_point_inspect_menu(*ll)

    def _latlon_from_sidecar(self, path, fx, fy):
        """Map a fractional (fx, fy) click on a product PNG to (lat, lon) via its
        `<png>.geo.json` sidecar. Returns None when there's no sidecar or the
        click fell outside the map axes. Shared by the Preview tab and the
        pop-out product windows."""
        if not path:
            return None
        side = path + ".geo.json"
        if not os.path.exists(side):
            return None
        try:
            with open(side) as f:
                meta = json.load(f)
            W, H = meta["image_w"], meta["image_h"]
            l, t, r, b = meta["axes_px"]
            px, py = fx * W, fy * H
            if not (l <= px <= r and t <= py <= b):
                return None                             # clicked outside the map
            west, east, south, north = meta["extent"]
            lon = west + (px - l) / (r - l) * (east - west)
            lat = north - (py - t) / (b - t) * (north - south)
            lon = ((lon + 180.0) % 360.0) - 180.0       # fold to -180..180
        except Exception:
            return None
        return (lat, lon)

    # -- AI: shared off-thread runner ---------------------------------------
    def _run_ai(self, fn, on_done):
        """Run `fn()` on a worker thread and deliver its result to `on_done` on
        the GUI thread.

        The marshalling is the point. A QThread signal connected straight to a
        plain Python callable has no receiver thread affinity for Qt to queue
        against, so the callback can execute on the worker thread — and touching
        widgets from there is a crash waiting to happen. Bouncing through
        `sig_invoke` (which belongs to this window) forces a queued hop back to
        the GUI thread, the same trick the rest of the app uses for worker
        callbacks."""
        worker = AiWorker(fn, self)
        self._ai_workers.add(worker)                  # keep alive until done

        def _deliver(result):
            self._ai_workers.discard(worker)
            self.sig_invoke.emit(lambda: on_done(result))

        worker.done.connect(_deliver)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return worker

    def _is_card_valid(self, card):
        """True if `card` is alive, attached, and not cancelled."""
        if card is None or getattr(card, "cancelled", False):
            return False
        try:
            card.isVisible()
            return True
        except (RuntimeError, AttributeError):
            return False

    # -- AI: narrate an in-process product into its job card ------------------
    def _progress_sink(self, card):
        """An fb_progress sink that writes into `card`'s terminal.

        Why this exists: a product run as a subprocess narrates over stdout and
        ScriptRunner turns each PROGRESS line into a bar move, a status and a
        terminal entry. The draft/review loop runs the SAME product code
        in-process — there is no stdout to read — so the identical calls have
        to be delivered by hand, and the card ends up looking the same either
        way.

        Every delivery hops back to the GUI thread through `sig_invoke`: the
        sink is called from the AI worker thread, and touching a widget from
        there is a crash waiting to happen.
        """
        def _sink(frac, msg, kind):
            def _apply():
                if not self._is_card_valid(card):
                    return
                try:
                    if kind == "step":
                        card.set_busy(False)
                        card.set_progress(frac)
                        card.set_status(msg)
                        card.append_log(f"  -> {msg}\n")
                    else:
                        card.append_log(f"     - {msg}\n")
                except RuntimeError:
                    pass
            self.sig_invoke.emit(_apply)
        return _sink

    def _narrated(self, card, fn):
        """Wrap a worker callable so its narration lands in `card`.

        The sink is installed INSIDE the wrapper, not around the call: it is
        per-thread, and the thread that matters is the worker's, not this one.
        Cleared in a finally — a sink left behind on a pooled thread would
        narrate the next job into a card that is already closed.
        """
        def _run():
            if fb_progress is not None:
                fb_progress.set_sink(self._progress_sink(card))
            try:
                return fn()
            finally:
                if fb_progress is not None:
                    fb_progress.reset()
        return _run

    # -- AI: draft / review / approve loop ----------------------------------
    def _review_discussion(self, title, sections, gather_fn, draft_fn,
                           revise_fn, render_fn, text_fn=None, parse_fn=None):
        """Draft a written product, let the user push back on it, then render.

        Split across two processes on purpose. The draft/revise turns run HERE,
        in the GUI, because a conversation cannot survive a subprocess exiting
        between rounds. Rendering is then handed to the normal script with
        `--from-json`, so an approved draft produces artifacts through exactly
        the same code path an un-reviewed run uses — no second renderer to keep
        in sync, and the job card behaves as it always does.

        Callbacks: gather_fn() -> payload; draft_fn(payload) -> draft;
        revise_fn(payload, draft, note) -> revised draft;
        render_fn(payload, approved_draft) -> spawns the render job.

        text_fn(payload, draft) -> editable text and parse_fn(text) -> {section:
        prose} are the DIRECT-EDIT pair, and they are optional together. Supply
        both and the draft pane becomes a text editor whose contents render
        verbatim -- the model never sees them and cannot decline them, which is
        the point: asking it to make a change is a different act from making the
        change yourself. Products that have no round-trippable text format pass
        neither and keep the read-only review they always had.
        """
        card = self._make_job_card(f"Drafting: {title}", closable=True)
        card.set_status("Gathering data…"); card.set_busy(True)

        state = {}

        def _drafted(result):
            if getattr(card, "cancelled", False) or not self._is_card_valid(card):
                return
            if not result:
                try:
                    card.set_busy(False); card.mark_done(False)
                except RuntimeError:
                    pass
                self._error(
                    "Couldn't draft that discussion — the data fetch or the AI "
                    "request failed. The terminal log has the specific error.")
                return
            payload, draft = result
            state['payload'], state['draft'] = payload, draft
            state['text_fn'] = text_fn
            try:
                card.set_busy(False)
                card.set_status("Waiting on your review")
            except RuntimeError:
                return

            body = (text_fn(payload, draft) if text_fn
                    else discussion_to_text(draft, sections))
            dlg = DiscussionReviewDialog(
                self, title, body,
                engine=draft.get("engine", ""),
                on_revise=lambda note, done: self._revise_turn(
                    state, sections, revise_fn, note, done, card),
                parse_fn=parse_fn if (text_fn and parse_fn) else None)
            dlg.exec()
            if getattr(card, "cancelled", False) or not self._is_card_valid(card):
                return
            if not dlg.approved:
                try:
                    card.set_status("Discarded — nothing written")
                    card.mark_done(True)
                except RuntimeError:
                    pass
                return
            if dlg.edited:
                # Typed by hand: overlay the sections onto the draft and mark it,
                # so render_card stamps EDITED BY HUMAN on the image.
                state['draft'] = {**state['draft'], **dlg.edited,
                                  'human_edited': True}
                try:
                    card.set_status("Approved (your text) — rendering")
                except RuntimeError:
                    pass
            else:
                try:
                    card.set_status("Approved — rendering")
                except RuntimeError:
                    pass
            try:
                card.mark_done(True)
            except RuntimeError:
                pass
            render_fn(state['payload'], state['draft'])

        def _work():
            payload = gather_fn()
            if payload is None:
                return None
            draft = draft_fn(payload)
            return (payload, draft) if draft else None

        self._run_ai(self._narrated(card, _work), _drafted)

    def _draft_text(self, state, sections):
        """Repaint the draft in whichever format the dialog is showing, so a
        model revision does not silently swap the editable [LABEL] layout for
        the read-only one mid-review."""
        fn = state.get('text_fn')
        if fn:
            try:
                return fn(state['payload'], state['draft'])
            except Exception:                                 # noqa: BLE001
                pass
        return discussion_to_text(state['draft'], sections)

    def _revise_turn(self, state, sections, revise_fn, note, done_cb, card=None):
        """One review round. Keeps the previous draft on any failure — a bad
        round must never destroy work the user already accepted."""
        def _work():
            return revise_fn(state['payload'], state['draft'], note)

        def _finished(revised):
            if not revised:
                done_cb(None)
                return
            verdict = revised.get("verdict", "applied")
            response = revised.get("response", "")
            if verdict != "declined":
                state['draft'] = revised
            done_cb((self._draft_text(state, sections), verdict,
                     response, revised.get("engine", "")))

        self._run_ai(self._narrated(card, _work) if card else _work, _finished)

    def _spawn_from_draft(self, script_key, payload, draft, extra_args=()):
        """Write {payload, discussion} to the scratch dir and spawn the script's
        render-only path against it."""
        script = SCRIPT_FILES.get(script_key)
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        tmpdir = os.path.join(fb_paths.OUTPUT_DIR, ".drafts")
        os.makedirs(tmpdir, exist_ok=True)
        path = os.path.join(
            tmpdir, f"{script_key}_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"payload": payload, "discussion": draft}, f, default=str)
        self._spawn_job([sys.executable, script, "--from-json", path]
                        + list(extra_args), "DYNAMIC_CONUS")

    # -- AI: explain the map on screen --------------------------------------
    def _update_explain_tip(self):
        """Keep the Explain tooltip honest about why it is or isn't available."""
        if fb_ai is None:
            tip = "AI features are unavailable in this install."
        elif not fb_ai.available("vision"):
            tip = fb_ai.unavailable_reason("vision")
        elif not self.deck_explain_btn.isEnabled():
            tip = ("Explain reads a still map — bring an image result on screen "
                   "(animations and text cards can't be read).")
        else:
            tip = ("Have Claude read this chart and explain what's on it, in "
                   "plain language. Uses your Anthropic API key (a few cents).")
        self.deck_explain_btn.setToolTip(tip)

    def _explain_meta(self, desc):
        """What the app already knows about the slide on screen, handed to the
        model so it doesn't have to infer the chart's identity from the title
        bar. The georeference sidecar (when present) pins the map's extent, and
        the file's mtime is when it was rendered."""
        path = desc.get("path", "")
        meta = {"product": desc.get("title") or os.path.basename(path),
                "file": os.path.basename(path)}
        try:
            with open(path + ".geo.json") as f:
                side = json.load(f)
            w, e, s, n = side["extent"]
            meta["map_extent"] = {"west": round(w, 2), "east": round(e, 2),
                                  "south": round(s, 2), "north": round(n, 2)}
        except Exception:
            pass
        try:
            meta["rendered_utc"] = datetime.fromtimestamp(
                os.path.getmtime(path), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        except Exception:
            pass
        return meta

    def on_explain_map(self):
        """Send the image slide on screen to Claude and show its read of it."""
        if not (0 <= self._result_idx < len(self._results)):
            return
        desc = self._results[self._result_idx]
        if desc.get("kind") != "image":
            self._error("There's no map image on screen to explain.")
            return
        self.explain_image(desc.get("path", ""), desc.get("title", ""))

    def explain_image(self, path, title=""):
        """Explain one product PNG. Shared by the Preview tab's deck bar and the
        pop-out product windows, which is where multi-product runs land."""
        if not path or not os.path.exists(path):
            self._error("There's no map image on screen to explain.")
            return
        if fb_ai is None or not fb_ai.available("vision"):
            self._error(fb_ai.unavailable_reason("vision") if fb_ai else
                        "AI features are unavailable in this install.",
                        title="AI features are off")
            return

        title = title or os.path.basename(path)
        if getattr(self, "_explain_dlg", None) is None:
            self._explain_dlg = ExplainDialog(self)
        self._explain_dlg.show_pending(title)
        self.deck_explain_btn.setEnabled(False)

        meta = self._explain_meta({"path": path, "title": title})

        def _finished(result):
            if result:
                self._explain_dlg.show_result(title, result)
            else:
                self._explain_dlg.show_error(
                    title,
                    "Couldn't read that map — the request failed or was declined. "
                    "Check your API key in Settings and your network connection; "
                    "the terminal log has the specific error.")
            self._update_deck_nav()

        self._run_ai(lambda: fb_ai.explain_map(path, meta), _finished)

    def on_export_gis(self):
        """Export the map currently on the Preview tab to GeoTIFF + KMZ + world
        file (into a 'gis' folder beside the source PNG)."""
        self._run_gis_export(getattr(self, "_preview_geo_path", None))

    def _run_gis_export(self, path):
        """Export `path` (a product PNG carrying a `.geo.json` sidecar) to
        GeoTIFF + KMZ + world file in a sibling 'gis' folder. Shared by the
        Preview tab's GIS button and the pop-out product windows."""
        if not path or not os.path.exists(path + ".geo.json"):
            self._error("This map isn't georeferenced — GIS export is only "
                        "available for maps that carry a location sidecar.")
            return
        script = SCRIPT_FILES.get("gis_export")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        # Exporting a chart to QGIS is a decision to keep it, so a preview
        # keeps itself on the way out — otherwise the GeoTIFF would land in
        # the scratch beside it and be swept a few days later.
        if self._is_preview_path(path):
            try:
                self._keep_preview(path + ".geo.json")
                kept = self._keep_preview(path)
            except OSError as e:
                self._error(f"Could not save this map before exporting:\n{e}")
                return
            self._mark_result_saved(path, kept)
            path = kept
        outdir = os.path.join(os.path.dirname(path) or ".", "gis")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            import subprocess
            res = subprocess.run([sys.executable, script, path, "--outdir", outdir],
                                 capture_output=True, text=True, timeout=180)
        except Exception as e:                                # noqa: BLE001
            QApplication.restoreOverrideCursor()
            self._error(f"GIS export failed to run: {e}")
            return
        QApplication.restoreOverrideCursor()
        if res.returncode == 0:
            saved = [ln for ln in res.stdout.splitlines() if ln.startswith("✅")]
            self._info("GIS export complete",
                       "\n".join(saved) + f"\n\nFolder:\n{outdir}")
        else:
            self._error("GIS export failed:\n"
                        + (res.stderr or res.stdout or "unknown error")[-600:])

    def _show_point_inspect_menu(self, lat, lon):
        """Context menu of point products at a clicked lat/lon (both the plume
        and the forecast meteogram take a lat/lon location string)."""
        loc = f"{lat:.3f}/{lon:.3f}"
        hemi = (f"{abs(lat):.2f}°{'N' if lat >= 0 else 'S'}, "
                f"{abs(lon):.2f}°{'E' if lon >= 0 else 'W'}")
        m = QMenu(self)
        head = m.addAction(f"\U0001F4CD {hemi}")
        head.setEnabled(False)
        m.addSeparator()
        a_plume = m.addAction("\U0001F4C8  GEFS ensemble plume here")
        a_meteo = m.addAction("\U0001F321  Forecast meteogram here")
        a_gauge = m.addAction("\U0001F30A  River gauge here")
        a_brief = m.addAction("\U0001F4CB  Weather briefing here")
        m.addSeparator()
        # Two ways to get a Skew-T here, and they are genuinely different
        # instruments rather than one being a lesser copy of the other:
        #
        #   AT THIS POINT reads the gridded model column at the coordinate
        #   (fb_point_sounding). Exactly where you clicked, and the only route
        #   to a sounding outside CONUS -- but isobaric levels are 25 hPa
        #   apart, so the boundary layer is coarse even with the surface level
        #   spliced on.
        #
        #   NEAREST SITE fetches that site's BUFKIT profile, written on the
        #   model's NATIVE levels. Better resolved where it matters for a
        #   parcel, at the cost of being somewhere else -- up to 250 km away,
        #   and nowhere at all overseas.
        #
        # Both offer "analysis" (let the engine pick the model) plus explicit
        # models, for when the automatic walk didn't land on the one you
        # wanted to read.
        sub_snd = m.addMenu("\U0001F321  Create sounding")
        sub_pt = sub_snd.addMenu(f"At this point — {hemi}")
        a_pt_auto = sub_pt.addAction("Analysis (RAP inside CONUS, else GFS)")
        sub_pt.addSeparator()
        pt_model_actions = {}
        for label, key in (("RAP 13 km", "rap"), ("GFS 0.25°", "gfs")):
            pt_model_actions[sub_pt.addAction(label)] = key

        sub_site = sub_snd.addMenu("At the nearest BUFKIT site")
        a_snd_auto = sub_site.addAction("Analysis (auto model)")
        sub_site.addSeparator()
        snd_model_actions = {}
        for model_label in ("GFS", "HRRR", "NAM", "NAMM", "RAP"):
            snd_model_actions[sub_site.addAction(model_label)] = model_label.lower()
        m.addSeparator()
        a_watch = m.addAction("\U0001F514  Watch this location…")
        a_copy = m.addAction("\U0001F4CD  Copy lat, lon")
        chosen = m.exec(QCursor.pos())
        if chosen is None:
            return
        if chosen == a_plume:
            self._spawn_job([sys.executable, SCRIPT_FILES["gefs_plume"], loc],
                            "DYNAMIC_CONUS")
        elif chosen == a_meteo:
            self._spawn_job([sys.executable, SCRIPT_FILES["fcst_meteogram"], loc],
                            "DYNAMIC_CONUS")
        elif chosen == a_gauge:
            self._spawn_job([sys.executable, SCRIPT_FILES["hydro_maps"], "gauge",
                             "--lat", f"{lat:.4f}", "--lon", f"{lon:.4f}"],
                            "DYNAMIC_CONUS")
        elif chosen == a_brief:
            self._spawn_job([sys.executable, SCRIPT_FILES["auto_briefing"], loc],
                            "DYNAMIC_CONUS")
        elif chosen == a_pt_auto:
            self._create_point_sounding_at(lat, lon)
        elif chosen in pt_model_actions:
            self._create_point_sounding_at(lat, lon,
                                           model=pt_model_actions[chosen])
        elif chosen == a_snd_auto:
            self._create_sounding_at(lat, lon)
        elif chosen in snd_model_actions:
            self._create_sounding_at(lat, lon, model=snd_model_actions[chosen])
        elif chosen == a_watch:
            AddWatchDialog(lat, lon, self).exec()
        elif chosen == a_copy:
            QApplication.clipboard().setText(f"{lat:.4f}, {lon:.4f}")

    def _create_point_sounding_at(self, lat, lon, model=None):
        """Skew-T from the gridded model column at the clicked coordinate.

        skewt.py takes a lat,lon anywhere it takes a station code, so this is
        the same product run with a different first argument. The coverage
        check happens HERE rather than in the subprocess: asking RAP for a
        column over the Norwegian Sea is a mistake worth reporting in a dialog
        the moment it is made, not sixty seconds later as a failed job card.
        """
        try:
            import fb_point_sounding
        except Exception as e:                                # noqa: BLE001
            self._error(f"Point soundings unavailable: {e}")
            return
        try:
            mdl = fb_point_sounding.model_for(lat, lon, model)
        except ValueError as e:
            self._error(str(e))
            return
        args = [f"{lat:.4f},{lon:.4f}"]
        args += ["analysis"] if model is None else [mdl, "0"]
        self._flash_status(
            f"🌡 {fb_point_sounding.MODELS[mdl]['title']} column at "
            f"{fb_point_sounding.format_point(lat, lon)}")
        self._spawn_job([sys.executable, SCRIPT_FILES["skewt"]] + args,
                        "DYNAMIC_CONUS")

    def _create_sounding_at(self, lat, lon, model=None):
        """Skew-T at the nearest BUFKIT site to a clicked point.

        `model` None asks skewt.py for the 0-hour ANALYSIS, which walks its
        own model order until one answers; a named model instead pins that
        model at f00.

        The site lookup is filtered by model only when a model was NAMED. A
        site can be in the catalog and still not be written for the model you
        want -- RMG carries GFS/NAM/RAP/HRRR but not the NAM nest -- so pinning
        NAMM there has to fail over to FTY rather than fetch nothing. The
        analysis path deliberately does NOT filter: skewt.py chooses the model
        itself and searches around the site on its own, and pre-filtering on
        HRRR would strand every click outside its domain.
        """
        try:
            import fb_sounding
        except Exception as e:                                # noqa: BLE001
            self._error(f"Sounding lookup unavailable: {e}")
            return
        sites = fb_sounding.nearest_sites(lat, lon, model, count=1)
        if not sites:
            self._error(
                f"No {model.upper()} sounding site within 250 km of that point."
                if model else
                "No BUFKIT sounding site within 250 km of that point.")
            return
        code, dist, name, icao = sites[0]
        args = [code, model, "0"] if model else [code, "analysis"]
        # Which site, and how far off the click it is: a point in a data-sparse
        # stretch can land on a profile 90 km away, and that is a thing to know
        # BEFORE reading a sounding as if it were over the cursor.
        self._flash_status(f"🌡 Sounding at {code} ({name}) — "
                           f"{dist:.0f} km from the click")
        self._spawn_job([sys.executable, SCRIPT_FILES["skewt"]] + args,
                        "DYNAMIC_CONUS")

    def _pick_locator_region(self):
        """Dropdown for the 'Pick a point' button: CONUS, World, or an SPC
        mesoscale sector (the same 11 zoom boxes SPC uses, with county detail).
        Briefing and river-gauge are US-only (NWS); meteogram and GEFS plume are
        global, so World is there for picking points overseas."""
        m = QMenu(self)
        a_conus = m.addAction("\U0001F1FA\U0001F1F8  CONUS — U.S. (all point products)")
        a_world = m.addAction("\U0001F30D  World — global (meteogram · GEFS plume)")
        m.addSeparator()
        sub = m.addMenu("\U0001F50D  SPC sector (zoom + counties)")
        sub_st = m.addMenu("\U0001F5FA  US state / territory (zoom + counties)")
        region_actions = {}
        try:
            import locator_map
            for key, name, _ext in locator_map.SPC_SECTORS:
                region_actions[sub.addAction(name)] = key
            for key, name, _ext in sorted(locator_map.US_STATES, key=lambda t: t[1]):
                region_actions[sub_st.addAction(name)] = "st_" + key
        except Exception:                                     # noqa: BLE001
            sub.setEnabled(False)
            sub_st.setEnabled(False)
        chosen = m.exec(QCursor.pos())
        if chosen is None:
            return
        if chosen == a_conus:
            self._show_locator_map("conus")
        elif chosen == a_world:
            self._show_locator_map("world")
        elif chosen in region_actions:
            self._show_locator_map(region_actions[chosen])

    def _show_locator_map(self, region="conus"):
        """Drop a clickable locator basemap onto the result deck so a point can
        be picked (briefing / meteogram / plume / gauge / watch) WITHOUT having
        to render a product first. The basemap is cached per region (in-tree
        across runs and on self for this session), so it's instant after the
        first build."""
        cache = getattr(self, "_locator_png", None)
        if cache is None:
            cache = self._locator_png = {}
        png = cache.get(region)
        if not (png and os.path.exists(png) and os.path.exists(png + ".geo.json")):
            script = SCRIPT_FILES.get("locator")
            if not (script and os.path.exists(script)):
                self._error(f"Locator script not found: {script}")
                return
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                import subprocess
                res = subprocess.run([sys.executable, script, region],
                                     capture_output=True, text=True, timeout=180)
            except Exception as e:                            # noqa: BLE001
                QApplication.restoreOverrideCursor()
                self._error(f"Couldn't build the locator map: {e}")
                return
            QApplication.restoreOverrideCursor()
            if res.returncode != 0:
                self._error("Couldn't build the locator map:\n"
                            + (res.stderr or res.stdout or "unknown error")[-600:])
                return
            saved = [ln for ln in res.stdout.splitlines() if "Saved:" in ln]
            png = saved[-1].split("Saved:", 1)[1].strip() if saved else None
            if not (png and os.path.exists(png)):
                self._error("Locator map render produced no file.")
                return
            cache[region] = png
        # Show it now and land on it so the user can click straight away.
        try:
            import locator_map
            label = locator_map.REGIONS.get(region, {}).get("name", region)
        except Exception:                                     # noqa: BLE001
            label = region
        self._push_result({"kind": "image", "path": png,
                           "title": f"Point Locator ({label}) — click anywhere "
                                    "to pick a point"})
        self._result_idx = len(self._results) - 1
        self._render_current(flash=False)
        self._goto_tab("Preview")

    def _render_text(self, desc):
        """Text slide: into the scrollable pane, parked at the top."""
        self.preview_text.setPlainText(desc.get("text", ""))
        self.preview_text.moveCursor(QTextCursor.MoveOperation.Start)
        self.preview_text.verticalScrollBar().setValue(0)
        self.preview_stack.setCurrentWidget(self.preview_text)

    def _result_prev(self):
        if self._result_idx > 0:
            self._result_idx -= 1
            self._render_current(flash=False)

    def _result_next(self):
        if self._result_idx < len(self._results) - 1:
            self._result_idx += 1
            self._render_current(flash=False)

    def _result_remove_current(self):
        if not (0 <= self._result_idx < len(self._results)):
            return
        self._results.pop(self._result_idx)
        if self._result_idx >= len(self._results):
            self._result_idx = len(self._results) - 1
        self._render_current(flash=False)

    def _result_clear(self):
        self._results = []
        self._result_idx = -1
        self._render_current(flash=False)   # falls through to the placeholder

    # -- preview routing: multi-product pops out, single stays inline --------
    def _route_preview_batch(self, paths, title="", tag=None):
        """A finished run reported its product(s). A run that made SEVERAL
        products (2+) pops out into its own cyclable window; a single-product
        run renders inline on the Preview tab, exactly as before."""
        paths = [p for p in (paths or []) if p and os.path.exists(p)]
        if not paths:
            return
        if len(paths) >= 2:
            self._open_product_popup(paths, title)
        else:
            self._on_image_result(paths[0], title, tag)   # inline Preview-tab slide

    # -- pop-out product windows: one per script run -------------------------
    def _open_product_popup(self, paths, title=""):
        """Open a fresh standalone window listing the products of ONE run, so you
        can page through every map the script made (cone, spaghetti, shear,
        closeup…) with GIS + Folder handy — instead of a single tab slide."""
        paths = [p for p in (paths or []) if p and os.path.exists(p)]
        if not paths:
            return
        self._last_product_batch = (title, list(paths))
        win = ProductPreviewWindow(self, title, paths)
        self._product_popups.append(win)
        win.show()
        win.raise_()
        win.activateWindow()
        self._update_deck_nav()          # light up the ⧉ Products reopen button

    def _reopen_last_products(self):
        """Re-open the most recent run's products in a new window (handy after
        closing one). No-op until at least one run has produced products."""
        if not self._last_product_batch:
            return
        title, paths = self._last_product_batch
        self._open_product_popup(paths, title)

    def _forget_popup(self, win):
        """Drop the app's reference to a closed pop-out window so it can be GC'd."""
        try:
            self._product_popups.remove(win)
        except ValueError:
            pass

    def _update_deck_nav(self):
        n = len(self._results)
        i = self._result_idx
        # The ⧉ Products reopen button lives on the same bar but tracks the last
        # pop-out batch, not the deck's own slides.
        if hasattr(self, "deck_popout_btn"):
            self.deck_popout_btn.setEnabled(bool(self._last_product_batch))
        if n == 0:
            self.deck_counter.setText("0 / 0")
            self.deck_title.setText("")
            for b in (self.deck_prev_btn, self.deck_next_btn,
                      self.deck_close_btn, self.deck_clear_btn,
                      self.deck_folder_btn, self.deck_explain_btn,
                      self.deck_save_btn):
                b.setEnabled(False)
            self._refresh_save_btn(None)
            self._refresh_web_btn(None)
            self._update_explain_tip()
            self._set_deck_badge(False)
            return
        self.deck_counter.setText(f"{i + 1} / {n}")
        self.deck_prev_btn.setEnabled(i > 0)
        self.deck_next_btn.setEnabled(i < n - 1)
        self.deck_close_btn.setEnabled(True)
        self.deck_clear_btn.setEnabled(True)
        # Folder button is live whenever the slide on screen is backed by a
        # real file (images + animations; text results have none).
        cur_path = self._current_result_path()
        self.deck_folder_btn.setEnabled(bool(cur_path))
        # …and the interactive copy, if this product wrote one, sits beside it.
        self._refresh_web_btn(cur_path)
        # Explain reads a still image, so it is offered for image slides only
        # (an animation's frames and a text card have nothing to look at), and
        # only when an engine that can actually see an image is configured —
        # which today means Claude, not the bundled local model.
        cur = self._results[i] if 0 <= i < n else {}
        self.deck_explain_btn.setEnabled(
            cur.get("kind") == "image" and bool(cur.get("path"))
            and fb_ai is not None and fb_ai.available("vision"))
        self._update_explain_tip()
        self.deck_title.setText(cur.get("title", ""))
        self._refresh_save_btn(cur)
        # Badge when newer slides exist to the right of the one on screen.
        self._set_deck_badge(0 <= i < n - 1)

    def _refresh_save_btn(self, desc):
        """Three states, and only one of them is a button worth pressing:
        offered for an unkept preview, spent once it has been kept, and gone
        entirely when preview-first is off (the render is already in the output
        tree, so there is nothing to save)."""
        btn = getattr(self, "deck_save_btn", None)
        if btn is None:
            return
        if not getattr(self, "preview_first", True):
            btn.setVisible(False)
            return
        btn.setVisible(True)
        desc = desc or {}
        if desc.get("saved"):
            btn.setText("✓ Saved")
            btn.setEnabled(False)
            return
        src = desc.get("dir") if desc.get("kind") == "anim" else desc.get("path")
        unkept = bool(src and self._is_preview_path(src) and os.path.exists(src))
        btn.setText("💾 Save")
        btn.setEnabled(unkept)
        # Say what Find my map will do while a result is still a preview: there
        # is no folder in the output tree to open yet, so it says so and offers
        # the Save that makes one, rather than opening the scratch unannounced.
        self.deck_folder_btn.setToolTip(
            "This result hasn't been saved yet, so it isn't in your output "
            "folder — pressing this says so and offers to 💾 Save it first."
            if unkept else
            "Open the folder for this result — the specific product/date "
            "subfolder, with the file selected")

    @staticmethod
    def _interactive_copy_for(path):
        """The browser-side viewer belonging to a result, or None.

        A product that writes one puts it beside the image under the same stem
        — the same convention _keep_preview carries across when a preview is
        saved, so the pair stays together into the output tree and this keeps
        finding it after 💾 Save."""
        if not path:
            return None
        side = os.path.splitext(path)[0] + ".html"
        return side if side != path and os.path.isfile(side) else None

    def _refresh_web_btn(self, path):
        """🌐 Interactive is offered only for a result that HAS an interactive
        copy. Hidden rather than disabled: most products never write one, and a
        permanently dead button on this bar is furniture nobody can use."""
        btn = getattr(self, "deck_web_btn", None)
        if btn is None:
            return
        page = self._interactive_copy_for(path)
        self._deck_web_page = page
        btn.setVisible(page is not None)
        if page:
            btn.setToolTip(
                "Open the interactive copy of this product in a browser pane. "
                "On a sounding: click a level to lift a parcel from it, drag to "
                "measure a layer's shear, SRH and lapse rate.\n    "
                f"{os.path.splitext(os.path.basename(page))[0]}")

    def _open_deck_web(self):
        """One pane, repopulated as you page the deck — keyed by kind rather
        than by file, so stepping through a run's slides doesn't leave a window
        open per product."""
        page = getattr(self, "_deck_web_page", None)
        if page and os.path.exists(page):
            self._show_html(page, os.path.splitext(os.path.basename(page))[0],
                            key="preview-interactive")

    def _set_deck_badge(self, on):
        col = C("cyan") if on else C("text_muted")
        self.deck_counter.setStyleSheet(f"color:{col}; font-weight:600;")
        self.deck_next_btn.setToolTip("Newer result available →" if on
                                      else "Next result (newer)")

    def _init_tab_text_colors(self):
        """Set the muted base color for every tab label programmatically.

        The QSS deliberately omits `color:` on QTabBar::tab so that
        setTabTextColor() actually takes effect (a stylesheet color would
        override it and kill the Preview flash). That means we have to supply
        the unselected tabs' muted color ourselves here; the :selected /
        :hover QSS states still recolor their own text when active."""
        bar = self.tabs.tabBar()
        muted = QColor(C("text_muted"))
        for i in range(self.tabs.count()):
            bar.setTabTextColor(i, muted)

    def flash_preview_tab(self, pulses=6):
        """Pulse the Preview tab label cyan when new imagery lands."""
        idx = None
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i) == "Preview":
                idx = i
                break
        if idx is None:
            return
        bar = self.tabs.tabBar()
        base = QColor(C("text_muted"))
        cyan = QColor(C("cyan"))

        def _tick(n):
            if self.tabs.currentIndex() == idx or n <= 0:
                bar.setTabTextColor(idx, base)
                return
            bar.setTabTextColor(idx, cyan if n % 2 == 0 else base)
            QTimer.singleShot(350, lambda: _tick(n - 1))
        _tick(pulses)

    # ----------------------------------------------------------------------
    # Global product search (Ctrl+K command palette) + navigation helpers
    # ----------------------------------------------------------------------
    def _tab_name(self, i):
        """Logical name of main tab `i` (un-escapes the && ampersand)."""
        return self.tabs.tabText(i).replace("&&", "&")

    @staticmethod
    def _sub_tab_name(sub, i=None):
        """Logical name of a SUB-tab, un-escaped the same way `_tab_name` does
        for the main strip. The sub-strips escape "&" on the way in (see
        setup_specialty_plots_tab), so every read back through here."""
        if sub is None:
            return ""
        if i is None:
            i = sub.currentIndex()
        return sub.tabText(i).replace("&&", "&")

    def _goto_tab(self, name):
        # "Regional Maps" is no longer a top-level tab: the launcher merged
        # into Mesoanalysis as its Products sub-tab. The alias keeps every
        # reveal closure, palette jump and polar shortcut working unchanged —
        # they all still say where the PRODUCT lives, and this is the one
        # place that knows where that is on screen.
        if name == "Regional Maps":
            name = "Mesoanalysis"
            sub = getattr(self, "meso_subtabs", None)
            page = getattr(self, "_meso_products_page", None)
            if sub is not None and page is not None:
                sub.setCurrentWidget(page)
        for i in range(self.tabs.count()):
            if self._tab_name(i) == name:
                self.tabs.setCurrentIndex(i)
                return

    def _ensure_visible(self, w):
        """Scroll the enclosing QScrollArea so `w` is on screen."""
        p = w.parent() if w is not None else None
        while p is not None:
            if isinstance(p, QScrollArea):
                try:
                    p.ensureWidgetVisible(w, 60, 120)
                except Exception:
                    pass
                return
            p = p.parent()

    def _flash_widget(self, w, pulses=6):
        """Pulse a cyan border on a widget to draw the eye to it after a
        search reveal. Restores the widget's original stylesheet on the last
        tick (product combos have none, so this reverts to the global QSS)."""
        if w is None:
            return
        saved = w.styleSheet()
        hi = f"border:2px solid {C('cyan_bright')}; border-radius:6px;"

        def _tick(n):
            if n <= 0:
                w.setStyleSheet(saved)
                return
            w.setStyleSheet(hi if n % 2 == 0 else saved)
            QTimer.singleShot(280, lambda: _tick(n - 1))
        _tick(pulses)

    def _mk_region_reveal(self, gcb, pcb, cat, label, handler):
        """Reveal closure for a two-stage-picker product: go to the launcher
        (Mesoanalysis › Products, via the "Regional Maps" alias in _goto_tab),
        arm the category (repopulates products) then the product, flash it, and
        optionally launch. Handlers read the combo we just set, so nothing in
        their signatures changes."""
        def _rev(launch=False):
            self._goto_tab("Regional Maps")
            gcb.setCurrentText(cat)
            pcb.setCurrentText(label)
            self._ensure_visible(pcb)
            self._flash_widget(pcb)
            if launch:
                handler()
        return _rev

    def _mk_fcst_reveal(self, cat, label):
        def _rev(launch=False):
            self._goto_tab("Regional Maps")
            self.fcst_map_group.setCurrentText(cat)
            self.fcst_map_type.setCurrentText(label)
            self._ensure_visible(self.fcst_map_type)
            self._flash_widget(self.fcst_map_type)
            if launch:
                self.on_run_fcst()
        return _rev

    def _mk_simple_reveal(self, tab, anchor=None, run=None):
        """Reveal closure for a fixed-location product (state maps, specialty
        plots, utilities): go to its tab, flash its anchor control, and — on a
        Run-Now (Ctrl+Enter) — call its handler."""
        def _rev(launch=False):
            self._goto_tab(tab)
            if anchor is not None:
                self._reveal_subtabs(anchor)
                self._ensure_visible(anchor)
                self._flash_widget(anchor)
            if launch and run is not None:
                run()
        return _rev

    def _reveal_subtabs(self, w):
        """Switch every enclosing QTabWidget (Specialty's sub-tab strip, the
        Satellite & Radar child tabs) to the page holding `w`, so a palette
        reveal actually puts the anchor on screen instead of flashing a widget
        on a hidden sub-tab."""
        p = w.parentWidget() if w is not None else None
        while p is not None:
            if isinstance(p, QTabWidget):
                for i in range(p.count()):
                    if p.widget(i).isAncestorOf(w):
                        p.setCurrentIndex(i)
                        break
            p = p.parentWidget()

    def _mk_entry(self, title, sub, tab, reveal, plain=None, extra_kw=()):
        gloss = plain if plain is not None else PLAIN_ENGLISH.get(title, "")
        kw = _tokenize(title) | _tokenize(gloss) | _tokenize(sub)
        kw |= _tokenize(" ".join(PRODUCT_SYNONYMS.get(title, [])))
        for k in extra_kw:
            kw |= _tokenize(k)
        return {"title": title, "sub": sub, "tab": tab, "plain": gloss,
                "kw": kw, "reveal": reveal}

    def _build_product_index(self):
        """Flat, searchable catalog of every product the palette can reach.

        Hybrid by design: the region/forecast entries are generated live from
        the actual picker catalogs (so they can never drift from the menus),
        while the state/specialty/utility entries come from a static table of
        (title, anchor-widget, handler). Missing widgets/handlers degrade to a
        navigate-only reveal rather than crashing."""
        idx = []

        # (1) Region analysis — CONUS carries the superset catalog; arming its
        # row covers essentially every analysis product a newcomer searches.
        if getattr(self, "_analysis_groups", None) is not None:
            gcb, pcb = self.conus_map_group, self.conus_map_type
            for cat, labels in self._analysis_groups("CONUS").items():
                for label in labels:
                    idx.append(self._mk_entry(
                        label, f"Mesoanalysis › Products › Analysis (now) › {cat}",
                        "Regional Maps",
                        self._mk_region_reveal(gcb, pcb, cat, label,
                                               self.on_run_conus),
                        extra_kw=("analysis", "current", "now", "map", "us", "conus")))

        # (2) Forecast — future-hour products (rain totals, clouds, MSLP, …).
        if getattr(self, "_fcst_groups", None) is not None:
            for cat, labels in self._fcst_groups("CONUS").items():
                for label in labels:
                    idx.append(self._mk_entry(
                        label, f"Mesoanalysis › Products › Forecast (future) › {cat}",
                        "Regional Maps", self._mk_fcst_reveal(cat, label),
                        extra_kw=("forecast", "future", "model", "gfs", "tomorrow")))

        # (3) Static table: (title, tab, anchor-attr, handler-attr). A handler
        # of None (or a missing attr) makes the entry reveal-only.
        def _mk_run_state_spc(day):
            def _run():
                code = self.combo_states.currentText().split()[-1].strip("()").lower()
                self.on_generate_state_spc(code, day)
            return _run

        def _run_state_wwanc():
            code = self.combo_states.currentText().split()[-1].strip("()").lower()
            self.on_generate_state_wwanc(code)

        def _run_state_wwaadv():
            code = self.combo_states.currentText().split()[-1].strip("()").lower()
            self.on_generate_state_wwaadv(code)

        def _run_state_wwa():
            code = self.combo_states.currentText().split()[-1].strip("()").lower()
            self.on_generate_state_wwa(code)

        def _run_state_vis():
            code = self.combo_states.currentText().split()[-1].strip("()").lower()
            self.on_generate_state_vis(code)

        def _run_state_ceil():
            code = self.combo_states.currentText().split()[-1].strip("()").lower()
            self.on_generate_state_ceil(code)

        def _mk_run_state_ero(day):
            def _run():
                code = self.combo_states.currentText().split()[-1].strip("()").lower()
                self.on_generate_state_ero(code, day)
            return _run

        STATIC = [
            # State Maps
            ("State Weather Map", "State Maps", "combo_states", "on_generate_state_map"),
            ("State NDFD Forecast", "State Maps", "combo_ndfd", "on_generate_ndfd_map"),
            ("City 7-Day Forecast Poster", "State Maps", "combo_city7day", "on_generate_city7day"),
            ("Daily Climate Report (Gauges)", "State Maps", "combo_climrep_state", "on_generate_climate_report"),
            ("State Severe Outlook (SPC Day 1)", "State Maps", "combo_states", _mk_run_state_spc(1)),
            ("State Severe Outlook (SPC Day 2)", "State Maps", "combo_states", _mk_run_state_spc(2)),
            ("State Severe Outlook (SPC Day 3)", "State Maps", "combo_states", _mk_run_state_spc(3)),
            ("State Warnings & Alerts (WWA)", "State Maps", "combo_states", _run_state_wwa),
            ("State Non-Convective W/W", "State Maps", "combo_states", _run_state_wwanc),
            ("State Advisories", "State Maps", "combo_states", _run_state_wwaadv),
            ("State Visibility & Fog", "State Maps", "combo_states", _run_state_vis),
            ("State Ceiling", "State Maps", "combo_states", _run_state_ceil),
            ("State Excessive Rain (WPC Day 1)", "State Maps", "combo_states", _mk_run_state_ero(1)),
            ("State Excessive Rain (WPC Day 2)", "State Maps", "combo_states", _mk_run_state_ero(2)),
            ("State Excessive Rain (WPC Day 3)", "State Maps", "combo_states", _mk_run_state_ero(3)),
            # Satellite & Radar — the dedicated imagery tab
            ("Radar (Rain & Storms)", "Satellite & Radar", "radar_product", "on_run_radar"),
            ("Satellite Imagery", "Satellite & Radar", "sat_product", "on_run_sat"),
            ("Lightning (GLM)", "Satellite & Radar", "glm_switch", None),
            # Specialty Plots
            ("Storm Tracker / Hurricanes", "Specialty Plots", "trop_storm_id", "on_run_tropical"),
            ("Tropical Outlook (7-Day)", "Specialty Plots", "trop_outlook_basin", "on_run_7day_outlook"),
            ("Tropical Wind Shear", "Specialty Plots", "shear_basin", "on_run_atl_shear"),
            ("Ocean Temps & Currents (SST)", "Specialty Plots", "sst_basin", "on_run_sst_currents"),
            ("Hurricane Diagnostics", "Specialty Plots", "tcdiag_product", "on_run_tc_diag"),
            ("Cumulative ACE (Season)", "Specialty Plots", "tcace_product", "on_run_tc_ace"),
            ("Hurricane Hunter Recon", "Specialty Plots", "recon_product", "on_run_recon"),
            ("Skew-T Sounding", "Specialty Plots", "skewt_icao", "on_run_skewt"),
            ("Cross-Section", "Specialty Plots", "cross_model", "on_run_cross_section"),
            ("Wind Rose", "Specialty Plots", "windrose_icao", "on_run_windrose"),
            ("Meteogram (Observations)", "Specialty Plots", "meteogram_icao", "on_run_meteogram"),
            ("Meteogram (Forecast)", "Specialty Plots", "fcst_meteo_loc", "on_run_fcst_meteogram"),
            ("Ensemble Plume (GEFS)", "Specialty Plots", "gefs_plume_loc", "on_run_gefs_plume"),
            ("AIRMET / SIGMET (Aviation)", "Specialty Plots", "airsig_region", "on_run_airsigmet"),
            ("Climate Indices (MJO/ENSO)", "Specialty Plots", "climate_product", "on_run_climate"),
            ("Anomaly Maps", "Specialty Plots", "anomaly_product", "on_run_anomaly"),
            ("CFS Seasonal Outlook", "Specialty Plots", "cfs_product", "on_run_cfs_maps"),
            ("CFS ENSO / Point Outlook", "Specialty Plots", "cfs_plume_product", "on_run_cfs_plume"),
            ("Hydrology / Rivers", "Specialty Plots", "hydro_product", "on_run_hydro"),
            ("Single River Gauge", "Specialty Plots", "hydro_gauge_loc", "on_run_hydro_gauge"),
            ("Snow (Depth & Water)", "Specialty Plots", "snow_product", "on_run_snow"),
            ("Astronomy (Sun & Moon)", "Specialty Plots", "astro_loc", "on_run_astro"),
            ("Live Sky (animated dome)", "Specialty Plots", "astro_loc", "on_run_live_sky"),
            ("Sun / Day-Night World Map", "Specialty Plots", "astro_loc", "on_run_sun_map"),
            ("Space Weather / Aurora", "Specialty Plots", "spacewx_product", "on_run_space_wx"),
            ("Space Weather Dashboard", "Specialty Plots", "spacewx_chart", "on_run_space_wx_chart"),
            ("HF Radio Propagation", "Specialty Plots", "radiohf_product", "on_run_radio_hf"),
            # Anchored on the Products view; _reveal_subtabs raises the inner
            # Mesoanalysis sub-tab holding the anchor, so plain tab names work.
            ("Polar Chart (Antarctic)", "Mesoanalysis", "polar_product", "on_run_antarctica_polar"),
            ("Polar Chart (Arctic)", "Mesoanalysis", "arc_polar_product", "on_run_arctic_polar"),
            ("Mesoscale (W. Pacific)", "Specialty Plots", "meso_product", "on_run_meso"),
            ("Ocean Waves (GFS-Wave)", "Specialty Plots", "wave_product", "on_run_gfswave"),
            ("Bathymetry (Seabed Depth)", "Specialty Plots", "bathy_product", "on_run_bathy"),
            # Utilities
            ("Airport Weather (METAR)", "Utilities", "metar_icao", "on_run_metar"),
            ("Airport Forecast (TAF)", "Utilities", "taf_icao", "on_run_taf"),
            ("State Alerts List", "Utilities", None, "on_run_alerts"),
            ("Point Forecast", "Utilities", None, "on_run_forecast"),
            ("World Times / Clock", "Utilities", None, "on_run_utc"),
            ("Unit Converter", "Utilities", None, "on_run_convert"),
            ("Pilot Reports (PIREP)", "Utilities", "pirep_icao", "on_run_pirep"),
            ("Forecast Discussion (AFD) & NWS Text", "Utilities",
             "nwstext_type", "on_run_nws_text"),
            ("Buoy Observations", "Utilities", "buoy_station", "on_run_buoy"),
            ("Ship Observations", "Utilities", "ship_near", "on_run_ship"),
            ("Marine Forecast (Coastal / Offshore / High Seas)", "Utilities",
             "marine_type", "on_run_marine"),
            ("Sounding Availability (RAOB)", "Utilities", "raob_cycle",
             "on_run_raob"),
            ("Data Status — is the run up yet?", "Utilities", "status_filter",
             "on_run_datastatus"),
            ("Weather Calculator (heat index, density altitude)", "Utilities",
             "calc_temp", "on_calc_weather"),
            ("Wind Components (head / cross)", "Utilities", "windc_heading",
             "on_calc_wind"),
            ("Range & Bearing", "Utilities", "nav_from", "on_calc_nav"),
            ("Coordinate Converter (DD / DMS / MGRS)", "Utilities",
             "coord_in", "on_calc_coords"),
            ("Time & DTG Converter", "Utilities", "dtg_in", "on_calc_time"),
            ("Cache & Output Housekeeping", "Utilities", None, "on_cache_scan"),
            ("Location Watches", "Utilities", "watch_name", "on_watch_list"),
        ]
        for title, tab, anchor_attr, handler in STATIC:
            anchor = getattr(self, anchor_attr, None) if anchor_attr else None
            run = handler if callable(handler) else getattr(self, handler, None) \
                if handler else None
            idx.append(self._mk_entry(
                title, f"{tab} › {'set up & run' if run else 'open'}", tab,
                self._mk_simple_reveal(tab, anchor, run)))
        return idx

    # Palette trailing-argument routing: which entry field a product's
    # argument lands in ("skewt KFFC" -> the Skew-T ICAO box). Products
    # without a row here simply ignore arguments.
    _PALETTE_ARG_FIELDS = {
        "Storm Tracker / Hurricanes": "trop_storm_id",
        "Hurricane Diagnostics": "tcdiag_storm",
        "Cumulative ACE (Season)": "tcace_target",
        "Mesoscale (W. Pacific)": "meso_storm",
        "Hurricane Hunter Recon": "recon_storm",
        "Skew-T Sounding": "skewt_icao",
        "Wind Rose": "windrose_icao",
        "Meteogram (Observations)": "meteogram_icao",
        "Meteogram (Forecast)": "fcst_meteo_loc",
        "Ensemble Plume (GEFS)": "gefs_plume_loc",
        "CFS ENSO / Point Outlook": "cfs_meteo_loc",
        "Astronomy (Sun & Moon)": "astro_loc",
        "Live Sky (animated dome)": "astro_loc",
        "Sun / Day-Night World Map": "astro_loc",
        "Single River Gauge": "hydro_gauge_loc",
        "Bathymetry (Seabed Depth)": "bathy_loc",
        "Ocean Waves (GFS-Wave)": "wave_pt",
        "Airport Weather (METAR)": "metar_icao",
        "Airport Forecast (TAF)": "taf_icao",
    }

    def _apply_palette_args(self, entry, args):
        """Put a palette argument into the product's main entry field. Two
        bare numbers become a lat/lon pair; anything unrecognized still
        lands in the field, where live validation gets to judge it."""
        name = self._PALETTE_ARG_FIELDS.get(entry.get("title", ""))
        w = getattr(self, name, None) if name else None
        if w is None or not isinstance(w, QLineEdit):
            return
        t = args.strip()
        if " " in t and "/" not in t and "," not in t:
            pair = _parse_latlon(t.replace(" ", "/", 1))
            if pair:
                t = f"{pair[0]:g}/{pair[1]:g}"
        w.setText(t)

    def _reveal_entry(self, entry, launch=False, args=""):
        """Palette callback: remember the pick, then reveal/arm (or run) it.
        Arguments are applied BEFORE reveal so a Ctrl+Enter run uses them."""
        self._push_recent(entry["title"])
        try:
            if args:
                self._apply_palette_args(entry, args)
            entry["reveal"](launch)
        except Exception as e:                       # noqa: BLE001
            self._error(f"Could not open that product:\n{e}")

    # Which product each run handler files under "Recent". Recents used to be
    # written by the palette alone, so a regular who works straight off the
    # tabs -- the normal way to use this app -- never saw their own products in
    # the chip strip or the palette's empty state; it showed the curated
    # starter set forever. A plain string is the product's index title; a
    # callable is handed (self, *the handler's own arguments) and returns it,
    # because a whole region row shares ONE handler and the product is whatever
    # its picker holds at the moment of the run. Every title here has to match
    # one _build_product_index() emits (test_recent_products.py pins that).
    _RECENT_PRODUCT_TITLES = {
        # Regional launcher (Mesoanalysis › Products) — the picker names the
        # product.
        "on_run_conus":      lambda s, *a, **k: s.conus_map_type.currentText(),
        "on_run_conus_past": lambda s, *a, **k: s.conus_past_type.currentText(),
        "on_run_fcst":       lambda s, *a, **k: s.fcst_map_type.currentText(),
        "on_run_atl":        lambda s, *a, **k: s.atl_map_type.currentText(),
        "on_run_au":         lambda s, *a, **k: s.au_map_type.currentText(),
        "on_run_antarctica": lambda s, *a, **k: s.ant_map_type.currentText(),
        "on_run_arctic":     lambda s, *a, **k: s.arc_map_type.currentText(),
        "on_run_wpac":       lambda s, *a, **k: s.wpac_map_type.currentText(),
        "on_run_epac":       lambda s, *a, **k: s.epac_map_type.currentText(),
        "on_run_cpac":       lambda s, *a, **k: s.cpac_map_type.currentText(),
        "on_run_eu":         lambda s, *a, **k: s.eu_map_type.currentText(),
        "on_run_mideast":    lambda s, *a, **k: s.mideast_map_type.currentText(),
        "on_run_antarctica_polar": "Polar Chart (Antarctic)",
        "on_run_arctic_polar":     "Polar Chart (Arctic)",
        # State Maps — the day-per-button suites carry the day in their args.
        "on_generate_state_map":      "State Weather Map",
        "on_generate_ndfd_map":       "State NDFD Forecast",
        "on_generate_city7day":       "City 7-Day Forecast Poster",
        "on_generate_climate_report": "Daily Climate Report (Gauges)",
        "on_generate_state_wwa":      "State Warnings & Alerts (WWA)",
        "on_generate_state_wwanc":    "State Non-Convective W/W",
        "on_generate_state_wwaadv":   "State Advisories",
        "on_generate_state_vis":      "State Visibility & Fog",
        "on_generate_state_ceil":     "State Ceiling",
        "on_generate_state_spc":
            lambda s, code=None, day=1, *a, **k:
                f"State Severe Outlook (SPC Day {day})",
        "on_generate_state_ero":
            lambda s, code=None, day=1, *a, **k:
                f"State Excessive Rain (WPC Day {day})",
        # Satellite & Radar
        "on_run_radar": "Radar (Rain & Storms)",
        "on_run_sat":   "Satellite Imagery",
        # Specialty Plots
        "on_run_tropical":      "Storm Tracker / Hurricanes",
        "on_run_7day_outlook":  "Tropical Outlook (7-Day)",
        "on_run_atl_shear":     "Tropical Wind Shear",
        "on_run_sst_currents":  "Ocean Temps & Currents (SST)",
        "on_run_tc_diag":       "Hurricane Diagnostics",
        "on_run_tc_ace":        "Cumulative ACE (Season)",
        "on_run_recon":         "Hurricane Hunter Recon",
        "on_run_meso":          "Mesoscale (W. Pacific)",
        "on_run_skewt":         "Skew-T Sounding",
        "on_run_cross_section": "Cross-Section",
        "on_run_windrose":      "Wind Rose",
        "on_run_meteogram":     "Meteogram (Observations)",
        "on_run_fcst_meteogram": "Meteogram (Forecast)",
        "on_run_gefs_plume":    "Ensemble Plume (GEFS)",
        "on_run_airsigmet":     "AIRMET / SIGMET (Aviation)",
        "on_run_climate":       "Climate Indices (MJO/ENSO)",
        "on_run_anomaly":       "Anomaly Maps",
        "on_run_cfs_maps":      "CFS Seasonal Outlook",
        "on_run_cfs_plume":     "CFS ENSO / Point Outlook",
        "on_run_hydro":         "Hydrology / Rivers",
        "on_run_hydro_gauge":   "Single River Gauge",
        "on_run_snow":          "Snow (Depth & Water)",
        "on_run_astro":         "Astronomy (Sun & Moon)",
        "on_run_live_sky":      "Live Sky (animated dome)",
        "on_run_sun_map":       "Sun / Day-Night World Map",
        "on_run_space_wx":      "Space Weather / Aurora",
        "on_run_space_wx_chart": "Space Weather Dashboard",
        "on_run_radio_hf":      "HF Radio Propagation",
        "on_run_gfswave":       "Ocean Waves (GFS-Wave)",
        "on_run_bathy":         "Bathymetry (Seabed Depth)",
        # Utilities
        "on_run_metar":    "Airport Weather (METAR)",
        "on_run_taf":      "Airport Forecast (TAF)",
        "on_run_alerts":   "State Alerts List",
        "on_run_forecast": "Point Forecast",
        "on_run_utc":      "World Times / Clock",
        "on_run_convert":  "Unit Converter",
        "on_run_pirep":    "Pilot Reports (PIREP)",
        "on_run_nws_text": "Forecast Discussion (AFD) & NWS Text",
        "on_run_buoy":     "Buoy Observations",
        "on_run_ship":     "Ship Observations",
        "on_run_marine":   "Marine Forecast (Coastal / Offshore / High Seas)",
        "on_run_raob":     "Sounding Availability (RAOB)",
        "on_run_datastatus": "Data Status — is the run up yet?",
    }

    def _install_recent_tracking(self):
        """Wrap every product handler so a run started from the product's own
        tab counts as use, exactly as a pick from the palette does.

        Runs BEFORE the tabs are built, and that ordering is the whole trick: a
        Generate button wired with `_btn("Generate", self.on_run_sat)` keeps a
        reference to the method it found at that moment, so a wrapper installed
        afterwards would only ever be seen by the palette."""
        self._recent_pending = None
        for attr, title in self._RECENT_PRODUCT_TITLES.items():
            fn = getattr(self, attr, None)
            if callable(fn):
                setattr(self, attr, self._recording_handler(fn, title))

    def _recording_handler(self, fn, title):
        """`fn` with the used-it bookkeeping around it. The title is resolved
        BEFORE the run (the handler is free to move a picker) but filed only
        AFTER it, so a handler that bailed to _error() files nothing.

        The wrapper takes *args and Qt reads that as "this slot wants the
        signal's arguments", so a plain Generate button starts handing its
        `clicked(bool)` to handlers that take nothing. Trim the call back to
        the arity of the method actually being wrapped."""
        take = _accepted_arg_count(fn)

        def _run(*a, **kw):
            if take is not None:
                a = a[:take]
            try:
                self._recent_pending = (title(self, *a, **kw)
                                        if callable(title) else title)
            except Exception:                            # noqa: BLE001
                self._recent_pending = None              # never block a run
            try:
                return fn(*a, **kw)
            finally:
                used, self._recent_pending = self._recent_pending, None
                if used:
                    self._push_recent(used)
        return _run

    def _push_recent(self, title):
        """File a product as just-used: newest first, capped at eight, saved.
        A title the index doesn't know is dropped rather than stored — the
        region rows carry products the CONUS-based index doesn't list (MIDEAST's
        "Dust / Shamal Potential"), and a recent nothing can look up is a chip
        that can't be drawn and a palette row that can't be opened."""
        idx = getattr(self, "_product_index", None)
        if not title or (idx and not any(e["title"] == title for e in idx)):
            return
        rp = [t for t in getattr(self, "_recent_products", []) if t != title]
        rp.insert(0, title)
        self._recent_products = rp[:8]
        try:
            self._update_config(recent_products=self._recent_products)
        except Exception:
            pass
        self._refresh_chips()

    def _refresh_chips(self):
        """Rebuild the jump-to chips under the search bar: the user's recents
        first, padded to five with curated starters. A chip click reveals the
        product's tab and arms its pickers — it never launches the run."""
        if getattr(self, "_chip_bar", None) is None \
                or getattr(self, "_product_index", None) is None:
            return
        while self._chip_bar.count():
            item = self._chip_bar.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        by_title = {e["title"]: e for e in self._product_index}
        titles = [t for t in getattr(self, "_recent_products", [])
                  if t in by_title][:5]
        for t in QUICKSTART_PRODUCTS:
            if len(titles) >= 5:
                break
            if t in by_title and t not in titles:
                titles.append(t)
        if not titles:
            return

        lab = QLabel("⚡ " + ("Recent:" if self._recent_products else "Start here:"))
        lab.setStyleSheet(f"color:{C('text_muted')}; font-size:11px; font-weight:bold;")
        self._chip_bar.addWidget(lab)
        for t in titles:
            entry = by_title[t]
            b = QPushButton(t)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(
                "QPushButton {"
                f"  background:{C('surface')}; color:{C('cyan')};"
                f"  border:1px solid {C('border')}; border-radius:10px;"
                "   padding:2px 10px; font-size:11px;"
                "}"
                f"QPushButton:hover {{ border:1px solid {C('cyan')}; }}")
            gloss = entry.get("plain") or ""
            b.setToolTip((gloss + "\n\n" if gloss else "")
                         + "Click to jump to this product's controls "
                           "(it won't run until you press Generate).")
            b.clicked.connect(lambda _c=False, e=entry: self._reveal_entry(e, launch=False))
            self._chip_bar.addWidget(b)
        self._chip_bar.addStretch(1)

    def _palette_ask_ai(self, query, done_cb):
        """Palette callback: route a natural-language query through Claude.

        Runs off the GUI thread; `done_cb(entries, note)` is invoked back on the
        GUI thread with real product-index entries (so Enter / Ctrl+Enter behave
        exactly as they do for a word match)."""
        if fb_ai is None or not fb_ai.available():
            done_cb([], "AI search needs an Anthropic API key (Settings).")
            return
        catalog = [(e["title"], e["tab"], e.get("plain", ""))
                   for e in self._product_index]

        def _finished(result):
            if not result:
                done_cb([], "That search failed — check your API key and network; "
                            "the terminal log has the specific error.")
                return
            done_cb(self._resolve_ai_picks(result.get("picks") or []),
                    result.get("note", ""))

        self._run_ai(lambda: fb_ai.route_query(query, catalog), _finished)

    def _resolve_ai_picks(self, picks):
        """Turn Claude's echoed titles back into live product-index entries.

        Exact title match first; a near-miss (stray punctuation, a reworded
        suffix) falls back to the same fuzzy scorer the typed search uses, and
        anything that still doesn't resolve is dropped rather than shown as a
        row that can't be opened. The entry is copied with `plain` replaced by
        the model's one-line reason, so the existing row renderer displays it."""
        by_title = {e["title"]: e for e in self._product_index}
        out, seen = [], set()
        for p in picks:
            title = str(p.get("title", "")).strip()
            if not title:
                continue
            entry = by_title.get(title)
            if entry is None:
                scored = [(_fuzzy_score(title, e), e) for e in self._product_index]
                scored.sort(key=lambda se: se[0], reverse=True)
                if scored and scored[0][0] >= 40.0:   # near-miss, not a guess
                    entry = scored[0][1]
            if entry is None or entry["title"] in seen:
                continue
            seen.add(entry["title"])
            out.append(dict(entry, plain=str(p.get("why", "")) or entry.get("plain", "")))
        return out

    def _open_palette(self):
        if getattr(self, "_product_index", None) is None:
            return
        # Rebuilt only when AI availability flips, so turning the API key on or
        # off in Settings takes effect without a restart. (Compare the flag, not
        # the bound method — `self._x is not self._x` is always True.)
        want_ai = fb_ai is not None and fb_ai.available()
        if self._palette is None or bool(self._palette._on_ai) != want_ai:
            self._palette = CommandPalette(
                self, self._product_index, self._reveal_entry,
                self._palette_ask_ai if want_ai else None)
        self._palette.open_fresh()
        self._palette.adjustSize()
        pr = self.frameGeometry()
        pg = self._palette.frameGeometry()
        x = pr.center().x() - pg.width() // 2
        y = pr.top() + max(60, pr.height() // 6)
        self._palette.move(max(0, x), max(0, y))
        self._palette.exec()

    def _install_product_helper(self):
        """Wire the always-on plain-English helper strip to every product
        combo, and seed it with the default CONUS product.

        The combos it describes ALL live on the Mesoanalysis tab's Products
        view, so the strip also has to follow tab changes -- otherwise it
        keeps showing the last regional product while you're on, say,
        Specialty Plots, captioning a tab it has nothing to do with."""
        for name in ("conus_map_type", "atl_map_type", "au_map_type",
                     "wpac_map_type", "eu_map_type", "mideast_map_type",
                     "ant_map_type", "arc_map_type", "conus_past_type",
                     "fcst_map_type"):
            cb = getattr(self, name, None)
            if cb is not None:
                cb.currentTextChanged.connect(self._update_product_helper)
        cb = getattr(self, "conus_map_type", None)
        if cb is not None:
            self._update_product_helper(cb.currentText())
        self.tabs.currentChanged.connect(lambda *_: self._refresh_product_helper())
        for sub_attr in ("specialty_subtabs", "satrad_subtabs", "meso_subtabs"):
            sub = getattr(self, sub_attr, None)
            if sub is not None:
                sub.currentChanged.connect(
                    lambda *_: self._refresh_product_helper())
        self._refresh_product_helper()

    def _update_product_helper(self, text):
        """A product picker changed. Remember it, then repaint -- the repaint
        only actually shows it while the Products view is up."""
        if not text:
            return
        self._pe_helper_product = text
        self._refresh_product_helper()

    def _refresh_product_helper(self):
        """Paint the strip for whatever is on screen right now: the selected
        product on Mesoanalysis › Products, the active sub-tab on Specialty
        Plots, a one-line description everywhere else."""
        try:
            tab = self._tab_name(self.tabs.currentIndex())
        except Exception:
            return
        if (tab == "Mesoanalysis"
                and self._sub_tab_name(getattr(self, "meso_subtabs", None))
                == "Products"):
            text = getattr(self, "_pe_helper_product", "")
            if text:
                gloss = PLAIN_ENGLISH.get(text, "")
                self._pe_helper.setText(f"{text}  —  {gloss}" if gloss else text)
                return
            msg = ("Products — analysis and forecast charts for CONUS and every "
                   "overseas region, saved as files. Pick a category, then a "
                   "product.")
        elif tab == "Specialty Plots":
            sub = getattr(self, "specialty_subtabs", None)
            name = self._sub_tab_name(sub)
            msg = SPECIALTY_SUBTAB_HINTS.get(
                name, "Specialty Plots — soundings, meteograms, tropical, climate, "
                      "hydrology, snow and space-weather plots.")
        elif tab == "Satellite & Radar":
            sub = getattr(self, "satrad_subtabs", None)
            name = self._sub_tab_name(sub)
            msg = SATRAD_SUBTAB_HINTS.get(name, TAB_HINTS.get(tab, ""))
        else:
            msg = TAB_HINTS.get(tab, self._PE_HELPER_DEFAULT)
        self._pe_helper.setText(msg)

    def _apply_tab_icons(self):
        self.tabs.setIconSize(QSize(16, 16))
        for i in range(self.tabs.count()):
            ch = TAB_GLYPH.get(self._tab_name(i))
            if ch:
                self.tabs.setTabIcon(i, _emoji_icon(ch, 18))

    # ----------------------------------------------------------------------
    # Jobs dock
    # ----------------------------------------------------------------------
    def _job_title(self, command):
        try:
            parts = [p for p in command[1:] if not str(p).startswith("-")]
            script = os.path.basename(parts[0]) if parts else "job"
            script = re.sub(r"\.py$", "", script)
            extra = str(parts[1]) if len(parts) > 1 else ""
            return f"{script} · {extra}" if extra else script
        except Exception:
            return "job"

    # --- duration ledger ("usually ~2 min" on job cards) -------------------
    def _duration_estimate(self, key):
        """Median of this product's banked runtimes, as a friendly string
        (None until it has run successfully at least once)."""
        samples = [s for s in self._job_durations.get(key, [])
                   if isinstance(s, (int, float)) and s > 0]
        if not samples:
            return None
        med = sorted(samples)[len(samples) // 2]
        if med < 75:
            return f"usually ~{max(5, int(round(med / 5.0)) * 5)} sec"
        return f"usually ~{int(round(med / 60.0))} min"

    def _on_job_finished(self, card, ok):
        """Bank a successful run's duration for its product key (newest 5)."""
        t0 = getattr(card, "_dur_t0", None)
        key = getattr(card, "_dur_key", None)
        if not ok or t0 is None or key is None or getattr(card, "_dur_saved", False):
            return
        card._dur_saved = True
        elapsed = time.time() - t0
        if elapsed < 2:           # instant exits teach the ledger nothing
            return
        hist = [s for s in self._job_durations.get(key, [])
                if isinstance(s, (int, float))]
        self._job_durations[key] = [round(elapsed, 1)] + hist[:4]
        try:
            self._update_config(job_durations=self._job_durations)
        except Exception:
            pass

    # --- friendly job-failure dialog ---------------------------------------
    def _job_error(self, raw):
        """Translate a failed job's log tail into plain language; the raw
        output stays one click away behind the dialog's Details button."""
        headline, advice = "The job failed.", \
            "The last lines of its output are under Details — the full log is " \
            "on the job's card."
        for rx, head, adv in _ERROR_PATTERNS:
            if rx.search(raw):
                headline, advice = head, adv
                break
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle("Job failed")
        box.setText(headline)
        box.setInformativeText(advice)
        box.setDetailedText(raw)
        box.exec()

    @staticmethod
    def _jobs_toggle_style(color):
        return ("QPushButton { background:transparent; border:none; padding:0 2px; "
                f"color:{color}; font-weight:bold; font-size:13px; text-align:left; }}\n"
                f"QPushButton:hover {{ color:{C('text')}; }}")

    def _toggle_jobs_dock(self):
        self._set_jobs_collapsed(not self._jobs_collapsed)

    def _set_jobs_collapsed(self, collapsed, save=True):
        """Hide/show the job-card scroller; the preview pane absorbs the
        freed height (the anim refit machinery rescales a playing loop)."""
        self._jobs_collapsed = bool(collapsed)
        self._jobs_scroll.setVisible(not self._jobs_collapsed)
        self._jobs_toggle.setText("▸ Jobs" if self._jobs_collapsed else "▾ Jobs")
        self._jobs_toggle.setToolTip(
            "Expand the Jobs panel" if self._jobs_collapsed else
            "Collapse the Jobs panel — the preview gets the space")
        if save:
            try:
                self._update_config(jobs_collapsed=self._jobs_collapsed)
            except Exception:
                pass                    # persistence is best-effort

    def _flash_jobs_toggle(self, pulses=6):
        """Pulse the collapsed Jobs toggle cyan<->bright so a freshly spawned
        job doesn't vanish silently behind the folded panel."""
        base, bright = C("cyan"), C("text")

        def _tick(n):
            if not self._jobs_collapsed or n <= 0:
                color = base
            else:
                color = bright if n % 2 else base
            self._jobs_toggle.setStyleSheet(self._jobs_toggle_style(color))
            if n > 0 and self._jobs_collapsed:
                QTimer.singleShot(350, lambda: _tick(n - 1))

        _tick(pulses)

    def _update_jobs_placeholder(self):
        self._jobs_hint.setVisible(not self._job_cards)

    def _make_job_card(self, title, closable=True):
        card = JobCard(title, closable=closable)
        card.request_close.connect(self._close_job_card)
        card.sig_finished.connect(lambda ok, c=card: self._on_job_finished(c, ok))
        # Insert before the trailing stretch.
        self._jobs_layout.insertWidget(self._jobs_layout.count() - 1, card)
        self._job_cards.append(card)
        self._prune_jobs()
        self._update_jobs_placeholder()
        if self._jobs_collapsed:
            self._flash_jobs_toggle()
        QTimer.singleShot(30, lambda: self._jobs_scroll.verticalScrollBar().setValue(
            self._jobs_scroll.verticalScrollBar().maximum()))
        return card

    def _kill_all_jobs(self):
        """SIGTERM every live job's process group, give them ~2 s to die, then
        SIGKILL stragglers. Runs on window close and again at interpreter exit
        (no-op when nothing is running), so closing FrostByte can no longer
        strand render trees at 100% CPU."""
        live = []
        for r in list(self._runners):
            p = getattr(r, "process", None)
            if p is not None and p.poll() is None:
                r.kill_tree()
                live.append(r)
        if not live:
            return
        deadline = time.time() + 2.0
        while time.time() < deadline and any(r.process.poll() is None for r in live):
            time.sleep(0.05)
        for r in live:
            if r.process.poll() is None:
                r.kill_tree(signal.SIGKILL)

    # ----------------------------------------------------------------------
    # Window sizing / maximize
    # ----------------------------------------------------------------------
    def _apply_default_geometry(self):
        """Open at a sensible size for the current screen and center it.

        The old fixed ``resize(900, 900)`` opened small, square, and off-center
        — and below the layout's own ~1153 px minimum width, so the window
        manager clamped it oddly. Size to a large fraction of the *available*
        screen (work area, excluding panels/taskbar) instead, clamped so it
        always fits and never comes up cramped."""
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        w = min(max(1200, int(avail.width() * 0.82)), avail.width())
        h = min(max(820, int(avail.height() * 0.90)), avail.height())
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w) // 2,
                  avail.y() + (avail.height() - h) // 2)

    def closeEvent(self, ev):
        # A folder move is the one background job that is touching files the
        # user already has. It runs on a daemon thread, so quitting stops it
        # where it stands — ask first, and say what stopping it leaves behind.
        if getattr(self, "_output_move_running", False):
            if QMessageBox.question(
                    self, "Still moving your maps",
                    "FrostByte is still moving files to your new output "
                    "folder.\n\nClosing now stops it partway: what has already "
                    "moved is in the new folder and the rest stays in the old "
                    "one. Nothing is lost either way.\n\nClose anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                ev.ignore()
                return
        self._save_ui_state()
        self._kill_all_jobs()
        # Capture the pop-out state while the windows are still open -- the
        # put-back below would otherwise save every map as parked on its tab.
        self._save_map_popouts()
        self._map_popout_freeze = True   # ...and the put-back must not undo it
        # A popped-out sector map is a VISIBLE TOP-LEVEL WINDOW of its own, so
        # quitOnLastWindowClosed does not fire while one is up: quitting the app
        # left the map on screen with nothing behind it. Put it back on its tab
        # first -- it is a child of this window and goes down with it from
        # there. Same reasoning as the bathymetry server below: a child window
        # is not guaranteed a closeEvent when the main window goes down.
        for attr in ("sat_map_panel", "radar_map_panel"):
            panel = getattr(self, attr, None)
            if panel is not None and getattr(panel, "popped_out", False):
                panel.set_popped_out(False)
        # The bathymetry map server is not a job, so _kill_all_jobs never sees
        # it. Its window would normally stop it, but a child dialog is not
        # guaranteed a closeEvent when the main window goes down — and a
        # listening socket that outlives the app is the worst kind of orphan.
        win = getattr(self, "_bathy_map_win", None)
        if win is not None:
            win.stop_server()
        # The globe auto-refresh subprocess dies with the app: a build left
        # running would finish into the preview scratch nobody is watching.
        # Teardown must be QUIET and COMPLETE: disconnect finished first, or
        # the kill's own emission runs _globe_auto_done against a window
        # that is being destroyed; and wait for the OS child, or Qt tears
        # the QProcess down mid-run ("Destroyed while process is still
        # running") and the late signal lands on a dead wrapper
        # (RuntimeError on proc.deleteLater, closing mid-fronto700 build).
        gproc = getattr(self, "_globe_auto_proc", None)
        if gproc is not None:
            self._globe_auto_proc = None
            try:
                gproc.finished.disconnect()
            except Exception:                             # noqa: BLE001
                pass
            try:
                gproc.kill()
                gproc.waitForFinished(3000)
            except Exception:                             # noqa: BLE001
                pass
        proc = getattr(self, "_bathy_map_proc", None)   # browser-fallback path
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM) if os.name == "posix" else proc.terminate()
            except OSError:
                pass
        super().closeEvent(ev)

    def _close_job_card(self, card):
        """✕ on a card: if the job is still running, cancel its whole process
        tree first (SIGTERM now, SIGKILL for anything still alive in 2.5 s),
        then drop the card."""
        card.cancelled = True
        card.done = True
        runner = getattr(card, "runner", None)
        if (runner is not None
                and getattr(runner, "process", None) is not None
                and runner.process.poll() is None):
            runner.kill_tree()
            QTimer.singleShot(2500, lambda r=runner: r.kill_tree(signal.SIGKILL))
        self._remove_job_card(card)

    def _remove_job_card(self, card):
        try:
            self._job_cards.remove(card)
        except ValueError:
            pass
        card.setParent(None)
        card.deleteLater()
        self._update_jobs_placeholder()

    def _clear_finished_jobs(self):
        for card in list(self._job_cards):
            if card.closable and card.done:
                self._remove_job_card(card)

    def _open_output_folder(self):
        """Open the folder where maps + a-deck .dat files are saved, in the OS file
        browser. Same cross-platform idiom the guide/anim openers use.

        Reads fb_paths at call time, not the module constant, so it follows the
        folder the user picked in Settings without a restart."""
        out = fb_paths.OUTPUT_DIR
        try:
            os.makedirs(out, exist_ok=True)
            if sys.platform.startswith("darwin"):
                subprocess.run(["open", out])
            elif os.name == "nt":
                os.startfile(out)  # type: ignore[attr-defined]
            else:
                subprocess.run(["xdg-open", out])
        except Exception as e:
            print(f"[GUI] could not open output folder {out}: {e}")

    # --- "where is my map?" -------------------------------------------------
    # The root of the output tree is a bad answer to that question. It holds one
    # folder per product and a dated folder inside each of those, so a hundred
    # folders open and none of them is obviously yours — and with preview-first
    # on, the render still on screen is not in the tree AT ALL until 💾 Save.
    # People pressed the bottom-bar button, got the root, and concluded their
    # product hadn't been made. So the bottom-bar button lands on the file
    # itself; the plain root opener stays on the Settings and Utilities buttons,
    # where the root is what was actually asked for.
    def _find_my_output(self):
        path = self._current_result_path()
        if path and os.path.exists(path) and not self._is_preview_path(path):
            self._reveal_in_file_browser(path)
            self._flash_status(f"📁 Opened {os.path.dirname(os.path.abspath(path))}")
            return

        # On screen but never kept: say so, rather than opening a folder it
        # isn't in and letting the empty listing do the explaining.
        if 0 <= self._result_idx < len(self._results):
            d = self._results[self._result_idx]
            src = d.get("dir") if d.get("kind") == "anim" else d.get("path")
            if src and self._is_preview_path(src) and os.path.exists(src):
                self._offer_save_then_reveal()
                return

        # Nothing usable on screen: the most recent thing actually saved is the
        # next best answer.
        newest = self._newest_saved_path()
        if newest:
            self._reveal_in_file_browser(newest)
            self._flash_status(f"📁 Opened your most recent saved result — "
                               f"{os.path.dirname(newest)}")
            return

        self._open_output_folder()
        self._info("Nothing saved yet",
                   "Your output folder is empty:\n\n"
                   f"{fb_paths.OUTPUT_DIR}\n\n"
                   "Renders show up in the Preview deck first and land here only "
                   "when you press 💾 Save. Once you do, they are filed as\n"
                   "output/<product>/<date>/ — one folder per product, one per "
                   "day inside it.\n\n"
                   "Turn this off under Settings → Preview before saving if you "
                   "would rather every render went straight to the folder.")

    def _open_parent_product_folder(self):
        """📁 Parent product folder: one level up from the map — the product's
        own folder, holding every dated run of it. The answer to "what else have
        I made of this?", where Find my map answers "where is this one?".

        A preview that was never saved names a product with no folder in the
        output tree yet; that falls back to the root and says why, rather than
        opening a folder that isn't there."""
        path = self._current_result_path() or self._newest_saved_path()
        folder = self._product_folder_for(path)
        if folder:
            self._reveal_in_file_browser(folder)
            self._flash_status(f"📁 Opened {folder} — every dated run of that "
                               f"product.")
            return
        self._open_output_folder()
        if path and self._is_preview_path(path):
            self._flash_status("Nothing saved for that product yet — opened your "
                               "output folder instead. 💾 Save puts the result on "
                               "screen into a folder of its own.")

    @staticmethod
    def _product_folder_for(path):
        """``<OUTPUT_DIR>/<product>/`` for a result path, or None.

        The product is the first component of the path relative to whichever root
        it sits under; the scratch mirrors the output tree's <product>/<date>/
        shape exactly, so an unkept preview names its product just as well as a
        kept file does. The folder still has to exist to be worth opening."""
        if not path:
            return None
        path = os.path.abspath(path)
        for root in (fb_paths.OUTPUT_DIR, PREVIEW_ROOT):
            try:
                rel = os.path.relpath(path, root)
            except ValueError:            # different drive on Windows
                continue
            if rel.startswith(os.pardir) or rel == os.curdir:
                continue
            folder = os.path.join(fb_paths.OUTPUT_DIR, rel.split(os.sep)[0])
            if os.path.isdir(folder):
                return folder
        return None

    def _newest_saved_path(self):
        """Most recent result that is actually in the output tree: this session's
        slides first, then the tree itself. None when nothing has been saved."""
        for d in reversed(self._results):
            kept = d.get("saved")
            if kept and os.path.exists(kept):
                return os.path.abspath(kept)
        return self._newest_output_file()

    def _offer_save_then_reveal(self):
        """The on-screen result is still an unkept preview. Explain that in the
        one place the user will read it, and offer the press that fixes it."""
        resp = QMessageBox.question(
            self, "Not saved yet",
            "The result on screen hasn't been saved, so it isn't in your output "
            "folder yet — that's why it isn't there.\n\n"
            "Renders wait in the preview scratch while you look at them; 💾 Save "
            "is what copies one into output/<product>/<date>/.\n\n"
            "Save it now and open its folder?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if resp != QMessageBox.StandardButton.Yes:
            self._open_output_folder()
            return
        self._save_current_result()
        path = self._current_result_path()
        if path and os.path.exists(path) and not self._is_preview_path(path):
            self._reveal_in_file_browser(path)
        else:                                 # save failed and already said so
            self._open_output_folder()

    @staticmethod
    def _newest_output_file():
        """Newest file in the output tree, found by walking the two levels the
        tree actually has (<product>/<YYYYMMDD>/) rather than the whole thing —
        a season's worth of animation frames is not something to walk to answer
        a button press. Returns None for an empty or unreadable tree.

        Empty dated folders are stepped over rather than opened: a run that made
        its folder and then wrote nothing is the most recent thing in the tree by
        mtime, and landing someone in it is the very confusion this is here to
        end."""
        root = fb_paths.OUTPUT_DIR
        days = []
        try:
            for product in os.scandir(root):
                if not product.is_dir() or product.name.startswith("_"):
                    continue              # _attic and friends aren't products
                try:
                    days += [(d.stat().st_mtime, d.path)
                             for d in os.scandir(product.path) if d.is_dir()]
                except OSError:
                    continue
        except OSError:
            return None
        for _, day in sorted(days, reverse=True)[:_NEWEST_OUTPUT_TRIES]:
            newest, newest_m = None, -1.0
            try:
                for entry in os.scandir(day):
                    m = entry.stat().st_mtime
                    if m > newest_m:
                        newest, newest_m = entry.path, m
            except OSError:
                continue
            if newest:
                return newest
        return None

    # --- preview scratch: look first, keep on purpose -----------------------
    # A render used to land in the output tree whether or not it was any good,
    # so the folder filled with attempts and the keepers had to be picked out
    # of them afterwards. Now a run writes to PREVIEW_ROOT, the deck and the
    # pop-out show it from there unchanged, and 💾 Save is what puts a copy in
    # the output tree. Turning the Settings switch off restores the old
    # behavior wholesale — runs go straight to output and no Save button
    # appears, because there is nothing left to decide.
    def _job_out_root(self):
        """Output root for a job about to start: the scratch, or None for the
        product's own default (which is the real output tree)."""
        if not getattr(self, "preview_first", True):
            return None
        try:
            os.makedirs(PREVIEW_ROOT, exist_ok=True)
        except OSError:
            return None                  # unwritable scratch: keep the old path
        return PREVIEW_ROOT

    def _out_dir(self, product):
        """Dated per-product folder for a path the GUI computes itself (the
        --out flags). Mirrors fb_paths.output_dir under whichever root this run
        is writing to, so the two sides of a save always line up."""
        root = self._job_out_root()
        if root is None:
            return fb_paths.output_dir(product)
        d = os.path.join(root, str(product), datetime.now().strftime("%Y%m%d"))
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            return fb_paths.output_dir(product)
        return d

    @staticmethod
    def _is_preview_path(path):
        """True for a file still sitting in the scratch, i.e. not kept yet."""
        if not path:
            return False
        try:
            return os.path.commonpath([os.path.abspath(path), PREVIEW_ROOT]) \
                == PREVIEW_ROOT
        except ValueError:               # different drive on Windows
            return False

    def _preview_paths(self, paths):
        """Which of `paths` are still unkept previews."""
        return [p for p in (paths or []) if self._is_preview_path(p)]

    def _mark_result_saved(self, src, kept):
        """Record that the deck slide backed by `src` now has a copy at `kept`,
        so its Save button reads ✓ Saved and Folder reveals the real file. Used
        by the paths that keep a preview as a side effect of something else
        (GIS export)."""
        for d in self._results:
            if d.get("path") == src or d.get("dir") == src or d.get("mp4") == src:
                d["saved"] = kept
        self._update_deck_nav()

    @staticmethod
    def _keep_preview(path):
        """Copy one previewed file (or an animation's whole frames folder) into
        the output tree at the matching path, along with the rest of what that
        run wrote. Returns the kept path — the file that was asked for, not the
        companions (see _run_companions for what else rides along).

        The relative path is what carries <product>/<YYYYMMDD>/<name> across, so
        a kept file is indistinguishable from one a pre-preview build wrote —
        same folder, same name, and the Folder button lands on it.

        The browser-side viewer rides along. A product that writes one (the
        interactive Skew-T, meteogram, plume and track pages) puts it beside the
        image under the same stem, and keeping only the image left it in the
        scratch for the sweep to delete three days later — half of a saved
        product quietly expiring, with the button that opens it still on screen.
        Carrying it is best-effort and deliberately silent on failure: the
        return value is still the file the caller asked to keep, which is what
        ✓ Saved and the Folder button key off, and a sidecar that will not copy
        must not turn a successful save into an error dialog."""
        src = os.path.abspath(path)
        rel = os.path.relpath(src, PREVIEW_ROOT)
        # fb_paths at call time, not the module constant: a preview kept after
        # the output folder was changed in Settings belongs in the NEW folder.
        dst = os.path.join(fb_paths.OUTPUT_DIR, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isdir(src):
            # An animation: the whole frames folder (MP4 included) comes across
            # as one tree, and there is no sidecar to look for beside it.
            shutil.copytree(src, dst, dirs_exist_ok=True)
            return dst
        shutil.copy2(src, dst)
        side = os.path.splitext(src)[0] + ".html"
        # `side != src` matters: keeping the viewer itself would otherwise copy
        # the file onto its own destination.
        if side != src and os.path.isfile(side):
            try:
                shutil.copy2(side, os.path.splitext(dst)[0] + ".html")
            except OSError as e:
                print(f"[GUI] could not keep the interactive copy {side}: {e}")
        # The rest of what this run wrote. Same best-effort rule as the viewer
        # above: a companion that will not copy must not turn a good save into
        # an error, because the file the caller asked to keep is already kept.
        for c_src, c_rel in WeatherLauncherApp._run_companions(src):
            c_dst = os.path.join(fb_paths.OUTPUT_DIR, c_rel)
            try:
                if os.path.exists(c_dst):
                    a, b = os.stat(c_src), os.stat(c_dst)
                    if a.st_size == b.st_size and \
                            int(a.st_mtime) == int(b.st_mtime):
                        continue          # already carried by a sibling slide
                os.makedirs(os.path.dirname(c_dst), exist_ok=True)
                shutil.copy2(c_src, c_dst)
            except OSError as e:
                print(f"[GUI] could not keep {c_src}: {e}")
        return dst

    def _mesoanalysis_scratch_path(self, label, ext=".png"):
        """Where a live mesoanalysis save lands in the preview scratch:
        the same <product>/<YYYYMMDD>/<name> layout the scratch sweep and
        💾 Save already understand, so the deck cannot tell one of these
        slides from one a subprocess wrote."""
        stamp = datetime.now().strftime("%Y%m%d")
        ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        slug = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_") or "chart"
        out_dir = os.path.join(PREVIEW_ROOT, "mesoanalysis", stamp)
        os.makedirs(out_dir, exist_ok=True)
        return os.path.join(out_dir, f"{slug}_{ts}{ext}")

    def _keep_mesoanalysis_globe(self, pixmap, label, where):
        """The GLOBE pane, captured, into the preview scratch and onto the
        deck — _keep_mesoanalysis_preview's globe-shaped twin.

        The globe is a web view, and the deck holds image/text/anim
        slides, so what goes on the deck is the picture: the capture
        carries the canvas AND the page's own chrome (title card, jet
        key, colorbar), which is the whole read. The interactive HTML is
        NOT what this keeps — the pane's own 'Save to output folder'
        button is that, and it files the page itself.

        Same road as every other product: scratch first, deck second, and
        the deck's own 💾 Save is what puts it in the output tree.
        Returns the path saved, or None if the write failed."""
        try:
            path = self._mesoanalysis_scratch_path(label)
            if not pixmap.save(path):
                raise OSError("Qt could not encode the capture")
        except OSError as e:
            self._flash_status(f"⚠ Could not save preview: {e}")
            return None
        self._on_image_result(path, title=f"{label} — {where}")
        return path

    def _keep_mesoanalysis_preview(self, fig, label, where):
        """Write a live mesoanalysis figure into the preview scratch and push
        it onto the result deck, as if a launcher run had just finished.

        Mesoanalysis draws in-process and writes no file of its own (see
        fb_mapwin's module docstring for why that split exists), so this IS
        its save path: same <product>/<YYYYMMDD>/<name> layout the scratch
        sweep and 💾 Save already understand, so the deck cannot tell this
        slide apart from one a subprocess wrote. Returns the path saved, or
        None if the write failed."""
        stamp = datetime.now().strftime("%Y%m%d")
        ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        slug = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_") or "chart"
        out_dir = os.path.join(PREVIEW_ROOT, "mesoanalysis", stamp)
        try:
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, f"{slug}_{ts}.png")
            fig.savefig(path, facecolor=fig.get_facecolor())
        except OSError as e:
            self._flash_status(f"⚠ Could not save preview: {e}")
            return None
        self._on_image_result(path, title=f"{label} — {where}")
        return path

    def _keep_mesoanalysis_loop(self, figs, label, where, fps, progress=None):
        """Write a live mesoanalysis hour fan into the preview scratch as an
        animation and push it onto the result deck, as if an --animate
        launcher run had just finished.

        _keep_mesoanalysis_preview's loop-shaped twin, with the same division
        of labor: the panel knows the figures, this knows the scratch and the
        deck. The whole frames folder lives under one dated dir, so the
        deck's 💾 Save carries it (MP4 included) into the output tree as one
        tree — the anim path _keep_preview already walks.

        Frames are written ONE PER EVENT-LOOP TURN rather than in a blocking
        for-loop: two dozen savefig calls are ten-plus seconds, and the pane
        must keep painting (and the render queue keep pumping) while they
        happen. The MP4 encode then runs on a worker thread; ffmpeg is a
        subprocess and the GUI thread has no business waiting on it.

        Returns True when the save STARTED (the deck slide arrives when the
        encode finishes), False when it could not. `progress` is called as
        progress(frames_done, frames_total) after each frame, and once more
        at (total, total) when the slide has been pushed or the save died —
        the panel re-arms its button off that final call, so every exit path
        below must reach it."""
        figs = list(figs)
        n = len(figs)
        notify = progress if callable(progress) else (lambda done, total: None)
        if n < 2:
            return False
        if getattr(self, "_meso_loop_busy", False):
            self._flash_status("A loop save is already running — one at a time.")
            return False
        stamp = datetime.now().strftime("%Y%m%d")
        ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        slug = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_") or "loop"
        out_dir = os.path.join(PREVIEW_ROOT, "mesoanalysis", stamp,
                               f"{slug}_{ts}")
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            self._flash_status(f"⚠ Could not save the loop: {e}")
            return False
        self._meso_loop_busy = True
        title = f"{label} — {where}"
        frames = []

        def _finish(mp4, note):
            self._meso_loop_busy = False
            if len(frames) >= 2:
                self._on_anim_result(out_dir, len(frames), fps, mp4, note,
                                     title=title)
            else:
                self._flash_status("⚠ The loop save failed — its frames "
                                   "could not be written.")
            notify(n, n)

        def _encode():
            if len(frames) < 2:
                _finish("", "")
                return
            # Frame geometry is read HERE, on the GUI thread; the worker only
            # needs the finished filter string.
            vf = _anim_pad_filter(frames[0])

            def _worker():
                mp4, note = _encode_anim_mp4(out_dir, frames, fps, vf)
                self.sig_invoke.emit(lambda: _finish(mp4, note))
            threading.Thread(target=_worker, daemon=True).start()

        def _step(i):
            if i >= n:
                _encode()
                return
            # Named by frames WRITTEN, not by index: ffmpeg reads frame_%03d
            # and stops at the first hole, so a figure that fails to save is
            # skipped rather than truncating the loop behind it.
            path = os.path.join(out_dir, f"frame_{len(frames):03d}.png")
            try:
                figs[i].savefig(path, facecolor=figs[i].get_facecolor())
                frames.append(path)
            except Exception as e:
                print(f"[GUI] loop frame {i} failed: {e}")
            notify(i + 1, n)
            QTimer.singleShot(0, lambda: _step(i + 1))

        QTimer.singleShot(0, lambda: _step(0))
        return True

    @staticmethod
    def _run_companions(src):
        """The other files THIS run wrote beside `src` in the scratch, as
        [(source, path relative to the output root)].

        Two shapes, both of them older than the preview scratch:

        * THE DATED TWIN. A product saves its picture twice -- a stable
          `<product>/<stem>.png` that every run overwrites, and a timestamped
          `<product>/<YYYYMMDD>/<stem>_<ts>.png` that is the copy you go back to
          weeks later. The stable path is the one the run prints, so it is the
          only one the deck ever knew about, and keeping a preview carried the
          overwritable half while the archive copy stayed in the scratch for the
          sweep to delete three days on. Every state map saves this way (the WWA
          slices, the SPC outlooks, the flagship and forecast maps), so the
          whole family quietly stopped keeping history.
        * THE STAMPED SET. city_discussion writes one run under a single stamp:
          the two cards, the editable text, the draft JSON, the post pack. Only
          the cards are slides, so the text half was being lost the same way --
          and the draft JSON is what re-renders a card without paying for
          another model run.
        * THE GEOREF SIDECAR. A georeferenced map carries `<png>.geo.json` --
          appended to the whole filename, not the stem, so the .html rule above
          walked straight past it. Losing it is not cosmetic: click-to-inspect
          and GIS export both gate on the sidecar being there (see
          _latlon_from_sidecar and _run_gis_export), so a kept map went dead to
          both. _run_gis_export already kept it by hand on its way out; every
          other save did not.

        Best-effort throughout: anything that cannot be worked out is simply not
        carried, and the file the caller asked for is unaffected."""
        out = []
        try:
            rel = os.path.relpath(src, PREVIEW_ROOT)
            src_mtime = os.path.getmtime(src)
        except (ValueError, OSError):
            return out
        parts = rel.split(os.sep)
        name = parts[-1]
        stem, ext = os.path.splitext(name)

        # -- the dated twin of a stable copy ---------------------------------
        # Only a file sitting at the product's top level has one; the dated copy
        # is already where it belongs.
        #
        # By name where the names agree, by content where they do not. Most
        # products stamp the same stem (ga_wwa_alerts -> ga_wwa_alerts_<ts>),
        # but the flagship state maps do not: the dated copy is
        # <st>_hrrr_weather_<ts>.png and the stable one <st>_detailed_weather
        # .png. Both halves come out of one buffer, so identical bytes written
        # in the same moment identify the twin even when the stem changed --
        # and that spelling is the archive's, going back years, so it is the
        # matching that gives and not the filenames.
        if len(parts) == 2:
            product = parts[0]
            prod_dir = os.path.join(PREVIEW_ROOT, product)
            try:
                src_size = os.path.getsize(src)
            except OSError:
                src_size = -1
            by_name, by_content = [], []
            try:
                days = sorted(d for d in os.listdir(prod_dir)
                              if len(d) == 8 and d.isdigit())
            except OSError:
                days = []
            for day in days:
                day_dir = os.path.join(prod_dir, day)
                try:
                    entries = os.listdir(day_dir)
                except OSError:
                    continue
                for fn in entries:
                    f_stem, f_ext = os.path.splitext(fn)
                    if f_ext != ext or not PREVIEW_RUN_STAMP.search(f_stem):
                        continue
                    p = os.path.join(day_dir, fn)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    if abs(st.st_mtime - src_mtime) > PREVIEW_TWIN_WINDOW:
                        continue
                    hit = (st.st_mtime, os.path.join(product, day, fn), p)
                    if f_stem.startswith(stem + "_") and \
                            PREVIEW_RUN_STAMP.fullmatch(f_stem[len(stem):]):
                        by_name.append(hit)
                    elif st.st_size == src_size:
                        by_content.append(hit)
            twin = max(by_name) if by_name else None
            while twin is None and by_content:
                cand = max(by_content)
                by_content.remove(cand)
                try:
                    if filecmp.cmp(src, cand[2], shallow=False):
                        twin = cand
                except OSError:
                    pass
            if twin is not None:
                out.append((twin[2], twin[1]))
                if os.path.isfile(twin[2] + ".geo.json"):
                    out.append((twin[2] + ".geo.json", twin[1] + ".geo.json"))

        # -- the georef sidecar ----------------------------------------------
        if os.path.isfile(src + ".geo.json"):
            out.append((src + ".geo.json", rel + ".geo.json"))

        # -- the rest of a stamped set ---------------------------------------
        m = PREVIEW_RUN_STAMP.search(stem)
        if m:
            stamp = m.group(1)
            src_dir = os.path.dirname(src)
            rel_dir = os.path.dirname(rel)
            try:
                entries = sorted(os.listdir(src_dir))
            except OSError:
                entries = []
            for fn in entries:
                if fn == name or stamp not in fn:
                    continue
                p = os.path.join(src_dir, fn)
                if os.path.isfile(p):
                    out.append((p, os.path.join(rel_dir, fn)))
        # A georef sidecar carrying its image's run stamp answers to both of
        # the last two rules; the caller should hear about it once.
        return list(dict.fromkeys(out))

    def _sweep_preview_scratch(self):
        """Drop unsaved renders older than PREVIEW_KEEP_DAYS. Runs in a daemon
        thread at launch — nothing here touches Qt, and a scratch sweep must
        never be a reason the window is slow to come up."""
        cutoff = time.time() - PREVIEW_KEEP_DAYS * 86400

        def _drop_if_stale(path):
            try:
                if os.path.getmtime(path) >= cutoff:
                    return
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
            except OSError:
                pass

        try:
            for name in os.listdir(PREVIEW_ROOT):
                top = os.path.join(PREVIEW_ROOT, name)
                # <product>/<YYYYMMDD>/ for the static runs, loose files for the
                # interactive scratch — age each of them on its own.
                if os.path.isdir(top):
                    for entry in os.listdir(top):
                        _drop_if_stale(os.path.join(top, entry))
                    try:
                        if not os.listdir(top):
                            os.rmdir(top)
                    except OSError:
                        pass
                else:
                    _drop_if_stale(top)
        except (OSError, FileNotFoundError):
            pass                          # no scratch yet, or one we can't read

    @staticmethod
    def _empty_scratch():
        """Delete everything inside PREVIEW_ROOT. Returns how many top-level
        entries resisted.

        The folder itself stays: a run about to start expects to find it (and
        _job_out_root makes it again if not) — what matters is that it is empty.
        Symlinks are unlinked rather than followed, so a scratch someone has
        pointed at their own folder can't take that folder's contents with it."""
        failed = 0
        try:
            entries = os.listdir(PREVIEW_ROOT)
        except OSError:
            return 0                      # no scratch yet, or one we can't read
        for name in entries:
            path = os.path.join(PREVIEW_ROOT, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            except OSError:
                failed += 1
        return failed

    def _refresh_scratch_status(self):
        """Say how much is sitting in the scratch, so Clear is a decision and
        not a guess.

        Counted on a worker thread: an animation leaves a few thousand frames
        behind, and opening Settings must not wait on a walk of them."""
        lbl = getattr(self, "scratch_status_label", None)
        if lbl is None:
            return

        def _show(files, total, complete):
            if not files:
                lbl.setText("Nothing waiting in the scratch right now.")
                return
            count = f"{files:,}" if complete else f"at least {files:,}"
            size = ("" if not total else
                    f", {self._fmt_bytes(total)}{'' if complete else '+'}")
            lbl.setText(f"{count} unsaved file{'' if files == 1 else 's'}{size} "
                        f"in {PREVIEW_ROOT}")

        def _thread():
            try:
                files, total, complete = self._scan_tree(PREVIEW_ROOT)
            except OSError:
                files, total, complete = 0, 0, True
            self.sig_invoke.emit(lambda: _show(files, total, complete))

        threading.Thread(target=_thread, daemon=True).start()

    def _clear_preview_scratch(self):
        """Empty the preview scratch now rather than waiting for the sweep.

        Everything in there is by definition a render nobody pressed Save on, so
        the output tree is untouched — but it is still a delete of files someone
        might still want, so it happens on a Yes and on nothing else."""
        # A render in flight is writing into the scratch this second; pulling the
        # folder out from under it would destroy the result it is halfway through.
        if [c for c in getattr(self, "_job_cards", [])
                if not getattr(c, "done", True) and not getattr(c, "cancelled", False)]:
            self._info("Renders are still running",
                       "The preview scratch is where a running render writes, so "
                       "it can't be cleared right now. Try again once the jobs in "
                       "the panel have finished.")
            return
        files, total, complete = self._scan_tree(PREVIEW_ROOT)
        if not files:
            self._flash_status("The preview scratch is already empty.")
            self._refresh_scratch_status()
            return
        # The slides on the deck are the ones a user can still see and save, so
        # they get counted by name rather than folded into the file total.
        unkept = sum(
            1 for d in self._results if not d.get("saved") and self._is_preview_path(
                d.get("dir") if d.get("kind") == "anim" else d.get("path")))
        count = f"{files:,}" if complete else f"at least {files:,}"
        size = ("" if not total else
                f" ({self._fmt_bytes(total)}{'' if complete else '+'})")
        warn = ("" if not unkept else
                f"\n\n{unkept} result{'' if unkept == 1 else 's'} on the Preview "
                f"deck {'has' if unkept == 1 else 'have'} not been saved yet — "
                "press 💾 Save on the ones you want first, because this deletes "
                "the files behind them.")
        if QMessageBox.question(
                self, "Clear the preview scratch?",
                f"{count} unsaved file{'' if files == 1 else 's'}{size} are in "
                f"FrostByte's preview scratch:\n{PREVIEW_ROOT}\n\nDelete them?\n\n"
                "Charts you already saved live in your output folder and are not "
                "touched." + warn,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._scratch_clear_btn.setEnabled(False)
        self.scratch_status_label.setText("Clearing the scratch…")

        def _done(failed):
            self._scratch_clear_btn.setEnabled(True)
            # A slide whose file just went away loses its 💾 Save button rather
            # than offering a copy that would fail.
            self._update_deck_nav()
            self._refresh_scratch_status()
            if failed:
                self._error(f"{failed:,} item{'' if failed == 1 else 's'} could "
                            f"not be deleted and are still in:\n{PREVIEW_ROOT}",
                            title="Preview scratch")
                return
            freed = ("" if not total else
                     f" — {self._fmt_bytes(total)}{'' if complete else '+'} freed")
            self._flash_status(f"Preview scratch cleared{freed}.")

        def _thread():
            failed = self._empty_scratch()
            self.sig_invoke.emit(lambda: _done(failed))

        threading.Thread(target=_thread, daemon=True).start()

    def _save_current_result(self):
        """💾 Save: keep the slide on screen. Animations keep their whole frames
        folder (the MP4 lives inside it), so the deck's player still works off
        the copy the next time it is opened."""
        if not (0 <= self._result_idx < len(self._results)):
            return
        d = self._results[self._result_idx]
        src = d.get("dir") if d.get("kind") == "anim" else d.get("path")
        if not (src and self._is_preview_path(src) and os.path.exists(src)):
            return
        try:
            kept = self._keep_preview(src)
        except OSError as e:
            self._error(f"Could not save to your output folder:\n{e}")
            return
        d["saved"] = kept
        self._update_deck_nav()
        self._flash_status(f"💾 Saved to {kept}")

    def _find_last_result(self, tag):
        """Newest deck slide carrying `tag` (set by _spawn_job(..., tag=...)
        at generate time), or None. Lets a row-local control find its own
        latest result without hunting through every other product's slides."""
        for i in range(len(self._results) - 1, -1, -1):
            if self._results[i].get("tag") == tag:
                return i
        return None

    def _jump_to_tagged_result(self, tag, no_result_msg):
        """Bring the newest slide carrying `tag` on screen (Preview tab) and
        return it, or flash `no_result_msg` and return None if nothing with
        that tag has been generated yet this session."""
        i = self._find_last_result(tag)
        if i is None:
            self._flash_status(no_result_msg)
            return None
        self._result_idx = i
        self._render_current(flash=True)
        self._goto_tab("Preview")
        return self._results[i]

    def _flash_status(self, msg, seconds=6):
        """Say something on the always-on helper strip, then hand the strip
        back to whatever it was describing."""
        try:
            self._pe_helper.setText(msg)
            QTimer.singleShot(int(seconds * 1000), self._refresh_product_helper)
        except Exception:
            pass

    def _current_result_path(self):
        """Filesystem path backing the slide currently on screen, or None.

        Images resolve to the PNG; animations to the saved MP4 (or the frames
        dir if no MP4); text results have no file."""
        if not (0 <= self._result_idx < len(self._results)):
            return None
        d = self._results[self._result_idx]
        kind = d.get("kind")
        # Once a preview has been kept, every path-shaped action (Folder, GIS)
        # points at the copy in the output tree rather than the scratch.
        kept = d.get("saved")
        if kept and os.path.exists(kept):
            return kept
        if kind == "image":
            return d.get("path") or None
        if kind == "anim":
            return d.get("mp4") or d.get("dir") or None
        return None

    def _reveal_in_file_browser(self, path):
        """Open the OS file browser at `path`'s containing folder, selecting the
        file itself where the platform supports it (Finder -R / Explorer
        /select / freedesktop ShowItems); otherwise just open the folder."""
        path = os.path.abspath(path)
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        is_file = os.path.isfile(path)
        try:
            if sys.platform.startswith("darwin"):
                subprocess.run(["open", "-R", path] if is_file else ["open", folder])
            elif os.name == "nt":
                if is_file:
                    subprocess.run(["explorer", f"/select,{os.path.normpath(path)}"])
                else:
                    os.startfile(folder)  # type: ignore[attr-defined]
            else:
                # Linux: the freedesktop "show items" call opens the folder with
                # the file selected in most managers (Nautilus, Dolphin, Nemo…);
                # fall back to opening the plain folder if the bus call fails.
                revealed = False
                if is_file:
                    try:
                        subprocess.run(
                            ["dbus-send", "--session", "--print-reply",
                             "--dest=org.freedesktop.FileManager1",
                             "--type=method_call",
                             "/org/freedesktop/FileManager1",
                             "org.freedesktop.FileManager1.ShowItems",
                             f"array:string:file://{path}", "string:"],
                            check=True, timeout=5,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        revealed = True
                    except Exception:
                        revealed = False
                if not revealed:
                    subprocess.run(["xdg-open", folder])
        except Exception as e:
            print(f"[GUI] could not reveal {path}: {e}")

    def _open_doc(self, path, human_name, hint=None):
        """Open a bundled documentation PDF in the OS viewer. Same cross-platform
        idiom as _open_output_folder, with a friendly guard if it isn't built.
        `hint` overrides the where-does-this-come-from line for docs that aren't
        the Tectonic-built pair (e.g. the Skew-T guide, which ships in GUIDES/)."""
        if not os.path.exists(path):
            self._info(f"{human_name} not found",
                       f"Couldn't find the {human_name}:\n\n{path}\n\n"
                       + (hint or
                          "It may not have been built or installed yet. The PDFs are "
                          "generated with Tectonic from docs/userguide and docs/theory."))
            return
        try:
            if sys.platform.startswith("darwin"):
                subprocess.run(["open", path])
            elif os.name == "nt":
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                subprocess.run(["xdg-open", path])
        except Exception as e:
            print(f"[GUI] could not open {human_name} {path}: {e}")

    def _open_user_guide(self):
        self._open_doc(USER_GUIDE_PDF, "User Guide")

    def _open_theory(self):
        self._open_doc(THEORY_PDF, "Theory reference")

    def _open_skewt_guide(self):
        self._open_doc(SKEWT_GUIDE_PDF, "Skew-T field guide",
                       hint="It ships alongside the app as "
                            "GUIDES/skewt_guide.pdf — if it's missing, the file "
                            "was removed or the install is incomplete.")

    def _prune_jobs(self):
        while len(self._job_cards) > self._job_max:
            victim = next((c for c in self._job_cards if c.closable and c.done), None)
            if victim is None:
                break
            self._remove_job_card(victim)

    def _spawn_job(self, command, output_image_name=None, want_anim=False,
                   interactive=None, tag=None):
        """Create a fresh Job card and run `command` against ITS widgets. When
        Interactive mode is on (and this isn't an animation), route to the
        in-process live-figure renderer; otherwise run the static subprocess.

        `interactive=True` forces the live-figure route for THIS run whatever the
        global preference says — for a product that carries its own Interactive
        switch on its row (Astro) rather than the shared one.

        `tag` marks the result(s) this run produces so a row-local control
        (e.g. the CONUS/mesoanalysis Save + Find buttons) can find its own
        latest slide in the shared deck without guessing from the title."""
        card = self._make_job_card(self._job_title(command), closable=True)
        self._dispatch_to_card(card, command, output_image_name, want_anim,
                               interactive, tag)
        return card

    def _dispatch_to_card(self, card, command, output_image_name=None, want_anim=False,
                          interactive=None, tag=None):
        """Route an already-created card to the interactive or static renderer.
        Split out of _spawn_job so a pre-flight step can create the card, report its
        own progress on it, and then hand the real run to the SAME card.

        `interactive` is a per-run override: None follows the global preference."""
        # Timing starts at dispatch (post-pre-flight) so the banked duration is
        # the render itself; the estimate from past runs shows immediately.
        card._dur_key = self._job_title(command)
        card._dur_t0 = time.time()
        card._dur_saved = False
        est = self._duration_estimate(card._dur_key)
        if est:
            card.set_eta(est)
        # Remember the argv so "Add last run to a batch" has something to add.
        # Recorded here rather than at the button: this is the one point every
        # run passes through, pre-flighted or not, so nothing gets missed and
        # what a batch replays is exactly what the app just ran.
        self._last_run_command = [str(a) for a in command]
        self._last_run_title = card._dur_key
        if interactive is None:
            interactive = getattr(self, "_interactive_pref", False)
        if interactive and not want_anim:
            self._run_interactive(card, command, output_image_name, want_anim)
        else:
            self._attach_runner(card, command, output_image_name, want_anim, tag)

    def _preflight_then_spaghetti(self, storm_id, command):
        """Fast pre-flight before the ~60s spaghetti run: is ANYTHING posted for this
        storm yet? If nothing is, say so on the card and let the user decide instead
        of launching a run that produces nothing. The check runs off the UI thread and
        reports on a job card the whole time.

        This used to gate on the a-deck alone and warn that the run "will likely
        produce nothing" whenever RAL had not posted one -- which is false for any
        storm already being warned on: the plotter splices HAFS/GFS/COAMPS/ECMWF/
        DeepMind/GenCast from their own feeds and takes the official forecast from the
        warning. TY DOLPHIN (WP122026) tripped this dialog at 110 kt while rendering a
        complete product set. The pre-flight scripts now answer "is anything
        plottable?" instead, so rc==1 genuinely means nothing is posted."""
        # Basin picks the probe: the WPac script knows JTWC's warning feed, the ATL one
        # knows NHC's btk. EP/CP are NHC basins, so they use the ATL probe. (This ran
        # preflight_wpac.py for every basin, so an Atlantic storm was checked against
        # JTWC's sources.)
        _b = (storm_id or "")[:2].upper()
        preflight = SCRIPT_FILES.get(
            "preflight_wpac" if _b in ("WP", "IO", "SH") else "preflight_atl")
        if not (preflight and os.path.exists(preflight)):
            # No pre-flight script available — preserve the original behavior.
            self._spawn_job(command, output_image_name="DYNAMIC_CONUS")
            return

        card = self._make_job_card(self._job_title(command), closable=True)
        card.set_busy(True)
        card.set_status(f"Pre-flight: checking what's posted for {storm_id}…")
        card.append_log(
            f"Pre-flight: checking what's posted for {storm_id} before the full run "
            f"(a few seconds; avoids a ~60s run when nothing is posted yet). "
            f"Probes the a-deck first, then the best track / warning.\n")

        def _work():
            try:
                proc = subprocess.run([sys.executable, preflight, storm_id],
                                      capture_output=True, text=True, timeout=60)
                rc = proc.returncode
                out = (proc.stdout or "") + (proc.stderr or "")
            except subprocess.TimeoutExpired:
                rc, out = 2, "Pre-flight timed out after 60s."
            except Exception as e:
                rc, out = 2, f"Pre-flight failed: {e}"

            def _apply():
                card.set_busy(False)
                for line in out.splitlines():
                    card.append_log(line + "\n")
                if rc == 0:
                    card.set_status("Pre-flight OK — there's data to plot. Generating…")
                    card.append_log("Pre-flight: storm is plottable → launching full run.\n")
                    self._dispatch_to_card(card, command, "DYNAMIC_CONUS", False)
                elif rc == 1:
                    card.set_status("Nothing posted for this system yet.")
                    card.append_log(
                        f"Pre-flight: nothing posted for {storm_id} — no model "
                        f"guidance, no best track and no warning. Either a bare "
                        f"invest that nothing is tracking yet, or a system that has "
                        f"been discontinued.\n")
                    if self._ask_run_anyway(
                            f"Nothing is posted yet for {storm_id} — no model "
                            f"guidance, no best track and no warning"):
                        self._dispatch_to_card(card, command, "DYNAMIC_CONUS", False)
                    else:
                        card.mark_done(False)
                else:
                    card.set_status("Pre-flight inconclusive.")
                    if self._ask_run_anyway("The pre-flight check could not complete"):
                        self._dispatch_to_card(card, command, "DYNAMIC_CONUS", False)
                    else:
                        card.mark_done(False)
            self.sig_invoke.emit(_apply)

        threading.Thread(target=_work, daemon=True).start()

    def _ask_run_anyway(self, reason):
        # No claim about what the run "will likely produce" -- the old wording said a
        # spaghetti plot needs model guidance and would produce nothing without it,
        # which is untrue for any warned-on storm and is what put this dialog in front
        # of a 110-kt typhoon that then rendered a full product set.
        resp = QMessageBox.question(
            self, "Run anyway?",
            f"{reason}.\n\nThe full run takes about a minute. Run it anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return resp == QMessageBox.StandardButton.Yes

    def _attach_runner(self, card, command, output_image_name, want_anim, tag=None):
        """Wire a static-render ScriptRunner (subprocess) to an existing card."""
        runner = ScriptRunner(command, output_image_name, want_anim=want_anim,
                              out_root=self._job_out_root(),
                              extra_env=self._saved_look_env(command))
        card.runner = runner           # lets the card's ✕ cancel the live job
        self._runners.add(runner)
        runner.sig_log.connect(card.append_log)
        runner.sig_clear_log.connect(card.clear_log)
        runner.sig_status.connect(card.set_status)
        runner.sig_progress.connect(card.set_progress)
        runner.sig_done.connect(card.mark_done)
        title = self._job_title(command)
        runner.sig_preview_reset.connect(self._preview_reset)
        runner.sig_preview_batch.connect(
            lambda paths, t=title, g=tag: self._route_preview_batch(paths, t, g))
        runner.sig_preview_text.connect(lambda s, t=title: self._on_text_result(s, t))
        runner.sig_anim.connect(
            lambda d, c, f, m, n, t=title, g=tag: self._on_anim_result(d, c, f, m, n, t, g))
        runner.sig_error_box.connect(self._job_error)
        runner.sig_interactive.connect(
            lambda paths, c=card: c.add_interactive(paths, self._open_interactive))
        runner.sig_done.connect(lambda _ok, r=runner: self._runners.discard(r))
        runner.start()

    def _open_interactive(self, path):
        """Open an emitted viewer in the in-app browser pane, one window per
        file. Falls back to the system browser where QtWebEngine is missing —
        the pages are ordinary self-contained HTML, so that is a real fallback
        and not a degraded one."""
        self._show_html(path, os.path.splitext(os.path.basename(path))[0],
                        key=path)

    # --- live-figure mode ---------------------------------------------------
    # One mode, more than one switch. It started as a single toggle in the
    # Specialty tab's storm-tracker row, which was fine while the tropical
    # products were the only ones with a hook; now that every regional engine
    # has one, a global mode whose only switch lives on another tab is a
    # feature nobody finds. Every switch shows and sets the same state.
    def _make_interactive_switch(self, label):
        sw = _switch(label)
        sw.setToolTip(
            "Render the chart as a live figure in the app — pan, zoom and hover "
            "it — instead of writing a PNG. Nothing is saved: press 💾 in the "
            "viewer, or turn this off, to get a file. Products that don't draw "
            "their own charts (the SPC/WPC outlooks) fall back to a normal run.")
        sw.setChecked(self._interactive_pref)
        sw.toggled.connect(self._set_interactive)
        self._interactive_switches.append(sw)
        return sw

    def _set_interactive(self, on):
        on = bool(on)
        self._interactive_pref = on
        for sw in self._interactive_switches:
            if sw.isChecked() != on:
                sw.blockSignals(True)
                sw.setChecked(on)
                sw.blockSignals(False)
        try:
            self._update_config(interactive_mode=on)
        except Exception:
            pass

    # --- the Saved-look choice ---------------------------------------------
    # One setting, more than one combo — the same pattern as the Interactive
    # switches above, and for the same reason: the choice governs saves from
    # BOTH Mesoanalysis views (Browse's 💾 and Products' Generate buttons),
    # so a control that lived on only one of them would be a mode whose
    # switch is on another page. What's on screen in Browse is always the
    # minimal look; this only decides how a SAVED file is styled.
    def _make_saved_look_combo(self):
        cb = QComboBox()
        for label, val in SAVED_LOOKS:
            cb.addItem(label, val)
        i = cb.findData(self.saved_look())
        if i >= 0:
            cb.setCurrentIndex(i)
        cb.setToolTip(
            "How saved files from this tab are styled.\n"
            "Broadcast (TV) — the full broadcast banner, emblem, byline and "
            "watermark every saved product historically carried.\n"
            "Minimal — the slim in-app header instead: title, valid time, a "
            "hairline, no plate or watermark (FB_LITE=1 on the render).\n"
            "Applies to the regional engines this tab launches; state maps "
            "and specialty products keep their own look. The in-app Browse "
            "view is always minimal regardless.")
        cb.currentIndexChanged.connect(
            lambda _i, w=cb: self.set_saved_look(w.currentData()))
        self._saved_look_combos.append(cb)
        return cb

    def saved_look(self):
        """The Saved-look choice: "tv" (broadcast, the default) or "minimal"."""
        return getattr(self, "_saved_look_pref", "tv")

    def set_saved_look(self, value):
        """Set the choice everywhere at once: state, every registered combo
        (matched by item DATA, so fb_mapwin's twin labels can't drift it),
        and settings.json."""
        value = "minimal" if value == "minimal" else "tv"
        self._saved_look_pref = value
        for cb in self._saved_look_combos:
            i = cb.findData(value)
            if i >= 0 and cb.currentIndex() != i:
                cb.blockSignals(True)
                cb.setCurrentIndex(i)
                cb.blockSignals(False)
        try:
            self._update_config(saved_look=value)
        except Exception:
            pass

    def _saved_look_env(self, command):
        """Extra child env for a static run, or None: FB_LITE=1 when the
        Saved look is Minimal AND the command is one of the regional engines
        the dropdown governs (see _MINIMAL_LOOK_SCRIPTS). Gated here — the
        one place every static run passes through — rather than in a dozen
        on_run_* handlers, so palette launches and reveal-and-run take the
        same styling as a Generate click."""
        if self.saved_look() != "minimal":
            return None
        script = command[1] if len(command) > 1 else ""
        if os.path.basename(str(script)) in _MINIMAL_LOOK_SCRIPTS:
            return {"FB_LITE": "1"}
        return None

    # --- the map window -----------------------------------------------
    # A second surface onto the same engines. The launcher cards produce files;
    # this produces a look. It owns no rendering of its own -- it hands argv
    # back here and gets figures, so there is exactly one in-process renderer in
    # the app and fb_mapwin never imports this module (which would be a cycle).
    def setup_mesoanalysis_tab(self):
        """One tab for the whole regional workflow, in two sub-views.

        BROWSE is the SPC-style browser (fb_mapwin.MesoPanel) — always the
        minimal in-app look, because the furniture a saved file wants is an
        inch of the window spent restating what the app already says. PRODUCTS
        is the launcher that used to be the Regional Maps tab: pickers,
        Generate, files. The two were separate tabs making two different-
        looking products; now the LOOK of a saved file is the Saved-look
        dropdown (Broadcast (TV) / Minimal) both views share, and the tab
        split it used to encode is gone.

        A first-class TAB rather than a button that opens a window, because a
        button on another tab's toolbar is a feature nobody finds. The Browse
        panel still pops out into a window on demand (its own ⧉ Pop out
        button); this is where it lives when it is not.

        The Products page registers under _tab_pages["Regional Maps"]: that
        key names the saved-picker state file's widgets (_UI_STATE_TABS) and
        is what setup_regional_maps_tab fills, so keeping it is what lets the
        launcher move house without orphaning either."""
        page = self._tab_pages["Mesoanalysis"]
        lay = page.layout()
        self.meso_subtabs = QTabWidget()
        lay.addWidget(self.meso_subtabs, 1)

        # -- Browse: the panel wants every pixel, so no scroll wrap ----------
        browse = QWidget()
        blay = QVBoxLayout(browse)
        blay.setContentsMargins(0, 0, 0, 0)
        self.meso_subtabs.addTab(browse, "Browse")
        self.meso_subtabs.setTabToolTip(
            0, "Look at the fields SPC-style — every parameter one click "
               "away, always the minimal look. 💾 Save files a copy styled "
               "per the Saved-look dropdown; the Forecast tab's ▶ plays the "
               "hour fan as a loop and 🎞 Save loop sends it to the Preview "
               "deck.")
        try:
            import fb_mapwin
        except Exception as e:
            lab = QLabel(f"Mesoanalysis unavailable: {e}")
            lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lab.setObjectName("Muted")
            blay.addWidget(lab, 1)
        else:
            self._meso = fb_mapwin.MesoPanel(self, self._mapwin_script,
                                             self._mapwin_render)
            blay.addWidget(self._meso, 1)
            # The strip's Saved-look combo joins the shared registry so it and
            # the Products page's twin can never disagree (see set_saved_look).
            self._saved_look_combos.append(self._meso.saved_look)

        # -- Products: the launcher, scroll-wrapped like a normal tab page --
        # (Its content can run past a short window; the Browse map cannot be
        # capped by a viewport, which is why the wrap is per-sub-tab now
        # rather than a property of the whole tab.)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        QVBoxLayout(content).setContentsMargins(8, 8, 8, 8)
        scroll.setWidget(content)
        self._meso_products_page = scroll
        self.meso_subtabs.addTab(scroll, "Products")
        self.meso_subtabs.setTabToolTip(
            1, "Make files: the regional analysis/forecast launcher (formerly "
               "the Regional Maps tab). Generate writes each product styled "
               "per the Saved-look dropdown.")
        self._tab_pages["Regional Maps"] = content

    def on_open_map_window(self):
        """Bring the browser up wherever it currently is -- in its tab, or in
        the window it was popped out into."""
        panel = getattr(self, "_meso", None)
        if panel is None:
            self._goto_meso_browse()
            return
        if panel.popped_out:
            panel.show()
            panel.raise_()
            panel.activateWindow()
        else:
            self._goto_meso_browse()

    def _goto_meso_browse(self):
        """The Mesoanalysis tab with its Browse view frontmost — what every
        'open the map browser' entry point means, whichever sub-tab was up."""
        sub = getattr(self, "meso_subtabs", None)
        if sub is not None and sub.count():
            sub.setCurrentIndex(0)
        self._goto_tab("Mesoanalysis")

    def _mapwin_globe(self, level_pa, subcommand, done, progress=None):
        """Stitch THIS SUITE'S regional products at `level_pa` into one map.

        Not one global field. The regions are not slices of a single analysis
        -- CONUS is RAP with the NAM 3 km nest, Europe is GFS with ICON-EU,
        each basin its own adapter -- and a global GFS field would replace all
        of that with the one model that happens to cover everything. What goes
        on the map is what FrostByte actually draws for each part of the world.

        Runs OFF the UI thread and STRICTLY SERIALLY, one region at a time:
        the adapters re-point weather_maps by mutating its module globals, so
        two at once would stomp each other's EXTENT and fetchers (the panel
        holds its own chart queue meanwhile -- see MesoPanel._build_globe).

        A region whose upstream is down is SKIPPED, not fatal. A partial map
        is the normal case, and the viewer leaves un-built ground bare rather
        than inventing a field over it.

        `done(path, err)` fires on the UI thread with exactly one set;
        `progress(label, i, n)` is optional and fires per region.
        """
        from PyQt6.QtCore import pyqtSignal, QObject

        class _StitchWorker(QObject):
            finished = pyqtSignal(str, str)
            step = pyqtSignal(str, int, int)

            def run(self):
                path = err = ""
                try:
                    import importlib
                    import weather_maps as wm
                    import fb_figcapture
                    import fb_mapwin
                    import fb_meso_web
                    from interactive_viewer import _iter_geoaxes
                    tiles, failed = [], []
                    jobs = fb_mapwin.stitch_jobs()
                    sub = subcommand
                    for i, (label, modname, domain) in enumerate(jobs, 1):
                        self.step.emit(label, i, len(jobs))
                        try:
                            # reset_engine before every tile: an adapter only
                            # sets the hooks IT cares about, so whatever the
                            # last one changed and this one does not mention
                            # would otherwise survive into it.
                            wm.reset_engine()
                            mod = importlib.import_module(modname)
                            argv = [sub] + (["--domain", domain] if domain
                                            else [])
                            # The engine's OWN main(), through the capture
                            # seam -- the same functions in the same order the
                            # command line runs, handing back live figures
                            # instead of saving PNGs. This is what makes the
                            # tile the real chart rather than a picture of the
                            # same numbers.
                            pages = fb_figcapture.run(mod.main, argv)
                            tile = None
                            for pg in pages or []:
                                for gax in _iter_geoaxes(pg):
                                    try:
                                        tile = fb_meso_web.map_tile(
                                            pg.fig, gax, name=label,
                                            source=getattr(
                                                wm, "_UA_SOURCE_TAG", ""))
                                    except Exception:
                                        continue
                                    break
                                if tile is not None:
                                    break
                            if tile is None:
                                raise RuntimeError(
                                    "the run drew no PlateCarree map axes")
                            tiles.append(tile)
                            logging.info("stitch: %s ok", label)
                        except BaseException as e:        # noqa: BLE001
                            # BaseException for ProductRenderWorker's reason:
                            # an engine's main() can raise SystemExit (argparse
                            # on a bad flag, a product bailing out), and
                            # SystemExit is not an Exception. Uncaught here it
                            # would fly past the outer handler too, skip the
                            # finished emit, and strand the panel globe-busy
                            # with the queue held forever.
                            failed.append(label)
                            logging.warning("stitch: %s skipped (%s)",
                                            label, e)
                        finally:
                            try:
                                import matplotlib.pyplot as _plt
                                _plt.close("all")   # captured figs are LIVE
                            except Exception:
                                pass
                            wm.reset_engine()
                    if not tiles:
                        raise RuntimeError(
                            "no region produced a field (upstream models "
                            "unavailable)")
                    mb = level_pa // 100
                    # Dated like every other preview, because _keep_preview
                    # carries the RELATIVE path across: globe/<YYYYMMDD>/ in
                    # the scratch becomes output/globe/<YYYYMMDD>/ when the
                    # Save button keeps it. The old undated globe/ layout had
                    # no legal place in the output tree, which is why a stitch
                    # could only ever expire with the 3-day sweep.
                    out_dir = os.path.join(
                        PREVIEW_ROOT, "globe",
                        datetime.now(timezone.utc).strftime("%Y%m%d"))
                    os.makedirs(out_dir, exist_ok=True)
                    note = f"{len(tiles)} FrostByte product" \
                           f"{'s' if len(tiles) != 1 else ''}"
                    if failed:
                        note += f"  \u00b7  {len(failed)} unavailable"
                    path = fb_meso_web.emit(
                        out_dir, f"stitched_{mb}mb", tiles,
                        meta={"title": f"Stitched {mb} mb Wind",
                              "source": note,
                              "valid": datetime.now(timezone.utc)
                                       .strftime("%d %b %Y %HZ")})
                except BaseException as e:                      # noqa: BLE001
                    # BaseException: every exit path must reach the finished
                    # emit below. Whatever went wrong, someone is waiting to
                    # be told it is over (see ProductRenderWorker).
                    err = str(e) or type(e).__name__
                finally:
                    try:
                        import weather_maps as wm2
                        wm2.reset_engine()
                    except Exception:
                        pass
                self.finished.emit(path, err)

        worker = _StitchWorker()
        if progress is not None:
            worker.step.connect(progress)

        def _landed(path, err):
            if path and not err:
                try:
                    self._open_globe_window(path)
                except Exception as e:                          # noqa: BLE001
                    err = f"built it, but could not open it: {e}"
            done(path, err)

        worker.finished.connect(_landed)
        # Held on self: a worker whose only reference is a local can be
        # collected the moment this returns, with the build thread still
        # emitting on it.
        self._globe_worker = worker
        # A DAEMON thread, not a QThread — the same start ProductRenderWorker
        # makes, and for the same shutdown reason: this thread blocks in model
        # fetches for minutes at a stretch and nothing can interrupt that from
        # outside. The QThread this used to be was parented to the window, so
        # closing the app mid-stitch destroyed the QThread object under its
        # running OS thread ("QThread: Destroyed while thread is still
        # running") — and the orphaned thread then kept the interpreter from
        # finalizing: tile logs went on landing in a terminal that never got
        # its prompt back. A daemon thread is the documented trade instead:
        # interpreter exit ends it where it stands, the partial stitch simply
        # never emits, and the process actually exits. The worker QObject
        # stays ON the UI thread, which is what keeps both signals crossing
        # queued exactly as ProductRenderWorker's do.
        threading.Thread(target=worker.run, daemon=True,
                         name="fb-stitch").start()

    def _mapwin_global(self, subcommand, done, progress=None):
        """The whole world for ONE product as a data tile: the blend without
        the chart. fb_meso_global runs the same tier ladder the drawn world
        chart uses (GFS + ICON 13 km + ICON-EU + the NAM nest), derives the
        product with the chart's own engine functions, and hands the grid to
        the browser-side viewer — no per-region engine runs, no rasterizing.
        `subcommand` is the panel button's own name (wind300, vort500,
        rh700, ...); fb_meso_global.supports says which ones ride.

        Holds the same one engine the stitch and the chart queue hold
        (fb_meso_global re-points weather_maps' globals), so callers
        serialize it exactly as they do _mapwin_globe. Same daemon-thread
        start, same reason: the blend blocks in model fetches, and closing
        the app must end the process, not orphan a thread into the terminal.

        `done(path, err)` fires on the UI thread with exactly one set;
        `progress(label)` is optional and names the phase.
        """
        from PyQt6.QtCore import pyqtSignal, QObject

        class _GlobalWorker(QObject):
            finished = pyqtSignal(str, str)
            step = pyqtSignal(str)

            def run(self):
                path = err = ""
                try:
                    import fb_meso_global
                    self.step.emit("blending the global field")
                    out_dir = os.path.join(
                        PREVIEW_ROOT, "globe",
                        datetime.now(timezone.utc).strftime("%Y%m%d"))
                    os.makedirs(out_dir, exist_ok=True)
                    path = fb_meso_global.emit_for(out_dir, subcommand)
                except BaseException as e:                      # noqa: BLE001
                    # BaseException: every exit path must reach the emit —
                    # see _StitchWorker and ProductRenderWorker.
                    err = str(e) or type(e).__name__
                self.finished.emit(path, err)

        worker = _GlobalWorker()
        if progress is not None:
            worker.step.connect(progress)

        def _landed(path, err):
            if path and not err:
                try:
                    self._open_globe_window(path)
                except Exception as e:                          # noqa: BLE001
                    err = f"built it, but could not open it: {e}"
            done(path, err)

        worker.finished.connect(_landed)
        self._global_worker = worker
        threading.Thread(target=worker.run, daemon=True,
                         name="fb-global").start()

    def _mapwin_web_view(self):
        """A ready QWebEngineView for the meso panel's embedded globe, on the
        shared persistent profile — or None without WebEngine, and the panel
        falls back to the separate globe window."""
        if not HAVE_WEBENGINE:
            return None
        view = QWebEngineView()
        prof = _fb_web_profile()
        if prof is not None and QWebEnginePage is not None:
            page = QWebEnginePage(prof, view)
            view.setPage(page)
            view._fb_page = page       # held: a page only C++ references
        return view                    # is collected under the view

    def _open_globe_window(self, path):
        """Show a built globe — IN the Mesoanalysis panel, which is where the
        main view lives now. The separate window survives as the fallback for
        a missing panel or a Qt without WebEngine; a second copy of the field
        in a second web process is otherwise a megabyte spent twice."""
        panel = getattr(self, "_meso", None)
        if panel is not None and getattr(panel, "show_globe", None) \
                and panel.show_globe(path):
            if panel.popped_out:
                panel.show()
                panel.raise_()
                panel.activateWindow()
            else:
                self._goto_meso_browse()
            return
        if not HAVE_WEBENGINE:
            import webbrowser
            webbrowser.open("file://" + os.path.abspath(path))
            return
        win = getattr(self, "_globe_win", None)
        if win is None:
            # _keep_preview and not a globe-shaped wrapper: the stitch emits
            # into globe/<YYYYMMDD>/ precisely so the ordinary keep — relative
            # path carried into the output tree — files it like any product.
            win = HtmlWindow("FrostByte — Globe", path, self,
                             on_keep=self._keep_preview)
            self._globe_win = win
        else:
            # set_path, not a poke at _path: it forces the load when the
            # document changed and keeps the reader's place when it did not,
            # which is exactly the 300-mb-then-500-mb case here.
            win.set_path(path)
        # A stitch reopened out of the output tree is already kept; one still
        # in the preview scratch is three days from the sweep until saved.
        win.set_keep_saved(not self._is_preview_path(path))
        win.show()
        win.raise_()
        win.activateWindow()

    def _mapwin_globe_newest(self):
        """The newest GLOBAL data build on disk — falling back to the newest
        stitched picture page only when no global build exists — or None.
        Previews (dated, and the older undated layout builds before the
        scheme change left behind) and kept copies all count; newest mtime
        wins WITHIN a family, because "the one I just built" and "the one I
        kept yesterday" arrive on the same ask.

        The stitched pages lost the head of the line when the globe became
        the panel's main view: a picture stitch cannot cover the poles or
        answer the hover, and one template rebake that touched every file
        in the same second left the stitch LOOKING newest — the pane landed
        on the paste-up showing a donut hole where the polar data belongs
        (Evan: "polar charts are not being used")."""
        import glob

        def newest(stem):
            pats = [os.path.join(root, *mid, f"{stem}_*.html")
                    for root, mid in ((PREVIEW_ROOT, ("globe",)),
                                      (PREVIEW_ROOT, ("globe", "*")),
                                      (fb_paths.OUTPUT_DIR, ("globe", "*")))]
            cands = [p for pat in pats for p in glob.glob(pat)]
            return max(cands, key=os.path.getmtime) if cands else None
        return newest("global") or newest("stitched")

    def _globe_auto_tick(self):
        """One step of the CONSTANT globe refresh: find the stalest product
        (the checked one jumps the rota when stale), rebuild it in a
        SUBPROCESS — its own interpreter, its own engine, so the GUI's chart
        renders never contend — and, when it lands, redraw the pane in place
        if that product is what the user is looking at."""
        import time
        panel = getattr(self, "_meso", None)
        auto = getattr(panel, "globe_auto", None) if panel else None
        if auto is None or not auto.isChecked():
            return
        if getattr(self, "_globe_auto_proc", None) is not None:
            return                                   # one build at a time
        try:
            import fb_meso_global as g
        except Exception:                            # noqa: BLE001
            return
        rota = (list(g.JET_PRODUCTS) + [g.SFC_PRODUCT, g.WV_PRODUCT]
                + list(g.UA_PRODUCTS) + list(g.THERMO_PRODUCTS)
                + list(g.COMPOSITE_PRODUCTS) + list(g.SFC_EXTRA_PRODUCTS)
                + list(g.MISC_PRODUCTS))
        now = time.time()

        def age(sub):
            pth = self._mapwin_globe_product_path(sub)
            try:
                return now - os.path.getmtime(pth) if pth else 1e12
            except OSError:
                return 1e12

        order = sorted(rota, key=lambda s: -age(s))
        btn = panel._checked() if hasattr(panel, "_checked") else None
        cur = getattr(btn, "subcommand", None)
        if cur in rota and age(cur) > GLOBE_REFRESH_S:
            order.insert(0, cur)                     # what you watch, first
        sub = next((s for s in order if age(s) > GLOBE_REFRESH_S), None)
        if sub is None:
            return                                   # everything is fresh
        out_dir = os.path.join(PREVIEW_ROOT, "globe",
                               datetime.now(timezone.utc).strftime("%Y%m%d"))
        os.makedirs(out_dir, exist_ok=True)
        from PyQt6.QtCore import QProcess
        script = os.path.abspath(
            __import__("fb_meso_global").__file__)
        proc = QProcess(self)
        proc.finished.connect(
            lambda code, _st, s=sub: self._globe_auto_done(s, code))
        self._globe_auto_proc = proc
        proc.start(sys.executable, [script, sub, out_dir])
        logging.info("globe auto-refresh: building %s "
                     "(stalest, %.0f min old)", sub,
                     min(age(sub), 1e12) / 60)

    def _globe_auto_done(self, sub, code):
        proc = getattr(self, "_globe_auto_proc", None)
        self._globe_auto_proc = None
        if proc is not None:
            try:
                proc.deleteLater()
            except RuntimeError:
                pass    # the C++ half died first (app-teardown race)
        if code != 0:
            logging.warning("globe auto-refresh: %s failed (exit %s)",
                            sub, code)
            return
        logging.info("globe auto-refresh: %s ready", sub)
        panel = getattr(self, "_meso", None)
        path = self._mapwin_globe_product_path(sub)
        if panel is None or not path:
            return
        # Constantly DRAWN, not just built: if the pane is showing this
        # product, the fresh build replaces it in place.
        cur = os.path.basename(getattr(panel, "_globe_path", "") or "")
        if cur and cur == os.path.basename(path):
            try:
                panel.show_globe(path)
            except Exception:                        # noqa: BLE001
                pass

    def _mapwin_globe_product_path(self, subcommand):
        """The newest built globe page for ONE product, or None. What a
        parameter click shows instantly; 🌐 Global is the rebuild."""
        import glob
        try:
            import fb_meso_global as g
        except Exception:                                     # noqa: BLE001
            return None
        if subcommand in g.JET_PRODUCTS:
            stem = f"global_{g.JET_PRODUCTS[subcommand] // 100}mb"
        elif g.supports(subcommand):
            stem = f"global_{subcommand}"
        else:
            return None
        pats = [os.path.join(PREVIEW_ROOT, "globe", "*", stem + ".html"),
                os.path.join(fb_paths.OUTPUT_DIR, "globe", "*",
                             stem + ".html")]
        cands = [p for pat in pats for p in glob.glob(pat)]
        return max(cands, key=os.path.getmtime) if cands else None

    def _mapwin_globe_reopen(self):
        """The newest built map, reopened without a rebuild — the panel's
        embedded pane by way of _open_globe_window's routing. Returns the
        opened path, or None when nothing has ever been built."""
        path = self._mapwin_globe_newest()
        if not path:
            return None
        self._open_globe_window(path)
        return path

    @staticmethod
    def _mapwin_script(key):
        """Resolve a fb_mapwin script key against SCRIPT_FILES, or None if the
        file isn't there — the window reports that on its own status line
        rather than through a modal, since it is not a fatal app condition."""
        name = SCRIPT_FILES.get(key)
        return name if (name and os.path.exists(name)) else None

    def _mapwin_render(self, cmd, on_pages, on_log, on_error):
        """Run one map-window chart in-process and hand back its live figures.

        Same ProductRenderWorker every Interactive run uses, and the same
        _runners set holds it — a worker that only the window referenced would
        be collected mid-render, and the emit would land on a freed signal.

        sig_unsupported is routed to on_pages([]) rather than to on_error: a
        product with no render_interactive hook is not a failure, it is a
        product that fetches a finished PNG, and the window says so in those
        words instead of showing a traceback."""
        worker = ProductRenderWorker(cmd[0], cmd[1:], self._job_title(
            [sys.executable] + list(cmd)))
        self._runners.add(worker)

        def _done(pages, _title=""):
            self._runners.discard(worker)
            on_pages(pages)

        worker.sig_pages.connect(_done)
        worker.sig_unsupported.connect(lambda: _done([]))
        worker.sig_error.connect(
            lambda m: (self._runners.discard(worker), on_error(m)))
        worker.sig_log.connect(on_log)
        worker.start()

    def _interactive_viewer(self):
        if self._viewer is None:
            self._viewer = InteractiveViewer(self)
        return self._viewer

    def _run_interactive(self, card, command, output_image_name, want_anim):
        """Render the product in-process and show its live figures in the shared
        viewer. Falls back to the static subprocess if the product has no hook."""
        card.set_status("Rendering live figures…")
        card.append_log("Interactive mode: rendering in-process (this can take a "
                        "while — satellite underlays and first-run map downloads "
                        "are slow)…\n")
        card.set_busy(True)
        worker = ProductRenderWorker(command[1], command[2:], self._job_title(command))
        self._runners.add(worker)

        def on_pages(pages, title):
            self._runners.discard(worker)
            card.set_busy(False)
            card.set_progress(1.0)
            n = len(pages or [])
            if not n:
                # A hook that draws nothing isn't a failure: the SPC/WPC
                # outlooks and the other fetch-someone-else's-PNG products have
                # no figure to hand over. Run them the static way instead of
                # marking the card failed for doing exactly what they do.
                card.append_log("This product doesn't draw its own figures — "
                                "running static.\n")
                self._attach_runner(card, command, output_image_name, want_anim)
                return
            self._interactive_viewer().show_pages(pages, title)
            card.set_status(f"Interactive: {n} figure(s) — see viewer.")
            card.append_log(f"Opened {n} figure(s) in the interactive viewer.\n")
            card.mark_done(True)

        def on_unsupported():
            self._runners.discard(worker)
            card.set_busy(False)
            card.append_log("No interactive hook for this product yet — running static.\n")
            self._attach_runner(card, command, output_image_name, want_anim)

        def on_err(msg):
            self._runners.discard(worker)
            card.set_busy(False)
            card.set_progress(0.0)
            card.set_status("Failed.")
            card.append_log(f"Interactive render error:\n{msg}\n")
            card.mark_done(False)

        worker.sig_interactive.connect(
            lambda paths, c=card: c.add_interactive(paths, self._open_interactive))
        worker.sig_pages.connect(on_pages)
        worker.sig_unsupported.connect(on_unsupported)
        worker.sig_error.connect(on_err)
        worker.sig_log.connect(card.append_log)
        worker.start()

    def run_simple_script(self, script_key, output_image_name=None,
                          extra_args=None):
        """Spawn a bare `python <script>` job. `extra_args` appends script flags
        (e.g. the state WWA maps' --advisories tier switch)."""
        script_name = SCRIPT_FILES.get(script_key)
        if script_name and os.path.exists(script_name):
            self._spawn_job([sys.executable, script_name] + list(extra_args or []),
                            output_image_name)
        else:
            self._error(f"Script not found: {script_name}")

    # --- small dialogs ---
    def _error(self, msg, title="Error"):
        # As far as Recents are concerned, a run that ends in this dialog never
        # happened: a bad ICAO or a missing script is not a product you used.
        self._recent_pending = None
        QMessageBox.critical(self, title, str(msg))

    def _info(self, title, msg):
        QMessageBox.information(self, title, str(msg))

    # --- validators ---
    def validate_icao(self, icao):
        # Digits are legal in a station identifier — plenty of the BUFKIT
        # forecast sites are FAA codes like 2I0, 8V7 or K13K — but require at
        # least one letter so a bare number never reads as a station.
        return bool(re.match(r'^(?=.*[A-Z])[A-Z0-9]{3,4}$', icao.upper()))

    def validate_lat_lon(self, loc_str):
        return bool(re.match(r'^-?\d+(\.\d+)?, *-?\d+(\.\d+)?$', loc_str.strip()))

    def validate_cross_section_loc(self, loc_str):
        loc_str = loc_str.strip()
        if re.match(r'^-?\d+(\.\d+)?, *-?\d+(\.\d+)?$', loc_str):
            return True
        if self.validate_icao(loc_str):
            return True
        return False

    # ----------------------------------------------------------------------
    # State Maps tab
    # ----------------------------------------------------------------------
    def _build_state_picker_panel(self, lay):
        """Clickable state map atop the State Maps tab. Bright states are the
        ported full-suite ones; clicking one aims the States + NDFD combos
        (and the nationwide climate-report state). Any other state is dimmed
        but still clickable — it aims only the Daily Climate Report card.
        Amber dots are the City 7-Day poster sites.

        Which states are bright comes from _SPECIALTY_STATES, the same set
        _on_state_action decides from. The old canvas page kept its own copy
        and had to be told the real one on load; a state could go bright there
        while the click did nothing here."""
        if fb_pickmap is None:
            return
        card = QFrame(); card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 8, 10, 8)
        head = QHBoxLayout()
        head.addWidget(_section_header(
            "State Picker",
            "Click a bright state to aim the map cards at it, a dim one for "
            "its climate report, or an amber dot for a city 7-day poster. "
            "Scroll to zoom, drag to pan, double-click to reset."), 1)
        tog = _btn("Hide map", lambda _=False: _toggle(), width=92,
                   kind="outline")
        head.addWidget(tog, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(head)

        D = fb_pickmap_data
        panel = fb_pickmap.PickMapPanel(
            D.CONUS_EXTENT, idle_text=D.STATE_IDLE, coast=False)
        panel.setFixedHeight(330)
        panel.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Fixed)

        active = {c.upper() for c in self._SPECIALTY_STATES}
        states = []
        for code in sorted(fb_pickmap_geo.STATES):
            st = fb_pickmap_geo.STATES[code]
            on = code in active
            states.append(fb_pickmap.Poly(
                f"st:{code}", f"{st['name']} ({code})", st["rings"],
                D.STATE_TIP_ACTIVE if on else D.STATE_TIP_DIM,
                payload={"kind": "state", "code": code, "active": on},
                active=on))
        # Dim first, bright over them, dots last: a small bright state has to
        # stay reachable where a large dim one overlaps it.
        states.sort(key=lambda f: f.active)
        states += [fb_pickmap.Dot(f"ct:{city}", city, lon, lat, D.CITY_TIP,
                                  payload={"kind": "city", "city": city})
                   for city, lon, lat in D.POSTER_CITIES]
        panel.map.set_features(states)
        panel.map.picked.connect(lambda f: self._on_state_action(f.payload))
        self._state_map = panel.map
        armed = getattr(self, "_armed_state", None)
        if armed:
            panel.map.set_armed(armed)
        v.addWidget(panel)

        def _toggle():
            show = not panel.isVisible()
            panel.setVisible(show)
            tog.setText("Hide map" if show else "Show map")

        lay.addWidget(card)

    def _on_state_action(self, d):
        """State-picker click: {"kind":"state","code":..} | {"kind":"city",..}.
        Which cards a state aims is decided HERE from _SPECIALTY_STATES, not
        from the feature's own `active` flag."""
        cards = getattr(self, "_state_cards", {})
        kind = d.get("kind")
        if kind == "state":
            code = str(d.get("code", ""))[:2].upper()
            if not code.isalpha():
                return
            ends = Qt.MatchFlag.MatchEndsWith
            # Climate report is nationwide — aim it for every state.
            i = self.combo_climrep_state.findText(f"({code})", ends)
            if i >= 0:
                self.combo_climrep_state.setCurrentIndex(i)
            if code.lower() in self._SPECIALTY_STATES:
                for combo in (self.combo_states, self.combo_ndfd):
                    j = combo.findText(f"({code})", ends)
                    if j >= 0:
                        combo.setCurrentIndex(j)
                for name in ("states", "ndfd", "specialty", "climrep"):
                    if name in cards:
                        self._flash_row(cards[name])
                self.combo_states.setFocus(Qt.FocusReason.OtherFocusReason)
                self._arm_state(f"st:{code}")
            elif i >= 0:
                if "climrep" in cards:
                    self._flash_row(cards["climrep"])
                self.combo_climrep_state.setFocus(
                    Qt.FocusReason.OtherFocusReason)
                # A dim state still aims the nationwide climate report, so it
                # is a real aim and the map should say so.
                self._arm_state(f"st:{code}")
        elif kind == "city":
            # The city list is now per-state, so the state combo has to move
            # first or findText looks in the wrong state's cities.
            city = d.get("city", "")
            key = fb_cities.find(city) if fb_cities else None
            if key:
                st = fb_cities.CITIES[key].get("state", "")
                i = self.combo_city7day_state.findText(f"({st})",
                                                       Qt.MatchFlag.MatchEndsWith)
                if i >= 0:
                    self.combo_city7day_state.setCurrentIndex(i)
                    self._refresh_city7day_cities()
            j = self.combo_city7day.findText(city)
            if j >= 0:
                self.combo_city7day.setCurrentIndex(j)
                if "city7" in cards:
                    self._flash_row(cards["city7"])
                self.combo_city7day.setFocus(Qt.FocusReason.OtherFocusReason)
                self._arm_state(f"ct:{city}")

    def setup_state_maps_tab(self):
        page = self._tab_pages["State Maps"]
        lay = page.layout()
        self._build_state_picker_panel(lay)
        # Cards the state picker aims/flashes, by name (filled below).
        self._state_cards = {}
        grid_w = QWidget()
        g = QGridLayout(grid_w)
        lay.addWidget(grid_w)
        lay.addStretch(1)

        col0 = QFrame(); col0.setObjectName("Card")
        c0 = QVBoxLayout(col0)
        c0.addWidget(_section_header(
            "States", "Full current-conditions weather map for a state "
            "(radar, temps, winds)."))
        # Every state here renders on the current suite. The nine original
        # states also carry the split SPC / WWA / NDFD products; the fifteen
        # ported later are surface-map only (see _SPECIALTY_STATES).
        self.combo_states = _combo(
            ["Alabama (AL)", "Arkansas (AR)", "California (CA)",
             "Colorado (CO)", "Florida (FL)", "Georgia (GA)", "Illinois (IL)",
             "Iowa (IA)", "Kansas (KS)", "Louisiana (LA)", "Minnesota (MN)",
             "Mississippi (MS)", "Missouri (MO)", "Montana (MT)",
             "Nebraska (NE)", "North Carolina (NC)", "Ohio (OH)",
             "Oklahoma (OK)", "Pennsylvania (PA)", "South Carolina (SC)",
             "Tennessee (TN)", "Texas (TX)", "Virginia (VA)",
             "West Virginia (WV)"],
            default="Georgia (GA)")
        c0.addWidget(self.combo_states)
        st_row = QHBoxLayout()
        st_map_b = _btn("🗺 Map", self.on_state_map_pick, width=60, kind="outline")
        st_map_b.setToolTip("Pick the state on a map")
        st_row.addWidget(st_map_b)
        st_row.addWidget(_btn("Generate Map", self.on_generate_state_map))
        c0.addLayout(st_row)
        g.addWidget(col0, 0, 0)
        self._state_cards["states"] = col0

        col1 = QFrame(); col1.setObjectName("Card")
        c1 = QVBoxLayout(col1)
        c1.addWidget(_section_header(
            "NDFD Forecasts", "Official National Weather Service forecast — "
            "highs, lows and rain chances for a state."))
        self.combo_ndfd = _combo(
            ["Alabama (AL)", "Arkansas (AR)", "California (CA)",
             "Colorado (CO)", "Florida (FL)", "Georgia (GA)", "Illinois (IL)",
             "Iowa (IA)", "Kansas (KS)", "Louisiana (LA)", "Minnesota (MN)",
             "Mississippi (MS)", "Missouri (MO)", "Montana (MT)",
             "Nebraska (NE)", "North Carolina (NC)", "Ohio (OH)",
             "Oklahoma (OK)", "Pennsylvania (PA)", "South Carolina (SC)",
             "Tennessee (TN)", "Texas (TX)", "Virginia (VA)",
             "West Virginia (WV)"],
            default="Georgia (GA)")
        c1.addWidget(self.combo_ndfd)
        nd_row = QHBoxLayout()
        nd_map_b = _btn("🗺 Map", self.on_ndfd_map_pick, width=60, kind="outline")
        nd_map_b.setToolTip("Pick the state on a map")
        nd_row.addWidget(nd_map_b)
        nd_row.addWidget(_btn("Generate NDFD Map", self.on_generate_ndfd_map))
        c1.addLayout(nd_row)
        g.addWidget(col1, 0, 1)
        self._state_cards["ndfd"] = col1

        # Single-purpose state maps (SPC Day-1 convective/fire outlook + NWS
        # WWAs). Each is a drop-down menu-button: pick one of the split-suite
        # states and it generates immediately, independent
        # of the States card selection.
        col2 = QFrame(); col2.setObjectName("Card")
        c2 = QVBoxLayout(col2)
        c2.addWidget(_section_header(
            "State Specialty", "Severe-storm outlook and active watches / "
            "warnings for a state."))
        # One button per outlook day, the same shape as Excessive Rain below.
        spc_btns = []
        for _d in (1, 2, 3):
            _b = _menu_btn(f"SPC Outlook D{_d}  ▾", self._SPECIALTY_STATE_ITEMS,
                           lambda code, d=_d: self.on_generate_state_spc(code, d))
            _b.setToolTip(f"Day-{_d} SPC convective + fire-weather outlook, framed on "
                          f"the state — pick any state in the menu")
            spc_btns.append(_b)
        spc_b = spc_btns[0]
        wwa_b = _menu_btn("Convective  ▾", self._SPECIALTY_STATE_ITEMS,
                          self.on_generate_state_wwa)
        wwa_b.setToolTip("Thunderstorm hazards — tornado / severe watches and "
                         "warnings, flash flood, Special / Marine Weather "
                         "Statements (+ SPC watch boxes). Pick a state "
                         "(GA, FL, AL, MS, LA, PA).")
        ncv_b = _menu_btn("Non-Convective  ▾", self._SPECIALTY_STATE_ITEMS,
                          self.on_generate_state_wwanc)
        ncv_b.setToolTip("Synoptic watches + warnings — winter, heat and cold, "
                         "wind, fire, marine, tropical, coastal. Pick a state.")
        adv_b = _menu_btn("Advisories  ▾", self._SPECIALTY_STATE_ITEMS,
                          self.on_generate_state_wwaadv)
        adv_b.setToolTip("NWS advisories — heat, fog, wind, air quality — split "
                         "off the watch/warning map so the broad areas don't bury "
                         "the storm boxes. Pick a state.")
        md_b = _menu_btn("Mesoscale Disc  ▾", self._SPECIALTY_STATE_ITEMS,
                         self.on_generate_state_md)
        md_b.setToolTip("SPC Mesoscale Discussions + WPC MPDs, framed on the state — "
                        "pick any state in the menu")
        vis_b = _menu_btn("Visibility / Fog  ▾", self._SPECIALTY_STATE_ITEMS,
                          self.on_generate_state_vis)
        cig_b = _menu_btn("Ceiling  ▾", self._SPECIALTY_STATE_ITEMS,
                          self.on_generate_state_ceil)
        cig_b.setToolTip("Cloud ceiling on the flight-category ladder "
                         "(LIFR / IFR / MVFR / VFR) — the other half of what "
                         "makes conditions IFR. HRRR's ceiling reduced to feet "
                         "above ground and corrected onto the state's METAR "
                         "ceilometers. Pick any state in the menu.")
        vis_b.setToolTip("Surface visibility on the flight-category ladder "
                         "(LIFR / IFR / MVFR / VFR) — the RTMA analysis nudged "
                         "onto the state's METAR visibility reports. The state "
                         "frame is where a valley fog bank and the ridge above "
                         "it are separate features. Pick any state in the menu.")
        for _b in spc_btns:
            c2.addWidget(_b)
        c2.addWidget(wwa_b)
        c2.addWidget(ncv_b)
        c2.addWidget(adv_b)
        c2.addWidget(md_b)
        c2.addWidget(vis_b)
        c2.addWidget(cig_b)
        # WPC Excessive Rainfall: one button PER DAY, so the day is chosen the
        # same way the regional launcher does it (a distinct entry per day)
        # rather than by a separate combo. Each button's menu picks the state,
        # exactly like its neighbours.
        for _d in (1, 2, 3):
            ero_b = _menu_btn(f"Excessive Rain D{_d}  ▾", self._SPECIALTY_STATE_ITEMS,
                              lambda code, d=_d: self.on_generate_state_ero(code, d))
            ero_b.setToolTip(
                f"WPC Day-{_d} Excessive Rainfall Outlook (flash-flood risk), "
                f"framed on the state — pick any state in the menu")
            c2.addWidget(ero_b)
        sp_map_b = _btn("🗺 Map", self.on_specialty_map_pick, width=60, kind="outline")
        sp_map_b.setToolTip("Pick a state on a map, then choose SPC Outlook, WWA Alerts, or Mesoscale Disc")
        c2.addWidget(sp_map_b)
        g.addWidget(col2, 0, 2)
        self._state_cards["specialty"] = col2

        # City 7-day broadcast posters (NWS point forecast + hourly charts).
        col3 = QFrame(); col3.setObjectName("Card")
        c3 = QVBoxLayout(col3)
        c3.addWidget(_section_header(
            "City 7-Day Poster", "Broadcast-style 7-day forecast poster for a "
            "city — highs/lows, icons, hourly temp and rain-chance charts."))
        # State then city, the same two-stage shape the climate report uses —
        # a flat combo stops being usable somewhere around twenty entries, and
        # this catalog is meant to grow to most of the country.
        _c_states = fb_cities.states() if fb_cities else ["GA"]
        _c_names = fb_cities.STATE_NAMES if fb_cities else {"GA": "Georgia"}
        self.combo_city7day_state = _combo(
            [f"{_c_names.get(s, s)} ({s})" for s in _c_states],
            default="Georgia (GA)", on_change=self._refresh_city7day_cities)
        self.combo_city7day_state.setToolTip("States with a 7-day city poster")
        c3.addWidget(self.combo_city7day_state)
        self.combo_city7day = _combo([])
        self.combo_city7day.setToolTip("City to render the poster for")
        c3.addWidget(self.combo_city7day)
        self._refresh_city7day_cities()
        # AI forecast discussion, written from the SAME data the poster renders
        # (so the text can never contradict the graphic beside it). Off by
        # default — it costs an API call — and disabled without a key.
        self.city7_discussion = _switch("+ AI discussion & X posts")
        self.city7_discussion.setToolTip(
            "Also write an NWS-style forecast discussion for this city: a "
            "long-form card, a short card to post as image 2, and a ready-to-"
            "paste X thread with image alt-text. Uses your Anthropic API key.")
        c3.addWidget(self.city7_discussion)
        self.city7_review = _switch("Review discussion first")
        self.city7_review.setToolTip(
            "Read the discussion and X posts as text and ask for changes before "
            "anything is written. Claude applies what the forecast supports and "
            "pushes back on what it doesn't. The poster is made either way.")
        c3.addWidget(self.city7_review)
        # Which engine writes it. "Automatic" is the old behaviour — the local
        # model when it is installed, Claude otherwise. Naming one FORCES it:
        # fb_llm treats an explicit choice as an instruction and will not fall
        # through to the other, which is what makes an A/B on the same forecast
        # mean anything. Entries whose engine is not installed are disabled
        # rather than hidden, so the reason is visible.
        self.combo_city7day_engine = _combo(
            [lbl for lbl, _be, _mid in CITY7_ENGINES], default="Automatic")
        self.combo_city7day_engine.setToolTip(
            "Which AI writes the discussion. Automatic prefers the bundled "
            "local model and falls back to Claude; picking one pins it.")
        self._mark_engine_availability(self.combo_city7day_engine)
        c3.addWidget(self.combo_city7day_engine)
        c3.addWidget(_btn("Generate Poster", self.on_generate_city7day))
        g.addWidget(col3, 0, 3)
        self._state_cards["city7"] = col3

        # Daily climate report (gauge-style NWS CLI posters) — every state has
        # CLI sites, so this card is nationwide: pick a state, then either the
        # whole state (one poster per site) or a single site.
        col4 = QFrame(); col4.setObjectName("Card")
        c4 = QVBoxLayout(col4)
        c4.addWidget(_section_header(
            "Daily Climate Report",
            "Yesterday's official climate report for an airport — high/low "
            "gauges vs climatology (avg, ±σ, records) and percent-of-normal "
            "rainfall."))
        _st_codes = sorted(fb_cli_stations.STATIONS) if fb_cli_stations else ["GA"]
        _st_names = (fb_cli_stations.STATE_NAMES if fb_cli_stations else {"GA": "Georgia"})
        self.combo_climrep_state = _combo(
            [f"{_st_names.get(s, s)} ({s})" for s in _st_codes],
            default="Georgia (GA)", on_change=self._refresh_climrep_stations)
        self.combo_climrep_state.setToolTip(
            "Every state / territory with NWS CLI climate sites")
        c4.addWidget(self.combo_climrep_state)
        self.combo_climrep_station = _combo(["All stations"])
        self.combo_climrep_station.setToolTip(
            "One poster per site, or narrow to a single airport")
        c4.addWidget(self.combo_climrep_station)
        self._refresh_climrep_stations()
        c4.addWidget(_btn("Generate Report", self.on_generate_climate_report))
        g.addWidget(col4, 0, 4)
        self._state_cards["climrep"] = col4

        g.setColumnStretch(5, 1)

    def on_generate_state_map(self):
        state = self.combo_states.currentText().split()[-1].strip("()").lower()
        self.run_simple_script(f"{state}_wx", "DYNAMIC_CONUS")

    # States that carry the split single-purpose suite (SPC / WWA / NDFD forecast).
    # Fallback helper-strip text: shown on any tab TAB_HINTS does not cover.
    _PE_HELPER_DEFAULT = (
        "Tip: press Ctrl+K (or click the search bar up top) to find any "
        "map by plain-English name — try \u201churricane\u201d, \u201crain\u201d, or \u201caurora\u201d.")

    _SPECIALTY_STATES = {
        "ga", "fl", "la", "ms", "al", "pa", "tn", "sc", "nc",
        "tx", "ca", "mt", "mn", "ok", "va", "wv", "ks", "ne", "co", "mo",
        "ar", "ia", "il", "oh",
    }
    # Ordered (label, code) pairs for the State Specialty menu-buttons: the
    # original nine first, in their established order, then the ported states
    # alphabetically so the menu does not reshuffle under anyone.
    _SPECIALTY_STATE_ITEMS = [
        ("Georgia (GA)", "ga"),
        ("Florida (FL)", "fl"),
        ("Alabama (AL)", "al"),
        ("Mississippi (MS)", "ms"),
        ("Louisiana (LA)", "la"),
        ("Pennsylvania (PA)", "pa"),
        ("Tennessee (TN)", "tn"),
        ("South Carolina (SC)", "sc"),
        ("North Carolina (NC)", "nc"),
        ("Arkansas (AR)", "ar"),
        ("California (CA)", "ca"),
        ("Colorado (CO)", "co"),
        ("Illinois (IL)", "il"),
        ("Iowa (IA)", "ia"),
        ("Kansas (KS)", "ks"),
        ("Minnesota (MN)", "mn"),
        ("Missouri (MO)", "mo"),
        ("Montana (MT)", "mt"),
        ("Nebraska (NE)", "ne"),
        ("Ohio (OH)", "oh"),
        ("Oklahoma (OK)", "ok"),
        ("Texas (TX)", "tx"),
        ("Virginia (VA)", "va"),
        ("West Virginia (WV)", "wv"),
    ]

    def on_generate_ndfd_map(self):
        code = self.combo_ndfd.currentText().split()[-1].strip("()").lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_ndfd_fcst", "DYNAMIC_CONUS")
        else:
            self._error("Selected NDFD state not configured.")

    def on_generate_state_spc(self, code, day=1):
        """State SPC outlook. Convective is issued for Days 1-3; the fire-weather
        layers exist for all three too (the service inverts the pair on Day 3 --
        see _SPC_FIRE_LAYERS in the state base modules)."""
        code = code.lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_spc", "DYNAMIC_CONUS",
                                   extra_args=["--day", str(day)])
        else:
            self._error(f"No SPC outlook map is configured for {code.upper()} yet.")

    def on_generate_state_wwa(self, code):
        code = code.lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_wwa", "DYNAMIC_CONUS")
        else:
            self._error(f"No WWA map is configured for {code.upper()} yet.")

    def on_generate_state_wwanc(self, code):
        """The synoptic half of the state hazard split: winter, heat and cold,
        wind, fire, marine, tropical watches + warnings. Same script,
        --non-convective."""
        code = code.lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_wwa", "DYNAMIC_CONUS",
                                   extra_args=["--non-convective"])
        else:
            self._error(f"No non-convective map is configured for {code.upper()} yet.")

    def on_generate_state_wwaadv(self, code):
        """The advisory half of the state WWA split: advisories only (heat, fog,
        wind, air quality). Same script, --advisories tier."""
        code = code.lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_wwa", "DYNAMIC_CONUS",
                                   extra_args=["--advisories"])
        else:
            self._error(f"No advisory map is configured for {code.upper()} yet.")

    def on_generate_state_md(self, code):
        code = code.lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_md", "DYNAMIC_CONUS")
        else:
            self._error(f"No Mesoscale Discussions map is configured for {code.upper()} yet.")

    def on_generate_state_vis(self, code):
        """State surface visibility / flight category (the fog chart). One
        script per state over the shared state_vis implementation, the same
        shape as the MD wrapper."""
        code = code.lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_vis", "DYNAMIC_CONUS")
        else:
            self._error(f"No visibility map is configured for {code.upper()} yet.")

    def on_generate_state_ceil(self, code):
        """State cloud ceiling / flight category. Shares state_flightcat with
        the visibility chart; one script per state, same shape as its twin."""
        code = code.lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_ceil", "DYNAMIC_CONUS")
        else:
            self._error(f"No ceiling map is configured for {code.upper()} yet.")

    def on_generate_state_ero(self, code, day=1):
        """State WPC Excessive Rainfall Outlook. One script per state with the
        forecast day passed through as --day, so Day 1/2/3 stay separate
        products in the palette and the chip bar (matching how the Regional
        Maps tab lists its outlooks) without tripling the script count."""
        code = code.lower()
        if code in self._SPECIALTY_STATES:
            self.run_simple_script(f"{code}_wpc", "DYNAMIC_CONUS",
                                   extra_args=["--day", str(day)])
        else:
            self._error(f"No excessive-rainfall map is configured for {code.upper()} yet.")

    def _mark_engine_availability(self, cb):
        """Gray out engines this install cannot actually run, with the reason in
        the tooltip. Disabled beats hidden: a user who expects Claude in the list
        should see it there and be told it needs a key, not wonder where it went.
        """
        if fb_llm is None:
            return
        try:
            have = {"local": fb_llm.have_local(), "claude": fb_llm.have_claude()}
        except Exception:                                  # noqa: BLE001
            return
        why = {"local": "The local model is not installed — see Settings.",
               "claude": "No Anthropic API key is configured — see Settings."}
        model = cb.model()
        for row, (lbl, be, _mid) in enumerate(CITY7_ENGINES):
            item = model.item(row)
            if item is None:
                continue
            ok = be is None or bool(have.get(be))
            # Set BOTH ways: this runs again whenever the engine situation
            # changes, so adding a key has to re-enable what it enables.
            item.setEnabled(ok)
            item.setToolTip("" if ok else why[be])
        # A pinned engine that just became unavailable would otherwise sit there
        # selected and fail at launch.
        cur_be, _ = _engine_choice(cb.currentText())
        if cur_be is not None and not have.get(cur_be):
            cb.setCurrentIndex(0)                          # back to Automatic

    # City 7-day poster card: combo label -> SCRIPT_FILES key.
    def _city7day_state_code(self):
        return self.combo_city7day_state.currentText().split()[-1].strip("()")

    def _refresh_city7day_cities(self, *_a):
        """Repopulate the city combo for the picked state. Guarded: the state
        combo fires on_change during construction, before the city combo
        exists — the same trap the climate-report pair has."""
        cb = getattr(self, "combo_city7day", None)
        if cb is None or fb_cities is None:
            return
        cb.clear()
        for _key, lbl in fb_cities.by_state(self._city7day_state_code()):
            cb.addItem(lbl)

    def on_generate_city7day(self):
        city = (fb_cities.find(self.combo_city7day.currentText())
                if fb_cities else None)
        if not city:
            self._error("Selected city is not configured.")
            return
        # One shared engine driven by --city, so a new city needs no launcher
        # file and no entry here. The five original 7day<city>.py launchers are
        # still shipped and still work; they just are not how this runs.
        key = "city7day"
        want_disc = self.city7_discussion.isChecked()
        if want_disc and (fb_ai is None or not fb_ai.available()):
            self._error(fb_ai.unavailable_reason() if fb_ai else
                        "AI features are unavailable in this install.",
                        title="AI features are off")
            return
        # Which engine writes it. backend None == Automatic (fb_llm resolves);
        # anything else pins that engine for BOTH paths below, so a reviewed
        # draft and an unreviewed one come from the same model.
        engine, model_id = _engine_choice(
            self.combo_city7day_engine.currentText())

        # The poster always renders, review or not. With review on it is spawned
        # WITHOUT --discussion and the discussion runs as its own draft/approve
        # flow, so a long review can never hold the poster hostage.
        review = want_disc and self.city7_review.isChecked()
        args = ["--city", city]
        if want_disc and not review:
            args.append("--discussion")
            if engine:
                args += ["--engine", engine]
            if model_id:
                args += ["--model", model_id]
        self.run_simple_script(key, "DYNAMIC_CONUS", extra_args=args)
        if not review:
            return

        import city_discussion as CD
        self._review_discussion(
            f"Forecast Discussion — {self.combo_city7day.currentText()}",
            CD.SECTIONS,
            lambda: CD.gather_standalone(city),
            lambda payload: CD.llm_discussion(payload, model_id=model_id,
                                              backend=engine),
            # The engine pin has to reach the REVISION too. This was bare
            # `CD.revise`, called with three positional args, so model_id stayed
            # None and the backend was never passed at all — pinning Claude
            # pinned the draft and let every follow-up fall to AUTO, which
            # resolves to the local model whenever one is installed.
            lambda payload, draft, note: CD.revise(
                payload, draft, note, model_id=model_id, backend=engine),
            lambda payload, draft: self._spawn_from_draft(
                "city_discussion", payload, draft, ["--card", "both"]),
            # The direct-edit pair: the review pane becomes the same labelled
            # text file the CLI writes, and what you type renders verbatim.
            # Asking the model to make a change is a different act from making
            # it yourself, and a 7-day discussion is exactly the product a
            # forecaster wants the last word on (same rule as TC Discussion).
            text_fn=CD.render_discussion_text,
            parse_fn=CD.parse_discussion_text)

    def _climrep_state_code(self):
        return self.combo_climrep_state.currentText().split()[-1].strip("()")

    def _refresh_climrep_stations(self, *_a):
        """Repopulate the climate-report station combo for the picked state.
        Guarded: the state combo fires on_change during construction, before
        the station combo exists."""
        cb = getattr(self, "combo_climrep_station", None)
        if cb is None:
            return
        sites = (fb_cli_stations.STATIONS.get(self._climrep_state_code(), [])
                 if fb_cli_stations else [])
        cb.clear()
        cb.addItem(f"All stations ({len(sites)})" if sites else "All stations")
        for sid, name, _wfo in sites:
            cb.addItem(f"{sid} — {name}")

    def on_generate_climate_report(self):
        script = SCRIPT_FILES.get("climate_report")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        cmd = [sys.executable, script, "--state", self._climrep_state_code()]
        stn = self.combo_climrep_station.currentText()
        if stn and not stn.startswith("All stations"):
            cmd += ["--station", stn.split()[0]]
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    # ----------------------------------------------------------------------
    # The regional launcher (analysis/forecast cards), now the Mesoanalysis
    # tab's Products view. Still registered — and persisted — under the
    # "Regional Maps" key it had when it was a tab of its own.
    # ----------------------------------------------------------------------
    def _build_region_picker_panel(self, lay):
        """Clickable world-map region picker at the top of the Products
        view. Hover a region box for a one-line readout of what it carries;
        click to scroll its product row into view, flash it, and focus its
        picker. Pure navigation aid — launch state lives in the Qt rows, so a
        missing fb_pickmap costs the shortcut and nothing else."""
        if fb_pickmap is None:
            return
        card = QFrame(); card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 8, 10, 8)
        head = QHBoxLayout()
        head.addWidget(_section_header(
            "World Region Picker",
            "Hover a box to see what that region carries — click it to jump "
            "to the matching product row below. Scroll to zoom, drag to pan, "
            "double-click to reset."), 1)
        # _toggle is defined below the panel; the lambda late-binds it.
        tog = _btn("Hide map", lambda _=False: _toggle(), width=92,
                   kind="outline")
        head.addWidget(tog, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(head)

        D = fb_pickmap_data
        panel = fb_pickmap.PickMapPanel(
            D.WORLD_EXTENT, idle_text=D.REGION_IDLE)
        panel.setFixedHeight(330)
        panel.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Fixed)
        features = [fb_pickmap.Box(key, label, b[0], b[1], b[2], b[3], tip)
                    for key, label, b, tip, _disc in D.REGIONS]
        features += [fb_pickmap.Disc(key, label, lat, tip)
                     for key, label, lat, tip in D.region_discs()]
        panel.map.set_features(features)
        panel.map.picked.connect(lambda f: self._on_region_picked(f.key))
        self._region_map = panel.map
        v.addWidget(panel)

        def _toggle():
            show = not panel.isVisible()
            panel.setVisible(show)
            tog.setText("Hide map" if show else "Show map")

        lay.addWidget(card)

    # ---------------------------------------------------------------- #
    # Launcher -> picker maps.
    #
    # The pickers used to talk one way: a click crossed the QWebChannel and
    # the tab below reacted, but nothing came back, so the map went quiet the
    # moment its 550 ms click flash decayed — you could not tell by looking
    # which region the rows underneath were actually aimed at.
    #
    # These push the launcher's standing aim back in. As widgets that is a
    # method call on an object that exists; the web panels needed a
    # loadFinished gate first, and a push that arrived early hit a page whose
    # script had not run and died on the console.
    # ---------------------------------------------------------------- #
    def _arm_state(self, key):
        """Mark the state map as aimed at `key` ("st:GA" / "ct:Rome, GA")."""
        self._armed_state = key
        m = getattr(self, "_state_map", None)
        if m is not None:
            m.set_armed(key)

    def _on_region_picked(self, key):
        """Region-picker click: scroll the row into view, flash it, focus its
        first picker so the keyboard lands where the mouse pointed."""
        w, focus = getattr(self, "_region_rows", {}).get(key, (None, None))
        if w is None:
            return
        sc = w.parentWidget()
        while sc is not None and not isinstance(sc, QScrollArea):
            sc = sc.parentWidget()
        if sc is not None:
            sc.ensureWidgetVisible(w, 50, 60)
        if focus is not None:
            focus.setFocus(Qt.FocusReason.OtherFocusReason)
        self._flash_row(w)
        # Armed only once the row was found — a key with no row jumps nowhere,
        # and marking the map as aimed at it would be a lie.
        self._armed_region = key
        m = getattr(self, "_region_map", None)
        if m is not None:
            m.set_armed(key)

    def setup_regional_maps_tab(self):
        """Fill the Products view (see setup_mesoanalysis_tab, which builds
        and registers the page this reads back). The name survives the merge
        because everything in here still is the regional-maps launcher."""
        page = self._tab_pages["Regional Maps"]
        lay = page.layout()

        # Row registry the world-map picker jumps into: key -> (row container
        # widget to flash/scroll, first picker widget to focus). Populated as
        # the rows are built below.
        self._region_rows = {}
        # Every engine on this view renders live figures now, so the switch
        # for it belongs here rather than only on the Specialty tab. The
        # Saved-look combo sits beside it: the two together answer "what does
        # Generate do" — show it live or save it, and saved in which style.
        # (New widgets APPEND after the switch: the saved-picker state file
        # keys widgets by layout index, so the switch keeps its slot.)
        modes = QHBoxLayout()
        modes.setContentsMargins(2, 0, 2, 0)
        modes.addWidget(self._make_interactive_switch(
            "Live figures — view the chart in the app instead of saving a PNG"))
        modes.addSpacing(18)
        _sl_lab = QLabel("Saved look")
        _sl_lab.setToolTip("How saved files from this tab are styled — see "
                           "the dropdown beside this label.")
        modes.addWidget(_sl_lab)
        modes.addWidget(self._make_saved_look_combo())
        modes.addStretch(1)
        lay.addLayout(modes)
        self._build_region_picker_panel(lay)

        # --- Grouped product catalogs (drive the two-stage pickers) -------
        # Labels are exactly the strings _ANALYSIS_CMD / the forecast
        # cmd_map translate to subcommands; only the menu layout changed.
        SFC_ITEMS = ["Surface Analysis (MSLP)", "1000-500 mb Thickness",
                     "Precipitable Water (PWAT)", "Surface 2 m Relative Humidity",
                     "Surface 2 m Dewpoint"]
        # RH ladder (925→300) is available in every region — analysis (RAP),
        # forecast (all models), and every OCONUS GFS adapter — so it lives in
        # the shared list, unlike the CONUS-only 925 wind/dew suite below.
        # Ordered as a height ladder — surface-up (925 → 300 mb), products
        # grouped within each level. Region-specific extras (CONUS 925 suite,
        # Mideast 200 mb STJ, forecast 850 frontogenesis) are appended/inserted
        # by the builders below and folded back into the ladder by _by_level().
        UPPER_ITEMS = [
            # 925 mb
            "925 mb Relative Humidity",
            # 850 mb
            "850 mb Temperature", "850 mb Dewpoint", "850 mb Wind Speed",
            "850 mb Relative Humidity", "850 mb Moisture Advection",
            "850 mb Temp Advection",
            # 700 mb
            "700 mb Temperature", "700 mb Relative Humidity",
            "700 mb Frontogenesis",
            # 500 mb
            "500 mb Temperature", "500 mb Wind Speed",
            "500 mb Relative Vorticity", "500 mb Water Vapor & Vorticity",
            "500 mb Relative Humidity",
            # 300 mb
            "300 mb Wind Speed", "300 mb Divergence/Convergence",
            "300 mb Relative Humidity",
            # 200 mb
            "200 mb Wind Speed",
        ]
        # 925 mb suite — CONUS engine only (weather_maps.py / forecast_maps.py).
        UPPER_925_ITEMS = ["925 mb Wind Speed", "925 mb Dewpoint",
                           "925 mb Temp Advection", "925 mb Moisture Advection"]
        # CAPE suite runs everywhere (CONUS RAP / OCONUS GFS).
        CAPE_ITEMS = ["SB CAPE (Surface-Based)", "ML CAPE (Mixed-Layer)",
                      "MU CAPE (Most-Unstable)", "0-3 km CAPE (3CAPE)",
                      "Normalized CAPE", "Downdraft CAPE (DCAPE)"]
        # Bulk shear suite — CONUS engine only; the OCONUS adapters don't
        # carry it (yet).
        SHEAR_ITEMS = ["Effective Bulk Shear", "Sfc-1 km Bulk Shear",
                       "Sfc-3 km Bulk Shear", "Sfc-6 km Bulk Shear",
                       "Sfc-8 km Bulk Shear"]
        # Supercell/sig-tornado composites + CAPE/eff-shear combos — run
        # everywhere (CONUS RAP / OCONUS GFS, hemisphere-aware kinematics).
        COMP_ITEMS = ["Supercell Composite (RM)", "Supercell Composite (LM)",
                      "Sig Tornado (Eff Layer)", "Sig Tornado (Fixed Layer)",
                      "MU CAPE / Eff Shear", "ML CAPE / Eff Shear",
                      "SB CAPE / 0-6km Shear"]
        OUTLOOK_ITEMS = ["SPC Convective Outlook (Day 1)",
                         "SPC Convective Outlook (Day 2)",
                         "SPC Convective Outlook (Day 3)",
                         "SPC Tornado Outlook (Day 1)",
                         "SPC Tornado Outlook (Day 2)",
                         "SPC Hail Outlook (Day 1)",
                         "SPC Hail Outlook (Day 2)",
                         "SPC Wind Outlook (Day 1)",
                         "SPC Wind Outlook (Day 2)",
                         "SPC Severe Prob (Day 3)",
                         "WPC Excessive Rain (Day 1)",
                         "WPC Excessive Rain (Day 2)",
                         "WPC Excessive Rain (Day 3)",
                         "SPC Fire Wx Outlook (Day 1)",
                         "CPC 6-10 Day Temp Outlook",
                         "CPC 6-10 Day Precip Outlook",
                         "CPC 8-14 Day Temp Outlook",
                         "CPC 8-14 Day Precip Outlook"]
        # 14-day GEFS-ensemble severe suite (severe_outlook.py): fills are
        # member-environment probabilities, SPC official areas outlined on
        # days 1-8. The Archive row's Generate loops these day-by-day
        # instead (forecast days there, not archive hours).
        SEV14_ITEMS = ["14-Day Severe: Any Severe",
                       "14-Day Severe: Thunderstorms",
                       "14-Day Severe: Tornado",
                       "14-Day Severe: Hail",
                       "14-Day Severe: Damaging Wind",
                       "14-Day Severe: All Hazards"]
        # QPF / cloud / CAM-imagery suite — CONUS forecast_maps.py only
        # (per-model accumulation engine; the GFS-only OCONUS scripts don't
        # carry these subcommands). Reflectivity + simulated satellite are
        # additionally HRRR / NAM-3km-only inside the script itself.
        PRECIP_ITEMS = ["MSLP / Thickness / Precip",
                        "Convective Precip & MSLP",
                        "Total Precip Accumulation",
                        "6-h Precip Accumulation",
                        "12-h Precip Accumulation",
                        "24-h Precip Accumulation",
                        "Average Cloud Cover",
                        "Simulated Reflectivity (HRRR/NAM3k)",
                        "Simulated IR Satellite (HRRR/NAM3k)",
                        "Simulated Mid-Level WV (HRRR)"]

        def _by_level(items):
            """Stable-sort upper-air labels into a surface-up height ladder
            (925 → 200 mb), so the product menu stays level-ordered no matter
            which region-specific extras were appended or inserted."""
            def _lvl(label):
                m = re.match(r"\s*(\d+)\s*mb", label)
                return -int(m.group(1)) if m else 1
            return sorted(items, key=_lvl)

        def _analysis_groups(region):
            """Grouped analysis catalog for one region row."""
            surface = list(SFC_ITEMS)
            upper = list(UPPER_ITEMS)
            # MU LI + composites run everywhere (CONUS RAP / OCONUS GFS).
            severe = (list(CAPE_ITEMS) + ["MU Lifted Index + Winds"]
                      + COMP_ITEMS)
            # Tropo ducting runs everywhere (CONUS RAP / OCONUS GFS).
            groups = {"Surface": surface, "Upper Air": upper,
                      "Severe Wx": severe,
                      "Radio Wx": ["Tropo Ducting (VHF/UHF)"]}
            if region == "CONUS":
                upper += UPPER_925_ITEMS
                severe += SHEAR_ITEMS
                surface += ["Dust / Blowing Dust", "Haboob Potential",
                            "Near-Surface Smoke (HRRR)",
                            "Column Smoke (HRRR)",
                            "Surface Visibility & Fog",
                            "Cloud Ceiling & Flight Category"]
                groups["Outlooks"] = list(OUTLOOK_ITEMS)
                # NWS Watches/Warnings/Advisories + SPC watches (weather_maps.py
                # wwa) and the dedicated Mesoscale Discussions chart -- SPC MCDs +
                # WPC MPDs (weather_maps.py md). Both CONUS + --sector zooms.
                groups["Hazards (WWA)"] = ["Convective Hazards",
                                           "Non-Convective W/W",
                                           "Advisories",
                                           "Mesoscale Discussions (SPC + WPC)"]
                groups["Severe 14-Day"] = list(SEV14_ITEMS)
            if region == "MIDEAST":   # region-only products
                surface.append("Dust / Shamal Potential")
            groups["Upper Air"] = _by_level(upper)
            return groups
        self._analysis_groups = _analysis_groups   # reused by the search index

        def _fcst_groups(region):
            """Grouped forecast catalog. CONUS (forecast_maps.py) adds the
            925 mb / 850 mb frontogenesis / bulk-shear products the
            GFS-only OCONUS scripts don't carry."""
            surface = ["Surface Forecast (MSLP)"] + SFC_ITEMS[1:]
            upper = list(UPPER_ITEMS)
            # MU LI + composites: CONUS gfs/nam/hrrr/nam3k via
            # forecast_maps.py (the 3 km models read their profile stack from
            # NCEP's pressure-level files), OCONUS via the GFS adapters'
            # --fhr path.
            severe = (list(CAPE_ITEMS) + ["MU Lifted Index + Winds"]
                      + COMP_ITEMS)
            # Tropo ducting: CONUS gfs/nam/hrrr/nam3k via forecast_maps.py,
            # OCONUS via the GFS adapters' --fhr path.
            groups = {"Surface": surface, "Upper Air": upper,
                      "Severe Wx": severe,
                      "Radio Wx": ["Tropo Ducting (VHF/UHF)"]}
            if region == "CONUS":
                upper += ["850 mb Frontogenesis"] + UPPER_925_ITEMS
                severe += SHEAR_ITEMS
                surface += ["Dust / Blowing Dust", "Haboob Potential",
                            "Near-Surface Smoke (HRRR)",
                            "Column Smoke (HRRR)",
                            "Surface Visibility & Fog",
                            "Cloud Ceiling & Flight Category"]
                groups["Precip & Clouds"] = list(PRECIP_ITEMS)
            if region == "MIDEAST":
                surface.append("Dust / Shamal Potential")
            groups["Upper Air"] = _by_level(upper)
            return groups
        self._fcst_groups = _fcst_groups

        self._FCST_MODEL_MAX = {"GFS": 384, "NAM": 84, "NAM 3km": 60,
                                "HRRR": 48, "ECMWF": 360}

        def _card(title, hint=None):
            card = QFrame(); card.setObjectName("Card")
            v = QVBoxLayout(card)
            v.setContentsMargins(10, 8, 10, 8)
            v.addWidget(_section_header(title, hint))
            lay.addWidget(card)
            return card, v

        # ---- Card 1: Analysis & Regional Maps ----
        _, av = _card("Analysis & Regional Maps",
                      "Current-conditions weather maps for any world region — "
                      "pick a category, then a product, then Generate. To "
                      "LOOK rather than save, the Browse view beside this one "
                      "walks these same engines.")
        grid_w = QWidget(); grid = QGridLayout(grid_w)
        grid.setContentsMargins(0, 0, 0, 0)
        av.addWidget(grid_w)

        def _tag(row_layout, text):
            lab = _bold(text); lab.setFixedWidth(54)
            row_layout.addWidget(lab)

        # Regions are grouped into geographic category sections (Americas /
        # Atlantic, Europe·Africa·Mideast, Asia-Pacific, Polar); each section
        # header (below) spans both grid columns, with its two regions on the
        # row beneath it. RTAG_W is a single label width shared by every
        # region tag so the tags line up down both columns.
        RTAG_W = 78

        def _rtag(row_layout, text):
            lab = _bold(text); lab.setFixedWidth(RTAG_W)
            row_layout.addWidget(lab)

        def _section(row, text):
            """Category divider spanning both grid columns."""
            lab = QLabel(text)
            lab.setStyleSheet(
                f"color:{C('cyan')}; font-size:10px; font-weight:bold; "
                f"letter-spacing:1px; padding:9px 2px 3px 2px; "
                f"border-bottom:1px solid {C('border')};")
            grid.addWidget(lab, row, 0, 1, 2)

        # Each region row: [tag] [region-specific combos] [group] [product].
        # The group/product pair replaces the old single 250-px combo (the
        # flat menus outgrew one dropdown); on_run_* handlers still read
        # only self.<region>_map_type.currentText(), so they're untouched.
        # Grid placement is by category section — see _section() calls below.
        # ATL — Americas / Atlantic section, right column.
        cell = QHBoxLayout(); _rtag(cell, "ATL")
        self.atl_map_group, self.atl_map_type, _ = _grouped_picker(
            _analysis_groups("ATL"))
        cell.addWidget(self.atl_map_group); cell.addWidget(self.atl_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_atl, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 1, 1)
        self._region_rows["atl"] = (cw, self.atl_map_group)
        # EPAC + CPAC — Americas / Atlantic section, RIGHT column (row 2),
        # two thin stacked rows opposite the CONUS Archive strip that fills the
        # left column of this row. NHC East Pacific (140W-75W) and CPHC Central
        # Pacific (180W-140W, Hawaii), both GFS + GOES-West WV. Analysis only
        # (0-hr latest run); forecasts run from the Forecast card.
        epcp_col = QVBoxLayout()
        epcp_col.setContentsMargins(0, 0, 0, 0)
        epcp_col.setSpacing(2)
        cell = QHBoxLayout(); _rtag(cell, "EPAC")
        self.epac_map_group, self.epac_map_type, _ = _grouped_picker(
            _analysis_groups("EPAC"))
        cell.addWidget(self.epac_map_group); cell.addWidget(self.epac_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_epac, width=90))
        epcp_col.addLayout(cell)
        cell = QHBoxLayout(); _rtag(cell, "CPAC")
        self.cpac_map_group, self.cpac_map_type, _ = _grouped_picker(
            _analysis_groups("CPAC"))
        cell.addWidget(self.cpac_map_group); cell.addWidget(self.cpac_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_cpac, width=90))
        epcp_col.addLayout(cell)
        epcp_w = QWidget(); epcp_w.setLayout(epcp_col); grid.addWidget(epcp_w, 2, 1)
        # EPAC + CPAC share the stacked cell; the flash covers both rows and
        # only the focused picker differs.
        self._region_rows["epac"] = (epcp_w, self.epac_map_group)
        self._region_rows["cpac"] = (epcp_w, self.cpac_map_group)
        # CONUS — Americas / Atlantic section, left column. Sector combo (SPC
        # mesoanalysis zooms); carries the CONUS-engine-only products (925 mb,
        # shear, outlooks).
        cell = QHBoxLayout(); _rtag(cell, "CONUS")
        self.conus_sector = _combo(list(self._CONUS_SECTORS), "CONUS", width=78)
        cell.addWidget(self.conus_sector)
        cs_map_b = _btn("🗺", self.on_conus_sector_map, width=32, kind="outline")
        cs_map_b.setToolTip("Pick the SPC sector zoom on a map")
        cell.addWidget(cs_map_b)
        self.conus_map_group, self.conus_map_type, _ = _grouped_picker(
            _analysis_groups("CONUS"))
        cell.addWidget(self.conus_map_group); cell.addWidget(self.conus_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_conus, width=90))
        # Save + Find act on the last SPC mesoscale sector map this row (or
        # the Archive row below it) produced — the shared result deck stays
        # put on whatever slide is on screen when a new one lands, so these
        # jump straight to it instead of making you page through every other
        # product that ran in between.
        conus_find_b = _btn("📁 Find", self.on_conus_find_result, width=68,
                            kind="outline")
        conus_find_b.setToolTip(
            "Jump to the last mesoanalysis sector map you generated (Preview tab)")
        cell.addWidget(conus_find_b)
        conus_save_b = _btn("💾 Save", self.on_conus_save_result, width=72,
                            kind="outline")
        conus_save_b.setToolTip(
            "Jump to the last mesoanalysis sector map you generated and keep "
            "it — copies it into your output folder")
        cell.addWidget(conus_save_b)
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 1, 0)
        self._region_rows["conus"] = (cw, self.conus_sector)
        # Capture the style-default cell margins AND inter-widget spacing so
        # the Archive row below can match them horizontally (its cell zeroes
        # margins to stay vertically tight, which otherwise shifts "Archive"
        # left and its Generate right, breaking alignment with this CONUS row).
        # The spacing matters too: the Archive row's QHBoxLayout is nested in a
        # tight-spaced QVBoxLayout and would otherwise inherit that small gap,
        # nudging its map button / pickers a few px left of these ones.
        _analysis_cm = cell.contentsMargins()
        _analysis_sp = cell.spacing()
        # AU — Asia-Pacific section, right column. Analysis only (0-hr latest
        # run); forecasts live in the Forecast card.
        cell = QHBoxLayout(); _rtag(cell, "AU")
        self.au_domain = _combo(["AU", "SY", "ME", "BN", "AD", "PH", "DN", "R"], "AU", width=65)
        cell.addWidget(self.au_domain)
        au_map_b = _btn("🗺", self.on_au_domain_map, width=32, kind="outline")
        au_map_b.setToolTip("Pick the BoM city domain on a map")
        cell.addWidget(au_map_b)
        self.au_map_group, self.au_map_type, _ = _grouped_picker(
            _analysis_groups("AU"))
        cell.addWidget(self.au_map_group); cell.addWidget(self.au_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_au, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 6, 1)
        self._region_rows["au"] = (cw, self.au_domain)
        # WPAC — Asia-Pacific section, left column. Analysis only (0-hr latest
        # run); forecasts live in the Forecast card.
        cell = QHBoxLayout(); _rtag(cell, "WPAC")
        self.wpac_map_group, self.wpac_map_type, _ = _grouped_picker(
            _analysis_groups("WPAC"))
        cell.addWidget(self.wpac_map_group); cell.addWidget(self.wpac_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_wpac, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 6, 0)
        self._region_rows["wpac"] = (cw, self.wpac_map_group)
        # EU — Europe·Africa·Mideast section, left column. Analysis only (0-hr
        # latest run); forecasts live in the Forecast card.
        cell = QHBoxLayout(); _rtag(cell, "EU")
        self.eu_map_group, self.eu_map_type, _ = _grouped_picker(
            _analysis_groups("EU"))
        cell.addWidget(self.eu_map_group); cell.addWidget(self.eu_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_eu, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 4, 0)
        self._region_rows["eu"] = (cw, self.eu_map_group)
        # MIDEAST — Europe·Africa·Mideast section, right column. Analysis only;
        # forecasts live in the Forecast card. Carries two region-only products
        # (200 mb STJ jet, dust/shamal).
        cell = QHBoxLayout(); _rtag(cell, "MIDEAST")
        self.mideast_map_group, self.mideast_map_type, _ = _grouped_picker(
            _analysis_groups("MIDEAST"))
        cell.addWidget(self.mideast_map_group); cell.addWidget(self.mideast_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_mideast, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 4, 1)
        self._region_rows["mideast"] = (cw, self.mideast_map_group)
        # ANTARCTICA — Polar section, right column. Analysis only (0-hr latest
        # run); forecasts live in the Forecast card. 🗺 opens the clickable
        # domain map, which also carries the POLAR whole-continent pseudo-box
        # (jumps to the S-POLAR row just below).
        cell = QHBoxLayout(); _rtag(cell, "ANTARCTICA")
        self.ant_domain = _combo(["AP", "WD", "DML", "EA", "WL", "RS", "MB"], "AP", width=65)
        self.ant_domain.setToolTip(
            "Antarctic sectors. For the whole-continent ROUND South-Polar map "
            "use the S-POLAR row below (or click 🗺 and pick POLAR).")
        cell.addWidget(self.ant_domain)
        ant_map_b = _btn("🗺", self.on_ant_domain_map, width=32, kind="outline")
        ant_map_b.setToolTip("Pick the Antarctic domain on a map — the big "
                             "POLAR box jumps to the round South-Polar charts")
        cell.addWidget(ant_map_b)
        self.ant_map_group, self.ant_map_type, _ = _grouped_picker(
            _analysis_groups("ANTARCTICA"))
        cell.addWidget(self.ant_map_group); cell.addWidget(self.ant_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_antarctica, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 8, 1)
        self._region_rows["antarctica"] = (cw, self.ant_domain)
        # ARCTIC — Polar section, left column. Analysis only (0-hr latest run);
        # forecasts live in the Forecast card. 🗺 opens the clickable domain
        # map, which also carries the POLAR whole-Arctic pseudo-box (jumps to
        # the N-POLAR row just below).
        cell = QHBoxLayout(); _rtag(cell, "ARCTIC")
        self.arc_domain = _combo(["GR", "GS", "BK", "LP", "CH", "BF", "CA"], "GR", width=65)
        self.arc_domain.setToolTip(
            "Arctic sectors. For the whole-Arctic ROUND North-Polar map "
            "use the N-POLAR row below (or click 🗺 and pick POLAR).")
        cell.addWidget(self.arc_domain)
        arc_map_b = _btn("🗺", self.on_arc_domain_map, width=32, kind="outline")
        arc_map_b.setToolTip("Pick the Arctic domain on a map — the big "
                             "POLAR box jumps to the round North-Polar charts")
        cell.addWidget(arc_map_b)
        self.arc_map_group, self.arc_map_type, _ = _grouped_picker(
            _analysis_groups("ARCTIC"))
        cell.addWidget(self.arc_map_group); cell.addWidget(self.arc_map_type)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_arctic, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 8, 0)
        self._region_rows["arctic"] = (cw, self.arc_domain)
        # ARCTIC circumpolar — round North-Polar whole-Arctic overview
        # (arctic_polar.py). Sits directly beneath the ARCTIC sector row (row 9,
        # left column) as its whole-hemisphere counterpart; these were formerly
        # the Specialty Plots → Polar sub-tab. Own product list + optional F-hr
        # (0/blank = analysis) and lat-edge / lon-at-top disc framing.
        cell = QHBoxLayout(); _rtag(cell, "N-POLAR")
        self.arc_polar_product = _combo(
            ["z500", "t500", "wind500", "jet300", "divcon300", "rh700",
             "wind850", "mslp", "t2m", "pwat", "all"], "jet300", width=96)
        self.arc_polar_product.setToolTip(
            "Round North-Polar whole-Arctic overview (arctic_polar.py)")
        cell.addWidget(self.arc_polar_product)
        self.arc_polar_fhr = _entry("F-hr", width=64)
        self.arc_polar_fhr.setToolTip("Forecast hour — 0 or blank = analysis; "
                                      "e.g. 24 = +24 h")
        cell.addWidget(self.arc_polar_fhr)
        self.arc_polar_latmin = _entry("Lat edge", width=84)
        self.arc_polar_latmin.setToolTip("Equatorward lat edge of the disc "
                                         "(default 50°N)")
        cell.addWidget(self.arc_polar_latmin)
        self.arc_polar_lon0 = _entry("Lon top", width=78)
        self.arc_polar_lon0.setToolTip("Longitude placed at the top of the disc "
                                       "(default 0°)")
        cell.addWidget(self.arc_polar_lon0)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_arctic_polar, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 9, 0)
        self._region_rows["npolar"] = (cw, self.arc_polar_product)
        # ANTARCTICA circumpolar — round South-Polar whole-continent overview
        # (antarctica_polar.py). Row 9, right column, beneath the ANTARCTICA
        # sector row as its whole-continent counterpart.
        cell = QHBoxLayout(); _rtag(cell, "S-POLAR")
        self.polar_product = _combo(
            ["z500", "t500", "wind500", "jet300", "divcon300", "rh700",
             "wind850", "mslp", "t2m", "pwat", "all"], "jet300", width=96)
        self.polar_product.setToolTip(
            "Round South-Polar whole-continent overview (antarctica_polar.py)")
        cell.addWidget(self.polar_product)
        self.polar_fhr = _entry("F-hr", width=64)
        self.polar_fhr.setToolTip("Forecast hour — 0 or blank = analysis; "
                                  "e.g. 24 = +24 h")
        cell.addWidget(self.polar_fhr)
        self.polar_latmax = _entry("Lat edge", width=84)
        self.polar_latmax.setToolTip("Poleward lat edge of the disc "
                                     "(default -50°S)")
        cell.addWidget(self.polar_latmax)
        self.polar_lon0 = _entry("Lon top", width=78)
        self.polar_lon0.setToolTip("Longitude placed at the top of the disc "
                                   "(default 0°)")
        cell.addWidget(self.polar_lon0)
        cell.addStretch(1)
        cell.addWidget(_btn("Generate", self.on_run_antarctica_polar, width=90))
        cw = QWidget(); cw.setLayout(cell); grid.addWidget(cw, 9, 1)
        self._region_rows["spolar"] = (cw, self.polar_product)
        # Category dividers (each spans both columns) — the two regions on the
        # row directly beneath each header belong to that section.
        _section(0, "AMERICAS · ATLANTIC")
        _section(3, "EUROPE · AFRICA · MIDEAST")
        _section(5, "ASIA-PACIFIC")
        _section(7, "POLAR")
        grid.setColumnStretch(0, 1); grid.setColumnStretch(1, 1)

        # Past-hour animation strip (CONUS archive, self-contained row):
        # COD-mesoanalysis-style scroll through ARCHIVED RAP/HRRR/RTMA
        # analyses (with archived obs assimilated — METARs from the IEM
        # archive over land, NDBC realtime2 buoys over water). Its own
        # sector / product pickers + Generate drive
        # weather_maps.py --past B-A/step --animate off UCAR's Best time
        # series (~last 3 days); frames land in the same flip-player/MP4
        # pipeline as every other animation. Slider units are HOURS AGO:
        # left handle = newest, right handle = oldest. The picker skips the
        # current-issuance-only products (outlooks / WWA have no archive)
        # and hosts the 14-day-severe DAY-BY-DAY loop (forecast days — the
        # hour window / step are ignored for those). Lives in the grid cell
        # directly beneath the CONUS analysis row (LEFT column only, so the
        # right column stays free for another product row): pickers +
        # Generate on the first line, the hour-window / step / FPS timing
        # controls on a second line beneath them.
        pastrow = QHBoxLayout()
        # Match the CONUS analysis row's inter-widget spacing (see _analysis_sp
        # above) so the sector / map / group / product boxes and Generate line
        # up column-for-column; otherwise pastrow inherits the tight spacing of
        # its wrapping vertical layout and drifts left of the CONUS row.
        pastrow.setSpacing(_analysis_sp)
        _past_lab = _bold("Archive")
        _past_lab.setFixedWidth(RTAG_W)
        _past_lab.setToolTip(
            "Animate any CONUS analysis product over archived hours — "
            "COD-style time scroll off the ~3-day UCAR archive, with "
            "archived obs (IEM METARs / NDBC buoys) assimilated into each "
            "surface frame.")
        pastrow.addWidget(_past_lab)
        self.conus_past_sector = _combo(list(self._CONUS_SECTORS), "CONUS", width=78)
        self.conus_past_sector.setToolTip(
            "SPC mesoscale sector zoom for the archive scroll "
            "(CONUS = full domain)")
        pastrow.addWidget(self.conus_past_sector)
        cp_map_b = _btn("🗺", self.on_conus_past_sector_map, width=32, kind="outline")
        cp_map_b.setToolTip("Pick the archive-scroll sector zoom on a map")
        pastrow.addWidget(cp_map_b)
        # Same grouped catalog as the CONUS analysis row minus the
        # current-issuance products weather_maps.py refuses under --past;
        # 'All Hazards' drops too (severe14 loops one hazard at a time).
        _past_groups = {g: items for g, items in
                        _analysis_groups("CONUS").items()
                        if g not in ("Outlooks", "Hazards (WWA)")}
        _past_groups["Severe 14-Day"] = [
            i for i in _past_groups["Severe 14-Day"]
            if not i.endswith("All Hazards")]
        self.conus_past_group, self.conus_past_type, _ = _grouped_picker(
            _past_groups)
        pastrow.addWidget(self.conus_past_group)
        pastrow.addWidget(self.conus_past_type)
        pastrow.addStretch(1)
        # Second line: timing controls, indented past the row tag so they
        # sit under the pickers.
        pastsub = QHBoxLayout()
        _past_pad = QLabel("")
        _past_pad.setFixedWidth(RTAG_W)
        pastsub.addWidget(_past_pad)
        aw = QLabel("Past hours (ago)"); aw.setObjectName("Muted")
        pastsub.addWidget(aw)
        self.conus_rng = RangeSlider(0, 48, 1, width=185)
        self.conus_rng.setToolTip("Archived-hour window to animate, in hours "
                                  "before now (both handles drag)")
        pastsub.addWidget(self.conus_rng)
        pastsub.addWidget(QLabel("Step"))
        self.conus_step = _combo(["1", "2", "3", "6"], "1", width=52)
        pastsub.addWidget(self.conus_step)
        pastsub.addWidget(QLabel("FPS"))
        self.conus_fps = _entry(width=52, text="8")
        pastsub.addWidget(self.conus_fps)
        pastsub.addStretch(1)
        past_gen_b = _btn("Generate", self.on_run_conus_past, width=90)
        past_gen_b.setToolTip(
            "Render the selected product at each archived hour in the "
            "window and play the frames as a loop/MP4. 14-day-severe "
            "products loop forecast days 1-14 instead (hour window / "
            "step ignored).")
        pastrow.addWidget(past_gen_b)
        pastcell = QVBoxLayout()
        # Match the analysis cells' horizontal margins so "Archive" lines up
        # under "CONUS" and the Archive Generate lines up with the CONUS
        # Generate; keep top/bottom tight so the row stays attached above.
        pastcell.setContentsMargins(_analysis_cm.left(), 0, _analysis_cm.right(), 0)
        pastcell.setSpacing(2)
        pastcell.addLayout(pastrow)
        pastcell.addLayout(pastsub)
        pw = QWidget(); pw.setLayout(pastcell)
        grid.addWidget(pw, 2, 0)

        # ---- Overlays row: product-specific map overlays layered on top of the
        # analysis / outlook products, independent of the archive animation
        # above. Each toggle names the product family it applies to.
        overlayrow = _hrow(av)
        _ovl_lab = _bold("Overlays")
        _ovl_lab.setFixedWidth(66)
        _ovl_lab.setToolTip("Optional map overlays for specific products — "
                            "each is ignored by products it doesn't apply to.")
        overlayrow.addWidget(_ovl_lab)
        # Outlook hatched overlays (sig-severe ≥10%, tornado CIG, fire
        # dry-thunder). Default on; off passes --no-hatch to weather_maps.py.
        # The label spells out the scope — hatching applies ONLY to the SPC /
        # WPC outlook charts, not to any other product; grouping it as a bare
        # "overlay" made it read as if it hatched everything.
        self.conus_hatch = _switch("Hatching (SPC/WPC outlooks)")
        self.conus_hatch.setChecked(True)
        self.conus_hatch.setToolTip("SPC / WPC OUTLOOK charts only: draw the "
                                    "hatched overlays — significant-severe "
                                    "(≥10%), tornado conditional-intensity "
                                    "groups, fire dry-thunderstorm areas. Off "
                                    "renders the plain probability/category "
                                    "fills. Ignored by every non-outlook "
                                    "product.")
        overlayrow.addWidget(self.conus_hatch)
        # WWA + Mesoscale Discussions charts only: underlay live MRMS base
        # reflectivity beneath the polygons. Off by default (clean base); on
        # appends --radar to `wwa` / `md`.
        self.conus_wwa_radar = _switch("Radar (WWA/MD charts)")
        self.conus_wwa_radar.setToolTip("Watches/Warnings/Advisories and "
                                        "Mesoscale Discussions charts only: "
                                        "underlay live MRMS base reflectivity "
                                        "beneath the hazard / discussion "
                                        "polygons. Ignored by every other "
                                        "product.")
        overlayrow.addWidget(self.conus_wwa_radar)
        # 14-Day Severe products only: plot the CALIBRATED probability of a
        # storm report within 25 mi instead of the raw GEFS member fraction.
        # Off by default — the raw fraction is what this suite has always
        # shown, and a calibration only exists once one has been fitted.
        self.conus_sev_calibrated = _switch("Calibrated (14-Day Severe)")
        self.conus_sev_calibrated.setToolTip(
            "14-Day Severe charts only: plot the calibrated probability of a "
            "severe report within 25 miles, fitted against SPC storm reports, "
            "instead of the raw '% of GEFS members with a supportive "
            "environment'. The two differ by roughly a factor of ten — the "
            "raw fraction is an environment count, not a forecast. Needs a "
            "fitted calibration (severe_calibrate.py fit); grayed out until "
            "one exists for the current probability recipe.")
        overlayrow.addWidget(self.conus_sev_calibrated)
        # Monsoonal trough / ITCZ axis on the tropical basins' surface analysis
        # (ATL / WPAC / AU / MIDEAST mslp). Off by default; on appends --itcz.
        self.regional_itcz = _switch("ITCZ / monsoon trough")
        self.regional_itcz.setToolTip("Tropical basins (ATL / WPAC / EPAC / "
                                      "CPAC / AU / MIDEAST) Surface Analysis: overlay the "
                                      "objective monsoonal-trough / ITCZ axis — "
                                      "an 850 hPa zonal-wind reversal drawn in "
                                      "the WMO double-dash symbol. Draws only "
                                      "where a coherent axis exists, so it's "
                                      "silent when there isn't one.")
        overlayrow.addWidget(self.regional_itcz)
        # Full WMO station models on ANY region's Surface Analysis (CONUS +
        # all 9 regional adapters). Off by default; on appends --metar-plots.
        self.metar_models = _switch("Station models (sfc obs)")
        self.metar_models.setToolTip("Surface Analysis only, every region: "
                                     "AWC-style METAR station plots — sky "
                                     "cover colored by flight category "
                                     "(green VFR / blue MVFR / red IFR / "
                                     "magenta LIFR), temp/dewpoint, present "
                                     "wx, restricted visibility, ceiling, "
                                     "altimeter and wind barb per station. "
                                     "Collision-free: density follows the "
                                     "zoom like the city labels. The obs are "
                                     "assimilated into the contours either "
                                     "way; this only draws them.")
        overlayrow.addWidget(self.metar_models)
        # Road overlay on every regional chart (CONUS, the SPC sub-sectors and
        # all 9 OCONUS adapters). ON by default -- that is the historical
        # behaviour, so an unchanged setting renders exactly what it used to.
        # Off appends --no-roads. State maps carry their own roads and are
        # deliberately NOT governed by this.
        self.regional_roads = _switch("Roads")
        self.regional_roads.setChecked(False)
        self.regional_roads.setToolTip("Draw the road overlay on regional "
                                       "charts: US Interstates on CONUS and "
                                       "the SPC sub-sectors, the Natural Earth "
                                       "major-highway net overseas. Turn it "
                                       "off for a clean map when the roads "
                                       "clutter a tight sector or a busy fill. "
                                       "State maps always draw their own roads "
                                       "and ignore this.")
        overlayrow.addWidget(self.regional_roads)
        # Thickness charts only, every region: crosshatch the geostrophic
        # warm/cold thermal advection read off where the isobars cross the
        # thickness lines -- the "boxology" technique of counting how tight
        # the two contour families cross. Off by default; on appends
        # --boxology. See fb_boxology.py for the derivation.
        self.regional_boxology = _switch("Boxology (thermal advection)")
        self.regional_boxology.setToolTip(
            "1000-500 mb Thickness charts only, every region: fill the boxes "
            "the isobars and the thickness lines cut the map into — red where "
            "the crossing means warm advection, blue where it means cold, and "
            "deeper the tighter the box. This is the classic hand-analysis "
            "'boxology' technique, computed exactly rather than eyeballed — "
            "see the Theory guide for the derivation. Ignored by every other "
            "product.")
        overlayrow.addWidget(self.regional_boxology)
        overlayrow.addStretch(1)
        # Hatching only affects SPC/WPC outlook charts — gray the toggle out
        # until one is the current CONUS selection. The group combo repopulates
        # the product combo with signals blocked, so we must watch BOTH combos.
        self.conus_map_group.currentTextChanged.connect(
            lambda _t: self._sync_hatch_enabled())
        self.conus_map_type.currentTextChanged.connect(
            lambda _t: self._sync_hatch_enabled())
        self._sync_hatch_enabled()   # initial state (default product isn't an outlook)
        # Same two-combo watch for the Calibrated toggle, which additionally
        # depends on whether a calibration has been fitted — re-checked on
        # every selection change so fitting one with the GUI open takes effect.
        for _cb in ("conus_map_group", "conus_map_type",
                    "conus_past_group", "conus_past_type"):
            _w = getattr(self, _cb, None)
            if _w is not None:
                _w.currentTextChanged.connect(
                    lambda _t: self._sync_sev_calibrated_enabled())
        self._sync_sev_calibrated_enabled()

        # ---- Card 2: Forecast Models ----
        # Per-region grouped product menus come from _fcst_groups() above.
        _, fv = _card("Forecast Models",
                      "Future-hour forecasts from GFS/NAM/HRRR/ECMWF — set the "
                      "region, model and forecast hour, then Generate.")
        top = _hrow(fv); _tag(top, "FCST")
        # Region picker: CONUS forecasts allow any model; OCONUS is GFS-only.
        # Region order mirrors the analysis card's category sections:
        # Americas/Atlantic, Europe·Africa·Mideast, Asia-Pacific, Polar.
        self.fcst_region = _combo(["CONUS", "ATL", "EPAC", "CPAC", "EU", "MIDEAST", "WPAC", "AU", "ARCTIC", "ANTARCTICA"], "CONUS", width=96)
        top.addWidget(self.fcst_region)
        # SPC mesoscale sector zoom — forecast_maps.py --sector rides the
        # same wm engine state as the analysis row's combo. CONUS-only
        # (grayed out elsewhere; the OCONUS scripts have no sectors).
        self.fcst_sector = _combo(list(self._CONUS_SECTORS), "CONUS", width=78)
        self.fcst_sector.setToolTip("SPC mesoscale sector zoom "
                                    "(CONUS forecasts only)")
        top.addWidget(self.fcst_sector)
        # AU sub-domain — only shown when AU is the forecast region.
        self.fcst_au_domain = _combo(
            ["AU", "SY", "ME", "BN", "AD", "PH", "DN", "R"], "AU", width=60)
        self.fcst_au_domain.setVisible(False)
        top.addWidget(self.fcst_au_domain)
        # Antarctica sub-domain — only shown when ANTARCTICA is the forecast region.
        self.fcst_ant_domain = _combo(
            ["AP", "WD", "DML", "EA", "WL", "RS", "MB"], "AP", width=60)
        self.fcst_ant_domain.setToolTip(
            "Antarctic sectors. For the whole-continent ROUND South-Polar map "
            "use the POLAR section above (S-POLAR row; analysis + F-hr "
            "forecasts).")
        self.fcst_ant_domain.setVisible(False)
        top.addWidget(self.fcst_ant_domain)
        self.fcst_ant_map_b = _btn("🗺", lambda: self.on_ant_domain_map(fcst=True),
                                   width=32, kind="outline")
        self.fcst_ant_map_b.setToolTip(
            "Pick the Antarctic domain on a map — POLAR jumps to the round charts")
        self.fcst_ant_map_b.setVisible(False)
        top.addWidget(self.fcst_ant_map_b)
        # Arctic sub-domain — only shown when ARCTIC is the forecast region.
        self.fcst_arc_domain = _combo(
            ["GR", "GS", "BK", "LP", "CH", "BF", "CA"], "GR", width=60)
        self.fcst_arc_domain.setToolTip(
            "Arctic sectors. For the whole-Arctic ROUND North-Polar map "
            "use the POLAR section above (N-POLAR row; analysis + F-hr "
            "forecasts).")
        self.fcst_arc_domain.setVisible(False)
        top.addWidget(self.fcst_arc_domain)
        self.fcst_arc_map_b = _btn("🗺", lambda: self.on_arc_domain_map(fcst=True),
                                   width=32, kind="outline")
        self.fcst_arc_map_b.setToolTip(
            "Pick the Arctic domain on a map — POLAR jumps to the round charts")
        self.fcst_arc_map_b.setVisible(False)
        top.addWidget(self.fcst_arc_map_b)
        fcst_map_b = _btn("🗺", self.on_fcst_domain_map, width=32, kind="outline")
        fcst_map_b.setToolTip("Pick the forecast domain on a world map — "
                              "SPC sectors nested in CONUS, city domains in AU")
        top.addWidget(fcst_map_b)
        self.fcst_model = _combo(list(self._FCST_MODEL_MAX.keys()), "GFS", width=95)
        top.addWidget(self.fcst_model)
        # Run picker: "Latest" or a specific posted cycle (hourly for HRRR).
        # ⟳ asks forecast_maps.py `runs --model X` for what's actually up and
        # fills the combo; picking one adds --run YYYYMMDDHH to the job.
        self.fcst_run = _combo(["Latest"], "Latest", width=112)
        self.fcst_run.setToolTip(
            "Model cycle: Latest, or a specific posted run (hit ⟳ to list "
            "them — hourly for HRRR).\n"
            "A cycle marked 'imagery/precip only' is posted at NCEP but "
            "hasn't reached UCAR's feed yet, which lags about an hour: "
            "simulated radar/satellite, smoke and the precip totals can "
            "draw it, upper-air and parcel charts can't.\n"
            "On Latest, each product picks the newest cycle its own feed "
            "carries.")
        self._fcst_run_stamps = {}
        top.addWidget(self.fcst_run)
        self.fcst_run_btn = _btn("⟳", self.on_refresh_runs, width=30)
        self.fcst_run_btn.setToolTip("Refresh the list of available cycles "
                                     "for the selected model")
        top.addWidget(self.fcst_run_btn)
        self.fcst_map_group, self.fcst_map_type, self._fcst_set_groups = \
            _grouped_picker(_fcst_groups("CONUS"))
        self.fcst_map_group.setCurrentText("Upper Air")
        self.fcst_map_type.setCurrentText("500 mb Relative Vorticity")
        top.addWidget(self.fcst_map_group)
        top.addWidget(self.fcst_map_type)
        self.fcst_fronts = _switch("Fronts"); top.addWidget(self.fcst_fronts)
        top.addStretch(1); top.addWidget(_btn("Generate", self.on_run_fcst, width=90))

        # ---- Output row: an EXPLICIT mode choice. Exactly one of the two
        # clusters is enabled at a time, so there's never a question of which
        # hour control the Generate button will read: "Still frame" reads the
        # F-hr box, "Animation" reads the range slider + Step + FPS.
        bot = _hrow(fv)
        ow = _bold("Output"); ow.setFixedWidth(54); bot.addWidget(ow)
        self.fcst_still = QRadioButton("Still frame")
        self.fcst_anim = QRadioButton("Animation (MP4)")
        self._fcst_mode_grp = QButtonGroup(self)
        self._fcst_mode_grp.addButton(self.fcst_still)
        self._fcst_mode_grp.addButton(self.fcst_anim)
        self.fcst_still.setChecked(True)
        bot.addWidget(self.fcst_still)
        # -- still cluster --
        self._fcst_fhr_lab = QLabel("at F-hr")
        bot.addWidget(self._fcst_fhr_lab)
        self.fcst_fhr = _entry("24", width=64)
        self.fcst_fhr.setToolTip("Forecast hour for the still frame — '24', "
                                 "or several at once: '0,24,48'")
        bot.addWidget(self.fcst_fhr)
        sep = QLabel("·"); sep.setObjectName("Muted"); bot.addWidget(sep)
        bot.addWidget(self.fcst_anim)
        # -- animation cluster --
        self._fcst_rng_lab = QLabel("over")
        bot.addWidget(self._fcst_rng_lab)
        self.fcst_rng = RangeSlider(0, 384, 6, width=185); bot.addWidget(self.fcst_rng)
        self._fcst_step_lab = QLabel("every")
        bot.addWidget(self._fcst_step_lab)
        self.fcst_step = _combo(["1", "3", "6", "12", "24"], "6", width=52)
        bot.addWidget(self.fcst_step)
        self._fcst_steph_lab = QLabel("h,")
        bot.addWidget(self._fcst_steph_lab)
        self._fcst_fps_lab = QLabel("FPS")
        bot.addWidget(self._fcst_fps_lab)
        self.fcst_fps = _entry(width=44, text="8"); bot.addWidget(self.fcst_fps)
        # -- live hint: what Generate will actually do --
        self.fcst_hint = QLabel(""); self.fcst_hint.setObjectName("Muted")
        bot.addWidget(self.fcst_hint)
        bot.addStretch(1)
        # -- model-horizon reminder (right edge), kept in sync with the
        # model + pinned run; the slider cap follows it too --
        self.fcst_note = QLabel(""); self.fcst_note.setObjectName("Muted")
        bot.addWidget(self.fcst_note)

        self.fcst_still.toggled.connect(self._on_fcst_mode)
        self.fcst_fhr.textChanged.connect(lambda _t: self._update_fcst_hint())
        self.fcst_step.currentTextChanged.connect(lambda _t: self._update_fcst_hint())
        # Run picks change the reachable horizon (hourly HRRR = F18), so the
        # run combo refreshes the slider cap + note, not just the hint.
        self.fcst_run.currentTextChanged.connect(lambda _t: self._refresh_fcst_caps())
        self.fcst_map_type.currentTextChanged.connect(lambda _t: self._update_fcst_hint())
        self.fcst_rng.changed = self._update_fcst_hint
        self.fcst_region.currentTextChanged.connect(self._on_fcst_region_change)
        self.fcst_model.currentTextChanged.connect(self._on_fcst_model_change)
        self._on_fcst_region_change("CONUS")   # set initial enabled/visible state
        self._on_fcst_mode()                   # gray the inactive output cluster

        lay.addStretch(1)

    def setup_sat_radar_tab(self):
        """Satellite & Radar: a dedicated main tab with a child tab per
        instrument. Each page is its product card on top of an always-on
        clickable sector map (the old 🗺 Map popup, embedded as a side panel)
        whose live pane previews the SELECTED sector — not just the full
        disk / full CONUS mosaic."""
        page = self._tab_pages["Satellite & Radar"]
        lay = page.layout()
        sub = QTabWidget()
        self.satrad_subtabs = sub
        lay.addWidget(sub, 1)

        sat_page = QWidget()
        sv = QVBoxLayout(sat_page)
        sv.setContentsMargins(6, 6, 6, 6)
        sv.setSpacing(6)
        sub.addTab(sat_page, "Satellite")
        rad_page = QWidget()
        rv = QVBoxLayout(rad_page)
        rv.setContentsMargins(6, 6, 6, 6)
        rv.setSpacing(6)
        sub.addTab(rad_page, "Radar")

        self._build_satellite_card(sv)
        self._build_radar_card(rv)

        # Embedded map panels (sector_map.py). Built AFTER the cards so the
        # combos they mirror exist; their live fetches wait for first show.
        self.sat_map_panel = SatSectorMapPanel(
            self, self.SATELLITES, current_bird=self.sat_bird.currentText(),
            on_picked=self._on_sat_panel_pick)
        sv.addWidget(self.sat_map_panel, 1)
        self.radar_map_panel = RadarMapPanel(
            self, on_picked=self._on_radar_panel_pick)
        rv.addWidget(self.radar_map_panel, 1)

        # ⧉ Pop out: the same panel as its own window — the map is wider than
        # any tab, and this is the only thing that gives it both axes and a
        # second screen. Independent per instrument: you pop out the one you
        # are working, and the other sub-tab is untouched.
        self.sat_map_panel.enable_popout("Satellite sector map",
                                         self._on_map_popout)
        self.radar_map_panel.enable_popout("Radar sector map",
                                           self._on_map_popout)
        # Reopen the window the last session left open, at the size and place
        # it was left. Deferred one pass: this runs inside __init__, before the
        # main window is on screen, and a child window that opens before its
        # parent lands wherever the window manager feels like.
        QTimer.singleShot(0, self._restore_map_popouts)

    _MAP_POPOUT_KEYS = {"sat_map_panel": "sat", "radar_map_panel": "radar"}

    def _restore_map_popouts(self):
        # prewarm_imagery() (called between construction and win.show()) pumps
        # its own QEventLoop while it waits on the boot window -- enough to
        # fire this singleShot(0) before the main window is ever shown. Popping
        # a saved map out here would open it over the splash box instead of
        # after the launcher, so re-arm for the next tick until we are
        # actually on screen.
        if not self.isVisible():
            QTimer.singleShot(0, self._restore_map_popouts)
            return
        saved = getattr(self, "_map_popout", None) or {}
        for attr, key in self._MAP_POPOUT_KEYS.items():
            panel = getattr(self, attr, None)
            if panel is not None:
                panel.restore_popout(saved.get(key))

    def _save_map_popouts(self):
        """Whether each map is in a window, and where that window is. Kept
        because it is how someone works, not a per-session look: having to
        re-pop the map every relaunch is the same annoyance the Jobs dock had
        before its state was saved."""
        state = {}
        for attr, key in self._MAP_POPOUT_KEYS.items():
            panel = getattr(self, attr, None)
            got = panel.popout_state() if panel is not None else None
            if got is not None:
                state[key] = got
        self._map_popout = state
        try:
            self._update_config(map_popout=state)
        except Exception:
            pass                        # persistence is best-effort

    def _on_map_popout(self, on):
        """A map entered or left its window — save straight away, so a crash or
        a kill still leaves the setting where the user last put it.

        Except on the way out. Quitting puts every popped-out map back on its
        tab (see closeEvent), and that put-back comes through here: without the
        freeze it overwrote the state closeEvent had just saved, and every
        session ended by recording the maps as parked whatever the user did."""
        if getattr(self, "_map_popout_freeze", False):
            return
        self._save_map_popouts()

        # Seed the panels with the cards' current selections so the live
        # preview shows the right sector from the very first tab open.
        self._sync_sat_panel()
        self._sync_radar_panel()

    _DEFAULT_SAT_BIRD = "GOES-East (GOES-19)"

    def _reset_slow_startup_bird(self):
        """Open on a bird whose map imagery actually arrives.

        Session restore hands back whichever bird was selected last time, and
        that one combo decides how long the boot window sits there. Measured
        cold, over the whole menu: the SLIDER birds land in a couple of seconds
        now that their tiles are fetched in parallel, while the EUMETView ones
        (Meteosat-0°, IODC, and the composite that pairs one with GOES) are a
        coin flip — 8 s on a good run, 45 s to well past two minutes on a bad
        one, with no imagery at all to show for it. So a slow bird is dropped
        back to the GOES default for the launch; picking it again from the
        combo works exactly as it always did.
        """
        try:
            bird = self.sat_bird.currentText()
            if bird and bird_preview_is_slow(bird) \
                    and self.sat_bird.findText(self._DEFAULT_SAT_BIRD) >= 0:
                self.sat_bird.setCurrentText(self._DEFAULT_SAT_BIRD)
        except Exception:
            pass

    def prewarm_imagery(self, boot):
        """Fetch the Satellite & Radar tab's live imagery while the boot window
        is still up, so the tab opens with the sky already on it.

        Both panels normally hold their first fetch until they are shown, which
        is right for a hidden tab but wrong for a launch: the user opens the tab
        and watches "Loading current imagery…" sit under an empty map. warm()
        fires those queued fetches now, off-thread and in parallel, and this
        waits for each to land against a hard budget — SLIDER and RainViewer are
        someone else's public services, so a slow or dead upstream delays the
        launcher by at most the seconds below and never blocks it. Whatever
        hasn't landed by then finishes behind the open window exactly as before.
        """
        # (status line, panel attribute, own cap, bar milestone, detail
        # line — the last names the upstream and the exact selection being
        # fetched, built at wait time off the live combos). What each
        # wait is waiting for is the FIRST FRAME, not the finished loop: the
        # satellite panel paints the newest still and then fills the animation
        # in behind it (sector_map's _refresh_imagery), so a launch spends
        # about five seconds here instead of the half-minute a dozen tile
        # blocks take. The caps are measured cold, over the whole bird menu:
        # RainViewer's mosaic lands in ~2 s and every SLIDER bird in ~5, so the
        # leashes are set where a normal launch never reaches them. What they
        # exist for is the
        # EUMETView birds (19 s to well past two minutes, erratic) — the app no
        # longer OPENS on one (_reset_slow_startup_bird), but it can still be
        # the live selection on a relaunch, and a bad day upstream must not be
        # able to hold the launcher shut.
        stages = [("Fetching live satellite imagery…", "sat_map_panel", 10.0,
                   0.80, self._sat_boot_detail),
                  ("Fetching live radar echoes…", "radar_map_panel", 6.0,
                   0.97, self._radar_boot_detail)]
        live = [(text, getattr(self, attr, None), cap, upto, detail)
                for text, attr, cap, upto, detail in stages]
        # Warm both first so the two fetches overlap; the waits below are just
        # collecting results that are already in flight.
        for _text, panel, _cap, _upto, _detail in live:
            if panel is not None:
                try:
                    panel.warm()
                except Exception:
                    pass                    # a dead panel is not a dead launch
        deadline = time.monotonic() + 12.0  # hard ceiling on the whole warm-up
        for text, panel, cap, upto, detail in live:
            if panel is None:
                continue
            left = min(cap, deadline - time.monotonic())
            try:
                line = detail()
            except Exception:
                line = ""       # a detail line is never worth failing a launch
            boot.wait(panel.imagery_landed, timeout=max(0.0, left), text=text,
                      upto=upto, detail=line)

        # The Mesoanalysis tab's opening chart is STARTED here and deliberately
        # NOT waited on.
        #
        # It used to be a real boot.wait with a 240 s cap, on the argument that
        # a finished tab beats a tab that says "Drawing…" at someone who has
        # just arrived. That argument was wrong about where the waiting hurts.
        # The work is a live RAP/NAM fetch plus a full contour render -- 90-120
        # s measured, and the cap existed because it can be worse -- and
        # spending it on a SPLASH SCREEN holds the entire application shut for
        # a chart on one tab. Every other tab was ready and unreachable.
        #
        # Started-and-moved-on puts that same wait inside the app, where the
        # panel already has the right instrument for it: _build_progress draws
        # a full-width bar across the top of the chart and feeds it the
        # engine's own PROGRESS lines. So the launcher opens now, every other
        # tab is usable immediately, and the one tab that is still working says
        # so, in the place you are already looking.
        meso = getattr(self, "_meso", None)
        if meso is not None:
            try:
                meso.warm_start()
            except Exception as e:
                logging.warning(f"Mesoanalysis warm start skipped: {e}")
            # The globe MAIN VIEW loads during boot, behind this window: the
            # newest build comes off disk into the embedded pane in about a
            # second, so the tab opens already showing the planet while the
            # warm chart is still fetching underneath. The warm chart stays
            # started — a parameter click wants it ready — it just no longer
            # gets to yank the landing off screen when it arrives (_paint).
            try:
                meso.land_on_globe()
            except Exception as e:
                logging.warning(f"Globe landing skipped: {e}")
            # The constant refresh: one stale product rebuilt at a time in
            # its own process, forever. First look shortly after boot, then
            # once a minute (the tick itself decides whether anything is
            # stale enough to rebuild).
            self._globe_auto_timer = QTimer(self)
            self._globe_auto_timer.timeout.connect(self._globe_auto_tick)
            self._globe_auto_timer.start(60_000)
            QTimer.singleShot(20_000, self._globe_auto_tick)

    def _sat_boot_detail(self):
        """The satellite fetch, named: who is being asked, for which bird,
        product and sector. Read off the live combos, so the boot line describes
        the request actually in flight rather than a generic one."""
        # The Product combo's own text ("13 - Clean IR"), not the bare code:
        # the label is the half that means something at a glance.
        return " · ".join(("NOAA SLIDER", self.sat_bird.currentText(),
                           self.sat_product.currentText(),
                           self.sat_sector.currentText()))

    def _radar_boot_detail(self):
        """Same for radar, including which of the two renderers the selected
        region routes to — MRMS inside the US mosaics, RainViewer outside."""
        key = self._radar_region_key()
        src = ("RainViewer worldwide composite" if self._radar_is_world(key)
               else "NOAA MRMS mosaic")
        return f"{src} · {self.radar_region.currentText()} · tiles + legend"

    # ---- embedded panel <-> card wiring (Satellite & Radar tab) ----
    def _sync_sat_panel(self):
        """Card combos -> satellite panel: follow the bird, drape the map in the
        picked product (IR, WV, an RGB…) and preview the selected sector."""
        p = getattr(self, "sat_map_panel", None)
        if p is None:
            return
        p.sync(bird=self.sat_bird.currentText(),
               product=self._current_product_code(),
               key=self._current_region(), label=self.sat_sector.currentText())

    def _sync_radar_panel(self):
        """Card combos -> radar panel: preview the selected region (custom
        map-drawn boxes pass their stashed extent through)."""
        p = getattr(self, "radar_map_panel", None)
        if p is None:
            return
        key = self._radar_region_key()
        if key == self._RADAR_CUSTOM_ITEM:
            if getattr(self, "_radar_custom", None):
                ext, lbl = self._radar_custom
                p.show_region("__custom__", extent=list(ext), label=lbl)
            return
        p.show_region(key, label=self.radar_region.currentText())

    def _on_sat_panel_pick(self, info):
        """Satellite panel pick: mirror it into the Bird/Sector combos (the
        normal cascades repopulate products) and honor Generate-on-pick."""
        if info.get("bird") and info["bird"] != self.sat_bird.currentText():
            self.sat_bird.setCurrentText(info["bird"])
        if info.get("label"):
            self.sat_sector.setCurrentText(info["label"])
        if info.get("generate"):
            self.on_run_sat()

    def _on_radar_panel_pick(self, info):
        """Radar panel pick: regular picks set the region cascade; quadrant
        sub-sectors and shift-drawn boxes stash their extent behind the
        'custom (map)' combo entry and run via --extent. The panel says which
        renderer can reach the box (info['world']): MRMS only has grids over
        its own mosaics, so a box drawn over Europe or Japan is RainViewer's.
        The entry lands under CONUS or World to match."""
        if info.get("extent"):
            self._radar_custom = (info["extent"],
                                  info.get("label") or "Custom box")
            self._radar_custom_world = bool(info.get("world"))
            self._radar_custom_continent = ("World" if self._radar_custom_world
                                            else "CONUS")
            group = self._radar_custom_continent
            # Repopulate the group ourselves (that's what appends the custom
            # entry, now that _radar_custom exists) with the custom entry
            # already selected, rather than letting the combo land on the
            # group's first region on the way past: that lands as a real
            # selection, and the map panel would follow it out to another level
            # and refetch a mosaic nobody asked for.
            self.radar_continent.blockSignals(True)
            self.radar_continent.setCurrentText(group)
            self.radar_continent.blockSignals(False)
            self._populate_radar_regions(group,
                                         select=self._RADAR_CUSTOM_ITEM)
            self.radar_region.setToolTip(
                f"{self._radar_custom[1]}: {self._radar_custom[0]}")
        else:
            self._set_radar_region(info["key"])
        if info.get("generate"):
            self.on_run_radar()

    def _build_satellite_card(self, lay):
        card = QFrame(); card.setObjectName("Card")
        self.sat_card = card
        v = QVBoxLayout(card); v.setContentsMargins(10, 8, 10, 8)
        hdr = QLabel("Satellite"); hdr.setObjectName("Header"); v.addWidget(hdr)

        goes_prods = {"2": "Red Visible (0.64µm)", "14": "Clean LW IR Window (10.3µm)",
                      "9": "Mid-level WV (6.9µm)", "114": "Dvorak BD-Enhanced IR (10.3µm)",
                      "4": "Cirrus (1.37µm)", "5": "Snow/Ice (1.61µm)",
                      "6": "Cloud Particle Size (2.24µm)", "12": "Ozone (9.6µm)",
                      "201": "Day Cloud Phase RGB", "202": "Nighttime Microphysics RGB",
                      "203": "Fire RGB (Day Land Cloud Fire)", "204": "Sandwich (Vis + IR)",
                      "205": "Airmass RGB", "206": "Dust RGB (SAL — day & night)",
                      "207": "Day Convection RGB"}
        # Dual-bird GOES composites now carry the full single-bird menu: extra
        # bands blend per-channel (CMIP), RGBs ride one MCMIP file per bird with
        # per-band seam-matching before the recipe (see build_composite_rgb_grid).
        goes_comp_prods = dict(goes_prods)
        # The GOES-East + Meteosat pair is singles-only: SEVIRI has no MCMIP
        # equivalent (RGBs would cost one Data Tailor job per channel per bird),
        # so the engine refuses RGBs there. 5/12/114 map to IR_016/IR_097/IR_108.
        atl_comp_prods = {"2": "Red Visible (0.64µm)", "14": "Clean LW IR Window (10.3µm)",
                          "9": "Mid-level WV (6.9µm)", "114": "Dvorak BD-Enhanced IR",
                          "5": "Snow/Ice (1.6µm)", "12": "Ozone (9.6µm)"}
        # SEVIRI has no 2.2µm channel (no Particle Size / true fire RGB -> Natural
        # Colour instead) and no 1.37µm cirrus band. RGB composites cost one Data
        # Tailor download PER CHANNEL (3-4 per frame) -- flagged in the labels.
        eum_prods = {"2": "Red Visible", "9": "Water Vapor", "14": "Infrared",
                     "5": "Snow/Ice (1.6µm)", "12": "Ozone (9.7µm)",
                     "201": "Day Cloud Phase RGB (3× fetch)",
                     "202": "Nighttime Microphysics RGB (3× fetch)",
                     "203": "Natural Color RGB (3× fetch)",
                     "204": "Sandwich (Vis + IR, 2× fetch)",
                     "205": "Airmass RGB (4× fetch)",
                     "206": "Dust RGB (3× fetch — day & night)",
                     "207": "Day Convection RGB (6× fetch)"}
        him_prods = {"14": "IR Window (11.2µm) — custom", "9": "Mid-Level WV (6.9µm) — custom",
                     "114": "Dvorak BD-Enhanced IR (11.2µm)",
                     "5": "Snow/Ice (1.6µm)", "6": "Cloud Particle Size (2.3µm)",
                     "12": "Ozone (9.6µm)",
                     "201": "Day Cloud Phase RGB", "202": "Nighttime Microphysics RGB",
                     "203": "Fire RGB (Day Land Cloud Fire)", "204": "Sandwich (Vis + IR)",
                     "205": "Airmass RGB", "206": "Dust RGB (SAL — day & night)",
                     "207": "Day Convection RGB"}
        slider_sector_prods = {
            "geocolor": "GeoColor (True Color)", "band_13": "IR Window (10.4µm)",
            "band_08": "WV — Upper (6.2µm)", "band_09": "WV — Mid (6.9µm)",
            "band_10": "WV — Lower (7.3µm)",
        }
        # Tropical storm floaters carry two engines behind one sector: GeoColor
        # (pre-rendered SLIDER/RAMMB, code 2) plus the raw-band products rendered
        # from radiance with the custom colorbars (IR/WV/Dvorak = 14/9/114). sat.py
        # routes on the code: 2 -> GeoColor engine, others -> raw floater.
        floater_prods = {
            "2": "GeoColor (True Color)",
            "14": "IR Window — custom",
            "9": "Mid-Level WV — custom",
            "114": "Dvorak BD-Enhanced IR",
            # Multi-band RGBs ride the raw-band floater engine (GOES: MCMIP full
            # disk cropped to the storm; Himawari: ISatSS mosaics).
            "201": "Day Cloud Phase RGB",
            "202": "Nighttime Microphysics RGB",
            "203": "Fire RGB",
            "204": "Sandwich (Vis + IR)",
            "205": "Airmass RGB",
            "206": "Dust RGB",
            "207": "Day Convection RGB",
        }
        # Meteosat storm floaters (0deg prime + IODC). Same two-engine split as the
        # GOES floaters: GeoColor (2) rides the keyless SLIDER/RAMMB engine; the raw
        # IR/WV/Dvorak/RGB products render from SEVIRI radiance via EUMETSAT Data
        # Tailor with the SAME custom colorbars, so an Indian-Ocean or eastern-
        # Atlantic storm floats with full parity. SEVIRI-accurate labels + the Data
        # Tailor fetch counts (each RGB channel is a separate job -- mind the ledger).
        meteosat_floater_prods = {
            "2": "GeoColor (True Color)",
            "14": "IR Window (10.8µm) — custom",
            "9": "Water Vapor (6.2µm) — custom",
            "114": "Dvorak BD-Enhanced IR",
            "5": "Snow/Ice (1.6µm)",
            "12": "Ozone (9.7µm)",
            "201": "Day Cloud Phase RGB (3× fetch)",
            "202": "Nighttime Microphysics RGB (3× fetch)",
            "203": "Natural Color RGB (3× fetch)",
            "204": "Sandwich (Vis + IR, 2× fetch)",
            "205": "Airmass RGB (4× fetch)",
            "206": "Dust RGB (3× fetch — day & night)",
            "207": "Day Convection RGB (6× fetch)",
        }
        # NRL tcweb passive-microwave / scatterometer / rain products. Keys are the
        # exact NRL product strings (passed to sat.py as --mw-product); values are
        # friendly labels. Grouped: 89/91 GHz imager, 37 GHz imager, sounders,
        # winds, rain, then storm-centered GEO passthrough. See sat_tcweb.py.
        tcweb_prods = {
            "color89": "89 GHz color — deep convection", "89pct": "89 GHz PCT — ice scattering",
            "89V": "89 GHz V-pol", "89H": "89 GHz H-pol", "89HW": "89 GHz H (weighted)",
            "89H-Physical": "89 GHz H (physical Tb)",
            "color91": "91 GHz color (SSMIS)", "91pct": "91 GHz PCT (SSMIS)",
            "91H": "91 GHz H (SSMIS)", "91HW": "91 GHz H weighted (SSMIS)",
            "91H-Physical": "91 GHz H physical (SSMIS)",
            "color37": "37 GHz color — RI ring", "37pct": "37 GHz PCT",
            "37V": "37 GHz V-pol", "37H": "37 GHz H-pol",
            "37H-Physical": "37 GHz H (physical Tb)", "37H-Legacy": "37 GHz H (legacy)",
            "183-1H": "183±1 GHz — upper WV", "183-3H": "183±3 GHz — mid WV",
            "183H": "183 GHz H", "190V": "190 GHz V — WV", "157V": "157 GHz V (MHS)",
            "165H": "165 GHz H", "150H": "150 GHz H", "TB50": "50–60 GHz — warm core",
            "TB89": "89 GHz Tb (MWI/AWS)", "TB165": "165 GHz Tb", "TB180": "180 GHz Tb",
            "TB325-1": "325±1 GHz Tb (sub-mm)",
            "windspeed": "Surface wind speed", "nrcs": "Radar cross-section (ASCAT)",
            "Rain": "Rain (IMERG)", "RainRate": "Rain rate (AMSU/MHS)",
            "GeoColor": "GeoColor (true color/IR)", "Infrared": "Infrared (color)",
            "Infrared-Gray": "Infrared (gray)", "IR-BD": "IR — Dvorak BD",
            "Visible": "Visible", "WV": "Water vapor (mid)", "WV-Upper": "Water vapor (upper)",
            "WV-Lower": "Water vapor (lower)", "Overshooting-Top": "Overshooting tops",
            "TrueColor": "True color", "Night-Vis": "Night visible (DNB)",
            "Night-Vis-IR": "Night visible + IR", "Lunar-Ref": "Lunar reflectance",
            "Lunar-Ref-IR": "Lunar reflectance + IR",
        }

        self.SATELLITES = {
            "GOES-East (GOES-19)": {
                "pos": "0.0°, 75.2°W", "prods": goes_prods,
                "sectors": {
                    "CONUS": "conus", "Full Disk": "goes_east_fd",
                    "Storm Floater": "goes_east_floater",
                    "Mesoscale Floater 1": "east_meso1", "Mesoscale Floater 2": "east_meso2",
                    "Northern Hemisphere": "northern_hemisphere",
                    "Southern Hemisphere": "southern_hemisphere",
                    "Northeast US": "northeast", "Southeast US": "southeast",
                    "Gulf Coast": "gulfcoast", "Florida": "florida", "Texas": "texas",
                    "North GA + North AL": "north_ga_al",
                    "Midwest": "midwest", "Great Lakes": "great_lakes",
                    "Rocky Mountains": "rocky_mountains", "Southwest US": "southwest",
                    "Northwest US": "northwest", "Caribbean": "caribbean",
                    "Central America": "central_america",
                    # Canada — GOES-East single-bird, native-res full-disk crops.
                    # East is the only bird that sees the whole country, so the
                    # national view + all central/eastern regions live here.
                    "Canada (National)": "ca_e_national",
                    "Canada: Prairies": "ca_e_prairies",
                    "Canada: Ontario": "ca_e_ontario",
                    "Canada: Quebec": "ca_e_quebec",
                    "Canada: Atlantic": "ca_e_atlantic",
                    "Canada: Southern Ontario": "ca_e_sont",
                    "Canada: Maritimes": "ca_e_maritimes",
                    # SPC mesoanalysis sectors (same boxes as CONUS maps --sector /
                    # radar); GOES-East images these 8 central+eastern sectors cleanly.
                    "SPC: Northern Plains": "east_nplains",
                    "SPC: Central Plains": "east_cplains",
                    "SPC: Southern Plains": "east_splains",
                    "SPC: Midwest": "east_mw",
                    "SPC: Great Lakes": "east_gl",
                    "SPC: Northeast": "east_ne",
                    "SPC: East Central": "east_ec",
                    "SPC: Southeast": "east_se",
                },
            },
            "GOES-West (GOES-18)": {
                "pos": "0.0°, 137.0°W", "prods": goes_prods,
                "sectors": {
                    "Full Disk": "west_fulldisk",
                    "Storm Floater": "goes_west_floater",
                    "Mesoscale Floater 1": "west_meso1",
                    "Mesoscale Floater 2": "west_meso2",
                    "West Coast US": "westcoast",
                    "Pacific Northwest": "west_pacnw",
                    "California": "west_california",
                    "Great Basin": "west_greatbasin",
                    "Desert Southwest": "west_desertsw",
                    "Hawaii": "west_hawaii",
                    "Eastern Pacific": "west_epac",
                    "Alaska": "west_alaska",
                    # Canada — GOES-West single-bird, native-res full-disk crops.
                    # West sits at 137°W, so it's the SHARP option for the western
                    # provinces (BC/Prairies/Yukon); eastern Canada is past West's
                    # limb and lives under GOES-East instead.
                    "Canada: British Columbia": "ca_w_bc",
                    "Canada: Prairies": "ca_w_prairies",
                    "Canada: Yukon & NWT": "ca_w_yukon",
                    "Canada: SW BC / Vancouver": "ca_w_swbc",
                    "Canada: Alberta Corridor": "ca_w_alberta",
                    # SPC mesoanalysis sectors (same boxes as CONUS maps --sector /
                    # radar); the 3 western sectors ride West's full disk (no wedge).
                    "SPC: Pacific Northwest": "west_nw",
                    "SPC: Southwest": "west_sw",
                    "SPC: Great Basin": "west_gb",
                },
            },
            "GOES East + West (Composite)": {
                "pos": "75.2°W + 137.2°W", "prods": goes_comp_prods,
                "sectors": {
                    "North America (w/ Central America)": "composite_na",
                    "CONUS": "composite_conus",
                    "Mexico": "composite_mexico",
                    # NHC's Pacific TWO domain (dateline to the Americas). The
                    # GOES-West single-bird "Eastern Pacific" above is sharper
                    # mid-basin but goes limb-oblique at the Central American
                    # coast; this blend keeps the genesis region at nadir.
                    "Eastern Pacific (Basin)": "composite_epac",
                    # Canada — national view + Environment-Canada-style regions
                    # (all ride the East+West blend; see COMPOSITE_SECTORS).
                    "Canada (National)": "composite_canada",
                    "Canada: British Columbia": "composite_ca_bc",
                    "Canada: Prairies": "composite_ca_prairies",
                    "Canada: Ontario": "composite_ca_on",
                    "Canada: Quebec": "composite_ca_qc",
                    "Canada: Atlantic": "composite_ca_atl",
                    "Canada: North / Territories": "composite_ca_north",
                    # SPC mesoanalysis sectors (same boxes as CONUS maps --sector)
                    "SPC: Pacific Northwest": "composite_nw",
                    "SPC: Southwest": "composite_sw",
                    "SPC: Great Basin": "composite_gb",
                    "SPC: Northern Plains": "composite_nplains",
                    "SPC: Central Plains": "composite_cplains",
                    "SPC: Southern Plains": "composite_splains",
                    "SPC: Midwest": "composite_mw",
                    "SPC: Great Lakes": "composite_gl",
                    "SPC: Northeast": "composite_ne",
                    "SPC: East Central": "composite_ec",
                    "SPC: Southeast": "composite_se",
                },
            },
            "GOES-East + Meteosat-0° (Composite)": {
                "pos": "75.2°W + 0.0°", "prods": atl_comp_prods,
                "sectors": {
                    "Atlantic (full basin)": "composite_atlantic",
                    "Tropical Atlantic (MDR)": "composite_tropatl",
                    "North Atlantic": "composite_natl",
                },
            },
            "Himawari-9": {
                "pos": "0.0°, 140.7°E", "prods": him_prods,
                "sectors": {
                    "Storm Floater (raw-band Vis/IR/WV)": "himawari_raw_floater",
                    "Full Disk (raw-band IR/WV)": "himawari_raw",
                    "Northern Hemisphere": "himawari_nh", "Southern Hemisphere": "himawari_sh",
                    "W. Pacific": "himawari_wpac", "Japan": "himawari_japan",
                    "Philippines": "himawari_philippines",
                    "SE Asia (Indochina/Bangladesh)": "himawari_seasia",
                    "Indonesia": "himawari_indonesia", "China / Mongolia": "himawari_china",
                    "Australia": "himawari_australia", "New Zealand": "himawari_nz",
                    "Australia — WA": "himawari_au_wa", "Australia — NT": "himawari_au_nt",
                    "Australia — SA": "himawari_au_sa", "Australia — QLD": "himawari_au_qld",
                    "Australia — NSW": "himawari_au_nsw", "Australia — VIC": "himawari_au_vic",
                    "Australia — TAS": "himawari_au_tas", "Christmas Island": "himawari_christmas_i",
                    "Cocos (Keeling) Is.": "himawari_cocos", "Ashmore & Cartier": "himawari_ashmore",
                    "Norfolk Island": "himawari_norfolk", "Coral Sea Is.": "himawari_coral_sea",
                },
            },
            "Himawari-9 (SLIDER)": {
                "pos": "0.0°, 140.7°E", "prods": slider_sector_prods,
                "sectors": {
                    "Full Disk": "hs_fulldisk", "Storm Floater": "himawari_floater",
                    "Northern Hemisphere": "hs_himawari_nh", "Southern Hemisphere": "hs_himawari_sh",
                    "W. Pacific": "hs_himawari_wpac", "Japan": "hs_himawari_japan",
                    "Philippines": "hs_himawari_philippines",
                    "SE Asia (Indochina/Bangladesh)": "hs_himawari_seasia",
                    "Indonesia": "hs_himawari_indonesia", "China / Mongolia": "hs_himawari_china",
                    "Australia": "hs_himawari_australia", "New Zealand": "hs_himawari_nz",
                    "Australia — WA": "hs_himawari_au_wa", "Australia — NT": "hs_himawari_au_nt",
                    "Australia — SA": "hs_himawari_au_sa", "Australia — QLD": "hs_himawari_au_qld",
                    "Australia — NSW": "hs_himawari_au_nsw", "Australia — VIC": "hs_himawari_au_vic",
                    "Australia — TAS": "hs_himawari_au_tas", "Christmas Island": "hs_himawari_christmas_i",
                    "Cocos (Keeling) Is.": "hs_himawari_cocos", "Ashmore & Cartier": "hs_himawari_ashmore",
                    "Norfolk Island": "hs_himawari_norfolk", "Coral Sea Is.": "hs_himawari_coral_sea",
                },
            },
            "Meteosat 0° (SEVIRI)": {
                "pos": "0.0°, 0.0°", "prods": eum_prods,
                "sectors": {
                    "Storm Floater (custom IR/WV)": "meteosat_0_floater",
                    "Full Disk": "eumetsat_fd", "Europe": "europe", "UK & Ireland": "uk_ireland",
                    "Scandinavia": "scandinavia", "North Sea": "north_sea",
                    "Iberian Peninsula": "iberian_peninsula", "Mediterranean": "mediterranean",
                    "East Atlantic": "eatlantic", "Cape Verde": "capeverde", "Africa": "africa",
                    "Africa (Zoom)": "africa_zoom", "North Africa": "north_africa",
                    "West Africa": "west_africa", "Sahel": "sahel",
                    "Central Africa": "central_africa", "Southern Africa": "southern_africa",
                },
            },
            "Meteosat IODC (SEVIRI)": {
                "pos": "0.0°, 45.5°E", "prods": eum_prods,
                "sectors": {
                    "Storm Floater (custom IR/WV)": "meteosat_iodc_floater",
                    "Full Disk": "iodc_fd", "Indian Ocean": "iodc", "Middle East": "middle_east",
                    "Arabian Peninsula": "arabian_peninsula", "Persian Gulf": "persian_gulf",
                    "Iran": "iran", "Horn of Africa": "horn_of_africa",
                    "East Africa": "east_africa_iodc", "Madagascar": "madagascar",
                },
            },
            "Passive Microwave (NRL TC)": {
                "pos": "LEO polar orbiters", "prods": tcweb_prods,
                "sectors": {"Storm Floater (microwave)": "tcweb_floater"},
            },
        }

        self.sat_product_codes = {rk: info["prods"]
                                  for info in self.SATELLITES.values()
                                  for rk in info["sectors"].values()}
        # GOES/Himawari tropical floaters: GeoColor + custom IR/WV/Dvorak (same set).
        self.geo_floater_regions = {"himawari_floater", "goes_east_floater", "goes_west_floater"}
        self.sat_product_codes["himawari_floater"] = floater_prods
        self.sat_product_codes["goes_east_floater"] = floater_prods
        self.sat_product_codes["goes_west_floater"] = floater_prods
        # Meteosat floaters: GeoColor (keyless SLIDER) + custom IR/WV/Dvorak/RGB via
        # SEVIRI Data Tailor. They lead with GeoColor like the others but carry their
        # own SEVIRI menu. Override BEFORE eumetsat_regions is built so GeoColor
        # stays ungated; only the non-GeoColor products demand a key (gated per
        # selected product in on_run_sat via self.meteosat_floater_regions).
        self.meteosat_floater_regions = {"meteosat_0_floater", "meteosat_iodc_floater"}
        self.geo_floater_regions |= self.meteosat_floater_regions
        self.sat_product_codes["meteosat_0_floater"] = meteosat_floater_prods
        self.sat_product_codes["meteosat_iodc_floater"] = meteosat_floater_prods
        # Every floater that requires a --storm/--basin (all of them): the
        # GeoColor/SEVIRI floaters plus the raw-band Himawari and the microwave
        # floater. ONE source of truth so the single-image and animation command
        # builders can't drift -- they did once, silently dropping --storm from the
        # static GOES floater path.
        self.storm_floater_regions = self.geo_floater_regions | {
            "himawari_raw_floater", "tcweb_floater"}
        self.slider_sector_regions = {rk for rk in self.sat_product_codes
                                      if str(rk).startswith("hs_")}
        self.eumetsat_regions = {k for k, v in self.sat_product_codes.items() if v is eum_prods}
        # Cross-agency composites ride the EUMETSAT Data Store for their Meteosat
        # side, so every sector under that bird needs the same creds gate even
        # though its product menu is GOES-style.
        self.eumetsat_regions.update(
            self.SATELLITES["GOES-East + Meteosat-0° (Composite)"]["sectors"].values())
        self.glm_capable_regions = {
            rk for name, info in self.SATELLITES.items() if name.startswith("GOES")
            for rk in info["sectors"].values()
        } - {"goes_east_floater", "goes_west_floater"}
        # (goes_composite fetches BOTH birds' GLM, flashes split at the blend seam.)
        # GOES storm floaters are subtracted above because their RAMMB TC Real-Time
        # frames are pre-rendered passthroughs. They CAN carry GLM, though, when the
        # FrostByte SLIDER GeoColor engine draws them (source = FrostByte + GeoColor
        # product) -- _sync_glm_enabled re-enables the toggle in exactly that case.
        self._GOES_FLOATER_REGIONS = {"goes_east_floater", "goes_west_floater"}

        # Row 1: bird / pos / sector / product / Generate
        f1 = _hrow(v)
        # Not width-pinned to the 74px gutter the rows below share: row 1 is the
        # widest row in the card, and padding its label just to line up with
        # "Floater" would spend 49px of the scarcest space here on cosmetics.
        f1.addWidget(_bold("Bird"))
        self.sat_bird = _combo(list(self.SATELLITES.keys()), width=190)
        f1.addWidget(self.sat_bird)
        self.sat_pos_label = QLabel(""); self.sat_pos_label.setObjectName("Muted")
        f1.addWidget(self.sat_pos_label)
        f1.addWidget(QLabel("Sector"))
        self.sat_sector = _combo(width=200)
        self.sat_sector.setToolTip(
            "Pick a sector here or click one on the map below — hover a box "
            "to highlight it (right-click lists overlapping sectors); the "
            "side pane shows what that view looks like right now")
        f1.addWidget(self.sat_sector)
        self.sat_product = _combo(width=260)
        f1.addWidget(self.sat_product)
        f1.addStretch(1)
        f1.addWidget(_btn("Generate", self.on_run_sat, width=80))

        # Row 2: floater basin / storm / source / GLM  (microwave controls live on
        # their own row 2b below, which only appears on the tcweb floater)
        self._BASIN_LABELS = {
            "W. Pacific": "wpac", "Atlantic": "atlantic", "E. Pacific": "epac",
            "C. Pacific": "cpac",
            "N. Indian": "nio", "S. Hemisphere": "shem", "All basins": "all",
        }
        # Which basins each floater's satellite can actually image. Fixed-disk raw
        # floaters only see their own hemisphere; the SLIDER GeoColor floater
        # (auto-picks its GEO sat by storm longitude) and the microwave floater
        # (LEO polar orbiters) are global, so they're absent here and keep the full
        # list. Himawari-9 sits at 140.7°E — it can't see the Atlantic or E-Pac.
        self._FLOATER_BASINS = {
            "himawari_raw_floater": ["W. Pacific", "N. Indian", "S. Hemisphere"],
            "goes_east_floater":    ["Atlantic", "E. Pacific"],
            "goes_west_floater":    ["E. Pacific", "C. Pacific", "W. Pacific", "S. Hemisphere"],
            # Meteosat prime (0°) images the whole Atlantic + Africa/Europe/Med;
            # IODC (45.5°E) images the N. Indian Ocean + SW Indian (S. Hemisphere).
            "meteosat_0_floater":    ["Atlantic", "S. Hemisphere"],
            "meteosat_iodc_floater": ["N. Indian", "S. Hemisphere"],
        }
        self._FLOATER_BASIN_DEFAULT = {
            "himawari_raw_floater": "W. Pacific",
            "goes_east_floater": "Atlantic", "goes_west_floater": "E. Pacific",
            "meteosat_0_floater": "Atlantic", "meteosat_iodc_floater": "N. Indian",
        }
        f2 = _hrow(v)
        # Same 74px label gutter as the Microwave and Animation rows, so the card's
        # rows start on one vertical line.
        flab = _bold("Floater"); flab.setFixedWidth(74); f2.addWidget(flab)
        self.sat_basin = _combo(list(self._BASIN_LABELS.keys()), "W. Pacific", width=110)
        self.sat_basin.setEnabled(False)
        f2.addWidget(self.sat_basin)
        self._storm_map = {}
        # Per-storm NRL tcweb availability. {product: {"platforms": [row, ...]
        # newest-first, plus the freshest row's platform/sensor/count/latest
        # promoted to the top level}} once probed; None while unknown (no storm
        # picked / probe in flight / probe failed). None means "don't gate" --
        # never hide a product just because the network hiccuped. Each row is
        # per-platform and keeps its OWN frame count: an animation's usable frame
        # depth is per-platform (sat_tcweb walks one platform's records by
        # offset), so counts must never be pooled across birds.
        self._mw_avail = None
        self._mw_avail_storm = None      # storm arg the cached map belongs to
        self._mw_avail_seq = 0           # stale-response guard for the probe thread
        self._mw_avail_at = 0.0          # monotonic stamp of the cached probe
        self._mw_desc = {}               # product -> plain-English description
        self._mw_platform_map = {}       # platform-combo label -> tcweb platform
        self._STORM_HINT = "type 09W/05L • or ⟳ Storms"
        self._STORM_PLACEHOLDERS = {self._STORM_HINT, "click ⟳ Storms",
                                    "loading…", "(none active)", ""}
        self.sat_storm = _combo(width=220, editable=True)
        self.sat_storm.setEnabled(False)
        f2.addWidget(self.sat_storm)
        self.sat_storm_btn = _btn("⟳ Storms", self.refresh_storms, width=90)
        self.sat_storm_btn.setEnabled(False)
        f2.addWidget(self.sat_storm_btn)
        self.sat_overpass_btn = _btn("⧗ Next passes", self.on_next_passes, width=110)
        self.sat_overpass_btn.setEnabled(False)
        self.sat_overpass_btn.setToolTip("Predicted next microwave satellite overpasses of the selected storm")
        f2.addWidget(self.sat_overpass_btn)
        self._SAT_SOURCE_LABELS = {"Auto": "auto", "TC Real-Time": "rt", "FrostByte": "slider"}
        f2.addWidget(QLabel("Source"))
        self.sat_source = _combo(list(self._SAT_SOURCE_LABELS.keys()), "Auto", width=120)
        self.sat_source.setEnabled(False)
        f2.addWidget(self.sat_source)
        self.glm_switch = _switch("GLM Lightning", width=110)
        self.glm_switch.setToolTip(
            "Overlay GOES Geostationary Lightning Mapper flashes (age-colored). "
            "Available on the GOES sectors, and on the GOES storm floaters for the "
            "raw IR/WV/Dvorak/RGB products (any source) plus GeoColor when "
            "Source = FrostByte. RAMMB TC Real-Time frames and Himawari/Meteosat "
            "floaters can't carry GLM.")
        f2.addWidget(self.glm_switch)
        self.radar_switch = _switch("Radar", width=80)
        self.radar_switch.setToolTip(
            "Blend NOAA MRMS base reflectivity over the imagery (US GOES regions: "
            "CONUS, meso sectors, and the regional crops — Southeast, Florida, "
            "Texas, etc.). Time-matched per frame in animations.")
        f2.addWidget(self.radar_switch)
        f2.addStretch(1)

        # Row 2b: microwave-only controls. These used to ride along on row 2, which
        # already carried basin, storm, two buttons, source, GLM and radar -- once
        # the platform pin and the availability readout joined them the row ran past
        # the card and the readout, being last and unfixed, was the first thing to
        # clip. They also apply to exactly one bird, so the whole row hides itself
        # off the tcweb floater and costs the GOES sectors no vertical space.
        f2b = _hrow(v)
        self.sat_mw_row = f2b.parentWidget()
        self.sat_mw_row.setVisible(False)
        mwlab = _bold("Microwave"); mwlab.setFixedWidth(74); f2b.addWidget(mwlab)
        f2b.addWidget(QLabel("Platform"))
        # Platform pin. Several birds carry the same product at different times and
        # resolutions (AMSR2 89 GHz is far sharper than SSMIS 91 GHz), and the
        # freshest pass is not always the best one. Auto = whatever tcweb returns
        # newest; otherwise this becomes --mw-platform. tcweb floater only.
        self.sat_mw_platform = _combo(["Auto (freshest)"], width=240)
        self.sat_mw_platform.setToolTip(
            "Which satellite's pass to draw for the selected product. 'Auto' takes "
            "the newest. Pinning a platform lets you pick a sharper sensor (AMSR2 / "
            "GMI over SSMIS) or step back to an earlier, better-centered overpass.")
        f2b.addWidget(self.sat_mw_platform)
        # Freshness gate. Availability alone isn't enough: tcweb keeps a storm's
        # whole history, so a product whose last pass was 20 hours ago still reads
        # as "available" while showing structure the cyclone no longer has. On by
        # default; uncheck to reach back into the stale passes deliberately. Stands
        # down entirely for a sensor class with nothing current (_mw_quiet_classes)
        # -- hiding a quiet storm's only imagery would leave an empty menu.
        self.sat_mw_fresh = _switch("Fresh only", width=88)
        self.sat_mw_fresh.setChecked(True)
        self.sat_mw_fresh.setToolTip(
            "Hide products whose newest pass has aged out — microwave past 12 h, "
            "geostationary passthroughs past 3 h. Uncheck to reach older passes "
            "deliberately (reconstructing a past intensity change).\n\n"
            "If the storm has gone quiet and nothing is current, this stands down "
            "rather than emptying the menu: the old passes stay selectable, tagged "
            "'newest there is'.")
        f2b.addWidget(self.sat_mw_fresh)
        self.sat_mw_refresh_btn = _btn("⟳", lambda: self._refresh_mw_availability(force=True),
                                       width=30, kind="outline")
        self.sat_mw_refresh_btn.setToolTip(
            "Re-check which passes this storm has. The list also refreshes itself "
            "every few minutes, so ages stay honest.")
        f2b.addWidget(self.sat_mw_refresh_btn)
        # Microwave availability readout: a storm only carries the products its
        # overpasses happened to deliver, so the product menu is gated per storm
        # (see _refresh_mw_availability). Last on the row and free to grow, since
        # it's the one control here whose text length isn't known up front.
        self.sat_mw_status = QLabel(""); self.sat_mw_status.setObjectName("Muted")
        f2b.addWidget(self.sat_mw_status)
        f2b.addStretch(1)

        # Row 3: animation controls
        af = _hrow(v)
        lab = _bold("Animation"); lab.setFixedWidth(74); af.addWidget(lab)
        self.sat_animate_switch = _switch("Animate"); af.addWidget(self.sat_animate_switch)
        af.addWidget(QLabel("Frames"))
        self.sat_frames = _entry(width=52, text="12"); af.addWidget(self.sat_frames)
        af.addWidget(QLabel("FPS"))
        self.sat_fps = _entry(width=46, text="5"); af.addWidget(self.sat_fps)
        note = QLabel("(full-res loop + MP4 auto-saved)"); note.setObjectName("Muted")
        af.addWidget(note); af.addStretch(1)

        lay.addWidget(card)

        # Wire cascades AFTER widgets exist, then initialize.
        self.sat_bird.currentTextChanged.connect(lambda _t: self._on_sat_change())
        self.sat_sector.currentTextChanged.connect(lambda _t: self._on_sector_change())
        self.sat_basin.currentTextChanged.connect(lambda _t: self._on_basin_change())
        # Source (FrostByte/RAMMB) and product both gate whether a GOES floater can
        # carry GLM, so re-evaluate the toggle when either changes.
        self.sat_source.currentTextChanged.connect(lambda _t: self._sync_glm_enabled())
        self.sat_product.currentTextChanged.connect(lambda _t: self._sync_glm_enabled())
        # A new storm means a different set of microwave passes -> re-probe which
        # tcweb products actually exist and re-gate the menu. Debounced: the storm
        # box is editable, so typing "09W" would otherwise fire three probes.
        self._mw_probe_timer = QTimer(self)
        self._mw_probe_timer.setSingleShot(True)
        self._mw_probe_timer.timeout.connect(self._refresh_mw_availability)
        self.sat_storm.currentTextChanged.connect(
            lambda _t: self._mw_probe_timer.start(600))
        # Freshness decays while the window just sits there, so re-paint the age
        # tags once a minute and re-probe once the cache passes its TTL. Without
        # this a menu gated at 11.8h stays green and selectable hours later.
        self._mw_tick_timer = QTimer(self)
        self._mw_tick_timer.timeout.connect(self._mw_tick)
        self._mw_tick_timer.start(60_000)
        # Pinning a platform changes the usable frame depth, and the freshness
        # gate changes what's selectable at all -> re-paint on either.
        self.sat_mw_fresh.toggled.connect(lambda _c: self._apply_mw_availability())
        # Product change repopulates the platform list for that product.
        self.sat_product.currentTextChanged.connect(lambda _t: self._sync_mw_platforms())
        # ...and re-drapes the map panel, so the preview shows the channel you
        # picked rather than GeoColor under every choice. Sector changes carry
        # the product through _sync_sat_panel; this is the product-only path.
        self.sat_product.currentTextChanged.connect(lambda _t: self._sync_sat_panel())
        self.sat_bird.setCurrentText(self._DEFAULT_SAT_BIRD)
        self._on_sat_change()

    def _build_radar_card(self, lay):
        """Self-rendered radar: NOAA MRMS for the US/territories plus the
        RainViewer worldwide composite (both keyless). Mirrors the satellite
        card's animation setup: region + product, plus an Animate switch with
        Frames/FPS. World regions run radar_world.py (reflectivity only, no NWS
        warnings), everything else radar_mrms.py; a map-drawn custom box goes
        to whichever of the two can cover it."""
        card = QFrame(); card.setObjectName("Card")
        self.radar_card = card
        v = QVBoxLayout(card); v.setContentsMargins(10, 8, 10, 8)
        hdr = QLabel("Radar"); hdr.setObjectName("Header"); v.addWidget(hdr)

        # Row 1: continent → sublocation cascade / product / Generate
        r1 = _hrow(v)
        r1.addWidget(_bold("Region"))
        self.radar_continent = _combo(
            [name for name, _ in self.RADAR_CONTINENTS], "CONUS", width=104)
        self.radar_continent.setToolTip(
            "Pick the part of the world first, then the view in the next box. "
            "CONUS + N. America's AK/HI/PR/Guam render NOAA MRMS; everywhere "
            "else renders the RainViewer worldwide composite.")
        self.radar_continent.currentTextChanged.connect(
            self._on_radar_continent_changed)
        r1.addWidget(self.radar_continent)
        self.radar_region = _combo(width=168)
        self.radar_region.currentIndexChanged.connect(
            self._on_radar_region_changed)
        self.radar_region.setToolTip(
            "MRMS regions (CONUS sectors + AK/HI/PR/Guam) render NOAA MRMS; "
            "everything else renders the RainViewer worldwide composite "
            "(1000+ radars, 150+ countries — reflectivity only, ~10-min "
            "cadence). Every one of them is on the map below, which previews "
            "the selection live: Back steps out to the world. For smaller "
            "views, the ‘Sub-sectors’ dropdown splits a US sector into a "
            "2×2 / 3×3 / 4×4 grid — or SHIFT-drag your own box anywhere.")
        self._populate_radar_regions("CONUS")
        r1.addWidget(self.radar_region)
        r1.addWidget(QLabel("Product"))
        self.radar_product = _combo(
            ["Reflectivity", "QPE 1-hr", "QPE 24-hr", "QPE 72-hr"],
            "Reflectivity", width=150)
        r1.addWidget(self.radar_product)
        self.radar_wwa = _switch("Warnings", width=90)
        self.radar_wwa.setChecked(True)
        self.radar_wwa.setToolTip(
            "Overlay active NWS Watch/Warning/Advisory polygons (tornado, severe "
            "thunderstorm, flash flood, etc.) from api.weather.gov. On by default; "
            "self-filters to the region and adds a hazard legend.")
        r1.addWidget(self.radar_wwa)
        r1.addStretch(1)
        r1.addWidget(_btn("Generate", self.on_run_radar, width=90))

        # Row 2: animation controls (same layout as the satellite card)
        r2 = _hrow(v)
        albl = _bold("Animation"); albl.setFixedWidth(74); r2.addWidget(albl)
        self.radar_animate = _switch("Animate"); r2.addWidget(self.radar_animate)
        r2.addWidget(QLabel("Frames"))
        self.radar_frames = _entry(width=52, text="12"); r2.addWidget(self.radar_frames)
        r2.addWidget(QLabel("FPS"))
        self.radar_fps = _entry(width=46, text="5"); r2.addWidget(self.radar_fps)
        self.radar_note = QLabel("(MRMS · ~2-min cadence · full-res loop + MP4 auto-saved)")
        self.radar_note.setObjectName("Muted")
        r2.addWidget(self.radar_note); r2.addStretch(1)

        lay.addWidget(card)

    # Worldwide-composite region keys — MUST stay in sync with
    # radar_world.WORLD_REGIONS (hardcoded here so the GUI never imports the
    # render stack, same pattern as the product alias maps).
    WORLD_RADAR_REGIONS = (
        "world", "europe", "uk", "centeuro", "iberia", "italy", "balkans",
        "nordics", "japan", "okinawa", "korea", "taiwan",
        "china", "nechina", "nchina", "echina", "schina", "swchina",
        "sea", "india", "mideast",
        "australia", "seaus", "nz", "canada", "mexico", "samerica", "safrica")

    # Continent → sublocation catalog for the two-stage radar picker. Each
    # entry is (key, display label); keys are radar_mrms.REGIONS /
    # radar_world.WORLD_REGIONS names, so routing (MRMS vs RainViewer) stays
    # purely key-based via WORLD_RADAR_REGIONS above. CONUS gets its own
    # top-level slot; AK/HI/PR ride with N. America, Guam with Oceania.
    RADAR_CONTINENTS = (
        ("CONUS", (
            ("conus",   "CONUS (full US)"),
            ("chase",   "Chase Alley (C Plains)"),
            ("nw",      "Northwest"),
            ("sw",      "Southwest"),
            ("gb",      "Great Basin"),
            ("nplains", "Northern Plains"),
            ("cplains", "Central Plains"),
            ("splains", "Southern Plains"),
            ("mw",      "Midwest"),
            ("gl",      "Great Lakes"),
            ("ne",      "Northeast"),
            ("ec",      "East Coast"),
            ("se",      "Southeast"),
            ("north_ga_al", "North GA + North AL"))),
        ("N. America", (
            ("alaska",  "Alaska"),
            # Alaska sub-sectors: the full-state box spans 43 deg, so a real
            # echo cluster is a few pixels on it. These frame the areas the
            # state's WSR-88Ds actually cover.
            ("ak_southcentral", "Alaska - Southcentral (Anchorage)"),
            ("ak_interior",     "Alaska - Interior (Fairbanks)"),
            ("ak_southeast",    "Alaska - Southeast (Juneau/Sitka)"),
            ("ak_southwest",    "Alaska - Southwest (Bethel/King Salmon)"),
            ("ak_west",         "Alaska - West (Nome)"),
            ("hawaii",  "Hawaii"),
            ("pr",      "Puerto Rico + USVI"),
            ("canada",  "Canada"),
            ("mexico",  "Mexico"))),
        ("S. America", (
            ("samerica", "South America"),)),
        ("Europe", (
            ("europe",   "Europe (full)"),
            ("uk",       "UK & Ireland"),
            ("centeuro", "Central Europe"),
            ("iberia",   "Iberia"),
            ("italy",    "Italy"),
            ("balkans",  "Balkans & Greece"),
            ("nordics",  "Nordics & Baltics"))),
        ("Africa", (
            ("safrica",  "Southern Africa"),)),
        ("Asia", (
            ("china",    "China (full)"),
            ("nechina",  "Northeast China"),
            ("nchina",   "North China"),
            ("echina",   "East China"),
            ("schina",   "South China"),
            ("swchina",  "Southwest China"),
            ("japan",    "Japan"),
            ("okinawa",  "Okinawa & Ryukyus"),
            ("korea",    "Korean Peninsula"),
            ("taiwan",   "Taiwan"),
            ("sea",      "SE Asia"),
            ("india",    "India"),
            ("mideast",  "Middle East"))),
        ("Oceania", (
            ("australia", "Australia"),
            ("seaus",     "SE Australia"),
            ("nz",        "New Zealand"),
            ("guam",      "Guam + Marianas"))),
        ("World", (
            ("world", "Global Composite"),)),
    )

    def _populate_radar_regions(self, continent, select=None):
        """Fill the sublocation combo for `continent`, landing on `select`'s
        key (its first entry by default). Display labels are friendly names;
        the real region key rides in itemData. The map-picked custom box
        re-appears under the group that matches its renderer — CONUS for an
        MRMS box, World for a RainViewer one."""
        entries = dict(self.RADAR_CONTINENTS).get(
            continent, self.RADAR_CONTINENTS[0][1])
        self.radar_region.blockSignals(True)
        self.radar_region.clear()
        for key, label in entries:
            self.radar_region.addItem(label, key)
        if continent == getattr(self, "_radar_custom_continent", "CONUS") \
                and getattr(self, "_radar_custom", None):
            self.radar_region.addItem(self._RADAR_CUSTOM_ITEM,
                                      self._RADAR_CUSTOM_ITEM)
        self.radar_region.setCurrentIndex(
            max(0, self.radar_region.findData(select)) if select else 0)
        self.radar_region.blockSignals(False)
        self._on_radar_region_changed()

    def _radar_region_key(self):
        """The selected region's real key (itemData; text as a fallback)."""
        return self.radar_region.currentData() or self.radar_region.currentText()

    def _radar_is_world(self, key):
        """True when `key` renders through radar_world.py rather than MRMS —
        the named worldwide regions, plus a custom box the map drew outside the
        MRMS mosaics."""
        if key == self._RADAR_CUSTOM_ITEM:
            return bool(getattr(self, "_radar_custom_world", False))
        return key in self.WORLD_RADAR_REGIONS

    def _set_radar_region(self, key):
        """Select `key` in the cascade: flip the continent combo to the group
        holding it, then repopulate the sublocation combo straight onto it.

        In one step, not two: letting the repopulate land on the group's first
        region and correcting it afterwards makes that first region a real
        selection for an instant, which the map panel follows — out to whatever
        level draws it, refetching a mosaic on the way that nobody asked for."""
        for continent, entries in self.RADAR_CONTINENTS:
            if any(k == key for k, _ in entries):
                self.radar_continent.blockSignals(True)
                self.radar_continent.setCurrentText(continent)
                self.radar_continent.blockSignals(False)
                self._populate_radar_regions(continent, select=key)
                return

    def _on_radar_continent_changed(self, continent):
        self._populate_radar_regions(continent)

    def _on_radar_region_changed(self, *_):
        """Gate the MRMS-only controls when a worldwide-composite region is
        selected: RainViewer has no QPE product and NWS warnings are US-only.
        The note swaps to the composite's cadence/limits so Frames=12 makes
        sense (RainViewer keeps 13 past frames ≈ 2 h)."""
        if not getattr(self, "radar_note", None):
            return   # card still under construction (initial populate)
        world = self._radar_is_world(self._radar_region_key())
        self.radar_product.setEnabled(not world)
        if getattr(self, "radar_wwa", None):
            self.radar_wwa.setEnabled(not world)
        self.radar_note.setText(
            "(RainViewer · 10-min cadence · max 13 frames ≈ 2 h · MP4 auto-saved)"
            if world else
            "(MRMS · ~2-min cadence · full-res loop + MP4 auto-saved)")
        # Mirror the selection into the embedded map panel's live preview
        # (guarded: the card is built before the panel exists).
        self._sync_radar_panel()

    def _sat_info(self):
        return self.SATELLITES.get(self.sat_bird.currentText(),
                                   next(iter(self.SATELLITES.values())))

    def _current_region(self):
        info = self._sat_info()
        return info["sectors"].get(self.sat_sector.currentText(),
                                   next(iter(info["sectors"].values())))

    def _current_product_code(self):
        """The Product combo's code — the part before the ' - ' label. Combo
        entries get retitled behind our back (pass times, availability), so the
        code is always re-read rather than remembered.

        Code 2 is overloaded: on the geographic sectors it is the 0.64µm red
        visible band, but every floater menu leads with '2 - GeoColor' (the
        pre-rendered SLIDER engine). Normalized here so the map panel isn't
        left guessing which one a bare '2' meant."""
        code = self.sat_product.currentText().split(" - ")[0].strip()
        if code == "2" and self._current_region() in self.geo_floater_regions:
            return "geocolor"
        return code

    def _on_sat_change(self):
        info = self._sat_info()
        self.sat_pos_label.setText(f"⌖ {info['pos']}  geostationary")
        sectors = list(info["sectors"].keys())
        self.sat_sector.blockSignals(True)
        self.sat_sector.clear()
        self.sat_sector.addItems(sectors)
        self.sat_sector.setCurrentText(sectors[0])
        self.sat_sector.blockSignals(False)
        self._on_sector_change()

    def _on_sector_change(self):
        self.update_sat_products(self._current_region())
        # Mirror the selection into the embedded map panel's live preview
        # (guarded: the card is built before the panel exists).
        self._sync_sat_panel()

    def update_sat_products(self, selected_region):
        products = self.sat_product_codes.get(selected_region,
                                               {"2": "Visible", "9": "Water Vapor", "14": "Infrared"})
        display_values = [f"{code} - {desc}" for code, desc in products.items()]
        self.sat_product.blockSignals(True)
        self.sat_product.clear()
        self.sat_product.addItems(display_values)
        if selected_region in self.geo_floater_regions:
            # Floaters lead with GeoColor (the "2 - GeoColor" entry).
            default = next((val for val in display_values if "GeoColor" in val),
                           display_values[0])
        else:
            default = next((val for val in display_values
                            if val.startswith("14") or val.startswith("geocolor")),
                           display_values[0])
        self.sat_product.setCurrentText(default)
        self.sat_product.blockSignals(False)

        self._sync_glm_enabled(selected_region)

        is_floater = selected_region in (
            "himawari_floater", "himawari_raw_floater", "tcweb_floater",
            "goes_east_floater", "goes_west_floater",
            "meteosat_0_floater", "meteosat_iodc_floater")
        is_geo_floater = selected_region in (
            "himawari_floater", "himawari_raw_floater",
            "goes_east_floater", "goes_west_floater",
            "meteosat_0_floater", "meteosat_iodc_floater")
        self.sat_basin.setEnabled(is_floater)
        self.sat_storm.setEnabled(is_floater)
        self.sat_storm_btn.setEnabled(is_floater)
        self.sat_overpass_btn.setEnabled(is_floater)
        self.sat_source.setEnabled(is_geo_floater)   # RAMMB/SLIDER source; unused by tcweb
        # Platform pin / freshness gate / re-probe only mean anything on the
        # microwave floater, so their whole row appears and vanishes with it.
        self.sat_mw_row.setVisible(selected_region == "tcweb_floater")
        # Offer only the basins this floater's satellite can actually see, and
        # default to its home ocean (Atlantic for East, E-Pac for West, W-Pac for
        # the Himawari raw floater). Global floaters keep the full basin list.
        if is_floater:
            self._sync_floater_basins(selected_region)
        cur = self.sat_storm.currentText().strip()
        if is_floater:
            if not cur or cur in self._STORM_PLACEHOLDERS:
                self.sat_storm.setCurrentText(self._STORM_HINT)
        elif cur in self._STORM_PLACEHOLDERS:
            self.sat_storm.setCurrentText("")
        # The menu was just rebuilt from scratch, so re-apply the per-storm
        # microwave gating (and kick off a probe if we've never seen this storm).
        self._refresh_mw_availability()

    # ------------------------------------------------------------------
    # Passive-microwave product gating (NRL tcweb)
    # ------------------------------------------------------------------
    # tcweb serves whatever the polar orbiters happened to deliver for THAT
    # storm: an ATMS-only system has no 37 GHz ring, a storm no ASCAT swath has
    # crossed has no 'windspeed', and an invest may only have a handful of GEO
    # passthroughs. Offering the full 47-product menu regardless means most
    # picks fail at render time with "no pass for storm". So we probe
    # /products/summary via `sat.py --mw-availability` and gray out everything
    # the selected cyclone can't actually draw.
    #
    # Existence is only half the gate, though. tcweb keeps a storm's whole
    # history, so "available" includes a 91 GHz pass from 20 hours and two
    # intensity changes ago -- imagery that will render happily and describe a
    # cyclone that no longer exists. So each product is also classed by the age
    # of its newest pass, and the stale ones are held behind the "Fresh only"
    # switch instead of sitting in the menu looking identical to a live pass.
    #
    # That gate is RELATIVE, though, not a wall clock. Holding a pass back only
    # helps if a fresher one is reachable; when a cyclone goes quiet and every
    # pass it has is old, hiding them all leaves an empty menu and no imagery at
    # all. So the gate stands down for any sensor class with nothing current --
    # the age tag and the red tint still tell the truth about the clock.

    # Age thresholds in hours: (aging, stale). What counts as "old" depends on
    # how often the sensor can revisit, so this is keyed on the SENSOR of the
    # newest pass, not the product name. ABI/AHI stare continuously and deliver
    # every ~10 min, so an hour-old geostationary frame already means the feed
    # stopped following this storm. A polar orbiter manages a couple of passes a
    # day, so 6 h is merely aging and 12 h is where it stops describing the storm
    # as it is now. (Product name is the wrong discriminator here: 'Infrared' and
    # 'Visible' arrive from BOTH goes-18/abi every 10 min and NOAA-20/viirs twice
    # a day, and 'Night-Vis'/'TrueColor' are VIIRS-only -- judging those on the
    # geostationary budget would mark them permanently stale, since VIIRS can
    # never beat 3 hours.)
    #
    # These thresholds always CLASSIFY -- the age tag and the red/amber tint are
    # absolute, and honest about the clock. They only GATE when the storm has
    # something current to gate in favour of; see _mw_quiet_classes.
    _MW_AGE_LIMITS_POLAR = (6.0, 12.0)
    _MW_AGE_LIMITS_GEO = (1.0, 3.0)
    _MW_GEO_SENSORS = frozenset({"abi", "ahi", "seviri", "ami", "agri", "imager"})
    _MW_AVAIL_TTL = 300.0      # seconds before a cached probe is re-run

    def _mw_tick(self):
        """Once-a-minute upkeep for the microwave menu: re-paint the age tags so
        they keep counting up (a product sitting at 11.8h must not still read
        green half an hour later), and re-probe once the cache outlives its TTL.
        Retries on a failed probe too -- _mw_avail is None then, and without a
        retry the menu would stay ungated until the user touched it. A no-op off
        the tcweb floater, so it costs nothing on the GOES sectors."""
        if self._current_region() != "tcweb_floater":
            return
        if (self._selected_storm_arg()
                and time.monotonic() - self._mw_avail_at > self._MW_AVAIL_TTL):
            self._refresh_mw_availability(force=True)
        else:
            self._apply_mw_availability()

    def _refresh_mw_availability(self, force=False):
        """Re-gate the microwave product menu for the currently selected storm,
        probing tcweb in a worker thread if this storm isn't cached yet (or the
        cache has gone stale). Cheap and idempotent: a no-op off the tcweb
        floater, and the cached map is re-applied without a network round-trip
        when only the menu was rebuilt. `force` re-probes regardless of cache."""
        if self._current_region() != "tcweb_floater":
            self._apply_mw_availability()      # un-gate any other menu
            return
        storm = self._selected_storm_arg()
        if not storm:                          # nothing picked -> everything open
            self._mw_avail, self._mw_avail_storm = None, None
            self._mw_avail_at = 0.0
            self._apply_mw_availability()
            return
        fresh_cache = (storm == self._mw_avail_storm
                       and self._mw_avail is not None
                       and time.monotonic() - self._mw_avail_at <= self._MW_AVAIL_TTL)
        if fresh_cache and not force:          # already probed this storm, recently
            self._apply_mw_availability()
            return

        # Re-probing the SAME storm keeps the existing map on screen: dropping it
        # would un-gate the whole menu for the second or two the probe takes, and
        # the every-5-minute refresh would flash every stale product back to
        # selectable. A different storm has no valid map, so that one clears.
        if storm != self._mw_avail_storm:
            self._mw_avail = None
        self._mw_avail_storm = storm
        self._mw_avail_seq += 1
        seq = self._mw_avail_seq
        basin = self._selected_basin()
        self._apply_mw_availability(probing=True)

        script = SCRIPT_FILES.get("sat")
        if not (script and os.path.exists(script)):
            return

        def _work():
            avail, descs = {}, {}
            try:
                out = subprocess.run(
                    [sys.executable, script, "--mw-availability",
                     "--storm", storm, "--basin", basin],
                    capture_output=True, text=True, timeout=90)
                for ln in (out.stdout or "").splitlines():
                    if ln.startswith("MWDESC "):
                        parts = ln[7:].split("|")
                        if len(parts) >= 3 and parts[2].strip():
                            descs[parts[0]] = parts[2].strip()
                        continue
                    if not ln.startswith("MWPROD "):
                        continue
                    parts = ln[7:].split("|")
                    if len(parts) < 5:
                        continue
                    prod, plat, sens, count, latest = parts[:5]
                    try:
                        n = int(count)
                    except ValueError:
                        n = 0
                    # Keep every platform as its own row. Frame counts are NOT
                    # pooled: an animation walks one platform's records by
                    # offset, so three F17 frames plus two GMI frames is a
                    # 3-frame loop, not a 5-frame one. Rows arrive newest-first,
                    # so the first per product is the freshest platform.
                    entry = avail.setdefault(prod, {"platforms": []})
                    entry["platforms"].append(
                        {"platform": plat, "sensor": sens, "count": n, "latest": latest})
                for entry in avail.values():
                    top = entry["platforms"][0]
                    entry.update(platform=top["platform"], sensor=top["sensor"],
                                 count=top["count"], latest=top["latest"])
            except Exception as e:
                print(f"tcweb availability probe failed: {e}", file=sys.stderr)
                avail = None                    # unknown -> leave the menu open

            def _apply():
                if seq != self._mw_avail_seq:   # a newer probe already won
                    return
                # Stamp either way, so a failing probe retries once per TTL
                # instead of on every one-minute tick.
                self._mw_avail_at = time.monotonic()
                if descs:
                    self._mw_desc = descs
                # A hiccup on REFRESH keeps the map we already had -- throwing a
                # good map away over one failed round-trip would un-gate the menu
                # and undo the whole point. Only a first probe falls open.
                if not (avail is None and self._mw_avail is not None):
                    self._mw_avail = avail
                self._apply_mw_availability()
            self.sig_invoke.emit(_apply)

        threading.Thread(target=_work, daemon=True).start()

    def _apply_mw_availability(self, probing=False):
        """Paint the current availability map onto the product combo.

        Three states per product, not two: products with no pass at all go
        disabled + faint; products whose newest pass has aged past the stale
        threshold go disabled too while "Fresh only" is on, tagged 'STALE' with
        their age so it's clear they exist and why they're locked; everything
        current stays selectable, labelled with pass age, platform and usable
        frame depth, and tinted normal when fresh or amber once aging. The stale
        gate is relative: in a sensor class where even the freshest pass has aged
        out, the storm has gone quiet and those products stay selectable (tagged
        'newest there is') rather than the menu emptying itself.

        With NO storm picked the whole microwave menu is disabled, because the
        tcweb floater renders per-cyclone: without --storm not one of these 47
        products can produce an image, so none of them should look selectable.
        Falls fully open only when a storm IS picked but its availability is
        genuinely unknown (probe in flight or failed) -- a network hiccup must
        never stand between you and an image."""
        region = self._current_region()
        model = self.sat_product.model()
        is_mw = region == "tcweb_floater"
        products = self.sat_product_codes.get(region, {})
        gate = self._mw_avail if is_mw else None
        fresh_only = self.sat_mw_fresh.isChecked()
        # Nothing is renderable off a storm, so "no storm" is a harder gate than
        # "unknown availability" -- it disables rather than falls open.
        needs_storm = is_mw and not self._selected_storm_arg()
        # Classes with nothing current: 'Fresh only' stands down for these rather
        # than hiding a storm's only imagery (see _mw_quiet_classes).
        quiet_classes = self._mw_quiet_classes() if gate else set()

        n_stale = 0
        n_blocked = 0
        first_ok = None
        for i in range(self.sat_product.count()):
            item = model.item(i) if hasattr(model, "item") else None
            code = self.sat_product.itemText(i).split(" - ")[0].strip()
            if needs_storm:
                self.sat_product.setItemText(i, f"{code} - {products.get(code, '')}")
                if item is not None:
                    item.setEnabled(False)
                    item.setForeground(QColor(C("text_faint")))
                    desc = self._mw_desc.get(code, "")
                    item.setToolTip(
                        (f"{desc}\n\n" if desc else "") +
                        "Pick a storm first — microwave imagery is fetched per "
                        "cyclone, so no product can render until one is selected.")
                continue
            if gate is None:
                # Nothing to gate on. Strip any suffix a previous storm left
                # behind (tcweb only -- other menus are never rewritten).
                if is_mw:
                    self.sat_product.setItemText(i, f"{code} - {products.get(code, '')}")
                if item is not None:
                    item.setEnabled(True)
                    item.setForeground(QColor(C("text")))
                    item.setToolTip(self._mw_desc.get(code, "") if is_mw else "")
                continue
            base = f"{code} - {products.get(code, '')}"
            row = gate.get(code)
            desc = self._mw_desc.get(code, "")

            if row is None:
                self.sat_product.setItemText(i, f"{base}   [no pass]")
                if item is not None:
                    item.setEnabled(False)
                    item.setForeground(QColor(C("text_faint")))
                    item.setToolTip(
                        (f"{desc}\n\n" if desc else "") +
                        "No pass carrying this product for the selected storm — "
                        "check '⧗ Next passes' for when one is due.")
                continue

            cls = self._mw_row_class(row)
            stale = cls == "stale"
            n_stale += stale
            quiet = stale and self._mw_sensor_class(row.get("sensor")) in quiet_classes
            ok = not (stale and fresh_only and not quiet)
            n_blocked += not ok
            if ok and first_ok is None:
                first_ok = i
            n_plat = len(row.get("platforms") or [row])
            plat_tag = f"{row['platform']}+{n_plat - 1}" if n_plat > 1 else row["platform"]
            self.sat_product.setItemText(
                i, f"{base}   [{self._mw_age_str(row['latest'])} · {plat_tag}"
                   f"{' · STALE' if stale else ''}"
                   f"{' · newest there is' if quiet else ''}]")
            if item is not None:
                item.setEnabled(ok)
                item.setForeground(QColor(
                    C("text_faint") if not ok
                    else C("text") if cls == "fresh"
                    else C("warning") if cls == "aging"
                    else C("danger")))
                item.setToolTip(
                    (f"{desc}\n\n" if desc else "") +
                    f"Newest: {row['platform']}/{row['sensor']} at {row['latest']} UTC "
                    f"({self._mw_age_str(row['latest'])} old), "
                    f"{row['count']} frame(s) deep.\n"
                    + (f"Also on: "
                       + ", ".join(f"{p['platform']} ({self._mw_age_str(p['latest'])})"
                                   for p in (row.get('platforms') or [])[1:5])
                       + "\n" if n_plat > 1 else "")
                    + ("" if not stale else
                       "Old enough that the structure may have moved on, but it's "
                       "the newest this storm has — 'Fresh only' stands down when "
                       "there's nothing current to prefer."
                       if quiet else
                       "This pass is too old to describe the storm's current "
                       "structure — uncheck 'Fresh only' to use it anyway."))

        # Status readout + don't leave a dead product selected.
        self.sat_mw_row.setVisible(is_mw)
        if not is_mw:
            return
        # A platform pin and a freshness gate are both meaningless with no storm.
        self.sat_mw_fresh.setEnabled(not needs_storm)
        self.sat_mw_refresh_btn.setEnabled(not needs_storm)
        if needs_storm:
            self.sat_mw_status.setText("↑ pick a storm — no product can render yet")
            self.sat_mw_status.setToolTip(
                "Microwave imagery is fetched per cyclone, so the whole product "
                "menu stays disabled until a storm is selected. Type a designation "
                "(09W, 05L, 01E) or hit '⟳ Storms'. Once one is picked, products "
                "with no pass are grayed out and passes too old to be "
                "representative are held behind 'Fresh only'.")
            self._sync_mw_platforms()      # collapses the pin back to 'Auto'
            return
        if probing:
            self.sat_mw_status.setText("checking passes…")
            self.sat_mw_status.setToolTip("")
        elif gate is None:
            # Storm IS picked but the probe couldn't tell us anything -- say so
            # rather than telling someone to pick a storm they've already picked.
            self.sat_mw_status.setText("availability unknown — menu open")
            self.sat_mw_status.setToolTip(
                "Couldn't reach the NRL tcweb archive to check which passes this "
                "storm has, so nothing is filtered and every product is "
                "selectable. Hit ⟳ to try again.")
        else:
            n_live = sum(1 for c in products
                         if c in gate and self._mw_row_class(gate[c]) != "stale")
            if not gate:
                # Storm resolved but tcweb has nothing for it -- usually a freshly
                # numbered invest that no orbiter has crossed yet.
                self.sat_mw_status.setText("no imagery for this storm yet")
            else:
                bits = [f"{n_live}/{len(products)} current"]
                if n_blocked:
                    bits.append(f"{n_blocked} hidden")
                # Stale but kept: this storm has nothing newer in that sensor
                # class, so locking them away would have left you with nothing.
                if n_stale > n_blocked:
                    # Only claim the quiet stand-down kept them if the gate was
                    # actually on -- with 'Fresh only' off they're simply not gated.
                    bits.append(f"{n_stale - n_blocked} old"
                                + (" · kept, nothing newer" if fresh_only else ""))
                self.sat_mw_status.setText(" · ".join(bits))
            self.sat_mw_status.setToolTip(
                "Grayed-out products have no pass for this storm in the NRL tcweb "
                "archive; red 'STALE' ones have a pass, but one too old to reflect "
                "the current structure (microwave >12 h, geostationary >3 h).\n\n"
                "'Fresh only' hides those — unless the storm has gone quiet and "
                "they're the newest it has, in which case they stay selectable and "
                "read 'newest there is' rather than leaving you an empty menu.\n\n"
                "Hit '⧗ Next passes' for when the next overpass is due.")
            self._bump_dead_mw_selection(gate, fresh_only, first_ok, quiet_classes)
        self._sync_mw_platforms()

    def _bump_dead_mw_selection(self, gate, fresh_only, first_ok, quiet=()):
        """Move off a product this storm can't draw. Prefers the money products
        (eyewall / RI ring), then any current pass, and only then -- if the storm
        has nothing current at all -- the freshest stale pass, so the picker is
        never left sitting on a selection that would fail at render time."""
        def _live(code):
            row = gate.get(code)
            if row is None:
                return False
            if not fresh_only:
                return True
            # Mirror the menu's own gate: a stale pass in a quiet sensor class was
            # left selectable, so it counts as reachable here too.
            return (self._mw_row_class(row) != "stale"
                    or self._mw_sensor_class(row.get("sensor")) in quiet)

        cur = self.sat_product.currentText().split(" - ")[0].strip()
        if _live(cur):
            return
        pick = next((c for c in ("color89", "color37", "89pct", "37V", "color91")
                     if _live(c)), None)
        idx = (self.sat_product.findText(f"{pick} - ", Qt.MatchFlag.MatchStartsWith)
               if pick else -1)
        if idx < 0:
            idx = first_ok if first_ok is not None else -1
        if idx < 0 and gate:
            # Everything this storm has is stale. Land on the freshest of them
            # rather than leaving a '[no pass]' product selected -- with 'Fresh
            # only' still on, Generate will explain the block.
            newest = max(gate, key=lambda c: gate[c]["latest"] or "")
            idx = self.sat_product.findText(f"{newest} - ",
                                            Qt.MatchFlag.MatchStartsWith)
        if idx >= 0:
            self.sat_product.setCurrentIndex(idx)

    def _sync_mw_platforms(self):
        """Repopulate the platform pin for the selected product: 'Auto' plus one
        entry per bird that carries it, newest first, each showing sensor, pass age
        and frame depth. Keeps the current pin if that bird still has the product,
        otherwise falls back to Auto (a pin from the last product is meaningless)."""
        if self._current_region() != "tcweb_floater":
            return
        code = self.sat_product.currentText().split(" - ")[0].strip()
        row = (self._mw_avail or {}).get(code)
        rows = (row or {}).get("platforms") or []
        prev = self._selected_mw_platform()
        labels = ["Auto (freshest)"]
        self._mw_platform_map = {}
        for p in rows:
            # Tag each bird's own age class: 'Auto' hides the fact that the
            # second entry down may be a day old, and pinning it is a deliberate
            # choice that deserves to be labelled as such.
            cls = self._mw_row_class(p)
            label = (f"{p['platform']} / {p['sensor']} · "
                     f"{self._mw_age_str(p['latest'])} · {p['count']}f"
                     + ("  ⚠ stale" if cls == "stale" else ""))
            self._mw_platform_map[label] = p["platform"]
            labels.append(label)
        self.sat_mw_platform.blockSignals(True)
        self.sat_mw_platform.clear()
        self.sat_mw_platform.addItems(labels)
        keep = next((lab for lab, plat in self._mw_platform_map.items()
                     if plat == prev), None)
        self.sat_mw_platform.setCurrentText(keep or labels[0])
        self.sat_mw_platform.blockSignals(False)
        self.sat_mw_platform.setEnabled(len(labels) > 1)

    def _selected_mw_platform(self):
        """The pinned tcweb platform, or None for Auto."""
        return getattr(self, "_mw_platform_map", {}).get(
            self.sat_mw_platform.currentText())

    def _selected_mw_row(self, code=None):
        """Availability row for `code` (default: the selected product) narrowed to
        the pinned platform, or the freshest row when Auto / when the pin names a
        bird that doesn't carry this product. None if unknown or absent.

        `code` is explicit rather than always read off the combo so callers can
        ask about a specific product without silently getting the pin belonging
        to whatever happens to be selected."""
        if code is None:
            code = self.sat_product.currentText().split(" - ")[0].strip()
        row = (self._mw_avail or {}).get(code)
        if row is None:
            return None
        plat = self._selected_mw_platform()
        if not plat:
            return row
        return next((p for p in row.get("platforms") or []
                     if p["platform"] == plat), row)

    @classmethod
    def _mw_sensor_class(cls, sensor):
        """'geo' for a continuously staring imager, 'polar' for everything else --
        including an unrecognised sensor, which gets the forgiving budget."""
        return ("geo" if str(sensor or "").strip().lower() in cls._MW_GEO_SENSORS
                else "polar")

    @classmethod
    def _mw_class_age(cls, klass, mins):
        """'fresh' / 'aging' / 'stale' for a pass `mins` old in sensor class
        `klass`. Unparseable ages count as fresh -- a bad timestamp shouldn't lock
        a product out."""
        if mins is None:
            return "fresh"
        aging, stale = (cls._MW_AGE_LIMITS_GEO if klass == "geo"
                        else cls._MW_AGE_LIMITS_POLAR)
        hours = mins / 60.0
        if hours > stale:
            return "stale"
        return "aging" if hours > aging else "fresh"

    def _mw_age_class(self, sensor, mins):
        """'fresh' / 'aging' / 'stale' for a pass `mins` old from `sensor`, whose
        class picks the threshold pair (geostationary stares, polar orbiters
        revisit)."""
        return self._mw_class_age(self._mw_sensor_class(sensor), mins)

    def _mw_row_class(self, row):
        """Age class of an availability row (or of its freshest platform)."""
        if not row:
            return "fresh"
        return self._mw_age_class(row.get("sensor"), self._mw_age_min(row.get("latest")))

    def _mw_quiet_classes(self):
        """The sensor classes in which this storm has nothing current at all.

        'Fresh only' exists to stop an old pass being mistaken for a live one,
        and that is only a hazard when a live one is actually within reach. If
        every polar pass a cyclone has is 17 h old, then 17 h IS the state of
        knowledge: hiding all of it empties the menu and tells the user nothing
        a label couldn't. So a class whose own freshest pass is already stale is
        declared QUIET, and the gate stands down for it -- the products stay
        selectable, still tagged with their real age and tinted red.

        Judged per class because the two revisit budgets are an order apart: a
        geostationary passthrough refreshing every 10 min must not make a polar
        orbiter's 20-hour gap look reachable, nor the reverse.
        """
        best = {}
        for row in (self._mw_avail or {}).values():
            for p in (row.get("platforms") or [row]):
                mins = self._mw_age_min(p.get("latest"))
                if mins is None:
                    continue
                k = self._mw_sensor_class(p.get("sensor"))
                if k not in best or mins < best[k]:
                    best[k] = mins
        return {k for k, mins in best.items()
                if self._mw_class_age(k, mins) == "stale"}

    @staticmethod
    def _mw_age_min(latest):
        """'2026-07-25 09:28:59' -> age in minutes, or None if unparseable.
        Clamped at 0 so a clock skew of a few seconds never reads as negative."""
        if not latest:
            return None
        txt = str(latest).split(".")[0].strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                t = datetime.strptime(txt, fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
        else:
            return None
        return max(0.0, (datetime.now(timezone.utc) - t).total_seconds() / 60.0)

    @classmethod
    def _mw_age_str(cls, latest):
        """'2026-07-25 09:28:59' -> '1.4h' / '22m' age tag, or '?' if unparseable."""
        mins = cls._mw_age_min(latest)
        if mins is None:
            return "?"
        if mins < 1:
            return "new"
        return f"{mins:.0f}m" if mins < 90 else f"{mins / 60:.1f}h"

    def _check_mw_selection(self, code):
        """Gate a microwave Generate on what the selected product actually has.
        Returns True to proceed. Refuses outright when this storm has no pass for
        the product (that render can only fail), and asks first when the newest
        pass is too old to represent the storm as it is now -- an 18-hour-old
        89 GHz image is a real, useful picture of a cyclone that no longer looks
        like that, so it's a confirm rather than a block. Silent when availability
        is unknown: a failed probe must never stand between you and an image."""
        gate = self._mw_avail
        if gate is None:
            return True
        row = gate.get(code)
        if row is None:
            live = sorted(c for c in gate if self._mw_row_class(gate[c]) != "stale")
            self._info(
                "No pass for that product",
                f"The NRL tcweb archive has no '{code}' imagery for this storm, so "
                f"there's nothing to render.\n\n"
                + (f"What it does have right now: {', '.join(live[:16])}"
                   f"{'…' if len(live) > 16 else ''}\n\n" if live else
                   "It currently has no fresh products at all.\n\n")
                + "'⧗ Next passes' shows when the next overpass is due.")
            return False
        # Judge the pass we'd actually FETCH, which is the pinned platform's when
        # one is pinned -- pinning F18 while F17 is freshest means a much older
        # frame than the menu's headline age suggests.
        row = self._selected_mw_row(code) or row
        if self._mw_row_class(row) != "stale":
            return True
        # Only worth asking when a fresher pass was actually within reach. If the
        # whole sensor class has gone quiet this IS the newest imagery of the storm
        # in existence, the menu already tags it 'STALE · newest there is' in red,
        # and a dialog on every Generate would just be a keystroke tax.
        if self._mw_sensor_class(row.get("sensor")) in self._mw_quiet_classes():
            return True
        return QMessageBox.question(
            self, "Use a stale pass?",
            f"The '{code}' pass this would fetch is "
            f"{self._mw_age_str(row['latest'])} old "
            f"({row['platform']}/{row['sensor']} at {row['latest']} UTC).\n\n"
            f"It will render, but it shows the storm as it was, not as it is — "
            f"convective structure and intensity may have changed since.\n\n"
            f"Render it anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def _sync_glm_enabled(self, region=None):
        """Enable the GLM Lightning toggle only where flashes can actually render.
        Full GOES sectors carry GLM on any band (plot_goes overlays it). On the GOES
        storm floaters it's available on every band EXCEPT the RAMMB TC Real-Time
        frame, which is a flat pre-rendered passthrough: the raw IR/WV/Dvorak/RGB
        products float through plot_goes (ABI full-disk crop) and take GLM on any
        source, while the GeoColor product only carries it on the FrostByte SLIDER
        engine (source = FrostByte). Himawari/Meteosat have no GLM instrument at
        all, so their floaters never qualify. Called on region/source/product change."""
        if region is None:
            region = self._current_region()
        ok = region in self.glm_capable_regions
        if not ok and region in self._GOES_FLOATER_REGIONS:
            prod = self.sat_product.currentText().split(" - ")[0].strip()
            # GeoColor (2) rides the RAMMB/SLIDER engine -> needs FrostByte (SLIDER)
            # so it isn't the flat RAMMB frame; the raw bands ignore the source.
            ok = True if prod != "2" else (self._selected_source() == "slider")
        if not ok:
            self.glm_switch.setChecked(False)
        self.glm_switch.setEnabled(ok)

    def on_next_passes(self):
        """Show predicted microwave satellite overpasses for the selected storm.
        Runs sat.py --overpass (pyephem TLE predictor) synchronously and drops the
        table into a dialog. A quick action (a few seconds), so no worker thread."""
        sid = self._selected_storm_arg()
        if not sid:
            self._info("Pick a storm",
                       "Type a storm designation (e.g. 09W, 05L, WP092026) or click "
                       "'⟳ Storms' and choose one first.")
            return
        cmd = [sys.executable, SCRIPT_FILES["sat"], "--overpass",
               "--storm", sid, "--basin", self._selected_basin()]
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
            txt = (proc.stdout or "").strip()
            if not txt:
                txt = (proc.stderr or "").strip() or "No overpass output."
        except Exception as e:
            QApplication.restoreOverrideCursor()
            self._error("Overpass failed", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        dlg = QMessageBox(self)
        dlg.setWindowTitle("Predicted microwave overpasses")
        dlg.setIcon(QMessageBox.Icon.Information)
        dlg.setText(f"Next microwave satellite passes over {sid}:")
        dlg.setDetailedText(txt)
        dlg.setStyleSheet("QLabel,QTextEdit{font-family:'DejaVu Sans Mono',monospace;}")
        dlg.exec()

    def _sync_floater_basins(self, region):
        """Repopulate the basin picker with only the basins the floater's satellite
        can image (full list for global floaters), keeping the current pick if it's
        still valid and otherwise falling back to the floater's home basin. Changing
        the basin clears the stale storm list via _on_basin_change."""
        allowed = self._FLOATER_BASINS.get(region, list(self._BASIN_LABELS.keys()))
        default = self._FLOATER_BASIN_DEFAULT.get(region, "W. Pacific")
        cur = self.sat_basin.currentText()
        target = cur if cur in allowed else default
        existing = [self.sat_basin.itemText(i) for i in range(self.sat_basin.count())]
        if existing != allowed:
            self.sat_basin.blockSignals(True)
            self.sat_basin.clear()
            self.sat_basin.addItems(allowed)
            self.sat_basin.blockSignals(False)
        # Whenever the effective basin changes, drop the now-stale storm list. A
        # setCurrentText that moves the combo fires _on_basin_change for us; but the
        # blocked repopulation above may have silently landed on `target`, so call it
        # directly in that case.
        if self.sat_basin.currentText() != target:
            self.sat_basin.setCurrentText(target)
        elif target != cur:
            self._on_basin_change()

    def _selected_basin(self):
        return self._BASIN_LABELS.get(self.sat_basin.currentText(), "wpac")

    def _selected_source(self):
        return self._SAT_SOURCE_LABELS.get(self.sat_source.currentText(), "auto")

    def _on_basin_change(self):
        self._storm_map = {}
        self.sat_storm.blockSignals(True)
        self.sat_storm.clear()
        self.sat_storm.setCurrentText(self._STORM_HINT)
        self.sat_storm.blockSignals(False)
        self._refresh_mw_availability()     # storm gone -> un-gate the menu

    def _selected_storm_arg(self):
        raw = self.sat_storm.currentText().strip()
        if not raw or raw in self._STORM_PLACEHOLDERS:
            return None
        return self._storm_map.get(raw, raw)

    def refresh_storms(self):
        script = SCRIPT_FILES.get("sat")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        self.sat_storm.setCurrentText("loading…")
        QApplication.processEvents()
        try:
            out = subprocess.run([sys.executable, script, "--list-storms",
                                  "--basin", self._selected_basin()],
                                 capture_output=True, text=True, timeout=120)
            lines = (out.stdout or "").splitlines()
        except Exception as e:
            self._error(str(e), title="Storm list failed")
            self.sat_storm.setCurrentText("")
            return
        self._storm_map = {}
        labels = []
        for ln in lines:
            if not ln.startswith("STORM "):
                continue
            parts = ln[6:].split("|")
            if len(parts) < 6:
                continue
            sid, name, kind, lat, lon, vmax = parts[:6]
            desig = parts[6] if len(parts) > 6 else ""
            tag = "INVEST" if kind == "invest" else "TC"
            wind = f" {vmax}kt" if vmax else ""
            head = name if (not desig or name.upper() == desig.upper()) else f"{name} ({desig})"
            label = f"{head} [{tag}{wind}]"
            self._storm_map[label] = sid
            labels.append(label)
        self.sat_storm.blockSignals(True)
        self.sat_storm.clear()
        self.sat_storm.addItems(labels)
        self.sat_storm.setCurrentText(labels[0] if labels else "(none active)")
        self.sat_storm.blockSignals(False)
        # Signals were blocked through the repopulate, so probe the auto-selected
        # storm's microwave availability by hand.
        self._refresh_mw_availability()

    # ----------------------------------------------------------------------
    # Analysis / forecast run handlers
    # ----------------------------------------------------------------------
    _ANALYSIS_CMD = {
        "Surface Analysis (MSLP)": None, "1000-500 mb Thickness": "thickness",
        "300 mb Wind Speed": "wind300",
        "300 mb Divergence/Convergence": "divcon300", "500 mb Wind Speed": "wind500", "500 mb Temperature": "temp500", "700 mb Temperature": "temp700", "850 mb Temperature": "temp850",
        "500 mb Relative Vorticity": "vort500", "500 mb Water Vapor & Vorticity": "500wv",
        "925 mb Relative Humidity": "rh925", "850 mb Relative Humidity": "rh850",
        "700 mb Relative Humidity": "rh700", "500 mb Relative Humidity": "rh500",
        "300 mb Relative Humidity": "rh300", "700 mb Frontogenesis": "fronto700",
        "850 mb Wind Speed": "wind850", "850 mb Dewpoint": "dew850",
        "850 mb Moisture Advection": "mAdv850", "850 mb Temp Advection": "tAdv850",
        # 200 mb jet — available in every region now (CONUS RAP / OCONUS GFS).
        "200 mb Wind Speed": "wind200",
        # MIDEAST-only product — harmless here (other regions' menus never
        # list this label, so the extra key is simply never looked up).
        "Dust / Shamal Potential": "dust",
        # CONUS dust pair (weather_maps.py RAP analysis / forecast_maps.py):
        # same 'dust' subcommand as the Mideast shamal but a distinct label,
        # since the two regions' scripts implement it separately.
        "Dust / Blowing Dust": "dust", "Haboob Potential": "haboob",
        # HRRR-Smoke pair (NOMADS MASSDEN/COLMD; analysis = cycle F00).
        "Near-Surface Smoke (HRRR)": "smoke", "Column Smoke (HRRR)": "smokecol",
        # Surface visibility / flight category -- the fog chart. Analysis is
        # the RTMA>HRRR>RAP blend nudged onto the METAR vis network; the
        # forecast is the model's own diagnostic (every model but ECMWF,
        # whose open-data set carries no visibility parameter).
        "Surface Visibility & Fog": "vis",
        # The other half of the flight category. Analysis leads with RTMA's
        # analyzed ceiling (off NOMADS, not the relay); the forecast side runs
        # hrrr/nam3k/gfs at their full range. NAM 12 km and ECMWF publish no
        # ceiling field at all.
        "Cloud Ceiling & Flight Category": "ceil",
        # CONUS-only product (weather_maps.py): HRRR>RAP>GFS tiered blend
        # corrected against GOES-19 L2 clear-sky TPW. On the OCONUS adapters
        # the same 'pwat' task serves the GFS column PWAT instead.
        "Precipitable Water (PWAT)": "pwat",
        # Surface 2 m RH + dewpoint — everywhere (CONUS RAP/HRRR/RTMA blend;
        # OCONUS GFS). Both derive from the same blended 2 m T/Td.
        "Surface 2 m Relative Humidity": "surfrh",
        "Surface 2 m Dewpoint": "surfdew",
        # NWS outlook charts (weather_maps.py; CONUS + --sector zooms).
        # CAPE suite (CONUS = RAP + computed; OCONUS adapters = GFS).
        "SB CAPE (Surface-Based)": "sbcape",
        "ML CAPE (Mixed-Layer)": "mlcape",
        "MU CAPE (Most-Unstable)": "mucape",
        "0-3 km CAPE (3CAPE)": "cape3",
        "Normalized CAPE": "ncape",
        "Downdraft CAPE (DCAPE)": "dcape",
        # Radio propagation (CONUS = RAP; OCONUS adapters = GFS).
        "Tropo Ducting (VHF/UHF)": "tropo",
        # Bulk shear suite (CONUS-only: weather_maps.py / forecast_maps.py).
        "Effective Bulk Shear": "eshear",
        "Sfc-1 km Bulk Shear": "shear1",
        "Sfc-3 km Bulk Shear": "shear3",
        "Sfc-6 km Bulk Shear": "shear6",
        "Sfc-8 km Bulk Shear": "shear8",
        # MU Lifted Index + 850/500 mb winds (CONUS RAP / OCONUS GFS).
        "MU Lifted Index + Winds": "muli",
        # Supercell/sig-tornado composites (CONUS RAP / OCONUS GFS).
        "Supercell Composite (RM)": "scp",
        "Supercell Composite (LM)": "scplm",
        "Sig Tornado (Eff Layer)": "sigtor",
        "Sig Tornado (Fixed Layer)": "sigtorf",
        "MU CAPE / Eff Shear": "mueshear",
        "ML CAPE / Eff Shear": "mleshear",
        "SB CAPE / 0-6km Shear": "sbshear",
        # 925 mb suite (CONUS-only: weather_maps.py analysis + forecast_maps.py).
        "925 mb Wind Speed": "wind925",
        "925 mb Dewpoint": "dew925",
        "925 mb Temp Advection": "tAdv925",
        "925 mb Moisture Advection": "mAdv925",
        "SPC Convective Outlook (Day 1)": "spc1",
        "SPC Convective Outlook (Day 2)": "spc2",
        "SPC Convective Outlook (Day 3)": "spc3",
        "WPC Excessive Rain (Day 1)": "ero1",
        "WPC Excessive Rain (Day 2)": "ero2",
        "WPC Excessive Rain (Day 3)": "ero3",
        "SPC Fire Wx Outlook (Day 1)": "fire1",
        "SPC Tornado Outlook (Day 1)": "torn1",
        "SPC Tornado Outlook (Day 2)": "torn2",
        "SPC Hail Outlook (Day 1)": "hail1",
        "SPC Hail Outlook (Day 2)": "hail2",
        "SPC Wind Outlook (Day 1)": "wind1",
        "SPC Wind Outlook (Day 2)": "wind2",
        "SPC Severe Prob (Day 3)": "prob3",
        "CPC 6-10 Day Temp Outlook": "cpc610t",
        "CPC 6-10 Day Precip Outlook": "cpc610p",
        "CPC 8-14 Day Temp Outlook": "cpc814t",
        "CPC 8-14 Day Precip Outlook": "cpc814p",
        "Convective Hazards": "wwa",
        "Non-Convective W/W": "wwanc",
        "Advisories": "wwaadv",
        "Mesoscale Discussions (SPC + WPC)": "md",
    }

    # Current-issuance outlook subcommands (weather_maps.py): no --past
    # animation, and they take the --no-hatch overlay switch.
    _OUTLOOK_CODES = frozenset({
        "spc1", "spc2", "spc3", "ero1", "ero2", "ero3", "fire1",
        "torn1", "torn2", "hail1", "hail2", "wind1", "wind2", "prob3",
        "cpc610t", "cpc610p", "cpc814t", "cpc814p"})

    # SPC mesoanalysis sector zooms (weather_maps.py --sector). Labels follow
    # SPC's own nav tabs; "CONUS" = full domain (no flag passed).
    _CONUS_SECTORS = {
        "CONUS": None, "NW": "nw", "SW": "sw", "GB": "gb",
        "N Plns": "nplains", "C Plns": "cplains", "S Plns": "splains",
        "MW": "mw", "GL": "gl", "NE": "ne", "E Cntrl": "ec", "SE": "se",
    }

    def _maybe_itcz(self, cmd, subcommand):
        """Append --itcz to a tropical adapter's surface-analysis command when
        the shared regional ITCZ toggle is on. No-op for any non-mslp product."""
        if (subcommand == "mslp"
                and getattr(self, "regional_itcz", None) is not None
                and self.regional_itcz.isChecked()):
            cmd.append("--itcz")

    def _maybe_roads(self, cmd):
        """Append --no-roads when the Products view's road toggle is OFF.

        Unlike the other overlay switches this one is ON by default and appends
        on the NEGATIVE, so an untouched install renders exactly what it always
        did. Applies to every regional chart command -- CONUS, the SPC
        sub-sectors, the 9 OCONUS adapters and the CONUS forecast suite. The
        state maps draw their own roads and never see this flag."""
        if getattr(self, "regional_roads", None) is not None \
                and not self.regional_roads.isChecked():
            cmd.append("--no-roads")

    def _maybe_boxology(self, cmd, subcommand):
        """Append --boxology to a Thickness command when the shared Boxology
        toggle is on. No-op for any non-thickness product -- the flag is
        harmless there too (see weather_maps.DRAW_BOXOLOGY), but there is
        nothing for it to draw."""
        if (subcommand == "thickness"
                and getattr(self, "regional_boxology", None) is not None
                and self.regional_boxology.isChecked()):
            cmd.append("--boxology")

    def _maybe_metar_plots(self, cmd, subcommand):
        """Append --metar-plots to a surface-analysis command (CONUS or any
        regional adapter) when the shared station-models toggle is on. No-op
        for any non-mslp product — mslp is the only subcommand that accepts
        the flag everywhere."""
        if (subcommand == "mslp"
                and getattr(self, "metar_models", None) is not None
                and self.metar_models.isChecked()):
            cmd.append("--metar-plots")

    def _sync_hatch_enabled(self):
        """Enable the Hatching toggle only when an SPC/WPC outlook — the only
        products that draw hatched overlays — is the current CONUS selection;
        gray it out otherwise so it can't read as if it hatches every product.
        Purely a UI affordance: on_run_conus still reads .isChecked() (a
        disabled checkbox keeps its state), and it only appends --no-hatch for
        outlook products anyway."""
        hatch = getattr(self, "conus_hatch", None)
        if hatch is None:
            return
        prod = self.conus_map_type.currentText()
        hatch.setEnabled(prod.startswith(("SPC ", "WPC ")))

    @staticmethod
    def _severe_calibration_state():
        """(usable, why) for the current gefs_severe probability recipe.

        A calibration fitted under an older recipe describes a different
        quantity, so it does NOT count as usable — severe_outlook.py refuses
        it, and the toggle must say so before the user spends a GEFS fetch
        finding out."""
        try:
            import gefs_severe as gs
            import severe_calibrate as sc
        except Exception as e:                        # noqa: BLE001
            return False, f"calibration module unavailable ({e})"
        try:
            cal = sc.load()
            if cal is None:
                return False, ("no calibration has been fitted yet — run "
                               "severe_calibrate.py fit")
            rid = gs.recipe()["id"]
            if not sc.is_usable(cal, rid):
                return False, (f"the calibration on disk was fitted on recipe "
                               f"{cal.get('recipe_id', '?')} but the current "
                               f"product is {rid} — re-fit it")
            return True, f"fitted {str(cal.get('created', ''))[:10]}"
        except Exception as e:                        # noqa: BLE001
            return False, f"calibration unreadable ({e})"

    def _sync_sev_calibrated_enabled(self):
        """Enable the Calibrated toggle only for 14-Day Severe products that
        actually have a fitted curve to plot.

        Unlike _sync_hatch_enabled this is not purely cosmetic: a disabled
        QCheckBox keeps its checked state, so the run handlers must ALSO test
        isEnabled() before passing --calibrated (see on_run_conus). Otherwise
        a box ticked while a calibration existed would keep sending the flag
        after the recipe changed, and every run would fail with exit 2."""
        sw = getattr(self, "conus_sev_calibrated", None)
        if sw is None:
            return
        # The Overlays row serves BOTH the analysis row and the past/animate
        # row below it, and each has its own product combo. Keying only on the
        # analysis one would leave the toggle dead for a severe animation.
        is_sev = any(
            getattr(self, name, None) is not None
            and getattr(self, name).currentText() in self._SEV14_CMD
            for name in ("conus_map_type", "conus_past_type"))
        usable, why = (self._severe_calibration_state() if is_sev
                       else (False, ""))
        sw.setEnabled(bool(is_sev and usable))
        if not is_sev:
            sw.setToolTip("14-Day Severe products only — pick one from the "
                          "Severe 14-Day group to enable this.")
        elif usable:
            sw.setToolTip(
                f"Plot the calibrated probability of a severe report within "
                f"25 miles instead of the raw member fraction ({why}). The "
                f"two differ by roughly a factor of ten.")
        else:
            sw.setChecked(False)      # never leave a dead flag armed
            sw.setToolTip(
                f"Unavailable: {why}.\n\nFrom a terminal:\n"
                f"    python3 severe_verify.py backfill --start 20210301 "
                f"--months 3 4 5 6 --every 3 --yes\n"
                f"    python3 severe_calibrate.py fit")

    def _maybe_calibrated(self, cmd):
        """Append --calibrated for a 14-Day Severe run when the toggle is both
        checked and live. Called from BOTH severe branches before they return."""
        sw = getattr(self, "conus_sev_calibrated", None)
        if sw is not None and sw.isEnabled() and sw.isChecked():
            cmd.append("--calibrated")

    def on_run_atl(self):
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.atl_map_type.currentText(), "mslp")
        script_name = SCRIPT_FILES.get("atl_maps")
        if script_name and os.path.exists(script_name):
            cmd = [sys.executable, script_name, subcommand]
            self._maybe_itcz(cmd, subcommand)
            self._maybe_boxology(cmd, subcommand)
            self._maybe_roads(cmd)
            self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")
        else:
            self._error(f"Script not found: {script_name}")

    # 14-day severe suite labels -> severe_outlook.py hazard codes. These
    # launch their own script (GEFS ensemble, not weather_maps.py), so they
    # branch out of on_run_conus before the subcommand translation.
    _SEV14_CMD = {
        "14-Day Severe: Any Severe": "any",
        "14-Day Severe: Thunderstorms": "thunder",
        "14-Day Severe: Tornado": "torn",
        "14-Day Severe: Hail": "hail",
        "14-Day Severe: Damaging Wind": "wind",
        "14-Day Severe: All Hazards": "all",
    }

    def on_run_conus(self):
        label = self.conus_map_type.currentText()
        hazard = self._SEV14_CMD.get(label)
        if hazard:
            script_name = SCRIPT_FILES.get("severe14")
            if not (script_name and os.path.exists(script_name)):
                self._error(f"Script not found: {script_name}")
                return
            cmd = [sys.executable, script_name, hazard]
            sector = self._CONUS_SECTORS.get(self.conus_sector.currentText())
            if sector:
                cmd += ["--sector", sector]
            # Read EVERY widget this branch needs before returning — the
            # sector pick was once silently dropped for exactly this reason.
            self._maybe_calibrated(cmd)
            self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS", tag="conus_meso")
            return
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(label, "mslp")
        script_name = SCRIPT_FILES.get("conus_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand]
        sector = self._CONUS_SECTORS.get(self.conus_sector.currentText())
        if sector:
            cmd += ["--sector", sector]
        if (subcommand in self._OUTLOOK_CODES
                and getattr(self, "conus_hatch", None) is not None
                and not self.conus_hatch.isChecked()):
            cmd += ["--no-hatch"]
        if (subcommand in ("wwa", "wwanc", "wwaadv", "md")
                and getattr(self, "conus_wwa_radar", None) is not None
                and self.conus_wwa_radar.isChecked()):
            cmd += ["--radar"]
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS", tag="conus_meso")

    def on_run_conus_past(self):
        """Archive row: animate the selected product over the past-hour
        window (weather_maps.py --past B-A/step --animate), with its own
        sector zoom. 14-day-severe products branch to severe_outlook.py
        --animate — a day-by-day FORECAST loop, so the archive window and
        step don't apply there."""
        label = self.conus_past_type.currentText()
        hazard = self._SEV14_CMD.get(label)
        if hazard:
            script_name = SCRIPT_FILES.get("severe14")
            if not (script_name and os.path.exists(script_name)):
                self._error(f"Script not found: {script_name}")
                return
            cmd = [sys.executable, script_name, hazard,
                   "--animate", "--fps", self._read_fps(self.conus_fps, 2)]
            sector = self._CONUS_SECTORS.get(
                self.conus_past_sector.currentText())
            if sector:
                cmd += ["--sector", sector]
            self._maybe_calibrated(cmd)
            self._anim_reset()
            self._spawn_job(cmd, want_anim=True, tag="conus_meso")
            return
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(label, "mslp")
        script_name = SCRIPT_FILES.get("conus_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        a, b = self.conus_rng.get()
        if b <= a:
            self._error("Drag the past-hour range handles apart to pick "
                        "an animation window.")
            return
        cmd = [sys.executable, script_name, subcommand]
        sector = self._CONUS_SECTORS.get(self.conus_past_sector.currentText())
        if sector:
            cmd += ["--sector", sector]
        step = self.conus_step.currentText() or "1"
        fps = self._read_fps(self.conus_fps, 8)
        cmd += ["--past", f"{b}-{a}/{step}", "--animate", "--fps", fps]
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._anim_reset()
        self._spawn_job(cmd, want_anim=True, tag="conus_meso")

    def on_conus_find_result(self):
        """CONUS/mesoanalysis row: jump the deck to the last SPC mesoscale
        sector map generated from this row or the Archive row below it,
        without paging through whatever else has run since."""
        self._jump_to_tagged_result(
            "conus_meso",
            "No mesoanalysis map generated yet — press Generate first.")

    def on_conus_save_result(self):
        """CONUS/mesoanalysis row: jump to the last sector map from this row
        (same as Find) and keep it — copies the preview into the output
        folder, same as the deck's own 💾 Save."""
        desc = self._jump_to_tagged_result(
            "conus_meso",
            "No mesoanalysis map generated yet — press Generate first.")
        if desc is not None:
            self._save_current_result()

    def on_run_au(self):
        # Analysis only (0-hr latest run). AU forecasts run from the Forecast card.
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.au_map_type.currentText(), "mslp")
        domain = self.au_domain.currentText()
        script_name = SCRIPT_FILES.get("au_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand, "--domain", domain]
        self._maybe_itcz(cmd, subcommand)
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_antarctica(self):
        # Analysis only (0-hr latest run). Antarctic forecasts run from the
        # Forecast card. Mirrors on_run_au (same product set + --itcz support).
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.ant_map_type.currentText(), "mslp")
        domain = self.ant_domain.currentText()
        script_name = SCRIPT_FILES.get("antarctica_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand, "--domain", domain]
        self._maybe_itcz(cmd, subcommand)
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_arctic(self):
        # Analysis only (0-hr latest run). Arctic forecasts run from the
        # Forecast card. Mirrors on_run_antarctica (same product set + --itcz).
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.arc_map_type.currentText(), "mslp")
        domain = self.arc_domain.currentText()
        script_name = SCRIPT_FILES.get("arctic_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand, "--domain", domain]
        self._maybe_itcz(cmd, subcommand)
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_wpac(self):
        # Analysis only (0-hr latest run). WPAC forecasts run from the Forecast card.
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.wpac_map_type.currentText(), "mslp")
        script_name = SCRIPT_FILES.get("wpac_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand]
        self._maybe_itcz(cmd, subcommand)
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_epac(self):
        # Analysis only (0-hr latest run). EPAC forecasts run from the Forecast card.
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.epac_map_type.currentText(), "mslp")
        script_name = SCRIPT_FILES.get("epac_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand]
        self._maybe_itcz(cmd, subcommand)
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_cpac(self):
        # Analysis only (0-hr latest run). CPAC forecasts run from the Forecast card.
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.cpac_map_type.currentText(), "mslp")
        script_name = SCRIPT_FILES.get("cpac_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand]
        self._maybe_itcz(cmd, subcommand)
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_eu(self):
        # Analysis only (0-hr latest run). EU forecasts run from the Forecast card.
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.eu_map_type.currentText(), "mslp")
        script_name = SCRIPT_FILES.get("eu_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand]
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_mideast(self):
        # Analysis only (0-hr latest run). MIDEAST forecasts run from the Forecast card.
        cmd_map = dict(self._ANALYSIS_CMD); cmd_map["Surface Analysis (MSLP)"] = "mslp"
        subcommand = cmd_map.get(self.mideast_map_type.currentText(), "mslp")
        script_name = SCRIPT_FILES.get("mideast_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, subcommand]
        self._maybe_itcz(cmd, subcommand)
        self._maybe_metar_plots(cmd, subcommand)
        self._maybe_boxology(cmd, subcommand)
        self._maybe_roads(cmd)
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def _read_fhr(self, entry):
        raw = entry.text().strip()
        if not raw or raw == "0":
            return ""
        if not re.match(r'^[\d,\-/\s]+$', raw):
            self._error("F-hr(s) must look like '24', '0,24,48', or '0-120/24'.")
            return None
        return raw.replace(" ", "")

    def _read_fps(self, entry, default=8, lo=1, hi=60):
        try:
            v = int(float(entry.text().strip()))
        except (ValueError, TypeError, AttributeError):
            v = default
        return str(max(lo, min(hi, v)))

    # Region -> forecast script. CONUS uses the multi-model forecast_maps.py;
    # the OCONUS scripts are GFS-only and (for AU) take a --domain.
    _FCST_REGION_SCRIPT = {
        "CONUS": "fcst_maps", "ATL": "atl_maps", "EU": "eu_maps",
        "WPAC": "wpac_maps", "EPAC": "epac_maps", "CPAC": "cpac_maps",
        "AU": "au_maps", "MIDEAST": "mideast_maps",
        # Forecasts use the analysis adapter at --fhr (like every OCONUS region);
        # the multi-model antarctica_forecast_maps.py companion stays CLI-only.
        "ANTARCTICA": "antarctica_maps",
        # Same pattern for the Arctic: analysis adapter at --fhr; the multi-model
        # arctic_forecast_maps.py companion stays CLI-only.
        "ARCTIC": "arctic_maps",
    }

    def _reset_fcst_runs(self):
        """Empty the run picker back to 'Latest' (stale cycles from another
        model would silently pin the wrong run)."""
        if hasattr(self, "fcst_run"):
            self._fcst_run_stamps = {}
            self.fcst_run.blockSignals(True)
            self.fcst_run.clear()
            self.fcst_run.addItem("Latest")
            self.fcst_run.setCurrentText("Latest")
            self.fcst_run.blockSignals(False)

    def on_refresh_runs(self):
        """⟳: list the selected model's posted cycles off the UI thread
        (forecast_maps.py `runs --model X` prints 'RUN <stamp> <label>'
        lines) and fill the run picker."""
        model_map = {"GFS": "gfs", "NAM": "nam", "NAM 3km": "nam3k",
                     "HRRR": "hrrr", "ECMWF": "ecmwf"}
        model = model_map.get(self.fcst_model.currentText(), "gfs")
        script_name = SCRIPT_FILES.get("fcst_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        self.fcst_run_btn.setEnabled(False)
        self.fcst_run.blockSignals(True)
        self.fcst_run.clear()
        self.fcst_run.addItem("Loading…")
        self.fcst_run.blockSignals(False)

        def _work():
            rows, err = [], ""
            try:
                proc = subprocess.run(
                    [sys.executable, script_name, "runs", "--model", model],
                    capture_output=True, text=True, timeout=180)
                for line in (proc.stdout or "").splitlines():
                    parts = line.split(None, 2)
                    if len(parts) >= 2 and parts[0] == "RUN":
                        rows.append((parts[1],
                                     parts[2] if len(parts) > 2 else parts[1]))
                if not rows:
                    err = (proc.stderr or "").strip().splitlines()[-1:] or [""]
                    err = err[0]
            except Exception as e:
                err = str(e)

            def _apply():
                self.fcst_run_btn.setEnabled(True)
                self._fcst_run_stamps = {}
                self.fcst_run.blockSignals(True)
                self.fcst_run.clear()
                self.fcst_run.addItem("Latest")
                for stamp, label in rows:
                    self._fcst_run_stamps[label] = stamp
                    self.fcst_run.addItem(label)
                self.fcst_run.blockSignals(False)
                if rows:
                    # newest posted cycle preselected — that's what "load the
                    # latest run" means once you've hit refresh
                    self.fcst_run.setCurrentIndex(1)
                elif err:
                    self._error(f"Couldn't list {model} cycles: {err}")
            self.sig_invoke.emit(_apply)

        threading.Thread(target=_work, daemon=True).start()

    def _on_fcst_mode(self, _checked=None):
        """Still/Animation radio flip: exactly ONE output cluster is live —
        the other grays out, so it's unambiguous which hour control the
        Generate button will read."""
        still = self.fcst_still.isChecked()
        for w in (self._fcst_fhr_lab, self.fcst_fhr):
            w.setEnabled(still)
        for w in (self._fcst_rng_lab, self.fcst_rng, self._fcst_step_lab,
                  self.fcst_step, self._fcst_steph_lab, self._fcst_fps_lab,
                  self.fcst_fps):
            w.setEnabled(not still)
        self._update_fcst_hint()

    # Rolling-window precip products can't draw until the run has simulated
    # that many hours of its OWN rain (a run's precip bucket starts at zero
    # at F000 — past rainfall is observations' job, e.g. the Radar card's
    # MRMS QPE). The hint warns about this before Generate is ever clicked.
    _FCST_MIN_FHR = {"6-h Precip Accumulation": 6,
                     "12-h Precip Accumulation": 12,
                     "24-h Precip Accumulation": 24}

    def _update_fcst_hint(self):
        """Live '→ what Generate will do' readout: the valid time for a
        still (when a specific cycle is pinned in the run picker), or the
        frame count for an animation window — plus a ⚠ when the selected
        product's window floor (p6/p12/p24) can't be met."""
        if not hasattr(self, "fcst_hint"):
            return
        from datetime import datetime, timedelta
        try:
            stamp = self._fcst_run_stamps.get(self.fcst_run.currentText()) \
                if hasattr(self, "fcst_run") else None
            run = datetime.strptime(stamp, "%Y%m%d%H") if stamp else None
            need = self._FCST_MIN_FHR.get(self.fcst_map_type.currentText()) \
                if hasattr(self, "fcst_map_type") else None
            if self.fcst_still.isChecked():
                hrs = [int(t) for t in self.fcst_fhr.text().split(",")
                       if t.strip().isdigit()]
                if run is not None and len(hrs) == 1:
                    v = run + timedelta(hours=hrs[0])
                    txt = f"→ valid {v:%a %d %b %H}Z"
                elif len(hrs) > 1:
                    txt = f"→ {len(hrs)} stills"
                else:
                    txt = ""
                if need and hrs and max(hrs) < need:
                    txt += (f"  ⚠ {need}-h accum = this run's own rain; "
                            f"first frame F{need:03d}")
                hi = self._fcst_effective_max()
                if hrs and max(hrs) > hi:
                    txt += f"  ⚠ this run tops out at F{hi:03d}"
            else:
                a, b = self.fcst_rng.get()
                try:
                    step = max(1, int(self.fcst_step.currentText()))
                except (TypeError, ValueError):
                    step = 6
                n = ((b - a) // step + 1) if b > a else 0
                if n < 2:
                    txt = "→ drag the handles apart"
                elif run is not None:
                    v = run + timedelta(hours=b)
                    txt = f"→ {n} frames, ends {v:%a %H}Z"
                else:
                    txt = f"→ {n} frames"
                if need and b < need:
                    txt += (f"  ⚠ {need}-h accum = this run's own rain; "
                            f"frames start F{need:03d}")
            self.fcst_hint.setText(txt)
        except Exception:
            self.fcst_hint.setText("")

    def _on_fcst_region_change(self, region):
        is_conus = (region == "CONUS")
        is_au = (region == "AU")
        # Model choice is CONUS-only; OCONUS forecasts are GFS-only.
        self.fcst_model.setEnabled(is_conus)
        if not is_conus:
            self.fcst_model.setCurrentText("GFS")
        # Run picker rides forecast_maps.py's --run: CONUS-only, like --model.
        if hasattr(self, "fcst_run"):
            self.fcst_run.setEnabled(is_conus)
            self.fcst_run_btn.setEnabled(is_conus)
            if not is_conus:
                self._reset_fcst_runs()
        # Sector zoom is a CONUS-engine feature too — gray it out elsewhere.
        if hasattr(self, "fcst_sector"):
            self.fcst_sector.setEnabled(is_conus)
            if not is_conus:
                self.fcst_sector.setCurrentText("CONUS")
        # AU sub-domain picker only applies to AU.
        self.fcst_au_domain.setVisible(is_au)
        # Antarctica sub-domain picker only applies to Antarctica.
        self.fcst_ant_domain.setVisible(region == "ANTARCTICA")
        self.fcst_ant_map_b.setVisible(region == "ANTARCTICA")
        # Arctic sub-domain picker only applies to the Arctic.
        self.fcst_arc_domain.setVisible(region == "ARCTIC")
        self.fcst_arc_map_b.setVisible(region == "ARCTIC")
        # The --fronts overlay only exists on the CONUS forecast script.
        self.fcst_fronts.setEnabled(is_conus)
        if not is_conus and self.fcst_fronts.isChecked():
            self.fcst_fronts.setChecked(False)
        # Swap the grouped product catalog, keeping the pick when still valid.
        current = self.fcst_map_type.currentText()
        groups = self._fcst_groups(region)
        self._fcst_set_groups(groups)
        home = next((g for g, items in groups.items() if current in items), None)
        if home is not None:
            self.fcst_map_group.setCurrentText(home)
            self.fcst_map_type.setCurrentText(current)
        else:
            self.fcst_map_group.setCurrentText("Upper Air")
            self.fcst_map_type.setCurrentText("500 mb Relative Vorticity")
        # Re-cap the animation window for the (possibly forced) model.
        self._on_fcst_model_change(self.fcst_model.currentText())

    def on_run_fcst(self):
        region = self.fcst_region.currentText()
        is_conus = (region == "CONUS")
        model_map = {"GFS": "gfs", "NAM": "nam", "NAM 3km": "nam3k",
                     "HRRR": "hrrr", "ECMWF": "ecmwf"}
        model = model_map.get(self.fcst_model.currentText(), "gfs")
        cmd_map = {
            "Surface Forecast (MSLP)": "mslp", "1000-500 mb Thickness": "thickness",
            "300 mb Wind Speed": "wind300",
            "300 mb Divergence/Convergence": "divcon300", "500 mb Wind Speed": "wind500", "500 mb Temperature": "temp500", "700 mb Temperature": "temp700", "850 mb Temperature": "temp850",
            "500 mb Relative Vorticity": "vort500", "500 mb Water Vapor & Vorticity": "500wv",
            "925 mb Relative Humidity": "rh925", "850 mb Relative Humidity": "rh850",
            "700 mb Relative Humidity": "rh700", "500 mb Relative Humidity": "rh500",
            "300 mb Relative Humidity": "rh300", "700 mb Frontogenesis": "fronto700",
            "850 mb Wind Speed": "wind850", "850 mb Dewpoint": "dew850",
            "850 mb Moisture Advection": "mAdv850", "850 mb Temp Advection": "tAdv850",
            "850 mb Frontogenesis": "fronto850", "925 mb Wind Speed": "wind925",
            "925 mb Dewpoint": "dew925", "925 mb Temp Advection": "tAdv925",
            "925 mb Moisture Advection": "mAdv925",
            "200 mb Wind Speed": "wind200", "Dust / Shamal Potential": "dust",
            "Dust / Blowing Dust": "dust", "Haboob Potential": "haboob",
            "Near-Surface Smoke (HRRR)": "smoke", "Column Smoke (HRRR)": "smokecol",
            "Surface Visibility & Fog": "vis",
            "Cloud Ceiling & Flight Category": "ceil",
            "Precipitable Water (PWAT)": "pwat",
            "Surface 2 m Relative Humidity": "surfrh",
            "Surface 2 m Dewpoint": "surfdew",
            "SB CAPE (Surface-Based)": "sbcape", "ML CAPE (Mixed-Layer)": "mlcape",
            "MU CAPE (Most-Unstable)": "mucape", "0-3 km CAPE (3CAPE)": "cape3",
            "Normalized CAPE": "ncape",
            "Downdraft CAPE (DCAPE)": "dcape",
            "Tropo Ducting (VHF/UHF)": "tropo",
            "Effective Bulk Shear": "eshear", "Sfc-1 km Bulk Shear": "shear1",
            "Sfc-3 km Bulk Shear": "shear3", "Sfc-6 km Bulk Shear": "shear6",
            "Sfc-8 km Bulk Shear": "shear8",
            "MU Lifted Index + Winds": "muli",
            "Supercell Composite (RM)": "scp", "Supercell Composite (LM)": "scplm",
            "Sig Tornado (Eff Layer)": "sigtor", "Sig Tornado (Fixed Layer)": "sigtorf",
            "MU CAPE / Eff Shear": "mueshear", "ML CAPE / Eff Shear": "mleshear",
            "SB CAPE / 0-6km Shear": "sbshear",
            "MSLP / Thickness / Precip": "slpprecip",
            "Convective Precip & MSLP": "cprecip",
            "Total Precip Accumulation": "ptotal",
            "6-h Precip Accumulation": "p6",
            "12-h Precip Accumulation": "p12",
            "24-h Precip Accumulation": "p24",
            "Average Cloud Cover": "clouds",
            "Simulated Reflectivity (HRRR/NAM3k)": "refc",
            "Simulated IR Satellite (HRRR/NAM3k)": "simsat",
            "Simulated Mid-Level WV (HRRR)": "simwv",
        }
        subcommand = cmd_map.get(self.fcst_map_type.currentText(), "vort500")
        script_name = SCRIPT_FILES.get(self._FCST_REGION_SCRIPT.get(region, "fcst_maps"))
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return

        # Extra args that only the CONUS forecast script accepts.
        def _region_args():
            extra = []
            if is_conus:
                extra += ["--model", model]
                stamp = self._fcst_run_stamps.get(self.fcst_run.currentText()) \
                    if hasattr(self, "fcst_run") else None
                if stamp:
                    extra += ["--run", stamp]
                sector = self._CONUS_SECTORS.get(self.fcst_sector.currentText()) \
                    if hasattr(self, "fcst_sector") else None
                if sector:
                    extra += ["--sector", sector]
            elif region == "AU":
                extra += ["--domain", self.fcst_au_domain.currentText()]
            elif region == "ANTARCTICA":
                extra += ["--domain", self.fcst_ant_domain.currentText()]
            elif region == "ARCTIC":
                extra += ["--domain", self.fcst_arc_domain.currentText()]
            return extra

        self._anim_reset()
        if self.fcst_anim.isChecked():
            a, b = self.fcst_rng.get()
            if b <= a:
                self._error("Drag the range handles apart to pick an animation window.")
                return
            step = self.fcst_step.currentText() or "6"
            fps = self._read_fps(self.fcst_fps, 8)
            command = [sys.executable, script_name, subcommand] + _region_args() + [
                "--fhr", f"{a}-{b}/{step}", "--animate", "--fps", fps]
            if is_conus and subcommand == "mslp" and self.fcst_fronts.isChecked():
                command.append("--fronts")
            self._maybe_boxology(command, subcommand)
            self._maybe_roads(command)
            self._spawn_job(command, want_anim=True)
            return
        fhr = self._read_fhr(self.fcst_fhr)
        if fhr is None:
            return
        fhr = fhr or "24"
        command = [sys.executable, script_name, subcommand] + _region_args() + ["--fhr", fhr]
        if is_conus and subcommand == "mslp" and self.fcst_fronts.isChecked():
            command.append("--fronts")
        self._maybe_boxology(command, subcommand)
        self._maybe_roads(command)
        self._spawn_job(command, output_image_name="DYNAMIC_CONUS")

    # Horizon reminders shown next to the Output row (HRRR's is built
    # dynamically — its reach depends on WHICH cycle is pinned).
    _FCST_MODEL_NOTES = {
        "GFS": "GFS: 0–384 h (3-hrly to F240, 12-hrly after)",
        "NAM": "NAM: 0–84 h (hrly to F36, 3-hrly after)",
        "NAM 3km": "NAM 3km: 0–60 h, hourly runs",
        "ECMWF": "ECMWF: 0–360 h (3-hrly to F144, 6-hrly after; 00/12Z runs)",
    }

    def _fcst_effective_max(self):
        """The horizon the CURRENT model + pinned run can actually reach.
        HRRR is the interesting one: hourly cycles stop at F18, only
        00/06/12/18Z extend to F48 — 'Latest' is capped at 18 because it
        usually resolves to the newest hourly cycle (pin a synoptic run via
        ⟳ to unlock 48)."""
        region = self.fcst_region.currentText() if hasattr(self, "fcst_region") else "CONUS"
        model = "GFS" if region != "CONUS" else self.fcst_model.currentText()
        hi = self._FCST_MODEL_MAX.get(model, 384)
        if model == "HRRR":
            stamp = self._fcst_run_stamps.get(self.fcst_run.currentText()) \
                if hasattr(self, "fcst_run") else None
            if stamp:
                hi = 48 if int(stamp[8:10]) % 6 == 0 else 18
            else:
                hi = 18
        return hi

    def _refresh_fcst_caps(self):
        """Keep the animation slider's cap and the horizon note honest for
        the selected model + run."""
        hi = self._fcst_effective_max()
        try:
            self.fcst_rng.set_range(0, hi)
        except Exception:
            pass
        if hasattr(self, "fcst_note"):
            region = self.fcst_region.currentText() if hasattr(self, "fcst_region") else "CONUS"
            model = "GFS" if region != "CONUS" else self.fcst_model.currentText()
            if model == "HRRR":
                stamp = self._fcst_run_stamps.get(self.fcst_run.currentText()) \
                    if hasattr(self, "fcst_run") else None
                if stamp:
                    note = f"HRRR {int(stamp[8:10]):02d}Z run → 0–{hi} h, hourly"
                else:
                    note = ("HRRR: 0–18 h hourly · 00/06/12/18Z runs → 48 h "
                            "(pin one via ⟳)")
            else:
                note = self._FCST_MODEL_NOTES.get(model, "")
            self.fcst_note.setText(note)
        self._update_fcst_hint()

    def _on_fcst_model_change(self, value):
        # A different model's cycle list no longer applies.
        self._reset_fcst_runs()
        # Slider cap + horizon note follow the model (and, for HRRR, the
        # pinned cycle; OCONUS regions are GFS-only).
        if hasattr(self, "fcst_hint"):
            self._refresh_fcst_caps()
        else:   # during construction, before the Output row exists
            hi = self._FCST_MODEL_MAX.get(value, 384)
            try:
                self.fcst_rng.set_range(0, hi)
            except Exception:
                pass

    def on_run_sat(self):
        region = self._current_region()
        product_raw = self.sat_product.currentText().split(" - ")[0]
        # EUMETSAT/SEVIRI needs a free Data Store key. The Meteosat floaters are
        # keyless for GeoColor (code 2, SLIDER) but need the key for their custom
        # IR/WV/Dvorak/RGB products (Data Tailor) -- so gate those per selected
        # product rather than blocking the whole floater.
        _needs_eum = (region in self.eumetsat_regions or
                      (region in self.meteosat_floater_regions and product_raw != "2"))
        if _needs_eum and not self._has_eumetsat_creds():
            self._info("EUMETSAT key needed",
                       "This region uses EUMETSAT (SEVIRI) data, which needs a free "
                       "EUMETSAT Data Store account.\n\nOpen the Settings tab, paste your "
                       "Consumer Key and Secret, and Save — then try again.\n\n"
                       "(GeoColor floaters, GOES and Himawari regions work with no key at all.)")
            return
        is_slider_sector = region in self.slider_sector_regions
        is_tcweb = region == "tcweb_floater"
        prod_pos = "2" if (is_slider_sector or is_tcweb) else product_raw
        slider_args = ["--slider-product", product_raw] if is_slider_sector else []
        mw_args = ["--mw-product", product_raw] if is_tcweb else []
        # Last line of defence for the microwave picker. The menu grays out what
        # this storm can't draw, but the selection can still be dead -- a probe
        # that failed leaves the menu open, and the cached map may have aged out
        # since it was painted. Check before spending a fetch that would come
        # back "no pass for storm".
        mw_row = None
        if is_tcweb:
            mw_row = self._selected_mw_row(product_raw)
            if not self._check_mw_selection(product_raw):
                return
            plat = self._selected_mw_platform()
            if plat:
                mw_args += ["--mw-platform", plat]
        self._anim_reset()

        if self.sat_animate_switch.isChecked():
            try:
                n = int(self.sat_frames.text())
            except (ValueError, TypeError):
                n = 12
            n = max(2, min(72, n))
            # tcweb animations step back through ONE platform's records by
            # offset, so a 3-record product can only ever make a 3-frame loop --
            # asking for 12 renders 9 frames that fail. Clamp to what exists.
            if is_tcweb and mw_row and mw_row.get("count"):
                depth = int(mw_row["count"])
                if depth < 2:
                    self._info(
                        "Only one frame available",
                        f"'{product_raw}' has a single {mw_row['platform']} pass for this "
                        f"storm, so there's nothing to animate.\n\nTurn Animate off for a "
                        f"still, or pick a product with more passes (the platform box "
                        f"shows each bird's frame depth as '…f').")
                    return
                if depth < n:
                    n = depth
                    self.sat_frames.setText(str(n))
                    self.sat_mw_status.setText(f"frames clamped to {n} (all there is)")
                    self.sat_mw_status.setToolTip(
                        f"{product_raw} has {depth} {mw_row['platform']} pass(es) for this "
                        f"storm, so the loop is {depth} frames. Asking for more would "
                        f"render empty frames.")
                    self._flash_widget(self.sat_frames)
            try:
                fps = int(self.sat_fps.text())
            except (ValueError, TypeError):
                fps = 5
            fps = max(1, min(30, fps))
            safe_prod = "".join(ch for ch in product_raw if ch.isalnum())
            out_dir = os.path.join(self._out_dir("sat"), f"anim_{region}_{safe_prod}")
            cmd = [sys.executable, SCRIPT_FILES["sat"], region, prod_pos, out_dir,
                   "true" if self.glm_switch.isChecked() else "false",
                   "--frames", str(n), "--fps", str(fps)] + slider_args + mw_args
            if self.radar_switch.isChecked():
                cmd.append("--radar")
            if region in self.storm_floater_regions:
                sid = self._selected_storm_arg()
                if not sid:
                    self._info("Pick a storm",
                               "Type a storm designation (e.g. 09W, 05L, 01E, WP092026) or click "
                               "'⟳ Storms' and choose one first.")
                    return
                cmd += ["--storm", sid, "--basin", self._selected_basin()]
                if region != "tcweb_floater":
                    cmd += ["--source", self._selected_source()]
            self._spawn_job(cmd, want_anim=True)
            return

        # Stills land in the SAME dated folder the animation run-folders go to
        # (<OUTPUT>/sat/<YYYYMMDD>/), stamped so nothing overwrites -- so the
        # preview's "Folder" button opens the output tree, not the cache. sat.py
        # would otherwise drop its own stamped archive copy there too, hence
        # --no-archive: this IS the archive.
        safe_prod = "".join(ch for ch in product_raw if ch.isalnum())
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_file = os.path.join(self._out_dir("sat"),
                                   f"sat_{region}_{safe_prod}_{stamp}.jpg")
        cmd = [sys.executable, SCRIPT_FILES["sat"], region, prod_pos, output_file]
        if self.glm_switch.isChecked():
            cmd.append("true")      # positional 'glm' -- keep before any flags
        cmd.append("--no-archive")
        cmd += slider_args + mw_args
        if self.radar_switch.isChecked():
            cmd.append("--radar")
        if region in self.storm_floater_regions:
            sid = self._selected_storm_arg()
            if not sid:
                self._info("Pick a storm",
                           "Type a storm designation (e.g. 09W, 05L, 01E, WP092026) or click "
                           "'⟳ Storms' and choose one first.")
                return
            cmd += ["--storm", sid, "--basin", self._selected_basin()]
            if region != "tcweb_floater":
                cmd += ["--source", self._selected_source()]
        self._spawn_job(cmd, output_file)

    # ----------------------------------------------------------------------
    # Animation flip-player
    # ----------------------------------------------------------------------
    def _anim_reset(self):
        self._anim_timer.stop()
        self._anim_refit_timer.stop()
        self._anim_refit_token += 1     # invalidate any in-flight refit worker
        self._anim_playing = False
        self._anim_frames = []
        self._anim_paths = []
        self._anim_box = QSize(0, 0)
        self._anim_idx = 0
        self.play_btn.setText("▶ Play")
        self.anim_controls.setVisible(False)

    def _render_anim(self, desc):
        """Load (or reload, on navigation) the animation slide `desc` into the
        player. Frames are re-globbed from the run's own timestamped folder, so
        two concurrent loops never share frames. Tab-flash is handled by the
        deck (_push_result / _render_current), not here."""
        frames_dir = desc.get("dir", "")
        self._anim_reset()
        self._preview_show_label()
        self._anim_fps = max(1, int(desc.get("fps", 10)))
        self._anim_mp4 = desc.get("mp4", "") or ""
        self._anim_mp4_note = desc.get("note", "") or ""
        self._anim_dir = frames_dir

        try:
            names = sorted(n for n in os.listdir(frames_dir)
                           if n.lower().endswith(".png") and not n.startswith("_"))
        except OSError:
            names = []
        paths = [os.path.join(frames_dir, n) for n in names]
        if len(paths) < 2:
            self.preview_label.clear_source("Animation load failed (frames missing).")
            return

        # Show the control bar before measuring so the label is already at its
        # final height (while the tab is hidden the bar stays isVisible()=False
        # and _anim_target_box budgets its height into the estimate instead).
        self.anim_controls.setVisible(True)
        self.preview_area.layout().activate()
        box = self._anim_target_box()
        frames, kept = [], []
        for p in paths:
            pix = QPixmap(p)
            if pix.isNull():
                continue
            kept.append(p)
            frames.append(pix.scaled(box, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation))
        if len(frames) < 2:
            self._anim_reset()      # hide the bar again
            self.preview_label.clear_source("Animation load failed (frames unreadable).")
            return
        self._anim_frames = frames
        self._anim_paths = kept
        self._anim_box = box

        self._anim_idx = 0
        self.fps_slider.blockSignals(True)
        self.fps_slider.setValue(self._anim_fps)
        self.fps_slider.blockSignals(False)
        self.fps_label.setText(f"{self._anim_fps} fps")
        self.scrub.blockSignals(True)
        self.scrub.setRange(0, len(self._anim_frames) - 1)
        self.scrub.setValue(0)
        self.scrub.blockSignals(False)
        self.mp4_btn.setEnabled(True)
        self._anim_show(0)
        self._anim_play()

    def _anim_show(self, i):
        if not self._anim_frames:
            return
        i = max(0, min(len(self._anim_frames) - 1, int(round(i))))
        self._anim_idx = i
        pix = self._anim_frames[i]
        lab = self.preview_label
        # Never clip: if the cached scale outsizes the pane (load-time estimate
        # was generous, or the window shrank), squeeze the displayed copy while
        # the debounced refit rebuilds the cache at the proper size.
        if pix.width() > lab.width() or pix.height() > lab.height():
            pix = pix.scaled(lab.size(), Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.FastTransformation)
        lab.set_frame(pix)
        self.frame_count_label.setText(f"{i+1}/{len(self._anim_frames)}")

    def _anim_advance(self):
        if not self._anim_playing or not self._anim_frames:
            self._anim_pause()
            return
        nxt = self._anim_idx + 1
        if nxt >= len(self._anim_frames):
            if self.loop_check.isChecked():
                nxt = 0
            else:
                self._anim_pause()
                return
        self._anim_show(nxt)
        self.scrub.blockSignals(True)
        self.scrub.setValue(nxt)
        self.scrub.blockSignals(False)

    def _anim_play(self):
        if not self._anim_frames or self._anim_playing:
            return
        self._anim_playing = True
        self.play_btn.setText("⏸ Pause")
        self._anim_timer.start(int(1000 / max(1, self._anim_fps)))

    def _anim_pause(self):
        self._anim_playing = False
        self.play_btn.setText("▶ Play")
        self._anim_timer.stop()

    def _anim_toggle(self):
        if self._anim_playing:
            self._anim_pause()
        else:
            self._anim_play()

    def _anim_scrub(self, val):
        if not self._anim_frames:
            return
        self._anim_pause()
        self._anim_show(val)

    def _anim_set_fps(self, val):
        self._anim_fps = max(1, int(round(float(val))))
        self.fps_label.setText(f"{self._anim_fps} fps")
        if self._anim_playing:
            self._anim_timer.start(int(1000 / max(1, self._anim_fps)))

    # -- refit: keep a loaded loop scaled to the live pane size --------------
    def _anim_schedule_refit(self):
        """Preview label resized (maximize, tab shown, drag). Debounce so a
        drag-resize triggers one rebuild at the end, not dozens."""
        if not self._anim_paths:
            return
        self._anim_refit_timer.start(200)

    def _anim_refit(self):
        if not self._anim_paths:
            return
        box = self._anim_target_box()
        if box.width() < 80 or box.height() < 80:
            return
        # Rebuild when frames overhang the pane (else _anim_show squeezes a
        # copy every tick) or when there's meaningfully more room to fill;
        # ignore couple-pixel growth so resize wiggles don't churn rebuilds.
        f0 = self._anim_frames[0] if self._anim_frames else None
        overhang = f0 is not None and (f0.width() > box.width() or
                                       f0.height() > box.height())
        grown = (box.width() > self._anim_box.width() + 11 or
                 box.height() > self._anim_box.height() + 11)
        if not (overhang or grown):
            return
        self._anim_refit_token += 1
        token = self._anim_refit_token
        paths = list(self._anim_paths)

        def _work():
            # QImage (unlike QPixmap) is safe off the GUI thread; playback
            # keeps flipping the old frames until the new set swaps in.
            imgs = []
            for p in paths:
                if token != self._anim_refit_token:
                    return              # superseded by a newer resize/load
                im = QImage(p)
                imgs.append(None if im.isNull() else
                            im.scaled(box, Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation))
            self.sig_invoke.emit(lambda: self._anim_refit_apply(token, box, imgs))

        threading.Thread(target=_work, daemon=True).start()

    def _anim_refit_apply(self, token, box, imgs):
        if token != self._anim_refit_token or len(imgs) != len(self._anim_frames):
            return
        self._anim_frames = [old if im is None else QPixmap.fromImage(im)
                             for old, im in zip(self._anim_frames, imgs)]
        self._anim_box = box
        self._anim_show(self._anim_idx)

    def _anim_save_html(self):
        """Bake the current loop into one shareable HTML page.

        Off the UI thread: a 13-frame radar loop is ~35 MB of source PNG and
        re-encoding it takes a few seconds, which on the UI thread reads as the
        app having hung mid-loop."""
        paths = list(getattr(self, "_anim_paths", []))
        if len(paths) < 2:
            self._info("No loop to save",
                       "Load an animation into the preview first.")
            return

        out_dir = getattr(self, "_anim_dir", "") or os.path.dirname(paths[0])
        out_path = os.path.join(out_dir, "loop.html")
        title = os.path.basename(out_dir.rstrip(os.sep)) or "FrostByte loop"

        self.loop_html_btn.setEnabled(False)
        self.loop_html_btn.setText("Saving…")

        fps = getattr(self, "_anim_fps", 10)

        def _work():
            # sig_invoke is the class's existing way back onto the GUI thread;
            # no new signals needed for a one-shot job like this.
            try:
                import fb_loop_web
                info = fb_loop_web.emit(
                    out_path, paths,
                    meta={"title": title,
                          "stamp": datetime.now().strftime("%Y-%m-%d %H:%MZ")},
                    fps=fps)
                self.sig_invoke.emit(lambda: self._on_loop_saved(info))
            except Exception as e:                              # noqa: BLE001
                msg = f"{type(e).__name__}: {e}"
                self.sig_invoke.emit(lambda: self._on_loop_failed(msg))

        threading.Thread(target=_work, daemon=True).start()

    def _reset_loop_btn(self):
        self.loop_html_btn.setEnabled(True)
        self.loop_html_btn.setText("🌐 Save loop")

    def _on_loop_saved(self, info):
        """Opening the page IS the confirmation, so there is no dialog to
        dismiss; what the export actually did (re-encoded? scaled?) rides in
        the page's own header rather than in a message the user loses."""
        self._reset_loop_btn()
        self._show_html(info["path"], "FrostByte — Loop", key="fb-loop")

    def _on_loop_failed(self, msg):
        self._reset_loop_btn()
        self._info("Could not save the loop", msg)

    def _anim_open_mp4(self):
        if self._anim_mp4 and os.path.exists(self._anim_mp4):
            try:
                if sys.platform.startswith("darwin"):
                    subprocess.run(["open", self._anim_mp4])
                elif os.name == "nt":
                    os.startfile(self._anim_mp4)  # type: ignore[attr-defined]
                else:
                    subprocess.run(["xdg-open", self._anim_mp4])
            except Exception:
                self._info("MP4 saved", f"Saved at:\n{self._anim_mp4}")
        else:
            note = self._anim_mp4_note or "No MP4 was created for this animation."
            frames_dir = self._anim_dir or "the animation folder"
            self._info("MP4 not available",
                       f"{note}\n\nThe PNG frames are still here:\n{frames_dir}\n\n"
                       f"To enable MP4 export, do ONE of:\n"
                       f"  - Install ffmpeg and make sure it's on your PATH, or\n"
                       f"  - pip install imageio-ffmpeg\nthen run the animation again.")

    # ----------------------------------------------------------------------
    # Settings + EUMETSAT credentials
    # ----------------------------------------------------------------------
    def _config_path(self):
        return os.path.join(self._config_dir(), "settings.json")

    def _config_dir(self):
        """Where settings.json, recipes.json and batch.log live.

        Delegates to fb_recipes so the GUI and the headless batch runner cannot
        drift apart about a user's config location — a scheduled batch reading
        a different directory than the one the GUI wrote to would look exactly
        like "my batches vanished". The inline copy is the fallback for a
        checkout without fb_recipes, and is the same logic.
        """
        if fb_recipes is not None:
            return fb_recipes.config_dir()
        if sys.platform.startswith("win"):
            base = os.environ.get("APPDATA") or os.path.expanduser("~")
        elif sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
        else:
            base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        d = os.path.join(base, "frostbyte")
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            d = os.path.abspath(".")
        return d

    def _update_config(self, **kv):
        """Merge keys into settings.json instead of rewriting it, so unrelated
        saves (creds vs. jobs_collapsed) never clobber each other."""
        try:
            with open(self._config_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        data.update(kv)
        with open(self._config_path(), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def _load_settings(self):
        try:
            with open(self._config_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
        self.eumetsat_key = str(data.get("eumetsat_key", "") or "")
        self.eumetsat_secret = str(data.get("eumetsat_secret", "") or "")
        self.anthropic_key = str(data.get("anthropic_key", "") or "")
        self.briefing_model = str(data.get("briefing_model", "") or "claude-opus-5")
        self.goes_prefetch_enabled = bool(data.get("goes_prefetch_enabled", False))
        # Where finished maps are filed. "" means "wherever fb_paths would put
        # them" — the in-tree output/ on a dev checkout, Documents/FrostByte on
        # an installed app. fb_paths reads this same key itself, so it is
        # already reflected in fb_paths.OUTPUT_DIR by the time we get here; what
        # is kept here is only what the Settings field shows and writes back.
        self.output_dir_pref = str(data.get("output_dir", "") or "")
        # Look before you keep. On by default: a render is worth seeing before
        # it is worth filing, and the old behavior filled the output tree with
        # every attempt. Off sends runs straight to the output tree, exactly as
        # builds before this did.
        self.preview_first = bool(data.get("preview_first", True))
        # Which engine text features prefer: auto | local | claude.
        self.ai_backend = str(data.get("ai_backend", "") or "auto")
        # Which local model to serve when more than one is installed — a
        # fb_llm.LOCAL_MODELS key, or "" to let fb_llm pick the largest.
        self.local_model_name = str(data.get("local_model_name", "") or "")
        self._jobs_collapsed = bool(data.get("jobs_collapsed", False))
        # Which Satellite & Radar maps were left in a window of their own, and
        # where those windows were. See _save_map_popouts. (This replaced a
        # map_full_pane flag; an old config still carrying that key is simply
        # ignored.)
        raw = data.get("map_popout")
        self._map_popout = raw if isinstance(raw, dict) else {}
        # Check the releases page for a newer build at startup. On by default:
        # the beta is unsigned, so it is in no store and nothing else will ever
        # tell a user a fix shipped. One unauthenticated GET, no user data, and
        # it never downloads or installs anything — see fb_updates.
        self.update_check_enabled = bool(data.get("update_check_enabled", True))
        # Interactive-mode toggle survives relaunches. Without this the switch
        # silently reverts to static every restart, which reads as "the popup
        # maps lost their interactivity" now that static runs pop windows too.
        self._interactive_pref = bool(data.get("interactive_mode", False))
        # Saved-look dropdown (Mesoanalysis tab): how saved regional products
        # are styled. "tv" (broadcast banner) is the historical output, so an
        # absent or unrecognized key renders exactly what it always did.
        self._saved_look_pref = ("minimal"
                                 if data.get("saved_look") == "minimal"
                                 else "tv")
        # Recently launched products (titles), newest first — powers the
        # command palette's empty-state "Recent" list. Merge-written on launch.
        rp = data.get("recent_products", [])
        self._recent_products = [str(x) for x in rp][:8] if isinstance(rp, list) else []
        # Per-product runtime ledger {job title: [newest N durations, seconds]}
        # — powers the "usually ~2 min" note on job cards.
        jd = data.get("job_durations", {})
        self._job_durations = jd if isinstance(jd, dict) else {}
        # Last session's picker state, applied by _restore_ui_state() once the
        # tabs exist.
        ui = data.get("ui_state", {})
        self._saved_ui_state = ui if isinstance(ui, dict) else {}
        if self.eumetsat_key:
            os.environ["EUMETSAT_KEY"] = self.eumetsat_key
        if self.eumetsat_secret:
            os.environ["EUMETSAT_SECRET"] = self.eumetsat_secret
        # Spawned briefing jobs inherit these from the GUI environment.
        if self.anthropic_key:
            os.environ["ANTHROPIC_API_KEY"] = self.anthropic_key
        os.environ["FROSTBYTE_BRIEFING_MODEL"] = self.briefing_model
        os.environ["FROSTBYTE_AI_MODEL"] = self.briefing_model
        # Spawned jobs (discussions, briefings) resolve their engine from this.
        os.environ["FROSTBYTE_AI_BACKEND"] = self.ai_backend
        # Empty means "no preference" — unset rather than export "", which
        # fb_llm would warn about as an unknown model name.
        if self.local_model_name:
            os.environ["FROSTBYTE_LLM_MODEL_NAME"] = self.local_model_name
        else:
            os.environ.pop("FROSTBYTE_LLM_MODEL_NAME", None)

    def _has_eumetsat_creds(self):
        return bool(self.eumetsat_key and self.eumetsat_secret)

    # --- picker-state persistence ------------------------------------------
    # Every combo / switch / station field on the four product tabs is saved on
    # close and re-applied on launch, keyed by tab + where the widget SITS in
    # that tab's layout tree. Settings/Preview/Guides are deliberately excluded
    # (credentials live there).
    #
    # WHY A PATH AND NOT A POSITION. This used to save one flat list per tab and
    # replay it by index, on the assumption that findChildren() hands back the
    # same order every time. It does not. A QTabWidget raises its current page,
    # and raise() moves that page to the END of its parent's children list --
    # so on Satellite & Radar, whose two sub-pages are Satellite and Radar, the
    # capture order flipped with whichever sub-tab happened to be open. Park on
    # Satellite and the snapshot began with the RADAR pickers; switch sub-tabs
    # and the same call returned the satellite ones. Written in one order and
    # replayed in the other, radar's values landed on satellite's widgets: the
    # floater field came back empty, switches flipped, and nothing about it
    # looked like a bug in the tab the user was actually on.
    #
    # Layout item order is not affected by raise(), and neither is a page's
    # index inside a QTabWidget, so the path built from those is the same no
    # matter which sub-tab is showing. Order now decides only the SEQUENCE
    # values are applied in (cascaded combos still need creation order); the
    # key alone decides where each one lands.
    # Mesoanalysis is deliberately NOT in here. It is a browser, not a
    # launcher: it opens on the CONUS 300 mb jet every time, which is where a
    # synoptic look starts, rather than resuming wherever the last session was
    # left. Persisting it also meant the boot-time warm start drew whatever was
    # last selected instead of the chart the tab promises.
    #
    # It is also what made the Roads toggle sticky. Saved state keys a widget
    # by its layout INDEX, the buggy build wrote a file with Roads and Prefetch
    # swapped, and every later launch restored that swap back onto whichever
    # widget now held the slot -- so fixing the ordering could not fix a state
    # file already written against the broken one. Not restoring the tab ends
    # that for good.
    # "Regional Maps" is a _tab_pages KEY now rather than a top-level tab (the
    # launcher lives on as the Mesoanalysis tab's Products view), and it stays
    # in this tuple under its old name on purpose: the saved state file keys
    # every one of that page's widgets under it, and renaming would orphan the
    # lot on the next launch.
    _UI_STATE_TABS = ("State Maps", "Regional Maps",
                      "Satellite & Radar", "Specialty Plots", "Utilities")

    def _ui_state_widgets(self, tab):
        page = self._tab_pages.get(tab)
        if page is None:
            return []
        return [w for w in page.findChildren((QComboBox, QCheckBox, QLineEdit))
                if not isinstance(w, QLineEdit)
                or w.echoMode() == QLineEdit.EchoMode.Normal]

    @staticmethod
    def _ui_state_kind(w):
        """Which of the three saved kinds a widget is. Shared by capture and
        restore so the two can't disagree about what a slot holds."""
        if isinstance(w, QComboBox):
            return "combo"
        return "check" if isinstance(w, QCheckBox) else "line"

    @staticmethod
    def _ui_state_layout_slot(layout, child):
        """Where `child` sits in a layout tree, as a dotted item path ("1.0.3"),
        or None when the layout doesn't hold it. Breadth-first, no recursion:
        a widget belongs to at most one layout item, so the first hit is it."""
        queue = [(layout, "")] if layout is not None else []
        while queue:
            lay, prefix = queue.pop(0)
            for i in range(lay.count()):
                item = lay.itemAt(i)
                if item is None:
                    continue
                if item.widget() is child:
                    return f"{prefix}{i}"
                sub = item.layout()
                if sub is not None:
                    queue.append((sub, f"{prefix}{i}."))
        return None

    @classmethod
    def _ui_state_step(cls, parent, child):
        """One rung of the path: how `child` is identified within `parent`."""
        tag = type(child).__name__
        # A QTabWidget's pages live in a QStackedWidget, and the stack keeps its
        # own item list -- indexOf() is the order the pages were ADDED, which is
        # exactly the thing raise() leaves alone. Name it by tab label where we
        # can: it survives a tab being reordered, and it reads in settings.json.
        if isinstance(parent, QStackedWidget):
            idx = parent.indexOf(child)
            grand = parent.parentWidget()
            if idx >= 0 and isinstance(grand, QTabWidget):
                return f"{tag}@tab:{grand.tabText(idx)}"
            if idx >= 0:
                return f"{tag}@page:{idx}"
        slot = cls._ui_state_layout_slot(parent.layout(), child)
        if slot is not None:
            return f"{tag}@{slot}"
        # Parented but not laid out -- a QTabWidget's own stack, a scroll area's
        # viewport. Nothing raises these, so their order among same-class
        # siblings is stable, and there is usually exactly one of them.
        sibs = [c for c in parent.children() if type(c) is type(child)]
        return f"{tag}@sib:{sibs.index(child) if child in sibs else -1}"

    @classmethod
    def _ui_state_path(cls, w, page):
        """`w`'s identity within `page`, or None if it isn't under it."""
        parts = []
        node = w
        while node is not page:
            parent = node.parentWidget()
            if parent is None or len(parts) > 64:
                return None                   # detached, or a parent loop
            parts.append(cls._ui_state_step(parent, node))
            node = parent
        parts.reverse()
        return "/".join(parts)

    def _ui_state_slots(self, tab):
        """[(widget, key), ...] for one tab, in traversal order.

        The single source of both keys and apply order, so capture and restore
        cannot disagree about either. Keys are unique by construction; the
        counter suffix is a belt-and-braces guard against a future layout that
        somehow produces two identical paths, so a collision costs one widget's
        state instead of silently overwriting another's.
        """
        page = self._tab_pages.get(tab)
        if page is None:
            return []
        slots, seen = [], {}
        for w in self._ui_state_widgets(tab):
            key = self._ui_state_path(w, page)
            if key is None:
                continue
            n = seen.get(key, 0) + 1
            seen[key] = n
            slots.append((w, key if n == 1 else f"{key}~{n}"))
        return slots

    def _capture_ui_state(self):
        state = {}
        for tab in self._UI_STATE_TABS:
            entries = {}
            for w, key in self._ui_state_slots(tab):
                kind = self._ui_state_kind(w)
                if kind == "combo":
                    entries[key] = [kind, w.currentText()]
                elif kind == "check":
                    entries[key] = [kind, bool(w.isChecked())]
                else:
                    entries[key] = [kind, w.text()]
            state[tab] = entries
        return state

    def _restore_ui_state(self):
        """Re-apply last session's pickers, saved on close."""
        self._apply_ui_state(getattr(self, "_saved_ui_state", None) or {})

    def _ui_state_from_positional(self, tab, entries, slots):
        """Read a pre-path snapshot — one flat list per tab, replayed by index.

        Old settings.json files and old presets are full of these. Where the
        order they were written in is trustworthy we honour them, under the
        guards that format shipped with: the count has to match, and so does
        the kind sequence, since moving one checkbox past two others leaves the
        length identical while every value lands one slot off.

        Where it is NOT trustworthy we drop the tab. A tab holding sub-tabs is
        the case this whole rewrite exists for: the list was written in
        whichever order the open sub-tab produced, we cannot tell which that
        was, and a coin-flip between "restored" and "radar's settings pushed
        onto the satellite pickers" is not a coin worth flipping. One launch on
        defaults, then the tab is saved in the new format and it never comes up
        again.
        """
        page = self._tab_pages.get(tab)
        if page is None or page.findChildren(QTabWidget):
            return {}
        if len(entries) != len(slots):
            return {}                         # layout changed since last save
        out = {}
        for (w, key), ent in zip(slots, entries):
            if not isinstance(ent, (list, tuple)) or len(ent) < 2:
                return {}
            if ent[0] != self._ui_state_kind(w):
                return {}
            out[key] = list(ent)
        return out

    def _apply_ui_state(self, saved):
        """Push a captured picker snapshot back onto the widgets.

        Split out of _restore_ui_state so saved presets replay through exactly
        the same code as the last-session restore — including the guards below,
        which is the whole reason not to write a second version of this.
        """
        saved = saved or {}
        for tab in self._UI_STATE_TABS:
            slots = self._ui_state_slots(tab)
            entries = saved.get(tab)
            if isinstance(entries, list):     # snapshot from before the keys
                entries = self._ui_state_from_positional(tab, entries, slots)
            if not isinstance(entries, dict):
                continue
            # Keyed, so a widget that has moved, been added or been removed
            # since the save costs only its own entry — the rest of the tab
            # still restores. What the key can't rule out is a slot that now
            # holds a different class of widget, hence the kind check.
            for w, key in slots:
                ent = entries.get(key)
                if not isinstance(ent, (list, tuple)) or len(ent) < 2:
                    continue
                kind, val = ent[0], ent[1]
                if kind != self._ui_state_kind(w):
                    continue
                try:
                    if kind == "combo" and isinstance(w, QComboBox):
                        # Only restore values still in the menu — cascaded
                        # combos repopulate as earlier ones are set, so the
                        # order slots come back in (creation order) matters
                        # and stale labels are skipped instead of forced.
                        if val and w.findText(str(val)) >= 0:
                            w.setCurrentText(str(val))
                    elif kind == "check" and isinstance(w, QCheckBox):
                        w.setChecked(bool(val))
                    elif kind == "line" and isinstance(w, QLineEdit):
                        if str(val).strip():  # never wipe a prefilled default
                            w.setText(str(val))
                except Exception:
                    continue

    def _save_ui_state(self):
        try:
            self._update_config(ui_state=self._capture_ui_state())
        except Exception:
            pass

    # --- saved presets ------------------------------------------------------
    # A preset is the picker snapshot above, named and kept. The app already
    # restored exactly one of these implicitly (last session's, on launch); all
    # that was missing was letting a forecaster keep more than one and choose
    # between them. Storage and the data model live in fb_recipes.
    def _rebuild_presets_menu(self):
        """Repopulate the ★ Presets menu each time it opens."""
        menu = self._presets_menu
        menu.clear()
        if fb_recipes is None:
            menu.addAction("Presets are unavailable in this build").setEnabled(False)
            return
        act = menu.addAction("Save current setup as a preset…")
        act.triggered.connect(self._save_preset_dialog)
        try:
            presets = fb_recipes.list_presets()
        except Exception as e:                          # noqa: BLE001
            menu.addSeparator()
            menu.addAction(f"Could not read presets: {e}").setEnabled(False)
            return
        if presets:
            menu.addSeparator()
            for p in presets:
                label = p["name"]
                if p.get("product"):
                    label = f"{p['name']}   ·   {p['product']}"
                a = menu.addAction(label)
                a.triggered.connect(
                    lambda _checked=False, n=p["name"]: self._apply_preset(n))
            menu.addSeparator()
            menu.addAction("Manage presets…").triggered.connect(
                self._manage_presets_dialog)
        else:
            menu.addSeparator()
            hint = menu.addAction("No presets yet — set up a product, then save it")
            hint.setEnabled(False)

    def _save_preset_dialog(self):
        if fb_recipes is None:
            return
        # The product name is a label only, so the most recent launch is a good
        # enough guess and beats making the user pick from a list of 60.
        recent = (getattr(self, "_recent_products", None) or [""])[0]
        suggestion = recent or "My setup"
        name, ok = QInputDialog.getText(
            self, "Save preset",
            "Name this setup.\n\nIt saves how every picker on the product tabs "
            "is set right now — station, level, model, region, switches — and "
            "puts it all back when you pick it from ★ Presets.\n\nSaving under "
            "a name that already exists replaces it.",
            text=suggestion)
        if not ok or not name.strip():
            return
        try:
            fb_recipes.upsert_preset(name.strip(), self._capture_ui_state(),
                                     product=recent)
        except Exception as e:                          # noqa: BLE001
            self._error(f"Could not save the preset:\n{e}")
            return
        self._flash_status(f"Preset “{name.strip()}” saved.")

    def _apply_preset(self, name):
        if fb_recipes is None:
            return
        try:
            preset = fb_recipes.get_preset(name)
        except Exception as e:                          # noqa: BLE001
            self._error(f"Could not read that preset:\n{e}")
            return
        if preset is None:
            self._error(f"There is no preset named “{name}” any more.")
            return
        self._apply_ui_state(preset.get("ui_state") or {})
        # Land the user on the product the preset was saved from, so the
        # restored pickers are on screen instead of on a tab they have to go
        # find. Nothing is launched — same rule as the jump-to chips: a click
        # arms a product, it never fires a job.
        product = preset.get("product") or ""
        entry = None
        for e in (getattr(self, "_product_index", None) or []):
            if e.get("title") == product:
                entry = e
                break
        if entry is not None:
            try:
                entry["reveal"](False)
            except Exception:                           # noqa: BLE001
                pass
        self._flash_status(
            f"Preset “{name}” applied — check the settings, then Generate.")

    def _manage_presets_dialog(self):
        """Rename is deliberately absent: saving over a name replaces it, so
        the only operation this needs to add is delete."""
        if fb_recipes is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Manage presets")
        dlg.resize(460, 340)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel("Saved presets. Select one and remove it, or close."))
        lst = QListWidget()
        for p in fb_recipes.list_presets():
            item = QListWidgetItem(
                f"{p['name']}   ·   {p.get('product') or 'no product recorded'}")
            item.setData(Qt.ItemDataRole.UserRole, p["name"])
            lst.addItem(item)
        v.addWidget(lst, 1)

        def _remove():
            item = lst.currentItem()
            if item is None:
                return
            name = item.data(Qt.ItemDataRole.UserRole)
            if QMessageBox.question(dlg, "Remove preset",
                                    f"Remove the preset “{name}”?") \
                    != QMessageBox.StandardButton.Yes:
                return
            try:
                fb_recipes.delete_preset(name)
            except Exception as e:                      # noqa: BLE001
                QMessageBox.warning(dlg, "Presets", f"Could not remove it:\n{e}")
                return
            lst.takeItem(lst.row(item))

        row = _hrow(v)
        row.addWidget(_btn("Remove", _remove, width=110))
        row.addStretch(1)
        close = _btn("Close", dlg.accept, width=90, kind="outline")
        row.addWidget(close)
        dlg.exec()

    def _save_settings(self):
        key = self.settings_key_entry.text().strip()
        secret = self.settings_secret_entry.text().strip()
        self.eumetsat_key = key
        self.eumetsat_secret = secret
        if key:
            os.environ["EUMETSAT_KEY"] = key
        else:
            os.environ.pop("EUMETSAT_KEY", None)
        if secret:
            os.environ["EUMETSAT_SECRET"] = secret
        else:
            os.environ.pop("EUMETSAT_SECRET", None)
        try:
            self._update_config(eumetsat_key=key, eumetsat_secret=secret)
            saved_to = self._config_path()
            self._update_eum_status()
            self._info("Settings saved",
                       f"EUMETSAT credentials saved to:\n{saved_to}\n\n"
                       f"SEVIRI regions are now "
                       f"{'enabled' if self._has_eumetsat_creds() else 'still gated (need both fields)'}.")
        except Exception as e:
            self._error(f"Could not write settings:\n{e}", title="Save failed")

    def _clear_settings(self):
        self.eumetsat_key = ""
        self.eumetsat_secret = ""
        os.environ.pop("EUMETSAT_KEY", None)
        os.environ.pop("EUMETSAT_SECRET", None)
        self.settings_key_entry.clear()
        self.settings_secret_entry.clear()
        try:
            self._update_config(eumetsat_key="", eumetsat_secret="")
        except Exception:
            pass
        self._update_eum_status()

    def _update_eum_status(self):
        if not hasattr(self, "eum_status_label"):
            return
        if self._has_eumetsat_creds():
            self.eum_status_label.setText("EUMETSAT: ✓ key set — SEVIRI regions enabled")
            self.eum_status_label.setStyleSheet(f"color:{C('success')};")
        else:
            self.eum_status_label.setText("EUMETSAT: no key — SEVIRI (Europe/Africa/Mid-East) gated")
            self.eum_status_label.setStyleSheet(f"color:{C('warning')};")

    def setup_guides_tab(self):
        """The Guides tab collects the illustrated 'how do I read this?' reference
        guides — the satellite RGB products plus the Radio Wx chart guide. Each
        button pops a scrollable page view with an Open-PDF button; the guides
        themselves are built by make_rgb_guides.py / make_styled_guides.py. (The
        User Guide and Theory & Math PDFs keep their own buttons on the Jobs
        bar, per Evan's request.)"""
        page = self._tab_pages["Guides"]
        lay = page.layout()

        # --- Weather School (interactive HTML course, opens in the browser) ---
        wcard = QFrame(); wcard.setObjectName("Card")
        wv = QVBoxLayout(wcard)
        wv.setContentsMargins(10, 8, 10, 8)
        wv.addWidget(_section_header(
            "FrostByte Weather School",
            "A free self-paced meteorology course — nine Foundations modules "
            "plus the Math Behind the Weather and Tropical specialty tracks. "
            "No calculus required for the core track. Opens in your web "
            "browser; everything runs locally, no internet needed."))
        wb = _btn("🎓  Open Weather School",
                  lambda _=False: self._open_weather_school(),
                  kind="outline")
        wb.setToolTip("Interactive course page (GUIDES/weather-school.html) — "
                      "opens in your default web browser.")
        wb.setMinimumHeight(38)
        wv.addWidget(wb)

        # The course reads its satellite imagery out of GUIDES/school-img/, so
        # the .html alone is not portable. This folds the JPEGs in as data URIs
        # and hands back one file that opens on a machine with no FrostByte on
        # it — a tablet, a phone, a thumb drive.
        sb = _btn("📦  Save a copy to read anywhere",
                  lambda _=False: self._export_weather_school(),
                  kind="outline")
        sb.setToolTip("Write a single self-contained HTML file — every image "
                      "inlined, no folder needed. Opens in any browser, labs "
                      "and all. Print / PDF works from inside it too.")
        sb.setMinimumHeight(38)
        sb.setEnabled(fb_school_export is not None)
        wv.addWidget(sb)
        lay.addWidget(wcard)

        card = QFrame(); card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 8, 10, 8)
        v.addWidget(_section_header(
            "Satellite RGB Reading Guides",
            "Illustrated, source-faithful guides to reading each multispectral "
            "RGB — the recipe, what every color means, and the common gotchas. "
            "Each opens an in-app page view with an Open-PDF button for the "
            "print/share copy."))

        grid_w = QWidget()
        grid = QGridLayout(grid_w)
        grid.setContentsMargins(0, 6, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        v.addWidget(grid_w)

        # A scannable emoji per guide (falls back to a book for anything new).
        emoji = {"daycloudphase": "☁", "ntmicro": "🌙", "fire": "🔥",
                 "sandwich": "🥪", "airmass": "🌀", "dust": "🏜",
                 "dayconvection": "⛈"}
        for i, (base, title, tip) in enumerate(RGB_GUIDES):
            b = _btn(f"{emoji.get(base, '📖')}  {title}",
                     lambda _=False, base=base, title=title: self._show_guide(base, title),
                     kind="outline")
            b.setToolTip(tip)
            b.setMinimumHeight(38)
            grid.addWidget(b, i // 2, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        lay.addWidget(card)

        # --- Single-band reading guides (make_band_guides.py) ---------------
        # Sixteen guides is too many for the two-column RGB layout, so these
        # get a compact four-column grid keyed by channel number -- it reads
        # as a band picker, which is how you actually reach for one.
        bcard = QFrame(); bcard.setObjectName("Card")
        bv = QVBoxLayout(bcard)
        bv.setContentsMargins(10, 8, 10, 8)
        bv.addWidget(_section_header(
            "Single-Band Reading Guides (ABI 1-16)",
            "One guide per raw ABI channel — what the band measures, the ramp "
            "FrostByte paints it with, and where it feeds the RGB composites. "
            "Every guide renders the same synthetic scene in its own units, so "
            "flipping between two of them compares the BANDS, not the scenes."))

        bgrid_w = QWidget()
        bgrid = QGridLayout(bgrid_w)
        bgrid.setContentsMargins(0, 6, 0, 0)
        bgrid.setHorizontalSpacing(8)
        bgrid.setVerticalSpacing(6)
        bv.addWidget(bgrid_w)

        for i, (num, short, tip) in enumerate(BAND_GUIDES):
            base = f"band{num:02d}"
            title = f"ABI Band {num} — {short}"
            bb = _btn(f"{num:02d}  {short}",
                      lambda _=False, base=base, title=title: self._show_guide(base, title),
                      kind="outline")
            bb.setToolTip(tip)
            bb.setMinimumHeight(34)
            bgrid.addWidget(bb, i // 4, i % 4)
        for c in range(4):
            bgrid.setColumnStretch(c, 1)
        lay.addWidget(bcard)

        # --- Skew-T field guide (standalone PDF, opens in the OS viewer) ---
        scard = QFrame(); scard.setObjectName("Card")
        sv = QVBoxLayout(scard)
        sv.setContentsMargins(10, 8, 10, 8)
        sv.addWidget(_section_header(
            "Skew-T Field Guide",
            "Every panel on the upper-air sounding, numbered and explained — "
            "the traces and parcels, CAPE/CIN, the level markers and effective "
            "inflow bar, the hodograph and its kinematics table, all three "
            "index tables, the four diagnostic panels, and the precip-type and "
            "storm-hazard logic with its actual thresholds. Ends with ordered "
            "severe, winter and aviation checklists."))
        sb = _btn("🌡  Skew-T Sounding (20-page PDF)",
                  lambda _=False: self._open_skewt_guide(),
                  kind="outline")
        sb.setToolTip("Opens GUIDES/skewt_guide.pdf in your PDF viewer — "
                      "illustrated with a real FFC sounding, panel by panel.")
        sb.setMinimumHeight(38)
        sv.addWidget(sb)
        lay.addWidget(scard)

        # --- Radio Wx reading guide (built by make_styled_guides.py) ---
        rcard = QFrame(); rcard.setObjectName("Card")
        rv = QVBoxLayout(rcard)
        rv.setContentsMargins(10, 8, 10, 8)
        rv.addWidget(_section_header(
            "Radio Wx Reading Guide",
            "How to read and apply the radio-weather charts — MUF/foF2 "
            "ceilings, D-RAP blackouts, gray line, the space-weather dashboard "
            "and band conditions, the aurora disc, and VHF/UHF tropo ducting."))
        rb = _btn("📻  Radio Wx Charts (HF · VHF · space weather)",
                  lambda _=False: self._show_guide("radiowx", "Radio Wx Charts"),
                  kind="outline")
        rb.setToolTip("Four-page guide: the propagation chain, each chart's "
                      "reading rules, and the operator's workflow.")
        rb.setMinimumHeight(38)
        rv.addWidget(rb)
        lay.addWidget(rcard)

        # --- Bathymetry reading guide (built by make_styled_guides.py) ---
        bcard = QFrame(); bcard.setObjectName("Card")
        bv = QVBoxLayout(bcard)
        bv.setContentsMargins(10, 8, 10, 8)
        bv.addWidget(_section_header(
            "Bathymetry Reading Guide",
            "How to read the seabed products — spot depths and what the "
            "cross-check tells you, route cross-sections, area statistics and "
            "ruggedness, and why the reported grid cell size decides whether a "
            "depth is a survey or an average."))
        bb = _btn("🌊  Bathymetry (depths · profiles · area statistics)",
                  lambda _=False: self._show_guide("bathy", "Bathymetry"),
                  kind="outline")
        bb.setToolTip("Four-page guide: the three modes, every accepted location "
                      "format, and how ambiguous coordinates are surfaced "
                      "instead of guessed.")
        bb.setMinimumHeight(38)
        bv.addWidget(bb)
        lay.addWidget(bcard)

        # --- Landfall Wind Impacts reading guide (make_tcimpacts_guide.py) ---
        tcard = QFrame(); tcard.setObjectName("Card")
        tv = QVBoxLayout(tcard)
        tv.setContentsMargins(10, 8, 10, 8)
        tv.addWidget(_section_header(
            "Landfall Wind Impacts Reading Guide",
            "How to read the tropical impacts board — the wind-to-severity "
            "ladder, what PEAK, 34-kt onset and CPA each mean, which places "
            "earn a row, and the timing caveat that decides when you actually "
            "have to be finished."))
        tb = _btn("🌀  Landfall Wind Impacts (who gets what wind, and when)",
                  lambda _=False: self._show_guide("tcimpacts",
                                                   "Landfall Wind Impacts"),
                  kind="outline")
        tb.setToolTip("Four-page guide: reading a row, where the numbers come "
                      "from, how places are selected, and what the board does "
                      "NOT cover.")
        tb.setMinimumHeight(38)
        tv.addWidget(tb)
        lay.addWidget(tcard)
        lay.addStretch(1)

    def setup_settings_tab(self):
        page = self._tab_pages["Settings"]
        lay = page.layout()
        frame = QFrame(); frame.setObjectName("Surface")
        frame.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                            f"border:2px solid {C('accent')}; border-radius:8px; }}")
        v = QVBoxLayout(frame); v.setContentsMargins(12, 12, 12, 12)
        title = QLabel("EUMETSAT Data Store credentials")
        title.setStyleSheet("font-size:15px; font-weight:bold;")
        v.addWidget(title)
        desc = QLabel("Required only for SEVIRI imagery (Europe, Africa, Middle East / IODC).\n"
                      "GOES and Himawari work with no key. Get a free account + API key at\n"
                      "https://api.eumetsat.int/api-key  (login via https://eoportal.eumetsat.int).")
        desc.setObjectName("Muted")
        v.addWidget(desc)

        row = _hrow(v)
        lab = QLabel("Consumer Key"); lab.setFixedWidth(120); row.addWidget(lab)
        self.settings_key_entry = _entry(width=420); row.addWidget(self.settings_key_entry, 1)

        row = _hrow(v)
        lab = QLabel("Consumer Secret"); lab.setFixedWidth(120); row.addWidget(lab)
        self.settings_secret_entry = _entry(width=420, password=True)
        row.addWidget(self.settings_secret_entry, 1)

        btns = _hrow(v)
        btns.addWidget(_btn("Save", self._save_settings, width=90))
        clr = _btn("Clear", self._clear_settings, width=90)
        clr.setStyleSheet(f"background:{C('surface_high')};")
        btns.addWidget(clr)
        btns.addStretch(1)
        self._secret_shown = False
        btns.addWidget(_btn("Show secret", self._toggle_secret_visibility, width=110, kind="outline"))

        self.eum_status_label = QLabel("")
        v.addWidget(self.eum_status_label)
        footer = QLabel("Stored locally in plain text in your user config folder; it is your "
                        "personal key and is never bundled with the app.")
        footer.setObjectName("Faint")
        v.addWidget(footer)

        lay.addWidget(frame)

        # --- Anthropic API key (optional) for AI weather briefings ---
        aframe = QFrame(); aframe.setObjectName("Surface")
        aframe.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                             f"border:2px solid {C('accent')}; border-radius:8px; }}")
        av = QVBoxLayout(aframe); av.setContentsMargins(12, 12, 12, 12)
        atitle = QLabel("Anthropic API key  —  AI features (optional)")
        atitle.setStyleSheet("font-size:15px; font-weight:bold;")
        av.addWidget(atitle)
        adesc = QLabel(
            "Optional. Turns on four things:\n"
            "  •  ✨ Explain — Claude reads the product on screen and explains "
            "what's on it, in plain language\n"
            "  •  Ask Claude — describe what you want in Ctrl+K search instead of "
            "naming the product\n"
            "  •  AI weather briefings — click any map → “Weather briefing here” "
            "(works without a key too, from a template)\n"
            "  •  AI storm discussions — a forecaster-style write-up of a tropical "
            "cyclone's track and intensity\n"
            "Get a personal key at https://platform.claude.com  →  API keys "
            "(usage-billed: a briefing or map read is ~a few cents on Opus, well "
            "under a cent on Haiku). This is a developer API key, NOT a Claude "
            "Pro/Max subscription.")
        adesc.setObjectName("Muted")
        av.addWidget(adesc)

        arow = _hrow(av)
        alab = QLabel("API Key"); alab.setFixedWidth(120); arow.addWidget(alab)
        self.settings_anthropic_entry = _entry(width=420, password=True)
        self.settings_anthropic_entry.setPlaceholderText("sk-ant-...")
        arow.addWidget(self.settings_anthropic_entry, 1)

        arow = _hrow(av)
        alab = QLabel("Briefing model"); alab.setFixedWidth(120); arow.addWidget(alab)
        self.settings_model_combo = _combo(list(self._BRIEFING_MODELS),
                                           width=260)
        arow.addWidget(self.settings_model_combo)
        mhint = QLabel("Opus = best · Haiku = cheapest")
        mhint.setObjectName("Muted"); arow.addWidget(mhint)
        arow.addStretch(1)

        abtns = _hrow(av)
        abtns.addWidget(_btn("Save", self._save_anthropic_key, width=90))
        aclr = _btn("Clear", self._clear_anthropic_key, width=90)
        aclr.setStyleSheet(f"background:{C('surface_high')};")
        abtns.addWidget(aclr)
        abtns.addStretch(1)
        self._anthropic_shown = False
        abtns.addWidget(_btn("Show key", self._toggle_anthropic_visibility,
                             width=110, kind="outline"))

        self.anthropic_status_label = QLabel("")
        av.addWidget(self.anthropic_status_label)
        afooter = QLabel("Stored locally in plain text in your user config folder; it is "
                         "your personal key and is never bundled with the app. Each user "
                         "supplies their own — do not share your key.")
        afooter.setObjectName("Faint")
        av.addWidget(afooter)
        lay.addWidget(aframe)

        # --- Local AI model (no key, runs on this machine) ------------------
        lframe = QFrame(); lframe.setObjectName("Surface")
        lframe.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                             f"border:2px solid {C('accent')}; border-radius:8px; }}")
        lv = QVBoxLayout(lframe); lv.setContentsMargins(12, 12, 12, 12)
        ltitle = QLabel("Local AI model  —  no API key, no cost, works offline")
        ltitle.setStyleSheet("font-size:15px; font-weight:bold;")
        lv.addWidget(ltitle)
        ldesc = QLabel(
            "Runs an open-weights model on your own GPU instead of calling "
            "Claude. Once it's downloaded, AI briefings, storm discussions, city "
            "discussions and Ctrl+K search all work with no key and no per-use "
            "cost.\n"
            "  •  Two to choose from: a small fast one (4.9 GB) that lives "
            "entirely on the GPU, or a much smarter 30B mixture-of-experts "
            "model (17.3 GB) that keeps its experts in system RAM — slower per "
            "word, but far better reasoning. Both need ~6 GB of free video "
            "memory; the big one also wants ~24 GB of free system RAM.\n"
            "  •  ✨ Explain still needs Claude — reading a map image is "
            "something these text-only models can't do, whichever you pick\n"
            "  •  Quality is below Claude on long reasoning. If you have a key, "
            "leave the preference on Claude and keep this as the offline fallback.")
        ldesc.setObjectName("Muted")
        lv.addWidget(ldesc)

        lrow = _hrow(lv)
        llab = QLabel("Prefer engine"); llab.setFixedWidth(120); lrow.addWidget(llab)
        self.settings_backend_combo = _combo(list(self._AI_BACKENDS), width=260)
        lrow.addWidget(self.settings_backend_combo)
        bhint = QLabel("Auto = local when there's no key")
        bhint.setObjectName("Muted"); lrow.addWidget(bhint)
        lrow.addStretch(1)

        # Model picker. Two very different models can be installed at once —
        # a small fully-GPU-resident one and a big MoE that keeps its experts
        # in system RAM — so the download button acts on whichever is picked
        # here rather than on a single hardcoded model.
        mrow = _hrow(lv)
        mlab = QLabel("Local model"); mlab.setFixedWidth(120); mrow.addWidget(mlab)
        self._local_model_keys = list(fb_llm.LOCAL_MODELS) if fb_llm else []
        self.local_model_combo = _combo(
            [self._local_model_choice_text(k) for k in self._local_model_keys],
            width=260)
        mrow.addWidget(self.local_model_combo)
        self.local_model_hint = QLabel(""); self.local_model_hint.setObjectName("Muted")
        mrow.addWidget(self.local_model_hint)
        mrow.addStretch(1)

        lbtns = _hrow(lv)
        self.local_model_btn = _btn("Download model", self._download_local_model,
                                    width=190)
        lbtns.addWidget(self.local_model_btn)
        lbtns.addWidget(_btn("Save", self._save_ai_backend, width=90))
        lbtns.addStretch(1)

        self.local_model_status = QLabel("")
        lv.addWidget(self.local_model_status)
        lfooter = QLabel("Stored in the app's llm/ folder. Delete that folder to "
                         "reclaim the space; FrostByte falls back to Claude, or to "
                         "template briefings, without it.")
        lfooter.setObjectName("Faint")
        lv.addWidget(lfooter)
        lay.addWidget(lframe)

        for disp, val in self._AI_BACKENDS.items():
            if val == getattr(self, "ai_backend", "auto"):
                self.settings_backend_combo.setCurrentText(disp)
                break
        self._restore_local_model_combo()
        # Connected AFTER the restore above so init can't fire a save; from
        # here on, picking an engine applies + persists immediately.
        self.settings_backend_combo.currentTextChanged.connect(
            lambda _t: self._save_ai_backend(quiet=True))
        self.local_model_combo.currentIndexChanged.connect(
            lambda _i: self._save_local_model_name())
        self._refresh_local_ai_status()

        # --- Output folder ---------------------------------------------------
        oframe = QFrame(); oframe.setObjectName("Surface")
        oframe.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                             f"border:2px solid {C('accent')}; border-radius:8px; }}")
        ov = QVBoxLayout(oframe); ov.setContentsMargins(12, 12, 12, 12)
        otitle = QLabel("Output folder  —  where your finished maps are filed")
        otitle.setStyleSheet("font-size:15px; font-weight:bold;")
        ov.addWidget(otitle)
        odesc = QLabel(
            "Every rendered map, animation and data file lands here, sorted into "
            "one folder per product and per day.\n"
            "  •  With Preview before saving on (below), a render arrives here "
            "when you press 💾 Save — the Preview deck's 📁 Find my map then "
            "goes straight to it\n"
            "  •  Point it at a big drive, a network share, or a folder your "
            "other software already watches\n"
            "  •  Applies to everything from the next run on — products launched "
            "here, scheduled batches, and command-line runs alike\n"
            "  •  Change it and FrostByte offers to bring the maps already in "
            "the old folder along, keeping every folder and filename as it is\n"
            "  •  Leave it empty for the default folder")
        odesc.setObjectName("Muted")
        ov.addWidget(odesc)

        orow = _hrow(ov)
        olab = QLabel("Save maps to"); olab.setFixedWidth(120); orow.addWidget(olab)
        self.settings_output_entry = _entry(width=420,
                                            text=getattr(self, "output_dir_pref", ""))
        self.settings_output_entry.setPlaceholderText(fb_paths.OUTPUT_DIR)
        orow.addWidget(self.settings_output_entry, 1)
        obrowse = _btn("Browse…", self._browse_output_dir, width=110, kind="outline")
        orow.addWidget(obrowse)

        obtns = _hrow(ov)
        osave = _btn("Save", self._save_output_dir, width=90)
        obtns.addWidget(osave)
        odef = _btn("Use default", self._reset_output_dir, width=120)
        odef.setStyleSheet(f"background:{C('surface_high')};")
        obtns.addWidget(odef)
        obtns.addStretch(1)
        obtns.addWidget(_btn("Open folder", self._open_output_folder, width=130,
                             kind="outline"))
        # Held so a move in progress can lock the panel: changing the folder
        # again halfway through one would leave files in three places.
        self._output_btns = [obrowse, osave, odef]

        self.output_status_label = QLabel("")
        ov.addWidget(self.output_status_label)
        ofooter = QLabel("A folder that stops being reachable — an unplugged drive, "
                         "a share that isn't mounted — falls back to the default "
                         "folder for that run, so a render is never lost.")
        ofooter.setObjectName("Faint")
        ov.addWidget(ofooter)
        lay.addWidget(oframe)
        self._refresh_output_status()

        # --- Preview before saving ------------------------------------------
        vframe = QFrame(); vframe.setObjectName("Surface")
        vframe.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                             f"border:2px solid {C('accent')}; border-radius:8px; }}")
        vv = QVBoxLayout(vframe); vv.setContentsMargins(12, 12, 12, 12)
        vtitle = QLabel("Preview before saving  —  keep the charts you want")
        vtitle.setStyleSheet("font-size:15px; font-weight:bold;")
        vv.addWidget(vtitle)
        vdesc = QLabel(
            "Every chart you generate shows up in the app first, and lands in "
            "your output folder only when you press Save.\n"
            "  •  Renders go to a scratch area while you look at them; the "
            "Preview deck and the pop-out windows work exactly as before\n"
            "  •  💾 Save copies the chart into output/<product>/<date>/ — the "
            "same place, the same filename, as if it had gone straight there\n"
            f"  •  Anything you don't save is swept after {PREVIEW_KEEP_DAYS} "
            "days\n"
            "  •  Turn this off to send every render straight to the output "
            "folder, the way older builds did")
        vdesc.setObjectName("Muted")
        vv.addWidget(vdesc)
        self.preview_first_switch = _switch(
            "Show renders in the app first, save the ones I want")
        self.preview_first_switch.setChecked(self.preview_first)
        vv.addWidget(self.preview_first_switch)

        # Emptying the scratch by hand. The automatic sweep only takes what is
        # already older than PREVIEW_KEEP_DAYS, which is no help to someone who
        # just built forty animations this afternoon and wants the disk back.
        self.scratch_status_label = QLabel("")
        self.scratch_status_label.setObjectName("Muted")
        vv.addWidget(self.scratch_status_label)
        srow = _hrow(vv)
        self._scratch_clear_btn = _btn("Clear scratch now",
                                       self._clear_preview_scratch, width=160,
                                       kind="outline")
        srow.addWidget(self._scratch_clear_btn)
        srow.addStretch(1)
        sfooter = QLabel("Clearing deletes only what you never saved. Charts you "
                         "pressed 💾 Save on are copies in your output folder and "
                         "stay exactly where they are.")
        sfooter.setObjectName("Faint")
        vv.addWidget(sfooter)

        lay.addWidget(vframe)
        # Connected after setChecked so restoring the saved value can't fire a save.
        self.preview_first_switch.toggled.connect(self._save_preview_pref)
        self._refresh_scratch_status()
        # Re-count whenever Settings comes to the front: the number goes stale
        # the moment the next render lands in the scratch.
        self.tabs.currentChanged.connect(
            lambda i: self._refresh_scratch_status()
            if self._tab_name(i) == "Settings" else None)

        # --- Satellite pre-fetch (background cache warming) -----------------
        pframe = QFrame(); pframe.setObjectName("Surface")
        pframe.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                             f"border:2px solid {C('accent')}; border-radius:8px; }}")
        pv = QVBoxLayout(pframe); pv.setContentsMargins(12, 12, 12, 12)
        ptitle = QLabel("Satellite pre-fetch  —  faster animations, more data use")
        ptitle.setStyleSheet("font-size:15px; font-weight:bold;")
        pv.addWidget(ptitle)
        pdesc = QLabel(
            "Satellite animations download one file per frame from NOAA's public "
            "archive. Keeping the newest scans on disk ahead of time is what makes "
            "a loop build in seconds instead of minutes.\n"
            "  •  Runs only while FrostByte is open, roughly every 10 minutes\n"
            "  •  About 70 MB to fill initially, then around 150 MB per hour to "
            "stay current; anything older than 6 hours is deleted automatically\n"
            "  •  Covers the CONUS view from both GOES satellites, water vapor "
            "and clean infrared. Other sectors and bands still download as you "
            "render them\n"
            "  •  Leave this off on a metered, mobile or satellite connection")
        pdesc.setObjectName("Muted")
        pv.addWidget(pdesc)

        self.prefetch_switch = _switch("Pre-fetch satellite imagery in the background")
        self.prefetch_switch.setChecked(self.goes_prefetch_enabled)
        pv.addWidget(self.prefetch_switch)
        self.prefetch_status = QLabel("")
        pv.addWidget(self.prefetch_status)
        pfooter = QLabel("Cached scans live in the app's cache folder and are pruned "
                         "as they age. Turning this off stops the next sweep; it never "
                         "deletes what you've already rendered.")
        pfooter.setObjectName("Faint")
        pv.addWidget(pfooter)
        lay.addWidget(pframe)
        # Connected after setChecked so restoring the saved value can't fire a save.
        self.prefetch_switch.toggled.connect(self._save_prefetch_pref)
        self._refresh_prefetch_status()

        # --- Scheduled batches ----------------------------------------------
        bframe = QFrame(); bframe.setObjectName("Surface")
        bframe.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                             f"border:2px solid {C('accent')}; border-radius:8px; }}")
        bv = QVBoxLayout(bframe); bv.setContentsMargins(12, 12, 12, 12)
        btitle = QLabel("Scheduled batches  —  have the maps waiting for you")
        btitle.setStyleSheet("font-size:15px; font-weight:bold;")
        bv.addWidget(btitle)
        bdesc = QLabel(
            "A batch renders a set of products in order, unattended, on a daily "
            "schedule — the same routine you would otherwise click through "
            "every morning.\n"
            "  •  Run a product the way you want it, then add that run to a batch\n"
            "  •  Give the batch a time; your machine renders it daily and posts "
            "a notification when it's done\n"
            "  •  Results go to your normal output folder\n"
            "  •  The computer has to be on and awake at that time — a run it "
            "sleeps through is skipped, not deferred")
        bdesc.setObjectName("Muted")
        bv.addWidget(bdesc)
        brow = _hrow(bv)
        self.batches_btn = _btn("Manage batches…", self._open_batches_dialog,
                                width=160)
        self.batches_btn.setEnabled(fb_recipes is not None)
        brow.addWidget(self.batches_btn)
        brow.addStretch(1)
        self.batches_status = QLabel("")
        self.batches_status.setObjectName("Faint")
        bv.addWidget(self.batches_status)
        lay.addWidget(bframe)
        self._refresh_batches_status()

        # --- Version, updates and diagnostics -------------------------------
        uframe = QFrame(); uframe.setObjectName("Surface")
        uframe.setStyleSheet(f"QFrame#Surface {{ background:{C('surface')}; "
                             f"border:2px solid {C('accent')}; border-radius:8px; }}")
        uv = QVBoxLayout(uframe); uv.setContentsMargins(12, 12, 12, 12)
        utitle = QLabel("About, updates and diagnostics")
        utitle.setStyleSheet("font-size:15px; font-weight:bold;")
        uv.addWidget(utitle)

        running = (fb_version.version() if fb_version else None) or "unknown"
        vlab = QLabel(f"FrostByte {running} (Beta)")
        vlab.setStyleSheet("font-weight:bold;")
        uv.addWidget(vlab)

        udesc = QLabel(
            "This beta isn't code-signed, so no app store or updater will tell "
            "you when a new build lands. FrostByte can check its own releases "
            "page instead — it reads the latest version number and links you to "
            "it. It never downloads or installs anything on its own.")
        udesc.setWordWrap(True)
        udesc.setObjectName("Muted")
        uv.addWidget(udesc)

        self.update_check_switch = _switch("Check for a newer version at startup")
        self.update_check_switch.setChecked(self.update_check_enabled)
        self.update_check_switch.setEnabled(fb_updates is not None)
        uv.addWidget(self.update_check_switch)

        urow = _hrow(uv)
        self.update_now_btn = _btn("Check now", self._check_updates_clicked,
                                   width=130)
        self.update_now_btn.setEnabled(fb_updates is not None)
        urow.addWidget(self.update_now_btn)
        urow.addWidget(_btn("Open releases page",
                            lambda: webbrowser.open(
                                fb_updates.releases_url() if fb_updates
                                else "https://github.com"),
                            width=170, kind="outline"))
        urow.addStretch(1)
        self.update_status_label = QLabel("")
        self.update_status_label.setObjectName("Muted")
        uv.addWidget(self.update_status_label)

        ddesc = QLabel(
            "\nIf something goes wrong and you want to report it, this collects "
            "what someone would need to work out why — your version, this "
            "machine's setup, and the logs of the jobs open in the app — into "
            "one zip file. Your API keys are replaced with a note that a key was "
            "present. Nothing is sent anywhere; you choose where the file goes "
            "and who sees it.")
        ddesc.setWordWrap(True)
        ddesc.setObjectName("Muted")
        uv.addWidget(ddesc)
        drow = _hrow(uv)
        self.diag_btn = _btn("Export diagnostics…", self._export_diagnostics,
                             width=180)
        self.diag_btn.setEnabled(fb_diag is not None)
        drow.addWidget(self.diag_btn)
        drow.addStretch(1)
        lay.addWidget(uframe)
        # Connected after setChecked so restoring the saved value can't fire a save.
        self.update_check_switch.toggled.connect(self._save_update_check_pref)

        lay.addStretch(1)

        if self.eumetsat_key:
            self.settings_key_entry.setText(self.eumetsat_key)
        if self.eumetsat_secret:
            self.settings_secret_entry.setText(self.eumetsat_secret)
        self._update_eum_status()
        if self.anthropic_key:
            self.settings_anthropic_entry.setText(self.anthropic_key)
        # Select the saved model (fall back to the first option).
        for disp, mid in self._BRIEFING_MODELS.items():
            if mid == self.briefing_model:
                self.settings_model_combo.setCurrentText(disp)
                break
        self._update_anthropic_status()

    def _toggle_secret_visibility(self):
        self._secret_shown = not getattr(self, "_secret_shown", False)
        self.settings_secret_entry.setEchoMode(
            QLineEdit.EchoMode.Normal if self._secret_shown else QLineEdit.EchoMode.Password)

    # ----------------------------------------------------------------------
    # Anthropic API key (optional) — AI weather briefings
    # ----------------------------------------------------------------------
    _BRIEFING_MODELS = {
        "Claude Opus 5 (best)": "claude-opus-5",
        "Claude Opus 4.8": "claude-opus-4-8",
        "Claude Sonnet 5 (balanced)": "claude-sonnet-5",
        "Claude Haiku 4.5 (cheapest)": "claude-haiku-4-5",
    }

    # Which engine text features should prefer. "Auto" is deliberately
    # local-first: it is free and offline, and a user who has paid for a key
    # can say so explicitly rather than being billed by default.
    _AI_BACKENDS = {
        "Auto — local if installed, else Claude": "auto",
        "Local model only (free, offline)": "local",
        "Claude only (best quality)": "claude",
    }

    def _refresh_local_ai_status(self):
        """Status line + button state for the local-model box."""
        if not hasattr(self, "local_model_status"):
            return
        if fb_llm is None:
            self.local_model_status.setText(
                "Local AI is unavailable in this install.")
            self.local_model_btn.setEnabled(False)
            return
        # No engine binary for this OS: say so honestly instead of offering a
        # 4.9 GB download that lands next to nothing that can run it. This is
        # the Windows build's normal state — the .exe ships Claude-only, and
        # the local engine is a Linux-desktop opt-in.
        if not fb_llm.server_bin():
            plat = (" on Windows" if (fb_platform and fb_platform.IS_WINDOWS)
                    else "")
            self.local_model_status.setText(
                f"The local AI engine isn't bundled{plat}. Use an Anthropic API "
                "key above for the AI features, or install llama-server "
                "yourself and restart.")
            self.local_model_btn.setEnabled(False)
            self.local_model_btn.setText("Engine not installed")
            return
        busy = bool(getattr(self, "_local_dl_running", False))
        have_bin = bool(fb_llm.server_bin())
        mdl = fb_llm.model_path()
        # The button acts on the PICKED model, which is not necessarily the one
        # currently serving: picking the 30B on a box that only has the 8B is
        # exactly how you get to "Download".
        sel = self._selected_local_model()
        sel_spec = fb_llm.LOCAL_MODELS.get(sel) if sel else None
        sel_have = bool(sel_spec) and os.path.isfile(
            os.path.join(fb_llm.MODEL_DIR, sel_spec["file"]))
        if sel_spec:
            self.local_model_hint.setText(sel_spec["blurb"])
        # Keep the combo's "not installed" suffixes truthful after a download.
        for i, k in enumerate(getattr(self, "_local_model_keys", [])):
            txt = self._local_model_choice_text(k)
            if self.local_model_combo.itemText(i) != txt:
                self.local_model_combo.setItemText(i, txt)

        if busy:
            pass                                  # progress text owns the label
        elif not have_bin:
            self.local_model_status.setText(
                "The llama.cpp runtime isn't bundled in this install, so the "
                "local model can't run here.")
        elif mdl:
            gpu = next((f"{n} ({t} MiB)" for _i, n, t in fb_llm.list_devices()
                        if _i == fb_llm.pick_device()), "CPU")
            state = "loaded and ready" if fb_llm.server_healthy() else "not loaded"
            extra = ""
            if sel_spec and not sel_have:
                extra = (f"\n{sel_spec['label']} is selected but not downloaded "
                         f"— {os.path.basename(mdl)} answers until it is.")
            self.local_model_status.setText(
                f"Installed: {os.path.basename(mdl)}  ·  {state}  ·  GPU: {gpu}\n"
                f"Text features will use: {fb_llm.engine_label('text')}{extra}")
        else:
            self.local_model_status.setText(
                "Not installed. Download it to use the AI features without an "
                "API key.")
        # Frozen mid-download: the worker captured which model it is fetching,
        # so letting the picker move would only desync the labels from it.
        self.local_model_combo.setEnabled(not busy)
        self.local_model_btn.setEnabled(
            not busy and have_bin and not sel_have)
        self.local_model_btn.setText(
            "Downloading…" if busy else
            ("Installed" if sel_have else
             "Download  ({:.1f} GB)".format(sel_spec["download_gb"])
             if sel_spec else "Download model"))

    def _download_local_model(self):
        """Fetch the local weights on a worker thread, with progress."""
        if fb_llm is None or getattr(self, "_local_dl_running", False):
            return
        self._local_dl_running = True
        self._refresh_local_ai_status()

        def _progress(done, total):
            # Emitted from the worker thread — sig_invoke queues it back onto
            # the GUI thread, which is the only place a widget may be touched.
            pct = 100.0 * done / total
            self.sig_invoke.emit(lambda: self.local_model_status.setText(
                f"Downloading…  {pct:.1f}%   "
                f"({done / 1e9:.2f} / {total / 1e9:.2f} GB)"))

        key = self._selected_local_model()
        spec = fb_llm.LOCAL_MODELS.get(key) if key else None

        def _work():
            return fb_llm.fetch_model(progress=_progress, name=key)

        def _done(path):
            self._local_dl_running = False
            if path:
                self._refresh_local_ai_status()
                # The MoE model is a different performance animal and saying so
                # up front beats a support question about why it got slower.
                slow = bool(spec and spec.get("args"))
                self._info("Local AI model ready",
                           f"{spec['label'] if spec else 'The local AI model'} "
                           "is installed. AI features now work without an API "
                           "key.\n\n"
                           + ("It keeps its experts in system RAM, so it is a "
                              "good deal slower per word than the small model "
                              "but reasons much better. Expect the first "
                              "request to take a while as it loads."
                              if slow else
                              "The first request takes a few seconds while the "
                              "model loads onto the GPU; after that it stays "
                              "resident and answers in about two seconds."))
            else:
                self.local_model_status.setText(
                    "Download failed — check your connection and try again.")
                self._refresh_local_ai_status()
            self._refresh_ai_controls()

        self._run_ai(_work, _done)

    def _local_model_choice_text(self, key):
        """One combo line: label, download size, and whether it's here yet."""
        spec = fb_llm.LOCAL_MODELS[key]
        have = os.path.isfile(os.path.join(fb_llm.MODEL_DIR, spec["file"]))
        return "{}  ({:.1f} GB{})".format(
            spec["label"], spec["download_gb"],
            "" if have else ", not installed")

    def _selected_local_model(self):
        """The LOCAL_MODELS key the combo is showing, or None."""
        i = self.local_model_combo.currentIndex()
        keys = getattr(self, "_local_model_keys", [])
        return keys[i] if 0 <= i < len(keys) else None

    def _restore_local_model_combo(self):
        """Point the combo at the saved choice, or at whatever fb_llm would
        pick on its own when nothing is saved — so the control always shows
        the model that would actually answer."""
        keys = getattr(self, "_local_model_keys", [])
        if not keys:
            return
        want = getattr(self, "local_model_name", "") or fb_llm.local_model_key()
        if want in keys:
            self.local_model_combo.setCurrentIndex(keys.index(want))

    def _save_local_model_name(self):
        """Persist the local-model choice and apply it to spawned jobs.

        Selecting a model that is not downloaded yet is allowed and is the
        normal way to reach the Download button — fb_llm falls back to an
        installed one until the weights land, and warns rather than failing.
        """
        key = self._selected_local_model()
        if key is None:
            return
        self.local_model_name = key
        os.environ["FROSTBYTE_LLM_MODEL_NAME"] = key
        try:
            self._update_config(local_model_name=key)
        except Exception as e:                            # noqa: BLE001
            self._error(f"Could not save the setting: {e}")
            return
        self._refresh_local_ai_status()
        self._refresh_ai_controls()

    def _save_ai_backend(self, _arg=None, quiet=False):
        """Persist the engine preference and apply it without a restart.

        Wired to BOTH the combo's currentTextChanged (quiet — picking an
        engine simply takes effect; before 2026-07-30 the choice silently
        reverted on relaunch unless the separate Save button was also
        clicked) and the Save button (a confirmation dialog)."""
        disp = self.settings_backend_combo.currentText()
        val = self._AI_BACKENDS.get(disp, "auto")
        self.ai_backend = val
        os.environ["FROSTBYTE_AI_BACKEND"] = val
        try:
            self._update_config(ai_backend=val)
        except Exception as e:                            # noqa: BLE001
            self._error(f"Could not save the setting: {e}")
            return
        self._refresh_local_ai_status()
        self._refresh_ai_controls()
        if not quiet:
            self._info("AI engine updated", f"AI engine preference saved: {disp}")

    def _save_prefetch_pref(self, on):
        """Persist the pre-fetch toggle and start/stop the worker immediately.

        Turning it ON starts a sweep right away rather than waiting out the
        first interval, so the checkbox visibly does something. Turning it OFF
        sets the stop flag, which the worker polls between files -- an in-flight
        sweep abandons its remaining downloads instead of running to completion
        on a connection the user just said not to use."""
        on = bool(on)
        self.goes_prefetch_enabled = on
        try:
            self._update_config(goes_prefetch_enabled=on)
        except Exception as e:                            # noqa: BLE001
            self._error(f"Could not save the setting: {e}")
            return
        if on:
            self._start_prefetch_worker()
        else:
            self._prefetch_stop.set()
        self._refresh_prefetch_status()

    def _save_preview_pref(self, on):
        """Preview-first switch. Takes effect on the NEXT run — a job already
        in flight keeps writing where it was told to, and results already in
        the deck keep whatever Save state they have."""
        on = bool(on)
        self.preview_first = on
        try:
            self._update_config(preview_first=on)
        except Exception as e:                            # noqa: BLE001
            self._error(f"Could not save the setting: {e}")
            return
        self._update_deck_nav()
        self._flash_status(
            "Renders will show in the app first — press 💾 Save to keep one."
            if on else
            "Renders will go straight to your output folder.")

    # --- output folder (Settings) ------------------------------------------
    # The setting itself lives in settings.json and is read by fb_paths, not by
    # the GUI, so it reaches every product the same way however it was started.
    # What these do is validate the pick, persist it, and re-resolve the root so
    # the change lands on the next run instead of the next launch.
    def _browse_output_dir(self):
        start = self.settings_output_entry.text().strip() or fb_paths.OUTPUT_DIR
        picked = QFileDialog.getExistingDirectory(
            self, "Choose where to save your maps", start)
        if picked:
            self.settings_output_entry.setText(picked)
            self._save_output_dir()

    def _save_output_dir(self):
        """File finished maps under the folder in the field (empty = default).

        The folder is checked HERE, where there is someone to tell, rather than
        at the end of a ten-minute animation with nowhere to put the result."""
        raw = self.settings_output_entry.text().strip()
        picked = os.path.abspath(os.path.expanduser(raw)) if raw else ""
        if picked:
            try:
                os.makedirs(picked, exist_ok=True)
            except OSError as e:                          # noqa: BLE001
                self._error(f"Could not use that folder:\n{picked}\n\n{e}",
                            title="Output folder")
                return
            if not os.access(picked, os.W_OK):
                self._error(f"FrostByte can't write to:\n{picked}\n\n"
                            "Pick a folder you own, or fix its permissions.",
                            title="Output folder")
                return
            if self._is_preview_path(picked):
                self._error(
                    "That's FrostByte's preview scratch, which is swept "
                    f"automatically — maps filed there would be deleted after "
                    f"{PREVIEW_KEEP_DAYS} days. Pick another folder.",
                    title="Output folder")
                return
        try:
            self._update_config(output_dir=picked)
        except Exception as e:                            # noqa: BLE001
            self._error(f"Could not save the setting: {e}")
            return
        was = fb_paths.OUTPUT_DIR
        self.output_dir_pref = picked
        now = fb_paths.refresh_output_dir()
        self.settings_output_entry.setPlaceholderText(now)
        self._refresh_output_status()
        self._flash_status(f"Maps will be saved to {now}")
        # Normally the folder we might move FROM is the one we just left. When
        # an earlier change could not offer the move yet (a render was running),
        # that folder is remembered instead, so pressing Save again once the
        # jobs finish still brings the maps over — which is exactly what that
        # message told the user to do.
        src = getattr(self, "_pending_move_from", "") or was
        self._pending_move_from = ""
        if os.path.abspath(src) != os.path.abspath(now):
            self._offer_output_migration(src, now)

    def _reset_output_dir(self):
        """Back to the folder FrostByte picks on its own."""
        self.settings_output_entry.clear()
        self._save_output_dir()

    # --- moving what the old folder already holds ---------------------------
    # Changing the folder only redirects what comes NEXT, which leaves a user's
    # maps split across two places. So the change offers to bring the old ones
    # along. It is an offer and never a default: a move is the one thing here
    # that touches files someone already has, so it happens on a Yes and on
    # nothing else.
    _MIGRATE_SCAN_SECONDS = 2.0     # cap on the "how much is there" walk

    @staticmethod
    def _fmt_bytes(n):
        for unit, size in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
            if n >= size:
                return f"{n / size:.1f} {unit}"
        return f"{n} bytes"

    @classmethod
    def _scan_tree(cls, root):
        """(files, bytes, complete) for everything under `root`.

        Time-capped: a folder on a slow network share must not freeze the
        window while it is counted. `complete` False means the dialog says
        "at least" rather than a number it did not finish earning."""
        files = total = 0
        deadline = time.time() + cls._MIGRATE_SCAN_SECONDS
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                files += 1
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    pass
            if time.time() > deadline:
                return files, total, False
        return files, total, True

    @staticmethod
    def _nested(a, b):
        """True if either path contains the other (or they are the same)."""
        a, b = os.path.abspath(a), os.path.abspath(b)
        try:
            return os.path.commonpath([a, b]) in (a, b)
        except ValueError:                   # different drive on Windows
            return False

    def _offer_output_migration(self, old_root, new_root):
        """Ask whether to bring the maps in `old_root` over to `new_root`."""
        if not os.path.isdir(old_root) or self._nested(old_root, new_root):
            # Nested roots have no sane move: the destination is inside the
            # source (it would swallow itself) or the reverse.
            return
        # A folder full of the user's own things is not FrostByte's to empty.
        # Reachable only by typing one of these in by hand — the default output
        # folder is Documents/FrostByte, never Documents itself — but one Yes
        # would rearrange somebody's whole home directory, so it is not offered.
        home = os.path.expanduser("~")
        personal = {os.path.abspath(home)}
        for sub in ("Documents", "Desktop", "Downloads", "Pictures"):
            personal.add(os.path.abspath(os.path.join(home, sub)))
        try:
            from platformdirs import user_documents_dir
            personal.add(os.path.abspath(user_documents_dir()))
        except Exception:                                 # noqa: BLE001
            pass
        if os.path.abspath(old_root) in personal:
            self._flash_status(
                f"Maps will be saved to {new_root} — what's already in "
                f"{old_root} was left alone.")
            return
        # A render in flight is still writing into the old folder; moving it out
        # from under the job would land half a product in each place.
        if [c for c in getattr(self, "_job_cards", [])
                if not getattr(c, "done", True) and not getattr(c, "cancelled", False)]:
            self._pending_move_from = old_root        # so Save can pick it up later
            self._info("Maps stay put for now",
                       f"New maps will go to:\n{new_root}\n\nThere are jobs "
                       f"running, so the maps already in:\n{old_root}\nwere "
                       "left where they are. Save the folder again once the "
                       "jobs finish to move them over.")
            return
        files, total, complete = self._scan_tree(old_root)
        if not files:
            return                            # nothing there to bring along
        count = f"{files:,}" if complete else f"at least {files:,}"
        size = ("" if not total else
                f" ({self._fmt_bytes(total)}{'' if complete else '+'})")
        if QMessageBox.question(
                self, "Move your existing maps?",
                f"{count} file{'' if files == 1 else 's'}{size} are in your old "
                f"output folder:\n{old_root}\n\nMove them to the new one?\n"
                f"{new_root}\n\nFolders and filenames are kept exactly as they "
                "are. Anything already in the new folder under the same name is "
                "left alone — nothing is overwritten.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            self._flash_status(f"Left them in {old_root}. New maps go to {new_root}.")
            return
        self._start_output_migration(old_root, new_root, files)

    def _start_output_migration(self, old_root, new_root, expected):
        """Move the old folder's contents on a worker thread, with progress."""
        self._output_move_running = True      # closeEvent asks before killing it
        for b in getattr(self, "_output_btns", []):
            b.setEnabled(False)
        self.output_status_label.setText(f"Moving 0 of {expected:,} files…")

        def _progress(done):
            self.sig_invoke.emit(lambda: self.output_status_label.setText(
                f"Moving {done:,} of {expected:,} files…"))

        def _work():
            try:
                return self._move_tree(old_root, new_root, progress=_progress)
            except Exception as e:                        # noqa: BLE001
                return e

        def _done(result):
            self._output_move_running = False
            for b in getattr(self, "_output_btns", []):
                b.setEnabled(True)
            self._refresh_output_status()
            if isinstance(result, Exception):
                self._error(f"Could not move your maps:\n{result}\n\nThey are "
                            f"still in {old_root}.", title="Output folder")
                return
            moved, skipped, failed = result
            note = f"Moved {moved:,} file{'' if moved == 1 else 's'} to {new_root}."
            if skipped:
                note += (f"  {skipped:,} were already there under the same name "
                         "and were left as they were.")
            if failed:
                note += (f"  {failed:,} could not be moved and are still in "
                         f"{old_root}.")
            self._flash_status(note)
            # A clean move speaks for itself on the status strip. One that left
            # something behind gets a dialog, because "some of your maps are
            # still in the old folder" is not a line to miss.
            if skipped or failed:
                self._info("Maps moved", note)

        def _thread():
            result = _work()
            self.sig_invoke.emit(lambda: _done(result))

        threading.Thread(target=_thread, daemon=True).start()

    @staticmethod
    def _move_tree(src_root, dst_root, progress=None):
        """Move everything under `src_root` into the matching place under
        `dst_root`. Returns (moved, skipped, failed).

        File by file rather than one shutil.move per top-level folder, because
        the destination usually already holds some of the same
        <product>/<YYYYMMDD>/ folders and shutil.move refuses a directory that
        exists. A name already taken at the destination is SKIPPED, never
        overwritten — the file someone already has in the new folder is the one
        they kept, and a move must not be able to destroy it.

        Interrupting this loses nothing. Within a filesystem each file is a
        rename, which either happened or did not; across filesystems shutil.move
        is copy-then-unlink, so a hard kill mid-file can leave the same file in
        both folders — a duplicate to delete, never a hole. That is the right
        way round for the failure, and it is why closeEvent asks before ending a
        move rather than just letting the daemon thread die."""
        moved = skipped = failed = 0
        last = 0.0
        for dirpath, dirnames, filenames in os.walk(src_root):
            rel = os.path.relpath(dirpath, src_root)
            dst_dir = dst_root if rel == os.curdir else os.path.join(dst_root, rel)
            try:
                os.makedirs(dst_dir, exist_ok=True)
            except OSError:
                failed += len(filenames)
                dirnames[:] = []              # its children are unreachable too
                continue
            for name in filenames:
                src = os.path.join(dirpath, name)
                dst = os.path.join(dst_dir, name)
                if os.path.exists(dst):
                    skipped += 1
                    continue
                try:
                    shutil.move(src, dst)
                    moved += 1
                except (OSError, shutil.Error):
                    failed += 1
            if progress and time.time() - last > 0.3:
                last = time.time()
                progress(moved)
        # Sweep up the folders the files left behind, deepest first. The root
        # itself stays: other things expect an output folder to exist, and
        # deleting a directory the user pointed us at is not ours to do.
        for dirpath, _dirnames, _filenames in os.walk(src_root, topdown=False):
            if os.path.abspath(dirpath) == os.path.abspath(src_root):
                continue
            try:
                os.rmdir(dirpath)
            except OSError:
                pass                          # not empty, or not ours to remove
        if progress:
            progress(moved)
        return moved, skipped, failed

    def _refresh_output_status(self):
        """Say where maps are actually going — which is not always what the
        field says, so the label reports the resolved root, not the wish."""
        lbl = getattr(self, "output_status_label", None)
        if lbl is None:
            return
        now = fb_paths.OUTPUT_DIR
        picked = getattr(self, "output_dir_pref", "")
        if not picked:
            lbl.setText(f"Using the default folder:  {now}")
        elif os.path.abspath(picked) == os.path.abspath(now):
            lbl.setText(f"Maps are being saved to  {now}")
        elif getattr(fb_paths, "_ENV_OUTPUT", ""):
            # Someone set FROSTBYTE_OUTPUT in a shell or a launcher on purpose;
            # an explicit env override outranks the stored preference.
            lbl.setText(f"FROSTBYTE_OUTPUT is set in this session's environment, "
                        f"so it wins — maps are going to {now}, not {picked}.")
        else:
            lbl.setText(f"{picked} can't be reached right now, so maps are going "
                        f"to the default folder ({now}) until it comes back.")

    # --- scheduled batches (Settings) --------------------------------------
    def _open_batches_dialog(self):
        if fb_recipes is None:
            return
        ManageBatchesDialog(self).exec()
        self._refresh_batches_status()

    def _refresh_batches_status(self):
        lbl = getattr(self, "batches_status", None)
        if lbl is None:
            return
        if fb_recipes is None:
            lbl.setText("Batches are unavailable in this build.")
            return
        try:
            batches = fb_recipes.list_batches()
        except Exception:                                 # noqa: BLE001
            lbl.setText("Could not read your saved batches.")
            return
        if not batches:
            lbl.setText("No batches yet.")
            return
        scheduled = [b for b in batches if isinstance(b.get("schedule"), dict)]
        lbl.setText("{} batch{} saved, {} on a schedule.".format(
            len(batches), "" if len(batches) == 1 else "es", len(scheduled)))

    # --- update check ------------------------------------------------------
    def _save_update_check_pref(self, on):
        on = bool(on)
        self.update_check_enabled = on
        try:
            self._update_config(update_check_enabled=on)
        except Exception as e:                            # noqa: BLE001
            self._error(f"Could not save the setting: {e}")
            return
        self._flash_status("FrostByte will check for new versions at startup."
                           if on else
                           "Version checks are off. You can still check by hand.")

    def _start_update_check(self, announce=False):
        """Ask the releases page whether there is anything newer, off-thread.

        `announce` is False at startup — a check nobody asked for reports only
        when it has news, and says nothing at all when it fails. Pressing Check
        now sets it True, because a button that gives no feedback reads as
        broken.
        """
        if fb_updates is None:
            return
        if announce and getattr(self, "update_status_label", None) is not None:
            self.update_status_label.setText("Checking…")

        def _work():
            try:
                found = fb_updates.check()
                err = None
            except Exception as e:                        # noqa: BLE001
                found, err = None, e
            # Back onto the GUI thread: everything below touches widgets.
            self.sig_invoke.emit(lambda: self._on_update_result(found, err, announce))

        threading.Thread(target=_work, daemon=True).start()

    def _on_update_result(self, found, err, announce):
        lbl = getattr(self, "update_status_label", None)
        if found:
            msg = f"Version {found['version']} is available."
            if lbl is not None:
                lbl.setText(msg + "  Open the releases page to get it.")
            self._flash_status(msg + "  See Settings → About.")
            # A modal on launch would be an interruption; the user asked for
            # this one, so answer it in the same breath.
            if announce:
                box = QMessageBox(self)
                box.setWindowTitle("Update available")
                box.setText(f"FrostByte {found['version']} is available.\n\n"
                            f"You're running "
                            f"{(fb_version.version() if fb_version else None) or 'an unknown version'}.")
                box.setInformativeText(
                    "Downloads are on the releases page. Your settings, "
                    "presets and rendered maps are kept when you install over "
                    "the top.")
                open_btn = box.addButton("Open releases page",
                                         QMessageBox.ButtonRole.AcceptRole)
                box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
                box.exec()
                if box.clickedButton() is open_btn:
                    webbrowser.open(found["url"])
            return
        if not announce:
            return                # startup: silence is the correct answer
        if lbl is not None:
            # Never claim "up to date" on a failed check — fb_updates returns
            # None for both, and telling someone they are current when we could
            # not reach GitHub is the one wrong answer available here.
            lbl.setText(
                "Could not reach the releases page — check again later."
                if err is not None else
                "No newer version found. (If the check couldn't reach GitHub, "
                "it says nothing rather than guessing.)")

    def _check_updates_clicked(self):
        self._start_update_check(announce=True)

    # --- diagnostics bundle -------------------------------------------------
    def _collect_job_logs(self):
        """(title, log text) for every job card still on screen — the part of a
        bug report that actually says what went wrong."""
        out = []
        for card in list(getattr(self, "_job_cards", []) or []):
            try:
                title = card.title_label.text() if hasattr(card, "title_label") \
                    else getattr(card, "_dur_key", "job")
                text = card.log.toPlainText() if hasattr(card, "log") else ""
            except Exception:                             # noqa: BLE001
                continue
            out.append((title, text))
        return out

    def _export_diagnostics(self):
        if fb_diag is None:
            return
        default = os.path.join(os.path.expanduser("~"), fb_diag.default_filename())
        path, _ = QFileDialog.getSaveFileName(
            self, "Save diagnostics bundle", default, "Zip archive (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        logs = self._collect_job_logs()
        try:
            fb_diag.write_bundle(
                path, job_logs=logs,
                extra=f"jobs open in the app: {len(logs)}")
        except Exception as e:                            # noqa: BLE001
            self._error(f"Could not write the diagnostics file:\n{e}")
            return
        self._info(
            "Diagnostics saved",
            f"Saved to:\n{path}\n\nIt contains your version and system details, "
            f"your settings with every API key redacted, and {len(logs)} job "
            f"log(s). Nothing was sent anywhere — open it and look before you "
            f"pass it on.")

    def _export_weather_school(self):
        """Write the one-file copy of the course wherever the user wants it."""
        if fb_school_export is None:
            return
        default = os.path.join(os.path.expanduser("~"),
                               fb_school_export.default_filename())
        path, _ = QFileDialog.getSaveFileName(
            self, "Save the Weather School", default, "Web page (*.html)")
        if not path:
            return
        if not path.lower().endswith((".html", ".htm")):
            path += ".html"
        try:
            written = fb_school_export.write_portable(path)
        except Exception as e:                        # noqa: BLE001
            self._error(f"Could not write the course file:\n{e}")
            return
        mb = os.path.getsize(written) / 1e6
        self._info(
            "Weather School saved",
            f"Saved to:\n{written}\n\n{mb:.1f} MB, and that is the whole "
            f"course — every lesson, every lab, every image inside the one "
            f"file. Copy it anywhere and open it in a browser; nothing else "
            f"needs to come with it, and it never touches the network.")

    def _refresh_prefetch_status(self):
        lbl = getattr(self, "prefetch_status", None)
        if lbl is None:
            return
        if not self.goes_prefetch_enabled:
            lbl.setText("Off — satellite frames download as you render them.")
            return
        try:
            import fb_goes_cache
            n = fb_goes_cache.cache_size_bytes()
            sz = f"{n/1e9:.1f} GB" if n >= 1e9 else f"{n/1e6:.0f} MB"
            lbl.setText(f"On — warming in the background. Cache holds {sz}.")
        except Exception:                                 # noqa: BLE001
            lbl.setText("On — warming in the background.")

    def _start_prefetch_worker(self):
        """Background cache warmer: one sweep now, then every 10 minutes.

        The installed app ships goes_prefetch.py but no cron to drive it, so
        without this the GOES half of the cache is read-only there and every
        installed render streams each frame live (the dev box gets its speedup
        from a crontab that only exists on the dev box). A daemon thread here
        gives installed users the same warm cache on every platform, which a
        systemd timer could not do for Windows.

        Deliberately leaner than the dev crontab: CONUS only, no --rgb, 6
        frames, and WV + clean IR only. The heavy full-disk + RGB profile the
        cron runs is ~1.5 GB/h per bird, which is not a reasonable default to
        put on someone else's connection -- the CLI still takes the full flag
        set for anyone who wants it.

        C02 is left out for the same reason FD_BANDS omits it: visible is 0.5 km
        where the IR bands are 2 km, so it dominates the bill. Measured on a
        real sweep, 6 CONUS C02 frames are 282 MB against ~18 MB for C09 --
        including it would put this near 1 GB/h and make the number quoted in
        Settings a lie."""
        if getattr(self, "_prefetch_thread", None) and self._prefetch_thread.is_alive():
            return                        # already running; toggle is idempotent
        self._prefetch_stop.clear()

        def _work():
            while not self._prefetch_stop.is_set():
                try:
                    from goes_prefetch import prefetch_once
                    prefetch_once(sides='east,west', sectors='conus',
                                  bands='09,14', frames=6, window_hours=2,
                                  prune_hours=6.0, rgb=False,
                                  should_stop=self._prefetch_stop.is_set)
                except Exception as e:                    # noqa: BLE001
                    # Never let a warm failure surface as a dialog or kill the
                    # thread -- the cache is an optimization, and the render
                    # path falls back to live S3 on every miss.
                    logging.warning(f"satellite pre-fetch sweep skipped: {e}")
                # Interruptible sleep: Event.wait returns as soon as the user
                # unticks the box, so shutdown is immediate, not up to 10 min.
                self._prefetch_stop.wait(600)

        self._prefetch_thread = threading.Thread(target=_work, daemon=True)
        self._prefetch_thread.start()

    def _has_anthropic_key(self):
        return bool(self.anthropic_key)

    def _save_anthropic_key(self):
        key = self.settings_anthropic_entry.text().strip()
        model = self._BRIEFING_MODELS.get(self.settings_model_combo.currentText(),
                                          "claude-opus-5")
        self.anthropic_key = key
        self.briefing_model = model
        if key:
            os.environ["ANTHROPIC_API_KEY"] = key
        else:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ["FROSTBYTE_BRIEFING_MODEL"] = model
        os.environ["FROSTBYTE_AI_MODEL"] = model
        try:
            self._update_config(anthropic_key=key, briefing_model=model)
            self._update_anthropic_status()
            self._refresh_ai_controls()
            self._info("Settings saved",
                       f"Anthropic key saved to:\n{self._config_path()}\n\n"
                       + ("AI features are now on: ✨ Explain on any product, "
                          "Ask Claude in Ctrl+K search, AI weather briefings, "
                          "and AI storm discussions."
                          if key else
                          "AI features are off (template briefings still work)."))
        except Exception as e:                       # noqa: BLE001
            self._error(f"Could not write settings:\n{e}", title="Save failed")

    def _refresh_ai_controls(self):
        """Re-evaluate every AI-gated control after the engine changes, so
        adding a key or installing the local model takes effect without
        restarting the app. Called once at startup too, which is what disables
        them on an install with no engine at all."""
        try:
            self._update_deck_nav()             # ✨ Explain on the preview deck
        except Exception:
            pass
        try:
            self._refresh_local_ai_status()
        except Exception:
            pass
        try:
            on = fb_ai is not None and fb_ai.available()
            self.city7_discussion.setEnabled(on)
            self.city7_review.setEnabled(on)
            cb = getattr(self, "combo_city7day_engine", None)
            if cb is not None:
                # Adding a key mid-session enables the Claude entries here.
                self._mark_engine_availability(cb)
            if not on:
                self.city7_discussion.setChecked(False)
                self.city7_review.setChecked(False)
                self.city7_discussion.setToolTip(
                    fb_ai.unavailable_reason() if fb_ai else
                    "AI features are unavailable in this install.")
        except Exception:
            pass
        try:
            ok, why = self._tc_discussion_ready()
            self.tcdisc_run_btn.setEnabled(ok)
            self.tcdisc_run_btn.setToolTip(why or (
                "Write the forecast reasoning behind this storm's cone — model "
                "spread by tau, who's left/right of the official track, what the "
                "intensity aids support. Uses your Anthropic API key."))
            # Both satellite reads are vision calls, and vision is Claude-only.
            # Without a key they are silent no-ops, so say that on the control
            # rather than leaving two switches that appear to do something.
            vis = bool(fb_llm and fb_llm.available("vision"))
            for sw in (self.tcdisc_microwave, self.tcdisc_infrared):
                sw.setEnabled(vis)
                if not vis:
                    sw.setToolTip(
                        fb_llm.unavailable_reason("vision") if fb_llm else
                        "AI features are unavailable in this install.")
        except Exception:
            pass

    def _clear_anthropic_key(self):
        self.anthropic_key = ""
        os.environ.pop("ANTHROPIC_API_KEY", None)
        self.settings_anthropic_entry.clear()
        try:
            self._update_config(anthropic_key="")
        except Exception:                            # noqa: BLE001
            pass
        self._update_anthropic_status()
        self._refresh_ai_controls()

    def _update_anthropic_status(self):
        if not hasattr(self, "anthropic_status_label"):
            return
        if self._has_anthropic_key():
            self.anthropic_status_label.setText(
                f"Anthropic: ✓ key set — AI briefings enabled ({self.briefing_model})")
            self.anthropic_status_label.setStyleSheet(f"color:{C('success')};")
        else:
            self.anthropic_status_label.setText(
                "Anthropic: no key — briefings use the built-in template")
            self.anthropic_status_label.setStyleSheet(f"color:{C('warning')};")

    def _toggle_anthropic_visibility(self):
        self._anthropic_shown = not getattr(self, "_anthropic_shown", False)
        self.settings_anthropic_entry.setEchoMode(
            QLineEdit.EchoMode.Normal if self._anthropic_shown else QLineEdit.EchoMode.Password)

    # ----------------------------------------------------------------------
    # Specialty Plots tab (sub-tabs)
    # ----------------------------------------------------------------------
    def _build_specialty_picker_panel(self, lay):
        """Specialty hub atop the Specialty Plots tab: tropical basin boxes
        that switch to the Tropical sub-tab AND set the basin combos (Outlook
        / Shear / SST / Waves), amber aurora discs that set the hemisphere on
        Space & Astro, and a chip per sub-tab with a hover readout of what
        lives inside.

        The map follows the active sub-tab — each one gets its own target set
        (see fb_pickmap_data.SPECIALTY_MODES) — and each keeps its own aim, so
        a basin picked on Tropical is still ringed when you come back to it
        rather than bleeding onto Aviation."""
        if fb_pickmap is None:
            return
        card = QFrame(); card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 8, 10, 8)
        head = QHBoxLayout()
        head.addWidget(_section_header(
            "Specialty Hub",
            "Click a hurricane basin to aim the Tropical rows at it, an "
            "aurora disc for the polar view, or a chip to open that "
            "sub-tab."), 1)
        tog = _btn("Hide map", lambda _=False: _toggle(), width=92,
                   kind="outline")
        head.addWidget(tog, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(head)

        D = fb_pickmap_data
        panel = fb_pickmap.PickMapPanel(
            D.SPECIALTY_EXTENT, chips=list(D.SPECIALTY_MODES),
            zoomable=False, grat=30)
        panel.setFixedHeight(330)
        panel.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Fixed)
        panel.set_chip_tips(D.CHIP_TIPS)
        # A chip click round-trips through the sub-tab strip (chip -> setCurrent
        # -> currentChanged -> _apply_specialty_mode), so the chips and the
        # real tab state cannot disagree.
        panel.chipClicked.connect(self._specialty_goto)
        panel.map.picked.connect(self._on_specialty_picked)
        panel.map.pointPicked.connect(self._on_specialty_point)
        self._specialty_panel = panel
        self._specialty_armed = {}
        self._specialty_mode = None
        v.addWidget(panel)
        # The panel is built before the sub-tab strip it follows, so the first
        # aim has to wait for the strip to exist. Adding the first tab fires
        # currentChanged (-1 -> 0) into _apply_specialty_mode already; this is
        # the belt to that suspenders, and costs one no-op if the signal did
        # its job.
        QTimer.singleShot(0, self._apply_specialty_mode)

        def _toggle():
            show = not panel.isVisible()
            panel.setVisible(show)
            tog.setText("Hide map" if show else "Show map")

        lay.addWidget(card)

    def _apply_specialty_mode(self, _index=None):
        """Point the hub at the sub-tab that is current now. Safe before the
        panel exists (session restore selects a sub-tab while the launcher is
        still being built) and safe for a sub-tab with no entry in the mode
        table — that map is simply empty."""
        panel = getattr(self, "_specialty_panel", None)
        sub = getattr(self, "specialty_subtabs", None)
        if panel is None or sub is None:
            return
        name = self._sub_tab_name(sub)
        mode = fb_pickmap_data.SPECIALTY_MODES.get(name)
        self._specialty_mode = name if mode else None
        panel.set_active_chip(name)
        if not mode:
            panel.map.set_features([])
            panel.map.set_point_mode(None)
            panel.map.set_idle_text("")
            return
        panel.map.set_extent(mode["view"], mode["grat"])
        features = [fb_pickmap.Box(b["label"], b["label"], *b["box"],
                                   tip=b["tip"], payload=b["payload"],
                                   glyph=b.get("glyph"))
                    for b in mode["boxes"]]
        features += [fb_pickmap.Disc(d["label"], d["label"], d["lat"],
                                     tip=d["tip"], payload=d["payload"],
                                     spokes=False)
                     for d in mode["discs"]]
        features += [fb_pickmap.Badge(b["label"], b["label"], tip=b["tip"],
                                      payload=b["payload"])
                     for b in mode["badges"]]
        panel.map.set_features(features)
        panel.map.set_idle_text(mode["idle"])
        panel.map.set_point_mode(mode["point"]["tip"] if mode["point"] else None)
        panel.map.set_armed(self._specialty_armed.get(name))

    def _on_specialty_picked(self, feature):
        """A hub target was clicked. The ring is armed here rather than pushed
        back from the action handler: the payloads carry a combo name and a
        value, not the label the ring is keyed on, and deriving one from the
        other would be a mapping to keep in step forever."""
        if self._specialty_mode:
            self._specialty_armed[self._specialty_mode] = feature.key
            self._specialty_panel.map.set_armed(feature.key)
        self._on_specialty_action(feature.payload)

    def _on_specialty_point(self, lat, lon):
        """A click on bare map in a mode that takes one."""
        mode = fb_pickmap_data.SPECIALTY_MODES.get(self._specialty_mode or "")
        point = (mode or {}).get("point")
        if not point:
            return
        self._on_specialty_action({"kind": "point", "lat": lat, "lon": lon,
                                   "targets": point["targets"],
                                   "rows": point["rows"]})

    def _flash_row(self, w):
        """Brief cyan flash on a row/container widget (shared by the picker
        panels). Plain QWidget containers ignore background styles unless
        WA_StyledBackground is set."""
        w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        w.setStyleSheet("background:rgba(0,191,255,50); "
                        "border:1px solid #00BFFF; border-radius:6px;")
        QTimer.singleShot(900, lambda: w.setStyleSheet(""))

    def _specialty_goto(self, tab_name):
        """Switch the Specialty sub-tab strip to the named tab."""
        sub = getattr(self, "specialty_subtabs", None)
        if sub is None:
            return
        for i in range(sub.count()):
            if self._sub_tab_name(sub, i) == tab_name:
                sub.setCurrentIndex(i)
                return

    # Combos the hub's "set" payloads may aim, and line-edits its "point"
    # payloads may fill — explicit whitelists, never a raw getattr on
    # page-supplied names.
    _SPECIALTY_SET_COMBOS = ("airsig_region", "anomaly_region",
                             "hydro_region", "snow_region", "cfs_region")
    _SPECIALTY_POINT_TARGETS = ("fcst_meteo_loc", "gefs_plume_loc",
                                "astro_loc", "hydro_gauge_loc",
                                "wave_pt", "bathy_loc", "cfs_meteo_loc")

    def _on_specialty_action(self, d):
        """Specialty-hub click:
        {"kind":"basin"|"aurora"|"set"|"point", ...}."""
        kind = d.get("kind")
        if kind == "set":
            name = d.get("combo", "")
            if name not in self._SPECIALTY_SET_COMBOS:
                return
            combo = getattr(self, name, None)
            value = d.get("value", "")
            if combo is not None and combo.findText(value) >= 0:
                combo.setCurrentText(value)
                combo.setFocus(Qt.FocusReason.OtherFocusReason)
            for row in d.get("rows", []):
                w = getattr(self, "_specialty_named_rows", {}).get(row)
                if w is not None:
                    self._flash_row(w)
        elif kind == "point":
            try:
                lat, lon = float(d.get("lat")), float(d.get("lon"))
            except (TypeError, ValueError):
                return
            text = f"{lat:g}/{lon:g}"
            for name in d.get("targets", []):
                if name not in self._SPECIALTY_POINT_TARGETS:
                    continue
                entry = getattr(self, name, None)
                if entry is not None:
                    entry.setText(text)
                if name == "wave_pt":
                    # A dropped point implies the point product; aim the
                    # combo so Generate does what the click meant.
                    combo = getattr(self, "wave_product", None)
                    if combo is not None:
                        combo.setCurrentText("Point forecast")
            for row in d.get("rows", []):
                w = getattr(self, "_specialty_named_rows", {}).get(row)
                if w is not None:
                    self._flash_row(w)
        elif kind == "basin":
            basin = d.get("basin", "")
            self._specialty_goto("Tropical")
            # Aim every basin-driven row at the clicked basin. Item text in
            # these combos matches the payload exactly ("Atlantic",
            # "E. Pacific", "W. Pacific"); wave_region shares the labels and
            # recon only covers ATL/EPAC, so setCurrentText no-ops elsewhere.
            for combo in (getattr(self, "trop_outlook_basin", None),
                          getattr(self, "shear_basin", None),
                          getattr(self, "sst_basin", None),
                          getattr(self, "wave_region", None),
                          getattr(self, "recon_basin", None)):
                if combo is not None and combo.findText(basin) >= 0:
                    combo.setCurrentText(basin)
            for w in getattr(self, "_specialty_basin_rows", []):
                self._flash_row(w)
            focus = getattr(self, "trop_outlook_basin", None)
            if focus is not None:
                focus.setFocus(Qt.FocusReason.OtherFocusReason)
        elif kind == "aurora":
            hemi = d.get("hemi", "north")
            self._specialty_goto("Space & Astro")
            combo = getattr(self, "spacewx_hemi", None)
            if combo is not None and combo.findText(hemi) >= 0:
                combo.setCurrentText(hemi)
                combo.setFocus(Qt.FocusReason.OtherFocusReason)
            row = getattr(self, "_specialty_aurora_row", None)
            if row is not None:
                self._flash_row(row)

    def setup_specialty_plots_tab(self):
        page = self._tab_pages["Specialty Plots"]
        lay = page.layout()
        self._build_specialty_picker_panel(lay)
        sub = QTabWidget()
        lay.addWidget(sub)
        self.specialty_subtabs = sub
        # Rows the hub's "set"/"point" payloads flash, by name (filled in as
        # the rows are built below); keep the hub map in step with the tabs.
        self._specialty_named_rows = {}
        sub.currentChanged.connect(self._apply_specialty_mode)
        sub_pages = {}
        for name in ("Tropical", "Aviation", "Meteograms", "Windrose",
                     "Space & Astro", "Climate", "Hydrology", "Snow"):
            sp = QWidget()
            spl = QVBoxLayout(sp)
            spl.setContentsMargins(6, 6, 6, 6)
            spl.setAlignment(Qt.AlignmentFlag.AlignTop)
            # Escape "&" the way the main strip does. Qt reads a lone "&" as an
            # Alt-mnemonic marker and hides it, underlining the NEXT character
            # -- and here that next character is a space, so "Space & Astro"
            # came out drawn as "Space_Astro". _sub_tab_name() un-escapes on the
            # way back out, so the dict keys below stay the logical names.
            sub.addTab(sp, name.replace("&", "&&"))
            sub_pages[name] = spl

        # --- Aviation: Skew-T + Cross-section ---
        avn = sub_pages["Aviation"]
        r = _hrow(avn)
        r.addWidget(_bold("Skew-T"))
        # Analysis leads and is the default: it plots forecast hour 0 of the
        # freshest run at the nearest BUFKIT site, which is the same profile
        # fb_sounding and the city discussion read. Observed plots the last
        # radiosonde — real data, but up to 12 h stale and only at the ~70
        # launch sites, which is why the two disagreed.
        self.skewt_type = _combo(["Analysis", "Observed", "Forecast"],
                                 "Analysis", width=100)
        r.addWidget(self.skewt_type)
        self.skewt_type.setToolTip(
            "Analysis — 0-hour model sounding at the nearest BUFKIT site\n"
            "Observed — the last radiosonde at a launch site\n"
            "Forecast — a model sounding at a chosen forecast hour")
        self.skewt_icao = _entry("ICAO", width=60); r.addWidget(self.skewt_icao)
        _LazyCompleter(self.skewt_icao, _sounding_items, self)
        skewt_map_b = _btn("🗺 Map", self.on_skewt_map_pick, width=66, kind="outline")
        skewt_map_b.setToolTip("Pick the sounding site on a map — hover for "
                               "city/ICAO.\nObserved shows the radiosonde "
                               "network; Analysis and Forecast add every "
                               "BUFKIT model site")
        r.addWidget(skewt_map_b)
        self.skewt_time = _combo(["00Z", "06Z", "12Z", "18Z"], "12Z", width=70)
        self.skewt_time.setEnabled(False)
        r.addWidget(self.skewt_time)
        self.skewt_model = _combo(["GFS", "HRRR", "NAM", "NAMM", "RAP"], "NAM", width=80)
        self.skewt_model.setEnabled(False)
        r.addWidget(self.skewt_model)
        self.skewt_fhr = _entry("FHR", width=50); self.skewt_fhr.setEnabled(False)
        r.addWidget(self.skewt_fhr)
        r.addStretch(1)
        r.addWidget(_btn("Plot", self.on_run_skewt, width=50))
        self.skewt_type.currentTextChanged.connect(self.toggle_skewt_fields)

        r = _hrow(avn)
        r.addWidget(_bold("Cross-Sect"))
        self.cross_start = _entry("Start ICAO or lat,lon"); r.addWidget(self.cross_start, 1)
        _LazyCompleter(self.cross_start, _route_airport_items, self)
        self.cross_via = _entry("Via waypoint(s), space-separated (opt)")
        self.cross_via.setToolTip("Optional intermediate waypoints (ICAO or lat,lon), separated "
                                  "by spaces, e.g. 'KMEM 32.9,-97.0'. Legs follow great circles.")
        r.addWidget(self.cross_via, 1)
        self.cross_end = _entry("End ICAO or lat,lon"); r.addWidget(self.cross_end, 1)
        _LazyCompleter(self.cross_end, _route_airport_items, self)
        self.cross_steps = _entry("Steps", width=60); r.addWidget(self.cross_steps)
        route_b = _btn("🗺 Route", self.on_cross_route_map, width=76, kind="outline")
        route_b.setToolTip("Draw the route on a map — click waypoints in order "
                           "(snaps to airports), then ✓ Use route")
        r.addWidget(route_b)

        r = _hrow(avn)
        self.cross_model = _combo(["GFS", "RAP", "HRRR"], "GFS", width=80)
        self.cross_model.setToolTip("GFS: global, ~1 week archive, 16-day forecast. RAP 13km: CONUS, "
                                    "~1 month archive. HRRR 2.5km: CONUS, ~4 days; its feed only has "
                                    "isobaric data up to 500 hPa, so the chart caps at FL180.")
        r.addWidget(self.cross_model)
        self.cross_date = _entry("Date YYYYMMDD (opt)", width=145)
        self.cross_date.setToolTip("Valid date, UTC. Blank = today. Future dates use "
                                   "the latest run's forecast.")
        r.addWidget(self.cross_date)
        self._wire_date_entry(self.cross_date, "%Y%m%d")
        r.addWidget(self._date_btn(self.cross_date, "%Y%m%d"))
        self.cross_time = _entry("Time HHMM Z (opt)", width=125)
        self.cross_time.setToolTip("Valid time in zulu, e.g. 0600. Blank = now "
                                   "(or 0000Z if a date is given). Snaps to nearest output hour.")
        r.addWidget(self.cross_time)
        self._wire_time_entry(self.cross_time, colon=False)
        self.cross_animate = _switch("Animate"); r.addWidget(self.cross_animate)
        self.cross_anim_hours = _entry("Hrs", width=50)
        self.cross_anim_hours.setToolTip("Animation span in hours forward from the target time "
                                         "(default 24).")
        r.addWidget(self.cross_anim_hours)
        self.cross_anim_step = _entry("Step", width=50)
        self.cross_anim_step.setToolTip("Hours between frames (default: 3 for GFS, 1 for RAP/HRRR).")
        r.addWidget(self.cross_anim_step)
        self.cross_anim_info = QLabel("")
        self.cross_anim_info.setObjectName("Faint")
        r.addWidget(self.cross_anim_info)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_cross_section, width=60))
        self.cross_anim_hours.textChanged.connect(self._update_cross_anim_info)
        self.cross_anim_step.textChanged.connect(self._update_cross_anim_info)
        self.cross_model.currentTextChanged.connect(self._update_cross_anim_info)
        self.cross_animate.toggled.connect(self._update_cross_anim_info)
        self._update_cross_anim_info()

        # AIR/SIGMET hazard map (airsigmet_map.py) — active AIRMET/SIGMET polygons
        # from the NWS AWC (ADDS) feed, color-coded by hazard. Area product, so it
        # lives here as a map; the per-station text view is `mets` under Utilities.
        r = _hrow(avn)
        r.addWidget(_bold("AIR/SIGMET Map"))
        self.airsig_region = _combo(
            ["conus", "global", "atlantic", "pacific", "epac"], "conus", width=100)
        r.addWidget(self.airsig_region)
        self.airsig_hazard = _combo(
            ["all", "convective", "turb", "ice", "ifr", "ash"], "all", width=110)
        self.airsig_hazard.setToolTip(
            "Filter to one hazard class, or 'all'. Source: NWS Aviation Weather "
            "Center (ADDS) — free, no key.")
        r.addWidget(self.airsig_hazard)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_airsigmet, width=60))
        self._specialty_named_rows["airsig"] = r.parentWidget()

        # --- Tropical --------------------------------------------------
        # Three titled sections, in workflow order: products aimed at ONE
        # named cyclone, then the basin-wide environment, then the ocean
        # itself. Row order within a section is most-used first.
        trop = sub_pages["Tropical"]
        trop.addWidget(_section_header(
            "Active Storm",
            "Aimed at one cyclone — pick one below to fill every row, or "
            "type a storm ID (AL05, 09W) into a row yourself."))

        # One picker for the whole section: fetch what's alive right now
        # (NHC advisories + the NRL/JTWC worldwide feed) and aim every
        # per-storm row below at the chosen system in one click. Fields stay
        # hand-editable — this fills, it doesn't gate.
        r = _hrow(trop)
        self.storm_pick_btn = _btn("🌀 Pick active storm…",
                                   self.on_pick_active_storm, width=170,
                                   kind="outline")
        self.storm_pick_btn.setToolTip(
            "Every system alive right now — NHC advisories (Atlantic, E+C "
            "Pacific) plus the NRL/JTWC worldwide feed (W. Pacific, Indian "
            "Ocean, S. Hemisphere, invests). Picking one fills every row in "
            "this section. TC Discussion covers NHC + JTWC storms but not "
            "invests; Aircraft Recon is NHC-only.")
        r.addWidget(self.storm_pick_btn)
        self.storm_pick_status = QLabel("")
        self.storm_pick_status.setObjectName("Muted")
        r.addWidget(self.storm_pick_status)
        r.addStretch(1)
        self._active_storm_rows = []

        r = _hrow(trop)
        r.addWidget(_bold("Storm Tracker"))
        self.trop_storm_id = _entry("Storm ID (e.g. AL08 or WP95)", width=150)
        r.addWidget(self.trop_storm_id)
        self.trop_action = _combo(["Spaghetti Tracks", "Marine Key Messages"],
                                  "Spaghetti Tracks", width=160)
        r.addWidget(self.trop_action)
        self.trop_sat = _switch("Satellite"); r.addWidget(self.trop_sat)
        # Global "Interactive" toggle, placed here beside the storm-tracker
        # switches. It governs every product that has an interactive hook (not
        # just storm tracks); unsupported products fall back to static rendering.
        self.interactive_mode = self._make_interactive_switch("Interactive")
        r.addWidget(self.interactive_mode)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_tropical, width=60))
        self._active_storm_rows.append(r.parentWidget())

        # Tropical meso models (HAFS/HWRF/HMON) — per-storm, so it lives with
        # the tracker rather than at the bottom of the tab.
        r = _hrow(trop)
        r.addWidget(_bold("Meso Model"))
        self.meso_storm = _entry("TC (09W, WP092026)", width=130); r.addWidget(self.meso_storm)
        self.meso_model = _combo(["HAFS-A", "HAFS-B", "HWRF", "HMON",
                                  "HAFS-A-Parent", "HAFS-B-Parent", "HWRF-Parent", "HMON-Parent"],
                                 "HAFS-A", width=125)
        r.addWidget(self.meso_model)
        self.meso_product = _combo(
            ["Sfc MSLP + 10-m wind", "Sfc MSLP + PWAT", "Simulated radar + MSLP",
             "700-300 mb mean RH + Z500", "850/700-mb heights + 850 wind",
             "850 vort + Z850/Z500 + wind", "Simulated IR", "850-mb theta-e + MSLP",
             "Surface CAPE + MSLP", "W-E cross section"],
            "Sfc MSLP + 10-m wind", width=235)
        r.addWidget(self.meso_product)
        self.meso_cycle = _combo(["latest"], "latest", width=110); r.addWidget(self.meso_cycle)
        r.addWidget(_btn("⟳", self.on_meso_find_cycles, width=28))
        # Horizon reminder — all four tropical meso models share one shape.
        _mn = QLabel("all models: 0–126 h, 3-hourly"); _mn.setObjectName("Muted")
        r.addWidget(_mn)
        r.addStretch(1)
        self._active_storm_rows.append(r.parentWidget())

        r = _hrow(trop)
        ind = QLabel(""); ind.setFixedWidth(44); r.addWidget(ind)
        r.addWidget(QLabel("FHR"))
        self.meso_fhr = _combo([str(h) for h in range(0, 127, 6)], "0", width=68, editable=True)
        r.addWidget(self.meso_fhr)
        self.meso_rng = RangeSlider(0, 126, 6, width=185); r.addWidget(self.meso_rng)
        r.addWidget(QLabel("FPS"))
        self.meso_fps = _entry(width=52, text="8"); r.addWidget(self.meso_fps)
        self.meso_anim = _switch("Animate"); r.addWidget(self.meso_anim)
        r.addWidget(_btn("Generate", self.on_run_meso, width=60))
        r.addStretch(1)

        # TC diagnostics: CIMSS-style shear trend + satellite intensity consensus,
        # in the FrostByte theme (tc_diagnostics.py). See sat_tcweb / NRL notes.
        r = _hrow(trop)
        r.addWidget(_bold("TC Diagnostics"))
        self.tcdiag_storm = _entry("TC (09W, WP092026)", width=140)
        r.addWidget(self.tcdiag_storm)
        self.tcdiag_product = _combo(
            ["Vertical Shear Trend", "Satellite Intensity Consensus",
             "Intensity Consensus (MSLP)", "Dvorak Trend"],
            "Vertical Shear Trend", width=240)
        r.addWidget(self.tcdiag_product)
        self.tcdiag_product.setToolTip(
            "Shear: GFS deep(200-850)/mid(500-850) shear + best-track intensity + motion, "
            "with the live CIMSS shear as a validation dot.\n"
            "Consensus: ADT/SATCON/D-PRINT/D-MINT vs the official best-track (wind, or MSLP).\n"
            "Dvorak: ADT scene-typed CI# curve + AiDT + best-track (T#/CI# ↔ MSW).")
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_tc_diag, width=60))
        self._active_storm_rows.append(r.parentWidget())

        # Cumulative ACE: season-to-date basin ACE or a single storm's running
        # ACE from the best track (tc_ace.py). Not an active-storm row -- the
        # season chart is useful even with nothing on the map.
        r = _hrow(trop)
        r.addWidget(_bold("Cumulative ACE"))
        self.tcace_target = _entry("Basin (WP) or TC (12W)", width=140)
        r.addWidget(self.tcace_target)
        self.tcace_product = _combo(["Season ACE (Basin)", "Storm ACE"],
                                    "Season ACE (Basin)", width=240)
        r.addWidget(self.tcace_product)
        self.tcace_product.setToolTip(
            "Season: one running-ACE line per numbered storm plus the basin total "
            "(AL EP CP WP IO SH; atl/epac/wpac aliases work).\n"
            "Storm: best-track intensity over the Saffir-Simpson bands with the "
            "storm's cumulative ACE on a twin axis.")
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_tc_ace, width=60))

        # AI TC discussion (tc_discussion.py): the reasoning BEHIND the cone —
        # model spread by tau, who's left/right of the official track, what the
        # intensity aids support. Needs an Anthropic key, so the Generate button
        # is gated on one being configured.
        r = _hrow(trop)
        r.addWidget(_bold("TC Discussion"))
        self.tcdisc_storm = _entry("storm (Erin, AL05, WP12) — blank = pick",
                                   width=210)
        r.addWidget(self.tcdisc_storm)
        self.tcdisc_pick_btn = _btn("Active storms…", self.on_pick_tc_storm,
                                    width=120, kind="outline")
        self.tcdisc_pick_btn.setToolTip(
            "List every storm with an active warning — NHC (Atlantic, E+C "
            "Pacific) and JTWC (W. Pacific, Indian Ocean, S. Hemisphere) — "
            "and pick one")
        r.addWidget(self.tcdisc_pick_btn)
        # Which engine drafts it. fb_llm's Automatic prefers the FREE local
        # model whenever it's installed — pick a Claude entry to pin the good
        # stuff; the choice persists like every other picker.
        self.tcdisc_engine = _combo([lbl for lbl, _be, _mid in CITY7_ENGINES],
                                    "Automatic", width=150)
        self.tcdisc_engine.setToolTip(
            "Who writes the discussion.\n"
            "Automatic — follows Settings › AI engine, which defaults to "
            "'Auto'. Auto is LOCAL-FIRST: with the local model installed it "
            "uses Qwen even when an API key is configured.\n"
            "Pick a Claude entry here to pin it for this product regardless "
            "of that setting. The job terminal names the engine it used "
            "before it starts writing.")
        r.addWidget(self.tcdisc_engine)
        self.tcdisc_review = _switch("Review first")
        self.tcdisc_review.setToolTip(
            "Read the discussion as text and ask for changes before the image "
            "is made. Claude applies what the guidance supports and pushes back "
            "on what it doesn't. Off = straight to the image.")
        r.addWidget(self.tcdisc_review)
        # The two satellite reads. Both cost an image fetch and a small Claude
        # vision call each time, and on a weak or disorganized system there is
        # no eyewall to find and little cloud-top structure worth the spend —
        # hence switches rather than always-on. Default ON: for the intense
        # storms this product is mostly used on, they are the best evidence in
        # the payload. Both are greyed out without a key, because vision is
        # Claude-only and no local model can read an image.
        self.tcdisc_microwave = _switch("Microwave")
        self.tcdisc_microwave.setChecked(True)
        self.tcdisc_microwave.setToolTip(
            "Read the newest 89/37 GHz overpass for eyewall structure — how "
            "many eyewalls, whether there's a moat, and the eye's shape. The "
            "only thing that sees the core through the cirrus, and the only "
            "way to confirm an eyewall replacement cycle.\n"
            "Turn OFF for weak or disorganized systems: with no eyewall to "
            "find it costs a fetch and a vision call to learn nothing.")
        r.addWidget(self.tcdisc_microwave)
        self.tcdisc_infrared = _switch("Infrared")
        self.tcdisc_infrared.setChecked(True)
        self.tcdisc_infrared.setToolTip(
            "Read two geostationary IR frames a few hours apart for cloud-top "
            "structure and the convective trend — whether convection is "
            "deepening or eroding right now. Always current, so it covers the "
            "gap between microwave passes.\n"
            "Worth keeping ON even for weak systems: pattern and trend still "
            "read fine on a storm with no eyewall.")
        r.addWidget(self.tcdisc_infrared)
        r.addStretch(1)
        self.tcdisc_run_btn = _btn("Generate", self.on_run_tc_discussion,
                                   width=60)
        r.addWidget(self.tcdisc_run_btn)
        self._specialty_named_rows["tcdisc"] = r.parentWidget()
        self._active_storm_rows.append(r.parentWidget())

        # Hurricane Hunter recon (tc_recon.py): HDOB flight-track map + time
        # series for one NOAA/USAF mission (NHC recon archive is near-real-time;
        # --date/--year in the CLI reach archived flights). A well-covered storm
        # has three or four aircraft in the same 4-day window — hence the ⟳
        # mission picker, so Generate plots the flight you meant rather than
        # whichever one transmitted last.
        r = _hrow(trop)
        r.addWidget(_bold("Aircraft Recon"))
        self.recon_basin = _combo(["Both basins", "Atlantic", "E. Pacific"],
                                  "Both basins", width=120)
        r.addWidget(self.recon_basin)
        self.recon_storm = _entry("storm filter (opt.: ERIN, AL05)", width=170)
        r.addWidget(self.recon_storm)
        self.recon_product = _combo(["Track Map + Time Series", "Track Map",
                                     "Time Series", "Dropsonde Skew-Ts",
                                     "Drop Composite Sheet", "Everything"],
                                    "Track Map + Time Series", width=180)
        self.recon_product.setToolTip(
            "What to draw for the mission the picker holds (HDOB via NHC):\n"
            "Track map — flight path, FL wind barbs + SFMR dots on the "
            "Saffir-Simpson scale, vortex fixes, dropsonde splash points.\n"
            "Time series — FL/peak/SFMR winds, extrap pressure/D-value + height, "
            "T/Td + rain rate.\n"
            "Dropsonde Skew-Ts — themed sounding per drop (newest 8).\n"
            "Drop Composite Sheet — every sonde of the mission as mini skew-Ts "
            "on one page, common frame (built for ~30-drop G-IV flights).\n"
            "Storm filter accepts a name (ERIN), ATCF id (AL05/EP052026) or "
            "callsign (AF308, NOAA2).")
        r.addWidget(self.recon_product)
        # Which FLIGHT. Storms under real coverage get a fix pass, a
        # surveillance leg and the next tasking all inside the scan window, so
        # "the newest mission" is a coin toss between aircraft doing entirely
        # different jobs. ⟳ inventories them; the menu carries each mission's
        # CALLSIGN-MISSIONID as item data.
        self.recon_mission = _combo(width=215)
        self.recon_mission.view().setMinimumWidth(560)
        self.recon_mission.setToolTip(
            "Which flight to plot.\n"
            "Newest mission — whichever aircraft transmitted last (the old "
            "behavior). Fine for one plane on one storm; a coin toss when "
            "several are working it.\n"
            "All missions — renders every flight in the window in one run, so a "
            "whole day of coverage lands in the result deck together.\n"
            "⟳ — scan the archive and list the missions by name: aircraft, "
            "storm, times, pass type, and ob/fix/drop counts. Pick the P-3 "
            "eyewall pass or the G-IV surveillance leg deliberately. Honors the "
            "basin + storm filters, and changing either clears the list.")
        self._fill_recon_missions()
        r.addWidget(self.recon_mission)
        self.recon_find_btn = _btn("⟳", self.on_recon_find_missions, width=28,
                                   kind="outline")
        self.recon_find_btn.setToolTip("List the recon missions flown in the "
                                       "last 4 days (one archive scan).")
        r.addWidget(self.recon_find_btn)
        # A filter change invalidates the inventory: a mission id from the other
        # basin (or another storm) can't be plotted under the new filter, so drop
        # back to the standing choices instead of holding a stale pick.
        self.recon_basin.currentTextChanged.connect(
            lambda *_: self._fill_recon_missions())
        self.recon_storm.textChanged.connect(
            lambda *_: self._fill_recon_missions())
        r.addStretch(1)
        self.recon_planned_btn = _btn("Planned", self.on_planned_recon,
                                      width=75, kind="outline")
        self.recon_planned_btn.setToolTip(
            "Scheduled Hurricane Hunter sorties from the Tropical Cyclone Plan of "
            "the Day (TCPOD): aircraft, storm, takeoff + required fix times for "
            "the next ~24 h, per basin. One quick fetch, renders nothing; honors "
            "the basin filter.")
        r.addWidget(self.recon_planned_btn)
        self.recon_check_btn = _btn("Check Active", self.on_check_recon,
                                    width=95, kind="outline")
        self.recon_check_btn.setToolTip(
            "Is a Hurricane Hunter up right NOW? Scans the NHC recon archive for "
            "fresh HDOB/vortex/dropsonde traffic and reports which missions are "
            "airborne vs just-landed — before you hit Generate. Renders nothing; "
            "honors the basin filter. (Upcoming sorties are the ‘Planned’ button.)")
        r.addWidget(self.recon_check_btn)
        r.addWidget(_btn("Generate", self.on_run_recon, width=60))
        self._active_storm_rows.append(r.parentWidget())

        # Live storm-ID validation on the section's entries (recon's filter
        # also takes callsigns like AF308, so it stays unjudged).
        self._wire_storm_validation(self.trop_storm_id)
        self._wire_storm_validation(self.meso_storm)
        self._wire_storm_validation(self.tcdiag_storm)
        self._wire_storm_validation(self.tcdisc_storm, allow_name=True)

        trop.addWidget(_section_header(
            "Basin Environment",
            "Basin-wide genesis + environment — a hub basin box aims all of "
            "these at once."))
        r = _hrow(trop)
        r.addWidget(_bold("Trop Outlook"))
        self.trop_outlook_basin = _combo(["Atlantic", "E. Pacific", "W. Pacific"],
                                         "Atlantic", width=130)
        r.addWidget(self.trop_outlook_basin)
        gl = QLabel("Tropical Genesis"); gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_7day_outlook, width=60))
        # Rows the Specialty-hub basin boxes aim + flash (_hrow's layout is
        # owned by the row's container widget, hence parentWidget()).
        self._specialty_basin_rows = [r.parentWidget()]

        # Deep-layer shear favorability map (companion to the basin outlook;
        # ATL shares the outlook's composite-IR grid cache, WPac the SLIDER
        # GeoColor fetch, so running outlook+shear costs one background fetch).
        r = _hrow(trop)
        r.addWidget(_bold("Wind Shear"))
        self.shear_basin = _combo(["Atlantic", "E. Pacific", "W. Pacific"], "Atlantic", width=130)
        r.addWidget(self.shear_basin)
        gl = QLabel("GFS 200-850 hPa shear streamlines + favorability")
        gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_atl_shear, width=60))
        self._specialty_basin_rows.append(r.parentWidget())

        trop.addWidget(_section_header(
            "Ocean & Marine",
            "The sea itself — surface temperature and currents, waves and "
            "swell, seabed depth."))

        # SST + surface currents (split out of the ATL outlook 2026-07;
        # the RTOFS cache file is global, so both basins share one download).
        r = _hrow(trop)
        r.addWidget(_bold("Ocean / SST"))
        self.sst_basin = _combo(["Atlantic", "E. Pacific", "W. Pacific"], "Atlantic", width=130)
        r.addWidget(self.sst_basin)
        gl = QLabel("OISST SST + RTOFS currents"); gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_sst_currents, width=60))
        self._specialty_basin_rows.append(r.parentWidget())

        # Ocean waves & swell — NOAA GFS-Wave (public WAVEWATCH III). One global
        # download serves every region (cached like RTOFS). fhr=0 is the analysis
        # nowcast; a forecast hour steps the same file. "Point forecast" uses the
        # lat/lon box and ignores the region.
        r = _hrow(trop)
        r.addWidget(_bold("Waves / Swell"))
        self.wave_product = _combo(
            ["Sig wave height", "Primary swell", "Wind-sea", "Swell trains",
             "Point forecast"], "Sig wave height", width=140)
        r.addWidget(self.wave_product)
        self.wave_region = _combo(
            ["Global", "Atlantic", "E. Pacific", "W. Pacific", "US East",
             "US West", "Mideast"], "Atlantic", width=105)
        r.addWidget(self.wave_region)
        self.wave_fhr = _entry("fhr / hours", width=78, text="0")
        r.addWidget(self.wave_fhr)
        self.wave_pt = _entry("lat/lon (point)", width=110)
        r.addWidget(self.wave_pt)
        gl = QLabel("GFS-Wave / WW3"); gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_gfswave, width=60))
        self._specialty_basin_rows.append(r.parentWidget())
        self._specialty_named_rows["waves"] = r.parentWidget()

        # Bathymetry — how deep the water is, from NOAA NCEI's multi-resolution
        # DEM mosaic. It sits with the ocean products rather than in its own tab
        # because it answers the same kind of question as SST and waves; it is
        # NOT basin-scoped, so it stays out of _specialty_basin_rows. The
        # interactive browser tool in bathy/ is the other half of this product —
        # that one is for exploring, this one renders a briefing image.
        r = _hrow(trop)
        r.addWidget(_bold("Bathymetry"))
        self.bathy_product = _combo(
            ["Depth map", "Slope", "Ruggedness", "Profile (route)", "Spot depth"],
            "Depth map", width=130)
        self.bathy_product.setToolTip(
            "Depth map — seabed elevation, shaded and contoured\n"
            "Slope / Ruggedness — terrain derivatives, water only\n"
            "Profile (route) — depth cross-section along a track\n"
            "Spot depth — one location, with a GMRT cross-check")
        r.addWidget(self.bathy_product)
        self.bathy_loc = _entry("place, coords, bbox:, utm:, @file.gpx", width=260)
        self.bathy_loc.setToolTip(
            "Anything the location parser understands:\n"
            "  Monterey Bay · Mariana Trench        (marine place names)\n"
            "  36.75, -122.0 · 36 45N 122 00W       (decimal / DDM / DMS)\n"
            "  bbox:-122.2,36.55,-121.75,36.95      (an explicit box)\n"
            "  utm:11S 385745 3768365 · 849VCWC8+R9 (UTM / plus code)\n"
            "  @track.gpx · @area.geojson           (a file)\n"
            "For a profile you can also type waypoints: 36.8,-121.8 36.7,-122.2\n"
            "Ambiguous input is reported on the map, never silently guessed.")
        r.addWidget(self.bathy_loc, 1)
        self.bathy_span = _entry("span °", width=64)
        self.bathy_span.setToolTip("Box size in degrees when the location is a "
                                   "single point (default 0.5, or 0.2 for a spot "
                                   "depth). Ignored for a bbox or a file.")
        r.addWidget(self.bathy_span)
        bl = QLabel("NOAA NCEI DEM"); bl.setObjectName("Muted"); r.addWidget(bl)
        r.addStretch(1)
        # The other half of the product: a live map you click, rather than a
        # rendered image. Own window, own local server (see on_open_bathy_map).
        map_b = _btn("🗺  Map", self.on_open_bathy_map, width=78, kind="outline")
        map_b.setToolTip(
            "Open the interactive bathymetry map — click any point for a spot "
            "depth, click a route for a profile, shift-drag a box for area\n"
            "statistics, and hover anywhere for a live readout. Use this to "
            "explore; use Generate for a briefing image of what you found.")
        r.addWidget(map_b)
        r.addWidget(_btn("Generate", self.on_run_bathy, width=60))
        self._specialty_named_rows["bathy"] = r.parentWidget()

        # --- Meteograms ---
        met = sub_pages["Meteograms"]
        r = _hrow(met)
        r.addWidget(_bold("Meteogram"))
        self.meteogram_icao = _entry("ICAO"); r.addWidget(self.meteogram_icao, 1)
        _LazyCompleter(self.meteogram_icao, _airport_items, self)
        met_map_b = _btn("🗺", self.on_meteogram_map, width=32, kind="outline")
        met_map_b.setToolTip("Pick the station on a map — nearest site to the "
                             "cursor lights up, click to select")
        r.addWidget(met_map_b)
        self.meteogram_hours = _entry("Hours (0=latest)", width=120); r.addWidget(self.meteogram_hours)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_meteogram, width=60))

        r = _hrow(met)
        r.addWidget(_bold("Fcst Meteo"))
        self.fcst_meteo_loc = _entry("ICAO or lat/lon (e.g. KATL or 34.1/-84.8)")
        r.addWidget(self.fcst_meteo_loc, 1)
        _LazyCompleter(self.fcst_meteo_loc, _airport_items, self)
        self.fcst_meteo_hours = _entry("Hours (def: 72)", width=120); r.addWidget(self.fcst_meteo_hours)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_fcst_meteogram, width=60))
        self._specialty_named_rows["fcst_meteo"] = r.parentWidget()

        # GEFS ensemble plume — the whole 31-member spread as a plume (temp/dew/
        # wind/precip/MSLP/CAPE), the confidence companion to the deterministic
        # meteogram above. Any lat/lon worldwide; long fetch, emits PROGRESS.
        r = _hrow(met)
        r.addWidget(_bold("Ens Plume"))
        self.gefs_plume_loc = _entry("ICAO or lat/lon (e.g. KATL or 34.1/-84.8)")
        r.addWidget(self.gefs_plume_loc, 1)
        _LazyCompleter(self.gefs_plume_loc, _airport_items, self)
        self.gefs_plume_hours = _entry("horizon 120 or 0-240/6", width=140)
        r.addWidget(self.gefs_plume_hours)
        gl = QLabel("GEFS 31-member"); gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_gefs_plume, width=60))
        self._specialty_named_rows["gefs_plume"] = r.parentWidget()

        # --- Windrose ---
        wind = sub_pages["Windrose"]
        r = _hrow(wind)
        r.addWidget(_bold("Windrose"))
        self.windrose_icao = _entry("ICAO", width=70); r.addWidget(self.windrose_icao)
        _LazyCompleter(self.windrose_icao, _airport_items, self)
        wr_map_b = _btn("🗺", self.on_windrose_map, width=32, kind="outline")
        wr_map_b.setToolTip("Pick the station on a map")
        r.addWidget(wr_map_b)
        self.windrose_start = _entry("Start YYYY-MM-DD", width=110); r.addWidget(self.windrose_start)
        self._wire_date_entry(self.windrose_start, "%Y-%m-%d")
        r.addWidget(self._date_btn(self.windrose_start, "%Y-%m-%d"))
        self.windrose_end = _entry("End YYYY-MM-DD", width=110); r.addWidget(self.windrose_end)
        self._wire_date_entry(self.windrose_end, "%Y-%m-%d")
        r.addWidget(self._date_btn(self.windrose_end, "%Y-%m-%d"))
        self.windrose_source = _combo(["asos", "model", "era5", "blend"], "asos", width=90)
        r.addWidget(self.windrose_source)
        self.windrose_storm = _entry("Storm", width=85); r.addWidget(self.windrose_storm)
        self.windrose_year = _entry("Year", width=55); r.addWidget(self.windrose_year)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_windrose, width=60))

        # NOTE: the circumpolar "Polar" overview charts (antarctica_polar.py /
        # arctic_polar.py) moved to the regional launcher's POLAR section
        # (Mesoanalysis › Products), where they sit beneath their ANTARCTICA /
        # ARCTIC sector counterparts. Their widgets (self.polar_* /
        # self.arc_polar_*) and handlers live there now.

        # --- Space & Astro: sun/moon/twilight (astro.py) + SWPC aurora disc
        #     + space-weather charts + HF propagation maps -------------------
        # Astro was merged in here — it's the same sky/space category. Rows run
        # local-observational (sun/moon) → global space weather (aurora, swx, HF).
        spacewx = sub_pages["Space & Astro"]
        spacewx.addWidget(_section_header(
            "Sky",
            "What you can see from a spot on the ground — sun, moon, "
            "twilight."))

        # Row 0 — Astro: sun/moon rise-set, twilight, moon phase (astro.py).
        r = _hrow(spacewx)
        r.addWidget(_bold("Astro"))
        self.astro_loc = _entry("ICAO or Lat/Lon (e.g., 34.1/-84.8)"); r.addWidget(self.astro_loc, 1)
        _LazyCompleter(self.astro_loc, _world_airport_items, self)
        self.astro_date = _entry("Date YYYYMMDD (opt)", width=150); r.addWidget(self.astro_date)
        self._wire_date_entry(self.astro_date, "%Y%m%d")
        r.addWidget(self._date_btn(self.astro_date, "%Y%m%d"))
        self.astro_time = _entry("Time HH:MM (opt)", width=120); r.addWidget(self.astro_time)
        self._wire_time_entry(self.astro_time, colon=True)
        self.astro_light = _switch("Light"); r.addWidget(self.astro_light)
        self.astro_interactive = _switch("Interactive")
        self.astro_interactive.setToolTip(
            "Render the poster as a live figure in the app — pan, zoom and hover "
            "the Sun, Moon, planets, stars and deep-sky objects for their az/alt, "
            "phase, magnitude and distance — instead of writing a PNG. Nothing is "
            "saved: press 💾 in the viewer, or turn this off, to get a file.")
        r.addWidget(self.astro_interactive)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_astro, width=60))
        # The same sky, running: one dome panel on a clock instead of a poster
        # of one instant. Ignores the Date/Time boxes — it opens on now, and the
        # window's own transport is what moves it.
        live_b = _btn("🌌 Live Sky", self.on_run_live_sky, width=104,
                      kind="outline")
        live_b.setToolTip(
            "Open the sky over this location as a live panel: the Sun, Moon, "
            "planets and stars moving as time passes. Real time, or compressed "
            "up to a day every ten seconds; scrub ±24 h and come back to now.")
        r.addWidget(live_b)
        # Global daylight/twilight world map — ignores the location field; the
        # Date/Time boxes above are reused as UTC when set.
        sunmap_b = _btn("🌍 Sun Map", self.on_run_sun_map, width=96,
                        kind="outline")
        sunmap_b.setToolTip(
            "Whole-globe daylight and twilight: where the Sun is up, with the "
            "civil / nautical / astronomical tiers on the night side. It covers "
            "the world, so it IGNORES the Location box — and the Date/Time "
            "boxes are read as UTC, not local.")
        r.addWidget(sunmap_b)
        self._specialty_named_rows["astro"] = r.parentWidget()

        spacewx.addWidget(_section_header(
            "Space Weather & Radio",
            "The sun's effect on Earth — aurora, solar wind, HF "
            "propagation."))

        # Row 1 — OVATION polar aurora disc (space_wx.py aurora).
        r = _hrow(spacewx)
        r.addWidget(_bold("Aurora (polar disc)"))
        self.spacewx_product = _combo(["aurora"], "aurora", width=96)
        r.addWidget(self.spacewx_product)
        self.spacewx_hemi = _combo(["north", "south", "both"], "north", width=90)
        r.addWidget(self.spacewx_hemi)
        self.spacewx_latmax = _entry("Lat edge (dflt 40)", width=140)
        r.addWidget(self.spacewx_latmax)
        self.spacewx_lon0 = _entry("Lon at top (dflt auto)", width=150)
        r.addWidget(self.spacewx_lon0)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_space_wx, width=60))
        self._specialty_aurora_row = r.parentWidget()

        # Row 2 — space-weather charts (space_wx.py swx dashboard / bands panel).
        r = _hrow(spacewx)
        r.addWidget(_bold("Space Weather"))
        self.spacewx_chart = _combo(["swx", "bands"], "swx", width=96)
        r.addWidget(self.spacewx_chart)
        r.addWidget(QLabel("swx = solar-wind/Kp/X-ray dashboard · "
                           "bands = HF band conditions"))
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_space_wx_chart, width=60))

        # Row 3 — global HF propagation nowcast maps (radio_hf.py).
        r = _hrow(spacewx)
        r.addWidget(_bold("HF Propagation"))
        self.radiohf_product = _combo(["muf", "fof2", "drap", "grayline"],
                                      "muf", width=110)
        r.addWidget(self.radiohf_product)
        r.addWidget(QLabel("muf/fof2 = usable freq · drap = HF blackout · "
                           "grayline = terminator DX"))
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_radio_hf, width=60))

        # --- Climate & Teleconnections (the slow modes that steer weeks-seasons)
        clim = sub_pages["Climate"]
        r = _hrow(clim)
        r.addWidget(_bold("Climate / Teleconnections"))
        self.climate_product = _combo(
            ["MJO phase diagram", "ENSO monitor", "Teleconnections (AO/NAO/PNA)"],
            "MJO phase diagram", width=245)
        r.addWidget(self.climate_product)
        self.climate_days = _entry("MJO days (dflt 60)", width=150)
        r.addWidget(self.climate_days)
        gl = QLabel("MJO (OMI) · ENSO/ONI · AO/NAO/PNA — CPC/NOAA indices")
        gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_climate, width=60))

        # Departure-from-normal maps: GFS analysis − NCEP 1991-2020 daily LTM.
        r = _hrow(clim)
        r.addWidget(_bold("Anomaly maps"))
        self.anomaly_product = _combo(
            ["500-hPa height", "2-m temperature", "MSLP"],
            "500-hPa height", width=160)
        r.addWidget(self.anomaly_product)
        self.anomaly_region = _combo(
            ["Global", "N. Hemisphere", "S. Hemisphere", "CONUS", "Europe"],
            "Global", width=140)
        r.addWidget(self.anomaly_region)
        gl = QLabel("departure from 1991–2020 daily normal")
        gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_anomaly, width=60))
        self._specialty_named_rows["anomaly"] = r.parentWidget()

        # CFSv2 seasonal outlooks — the same departure-from-normal idea as the
        # row above, but for next month/season instead of today, and against the
        # MODEL's own hindcast climatology so its seasonal drift cancels.
        r = _hrow(clim)
        r.addWidget(_bold("CFS Seasonal"))
        self.cfs_product = _combo(
            ["2-m temperature", "Precipitation", "Sea-surface temp",
             "500-hPa height", "Hovmöller (monthly)",
             "Hovmöller (weekly, big DL)"],
            "2-m temperature", width=210)
        r.addWidget(self.cfs_product)
        self.cfs_region = _combo(
            ["Global", "N. Hemisphere", "S. Hemisphere", "CONUS",
             "North America", "Europe", "Tropical Pacific", "Atlantic"],
            "Global", width=150)
        r.addWidget(self.cfs_region)
        r.addWidget(QLabel("lead:"))
        self.cfs_lead = _combo([f"+{k} mo" for k in range(0, 9)], "+1 mo",
                               width=78)
        r.addWidget(self.cfs_lead)
        self.cfs_span = _combo(["1 month", "3-month season"], "1 month",
                               width=132)
        r.addWidget(self.cfs_span)
        self.cfs_members = _entry("members (dflt 16)", width=132)
        r.addWidget(self.cfs_members)
        gl = QLabel("CFSv2 vs its own 1992–2019 hindcast normal · first run "
                    "fetches (~1 min)")
        gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_cfs_maps, width=60))
        self._specialty_named_rows["cfs"] = r.parentWidget()

        # The time-series half: the ENSO plume everyone watches, and a
        # month-by-month outlook for one point.
        r = _hrow(clim)
        r.addWidget(_bold("CFS ENSO / Point"))
        self.cfs_plume_product = _combo(
            ["Niño-3.4 plume", "Niño-3 plume", "Niño-4 plume",
             "Niño-1+2 plume", "Point seasonal outlook"],
            "Niño-3.4 plume", width=185)
        r.addWidget(self.cfs_plume_product)
        self.cfs_meteo_loc = _entry("point outlook: ICAO or lat/lon "
                                    "(e.g. KATL or 34.1/-84.8)")
        r.addWidget(self.cfs_meteo_loc, 1)
        _LazyCompleter(self.cfs_meteo_loc, _airport_items, self)
        gl = QLabel("plume = 9-month ENSO tracks · point = monthly T/precip bars")
        gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_cfs_plume, width=60))
        self._specialty_named_rows["cfs_plume"] = r.parentWidget()

        # --- Hydrology: NOAA National Water Model / NWPS river flood & flow ---
        hyd = sub_pages["Hydrology"]
        r = _hrow(hyd)
        r.addWidget(_bold("River Flood / Streamflow"))
        self.hydro_product = _combo(
            ["Flood status (observed)", "Flood outlook (forecast)", "Streamflow"],
            "Flood status (observed)", width=200)
        r.addWidget(self.hydro_product)
        self.hydro_region = _combo(
            ["CONUS", "Northeast", "Southeast", "Midwest / Ohio Valley",
             "Southern Plains", "West"], "CONUS", width=170)
        r.addWidget(self.hydro_region)
        gl = QLabel("NOAA NWM / NWPS gauges — first run fetches ~12k (≈40 s)")
        gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_hydro, width=60))
        self._specialty_named_rows["hydro"] = r.parentWidget()

        # Single-station hydrograph: type a UGC / gauge id / ICAO / lat-lon (or
        # click 🗺 to pick a gauge on a map) and get its stage trace +
        # flood-category bands (the same 'gauge' product the click-to-inspect
        # "River gauge here" menu produces).
        r = _hrow(hyd)
        r.addWidget(_bold("Single River Gauge"))
        self.hydro_gauge_loc = _entry("UGC (GAC117), gauge id (LWRG1), ICAO, or lat/lon")
        r.addWidget(self.hydro_gauge_loc, 1)
        gl = QLabel("UGC/gauge-id → that gauge · ICAO/lat-lon → nearest gauge")
        gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("🗺 Map", self.on_hydro_gauge_map, width=66, kind="outline"))
        r.addWidget(_btn("Generate", self.on_run_hydro_gauge, width=60))
        self._specialty_named_rows["hydro_gauge"] = r.parentWidget()

        # --- Snow: SNODAS analysis + GFS snowfall forecast (snow_maps.py) ---
        snow = sub_pages["Snow"]
        r = _hrow(snow)
        r.addWidget(_bold("Snow Depth / SWE / Snowfall"))
        self.snow_product = _combo(
            ["Snow depth (SNODAS)", "Snow water equiv (SNODAS)",
             "Snowfall — Kuchera (GFS)", "Snowfall — 10:1 (GFS)"],
            "Snow depth (SNODAS)", width=210)
        r.addWidget(self.snow_product)
        self.snow_region = _combo(
            ["CONUS", "Western U.S.", "Rockies", "Sierra / California",
             "Pacific NW / Cascades", "Upper Midwest / Great Lakes", "Northeast",
             "Europe", "Middle East", "Himalaya / Central Asia",
             "SE Australia / New Zealand", "Greenland / Arctic",
             "Northern Hemisphere"],
            "CONUS", width=210)
        r.addWidget(self.snow_region)
        r.addWidget(QLabel("forecast length:"))
        self.snow_hours = _combo(["24 h", "48 h", "72 h", "96 h", "120 h"],
                                 "72 h", width=80)
        r.addWidget(self.snow_hours)
        gl = QLabel("SNODAS = analysis (today) · GFS Kuchera/10:1 = forecast accum")
        gl.setObjectName("Muted"); r.addWidget(gl)
        r.addStretch(1)
        r.addWidget(_btn("Generate", self.on_run_snow, width=60))
        self._specialty_named_rows["snow"] = r.parentWidget()

    def on_run_space_wx(self):
        # Standalone SWPC polar renderer (OVATION aurora; keyless JSON feed).
        product = self.spacewx_product.currentText()
        script_name = SCRIPT_FILES.get("space_wx")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, product,
               "--hemisphere", self.spacewx_hemi.currentText()]
        latmax = self.spacewx_latmax.text().strip()
        if latmax:
            cmd += ["--latmax", latmax]
        lon0 = self.spacewx_lon0.text().strip()
        if lon0:
            cmd += ["--lon0", lon0]
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_space_wx_chart(self):
        # space_wx.py time-series/status products (swx dashboard, bands panel);
        # these ignore the hemisphere/lat/lon disc args.
        product = self.spacewx_chart.currentText()
        script_name = SCRIPT_FILES.get("space_wx")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        self._spawn_job([sys.executable, script_name, product],
                        output_image_name="DYNAMIC_CONUS")

    def on_run_radio_hf(self):
        # Global HF propagation nowcast maps (radio_hf.py; keyless kc2g/SWPC).
        product = self.radiohf_product.currentText()
        script_name = SCRIPT_FILES.get("radio_hf")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        self._spawn_job([sys.executable, script_name, product],
                        output_image_name="DYNAMIC_CONUS")

    def on_skewt_map_pick(self):
        """Clickable sounding-site map (sector_map.py). A pick fills the ICAO
        box with the station code and, if the dialog's checkbox is on, plots
        straight away.

        The type combo gates the network: Observed shows only the radiosonde
        sites (the only ones that can answer an observed request), Forecast
        adds the ~1300 model BUFKIT sites from skewt_fcst_sites.py.

        Observed also hands over the selected cycle, which the map needs to be
        honest: the launch schedule is no longer 00Z/12Z everywhere, so at 06Z
        three sites in Montana and Washington are the entire network and at 18Z
        it's a different third of the country than at 12Z. The picker dims
        whatever didn't fly."""
        observed = self.skewt_type.currentText().lower().startswith("o")
        dlg = StationMapDialog(self, mode=self.skewt_type.currentText(),
                               cycle=self.skewt_time.currentText() if observed
                               else None)
        if not dlg.exec() or not dlg.picked_key:
            return
        self.skewt_icao.setText(dlg.picked_key)
        if dlg.generate_now:
            self.on_run_skewt()

    def on_conus_sector_map(self):
        """CONUS analysis row: pick the SPC sector zoom on a map."""
        dlg = SimpleBoxMapDialog(
            self, "Select CONUS analysis sector",
            boxes=build_conus_sector_boxes(self._CONUS_SECTORS),
            note="weather_maps.py SPC mesoanalysis zooms")
        if dlg.exec() and dlg.picked_key:
            self.conus_sector.setCurrentText(dlg.picked_key)
            if dlg.generate_now:
                self.on_run_conus()

    def on_conus_past_sector_map(self):
        """Archive row: pick the SPC sector zoom for the past-hour scroll."""
        dlg = SimpleBoxMapDialog(
            self, "Select archive-scroll sector",
            boxes=build_conus_sector_boxes(self._CONUS_SECTORS),
            note="weather_maps.py --past SPC mesoanalysis zooms")
        if dlg.exec() and dlg.picked_key:
            self.conus_past_sector.setCurrentText(dlg.picked_key)
            if dlg.generate_now:
                self.on_run_conus_past()

    def on_au_domain_map(self):
        """AU analysis row: pick the BoM city domain on a map."""
        boxes = {code: (name, ext)
                 for code, (name, ext) in load_au_domains().items()}
        dlg = SimpleBoxMapDialog(self, "Select AU domain",
                                 boxes=boxes,
                                 note="au_weather_maps.py BoM domains")
        if dlg.exec() and dlg.picked_key:
            self.au_domain.setCurrentText(dlg.picked_key)
            if dlg.generate_now:
                self.on_run_au()

    def _goto_polar_tab(self, arctic=False):
        """Navigate to the Products view's POLAR section (the round
        circumpolar charts). `arctic` picks which counterpart row to scroll
        to / flash: the Arctic (N-POLAR) or Antarctic (S-POLAR) circumpolar
        overview."""
        self._goto_tab("Regional Maps")
        w = getattr(self, "arc_polar_product" if arctic else "polar_product", None)
        if w is not None:
            self._ensure_visible(w)
            self._flash_widget(w)

    def on_ant_domain_map(self, fcst=False):
        """Antarctica rows (analysis + forecast): pick the sector on a map.
        A full-width POLAR pseudo-box sits behind the sector boxes — clicking
        it jumps to the Products view's POLAR section (the S-POLAR row), where
        the round whole-continent charts live (this is THE discoverable
        path)."""
        boxes = {code: (name, list(ext))
                 for code, (name, ext) in load_ant_domains().items()}
        # Big background box: clickable anywhere the sectors aren't (most of
        # the interior). SectorBoxItem z-orders by 1/area, so it never covers
        # the sector boxes' click targets.
        boxes["POLAR"] = ("POLAR — whole continent, round South-Polar charts "
                          "(Products → POLAR)", [-180.0, 180.0, -90.0, -50.0])
        dlg = SimpleBoxMapDialog(self, "Select Antarctic domain",
                                 boxes=boxes,
                                 note="Sectors → antarctica charts · POLAR box "
                                      "→ round South-Polar suite")
        if dlg.exec() and dlg.picked_key:
            if dlg.picked_key == "POLAR":
                self._goto_polar_tab(arctic=False)
                return
            (self.fcst_ant_domain if fcst else self.ant_domain).setCurrentText(dlg.picked_key)
            if dlg.generate_now:
                (self.on_run_fcst if fcst else self.on_run_antarctica)()

    def on_arc_domain_map(self, fcst=False):
        """Arctic rows (analysis + forecast): pick the sector on a map. A
        full-width POLAR pseudo-box sits behind the sector boxes — clicking it
        jumps to the Products view's POLAR section (the N-POLAR row), where the round
        whole-Arctic charts live (this is THE discoverable path)."""
        boxes = {code: (name, list(ext))
                 for code, (name, ext) in load_arc_domains().items()}
        # Big background box: clickable anywhere the sectors aren't. SectorBoxItem
        # z-orders by 1/area, so it never covers the sector boxes' click targets.
        boxes["POLAR"] = ("POLAR — whole Arctic, round North-Polar charts "
                          "(Products → POLAR)", [-180.0, 180.0, 50.0, 90.0])
        dlg = SimpleBoxMapDialog(self, "Select Arctic domain",
                                 boxes=boxes,
                                 note="Sectors → arctic charts · POLAR box "
                                      "→ round North-Polar suite")
        if dlg.exec() and dlg.picked_key:
            if dlg.picked_key == "POLAR":
                self._goto_polar_tab(arctic=True)
                return
            (self.fcst_arc_domain if fcst else self.arc_domain).setCurrentText(dlg.picked_key)
            if dlg.generate_now:
                (self.on_run_fcst if fcst else self.on_run_arctic)()

    def on_fcst_domain_map(self):
        """Forecast Models card: world domain map. A domain pick sets the
        region combo; SPC/AU sub-boxes also set the sector / AU domain."""
        dlg = ForecastDomainDialog(self, sector_labels=self._CONUS_SECTORS)
        if not dlg.exec() or not dlg.picked_region:
            return
        self.fcst_region.setCurrentText(dlg.picked_region)
        if dlg.picked_sector:
            self.fcst_sector.setCurrentText(dlg.picked_sector)
        if dlg.picked_au:
            self.fcst_au_domain.setCurrentText(dlg.picked_au)
        if dlg.generate_now:
            self.on_run_fcst()

    def on_cross_route_map(self):
        """Cross-section: click-to-draw waypoint route. First point -> Start,
        last -> End, middles -> Via (space-separated), matching the entries'
        ICAO-or-lat,lon format."""
        dlg = RouteMapDialog(self)
        if not dlg.exec() or len(dlg.picked_route) < 2:
            return
        self.cross_start.setText(dlg.picked_route[0])
        self.cross_end.setText(dlg.picked_route[-1])
        self.cross_via.setText(" ".join(dlg.picked_route[1:-1]))
        if dlg.generate_now:
            self.on_run_cross_section()

    def on_meteogram_map(self):
        dlg = NearestStationDialog(self, "Select meteogram station",
                                   gen_label="Generate immediately on pick")
        if dlg.exec() and dlg.picked_key:
            self.meteogram_icao.setText(dlg.picked_key)
            if dlg.generate_now:
                self.on_run_meteogram()

    def on_windrose_map(self):
        dlg = NearestStationDialog(self, "Select windrose station",
                                   gen_label="Generate immediately on pick")
        if dlg.exec() and dlg.picked_key:
            self.windrose_icao.setText(dlg.picked_key)
            if dlg.generate_now:
                self.on_run_windrose()

    def on_state_map_pick(self):
        """State maps card: clickable state polygons."""
        dlg = StateMapDialog(self, state_labels=[
            self.combo_states.itemText(i)
            for i in range(self.combo_states.count())])
        if dlg.exec() and dlg.picked_key:
            self.combo_states.setCurrentText(dlg.picked_key)
            if dlg.generate_now:
                self.on_generate_state_map()

    def on_ndfd_map_pick(self):
        """NDFD Forecasts card: clickable state polygons."""
        dlg = StateMapDialog(self, state_labels=[
            self.combo_ndfd.itemText(i)
            for i in range(self.combo_ndfd.count())])
        if dlg.exec() and dlg.picked_key:
            self.combo_ndfd.setCurrentText(dlg.picked_key)
            if dlg.generate_now:
                self.on_generate_ndfd_map()

    def on_specialty_map_pick(self):
        """State Specialty card: pick a state on the map, then choose which
        product (SPC outlook or WWA alerts) to generate for it. The card has no
        combo of its own, so the product is chosen via a small pop-up menu."""
        dlg = StateMapDialog(self, state_labels=[
            lbl for lbl, _code in self._SPECIALTY_STATE_ITEMS])
        if not (dlg.exec() and dlg.picked_key):
            return
        code = dlg.picked_key.split()[-1].strip("()").lower()
        menu = QMenu(self)
        a_spc = {d: menu.addAction(f"SPC Outlook D{d} — {code.upper()}") for d in (1, 2, 3)}
        a_wwa = menu.addAction(f"Convective — {code.upper()}")
        a_ncv = menu.addAction(f"Non-Convective — {code.upper()}")
        a_adv = menu.addAction(f"Advisories — {code.upper()}")
        a_md = menu.addAction(f"Mesoscale Disc — {code.upper()}")
        a_vis = menu.addAction(f"Visibility / Fog — {code.upper()}")
        a_cig = menu.addAction(f"Ceiling — {code.upper()}")
        a_ero = {d: menu.addAction(f"Excessive Rain D{d} — {code.upper()}")
                 for d in (1, 2, 3)}
        chosen = menu.exec(QCursor.pos())
        for _d, _act in a_ero.items():
            if chosen is _act:
                self.on_generate_state_ero(code, _d)
                return
        for _d, _act in a_spc.items():
            if chosen is _act:
                self.on_generate_state_spc(code, _d)
                return
        if chosen is a_wwa:
            self.on_generate_state_wwa(code)
        elif chosen is a_ncv:
            self.on_generate_state_wwanc(code)
        elif chosen is a_adv:
            self.on_generate_state_wwaadv(code)
        elif chosen is a_md:
            self.on_generate_state_md(code)
        elif chosen is a_vis:
            self.on_generate_state_vis(code)
        elif chosen is a_cig:
            self.on_generate_state_ceil(code)

    def toggle_skewt_fields(self, choice):
        if choice == "Observed":
            self.skewt_time.setEnabled(True)
            self.skewt_model.setEnabled(False)
            self.skewt_fhr.setEnabled(False)
            self.skewt_fhr.clear()
        elif choice == "Analysis":
            # Nothing to choose: the hour is 0 by definition and skewt.py picks
            # the model itself, walking HRRR -> RAP -> NAM nest -> NAM -> GFS
            # until one answers for a site near the ICAO.
            self.skewt_time.setEnabled(False)
            self.skewt_model.setEnabled(False)
            self.skewt_fhr.setEnabled(False)
            self.skewt_fhr.clear()
        else:
            self.skewt_time.setEnabled(False)
            self.skewt_model.setEnabled(True)
            self.skewt_fhr.setEnabled(True)

    # ----------------------------------------------------------------------
    # Skew-T — an ordinary product run: the PNG lands on the Preview tab like
    # every other map, and the browser-side copy is a button away.
    #
    # It used to render in-process and throw its Figure into a scrollable
    # dialog of its own, which meant the sounding was the one product that
    # never appeared where the user looks for products, and left two
    # interactive paths side by side: matplotlib's pan/zoom in the popup, and
    # the real one in the viewer. The popup is gone; the viewer is the
    # interactive Skew-T.
    # ----------------------------------------------------------------------
    @staticmethod
    def _skewt_station_code(icao):
        """skewt.py keys US sites on the ICAO minus its K (KATL -> ATL) and
        keeps everything else whole. Drop exactly one leading K — lstrip() ate
        both of KKLS's, and it would maul K13K too."""
        code = icao.strip().upper()
        if len(code) == 4 and code.startswith("K"):
            return code[1:]
        return code

    def on_run_skewt(self):
        obs_type = self.skewt_type.currentText()
        icao = self.skewt_icao.text().strip()
        if not icao or not self.validate_icao(icao):
            self._error("Valid ICAO required.")
            return
        if obs_type == "Analysis":
            args = [self._skewt_station_code(icao), "analysis"]
        elif obs_type == "Observed":
            args = [self._skewt_station_code(icao), self.skewt_time.currentText()]
        else:
            model = self.skewt_model.currentText().lower()
            fhr = self.skewt_fhr.text().strip()
            if not fhr or not fhr.isdigit():
                self._error("Forecast Hour (FHR) must be a valid number.")
                return
            args = [self._skewt_station_code(icao), model, fhr]

        self._spawn_job([sys.executable, SCRIPT_FILES["skewt"]] + args,
                        "DYNAMIC_CONUS")

    # ----------------------------------------------------------------------
    # Remaining specialty handlers
    # ----------------------------------------------------------------------
    def on_run_windrose(self):
        icao = self.windrose_icao.text().strip()
        start = self.windrose_start.text().strip()
        end = self.windrose_end.text().strip()
        if not icao or not start or not end:
            self._error("ICAO, start, and end dates required.")
            return
        source = (self.windrose_source.currentText().strip() or "asos")
        cmd = [sys.executable, SCRIPT_FILES["windrose"], icao, start, end, "--source", source]
        if source != "asos":
            storm = self.windrose_storm.text().strip()
            year = self.windrose_year.text().strip()
            if not storm or not re.match(r'^\d{4}$', year):
                self._error("Storm name and 4-digit year are required for model/era5/blend "
                            "(e.g. Storm=melissa, Year=2025).")
                return
            cmd += ["--storm", storm, "--storm-year", year, "--bin-width", "5"]
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def _update_cross_anim_info(self):
        """Live '→ N frames' readout: span (Hrs) divided by frame spacing (Step),
        plus the frame at hour zero."""
        if not self.cross_animate.isChecked():
            self.cross_anim_info.setText("")
            return
        try:
            hours = int(self.cross_anim_hours.text().strip() or "24")
            step_txt = self.cross_anim_step.text().strip()
            step = int(step_txt) if step_txt else (3 if self.cross_model.currentText() == "GFS" else 1)
            if hours > 0 and step > 0:
                self.cross_anim_info.setText(f"→ {hours // step + 1} frames")
                return
        except ValueError:
            pass
        self.cross_anim_info.setText("")

    def on_run_cross_section(self):
        start_loc = self.cross_start.text().strip()
        end_loc = self.cross_end.text().strip()
        via_text = self.cross_via.text().strip()
        steps = self.cross_steps.text().strip()
        date_str = self.cross_date.text().strip()
        time_str = self.cross_time.text().strip()
        model = self.cross_model.currentText().lower()
        if not self.validate_cross_section_loc(start_loc):
            self._error("Invalid format for Start (requires lat,lon or ICAO).")
            return
        if not self.validate_cross_section_loc(end_loc):
            self._error("Invalid format for End (requires lat,lon or ICAO).")
            return
        vias = re.split(r'[;\s]+', via_text) if via_text else []
        vias = [v for v in vias if v]
        for v in vias:
            if not self.validate_cross_section_loc(v):
                self._error(f"Invalid Via waypoint '{v}' (requires lat,lon or ICAO).")
                return
        cmd = ([sys.executable, SCRIPT_FILES["cross_section"], start_loc] + vias
               + [end_loc, "--model", model])
        if date_str:
            if not re.match(r'^\d{8}$', date_str):
                self._error("Date must be YYYYMMDD (e.g., 20260715).")
                return
            cmd.extend(["--date", date_str])
        if time_str:
            if not re.match(r'^([01]\d|2[0-3])[0-5]\d$', time_str):
                self._error("Time must be HHMM zulu (e.g., 0600).")
                return
            cmd.extend(["--time", time_str])
        if steps:
            if not steps.isdigit():
                self._error("Steps must be a number.")
                return
            cmd.extend(["--steps", steps])
        if self.cross_animate.isChecked():
            hours = self.cross_anim_hours.text().strip() or "24"
            step = self.cross_anim_step.text().strip()
            if not hours.isdigit() or int(hours) <= 0:
                self._error("Animation hours must be a positive number.")
                return
            cmd.extend(["--animate", hours])
            if step:
                if not step.isdigit() or int(step) <= 0:
                    self._error("Animation step must be a positive number of hours.")
                    return
                cmd.extend(["--anim-step", step])
            self._spawn_job(cmd, None, want_anim=True)
        else:
            self._spawn_job(cmd, "cross_section.png")

    def on_run_airsigmet(self):
        region = self.airsig_region.currentText()
        hazard = self.airsig_hazard.currentText()
        cmd = [sys.executable, SCRIPT_FILES["airsigmet"],
               "--region", region, "--hazard", hazard]
        # DYNAMIC_CONUS: the runner greps stdout for the saved PNG path
        # (airsigmet_map.py prints "✅ Generated <path>").
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    @staticmethod
    def _normalize_storm_id(raw):
        s = re.sub(r'[^A-Za-z0-9]', '', raw or '').upper()
        if not s:
            return None, None
        suffix_basin = {'L': 'AL', 'W': 'WP', 'E': 'EP', 'C': 'CP',
                        'S': 'SH', 'P': 'SH', 'A': 'IO', 'B': 'IO'}
        _now = datetime.now(timezone.utc)
        year = str(_now.year)

        def _season_year(basin):
            if basin == 'SH' and _now.month >= 7:
                return str(_now.year + 1)
            return year

        m = re.fullmatch(r'(\d{1,2})([LWECSPAB])', s)
        if m:
            basin = suffix_basin[m.group(2)]
            return f"{basin}{m.group(1).zfill(2)}{_season_year(basin)}", basin
        m = re.fullmatch(r'([A-Z]{2})(\d{2})(\d{4})?', s)
        if m:
            basin = m.group(1)
            return f"{basin}{m.group(2)}{m.group(3) or _season_year(basin)}", basin
        return None, None

    def on_run_tropical(self):
        action = self.trop_action.currentText()
        show_sat = "true" if self.trop_sat.isChecked() else "false"
        storm_id, basin = self._normalize_storm_id(self.trop_storm_id.text())
        if not storm_id:
            self._error("Enter a storm ID like 95W, WP952026, AL05, or AL052026.")
            return
        if basin in ("WP", "SH", "IO"):
            script_name = SCRIPT_FILES.get("trop_wpac")
            spag_cmd, marine_cmd = "spaghetti_wpac", "marine_key_messages_wpac"
        elif basin in ("EP", "CP"):
            # NHC's other basin. Shares the ATL script's data plumbing but not its
            # domain, cone table or satellite -- see tropical_epac.py.
            script_name = SCRIPT_FILES.get("trop_epac")
            spag_cmd, marine_cmd = "spaghetti_epac", "marine_key_messages_epac"
        else:
            script_name = SCRIPT_FILES.get("trop_atl")
            spag_cmd, marine_cmd = "spaghetti_atl", "marine_key_messages_atl"
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        if action == "Spaghetti Tracks":
            command = [sys.executable, script_name, spag_cmd, storm_id, show_sat]
            self._preflight_then_spaghetti(storm_id, command)
        elif action == "Marine Key Messages":
            command = [sys.executable, script_name, marine_cmd, storm_id]
            self._spawn_job(command, output_image_name="DYNAMIC_CONUS")

    def on_run_tc_diag(self):
        storm_id, _basin = self._normalize_storm_id(self.tcdiag_storm.text())
        if not storm_id:
            self._error("Enter a storm ID like 09W, WP092026, AL05, or AL052026.")
            return
        script = SCRIPT_FILES.get("tc_diag")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        prod = self.tcdiag_product.currentText()
        mode = ({"Vertical Shear Trend": "shear",
                 "Satellite Intensity Consensus": "consensus",
                 "Intensity Consensus (MSLP)": "consensus_mslp",
                 "Dvorak Trend": "dvorak"}).get(prod, "shear")
        cmd = [sys.executable, script, mode, storm_id]
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_tc_ace(self):
        script = SCRIPT_FILES.get("tc_ace")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        target = self.tcace_target.text().strip()
        basin = {"AL": "AL", "ATL": "AL", "ATLANTIC": "AL",
                 "EP": "EP", "EPAC": "EP", "EASTPAC": "EP",
                 "CP": "CP", "CPAC": "CP", "WP": "WP", "WPAC": "WP",
                 "WESTPAC": "WP", "IO": "IO", "NIO": "IO",
                 "SH": "SH", "SHEM": "SH"}.get(target.upper())
        storm_id, _sb = self._normalize_storm_id(target) if target else (None, None)
        season = self.tcace_product.currentText().startswith("Season")
        # One target box takes both shapes; when the text clearly means the
        # other mode, aim the combo so Generate does what the input meant
        # (palette runs land here with the combo still at its default).
        if season and not basin and storm_id:
            season = False
            self.tcace_product.setCurrentText("Storm ACE")
        elif not season and not storm_id and basin:
            season = True
            self.tcace_product.setCurrentText("Season ACE (Basin)")
        if season:
            if not basin:
                self._error("Enter a basin: AL, EP, CP, WP, IO, or SH "
                            "(atl/epac/cpac/wpac/nio/shem also work) — or a "
                            "storm ID like 12W for the storm chart.")
                return
            cmd = [sys.executable, script, "season", basin]
        else:
            if not storm_id:
                self._error("Enter a storm ID like 12W, WP122026, AL05, or "
                            "AL052026 — or a basin like WP for the season chart.")
                return
            cmd = [sys.executable, script, "storm", storm_id]
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    # -- AI TC discussion ---------------------------------------------------
    def _tc_discussion_ready(self):
        """(ok, why-not) for the TC-discussion controls."""
        script = SCRIPT_FILES.get("tc_discussion")
        if not (script and os.path.exists(script)):
            return False, f"Script not found: {script}"
        if fb_ai is None or not fb_ai.available():
            return False, (fb_ai.unavailable_reason() if fb_ai else
                           "AI features are unavailable in this install.")
        return True, ""

    def on_pick_active_storm(self):
        """Worldwide active-storm menu for the Active Storm section.

        Two feeds, merged: NHC's CurrentStorms (AL/EP/CP, with intensity)
        and the NRL tcweb worldwide list (adds WP/IO/SH + invests). One
        pick fills every per-storm row via _apply_active_storm."""
        btn = self.storm_pick_btn
        btn.setEnabled(False)
        btn.setText("checking…")

        def _work():
            nhc, nrl, errs = [], [], []
            try:
                import tc_discussion
                nhc = tc_discussion.list_active_storms() or []
            except Exception as e:                    # noqa: BLE001
                errs.append(f"NHC: {e}")
            try:
                import sat_tcweb
                nrl = sat_tcweb.active_storms() or []
            except Exception as e:                    # noqa: BLE001
                errs.append(f"NRL tcweb: {e}")
            return {"nhc": nhc, "nrl": nrl, "errs": errs}

        def _done(result):
            btn.setEnabled(True)
            btn.setText("🌀 Pick active storm…")
            if isinstance(result, Exception):
                self._error(f"Storm list failed.\n\n{result}")
                return
            nhc, nrl, errs = result["nhc"], result["nrl"], result["errs"]
            if not nhc and not nrl:
                if errs:
                    self._error("Could not reach either storm feed.\n\n"
                                + "\n".join(errs))
                else:
                    self._info("No active storms",
                               "Neither NHC nor the NRL worldwide feed has "
                               "an active system right now.")
                return
            menu = QMenu(self)
            seen = set()

            def _add(sid, name, extra):
                if sid in seen:
                    return
                seen.add(sid)
                menu.addAction(f"{name or sid}  ({sid}){extra}",
                               lambda _c=False, s=sid, n=name:
                               self._apply_active_storm(s, n))

            if nhc:
                menu.addSection("NHC — Atlantic / E+C Pacific")
                for s in nhc:
                    _add(s['id'], s['name'],
                         f" — {s['vmax_kt']} kt / {s['mslp_mb']} mb")
            # tcweb ids run "wp092026" (invests may carry a longer suffix);
            # keep the leading basin+number+year and show invests last.
            named, invests = [], []
            for s in nrl:
                m = re.match(r"^([a-z]{2})(\d{2})(\d{4})",
                             str(s.get("id") or "").lower())
                if not m:
                    continue
                sid = "".join(m.groups()).upper()
                (invests if int(m.group(2)) >= 90 else named).append((sid, s))
            if named or invests:
                menu.addSection("NRL / JTWC — worldwide")
                for sid, s in named + invests:
                    vmax = s.get("vmax")
                    _add(sid, (s.get("name") or "").upper(),
                         f" — {vmax:.0f} kt" if vmax else "")
            menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

        self._run_ai(_work, _done)

    def _apply_active_storm(self, sid, name=""):
        """Aim every per-storm row at `sid` (a full ATCF id, AL052026)."""
        for entry in (self.trop_storm_id, self.meso_storm, self.tcdiag_storm):
            entry.setText(sid)
        if self.tcace_product.currentText().startswith("Storm"):
            # ACE row only when it's already in Storm mode — in season mode
            # the box holds a basin, not a storm id.
            self.tcace_target.setText(sid)
        basin = sid[:2]
        try:
            num = int(sid[2:4])
        except ValueError:
            num = 0
        if num < 90:
            # TC Discussion covers NHC + JTWC storms but not invests —
            # there's no official forecast to reason about yet.
            self.tcdisc_storm.setText(sid)
        if basin in ("AL", "EP", "CP"):
            # Recon is NHC-only; its feed doesn't cover JTWC basins.
            self.recon_storm.setText(sid)
            self.recon_basin.setCurrentText(
                "Atlantic" if basin == "AL" else "E. Pacific")
        pretty = f"{name} ({sid})" if name and name != sid else sid
        self.storm_pick_status.setText(f"→ {pretty}")
        for w in getattr(self, "_active_storm_rows", []):
            self._flash_row(w)

    def _wire_storm_validation(self, entry, allow_name=False):
        """Live-tint a storm-ID entry: good once _normalize_storm_id accepts
        it, neutral while a valid id could still be completed, bad when no
        amount of further typing can save it. allow_name leaves alphabetic
        input neutral (TC Discussion resolves names at run time)."""
        def _check(text):
            t = (text or "").strip()
            if not t:
                _set_valid(entry, None)
                return
            if allow_name and re.fullmatch(r"[A-Za-z][A-Za-z\- ]*", t):
                _set_valid(entry, None)
                return
            if self._normalize_storm_id(t)[0]:
                _set_valid(entry, True)
            elif re.fullmatch(r"\d{1,2}|[A-Za-z]{1,2}|[A-Za-z]{2}\d{1,6}", t):
                _set_valid(entry, None)                # still typing
            else:
                _set_valid(entry, False,
                           "Doesn't look like a storm ID — try 09W, WP09, "
                           "AL05 or AL052026."
                           + ("\nAn active storm's name works too."
                              if allow_name else ""))
        entry.textChanged.connect(_check)

    def _wire_date_entry(self, entry, fmt):
        """Friendly date entry: while typing, a parseable value tints good
        and anything else stays neutral; on Enter/focus-out the text is
        REWRITTEN into the canonical `fmt` (so 'yesterday' or 7/30 becomes
        what the script expects) and only then can it tint bad."""
        def _live(text):
            got = _friendly_date(text, fmt)
            _set_valid(entry, True if got else None)

        def _finish():
            got = _friendly_date(entry.text(), fmt)
            if got is None:
                _set_valid(entry, False,
                           "Can't read this as a date — try 20260730, "
                           "2026-07-30, 7/30, 'today', 'yesterday' or a "
                           "day offset like -2.")
            elif got != entry.text().strip():
                entry.setText(got)
        entry.textChanged.connect(_live)
        entry.editingFinished.connect(_finish)

    def _wire_time_entry(self, entry, colon):
        """HH:MM / HHMM entry: normalized on focus-out to the colon style the
        target script wants; live tint while typing."""
        def _norm(text):
            m = re.fullmatch(r"\s*([01]?\d|2[0-3]):?([0-5]\d)\s*", text or "")
            if not m:
                return None
            return (f"{int(m.group(1)):02d}:{m.group(2)}" if colon
                    else f"{int(m.group(1)):02d}{m.group(2)}")

        def _live(text):
            t = (text or "").strip()
            _set_valid(entry, True if t and _norm(t) else None)

        def _finish():
            t = entry.text().strip()
            if not t:
                return
            got = _norm(t)
            if got is None:
                _set_valid(entry, False,
                           "Can't read this as a time — 24-hour HH:MM or "
                           "HHMM, e.g. 0600 or 18:30.")
            elif got != t:
                entry.setText(got)
        entry.textChanged.connect(_live)
        entry.editingFinished.connect(_finish)

    def _date_btn(self, entry, fmt):
        """A 📅 button opening a calendar popup that fills `entry` in `fmt`."""
        btn = QPushButton("📅")
        btn.setObjectName("Outline")
        btn.setMinimumWidth(34)
        btn.setToolTip("Pick the date on a calendar. The field also takes "
                       "'today', 'yesterday', 7/30, or a day offset like -2.")

        def _open():
            menu = QMenu(self)
            cal = QCalendarWidget(menu)
            cal.setGridVisible(False)
            act = QWidgetAction(menu)
            act.setDefaultWidget(cal)
            menu.addAction(act)
            got = _friendly_date(entry.text(), fmt)
            if got:
                try:
                    d = datetime.strptime(got, fmt)
                    cal.setSelectedDate(QDate(d.year, d.month, d.day))
                except ValueError:
                    pass
            cal.clicked.connect(lambda qd: (
                entry.setText(qd.toPyDate().strftime(fmt)), menu.close()))
            menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))
        btn.clicked.connect(_open)
        return btn

    def on_pick_tc_storm(self):
        """Fetch the active-storm list off-thread and offer it as a menu."""
        script = SCRIPT_FILES.get("tc_discussion")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        btn = self.tcdisc_pick_btn
        btn.setEnabled(False)
        btn.setText("checking…")

        def _work():
            try:
                import tc_discussion
                return tc_discussion.list_active_storms_worldwide()
            except Exception as e:                   # noqa: BLE001
                return e

        def _done(result):
            btn.setEnabled(True)
            btn.setText("Active storms…")
            if isinstance(result, Exception) or result is None:
                self._error(f"Could not fetch the active-storm list.\n\n"
                            f"{result}")
                return
            if not result:
                self._info("No active storms",
                           "No agency has an active warning out — NHC "
                           "(Atlantic, E+C Pacific) or JTWC (W. Pacific, "
                           "Indian Ocean, S. Hemisphere).")
                return
            menu = QMenu(self)
            for s in result:
                bits = [f"{s['vmax_kt']} kt" if s.get('vmax_kt') else "",
                        f"{s['mslp_mb']} mb" if s.get('mslp_mb') else "",
                        s.get('agency', 'NHC')]
                label = (f"{s['name'] or s['id']}  ({s['id']}) — "
                         + " / ".join(b for b in bits if b))
                menu.addAction(label, lambda _c=False, sid=s['id']:
                               self.tcdisc_storm.setText(sid))
            menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

        self._run_ai(_work, _done)

    def on_run_tc_discussion(self):
        ok, why = self._tc_discussion_ready()
        if not ok:
            self._error(why, title="AI features are off")
            return
        storm = self.tcdisc_storm.text().strip()
        if not storm:
            self._error("Pick a storm first — use “Active storms…”, or type a "
                        "name (Erin), or an ATCF id (AL052026, WP122026).")
            return
        # Engine pin applies to BOTH paths so a reviewed draft and an
        # unreviewed one come from the same model (same rule as City 7-Day).
        engine, model_id = _engine_choice(self.tcdisc_engine.currentText())
        # Read the switches once and apply them to BOTH paths, same rule as the
        # engine pin — a reviewed draft and an unreviewed one must be built from
        # the same evidence or the review is reviewing something else.
        want_mw = self.tcdisc_microwave.isChecked()
        want_ir = self.tcdisc_infrared.isChecked()
        if not self.tcdisc_review.isChecked():
            cmd = [sys.executable, SCRIPT_FILES["tc_discussion"], storm]
            if engine:
                cmd += ["--engine", engine]
            if model_id:
                cmd += ["--model", model_id]
            if not want_mw:
                cmd += ["--no-microwave"]
            if not want_ir:
                cmd += ["--no-infrared"]
            self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")
            return

        import tc_discussion as TD

        def _gather():
            s = TD.resolve_storm(storm)
            return TD.gather(s, microwave=want_mw,
                             infrared=want_ir) if s else None

        self._review_discussion(
            f"TC Discussion — {storm}", TD.SECTIONS,
            _gather,
            lambda payload: TD.llm_discussion(payload, model_id, engine),
            # The engine pin has to reach the REVISION too. This was bare
            # `TD.revise`, called with three positional args, so model_id stayed
            # None and the backend was never passed at all -- pinning Claude
            # pinned the draft and let every follow-up fall to AUTO, which
            # resolves to the local model whenever one is installed. A review
            # round answered by a different engine than wrote the draft is not a
            # review of that draft.
            lambda payload, draft, note: TD.revise(
                payload, draft, note, model_id=model_id, backend=engine),
            lambda payload, draft: self._spawn_from_draft(
                "tc_discussion", payload, draft),
            text_fn=TD.render_discussion_text,
            parse_fn=TD.parse_discussion_text)

    def _show_report(self, title, text, width=880, height=520):
        """Resizable monospace report window. A QMessageBox clips a multi-line
        aligned table and won't scroll; a read-only QPlainTextEdit never does."""
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(width, height)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(10, 10, 10, 10)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)   # h-scroll, no clip
        f = QFont("DejaVu Sans Mono")
        f.setStyleHint(QFont.StyleHint.Monospace)
        f.setPointSize(10)
        view.setFont(f)
        view.setPlainText(text)
        lay.addWidget(view)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(_btn("Close", dlg.accept, width=80))
        lay.addLayout(row)
        dlg.exec()

    def _run_recon_query(self, mode_args, title, btn, btn_label, timeout=150):
        """Run a tc_recon query subcommand (status / tcpod) in a background
        thread and show its text in a monospace report window. Shared by the
        Check Active + Planned buttons."""
        script = SCRIPT_FILES.get("tc_recon")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        basin = {"Atlantic": "atl", "E. Pacific": "epac"}.get(
            self.recon_basin.currentText(), "both")
        cmd = [sys.executable, script] + mode_args + ["--basin", basin]
        storm = self.recon_storm.text().strip()
        if storm:
            cmd += ["--storm", storm]
        btn.setEnabled(False)
        btn.setText("checking…")

        def _work():
            body, err, found = "", None, []
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True,
                                      timeout=timeout)
                # Drop the machine-readable lines from the human readout — and
                # keep the MISSION ones, which fill the picker for free: status
                # already decoded these flights, so Check Active leaves you able
                # to plot what it just found without a second scan.
                lines = []
                for ln in (proc.stdout or "").splitlines():
                    if ln.startswith("STATUS "):
                        continue
                    if ln.startswith("MISSION "):
                        key, _sep, label = ln[len("MISSION "):].partition("|")
                        if key.strip():
                            found.append((key.strip(),
                                          label.strip() or key.strip()))
                        continue
                    lines.append(ln)
                body = "\n".join(lines).strip()
                if not body:
                    tail = (proc.stderr or "").strip().splitlines()
                    err = ("No output from the recon check.\n"
                           + (tail[-1] if tail else f"exit {proc.returncode}"))
            except subprocess.TimeoutExpired:
                err = (f"Recon check timed out ({timeout} s) — the NHC archive "
                       "may be slow right now. Try again in a moment.")
            except Exception as e:
                err = f"Recon check failed: {e}"

            def _apply():
                btn.setEnabled(True)
                btn.setText(btn_label)
                if found and (self.recon_basin.currentText(),
                              self.recon_storm.text().strip()) == scanned_under:
                    self._fill_recon_missions(found)
                if err:
                    self._error(err, title="Aircraft Recon")
                else:
                    self._show_report(title, body)
            self.sig_invoke.emit(_apply)

        scanned_under = (self.recon_basin.currentText(), storm)
        threading.Thread(target=_work, daemon=True).start()

    def on_check_recon(self):
        """What's flying RIGHT NOW — live HDOB/vortex/drop activity, no schedule."""
        self._run_recon_query(["status", "--no-tcpod"],
                              "Aircraft Recon — live status",
                              self.recon_check_btn, "Check Active")

    def on_planned_recon(self):
        """Scheduled sorties from the Tropical Cyclone Plan of the Day (TCPOD)."""
        self._run_recon_query(["tcpod"],
                              "Aircraft Recon — planned sorties (TCPOD)",
                              self.recon_planned_btn, "Planned", timeout=60)

    # The two standing entries of the mission menu. Data "" = let tc_recon take
    # the newest flight (its default); "all" = render every one in the window.
    _RECON_NEWEST = "Newest mission"
    _RECON_ALL = "All missions · last 4 days"

    def _fill_recon_missions(self, found=()):
        """Rebuild the mission menu: the two standing choices, then one entry
        per flight the scan turned up (newest first), each carrying its
        CALLSIGN-MISSIONID as item data. Called with no missions to reset.

        The current pick survives a rebuild when the same mission is still in
        the new list — a rescan mid-storm shouldn't move the aircraft you were
        working under your cursor."""
        cur = self.recon_mission.currentData()
        self.recon_mission.blockSignals(True)
        self.recon_mission.clear()
        self.recon_mission.addItem(self._RECON_NEWEST, "")
        self.recon_mission.addItem(self._RECON_ALL, "all")
        for key, label in found:
            self.recon_mission.addItem(label, key)
            # The closed box is narrow; the popup is wide and the tooltip wider
            # still, so a long label reads in full either way.
            self.recon_mission.setItemData(self.recon_mission.count() - 1,
                                           label, Qt.ItemDataRole.ToolTipRole)
        if not found:
            # Say so, in the menu. Two entries and no aircraft reads like the
            # picker is broken rather than unloaded — which is exactly how it
            # looks when you open it before scanning anything.
            self.recon_mission.addItem("— ⟳ or Check Active to list flights —",
                                       "")
            item = self.recon_mission.model().item(
                self.recon_mission.count() - 1)
            if item is not None:
                item.setEnabled(False)
        idx = self.recon_mission.findData(cur) if cur else 0
        self.recon_mission.setCurrentIndex(max(idx, 0))
        self.recon_mission.blockSignals(False)

    def on_recon_find_missions(self):
        """Inventory the recon missions in the window and load them into the
        picker (tc_recon 'list' prints one MISSION key|label line per flight).
        Same archive scan the plot does, so it is not instant."""
        script = SCRIPT_FILES.get("tc_recon")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        basin = {"Atlantic": "atl", "E. Pacific": "epac"}.get(
            self.recon_basin.currentText(), "both")
        cmd = [sys.executable, script, "list", "--basin", basin]
        storm = self.recon_storm.text().strip()
        if storm:
            cmd += ["--storm", storm]
        scanned_under = (self.recon_basin.currentText(), storm)
        self.recon_mission.blockSignals(True)
        self.recon_mission.clear()
        self.recon_mission.addItem("scanning the archive…", "")
        self.recon_mission.blockSignals(False)
        self.recon_find_btn.setEnabled(False)

        def _probe():
            found, why = [], None
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True,
                                      timeout=300)
                for ln in (proc.stdout or "").splitlines():
                    if ln.startswith("MISSION "):
                        key, _sep, label = ln[len("MISSION "):].partition("|")
                        key = key.strip()
                        if key:
                            found.append((key, label.strip() or key))
                if not found:
                    said = [ln for ln in (proc.stdout or "").splitlines()
                            if ln.startswith(("No recon missions",
                                              "SCRIPT FAILED"))]
                    tail = (proc.stderr or "").strip().splitlines()
                    why = (said[0] if said else
                           (tail[-1] if tail else f"exit {proc.returncode}"))
            except subprocess.TimeoutExpired:
                why = ("The mission scan timed out (5 min) — the NHC recon "
                       "archive may be slow right now. Try again, or narrow it "
                       "with a basin and a storm filter.")
            except Exception as e:
                why = f"Mission scan failed: {e}"

            def _apply():
                self.recon_find_btn.setEnabled(True)
                # The scan takes a minute or two of archive reads; if the
                # filters moved while it ran, its answer is about a different
                # question. The reset the filter change already did stands.
                if (self.recon_basin.currentText(),
                        self.recon_storm.text().strip()) != scanned_under:
                    return
                self._fill_recon_missions(found)
                if not found:
                    self._info("Aircraft Recon", why)
            self.sig_invoke.emit(_apply)

        threading.Thread(target=_probe, daemon=True).start()

    def on_run_recon(self):
        script = SCRIPT_FILES.get("tc_recon")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        basin = {"Atlantic": "atl", "E. Pacific": "epac"}.get(
            self.recon_basin.currentText(), "both")
        product = {"Track Map": "map", "Time Series": "ts",
                   "Dropsonde Skew-Ts": "drops", "Drop Composite Sheet": "sheet",
                   "Everything": "all"}.get(
            self.recon_product.currentText(), "both")
        cmd = [sys.executable, script, "plot", "--basin", basin,
               "--product", product]
        storm = self.recon_storm.text().strip()
        if storm:
            cmd += ["--storm", storm]
        # Empty = tc_recon's own newest-flight default, so the command line
        # stays exactly what it was before the picker existed.
        mission = (self.recon_mission.currentData() or "").strip()
        if mission:
            cmd += ["--mission", mission]
        # DYNAMIC_CONUS: the runner scrapes '✅ Generated <path>' lines, so the
        # map and the time series both land in the result deck — and with 'All
        # missions', every flight's products do too.
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    _MESO_PRODUCT_KEYS = {
        "Sfc MSLP + 10-m wind": "mslp_wind10", "Sfc MSLP + PWAT": "mslp_pwat",
        "Simulated radar + MSLP": "radar", "700-300 mb mean RH + Z500": "rh_700_300",
        "850/700-mb heights + 850 wind": "h850_700_wind",
        "850 vort + Z850/Z500 + wind": "vort", "Simulated IR": "sim_ir",
        "850-mb theta-e + MSLP": "thetae_850", "Surface CAPE + MSLP": "cape",
        "W-E cross section": "xsect"}
    _MESO_MODEL_KEYS = {"HAFS-A": "hfsa", "HAFS-B": "hfsb", "HWRF": "hwrf", "HMON": "hmon",
                        "HAFS-A-Parent": "hfsa-parent", "HAFS-B-Parent": "hfsb-parent",
                        "HWRF-Parent": "hwrf-parent", "HMON-Parent": "hmon-parent"}

    def on_meso_find_cycles(self):
        storm_id, _ = self._normalize_storm_id(self.meso_storm.text())
        if not storm_id:
            self._error("Enter a storm ID like 09W or WP092026.")
            return
        script = SCRIPT_FILES.get("meso_wpac")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        model = self._MESO_MODEL_KEYS.get(self.meso_model.currentText(), "hfsa")
        self.meso_cycle.blockSignals(True)
        self.meso_cycle.clear(); self.meso_cycle.addItem("probing...")
        self.meso_cycle.setCurrentText("probing...")
        self.meso_cycle.blockSignals(False)

        def _probe():
            vals, why = [], None
            try:
                proc = subprocess.run([sys.executable, script, "cycles", storm_id, model],
                                      capture_output=True, text=True, timeout=240)
                m = re.search(r"^CYCLES (\S+)", proc.stdout, re.M)
                vals = (m.group(1).split(",") if m and m.group(1) != "none" else [])
                if not vals and not m and proc.returncode != 0:
                    tail = (proc.stderr or "").strip().splitlines()
                    why = "probe crashed: " + (tail[-1] if tail else f"exit {proc.returncode}")
            except subprocess.TimeoutExpired:
                why = ("NOMADS probe timed out (4 min). NOMADS may be slow right now; "
                       "try again, or type a cycle like 2026070412 manually.")
            except Exception as e:
                why = f"probe failed: {e}"

            def _apply():
                self.meso_cycle.blockSignals(True)
                self.meso_cycle.clear()
                if vals:
                    disp = [f"{v[:8]} {v[8:]}Z" for v in vals]
                    self.meso_cycle.addItems(disp)
                    self.meso_cycle.setCurrentText(disp[0])
                    self.meso_cycle.blockSignals(False)
                else:
                    self.meso_cycle.addItem("latest")
                    self.meso_cycle.setCurrentText("latest")
                    self.meso_cycle.blockSignals(False)
                    self._info("Meso Model",
                               why or f"No {self.meso_model.currentText()} cycles found "
                               f"on NOMADS for {storm_id}.")
            self.sig_invoke.emit(_apply)

        threading.Thread(target=_probe, daemon=True).start()

    def on_run_meso(self):
        storm_id, _ = self._normalize_storm_id(self.meso_storm.text())
        if not storm_id:
            self._error("Enter a storm ID like 09W or WP092026.")
            return
        script = SCRIPT_FILES.get("meso_wpac")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        model = self._MESO_MODEL_KEYS.get(self.meso_model.currentText(), "hfsa")
        product = self._MESO_PRODUCT_KEYS.get(self.meso_product.currentText(), "mslp_wind10")
        cyc = (self.meso_cycle.currentText() or "latest").strip()
        if cyc in ("probing...", ""):
            cyc = "latest"
        m_cyc = re.fullmatch(r"(\d{8}) (\d{2})Z", cyc)
        if m_cyc:
            cyc = m_cyc.group(1) + m_cyc.group(2)
        fps = self._read_fps(self.meso_fps, 8)
        self._anim_reset()
        if self.meso_anim.isChecked():
            a, b = self.meso_rng.get()
            command = [sys.executable, script, "anim", storm_id, model, product, cyc,
                       "6", fps, f"{a}-{b}"]
            self._spawn_job(command, want_anim=True)
            return
        fhr = (self.meso_fhr.currentText() or "0").strip() or "0"
        if not fhr.isdigit():
            self._error("FHR must be a single hour (0-126) for a single image; "
                        "ranges are for Animate.")
            return
        command = [sys.executable, script, "plot", storm_id, model, product, cyc, fhr]
        self._spawn_job(command, output_image_name="DYNAMIC_CONUS")

    def on_run_7day_outlook(self):
        basin = self.trop_outlook_basin.currentText()
        if basin == "W. Pacific":
            script_key = "trop_outlook_wpac"
            base_name = "wpac_tropical_outlook.png"
        elif basin == "E. Pacific":
            script_key = "trop_outlook_epac"
            base_name = "epac_tropical_outlook.png"
        else:
            script_key = "trop_outlook"
            base_name = "atl_tropical_outlook.png"
        script_name = SCRIPT_FILES.get(script_key)
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        output_name = os.path.join(self._out_dir(os.path.splitext(os.path.basename(script_name))[0]), base_name)
        command = [sys.executable, script_name, output_name]
        self._spawn_job(command, output_image_name="DYNAMIC_CONUS")

    def on_run_atl_shear(self):
        _sb = self.shear_basin.currentText()
        if _sb == "W. Pacific":
            script_key, base_name = "wpac_shear", "wpac_shear_map.png"
        elif _sb == "E. Pacific":
            script_key, base_name = "epac_shear", "epac_shear_map.png"
        else:
            script_key, base_name = "atl_shear", "atl_shear_map.png"
        script_name = SCRIPT_FILES.get(script_key)
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        output_name = os.path.join(self._out_dir(os.path.splitext(os.path.basename(script_name))[0]), base_name)
        command = [sys.executable, script_name, output_name]
        self._spawn_job(command, output_image_name="DYNAMIC_CONUS")

    def on_run_sst_currents(self):
        _ob = self.sst_basin.currentText()
        if _ob == "W. Pacific":
            script_key, base_name = "wpac_sst_currents", "wpac_sst_currents.png"
        elif _ob == "E. Pacific":
            script_key, base_name = "epac_sst_currents", "epac_sst_currents.png"
        else:
            script_key, base_name = "atl_sst_currents", "atl_sst_currents.png"
        script_name = SCRIPT_FILES.get(script_key)
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        output_name = os.path.join(self._out_dir(os.path.splitext(os.path.basename(script_name))[0]), base_name)
        command = [sys.executable, script_name, output_name]
        self._spawn_job(command, output_image_name="DYNAMIC_CONUS")

    def on_run_gfswave(self):
        _prod = {"Sig wave height": "htsgw", "Primary swell": "swell",
                 "Wind-sea": "windsea", "Swell trains": "swelltrains",
                 "Point forecast": "point"}[self.wave_product.currentText()]
        _region = {"Global": "global", "Atlantic": "atlantic", "E. Pacific": "epac",
                   "W. Pacific": "wpac", "US East": "useast", "US West": "uswest",
                   "Mideast": "mideast"}[self.wave_region.currentText()]
        script_name = SCRIPT_FILES.get("gfswave_maps")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        out_dir = self._out_dir("gfswave_maps")
        if _prod == "point":
            # lat/lon from the point field ("34.0/-73.0", "34,-73", "34 -73").
            parts = [p for p in re.split(r'[,/\s]+', self.wave_pt.text().strip()) if p]
            if len(parts) != 2:
                self._error("Point forecast needs lat/lon, e.g. 34.0/-73.0")
                return
            output_name = os.path.join(out_dir, "gfswave_point.png")
            cmd = [sys.executable, script_name, "point", output_name,
                   "--lat", parts[0], "--lon", parts[1]]
            # The fhr field doubles as the forecast-hour spec for a point run when
            # it looks like one (e.g. 0-120/6); a bare "0" falls back to the default.
            hspec = self.wave_fhr.text().strip()
            if any(c in hspec for c in '-,') :
                cmd += ["--hours", hspec]
        else:
            fhr = (self.wave_fhr.text().strip() or "0").split('-')[0].split(',')[0]
            output_name = os.path.join(out_dir, f"gfswave_{_prod}_{_region}.png")
            cmd = [sys.executable, script_name, _prod, output_name,
                   "--region", _region, "--fhr", fhr]
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    @staticmethod
    def _bathy_is_route(text):
        """True when the location box holds profile waypoints rather than one
        place. Two or more bare lat,lon pairs separated by spaces is a route;
        anything with a letter in it (a place name, @file, utm:, bbox:) is a
        location and goes to the parser instead."""
        t = (text or "").strip()
        if not t or re.search(r'[A-Za-z@{]', t):
            return False
        pairs = [c for c in t.replace(';', ' ').split() if c.count(',') == 1]
        return len(pairs) >= 2

    def on_open_bathy_map(self):
        """Open the interactive bathymetry map — the click-and-explore half of
        the product, in its own in-app window.

        It needs a live backend (every click is a depth query), so this starts
        the bundled loopback server on a port the OS hands us and points the
        window at it. A fixed port would collide with a second FrostByte, or
        with whatever else on the machine claimed 8765 first."""
        import socket

        app_py = os.path.join(fb_paths.BASE_DIR, "bathy_web", "app.py")
        if not os.path.exists(app_py):
            self._error(f"Interactive map not found:\n{app_py}")
            return

        win = getattr(self, "_bathy_map_win", None)
        if win is not None and win.isVisible():
            win.raise_(); win.activateWindow()
            return

        with socket.socket() as s:                # port 0 = let the OS choose
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url = f"http://127.0.0.1:{port}/"
        try:
            proc = subprocess.Popen(
                [sys.executable, app_py, "--port", str(port), "--no-browser"],
                cwd=fb_paths.BASE_DIR, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True,
                start_new_session=(os.name == "posix"))
        except OSError as e:
            self._error(f"Could not start the bathymetry map server:\n{e}")
            return

        # Wait for it to actually accept. Loading the page before the socket is
        # listening shows a Chromium connection error that never retries.
        for _ in range(80):                       # ~8 s
            if proc.poll() is not None:
                out = (proc.stdout.read() or "").strip() if proc.stdout else ""
                self._error("The bathymetry map server exited immediately.\n\n"
                            + (out[-800:] or "No output."))
                return
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            try:
                os.killpg(proc.pid, signal.SIGTERM) if os.name == "posix" else proc.terminate()
            except OSError:
                pass
            self._error("The bathymetry map server did not come up in time.")
            return

        if not HAVE_WEBENGINE:                    # no in-app pane: use the browser
            self._bathy_map_proc = proc
            webbrowser.open(url)
            self._info("Bathymetry map",
                       f"Serving on {url} — opened in your browser.\n\n"
                       "It stops when you quit FrostByte.")
            return
        # Bridge so the map can hand what it is showing straight to the
        # product — see _on_bathy_map_action.
        bridge = None
        if QWebChannel is not None:
            bridge = WebPageBridge()
            bridge.acted.connect(self._on_bathy_map_action)
            self._bathy_map_bridge = bridge          # keep it alive with us
        self._bathy_map_win = ServedPageWindow(
            "FrostByte — Bathymetry (interactive)", url, proc, parent=self,
            bridge=bridge)
        self._bathy_map_win.show()

    def _on_bathy_map_action(self, payload):
        """The map's "Render this in FrostByte" button: {"kind":"render",
        "mode":"point"|"line"|"area", "location":"..."}.

        The map sends the SAME text the location box accepts, so this fills the
        row and presses Generate rather than owning a second way to describe a
        place. Without it you have to read coordinates off the map and retype
        them, which is where a sign gets dropped."""
        try:
            d = json.loads(payload)
        except Exception:                                      # noqa: BLE001
            return
        if d.get("kind") != "render":
            return
        product = {"point": "Spot depth", "line": "Profile (route)",
                   "area": "Depth map"}.get(d.get("mode"))
        loc = (d.get("location") or "").strip()
        if not product or not loc:
            return
        if self.bathy_product.findText(product) >= 0:
            self.bathy_product.setCurrentText(product)
        self.bathy_loc.setText(loc)
        # Show the user where their click landed: the job appears in the Jobs
        # panel behind the map window, which is otherwise invisible from there.
        self._specialty_goto("Tropical")
        row = getattr(self, "_specialty_named_rows", {}).get("bathy")
        if row is not None:
            self._flash_row(row)
        self.on_run_bathy()

    def on_run_bathy(self):
        prod = {"Depth map": "depth", "Slope": "slope", "Ruggedness": "rugged",
                "Profile (route)": "profile", "Spot depth": "point"}[
                    self.bathy_product.currentText()]
        loc = self.bathy_loc.text().strip()
        if not loc:
            self._error("Bathymetry needs a location — a place name, coordinates, "
                        "a bbox:, or @file. Hover the box for the full list.")
            return
        script_name = SCRIPT_FILES.get("bathymetry")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        out_dir = self._out_dir("bathymetry")
        output_name = os.path.join(out_dir, f"bathy_{prod}.png")
        cmd = [sys.executable, script_name, prod, output_name]
        # Waypoints go in as --route; everything else is free text for the
        # location parser, which is the ONLY thing that understands notations.
        if self._bathy_is_route(loc):
            if prod != "profile":
                self._error("Those look like route waypoints — pick "
                            "\"Profile (route)\", or give a single location.")
                return
            cmd += ["--route", loc]
        else:
            cmd += ["--location", loc]
        span = self.bathy_span.text().strip()
        if span:
            try:
                float(span)
            except ValueError:
                self._error("Span must be a number of degrees, e.g. 0.5")
                return
            cmd += ["--span", span]
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_meteogram(self):
        icao = self.meteogram_icao.text().strip()
        hours = self.meteogram_hours.text().strip() or "0"
        if not icao or not hours.isdigit():
            self._error("Valid ICAO and hours required.")
            return
        cmd = [sys.executable, SCRIPT_FILES["obs_meteogram"], icao, hours]
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_fcst_meteogram(self):
        loc = self.fcst_meteo_loc.text().strip()
        hours = self.fcst_meteo_hours.text().strip()
        if not loc:
            self._error("Valid ICAO or lat/lon required (e.g., KATL or 34.1/-84.8).")
            return
        cmd = [sys.executable, SCRIPT_FILES["fcst_meteogram"], loc]
        if hours.isdigit():
            cmd.extend(["--hoursforward", hours])
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_gefs_plume(self):
        loc = self.gefs_plume_loc.text().strip()
        hours = self.gefs_plume_hours.text().strip()
        if not loc:
            self._error("Valid ICAO or lat/lon required (e.g., KATL or 34.1/-84.8).")
            return
        cmd = [sys.executable, SCRIPT_FILES["gefs_plume"], loc]
        if hours:
            cmd.extend(["--hours", hours])
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_climate(self):
        prod = {"MJO phase diagram": "mjo", "ENSO monitor": "enso",
                "Teleconnections (AO/NAO/PNA)": "teleconnections"}[
                    self.climate_product.currentText()]
        script = SCRIPT_FILES.get("climate_indices")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        out = os.path.join(self._out_dir("climate_indices"), f"climate_{prod}.png")
        cmd = [sys.executable, script, prod, out]
        if prod == "mjo":
            days = self.climate_days.text().strip()
            if days.isdigit():
                cmd.extend(["--days", days])
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_anomaly(self):
        prod = {"500-hPa height": "z500", "2-m temperature": "t2m",
                "MSLP": "mslp"}[self.anomaly_product.currentText()]
        region = {"Global": "global", "N. Hemisphere": "nhem",
                  "S. Hemisphere": "shem", "CONUS": "conus",
                  "Europe": "europe"}[self.anomaly_region.currentText()]
        script = SCRIPT_FILES.get("anomaly_maps")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        out = os.path.join(self._out_dir("anomaly_maps"),
                           f"anomaly_{prod}_{region}.png")
        cmd = [sys.executable, script, prod, out, "--region", region]
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_cfs_maps(self):
        prod = {"2-m temperature": "t2m", "Precipitation": "prate",
                "Sea-surface temp": "sst", "500-hPa height": "z500",
                "Hovmöller (monthly)": "hovmoller",
                "Hovmöller (weekly, big DL)": "hovmoller_weekly"}[
                    self.cfs_product.currentText()]
        region = {"Global": "global", "N. Hemisphere": "nhem",
                  "S. Hemisphere": "shem", "CONUS": "conus",
                  "North America": "namer", "Europe": "europe",
                  "Tropical Pacific": "tropical_pacific",
                  "Atlantic": "atlantic"}[self.cfs_region.currentText()]
        script = SCRIPT_FILES.get("cfs_maps")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        lead = int(self.cfs_lead.currentText().strip("+ mo"))
        span = 3 if self.cfs_span.currentText().startswith("3") else 1
        if lead + span - 1 > 8:
            self._error("CFS runs 8 months past the initialization month — "
                        f"lead +{lead} with a 3-month season runs past its end.")
            return
        if prod.startswith("hovmoller"):
            # A Hovmoller is a longitude/time panel, so the region combo picks
            # its latitude BAND rather than a map extent — the tropical choices
            # give the equatorial ENSO strip, the northern ones the mid-latitude
            # storm track. SST over the equator, 2-m T over land.
            cadence = "weekly" if prod.endswith("weekly") else "monthly"
            band = {"N. Hemisphere": "midlat_n", "CONUS": "midlat_n",
                    "North America": "midlat_n", "Europe": "midlat_n",
                    "Atlantic": "tropics"}.get(
                        self.cfs_region.currentText(), "equator")
            hov_field = "t2m" if band == "midlat_n" else "sst"
            out = os.path.join(
                self._out_dir("cfs_maps"),
                f"cfs_hovmoller_{hov_field}_{band}_{cadence}.png")
            cmd = [sys.executable, script, "hovmoller", out,
                   "--hov-field", hov_field, "--band", band,
                   "--cadence", cadence]
        else:
            out = os.path.join(self._out_dir("cfs_maps"),
                               f"cfs_{prod}_{region}_lead{lead}.png")
            cmd = [sys.executable, script, prod, out, "--region", region,
                   "--lead", str(lead), "--span", str(span)]
        mem = self.cfs_members.text().strip()
        if mem.isdigit():
            cmd.extend(["--members", mem])
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_cfs_plume(self):
        choice = self.cfs_plume_product.currentText()
        script = SCRIPT_FILES.get("cfs_plume")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        if choice.startswith("Point"):
            loc = self.cfs_meteo_loc.text().strip()
            if not loc:
                self._error("Valid ICAO or lat/lon required "
                            "(e.g., KATL or 34.1/-84.8).")
                return
            tag = loc.replace('/', '_')
            out = os.path.join(self._out_dir("cfs_plume"),
                               f"cfs_seasonal_{tag}.png")
            cmd = [sys.executable, script, "meteogram", out, "--location", loc]
        else:
            box = choice.split()[0].replace("Niño-", "")
            out = os.path.join(self._out_dir("cfs_plume"),
                               f"cfs_nino{box.replace('.', '')}.png")
            cmd = [sys.executable, script, "nino", out, "--box", box]
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_hydro(self):
        prod = {"Flood status (observed)": "floodstatus",
                "Flood outlook (forecast)": "floodoutlook",
                "Streamflow": "streamflow"}[self.hydro_product.currentText()]
        region = {"CONUS": "conus", "Northeast": "northeast",
                  "Southeast": "southeast", "Midwest / Ohio Valley": "midwest",
                  "Southern Plains": "splains", "West": "west"}[
                      self.hydro_region.currentText()]
        script = SCRIPT_FILES.get("hydro_maps")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        out = os.path.join(self._out_dir("hydro_maps"),
                           f"hydro_{prod}_{region}.png")
        cmd = [sys.executable, script, prod, out, "--region", region]
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_hydro_gauge(self):
        loc = self.hydro_gauge_loc.text().strip()
        if not loc:
            self._error("Enter a UGC (GAC117), gauge id (LWRG1), ICAO, or lat/lon "
                        "— or click 🗺 Map to pick a gauge.")
            return
        script = SCRIPT_FILES.get("hydro_maps")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        cmd = [sys.executable, script, "gauge", "--loc", loc]
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_hydro_gauge_map(self):
        """Clickable river-gauge map (sector_map.py): every NWPS gauge as a
        category-colored dot; the nearest to the cursor lights up, a click fills
        the box with its NWS id and, if the dialog's checkbox is on, plots it."""
        dlg = GaugeMapDialog(self)
        if not dlg.exec() or not dlg.picked_key:
            return
        self.hydro_gauge_loc.setText(dlg.picked_key)
        if dlg.generate_now:
            self.on_run_hydro_gauge()

    def on_run_snow(self):
        prod = {"Snow depth (SNODAS)": "snowdepth",
                "Snow water equiv (SNODAS)": "swe",
                "Snowfall — Kuchera (GFS)": "snowfall",
                "Snowfall — 10:1 (GFS)": "snow10"}[self.snow_product.currentText()]
        region = {"CONUS": "conus", "Western U.S.": "west", "Rockies": "rockies",
                  "Sierra / California": "sierra", "Pacific NW / Cascades": "cascades",
                  "Upper Midwest / Great Lakes": "midwest", "Northeast": "northeast",
                  "Europe": "europe", "Middle East": "mideast",
                  "Himalaya / Central Asia": "centasia",
                  "SE Australia / New Zealand": "australia",
                  "Greenland / Arctic": "greenland",
                  "Northern Hemisphere": "nhemis"}[self.snow_region.currentText()]
        script = SCRIPT_FILES.get("snow_maps")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        out = os.path.join(self._out_dir("snow_maps"),
                           f"snow_{prod}_{region}.png")
        cmd = [sys.executable, script, prod, out, "--region", region]
        if prod in ("snowfall", "snow10"):
            cmd += ["--hours", self.snow_hours.currentText().split()[0]]
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_astro(self):
        loc = self.astro_loc.text().strip()
        date_str = self.astro_date.text().strip()
        time_str = self.astro_time.text().strip()
        if not loc:
            self._error("Location required.")
            return
        parsed_loc = loc
        parts = re.split(r'[,\s]+', loc.strip())
        if len(parts) >= 2:
            try:
                lat = float(parts[0]); lon = float(parts[1])
                parsed_loc = f"{lat}/{lon}"
            except ValueError:
                pass
        script_name = SCRIPT_FILES.get("astro", "astro.py")
        cmd = [sys.executable, script_name, parsed_loc]
        if date_str:
            if not (re.match(r'^\d{8}$', date_str) or re.match(r'^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$', date_str)):
                self._error("Date must be YYYYMMDD (e.g., 20260628).")
                return
            cmd.append(date_str)
        if time_str:
            if not re.match(r'^([01]?[0-9]|2[0-3]):([0-5][0-9])$', time_str):
                self._error("Time must be HH:MM.")
                return
            cmd.append(time_str)
        if self.astro_light.isChecked():
            cmd.append("--light")
        # astro.py writes to a dated dir (output/astro/<YYYYMMDD>/) and logs the
        # real path via "✅ Generated <path>". Scrape THAT from the log rather
        # than a bare "astro_plot.png" basename, which resolves against the CWD
        # and silently previews a stale root-level file (the old KVPC default).
        #
        # The Interactive switch used to append --interactive, which had the
        # subprocess stand up its own Tk window beside the app. astro.py now
        # implements render_interactive, so the switch takes the same in-process
        # route every other product's does and the poster lands in the shared
        # viewer — pan, zoom and the same hover readouts, no second toolkit.
        self._spawn_job(cmd, "DYNAMIC_CONUS",
                        interactive=True if self.astro_interactive.isChecked() else None)

    def on_run_live_sky(self):
        """Open the Live Sky window on the Astro row's location.

        Not a job: nothing is rendered to a file and there is nothing to queue,
        so this opens a window directly rather than going through a job card.
        The window is a singleton the app keeps and re-points, the same way the
        interactive viewer is — asking for a second location moves the one
        window instead of stacking another render thread behind it.
        """
        loc = self.astro_loc.text().strip()
        if not loc:
            self._error("Location required.")
            return
        parts = re.split(r'[,\s]+', loc)
        if len(parts) >= 2:
            try:
                loc = f"{float(parts[0])}/{float(parts[1])}"
            except ValueError:
                pass
        try:
            import fb_live_sky
        except Exception as e:
            self._error(f"Live Sky unavailable: {e}")
            return
        try:
            self._live_sky = fb_live_sky.show_live_sky(
                loc, parent=self, window=getattr(self, "_live_sky", None))
        except Exception as e:
            self._error(f"Live Sky failed to open: {e}")

    def on_run_sun_map(self):
        # Global daylight/twilight PlateCarree world map (astro.py sunmap):
        # where the Sun is up, with the civil/nautical/astronomical twilight
        # tiers on the night side. No location; the Date/Time boxes (if set)
        # are interpreted as UTC.
        date_str = self.astro_date.text().strip()
        time_str = self.astro_time.text().strip()
        script_name = SCRIPT_FILES.get("astro", "astro.py")
        cmd = [sys.executable, script_name, "sunmap"]
        if date_str:
            if not (re.match(r'^\d{8}$', date_str) or re.match(r'^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$', date_str)):
                self._error("Date must be YYYYMMDD (e.g., 20260628).")
                return
            cmd.append(date_str)
        if time_str:
            if not re.match(r'^([01]?[0-9]|2[0-3]):([0-5][0-9])$', time_str):
                self._error("Time must be HH:MM (UTC).")
                return
            cmd.append(time_str)
        # Same dated-dir story as on_run_astro: scrape the real saved path from
        # the "✅ Saved: <path>" log line instead of a bare basename in the CWD.
        self._spawn_job(cmd, "DYNAMIC_CONUS")

    def on_run_antarctica_polar(self):
        # Standalone SouthPolarStereo circumpolar overview (not a --domain adapter).
        product = self.polar_product.currentText()
        script_name = SCRIPT_FILES.get("antarctica_polar")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, product]
        fhr = self.polar_fhr.text().strip()
        if fhr:
            if not re.match(r'^\d+$', fhr):
                self._error("F-hr must be a whole number of hours (0 = analysis).")
                return
            cmd += ["--fhr", fhr]
        latmax = self.polar_latmax.text().strip()
        if latmax:
            cmd += ["--latmax", latmax]
        lon0 = self.polar_lon0.text().strip()
        if lon0:
            cmd += ["--lon0", lon0]
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    def on_run_arctic_polar(self):
        # Standalone NorthPolarStereo circumpolar overview (not a --domain adapter).
        product = self.arc_polar_product.currentText()
        script_name = SCRIPT_FILES.get("arctic_polar")
        if not (script_name and os.path.exists(script_name)):
            self._error(f"Script not found: {script_name}")
            return
        cmd = [sys.executable, script_name, product]
        fhr = self.arc_polar_fhr.text().strip()
        if fhr:
            if not re.match(r'^\d+$', fhr):
                self._error("F-hr must be a whole number of hours (0 = analysis).")
                return
            cmd += ["--fhr", fhr]
        latmin = self.arc_polar_latmin.text().strip()
        if latmin:
            cmd += ["--latmin", latmin]
        lon0 = self.arc_polar_lon0.text().strip()
        if lon0:
            cmd += ["--lon0", lon0]
        self._spawn_job(cmd, output_image_name="DYNAMIC_CONUS")

    # ----------------------------------------------------------------------
    # Utilities tab
    # ----------------------------------------------------------------------
    def setup_utilities_tab(self):
        """Text products, observations, desk calculators and housekeeping.

        This was a two-column grid of seven one-line cells, all of them network
        fetches, and the tab's own description promised housekeeping tools it
        did not have. It is now grouped into cards by what you are actually
        doing — flying, forecasting, going to sea, checking whether the data is
        even there, working out a number, or cleaning up after the app.

        The calculators do NOT spawn jobs. Everything else here shells out to a
        script and lands in the preview deck, but a heat index is four
        milliseconds of arithmetic and waiting four seconds for a Python
        interpreter to answer it would be absurd, so those compute inline and
        write their answer into the card."""
        page = self._tab_pages["Utilities"]
        lay = page.layout()

        def _card(title, hint=None):
            card = QFrame(); card.setObjectName("Card")
            v = QVBoxLayout(card)
            v.setContentsMargins(10, 8, 10, 8)
            v.addWidget(_section_header(title, hint))
            lay.addWidget(card)
            return v

        def _row(parent, tag=None, tag_width=118):
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 3, 0, 3)
            h.setSpacing(6)
            if tag is not None:
                lab = _bold(tag); lab.setFixedWidth(tag_width)
                h.addWidget(lab)
            parent.addWidget(w)
            return h

        def _readout(parent, lines=3, hint=""):
            """The answer panel on a calculator card: monospace, read-only,
            selectable — a number you cannot copy is half a tool."""
            box = QPlainTextEdit()
            box.setReadOnly(True)
            box.setObjectName("Terminal")
            box.setFixedHeight(18 * lines + 12)
            if hint:
                box.setPlaceholderText(hint)
            parent.addWidget(box)
            return box

        # ==================================================================
        # Aviation
        # ==================================================================
        av = _card("Aviation",
                   "Observations and forecasts for a field. PIREPs are the "
                   "observational leg — voluntary, so an empty answer is a "
                   "real answer, not a broken feed.")

        h = _row(av, "METAR")
        self.metar_icao = _entry("ICAO", width=150); h.addWidget(self.metar_icao)
        self.metar_hours = _entry("Hours back", width=90); h.addWidget(self.metar_hours)
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_metar, width=60))

        h = _row(av, "TAF")
        self.taf_icao = _entry("ICAO", width=150); h.addWidget(self.taf_icao)
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_taf, width=60))

        h = _row(av, "AIRMET/SIGMET")
        self.mets_icao = _entry("ICAO", width=150); h.addWidget(self.mets_icao)
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_mets, width=60))

        h = _row(av, "PIREP")
        self.pirep_icao = _entry("ICAO", width=150); h.addWidget(self.pirep_icao)
        self.pirep_radius = _entry("nm", width=70, text="200"); h.addWidget(self.pirep_radius)
        self.pirep_age = _entry("hours", width=70, text="3"); h.addWidget(self.pirep_age)
        self.pirep_decode = _switch("Decode")
        self.pirep_decode.setChecked(True)
        self.pirep_decode.setToolTip("Add a plain-language line under each "
                                     "report: level, aircraft, turbulence, "
                                     "icing, sky")
        h.addWidget(self.pirep_decode)
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_pirep, width=60))

        # ==================================================================
        # NWS text
        # ==================================================================
        nt = _card("National Weather Service text",
                   "The worded products, including the discussion the forecast "
                   "came out of. Any three-letter PIL works — the menu is the "
                   "common ones, not the limit.")

        h = _row(nt, "Alerts")
        self.alerts_state = _entry("State (GA)", width=150); h.addWidget(self.alerts_state)
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_alerts, width=60))

        h = _row(nt, "Point forecast")
        self.forecast_loc = _entry("City, ZIP, ICAO, lat/lon", width=320)
        h.addWidget(self.forecast_loc)
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_forecast, width=60))

        h = _row(nt, "Office product")
        self.nwstext_type = _combo(
            [f"{code} — {blurb.split(' — ')[0]}" for code, blurb in _NWS_PILS],
            width=300, editable=True)
        self.nwstext_type.setToolTip("Product type (PIL). Editable — type any "
                                     "three-letter PIL the NWS issues.")
        h.addWidget(self.nwstext_type)
        self.nwstext_office = _entry("Office (FFC)", width=110)
        self.nwstext_office.setToolTip("Issuing office, e.g. FFC for Peachtree "
                                       "City. Leave blank for the newest from "
                                       "any office.")
        h.addWidget(self.nwstext_office)
        self.nwstext_count = _entry("#", width=48, text="1")
        self.nwstext_count.setToolTip("How many of the most recent to fetch")
        h.addWidget(self.nwstext_count)
        h.addStretch(1)
        h.addWidget(_btn("Offices…", self.on_list_nws_offices, width=88,
                         kind="outline"))
        h.addWidget(_btn("Run", self.on_run_nws_text, width=60))

        # ==================================================================
        # Marine
        # ==================================================================
        mr = _card("Marine",
                   "Surface truth at sea. Buoys were only ever plotted on maps "
                   "and ship reports were not in the app at all — offshore they "
                   "are often the only observation between the coast and the "
                   "satellite.")

        h = _row(mr, "Buoy obs")
        self.buoy_station = _entry("Station (41008)", width=140)
        h.addWidget(self.buoy_station)
        h.addWidget(QLabel("or near"))
        self.buoy_near = _entry("lat,lon · DMS · MGRS", width=280)
        h.addWidget(self.buoy_near)
        self.buoy_radius = _entry("nm", width=64, text="200"); h.addWidget(self.buoy_radius)
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_buoy, width=60))

        h = _row(mr, "Ship obs")
        self.ship_near = _entry("lat,lon · DMS · MGRS (blank = worldwide)", width=320)
        h.addWidget(self.ship_near)
        self.ship_radius = _entry("nm", width=64, text="300"); h.addWidget(self.ship_radius)
        self.ship_hours = _entry("hours", width=64, text="2"); h.addWidget(self.ship_hours)
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_ship, width=60))

        h = _row(mr, "Marine forecast")
        self.marine_type = _combo(
            [f"{code} — {blurb.split(' — ')[0]}" for code, blurb in _MARINE_PILS],
            width=300)
        h.addWidget(self.marine_type)
        self.marine_office = _entry("Office (AT2)", width=110)
        self.marine_office.setToolTip("High seas: AT1/AT2 Atlantic, EP1/EP2 "
                                      "Pacific, NP north Pacific. Coastal and "
                                      "nearshore: the coastal WFO.")
        h.addWidget(self.marine_office)
        h.addStretch(1)
        h.addWidget(_btn("Offices…", self.on_list_marine_offices, width=88,
                         kind="outline"))
        h.addWidget(_btn("Run", self.on_run_marine, width=60))

        # ==================================================================
        # Upper air and feed status
        # ==================================================================
        du = _card("Upper air & data feeds",
                   "What is actually on the wire. The whole radiosonde network "
                   "no longer flies 00Z and 12Z, and a cycle rolling over on "
                   "the clock is not the same event as its data landing.")

        h = _row(du, "Soundings")
        h.addWidget(QLabel("Cycle"))
        self.raob_cycle = _combo(["auto", "00Z", "06Z", "12Z", "18Z"], width=90)
        self.raob_cycle.setToolTip("auto picks the last main cycle that has "
                                   "had time to post")
        h.addWidget(self.raob_cycle)
        h.addWidget(QLabel("— which sites have a sounding at this cycle"))
        h.addStretch(1); h.addWidget(_btn("Run", self.on_run_raob, width=60))

        h = _row(du, "Data status")
        self.status_filter = _entry("Filter (gfs,goes…) — blank for everything", width=320)
        h.addWidget(self.status_filter)
        h.addStretch(1)
        h.addWidget(_btn("Check feeds", self.on_run_datastatus, width=104))

        # ==================================================================
        # Calculators — inline, no job spawned
        # ==================================================================
        wc = _card("Weather calculator",
                   "Derived quantities, computed here as you ask for them. "
                   "Fill in what you have; anything computable from it comes "
                   "back, and anything that needs a field you left blank says "
                   "so.")
        h = _row(wc, "Observation")
        self.calc_temp = _entry("Temp", width=76); h.addWidget(self.calc_temp)
        self.calc_temp_unit = _combo(["°F", "°C"], width=62)
        h.addWidget(self.calc_temp_unit)
        self.calc_rh = _entry("RH %", width=70); h.addWidget(self.calc_rh)
        h.addWidget(QLabel("or Td"))
        self.calc_dewp = _entry("Dewpoint", width=86); h.addWidget(self.calc_dewp)
        self.calc_wind = _entry("Wind", width=70); h.addWidget(self.calc_wind)
        self.calc_wind_unit = _combo(["kt", "mph", "m/s"], width=66)
        h.addWidget(self.calc_wind_unit)
        h.addStretch(1)

        h = _row(wc, "Pressure")
        self.calc_alt = _entry("Altimeter", width=92)
        self.calc_alt.setToolTip("Altimeter setting — inHg (29.92) or hPa "
                                 "(1013); the units are told apart by size")
        h.addWidget(self.calc_alt)
        self.calc_elev = _entry("Elevation", width=92); h.addWidget(self.calc_elev)
        self.calc_elev_unit = _combo(["ft", "m"], width=58)
        h.addWidget(self.calc_elev_unit)
        h.addStretch(1)
        h.addWidget(_btn("Compute", self.on_calc_weather, width=88))
        self.calc_out = _readout(wc, lines=8,
                                 hint="Heat index, wind chill, wet bulb, dew "
                                      "point / RH, station pressure, sea level "
                                      "pressure, pressure and density altitude.")

        wnd = _card("Wind components",
                    "Head, tail and crosswind on a heading — runway, ship's "
                    "course, or a firing line.")
        h = _row(wnd, "Wind on")
        h.addWidget(QLabel("Heading"))
        self.windc_heading = _entry("090 or 09", width=84)
        self.windc_heading.setToolTip("Runway designator (09, 27L) or a true "
                                      "heading in degrees")
        h.addWidget(self.windc_heading)
        h.addWidget(QLabel("Wind"))
        self.windc_dir = _entry("from °", width=80); h.addWidget(self.windc_dir)
        h.addWidget(QLabel("at"))
        self.windc_speed = _entry("speed", width=80); h.addWidget(self.windc_speed)
        h.addStretch(1)
        h.addWidget(_btn("Compute", self.on_calc_wind, width=88))
        self.windc_out = _readout(wnd, lines=3,
                                  hint="Component along the heading and across "
                                       "it, with the side the crosswind is on.")

        nav = _card("Position & navigation",
                    "Range and bearing on the WGS84 ellipsoid, a position "
                    "written every way anyone writes it, and MGRS.")
        h = _row(nav, "Range/bearing")
        self.nav_from = _entry("From: lat,lon · DMS · MGRS", width=300)
        h.addWidget(self.nav_from)
        self.nav_to = _entry("To: lat,lon · DMS · MGRS", width=300); h.addWidget(self.nav_to)
        h.addStretch(1); h.addWidget(_btn("Compute", self.on_calc_nav, width=88))

        h = _row(nav, "Point from")
        self.dest_from = _entry("Start: lat,lon · DMS · MGRS", width=300)
        h.addWidget(self.dest_from)
        h.addWidget(QLabel("bearing"))
        self.dest_bearing = _entry("°T", width=70); h.addWidget(self.dest_bearing)
        h.addWidget(QLabel("range"))
        self.dest_range = _entry("nm", width=80); h.addWidget(self.dest_range)
        h.addStretch(1); h.addWidget(_btn("Compute", self.on_calc_dest, width=88))

        h = _row(nav, "Convert a position")
        self.coord_in = _entry("Any format — 33.75,-84.39 · 3345N08423W · "
                               "18S UJ 234 064", width=420)
        h.addWidget(self.coord_in)
        h.addStretch(1); h.addWidget(_btn("Convert", self.on_calc_coords, width=88))
        self.nav_out = _readout(nav, lines=6,
                                hint="Decimal degrees, degrees-minutes, "
                                     "degrees-minutes-seconds and MGRS, plus "
                                     "range and bearing when you give two "
                                     "points.")

        tm = _card("Time & date-time groups",
                   "World Times shows now. This converts an arbitrary time, "
                   "reads and writes a DTG, and says which synoptic cycle a "
                   "moment belongs to.")
        h = _row(tm, "World times")
        h.addWidget(QLabel("Current time in every zone the clock carries"))
        h.addStretch(1); h.addWidget(_btn("Show", self.on_run_utc, width=60))

        h = _row(tm, "DTG / time")
        self.dtg_in = _entry("131200ZAUG26 · 2026-08-13 12:00 · now", width=340)
        h.addWidget(self.dtg_in)
        h.addWidget(QLabel("in"))
        self.dtg_zone = _combo(_TIMEZONE_CHOICES, default="local", width=190,
                               editable=True)
        self.dtg_zone.setToolTip("Zone to show alongside Zulu. Editable — any "
                                 "IANA name works (Asia/Manila).")
        h.addWidget(self.dtg_zone)
        h.addStretch(1)
        h.addWidget(_btn("Now", self.on_calc_time_now, width=62, kind="outline"))
        h.addWidget(_btn("Convert", self.on_calc_time, width=88))
        self.dtg_out = _readout(tm, lines=5,
                                hint="Zulu, the zone you picked, the date-time "
                                     "group, and the synoptic cycle it falls "
                                     "in.")

        cv = _card("Unit converter",
                   "Every pair inside a category, both directions. The old "
                   "three blank boxes could not tell you which units existed, "
                   "and half the table only converted one way.")
        h = _row(cv, "Convert")
        self.convert_val = _entry("Value", width=110); h.addWidget(self.convert_val)
        self.convert_cat = _combo(list(_UNIT_CATEGORIES), width=126,
                                  on_change=self._on_convert_category)
        h.addWidget(self.convert_cat)
        self.convert_from = _combo(width=190); h.addWidget(self.convert_from)
        h.addWidget(QLabel("→"))
        self.convert_to = _combo(width=190); h.addWidget(self.convert_to)
        h.addStretch(1)
        h.addWidget(_btn("Swap", self.on_convert_swap, width=68, kind="outline"))
        h.addWidget(_btn("Convert", self.on_run_convert, width=88))
        self.convert_out = _readout(cv, lines=2,
                                    hint="Pick a category and the two units "
                                         "fill in with what that category has.")
        self._on_convert_category(self.convert_cat.currentText())

        # ==================================================================
        # Housekeeping
        # ==================================================================
        hk = _card("Housekeeping",
                   "This tab has always described itself as housekeeping and "
                   "had none. Sizes are measured on demand — walking the trees "
                   "takes a moment and is done off the UI thread.")
        h = _row(hk, "Cache")
        self.cache_out = QLabel("Not measured yet.")
        self.cache_out.setStyleSheet(f"color:{C('text_muted')};")
        h.addWidget(self.cache_out, 1)
        h.addStretch(1)
        h.addWidget(_btn("Measure", self.on_cache_scan, width=88, kind="outline"))
        h.addWidget(_btn("Prune now", self.on_cache_prune, width=92))
        h.addWidget(_btn("Open", self.on_open_cache_folder, width=64, kind="outline"))

        h = _row(hk, "Output")
        self.output_out = QLabel("Not measured yet.")
        self.output_out.setStyleSheet(f"color:{C('text_muted')};")
        h.addWidget(self.output_out, 1)
        h.addStretch(1)
        h.addWidget(_btn("Measure", self.on_output_scan, width=88, kind="outline"))
        h.addWidget(_btn("Older than…", self.on_output_prune, width=104))
        h.addWidget(_btn("Open", self._open_output_folder, width=64, kind="outline"))
        self.house_out = _readout(hk, lines=6,
                                  hint="Per-product breakdown lands here after "
                                       "a measure.")

        # ==================================================================
        # Watches
        # ==================================================================
        wt = _card("Watches",
                   "The threshold watchers, which until now could only be "
                   "driven from a shell. These are cron entry points, not "
                   "daemons — Check runs one pass right now.")
        h = _row(wt, "Locations")
        self.watch_name = _entry("Name", width=130); h.addWidget(self.watch_name)
        self.watch_loc = _entry("lat,lon", width=170); h.addWidget(self.watch_loc)
        self.watch_rule = _entry("Rule (high_temp>95)", width=190)
        self.watch_rule.setToolTip("Threshold rule, e.g. high_temp>95, "
                                   "wind_speed>25, pop>60. Vars lists them all.")
        h.addWidget(self.watch_rule)
        h.addStretch(1)
        h.addWidget(_btn("Add", self.on_watch_add, width=60, kind="outline"))
        h.addWidget(_btn("Vars", self.on_watch_vars, width=60, kind="outline"))
        h.addWidget(_btn("List", self.on_watch_list, width=60, kind="outline"))
        h.addWidget(_btn("Check now", self.on_watch_check, width=96))

        h = _row(wt, "A-deck guidance")
        self.adeck_storm = _entry("Storm ID (al062026)", width=170)
        h.addWidget(self.adeck_storm)
        h.addWidget(QLabel("— has this cycle's model guidance actually landed?"))
        h.addStretch(1)
        h.addWidget(_btn("Check", self.on_adeck_check, width=76))

        lay.addStretch(1)

    def on_run_metar(self):
        icao = self.metar_icao.text().strip()
        hours = self.metar_hours.text().strip()
        if not icao or not self.validate_icao(icao):
            self._error("Valid ICAO required.")
            return
        cmd = [sys.executable, SCRIPT_FILES["main_cli"], "metar", icao]
        if hours and re.match(r'^\d+$', hours):
            cmd.extend(["--hoursback", hours])
        self._spawn_job(cmd)

    def on_run_taf(self):
        icao = self.taf_icao.text().strip()
        if not icao or not self.validate_icao(icao):
            self._error("Valid ICAO required.")
            return
        self._spawn_job([sys.executable, SCRIPT_FILES["main_cli"], "taf", icao])

    def on_run_mets(self):
        icao = self.mets_icao.text().strip()
        if not icao or not self.validate_icao(icao):
            self._error("Valid ICAO required.")
            return
        self._spawn_job([sys.executable, SCRIPT_FILES["main_cli"], "mets", icao])

    # Combo entry that stands in for the last map-picked custom box (quadrant
    # sub-sector or shift-drawn extent); the box itself lives in
    # self._radar_custom = (extent4, label).
    _RADAR_CUSTOM_ITEM = "custom (map)"

    def on_run_radar(self):
        region = self._radar_region_key()
        extent = label = None
        if region == self._RADAR_CUSTOM_ITEM:
            if not getattr(self, "_radar_custom", None):
                self._error("No custom radar box yet — pick one on the map "
                            "below (quadrant sub-sectors or SHIFT-drag).",
                            title="Radar")
                return
            extent, label = self._radar_custom
            # Positional is overridden by --extent; it just has to be a region
            # the target script knows.
            region = ("world" if getattr(self, "_radar_custom_world", False)
                      else "conus")
        self._run_radar(region, extent=extent, label=label)

    def _run_radar(self, region, extent=None, label=None):
        if region in self.WORLD_RADAR_REGIONS:
            self._run_radar_world(region, extent=extent, label=label)
            return
        prod_map = {"Reflectivity": "reflectivity", "QPE 1-hr": "qpe1h",
                    "QPE 24-hr": "qpe24h", "QPE 72-hr": "qpe72h"}
        product = prod_map.get(self.radar_product.currentText(), "reflectivity")
        script = SCRIPT_FILES["radar"]
        extra, tag = [], region
        if extent:
            tag = re.sub(r'[^A-Za-z0-9_.¼-]+', '_',
                         (label or "custom")).strip('_').lower() or "custom"
            extra = ["--extent", *[f"{v:.2f}" for v in extent], "--label", tag]
        # NWS warning overlay (radar_mrms defaults it on; pass --no-wwa when off).
        if not (getattr(self, "radar_wwa", None) and self.radar_wwa.isChecked()):
            extra += ["--no-wwa"]
        if self.radar_animate.isChecked():
            self._anim_reset()
            try:
                n = int(self.radar_frames.text())
            except (ValueError, TypeError):
                n = 12
            n = max(2, min(72, n))
            try:
                fps = int(self.radar_fps.text())
            except (ValueError, TypeError):
                fps = 5
            fps = max(1, min(30, fps))
            out_dir = os.path.join(self._out_dir("radar_mrms"), f"anim_radar_{tag}_{product}")
            cmd = [sys.executable, script, region, "--product", product, *extra,
                   "--animate", "--frames", str(n), "--fps", str(fps), "--out", out_dir]
            self._spawn_job(cmd, want_anim=True)
        else:
            out = os.path.join(self._out_dir("radar_mrms"), f"radar_mrms_{tag}_{product}.png")
            cmd = [sys.executable, script, region, "--product", product, *extra,
                   "--out", out]
            self._spawn_job(cmd, output_image_name=out)

    def _run_radar_world(self, region, extent=None, label=None):
        """Spawn radar_world.py (RainViewer worldwide composite). Reflectivity
        only; no --product/--wwa flags (there is no worldwide QPE, and NWS
        warnings stop at the US border). `extent` carries a box the map drew
        outside the MRMS mosaics — same --extent contract as radar_mrms.py.
        Same animate contract as the MRMS branch too, but frames cap at
        RainViewer's 13-deep history."""
        script = SCRIPT_FILES["radar_world"]
        extra, tag = [], region
        if extent:
            tag = re.sub(r'[^A-Za-z0-9_.¼-]+', '_',
                         (label or "custom")).strip('_').lower() or "custom"
            extra = ["--extent", *[f"{v:.2f}" for v in extent], "--label", tag]
        if self.radar_animate.isChecked():
            self._anim_reset()
            try:
                n = int(self.radar_frames.text())
            except (ValueError, TypeError):
                n = 12
            n = max(2, min(13, n))
            try:
                fps = int(self.radar_fps.text())
            except (ValueError, TypeError):
                fps = 5
            fps = max(1, min(30, fps))
            out_dir = os.path.join(self._out_dir("radar_world"),
                                   f"anim_radar_world_{tag}")
            cmd = [sys.executable, script, region, *extra,
                   "--animate", "--frames", str(n), "--fps", str(fps), "--out", out_dir]
            self._spawn_job(cmd, want_anim=True)
        else:
            out = os.path.join(self._out_dir("radar_world"),
                               f"radar_world_{tag}.png")
            cmd = [sys.executable, script, region, *extra, "--out", out]
            self._spawn_job(cmd, output_image_name=out)

    def on_run_alerts(self):
        state = self.alerts_state.text().strip()
        if not state or len(state) != 2:
            self._error("Valid 2-letter state required.")
            return
        self._spawn_job([sys.executable, SCRIPT_FILES["main_cli"], "alerts", state.upper()])

    def on_run_forecast(self):
        loc = self.forecast_loc.text().strip()
        if not loc:
            self._error("Location required.")
            return
        self._spawn_job([sys.executable, SCRIPT_FILES["main_cli"], "forecast", loc])

    def on_run_utc(self):
        self._spawn_job([sys.executable, SCRIPT_FILES["main_cli"], "utc"])

    # ------------------------------------------------------------------
    # Utilities: shared plumbing for the text tools
    # ------------------------------------------------------------------
    def _wx_text_job(self, *args):
        """Run a wx_text.py subcommand as a job; stdout lands in the preview."""
        script = SCRIPT_FILES.get("wx_text")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return None
        return self._spawn_job([sys.executable, script,
                                *[str(a) for a in args if a not in (None, "")]])

    @staticmethod
    def _pil_code(combo):
        """'AFD — Area Forecast Discussion' -> 'AFD'. The combo is editable, so
        a bare PIL typed in by hand has to survive this too."""
        text = (combo.currentText() if hasattr(combo, "currentText")
                else str(combo)).strip()
        return (text.split("—")[0].strip() or text).upper()

    def _field_num(self, entry, label, default=None, required=False):
        """A number out of a text box, or None. Raises ValueError with the field
        NAMED — 'enter a number for Elevation' beats 'invalid literal'."""
        raw = entry.text().strip() if hasattr(entry, "text") else str(entry)
        if not raw:
            if required:
                raise ValueError(f"{label} is required")
            return default
        try:
            return float(raw)
        except ValueError:
            raise ValueError(f"{label}: {raw!r} is not a number") from None

    # ------------------------------------------------------------------
    # Utilities: aviation / NWS text / marine / feeds
    # ------------------------------------------------------------------
    def on_run_pirep(self):
        icao = self.pirep_icao.text().strip().upper()
        if not icao or not self.validate_icao(icao):
            self._error("Valid ICAO required, e.g. KATL.")
            return
        try:
            radius = self._field_num(self.pirep_radius, "Radius", 200.0)
            age = self._field_num(self.pirep_age, "Hours", 3.0)
        except ValueError as e:
            self._error(str(e))
            return
        args = ["pirep", icao, "--radius", f"{radius:g}", "--age", f"{age:g}"]
        if self.pirep_decode.isChecked():
            args.append("--decode")
        self._wx_text_job(*args)

    def on_run_nws_text(self):
        pil = self._pil_code(self.nwstext_type)
        if not re.match(r'^[A-Z]{3}$', pil):
            self._error("A product type is a three-letter PIL, e.g. AFD.")
            return
        try:
            count = int(self._field_num(self.nwstext_count, "Count", 1.0))
        except ValueError as e:
            self._error(str(e))
            return
        office = self.nwstext_office.text().strip().upper()
        self._wx_text_job("product", pil, *(["--office", office] if office else []),
                          "--count", max(1, count))

    def on_list_nws_offices(self):
        pil = self._pil_code(self.nwstext_type)
        if not re.match(r'^[A-Z]{3}$', pil):
            self._error("Pick or type a product type first, e.g. AFD.")
            return
        self._wx_text_job("product", pil, "--list-offices")

    def on_run_buoy(self):
        station = self.buoy_station.text().strip().upper()
        near = self.buoy_near.text().strip()
        if not station and not near:
            self._error("Give a buoy station (41008) or a position to search "
                        "near.\n\nA station is five characters; the position "
                        "takes lat/lon, DMS or MGRS.")
            return
        if station:
            self._wx_text_job("buoy", "--station", station, "--count", 30)
            return
        try:
            radius = self._field_num(self.buoy_radius, "Radius", 200.0)
        except ValueError as e:
            self._error(str(e))
            return
        self._wx_text_job("buoy", "--near", near, "--radius", f"{radius:g}")

    def on_run_ship(self):
        try:
            radius = self._field_num(self.ship_radius, "Radius", 300.0)
            hours = int(self._field_num(self.ship_hours, "Hours", 2.0))
        except ValueError as e:
            self._error(str(e))
            return
        near = self.ship_near.text().strip()
        args = ["ship", "--hours", max(1, min(24, hours))]
        if near:
            args += ["--near", near, "--radius", f"{radius:g}"]
        self._wx_text_job(*args)

    def on_run_marine(self):
        pil = self._pil_code(self.marine_type)
        office = self.marine_office.text().strip().upper()
        self._wx_text_job("marine", "--type", pil,
                          *(["--office", office] if office else []))

    def on_list_marine_offices(self):
        self._wx_text_job("marine", "--type", self._pil_code(self.marine_type),
                          "--list-offices")

    def on_run_raob(self):
        cycle = self.raob_cycle.currentText().strip()
        args = ["raob"]
        if cycle and cycle.lower() != "auto":
            args += ["--cycle", cycle.rstrip("Zz")]
        self._wx_text_job(*args)

    def on_run_datastatus(self):
        only = self.status_filter.text().strip()
        self._wx_text_job("status", *(["--only", only] if only else []))

    # ------------------------------------------------------------------
    # Utilities: calculators. These do their own arithmetic and write into
    # the card — no job, no subprocess, no preview slide.
    # ------------------------------------------------------------------
    def _calc_guard(self):
        if fb_wxmath is None:
            self._error("fb_wxmath.py is missing, so the calculators can't "
                        "run. Everything else on this tab still works.")
            return False
        return True

    def on_calc_weather(self):
        """Everything derivable from what was filled in, and nothing more.

        The design point: partial input is the normal case. A METAR gives you
        temperature, dew point and altimeter but not elevation; a forecast
        gives temperature and RH and no pressure at all. So each block is
        attempted independently and the ones that lack a field say which field
        they lack, rather than the whole card refusing."""
        if not self._calc_guard():
            return
        W = fb_wxmath
        out = []
        try:
            temp = self._field_num(self.calc_temp, "Temperature")
            rh = self._field_num(self.calc_rh, "RH")
            dewp = self._field_num(self.calc_dewp, "Dew point")
            wind = self._field_num(self.calc_wind, "Wind")
            alt = self._field_num(self.calc_alt, "Altimeter")
            elev = self._field_num(self.calc_elev, "Elevation")
        except ValueError as e:
            self.calc_out.setPlainText(str(e))
            return

        in_f = self.calc_temp_unit.currentText().endswith("F")
        temp_c = temp_f = None
        if temp is not None:
            temp_c = W.f_to_c(temp) if in_f else temp
            temp_f = temp if in_f else W.c_to_f(temp)

        # Humidity: RH and dew point are two ways of saying the same thing, so
        # whichever one you gave produces the other.
        if temp_c is not None and rh is None and dewp is not None:
            dewp_c = W.f_to_c(dewp) if in_f else dewp
            rh = W.rh_from_dewpoint(temp_c, dewp_c)
            out.append(f"Relative humidity   {rh:.0f} %   (from T and Td)")
        elif temp_c is not None and rh is not None:
            dewp_c = W.dewpoint_c(temp_c, rh)
            out.append(f"Dew point           {W.c_to_f(dewp_c):.1f} °F / "
                       f"{dewp_c:.1f} °C")

        if temp_f is not None and rh is not None:
            wind_mph = None
            if wind is not None:
                unit = self.calc_wind_unit.currentText()
                wind_mph = (wind * 1.15078 if unit == "kt"
                            else wind * 2.23694 if unit == "m/s" else wind)
            feels, which, note = W.apparent_temp(temp_f, rh, wind_mph or 0.0)
            tail = f"   ({note})" if note else ""
            out.append(f"Feels like          {feels:.1f} °F / "
                       f"{W.f_to_c(feels):.1f} °C   [{which}]{tail}")
            if wind_mph is None and temp_f <= 50:
                out.append("                    (wind chill needs a wind speed)")
            tw, tw_note = W.wet_bulb_c(temp_c, rh)
            tail = f"   ({tw_note})" if tw_note else ""
            out.append(f"Wet bulb            {W.c_to_f(tw):.1f} °F / "
                       f"{tw:.1f} °C{tail}")
        elif temp is not None:
            out.append("Humidity            give RH or a dew point for heat "
                       "index and wet bulb")

        # Pressure block. The altimeter box takes inHg or hPa and tells them
        # apart by size: nothing is 29 hPa and nothing is 1013 inHg.
        if alt is not None:
            alt_hpa = alt if alt > 200 else W.inhg_to_hpa(alt)
            alt_inhg = W.hpa_to_inhg(alt_hpa)
            out.append(f"Altimeter           {alt_inhg:.2f} inHg / "
                       f"{alt_hpa:.1f} hPa")
            if elev is not None:
                elev_m = (W.ft_to_m(elev)
                          if self.calc_elev_unit.currentText() == "ft" else elev)
                elev_ft = elev if self.calc_elev_unit.currentText() == "ft" \
                    else W.m_to_ft(elev)
                stn_hpa = W.altimeter_to_station(alt_hpa, elev_m)
                out.append(f"Station pressure    {W.hpa_to_inhg(stn_hpa):.2f} "
                           f"inHg / {stn_hpa:.1f} hPa")
                pa = W.pressure_altitude_ft(alt_inhg, elev_ft)
                out.append(f"Pressure altitude   {pa:,.0f} ft")
                if temp_f is not None:
                    da = W.density_altitude_ft(W.hpa_to_inhg(stn_hpa), temp_f)
                    out.append(f"Density altitude    {da:,.0f} ft"
                               f"   ({da - elev_ft:+,.0f} ft on the field)")
                    slp = W.sea_level_pressure(stn_hpa, elev_m, temp_c)
                    out.append(f"Sea level pressure  {slp:.1f} hPa   "
                               f"(current-temperature reduction, not the "
                               f"12-hour mean the METAR uses)")
                else:
                    out.append("Density altitude    needs a temperature")
            else:
                out.append("Station pressure    needs a field elevation")
        if not out:
            out = ["Fill in what you have — a temperature alone gets you a dew "
                   "point,\nadd RH for heat index and wet bulb, add altimeter "
                   "and elevation for\npressure and density altitude."]
        self.calc_out.setPlainText("\n".join(out))

    def on_calc_wind(self):
        if not self._calc_guard():
            return
        raw = self.windc_heading.text().strip().upper()
        # A runway designator is its heading in tens of degrees: 09 is 090,
        # 27L is 270. Anything three digits or more is already a heading.
        m = re.match(r'^(\d{1,2})[LRC]?$', raw)
        heading = float(m.group(1)) * 10.0 if m else None
        if heading is None:
            try:
                heading = self._field_num(self.windc_heading, "Heading",
                                          required=True)
            except ValueError as e:
                self.windc_out.setPlainText(str(e))
                return
        try:
            wdir = self._field_num(self.windc_dir, "Wind direction", required=True)
            wspd = self._field_num(self.windc_speed, "Wind speed", required=True)
        except ValueError as e:
            self.windc_out.setPlainText(str(e))
            return
        r = fb_wxmath.wind_components(heading, wdir, wspd)
        self.windc_out.setPlainText(
            f"Heading {heading:03.0f}°, wind {wdir:03.0f}° at {wspd:g}\n"
            f"{r['along_label'].capitalize():<10} {r['along_mag']:6.1f}\n"
            f"Crosswind  {r['cross_mag']:6.1f}   {r['cross_label']}")

    def on_calc_nav(self):
        if not self._calc_guard():
            return
        W = fb_wxmath
        try:
            lat1, lon1 = W.parse_latlon(self.nav_from.text())
            lat2, lon2 = W.parse_latlon(self.nav_to.text())
        except ValueError as e:
            self.nav_out.setPlainText(str(e))
            return
        r = W.great_circle(lat1, lon1, lat2, lon2)
        self.nav_out.setPlainText(
            f"From  {W.format_dd(lat1, lon1)}   ({W.format_dms(lat1, lon1)})\n"
            f"To    {W.format_dd(lat2, lon2)}   ({W.format_dms(lat2, lon2)})\n"
            f"Range   {r['nm']:,.1f} nm   {r['km']:,.1f} km   {r['sm']:,.1f} sm\n"
            f"Bearing {r['initial_bearing']:05.1f}°T leaving, "
            f"{r['final_bearing']:05.1f}°T arriving\n"
            f"({r['method']})")

    def on_calc_dest(self):
        if not self._calc_guard():
            return
        W = fb_wxmath
        try:
            lat, lon = W.parse_latlon(self.dest_from.text())
            brg = self._field_num(self.dest_bearing, "Bearing", required=True)
            rng = self._field_num(self.dest_range, "Range", required=True)
        except ValueError as e:
            self.nav_out.setPlainText(str(e))
            return
        dlat, dlon = W.destination_point(lat, lon, brg, rng)
        mgrs = self._safe_mgrs(dlat, dlon)
        self.nav_out.setPlainText(
            f"From    {W.format_dd(lat, lon)}\n"
            f"Along   {brg:05.1f}°T for {rng:g} nm\n"
            f"Arrive  {W.format_dd(dlat, dlon)}\n"
            f"        {W.format_dms(dlat, dlon)}\n"
            f"        {W.format_ddm(dlat, dlon)}\n"
            f"        {mgrs}")

    def on_calc_coords(self):
        if not self._calc_guard():
            return
        W = fb_wxmath
        try:
            lat, lon = W.parse_latlon(self.coord_in.text())
        except ValueError as e:
            self.nav_out.setPlainText(str(e))
            return
        self.nav_out.setPlainText(
            f"Decimal degrees   {W.format_dd(lat, lon)}\n"
            f"Deg-min           {W.format_ddm(lat, lon)}\n"
            f"Deg-min-sec       {W.format_dms(lat, lon)}\n"
            f"MGRS              {self._safe_mgrs(lat, lon)}\n"
            f"UTM zone          {W.utm_zone(lat, lon)}")

    @staticmethod
    def _safe_mgrs(lat, lon):
        """MGRS or the reason there isn't one — the polar caps use UPS, which
        this does not implement, and saying so beats an empty field."""
        try:
            return fb_wxmath.to_mgrs(lat, lon)
        except Exception as e:                               # noqa: BLE001
            return f"(no MGRS: {e})"

    def on_calc_time_now(self):
        self.dtg_in.setText("now")
        self.on_calc_time()

    def on_calc_time(self):
        """Read a time in any of the forms it gets written and show them all."""
        if not self._calc_guard():
            return
        W = fb_wxmath
        raw = self.dtg_in.text().strip()
        now = datetime.now(timezone.utc)
        when = None
        if not raw or raw.lower() in ("now", "n"):
            when = now
        else:
            try:
                when = W.parse_dtg(raw)
            except ValueError:
                for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H%M",
                            "%Y%m%d%H%M", "%Y%m%d %H%M", "%H:%M", "%H%M"):
                    try:
                        parsed = datetime.strptime(raw, fmt)
                        if fmt in ("%H:%M", "%H%M"):
                            parsed = parsed.replace(year=now.year,
                                                    month=now.month, day=now.day)
                        when = parsed.replace(tzinfo=timezone.utc)
                        break
                    except ValueError:
                        continue
        if when is None:
            self.dtg_out.setPlainText(
                f"Couldn't read {raw!r}.\nTry a DTG (131200ZAUG26), a "
                f"timestamp (2026-08-13 12:00), a bare time (1200), or 'now'.")
            return

        zone_name = self.dtg_zone.currentText().strip() or "local"
        try:
            if zone_name.lower() == "local":
                local = when.astimezone()
                zone_label = local.tzname() or "local"
            else:
                from zoneinfo import ZoneInfo
                local = when.astimezone(ZoneInfo(zone_name))
                zone_label = zone_name
        except Exception:                                    # noqa: BLE001
            self.dtg_out.setPlainText(
                f"{zone_name!r} is not a time zone this system knows.\n"
                f"Use an IANA name like Asia/Manila, or 'local'.")
            return
        cycle6 = W.synoptic_cycle(when, every_hours=6)
        cycle12 = W.synoptic_cycle(when, every_hours=12)
        self.dtg_out.setPlainText(
            f"Zulu        {when:%Y-%m-%d %H:%M}Z   ({when:%A})\n"
            f"{zone_label[:11]:<11} {local:%Y-%m-%d %H:%M} "
            f"{local:%Z} (UTC{local:%z})\n"
            f"DTG         {W.format_dtg(when)}\n"
            f"Cycle       {cycle6:%H}Z 6-hourly · {cycle12:%H}Z 12-hourly\n"
            f"Age         {W.cycle_age_hours(when, now):+.1f} h from now")

    # --- unit converter -------------------------------------------------
    def _on_convert_category(self, category):
        """Repopulate the two unit menus for the chosen category. This is the
        whole point of the rebuild: the old card was three blank boxes with no
        way to discover that the app knew what a fathom was."""
        units = _UNIT_CATEGORIES.get(category, [])
        for combo in (self.convert_from, self.convert_to):
            combo.blockSignals(True)
            combo.clear()
            for u in units:
                combo.addItem(f"{u} — {fb_units.label(u)}" if fb_units else u, u)
            combo.blockSignals(False)
        if len(units) > 1:
            self.convert_to.setCurrentIndex(1)

    def _convert_unit(self, combo):
        return combo.currentData() or combo.currentText().split("—")[0].strip()

    def on_convert_swap(self):
        a, b = self.convert_from.currentIndex(), self.convert_to.currentIndex()
        self.convert_from.setCurrentIndex(b)
        self.convert_to.setCurrentIndex(a)
        if self.convert_val.text().strip():
            self.on_run_convert()

    def on_run_convert(self):
        if fb_units is None:
            self._error("fb_units.py is missing, so the converter can't run.")
            return
        try:
            value = self._field_num(self.convert_val, "Value", required=True)
        except ValueError as e:
            self.convert_out.setPlainText(str(e))
            return
        frm, to = (self._convert_unit(self.convert_from),
                   self._convert_unit(self.convert_to))
        try:
            result = fb_units.convert(value, frm, to)
        except ValueError as e:
            self.convert_out.setPlainText(str(e))
            return
        self.convert_out.setPlainText(
            f"{value:g} {frm} ({fb_units.label(frm)})\n"
            f"= {result:,.4f} {to} ({fb_units.label(to)})")

    # ------------------------------------------------------------------
    # Utilities: housekeeping
    # ------------------------------------------------------------------
    def _tree_size(self, root):
        """(bytes, files, {top-level child: bytes}). Walks; call it off the UI
        thread — the output tree can be tens of thousands of files."""
        total = files = 0
        by_child = {}
        for dirpath, _dirs, names in os.walk(root):
            rel = os.path.relpath(dirpath, root)
            child = "." if rel == "." else rel.split(os.sep)[0]
            for name in names:
                try:
                    size = os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    continue
                total += size
                files += 1
                by_child[child] = by_child.get(child, 0) + size
        return total, files, by_child

    @staticmethod
    def _mb(n):
        gb = n / 1073741824.0
        return f"{gb:.2f} GB" if gb >= 1 else f"{n / 1048576.0:.0f} MB"

    def _scan_tree_async(self, root, label_widget, title):
        """Measure a tree in a worker and write the result back on the UI thread."""
        if not os.path.isdir(root):
            label_widget.setText(f"{root} does not exist yet.")
            return
        label_widget.setText(f"Measuring {title}…")

        def _work():
            total, files, by_child = self._tree_size(root)

            def _apply():
                label_widget.setText(
                    f"{self._mb(total)} in {files:,} files — {root}")
                top = sorted(by_child.items(), key=lambda kv: kv[1], reverse=True)
                lines = [f"{title}: {self._mb(total)} in {files:,} files",
                         f"  {root}", ""]
                for name, size in top[:12]:
                    lines.append(f"  {self._mb(size):>10}   {name}")
                if len(top) > 12:
                    lines.append(f"  … and {len(top) - 12} more")
                self.house_out.setPlainText("\n".join(lines))
            self.sig_invoke.emit(_apply)

        threading.Thread(target=_work, daemon=True).start()

    def on_cache_scan(self):
        self._scan_tree_async(fb_paths.CACHE_DIR, self.cache_out, "Cache")

    def on_output_scan(self):
        self._scan_tree_async(fb_paths.OUTPUT_DIR, self.output_out, "Output")

    def on_open_cache_folder(self):
        self._reveal_in_file_browser(fb_paths.CACHE_DIR)

    def on_cache_prune(self):
        """Sweep stale cache files now, instead of waiting for the next boot.

        The policy is fb_cache_prune's own — 7 days, 30 for the basemaps and
        bathymetry, never anything written in the last hour. What is different
        here is that a hand-run sweep must not be gated on the boot marker, and
        must say what it is about to delete BEFORE it does it: these are
        regenerable downloads, but some of them are a 785 MB refetch."""
        try:
            import fb_cache_prune as CP
        except Exception as e:                               # noqa: BLE001
            self._error(f"fb_cache_prune isn't importable: {e}")
            return
        root = fb_paths.CACHE_DIR
        if not os.path.isdir(root):
            self._info("Nothing to prune", f"No cache directory at {root}.")
            return
        now = time.time()
        doomed, freed = [], 0
        for dirpath, _dirs, names in os.walk(root):
            parts = os.path.relpath(dirpath, root).split(os.sep)
            ttl = (CP.SECTOR_MAX_AGE_DAYS
                   if ("sector_maps" in parts or "bathy" in parts)
                   else CP.MAX_AGE_DAYS) * 86400.0
            for name in names:
                if name.startswith(".") or name in CP.KEEP_NAMES:
                    continue
                path = os.path.join(dirpath, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if (now - st.st_mtime) < max(ttl, CP.MIN_QUIET_SECS):
                    continue
                doomed.append(path)
                freed += st.st_size
        if not doomed:
            self._info("Nothing stale",
                       "Every cached file is either recent or on the keep "
                       "list. Nothing to remove.")
            return
        sample = "\n".join(f"  {os.path.relpath(p, root)}" for p in doomed[:8])
        more = f"\n  … and {len(doomed) - 8} more" if len(doomed) > 8 else ""
        resp = QMessageBox.question(
            self, "Prune the cache?",
            f"Delete {len(doomed)} stale cached file(s), freeing "
            f"{self._mb(freed)}?\n\n{sample}{more}\n\n"
            f"These are downloads the products refetch on demand. Nothing "
            f"written in the last hour is touched.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if resp != QMessageBox.StandardButton.Yes:
            return
        removed = 0
        for path in doomed:
            try:
                os.remove(path)
                removed += 1
            except OSError:
                continue
        self.house_out.setPlainText(
            f"Pruned {removed} of {len(doomed)} stale cache file(s), "
            f"{self._mb(freed)} freed.")
        self._flash_status(f"Cache pruned: {removed} files, {self._mb(freed)}.")
        self.on_cache_scan()

    def on_output_prune(self):
        """Delete whole dated output folders older than N days, on confirmation.

        Deliberately coarser and more cautious than the cache sweep. These are
        products someone chose to keep, so this asks for the age, shows the
        exact folders and the total, and only then removes them."""
        root = fb_paths.OUTPUT_DIR
        if not os.path.isdir(root):
            self._info("Nothing to clean", f"No output directory at {root}.")
            return
        days, ok = QInputDialog.getInt(
            self, "Clean the output tree",
            "Remove dated product folders older than how many days?\n\n"
            "Only whole <product>/<YYYYMMDD>/ folders are considered, and "
            "nothing is deleted until you confirm the list.",
            90, 1, 3650, 1)
        if not ok:
            return
        cutoff = datetime.now() - timedelta(days=days)
        victims, total = [], 0
        for product in sorted(os.listdir(root)):
            pdir = os.path.join(root, product)
            if not os.path.isdir(pdir) or product.startswith("_"):
                continue
            for stamp in sorted(os.listdir(pdir)):
                if not re.match(r'^\d{8}$', stamp):
                    continue
                try:
                    when = datetime.strptime(stamp, "%Y%m%d")
                except ValueError:
                    continue
                if when >= cutoff:
                    continue
                path = os.path.join(pdir, stamp)
                size, _files, _ = self._tree_size(path)
                victims.append((path, size))
                total += size
        if not victims:
            self._info("Nothing that old",
                       f"No dated product folder in the output tree is older "
                       f"than {days} days.")
            return
        sample = "\n".join(f"  {os.path.relpath(p, root)}   {self._mb(s)}"
                           for p, s in victims[:10])
        more = f"\n  … and {len(victims) - 10} more" if len(victims) > 10 else ""
        resp = QMessageBox.warning(
            self, "Delete these output folders?",
            f"{len(victims)} folder(s) older than {days} days, "
            f"{self._mb(total)} total.\n\n{sample}{more}\n\n"
            f"These are finished products you saved. This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if resp != QMessageBox.StandardButton.Yes:
            return
        removed = 0
        for path, _size in victims:
            try:
                shutil.rmtree(path)
                removed += 1
            except OSError as e:
                print(f"[GUI] could not remove {path}: {e}")
        self.house_out.setPlainText(
            f"Removed {removed} of {len(victims)} dated folder(s) older than "
            f"{days} days, {self._mb(total)} freed.")
        self._flash_status(f"Output cleaned: {removed} folders, {self._mb(total)}.")
        self.on_output_scan()

    # ------------------------------------------------------------------
    # Utilities: watches
    # ------------------------------------------------------------------
    def _watch_job(self, *args):
        script = SCRIPT_FILES.get("location_watch")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        self._spawn_job([sys.executable, script, *[str(a) for a in args]])

    def on_watch_list(self):
        self._watch_job("list")

    def on_watch_vars(self):
        self._watch_job("vars")

    def on_watch_check(self):
        self._watch_job("check", "--notify")

    def on_watch_add(self):
        name = self.watch_name.text().strip()
        loc = self.watch_loc.text().strip()
        rule = self.watch_rule.text().strip()
        if not (name and loc and rule):
            self._error("A watch needs a name, a location and at least one "
                        "rule.\n\nExample: name 'Home', location "
                        "'33.64,-84.43', rule 'high_temp>95'.\n\nVars lists "
                        "every variable a rule can test.")
            return
        if fb_wxmath is not None:
            try:
                lat, lon = fb_wxmath.parse_latlon(loc)
                loc = f"{lat}/{lon}"        # location_watch wants lat/lon
            except ValueError as e:
                self._error(str(e))
                return
        self._watch_job("add", name, loc, "--rule", rule)

    def on_adeck_check(self):
        storm = self.adeck_storm.text().strip().lower()
        if not re.match(r'^[a-z]{2}\d{6}$', storm):
            self._error("A storm ID looks like al062026 — basin, number, "
                        "year.")
            return
        script = SCRIPT_FILES.get("adeck_watch")
        if not (script and os.path.exists(script)):
            self._error(f"Script not found: {script}")
            return
        self._spawn_job([sys.executable, script, "check", storm, "--list"])


if __name__ == "__main__":
    missing = [f for k, f in SCRIPT_FILES.items() if not os.path.exists(f)]
    if missing:
        print("Warning: Missing scripts, GUI may fail for these:")
        for m in missing:
            print(f" - {m}")
    # Once-per-boot cache sweep. Gated on the kernel boot_id, so relaunching
    # the GUI mid-session never touches the caches — only the first launch
    # after a reboot pays (in a daemon thread, off the UI path).
    try:
        from fb_cache_prune import prune_cache_once_per_boot
        threading.Thread(target=prune_cache_once_per_boot, daemon=True).start()
    except Exception as _e:
        print(f"cache prune skipped: {_e}")
    # Windows: bind taskbar grouping to our own AppUserModelID so the taskbar
    # shows the FrostByte icon rather than the launcher's default one. Already
    # done by fb_splash.begin() when the boot window is up (it has to happen
    # before the FIRST window, which is that one); harmless to repeat.
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "FrostByte.WeatherLauncher")
        except Exception:
            pass
    install_qt_excepthook()
    # The boot window already created the QApplication; without it (fb_splash
    # missing or broken) this is the original cold start.
    app = QApplication.instance() or QApplication(sys.argv)
    app.setWindowIcon(_app_icon())
    if _BOOT:
        _BOOT.step("Building the workspace…", 0.38,
                   "WeatherLauncherApp · tab widgets · product catalog · "
                   "saved settings + last session")
    win = WeatherLauncherApp()
    win.setWindowIcon(_app_icon())
    if _BOOT:
        # Everything that used to load in front of the user happens here, with
        # the launcher window still hidden behind the boot box.
        win.prewarm_imagery(_BOOT)
        win.show()
        _BOOT.finish()
    else:
        win.show()
    # Fired after show() and off the GUI thread, so a slow or unreachable
    # GitHub can never delay the window appearing. Reports only when there is
    # actually a newer release; silent otherwise, including on failure.
    if getattr(win, "update_check_enabled", False):
        try:
            win._start_update_check(announce=False)
        except Exception as _e:                          # noqa: BLE001
            print(f"update check skipped: {_e}")
    sys.exit(app.exec())

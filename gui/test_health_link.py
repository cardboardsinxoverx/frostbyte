"""The status bar's "⚠ N problems repeating" link (fb_health over fb_errlog).

On a stand-in that BORROWS the launcher's methods -- no launcher, no lanes,
and a journal written to a scratch file, never the real one.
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
import datetime as dt
import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QWidget  # noqa: E402

import frostbyte_gui as G                                          # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Host(QWidget):
    HEALTH_REREAD_S = G.WeatherLauncherApp.HEALTH_REREAD_S
    for _n in ("_health_families", "_health_tick", "_set_health_link",
               "_health_dialog", "_on_health_link", "_health_mark_seen"):
        locals()[_n] = G.WeatherLauncherApp.__dict__[_n]
    del _n

    def __init__(self):
        super().__init__()
        self._health_link = QLabel(self)
        self._health_link.setVisible(False)
        self._health_rule = QLabel(self)
        self._health_rule.setVisible(False)
        self.health_ack_t = 0.0
        self.config = {}

    def _update_config(self, **kv):
        self.config.update(kv)

    def _export_diagnostics(self):
        pass


@pytest.fixture
def journal(tmp_path, monkeypatch):
    path = tmp_path / "errors.jsonl"
    monkeypatch.setattr(G.fb_errlog, "path", lambda: str(path))

    def write(n, sid="WP932026", minutes_ago=10):
        t = dt.datetime.now() - dt.timedelta(minutes=minutes_ago)
        with open(path, "a", encoding="utf-8") as fh:
            for _ in range(n):
                fh.write(json.dumps({
                    "t": t.isoformat(timespec="seconds"), "lvl": "WARNING",
                    "where": "frostbyte_gui.py:24305",
                    "msg": f"tropical auto-build: ✘ Shear trend · INVEST "
                           f"({sid}) failed (exit 1)"}) + "\n")
    return write


def _shown(host):
    # isVisibleTo, not isVisible: the stand-in is never shown on screen.
    return host._health_link.isVisibleTo(host)


def test_the_link_appears_only_when_something_repeats(app, journal):
    h = Host()
    journal(4)
    h._health_tick()
    assert not _shown(h), "four failures in a day is weather, not a loop"
    journal(1, sid="WP922026")
    h._health_tick()                      # the journal changed: read again
    assert _shown(h) and h._health_rule.isVisibleTo(h)
    assert "1 problem repeating" in h._health_link.text()
    assert "Shear trend" in h._health_link.toolTip()


def test_the_dialog_lists_the_family_and_seen_hides_it(app, journal):
    h = Host()
    journal(6)
    h._health_tick()
    dlg = h._health_dialog(h._health_families())
    body = dlg.findChild(QPlainTextEdit).toPlainText()
    assert "6× over" in body and "Shear trend · … failed" in body
    assert "tropical auto-build: ✘ Shear trend · INVEST (WP932026)" in body
    h._health_mark_seen()
    assert not _shown(h)
    assert h.config["health_ack_t"] == pytest.approx(h.health_ack_t)
    # Seen is remembered: the same six lines no longer count...
    h._health_read = (None, 0.0)
    h._health_tick()
    assert not _shown(h)
    # ...but the problem coming BACK does.
    journal(5, minutes_ago=-1)
    h._health_tick()
    assert _shown(h)

"""The update flow in the GUI: check -> link -> offer -> download -> restart.

WHY A STAND-IN HOST. The methods under test are the real ones, borrowed off
WeatherLauncherApp onto a small host that has only the widgets they touch --
the status-bar link, the Settings note, the Undo button. Building the whole
launcher for this costs ~5 GB (see test_restart_button.py for the tests that
must), and none of what is pinned here needs it: which state each answer
puts the flow in, what the one status-bar link then says and does, and that
nothing downloads or opens a dialog that nobody asked for.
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
import html
import os
import re
import threading
import types

import pytest
from PyQt6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import fb_appupdate                                               # noqa: E402
import frostbyte_gui as fg                                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_BORROWED = (
    "_on_update_result", "_show_update_result", "_on_update_plan",
    "_set_update_link", "_on_update_link", "_offer_app_update",
    "_offer_installer", "_start_app_update", "_on_update_progress",
    "_on_update_done", "_refresh_app_update_state", "_undo_app_update",
    "_note_rolled_back", "_staged_update_version", "_update_size_note",
    "_offer_cancel_update", "_plan_app_update",
)


class Host:
    """Just enough of the launcher for the update flow."""

    def __init__(self):
        self._update_link = QLabel()
        self._update_link.setVisible(False)
        self._update_rule = QLabel()
        self.update_status_label = QLabel()
        self.update_undo_btn = QPushButton()
        self.flashes, self.queued, self.calls = [], [], []
        # Work comes back through sig_invoke; queue it and run it on THIS
        # thread, as the real queued signal does.
        self.sig_invoke = types.SimpleNamespace(emit=self.queued.append)

    def _flash_status(self, msg, seconds=6):
        self.flashes.append(msg)

    def _restart_app(self):
        self.calls.append("restart")

    def drain(self):
        while self.queued:
            self.queued.pop(0)()

    def link(self):
        """The link's text as the user sees it ("" when hidden)."""
        if self._update_link.isHidden():
            return ""
        return html.unescape(re.sub(r"<[^>]+>", "", self._update_link.text()))


for _name in _BORROWED:
    setattr(Host, _name, fg.WeatherLauncherApp.__dict__[_name])


@pytest.fixture
def host(monkeypatch):
    def _no_dialogs(self):
        raise AssertionError("a dialog opened that nobody asked for")
    monkeypatch.setattr(QMessageBox, "exec", _no_dialogs)
    for name, value in (("staged_version", lambda: None),
                        ("is_staged_run", lambda: False),
                        ("base_version", lambda: "1.0.0"),
                        ("availability", lambda: (True, ""))):
        monkeypatch.setattr(fb_appupdate, name, value)
    return Host()


FOUND = {"version": "1.0.1", "url": "https://example.invalid/v1.0.1",
         "notes": "Fixes.", "assets": {}}


def _app_plan(size=412_000):
    return {"kind": "app", "version": "1.0.1", "url": FOUND["url"],
            "notes": "Fixes.", "size": size,
            "pack": {"name": "p", "from": "1.0.0"}}


def test_a_found_release_is_planned_not_announced(host, monkeypatch):
    monkeypatch.setattr(Host, "_plan_app_update",
                        lambda self, found, announce: self.calls.append(("plan", announce)))
    host._on_update_result(FOUND, None, False)
    assert host.calls == [("plan", False)]
    assert host.link() == "" and host.flashes == []


def test_an_app_update_shows_the_link_and_asks_nothing(host):
    host._on_update_plan(FOUND, _app_plan(), None, False)
    assert host._upd["state"] == "available"
    assert "FrostByte 1.0.1 is available" in host.link()
    assert "0.4 MB download" in host.flashes[-1]
    assert "app update" in host.update_status_label.text()


def test_check_now_goes_straight_to_the_offer(host, monkeypatch):
    monkeypatch.setattr(Host, "_offer_app_update", lambda self: self.calls.append("offer"))
    host._on_update_plan(FOUND, _app_plan(), None, True)
    assert host.calls == ["offer"]


def test_an_installer_release_says_why(host):
    plan = {"kind": "installer", "version": "1.0.1",
            "reason": "FrostByte 1.0.1 is built for a newer runtime."}
    host._on_update_plan(FOUND, plan, None, False)
    assert host._upd["state"] == "installer"
    assert "newer runtime" in host.update_status_label.text()
    assert "1.0.1" in host.link()


def test_a_refused_signature_is_explained_not_hidden(host):
    err = fb_appupdate.UpdateError("The update to 1.0.1 is not signed by the "
                                   "FrostByte release key")
    host._on_update_plan(FOUND, None, err, False)
    assert host._upd["state"] == "installer"
    assert "not signed" in host.update_status_label.text()


@pytest.mark.parametrize("state,call", [("available", "offer"), ("failed", "offer"),
                                        ("downloading", "cancel"), ("ready", "restart")])
def test_the_link_does_what_its_state_says(host, monkeypatch, state, call):
    monkeypatch.setattr(Host, "_offer_app_update", lambda self: self.calls.append("offer"))
    monkeypatch.setattr(Host, "_offer_cancel_update", lambda self: self.calls.append("cancel"))
    host._upd = {"state": state, "plan": _app_plan(), "found": FOUND}
    host._on_update_link()
    assert host.calls == [call]


def test_download_runs_off_thread_then_offers_the_restart(host, monkeypatch):
    staged = {}

    def _stage(plan, progress=None, cancel=None):
        assert threading.current_thread() is not threading.main_thread()
        progress("download", 50, 100)
        progress("download", 100, 100)
        staged["done"] = True
        return "/x/1.0.1"

    monkeypatch.setattr(fb_appupdate, "stage", _stage)
    host._upd = {"state": "available", "plan": _app_plan(), "found": FOUND}
    host._start_app_update()
    assert host._upd["state"] == "downloading" and "Updating to 1.0.1" in host.link()
    for t in threading.enumerate():
        if t.name == "fb-appupdate":
            t.join(10)
    assert staged == {"done": True}
    monkeypatch.setattr(fb_appupdate, "staged_version", lambda: "1.0.1")
    host.drain()
    assert host._upd["state"] == "ready"
    assert "Restart to finish updating to 1.0.1" in host.link()
    assert "ready" in host.flashes[-1]


def test_progress_shows_on_the_link(host):
    host._upd = {"state": "downloading", "plan": _app_plan()}
    host._on_update_progress("1.0.1", "download", 42, 100)
    assert "42%" in host.link()
    host._upd = {"state": "ready"}
    host._on_update_progress("1.0.1", "download", 99, 100)    # late: ignored
    assert "42%" in host.link()


def test_a_failed_update_says_why_and_offers_a_retry(host):
    host._upd = {"state": "downloading", "plan": _app_plan(), "found": FOUND}
    host._on_update_done("1.0.1", fb_appupdate.UpdateError("The download failed (boom)."))
    assert host._upd["state"] == "failed" and "boom" in host._upd["error"]
    assert "didn't finish" in host.link()
    assert "boom" in host.update_status_label.text()


def test_a_cancel_changes_nothing(host):
    host._upd = {"state": "downloading", "plan": _app_plan(), "found": FOUND}
    host._on_update_done("1.0.1", fb_appupdate.Canceled("Update canceled."))
    assert host._upd["state"] == "available"
    assert "canceled" in host.flashes[-1]


def test_undo_forgets_a_ready_update(host, monkeypatch):
    monkeypatch.setattr(fb_appupdate, "staged_version", lambda: "1.0.1")
    host._refresh_app_update_state()
    assert "Restart to finish updating" in host.link()
    assert host.update_undo_btn.isEnabled()
    undone = []
    monkeypatch.setattr(fb_appupdate, "undo", lambda: undone.append(1) or "1.0.1")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    host._undo_app_update()
    monkeypatch.setattr(fb_appupdate, "staged_version", lambda: None)
    host._refresh_app_update_state()
    assert undone == [1] and host.link() == ""
    assert "installed version (1.0.0)" in host.flashes[-1]


def test_a_rolled_back_update_is_reported_once(host, monkeypatch):
    undone = []
    monkeypatch.setattr(fb_appupdate, "undo", lambda: undone.append(1))
    host._note_rolled_back("1.0.1")
    assert "didn't start" in host.flashes[-1]
    assert undone == [1]


def test_the_status_bar_link_escapes_its_text(host):
    host._set_update_link("<b>x</b> & y")
    assert "&lt;b&gt;x&lt;/b&gt; &amp; y" in host._update_link.text()
    assert host.link() == "<b>x</b> & y"
    host._set_update_link(None)
    assert host.link() == ""

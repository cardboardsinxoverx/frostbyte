"""fb_placefile_gui.py -- the NEXRAD pane's placefile manager.

A small window off the Radar rail's "Placefiles…" button: the list of GR
placefiles (each with a switch, its state and a Remove), a URL box to add
one, and the public feeds fb_placefile.SUGGESTED offers. It edits a plain
list -- [{"url", "title", "on"}] -- and says so through `changed`; the
launcher saves it (settings.json "radar_placefiles") and hands it to the
pane. Nothing here fetches.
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
import threading as _threading
import time as _time

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout,
                             QLabel, QLineEdit, QPushButton, QScrollArea,
                             QVBoxLayout, QWidget)

import fb_placefile


class PlacefileManager(QDialog):
    """Add a placefile by URL, switch it on or off, remove it."""

    changed = pyqtSignal(list)

    def __init__(self, entries, status_fn=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Placefiles")
        self.setModal(False)
        self.resize(560, 420)
        self._entries = fb_placefile.clean_entries(entries)
        self._status_fn = status_fn
        self._rows = {}                 # url -> (checkbox, status label)

        v = QVBoxLayout(self)
        intro = QLabel(
            "GRLevelX placefiles drawn over the NEXRAD pane. Each is read "
            "again on its own Refresh interval, only while the pane is on "
            "screen. An item farther from the radar than the file's "
            "Threshold is left off. Point at an icon, track or shape to "
            "read its note.")
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#8aa;")
        v.addWidget(intro)

        self._list_host = QWidget()
        self._list = QVBoxLayout(self._list_host)
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(4)
        self._list.addStretch(1)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(self._list_host)
        v.addWidget(sc, 1)

        add = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://… placefile URL (or a "
                                         "local file path)")
        self.url_edit.returnPressed.connect(self._add_typed)
        add.addWidget(self.url_edit, 1)
        b = QPushButton("Add")
        b.clicked.connect(self._add_typed)
        add.addWidget(b)
        v.addLayout(add)

        sug = QHBoxLayout()
        self.suggest = QComboBox()
        for s in fb_placefile.SUGGESTED:
            self.suggest.addItem(s["title"], s["url"])
        self.suggest.setToolTip(
            "Public feeds, no key needed. IEM asks that its non-government "
            "data not be used on air without the provider's permission.")
        sug.addWidget(QLabel("Suggested"))
        sug.addWidget(self.suggest, 1)
        b = QPushButton("Add suggested")
        b.clicked.connect(self._add_suggested)
        sug.addWidget(b)
        v.addLayout(sug)

        self.note = QLabel("")
        self.note.setStyleSheet("color:#ffb000;")
        v.addWidget(self.note)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        v.addLayout(row)
        self._rebuild()

    # ---- the list ----------------------------------------------------
    def entries(self):
        return [dict(e) for e in self._entries]

    def _rebuild(self):
        while self._list.count() > 1:
            it = self._list.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self._rows.clear()
        if not self._entries:
            empty = QLabel("No placefiles yet. Add one by URL, or pick a "
                           "suggested feed below.")
            empty.setStyleSheet("color:#789;")
            self._list.insertWidget(0, empty)
            return
        for i, e in enumerate(self._entries):
            self._list.insertWidget(i, self._row(e))

    def _row(self, e):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(2, 2, 2, 2)
        col = QVBoxLayout()
        col.setSpacing(0)
        cb = QCheckBox(fb_placefile.label(e))
        cb.setChecked(e["on"])
        cb.setToolTip(e["url"])
        cb.toggled.connect(lambda on, u=e["url"]: self._toggle(u, on))
        col.addWidget(cb)
        st = QLabel("")
        st.setStyleSheet("color:#789; font-size:10px;")
        st.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(st)
        h.addLayout(col, 1)
        rm = QPushButton("Remove")
        rm.clicked.connect(lambda _c=False, u=e["url"]: self._remove(u))
        h.addWidget(rm)
        self._rows[e["url"]] = (cb, st)
        self._status_one(e["url"])
        return w

    def refresh_status(self, titles=None):
        """Called as the pane's fetches land: each row's state, and its
        name once the file has said its own Title."""
        for e in self._entries:
            t = (titles or {}).get(e["url"])
            row = self._rows.get(e["url"])
            if t and row is not None:
                row[0].setText(t)
            self._status_one(e["url"])

    def _status_one(self, url):
        row = self._rows.get(url)
        if row is None:
            return
        text = ""
        if self._status_fn is not None:
            try:
                text = self._status_fn(url) or ""
            except Exception:                                # noqa: BLE001
                text = ""
        row[1].setText(text or url)

    # ---- edits -------------------------------------------------------
    def _emit(self):
        self.changed.emit(self.entries())

    def _toggle(self, url, on):
        for e in self._entries:
            if e["url"] == url:
                e["on"] = bool(on)
        self._emit()

    def _remove(self, url):
        self._entries = [e for e in self._entries if e["url"] != url]
        self._rebuild()
        self._emit()

    def add(self, url, title=""):
        """Add `url` (switched on). Returns why not, or ""."""
        url = str(url or "").strip()
        why = fb_placefile.valid_url(url)
        if not why and any(e["url"] == url for e in self._entries):
            why = "That placefile is already in the list."
        if not why and len(self._entries) >= fb_placefile.MAX_ENTRIES:
            why = f"At most {fb_placefile.MAX_ENTRIES} placefiles."
        self.note.setText(why)
        if why:
            return why
        self._entries = fb_placefile.add_entry(self._entries, url, title)
        self._rebuild()
        self._emit()
        return ""

    def _add_typed(self):
        if not self.add(self.url_edit.text()):
            self.url_edit.clear()

    def _add_suggested(self):
        i = self.suggest.currentIndex()
        if i >= 0:
            self.add(self.suggest.itemData(i), self.suggest.itemText(i))


# --------------------------------------------------------------------------
# The pane's feeds: fetched on each file's own interval, only while seen
# --------------------------------------------------------------------------
class PlacefileFeeds(QObject):
    """The placefiles switched on, kept fresh for the NEXRAD pane.

    Each file is read again when ITS Refresh / RefreshSeconds says (floored
    at fb_placefile.MIN_REFRESH_S), when the radar site changes (GR sends
    the site's lat/lon, and feeds like IEM's l3attr answer for that radar),
    and never while `visible()` says the pane is off screen. Fetches run on
    threads; a result is kept only if nothing newer was asked for since.

    The pane asks `layers_for(geo, valid)` per frame (fb_placefile_paint's
    layers) and repaints on `updated`."""

    updated = pyqtSignal()
    _landed = pyqtSignal(str, int, object, object, object)

    TICK_MS = 5000
    RETRY_S = 90.0                  # a failed read is tried again after this

    def __init__(self, visible=None, parent=None):
        super().__init__(parent)
        self._visible = visible or (lambda: True)
        self._entries = []
        self._state = {}            # url -> {"pf","sheets","at","site","info"}
        self._busy = {}             # url -> the ask it is waiting on
        self._ask = 0
        self._site = None           # (lat, lon) of the radar, rounded
        self._memo = {}
        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_MS)
        self._timer.timeout.connect(self.tick)
        self._landed.connect(self._arrived)

    # ---- what is on --------------------------------------------------
    def set_entries(self, entries):
        self._entries = fb_placefile.clean_entries(entries)
        urls = {e["url"] for e in self._entries if e["on"]}
        for u in list(self._state):
            if u not in urls:
                self._state.pop(u, None)
        for u in list(self._busy):
            if u not in urls:
                self._busy.pop(u, None)       # its answer lands on nobody
        self._memo.clear()
        if urls:
            self._timer.start()
        else:
            self._timer.stop()
        self.updated.emit()
        QTimer.singleShot(0, self.tick)

    def entries(self):
        return [dict(e) for e in self._entries]

    def active(self):
        return [e for e in self._entries if e["on"]]

    def set_site(self, lat, lon):
        try:
            site = (round(float(lat), 2), round(float(lon), 2))
        except (TypeError, ValueError):
            return
        if site != self._site:
            self._site = site
            self._memo.clear()
            QTimer.singleShot(0, self.tick)

    # ---- fetching ----------------------------------------------------
    def _due(self, url, now):
        st = self._state.get(url)
        if st is None or st.get("site") != self._site:
            return True
        if st.get("pf") is None or (st.get("info") or {}).get("error"):
            return now - st["at"] >= self.RETRY_S
        return now - st["at"] >= fb_placefile.refresh_s(st["pf"])

    def tick(self):
        if self._site is None or not self.active():
            return
        try:
            if not self._visible():
                return
        except RuntimeError:
            return                             # the pane went first
        now = _time.monotonic()
        for e in self.active():
            url = e["url"]
            if url in self._busy or not self._due(url, now):
                continue
            self._ask += 1
            self._busy[url] = self._ask
            self._start(url, self._ask, self._site)

    def _start(self, url, ask, site):
        def run():
            pf, sheets, info = None, {}, {}
            try:
                text, info = fb_placefile.fetch(url, site[0], site[1])
                if text is not None:
                    pf = fb_placefile.parse(text)
                    base = info.get("url") or url
                    for n, spec in pf["icon_files"].items():
                        got = fb_placefile.icon_sheet(spec["file"], base)
                        if got:
                            sheets[n] = got
            except Exception as e:                           # noqa: BLE001
                info = dict(info or {}, error=f"{type(e).__name__}: {e}")
            try:
                self._landed.emit(url, ask, site, (pf, sheets), info)
            except RuntimeError:
                pass                           # torn down while it ran
        _threading.Thread(target=run, name="placefile", daemon=True).start()

    def _arrived(self, url, ask, site, got, info):
        if self._busy.get(url) != ask:
            return
        self._busy.pop(url, None)
        if url not in {e["url"] for e in self.active()}:
            return
        pf, sheets = got
        old = self._state.get(url) or {}
        if pf is None and old.get("pf") is not None and old.get("site") == site:
            pf, sheets = old["pf"], old.get("sheets") or {}   # keep what's up
        self._state[url] = {"pf": pf, "sheets": sheets, "site": site,
                            "at": _time.monotonic(), "info": info or {},
                            "wall": _time.time(),
                            "timed": bool(pf) and any(
                                it.get("t") for it in pf["items"])}
        self._memo.clear()
        self.updated.emit()

    # ---- for the pane ------------------------------------------------
    def layers_for(self, geo, valid_iso=None):
        """Every switched-on placefile's items for one frame (fb_placefile_
        paint layers), or [] -- nothing on, nothing read yet, no geo."""
        if not geo or not self.active():
            return []
        site = (geo.get("site") or (None, None))[:2]
        if None not in site:
            self.set_site(*site)
        when = None
        if valid_iso:
            try:
                import datetime as _dtm
                when = _dtm.datetime.fromisoformat(
                    str(valid_iso).replace("Z", "+00:00"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=_dtm.timezone.utc)
            except ValueError:
                when = None
        timed = any(st.get("timed") for st in self._state.values())
        key = (geo.get("proj4"), tuple(geo.get("a") or ()),
               tuple(geo.get("ll") or ()), when if timed else None)
        hit = self._memo.get(key)
        if hit is not None:
            return hit
        out = []
        for e in self.active():
            st = self._state.get(e["url"])
            if not st or st.get("pf") is None:
                continue
            pf = st["pf"]
            try:
                prims = fb_placefile.place(pf, geo, when)
            except Exception as ex:                          # noqa: BLE001
                print(f"[placefile] placing {e['url']} failed "
                      f"({type(ex).__name__}: {ex})", file=_sys.stderr)
                continue
            if prims:
                out.append({"prims": prims, "sheets": st.get("sheets") or {},
                            "fonts": pf["fonts"],
                            "icon_files": pf["icon_files"]})
        if len(self._memo) > 300:
            self._memo.clear()
        self._memo[key] = out
        return out

    def titles(self):
        return {u: st["pf"]["title"] for u, st in self._state.items()
                if st.get("pf") and st["pf"].get("title")}

    def status(self, url):
        """One line on a placefile's state, for the manager."""
        on = any(e["url"] == url for e in self.active())
        if not on:
            return "off"
        st = self._state.get(url)
        if url in self._busy and st is None:
            return "reading…"
        if st is None:
            return ("waiting for the NEXRAD pane (a scan on screen)"
                    if self._site is None else "waiting to be read")
        info, pf = st.get("info") or {}, st.get("pf")
        if pf is None:
            return f"no answer: {info.get('error') or 'nothing came back'}"
        when = _time.strftime("%H:%MZ", _time.gmtime(st.get("wall", 0)))
        every = fb_placefile.refresh_s(pf)
        every = (f"{every / 60:.0f} min" if every >= 120
                 else f"{every:.0f} s")
        s = (f"{len(pf['items']):,} items · read {when} · every {every}")
        if info.get("stale"):
            s += " · server failed, showing the last copy"
        if pf.get("skipped"):
            s += f" · {pf['skipped']} lines not understood"
        return s

    def note(self):
        """The pane bar's few words: how many placefiles are up, or ""."""
        act = self.active()
        if not act:
            return ""
        ok = sum(1 for e in act
                 if (self._state.get(e["url"]) or {}).get("pf") is not None)
        bad = sum(1 for e in act
                  if (self._state.get(e["url"]) or {}).get("pf") is None
                  and e["url"] in self._state)
        s = f"📍 {ok}/{len(act)} placefile{'s' if len(act) != 1 else ''}"
        if bad:
            s += f" · {bad} not answering"
        return s

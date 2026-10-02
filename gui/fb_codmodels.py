#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_codmodels.py — the model page, College of DuPage's shape: the HOST.

WHAT THIS IS
------------
NEXLAB's forecast page (weather.cod.edu/forecast), for FrostByte's engines —
and since 2026-09-16 the page IS a page: gui_web/model_page.html, one HTML/JS
document in a QWebEngineView, with the 250px sidebar (Select Model, Select
Run, the products as accordions, the forecast hours as an 8-column grid), the
picture, the timer bar with its draggable hour handle, the five buttons, the
loop engine and the keyboard all in the browser. Evan, on how COD's page is
built ("PHP page, Python plots, JavaScript loops the imagery"): make ours
mimic it — the whole page in HTML/JS, JavaScript preloading and looping the
frames, Python only making them.

So this module is the HOST and nothing more. It reads the state, hands it to
the page, and carries the page's picks back to the card:

    payload()      the whole state as one dict — which model, run, region,
                   sector, product, the hour window, which hours are built
                   (as file:// URLs), the georeference, the catalogue, and
                   what the rota is doing about the missing hours
    refresh()      recompute it and push it into the live page (FB_SET);
                   a merge on the page's side, so a landed piece of the fan
                   never disturbs a running loop. COALESCED: however many
                   pickers move in one turn of the event loop, the page is
                   handed one state, the last — a product pick moves the
                   group combo and then the product combo, and the half-way
                   state (the group's first product) is nothing the page
                   should ever see, let alone start decoding frames for.
    apply_event()  one pick the page made — {kind: "model", value: "GFS"} —
                   landed on the card through the same call a click on the
                   old Qt control made, then _fan_aim() and refresh()

The page's picks come back by POLLING window.FB_TAKE_EVENTS() every 60 ms
(POLL_MS) while the page is on screen — the house idiom (the meso globe's
FB_TAKE_DETAIL, the storm globe's FB_TAKE_PICK): a page-ready race can only
ever lose a click, and a queue on the page loses nothing.

WHY IT OWNS NO STATE
--------------------
Every control on the page is a SECOND VIEW of a picker that already exists on
the Products card beside it — the model row drives `fcst_model`, the products
drive `fcst_map_group` / `fcst_map_type`, the hours come off `fcst_rng` and
`fcst_step`. Nothing is duplicated, because a duplicate is a thing that can
disagree: the fan rota builds what the CARD describes, so a page with its own
private model would be a page showing hours nothing was pre-building. The
page keeps only VIEW state — the hour on screen, the loop, the zoom.

WHY IT IS FAST, WHICH IS THE WHOLE POINT
----------------------------------------
COD's slider is instant because every hour is already rendered on their
servers. Ours are too, when the fan rota has been through: a fan is a folder
of frames on disk, and this page is a viewer over exactly that folder. A lit
hour is a frame the page can decode; a dim one says so, in the grid, before
you click it — the lit squares ARE the loading bar COD draws over its image,
moved somewhere you can read it at a glance.

Nothing here renders. If the fan is missing, ↻ Build asks the rota for the
next PIECE of it — through the rota's own chunker and every gate the rota
keeps, never a 385-chart job of its own — and the grid fills in behind you.
The one thing this host makes itself is a PROXY of each frame
(fb_model_web.make_proxies, in a background lane once the page is on screen):
a quarter-megabyte JPEG beside the seven-megabyte PNG, which is what lets a
browser page over 3600x2304 charts loop at all.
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

import json
import logging
import os
import sys
import time

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QSizePolicy

logger = logging.getLogger(__name__)

# The page's sidebar width — COD's #navigation is a fixed 250px and the page
# keeps it. Informational on the Qt side: the host itself asks for no width
# at all (see __init__), or the window's minimum climbs past a 1920 screen
# and loses its maximize button, which it has done once already.
RAIL_W = 250

# The model row, grouped the way NEXLAB groups it — by how far the model runs,
# because that is the first thing you choose between. (heading, [model label]).
# Labels are the Products card's own, so a click here is a click there.
MODEL_GROUPS = (
    ("Short Range", ("HRRR", "RRFS", "RRFS Ensemble", "HREF", "SREF",
                     "NAM 3km")),
    ("Medium Range", ("NAM", "RDPS")),
    ("Long Range", ("GFS", "ECMWF", "ICON", "GDPS", "UKMET", "GEFS Ensemble",
                    "GEPS Ensemble", "ECMWF Ensemble")),
    ("AI", ("ECMWF AIFS", "AIGFS", "AIGEFS", "ECMWF AIFS Ensemble")),
    ("Climate", ("CFS",)),
    ("Blend", ("NBM", "FrostByte Blend")),
)

# The page's step choices — the card's own combo items, restated so the page
# can offer them before the card is asked.
STEPS = ("1", "3", "6", "12", "24")

# THE TWO ENSEMBLES DRAWN FROM NCEP'S OWN PRODUCTS. The HREF's and the SREF's
# charts are their published mean / PMM / probability files, so those charts
# exist only for them and they draw nothing else (frostbyte_gui
# .model_product_gap). Each has a product group of its own, named for it.
# Evan, 2026-09-28: "why is HREF and SREF options in the left panel" -- they
# were there on every model, as the only way IN: the model's own button was
# dim unless one of its charts was already on screen. Now the group shows
# only while its model is picked, the model's button always works (it lands
# on the nearest chart of its own, _counterpart), and leaving it goes back to
# the chart you were on.
ENS_OWN = ("HREF", "SREF")

# What a chart shows -> what to look for in an ensemble's own list, first
# match wins: a reflectivity chart becomes the HREF's PMM reflectivity, a
# precip total its PMM QPF, a 2 m temperature its mean 2 m temperature.
_COUNTERPART_TOPICS = (
    ("updraft helicity", "updraft helicity"), ("reflect", "reflect"),
    ("helicity", "srh"), ("srh", "srh"), ("cape", "cape"),
    ("lifted", "lifted"), ("dewpoint", "dewpoint"), ("2 m temp", "2 m temp"),
    ("snow", "snow"), ("freezing", "freezing"), ("sleet", "sleet"),
    ("qpf", "qpf"), ("precip", "qpf"), ("gust", "wind"), ("wind", "wind"),
    ("visib", "visib"), ("ceiling", "ceiling"), ("lightning", "lightning"),
    ("echo top", "echo top"), ("pwat", "pwat"), ("precipitable", "pwat"),
)


def _counterpart(label, items):
    """The chart in `items` nearest what `label` shows; the first one when
    nothing matches."""
    text = str(label or "").lower()
    for have, want in _COUNTERPART_TOPICS:
        if have in text:
            hit = next((i for i in items if want in i.lower()), None)
            if hit:
                return hit
    return items[0] if items else None

# How many frames one proxy lane takes: a landed piece is a dozen hours and
# then two dozen (frostbyte_gui's FAN_CHUNK / FAN_CHUNK_LATER), so a piece is
# one lane or two — which keeps the proxies a minute behind the frames rather
# than an afternoon. A batch that fails is tried once more, after a pause, and
# then left as PNG frames — the page can draw those too.
PROXY_BATCH = 16
PROXY_RETRY_S = 30

# The regions whose second picker is a DOMAIN on the card rather than an SPC
# sector: the card's combo attribute, by the card's own region code.
# Australia is the only one left: the Arctic's and Antarctica's held POLAR
# and seven plate-carrée sectors each, and the sectors were deleted on
# 2026-09-20 -- a pole is the round chart, whole, with nothing to pick.
_DOMAIN_COMBOS = {"AU": "fcst_au_domain"}
# The same picker on the ANALYSIS rows, by the row's key — the launcher's own
# table (_ANALYSIS_DOMAIN_ROW) where the window has one.
_ANALYSIS_DOMAIN_COMBOS = {"au": "au_domain"}


def _state_key(spec, mode, region, product, sector=""):
    """What the page treats as ITS OWN identity: the fan key on the Forecast
    side (fan_key: engine + product + model + run + sector, never the hour
    window — a wider window is the same fan with more squares), and the
    region + sector + product on the Analysis side, which has no fan."""
    if mode == "Forecast" and spec:
        return "fan:" + str(spec.get("key") or "")
    if sector:
        return f"{mode}:{region}:{sector}:{product}"
    return f"{mode}:{region}:{product}"


def _still_argv(spec, hour, run=""):
    """ONE frame of the fan `spec` describes, as argv: the fan's own command
    with its window swapped for the frame and the loop flags taken out. The
    launcher's _still_of_fan does this and pins the cycle too; this is the
    floor under it for a host that has none."""
    cmd, out, i = [str(a) for a in (spec or {}).get("command") or []], [], 0
    while i < len(cmd):
        if cmd[i] == "--animate":
            i += 1
        elif cmd[i] == "--fps":
            i += 2
        elif cmd[i] == "--fhr":
            out += ["--fhr", str(int(hour))]
            i += 2
        else:
            out.append(cmd[i])
            i += 1
    return out if len(out) >= 3 else None


class ModelBrowser(QWidget):
    """The host. `owner` is the launcher window; every hook it reaches for is
    guarded, so a host without the Products card degrades to an empty page
    rather than failing to build."""

    # The page's picks are polled, not pushed (see the module docstring), so
    # this is the floor under every click's latency. 60 ms is a frame and a
    # half; COD's click is a JavaScript handler and has no floor at all.
    POLL_MS = 60
    # The baked file's name. A second host of the same page (fb_tropmodels)
    # bakes beside this one and must not overwrite it.
    PAGE_FILE = "model_page.html"
    PAGE_NAME = "Charts page"          # what the stage calls it

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self._owner = owner
        self._mode = "Forecast"      # Analysis | Forecast
        self._region_label = "United States"
        self._hour = None            # the hour the page says it is showing
        self._skip = set()           # hours this model does not post
        self._frames = {}            # hour -> frame path, for the built fan
        self._runs_for = None        # which model's cycles were last listed
        self._status = ""            # the last thing the host said, until the
                                     # page has been handed it (see _say)
        self._status_seq = 0         # one per thing said, so a repeat flashes
        # the page
        self.web = None
        self._page_path = None
        self._page_sig = None        # template fingerprint the page was baked from
        self._page_failed = None     # a fingerprint whose bake failed (said once)
        self._web_ready = False
        self._last_push = None       # the last state JSON the page was given
        self._shown = False
        self._refresh_pending = False
        # a page that will not come up (see _page_went_down)
        self._page_down = False      # waiting on the retry clock
        self._downs = []             # when it failed, inside RELOAD_WINDOW_S
        self._gave_up = False        # stopped until the page is shown again
        self._up_since = 0.0         # when the page last answered FB_SET
        self._overdue = False        # the load watchdog ran out
        self._reload_wanted = False  # load the page on disk again
        self._retry_at = 0.0
        # the proxy lane
        self._proxy_proc = None
        self._proxy_asked = set()
        self._proxy_failed = set()
        self._proxy_batch = []
        self._proxy_hold_until = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._host = root
        # The stand-in until the page is made — and the whole pane where
        # there is no QtWebEngine to make it in, or while the page is being
        # reloaded after a crash. WRAPPED and with no minimum of its own: a
        # QLabel's minimum width is its longest unbreakable line, and a
        # sentence here once pushed the WINDOW's minimum past the width of a
        # 1920 screen.
        self.stage = QLabel("Pick a model and a parameter.")
        self.stage.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stage.setObjectName("Muted")
        self.stage.setWordWrap(True)
        self.stage.setMinimumWidth(0)
        self.stage.setMinimumHeight(240)
        self.stage.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Expanding)
        root.addWidget(self.stage, 1)
        self.setMinimumWidth(0)

        self._poll = QTimer(self)
        self._poll.setInterval(self.POLL_MS)
        self._poll.timeout.connect(self._poll_events)

    # -- reading the card -------------------------------------------------
    def _unit(self):
        """'h' or 'min': what this page's frame numbers count."""
        spec, _why = self._spec()
        return str((spec or {}).get("unit") or "h")

    def _label(self, h):
        import fb_model_web
        return fb_model_web.frame_label(h, self._unit())

    def _spec(self):
        """(recipe, why-not): the Products card's current fan recipe, or None
        and the sentence that says why the card cannot make one. One source
        of truth, and it is the card — see the module docstring."""
        fn = getattr(self._owner, "_fcst_anim_spec", None)
        if not callable(fn):
            return None, ""
        try:
            spec, why = fn()
        except Exception as e:                                # noqa: BLE001
            return None, str(e)
        return spec, (why or "")

    def _hours(self, spec):
        """The hours the grid shows: the recipe's own, so a lit square is
        always a frame the viewer can actually put on screen."""
        if not spec:
            return []
        try:
            return [int(h) for h in (spec.get("hours") or [])]
        except (TypeError, ValueError):
            return []

    def _fan(self, spec):
        look = getattr(self._owner, "_fan_lookup", None)
        if spec is None or not callable(look):
            return None
        return look(spec["key"])

    # The regions this page offers, and what each one is called on the two
    # launcher rows underneath it. Read off the window's own table so there is
    # exactly one list of regions in the app.
    def _regions(self):
        table = getattr(self._owner, "_MAPWIN_REGION_ROW", None) or {}
        return [(label, spec) for label, spec in table.items()]

    def _region_spec(self):
        table = getattr(self._owner, "_MAPWIN_REGION_ROW", None) or {}
        return table.get(self._region_label, ("conus", "CONUS", "CONUS"))

    def _region_from_card(self):
        """The label the card's fcst_region code answers to — so a region
        the card was restored to at startup is the one the page shows."""
        cb = getattr(self._owner, "fcst_region", None)
        code = cb.currentText() if cb is not None else None
        if code:
            for label, spec in self._regions():
                if spec[2] == code:
                    return label
        return self._region_label

    def _catalog(self):
        """The product menu for this mode and region — the launcher row's own,
        so the page and the row can never offer different things."""
        owner = self._owner
        key, _code, fcst = self._region_spec()
        try:
            if self._mode == "Forecast":
                groups = owner._fcst_groups(fcst)
                model = self._model_now()
                groups = {g: v for g, v in (groups or {}).items()
                          if g not in ENS_OWN or g == model}
            else:
                # The row's LIVE catalog, not the table of what it can hold:
                # the United States row's list is the GFS adapter's shorter
                # one while the sector is outside the CONUS box.
                live = getattr(owner, "_analysis_row_groups", None)
                groups = (live(key) if callable(live)
                          else owner._meso_row_groups.get(key) or {})
        except Exception:                                     # noqa: BLE001
            return []
        return [{"group": g, "items": list(items)}
                for g, items in (groups or {}).items()]

    def _model_now(self):
        cb = getattr(self._owner, "fcst_model", None)
        return cb.currentText() if cb is not None else ""

    def _ens_switch(self, name):
        """(group, product) the card moves to when the model becomes `name`,
        or None when the chart on screen stays. Into HREF / SREF: its own
        chart nearest the one on screen. Out of one, while on its own chart:
        the chart that was on screen before it was picked."""
        owner = self._owner
        if self._mode != "Forecast":
            return None
        group_cb, type_cb, _run = self._row()
        if type_cb is None:
            return None
        now, cur = self._model_now(), type_cb.currentText()
        try:
            groups = owner._fcst_groups(self._region_spec()[2]) or {}
        except Exception:                                     # noqa: BLE001
            return None
        if name in ENS_OWN and name != now:
            own = list(groups.get(name) or [])
            if own and cur not in own:
                return name, _counterpart(cur, own)
            return None
        if now in ENS_OWN and name not in ENS_OWN and cur in (groups.get(now) or []):
            back = getattr(self, "_before_ens", None)
            if back and back[1] in (groups.get(back[0]) or []):
                return back
            first = next(((g, v[0]) for g, v in groups.items()
                          if g not in ENS_OWN and v), None)
            return first
        return None

    def _row(self):
        """(group combo, product combo, handler) for the row this page is
        currently standing on."""
        owner = self._owner
        if self._mode == "Forecast":
            return (getattr(owner, "fcst_map_group", None),
                    getattr(owner, "fcst_map_type", None),
                    getattr(owner, "on_run_fcst", None))
        key, _code, _f = self._region_spec()
        spec = (getattr(owner, "_MESO_MENU_ROWS", {}) or {}).get(key)
        if not spec:
            return None, None, None
        return (getattr(owner, spec[0], None) if spec[0] else None,
                getattr(owner, spec[1], None),
                getattr(owner, spec[2], None))

    def _models(self):
        """The model menu: COD's groups, with the card's horizon notes, and
        which of them THIS region can actually be drawn with.

        `off` is per model rather than one flag for the whole row, because the
        row is no longer all-or-nothing outside CONUS. The global models are
        live everywhere (forecast_maps over the region's box, or the
        region's own adapter for the GFS and the Blend); the CONUS-gridded
        ones go dim, and on the polar discs all but the GFS do. A button you can
        press that the engine will ignore is a lie; a whole row you cannot
        press when two of its choices work is a different one."""
        owner = self._owner
        known = getattr(owner, "_FCST_MODEL_MAX", None) or {}
        notes = getattr(owner, "_FCST_MODEL_NOTES", None) or {}
        usable = None
        fn = getattr(owner, "_fcst_models_for", None)
        if callable(fn):
            region_cb = getattr(owner, "fcst_region", None)
            try:
                usable = fn(region_cb.currentText() if region_cb is not None
                            else "CONUS")
            except Exception:                                 # noqa: BLE001
                usable = None
        # ...and which of them can draw THIS PRODUCT, which is a separate
        # question from which can draw this region. The Ensemble group is two
        # different ensembles' work: a mean-and-spread chart comes from the
        # GEFS, the GEPS or the AIGEFS, the paintballs from the RRFS
        # Ensemble, and the RRFS Ensemble draws nothing but those four
        # (frostbyte_gui.model_product_gap). Dimming the rest is the same rule
        # this row already keeps for the OCONUS adapters -- a button you can
        # press that the engine will ignore is a lie -- and it puts the
        # answer on screen before anything is pressed, which is the half of
        # Evan's 2026-09-20 report the refusal does not cover: "its not
        # saying whats wrong either or even letting me know it wont build".
        # The refused model also says WHY, in its own tip.
        gap = None
        if self._mode == "Forecast":
            fn = getattr(_gui(owner), "model_product_gap", None)
            sub = getattr(owner, "_fcst_subcommand_now", None)
            cb = getattr(owner, "fcst_map_type", None)
            region_cb = getattr(owner, "fcst_region", None)
            if callable(fn) and callable(sub) and cb is not None:
                try:
                    product, subcommand = cb.currentText(), sub()
                    code = (region_cb.currentText()
                            if region_cb is not None else "CONUS")
                    if subcommand:
                        # No subcommand is no opinion: a row that cannot say
                        # what it would run must not dim the model that runs
                        # it (see _fcst_subcommand_now, which answers None).
                        gap = (lambda m:                       # noqa: E731
                               fn(product, subcommand, m, code))
                except Exception:                             # noqa: BLE001
                    gap = None
        out = []
        for group, names in MODEL_GROUPS:
            for name in names:
                if known and name not in known:
                    continue
                note = notes.get(name, "")
                if isinstance(note, (tuple, list)):
                    note = " ".join(str(x) for x in note)
                why = gap(name) if gap is not None else None
                # A product gap the pick itself closes is no gap: HREF and
                # SREF land on a chart of their own, and leaving one goes
                # back to the chart before it (see _ens_switch).
                if why:
                    to = self._ens_switch(name)
                    if to:
                        why, note = None, f"Switches to {to[1]}."
                out.append({"group": group, "name": name,
                            "note": (f"F{int(known.get(name, 384)):03d}"
                                     if known else ""),
                            "off": bool((usable is not None
                                         and name not in usable) or why),
                            "tip": str(why or note)})
        return out

    def _runs(self):
        """The cycle list as the page draws it: every item with the stamp the
        card keeps for it (a dated one lands in COD's per-date table), the
        pinned one, and whether the list is being fetched."""
        owner = self._owner
        cb = getattr(owner, "fcst_run", None)
        if cb is None:
            return {"items": [], "current": "", "enabled": False, "tip": "",
                    "loading": False}
        stamps = getattr(owner, "_fcst_run_stamps", None) or {}
        labels = [cb.itemText(i) for i in range(cb.count())]
        items = [{"label": t, "stamp": str(stamps.get(t) or "")} for t in labels]
        on = bool(cb.isEnabled())
        return {"items": items, "current": cb.currentText(), "enabled": on,
                # "Loading…" in the combo, or a pinned list being fetched
                # again behind the pin (see the launcher's on_refresh_runs)
                "loading": (labels == ["Loading…"]
                            or bool(getattr(owner, "_fcst_runs_loading", False))),
                "error": str(getattr(owner, "_fcst_runs_error", "") or ""),
                "tip": (
                    "Which posted cycle to read. Open it and the model's "
                    "cycles are listed — Latest lets each product pick the "
                    "newest run its own feed carries. Pinning a run is part "
                    "of the recipe, so the fan rota builds THAT cycle's hours."
                    if on else
                    "Cycles are a CONUS-engine choice — every other region "
                    "reads the latest run its own feed carries.")}

    def _sector_combo(self):
        """(combo, caption) for the region's second picker: CONUS's SPC
        sector, or the domain combo of a region that has domains; None
        where there is nothing to choose.

        BOTH SIDES. The Analysis side once offered none, while its chart was
        still drawn from the analysis row's own sector combo — out of sight
        in the launcher column, and restored from the saved pickers. So the
        page said "United States" over a Southeast chart and had no control
        that could change it (Evan, 2026-09-18). The combo the row's Generate
        reads is the one the page shows."""
        owner = self._owner
        key, _code, fcst = self._region_spec()
        if self._mode != "Forecast":
            if key == "conus":
                return getattr(owner, "conus_sector", None), "Sector"
            table = (getattr(owner, "_ANALYSIS_DOMAIN_ROW", None)
                     or _ANALYSIS_DOMAIN_COMBOS)
            name = table.get(key)
            return (getattr(owner, name, None) if name else None), "Domain"
        if fcst == "CONUS":
            return getattr(owner, "fcst_sector", None), "Sector"
        name = _DOMAIN_COMBOS.get(fcst)
        return (getattr(owner, name, None) if name else None), "Domain"

    def _sectors(self):
        cb, caption = self._sector_combo()
        if cb is None:
            return [], "", ""
        items = [cb.itemText(i) for i in range(cb.count())]
        return ([{"label": lab, "key": lab} for lab in items],
                cb.currentText(), caption)

    def _lane_sentence(self):
        """What the fan lane is actually downloading, from the launcher."""
        try:
            fn = getattr(_gui(self._owner), "_fan_activity", None)
            if callable(fn):
                return fn(self._owner) or ""
        except Exception:                                     # noqa: BLE001
            return ""
        return ""

    def _rota(self, spec, hours, building):
        """What the rota is doing about this fan, in one word and one
        sentence — the same gates _fan_tick keeps, read off the same
        attributes, so the page's ↻ Build can say what the card's hint
        says instead of sitting orange for no visible reason."""
        owner = self._owner
        if not getattr(owner, "fan_prebuild_enabled", False):
            return "off", ("Pre-build is off: one press of ↻ Build renders "
                           "this whole fan; the switch in ⚙ turns the "
                           "background rota on.")
        if building:
            act = self._lane_sentence()
            return "building", (act or "Downloading this model — the squares "
                                "light as the hours land.")
        if getattr(owner, "_fan_proc", None) is not None:
            busy = getattr(owner, "_fan_spec", None) or {}
            act = self._lane_sentence()
            missing_now = [h for h in hours
                           if h not in self._frames and h not in self._skip]
            if spec and not missing_now:
                tail = "This model is complete. That download is the idle fill."
            else:
                tail = "↻ Build pauses that and downloads this model."
            who = act or (f"Downloading {busy.get('label') or 'another model'}")
            return "busy", f"{who}. {tail}"
        missing = [h for h in hours if h not in self._frames and h not in self._skip]
        if spec and not missing:
            return "whole", "Every hour of this fan is built."
        cap = getattr(_gui(self._owner), "FAN_MAX_FRAMES", 200)
        if spec and int(spec.get("frames") or 0) > cap:
            # No "or press ↻ Build": Build refuses a window over the cap too.
            return "over_cap", (f"This window is {spec.get('frames')} charts; the "
                                f"rota builds up to {cap}. Narrow the window "
                                "in ⚙ to build it.")
        if getattr(owner, "_runners", None):
            return "user_run", "Your own run is in flight; the rota waits for it."
        cool = (getattr(owner, "_fan_fail", None) or {}).get((spec or {}).get("key"))
        if cool and cool[1] > time.time():
            mins = int((cool[1] - time.time()) // 60) + 1
            if len(cool) > 2 and cool[2] == "behind":
                return "cooldown", ("The last piece came back on an older model run "
                                    "than the hours already built, so it was not "
                                    f"kept; the rota asks again in {mins} min. "
                                    "↻ Build tries now.")
            return "cooldown", (f"The last piece of this fan failed; the rota tries "
                                f"again in {mins} min. "
                                "↻ Build tries now.")
        # CARRIED: a pick or a press is taking this fan to its last hour, and
        # the lane is only empty because one piece has just landed and the
        # next is a moment away. The page used to fall through to the budget
        # line here -- "↻ Build does not wait" -- which is an invitation to
        # press a button that had nothing left to do.
        aimed = getattr(_gui(self._owner), "_fan_is_aimed", None)
        if spec and callable(aimed) and aimed(owner, spec.get("key")):
            return "queued", ("The next piece of this fan is starting — "
                              "nothing to press.")
        try:
            import fb_limits
            if not fb_limits.may_start_lane():
                return "budget", "Every background lane is busy; the rota waits its turn. ↻ Build does not wait."
        except Exception:                                     # noqa: BLE001
            pass
        return "idle", "The rota builds the missing hours in the background; ↻ Build starts now and carries on to the last hour."

    def _find_analysis_frames(self):
        """The chart the analysis rota built for the product and region on
        screen, as {0: path} — looked up in the rota's own index under the
        key of the row's own command (the launcher's _ana_lookup), never
        globbed for by name: a name match served whichever file happened to
        contain the word, from any region and any sector. Any age: an
        hour-old analysis stays up while the next one renders."""
        fn = getattr(self._owner, "_ana_lookup", None)
        if not callable(fn):
            return {}
        try:
            rec = fn()
        except Exception:                                     # noqa: BLE001
            logger.exception("model page: the analysis lookup failed")
            return {}
        paths = (rec or {}).get("paths") or []
        return {0: paths[0]} if paths else {}

    def _auto_generate_analysis(self, force=False):
        """Tell the analysis rota what is on screen. It renders the chart in
        a background lane and this page shows it when it lands — the row's
        own Generate is NOT pressed, which is a job card and the Preview tab
        raised over the page that asked."""
        if self._mode != "Analysis":
            return
        fn = getattr(self._owner, "_ana_aim", None)
        if callable(fn):
            try:
                fn(force=force)
            except Exception:                                 # noqa: BLE001
                logger.exception("model page: could not aim the analysis rota")

    def _analysis_status(self):
        """(word, sentence) from the rota on the chart on screen."""
        fn = getattr(self._owner, "_ana_state", None)
        if not callable(fn):
            return "", ""
        try:
            return fn()
        except Exception:                                     # noqa: BLE001
            return "", ""

    def payload(self):
        """The page's whole state, as one dict. Cheap enough to build on any
        change — the only filesystem work is one index read, a header read
        per built frame, and a stat per proxy."""
        import fb_model_web
        owner = self._owner
        self._region_label = self._region_from_card()
        spec, why = self._spec() if self._mode == "Forecast" else (None, "")
        if self._mode == "Forecast":
            hours = self._hours(spec)
            warm = self._fan(spec)
            hset = set(hours)
            self._frames = {h: p for h, p in (warm or {}).get("hours", {}).items()
                            if h in hset}
            self._skip = set((warm or {}).get("skip") or ()) & hset
            if self._hour not in self._frames:
                self._hour = next(iter(sorted(self._frames)), None)
        else:
            hours = []
            self._skip = set()
            self._hour = 0
            self._frames = self._find_analysis_frames()
            warm = None
        built = {str(h): fb_model_web.frame_url(p)
                 for h, p in sorted(self._frames.items())}
        if self._mode != "Forecast":
            # An analysis is re-rendered under the SAME name when its valid
            # time has not moved, and the page keys a decoded frame by URL —
            # so the URL carries the file's time, or a fresh chart would sit
            # behind the old pixels.
            for h, p in self._frames.items():
                try:
                    built[str(h)] += f"?v={int(os.path.getmtime(p))}"
                except OSError:
                    pass
        geo_, run_stamp = None, ""
        if self._frames:
            first = self._frames[min(self._frames)]
            geo_ = fb_model_web.geo(first)
            # The cycle the rota filed these hours under, which the engine
            # named — and only then the first frame's own sidecar, which the
            # engine stamps with the same run (fb_model_web.run_stamp).
            run_stamp = (str((warm or {}).get("run") or "")
                         or fb_model_web.run_stamp(first))

        _g, type_cb, _run = self._row()
        product = type_cb.currentText() if type_cb is not None else ""
        group = _g.currentText() if _g is not None else ""
        model_cb = getattr(owner, "fcst_model", None)
        model = model_cb.currentText() if model_cb is not None else ""
        # The row responds as long as ANY model on it does; which ones is
        # each entry's own `off` (see _models).
        model_on = bool(model_cb.isEnabled()) if model_cb is not None else True
        run_cb = getattr(owner, "fcst_run", None)
        stamps = getattr(owner, "_fcst_run_stamps", None) or {}
        pinned = stamps.get(run_cb.currentText()) if run_cb is not None else None
        if pinned:
            run_stamp = str(pinned)
        step_cb = getattr(owner, "fcst_step", None)
        fps_e = getattr(owner, "fcst_fps", None)
        rng = getattr(owner, "fcst_rng", None)
        try:
            window = list(rng.get()) if rng is not None else [0, 0]
        except Exception:                                     # noqa: BLE001
            window = [0, 0]
        try:
            max_hour = int(owner._fcst_effective_max())
        except Exception:                                     # noqa: BLE001
            max_hour = 384
        secs, sector, sector_label = self._sectors()
        building = ""
        busy = getattr(owner, "_fan_spec", None)
        if (getattr(owner, "_fan_proc", None) is not None and busy and spec
                and busy.get("key") == spec.get("key")):
            model = str(busy.get("model") or "")
            n = len(busy.get("hours") or [])
            building = (f"downloading {model}…" if model
                        else (f"building {n} hours…" if n else "downloading…"))
        if self._mode == "Forecast":
            rota, rota_hint = self._rota(spec, hours, building)
            if rota == "queued":
                building = "next piece…"
        else:
            rota, rota_hint = self._analysis_status()
            building = rota_hint if rota in ("building", "queued") else ""
        fronts_cb = getattr(owner, "fcst_fronts", None)
        _k, _c, fcst_code = self._region_spec()
        still = getattr(owner, "fcst_still", None)
        fhr = getattr(owner, "fcst_fhr", None)
        state = {
            "key": _state_key(spec, self._mode, self._region_label, product,
                              sector),
            "mode": self._mode,
            "regions": [{"label": lab, "code": sp[2]} for lab, sp in self._regions()],
            "region": self._region_label,
            "sectors": secs, "sector": sector, "sector_label": sector_label,
            "models": self._models(), "model": model, "model_enabled": model_on,
            "runs": self._runs(),
            "catalog": self._catalog(), "group": group, "product": product,
            "hours": hours, "built": built, "skip": sorted(self._skip),
            "step": (step_cb.currentText() if step_cb is not None else "6"),
            # what the numbers in hours/built/skip COUNT: "h", or "min" for
            # a sub-hourly fan (the page labels a frame +2:15, not F135)
            "unit": str((spec or {}).get("unit") or "h"),
            "steps": list(STEPS), "window": window, "max_hour": max_hour,
            # the card's frame rate — where the loop-maker's FPS box starts
            "fps": ((fps_e.text() if fps_e is not None else "") or "8"),
            # the Saved look — where the loop-maker's Look buttons start
            "look": (owner.saved_look() if callable(getattr(owner, "saved_look",
                                                            None)) else "minimal"),
            # the fan's OWN cadence in the unit above (the loop-maker offers
            # multiples of it); the step combo counts hours even where the
            # frames count minutes
            "fan_step": int((spec or {}).get("step") or 0),
            "geo": geo_,
            "run_stamp": run_stamp,
            "why": why if (self._mode == "Forecast" and spec is None) else "",
            "building": building, "rota": rota, "rota_hint": rota_hint,
            "fan_enabled": bool(getattr(owner, "fan_prebuild_enabled", False)),
            "fronts": {"on": bool(fronts_cb.isChecked()) if fronts_cb is not None else False,
                       "enabled": bool(fronts_cb is not None and fcst_code == "CONUS"
                                       and "MSLP" in product)},
            # what Generate makes when no hour is on screen: the card's F-hr
            # box, which the page names on the button rather than hiding
            "output": {"mode": ("still" if still is None or still.isChecked() else "fan"),
                       "fhr": (fhr.text() if fhr is not None else "")},
            "empty": ("No hour of this fan is built yet — ↻ Build renders "
                      "the missing hours in the background, and the squares "
                      "light up as they land." if self._mode == "Forecast"
                      else (rota_hint or f"{product} renders in the "
                            "background and appears here.")),
            "status": self._status, "status_seq": self._status_seq,
        }
        return state

    # -- painting ---------------------------------------------------------
    def refresh(self, now=False):
        """Re-read the state and hand it to the page.

        Coalesced through a zero-length single-shot (see the module
        docstring): every caller in one turn of the event loop — the card's
        signals, a pick's own trailing refresh, a landed piece — adds up to
        ONE payload and ONE push, of the final state. `now=True` is for the
        load handler and for tests, which want the answer in hand."""
        if now:
            self._refresh_pending = False
            self._refresh_now()
            return
        if self._refresh_pending:
            return
        self._refresh_pending = True
        QTimer.singleShot(0, self._refresh_later)

    def _refresh_later(self):
        if not self._refresh_pending:
            return
        self._refresh_pending = False
        try:
            self._refresh_now()
        except RuntimeError:
            pass                       # the window went away under the shot

    def _refresh_now(self):
        state = self.payload()
        # ANALYSIS OR FORECAST IS A QT CONTROL NOW (the row above this panel;
        # see the window's _mb_mode_shown), so the side has to be pushed to
        # the window as well as to the page. Here and not in _pick_mode,
        # because the side also moves from Browse's handoff (show_analysis)
        # and from anything else that puts this page on a region's analysis.
        # ...and only from THIS page. The Tropical Models page is this same
        # class over the hurricane models, hosted by the same window, with no
        # Analysis side and no row to light — its refreshes must not reach
        # into the Products view and answer for a side it does not have.
        fn = getattr(self._owner, "_mb_mode_shown", None)
        if callable(fn) and getattr(self._owner, "model_browser", None) is self:
            try:
                fn(self._mode)
            except Exception:                              # noqa: BLE001
                logger.exception("model page: the mode row refused %r",
                                 self._mode)
        if self._ensure_web() is not None:
            self._sync_web(state)
            self._ensure_proxies()
            return
        n, total = len(self._frames), len(state["hours"]) - len(self._skip)
        if self._mode != "Forecast":
            self.stage.setText(
                f"{state['product']} (Analysis)\n\n"
                f"{'Analysis chart ready.' if self._frames else 'Loading analysis chart...'}\n\n"
                "This page shows the live SPC-style analysis data for the selected product.")
        else:
            self.stage.setText(
                f"{state['product']} — {state['model']}\n\n"
                f"{n} of {total} hours built.\n\n"
                "This page is a browser page (College of DuPage's forecast "
                "page) and needs QtWebEngine to show; ⚙ Rows brings the "
                "launcher rows back, and Generate still lands on the "
                "Preview tab.")

    # -- the page ----------------------------------------------------------
    def _make_view(self):
        """A view of this host's own — the launcher's factory with the
        browser's context menu OFF: Chromium's Reload / Back / View source
        over a page that is driven from Qt are dead entries, and a reload
        from the menu would put the page up without its state.

        THE LAUNCHER'S OWN MODULE, never `import frostbyte_gui`. The app
        runs as __main__, so that import loads a SECOND copy of the
        33,000-line module, and that copy's make_web_view builds a second
        QWebEngineProfile on the same on-disk store as the first. Two
        profiles on one store in one process is a browser that never
        settles: renderers by the dozen, a page that never answers, and
        Chromium's browser side on the main thread sending IPC at disk
        speed — 37 GB in nine minutes, three times on 2026-09-16, the
        machine down each time. The old host asked the owner for its view
        and never had the problem; this asks the owner's module (see
        _gui) and, failing that, the owner."""
        mod = _gui(self._owner)
        make = getattr(mod, "make_web_view", None)
        if callable(make):
            try:
                view, page = make(menu=False)
                view._fb_page = page      # hold it, or the pane goes blank
                return view
            except Exception:                                 # noqa: BLE001
                logger.exception("model page: the launcher's view factory failed")
        make = getattr(self._owner, "_mapwin_web_view", None)
        return make() if callable(make) else None

    def _ensure_web(self):
        """The browser pane, made the first time the page is on screen.
        Returns it, or None where QtWebEngine is missing — and the QLabel
        underneath keeps working, which is a degraded page rather than none."""
        if self.web is not None:
            return self.web
        if not self._shown:
            # NOT BEFORE THE PAGE IS ON SCREEN. The panel refreshes itself as
            # it is built, and a browser process started during construction
            # is one started for a window that may never be looked at.
            return None
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # AND NOT INSIDE A TEST. A QWebEngineProfile built partway through
            # a pytest session does not raise, it SIGABRTs — so nothing here
            # can degrade around it. payload() and apply_event() are what the
            # suite exercises; the page itself is proved under node
            # (test_model_page.py) and by an offscreen render outside pytest.
            return None
        try:
            web = self._make_view()
        except Exception:                                     # noqa: BLE001
            return None
        if web is None:
            return None
        web.setMinimumWidth(0)
        web.setMinimumHeight(240)
        web.setSizePolicy(QSizePolicy.Policy.Expanding,
                          QSizePolicy.Policy.Expanding)
        try:
            web.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        except Exception:                                     # noqa: BLE001
            pass
        # A page cannot be told anything until it has finished loading —
        # FB_SET does not exist before then — so the state is pushed again
        # from the load handler rather than fired into a page that is not up.
        sig = getattr(web, "loadFinished", None)
        if hasattr(sig, "connect"):
            sig.connect(self._web_loaded)
        # THE RENDERER CAN DIE. Every control is in that process now, and a
        # page that crashed would take every later push in silence — the
        # pane is bare theme background and nothing reloads it. So the
        # crash is heard, said, and the page is baked and loaded again.
        # (A QWebEnginePage signal, not the view's.)
        try:
            page = web.page()
            sig = getattr(page, "renderProcessTerminated", None)
        except Exception:                                     # noqa: BLE001
            page = sig = None
        if hasattr(sig, "connect"):
            sig.connect(self._page_crashed)
            # ...and ONLY here: the launcher's pages reload themselves after
            # a crash too, and two reloads of one dead page would each count
            # the other's load as a failure.
            if hasattr(page, "fb_reload_on_crash"):
                page.fb_reload_on_crash = False
        # HIDDEN UNTIL THE PAGE ANSWERS. The view used to go on screen the
        # moment it was made, which is a pane of bare theme background for
        # the seconds a first load takes (the bake, Chromium, a 7 MB first
        # frame) — Evan, on exactly that: "lol what is this". The stage
        # says "loading" in that gap instead, and the view is shown once
        # the load handler's probe hears FB_SET — the same order every
        # other product surface gets (made before its tab is looked at,
        # shown with a page already in it).
        web.setVisible(False)
        self._host.addWidget(web, 1)
        self.web = web
        self._say_on_stage(f"Loading the {self.PAGE_NAME}…")
        self._arm_watchdog()
        # The poll runs while the page is ON SCREEN (showEvent starts it,
        # hideEvent stops it). Made under the splash, the page is not, and a
        # 60 ms timer started here ran all session on the GUI thread for an
        # app that opens on Browse and may never visit Products.
        if self.isVisible():
            self._poll.start()
        return web

    LOAD_WATCHDOG_S = 20

    def _arm_watchdog(self):
        """Say so if the page has not answered in LOAD_WATCHDOG_S — a
        silent dark pane is the one thing this host must never be."""
        t = getattr(self, "_watchdog", None)
        if t is None:
            t = self._watchdog = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._load_overdue)
        t.start(int(self.LOAD_WATCHDOG_S * 1000))

    def _load_overdue(self):
        if self._web_ready or self.web is None or self._page_down:
            return
        # Not reloaded on its own: a slow first load that answers late is
        # still an answer. Showing this half again reloads it (showEvent),
        # which is the "try again" the sentence below offers.
        self._overdue = True
        logger.warning("model page: no answer from the page after %ss "
                       "(path=%s)", self.LOAD_WATCHDOG_S, self._page_path)
        self._say_on_stage(
            f"The {self.PAGE_NAME} has not answered in {self.LOAD_WATCHDOG_S} s — "
            "see the log. ⚙ Rows brings the launcher rows back; 🗺 and 📈 "
            "swap this half and try again.")

    def _scratch(self):
        """Where the page is written. Beside the frames it points at, under
        the preview scratch, so the three-day sweep takes both together."""
        d = os.path.join(_gui(self._owner).PREVIEW_ROOT, "_model_page")
        os.makedirs(d, exist_ok=True)
        return d

    def _sync_web(self, state):
        """Load the page once, then push into it.

        THE TEMPLATE IS LIVE. The page is baked from gui_web/model_page.html
        with the core inlined; template_sig() fingerprints all of it, and a
        page baked from an older template is reloaded rather than pushed
        into — pouring new state into old drawing code is how a field went
        missing for a whole session on the globe once. Otherwise every change
        is one FB_SET into the live page, and the page decides what moved.

        A bake that fails is said ONCE, on the stage, and not retried until
        the template changes — a failing bake on every refresh is a log
        filling up with the same traceback.

        A page that is DOWN (its renderer died, its load failed) is left
        alone here: every refresh used to bring it straight back, and where
        a renderer cannot start at all that was a reload loop at 250 a
        second. Only the retry clock reloads it (_page_went_down)."""
        import fb_model_web
        if self._page_down:
            return
        sig = fb_model_web.template_sig()
        if (self._page_path is None or sig != self._page_sig
                or not os.path.exists(self._page_path)):
            if self._page_failed == sig:
                return
            out = os.path.join(self._scratch(), self.PAGE_FILE)
            # Baked WITHOUT the status: this file is loaded again after a
            # crash, and a status in it would be flashed as news each time.
            # The load handler's first push carries one not yet said.
            path = fb_model_web.emit(out, dict(state, status="", status_seq=0))
            if not path:
                self._page_failed = sig
                self._say_on_stage(
                    f"The {self.PAGE_NAME} could not be built — see the log for "
                    "the reason. ⚙ Rows brings the launcher rows back.")
                return
            self._page_failed = None
            self._page_path, self._page_sig = path, sig
        elif not self._reload_wanted:
            self._push(state)
            return
        # A fresh bake, or a retry of the page already on disk: the file is
        # only rewritten when the template changed, not for every reload.
        self._reload_wanted = False
        self._web_ready = False
        self._last_push = None
        self._overdue = False
        self._say_on_stage(f"Loading the {self.PAGE_NAME}…")
        self._hide_web()
        self._arm_watchdog()
        self.web.setUrl(QUrl.fromLocalFile(os.path.abspath(self._page_path)))

    def _say_on_stage(self, text):
        """A sentence in place of the page — loading, a failed bake, a
        crash being reloaded — on the stand-in label the page replaces."""
        self.stage.setText(text)
        self.stage.setVisible(True)

    def _hide_web(self):
        """Take the view off screen until it has a page to show again."""
        if self.web is None:
            return
        try:
            self.web.setVisible(False)
        except Exception:                                     # noqa: BLE001
            pass

    def _push(self, state):
        import fb_model_web
        if not self._web_ready:
            return                      # the load handler pushes the newest
        blob = fb_model_web.state_json(state)
        if blob == self._last_push:
            return
        self._last_push = blob
        pushed = self._run_js("window.FB_SET && window.FB_SET(" + blob + ");")
        if pushed and state.get("status") and state.get("status_seq") == self._status_seq:
            # Said. A status is an EVENT, not state: kept, a page loaded
            # again after a crash or a re-bake was handed the hours-old
            # "Saved F006" as news and flashed it.
            self._status = ""

    def _say(self, text):
        """Put one sentence on the page's status line. Numbered, because the
        push is deduplicated and the page flashed only a CHANGED string: a
        second D on the same hour, or a second identical refusal, was the
        same text, so it was never shown and the reader saw "Saving F024…"
        and then nothing."""
        self._status = str(text or "")
        self._status_seq += 1

    def _web_loaded(self, ok=True):
        """A load finished. If it FAILED, the page is not there to push into:
        it is baked and loaded again on the retry clock. If it worked, the
        page is asked whether it answers to FB_SET before anything is sent —
        a page that loaded but is not this page (an old file, a blank
        document after a crash) takes a push in silence."""
        if not ok:
            self._page_went_down(f"The {self.PAGE_NAME} failed to load",
                                 "the page failed to load", rebake=True)
            return
        self._run_js("typeof window.FB_SET === 'function'", self._page_answered)

    def _page_answered(self, answer):
        if not answer:
            self._page_went_down(f"The page that loaded is not the {self.PAGE_NAME}",
                                 "the loaded page has no FB_SET", rebake=True)
            return
        self._web_ready = True
        self._up_since = time.time()
        self._last_push = None
        self._overdue = False
        self._gave_up = False
        t = getattr(self, "_watchdog", None)
        if t is not None:
            t.stop()
        self.stage.setVisible(False)
        try:
            self.web.setVisible(True)
        except Exception:                                     # noqa: BLE001
            pass
        try:
            state = self.payload()
            # The hour the page had, for a page that is coming back after a
            # re-bake or a crash: it lands where it was, not on F000.
            if self._hour is not None:
                state["view"] = {"hour": int(self._hour)}
            self._push(state)
        except Exception:                                     # noqa: BLE001
            logger.exception("model page: first push failed")
        self._ensure_proxies()
        self._focus_page()

    def _page_crashed(self, status=None, code=None):
        """The renderer went away. Say so, and bring the page back on the
        retry clock — with the hour the reader was on. The page file on disk
        is still good; only the process drawing it died."""
        self._page_went_down(
            f"The {self.PAGE_NAME} crashed",
            f"the render process ended ({status}, exit {code})")

    # A page that will not come up is retried on a CLOCK, never at once. The
    # reload used to follow the crash in the same turn of the event loop, and
    # where a renderer cannot start at all (a sandbox that refuses user
    # namespaces, a dead zygote, a logout reaching the renderers first) each
    # reload failed as fast as it was made: about 250 a second, a rebaked
    # page and a log line each time, on the GUI thread, for the whole
    # session. Three reloads, spaced out; a fourth failure inside the window
    # stops, and says so, until the page is shown again.
    RELOAD_BACKOFF_S = (2, 10, 60)
    RELOAD_WINDOW_S = 300
    # ...but a page that came up, answered, and stayed up this long before it
    # went down again is a page that WORKS (an OOM kill on a busy machine),
    # and its count starts afresh -- otherwise three recoveries inside the
    # window would stop the fourth for the rest of the session.
    PAGE_STABLE_S = 60

    def _page_went_down(self, sentence, why, rebake=False):
        """Book one failure of the page to come up, take it off screen, and
        schedule its reload. `sentence` is what the stage says; `why` is what
        the log says. More bad news about a page already waiting on its
        reload (a crash, and then the same load failing) is said, not
        counted."""
        if self._web_ready and time.time() - self._up_since >= self.PAGE_STABLE_S:
            self._downs = []
        self._web_ready = False
        self._last_push = None
        self._hide_web()
        t = getattr(self, "_watchdog", None)
        if t is not None:
            t.stop()
        if rebake:
            self._page_path = None
        now = time.time()
        if self._gave_up:
            return
        if self._page_down:
            wait = max(1, int(round(self._retry_at - now)))
            self._say_on_stage(f"{sentence} — reloading in {wait} s…")
            return
        self._page_down = True
        self._downs = [at for at in self._downs
                       if now - at < self.RELOAD_WINDOW_S] + [now]
        n = len(self._downs)
        timer = getattr(self, "_reload_timer", None)
        if n > len(self.RELOAD_BACKOFF_S):
            self._gave_up = True
            if timer is not None:
                timer.stop()
            logger.warning("model page: %s — %d failures in %d min; not "
                           "reloading again until the page is shown again",
                           why, n, self.RELOAD_WINDOW_S // 60)
            self._say_on_stage(
                f"The {self.PAGE_NAME} keeps failing to come up — see the log. "
                "⚙ Rows brings the launcher rows back; 🗺 and 📈 swap this "
                "half and try again.")
            return
        delay = self.RELOAD_BACKOFF_S[n - 1]
        logger.warning("model page: %s — reloading in %d s", why, delay)
        self._say_on_stage(f"{sentence} — reloading in {delay} s…")
        self._retry_at = now + delay
        if timer is None:
            timer = self._reload_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._reload_page)
        timer.start(int(delay * 1000))

    def _reload_page(self):
        """The retry clock ran out: load the page again."""
        if self.web is None or self._gave_up or not self._page_down:
            return
        self._page_down = False
        self._reload_wanted = True
        try:
            self.refresh(now=True)
        except RuntimeError:
            pass                       # the window went away under the timer

    def retry(self):
        """Load a page that would not come up NOW, with its attempts counted
        afresh — what showing this half again does after the page gave up or
        never answered."""
        if self.web is None:
            return
        timer = getattr(self, "_reload_timer", None)
        if timer is not None:
            timer.stop()
        self._downs = []
        self._gave_up = False
        self._overdue = False
        self._page_down = False
        self._reload_wanted = True
        self.refresh(now=True)

    def _focus_page(self):
        """The page owns the keys (Space, arrows, +/-), and a QWebEngineView
        gets them only while it has focus — which nothing gives it on its
        own after a click on the Qt chrome around it."""
        web = self.web
        if web is None or not self.isVisible():
            return
        try:
            web.setFocus(Qt.FocusReason.OtherFocusReason)
        except Exception:                                     # noqa: BLE001
            pass

    def _run_js(self, js, cb=None):
        if self.web is None:
            return False
        try:
            page = self.web.page()
            if cb is not None:
                page.runJavaScript(js, cb)
            else:
                page.runJavaScript(js)
        except Exception:                                     # noqa: BLE001
            return False
        return True

    # -- the page's picks -------------------------------------------------
    def _poll_events(self):
        """Drain the page's queue. Skipped while the page is off screen: the
        region map is showing, or the tab is not — nothing to pick."""
        if self.web is None or not self.isVisible() or not self._web_ready:
            return
        self._run_js("window.FB_TAKE_EVENTS ? window.FB_TAKE_EVENTS() : null",
                     self._got_events)

    def _got_events(self, blob):
        if not blob:
            return
        try:
            events = json.loads(blob) if isinstance(blob, str) else blob
        except (TypeError, ValueError):
            return
        if not isinstance(events, list):
            return
        for ev in events:
            if isinstance(ev, dict):
                try:
                    self.apply_event(ev)
                except Exception:                             # noqa: BLE001
                    logger.exception("model page: event %r failed", ev)

    def apply_event(self, ev):
        """One pick from the page, landed on the card. The table below IS
        the page's contract; every branch ends in the same call the old Qt
        control made, so the card, the rota and the page can never describe
        three different charts. Unknown kinds are ignored, not errors: an
        older page on disk may speak a word this host has dropped."""
        kind = str(ev.get("kind") or "")
        owner = self._owner
        if kind == "mode":
            self._pick_mode(str(ev.get("value") or "Forecast"))
        elif kind == "region":
            self._pick_region(str(ev.get("value") or ""))
        elif kind == "sector":
            self._pick_sector(ev.get("value"))
        elif kind == "model":
            self._pick_model(str(ev.get("value") or ""))
        elif kind == "runs_open":
            self._load_runs(force=bool(ev.get("force")))
        elif kind == "run":
            self._pick_run(str(ev.get("value") or ""))
        elif kind == "param":
            self._pick_param(str(ev.get("group") or ""), str(ev.get("label") or ""))
        elif kind == "step":
            self._pick_step(str(ev.get("value") or ""))
        elif kind == "window":
            self._pick_window(ev.get("lo"), ev.get("hi"))
        elif kind == "hour":
            try:
                h = int(ev.get("value"))
            except (TypeError, ValueError):
                return
            if h in self._frames:
                self._hour = h
        elif kind == "build":
            self._build_fan()
        elif kind == "generate":
            self._generate(str(ev.get("what") or ""), ev.get("hour"),
                           lo=ev.get("lo"), hi=ev.get("hi"),
                           step=ev.get("step"), fps=ev.get("fps"),
                           look=ev.get("look"))
        elif kind == "save":
            self._save_hour(ev.get("hour"))
        elif kind == "fan":
            sw = getattr(owner, "fan_prebuild", None)
            if sw is not None:
                sw.setChecked(bool(ev.get("value")))
                self.refresh()
        elif kind == "fronts":
            sw = getattr(owner, "fcst_fronts", None)
            if sw is not None:
                sw.setChecked(bool(ev.get("value")))
                self._aim()
                self.refresh()
        elif kind == "map":
            fn = getattr(owner, "_show_model_browser", None)
            if callable(fn):
                fn(False)

    # -- acting -----------------------------------------------------------
    def _aim(self, force=False):
        """Tell the rota that what is on screen just changed. A click is not
        a picker burst — it does not wait out the settle, and it outranks a
        piece still rendering for the product you just left.

        FORECAST SIDE ONLY. The region and product controls are shared by
        both sides, and a region picked on Analysis used to aim the forecast
        fan as well -- which then built past the budget, unseen, over the
        chart that was on screen (2026-09-21)."""
        if self._mode != "Forecast":
            return
        fn = getattr(self._owner, "_fan_aim", None)
        if callable(fn):
            try:
                fn(force=force)
            except TypeError:
                fn()

    def _pick_mode(self, name):
        """Analysis | Forecast. The side LEFT stops rendering (Evan,
        2026-09-21: "if i click off something then it needs to stop loading
        that"): its build in flight is killed, not booked as a failure, and
        a fan left behind is no longer aimed (the owner's _fan_unaim /
        _ana_unaim)."""
        self._mode = "Analysis" if name == "Analysis" else "Forecast"
        owner = self._owner
        if self._mode == "Analysis":
            drop = getattr(owner, "_fan_unaim", None)
            if callable(drop):
                drop()
            self._auto_generate_analysis()
        else:
            # Aim first, so the analysis walk the kill below re-ticks finds a
            # forecast click in flight and waits behind it.
            self._aim()
            drop = getattr(owner, "_ana_unaim", None)
            if callable(drop):
                drop()
        self.refresh()

    def _pick_region(self, label):
        """The region moved. Both rows underneath follow it, because which row
        Generate runs is decided by this one control now."""
        if not self._move_region(label):
            return
        self._aim()
        if self._mode == "Analysis":
            self._auto_generate_analysis()
        self.refresh()

    def _move_region(self, label):
        """The card's half of a region move, without the rota or a repaint:
        False for a label this page does not offer."""
        if label not in dict(self._regions()):
            return False
        self._region_label = label
        _key, _code, fcst = self._region_spec()
        cb = getattr(self._owner, "fcst_region", None)
        if cb is not None and cb.currentText() != fcst:
            cb.setCurrentText(fcst)
        # (A polar region picked whole used to need pinning back to POLAR
        # here, because the domain combo could be left on a sector. The
        # polar sectors were deleted on 2026-09-20 and those combos are
        # gone -- a pole is the round chart and nothing else.)
        self._runs_for = None        # the card resets its cycle list per region
        return True

    def show_analysis(self, label, status=""):
        """Put the page on `label`'s ANALYSIS side from the Qt side.

        Browse's 🗺 Chart in Products arms that region's analysis row, which
        sits in the launcher column this page hides, and tells the reader to
        press Generate. The Generate on screen is this page's, and it runs
        whichever row the page stands on: left on its Forecast side, that was
        the forecast card, which spent a render on a product nobody armed. On
        the Analysis side of the same region it runs the armed row.

        NOT A PICK, so the rota is not re-aimed. _aim spends the settle and
        kills a piece in flight, which is right for a click on a forecast and
        wrong for a handoff that asked for no forecast at all; the card still
        follows the region (the page has one region control for both sides),
        and the rota comes to it on its own schedule. `status` is flashed on
        the page, since the sentence Browse put on its own status line is on
        a view that is no longer in front. False for a region the page does
        not offer."""
        if not self._move_region(label):
            return False
        self._mode = "Analysis"
        if status:
            self._say(status)
        # The ANALYSIS rota is aimed, though: the chart that was handed over
        # is the one to render, and it appears here without a Generate.
        self._auto_generate_analysis()
        self.refresh()
        return True

    def _pick_sector(self, value):
        cb, _caption = self._sector_combo()
        if cb is None or value is None:
            return
        cb.setCurrentText(str(value))
        if self._mode == "Analysis":
            # the analysis row's own combo: no fan changed, so the fan rota
            # is not re-aimed (that kills a piece in flight)
            self._auto_generate_analysis()
        else:
            self._aim()
        self.refresh()

    def _generate(self, what="", hour=None, lo=None, hi=None, step=None,
                  fps=None, look=None):
        """ONE Generate, running whichever row this page is standing on —
        and saying what it makes. The card's hidden Output radio used to
        decide still-or-loop behind the page's back; the page's two buttons
        set it: this hour as a chart, or the window as a loop with an MP4.

        A loop comes with the reader's own pick of frames — first, last,
        every Nth, and the frame rate (`lo`/`hi` count in the page's unit).
        Those go to the launcher's run_fan_loop, which makes that one recipe
        WITHOUT moving the card's window: the fan on the page stays the fan
        on the page, and the rota goes on filling it."""
        owner = self._owner
        if self._mode != "Forecast" and callable(getattr(owner, "_ana_aim", None)):
            # The Analysis side's Generate renders the chart again NOW and it
            # lands HERE — the page is where analysis charts are read; 💾 is
            # what files one in the output tree.
            self._auto_generate_analysis(force=True)
            self.refresh()
            return
        _g, _t, run = self._row()
        if not callable(run):
            return
        if self._mode == "Forecast":
            still = getattr(owner, "fcst_still", None)
            anim = getattr(owner, "fcst_anim", None)
            if what == "fan" and (lo is not None or hi is not None
                                  or step is not None or fps is not None):
                loop = getattr(owner, "run_fan_loop", None)
                if callable(loop):
                    if anim is not None:
                        anim.setChecked(True)   # the card says what it made
                    if look:
                        loop(lo=lo, hi=hi, step=step, fps=fps, look=look)
                    else:
                        loop(lo=lo, hi=hi, step=step, fps=fps)
                    return
            if what == "still":
                minutes = self._unit() == "min"
                if not minutes and still is not None:
                    # the card says what was made, whichever road makes it
                    still.setChecked(True)
                    try:
                        h = int(hour if hour is not None else self._hour)
                        fhr = getattr(owner, "fcst_fhr", None)
                        if fhr is not None:
                            fhr.setText(str(h))
                    except (TypeError, ValueError):
                        pass
                # The FAN'S OWN command for that one frame, as 💾 Save's is,
                # pinned to the cycle the page is showing. A quarter-hour
                # frame has no other road (the card's F-hr box counts hours).
                # An hour does, but the card's is Latest: "Generate F255 as a
                # file" off the 00Z on screen drew the 06Z that had posted
                # since (Evan, 2026-09-24).
                if self._still_of_page(hour, any_run=minutes) or minutes:
                    return
            elif what == "fan" and anim is not None:
                anim.setChecked(True)
        run()

    def _still_of_page(self, hour, any_run=False):
        """Render ONE frame of the fan on the page, as the fan's own command
        pinned to the cycle its frames came out of; True when it was started.
        Unless `any_run`, only a fan that names its cycle is taken this road
        -- one that does not is no different from the card's own still."""
        owner = self._owner
        spec, _why = self._spec()
        shown = ((self._fan(spec) or {}).get("run") or "") if spec else ""
        if not spec or not (shown or any_run):
            return False
        mk = getattr(owner, "_still_of_fan", None) or _still_argv
        spawn = getattr(owner, "_spawn_job", None)
        try:
            h = int(hour if hour is not None else self._hour)
            cmd = mk(spec, h, shown)
        except Exception:                                 # noqa: BLE001
            cmd = None
        if not (cmd and callable(spawn)):
            return False
        spawn(cmd, output_image_name="DYNAMIC_CONUS")
        return True

    def _load_runs(self, force=False):
        """Ask the launcher to list this model's cycles — when the list has
        nothing but 'Latest' in it (once per model), or when the page's ↻
        asks outright. The owner does the work off the UI thread and fills
        its own combo; this page mirrors that combo when it lands. It does
        NOT pin the newest cycle the way the card's own ⟳ does: the page is
        asking to SEE the cycles, and a pin would change the recipe under
        the fan on screen."""
        owner = self._owner
        cb = getattr(owner, "fcst_run", None)
        if cb is None or not cb.isEnabled():
            return
        model = owner.fcst_model.currentText()
        if not force and (cb.count() > 1 or self._runs_for == model):
            return
        self._runs_for = model
        fn = getattr(owner, "on_refresh_runs", None)
        if not callable(fn):
            return
        # QUIET: a failed listing is said in the run panel, not in a modal
        # dialog over whatever the reader is doing (an older launcher's
        # on_refresh_runs takes no such word, and is asked without it).
        import inspect
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        kw = {"select_newest": False}
        if "quiet" in params:
            kw["quiet"] = True
        fn(**kw)

    def _pick_run(self, text):
        """A cycle picked here is a cycle pinned on the card — and a different
        recipe, so the rota re-aims at it rather than going on filling the run
        you just left."""
        cb = getattr(self._owner, "fcst_run", None)
        if cb is None or not text or cb.currentText() == text:
            return
        i = cb.findText(text)
        if i < 0:
            return
        cb.setCurrentIndex(i)
        self._aim()
        self.refresh()

    def _pick_model(self, name):
        cb = getattr(self._owner, "fcst_model", None)
        if cb is not None and cb.isEnabled():
            to = self._ens_switch(name)
            if to:
                group_cb, type_cb, _run = self._row()
                if name in ENS_OWN and group_cb is not None and type_cb is not None:
                    self._before_ens = (group_cb.currentText(), type_cb.currentText())
                try:
                    if group_cb is not None:
                        group_cb.setCurrentText(to[0])
                    if type_cb is not None:
                        type_cb.setCurrentText(to[1])
                except Exception:                             # noqa: BLE001
                    pass
            cb.setCurrentText(name)
        self._runs_for = None        # a different model, a different cycle list
        self._aim()
        self.refresh()

    def _pick_param(self, group, label):
        """Picking here IS picking on the row underneath — that is what makes
        this the only place a product is chosen rather than a second one.
        The group moves first and the product after (the grouped picker
        refills the product combo when the group changes); the page never
        sees the half-way state because refresh() coalesces."""
        group_cb, type_cb, _run = self._row()
        try:
            if group_cb is not None and group:
                group_cb.setCurrentText(group)
            if type_cb is not None and label:
                type_cb.setCurrentText(label)
        except Exception:                                     # noqa: BLE001
            pass
        self._aim()
        if self._mode == "Analysis":
            self._auto_generate_analysis()
        self.refresh()

    def _pick_step(self, value):
        cb = getattr(self._owner, "fcst_step", None)
        if cb is None or value not in STEPS:
            return
        cb.setCurrentText(value)
        self._aim()
        self.refresh()

    def _pick_window(self, lo, hi):
        """The hour window is the card's range slider; the page's settings
        hand it two numbers and the slider's own setter clamps and re-hints
        — snapping to the step the card is on (the page sends its step
        first), not to the 6 the slider was built with."""
        rng = getattr(self._owner, "fcst_rng", None)
        setter = getattr(rng, "set_handles", None)
        if not callable(setter):
            return
        step_cb = getattr(self._owner, "fcst_step", None)
        try:
            step = int(step_cb.currentText()) if step_cb is not None else None
        except (TypeError, ValueError):
            step = None
        try:
            if step:
                setter(int(lo), int(hi), step=step)
            else:
                setter(int(lo), int(hi))
        except (TypeError, ValueError):
            return
        self._aim()
        self.refresh()

    def _save_hour(self, hour):
        """💾 on the page: keep the hour on screen in the output tree — the
        full-resolution frame, not the proxy the page is drawing."""
        try:
            h = int(hour)
        except (TypeError, ValueError):
            h = self._hour
        path = self._frames.get(h)
        if path and self._save_full_size(h, path):
            return
        if self._mode != "Forecast":
            # An analysis chart is a file of its own in the scratch, not a
            # frame of a loop: it is kept at its matching place in the output
            # tree under its own name, with whatever the run wrote beside it.
            keep = getattr(self._owner, "_keep_preview", None)
            if not path or not callable(keep):
                self._say("⚠ Nothing on screen to save.")
                self.refresh()
                return
            try:
                dest = keep(path)
                self._say(f"💾 Saved · {os.path.dirname(dest)}")
                # Docked on Preview like the other two saves: a chart that
                # is not drawn for the pane (the polar disc, the OCONUS
                # adapters) is copied, not re-rendered, and the copy used to
                # land in the tree without ever showing up there.
                if dest and os.path.exists(dest):
                    pop = getattr(self._owner, "_open_product_popup", None)
                    if callable(pop):
                        pop([dest], "Analysis chart")
            except Exception as e:                            # noqa: BLE001
                self._say(f"⚠ Could not save the chart — {e}")
            self.refresh()
            return
        keep = getattr(self._owner, "_keep_anim_frame", None)
        if not path or not callable(keep):
            self._say("⚠ Nothing on screen to save.")
            self.refresh()
            return
        try:
            dest = keep(path, self._label(h).replace(":", "h").lstrip("+"))
            self._say(f"💾 Saved {self._label(h)} · {os.path.dirname(dest)}")
            if dest and os.path.exists(dest):
                pop = getattr(self._owner, "_open_product_popup", None)
                if callable(pop):
                    pop([dest], f"Model Frame ({self._label(h)})")
        except Exception as e:                                # noqa: BLE001
            self._say(f"⚠ Could not save {self._label(h)} — {e}")
        self.refresh()

    def _save_full_size(self, h, path):
        """A frame DRAWN FOR THE PANE is not the thing to keep (fb_pane: about
        2000 px across, its type enlarged to be read at 630 px of height). The
        hour is rendered again as the full-size product, into the output tree,
        and the page says so while that takes its fifteen seconds. True when
        this took the save; False for a frame that IS a product -- one made
        before the pane look, or by an engine that does not draw it -- which
        is copied the way it always was.

        The Forecast still is the FAN'S OWN command for one hour, pinned to
        the cycle the frame on screen came out of: what is saved has to be
        what was being looked at, and 'Latest' may have moved since."""
        import fb_model_web
        owner = self._owner
        full = getattr(owner, "_save_full", None)
        if fb_model_web.look(path) != "pane" or not callable(full):
            return False
        forecast = self._mode == "Forecast"
        what = self._label(h) if forecast else "the chart"
        cmd = None
        try:
            if forecast:
                spec, _why = self._spec()
                still = getattr(owner, "_still_of_fan", None)
                if spec and callable(still):
                    run = (self._fan(spec) or {}).get("run") or ""
                    cmd = still(spec, h, run)
            else:
                ana = getattr(owner, "_ana_spec", None)
                cmd = (ana() or {}).get("command") if callable(ana) else None
        except Exception:                                 # noqa: BLE001
            logger.exception("model page: no full-size command for %s", what)
        if not cmd:
            return False

        t0 = time.time()

        def clock():
            # The sentence keeps time while the lane is silent on a
            # download. It used to promise "about 15 s" and then sit there
            # for three minutes (a surface analysis behind two slow feeds,
            # 2026-10-01); a number that is wrong is worse than a clock.
            secs = int(time.time() - t0)
            self._say(f"💾 Rendering {what} at full size to save it… "
                      f"{secs // 60}:{secs % 60:02d}")
            self.refresh()

        def done(dest, why):
            timer = getattr(self, "_save_clock", None)
            if timer is not None:
                timer.stop()
                self._save_clock = None
            secs = int(time.time() - t0)
            took = f"{secs // 60}:{secs % 60:02d}"
            if dest:
                self._say(f"💾 Saved {what} at full size in {took} · "
                          f"{os.path.dirname(dest)}")
                pop = getattr(owner, "_open_product_popup", None)
                if callable(pop):
                    pop([dest], f"Model Frame ({what})" if forecast
                        else "Analysis chart")
            else:
                self._say(f"⚠ Could not save {what} — {why} (after {took}).")
            self.refresh()

        if full(cmd, done):
            self._say(f"💾 Rendering {what} at full size to save it…")
            timer = self._save_clock = QTimer(self)
            timer.setInterval(5000)
            timer.timeout.connect(clock)
            timer.start()
        else:
            self._say("💾 Still rendering the last save — one at a time.")
        self.refresh()
        return True

    def _build_fan(self):
        """Ask the rota for the NEXT PIECE of this fan now, through the
        rota's own chunker and gates — never a job of the page's own. The
        first cut handed _fan_build the whole window, which at a 1-hour step
        is 385 charts landing all at once hours later: the dark-grid failure
        the pieces exist to end. Pressing this while the same fan is already
        building is a sentence, not a second render.

        ONE PRESS IS THE WHOLE FAN. The press PLEDGES this fan to the rota
        (_fan_pledged, read by _fan_tick): every following piece starts as
        the click this one was — not asked of the lane budget, not stopped by
        Auto-update being off — until the fan is whole. It used to cover one
        piece; the next went back to the budget as a background tick, which
        on a busy machine is refused for minutes, so a 129-hour GFS fan took
        a press per twelve hours. Evan, 2026-09-18: "should only have to be
        pressed once. i have to press it like 6 times"."""
        owner = self._owner
        spec, why = self._spec()
        if spec is None:
            # A press that could not become a build. Journalled as well as
            # said, because "I pressed Build and nothing happened" is the
            # report this refusal exists to answer (fb_errlog).
            try:
                import fb_errlog
                fb_errlog.record("charts: ↻ Build",
                                 why or "nothing to build", level="REFUSED")
            except Exception:                             # noqa: BLE001
                pass
            self._say(f"⚠ {why}" if why else "⚠ Nothing to build.")
            self.refresh()
            return
        cap = getattr(_gui(self._owner), "FAN_MAX_FRAMES", 200)
        if int(spec.get("frames") or 0) <= cap:
            pledged = getattr(owner, "_fan_pledged", None)
            if pledged is None:
                pledged = owner._fan_pledged = set()
            pledged.add(spec["key"])
        busy = getattr(owner, "_fan_spec", None)
        if getattr(owner, "_fan_proc", None) is not None:
            if busy and busy.get("key") == spec["key"]:
                self._say("already building — the squares light up "
                          "as the hours land")
                self.refresh()
                return
            # A piece of some OTHER product is rendering. Pressing ↻ Build is
            # asking for THIS one, so drop what was rendering before and start
            # this product immediately.
            self._aim(force=True)
            self._say("starting on this product…")
            self.refresh()
            return
        if int(spec.get("frames") or 0) > cap:
            self._say(f"⚠ {spec.get('frames')} charts is over the {cap} the "
                      f"rota will take — narrow the window in ⚙.")
            self.refresh()
            return
        if getattr(owner, "_runners", None):
            self._say("⚠ Your own run is in flight; the rota waits for it.")
            self.refresh()
            return
        # NOT put to the lane budget: ↻ Build is a person's press, and the
        # budget is for rotas that will ask again (fb_limits). This used to
        # answer "every background lane is busy — try again shortly", which
        # on a three-slot machine is true for minutes after every launch.
        build = getattr(owner, "_fan_build", None)
        chunk = getattr(owner, "_fan_next_piece", None)
        if not callable(build):
            return
        piece = chunk(spec) if callable(chunk) else spec
        if piece is None:
            self._say("Every hour of this fan is built.")
            self.refresh()
            return
        # The aim comes first — it spends the settle — and with Pre-build on
        # it STARTS this piece itself, through the rota's own tick. Asking
        # for it again after that was a second identical render beside the
        # first; only a rota that declined (Pre-build off, a cooldown) needs
        # the explicit build.
        self._aim()
        if getattr(owner, "_fan_proc", None) is None:
            build(piece)
        # Auto-update on or off, the rest follow: the pledge above carries
        # every later piece through the tick as this press.
        self._say(f"building {piece.get('frames', '?')} hours in the "
                  f"background — the rest follow piece by piece…")
        self.refresh()

    # -- the proxies --------------------------------------------------------
    def _ensure_proxies(self):
        """Make the light frames the page draws, one lane at a time, for the
        built hours that lack one — oldest first, since that is where a run
        is read from. Only while the page is on screen (no lane for a page
        nobody is looking at, and none at boot: the page made and answering
        under the splash is not on screen, and showEvent asks again), inside
        the cross-lane budget, never in a test process, and a batch that
        failed is tried once more after a pause and then left to draw as
        PNGs."""
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        if self.web is None or self._proxy_proc is not None:
            return
        if not self.isVisible():
            return
        if time.time() < self._proxy_hold_until:
            return
        import fb_model_web
        want = [p for h, p in sorted(self._frames.items())
                if not fb_model_web.has_proxy(p) and p not in self._proxy_asked]
        if not want:
            return
        try:
            from PyQt6.QtCore import QProcess
            import fb_limits
            if not fb_limits.may_start_lane():
                self._proxy_hold_until = time.time() + PROXY_RETRY_S
                return
        except Exception:                                     # noqa: BLE001
            return
        want = want[:PROXY_BATCH]
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._proxy_proc = proc
        self._proxy_batch = list(want)
        self._proxy_asked.update(want)
        proc.finished.connect(lambda code, _st, p=proc: self._proxies_done(code, p))
        # A lane that cannot START (a missing interpreter, a refused fork)
        # emits errorOccurred and never `finished`, and _proxy_proc stayed set
        # on it — so no proxy lane ever ran again that session.
        proc.errorOccurred.connect(lambda err, p=proc: self._proxy_error(err, p))
        fb_limits.start_lane(proc, sys.executable,
                             [os.path.abspath(fb_model_web.__file__), "--proxy"]
                             + want)

    def _proxy_error(self, err, proc=None):
        """Only FailedToStart is this handler's: every other error (a crash,
        a kill) is followed by `finished`, which books it."""
        from PyQt6.QtCore import QProcess
        if err == QProcess.ProcessError.FailedToStart:
            self._proxies_done(-1, proc)

    def _proxies_done(self, code, finished=None):
        """A proxy lane ended. `finished` is the process that did; a finish
        from a lane that is no longer this host's (booked already) is
        ignored rather than clearing the one after it."""
        if finished is not None and finished is not self._proxy_proc:
            return
        proc, self._proxy_proc = self._proxy_proc, None
        batch, self._proxy_batch = list(self._proxy_batch), []
        if proc is not None:
            try:
                proc.deleteLater()
            except RuntimeError:
                pass
        if code != 0:
            import fb_model_web
            # Once more, after a pause; a path that fails twice stays a PNG.
            # The lane exits nonzero when ANY frame is still without a proxy
            # (fb_model_web.main), and the ones that did get one are skipped
            # here, so a partly failed batch retries exactly its failures.
            for p in batch:
                if fb_model_web.has_proxy(p):
                    continue
                if p in self._proxy_failed:
                    continue
                self._proxy_failed.add(p)
                self._proxy_asked.discard(p)
            self._proxy_hold_until = time.time() + PROXY_RETRY_S
            logger.warning("model page: proxy lane exited %s for %d frames",
                           code, len(batch))
        # The URLs the page draws changed (PNG -> proxy), and there may be
        # more frames waiting behind these. A lane finishing while the
        # window is coming down reads pickers that are already gone; that
        # is the app-teardown race every lane here tolerates, not an error.
        try:
            self.refresh()
        except RuntimeError:
            pass

    # -- the splash ---------------------------------------------------------
    def prewarm(self):
        """Bake and load the page UNDER THE SPLASH, so the first look at
        Products is the page and not "Loading the model page…". Evan: "the
        splash screen should have this loaded. that's the point in the
        splash screen." Same rule as the globes: made and loaded while the
        window is laid out but not yet on the desktop, and the view goes on
        screen only once the page has answered (see _ensure_web). The
        launcher waits on page_ready() with a short leash, like the globe
        landing — a page that has not answered in a few seconds finishes
        behind the open window."""
        self._shown = True
        self.refresh(now=True)

    def page_ready(self):
        """Has the page loaded and answered? The splash's predicate. True
        as well where there is no view to wait for — no QtWebEngine, or a
        test process — because a page that cannot be made is not a reason
        to hold the splash shut."""
        return bool(self._web_ready) or self.web is None

    # -- Qt plumbing ----------------------------------------------------------
    def showEvent(self, ev):
        """First sight of the page is when its browser pane is worth making.
        Same gate fb_mapwin puts on the globe, and the refresh here is what
        turns the placeholder QLabel into the real page."""
        super().showEvent(ev)
        first = not self._shown
        self._shown = True
        if first:
            self.refresh()
        if self.web is not None:
            if not first and (self._gave_up or self._overdue):
                # The page stopped trying, or never answered, and the stage
                # told the reader to swap this half back to try again: this
                # is that.
                self.retry()
            self._poll.start()
            self._ensure_proxies()
            QTimer.singleShot(0, self._focus_page)

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self._poll.stop()

    def resizeEvent(self, ev):
        """Refit the picture when the pane changes size — or, when the reader
        has zoomed or panned, keep that view centered at the new size (the
        page's refit). The page listens for its own resize; a MAXIMIZE
        arrives as one jump the page's observer can miss, so the widget says
        so too. Debounced: a window drag is a hundred resize events and each
        one would be a round trip."""
        super().resizeEvent(ev)
        if self.web is None:
            return
        t = getattr(self, "_refit_timer", None)
        if t is None:
            t = self._refit_timer = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(lambda: self._run_js("window.FB_FIT && FB_FIT();"))
        t.start(120)


def _gui(owner=None):
    """The LAUNCHER'S module — the one that is actually running.

    Never `import frostbyte_gui` from here. The app runs as __main__, so
    `frostbyte_gui` is not in sys.modules and the import executes a second
    copy of the whole launcher module — its own globals, its own
    QWebEngineProfile on the same store (see _make_view for what that did).
    The module that built the owner is the launcher; a stub owner in a
    test comes from a module without PREVIEW_ROOT, and only then is the
    real module looked up — from sys.modules if the test imported it,
    imported otherwise (a test process is not the app)."""
    import sys
    if owner is not None:
        mod = sys.modules.get(type(owner).__module__)
        if mod is not None and hasattr(mod, "PREVIEW_ROOT"):
            return mod
    mod = sys.modules.get("frostbyte_gui")
    if mod is not None:
        return mod
    import frostbyte_gui
    return frostbyte_gui

"""Specialty Plots › Tropical › Tropical Models — the hurricane models, browsed.

The 📈 Charts page (gui_web/model_page.html, hosted by fb_codmodels) over the
public hurricane models: HAFS-A / HAFS-B (and the legacy HWRF / HMON), storm
nest or parent domain, ten products, F000-F126. Evan, 2026-09-18, circling the
rail's Meso Model block: "this section here should be a subtab 'Tropical
Models' within the tropical tab and displayed like the forecast models under
the mesoanalysis tab where the products already exist instead of making them
on demand (although I'd say keep the on demand part too, just minimalize the
significance of it)".

So this is the SAME web page with its furniture renamed (state.labels: the
"region" is a storm, the "sector" is the domain), and:

  * a ROTA of its own (tick / _build / _read / _done below, bookkeeping in
    fb_tm_rota) that renders the storm on the page in the background -- the
    product on screen first, then the rest of that storm-and-model's catalog
    -- through meso_wpac.py's `fan` verb, hour by hour into the preview
    scratch. Freshness is on disk (PREVIEW_ROOT/_trop_models.json), so a
    relaunch does not restart the queue.
  * ON DEMAND, kept and small: the page's two Generate buttons at the foot of
    the sidebar run the launcher's own on_run_meso (a file or a loop + MP4 on
    the Preview tab), exactly what the rail row's Generate did.

The launcher's meso_* widgets are still the state -- the storm entry is one
of the rows "Pick active storm" aims, and on_run_meso reads them -- but they
live in a hidden holder now instead of the rail. The run pin and the step are
this host's: a pinned cycle is stale by tomorrow and is not worth persisting.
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
import logging
import os
import re
import sys
import threading
import time

from PyQt6.QtCore import QProcess, QTimer, pyqtSignal

import fb_tm_rota
from fb_codmodels import ModelBrowser, _gui

logger = logging.getLogger(__name__)

LANE_ENV = {"FB_LITE": "1"}   # every pre-built frame wears the in-app look
SETTLE_S = 20              # pickers move in bursts; build what is still there
BUILD_DEADLINE_S = 15 * 60
# meso_wpac.EXIT_NOTHING: NOMADS answered, and no run of this model is posted
# for this storm (HAFS-B never ran on invest EP91). Not a failure: the rota
# still waits out its cooldown before asking again, but says so at INFO and
# the page says it plainly. Pinned against the script by test_tropmodels_host.
NO_RUN_EXIT = 10


class TropicalModelBrowser(ModelBrowser):
    PAGE_FILE = "tropical_models.html"
    PAGE_NAME = "Tropical Models page"
    sig_cycles = pyqtSignal(str, object, str)      # (storm|model, [stamps], error)

    def __init__(self, owner, parent=None):
        super().__init__(owner, parent)
        self._mode = "Forecast"
        self._step = "6"
        self._pin = ""               # a pinned cycle stamp, "" = Latest
        self._cycles = {}            # "SID|model" -> [stamps] NOMADS lists
        self._cycles_loading = ""
        self._cycles_error = ""
        self._run_shown = ""
        # the lane
        self._proc = None
        self._job = None
        self._buf = ""
        self._fails = {}
        self._no_run = set()       # keys whose last ask found no run posted
        self._pledged = set()            # keys a ↻ Build press promised whole
        self._seen = (None, 0.0)
        self.stage.setText("Pick a storm, a model and a product.")
        self.sig_cycles.connect(self._cycles_ready)

    # -- reading the launcher's widgets -----------------------------------
    def _w(self, name):
        return getattr(self._owner, name, None)

    def _storm(self):
        w = self._w("meso_storm")
        raw = w.text() if w is not None else ""
        norm = getattr(self._owner, "_normalize_storm_id", None)
        if callable(norm):
            try:
                return norm(raw)[0] or ""
            except Exception:                                 # noqa: BLE001
                return ""
        return re.sub(r"[^A-Za-z0-9]", "", raw).upper()

    def _live(self):
        """[(sid, name)] -- the tab's own worldwide list (fb_trop_auto's)."""
        out = []
        for s in getattr(self._owner, "_trop_auto_storms", None) or []:
            try:
                out.append((str(s[0]).upper(), str(s[1] or "")))
            except (IndexError, TypeError):
                continue
        return out

    @staticmethod
    def _storm_label(sid, name):
        return f"{name} ({sid})" if name and name != sid else sid

    def _spec(self):
        """(recipe, why-not). The recipe names the product on the page."""
        sid = self._storm()
        if not sid:
            return None, ("Pick a storm — the list is every system alive "
                          "right now, and the Storms tab's picker aims this "
                          "page too.")
        mw, pw = self._w("meso_model"), self._w("meso_product")
        model_label, domain_label = fb_tm_rota.split_combo(
            mw.currentText() if mw is not None else "HAFS-A")
        product_label = pw.currentText() if pw is not None else fb_tm_rota.PRODUCTS[0][0]
        rng = self._w("meso_rng")
        try:
            lo, hi = rng.get() if rng is not None else (0, fb_tm_rota.MAX_HOUR)
        except Exception:                                     # noqa: BLE001
            lo, hi = 0, fb_tm_rota.MAX_HOUR
        model, domain = fb_tm_rota.model_key(model_label), fb_tm_rota.domain_key(domain_label)
        product = fb_tm_rota.product_key(product_label)
        return {"storm": sid, "model": model, "model_label": model_label,
                "domain": domain, "domain_label": domain_label,
                "product": product, "product_label": product_label,
                "window": [int(lo), int(hi)],
                "hours": fb_tm_rota.ladder(lo, hi, self._step),
                "key": fb_tm_rota.key(sid, model, domain, product),
                "label": f"{sid} {fb_tm_rota.join_combo(model_label, domain_label)} "
                         f"{product_label}"}, ""

    def _root(self):
        return _gui(self._owner).PREVIEW_ROOT

    def enabled(self):
        return bool(getattr(self._owner, "trop_models_prebuild", True))

    # -- the page's state --------------------------------------------------
    def payload(self):
        import fb_model_web
        spec, why = self._spec()
        hours = spec["hours"] if spec else []
        warm = (fb_tm_rota.lookup(self._root(), spec["key"], self._pin or None)
                if spec else {"run": "", "hours": {}, "runs": [], "latest": ""})
        hset = set(hours)
        self._frames = {h: p for h, p in warm["hours"].items() if h in hset}
        self._skip = set()
        self._run_shown = warm["run"]
        if self._hour not in self._frames:
            self._hour = next(iter(sorted(self._frames)), None)
        built = {str(h): fb_model_web.frame_url(p)
                 for h, p in sorted(self._frames.items())}
        live = self._live()
        sid = spec["storm"] if spec else ""
        names = dict(live)
        if sid and sid not in names:
            live = [(sid, "")] + live
        regions = [{"label": self._storm_label(i, n), "code": i} for i, n in live]
        building = ""
        job = self._job
        if self._proc is not None and job and spec and job["key"] == spec["key"]:
            building = f"building {len(job['hours'])} hours…"
        rota, hint = self._rota_word(spec, hours, building)
        listed = self._cycles.get(f"{sid}|{spec['model']}" if spec else "", [])
        stamps = sorted(set(listed) | set(warm["runs"]), reverse=True)
        runs = {"items": ([{"label": "Latest", "stamp": ""}]
                          + [{"label": f"{s[:8]} {s[8:]}Z", "stamp": s} for s in stamps]),
                "current": (f"{self._pin[:8]} {self._pin[8:]}Z" if self._pin else "Latest"),
                "enabled": bool(spec),
                "loading": bool(self._cycles_loading),
                "error": self._cycles_error,
                "tip": ("Which cycle to browse. Latest follows the newest run "
                        "NOMADS has for this storm; a pinned run is built and "
                        "kept as asked. ↻ in the panel asks NOMADS what is posted.")}
        fhr = self._w("meso_fhr")
        return {
            "key": (spec["key"] + "|" + (self._run_shown or "-")) if spec else "tropical|none",
            "mode": "Forecast", "map": False, "light_png": True,
            "labels": {
                "brand": "Tropical Models", "region": "Storm",
                "quiet": "On demand · broadcast version",
                "genhour": ("The broadcast version of this hour — the full "
                            "FrostByte plate, emblem and byline — as a file "
                            "of its own. It lands on the Preview tab."),
                "genloop": ("Pick the frames and the frame rate, then make "
                            "the broadcast version of them as a loop with an "
                            "MP4. It lands on the Preview tab."),
                "build": ("Render the missing hours now, in the background; "
                          "the squares light as they land.")},
            "regions": regions,
            "region": self._storm_label(sid, names.get(sid, "")) if sid else "",
            "sectors": [{"label": lab, "key": k} for lab, k in fb_tm_rota.DOMAINS],
            "sector": spec["domain_label"] if spec else fb_tm_rota.DOMAINS[0][0],
            "sector_label": "Domain",
            "models": [{"group": ("HAFS" if lab.startswith("HAFS") else "Legacy (best effort)"),
                        "name": lab, "note": "F126",
                        "tip": ("NOAA's operational hurricane model."
                                if lab.startswith("HAFS") else
                                "Retired from operations; shown when NOMADS still carries a run.")}
                       for lab, _k in fb_tm_rota.MODELS],
            "model": spec["model_label"] if spec else "", "model_enabled": True,
            "runs": runs,
            "catalog": [{"group": g, "items": list(items)} for g, items in fb_tm_rota.CATALOG],
            "group": fb_tm_rota.group_of(spec["product_label"]) if spec else "",
            "product": spec["product_label"] if spec else "",
            "hours": hours, "built": built, "skip": [],
            "step": self._step, "steps": list(fb_tm_rota.STEPS),
            # the loop maker's two starting points: the fan's own cadence
            # (multiples of it are what it offers) and the row's frame rate
            "fan_step": int(self._step or 6),
            "fps": ((self._w("meso_fps").text() if self._w("meso_fps") is not None
                     else "") or "8"),
            "window": spec["window"] if spec else [0, fb_tm_rota.MAX_HOUR],
            "max_hour": fb_tm_rota.MAX_HOUR,
            "geo": None,
            "run_stamp": self._run_shown,
            "why": why,
            "building": building, "rota": rota, "rota_hint": hint,
            "fan_enabled": self.enabled(),
            "fronts": {"on": False, "enabled": False},
            "output": {"mode": "still",
                       "fhr": (fhr.currentText() if fhr is not None else "")},
            "empty": ("No hour of this product is built yet — the rota renders "
                      "them in the background and the squares light up as "
                      "they land. ↻ Build starts now."),
            "status": self._status, "status_seq": self._status_seq,
        }

    def _rota_word(self, spec, hours, building):
        if building:
            return "building", "The rota is on this product — the squares light as the hours land."
        if not self.enabled():
            return "off", ("Auto-update is off: one press of ↻ Build renders "
                           "every missing hour; the switch in ⚙ turns the "
                           "background rota on.")
        if self._proc is not None:
            return "busy", (f"The rota is on {(self._job or {}).get('label') or 'another product'}; "
                            "it comes to this one next.")
        if spec and not [h for h in hours if h not in self._frames]:
            return "whole", "Every hour of this window is built."
        if getattr(self._owner, "_runners", None):
            return "user_run", "Your own run is in flight; the rota waits for it."
        cool = self._fails.get((spec or {}).get("key"))
        if cool and cool[1] > time.time():
            mins = int((cool[1] - time.time()) // 60) + 1
            if spec["key"] in self._no_run:
                return "cooldown", (f"NOMADS has no {spec.get('model_label') or 'run'} "
                                    f"run for {spec.get('storm') or 'this storm'} "
                                    f"— the model is not run on every system. The "
                                    f"rota asks again in {mins} min. ↻ Build tries now.")
            return "cooldown", (f"The last attempt made nothing (NOMADS may not "
                                f"carry this storm for this model); the rota "
                                f"asks again in {mins} min. ↻ Build tries now.")
        return "idle", ("The rota builds the missing hours in the background; "
                        "↻ Build starts now.")

    def _refresh_now(self):
        state = self.payload()
        if self._ensure_web() is not None:
            self._sync_web(state)
            return
        self.stage.setText(
            f"{state['product']} — {state['model']}\n\n"
            f"{len(self._frames)} of {len(state['hours'])} hours built.\n\n"
            "This page is a browser page and needs QtWebEngine to show.")

    def _ensure_proxies(self):
        """These frames are 1600-px PNGs already; there is nothing to proxy."""

    # -- the page's picks --------------------------------------------------
    def apply_event(self, ev):
        kind = str(ev.get("kind") or "")
        if kind == "region":
            m = re.search(r"\(([A-Z]{2}\d{6})\)\s*$", str(ev.get("value") or ""))
            sid = m.group(1) if m else str(ev.get("value") or "").strip().upper()
            w = self._w("meso_storm")
            if w is not None and sid:
                w.setText(sid)
                self._pin = ""
                self._aim()
        elif kind == "sector":
            mw = self._w("meso_model")
            if mw is not None:
                model_label, _d = fb_tm_rota.split_combo(mw.currentText())
                mw.setCurrentText(fb_tm_rota.join_combo(model_label, str(ev.get("value") or "")))
                self._aim()
        elif kind == "model":
            mw = self._w("meso_model")
            if mw is not None:
                _m, domain_label = fb_tm_rota.split_combo(mw.currentText())
                mw.setCurrentText(fb_tm_rota.join_combo(str(ev.get("value") or ""), domain_label))
                self._pin = ""
                self._aim()
        elif kind == "runs_open":
            self._load_runs(force=bool(ev.get("force")))
        elif kind == "run":
            m = re.fullmatch(r"(\d{8}) (\d{2})Z", str(ev.get("value") or ""))
            self._pin = (m.group(1) + m.group(2)) if m else ""
            self._aim()
        elif kind == "param":
            pw = self._w("meso_product")
            if pw is not None:
                pw.setCurrentText(str(ev.get("label") or ""))
                self._aim()
        elif kind == "step":
            if str(ev.get("value")) in fb_tm_rota.STEPS:
                self._step = str(ev.get("value"))
                self._aim()
        elif kind == "window":
            rng = self._w("meso_rng")
            try:
                lo, hi = int(ev.get("lo") or 0), int(ev.get("hi"))
            except (TypeError, ValueError):
                return
            if rng is not None:
                setter = getattr(rng, "set_handles", None) or getattr(rng, "set", None)
                if callable(setter):
                    setter(max(0, lo), min(fb_tm_rota.MAX_HOUR, max(hi, lo + 6)))
                self._aim()
        elif kind == "hour":
            try:
                h = int(ev.get("value"))
            except (TypeError, ValueError):
                return
            if h in self._frames:
                self._hour = h
            return
        elif kind == "build":
            # ONE PRESS IS THE WHOLE WINDOW: the pledge makes every later
            # piece of this product a click too (see tick), the same promise
            # fb_codmodels._build_fan makes on the Charts page.
            spec, _why = self._spec()
            if spec is not None:
                self._pledged.add(spec["key"])
            self._aim(force=True)
        elif kind == "generate":
            self._generate(str(ev.get("what") or ""), ev.get("hour"),
                           lo=ev.get("lo"), hi=ev.get("hi"),
                           step=ev.get("step"), fps=ev.get("fps"))
        elif kind == "save":
            self._save_hour(ev.get("hour"))
        elif kind == "fan":
            self.set_enabled(bool(ev.get("value")))
        else:
            return
        self.refresh()

    def set_enabled(self, on):
        owner = self._owner
        owner.trop_models_prebuild = bool(on)
        if not on:
            self._pledged.clear()
        upd = getattr(owner, "_update_config", None)
        if callable(upd):
            try:
                upd(trop_models_prebuild=bool(on))
            except Exception:                                 # noqa: BLE001
                logger.debug("tropical models: switch not saved", exc_info=True)
        if on:
            QTimer.singleShot(0, self.tick)

    def _aim(self, force=False):
        """What is on the page just changed (or ↻ Build was pressed): that is
        a click, not a picker burst, and it outranks a walk down the catalog
        for a product nobody is looking at."""
        spec, _why = self._spec()
        if spec is None:
            return
        self._seen = (spec["key"], 0.0)
        if force:
            self._fails.pop(spec["key"], None)
        job = self._job
        if self._proc is not None and job and job["key"] != spec["key"]:
            self._aimed_off = self._proc
            try:
                self._proc.kill()
            except RuntimeError:
                pass
            return                   # _done carries on with an asked tick
        QTimer.singleShot(0, lambda: self.tick(asked=True))

    def _generate(self, what="", hour=None, lo=None, hi=None, step=None,
                  fps=None):
        """ON DEMAND: the launcher's own Meso Model run, aimed at what the
        page shows. It makes a file (or a loop + MP4) on the Preview tab.

        A loop carries the reader's own pick — first frame, last frame,
        cadence and frame rate, from the page's loop maker. That goes to
        run_meso_loop, which makes it without moving the row's range slider;
        the page is browsing the window the slider holds."""
        owner = self._owner
        run = getattr(owner, "on_run_meso", None)
        if not callable(run):
            return
        cyc = self._w("meso_cycle")
        stamp = self._pin or self._run_shown
        if cyc is not None:
            text = f"{stamp[:8]} {stamp[8:]}Z" if stamp else "latest"
            if cyc.findText(text) < 0:
                cyc.addItem(text)
            cyc.setCurrentText(text)
        anim, fhr = self._w("meso_anim"), self._w("meso_fhr")
        if anim is not None:
            anim.setChecked(what == "fan")
        if what == "fan" and (lo is not None or hi is not None
                              or step is not None or fps is not None):
            loop = getattr(owner, "run_meso_loop", None)
            if callable(loop):
                loop(lo=lo, hi=hi, step=step, fps=fps)
                return
        if what != "fan" and fhr is not None:
            try:
                h = int(hour) if hour is not None else self._hour
            except (TypeError, ValueError):
                h = self._hour
            if h is not None:
                fhr.setCurrentText(str(int(h)))
        run()

    # -- the cycle list ------------------------------------------------------
    def _load_runs(self, force=False):
        spec, _why = self._spec()
        if spec is None or self._cycles_loading:
            return
        tag = f"{spec['storm']}|{spec['model']}"
        if tag in self._cycles and not force:
            return
        mod = _gui(self._owner)
        script = (getattr(mod, "SCRIPT_FILES", None) or {}).get("meso_wpac")
        if not script or not os.path.exists(script):
            return
        self._cycles_loading, self._cycles_error = tag, ""

        def _probe(storm=spec["storm"], model=spec["model"]):
            import subprocess
            vals, err = [], ""
            try:
                out = subprocess.run([sys.executable, script, "cycles", storm, model],
                                     capture_output=True, text=True, timeout=240)
                m = re.search(r"^CYCLES (\S+)", out.stdout, re.M)
                vals = m.group(1).split(",") if m and m.group(1) != "none" else []
                if not m and out.returncode != 0:
                    err = "the cycle probe failed — see the log"
            except Exception as e:                            # noqa: BLE001
                err = f"NOMADS did not answer ({e})"
            try:
                self.sig_cycles.emit(tag, vals, err)
            except RuntimeError:
                pass                     # the window went away under the probe
        threading.Thread(target=_probe, daemon=True).start()
        self.refresh()

    def _cycles_ready(self, tag, vals, err):
        self._cycles_loading = ""
        self._cycles_error = err
        if not err:
            self._cycles[tag] = [v for v in vals if re.fullmatch(r"\d{10}", v)]
        self.refresh()

    # -- the rota -----------------------------------------------------------
    def _candidates(self, spec, walk):
        """The product on the page, then the rest of this storm-and-model's
        catalog at the SAME run (so only the page's own product ever asks
        NOMADS what the latest cycle is)."""
        root = self._root()
        data = fb_tm_rota.load(root)
        out = [dict(spec, run=self._pin or None, probe=True)]
        if walk:
            run = self._pin or fb_tm_rota.lookup(root, spec["key"], data=data)["latest"]
            if run:
                for label, product in fb_tm_rota.PRODUCTS:
                    if product == spec["product"]:
                        continue
                    out.append(dict(
                        spec, product=product, product_label=label, run=run, probe=False,
                        key=fb_tm_rota.key(spec["storm"], spec["model"], spec["domain"], product),
                        label=f"{spec['storm']} {spec['model_label']} {label}"))
        return out, data

    def tick(self, asked=False):
        """One step. The fan rota's gates, for the fan rota's reasons (see
        frostbyte_gui._fan_tick): the switch, one lane, the user's own run, a
        settled recipe, the cooldown, and the budget asked last and by name.
        A storm nobody is warning on any more is not built unasked."""
        on = self.enabled()
        if (not on and not asked and not self._pledged) or self._proc is not None:
            return
        if os.environ.get("PYTEST_CURRENT_TEST") and not getattr(self, "_test_lane", False):
            return
        owner = self._owner
        if getattr(owner, "_runners", None):
            return
        try:
            spec, _why = self._spec()
        except RuntimeError:
            return
        if spec is None or not spec["hours"]:
            return
        # A ↻ Build press covers the whole product: each of its pieces starts
        # as that click — past the switch, the settle and the budget.
        pledged = spec["key"] in self._pledged
        clicked = asked
        if pledged:
            asked = True
        elif not on and not asked:
            return
        now = time.time()
        if not asked:
            if getattr(owner, "_trop_auto_storms_at", 0) and \
                    spec["storm"] not in {s for s, _n in self._live()}:
                return
            seen_key, seen_at = self._seen
            if seen_key != spec["key"]:
                self._seen = (spec["key"], now)
                return
            if seen_at and now - seen_at < SETTLE_S:
                return
        cands, data = self._candidates(spec, walk=on)
        job = None
        for c in cands:
            if now < self._fails.get(c["key"], (0, 0.0))[1] and not (asked and c is cands[0]):
                continue
            piece = fb_tm_rota.next_piece(self._root(), c["key"], c["hours"], run=c["run"],
                                          now=now, data=data, probe=c["probe"])
            if piece:
                job = dict(c, run_token=piece[0], hours=piece[1])
                break
        if pledged and (job is None or job["key"] != spec["key"]):
            # Whole, or waiting on a run NOMADS has not posted: the press is
            # answered, and what is left is the background rota's.
            self._pledged.discard(spec["key"])
            asked = clicked
            if job is not None and not on and not asked:
                return
        if job is None:
            return
        mod = _gui(owner)
        may = getattr(mod, "_may_start_lane", None)
        # A pick is never put to the budget (frostbyte_gui._fan_tick has the
        # story); the background walk asks by name and takes its turn.
        # ...and neither is any LATER piece of the product a pick aimed at:
        # the pick used to cover one piece, the next went to the budget as a
        # background tick, and a busy machine left the page waiting on a
        # press (frostbyte_gui._fan_is_aimed has the trace). The catalog walk
        # behind the product on screen still takes its turn.
        aimed = (on and job["key"] == spec["key"]
                 and tuple(self._seen) == (spec["key"], 0.0))
        if not asked and not aimed and callable(may) \
                and not may(who="tropmodels"):
            return
        self._build(job)

    def _build(self, job):
        mod = _gui(self._owner)
        script = (getattr(mod, "SCRIPT_FILES", None) or {}).get("meso_wpac")
        if not script or not os.path.exists(script):
            return
        root = self._root()
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as e:
            logger.warning("tropical models rota: no preview scratch (%s)", e)
            return
        cmd = fb_tm_rota.command(sys.executable, script, job["storm"], job["model"],
                                 job["domain"], job["product"],
                                 None if job["run_token"] == "latest" else job["run_token"],
                                 job["hours"])
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._proc, self._job, self._buf = proc, dict(job, got=set(), run_said=""), ""
        proc.readyReadStandardOutput.connect(lambda p=proc: self._read(p))
        proc.finished.connect(lambda code, _st, p=proc: self._done(code, p))
        # A raw lane must be TOLD where to write, or it files into the real
        # output tree every cycle (see products-should-already-be-made).
        # FB_LITE=1 is the in-app look (meso_wpac._header): these frames are
        # read on the page, and the broadcast plate is the on-demand run's.
        env = dict(LANE_ENV, FROSTBYTE_OUTPUT=root)
        start = getattr(mod, "_start_lane", None)
        if callable(start):
            start(proc, cmd[0], cmd[1:], env=env)
        else:
            import fb_limits
            fb_limits.start_lane(proc, cmd[0], cmd[1:], env=env)

        def _reap(p=proc):
            if self._proc is p:
                logger.warning("tropical models rota: %s exceeded %d min — killing it",
                               job["label"], BUILD_DEADLINE_S // 60)
                try:
                    p.kill()
                except RuntimeError:
                    pass
        QTimer.singleShot(BUILD_DEADLINE_S * 1000, _reap)
        logger.info("tropical models rota: building %s %s F%s", job["label"],
                    job["run_token"], ",".join(str(h) for h in job["hours"]))
        self.refresh()

    def _read(self, proc):
        """File each hour the moment the child announces it — its own account
        of what it made, and of WHICH RUN 'latest' turned out to be."""
        if proc is not self._proc:
            return
        try:
            text = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
        except (RuntimeError, AttributeError):
            return
        self._take(text)

    def _take(self, text):
        job = self._job
        if job is None:
            return
        self._buf += text
        *lines, self._buf = self._buf.split("\n")
        landed = False
        for line in lines:
            run = fb_tm_rota.run_in(line)
            if run:
                job["run_said"] = run
                fb_tm_rota.note_run(self._root(), job["key"], run,
                                    asked_latest=(job["run_token"] == "latest"))
                continue
            for hour, path in fb_tm_rota.frames_in(line):
                if job["run_said"] and fb_tm_rota.register(
                        self._root(), job["key"], job["run_said"], hour, path):
                    job["got"].add(hour)
                    landed = True
        if landed:
            self.refresh()

    def _done(self, code, finished=None):
        proc = self._proc
        if finished is not None and finished is not proc:
            try:
                finished.deleteLater()
            except (RuntimeError, AttributeError):
                pass
            return
        if proc is not None:
            self._read(proc)
            self._take("\n")
        job, self._proc, self._job, self._buf = self._job, None, None, ""
        if proc is not None:
            try:
                proc.deleteLater()
            except (RuntimeError, AttributeError):
                pass
        aimed = proc is not None and proc is getattr(self, "_aimed_off", None)
        if aimed or (proc is not None and proc is getattr(self, "_shut", None)):
            self._aimed_off = None
            self.refresh()
            if aimed:
                self.tick(asked=True)
            return
        if job is not None:
            if job["run_said"]:
                fb_tm_rota.note_tried(self._root(), job["key"], job["run_said"],
                                      [h for h in job["hours"] if h not in job["got"]])
            if job["got"]:
                self._fails.pop(job["key"], None)
                self._no_run.discard(job["key"])
                logger.info("tropical models rota: %s — %d hour(s) landed",
                            job["label"], len(job["got"]))
            elif code == NO_RUN_EXIT and not job["run_said"]:
                self._pledged.discard(job["key"])
                self._no_run.add(job["key"])
                wait = fb_tm_rota.cooldown(self._fails, job["key"])
                logger.info("tropical models rota: %s — no run posted on NOMADS; "
                            "asking again in %d min", job["label"], wait // 60)
            elif code != 0 or not job["run_said"]:
                self._no_run.discard(job["key"])
                self._pledged.discard(job["key"])    # a press ends at a failure
                wait = fb_tm_rota.cooldown(self._fails, job["key"])
                logger.warning("tropical models rota: %s made nothing (exit %s%s) — "
                               "cooling down %d min", job["label"], code,
                               "" if job["run_said"] else ", no run found", wait // 60)
        self.refresh()
        QTimer.singleShot(1500, self.tick)

    def shutdown(self):
        proc = self._proc
        if proc is not None:
            self._shut = proc
            self._proc = self._job = None
            try:
                proc.finished.disconnect()
            except Exception:                                 # noqa: BLE001
                pass
            try:
                proc.kill()
                proc.waitForFinished(3000)
            except Exception:                                 # noqa: BLE001
                pass

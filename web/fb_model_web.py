#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_model_web.py — the Products model page, as a browser page.

WHY A PAGE AND NOT WIDGETS
--------------------------
The Products view's model page was Qt widgets around a web chart pane: a model
row, a rail of parameters, a grid of hour buttons, a painted slider and a
transport, all driving one QWebEngineView that could only be told which hour
to show. Evan, 2026-09-16, on how College of DuPage's forecast page is built
("PHP page, Python plots, JavaScript loops the imagery"): make ours mimic it —
the WHOLE page in HTML/JS, JavaScript preloading and looping the frames the
way NexLab's page does, Python only making the frames.

So gui_web/model_page.html is the page: the 250px sidebar with Select Model /
Select Run / the products as accordions / the 8-column hour grid, the picture
with the green timer bar, the draggable hour handle and the five buttons, the
loop engine, the keyboard. This module is the Python half of that page's
CONTRACT and nothing more:

  * emit()        bake the page once (theme + initial state) into the preview
                  scratch; the host loads it with setUrl(file://) so the
                  frames' own file:// URLs resolve
  * state pushes  the host runs `window.FB_SET(<json>)` in the live page on
                  every change — no re-navigation, so a landed piece of the
                  fan never disturbs a running loop (see fb_codmodels)
  * frame_url()   which file the page draws for one hour: a light PROXY
                  (frame_NNN.web.jpg) where one exists, the PNG otherwise
  * make_proxies  the proxies themselves, made in a subprocess lane

WHY PROXIES
-----------
COD's frames are 800x600 palette PNGs of ~150 KB; their page preloads a whole
run as Image objects. Ours are 3600x2304 RGBA PNGs of ~7 MB (33 MB decoded).
A 129-hour GFS fan is ~900 MB on disk, and a browser holding it all decoded
would be four gigabytes. So each frame gets a JPEG proxy at PROXY_WIDTH
beside it — a quarter-megabyte that decodes in tens of milliseconds — made in
a background lane as pieces land, and the page keeps a window of decoded
frames around the hour on screen. The full PNG stays the product: 💾 Save
files it, the Preview deck plays it, the MP4 is cut from it.

NOT BAKED WITH DATA URIs, deliberately: the frames are already on this
machine, so the page points at them and the browser reads what it needs.
That also keeps the template live — edit gui_web/model_page.html and the next
push re-bakes and reloads it (the host compares template_sig()).

Contract
--------
    import fb_model_web
    path = fb_model_web.emit(out_path, state)          # the page on disk
    url  = fb_model_web.frame_url(png_path)            # what the page draws
    fb_model_web.make_proxies([png, ...])              # or: python fb_model_web.py --proxy png...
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

import hashlib
import json
import logging
import os
import pathlib
import re
import struct
import sys

import fb_web_assets

logger = logging.getLogger(__name__)

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = _fb_sources.ROOT

TEMPLATE = os.path.join(_BASE_DIR, "gui_web", "model_page.html")
PLACEHOLDER = "__FB_MODEL_DATA__"
THEME_TOKEN = "__FB_THEME_CSS__"

# The proxy: wide enough that a colorbar label and a county line still read
# on a pane that is at most ~1600 px wide itself, small enough to decode in
# the time a 10 fps loop allows. JPEG rather than PNG because a quantized
# PNG of a filled chart bands, and at this quality the ringing on thin lines
# is below what a browser shows at fit-to-pane.
PROXY_WIDTH = 1600
PROXY_QUALITY = 88
PROXY_SUFFIX = ".web.jpg"
# FULL CHROMA (4:4:4), since 2026-09-19. Pillow's default halves the color
# resolution both ways, and a chart's type is exactly what that costs: a gold
# town name with a dark halo on a red fill is three colors changing inside
# two pixels, and at 4:2:0 the name came out smeared into the fill before the
# canvas had shrunk it once more (Evan: "its hard to read the town names").
# About a quarter more bytes; the decode time is the same.
PROXY_SUBSAMPLING = 0

# The page's palette, as CSS custom properties, from the SAME file the Qt
# chrome reads (frostbyte_theme.json's "FrostByte" block). The page sits
# inside the app beside Qt widgets, so it wears the app's colors — unlike the
# exported viewers, which wear the matplotlib figures' palette (fb_core.css).
_THEME_VARS = (
    ("--fb-bg", "bg", "#14161C"),
    ("--fb-surface", "surface", "#1C1F28"),
    ("--fb-surface-high", "surface_high", "#242835"),
    ("--fb-inset", "inset", "#0F1116"),
    ("--fb-border", "border", "#2C3242"),
    ("--fb-accent", "accent", "#3E37B3"),
    ("--fb-cyan", "cyan", "#1FC4E8"),
    ("--fb-cyan-bright", "cyan_bright", "#41E4FF"),
    ("--fb-text", "text", "#E6E9F0"),
    ("--fb-muted", "text_muted", "#9AA3B4"),
    ("--fb-faint", "text_faint", "#6B7385"),
    ("--fb-green", "success", "#5FD08A"),
    ("--fb-warn", "warning", "#E7B34D"),
    ("--fb-danger", "danger", "#E0685F"),
)


def theme_css():
    """`:root{...}` with the app's colors, or the fallbacks when the theme
    file is missing — a page with no theme still has to draw."""
    tokens = {}
    try:
        with open(os.path.join(_BASE_DIR, "frostbyte_theme.json"),
                  encoding="utf-8") as fh:
            tokens = dict(json.load(fh).get("FrostByte", {}))
    except Exception:                                          # noqa: BLE001
        pass
    rules = []
    for var, key, fallback in _THEME_VARS:
        val = str(tokens.get(key) or fallback)
        # A theme token is a color literal; anything that could close the
        # style block or smuggle a rule is not one.
        if not val or any(c in val for c in "<>{};"):
            val = fallback
        rules.append(f"{var}:{val}")
    return ":root{" + ";".join(rules) + "}"


def template_sig():
    """A fingerprint of everything the baked page is built from — the
    template and the inlined core — so the host can tell that the page on
    disk is stale and reload it, and otherwise keep pushing into the live
    one. Bytes, not mtimes: a `git checkout` touches files it did not
    change."""
    h = hashlib.blake2b(digest_size=12)
    for name in (TEMPLATE, os.path.join(fb_web_assets.WEB_DIR, "fb_core.css"),
                 os.path.join(fb_web_assets.WEB_DIR, "fb_core.js")):
        try:
            with open(name, "rb") as fh:
                h.update(fh.read())
        except OSError:
            h.update(b"?")
    h.update(theme_css().encode("utf-8"))
    return h.hexdigest()


# ---------------------------------------------------------------------------
# frames: the georeference sidecar, the size, the proxy
# ---------------------------------------------------------------------------
def _read_geo(side):
    try:
        with open(side, "r", encoding="utf-8") as f:
            g = json.load(f)
    except (OSError, ValueError):
        return None
    if not (isinstance(g, dict) and g.get("axes_px") and g.get("extent")):
        return None
    return {"axes_px": g["axes_px"], "extent": g["extent"]}


def geo(png_path):
    """The engine's georeference sidecar for one frame, or None.

    Written beside every chart as <name>.png.geo.json — the axes box inside
    the image and the lon/lat extent that box spans, which is exactly enough
    for a cursor readout and no more.

    A FAN FRAME CARRIES ITS OWN: forecast_maps copies each hour's sidecar to
    frame_NNN.png.geo.json as the frame moves into its anim folder (see
    adopt_sidecar), and that is the only answer that is exact. The sidecar
    under the still's name, one directory out, cannot be tied back to this
    fan: the anim folder is named for the COMMAND (anim_fcst_gfs_vort500_...)
    while the engine files by product tag and level
    (fcst_gfs_vorticity_f006_500mb_...Z), and it carries no sector, while a
    sector's sidecars are named nw_fcst_... — so a prefix match found no
    sidecar for the default product and, for an NW fan, the full-CONUS one
    beside it, which put the readout 11-19 degrees off.

    The neighbor search is kept only for frames made before that (and by an
    engine that does not copy its sidecar yet), and only where it cannot
    be wrong that way: a product whose sidecars sit in the day folder under
    a sector key as well as without one is two regions, and nothing in the
    folder name says which this fan is, so there is no answer.

    The box is in the FULL frame's pixels; `native` carries that frame's
    size so the page can scale the box onto a proxy.
    """
    path = str(png_path)
    g = _read_geo(path + ".geo.json")
    if not g:
        g = _neighbor_geo(path)
        if not g:
            return None
    size = png_size(path)
    if size:
        g["native"] = list(size)
    return g


def look(png_path):
    """The look a frame says it was drawn in, off its own sidecar: 'pane' for
    one drawn for the Charts page's pane (fb_pane: 0.7 of the plate's inches,
    about 2000 px across), '' for a product -- which is every frame made before
    that look, every engine that does not know it, and every chart with no map.

    WHY ANYONE ASKS. A pane frame is a picture for a 630 px pane and must never
    be handed out as the product: Save renders the hour again at full size
    instead of copying it, and a Generate is never answered with a fan of
    them. A frame that does not say is taken for the product it always was."""
    try:
        with open(str(png_path) + ".geo.json", "r", encoding="utf-8") as f:
            g = json.load(f)
    except (OSError, ValueError):
        return ""
    return str(g.get("look") or "") if isinstance(g, dict) else ""


def _neighbor_geo(path):
    """The fallback for a frame without a sidecar of its own; see geo()."""
    folder = os.path.dirname(path)
    stem = os.path.basename(folder.rstrip(os.sep))
    if not stem.startswith("anim_"):
        return None
    # anim_fcst_gfs_mslp_20260916064035 -> fcst_gfs_mslp
    prefix = stem[len("anim_"):].rsplit("_", 1)[0] + "_"
    parent = os.path.dirname(folder)
    try:
        names = sorted(n for n in os.listdir(parent) if n.endswith(".geo.json"))
    except OSError:
        return None
    mine = [n for n in names if n.startswith(prefix)]
    if any(not n.startswith(prefix) and n.split("_", 1)[-1].startswith(prefix)
           for n in names):
        return None                  # the same product under a sector key too
    for n in mine:
        g = _read_geo(os.path.join(parent, n))
        if g:
            return g
    return None


def adopt_sidecar(src_png, frame_png, run=None):
    """Copy the chart `src_png`'s sidecar to `frame_png`'s, stamped with the
    model `run` (YYYYMMDDHH) when the engine knows it — what an --animate
    run does as each hour moves into the anim folder, so the frame answers
    geo() and run_stamp() for itself. A COPY: the still's sidecar still
    lands where it always did. Returns the new sidecar's path, or None when
    the chart wrote none (a product with no map) or it could not be copied."""
    side = str(src_png) + ".geo.json"
    try:
        with open(side, "r", encoding="utf-8") as f:
            g = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(g, dict):
        return None
    if run and re.fullmatch(r"\d{10}", str(run)):
        g["run"] = str(run)
    out = str(frame_png) + ".geo.json"
    tmp = out + ".part"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(g, f)
        os.replace(tmp, out)
    except OSError as e:
        logger.warning("model page: no sidecar for %s (%s)", frame_png, e)
        return None
    return out


def run_stamp(png_path):
    """The YYYYMMDDHH cycle a fan frame came out of, off the frame's OWN
    sidecar (adopt_sidecar stamps it) — or '' when it does not say.

    The card knows the run only when one is PINNED, and the fan index names
    the run the engine announced (ANIM_RUN), which the host asks first. This
    is the frame's word for itself, for a record that has none. It used to
    parse the valid time out of whichever sidecar of the product sorted
    first in the day folder, which is the lowest hour of the day's OLDEST
    lap — '09/16/2026 00Z GFS' over 12Z frames — and a wrong cycle on a
    forecast header is worse than none."""
    try:
        with open(str(png_path) + ".geo.json", "r", encoding="utf-8") as f:
            run = json.load(f).get("run")
    except (OSError, ValueError, AttributeError):
        return ""
    run = str(run or "")
    return run if re.fullmatch(r"\d{10}", run) else ""


def png_size(path):
    """(width, height) off a PNG's IHDR — eight bytes of header, no decode,
    so it can be asked of every frame of a fan on every refresh."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(24)
        if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
            return None
        w, h = struct.unpack(">II", head[16:24])
        return (int(w), int(h)) if w and h else None
    except OSError:
        return None


def proxy_path(png_path):
    """Where a frame's proxy lives: beside it, same stem, .web.jpg."""
    base, _ext = os.path.splitext(str(png_path))
    return base + PROXY_SUFFIX


def has_proxy(png_path):
    """A proxy counts only when it is newer than its frame: the rota can
    re-cut an hour, and an old proxy of a new frame is the wrong chart under
    the right label."""
    p = proxy_path(png_path)
    try:
        return os.path.getmtime(p) >= os.path.getmtime(png_path) \
            and os.path.getsize(p) > 0
    except OSError:
        return False


def frame_label(h, unit="h"):
    """What a fan's frame is CALLED: 'F024' for an hour, '+2:15' for a frame
    of a sub-hourly fan, whose number counts minutes (forecast_maps
    --fhr-unit min). One spelling for the host's status line, the saved
    file's tag and -- mirrored in model_page.html's frameLabel -- the rail."""
    h = int(h)
    if unit == "min":
        return f"+{h // 60}:{h % 60:02d}"
    return f"F{h:03d}"


def frame_url(png_path):
    """The file:// URL the page should draw for this frame — the proxy when
    it is ready, the full PNG until then (heavy, but a chart; the page's
    decode window keeps that affordable).

    A REAL URL, percent-encoded. Glued together as "file://" + path, a '#'
    anywhere in the cache path (~/Documents/C#/...) started a fragment and a
    '?' a query, so every frame of every fan failed to load while the page
    itself — loaded through QUrl.fromLocalFile — came up fine and hid why.
    On Windows the glued form was file://C:\\..., which only Chromium's
    Windows-specific parsing forgave; as_uri() writes file:///C:/..."""
    p = proxy_path(png_path) if has_proxy(png_path) else str(png_path)
    return pathlib.Path(os.path.abspath(p)).as_uri()


def make_proxy(png_path, width=PROXY_WIDTH, quality=PROXY_QUALITY):
    """Write one frame's proxy. Returns the proxy path, or None on failure
    (a frame that will not decode stays a full-PNG frame for the page)."""
    try:
        from PIL import Image
        with Image.open(png_path) as im:
            im.load()
            if im.width > width:
                h = max(1, round(im.height * width / im.width))
                im = im.resize((width, h), Image.LANCZOS)
            rgb = im.convert("RGB")
        out = proxy_path(png_path)
        tmp = out + ".part"
        # An optimized progressive save is encoded into ONE buffer, and at
        # full chroma a busy frame can outgrow Pillow's default for it
        # ("broken data stream when writing image file"): room for the worst
        # case, which is the raw pixels.
        from PIL import ImageFile
        ImageFile.MAXBLOCK = max(ImageFile.MAXBLOCK,
                                 rgb.width * rgb.height * 3)
        rgb.save(tmp, "JPEG", quality=quality, optimize=True, progressive=True,
                 subsampling=PROXY_SUBSAMPLING)
        os.replace(tmp, out)
        return out
    except Exception as e:                                     # noqa: BLE001
        logger.warning("model page: no proxy for %s (%s)", png_path, e)
        return None


def make_proxies(paths, width=PROXY_WIDTH, quality=PROXY_QUALITY, say=None):
    """Proxies for every frame that lacks one. `say` (optional) is told each
    path as it lands — the CLI prints "PROXY <path>" lines the host reads."""
    todo = [p for p in paths if not has_proxy(p)]
    if not todo:
        return []
    made = []
    import concurrent.futures
    def _worker(p):
        out = make_proxy(p, width, quality)
        if out and say:
            try:
                say(out)
            except Exception:
                pass
        return out

    max_workers = min(len(todo), max(2, os.cpu_count() or 4))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
        results = ex.map(_worker, todo)
        for r in results:
            if r:
                made.append(r)
    return made


# ---------------------------------------------------------------------------
# the page
# ---------------------------------------------------------------------------
def emit(out_path, state):
    """Write the page to `out_path` with `state` baked in as its opening
    payload, and return it (None if it cannot be written — the host keeps
    whatever it had, which is degraded rather than broken)."""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        fb_web_assets.bake(TEMPLATE, out_path, dict(state or {}),
                           placeholder=PLACEHOLDER,
                           assets={THEME_TOKEN: theme_css()})
        return out_path
    except Exception as e:                                     # noqa: BLE001
        logger.warning("model page: could not write %s (%s)", out_path, e)
        return None


def state_json(state):
    """`state` as the JSON literal a runJavaScript push carries — the same
    escaping the bake uses, so a product name with '</' in it cannot end
    the script."""
    return fb_web_assets.payload_json(dict(state or {}))


def main(argv=None):
    """`python fb_model_web.py --proxy <png> [...]` — the proxy lane. Prints
    one `PROXY <path>` line per proxy written and `PROXY_DONE n` at the end,
    for a person reading the log; the host reads nothing but the EXIT CODE.

    So the exit code says whether the job was done: 0 when every frame that
    lacked a proxy has one now, 1 when any is still without. It used to be 0
    whenever the arguments parsed, and the host retries a batch only on a
    nonzero exit, so a frame that could not be read that moment (a disk full
    while writing the .part) was never asked for again and stayed a full PNG
    for the session."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] != "--proxy":
        print("usage: fb_model_web.py --proxy <frame.png> [...]", file=sys.stderr)
        return 2
    frames = argv[1:]
    wanted = [p for p in frames if not has_proxy(p)]
    made = make_proxies(frames, say=lambda p: print(f"PROXY {p}", flush=True))
    print(f"PROXY_DONE {len(made)}", flush=True)
    # Judged by what is on disk rather than by len(made): a proxy another
    # process wrote meanwhile (the engine's live move makes them too) is a
    # frame that has one.
    return 1 if any(not has_proxy(p) for p in wanted) else 0


if __name__ == "__main__":
    sys.exit(main())

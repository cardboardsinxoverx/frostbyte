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
    _BASE_DIR = os.path.dirname(os.path.abspath(__file__))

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

    A FAN FRAME HAS NO SIDECAR OF ITS OWN, and that is by design upstream: an
    --animate run moves its frames into anim_<run>/frame_NNN.png and leaves the
    sidecars in the real output dir under the names the stills would have had
    (see forecast_maps, "Sidecars go where they always landed"). So the fan's
    is looked up one directory out, by the product prefix the anim folder is
    named for — anim_fcst_gfs_mslp_<stamp> matches fcst_gfs_mslp_*.geo.json.

    That is exact rather than approximate: every hour of one fan is the same
    product over the same region, so they share an axes box and an extent, and
    any of that product's sidecars answers for all of them. Matching on the
    prefix is what keeps it from answering with a DIFFERENT product's
    projection, which would put the readout quietly in the wrong place.

    The box is in the FULL frame's pixels; `native` carries that frame's
    size so the page can scale the box onto a proxy.
    """
    path = str(png_path)
    g = _read_geo(path + ".geo.json")
    if not g:
        folder = os.path.dirname(path)
        stem = os.path.basename(folder.rstrip(os.sep))
        if not stem.startswith("anim_"):
            return None
        # anim_fcst_gfs_mslp_20260916064035 -> fcst_gfs_mslp
        prefix = stem[len("anim_"):].rsplit("_", 1)[0]
        parent = os.path.dirname(folder)
        try:
            names = sorted(n for n in os.listdir(parent)
                           if n.startswith(prefix) and n.endswith(".geo.json"))
        except OSError:
            return None
        for n in names:
            g = _read_geo(os.path.join(parent, n))
            if g:
                break
        if not g:
            return None
    size = png_size(path)
    if size:
        g["native"] = list(size)
    return g


_SIDECAR_RE = re.compile(r"_f(\d{2,3})_(\d{8})_(\d{4})\.png\.geo\.json$")


def run_stamp(png_path):
    """The YYYYMMDDHH cycle a fan frame came out of, read off the sidecar
    names beside its folder — or '' when they say nothing.

    The card knows the run only when one is PINNED; 'Latest' is whatever the
    engine found, and the engine says which in every sidecar it writes:
    fcst_gfs_mslp_temp_f003_20260916_1500.png.geo.json is F003 valid 15Z, so
    the run is 12Z. Any one sidecar of the product answers, and the page's
    hour-grid header can read '09/16/2026 12Z GFS' the way COD's does."""
    folder = os.path.dirname(str(png_path))
    stem = os.path.basename(folder.rstrip(os.sep))
    if not stem.startswith("anim_"):
        return ""
    prefix = stem[len("anim_"):].rsplit("_", 1)[0]
    parent = os.path.dirname(folder)
    try:
        names = sorted(n for n in os.listdir(parent)
                       if n.startswith(prefix) and n.endswith(".geo.json"))
    except OSError:
        return ""
    from datetime import datetime, timedelta
    for n in names:
        m = _SIDECAR_RE.search(n)
        if not m:
            continue
        try:
            valid = datetime.strptime(m.group(2) + m.group(3), "%Y%m%d%H%M")
            run = valid - timedelta(hours=int(m.group(1)))
            return run.strftime("%Y%m%d%H")
        except ValueError:
            continue
    return ""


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
        rgb.save(tmp, "JPEG", quality=quality, optimize=True, progressive=True)
        os.replace(tmp, out)
        return out
    except Exception as e:                                     # noqa: BLE001
        logger.warning("model page: no proxy for %s (%s)", png_path, e)
        return None


def make_proxies(paths, width=PROXY_WIDTH, quality=PROXY_QUALITY, say=None):
    """Proxies for every frame that lacks one. `say` (optional) is told each
    path as it lands — the CLI prints "PROXY <path>" lines the host reads."""
    made = []
    for p in paths:
        if has_proxy(p):
            continue
        out = make_proxy(p, width, quality)
        if out:
            made.append(out)
            if say:
                say(out)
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

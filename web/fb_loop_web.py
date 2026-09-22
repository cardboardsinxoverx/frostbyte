#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte loop export — the Preview tab's animation as one shareable HTML file.

Why this exists
---------------
The Qt flip-player in the Preview tab is good and stays. What it cannot do is
leave the machine. A forecaster who wants to send someone a loop has an MP4 (if
ffmpeg was around) or a folder of PNGs, and neither travels the way a single
file does: the MP4 loses per-frame control, and the folder loses the ordering
and the timing.

So this bakes the frames into one page with the controls a loop actually needs
to be READ rather than watched — scrub, step, rock, and an A/B blink between
any two frames, which is how you spot what moved between two times.

Size is the whole design problem
--------------------------------
A 13-frame radar loop is 9-36 MB of source PNG, and base64 adds a third on top.
Embedding that verbatim produces a page no browser opens happily and no mail
server accepts. So frames are re-encoded to fit a pixel budget:

  * scaled down to `max_width` (a 1680 px radar frame is far more than a
    browser pane shows anyway),
  * PNG first, because these are maps — flat color, hard edges, text and
    colorbars, all of which JPEG smears,
  * JPEG only if PNG blows the budget, and then at a quality where the
    colorbar text still reads.

`emit` returns what it actually did, so the caller can tell the user the loop
was re-encoded rather than leaving them to discover it.

Contract
--------
    import fb_loop_web
    info = fb_loop_web.emit(out_path, frame_paths, meta={...}, fps=10)
    # info: {"path", "bytes", "frames", "format", "width", "scaled"}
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

import base64
import io
import logging
import os

import fb_web_assets

logger = logging.getLogger(__name__)

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = _fb_sources.ROOT

TEMPLATE = os.path.join(_BASE_DIR, "gui_web", "loop_player.html")
PLACEHOLDER = "__FB_LOOP_DATA__"

# Defaults tuned on real product frames: 1600 px keeps a radar mosaic's county
# lines and a meteogram's tick labels legible, and ~24 MB is a page that opens
# without a fight and still attaches to mail.
MAX_WIDTH = 1600
BUDGET_BYTES = 24 * 1024 * 1024
JPEG_QUALITY = 88


def _encode(paths, max_width, budget, quality):
    """Frames as (mime, [base64 strings]), inside `budget` if it can manage it.

    Tries lossless first and only gives it up when the budget says so — these
    are maps, and JPEG's ringing lands hardest exactly on the thin bright lines
    (coastlines, county borders, contour labels) a forecaster is reading."""
    from PIL import Image

    def _pass(fmt):
        blobs, total = [], 0
        for p in paths:
            with Image.open(p) as im:
                im.load()
                if im.width > max_width:
                    h = round(im.height * max_width / im.width)
                    im = im.resize((max_width, h), Image.LANCZOS)
                buf = io.BytesIO()
                if fmt == "PNG":
                    # Palette-quantize: product frames are flat-color maps, so
                    # 256 colors is usually indistinguishable and roughly
                    # halves the file. Frames with a real photographic underlay
                    # (satellite) will simply not fit and fall through to JPEG.
                    im.convert("RGB").quantize(colors=256,
                                               method=Image.MEDIANCUT).save(
                        buf, "PNG", optimize=True)
                else:
                    im.convert("RGB").save(buf, "JPEG", quality=quality,
                                           optimize=True, progressive=True)
                data = buf.getvalue()
            total += len(data)
            blobs.append(base64.b64encode(data).decode("ascii"))
            if total > budget:
                return None, None
        return blobs, total

    blobs, total = _pass("PNG")
    if blobs is not None:
        return "image/png", blobs, total
    blobs, total = _pass("JPEG")
    if blobs is None:
        # Even JPEG blew it. Ship it anyway rather than silently dropping
        # frames — the caller reports the size and the user decides.
        logger.warning("Loop export exceeds the %.0f MB budget even as JPEG",
                       budget / 1e6)
        blobs, total = [], 0
        from PIL import Image as _I
        for p in paths:
            with _I.open(p) as im:
                im.load()
                if im.width > max_width:
                    h = round(im.height * max_width / im.width)
                    im = im.resize((max_width, h), _I.LANCZOS)
                buf = io.BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=quality,
                                       optimize=True, progressive=True)
                data = buf.getvalue()
            total += len(data)
            blobs.append(base64.b64encode(data).decode("ascii"))
    return "image/jpeg", blobs, total


def frame_label(path):
    """The timestamp in one frame's filename, formatted, or None.

    Frames are named `<region>_<YYYYMMDD>_<HHMMSS>_<nnn>.png`. Returns None
    when there is no stamp to read — see frame_labels for why the caller
    cannot just use this per frame."""
    base = os.path.splitext(os.path.basename(path))[0]
    parts = base.split("_")
    for i in range(len(parts) - 1):
        d, t = parts[i], parts[i + 1]
        if len(d) == 8 and d.isdigit() and len(t) == 6 and t.isdigit():
            return f"{d[4:6]}/{d[6:8]} {t[:2]}:{t[2:4]}Z"
    return None


def frame_labels(paths):
    """Labels for a whole frame set, which is the only level at which the
    question can be answered correctly.

    The stamp in a product frame's name is usually the RUN time, not the frame's
    valid time — `okinawa_20260806_135548_000.png` through `..._012.png` all
    carry 13:55:48, and only the trailing index moves. Labeling each frame with
    that stamp does not merely fail to help: it asserts that thirteen different
    radar scans are the same moment.

    So the stamp is used only when it actually DISTINGUISHES the frames, and
    the frame number is the honest answer otherwise."""
    stamps = [frame_label(p) for p in paths]
    if all(s is not None for s in stamps) and len(set(stamps)) == len(stamps):
        return stamps
    return [f"Frame {i + 1} of {len(paths)}" for i in range(len(paths))]


def build_payload(frame_paths, meta=None, fps=10, mime="image/png",
                  blobs=None, labels=None):
    """The JSON payload the player reads."""
    return fb_web_assets.clean({
        "meta": dict(meta or {}),
        "fps": max(1, int(fps)),
        "mime": mime,
        "labels": list(labels or frame_labels(frame_paths)),
        "frames": list(blobs or []),
    })


def emit(out_path, frame_paths, meta=None, fps=10, max_width=MAX_WIDTH,
         budget=BUDGET_BYTES, quality=JPEG_QUALITY, template=None):
    """Write a self-contained loop player. Returns what it actually did."""
    frame_paths = [p for p in frame_paths if os.path.exists(p)]
    if len(frame_paths) < 2:
        raise ValueError("a loop needs at least two frames")

    from PIL import Image
    with Image.open(frame_paths[0]) as im:
        src_w = im.width

    mime, blobs, total = _encode(frame_paths, max_width, budget, quality)

    # What the export actually did belongs ON the page: a loop that was
    # quietly re-encoded to JPEG or scaled to half width is a different
    # artifact from the PNGs it came from, and the person you sent it to has
    # no other way to know.
    fmt = mime.split("/")[-1].upper()
    note = f"{len(frame_paths)} frames · {fmt}"
    if src_w > max_width:
        note += f" · scaled to {max_width} px"
    meta = dict(meta or {})
    meta.setdefault("subtitle", note)

    payload = build_payload(frame_paths, meta=meta, fps=fps, mime=mime,
                            blobs=blobs)
    fb_web_assets.bake(template or TEMPLATE, out_path, payload, PLACEHOLDER)

    info = {"path": out_path, "bytes": os.path.getsize(out_path),
            "frames": len(frame_paths), "format": mime.split("/")[-1].upper(),
            "width": min(src_w, max_width), "scaled": src_w > max_width,
            "payload_bytes": total}
    logger.info("Loop player written to: %s (%d frames, %s, %.1f MB)",
                out_path, info["frames"], info["format"], info["bytes"] / 1e6)
    print(f"🌐 Interactive: {out_path}", flush=True)
    return info

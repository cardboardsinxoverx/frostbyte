"""Loops, faster: how an animation's frames are written and how they become
its MP4.

Every engine that makes a loop ends in its own ``_finish_animation`` --
forecast_maps, weather_maps' archive hours, each regional adapter -- and the
GUI encodes a served pre-built fan itself (``encode_loop_mp4``). All of them
carried their own copy of one ffmpeg line. The decisions in that line live
here now, so a loop comes out the same whichever engine drew it.

Measured 2026-09-21 on Evan's own loops (a 45-frame GFS vort500, 3600x2290,
and a 35-frame ECMWF thickness, 3600x2449), Ryzen 5 7600X:

THE FRAMES. Matplotlib writes every PNG at zlib level 6. On a 3600-px frame
that is the biggest single thing a frame does after drawing itself: 0.87-1.45
s a frame on the dev venv (Pillow over zlib 1.3), 0.41-0.69 s on the shipped
environment (zlib-ng) -- a fifth of a vort500 frame. Level 2 writes the same
frames in 0.37-0.46 s and 0.21-0.29 s, 8-11 % larger. PNG is lossless, so not
one pixel changes. It is switched on only while a frame of a multi-hour run
is being drawn (``frame_pngs``); a single chart keeps Matplotlib's level.

THE MP4. libx264's default preset (medium) at CRF 18 spent 39 s of CPU and
~5 s of wall on the 45-frame loop, all of it after the last frame had landed
-- the one moment the person who asked for the loop is watching the bar.
veryfast at CRF 16 takes 18 s of CPU and ~2 s of wall on the same frames, at
the same quality measured against the frames themselves (PSNR 42.72 dB vs
42.67 over the whole picture; luma 45.0 vs 44.7 over the header text; 44.46
vs 44.69 on the thickness loop), for a file 17-22 % larger. Peak memory drops
too (2.6 GB vs 3.0 GB at this size).

THE FRAMING. Every frame is fitted into the first one's size, as it always
was, but that size is now rounded UP to even and padded, not rounded down.
Rounding down meant a frame 2449 px tall was resampled to 2448 rows -- every
line on every frame of the loop softened to lose one row of background.

FB_ANIM_FAST=0 puts the PNG level and the encoder back the way they were
(the framing stays fixed), for an A/B or a quick way back.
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
import contextlib
import functools
import os

#: zlib level for the frames of a loop (Matplotlib and Pillow default to 6).
#: Not 1: zlib-ng's level 1 is a different, much cruder algorithm (frames
#: 44-50 % larger), and the shipped environment runs zlib-ng.
FRAME_PNG_LEVEL = 2

#: The H.264 settings for every model loop's MP4.
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
        "-pix_fmt", "yuv420p"]

#: What every loop was encoded with before (FB_ANIM_FAST=0).
X264_OLD = ["-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p"]

#: Letterbox for a frame smaller than the first: the plate's own dark.
PAD_COLOR = "#1A1A1A"

_LEVEL = None       # the level Agg's PNG writer uses while a frame is drawn


def fast():
    """False under FB_ANIM_FAST=0, the kill switch."""
    return os.environ.get("FB_ANIM_FAST", "1").strip() != "0"


def x264():
    """The encoder arguments for a loop's MP4, as a fresh list."""
    return list(X264 if fast() else X264_OLD)


def png_size(path):
    """(w, h) from a PNG's IHDR, or None. Reads 24 bytes: the engines used to
    decode all of frame 0 through plt.imread for its size, a 3600-px frame
    turned into ~140 MB of floats to learn two numbers."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except (OSError, TypeError):
        return None
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w = int.from_bytes(head[16:20], "big")
    h = int.from_bytes(head[20:24], "big")
    return (w, h) if w > 0 and h > 0 else None


def fit_filter(first_frame):
    """The -vf that fits every frame of a loop into ``first_frame``'s size.

    libx264 wants even sides, so the size is rounded up to even and the frame
    padded into it; a frame of any other size is scaled to fit and
    letterboxed in PAD_COLOR. A frame whose size cannot be read gets only the
    pad to even sides."""
    size = png_size(first_frame) if first_frame else None
    if not size:
        return "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    w, h = size[0] + size[0] % 2, size[1] + size[1] % 2
    return (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={PAD_COLOR}")


def mp4_command(exe, frames_dir, frames, fps, out_path):
    """ffmpeg argv encoding an engine's ``frame_%03d.png`` folder to
    ``out_path`` at ``fps``, framed on ``frames[0]``."""
    return ([exe, "-y", "-framerate", str(fps),
             "-i", os.path.join(frames_dir, "frame_%03d.png"),
             "-vf", fit_filter(frames[0] if frames else None)]
            + x264() + [out_path])


@contextlib.contextmanager
def frame_pngs(on=True):
    """Inside this block, every PNG Matplotlib's Agg canvas writes is
    compressed at FRAME_PNG_LEVEL instead of 6, unless the save asked for a
    level of its own.

    One wrapper rather than a keyword at every save site, for the reason
    fb_banner.install_dual_save gives: the map family has well over a
    hundred of them, and a rule that has to be remembered at each is missed
    at some. A render_hours pool worker is forked after the wrapper is in,
    and turns the level on around its own frame."""
    global _LEVEL
    if not (on and fast()):
        yield
        return
    _install()
    prev, _LEVEL = _LEVEL, FRAME_PNG_LEVEL
    try:
        yield
    finally:
        _LEVEL = prev


def _install():
    """Wrap FigureCanvasAgg.print_png, once per process.

    functools.wraps is load-bearing, not tidiness. Matplotlib hands a print
    method the extra savefig keywords it cannot take (facecolor, dpi, ...)
    only after filtering them against the method's signature, and it does
    that only for a method whose __module__ is its own; a bare wrapper would
    be handed them all and every save would raise TypeError."""
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
    except Exception:                                    # noqa: BLE001
        return
    orig = FigureCanvasAgg.print_png
    if getattr(orig, "_fb_anim", False):
        return

    @functools.wraps(orig)
    def print_png(self, filename_or_obj, *args, **kwargs):
        if _LEVEL is not None:
            pil = dict(kwargs.get("pil_kwargs") or {})
            pil.setdefault("compress_level", _LEVEL)
            kwargs["pil_kwargs"] = pil
        return orig(self, filename_or_obj, *args, **kwargs)

    print_png._fb_anim = True
    FigureCanvasAgg.print_png = print_png

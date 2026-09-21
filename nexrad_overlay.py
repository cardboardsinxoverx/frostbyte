"""nexrad_overlay.py -- the part of a NEXRAD panel frame the viewer draws.

A panel frame used to be ONE picture: map, echoes, warning boxes, every
label, the color scale and the data bar, all baked into a PNG, and the pane's
zoom magnified all of it. At 2.3x the reader got city names and warning chips
2.3 times their size, and the bar and the scale -- the two things that say
what the picture is -- slid off the bottom and the side. Evan, 2026-09-21:
the bar should "recreate itself as you zoom in and out", and the watch,
warning and advisory text should keep its size.

So the frame is split where it is drawn. The PNG keeps what IS the map at
its own scale -- terrain, echoes, counties, states, roads -- and everything
that should hold its size on screen is written beside it as DATA
(`<frame>.ov.json`, see paths()):

  polys   the watch / warning / statement polygons, in frame pixels, with
          their fill, rim, casing and dashes, and what each one is
  lines   the 50/100 NMI rings, the product's reach and the site cross
  dots    city dots
  icons   route shields (the artwork in the frame folder's _icons/)
  labels  every name, chip and stamp: its text and style, the point on the
          ground it belongs to ("tie") and where it sits from there in
          POINTS -- an offset on screen, not on the ground, so a label
          follows its place without drifting off it as the map grows
  pins    text set on the view rather than the ground ("no data")
  key     the color scale (or the HHC class key), as a small transparent PNG
  bar     the data bar's one line

matplotlib still lays everything out -- the city declutter, the chip
ladders, the shield placer all run exactly as they did -- and this module only
reads back where each thing landed. fb_nexrad_view draws it.

Qt-free: the renderer writes it, the GUI reads it.
"""
import hashlib
import json
import math
import os

VERSION = 1
SCREEN_DPI = 96.0          # radar_nexrad.PANE_SCREEN_DPI: a point on screen

# The parts that go beside a frame, pruned with it (radar_nexrad._prune_cache).
SUFFIXES = (".ov.json", ".key.png")
ICON_DIR = "_icons"


def paths(frame):
    """(overlay json, key png) beside `frame`."""
    base = frame[:-4] if frame.endswith(".png") else frame
    return base + SUFFIXES[0], base + SUFFIXES[1]


def icon_dir(frame):
    return os.path.join(os.path.dirname(os.path.abspath(frame)), ICON_DIR)


_READ = {}


def read(frame):
    """The overlay written beside `frame`, or None (a frame drawn before
    overlays existed, or a product that has none). Cached per file state."""
    path = paths(frame)[0]
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _READ.get(path)
    if hit is not None and hit[0] == key:
        return hit[1]
    try:
        with open(path, encoding="utf-8") as f:
            spec = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(spec, dict) or spec.get("v") != VERSION:
        return None
    if len(_READ) > 512:
        _READ.clear()
    _READ[path] = (key, spec)
    return spec


def write(spec, frame):
    path = paths(frame)[0]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(spec, f, separators=(",", ":"))
    os.replace(tmp, path)
    return path


# --------------------------------------------------------------------------
# Reading the figure back
# --------------------------------------------------------------------------
def _rgba(c, alpha=None):
    """[r, g, b, a] 0-255 -- never a hex string, whose alpha position Qt and
    matplotlib disagree on."""
    from matplotlib import colors as mcolors
    try:
        r, g, b, a = mcolors.to_rgba(c, alpha)
    except (ValueError, TypeError):
        return None
    return [int(round(v * 255)) for v in (r, g, b, a)]


def _weight(w):
    if isinstance(w, (int, float)):
        return int(w)
    return {"bold": 700, "heavy": 800, "black": 900, "semibold": 600,
            "demibold": 600, "medium": 500, "light": 300}.get(str(w), 400)


def _family(t):
    """The face matplotlib actually set the text in, by name."""
    try:
        from matplotlib import font_manager as fm
        return fm.get_font(fm.findfont(t.get_fontproperties())).family_name
    except Exception:                                    # noqa: BLE001
        return "DejaVu Sans"


def _linespacing(t):
    """Line spacing in font sizes. matplotlib 3.11's default is the word
    'normal' (the face's own line height), which is ~1.2 for DejaVu."""
    try:
        return float(t.get_linespacing())
    except (AttributeError, TypeError, ValueError):
        return 1.2


def _stroke(effects):
    """[width pt, rgba] of a withStroke halo, or None."""
    for e in effects or ():
        gc = getattr(e, "_gc", None) or {}
        if "linewidth" in gc:
            return [float(gc["linewidth"]),
                    _rgba(gc.get("foreground", "black"), gc.get("alpha"))]
    return None


def _strokes(effects):
    """Every withStroke casing under a line, in drawing order."""
    out = []
    for e in effects or ():
        gc = getattr(e, "_gc", None) or {}
        if "linewidth" in gc:
            out.append([float(gc["linewidth"]),
                        _rgba(gc.get("foreground", "black"), gc.get("alpha"))])
    return out


def _box(patch):
    """A text's bbox, as the style that draws it: pad and corner in
    fractions of the font size (matplotlib's own units for a text box)."""
    if patch is None or not patch.get_visible():
        return None
    bs = patch.get_boxstyle()
    pad = float(getattr(bs, "pad", 0.3) or 0.0)
    rnd = 0.0
    if "Round" in type(bs).__name__:
        r = getattr(bs, "rounding_size", None)
        rnd = pad if r is None else float(r)
    return {"pad": pad, "round": rnd, "fc": _rgba(patch.get_facecolor()),
            "ec": _rgba(patch.get_edgecolor()),
            "lw": float(patch.get_linewidth() or 0.0)}


def _dash(artist):
    """The dash of a line or patch, in POINTS as drawn (matplotlib scales a
    dash by the line's width), or None for a solid line."""
    pat = getattr(artist, "_dash_pattern", None)
    if not pat:
        return None
    _off, seq = pat
    if not seq:
        return None
    return [round(float(x), 3) for x in seq]


class Collector:
    """Reads a laid-out figure back into an overlay spec.

    Call after the figure has been drawn once at its SAVE dpi (fig.dpi ==
    the dpi the frame is written at), so display coordinates are frame
    pixels; `hidden` lists every artist the spec now carries, for the caller
    to take out of the picture before it is saved."""

    def __init__(self, fig, ax):
        self.fig, self.ax = fig, ax
        self.dpi = float(fig.dpi)
        w_in, h_in = fig.get_size_inches()
        self.W = w_in * self.dpi
        self.H = h_in * self.dpi
        self.hidden = []
        self.spec = {"v": VERSION, "size": [int(round(self.W)),
                                            int(round(self.H))],
                     "dpi": self.dpi, "polys": [], "lines": [], "dots": [],
                     "icons": [], "labels": [], "pins": [], "key": None,
                     "bar": None}

    # -- coordinates -------------------------------------------------------
    def px(self, d):
        """Display point -> frame pixel (y down)."""
        return [round(float(d[0]), 2), round(float(self.H - d[1]), 2)]

    def pt(self, dpx):
        return dpx * 72.0 / self.dpi

    def _on_frame(self, p, margin=40.0):
        return (-margin <= p[0] <= self.W + margin
                and -margin <= p[1] <= self.H + margin)

    # -- the pieces --------------------------------------------------------
    def text(self, t, kind, tie=None):
        """A label: `tie` is the display point it belongs to (None: its own
        anchor)."""
        if not t.get_visible() or not str(t.get_text()).strip():
            self.hidden.append(t)
            return None
        anchor = t.get_transform().transform(t.get_position())
        tie = anchor if tie is None else tie
        a, tp = self.px(anchor), self.px(tie)
        self.hidden.append(t)
        if not (self._on_frame(a, 200.0) or self._on_frame(tp, 200.0)):
            return None
        item = {"kind": kind, "text": str(t.get_text()), "tie": tp,
                "off": [round(self.pt(a[0] - tp[0]), 2),
                        round(self.pt(a[1] - tp[1]), 2)],
                "ha": t.get_horizontalalignment(),
                "va": t.get_verticalalignment(),
                "pt": float(t.get_fontsize()),
                "color": _rgba(t.get_color(), t.get_alpha()),
                "weight": _weight(t.get_fontweight()),
                "family": _family(t),
                "ls": _linespacing(t),
                "stroke": _stroke(t.get_path_effects()),
                "box": _box(t.get_bbox_patch()),
                "z": float(t.get_zorder())}
        self.spec["labels"].append(item)
        return item

    def drop(self, artist):
        """Out of the picture and not carried either (a shield's number
        whose shield is off the frame)."""
        self.hidden.append(artist)

    def pin(self, t):
        """Text set on the view itself (axes fractions): it stays where it
        is on the pane whatever the zoom."""
        if not t.get_visible() or not str(t.get_text()).strip():
            self.hidden.append(t)
            return None
        fx, fy = t.get_position()
        item = {"kind": "pin", "text": str(t.get_text()),
                "at": [float(fx), 1.0 - float(fy)],
                "ha": t.get_horizontalalignment(),
                "va": t.get_verticalalignment(),
                "pt": float(t.get_fontsize()),
                "color": _rgba(t.get_color(), t.get_alpha()),
                "weight": _weight(t.get_fontweight()),
                "family": _family(t),
                "ls": _linespacing(t),
                "stroke": _stroke(t.get_path_effects()),
                "box": _box(t.get_bbox_patch()),
                "z": float(t.get_zorder())}
        self.spec["pins"].append(item)
        self.hidden.append(t)
        return item

    def dots(self, coll):
        """A scatter (the city dots), one dot per point."""
        import numpy as np
        offs = np.asarray(coll.get_offsets(), dtype=float)
        if not len(offs):
            self.hidden.append(coll)
            return
        disp = coll.get_offset_transform().transform(offs)
        sizes = coll.get_sizes() if len(coll.get_sizes()) else [36.0]
        fcs, ecs = coll.get_facecolors(), coll.get_edgecolors()
        lws = coll.get_linewidths() if len(coll.get_linewidths()) else [1.0]
        for i, d in enumerate(disp):
            p = self.px(d)
            if not (np.all(np.isfinite(d)) and self._on_frame(p)):
                continue
            self.spec["dots"].append({
                "at": p, "r": round(math.sqrt(float(sizes[i % len(sizes)])) / 2.0, 3),
                "fill": _rgba(fcs[i % len(fcs)]) if len(fcs) else None,
                "edge": _rgba(ecs[i % len(ecs)]) if len(ecs) else None,
                "lw": float(lws[i % len(lws)]),
                "z": float(coll.get_zorder())})
        self.hidden.append(coll)

    def icon(self, ab, folder):
        """A route shield (an AnnotationBbox around an OffsetImage). Returns
        the display point it stands on, for its number to tie to."""
        from matplotlib.transforms import Transform
        oi = getattr(ab, "offsetbox", None)
        tr = getattr(ab, "xycoords", None)
        if oi is None or not hasattr(oi, "get_data") or \
                not isinstance(tr, Transform):
            return None
        d = tr.transform(ab.xy)
        self.hidden.append(ab)
        p = self.px(d)
        if not self._on_frame(p):
            return None
        arr = oi.get_data()
        zoom = float(oi.get_zoom())
        name = _save_icon(arr, folder)
        if name is None:
            return None
        self.spec["icons"].append({
            "at": p, "img": name, "h": round(arr.shape[0] * zoom, 3),
            "w": round(arr.shape[1] * zoom, 3), "z": float(ab.get_zorder())})
        return d

    def line(self, ln):
        """A Line2D: a polyline (a ring) or a marker (the site cross)."""
        import numpy as np
        xy = np.asarray(ln.get_xydata(), dtype=float)
        self.hidden.append(ln)
        if not len(xy) or not ln.get_visible():
            return
        disp = ln.get_transform().transform(xy)
        color = _rgba(ln.get_color(), ln.get_alpha())
        marker = ln.get_marker()
        if marker not in (None, "None", "none", "", " "):
            for d in disp:
                self.spec["lines"].append({
                    "mark": str(marker), "at": self.px(d),
                    "size": float(ln.get_markersize()),
                    "lw": float(ln.get_markeredgewidth()),
                    "color": _rgba(ln.get_markeredgecolor(), ln.get_alpha()),
                    "z": float(ln.get_zorder())})
        if ln.get_linestyle() in ("None", "none", "", " ") or len(disp) < 2:
            return
        pts = [self.px(d) for d in disp]
        self.spec["lines"].append({
            "pts": _thin(pts), "lw": float(ln.get_linewidth()),
            "color": color, "dash": _dash(ln), "z": float(ln.get_zorder())})

    def poly(self, patch, info=None):
        """A watch/warning/statement patch: its outline(s) in frame pixels,
        and how it is filled and rimmed."""
        self.hidden.append(patch)
        if not patch.get_visible():
            return None
        try:
            path = patch.get_transform().transform_path(patch.get_path())
            rings = path.to_polygons(closed_only=False)
        except Exception:                                # noqa: BLE001
            return None
        out = []
        for r in rings:
            if len(r) < 2:
                continue
            pts = [[round(float(x), 1), round(float(self.H - y), 1)]
                   for x, y in r]
            xs = [q[0] for q in pts]
            ys = [q[1] for q in pts]
            if (max(xs) < -50 or min(xs) > self.W + 50
                    or max(ys) < -50 or min(ys) > self.H + 50):
                continue
            out.append(_thin(pts, 0.6))
        if not out:
            return None
        fill = None
        if patch.get_fill():
            fill = _rgba(patch.get_facecolor())
            if fill is not None and fill[3] == 0:
                fill = None
        edge = _rgba(patch.get_edgecolor())
        if edge is not None and edge[3] == 0:
            edge = None
        item = {"rings": out, "fill": fill, "edge": edge,
                "lw": float(patch.get_linewidth() or 0.0),
                "dash": _dash(patch), "hatch": patch.get_hatch() or None,
                "casing": _strokes(patch.get_path_effects()),
                "z": float(patch.get_zorder())}
        if info:
            item["info"] = info
        self.spec["polys"].append(item)
        return item

    def key(self, artist, key_path):
        """The color scale (an inset colorbar axes) or the HHC class key (a
        legend), saved on its own as a transparent PNG cropped to itself.
        The figure must be laid out; what else is on the axes is hidden for
        the one save and put back."""
        from matplotlib.transforms import Bbox
        fig, ax = self.fig, self.ax
        kids = [(a, a.get_visible()) for a in ax.get_children()]
        others = [(a, a.get_visible()) for a in fig.get_children()
                  if a is not ax]
        try:
            for a, _v in kids:
                a.set_visible(a is artist)
            for a, _v in others:
                a.set_visible(False)
            fig.canvas.draw()
            bb = artist.get_tightbbox(fig.canvas.get_renderer())
            if bb is None or bb.width <= 0 or bb.height <= 0:
                return None
            bb = bb.padded(2.0)
            inch = Bbox.from_extents(bb.x0 / self.dpi, bb.y0 / self.dpi,
                                     bb.x1 / self.dpi, bb.y1 / self.dpi)
            fig.savefig(key_path, dpi=self.dpi, transparent=True,
                        bbox_inches=inch, pad_inches=0)
        finally:
            for a, v in kids:
                a.set_visible(v)
            for a, v in others:
                a.set_visible(v)
        x0, y1 = self.px((bb.x0, bb.y0))
        x1, y0 = self.px((bb.x1, bb.y1))
        self.spec["key"] = {"png": os.path.basename(key_path),
                            "box": [x0, y0, x1, y1],
                            "side": "right" if (x0 + x1) / 2 > self.W / 2
                            else "left"}
        self.hidden.append(artist)
        return self.spec["key"]

    def bar(self, line, h_in, accent, face="#000000", text_h=0.46,
            pad_in=0.14, rule_lw=1.2, family=("DejaVu Sans Mono",
                                              "monospace")):
        """The data bar: fb_databar's strip, as the line and the numbers
        that shape it (inches and points, as fb_databar keeps them)."""
        if not line:
            return None
        self.spec["bar"] = {"line": str(line), "h": float(h_in),
                            "accent": _rgba(accent), "face": _rgba(face),
                            "text_h": float(text_h), "pad": float(pad_in),
                            "rule": float(rule_lw), "family": list(family)}
        return self.spec["bar"]


def _thin(pts, tol=0.35):
    """Drop points that sit on the line between their neighbors to within
    `tol` px (a ring of 361 points is a circle at any zoom this pane has)."""
    if len(pts) <= 3:
        return pts
    try:
        from shapely.geometry import LineString
        ls = LineString(pts).simplify(tol, preserve_topology=False)
        out = [[round(x, 1), round(y, 1)] for x, y in ls.coords]
        return out if len(out) >= 2 else pts
    except Exception:                                    # noqa: BLE001
        return pts


def _save_icon(arr, folder):
    """A shield's artwork as a PNG in `folder`, named by its content so the
    frames of a loop share one file. Returns the file name, or None."""
    import numpy as np
    try:
        a = np.asarray(arr)
        if a.dtype != np.uint8:
            a = (np.clip(a, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
        name = hashlib.sha1(a.tobytes() + repr(a.shape).encode()
                            ).hexdigest()[:16] + ".png"
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            from PIL import Image
            os.makedirs(folder, exist_ok=True)
            tmp = path + f".{os.getpid()}.part"
            mode = "RGBA" if a.ndim == 3 and a.shape[2] == 4 else None
            Image.fromarray(a, mode).save(tmp, format="PNG")
            os.replace(tmp, path)
        return name
    except Exception:                                    # noqa: BLE001
        return None


def alert_info(alert):
    """What a polygon says when the reader points at it: the product, its
    id and expiry, and what it warns of."""
    try:
        import wwa_overlay as wo
        ident = wo.alert_id_line(alert)
        hazard = wo.alert_hazard_line(alert, max_chars=150)
    except Exception:                                    # noqa: BLE001
        ident, hazard = alert.get("event", ""), ""
    return {"event": alert.get("event", ""), "id": ident,
            "tag": str(alert.get("tag") or ""), "hazard": hazard,
            "rank": float(alert.get("rank", 0) or 0)}


def pair_alert_patches(alerts, patches):
    """draw_alerts adds a fill and an outline patch per drawable ring of
    each alert, in alert order. The alert each new patch belongs to, or
    None when the counts do not line up (then nothing is paired)."""
    try:
        import wwa_overlay as wo
    except Exception:                                    # noqa: BLE001
        return [None] * len(patches)
    seq = []
    for a in alerts or ():
        holes = a.get("holes") or ()
        for k, ring in enumerate(a.get("rings") or ()):
            if wo._poly_path(ring, holes[k] if k < len(holes) else ()) is None:
                continue
            seq += [a, a]
    if len(seq) != len(patches):
        return [None] * len(patches)
    return seq

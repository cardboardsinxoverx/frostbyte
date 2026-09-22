#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Shared hazard-list plate for the state WWA / MD maps.

The state maps draw polygons; this adds the strip beneath them that says WHICH
products those polygons are and WHAT they warn about -- the same plate the CONUS
charts carry (weather_maps.py), in the state maps' broadcast styling.

WHY A COMPOSITED STRIP, not an axes on the figure: the state base maps are built
by eleven near-identical `build_<st>_base_map` functions whose header, colorbar
stack and watermark are all positioned in FIGURE FRACTIONS. Growing that figure
to reserve a band would rescale every one of them, in eleven files. So the plate
is rendered as its own strip figure at the same width/dpi and concatenated below
the saved map instead -- the map's layout is untouched, and any state product
that saves through save_frostbyte_figure can opt in with one argument.

Two plate shapes, matching the CONUS charts:
  * DIGEST (convective) -- per product: event, VTEC id and expiry, then the
    office's hazard wording. Full text, wrapped, never truncated.
  * INDEX BY WFO (non-convective / advisories) -- office ICAO with its products
    and issue numbers beneath it, alphabetically, which covers every product on
    a chart that can carry dozens.

Entry points:
    block = build_block(alerts, kind='conv', watches=[])   # pure, no network
    png   = compose(map_png_bytes, block, dpi=300)         # strip + concat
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
import io
import os
import sys
import textwrap

# The shared NWS parser lives at the project root (these state modules are a
# standalone lineage that reaches up for it, same as state_md.py does).
_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

FIG_W_IN = 18.0                 # every state map's canvas width
PANEL_FS = 8.0                  # base font size (pt)
PANEL_LS = 1.42                 # line-spacing multiple
PANEL_MAX_LINES = 20            # wrapped lines the digest plate will carry
FOOT_MAX = 8                    # roll-up lines under the digest columns
PAD_IN = 0.14                   # plate inset from the strip edges
BG = '#101820'                  # plate fill  (matches the maps' dark chrome)
ACCENT = '#00BFFF'              # plate frame (HEADER_ACCENT)
TEXT = 'white'
DETAIL = '#CFE8FF'
DIM = '#93AFC6'


# ---------------------------------------------------------------------------
# Text layout (a compact twin of weather_maps._panel_block)
# ---------------------------------------------------------------------------
def _metrics(cols, width_in=FIG_W_IN):
    """(font size, chars per id line, per detail line, per full-width line) for a
    plate `width_in` inches wide. The state canvases run 11.5-18in, so the text
    is wrapped to the map it will sit under, not to a nominal width."""
    full_pt = (width_in - 2 * PAD_IN - 0.2) * 72.0
    col_pt = full_pt / max(1, cols) - 10.0
    return (PANEL_FS,
            max(20, int(col_pt / (PANEL_FS * 0.60))),
            max(20, int(col_pt / ((PANEL_FS - 0.4) * 0.55))),
            max(40, int(full_pt / ((PANEL_FS - 0.6) * 0.55))))


def _wrap(text, chars):
    """`text` wrapped to `chars`-wide lines; newlines are hard breaks."""
    out = []
    for para in (text or "").split("\n"):
        if para:
            out.extend(textwrap.wrap(para, chars) or [para])
    return out


def _split(items, cols):
    """Split into <= `cols` contiguous columns, minimising the tallest (binary
    search on the height + greedy feasibility). Order is preserved."""
    heights = [len(a) + len(b) for a, b in items]
    if cols <= 1 or len(items) <= 1:
        return [items]

    def fits(limit):
        used, cur = 1, 0
        for n in heights:
            if cur and cur + n > limit:
                used, cur = used + 1, n
                if used > cols:
                    return False
            else:
                cur += n
        return True

    lo, hi = max(heights), sum(heights)
    while lo < hi:
        mid = (lo + hi) // 2
        if fits(mid):
            hi = mid
        else:
            lo = mid + 1
    out, cur, cur_n = [], [], 0
    for it, n in zip(items, heights):
        if cur and cur_n + n > lo:
            out.append(cur); cur, cur_n = [], 0
        cur.append(it); cur_n += n
    out.append(cur)
    return [c for c in out if c]


def _block(header, rows, cols=2, max_lines=PANEL_MAX_LINES, footer="",
           width_in=FIG_W_IN):
    """Wrapped, column-balanced, sized block -- or None when `rows` is empty."""
    if not rows:
        return None
    _fs, id_c, det_c, full_c = _metrics(cols, width_in)
    items = [(_wrap(i, id_c), _wrap(d, det_c)) for i, d in rows]
    packed, used = [], 0
    for it in items:
        n = len(it[0]) + len(it[1])
        if packed and used + n > max_lines:
            break
        packed.append(it); used += n
    columns = _split(packed, cols)
    rows_n = max(sum(len(a) + len(b) for a, b in col) for col in columns)
    foot = _wrap(footer, full_c)
    if len(foot) > FOOT_MAX:
        foot = foot[:FOOT_MAX]
        foot[-1] += " …"
    height_in = (1 + rows_n + len(foot)) * PANEL_FS * PANEL_LS / 72.0 + 0.30
    return {"header": header.replace("{n}", str(len(packed))), "columns": columns,
            "rows": rows_n, "n_shown": len(packed), "cols": cols,
            "footer": foot, "height_in": height_in}


# ---------------------------------------------------------------------------
# Rows from the state maps' own alert dicts
# ---------------------------------------------------------------------------
def _plural(n, one, many):
    """'1 office' / '2 offices' -- these headers count live data, so the
    singular case turns up on a quiet chart."""
    return f"{n} {one if n == 1 else many}"


def _rank(a):
    """Severity rank for ordering, borrowed from the shared table."""
    try:
        import wwa_overlay as _wwa
        return _wwa._SEVERITY_RANK.get(a.get("event", ""), 10)
    except Exception:
        return 10


def _id_line(a):
    """'Severe Thunderstorm Warning · KRAH SV.W #0038 · til 21:00Z'."""
    bits = [a.get("event", "") or "Unknown"]
    if a.get("id"):
        bits.append(a["id"])
    if a.get("expires"):
        bits.append(f"til {a['expires']}")
    return "  ·  ".join(b for b in bits if b)


def _detail_line(a):
    """Hazard wording first, then the areas -- a zone product can name thirty
    counties, and leading with that buries the line worth reading."""
    bits = []
    haz = a.get("hazard") or ""
    if haz:
        bits.append(haz)
    areas = a.get("areas") or a.get("affected_areas") or ""
    if areas:
        bits.append(" ".join(str(areas).split()))
    return "  ·  ".join(bits)


def _short_id(a):
    """'KRAH #0038' -- office + event number, for the roll-up."""
    if a.get("office") and a.get("etn"):
        return f"{a['office']} #{a['etn']}"
    return a.get("id") or a.get("office") or "(no id)"


def _digest_block(alerts, watches, title, limit=6, width_in=FIG_W_IN):
    """Per-product entries with full hazard wording, plus a roll-up naming every
    product that didn't fit."""
    ordered = sorted(alerts, key=lambda a: (-_rank(a), a.get("event", "")))
    # One VTEC event is often filed as several zone segments -- fold them.
    detail_src, by_key = [], {}
    for a in ordered:
        key = (a.get("event"), a.get("office"), a.get("etn")) if a.get("etn") else None
        if key and key in by_key:
            merged = by_key[key]
            extra = a.get("areas") or a.get("affected_areas") or ""
            if extra and extra not in (merged.get("areas") or ""):
                merged["areas"] = f"{merged.get('areas', '')}; {extra}".strip('; ')
            continue
        rec = dict(a)
        rec.setdefault("areas", rec.get("affected_areas", ""))
        detail_src.append(rec)
        if key:
            by_key[key] = rec
        if len(detail_src) >= limit:
            break
    rows = [(_id_line(a), _detail_line(a)) for a in detail_src]
    for w in watches:
        rows.append((f"{w['label']}  ·  WW #{w['number']}", w.get("hazard", "")))

    block = _block(title, rows, width_in=width_in)
    if not block:
        return None
    shown = {(a.get("event"), a.get("office"), a.get("etn"))
             for a in detail_src[:block["n_shown"]]}
    rest = [a for a in ordered
            if (a.get("event"), a.get("office"), a.get("etn")) not in shown]
    if not rest:
        block["header"] = (f"{title}  "
                           f"({_plural(block['n_shown'], 'product', 'products')}"
                           f" in view)")
        return block
    groups = {}
    for a in rest:
        ids = groups.setdefault(a.get("event", "?"), [])
        sid = _short_id(a)
        if sid not in ids:
            ids.append(sid)
    n_rolled = sum(len(v) for v in groups.values())
    foot = "also active — " + "   ·   ".join(
        f"{ev} ({len(ids)}): {', '.join(ids)}" for ev, ids in groups.items())
    total = block["n_shown"] + n_rolled
    return _block(f"{title}  ({_plural(total, 'product', 'products')} in view; "
                  f"{{n}} detailed, rest by id below)", rows, footer=foot,
                  width_in=width_in)


def _index_block(alerts, title, width_in=FIG_W_IN):
    """One entry per issuing office: its ICAO, then its products and issue
    numbers beneath it. Alphabetical -- it's a lookup table."""
    by = {}
    for a in alerts:
        by.setdefault(a.get("office") or "(no office)", {})[
            (a.get("event", "?"), a.get("etn", ""))] = True
    if not by:
        return None
    rows, n_products = [], 0
    for office in sorted(by):
        products = sorted(by[office], key=lambda k: (k[0], k[1]))
        n_products += len(products)
        rows.append((office, "\n".join(f"{ev} #{etn}" if etn else ev
                                       for ev, etn in products)))
    lines = sum(1 + len(v) for v in by.values())
    # Column count from the line count, capped by how many fit the canvas -- a
    # narrow state map (11.5in) can't carry six readable columns.
    cols = min(6, max(2, int(width_in / 3.0)), max(2, -(-lines // 14)))
    return _block(f"{title}  ({_plural(n_products, 'product', 'products')} · "
                  f"{_plural(len(rows), 'office', 'offices')})",
                  rows, cols=cols, max_lines=26 * cols, width_in=width_in)


def build_block(alerts, kind='conv', watches=(), state=""):
    """The plate SPEC for one state hazard chart -- its inputs, not its layout.

    Wrapping and sizing wait until render time, when the map's canvas WIDTH is
    known: the state canvases run from 11.5 to 18 inches wide, and a plate has
    to wrap to the map it will sit under. `kind` is 'conv' (digest + roll-up) or
    'nonconv' / 'advisory' (index by office). None when nothing is active."""
    alerts = list(alerts)
    if not alerts:
        return None
    label = {'conv': 'Active Convective Hazards',
             'nonconv': 'Active Watches & Warnings by WFO',
             'advisory': 'Active Advisories by WFO'}.get(kind, 'Active Hazards')
    if state:
        label = f"{state} · {label}"
    return {"kind": kind, "alerts": alerts, "watches": list(watches),
            "title": label}


def build_md_block(items, state=""):
    """The mesoscale-discussion plate spec: number + valid window, then the
    'Concerning' phrase and the full SUMMARY paragraph."""
    items = list(items)
    if not items:
        return None
    title = "Active Mesoscale Discussions"
    if state:
        title = f"{state} · {title}"
    return {"kind": "md", "items": items, "title": title}


def _layout(spec, width_in):
    """Lay a spec out for a plate `width_in` inches wide -> a sized block."""
    if not spec:
        return None
    kind, title = spec.get("kind"), spec.get("title", "Active Hazards")
    if kind == "md":
        rows = []
        for d in spec["items"]:
            tag = "MD" if d.get("kind") == "SPC MCD" else "MPD"
            win = f"{d.get('issued', '')}-{d.get('expires', '')}".strip("-")
            rows.append((f"{d.get('center', '')} {tag} #{d.get('num', '')}"
                         + (f"  ·  valid {win}" if win else ""),
                         "  ·  ".join(x for x in (d.get("concerning"),
                                                  d.get("summary")) if x)))
        return _block(f"{title}  "
                      f"({_plural(len(rows), 'discussion', 'discussions')} in view)",
                      rows, max_lines=PANEL_MAX_LINES + 8, width_in=width_in)
    if kind == "conv":
        return _digest_block(spec["alerts"], spec["watches"], title,
                             width_in=width_in)
    return _index_block(spec["alerts"], title, width_in=width_in)


# ---------------------------------------------------------------------------
# Render + compose
# ---------------------------------------------------------------------------
def render_strip(spec, dpi=300, facecolor='#0B1016', width_in=FIG_W_IN):
    """The plate as its own PNG strip, `width_in` inches wide at `dpi` -- laid
    out to that width so it matches the map it will hang under. Bytes, or None."""
    block = _layout(spec, width_in)
    if not block:
        return None
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt
    import matplotlib.patches as mpatches
    import matplotlib.patheffects as pe

    h_in = block["height_in"] + 2 * 0.06
    fig = plt.figure(figsize=(width_in, h_in), facecolor=facecolor)
    # Same anti-tamper textured background the map half carries, so the seam
    # between the two halves doesn't read as a paste-up.
    try:
        from fb_watermark import draw_dynamic_background
        draw_dynamic_background(fig, panels=None)
    except Exception:
        pass

    x0 = PAD_IN / width_in
    width = 1.0 - 2 * x0
    y0 = 0.06 / h_in
    h = block["height_in"] / h_in
    fig.add_artist(mpatches.FancyBboxPatch(
        (x0, y0), width, h, boxstyle='round,pad=0.004',
        transform=fig.transFigure, facecolor=BG, edgecolor=ACCENT,
        linewidth=1.4, alpha=0.92, zorder=2))

    fs = PANEL_FS
    line_h = fs * PANEL_LS / (h_in * 72.0)
    pad_x = 0.006
    top = y0 + h - 0.10 / h_in
    stroke = [pe.withStroke(linewidth=2.0, foreground='black')]
    fig.text(x0 + pad_x, top, block["header"], fontsize=fs + 0.8, color=ACCENT,
             fontweight='bold', va='top', ha='left', zorder=3,
             path_effects=stroke)
    col_w = (width - 2 * pad_x) / block["cols"]
    for c, column in enumerate(block["columns"]):
        x = x0 + pad_x + c * col_w
        y = top - line_h * 1.25
        for id_lines, detail_lines in column:
            for n, line in enumerate(id_lines):
                fig.text(x, y, f"▶ {line}" if n == 0 else f"   {line}",
                         fontsize=fs, color=TEXT, fontweight='bold', va='top',
                         ha='left', zorder=3, path_effects=stroke)
                y -= line_h
            for line in detail_lines:
                fig.text(x + 0.005, y, line, fontsize=fs - 0.4, color=DETAIL,
                         va='top', ha='left', zorder=3, path_effects=stroke)
                y -= line_h
    y = top - line_h * (1.25 + block["rows"])
    for line in block.get("footer") or []:
        fig.text(x0 + pad_x, y, line, fontsize=fs - 0.6, color=DIM, va='top',
                 ha='left', zorder=3, path_effects=stroke)
        y -= line_h

    buf = io.BytesIO()
    fig.savefig(buf, format='png', facecolor=fig.get_facecolor(), dpi=dpi)
    plt.close(fig)
    return buf.getvalue()


def compose(map_png, spec, dpi=300, facecolor='#0B1016', width_in=FIG_W_IN):
    """`map_png` bytes with the plate strip concatenated beneath. Returns the
    original bytes unchanged when there's nothing to draw or PIL is missing --
    the plate must never be able to cost a state map its render."""
    if not spec:
        return map_png
    try:
        from PIL import Image
        strip_png = render_strip(spec, dpi=dpi, facecolor=facecolor,
                                 width_in=width_in)
        # PIL wants a color STRING; callers hand us whatever matplotlib gave
        # them, which for fig.get_facecolor() is an RGBA tuple of floats.
        try:
            import matplotlib.colors as _mc
            facecolor = _mc.to_hex(facecolor)
        except Exception:
            facecolor = '#0B1016'
        if not strip_png:
            return map_png
        top = Image.open(io.BytesIO(map_png)).convert("RGB")
        bot = Image.open(io.BytesIO(strip_png)).convert("RGB")
        if bot.width != top.width:                 # dpi/rounding mismatch
            bot = bot.resize((top.width,
                              max(1, round(bot.height * top.width / bot.width))),
                             Image.LANCZOS)
        out = Image.new("RGB", (top.width, top.height + bot.height), facecolor)
        out.paste(top, (0, 0))
        out.paste(bot, (0, top.height))
        raw = io.BytesIO()
        out.save(raw, format="PNG")
        return raw.getvalue()
    except Exception as e:                          # never fatal
        try:
            import logging
            logging.warning(f"Hazard plate skipped: {e}")
        except Exception:
            pass
        return map_png

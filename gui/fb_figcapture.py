"""FrostByte — live-figure capture. The same render, handed over instead of filed.

A product's CLI path ends every chart the same way: draw it, `savefig` it to
`output/…`, `savefig` it again into a BytesIO, `plt.close(fig)`. That last call
is the seam this module rides on. Under capture, `close` hands the figure over
rather than destroying it, path-writes are skipped, and what the run leaves
behind is a list of live matplotlib Figures — the same objects the CLI would
have rasterized — which the GUI shows in its interactive viewer with pan, zoom
and the hover readouts.

WHY A SEAM AND NOT A REWRITE. weather_maps.py alone is fifteen thousand lines
with a dozen and a half save sites, and the OCONUS adapters repeat the shape
region by region. Threading a "don't save, give me the figure" flag through all
of them would be a large change to code that works, and every future product
would have to remember to honor it. Two patches around the run cost nothing and
cover every chart an engine can draw, including the ones written after this.

WHAT AN ENGINE HAS TO DO. Take an argv in `main` and add three lines:

    def render_interactive(argv):
        import fb_figcapture
        return fb_figcapture.run(main, argv)

The engine keeps ONE code path. An interactive render and a CLI render run the
exact same functions in the exact same order — this is deliberately not a
second rendering mode that can drift from the real one.

SCOPE OF THE PATCHES. Both are keyed to the calling thread and serialized by a
lock, so a capture can never swallow a figure the GUI itself is drawing (the
Skew-T pop-up renders on the UI thread) and two captures can't interleave. The
engine's OUTPUT_DIR is pointed at a scratch folder for the duration as a belt
to the savefig braces: a product that writes a sidecar with plain `open()`
lands it there instead of in the user's output tree.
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
import os
import threading

# One capture at a time per process: the patches are process-global, and the
# GUI runs interactive renders one at a time by design.
_lock = threading.Lock()


def _default_scratch():
    """Where a captured run's stray files go. Under the cache dir, beside the
    preview scratch the static runs use — an interactive render is a look, not
    a keep, so nothing it writes belongs in the output tree."""
    try:
        import fb_paths
        return os.path.join(fb_paths.CACHE_DIR, "preview", "_interactive")
    except Exception:
        return None


@contextlib.contextmanager
def paths_to_scratch(scratch_dir=None):
    """Point fb_paths' output root at the interactive scratch for the block.

    Wrap the engine IMPORT in this as well as the render: a product resolves
    its output folder at import time (`OUTPUT_DIR = fb_paths.output_dir()`) and
    creates it as a side effect, so merely importing one to look at a chart
    would leave an empty dated folder in the user's output tree.

    In-process only — every static job is a subprocess with its own fb_paths,
    untouched by this.
    """
    fbp = _fb_paths()
    if scratch_dir is None:
        scratch_dir = _default_scratch()
    orig = getattr(fbp, "OUTPUT_DIR", None) if fbp is not None else None
    try:
        if fbp is not None and scratch_dir:
            os.makedirs(scratch_dir, exist_ok=True)
            fbp.OUTPUT_DIR = scratch_dir
        else:
            orig = None
    except OSError:
        orig = None
    try:
        yield scratch_dir
    finally:
        if orig is not None:
            fbp.OUTPUT_DIR = orig


def run(main_fn, argv, scratch_dir=None):
    """Run `main_fn(argv)` with its figures captured; return them as Pages.

    `main_fn` is the engine's own `main(argv=None)`, so the interactive path and
    the command line dispatch identically. Returns [] when the run drew nothing
    (an SPC/WPC outlook product just downloads someone else's PNG) — the caller
    treats that as "no interactive form" and falls back to the static run.
    """
    if scratch_dir is None:
        scratch_dir = _default_scratch()
    import matplotlib.pyplot as plt
    from matplotlib.figure import Figure
    from matplotlib import _pylab_helpers
    from interactive_viewer import Page

    owner = threading.get_ident()
    figs = []                     # capture order == the order the CLI saves in
    titles = {}                   # id(fig) -> the header title it was given

    # Strip the print furniture for the duration. A saved PNG is a deliverable
    # and wants its banner plate, emblem, stamp, byline and tamper-evident
    # background; the same chart being read inside the app for ten seconds
    # wants the map. The title is already on the status line above it.
    #
    # Set HERE rather than in each engine because this is the one seam every
    # interactive render passes through -- every product gets it, including the
    # ones written after this, and no engine has to remember anything. Restored
    # in the finally below so a CLI run in the same process is unaffected.
    try:
        import fb_banner
    except Exception:
        fb_banner = None
    try:
        import fb_watermark
    except Exception:
        fb_watermark = None
    _lite_was = (getattr(fb_banner, "LITE", False),
                 getattr(fb_watermark, "LITE", False))

    with _lock:
        if fb_banner is not None:
            fb_banner.LITE = True
        if fb_watermark is not None:
            fb_watermark.LITE = True
        # Figures that were already open belong to someone else (a Skew-T
        # pop-up the user left up); the leftover sweep below must not take them.
        before = {id(m.canvas.figure)
                  for m in _pylab_helpers.Gcf.get_all_fig_managers()}
        orig_close = plt.close
        orig_savefig = Figure.savefig

        def _close(fig=None):
            """plt.close under capture: keep the figure, hand it over."""
            if (threading.get_ident() == owner and isinstance(fig, Figure)
                    and fig not in figs):
                figs.append(fig)
                # Drop pyplot's manager for it: without this every captured
                # figure stays registered for the life of the process, which
                # over a session of renders is a real leak. The Figure object
                # itself survives — `figs` holds it, and the viewer builds a
                # fresh canvas on it.
                try:
                    _pylab_helpers.Gcf.destroy_fig(fig)
                except Exception:
                    pass
                return
            return orig_close(fig)

        def _savefig(self, fname, *a, **kw):
            """Skip the writes that would make files; keep the ones that make
            bytes. The engines savefig to a path AND to a BytesIO the caller
            goes on to use, so only the path form is suppressed."""
            if (threading.get_ident() == owner
                    and isinstance(fname, (str, os.PathLike))):
                return None
            return orig_savefig(self, fname, *a, **kw)

        g = getattr(main_fn, "__globals__", {})

        # Two engine functions get wrapped, each wherever the engine can reach
        # it: its own globals (weather_maps defines both) and any module it
        # imported them from (`wm.draw_glass_map_header` / `wm.save_map_buf` in
        # every OCONUS adapter and forecast_maps).
        #
        #   draw_glass_map_header  names the chart. Without it every page comes
        #                          back "Figure 1" and the scaffolding filter
        #                          below has nothing to go on.
        #   save_map_buf           is the documented choke point for the OTHER
        #                          way a chart reaches disk: savefig into a
        #                          BytesIO, then write the bytes with open().
        #                          Suppressing savefig alone doesn't stop it —
        #                          measured, forecast_maps still wrote its PNG.
        def _wrap_header(orig):
            def _header(fig, title, *a, **kw):
                titles[id(fig)] = title
                return orig(fig, title, *a, **kw)
            return _header

        def _wrap_save_buf(orig):
            def _save_map_buf(buf, out_path, *a, **kw):
                if threading.get_ident() == owner:
                    return None            # the figure IS the deliverable here
                return orig(buf, out_path, *a, **kw)
            return _save_map_buf

        patched = []                       # [(namespace, name, original), …]
        for name, wrap in (("draw_glass_map_header", _wrap_header),
                           ("save_map_buf", _wrap_save_buf)):
            for ns in (g, *(vars(m) for m in _engine_modules(g, name))):
                fn = ns.get(name)
                if callable(fn) and not getattr(fn, "_fb_captured", False):
                    new = wrap(fn)
                    new._fb_captured = True
                    patched.append((ns, name, fn))
                    ns[name] = new

        # And the paths themselves. Products resolve their output folder at save
        # time through fb_paths, so pointing that at the scratch catches
        # everything the two wrappers above don't — the .geo.json sidecars, an
        # intermediate a product writes with plain open().
        #
        # OUTPUT_DIR is resolved once at import and then read as a module
        # global, so it has to be redirected in the same two places the
        # functions were: forecast_maps and every OCONUS adapter build their
        # paths from `wm.OUTPUT_DIR`, not their own.
        outs = []
        if scratch_dir:
            for ns in (g, *(vars(m) for m in _engine_modules(g, "OUTPUT_DIR"))):
                if "OUTPUT_DIR" in ns:
                    outs.append((ns, ns["OUTPUT_DIR"]))
                    ns["OUTPUT_DIR"] = scratch_dir

        plt.close = _close
        Figure.savefig = _savefig
        try:
            with paths_to_scratch(scratch_dir):
                main_fn(list(argv or []))
        finally:
            plt.close = orig_close
            Figure.savefig = orig_savefig
            for ns, name, fn in patched:
                ns[name] = fn
            for ns, val in outs:
                ns["OUTPUT_DIR"] = val
            # Put LITE back. Without this it leaks past the capture, and the
            # next chart SAVED from this process comes out stripped of the
            # banner, emblem and watermark it is supposed to carry -- a
            # deliverable quietly missing its identity, which is exactly the
            # thing the still-product theme exists to provide.
            if fb_banner is not None:
                fb_banner.LITE = _lite_was[0]
            if fb_watermark is not None:
                fb_watermark.LITE = _lite_was[1]

        # A figure the run drew but never closed is still a finished chart, so
        # sweep whatever this run left open (and only this run's — see
        # `before`), in creation order, rather than silently dropping it.
        for man in list(_pylab_helpers.Gcf.get_all_fig_managers()):
            fig = man.canvas.figure
            if id(fig) in before or fig in figs:
                continue
            figs.append(fig)
            try:
                _pylab_helpers.Gcf.destroy_fig(fig)
            except Exception:
                pass

    # Not every figure a run creates is a chart: rendering the emblem or a
    # measuring pass leaves small helper figures behind, and the CONUS surface
    # analysis hands back a 256 px one nobody wants to page through. The header
    # is the chokepoint every wm-family chart passes through, so when the run
    # drew any headers at all, those figures ARE the charts and the rest is
    # scaffolding. An engine that draws no headers keeps everything.
    charts = [f for f in figs if id(f) in titles]
    if charts:
        figs = charts

    for f in figs:
        _reclaim_header_space(f)

    return [Page(f, title=_title_for(f, titles, i)) for i, f in enumerate(figs)]


def _reclaim_header_space(fig):
    """Grow the map into the strip the banner would have occupied.

    Products reserve the top of the figure for the header at layout time -- the
    map rect is a fixed fraction like (0.085, 0.16, 0.855, 0.75), chosen so the
    banner has somewhere to go. With the banner suppressed (see fb_banner.LITE)
    that reservation becomes a bald strip, and the whole point of dropping the
    furniture was to spend those pixels on the map instead.

    Deliberately conservative, because these layouts are hand-tuned per product
    and a wrong guess is a broken chart rather than a slightly worse one:

      * only the largest axes on the figure moves -- the colorbar, the legend
        strip and any inset stay exactly where the product put them;
      * it only grows UP, never sideways, so an equal-aspect map keeps its
        framing and cartopy just re-centers it in a taller box;
      * it refuses if ANYTHING else on the figure sits in that strip, which is
        what protects a product that puts its legend or a second panel on top;
      * it refuses if there is less than 3% of the figure to reclaim, so a
        product that already fills the frame is left alone.

    Any failure leaves the figure untouched. A chart with a bald strip is a
    cosmetic problem; a chart with its map moved on top of its colorbar is not.
    """
    try:
        axes = [a for a in fig.axes if a.get_visible()]
        if not axes:
            return
        def _area(a):
            p = a.get_position()
            return p.width * p.height
        main = max(axes, key=_area)
        pos = main.get_position()
        free = 1.0 - pos.y1
        if free < 0.03:
            return
        top_band = pos.y1 + 0.005
        for other in axes:
            if other is main:
                continue
            if other.get_position().y1 > top_band:
                return                     # something lives up there
        # Leave room for the slim lite header (title + valid time + hairline).
        # fb_banner owns that number, so the two cannot drift apart and put the
        # title on top of the data.
        try:
            import fb_banner
            band = float(fb_banner.LITE_BAND)
        except Exception:
            band = 0.055
        top = 1.0 - band - 0.008
        if top <= pos.y1:
            return                         # nothing left to reclaim
        before = _drawn_frame(main)
        placed = [(a, a.get_position().frozen()) for a in axes if a is not main]
        main.set_position([pos.x0, pos.y0, pos.width, top - pos.y0])
        _carry_companions(main, placed, before, _drawn_frame(main))
    except Exception:
        pass


def _drawn_frame(ax):
    """Where `ax` actually draws: its box after the aspect lock has had its say.

    An equal-aspect map is drawn smaller than its box and centered in it, so
    the box alone does not say where the frame is -- and the frame is what
    everything beside the map was lined up against."""
    ax.apply_aspect()
    return ax.get_position(original=False).frozen()


def _carry_companions(main, placed, d0, d1):
    """Keep what flanked the map lined up with it after the reclaim.

    Growing the map's box only UP moves its frame too: cartopy re-centers an
    aspect-locked map in the taller box, so the frame rises by half the growth
    (more, if it was height-limited and gets bigger). A side colorbar that
    spanned the frame stayed put and ended up hanging below it -- the tropical
    ensembles' MSLP bar sat ~0.3" low against every map. So any axes whose
    vertical span was mostly within the old frame -- a bar beside it, an inset
    in it -- is carried from the old frame onto the new one. Furniture below or
    above the map (a horizontal colorbar, the legend strip) shares none of its
    height and stays exactly where the product put it.

    `placed` is every other axes with the position it had BEFORE the map
    moved. One that has already moved since is a twin (twinx/twiny share the
    map's box, and matplotlib moves the whole group) -- it went where the map
    went, and carrying it again would stretch it a second time and drag the
    map along with it (the shear chart's plot rode up into its header)."""
    if d0.height <= 0 or d0.width <= 0:
        return
    sy = d1.height / d0.height
    sx = d1.width / d0.width
    for other, p in placed:
        if any(abs(a - b) > 1e-9 for a, b in
               zip(other.get_position().bounds, p.bounds)):
            continue                        # moved with the map already
        if p.height <= 0:
            continue
        shared = min(p.y1, d0.y1) - max(p.y0, d0.y0)
        if shared < 0.5 * p.height:
            continue
        y0 = d1.y0 + (p.y0 - d0.y0) * sy
        h = p.height * sy
        if p.x1 <= d0.x0 + 1e-3:            # left of the map: keep its gap
            x0, w = p.x0 + (d1.x0 - d0.x0), p.width
        elif p.x0 >= d0.x1 - 1e-3:          # right of the map
            x0, w = p.x0 + (d1.x1 - d0.x1), p.width
        else:                               # on the map: ride its frame
            x0, w = d1.x0 + (p.x0 - d0.x0) * sx, p.width * sx
        other.set_position([x0, y0, w, h])


def _fb_paths():
    """fb_paths, if it is loaded. Never imports it — an engine that doesn't use
    it has nothing to redirect."""
    import sys
    return sys.modules.get("fb_paths")


def _engine_modules(engine_globals, attr):
    """Modules the engine imported that carry `attr`, i.e. the ones a
    `wm.<attr>(...)` call would land in. Read off the engine's own globals
    rather than scanning sys.modules — a capture should only ever reach into
    what the engine it is running actually uses."""
    import types
    seen, out = set(), []
    for val in list(engine_globals.values()):
        if (isinstance(val, types.ModuleType) and id(val) not in seen
                and hasattr(val, attr)):
            seen.add(id(val))
            out.append(val)
    return out


def _title_for(fig, titles, i):
    """Nav-bar label: the title the header was drawn with, else the figure's
    own suptitle, else its position in the run."""
    t = titles.get(id(fig))
    if t:
        return str(t)
    sup = getattr(fig, "_suptitle", None)
    if sup is not None:
        try:
            return sup.get_text() or f"Figure {i + 1}"
        except Exception:
            pass
    return f"Figure {i + 1}"

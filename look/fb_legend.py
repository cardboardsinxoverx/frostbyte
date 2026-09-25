#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Shared legend plumbing for the FrostByte suite.

Single job today: `attach_legend`, the fix for a double-draw that was baked
into every multi-legend map in the suite.

THE BUG
-------
Matplotlib's ``Axes.legend()`` stashes its result in ``ax.legend_``, and
``Axes.get_children()`` yields BOTH ``ax.legend_`` and everything in
``ax._children``. A second ``ax.legend()`` call re-points ``ax.legend_``, which
silently drops the first legend -- so the whole suite worked around it with::

    leg = ax.legend(...)
    ...
    ax.add_artist(leg)          # survive the next ax.legend() call

That workaround is correct about eviction and wrong about drawing: whichever
legend is still sitting in ``ax.legend_`` now appears in ``get_children()``
twice and is rendered twice, in the same place, on top of itself.

Nothing looks obviously broken -- it just quietly composites the legend over
itself. Translucent parts stop matching what the code asked for: a
``framealpha=0.85`` plate lands near-opaque, an ``alpha=0.55`` swatch darkens,
and every text path-effect stroke doubles up. Measured on a 0.5-alpha plate the
frame pixels shift by 64/255.

THE FIX
-------
Detach ``ax.legend_`` when it is the legend being attached, then add it as a
plain artist. One draw, at the opacity the caller actually specified, and still
immune to any later ``ax.legend()`` call -- the eviction-immunity the
``add_artist`` was there for in the first place.

Note this means ``ax.get_legend()`` returns None afterwards; the legend lives in
``ax.get_children()`` instead. Nothing in the suite reads ``get_legend()``.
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

__all__ = ["attach_legend"]


def attach_legend(ax, leg):
    """Attach `leg` to `ax` as a standalone artist, drawn exactly once.

    Drop-in replacement for ``ax.add_artist(leg)`` at any site that built `leg`
    with ``ax.legend(...)``. Safe to call on a legend that is NOT currently
    ``ax.legend_`` (a legend already displaced by a later ``ax.legend()`` call
    draws once already) -- the guard simply doesn't fire.

    Returns `leg` so it can be used inline.
    """
    try:
        if getattr(ax, "legend_", None) is leg:
            ax.legend_ = None
    except Exception:
        pass          # never let legend bookkeeping take a map down
    ax.add_artist(leg)
    return leg

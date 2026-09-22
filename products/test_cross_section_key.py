#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""cross_section: the key stays on the canvas, and the panels sit on a budget.

The chart is saved with bbox_inches='tight', so anything hanging past the
figure's right edge GROWS the saved image -- into a strip the anti-tamper
background cannot reach (fb_watermark paints its texture across [0, 1] in
figure coords, and the banner bleeds to the same edges). A key hung off the
panel therefore printed a flat, untextured band down the side of the chart.

What is pinned here is the deal the chart strikes with its canvas: the key
never crosses the right edge and never lands on the panel; the panel column
and its colorbar come in to meet it, at any key length, since the key grows a
row per hazard in the section; the bands between the panels are only as tall as
the chrome that goes in them; and the section's top edge leaves the run line
room to clear the house banner. No network anywhere; Agg only.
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
import matplotlib
matplotlib.use('Agg')

import cartopy.crs as ccrs
import matplotlib.pyplot as plt
import numpy as np
import pytest
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

import cross_section as cs
import fb_banner

# The key's rows, in the order generate_plot appends them. Slices of this list
# are the real keys: the first four are the always-on lines, the rest arrive
# with the hazards the section happens to carry.
ROWS = [
    ('line', '0°C Freezing Line'),
    ('line', 'Jet Core'),
    ('line', 'Tropopause (est.)'),
    ('line', 'Isentropes (θ, K)'),
    ('patch', 'Light Icing'),
    ('patch', 'Mod Icing'),
    ('patch', 'Sev Icing'),
    ('patch', 'Extreme CAT (Ellrod·Ri)'),
    ('patch', 'Severe CAT (Ellrod·Ri)'),
    ('patch', 'Mod CAT (Ellrod·Ri)'),
    ('patch', 'LL Wind Shear'),
    ('patch', 'Persistent Contrails'),
]

# A quiet section (lines only), the usual mid-latitude one, and everything at
# once -- the last is the widest key the chart can build.
KEYS = [2, 4, 7, 10, len(ROWS)]


def _handles(n):
    out = []
    for kind, label in ROWS[:n]:
        if kind == 'line':
            out.append(Line2D([0], [0], color='#00FFFF', label=label))
        else:
            out.append(Patch(facecolor='none', edgecolor='magenta',
                             hatch='...', label=label))
    return out


def _chart(n):
    """generate_plot's layout, minus the meteorology: same canvas, same grid,
    same colorbar, the same key placement and the same panel stack."""
    fig = plt.figure(figsize=cs.FIG_SIZE)
    ax1 = plt.subplot2grid((4, 4), (0, 0), rowspan=3, colspan=4)
    ax2 = plt.subplot2grid((4, 4), (3, 0), rowspan=1, colspan=4, sharex=ax1)
    ax_inset = plt.subplot2grid((4, 4), (3, 3), rowspan=1, colspan=1,
                                projection=ccrs.PlateCarree())
    ax_inset.set_global()
    mesh = ax1.contourf(np.arange(100).reshape(10, 10), levels=np.arange(0, 101, 10))
    cbar = fig.colorbar(mesh, ax=ax1, orientation='horizontal', pad=0.12,
                        aspect=60, shrink=1.0, extend='both')

    plt.subplots_adjust(right=cs.PANEL_RIGHT)
    anchor = cs.blended_transform_factory(fig.transFigure, ax1.transAxes)
    leg = ax1.legend(handles=_handles(n), loc='upper right',
                     bbox_to_anchor=(cs.KEY_RIGHT, 1.0), bbox_transform=anchor,
                     framealpha=0.9, facecolor='#2B2B2B', edgecolor='white',
                     fontsize=9, prop={'weight': 'bold'})
    key = cs.fit_panels_to_key(fig, ax1, leg, cbar)
    cs.stack_panels(fig, ax1, cbar, ax2, ax_inset, key)
    return fig, ax1, cbar, leg, ax2, ax_inset


def _key_box(fig, leg):
    fig.canvas.draw()
    return leg.get_window_extent().transformed(fig.transFigure.inverted())


@pytest.mark.parametrize("rows", KEYS)
def test_key_stays_on_the_canvas(rows):
    """Nothing past the right edge -- the whole point. Measured off the FIGURE's
    tight bbox, which is what savefig(bbox_inches='tight') crops to."""
    fig, ax1, cbar, leg, ax2, ax_inset = _chart(rows)
    fig.canvas.draw()
    tight = fig.get_tightbbox(fig.canvas.get_renderer())   # inches
    assert tight.x1 <= fig.get_size_inches()[0] + 1e-6
    assert _key_box(fig, leg).x1 <= 1.0
    plt.close(fig)


@pytest.mark.parametrize("rows", KEYS)
def test_key_clears_the_panel(rows):
    """It rides in the margin beside the section, never over it."""
    fig, ax1, cbar, leg, ax2, ax_inset = _chart(rows)
    assert _key_box(fig, leg).x0 >= ax1.get_position().x1
    plt.close(fig)


@pytest.mark.parametrize("rows", KEYS)
def test_panel_gives_up_only_what_the_key_needs(rows):
    """The panel is never wider than its nominal box, and never pulled in
    further than the key's own width plus the gap."""
    fig, ax1, cbar, leg, ax2, ax_inset = _chart(rows)
    right = ax1.get_position().x1
    assert right <= cs.PANEL_RIGHT + 1e-6
    assert right == pytest.approx(min(cs.PANEL_RIGHT,
                                      _key_box(fig, leg).x0 - cs.KEY_GAP), abs=2e-3)
    plt.close(fig)


@pytest.mark.parametrize("rows", KEYS)
def test_colorbar_tracks_the_panel(rows):
    """fig.colorbar(ax=...) sizes itself off the axes box as it stood at
    creation time, so a panel that moves afterwards leaves it behind."""
    fig, ax1, cbar, leg, ax2, ax_inset = _chart(rows)
    pos, cb = ax1.get_position(), cbar.ax.get_position()
    assert cb.x0 == pytest.approx(pos.x0, abs=1e-6)
    assert cb.x1 == pytest.approx(pos.x1, abs=1e-6)
    plt.close(fig)


def test_a_longer_key_costs_the_panel_width():
    """The fit is measured, not assumed: every hazard present is another row,
    and the CAT labels are the longest strings on the figure."""
    widths = []
    for rows in KEYS:
        fig, ax1, cbar, leg, ax2, ax_inset = _chart(rows)
        widths.append(ax1.get_position().width)
        plt.close(fig)
    assert widths == sorted(widths, reverse=True)
    assert widths[0] > widths[-1]


# --- The panel stack ------------------------------------------------------

def test_run_line_clears_the_banner():
    """The section carries the model-run line as its axes title, and the banner
    is drawn afterwards off the section's own top edge. Without an allowance for
    the title in between, the banner painted over it."""
    fig, ax1, cbar, leg, ax2, ax_inset = _chart(len(ROWS))
    fh = fig.get_size_inches()[1]
    banner_bottom = fh - fb_banner.default_h_in(fig)       # inches from the foot
    title_top = ax1.get_position().y1 * fh + cs.TITLE_IN
    assert title_top <= banner_bottom
    assert banner_bottom - title_top == pytest.approx(cs.BANNER_GAP_IN, abs=1e-6)
    plt.close(fig)


def test_bands_between_the_panels_are_only_as_tall_as_their_chrome():
    """No dead background left in the stack: what separates the panels is the
    tick labels, the colorbar and its label, and nothing else."""
    fig, ax1, cbar, leg, ax2, ax_inset = _chart(len(ROWS))
    fh = fig.get_size_inches()[1]
    sect, cb, shear = (a.get_position() for a in (ax1, cbar.ax, ax2))
    assert (sect.y0 - cb.y1) * fh == pytest.approx(cs.TICKLABELS_IN, abs=1e-6)
    assert (cb.y1 - cb.y0) * fh == pytest.approx(cs.CBAR_IN, abs=1e-6)
    assert (cb.y0 - shear.y1) * fh == pytest.approx(cs.CBAR_LABEL_IN, abs=1e-6)
    assert shear.y0 * fh == pytest.approx(
        cs.FOOTER_IN + cs.AXIS_LABEL_IN + cs.TICKLABELS_IN, abs=1e-6)
    plt.close(fig)


def test_the_two_panels_share_a_distance_axis():
    """They share the x DATA axis, so they have to share the box that draws it
    -- otherwise the shear trace plots the same nautical miles at a different
    scale from the section right above it."""
    fig, ax1, cbar, leg, ax2, ax_inset = _chart(len(ROWS))
    sect, shear = ax1.get_position(), ax2.get_position()
    assert shear.x0 == pytest.approx(sect.x0, abs=1e-6)
    assert shear.x1 == pytest.approx(sect.x1, abs=1e-6)
    plt.close(fig)


@pytest.mark.parametrize("rows", KEYS)
def test_the_track_inset_sits_under_the_key(rows):
    """The margin the key opens up runs the height of the chart; the inset goes
    in it rather than taking a quarter of the shear panel's width."""
    fig, ax1, cbar, leg, ax2, ax_inset = _chart(rows)
    key, inset = _key_box(fig, leg), ax_inset.get_position()
    assert inset.x0 >= ax1.get_position().x1        # out of the panel column
    assert inset.x1 <= 1.0                          # and still on the canvas
    assert inset.x0 == pytest.approx(key.x0, abs=1e-6)
    assert inset.y1 <= key.y0                       # below the key, never under it
    plt.close(fig)

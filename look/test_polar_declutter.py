"""fb_polar_declutter on a bare polar disc -- no data, no network.

Evan, 2026-09-21, on the Arctic 300 mb jet chart: "fix the collisions".
Jet tags stacked (place_map_label dodges in degrees, and a degree of
longitude is nothing near the pole), contour labels sat outside the circle
on the rim labels and in the header, and the key covered the rim."""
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
matplotlib.use("Agg")
import matplotlib.path as mpath
import matplotlib.pyplot as plt
import numpy as np
import cartopy.crs as ccrs

import fb_polar_declutter as d


def _disc():
    fig = plt.figure(figsize=(8, 8))
    ax = fig.add_axes([0.05, 0.1, 0.9, 0.8], projection=ccrs.NorthPolarStereo())
    ax.set_extent([-180, 180, 50, 90], ccrs.PlateCarree())
    t = np.linspace(0, 2 * np.pi, 120)
    ax.set_boundary(mpath.Path(np.vstack([np.sin(t), np.cos(t)]).T * 0.5 + 0.5),
                    transform=ax.transAxes)
    ax.apply_aspect()
    return fig, ax


def _overlap(a, b):
    return (min(a.x1, b.x1) > max(a.x0, b.x0)
            and min(a.y1, b.y1) > max(a.y0, b.y0))


def test_tags_at_one_point_do_not_stack():
    fig, ax = _disc()
    items = [(20.0 + i, 75.0, f"PFJ {100 + i} kt", "orange", None) for i in range(4)]
    tags = d.place_tags(ax, items)
    r = fig.canvas.get_renderer()
    boxes = [t.get_window_extent(r) for t in tags]
    assert len(tags) == 4
    assert not any(_overlap(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:])
    plt.close(fig)


def test_a_core_on_the_rim_gets_no_tag():
    """Its star is clipped by the circle; a tag moved inward names nothing."""
    fig, ax = _disc()
    assert d.place_tags(ax, [(45.0, 50.2, "PFJ 87 kt", "orange", None)]) == []
    plt.close(fig)


def test_contour_labels_off_the_disc_are_hidden():
    fig, ax = _disc()
    lon, lat = np.meshgrid(np.linspace(-180, 180, 181), np.linspace(40, 90, 51))
    cs = ax.contour(lon, lat, lon + lat, levels=12, transform=ccrs.PlateCarree())
    ax.clabel(cs, fmt="%d")
    d.drop_stray_labels(ax)
    fig.canvas.draw()
    r = fig.canvas.get_renderer()
    b = ax.get_window_extent(r)
    cx, cy, rad = (b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2, b.width / 2
    shown = [t for t in cs.labelTexts if t.get_visible()]
    assert shown, "every label was dropped"
    for t in shown:
        e = t.get_window_extent(r)
        far = max(np.hypot(x - cx, y - cy) for x in (e.x0, e.x1) for y in (e.y0, e.y1))
        assert far <= rad, f"{t.get_text()!r} runs {far - rad:.0f} px off the disc"
    plt.close(fig)


def test_a_station_name_yields_to_a_tag():
    fig, ax = _disc()
    d.place_tags(ax, [(0.0, 80.0, "PFJ 120 kt", "orange", None)])
    tag = ax._fb_tags[0]
    name = ax.annotate("Somewhere", xy=(0, 0), xycoords=ax.transAxes)
    name.set_position(tag.get_position())
    name.xy, name.xycoords = tag.xy, tag.xycoords
    name.set_anncoords(tag.anncoords)
    name.xyann = tag.xyann
    assert d.drop_stray_labels(ax, [name]) >= 1 and not name.get_visible()
    plt.close(fig)

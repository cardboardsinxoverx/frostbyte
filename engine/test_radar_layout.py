"""The radar plate's bottom margin: the hazard key's band, and what it must not
disturb."""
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
import radar_mrms


def test_wwa_band_sits_under_the_map_at_the_map_s_width():
    """The key is a strip between the image and the colorbar, exactly as wide as
    the radar map — not a panel parked on Nevada, covering the ground it is
    describing."""
    rect, box = radar_mrms.wwa_map_layout(True)
    x0, bottom, w, h = rect
    bx, by, bw, bh = box

    assert (bx, bw) == (x0, w)                  # the map's own width, exactly
    assert by + bh <= bottom                    # entirely below the map
    assert by >= 0.0                            # and on the canvas
    # Clear air between the two, so the key doesn't tie the map frame.
    assert abs((bottom - (by + bh)) - radar_mrms.WWA_BAND_GAP) < 1e-9


def test_wwa_band_leaves_every_other_margin_alone():
    """The band comes out of the map's HEIGHT FRACTION, so fig_h (computed from
    that fraction) grows and the map keeps its aspect and its top edge. A frame
    rendered with --no-wwa has to lay out exactly as it always did."""
    with_band, box = radar_mrms.wwa_map_layout(True)
    without, none_box = radar_mrms.wwa_map_layout(False)
    assert none_box is None

    # Same top edge: the header above is untouched.
    assert abs((with_band[1] + with_band[3]) - (without[1] + without[3])) < 1e-9
    # Same left edge and width.
    assert with_band[0] == without[0] and with_band[2] == without[2]
    # --no-wwa is the original geometry, unchanged.
    assert without == [(1 - radar_mrms.MAP_FRAC_W) / 2, radar_mrms.MAP_BOTTOM,
                       radar_mrms.MAP_FRAC_W, radar_mrms.MAP_FRAC_H]
    # The band is real room, not a relabelling of the old gap.
    assert abs((with_band[1] - without[1]) - radar_mrms.WWA_BAND_FRAC) < 1e-9
    assert abs((without[3] - with_band[3]) - radar_mrms.WWA_BAND_FRAC) < 1e-9


def test_wwa_band_clears_the_colorbar():
    """The colorbar sits at y=0.045, height 0.020 — the key must land above it
    or the two overlap on every warned frame."""
    _rect, box = radar_mrms.wwa_map_layout(True)
    assert box[1] > 0.045 + 0.020

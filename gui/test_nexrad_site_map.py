"""The NEXRAD site map: every radar on the Level III feed can be reached.

The Radar page's map button opens NexradSiteMapDialog on the region that holds
the site on screen, and a site no region holds is a dead end twice over: the
dialog opens on CONUS with nothing lit, and no region in the combo draws that
dot. PACG (Sitka) sat east of Alaska's box, and the two Korea sites (RKJK, the
one the rail offers, and RKSG) had no region at all.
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
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication                    # noqa: E402

import sector_map as SM                                     # noqa: E402
from nexrad_sites import SITES                              # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])


def _inside(box, lat, lon):
    x0, x1, y0, y1 = box
    return x0 <= lon <= x1 and y0 <= lat <= y1


def test_every_site_on_the_feed_sits_in_a_region():
    regions = SM.NexradSiteMapDialog.REGIONS
    homeless = [icao for icao, (_c, _s, lat, lon) in SITES.items()
                if not any(_inside(b, lat, lon) for b in regions.values())]
    assert homeless == []


def test_the_regions_do_not_claim_a_site_twice():
    regions = SM.NexradSiteMapDialog.REGIONS
    twice = [icao for icao, (_c, _s, lat, lon) in SITES.items()
             if sum(_inside(b, lat, lon) for b in regions.values()) > 1]
    assert twice == []


def test_the_dialog_opens_on_the_site_on_screen_with_it_lit():
    for icao, region in (("RKJK", "Korea"), ("RKSG", "Korea"),
                         ("PACG", "Alaska"), ("KFFC", "CONUS")):
        dlg = SM.NexradSiteMapDialog(current=icao)
        try:
            assert dlg.region_combo.currentText() == region, icao
            dot = dlg.live_dots.get(icao)
            assert dot is not None, icao
            assert dot.note == "on screen now"
        finally:
            dlg.deleteLater()

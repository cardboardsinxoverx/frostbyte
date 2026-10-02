"""A storm floater is aimed by pointing at the storm.

The floater sector has no fixed box, so picking it used to leave the map
saying "no fixed box on this map" while the rail asked for a basin and a storm
id. The sector map now locates every active system itself (sat.
live_storm_sectors, off-thread) and draws the floater's +/- box on each one:
hover lights it, a click picks the floater SECTOR and carries the storm to the
card, and the map drills into the storm's own frame the way it does for a
GOES meso footprint.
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
import pytest
from PyQt6.QtWidgets import QApplication

import sector_map
from sector_map import StormFootprintItem, storm_matches

app = QApplication.instance() or QApplication(["frostbyte-tests"])
_kept = []          # see test_map_hover.py: never collect a panel mid-render

_FLOATER = "Storm Floater (raw-band Vis/IR/WV)"
_SATS = {"Himawari-9": {"pos": "", "prods": {2: "GeoColor"}, "sectors": {
    _FLOATER: "himawari_raw_floater",
    "Full Disk (raw-band IR/WV)": "himawari_raw",
    "Northern Hemisphere": "himawari_nh",
    "W. Pacific": "himawari_wpac", "Japan": "himawari_japan",
    "Philippines": "himawari_philippines",
    "Australia": "himawari_australia",
}}}


def _full_label(btn):
    """What a sector row SAYS, before the column's width cuts it with "…"
    (SideButton elides to fit and keeps the whole label for its tooltip)."""
    return getattr(btn, "_raw_text", None) or btn.text()


def _storm(sid, name, desig, lat, lon180, basin, kind="cyclone", vmax=65.0):
    return {"id": sid, "name": name, "desig": desig, "kind": kind,
            "lat": lat, "lon": lon180 % 360.0, "lon180": lon180, "vmax": vmax,
            "box": [lon180 - 7.5, lon180 + 7.5, lat - 7.5, lat + 7.5],
            "basin": basin, "valid": "18:00Z", "dr_h": 2.4}


_DUJUAN = _storm("WP242026", "DUJUAN", "24W", 26.4, 140.2, "wpac")
_DATELINE = _storm("CP012026", "EMA", "01C", 15.0, -170.0, "cpac")
_ATLANTIC = _storm("AL992026", "99L", "99L", 33.4, -33.6, "atlantic",
                   kind="invest", vmax=25.0)


@pytest.fixture
def sat():
    picks = []
    p = sector_map.SatSectorMapPanel(None, _SATS, "Himawari-9",
                                     on_picked=picks.append)
    p.picks = picks
    p._live = True
    p._pend.clear()
    for name in ("_start_imagery", "_show_selected", "_refresh_imagery",
                 "_start_meso_fetch", "_start_storm_fetch"):
        setattr(p, name, lambda *a, **k: None)
    _kept.append(p)
    p.show()
    app.processEvents()
    p._on_storms_ready("", [_DUJUAN, _DATELINE, _ATLANTIC])
    return p


def _items(p):
    return [it for it in p.scene.items() if isinstance(it, StormFootprintItem)]


def test_only_storms_on_this_disk_get_a_box(sat):
    ids = {it.storm["id"] for it in _items(sat)}
    assert ids == {"WP242026", "CP012026"}       # the Atlantic invest is not


def test_a_storm_past_the_dateline_lands_in_the_panels_own_frame(sat):
    """Himawari's map runs 80..200, so 170W has to be drawn at 190."""
    box = sat._storm_boxes["himawari_raw_floater@CP012026"][0]
    assert box[:2] == [182.5, 197.5]
    pe = sat._geo_panel.extent
    assert pe[0] <= box[0] and box[1] <= pe[1] + 7.5


def test_each_storm_gets_a_row_and_the_floater_row_counts_them(sat):
    rows = [k for k in sat._side_buttons if "@" in k]
    assert set(rows) == set(sat._storm_boxes)
    assert "2 storms on this map" in _full_label(sat._side_buttons[
        "himawari_raw_floater"])


def test_a_click_picks_the_sector_carries_the_storm_and_drills_in(sat):
    item = sat._box_item("himawari_raw_floater@WP242026")
    item.activate()
    info = sat.picks[-1]
    assert info["key"] == "himawari_raw_floater" and info["label"] == _FLOATER
    assert info["storm"]["id"] == "WP242026"
    assert sat.picked_storm is None                      # reset after the pick
    assert sat._zoom[0] == "himawari_raw_floater@WP242026"
    assert sat._zoom[1] == "DUJUAN (24W) floater"
    assert sat._zoom[2] == sat._zoom[2][:4] and sat._zoom[2][0] == pytest.approx(132.7)
    assert "18:00Z fix" in sat._cap_note


def test_a_card_resync_does_not_pop_the_storm_frame(sat):
    """Every product change re-syncs the floater sector through show_sector;
    the storm's frame is the page that shows it."""
    sat._box_item("himawari_raw_floater@WP242026").activate()
    sat.sync(bird="Himawari-9", key="himawari_raw_floater", label=_FLOATER,
             storm="WP242026")
    assert sat._zoom is not None
    sat._rebuild()                                  # and a rebuild keeps it too
    assert sat._zoom is not None


def test_the_aimed_storm_wears_the_selection_and_the_caption(sat):
    sat.sync(bird="Himawari-9", key="himawari_raw_floater", label=_FLOATER,
             storm="24W")
    lit = {it.storm["id"]: it.selected for it in _items(sat)}
    assert lit == {"WP242026": True, "CP012026": False}
    assert sat._cap_note.startswith("DUJUAN (24W) floater")
    assert "no fixed box" not in sat._cap_note


def test_with_no_storm_aimed_the_caption_says_how(sat):
    sat.sync(bird="Himawari-9", key="himawari_raw_floater", label=_FLOATER)
    assert "2 active storms on this map" in sat._cap_note


def test_storms_ride_the_region_views_under_the_small_sectors(sat):
    """On the index a storm beats the region tile it sits on; inside a region
    it stacks by area, or a 15-degree box would bury every island sector."""
    assert all(it.zValue() > 2e5 for it in _items(sat))
    region = sat.region_of("himawari_japan")
    assert region
    sat.enter_region(region)
    here = _items(sat)
    assert here and all(it.zValue() < 2e5 for it in here)


def test_a_failed_locator_draws_nothing_and_says_so(sat):
    heard = []
    sat.storms_located_cb = heard.append
    sat._on_storms_ready("", {"_error": "no route"})
    assert heard == [False] and not _items(sat)
    sat.sync(bird="Himawari-9", key="himawari_raw_floater", label=_FLOATER)
    assert "could not be reached" in sat._cap_note


def test_storm_matches_is_exact_on_id_designation_or_name():
    assert storm_matches(_DUJUAN, "wp242026")
    assert storm_matches(_DUJUAN, "24W") and storm_matches(_DUJUAN, "Dujuan")
    assert not storm_matches(_DUJUAN, "24") and not storm_matches(_DUJUAN, "")


def test_a_storm_is_called_by_its_name_td_number_or_invest_number():
    """The satellite caption and data bar name a storm floater by the storm
    alone: the b-decks spell an unnamed depression's number out ('SEVENTEEN',
    truncated 'SEVENTEE'), and that is not a name."""
    label = sector_map.storm_short_label
    assert label(_DUJUAN) == "DUJUAN"
    assert label(_ATLANTIC) == "Invest 99L"
    for raw in ("SEVENTEEN", "SEVENTEE", "SEVENTEEN-E", "17E", ""):
        assert label(_storm("EP172026", raw, "17E", 15.5, -101.7,
                            "epac")) == "TD 17E"
    assert label(_storm("EP092026", "IONE", "09E", 15.0, -120.0,
                        "epac")) == "IONE"


def test_the_drilled_in_storm_rides_behind_the_bird(sat):
    it = next(i for i in _items(sat) if i.storm["id"] == "WP242026")
    assert sat.enter_zoom(it.key)
    assert sat._view_label("Himawari-9") == "DUJUAN"
    sat.exit_zoom()
    assert sat._view_label("Himawari-9") != "DUJUAN"


def test_a_footprint_past_the_frames_edge_does_not_shrink_the_map(sat):
    """Rachel (18E) at 19N under the CONUS page: her 15-degree box hung six
    degrees below the frame, and because the fit measures every item on the
    scene the next refit letterboxed the whole map to make room for a box
    that is hidden until hovered. The drawn footprint stops at the frame;
    the floater still fetches the whole box."""
    panel = sat._geo_panel
    pe = panel.extent
    low = _storm("WP992026", "EDGE", "99W", pe[2] + 1.5, 140.0, "wpac")
    sat._on_storms_ready("", [low])
    frame = panel.scene_rect()
    items = _items(sat)
    assert len(items) == 1
    assert frame.contains(items[0].rect())
    assert sat._storm_boxes["himawari_raw_floater@WP992026"][0][2] \
        == pytest.approx(pe[2] + 1.5 - 7.5)
    sat.view.fit_all()
    fitted = sat.view._framed_rect()
    assert fitted.bottom() <= frame.bottom() + sat.view._FIT_MARGIN + 16

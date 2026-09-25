"""The Satellite & Radar tab is COD's two-column page: one rail, then picture.

WHAT THIS PINS. College of DuPage's satrad page is #navigation at a fixed
250px on the left and #display taking the whole remaining ~80%, with the
imagery filling 100% of that. Ours used to be the other shape — a full-width
card stacked ON TOP of the map — so the picture paid ~150px of height for
controls before it started, and a full disk (square, so height-bound) came out
about a quarter of the width of the window it was sitting in.

So: every control in the rail, and the map gets both axes of everything else.
The sector list is part of "every control", which is why it moves out from
beside the map — a map with a rail on each side is the one layout worse than
either. The panel still owns the list; only the widget moves.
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
import json
import os

from PyQt6.QtCore import QTimer, QEventLoop
from PyQt6.QtGui import QShowEvent
from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLabel,
                             QPushButton, QWidget)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui                                            # noqa: E402
import sector_map                                                # noqa: E402
from frostbyte_gui import FlowLayout                             # noqa: E402
import sat                                                       # noqa: E402

# No b-deck read from a rail test. The storm floater's locator is a live
# network fetch on a daemon thread; one still running when pytest exited took
# the interpreter down with it (exit 139 after 31 passes, twice on CI), and
# one landing mid-test could overwrite the _storm_data a test set itself.
sat.live_storm_sectors = lambda *a, **k: []
# The same goes for the Mesoscale Floater locator: sector_map's
# _start_meso_fetch walks S3 for the live meso boxes on a daemon thread, and
# one still inside HDF5 at exit segfaulted in H5FD_fileobj_close after all 31
# passed (the b-deck stub above did not cover it; 2026-09-25).
sat.live_meso_sectors = lambda *a, **k: {f"meso{m}": {"available": False}
                                         for m in (1, 2)}

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_win = None


def _settle(ms=250):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def window():
    """The main window, built once and shared — it costs seconds to build."""
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _win.resize(1920, 1080)
        _settle(1500)      # the sub-tabs and their cards finish wiring up here
    return _win


# --- the two columns -------------------------------------------------------
def test_the_map_gets_everything_the_rail_does_not():
    win = window()
    for rail, panel in ((win.sat_rail, win.sat_map_panel),
                        (win.radar_rail, win.radar_map_panel)):
        page = rail.parentWidget()
        lay = page.layout()
        assert isinstance(lay, QHBoxLayout), "not a two-column page"
        assert lay.indexOf(rail) < lay.indexOf(panel), "rail is not on the left"
        # The rail is the only fixed thing; the map takes the stretch.
        assert rail.minimumWidth() == rail.maximumWidth() == win._RAIL_W
        assert lay.stretch(lay.indexOf(panel)) == 1
        assert lay.stretch(lay.indexOf(rail)) == 0


def test_nothing_in_the_rail_is_wider_than_the_rail():
    """The cards were built for the full width of a tab — the satellite product
    combo alone is pinned to 260px, wider than COD's whole rail. A fixed width
    that large drags the scroll area out past its own frame."""
    win = window()
    usable = win._RAIL_W - 28
    for card in (win.sat_card, win.radar_card):
        for w in [card] + card.findChildren(QWidget):
            assert w.minimumWidth() <= usable, (card.objectName(), w, w.minimumWidth())


# --- the sector list moved ------------------------------------------------
def test_the_sector_list_lives_in_the_rail():
    win = window()
    for rail, panel in ((win.sat_rail, win.sat_map_panel),
                        (win.radar_rail, win.radar_map_panel)):
        assert panel._side_host is not None, "list is still beside the map"
        assert panel._side_host is rail.widget().layout()
        # ...and the panel still owns it: the rows are the same layout every
        # fill/highlight/teardown path already writes to.
        assert panel._side_wrap.layout() is panel.side_box


def test_popping_out_takes_the_list_and_putting_back_returns_it():
    """A window has no rail to borrow from. And it has to come back to the slot
    it left — appended, it would land under the rail's trailing stretch."""
    win = window()
    p = win.sat_map_panel
    rail_lay = p._side_host
    slot = p._side_index

    p.set_popped_out(True)
    _settle(50)
    assert p._side_host is None, "list stayed in the rail the map left"
    assert p.side_scroll.isVisible()

    p.set_popped_out(False)
    _settle(50)
    assert p._side_host is rail_lay
    assert p._side_index == slot


# --- the wrapping row ------------------------------------------------------
def _flow(width, *widths):
    host = QWidget()
    lay = FlowLayout(host, spacing=4)
    lay.setContentsMargins(0, 0, 0, 0)
    for w in widths:
        lab = QLabel("x", host)
        lab.setFixedSize(w, 20)
        lay.addWidget(lab)
    host.resize(width, lay.heightForWidth(width))
    return host, lay


def test_the_render_is_the_simple_picture_every_time():
    """The rail had a Style dropdown — TV's plate or the plain picture — and
    it is gone: the plain picture IS the satellite product now, so --style
    simple rides every Generate rather than being asked for.

    (It used to have to ride the animation path too, so a loop did not come
    out as a dozen banners flashing past; the rail makes stills only now — the
    loop is the map player's ▶ Loop, which draws what is on screen and needs
    no flag.)"""
    win = window()
    assert not hasattr(win, "sat_style"), "the Style picker came back"
    assert win._selected_sat_style() == "simple"

    launched = []
    real_spawn = win._spawn_job
    win._spawn_job = lambda cmd, *a, **k: launched.append([str(c) for c in cmd])
    try:
        win.on_run_sat()
        cmd = launched[-1]
        assert cmd[cmd.index("--style") + 1] == "simple"
        # ...and it is the still path, every time: no rail dial can turn a
        # Generate into a render job for a loop any more.
        assert "--frames" not in cmd and "--fps" not in cmd
    finally:
        win._spawn_job = real_spawn


def test_a_floater_is_drawn_from_our_own_tiles():
    """The Source picker is gone too. Auto and TC Real-Time both handed back
    RAMMB's pre-rendered frame, which can carry neither GLM (there is nothing
    to draw flashes onto but a JPEG) nor the simple look (there is no plain
    version of somebody else's plate)."""
    win = window()
    assert not hasattr(win, "sat_source"), "the Source picker came back"
    assert win._selected_source() == "slider"


def test_a_row_that_does_not_fit_wraps_instead_of_squeezing():
    _, lay = _flow(100, 60, 60)
    one_line, two_lines = 20, 20 + 4 + 20
    assert lay.heightForWidth(200) == one_line
    assert lay.heightForWidth(100) == two_lines


def test_a_stretch_is_dropped():
    """addStretch in a row that wraps has nothing to stretch against; kept, it
    would leave a phantom gap mid-line."""
    host = QWidget()
    lay = FlowLayout(host)
    lay.addWidget(QLabel("a", host))
    lay.addStretch(1)
    lay.addWidget(QLabel("b", host))
    assert lay.count() == 2


def test_a_caption_starts_its_line():
    """"Sector" labels the combo AFTER it. Flowed purely by width it landed on
    the end of the previous line — "0.0°, 75.2°W geostationary  Sector" read as
    one phrase about the satellite's position."""
    host, lay = _flow(200, 40, 40)
    assert lay.heightForWidth(200) == 20            # both fit on one line
    lay.set_break_before(lay.itemAt(1).widget())
    assert lay.heightForWidth(200) == 20 + lay.spacing() + 20


# --- the globe loop's third dial ------------------------------------------
def _band(win, text):
    """The rail's COD-style band label with this text, and its index in the
    satellite card's own column."""
    card = win.sat_card
    for lab in card.findChildren(QLabel):
        if lab.text() == text:
            return lab, card.layout().indexOf(lab)
    raise AssertionError("no %r band in the satellite rail" % text)


def test_the_rail_carries_an_animation_speed_row():
    """Evan asked for the globe's loop to be "like the flat loop player,
    with the settings in the rail", so the speed control is that player's
    own -- a minus, the number, a plus -- and it sits under the two dials
    that decide what the loop CONTAINS, because it is the one that decides
    only how fast what is already there goes past.

    QPushButtons and a QLabel on purpose: picker-state round-trips combos,
    checkboxes and line edits by layout path, so this row adds no saved
    paths and settings.json's satrad_loop_fps is its whole persistence. A
    QLineEdit here would enroll itself in that state by accident.

    The three of them ride in a plain box of their own inside the flow row.
    Loose on the row they came out stacked one per line, because the rail
    fit pass relaxes every widget on a flow row to the column's width and a
    word-wrapped label between two buttons is enough to make that stick."""
    win = window()
    _, interval = _band(win, "Choose Frame Interval:")
    speed, at = _band(win, "Choose Animation Speed:")
    assert at > interval, "the speed row landed above the dials it follows"

    pod = win._loop_fps_label.parentWidget()
    assert win.sat_card.layout().indexOf(pod.parentWidget()) == at + 1, \
        "the − / + row is not under its own band"
    kids = [w for w in (pod.layout().itemAt(i).widget()
                        for i in range(pod.layout().count())) if w is not None]
    assert [k.text() for k in kids] == ["−", win._loop_fps_label.text(), "+"]
    assert kids[1] is win._loop_fps_label
    assert win._loop_fps_label.minimumWidth() >= 52, \
        "the number is free to jump the buttons around as it changes width"
    for k in kids:
        assert "Frames per second" in k.toolTip()
    # ...and they sit side by side, not stacked: one line, three widgets.
    tops = {k.y() for k in kids}
    assert len(tops) == 1, "the speed control came out on three lines"


def test_the_speed_buttons_write_the_number_and_reach_the_page():
    """One click, three places: the launcher's own memory, settings.json so
    it survives a relaunch, and the page -- through the panel's real
    set_fps, so this pins the whole road and not just the first step.

    It must NOT wake the globe. Frames and interval change what a bundle
    has to contain and so mark it stale; speed changes only playback, and
    a fetch fired by tapping + would rebuild an hour of satellite to play
    the same frames slightly faster."""
    win = window()

    class _Pane:
        """The globe panel's speed door, and nothing else -- the real
        method, over a recording page."""
        set_fps = frostbyte_gui.SatRadGlobePanel.set_fps

        def __init__(self):
            self.js = []
            self.woke = 0

        def _run_js(self, js, cb=None):
            self.js.append(js)
            return True

        def wake(self):
            self.woke += 1

    was, pane = win._satrad_loop_fps, _Pane()
    had = getattr(win, "satrad_globe", None)
    win.satrad_globe = pane
    try:
        win._satrad_loop_fps = 10
        win._loop_fps_label.setText("10 fps")
        row = win._loop_fps_label.parentWidget()
        minus, plus = (row.layout().itemAt(0).widget(),
                       row.layout().itemAt(2).widget())

        plus.click()
        assert win._satrad_loop_fps == 11
        assert win._loop_fps_label.text() == "11 fps"
        assert pane.js and "FB_LOOP_SPEED(11)" in pane.js[-1], \
            "the new speed never reached the page"
        assert pane.woke == 0, "a speed button bought a satellite fetch"
        with open(win._config_path(), encoding="utf-8") as fh:
            assert json.load(fh)["satrad_loop_fps"] == 11

        minus.click()
        minus.click()
        assert win._satrad_loop_fps == 9 and win._loop_fps_label.text() \
            == "9 fps"

        # The ends hold: the page's range is 1..30, and holding − down at
        # the bottom must not walk it into a stopped clock.
        win._satrad_loop_fps = 1
        minus.click()
        assert win._satrad_loop_fps == 1
        win._satrad_loop_fps = 30
        plus.click()
        assert win._satrad_loop_fps == 30
    finally:
        win.satrad_globe = had
        win._satrad_loop_fps = was
        win._update_config(satrad_loop_fps=was)
        win._loop_fps_label.setText("%d fps" % was)


# --- Generate left the rail for the map ------------------------------------
def test_generate_is_on_the_map_not_on_the_rail():
    """One control, not two. The rail keeps every dial that DESCRIBES the
    product; the trigger sits on the picture it renders — top of the player
    bar's ⤓ menu, above the quick saves it is the expensive sibling of."""
    win = window()
    for rail in (win.sat_rail, win.radar_rail):
        stray = [b for b in rail.findChildren(QPushButton)
                 if b.text().strip().rstrip("…") == "Generate"]
        assert not stray, "a Generate button is still on the rail"

    for panel, handler in ((win.sat_map_panel, win.on_run_sat),
                           (win.radar_map_panel, win.on_run_radar)):
        assert panel.on_generate is handler, "the menu reaches nothing"
        bar = panel.player_bar
        items = [a.text() for a in bar._save_menu.actions()
                 if not a.isSeparator()]
        assert items[0].startswith("Generate"), \
            "Generate is not the first thing on the ⤓ menu"
        assert "This frame (PNG)" in items, "the quick saves went with it"
        assert "Generate" in bar.btn_save.text(), \
            "the button gives no sign it is the way to Generate"


def test_the_menu_offers_exactly_one_way_to_make_a_product():
    """Generate makes the still. It briefly had a second wording -- "the
    animation…", following an Animate switch on the rail -- which put a
    THIRD way to ask for a movie on a menu that already had two, and the
    two it already had are seconds rather than minutes. The switch went and
    so did the wording; what is left is one item that never changes.
    """
    win = window()
    assert not hasattr(win, "sat_animate_switch"), "the Animate switch is back"
    assert not hasattr(win, "sat_frames") and not hasattr(win, "sat_fps")
    assert not hasattr(win, "radar_animate"), "the radar Animate switch is back"

    for panel in (win.sat_map_panel, win.radar_map_panel):
        act = panel.player_bar.act_generate
        assert act.text() == win.GENERATE_LABEL
        assert "animation" not in act.text().lower()
        loops = [a.text() for a in panel.player_bar._save_menu.actions()
                 if "loop" in a.text().lower()]
        assert len(loops) == 2, loops       # the GIF and the MP4, and no more


def test_the_globe_can_generate_the_page_it_is_sitting_on():
    """The globe and the flat picker take turns fronting these pages, so a
    Generate that only existed on the picker would vanish for anyone
    working the globe. Its button asks the owner which page it is on."""
    win = window()
    assert hasattr(frostbyte_gui.SatRadGlobePanel, "_fill_save_menu")
    sub = win.satrad_subtabs
    calls = []
    sat_was, rad_was = win.on_run_sat, win.on_run_radar
    idx_was = sub.currentIndex()
    win.on_run_sat = lambda: calls.append("sat")
    win.on_run_radar = lambda: calls.append("radar")
    try:
        for i in range(sub.count()):
            sub.setCurrentIndex(i)
            want = "radar" if win._sub_tab_name(sub) == "Radar" else "sat"
            calls.clear()
            win.satrad_generate()
            assert calls == [want], "the globe rendered the other page"
    finally:
        win.on_run_sat, win.on_run_radar = sat_was, rad_was
        sub.setCurrentIndex(idx_was)


def test_the_bar_and_the_rail_are_one_speed():
    """HOW FAST is on the player bar as well as the rail -- it is about this
    playback, not about what the loop contains, and a map popped out into a
    window of its own takes the bar and leaves the rail behind.

    One SETTING with two faces, though, not two dials: the rail moves both
    bars and the globe, and a nudge on a bar writes settings.json and moves
    the rail's number back. Neither may feed the other -- the way back only
    shows the number (set_loop_shape), it never re-emits."""
    win = window()
    sat, rad = win.sat_map_panel.player_bar, win.radar_map_panel.player_bar
    was = win._satrad_loop_fps
    try:
        win._set_satrad_loop(fps=7)
        assert (sat.fps, rad.fps) == (7, 7), "the rail did not reach the bars"
        assert sat.lbl_fps.text() == "7 fps"

        # ...and the other way: the bar's − writes the setting, moves the
        # rail's band and reaches the other instrument's bar.
        sat.btn_fps_down.click()
        assert win._satrad_loop_fps == 6
        assert win._loop_fps_label.text() == "6 fps"
        assert rad.fps == 6
        assert sat.fps == 6, "the bar's own number did not stick"
        # ...and the frames really go past at it: the bar's own timer, which
        # is also the speed the ⤓ menu writes a GIF or an MP4 at.
        assert (win.sat_map_panel._anim_timer.interval()
                == sector_map.MapPlayerControls.interval_for_fps(6))

        # Clamped at both ends, and silent about a nudge that cannot move.
        win._set_satrad_loop(fps=1)
        moved = []
        sat.sig_fps_changed.connect(lambda n: moved.append(n))
        sat.btn_fps_down.click()
        assert sat.fps == 1 and not moved
    finally:
        win._set_satrad_loop(fps=was)


# --- one set of loop dials, not two ----------------------------------------
def test_the_loop_dials_exist_once_and_drive_both_instruments():
    """HOW DEEP, HOW FAR APART, HOW FAST used to exist twice on one screen:
    as the rail's bands, which drove the globe, and as three combos on the
    flat map's player bar, which drove the flat map. The two instruments
    take turns fronting the same slot, so half the dials on the page were
    always the wrong half — you could set the rail to 96, flip to the flat
    map, and watch twelve frames go past under a control reading 96.

    One set now, and it is the rail's: it is the only part of the page that
    stays put when the instruments swap.
    """
    win = window()
    # Nothing about the loop's SHAPE is left on the players. What stays is
    # what is about this playback: transport, scrubber, rocker, ⤓.
    for panel in (win.sat_map_panel, win.radar_map_panel):
        bar = panel.player_bar
        assert bar.combo_frames is None, "the frame-depth combo is back"
        assert bar.combo_stride is None, "the interval combo is back"
        # ...but HOW FAST stays on the bar, because it is about this
        # playback and not about what the loop contains -- and because a
        # popped-out map takes the bar and leaves the rail behind. It is
        # the same setting as the rail's band, not a second one.
        assert bar.lbl_fps is not None, "the speed left the player bar"
        assert bar.btn_play is not None and bar.scrubber is not None
        assert bar.btn_mode is not None and bar.btn_save is not None

    # One per rail, and they are the same setting: both re-check together.
    assert len(win._loop_dial_sets) == 2

    was = (win._satrad_loop_frames, win._satrad_loop_stride,
           win._satrad_loop_fps)
    sat, rad = win.sat_map_panel, win.radar_map_panel
    sat_live, fetched = sat._live, []
    sat._live = True                     # as if it had been shown once
    real_refresh = sat._refresh_imagery
    sat._refresh_imagery = lambda *a, **k: fetched.append(k)
    try:
        win._loop_frame_btns[48].click()
        win._loop_stride_btns[4].click()
        win._set_satrad_loop(fps=5)

        for d in win._loop_dial_sets:
            assert [n for n, b in d["frames"].items() if b.isChecked()] == [48]
            assert [s for s, b in d["stride"].items() if b.isChecked()] == [4]
            assert d["fps"].text() == "5 fps"

        # ...and it reached the maps, both of them.
        for p in (sat, rad):
            assert p._num_frames == 48, "the depth stopped at the rail"
            assert p._anim_stride == 4
            assert p._anim_timer.interval() == 200      # 5 fps
        assert sat.player_bar.stride == 4, \
            "◄ / ► still steps by the old interval"
    finally:
        sat._refresh_imagery = real_refresh
        sat._live = sat_live
        win._set_satrad_loop(frames=was[0])
        win._set_satrad_loop(stride=was[1])
        win._set_satrad_loop(fps=was[2])


def test_a_deeper_loop_costs_a_fetch_only_where_someone_can_see_it():
    """Depth is the one dial that buys anything. Spending it on a panel
    behind the globe (or on the other page) is a loop nobody is looking at,
    so a hidden panel banks the ask and settles it on its next show —
    staleness alone would leave a 96 on the rail over a twelve-frame loop
    for five minutes."""
    win = window()
    panel = win.radar_map_panel               # NEXRAD fronts this page
    was = win._satrad_loop_frames
    fetched = []
    live, real = panel._live, panel._refresh_imagery
    panel._live = True
    panel._refresh_imagery = lambda *a, **k: fetched.append(k)
    try:
        assert not panel.isVisible()
        win._set_satrad_loop(frames=96 if was != 96 else 48)
        assert fetched == [], "a hidden panel spent a fetch"
        assert panel._loop_dirty is True, "the ask was not banked"

        panel.showEvent(QShowEvent())
        assert fetched, "the show did not settle the banked ask"
        assert panel._loop_dirty is False
    finally:
        panel._refresh_imagery = real
        panel._live = live
        panel._loop_dirty = False
        win._set_satrad_loop(frames=was)


# --- the channel survives the sector ---------------------------------------
# Picking a sector rebuilt the Product menu and landed it back on its default,
# which on every geographic sector is 14 - Clean LW IR Window. So the one move
# the sector map exists to make -- drill from CONUS into the box you care
# about, which is most of what the map in its own window is FOR -- threw away
# the channel you were drilling in to read, and the next sync draped the map
# back in the window band. The menu is rebuilt per sector because the birds
# carry different bands; what must not be rebuilt is the pick.
def _sat_code(win):
    return win.sat_product.currentText().split(" - ")[0].strip()


def test_a_sector_pick_keeps_the_channel_the_reader_chose():
    win = window()
    win.sat_bird.setCurrentText("GOES-East (GOES-19)")
    win.sat_sector.setCurrentText("CONUS")
    win.sat_product.setCurrentText("206 - Dust RGB (SAL — day & night)")
    _settle(50)

    # ...the way a click on the map (or on the list that travels with it into
    # the popped-out window) aims the combos.
    win._on_sat_panel_pick({"bird": "GOES-East (GOES-19)",
                            "key": "composite_se", "label": "Southeast US"})
    _settle(50)
    assert win.sat_sector.currentText() == "Southeast US"
    assert _sat_code(win) == "206", "the drill-in reset the channel"
    # ...and the map under it is draped in what the combo says.
    assert win.sat_map_panel._product_code == "206"


def test_a_channel_the_new_bird_does_not_have_falls_back():
    """Carried by CODE, not by label — the same band is worded per bird. What
    the other bird has no band for goes back to that bird's default rather than
    leaving a dead entry selected: Himawari has no 1.37µm cirrus channel."""
    win = window()
    win.sat_bird.setCurrentText("GOES-East (GOES-19)")
    win.sat_sector.setCurrentText("CONUS")
    win.sat_product.setCurrentText("4 - Cirrus (1.37µm)")
    _settle(50)

    win.sat_bird.setCurrentText("Himawari-9")
    _settle(50)
    assert _sat_code(win) == "14"
    assert "11.2µm" in win.sat_product.currentText(), "kept GOES's wording"

    win.sat_product.setCurrentText("206 - Dust RGB (SAL — day & night)")
    win.sat_sector.setCurrentText("Japan")
    _settle(50)
    assert _sat_code(win) == "206", "Himawari has this one; it should have kept"


def test_geocolor_does_not_become_red_visible_on_the_way_out_of_a_floater():
    """Code 2 is the one overloaded number — Red Visible on the geographic
    sectors, GeoColor on the floaters (see _current_product_code). Carrying it
    across that boundary would agree on the number and swap the product, so it
    doesn't cross: the geographic sector takes its own default instead."""
    win = window()
    win.sat_bird.setCurrentText("GOES-East (GOES-19)")
    win.sat_sector.setCurrentText("Storm Floater")
    win.sat_product.setCurrentText("2 - GeoColor (True Color)")
    _settle(50)
    assert win._current_product_code() == "geocolor"

    win.sat_sector.setCurrentText("CONUS")
    _settle(50)
    assert _sat_code(win) == "14", "GeoColor came out as the red visible band"


# --- a storm floater is aimed on the map, not on the rail ------------------
_DUJUAN = {"id": "WP242026", "name": "DUJUAN", "desig": "24W",
           "kind": "cyclone", "lat": 26.4, "lon": 140.2, "lon180": 140.2,
           "vmax": 65.0, "basin": "wpac", "valid": "18:00Z", "dr_h": 2.4,
           "box": [132.7, 147.7, 18.9, 33.9]}
_KROSA = dict(_DUJUAN, id="WP252026", name="KROSA", desig="25W", vmax=35.0)
_INVEST = dict(_DUJUAN, id="IO902026", name="90B", desig="90B",
               kind="invest", basin="nio", vmax=20.0)
_HIM_FLOATER = "Storm Floater (raw-band Vis/IR/WV)"


def _on_floater(win):
    win.sat_bird.setCurrentText("Himawari-9")
    win.sat_sector.setCurrentText(_HIM_FLOATER)
    _settle(50)


def test_a_geostationary_floater_has_no_storm_pickers_on_the_rail():
    """The map draws a box on every storm, so basin / storm / ⟳ Storms are off
    the rail; a line naming the aimed storm stands in for them."""
    win = window()
    win._sat_storm_locator_failed = False
    _on_floater(win)
    for w in (win.sat_basin, win.sat_storm, win.sat_storm_btn):
        assert w.isHidden(), w
    assert not win.sat_storm_lbl.isHidden()
    # ...and a fixed sector shows neither.
    win.sat_sector.setCurrentText("W. Pacific")
    _settle(50)
    assert win.sat_storm_lbl.isHidden() and win.sat_storm.isHidden()


def test_every_bird_names_a_place_once_and_names_it_the_same_way():
    """ONE set of US regions across the page. Each bird's menu used to carry
    the COD crops AND the SPC mesoanalysis sectors, which are different boxes
    over the same places -- "Midwest" and "SPC: Midwest" sat eight rows apart
    on GOES-East, half a state out from each other, and the only thing telling
    them apart was a prefix naming the agency the box came from. The COD set
    is what the page kept (2026-09-20); the SPC boxes are still on sat.py's
    --region for a crop that has to line up with a mesoanalysis chart.

    The composite carries its own twins of those regions, because the birds'
    seam runs down -100 -- through the Plains and Texas -- so for the western
    and straddling boxes the blend is the whole point."""
    win = window()
    for bird, info in win.SATELLITES.items():
        labels = list(info["sectors"])
        assert len(labels) == len(set(labels)), f"{bird} lists a label twice"
        assert not [l for l in labels if l.startswith("SPC")], bird
        keys = list(info["sectors"].values())
        assert len(keys) == len(set(keys)), f"{bird} lists a box twice"

    east = win.SATELLITES["GOES-East (GOES-19)"]["sectors"]
    comp = win.SATELLITES["Composite: GOES East+West"]["sectors"]
    # A region named on both means the same place on both.
    import sat
    for lab in set(east) & set(comp):
        if not lab.startswith(("Canada", "CONUS")):
            box = sat.CUSTOM_REGIONS.get(east[lab])
            cfg = sat.COMPOSITE_SECTORS.get(comp[lab])
            if box and cfg:
                assert list(box) == list(cfg["extent"]), \
                    f"{lab} is a different box on the composite"
    # The tight drill-downs stay single-bird: a blend there is a second fetch
    # for a box that is pure GOES-East anyway.
    assert "North GA + North AL" in east and "Florida" in east
    assert "North GA + North AL" not in comp and "Florida" not in comp


def test_the_pickers_come_back_when_the_map_cannot_aim():
    win = window()
    _on_floater(win)
    win._on_sat_storms_located(False)           # b-decks unreachable
    assert not win.sat_storm.isHidden() and win.sat_storm_lbl.isHidden()
    win._on_sat_storms_located(True)
    assert win.sat_storm.isHidden()
    # The microwave floater's bird has no map to point at.
    for i in range(win.sat_bird.count()):
        bird = win.sat_bird.itemText(i)
        if "tcweb_floater" in win.SATELLITES[bird]["sectors"].values():
            win.sat_bird.setCurrentText(bird)
            break
    _settle(50)
    assert win._current_region() == "tcweb_floater"
    assert not win.sat_storm.isHidden() and not win.sat_basin.isHidden()


def test_the_microwave_floater_has_no_loop_dials():
    """The microwave floater is NRL's pass gallery -- stills, newest first
    (sector_map.PassPanel) -- so depth / interval / speed leave the rail with
    it, and come back on the next bird."""
    win = window()
    bands = win._sat_loop_band_widgets
    assert len(bands) == 6                      # three labels, three rows
    for i in range(win.sat_bird.count()):
        bird = win.sat_bird.itemText(i)
        if "tcweb_floater" in win.SATELLITES[bird]["sectors"].values():
            win.sat_bird.setCurrentText(bird)
            break
    _settle(50)
    assert win._current_region() == "tcweb_floater"
    assert all(w.isHidden() for w in bands)
    win.sat_bird.setCurrentText("Himawari-9")
    _settle(50)
    assert not any(w.isHidden() for w in bands)


def test_the_frostbyte_microwave_bird_is_a_pass_gallery_too():
    """FrostByte's own microwave imagery (engine/mw_raw.py) sits beside
    NRL's: the same storm-picked pass gallery, no loop dials, and none of
    the NRL-only platform / freshness row. Its Generate draws the newest
    good pass through sat.py's fbmw_floater branch -- a still, with the
    product, no RAMMB --source."""
    win = window()
    win.sat_bird.setCurrentText("FrostByte Microwave")
    _settle(50)
    assert win._current_region() == "fbmw_floater"
    assert all(w.isHidden() for w in win._sat_loop_band_widgets)
    assert win.sat_mw_row.isHidden(), "NRL's platform row on our own bird"
    assert not win.sat_storm.isHidden() and not win.sat_basin.isHidden()
    codes = [win.sat_product.itemText(i).split(" - ")[0]
             for i in range(win.sat_product.count())]
    assert codes[0] == "89" and "165" in codes
    win.sat_storm.setCurrentText("EP172026")
    launched = []
    real_spawn = win._spawn_job
    win._spawn_job = lambda cmd, *a, **k: launched.append([str(c) for c in cmd])
    try:
        win.sat_product.setCurrentIndex(0)
        win.on_run_sat()
        win.on_run_sat_anim()                  # the globe's door: still a still
    finally:
        win._spawn_job = real_spawn
    assert len(launched) == 2
    for cmd in launched:
        assert cmd[2] == "fbmw_floater"
        assert cmd[cmd.index("--mw-product") + 1] == "89"
        assert cmd[cmd.index("--storm") + 1] == "EP172026"
        assert "--source" not in cmd and "--frames" not in cmd


def test_the_frostbyte_microwave_menu_wears_the_stoplight_too(tmp_path,
                                                              monkeypatch):
    """Each FrostByte Microwave product wears the stoplight of its newest
    pass over the storm, whichever sensor flew it; a product with none is
    dimmed, not locked. What the gallery has DRAWN outranks the landed-files
    probe: a posted-but-undrawn pass once painted a dot green over a gallery
    whose newest card was 9.6 h old."""
    import sector_map as SM
    import mw_raw
    from datetime import datetime, timedelta, timezone
    from PyQt6.QtCore import Qt
    monkeypatch.setattr(mw_raw, "CACHE_DIR", str(tmp_path))
    win = window()
    win.sat_bird.setCurrentText("FrostByte Microwave")
    _settle(50)
    assert not win.sat_fbmw_key.isHidden()
    win.sat_storm.setCurrentText("EP172026")
    win._fbmw_seq = 999                  # any probe in flight now loses

    def ago(h):
        t = datetime.now(timezone.utc) - timedelta(hours=h)
        return t.strftime("%Y-%m-%dT%H:%M:%S")
    win._fbmw_avail = {
        "89": {"time": ago(1), "label": "NOAA-20", "sensor": "ATMS"},
        "165": {"time": ago(4.5), "label": "MetOp-C", "sensor": "MHS"},
        "color37": {"time": ago(8), "label": "GPM", "sensor": "GMI"},
    }
    win._apply_fbmw_availability()

    def at(code):
        return win.sat_product.findText(f"{code} - ",
                                        Qt.MatchFlag.MatchStartsWith)

    def dot(code):
        img = win.sat_product.itemIcon(at(code)).pixmap(16, 16).toImage()
        return None if img.isNull() else img.pixelColor(8, 8).name().upper()
    assert dot("89") == SM.mw_age_color(1).upper()
    assert dot("165") == SM.mw_age_color(4.5).upper()
    assert dot("color37") == SM.mw_age_color(8).upper()
    assert dot("23") is None
    item = win.sat_product.model().item(at("165"))
    assert "MetOp-C MHS" in item.toolTip() and item.isEnabled()
    none = win.sat_product.model().item(at("23"))
    assert none.isEnabled() and "No pass" in none.toolTip()
    assert "estimate" in item.toolTip(), "a landed-only pass says so"
    # The gallery drew color89's newest pass 9.6 h ago; a newer pass has
    # landed but is not drawn: the dot follows the gallery.
    import json as _json
    folder = tmp_path / "renders" / "ep172026" / "minimal" / "color89"
    folder.mkdir(parents=True)
    (folder / "wsfm_x.json").write_text(_json.dumps(
        {"time": ago(9.6), "platform": "wsfm", "platform_label": "WSF-M",
         "sensor": "MWI"}))
    win._fbmw_avail["color89"] = {"time": ago(1.5), "label": "GOSAT-GW",
                                  "sensor": "AMSR3"}
    win._apply_fbmw_availability()
    assert dot("color89") == SM.mw_age_color(9.6).upper()
    tip = win.sat_product.model().item(at("color89")).toolTip()
    assert "WSF-M MWI" in tip and "newer GOSAT-GW AMSR3" in tip
    win.sat_bird.setCurrentText("Himawari-9")
    _settle(50)
    assert win.sat_fbmw_key.isHidden()


def test_the_microwave_menus_wear_nrls_stoplight():
    """Every product and platform entry carries NRL tcweb's age dot -- green
    under 3 h, amber 3-6 h, red past 6 h -- the same colors as the pass
    gallery's cards (sector_map.mw_age_color)."""
    import sector_map as SM
    from datetime import datetime, timedelta, timezone
    from PyQt6.QtCore import Qt
    win = window()
    for i in range(win.sat_bird.count()):
        bird = win.sat_bird.itemText(i)
        if "tcweb_floater" in win.SATELLITES[bird]["sectors"].values():
            win.sat_bird.setCurrentText(bird)
            break
    _settle(50)
    win.sat_storm.setCurrentText("EP172026")

    def ago(h):
        t = datetime.now(timezone.utc) - timedelta(hours=h)
        return t.strftime("%Y-%m-%d %H:%M:%S")

    def row(plat, sensor, h):
        return {"platform": plat, "sensor": sensor, "latest": ago(h),
                "count": 3}
    fresh, older = row("GPM", "gmi", 1), row("wsfm", "mwi", 5)
    win._mw_avail = {
        "89H": dict(fresh, platforms=[fresh, older]),
        "37V": dict(older, platforms=[older]),
        "89pct": dict(row("F17", "ssmis", 9),
                      platforms=[row("F17", "ssmis", 9)]),
    }
    win.sat_mw_fresh.setChecked(False)
    win._apply_mw_availability()

    def dot(combo, idx):
        img = combo.itemIcon(idx).pixmap(16, 16).toImage()
        return img.pixelColor(8, 8).name().upper() if not img.isNull() else None

    def at(code):
        return win.sat_product.findText(f"{code} - ",
                                        Qt.MatchFlag.MatchStartsWith)
    want = {c: SM.mw_age_color(h).upper()
            for c, h in (("89H", 1), ("37V", 5), ("89pct", 9))}
    assert {c: dot(win.sat_product, at(c)) for c in want} == want
    assert len(set(want.values())) == 3, "three distinct lights"
    # A product with no pass has no light at all.
    none = next(i for i in range(win.sat_product.count())
                if "[no pass]" in win.sat_product.itemText(i))
    assert dot(win.sat_product, none) is None
    # The platform pin: Auto wears the freshest bird's light, each bird its own.
    win.sat_product.setCurrentIndex(at("89H"))
    win._sync_mw_platforms()
    assert [dot(win.sat_mw_platform, k) for k in range(3)] == \
        [want["89H"], want["89H"], want["37V"]]
    win.sat_mw_fresh.setChecked(True)


def test_a_storm_pick_off_the_map_aims_the_whole_card():
    win = window()
    win._sat_storm_locator_failed = False
    win.sat_bird.setCurrentText("Himawari-9")
    win.sat_sector.setCurrentText("W. Pacific")
    win.sat_map_panel._storm_data = [_DUJUAN, _KROSA, _INVEST]
    win._on_sat_panel_pick({"key": "himawari_raw_floater",
                            "label": _HIM_FLOATER, "extent": None,
                            "bird": "Himawari-9", "storm": dict(_DUJUAN)})
    assert win._current_region() == "himawari_raw_floater"
    assert win.sat_basin.currentText() == "W. Pacific"
    assert win._selected_storm_arg() == "WP242026"
    assert win.sat_storm.currentText() == "DUJUAN (24W) [TC 65kt]"
    # Its basin-mates ride along; the N. Indian invest does not.
    rows = [win.sat_storm.itemText(i) for i in range(win.sat_storm.count())]
    assert rows == ["DUJUAN (24W) [TC 65kt]", "KROSA (25W) [TC 35kt]"]
    assert "DUJUAN" in win.sat_storm_lbl.text()
    assert win.sat_map_panel._storm_sel == "WP242026"
    # A storm in a basin this floater does not list still aims (the engine
    # widens the search once): the id goes through as typed.
    win._on_sat_panel_pick({"key": "himawari_raw_floater",
                            "label": _HIM_FLOATER, "extent": None,
                            "bird": "Himawari-9",
                            "storm": dict(_INVEST, basin="cpac")})
    assert win._selected_storm_arg() == "IO902026"


# --- the Bird menu --------------------------------------------------------
def test_no_two_birds_read_alike_in_the_menu():
    """"GOES East + West (Composite)" and "GOES-East + Meteosat-0° (Composite)"
    both elided to "GOES East + … (Composite)" and looked like one entry
    listed twice. Names now differ from the front, the open menu is wide
    enough to show every one whole, and the composites say what they are."""
    from PyQt6.QtCore import Qt
    win = window()
    c = win.sat_bird
    names = [c.itemText(i) for i in range(c.count())]
    assert sum("Himawari" in n for n in names) == 1
    fm = c.view().fontMetrics()
    assert c.view().minimumWidth() >= max(fm.horizontalAdvance(n) for n in names)
    heads = [n[:18] for n in names]
    assert len(set(heads)) == len(heads), heads
    for n in names:
        if n.startswith("Composite"):
            assert c.itemData(names.index(n), Qt.ItemDataRole.ToolTipRole)


def test_a_session_saved_under_an_old_bird_name_still_restores():
    win = window()
    win.sat_bird.setCurrentText("GOES-East (GOES-19)")
    win._apply_ui_state({"Satellite & Radar": {
        "@sat_bird": ["combo", "GOES East + West (Composite)"]}})
    assert win.sat_bird.currentText() == "Composite: GOES East+West"
    assert "composite_conus" in win.glm_capable_regions     # was name-keyed


# --- ⤓ makes two things, and says which ------------------------------------
def test_generate_offers_the_animation_at_the_dials_numbers():
    """⤓ has TWO product items on the satellite side: the still and the
    loop. The loop's line carries the numbers the rail is actually set to,
    and the run it spends carries the same two as --frames and --fps -- so
    what the reader clicked and what the file plays at are the same thing.

    (Generate made the still and only the still for a while; the choice
    between them lived on a rail switch before that, which meant the menu
    could not say which of the two it was about to spend.)"""
    win = window()
    bar = win.sat_map_panel.player_bar
    was = (win._satrad_loop_frames, win._satrad_loop_fps)
    try:
        win._set_satrad_loop(frames=24)
        win._set_satrad_loop(fps=12)
        assert bar.act_generate_anim is not None, "no animation on the menu"
        assert "24 frames at 12 fps" in bar.act_generate_anim.text(), \
            bar.act_generate_anim.text()
        # The radar page's product is one mosaic: it keeps the one item.
        assert win.radar_map_panel.player_bar.act_generate_anim is None

        # What the item actually spends. _cmd_capture answers the argv
        # without starting anything (see _spawn_job).
        win._cmd_capture = []
        try:
            bar.act_generate_anim.trigger()
        finally:
            cmd, win._cmd_capture = win._cmd_capture, None
        assert cmd, "the animation item ran nothing"
        argv = cmd[0]
        assert argv[argv.index("--frames") + 1] == "24"
        assert argv[argv.index("--fps") + 1] == "12"
        # A loop is a FOLDER of frames, and sat.py files it itself.
        assert "--no-archive" not in argv
        assert os.path.basename(argv[4]).startswith("anim_")

        # ...and the still is still the still.
        win._cmd_capture = []
        try:
            bar.act_generate.trigger()
        finally:
            cmd, win._cmd_capture = win._cmd_capture, None
        argv = cmd[0]
        assert "--frames" not in argv and argv[4].endswith(".jpg")
    finally:
        win._set_satrad_loop(frames=was[0])
        win._set_satrad_loop(fps=was[1])

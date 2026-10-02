"""Mesoanalysis › Browse: the globe panel's own controls, on a bare panel.

WHAT THIS PINS. Browse is the analysis globe and nothing else, and every
control on its rail is a question about the page on screen: which product it
is, where it is aimed, what hour it is, what saving it would keep. Each test
below is one of those controls answering for a different page than the one
the reader is looking at, fixed:

  * a product with no globe form moved the highlight but left the old globe
    up, so Save and Capture filed the jet under the shear product's name;
  * every product switch reloaded the whole page, because the viewer
    signature hashed the per-product <title>;
  * Broadcast Save of a RAP-only product on a GFS frame spawned a job the
    GFS adapter rejects;
  * the render switches re-sent the payload and stopped the loop;
  * a region or sector change re-sent the payload and never moved the camera;
  * the rail named an hour whose frame never reached the screen;
  * the shipped sample globe read "✓ Saved".

All on a BARE offscreen MesoPanel with a stub owner. test_mapwin.py builds
the whole launcher, flips its live Auto switches and spawns real builds, so
it is not the place for these.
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

import pytest                                           # noqa: E402

# frostbyte_gui BEFORE any QApplication exists: QtWebEngine refuses to load
# once one does (see conftest.py). Importing it builds no window.
import frostbyte_gui                                    # noqa: E402
import fb_mapwin                                        # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_kept = []


class _Page:
    """A live page: records every script and answers the FB_LOAD probe."""

    def __init__(self, has_fb_load=True):
        self.scripts = []
        self._has = has_fb_load

    def runJavaScript(self, script, cb=None):
        self.scripts.append(script)
        if cb is not None:
            cb(self._has)


class _Web(QLabel):
    """Just enough of a QWebEngineView for show_globe: navigation is
    recorded, and page() is a recorder."""

    def __init__(self):
        super().__init__()
        self.urls, self.reloads = [], 0
        self._page = _Page()

    def page(self):
        return self._page

    def setUrl(self, url):
        self.urls.append(url.toLocalFile())

    def reload(self):
        self.reloads += 1


class _Owner:
    """The launcher's side of the hooks, as a recorder."""

    def __init__(self, pages=None):
        self.pages = dict(pages or {})
        self.web = _Web()
        self.spawned = []
        self.armed = []
        self.watch = []
        self.kept = []

    def _keep_preview(self, path):
        """The launcher's keep, as a recorder: it files the page and answers
        with where it landed."""
        self.kept.append(path)
        return path

    def _mapwin_web_view(self):
        return self.web

    def _mapwin_globe_product_path(self, sub):
        return self.pages.get(sub)

    def _globe_watch_build(self, sub):
        self.watch.append(sub)
        return False

    def _spawn_job(self, command, output_image_name=None, want_anim=False,
                   interactive=None):
        self.spawned.append(list(command))

    def _mapwin_in_products(self, sub, region, sector=None, boxology=None):
        self.armed.append(sub)
        return True, f"armed {sub}"


def _panel(owner=None):
    p = fb_mapwin.MesoPanel(None, lambda key: f"/scripts/{key}.py",
                            lambda *a, **k: None)
    p._owner = owner if owner is not None else _Owner()
    _kept.append(p)
    return p


def _button(panel, sub):
    return next(b for btns in panel.buttons.values() for b in btns
                if b.subcommand == sub)


def _page_file(tmp_path, name, title="x", viewer="function draw(){}",
               blob='{"meta":{},"tiles":[]}'):
    f = tmp_path / name
    f.write_text("<html><head><title>" + title + "</title></head><script>"
                 + viewer + "</script>"
                 + '<script type="application/json" id="fb-data">' + blob
                 + "</script></html>")
    return str(f)


@pytest.fixture()
def conus(tmp_path):
    """United States / CONUS — a RAP sector, where the shear ladder is
    enabled — with the 300 mb jet globe up."""
    owner = _Owner({"wind300": _page_file(tmp_path, "global_300mb.html")})
    p = _panel(owner)
    p.region.setCurrentText("United States")
    p.sector.setCurrentText("CONUS")
    _button(p, "wind300").click()
    assert p._showing_globe() and p._checked().subcommand == "wind300"
    return p


# --- a product with no globe form ----------------------------------------
# The Mideast dust gate is what is left of that family: a RAP gust-and-
# dryness product with no field to put on the wire. The shear ladder stood
# here until 2026-09-17, when the globe learned to build it (and the rest
# of SPC's two pages with it) and the whole Wind Shear tab came alive.
def test_a_product_with_no_globe_form_leaves_the_highlight_on_the_globe(
        conus):
    conus.region.setCurrentText("Middle East")
    dust = conus._mideast_btn
    assert not dust.isHidden(), "the Mideast extra must be on this region"
    dust.click()
    assert conus._checked().subcommand == "wind300", \
        "the highlight moved to a product that is not on screen"
    assert not dust.isChecked()
    assert "no globe form" in conus.status.text()
    assert conus._globe_path.endswith("global_300mb.html")


def test_the_shear_ladder_now_lands_on_the_globe(conus):
    """THE BUG (2026-09-17). Every one of these clicks used to bounce with
    'no globe form' and leave the jet on screen -- the Wind Shear tab did
    nothing at all, on any region."""
    shear = _button(conus, "shear6")
    assert shear.isEnabled()
    shear.click()
    assert conus._checked().subcommand == "shear6", \
        "a shear click still bounced off the globe"
    assert "no globe form" not in conus.status.text()


def test_save_and_capture_name_the_globe_that_is_on_screen(conus,
                                                           monkeypatch):
    conus.region.setCurrentText("Middle East")
    conus._mideast_btn.click()          # refused: no globe form (see above)
    kept = []
    monkeypatch.setattr(conus, "_keep_globe_preview", kept.append)
    conus._save_current()
    assert conus.capture_view()
    assert kept == ["300 mb Wind Speed", "300 mb Wind Speed — globe view"], kept
    # And nothing else: the Saved-look dropdown that used to sit on this bar
    # was removed (Evan, 2026-09-19) along with the launcher job it queued,
    # so Save keeps the picture and never re-renders a broadcast copy.
    assert not hasattr(conus, "saved_look")
    assert conus._owner.spawned == [], \
        "this view spawned a render job; broadcast belongs on Products"


def test_chart_in_products_still_takes_the_product_the_status_offered(conus):
    """The refused click says 🗺 Chart in Products arms it — and it does,
    while that sentence is on the status line. Once something newer is
    said, the button means the highlighted product again."""
    _button(conus, "shear6").click()
    conus._chart_in_products()
    assert conus._owner.armed == ["shear6"]
    _button(conus, "wind300").click()           # the status moves on
    conus._chart_in_products()
    assert conus._owner.armed == ["shear6", "wind300"]


# --- the viewer signature: reload or payload swap --------------------------
def _armed(owner, path):
    """A panel whose pane has loaded `path` and answered the FB_LOAD probe
    — the state every product switch after the first one starts from."""
    p = _panel(owner)
    assert p.show_globe(path)
    assert owner.web.urls == [path], "the first show must be a page load"
    p._globe_load_done(True)
    assert p._globe_web_ready and p._globe_sig
    owner.web._page.scripts.clear()
    return p


def test_a_product_switch_swaps_the_payload_whatever_the_title_says(
        tmp_path):
    """fb_web_assets.bake stamps each product's name into <title>. Two
    products off one viewer are still one viewer, so the switch is a
    payload swap: no page load, the camera stays."""
    jet = _page_file(tmp_path, "global_300mb.html",
                     title="FrostByte — Global 300 mb Wind")
    rh = _page_file(tmp_path, "global_rh500.html",
                    title="FrostByte — Global 500 mb Relative Humidity",
                    blob='{"meta":{"rh":1},"tiles":[]}')
    assert fb_mapwin.MesoPanel._viewer_sig(jet) == \
        fb_mapwin.MesoPanel._viewer_sig(rh)
    owner = _Owner()
    p = _armed(owner, jet)
    assert p.show_globe(rh)
    assert owner.web.urls == [jet], "a product switch reloaded the page"
    assert any(s.startswith('window.FB_LOAD && window.FB_LOAD({"meta":{"rh"')
               for s in owner.web._page.scripts), "the payload never went in"


def test_a_newer_viewer_is_still_loaded_not_swapped_into(tmp_path):
    old = _page_file(tmp_path, "global_300mb.html", title="A",
                     viewer="function draw(){/* v1 */}")
    new = _page_file(tmp_path, "global_mslp.html", title="B",
                     viewer="function draw(){/* v2 */}")
    owner = _Owner()
    p = _armed(owner, old)
    assert p.show_globe(new)
    assert owner.web.urls == [old, new]


def test_the_shipped_sample_is_left_by_a_page_load(tmp_path, monkeypatch):
    """The seed's relief is shrunk on purpose, and a swap keeps the page's
    ground — so the first live page replaces a seed by loading."""
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    seed = _page_file(seed_dir, "global_300mb.html", title="seed")
    live = _page_file(tmp_path, "global_300mb.html", title="live")
    other = _page_file(tmp_path, "global_rh500.html", title="rh")
    owner = _Owner()
    owner.is_seed_globe = lambda path: os.path.dirname(
        os.path.abspath(path)) == str(seed_dir)
    p = _armed(owner, seed)
    assert p.show_globe(live)
    assert owner.web.urls == [seed, live], "live data went into the seed page"
    p._globe_load_done(True)
    assert p.show_globe(other)
    assert owner.web.urls == [seed, live], "live to live must still swap"


def test_the_storm_globe_signature_ignores_the_title_too(tmp_path):
    a = _page_file(tmp_path, "a.html", title="FrostByte — storms at 12Z")
    b = _page_file(tmp_path, "b.html", title="FrostByte — storms at 18Z")
    c = _page_file(tmp_path, "c.html", title="x", viewer="var RACK=[1];")
    sig = frostbyte_gui.StormGlobeWindow._viewer_sig
    assert sig(a) == sig(b)
    assert sig(a) != sig(c)


# --- RAP-only products on a GFS frame --------------------------------------
RAP_ONLY_ON_THE_GLOBE = ("wind925", "dew925", "tAdv925", "mAdv925",
                         "thetae850", "thetae700")


@pytest.mark.parametrize("region,sector", [
    ("Global", None), ("United States", "Hawaii"),
    ("United States", "United States Overview"), ("Europe", None)])
def test_a_rap_only_chart_is_refused_on_a_gfs_frame(region, sector):
    p = _panel()
    p.region.setCurrentText(region)
    if sector:
        p.sector.setCurrentText(sector)
    for sub in RAP_ONLY_ON_THE_GLOBE:
        assert _button(p, sub).isEnabled(), f"{sub} is a globe product"
        cmd, why = p.build_command(sub)
        assert cmd is None, f"{sub} on {region} built {cmd}"
        assert "RAP" in why and "CONUS" in why, why
    cmd, why = p.build_command("wind850")
    assert cmd and why is None, "an any-engine product was refused"


def test_a_rap_only_chart_still_builds_on_a_rap_sector():
    p = _panel()
    p.region.setCurrentText("United States")
    p.sector.setCurrentText("Southern Plains")
    cmd, why = p.build_command("thetae850")
    assert why is None
    assert cmd[:2] == ["/scripts/conus_maps.py", "thetae850"]
    assert cmd[2:4] == ["--sector", "splains"]


def test_a_save_on_global_theta_e_keeps_the_globe_and_spawns_nothing(
        tmp_path):
    """Theta-e is a RAP product with no GFS adapter, so the Save that used to
    re-render it as a broadcast job had to refuse it in words. There is no
    such Save any more (the dropdown came off this bar on 2026-09-19): the
    globe on screen is what gets kept, and no engine is asked anything."""
    owner = _Owner({"thetae850": _page_file(tmp_path, "global_te850.html")})
    p = _panel(owner)
    assert p._region() == "Global"
    _button(p, "thetae850").click()
    assert p._showing_globe()
    p._save_current()
    assert owner.spawned == [], \
        "a job us_weather_maps rejects at argparse was spawned"
    # It took the keep-the-globe road (this stub has no web view behind the
    # pane, so the keep itself can only get as far as saying so). What it
    # must NOT say is the old engine refusal, which was the broadcast
    # re-render declining a RAP product on a GFS frame.
    said = p.status.text()
    assert "RAP" not in said and "globe" in said.lower(), said


def test_a_refused_chart_does_not_stall_the_queue():
    """The chart queue (a host with no Products page) treats a refusal as a
    failed job and moves on, and prefetch never queues a chart the frame
    cannot draw."""
    p = _panel()
    rendered = []
    p._render = lambda cmd, ok, log, err: rendered.append(cmd[1])
    p.region.setCurrentText("United States")
    p.sector.setCurrentText("Hawaii")
    p._queue.extend([p.key_for("thetae850"), p.key_for("wind850")])
    p._pump()
    assert rendered == ["wind850"], rendered
    assert len(p._failures) == 1
    p._active = None
    p._queue.clear()
    p._user_clicked = True
    p.prefetch.setChecked(True)
    p.tabs.setCurrentIndex(list(p.buttons).index("Upper Air"))
    p._check_only(_button(p, "wind850"))
    p._queue_prefetch()
    queued = {k[2] for k in p._queue} | {rendered[-1]}
    assert not queued & set(RAP_ONLY_ON_THE_GLOBE), queued


# --- the render switches with the globe up ---------------------------------
class _RailOwner(_Owner):
    """An owner with the time rail's frame hooks, recording builds. The
    frames on disk are the 300 mb jet's."""

    def __init__(self, pages=None, frames=()):
        super().__init__(pages)
        self.framelist = list(frames)
        self.builds = []

    def _mapwin_globe_frame_path(self, sub, stamp):
        return dict(self.framelist).get(stamp) if sub == "wind300" else None

    def _mapwin_globe_frame_build(self, sub, stamp, done):
        self.builds.append((sub, stamp, done))

    def _mapwin_globe_frame_list(self, sub):
        return list(self.framelist)


@pytest.mark.parametrize("switch,painted", [
    ("boxology", "FB_BOX(true)"), ("roads", "FB_LAYER('roads', true)")])
def test_a_render_switch_repaints_the_globe_and_nothing_else(
        tmp_path, switch, painted):
    thick = _page_file(tmp_path, "global_thickness.html")
    owner = _Owner({"thickness": thick})
    p = _armed(owner, thick)
    p._check_only(_button(p, "thickness"))
    p.status.setText("the reader's last message")
    box = getattr(p, switch)
    box.setChecked(not box.isChecked())
    scripts = owner.web._page.scripts
    assert not [s for s in scripts if "FB_LOAD" in s], \
        "a render switch re-sent the whole payload"
    if painted:
        assert any(painted in s for s in scripts), scripts
    assert owner.watch == [], "a render switch started a watch build"
    assert owner.web.urls == [thick]
    assert p.status.text() == "the reader's last message"


def test_a_render_switch_does_not_stop_a_playing_loop(tmp_path):
    from datetime import datetime, timedelta, timezone
    top = datetime.now(timezone.utc).replace(minute=0, second=0,
                                             microsecond=0)
    frames = [((top - timedelta(hours=h)).strftime("%Y%m%d%H"),
               _page_file(tmp_path, f"f{h}.html")) for h in (3, 2)]
    owner = _RailOwner(frames=frames)
    p = _armed(owner, frames[0][1])
    p._check_only(_button(p, "wind300"))
    p._globe_play_toggle()
    try:
        assert p._globe_playing
        p.roads.setChecked(True)
        assert p._globe_playing, "flipping Roads stopped the loop"
        assert owner.builds == [], "flipping Roads started a frame build"
    finally:
        p._globe_play_stop()
        p.roads.setChecked(False)


# --- Region and Sector turn the globe --------------------------------------
def _aims(owner):
    return [s for s in owner.web._page.scripts if "FB_AIM" in s]


def test_every_region_and_sector_has_a_box_to_turn_to():
    """Every Region/Sector pair but Global resolves to a sane box, read off
    the engines' own tables."""
    p = _panel()
    for region in fb_mapwin.REGIONS:
        p.region.setCurrentText(region)
        for i in range(p.sector.count()):
            sector = p.sector.itemText(i)
            box = fb_mapwin.where_box(region, sector)
            if region == fb_mapwin.GLOBAL_REGION:
                assert box is None
                continue
            assert box is not None, (region, sector)
            w, e, s, n = box
            assert -180 <= w < e <= 180 and -90 <= s < n <= 90, \
                (region, sector, box)


def test_a_region_change_turns_the_globe_and_sends_no_page(tmp_path):
    jet = _page_file(tmp_path, "global_300mb.html")
    owner = _Owner({"wind300": jet})
    p = _armed(owner, jet)
    p.region.setCurrentText("Europe")
    scripts = owner.web._page.scripts
    assert not [s for s in scripts if "FB_LOAD" in s], \
        "a region change re-sent the payload"
    assert owner.web.urls == [jet]
    assert _aims(owner) == [
        "window.FB_AIM && window.FB_AIM(-15.000, 42.000, 34.000, 72.000);"]
    assert "Europe" in p.status.text()


def test_a_sector_change_turns_the_globe_to_the_engines_own_box(tmp_path):
    jet = _page_file(tmp_path, "global_300mb.html")
    owner = _Owner({"wind300": jet})
    p = _armed(owner, jet)
    p.region.setCurrentText("United States")
    p.sector.setCurrentText("Southern Plains")
    assert _aims(owner)[-1] == ("window.FB_AIM && window.FB_AIM("
                                "-110.000, -85.000, 25.250, 39.500);")
    p.sector.setCurrentText("Hawaii")
    assert _aims(owner)[-1] == ("window.FB_AIM && window.FB_AIM("
                                "-163.000, -152.000, 16.500, 24.500);")
    p.region.setCurrentText("Arctic")                 # opens on Greenland
    assert _aims(owner)[-1] == ("window.FB_AIM && window.FB_AIM("
                                "-75.000, -5.000, 58.000, 84.000);")
    assert not [s for s in owner.web._page.scripts if "FB_LOAD" in s]
    n = len(_aims(owner))
    p.region.setCurrentText("Global")
    assert len(_aims(owner)) == n, "Global has no box; the camera stays"


# --- the time rail names only an hour that is on screen ---------------------
class _FrameSlot(_RailOwner):
    """The launcher's frame builder as it behaves: ONE build at a time, a
    second ask for the same frame joins it, and any other ask is refused
    synchronously, inside the call."""

    def __init__(self, pages=None, frames=()):
        super().__init__(pages, frames)
        self.slot = None

    def _mapwin_globe_frame_build(self, sub, stamp, done):
        self.builds.append((sub, stamp, done))
        if self.slot is not None:
            if self.slot[:2] == (sub, stamp):
                self.slot[2].append(done)
                return
            done("", "another hour is still building — try again when it "
                     "lands (watch ▸ Engine log)")
            return
        self.slot = (sub, stamp, [done])

    def land(self, path="", err=""):
        _sub, _stamp, cbs = self.slot
        self.slot = None
        for cb in cbs:
            cb(path, err)


def _top_hour():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(minute=0, second=0,
                                              microsecond=0)


def _names(panel, hour):
    """Does the rail's readout name `hour` as the hour ON SCREEN? (The
    "(-N h)" tail rounds on the minute, so it is not what is compared.)"""
    return panel._globe_time_lab.text().startswith(
        f"🕐 {hour:%a %d %b %HZ} (")


@pytest.fixture()
def rail(tmp_path):
    live = _page_file(tmp_path, "global_300mb.html")
    owner = _FrameSlot({"wind300": live})
    p = _armed(owner, live)
    p._check_only(_button(p, "wind300"))
    return p, owner


def test_stepping_onto_a_built_frame_never_drapes_the_live_overlays(
        rail, tmp_path):
    """The payload swap re-pushes the overlay switches, and a parked rail
    must push them OFF: the bundle is the sky of now. The rail has to be
    parked BEFORE the frame goes in, not after."""
    from datetime import timedelta
    p, owner = rail
    owner.globe_overlay_json = lambda: '{"sat":{"label":"s"}}'
    p.globe_sat.setChecked(True)
    t = _top_hour() - timedelta(hours=4)
    owner.framelist = [(t.strftime("%Y%m%d%H"), _page_file(tmp_path,
                                                           "f4.html"))]
    owner.web._page.scripts.clear()
    try:
        p._globe_go(t)
        scripts = owner.web._page.scripts
        assert any("FB_LOAD" in s for s in scripts), "the frame never swapped"
        assert not [s for s in scripts if "FB_OVERLAY(" in s], \
            "the live overlay bundle went into an archived frame"
        assert not [s for s in scripts if "'sat', true" in s], \
            "the satellite layer was switched on over an archived frame"
    finally:
        p.globe_sat.setChecked(False)


def test_a_refused_step_leaves_the_rail_on_the_hour_on_screen(rail):
    p, owner = rail
    owner.slot = ("wind300", "the rota's neighbor frame", [])
    p._globe_step(-3)
    assert owner.builds, "the step never asked for its frame"
    assert p._globe_when is None, "the rail stayed aimed at a refused hour"
    assert p._globe_time_lab.text() == "⦿ live analysis"
    assert not p.globe_time_fwd.isEnabled()
    assert "another hour is still building" in p.status.text()


def test_a_building_hour_is_labeled_building_until_its_frame_lands(
        rail, tmp_path):
    from datetime import timedelta
    p, owner = rail
    p._globe_step(-2)
    target = _top_hour() - timedelta(hours=2)
    assert p._globe_when == target
    assert p._globe_time_lab.text().startswith("🕐 building "), \
        p._globe_time_lab.text()
    assert not _names(p, target)
    frame = _page_file(tmp_path, "global_300mb_v.html")
    owner.land(frame)
    assert p._globe_path == frame
    assert _names(p, target), p._globe_time_lab.text()


def test_a_failed_build_puts_the_rail_back(rail):
    p, owner = rail
    p._globe_step(-2)
    owner.land("", "the frame build failed (exit 1)")
    assert p._globe_when is None
    assert p._globe_time_lab.text() == "⦿ live analysis"
    assert "exit 1" in p.status.text()


def test_a_step_refused_behind_your_own_build_keeps_that_build(rail,
                                                               tmp_path):
    from datetime import timedelta
    p, owner = rail
    p._globe_step(-1)
    first = _top_hour() - timedelta(hours=1)
    p._globe_step(-1)                     # the slot is busy with `first`
    assert p._globe_when == first
    assert p._globe_time_lab.text().startswith("🕐 building ")
    owner.land(_page_file(tmp_path, "f1.html"))
    assert p._globe_when == first
    assert p._globe_path.endswith("f1.html"), \
        "the build still running was forgotten by the refused step"
    assert _names(p, first), p._globe_time_lab.text()


@pytest.mark.parametrize("err", ["", "the frame build failed (exit 1)"])
def test_a_build_landing_late_leaves_a_rail_that_moved_to_another_product(
        rail, tmp_path, err):
    """A build lands for the hour the rail is STILL on, but for a product the
    reader has since clicked away from -- and that product's own frame for the
    same hour was already on disk, so the rail is parked with a picture to
    match. Rolling the rail back here put the readout on "live analysis" over
    an archived frame, and the next overlay push draped the live sky on it:
    the very mismatch the parked rail exists to prevent."""
    from datetime import timedelta
    p, owner = rail
    t = _top_hour() - timedelta(hours=2)
    stamp = t.strftime("%Y%m%d%H")
    p._globe_step(-2)                      # no wind300 frame: a build starts
    assert p._globe_when == t and owner.slot, "the step never asked to build"
    other = _page_file(tmp_path, "t2.html")
    owner._mapwin_globe_frame_path = (
        lambda sub, st, f=other, s=stamp: f if (sub == "temp850" and st == s)
        else None)
    _button(p, "temp850").click()          # its frame for this hour is on disk
    assert p._globe_path == other, "the built frame of the clicked product"
    assert p._globe_when == t and _names(p, t), p._globe_time_lab.text()
    owner.land(_page_file(tmp_path, "w2.html") if not err else "", err)
    assert p._globe_when == t, \
        "the late build un-parked a rail that had moved to another product"
    assert p._globe_path == other, "the late build overwrote what is on screen"
    assert _names(p, t), p._globe_time_lab.text()


def test_a_product_click_the_rail_refuses_keeps_the_highlight(rail,
                                                              tmp_path):
    from datetime import timedelta
    p, owner = rail
    t = _top_hour() - timedelta(hours=6)
    frame = _page_file(tmp_path, "f6.html")
    owner.framelist = [(t.strftime("%Y%m%d%H"), frame)]
    p._globe_go(t)
    assert p._globe_path == frame
    owner.slot = ("wind300", "the rota's neighbor frame", [])
    _button(p, "temp850").click()            # no temp850 frame; slot busy
    assert p._checked().subcommand == "wind300", \
        "the highlight moved to a product the rail refused"
    assert p._globe_when == t
    assert _names(p, t), p._globe_time_lab.text()


# --- the pane's keep button on the shipped sample ---------------------------
def test_the_shipped_sample_does_not_read_saved(tmp_path):
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    seed = _page_file(seed_dir, "global_300mb.html")
    preview = _page_file(tmp_path, "global_300mb.html")
    kept = _page_file(tmp_path, "kept_300mb.html")
    owner = _Owner()
    owner.is_seed_globe = lambda path: os.path.dirname(
        os.path.abspath(path)) == str(seed_dir)
    owner._is_preview_path = lambda path: path == preview
    p = _panel(owner)
    assert p.show_globe(seed)
    # The pane's own Save button is gone: the tab chrome's Save is the one
    # road now, through _keep_globe. What has to hold is the STATE it reads.
    assert "sample" in p.status.text().lower()
    assert p._globe_saved is False, "a globe nobody saved reads Saved"
    assert p.show_globe(preview)          # the live build replaces it
    assert p._globe_saved is False
    assert p.show_globe(kept)             # a page reopened from the tree
    assert p._globe_saved is True
    # ...and the one save road left reads that state rather than filing again
    p._keep_globe()
    assert "already in your output folder" in p.status.text()
    assert p.show_globe(seed)
    p._keep_globe()
    assert "nothing of yours to save" in p.status.text()
    assert not owner.kept, "the shipped sample was filed as a product"


# --- an offline first launch -----------------------------------------------
def _sky_stub(bundle_path):
    """Just the SatRadGlobePanel state _fetch_done and sky_ready touch."""
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QCheckBox
    nothing = (lambda *a, **k: None)
    return SimpleNamespace(
        _proc=None, _owner=None, _stamp=None, _blob="", _sky_failed=False,
        _bundle_path=lambda: bundle_path, _frames_have=1, _loop_pass=0,
        _built_have=None,            # the progressive loop's depth ledger
        _loop_key=nothing, loop_expect=nothing, _push_bundle=nothing,
        _push_layers=nothing, _push_more_frames=nothing,
        _note_base=nothing, _base_want=0, _base_have=0, _base_warms=0,
        _base_complete=lambda: True, BASE_WARM_GIVEUP=3,   # the full globe is up
        _loop_buckets=None, _loop_cap=None, _product_have=None,
        _sharp_have=None, _sharpen_due=nothing, _settle=nothing,
        _settle_box=nothing, _focus=None, _have=(), _stride_have=1, wake=nothing,
        sw_loop=QCheckBox(), status=QLabel())


def test_the_splash_stops_waiting_for_a_sky_that_is_not_coming(tmp_path):
    """sky_ready is what the boot window polls for 75 s. A fetch that
    failed, or finished with no satellite in it, is the answer that no sky
    is coming — offline, the splash sat out the whole leash."""
    Sat = frostbyte_gui.SatRadGlobePanel
    bundle = tmp_path / "satrad_overlay.json"
    pane = _sky_stub(str(bundle))
    assert Sat.sky_ready(pane) is False
    Sat._fetch_done(pane, ("sat", "radar"), 1)            # the builder died
    assert Sat.sky_ready(pane) is True
    assert Sat.feeds_down(pane) is True

    pane = _sky_stub(str(bundle))
    bundle.write_text('{"built":"x","sat":null,"radar":null}')
    Sat._fetch_done(pane, ("sat", "radar"), 0)            # ran, got nothing
    assert Sat.sky_ready(pane) is True and Sat.feeds_down(pane) is True

    bundle.write_text('{"built":"x","sat":{"label":"s"}}')
    Sat._fetch_done(pane, ("sat",), 0)                    # the feeds answer
    assert Sat.feeds_down(pane) is False
    pane._stamp = None
    assert Sat.sky_ready(pane) is False, \
        "a real sky still has to reach the page before the wait ends"


def test_the_launcher_reads_the_feeds_off_the_imagery_globe():
    from types import SimpleNamespace
    G = frostbyte_gui.WeatherLauncherApp
    down = SimpleNamespace(satrad_globe=SimpleNamespace(feeds_down=lambda: True))
    assert G.globe_feeds_down(down) is True
    assert G.globe_feeds_down(SimpleNamespace(satrad_globe=None)) is False


def test_the_sample_globe_does_not_promise_a_build_it_cannot_get(tmp_path):
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    seed = _page_file(seed_dir, "global_300mb.html")
    owner = _Owner()
    owner.is_seed_globe = lambda path: os.path.dirname(
        os.path.abspath(path)) == str(seed_dir)
    feeds = {"down": False}
    owner.globe_feeds_down = lambda: feeds["down"]
    p = _panel(owner)
    assert p.show_globe(seed)
    assert "building now" in p.status.text()
    feeds["down"] = True                    # the boot's sky fetch failed
    p.refresh_seed_note()
    said = p.status.text()
    assert "sample" in said.lower() and "not live" in said
    assert "building now" not in said, said
    assert "could not reach" in said and "connection" in said, said
    p.status.setText("something newer")     # a newer line is not overwritten
    p.refresh_seed_note()
    assert p.status.text() == "something newer"


# --- where a save says it went ---------------------------------------------
def test_a_save_names_the_preview_tab_it_lands_on():
    """Captures dock on the Preview tab (_route_preview_batch), and the
    button is 🗺 Chart in Products; no line may send the reader looking
    for a product window or a '🗺 Chart' button."""
    import base64
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QPixmap
    owner = _Owner()
    owner._keep_globe_capture = lambda pm, label, where: "/dev/null"
    p = _panel(owner)
    p._globe_web = owner.web
    pm = QPixmap(8, 6)
    pm.fill(QColor("#123456"))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(buf, "PNG")
    png = ("data:image/png;base64,"
           + base64.b64encode(bytes(buf.data())).decode("ascii"))
    p._globe_captured(png, "300 mb Wind Speed")    # the page's own exporter answered
    said = p.status.text()
    assert said == "\U0001f4be Sent to the Preview tab — 300 mb Wind Speed", said
    tip = p.save_btn.toolTip()
    assert "product window" not in tip and "Preview tab" in tip
    p._save_current()                      # nothing on screen at all
    assert "Chart in Products" in p.status.text(), p.status.text()


# --- the Options card in the app -------------------------------------------
class _ProductsHost(QLabel):
    """A widget owner with a Products page behind it, the way the launcher
    is: MesoPanel parents itself to its owner, so the owner is a widget."""

    def _mapwin_in_products(self, *a, **k):
        return True, "armed"


def test_prefetch_is_hidden_where_no_click_can_reach_the_chart_queue():
    host = _ProductsHost()
    _kept.append(host)
    p = fb_mapwin.MesoPanel(host, lambda key: None, lambda *a, **k: None)
    _kept.append(p)
    assert p.prefetch.isHidden(), \
        "Prefetch looks live in a host where no click reaches the chart queue"
    assert not p.globe_auto.isHidden() and not p.roads.isHidden()
    bare = _panel()
    assert not bare.prefetch.isHidden(), \
        "a host that still draws charts lost its Prefetch switch"


def test_the_temps_switch_is_gone_from_a_globe_panel():
    """It styled a chart, the globe draws no stamps, and after the Saved-look
    dropdown left this bar there was no broadcast re-render for it to style
    either -- a control with no reachable effect. Evan, 2026-09-19: "drop the
    Temps switch from the rail." The stamps themselves stay ON for the charts
    this panel does draw, which is what the switch opened on."""
    p = _panel()
    assert not hasattr(p, "temp_stamps")
    argv, why = p.build_command("mslp")
    assert why is None and "--temp-stamps" in argv, argv


# ---------------------------------------------------------------------------
# A CACHED GLOBE THAT HAS FALLEN BEHIND says so, the way the sample does
#
# The shipped sample has always announced itself. A page off the cache was in
# exactly the same position and said nothing: a launch opens on the newest
# globe on disk, and after a night with the machine off that is yesterday's
# sky under a readout reading "live analysis". Evan, 2026-09-20, pointing at
# a globe valid 19 Sep 09Z at 06Z on the 20th: "here's what the installed app
# is showing for time and date".
# ---------------------------------------------------------------------------
def _valid_page(tmp_path, name, said):
    """A built page carrying the 'valid' line fb_meso_global bakes in."""
    return _page_file(tmp_path, name,
                      blob='{"meta":{"valid": "' + said + '"},"tiles":[]}')


def test_a_pages_claimed_valid_hour_is_read_off_the_page(tmp_path):
    """Off the payload, not the mtime: an archived page says the hour it was
    AIMED at, which the mtime gets wrong by however long ago you asked."""
    from datetime import datetime, timezone
    hour = _valid_page(tmp_path, "a.html", "19 Sep 2026 09Z")
    assert fb_mapwin.page_valid_utc(hour) == \
        datetime(2026, 9, 19, 9, tzinfo=timezone.utc)
    # THE REGRESSION: "%H%M" reads the two digits of "09Z" as hour 0 minute
    # 9, so the minute form tried first turns every analysis globe into one
    # a few minutes past midnight. The storm globe's real minute form still
    # has to parse.
    minute = _valid_page(tmp_path, "b.html", "20 Sep 2026 0617Z")
    assert fb_mapwin.page_valid_utc(minute) == \
        datetime(2026, 9, 20, 6, 17, tzinfo=timezone.utc)
    # A page that does not say, and one that is not there at all.
    assert fb_mapwin.page_valid_utc(_page_file(tmp_path, "c.html")) is None
    assert fb_mapwin.page_valid_utc(str(tmp_path / "gone.html")) is None
    assert fb_mapwin.page_age_h(str(tmp_path / "gone.html")) is None
    now = datetime(2026, 9, 20, 6, tzinfo=timezone.utc)
    assert fb_mapwin.page_age_h(hour, now=now) == 21


def test_a_stale_cached_globe_says_so_and_a_current_one_does_not(tmp_path):
    """The notice is for the reader who would otherwise have to parse the
    header to find out the map is a day old."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    old = _valid_page(tmp_path, "old.html",
                      (now - timedelta(hours=21)).strftime("%d %b %Y %HZ"))
    p = _panel(_Owner())
    assert p.show_globe(old)
    said = p.status.text()
    assert said.startswith(p._STALE_HEAD), said
    assert "hours old" in said and "building" in said, said

    # A page inside the window passes without comment -- the rota sweeping
    # the parameter wall legitimately leaves the last product an hour or two
    # behind, and flagging that would be crying wolf.
    fresh = _valid_page(tmp_path, "fresh.html",
                        (now - timedelta(hours=1)).strftime("%d %b %Y %HZ"))
    p2 = _panel(_Owner())
    assert p2.show_globe(fresh)
    assert not p2.status.text().startswith(p2._STALE_HEAD), p2.status.text()


def test_the_warning_comes_down_when_the_fresh_build_lands(tmp_path):
    """...and only our own warning does. Anything said since is newer news,
    the rule refresh_seed_note already follows."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    old = _valid_page(tmp_path, "old.html",
                      (now - timedelta(hours=30)).strftime("%d %b %Y %HZ"))
    new = _valid_page(tmp_path, "new.html", now.strftime("%d %b %Y %HZ"))
    p = _panel(_Owner())
    assert p.show_globe(old) and p.status.text().startswith(p._STALE_HEAD)
    assert p.show_globe(new)
    assert p.status.text() == "", p.status.text()

    assert p.show_globe(old) and p.status.text().startswith(p._STALE_HEAD)
    p.status.setText("something newer")
    assert p.show_globe(new)
    assert p.status.text() == "something newer"


def test_the_rail_readout_carries_the_age_of_a_stale_page(tmp_path):
    """"Live" is about WHERE THE RAIL IS PARKED, not how fresh the page under
    it is -- it read the same over a four-minute globe and a four-day one."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    old = _valid_page(tmp_path, "old.html",
                      (now - timedelta(hours=21)).strftime("%d %b %Y %HZ"))
    p = _panel(_Owner())
    assert p.show_globe(old)
    said = p._globe_time_lab.text()
    assert said.startswith("⦿ live analysis · "), said
    assert "21 h old" in said, said

    fresh = _valid_page(tmp_path, "fresh.html", now.strftime("%d %b %Y %HZ"))
    assert p.show_globe(fresh)
    assert p._globe_time_lab.text() == "⦿ live analysis"


def test_an_archived_page_is_old_on_purpose_and_is_not_flagged(tmp_path):
    """Browsing the archive IS asking for an older hour, and the readout
    already names the hour it went to. A warning there would fire on every
    step of the rail."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    old = _valid_page(tmp_path, "old.html",
                      (now - timedelta(hours=30)).strftime("%d %b %Y %HZ"))
    p = _panel(_Owner())
    p._globe_when = now - timedelta(hours=30)          # parked, on purpose
    assert p.show_globe(old)
    assert not p.status.text().startswith(p._STALE_HEAD), p.status.text()
    assert not p._globe_time_lab.text().startswith("⦿ live analysis")

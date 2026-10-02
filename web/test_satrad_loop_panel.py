"""The Satellite & Radar globe's loop, PANEL side: what the panel tells the
page about frames, and what it has stopped telling it.

Sibling to test_satrad_globe.py's panel section -- same fixtures, same
offscreen QApplication -- kept apart because these four rules are one
change with one story behind it, and that story is worth reading in one
place.

THE RULES THESE PIN.

1. `_frames_have` MEANS "FRAMES ON THE PAGE", AND ONLY A BUNDLE ANSWERS
   IT. It used to be set to the count the fetch ASKED for -- set by the
   COARSE stage, before a single back frame existed, and again at the end
   however many were actually built. A loop fetch that came back nine
   frames short of the dial therefore looked complete to the staleness
   test, so the missing frames were never asked for again until the whole
   bundle simply aged out five minutes later. A stage builds no frames; a
   stage does not get to answer how many there are.

2. THE COARSE STAGE IS ADDITIVE ONLY. It exists to sharpen the box in
   view out of tiles already on disk, so it may APPEND a sheet over
   ground the page has nothing finer for and it may not touch anything
   else -- and when it has nothing to add, which is every world-scale
   fetch, it pushes nothing at all. This is the panel's half of "it
   changes like this" (Evan, on first open): each push starts the page
   decoding, and the page repaints as each sheet lands, so a stage that
   re-pushes the picture already on screen buys a seconds-long repaint
   cascade and no new pixels.

3. A RELOADED PAGE GETS ITS TAIL BACK. The long loop's older frames are
   not in the bundle at all -- they stream over separately -- and the
   guard that keeps them from re-streaming is a signature built on the
   hash of the blob. After a reload the blob is the same blob, so the
   signature recomputed to the same value and the tail was silently never
   re-sent: a 96-frame loop came back from a page reload as an
   eight-frame one.

4. A STREAMED FRAME CARRIES ITS BUCKET, and its focus box when the fine
   half rode. The page keys frames by bucket now -- it has to, because
   two live world sheets on a quiet feed can share a `valid` -- so a tail
   frame arriving without one cannot be told apart from any other frame
   the page already holds.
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
from datetime import datetime, timedelta

# Qt first, at module scope, exactly as test_satrad_globe does it: the
# platform has to be chosen before frostbyte_gui imports, and Qt aborts the
# interpreter -- not the test -- when it cannot get one.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                            # noqa: E402

import fb_globe_overlays as GO                           # noqa: E402
# At module scope, before ANY QApplication can exist: QtWebEngine must be
# imported first or it refuses to load at all, and frostbyte_gui is what
# imports it. test_storm_globe_gui's lesson, kept in every file that opens
# a web view.
import frostbyte_gui                                     # noqa: E402

_APP = None            # the QApplication, kept alive -- see the panel below
_PANEL = None          # the widgets, closed on the way out


@pytest.fixture(scope="module", autouse=True)
def _close_widgets():
    """Tear the web view down BEFORE the interpreter goes.

    Not politeness: a QWebEnginePage still alive at exit takes the shared
    profile down with it ("Release of profile requested but WebEnginePage
    still not deleted") and the process ABORTS after the last assertion,
    which in CI reads as a failing file rather than a leak."""
    yield
    global _PANEL
    from PyQt6.QtWidgets import QApplication
    if _PANEL is not None:
        try:
            _PANEL.teardown()
            _PANEL.close()
            _PANEL.deleteLater()
        except Exception:                                     # noqa: BLE001
            pass
        _PANEL = None
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
        app.processEvents()


@pytest.fixture(autouse=True)
def started(monkeypatch):
    """Every QProcess this module might start, RECORDED rather than run --
    nothing here should reach the builder at all, and a test that quietly
    starts a five-bird mosaic build would take minutes to say so."""
    from PyQt6.QtCore import QProcess
    seen = []
    monkeypatch.setattr(QProcess, "start",
                        lambda self, *a: seen.append(tuple(a)))
    return seen


@pytest.fixture(scope="module")
def panel():
    """One SatRadGlobePanel, no launcher: unlike the meso pane it is
    self-contained -- its loop, its bundle file and its switches all live
    on the widget."""
    global _APP, _PANEL
    from PyQt6.QtWidgets import QApplication
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    _APP = QApplication.instance() or QApplication(["frostbyte-tests"])
    _PANEL = frostbyte_gui.SatRadGlobePanel()
    return _PANEL


@pytest.fixture
def sent(panel, monkeypatch):
    """Everything the panel says to the page, in order."""
    seen = []

    def _run(js, cb=None):
        seen.append(js)
        if cb is not None:
            cb(None)
        return True

    monkeypatch.setattr(panel, "_run_js", _run)
    return seen


@pytest.fixture
def quiet(panel):
    """Leave the module-scope panel exactly as it was found. Every test
    below drives real state onto it -- a blob, a focus, the loop switch --
    and the panel outlives them all."""
    keep = {k: getattr(panel, k, None) for k in
            ("_blob", "_have", "_stamp", "_focus", "_frames_have",
             "_more_sig", "_ready", "_aim_hot", "_product_have")}
    loop = panel.sw_loop.isChecked()
    owner = panel._owner
    yield
    for k, v in keep.items():
        setattr(panel, k, v)
    panel._owner = owner
    panel.sw_loop.blockSignals(True)
    panel.sw_loop.setChecked(loop)
    panel.sw_loop.blockSignals(False)
    panel._proc = None
    panel._stop_prewarm()


WORLD = {"img": "WORLDPNG", "extent": [-180.0, 180.0, -85.0, 85.0],
         "valid": "202609061200"}


def _page(**sat):
    """The blob the page is wearing, in the panel's own escaped form."""
    body = {"built": "2026-09-06T12:00Z",
            "sat": dict({"label": "the sky at 1200", "valid": "202609061200",
                         "product": "geocolor", "opaque": True,
                         "sheets": [WORLD]}, **sat),
            "radar": {"label": "echoes", "sheets": []}}
    return json.dumps(body, separators=(",", ":")).replace("</", "<\\/")


def _stage(tmp_path, name, sat):
    p = tmp_path / name
    p.write_text(json.dumps({"built": "2026-09-06T12:10Z", "sat": sat}))
    return str(p)


# ---------------------------------------------------------------------------
# 1. what _frames_have is allowed to mean
# ---------------------------------------------------------------------------
def test_frames_have_counts_the_page_not_the_ask(panel, sent, tmp_path,
                                                 quiet):
    """A bundle READ off disk knows how many frames it carries and says
    so; a build STAGE knows only what was asked for, and says nothing.

    The old line set `_frames_have` to the ask, from the coarse stage --
    which runs before any back frame has been built at all. The dial said
    24, the fetch built nine, and the panel believed it had 24 until the
    file aged out."""
    stored = tmp_path / "satrad_overlay.json"
    stored.write_text(json.dumps({
        "built": "x",
        "sat": {"label": "sky", "product": "geocolor", "sheets": [WORLD],
                "frames": [{"bucket": "202609061140", "sheets": []},
                           {"bucket": "202609061150", "sheets": []},
                           {"bucket": "202609061200", "sheets": []}]}}))
    panel._blob, panel._have, panel._frames_have = "", (), 1
    panel._adopt(str(stored))
    assert panel._frames_have == 4, \
        "the adopted bundle's own frame count was not read off it"

    # ...and now a stage lands on top of it, asking for twenty-four.
    panel._frames_have = 4
    panel._stamp = None
    ask = _stage(tmp_path, "b.coarse",
                 {"label": "cached tiles", "product": "geocolor",
                  "sheets": [{"img": "TILE", "extent": [30.0, 60.0,
                                                        15.0, 30.0]}]})
    panel._adopt_stage(ask, ("sat",), None, 24, kind="coarse")
    assert panel._frames_have == 4, "the coarse stage invented frames"
    panel._adopt_stage(ask, ("sat",), None, 24, kind="live")
    assert panel._frames_have == 4, "the live stage invented frames"


# ---------------------------------------------------------------------------
# 2. the coarse stage adds, or it says nothing
# ---------------------------------------------------------------------------
def test_the_coarse_stage_only_ever_adds_ground(panel, sent, tmp_path,
                                                quiet):
    """Sheets the page already has are left BYTE-IDENTICAL -- not
    re-serialised, not replaced by the coarse pass's own render of the
    same place -- and only genuinely new ground is appended. The rest of
    the bundle (the label the reader is looking at, the radar) is not
    touched at all."""
    panel._blob, panel._stamp = _page(), None
    held = json.dumps(WORLD, separators=(",", ":"))
    coarse = _stage(tmp_path, "add.coarse", {
        "label": "cached tiles", "valid": "202609061210",
        "product": "geocolor",
        "sheets": [
            # the same world it already wears, rebuilt this minute
            {"img": "REBUILT", "extent": [-180.0, 180.0, -85.0, 85.0],
             "valid": "202609061210"},
            # ...and one level-2 tile over the ground in view, which is
            # the entire reason the coarse stage exists
            {"img": "TILE", "extent": [30.0, 60.0, 15.0, 30.0],
             "valid": "202609061210"}]})
    assert panel._adopt_stage(coarse, ("sat", "radar"), None, 1,
                              kind="coarse") is True
    assert [j for j in sent if "FB_OVERLAY(" in j], "the tile never went up"
    assert held in panel._blob, "the sheet on screen was re-serialised"
    got = json.loads(panel._blob.replace("<\\/", "</"))
    assert [s["img"] for s in got["sat"]["sheets"]] == ["WORLDPNG", "TILE"], \
        "the coarse pass overwrote the world sheet instead of adding to it"
    assert got["sat"]["label"] == "the sky at 1200", \
        "an additive merge rewrote the label"
    assert got["radar"]["label"] == "echoes", \
        "the merge dropped the radar the page was showing"


def test_a_coarse_stage_with_nothing_finer_says_nothing(panel, sent,
                                                        tmp_path, quiet):
    """THE WORLD-SCALE CASE, and the common one: the reader has not zoomed,
    so every cached tile the coarse pass finds is the picture already on
    screen. Pushing it re-decodes two dozen sheets to draw the same sky.

    The extents are compared to three decimals on purpose -- they ride the
    wire rounded to four -- so the same tile is still the same tile
    whichever pass built it."""
    panel._blob, panel._stamp = _page(), None
    panel._push_bundle()
    was, stamp = panel._blob, panel._stamp
    del sent[:]
    coarse = _stage(tmp_path, "same.coarse", {
        "label": "cached tiles", "product": "geocolor",
        "sheets": [{"img": "REBUILT",
                    "extent": [-180.0, 180.0001, -85.0, 85.0],
                    "valid": "202609061210"}]})
    assert panel._adopt_stage(coarse, ("sat",), None, 1,
                              kind="coarse") is False
    assert not [j for j in sent if "FB_OVERLAY(" in j], \
        "a coarse stage with nothing to add repainted the globe anyway"
    assert panel._blob == was and panel._stamp == stamp


def test_a_page_with_nothing_to_keep_takes_the_coarse_bundle_whole(
        panel, sent, tmp_path, quiet):
    """Additive is about preserving a picture. Where there is none -- a
    cold page, or one wearing the other imagery product -- the cached
    tiles are pure gain and go up as they came."""
    coarse = _stage(tmp_path, "cold.coarse", {
        "label": "cached tiles", "product": "geocolor",
        "sheets": [{"img": "TILE", "extent": [30.0, 60.0, 15.0, 30.0]}]})
    panel._blob, panel._stamp = "", None
    assert panel._adopt_stage(coarse, ("sat",), None, 1,
                              kind="coarse") is True
    assert json.loads(panel._blob.replace("<\\/", "</"))["sat"]["label"] \
        == "cached tiles"
    # ...and the style picker moved between the two: geocolor tiles have
    # no business being appended to a sandwich sky.
    panel._blob, panel._stamp = _page(product="sandwich"), None
    assert panel._adopt_stage(coarse, ("sat",), None, 1,
                              kind="coarse") is True
    got = json.loads(panel._blob.replace("<\\/", "</"))
    assert [s["img"] for s in got["sat"]["sheets"]] == ["TILE"], \
        "a sandwich page grew geocolor sheets"


def test_the_live_stage_still_replaces_and_no_longer_keeps_frames(
        panel, sent, tmp_path, quiet):
    """The other kind, unchanged in the half that matters: the live stage
    IS the current sky and replaces the layers it carries.

    What it has stopped doing is carrying the page's frames forward. The
    panel only ever saw the newest few embedded ones -- the long tail
    streamed over separately and was never in this blob -- so re-attaching
    them here preserved eight frames and let the reader watch the other
    eighty-eight vanish on every five-minute refresh. The page merges its
    own frame list by bucket now, which is the only place it can be done
    at all."""
    panel._blob = _page(frames=[{"bucket": "202609061150", "sheets": []}])
    panel._stamp = None
    live = _stage(tmp_path, "live.stage", {
        "label": "the sky at 1210", "valid": "202609061210",
        "product": "geocolor",
        "sheets": [{"img": "FRESH", "extent": [-180.0, 180.0, -85.0, 85.0],
                    "valid": "202609061210"}]})
    assert panel._adopt_stage(live, ("sat", "radar"), None, 6,
                              kind="live") is True
    got = json.loads(panel._blob.replace("<\\/", "</"))
    assert got["sat"]["label"] == "the sky at 1210", "the live sky lost"
    assert [s["img"] for s in got["sat"]["sheets"]] == ["FRESH"]
    assert "frames" not in got["sat"], \
        "the panel is still trying to keep the page's frames for it"
    assert got["radar"]["label"] == "echoes", "the live stage blanked radar"


# ---------------------------------------------------------------------------
# 3. a reloaded page gets its tail back
# ---------------------------------------------------------------------------
def _tail_cache(tmp_path, tag, anchor, want, stride=1):
    """The older loop buckets, on disk, as the builder leaves them."""
    made = []
    for i in range(want - 1, GO.FRAME_EMBED_MAX, -1):
        bucket = (anchor - timedelta(minutes=GO.LOOP_STEP_MIN * stride * i)
                  ).strftime("%Y%m%d%H%M")
        GO._frame_cache_write(
            str(tmp_path), "sat_%s_%s" % (tag, bucket),
            [-180, 180, -85, 85], 6.0,
            {"valid": bucket,
             "sheets": [{"img": "AAAA", "extent": [-180, 180, -85, 85],
                         "valid": bucket}]})
        made.append(bucket)
    return made


def test_a_reloaded_page_is_handed_the_tail_again(panel, sent, tmp_path,
                                                  monkeypatch, quiet):
    """The guard that stops a tail re-streaming for nothing is a signature
    over (stamp, product, anchor, stride, count) -- and the stamp is the
    hash of the blob. A reload does not change the blob, so the signature
    recomputed identically and the tail was never re-sent: the page came
    back holding only the eight frames embedded in the bundle, and the
    reader's 96-frame loop was an eight-frame one until the next fetch.

    _load_done clears the signature for the same reason it clears the
    stamp and the sector boxes -- a fresh page holds NOTHING."""
    class _Owner:
        _satrad_loop_frames = 12
        _satrad_loop_stride = 1

    anchor = datetime(2026, 9, 6, 12, 0)
    monkeypatch.setattr(GO, "_loop_anchor", lambda: anchor)
    monkeypatch.setattr(panel, "_frame_cache_dir", lambda: str(tmp_path))
    panel._owner = _Owner()
    panel.sw_loop.blockSignals(True)
    panel.sw_loop.setChecked(True)
    panel.sw_loop.blockSignals(False)
    tag = GO._imagery_resolve(panel.product_wanted())[3]
    buckets = _tail_cache(tmp_path, tag, anchor, 12)
    assert buckets, "no tail buckets were written"

    panel._ready, panel._aim_hot = True, False
    panel._blob, panel._stamp, panel._more_sig = _page(), None, None
    panel._push_bundle()
    panel._push_more_frames()
    assert [j for j in sent if "FB_FRAMES_MORE" in j], "the tail never went"

    # the same page, still holding the same blob: nothing to re-send
    del sent[:]
    panel._push_more_frames()
    assert not [j for j in sent if "FB_FRAMES_MORE" in j], \
        "an unchanged loop re-streamed its tail"

    # ...and now the page reloads. Same blob, same hash, empty page.
    del sent[:]
    panel._load_done(True)
    more = [j for j in sent if "FB_FRAMES_MORE" in j]
    assert more, "a reloaded page was never handed the tail again"
    frames = []
    for js in more:
        frames += json.loads(js[js.index("("):].split("'sat', ", 1)[1]
                             .rsplit(");", 1)[0])
    assert [f["bucket"] for f in frames] == buckets, \
        "the re-streamed tail is not the cached tail, oldest first"


# ---------------------------------------------------------------------------
# 4. what a streamed frame says about itself
# ---------------------------------------------------------------------------
def test_a_streamed_frame_carries_its_bucket_and_its_focus(panel, tmp_path,
                                                           monkeypatch,
                                                           quiet):
    """The bucket always -- it is the frame's identity on the page, and a
    quiet feed can give two frames the same `valid`. The focus box only
    when the fine half actually matched the view: it is what tells the
    page which frames are sharp for the ground it is showing, so claiming
    it over a world sheet would let a blurry frame into a sharpened loop.
    """
    monkeypatch.setattr(panel, "_frame_cache_dir", lambda: str(tmp_path))
    tag = GO._imagery_resolve(panel.product_wanted())[3]
    box = [-106.0, -66.0, 23.0, 39.0]
    panel._focus = list(box)
    for bucket, fine in (("202609061140", box),          # this view
                         ("202609061150", [0.0, 30.0, 0.0, 30.0]),  # another
                         ("202609061200", None)):        # world only
        GO._frame_cache_write(
            str(tmp_path), "sat_%s_%s" % (tag, bucket),
            [-180, 180, -85, 85], 6.0,
            {"valid": bucket,
             "sheets": [{"img": "AAAA", "extent": [-180, 180, -85, 85],
                         "valid": bucket}]})
        if fine is not None:
            GO._frame_cache_write(
                str(tmp_path), "satf_%s_%s" % (tag, bucket), fine, 20.0,
                {"valid": bucket,
                 "sheets": [{"img": "BBBB", "extent": fine,
                             "valid": bucket}]})

    mine = panel._read_cached_frame(tag, "202609061140")
    assert mine["bucket"] == "202609061140"
    assert mine["focus"] == [round(v, 3) for v in box], \
        "the frame never said which box its fine half was built for"
    assert len(mine["sheets"]) == 2

    other = panel._read_cached_frame(tag, "202609061150")
    assert other["bucket"] == "202609061150"
    assert "focus" not in other, \
        "a frame whose fine half was another view's claimed this one"
    assert len(other["sheets"]) == 1

    bare = panel._read_cached_frame(tag, "202609061200")
    assert bare["bucket"] == "202609061200" and "focus" not in bare
    assert panel._read_cached_frame(tag, "202609060000") is None, \
        "an unbuilt bucket answered something"


# ---------------------------------------------------------------------------
# 5. the gate: what the panel promises the page, and when it stops asking
# ---------------------------------------------------------------------------
def _bundle(tmp_path, panel, monkeypatch, loop=None, name="satrad.json"):
    """A finished bundle on disk, wearing the sat.loop the builder writes."""
    sat = {"label": "sky", "valid": "202609061200", "product": "sandwich",
           "opaque": True, "sheets": [WORLD]}
    if loop is not None:
        sat["loop"] = loop
    p = tmp_path / name
    p.write_text(json.dumps({"built": "2026-09-06T12:00Z", "sat": sat,
                             "radar": {"label": "echoes", "sheets": []}}))
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    monkeypatch.setattr(panel, "_frame_cache_dir", lambda: str(tmp_path))
    return str(p)


def _looping(panel, frames=12):
    """The panel with the loop switch on and the rail's dial at `frames`."""
    class _Owner:
        _satrad_loop_frames = frames
        _satrad_loop_stride = 1
        _satrad_loop_fps = 10

    panel._owner = _Owner()
    panel.sw_loop.blockSignals(True)
    panel.sw_loop.setChecked(True)
    panel.sw_loop.blockSignals(False)
    panel._ready = True
    return panel


def _shots(monkeypatch):
    """Every QTimer.singleShot the panel schedules, rather than one that
    fires -- there is no event loop running under a pytest assertion."""
    from PyQt6.QtCore import QTimer
    fired = []
    monkeypatch.setattr(QTimer, "singleShot",
                        staticmethod(lambda ms, cb: fired.append((ms, cb))))
    return fired


def test_a_loop_still_short_chains_the_next_pass_back_to_back(
        panel, sent, tmp_path, monkeypatch, quiet):
    """WHAT BOUNDS THE WAIT. The builder makes at most eight uncached
    buckets per run, and the panel used to refetch only once the bundle had
    aged five minutes -- so a ninety-six frame loop took over an hour to
    fill and played partial the whole way through. A pass that came back
    short but DEEPER than it found the loop is a pass that made progress,
    and the answer to progress is another pass a second later: the dial's
    twelve is two passes cold and one warm.

    Progress is measured in frames GAINED, never in `built`. The builder
    spends a bucket's turn before it knows whether the mosaic will answer,
    so a feed that has genuinely run out still reports its whole budget
    spent -- chaining on that would refetch the planet once a second for
    as long as the tab was open. A pass that gained nothing is the other
    case entirely (below) and must not chain."""
    _looping(panel, 12)
    panel._frames_have = 1              # a cold page: nothing on it yet
    _bundle(tmp_path, panel, monkeypatch,
            loop={"want": 12, "have": 5, "built": 4})
    fired = _shots(monkeypatch)

    panel._fetch_done(panel.wanted(), 0, None, 12, "sandwich", 1)
    assert panel._frames_have == 5, "the ask answered for the bundle again"
    assert panel._loop_pass == 1
    assert [ms for ms, _cb in fired] == [1000], "no next pass was chained"
    assert fired[0][1] == panel.wake
    assert panel.status.text() == "▶ Building the loop… 5/12 (pass 1)"
    assert panel._loop_cap is None, "a feed still building was called empty"

    # ...and the pass after that one counts, so long as it too came back
    # deeper than it started.
    del fired[:]
    _bundle(tmp_path, panel, monkeypatch,
            loop={"want": 12, "have": 9, "built": 4}, name="deeper.json")
    panel._fetch_done(panel.wanted(), 0, None, 12, "sandwich", 1)
    assert panel._loop_pass == 2
    assert panel.status.text().endswith("(pass 2)")

    # ...until the loop is whole, when the chain ends and the count clears.
    del fired[:]
    _bundle(tmp_path, panel, monkeypatch,
            loop={"want": 12, "have": 12, "built": 1}, name="full.json")
    panel._fetch_done(panel.wanted(), 0, None, 12, "sandwich", 1)
    assert panel._frames_have == 12 and panel._loop_pass == 0
    assert not fired, "a finished loop chained another pass"
    assert panel.status.text().startswith("🌍 Live · ")
    # What comes next is the SHARPENING pass, not a thirteenth frame --
    # the whole image is finally up, which is the one condition under
    # which the box in view reaches the builder at all (_whole_image_up).
    # It is the pointer clock that starts it, so the panel hands the
    # settle count back rather than firing a timer at a camera that may
    # still be spinning.
    assert panel._settle == 0 and panel._settle_box is None


def test_a_feed_with_no_more_sky_is_asked_once_per_bucket(
        panel, sent, tmp_path, monkeypatch, quiet):
    """Short AND no deeper than the pass before it means the sky is not
    there to be had -- the bird was off, the archive stops where it stops,
    the buckets are simply not on the server. The page is capped at what
    exists so it plays the frames it has instead of holding out forever,
    the reader is told why, and the tick stops asking the identical
    question every twenty seconds.

    Note what is NOT consulted: `built`. The builder counts a bucket the
    moment it starts one, and a bucket the feed cannot answer for still
    costs its turn, so a dead feed reports its full budget spent on every
    pass forever. Frames gained is the only honest signal.

    The cap carries the ANCHOR BUCKET, which is what makes it expire by
    itself: the moment the clock rolls into a new scan there is genuinely
    something new to go and get, and the panel goes and gets it."""
    from datetime import datetime as _dt
    _looping(panel, 12)
    # The pass before this one already brought five frames home; this one
    # spent its whole budget and brought nothing.
    panel._frames_have = 5
    _bundle(tmp_path, panel, monkeypatch,
            loop={"want": 12, "have": 5, "built": 8})
    fired = _shots(monkeypatch)
    at = _dt(2026, 9, 6, 12, 20)
    monkeypatch.setattr(GO, "_loop_anchor", lambda: at)

    panel._fetch_done(panel.wanted(), 0, None, 12, "sandwich", 1)
    assert not fired, "a feed with nothing to build was asked again in a second"
    assert panel._loop_cap == panel._loop_key(), "the refusal was not recorded"
    assert panel.status.text() == "▶ 5 of 12 frames — the feed has no more"
    assert [j for j in sent if "FB_LOOP_EXPECT(5," in j], \
        "the page was left holding out for frames that are never coming"

    # ...and the twenty-second layer re-push must not quietly take it back.
    # The flags go out on a timer whether anything moved or not, and a
    # re-push that promised the dial's twelve again would put the page
    # straight back to waiting for sky that does not exist.
    del sent[:]
    panel._push_layers()
    asks = [j for j in sent if "FB_LOOP_EXPECT" in j]
    assert asks and all("FB_LOOP_EXPECT(5," in j for j in asks), \
        "the layer tick un-capped the loop"

    # The tick now declines to refetch -- and it is the CAP declining, not
    # the age: the same panel with the cap cleared fetches on the spot.
    asked = []
    monkeypatch.setattr(panel, "_start_fetch",
                        lambda w, p, b, st: asked.append(st))
    panel._aim_hot = True
    panel._tick()
    assert asked == [False], "a capped loop went back to the feed anyway"

    panel._aim_hot = True
    panel._loop_cap = None
    panel._tick()
    assert asked[-1] is True, "nothing but the cap was holding the fetch off"

    # ...and the bucket rolls. Same dial, same view, new sky to ask for.
    panel._loop_cap = panel._loop_key()
    monkeypatch.setattr(GO, "_loop_anchor", lambda: _dt(2026, 9, 6, 12, 30))
    panel._aim_hot = True
    panel._tick()
    assert asked[-1] is True, "the cap outlived the bucket it was recorded for"


def test_the_page_is_told_what_is_coming_before_the_builder_starts(
        panel, tmp_path, monkeypatch, quiet):
    """ORDER IS THE WHOLE POINT. The builder stages its answer -- the live
    sky first, the back frames behind it -- and every stage that lands arms
    the loop again. A page still believing the last ask would start the
    clock on the two frames it can see and play a flicker for the length of
    the build, which is exactly what "it changes like this" looked like.

    Both halves are recorded onto ONE list, because the claim is about
    their order and two lists cannot make it."""
    from PyQt6.QtCore import QProcess
    _looping(panel, 24)
    log = []
    monkeypatch.setattr(panel, "_run_js",
                        lambda js, cb=None: (log.append(("js", js)),
                                             cb(None) if cb else None,
                                             True)[-1])
    monkeypatch.setattr(QProcess, "start",
                        lambda self, *a: log.append(("proc", a)))
    panel._start_fetch(panel.wanted(), str(tmp_path / "b.json"),
                       [30.0, 60.0, 15.0, 30.0], True)

    kinds = [k for k, _v in log]
    told = [i for i, (k, v) in enumerate(log)
            if k == "js" and "FB_LOOP_EXPECT" in v]
    assert told, "the page was never told how many frames were coming"
    assert kinds.index("proc") > told[0], \
        "the builder started before the page knew what to expect"
    ask = log[told[0]][1]
    assert "FB_LOOP_EXPECT(24," in ask
    sig = json.loads(ask[ask.index("(") + 1:].split(", ", 1)[1]
                     .rsplit(");", 1)[0])
    # ...and the loop being ordered is the UN-AIMED one: nothing is on the
    # page yet, so this pass builds the whole picture and the reader's own
    # box is the pass after it (SatRadGlobePanel._whole_image_up). The
    # signature has to say so, or the page would match the frames that
    # arrive against a focus they were never built for.
    assert sig == {"product": "sandwich", "stride": 1, "focus": None}, \
        "the signature does not describe the loop that was ordered"

    # The picture lands; now the same ask is the sharpening pass, and the
    # signature moves with it so the page counts the sharp frames in
    # rather than playing a lap that mixes them with the coarse ones.
    del log[:]
    panel._proc = None
    panel._blob = '{"sat":{"sheets":[]}}'
    panel._stamp, panel._have = hash(panel._blob), panel.wanted()
    panel._product_have, panel._stride_have = panel.product_wanted(), 1
    panel._frames_have = 24
    panel._start_fetch(panel.wanted(), str(tmp_path / "b.json"),
                       [30.0, 60.0, 15.0, 30.0], True)
    ask = [v for k, v in log if k == "js" and "FB_LOOP_EXPECT" in v][0]
    sig = json.loads(ask[ask.index("(") + 1:].split(", ", 1)[1]
                     .rsplit(");", 1)[0])
    assert sig["focus"] == [30.0, 60.0, 15.0, 30.0], \
        "a complete picture was never sharpened"


def test_a_single_frame_fetch_promises_nothing(panel, tmp_path, monkeypatch,
                                               quiet):
    """The loop switch is off, so there is no loop to gate. Saying so
    anyway would arm a page that was never asked to play anything."""
    from PyQt6.QtCore import QProcess
    panel._owner = None
    panel.sw_loop.blockSignals(True)
    panel.sw_loop.setChecked(False)
    panel.sw_loop.blockSignals(False)
    log = []
    monkeypatch.setattr(panel, "_run_js",
                        lambda js, cb=None: (log.append(js),
                                             cb(None) if cb else None,
                                             True)[-1])
    monkeypatch.setattr(QProcess, "start", lambda self, *a: None)
    panel._start_fetch(panel.wanted(), str(tmp_path / "b.json"), None, True)
    assert not [j for j in log if "FB_LOOP_EXPECT" in j]


# ---------------------------------------------------------------------------
# 6. speed is playback, and playback is never a reason to fetch
# ---------------------------------------------------------------------------
def test_speed_reaches_the_page_and_buys_no_fetch(panel, sent, started,
                                                  quiet):
    """The rail's − / + row is the flat loop player's control, and it
    changes only how fast the page plays what it is already holding. A
    speed button that marked the bundle stale would rebuild an hour of
    satellite to show the same frames slightly faster."""
    assert panel.set_fps(20) is True
    assert [j for j in sent if "FB_LOOP_SPEED(20)" in j], \
        "the speed never left the panel"
    assert not started, "tapping + started a builder"

    # Clamped at both ends: the page's own range is 1..30, and a number
    # outside it is a hold or a runaway timer rather than an animation.
    del sent[:]
    panel.set_fps(99)
    panel.set_fps(0)
    assert [j for j in sent if "FB_LOOP_SPEED(30)" in j]
    assert [j for j in sent if "FB_LOOP_SPEED(1)" in j]


def test_the_speed_the_panel_pushes_is_the_rails(panel, quiet):
    """One number, one home: the rail owns it, the panel reads it, and a
    launcher that never set it gets the flat player's ten."""
    class _Owner:
        _satrad_loop_fps = 24

    panel._owner = _Owner()
    assert panel.fps_wanted() == 24
    _Owner._satrad_loop_fps = 400
    assert panel.fps_wanted() == 30
    _Owner._satrad_loop_fps = "not a number"
    assert panel.fps_wanted() == 10
    panel._owner = None
    assert panel.fps_wanted() == 10


def test_satrad_loop_fps_survives_a_relaunch(tmp_path):
    """The config key round-trip, on the two launcher methods that own it
    and nothing else -- building a whole main window to read one integer
    back would cost seconds and a web view.

    Clamped rather than rung-checked on the way in: this control is a
    continuous nudge, so any whole number in range is a real answer and
    only nonsense from a hand-edited file has to be caught."""
    App = frostbyte_gui.WeatherLauncherApp

    class _Cfg:
        NEXRAD_PRODUCT_MENU = App.NEXRAD_PRODUCT_MENU
        NEXRAD_IMAGE_COUNTS = App.NEXRAD_IMAGE_COUNTS
        NEXRAD_PANE_COUNTS = App.NEXRAD_PANE_COUNTS
        NEXRAD_PANE_DEFAULTS = App.NEXRAD_PANE_DEFAULTS
        NEXRAD_THR_FAMILIES = App.NEXRAD_THR_FAMILIES
        _nexrad_product_codes = App._nexrad_product_codes
        _update_config = App._update_config
        _load_settings = App._load_settings

        def _config_path(self):
            return str(tmp_path / "settings.json")

    cfg = _Cfg()
    cfg._load_settings()
    assert cfg._satrad_loop_fps == 10, "the flat player's default is not ours"

    cfg._update_config(satrad_loop_fps=17)
    cfg._load_settings()
    assert cfg._satrad_loop_fps == 17

    for wrote, reads in ((99, 30), (0, 1), (-4, 1), ("eight", 10)):
        cfg._update_config(satrad_loop_fps=wrote)
        cfg._load_settings()
        assert cfg._satrad_loop_fps == reads, wrote


def test_an_upgrade_keeps_the_old_players_loop_dials(tmp_path):
    """0.4.0 kept each map's loop depth and interval in its player bar's two
    combos, saved in the tab's picker state; the rail's dials replaced them
    under new keys with a default of 6, and nothing read the old ones. Every
    upgrader's loop halved, and a 48 f / 2n reader came back at 6 / all."""
    App = frostbyte_gui.WeatherLauncherApp

    class _Cfg:
        NEXRAD_PRODUCT_MENU = App.NEXRAD_PRODUCT_MENU
        NEXRAD_IMAGE_COUNTS = App.NEXRAD_IMAGE_COUNTS
        NEXRAD_PANE_COUNTS = App.NEXRAD_PANE_COUNTS
        NEXRAD_PANE_DEFAULTS = App.NEXRAD_PANE_DEFAULTS
        NEXRAD_THR_FAMILIES = App.NEXRAD_THR_FAMILIES
        _nexrad_product_codes = App._nexrad_product_codes
        _load_settings = App._load_settings

        def _config_path(self):
            return str(tmp_path / "settings.json")

    def load(data):
        (tmp_path / "settings.json").write_text(json.dumps(data))
        cfg = _Cfg()
        cfg._load_settings()
        return cfg._satrad_loop_frames, cfg._satrad_loop_stride

    sat = ("QStackedWidget@tab:Satellite/QWidget@0/SatSectorMapPanel@1/"
           "MapPlayerControls@4/QComboBox@")
    rad = ("QStackedWidget@tab:Radar/QWidget@0/RadarMapPanel@1/"
           "MapPlayerControls@4/QComboBox@")
    keyed = {"Satellite & Radar": {
        "@sat_sat": ["combo", "GOES-19 (East)"],
        rad + "6": ["combo", "24 f"], rad + "7": ["combo", "4n"],
        sat + "6": ["combo", "48 f"], sat + "7": ["combo", "2n"]}}
    assert load({"ui_state": keyed}) == (48, 2)

    # the older positional snapshot
    positional = {"Satellite & Radar": [
        ["combo", "GOES-19 (East)"], ["check", True], ["combo", "96 f"],
        ["combo", "12n"], ["line", "12"], ["combo", "12 f"], ["combo", "all"]]}
    assert load({"ui_state": positional}) == (96, 12)

    # an untouched 0.4.0 player: its own defaults, not the new 6
    fresh = {"Satellite & Radar": {sat + "6": ["combo", "12 f"],
                                   sat + "7": ["combo", "all"]}}
    assert load({"ui_state": fresh}) == (12, 1)

    # the new keys win whenever they are there, and a file with no old
    # player (a fresh install, or one saved since) keeps the new default
    assert load({"ui_state": keyed, "satrad_loop_frames": 24,
                 "satrad_loop_stride": 1}) == (24, 1)
    assert load({"ui_state": {"Satellite & Radar": {
        "@sat_sat": ["combo", "GOES-19 (East)"]}}}) == (6, 1)
    assert load({}) == (6, 1)


# ---------------------------------------------------------------------------
# 7. the status line belongs to the page
# ---------------------------------------------------------------------------
def _say(panel, **loop):
    """One turn of the pointer clock, with the page answering `loop`."""
    panel._sector_picked(json.dumps({"pick": None, "on": False,
                                     "play": False, "loop": loop or None}))
    return panel.status.text()


def test_the_status_line_counts_what_the_page_holds(panel, quiet,
                                                    monkeypatch):
    """The panel is the one party that cannot know. It counts what the
    builder said it wrote, while the reader is looking at a globe that is
    still decoding those sheets and rendering them for this view -- so the
    bar said "looping" over a loop that had not started, and counted frames
    the page had thrown away for belonging to another zoom.

    Here the panel believes it has all twelve and the page says five."""
    _looping(panel, 12)
    panel._frames_have, panel._loop_pass = 12, 0
    assert _say(panel, want=12, have=5, rendered=0, playing=False, fps=10) \
        == "▶ Building the loop… 5/12"

    # The panel's own pass number is worth keeping beside the page's count:
    # it is the difference between a loop filling and one that has stopped.
    panel._loop_pass = 2
    assert _say(panel, want=12, have=5, rendered=0, playing=False, fps=10) \
        == "▶ Building the loop… 5/12 (pass 2)"

    # Every frame is in and none of them is drawn yet: still not looping.
    panel._loop_pass = 0
    assert _say(panel, want=12, have=12, rendered=7, playing=False, fps=10) \
        == "▶ Rendering the loop… 7/12"

    # ...and the clock starts. The speed is the page's too -- it is the one
    # that knows whether it took the number.
    assert _say(panel, want=12, have=12, rendered=12, playing=True, fps=20) \
        == "▶ Looping · 12 frames · 20 fps"

    # A capped loop plays, and says what it is: the page's `want` was
    # trimmed to what exists, so reporting THAT back would tell the reader
    # they got the loop they asked for.
    monkeypatch.setattr(GO, "_loop_anchor",
                        lambda: __import__("datetime").datetime(
                            2026, 9, 6, 12, 20))
    panel._loop_cap = panel._loop_key()
    assert _say(panel, want=5, have=5, rendered=5, playing=True, fps=10) \
        == "▶ 5 of 12 frames — the feed has no more"


def test_a_page_with_no_loop_leaves_the_status_line_alone(panel, quiet):
    """Every other thing this pane does owns that line -- the fetch's own
    narration, the sector chooser, the page build that failed. A pane whose
    loop switch is off must not spend the status bar on it."""
    _looping(panel, 12)
    panel.status.setText("🔎 Sharpening the view…")
    assert _say(panel) == "🔎 Sharpening the view…"
    assert _say(panel, want=1, have=1, rendered=1, playing=False, fps=10) \
        == "🔎 Sharpening the view…"


# ---------------------------------------------------------------------------
# 7. frames reach the page AS THEY ARE BUILT, and the loop sharpens after
#    it plays rather than instead of playing
# ---------------------------------------------------------------------------
def _cache_frame(tmp_path, name, frame, extent=(-180, 180, -85, 85)):
    (tmp_path / (name + ".json")).write_text(json.dumps(
        {"ppd": 6.0, "extent": list(extent), "frame": frame}))


def test_an_announced_bucket_goes_to_the_page_at_once(panel, sent, tmp_path,
                                                      monkeypatch, quiet):
    """The builder used to be heard from when a whole pass ended, so the
    page's counter stood still for minutes at a time. Each bucket is said
    aloud on stdout now ("FRAME sat <bucket>") the moment its cache file
    exists, and the panel reads THAT FILE and hands it over -- the name
    crosses the pipe, never the megabyte. Radar's buckets the same way."""
    _looping(panel, 48)
    monkeypatch.setattr(panel, "_frame_cache_dir", lambda: str(tmp_path))
    tag = GO._imagery_resolve(panel.product_wanted())[3]
    _cache_frame(tmp_path, "sat_%s_202609061150" % tag,
                 {"valid": "11:50 UTC", "sheets": [dict(WORLD, img="S1150")]})
    _cache_frame(tmp_path, "radar_202609061150",
                 {"valid": "11:50", "sheets": [dict(WORLD, img="R1150")]})

    class _Proc:
        def __init__(self, text):
            self._t = text.encode()

        def readAllStandardOutput(self):
            t, self._t = self._t, b""
            return t

    panel._out_buf = ""
    panel._fetch_output(_Proc("FRAME sat 202609061150\nFRAME radar "
                              "202609061150\nFRAME sat 202609069999\n"),
                        panel.wanted(), None, 48)
    pushes = [js for js in sent if "FB_FRAMES_MORE" in js]
    assert len(pushes) == 2, \
        "a bucket with no file behind it reached the page: %r" % pushes
    assert "FB_FRAMES_MORE('sat'" in pushes[0] and "S1150" in pushes[0]
    assert '"bucket": "202609061150"' in pushes[0] \
        or '"bucket":"202609061150"' in pushes[0]
    assert "FB_FRAMES_MORE('radar'" in pushes[1] and "R1150" in pushes[1]


def test_a_chained_pass_does_not_pay_for_the_live_sky_again(
        panel, sent, started, tmp_path, monkeypatch, quiet):
    """The first pass of a loop puts the sharp live sky up before any back
    frame is built. Every CHAINED pass used to do the same -- radar and
    all -- in front of its dozen buckets: most of a minute of nothing, six
    times over on a forty-eight frame dial."""
    _looping(panel, 48)
    monkeypatch.setattr(panel, "_frame_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(frostbyte_gui, "_start_lane",
                        lambda proc, exe, argv: started.append(tuple(argv)))
    panel._stamp, panel._blob = None, ""
    panel._loop_pass = 0
    panel._start_fetch(panel.wanted(), str(tmp_path / "b.json"), None, True)
    assert "--skip-live" not in started[-1], "the first pass skipped the sky"
    panel._proc = None
    panel._stamp, panel._loop_pass = 12345, 1
    panel._start_fetch(panel.wanted(), str(tmp_path / "b.json"), None, True)
    assert "--skip-live" in started[-1]
    assert "--stage" in started[-1] and "--frames" in started[-1]


def test_the_page_is_not_promised_a_sharpening_nobody_will_build(
        panel, quiet):
    """At a wide view the world frame already is the picture and the
    builder makes no fine halves (fb_globe_overlays.frame_focus_ppd). The
    panel used to sign the loop with the box anyway, and the page sat at
    "Sharpening the loop for this view… 1/48" over a finished loop for as
    long as the tab stayed open. One rule, asked from both sides."""
    _looping(panel, 48)
    wide = [60.0, 200.0, -35.0, 35.0]            # the whole disc in view
    tight = [120.0, 140.0, 10.0, 30.0]
    assert GO.frame_focus_ppd(wide) is None
    assert GO.frame_focus_ppd(tight) is not None
    assert panel.loop_sig(wide)["focus"] is None
    assert panel.loop_sig(tight)["focus"] == tight


def test_a_whole_loop_chains_sharpening_passes_until_one_gains_nothing(
        panel, sent, tmp_path, monkeypatch, quiet):
    """The loop fills with world sheets FIRST -- all of it playing soft
    beats four sharp frames and a counter -- so for a zoomed view `have`
    reaching the dial is no longer the end of the work. The fine halves are
    passes of their own, chained exactly as the filling passes are and
    ended the same way: by a pass that sharpened nothing more."""
    _looping(panel, 12)
    box = [120.0, 140.0, 10.0, 30.0]
    fired = _shots(monkeypatch)
    panel._built_have = None
    _bundle(tmp_path, panel, monkeypatch,
            loop={"want": 12, "have": 12, "built": 12, "sharp": 7})
    panel._fetch_done(panel.wanted(), 0, box, 12, "sandwich", 1)
    assert [ms for ms, _cb in fired] == [1000], "no sharpening pass chained"
    assert panel._sharpen_due is True
    assert panel.status.text() == \
        "▶ Sharpening the loop for this view… 7/12"

    del fired[:]
    _bundle(tmp_path, panel, monkeypatch,
            loop={"want": 12, "have": 12, "built": 5, "sharp": 12},
            name="sharp.json")
    panel._sharpen_due = False
    panel._fetch_done(panel.wanted(), 0, box, 12, "sandwich", 1)
    assert not fired and panel._sharpen_due is False, \
        "a loop already sharp chained another pass"

    # ...and a pass that gained nothing (a bird missing over the box: those
    # frames play coarse on purpose) is the end of it, not a spin.
    del fired[:]
    panel._built_have = None
    for name in ("a.json", "b.json"):
        _bundle(tmp_path, panel, monkeypatch,
                loop={"want": 12, "have": 12, "built": 3, "sharp": 9},
                name=name)
        panel._fetch_done(panel.wanted(), 0, box, 12, "sandwich", 1)
    assert len(fired) == 1, \
        "a sharpening pass that gained nothing was chained again: %r" % fired


def test_the_tail_is_the_loop_the_builder_named(panel, sent, tmp_path,
                                                monkeypatch, quiet):
    """ONE CLOCK PER LOOP. With Meteosat-9's share in view the builder
    steps on thirty minutes, and it steps past a bucket a painting bird
    has no scan of its own in -- so the tail is no longer "every ten
    minutes back from the anchor", and counting it that way streamed the
    page frames from a different loop (or a frozen share) off the cache.
    The panel streams exactly the buckets `sat.loop.buckets` named, oldest
    first, past the newest FRAME_EMBED_MAX the bundle already carried."""
    anchor = datetime(2026, 9, 6, 12, 0)
    monkeypatch.setattr(GO, "_loop_anchor", lambda: anchor)
    _looping(panel, 12)
    tag = GO._imagery_resolve(panel.product_wanted())[3]
    # eleven back buckets on the half hour, reaching past a held 10:30
    named = [(anchor - timedelta(minutes=30 * i)).strftime("%Y%m%d%H%M")
             for i in range(12, 0, -1) if i != 3]
    # ...and the ten-minute tail the old arithmetic would have read, all
    # cached too, so streaming the wrong one would find frames to send
    ten = _tail_cache(tmp_path, tag, anchor, 12)
    for bucket in named:
        GO._frame_cache_write(
            str(tmp_path), "sat_%s_%s" % (tag, bucket),
            [-180, 180, -85, 85], 6.0,
            {"valid": bucket,
             "sheets": [{"img": "AAAA", "extent": [-180, 180, -85, 85],
                         "valid": bucket}]})
    _bundle(tmp_path, panel, monkeypatch,
            loop={"want": 12, "have": 12, "built": 0, "clock": 30,
                  "buckets": named})
    _shots(monkeypatch)
    panel._fetch_done(panel.wanted(), 0, None, 12, panel.product_wanted(), 1)
    panel._ready, panel._aim_hot = True, False
    panel._blob, panel._stamp, panel._more_sig = _page(), None, None
    panel._push_bundle()
    del sent[:]
    panel._push_more_frames()
    frames = []
    for js in [j for j in sent if "FB_FRAMES_MORE" in j]:
        frames += json.loads(js[js.index("("):].split("'sat', ", 1)[1]
                             .rsplit(");", 1)[0])
    got = [f["bucket"] for f in frames]
    assert got == named[:len(named) - GO.FRAME_EMBED_MAX], \
        "the tail was not the named loop: %r" % got
    assert not set(got) & (set(ten) - set(named)), \
        "a ten-minute frame was streamed into a thirty-minute loop"

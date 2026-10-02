"""The Satellite & Radar loop, where the BUILDER hands it over.

THE RULES THESE PIN.

1. A FRAME IS ITS BUCKET. The valid stamp is whatever the birds happened
   to publish, and on a quiet feed two frames wear the same one -- two
   live world sheets already do -- while the viewer merges, dedupes and
   re-sorts frames across refreshes and streamed chunks. Keyed on the
   stamp, one frame of a matching pair silently vanished from the loop.
   So the ten-minute bucket rides the wire, on every frame and on every
   sheet whose identity is a scan.

2. THE INSTANT STAGE IS INSTANT. The cache-only pass exists to put tiles
   that are already on disk in front of the reader in well under a
   second. A loop ask must not make it wait on the network build of a
   single back bucket -- that is the whole reason the fetch was split in
   two.

3. THE BUILDER SAYS HOW FAR ALONG THE LOOP IS. Only the newest few frames
   ride the bundle and the rest are streamed off the cache afterwards, so
   nothing downstream can count the loop by looking at what it was
   handed. `sat.loop` reports want / have / built and the CLI narrates
   FRAMES, which is what lets the panel chain another pass, stop asking
   because the feed has no more to give, or let the page start playing.

4. BOTH HALVES OF A FRAME ARE BUDGETED AND CAPPED THE SAME WAY. Radar was
   neither, so a deep dial had one fetch building ninety-five composites
   and then shipping more frames than the satellite had -- and the viewer
   aligns radar from the end of its list, which froze the satellite on its
   oldest frame for the surplus steps.

BUILDER layer only (Python, no network), the split test_globe_overlays
uses: the page's half of this work is tested against the emitted page and
the panel's against the offscreen widgets.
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
import sys
from datetime import datetime, timedelta
from unittest import mock

import matplotlib
matplotlib.use("Agg")
import numpy as np                                       # noqa: E402
import pytest                                            # noqa: E402

import fb_globe_overlays as GO                           # noqa: E402

WORLD = [round(float(v), 3) for v in GO.WORLD_EXTENT]
PPD = 2.0
# A sector, small enough to earn a fine sheet on every back bucket and
# still cheap to encode eight times over.
BOX = [-100.0, -90.0, 30.0, 40.0]


class _StubSM:
    """sector_map with the pictures taken out.

    Every mosaic here is stubbed at GO._imagery_mosaic, so all that is
    left for sector_map to answer is who the birds ARE: which of them
    carry calibrated counts (_SANDWICH_PARTS, which _ir_birds reads),
    which come off EUMETView (the source line), and whether NOAA STAR
    resolves this ground. None of it does here, so the pyramid stays on
    GeoColor's own ceiling and the arithmetic these tests assert is the
    arithmetic the code actually did."""

    _SANDWICH_PARTS = {"goes-19": ("geocolor", "band_13")}
    _EUMETVIEW_LAYERS = {}
    _STAR_DIRS = {}

    @staticmethod
    def star_domain_extent(sat_id):
        return None


class _Mosaics:
    """A mosaic that answers instantly, remembers what it was asked, and
    can be told to come back SHORT over the focus box for named buckets --
    which is how a frame loses its fine half without losing the frame."""

    def __init__(self, thin=()):
        self.calls = []
        self.thin = set(thin)

    def __call__(self, extent, ppd, max_tiles=12, birds=None, fits=None,
                 product=GO.IMAGERY_PRODUCT, at=None):
        box = [round(float(v), 3) for v in extent]
        self.calls.append((box, round(float(ppd), 3), at))
        w, h = GO._sheet_size(extent, ppd)
        rgba = np.zeros((h, w, 4), dtype="uint8")
        rgba[..., 0] = 180
        rgba[..., 3] = 255
        cov = np.ones((h, w), dtype="float32")
        when = at or datetime(2026, 9, 6, 12, 0)
        if (at is not None and box != WORLD
                and when.strftime("%Y%m%d%H%M") in self.thin):
            cov[:, w // 2:] = 0.0        # a bird missing over half the box
        return (rgba, ["goes-19"], [when.strftime("%Y-%m-%d %H:%M UTC")],
                {}, cov)


@pytest.fixture
def sm(monkeypatch):
    monkeypatch.setitem(sys.modules, "sector_map", _StubSM)
    return _StubSM


@pytest.fixture
def anchored(monkeypatch):
    """The loop measured from a PINNED noon, test_satrad_globe's fixture:
    bucket arithmetic must not depend on when the test happens to run.

    ...nor on how generous the per-pass budget currently is. These tests
    ask for a twelve-frame dial and need a pass that CANNOT fill it; the
    budget went to twelve when the buckets started building three abreast,
    so it is pinned here at the eight they were written against."""
    monkeypatch.setattr(GO, "FRAME_BUILD_BUDGET", 8)
    monkeypatch.setattr(GO, "_loop_anchor",
                        lambda: datetime(2026, 9, 6, 12, 0))


@pytest.fixture
def mos(monkeypatch):
    m = _Mosaics()
    monkeypatch.setattr(GO, "_imagery_mosaic", m)
    return m


@pytest.fixture
def radarfeed(monkeypatch):
    """RainViewer with a frame on every bucket and MRMS silent, so the only
    thing shaping the answer is the loop arithmetic under test. Hands back
    the list of manifest times it was asked for, in the order the pass
    asked for them."""
    import calendar

    past = [{"time": calendar.timegm(
                 (datetime(2026, 9, 6, 12, 0)
                  - timedelta(minutes=10 * i)).timetuple()),
             "path": "/p%d" % i} for i in range(48)]
    picked = []

    class _RW:
        @staticmethod
        def fetch_manifest():
            return {"host": "h", "radar": {"past": past}}

    def _rv(extent, ppd, pick=None):
        if pick is not None:
            picked.append(int(pick[1]["time"]))
        arr = np.zeros((8, 8, 4), dtype="uint8")
        arr[..., 0] = 253
        arr[..., 3] = 255
        return arr, [-100, -90, 30, 40], "ts"

    monkeypatch.setitem(sys.modules, "radar_world", _RW)
    monkeypatch.setattr(GO, "_rainviewer_sheet", _rv)
    monkeypatch.setattr(GO, "_mrms_frame_sheets", lambda *a, **k: [])
    monkeypatch.setattr(GO, "_mrms_sheets", lambda *a, **k: [])
    return picked


# ---------------------------------------------------------------------------
# Rule 2: the instant stage stays instant
# ---------------------------------------------------------------------------
def test_the_instant_stage_stopped_building_frames(sm, anchored, mos,
                                                   tmp_path):
    """Rule 2. The coarse pass reads the cache and nothing else -- that is
    the entire deal -- and the loop gate was written as `frames > 1`
    alone, so a loop ask sent it off to build back buckets over the
    network. The reader paid for that twice: the sharp tiles already on
    disk sat there unshown for the length of a frame build, and the frames
    were then built AGAIN by the fine pass behind it.

    The fine pass in the same breath, because a guard that stopped both
    would pass this test just as well."""
    cache = str(tmp_path)
    # something for the stage to serve: a real pass first
    GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, focus=BOX,
                 frame_cache=cache)
    real, calls = GO._imagery_frames, []

    def _spy(*a, **kw):
        calls.append(kw.get("stride"))
        return real(*a, **kw)

    with mock.patch.object(GO, "_imagery_frames", _spy):
        coarse = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, focus=BOX,
                              frames=4, frame_cache=cache,
                              focus_cached_only=True)
        assert calls == [], "the instant stage went off and built a loop"
        assert coarse is not None, "the warmed cache served nothing at all"
        assert "frames" not in coarse
        assert "loop" not in coarse, \
            "a cache-only pass reported on a loop it never built"
        fine = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, focus=BOX,
                            frames=4, frame_cache=cache)
    assert len(calls) == 1, "the fine pass stopped building the loop too"
    assert len(fine["frames"]) == 3


# ---------------------------------------------------------------------------
# Rule 1: a frame is its bucket, and says which box it is sharp for
# ---------------------------------------------------------------------------
def test_every_frame_wears_its_bucket_and_the_box_it_is_sharp_for(
        sm, anchored, tmp_path):
    """Rule 1, plus the other half of a frame's identity: WHICH VIEW it
    was built for. A frame carrying only the world sheet matches no box in
    particular and says nothing; one that rode a fine sheet is sharp for
    exactly that box and blocky anywhere else, and the page has to be able
    to tell "the loop is ready" from "the loop is ready for where you used
    to be looking".

    The 11:40 bucket loses a bird over the box here, so its fine half is
    refused and the frame plays world-only -- and must then NOT claim a
    focus it does not have."""
    m = _Mosaics(thin=["202609061140"])
    with mock.patch.object(GO, "_imagery_mosaic", m):
        out = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, frames=3,
                           focus=BOX, frame_cache=str(tmp_path))
    assert [fr["bucket"] for fr in out["frames"]] == ["202609061140",
                                                      "202609061150"]
    old, new = out["frames"]
    assert len(new["sheets"]) == 2 and new["focus"] == BOX
    assert len(old["sheets"]) == 1, "the thin fine half shipped anyway"
    assert "focus" not in old, "a world-only frame claimed a focus box"
    assert out["loop"]["focus"] == BOX

    # ...and OFF DISK. The bucket is not written into the cached record --
    # a record cached before any of this exists has nothing in it to read
    # -- so the stamp has to be put back on from the loop's own variable
    # every pass, not merely on the pass that built the frame.
    with mock.patch.object(GO, "_imagery_mosaic", _Mosaics()):
        again = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, frames=3,
                             focus=BOX, frame_cache=str(tmp_path))
    assert [fr["bucket"] for fr in again["frames"]] == ["202609061140",
                                                        "202609061150"]


def test_the_world_sheet_and_every_tile_say_which_scan_they_are(
        sm, anchored, mos, tmp_path, monkeypatch):
    """Rule 1 for the LIVE sheets. The page keys them by content now
    rather than by position -- an image decoded for the sheet that used to
    sit here must never be drawn inside the one that sits here now -- and
    the only thing that distinguishes one scan's world sheet from the
    next's is the bucket, which until now lived in the cache file's name
    and nowhere on the wire.

    The fallback stage is the case that matters: its whole job is to serve
    an OLDER scan rather than nothing, so it is the one place the stamp
    cannot be taken from the clock."""
    cache = str(tmp_path)
    out = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, focus=BOX,
                       frame_cache=cache)
    assert out["sheets"][0]["bucket"] == "202609061200"
    assert len(out["sheets"]) > 1, "the focus pyramid built no tiles"
    assert all(sh["bucket"] == "202609061200" for sh in out["sheets"][1:])

    again = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, focus=BOX,
                         frame_cache=cache)
    assert all(sh.get("bucket") == "202609061200"
               for sh in again["sheets"]), "a cached sheet lost its scan"

    monkeypatch.setattr(GO, "_loop_anchor",
                        lambda: datetime(2026, 9, 6, 13, 0))
    coarse = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, focus=BOX,
                          frame_cache=cache, focus_cached_only=True)
    assert coarse is not None
    assert all(sh.get("bucket") == "202609061200"
               for sh in coarse["sheets"]), \
        "the fallback stage's sheets claimed the current scan"


# ---------------------------------------------------------------------------
# Rule 3: the builder reports the loop
# ---------------------------------------------------------------------------
def test_the_bundle_reports_how_far_along_the_loop_is(sm, anchored, mos,
                                                      tmp_path):
    """Rule 3. Three numbers, and none of them can be counted off the
    bundle: `want` is the dial, `have` is every bucket that exists
    (including the ones the panel will stream on afterwards, which is why
    it is not len(frames)), and `built` is what this pass paid for -- the
    difference between "the loop is filling in" and "the feed has nothing
    older to give", which look identical from outside. `have` counts the
    live sheets as the newest frame, because that is what the page plays
    them as."""
    cache = str(tmp_path)
    out = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, frames=20,
                       frame_cache=cache)
    loop = out["loop"]
    assert loop["want"] == 20
    assert loop["built"] == GO.FRAME_BUILD_BUDGET
    assert loop["have"] == GO.FRAME_BUILD_BUDGET + 1
    assert loop["anchor"] == "202609061200" and loop["stride"] == 1
    assert loop["focus"] is None, "a world-only loop claimed a focus box"
    assert len(out["frames"]) == GO.FRAME_EMBED_MAX, \
        "the report has to survive the embed cap it is reporting past"

    out2 = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, frames=20,
                        frame_cache=cache)
    assert out2["loop"]["built"] == GO.FRAME_BUILD_BUDGET
    assert out2["loop"]["have"] == 2 * GO.FRAME_BUILD_BUDGET + 1, \
        "the second pass did not deepen the loop"

    # A loop that IS full: nothing built, nothing left to build, and the
    # panel can stop chasing it.
    full = GO.satellite(ppd=PPD, mode=GO.SAT_MODE_IMAGERY, frames=4,
                        frame_cache=cache)
    assert full["loop"] == {"want": 4, "have": 4, "built": 0,
                            "anchor": "202609061200", "stride": 1,
                            "focus": None,
                            # no box was asked for, so there is nothing to
                            # sharpen -- None, never a nought that would
                            # read as "nothing sharpened yet"
                            "sharp": None,
                            # the loop, bucket for bucket, and its step:
                            # what the panel streams and the page keeps
                            "clock": 10,
                            "buckets": ["202609061130", "202609061140",
                                        "202609061150"]}


def test_the_cli_narrates_the_frame_count(sm, anchored, mos, tmp_path,
                                          capsys):
    """Rule 3, spoken aloud -- the same road the warm's WARM lines take,
    because the same panel is listening. A run with no loop in it says
    nothing at all: a bare FRAMES line on a single-frame fetch would have
    the panel counting a loop that was never asked for."""
    out = tmp_path / "b.json"
    GO.main([str(out), "--want", "sat", "--sat-mode", "imagery",
             "--sat-ppd", "2", "--frames", "4",
             "--frame-cache", str(tmp_path)])
    said = [ln for ln in capsys.readouterr().out.splitlines()
            if ln.startswith("FRAMES")]
    assert said == ["FRAMES 4 4 3"]
    with open(str(out), encoding="utf-8") as fh:
        data = json.load(fh)
    assert data["sat"]["loop"]["have"] == 4

    GO.main([str(out), "--want", "sat", "--sat-mode", "imagery",
             "--sat-ppd", "2", "--frame-cache", str(tmp_path)])
    assert [ln for ln in capsys.readouterr().out.splitlines()
            if ln.startswith("FRAMES")] == [], \
        "a fetch with no loop in it narrated one"


# ---------------------------------------------------------------------------
# Rule 4: radar is budgeted and capped like the satellite
# ---------------------------------------------------------------------------
def test_the_radar_loop_is_budgeted_and_capped_like_the_satellites(
        anchored, radarfeed, tmp_path):
    """Rule 4. Radar was the half nobody bounded: every uncached bucket
    was fetched in the one pass, and every frame it came back with rode
    the bundle. So a 96-frame dial pinned a fetch for as long as the
    composites took, and then handed the viewer more radar frames than
    there were satellite ones -- and radar is aligned from the END of the
    list, so the satellite sat frozen on its oldest frame for the surplus
    steps while the echoes moved underneath it.

    The budget goes on the buckets NEAREST NOW, like the imagery's, for
    the second reason as well: the satellite fills its own from that end
    too, so the two halves of a frame land together rather than a loop
    apart. The fetches themselves still go out forwards through
    RainViewer's timeline -- which buckets to spend on is a question about
    the loop, the order to ask in is a question about the feed."""
    cache = str(tmp_path)
    picked = radarfeed
    first = GO.radar(frames=12, frame_cache=cache)
    names = sorted(f for f in os.listdir(cache) if f.startswith("radar_"))
    assert len(names) == GO.FRAME_BUILD_BUDGET, \
        "one pass built more radar than its budget"
    assert names[-1] == "radar_202609061150.json", \
        "the budget went somewhere other than the buckets nearest now"
    assert names[0] == "radar_202609061040.json"
    assert picked == sorted(picked), \
        "the manifest was walked backwards"
    buckets = [fr["bucket"] for fr in first["frames"]]
    assert buckets == sorted(buckets), "the wire is not oldest-first"

    GO.radar(frames=12, frame_cache=cache)
    assert len([f for f in os.listdir(cache)
                if f.startswith("radar_")]) == 11, \
        "the second pass did not deepen the cache"

    full = GO.radar(frames=12, frame_cache=cache)
    assert len(full["frames"]) == GO.FRAME_EMBED_MAX, "uncapped"
    assert full["frames"][-1]["bucket"] == "202609061150", \
        "the cap took the oldest frames instead of the newest"
    # ...and a SHORT loop still ships its own count and not the ceiling:
    # a six-frame dial is five back frames, however many are cached.
    assert len(GO.radar(frames=6, frame_cache=cache)["frames"]) == 5


# ---------------------------------------------------------------------------
# The buckets are said aloud as they land, world sheets before fine halves
# ---------------------------------------------------------------------------
def test_every_bucket_is_announced_the_moment_it_is_cached(sm, anchored, mos,
                                                           tmp_path,
                                                           monkeypatch):
    """The page used to hear about a pass's frames all together when the
    pass ended -- minutes of a counter that did not move. Each bucket is
    announced as its cache file is written, and the file is THERE when the
    announcement is made, because the listener's next act is to read it.
    Buckets that were already cached are not announced: the panel streams
    those itself before the builder has even started."""
    cache = str(tmp_path)
    heard = []

    def _hear(kind, bucket):
        name = "sat_%s_%s.json" % ("img", bucket)
        heard.append((kind, bucket, os.path.exists(os.path.join(cache, name))))

    monkeypatch.setattr(GO, "_frame_announce", _hear)
    frames, report = GO._imagery_frames(WORLD, 6.0, 5, cache_dir=cache,
                                        tag="img")
    assert report == {"want": 5, "have": 5, "built": 5, "sharp": None}
    assert sorted(b for _k, b, _there in heard) == \
        sorted(f["bucket"] for f in frames)
    assert all(there for _k, _b, there in heard), \
        "a bucket was announced before its file existed: %r" % heard
    assert [f["bucket"] for f in frames] == sorted(f["bucket"]
                                                   for f in frames)
    del heard[:]
    GO._imagery_frames(WORLD, 6.0, 5, cache_dir=cache, tag="img")
    assert heard == [], "cached buckets were announced again: %r" % heard


def test_the_world_sheets_fill_before_any_fine_half_is_bought(
        sm, anchored, mos, tmp_path):
    """A loop with every frame soft PLAYS; a loop with eight sharp frames
    and nothing behind them is a counter. So the budget goes on missing
    world sheets first, newest first, and only what is left of it on fine
    halves for buckets that were already cached -- and `sharp` says how
    many frames carry one, which is what the panel chains its sharpening
    passes on."""
    cache = str(tmp_path)
    box = [-100.0, -80.0, 25.0, 45.0]
    GO._imagery_frames(WORLD, 6.0, 8, cache_dir=cache, tag="img")   # soft
    del mos.calls[:]
    frames, report = GO._imagery_frames(WORLD, 6.0, 12, cache_dir=cache,
                                        tag="img", focus=box, focus_ppd=70.0)
    worlds = [c for c in mos.calls if c[0] == WORLD]
    fines = [c for c in mos.calls if c[0] != WORLD]
    assert len(worlds) == 4, "the four missing buckets were not built"
    # four new buckets ride their fine half on the same turn; the other
    # four turns of the budget sharpen the NEWEST cached ones
    assert len(fines) == 8
    assert report["have"] == 12 and report["sharp"] == 8
    sharp = sorted(f["bucket"] for f in frames if f.get("focus"))
    soft = sorted(f["bucket"] for f in frames if not f.get("focus"))
    assert len(soft) == 4


def test_the_radar_loop_rides_the_skys_buckets(anchored, radarfeed,
                                               tmp_path):
    """The page pairs echoes to cloud BY BUCKET. The sky now steps on the
    clock of the birds in view -- thirty minutes once Meteosat-9's share is
    on screen -- and steps past a bucket it held, so a radar loop counting
    its own ten minutes back from the anchor left most of a thirty-minute
    sky without echoes. Handed the sky's list, the radar builds exactly
    those buckets; handed none, it counts as it always has."""
    cache = str(tmp_path)
    sky = ["202609061030", "202609061100", "202609061130"]
    out = GO.radar(frames=4, frame_cache=cache, buckets=sky)
    assert [f["bucket"] for f in out["frames"]] == sky
    own = GO.radar(frames=4, frame_cache=str(tmp_path / "own"))
    assert [f["bucket"] for f in own["frames"]] == \
        ["202609061130", "202609061140", "202609061150"]

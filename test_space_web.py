"""The Space & Astro tab's browser-side halves.

Three pages out of four rows — a layered globe, a dashboard, a sky — and
these pin the rules that make them the SAME products as the PNGs beside
them rather than a second implementation that will drift.

THE RULES THESE PIN.

1. THE PAGE IS THE CHART'S OWN DATA. Every colormap, every level ladder and
   every fetcher comes from space_wx / radio_hf / astro by import. A ramp
   sampled by hand into a template is how the web map stopped looking like
   the charts the last time, and fb_meso_web says so in its own header.

2. THE OBSERVER IS NOT BAKED IN. The sky payload has to answer for a spot
   the reader has not chosen yet, so it ships RA/Dec (which does not know
   where you are standing) and never az/alt (which does). Getting this
   wrong is invisible at the build location and wrong everywhere else.

3. GEOCENTRIC, WITH THE DISTANCE. The Moon is sixty Earth radii away, so a
   position measured from the Earth's CENTRE is up to a degree from what
   you see — more than the Moon's own width. The page corrects for that,
   which it can only do if the distance travels with the position.

4. THE CATALOGS ARE PRECESSED. The page turns RA/Dec into a horizon with
   sidereal time OF DATE; feeding it the J2000 the catalog is written in is
   a quarter-century of precession out.

5. CYCLIC SERIES ARE UNWRAPPED. Right ascension and subsolar longitude both
   wrap, and a table that jumps 360 in the middle makes the viewer
   interpolate a body sprinting backwards across the sky once a day.

6. A DEAD FEED IS ABSENT, NOT EMPTY. Every one of these pages is built from
   four or five independent nowcast feeds and any of them can be down. A
   missing layer must leave no rack row rather than a row that paints
   nothing.
"""
import json
import os
import re

import numpy as np
import pytest


# ---------------------------------------------------------------------------
# Rule 5 -- the unwrap, which both modules depend on
# ---------------------------------------------------------------------------
def test_a_wrapping_series_comes_back_monotonic():
    import fb_space_sky
    # right ascension sweeping through the 24 h -> 0 h seam
    raw = [22.0, 23.0, 23.9, 0.4, 1.2, 2.0]
    out = fb_space_sky._unwrap(raw, 24.0)
    assert all(b > a for a, b in zip(out, out[1:])), out
    # and every value still names the same point on the circle
    for a, b in zip(raw, out):
        assert abs((a - b) % 24.0) < 1e-9


def test_the_subsolar_track_never_jumps_backwards():
    """Rule 5 for the terminator: longitude decreases without bound, so the
    page can interpolate anywhere in the window and wrap the answer."""
    import fb_space_web
    tr = fb_space_web.sun_track()
    lons = [p[1] for p in tr["sub"]]
    steps = np.diff(lons)
    assert (steps < 0).all(), "the subsolar point must run one way"
    # ~0.25 deg/min; nothing should be near a 360 jump
    assert abs(steps).max() < 10.0, abs(steps).max()
    assert len(tr["sub"]) == len(lons)
    assert tr["step"] > 0 and tr["t0"] < tr["now"]


def test_the_subsolar_track_agrees_with_ephem():
    """The table IS the astronomy — if it is wrong the terminator is wrong on
    two pages, because both read this one builder."""
    import ephem
    import fb_space_web
    tr = fb_space_web.sun_track()
    i = len(tr["sub"]) // 2
    t = tr["t0"] + i * tr["step"]
    lat, lon = tr["sub"][i]
    from datetime import datetime, timezone
    o = ephem.Observer()
    o.lat, o.lon, o.pressure = "0", "0", 0
    o.date = ephem.Date(datetime.fromtimestamp(t, tz=timezone.utc)
                        .replace(tzinfo=None))
    sun = ephem.Sun()
    sun.compute(o)
    # the subsolar point: declination is the latitude, GHA gives the longitude
    want_lat = float(sun.dec) * 180.0 / np.pi
    gha = float(o.sidereal_time()) - float(sun.ra)
    want_lon = (-(gha * 180.0 / np.pi) + 180.0) % 360.0 - 180.0
    assert abs(lat - want_lat) < 0.01, (lat, want_lat)
    assert abs(((lon - want_lon + 180) % 360) - 180) < 0.01, (lon, want_lon)


# ---------------------------------------------------------------------------
# Rule 1 -- the page wears the chart's own colours and ladders
# ---------------------------------------------------------------------------
def test_the_ramps_are_the_charts_own_colormaps():
    import fb_space_web
    import radio_hf
    import space_wx
    for cmap in (space_wx.get_aurora_cmap(), radio_hf.get_hf_cmap(),
                 radio_hf.get_drap_cmap()):
        ramp = fb_space_web._ramp(cmap, 24)
        assert len(ramp) == 24
        want = [int(round(c * 255)) for c in cmap(0.0)[:3]]
        assert ramp[0] == want, (ramp[0], want)
        want = [int(round(c * 255)) for c in cmap(1.0)[:3]]
        assert ramp[-1] == want, (ramp[-1], want)


def test_the_hf_layers_carry_the_charts_level_ladder():
    """The colorbar's ticks are the drawn map's contour levels, not a round
    number ladder invented for the web."""
    import fb_space_web
    import radio_hf
    for kind in ("muf", "fof2"):
        spec = radio_hf.KC2G_SPEC[kind]
        assert kind in fb_space_web._BUILDERS
        # the ladder the emitter will hand the viewer
        lv = [float(v) for v in spec["levels"]]
        assert lv == sorted(lv) and len(lv) > 3


# ---------------------------------------------------------------------------
# Rule 6 -- a dead feed leaves no layer
# ---------------------------------------------------------------------------
def test_a_dead_feed_is_absent_rather_than_empty(monkeypatch):
    import fb_space_web
    monkeypatch.setattr(fb_space_web, "_BUILDERS",
                        {"aurora": lambda: None,
                         "muf": lambda: {"name": "m", "area": 1.0,
                                         "layer": "muf"}})
    out = fb_space_web.build_payload(want=("aurora", "muf"))
    layers = [t["layer"] for t in out["tiles"]]
    assert layers == ["muf"], layers


def test_every_feed_down_is_an_error_not_an_empty_page(monkeypatch):
    """A page with no layers at all is not a page — it would open on bare
    terrain with a rack of nothing, and the reader could not tell that from
    a quiet planet."""
    import fb_space_web
    monkeypatch.setattr(fb_space_web, "_BUILDERS",
                        {"aurora": lambda: None, "muf": lambda: None})
    with pytest.raises(RuntimeError):
        fb_space_web.build_payload(want=("aurora", "muf"))


def test_a_layer_that_raises_does_not_take_the_others_down(monkeypatch):
    import fb_space_web

    def _boom():
        raise ValueError("upstream is having a day")

    monkeypatch.setattr(fb_space_web, "_BUILDERS",
                        {"aurora": _boom,
                         "drap": lambda: {"name": "d", "area": 2.0,
                                          "layer": "drap"}})
    out = fb_space_web.build_payload(want=("aurora", "drap"))
    assert [t["layer"] for t in out["tiles"]] == ["drap"]


# ---------------------------------------------------------------------------
# Rules 2, 3 and 4 -- the sky payload
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def sky():
    import fb_space_sky
    return fb_space_sky.sky_payload()


def test_the_sky_ships_ra_dec_and_never_az_alt(sky):
    """Rule 2. az/alt is a function of the observer, and the observer is the
    thing the reader is allowed to move — a payload carrying it would be
    right only at the spot it was built for."""
    for body in [sky["sun"], sky["moon"]] + sky["planets"]:
        assert "ra" in body and "dec" in body, body.get("name")
        assert "az" not in body and "alt" not in body, body.get("name")
    assert "ra" in sky["stars"] and "az" not in sky["stars"]
    # and the anchor that lets the page do the conversion itself
    ck = sky["clock"]
    for k in ("t0", "step", "now", "n", "gmst0", "gmst_rate"):
        assert k in ck, k
    assert 0 <= ck["gmst0"] < 360
    assert abs(ck["gmst_rate"] - 360.98564736629) < 1e-6


def test_every_moving_body_carries_its_distance(sky):
    """Rule 3. Without `er` the page cannot go topocentric, and the Moon is
    wrong by more than its own diameter."""
    for body in [sky["sun"], sky["moon"]] + sky["planets"]:
        assert "er" in body, body["name"]
        assert len(body["er"]) == sky["clock"]["n"]
        assert all(v > 0 for v in body["er"]), body["name"]
    # the Moon really is ~60 Earth radii, which is what makes it the one
    # body this matters for
    assert 55 < min(sky["moon"]["er"]) < 68, min(sky["moon"]["er"])
    assert min(sky["sun"]["er"]) > 20000


def test_the_star_catalog_is_precessed_to_date(sky):
    """Rule 4. The shipped positions must be apparent-of-date, not the J2000
    the catalog is written in."""
    import astro
    moved = 0
    for i, name in enumerate(sky["stars"]["name"]):
        j2000_ra = float(astro.STAR_DATA[name][0])
        d = abs(((sky["stars"]["ra"][i] - j2000_ra + 12) % 24) - 12)
        if d > 1e-4:
            moved += 1
    assert moved > len(sky["stars"]["name"]) * 0.9, (
        "the catalog looks like raw J2000 — precession was not applied")


# ---------------------------------------------------------------------------
# The naked-eye field (scripts/bake_star_catalog.py -> catalogs/bsc5.npz)
# ---------------------------------------------------------------------------
def test_the_baked_catalogue_is_the_sky_it_claims_to_be():
    """A fixed-width parse that has slipped a column still produces
    plausible-looking numbers, so the catalogue is checked against a star
    whose position everyone knows."""
    import fb_space_sky
    if not os.path.exists(fb_space_sky.CATALOG):
        pytest.skip("catalogs/bsc5.npz not baked")
    z = np.load(fb_space_sky.CATALOG)
    ra, dec, mag = z["ra"], z["dec"], z["mag"]
    assert len(ra) > 8000, len(ra)
    assert len(ra) == len(dec) == len(mag) == len(z["bv"])
    assert 0 <= ra.min() and ra.max() < 24
    assert -90 <= dec.min() and dec.max() <= 90
    # Sirius, J2000 06h45m08.9s -16d42'58", V = -1.46
    i = int(np.argmin(mag))
    assert abs(ra[i] - 6.75248) < 1e-3, ra[i]
    assert abs(dec[i] + 16.7161) < 1e-2, dec[i]
    assert abs(mag[i] + 1.46) < 0.01, mag[i]
    # complete to the naked-eye limit, and not padded past it
    assert mag.max() <= 6.51, mag.max()


def test_the_field_leaves_the_named_stars_to_astro(sky):
    """The 119 named stars carry the poster's inks, their labels and the
    asterism endpoints. Drawing them twice — once from each catalogue, in
    two different colours — is what de-duplication prevents."""
    f = sky.get("field")
    if not f:
        pytest.skip("catalogs/bsc5.npz not baked")
    fra = np.radians(np.asarray(f["ra"]) * 15.0)
    fdec = np.radians(np.asarray(f["dec"]))
    for i in range(len(sky["stars"]["name"])):
        sra = np.radians(sky["stars"]["ra"][i] * 15.0)
        sdec = np.radians(sky["stars"]["dec"][i])
        cosd = (np.sin(fdec) * np.sin(sdec) +
                np.cos(fdec) * np.cos(sdec) * np.cos(fra - sra))
        sep = np.degrees(np.arccos(np.clip(cosd.max(), -1, 1)))
        assert sep > 0.09, (
            f"{sky['stars']['name'][i]} is still in the field at {sep*60:.1f}'")


def test_the_field_is_not_over_pruned(sky):
    """...and the radius that does it has to stay tight. Half a degree —
    which is where this started — also swallowed the close companions that
    make a naked-eye pair worth looking at, Alcor beside Mizar among them."""
    f = sky.get("field")
    if not f:
        pytest.skip("catalogs/bsc5.npz not baked")
    z = np.load(__import__("fb_space_sky").CATALOG)
    dropped = len(z["ra"]) - len(f["ra"])
    named = len(sky["stars"]["name"])
    assert named <= dropped < named * 1.4, (
        f"{dropped} stars removed for {named} names")


def test_the_field_ships_a_palette_rather_than_a_colour_per_star(sky):
    """8,400 hex strings is 75 KB of wire for a distinction the eye cannot
    make; B-V is a smooth axis a small palette covers."""
    f = sky.get("field")
    if not f:
        pytest.skip("catalogs/bsc5.npz not baked")
    import fb_space_sky
    assert len(f["pal"]) == fb_space_sky.CI_STOPS
    assert len(f["ci"]) == len(f["ra"]) == len(f["dec"]) == len(f["mag"])
    assert min(f["ci"]) >= 0 and max(f["ci"]) < len(f["pal"])
    for c in f["pal"]:
        assert re.fullmatch(r"#[0-9a-f]{6}", c), c


def test_the_palette_runs_blue_to_red_like_the_stars_do(sky):
    """B-V is sorted low (hot, blue) to high (cool, red), so the palette has
    to as well — a ramp built backwards puts red on Rigel."""
    f = sky.get("field")
    if not f:
        pytest.skip("catalogs/bsc5.npz not baked")

    def rgb(h):
        return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)

    lo, hi = rgb(f["pal"][0]), rgb(f["pal"][-1])
    assert lo[2] > lo[0], f"the hot end should be blue-ish, got {f['pal'][0]}"
    assert hi[0] > hi[2], f"the cool end should be red-ish, got {f['pal'][-1]}"


def test_a_missing_catalogue_degrades_to_the_named_stars(tmp_path):
    """Never fatal: the same rule fb_web_assets applies to a missing
    shapefile cache. A tree that has not run the bake still gets a sky."""
    import ephem
    import fb_space_sky
    o = ephem.Observer()
    o.lat, o.lon, o.pressure = "0", "0", 0
    o.date = ephem.now()
    assert fb_space_sky.star_field(
        ephem, o, catalog=str(tmp_path / "nope.npz")) is None


def test_the_ecliptic_reaches_the_obliquity(sky):
    """A PyEphem angle passed as a string is read as DEGREES and as a float
    as RADIANS; getting that backwards built an ecliptic that reached 2.5
    degrees instead of 23.4 — the right line in the wrong shape."""
    dec = [d for _, d in sky["ecliptic"]]
    assert 23.0 < max(dec) < 23.9, max(dec)
    assert -23.9 < min(dec) < -23.0, min(dec)


def test_asterisms_point_at_stars_the_page_actually_has(sky):
    """Segments travel as INDEX PAIRS into the star catalog, so a line and
    the star it ends on cannot disagree about where that star is."""
    n = len(sky["stars"]["name"])
    assert sky["asterisms"], "no asterisms shipped"
    for a in sky["asterisms"]:
        assert 0 <= a["anchor"] < n
        for i0, i1 in a["seg"]:
            assert 0 <= i0 < n and 0 <= i1 < n
            assert i0 != i1


def test_the_sky_and_the_globe_share_one_terminator(sky):
    """Both pages read fb_space_web.sun_track, so they cannot put night in
    two different places."""
    assert "solar" in sky
    for k in ("t0", "step", "sub"):
        assert k in sky["solar"], k
    assert len(sky["solar"]["sub"]) > 100


# ---------------------------------------------------------------------------
# The emitted pages: self-contained, and shaped the way the viewer reads
# ---------------------------------------------------------------------------
def _emit_sky(tmp_path, sky):
    import fb_space_sky
    import fb_web_assets
    out = os.path.join(str(tmp_path), "live_sky.html")
    return fb_web_assets.bake(
        os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"), out, sky,
        "__FB_SKY_DATA__",
        assets={"__FB_COAST_JS__": "var COAST=[];",
                "__FB_BORDERS_JS__": "var BORDERS0=[];var BORDERS1=[];"})


def test_the_sky_page_is_self_contained(tmp_path, sky):
    """The rule every viewer in this suite keeps: a forecaster mails the file
    or opens it where there is no network, and it has to draw."""
    path = _emit_sky(tmp_path, sky)
    html = open(path, encoding="utf-8").read()
    assert "__FB_SKY_DATA__" not in html
    assert "__FB_CORE_JS__" not in html and "__FB_CORE_CSS__" not in html
    for bad in ("http://", "https://", "<script src=", '<link rel="stylesheet"'):
        assert bad not in html, bad


def test_the_sky_page_carries_a_payload_the_viewer_can_read(tmp_path, sky):
    path = _emit_sky(tmp_path, sky)
    html = open(path, encoding="utf-8").read()
    m = re.search(r'id="fb-sky" type="application/json">(.*?)</script>',
                  html, re.S)
    assert m, "the payload script block is missing"
    d = json.loads(m.group(1))
    assert d["clock"]["n"] == len(d["sun"]["ra"])
    assert len(d["planets"]) == 7


def test_the_globe_page_tags_its_layers_for_the_rack(tmp_path, monkeypatch):
    """meso_globe.html builds its Fields menu from `layer` / `layer_label` /
    `layer_rank` on the tiles; a tile without them paints unconditionally
    and the radio has nothing to switch."""
    import fb_space_web
    monkeypatch.setattr(
        fb_space_web, "_BUILDERS",
        {"aurora": lambda: {"name": "a", "area": 3.0, "layer": "aurora",
                            "layer_label": "Aurora", "layer_rank": 0},
         "drap": lambda: {"name": "d", "area": 2.0, "layer": "drap",
                          "layer_label": "Blackout", "layer_rank": 3}})
    out = fb_space_web.build_payload(want=("aurora", "drap"))
    for t in out["tiles"]:
        assert t["layer"] and t["layer_label"]
        assert isinstance(t["layer_rank"], int)
    # painted biggest first, so a tighter tile lands on top
    areas = [t["area"] for t in out["tiles"]]
    assert areas == sorted(areas, reverse=True)
    assert "sun" in out["meta"], "the terminator table must ride along"


def test_the_viewer_still_has_the_hooks_these_pages_need():
    """The three pages are baked into templates this repo also owns, and the
    globe one is SHARED with Mesoanalysis, Tropical and Satellite & Radar.
    These are the seams the Space & Astro payload reaches through; losing one
    in a refactor breaks this tab silently, because a missing rack row looks
    exactly like a feed that is down."""
    import fb_web_assets
    globe = open(os.path.join(fb_web_assets.WEB_DIR, "meso_globe.html"),
                 encoding="utf-8").read()
    for hook in ("function layerRows(", "function drawNight(",
                 "function sunAt(", "function timeRailSync(",
                 'D.meta.sun', 'id="timerail"'):
        assert hook in globe, hook
    sky_page = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
                    encoding="utf-8").read()
    for hook in ("function drawField(", "prepField", "D.field",
                 "function projHoriz(", "function projDome("):
        assert hook in sky_page, hook
    for name in ("space_wx.html", "live_sky.html"):
        p = os.path.join(fb_web_assets.WEB_DIR, name)
        assert os.path.exists(p), name
        src = open(p, encoding="utf-8").read()
        assert "__FB_CORE_CSS__" in src and "__FB_CORE_JS__" in src, name

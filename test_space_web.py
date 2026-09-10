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


# ---------------------------------------------------------------------------
# The aurora, projected onto a horizon
# ---------------------------------------------------------------------------
def test_the_oval_travels_sparse_and_placed(sky):
    """The oval IS sparse — a ring a few degrees wide on a 181x360 grid — so
    shipping the whole array would be 65,160 numbers to describe the few
    thousand that matter."""
    a = sky.get("aurora")
    if a is None:
        pytest.skip("OVATION did not answer")
    assert len(a["lat"]) == len(a["lon"]) == len(a["p"])
    assert len(a["p"]) < 65160 / 2, "the oval is not being shipped sparsely"
    assert all(-90 <= v <= 90 for v in a["lat"])
    # the page works in -180..180; the feed publishes 0..359
    assert all(-180 <= v <= 180 for v in a["lon"])
    import fb_space_sky
    assert min(a["p"]) >= fb_space_sky.AURORA_MIN_P - 1


def test_the_emission_is_shipped_at_altitude(sky):
    """THE WHOLE LAYER RESTS ON THIS. The aurora is not on the map, it is a
    hundred kilometres above it — which is why a photographer in North
    Dakota can shoot an oval whose footprint is over Manitoba. Ship it at
    ground level and the same aurora is below the horizon and invisible."""
    a = sky.get("aurora")
    if a is None:
        pytest.skip("OVATION did not answer")
    assert 90 <= a["base_km"] <= 130, a["base_km"]
    assert 200 <= a["top_km"] <= 400, a["top_km"]
    assert a["top_km"] > a["base_km"]


def _altaz(lat, lon, h, olat, olon):
    """The page's own projection, in Python: the emission lifted to `h`,
    minus the observer on the surface, in the observer's east/north/up
    frame. Earth-fixed, so no sidereal time enters it."""
    RE = 6371.0
    la, lo = np.radians(lat), np.radians(lon)
    r = RE + h
    t = np.array([r * np.cos(la) * np.cos(lo), r * np.cos(la) * np.sin(lo),
                  r * np.sin(la)])
    pa, po = np.radians(olat), np.radians(olon)
    up = np.array([np.cos(pa) * np.cos(po), np.cos(pa) * np.sin(po),
                   np.sin(pa)])
    north = np.array([-np.sin(pa) * np.cos(po), -np.sin(pa) * np.sin(po),
                      np.cos(pa)])
    east = np.array([-np.sin(po), np.cos(po), 0.0])
    v = t - RE * up
    return (np.degrees(np.arctan2(v @ east, v @ north)) % 360,
            np.degrees(np.arctan2(v @ up, np.hypot(v @ north, v @ east))))


def test_altitude_is_what_lifts_the_oval_over_the_horizon():
    """The claim, measured. An oval footprint 600 km north of the observer
    is below the horizon at ground level and ~8 degrees UP at 110 km, which
    is the difference between drawing nothing and drawing the photograph
    everybody posts."""
    olat, olon = 48.26, -101.28          # Minot, ND
    far_lat = olat + 5.4                 # ~600 km north
    _, alt_ground = _altaz(far_lat, olon, 0.0, olat, olon)
    _, alt_high = _altaz(far_lat, olon, 110.0, olat, olon)
    assert alt_ground < 0, alt_ground
    assert 4 < alt_high < 15, alt_high


def test_the_far_side_of_the_planet_is_not_drawn():
    """Sanity on the same projection: an oval cell over Siberia is not
    visible from North Dakota at any emission height this layer uses."""
    _, alt = _altaz(65.0, 100.0, 250.0, 48.26, -101.28)
    assert alt < -20, alt


def test_the_oval_thins_the_longitude_it_ships():
    import fb_space_sky
    a = sky_oval_or_skip()
    lons = sorted(set(a["lon"]))
    if len(lons) < 3:
        pytest.skip("too few cells to see the stride")
    gaps = {b - a2 for a2, b in zip(lons, lons[1:])}
    assert min(gaps) >= fb_space_sky.AURORA_LON_STEP, sorted(gaps)[:4]


def sky_oval_or_skip():
    import fb_space_sky
    a = fb_space_sky.aurora_oval()
    if a is None:
        pytest.skip("OVATION did not answer")
    return a


def test_the_sky_answers_a_click_beyond_the_planets():
    """A star and a galaxy are catalogued objects with numbers behind them,
    so they answer a click the way a planet does -- and they answer from the
    SAME positions the layers drew them at, because there is one list and
    the drawing reads it rather than solving beside it."""
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    for hook in ("function trackTargets(", "PICKS.push(", "function pick(",
                 'kind: "star"', 'kind: "dso"', "DSO_NAME", "b.shown"):
        assert hook in src, hook
    # the pick is scored against each target's own reach, so a labelled
    # planet beats a speck that happens to land a pixel nearer
    assert "(dx * dx + dy * dy) / (b.r * b.r)" in src


def test_the_page_draws_it_and_can_switch_it_off():
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    for hook in ("function drawAurora(", "function auroraColumn(",
                 "prepAurora", 'data-layer="aurora"', "LY.aurora"):
        assert hook in src, hook
    # it must not be drawn over a daylit sky, and must not travel with the
    # rail -- there is ONE oval on the wire, valid at one time
    assert "if (sa > 0) return;" in src
    assert "recency" in src


# ---------------------------------------------------------------------------
# What is still upstream -- the only thing the oval cannot say for itself
# ---------------------------------------------------------------------------
def test_the_wind_is_measured_upstream_and_says_when_it_lands():
    """THE POINT OF THE LAYER IS THE CLOCK, not the numbers. OVATION is
    already driven by the solar wind, so Bz beside the oval is the same
    measurement — its value is that it is read at L1 and arrives at Earth
    the better part of an hour later.

    Pinned because it is easy to lose: SWPC also publishes a PROPAGATED
    series whose stamps are already shifted to Earth, and building this on
    that one would leave a panel headed "arriving in" that was showing
    something eight minutes in the past."""
    import fb_space_web
    w = fb_space_web.solar_wind_lead()
    if w is None:
        pytest.skip("the L1 feed did not answer")
    assert w["measured"] and w["arrives"]
    assert w["lead_min"] is not None
    # L1 is ~1.5e6 km out; at 300-800 km/s that is roughly 30-90 minutes,
    # and what is left of it by the time the feed publishes is less again.
    assert -15 < w["lead_min"] < 90, w["lead_min"]


def test_the_index_is_the_one_ovation_is_driven_by():
    """Newell coupling rather than Bz alone, so 'the coupling is climbing'
    is a statement about the model's own input and not a rival forecast of
    our own. Bz alone would also miss a fast stream with a weak field and a
    slow one with a strong one."""
    import fb_space_web
    w = fb_space_web.solar_wind_lead()
    if w is None:
        pytest.skip("the L1 feed did not answer")
    assert w["coupling"] > 0 and w["baseline"] > 0
    assert w["trend"] is None or 0 < w["trend"] < 100
    for k in ("bz", "bt", "speed", "density"):
        assert k in w


def test_the_coupling_function_is_the_published_one():
    """v^(4/3) . Bt^(2/3) . sin^(8/3)(theta/2), with the clock angle
    measured from NORTHWARD — so a due-south field drives hardest and a
    northward one drives not at all. Getting the angle's zero wrong flips
    the whole thing and is invisible in a single number."""
    def newell(v, by, bz):
        theta = np.arctan2(by, bz)
        bt = np.hypot(by, bz)
        return v ** (4 / 3) * bt ** (2 / 3) * abs(np.sin(theta / 2)) ** (8 / 3)

    # due north drives nothing; due south drives hardest; equal |B| between
    north = newell(400.0, 0.0, 5.0)
    south = newell(400.0, 0.0, -5.0)
    assert north < south / 100, (north, south)
    # and a faster stream with the same field couples harder
    assert newell(700.0, 0.0, -5.0) > south


def test_a_dead_l1_feed_leaves_the_sky_alone(monkeypatch):
    """Never fatal, like every other feed on these pages."""
    import fb_space_web
    import space_wx
    monkeypatch.setattr(space_wx, "_swx_get_json",
                        lambda *a, **k: None, raising=True)
    assert fb_space_web.solar_wind_lead() is None


def test_a_feed_whose_columns_moved_is_refused(monkeypatch):
    """The row layout is read by NAME off the header, and a feed that has
    been reshaped must come back as nothing rather than as numbers read out
    of the wrong columns."""
    import fb_space_web
    import space_wx
    monkeypatch.setattr(space_wx, "_swx_get_json",
                        lambda *a, **k: [["time_tag", "speed"], ["x", 1]],
                        raising=True)
    assert fb_space_web.solar_wind_lead() is None


def test_the_sky_page_shows_what_is_coming():
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    for hook in ("function renderWind(", 'id="wind"', "D.wind",
                 "lead_min", "coupling"):
        assert hook in src, hook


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
    # both projections still live behind one function -- the dome branch and
    # the gnomonic one -- with `project` the array-returning form every
    # layer but the aurora calls and `projVec` the vector one it does,
    # which the page holds to the same answer as projInto
    for hook in ("function drawField(", "prepField", "D.field",
                 "function projInto(", "function project(",
                 "function projVec(", "function viewBasis(",
                 'MODE === "dome"'):
        assert hook in sky_page, hook
    for name in ("space_wx.html", "live_sky.html"):
        p = os.path.join(fb_web_assets.WEB_DIR, name)
        assert os.path.exists(p), name
        src = open(p, encoding="utf-8").read()
        assert "__FB_CORE_CSS__" in src and "__FB_CORE_JS__" in src, name

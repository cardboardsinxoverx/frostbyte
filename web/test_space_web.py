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


def test_a_sky_pinned_away_from_now_carries_no_nowcasts(monkeypatch):
    """The oval and the L1 stream are about the real now. A sky pinned to
    another date (the Astro row's Date box, which persists across launches)
    was handed the oval OVATION published at build time and today's solar
    wind, and drew both as if they belonged to that night. Neither is
    fetched for such a page, and the payload says why they are missing."""
    from datetime import timedelta
    import fb_space_sky
    import fb_space_web
    asked = []
    monkeypatch.setattr(fb_space_sky, "aurora_oval",
                        lambda: asked.append("oval") or {"lat": [65], "lon": [0],
                                                         "p": [50]})
    monkeypatch.setattr(fb_space_web, "solar_wind_lead",
                        lambda: asked.append("wind") or {"bz": -6.0})
    now = datetime.now(timezone.utc)
    pinned = fb_space_sky.sky_payload(t0=now - timedelta(days=9))
    assert pinned["aurora"] is None and pinned["wind"] is None, pinned["wind"]
    assert pinned["nowcast"] is False
    assert asked == [], "a pinned page still fetched the nowcasts"
    # inside the page's own fade window the nowcasts still travel
    live = fb_space_sky.sky_payload(t0=now + timedelta(hours=1))
    assert live["nowcast"] is True
    assert live["aurora"] is not None and live["wind"] == {"bz": -6.0}


def _synthetic_oval(valid_at):
    """A bright band round the planet from 58N to 71N, valid at `valid_at`."""
    lats, lons, ps = [], [], []
    for la in range(58, 72):
        for lo in range(-180, 180, 2):
            lats.append(la)
            lons.append(lo)
            ps.append(80)
    return {"lat": lats, "lon": lons, "p": ps, "base_km": 100.0,
            "top_km": 250.0, "step": 2, "kp": 5.0, "valid": "synthetic",
            "valid_at": valid_at, "stale": False}


def test_the_oval_is_drawn_only_near_its_own_valid_time(tmp_path, sky_at):
    """The layer fades out three hours from the oval's time. It measured
    that from CK.now -- the instant the page is centred on -- which on a
    pinned page is the pinned instant, so an oval valid days away came out
    zero hours old and was painted as current. Measured from the oval's own
    valid time, the same band draws at its hour and not nine days off.

    Nuuk at 0315Z on 12 Sep is local midnight: dark, under the band."""
    base = sky_at(SKY_SEP12)
    t = base["clock"]["now"]
    cam = {"t": t, "lat": 64.18, "lon": -51.72, "az": 0, "alt": 25,
           "fov": 90, "mode": "horizon"}
    blits = {}
    for tag, valid_at in (("at its hour", t), ("nine days off", t + 9 * 86400)):
        pay = dict(base)
        pay["aurora"] = _synthetic_oval(valid_at)
        sub = tmp_path / tag.replace(" ", "_")
        sub.mkdir()
        ops = _sky_ops(_emit_sky(sub, pay), cam)
        # the aurora lands as ONE full-frame blit of its offscreen pass
        blits[tag] = sum(1 for o in ops if o["op"] == "drawImage"
                         and o["args"][1:5] == [0, 0, 1280, 760])
    assert blits == {"at its hour": 1, "nine days off": 0}, blits


def test_a_pinned_page_says_why_it_has_no_upstream_panel(tmp_path, sky_at):
    """A page with no solar wind on it because it is pinned must not say the
    L1 feed did not answer: nothing was asked."""
    pay = dict(sky_at(SKY_SEP12))
    pay["wind"] = None
    pay["nowcast"] = False
    page = _emit_sky(tmp_path, pay)
    got = _drive(page, "console.log(JSON.stringify("
                       "{w: r.el('wind').innerHTML}));")
    assert "pinned to 12 Sep 0315Z" in got["w"], got["w"]
    assert "did not answer" not in got["w"], got["w"]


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
    # 0 <= , not 0 < . The trend is a RATIO ROUNDED TO TWO PLACES, so any
    # collapse steeper than 200:1 against the hour's baseline lands on
    # exactly 0.0 -- which is a real reading and not a broken one. Caught
    # live on a quiet afternoon: coupling 2.6 against a baseline of 4499.6.
    assert w["trend"] is None or 0 <= w["trend"] < 100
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
                "__FB_BORDERS_JS__": "var BORDERS0=[];var BORDERS1=[];",
                # The real thing, not a stub: baking the textures is what
                # these tests are checking the page can be shipped with, and
                # it is a second of PIL rather than a fixture worth faking.
                fb_web_assets.SKY_TEX_TOKEN: fb_web_assets.sky_textures_js()})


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


def test_the_globe_rail_calls_its_build_instant_now_only_while_it_is(
        tmp_path):
    """The terminator rail opens on the instant the globe was BUILT for,
    and labelled that instant "(now)" forever: a globe docked through its
    half-hour rebuild window, or a saved copy opened a week later, still
    swore the terminator was now. A fresh page says "now"; an old one says
    "as built" and gives the wall clock beside it, and its button stops
    being labelled "now" too."""
    import time
    import numpy as np
    import fb_meso_web

    def page(name, built):
        gx, gy = np.meshgrid(np.arange(-180.0, 180.1, 6.0),
                             np.arange(-84.0, 84.1, 6.0))
        t = fb_meso_web.tile(gx, gy, None, None, name="G", source="fixture",
                             field=np.zeros(gx.shape),
                             fmeta={"label": "x", "lo": 0.0, "hi": 1.0,
                                    "ramp": [[0, 0, 0], [255, 255, 255]]},
                             step_deg=6.0)
        n = 2 * 24 * 6 + 1                          # ±24 h at 10 min
        sun = {"t0": built - 24 * 3600, "step": 600, "now": built,
               "sub": [[5.0, 180.0 - 2.5 * i] for i in range(n)]}
        return fb_meso_web.emit(str(tmp_path), name, [t],
                                meta={"title": "Space", "source": "fixture",
                                      "valid": "now", "sun": sun})

    now = int(time.time())
    fresh = page("fresh", now)
    stale = page("stale", now - 7 * 86400)
    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("node not installed")
    script = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      Object.defineProperty(this, 'src', {set: function () {}});
    };
    function rail(path) {
      const r = H.run(fs.readFileSync(path, 'utf8'), {width: 1280, height: 800});
      return {lab: r.el('trlab').textContent,
              btn: r.el('trnowb').textContent};
    }
    console.log(JSON.stringify({fresh: rail(%s), stale: rail(%s)}));
    """ % (json.dumps(_HEADLESS), json.dumps(str(fresh)),
           json.dumps(str(stale)))
    res = subprocess.run([node, "-e", script], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    got = json.loads(res.stdout)
    lab = got["stale"]["lab"]
    assert "(now)" not in lab and "as built" in lab, got
    wall = datetime.fromtimestamp(now, tz=timezone.utc)
    assert "now %d %s" % (wall.day, wall.strftime("%b")) in lab, got
    assert got["stale"]["btn"] == "built", got
    assert got["fresh"]["lab"].endswith("(now)"), got
    assert got["fresh"]["btn"] == "now", got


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


# ---------------------------------------------------------------------------
# The Sun and the Moon as bodies, not as circles.
#
# 7. THE GLYPHS ARE THE POSTER'S GLYPHS. astro.py draws the Sun and Moon from
#    real images and scales them by their true angular size; the page used to
#    draw a gold circle and a grey circle at a fixed 7 and 8 pixels. The
#    textures now travel, and so does the scale rule -- which matters far
#    beyond looks, because a fixed-size pair draws every solar eclipse
#    annular.
#
# 8. THE ECLIPSE IS COMPUTED IN THE PAGE, AGAINST astro's OWN ARITHMETIC.
#    A solar eclipse is topocentric -- the Moon's parallax is a degree, more
#    than its own width -- so it cannot be shipped for one observer on a page
#    whose premise is that the reader may stand anywhere (Rule 2 again, with
#    teeth). detect_eclipses is therefore ported, and a port is exactly the
#    thing that is right the day it is written and quietly wrong later, so
#    these hold the two implementations against each other on a real eclipse.
# ---------------------------------------------------------------------------
import shutil
import subprocess
from datetime import datetime, timezone

_HERE = _fb_sources.ROOT
_HEADLESS = os.path.join(_HERE, "gui_web", "fb_headless.js")

# 2027-08-02: the long total eclipse over Egypt. Luxor is inside the path,
# Venice sees a shallow partial, and Zimbabwe sees nothing -- one instant that
# exercises all three branches, which is why it is worth baking a page for.
TSE_2027 = datetime(2027, 8, 2, 10, 6, tzinfo=timezone.utc)
TSE_T = int(TSE_2027.timestamp())
TOTALITY = (24.5, 33.0)        # inside the path
PARTIAL = (45.0, 12.0)         # Venice
NO_ECLIPSE = (-20.0, 30.0)

# Observers at the same instant chosen to span both sides of astro's
# 32-degree horizon-swell fade: two with the Sun essentially on the horizon,
# one with it well up, one in between. None is anywhere near the shadow,
# which matters -- an eclipse pins the scale and would hide the effect.
SWELL_SPOTS = [(0.0, -60.0), (35.0, -70.0), (10.0, -45.0), (-20.0, 30.0)]

# 2026-03-03: a total lunar eclipse, which is the one that can put an
# eclipsed body down on the horizon where the swell would otherwise fire.
TLE_2026 = datetime(2026, 3, 3, 11, 34, tzinfo=timezone.utc)
TLE_T = int(TLE_2026.timestamp())

# THE WINDOW A PAGE CAN ANSWER FOR. A payload samples t0-24h .. t0+24h
# (fb_space_sky.SKY_SPAN_H, 145 samples 20 min apart) and trackAt CLAMPS an
# instant outside that to the nearest end sample -- so a test naming a fixed
# instant against the `sky` fixture (built for NOW) got the right sidereal
# time and another day's Sun and Moon, and drifted a little further every
# day the suite ran. A fixed instant is asked of a page baked around it.
# Three windows cover every fixed instant that used to be asked of the
# `sky` fixture (unix s, UTC); the eclipse, lunar-eclipse, gibbous and
# Moon-halo pages bake their own around theirs:
#   SKY_SEP12: t0 2026-09-12 03:15Z, window 1789096500 (11 Sep 03:15Z) ..
#     1789269300 (13 Sep 03:15Z). Earliest asked 1789099995 (11 Sep 04:13Z,
#     58 min in); latest 1789265969 (13 Sep 02:19Z, 56 min from the end);
#     the offsets 1789102800 + 9 h = 1789135200 and 1789265549/969 - 6 h =
#     1789243949 / 1789244369, and the loop 1789254200..1789259000, all sit
#     between them.
#   SKY_SEP13: t0 2026-09-13 23:00Z, window 1789254000 .. 1789426800 (14 Sep
#     23:00Z); holds the Key West evening 1789342744 - 1 h = 1789339144
#     (13 Sep 22:39Z) .. 1789342744 + 3 h = 1789353544 (14 Sep 02:39Z), 20 h
#     clear of the end.
#   SKY_SEP30: t0 2026-09-30 08:14Z, window 1790669640 .. 1790842440; holds
#     1790756040 (30 Sep 08:14Z) at its centre.
SKY_SEP12 = datetime(2026, 9, 12, 3, 15, tzinfo=timezone.utc)
SKY_SEP13 = datetime(2026, 9, 13, 23, 0, tzinfo=timezone.utc)
SKY_SEP30 = datetime(2026, 9, 30, 8, 14, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def sky_at():
    """sky_payload baked around a chosen instant, once per instant for the
    module: a window costs about six seconds, and every test that shares
    one shares the bake. Tests copy before they add an observer or a
    horizon (dict(sky), _with_horizon), so the cached payload stays
    clean."""
    import fb_space_sky
    made = {}

    def bake(t0):
        if t0 not in made:
            made[t0] = fb_space_sky.sky_payload(t0=t0)
        return made[t0]
    return bake


def _node():
    return shutil.which("node") or shutil.which("nodejs")


_CLOCK_RE = re.compile(r'"clock":\s*(\{[^{}]*\})')
_WINDOWS = {}


def _page_window(html_path):
    """(first, last): the sampled instants a baked page can answer for,
    read off the clock in its <script id="fb-sky"> payload."""
    key = str(html_path)
    st = os.stat(key)
    memo = _WINDOWS.get(key)
    if memo and memo[0] == (st.st_mtime_ns, st.st_size):
        return memo[1]
    html = open(key, encoding="utf-8").read()
    m = re.search(r'id="fb-sky" type="application/json">(.*?)</script>',
                  html, re.S)
    assert m, "no fb-sky payload in %s" % key
    ck = _CLOCK_RE.search(m.group(1))
    # the clock is flat, so the cheap match is the whole of it; parse the
    # payload only if it has grown something the regex cannot span
    ck = json.loads(ck.group(1)) if ck else json.loads(m.group(1))["clock"]
    win = (ck["t0"], ck["t0"] + ck["step"] * (ck["n"] - 1))
    _WINDOWS[key] = ((st.st_mtime_ns, st.st_size), win)
    return win


def _inside_window(html_path, frames, outside_ok):
    """Refuse a request the page would silently clamp.

    trackAt pins an instant outside the sampled window to the nearest end
    sample, so the page answers with the right sidereal time and another
    day's Sun and Moon -- a test asking that gets a picture that drifts a
    little more every day the suite runs. A test that means to ask outside
    says so with outside_ok=True."""
    if outside_ok:
        return
    lo, hi = _page_window(html_path)

    def iso(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%MZ")
    for f in frames:
        t = f.get("t")
        if t is None:
            continue
        if not lo <= t <= hi:
            raise AssertionError(
                "instant %s (%s) is outside the page's sampled window %d..%d "
                "(%s .. %s): the page would clamp it to the nearest end and "
                "answer for another day. Bake the page for it with "
                "sky_at(...), or pass outside_ok=True to ask on purpose."
                % (t, iso(t), lo, hi, iso(lo), iso(hi)))


def _ask_page(html_path, opts, width=1280, height=760, outside_ok=False):
    """Run the emitted sky under gui_web/fb_headless.js and ask it what it
    believes, through the page's own FB_SKY hook.

    An instant outside the page's sampled window is refused unless
    outside_ok is passed: see _inside_window."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    _inside_window(html_path, [opts], outside_ok)
    harness = """
    const H = require(%s);
    const fs = require('fs');
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: %d, height: %d});
    console.log(JSON.stringify(r.window.FB_SKY(%s)));
    """ % (json.dumps(_HEADLESS), json.dumps(str(html_path)), width, height,
           json.dumps(opts))
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr[-3000:]
    return json.loads(res.stdout)


def _sky_ops(html_path, opts, width=1280, height=760, outside_ok=False):
    """The canvas ops of ONE painted frame, after the last clear.

    _ask_page reports what the page believes; this reports what it drew, and
    the two catch different things. A fill can be computed perfectly and
    still land in the wrong place. Same window guard as _ask_page."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    _inside_window(html_path, [opts], outside_ok)
    harness = """
    const H = require(%s);
    const fs = require('fs');
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: %d, height: %d});
    r.window.FB_SKY(%s);
    const ops = r.ops('skycv');
    let last = 0;
    ops.forEach((o, i) => { if (o.op === 'clearRect') last = i; });
    console.log(JSON.stringify(ops.slice(last).map(function (o) {
      // scalars only -- drawImage carries the element itself, and a DOM
      // node cannot be stringified (it points back at its document)
      return {op: o.op,
              args: (o.args || []).map(function (a) {
                var k = typeof a;
                return (k === 'number' || k === 'string' || k === 'boolean')
                       ? a : null;
              }),
              // gradients carry their stops AND their two circles: a fill
              // can be the right colour and still be centred wrong
              fill: typeof o.fill === 'string' ? o.fill
                    : {stops: (o.fill && o.fill.stops) || [],
                       args: (o.fill && o.fill.args) || [],
                       kind: (o.fill && o.fill.kind) || ''},
              stroke: typeof o.stroke === 'string' ? o.stroke : 'gradient',
              // the pen's width, which is how a test names a stroke whose
              // COLOUR is computed from the hour and so cannot be quoted
              lw: o.lw};
    })));
    """ % (json.dumps(_HEADLESS), json.dumps(str(html_path)), width, height,
           json.dumps(opts))
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr[-3000:]
    return json.loads(res.stdout)


def _skyline(ops):
    """Where the skyline outline is in a frame's ops.

    Its COLOUR used to be a fixed pale green a test could quote. It is the
    airlight now -- so it changes with the hour, which is the whole point of
    the change -- and the 1.5 px pen is what still names it."""
    return next(i for i, o in enumerate(ops)
                if o["op"] == "stroke" and o["lw"] == 1.5)


def _with_horizon(sky, lat, lon, sea, sea_far, alt=-0.08):
    """A copy of the payload carrying a horizon of our own making.

    Synthetic on purpose. The real profile needs the tile server and takes
    a different shape at every spot, and neither is what a test of the
    DRAWING wants to depend on."""
    out = dict(sky)
    out["observer"] = {"lat": lat, "lon": lon, "label": "test"}
    out["horizon"] = {
        "az": list(range(360)),
        "alt": list(alt) if isinstance(alt, (list, tuple)) else [alt] * 360,
        "range_km": [12.0] * 360,
        # two ranks: a low near one and the skyline itself behind it
        "ridges": [[(alt[i] if isinstance(alt, (list, tuple)) else alt) - 0.5
                    for i in range(360)],
                   list(alt) if isinstance(alt, (list, tuple)) else [alt] * 360],
        "ridge_km": [2.0, 60.0],
        "sea": list(sea), "sea_far": list(sea_far),
        "lat": lat, "lon": lon, "obs_m": 2.0, "radius_km": 150.0,
        "source": "synthetic",
    }
    return out


def _water_fill(ops, width=1280, height=760):
    """The water's own fill in a painted frame, or None.

    Identified by WHAT IT IS rather than by the clip in front of it: the
    water covers the frame and lets its clip decide where it lands, so it is
    a full-canvas gradient fillRect -- and the only other one is the sky
    backdrop, which comes first. Counting clips used to be enough and is
    not any more, because the haze is clipped to the sky now too.
    """
    full = [o for o in ops if o["op"] == "fillRect"
            and not isinstance(o["fill"], str) and o["fill"]["stops"]
            and o["args"][2] >= width - 1 and o["args"][3] >= height - 1]
    return full[1] if len(full) > 1 else None


def _water_clip(ops):
    """The index of the clip the water drew inside, or None."""
    fill = _water_fill(ops)
    if fill is None:
        return None
    i = ops.index(fill)
    for j in range(i, -1, -1):
        if ops[j]["op"] == "clip":
            return j
    return None


def _astro_truth(t, lat, lon):
    """The same instant and observer, through astro.detect_eclipses."""
    import math
    import ephem
    import astro
    o = ephem.Observer()
    o.pressure = 0                     # geometric, as the page is
    o.lat, o.lon = str(lat), str(lon)
    o.date = ephem.Date(datetime.fromtimestamp(t, timezone.utc)
                        .replace(tzinfo=None))
    sun, moon = ephem.Sun(), ephem.Moon()
    sun.compute(o)
    moon.compute(o)
    solar, frac, lunar = astro.detect_eclipses(
        sun, moon,
        math.degrees(float(sun.az)), math.degrees(float(sun.alt)),
        math.degrees(float(moon.az)), math.degrees(float(moon.alt)))
    return {"sun": (math.degrees(float(sun.az)), math.degrees(float(sun.alt)),
                    float(sun.size)),
            "moon": (math.degrees(float(moon.az)), math.degrees(float(moon.alt)),
                     float(moon.size)),
            "solar": solar, "frac": float(frac), "lunar": lunar}


@pytest.fixture(scope="module")
def eclipse_page(tmp_path_factory):
    """A sky baked for the instant of the 2027 totality."""
    import fb_space_sky
    out = tmp_path_factory.mktemp("tse2027")
    return fb_space_sky.emit(str(out), t0=TSE_2027)


# ---------------------------------------------------------------------------
# Rule 3 again, with the bug it was hiding
# ---------------------------------------------------------------------------
def test_the_shipped_distance_is_geocentric_like_the_position(sky):
    """`.g_ra`/`.g_dec` are geocentric and `.earth_distance` after
    compute(observer) is TOPOCENTRIC -- it moves by a whole Earth radius
    between an observer under the Moon and one with it on the horizon. Ship
    the two together and the page gets a geocentric direction wearing
    somebody else's topocentric distance, then subtracts the observer again.

    The direction error hides (a hundredth of a degree). What does not hide
    is the apparent SIZE the page derives from the distance, because total
    versus annular is settled by a one-percent margin between two radii."""
    import ephem
    import fb_space_sky
    ck = sky["clock"]
    for k in range(0, ck["n"], 37):
        when = ephem.Date(datetime.fromtimestamp(ck["t0"] + k * ck["step"],
                                                 timezone.utc)
                          .replace(tzinfo=None))
        geo = ephem.Moon()
        geo.compute(when)                       # a bare date IS geocentric
        want = float(geo.earth_distance) * fb_space_sky._AU_ER
        got = sky["moon"]["er"][k]
        assert abs(got - want) < 0.01, (k, got, want)
        # and it is NOT the number the old code shipped
        o = ephem.Observer()
        o.pressure = 0
        o.lat, o.lon = "0", "0"
        o.date = when
        topo = ephem.Moon()
        topo.compute(o)
        assert abs(float(topo.earth_distance) * fb_space_sky._AU_ER - want) > 1e-6


def test_the_distance_is_shipped_finely_enough_to_size_a_disc(sky):
    """A tenth of an Earth radius is 640 km, which is 0.17% of the Moon's
    distance -- wider than the whole margin between a total eclipse and an
    annular one, and the page reads the Moon's apparent size off this."""
    txt = [repr(v) for v in sky["moon"]["er"][:20]]
    places = max(len(t.split(".")[1]) if "." in t else 0 for t in txt)
    assert places >= 3, ("the Moon's distance is shipped too coarsely to "
                         "size its disc: %s" % txt[:4])


# ---------------------------------------------------------------------------
# Rule 7 -- the glyphs
# ---------------------------------------------------------------------------
def test_the_textures_are_the_files_astro_draws_from():
    """Rule 1, applied one step past a colormap. The page's Sun and Moon are
    astro's own images read through astro's own module constants, so swapping
    the file the poster draws from moves the browser with it."""
    import astro
    import fb_web_assets
    js = fb_web_assets.sky_textures_js()
    assert js.startswith("var SKY_TEX = ")
    tex = json.loads(js[len("var SKY_TEX = "):-1])
    for key in ("sun", "moon", "corona"):
        assert key in tex, key
        assert tex[key]["src"].startswith("data:image/png;base64,"), key
    # astro's knobs, not a second set tuned by hand in the template
    assert tex["sun"]["blend"] == astro.SUN_MAP_BLEND
    assert tex["sun"]["contrast"] == astro.SUN_MAP_CONTRAST
    assert tex["moon"]["contrast"] == astro.MOON_MAP_CONTRAST
    assert tex["corona"]["reach"] == astro.CORONA_MAP_REACH
    assert tex["refArcsec"] == astro.GLYPH_REF_ARCSEC
    assert tex["rim"] == astro.ECLIPSE_RIM_STRENGTH


def test_a_texture_that_will_not_load_is_not_a_failed_page(monkeypatch):
    """astro's own loaders fall back to a procedural surface rather than take
    a run down; the page falls back to the smooth disc it drew before. Either
    way a missing icons/ file must not stop a sky being built."""
    import astro
    import fb_web_assets
    monkeypatch.setattr(astro, "SUN_TEXTURE_MAP", "/nonexistent/sun.png")
    monkeypatch.setattr(astro, "MOON_TEXTURE_MAP", "/nonexistent/moon.png")
    monkeypatch.setattr(astro, "CORONA_TEXTURE_MAP", "/nonexistent/corona.png")
    monkeypatch.setattr(astro, "_CORONA_MAP_CACHE", None)
    js = fb_web_assets.sky_textures_js()
    tex = json.loads(js[len("var SKY_TEX = "):-1])
    assert "sun" not in tex and "moon" not in tex and "corona" not in tex
    assert tex["refArcsec"] == astro.GLYPH_REF_ARCSEC


def test_the_emitted_sky_carries_its_textures_inline(eclipse_page):
    """Same rule as every other viewer here: one file, no sidecar, no CDN."""
    html = open(eclipse_page, encoding="utf-8").read()
    assert "__FB_SKY_TEX__" not in html
    assert "data:image/png;base64," in html
    for bad in ("http://", "https://", "<script src=", '<link rel="stylesheet"'):
        assert bad not in html, bad


def test_the_two_discs_keep_their_true_ratio(eclipse_page):
    """Both glyphs are scaled by their own angular size about astro's
    GLYPH_REF_ARCSEC, so the Moon swells and shrinks against a near-constant
    Sun exactly as it really does. That swing IS total-versus-annular: a page
    that drew both at a fixed size would draw the ring of fire and the
    totality identically, which is what 7 and 8 pixels did."""
    got = _ask_page(eclipse_page, {"t": TSE_T, "lat": TOTALITY[0],
                                   "lon": TOTALITY[1], "fov": 120})
    ratio_drawn = got["moon"]["radiusPx"] / got["sun"]["radiusPx"]
    ratio_true = got["moon"]["arcsec"] / got["sun"]["arcsec"]
    assert abs(ratio_drawn - ratio_true) < 1e-9, (ratio_drawn, ratio_true)
    # and on this day the Moon really does look the bigger of the two --
    # which is the whole reason the eclipse below is total
    assert ratio_true > 1.02, ratio_true


def test_the_discs_are_sized_at_the_zenith_and_grow_toward_the_horizon(eclipse_page):
    """The size Evan asked for, at the widest the horizon view goes (the
    projection is clamped at a 120-degree field).

    ANCHORED HIGH IN THE SKY, which is the correction the swell forced. The
    original ask was for a tray icon and the number was set to 22 px -- but
    that was set before the swell existed, and the thing Evan had actually
    been looking at when he asked was a low Sun, already wearing a 1.34
    multiplier. So the anchor is where the multiplier is 1: about 30 px at
    the zenith, and about 54 down on the horizon once the first-person
    amplitude is applied to it."""
    high = _ask_page(eclipse_page, {"t": TSE_T, "lat": PARTIAL[0],
                                    "lon": PARTIAL[1], "fov": 120,
                                    "mode": "horizon"})
    low = _ask_page(eclipse_page, {"t": TSE_T, "lat": SWELL_SPOTS[0][0],
                                   "lon": SWELL_SPOTS[0][1], "fov": 120,
                                   "mode": "horizon"})
    for kind in ("sun", "moon"):
        assert high[kind]["alt"] > 40, (kind, high[kind]["alt"])
        assert high[kind]["swell"] == 1.0, kind
        dia = 2 * high[kind]["radiusPx"]
        assert 27 <= dia <= 33, (kind, dia)
        # and on the horizon the same disc is the full swell bigger
        assert low[kind]["alt"] < 3, (kind, low[kind]["alt"])
        lo_dia = 2 * low[kind]["radiusPx"]
        assert 48 <= lo_dia <= 58, (kind, lo_dia)


def test_zooming_in_grows_the_discs_with_everything_else(eclipse_page):
    """In the horizon view the picture is what looking is like, so the bodies
    scale with the field of view rather than floating at a fixed size."""
    wide = _ask_page(eclipse_page, {"t": TSE_T, "lat": PARTIAL[0],
                                    "lon": PARTIAL[1], "fov": 120})
    tight = _ask_page(eclipse_page, {"t": TSE_T, "lat": PARTIAL[0],
                                     "lon": PARTIAL[1], "fov": 12})
    assert tight["sun"]["radiusPx"] > 9 * wide["sun"]["radiusPx"]


def test_the_apparent_size_is_the_observers_own(eclipse_page):
    """Derived from the distance the page itself computed, not read off the
    builder's payload -- which would be one observer's answer handed to
    every observer, and the Moon's swings 1.7% with altitude."""
    import math
    for lat, lon in (TOTALITY, PARTIAL, NO_ECLIPSE):
        got = _ask_page(eclipse_page, {"t": TSE_T, "lat": lat, "lon": lon})
        want = _astro_truth(TSE_T, lat, lon)
        for kind, idx in (("sun", "sun"), ("moon", "moon")):
            assert abs(got[kind]["arcsec"] - want[idx][2]) < 0.5, (
                lat, lon, kind, got[kind]["arcsec"], want[idx][2])


# ---------------------------------------------------------------------------
# Rule 8 -- the eclipse, against astro
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("lat,lon,verdict", [
    (TOTALITY[0], TOTALITY[1], "Total solar eclipse"),
    (PARTIAL[0], PARTIAL[1], "Partial solar eclipse"),
    (NO_ECLIPSE[0], NO_ECLIPSE[1], None),
])
def test_the_page_and_astro_see_the_same_eclipse(eclipse_page, lat, lon, verdict):
    """One instant, three observers, two implementations. The page has to
    agree with astro.detect_eclipses on WHETHER there is an eclipse, on how
    deep it is, and on where the bite sits -- and it has to disagree with
    ITSELF between the three, because that is the parallax the whole
    move-the-observer design exists for."""
    got = _ask_page(eclipse_page, {"t": TSE_T, "lat": lat, "lon": lon})
    want = _astro_truth(TSE_T, lat, lon)
    assert (got["words"] or {}).get("verdict") == verdict

    ps, ts = got["eclipse"]["solar"], want["solar"]
    assert (ps is None) == (ts is None), (ps, ts)
    assert abs(got["eclipse"]["frac"] - want["frac"]) < 0.005
    if ts is None:
        return
    assert abs(ps["ox"] - ts["ox"]) < 0.01, (ps["ox"], ts["ox"])
    assert abs(ps["oy"] - ts["oy"]) < 0.01, (ps["oy"], ts["oy"])
    assert abs(ps["rm"] - ts["rm"]) < 0.001, (ps["rm"], ts["rm"])
    assert bool(ps["total"]) is bool(ts["total"])


def test_the_observer_stands_on_the_ellipsoid(eclipse_page):
    """A latitude is GEODETIC -- the angle of the local vertical, not the
    angle from the centre -- and the two differ by 0.19 degrees at the 45th
    parallel, where the observer is also 0.3% nearer the centre. A spherical
    observer puts the parallax 0.003 degrees out, peaking at mid-latitudes,
    which is 1.3% of the Moon's own radius: nothing for a moonrise and the
    currency an eclipse is settled in."""
    got = _ask_page(eclipse_page, {"t": TSE_T, "lat": 45.0, "lon": 12.0})
    want = _astro_truth(TSE_T, 45.0, 12.0)
    assert abs(got["moon"]["alt"] - want["moon"][1]) < 0.001, (
        got["moon"]["alt"], want["moon"][1])
    assert abs(got["sun"]["alt"] - want["sun"][1]) < 0.001


def test_a_totality_darkens_the_sky_and_brings_the_stars_out(eclipse_page):
    """The half of an eclipse that no census of the glyph can see, and the
    half everyone who has stood under one talks about first. astro's own
    modifiers: a heavily non-linear dimming that does almost nothing until
    the last few percent, then a steel blue-grey twilight."""
    # aimed at the Sun in both, because the sky gradient now follows where
    # the camera is looking and an undetermined camera makes this a
    # measurement of the page's opening view rather than of the eclipse
    tot = _ask_page(eclipse_page, {"t": TSE_T, "lat": TOTALITY[0],
                                   "lon": TOTALITY[1], "at": "sun"})
    part = _ask_page(eclipse_page, {"t": TSE_T, "lat": PARTIAL[0],
                                    "lon": PARTIAL[1], "at": "sun"})

    def lum(hexcol):
        v = int(hexcol[1:], 16)
        return ((v >> 16 & 255) * 0.299 + (v >> 8 & 255) * 0.587
                + (v & 255) * 0.114) / 255.0

    # the Sun is 80 degrees up and the sky is night-dark
    assert tot["sun"]["alt"] > 60
    assert lum(tot["sky"]["tint"][0]) < 0.25 * lum(tot["sky"]["ladder"][0])
    assert tot["sky"]["night"] > 0.8, tot["sky"]["night"]
    # a fifth of the Sun's diameter covered changes almost nothing, which is
    # also right -- eyes and cameras keep up until the last ten percent
    assert abs(lum(part["sky"]["tint"][0])
               - lum(part["sky"]["ladder"][0])) < 0.03
    assert part["sky"]["night"] < 0.05


def test_the_moon_is_not_drawn_a_second_time_over_the_eclipsed_sun(eclipse_page):
    """During a solar eclipse the SUN's glyph carries the silhouette -- that
    is where the bite, the limb rim and the corona have to agree with each
    other. A second Moon painted on its own lands an earthshine-lit ball on
    top of the corona, which is what it did. The label goes with it."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: 1280, height: 760});
    function labels(o) {
      r.window.FB_SKY(o);
      return r.ops('skycv').filter(x => x.op === 'fillText').map(x => x.args[0]);
    }
    console.log(JSON.stringify({
      total: labels(%s), clear: labels(%s)}));
    """ % (json.dumps(_HEADLESS), json.dumps(str(eclipse_page)),
           json.dumps({"t": TSE_T, "lat": TOTALITY[0], "lon": TOTALITY[1],
                       "fov": 30, "at": "sun"}),
           json.dumps({"t": TSE_T, "lat": NO_ECLIPSE[0], "lon": NO_ECLIPSE[1],
                       "fov": 30, "at": "sun"}))
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr[-3000:]
    got = json.loads(res.stdout)
    assert "Sun" in got["total"]
    assert "Moon" not in got["total"], "the Moon was drawn twice at totality"
    # and away from the eclipse it is an ordinary body again
    assert "Moon" in got["clear"] and "Sun" in got["clear"]


def test_the_page_still_has_the_glyph_machinery_these_rules_need():
    """The seams the rules above run through. Losing one in a refactor takes
    the texture or the eclipse off the page without taking a test with it,
    because an untextured disc and a missed bite both still draw."""
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    for hook in ("__FB_SKY_TEX__", "function texMult(", "function paintSun(",
                 "function paintMoon(", "function paintCorona(",
                 "function eclipses(", "function tangentOffset(",
                 "function skyBasis(", "function bearingToward(",
                 "function eclipseWords(", "function horizonSwell(",
                 "function frameAlts(", "function skyAtAlt(",
                 "window.FB_SKY", 'id="eclipse"'):
        assert hook in src, hook


# ---------------------------------------------------------------------------
# The horizon swell -- the one number on the glyph that is not physics
# ---------------------------------------------------------------------------
def test_the_discs_swell_toward_the_horizon(eclipse_page, monkeypatch):
    """The big moonset Moon. astro._horizon_size_factor, and deliberately not
    physics: the true angular size is about 1.5% SMALLER down there, because
    the observer is a whole Earth radius further away, and the page already
    draws that off the distance. This is drawn anyway because a setting Sun
    that does not swell looks wrong to anyone who has watched one.

    Held to astro's own curve rather than to a shape of our own, so retuning
    the poster's HORIZON_ENLARGE moves the browser with it."""
    import astro
    # THE SAME CURVE at the page's own amplitude: _horizon_size_factor reads
    # the module global, so borrowing it for the first-person value is how
    # you ask "is this astro's shape?" without asking "is it the poster's
    # size?" -- which it deliberately is not. See
    # test_the_swell_is_astros_and_not_a_second_taste.
    monkeypatch.setattr(astro, "HORIZON_ENLARGE",
                        astro.HORIZON_ENLARGE_FIRST_PERSON)
    seen_high, seen_low = False, False
    for lat, lon in SWELL_SPOTS:
        got = _ask_page(eclipse_page, {"t": TSE_T, "lat": lat, "lon": lon})
        assert got["eclipse"]["solar"] is None, (lat, lon)
        for kind in ("sun", "moon"):
            b = got[kind]
            want = astro._horizon_size_factor(b["alt"])
            assert abs(b["swell"] - want) < 1e-6, (lat, lon, kind, b["alt"],
                                                   b["swell"], want)
            if b["alt"] > 40:
                seen_high = True
                assert b["swell"] == 1.0
            if b["alt"] < 3:
                seen_low = True
                assert b["swell"] > 1.7, b["swell"]
    assert seen_high and seen_low, (
        "the sample stopped spanning the fade, so this asserts nothing")


def test_the_swell_is_astros_and_not_a_second_taste():
    """Rule 1 for a knob rather than a colormap: both the amount of the swell
    and where it fades out come from astro.

    TWO AMPLITUDES, deliberately, and both in astro three lines apart. The
    poster's dome is dense -- diurnal tracks, twilight annuli, planet markers
    and labels -- and a disc pushed toward double crowds all of them; the
    browser sky is a picture of standing outside, mostly empty air at the
    horizon, and it draws nothing below -2 degrees so the ghost-blob failure
    that pinned the poster at 0.35 cannot happen there. What must NOT happen
    is a second number appearing in the template, which is why this checks
    where the shipped one comes from rather than what it is."""
    import astro
    import fb_web_assets
    js = fb_web_assets.sky_textures_js()
    tex = json.loads(js[len("var SKY_TEX = "):-1])
    assert tex["horizonEnlarge"] == astro.HORIZON_ENLARGE_FIRST_PERSON
    assert tex["horizonFadeDeg"] == astro.HORIZON_ENLARGE_FADE_DEG
    # the first-person view swells harder than the poster, and both are real
    assert astro.HORIZON_ENLARGE_FIRST_PERSON > astro.HORIZON_ENLARGE > 0


def test_an_eclipse_pins_the_discs_to_their_true_scale(eclipse_page,
                                                       tmp_path_factory):
    """astro's exception, and it is not cosmetic. Everything inside the glyph
    is measured in disc radii off the DRAWN radius -- the Moon's offset, its
    size relative to the Sun's, the umbra -- and the whole point of the
    true-ratio scaling is that a total eclipse covers and an annular one
    leaves a ring. Swell one body by 35% near the horizon and that margin is
    gone: a setting totality would draw as a partial.

    Checked on the 2026 lunar eclipse, because that is the one that can put
    an eclipsed body ON the horizon -- the same spot twelve hours later is
    the control, and there the Moon swells as anything else would."""
    import fb_space_sky
    out = tmp_path_factory.mktemp("tle2026")
    page = fb_space_sky.emit(str(out), t0=TLE_2026)
    lat, lon = 15.0, -80.0                 # the Moon rising, deep in the umbra

    during = _ask_page(page, {"t": TLE_T, "lat": lat, "lon": lon})
    assert during["eclipse"]["lunar"] and during["eclipse"]["lunar"]["total"]
    assert abs(during["moon"]["alt"]) < 5, during["moon"]["alt"]
    assert during["moon"]["swell"] == 1.0, "the eclipsed Moon was swollen"

    after = _ask_page(page, {"t": TLE_T + 12 * 3600, "lat": lat, "lon": lon})
    assert after["eclipse"]["lunar"] is None
    assert after["moon"]["alt"] < 32
    assert after["moon"]["swell"] > 1.3, "an ordinary low Moon lost its swell"
    assert after["moon"]["radiusPx"] > 1.25 * during["moon"]["radiusPx"]


def test_tilting_up_leaves_the_horizon_colour_at_the_horizon(eclipse_page):
    """The sky is a two-stop vertical ramp across the canvas, and the two
    stops used to BE the zenith colour and the horizon colour -- which is
    right only while the camera points at the horizon. Tilt up to look at
    something overhead and the frame contains no horizon at all, but the
    ramp still laid the sunrise's orange along its bottom edge: a warm band
    across the middle of a picture of the top of the sky.

    Measured as warmth, red minus blue, which is what the eye is objecting
    to. Same instant, same observer, same field -- only the tilt moves."""
    # a Sun just ABOVE the horizon, which is the ladder rung that is
    # actually orange -- a degree lower and it is civil twilight's mauve,
    # and the thing being measured stops being the thing complained about
    lat, lon = SWELL_SPOTS[1]

    def warmth(opts):
        got = _ask_page(eclipse_page, dict({"t": TSE_T, "lat": lat, "lon": lon,
                                            "fov": 68, "az": 90,
                                            "mode": "horizon"}, **opts))
        assert 0 < got["sun"]["alt"] < 5, got["sun"]["alt"]

        def rb(hexcol):
            v = int(hexcol[1:], 16)
            return ((v >> 16 & 255) - (v & 255)) / 255.0
        return [rb(c) for c in got["sky"]["tint"]]

    low = warmth({"alt": 14})                      # looking at the sunrise
    high = warmth({"alt": 88})                     # looking straight up
    # at the horizon the bottom of the frame is strongly warm
    assert low[1] > 0.35, low
    # tilted up, neither end of the ramp is
    assert high[1] < 0.05, high
    assert high[0] < 0.05, high
    # and the top of the frame was never the warm end either way
    assert low[0] < low[1]


# ---------------------------------------------------------------------------
# The Astro row's Date and Time boxes.
#
# 9. THE SAME TWO BOXES MEAN THE SAME THING IN EVERY PRODUCT THAT READS THEM.
#    The poster, the Sun Map and now the browser sky all run off the pair of
#    line-edits in the Astro row. The sky ignored them -- it built for "now"
#    whatever was typed -- which reads as a broken control rather than as an
#    unimplemented one, because the location box beside them works.
#
#    They are LOCAL to the place, which is astro.py's rule and not a new one,
#    and they are resolved through astro.local_when so there is exactly one
#    implementation of it. A date the poster draws and the sky refuses would
#    be invisible until somebody typed it.
# ---------------------------------------------------------------------------
def test_empty_boxes_mean_now():
    """The pair is optional and absent means now -- so a reader who never
    touches them gets the live sky, which is the common case."""
    import fb_space_sky
    assert fb_space_sky.when("KVPC", "", "") is None
    assert fb_space_sky.when("KVPC", None, None) is None


def test_the_boxes_are_the_locations_own_clock():
    """"14:00" typed against Sydney is two in the afternoon THERE. The sky is
    the view from one spot, so its clock is that spot's -- the Sun Map is the
    deliberate exception, because a map of the planet has no local anything."""
    import fb_space_sky
    got = fb_space_sky.when("YSSY", "20280722", "14:00")
    assert got.tzinfo is not None
    # 14:00 AEST is 04:00 UTC; a page built as if the box were UTC would put
    # the Sun below the horizon instead of most of the way up a winter sky
    assert (got.year, got.month, got.day, got.hour) == (2028, 7, 22, 4), got


def test_the_offset_is_the_requested_dates_and_not_todays():
    """Localized against the date asked for, so a July time asked for in
    January is not an hour out -- and on the two changeover weekends it is
    not an hour out in the interesting direction."""
    import fb_space_sky
    jan = fb_space_sky.when("KVPC", "20280115", "14:00")
    jul = fb_space_sky.when("KVPC", "20280715", "14:00")
    assert jan.hour == 19, jan          # EST, UTC-5
    assert jul.hour == 18, jul          # EDT, UTC-4


def test_one_box_leaves_the_other_alone():
    """A date with no time keeps the current time of day and a time with no
    date keeps today, which is what filling in one of two boxes means."""
    import fb_space_sky
    d = fb_space_sky.when("KVPC", "20280722", "")
    t = fb_space_sky.when("KVPC", "", "14:00")
    # IN THE OBSERVER'S OWN DAY, not in Greenwich's. The boxes are local --
    # that is the whole point of resolving the location before reading them
    # -- so a date typed against a Georgia airport has to be checked after
    # coming back to Georgia. Compared in UTC this passed all day and failed
    # every evening: after 8pm Eastern, local 22 July is already the 23rd at
    # Greenwich, and the assertion was reading a UTC field.
    import astro
    lat, lon, _lab, _slug = astro.resolve_location("KVPC")
    _local, tz, _name = astro.local_when(float(lat), float(lon), "20280722", "")
    back = d.astimezone(tz)
    assert (back.year, back.month, back.day) == (2028, 7, 22), back
    assert t is not None and t.year >= 2025


def test_the_rule_is_astros_and_there_is_only_one_of_it(monkeypatch):
    """Rule 1 again. The parsing is not reimplemented here; a poster and a
    page that disagree about what 20280722 means is exactly the drift this
    suite exists to catch, so the sky asks astro."""
    import astro
    import fb_space_sky
    calls = []
    real = astro.local_when

    def spy(lat, lon, date_str=None, time_str=None):
        calls.append((round(lat, 2), round(lon, 2), date_str, time_str))
        return real(lat, lon, date_str, time_str)

    monkeypatch.setattr(astro, "local_when", spy)
    fb_space_sky.when("YSSY", "20280722", "14:00")
    assert calls and calls[0][2:] == ("20280722", "14:00"), calls
    assert calls[0][0] < 0, "the location did not reach the clock"


def test_a_bad_date_is_refused_rather_than_quietly_ignored():
    """The poster raises on a date it cannot read and so does this. Silently
    building for now is how a typed box turns into a decorative one."""
    import fb_space_sky
    with pytest.raises(ValueError):
        fb_space_sky.when("KVPC", "22nd July", None)
    with pytest.raises(ValueError):
        fb_space_sky.when("KVPC", None, "2pm")


def test_the_builder_classifies_its_extras_by_shape(tmp_path):
    """astro.py reads its own date/time extras by FORMAT in any order, so a
    caller with a time but no date needs no placeholder. The sky's CLI does
    the same, which is what lets the tab append whichever boxes are filled
    and nothing else -- and it is checked by running the thing, because a
    regex that has drifted still looks like a regex."""
    import subprocess
    import sys
    out = tmp_path / "cli"
    res = subprocess.run(
        [sys.executable, _fb_sources.source("fb_space_sky"),
         str(out), "14:00", "YSSY", "20280722"],   # deliberately out of order
        capture_output=True, text=True, timeout=900)
    assert res.returncode == 0, res.stderr[-3000:]
    page = out / "live_sky.html"
    assert page.exists(), res.stdout[-2000:]
    pay = json.loads(re.search(
        r'<script id="fb-sky" type="application/json">(.*?)</script>',
        open(page, encoding="utf-8").read(), re.S).group(1))
    # 2028-07-22 14:00 in Sydney is 04:00 UTC, and the rail centres there
    when = datetime.fromtimestamp(pay["clock"]["now"], timezone.utc)
    assert (when.year, when.month, when.day, when.hour) == (2028, 7, 22, 4), when
    assert pay["observer"] and pay["observer"]["lat"] < -30, pay["observer"]


def test_a_page_built_for_a_date_centres_its_rail_there():
    """The end of it: the window the reader scrubs is centred on the instant
    they asked for, not on now."""
    import fb_space_sky
    t0 = fb_space_sky.when("YSSY", "20280722", "14:00")
    _times, clock = fb_space_sky._grid(t0)
    assert clock["now"] == int(t0.timestamp())
    # and the window still reaches a day either side of it
    assert clock["t0"] == clock["now"] - 24 * 3600
    assert clock["t0"] + (clock["n"] - 1) * clock["step"] == clock["now"] + 24 * 3600


# ---------------------------------------------------------------------------
# The clock.
#
# 10. THE PAGE IS LIVE, OR IT SAYS IT IS NOT. `T` used to be CK.now -- the
#     instant the page was BUILT -- and never moved again. Nothing was wrong
#     with the sky it drew; what was wrong is that it went on drawing it.
#     Leave the tab open through dinner and it still shows teatime, the
#     rail's "now" tick still sits under the build instant, and the button
#     labelled `now` puts you back an hour. The tab's one-hour freshness
#     window and its Refresh button exist entirely to paper over that:
#     rebuild ten megabytes because the clock in it does not tick.
#
#     It never needed rebuilding. The payload samples a day either side, the
#     page interpolates it, and every function that turns RA/Dec into a
#     horizon takes the instant as an argument. fb_live_sky.SkyClock is the
#     thing that advances the argument, and it ports without changing.
# ---------------------------------------------------------------------------
def test_a_page_built_now_opens_on_the_wall_clock(tmp_path, sky):
    """Rate 1, running, and showing this minute rather than the one it was
    baked in."""
    import time
    page = _emit_sky(tmp_path, sky)
    got = _ask_page(page, {})
    ck = got["clock"]
    assert ck["live"] is True
    assert ck["rate"] == 1 and ck["paused"] is False
    assert ck["offset"] is None
    assert abs(got["t"] - time.time()) < 120, got["t"]
    assert abs(ck["fromNow"]) < 5, ck


def test_a_page_opened_outside_its_own_window_does_not_pretend(eclipse_page):
    """The one honest limit. The tracks are sampled from CK.t0 for CK.n
    steps and trackAt CLAMPS outside that, so a live clock on a page opened
    from the output folder next week would pin to the end of the window and
    draw one frozen instant labelled with today's date -- the same lie as
    the frozen page, with more moving parts. It opens where it was built,
    stopped, and the rail says so."""
    got = _ask_page(eclipse_page, {})
    assert got["clock"]["live"] is False
    assert got["clock"]["paused"] is True
    # the 2027 eclipse, not this afternoon
    assert abs(got["t"] - TSE_T) < 60, got["t"]


def test_naming_an_instant_stops_the_clock(eclipse_page):
    """A caller who names a time is scrubbing to it and expects it to STAY
    there -- a test comparing against ephem, or the tab opening on a date.
    A clock left running walks away from the answer between one question
    and the next."""
    got = _ask_page(eclipse_page, {"t": TSE_T, "lat": 45.0, "lon": 12.0})
    assert got["t"] == TSE_T
    assert got["clock"]["paused"] is True
    assert got["clock"]["offset"] is None


def test_the_page_still_has_the_clock_these_rules_need():
    """The seams. A clock that quietly stops ticking looks exactly like the
    page that was there before it, which is why it is worth naming."""
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    for hook in ("var CLOCK = {", "resetToNow:", "secondsFromNow:",
                 "function tickOn(", "function inWindow(",
                 "visibilitychange"):
        assert hook in src, hook
    # the rail marks the REAL now, not the build instant
    assert "(nowSec() - CK.t0) / span" in src
    # `now` resets to the wall clock rather than to CK.now
    assert "CLOCK.resetToNow();" in src
    # and PLAY compresses the clock instead of animating the scrub position
    assert "CLOCK.setRate(on ? PLAY_RATE : 1)" in src
    assert "T += 600" not in src, "the old scrubber animation is still here"


def test_the_rates_are_the_qt_panels_own():
    """fb_live_sky picked these once, against what the sky actually does at
    each of them; a second set chosen here would drift from the panel the
    first time either was retuned."""
    import fb_live_sky
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    rates = re.search(r"var RATES = \[(.*?)\];", src, re.S).group(1)
    for _label, rate, _fps, _tol in fb_live_sky.RATES:
        assert str(int(rate)) in rates, rate


def test_the_harness_does_not_let_a_ticking_page_run_away():
    """gui_web/fb_headless.js had no setInterval, so one in a page resolved
    to node's real one and kept firing for the life of the process -- and a
    page whose interval REDRAWS grows the ops recorder without bound until
    v8 runs out of heap. Found the hard way, by doing it."""
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "fb_headless.js"),
               encoding="utf-8").read()
    assert "setInterval: setI" in src and "clearInterval: clearI" in src
    assert '"setInterval", "clearInterval",' in src


# ---------------------------------------------------------------------------
# The near-Earth asteroid, the station, and the parked birds.
#
# 11. THEY LAND ON DIFFERENT SIDES OF THE SPLIT, and which side is not a
#     matter of taste:
#
#       Apophis is a solar-system body. Geocentric RA/Dec on the same
#       twenty-minute grid as the planets, the same parallax subtraction,
#       astro's own two-body elements.
#
#       The ISS is a body too, but it crosses most of the sky between two of
#       those samples, so it carries a 60-second grid of its own. It is also
#       the body where the geocentric-plus-distance rule EARNS itself: at
#       1.066 Earth radii the parallax between two observers is most of the
#       sky, not the arcminutes it costs the Moon.
#
#       A geostationary satellite has no position to ship. Where it appears
#       is closed-form trigonometry on the observer's own latitude and
#       longitude with no ephemeris in it at all, so the payload carries
#       SUB-LONGITUDES and the page does the geometry. Baking az/el would
#       pin the one kind of object whose entire interest is that the answer
#       moves when you drag the pin.
# ---------------------------------------------------------------------------
def test_apophis_rides_the_planets_grid(sky):
    """A near-Earth asteroid is a solar-system body as far as this page is
    concerned, so it arrives the way the planets do and only its marker
    differs."""
    neo = sky["neo"]
    assert neo and neo["name"] == "Apophis"
    for k in ("ra", "dec", "er"):
        assert len(neo[k]) == sky["clock"]["n"], k
    assert "az" not in neo and "alt" not in neo          # Rule 2
    assert all(v > 0 for v in neo["er"])


def test_apophis_is_astros_own_rock():
    """One set of elements. Two would put the same asteroid in two places
    the first time either was refined against Horizons."""
    import astro
    import fb_space_sky
    seen = {}
    real = astro.make_apophis

    def spy():
        seen["called"] = True
        return real()

    import unittest.mock as mock
    with mock.patch.object(astro, "make_apophis", spy):
        pay = fb_space_sky.sky_payload()
    assert seen.get("called"), "the page grew its own elements"
    assert pay["neo"]["color"] == astro.APOPHIS_COLOR


def test_the_station_gets_a_grid_fine_enough_to_interpolate(sky):
    """Four degrees a MINUTE. Linear interpolation of an arc of angle t
    departs from it by about t^2/8, so a tenth of a degree allows about 6.8
    degrees of arc -- a little under two minutes at the ISS's rate."""
    iss = sky["iss"]
    if iss is None:
        pytest.skip("no ISS TLE (CelesTrak unreachable and the cache is cold)")
    assert iss["step"] <= 120, iss["step"]
    assert len(iss["ra"]) == iss["n"]
    # and it covers the same window the rest of the payload does
    ck = sky["clock"]
    assert iss["t0"] <= ck["t0"] + ck["step"]
    assert iss["t0"] + iss["step"] * (iss["n"] - 1) >= ck["t0"] + ck["step"] * (ck["n"] - 1) - iss["step"]


def test_the_station_is_shipped_in_low_earth_orbit(sky):
    """`er` is the GEOCENTRIC distance in Earth radii, and for the ISS that
    is a hair over one. Shipping it as anything else -- the range from the
    observer, say, which is what ephem hands you -- would be wrong by an
    Earth radius and put the station on the wrong side of the sky."""
    iss = sky["iss"]
    if iss is None:
        pytest.skip("no ISS TLE")
    assert 1.03 < min(iss["er"]) <= max(iss["er"]) < 1.10, (
        min(iss["er"]), max(iss["er"]))


def test_the_page_puts_the_station_where_ephem_does(tmp_path, sky):
    """THE TEST THIS WHOLE SHAPE EXISTS FOR. The payload ships the ISS
    geocentric and the page subtracts the observer's own position vector;
    at 1.066 Earth radii that correction is most of the sky rather than the
    arcminute it is for a planet. Four observers on four continents, against
    ephem's own topocentric answer."""
    import math
    import ephem
    import astro
    if sky["iss"] is None:
        pytest.skip("no ISS TLE")
    tle = astro.get_iss_tle()
    if not tle:
        pytest.skip("no ISS TLE")
    page = _emit_sky(tmp_path, sky)
    when = sky["clock"]["now"]
    for lat, lon in ((34.12, -84.85), (51.5, -0.12), (-33.9, 151.2)):
        got = _ask_page(page, {"t": when, "lat": lat, "lon": lon})
        mine = [b for b in got["bodies"] if b["kind"] == "sat"]
        if not mine:
            continue                       # below -2 deg: not drawn, not asked
        o = ephem.Observer()
        o.pressure = 0
        o.lat, o.lon = str(lat), str(lon)
        o.date = ephem.Date(datetime.fromtimestamp(when, timezone.utc)
                            .replace(tzinfo=None))
        sat = ephem.readtle(*tle)
        sat.compute(o)
        want_az = math.degrees(float(sat.az))
        want_alt = math.degrees(float(sat.alt))
        b = mine[0]
        sep = math.degrees(math.acos(max(-1, min(1,
            math.sin(math.radians(b["alt"])) * math.sin(math.radians(want_alt))
            + math.cos(math.radians(b["alt"])) * math.cos(math.radians(want_alt))
            * math.cos(math.radians(b["az"] - want_az))))))
        assert sep < 0.25, (lat, lon, b["az"], b["alt"], want_az, want_alt, sep)


def test_the_parked_birds_ship_a_longitude_and_never_a_look_angle(sky):
    """Rule 2, with teeth. Where a geostationary satellite appears is a fact
    about the observer, not about the sky."""
    gs = sky["geosats"]
    assert gs, "no geostationary birds travelled"
    for g in gs:
        assert set(g) == {"name", "lon", "color"}, g
        assert -180 <= g["lon"] <= 180


def test_the_page_aims_at_them_the_way_astro_does(tmp_path, sky):
    """astro.geostationary_look, moved rather than reimplemented -- and
    checked where it matters, which is that the answer CHANGES with the
    observer. From Georgia the whole GOES pair is up; from Reykjavik one of
    them is under the horizon, and saying so is the point."""
    import astro
    page = _emit_sky(tmp_path, sky)
    seen_up, seen_down = False, False
    for lat, lon in ((34.12, -84.85), (64.13, -21.9), (-33.9, 151.2)):
        got = _ask_page(page, {"lat": lat, "lon": lon})
        assert len(got["geosats"]) == len(sky["geosats"])
        for g in got["geosats"]:
            want_az, want_el = astro.geostationary_look(lat, lon, g["lon"])
            assert abs(g["el"] - want_el) < 1e-6, (lat, lon, g["name"])
            assert abs(((g["az"] - want_az + 180) % 360) - 180) < 1e-6, g["name"]
            if g["el"] > 0:
                seen_up = True
            else:
                seen_down = True
    assert seen_up and seen_down, (
        "no observer saw a bird set, so this asserts nothing about the pin")


def test_the_sky_still_has_the_furniture_these_rules_need():
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    for hook in ("function geoLook(", "function drawGeoBelt(",
                 "function drawStarlinkCone(", "function issCovers(",
                 'data-layer="sats"'):
        assert hook in src, hook
    # the ISS reads its own clock, not the payload's
    assert "b.t0 === undefined ? CK.t0 : b.t0" in src


# ---------------------------------------------------------------------------
# The ground, and where it actually is.
#
# 12. A FLAT HORIZON CANNOT ANSWER THE QUESTION PEOPLE BRING. "Where is the
#     Moon" is the almanac's question; "will it clear that ridge" is the one
#     somebody standing outside has, and from a valley floor the answer is
#     often no for hours after the almanac says moonrise. fb_horizon walks a
#     DEM outward and gives the elevation angle of the highest terrain along
#     each azimuth; everything that drew alt=0 draws that instead.
#
#     It is also the ONE layer here that answers for a single observer, and
#     the tests below are mostly about that: it is used near where it was
#     computed and the page goes honestly flat elsewhere.
# ---------------------------------------------------------------------------
def test_a_flat_world_gives_back_the_sea_horizon():
    """The curvature and refraction maths, isolated from any DEM.

    Stand 1.7 m above a perfectly flat sea and the horizon is not at zero --
    it dips by sqrt(2h/R), and R is the REFRACTED Earth, 7/6 of the real one.
    Feeding a constant DEM is how that comes out as a number rather than as
    an argument, and it is the half of this that has no data in it to be
    wrong about."""
    import math
    import numpy as np
    import fb_horizon
    import fb_topo
    import unittest.mock as mock

    import fb_terrain
    flat = np.zeros((200, 200), dtype="float32")
    # fb_terrain is tried first now, so it has to be out of the way for this
    # to be a test of the COARSE path's arithmetic rather than of the network
    with mock.patch.object(fb_terrain, "get_grid", lambda *a, **k: None), \
            mock.patch.object(fb_topo, "get_dem", lambda ext: flat):
        prof = fb_horizon.skyline(0.0, 0.0)
    assert prof is not None
    alt = prof["alt"]
    assert len(alt) == 360
    want = -math.degrees(math.sqrt(2 * fb_horizon.EYE_M / fb_horizon.R_EFF_M))
    for a in alt:
        assert abs(a - want) < 0.002, (a, want)
    # and it is genuinely below zero -- a horizon at 0 would mean an observer
    # with no height, which nobody has
    assert want < -0.03


def test_the_sea_horizon_is_the_surface_and_not_the_seabed():
    """Bathymetry is the depth UNDER what you are looking at.

    The tiles report the sea floor, and reading the profile straight off it
    puts the horizon on the bottom of the ocean: forty metres of water
    subtends about twice the angle its own surface does, so an open-water
    skyline came out at twice its true dip. Deep water and shallow water
    have the SAME horizon, which is the whole content of the fix and what
    this pins."""
    import math
    import numpy as np
    import unittest.mock as mock
    import fb_horizon
    import fb_terrain
    import fb_topo

    want = -math.degrees(math.sqrt(2 * fb_horizon.EYE_M / fb_horizon.R_EFF_M))
    seen = []
    for depth in (-2.0, -40.0, -4000.0):
        dem = np.full((200, 200), depth, dtype="float32")
        with mock.patch.object(fb_terrain, "get_grid", lambda *a, **k: None), \
                mock.patch.object(fb_topo, "get_dem", lambda ext: dem):
            prof = fb_horizon.skyline(0.0, 0.0)
        assert prof is not None
        seen.append(max(prof["alt"]))
        for a in prof["alt"]:
            assert abs(a - want) < 0.002, (depth, a, want)
        # the observer is standing ON it, not four kilometres down
        assert prof["obs_m"] == 0.0 or prof["obs_m"] <= 0.0
    # and the three depths agree with each other, not merely with the formula
    assert max(seen) - min(seen) < 1e-9, seen


def test_a_trench_in_the_seabed_does_not_hide_the_sea_behind_it():
    """The viewshed runs on the surface, which over water is sea level.

    Run it on the sea FLOOR instead and a two-metre dip in the bathymetry
    occludes everything beyond it. That is not a theoretical worry: at Ocean
    Beach it broke the Pacific into alternating bearings of
    water-at-your-feet and water-two-kilometres-out, drawn as a comb of
    black wedges through the surf, because the seabed there wanders by a
    metre or two every quarter kilometre."""
    import numpy as np
    import unittest.mock as mock
    import fb_horizon
    import fb_terrain
    import fb_topo

    dem = np.full((200, 200), -5.0, dtype="float32")
    dem[::3, :] = -60.0                      # trenches, in bands of latitude
    dem[:, ::4] = -120.0                     # and of longitude
    with mock.patch.object(fb_terrain, "get_grid", lambda *a, **k: None), \
            mock.patch.object(fb_topo, "get_dem", lambda ext: dem):
        prof = fb_horizon.skyline(0.0, 0.0)
    assert prof is not None
    # every bearing is open water reaching the observer, and none of the
    # trenches breaks the run
    assert all(v is not None for v in prof["sea"])
    assert all(v <= -80 for v in prof["sea"]), sorted(set(prof["sea"]))[-3:]


def test_a_ridge_between_you_and_the_water_hides_what_is_behind_it():
    """The other half of the same rule, and the bug it was written for.

    Half Moon Bay airport sits at 13 m with the Pacific a kilometre west and
    42 m of coastal canopy in between. Bounding the fill by the highest
    terrain on the bearing -- rather than by what is visible -- painted the
    ocean ABOVE the treeline, at +3.2 degrees, where the sea is at -0.8. You
    cannot see water through a hill.

    What the wall does is pull the water's FAR edge back off the horizon to
    the foot of the wall, which is the number this watches: with an open
    view the sea runs out to its own dip, and behind a wall it stops short,
    further short the nearer the wall stands."""
    import math
    import numpy as np
    import unittest.mock as mock
    import fb_horizon
    import fb_terrain
    import fb_topo

    def run(dem):
        with mock.patch.object(fb_terrain, "get_grid", lambda *a, **k: None), \
                mock.patch.object(fb_topo, "get_dem", lambda ext: dem):
            prof = fb_horizon.skyline(0.0, 0.0)
        assert prof is not None
        return prof

    # a low spit of land in an ocean, with the observer standing on it
    base = np.full((800, 800), -30.0, dtype="float32")
    base[399:402, :] = 2.0
    dip = -math.degrees(math.sqrt(2 * (2.0 + fb_horizon.EYE_M)
                                 / fb_horizon.R_EFF_M))

    open_view = run(base)
    # with nothing in the way the water runs all the way out to its own
    # horizon, north and south alike
    assert abs(open_view["sea_far"][0] - dip) < 0.005, open_view["sea_far"][0]
    assert abs(open_view["sea_far"][180] - dip) < 0.005
    assert abs(open_view["alt"][0] - dip) < 0.005

    # a wall due north, twice -- further out, then nearer
    far_wall = base.copy()
    far_wall[380:395, :] = 90.0          # about 2 km out
    near_wall = base.copy()
    near_wall[380:398, :] = 90.0         # about 800 m out
    a, b = run(far_wall), run(near_wall)

    for prof in (a, b):
        # the wall is the skyline now, and the water stops well short of the
        # horizon it would otherwise reach
        assert prof["alt"][0] > 1.0, prof["alt"][0]
        assert prof["sea_far"][0] < dip - 0.03, prof["sea_far"][0]
        # it is never drawn above the thing hiding it
        assert prof["sea_far"][0] < 0 < prof["alt"][0]
        # and due south, where there is no wall, nothing has changed
        assert abs(prof["sea_far"][180] - dip) < 0.005
        assert prof["sea"][180] == open_view["sea"][180]
    # the nearer wall hides more of it
    assert b["sea_far"][0] < a["sea_far"][0], (a["sea_far"][0], b["sea_far"][0])


def test_refraction_lifts_the_horizon_rather_than_being_decorative():
    """7/6 is not a rounding. Without it the dip is 8% deeper, which over a
    hundred kilometres of range is 0.4 degrees of terrain -- most of the
    Moon."""
    import math
    import fb_horizon
    geo = math.degrees(math.sqrt(2 * fb_horizon.EYE_M / fb_horizon.R_EARTH_M))
    ref = math.degrees(math.sqrt(2 * fb_horizon.EYE_M / fb_horizon.R_EFF_M))
    assert ref < geo
    assert 1.07 < geo / ref < 1.09


def test_a_dem_that_will_not_come_is_a_flat_horizon_and_not_a_crash():
    """Same rule the aurora and the solar wind follow: a missing feed leaves
    the layer out. The page draws the flat ground it always did."""
    import fb_horizon
    import fb_terrain
    import fb_topo
    import unittest.mock as mock
    with mock.patch.object(fb_terrain, "get_grid", lambda *a, **k: None):
        with mock.patch.object(fb_topo, "get_dem", lambda ext: None):
            assert fb_horizon.skyline(39.74, -104.99) is None
        with mock.patch.object(fb_topo, "get_dem",
                               mock.Mock(side_effect=OSError("NCEI is down"))):
            assert fb_horizon.skyline(39.74, -104.99) is None


@pytest.mark.parametrize("lat,lon,high_az,low_az", [
    # Denver: the Front Range is west, the plains are east
    (39.7392, -104.9903, 270, 90),
])
def test_the_skyline_knows_which_way_the_mountains_are(lat, lon, high_az, low_az):
    """The end of it. A profile that did not know this would still be 360
    plausible numbers."""
    import fb_horizon
    prof = fb_horizon.skyline(lat, lon)
    if prof is None:
        pytest.skip("the DEM did not come (NCEI unreachable)")
    alt = prof["alt"]
    assert len(alt) == 360
    # SECTORS, not single azimuths. On a 117 m grid the profile has real
    # structure degree to degree, so one bearing can land between two peaks
    # and read lower than the plains -- which says nothing about where the
    # mountains are. A sixty-degree window either side does.
    def sector(c):
        return max(alt[(c + d) % 360] for d in range(-30, 31))
    assert sector(high_az) > sector(low_az) + 0.5, (sector(high_az),
                                                    sector(low_az))
    # Denver stands at about 1600 m, and the DEM should say so
    assert 1500 < prof["obs_m"] < 1700, prof["obs_m"]
    # nothing on Earth subtends more than a few degrees from 150 km away
    assert -2.0 < min(alt) and max(alt) < 25.0, (min(alt), max(alt))


@pytest.fixture(scope="module")
def sky_located():
    """A payload built FOR somewhere, which is the only way a terrain horizon
    can exist -- the plain `sky` fixture names no location, so it has no
    observer and nothing to take a skyline from. Denver, because the answer
    is checkable by anyone who has stood in it."""
    import fb_space_sky
    return fb_space_sky.sky_payload(location="39.7392/-104.9903")


def test_the_payload_carries_the_skyline_for_where_it_opens(sky_located):
    """Baked for the opening location, because there is no version of a
    terrain horizon that answers for everybody."""
    h = sky_located["horizon"]
    if h is None:
        pytest.skip("the DEM did not come (NCEI unreachable)")
    assert len(h["az"]) == len(h["alt"]) == 360
    # whichever grid it used, it has to SAY which -- they are not the same
    # claim, and the fallback's error is ten times the fine grid's
    assert ("Terrarium" in h["source"]) or ("ETOPO" in h["source"]), h["source"]
    obs = sky_located["observer"]
    assert obs and abs(h["lat"] - obs["lat"]) < 0.01
    assert abs(h["lon"] - obs["lon"]) < 0.01
    # Denver: the Front Range is west and the plains are east, and the
    # payload has to have carried that rather than 360 plausible numbers.
    # Compared over sectors -- see the skyline test for why one bearing is
    # not enough on a grid this fine.
    def sector(c):
        return max(h["alt"][(c + d) % 360] for d in range(-30, 31))
    assert sector(270) > sector(90) + 0.5, (sector(270), sector(90))


def test_the_page_draws_the_ridge_and_forgets_it_when_the_pin_moves(tmp_path,
                                                                   sky_located):
    """The rule that keeps this honest. Near where it was computed the ground
    is the terrain; a thousand kilometres away it is flat again, because
    drawing Denver's mountains over Kansas would be worse than drawing
    nothing."""
    if sky_located["horizon"] is None:
        pytest.skip("the DEM did not come (NCEI unreachable)")
    page = _emit_sky(tmp_path, sky_located)
    home = sky_located["horizon"]
    near = _ask_page(page, {"lat": home["lat"], "lon": home["lon"]})
    far = _ask_page(page, {"lat": home["lat"], "lon": home["lon"] + 30})
    assert near["ground"]["have"] is True
    assert far["ground"]["have"] is False
    assert all(abs(g) < 1e-9 for g in far["ground"]["at"]), far["ground"]["at"]
    # and near home the page reproduces the profile it was given
    for az, want in ((0, home["alt"][0]), (90, home["alt"][90]),
                     (180, home["alt"][180]), (270, home["alt"][270])):
        assert abs(near["ground"]["at"][az // 90] - want) < 1e-6, az


# ---------------------------------------------------------------------------
# 13. WATER, AND THE LIGHT ON IT. An ICAO on the coast drew the same dark
#     wedge under the horizon as one in Kansas. These are mostly about the
#     two ways that went wrong once it did not: a fill built as one ring
#     around the whole compass, and a fill bounded by terrain instead of by
#     what is visible.
# ---------------------------------------------------------------------------
def test_the_shoreline_is_not_snapped_to_the_march_step():
    """The near edge is the steepest thing on this page.

    At eye height the angle to the water goes as one over the distance, so
    rounding the shoreline to the nearest sample is not a small error in the
    picture even when it is a small one on the ground: at Ocean Beach the
    whole seventy degrees of a sunset frame took three values -- 120, 160
    and 200 m -- and the shore drew as a staircase with twenty-degree
    treads. The crossing sits BETWEEN two samples and the two elevations say
    where.

    A plane sloping into the sea is the shape that checks it: the distance
    from a point inland to a straight coast goes as one over the cosine of
    the bearing off the perpendicular, which is smooth, symmetric, and
    nothing like a step."""
    import numpy as np
    import unittest.mock as mock
    import fb_horizon
    import fb_terrain
    import fb_topo

    row = np.arange(400)[:, None] * np.ones(400)[None, :]
    dem = ((200.0 - row) * 20.0).astype("float32")   # zero half a row south
    with mock.patch.object(fb_terrain, "get_grid", lambda *a, **k: None), \
            mock.patch.object(fb_topo, "get_dem", lambda ext: dem):
        prof = fb_horizon.skyline(0.0, 0.0)
    assert prof is not None
    sea = prof["sea"]
    sector = [sea[a] for a in range(150, 211)]
    assert all(v is not None for v in sector)
    # deepest looking straight out to sea, shallower to either side, and
    # symmetric about the perpendicular
    assert sea[180] == min(sector)
    assert abs(sea[170] - sea[190]) < 1e-6, (sea[170], sea[190])
    for a in range(180, 210):
        assert sea[a] <= sea[a + 1] + 1e-9, (a, sea[a], sea[a + 1])
    # and it is a CURVE. Snapped to the march it would take about three
    # values across this sector; interpolated it takes one per bearing,
    # halved only by the symmetry.
    assert len(set(round(v, 4) for v in sector)) >= 25, sorted(set(sector))


def test_a_mountain_observer_gets_the_sea_horizon_the_march_cannot_reach():
    """The profile stops at 150 km, and from anything high that is short of
    the horizon.

    From Mauna Kea the sea horizon is 250 km away, so the outermost sample
    was still falling when the march ran out and got read as the skyline --
    195 of 360 bearings came out 0.255 degrees too low, half the width of
    the Moon, on the view somebody climbed a mountain for. Over water there
    is nothing to fetch: the horizon from height h is -sqrt(2h/R), so a ray
    that runs off the edge still over sea simply gets it.

    NOT over land, which is the other half. The plains east of Pikes Peak
    sit 1500 m up and their horizon is HIGHER than the sea's would be from
    the same summit; flooring those would invent a skyline rather than
    finish one."""
    import math
    import numpy as np
    import fb_horizon

    def dip(prof):
        eye = max(prof["obs_m"], 0) + fb_horizon.EYE_M
        return -math.degrees(math.sqrt(2 * eye / fb_horizon.R_EFF_M))

    sea = fb_horizon.skyline(19.8207, -155.4681)          # Mauna Kea
    if sea is None:
        pytest.skip("the DEM did not come")
    alt = np.array(sea["alt"])
    assert 4000 < sea["obs_m"] < 4300, sea["obs_m"]
    # nothing below the sea horizon, and a good share of the compass ON it
    assert (alt < dip(sea) - 0.002).sum() == 0, alt.min()
    assert (np.abs(alt - dip(sea)) < 0.002).sum() > 100, "no bearing reached it"

    # the land case is left alone: its own horizon is the higher one
    land = fb_horizon.skyline(38.8409, -105.0423)         # Pikes Peak
    la = np.array(land["alt"])
    assert la.min() > dip(land) + 0.1, (la.min(), dip(land))

    # and the bands still nest, with the last one still being the skyline --
    # the floor has to lift those with it or the page paints them apart
    for prof in (sea, land):
        b = np.array(prof["ridges"])
        assert np.abs(b[-1] - np.array(prof["alt"])).max() < 1e-9
        for i in range(len(b) - 1):
            assert (b[i] <= b[i + 1] + 1e-9).all(), i


def test_named_water_travels_as_a_bearing_because_it_cannot_be_seen():
    """Asked to draw the rivers and coastlines on the ground, and they are
    not there to draw.

    From an eye 1.7 m up the geometric horizon is five kilometres. Of the
    river, lake and coast vertices within range of Cartersville, none at all
    clears the terrain in front of it; Key West manages a couple per cent
    and Hilo a few, all of it shoreline a kilometre or two out -- where the
    water layer already draws a better shoreline off the DEM than Natural
    Earth's kilometre-accurate coast could. So what travels is a direction
    and a range, which is what can be said honestly and is the question
    somebody looking at a ridge actually has."""
    import fb_horizon
    prof = fb_horizon.skyline(34.1232, -84.8498)          # Cartersville, GA
    if prof is None:
        pytest.skip("the DEM did not come")
    marks = {m["name"]: m for m in prof["landmarks"]}
    assert "Chattahoochee" in marks, sorted(marks)
    ch = marks["Chattahoochee"]
    assert 35 < ch["km"] < 55 and 110 < ch["az"] < 135, ch
    assert ch["kind"] == "river"
    # nearest first, so a close river keeps its label
    kms = [m["km"] for m in prof["landmarks"]]
    assert kms == sorted(kms), kms
    # and essentially none of it is in view, which is the finding
    seen = sum(1 for m in prof["landmarks"] if m["visible"])
    assert seen <= 1, [m["name"] for m in prof["landmarks"] if m["visible"]]

    # a lake high in the Rockies IS in view from Denver, though -- 100 km
    # off and 900 m above the observer, which is exactly the case the
    # viewshed exists to get right rather than to rule out
    den = fb_horizon.skyline(39.8617, -104.6731)
    high = [m for m in den["landmarks"] if m["visible"]]
    assert high, [m["name"] for m in den["landmarks"]]


def _when_sun_is(sky, lat, lon, deg):
    """The instant in the payload's own window when the Sun is `deg` up and
    sinking. Hardcoding a timestamp would pin the test to the day it was
    written; the payload is rebuilt every morning."""
    import ephem
    import math
    ck = sky["clock"]
    o = ephem.Observer()
    o.pressure = 0                      # geometric, as the page is
    o.lat, o.lon = str(lat), str(lon)
    sun = ephem.Sun()
    best, gap = None, 1e9
    # the last SAMPLE is t0 + (n-1)*step; an instant past it would be clamped
    for i in range(0, int((ck["n"] - 1) * ck["step"]) + 1, 120):
        t = ck["t0"] + i
        o.date = ephem.Date(datetime.fromtimestamp(t, timezone.utc)
                            .replace(tzinfo=None))
        sun.compute(o)
        a = math.degrees(float(sun.alt))
        if abs(a - deg) < gap:
            best, gap = t, abs(a - deg)
    assert gap < 0.2, (deg, gap)
    return best


def test_the_earths_shadow_edge_is_a_penumbra_measured_in_degrees(tmp_path, sky):
    """The other reported artefact, and the unit it was wrong in.

    The Sun is half a degree wide and the air scatters what gets past it,
    so the top of the Earth's shadow is a penumbra a couple of degrees
    deep, not a line. That was written as a FRACTION of the belt -- and the
    belt grows as the Sun sinks, so the fraction made the edge sharpest at
    the hour the shadow is shortest and most visible. Three degrees down it
    put a fifty level step into eight pixels: a hard band ruled across the
    sky above the horizon, which is what got reported.

    The width is a width in the sky, so it is asserted in degrees. Its
    FRACTION of the band has to change between these two frames, or it is
    the old bug written a second time."""
    import math

    def penumbra(deg):
        t = _when_sun_is(sky, 33.64, -84.43, deg)
        page = _emit_sky(tmp_path / ("s%d" % abs(round(deg * 10))),
                         _with_horizon(sky, 33.64, -84.43,
                                       [None] * 360, [None] * 360))
        # away from the Sun, where the shadow's edge is legible at all
        import ephem
        o = ephem.Observer()
        o.pressure = 0
        o.lat, o.lon = "33.64", "-84.43"
        o.date = ephem.Date(datetime.fromtimestamp(t, timezone.utc)
                            .replace(tzinfo=None))
        sun = ephem.Sun()
        sun.compute(o)
        anti = (math.degrees(float(sun.az)) + 180) % 360
        ops = _sky_ops(page, {"t": t, "lat": 33.64, "lon": -84.43,
                              "az": anti, "alt": 6, "fov": 60,
                              "mode": "horizon"})
        band = -math.degrees(float(sun.alt)) + 3.5          # top + BELT_DEG
        for op in ops:
            if op["op"] != "fill" or isinstance(op["fill"], str):
                continue
            st = op["fill"]["stops"]
            if len(st) < 5 or "38,48,82" not in str(st[0][1]):
                continue
            # from the last of the blue to the first of the pink: the ramp
            wide = float(st[3][0]) - float(st[1][0])
            return wide, wide * band
        raise AssertionError("no shadow gradient at a Sun of %.1f" % deg)

    shallow_f, shallow_deg = penumbra(-2.0)
    deep_f, deep_deg = penumbra(-6.5)
    assert abs(shallow_deg - 2.0) < 0.25, shallow_deg
    assert abs(deep_deg - 2.0) < 0.25, deep_deg
    # and the same width really is a different slice of the two bands
    assert shallow_f > deep_f * 1.4, (shallow_f, deep_f)


def test_a_city_lights_the_ground_it_stands_on(tmp_path, sky_at):
    """The reported seam, and why it was there.

    A city's glow was laid on the SKY and nowhere else. So at night the air
    over Atlanta went warm brown while the ground under it stayed the black
    it would be in open country, and the two met in a hard dark line along
    the horizon -- the city lighting everything except the thing it stands
    on. Three surfaces take the wash now: the ground's own ambient, the
    airlight the far ranks fade into, and the skyline outline, which used
    to be a fixed pale green chosen for a daylight frame and at night was
    the brightest thing in the picture."""
    sky = sky_at(SKY_SEP12)                  # holds 1789102800

    def frame(towns):
        pay = _with_horizon(sky, 33.64, -84.43, [None] * 360, [None] * 360,
                            alt=[0.6] * 360)
        pay["horizon"]["towns"] = towns
        page = _emit_sky(tmp_path / ("t%d" % len(towns)), pay)
        return _sky_ops(page, {"t": 1789102800, "lat": 33.64, "lon": -84.43,
                               "az": 155, "alt": 9, "fov": 100,
                               "mode": "horizon"})

    def luma(h):
        v = int(str(h).lstrip("#"), 16)
        return (0.299 * ((v >> 16) & 255) + 0.587 * ((v >> 8) & 255)
                + 0.114 * (v & 255))

    def ground(ops):
        """(far rank, near ground, the skyline pen) as lumas."""
        line = _skyline(ops)
        ranks = [o for o in ops[:line] if o["op"] == "fill"
                 and not isinstance(o["fill"], str) and o["fill"]["stops"]][-2:]
        assert len(ranks) == 2, len(ranks)
        pen = ops[line]["stroke"]
        rgb = [int(v) for v in pen[pen.index("(") + 1:pen.rindex(",")].split(",")]
        return (luma(ranks[0]["fill"]["stops"][0][1]),
                luma(ranks[1]["fill"]["stops"][0][1]),
                0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2])

    dark = ground(frame([]))
    city = ground(frame([{"name": "Atlanta", "pop": 4.5e6, "km": 6.0,
                          "az": 155.0, "visible": False}]))
    # the air the far ridges fade into is the air that is really there
    assert city[0] > dark[0] + 25, (dark, city)
    # and the ground itself is lit, not just the sky over it
    assert city[1] > dark[1] + 10, (dark, city)
    # the skyline pen follows the hour instead of being quoted at it, and
    # it cannot be the brightest thing in a night frame any more
    assert city[2] > dark[2] + 15, (dark, city)
    assert dark[2] < 90, dark


def test_a_town_is_a_dome_of_light_and_not_a_row_of_lamps(tmp_path, sky_at):
    """The one layer here that answers an observing question directly:
    which way is it worth looking.

    And the answer is not what a map would give. From an eye 1.7 m up the
    geometric horizon is five kilometres off, so a town at fifty is below
    it and not one of its lamps is in view -- the profile says exactly that
    about every town around Cartersville, and the profile is right. What
    clears the ridge is the scattered light HIGH above the place, which is
    why a city forty kilometres away ruins a horizon you cannot see a
    single light of. So the glow is drawn and the markers almost never
    are."""
    import fb_horizon
    prof = fb_horizon.skyline(34.1232, -84.8498)          # Cartersville, GA
    if prof is None:
        pytest.skip("the DEM did not come")
    towns = {t["name"]: t for t in prof["towns"]}
    assert "Atlanta" in towns, sorted(towns)
    atl = towns["Atlanta"]
    assert 45 < atl["km"] < 60, atl
    assert 120 < atl["az"] < 136, atl
    assert atl["pop"] > 1e6
    # fifty kilometres of Georgia is well over the horizon from head height
    assert atl["visible"] is False

    pay = dict(sky_at(SKY_SEP12))             # holds 1789102800 and + 9 h
    pay["observer"] = {"lat": 34.1232, "lon": -84.8498, "label": "KVPC"}
    pay["horizon"] = prof
    page = _emit_sky(tmp_path, pay)

    def domes(t, az):
        """(how many, how bright the brightest) in one frame."""
        ops = _sky_ops(page, {"t": t, "lat": 34.1232, "lon": -84.8498,
                              "az": az, "alt": 6, "fov": 100,
                              "mode": "horizon"})
        a = []
        for o in ops:
            if o["op"] != "fill" or isinstance(o["fill"], str):
                continue
            c = str(o["fill"]["stops"][0][1]) if o["fill"]["stops"] else ""
            if "255,186,116" in c:
                a.append(float(c.rsplit(",", 1)[1].rstrip(")")))
        return len(a), (max(a) if a else 0.0)

    # One in the morning local, looking at Atlanta and then away from it.
    # There are towns BOTH ways -- Gadsden, Dalton and Chattanooga sit to
    # the west and north -- so the test is not that the far side is empty.
    # It is that four and a half million people fifty kilometres off beat
    # all of them, which is the thing an observer is choosing a direction
    # on.
    n_to, a_to = domes(1789102800, 128)
    n_away, a_away = domes(1789102800, 308)
    assert n_to >= 1 and n_away >= 1, (n_to, n_away)
    assert a_to > a_away * 1.5, (a_to, a_away)
    # and nothing in daylight, when there is nothing to see
    assert domes(1789102800 + 9 * 3600, 128)[0] == 0


def test_a_body_out_of_frame_is_still_on_the_sky(tmp_path, sky_at):
    """Reported as losing the Moon while panning.

    A body BELOW the horizon went into the pick list and one merely outside
    the frustum did not, so the card answered "Not on the sky just now" for
    a Moon eighty degrees up -- while the same panel listed it under UP NOW
    in the same breath. Panning away from something is not the same as it
    setting, and the card has to be able to tell the reader which.

    The stale half matters as much: `shown` and the remembered screen point
    were set when a body was drawn and never cleared when it left, so a
    body that had scrolled out of frame kept a click target and a selection
    ring at wherever it used to be."""
    page = _emit_sky(tmp_path, sky_at(SKY_SEP12))     # holds 1789182960

    def moon(az, alt):
        st = _ask_page(page, {"t": 1789182960, "lat": 33.6367, "lon": -84.4279,
                              "az": az, "alt": alt, "fov": 60,
                              "mode": "horizon"})
        return st

    # aimed at the Moon, and then a half turn away from it
    at = _ask_page(page, {"t": 1789182960, "lat": 33.6367, "lon": -84.4279,
                          "at": "moon", "fov": 60, "mode": "horizon"})
    m = at.get("moon") or {}
    assert m, at
    # whatever the camera is doing, the observer's own facts do not change
    away = _ask_page(page, {"t": 1789182960, "lat": 33.6367, "lon": -84.4279,
                            "az": (m["az"] + 180) % 360, "alt": 5, "fov": 60,
                            "mode": "horizon"})
    a2 = away.get("moon") or {}
    assert a2, away
    assert abs(a2["alt"] - m["alt"]) < 1e-6, (m["alt"], a2["alt"])
    assert abs(a2["az"] - m["az"]) < 1e-6, (m["az"], a2["az"])

    # and the page says so in its source: everything goes in the list, only
    # the drawing is skipped, and the screen point is cleared each frame
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    assert "b.shown = 0; b._px = null;\n    PICKS.push(b);" in src
    assert "if (b.alt < -2) continue;" in src


def test_a_city_washes_the_whole_sky_and_takes_the_stars_with_it(tmp_path,
                                                                sky_at):
    """A dome on the horizon is the whole story only while the town is far
    off. Stand in one -- which is what an airport inside a city means -- and
    the scattered light fills the entire hemisphere. That is why the zenith
    over Atlanta is grey, and why a handful of stars is all of it.

    The second half is the one that matters: a washed sky is not a brighter
    backdrop with the same field on it. Light pollution does not dim a star,
    it raises the ground the star has to stand out from, so the faint end
    simply goes. Two magnitudes at KATL is most of the catalogue."""
    import fb_horizon

    def page_at(lat, lon):
        prof = fb_horizon.skyline(lat, lon)
        if prof is None:
            pytest.skip("the DEM did not come")
        pay = dict(sky_at(SKY_SEP12))          # holds 1789182960
        pay["observer"] = {"lat": lat, "lon": lon, "label": "x"}
        pay["horizon"] = prof
        return _emit_sky(tmp_path / ("%.3f_%.3f" % (lat, lon)), pay)

    def frame(page, lat, lon):
        ops = _sky_ops(page, {"t": 1789182960, "lat": lat, "lon": lon,
                              "az": 354, "alt": 20, "fov": 120,
                              "mode": "horizon"}, width=1580, height=830)
        wash = 0.0
        for o in ops:
            if (o["op"] != "fillRect" or isinstance(o["fill"], str)
                    or not o["fill"]["stops"]):
                continue
            c = str(o["fill"]["stops"][0][1])
            if "255,186,126" in c:
                # the FIRST stop is the top of the frame -- 62 degrees up
                # here -- which is exactly the evidence wanted: the sky is
                # lit well away from the horizon, not just banded along it
                wash = max(wash, float(c.rsplit(",", 1)[1].rstrip(")")))
        # the field draws its faint stars as rects, one per star
        specks = sum(1 for o in ops if o["op"] == "rect")
        return wash, specks

    city = frame(page_at(33.6367, -84.4279), 33.6367, -84.4279)   # KATL
    dark = frame(page_at(39.2195, -106.3164), 39.2195, -106.3164)  # KLXV

    # high sky, 62 degrees up: lit over a city, near enough black over a
    # dark site, and an order of magnitude between them
    assert city[0] > 0.08, city
    assert dark[0] < 0.02, dark
    assert city[0] > dark[0] * 4, (city[0], dark[0])

    # and most of the field is gone with it
    # (these are the faint stars in THIS frame, not in the whole sky)
    assert dark[1] > 800, dark
    assert city[1] < dark[1] * 0.45, (city[1], dark[1])


def test_a_light_dome_keeps_its_size_as_you_pan_past_it(tmp_path, sky_at):
    """Reported from the page: the glow changed as the camera swung round.

    A gnomonic projection goes on answering long past the edge of the frame
    -- project() only gives up near 88 degrees off axis -- and its scale
    runs away as it goes. Sizing a dome by projecting a point its full
    angular width away therefore worked at the middle of the picture and
    nowhere else: measured at Atlanta from KATL, the same dome came out 162
    pixels across with the town near the centre and 10918 with it behind
    the camera, which is what floods a fifteen-hundred pixel frame.

    Inside the picture the growth is real and must survive -- at 56 degrees
    off axis gnomonic genuinely stretches by 2.6 -- so the test is not that
    the size is constant. It is that the size stays in the frame's own
    league, and that a dome whose centre is off the picture is not drawn."""
    import math
    import fb_horizon
    prof = fb_horizon.skyline(33.6367, -84.4279)          # KATL
    if prof is None:
        pytest.skip("the DEM did not come")
    assert any(t["name"] == "Atlanta" for t in prof["towns"]), prof["towns"]
    pay = dict(sky_at(SKY_SEP12))             # holds 1789182960
    pay["observer"] = {"lat": 33.6367, "lon": -84.4279, "label": "KATL"}
    pay["horizon"] = prof
    page = _emit_sky(tmp_path, pay)

    W = 1580
    big = []
    for az in (354, 340, 330, 315, 300, 285, 60, 90, 180):
        ops = _sky_ops(page, {"t": 1789182960, "lat": 33.6367, "lon": -84.4279,
                              "az": az, "alt": 20, "fov": 120,
                              "mode": "horizon"}, width=W, height=830)
        for i, o in enumerate(ops):
            if (o["op"] != "fill" or isinstance(o["fill"], str)
                    or not o["fill"]["stops"]):
                continue
            if "255,186,116" not in str(o["fill"]["stops"][0][1]):
                continue
            tr = None
            for j in range(i, -1, -1):
                if ops[j]["op"] == "transform":
                    tr = ops[j]["args"]
                    break
            assert tr is not None, "a dome drawn with no basis set"
            big.append(max(math.hypot(tr[0], tr[1]), math.hypot(tr[2], tr[3])))

    assert big, "no light domes drawn at all"
    # nothing wider than the frame it is drawn in. Before the cull the worst
    # was seven times that.
    assert max(big) < W, max(big)


def test_the_sky_changes_colour_smoothly_through_a_sunset(tmp_path, sky_at):
    """astro's palette is six rungs, one per twilight band, and reading it
    as a lookup made the whole sky change in a single step as the Sun
    crossed each edge: a quarter of a degree took the horizon 148 colour
    levels at +6, day-blue to sunset-orange between one frame of the time
    rail and the next. Scrub through an evening and the sky snapped five
    times.

    The rungs are anchor points now. Every palette still appears exactly at
    the altitude it describes -- that half matters as much, because they
    are astro's colours and the poster draws them -- and what is gone is
    the cliff at the join."""
    page = _emit_sky(tmp_path, sky_at(SKY_SEP12))   # holds 1789254200..1789259000

    def rgb(h):
        v = int(str(h).lstrip("#"), 16)
        return ((v >> 16) & 255, (v >> 8) & 255, v & 255)

    # KATL's sunset, from an hour up to well past it, about a degree apart
    seen = []
    for t in range(1789254200, 1789259400, 400):
        st = _ask_page(page, {"t": t, "lat": 33.6367, "lon": -84.4279,
                              "mode": "horizon"})
        lad = (st.get("sky") or {}).get("ladder")
        assert lad, st.get("sky")
        seen.append(rgb(lad[1]))

    steps = [max(abs(a - b) for a, b in zip(p, q))
             for p, q in zip(seen, seen[1:])]
    assert len(steps) > 8, len(steps)
    # a degree and a bit of Sun per step. The lookup put 148 levels into a
    # QUARTER of a degree at the day/sunset join.
    assert max(steps) < 45, (max(steps), seen)
    # and it really did travel -- a test that passes because nothing moved
    # would be worthless
    assert max(abs(a - b) for a, b in zip(seen[0], seen[-1])) > 60, seen


def test_a_light_dome_fades_in_rather_than_appearing(tmp_path, sky_at):
    """Culling outright stopped the blow-up but bought a pop.

    Panning from WNW toward NW at KATL, Atlanta's dome sits 69 degrees off
    axis at one end and 43 at the other, and the hard cut at the frame's
    half-diagonal put it from absent to full between two frames: a
    one-degree step of 0.288 in the glow's own alpha. A blob is a soft
    thing and can leave a picture the way it looks -- gradually."""
    import fb_horizon
    prof = fb_horizon.skyline(33.6367, -84.4279)
    if prof is None:
        pytest.skip("the DEM did not come")
    pay = dict(sky_at(SKY_SEP30))             # holds 1790756040
    pay["observer"] = {"lat": 33.6367, "lon": -84.4279, "label": "KATL"}
    pay["horizon"] = prof
    page = _emit_sky(tmp_path, pay)

    peaks = []
    for az in range(288, 322, 2):
        ops = _sky_ops(page, {"t": 1790756040, "lat": 33.6367, "lon": -84.4279,
                              "az": az, "alt": 20, "fov": 120,
                              "mode": "horizon"}, width=1580, height=830)
        pk = 0.0
        for o in ops:
            if (o["op"] != "fill" or isinstance(o["fill"], str)
                    or not o["fill"]["stops"]):
                continue
            c = str(o["fill"]["stops"][0][1])
            if "255,186,116" in c:
                pk = max(pk, float(c.split(",")[3].rstrip(")")))
        peaks.append(pk)

    assert max(peaks) > 0.1, peaks           # something actually faded in
    steps = [abs(b - a) for a, b in zip(peaks, peaks[1:])]
    # two degrees of pan, so twice the per-degree budget; the hard cut put
    # 0.288 into a single degree
    assert max(steps) < 0.10, (max(steps), peaks)


def test_a_ridge_is_darker_with_the_sun_behind_it(tmp_path, sky_at):
    """The face of a ridge you can see is the face turned AWAY from the Sun
    when the Sun is behind it, and it has nothing on it but skylight. The
    first cut lit the ground by the Sun's altitude alone, so a range with a
    sunset behind it came out exactly as bright as the same range with the
    Sun on it.

    Mauna Loa from Hilo is the case that settles it: the same mountain from
    the same spot, with the Sun at the same height, once beyond it and once
    behind the observer. Measured against the sky directly above the ridge,
    so the answer does not depend on how bright that evening happens to
    be."""
    import numpy as np
    import fb_horizon
    prof = fb_horizon.skyline(19.7214, -155.0485)
    if prof is None:
        pytest.skip("the DEM did not come")
    pay = dict(sky_at(SKY_SEP12))             # holds 1789099995 and 1789143643
    pay["observer"] = {"lat": 19.7214, "lon": -155.0485, "label": "PHTO"}
    pay["horizon"] = prof
    page = _emit_sky(tmp_path, pay)

    def contrast(t):
        ops = _sky_ops(page, {"t": t, "lat": 19.7214, "lon": -155.0485,
                              "az": 284, "alt": 4, "fov": 60,
                              "mode": "horizon"})
        # the ranks are the gradient fills before the skyline outline; the
        # farthest goes down first and is the one carrying Mauna Loa
        line = _skyline(ops)
        # the ranks are the LAST of them: the sky, the bodies and the
        # Earth's shadow all fill with gradients too, and all come first
        n = len(prof["ridges"])
        ranks = [o for o in ops[:line] if o["op"] == "fill"
                 and not isinstance(o["fill"], str) and o["fill"]["stops"]][-n:]
        assert len(ranks) == n, len(ranks)
        # one band's colour, by index: they are painted far to near, so
        # band k is ranks[n - 1 - k]
        def band(k):
            st = ranks[n - 1 - k]["fill"]["stops"]
            return st[len(st) // 2][1]        # the middle stop is the look
        return band


    def luma(h):
        v = int(h.lstrip("#"), 16)
        return (0.299 * ((v >> 16) & 255) + 0.587 * ((v >> 8) & 255)
                + 0.114 * (v & 255))

    # sun 2.4 degrees up, once in the west beyond the mountain and once in
    # the east behind the observer
    eve, morn = contrast(1789099995), contrast(1789143643)

    # NEAR-TO-MIDDLE GROUND, where the surface is most of what you see:
    # the 4-10 km band keeps 85% of its own light, and the shadowed face is
    # plainly darker than the lit one
    assert luma(eve(2)) < luma(morn(2)) - 8, (eve(2), morn(2))

    # AND THE FARTHEST BAND BARELY MOVES, which is the same physics from
    # the other end: at 150 km the air has taken 98% of it, and no amount
    # of sunlight on the rock shows through that. A model that lit the
    # distant ranges as brightly as the near ones would be wrong twice.
    assert abs(luma(eve(5)) - luma(morn(5))) < 3, (eve(5), morn(5))


def test_the_earths_shadow_rises_opposite_the_sun_after_it_sets(tmp_path,
                                                                sky_at):
    """Turn your back on a sunset and there it is: a dusky band climbing out
    of the eastern horizon with a salmon one riding on top. The grey is the
    planet's own shadow on its atmosphere and the pink is air still in
    sunlight, reddened by the slant it came through.

    The antisolar point sits as far above the eastern horizon as the Sun is
    below the western one, so the band's height IS the Sun's depression --
    which is the part worth pinning, because it is what makes the thing
    climb over the twenty minutes it is worth drawing. Before sunset there
    is nothing to cast it, and by the time the Sun is nine degrees down the
    shadow has climbed past the zenith and the whole sky is the shadow."""
    # holds 1789342744 - 1 h .. 1789342744 + 3 h
    page = _emit_sky(tmp_path, sky_at(SKY_SEP13))

    def band(t, az):
        ops = _sky_ops(page, {"t": t, "lat": 24.556, "lon": -81.76,
                              "az": az, "alt": 7, "fov": 75,
                              "mode": "horizon"})
        ys = []
        for i, o in enumerate(ops):
            if (o["op"] != "fill" or isinstance(o["fill"], str)
                    or not o["fill"]["stops"]):
                continue
            if "38,48,82" not in str(o["fill"]["stops"][0][1]):
                continue
            b = i
            while b > 0 and ops[b - 1]["op"] != "beginPath":
                b -= 1
            ys += [p["args"][1] for p in ops[b:i]
                   if p["op"] in ("moveTo", "lineTo")]
        return (0, 0) if not ys else (len(ys), max(ys) - min(ys))

    # Key West: six and fourteen minutes after sunset, looking east
    n1, h1 = band(1789342744, 96)
    n2, h2 = band(1789343224, 96)
    assert n1 > 20 and n2 > 20, (n1, n2)
    # the Sun goes from 1.3 to 2.6 degrees under, and the band climbs with it
    assert h2 > h1 * 1.15, (h1, h2)

    # nothing before sunset, and nothing once the shadow has outrun the sky
    assert band(1789342744 - 3600, 96)[0] == 0
    assert band(1789342744 + 3 * 3600, 96)[0] == 0
    # and it is OPPOSITE the Sun -- looking west at the sunset there is none
    assert band(1789343224, 276)[0] == 0


def test_the_moons_halo_comes_off_the_lit_side(tmp_path, sky):
    """A crescent used to throw as much glow off its dark limb as off its
    bright one -- light leaving a side of the Moon that has no light on it.

    What is up there is the lit region scattered by air, so the halo belongs
    on the CENTROID of that region. For a disc cut by the terminator ellipse
    that has a closed form: with k = 1 - 2f it sits 4(1+k)/3pi disc radii
    along the sub-solar direction -- zero at full, 0.42 at quarter, 0.83 out
    at the limb for a thin crescent, where the whole of a crescent's light
    actually comes from.

    The two circles of the gradient are deliberately not concentric either,
    so the falloff is short on the bright side and long on the dark."""
    import math
    from datetime import datetime, timezone
    import fb_space_sky

    def halo(t):
        """One payload per instant: the tracks only span hours either side
        of where they were baked, and a full Moon and a crescent are eleven
        days apart."""
        pay = fb_space_sky.sky_payload(
            t0=datetime.fromtimestamp(t, timezone.utc))
        page = _emit_sky(tmp_path / str(t), pay)
        ops = _sky_ops(page, {"t": t, "lat": 34.1232, "lon": -84.8498,
                              "at": "moon", "fov": 25, "mode": "horizon"})
        # the halo, plus where the disc itself is: the Moon's label sits a
        # radius and five pixels above its centre
        cx = cy = None
        for o in ops:
            if o["op"] == "fillText" and o["args"][0] == "Moon":
                cx, cy = o["args"][1], o["args"][2]
        for o in ops:
            if o["op"] != "fill" or isinstance(o["fill"], str):
                continue
            st = o["fill"]["stops"]
            if st and "232,240,250" in str(st[0][1]) and cx is not None:
                r = o["fill"]["args"][5] / 8.0
                return {"args": o["fill"]["args"], "stops": st,
                        "cx": cx, "cy": cy + r + 5}
        return None

    # a full Moon 27 degrees up over Georgia: nothing to offset, and it
    # never was offset
    full = halo(1790413200)
    assert full is not None, "the Moon drew no halo"
    gx, gy, rin, gx2, gy2, rout = full["args"]
    assert (gx, gy) == (gx2, gy2), "the two circles must be concentric"
    r = rout / 8.0
    assert math.hypot(gx - full["cx"], gy - full["cy"]) < 0.05 * r, full

    # an 11% crescent: the centroid is three quarters of a radius out
    cres = halo(1791370800)
    assert cres is not None
    gx, gy, rin, gx2, gy2, rout = cres["args"]
    r = rout / 8.0
    want = 4 * (1 + (1 - 2 * 0.115)) / (3 * math.pi)          # 0.751 radii
    got = math.hypot(gx - cres["cx"], gy - cres["cy"]) / r
    assert abs(got - want) < 0.12, (got, want)

    # AND THE FALLOFF IS THE AUREOLE'S, not a ramp. The atmosphere scatters
    # as one over the angle squared, and it is that -- not the offset alone
    # -- that makes the dark side fall away: with a linear ramp the
    # dark-to-lit ratio fell with distance, where the convolution says it
    # must RISE toward symmetry far from the source.
    for st in (full, cres):
        r = st["args"][5] / 8.0
        prod = []
        for t, col in st["stops"]:
            al = float(str(col).rsplit(",", 1)[1].rstrip(")"))
            d = st["args"][2] + (st["args"][5] - st["args"][2]) * t
            # BETWEEN THE TWO ENDS, where the law is the law: nearer than
            # about a radius the cap flattens it (that part is under the
            # disc and never seen) and past three the pedestal that lands
            # it on zero at the rim starts to tell
            if 0.85 * r <= d <= 3.0 * r:
                prod.append(al * d * d)
        assert len(prod) >= 4, prod
        # alpha * d^2 is flat for a 1/d^2 law; a linear ramp would run away
        assert max(prod) / min(prod) < 1.4, [round(v, 1) for v in prod]


def test_the_setting_sun_is_an_oval_and_the_noon_one_is_not(tmp_path, sky_at):
    """Refraction lifts the lower limb more than the upper, because the
    lower one looks through more air, so a disc on the horizon is squashed
    by about a fifth. Everybody has seen it and the page was drawing a
    circle.

    The CENTRE stays put, which is the limit worth remembering: mean
    refraction would move it by a whole diameter, and astro.py computes
    this suite's positions geometrically -- a page that refracted while the
    poster did not would put the two a Sun's width apart on one evening."""
    page = _emit_sky(tmp_path, sky_at(SKY_SEP12))   # holds 1789265969 and - 6 h

    def squash(t):
        ops = _sky_ops(page, {"t": t, "lat": 37.76, "lon": -122.51,
                              "at": "sun", "fov": 30, "mode": "horizon"})
        # the bodies are painted before the ground, so anything scaling the
        # canvas after the water's clip is the glitter path, not a disc
        ci = next((i for i, o in enumerate(ops) if o["op"] == "clip"),
                  len(ops))
        sc = [o["args"][1] for o in ops[:ci] if o["op"] == "scale"]
        return min(sc) if sc else 1.0

    # three minutes before sunset at Ocean Beach, and the middle of the day
    assert squash(1789265969) < 0.90, squash(1789265969)
    assert squash(1789265969 - 6 * 3600) == 1.0


def test_the_sea_does_not_change_colour_when_you_zoom(tmp_path, sky_at):
    """Water reflects the zenith and the horizon. It does not reflect the
    top and bottom edges of whatever field of view you happen to have
    picked, and reading the sky there for it made the sea slide through its
    own gradient as you tilted -- at 22 degrees on a sunset it came out
    violet. A surface is not the backdrop: the backdrop paints exactly the
    span the frame covers, and this does not."""
    page = _emit_sky(tmp_path, _with_horizon(          # holds 1789265969
        sky_at(SKY_SEP12), 37.76, -122.51, [-90.0] * 360, [-0.08] * 360))

    def stops(fov, alt):
        ops = _sky_ops(page, {"t": 1789265969, "lat": 37.76, "lon": -122.51,
                              "az": 275, "fov": fov, "alt": alt,
                              "mode": "horizon"})
        fill = _water_fill(ops)
        assert fill is not None
        return [c for _, c in fill["fill"]["stops"]]

    wide, tight = stops(70, 4), stops(22, 1)
    assert wide == tight, (wide, tight)
    # and it is a real gradient rather than three of the same colour
    assert len(set(wide)) == len(wide), wide


def test_the_sea_is_never_darker_than_the_ground_it_sits_in(tmp_path, sky_at):
    """What went wrong after dark.

    The sea's colours are fractions of the sky, and at night there is almost
    no sky left to take a fraction of -- so the three stops came out
    #060c17, #040711 and #010208 against a ground of #131a16 to #080b0a. The
    water was darker than the land it sat in, and the bearings where it
    reaches your feet read as black rectangles punched out of the ground
    with hard vertical sides. Somebody looking at Key West at half past
    midnight saw exactly that."""
    page = _emit_sky(tmp_path, _with_horizon(          # holds 1789111380
        sky_at(SKY_SEP12), 24.556, -81.76, [-90.0] * 360, [-0.08] * 360))
    # half past midnight local, with the Sun nearly fifty degrees down
    ops = _sky_ops(page, {"t": 1789111380, "lat": 24.556, "lon": -81.76,
                          "fov": 75, "az": 30, "alt": 2, "mode": "horizon"})
    ci = _water_clip(ops)
    assert ci is not None, "the water never drew"
    ground = next(o for o in reversed(ops[:ci])
                  if o["op"] == "fill" and not isinstance(o["fill"], str)
                  and o["fill"]["stops"])
    water = _water_fill(ops)

    def luma(h):
        v = int(h.lstrip("#"), 16)
        return (0.299 * ((v >> 16) & 255) + 0.587 * ((v >> 8) & 255)
                + 0.114 * (v & 255))

    sea = [luma(c) for _, c in water["fill"]["stops"]]
    land = [luma(c) for _, c in ground["fill"]["stops"]]
    assert len(sea) >= 3 and len(land) >= 2, (sea, land)
    # every stop is a surface rather than a hole in one
    assert min(sea) > luma("#05070d"), sea        # the page behind it
    assert min(sea) >= min(land), (sea, land)
    # and it has not been flattened into a slab: it still reads as water
    assert max(sea) > min(sea)


def test_the_water_is_strips_and_not_one_ring_around_the_compass(tmp_path,
                                                                 sky_at):
    """The black slab, which is what a wrapped polygon looks like.

    A gnomonic frame sends a bearing ninety degrees off the look direction
    toward infinity: walked as one closed ring, the water path measured
    x = -31649 to x = +33182 at Key West, and closing it dragged an edge
    straight back across the picture. Filled by the nonzero rule that is one
    self-intersecting slab with a hard vertical seam, which is exactly what
    it drew. Strips between neighbouring bearings stay where they belong and
    can be dropped one at a time when they wrap."""
    page = _emit_sky(tmp_path, _with_horizon(          # holds 1789265549
        sky_at(SKY_SEP12), 37.76, -122.51, [-90.0] * 360, [-0.08] * 360))
    ops = _sky_ops(page, {"t": 1789265549, "lat": 37.76, "lon": -122.51,
                          "fov": 70, "az": 275, "alt": 6, "mode": "horizon"})
    ci = _water_clip(ops)
    assert ci is not None, "the water never drew"
    bi = ci
    while bi > 0 and ops[bi - 1]["op"] != "beginPath":
        bi -= 1
    pts = [o["args"] for o in ops[bi:ci]
           if o["op"] in ("moveTo", "lineTo")]
    assert len(pts) > 40, len(pts)
    xs = [p[0] for p in pts]
    # nothing in a 1280-wide frame belongs five frames off the side of it
    assert min(xs) > -3 * 1280 and max(xs) < 4 * 1280, (min(xs), max(xs))
    # and it is many small strips, not one ring
    subpaths = sum(1 for o in ops[bi:ci] if o["op"] == "moveTo")
    assert subpaths > 20, subpaths


def test_no_water_is_drawn_where_none_can_be_seen(tmp_path, sky_at):
    """Inland, or behind a ridge, the layer costs nothing and says nothing.

    The same page and the same instant as the test above; only the profile
    differs."""
    page = _emit_sky(tmp_path, _with_horizon(          # holds 1789265549
        sky_at(SKY_SEP12), 39.74, -104.99, [None] * 360, [None] * 360, alt=1.2))
    ops = _sky_ops(page, {"t": 1789265549, "lat": 39.74, "lon": -104.99,
                          "fov": 70, "az": 275, "alt": 6, "mode": "horizon"})
    assert _water_fill(ops) is None


def test_the_glitter_path_follows_a_low_sun_and_goes_out_at_altitude(tmp_path,
                                                                    sky_at):
    """What actually makes water read as water.

    A flat sea would mirror the Sun as a point; a real one is a field of
    tilted facets, and the ones aimed at you spread that point into a
    column. It lengthens as the body drops, because a lower body needs a
    smaller facet tilt to reach the eye, and overhead it collapses to a
    patch under your feet -- so it has to be gone by the time the Sun is
    well up, or it is just a smear."""
    page = _emit_sky(tmp_path, _with_horizon(    # holds 1789265549 and - 6 h
        sky_at(SKY_SEP12), 37.76, -122.51, [-90.0] * 360, [-0.08] * 360))

    def columns(t):
        ops = _sky_ops(page, {"t": t, "lat": 37.76, "lon": -122.51,
                              "fov": 70, "az": 275, "alt": 6,
                              "mode": "horizon"})
        # The glitter sets a transform once per body it draws for, to put
        # its column on the local sky basis rather than on the screen's
        # axes. The Sun's own disc scales the canvas too -- refraction
        # squashes it into an oval -- but that is a `scale`, and it is
        # painted before the ground is; the glitter is inside the water's
        # clip.
        ci = next((i for i, o in enumerate(ops) if o["op"] == "clip"), None)
        if ci is None:
            return 0
        return sum(1 for o in ops[ci:] if o["op"] == "transform")

    # 1789265549 is ten minutes before sunset at Ocean Beach: 1.4 degrees up
    low = columns(1789265549)
    # and six hours earlier the Sun is high over the Pacific
    high = columns(1789265549 - 6 * 3600)
    assert low >= 1, "no glitter path under a setting Sun over water"
    assert high == 0, "a Sun near the zenith has no glitter path"


def test_the_range_rings_are_read_off_the_ground_and_only_where_it_shows():
    """Below about two degrees a sky view is ground within fifty metres of
    somebody's feet, and no elevation model describes that -- so the
    foreground cannot honestly be given texture. What it can be given is the
    one thing the profile really knows: how far away it is.

    Two properties make them worth having rather than decorative. They are
    read off the PROFILE, so a ring bends over a rise instead of lying
    across it -- and where it nearly matches flat-earth trigonometry the
    difference is the local slope and nothing else. And they are clipped to
    the viewshed, so a ring at two kilometres is simply absent on a bearing
    where two kilometres is behind a hill."""
    import math
    import numpy as np
    import fb_horizon
    prof = fb_horizon.skyline(19.7214, -155.0485)        # Hilo, under Mauna Loa
    if prof is None:
        pytest.skip("the DEM did not come")
    rings, ring_m = prof["rings"], prof["ring_m"]
    assert len(rings) == len(ring_m) >= 8

    # ALONG ANY BEARING the rings that are present climb, because being
    # present means rising above everything nearer -- that is what makes
    # them drawable back to front and what stops one crossing another
    for az in range(0, 360, 7):
        seen = [r[az] for r in rings if r[az] is not None]
        for i in range(len(seen) - 1):
            assert seen[i] <= seen[i + 1] + 1e-9, (az, seen)

    # the near ones are the local ground, so they sit within a fraction of
    # a degree of where a flat world would put them
    for k, m in enumerate(ring_m[:4]):
        flat = -math.degrees(math.atan(fb_horizon.EYE_M / m))
        got = [v for v in rings[k] if v is not None]
        assert len(got) > 300, (m, len(got))
        assert abs(np.median(got) - flat) < 0.5, (m, np.median(got), flat)

    # and the far ones are NOT everywhere: Mauna Loa hides its own middle
    # distance, so the kilometre rings come and go round the compass
    far = [k for k, m in enumerate(ring_m) if m >= 2500]
    assert far, ring_m
    hidden = [sum(1 for v in rings[k] if v is None) for k in far]
    assert max(hidden) > 60, hidden


def test_the_ridges_nest_so_the_page_can_paint_them_back_to_front():
    """One silhouette says the whole landscape is a single wall at a single
    distance. What a range actually looks like is ranks of it, and the ray
    walked past all of them on its way to the summit.

    The visible outline of everything within some distance is the running
    maximum of the angles out to it, which means the bands NEST: a nearer
    envelope can never poke through a farther one. That is the property the
    page leans on -- it paints them back to front and gets the occlusion
    right without a depth test -- so it is the one worth pinning."""
    import numpy as np
    import fb_horizon
    prof = fb_horizon.skyline(39.7392, -104.9903)
    if prof is None:
        pytest.skip("the DEM did not come")
    bands = np.array(prof["ridges"])
    assert bands.shape == (len(fb_horizon.RIDGE_KM), 360), bands.shape
    for i in range(len(bands) - 1):
        assert (bands[i] <= bands[i + 1] + 1e-9).all(), i
    # and the farthest band IS the skyline, so the ranks and the outline
    # drawn over them cannot disagree
    assert np.abs(bands[-1] - np.array(prof["alt"])).max() < 1e-9
    # Denver: the Front Range is outside 25 km and the plains are not, so
    # the far bands have to carry height the near ones do not
    assert bands[-1].max() > bands[0].max() + 0.5, (bands[0].max(),
                                                    bands[-1].max())


def test_the_far_ranks_are_hazier_and_go_down_first(tmp_path, sky_at):
    """Aerial perspective, and the order that makes it work.

    Contrast falls as exp(-sigma d) toward the airlight, so a rank at 60 km
    is nearly sky and one at 2 km is nearly black. They have to be painted
    farthest FIRST, or a near ridge cannot bury the lower half of the one
    behind it and the depth reads backwards."""
    alt = [1.2] * 360
    page = _emit_sky(tmp_path, _with_horizon(          # holds 1789225607
        sky_at(SKY_SEP12), 39.74, -104.99, [None] * 360, [None] * 360, alt=alt))
    ops = _sky_ops(page, {"t": 1789225607, "lat": 39.74, "lon": -104.99,
                          "az": 250, "alt": 1, "fov": 55, "mode": "horizon"})

    def luma(h):
        v = int(h.lstrip("#"), 16)
        return (0.299 * ((v >> 16) & 255) + 0.587 * ((v >> 8) & 255)
                + 0.114 * (v & 255))

    # the ranks are the gradient fills immediately before the skyline
    # outline -- the sky and the bodies use gradients too
    line = _skyline(ops)
    ranks = [o for o in ops[:line] if o["op"] == "fill"
             and not isinstance(o["fill"], str) and o["fill"]["stops"]][-2:]
    assert len(ranks) == 2, len(ranks)
    tops = [luma(r["fill"]["stops"][0][1]) for r in ranks]
    # the first one down is the far one, and the far one is the pale one
    assert tops[0] > tops[1] + 4, tops


def test_the_dome_has_a_surface_and_its_edge_is_the_terrain(tmp_path, sky_at):
    """The all-sky view drew a circle where the horizon goes and nothing
    else, which quietly says two untrue things: that your skyline is a
    perfect ring, and that there is nothing under it. A body behind a ridge
    was hidden in the horizon view and floating clear in this one, from the
    same profile at the same instant."""
    import math
    # a ridge twelve degrees up across one sector, flat elsewhere
    alt = [0.0] * 360
    for a in range(100, 140):
        alt[a] = 12.0
    page = _emit_sky(tmp_path, _with_horizon(          # holds 1789265549
        sky_at(SKY_SEP12), 39.74, -104.99, [None] * 360, [None] * 360, alt=alt))
    ops = _sky_ops(page, {"t": 1789265549, "lat": 39.74, "lon": -104.99,
                          "mode": "dome"})
    pts = [o["args"] for o in ops if o["op"] in ("moveTo", "lineTo")]
    assert len(pts) > 300, len(pts)
    # the dome is centred on the canvas, so a point's radius is readable
    cx, cy = 1280 / 2, 760 / 2
    rad = [math.hypot(p[0] - cx, p[1] - cy) for p in pts]
    # the ring is not one radius: the ridge pulls its own sector inward,
    # which in this projection is exactly what a ridge does to the sky
    assert max(rad) - min(rad) > 10, (min(rad), max(rad))
    # a ridge 12 degrees up sits at (90-12)/90 of the horizon's radius
    assert min(rad) / max(rad) < 0.95, min(rad) / max(rad)


def test_the_dome_rim_tells_water_from_land(tmp_path, sky_at):
    """An island has to read as an island from a view that only ever looks
    up. The rim outside the ring is the ground, and the bearings with water
    in sight take their slice of it."""
    sky = sky_at(SKY_SEP12)                  # holds 1789265549
    dry = _emit_sky(tmp_path, _with_horizon(
        sky, 39.74, -104.99, [None] * 360, [None] * 360))
    # water to the west only, reaching the observer's feet
    sea = [None] * 360
    far = [None] * 360
    for a in range(240, 301):
        sea[a] = -90.0
        far[a] = -0.08
    wet = _emit_sky(tmp_path / "wet", _with_horizon(
        sky, 37.76, -122.51, sea, far))

    def fills(page, lat, lon):
        ops = _sky_ops(page, {"t": 1789265549, "lat": lat, "lon": lon,
                              "mode": "dome"})
        return ops

    inland = fills(dry, 39.74, -104.99)
    coast = fills(wet, 37.76, -122.51)
    # the ground rim is drawn either way -- it is the water that is extra
    assert _dome_water_quads(inland) == 0
    assert _dome_water_quads(coast) >= 55, _dome_water_quads(coast)


def _dome_water_quads(ops):
    """How many rim slices the dome's water fill is made of."""
    fills = [i for i, o in enumerate(ops) if o["op"] == "fill"]
    if not fills:
        return 0
    last = fills[-1]
    if ops[last]["args"] and ops[last]["args"][0] == "evenodd":
        return 0                      # only the ground annulus was drawn
    b = last
    while b > 0 and ops[b - 1]["op"] != "beginPath":
        b -= 1
    return sum(1 for o in ops[b:last] if o["op"] == "moveTo")


def test_up_now_means_clear_of_the_ground_that_is_there(tmp_path, sky):
    """A body at +0.4 degrees has risen by the almanac and is still behind
    the ridge. Telling somebody to go outside and look at it is the failure
    this whole layer exists to stop."""
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    assert "bodies(T, OBS).filter(aboveGround)" in src
    assert "function aboveGround(" in src
    assert "function groundAt(" in src
    # Everything that draws the ground goes through ONE path builder -- the
    # distance ranks and the flat fallback alike -- and the outline on top
    # is groundAt's own curve, so the fill and the line it is drawn under
    # cannot disagree about where the ground is.
    assert "function fillUnder(" in src
    assert src.count("fillUnder(") >= 3, src.count("fillUnder(")
    assert "groundAt(LOOK.az + a3)" in src


# ---------------------------------------------------------------------------
# A frame is every layer, or it says which it lacks.
#
# 13. ONE LAYER'S FAILURE IS THAT LAYER'S. The frame is a dozen layers
#     painted in order, and an exception in any of them used to end the
#     frame there: everything after it undrawn, everything before it left on
#     the canvas, and the caption, the card and the rail -- written after the
#     draw -- still describing the previous frame. The one that got reported
#     was the Moon's halo: rIn * (rOut/rIn)^1 is rOut on paper and a rounding
#     error past it in a double, so the rim stop's offset came out
#     1.0000000000000002 and addColorStop refused it. The Moon is painted
#     before the planets, the ground and the compass, so the reader saw a
#     sky with stars and asterism lines and no ground -- "the ground doesn't
#     appear at times", the times being a wide field with a gibbous Moon up.
#
#     Two rules come out of it. The rim stop is at the rim by construction.
#     And a layer that throws loses only itself: the page unwinds what it
#     left pushed, puts the frame's state back, says so once, and goes on.
#     The harness now refuses a bad stop the way a browser does, because
#     with the old stub every one of these frames was green.
# ---------------------------------------------------------------------------
# 2026-09-30 0953Z: a gibbous Moon 69 degrees up over Atlanta before dawn --
# the frame the ground vanished from.
GIBBOUS_2026 = datetime(2026, 9, 30, 9, 53, tzinfo=timezone.utc)
GIBBOUS_T = int(GIBBOUS_2026.timestamp())
KATL = (33.6367, -84.4279)
# the sky pane in a 1920-wide FrostByte window: the size the radii that
# rounded the wrong way were computed at
PANE = (1590, 907)


@pytest.fixture(scope="module")
def gibbous_page(tmp_path_factory):
    """A sky baked for that instant. No location, so no terrain profile --
    the flat ground is drawn by the same pass and the Moon is the same
    Moon once FB_SKY moves the pin to the airport."""
    import fb_space_sky
    out = tmp_path_factory.mktemp("gibbous")
    return fb_space_sky.emit(str(out), t0=GIBBOUS_2026)


def _sweep_page(html_path, frames, width, height, outside_ok=False):
    """FB_SKY for every camera in `frames`, in ONE page under the harness,
    forgetting the ops between frames so a sweep does not exhaust node.

    Each answer is {f, failed, drew} -- the layers THAT frame lacks and
    whether its ground pass painted -- or {f, threw} for a frame the page
    could not finish at all. Same window
    guard as _ask_page, over every frame."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    _inside_window(html_path, frames, outside_ok)
    harness = """
    const H = require(%s);
    const fs = require('fs');
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: %d, height: %d});
    const out = [];
    for (const f of %s) {
      r.reset();
      try {
        const s = r.window.FB_SKY(f);
        out.push({f: f, failed: s.failed, drew: s.ground.drew});
      } catch (e) {
        out.push({f: f, threw: String(e.name) + ': ' + String(e.message)});
      }
    }
    console.log(JSON.stringify(out));
    """ % (json.dumps(_HEADLESS), json.dumps(str(html_path)), width, height,
           json.dumps(frames))
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=600)
    assert res.returncode == 0, res.stderr[-3000:]
    return json.loads(res.stdout)


def _halo_grid():
    """The cameras that lost the frame: every field the wheel reaches, with
    the Moon in front of the camera (it is 69 degrees up, so a level camera
    within a quarter turn of its bearing and any tilted one)."""
    frames = []
    for fov in (75, 105, 117.6, 120):
        for alt in (0, 30):
            for az in range(0, 360, 30):
                frames.append({"t": GIBBOUS_T, "lat": KATL[0], "lon": KATL[1],
                               "az": az, "alt": alt, "fov": fov,
                               "mode": "horizon"})
    return frames


def test_no_camera_loses_the_frame_to_the_moons_halo(gibbous_page):
    """Every frame finishes, no layer fails, and the ground is painted."""
    got = _sweep_page(gibbous_page, _halo_grid(), *PANE)
    threw = [g for g in got if "threw" in g]
    assert not threw, threw[:3]
    failed = [g for g in got if g["failed"]]
    assert not failed, failed[:3]
    lost = [g["f"] for g in got if not g["drew"]]
    assert not lost, lost[:3]


def test_the_halo_grid_is_the_one_that_used_to_fail(gibbous_page, tmp_path):
    """The rule above has to be a rule the old code broke, or it pins
    nothing: put the old rim-stop arithmetic back and the same grid must
    fail, under the harness's browser-faithful stop check."""
    src = open(gibbous_page, encoding="utf-8").read()
    new = "var gd = gi === 12 ? rOut : rIn * Math.pow(rOut / rIn, gi / 12);"
    assert src.count(new) == 1
    old = src.replace(new, "var gd = rIn * Math.pow(rOut / rIn, gi / 12);")
    # and the clamp that goes with it
    clamp = "gat = gat >= 0 ? (gat <= 1 ? gat : 1) : 0;"
    assert old.count(clamp) == 1
    old = old.replace(clamp, "")
    p = tmp_path / "old_halo.html"
    p.write_text(old, encoding="utf-8")
    got = _sweep_page(p, _halo_grid(), *PANE)
    # the page no longer throws -- the layer guard catches it -- but the
    # bodies layer is reported missing on the frames that used to abort
    bad = [g for g in got if g.get("failed")]
    assert bad, "the old arithmetic no longer fails: the test grid is stale"
    assert all(g["failed"] == ["bodies"] for g in bad), bad[:3]
    # and the guard did its job: the ground was painted on every one of them
    assert all(g["drew"] for g in bad), [g for g in bad if not g["drew"]][:3]


def _frame_with(html_path, opts, width, height, outside_ok=False):
    """FB_SKY once, plus what the page says on its status line and which
    compass letters it inked -- the last layer, so a letter proves the
    frame ran to the end. Same window guard as _ask_page."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    _inside_window(html_path, [opts], outside_ok)
    harness = """
    const H = require(%s);
    const fs = require('fs');
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: %d, height: %d});
    r.reset();
    const s = r.window.FB_SKY(%s);
    const ops = r.ops('skycv');
    const letters = ops.filter(o => o.op === 'fillText' &&
        ['N', 'E', 'S', 'W', 'NE', 'SE', 'SW', 'NW'].indexOf(o.args[0]) >= 0)
      .map(o => o.args[0]);
    console.log(JSON.stringify({failed: s.failed, drew: s.ground.drew,
      mode: s.mode, letters: letters,
      clips: ops.filter(o => o.op === 'clip').length,
      status: r.el('status').textContent}));
    """ % (json.dumps(_HEADLESS), json.dumps(str(html_path)), width, height,
           json.dumps(opts))
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=300)
    assert res.returncode == 0, res.stderr[-3000:]
    return json.loads(res.stdout)


@pytest.fixture(scope="module")
def broken_cone_page(gibbous_page, tmp_path_factory):
    """The same sky with one layer that throws on every frame."""
    src = open(gibbous_page, encoding="utf-8").read()
    hook = "function drawStarlinkCone(t, o) {"
    assert src.count(hook) == 1
    src = src.replace(hook, hook + "\n  throw new Error('a layer that cannot draw');")
    p = tmp_path_factory.mktemp("broken") / "live_sky.html"
    p.write_text(src, encoding="utf-8")
    return p


def test_a_layer_that_throws_loses_only_itself(broken_cone_page):
    cam = {"t": GIBBOUS_T, "lat": KATL[0], "lon": KATL[1],
           "az": 248, "alt": 0, "fov": 105, "mode": "horizon"}
    got = _frame_with(broken_cone_page, cam, *PANE)
    assert got["failed"] == ["Starlink cone"], got
    # everything after it still drew: the ground, and the compass last of all
    assert got["drew"], got
    assert got["letters"], got
    # and the page said so, where the reader is already looking
    assert "not drawn: Starlink cone" in got["status"], got["status"]


def test_the_dome_keeps_its_disc_after_a_layer_fails(broken_cone_page,
                                                     gibbous_page):
    """In the dome the layers are clipped to the disc, and the failing
    layer is inside that clip. Unwinding it must put the clip BACK, or
    every layer after the fault paints outside the ring."""
    cam = {"t": GIBBOUS_T, "lat": KATL[0], "lon": KATL[1], "mode": "dome"}
    whole = _frame_with(gibbous_page, cam, *PANE)
    broken = _frame_with(broken_cone_page, cam, *PANE)
    assert whole["failed"] == [] and whole["drew"]
    assert broken["failed"] == ["Starlink cone"] and broken["drew"]
    # the clip for the disc on a clean frame, and exactly one more on the
    # broken one: the disc put back after the fault
    assert whole["clips"] >= 1, whole
    assert broken["clips"] == whole["clips"] + 1, broken


def test_the_harness_refuses_what_a_browser_refuses():
    """gui_web/fb_headless.js took any gradient stop and any radius, which
    is how a stop a rounding error past 1 shipped green. It now throws the
    same IndexSizeError Chromium does, so a census can see it."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    probe = """
    const H = require(%s);
    const c = new H.Ctx({});
    function tryIt(fn) { try { fn(); return 'accepted'; } catch (e) { return e.name; } }
    const g = c.createLinearGradient(0, 0, 1, 1);
    console.log(JSON.stringify({
      overOne: tryIt(() => g.addColorStop(1.0000000000000002, '#fff')),
      nan: tryIt(() => g.addColorStop(NaN, '#fff')),
      negative: tryIt(() => g.addColorStop(-0.001, '#fff')),
      ends: tryIt(() => { g.addColorStop(0, '#000'); g.addColorStop(1, '#fff'); }),
      radialNeg: tryIt(() => c.createRadialGradient(0, 0, -1, 0, 0, 5)),
      radialNan: tryIt(() => c.createRadialGradient(0, 0, NaN, 0, 0, 5)),
      radialOk: tryIt(() => c.createRadialGradient(0, 0, 0, 0, 0, 5)),
      arcNeg: tryIt(() => c.arc(0, 0, -2, 0, 6)),
      arcOk: tryIt(() => c.arc(0, 0, 2, 0, 6)),
      ellipseNeg: tryIt(() => c.ellipse(0, 0, 2, -1, 0, 0, 6)),
      badColour: tryIt(() => g.addColorStop(0.5, 'rgba(255,186,116,NaN)')),
      linearNan: tryIt(() => c.createLinearGradient(0, NaN, 1, 1)),
      imageDataZero: tryIt(() => c.createImageData(0, 5)),
      imageDataOk: tryIt(() => c.createImageData(3, 5)),
      drawEmpty: tryIt(() => c.drawImage({width: 0, height: 0}, 0, 0)),
      drawOk: tryIt(() => c.drawImage({width: 4, height: 4}, 0, 0))}));
    """ % json.dumps(_HEADLESS)
    res = subprocess.run([node, "-e", probe], capture_output=True, text=True,
                         timeout=60)
    assert res.returncode == 0, res.stderr[-2000:]
    got = json.loads(res.stdout)
    for k in ("overOne", "nan", "negative", "radialNeg", "radialNan",
              "arcNeg", "ellipseNeg", "imageDataZero"):
        assert got[k] == "IndexSizeError", (k, got)
    assert got["badColour"] == "SyntaxError", got
    assert got["linearNan"] == "NotSupportedError", got
    assert got["drawEmpty"] == "InvalidStateError", got
    for k in ("ends", "radialOk", "arcOk", "imageDataOk", "drawOk"):
        assert got[k] == "accepted", (k, got)


def test_the_sky_still_has_the_guard_these_rules_need():
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    for hook in ("function layer(name, inDome, fn)", "function frameState(",
                 "function layerFailed(name, inDome, e)",
                 "function furniture(name, fn)",
                 "out.failed = _frameBad.slice()",
                 "drew: _groundDrew",
                 "var gd = gi === 12 ? rOut : rIn * Math.pow(rOut / rIn, gi / 12);"):
        assert hook in src, hook
    # every layer of the frame goes through the guard, the ground included
    for name in ("light pollution", "Earth shadow", "grid", "ecliptic",
                 "star field", "stars", "aurora", "asterisms", "deep sky",
                 "geostationary belt", "Starlink cone", "bodies", "ground",
                 "water", "range rings", "towns", "landmarks", "town glow",
                 "haze", "compass", "selection"):
        assert 'layer("%s",' % name in src, name


def test_a_failing_pass_over_the_ground_is_named_for_what_it_draws(gibbous_page, tmp_path):
    """The water, the range rings, the towns, the landmarks, the glow and
    the haze are painted by the ground pass, and guarded together they
    reported a sea that could not be painted as a ground that was not
    there -- while the ground was on screen, and `drew` said so. Each is a
    layer of its own now, named for what it draws."""
    src = open(gibbous_page, encoding="utf-8").read()
    hook = "function drawWater(t, o, nf) {"
    assert src.count(hook) == 1
    p = tmp_path / "no_water.html"
    p.write_text(src.replace(hook, hook + "\n  throw new Error('no sea today');"),
                 encoding="utf-8")
    cam = {"t": GIBBOUS_T, "lat": KATL[0], "lon": KATL[1],
           "az": 248, "alt": 0, "fov": 105, "mode": "horizon"}
    got = _frame_with(p, cam, *PANE)
    assert got["failed"] == ["water"], got
    assert got["drew"], got                  # the ground itself is there
    assert got["letters"], got               # and the frame ran to the end
    assert "not drawn: water" in got["status"], got["status"]


def test_now_on_a_pinned_page_goes_back_to_its_own_instant(gibbous_page, tmp_path):
    """A sky pinned to a date has no now on it. The rail's now button used
    to run the clock to the real now regardless, and the page drew the
    window's end sample under the real sidereal time -- a Moon a hundred
    degrees from where it is, labelled now. It goes back to the instant it
    was built for, stopped, and says so."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    src = open(gibbous_page, encoding="utf-8").read()
    clock = "function nowSec() { return Date.now() / 1000; }"
    assert src.count(clock) == 1
    # the real now, forty days before the page's window
    wall = GIBBOUS_T - 40 * 86400
    p = tmp_path / "pinned.html"
    p.write_text(src.replace(clock, "function nowSec() { return %d; }" % wall),
                 encoding="utf-8")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: %d, height: %d});
    const before = r.window.FB_SKY({t: %d, lat: %f, lon: %f, mode: 'horizon'});
    r.reset();
    r.click('#r-now');
    r.settle();
    const after = r.window.FB_SKY();
    console.log(JSON.stringify({before: before.t, after: after.t,
      paused: after.clock.paused, live: after.clock.live,
      title: r.el('r-now').title, label: r.el('rlab').textContent,
      failed: after.failed, drew: after.ground.drew}));
    """ % (json.dumps(_HEADLESS), json.dumps(str(p)), PANE[0], PANE[1],
           GIBBOUS_T + 3600, KATL[0], KATL[1])
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=300)
    assert res.returncode == 0, res.stderr[-3000:]
    got = json.loads(res.stdout)
    assert got["live"] is False, got
    assert got["before"] == GIBBOUS_T + 3600, got
    assert got["after"] == GIBBOUS_T, got          # the instant it was built for
    assert got["paused"] is True, got
    # the rail names the instant the page is FOR, and measures from it: from
    # the wall clock a page forty days out read "(-960h)", and "built" was
    # wrong for a page pinned to a date it was not built on
    assert "for 30 Sep 0953Z" in got["label"], got["label"]
    assert "(±0)" in got["label"], got["label"]
    assert "built" not in got["label"], got["label"]
    assert "built" in got["title"], got["title"]
    assert got["failed"] == [] and got["drew"], got


def _drive(html_path, body, width=1280, height=760):
    """Load a baked sky under fb_headless.js and run `body` against it.

    `body` is JavaScript with the harness handle `r` in scope; whatever it
    prints with console.log(JSON.stringify(...)) comes back parsed."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: %d, height: %d});
    %s
    """ % (json.dumps(_HEADLESS), json.dumps(str(html_path)), width, height,
           body)
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=300)
    assert res.returncode == 0, res.stderr[-3000:]
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_the_footer_says_what_the_page_carries(tmp_path, sky_at):
    """The status line only rewrote itself when the sky's wash-out limit
    changed, and it started out believing "no wash-out" had already been
    written -- so under a dark sky the footer said "Ready." for the life of
    the page, and the D / H / N key hints were never seen."""
    page = _emit_sky(tmp_path, sky_at(SKY_SEP12))
    # no horizon on this payload, so no towns and nothing washes out: the
    # case that never wrote the line
    got = _drive(page, "console.log(JSON.stringify("
                       "{s: r.el('status').textContent}));")
    assert got["s"] != "Ready.", got["s"]
    assert "stars" in got["s"] and "N now" in got["s"], got["s"]


def test_the_n_key_is_the_now_button(tmp_path, sky_at):
    """N set the instant to the one the page was BUILT at and left the
    clock alone: two hours after the build it drew the sky of two hours ago
    under a label reading now, and the next tick put it back. It does what
    the now button does. The view keys take either case, and leave a
    shortcut chord to whoever owns it."""
    src = open(_emit_sky(tmp_path, sky_at(SKY_SEP12)), encoding="utf-8").read()
    clock = "function nowSec() { return Date.now() / 1000; }"
    assert src.count(clock) == 1
    built = int(SKY_SEP12.timestamp())
    wall = built + 2 * 3600                      # the page has been open 2 h
    page = tmp_path / "open_two_hours.html"
    page.write_text(src.replace(clock, "function nowSec() { return %d; }" % wall),
                    encoding="utf-8")
    got = _drive(page, """
    const away = r.window.FB_SKY({t: %d});
    r.fire('keydown', {key: 'n'});
    r.settle();
    const back = r.window.FB_SKY();
    const label = r.el('rlab').textContent;
    r.fire('keydown', {key: 'D'});
    const dome = r.window.FB_SKY().mode;
    r.fire('keydown', {key: 'h', ctrlKey: true});
    const chord = r.window.FB_SKY().mode;
    console.log(JSON.stringify({away: away.t, back: back.t, clock: back.clock,
                                label: label, dome: dome, chord: chord}));
    """ % (built - 5 * 3600))
    assert got["away"] == built - 5 * 3600, got
    assert got["back"] == wall, got                 # the real now, not the build
    assert got["clock"]["paused"] is False and got["clock"]["live"], got
    assert "(now)" in got["label"], got
    assert got["dome"] == "dome", got
    assert got["chord"] == "dome", got


def test_the_skyline_survives_a_pin_nudged_across_the_dateline(tmp_path,
                                                               sky_at):
    """A profile built at 179.95E and a pin at 179.95W are four kilometers
    apart at 65N. The distance test took the longitude difference the long
    way round, called them 360 degrees apart, and went flat."""
    pay = _with_horizon(sky_at(SKY_SEP12), 65.0, 179.95,
                        [None] * 360, [None] * 360, alt=1.5)
    page = _emit_sky(tmp_path, pay)
    for lon in (179.95, -179.95):
        got = _ask_page(page, {"lat": 65.0, "lon": lon})
        assert got["ground"]["have"] is True, (lon, got["ground"])
        assert abs(got["ground"]["at"][0] - 1.5) < 1e-6, (lon, got["ground"])


# ---------------------------------------------------------------------------
# The globe and the dashboard, as the audit found them.
# ---------------------------------------------------------------------------
def test_a_quiet_days_xray_flux_survives_the_wire():
    """A B3 day is 3e-7 W/m2. Six DECIMAL places round that to 0.0, and the
    page's log axis drops zeros: the GOES panel was empty except one dash at
    C while the chip beside it said B3.4. Significant figures keep it."""
    import numpy as np
    import fb_space_web
    ts = [datetime(2026, 9, 13, 6, m, tzinfo=timezone.utc) for m in range(4)]
    vs = np.array([3.0e-7, 1.2345678e-6, np.nan, 5.5e-8])
    got = fb_space_web._series((ts, vs))
    assert got["v"][0] == 3e-07 and got["v"][3] == 5.5e-08, got["v"]
    assert got["v"][1] == 1.2346e-06, got["v"]          # five figures
    assert got["v"][2] is None


def test_kp_forecast_rows_are_observed_only_when_swpc_says_so():
    """SWPC's 'observed' column is a WORD. bool() of a word is True, so
    every row was flagged observed and the page's forecast loop -- which
    skips observed rows -- drew three empty days."""
    import fb_space_web
    t = datetime(2026, 9, 13, 12, tzinfo=timezone.utc)
    rows = fb_space_web.kp_forecast_rows([
        {"t": t, "kp": 2.33, "observed": "observed"},
        {"t": t, "kp": 3.0, "observed": "estimated"},
        {"t": t, "kp": 4.0, "observed": "predicted"},
        {"t": t, "kp": 1.0}])
    assert [r["observed"] for r in rows] == [True, False, False, False], rows
    assert [r["status"] for r in rows] == ["observed", "estimated",
                                           "predicted", None]


def _capture_tile(monkeypatch):
    """Stand in for fb_meso_web.tile and keep what the builder handed it --
    the contract under test is the builder's, not the tile's bytes."""
    import fb_meso_web
    got = {}

    def _tile(gx, gy, u, v, **kw):
        got.update({"gx": gx, "gy": gy, "field": kw.get("field"), "kw": kw})
        return {"name": kw.get("name", ""), "source": kw.get("source", ""),
                "area": 1.0, "extent": [0, 1, 0, 1]}
    monkeypatch.setattr(fb_meso_web, "tile", _tile)
    return got


def test_the_drap_grid_is_handed_over_south_to_north(monkeypatch):
    """SWPC's D-RAP ASCII runs north to south, and the viewer's sheets put
    row 0 at the SOUTHERN edge: an R-scale event over Denver painted over
    the South Pacific. Quiet days hid it -- a quiet grid ships fieldless."""
    import numpy as np
    import radio_hf
    import fb_space_web
    lats = np.arange(89.0, -90.0, -2.0)                     # north first
    lons = np.arange(-178.0, 180.0, 2.0)
    grid = np.zeros((len(lats), len(lons)))
    r = int(np.argmin(np.abs(lats - 40.0)))
    c = int(np.argmin(np.abs(lons + 100.0)))
    grid[r, c] = 20.0                                       # a blackout at 40N 100W
    monkeypatch.setattr(radio_hf, "_fetch_drap",
                        lambda: {"lats": lats, "lons": lons, "grid": grid})
    got = _capture_tile(monkeypatch)
    fb_space_web.drap_tile()
    gy, fld = got["gy"], got["field"]
    assert gy[0, 0] < gy[-1, 0], "the grid still runs north to south"
    rr, cc = np.unravel_index(int(np.nanargmax(fld)), fld.shape)
    assert abs(gy[rr, cc] - 40.0) < 1.5 and abs(got["gx"][rr, cc] + 100.0) < 1.5, \
        (gy[rr, cc], got["gx"][rr, cc])


def test_the_aurora_has_no_equator(monkeypatch):
    """OVATION's file carries a few percent along its latitude 0 and -1
    rows, hundreds of cells, with nothing between there and 45 degrees. The
    polar discs never showed it; the globe drew a green arc through
    Bogota."""
    import numpy as np
    import space_wx
    import fb_space_web
    prob = np.zeros((181, 360))
    prob[180 - 25:180 - 20, :] = 60.0            # a real oval at 65-70N (lat = row - 90)
    prob[90, :] = 3.0                            # the artifact rows: lat 0
    prob[89, :] = 2.0                            # and lat -1
    monkeypatch.setattr(space_wx, "fetch_ovation", lambda: {"prob": prob})
    got = _capture_tile(monkeypatch)
    fb_space_web.aurora_tile()
    gy, fld = got["gy"], got["field"]
    low = np.abs(gy) < 10.0
    assert not np.isfinite(fld[low]).any(), "the equator rows still ship"
    assert np.isfinite(fld[(gy > 64) & (gy < 71)]).sum() > 300, "the oval was lost"


def test_a_dead_feed_is_named_on_the_page(monkeypatch):
    """The source line used to credit all four feeds over a page missing
    one of them, and nothing else said so."""
    import fb_space_web
    monkeypatch.setattr(fb_space_web, "_BUILDERS",
                        {"aurora": lambda: None,
                         "muf": lambda: {"name": "m", "area": 1.0,
                                         "layer": "muf",
                                         "source": "prop.kc2g.com (IRI-2020)"}})
    out = fb_space_web.build_payload(want=("aurora", "muf"))
    assert out["meta"]["missing"] == ["aurora"], out["meta"]
    assert "not answering: OVATION aurora" in out["meta"]["source"]
    assert "prop.kc2g.com" in out["meta"]["source"]
    assert "OVATION Prime" not in out["meta"]["source"].split("not answering")[0]
    # and the ground is the relief at every zoom
    assert out["meta"].get("bare_relief") is True


def test_the_hook_takes_a_whole_pin_or_none(gibbous_page):
    """FB_SKY({lat}) without lon made the observer's longitude NaN and four
    layers failed on it. Both or neither."""
    # every ask is a fresh page, so "left alone" means the page's own pin
    a = _ask_page(gibbous_page, {"t": GIBBOUS_T, "mode": "horizon"})
    b = _ask_page(gibbous_page, {"t": GIBBOUS_T, "lat": 24.556, "mode": "horizon"})
    assert b["observer"] == a["observer"], (b["observer"], a["observer"])
    assert b["failed"] == [] and b["ground"]["drew"], b
    # and a whole pin still moves it
    c = _ask_page(gibbous_page, {"t": GIBBOUS_T, "lat": KATL[0], "lon": KATL[1],
                                 "mode": "horizon"})
    assert abs(c["observer"]["lat"] - KATL[0]) < 1e-6 and c["failed"] == []


# ---------------------------------------------------------------------------
# THE COLUMN BESIDE THE SKY, under the engine the GUI actually runs.
#
# Everything above drives the page through fb_headless.js, which has no CSS
# and hands every element the same box, so none of it can see a layout.
# Docked in the Space & Astro tab the page is about 1546 x 640, and there the
# observer line, a fixed 330-pixel globe and the upstream panel asked the
# right-hand column for 550 of its 500 pixels: the panel ran out of the
# bottom and painted over the rail's now/play buttons and the footer (Evan,
# 2026-09-16: "really messy and jumbled up"). These load a baked page into an
# offscreen QtWebEngine and measure the boxes -- in a subprocess, so no
# QApplication or web process outlives the test.
# ---------------------------------------------------------------------------
DOCKED = (1546, 640)

_COLUMN_DRIVER = r'''
import json, os, sys
try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView    # before QApplication
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import QUrl, QTimer, QEventLoop
except Exception as e:                                      # noqa: BLE001
    print("no QtWebEngine: %s" % e)
    sys.exit(77)

page, width, height = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
asks = json.loads(sys.argv[4])
app = QApplication(["fb-column"])
view = QWebEngineView()
view.resize(width, height)
view.show()


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def js(code):
    got, loop = {}, QEventLoop()

    def done(v):
        got["v"] = v
        loop.quit()
    view.page().runJavaScript(code, done)
    QTimer.singleShot(20000, loop.quit)
    loop.exec()
    return got.get("v")


# One measurement, taken in the SAME call as the ask before it: a globe
# drawn at the box it had before the ask shows up here as a canvas whose
# backing store disagrees with its box.
MEASURE = """(function () {
  function box(id) {
    var r = document.getElementById(id).getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, height: r.height};
  }
  /* what a click at the middle of an element actually lands on: a box can
     be in the right place and still be painted over */
  function hit(id) {
    var r = document.getElementById(id).getBoundingClientRect();
    var e = document.elementFromPoint((r.left + r.right) / 2,
                                      (r.top + r.bottom) / 2);
    return e ? (e.id || e.tagName) : null;
  }
  var pane = document.getElementById("earthpane");
  var cv = document.getElementById("earthcv"), cr = cv.getBoundingClientRect();
  return JSON.stringify({
    hitNow: hit("r-now"), hitPlay: hit("r-play"),
    pane: box("earthpane"), rail: box("rail"), where: box("where"),
    earth: box("earthwrap"), wind: box("wind"), card: box("card"),
    scroll: pane.scrollHeight - pane.clientHeight,
    overflow: getComputedStyle(pane).overflowY,
    eclipse: getComputedStyle(document.getElementById("eclipse")).display,
    canvas: [cv.width, cv.height],
    canvasBox: [Math.round(cr.width * devicePixelRatio),
                Math.round(cr.height * devicePixelRatio)]});
})()"""

view.load(QUrl.fromLocalFile(os.path.abspath(page)))
for _ in range(400):
    spin(50)
    if js("!!(window.FB_SKY && document.getElementById('wind').innerHTML)"):
        break
else:
    print("the page never came up")
    sys.exit(3)
spin(500)                  # the first frame, and the observers after it
print("COLUMN " + json.dumps([json.loads(js(a + ";" + MEASURE)) for a in asks]))
'''


def _column(page, asks, size=DOCKED):
    """Load `page` at `size` in an offscreen QtWebEngine, run each JS ask in
    turn on the one page, and return the column's boxes after each."""
    import sys
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    env.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    run = subprocess.run(
        [sys.executable, "-c", _COLUMN_DRIVER, str(page), str(size[0]),
         str(size[1]), json.dumps(asks)],
        capture_output=True, text=True, timeout=180, env=env)
    if run.returncode == 77:
        pytest.skip(run.stdout.strip())
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("COLUMN ")]
    assert run.returncode == 0 and lines, (run.returncode, run.stdout[-2000:],
                                           run.stderr[-2000:])
    return json.loads(lines[-1][len("COLUMN "):])


def _upstream(pay, observer):
    """A payload with a known L1 reading and the longest verdict the panel
    writes, so the column is measured at its tallest ordinary height rather
    than at whatever the feed happened to say on the day of the run."""
    pay = dict(pay)
    pay["observer"] = observer
    pay["wind"] = {"bz": 2.7, "bt": 5.2, "speed": 527.0, "density": 4.6,
                   "trend": 0.48, "lead_min": 43,
                   "measured": "16 Sep 2232Z", "arrives": "16 Sep 2315Z"}
    return pay


def test_the_upstream_panel_stays_in_its_column(tmp_path, sky_at):
    """Docked, all of the upstream panel is inside the column and above the
    rail without anything having to scroll, the card keeps a box to answer a
    click in, and dragging the pin off a named station does not move the
    globe under the pointer doing the dragging -- the observer line used to
    go from three rows to one on the first drag."""
    page = _emit_sky(tmp_path, _upstream(
        sky_at(SKY_SEP12),
        {"lat": 34.12, "lon": -84.85, "label": "KVPC (Cartersville Airport)"}))
    home, pin = _column(page, ["", "FB_SKY({lat: 64.13, lon: -21.9})"])
    for got in (home, pin):
        assert got["wind"]["bottom"] <= got["pane"]["bottom"] + 0.5, got
        assert got["pane"]["bottom"] <= got["rail"]["top"] + 0.5, got
        assert got["scroll"] <= 1, got
        assert got["overflow"] in ("auto", "scroll", "hidden"), got
        assert got["card"]["height"] >= 90, got
        assert got["canvas"] == got["canvasBox"], got
    assert pin["where"]["height"] == home["where"]["height"], (home, pin)
    assert pin["earth"] == home["earth"], (home, pin)


@pytest.mark.parametrize("size", [(1000, 600), (1060, 700), (1546, 520)])
def test_a_small_window_keeps_the_rail_clickable(tmp_path, sky_at, size):
    """Under 1080 px the page stacks the column under the sky, and the stack
    asked `main` for more height than a laptop-sized window has: the pane
    ran over the rail and a click on now or play landed on the globe and
    moved the observer. A short docked window is the other way in. Either
    way the column scrolls inside itself and the rail stays on top."""
    page = _emit_sky(tmp_path, _upstream(
        sky_at(SKY_SEP12),
        {"lat": 34.12, "lon": -84.85, "label": "KVPC (Cartersville Airport)"}))
    got, = _column(page, [""], size=size)
    assert got["pane"]["bottom"] <= got["rail"]["top"] + 0.5, got
    assert (got["hitNow"], got["hitPlay"]) == ("r-now", "r-play"), got
    assert got["card"]["height"] >= 90, got
    assert got["overflow"] in ("auto", "scroll"), got


def test_the_globe_gives_way_to_an_eclipse_note_and_stays_round(tmp_path,
                                                                sky_at):
    """The eclipse note takes its height from the globe, and it appears in
    the middle of a redraw. Drawn before the note was laid out, the earth
    kept the box it had a moment earlier and the browser squashed it into
    the new one -- on a paused page, for good."""
    page = _emit_sky(tmp_path, _upstream(
        sky_at(TSE_2027),
        {"lat": TOTALITY[0], "lon": TOTALITY[1], "label": "Luxor"}))
    before, during, after = _column(page, [
        "FB_SKY({t: %d})" % (TSE_T - 4 * 3600),
        "FB_SKY({t: %d})" % TSE_T,
        "FB_SKY({t: %d})" % (TSE_T - 4 * 3600)])
    assert (before["eclipse"], during["eclipse"], after["eclipse"]) == \
        ("none", "block", "none"), (before, during, after)
    assert during["earth"]["height"] < before["earth"]["height"], (before, during)
    for got in (before, during, after):
        assert got["canvas"] == got["canvasBox"], got
        assert got["pane"]["bottom"] <= got["rail"]["top"] + 0.5, got
        assert got["overflow"] in ("auto", "scroll", "hidden"), got


# ---------------------------------------------------------------------------
# WHAT A REDRAW COSTS. The sky redraws on every pointermove of a pan, up to
# ten times a second at the play rate, and fourteen times a second while an
# aurora is animating. Three things were paid for on those frames that could
# not have changed.
# ---------------------------------------------------------------------------
def test_the_sky_page_does_not_bake_the_state_lines(tmp_path, sky_at,
                                                    monkeypatch):
    """The small earth draws country lines only. BORDERS1 (4.7 MB of
    admin-1 polygons) was baked into every hourly build and read by
    nothing on the page."""
    import fb_space_sky
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    assert "BORDERS1" not in src, "the page reads the state lines now"
    pay = sky_at(SKY_SEP12)                 # before sky_payload is patched
    monkeypatch.setattr(fb_space_sky, "sky_payload", lambda *a, **k: pay)
    monkeypatch.setattr(fb_web_assets, "coastline_js", lambda: "var COAST=[];")
    monkeypatch.setattr(fb_web_assets, "sky_textures_js", lambda: "")
    monkeypatch.setattr(
        fb_web_assets, "borders_js",
        lambda: ("var BORDERS0 = [[[1,2],[3,4]]];"
                 "var BORDERS1 = [[[5,6,7],[8,9,10]]];"))
    html = open(fb_space_sky.emit(str(tmp_path)), encoding="utf-8").read()
    assert "var BORDERS0 = [[[1,2],[3,4]]];" in html
    assert "var BORDERS1 = [];" in html
    assert "[[5,6,7],[8,9,10]]" not in html


def _sky_with_coast(tmp_path, sky):
    """A sky whose earth has one coastline to stroke, near the observer."""
    import fb_web_assets
    coast = [[[float(x) for x in range(-95, -74)], [34.0] * 21]]
    out = os.path.join(str(tmp_path), "live_sky_coast.html")
    return fb_web_assets.bake(
        os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"), out, sky,
        "__FB_SKY_DATA__",
        assets={"__FB_COAST_JS__": "var COAST=%s;" % json.dumps(coast),
                "__FB_BORDERS_JS__": "var BORDERS0=[];var BORDERS1=[];",
                fb_web_assets.SKY_TEX_TOKEN: ""})


def test_turning_to_look_does_not_restroke_the_coast(tmp_path, sky_at):
    """drawEarth re-projected every coastline vertex (387k at 10 m) on every
    redraw -- about 35 ms of each pointermove of a pan -- for a globe that is
    turned to the observer and cannot change while only the camera moves.
    The lines are stroked once per observer and box and blitted; moving the
    pin strokes them again."""
    page = _sky_with_coast(tmp_path, dict(sky_at(SKY_SEP12), observer={
        "lat": 34.1, "lon": -84.8, "label": "home"}))
    got = _drive(page, """
    function lines(ops) { return ops.filter(o => o.op === 'lineTo').length; }
    function cache() {
      const b = r.ops('earthcv').filter(o => o.op === 'drawImage' &&
                                          o.args[0] && o.args[0]._ctx &&
                                          lines(o.args[0]._ctx.ops) > 0);
      return b.length ? b[b.length - 1].args[0] : null;
    }
    const c = cache();
    r.reset();
    r.window.FB_SKY({az: 40});
    const pan = {earth: lines(r.ops('earthcv')),
                 cache: c ? lines(c._ctx.ops) : -1,
                 blits: r.ops('earthcv').filter(o => o.op === 'drawImage')
                          .length};
    r.reset();
    r.window.FB_SKY({lat: 40.0, lon: -100.0});
    const moved = {earth: lines(r.ops('earthcv')),
                   cache: c ? lines(c._ctx.ops) : -1};
    console.log(JSON.stringify({found: !!c, pan: pan, moved: moved}));
    """)
    assert got["found"], "the earth never blitted a stroked coast layer: %r" % got
    assert got["pan"]["earth"] == 0 and got["pan"]["cache"] == 0, got
    assert got["pan"]["blits"] >= 1, got
    assert got["moved"]["cache"] > 0, "moving the pin did not restroke: %r" % got


def test_an_aurora_frame_is_not_a_full_frame_blur(tmp_path, sky_at):
    """Every animation tick drew the aurora onto the sky through a canvas
    blur filter: a full-frame Gaussian fourteen times a second, about half
    a core in offscreen QtWebEngine at the docked size. The still frame is
    blurred once, at half resolution, when the view changes, and a tick only
    masks it and scales it up."""
    base = sky_at(SKY_SEP12)
    pay = dict(base, aurora=_synthetic_oval(base["clock"]["now"]))
    page = _emit_sky(tmp_path, pay)
    got = _drive(page, """
    r.window.FB_SKY({t: %d, lat: 64.18, lon: -51.72, az: 0, alt: 25,
                     fov: 90, mode: 'horizon'});
    const ctx = r.el('skycv')._ctx, seen = [];
    let cur = ctx.filter;
    Object.defineProperty(ctx, 'filter', {
      get: function () { return cur; },
      set: function (v) { seen.push(String(v)); cur = v; }});
    r.reset();
    r.settle();                            /* the animation's next tick */
    const blits = r.ops('skycv').filter(o => o.op === 'drawImage' &&
      o.args[1] === 0 && o.args[2] === 0 && o.args[3] === 1280 &&
      o.args[4] === 760).length;
    console.log(JSON.stringify({blits: blits,
      blurs: seen.filter(v => v.indexOf('blur') >= 0)}));
    """ % base["clock"]["now"])
    assert got["blits"] >= 1, "the tick never drew the aurora: %r" % got
    assert got["blurs"] == [], got


def test_the_sky_page_carries_the_house_credit_in_its_data_bar():
    """Evan, 2026-09-22: "a black band in the dome astro product that shows
    the location, time/date, and anything else needed ... like the satellite
    and radar have". The sky draws its own strip along the foot of the view
    -- place, view, Sun state, the instant, then the credit -- and its copy
    of the credit has to match fb_banner.LITE_BRAND, which is what every
    other product's header row says."""
    import fb_banner
    import fb_web_assets
    src = open(os.path.join(fb_web_assets.WEB_DIR, "live_sky.html"),
               encoding="utf-8").read()
    assert 'id="databar"' in src, "the sky lost its data bar"
    assert 'var FB_CREDIT = "' + fb_banner.LITE_BRAND.replace(
        "·", "\\u00b7") + '";' in src, "the page's credit has drifted"
    # The strip takes its height out of the CANVAS rather than lying over it:
    # a band across the dome would cut the southern horizon off.
    assert "#sky canvas{height:calc(100% - var(--fbbar))}" in src
    # One line, and the credit is last on it.
    assert 'barWhen(T)).toUpperCase() +' in src
    assert '"  |  " + FB_CREDIT;' in src


# ---------------------------------------------------------------------------
# THE PIN TELLS THE APP WHERE IT IS, and there is a way back.
#
# Evan, 2026-09-23: a click on the earth moved the sky "while nothing in the
# sidebar changes. then, its almost (if not completely) impossible to get
# back to the original ICAO". The page now holds each move for the app to
# collect (FB_TAKE_OBS -- SpaceViewPanel._got_obs writes it into the Where
# box), names the moved spot in its own header, and offers ↩ <station>.
# Under the real engine, because it is a pointer gesture and a DOM rewrite.
# ---------------------------------------------------------------------------
_PAGE_DRIVER = r'''
import json, os, sys
try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView    # before QApplication
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import QUrl, QTimer, QEventLoop
except Exception as e:                                      # noqa: BLE001
    print("no QtWebEngine: %s" % e)
    sys.exit(77)

page, asks = sys.argv[1], json.loads(sys.argv[2])
app = QApplication(["fb-page"])
view = QWebEngineView()
view.resize(1546, 640)
view.show()


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def js(code):
    got, loop = {}, QEventLoop()

    def done(v):
        got["v"] = v
        loop.quit()
    view.page().runJavaScript(code, done)
    QTimer.singleShot(20000, loop.quit)
    loop.exec()
    return got.get("v")


view.load(QUrl.fromLocalFile(os.path.abspath(page)))
for _ in range(400):
    spin(50)
    if js("!!(window.FB_SKY && window.FB_TAKE_OBS)"):
        break
else:
    print("the page never came up")
    sys.exit(3)
spin(500)
print("PAGE " + json.dumps([json.loads(js(a)) for a in asks]))
'''

# A click on the earth: down and up at a point right of and above the pin
# (the pin is always at the globe's centre). setPointerCapture is stubbed
# because a synthetic pointer id is not one the engine will capture.
_EARTH_CLICK = """(function () {
  var el = document.getElementById('earthwrap');
  el.setPointerCapture = function () {};
  var r = document.getElementById('earthcv').getBoundingClientRect();
  var R = 0.42 * Math.min(r.width, r.height);
  var o = {clientX: r.left + r.width / 2 + 0.35 * R,
           clientY: r.top + r.height / 2 - 0.25 * R,
           pointerId: 1, bubbles: true};
  el.dispatchEvent(new PointerEvent('pointerdown', o));
  el.dispatchEvent(new PointerEvent('pointerup', o));
  return JSON.stringify({took: FB_TAKE_OBS(), again: FB_TAKE_OBS(),
    title: document.getElementById('h-title').textContent,
    back: (document.getElementById('obs-home') || {}).textContent || null});
})()"""

_GO_HOME = """(function () {
  document.getElementById('obs-home').click();
  return JSON.stringify({took: FB_TAKE_OBS(),
    title: document.getElementById('h-title').textContent,
    back: !!document.getElementById('obs-home')});
})()"""


def test_a_moved_pin_is_handed_to_the_app_and_can_go_home(tmp_path, sky_at):
    import sys
    pay = dict(sky_at(SKY_SEP12))
    pay["observer"] = {"lat": 34.12, "lon": -84.85,
                       "label": "KVPC (Cartersville Airport)"}
    page = _emit_sky(tmp_path, pay)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    env.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    run = subprocess.run(
        [sys.executable, "-c", _PAGE_DRIVER, str(page),
         json.dumps([_EARTH_CLICK, _GO_HOME])],
        capture_output=True, text=True, timeout=180, env=env)
    if run.returncode == 77:
        pytest.skip(run.stdout.strip())
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("PAGE ")]
    assert run.returncode == 0 and lines, (run.returncode, run.stdout[-2000:],
                                           run.stderr[-2000:])
    moved, home = json.loads(lines[-1][len("PAGE "):])

    took = moved["took"]
    assert took and not took["home"], moved
    # right of and above the pin: east and north of Cartersville
    assert took["lat"] > 34.12 + 1 and took["lon"] > -84.85 + 1, took
    assert moved["again"] is None, "one move was handed over twice"
    # the header names where the sky IS, and the way back names the station
    assert "KVPC" not in moved["title"] and "°N" in moved["title"], moved
    assert moved["back"] and "KVPC" in moved["back"], moved
    assert "Cartersville" not in moved["back"], "the link should be short"

    back = home["took"]
    assert back and back["home"], home
    assert abs(back["lat"] - 34.12) < 1e-3 and abs(back["lon"] + 84.85) < 1e-3
    assert "KVPC" in home["title"], home
    assert not home["back"], "the ↩ link outlived the trip home"

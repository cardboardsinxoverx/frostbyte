"""NEXRAD Level II (nexrad_l2) and its pane path (radar_nexrad --panel with
an L2 code).

WHAT THIS PINS, on a real volume cut small (engine/testdata/nexrad_l2_trim.ar2:
KMPX 2026-09-24 19:33:11, VCP 215, the metadata record plus a 12-degree
sector of the two 0.5 deg cuts; scripts/trim_l2_fixture.py made it):

1. Only the requested sweep and moment are decoded, into uint8 (uint16 for
   ZDR and PHI) codes on a regular azimuth grid, float32 on demand, with
   range-folded gates told apart from no data.
2. The cut comes from the VCP: reflectivity and the dual-pol moments from the
   surveillance cut, velocity and width from the Doppler cut, the nearest
   angle first; a tilt the VCP does not scan is no cut at all.
3. Only what is shown is fetched: a volume grows from its front and stops at
   the wanted cut's last record, whichever wire fills it (archive Range
   requests or the real-time chunks), and the two wires build the same file.
4. The pane path: Level II codes ride the Level III lane -- cache slots,
   frame times (the cut's own start), replay, and the reasons a loop is empty.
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
import ast
import os
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import nexrad_l2 as L

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "testdata", "nexrad_l2_trim.ar2")
VALID = datetime(2026, 9, 24, 19, 33, 11, tzinfo=timezone.utc)
ARCH_URL = f"{L.ARCHIVE}/2026/09/24/KMPX/KMPX20260924_193311_V06"


def _data():
    with open(FIXTURE, "rb") as f:
        return f.read()


def _records(data):
    """The fixture's records: header, then (metadata, cut 1, cut 2)."""
    out, o = [], L.VOL_HDR
    while o < len(data):
        n = abs(int.from_bytes(data[o:o + 4], "big", signed=True))
        out.append(data[o:o + 4 + n])
        o += 4 + n
    return data[:L.VOL_HDR], out


class _Resp:
    def __init__(self, status, body=b"", text=None):
        self.status_code = status
        self.content = body
        self.text = text if text is not None else body.decode("latin-1")

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]

    def close(self):
        pass


class _Wire:
    """A requests.Session stand-in: objects by URL (Range honored), S3
    listings by (base, prefix, delimiter, token). Logs every GET."""

    def __init__(self, files=None, listings=None):
        self.files = dict(files or {})
        self.listings = dict(listings or {})
        self.log = []

    def get(self, url, params=None, headers=None, stream=False, timeout=None):
        self.log.append((url, dict(params or {}), dict(headers or {})))
        if params:
            key = (url.rstrip("/"), params.get("prefix"),
                   params.get("delimiter"), params.get("continuation-token"))
            xml = self.listings.get(key)
            if xml is None:
                return _Resp(200, text="<ListBucketResult></ListBucketResult>")
            return _Resp(200, text=xml)
        body = self.files.get(url)
        if body is None:
            return _Resp(404)
        rng = (headers or {}).get("Range")
        if rng:
            start = int(rng.split("=")[1].rstrip("-"))
            if start >= len(body):
                return _Resp(416)
            return _Resp(206, body[start:])
        return _Resp(200, body)

    def fetched(self):
        return [u for u, p, _h in self.log if not p]


def _xml(keys=(), prefixes=(), token=None, prefix=""):
    parts = [f"<ListBucketResult><Prefix>{prefix}</Prefix>"]
    parts += [f"<Contents><Key>{k}</Key></Contents>" for k in keys]
    parts += [f"<CommonPrefixes><Prefix>{p}</Prefix></CommonPrefixes>"
              for p in prefixes]
    if token:
        parts.append(f"<NextContinuationToken>{token}</NextContinuationToken>")
    return "".join(parts) + "</ListBucketResult>"


# --- 0. codes --------------------------------------------------------------------
def test_a_level_ii_pick_is_one_code_that_carries_its_tilt():
    assert L.make_code("vel", 0.5) == "L2VEL@0.5"
    assert L.parse_code("L2VEL@0.5") == ("VEL", 0.5)
    assert L.parse_code("l2zdr@19.5") == ("ZDR", 19.5)
    assert L.with_tilt("L2RHO@0.5", 3.1) == "L2RHO@3.1"
    assert L.slug("L2KDP@12.0") == "L2KDP_E120"
    for bad in ("N0B", "L2", "L2XYZ@0.5", "L2REF", "L2REF@", "L2REF@abc", None):
        assert L.parse_code(bad) is None and not L.is_l2(bad)
    assert L.with_tilt("N0B", 3.1) == "N0B"
    assert set(L.MOMENTS) == set(L.MOMENT_TITLES)


# --- 1. decode ---------------------------------------------------------------------
def test_only_the_asked_moment_of_the_asked_cut_is_decoded():
    vol = L.Volume(path=FIXTURE)
    idx = vol.index()
    assert idx["vcp"] == 215 and len(idx["plan"]) == 20
    assert idx["cuts"]["1"]["m"] == ["REF", "ZDR", "PHI", "RHO", "CFP"]
    assert idx["cuts"]["2"]["m"] == ["REF", "VEL", "SW"]

    ref = vol.read_sweep("REF", 0.5)
    assert ref.el_num == 1 and ref.codes.dtype == np.uint8
    assert ref.shape == (720, 1832), "super-res rows, 460 km of 250 m gates"
    assert ref.az_spacing == 0.5 and ref.gate_km == 0.25
    assert ref.first_gate_km == pytest.approx(2.125)
    assert ref.resolution == "0.5° × 250 m"
    assert ref.tilt == pytest.approx(0.48, abs=0.01)     # the VCP's nominal
    assert 0.4 < ref.elevation < 0.7                      # what it measured
    # a 12-degree sector: 24 rows filled, on their own azimuth slots
    rows = np.flatnonzero(np.isfinite(ref.az))
    assert len(rows) == 24
    assert np.all((ref.az[rows] // 0.5).astype(int) == rows)
    v = ref.values()
    assert v.dtype == np.float32 and np.isnan(v[0]).all()
    assert np.nanmax(v) > 20.0 and np.nanmin(v) >= -32.0
    # the codes are the radar's: value = (code - offset) / scale
    k = np.argwhere(ref.codes > 1)[0]
    assert v[tuple(k)] == pytest.approx(
        (ref.codes[tuple(k)] - ref.offset) / ref.scale)

    zdr = vol.read_sweep("ZDR", 0.5)
    phi = vol.read_sweep("PHI", 0.5)
    assert zdr.codes.dtype == np.uint16 and phi.codes.dtype == np.uint16
    assert zdr.shape == phi.shape == (720, 1192)
    rho = vol.read_sweep("RHO", 0.5)
    assert rho.codes.dtype == np.uint8 and np.nanmax(rho.values()) < 1.1
    assert ref.nbytes < 2e6, "one sweep of one moment is a MB or two"


def test_velocity_comes_off_the_doppler_cut_with_its_folds_and_nyquist():
    vol = L.Volume(path=FIXTURE)
    vel = vol.read_sweep("VEL", 0.5)
    sw = vol.read_sweep("SW", 0.5)
    assert vel.el_num == sw.el_num == 2
    assert vel.unit == "m/s"
    assert vel.nyquist_ms == pytest.approx(24.09, abs=0.05)
    assert np.nanmax(np.abs(vel.values())) <= vel.nyquist_ms + 0.5
    fold = vel.fold()
    assert fold.sum() > 0, "the fixture has range-folded gates"
    assert np.isnan(vel.values()[fold]).all(), "a folded gate is no value..."
    assert (vel.codes[fold] == 1).all(), "...but it is not 'no data' either"
    assert vel.t0 > vol.read_sweep("REF", 0.5).t0, "the Doppler cut is second"


def test_kdp_is_derived_from_phi_where_the_rain_is():
    vol = L.Volume(path=FIXTURE)
    kdp = vol.read_sweep("KDP", 0.5)
    assert kdp.codes is None and kdp.data.dtype == np.float32
    assert "PHI" in kdp.derived
    got = kdp.values()
    assert np.isfinite(got).sum() > 1000
    assert np.nanmin(got) >= -2.0 and np.nanmax(got) <= 10.0
    # a clean ramp of 4 deg/km of PHI is 2 deg/km of KDP
    phi = np.tile(np.arange(200, dtype=np.float32) * 0.25 * 4.0, (3, 1))
    est = L.kdp_from_phi(phi, 0.25)
    assert np.nanmedian(est) == pytest.approx(2.0, abs=1e-3)
    # gates under the CC or dBZ floor are left out
    rho = np.full_like(phi, 0.5)
    assert np.isnan(L.kdp_from_phi(phi, 0.25, rho=rho)).all()


def test_a_decode_keeps_nothing_but_the_moment_asked_for(monkeypatch):
    seen = []
    real = L._decode

    def spy(buf, el, keep):
        radials = real(buf, el, keep)
        seen.append({m.decode() for r in radials for m in r.moments})
        return radials
    monkeypatch.setattr(L, "_decode", spy)
    L.Volume(path=FIXTURE).read_sweep("VEL", 0.5)
    L.Volume(path=FIXTURE).read_sweep("KDP", 0.5)
    assert seen == [{"VEL"}, {"PHI", "RHO", "REF"}]


# --- 2. which cut ------------------------------------------------------------------
def _idx(plan, cuts=None):
    return {"plan": [list(p) for p in plan], "cuts": cuts or {}, "vcp": 0}


def test_the_moment_picks_its_cut_and_the_tilt_its_angle():
    sails = _idx([(0.48, "S"), (0.48, "D"), (0.88, "S"), (0.88, "D"),
                  (1.32, "S"), (1.32, "D"), (0.48, "S"), (0.48, "D"),
                  (1.8, "B"), (2.4, "B"), (6.4, "B")])
    assert L.choose_cut(sails, "REF", 0.5) == 1, "the first 0.5, not SAILS'"
    assert L.choose_cut(sails, "VEL", 0.5) == 2
    assert L.choose_cut(sails, "SW", 0.9) == 4
    assert L.choose_cut(sails, "ZDR", 1.3) == 5
    assert L.choose_cut(sails, "KDP", 0.5) == 1
    assert L.choose_cut(sails, "VEL", 1.8) == 9
    assert L.choose_cut(sails, "REF", 2.0) == 9, "nearest angle wins"
    assert L.choose_cut(sails, "RHO", 6.9) == 11
    assert L.choose_cut(sails, "REF", 19.5) is None, "not in this VCP"
    # A cut already seen answers by what it actually carries.
    seen = _idx([(0.48, "S"), (0.48, "D")],
                {"1": {"m": ["REF"], "a": 0.5}, "2": {"m": ["REF", "VEL"], "a": 0.5}})
    assert L.choose_cut(seen, "ZDR", 0.5) is None
    # No VCP in the metadata: the cuts seen decide.
    bare = {"plan": None, "cuts": {"1": {"m": ["REF", "ZDR"], "a": 0.52},
                                   "2": {"m": ["REF", "VEL", "SW"], "a": 0.53}}}
    assert L.choose_cut(bare, "VEL", 0.5) == 2
    assert L.choose_cut(bare, "REF", 0.5) == 1


def test_a_tilt_the_volume_does_not_hold_is_no_sweep():
    vol = L.Volume(path=FIXTURE)
    assert vol.read_sweep("REF", 0.9) is None, "in the VCP, not in the file"
    assert vol.read_sweep("REF", 25.0) is None
    assert [t[0] for t in vol.tilts()][:3] == [1, 2, 3]


# --- 3. fetch only what is shown ---------------------------------------------------
def test_a_cut_is_fetched_from_the_front_and_no_further(tmp_path):
    data = _data()
    hdr, recs = _records(data)
    wire = _Wire({ARCH_URL: data})
    ref = L.VolRef("KMPX", "KMPX20260924_193311", VALID, archive=ARCH_URL)
    vol = L.Volume(ref, root=str(tmp_path))
    sw = vol.read_sweep("REF", 0.5, session=wire)
    assert sw is not None and sw.el_num == 1
    assert os.path.getsize(vol.path) == len(hdr) + len(recs[0]) + len(recs[1])
    # The Doppler cut: one Range request from where the file ends.
    vel = vol.read_sweep("VEL", 0.5, session=wire)
    assert vel is not None and vel.el_num == 2
    assert wire.log[-1][2] == {"Range": f"bytes={os.path.getsize(vol.path) - len(recs[2])}-"}
    with open(vol.path, "rb") as f:
        assert f.read() == data
    # The index is on disk: another lane reads it and fetches nothing.
    n = len(wire.log)
    again = L.Volume(ref, root=str(tmp_path))
    assert again.index()["cuts"]["2"]["end"]
    assert again.read_sweep("SW", 0.5, session=wire) is not None
    assert len(wire.log) == n
    # A cut past the end of the file: the archive says so (416), once.
    assert again.read_sweep("REF", 0.9, session=wire) is None
    assert again.index()["complete"]
    n = len(wire.log)
    assert again.read_sweep("REF", 1.3, session=wire) is None
    assert len(wire.log) == n


def test_a_killed_fetch_is_trimmed_back_to_what_the_index_vouches_for(
        tmp_path):
    data = _data()
    wire = _Wire({ARCH_URL: data})
    ref = L.VolRef("KMPX", "KMPX20260924_193311", VALID, archive=ARCH_URL)
    vol = L.Volume(ref, root=str(tmp_path))
    vol.read_sweep("REF", 0.5, session=wire)
    with open(vol.path, "ab") as f:
        f.write(b"half a record")
    assert vol.read_sweep("VEL", 0.5, session=wire) is not None
    with open(vol.path, "rb") as f:
        assert f.read() == data


def _chunk_wire(data, upto=3, d="KMPX/308/"):
    hdr, recs = _records(data)
    stamp = "20260924-193311"
    bodies = [hdr + recs[0], recs[1], recs[2]]
    kinds = ["S", "I", "E"]
    keys = [f"{d}{stamp}-{i + 1:03d}-{kinds[i]}" for i in range(upto)]
    files = {f"{L.CHUNKS}/{k}": bodies[i] for i, k in enumerate(keys)}
    listings = {(L.CHUNKS, d, None, None): _xml(keys, prefix=d)}
    return _Wire(files, listings), keys


def test_the_live_volume_grows_chunk_by_chunk_into_the_same_file(tmp_path):
    data = _data()
    wire, keys = _chunk_wire(data)
    ref = L.VolRef("KMPX", "KMPX20260924_193311", VALID, chunk_dir="KMPX/308/")
    assert ref.live
    vol = L.Volume(ref, root=str(tmp_path))
    assert vol.read_sweep("REF", 0.5, session=wire) is not None
    assert [u.rsplit("/", 1)[1] for u in wire.fetched()] == \
        [k.rsplit("/", 1)[1] for k in keys[:2]], "the Doppler chunk waits"
    assert vol.read_sweep("VEL", 0.5, session=wire) is not None
    with open(vol.path, "rb") as f:
        assert f.read() == data, "chunks laid end to end ARE the archive file"
    assert vol.index()["complete"], "the E chunk closes the volume"


def test_a_cut_the_radar_has_not_finished_is_no_frame_yet(tmp_path):
    data = _data()
    wire, _keys = _chunk_wire(data, upto=2)
    ref = L.VolRef("KMPX", "KMPX20260924_193311", VALID, chunk_dir="KMPX/308/")
    vol = L.Volume(ref, root=str(tmp_path))
    assert vol.read_sweep("VEL", 0.5, session=wire) is None
    assert not vol.index()["complete"]
    # The radar gets there: the next ask finishes the file.
    wire2, _ = _chunk_wire(data)
    ref.chunk_keys = []
    assert vol.read_sweep("VEL", 0.5, session=wire2) is not None
    assert [u.rsplit("-", 1)[1] for u in wire2.fetched()] == ["E"]


# --- listing -------------------------------------------------------------------------
def test_the_archive_listing_keeps_volumes_and_follows_pages():
    day = datetime(2026, 9, 24, tzinfo=timezone.utc)
    pre = "2026/09/24/KMPX/"
    listings = {
        (L.ARCHIVE, pre, None, None): _xml(
            [pre + "KMPX20260924_000553_V06", pre + "KMPX20260924_000553_V06_MDM"],
            token="t2", prefix=pre),
        (L.ARCHIVE, pre, None, "t2"): _xml([pre + "KMPX20260924_001145_V06"],
                                           prefix=pre),
    }
    got = L.archive_volumes("kmpx", day, session=_Wire(listings=listings))
    assert [v.key for v in got] == ["KMPX20260924_000553", "KMPX20260924_001145"]
    assert got[0].archive == f"{L.ARCHIVE}/{pre}KMPX20260924_000553_V06"
    assert not got[0].live


def test_the_live_volume_is_the_end_of_the_run_before_the_long_gap():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    nums = list(range(1, 6)) + list(range(300, 320)) + list(range(400, 1000))
    listings = {(L.CHUNKS, "KMPX/", "/", None):
                _xml(prefixes=[f"KMPX/{n}/" for n in nums], prefix="KMPX/")}
    for n, age in ((5, 3), (4, 10), (319, 60 * 20), (318, 60 * 20 + 7)):
        t = now - timedelta(minutes=age)
        d = f"KMPX/{n}/"
        listings[(L.CHUNKS, d, None, None)] = _xml(
            [f"{d}{t:%Y%m%d-%H%M%S}-001-S", f"{d}{t:%Y%m%d-%H%M%S}-002-I"],
            prefix=d)
    wire = _Wire(listings=listings)
    got = L.live_volumes("KMPX", after=now - timedelta(minutes=12),
                         session=wire)
    assert [v.chunk_dir for v in got] == ["KMPX/4/", "KMPX/5/"]
    assert got[-1].key == f"KMPX{now - timedelta(minutes=3):%Y%m%d_%H%M%S}"
    assert len(got[-1].chunk_keys) == 2
    got = L.live_volumes("KMPX", after=now - timedelta(minutes=8),
                         session=_Wire(listings=listings))
    assert [v.chunk_dir for v in got] == ["KMPX/5/"]


def test_a_dead_bucket_is_not_an_empty_day():
    class Down(_Wire):
        def get(self, *a, **k):
            return _Resp(503)
    with pytest.raises(L.L2Unreachable):
        L.recent_volumes("KMPX", 4, session=Down())


# --- the cache ----------------------------------------------------------------------
def test_the_cache_keeps_a_loop_per_site_and_a_budget_overall(tmp_path,
                                                              monkeypatch):
    monkeypatch.setattr(L, "KEEP_PER_SITE", 3)
    for site, n in (("KMPX", 5), ("KFFC", 2)):
        d = tmp_path / site
        d.mkdir()
        for i in range(n):
            (d / f"{site}20260924_0{i}0000").write_bytes(b"x" * 1000)
            (d / f"{site}20260924_0{i}0000.json").write_text("{}")
    L.prune("KMPX", protect={"KMPX20260924_000000"}, root=str(tmp_path))
    left = sorted(p.name for p in (tmp_path / "KMPX").iterdir()
                  if not p.name.endswith(".json"))
    assert left == ["KMPX20260924_000000", "KMPX20260924_020000",
                    "KMPX20260924_030000", "KMPX20260924_040000"]
    monkeypatch.setattr(L, "CACHE_BUDGET_MB", 0.0035)
    L.prune("KMPX", root=str(tmp_path))
    everything = sorted(p.name for p in tmp_path.glob("*/K*")
                        if not p.name.endswith(".json"))
    assert everything == ["KMPX20260924_020000", "KMPX20260924_030000",
                          "KMPX20260924_040000"], "oldest first, any site"


# --- 4. the pane path (radar_nexrad) ---------------------------------------------------
def test_level_ii_codes_are_products_of_the_renderer():
    import radar_nexrad as rn
    assert rn.known_code("L2VEL@0.5") and not rn.known_code("L2VEL")
    # Every code the grammar knows -- the moments, and the analysis products
    # made from them (nexrad_l2_analysis) -- has a row, and nothing else.
    names = L.MOMENTS + L.SWEEP_PRODUCTS + L.VOLUME_PRODUCTS
    for m, (_label, _unit, key) in rn.L2_PRODUCTS.items():
        assert m in names
        st = rn.product_style(L.make_code(m, 0.5))
        assert st["cmap"] is not None and key in rn.THRESHOLD_KEYS
    assert set(rn.L2_PRODUCTS) == set(names)
    p = rn.panel_frame_path("KMPX", "L2VEL@0.5", VALID, True, view_km=300,
                            overlay=True, vector_map=True,
                            stamp="20260924_193311")
    assert os.path.basename(p).startswith("kmpx_l2vel_e005_20260924_193311_w")
    assert "_kt_bv" in p and "_rf2" in p and "@" not in p
    assert os.path.basename(os.path.dirname(p)) == "L2VEL_E005"


def test_a_sweep_reads_like_a_level_iii_scan():
    import radar_nexrad as rn
    sw = L.Volume(path=FIXTURE).read_sweep("VEL", 0.5)
    d = rn.l2_decoded(sw)
    assert d["kind"] == "radial" and d["valid"] == sw.t0
    assert len(d["az"]) == 721 and len(d["rng"]) == 1193
    assert np.nanmax(np.abs(d["data"])) == pytest.approx(
        np.nanmax(np.abs(sw.values())) * rn.MS_TO_KT, rel=1e-4), "knots"
    assert d["rf"] is not None and d["rf"].sum() == sw.fold().sum()
    assert d["vcp"] == 215 and d["op_mode"] == 2
    assert "0.5° × 250 m" in d["bar"] and "Vn 47 kt" in d["bar"]


def test_a_level_ii_frame_renders(tmp_path):
    import radar_nexrad as rn
    job = rn.L2Job(L.Volume(path=FIXTURE), "REF", 0.5)
    out = tmp_path / "f.png"
    rn.render_ppi(job, "KMPX", "L2REF@0.5", str(out), wwa=False,
                  counties=False, dpi=30, view_km=300.0)
    assert out.exists() and out.stat().st_size > 0


def _l2_panel_rig(monkeypatch, tmp_path, code):
    import radar_nexrad as rn
    data = _data()
    wire = _Wire({ARCH_URL: data})
    ref = L.VolRef("KMPX", "KMPX20260924_193311", VALID, archive=ARCH_URL)
    monkeypatch.setattr(L, "recent_volumes", lambda icao, n, **k: [
        L.VolRef(ref.icao, ref.key, ref.valid, archive=ref.archive)])
    monkeypatch.setattr(L, "_session", lambda: wire)
    monkeypatch.setattr(L, "cache_root", lambda: str(tmp_path / "vol"))
    monkeypatch.setattr(rn, "panel_dir", lambda i, c: str(tmp_path))
    monkeypatch.setattr(rn, "_HAVE_WWA", False)
    drawn = []

    def fake_render(src, icao, c, out, **kw):
        d = rn.decode_source(src)
        drawn.append((c, d.get("valid")))
        with open(out, "wb") as f:
            f.write(b"png")
    monkeypatch.setattr(rn, "render_ppi", fake_render)
    return rn, wire, drawn


def test_the_panel_speaks_level_ii_frames_at_their_cuts_own_time(
        monkeypatch, tmp_path, capsys):
    rn, wire, drawn = _l2_panel_rig(monkeypatch, tmp_path, "L2VEL@0.5")
    assert rn.panel("KMPX", "L2VEL@0.5", 24, wwa=False) == 1
    lines = capsys.readouterr().out.splitlines()
    frames = [ln.split(" ", 2) for ln in lines if ln.startswith("PANEL_FRAME")]
    vel_t0 = L.Volume(path=FIXTURE).read_sweep("VEL", 0.5).t0
    assert len(frames) == 1 and frames[0][1] == vel_t0.isoformat()
    assert drawn == [("L2VEL@0.5", vel_t0)]
    assert lines[-1] == "PANEL_DONE 1"
    # Replayed from the cache: the same time, nothing fetched or drawn.
    n = len(wire.log)
    assert rn.panel("KMPX", "L2VEL@0.5", 24, wwa=False) == 1
    again = [ln.split(" ", 2) for ln in capsys.readouterr().out.splitlines()
             if ln.startswith("PANEL_FRAME")]
    assert again == frames and len(wire.log) == n and len(drawn) == 1


def test_a_tilt_above_the_vcp_says_so(monkeypatch, tmp_path, capsys):
    rn, _wire, drawn = _l2_panel_rig(monkeypatch, tmp_path, "L2REF@25.0")
    assert rn.panel("KMPX", "L2REF@25.0", 24, wwa=False) == 0
    out = capsys.readouterr().out
    assert "PANEL_ERROR no 25° cut in KMPX's recent volumes — VCP 215 tops " \
           "out at 19.5°" in out
    assert drawn == []


def test_the_cli_takes_a_bare_moment_with_a_tilt(monkeypatch):
    import radar_nexrad as rn
    got = []
    monkeypatch.setattr(rn, "panel", lambda icao, code, n, **k: got.append(code))
    assert rn.main(["KMPX", "L2VEL", "--tilt", "1.3", "--panel"]) == 0
    assert rn.main(["KMPX", "L2ZDR@0.5", "--tilt", "3.1", "--panel"]) == 0
    assert got == ["L2VEL@1.3", "L2ZDR@3.1"]
    with pytest.raises(SystemExit):
        rn.main(["KMPX", "L2QQQ@0.5"])
    with pytest.raises(SystemExit):
        rn.main(["KMPX", "L2REF@0.5", "--animate"])


# --- nexrad_tools: the pane's side buttons and the catch-up probe ------------------
def test_the_side_buttons_know_level_ii():
    import nexrad_tools as nt
    title, text = nt.product_note("L2RHO@1.3")
    assert title == "Level II Correlation Coefficient" and "AWS" in text
    for m in L.MOMENTS:
        assert nt.product_note(f"L2{m}@0.5")[0].startswith("Level II ")
    assert nt.cod_link("KMPX", "L2REF@0.5") is None, "COD is Level III only"
    assert "@" not in nt.save_name("KMPX", "L2VEL@0.5-N0B", 24, "gif", VALID)


def test_the_catch_up_probe_asks_the_level_ii_bucket(monkeypatch):
    import nexrad_tools as nt
    monkeypatch.setattr(L, "newest_volume", lambda icao, now=None: VALID)
    assert nt.newest_scan("KMPX", "L2VEL@0.5") == VALID


# --- the rail's copy of the tables ------------------------------------------------------
def _gui_constants(*names):
    src = os.path.join(_fb_root, "frostbyte_gui.py")
    with open(src, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id in names:
                    out[t.id] = ast.literal_eval(node.value)
    return out


def test_the_rail_offers_every_moment_and_tilt_the_engine_knows():
    import radar_nexrad as rn
    got = _gui_constants("NEXRAD_L2_MOMENTS", "NEXRAD_L2_TILTS",
                         "_NEXRAD_L2_FAMILY")
    assert [m for m, _b in got["NEXRAD_L2_MOMENTS"]] == list(L.MOMENTS)
    assert got["NEXRAD_L2_TILTS"] == L.TILTS
    for m, fam in got["_NEXRAD_L2_FAMILY"].items():
        assert rn.L2_PRODUCTS[m][2] == fam, m


# --- 5. SAILS: every pass of the tilt is a frame (Evan, 2026-09-30) --------
SAILS_PLAN = [[0.48, "S"], [0.48, "D"], [0.88, "S"], [0.88, "D"],
              [1.27, "S"], [1.27, "D"], [1.8, "B"], [2.4, "B"], [3.1, "B"],
              [0.48, "S"], [0.48, "D"], [4.0, "B"]]


def test_tilt_cuts_are_every_pass_of_the_tilt():
    """Velocity at 0.5 in a SAILS volume is two cuts, and three more with
    MESO-SAILS; reflectivity is the surveillance half of each; a tilt the
    radar makes once is one."""
    idx = {"plan": SAILS_PLAN, "cuts": {}}
    assert L.tilt_cuts(idx, "VEL", 0.5) == [2, 11]
    assert L.tilt_cuts(idx, "REF", 0.5) == [1, 10]
    assert L.tilt_cuts(idx, "VEL", 0.9) == [4]
    assert L.tilt_cuts(idx, "VEL", 25.0) == []
    meso = {"plan": SAILS_PLAN[:6] + [[0.48, "S"], [0.48, "D"]]
            + SAILS_PLAN[6:9] + [[0.48, "S"], [0.48, "D"]], "cuts": {}}
    assert L.tilt_cuts(meso, "VEL", 0.5) == [2, 8, 13]
    # A cut already read that turned out not to carry the moment is left out.
    seen = {"plan": SAILS_PLAN, "cuts": {"11": {"a": 0.48, "m": ["REF"],
                                                "end": True}}}
    assert L.tilt_cuts(seen, "VEL", 0.5) == [2]


def test_every_sails_pass_is_a_frame_and_a_live_one_comes_next_time(
        monkeypatch, tmp_path, capsys):
    """Level III sends each 0.5 pass as its own N0B; a Level II loop that
    drew one frame a volume ran at half their pace. Now: a frame a pass,
    the first pass keeping the volume's old cache slot, a pass the radar
    has not made yet drawn by the next catch-up, and a loop of n frames
    fetching only the volumes that hold n passes."""
    import radar_nexrad as rn
    from datetime import timedelta
    refs = [L.VolRef("KAMA", f"KAMA20260930_01{m:02d}00",
                     VALID.replace(hour=1, minute=m))
            for m in (0, 6, 12, 18)]
    progress = {r.key: len(SAILS_PLAN) for r in refs}
    progress[refs[-1].key] = 6            # the live one: before its SAILS pass
    store = {}

    def idx_for(ref):
        cuts = {}
        for el in range(1, progress[ref.key] + 1):
            a, k = SAILS_PLAN[el - 1]
            cuts[str(el)] = {"a": a, "end": True,
                             "m": ["REF", "VEL", "SW"] if k in "DB"
                             else ["REF", "RHO"],
                             "t0": (ref.valid + timedelta(seconds=25 * el)
                                    ).timestamp() * 1000.0}
        return {"plan": SAILS_PLAN, "cuts": cuts,
                "complete": progress[ref.key] == len(SAILS_PLAN)}
    fetched = []

    class Vol:
        def __init__(self, ref):
            self.ref, self.path = ref, str(tmp_path / ref.key)

        def index(self, reload=False):
            return store.get(self.ref.key, {"cuts": {}})

        def ensure_cut(self, moment, tilt, session=None):
            fetched.append(self.ref.key)
            store[self.ref.key] = idx_for(self.ref)
            return L.choose_cut(store[self.ref.key], moment, tilt), \
                store[self.ref.key]

        def fetch(self, stop=None, session=None):
            store[self.ref.key] = idx_for(self.ref)
            return store[self.ref.key]
    monkeypatch.setattr(L, "Volume", Vol)
    monkeypatch.setattr(L, "recent_volumes", lambda icao, n, **k: list(refs))
    monkeypatch.setattr(L, "prune", lambda *a, **k: None)
    monkeypatch.setattr(rn, "panel_dir", lambda i, c: str(tmp_path))
    monkeypatch.setattr(rn, "_HAVE_WWA", False)
    drawn = []

    def fake_render(src, icao, c, out, **kw):
        drawn.append((src.volume.ref.key[-4:], src.el))
        with open(out, "wb") as f:
            f.write(b"png")
    monkeypatch.setattr(rn, "render_ppi", fake_render)

    def spoken():
        return [ln.split(" ", 2) for ln in capsys.readouterr().out.splitlines()
                if ln.startswith("PANEL_FRAME")]

    assert rn.panel("KAMA", "L2VEL@0.5", 24, wwa=False, view_km=300) == 7
    frames = spoken()
    assert sorted(drawn) == [("0000", 2), ("0000", 11), ("0600", 2),
                             ("0600", 11), ("1200", 2), ("1200", 11),
                             ("1800", 2)]
    times = sorted(f[1] for f in frames)
    assert times[-1] == (refs[-1].valid + timedelta(seconds=50)).isoformat()
    names = sorted(os.path.basename(f[2]) for f in frames)
    assert sum("_c11_" in n for n in names) == 3
    first = refs[-1].valid.strftime("%Y%m%d_%H%M%S")
    assert any(n.startswith(f"kama_l2vel_e005_{first}_nw") for n in names), \
        "the first pass keeps the volume's own slot"
    # The live volume reaches its SAILS pass: only that is drawn.
    progress[refs[-1].key] = len(SAILS_PLAN)
    drawn.clear()
    assert rn.panel("KAMA", "L2VEL@0.5", 24, wwa=False, view_km=300) == 8
    assert drawn == [("1800", 11)]
    assert len(spoken()) == 8
    # Two frames are two passes: one volume and the one the radar is on.
    fetched.clear()
    drawn.clear()
    store.clear()
    assert rn.panel("KAMA", "L2VEL@0.5", 2, wwa=False, view_km=300) >= 2
    assert set(fetched) <= {refs[-1].key, refs[-2].key, refs[-3].key}

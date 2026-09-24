"""The MRMS severe-weather products: names, colortables, units, and the
gzip-on-disk / float32 decode path they all ride.

Offline throughout. The grids are a few cells, built here: a hand-assembled
PNG section for the decoder, and (when eccodes can write PNG packing) a real
tiny GRIB2 message gzipped the way NCEP publishes it.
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
import gzip
import io
import os

import numpy as np
import pytest

import radar_mrms as rm


def _rgba(hexc):
    h = hexc.lstrip('#')
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)


# --- the product table ---------------------------------------------------
def test_every_severe_product_has_a_title_a_table_and_a_short_name():
    fams = set(rm._SEVERE_TABLES) | {'dbz'}
    aliased = set(rm.PRODUCT_ALIASES.values())
    for name, (title, family, domains) in rm.SEVERE_PRODUCTS.items():
        assert rm.PRODUCT_TITLE[name] == title
        assert family in fams, name
        assert rm.product_family(name) == family
        assert "" in domains, f"{name} must at least be a CONUS product"
        assert name in aliased, f"{name} has no short --product alias"


def test_the_requested_products_are_all_there():
    """The backlog's list, spelled the way the NCEP directory spells it."""
    want = {"RotationTrack30min", "RotationTrack60min", "RotationTrack1440min",
            "RotationTrackML30min", "RotationTrackML60min",
            "RotationTrackML1440min", "MESH", "MESH_Max_60min",
            "MESH_Max_1440min", "EchoTop_18", "EchoTop_30", "EchoTop_50",
            "EchoTop_60", "Reflectivity_-10C", "VIL_Density",
            "LightningProbabilityNext30minGrid",
            "NLDN_CG_001min_AvgDensity", "NLDN_CG_005min_AvgDensity",
            "NLDN_CG_015min_AvgDensity", "NLDN_CG_030min_AvgDensity"}
    assert want <= set(rm.SEVERE_PRODUCTS)
    # The name without "Grid" is what a reader would type; it still resolves.
    assert (rm._resolve_product("LightningProbabilityNext30min")
            == "LightningProbabilityNext30minGrid")


def test_tables_are_well_formed():
    for fam, t in rm._SEVERE_TABLES.items():
        b = t['bounds']
        assert list(b) == sorted(b) and len(set(b)) == len(b), fam
        assert len(t['colors']) == len(b) - 1, fam
        assert all(b[0] <= tk <= b[-1] for tk in t['ticks']), fam


def test_old_products_keep_their_old_look():
    """Reflectivity and QPE go through the same table code now; their
    colortables and floors must not have moved."""
    s = rm._product_style('reflectivity')
    assert s['bounds'] == rm._DBZ_BOUNDS and s['mask_below'] == 5.0
    assert s['cbar_label'] == 'Base Reflectivity (dBZ)'
    q = rm._product_style('qpe24h')
    assert q['bounds'] == rm._QPE_BOUNDS and q['mask_below'] == 0.01
    _b, table, scale = rm._panel_palette(rm.DEFAULT_PRODUCT)
    assert len(table) == len(rm._DBZ_COLORS) + 2 and scale == 1.0
    _b, table, scale = rm._panel_palette('MultiSensor_QPE_01H_Pass2')
    assert len(table) == len(rm._QPE_COLORS) + 1
    assert scale == pytest.approx(0.0393701)


def test_minus_10c_reflectivity_is_dbz_but_says_what_it_is():
    s = rm._product_style('refl-10c')
    assert s['bounds'] == rm._DBZ_BOUNDS
    assert '-10' in s['cbar_label']


# --- listings: the filename pattern --------------------------------------
@pytest.mark.parametrize("product,name", [
    ("MESH", "MRMS_MESH_00.50_20260924-191837.grib2.gz"),
    ("MESH_Max_60min", "MRMS_MESH_Max_60min_00.50_20260924-191800.grib2.gz"),
    ("Reflectivity_-10C", "MRMS_Reflectivity_-10C_00.50_20260924-191639.grib2.gz"),
    ("LightningProbabilityNext30minGrid",
     "MRMS_LightningProbabilityNext30minGrid_scale_1_20260924-191639.grib2.gz"),
    ("NLDN_CG_005min_AvgDensity",
     "MRMS_NLDN_CG_005min_AvgDensity_00.00_20260924-191700.grib2.gz"),
    ("RotationTrackML60min", "MRMS_RotationTrackML60min_00.50_20260924-191800.grib2.gz"),
])
def test_listing_pattern_finds_real_filenames(product, name):
    import re
    assert re.findall(rm._file_re(product), f'<a href="{name}">{name}</a>') \
        == [name, name]
    assert rm._parse_valid_time(name) is not None


def test_listing_pattern_does_not_cross_products():
    """MESH's pattern must not pick up MESH_Max_60min's files, nor the low
    level rotation track the mid-level one's, in a shared listing."""
    import re
    page = ("MRMS_MESH_Max_60min_00.50_20260924-191800.grib2.gz "
            "MRMS_RotationTrackML60min_00.50_20260924-191800.grib2.gz")
    assert re.findall(rm._file_re("MESH"), page) == []
    assert re.findall(rm._file_re("RotationTrack60min"), page) == []


def test_products_are_refused_off_their_domains():
    with pytest.raises(ValueError, match="not published for ALASKA"):
        rm.check_product_domain("rot60", "ALASKA")
    with pytest.raises(ValueError, match="not published for GUAM"):
        rm.check_product_domain("nldn5", "GUAM")
    with pytest.raises(ValueError):
        rm._product_base("ltgprob30", "HAWAII")
    rm.check_product_domain("mesh", "GUAM")                      # published
    rm.check_product_domain("rot60", "HAWAII")
    rm.check_product_domain(rm.DEFAULT_PRODUCT, "ALASKA")        # unlisted: pass
    assert rm._product_base(rm._resolve_product("nldn5"), "").endswith(
        "/NLDN_CG_005min_AvgDensity/")


def test_only_surface_precip_is_winterized():
    assert rm._winterizable(rm.DEFAULT_PRODUCT)
    assert rm._winterizable('qpe24h')
    for p in rm.SEVERE_PRODUCTS:
        assert not rm._winterizable(p), p


# --- colors and units on a tiny grid -------------------------------------
def test_sentinels_and_empty_cells_are_transparent():
    """-1 (no echo), -3 (no coverage), -99900 (lightning prob missing), 0
    (a rotation track's empty cell) and NaN must all draw nothing."""
    field = np.array([[-1.0, -3.0, -99900.0, 0.0, np.nan]], dtype='float32')
    for p in rm.SEVERE_PRODUCTS:
        assert not rm.colorize_field(field, p)[..., 3].any(), p


def test_mesh_is_binned_in_inches():
    b = rm._SEVERE_TABLES['mesh']
    rgba = rm.colorize_field(np.array([[25.4, 44.45, 5.0]], dtype='float32'),
                             'MESH_Max_60min')
    assert tuple(rgba[0, 0]) == _rgba(b['colors'][b['bounds'].index(1.00)])
    assert tuple(rgba[0, 1]) == _rgba(b['colors'][b['bounds'].index(1.75)])
    assert rgba[0, 2, 3] == 0                     # 0.2" -- under the floor
    assert rm._product_style('mesh')['transform'](np.float32(25.4)) \
        == pytest.approx(1.0, abs=1e-4)


def test_echo_tops_are_binned_in_kft():
    b = rm._SEVERE_TABLES['echotop']
    km = np.array([[35.0 / 3.28084 + 0.01, 1.0, 30.0]], dtype='float32')
    rgba = rm.colorize_field(km, 'EchoTop_50')
    assert tuple(rgba[0, 0]) == _rgba(b['colors'][b['bounds'].index(35)])
    assert rgba[0, 1, 3] == 0                    # 3.3 kft -- under the floor
    assert tuple(rgba[0, 2]) == _rgba(b['over'])  # 98 kft -- off the top


def test_rotation_floor_and_over():
    b = rm._SEVERE_TABLES['rotation']
    rgba = rm.colorize_field(np.array([[3.0, 4.0, 60.0]], dtype='float32'),
                             'RotationTrack60min')
    assert rgba[0, 0, 3] == 0
    assert tuple(rgba[0, 1]) == _rgba(b['colors'][0])
    assert tuple(rgba[0, 2]) == _rgba(b['over'])


def test_panel_and_rendered_frame_share_one_colortable():
    """The PNG and the panel preview of the same field must match bin for
    bin -- the rendered cmap's colors ARE the panel table's rows."""
    from matplotlib.colors import to_rgba
    for p in rm.SEVERE_PRODUCTS:
        s = rm._product_style(p)
        _b, table, _sc = rm._panel_palette(p)
        for i in range(s['cmap'].N):
            want = tuple(round(c * 255) for c in to_rgba(s['cmap'].colors[i]))
            assert tuple(table[i + 1]) == want, (p, i)
        assert tuple(table[-1]) == tuple(
            round(c * 255) for c in s['cmap'].get_over()), p


# --- the float32 PNG decoder ----------------------------------------------
def _png_bytes(codes, mode):
    from PIL import Image
    buf = io.BytesIO()
    if mode == 'RGB':
        c = codes.astype('uint32')
        px = np.stack([(c >> 16) & 255, (c >> 8) & 255, c & 255],
                      axis=-1).astype('uint8')
        Image.fromarray(px, 'RGB').save(buf, 'PNG')
    elif mode == 'I;16':
        Image.fromarray(codes.astype('uint16')).save(buf, 'PNG')
    else:
        Image.fromarray(codes.astype('uint8'), 'L').save(buf, 'PNG')
    return buf.getvalue()


def _fake_grib(png):
    """Section 0 (16 bytes), a filler section 1, section 7 holding `png`,
    and the 7777 trailer -- all _grib2_section walks."""
    sec1 = (21).to_bytes(4, 'big') + bytes([1]) + bytes(16)
    sec7 = (len(png) + 5).to_bytes(4, 'big') + bytes([7]) + png
    return b'GRIB' + bytes(12) + sec1 + sec7 + b'7777'


@pytest.mark.parametrize("mode,bits,ref,e,d,codes", [
    # VIL density style: 8-bit, R=-30, D=1 -> -3.0, -1.0, 0.0, 0.1, 2.9
    ('L', 8, -30.0, 0, 1, [0, 20, 30, 31, 59, 255]),
    # echo-top style: 16-bit, R=-3000, D=3
    ('I;16', 16, -3000.0, 0, 3, [0, 2000, 3000, 3500, 22000, 65535]),
    # lightning probability: 24-bit, R=-99900, D=0
    ('RGB', 24, -99900.0, 0, 0, [0, 99905, 99995, 99901, 16777215, 7]),
    # a binary scale factor, which no MRMS product uses today
    ('L', 8, 1.5, 2, 0, [0, 1, 2, 3, 250, 17]),
])
def test_png_decode_is_float32_and_matches_the_grib_formula(mode, bits, ref, e,
                                                            d, codes):
    codes = np.array(codes, dtype='int64').reshape(2, 3)
    msg = _fake_grib(_png_bytes(codes, mode))
    vals = rm._png_values(msg, codes.size, ref, e, d, bits)
    assert vals is not None and vals.dtype == np.float32
    want = ((ref + codes.reshape(-1).astype('float64') * 2.0 ** e)
            * 10.0 ** (-d)).astype('float32')
    assert np.array_equal(vals, want)


def test_png_decode_declines_the_wrong_size_or_no_png():
    codes = np.arange(6).reshape(2, 3)
    msg = _fake_grib(_png_bytes(codes, 'L'))
    assert rm._png_values(msg, 7, 0.0, 0, 0, 8) is None
    assert rm._png_values(_fake_grib(b'not a png'), 6, 0.0, 0, 0, 8) is None


# --- a real tiny GRIB2, gzipped as published ------------------------------
def _tiny_png_grib(tmp_path):
    """A 16x12 regular_ll PNG-packed GRIB2 (CONUS-like 0..360 longitudes,
    north-first), gzipped as NCEP publishes it -- or skip when this eccodes
    cannot write PNG packing. (16x12 is about the smallest eccodes' PNG
    encoder will write; below it libpng runs out of the buffer eccodes sizes.)
    bitsPerValue is pinned because eccodes otherwise picks 0 and writes a
    constant field; with it the encoder also picks a nonzero binary scale
    factor, so the decoder's 2^E term is exercised on a real message."""
    ec = pytest.importorskip("eccodes")
    ni, nj = 16, 12
    try:
        gid = ec.codes_grib_new_from_samples("regular_ll_sfc_grib2")
    except Exception as e:                                   # noqa: BLE001
        pytest.skip(f"no GRIB2 sample in this eccodes ({e})")
    try:
        for k, v in (("Ni", ni), ("Nj", nj),
                     ("latitudeOfFirstGridPointInDegrees", 40.11),
                     ("latitudeOfLastGridPointInDegrees", 40.0),
                     ("longitudeOfFirstGridPointInDegrees", 260.0),
                     ("longitudeOfLastGridPointInDegrees", 260.15),
                     ("iDirectionIncrementInDegrees", 0.01),
                     ("jDirectionIncrementInDegrees", 0.01),
                     ("jScansPositively", 0), ("iScansNegatively", 0)):
            ec.codes_set(gid, k, v)
        # Echo tops in km with the -3 / -1 sentinels mixed in.
        vals = np.round(np.linspace(0.0, 15.0, ni * nj), 2)
        vals[::7] = -3.0
        vals[3::11] = -1.0
        try:
            ec.codes_set(gid, "packingType", "grid_png")
            ec.codes_set(gid, "decimalScaleFactor", 2)
            ec.codes_set(gid, "bitsPerValue", 16)
            ec.codes_set_values(gid, vals)
        except Exception as e:                               # noqa: BLE001
            pytest.skip(f"eccodes cannot write PNG packing here ({e})")
        msg = ec.codes_get_message(gid)
    finally:
        ec.codes_release(gid)
    g2 = ec.codes_new_from_message(msg)
    try:
        if int(ec.codes_get(g2, "dataRepresentationTemplateNumber")) != 41:
            pytest.skip("eccodes did not write template 5.41")
        want = ec.codes_get_array(g2, "values").astype('float32')
    finally:
        ec.codes_release(g2)
    gz = tmp_path / "MRMS_EchoTop_18_00.50_20260924-191639.grib2.gz"
    gz.write_bytes(gzip.compress(msg))
    return gz, want.reshape(nj, ni)


def test_read_mrms_field_reads_the_gzip_as_published(tmp_path):
    gz, want = _tiny_png_grib(tmp_path)
    lon, lat, data, _v = rm.read_mrms_field(str(gz))
    assert data.dtype == np.float32 and data.shape == (12, 16)
    assert np.array_equal(data, want)
    assert lat[0] > lat[-1]                           # north first
    assert lon.min() >= -180 and lon[0] == pytest.approx(-100.0)
    # ...and nothing unzipped was left next to it.
    assert sorted(os.listdir(tmp_path)) == [gz.name]


def test_the_png_road_is_the_one_taken(tmp_path, monkeypatch):
    """With the fast decoder knocked out the numbers are the same; with it in
    place eccodes' double unpack is never asked for."""
    gz, want = _tiny_png_grib(tmp_path)
    import eccodes as ec
    real = ec.codes_get_array

    def spy(gid, key, *a, **k):
        assert key != 'values', "double-precision unpack used"
        return real(gid, key, *a, **k)
    monkeypatch.setattr(ec, "codes_get_array", spy)
    _lo, _la, data, _v = rm.read_mrms_field(str(gz))
    assert np.array_equal(data, want)
    monkeypatch.setattr(ec, "codes_get_array", real)
    monkeypatch.setattr(rm, "_png_values", lambda *a, **k: None)
    _lo, _la, data2, _v = rm.read_mrms_field(str(gz))
    assert np.array_equal(data2, want)


# --- the cache keeps the .gz ----------------------------------------------
class _Resp:
    def __init__(self, body):
        self.raw = io.BytesIO(body)

    def raise_for_status(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_download_keeps_gzip_on_disk_and_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(rm.tempfile, "gettempdir", lambda: str(tmp_path))
    body = gzip.compress(b"GRIB" + bytes(200))
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        return _Resp(body)
    monkeypatch.setattr(rm.requests, "get", fake_get)
    url = ("https://mrms.ncep.noaa.gov/data/2D/MESH/"
           "MRMS_MESH_00.50_20260924-191837.grib2.gz")
    p = rm.download_and_unzip(url)
    assert p.endswith(".grib2.gz")
    with open(p, 'rb') as f:
        assert f.read() == body                    # stored as published
    assert rm.download_and_unzip(url) == p and len(calls) == 1   # cache hit
    assert [n for n in os.listdir(tmp_path) if ".part" in n] == []


def test_a_cut_off_download_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(rm.tempfile, "gettempdir", lambda: str(tmp_path))
    body = gzip.compress(b"GRIB" + os.urandom(4000))[:-40]
    monkeypatch.setattr(rm.requests, "get", lambda url, **kw: _Resp(body))
    url = ("https://mrms.ncep.noaa.gov/data/2D/VIL_Density/"
           "MRMS_VIL_Density_00.50_20260924-191837.grib2.gz")
    with pytest.raises(Exception):
        rm.download_and_unzip(url)
    assert os.listdir(tmp_path) == []


# --- rendering: the 0.005-degree grids pool, the rest do not --------------
def test_render_budget_only_pools_the_half_km_grids():
    """Every 0.01-degree region crop renders untouched; the 0.005-degree
    rotation tracks over the same box do not fit and pool."""
    for region, (lo0, lo1, la0, la1, _d) in rm.REGIONS.items():
        cells = (round((lo1 - lo0) / 0.01) + 1) * (round((la1 - la0) / 0.01) + 1)
        assert cells <= rm.RENDER_MAX_PX, region
    lo0, lo1, la0, la1, _d = rm.REGIONS["conus"]
    half_km = (round((lo1 - lo0) / 0.005) + 1) * (round((la1 - la0) / 0.005) + 1)
    assert half_km > rm.RENDER_MAX_PX


def test_pooling_keeps_a_thin_swath_at_its_peak():
    rot = np.zeros((40, 60), dtype='float32')
    rot[7, 11] = 42.0                            # one cell of a track
    lon = np.linspace(-100.0, -99.4, 60)
    lat = np.linspace(40.0, 39.6, 40)
    _lo, _la, pooled = rm._pool_to_budget(lon, lat, rot, max_px=600)
    assert pooled.size <= 600 and pooled.max() == 42.0

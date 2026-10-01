"""The HREF on the Charts page (forecast_maps 'href', 2026-09-24): NCEP's own
ensemble products read one .idx record at a time. The index lines below are
copied from the live 12Z 2026-09-24 files. No network, no display."""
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
import datetime as dt

import numpy as np
import pytest

import forecast_maps as fm

RUN = dt.datetime(2026, 9, 24, 12, tzinfo=dt.timezone.utc)

# Verbatim excerpts of the four ensprod indexes (F12 and F24).
_IDX = {
    "mean.f12": """\
1:0:d=2026092412:CAPE:90-0 mb above ground:12 hour fcst:wt ens mean
2:408502:d=2026092412:CAPE:180-0 mb above ground:12 hour fcst:wt ens mean
4:1298464:d=2026092412:CIN:90-0 mb above ground:12 hour fcst:wt ens mean
8:3205526:d=2026092412:MSLET:mean sea level:12 hour fcst:wt ens mean
32:17258290:d=2026092412:TMP:2 m above ground:12 hour fcst:wt ens mean
33:17886920:d=2026092412:TMP:surface:12 hour fcst:wt ens mean
38:21028547:d=2026092412:DPT:2 m above ground:12 hour fcst:wt ens mean
39:21630033:d=2026092412:RH:700 mb:12 hour fcst:wt ens mean
""",
    "pmmn.f12": """\
1:0:d=2026092412:REFD:1000 m above ground:12 hour fcst:wt ens mean:process=193
3:686985:d=2026092412:REFC:entire atmosphere (considered as a single layer):12 hour fcst:wt ens mean:process=193
4:1071687:d=2026092412:RETOP:entire atmosphere (considered as a single layer):12 hour fcst:wt ens mean:process=193
7:2803282:d=2026092412:APCP:surface:11-12 hour acc fcst:wt ens mean:process=193
8:3139423:d=2026092412:APCP:surface:9-12 hour acc fcst:wt ens mean:process=193
""",
    "prob.f12": """\
8:2222797:d=2026092412:REFC:entire atmosphere (considered as a single layer):12 hour fcst:prob >30:prob fcst 0/10:Neighborhood Probability
9:2548800:d=2026092412:REFC:entire atmosphere (considered as a single layer):12 hour fcst:prob >40:prob fcst 0/10:Neighborhood Probability
10:2840016:d=2026092412:REFC:entire atmosphere (considered as a single layer):12 hour fcst:prob >50:prob fcst 0/10:Neighborhood Probability
16:4359620:d=2026092412:MXUPHL:5000-2000 m above ground:12 hour fcst:prob >25:prob fcst 0/10:Neighborhood Probability
17:4650608:d=2026092412:MXUPHL:5000-2000 m above ground:12 hour fcst:prob >75:prob fcst 0/10:Neighborhood Probability
18:4852871:d=2026092412:MXUPHL:5000-2000 m above ground:12 hour fcst:prob >150:prob fcst 0/10:Neighborhood Probability
20:5449153:d=2026092412:MAXUVV:400-1000 mb:12 hour fcst:prob >10:prob fcst 0/10
21:5663879:d=2026092412:MAXUVV:400-1000 mb:12 hour fcst:prob >20:prob fcst 0/10
50:14819980:d=2026092412:APCP:surface:11-12 hour acc fcst:prob >25.4:prob fcst 0/10:Neighborhood Probability
54:15740794:d=2026092412:APCP:surface:9-12 hour acc fcst:prob >25.4:prob fcst 0/10:Neighborhood Probability
59:16925235:d=2026092412:APCP:surface:6-12 hour acc fcst:prob >25.4:prob fcst 0/10:Neighborhood Probability
60:17196725:d=2026092412:APCP:surface:6-12 hour acc fcst:prob >50.8:prob fcst 0/10:Neighborhood Probability
79:21629053:d=2026092412:CFRZR:surface:12 hour fcst:prob >=1 <0:prob fcst 0/10
80:21818043:d=2026092412:CICEP:surface:12 hour fcst:prob >=1 <0:prob fcst 0/10
""",
    "prob.f24": """\
60:17196725:d=2026092400:APCP:surface:12-24 hour acc fcst:prob >76.2:prob fcst 0/10:Neighborhood Probability
61:17434223:d=2026092400:APCP:surface:18-24 hour acc fcst:prob >76.2:prob fcst 0/10:Neighborhood Probability
62:17652651:d=2026092400:APCP:surface:0-1 day acc fcst:prob >50.8:prob fcst 0/10:Neighborhood Probability
63:17854813:d=2026092400:APCP:surface:0-1 day acc fcst:prob >76.2:prob fcst 0/10:Neighborhood Probability
64:18161084:d=2026092400:APCP:surface:0-1 day acc fcst:prob >127:prob fcst 0/10:Neighborhood Probability
""",
}


class _R:
    def __init__(self, text=None, content=b""):
        self.text, self.content = text, content

    def raise_for_status(self):
        pass


@pytest.fixture
def road(monkeypatch):
    """The .idx road against the excerpts above: every URL it asks for and
    every byte range it takes."""
    asked, ranges = [], []

    def get(url, timeout=0, headers=None):
        asked.append(url)
        if url.endswith(".idx"):
            name = url.rsplit("/", 1)[1]            # href.t12z.conus.X.fNN...
            kind, fhr = name.split(".")[3], name.split(".")[4]
            return _R(text=_IDX.get(f"{kind}.{fhr}", ""))
        ranges.append((url.rsplit("/", 1)[1], headers["Range"]))
        return _R(content=b"GRIB")

    monkeypatch.setattr(fm.requests, "get", get)
    monkeypatch.setattr(fm, "_IDX_TEXT", {})
    monkeypatch.setattr(fm, "MODEL", "href")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "FHR", 12)
    return asked, ranges


def _params(cmd, fhr):
    """What _href_field hands the road for `cmd` at `fhr`."""
    if cmd in fm._HREF_FIELDS:
        file, var, level, w, _t = fm._HREF_FIELDS[cmd]
        thr = None
    else:
        var, level, thr, w, _nb, _t = fm._HREF_PROB[cmd]
        file = "prob"
    p = {"lev_" + level.replace(" ", "_"): "on", "var_" + var: "on"}
    if file != "mean":
        p["_file"] = file
    if thr:
        p["_extra_re"] = "^" + fm.re.escape("prob " + thr) + "(:|$)"
    if w:
        p["_time_re"] = fm._href_window_re(fhr, w)
    return p


def test_the_href_row_names_ncep_s_own_files():
    """No cycle folder, two-digit hours, no F00, and every chart one of its
    own commands."""
    md = fm.MODELS["href"]
    assert md["href_only"] and md["first_fhr"] == 1 and md["max_fhr"] == 48
    a = fm._nomads_path_args(RUN, 7)
    assert (md["pub"].format(**a) + md["file_tpl"].format(**a)
            == "https://nomads.ncep.noaa.gov/pub/data/nccf/com/href/prod/"
               "href.20260924/ensprod/href.t12z.conus.mean.f07.grib2")
    assert set(md["idx_alt"]) == {"pmmn", "lpmm", "avrg", "prob"}
    assert fm._HREF_CMDS <= set(fm.COMMANDS)
    assert not fm._HREF_CMDS & fm._ENS_ONLY_CMDS


@pytest.mark.parametrize("cmd,fhr,want", [
    ("hrefp_refc40", 12, ("prob", 2548800)),         # >40, not >30 or >50
    ("hrefp_uh75", 12, ("prob", 4650608)),
    ("hrefp_uvv20", 12, ("prob", 5663879)),          # no NP suffix on this one
    ("hrefp_fzra", 12, ("prob", 21629053)),          # 'prob >=1 <0'
    ("hrefp_qpf1h1", 12, ("prob", 14819980)),        # 11-12, not 9-12 or 6-12
    ("hrefp_qpf6h2", 12, ("prob", 17196725)),
    ("hrefp_qpf24h3", 24, ("prob", 17854813)),       # '0-1 day', not 12-24
    ("hrefrefc", 12, ("pmmn", 686985)),
    ("hrefpmm", 12, ("pmmn", 2803282)),              # the 1-h window
    ("hrefpmm3", 12, ("pmmn", 3139423)),             # ...and the 3-h one
    ("hreft2m", 12, ("mean", 17258290)),             # 2 m, not the skin
])
def test_each_chart_is_one_record_of_one_file(road, cmd, fhr, want):
    _asked, ranges = road
    fm.FHR = fhr
    fm._nomads_idx_blob(_params(cmd, fhr), fhr)
    assert len(ranges) == 1, ranges
    name, rng = ranges[0]
    assert f".conus.{want[0]}.f{fhr:02d}.grib2" in name
    assert rng.startswith(f"bytes={want[1]}-")


def test_the_mean_mslp_is_the_mslet_record(road):
    """_fetch_mslp_hpa asks for PRMSL; the HREF mean posts MSLET."""
    _asked, ranges = road
    fm._nomads_idx_blob({"lev_mean_sea_level": "on", "var_PRMSL": "on"}, 12)
    assert ranges and ranges[0][1].startswith("bytes=3205526-")


def test_windows_have_a_cadence_and_a_floor():
    assert fm._HREF_CADENCE == {"hrefpmm3": 3, "hreflpmm3": 3, "hrefavg3": 3,
                                "hrefp_qpf3h1": 3, "hrefp_qpf6h2": 6,
                                "hrefp_qpf24h3": 6, "hrefp_sn6h3": 6}
    assert fm._WINDOW_FLOOR["hrefp_qpf24h3"][0] == 24
    assert fm._WINDOW_FLOOR["hrefpmm3"][0] == 3
    assert "hrefpmm" not in fm._WINDOW_FLOOR
    assert fm._href_window_re(24, 24) == "^(0-24 hour acc|0-1 day acc)"
    assert fm._href_window_re(30, 24) == "^(6-30 hour acc)"


def test_hours_snap_to_the_window_and_never_below_f01(monkeypatch):
    monkeypatch.setattr(fm, "MODEL", "href")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "COMMAND", "hrefp_refc40")
    assert fm._preflight_hours([0, 1, 2], "hrefp_refc40") == [1, 2]
    monkeypatch.setattr(fm, "COMMAND", "hrefp_qpf6h2")
    assert fm._preflight_hours(list(range(6, 49)), "hrefp_qpf6h2") \
        == [6, 12, 18, 24, 30, 36, 42, 48]


def test_an_off_cadence_hour_is_skipped_without_a_fetch(monkeypatch):
    monkeypatch.setattr(fm, "MODEL", "href")
    monkeypatch.setattr(fm, "FHR", 9)

    def boom(*a, **k):
        raise AssertionError("fetched an hour NCEP posts no 6-h window at")
    monkeypatch.setattr(fm, "_nam3k_field", boom)
    fm._run_href_prob("hrefp_qpf6h2")
    monkeypatch.setattr(fm, "FHR", 3)
    fm._run_href_prob("hrefp_qpf24h3")


def test_other_models_refuse_href_charts_and_href_refuses_theirs(
        monkeypatch, caplog):
    monkeypatch.setattr(fm, "MODEL", "hrrr")
    monkeypatch.setattr(fm, "_nam3k_field",
                        lambda *a, **k: pytest.fail("fetched for the HRRR"))
    fm._run_href_prob("hrefp_uh75")
    fm._run_href_field("hrefpmm")
    assert "Switch the model to HREF" in caplog.text
    with pytest.raises(SystemExit) as ex:
        fm.main(["vort500", "--model", "href"])
    assert ex.value.code == 1
    assert "HREF group" in caplog.text


def _fake_field(value):
    la, lo = np.meshgrid(np.linspace(30, 40, 30), np.linspace(-100, -85, 40),
                         indexing="ij")
    return np.full(la.shape, value, dtype="float64"), la, lo


def test_every_chart_draws_from_one_record(monkeypatch):
    """Each command renders off a stand-in record and files one chart, with
    the HREF, the threshold and (for a window) the span in its title."""
    import weather_maps as wm
    import matplotlib.pyplot as plt
    monkeypatch.setattr(fm, "MODEL", "href")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "FHR", 24)
    monkeypatch.setattr(fm, "VALID_DT", RUN + dt.timedelta(hours=24))
    monkeypatch.setattr(wm, "EXTENT", [-100, -85, 30, 40])
    asked, titles = [], {}

    def field(params, names, fhr=None, what=""):
        asked.append(params)
        var = next(k for k in params if k.startswith("var_"))[4:]
        return _fake_field({"APCP": 30.0, "TMP": 290.0, "DPT": 285.0,
                            "REFC": 45.0, "CAPE": 1500.0,
                            "CIN": -40.0}.get(var, 60.0))

    def finish(fig, ax, tray, title, tag, src_line=None, stamps=None):
        titles[tag] = (title, src_line)
        plt.close(fig)

    def cape(lo, la, fld, kind, valid, title, tag, cin=None, src_line=None):
        titles[tag] = (title, src_line)

    monkeypatch.setattr(fm, "_nam3k_field", field)
    monkeypatch.setattr(fm, "_finish_chart", finish)
    monkeypatch.setattr(fm, "_open_chart",
                        lambda: (plt.figure(), plt.axes(
                            projection=fm.ccrs.PlateCarree()), None))
    monkeypatch.setattr(fm, "_fetch_mslp_hpa", lambda: None)
    monkeypatch.setattr(wm, "render_cape_chart", cape)
    for cmd in sorted(fm._HREF_CMDS):
        fm.COMMAND = cmd
        fm.COMMANDS[cmd]()
        tag = f"fcst_href_{cmd}_f024"
        assert tag in titles, cmd
        title, src = titles[tag]
        assert "HREF" in title and "NCEP HREF" in src, (cmd, title, src)
        w = fm._href_window(cmd)
        if w:
            assert f"F{24 - w:03d}→F024" in title, (cmd, title)
    assert any(p.get("_file") == "prob" for p in asked)
    assert any("_file" not in p and "var_CIN" in p for p in asked)

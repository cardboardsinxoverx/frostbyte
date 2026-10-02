"""The SREF on the Charts page (forecast_maps 'sref', 2026-09-24): NCEP's own
ensemble products, every hour of a run in ONE file, read one .idx record at a
time. The index lines below are copied from the live 15Z 2026-09-24 files.
No network, no display."""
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

RUN = dt.datetime(2026, 9, 24, 15, tzinfo=dt.timezone.utc)

# Verbatim excerpts of four pgrb132 ensprod indexes. The SAME variable and
# level recur at every hour, which is the whole point of the time filter.
_IDX = {
    "mean": """\
17:1516123:d=2026092415:PRMSL:mean sea level:anl:wt ens mean
45:6999084:d=2026092415:TMP:2 m above ground:anl:wt ens mean
48:7418811:d=2026092415:CAPE:surface:anl:wt ens mean
51:8418433:d=2026092415:CIN:surface:anl:wt ens mean
549:87238491:d=2026092415:PRMSL:mean sea level:21 hour fcst:wt ens mean
577:92401854:d=2026092415:TMP:2 m above ground:21 hour fcst:wt ens mean
580:92808637:d=2026092415:CAPE:surface:21 hour fcst:wt ens mean
583:93797528:d=2026092415:CIN:surface:21 hour fcst:wt ens mean
627:99674964:d=2026092415:PRMSL:mean sea level:24 hour fcst:wt ens mean
655:104839921:d=2026092415:TMP:2 m above ground:24 hour fcst:wt ens mean
658:105245289:d=2026092415:CAPE:surface:24 hour fcst:wt ens mean
661:106229560:d=2026092415:CIN:surface:24 hour fcst:wt ens mean
670:108904031:d=2026092415:APCP:surface:0-1 day acc fcst:wt ens mean
671:109036361:d=2026092415:APCP:surface:12-24 hour acc fcst:wt ens mean
672:109143704:d=2026092415:APCP:surface:18-24 hour acc fcst:wt ens mean
673:109231926:d=2026092415:APCP:surface:21-24 hour acc fcst:wt ens mean
872:138364047:d=2026092415:HGT:500 mb:33 hour fcst:wt ens mean
952:151041493:d=2026092415:HGT:500 mb:36 hour fcst:wt ens mean
1310:210315832:d=2026092415:APCP:surface:1-2 day acc fcst:wt ens mean
1311:210449559:d=2026092415:APCP:surface:36-48 hour acc fcst:wt ens mean
1312:210561326:d=2026092415:APCP:surface:42-48 hour acc fcst:wt ens mean
1313:210653834:d=2026092415:APCP:surface:45-48 hour acc fcst:wt ens mean
""",
    "prob": """\
1:0:d=2026092415:TMP:2 m above ground:anl:prob <273:prob fcst 0/26:probability forecast
566:77330970:d=2026092415:CRAIN:surface:12 hour fcst:prob =1:prob fcst 0/26:probability forecast
569:77597677:d=2026092415:CSNOW:surface:12 hour fcst:prob =1:prob fcst 0/26:probability forecast
958:124968073:d=2026092415:CAPE:surface:21 hour fcst:prob >1000:prob fcst 0/26:probability forecast
959:125100360:d=2026092415:CAPE:surface:21 hour fcst:prob >2000:prob fcst 0/26:probability forecast
1109:146130388:d=2026092415:TMP:2 m above ground:24 hour fcst:prob <273:prob fcst 0/26:probability forecast
1114:146513488:d=2026092415:CAPE:surface:24 hour fcst:prob >1000:prob fcst 0/26:probability forecast
1115:146646946:d=2026092415:CAPE:surface:24 hour fcst:prob >2000:prob fcst 0/26:probability forecast
1209:163912849:d=2026092415:APCP:surface:18-24 hour acc fcst:prob >25.4:prob fcst 0/26:probability forecast
1211:163973207:d=2026092415:APCP:surface:18-24 hour acc fcst:prob >50.8:prob fcst 0/26:probability forecast
1219:165079966:d=2026092415:APCP:surface:12-24 hour acc fcst:prob >25.4:prob fcst 0/26:probability forecast
1221:165184672:d=2026092415:APCP:surface:12-24 hour acc fcst:prob >50.8:prob fcst 0/26:probability forecast
1229:166433956:d=2026092415:APCP:surface:0-1 day acc fcst:prob >25.4:prob fcst 0/26:probability forecast
1231:166593201:d=2026092415:APCP:surface:0-1 day acc fcst:prob >50.8:prob fcst 0/26:probability forecast
1266:166820155:d=2026092415:SNOL:surface:0-1 day acc fcst:prob >101.6:prob fcst 0/26:probability forecast
1267:166829609:d=2026092415:SNOL:surface:0-1 day acc fcst:prob >152.4:prob fcst 0/26:probability forecast
1269:166838967:d=2026092415:SNOL:surface:0-1 day acc fcst:prob >203.2:prob fcst 0/26:probability forecast
""",
    "spread": """\
828:136978908:d=2026092415:HGT:500 mb:33 hour fcst:ens std dev
904:149781578:d=2026092415:HGT:500 mb:36 hour fcst:ens std dev
""",
    "max": """\
443:126297740:d=2026092415:APCP:surface:3-27 hour acc fcst:wt ens mean
444:126556492:d=2026092415:APCP:surface:15-27 hour acc fcst:wt ens mean
445:126788300:d=2026092415:APCP:surface:21-27 hour acc fcst:wt ens mean
446:126994111:d=2026092415:APCP:surface:24-27 hour acc fcst:wt ens mean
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
            name = url.rsplit("/", 1)[1]    # sref.t15z.pgrb132.X_3hrly...
            kind = name.split(".")[3].split("_")[0]
            return _R(text=_IDX.get(kind, ""))
        ranges.append((url.rsplit("/", 1)[1], headers["Range"]))
        return _R(content=b"GRIB")

    monkeypatch.setattr(fm.requests, "get", get)
    monkeypatch.setattr(fm, "_IDX_TEXT", {})
    monkeypatch.setattr(fm, "MODEL", "sref")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "FHR", 24)
    return asked, ranges


def _params(cmd, fhr):
    """What _href_field hands the road for `cmd` at `fhr`."""
    if cmd in fm._SREF_FIELDS:
        file, var, level, w, _t = fm._SREF_FIELDS[cmd]
        thr = None
    else:
        var, level, thr, w, _t = fm._SREF_PROB[cmd]
        file = "prob"
    p = {"lev_" + level.replace(" ", "_"): "on", "var_" + var: "on"}
    if file != "mean":
        p["_file"] = file
    if thr:
        p["_extra_re"] = "^" + fm.re.escape("prob " + thr) + "(:|$)"
    if w:
        p["_time_re"] = fm._href_window_re(fhr, w)
    return p


def test_the_sref_row_names_ncep_s_own_files():
    """A cycle folder, one file per statistic for the whole run, and every
    chart one of its own commands."""
    md = fm.MODELS["sref"]
    assert md["sref_only"] and md["idx_all_hours"]
    assert md["max_fhr"] == 87 and md["cycles"] == (3, 9, 15, 21)
    a = fm._nomads_path_args(RUN, 36)
    assert (md["pub"].format(**a) + md["file_tpl"].format(**a)
            == "https://nomads.ncep.noaa.gov/pub/data/nccf/com/sref/prod/"
               "sref.20260924/15/ensprod/sref.t15z.pgrb132.mean_3hrly.grib2")
    assert set(md["idx_alt"]) == {"spr", "prob", "max"}
    assert fm._SREF_CMDS <= set(fm.COMMANDS)
    assert not fm._SREF_CMDS & (fm._HREF_CMDS | fm._ENS_ONLY_CMDS)


@pytest.mark.parametrize("cmd,fhr,want", [
    ("sreft2m", 0, ("mean", 6999084)),               # F00 is the 'anl' record
    ("sreft2m", 24, ("mean", 104839921)),            # ...F24 its own, not F21
    ("srefcape", 21, ("mean", 92808637)),
    ("srefqpf24", 24, ("mean", 108904031)),          # '0-1 day', not 12-24
    ("srefqpf24", 48, ("mean", 210315832)),          # '1-2 day', not 36-48
    ("srefqpf12", 24, ("mean", 109036361)),
    ("srefqpf3", 24, ("mean", 109231926)),
    ("srefqpfmax24", 27, ("max", 126297740)),        # 3-27
    ("srefp_cape1000", 24, ("prob", 146513488)),     # >1000 at 24, not 21
    ("srefp_cape2000", 21, ("prob", 125100360)),
    ("srefp_frz", 0, ("prob", 0)),
    ("srefp_frz", 24, ("prob", 146130388)),
    ("srefp_qpf24h1", 24, ("prob", 166433956)),
    ("srefp_qpf24h2", 24, ("prob", 166593201)),
    ("srefp_rain", 12, ("prob", 77330970)),          # 'prob =1'
    ("srefp_sn24h4", 24, ("prob", 166820155)),
    ("srefp_sn24h8", 24, ("prob", 166838967)),
])
def test_each_chart_is_one_record_at_its_own_hour(road, cmd, fhr, want):
    _asked, ranges = road
    fm.FHR = fhr
    fm._nomads_idx_blob(_params(cmd, fhr), fhr)
    assert len(ranges) == 1, ranges
    name, rng = ranges[0]
    assert f".pgrb132.{want[0]}_3hrly.grib2" in name
    assert rng.startswith(f"bytes={want[1]}-")


def test_the_mean_mslp_and_the_spread_pick_the_hour_too(road):
    """_fetch_mslp_hpa and _run_spread ask with no time at all: without the
    model's own filter they would take the record at every hour."""
    _asked, ranges = road
    fm._nomads_idx_blob({"lev_mean_sea_level": "on", "var_PRMSL": "on"}, 21)
    fm._nomads_idx_blob({"lev_500_mb": "on", "var_HGT": "on"}, 36)
    fm._nomads_idx_blob({"lev_500_mb": "on", "var_HGT": "on",
                         "_file": "spr"}, 36)
    assert [r[1].split("-")[0] for r in ranges] == [
        "bytes=87238491", "bytes=151041493", "bytes=149781578"]
    assert "spread_3hrly" in ranges[2][0]


def test_windows_have_a_floor_and_no_cadence():
    for cmd in ("srefqpf3", "srefp_qpf6h05", "srefqpf12", "srefqpf24",
                "srefp_sn24h4"):
        row = fm._SREF_FIELDS.get(cmd) or fm._SREF_PROB[cmd]
        assert fm._WINDOW_FLOOR[cmd][0] == row[3], cmd
    assert "sreft2m" not in fm._WINDOW_FLOOR
    assert not set(fm._HREF_CADENCE) & fm._SREF_CMDS


def test_hours_snap_to_the_models_three_hour_step(monkeypatch):
    monkeypatch.setattr(fm, "MODEL", "sref")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "COMMAND", "sreft2m")
    assert fm._preflight_hours(list(range(0, 13)), "sreft2m") \
        == [0, 3, 6, 9, 12]
    assert fm._preflight_hours([90], "sreft2m") == [87]


def test_a_window_under_its_width_is_skipped_without_a_fetch(monkeypatch):
    monkeypatch.setattr(fm, "MODEL", "sref")
    monkeypatch.setattr(fm, "FHR", 21)

    def boom(*a, **k):
        raise AssertionError("fetched an hour the window cannot exist at")
    monkeypatch.setattr(fm, "_nam3k_field", boom)
    fm._run_sref_prob("srefp_qpf24h1")
    fm._run_sref_field("srefqpf24")


def test_other_models_refuse_sref_charts_and_sref_refuses_theirs(
        monkeypatch, caplog):
    monkeypatch.setattr(fm, "MODEL", "nam")
    monkeypatch.setattr(fm, "_nam3k_field",
                        lambda *a, **k: pytest.fail("fetched for the NAM"))
    fm._run_sref_prob("srefp_cape1000")
    fm._run_sref_field("sreft2m")
    assert "Switch the model to SREF" in caplog.text
    with pytest.raises(SystemExit) as ex:
        fm.main(["vort500", "--model", "sref"])
    assert ex.value.code == 1
    assert "SREF group" in caplog.text
    with pytest.raises(SystemExit):
        fm.main(["hrefp_uh75", "--model", "sref"])


def _fake_field(value):
    la, lo = np.meshgrid(np.linspace(30, 40, 30), np.linspace(-100, -85, 40),
                         indexing="ij")
    return np.full(la.shape, value, dtype="float64"), la, lo


def test_every_chart_draws_from_one_record(monkeypatch):
    """Each command renders off a stand-in record and files one chart, with
    the SREF and (for a window) the span in its title."""
    import weather_maps as wm
    import matplotlib.pyplot as plt
    monkeypatch.setattr(fm, "MODEL", "sref")
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    monkeypatch.setattr(fm, "FHR", 24)
    monkeypatch.setattr(fm, "VALID_DT", RUN + dt.timedelta(hours=24))
    monkeypatch.setattr(wm, "EXTENT", [-100, -85, 30, 40])
    asked, titles = [], {}

    def field(params, names, fhr=None, what=""):
        asked.append(params)
        var = next(k for k in params if k.startswith("var_"))[4:]
        return _fake_field({"APCP": 30.0, "SNOL": 120.0, "TMP": 290.0,
                            "DPT": 285.0, "CAPE": 1500.0,
                            "CIN": -40.0}.get(var, 60.0))

    def finish(fig, ax, tray, title, tag, src_line=None, stamps=None):
        titles[tag] = (title, src_line)
        plt.close(fig)

    def cape(lo, la, fld, kind, valid, title, tag, cin=None, src_line=None):
        assert kind == "sbcape"
        titles[tag] = (title, src_line)

    monkeypatch.setattr(fm, "_nam3k_field", field)
    monkeypatch.setattr(fm, "_finish_chart", finish)
    monkeypatch.setattr(fm, "_open_chart",
                        lambda: (plt.figure(), plt.axes(
                            projection=fm.ccrs.PlateCarree()), None))
    monkeypatch.setattr(fm, "_fetch_mslp_hpa", lambda: None)
    monkeypatch.setattr(wm, "render_cape_chart", cape)
    for cmd in sorted(fm._SREF_CMDS):
        fm.COMMAND = cmd
        fm.COMMANDS[cmd]()
        tag = f"fcst_sref_{cmd}_f024"
        assert tag in titles, cmd
        title, src = titles[tag]
        assert "SREF" in title and "NCEP SREF" in src, (cmd, title, src)
        assert "26 members" in src, src
        row = fm._SREF_FIELDS.get(cmd) or fm._SREF_PROB[cmd]
        if row[3]:
            assert f"F{24 - row[3]:03d}→F024" in title, (cmd, title)
    assert any(p.get("_file") == "prob" for p in asked)
    assert any(p.get("_file") == "max" for p in asked)
    assert any("_file" not in p and "var_CIN" in p for p in asked)

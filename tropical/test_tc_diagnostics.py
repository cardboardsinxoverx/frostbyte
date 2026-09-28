"""tc_diagnostics: the best-track history never glues two holders of one invest number."""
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
from datetime import datetime, timezone

import pytest

import fb_banner
import tc_diagnostics as tcd

UTC = timezone.utc

# 90E as FrostByte's history held it on 2026-09-27 (trimmed): the August holder
# of the number, near 140W, and the September one off Mexico. Unioned, the shear
# trend ran Aug 18 -> Sep 27 with the intensity line ruled across the gap.
AUG_90E = [("2026081812", 9.5, -132.5, 20.0), ("2026081900", 9.3, -134.9, 25.0),
           ("2026081912", 9.5, -137.3, 30.0), ("2026082012", 11.7, -142.6, 30.0)]
SEP_90E = [("2026092500", 9.2, -92.6, 20.0), ("2026092512", 11.2, -94.6, 20.0),
           ("2026092600", 11.3, -96.1, 25.0), ("2026092612", 11.5, -97.3, 25.0),
           ("2026092700", 12.0, -98.6, 25.0)]


def _t(s):
    return datetime.strptime(s, "%Y%m%d%H").replace(tzinfo=UTC)


def _rows(fixes):
    return {_t(s): (la, lo, v, 1008.0) for s, la, lo, v in fixes}


def _bd(fixes, name=None):
    return tcd._rows_to_bd(_rows(fixes), name)


def _stamps(bd):
    return [t.strftime("%Y%m%d%H") for t in bd["time"]]


def _offline(*a, **k):
    raise OSError("offline")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(tcd, "CACHE_DIR", str(tmp_path))
    return tmp_path


def test_a_recycled_invest_keeps_only_its_newest_holder(cache):
    tcd._save_bdeck_cache("EP902026", _rows(AUG_90E), "GENESIS015")
    bd = tcd._merge_persist_bdeck("EP902026", _bd(SEP_90E, "GENESIS028"))
    assert _stamps(bd) == [s for s, *_ in SEP_90E]
    assert bd["name"] == "GENESIS028"
    # Written back without August, so the next run has nothing to re-merge.
    rows, name = tcd._load_bdeck_cache("EP902026")
    assert min(rows) == _t("2026092500") and name == "GENESIS028"


def test_the_file_as_it_stood_is_cleaned_even_offline(cache, monkeypatch):
    # Both holders already on disk and every feed down: fetch_bdeck, the entry
    # point of the shear, consensus and Dvorak charts, still serves September.
    tcd._save_bdeck_cache("EP902026", _rows(AUG_90E + SEP_90E), "GENESIS028")
    monkeypatch.setattr(tcd.requests, "get", _offline)
    bd = tcd.fetch_bdeck("EP902026", timeout=1)
    assert _stamps(bd) == [s for s, *_ in SEP_90E]


class _Resp:
    def __init__(self, text, status_code=200):
        self.text, self.status_code = text, status_code


def test_a_lone_line_under_earlier_holders_still_counts_as_thin(cache, monkeypatch):
    # RAL's bwp912026.dat keeps every 91W of the season; the September one is
    # a lone line under June's fixes. That is thin, so JTWC's .tcw fix history
    # has to be asked for the rest of it.
    june = "".join(f"WP, 91, {s},   , BEST,   0, {la}, {lo},  25, 1002, DB,\n"
                   for s, la, lo in (("2026060600", "254N", "1231E"),
                                     ("2026060606", "266N", "1246E"),
                                     ("2026060612", "282N", "1260E")))
    ral = june + "WP, 91, 2026092300,   , BEST,   0, 151N, 1390E,  20, 1008, DB,\n"
    tcw = "".join(f"91{s[2:]} {la}{lo}  20\n"
                  for s, la, lo in (("2026092200", "125N", "1422E"),
                                    ("2026092206", "130N", "1415E"),
                                    ("2026092212", "145N", "1407E"),
                                    ("2026092218", "145N", "1397E")))

    def _get(url, *a, **k):
        if "ral.ucar.edu" in url:
            return _Resp(ral)
        if url.endswith("/wp9126.tcw"):
            return _Resp(tcw)
        return _Resp("", 404)
    monkeypatch.setattr(tcd.requests, "get", _get)
    bd = tcd.fetch_bdeck("WP912026", timeout=1)
    assert _stamps(bd) == ["2026092200", "2026092206", "2026092212", "2026092218",
                           "2026092300"]


def test_an_earlier_holder_lends_no_name(cache):
    tcd._save_bdeck_cache("EP902026", _rows(AUG_90E), "GENESIS015")
    bd = tcd._merge_persist_bdeck("EP902026", _bd(SEP_90E[-1:]))   # lone nameless line
    assert _stamps(bd) == ["2026092700"]
    assert bd["name"] is None


def test_a_lagging_mirror_cannot_bring_the_old_holder_back(cache):
    tcd._save_bdeck_cache("EP902026", _rows(SEP_90E), "GENESIS028")
    bd = tcd._merge_persist_bdeck("EP902026", _bd(AUG_90E, "GENESIS015"))
    assert _stamps(bd) == [s for s, *_ in SEP_90E]
    assert bd["name"] == "GENESIS028"


def test_a_truncated_source_still_gets_its_own_history(cache):
    # What the history is for: RAL collapses WP/IO invests to one line.
    tcd._save_bdeck_cache("WP912026", _rows(SEP_90E[:-1]), None)
    bd = tcd._merge_persist_bdeck("WP912026", _bd(SEP_90E[-1:]))
    assert _stamps(bd) == [s for s, *_ in SEP_90E]


def test_overnight_holes_in_one_system_do_not_split_it():
    # 92W's July history, polled from a lone-line source: an 18 h hole.
    rows = _rows([(s, 13.9, 137.1, 20.0) for s in
                  ("2026072112", "2026072118", "2026072212", "2026072300")])
    assert tcd._newest_system("WP922026", rows) == rows


def test_a_stray_early_copy_of_a_fix_is_cut_off():
    # 98L's history carried its 15/18Z fix a second time, stamped 11/00Z.
    rows = _rows([("2026091100", 29.8, -53.1, 25.0), ("2026091518", 29.8, -53.1, 25.0),
                  ("2026091600", 30.8, -53.9, 25.0)])
    assert sorted(tcd._newest_system("AL982026", rows)) == [_t("2026091518"),
                                                            _t("2026091600")]


def test_numbered_storms_are_never_cut():
    rows = _rows([("2026090100", 15.0, -110.0, 45.0), ("2026091000", 20.0, -120.0, 30.0)])
    assert tcd._newest_system("EP152026", rows) == rows


def _estimates():
    """All four CIMSS estimators over September's 90E: a full consensus legend."""
    return {k: [{"t": _t(s), "vmax": v + 2.0 * j, "mslp": 1005.0, "v25": v - 5.0,
                 "v75": v + 5.0, "sensor": None} for s, _la, _lo, v in SEP_90E]
            for j, k in enumerate(("ADT", "SATCON", "DPRINT", "DMINT"))}


def _adt():
    return [{"t": _t(s), "ci": 1.5 + 0.5 * i, "adjT": 1.7 + 0.5 * i, "vmax": v,
             "scene": ("CRVBND", "SHEAR", "CDO", "EYE", "CDO")[i], "land": False}
            for i, (s, _la, _lo, v) in enumerate(SEP_90E)]


def _aidt():
    return [{"t": _t(s), "adt": v, "aidt": v + 3.0, "best": v}
            for s, _la, _lo, v in SEP_90E]


CHARTS = {"shear": tcd.plot_shear, "consensus": tcd.plot_consensus,
          "dvorak": tcd.plot_dvorak}


@pytest.fixture(params=[(c, lite) for c in CHARTS for lite in (True, False)],
                ids=lambda p: f"{p[0]}-{'minimal' if p[1] else 'broadcast'}")
def chart(request, cache, monkeypatch, tmp_path):
    """One chart's figure for September's 90E, drawn offline in either look."""
    name, lite = request.param
    monkeypatch.setattr(fb_banner, "LITE", lite)
    tcd._save_bdeck_cache("EP902026", _rows(SEP_90E), "GENESIS028")
    with open(cache / "tcdiag_shear_EP902026.json", "w") as fh:
        json.dump({s: {"dm": 22.0 - i, "dd": 250.0, "mm": 8.0 - i / 2, "md": 250.0}
                   for i, (s, *_) in enumerate(SEP_90E)}, fh)
    monkeypatch.setattr(tcd.requests, "get", _offline)
    monkeypatch.setattr(tcd, "fetch_intensity_estimates", lambda ids: _estimates())
    monkeypatch.setattr(tcd, "fetch_adt_scenes", lambda ids: _adt())
    monkeypatch.setattr(tcd, "fetch_aidt", lambda ids: _aidt())
    close, figs = tcd.plt.close, []
    monkeypatch.setattr(tcd.plt, "close", lambda fig=None: figs.append(fig))
    assert CHARTS[name](tcd.resolve_ids("EP902026"), str(tmp_path / f"{name}.png"))
    yield figs[-1]
    close(figs[-1])


def test_every_legend_hangs_under_the_date_axis(chart):
    # Inside the frame, top left, each sat on data: the shear trend's first
    # fixes (22 kt at Sep 25 00Z), Polo's early estimates. They hang from the
    # axes in inches, so neither header's resizing moves them.
    fig = chart
    fig.canvas.draw()
    r = fig.canvas.get_renderer()
    ax, leg = fig.axes[0], fig.legends[0]
    plot = ax.get_window_extent(r)
    frame = leg.get_frame().get_window_extent(r)
    assert frame.y1 <= ax.get_tightbbox(r).y0          # under the ticks and "Date (UTC)"
    assert frame.y0 >= 0.15 * fig.dpi                  # and clear of the image's foot
    assert frame.x0 == pytest.approx(plot.x0, abs=1)   # as wide as the plot's own frame
    assert frame.x1 == pytest.approx(plot.x1, abs=1)
    # A strip that runs out of width overlaps its own labels rather than wrapping.
    labels = [t.get_window_extent(r) for t in leg.get_texts() if t.get_text()]
    assert all(frame.x0 <= b.x0 and b.x1 <= frame.x1 for b in labels)
    assert not any(a.overlaps(b) for i, a in enumerate(labels) for b in labels[i + 1:])


# ---------------------------------------------------------------------------
# an invest with no track posted yet: nothing to make, not a failure
# ---------------------------------------------------------------------------
# 93W as RAL served it on 2026-09-28: August's holder of the number, while the
# live 93W sat near 15N 156E with no best track, no .tcw and no a-deck. The
# auto-build logged "Shear trend/forecast failed" every ~80 minutes for it.
AUG_93W = [("2026081512", 23.9, 144.8, 20.0), ("2026081518", 24.7, 144.7, 20.0),
           ("2026081600", 25.4, 144.9, 20.0)]
SEP_93W = [("2026092718", 13.9, 158.2, 15.0), ("2026092800", 14.5, 157.3, 15.0),
           ("2026092806", 15.2, 156.1, 20.0)]


def test_a_reissued_number_ral_still_holds_asks_jtwc_for_the_live_one(
        cache, monkeypatch):
    """RAL's file is ALL the earlier holder -- enough fixes not to look thin
    -- so the old test never asked .tcw. An invest whose newest holder ended
    days ago is thin too."""
    ral = "".join(f"WP, 93, {s},   , BEST,   0, {round(la*10)}N, "
                  f"{round(lo*10):04d}E,  20, 1001, XX,\n"
                  for s, la, lo, _v in AUG_93W)
    tcw = "".join(f"93{s[2:]} {round(la*10)}N{round(lo*10):04d}E  {round(v)}\n"
                  for s, la, lo, v in SEP_93W)
    asked = []

    def _get(url, *a, **k):
        asked.append(url)
        if "ral.ucar.edu" in url:
            return _Resp(ral)
        if url.endswith("/wp9326.tcw"):
            return _Resp(tcw)
        return _Resp("", 404)
    monkeypatch.setattr(tcd.requests, "get", _get)
    bd = tcd.fetch_bdeck("WP932026", timeout=1, now=_t("2026092812"))
    assert _stamps(bd) == [s for s, *_ in SEP_93W]
    # ...and a storm that simply ended keeps RAL's history when .tcw is empty.
    tcw = ""
    os.remove(tcd._bdeck_cache_path("WP932026"))
    bd = tcd.fetch_bdeck("WP932026", timeout=1, now=_t("2026081912"))
    assert _stamps(bd) == [s for s, *_ in AUG_93W]


@pytest.fixture
def no_gfs(monkeypatch):
    """compute_shear_series must not even be reached for these."""
    monkeypatch.setattr(tcd, "compute_shear_series",
                        lambda *a, **k: pytest.fail("asked NOMADS anyway"))


@pytest.mark.parametrize("track", [None, "august"])
def test_an_invest_with_no_track_yet_has_nothing_to_make(
        track, cache, no_gfs, monkeypatch, tmp_path, capsys):
    bd = None if track is None else _bd(AUG_93W)
    monkeypatch.setattr(tcd, "fetch_bdeck", lambda *a, **k: bd)
    code = tcd._main(["shear", "WP932026", "--out", str(tmp_path / "s.png")])
    out = capsys.readouterr().out
    assert code == tcd.EXIT_NOTHING
    assert f"NOTHING_TO_MAKE {tcd.NOTHING_SAID}" in out
    assert "SCRIPT FAILED" not in out and "Saved:" not in out


def test_a_named_storm_with_no_track_is_still_a_failure(
        cache, no_gfs, monkeypatch, tmp_path, capsys):
    """A numbered storm always has a best track; missing one is an outage."""
    monkeypatch.setattr(tcd, "fetch_bdeck", lambda *a, **k: None)
    code = tcd._main(["shear", "WP252026", "--out", str(tmp_path / "s.png")])
    out = capsys.readouterr().out
    assert code == 1 and "SCRIPT FAILED" in out and "NOTHING_TO_MAKE" not in out

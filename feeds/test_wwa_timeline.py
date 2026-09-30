"""Alerts in time: each frame of a radar loop wears the warnings of its own
moment (wwa_overlay.AlertTimeline).

WHAT THIS PINS. The NEXRAD pane fetched /alerts/active once and drew this
minute's warnings on every frame, so a tornado warning issued at the end of a
loop sat on the storm an hour before anyone warned it, and one that ran out
mid-loop was on no frame (Evan, 2026-09-29: "the warnings should trail with
the loop"). The timeline replays the alert history message by message. The
rules below are the ones the live feed taught -- KAMA/KDDC/KLUB, the Texas
Panhandle outbreak of 2026-09-29:

- a Cancel carries the polygon it cancels, and is never drawn;
- a partial cancel is two messages sent the same minute (CAN + CON), and the
  continued part wins;
- an EXP ("will be allowed to expire at 8:30") may reference nothing, and the
  warning holds to its VTEC end;
- /alerts/active keeps a product past its message `expires` until the event
  `ends` (a Flood Watch update the office was late with).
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
from datetime import datetime, timedelta, timezone

import pytest

import wwa_overlay as W

T0 = datetime(2026, 9, 29, 23, 0, tzinfo=timezone.utc)
EXTENT = (-103.5, -100.0, 33.5, 37.0)          # KAMA's window, about
BIG = [[-102.0, 34.7], [-101.6, 34.7], [-101.6, 35.0], [-102.0, 35.0],
       [-102.0, 34.7]]
SMALL = [[-101.9, 34.8], [-101.7, 34.8], [-101.7, 34.95], [-101.9, 34.95],
         [-101.9, 34.8]]


def _t(minutes):
    return T0 + timedelta(minutes=minutes)


def _iso(minutes):
    return _t(minutes).isoformat()


def _vt(minutes):
    return _t(minutes).strftime("%y%m%dT%H%MZ")


def _msg(mid, event, sent, *, vtec=None, mtype="Alert", ring=None, zones=(),
         expires=None, ends=None, refs=()):
    """One NWS API alert feature. `vtec` = (action, office, phenom, sig,
    etn, end_minutes or None); times are minutes after T0."""
    params = {}
    if vtec:
        action, office, ph, sig, etn, end = vtec
        tail = _vt(end) if end is not None else "000000T0000Z"
        params["VTEC"] = [f"/O.{action}.{office}.{ph}.{sig}.{etn}."
                          f"000000T0000Z-{tail}/"]
    props = {
        "id": mid, "event": event, "sent": _iso(sent),
        "effective": _iso(sent), "messageType": mtype,
        "expires": _iso(expires) if expires is not None else None,
        "ends": _iso(ends) if ends is not None else None,
        "severity": "Extreme", "headline": "", "description": "",
        "parameters": params,
        "affectedZones": [f"https://api.weather.gov/zones/county/{z}"
                          for z in zones],
        "references": [{"identifier": r, "sent": _iso(s),
                        "@id": f"https://api.weather.gov/alerts/{r}"}
                       for r, s in refs],
    }
    geom = {"type": "Polygon", "coordinates": [ring]} if ring else None
    return {"id": f"https://api.weather.gov/alerts/{mid}", "type": "Feature",
            "geometry": geom, "properties": props}


def _tor(action, sent, ring, *, mtype=None, end=30, etn="0016", mid=None,
         expires=None, refs=()):
    mtype = mtype or {"NEW": "Alert", "CAN": "Cancel"}.get(action, "Update")
    return _msg(mid or f"tor-{etn}-{action}-{sent}", "Tornado Warning", sent,
                vtec=(action, "KAMA", "TO", "W", etn, end), mtype=mtype,
                ring=ring, zones=("TXC375",),
                expires=expires if expires is not None else end, ends=end,
                refs=refs)


def _rings_at(tl, minutes):
    return [a["rings"][0] for a in tl.at(_t(minutes))]


def _tl(*feats, **kw):
    return W.AlertTimeline(list(feats), EXTENT, **kw)


def test_a_warning_trails_its_loop():
    """Nothing before it was issued, each update's shape from the minute it
    was sent, nothing once it ran out."""
    tl = _tl(_tor("NEW", 0, BIG), _tor("CON", 10, SMALL))
    assert _rings_at(tl, -5) == []
    assert _rings_at(tl, 5) == [BIG]
    assert _rings_at(tl, 15) == [SMALL]
    assert _rings_at(tl, 29) == [SMALL]
    assert _rings_at(tl, 30) == []


def test_a_cancel_ends_it_and_is_never_drawn():
    tl = _tl(_tor("NEW", 0, BIG), _tor("CAN", 12, BIG))
    assert _rings_at(tl, 11) == [BIG]
    assert _rings_at(tl, 12) == [] and _rings_at(tl, 20) == []


def test_a_partial_cancel_keeps_the_part_that_continues():
    """KDDC TO.W #0003: CAN and CON sent the same minute, both carrying a
    polygon. The one that continues governs; in either feed order."""
    for order in (1, -1):
        tl = _tl(*[_tor("NEW", 0, BIG), _tor("CAN", 10, BIG),
                   _tor("CON", 10, SMALL)][::order])
        assert _rings_at(tl, 11) == [SMALL], order


def test_an_exp_statement_holds_to_the_vtec_end():
    """KAMA TO.W #0015: an EXP sent before the end, referencing nothing,
    keeps the warning up until its hour -- and one sent after draws
    nothing, though its message `expires` minutes later."""
    tl = _tl(_tor("NEW", 0, BIG), _tor("EXP", 25, SMALL, expires=38))
    assert _rings_at(tl, 27) == [SMALL]
    assert _rings_at(tl, 30) == []
    late = _tl(_tor("NEW", 0, BIG, end=30),
               _tor("EXP", 32, BIG, end=30, expires=40))
    assert _rings_at(late, 29) == [BIG]
    assert _rings_at(late, 33) == []


def test_the_event_ends_not_the_message():
    """KMAF FA.A #0006: an update whose `expires` passed with no follow-up
    stays in /alerts/active until the event `ends`; so does it here."""
    f = _msg("sv", "Severe Thunderstorm Warning", 0,
             vtec=("NEW", "KAMA", "SV", "W", "0271", 120), ring=BIG,
             expires=10, ends=120)
    assert _rings_at(_tl(f), 60) == [BIG]


def test_warnings_in_effect_side_by_side_each_keep_their_own_life():
    tl = _tl(_tor("NEW", 0, BIG, etn="0016", end=30),
             _tor("NEW", 20, SMALL, etn="0017", end=60))
    assert _rings_at(tl, 10) == [BIG]
    assert sorted(map(str, _rings_at(tl, 25))) == sorted(map(str, [BIG, SMALL]))
    assert _rings_at(tl, 40) == [SMALL]


def test_a_statement_without_vtec_is_replaced_by_the_one_that_names_it():
    a = _msg("sps-1", "Special Weather Statement", 0, ring=BIG, expires=45)
    b = _msg("sps-2", "Special Weather Statement", 15, ring=SMALL, expires=60,
             refs=[("sps-1", 0)])
    tl = _tl(a, b)
    assert _rings_at(tl, 10) == [BIG]
    assert _rings_at(tl, 20) == [SMALL]


def test_nothing_out_of_view_is_kept():
    far = [[-90.0, 30.0], [-89.5, 30.0], [-89.5, 30.5], [-90.0, 30.0]]
    tl = _tl(_tor("NEW", 0, far))
    assert tl._events == [] and tl.at(_t(5)) == []


@pytest.fixture
def zone_builds(monkeypatch):
    """_build_zone_alerts stubbed: which zones each record was built over,
    and how many builds ran."""
    calls = []

    def fake(feats, extent, timeout=15, keep=None, statements=True,
             tiers=None, convective=None):
        out = []
        for f in feats:
            p = f["properties"]
            zones = tuple(sorted(W._zone_ids(p)))
            calls.append((p["id"], zones))
            out.append({"event": p["event"], "rank": 5, "id": p["id"],
                        "zones": zones, "rings": [BIG]})
        return out
    monkeypatch.setattr(W, "_build_zone_alerts", fake)
    monkeypatch.setattr(W, "_zones_may_reach", lambda *a, **k: True)
    return calls


def _zone_state(tl, minutes):
    return sorted((a["id"], a["zones"]) for a in tl.at(_t(minutes)))


def test_a_follow_ups_segments_split_the_events_zones(zone_builds):
    """One Flood Watch, one follow-up: A and B continue, C is cancelled.
    Each zone is governed by the latest message that speaks of it."""
    fa = ("KMAF", "FA", "A", "0006")
    new = _msg("fa-new", "Flood Watch", 0, vtec=("NEW", *fa, 600),
               zones=("TXZ001", "TXZ002", "TXZ003"), expires=300, ends=600)
    con = _msg("fa-con", "Flood Watch", 60, vtec=("CON", *fa, 600),
               mtype="Update", zones=("TXZ001", "TXZ002"), expires=360,
               ends=600, refs=[("fa-new", 0)])
    can = _msg("fa-can", "Flood Watch", 60, vtec=("CAN", *fa, 600),
               mtype="Cancel", zones=("TXZ003",), expires=70, ends=600,
               refs=[("fa-new", 0)])
    tl = _tl(new, con, can)
    assert _zone_state(tl, 30) == [("fa-new", ("TXZ001", "TXZ002", "TXZ003"))]
    assert _zone_state(tl, 90) == [("fa-con", ("TXZ001", "TXZ002"))]


def test_a_watch_is_one_event_whichever_office_speaks(zone_builds):
    """TO.A #0123 continued by two WFOs: one office clearing its county
    leaves the other office's counties alone."""
    def wcn(mid, office, action, sent, zones, mtype):
        return _msg(mid, "Tornado Watch", sent,
                    vtec=(action, office, "TO", "A", "0123", 300),
                    mtype=mtype, zones=zones, expires=300, ends=300)
    tl = _tl(wcn("ama", "KAMA", "NEW", 0, ("TXC001", "TXC002"), "Alert"),
             wcn("lub", "KLUB", "NEW", 0, ("TXC003",), "Alert"),
             wcn("ama-can", "KAMA", "CAN", 30, ("TXC001",), "Cancel"))
    assert _zone_state(tl, 10) == [("ama", ("TXC001", "TXC002")),
                                   ("lub", ("TXC003",))]
    assert _zone_state(tl, 40) == [("ama", ("TXC002",)), ("lub", ("TXC003",))]


def test_a_loop_pays_for_its_changes_not_its_frames(zone_builds):
    fa = ("KMAF", "FA", "A", "0006")
    tl = _tl(_msg("fa", "Flood Watch", 0, vtec=("NEW", *fa, 600),
                  zones=("TXZ001",), expires=600, ends=600))
    for m in range(0, 200, 2):
        tl.at(_t(m))
    assert len(zone_builds) == 1


def test_the_history_reaches_back_from_the_oldest_frame(monkeypatch):
    """The history asked for runs from TIMELINE_LOOKBACK_H before `since`;
    a failed history still leaves every active alert, from its issuance."""
    asked = {}

    def hist(start, end, timeout=15):
        asked["start"] = start
        raise OSError("api.weather.gov 503")
    monkeypatch.setattr(W, "_fetch_history_features", hist)
    monkeypatch.setattr(W, "_fetch_active_features",
                        lambda events=None, timeout=15: [
                            _tor("CON", 10, SMALL, end=10 ** 6)])
    monkeypatch.setattr(W, "_fetch_predecessors", lambda *a, **k: [])
    since = datetime.now(timezone.utc) - timedelta(hours=2)
    tl = W.fetch_alert_timeline(EXTENT, since)
    assert asked["start"] == pytest.approx(
        since - timedelta(hours=W.TIMELINE_LOOKBACK_H), abs=timedelta(0))
    assert _rings_at(tl, 5) == [] and _rings_at(tl, 15) == [SMALL]


def test_an_update_in_view_brings_back_the_message_it_replaced(monkeypatch):
    """A long-lived product updated inside the loop replaced a message sent
    before the history reaches: that one is fetched by its reference, so the
    frames before the update are not bare. Out of view, or updated before
    the loop, it is not asked for."""
    start, since = _t(-360), _t(0)
    got = []

    class R:
        def __init__(self, url):
            self.url = url

        def raise_for_status(self):
            pass

        def json(self):
            mid = self.url.rsplit("/", 1)[-1]
            return _tor("NEW", -400, BIG, mid=mid, end=10 ** 5)

    monkeypatch.setattr(W.requests, "get",
                        lambda url, **kw: got.append(url) or R(url))
    upd = _tor("CON", 20, SMALL, end=10 ** 5, refs=[("old", -400)])
    early = _tor("CON", -10, SMALL, etn="0020", end=10 ** 5,
                 refs=[("older", -400)])
    far = [[-90.0, 30.0], [-89.5, 30.0], [-89.5, 30.5], [-90.0, 30.0]]
    away = _tor("CON", 20, far, etn="0030", end=10 ** 5,
                refs=[("elsewhere", -400)])
    pre = W._fetch_predecessors([upd, early, away], start, since, EXTENT)
    assert [u.rsplit("/", 1)[-1] for u in got] == ["old"]
    tl = _tl(upd, *pre)
    assert _rings_at(tl, 5) == [BIG] and _rings_at(tl, 25) == [SMALL]


def test_rims_only_is_one_patch_per_ring_without_fill_or_hatch():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    alerts = [{"event": "Tornado Warning", "color": "#FF0000", "rank": 60,
               "rings": [BIG], "holes": [[]], "zone": False, "tag": "",
               "id": "KAMA TO.W #0016"}]
    for fill, n in ((True, 2), (False, 1)):
        fig = plt.figure()
        ax = fig.add_axes([0, 0, 1, 1], projection=ccrs.PlateCarree())
        W.draw_alerts(ax, alerts, EXTENT, legend=False, label_warnings=False,
                      fill=fill)
        assert len(ax.patches) == n
        if not fill:
            p = ax.patches[0]
            assert p.get_facecolor()[3] == 0 and not p.get_hatch()
        plt.close(fig)

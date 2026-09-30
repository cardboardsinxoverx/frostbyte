"""NWS alerts at a Location Watch point: notify once, and only on what was asked.

The rules a watch carries are FrostByte's own reading of a forecast. A Tornado
Warning over the same point is the NWS saying it outright, and it must not wait
for the hourly cron -- nor ring every 90 seconds while it stays in effect, nor
ring again when the office extends it. Everything here runs against a canned
/alerts/active?point= response, so no test touches the network.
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
import copy
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

import fb_alerts_live as AL
import fb_platform
import location_watch as lw

# Trimmed from a real api.weather.gov/alerts/active?point= reply: the fields
# the code reads, in the shape the API sends them.
CANNED = json.loads("""
{
  "type": "FeatureCollection",
  "features": [
    {"id": "https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.tor1",
     "type": "Feature",
     "properties": {
       "id": "urn:oid:2.49.0.1.840.0.tor1",
       "areaDesc": "Fulton, GA; Cobb, GA",
       "sent": "2026-09-24T19:02:00-04:00",
       "expires": "2026-09-24T19:45:00-04:00",
       "status": "Actual", "messageType": "Alert",
       "severity": "Extreme", "urgency": "Immediate",
       "event": "Tornado Warning",
       "senderName": "NWS Peachtree City GA",
       "headline": "Tornado Warning issued September 24 at 7:02PM EDT until September 24 at 7:45PM EDT by NWS Peachtree City GA",
       "references": []}},
    {"id": "https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.toa1",
     "type": "Feature",
     "properties": {
       "id": "urn:oid:2.49.0.1.840.0.toa1",
       "areaDesc": "Fulton, GA",
       "expires": "2026-09-24T23:00:00-04:00",
       "status": "Actual", "messageType": "Alert",
       "severity": "Severe", "urgency": "Future",
       "event": "Tornado Watch",
       "senderName": "NWS Peachtree City GA",
       "headline": "Tornado Watch issued September 24 at 3:10PM EDT until September 24 at 11:00PM EDT by NWS Peachtree City GA",
       "references": []}},
    {"id": "https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.heat1",
     "type": "Feature",
     "properties": {
       "id": "urn:oid:2.49.0.1.840.0.heat1",
       "areaDesc": "Fulton, GA",
       "expires": "2026-09-24T20:00:00-04:00",
       "status": "Actual", "messageType": "Alert",
       "severity": "Moderate", "urgency": "Expected",
       "event": "Heat Advisory",
       "senderName": "NWS Peachtree City GA",
       "headline": "Heat Advisory issued September 24 at 4:00AM EDT until September 24 at 8:00PM EDT by NWS Peachtree City GA",
       "references": []}},
    {"id": "https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.wsa1",
     "type": "Feature",
     "properties": {
       "id": "urn:oid:2.49.0.1.840.0.wsa1",
       "areaDesc": "Fulton, GA",
       "expires": "2026-09-25T06:00:00-04:00",
       "status": "Actual", "messageType": "Alert",
       "severity": "Moderate", "urgency": "Future",
       "event": "Winter Storm Watch",
       "senderName": "NWS Peachtree City GA",
       "headline": "Winter Storm Watch by NWS Peachtree City GA",
       "references": []}}
  ]
}
""")

TOR, TOA, HEAT, WSA = (f"urn:oid:2.49.0.1.840.0.{s}"
                       for s in ("tor1", "toa1", "heat1", "wsa1"))
NOW = datetime(2026, 9, 24, 23, 10, tzinfo=timezone.utc)


class _Resp:
    def __init__(self, payload, boom=False):
        self._p, self._boom = payload, boom

    def raise_for_status(self):
        if self._boom:
            raise OSError("503")

    def json(self):
        return self._p


@pytest.fixture
def feed(monkeypatch, tmp_path):
    """A watch store in tmp, a fake feed, and a notifier that records."""
    import requests
    monkeypatch.setattr(lw, "STORE", str(tmp_path / "watches.json"))
    lw._next_alert_poll[0] = 0.0
    state = {"payload": copy.deepcopy(CANNED), "boom": False,
             "calls": [], "told": []}

    def _get(url, params=None, timeout=15, headers=None):
        state["calls"].append({"url": url, "params": params,
                               "headers": headers})
        return _Resp(state["payload"], state["boom"])

    monkeypatch.setattr(requests, "get", _get)
    monkeypatch.setattr(
        fb_platform, "notify",
        lambda title, body, urgency="normal":
            state["told"].append((title, body, urgency)) or True)
    return state


def _told_events(feed):
    return [t.split(": ", 1)[1].split(" — ")[0] for t, _b, _u in feed["told"]]


def test_warnings_and_the_dangerous_watches_notify_by_default(feed):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    fired = lw.check_alerts(notify=True, now=NOW)
    assert [a["event"] for a, _n in fired] == ["Tornado Warning",
                                               "Tornado Watch"]
    assert _told_events(feed) == ["Tornado Warning", "Tornado Watch"], \
        "a Heat Advisory or Winter Storm Watch is opt-in, not the default"
    title, body, urgency = feed["told"][0]
    assert title == "FrostByte: Tornado Warning — Home"
    assert "until September 24 at 7:45PM EDT" in body
    assert urgency == "critical", "an Extreme warning must stay on screen"
    assert feed["told"][1][2] == "normal"


def test_the_poll_asks_for_the_point_with_a_user_agent(feed):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    lw.check_alerts(now=NOW)
    (call,) = feed["calls"]
    assert call["url"] == "https://api.weather.gov/alerts/active"
    assert call["params"] == {"point": "33.6400,-84.4300", "status": "actual"}
    assert call["headers"]["User-Agent"]


def test_one_alert_notifies_once_and_is_remembered_beside_the_watch_file(feed):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    assert len(lw.check_alerts(notify=True, now=NOW)) == 2
    assert lw.check_alerts(notify=True, now=NOW + timedelta(minutes=2)) == []
    assert len(feed["told"]) == 2, "a standing warning rang a second time"
    seen_path = os.path.join(os.path.dirname(lw.STORE), "watch_alerts_seen.json")
    with open(seen_path) as f:
        assert set(json.load(f)["seen"]) == {TOR, TOA}


def test_an_extended_warning_is_a_continuation_not_a_new_alert(feed):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    lw.check_alerts(notify=True, now=NOW)
    tor = feed["payload"]["features"][0]["properties"]
    tor.update(id="urn:oid:2.49.0.1.840.0.tor2", messageType="Update",
               references=[{"identifier": TOR, "sender": "w-nws.webmaster@noaa.gov"}])
    assert lw.check_alerts(notify=True, now=NOW + timedelta(minutes=5)) == []
    # ...but a warning that is genuinely new still rings.
    feed["payload"]["features"].append({"properties": {
        "id": "urn:oid:2.49.0.1.840.0.ffw1", "event": "Flash Flood Warning",
        "severity": "Severe", "headline": "Flash Flood Warning until 10 PM",
        "expires": "2026-09-25T02:00:00+00:00", "references": []}})
    fired = lw.check_alerts(notify=True, now=NOW + timedelta(minutes=7))
    assert [a["event"] for a, _n in fired] == ["Flash Flood Warning"]


def test_two_watches_under_one_warning_get_one_notification(feed):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    lw.add_watch("Office", 33.75, -84.39, [("wind_gust", ">", 40)])
    lw.check_alerts(notify=True, now=NOW)
    assert len(feed["calls"]) == 2
    assert [t for t, _b, _u in feed["told"]][0] == \
        "FrostByte: Tornado Warning — Home, Office"
    assert len(feed["told"]) == 2


def test_no_watches_means_no_request(feed):
    assert lw.check_alerts(notify=True, now=NOW) == []
    assert lw.alerts_tick() == []
    assert feed["calls"] == []


def test_a_dead_feed_records_nothing_so_the_next_poll_still_rings(feed):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    feed["boom"] = True
    assert lw.check_alerts(notify=True, now=NOW) == []
    assert not os.path.exists(lw._seen_path())
    feed["boom"] = False
    assert len(lw.check_alerts(notify=True, now=NOW)) == 2


def test_the_user_chooses_what_notifies(feed):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    lw.set_alert_prefs(kinds=["Warning", "Advisory"], events=[])
    fired = lw.check_alerts(notify=True, now=NOW)
    assert {a["event"] for a, _n in fired} == {"Tornado Warning",
                                               "Heat Advisory"}
    # A severity pulls in whatever carries it: Moderate adds the winter watch.
    lw.set_alert_prefs(severities=["moderate"])
    fired = lw.check_alerts(notify=True, now=NOW)
    assert [a["event"] for a, _n in fired] == ["Winter Storm Watch"]
    assert lw.alert_prefs()["severities"] == ["Moderate"]
    # Off is off: not even a request.
    lw.set_alert_prefs(enabled=False)
    n = len(feed["calls"])
    assert lw.check_alerts(notify=True, now=NOW) == []
    assert len(feed["calls"]) == n
    with pytest.raises(ValueError):
        lw.set_alert_prefs(kinds=["Warnings"])
    assert lw.set_alert_prefs(reset=True) == lw.DEFAULT_ALERT_PREFS


def test_prefs_live_in_the_watch_file_and_survive_a_rule_check(feed, monkeypatch):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    lw.set_alert_prefs(kinds=["Watch"])
    monkeypatch.setattr(lw, "_evaluate", lambda w, notify=False: [])
    lw.check_all()
    assert lw.alert_prefs()["kinds"] == ["Watch"]


def test_a_minute_heartbeat_polls_every_90_s_on_average(feed, monkeypatch):
    import time
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    assert len(lw.alerts_tick()) == 2
    polled_at = [clock[0]]
    for _ in range(12):                      # twelve once-a-minute ticks
        clock[0] += 60
        if lw.alerts_tick() is not None:
            polled_at.append(clock[0])
    gaps = [b - a for a, b in zip(polled_at, polled_at[1:])]
    assert min(gaps) >= 60, "polled twice inside one heartbeat"
    assert sum(gaps) / len(gaps) == pytest.approx(90, abs=10)
    assert len(feed["calls"]) == len(polled_at)
    # A heartbeat that stalled for an hour polls once, not forty times.
    clock[0] += 3600
    assert lw.alerts_tick() is not None
    clock[0] += 60
    assert lw.alerts_tick() is None


def test_expired_ids_are_forgotten(feed):
    lw.add_watch("Home", 33.64, -84.43, [("high_temp", ">", 95)])
    lw.check_alerts(now=NOW)
    feed["payload"] = {"features": []}
    lw.check_alerts(now=NOW + timedelta(days=2))
    assert lw._load_seen()["seen"] == {}


def test_kind_is_read_off_the_event_name():
    assert lw.alert_kind("Tornado Warning") == "Warning"
    assert lw.alert_kind("Special Weather Statement") == "Statement"
    assert lw.alert_kind("Civil Emergency Message") == "Emergency"
    assert lw.alert_kind("Air Quality Alert") == "Other"


def test_the_parser_carries_the_id_and_what_it_updates():
    feats = copy.deepcopy(CANNED["features"])
    feats[0]["properties"]["references"] = [{"identifier": "urn:old"}]
    out = AL.parse_features(feats)
    assert out[0]["id"] == TOR and out[0]["references"] == ["urn:old"]
    assert out[0]["message_type"] == "Alert"
    assert AL.point_alerts(None, 1) is None
    assert AL.point_alerts(95, 0) is None


def test_a_radar_threat_to_a_saved_place_rings_once_then_on_escalation(feed):
    """FrostByte's own detections (nexrad_storms.threats): a rotating cell
    bound for a watched point notifies once per (radar, place, cell),
    again when the kind escalates or twenty minutes on, never with alerts
    off or without a watch."""
    from datetime import datetime, timedelta, timezone
    said = feed["told"]
    lw.add_watch("Home", 35.2, -101.8, [])
    t0 = datetime(2026, 9, 30, 3, 0, tzinfo=timezone.utc)
    rot = {"place": "Home", "cell": "U9", "kind": "rot", "eta_min": 14.0,
           "at": (t0 + timedelta(minutes=14)).isoformat(), "miss_km": 2.0}
    assert lw.storm_alerts("KAMA", t0.isoformat(), [rot], now=t0) == [rot]
    assert said[-1][0].startswith("FrostByte radar: deep rotation")
    assert "in 14 min (03:14Z)" in said[-1][1] and said[-1][2] == "normal"
    # The next volume, same cell, same place: quiet.
    later = t0 + timedelta(minutes=6)
    assert lw.storm_alerts("KAMA", later.isoformat(), [rot], now=later) == []
    # Debris on it now: that rings, critical.
    tds = dict(rot, kind="tds", eta_min=8.0)
    assert lw.storm_alerts("KAMA", later.isoformat(), [tds], now=later) == [tds]
    assert said[-1][2] == "critical" and "tornado debris" in said[-1][0]
    # Twenty minutes on, still there: once more.
    again = later + timedelta(minutes=21)
    assert lw.storm_alerts("KAMA", again.isoformat(), [tds], now=again) == [tds]
    # Another radar's cell at the same place is its own key.
    assert lw.storm_alerts("KFDR", again.isoformat(), [tds], now=again) == [tds]
    n = len(said)
    lw.set_alert_prefs(enabled=False)
    assert lw.storm_alerts("KAMA", again.isoformat(), [rot], now=again) == []
    assert len(said) == n

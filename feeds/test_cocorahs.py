#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
test_cocorahs — reading the CoCoRaHS daily export, and the neighbor test.

The CSV fixture is the export's real header and row shape (2026-09-23), with
the station rows trimmed and a few cells edited to exercise trace, missing,
a duplicate filing and a keyed-in-wrong decimal.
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
from datetime import date

import pytest

import fb_cocorahs as C


HEAD = ("ObservationDate,ObservationTime,EntryDateTime,StationNumber,"
        "StationName,Latitude,Longitude,TotalPrecipAmt,NewSnowDepth,"
        "NewSnowSWE,TotalSnowDepth,TotalSnowSWE,DateTimeStamp\n")

CSV = HEAD + (
    "2026-09-23, 04:00 AM, 2026-09-23 04:01 AM, GA-BY-1, Nahunta 6 S, "
    "31.12, -81.93, 0.69, 0.0, NA, NA, NA, 2026-09-23 08:01 AM\n"
    "2026-09-23, 07:00 AM, 2026-09-23 07:05 AM, GA-CU-34, Evans 4.2 W, "
    "33.5223353, -82.21715, T, NA, NA, NA, NA, 2026-09-23 11:05 AM\n"
    "2026-09-23, 07:00 AM, 2026-09-23 07:10 AM, GA-PE-3, Byron 3.0 S, "
    "32.6085725, -83.756026, NA, NA, NA, NA, NA, 2026-09-23 11:10 AM\n"
    # the same gauge filed twice; the later entry is the correction
    "2026-09-23, 07:00 AM, 2026-09-23 07:02 AM, GA-FL-9, Rome 2 N, "
    "34.29, -85.17, 12.00, NA, NA, NA, NA, 2026-09-23 11:02 AM\n"
    "2026-09-23, 07:00 AM, 2026-09-23 09:40 AM, GA-FL-9, Rome 2 N, "
    "34.29, -85.17, 1.20, NA, NA, NA, NA, 2026-09-23 13:40 AM\n"
    # no position, dropped
    "2026-09-23, 07:00 AM, 2026-09-23 07:00 AM, GA-XX-1, Nowhere, "
    ", , 0.10, NA, NA, NA, NA, 2026-09-23 11:00 AM\n"
)


def _by_id(reps):
    return {r["id"]: r for r in reps}


def test_parse_amounts_trace_and_missing():
    r = _by_id(C.parse_csv(CSV))
    assert r["GA-BY-1"]["pcpn"] == pytest.approx(0.69)
    assert r["GA-BY-1"]["trace"] is False
    assert r["GA-BY-1"]["snow"] == 0.0
    assert r["GA-CU-34"]["pcpn"] == 0.0 and r["GA-CU-34"]["trace"] is True
    # missing is not zero
    assert r["GA-PE-3"]["pcpn"] is None
    assert r["GA-PE-3"]["depth"] is None


def test_parse_keeps_the_last_entry_and_drops_no_position():
    r = _by_id(C.parse_csv(CSV))
    assert r["GA-FL-9"]["pcpn"] == pytest.approx(1.20)
    assert "GA-XX-1" not in r
    assert len(r) == 4


def _rep(i, lat, lon, p):
    return dict(id=f"S{i}", lat=lat, lon=lon, pcpn=p, trace=False)


def test_buddy_check_marks_a_lone_decimal_slip():
    reps = [_rep(0, 35.00, -97.00, 8.50)]
    reps += [_rep(i, 35.00 + 0.03 * i, -97.00 + 0.02 * i, 0.05)
             for i in range(1, 6)]
    assert C.buddy_check(reps) == 1
    assert reps[0]["suspect"] is True
    assert not any(r["suspect"] for r in reps[1:])


def test_buddy_check_leaves_a_real_cell_alone():
    # a 4 inch storm with one neighbor catching an inch is weather, not a typo
    reps = [_rep(0, 35.00, -97.00, 4.00), _rep(1, 35.05, -97.00, 1.00),
            _rep(2, 35.00, -97.06, 0.05), _rep(3, 34.95, -97.00, 0.00)]
    assert C.buddy_check(reps) == 0


def test_buddy_check_needs_neighbors_to_judge():
    reps = [_rep(0, 35.00, -97.00, 9.00), _rep(1, 35.05, -97.00, 0.00),
            _rep(2, 36.50, -97.00, 0.00)]            # ~165 km away
    assert C.buddy_check(reps) == 0


def test_ttl_follows_the_report_date(monkeypatch):
    monkeypatch.setattr(C, "_today_us", lambda: date(2026, 9, 24))
    assert C._ttl(date(2026, 9, 24)) < C._ttl(date(2026, 9, 23)) \
        < C._ttl(date(2026, 9, 20)) < C._ttl(date(2026, 8, 1))

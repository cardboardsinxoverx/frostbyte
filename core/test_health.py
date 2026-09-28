"""Tests for fb_health: the error journal grouped into repeating problems.

The lines below are the shapes the journal really held on 2026-09-27/28,
when three loops had been failing for a week without anyone seeing them.
The grouping has one job: the same failure over many charts or storms is ONE
row, and two different products failing are two.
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
import datetime as dt

import fb_health as H

NOW = dt.datetime(2026, 9, 27, 12, 0)


def _e(where, msg, minutes_ago=10, lvl="WARNING"):
    t = NOW - dt.timedelta(minutes=minutes_ago)
    return {"t": t.isoformat(timespec="seconds"), "lvl": lvl,
            "where": where, "msg": msg}


def _invalid(label, sub, minutes_ago=10):
    return _e(f"analysis: {label}",
              f"argument command: invalid choice: '{sub}' (choose from "
              f"'mslp', 'surfrh', 'surfdew', 'apptemp', 'wind300')",
              minutes_ago)


def _rota(label, minutes):
    return _e("frostbyte_gui.py:23905",
              f"analysis rota: {label} failed (exit 2, see log) — cooling "
              f"down {minutes} min")


def _trop(product, sid, line=24305, minutes_ago=10):
    return _e(f"frostbyte_gui.py:{line}",
              f"tropical auto-build: ✘ {product} · INVEST ({sid}) failed "
              f"(exit 1)", minutes_ago)


def test_one_failure_over_many_charts_is_one_family():
    a = H.family(_invalid("700-500 mb Lapse Rate", "lr75"))
    b = H.family(_invalid("Sfc-6 km Bulk Shear", "shear6"))
    assert a[0] == b[0] and a[1] == "analysis"
    assert a[3] != b[3], "the chart is the variant, not the family"
    # The rota's own line carries the chart in the MESSAGE, and its cooldown
    # minutes change every lap.
    assert H.family(_rota("700-500 mb Lapse Rate", 20))[0] == \
        H.family(_rota("Sfc-6 km Bulk Shear", 40))[0]


def test_a_moved_line_number_is_the_same_place():
    assert H.family(_trop("Shear trend", "WP932026", 24305))[0] == \
        H.family(_trop("Shear trend", "WP922026", 19853))[0]


def test_two_products_failing_are_two_problems():
    assert H.family(_trop("Shear trend", "WP932026"))[0] != \
        H.family(_trop("SST anomaly", "WP932026"))[0]


def test_repeating_means_five_in_the_window():
    rows = [_trop("Shear forecast", "WP932026", minutes_ago=80 * i)
            for i in range(4)]
    assert H.repeating(rows, now=NOW) == []
    rows.append(_trop("Shear forecast", "WP922026", minutes_ago=400))
    fams = H.repeating(rows, now=NOW)
    assert len(fams) == 1
    f = fams[0]
    assert f["count"] == 5 and f["variants"] == 2
    assert f["example"]["msg"].startswith("tropical auto-build: ✘ Shear forecast")
    assert H.link_text(fams) == "⚠ 1 problem repeating"


def test_only_failures_inside_the_window_and_after_seen_count():
    rows = [_invalid(f"Chart {i}", f"c{i}") for i in range(6)]
    old = [_invalid("Chart", "c", minutes_ago=25 * 60) for _ in range(6)]
    notes = [_e("fb_errlog", "journal trimmed to the newest 2795 entries",
                lvl=lvl) for lvl in ("NOTE", "REFUSED") for _ in range(6)]
    assert len(H.repeating(rows + old + notes, now=NOW)) == 1
    assert H.repeating(old + notes, now=NOW) == []
    # Marked seen five minutes ago: the six lines ten minutes ago are old news.
    assert H.repeating(rows, now=NOW,
                       since=NOW - dt.timedelta(minutes=5)) == []


def test_the_week_that_prompted_it_reads_as_one_row_per_problem():
    rows = []
    for i in range(98):
        rows.append(_invalid(f"Chart {i}", f"c{i}"))
        rows.append(_rota(f"Chart {i}", 20 + i))
    rows += [_trop("Shear trend", "WP932026", minutes_ago=80 * i)
             for i in range(6)]
    fams = H.repeating(rows, now=NOW)
    assert [(f["count"], f["variants"]) for f in fams] == \
        [(98, 98), (98, 98), (6, 1)]
    text = H.as_text(fams)
    assert "98× over" in text and "98 different items" in text
    assert H.link_text(fams) == "⚠ 3 problems repeating"


def test_a_line_with_no_stamp_is_skipped_not_fatal():
    rows = [{"lvl": "RAW", "where": "journal", "msg": "{not json"},
            {"t": "", "lvl": "ERROR", "where": "x", "msg": "y"}]
    assert H.repeating(rows, now=NOW) == []

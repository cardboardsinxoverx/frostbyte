#!/usr/bin/env python3
"""
test_tc_ace.py -- offline regression tests for the cumulative ACE product.

No network: everything runs against synthetic b-deck text. Run under BOTH
interpreters (they straddle the pandas 2 -> 3 break, and matplotlib differs):

    ./.venv-1/bin/python3 test_tc_ace.py
    ./frostbyte/bin/python test_tc_ace.py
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

import math
import unittest
from datetime import datetime, timezone

from tc_ace import (ace_fixes, cum_series, parse_bdeck, resolve_ids,
                    _season_year, _union_rows)

UTC = timezone.utc


def _line(dtg, vmax, mslp, state, name="", rad="34"):
    # Fields 11-27 per the ATCF spec: RAD, WINDCODE, RAD1-4, POUTER, ROUTER,
    # RMW, GUSTS, EYE, SUBREGION, MAXSEAS, INITIALS, DIR, SPEED, STORMNAME.
    tail = (f", {rad}, NEQ,  120,  100,   80,   90, 1008,  1012,   15,   40, "
            f"  0, W,   0, ABC, 290,   8, {name}, S, 12, ...")
    return (f"WP, 12, {dtg},   , BEST,   0, 128N, 1783E, {vmax:>4}, {mslp}, "
            f"{state}{tail}")


class ParseTests(unittest.TestCase):
    def test_radii_repeats_dedupe_to_one_fix(self):
        # One DTG filed three times (34/50/64-kt radii) must be ONE fix --
        # counting them all triples the ACE.
        text = "\n".join(_line("2026072712", 65, 980, "XX", rad=r)
                         for r in ("34", "50", "64"))
        rows, _ = parse_bdeck(text)
        self.assertEqual(len(rows), 1)
        t = datetime(2026, 7, 27, 12, tzinfo=UTC)
        self.assertEqual(rows[t]["vmax"], 65.0)

    def test_non_best_lines_ignored(self):
        text = _line("2026072712", 65, 980, "XX").replace("BEST", "CARQ")
        rows, _ = parse_bdeck(text)
        self.assertEqual(rows, {})

    def test_last_valid_name_wins(self):
        # Early fixes carry TWELVE-style placeholders; the assigned name
        # appears later and must win.
        text = "\n".join([_line("2026072700", 30, 1002, "XX", name="TWELVE"),
                          _line("2026072706", 35, 1000, "XX", name="DOLPHIN")])
        _, name = parse_bdeck(text)
        self.assertEqual(name, "DOLPHIN")

    def test_zero_and_missing_become_nan(self):
        text = _line("2026072712", 0, -999, "XX")
        rows, _ = parse_bdeck(text)
        t = datetime(2026, 7, 27, 12, tzinfo=UTC)
        self.assertTrue(math.isnan(rows[t]["vmax"]))
        self.assertTrue(math.isnan(rows[t]["mslp"]))


class GateTests(unittest.TestCase):
    def _rows(self, *fixes):
        return {datetime.strptime(d, "%Y%m%d%H").replace(tzinfo=UTC):
                {"vmax": float(v), "mslp": float("nan"), "state": s}
                for d, v, s in fixes}

    def test_typed_deck_gates_on_tropical_state(self):
        # NHC-style deck: a 40-kt EX fix must NOT count, the TS fixes do.
        rows = self._rows(("2026071700", 40, "EX"),
                          ("2026071706", 40, "TS"),
                          ("2026071712", 50, "TS"))
        total = sum(f[3] for f in ace_fixes(rows))
        self.assertAlmostEqual(total, (40 * 40 + 50 * 50) / 1e4)

    def test_untyped_deck_gates_on_vmax_alone(self):
        # JTWC deck: every state is XX -- a state gate would zero the basin.
        rows = self._rows(("2026072700", 30, "XX"),
                          ("2026072706", 40, "XX"))
        total = sum(f[3] for f in ace_fixes(rows))
        self.assertAlmostEqual(total, (40 * 40) / 1e4)

    def test_sub_gale_never_counts(self):
        rows = self._rows(("2026072700", 30, "TS"))
        self.assertEqual(sum(f[3] for f in ace_fixes(rows)), 0.0)

    def test_off_synoptic_hour_excluded(self):
        rows = self._rows(("2026072703", 100, "XX"),
                          ("2026072706", 100, "XX"))
        total = sum(f[3] for f in ace_fixes(rows))
        self.assertAlmostEqual(total, 1.0)

    def test_subtropical_storm_counts(self):
        rows = self._rows(("2026071700", 45, "SS"), ("2026071706", 45, "LO"))
        total = sum(f[3] for f in ace_fixes(rows))
        self.assertAlmostEqual(total, (45 * 45) / 1e4)

    def test_mixed_deck_gates_per_fix(self):
        # A typed bank merged with an untyped (TCVitals-style) live source:
        # the XX fixes must gate on vmax alone, not be zeroed by the typed
        # rows elsewhere in the deck.
        rows = self._rows(("2026071700", 40, "EX"),
                          ("2026071706", 40, "TS"),
                          ("2026071712", 90, "XX"))
        total = sum(f[3] for f in ace_fixes(rows))
        self.assertAlmostEqual(total, (40 * 40 + 90 * 90) / 1e4)


class SeriesTests(unittest.TestCase):
    def test_cum_series_steps_land_on_their_fix(self):
        rows = {datetime(2026, 7, 27, h, tzinfo=UTC):
                {"vmax": 50.0, "mslp": float("nan"), "state": "XX"}
                for h in (0, 6, 12)}
        ts, ys = cum_series(ace_fixes(rows))
        self.assertEqual(ys[0], 0.0)              # starts flat at zero
        self.assertEqual(ts[0], ts[1])            # jump lands ON the first fix
        self.assertAlmostEqual(ys[-1], 3 * 0.25)
        self.assertTrue(all(b >= a for a, b in zip(ys, ys[1:])))

    def test_empty(self):
        self.assertEqual(cum_series([]), ([], []))


class MergeTests(unittest.TestCase):
    def test_live_wins_but_finite_base_fields_survive(self):
        t = datetime(2026, 7, 27, 0, tzinfo=UTC)
        base = {t: {"vmax": 30.0, "mslp": 1002.0, "state": "TS"}}
        live = {t: {"vmax": 35.0, "mslp": float("nan"), "state": "XX"}}
        out = _union_rows(base, live)
        self.assertEqual(out[t]["vmax"], 35.0)    # live wins where finite
        self.assertEqual(out[t]["mslp"], 1002.0)  # base survives NaN
        self.assertEqual(out[t]["state"], "TS")   # typed state survives XX


class ResolveTests(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(resolve_ids("WP122026")["atcf"], "WP122026")
        self.assertEqual(resolve_ids("wp122026")["basin"], "WP")
        self.assertEqual(resolve_ids("12W", default_year="2026")["atcf"], "WP122026")
        self.assertEqual(resolve_ids("AL05", default_year="2026")["atcf"], "AL052026")
        self.assertIsNone(resolve_ids("NONSENSE"))

    def test_season_year_rolls_for_sh_only(self):
        # SH seasons run Jul-Jun and are named for the LATER calendar year.
        self.assertEqual(_season_year("SH", datetime(2026, 8, 3, tzinfo=UTC)), "2027")
        self.assertEqual(_season_year("SH", datetime(2026, 3, 1, tzinfo=UTC)), "2026")
        self.assertEqual(_season_year("WP", datetime(2026, 8, 3, tzinfo=UTC)), "2026")
        self.assertEqual(_season_year("AL", datetime(2026, 12, 31, tzinfo=UTC)), "2026")

    def test_bare_sh_id_gets_season_year(self):
        got = resolve_ids("12S")
        self.assertEqual(got["year"], _season_year("SH"))
        # An embedded year always wins over the season default.
        self.assertEqual(resolve_ids("SH122026")["year"], "2026")


if __name__ == "__main__":
    unittest.main(verbosity=2)

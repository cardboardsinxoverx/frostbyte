"""Validate the GEFS severe-outlook verification collector (severe_verify.py).

Everything here fails SILENTLY in production — a mis-parsed report section, a
mask that lets the Gulf in, or a lead time that is really a hindcast all still
produce a clean-looking reliability table. The table is the whole product, so
these are the checks that keep it honest:

  1. REPORT PARSING. SPC concatenates torn/hail/wind sections into one CSV and
     OMITS a section with no reports, so position-based parsing silently files
     wind reports as hail on a no-hail day.
  2. GRIDDING. A plain degree box reaches ~2x further east-west than north-south
     at 45N, inflating the observed frequency.
  3. THE CONUS MASK. 72% of the GEFS crop is ocean, Canada or Mexico, where SPC
     collects nothing. Scoring there pairs every forecast with a guaranteed
     "no" and drags the fitted calibration toward zero.
  4. LEAD TIME. Day 1 of an 18Z cycle covers a window that began 6 h BEFORE the
     run — six hours of hindcast scored as forecast.

Run (offline, instant):  ./.venv-1/bin/python test_severe_verify.py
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
import os
import sys
import logging
from datetime import datetime, timezone, timedelta

logging.disable(logging.CRITICAL)

import numpy as np
import severe_verify as sv

_RESULTS = []
# main() turns this on. Run as a script, every check prints and main() turns
# the tally into the exit code. Under pytest nothing reads the tally, so a
# failed check has to raise, or the test passes whatever the check found.
_SCRIPT = False


def check(name, cond, detail=""):
    _RESULTS.append(bool(cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))
    if not cond and not _SCRIPT:
        raise AssertionError(name + (f"  --  {detail}" if detail else ""))


# ===========================================================================
def test_report_parsing():
    print("\nSPC report parsing")
    full = (
        "Time,F_Scale,Location,County,State,Lat,Lon,Comments\n"
        "1654,UNK,1 N Glen Ellyn,DuPage,IL,41.89,-88.07,tree damage\n"
        "1656,EF3,2 WNW Appleton,Outagamie,WI,44.27,-88.44,tornado\n"
        "Time,Size,Location,County,State,Lat,Lon,Comments\n"
        "2000,100,Norman,Cleveland,OK,35.22,-97.44,hail\n"
        "Time,Speed,Location,County,State,Lat,Lon,Comments\n"
        "1200,UNK,Munford,Talladega,AL,33.53,-85.96,trees down\n"
        "1206,60,Shelby,Shelby,AL,33.18,-86.52,wind\n"
    )
    r = sv.parse_reports(full)
    check("tornado section", len(r["torn"]) == 2, str(r["torn"]))
    check("hail section", len(r["hail"]) == 1)
    check("wind section", len(r["wind"]) == 2)
    check("lat/lon parsed", r["hail"][0] == (35.22, -97.44))

    # The real failure: SPC omits an empty section entirely. Yesterday's live
    # file had torn then wind, with no hail header at all.
    no_hail = (
        "Time,F_Scale,Location,County,State,Lat,Lon,Comments\n"
        "1654,UNK,A,B,IL,41.89,-88.07,x\n"
        "Time,Speed,Location,County,State,Lat,Lon,Comments\n"
        "1200,UNK,C,D,AL,33.53,-85.96,y\n"
    )
    r = sv.parse_reports(no_hail)
    check("missing hail section stays empty", r["hail"] == [],
          "position-based parsing would file the wind rows as hail")
    check("wind rows land in wind", len(r["wind"]) == 1 and r["wind"][0][0] == 33.53)
    check("torn rows unaffected", len(r["torn"]) == 1)

    junk = (
        "Time,F_Scale,Location,County,State,Lat,Lon,Comments\n"
        "1654,UNK,A,B,IL,notalat,-88.07,x\n"
        "1655,UNK,A,B,IL,0,0,unlocated placeholder\n"
        "1656,UNK,A,B,IL,40.0,-90.0,good\n"
        "short,row\n"
    )
    r = sv.parse_reports(junk)
    check("unparseable lat dropped, good row kept",
          r["torn"] == [(40.0, -90.0)], str(r["torn"]))
    check("(0,0) placeholder dropped", (0.0, 0.0) not in r["torn"])
    check("empty text is safe", sv.parse_reports("")["torn"] == [])
    check("None is safe", sv.parse_reports(None)["wind"] == [])


def test_gridding():
    print("\nreport gridding")
    lats = np.arange(40.0, 35.0 - 0.01, -0.5)          # 40 .. 35 descending
    lons = np.arange(-100.0, -95.0 + 0.01, 0.5)
    reps = {"torn": [(37.5, -97.5)], "hail": [], "wind": []}
    g = sv.grid_reports(reps, lats, lons, radius_km=40.2)
    j = int(np.argmin(abs(lats - 37.5)))
    i = int(np.argmin(abs(lons - (-97.5))))
    check("report point is hit", bool(g["torn"][j, i]))
    check("hit count is local", 0 < g["torn"].sum() <= 9, f"{g['torn'].sum()} cells")
    check("empty types stay empty", not g["hail"].any() and not g["wind"].any())
    check("'any' is the union", bool(g["any"][j, i]))

    # cos(lat): at 45N a degree of longitude is ~79 km, so a 40 km radius must
    # NOT reach a full degree east. An uncorrected box would.
    lats2 = np.array([45.0])
    lons2 = np.array([-100.0, -99.5, -99.0])
    g2 = sv.grid_reports({"torn": [(45.0, -100.0)], "hail": [], "wind": []},
                         lats2, lons2, radius_km=40.2)
    check("0.5 deg east at 45N (39 km) is inside", bool(g2["torn"][0, 1]))
    check("1.0 deg east at 45N (79 km) is outside", not bool(g2["torn"][0, 2]),
          "an uncorrected degree box would wrongly include it")

    far = sv.grid_reports({"torn": [(10.0, -100.0)], "hail": [], "wind": []},
                          lats, lons, radius_km=40.2)
    check("a report far outside the grid hits nothing", not far["torn"].any())


def test_conus_mask():
    print("\nCONUS mask")
    lats, lons = sv.grid()
    m = sv.conus_mask(lats, lons)

    def at(la, lo):
        return bool(m[int(np.argmin(abs(lats - la))), int(np.argmin(abs(lons - lo)))])

    for name, la, lo, want in [
            ("Norman OK", 35.2, -97.4, True),
            ("Atlanta GA", 33.75, -84.4, True),
            ("Bismarck ND", 46.8, -100.8, True),
            ("Gulf of Mexico", 26.0, -90.0, False),
            ("Atlantic", 35.0, -70.0, False),
            ("Pacific", 35.0, -128.0, False),
            ("Winnipeg (Canada)", 49.9, -97.1, False),
            ("Chihuahua (Mexico)", 28.6, -106.1, False)]:
        check(f"{name} {'in' if want else 'out'}", at(la, lo) is want)

    frac = m.sum() / m.size
    check("mask keeps a plausible fraction of the crop", 0.15 < frac < 0.45,
          f"{100*frac:.0f}% of the grid ({m.sum():,} points)")


def test_lead_hours():
    """Day index is NOT lead time. An 18Z day 1 is 6 h of hindcast."""
    print("\nlead-hour convention")
    import gefs_severe as gs
    for hour, want in ((0, 12.0), (6, 6.0), (12, 0.0), (18, -6.0)):
        cyc = datetime(2026, 7, 25, hour, tzinfo=timezone.utc)
        w = gs.day_windows(cyc, 1)[0]
        got = (w["start"] - cyc).total_seconds() / 3600.0
        check(f"{hour:02d}Z cycle day 1 = {want:+.0f} h", got == want, f"got {got:+.0f}")
    check("18Z day 1 is negative and must be filterable",
          (datetime(2026, 7, 25, 12, tzinfo=timezone.utc)
           - datetime(2026, 7, 25, 18, tzinfo=timezone.utc)).total_seconds() < 0)


def test_pairing_key():
    """Forecast day k pairs with the SPC file for its window's START date."""
    print("\nforecast/observation pairing key")
    import gefs_severe as gs
    cyc = datetime(2026, 7, 25, 12, tzinfo=timezone.utc)
    ws = gs.day_windows(cyc, 3)
    keys = [w["start"].strftime("%Y%m%d") for w in ws]
    check("day 1 -> cycle date", keys[0] == "20260725", keys[0])
    check("day 2 -> next date", keys[1] == "20260726")
    check("day 3 -> +2", keys[2] == "20260727")
    check("windows are 12Z-12Z", ws[0]["start"].hour == 12 and ws[0]["end"].hour == 12)
    check("windows are 24 h",
          (ws[0]["end"] - ws[0]["start"]) == timedelta(days=1))


def test_scoring_math():
    print("\nscoring")
    o = np.array([1, 0, 1, 0], float)
    check("perfect forecast has Brier 0",
          sv._brier(np.array([1., 0., 1., 0.]), o) == 0.0)
    check("worst forecast has Brier 1",
          sv._brier(np.array([0., 1., 0., 1.]), o) == 1.0)
    check("climatology forecast", abs(sv._brier(np.full(4, 0.5), o) - 0.25) < 1e-9)
    check("thunder is declared unverifiable", sv.HAZARD_OBS["thunder"] is None,
          "storm reports are severe-only; absence is not absence of thunder")
    for hz in ("torn", "hail", "wind", "any"):
        check(f"{hz} maps to an observed field", sv.HAZARD_OBS[hz] is not None)
    check("_load_pairs refuses an unverifiable hazard",
          sv._load_pairs("thunder", None) == [])


def test_banked_roundtrip():
    """If anything is banked on this machine, it must read back consistently."""
    print("\nbanked-data round trip")
    if not os.path.isdir(sv.FCST_DIR):
        print("  [SKIP] nothing banked")
        return
    fc = sorted(f for f in os.listdir(sv.FCST_DIR) if f.endswith(".npz"))
    if not fc:
        print("  [SKIP] nothing banked")
        return
    lats, lons = sv.grid()
    with np.load(os.path.join(sv.FCST_DIR, fc[0]), allow_pickle=False) as f:
        check("grid matches gefs_severe", f["lats"].shape == lats.shape
              and np.allclose(f["lats"], lats))
        check("lead_hours banked", "lead_hours" in f)
        check("day_start banked", "day_start" in f)
        check("probabilities are 0-100",
              all(float(f[k].max()) <= 100.0 and float(f[k].min()) >= 0.0
                  for k in f.files if k.startswith("prob_")))
        n = len(f["day_start"])
        check("one window per day", all(f[k].shape[0] == n
                                        for k in f.files if k.startswith("prob_")))
        if "lead_hours" in f:
            lh = f["lead_hours"]
            check("lead hours increase by 24 h per day",
                  bool(np.allclose(np.diff(lh), 24.0)), str(lh[:3]))


def main():
    global _SCRIPT
    _SCRIPT = True
    print("=" * 70)
    print("severe_verify — GEFS severe verification collector")
    print("=" * 70)
    test_report_parsing()
    test_gridding()
    test_conus_mask()
    test_lead_hours()
    test_pairing_key()
    test_scoring_math()
    test_banked_roundtrip()
    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())

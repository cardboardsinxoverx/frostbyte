"""Validate the GEFS severe engine's probability construction (gefs_severe.py).

Every failure mode here is SILENT. A degenerate neighbourhood, a CIN gate that
inverted with a GRIB table change, or a stale member cache all still produce a
clean-looking 14-panel chart — just one showing the wrong numbers. Specifically:

  1. NEIGHBOURHOOD GEOMETRY. A degree of longitude is 30 km at 57N and 53 km at
     17N, so one square footprint reaches ~75% further east-west in the south
     than in the north. And a radius under ~44 km reaches no adjacent point at
     all on a 0.5-deg grid, silently dilating nothing.
  2. NMEP ORDERING. Dilating each member before averaging can only ever ADD
     members at a point. If it ever subtracts, the construction is wrong.
  3. CIN SIGN. NCEP writes CIN negative. Stored as a raw value, a table change
     that flipped it would turn `cin <= 150` into an always-true no-op and
     nobody would notice; stored as a magnitude, it cannot.
  4. CACHE VERSION. A member npz from an older build is missing whole
     ingredient arrays. Skipping those members rather than refetching them
     yields a confident field of zeroes.
  5. RECIPE IDENTITY. Banked verification pairs are only poolable within one
     recipe. If the hash misses a threshold change, two different products get
     fitted into one calibration curve.

Run (offline, instant):  ./.venv-1/bin/python test_gefs_severe.py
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
import shutil
import logging
import tempfile
from datetime import datetime, timezone

logging.disable(logging.CRITICAL)

import numpy as np
import gefs_severe as gs

_RESULTS = []
# main() turns this on. Run as a script, every check prints and main() turns
# the tally into the exit code. Under pytest nothing reads the tally, so a
# failed check has to raise, or the test passes whatever the check found.
_SCRIPT = False


def check(name, cond, detail=""):
    _RESULTS.append(bool(cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}"
          + (f"  --  {detail}" if detail else ""))
    if not cond and not _SCRIPT:
        raise AssertionError(name + (f"  --  {detail}" if detail else ""))


# ===========================================================================
def test_footprint_geometry():
    print("\nneighbourhood footprints")
    dy = 111.32 * abs(float(gs.LATS[1] - gs.LATS[0]))
    check("a 0.5-deg row really is ~55.7 km", abs(dy - 55.66) < 0.1, f"{dy:.2f} km")

    # Sub-grid radius: on this grid nothing is within 40 km except the point
    # itself, at every latitude where a lon step exceeds it.
    fps = gs._footprints(30.0)
    check("30 km radius reaches nothing anywhere", fps == [],
          "must return [] so the caller can skip the dilation")

    fps = gs._footprints(100.0)
    check("100 km radius yields several latitude bands", len(fps) >= 2,
          f"{len(fps)} bands")
    widths = [fp.shape[1] for _rows, fp in fps]
    check("footprints are WIDER toward the pole", widths[0] > widths[-1],
          f"north {widths[0]} cells vs south {widths[-1]}")
    check("all footprints odd-sized and centred",
          all(w % 2 == 1 for w in widths)
          and all(fp[fp.shape[0] // 2, fp.shape[1] // 2] for _r, fp in fps))

    # The ellipse must exclude corners that are outside the radius in km even
    # though they are inside the bounding box.
    rows, fp = fps[0]
    hj, hi = fp.shape[0] // 2, fp.shape[1] // 2
    check("far corner excluded from the ellipse", not fp[0, 0],
          "a square footprint would include it")

    # Bands must tile the grid exactly once - a gap would leave rows undilated.
    covered = np.zeros(gs.LATS.size, int)
    for r, _fp in fps:
        covered[r] += 1
    check("bands tile every row exactly once", bool((covered == 1).all()),
          f"min {covered.min()}, max {covered.max()}")


def test_nmep_ordering():
    print("\nNMEP dilation")
    ny, nx = gs.LATS.size, gs.LONS.size
    rng = np.random.default_rng(7)
    flag = rng.random((3, ny, nx)) < 0.05
    out = gs._neighborhood_max(flag, 100.0)
    check("dilation never removes a point", bool((out >= flag).all()))
    check("dilation adds points", int(out.sum()) > int(flag.sum()),
          f"{flag.sum()} -> {out.sum()}")
    check("all-empty stays empty",
          not gs._neighborhood_max(np.zeros((1, ny, nx), bool), 100.0).any())
    check("all-full stays full",
          bool(gs._neighborhood_max(np.ones((1, ny, nx), bool), 100.0).all()))
    check("shape and dtype preserved",
          out.shape == flag.shape and out.dtype == flag.dtype)

    # A point straddling a latitude-band boundary must dilate across it. If the
    # bands were filtered independently there would be a seam.
    fps = gs._footprints(100.0)
    bnd = fps[0][0].stop                       # first interior band boundary
    one = np.zeros((1, ny, nx), bool)
    one[0, bnd, nx // 2] = True
    o = gs._neighborhood_max(one, 100.0)
    rows = np.where(o[0])[0]
    check("dilation crosses a band boundary", rows.min() < bnd <= rows.max(),
          f"boundary row {bnd}, dilated rows {rows.min()}-{rows.max()}")

    # Sub-grid radius must pass the field through untouched, not crash.
    same = gs._neighborhood_max(flag, 30.0)
    check("sub-grid radius is an exact no-op", bool((same == flag).all()))


def test_cin_is_a_magnitude():
    print("\nCIN sign convention")
    ny, nx = 4, 5
    one = np.ones((ny, nx), np.float32)

    def fields(cin_value):
        return {"cape": 1000 * one, "cin": cin_value * one, "apcp": one,
                "u10": one, "v10": one, "t2m": 300 * one, "rh2m": 60 * one,
                "z500": 5500 * one, "t500": 253 * one, "u500": 20 * one,
                "v500": one, "z850": 1500 * one, "t850": 290 * one,
                "u925": 5 * one, "v925": one}

    neg = gs._derive(fields(-75.0))["cin"]
    pos = gs._derive(fields(75.0))["cin"]
    check("negative NCEP CIN becomes a positive magnitude",
          bool(np.allclose(neg, 75.0)), f"got {neg.flat[0]}")
    check("a flipped sign convention gives the SAME magnitude",
          bool(np.allclose(neg, pos)),
          "this is what makes the <=150 gate un-invertible")
    check("cin is a stored ingredient", "cin" in gs.INGREDIENTS)
    check("every hazard gates on cin",
          all("cin" in c for c in gs.CRITERIA.values()))

    # The gate must actually reject a strongly capped profile that otherwise
    # passes every other tornado criterion.
    nstep = 2
    ing = {k: np.zeros((nstep, ny, nx), np.float32) for k in gs.INGREDIENTS}
    ing["cape"][:] = 2000
    ing["shr6"][:] = 40 / gs.KT
    ing["shr1"][:] = 20 / gs.KT
    ing["lcl"][:] = 800
    ing["lr85"][:] = 7.5
    ing["precip"][:] = 5.0
    ing["cin"][:] = 20.0
    check("uncapped profile passes torn criteria",
          bool(gs._apply_criteria(ing, gs.CRITERIA["torn"]).all()))
    ing["cin"][:] = 400.0
    check("hard cap rejects the same profile",
          not gs._apply_criteria(ing, gs.CRITERIA["torn"]).any())


def test_cache_version():
    print("\nmember cache versioning")
    root = tempfile.mkdtemp(prefix="fbsev_")
    old_root = gs.CACHE_ROOT
    gs.CACHE_ROOT = root
    try:
        cyc = datetime(2026, 5, 1, 0, tzinfo=timezone.utc)
        fhrs = [6, 12]
        path = gs._member_cache(cyc, "gec00")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ny, nx = 3, 4
        # A v1 cache: no version key, and no 'cin' array.
        legacy = {k: np.zeros((len(fhrs), ny, nx), np.float32)
                  for k in ("cape", "precip", "shr6", "shr1", "lcl", "lr85",
                            "wind10")}
        np.savez_compressed(path, fhrs=np.array(fhrs),
                            good=np.ones(len(fhrs), bool), **legacy)
        raised = False
        try:
            gs.load_member(cyc, "gec00", fhrs)
        except gs.StaleCache:
            raised = True
        check("a pre-version cache raises StaleCache", raised,
              "silently skipping it would zero the ensemble")

        check("a missing member returns None (not an error)",
              gs.load_member(cyc, "gep99", fhrs) is None)

        # A current cache round-trips.
        stacks = {k: np.full((len(fhrs), ny, nx), 3.0, np.float32)
                  for k in gs.INGREDIENTS}
        gs._save_member(path, fhrs, np.ones(len(fhrs), bool), stacks)
        got = gs.load_member(cyc, "gec00", fhrs)
        check("a current cache loads every ingredient",
              got is not None and set(got) == set(gs.INGREDIENTS))

        # A step-list change must also invalidate.
        raised = False
        try:
            gs.load_member(cyc, "gec00", [6, 12, 18])
        except gs.StaleCache:
            raised = True
        check("a different step list raises StaleCache", raised)
    finally:
        gs.CACHE_ROOT = old_root
        shutil.rmtree(root, ignore_errors=True)


def test_recipe_identity():
    print("\nrecipe hash")
    base = gs.recipe()["id"]
    check("stable across calls", base == gs.recipe()["id"])
    check("neighbourhood is part of the identity",
          gs.recipe(neighborhood_km=150.0)["id"] != base)
    check("smoothing is part of the identity",
          gs.recipe(smooth_sigma=2.0)["id"] != base)

    old = gs.CRITERIA
    try:
        bumped = {h: dict(c) for h, c in old.items()}
        bumped["torn"]["cape"] = (">=", 501.0)
        gs.CRITERIA = bumped
        check("a threshold change changes the id", gs.recipe()["id"] != base,
              "otherwise two products get fitted into one calibration")
    finally:
        gs.CRITERIA = old
    check("restoring the criteria restores the id", gs.recipe()["id"] == base)


def main():
    global _SCRIPT
    _SCRIPT = True
    print("=" * 70)
    print("gefs_severe — severe probability construction")
    print("=" * 70)
    test_footprint_geometry()
    test_nmep_ordering()
    test_cin_is_a_magnitude()
    test_cache_version()
    test_recipe_identity()
    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())

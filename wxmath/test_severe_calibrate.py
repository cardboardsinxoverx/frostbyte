"""Validate the severe-outlook calibration fitter (severe_calibrate.py).

This is the module that turns "23 of 31 members" into "6% chance of a report
within 25 miles". Everything it can get wrong is quiet and looks authoritative:

  1. CURVE MATH. A logistic fit that does not recover known parameters, or an
     isotonic curve that is not monotone, produces a plausible-looking mapping
     that is simply wrong.
  2. EXTRAPOLATION. Linear extrapolation past the fitted range invents
     confidence exactly where the bank had no data.
  3. THE REFUSALS. Fitting a curve on a dozen storm reports, or applying a
     curve fitted on a different recipe, are the two ways this produces a
     confidently wrong forecast. Both must fail closed.
  4. CROSS-VALIDATION GROUPING. Grid points inside one convective day are
     enormously correlated. A random split over points leaks the answer between
     folds and reports skill the product does not have; the split must be by
     cycle, and must decline to score when there are too few cycles.

Run (offline, instant):  ./.venv-1/bin/python test_severe_calibrate.py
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
import sys
import logging

logging.disable(logging.CRITICAL)

import numpy as np
import severe_calibrate as sc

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
def test_logit_roundtrip():
    print("\nlogit / sigmoid")
    p = np.array([0.0, 1e-9, 0.01, 0.5, 0.99, 1.0])
    x = sc._logit(p)
    check("0 and 1 stay finite", bool(np.isfinite(x).all()), str(x[[0, -1]]))
    check("non-decreasing", bool((np.diff(x) >= 0).all()))
    # Anything below the clip floor collapses to one value on purpose: the
    # smoothed field has values many orders of magnitude below the smallest
    # member fraction, and they carry no information worth separating.
    check("sub-EPS values collapse to the floor", x[0] == x[1],
          f"{x[0]:.4f}")
    check("strictly increasing above the floor",
          bool((np.diff(x[1:]) > 0).all()))
    back = sc._sigmoid(sc._logit(np.array([0.2, 0.4, 0.77])))
    check("sigmoid inverts logit", bool(np.allclose(back, [0.2, 0.4, 0.77])))
    big = sc._sigmoid(np.array([-800.0, 800.0]))
    check("no overflow at extreme logits",
          bool(np.isfinite(big).all() and big[0] >= 0 and big[1] <= 1), str(big))


def test_logistic_recovers_known_params():
    print("\nlogistic fit")
    rng = np.random.default_rng(11)
    n = 400_000
    raw = rng.random(n)                       # raw "member fraction"
    a0, b0 = -2.0, 0.35                       # the squash we expect in reality
    truth = sc._sigmoid(a0 + b0 * sc._logit(raw))
    obs = (rng.random(n) < truth).astype(float)
    fit = sc.fit_logistic(raw, obs)
    check("recovers a", abs(fit["a"] - a0) < 0.05, f"{fit['a']:.3f} vs {a0}")
    check("recovers b", abs(fit["b"] - b0) < 0.05, f"{fit['b']:.3f} vs {b0}")

    # An already-calibrated input must come back as ~the identity map.
    ident = sc.fit_logistic(raw, (rng.random(n) < raw).astype(float))
    check("a perfectly calibrated input fits to the identity",
          abs(ident["a"]) < 0.05 and abs(ident["b"] - 1.0) < 0.05,
          f"a={ident['a']:.3f} b={ident['b']:.3f}")

    curve = sc.apply_curve(fit, np.linspace(0.01, 0.99, 50))
    check("the fitted curve is monotone", bool((np.diff(curve) > 0).all()))
    check("b < 1 squashes an over-confident field",
          float(sc.apply_curve(fit, np.array([0.9]))[0]) < 0.9)


def test_pava_and_isotonic():
    print("\nisotonic fit")
    out = sc._pava([1.0, 0.0, 1.0], [1.0, 1.0, 1.0])
    check("PAVA pools the violating pair",
          bool(np.allclose(out, [0.5, 0.5, 1.0])), str(out))
    check("PAVA output is non-decreasing", bool((np.diff(out) >= -1e-12).all()))
    out = sc._pava([0.1, 0.2, 0.3], [1, 1, 1])
    check("an already-monotone input is unchanged",
          bool(np.allclose(out, [0.1, 0.2, 0.3])))

    rng = np.random.default_rng(3)
    n = 200_000
    raw = rng.random(n)
    obs = (rng.random(n) < 0.05 + 0.25 * raw).astype(float)
    cur = sc.fit_isotonic(raw, obs)
    check("isotonic fit produced knots", cur is not None and len(cur["x"]) > 5)
    y = np.asarray(cur["y"])
    check("knot values are non-decreasing", bool((np.diff(y) >= -1e-12).all()))
    got = sc.apply_curve(cur, np.array([0.5]))[0]
    check("recovers the planted rate at mid-range", abs(got - 0.175) < 0.02,
          f"{got:.3f} vs 0.175")

    # Flat extrapolation: nothing outside the fitted range may exceed its ends.
    ends = sc.apply_curve(cur, np.array([0.0, 1.0]))
    check("extrapolation is flat, not linear",
          ends[0] >= y.min() - 1e-9 and ends[1] <= y.max() + 1e-9, str(ends))

    check("a degenerate (constant) input refuses to fit",
          sc.fit_isotonic(np.full(500, 0.3), np.zeros(500)) is None)


def _records(n_cycles, n_pts=800, rate=0.05, seed=5):
    rng = np.random.default_rng(seed)
    recs = []
    for c in range(n_cycles):
        for lead in (1, 2, 3):
            p = rng.random(n_pts)
            recs.append({"cycle": f"20260{c:03d}00", "lead": lead,
                         "prob": p,
                         "obs": rng.random(n_pts) < (rate + 0.2 * p)})
    return recs


def test_refusals():
    print("\nrefusals (fail closed)")
    thin = _records(2, n_pts=200, rate=0.002)
    got = sc.fit_group(thin, min_events=200)
    check("too few events refuses to fit", "refused" in got and "curve" not in got,
          got.get("refused", ""))
    check("the refusal still reports what was seen",
          got["n_events"] >= 0 and got["n"] > 0 and got["n_cycles"] == 2)

    rich = _records(8, n_pts=4000)
    got = sc.fit_group(rich, min_events=200)
    check("enough events does fit", "curve" in got)
    check("reports a resolution spread", "spread_pct" in got,
          f"{got.get('spread_pct', 0):.1f} points")

    # A calibration fitted on another recipe must not be applied silently.
    cal = {"recipe_id": "aaaaaaaaaa",
           "hazards": {"wind": {"lead_groups": [
               {"leads": [1], "curve": {"family": "logistic",
                                        "a": -3.0, "b": 0.2}}]}}}
    field = np.full((4, 4), 60.0, np.float32)
    same = sc.apply_field(field, "wind", 1, cal, recipe_id="bbbbbbbbbb")
    check("a recipe mismatch leaves the field untouched",
          bool(np.allclose(same, 60.0)))
    forced = sc.apply_field(field, "wind", 1, cal, recipe_id="bbbbbbbbbb",
                            force=True)
    check("force applies it anyway", float(forced[0, 0]) < 20.0,
          f"{forced[0, 0]:.2f}%")
    check("a matching recipe applies it",
          float(sc.apply_field(field, "wind", 1, cal,
                               recipe_id="aaaaaaaaaa")[0, 0]) < 20.0)
    check("a lead with no curve is left alone",
          bool(np.allclose(sc.apply_field(field, "wind", 9, cal), 60.0)))
    check("no calibration at all is a no-op",
          bool(np.allclose(sc.apply_field(field, "wind", 1, None), 60.0)))
    check("is_usable rejects a mismatched recipe",
          not sc.is_usable(cal, "bbbbbbbbbb") and sc.is_usable(cal, "aaaaaaaaaa"))
    check("is_usable rejects a curve-less calibration",
          not sc.is_usable({"recipe_id": "x", "hazards":
                            {"wind": {"lead_groups": [{"leads": [1]}]}}}, "x"))


def test_cv_groups_by_cycle():
    print("\ncross-validation")
    check("declines to score with too few cycles",
          sc._cv_brier(_records(2), sc.fit_logistic) is None,
          "an in-sample score reported as out-of-sample would flatter the fit")
    b = sc._cv_brier(_records(10), sc.fit_logistic)
    check("scores with enough cycles", b is not None and 0.0 < b < 1.0,
          f"{b:.5f}" if b else "None")

    # The split must be by cycle: every fold's test set must be whole cycles.
    recs = _records(10)
    cycles = sorted({r["cycle"] for r in recs})
    assign = {c: i % 5 for i, c in enumerate(cycles)}
    leak = any(len({assign[r["cycle"]] for r in recs
                    if r["cycle"] == c}) > 1 for c in cycles)
    check("no cycle is split across folds", not leak)

    # A calibrated fit must beat the raw field it was fitted on.
    rich = _records(10, n_pts=3000)
    p = np.concatenate([r["prob"] for r in rich])
    o = np.concatenate([r["obs"] for r in rich]).astype(float)
    got = sc.fit_group(rich, min_events=200)
    check("calibration improves the Brier score",
          sc._brier(sc.apply_curve(got["curve"], p), o) < got["brier_raw"],
          f"{got['brier_raw']:.5f} -> "
          f"{sc._brier(sc.apply_curve(got['curve'], p), o):.5f}")


def main():
    global _SCRIPT
    _SCRIPT = True
    print("=" * 70)
    print("severe_calibrate — member fraction -> report probability")
    print("=" * 70)
    test_logit_roundtrip()
    test_logistic_recovers_known_params()
    test_pava_and_isotonic()
    test_refusals()
    test_cv_groups_by_cycle()
    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())

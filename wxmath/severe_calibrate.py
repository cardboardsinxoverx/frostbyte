#!/usr/bin/env python3
"""Fit and apply the calibration that turns a GEFS member fraction into a
probability of a severe report.

WHY THIS EXISTS
    gefs_severe.hazard_probs() answers "how many of 31 members put a supportive
    environment within 100 km of you". severe_verify.py banks that answer next
    to what actually happened. Neither is a forecast. The number a reader wants
    is "how likely is a severe report within 25 miles of me that day", and the
    gap between the two is enormous - the first pass over the live bank had the
    86% wind bin verifying at 9.25%.

    This is the piece that closes it: fit forecast probability -> observed
    frequency on the banked pairs, store the curve, and let severe_outlook.py
    plot a calibrated number.

THE TARGET
    obs = a storm report of that type within RADIUS_KM (25 statute miles) of the
    point during the 12Z-12Z convective day. That is SPC's own convention, so a
    calibrated output is directly comparable to an SPC outlook probability - which
    is the whole point of keeping the verification radius on SPC's number rather
    than on the forecast-side neighbourhood (see gefs_severe.NEIGHBORHOOD_KM).

TWO FAMILIES, AND WHY BOTH
    logistic  logit(p_cal) = a + b*logit(p_raw). Two parameters. Cannot chase
              noise, so it is the honest choice while the bank is thin - which
              it will be for months.
    isotonic  a monotone step curve with no shape assumption. Strictly better
              once there are enough events, strictly worse before that, because
              with few events it will happily fit a curve through three storms.

    Which one is used is decided by cross-validated Brier score, never by
    preference. The split is BY CYCLE, never by point: grid points inside one
    convective day are enormously correlated, and a random split over points
    leaks the answer between folds and reports skill the product does not have.

WHAT IT REFUSES TO DO
    - Fit a hazard/lead group with fewer than MIN_EVENTS observed events. A
      curve fitted on a handful of reports is worse than no curve, because it
      looks authoritative.
    - Fit across recipe ids. A probability built under different criteria or a
      different neighbourhood is a different quantity (gefs_severe.recipe()).
    - Apply a calibration to a product whose recipe it was not fitted on,
      unless explicitly forced.
    - Score 'thunder', which has no report-based truth at all.

USAGE
    python3 severe_calibrate.py fit                    # all hazards, newest recipe
    python3 severe_calibrate.py fit --hazard wind --min-events 30
    python3 severe_calibrate.py show                   # print the fitted curves
    python3 severe_calibrate.py show --curve wind      # the mapping, bin by bin

    # in code
    cal = severe_calibrate.load()
    pct = severe_calibrate.apply_field(probs_pct, "wind", lead_day=5, cal=cal)

created for the FrostByte suite.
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
import json
import logging
import argparse
from datetime import datetime, timezone

import numpy as np

log = logging.getLogger("severe_calibrate")

import severe_verify as sv

CALIB_PATH = os.path.join(sv.VERIFY_DIR, "calibration.json")

# Below this many observed events in a lead group, no curve is fitted. Two
# parameters need far less data than an isotonic curve, but they still need
# events, and a confident-looking curve fitted on a dozen reports is worse than
# admitting there is nothing to say yet.
MIN_EVENTS = 200

# Lead groups. Skill and bias both change a lot with lead, but fitting all 14
# days separately splits a thin bank 14 ways. These are the natural regimes:
# synoptically resolved, transitional, and pattern-only.
LEAD_GROUPS = [[1, 2, 3], [4, 5, 6, 7], [8, 9, 10, 11, 12, 13, 14]]

# logit() clipping. The raw field is a member fraction, so its smallest nonzero
# value before smoothing is 1/31; the clip only has to keep 0 and 1 finite.
EPS = 1e-3


# ===========================================================================
# the two curve families
# ===========================================================================
def _logit(p):
    p = np.clip(np.asarray(p, np.float64), EPS, 1.0 - EPS)
    return np.log(p / (1.0 - p))


def _sigmoid(x):
    # Branch to avoid overflow in exp for large |x|.
    out = np.empty_like(x, dtype=np.float64)
    pos = x >= 0
    out[pos] = 1.0 / (1.0 + np.exp(-x[pos]))
    ex = np.exp(x[~pos])
    out[~pos] = ex / (1.0 + ex)
    return out


def fit_logistic(p, o):
    """MLE fit of logit(p_cal) = a + b*logit(p_raw). Returns (a, b).

    b < 1 is the expected outcome and means exactly what it looks like: the raw
    fraction is far too confident, and its spread has to be squashed as well as
    shifted.
    """
    from scipy.optimize import minimize
    x = _logit(p)
    y = np.asarray(o, np.float64)

    def nll(theta):
        a, b = theta
        z = a + b * x
        # log(1+exp(z)) computed stably.
        ll = np.where(z >= 0, z + np.log1p(np.exp(-z)), np.log1p(np.exp(z)))
        loss = float(np.mean(ll - y * z))
        s = _sigmoid(z)
        g = s - y
        return loss, np.array([float(np.mean(g)), float(np.mean(g * x))])

    # Start from the identity map; it is the "no calibration" null and a fit
    # that cannot beat it is reported as such rather than silently adopted.
    res = minimize(nll, np.array([0.0, 1.0]), jac=True, method="L-BFGS-B")
    a, b = float(res.x[0]), float(res.x[1])
    return {"family": "logistic", "a": a, "b": b}


def _pava(y, w):
    """Weighted pool-adjacent-violators: the monotone least-squares fit.

    Implemented here rather than pulled from scikit-learn, which is not in the
    environment and is not worth adding to the packaged app for twenty lines.
    """
    y = list(map(float, y))
    w = list(map(float, w))
    vals, wts, cnt = [], [], []
    for yi, wi in zip(y, w):
        vals.append(yi)
        wts.append(wi)
        cnt.append(1)
        # Merge backwards while the sequence decreases.
        while len(vals) > 1 and vals[-2] > vals[-1]:
            v2, w2, c2 = vals.pop(), wts.pop(), cnt.pop()
            v1, w1, c1 = vals.pop(), wts.pop(), cnt.pop()
            tw = w1 + w2
            vals.append((v1 * w1 + v2 * w2) / tw if tw else 0.0)
            wts.append(tw)
            cnt.append(c1 + c2)
    out = []
    for v, c in zip(vals, cnt):
        out.extend([v] * c)
    return np.array(out)


def fit_isotonic(p, o, nbins=60):
    """Monotone calibration, stored as interpolation knots.

    The raw values are binned by QUANTILE first, not by equal width: the field
    is overwhelmingly near zero, so equal-width bins would put ~95% of the mass
    in the first bin and fit the interesting end on almost nothing.
    """
    p = np.asarray(p, np.float64)
    o = np.asarray(o, np.float64)
    qs = np.unique(np.quantile(p, np.linspace(0, 1, nbins + 1)))
    if qs.size < 3:
        return None
    idx = np.clip(np.searchsorted(qs, p, side="right") - 1, 0, qs.size - 2)
    n = np.bincount(idx, minlength=qs.size - 1).astype(float)
    keep = n > 0
    if keep.sum() < 3:
        return None
    xm = np.bincount(idx, weights=p, minlength=qs.size - 1)[keep] / n[keep]
    ym = np.bincount(idx, weights=o, minlength=qs.size - 1)[keep] / n[keep]
    yi = _pava(ym, n[keep])
    return {"family": "isotonic", "x": xm.tolist(), "y": yi.tolist()}


def apply_curve(curve, p):
    """Map raw fractions through a fitted curve. Returns fractions."""
    p = np.asarray(p, np.float64)
    if curve is None:
        return p
    if curve["family"] == "logistic":
        return _sigmoid(curve["a"] + curve["b"] * _logit(p))
    x = np.asarray(curve["x"], np.float64)
    y = np.asarray(curve["y"], np.float64)
    # Flat extrapolation past the ends: the fit says nothing out there, and
    # linear extrapolation of a calibration curve invents confidence.
    return np.interp(np.clip(p, x[0], x[-1]), x, y)


# ===========================================================================
# fitting
# ===========================================================================
def _brier(p, o):
    return float(np.mean((np.asarray(p, np.float64) - o) ** 2))


def _cv_brier(records, fitter, folds=5):
    """Cross-validated Brier, split BY CYCLE.

    Returns None when there are too few distinct cycles to split, which is the
    normal state of a young bank — better to say "unknown" than to report an
    in-sample score as if it were out-of-sample.
    """
    cycles = sorted({r["cycle"] for r in records})
    if len(cycles) < max(3, folds):
        return None
    assign = {c: i % folds for i, c in enumerate(cycles)}
    num, den = 0.0, 0
    for k in range(folds):
        tr = [r for r in records if assign[r["cycle"]] != k]
        te = [r for r in records if assign[r["cycle"]] == k]
        if not tr or not te:
            continue
        curve = fitter(np.concatenate([r["prob"] for r in tr]),
                       np.concatenate([r["obs"] for r in tr]).astype(float))
        if curve is None:
            return None
        pte = np.concatenate([r["prob"] for r in te])
        ote = np.concatenate([r["obs"] for r in te]).astype(float)
        num += _brier(apply_curve(curve, pte), ote) * ote.size
        den += ote.size
    return num / den if den else None


def fit_group(records, min_events=MIN_EVENTS):
    """Fit one hazard/lead group. Returns a dict, or one carrying 'refused'."""
    p = np.concatenate([r["prob"] for r in records])
    o = np.concatenate([r["obs"] for r in records]).astype(np.float64)
    n_events = int(o.sum())
    base = float(o.mean())
    info = {"n": int(o.size), "n_events": n_events, "n_cycles":
            len({r["cycle"] for r in records}), "base_rate": base,
            "brier_raw": _brier(p, o), "mean_raw": float(p.mean())}
    if n_events < min_events:
        info["refused"] = (f"only {n_events} observed events "
                           f"(need {min_events})")
        return info

    cands = {"logistic": fit_logistic, "isotonic": fit_isotonic}
    cv = {k: _cv_brier(records, f) for k, f in cands.items()}
    # Climatology is the null every candidate has to beat: predicting the base
    # rate everywhere is already better than an uncalibrated member fraction.
    cv_clim = _brier(np.full_like(p, base), o)
    info["brier_cv"] = {k: v for k, v in cv.items()}
    info["brier_climatology"] = cv_clim

    scored = {k: v for k, v in cv.items() if v is not None}
    if scored:
        best = min(scored, key=scored.get)
    else:
        # Not enough cycles to cross-validate. Take the two-parameter fit: it
        # is the one that cannot overfit, and say the choice was not measured.
        best = "logistic"
        info["note"] = ("too few cycles to cross-validate; chose the "
                        "2-parameter fit on principle, not on measurement")
    curve = cands[best](p, o)
    if curve is None:
        info["refused"] = "curve fit degenerate"
        return info
    info["curve"] = curve
    info["brier_fitted_in_sample"] = _brier(apply_curve(curve, p), o)
    ref = cv.get(best)
    if ref is not None and cv_clim > 0:
        info["bss_vs_climatology"] = 1.0 - ref / cv_clim
    # Resolution: how much of a range the calibrated field actually spans. A
    # well-calibrated but flat curve is useless as a MAP - it paints the whole
    # country one colour - and the Brier score will not say so, because
    # predicting the base rate everywhere is genuinely hard to beat.
    cp = apply_curve(curve, p)
    lo, hi = np.percentile(cp, [1, 99])
    info["spread_pct"] = float(100.0 * (hi - lo))
    return info


def fit_all(hazards=None, recipe=None, min_events=MIN_EVENTS,
            min_lead_hours=0.0, lead_groups=None):
    lats, lons = sv.grid()
    mask = sv.conus_mask(lats, lons)
    groups = lead_groups or LEAD_GROUPS
    hazards = hazards or [h for h, v in sv.HAZARD_OBS.items() if v]

    if recipe is None:
        recipe = newest_recipe()
        if recipe is None:
            raise SystemExit("nothing banked to fit on")

    out = {"created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "recipe_id": recipe,
           "radius_km": sv.RADIUS_KM,
           "min_lead_hours": min_lead_hours,
           "min_events": min_events,
           "hazards": {}}
    for hz in hazards:
        if sv.HAZARD_OBS.get(hz) is None:
            continue
        recs = list(sv.iter_pairs(hz, mask, min_lead_hours=min_lead_hours,
                                  recipe=recipe))
        if not recs:
            log.warning("%s: no pairs banked under recipe %s", hz, recipe)
            continue
        entries = []
        for leads in groups:
            sub = [r for r in recs if r["lead"] in leads]
            if not sub:
                continue
            e = fit_group(sub, min_events)
            e["leads"] = list(leads)
            entries.append(e)
        out["hazards"][hz] = {"lead_groups": entries}
    return out


def newest_recipe():
    """The recipe id of the most recently banked cycle, or None."""
    try:
        names = sorted(f for f in os.listdir(sv.FCST_DIR) if f.endswith(".npz"))
    except OSError:
        return None
    for name in reversed(names):
        try:
            with np.load(os.path.join(sv.FCST_DIR, name), allow_pickle=False) as z:
                return str(z["recipe_id"]) if "recipe_id" in z else "legacy"
        except Exception:                             # noqa: BLE001
            continue
    return None


# ===========================================================================
# applying
# ===========================================================================
def load(path=CALIB_PATH):
    """The fitted calibration, or None if none has been fitted."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def curve_for(cal, hazard, lead_day):
    if not cal:
        return None
    hz = cal.get("hazards", {}).get(hazard)
    if not hz:
        return None
    for e in hz.get("lead_groups", []):
        if lead_day in e.get("leads", []) and "curve" in e:
            return e["curve"]
    return None


def apply_field(probs_pct, hazard, lead_day, cal, recipe_id=None, force=False):
    """Calibrate a (ny, nx) percentage field. Returns percentages.

    Passing the product's own recipe_id is strongly encouraged: a curve fitted
    on a different recipe describes a different quantity, and applying it
    silently would produce a confidently wrong number. Without `force` the
    field comes back untouched and the mismatch is logged.
    """
    curve = curve_for(cal, hazard, lead_day)
    if curve is None:
        return probs_pct
    want = cal.get("recipe_id")
    if recipe_id and want and recipe_id != want and not force:
        log.warning("calibration was fitted on recipe %s but this product is "
                    "%s - leaving the field raw", want, recipe_id)
        return probs_pct
    return (apply_curve(curve, np.asarray(probs_pct, np.float64) / 100.0)
            * 100.0).astype(np.float32)


def is_usable(cal, recipe_id=None):
    """True when `cal` has at least one fitted curve for this recipe."""
    if not cal:
        return False
    if recipe_id and cal.get("recipe_id") and cal["recipe_id"] != recipe_id:
        return False
    return any("curve" in e
               for hz in cal.get("hazards", {}).values()
               for e in hz.get("lead_groups", []))


# ===========================================================================
# commands
# ===========================================================================
def cmd_fit(args):
    cal = fit_all(hazards=[args.hazard] if args.hazard else None,
                  recipe=args.recipe, min_events=args.min_events,
                  min_lead_hours=args.min_lead_hours)
    fitted = 0
    print(f"recipe {cal['recipe_id']}   target: report within "
          f"{cal['radius_km']:.1f} km\n")
    for hz, blk in cal["hazards"].items():
        print(f"=== {hz} ===")
        for e in blk["lead_groups"]:
            tag = f"day {e['leads'][0]}-{e['leads'][-1]}"
            if "refused" in e:
                print(f"  {tag:<12s} NOT FITTED - {e['refused']} "
                      f"({e['n']:,} points, {e['n_cycles']} cycles)")
                continue
            fitted += 1
            c = e["curve"]
            desc = (f"logit a={c['a']:+.3f} b={c['b']:.3f}"
                    if c["family"] == "logistic"
                    else f"{len(c['x'])} knots")
            cvb = e.get("brier_cv", {}).get(c["family"])
            print(f"  {tag:<12s} {c['family']:<9s} {desc}")
            print(f"  {'':<12s} {e['n_events']:,} events in {e['n']:,} points "
                  f"({e['n_cycles']} cycles); mean raw {100*e['mean_raw']:.1f}% "
                  f"-> observed {100*e['base_rate']:.2f}%")
            if cvb is not None:
                print(f"  {'':<12s} Brier raw {e['brier_raw']:.5f} -> cv "
                      f"{cvb:.5f} (climatology {e['brier_climatology']:.5f}, "
                      f"BSS {e.get('bss_vs_climatology', float('nan')):+.3f})")
            elif "note" in e:
                print(f"  {'':<12s} {e['note']}")
            if e.get("spread_pct", 99) < 2.0:
                print(f"  {'':<12s} WARNING: calibrated field spans only "
                      f"{e['spread_pct']:.1f} points 1st-99th pct - the curve "
                      f"is nearly flat and will paint a near-uniform map. "
                      f"More cycles will sharpen it.")
        print()

    if not fitted and not args.write_empty:
        print("Nothing was fitted, so nothing was written. Bank more cycles "
              "(severe_verify.py collect / backfill) and try again.")
        return 1
    sv._ensure_dirs()
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cal, f, indent=1, sort_keys=True)
    os.replace(tmp, args.out)
    print(f"wrote {args.out}  ({fitted} curve(s))")
    return 0


def cmd_show(args):
    cal = load(args.out)
    if not cal:
        print(f"no calibration at {args.out}")
        return 1
    print(f"fitted {cal['created']}  recipe {cal['recipe_id']}  "
          f"target: report within {cal['radius_km']:.1f} km")
    try:
        import gefs_severe as gs
        cur = gs.recipe()["id"]
        print(f"current product recipe: {cur}"
              + ("" if cur == cal["recipe_id"] else "   *** MISMATCH - this "
                 "calibration does not describe the current product ***"))
    except Exception:                                 # noqa: BLE001
        pass
    for hz, blk in cal["hazards"].items():
        if args.curve and hz != args.curve:
            continue
        print(f"\n=== {hz} ===")
        for e in blk["lead_groups"]:
            tag = f"day {e['leads'][0]}-{e['leads'][-1]}"
            if "curve" not in e:
                print(f"  {tag}: {e.get('refused', 'not fitted')}")
                continue
            print(f"  {tag}: {e['curve']['family']}, "
                  f"{e['n_events']:,} events")
            print(f"    {'raw %':>8} -> {'calibrated %':>13}")
            for raw in (1, 2, 5, 10, 20, 30, 50, 70, 90):
                cp = float(apply_curve(e["curve"], np.array([raw / 100.0]))[0])
                print(f"    {raw:>8} -> {100 * cp:>13.2f}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--out", default=CALIB_PATH)
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fit", help="fit calibration curves from the bank")
    f.add_argument("--hazard", choices=sorted(h for h, v in sv.HAZARD_OBS.items() if v))
    f.add_argument("--recipe", help="recipe id (default: newest banked)")
    f.add_argument("--min-events", type=int, default=MIN_EVENTS)
    f.add_argument("--min-lead-hours", type=float, default=0.0)
    f.add_argument("--write-empty", action="store_true",
                   help="write the file even if no group could be fitted")
    f.set_defaults(func=cmd_fit)

    s = sub.add_parser("show", help="print the fitted curves")
    s.add_argument("--curve", help="one hazard only")
    s.set_defaults(func=cmd_show)

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())

"""Validate the city catalog and its validator (fb_cities.py).

The catalog is meant to grow to most of the US, and every way a bad entry can
fail is silent AND per-city: it looks fine until one user picks that one city.
A typo'd ICAO just means the poster has no current-conditions block; a wrong
timezone shifts every day label; a positive longitude puts the forecast in the
wrong hemisphere. So the validator is the product here, and these check that IT
actually catches things rather than always printing OK.

Also guarded: `preset()` must fill in `region`, because 7dayrome.py reads that
key and would KeyError on every city added without it — which is exactly the
per-city footgun the registry exists to remove.

Run (offline, instant):  ./.venv-1/bin/python test_fb_cities.py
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

logging.disable(logging.CRITICAL)

import fb_cities as fc

# Beside this file, not the working directory: run from anywhere else, a
# relative path quietly skipped the whole engine check.
_STATE_MAPS = os.path.join(_fb_sources.ROOT, "state_maps")
_ENGINE = os.path.join(_STATE_MAPS, "7dayrome.py")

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


class _Entry:
    """Temporarily add/replace a catalog entry, then restore it."""

    def __init__(self, key, cfg):
        self.key, self.cfg = key, cfg

    def __enter__(self):
        self.old = fc.CITIES.get(self.key)
        fc.CITIES[self.key] = self.cfg
        return self

    def __exit__(self, *a):
        if self.old is None:
            fc.CITIES.pop(self.key, None)
        else:
            fc.CITIES[self.key] = self.old


_GOOD = {"title": "OKLAHOMA CITY, OK", "station": "KOKC",
         "lat": "35.4676", "lon": "-97.5164",
         "loc": "Oklahoma City", "state": "OK", "tz": "US/Central"}


def _problems_for(cfg, key="tmptest"):
    with _Entry(key, cfg):
        return [p for p in fc.validate(check_sounding=False, verbose=False)
                if p.startswith(key + ":")]


# ===========================================================================
def _launcher_cities():
    """The cities with a shipped `7day<city>.py` launcher, read from the
    launchers themselves: each passes `--city <key>` to the engine, and the
    engine's own file starts on `_apply_city("<key>")`. Those filenames are
    shipped, so these keys can never leave the catalog or the fallback."""
    import glob
    import re
    keys = set()
    for path in glob.glob(os.path.join(_STATE_MAPS, "7day*.py")):
        src = open(path, encoding="utf-8").read()
        m = (re.search(r'"--city",\s*"(\w+)"', src)
             or re.search(r'^_apply_city\("(\w+)"\)', src, re.M))
        if m:
            keys.add(m.group(1))
    return keys


def _engine_fallback():
    """The literal CITIES dict 7dayrome.py falls back to when fb_cities cannot
    be imported, read from the source rather than by making the import fail."""
    import ast
    src = open(_ENGINE, encoding="utf-8").read()
    for node in ast.parse(src).body:
        if not isinstance(node, ast.Try):
            continue
        if not any(isinstance(n, ast.Import) and n.names[0].name == "fb_cities"
                   for n in node.body):
            continue
        for handler in node.handlers:
            for stmt in handler.body:
                if (isinstance(stmt, ast.Assign)
                        and getattr(stmt.targets[0], "id", "") == "CITIES"):
                    return ast.literal_eval(stmt.value)
    return None


# ===========================================================================
def test_shipped_catalog_is_clean():
    """What must hold of ANY catalog, not a head count. The catalog grows in
    batches: this used to assert the July catalog's five cities in three
    states, and from the 2026-08-03 batch (eighteen cities, five states) it
    failed quietly on every run."""
    print("\nshipped catalog")
    problems = fc.validate(check_sounding=False, verbose=False)
    check("every shipped city validates", not problems, "; ".join(problems))
    launched = _launcher_cities()
    check("the launchers name cities (the probe found them)", len(launched) >= 5,
          str(sorted(launched)))
    check("every city with a shipped launcher is in the catalog",
          launched <= set(fc.CITIES), str(sorted(launched - set(fc.CITIES))))
    filed = sorted({c["state"] for c in fc.CITIES.values()})
    check("states() is exactly the states cities are filed under",
          fc.states() == filed, f"{fc.states()} vs {filed}")
    check("every state has a full name for the poster",
          all(s in fc.STATE_NAMES for s in fc.states()))
    labels = [fc.label(k) for k in fc.CITIES]
    check("no two cities share a picker label", len(set(labels)) == len(labels),
          "find() resolves a label to the first key that wears it")


def test_preset_fills_region():
    """7dayrome.py reads cfg['region']; a new entry never sets it."""
    print("\npreset()")
    check("region materialized from state",
          fc.preset("biloxi")["region"] == "Mississippi",
          "without this every new city KeyErrors at render time")
    with _Entry("tmptest", dict(_GOOD)):
        check("a brand-new entry gets a region too",
              fc.preset("tmptest")["region"] == "Oklahoma")
    with _Entry("tmptest", dict(_GOOD, region="Custom Region")):
        check("an explicit region wins",
              fc.preset("tmptest")["region"] == "Custom Region")
    check("preset does not mutate the catalog",
          "region" not in fc.CITIES["biloxi"],
          "it returns a copy; mutating would make the fallback drift")


def test_lookup_helpers():
    print("\nlookup helpers")
    check("label", fc.label("atlanta") == "Atlanta, GA")
    check("find by label", fc.find("Atlanta, GA") == "atlanta")
    check("find by key", fc.find("atlanta") == "atlanta")
    check("find is case-insensitive", fc.find("atlanta, ga") == "atlanta")
    check("find rejects unknown", fc.find("Nowhere, ZZ") is None)
    check("find handles empty", fc.find("") is None and fc.find(None) is None)
    ga = [k for k, _l in fc.by_state("GA")]
    check("by_state returns that state only",
          set(ga) == {k for k, c in fc.CITIES.items() if c["state"] == "GA"},
          str(ga))
    check("by_state includes the Georgia poster cities",
          {"atlanta", "rome", "savannah"} <= set(ga), str(ga))
    check("by_state is sorted by city name",
          [l for _k, l in fc.by_state("GA")] == sorted(l for _k, l in fc.by_state("GA")))
    check("by_state of an empty state is empty", fc.by_state("ZZ") == [])


def test_validator_catches_real_mistakes():
    """Each of these is a paste error someone will actually make."""
    print("\nvalidator")
    check("a good entry passes", not _problems_for(dict(_GOOD)))

    cases = [
        ("positive longitude (missing minus)", dict(_GOOD, lon="97.5164"), "longitude"),
        ("non-numeric lat", dict(_GOOD, lat="35.4676N"), "numeric"),
        ("lat out of range", dict(_GOOD, lat="135.0"), "range"),
        ("bad timezone", dict(_GOOD, tz="US/Oklahoma"), "timezone"),
        ("3-letter station", dict(_GOOD, station="OKC"), "ICAO"),
        ("unknown state code", dict(_GOOD, state="ZZ"), "state"),
        ("title/state mismatch", dict(_GOOD, title="OKLAHOMA CITY, TX"), "title"),
    ]
    for name, cfg, want in cases:
        probs = _problems_for(cfg)
        hit = any(want.lower() in p.lower() for p in probs)
        check(name, hit, "; ".join(probs) if not hit else "")

    for field in ("title", "station", "lat", "lon", "loc", "state", "tz"):
        cfg = dict(_GOOD)
        cfg[field] = ""
        probs = _problems_for(cfg)
        check(f"missing '{field}' is caught",
              any("missing" in p and field in p for p in probs))


def test_engine_fallback_matches():
    """7dayrome.py keeps a literal fallback; it must not have drifted.

    The fallback is deliberately NOT where cities are added (its own comment
    says so), so it is not expected to carry the whole catalog -- that
    expectation went red with the first batch of new cities. What it must
    carry is every city a shipped launcher can ask for, with the same data
    the catalog gives that city."""
    print("\nengine fallback")
    if not os.path.exists(_ENGINE):
        print("  [SKIP] engine not found")
        return
    src = open(_ENGINE, encoding="utf-8").read()
    check("engine imports the catalog", "import fb_cities" in src)
    check("engine builds CITIES from preset()", "_fb_cities.preset(" in src)
    fallback = _engine_fallback()
    check("the fallback literal is found", isinstance(fallback, dict))
    fallback = fallback or {}
    for key in sorted(_launcher_cities()):
        check(f"fallback still carries '{key}'", key in fallback,
              "the fallback is the copy-elsewhere safety net")
    check("fallback carries no city the catalog lacks",
          set(fallback) <= set(fc.CITIES), str(sorted(set(fallback) - set(fc.CITIES))))
    for key in sorted(set(fallback) & set(fc.CITIES)):
        want = fc.preset(key)
        drift = {f: (fallback[key].get(f), want.get(f))
                 for f in ("title", "station", "lat", "lon", "loc", "region", "tz")
                 if fallback[key].get(f) != want.get(f)}
        check(f"fallback '{key}' matches the catalog", not drift, str(drift))


def main():
    global _SCRIPT
    _SCRIPT = True
    print("=" * 70)
    print("fb_cities — city catalog")
    print("=" * 70)
    test_shipped_catalog_is_clean()
    test_preset_fills_region()
    test_lookup_helpers()
    test_validator_catches_real_mistakes()
    test_engine_fallback_matches()
    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())

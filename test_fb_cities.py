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
import sys
import logging

logging.disable(logging.CRITICAL)

import fb_cities as fc

_RESULTS = []


def check(name, cond, detail=""):
    _RESULTS.append(bool(cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))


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
def test_shipped_catalog_is_clean():
    print("\nshipped catalog")
    problems = fc.validate(check_sounding=False, verbose=False)
    check("every shipped city validates", not problems, "; ".join(problems))
    check("five cities", len(fc.CITIES) == 5, str(len(fc.CITIES)))
    check("three states", fc.states() == ["FL", "GA", "MS"], str(fc.states()))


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
    check("by_state returns that state only", set(ga) == {"atlanta", "rome", "savannah"})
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
    """7dayrome.py keeps a literal fallback; it must not have drifted."""
    print("\nengine fallback")
    import os
    path = os.path.join("state maps", "7dayrome.py")
    if not os.path.exists(path):
        print("  [SKIP] engine not found")
        return
    src = open(path, encoding="utf-8").read()
    check("engine imports the catalog", "import fb_cities" in src)
    check("engine builds CITIES from preset()", "_fb_cities.preset(" in src)
    for key in fc.CITIES:
        check(f"fallback still carries '{key}'", f'"{key}"' in src,
              "the fallback is the copy-elsewhere safety net")


def main():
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

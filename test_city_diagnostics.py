"""Validate city_discussion's derived convective layer (summarize_sounding).

This is the SHIPS-analogous piece: it reduces the hourly sounding table to the
handful of co-located numbers a discussion is written from. Two things here are
worth guarding, and both fail SILENTLY — the output still looks like a confident
forecast when it is wrong:

  1. TIME CO-LOCATION. Independent maxima across the window describe an
     environment that never existed. On the run this was built against, peak
     MUCAPE was at 17Z and peak effective shear at 08Z, fifteen hours apart;
     pairing them asserted a combination the atmosphere never offered AND missed
     the hour that actually mattered (02Z). Every value in `most_organized_hour`
     must come from one row.
  2. REGIME BOUNDARIES. The label drives what the discussion claims about storm
     mode, so a threshold slip quietly upgrades or downgrades a threat.

Run (offline, instant):  ./.venv/bin/python test_city_diagnostics.py
"""
import sys
import logging

logging.disable(logging.CRITICAL)

import city_discussion as cd

_RESULTS = []


def check(name, cond, detail=""):
    _RESULTS.append(bool(cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))


def row(t, cape=None, shear=None, srh=None, scp=None, stp=None, cin=None,
        lcl=None, shear6=None):
    r = {"valid_utc": t}
    for k, v in (("mucape_jkg", cape), ("effective_bulk_shear_kt", shear),
                 ("effective_srh_m2s2", srh),
                 ("supercell_composite_effective", scp),
                 ("significant_tornado_fixed_layer", stp),
                 ("mlcin_jkg", cin), ("lcl_height_agl_m", lcl),
                 ("bulk_shear_0_6km_kt", shear6)):
        if v is not None:
            r[k] = v
    return r


# ===========================================================================
def test_co_location():
    """The real Atlanta profile that exposed the bug."""
    print("\ntime co-location (the bug this was written for)")
    rows = [
        row("17:00Z", cape=2662, shear=22.7, srh=31.5, scp=1.0, stp=0.0, cin=-4.6),
        row("20:00Z", cape=839,  shear=17.2, srh=33.9, scp=0.0, stp=0.0, cin=-3.9),
        row("23:00Z", cape=497,  shear=25.1, srh=56.6, scp=0.4, stp=0.0, cin=-18.4),
        row("02:00Z", cape=2208, shear=24.4, srh=154.7, scp=4.3, stp=0.0, cin=-28.1),
        row("05:00Z", cape=917,  shear=22.5, srh=126.0, scp=1.3, stp=0.0, cin=-41.1),
        row("08:00Z", cape=1955, shear=27.5, srh=92.4, scp=2.6, stp=0.2, cin=-41.6),
    ]
    s = cd.summarize_sounding({"by_hour": rows})
    mo = s["most_organized_hour"]
    check("picks the genuinely most organized hour", mo["valid_utc"] == "02:00Z",
          "02Z has SCP 4.3; peak CAPE is 17Z and peak shear is 08Z")
    check("CAPE comes from that hour", mo["mucape_jkg"] == 2208)
    check("shear comes from THAT SAME hour", mo["effective_bulk_shear_kt"] == 24.4,
          "27.5 would mean pairing 08Z shear with 02Z CAPE")
    check("SRH comes from that hour", mo["effective_srh_m2s2"] == 154.7)
    check("CIN comes from that hour", mo["mlcin_jkg"] == -28.1)

    # Every headline value must be findable in ONE source row.
    src = [r for r in rows if r["valid_utc"] == mo["valid_utc"]][0]
    mismatched = [k for k, v in mo.items()
                  if k != "valid_utc" and src.get(k) != v]
    check("no value is stitched from another hour", not mismatched,
          f"mismatched: {mismatched}" if mismatched else "all from 02:00Z")

    check("peak instability reported separately", s["peak_instability_jkg"] == 2662)
    check("peak instability keeps its own time",
          s["peak_instability_time_utc"] == "17:00Z",
          "it is a different hour and must be labelled as such")
    check("strongest cap is the most negative CIN",
          s["strongest_cap_mlcin_jkg"] == -41.6)
    check("limiting ingredient names the co-located pair",
          "24 kt" in s["limiting_ingredient"] and "2208" in s["limiting_ingredient"],
          s.get("limiting_ingredient", "")[:70])
    check("note warns against cross-pairing",
          "do NOT pair" in s["note"] or "not pair" in s["note"].lower())


def test_regimes():
    print("\nregime classification")
    cases = [
        # Top-tier label names storm MODE, not hazards — see _REGIMES for why
        # "damaging wind, hail and a tornado threat" had to come out of it.
        ("high CAPE + strong shear", dict(cape=3000, shear=45),
         "organized storm mode"),
        ("high CAPE + 30 kt + SCP 2", dict(cape=2000, shear=31, scp=2.4),
         "organized storm mode"),
        ("moderate CAPE + 28 kt", dict(cape=2000, shear=28), "multicell clusters"),
        ("high SCP but weak shear", dict(cape=2200, shear=24, scp=4.3),
         "multicell clusters"),
        ("big CAPE, no shear", dict(cape=2662, shear=12),
         "pulse and air-mass storms"),
        ("no instability", dict(cape=200, shear=45), "little to no convection"),
    ]
    for name, kw, want in cases:
        got = cd.summarize_sounding({"by_hour": [row("00Z", **kw)]})["regime"]
        check(name, got == want, f"got '{got}'" if got != want else got)

    # REGRESSION GUARD. Regime text must never name a hazard. Qwen3-8B lifted
    # "damaging wind, hail and a tornado threat are on the table" out of the old
    # label and published it for a day whose only SPC product was a 5% wind
    # probability. A model will repeat a hazard phrase it is handed, so the
    # label must not contain one.
    for _name, _meaning in cd._REGIMES:
        blob = f"{_name} {_meaning}".lower()
        for banned in ("tornado", "hail", "damaging wind", "severe"):
            check(f"regime text is hazard-free: '{banned}' not in '{_name}'",
                  banned not in blob,
                  "hazard naming belongs to SPC/AFD, never to a heuristic label")

    # A high composite must not reach the top tier on helicity alone.
    s = cd.summarize_sounding({"by_hour": [row("00Z", cape=2200, shear=24, scp=6.0)]})
    check("SCP alone cannot claim the organized tier",
          s["regime"] != "organized storm mode",
          "24 kt of deep shear is not an organized-severe environment")


def test_degradation():
    """A missing feed must leave the block out, never assert a quiet day."""
    print("\ngraceful degradation")
    check("None input", cd.summarize_sounding(None) is None)
    check("no by_hour", cd.summarize_sounding({}) is None)
    check("empty by_hour", cd.summarize_sounding({"by_hour": []}) is None)
    check("rows with no CAPE at all",
          cd.summarize_sounding({"by_hour": [row("00Z", shear=40)]}) is None,
          "no instability figure means nothing to summarize")
    check("junk rows are skipped",
          cd.summarize_sounding({"by_hour": ["nonsense", None]}) is None)
    s = cd.summarize_sounding({"by_hour": [row("00Z", cape=1200, shear6=30)]})
    check("falls back to 0-6 km shear when effective is absent",
          s is not None and s["regime"] == "multicell clusters")
    s = cd.summarize_sounding({"by_hour": [row("00Z", cape=1500)]})
    check("survives with CAPE but no shear at all", s is not None,
          s["regime"] if s else "None")
    check("absent fields are omitted, not null",
          all(v is not None for v in s["most_organized_hour"].values()))


def test_ingredients_are_not_model_written():
    """The parameter callout must be formatted in Python, never by the model.

    Forced to emit these as a schema field, Qwen3-8B fabricated every value for
    Rome — 3100 J/kg at 1500Z / 25 kt / 120 / 1.2 / 0.0 against a truth of
    2755.5 at 17:00Z / 30.6 / 64.4 / 2.8 / 0.3. So the contract is structural:
    the model has no field to fill, and the numbers are exact by construction.
    """
    print("\nparameter callout is app-formatted, not model-written")
    keys = [k for k, _l in cd.SECTIONS]
    check("no model-written ingredients section", "ingredients" not in keys,
          "a required field a small model cannot fill gets filled with noise")
    check("nothing named ingredients in the schema",
          "ingredients" not in cd._SCHEMA.get("properties", {}))

    a = cd.summarize_sounding({"by_hour": [
        row("17:00Z", cape=2755.5, shear=30.6, srh=64.4, scp=2.8, stp=0.3,
            cin=-13.2, lcl=1045.9),
        row("20:00Z", cape=3300.0, shear=12.0, srh=20.0, scp=0.1, stp=0.0,
            cin=-9.0),
    ]})
    line = cd.format_ingredients(a)
    print(f"    -> {line}")
    for label, frag in (("MUCAPE exact", "MUCAPE 2756 J/kg"),
                        ("hour exact", "at 17:00Z"),
                        ("shear exact", "effective bulk shear 31 kt"),
                        ("SRH exact", "effective SRH 64 m2/s2"),
                        ("SCP exact", "supercell composite 2.8"),
                        ("STP exact", "significant tornado 0.3"),
                        ("LCL exact", "LCL 1046 m AGL")):
        check(label, frag in line, "" if frag in line else f"missing '{frag}'")
    check("separately-timed peak instability is labelled as such",
          "Instability peaks separately at 3300 J/kg (20:00Z)" in line,
          "it must never be pooled into the co-located list")
    check("regime is stated", "Regime:" in line)

    # None of the fabricated Rome figures may appear.
    for bad in ("3100", "1500Z", "25 kt", "120 m2/s2", "1.2"):
        check(f"no fabricated value '{bad}'", bad not in line)

    check("no assessment renders nothing", cd.format_ingredients(None) == "")
    check("empty assessment renders nothing", cd.format_ingredients({}) == "")
    check("assessment with no usable fields renders nothing",
          cd.format_ingredients({"most_organized_hour": {}, "regime": "x"}) == "",
          "a header with no numbers under it is worse than no block")


def main():
    print("=" * 70)
    print("city_discussion — derived convective layer")
    print("=" * 70)
    test_co_location()
    test_regimes()
    test_degradation()
    test_ingredients_are_not_model_written()
    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())

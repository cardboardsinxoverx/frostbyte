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

import city_discussion as cd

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

    # Every headline value must be findable in ONE source row. The `headline_*`
    # fields are the exception BY CONSTRUCTION — they are chosen from the row's
    # parcels rather than copied from a key — so they are checked against
    # _parcel() on that same row instead of against the raw dict.
    src = [r for r in rows if r["valid_utc"] == mo["valid_utc"]][0]
    _derived = ("headline_parcel", "headline_cape_jkg", "headline_cin_jkg",
                "elevated")
    mismatched = [k for k, v in mo.items()
                  if k != "valid_utc" and k not in _derived and src.get(k) != v]
    check("no value is stitched from another hour", not mismatched,
          f"mismatched: {mismatched}" if mismatched else "all from 02:00Z")

    lbl, cape, cin, elev = cd._parcel(src)
    check("the headline parcel is that hour's own parcel",
          (mo.get("headline_parcel"), mo.get("headline_cape_jkg"),
           mo.get("headline_cin_jkg"), mo.get("elevated")) == (lbl, cape, cin, elev),
          f"{mo.get('headline_parcel')} {mo.get('headline_cape_jkg')} / "
          f"CIN {mo.get('headline_cin_jkg')}")
    check("the headline CAPE and CIN are one parcel's own pair",
          mo.get("headline_cape_jkg") == 2208 and mo.get("headline_cin_jkg") == -28.1,
          "never a CAPE from one parcel beside a CIN from another")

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


def _day(i, label, dtext, dpop, ntext, npop):
    return {"day_index": i, "label": label,
            "day": {"forecast": dtext, "precip_chance_pct": dpop},
            "night": {"forecast": ntext, "precip_chance_pct": npop}}


# The Rome 7-day that produced a convective near-term paragraph under a sunny
# icon: dry through Friday, then a stalled front from Saturday on.
_ROME = [
    _day(0, "TODAY", "SUNNY", 3, "CLEAR", 0),
    _day(1, "THU", "SUNNY", 0, "CLEAR", 0),
    _day(2, "FRI", "M. SUNNY", 0, "P. CLOUDY", 14),
    _day(3, "SAT", "NUM. STORMS", 66, "NUM. STORMS", 72),
    _day(4, "SUN", "NUM. STORMS", 68, "NUM. STORMS", 68),
    _day(5, "MON", "SCT. STORMS", 54, "SCT. STORMS", 54),
    _day(6, "TUE", "SCT. STORMS", 55, "SCT. STORMS", 55),
]


def test_convective_gate():
    """A dry period must not be allowed to carry convective language.

    The sounding blocks are point diagnostics — they describe the air whether or
    not anything fires in it — so on a 3-percent day the writer will happily
    spend the near term on CAPE, capping and storm mode. The gate is computed
    from the forecast the poster prints, not left to the model's judgment.
    """
    print("\nconvective gate (dry periods must not carry convection)")
    g = cd.convective_gate(_ROME, {"day3": "General Thunderstorms"})
    for p in ("today", "tonight", "Thursday", "Thursday night", "Friday"):
        check(f"'{p}' forbidden", p in g["forbidden"])
    check("Friday night forbidden at 14 percent", "Friday night" in g["forbidden"],
          f"floor is {cd.CONVECTIVE_POP_FLOOR} percent")
    for p in ("Saturday", "Saturday night", "Sunday", "Monday", "Tuesday"):
        check(f"'{p}' allowed", p in g["allowed"])
    check("general thunder is not a risk area",
          not any(x["spc_risk_area_this_day"] for x in g["periods"]),
          "TSTM is the absence of a risk area, and the usual way a dry day "
          "acquires a storm sentence")
    check("mixed week is not all-dry", g["all_periods_forbidden"] is False)

    # A risk area overrides a dry-looking forecast: SPC Day 2 is day_index 1.
    g2 = cd.convective_gate(_ROME, {"day2": "Marginal (1/5)"})
    check("SPC risk area opens both of that day's periods",
          "Thursday" in g2["allowed"] and "Thursday night" in g2["allowed"])
    check("a risk area does not open the neighbouring day",
          "today" in g2["forbidden"] and "Friday" in g2["forbidden"])

    # Storm wording wins over a low chance: the poster labels these itself.
    g3 = cd.convective_gate([_day(0, "TODAY", "ISO. STORMS", 15, "CLEAR", 0)])
    check("storm wording beats a below-floor chance", "today" in g3["allowed"])
    check("the clear night beside it stays forbidden", "tonight" in g3["forbidden"])

    g4 = cd.convective_gate(_ROME[:3])
    check("an entirely dry week is flagged", g4["all_periods_forbidden"] is True,
          "the discussion should then contain no convective sentence at all")

    print("\ngate leak detection")
    leak = ("HRRR point instability peaks near 2,980 J/kg by 8 PM but effective "
            "bulk shear of just 27.3 kt is enough to build storms, not organize "
            "them, and the low-level cap is the strongest of the period.")
    found = cd._gate_leak(leak, g, {0})
    check("the real leaked paragraph is caught", bool(found), ", ".join(found))
    check("clean dry prose is not flagged", not cd._gate_leak(
        "Today is the warmest day of the week at 92 under mostly sunny skies, "
        "with light north winds and dewpoints backing into the 60s.", g, {0}))
    _spans = dict(cd.SECTION_SPANS)
    check("the two sections partition all seven days",
          _spans["near_term"] | _spans["extended"] == set(range(7))
          and not (_spans["near_term"] & _spans["extended"]),
          f"{sorted(_spans['near_term'])} + {sorted(_spans['extended'])} — "
          "day 2 used to belong to neither")
    check("the same words in the extended span are not flagged",
          not cd._gate_leak(leak, g, _spans["extended"]),
          "Saturday onward is allowed, so convection there is correct")
    check("apply_gate reports the near-term leak",
          [k for k, _t in cd.apply_gate({"convective_gate": g},
                                        {"near_term": leak, "extended": ""})]
          == ["near_term"])
    check("no gate in the payload disables enforcement",
          cd.apply_gate({}, {"near_term": leak}) == [])

    print("\ngate enforcement (whole sentences, or nothing)")
    # What Qwen3-8B actually wrote for Rome on 2026-07-29 with the gate block in
    # the prompt: no parameter values any more, but still a storm sentence on a
    # 6-percent day. The last sentence is the leak and must not survive.
    real = ("Today and tonight will be dry with mostly sunny skies and "
            "comfortable temperatures. Highs will reach 92F today, dropping to "
            "69F by night. Winds stay light out of the north through the "
            "evening. Thunderstorms are possible later this afternoon, mainly "
            "south of the CWA, with the best chance for severe weather in that "
            "region.")
    disc = {"near_term": real, "extended": ""}
    hits = cd.apply_gate({"convective_gate": g}, disc)
    check("the storm sentence is removed", "Thunderstorm" not in disc["near_term"])
    check("the dry prose around it survives",
          "mostly sunny skies" in disc["near_term"]
          and "92F today" in disc["near_term"]
          and "Winds stay light" in disc["near_term"])
    check("what was dropped is reported back", len(hits) == 1 and len(hits[0][1]) == 1)
    check("re-running is a no-op", cd.apply_gate({"convective_gate": g}, disc) == [])

    # The conservative cases: enforcement must decline rather than mangle.
    only = {"near_term": "Isolated storms are possible this afternoon."}
    cd.apply_gate({"convective_gate": g}, only)
    check("a one-sentence section is left alone",
          only["near_term"] == "Isolated storms are possible this afternoon.",
          "a section emptied to nothing is worse than a wrong sentence")
    every = {"near_term": ("Storms are possible today. More storms follow "
                           "tonight. Thunder is likely again after dark.")}
    cd.apply_gate({"convective_gate": g}, every)
    check("a section that is nothing BUT leak is left alone",
          "Storms are possible today." in every["near_term"])
    # A bold phrase straddling the cut: dropping the second sentence would leave
    # one marker behind, which the card renders as literal asterisks.
    bold = {"near_term": ("Today is **sunny and warm at 92 degrees. Storms are "
                          "possible** later on. Winds stay light from the north "
                          "all day, and it stays comfortable outside with "
                          "dewpoints down in the 60s through the evening.")}
    before = bold["near_term"]
    cd.apply_gate({"convective_gate": g}, bold)
    check("a cut that would unbalance bold markers is declined",
          bold["near_term"] == before,
          "broken markup renders as literal asterisks on the card")

    # Degenerate inputs: a missing period must not crash or silently open.
    check("empty day list is inert", cd.convective_gate([])["periods"] == [])
    pending = cd.convective_gate(
        [_day(0, "TODAY", "FCST PENDING", None, "FCST PENDING", None)])
    check("a pending period is forbidden, not allowed",
          pending["forbidden"] == ["today", "tonight"],
          "no data is not evidence of storms")


def test_dry_day_panel():
    """On a fully dry day the rail must not print a convective grid.

    The prose gate stopped the writer asserting storms under a sunny icon; the
    app was still doing it itself, from exact numbers, which reads as the
    authoritative part of the page.
    """
    print("\ndry-day conditions panel")
    payload = {
        "seven_day": [{"day_index": 0, "label": "TODAY",
                       "astro": "6:49 AM ↑ 8:44 PM ↓",
                       "day": {"high_f": 92, "forecast": "SUNNY",
                               "precip_chance_pct": 3, "wind": "N 0 to 5 mph"},
                       "night": {"low_f": 69, "forecast": "CLEAR",
                                 "precip_chance_pct": 0, "wind": "N 0 mph"}}],
        "hourly_by_day": [{"date": "2026-07-29", "temp_range_f": [77, 91],
                           "dewpoint_range_f": [70, 75],
                           "peak_heat_index_f": 99}],
        "air_quality_pollen": {"aqi": 61, "uv": 2, "pollen": "Low Pollen"},
    }
    payload["convective_gate"] = cd.convective_gate(payload["seven_day"])
    check("today is gated off", cd._gated_off(payload["convective_gate"], {0}))

    tiles = dict((t[0], (t[1], t[2])) for t in cd.conditions_tiles(payload))
    for label in ("High", "Tonight's low", "Heat index", "Dewpoint", "Wind",
                  "Rain chance", "Air quality", "UV index"):
        check(f"tile present: {label}", label in tiles, str(tiles.get(label)))
    check("the high is the period high, not the hourly max",
          tiles.get("High") == ("92", "°F"), "hourly tops out at 91")
    check("dewpoint is a range", tiles.get("Dewpoint") == ("70–75", "°F"))
    check("wind is compacted", tiles.get("Wind") == ("N 0–5", "mph"))
    check("AQI carries its category", tiles.get("Air quality") == ("61", "moderate"))
    check("UV is marked as a current reading",
          tiles.get("UV index") == ("2", "now"),
          "open-meteo gives `current=uv_index`, not the day's peak")
    check("sun times are relabelled, not passed through",
          cd._sun_note(payload) == "SUNRISE 6:49 AM  ·  SUNSET 8:44 PM",
          "the poster's arrow glyphs are not in every card font")

    # Heat index: co-located, and absent when it says nothing.
    check("heat index off a real pair", cd.heat_index_f(91, 72) == 99,
          str(cd.heat_index_f(91, 72)))
    check("no heat index below 80F", cd.heat_index_f(72, 68) is None)
    check("no heat index without a dewpoint", cd.heat_index_f(95, None) is None)
    flat = dict(payload, hourly_by_day=[{"peak_heat_index_f": 92}])
    check("a heat index equal to the high gets no tile",
          "Heat index" not in [t[0] for t in cd.conditions_tiles(flat)],
          "a tile that repeats the high says nothing")

    # A stormy day must still get the ingredients grid.
    wet = {"seven_day": [{"day_index": 0, "label": "TODAY",
                          "day": {"forecast": "NUM. STORMS",
                                  "precip_chance_pct": 70},
                          "night": {"forecast": "NUM. STORMS",
                                    "precip_chance_pct": 70}}]}
    wet["convective_gate"] = cd.convective_gate(wet["seven_day"])
    check("a stormy day is NOT gated off",
          not cd._gated_off(wet["convective_gate"], {0}),
          "the storm-ingredients grid stays where it belongs")
    check("an empty payload yields no tiles", cd.conditions_tiles({}) == [])


def test_prose_hygiene():
    """Parameter values and forecaster shorthand must not reach the card."""
    print("\nprose hygiene (advisory checks)")
    bad = {"near_term": ("Effective bulk shear of just 27.3 kt against "
                         "1925.9 J/kg and effective SRH near 34 m2/s2."),
           "extended": "", "synopsis": "", "headline": "", "alert_detail": ""}
    hits = dict(cd.check_parameter_prose(bad))
    check("units in prose are caught", "near_term" in hits,
          ", ".join(hits.get("near_term", [])))
    check("all three parameter units are found",
          len(hits.get("near_term", [])) == 3)
    ok = {"near_term": ("Today is the warmest day of the week at 92 degrees "
                        "with north winds of 5 to 10 mph and a 3 percent rain "
                        "chance, dropping to 69 tonight."),
          "extended": "", "synopsis": "", "headline": "", "alert_detail": ""}
    check("temperatures, wind and rain chances are not parameters",
          cd.check_parameter_prose(ok) == [],
          "those are exactly what the prose is for")

    jarg = {"near_term": "A heat advisory covers the southern portions of the CWA.",
            "extended": "", "synopsis": "", "headline": "", "alert_detail": "",
            "hazards": [{"title": "Storms", "detail": "QPF near an inch",
                         "when": "Saturday"}]}
    found = dict(cd.check_jargon(jarg))
    check("jargon in prose is caught", "CWA" in found.get("near_term", []),
          "the 8B published this phrase verbatim off the AFD")
    check("jargon in a hazard row is caught too",
          "QPF" in found.get("hazards[0]", []))
    check("plain English passes", cd.check_jargon(ok) == [])


def main():
    global _SCRIPT
    _SCRIPT = True
    print("=" * 70)
    print("city_discussion — derived convective layer")
    print("=" * 70)
    test_co_location()
    test_regimes()
    test_degradation()
    test_ingredients_are_not_model_written()
    test_convective_gate()
    test_dry_day_panel()
    test_prose_hygiene()
    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())

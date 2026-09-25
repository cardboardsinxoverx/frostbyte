"""Validate city_discussion's editable-text round trip (the hand-edit path).

The cards are PNGs, so this text file is the only way a forecaster changes a
word without paying for another model run — and everything about it fails
SILENTLY. A round trip that drops a field, rejoins a wrapped line wrong or eats
a section still produces a clean-looking card; it just is not the card the
person wrote. So the guarantees worth pinning are:

  1. FIDELITY. render -> parse -> render returns every field unchanged,
     including the structured ones the card lays out itself (key points,
     hazards, confidence meters) and the X pack.
  2. WRAPPING IS PRESENTATION. A word the editor never touched must not come
     back different. "mid-afternoon" wrapped at the hyphen and rejoined with a
     space is the measured case this guards.
  3. A DELETED LABEL FALLS BACK. The caller overlays the parse on the draft it
     came from, so a label removed by accident must be ABSENT from the result
     rather than present and empty.
  4. THE STAMP. A card whose wording a human changed has to say so.

Run (offline, instant):  ./.venv-1/bin/python3 test_city_discussion_text.py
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
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}"
          + (f"  --  {detail}" if detail else ""))
    if not cond and not _SCRIPT:
        raise AssertionError(name + (f"  --  {detail}" if detail else ""))


PAYLOAD = {
    "location": {"name": "rome", "title": "ROME, GA", "station": "KRMG",
                 "timezone": "America/New_York"},
    "generated_utc": "2026-08-03 11:47Z",
    "seven_day": [{"name": f"Day {i}"} for i in range(7)],
    "active_alerts": [],
}

DRAFT = {
    "engine": "Claude (claude-opus-5)",
    "headline": "A wet, muggy week, with Tuesday the wettest day.",
    "headline_focus": "Tuesday the wettest day",
    "synopsis": "A cut-off upper low parked over the Southeast keeps north "
                "Georgia in moist southwest flow all week, so the daily rhythm "
                "barely changes from one afternoon to the next.\n\nRain chances "
                "peak Tuesday and stay near half the week.",
    "near_term": "Storm coverage builds through the afternoon, peaking "
                 "mid-afternoon near 4 PM with a **muggy low of 69** tonight.",
    "extended": "Tuesday is the standout wet day; Thursday is the warmest.",
    "alert_detail": "",
    "key_points": [
        {"label": "WETTEST DAY", "kind": "storm",
         "text": "Tuesday brings numerous storms, peaking mid-afternoon.",
         "note": "Plan outdoor time for the morning"},
        {"label": "HEAT BUILDS", "kind": "heat",
         "text": "Highs climb to 91 by Thursday and hold near 90.", "note": ""},
    ],
    "hazards": [
        {"kind": "rain", "title": "Localized flash flooding",
         "detail": "slow storm motion can drop heavy rain on a small area",
         "when": "Today through Saturday afternoons"},
        {"kind": "wind", "title": "Gusty storm downdrafts",
         "detail": "stronger storms may gust 30 to 50 mph Saturday",
         "when": "Today and Tuesday afternoons"},
    ],
    "confidence": {
        "periods": [{"label": "Days 1-2 - storm timing", "level": "high"},
                    {"label": "Days 5-7 - weekend rain", "level": "low"}],
        "caveat": "The daily rain chance is reliable; the exact location of "
                  "each storm is not."},
    "x_lead": "Rome, GA: a wet and muggy week. Tuesday is the wettest day.",
    "x_thread": ["A cut-off upper low sits over the Southeast.",
                 "Thursday is the warmest day at 91."],
    "alt_text": "Seven-day forecast poster for Rome, Georgia.",
}

_FIELDS = ("headline", "headline_focus", "synopsis", "near_term", "extended",
           "alert_detail", "key_points", "hazards", "confidence",
           "x_lead", "x_thread", "alt_text")


def _round_trip(disc):
    text = cd.render_discussion_text(PAYLOAD, disc)
    return text, cd.normalize({**disc, **cd.parse_discussion_text(text)})


def test_fidelity():
    print("\nround trip — nothing changes on the way through")
    start = cd.normalize(dict(DRAFT))
    _text, back = _round_trip(start)
    for f in _FIELDS:
        check(f"{f} survives", start.get(f) == back.get(f),
              f"{start.get(f)!r} -> {back.get(f)!r}"
              if start.get(f) != back.get(f) else "")
    check("the engine label is not in the file, so it survives by fallback",
          back.get("engine") == DRAFT["engine"])


def _sweep(phrase):
    """Wrap and rejoin `phrase` at EVERY alignment, returning the offsets it
    does not survive.

    Sweeping is the point. Whether a hyphen breaks depends on which column it
    lands in, so one fixed sentence catches this only by luck — the first cut
    of this test used a paragraph whose break missed the hyphen, and it passed
    with the bug reintroduced.
    """
    bad = []
    for n in range(24):
        para = ("word " * n) + phrase
        if cd._unwrap(cd._wrap(para)) != para:
            bad.append(n)
    return bad


def test_wrapping_is_presentation():
    print("\nwrapping — a word the editor never touched must not change")
    long_para = ("Storm coverage builds mid-afternoon and the well-mixed "
                 "boundary layer holds on into the evening, a slow-moving "
                 "pattern that repeats itself day after day after day.")
    _text, back = _round_trip(cd.normalize({**DRAFT, "extended": long_para}))
    check("a full section survives the file", back["extended"] == long_para,
          "" if back["extended"] == long_para else back["extended"])
    for phrase in ("storms peaking mid-afternoon near 3 PM",
                   "a well-mixed boundary layer into the evening",
                   "slow-moving storms over saturated ground"):
        bad = _sweep(phrase)
        check(f"survives every alignment: ...{phrase[:34]}...", not bad,
              f"corrupted at offsets {bad}" if bad else "")
    text = cd.render_discussion_text(PAYLOAD, cd.normalize(dict(DRAFT)))
    check("the file is actually wrapped for reading",
          max(len(l) for l in text.splitlines()) <= 80)
    check("a paragraph break survives as a paragraph break",
          _round_trip(cd.normalize(dict(DRAFT)))[1]["synopsis"].count("\n\n") == 1)


def test_structure_is_structure():
    print("\nstructured sections come back as fields, not as prose")
    _text, back = _round_trip(cd.normalize(dict(DRAFT)))
    check("a key point keeps its label, kind and note",
          back["key_points"][0]["label"] == "WETTEST DAY"
          and back["key_points"][0]["kind"] == "storm"
          and back["key_points"][0]["note"].startswith("Plan outdoor"))
    check("a hazard keeps the WHEN the card refuses to print without",
          [h["when"] for h in back["hazards"]]
          == [h["when"] for h in DRAFT["hazards"]])
    check("confidence meters keep their levels",
          [p["level"] for p in back["confidence"]["periods"]] == ["high", "low"])
    check("the X thread stays a list of posts",
          back["x_thread"] == DRAFT["x_thread"])


def test_editor_can_break_things_safely():
    print("\nthe file is edited by hand, so the failures are typing")
    start = cd.normalize(dict(DRAFT))
    text = cd.render_discussion_text(PAYLOAD, start)

    cut = "\n".join(l for l in text.splitlines()
                    if l.strip() != "[PATTERN SYNOPSIS]")
    check("a deleted label is ABSENT, so the draft's own text stands",
          "synopsis" not in cd.parse_discussion_text(cut))

    emptied, skip = [], False
    for l in text.splitlines():
        if l.strip() == "[DAYS 2-7]":
            emptied.append(l)
            skip = True
            continue
        if skip and l.startswith("["):
            skip = False
        if not skip:
            emptied.append(l)
    check("a label kept but emptied drops the section on purpose",
          cd.parse_discussion_text("\n".join(emptied))["extended"] == "")

    check("the editor guidance never reaches the card",
          "KIND is one of" not in cd.parse_discussion_text(text)["hazards"][0]
          ["detail"])

    colon = text.replace("LABEL: WETTEST DAY",
                         "LABEL: WETTEST DAY\nnote to self: check the timing")
    check("a colon in ordinary prose is not read as a field",
          cd.parse_discussion_text(colon)["key_points"][0]["text"]
          .startswith("note to self: check the timing"))

    try:
        cd.parse_discussion_text("just some notes I typed")
        check("a file that is not ours is refused", False, "no ValueError")
    except ValueError:
        check("a file that is not ours is refused", True)


def test_the_stamp():
    print("\nprovenance — who wrote the words on the card")
    check("an unedited draft names the engine only",
          cd.provenance(DRAFT) == "Claude (claude-opus-5)")
    check("an edited one says so",
          cd.provenance({**DRAFT, "human_edited": True})
          == "Claude (claude-opus-5) · EDITED BY HUMAN")
    check("and both footers follow it",
          cd._footer_left({"human_edited": True}, "FULL DISCUSSION")
          == "FROSTBYTE · AI DRAFT, EDITED BY HUMAN · FULL DISCUSSION"
          and "AI-GENERATED" in cd._footer_left({}, "SHORT BRIEF"))


def test_the_two_files_find_each_other():
    print("\n--from-text has to find the draft the forecast lives in")
    txt = cd.text_path_for("/out/city_discussion", "rome", "20260803_114905")
    check("the text is named off the same key and stamp",
          txt.endswith("rome_discussion_20260803_114905.txt"))
    check("and the draft is derivable from it",
          cd.bundle_path_for(txt).endswith("rome_draft_20260803_114905.json"))
    check("a renamed file resolves to nothing, so the CLI can say --bundle",
          cd.bundle_path_for("/tmp/my notes.txt") == "")
    check("a card PNG's stem is not mistaken for the text's",
          cd.bundle_path_for("/out/rome_discussion_full_20260803_114905.png")
          == "")


def main():
    global _SCRIPT
    _SCRIPT = True
    print("=" * 70)
    print("city_discussion — editable text round trip")
    print("=" * 70)
    test_fidelity()
    test_wrapping_is_presentation()
    test_structure_is_structure()
    test_editor_can_break_things_safely()
    test_the_stamp()
    test_the_two_files_find_each_other()
    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())

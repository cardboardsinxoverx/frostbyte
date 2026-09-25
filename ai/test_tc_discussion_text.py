"""Validate tc_discussion's editable-text round trip (the hand-edit path).

The card is a PNG, so this text file is the only way a forecaster changes a word
without paying for another guidance-to-prose run — and everything about it fails
SILENTLY. A round trip that drops a section, rejoins a wrapped line wrong or
eats a post still produces a clean-looking card about a live cyclone; it just is
not the card the person wrote. So the guarantees worth pinning are:

  1. FIDELITY. render -> parse -> render returns every section and the whole
     post pack unchanged. Measured failure: `break_on_hyphens` is on by default
     in textwrap, and _unwrap rejoins wrapped lines with a space, so a real
     WP12 discussion came back saying "6.3-hour- old snapshot".
  2. A DELETED LABEL FALLS BACK. --from-text overlays the parse on the bundled
     draft, so a label removed by accident must be ABSENT from the result
     rather than present and empty — otherwise a slip silently blanks a section
     of a discussion about a storm someone is making decisions against.
  3. A FILE THAT IS NOT OURS IS REFUSED, with a ValueError main() can catch.
  4. THE STAMP. A card whose wording a human changed has to say so.

The sibling file for the city 7-day product is test_city_discussion_text.py;
both formats are deliberately the same, so the two suites read alike.

Run (offline, instant):  ./.venv-1/bin/python3 test_tc_discussion_text.py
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

import tc_discussion as td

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


DATA = {
    "storm": {"id": "WP122026", "name": "Podul", "basin": "West Pacific",
              "agency": "JTWC", "advisory_number": "14"},
    "current_from_advisory": {"vmax_kt": 85, "mslp_mb": 963},
    "guidance_cycle": "2026080412",
}

# One paragraph per section, all prose — that is the whole shape of a TC
# discussion. The hyphens are load-bearing: they are what the old wrap broke.
_PARA = ("The microwave read is stale, a 6.3-hour-old snapshot: at 0412Z the "
         "37 GHz pass showed a closed low-level ring with a mid-level center "
         "displaced west-southwest of the deepest convection, and the "
         "storm-relative inflow still favors the east side.")
_PARA2 = ("Track guidance is tightly clustered through 48 hours.\n\nBeyond "
          "that the spread opens on the ridge's western extent, which is the "
          "whole forecast problem after day three.")

DRAFT = {
    "engine": "Claude (claude-opus-5)",
    "x_lead": "Podul is a 85-kt typhoon west-southwest of Okinawa.",
    "x_thread": ["Deep-layer shear is 15 kt out of the west-northwest.",
                 "The JTWC forecast peaks it near 100 kt in 36 hours."],
    "alt_text": "FrostByte discussion card for Typhoon Podul.",
}
for _k, _l in td.SECTIONS:
    DRAFT[_k] = _PARA
DRAFT[td.SECTIONS[-1][0]] = _PARA2          # one multi-paragraph section

_PACK = ("x_lead", "x_thread", "alt_text")


def _round_trip(disc):
    text = td.render_discussion_text(DATA, disc)
    return text, {**disc, **td.parse_discussion_text(text)}


def test_fidelity():
    print("\nround trip — nothing changes on the way through")
    _text, back = _round_trip(dict(DRAFT))
    for key, label in td.SECTIONS:
        check(f"{label} survives", DRAFT[key] == back.get(key),
              "" if DRAFT[key] == back.get(key) else repr(back.get(key)))
    for f in _PACK:
        check(f"{f} survives", DRAFT[f] == back.get(f),
              "" if DRAFT[f] == back.get(f) else repr(back.get(f)))
    check("the engine label is not in the file, so it survives by fallback",
          back.get("engine") == DRAFT["engine"])


def _sweep(phrase, width=78):
    """Wrap and rejoin `phrase` at EVERY alignment, returning the offsets it
    does not survive.

    Sweeping is the point. Whether a hyphen breaks depends on which column it
    lands in, so one fixed sentence catches this only by luck — the first cut
    of this test asserted on a paragraph whose break fell two words away from
    the hyphen and passed with the bug reintroduced.
    """
    bad = []
    for n in range(24):
        para = ("word " * n) + phrase
        if td._unwrap(td._wrap(para, width)) != para:
            bad.append(n)
    return bad


def test_wrapping_is_presentation():
    print("\nwrapping — a word the editor never touched must not change")
    _text, back = _round_trip(dict(DRAFT))
    for phrase in ("a 6.3-hour-old snapshot of the core",
                   "displaced west-southwest of the deepest convection",
                   "the storm-relative inflow layer stays open"):
        bad = _sweep(phrase)
        check(f"survives every alignment: ...{phrase[:34]}...", not bad,
              f"corrupted at offsets {bad}" if bad else "")
    text = td.render_discussion_text(DATA, dict(DRAFT))
    check("the file is actually wrapped for reading",
          max(len(l) for l in text.splitlines()) <= 80)
    check("a paragraph break survives as a paragraph break",
          back[td.SECTIONS[-1][0]].count("\n\n") == 1)
    check("the header rule is layout, not prose",
          not any("=====" in (back[k] or "") for k, _l in td.SECTIONS))


def test_editor_can_break_things_safely():
    print("\nthe file is edited by hand, so the failures are typing")
    text = td.render_discussion_text(DATA, dict(DRAFT))
    first_label = td.SECTIONS[0][1].upper()

    cut = "\n".join(l for l in text.splitlines()
                    if l.strip() != f"[{first_label}]")
    check("a deleted label is ABSENT, so the bundled draft's text stands",
          td.SECTIONS[0][0] not in td.parse_discussion_text(cut))

    emptied, skip = [], False
    for l in text.splitlines():
        if l.strip() == f"[{first_label}]":
            emptied.append(l)
            skip = True
            continue
        if skip and l.startswith("["):
            skip = False
        if not skip:
            emptied.append(l)
    check("a label kept but emptied drops the section on purpose",
          td.parse_discussion_text("\n".join(emptied))[td.SECTIONS[0][0]] == "")

    blank = dict(DRAFT)
    blank[td.SECTIONS[1][0]] = ""
    check("the empty-section placeholder is prose, not content",
          _round_trip(blank)[1][td.SECTIONS[1][0]] == "")

    # The no-raise verdict sits in `else`, outside the try: check() raises
    # under pytest, and the broad handler below would otherwise catch that
    # AssertionError and report it as the parser raising the wrong type.
    try:
        td.parse_discussion_text("just some notes I typed")
    except ValueError as e:
        # ValueError specifically: main() catches (OSError, ValueError) and
        # prints the message. This raised NameError until the message's own
        # `path` became a parameter.
        check("a file that is not ours is refused with a ValueError",
              "[SECTION]" in str(e))
    except Exception as e:                                    # noqa: BLE001
        check("a file that is not ours is refused with a ValueError", False,
              f"raised {type(e).__name__}: {e}")
    else:
        check("a file that is not ours is refused", False, "no raise")


def test_the_post_pack():
    print("\nthe post pack rides in the same file, so it can be trimmed there")
    text = td.render_discussion_text(DATA, dict(DRAFT))
    trimmed = text.replace("The JTWC forecast peaks it near 100 kt in 36 hours.",
                           "JTWC peaks it near 100 kt in 36 hours.")
    back = td.parse_discussion_text(trimmed)
    check("a trimmed post comes back trimmed",
          back["x_thread"] == [DRAFT["x_thread"][0],
                               "JTWC peaks it near 100 kt in 36 hours."])
    dropped = text.replace(DRAFT["x_thread"][1], "")
    check("a post deleted outright leaves no empty post behind",
          len(td.parse_discussion_text(dropped)["x_thread"]) == 1)


def test_the_stamp():
    print("\nprovenance — who wrote the words on the card")
    check("an unedited draft names the engine only",
          td.provenance(DRAFT) == "Claude (claude-opus-5)")
    check("an edited one says so",
          td.provenance({**DRAFT, "human_edited": True})
          == "Claude (claude-opus-5) · EDITED BY HUMAN")
    check("a draft with no engine still says something",
          td.provenance({}) == "template")
    check("and the stamp reaches the file a forecaster reads",
          "EDITED BY HUMAN" in "\n".join(td.render_discussion_text(
              DATA, {**DRAFT, "human_edited": True}).split("=" * 72)[0]
              .splitlines()))


def test_the_two_files_find_each_other():
    print("\n--from-text has to find the bundle the storm lives in")
    card = "/out/tc_discussion/WP122026_discussion_20260804_103711.png"
    check("the text is named off the card's stem",
          td.text_path_for(card).endswith("_discussion_20260804_103711.txt"))
    check("and the bundle off either of them",
          td.bundle_path_for(td.text_path_for(card))
          == td.bundle_path_for(card)
          == "/out/tc_discussion/WP122026_discussion_20260804_103711_bundle.json")


def main():
    global _SCRIPT
    _SCRIPT = True
    print("=" * 70)
    print("tc_discussion — editable text round trip")
    print("=" * 70)
    test_fidelity()
    test_wrapping_is_presentation()
    test_editor_can_break_things_safely()
    test_the_post_pack()
    test_the_stamp()
    test_the_two_files_find_each_other()
    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())

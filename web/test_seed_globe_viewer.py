"""The SHIPPED SEED globes must carry the CURRENT viewer.

WHY THIS FILE EXISTS. A seed page (seed/globe/*.html) inlines the whole of
gui_web/meso_globe.html -- the drawing code, not just the weather. So a seed
built against an older template is a stale VIEWER, and it goes on screen
first, before any live build exists, on exactly the launches where nobody has
a second page to compare it against.

That is not hypothetical. On 2026-09-10 the Tropical tab was showing live
0811Z advisories, a title card reading the current hour -- and an
installer-vintage layer rack underneath, because the fresh payload had been
poured into the shipped seed's drawing code through FB_LOAD. Two symptoms
Evan hit: Forecast wind radii missing from the rack, and the wheel gliding
the globe into the flat landscape sector on zoom-in, a handoff the viewer
had dropped four days earlier ("stop making the globes do this crap where it
turns landscape view when you zoom in").

The swap road now refuses a cross-viewer payload (StormGlobeWindow and
MesoPanel both fingerprint the live viewer), so new weather can no longer
land in an old page. This file closes the other half: it fails the moment
the template changes without the seeds being re-baked, so a release cannot
ship a viewer nobody is running any more.

WHEN IT FAILS, RE-BAKE:

    .venv-1/bin/python3 packaging/make_seed_globes.py

and commit what seed/globe/ gets. That is the whole fix; there is nothing to
edit in here.

WHAT IT COMPARES. bake() is a token substitution, so a seed is the template
with each __FB_*__ placeholder swapped for its payload/asset text and the
<title> restamped from meta.title. Everything BETWEEN those substitutions is
the template verbatim -- and that is the drawing code. So the test asserts
the template's literal segments appear, in order, in the seed. Two of the
substitutions are drawing code too: gui_web/fb_core.css and fb_core.js, the
shared core every globe calls into, which bake() inlines at __FB_CORE_CSS__
and __FB_CORE_JS__. Those are compared verbatim as well. Asset content
(coastlines, borders) is deliberately not compared: those are data, they cost
minutes to rebuild here, and a seed carrying older borders still draws the
way the app draws.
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
import re

import pytest

HERE = _fb_sources.ROOT
TEMPLATE = os.path.join(HERE, "gui_web", "meso_globe.html")
SEED_DIR = os.path.join(HERE, "seed", "globe")

# Every substitution bake() makes: the __FB_*__ tokens the template declares,
# plus the <title> inner text _stamp_title rewrites from the payload. Scanned
# rather than listed so a token added tomorrow is covered without an edit.
_TOKEN = re.compile(r"__FB_[A-Z0-9_]+__|(?<=<title>).*?(?=</title>)")

# Long enough that a match is the template's code and not an accident of
# whitespace; short enough that every real gap between tokens is checked.
_MIN_SEGMENT = 40


def _seeds():
    try:
        names = sorted(n for n in os.listdir(SEED_DIR) if n.endswith(".html"))
    except OSError:
        return []
    return names


def _segments():
    with open(TEMPLATE, encoding="utf-8") as fh:
        html = fh.read()
    return [s for s in _TOKEN.split(html) if s and len(s) >= _MIN_SEGMENT]


@pytest.mark.parametrize("name", _seeds() or ["<none shipped>"])
def test_the_shipped_seed_carries_the_current_viewer(name):
    if name == "<none shipped>":
        pytest.skip("no seed/globe/*.html in this checkout")
    path = os.path.join(SEED_DIR, name)
    with open(path, encoding="utf-8") as fh:
        seed = fh.read()

    segs = _segments()
    # The template is a head, ten __FB_*__ tokens and two big literal blocks
    # (the stylesheet and the ~450 KB script that draws). Coverage is what
    # matters, not the piece count: if a refactor ever leaves most of the
    # file inside substituted assets, this test has quietly stopped looking
    # at the drawing code and should say so rather than pass.
    covered = sum(len(s) for s in segs)
    whole = os.path.getsize(TEMPLATE)
    assert covered > 0.9 * whole, (
        "only %d of %d template bytes are literal — this test is no longer "
        "comparing the viewer" % (covered, whole))

    pos = 0
    for i, seg in enumerate(segs):
        at = seed.find(seg, pos)
        if at < 0:
            # Name the first line that went missing -- "re-bake" is the fix
            # either way, but a diff you can read beats a byte count.
            lost = next((ln.strip() for ln in seg.splitlines() if ln.strip()),
                        seg[:60])
            pytest.fail(
                "%s was baked from an OLDER gui_web/meso_globe.html: the "
                "viewer diverges at template segment %d/%d, first line %r.\n"
                "Re-bake it and commit what it writes:\n"
                "    .venv-1/bin/python3 packaging/make_seed_globes.py"
                % (name, i + 1, len(segs), lost[:120]))
        pos = at + len(seg)


# The core the template inlines, by token. Code, not data, and small (about
# 7 KB and 16 KB), so unlike the vector assets it is compared byte for byte.
_CORE = (("__FB_CORE_CSS__", "fb_core.css"), ("__FB_CORE_JS__", "fb_core.js"))


@pytest.mark.parametrize("name", _seeds() or ["<none shipped>"])
def test_the_shipped_seed_carries_the_current_core(name):
    """The segment walk above splits the template on EVERY __FB_*__ token,
    the two core tokens included, so it never looks at what was inlined
    there. An edit to fb_core.js (FB.fit, FB.observe, FB.payload, the
    theming every globe calls) without a re-bake left it green while the
    installer shipped first-launch globes drawing with the old core. So the
    current core must sit in the seed verbatim, in the order its tokens
    take in the template."""
    if name == "<none shipped>":
        pytest.skip("no seed/globe/*.html in this checkout")
    with open(TEMPLATE, encoding="utf-8") as fh:
        template = fh.read()
    with open(os.path.join(SEED_DIR, name), encoding="utf-8") as fh:
        seed = fh.read()

    missing = [tok for tok, _f in _CORE if tok not in template]
    assert not missing, (
        "gui_web/meso_globe.html no longer inlines %s -- update _CORE here "
        "so the seed's core is still compared" % ", ".join(missing))

    pos = 0
    for tok, fname in sorted(_CORE, key=lambda c: template.index(c[0])):
        with open(os.path.join(HERE, "gui_web", fname), encoding="utf-8") as fh:
            core = fh.read()
        at = seed.find(core, pos)
        if at < 0:
            pytest.fail(
                "%s carries an OLDER gui_web/%s than this checkout (the text "
                "inlined at %s differs).\nRe-bake it and commit what it "
                "writes:\n    .venv-1/bin/python3 packaging/make_seed_globes.py"
                % (name, fname, tok))
        pos = at + len(core)


@pytest.mark.parametrize("name", _seeds() or ["<none shipped>"])
def test_no_seed_still_glides_the_globe_into_landscape(name):
    """The named symptom, pinned on its own.

    The segment walk above would catch this too, but only as "segment 41 of
    308 moved". This says what actually reaches the reader: a shipped globe
    whose wheel hands off to the flat sector view, which is the thing Evan
    asked never to happen again. Both the retired hint text and the retired
    branch, because a page can carry either without the other.
    """
    if name == "<none shipped>":
        pytest.skip("no seed/globe/*.html in this checkout")
    with open(os.path.join(SEED_DIR, name), encoding="utf-8") as fh:
        seed = fh.read()
    assert "scroll in for the flat sector view" not in seed, (
        "%s still offers the zoom-into-landscape handoff in its own hint "
        "line -- it is an old viewer; re-bake seed/globe/" % (name,))
    assert "scroll to zoom" in seed, (
        "%s does not carry the stays-a-globe wheel at all" % (name,))

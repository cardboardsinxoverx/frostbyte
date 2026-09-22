"""Whose forecast is on the cone chart — and whether it says so.

A cone chart makes three claims about where its lines came from: the colour of
the centerline, the word beside it in the legend, and the product's own title
(which becomes its filename). They came from two different places, so they
could disagree — and on 2026-09-20 they did. EP992026, an invest, went out
headed "NHC Cone Forecast for INVEST (EP992026)" with a red "Official
Forecast" centerline, over a cone drawn here out of climatological track
error, on a morning NHC had issued nothing at all: its a-deck carried no OFCL
row and no TCM slot was serving it.

Evan: "the multi model cone IS NOT the NHC cone. it must say its a multi model
cone if its self drawn like this", and of the centerline, "yeah change that...
it might be worth changing the color of the line too".

The rule is one function now, in each basin, and this is what it says. The
three basins are separate scripts that grew apart, so each is checked: a fix
that lands in the Atlantic and not the Pacific is the same bug with a smaller
blast radius.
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
import importlib

import pytest

BASINS = ["tropical_atl", "tropical_epac", "tropical_wpac"]


@pytest.fixture(params=BASINS)
def basin(request):
    return importlib.import_module(request.param)


def test_an_office_that_issued_nothing_is_never_credited(basin):
    """The one that caused this. An invest has no advisory behind it, so a
    track in the official slot is guidance whatever put it there."""
    assert basin._track_kind(has_official=True, has_consensus=False,
                             is_invest=True) == "guidance"
    assert basin._track_kind(has_official=True, has_consensus=True,
                             is_invest=True) == "consensus", \
        "with models to hand, the consensus is the better stand-in"


def test_a_real_advisory_is_still_the_official_forecast(basin):
    """The common case must not have moved: a named storm with an OFCL track
    draws NHC's (or JTWC's) forecast, in red, and says so."""
    assert basin._track_kind(True, True, False) == "official"
    assert basin._track_kind(True, False, False) == "official"
    assert basin._track_color(is_consensus=False, is_unofficial=False) == "red"


def test_the_consensus_stands_in_when_there_is_no_forecast(basin):
    assert basin._track_kind(False, True, False) == "consensus"
    assert basin._track_kind(False, True, True) == "consensus"
    assert basin._track_color(True, False) == "#00E5FF"


def test_nothing_to_draw_is_nothing(basin):
    assert basin._track_kind(False, False, False) is None
    assert basin._track_kind(False, False, True) is None


def test_the_three_provenances_are_three_colours(basin):
    """A reader has to be able to tell them apart before believing a point on
    the line, so the colour carries it too ("it might be worth changing the
    color of the line too")."""
    seen = {basin._track_color(False, False),      # official
            basin._track_color(True, False),       # consensus
            basin._track_color(False, True)}       # guidance
    assert len(seen) == 3, f"two provenances share a colour: {seen}"
    assert basin._track_color(False, True) == basin.UNOFFICIAL_TRACK_COLOR


def test_the_guidance_colour_is_not_already_taken(basin):
    """Violet, because a chart this busy has no spare primaries: the cone is
    grey, the danger swath and the consensus cyan, the wind radii yellow /
    orange / red, the watches and warnings NHC's own four."""
    taken = {"red", "yellow", "blue", "magenta", "white",
             basin.DANGER_SWATH_COLOR.lower()}
    assert basin.UNOFFICIAL_TRACK_COLOR.lower() not in taken


def test_every_basin_answers_the_same_way():
    """Three scripts, one rule. They have drifted before."""
    mods = [importlib.import_module(b) for b in BASINS]
    for args in ((True, False, True), (True, True, True), (True, True, False),
                 (False, True, False), (False, False, False)):
        kinds = {m._track_kind(*args) for m in mods}
        assert len(kinds) == 1, f"{args}: the basins disagree -> {kinds}"
    colours = {m.UNOFFICIAL_TRACK_COLOR for m in mods}
    assert len(colours) == 1, f"the guidance track is a different colour per basin: {colours}"

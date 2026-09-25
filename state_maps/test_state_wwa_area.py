"""Every state's hazard map asks the NWS about its own state.

THE BUG THIS PINS. The WWA sibling of each state map fetches
api.weather.gov/alerts/active?area=<code>, then clips what comes back to the
state's outline. Fifteen of the twenty-four were ported from sc_wwa.py with the
call left as get_nws_alerts('SC', ...), so Ohio's map asked for South
Carolina's alerts, clipped them to Ohio, found nothing inside, and drew a green
"No Active" header over live flash flood warnings. The run exited 0, and it
shipped in 0.4.0. A false all-clear is the worst answer a warnings map can give,
and nothing that renders the map can notice it, so the check is on the source.

It reads the files and never imports them: importing a state map pulls in
cartopy, the radar stack and a network fetch at module level.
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
import ast
import os
import re

import pytest

HERE = _fb_sources.ROOT
STATE_DIR = os.path.join(HERE, "state_maps")
WWA = sorted(f for f in os.listdir(STATE_DIR) if re.fullmatch(r"[a-z]{2}_wwa\.py", f))


def _string_args(tree, func_name):
    """The first positional argument of every call to `func_name`, when it is a
    string literal; the `state=` keyword too, for load_nws_zone_lookup."""
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name != func_name:
            continue
        if node.args and isinstance(node.args[0], ast.Constant):
            out.append(node.args[0].value)
        for kw in node.keywords:
            if kw.arg == "state" and isinstance(kw.value, ast.Constant):
                out.append(kw.value.value)
    return out


def test_the_whole_family_is_here():
    # 24 states ship a hazard map. If this drops, a file was renamed and the
    # checks below quietly stopped covering it.
    assert len(WWA) >= 24, WWA


@pytest.mark.parametrize("fname", WWA)
def test_a_hazard_map_fetches_its_own_states_alerts(fname):
    ab = fname[:2].upper()
    src = open(os.path.join(STATE_DIR, fname), encoding="utf-8").read()
    tree = ast.parse(src)
    fetched = _string_args(tree, "get_nws_alerts")
    assert fetched, f"{fname} never calls get_nws_alerts with a literal state"
    assert set(fetched) == {ab}, f"{fname} asks the NWS about {fetched}, not {ab}"
    zones = _string_args(tree, "load_nws_zone_lookup")
    assert set(zones) <= {ab}, f"{fname} loads zone shapes for {zones}, not {ab}"


@pytest.mark.parametrize("fname", [f for f in WWA if not f.startswith("sc_")])
def test_the_log_names_the_state_being_drawn(fname):
    # Not cosmetic: 'SC-clipped' in Ohio's log is how the bug above hid in
    # plain sight for a release.
    src = open(os.path.join(STATE_DIR, fname), encoding="utf-8").read()
    assert "SC-clipped" not in src and "over SC." not in src, fname

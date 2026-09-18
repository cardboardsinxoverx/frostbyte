"""The standalone check scripts still find the code they copy out of the engine.

THE GAP THIS CLOSES. test_cape.py, test_li.py, test_shear.py, test_composites.py
and test_kinematics.py are not pytest modules. They are hand-run check scripts
that lift the thermodynamics out of weather_maps.py by regex --

    for f in ['_svp_pa', '_mix_ratio', ...]:
        m = re.search(rf'^def {f}\\(.*?(?=^def |\\Z)', src, re.M | re.S)
        exec(m.group(0), ns)

-- so they can exercise the real parcel code without importing cartopy and the
rest of the map stack. conftest.py deliberately keeps pytest from collecting
them (they call sys.exit at import), which is correct and has a cost: nothing
in the suite notices when a rename in weather_maps.py makes one of those regexes
miss. The script does not fail gracefully either; `m` comes back None and it
dies on `m.group(0)`, weeks later, in front of whoever finally ran it by hand.

This module is collected, so the rename fails CI instead. It does not run the
check scripts -- it reads which names each one reaches for and asserts the
engine still offers them, which is the whole of what a rename breaks.

Adding a name to one of those lists needs nothing here; the lists are read from
the scripts themselves.
"""
import ast
import os
import re

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))

# The scripts that lift code out of another file by regex, and the file each
# one reads. Discovered rather than hardcoded so a sixth script is covered the
# day it is written.
EXTRACT_RE = re.compile(r"re\.search\(\s*rf?['\"]\^")


def _extract_scripts():
    found = []
    for name in sorted(os.listdir(HERE)):
        if not (name.startswith("test_") and name.endswith(".py")):
            continue
        if name == os.path.basename(__file__):
            continue
        path = os.path.join(HERE, name)
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        if not EXTRACT_RE.search(text):
            continue
        m = re.search(r"open\(\s*['\"]([^'\"]+\.py)['\"]", text)
        if m:
            found.append((name, m.group(1)))
    return found


SCRIPTS = _extract_scripts()


def _names_reached_for(script_path):
    """Every string literal the script loops over to build a '^def NAME' or
    '^NAME =' search. Read from the AST rather than by regex, so reformatting
    the list does not quietly empty this check out."""
    tree = ast.parse(open(script_path, encoding="utf-8").read())
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.For):
            continue
        if not isinstance(node.iter, (ast.List, ast.Tuple)):
            continue
        items = [e.value for e in node.iter.elts
                 if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if not items:
            continue
        # only loops whose body actually performs one of the extractions
        calls = {c.func.attr for c in ast.walk(ast.Module(body=node.body, type_ignores=[]))
                 if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)}
        if not calls & {"search", "match", "findall"}:
            continue
        names.update(items)
    return names


def test_there_are_extract_scripts_to_check():
    """If this fails, either the scripts were deleted or _extract_scripts
    stopped recognizing them -- and every assertion below silently passes on an
    empty set, which is the failure mode this exists to avoid."""
    assert SCRIPTS, "no regex-extract check scripts found; has the pattern changed?"


@pytest.mark.parametrize("script,source", SCRIPTS)
def test_extract_script_names_still_exist(script, source):
    """Every name the script reaches for is still findable in the engine, in
    one of the two shapes the scripts search for: a def, or a module constant."""
    src_path = os.path.join(HERE, source)
    assert os.path.exists(src_path), f"{script} reads {source}, which is missing"
    src = open(src_path, encoding="utf-8", errors="replace").read()

    wanted = _names_reached_for(os.path.join(HERE, script))
    assert wanted, f"{script}: found no extracted names -- the parse missed them"

    missing = []
    for name in sorted(wanted):
        as_def = re.search(rf"^def {re.escape(name)}\(", src, re.M)
        as_const = re.search(rf"^{re.escape(name)}\s*=", src, re.M)
        # a tuple unpack, e.g. `_RD, _CP_D, _EPS_W = ...`
        as_tuple = re.search(rf"^[\w, ]*\b{re.escape(name)}\b[\w, ]*=", src, re.M)
        if not (as_def or as_const or as_tuple):
            missing.append(name)

    assert not missing, (
        f"{script} extracts these from {source} by regex, and they are no longer "
        f"there: {missing}. The script will die on `m.group(0)` the next time "
        f"anyone runs it. Either restore the names or update the list in {script}."
    )


@pytest.mark.parametrize("script,source", SCRIPTS)
def test_extract_script_literal_searches_still_match(script, source):
    """The searches written out as literals rather than looped over -- the
    `^_RD, _CP_D, _EPS_W = ` line every thermo script starts with."""
    src = open(os.path.join(HERE, source), encoding="utf-8", errors="replace").read()
    text = open(os.path.join(HERE, script), encoding="utf-8", errors="replace").read()

    literals = re.findall(r"re\.search\(\s*r['\"](\^[^'\"]+)['\"]", text)
    unmatched = [pat for pat in literals
                 if "{" not in pat and not re.search(pat, src, re.M | re.S)]
    assert not unmatched, (
        f"{script} searches {source} for these patterns and none of them match "
        f"any more: {unmatched}"
    )

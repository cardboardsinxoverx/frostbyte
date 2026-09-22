"""Polish is recorded as polish: contour labels and brand marks are cosmetic losses.

fb_softfail has two weights. A LAYER loss marks the chart degraded; a
COSMETIC one is remembered without that flag. The weights had drifted: the
climate report's logo counted as a lost layer while windrose's emblem counted
as cosmetic, and failed contour labels marked meso_wpac and bathymetry runs
degraded although the contours themselves still drew. A census over the
sidecars then reported polish as data loss.

This reads every fb_softfail call in the tree, so a new site that records a
label or a brand mark at layer weight fails here.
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

HERE = _fb_sources.ROOT
SKIP_DIRS = {".git", ".claude", "stage", "frostbyte", "venv", ".venv-1", "output",
             "cache", "__pycache__", "node_modules"}
LAYER_CALLS = {"note", "note_current", "layer"}
POLISH = ("contour labels", "image layer (logo", "image layer (emblem")


def _softfail_calls():
    for dp, dns, fns in os.walk(HERE):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            if not fn.endswith(".py") or fn.startswith("test_"):
                continue
            path = os.path.join(dp, fn)
            try:
                src = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            if "fb_softfail." not in src:
                continue
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "fb_softfail" and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str)):
                    yield (os.path.relpath(path, HERE), node.lineno,
                           node.func.attr, node.args[0].value)


def test_labels_and_brand_marks_are_cosmetic():
    wrong = [f"{f}:{ln} {call}({name!r})" for f, ln, call, name in _softfail_calls()
             if call in LAYER_CALLS and name.startswith(POLISH)]
    assert not wrong, "polish recorded as a lost layer:\n" + "\n".join(wrong)


def test_the_climate_report_logo_is_named_for_what_it_is():
    names = {name for f, _ln, _c, name in _softfail_calls()
             if os.path.basename(f) == "climate_report.py"}
    assert "image layer (station)" not in names
    assert "image layer (logo)" in names

"""The state-map family holds the same fixes in every state.

WHAT THIS PINS. Twenty-four states each ship a surface map (<ab>_wx.py; Georgia's
is ga_wx_old.py), an NDFD forecast map (<ab>_wx_fcst.py), a hazard map
(<ab>_wwa.py) and an SPC outlook map (<ab>_spc.py). They were ported from the
South Carolina files by scripts/state_port, so every fix to one of them is really
a fix to ninety-six files, and the way a fix goes missing is one state quietly
keeping the old code. Each check below reads every file in the family.

It reads the files and never imports them: importing a state map pulls in
cartopy, the radar stack and a network fetch at module level. (Same approach as
test_state_wwa_area.py.)
"""
import ast
import glob
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(HERE, "state maps")


def _kind(kind):
    files = sorted(os.path.basename(p)
                   for p in glob.glob(os.path.join(STATE_DIR, f"??_{kind}.py")))
    if kind == "wx":
        files.append("ga_wx_old.py")        # Georgia's live surface map
    return files


WWA, SPC, WX, FCST = _kind("wwa"), _kind("spc"), _kind("wx"), _kind("wx_fcst")
FAMILY = WWA + SPC + WX + FCST


def _tree(fname):
    with open(os.path.join(STATE_DIR, fname), encoding="utf-8") as f:
        return ast.parse(f.read())


def test_the_whole_family_is_here():
    # If a count drops, a file was renamed and the checks below quietly stopped
    # covering it.
    for files in (WWA, SPC, WX, FCST):
        assert len(files) == 24, files


# ---------------------------------------------------------------------------
# A map that dies says so in its exit status                       (165145ac)
# ---------------------------------------------------------------------------
def _main_try(tree):
    for node in tree.body:
        if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and getattr(node.test.left, "id", "") == "__name__"):
            for stmt in node.body:
                if isinstance(stmt, ast.Try):
                    return stmt
    return None


def _exits_nonzero(stmt):
    """`raise SystemExit(n)` / `sys.exit(n)` with a nonzero literal, or a bare
    re-raise."""
    if isinstance(stmt, ast.Raise):
        if stmt.exc is None:
            return True
        call = stmt.exc
    elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        call = stmt.value
        if getattr(call.func, "attr", None) != "exit":
            return False
    else:
        return False
    if not isinstance(call, ast.Call):
        return False
    name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
    if name not in ("SystemExit", "exit"):
        return False
    return (len(call.args) == 1 and isinstance(call.args[0], ast.Constant)
            and call.args[0].value not in (0, None))


@pytest.mark.parametrize("fname", FAMILY)
def test_a_map_that_dies_does_not_exit_0(fname):
    """The launcher shows "Completed successfully." for returncode 0, and fb_batch
    and the rotas record a clean run. Every one of these mains used to catch
    Exception, log it and fall off the end -- exit 0, no image, no error box."""
    t = _main_try(_tree(fname))
    assert t is not None, f"{fname}: no try block under __main__"
    for h in t.handlers:
        caught = getattr(h.type, "id", None)
        if caught in ("Exception", "BaseException", "KeyboardInterrupt") or h.type is None:
            assert _exits_nonzero(h.body[-1]), (
                f"{fname}:{h.lineno} catches {caught} under __main__ and exits 0")


@pytest.mark.parametrize("fname", FCST)
def test_a_forecast_map_with_no_grids_does_not_exit_0(fname):
    """fetch_ndfd_data() failing is a map that was never drawn, the same as a
    crash, so the 'Maps not generated' branch has to leave a nonzero status."""
    t = _main_try(_tree(fname))
    found = False
    for node in ast.walk(t):
        if not isinstance(node, ast.If):
            continue
        msgs = [c.args[0].value for c in ast.walk(ast.Module(body=node.orelse, type_ignores=[]))
                if isinstance(c, ast.Call) and c.args and isinstance(c.args[0], ast.Constant)
                and isinstance(c.args[0].value, str)]
        if any("Maps not generated" in m for m in msgs):
            found = True
            assert any(_exits_nonzero(s) for s in node.orelse), (
                f"{fname}:{node.lineno} logs 'Maps not generated' and exits 0")
    assert found, f"{fname}: no 'Maps not generated' branch to check"

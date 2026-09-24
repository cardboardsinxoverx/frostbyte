"""Tests for My Products (fb_user_products): the formula parser, its
whitelist, the evaluator, the unit check, and the store.

The promise that matters most is the one a person cannot see: a formula is
text that a headless batch replays, and it must never reach Python's own
evaluator. So the rejected-input tests below are not about style -- each is
something that would run code, read a file or hang the process if the
whitelist let it through.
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
import builtins

import numpy as np
import pytest

import fb_recipes
import fb_user_products as up
from fb_user_products import FormulaError


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_recipes, "config_dir", lambda: str(tmp_path))
    return tmp_path


def _grid(v, shape=(3, 4)):
    return np.full(shape, float(v))


# ---------------------------------------------------------------------------
# Parse: what is accepted
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("formula, fields", [
    ("t850 - t500", {"t850", "t500"}),
    ("cape * srh01 / 1e5", {"sbcape", "srh01"}),        # alias resolved
    ("max(0, mlcape) * srh03 / 160000", {"mlcape", "srh03"}),
    ("where(t850 < 0, 1, 0)", {"t850"}),
    ("clip(rh700, 0, 100)", {"rh700"}),
    ("sqrt(u10**2 + v10**2)", {"u10", "v10"}),
    ("hypot(u500, v500)", {"u500", "v500"}),
    ("abs(-z500 + z1000)", {"z500", "z1000"}),
    ("min(t2m, td2m, t925)", {"t2m", "td2m", "t925"}),
    ("where((cape > 1000) and (srh01 > 100), cape, 0)", {"sbcape", "srh01"}),
    ("0 < t850 < 10", {"t850"}),
])
def test_accepted_formulas_name_their_fields(formula, fields):
    assert up.referenced_fields(formula) == frozenset(fields)


def test_every_catalog_field_parses():
    for name in up.FIELDS:
        assert up.referenced_fields(name) == frozenset({name})


# ---------------------------------------------------------------------------
# Parse: what is refused -- including input that would be dangerous
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("formula", [
    "__import__('os').system('echo pwned')",
    "__import__",
    "open('/etc/passwd').read()",
    "eval('1+1')",
    "exec('import os')",
    "compile('1', 'x', 'eval')",
    "globals()",
    "getattr(t850, 'real')",
    "t850.__class__.__bases__[0].__subclasses__()",
    "().__class__.__base__.__subclasses__()",
    "t850.real",
    "np.os.system('x')",
    "t850[0]",
    "(lambda: 1)()",
    "[x for x in (1, 2)]",
    "{'a': 1}",
    "'text'",
    "b'bytes'",
    "f'{t850}'",
    "1j + t850",
    "True + t850",
    "t850 if t500 else t700",
    "(x := t850)",
    "t850; t500",
    "t850\nt500",
    "t850 // 2",
    "t850 % 2",
    "t850 & t500",
    "~t850",
    "not t850",
    "max(t850, t500, key=abs)",
    "max(*t850)",
    "t850 ** t500",
    "t850 ** 100",
    "9 ** 9 ** 9",
    "sqrt(t850, t500)",
    "where(t850 < 0, 1)",
    "t9999",
    "foo",
    "1 + 2",
    "",
    "   ",
    "t850 +",
    "sqrt",
    "t850 " + "+ t850 " * 200,
    "(" * 300 + "t850" + ")" * 300,
])
def test_refused_formulas(formula):
    with pytest.raises(FormulaError):
        up.parse(formula)


def test_refused_input_never_reaches_eval_or_compile(monkeypatch):
    """Belt and braces: with the builtins that would run code booby-trapped
    (compile allowed only for ast.parse's tree-only mode),
    parsing, unit inference and evaluation of both good and bad formulas
    still behave -- the module never calls them."""
    real_compile = builtins.compile

    def trap(*a, **k):
        raise AssertionError("eval/exec was called")

    def ast_only(source, filename, mode, flags=0, *a, **k):
        # ast.parse is compile(..., flags=PyCF_ONLY_AST): a tree, no code
        # object. Anything else would be compiling the formula to run it.
        if not flags & ast.PyCF_ONLY_AST:
            raise AssertionError("compile() was asked for a code object")
        return real_compile(source, filename, mode, flags, *a, **k)
    monkeypatch.setattr(builtins, "eval", trap)
    monkeypatch.setattr(builtins, "exec", trap)
    monkeypatch.setattr(builtins, "compile", ast_only)
    for bad in ("__import__('os')", "open('x')", "t850.real"):
        with pytest.raises(FormulaError):
            up.parse(bad)
    out = up.evaluate("t850 - t500", {"t850": _grid(10), "t500": _grid(-20)})
    assert np.all(out == 30.0)
    assert up.infer_units("t850 - t500") == "°C"


def test_unknown_field_message_suggests_the_close_one():
    with pytest.raises(FormulaError) as e:
        up.parse("t85 - t500")
    assert "t85" in str(e.value) and "t850" in str(e.value)


def test_a_function_name_without_a_call_is_explained():
    with pytest.raises(FormulaError, match="call it"):
        up.parse("sqrt + t850")


def test_an_unlisted_function_names_the_allowed_ones():
    with pytest.raises(FormulaError, match="allowed"):
        up.parse("log(t850)")


# ---------------------------------------------------------------------------
# Evaluate
# ---------------------------------------------------------------------------
def test_difference_of_two_levels():
    f = {"t850": np.array([[10.0, 5.0]]), "t500": np.array([[-20.0, -25.0]])}
    assert np.array_equal(up.evaluate("t850 - t500", f), [[30.0, 30.0]])


def test_ehi_style_product_with_max_and_alias():
    f = {"sbcape": np.array([[-50.0, 2000.0]]), "srh01": np.array([[100.0, 200.0]])}
    out = up.evaluate("max(0, cape) * srh01 / 1e5", f)
    assert np.allclose(out, [[0.0, 4.0]])


def test_where_clip_sqrt_hypot_min_abs():
    f = {"u10": np.array([[3.0, -6.0]]), "v10": np.array([[4.0, 8.0]]),
         "t850": np.array([[-5.0, 5.0]])}
    assert np.allclose(up.evaluate("sqrt(u10**2 + v10**2)", f), [[5.0, 10.0]])
    assert np.allclose(up.evaluate("hypot(u10, v10)", f), [[5.0, 10.0]])
    assert np.allclose(up.evaluate("where(t850 < 0, 1, 0) + 0 * u10", f),
                       [[1.0, 0.0]])
    assert np.allclose(up.evaluate("clip(u10, -5, 5)", f), [[3.0, -5.0]])
    assert np.allclose(up.evaluate("min(u10, v10, t850)", f), [[-5.0, -6.0]])
    assert np.allclose(up.evaluate("abs(u10)", f), [[3.0, 6.0]])


def test_chained_comparison_and_boolean_ops():
    f = {"t850": np.array([[-5.0, 5.0, 15.0]]),
         "rh850": np.array([[90.0, 90.0, 10.0]])}
    assert np.array_equal(up.evaluate("0 < t850 < 10", f), [[0.0, 1.0, 0.0]])
    out = up.evaluate("(t850 < 10) and (rh850 > 50)", f)
    assert np.array_equal(out, [[1.0, 1.0, 0.0]])
    out = up.evaluate("(t850 > 10) or (t850 < 0)", f)
    assert np.array_equal(out, [[1.0, 0.0, 1.0]])


def test_bad_arithmetic_is_blank_not_infinite():
    f = {"t850": np.array([[0.0, 2.0, -4.0]])}
    out = up.evaluate("1 / t850 + sqrt(t850)", f)
    assert np.isnan(out[0, 0]) and np.isnan(out[0, 2])
    assert np.isclose(out[0, 1], 0.5 + np.sqrt(2.0))


def test_min_max_skip_a_missing_cell_rather_than_blanking_it():
    f = {"t850": np.array([[np.nan, 1.0]]), "t500": np.array([[2.0, np.nan]])}
    assert np.array_equal(up.evaluate("max(t850, t500)", f), [[2.0, 1.0]])


def test_evaluate_reports_a_missing_field():
    with pytest.raises(FormulaError, match="t500"):
        up.evaluate("t850 - t500", {"t850": _grid(1)})


def test_evaluate_refuses_mismatched_grids():
    with pytest.raises(FormulaError, match="grid"):
        up.evaluate("t850 - t500", {"t850": _grid(1, (2, 2)),
                                     "t500": _grid(1, (3, 3))})


def test_evaluate_ignores_extra_fields():
    out = up.evaluate("t850 * 2", {"t850": _grid(2), "z500": _grid(570)})
    assert np.all(out == 4.0)


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("formula, units", [
    ("t850 - t500", "°C"),
    ("t850 + 273.15", "°C"),
    ("z500 - z1000", "dam"),
    ("wspd500 * 2", "kt"),
    ("u10 * v10", "kt²"),
    ("sqrt(u10**2 + v10**2)", "kt"),
    ("cape * srh01 / 1e5", "(J/kg)·(m²/s²)"),
    ("1 / wspd850", "1/kt"),
    ("t850 / t500", ""),
    ("where(t850 < 0, 1, 0)", ""),
    ("t850 < 0", "0/1"),
    ("mslp - 1000", "hPa"),
])
def test_inferred_units(formula, units):
    assert up.infer_units(formula) == units


@pytest.mark.parametrize("formula", [
    "t850 + z500",
    "cape - srh01",
    "t850 < rh850",
    "max(t850, wspd850)",
    "where(t850 < 0, t850, rh850)",
    "clip(t850, 0, rh850)",
    "where(t850, 1, 0)",
    "t850 and t500",
])
def test_unit_errors(formula):
    with pytest.raises(FormulaError):
        up.infer_units(formula)


def test_unit_error_message_names_both_units():
    with pytest.raises(FormulaError) as e:
        up.infer_units("t850 + z500")
    assert "°C" in str(e.value) and "dam" in str(e.value)


# ---------------------------------------------------------------------------
# Levels and the whole definition
# ---------------------------------------------------------------------------
def test_levels_range_includes_stop():
    assert up.parse_levels("0:10:2.5") == [0.0, 2.5, 5.0, 7.5, 10.0]


def test_levels_list_is_sorted_and_deduplicated():
    assert up.parse_levels("10, 0, 5 5") == [0.0, 5.0, 10.0]


@pytest.mark.parametrize("bad", ["", "5", "0:10", "10:0:1", "0:10:0",
                                 "a, b", "0:100000:1", "nan, 1"])
def test_bad_levels(bad):
    with pytest.raises(FormulaError):
        up.parse_levels(bad)


def test_levels_text_round_trips():
    assert up.levels_text(up.parse_levels("-20:20:4")) == "-20:20:4"
    assert up.levels_text([0, 1, 5]) == "0, 1, 5"


def _good(**over):
    d = {"name": "Lapse 850-500", "formula": "t850 - t500",
         "cmap": "viridis", "levels": "10:40:2", "units": "°C",
         "title": "850-500 mb Temperature Difference"}
    d.update(over)
    return d


def test_validate_clean_definition():
    rec, errors, warns = up.validate(_good())
    assert errors == [] and warns == []
    assert rec["fields"] == ["t500", "t850"]
    assert rec["levels"][0] == 10.0 and rec["levels"][-1] == 40.0


def test_validate_fills_units_and_title():
    rec, errors, _ = up.validate(_good(units="", title=""))
    assert not errors
    assert rec["units"] == "°C" and rec["title"] == "Lapse 850-500"


def test_kelvin_is_accepted_for_a_temperature_difference():
    _rec, errors, warns = up.validate(_good(units="K"))
    assert not errors and not warns


def test_disagreeing_units_warn_but_do_not_block():
    rec, errors, warns = up.validate(_good(units="m/s"))
    assert not errors
    assert warns and "°C" in warns[0] and "m/s" in warns[0]
    assert rec["units"] == "m/s"


def test_validate_collects_every_error():
    _rec, errors, _ = up.validate({"name": "", "formula": "t850 + z500",
                                   "cmap": "not_a_cmap_xyz", "levels": "1"})
    joined = " ".join(errors)
    assert "name" in joined and "Formula" in joined and "Levels" in joined


def test_unknown_colormap_is_an_error():
    pytest.importorskip("matplotlib")
    _rec, errors, _ = up.validate(_good(cmap="viridiss"))
    assert any("viridis" in e for e in errors)


def test_requirements_fetch_only_what_is_named():
    need = up.requirements(up.referenced_fields("t850 - t500"))
    assert need == {"ua_levels": [85000, 50000], "surface": False, "profile": []}
    need = up.requirements(up.referenced_fields("cape * srh01 + 0 * t2m"))
    assert need["ua_levels"] == [] and need["surface"] is True
    assert need["profile"] == ["kine", "parcel"]


def test_revision_moves_with_the_recipe_not_the_name():
    a, _, _ = up.validate(_good())
    b, _, _ = up.validate(_good(name="Renamed"))
    c, _, _ = up.validate(_good(levels="0:40:2"))
    assert up.revision(a) == up.revision(b)
    assert up.revision(a) != up.revision(c)


def test_command_args():
    rec, _, _ = up.validate(_good())
    assert up.command_args(rec) == ["user", "--user-product", "Lapse 850-500",
                                    "--user-rev", up.revision(rec)]


# ---------------------------------------------------------------------------
# Store (recipes.json, beside the presets)
# ---------------------------------------------------------------------------
def test_store_round_trip_keeps_presets(store):
    fb_recipes.upsert_preset("Morning", {"a": []})
    rec, warns = up.save_product(_good())
    assert warns == []
    assert up.get_product("Lapse 850-500")["formula"] == "t850 - t500"
    assert fb_recipes.get_preset("Morning") is not None
    assert [p["name"] for p in up.list_products()] == ["Lapse 850-500"]


def test_saving_an_invalid_product_stores_nothing(store):
    with pytest.raises(FormulaError):
        up.save_product(_good(formula="__import__('os')"))
    assert up.list_products() == []


def test_rename_replaces_the_old_entry(store):
    up.save_product(_good())
    up.save_product(_good(name="Lapse rate"), old_name="Lapse 850-500")
    assert [p["name"] for p in up.list_products()] == ["Lapse rate"]


def test_delete_product(store):
    up.save_product(_good())
    assert up.delete_product("Lapse 850-500") is True
    assert up.delete_product("Lapse 850-500") is False


def test_hand_edited_junk_products_are_dropped_not_fatal(store):
    import json
    import os
    with open(os.path.join(str(store), "recipes.json"), "w") as fh:
        json.dump({"products": [{"name": "ok", "formula": "t850"},
                                {"name": "", "formula": "t850"},
                                {"formula": "t850"}, "junk", 7]}, fh)
    assert [p["name"] for p in up.list_products()] == ["ok"]


def test_a_stored_malicious_formula_is_refused_when_drawn(store):
    """recipes.json is a file anyone can edit. A record with a dangerous
    formula loads (the store keeps text), but validate refuses it -- which
    is what forecast_maps.run_user asks before fetching anything."""
    fb_recipes.upsert_product({"name": "evil",
                               "formula": "__import__('os').system('x')"})
    rec = up.get_product("evil")
    _rec, errors, _ = up.validate(rec)
    assert errors


# ---------------------------------------------------------------------------
# The engine side (skipped where the chart stack is not installed)
# ---------------------------------------------------------------------------
def test_engine_keeps_user_out_of_all_and_regrids():
    pytest.importorskip("cartopy")
    fm = pytest.importorskip("forecast_maps")
    assert "user" not in fm.COMMANDS
    assert callable(fm.run_user)
    lon = np.arange(0.0, 5.0, 1.0)
    lat = np.arange(10.0, 14.0, 1.0)
    lo, la = np.meshgrid(lon, lat)
    f = lo + 10.0 * la
    tx, ty = np.meshgrid(np.arange(0.5, 4.0, 1.0), np.arange(10.5, 13.0, 1.0))
    out = fm._user_regrid(f, la, lo, tx, ty)
    assert np.allclose(out, tx + 10.0 * ty)
    assert fm._user_ticks(list(range(41)))[-1] == 40
    assert len(fm._user_ticks(list(range(41)))) <= 13

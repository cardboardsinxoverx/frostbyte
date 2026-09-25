"""Guards conftest.py's test/script classifier, and the other ways a suite can
stay green while testing less than it claims.

If this rule breaks, nothing turns red — the suite just quietly gets smaller,
which is the failure mode that let `pytest` at the repo root report nothing at
all for as long as it did. So the classifier is asserted directly, on the real
files, rather than trusted.
"""
import ast
import importlib
import os
import subprocess
import sys
import types

import pytest

import conftest
import fb_sources

HERE = os.path.dirname(os.path.abspath(__file__))

# The test modules named below live in the source folders now, not beside this
# file. Resolving by name rather than hardcoding a folder keeps the lists
# readable AND keeps a missing file loud: _find returns None and the case
# fails, instead of the skip-on-missing that would let the suite shrink in
# silence -- which is the exact failure this module exists to catch.
_SEARCH = [HERE] + [os.path.join(HERE, f) for f in fb_sources.FOLDERS] \
          + [os.path.join(HERE, "state_maps")]


def _find(name):
    """Absolute path of a test file, wherever in the tree it sits."""
    for d in _SEARCH:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None

# Real pytest modules that must keep being collected. test_tc_ace.py holds only
# unittest.TestCase classes with names that do not start with Test.
COLLECTED = ["test_city_diagnostics.py", "test_fb_cities.py", "test_fb_llm.py",
             "test_severe_verify.py", "test_version.py", "test_recipes.py",
             "test_jets.py", "test_tc_ace.py"]

# Standalone check scripts: they do their work at import and exit at module
# scope. Importing one aborts the whole session with INTERNALERROR, so they are
# never collected as modules -- they run as one subprocess item each instead.
IGNORED = ["test_surge.py", "test_tc_impacts.py", "test_cape.py",
           "test_shear.py"]

# Every check script that must run as an item, including the two that only exit
# under their __main__ guard.
CHECK_SCRIPTS = IGNORED + ["test_composites.py", "test_li.py",
                           "test_kinematics.py", "test_shortwave_axes.py",
                           os.path.join("state_maps", "test_city_cards.py")]


@pytest.mark.parametrize("name", COLLECTED)
def test_real_test_modules_are_collected(name):
    path = _find(name)
    assert path, f"{name} is not anywhere in the tree"
    assert conftest._collectable(path), \
        f"{name} would be skipped — the suite is silently shrinking"


@pytest.mark.parametrize("name", IGNORED)
def test_check_scripts_are_not_collected(name):
    path = _find(name)
    assert path, f"{name} is not anywhere in the tree"
    assert not conftest._collectable(path), \
        f"{name} exits at import — collecting it aborts the whole session"


def test_a_module_guard_does_not_count_as_a_module_level_exit(tmp_path):
    """`if __name__ == "__main__": sys.exit(...)` is the normal way to make a
    file both importable and runnable. It must not disqualify a test module."""
    path = tmp_path / "test_sample.py"
    path.write_text(
        "import sys\n"
        "def test_ok():\n"
        "    assert True\n"
        'if __name__ == "__main__":\n'
        "    sys.exit(0)\n", encoding="utf-8")
    assert conftest._collectable(str(path))


def test_an_exit_inside_a_function_body_does_not_disqualify(tmp_path):
    path = tmp_path / "test_sample.py"
    path.write_text(
        "import sys\n"
        "def bail():\n"
        "    sys.exit(1)\n"
        "def test_ok():\n"
        "    assert True\n", encoding="utf-8")
    assert conftest._collectable(str(path))


def test_an_exit_under_a_module_level_if_is_caught(tmp_path):
    """The shape the real check scripts use: a conditional exit at module
    scope, which runs on import."""
    path = tmp_path / "test_sample.py"
    path.write_text(
        "FAIL = False\n"
        "def test_ok():\n"
        "    assert True\n"
        "if True:\n"
        "    raise SystemExit(1 if FAIL else 0)\n", encoding="utf-8")
    assert not conftest._collectable(str(path))


def test_a_file_with_no_tests_is_not_collected(tmp_path):
    path = tmp_path / "test_sample.py"
    path.write_text("def helper():\n    return 1\n", encoding="utf-8")
    assert not conftest._collectable(str(path))


def test_a_syntax_error_does_not_raise(tmp_path):
    """A broken file should drop out of collection, not crash the run."""
    path = tmp_path / "test_sample.py"
    path.write_text("def test_(:\n", encoding="utf-8")
    assert conftest._collectable(str(path)) is False
    assert conftest._is_check_script(str(path)) is False


def test_a_testcase_class_under_any_name_is_collected(tmp_path):
    """pytest collects a unittest.TestCase subclass whatever it is called.
    Holding it to the Test* name rule dropped test_tc_ace.py's sixteen tests
    (ParseTests, GateTests, ...) from every run."""
    for base in ("unittest.TestCase", "TestCase"):
        path = tmp_path / "test_sample.py"
        path.write_text(
            "import unittest\n"
            "from unittest import TestCase\n"
            f"class ParseTests({base}):\n"
            "    def test_ok(self):\n"
            "        self.assertTrue(True)\n"
            'if __name__ == "__main__":\n'
            "    unittest.main()\n", encoding="utf-8")
        assert conftest._collectable(str(path)), base


def test_a_plain_class_not_named_test_is_still_not_a_test(tmp_path):
    path = tmp_path / "test_sample.py"
    path.write_text("class Helper(object):\n"
                    "    def test_like(self):\n"
                    "        pass\n", encoding="utf-8")
    assert not conftest._collectable(str(path))


# ---------------------------------------------------------------------------
# Check scripts run as items instead of never running at all
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", CHECK_SCRIPTS)
def test_check_scripts_run_as_items(name):
    path = _find(os.path.basename(name))
    assert path, f"{name} is not anywhere in the tree"
    assert conftest._is_check_script(path), \
        f"{name} exits with a status but would not run as a check-script item"


def test_a_main_guard_exit_makes_a_check_script(tmp_path):
    """test_shortwave_axes.py and state_maps/test_city_cards.py report only
    under their __main__ guard; that is still a pass/fail exit status."""
    path = tmp_path / "test_sample.py"
    path.write_text("import sys\n"
                    "def main():\n"
                    "    return 1\n"
                    'if __name__ == "__main__":\n'
                    "    sys.exit(main())\n", encoding="utf-8")
    assert not conftest._collectable(str(path))
    assert conftest._is_check_script(str(path))


def test_a_script_that_can_only_pass_is_left_out(tmp_path):
    """A smoke script that prints and exits 0 whatever happened (the CRTM one)
    would be a test that cannot fail, so it is neither collected nor run."""
    path = tmp_path / "test_sample.py"
    path.write_text("def test():\n"
                    "    print('FAILURE')\n"
                    'if __name__ == "__main__":\n'
                    "    test()\n", encoding="utf-8")
    assert not conftest._collectable(str(path))
    assert not conftest._is_check_script(str(path))
    crtm = os.path.join(HERE, "tools", "test_crtm_fix.py")
    if os.path.exists(crtm):
        assert not conftest._is_check_script(crtm)


def _child_pytest(tmp_path, *args):
    """A pytest session in a child interpreter with this conftest loaded as a
    plugin, over files in tmp_path -- so the scripts it runs are ours to make
    fail, and nothing in the repo is imported by name."""
    env = dict(os.environ)
    env["PYTHONPATH"] = HERE + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
         "-p", "conftest", "-o", "addopts=", "-q", *args],
        cwd=str(tmp_path), env=env, capture_output=True, text=True,
        timeout=300)


def test_a_check_script_named_on_the_command_line_runs_instead_of_aborting(
        tmp_path):
    """`pytest test_surge.py` used to import the script, hit its module-level
    SystemExit, and end the whole session in INTERNALERROR. Named or walked
    to, a check script is now one item judged by its exit status."""
    good = tmp_path / "test_good_script.py"
    good.write_text("print('  [PASS] fine')\nraise SystemExit(0)\n",
                    encoding="utf-8")
    bad = tmp_path / "test_bad_script.py"
    bad.write_text("print('  [FAIL] the dateline mean')\n"
                   "raise SystemExit(1)\n", encoding="utf-8")
    res = _child_pytest(tmp_path, bad.name, good.name)
    out = res.stdout + res.stderr
    assert "INTERNALERROR" not in out, out[-3000:]
    assert res.returncode == 1, out[-3000:]
    assert "1 failed, 1 passed" in out, out[-3000:]
    assert "[FAIL] the dateline mean" in out, \
        "a failing script's own output must reach the report"


# ---------------------------------------------------------------------------
# Live tests are opt-in
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("module,func", [
    ("test_fb_llm", "test_live"),                            # loads the model
    ("test_fbyt_e_failover", "test_live_forced_fallback"),   # downloads GRIB
])
def test_the_network_and_model_tests_are_marked_live(module, func):
    fn = getattr(importlib.import_module(module), func)
    assert "live" in {m.name for m in getattr(fn, "pytestmark", [])}, \
        f"{module}.{func} would run on every bare `pytest`"


class _FakeItem:
    def __init__(self, live):
        self._live = live
        self.added = []

    def get_closest_marker(self, name):
        return object() if (name == "live" and self._live) else None

    def add_marker(self, marker):
        self.added.append(marker)


def _modify(flag, items):
    config = types.SimpleNamespace(getoption=lambda name, default=None: flag)
    conftest.pytest_collection_modifyitems(config, items)


def test_a_live_test_is_skipped_unless_the_run_asks_for_it(monkeypatch):
    monkeypatch.delenv("FROSTBYTE_LIVE_TESTS", raising=False)
    live, plain = _FakeItem(True), _FakeItem(False)
    _modify(False, [live, plain])
    assert [m.name for m in live.added] == ["skip"]
    assert plain.added == []

    live = _FakeItem(True)
    _modify(True, [live])                                    # pytest --live
    assert live.added == []

    monkeypatch.setenv("FROSTBYTE_LIVE_TESTS", "1")
    live = _FakeItem(True)
    _modify(False, [live])
    assert live.added == []

    monkeypatch.setenv("FROSTBYTE_LIVE_TESTS", "0")
    live = _FakeItem(True)
    _modify(False, [live])
    assert [m.name for m in live.added] == ["skip"]


# ---------------------------------------------------------------------------
# The suite never runs on the real cache
# ---------------------------------------------------------------------------
def test_the_suite_gets_a_throwaway_cache_unless_one_is_named(tmp_path):
    """GUI tests build web views on <cache>/webstore. On the real cache they
    fight the desk app for the LevelDB lock and lose persisted state in
    silence, so conftest hands the session its own cache -- and removes it
    when the session ends."""
    code = ("import conftest, fb_paths, os\n"
            "print('CACHE=' + fb_paths.CACHE_DIR)\n"
            "print('DEFAULT=' + os.path.join(fb_paths.DATA_ROOT, 'cache'))\n")
    env = {k: v for k, v in os.environ.items() if k != "FROSTBYTE_CACHE"}
    env["FROSTBYTE_OUTPUT"] = str(tmp_path / "output")
    env["FROSTBYTE_DATA"] = str(tmp_path / "data")

    def run(env):
        res = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env,
                             capture_output=True, text=True, timeout=300)
        assert res.returncode == 0, res.stderr[-3000:]
        got = dict(line.split("=", 1) for line in res.stdout.splitlines()
                   if line.startswith(("CACHE=", "DEFAULT=")))
        return got["CACHE"], got["DEFAULT"]

    cache, default = run(env)
    assert os.path.realpath(cache) != os.path.realpath(default)
    assert not os.path.exists(cache), "the throwaway cache outlived the session"

    named = tmp_path / "named_cache"
    env["FROSTBYTE_CACHE"] = str(named)
    cache, _default = run(env)
    assert cache == str(named), "an explicitly named cache must still win"


# ---------------------------------------------------------------------------
# A collected module's checks can fail it
# ---------------------------------------------------------------------------
def _recording_check_modules():
    """Collected modules whose check() records into _RESULTS for a script-mode
    tally. Discovered, so the next module written in that style is held to the
    same rule the day it lands."""
    found = []
    for d in _SEARCH:
        for name in sorted(os.listdir(d)):
            path = os.path.join(d, name)
            if not (name.startswith("test_") and name.endswith(".py")):
                continue
            if not conftest._collectable(path):
                continue
            tree = ast.parse(open(path, encoding="utf-8").read())
            for node in tree.body:
                if (isinstance(node, ast.FunctionDef) and node.name == "check"
                        and "_RESULTS" in ast.unparse(node)):
                    found.append(name[:-3])
    return sorted(set(found))


RECORDING = _recording_check_modules()


def test_there_are_recording_check_modules_to_hold():
    """If discovery stops finding them, every case below passes on nothing."""
    assert len(RECORDING) >= 9, RECORDING


@pytest.mark.parametrize("module", RECORDING)
def test_a_failed_check_fails_the_test(module, monkeypatch):
    """check() used to append to _RESULTS and print [FAIL]; only main() ever
    turned that into an exit code. Under pytest nothing did, so these modules
    could not fail -- test_fb_cities hid sixteen failed checks behind green
    runs for six weeks. A failed check must raise under pytest, and must still
    only record when main() runs the file as a script."""
    mod = importlib.import_module(module)
    before = len(mod._RESULTS)
    try:
        mod.check("a passing probe", True)
        with pytest.raises(AssertionError, match="a failing probe"):
            mod.check("a failing probe", False, "raised on purpose")
        monkeypatch.setattr(mod, "_SCRIPT", True, raising=False)
        mod.check("a failing probe in script mode", False)   # records only
        assert mod._RESULTS[-1] is False
    finally:
        del mod._RESULTS[before:]

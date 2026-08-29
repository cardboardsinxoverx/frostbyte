"""Guards conftest.py's test/script classifier.

If this rule breaks, nothing turns red — the suite just quietly gets smaller,
which is the failure mode that let `pytest` at the repo root report nothing at
all for as long as it did. So the classifier is asserted directly, on the real
files, rather than trusted.
"""
import os

import pytest

import conftest

HERE = os.path.dirname(os.path.abspath(__file__))

# Real pytest modules that must keep being collected.
COLLECTED = ["test_city_diagnostics.py", "test_fb_cities.py", "test_fb_llm.py",
             "test_severe_verify.py", "test_version.py", "test_recipes.py",
             "test_jets.py"]

# Standalone check scripts: they do their work at import and exit at module
# scope. Collecting one aborts the whole session with INTERNALERROR.
IGNORED = ["test_surge.py", "test_tc_impacts.py", "test_cape.py",
           "test_shear.py"]


@pytest.mark.parametrize("name", COLLECTED)
def test_real_test_modules_are_collected(name):
    path = os.path.join(HERE, name)
    if not os.path.exists(path):
        pytest.skip(f"{name} is not in this checkout")
    assert conftest._collectable(path), \
        f"{name} would be skipped — the suite is silently shrinking"


@pytest.mark.parametrize("name", IGNORED)
def test_check_scripts_are_not_collected(name):
    path = os.path.join(HERE, name)
    if not os.path.exists(path):
        pytest.skip(f"{name} is not in this checkout")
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

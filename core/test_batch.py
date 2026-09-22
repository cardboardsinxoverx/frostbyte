"""Tests for the headless batch runner.

The exit code is the whole interface as far as cron and Task Scheduler are
concerned, and the "one bad step must not cancel the morning" rule is the
behavior a scheduled brief lives or dies by. Both are pinned here.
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
import os
import sys

import pytest

import fb_batch
import fb_recipes


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_recipes, "config_dir", lambda: str(tmp_path))
    # Never let a test post a desktop notification or wander out of tmp.
    monkeypatch.setattr(fb_batch, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(fb_batch, "_enter_app_dir", lambda: None)
    return tmp_path


def _ok_step(title="ok"):
    return {"title": title, "command": [sys.executable, "-c", "print('hi')"]}


def _bad_step(title="bad"):
    return {"title": title, "command": [sys.executable, "-c", "raise SystemExit(3)"]}


def test_a_clean_batch_exits_zero(store):
    fb_recipes.upsert_batch("Good", [_ok_step(), _ok_step("second")])
    assert fb_batch.run_batch("Good") == 0


def test_a_failing_step_exits_one(store):
    fb_recipes.upsert_batch("Mixed", [_ok_step(), _bad_step()])
    assert fb_batch.run_batch("Mixed") == 1


def test_an_unknown_batch_exits_two(store):
    assert fb_batch.run_batch("Nope") == 2


def test_an_empty_batch_exits_two(store):
    fb_recipes.upsert_batch("Empty", [])
    assert fb_batch.run_batch("Empty") == 2


def test_a_failed_step_does_not_cancel_the_rest(store, tmp_path):
    """The point of the rule: eleven of twelve maps beats the four that came
    before the failure."""
    marker = tmp_path / "ran.txt"
    after = {"title": "after",
             "command": [sys.executable, "-c",
                         f"open({str(marker)!r}, 'w').write('yes')"]}
    fb_recipes.upsert_batch("Resilient", [_bad_step(), after])
    assert fb_batch.run_batch("Resilient") == 1
    assert marker.exists(), "the step after a failure never ran"


def test_dry_run_runs_nothing(store, tmp_path):
    marker = tmp_path / "should_not_exist.txt"
    step = {"title": "writes",
            "command": [sys.executable, "-c",
                        f"open({str(marker)!r}, 'w').write('x')"]}
    fb_recipes.upsert_batch("Dry", [step])
    assert fb_batch.run_batch("Dry", dry_run=True) == 0
    assert not marker.exists()


def test_a_stale_interpreter_path_is_repointed(store, tmp_path):
    """Recorded commands start with whatever interpreter the GUI ran under.
    That path is wrong after a reinstall, and always wrong from cron in the
    installed layout, so the runner substitutes the live one."""
    marker = tmp_path / "ran.txt"
    step = {"title": "stale python",
            "command": ["/nonexistent/bin/python3", "-c",
                        f"open({str(marker)!r}, 'w').write('x')"]}
    fb_recipes.upsert_batch("Stale", [step])
    assert fb_batch.run_batch("Stale") == 0
    assert marker.exists()


def test_a_non_python_command_is_left_alone(store):
    """Only an argv[0] that looks like an interpreter gets rewritten — a step
    that runs some other executable must be replayed verbatim."""
    step = {"title": "not python", "command": ["/nonexistent/bin/whatever", "-x"]}
    fb_recipes.upsert_batch("Other", [step])
    assert fb_batch.run_batch("Other") == 1     # fails to start, reported


@pytest.mark.parametrize("path,expected", [
    ("/usr/bin/python3", True),
    ("/opt/frostbyte/env/bin/python", True),
    (r"C:\FrostByte\env\python.exe", True),
    ("/usr/bin/ffmpeg", False),
    ("/usr/local/bin/pythonic-tool", True),   # conservative: rewrite, not skip
])
def test_looks_like_python(path, expected):
    assert fb_batch._looks_like_python(path) is expected


def test_list_reports_nothing_saved(store, capsys):
    assert fb_batch.list_batches() == 2
    assert "No batches saved yet" in capsys.readouterr().out


def test_list_shows_steps_and_schedule(store, capsys):
    fb_recipes.upsert_batch("Brief", [_ok_step("metar")], {"hour": 6, "minute": 0})
    assert fb_batch.list_batches() == 0
    out = capsys.readouterr().out
    assert "Brief" in out and "daily at 06:00" in out and "metar" in out


def test_a_failed_step_logs_its_traceback(store, caplog):
    """Tracebacks go to stderr. The log kept only stdout, so a 0600 failure
    read 'failed (exit 1)' with nothing saying why."""
    caplog.set_level(logging.DEBUG, logger="fb_batch")
    step = {"title": "boom",
            "command": [sys.executable, "-c",
                        "print('fetching...'); raise RuntimeError('the real reason')"]}
    fb_recipes.upsert_batch("Boom", [step])
    assert fb_batch.run_batch("Boom") == 1
    errors = "\n".join(r.getMessage() for r in caplog.records
                       if r.levelno >= logging.ERROR)
    assert "RuntimeError: the real reason" in errors


def test_a_clean_step_that_lost_a_layer_says_so(store, caplog):
    """fb_softfail's census is the only place a scheduled run admits a chart
    is missing a layer, and it is written to stderr by a run that exits 0."""
    caplog.set_level(logging.INFO, logger="fb_batch")
    step = {"title": "jet",
            "command": [sys.executable, "-c",
                        "import sys; print('saved');"
                        "print('\u26a0\ufe0f  us_300jet: 1 layer lost (jet max hatching)',"
                        " file=sys.stderr)"]}
    fb_recipes.upsert_batch("Jet", [step])
    assert fb_batch.run_batch("Jet") == 0
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("us_300jet: 1 layer lost (jet max hatching)" in w for w in warnings)


def test_a_step_runs_under_the_render_ceilings(store, caplog, monkeypatch):
    """The GUI pins BLAS pools and drops renders to background priority; a
    cron batch of the same products used to get neither."""
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    caplog.set_level(logging.DEBUG, logger="fb_batch")
    code = ("import os, time; time.sleep(0.5);"
            "print('OMP=' + str(os.environ.get('OMP_NUM_THREADS')));"
            "print('NICE=' + (str(os.getpriority(os.PRIO_PROCESS, 0))"
            " if hasattr(os, 'getpriority') else 'n/a'))")
    fb_recipes.upsert_batch("Pinned", [{"title": "env",
                                         "command": [sys.executable, "-c", code]}])
    assert fb_batch.run_batch("Pinned") == 0
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "OMP=1" in text
    if hasattr(os, "getpriority"):
        import fb_limits
        assert f"NICE={fb_limits.LANE_NICE}" in text


@pytest.mark.skipif(os.name != "posix", reason="POSIX process check")
def test_a_timed_out_step_takes_its_workers_with_it(store, tmp_path, monkeypatch):
    """subprocess.run's timeout kills the direct child only; a --jobs pool's
    workers were orphaned and kept rendering."""
    import time
    monkeypatch.setattr(fb_batch, "STEP_TIMEOUT", 3)
    pidfile = tmp_path / "worker.pid"
    code = ("import subprocess, sys, time;"
            "w = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
            " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL);"
            f"open({str(pidfile)!r}, 'w').write(str(w.pid));"
            "time.sleep(60)")
    fb_recipes.upsert_batch("Runaway", [{"title": "runaway",
                                          "command": [sys.executable, "-c", code]}])
    assert fb_batch.run_batch("Runaway") == 1
    pid = int(pidfile.read_text())
    try:
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            if _zombie(pid):
                break
            time.sleep(0.1)
        else:
            raise AssertionError("the step's worker outlived the timeout")
    finally:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _zombie(pid):
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True


def test_the_log_lands_in_the_config_dir(store):
    assert fb_batch._log_path() == os.path.join(str(store), "batch.log")

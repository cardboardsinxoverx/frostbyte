"""A run that worked and had nothing to make is not a failure.

THE CONTRACT. A product that can legitimately produce nothing -- tc_recon on a
storm no aircraft has flown, which is most East Pacific storms and every invest
-- exits non-zero, because the exit code is what the tropical auto-build's
ledger reads (fb_trop_auto.EXIT_NOTHING: book the row's own refresh window, not
the 45-minute fail leash). The Tropical tab was taught that and says "nothing to
make".

Everything ELSE that runs a product reads exit codes the way it always has, so
the same run still came back as a failure: a hand-clicked Aircraft Recon put up
"The job failed." over a log explaining in plain English that nothing was wrong,
and a scheduled batch step wrote "failed (exit 10)" with a twenty-five line tail
into batch.log every morning a basin was quiet.

So the product says so on a line of its own, NOTHING_TO_MAKE, and the two
readers -- the GUI's ScriptRunner and fb_batch -- answer for it. The line, not
the number: the code alone says nothing about which script, and 10 is only
"nothing to make" by tc_recon's say-so.

These checks pin all three sides, and that the writer's line is one the readers
actually match.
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
import sys
import types

import pytest

from PyQt6.QtWidgets import QApplication

import fb_batch
import fb_recipes
import frostbyte_gui
import tc_recon

# See test_job_cancel: a QApplication with a real argv name, made once.
app = QApplication.instance() or QApplication(["frostbyte-tests"])

MARKER = "NOTHING_TO_MAKE"


# ---------------------------------------------------------------------------
# The writer
# ---------------------------------------------------------------------------
def _plot_args(**kw):
    args = dict(date=None, year=None, days=2, basin="atl", no_vdm=True,
                storm=None, mission=None)
    args.update(kw)
    return types.SimpleNamespace(**args)


@pytest.fixture(autouse=True)
def _no_archive(monkeypatch):
    """No network, and nothing flown: the scan reads its listings and finds no
    missions in them."""
    monkeypatch.setattr(tc_recon, "collect_missions",
                        lambda *a, **k: [])
    monkeypatch.setattr(tc_recon, "_UNREAD", {"listings": set(), "files": 0})


def test_a_storm_nobody_flew_says_it_has_nothing_to_make(capsys):
    code = tc_recon.cmd_plot(_plot_args())
    out = capsys.readouterr().out
    assert code == tc_recon.EXIT_NO_FLIGHTS
    assert f"{MARKER} {tc_recon.NOTHING_SAID}" in out
    # ...and still says it in words, for whoever reads the log itself.
    assert "No aircraft has flown" in out


def test_an_archive_it_could_not_read_is_still_a_failure(capsys, monkeypatch):
    """The distinction the exit code alone cannot carry: 'nothing flew' is a
    finished scan, 'could not look' is a failure, and both found no missions."""
    monkeypatch.setattr(tc_recon, "_UNREAD",
                        {"listings": {("hdob", "2026")}, "files": 3})
    code = tc_recon.cmd_plot(_plot_args())
    out = capsys.readouterr().out
    assert code == 1
    assert MARKER not in out
    assert "could not be read" in out


def test_the_recon_row_and_the_line_say_the_same_thing():
    """The Tropical tab's wording and the line's are one string apart, so a
    reader never hears two different reasons for one outcome."""
    import fb_trop_auto
    assert fb_trop_auto.NOTHING_SAID["recon"] == tc_recon.NOTHING_SAID
    assert fb_trop_auto.outcome("recon:AL012026", tc_recon.EXIT_NO_FLIGHTS) \
        == "nothing"


def test_the_shear_rows_and_their_lines_say_the_same_thing():
    """The invest shear trend and forecast (2026-09-28): same contract, same
    code, one string for each reason."""
    import fb_trop_auto
    import tc_diagnostics
    import tc_shear_fcst
    assert fb_trop_auto.NOTHING_SAID["diag"] == tc_diagnostics.NOTHING_SAID
    assert (fb_trop_auto.NOTHING_SAID["shearfcst"]
            == tc_shear_fcst.NOTHING_SAID)
    assert tc_diagnostics.EXIT_NOTHING == fb_trop_auto.EXIT_NOTHING
    for key in ("diag:WP932026", "shearfcst:WP932026"):
        assert fb_trop_auto.outcome(key, fb_trop_auto.EXIT_NOTHING) \
            == "nothing"


# ---------------------------------------------------------------------------
# The readers
# ---------------------------------------------------------------------------
def _script(body):
    return [sys.executable, "-c", body]


def _run(command, **kw):
    """ScriptRunner over `command`, run on THIS thread so its signals arrive
    without an event loop, with everything it said collected."""
    runner = frostbyte_gui.ScriptRunner(command, output_image_name="nothing.png",
                                        **kw)
    said = {"status": [], "log": [], "bar": [], "done": [], "error": [],
            "preview": []}
    runner.sig_status.connect(said["status"].append)
    runner.sig_log.connect(said["log"].append)
    runner.sig_progress.connect(said["bar"].append)
    runner.sig_done.connect(said["done"].append)
    runner.sig_error_box.connect(said["error"].append)
    runner.sig_preview_batch.connect(said["preview"].append)
    runner._execute()
    said["text"] = "".join(said["log"])
    return said


NOTHING_SCRIPT = _script(
    "print('nothing flew in that window, so there is nothing to plot');"
    f"print('{MARKER} no aircraft has flown it');"
    "raise SystemExit(10)")


def test_a_job_card_hears_nothing_to_make_not_a_failure():
    said = _run(NOTHING_SCRIPT)
    assert said["done"] == [True]
    assert not said["error"], "an error box went up over a run that was fine"
    assert any("Nothing to make" in s for s in said["status"]), said["status"]
    assert not any("Failed" in s for s in said["status"]), said["status"]
    assert "no aircraft has flown it" in said["text"]
    assert said["bar"][-1] == 1.0            # a finished run, not a dead one


def test_the_marker_line_itself_stays_out_of_the_log():
    """The script has already said it in its own words; the marker is for the
    pane. (It appears once in the command the log opens with, which is the
    command -- not the run's output.)"""
    said = _run(NOTHING_SCRIPT)
    echoed = [ln for ln in said["text"].splitlines()
              if ln.strip().startswith(MARKER)]
    assert not echoed, echoed
    assert "nothing flew in that window" in said["text"]


def test_no_preview_is_hunted_for_a_run_that_made_nothing():
    """The other half of the noise: 'Preview failed: nothing.png not found'
    under a run that was never going to write one."""
    said = _run(NOTHING_SCRIPT)
    assert not said["preview"]
    assert "Preview failed" not in said["text"]


def test_a_real_failure_is_still_a_failure():
    said = _run(_script("print('boom'); raise SystemExit(3)"))
    assert said["done"] == [False]
    assert said["error"], "a failed job put up no error box"
    assert any("Failed" in s for s in said["status"]), said["status"]


def test_a_clean_run_is_untouched():
    said = _run(_script("print('made it')"))
    assert said["done"] == [True]
    assert not said["error"]
    assert any("Completed successfully" in s for s in said["status"])


# ---------------------------------------------------------------------------
# ...and the scheduled batch
# ---------------------------------------------------------------------------
@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_recipes, "config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_batch, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(fb_batch, "_enter_app_dir", lambda: None)
    return tmp_path


def test_a_batch_step_with_nothing_to_make_is_a_finished_step(store, caplog):
    fb_recipes.upsert_batch("Quiet", [{"title": "Aircraft recon",
                                       "command": NOTHING_SCRIPT}])
    with caplog.at_level("INFO", logger="fb_batch"):
        assert fb_batch.run_batch("Quiet") == 0
    assert "nothing to make" in caplog.text
    assert "failed" not in caplog.text.lower()


def test_a_batch_step_that_really_failed_still_fails(store, caplog):
    fb_recipes.upsert_batch("Broken", [{"title": "Aircraft recon",
                                        "command": _script("raise SystemExit(10)")}])
    with caplog.at_level("INFO", logger="fb_batch"):
        assert fb_batch.run_batch("Broken") == 1
    assert "failed (exit 10)" in caplog.text


# ---------------------------------------------------------------------------
# One line, three places
# ---------------------------------------------------------------------------
def test_the_writers_line_is_the_line_both_readers_match():
    line = f"{MARKER} {tc_recon.NOTHING_SAID}"
    gui = frostbyte_gui.ScriptRunner(["x"])._nothing_re.match(line)
    batch = fb_batch._NOTHING_RE.match(line)
    assert gui and gui.group(1).strip() == tc_recon.NOTHING_SAID
    assert batch and batch.group(1).strip() == tc_recon.NOTHING_SAID
    # A bare marker still reads as an outcome, not as a blank one.
    for rx in (frostbyte_gui.ScriptRunner(["x"])._nothing_re, fb_batch._NOTHING_RE):
        assert rx.match(MARKER)
    # ...and a line that merely mentions it is not one.
    for rx in (frostbyte_gui.ScriptRunner(["x"])._nothing_re, fb_batch._NOTHING_RE):
        assert not rx.match(f"see {MARKER} in tc_recon")
        assert not rx.match(f"{MARKER}_LATER something else")

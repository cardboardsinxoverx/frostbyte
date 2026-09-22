"""The error journal (fb_errlog) and what it puts in a diagnostics bundle.

Evan, 2026-09-20: "I'll need these errors to be able to be wrapped up and sent
via the Export Diagnostics button in Settings. That really goes for any error
or problem in the app too." These are the rules that makes that true — what
gets in, what must never get in, and what survives a restart.

Every test points fb_recipes at a tmp config dir, so a run here never touches
the journal of the app on this desk.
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
import json
import logging
import os
import threading
import zipfile

import pytest


@pytest.fixture
def journal(tmp_path, monkeypatch):
    """fb_errlog with a config directory of its own, freshly imported so the
    install-once flags start empty."""
    import fb_recipes
    monkeypatch.setattr(fb_recipes, "config_dir", lambda: str(tmp_path))
    import fb_errlog
    importlib.reload(fb_errlog)
    monkeypatch.setattr(fb_errlog.fb_recipes, "config_dir", lambda: str(tmp_path))
    yield fb_errlog


def _levels(entries):
    return [e["lvl"] for e in entries]


def test_a_recorded_error_survives_the_process_that_made_it(journal):
    """The whole point: the journal is a FILE. A job card that was closed, a
    lane that failed overnight and the session before this one are all still
    in the bundle someone exports tomorrow."""
    journal.record("job: Surface Forecast", "the job failed",
                   detail="Traceback...\n  KeyError: 'mslp'")
    assert os.path.exists(journal.path())

    # Read back by a fresh copy of the module, which is what the next launch
    # of the app is.
    again = importlib.reload(journal)
    again.fb_recipes.config_dir = journal.fb_recipes.config_dir
    rows = again.entries()
    assert len(rows) == 1
    assert rows[0]["where"] == "job: Surface Forecast"
    assert "KeyError" in rows[0]["detail"]


def test_every_logged_warning_and_worse_is_journalled(journal):
    """The rotas, the lanes and the workers narrate their failures through
    `logging` already — which is why this hook is most of the coverage and
    needs no call at the site."""
    journal.install_logging()
    try:
        logging.warning("fan rota: a piece came back with no chart")
        logging.error("globe: the feed is unreachable")
        logging.info("this is narration, not a problem")
        rows = journal.entries()
        assert _levels(rows) == ["WARNING", "ERROR"]
        assert "no chart" in rows[0]["msg"]
        # and it says where, so a report points at a line of code
        assert rows[0]["where"].startswith("test_errlog.py:")
    finally:
        root = logging.getLogger()
        for h in list(root.handlers):
            root.removeHandler(h)


def test_the_terminal_keeps_saying_what_it_always_said(journal):
    """Nothing in this app calls basicConfig, so WARNING+ reached the terminal
    through `logging.lastResort` — which is switched OFF the moment any
    handler is added. Installing the journal without putting a stream handler
    back would have silenced the terminal the day it arrived."""
    journal.install_logging()
    try:
        root = logging.getLogger()
        streams = [h for h in root.handlers
                   if isinstance(h, logging.StreamHandler)]
        assert streams, "the terminal lost its handler"
        assert streams[-1].formatter.format(
            logging.LogRecord("r", logging.WARNING, __file__, 1,
                              "bare message", None, None)) == "bare message"
    finally:
        root = logging.getLogger()
        for h in list(root.handlers):
            root.removeHandler(h)


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_an_exception_on_any_thread_lands_with_its_traceback(journal):
    """A worker thread's traceback goes to stderr and nowhere else by
    default. For a background lane that is nowhere at all."""
    journal.install_threading_hook()
    t = threading.Thread(target=lambda: 1 / 0, name="fan-lane")
    t.start()
    t.join()
    rows = journal.entries()
    assert rows and rows[-1]["lvl"] == "CRASH"
    assert "fan-lane" in rows[-1]["where"]
    assert "ZeroDivisionError" in rows[-1]["msg"]
    assert "ZeroDivisionError" in rows[-1]["detail"]


def test_a_credential_never_reaches_the_file(journal):
    """An error message is prose and can carry anything — including the URL
    that failed with the key still in its query string. Scrubbed on the way
    IN, because the file on disk is the thing someone mails."""
    journal.record("fetch", "GET https://api.x/v1?api_key=abcd1234efgh&z=1 -> 401")
    journal.record("ai", "anthropic rejected sk-ant-api03-ABCDEF123456")
    journal.record("eumetsat", 'sending {"eumetsat_secret": "s3cr3tvalue"}')
    journal.record("http", "Authorization: Bearer eyJhbGciOi.AAAA.BBBB")
    blob = open(journal.path(), encoding="utf-8").read()
    for secret in ("abcd1234efgh", "sk-ant-api03-ABCDEF123456", "s3cr3tvalue",
                   "eyJhbGciOi.AAAA.BBBB"):
        assert secret not in blob, secret
    assert blob.count("<redacted>") >= 4
    # ...and the shape is kept, so "my key doesn't work" is still diagnosable
    assert "api_key=<redacted>" in blob and "401" in blob


def test_one_complaint_repeated_is_one_line_and_a_count(journal):
    """A loop that logs per frame must not fill the disk or bury the one
    failure that matters underneath itself."""
    for _ in range(200):
        journal.record("cache", "the same complaint")
    journal.record("cache", "something else")
    rows = journal.entries()
    assert len(rows) == 2
    assert rows[1]["after_repeats"] == 199


def test_the_journal_keeps_the_newest_when_it_fills(journal, monkeypatch):
    """Trimmed to the TAIL: an old error explains less than a recent one, and
    a journal that stops accepting lines misses the failure being reported."""
    monkeypatch.setattr(journal, "MAX_BYTES", 2000)
    monkeypatch.setattr(journal, "KEEP_LINES", 10)
    for i in range(300):
        journal.record("lane", f"failure number {i}")
    rows = journal.entries()
    assert len(rows) < 20, "the journal grew instead of being trimmed"
    assert rows[-1]["msg"].endswith("299")
    assert any("trimmed" in r["msg"] for r in rows)


def test_the_journal_never_raises_on_anything(journal, monkeypatch):
    """record() is called from exception handlers, from a logging handler and
    from Qt's message handler. A journal that can throw is a crash inside the
    crash."""
    class _Bad:
        def __str__(self):
            raise RuntimeError("no")
    journal.record(_Bad(), _Bad())                 # must not raise
    monkeypatch.setattr(journal, "path", lambda: "/proc/nope/errors.jsonl")
    journal.record("lane", "the disk is not there")


def test_the_bundle_carries_the_journal(journal, tmp_path, monkeypatch):
    """Export Diagnostics is the delivery, and the journal is what it is for.
    Both shapes go in: the readable one, and the raw one for sorting."""
    import fb_diag
    importlib.reload(fb_diag)
    monkeypatch.setattr(fb_diag.fb_recipes, "config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_diag, "fb_errlog", journal)

    journal.record("fan: Updraft Helicity Paintball",
                   "paints every member's own footprint — set the model to "
                   "RRFS Ensemble", level="REFUSED")
    journal.record("dialog", "Script not found: forecast_maps.py")

    dest = str(tmp_path / "bundle.zip")
    fb_diag.write_bundle(dest, job_logs=[("Surface Forecast", "line1")])
    with zipfile.ZipFile(dest) as zf:
        names = zf.namelist()
        assert "errors.log" in names and "errors.jsonl" in names
        text = zf.read("errors.log").decode()
        assert "RRFS Ensemble" in text and "REFUSED" in text
        # the raw half is still one JSON object per line
        raw = zf.read("errors.jsonl").decode().strip().splitlines()
        assert len(raw) == 2 and json.loads(raw[0])["lvl"] == "REFUSED"
        # ...and the report says how bad it is without being read in full
        report = zf.read("report.txt").decode()
        assert "What has gone wrong" in report and "REFUSED" in report


def test_an_empty_journal_says_so_rather_than_breaking_the_bundle(journal,
                                                                 tmp_path,
                                                                 monkeypatch):
    """A first-week user with nothing wrong still gets a bundle."""
    import fb_diag
    importlib.reload(fb_diag)
    monkeypatch.setattr(fb_diag.fb_recipes, "config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_diag, "fb_errlog", journal)
    dest = str(tmp_path / "empty.zip")
    fb_diag.write_bundle(dest)
    with zipfile.ZipFile(dest) as zf:
        assert "No errors" in zf.read("errors.log").decode()
        assert "none recorded" in zf.read("report.txt").decode()


def test_installing_twice_does_not_double_every_line(journal):
    """The app installs at startup; a test or a second entry point may call
    it again."""
    journal.install_logging()
    journal.install_logging()
    try:
        logging.error("once")
        assert len(journal.entries()) == 1
    finally:
        root = logging.getLogger()
        for h in list(root.handlers):
            root.removeHandler(h)


def test_each_launch_is_marked_in_the_journal(journal):
    """The journal outlives the process, so a bundle spans several launches.
    Without a line between them a warning from last week's build reads as if
    it came from the one being reported."""
    journal.install()
    try:
        rows = journal.entries()
        assert rows and rows[0]["lvl"] == "NOTE"
        assert "session started" in rows[0]["msg"]
        assert "python" in rows[0]["msg"]
        # ...and a second install() in the same process is not a second launch
        journal.install()
        assert len(journal.entries()) == 1
    finally:
        root = logging.getLogger()
        for h in list(root.handlers):
            root.removeHandler(h)


def test_a_callback_into_a_deleted_window_at_close_is_not_a_crash(journal):
    """Closing the window deletes its children; a lane QProcess's destructor
    emits finished, and the handler reaches into the half-destroyed window.
    That RuntimeError is teardown. It is still journaled, as a WARNING, so an
    exported bundle does not report every clean close as a CRASH. Any other
    RuntimeError, or the same one outside teardown, is left to the caller."""
    gone = RuntimeError("wrapped C/C++ object of type WeatherLauncherApp "
                        "has been deleted")
    assert journal.is_teardown_race(RuntimeError, gone)
    assert not journal.is_teardown_race(RuntimeError, RuntimeError("boom"))
    assert not journal.is_teardown_race(KeyError, KeyError("has been deleted"))
    journal.note_exception(RuntimeError, gone, None, where="teardown",
                           level="WARNING")
    journal.note_exception(KeyError, KeyError("mslp"), None, where="slot")
    assert _levels(journal.entries()) == ["WARNING", "CRASH"]

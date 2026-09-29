"""fb_lastrun: the next launch learns how the last one ended.

The case that started it: a Surface Pro showed the loading screen and then the
app was gone, with nothing to say why. These run the real sequence in child
processes -- fb_watchdog.install_early(), boot stages, then a death of each
kind -- and read what the launch after it reports.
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
import glob
import json
import os
import subprocess
import sys
import time
import zipfile

import pytest

import fb_lastrun

HERE = _fb_sources.ROOT

# One launch of the app, as far as the log and the record can tell:
# install_early() exactly as frostbyte_gui runs it, two boot stages, and then
# the ending under test.
_LAUNCH = r"""
import os, sys
sys.path.insert(0, {root!r})
import fb_sources; fb_sources.install()
import fb_watchdog
fb_watchdog.install_early()
import fb_lastrun as L
L.stage("startup", "Starting")
L.stage("globes", "Loading the globes…")
print("api_key=SHOULDNOTSHIP this line is in the log", file=sys.stderr, flush=True)
how = {how!r}
if how == "segfault":
    import ctypes
    ctypes.string_at(0)
elif how == "raise":
    raise RuntimeError("boom while the loading screen was up")
elif how == "up_then_die":
    L.up()
    os._exit(9)
elif how == "closed":
    L.up()
    L.closed()
elif how == "cancelled":
    L.closed("cancelled")
    sys.exit(0)
elif how == "report":
    # stdout is the log now; the answer goes in a file of its own.
    import json
    with open(os.path.join(os.environ["FROSTBYTE_CONFIG_DIR"],
                           "pending.json"), "w") as fh:
        json.dump(L.pending(), fh)
    L.up()
    L.closed()
"""


def _env(cfg, **extra):
    env = dict(os.environ, FROSTBYTE_CONFIG_DIR=str(cfg))
    for k in ("QT_QPA_PLATFORM", "QT_FORCE_STDERR_LOGGING"):
        env.pop(k, None)
    env.update(extra)
    return env


def _launch(cfg, how, **extra):
    # A new session: no controlling terminal, so the log captures stdio the
    # way it does under pythonw or a relaunch.
    proc = subprocess.run(
        [sys.executable, "-c", _LAUNCH.format(root=HERE, how=how)],
        env=_env(cfg, **extra), capture_output=True, text=True, timeout=120,
        start_new_session=True)
    proc.args_cfg = str(cfg)
    return proc


def _reports(cfg):
    return sorted(glob.glob(os.path.join(str(cfg), "crash-reports", "*.txt")))


def _journal(cfg):
    path = os.path.join(str(cfg), "errors.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _pending(proc):
    """What the launch `proc` was found L.pending() to hold."""
    cfg = proc.args_cfg
    path = os.path.join(cfg, "pending.json")
    assert os.path.exists(path), (proc.returncode, proc.stderr[-2000:])
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    os.remove(path)
    return data


# --- the endings ------------------------------------------------------------
def test_a_native_crash_on_the_loading_screen_is_reported_next_launch(tmp_path):
    """The Surface case: no exit of any kind, and the only words about it are
    faulthandler's, in the log the next launch is about to rotate away."""
    first = _launch(tmp_path, "segfault")
    assert first.returncode != 0
    nxt = _launch(tmp_path, "report")
    info = _pending(nxt)
    assert info["kind"] == "boot"
    assert info["stage_text"] == "Loading the globes…"
    [report] = _reports(tmp_path)
    assert report.endswith("-startup.txt") and info["report"] == report
    text = open(report, encoding="utf-8").read()
    assert "did not finish starting" in text
    assert "Loading the globes… [globes]" in text
    assert "Segmentation fault" in text            # faulthandler, from the log
    assert "[boot]" in text                        # the stage lines, with memory
    assert "processor" in text and "memory" in text
    assert "SHOULDNOTSHIP" not in text             # scrubbed like the journal
    crash = [e for e in _journal(tmp_path) if e["where"] == "startup"]
    assert crash and crash[-1]["lvl"] == "CRASH"
    assert "closed while it was starting" in crash[-1]["msg"]
    assert "Segmentation fault" in crash[-1]["detail"]


def test_an_uncaught_error_during_boot_says_python_exited(tmp_path):
    _launch(tmp_path, "raise")
    info = _pending(_launch(tmp_path, "report"))
    assert info["kind"] == "boot"
    text = open(info["report"], encoding="utf-8").read()
    assert "Python exited while the app was still starting" in text
    assert "RuntimeError: boom while the loading screen was up" in text


def test_a_session_that_came_up_and_died_is_journaled_without_a_box(tmp_path):
    _launch(tmp_path, "up_then_die")
    info = _pending(_launch(tmp_path, "report"))
    assert info["kind"] == "session"
    assert _reports(tmp_path)[0].endswith("-session.txt")
    assert any(e["where"] == "last session" and e["lvl"] == "WARNING"
               for e in _journal(tmp_path))


@pytest.mark.parametrize("how", ["closed", "cancelled"])
def test_a_proper_end_leaves_nothing_to_report(tmp_path, how):
    _launch(tmp_path, how)
    assert _pending(_launch(tmp_path, "report")) is None
    assert _reports(tmp_path) == []


def test_offscreen_runs_are_never_recorded(tmp_path):
    """A test or launch proof killed mid-boot must not greet the next real
    launch with a crash box."""
    _launch(tmp_path, "segfault", QT_QPA_PLATFORM="offscreen")
    assert not os.path.exists(os.path.join(str(tmp_path), "launch_state.json"))


def test_the_report_carries_only_the_dead_launchs_part_of_the_log(tmp_path):
    log = tmp_path / "frostbyte.log"
    log.write_text(
        "\n=== FrostByte 2026-09-29 06:00:00  pid=111  frostbyte_gui.py\n"
        "an older launch's line\n"
        "\n=== FrostByte 2026-09-29 06:02:11  pid=222  frostbyte_gui.py\n"
        "[boot]    3.0 s  globes\n"
        "Windows fatal exception: access violation\n")
    tail = fb_lastrun.log_tail(str(log), 222)
    assert tail.startswith("=== FrostByte 2026-09-29 06:02:11  pid=222")
    assert "older launch" not in tail and "access violation" in tail


# --- in-process: the record's rules ---------------------------------------
@pytest.fixture
def L(tmp_path, monkeypatch):
    monkeypatch.setenv("FROSTBYTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(fb_lastrun, "_ARMED", False)
    monkeypatch.setattr(fb_lastrun, "_PENDING", None)
    monkeypatch.setattr(fb_lastrun, "_REC", {})
    monkeypatch.setattr(fb_lastrun, "_offscreen", lambda: False)
    monkeypatch.setattr(fb_lastrun.atexit, "register", lambda fn: None)
    return fb_lastrun


def _dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_a_record_whose_process_still_runs_is_not_a_death(L):
    psutil = pytest.importorskip("psutil")
    ppid = os.getppid()
    born = psutil.Process(ppid).create_time()
    assert L.judge({"pid": ppid, "ctime": born, "state": "booting"}) is None
    # Same pid, different process (Windows reuses pids quickly).
    assert L.judge({"pid": ppid, "ctime": born - 3600,
                    "state": "booting"}) == "boot"
    assert L.judge({"pid": _dead_pid(), "state": "up"}) == "session"
    assert L.judge({"pid": _dead_pid(), "state": "forced",
                    "forced_while": "booting"}) == "boot"
    assert L.judge({"pid": _dead_pid(), "state": "closed"}) is None
    assert L.judge(None) is None


def test_a_newer_launch_owns_the_record(L):
    L.begin("")
    newer = {"pid": _dead_pid(), "started": time.time() + 60,
             "state": "booting", "stage": "sat"}
    with open(L.state_path(), "w", encoding="utf-8") as fh:
        json.dump(newer, fh)
    L.stage("charts", "Building the charts")
    L.closed()
    with open(L.state_path(), encoding="utf-8") as fh:
        assert json.load(fh) == newer


def test_reports_are_pruned_to_the_newest(L):
    os.makedirs(L.report_dir())
    for i in range(L.KEEP_REPORTS + 4):
        p = os.path.join(L.report_dir(), "r%02d.txt" % i)
        open(p, "w").close()
        os.utime(p, (1000 + i, 1000 + i))
    L._prune()
    left = sorted(os.path.basename(p) for p in L.reports())
    assert len(left) == L.KEEP_REPORTS and left[0] == "r04.txt"


def test_wevtutil_text_splits_into_events():
    text = ("Event[0]:\r\n  Log Name: Application\r\n  Source: Application Error\r\n"
            "  Description: \r\nFaulting application name: FrostByte.exe\r\n"
            "Faulting module name: Qt6WebEngineCore.dll\r\n"
            "Event[1]:\r\n  Source: Application Error\r\n"
            "Faulting application name: Teams.exe\r\n")
    events = fb_lastrun.split_events(text)
    assert len(events) == 2
    assert "Qt6WebEngineCore.dll" in events[0] and "Teams" in events[1]


def test_this_machine_is_described():
    rows = dict(fb_lastrun.facts())
    assert rows["processor"] and rows["python"]
    assert "GB" in rows.get("memory", "GB")
    # Only a build that differs from the CPU calls itself emulated.
    same = fb_lastrun.native_arch() == fb_lastrun.build_arch()
    assert ("emulation" in rows["processor"]) is (not same)


# --- the loading screen ----------------------------------------------------
_APP = []


def _qapp():
    """One QApplication, held for the module (an unreferenced one is
    collected at once, and the next widget aborts the process)."""
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    if not _APP:
        _APP.append(QApplication.instance() or QApplication(["frostbyte-tests"]))
    return _APP[0]


def test_the_boot_stages_are_what_the_record_hears(monkeypatch):
    app = _qapp()
    import fb_splash
    heard = []

    class _Fake:
        def stage(self, key, text=None):
            heard.append(("stage", key, text))

        def closed(self, how="closed"):
            heard.append(("closed", how))

    monkeypatch.setitem(sys.modules, "fb_lastrun", _Fake())
    win = fb_splash.BootWindow()
    try:
        boot = fb_splash.Boot(app, win)
        boot.step("Loading the globes…", key="globes")
        boot.step("Loading the globes… (reworded)", key="globes")
        win.cancelled = True
        with pytest.raises(SystemExit):
            boot.step("never", key="never")
    finally:
        win._closing = True
        win.close()
    assert heard == [("stage", "startup", "Starting"),
                     ("stage", "globes", "Loading the globes…"),
                     ("closed", "cancelled")]


def test_the_box_names_where_the_last_launch_died(L, monkeypatch):
    _qapp()
    from PyQt6.QtWidgets import QMessageBox
    assert L.offer() is None                          # nothing to report
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self))
    monkeypatch.setattr(L, "_PENDING", {"kind": "session", "stage_s": 5})
    assert L.offer() is None                          # no box for a session
    monkeypatch.setattr(L, "_PENDING", {
        "kind": "boot", "report": "", "stage_text": "Loading the globes…",
        "stage_s": 48.2, "started": time.time() - 3600})
    assert L.offer() == "continue"
    [box] = shown
    assert "didn't finish starting" in box.text()
    assert "“Loading the globes”, 48 seconds in" in box.informativeText()


# --- the diagnostics zip -----------------------------------------------------
def test_the_zip_carries_the_app_log_and_the_reports(tmp_path):
    _launch(tmp_path, "segfault")
    _launch(tmp_path, "report")
    out = tmp_path / "diag.zip"
    code = ("import sys; sys.path.insert(0, %r); import fb_sources; "
            "fb_sources.install(); import fb_diag; "
            "fb_diag.write_bundle(%r, import_modules=False); "
            "print('cartopy' in sys.modules, 'scipy' in sys.modules)"
            % (HERE, str(out)))
    p = subprocess.run([sys.executable, "-c", code], env=_env(tmp_path),
                       capture_output=True, text=True, timeout=120)
    assert p.stdout.split() == ["False", "False"], p.stderr[-2000:]
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert "app-log/frostbyte.log" in names
        assert "app-log/frostbyte.log.1" in names     # the launch that crashed
        assert any(n.startswith("crash-reports/") for n in names)
        assert "launch_state.json" in names
        crashed = zf.read("app-log/frostbyte.log.1").decode()
        assert "Segmentation fault" in crashed and "SHOULDNOTSHIP" not in crashed
        report = zf.read("report.txt").decode()
        assert "This computer" in report and "processor" in report


def test_numpy_and_matplotlib_load_after_the_crash_log():
    """fb_banner is the GUI's first import of numpy and matplotlib; a DLL that
    dies loading has to die with the crash log already open."""
    with open(os.path.join(HERE, "frostbyte_gui.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert src.index("fb_watchdog.install_early()") < src.index("import fb_banner")

"""fb_watchdog: the app's own log, signals and forced exit.

The module exists so that when FrostByte wedges or dies there is something on
disk that says why, and a polite way to end it that still ends it. These pin
the parts of that which can be proven without a desktop: what the log keeps,
which signals it takes over, and what a forced exit takes down with it.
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
import os
import subprocess
import sys

import fb_watchdog as W

HERE = _fb_sources.ROOT


def _helper_env(tmp_path, **extra):
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / "xdg"),
               QT_QPA_PLATFORM="offscreen")
    env.pop("QT_FORCE_STDERR_LOGGING", None)
    env.pop("FROSTBYTE_CONFIG_DIR", None)     # it would outrank the XDG dir
    env.update(extra)
    return env


def _fresh_log(tmp_path, monkeypatch):
    """Point the module at a scratch config dir with no log open yet."""
    monkeypatch.setattr(W, "_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(W, "_LOG_FP", None)
    monkeypatch.setattr(W, "_LOG_PATH", "")
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    return logs


def test_a_header_only_log_is_reused_not_rotated(tmp_path, monkeypatch):
    """A terminal launch writes only its header. Each one still rotated, so a
    few quick relaunches pushed the wedged run's log off the end."""
    logs = _fresh_log(tmp_path, monkeypatch)
    (logs / "frostbyte.log").write_text(
        "\n=== FrostByte 2026-09-16 18:35:08  pid=25740  frostbyte_gui.py\n")
    (logs / "frostbyte.log.1").write_text("the run that wedged\n")
    path = W.open_log()
    try:
        W._LOG_FP.flush()
        assert (logs / "frostbyte.log.1").read_text() == "the run that wedged\n"
        assert not (logs / "frostbyte.log.2").exists()
        text = open(path).read()
        assert text.count("=== FrostByte") == 1
        assert "pid=%d" % os.getpid() in text
    finally:
        W._LOG_FP.close()


def test_a_log_with_a_run_in_it_still_rotates(tmp_path, monkeypatch):
    logs = _fresh_log(tmp_path, monkeypatch)
    (logs / "frostbyte.log").write_text(
        "\n=== FrostByte 2026-09-16 18:35:08  pid=1  frostbyte_gui.py\n"
        "Traceback (most recent call last):\n")
    W.open_log()
    try:
        assert "Traceback" in (logs / "frostbyte.log.1").read_text()
    finally:
        W._LOG_FP.close()


def test_the_app_log_is_capped_by_size(tmp_path, monkeypatch):
    """Rotation was per launch only, so a long session (or a memory watch
    dumping stacks) grew one frostbyte.log without limit."""
    _fresh_log(tmp_path, monkeypatch)
    path = W.open_log()
    try:
        W._LOG_FP.write("x" * 3000 + "\n")
        assert W.cap_log(max_mb=0.001) is True
        W._LOG_FP.write("after the cap\n")
        W._LOG_FP.flush()
        live = open(path, encoding="utf-8").read()
        moved = open(path + ".1", encoding="utf-8").read()
        assert "x" * 3000 in moved and "x" * 3000 not in live
        assert "continued" in live and live.rstrip().endswith("after the cap")
        assert W.cap_log(max_mb=0.001) is False      # under the cap again
    finally:
        W._LOG_FP.close()


def test_a_captured_log_also_catches_qt_messages(tmp_path):
    """Under pythonw there is no console, so Qt's default handler sends its
    warnings to OutputDebugString and a Windows crash log had none of them.
    A capture forces Qt's logging onto stderr, which is the log."""
    probe = tmp_path / "env.txt"
    code = ("import os, sys; sys.path.insert(0, %r); import fb_watchdog;"
            "assert fb_watchdog.capture_stdio(force=True);"
            "open(%r, 'w').write(str(os.environ.get('QT_FORCE_STDERR_LOGGING')))"
            % (HERE, str(probe)))
    p = subprocess.run([sys.executable, "-c", code], env=_helper_env(tmp_path),
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert probe.read_text() == "1"


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def _wait_dead(pid, seconds=5.0):
    import time
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


_DIE_HELPER = """
import os, subprocess, sys, time
sys.path.insert(0, {here!r})
import fb_watchdog
quiet = dict(stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                       start_new_session=True, stdout=subprocess.DEVNULL, **quiet)
# A process in OUR group that is not our descendant: its launcher exited and
# it was reparented, the way a viewer xdg-open started ends up.
mid = subprocess.Popen([sys.executable, "-c",
    "import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', "
    "'import time; time.sleep(120)'], stdin=subprocess.DEVNULL, "
    "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); print(p.pid, flush=True)"],
    stdout=subprocess.PIPE, text=True, **quiet)
orphan = int(mid.stdout.readline())
mid.wait()
print(kid.pid, orphan, flush=True)
time.sleep(0.3)
fb_watchdog._die("test")
"""


def test_a_forced_exit_takes_its_children_and_spares_strangers(tmp_path):
    """Started from the menu the app does not lead its process group, so the
    old rule killed nothing and stranded every lane; started through Restart
    it does, and killpg took down whatever xdg-open had launched too."""
    import pytest
    pytest.importorskip("psutil")
    if os.name != "posix":
        pytest.skip("POSIX process check")
    for leader in (False, True):
        p = subprocess.run([sys.executable, "-c", _DIE_HELPER.format(here=HERE)],
                           env=_helper_env(tmp_path), capture_output=True,
                           text=True, timeout=120, start_new_session=leader)
        kid, orphan = (int(x) for x in p.stdout.split())
        try:
            assert p.returncode == 1, p.stderr
            assert _wait_dead(kid), "a forced exit stranded its own child (leader=%s)" % leader
            assert _alive(orphan), "a forced exit killed a process it did not start (leader=%s)" % leader
        finally:
            for pid in (kid, orphan):
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass


_NOHUP_HELPER = """
import os, signal, sys, time
sys.path.insert(0, {here!r})
signal.signal(signal.SIGHUP, signal.SIG_IGN)          # what nohup does
import fb_watchdog
assert fb_watchdog.install_signals(object(), grace=0.5)
os.kill(os.getpid(), signal.SIGHUP)                   # the terminal closing
time.sleep(1.5)
print("still running", flush=True)
"""


def test_a_nohup_run_survives_its_terminal(tmp_path):
    """nohup sets SIGHUP to SIG_IGN; installing a handler over it made
    `nohup python3 frostbyte_gui.py &` close when the terminal did."""
    import pytest
    if not hasattr(__import__("signal"), "SIGHUP") or os.name == "nt":
        pytest.skip("POSIX signals")
    p = subprocess.run([sys.executable, "-c", _NOHUP_HELPER.format(here=HERE)],
                       env=_helper_env(tmp_path), capture_output=True, text=True,
                       timeout=120)
    assert p.returncode == 0, p.stderr
    assert "still running" in p.stdout


_BOOT_HELPER = """
import os, signal, sys, threading, time
sys.path.insert(0, {here!r})
from PyQt6.QtWidgets import QApplication
import fb_watchdog
import fb_splash
boot = fb_splash.begin(["frostbyte"])
assert boot is not None
assert fb_watchdog.install_signals(boot.app, grace=6.0)
import subprocess
lane = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
print("lane", lane.pid, flush=True)
threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM)).start()
t0 = time.monotonic()
try:
    boot.wait(lambda: False, timeout=30.0, text="Building the globe...")
    print("the wait ran out", flush=True)
except SystemExit:
    print("boot unwound after %.1f s" % (time.monotonic() - t0), flush=True)
    raise
"""


def test_sigterm_during_the_boot_window_closes_the_app_promptly(tmp_path):
    """The boot's waits are nested event loops before app.exec(), where Qt 6
    drops a queued quit(). A logout during a cold start sat out the grace
    period and was SIGKILLed with a stack dump, skipping every clean exit."""
    import re
    import pytest
    pytest.importorskip("PyQt6.QtWidgets")
    if os.name == "nt":
        pytest.skip("POSIX signals")
    p = subprocess.run([sys.executable, "-c", _BOOT_HELPER.format(here=HERE)],
                       env=_helper_env(tmp_path), capture_output=True, text=True,
                       timeout=120)
    lane = re.search(r"lane (\d+)", p.stdout)
    try:
        m = re.search(r"boot unwound after ([0-9.]+) s", p.stdout)
        assert m, (p.returncode, p.stdout, p.stderr[-2000:])
        assert float(m.group(1)) < 3.0
        assert p.returncode == 0
        assert "still here" not in p.stderr
        assert _wait_dead(int(lane.group(1))), "the boot's lane outlived the app"
    finally:
        if lane:
            try:
                os.kill(int(lane.group(1)), 9)
            except OSError:
                pass


def test_two_threads_capping_the_log_rotate_it_once(tmp_path, monkeypatch):
    """The log-cap thread and the memory watch both call cap_log(); two
    rotations racing on the generation shuffle could lose one."""
    import threading
    import fb_logrotate
    _fresh_log(tmp_path, monkeypatch)
    W.open_log()
    entered, release = threading.Event(), threading.Event()
    calls = []
    real_rotate = fb_logrotate.rotate

    def slow_rotate(*a, **k):
        calls.append(1)
        entered.set()
        release.wait(5)
        return real_rotate(*a, **k)

    monkeypatch.setattr(fb_logrotate, "rotate", slow_rotate)
    try:
        W._LOG_FP.write("x" * 3000 + "\n")
        first = threading.Thread(target=W.cap_log, kwargs={"max_mb": 0.001})
        first.start()
        assert entered.wait(5)
        assert W.cap_log(max_mb=0.001) is False
        release.set()
        first.join(5)
        assert calls == [1]
    finally:
        release.set()
        W._LOG_FP.close()

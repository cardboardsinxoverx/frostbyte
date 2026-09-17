"""fb_watchdog: the app's own log, signals and forced exit.

The module exists so that when FrostByte wedges or dies there is something on
disk that says why, and a polite way to end it that still ends it. These pin
the parts of that which can be proven without a desktop: what the log keeps,
which signals it takes over, and what a forced exit takes down with it.
"""
import os
import subprocess
import sys

import fb_watchdog as W

HERE = os.path.dirname(os.path.abspath(__file__))


def _helper_env(tmp_path, **extra):
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / "xdg"),
               QT_QPA_PLATFORM="offscreen")
    env.pop("QT_FORCE_STDERR_LOGGING", None)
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

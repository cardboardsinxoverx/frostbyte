"""Guards the "how do I start myself again" half of fb_relaunch.

WHAT IS ACTUALLY AT RISK HERE. The Restart button exists so a user who has just
installed a new .deb/.exe can load it without hunting for the launcher, and the
failure mode is silent in the worst way: pick the wrong command and FrostByte
closes and does not come back, with the window that would have said so already
gone. So the command-building half is pinned per install layout — that is the
part with a real chance of being wrong, and the part a packaging change can
break without anyone noticing until a build ships.

Nothing here spawns anything. `spawn()` is exercised only for the flags it
passes and the environment it hands over, with Popen faked; a test that really
launched FrostByte would leave a GUI behind on the machine that ran it.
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
import sys

import pytest

import fb_relaunch


@pytest.fixture
def clean_env(monkeypatch):
    """No inherited install hints — every test states its own layout."""
    for k in ("FROSTBYTE_HOME", "FROSTBYTE_LAUNCHER", "FROSTBYTE_RELAUNCHED"):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


# --- picking the launcher --------------------------------------------------
def test_dev_tree_runs_the_interpreter(clean_env):
    """No FROSTBYTE_HOME means a checkout: there is no launcher to prefer."""
    assert fb_relaunch.launcher() is None
    cmd = fb_relaunch.command(args=[])
    assert cmd[0] == sys.executable
    assert cmd[-1].endswith("frostbyte_gui.py")


def test_deb_layout_restarts_through_its_launcher(clean_env, tmp_path):
    """/opt/frostbyte/app -> /opt/frostbyte/frostbyte, found without a hint.

    Installs made before the launchers exported FROSTBYTE_LAUNCHER still have
    to go back through the launcher, or an update that moves the bundled env is
    picked up one launch late.
    """
    root = tmp_path / "opt" / "frostbyte"
    (root / "app").mkdir(parents=True)
    lnc = root / "frostbyte"
    lnc.write_text("#!/bin/sh\n")
    lnc.chmod(0o755)
    clean_env.setenv("FROSTBYTE_HOME", str(root / "app"))
    assert fb_relaunch.launcher() == str(lnc)
    assert fb_relaunch.command(args=[]) == [str(lnc)]


def test_constructor_layout_restarts_through_its_launcher(clean_env, tmp_path):
    """<prefix>/share/frostbyte -> <prefix>/bin/frostbyte, two levels up."""
    prefix = tmp_path / "prefix"
    (prefix / "share" / "frostbyte").mkdir(parents=True)
    (prefix / "bin").mkdir()
    lnc = prefix / "bin" / "frostbyte"
    lnc.write_text("#!/bin/sh\n")
    lnc.chmod(0o755)
    clean_env.setenv("FROSTBYTE_HOME", str(prefix / "share" / "frostbyte"))
    assert fb_relaunch.launcher() == str(lnc)


def test_exported_launcher_beats_the_guesses(clean_env, tmp_path):
    """FROSTBYTE_LAUNCHER is what the launchers now export, and it wins.

    Both a guessable launcher and an exported one are present; the export is
    authoritative, because it is the file that actually started this process.
    """
    root = tmp_path / "opt" / "frostbyte"
    (root / "app").mkdir(parents=True)
    guessable = root / "frostbyte"
    guessable.write_text("#!/bin/sh\n")
    guessable.chmod(0o755)
    named = tmp_path / "elsewhere" / "start-frostbyte"
    named.parent.mkdir()
    named.write_text("#!/bin/sh\n")
    named.chmod(0o755)
    clean_env.setenv("FROSTBYTE_HOME", str(root / "app"))
    clean_env.setenv("FROSTBYTE_LAUNCHER", str(named))
    assert fb_relaunch.launcher() == str(named)


def test_a_launcher_that_is_not_there_is_not_used(clean_env, tmp_path):
    """A stale export falls back to the interpreter rather than to nothing."""
    (tmp_path / "app").mkdir()
    clean_env.setenv("FROSTBYTE_HOME", str(tmp_path / "app"))
    clean_env.setenv("FROSTBYTE_LAUNCHER", str(tmp_path / "gone" / "frostbyte"))
    assert fb_relaunch.launcher() is None
    assert fb_relaunch.command(args=[])[0] == sys.executable


def test_a_launcher_without_its_mode_falls_back(clean_env, tmp_path):
    """Shipped without the execute bit, a shell launcher is not startable.

    Falling back to the interpreter leaves the user with a running FrostByte;
    trusting the launcher anyway leaves them with none, and with only a line on
    stderr to say why.
    """
    (tmp_path / "app").mkdir()
    lnc = tmp_path / "frostbyte"
    lnc.write_text("#!/bin/sh\n")
    lnc.chmod(0o644)
    clean_env.setenv("FROSTBYTE_HOME", str(tmp_path / "app"))
    clean_env.setenv("FROSTBYTE_LAUNCHER", str(lnc))
    assert fb_relaunch.launcher() is None
    assert fb_relaunch.command(args=[])[0] == sys.executable


def test_a_bat_launcher_goes_through_the_command_processor(clean_env, tmp_path):
    """Windows' launcher is a .bat, which is not a thing CreateProcess runs."""
    root = tmp_path / "FrostByte"
    (root / "app").mkdir(parents=True)
    bat = root / "launch.bat"
    bat.write_text("@echo off\n")
    clean_env.setenv("FROSTBYTE_HOME", str(root / "app"))
    clean_env.setenv("FROSTBYTE_LAUNCHER", str(bat))
    clean_env.setenv("COMSPEC", r"C:\Windows\system32\cmd.exe")
    assert fb_relaunch.command(args=[]) == \
        [r"C:\Windows\system32\cmd.exe", "/c", str(bat)]


# --- what gets carried across ----------------------------------------------
def test_arguments_are_forwarded(clean_env):
    """Both launchers forward "$@"/%*, so a restart has to as well."""
    assert fb_relaunch.command(args=["--demo"])[-1] == "--demo"


def test_user_site_isolation_is_reproduced(clean_env, monkeypatch):
    """`-s` is the launchers' isolation flag; a restart must not drop it.

    Without it the new instance can pick up a ~/.local tropycal that the
    bundled env deliberately shadows — the exact leak the launchers exist to
    prevent, reintroduced by the button that is supposed to change nothing but
    the code on disk.
    """
    class _Flags:
        no_user_site = True
    monkeypatch.setattr(fb_relaunch.sys, "flags", _Flags)
    assert "-s" in fb_relaunch.command(args=[])


def test_the_gui_script_is_resolved_from_disk_each_time(clean_env, tmp_path):
    """Not remembered from sys.argv[0]: an update rewrites the file in place,
    and a path relative to a working directory nobody kept is not a path."""
    clean_env.setenv("FROSTBYTE_HOME", str(tmp_path))
    assert fb_relaunch.gui_script() == str(tmp_path / "frostbyte_gui.py")


def test_the_child_is_marked_as_a_restart(clean_env):
    env = fb_relaunch.child_env({"PATH": "/usr/bin"})
    assert env[fb_relaunch.RELAUNCHED_ENV] == "1"
    assert env["PATH"] == "/usr/bin"          # ours, plus the marker


def test_the_marker_is_read_once(clean_env, monkeypatch):
    """Popped, not read. Every product render inherits this environment and
    none of them is a restarted FrostByte."""
    monkeypatch.setenv(fb_relaunch.RELAUNCHED_ENV, "1")
    assert fb_relaunch.took_restart_marker() is True
    assert fb_relaunch.took_restart_marker() is False


def test_a_cold_launch_is_not_reported_as_a_restart(clean_env):
    assert fb_relaunch.took_restart_marker() is False


# --- the version the user is being told about ------------------------------
def test_a_build_installed_underneath_us_is_reported(monkeypatch):
    """fb_version.version() re-reads VERSION on every call, so once an
    installer has written a new tree the RUNNING app already reports the new
    number. The launch-time snapshot is the only thing left to compare it
    against, and the dialog's "you're still running X" line rests on it."""
    monkeypatch.setattr(fb_relaunch, "VERSION_AT_LAUNCH", "0.4.0")
    monkeypatch.setattr(fb_relaunch.fb_version, "version", lambda: "0.4.1")
    assert fb_relaunch.newer_build_on_disk() == ("0.4.0", "0.4.1")


def test_an_unchanged_version_says_nothing(monkeypatch):
    """A dev-tree build does not move VERSION, so "same number" is not "no new
    code" — this reports a difference or stays quiet, and never concludes."""
    monkeypatch.setattr(fb_relaunch, "VERSION_AT_LAUNCH", "0.4.0")
    monkeypatch.setattr(fb_relaunch.fb_version, "version", lambda: "0.4.0")
    assert fb_relaunch.newer_build_on_disk() is None


def test_an_unreadable_version_says_nothing(monkeypatch):
    monkeypatch.setattr(fb_relaunch, "VERSION_AT_LAUNCH", None)
    monkeypatch.setattr(fb_relaunch.fb_version, "version", lambda: "0.4.1")
    assert fb_relaunch.newer_build_on_disk() is None


# --- spawning ---------------------------------------------------------------
class _FakePopen:
    calls = []

    def __init__(self, cmd, **kw):
        type(self).calls.append((list(cmd), kw))


@pytest.fixture
def popen(monkeypatch):
    _FakePopen.calls = []
    monkeypatch.setattr(fb_relaunch.subprocess, "Popen", _FakePopen)
    return _FakePopen


def test_spawn_detaches_the_child(clean_env, popen, tmp_path):
    """The parent exits a moment later; a child in its process group would take
    the same Ctrl-C and would be reaped by nobody."""
    fb_relaunch.spawn(cmd=["/bin/true"], cwd=str(tmp_path))
    _cmd, kw = popen.calls[0]
    assert kw["start_new_session" if os.name != "nt" else "creationflags"]


def test_spawn_runs_from_the_app_directory(clean_env, popen, tmp_path):
    """The launchers cd here before running Python, because the GUI starts its
    product scripts by relative name. The direct-python path owes the same."""
    clean_env.setenv("FROSTBYTE_HOME", str(tmp_path))
    fb_relaunch.spawn(cmd=["/bin/true"])
    assert popen.calls[0][1]["cwd"] == str(tmp_path)


def test_spawn_hands_over_the_marker(clean_env, popen):
    fb_relaunch.spawn(cmd=["/bin/true"])
    assert popen.calls[0][1]["env"][fb_relaunch.RELAUNCHED_ENV] == "1"


def test_spawn_refuses_when_there_is_nothing_to_start(clean_env, popen, tmp_path):
    """Half-finished install: say so while there is still a process to say it
    in, rather than closing the app and launching nothing."""
    clean_env.setenv("FROSTBYTE_HOME", str(tmp_path / "not-installed"))
    with pytest.raises(RuntimeError):
        fb_relaunch.spawn()
    assert popen.calls == []

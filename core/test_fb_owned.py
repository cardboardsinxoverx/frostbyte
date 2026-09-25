"""Helpers end with the app that started them (fb_owned.py).

Every process here is a real one, started with subprocess (never os.fork:
conftest gives pytest threads) and killed on the way out whatever happens.
An "app" is a stand-in whose command line names frostbyte_gui, since that is
how fb_owned tells a launcher from a helper.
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
import time

import pytest

import fb_owned
import fb_warm

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc"),
                                reason="fb_owned reads /proc")

SLEEP = "import time; time.sleep(120)"


@pytest.fixture
def procs():
    started = []

    def start(argv, owner=None, detach=True):
        env = dict(os.environ)
        env.pop(fb_owned.ENV, None)
        if owner is not None:
            env[fb_owned.ENV] = str(owner)
        p = subprocess.Popen(argv, env=env, start_new_session=detach,
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        started.append(p)   # Popen returns after exec: environ is set
        return p

    yield start
    for p in started:
        if p.poll() is None:
            p.kill()
        p.wait()


def _helper(start, owner):
    return start([sys.executable, "-c", SLEEP], owner=owner)


def _app(start):
    return start([sys.executable, "-c", SLEEP, "frostbyte_gui"])


def _gone(p, budget=5.0):
    try:
        p.wait(timeout=budget)
        return True
    except subprocess.TimeoutExpired:
        return False


def _dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_reap_ends_a_detached_helper_that_carries_our_pid(procs):
    h = _helper(procs, owner=os.getpid())
    assert h.pid in fb_owned.reap(grace=2.0)
    assert _gone(h), "a detached helper outlived its app"


def test_reap_leaves_another_apps_helpers_alone(procs):
    other = _app(procs)
    h = _helper(procs, owner=other.pid)
    assert h.pid not in fb_owned.reap(grace=0.5)
    assert h.poll() is None


def test_reap_leaves_programs_that_are_not_ours(procs):
    """A file manager or browser the app opened inherits the variable too.
    Closing FrostByte must not close them."""
    s = procs(["sleep", "120"], owner=os.getpid())
    assert s.pid not in fb_owned.reap(grace=0.5)
    assert s.poll() is None


def test_an_app_is_never_a_helper(procs):
    """A relaunched app inherits the old one's pid in its environment."""
    relaunched = procs([sys.executable, "-c", SLEEP, "frostbyte_gui"],
                       owner=os.getpid())
    assert relaunched.pid not in fb_owned.reap(grace=0.5)
    assert relaunched.poll() is None


def test_the_launch_sweep_ends_what_a_dead_app_left(procs):
    orphan = _helper(procs, owner=_dead_pid())
    live_app = _app(procs)
    kept = _helper(procs, owner=live_app.pid)
    swept = fb_owned.sweep_orphans(grace=2.0)
    assert orphan.pid in swept and _gone(orphan)
    assert kept.pid not in swept and kept.poll() is None


def test_owner_gone(monkeypatch, procs):
    monkeypatch.delenv(fb_owned.ENV, raising=False)
    assert not fb_owned.owner_gone(), "no app: a shell run, never 'gone'"
    app = _app(procs)
    monkeypatch.setenv(fb_owned.ENV, str(app.pid))
    assert not fb_owned.owner_gone()
    app.kill()
    app.wait()
    assert fb_owned.owner_gone()
    # a live pid that is not a FrostByte app is a reused pid: gone
    monkeypatch.setenv(fb_owned.ENV, str(os.getppid()))
    assert fb_owned.owner_gone() == (not fb_owned._is_app(os.getppid()))


_SERVE = """
import sys
sys.path.insert(0, {here!r})
import fb_warm
fb_warm._warm_dir = lambda: {warm!r}
fb_warm.serve({engine!r})
"""


@pytest.mark.skipif(not fb_warm._usable(), reason="needs fork and unix sockets")
def test_the_warm_parent_leaves_with_its_app(procs, tmp_path, monkeypatch):
    """fb_warm starts in its own session, so no lane tree reaches it; it used
    to idle ten minutes after the app closed (2026-09-25)."""
    engine = tmp_path / "stub_engine.py"
    engine.write_text("def main(argv=None):\n    return None\n")
    warm = tmp_path / "warm"
    warm.mkdir()
    monkeypatch.setattr(fb_warm, "_warm_dir", lambda: str(warm))
    app = _app(procs)
    key = fb_warm.identity(str(engine))
    path = fb_warm.socket_path(key)
    here = os.path.dirname(os.path.abspath(fb_warm.__file__))
    env = dict(os.environ, FB_WARM_KEY=key)
    env[fb_owned.ENV] = str(app.pid)
    parent = subprocess.Popen(
        [sys.executable, "-c", _SERVE.format(here=here, warm=str(warm),
                                             engine=str(engine))],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, cwd=str(tmp_path), env=env,
        start_new_session=True)
    try:
        end = time.monotonic() + 15
        while time.monotonic() < end and not os.path.exists(path):
            assert parent.poll() is None, "the parent exited before serving"
            time.sleep(0.02)
        assert os.path.exists(path), "the parent never bound its socket"
        time.sleep(1.5)
        assert parent.poll() is None, "it left while its app was still up"
        app.kill()
        app.wait()
        assert _gone(parent, budget=5.0), \
            "the warm parent outlived its app"
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.wait()

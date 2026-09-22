"""The warm render process: a parent that has imported the engine, forking a
child per chart (fb_warm.py).

Nothing here talks to a real parent or leaves one behind. Every test runs its
own parent, over a STUB engine in a scratch folder, and kills it on the way
out -- a suite that spoke to the machine's live parent would be reading
whatever the Charts page happened to be doing.

What is actually worth pinning here is not the speed, which is measured with
scripts/chart_speed/, but the four ways this could be quietly wrong:

  * a chart that renders down the wrong pipe, so the lane's parser never sees
    "✅ Saved:" and the rota books a failure;
  * a chart that comes out named after the PARENT rather than the engine
    (fb_paths.output_dir reads __main__.__file__ -- this really happened, and
    every chart was filed under output/fb_warm/);
  * a parent that goes on serving charts drawn by code that has since been
    edited;
  * a chart that outlives the lane the launcher killed.
"""
import os
import select
import socket
import subprocess
import sys
import time

import pytest

import fb_warm


# A stand-in for weather_maps: same two entry points the parent uses
# (`main`, `_frame_worker_dies_with`) and nothing else, so these tests cost
# milliseconds instead of importing cartopy. It carries no SPC_SECTORS, which
# keeps pre-warming out of the protocol tests; pre-warming has its own below.
STUB = '''
import os
import sys
import time


def _frame_worker_dies_with(parent_pid):
    pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    what = argv[0] if argv else ""
    if what == "--sleep":
        time.sleep(float(argv[1]))
    elif what == "--exit":
        return int(argv[1])
    elif what == "--name":
        import __main__
        print(os.path.basename(getattr(__main__, "__file__", "?")), flush=True)
    elif what == "--argv0":
        print(os.path.basename(sys.argv[0]), flush=True)
    elif what == "--env":
        print(os.environ.get(argv[1], "<unset>"), flush=True)
    elif what == "--cwd":
        print(os.getcwd(), flush=True)
    elif what == "--nice":
        print(os.getpriority(os.PRIO_PROCESS, 0), flush=True)
    elif what == "--stderr":
        print("on stderr", file=sys.stderr, flush=True)
    elif what == "--raise":
        raise RuntimeError("the chart failed")
    else:
        print("STUB " + " ".join(argv), flush=True)
    return None
'''

posix_only = pytest.mark.skipif(
    not fb_warm._usable(), reason="needs fork and unix sockets")


@pytest.fixture
def warm(tmp_path, monkeypatch):
    """A running parent over the stub engine, in a scratch folder."""
    monkeypatch.setattr(fb_warm, "_warm_dir", lambda: str(tmp_path))
    engine = tmp_path / "stub_engine.py"
    engine.write_text(STUB)
    yield from _parent(str(engine))


# A FRESH INTERPRETER, the way the app starts one (fb_warm._spawn_parent),
# never os.fork() of pytest. conftest imports QtWebEngine before anything else
# on purpose, so this process has threads, and a fork of a threaded process
# can come up holding a lock nobody will release. That child took the job,
# held the lane's pipe it was handed, and never answered: locally a 5 s
# "declined" (code None), on CI a read that never saw EOF and a retry that
# ran 77 minutes until the run was cancelled (PR #22, 2026-09-21).
# PROGRESS, printed unbuffered as each stage is reached: on 2026-09-21 CI, a
# 10 s then a 60 s bind budget both ended the SAME way -- every one of this
# file's 10 warm-fixture tests failed, every one of the other 10 (nothing to
# do with a subprocess) passed, on two separate runs. That is not "slow under
# load", which would read as a handful of flakes; it is total and
# deterministic, and it means the bottleneck is not where the comment below
# used to guess it was. These markers -- checked, not assumed -- are what
# finds it: without them a timeout only ever proves "somewhere before line N
# of fb_warm.serve", never which line.
_SERVE = """
import sys, time
def _mark(s):
    sys.stderr.write("MARK %.3f %s\\n" % (time.monotonic(), s)); sys.stderr.flush()
_mark("start")
sys.path.insert(0, {here!r})
_mark("path set")
import fb_warm
_mark("fb_warm imported")
fb_warm._warm_dir = lambda: {warm!r}
import os
os.environ["FB_WARM_LOG"] = "1"
_mark("about to call serve()")
fb_warm.serve({engine!r})
_mark("serve() returned")
"""


_BIND_BUDGET_S = 60
# What used to be here (interpreter-startup-under-load) was a first guess
# that a second CI run disproved -- see the _SERVE comment above. Left at
# 60 s: whatever the real cause turns out to be, the markers below now say
# where, so raising this further stops being the only lever.


def _tail(proc, limit=8000):
    """Whatever `proc` has written to stderr so far, without blocking --
    the process may still be running. Best effort; never raises."""
    try:
        import fcntl
        fd = proc.stderr.fileno()
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        chunks = []
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", "replace")[-limit:]
    except Exception as e:                                # noqa: BLE001
        return "(could not read stderr: %r)" % (e,)


def _parent(engine):
    path = fb_warm.socket_path(fb_warm.identity(engine))
    here = os.path.dirname(os.path.abspath(fb_warm.__file__))
    env = dict(os.environ, FB_WARM_LOG="1")
    proc = subprocess.Popen(
        [sys.executable, "-c", _SERVE.format(
            here=here, warm=fb_warm._warm_dir(), engine=engine)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE, cwd=os.path.dirname(engine), env=env)
    end = time.monotonic() + _BIND_BUDGET_S
    last_connect_err = None
    while time.monotonic() < end:
        if os.path.exists(path):
            ok, last_connect_err = _answers(path)
            if ok:
                break
        if proc.poll() is not None:
            break
        time.sleep(0.01)
    if proc.poll() is not None:
        # Exited instead of slow: the interesting case, and stderr -- silent
        # in ordinary operation, see fb_warm._log -- is why. communicate() is
        # safe here; the process is already gone, so it cannot still be
        # filling the pipe.
        _out, err = proc.communicate(timeout=5)
        assert False, "the parent exited before it could serve (code %r):\n%s" % (
            proc.returncode, err.decode("utf-8", "replace")[-4000:])
    if not os.path.exists(path) or last_connect_err is not None:
        tail = _tail(proc)
        try:
            listing = os.listdir(os.path.dirname(path))
        except OSError as e:                              # noqa: BLE001
            listing = "(could not list: %r)" % (e,)
        proc.kill()
        proc.wait()
        assert False, (
            "the parent never bound its socket in %ds (still running -- "
            "not a crash).\n"
            "  test's own path:  %r  (exists: %s)\n"
            "  that directory's actual contents: %r\n"
            "  last connect() error: %r\n"
            "Its progress markers:\n%s"
            % (_BIND_BUDGET_S, path, os.path.exists(path), listing,
               last_connect_err,
               tail or "(nothing printed at all -- stuck before the first "
               "mark, i.e. before or during the interpreter's own startup)"))
    try:
        yield _Warm(engine, path, proc.pid)
    finally:
        proc.kill()
        proc.wait()


def _answers(path):
    """(True, None) once connect() succeeds, else (False, the OSError) --
    the error itself, not just whether there was one: a socket file that
    exists a moment before the parent calls listen() answers ECONNREFUSED,
    and this is also how a total, never-once-true failure gets a reason
    instead of a shrug."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(path)
        return True, None
    except OSError as e:
        return False, e
    finally:
        s.close()


class _Warm(object):
    def __init__(self, engine, path, pid):
        self.engine, self.path, self.pid = engine, path, pid

    def run(self, *argv):
        """Send a job and collect (exit code, what the chart wrote)."""
        r, w = os.pipe()
        try:
            code = fb_warm._submit(self.path, self.engine, list(argv),
                                   fds=(w, w, w))
            os.close(w)
            w = None
            out = b""
            # A deadline, so a parent that took the pipe and went quiet FAILS
            # this test instead of hanging the suite until CI is cancelled.
            end = time.monotonic() + 60
            while True:
                left = end - time.monotonic()
                assert left > 0, "the chart held the pipe open for 60 s"
                if not select.select([r], [], [], left)[0]:
                    continue
                chunk = os.read(r, 4096)
                if not chunk:
                    break
                out += chunk
            return code, out.decode("utf-8", "replace")
        finally:
            os.close(r)
            if w is not None:
                os.close(w)


# --- the switches -----------------------------------------------------------

def test_the_handoff_is_asleep_under_pytest(tmp_path, monkeypatch):
    """The suite must never reach for a parent, or start one. A test that
    spoke to the machine's live parent would render against whatever code it
    was holding."""
    monkeypatch.setattr(fb_warm, "_warm_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_warm, "_submit", _never_called)
    monkeypatch.setattr(fb_warm, "_spawn_parent", _never_called)
    assert fb_warm.handoff(engine="weather_maps.py", argv=[]) is None


def test_the_switch_turns_it_off(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_warm, "_warm_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_warm, "_under_pytest", lambda: False)
    monkeypatch.setenv("FB_WARM_RENDER", "0")
    monkeypatch.setattr(fb_warm, "_submit", _never_called)
    monkeypatch.setattr(fb_warm, "_spawn_parent", _never_called)
    assert fb_warm.handoff(engine="weather_maps.py", argv=[]) is None


def _never_called(*a, **k):
    raise AssertionError("the handoff reached for a parent when it must not")


def test_nothing_listening_renders_here(tmp_path, monkeypatch):
    """No parent is not an error: handoff returns and the caller renders."""
    monkeypatch.setattr(fb_warm, "_warm_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_warm, "_under_pytest", lambda: False)
    monkeypatch.delenv("FB_WARM_RENDER", raising=False)
    started = []
    monkeypatch.setattr(fb_warm, "_spawn_parent",
                        lambda e, k: started.append(e))
    assert fb_warm.handoff(engine=str(tmp_path / "nothing.py"), argv=[]) is None
    assert started, "a parent should have been started for next time"


# --- who shares a parent ----------------------------------------------------

def test_the_environment_is_part_of_the_key(monkeypatch):
    """Modules read the environment AS THEY IMPORT and a forked child cannot
    undo that -- fb_paths fixes OUTPUT_DIR when it loads. So a lane whose
    environment differs anywhere that could matter must not be served by this
    parent; it gets its own."""
    monkeypatch.setenv("FROSTBYTE_OUTPUT", "/one")
    a = fb_warm.identity("weather_maps.py")
    monkeypatch.setenv("FROSTBYTE_OUTPUT", "/another")
    assert fb_warm.identity("weather_maps.py") != a


def test_the_engine_is_part_of_the_key():
    assert (fb_warm.identity("weather_maps.py")
            != fb_warm.identity("forecast_maps.py"))


def test_our_own_switches_do_not_split_parents(monkeypatch):
    """FB_WARM_RENDER and FB_WARM_LOG change nothing about an import, and a
    parent is started with FB_WARM_RENDER=0 set -- if they counted, no client
    would ever match the parent it had just started."""
    monkeypatch.delenv("FB_WARM_LOG", raising=False)
    monkeypatch.setenv("FB_WARM_RENDER", "1")
    a = fb_warm.identity("weather_maps.py")
    monkeypatch.setenv("FB_WARM_RENDER", "0")
    monkeypatch.setenv("FB_WARM_LOG", "1")
    assert fb_warm.identity("weather_maps.py") == a


# --- the job itself ---------------------------------------------------------

@posix_only
def test_the_chart_writes_down_the_clients_pipe(warm):
    """The lane reads its child's merged stdout and parses "✅ Saved:" out of
    it. The render happens in another process entirely, so its output has to
    arrive on the descriptor the LAUNCHER is holding, not a copy."""
    code, out = warm.run("hello", "world")
    assert code == 0
    assert out.strip() == "STUB hello world"


@posix_only
def test_stderr_goes_the_same_way(warm):
    code, out = warm.run("--stderr")
    assert code == 0 and "on stderr" in out


@posix_only
def test_the_exit_code_comes_back(warm):
    assert warm.run("--exit", "3")[0] == 3
    assert warm.run("--exit", "0")[0] == 0


@posix_only
def test_a_chart_that_raises_is_a_failed_run(warm):
    code, out = warm.run("--raise")
    assert code == 1
    assert "RuntimeError" in out, "the traceback belongs in the lane's log"


@posix_only
def test_the_chart_is_named_after_the_engine_not_the_parent(warm):
    """fb_paths.output_dir and fb_softfail's census both name a run from
    __main__.__file__, and in the parent that is fb_warm. Until this was
    fixed every chart the parent served was filed under output/fb_warm/
    instead of output/weather_maps/ -- rendered correctly, put somewhere
    nobody looks."""
    assert warm.run("--name")[1].strip() == "stub_engine.py"
    assert warm.run("--argv0")[1].strip() == "stub_engine.py"


@posix_only
def test_the_chart_runs_in_the_clients_environment(warm, monkeypatch):
    monkeypatch.setenv("FB_A_TEST_VARIABLE", "from the client")
    assert warm.run("--env", "FB_A_TEST_VARIABLE")[1].strip() == "from the client"


@posix_only
def test_the_chart_runs_in_the_clients_directory(warm, tmp_path):
    here = tmp_path / "somewhere"
    here.mkdir()
    was = os.getcwd()
    os.chdir(str(here))
    try:
        assert os.path.realpath(warm.run("--cwd")[1].strip()) == \
            os.path.realpath(str(here))
    finally:
        os.chdir(was)


@posix_only
def test_the_chart_takes_the_lanes_priority(warm):
    """`fb_limits.start_lane` renices the lane BY PID once it is up, which
    reaches the client and nothing forked over in the parent. The value has to
    travel with the job or a background chart would run at the desktop's
    priority."""
    was = os.getpriority(os.PRIO_PROCESS, 0)
    try:
        os.setpriority(os.PRIO_PROCESS, 0, was + 3)
    except OSError:                       # not permitted here; nothing to test
        pytest.skip("cannot lower this process's priority")
    try:
        assert int(warm.run("--nice")[1].strip()) == was + 3
    finally:
        try:
            os.setpriority(os.PRIO_PROCESS, 0, was)
        except OSError:
            pass


# --- the two ways this goes quietly wrong -----------------------------------

@posix_only
def test_a_parent_whose_engine_changed_declines(warm):
    """Stale code is the failure with no symptom: a parent started before an
    edit would go on rendering with the old engine and the only sign would be
    that a fix did not take. It stands down instead, and the client -- which
    reads None as "nobody took it" -- renders the chart itself, with the code
    on disk."""
    assert warm.run("ok")[0] == 0
    os.utime(warm.engine, (time.time() + 5, time.time() + 5))
    assert fb_warm._submit(warm.path, warm.engine, ["ok"]) is None
    for _ in range(300):                  # and it goes away rather than linger
        if not os.path.exists(warm.path):
            break
        time.sleep(0.01)
    assert not os.path.exists(warm.path), "a stale parent stayed findable"


@posix_only
def test_a_killed_client_takes_its_chart_with_it(warm):
    """The Charts page kills a lane on every pick of another product. What is
    forked over in the parent is outside every budget the launcher keeps, so
    it has to die with the client -- the parent watches the socket for that.
    See the `.fetching` marker a killed lane used to leave behind."""
    # A client in its own interpreter, for the reason _parent is one.
    here = os.path.dirname(os.path.abspath(fb_warm.__file__))
    client = subprocess.Popen(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, %r); import fb_warm; "
         "fb_warm._submit(%r, %r, ['--sleep', '30'])"
         % (here, warm.path, warm.engine)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    chart = None
    end = time.monotonic() + 20          # was 6 s; see _BIND_BUDGET_S above --
    while time.monotonic() < end:        # this client pays the same fat-env
        chart = _child_of(warm.pid)      # interpreter startup before it can
        if chart:                        # even connect() to submit the job.
            break
        time.sleep(0.01)
    assert chart, "the parent never forked the chart"
    client.kill()
    client.wait()
    gone = False
    for _ in range(200):                             # inside two seconds
        if not _alive(chart):
            gone = True
            break
        time.sleep(0.01)
    assert gone, "the chart outlived the lane that asked for it"


def _child_of(pid):
    try:
        with open("/proc/%d/task/%d/children" % (pid, pid)) as fh:
            kids = fh.read().split()
        return int(kids[0]) if kids else None
    except (OSError, ValueError):
        return None


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# --- pre-warming must leave no trace ----------------------------------------

class _FakeModule(object):
    pass


def test_prewarming_puts_back_everything_it_touched(monkeypatch):
    """The parent draws a base map to fill the path caches, and a base-map
    draw can reach fb_banner's source list and fb_softfail's ledger. Whatever
    it leaves there, every child forked afterwards inherits -- one warm-up
    chart's sources would sign every header the parent ever served. So the
    state it can reach is snapshotted and put back, CONTENTS included: the
    lists are mutated in place because adapters bind to the list, not to the
    name."""
    mod = _FakeModule()
    mod.LIST, mod.DICT, mod.PLAIN = ["a"], {"k": 1}, "before"
    the_list, the_dict = mod.LIST, mod.DICT
    monkeypatch.setitem(sys.modules, "fb_warm_fake", mod)
    monkeypatch.setattr(fb_warm, "_SNAPSHOT",
                        (("fb_warm_fake", "LIST"), ("fb_warm_fake", "DICT"),
                         ("fb_warm_fake", "PLAIN")))
    snap = fb_warm._snapshot()
    mod.LIST.append("dirt")
    mod.DICT["k"] = 99
    mod.DICT["extra"] = True
    mod.PLAIN = "after"
    fb_warm._restore(snap)
    assert mod.LIST == ["a"] and mod.DICT == {"k": 1} and mod.PLAIN == "before"
    assert mod.LIST is the_list, "restored by rebinding, not in place"
    assert mod.DICT is the_dict, "restored by rebinding, not in place"


def test_prewarming_a_sector_it_does_not_know_is_a_no_op():
    engine = _FakeModule()
    engine.SPC_SECTORS = {}
    assert fb_warm.prewarm(engine, "nowhere") is False


def test_a_failed_prewarm_still_puts_the_state_back(monkeypatch):
    """A pre-warm is best-effort -- a missing shapefile, a feature that will
    not build. It must not be able to leave the parent dirtier than it found
    it, because the mess would ride into every chart forked afterwards."""
    mod = _FakeModule()
    mod.LIST = ["clean"]
    monkeypatch.setitem(sys.modules, "fb_warm_fake", mod)
    monkeypatch.setattr(fb_warm, "_SNAPSHOT", (("fb_warm_fake", "LIST"),))
    engine = _FakeModule()
    engine.SPC_SECTORS = {"se": ("Southeast", [-97.0, -76.0, 24.0, 38.0])}
    engine.DRAW_TERRAIN = True

    def _explode(ax, **kw):
        mod.LIST.append("dirt")
        raise RuntimeError("no shapefile")

    engine._draw_geo_features = _explode
    assert fb_warm.prewarm(engine, "se") is False
    assert mod.LIST == ["clean"]


def test_the_sector_comes_off_the_command_line():
    assert fb_warm._sector_of(["sbcape", "--sector", "se"]) == "se"
    assert fb_warm._sector_of(["sbcape", "--sector=gl"]) == "gl"
    assert fb_warm._sector_of(["sbcape", "--no-roads"]) is None

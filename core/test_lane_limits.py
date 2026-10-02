"""The resource ceilings on everything the GUI spawns.

WHY THIS FILE EXISTS.

A fresh Python that imports numpy starts an OpenBLAS pool of one thread per
core, whether or not it ever does a matrix multiply worth threading. FrostByte
renders are griddata / cartopy / network bound, so those extra threads buy
nothing and spin-wait; two products (sat.py, forecast_maps.py) had already
learned that and pinned their own fan-out workers. The GUI's dozen background
lanes had not, and each lane is independently allowed one child, so a busy app
could hold five or six renders at once with a twelve-thread BLAS pool under
every one of them -- ~70 runnable threads on twelve cores, most of them idling
loudly while the useful work waited on NOMADS.

These tests pin the fix BEHAVIOURALLY -- what a spawned child actually sees in
its environment and its scheduling priority -- rather than by reading the
source of the launchers, which moves.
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

import pytest

import fb_limits


# --- the env the ceilings produce -----------------------------------------

def test_child_env_pins_every_thread_var():
    env = fb_limits.child_env(base={"PATH": "/usr/bin"})
    for var in fb_limits._THREAD_VARS:
        assert env[var] == "1", f"{var} left unpinned"
    assert env["PATH"] == "/usr/bin", "the caller's own env must survive"


def test_child_env_respects_an_explicit_override():
    """A product that has already pinned itself, or a person who exported a
    value on purpose, outranks the default."""
    env = fb_limits.child_env(base={"OMP_NUM_THREADS": "4"})
    assert env["OMP_NUM_THREADS"] == "4"
    assert env["OPENBLAS_NUM_THREADS"] == "1"    # the rest still get pinned


def test_a_strict_layers_proof_run_is_not_handed_to_spawned_renders():
    """FB_STRICT_LAYERS turns a lost layer into exit 1. The GUI reads exit 1 as
    'Failed.' and never previews the chart the run wrote, so a shell that
    exported it for a proof run must not pass it to what the app spawns."""
    env = fb_limits.child_env(base={"FB_STRICT_LAYERS": "1", "PATH": "/usr/bin"})
    assert "FB_STRICT_LAYERS" not in env
    assert env["PATH"] == "/usr/bin"


def test_child_env_threads_is_tunable():
    env = fb_limits.child_env(base={}, threads=3)
    assert env["MKL_NUM_THREADS"] == "3"


def test_a_pinned_child_really_starts_one_thread():
    """The end of the chain: numpy in a child holding this env must not open a
    thread per core. This is the measurement the whole change rests on."""
    code = ("import numpy, os;"
            "a=numpy.random.rand(200,200);"
            "(a@a).sum();"
            "print(len(os.listdir('/proc/self/task')))")
    if not os.path.isdir("/proc/self/task"):
        pytest.skip("needs procfs")
    pinned = subprocess.run([sys.executable, "-c", code],
                            env=fb_limits.child_env(), capture_output=True,
                            text=True, timeout=180)
    assert pinned.returncode == 0, pinned.stderr
    assert int(pinned.stdout.strip()) == 1, (
        f"pinned child opened {pinned.stdout.strip()} threads")


# --- the lane launcher -----------------------------------------------------

@pytest.fixture
def qapp():
    pytest.importorskip("PyQt6.QtCore")
    from PyQt6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


def _run_lane(qapp, code, timeout_ms=60000):
    """Start a one-liner through start_lane and return its stdout."""
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    fb_limits.start_lane(proc, sys.executable, ["-c", code])
    assert proc.waitForStarted(20000), "lane never started"
    assert proc.waitForFinished(timeout_ms), "lane never finished"
    return bytes(proc.readAllStandardOutput()).decode().strip()


def test_lane_child_sees_the_thread_ceiling(qapp):
    out = _run_lane(qapp, "import os;print(os.environ.get('OMP_NUM_THREADS'))")
    assert out == "1"


def test_lane_child_keeps_the_rest_of_the_environment(qapp):
    """The ceilings are ADDED to the inherited environment, not a replacement
    for it -- a lane whose child lost PATH or FROSTBYTE_OUTPUT would write its
    product into the wrong tree, or fail to find its interpreter's siblings."""
    out = _run_lane(qapp, "import os;print(bool(os.environ.get('PATH')))")
    assert out == "True"


@pytest.mark.skipif(not hasattr(os, "getpriority"), reason="POSIX only")
def test_lane_child_runs_at_background_priority(qapp):
    """A fan-out of renders must never cost the desktop its responsiveness."""
    out = _run_lane(qapp, "import os;print(os.getpriority(os.PRIO_PROCESS,0))")
    assert int(out) == fb_limits.LANE_NICE


def test_a_lane_child_does_not_inherit_strict_layers(qapp, monkeypatch):
    monkeypatch.setenv("FB_STRICT_LAYERS", "1")
    out = _run_lane(qapp, "import os;print(os.environ.get('FB_STRICT_LAYERS'))")
    assert out == "None"


def test_a_lane_can_be_told_where_to_write(qapp):
    """Some lanes have to route their child's OUTPUT, not just cap its threads.

    The GUI's ScriptRunner sets FROSTBYTE_OUTPUT so a run lands in the preview
    scratch instead of the user's real output folder; a rota spawning a raw
    QProcess had no way to say the same thing, because setting the environment
    is part of what start() does here and cannot be done afterwards. The
    forecast fan rota is the first caller — without this it files sixty-five
    charts nobody asked for into the output tree every model cycle."""
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    fb_limits.start_lane(
        proc, sys.executable,
        ["-c", "import os;print(os.environ.get('FROSTBYTE_OUTPUT'),"
               "os.environ.get('OMP_NUM_THREADS'),bool(os.environ.get('PATH')))"],
        env={"FROSTBYTE_OUTPUT": "/tmp/fb-lane-env-test"})
    assert proc.waitForStarted(20000) and proc.waitForFinished(60000)
    out = bytes(proc.readAllStandardOutput()).decode().strip()
    # The extra env is MERGED: the ceilings and the inherited environment both
    # survive it, which is the bug a wholesale replacement would introduce.
    assert out == "/tmp/fb-lane-env-test 1 True", out


def test_start_lane_returns_the_process(qapp):
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    assert fb_limits.start_lane(proc, sys.executable, ["-c", "pass"]) is proc
    proc.waitForFinished(30000)


# --- the cross-lane budget -------------------------------------------------

def test_lane_slots_is_at_least_one():
    """A budget of zero would mean nothing ever builds."""
    assert fb_limits.lane_slots() >= 1


def test_lane_slots_honours_the_override(monkeypatch):
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "7")
    assert fb_limits.lane_slots() == 7


def test_a_nonsense_override_falls_back_to_the_computed_budget(monkeypatch):
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "plenty")
    assert fb_limits.lane_slots() >= 1


def test_the_budget_counts_live_lanes_and_frees_them_again(qapp):
    """The count comes off the live processes, so a lane that ends -- however
    it ends -- gives its slot back with nothing to decrement."""
    from PyQt6.QtCore import QProcess
    before = fb_limits.lanes_running()
    proc = QProcess()
    fb_limits.start_lane(proc, sys.executable,
                         ["-c", "import time;time.sleep(30)"])
    assert proc.waitForStarted(20000)
    assert fb_limits.lanes_running() == before + 1
    proc.kill()                      # the ugly ending, not the clean one
    assert proc.waitForFinished(20000)
    assert fb_limits.lanes_running() == before, "a killed lane leaked its slot"


def test_may_start_lane_refuses_once_the_budget_is_full(qapp, monkeypatch):
    from PyQt6.QtCore import QProcess
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "1")
    assert fb_limits.may_start_lane()
    proc = QProcess()
    fb_limits.start_lane(proc, sys.executable,
                         ["-c", "import time;time.sleep(30)"])
    assert proc.waitForStarted(20000)
    try:
        assert not fb_limits.may_start_lane()
    finally:
        proc.kill()
        proc.waitForFinished(20000)
    assert fb_limits.may_start_lane(), "the slot never came back"


def test_the_budget_fails_open(monkeypatch):
    """A budget that fails closed stops the app building products, which is a
    worse bug than the one it guards against."""
    monkeypatch.setattr(fb_limits, "lanes_running",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert fb_limits.may_start_lane() is True


# --- background priority where there is no nice ----------------------------

def test_renice_uses_a_priority_class_where_there_is_no_nice(monkeypatch):
    """Windows has no os.setpriority. The AttributeError used to be swallowed,
    so every lane on the .exe ran at normal priority beside the GUI thread."""
    psutil = pytest.importorskip("psutil")
    monkeypatch.delattr(os, "setpriority", raising=False)
    monkeypatch.setattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", 0x4000, raising=False)
    monkeypatch.setattr(psutil, "IDLE_PRIORITY_CLASS", 0x40, raising=False)
    monkeypatch.setattr(psutil, "NORMAL_PRIORITY_CLASS", 0x20, raising=False)
    asked = []

    class _Proc:
        def __init__(self, pid):
            self.pid = pid

        def nice(self, value):
            asked.append((self.pid, value))

    monkeypatch.setattr(psutil, "Process", _Proc)
    assert fb_limits.renice(4242) is True
    assert fb_limits.renice(4343, 19) is True
    assert asked == [(4242, 0x4000), (4343, 0x40)]


# --- a lane that never starts ----------------------------------------------

def _pump(qapp, until, seconds=10.0):
    import time
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        qapp.processEvents()
        time.sleep(0.01)


def test_a_lane_that_cannot_start_still_finishes(qapp):
    """A QProcess that fails to START emits errorOccurred and never finished.
    Every rota clears its 'one build at a time' attribute in its finished
    handler, so one failed start wedged that rota for the whole session."""
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    got = []
    proc.finished.connect(lambda code, status: got.append((code, status)))
    fb_limits.start_lane(proc, "/nonexistent/frostbyte/python3", ["x.py"])
    _pump(qapp, lambda: got)
    assert got == [(-1, QProcess.ExitStatus.CrashExit)]
    assert proc.state() == QProcess.ProcessState.NotRunning


def test_a_caller_that_handles_the_failed_start_gets_no_second_completion(qapp):
    """The Space panel connects errorOccurred itself and releases its guard
    there; a synthetic finished on top would report the build a second time."""
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    errors, done = [], []
    proc.errorOccurred.connect(errors.append)
    proc.finished.connect(lambda *a: done.append(a))
    fb_limits.start_lane(proc, "/nonexistent/frostbyte/python3", ["x.py"])
    _pump(qapp, lambda: errors)
    _pump(qapp, lambda: False, seconds=0.3)
    assert errors == [QProcess.ProcessError.FailedToStart]
    assert done == []


# --- a capped launch keeps its renders inside the cap ----------------------

def test_a_capped_caller_keeps_its_jobs_inside_the_cap(monkeypatch):
    """A user scope is a SIBLING of the caller's, not a child. Launched under
    `systemd-run --scope -p MemoryMax=8G`, the GUI used to move every Generate
    into a fresh scope capped at 82% of RAM -- outside the proof run's cap."""
    monkeypatch.setattr(fb_limits, "scopes_available", lambda: True)
    monkeypatch.setattr(fb_limits, "enclosing_memory_max",
                        lambda *a, **k: 8 * 2 ** 30, raising=False)
    monkeypatch.setattr(fb_limits, "_total_ram_gb", lambda: 46.0)
    # the scope's cap also follows free memory (06e7baf); on a 7 GB CI runner
    # it floored at 3 GB, under the 8 GB cap, and the job was wrapped
    monkeypatch.setattr(fb_limits, "_avail_ram_gb", lambda: 30.0, raising=False)
    assert fb_limits.wrap_command(["python3", "x.py"]) == ["python3", "x.py"]


def test_an_uncapped_caller_still_gets_its_scope(monkeypatch):
    monkeypatch.setattr(fb_limits, "scopes_available", lambda: True)
    monkeypatch.setattr(fb_limits, "enclosing_memory_max", lambda *a, **k: None)
    argv = fb_limits.wrap_command(["python3", "x.py"])
    assert argv[:3] == ["systemd-run", "--user", "--scope"]
    assert argv[-2:] == ["python3", "x.py"]
    # A cap looser than the scope's own does not stop the wrap either.
    monkeypatch.setattr(fb_limits, "enclosing_memory_max", lambda *a, **k: 2 ** 50)
    assert fb_limits.wrap_command(["python3"])[0] == "systemd-run"


def test_enclosing_memory_max_reads_the_tightest_ancestor(tmp_path):
    cg = tmp_path / "cgroup"
    cg.write_text("0::/user.slice/app.slice/run-r1.scope\n")
    root = tmp_path / "sys"
    for rel, value in (("user.slice", "max"),
                       ("user.slice/app.slice", "4294967296"),
                       ("user.slice/app.slice/run-r1.scope", "8589934592")):
        (root / rel).mkdir(parents=True, exist_ok=True)
        (root / rel / "memory.max").write_text(value + "\n")
    assert fb_limits.enclosing_memory_max(str(cg), str(root)) == 4294967296
    (root / "user.slice/app.slice/memory.max").write_text("max\n")
    (root / "user.slice/app.slice/run-r1.scope/memory.max").write_text("max\n")
    assert fb_limits.enclosing_memory_max(str(cg), str(root)) is None
    assert fb_limits.enclosing_memory_max(str(tmp_path / "absent"), str(root)) is None


# --- the capability line agrees with the wrapper ---------------------------

def test_the_capability_line_does_not_claim_ceilings_the_jobs_did_not_get(monkeypatch):
    """systemd-run on PATH is not enough: from a cron shell, a container or WSL
    the probe fails and every render runs uncapped. The diagnostic used to
    say job_limits=True there and offer no reason."""
    import shutil
    import fb_platform
    monkeypatch.setattr(fb_platform, "IS_LINUX", True)
    monkeypatch.setattr(fb_platform, "IS_WINDOWS", False)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/bin/" + name)
    monkeypatch.setattr(fb_limits, "scopes_available", lambda: False)
    monkeypatch.setattr(fb_limits, "why_no_scopes",
                        lambda: "There is no user D-Bus session here.", raising=False)
    assert fb_platform.can_limit_jobs() is False
    assert "job_limits=False" in fb_platform.summary()
    assert fb_platform.why_no_job_limits() == "There is no user D-Bus session here."


def test_why_no_scopes_names_the_missing_session(monkeypatch):
    import shutil
    monkeypatch.delenv("FROSTBYTE_NO_CGROUP", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/bin/" + name)
    fb_limits.why_no_scopes.cache_clear()
    try:
        assert "D-Bus" in fb_limits.why_no_scopes()
        assert fb_limits.scopes_available() is False
    finally:
        fb_limits.why_no_scopes.cache_clear()

# --- taking turns ------------------------------------------------------------

def test_rotas_take_turns_for_a_free_slot(monkeypatch):
    """On a one-slot machine (anything under 24 GB) the tropical build waited
    "for the box" forever: the fan rota asks again 1.5 s after each piece and
    the globe rota is never idle, so a free slot went to whoever ticked first
    and the once-a-minute tropical tick almost never did. A rota that names
    itself and is refused now gets the next free slot before rotas refused
    after it."""
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "1")
    monkeypatch.setattr(fb_limits, "_WAITING", {})
    running = [1]
    monkeypatch.setattr(fb_limits, "lanes_running", lambda: running[0])

    assert not fb_limits.may_start_lane(who="tropical")   # the fan holds it
    running[0] = 0                                        # the piece lands
    assert not fb_limits.may_start_lane(who="fan"), \
        "the fan's quick re-tick took the slot the tropical build waited for"
    assert not fb_limits.may_start_lane(who="globe")
    assert fb_limits.may_start_lane(who="tropical"), \
        "the rota refused longest ago did not get the free slot"
    running[0] = 1                                        # tropical builds
    assert not fb_limits.may_start_lane(who="globe")
    running[0] = 0                                        # ...and lands
    assert not fb_limits.may_start_lane(who="globe"), "the globe jumped the fan"
    assert fb_limits.may_start_lane(who="fan"), "the fan waited longer"
    running[0] = 1                                        # the fan builds
    running[0] = 0                                        # ...and lands
    assert fb_limits.may_start_lane(who="globe")

    # a person's click, or a status line, is answered on the count alone
    running[0] = 1
    assert not fb_limits.may_start_lane(who="tropical")   # waiting again
    running[0] = 0
    assert fb_limits.may_start_lane(), "an anonymous ask was queued"

    # two free slots serve the two rotas waiting longest
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "2")
    monkeypatch.setattr(fb_limits, "_WAITING", {})
    running[0] = 2
    assert not fb_limits.may_start_lane(who="a")
    assert not fb_limits.may_start_lane(who="b")
    running[0] = 0
    assert fb_limits.may_start_lane(who="b"), "a second free slot sat idle"

    # a rota that stopped asking does not hold the queue
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "1")
    monkeypatch.setattr(fb_limits, "_WAITING", {})
    running[0] = 1
    assert not fb_limits.may_start_lane(who="gone quiet")
    running[0] = 0
    monkeypatch.setattr(fb_limits, "WAIT_FORGET_S", -1)
    assert fb_limits.may_start_lane(who="still asking")


def test_the_globe_rota_and_its_idle_frames_ask_the_budget(qapp, monkeypatch,
                                                         tmp_path):
    """The globe rota started a build every time it found a stale product,
    whatever the budget said, and so did its idle time-rail frames: two to
    five lanes at once on a one-slot machine, holding the slot the tropical
    build asked for."""
    import frostbyte_gui as G
    from PyQt6.QtCore import QObject
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    started, asked = [], []
    monkeypatch.setattr(G, "_start_lane",
                        lambda proc, prog, args=None, **k: started.append(args))
    answer = [False]
    monkeypatch.setattr(G, "_may_start_lane",
                        lambda *a, **k: asked.append(k.get("who")) or answer[0])

    class _Switch:
        def isChecked(self):
            return True

    class _Panel:
        globe_auto = _Switch()

        def _checked(self):
            return None

        def globe_frames_wanted(self):
            return (("wind300", "2026091509"),)

    class _Launcher(QObject):
        W = G.WeatherLauncherApp
        _globe_auto_tick = W._globe_auto_tick
        _globe_auto_frames = W._globe_auto_frames
        _globe_loop_frames = W._globe_loop_frames     # the tick asks it first

        def __init__(self):
            super().__init__()
            self._meso = _Panel()
            self._globe_auto_proc = None
            self._globe_frame_proc = None
            self._globe_auto_fail = {}
            self.frames = []

        def _mapwin_globe_product_path(self, sub):
            return None                      # every product is stale

        def _globe_build_watchdog(self, *a):
            pass

        def _mapwin_globe_frame_path(self, sub, stamp):
            return None

        def _mapwin_globe_frame_build(self, sub, stamp, done):
            self.frames.append((sub, stamp))

    app_ = _Launcher()
    app_._globe_auto_tick()
    assert not started, "the globe rota built past a full budget"
    assert asked and asked[-1] == "globe"
    answer[0] = True
    app_._globe_auto_tick()
    assert started, "a free slot did not start the stale product"
    app_._globe_auto_proc = None

    answer[0] = False
    app_._globe_auto_frames(app_._meso)
    assert not app_.frames, "an idle rail frame was built past a full budget"
    answer[0] = True
    app_._globe_auto_frames(app_._meso)
    assert app_.frames == [("wind300", "2026091509")]


# --- a lane's stderr reaches the app's log ---------------------------------

class _Sig:
    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)

    def emit(self, *args):
        for fn in list(self.slots):
            fn(*args)


class _ErrProc:
    """What relay_stderr touches of a QProcess, and nothing else."""

    def __init__(self):
        self.readyReadStandardError = _Sig()
        self.finished = _Sig()
        self._err = b""

    def say(self, data):
        self._err += data
        self.readyReadStandardError.emit()

    def readAllStandardError(self):
        data, self._err = self._err, b""
        return data


def _relayed(capsys):
    return [ln for ln in capsys.readouterr().out.splitlines() if ln]


def test_a_lanes_stderr_reaches_the_log_line_by_line(capsys):
    """The globe's imagery builders say on stderr why a tile was not made,
    and nothing read it: 0.6.2's first launch on the Windows-on-ARM runner sat
    out the whole world-base leash with no word of why. A read can land
    mid-line and Windows ends lines with CRLF; the last line may have no
    newline at all."""
    p = _ErrProc()
    fb_limits.relay_stderr(p, "sat-globe warm")
    p.say(b"INFO prewarm: level 0 (6 px/deg) \xe2\x80\x94 0 ne")
    p.say(b"w tiles\r\nWARNING focus tile tile_imgsw_1_3_0 is missing meteo")
    p.say(b"sat-9, which the world has\r\nlast line, no newline")
    assert _relayed(capsys) == [
        "[sat-globe warm +0s] INFO prewarm: level 0 (6 px/deg) — 0 new tiles",
        "[sat-globe warm +0s] WARNING focus tile tile_imgsw_1_3_0 is missing "
        "meteosat-9, which the world has"]
    p.finished.emit(0, 0)
    assert _relayed(capsys) == ["[sat-globe warm +0s] last line, no newline"]


def test_a_quiet_relay_keeps_the_warnings_and_drops_the_routine(capsys):
    """The sky fetch runs every few minutes; its INFO narration would bury
    the log, its warnings and tracebacks are the point."""
    p = _ErrProc()
    fb_limits.relay_stderr(p, "sat-globe sky", quiet=True)
    p.say(b"INFO world pass: 5 birds\n"
          b"2026-09-29 10:19:49,912 INFO fb_meteogram_web written\n"
          b"DEBUG nothing\n"
          b"WARNING EUMETView did not answer inside the budget\n"
          b"Traceback (most recent call last):\n"
          b'  File "x.py", line 1, in <module>\n'
          b"ValueError: boom\n"
          b"ERROR the pass failed\n")
    got = [ln.split("] ", 1)[1] for ln in _relayed(capsys)]
    assert got == ["WARNING EUMETView did not answer inside the budget",
                   "Traceback (most recent call last):",
                   '  File "x.py", line 1, in <module>',
                   "ValueError: boom",
                   "ERROR the pass failed"]


def test_a_relay_stops_at_its_cap_and_says_how_much_it_left_out(capsys):
    p = _ErrProc()
    fb_limits.relay_stderr(p, "t", cap=3)
    p.say(b"".join(b"WARNING %d\n" % i for i in range(10)))
    assert len(_relayed(capsys)) == 3
    p.finished.emit(0, 0)
    assert _relayed(capsys) == ["[t] ... and 7 more line(s) not shown"]


def test_a_stand_in_with_no_stderr_is_left_alone():
    fb_limits.relay_stderr(object(), "t")          # no signals: no error


def test_a_real_lanes_stderr_is_relayed(qapp, capsys):
    """The Qt signatures: readyReadStandardError carries nothing, finished
    carries (code, status). waitForFinished delivers both."""
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    fb_limits.relay_stderr(proc, "lane", quiet=True)
    proc.start(sys.executable, ["-c", "import sys; sys.stderr.write("
                                "'INFO skip me\\nWARNING keep me\\nno newline')"])
    assert proc.waitForFinished(30000)
    qapp.processEvents()
    got = [ln.split("] ", 1)[1] for ln in _relayed(capsys)]
    assert got == ["WARNING keep me", "no newline"]


def test_every_globe_builder_launch_relays_its_stderr():
    """Reads the launcher's source, against this file's habit, because each
    launch site needs a whole launcher to reach and the rule is about the
    SITES: any function in frostbyte_gui that starts fb_globe_overlays as a
    lane relays that lane's stderr, so a new one cannot quietly drop it."""
    import ast
    src = open(os.path.join(_fb_root, "frostbyte_gui.py"), encoding="utf-8").read()
    sites = []
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = ast.get_source_segment(src, node) or ""
        if '__import__("fb_globe_overlays").__file__' not in body \
                or "_start_lane(" not in body:
            continue
        inner = [n for n in ast.walk(node)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n is not node]
        if any('__import__("fb_globe_overlays")' in (ast.get_source_segment(src, n) or "")
               for n in inner):
            continue                    # the launch is in a nested function
        sites.append((node.name, "_relay_stderr(" in body))
    assert len(sites) >= 4, sites
    assert all(ok for _name, ok in sites), [n for n, ok in sites if not ok]


# ---------------------------------------------------------------------------
# 2026-10-02 — a lane's cap followed total RAM, not what was free
# ---------------------------------------------------------------------------
def test_a_lanes_cap_follows_free_memory(monkeypatch):
    monkeypatch.setattr(fb_limits, "_total_ram_gb", lambda: 46.0)
    monkeypatch.setattr(fb_limits, "LANE_HEADROOM_GB", 2.0)
    monkeypatch.setattr(fb_limits, "_avail_ram_gb", lambda: 40.0)
    assert fb_limits.default_limits()["MemoryMax"] == "37.7G", "plenty free: 82% of RAM"
    monkeypatch.setattr(fb_limits, "_avail_ram_gb", lambda: 10.0)
    assert fb_limits.default_limits()["MemoryMax"] == "8.0G", "tight: what is free, less headroom"
    monkeypatch.setattr(fb_limits, "_avail_ram_gb", lambda: 2.0)
    assert fb_limits.default_limits()["MemoryMax"] == "3.0G", "the floor"
    monkeypatch.setattr(fb_limits, "_avail_ram_gb", lambda: None)
    assert fb_limits.default_limits()["MemoryMax"] == "37.7G", "unknown: the old rule"

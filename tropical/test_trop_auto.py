"""test_trop_auto.py — the Tropical tab's background build schedule.

The thing under test is a decision, not a render: given what is alive, what is
already on disk, and what was tried recently, WHICH product should be built
next and which should be left alone. The expensive half (running it) is four
short methods on the window; the judgment is all here, which is why this file
needs no Qt for most of what it covers.

The test that matters most is test_a_restart_does_not_rebuild_what_was_tried:
Evan relaunches the dev tree constantly, and a schedule that restarts its whole
worldwide queue on every launch is not a feature, it is a background job that
never finishes and (on the discussion row) a bill that never stops.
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
import json
import os
import sys
import time

import pytest

import fb_trop_auto as T


# Every script the planner can ask for, present. Tests that care about a
# missing one shadow this.
SCRIPTS = {
    "trop_atl": "tropical_atl.py", "trop_epac": "tropical_epac.py",
    "trop_wpac": "tropical_wpac.py", "tc_diag": "tc_diagnostics.py",
    "tc_discussion": "tc_discussion.py", "tc_recon": "tc_recon.py",
    "tc_ace": "tc_ace.py", "trop_outlook": "tropical_outlook_atl.py",
    "trop_outlook_epac": "tropical_outlook_epac.py",
    "trop_outlook_wpac": "tropical_outlook_wpac.py",
    "atl_shear": "tropical_shear_atl.py",
    "epac_shear": "tropical_shear_epac.py",
    "wpac_shear": "tropical_shear_wpac.py",
    "atl_sst_currents": "atl_sst_currents.py",
    "epac_sst_currents": "epac_sst_currents.py",
    "wpac_sst_currents": "wpac_sst_currents.py",
    "gfswave_maps": "gfswave_maps.py",
}

NOW = 1_780_000_000.0          # a fixed clock, so nothing here is flaky


def _script_for(key):
    """The lookup plan() is handed, as an absolute path — key_for_command
    reads the basename, so these must be the real script names."""
    name = SCRIPTS.get(key)
    return _fb_sources.source(name[:-3]) if name else None


@pytest.fixture
def empty_tree(tmp_path):
    """An output root with nothing in it: every job is overdue."""
    root = tmp_path / "output"
    root.mkdir()
    return str(root)


@pytest.fixture
def led(tmp_path):
    return T.Ledger(str(tmp_path / "trop_auto.json"))


def plan(storms, root, ledger=None, **kw):
    # Every row, the on-request discussion included, so the discussion's own
    # scheduling rules stay pinned. That the DEFAULT leaves it out is pinned
    # by test_the_default_rota_never_queues_a_discussion.
    kw.setdefault("rows", tuple(T.ALL_ROWS) + tuple(T.BASIN_ROWS))
    kw.setdefault("ai_ok", True)
    kw.setdefault("now", NOW)
    return T.plan(storms, _script_for, python="python3", root=root,
                  ledger=ledger, **kw)


def keys(jobs):
    return [j.key for j in jobs]


def touch(root, relpath, age_s=0.0):
    """Write a file under the output root, aged `age_s` seconds."""
    path = os.path.join(root, relpath)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x")
    os.utime(path, (NOW - age_s, NOW - age_s))
    return path


# --------------------------------------------------------------------------
# reading the feeds
# --------------------------------------------------------------------------
def test_both_feed_shapes_normalize_to_one():
    """tc_discussion returns 'AL052026'/vmax_kt, sat_tcweb returns
    'wp212026'/vmax, and invest ids can carry a suffix. All three are the same
    storm list once normalized."""
    got = T.normalize_storms([
        {"id": "AL052026", "name": "Five", "vmax_kt": 30},
        {"id": "wp212026", "name": "etau", "vmax": 45},
        {"id": "al972026invest", "name": "invest", "vmax": 25},
        {"id": "not-a-storm", "name": "junk"},
        "not even a dict",
    ])
    assert [r[0] for r in got] == ["WP212026", "AL052026", "AL972026"], \
        "ids must be uppercased, suffixes trimmed, junk dropped, and the "\
        "list ordered strongest-first"
    assert got[0][1] == "ETAU", "names are normalized too"


def test_a_storm_in_both_feeds_is_planned_once():
    """NHC and the NRL worldwide list overlap on the Atlantic. A storm listed
    twice must not get two of every product."""
    got = T.normalize_storms([{"id": "AL052026", "name": "FIVE", "vmax_kt": 30},
                              {"id": "al052026", "name": "Five", "vmax": 30}])
    assert [r[0] for r in got] == ["AL052026"]


def test_a_named_storm_outranks_a_stronger_invest():
    """The tab aims itself at strongest(), and half its rows have nothing to
    say about an invest — there is no official forecast to reason about. A
    60-kt invest must not displace a 30-kt named storm."""
    storms = T.normalize_storms([{"id": "AL972026", "name": "INVEST", "vmax": 60},
                                 {"id": "AL052026", "name": "FIVE", "vmax": 30}])
    assert storms[0][0] == "AL972026", "raw order is by intensity"
    assert T.strongest(storms)[0] == "AL052026", \
        "but the thing the tab aims at must be the named storm"


def test_strongest_falls_back_to_an_invest_when_that_is_all_there_is():
    storms = T.normalize_storms([{"id": "AL972026", "name": "INVEST", "vmax": 25}])
    assert T.strongest(storms)[0] == "AL972026"
    assert T.strongest([]) is None


# --------------------------------------------------------------------------
# what the plan covers
# --------------------------------------------------------------------------
def test_every_live_storm_and_every_standing_basin_is_covered(empty_tree):
    storms = [{"id": "AL052026", "name": "FIVE", "vmax_kt": 30},
              {"id": "WP212026", "name": "ETAU", "vmax_kt": 45}]
    got = keys(plan(storms, empty_tree))
    for sid in ("AL052026", "WP212026"):
        assert f"track:{sid}" in got
        assert f"diag:{sid}" in got
        assert f"discussion:{sid}" in got
    # Standing basins get their environment whether or not anything is alive
    # in them -- an outlook is how you see the storm that has not formed yet.
    for basin in T.STANDING_BASINS:
        for row in ("outlook", "shear", "sst", "waves", "ace"):
            assert f"{row}:{basin}" in got, f"{row}:{basin} missing"


def test_the_heavy_rows_are_left_out(empty_tree):
    """Meso Model is a GRIB download per storm per cycle and Bathymetry has no
    default location — neither is something to run unasked."""
    got = keys(plan([{"id": "AL052026", "name": "FIVE"}], empty_tree))
    assert not any(k.startswith(("meso:", "bathy:")) for k in got)
    assert set(T.STORM_ROWS).isdisjoint({"meso", "bathymetry"})


def test_the_default_rota_never_queues_a_discussion(empty_tree):
    """Each discussion loads the local LLM (~15-18 GB); a rota full of them
    held it resident and put the idle app near 30 GB. The GUI calls plan()
    without `rows`, so the default is what keeps it out."""
    storms = [{"id": "AL052026", "name": "FIVE", "vmax_kt": 90},
              {"id": "WP252026", "name": "SURIGAE", "vmax_kt": 45}]
    got = keys(T.plan(storms, _script_for, python="python3", root=empty_tree,
                      ai_ok=True, now=NOW, include_fresh=True))
    assert not any(k.startswith("discussion:") for k in got)
    assert "track:AL052026" in got, "the rest of the rota still runs"
    assert "discussion" not in T.STORM_ROWS
    assert "discussion" in T.ON_REQUEST_ROWS


def test_recon_is_nhc_only_and_discussion_skips_invests(empty_tree):
    """Two feed-shaped facts the rows themselves enforce: the HDOB archive
    does not cover the JTWC basins, and an invest has no official forecast for
    a discussion to be about."""
    storms = [{"id": "AL052026", "name": "FIVE"},       # NHC, named
              {"id": "AL972026", "name": "INVEST"},     # NHC, invest
              {"id": "WP212026", "name": "ETAU"}]       # JTWC, named
    got = keys(plan(storms, empty_tree))
    assert "recon:AL052026" in got
    assert "recon:WP212026" not in got, "JTWC basins have no recon feed"
    assert "discussion:AL052026" in got
    assert "discussion:AL972026" not in got, "invests get no discussion"
    assert "track:AL972026" in got, "an invest still gets its tracker"


def test_no_key_means_no_discussion_queued(empty_tree):
    """Queueing a paid AI run on an install with no engine configured just
    burns a subprocess to print an error."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    assert any(k.startswith("discussion:")
               for k in keys(plan(storms, empty_tree, ai_ok=True)))
    assert not any(k.startswith("discussion:")
                   for k in keys(plan(storms, empty_tree, ai_ok=False)))


def test_a_basin_with_a_storm_in_it_joins_the_standing_three(empty_tree):
    """A South Indian Ocean cyclone brings its own basin's ACE along, even
    though SH has no outlook/shear/SST product of its own to bring."""
    got = keys(plan([{"id": "SH112026", "name": "GITA"}], empty_tree))
    assert "ace:SH" in got
    assert "outlook:SH" not in got, "there is no S. Hemisphere outlook script"
    assert "ace:AL" in got, "the standing basins are still covered"


def test_a_missing_script_queues_nothing(empty_tree):
    """A partial install must drop the row, not queue a run that cannot
    start."""
    got = T.plan([{"id": "AL052026", "name": "FIVE"}],
                 {}.get, python="python3", root=empty_tree, now=NOW)
    assert got == []


def test_the_strongest_storms_products_are_queued_first(empty_tree):
    """Whatever the tab is aimed at is what should exist first."""
    storms = [{"id": "AL052026", "name": "FIVE", "vmax_kt": 30},
              {"id": "WP212026", "name": "ETAU", "vmax_kt": 95}]
    got = keys(plan(storms, empty_tree))
    assert got[0] == "track:WP212026"
    assert got.index("track:WP212026") < got.index("track:AL052026")
    assert got.index("diag:WP212026") < got.index("track:AL052026"), \
        "every row of the storm you are looking at comes before the next storm"
    # Basin environment is worth having, but after the live systems. (Keys
    # ending in a full ATCF id are the per-storm ones; "shear:WP" is a basin.)
    storm_jobs = [k for k in got if k.split(":")[1][-4:].isdigit()]
    assert max(got.index(k) for k in storm_jobs) < got.index("outlook:AL")


def test_the_argv_is_what_the_generate_button_would_have_run(empty_tree):
    """The auto-build must not invent a different command line from the one
    the row runs by hand, or the two produce different files."""
    jobs = {j.key: j for j in plan([{"id": "AL052026", "name": "FIVE"}],
                                   empty_tree)}

    def tail(key, n=None):
        """argv past the interpreter, with the script as its bare name. The
        script is an absolute path (the GUI passes one too, and so does
        SCRIPT_FILES); every comparison downstream of here -- key_for_command,
        the chart epochs, the fan keys -- reads its basename, so this does."""
        argv = jobs[key].argv
        out = [os.path.basename(argv[1])] + list(argv[2:])
        return out[:n] if n else out

    assert tail("track:AL052026") == [
        "tropical_atl.py", "spaghetti_atl", "AL052026", "false"]
    assert tail("diag:AL052026") == [
        "tc_diagnostics.py", "shear", "AL052026"]
    assert tail("discussion:AL052026") == [
        "tc_discussion.py", "AL052026"]
    assert tail("recon:AL052026", 3) == [
        "tc_recon.py", "plot", "--basin"]
    assert "atl" in jobs["recon:AL052026"].argv
    assert tail("ace:AL") == ["tc_ace.py", "season", "AL"]


def test_cp_rides_the_epac_scripts(empty_tree):
    """NHC's Central Pacific shares the E. Pacific plumbing, exactly as the
    GUI's own handlers route it."""
    jobs = {j.key: j for j in plan([{"id": "CP012026", "name": "IONA"}],
                                   empty_tree)}
    assert os.path.basename(jobs["track:CP012026"].argv[1]) == "tropical_epac.py"
    assert "spaghetti_epac" in jobs["track:CP012026"].argv
    assert "recon:CP012026" in jobs, "CP is an NHC basin, so recon applies"


# --------------------------------------------------------------------------
# freshness: the output tree
# --------------------------------------------------------------------------
def test_a_fresh_product_on_disk_is_not_rebuilt(empty_tree):
    """Whoever rendered it. The watch scripts and a hand click write to the
    same tree, so a cone from twenty minutes ago is a current cone and the
    schedule must leave it alone."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    assert "track:AL052026" in keys(plan(storms, empty_tree))
    touch(empty_tree,
          "tropical_atl/20260831/AL052026_multi-model_consensus_cone_0831_1606.png",
          age_s=20 * 60)
    assert "track:AL052026" not in keys(plan(storms, empty_tree)), \
        "a 20-minute-old tracker product must suppress the rebuild"


def test_a_stale_product_is_rebuilt(empty_tree):
    """The other half of the same rule: past the advisory cycle it is worth
    the minute it costs."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    touch(empty_tree, "tropical_atl/20260831/AL052026_multi-model_consensus_cone_0831_1606.png",
          age_s=T.REFRESH_TRACK_S + 600)
    assert "track:AL052026" in keys(plan(storms, empty_tree))


def test_another_storms_file_does_not_count_as_this_ones(empty_tree):
    storms = [{"id": "AL052026", "name": "FIVE"}]
    touch(empty_tree, "tropical_atl/20260831/AL062026_nhc_cone_forecast_x.png")
    assert "track:AL052026" in keys(plan(storms, empty_tree))


def test_include_fresh_returns_the_whole_rota(empty_tree):
    """What a 'build everything now' path wants: the schedule with both
    brakes off."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    touch(empty_tree, "tropical_atl/20260831/AL052026_multi-model_consensus_cone_0831_1606.png")
    assert "track:AL052026" not in keys(plan(storms, empty_tree))
    assert "track:AL052026" in keys(plan(storms, empty_tree,
                                         include_fresh=True))


# --------------------------------------------------------------------------
# freshness: the attempt ledger
# --------------------------------------------------------------------------
def test_a_restart_does_not_rebuild_what_was_tried(empty_tree, tmp_path):
    """THE point of the ledger.

    Aircraft Recon on a storm no plane has flown renders nothing and exits 0.
    On an mtime-only rule that is indistinguishable from 'never built', so it
    re-flies on every launch — forever, in a tree that gets relaunched twenty
    times an hour. The attempt is remembered on disk, so the second launch
    knows.
    """
    storms = [{"id": "AL052026", "name": "FIVE"}]
    path = str(tmp_path / "led.json")

    first = T.Ledger(path)
    assert "recon:AL052026" in keys(plan(storms, empty_tree, first))
    first.record("recon:AL052026", ok=True, now=NOW - 60)

    # A whole new process: nothing in memory, only the file.
    second = T.Ledger(path)
    assert "recon:AL052026" not in keys(plan(storms, empty_tree, second)), \
        "a product tried a minute ago must not be re-tried after a restart"


def test_a_failed_attempt_retries_sooner_than_a_good_one(empty_tree, led):
    """A dropped connection should cost one cycle, not half a day — but still
    long enough that relaunching the GUI does not re-fire it."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    led.record("discussion:AL052026", ok=False, now=NOW - 60)
    assert "discussion:AL052026" not in keys(plan(storms, empty_tree, led))
    # Past the fail leash, but nowhere near the discussion's own 12 hours.
    late = plan(storms, empty_tree, led, now=NOW + T.RETRY_FAIL_S + 60)
    assert "discussion:AL052026" in keys(late)

    led.record("discussion:AL052026", ok=True, now=NOW - 60)
    still = plan(storms, empty_tree, led, now=NOW + T.RETRY_FAIL_S + 60)
    assert "discussion:AL052026" not in keys(still), \
        "a SUCCESSFUL discussion is held for its own refresh window"


def test_the_paid_row_is_held_the_longest(empty_tree, led):
    """The discussion costs money per run. It must not ride the tracker's
    three-hour cycle."""
    assert T.REFRESH_DISCUSSION_S > T.REFRESH_TRACK_S
    storms = [{"id": "AL052026", "name": "FIVE"}]
    led.record("discussion:AL052026", ok=True, now=NOW - 60)
    led.record("track:AL052026", ok=True, now=NOW - 60)
    later = plan(storms, empty_tree, led,
                 now=NOW + T.REFRESH_TRACK_S + 600)
    got = keys(later)
    assert "track:AL052026" in got
    assert "discussion:AL052026" not in got


def test_a_clock_that_ran_backwards_does_not_freeze_a_key(empty_tree, led):
    """A ledger stamped in the future (a copied tree, a clock correction)
    would otherwise hold its keys for as long as the skew lasts."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    led.record("track:AL052026", ok=True, now=NOW + 90 * 86400)
    assert "track:AL052026" in keys(plan(storms, empty_tree, led))


def test_a_corrupt_ledger_reads_as_an_empty_one(tmp_path):
    """Losing the record costs one extra round of builds. Refusing to start
    over it would cost the whole feature."""
    path = tmp_path / "led.json"
    path.write_text("{not json at all")
    assert T.Ledger(str(path)).entries == {}
    path.write_text(json.dumps({"keys": "nope"}))
    assert T.Ledger(str(path)).entries == {}


def test_the_ledger_write_is_atomic(tmp_path, led):
    """Closing the app mid-write must not leave a half-file that reads as no
    ledger at all."""
    led.record("track:AL052026", ok=True, now=NOW)
    assert not os.path.exists(led.path + ".tmp")
    assert T.Ledger(led.path).entries["track:AL052026"]["ok"] is True


def test_prune_forgets_last_season_but_keeps_a_storm_that_went_quiet(led):
    """A storm can weaken below warning criteria and come back; a storm from
    July cannot. Two weeks separates them."""
    led.record("track:AL012025", ok=True, now=NOW - 400 * 86400)   # last year
    led.record("track:AL042026", ok=True, now=NOW - 3 * 86400)     # last week
    led.record("track:AL052026", ok=True, now=NOW - 60)            # alive
    led.prune(["track:AL052026"], now=NOW)
    assert "track:AL052026" in led.entries, "still planned for"
    assert "track:AL042026" in led.entries, "went quiet three days ago"
    assert "track:AL012025" not in led.entries, "last season"


def test_forget_clears_the_hold(empty_tree, led):
    """What a 'rebuild everything now' path uses instead of reaching into the
    file."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    led.record("track:AL052026", ok=True, now=NOW - 60)
    assert "track:AL052026" not in keys(plan(storms, empty_tree, led))
    led.forget()
    assert "track:AL052026" in keys(plan(storms, empty_tree, led))


def test_a_fresh_file_beats_an_absent_ledger_entry(empty_tree, led):
    """The two brakes are independent, and either one holds. A cone rendered
    by the watch script — which never touches this ledger — still counts."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    touch(empty_tree, "tropical_atl/20260831/AL052026_multi-model_consensus_cone_0831_1606.png",
          age_s=60)
    assert led.entries == {}
    assert "track:AL052026" not in keys(plan(storms, empty_tree, led))


def test_half_a_suite_left_by_a_failed_build_does_not_hold_it(empty_tree, led):
    """The tracker saves its model-track PNG ten minutes in and its cone
    last. Killed or dead in between, that first PNG matched the globs and
    held the job for three hours, so the tab showed a suite with no cone.
    A file the failed attempt left is no proof; the fail leash decides."""
    storms = [{"id": "WP242026", "name": "TWENTYFOUR"}]
    touch(empty_tree, "tropical_wpac/20260916/WP242026_model_track_guidance.png",
          age_s=600)
    led.record("track:WP242026", ok=False, now=NOW - 300)   # killed after it
    assert "track:WP242026" not in keys(plan(storms, empty_tree, led)), (
        "still inside the fail leash")
    late = plan(storms, empty_tree, led, now=NOW + T.RETRY_FAIL_S)
    assert "track:WP242026" in keys(late), (
        "the leftover PNG held the job past the fail leash")


def test_a_file_newer_than_the_failure_still_holds_the_job(empty_tree, led):
    """A suite the watch script (or a hand run) finished after the auto-build
    failed is a real product."""
    storms = [{"id": "WP242026", "name": "TWENTYFOUR"}]
    led.record("track:WP242026", ok=False, now=NOW - 900)
    touch(empty_tree, "tropical_wpac/20260916/WP242026_jtwc_cone.png",
          age_s=600)
    touch(empty_tree, "tropical_wpac/20260916/WP242026_model_track_guidance.png",
          age_s=600)
    late = plan(storms, empty_tree, led, now=NOW + T.RETRY_FAIL_S)
    assert "track:WP242026" not in keys(late)
    led.record("track:WP242026", ok=True, now=NOW - 300)
    assert "track:WP242026" not in keys(
        plan(storms, empty_tree, led, now=NOW + T.RETRY_FAIL_S))


# --------------------------------------------------------------------------
# odds and ends
# --------------------------------------------------------------------------
def test_nothing_alive_still_plans_the_basins(empty_tree):
    """Out of season the tab is not empty: the genesis outlooks and the ocean
    are still worth having."""
    got = keys(plan([], empty_tree))
    assert got, "an empty storm list must not mean an empty schedule"
    assert all(":" in k and k.split(":")[1] in
               ("AL", "EP", "WP") for k in got)


def test_summarize_counts_by_row(empty_tree):
    jobs = plan([{"id": "AL052026", "name": "FIVE"}], empty_tree)
    line = T.summarize(jobs)
    assert line.startswith(f"{len(jobs)} to build")
    assert "track" in line
    assert T.summarize([]) == ""


def test_the_plan_is_stable_when_nothing_changes(empty_tree, led):
    """Two ticks a second apart must agree about what to do next, or the
    runner thrashes between products."""
    storms = [{"id": "AL052026", "name": "FIVE"}]
    a = keys(plan(storms, empty_tree, led))
    b = keys(plan(storms, empty_tree, led, now=NOW + 1))
    assert a == b


def test_planning_does_not_touch_the_real_output_tree(empty_tree, monkeypatch):
    """A test run must never render, glob or create anything under the user's
    actual output root."""
    calls = []
    monkeypatch.setattr(T, "output_root", lambda: calls.append(1) or "/nope")
    plan([{"id": "AL052026", "name": "FIVE"}], empty_tree)
    assert not calls, "an explicit root must be used verbatim"


# --------------------------------------------------------------------------
# the runner — the four window methods that turn a plan into subprocesses
# --------------------------------------------------------------------------
# These test the RUNNING, not the deciding: that a build is banked before it
# starts, that the queue keeps draining, and that the teardown paths survive
# the app being closed underneath them. The plan itself is stubbed, because
# what to build is covered above and a real plan would need a real tree.

class _Box:
    def __init__(self, on=True):
        self._on = on

    def isChecked(self):
        return self._on

    def setChecked(self, on):
        self._on = bool(on)


class _Lbl:
    def __init__(self):
        self.text = ""

    def setText(self, t):
        self.text = t


class _Entry:
    def __init__(self, t=""):
        self._t = t

    def text(self):
        return self._t


class _Proc:
    """A QProcess that records instead of forking."""
    started = None
    killed = False
    disconnected = False
    # The tick asks for QProcess.ProcessChannelMode.MergedChannels by name.
    ProcessChannelMode = type("_M", (), {"MergedChannels": "merged"})

    def __init__(self, _parent=None):
        self.args = None
        self.mode = None
        self.out = b""

    def setWorkingDirectory(self, d):
        self.cwd = d

    def setProcessChannelMode(self, m):
        self.mode = m

    def setProcessEnvironment(self, env):
        # fb_limits.start_lane sets the child's env here, which is the only
        # place a lane's Saved look can be read back from.
        self.env = env

    def readAllStandardOutput(self):
        buf, self.out = self.out, b""
        return buf

    @property
    def readyReadStandardOutput(self):
        proc = self

        class _Sig:
            @staticmethod
            def connect(fn):
                proc._on_read = fn
        return _Sig

    def emit_output(self, text):
        """Stand in for the child writing a chunk to stdout."""
        self.out = text.encode()
        self._on_read()

    @property
    def finished(self):
        proc = self

        class _Sig:
            @staticmethod
            def connect(fn):
                proc._on_done = fn

            @staticmethod
            def disconnect():
                proc.disconnected = True
        return _Sig

    def start(self, exe, args):
        self.args = [exe] + list(args)
        type(self).started = self.args

    def kill(self):
        self.killed = True

    def waitForFinished(self, _ms=0):
        return True

    def deleteLater(self):
        pass


@pytest.fixture
def win(tmp_path, monkeypatch):
    """A stand-in carrying the real methods but none of Qt's window."""
    import PyQt6.QtCore
    import frostbyte_gui as G

    class _Win:
        pass

    for name in ("_trop_auto_tick", "_trop_auto_done", "_trop_auto_toggled",
                 "_trop_auto_say", "_trop_auto_ledger", "_trop_auto_output",
                 "_trop_auto_credit", "_trop_auto_credit_command",
                 "_trop_auto_book_killed", "_saved_look_env"):
        setattr(_Win, name, getattr(G.WeatherLauncherApp, name))
    # Rebound as a staticmethod, which is what it is on the real class —
    # plain setattr would hand it `self` as the storm id.
    _Win._normalize_storm_id = staticmethod(
        G.WeatherLauncherApp._normalize_storm_id)

    w = _Win()
    # The rota's lane takes the Saved look, so the stand-in has to be able to
    # answer for it the way the launcher does.
    w._look = "tv"
    w.saved_look = lambda: w._look
    w.trop_auto = _Box()
    w.trop_auto_status = _Lbl()
    w.trop_storm_id = _Entry("AL052026")
    w._storm_made = ("AL052026", "FIVE", [])
    w._trop_auto_led = T.Ledger(str(tmp_path / "led.json"))
    # A storm list already in hand, so a tick about BUILDING does not go
    # looking for one. The `fetching` fixture below unstubs this.
    w._trop_auto_storms = []
    w._trop_auto_storms_at = time.time()
    w.fetches = []
    w._trop_auto_fetch_storms = lambda: w.fetches.append(1)
    w.said = []
    w._trop_auto_log = lambda msg, warn=False: w.said.append(msg)
    w.refreshed = []
    w._refresh_storm_products_btn = lambda *a, **k: w.refreshed.append(a)
    w.later = []
    # Both timers the methods reach for, defanged: singleShot outside an event
    # loop is a no-op at best, and the point is only that it was asked for.
    monkeypatch.setattr(G, "QTimer", type("_T", (), {
        "singleShot": staticmethod(lambda ms, fn: w.later.append((ms, fn)))}))
    monkeypatch.setattr(PyQt6.QtCore, "QProcess", _Proc)
    _Proc.started = None
    return w


def _job(key="track:AL052026"):
    return T.Job(key, "Storm tracker · FIVE (AL052026)", "track",
                 ["python3", "tropical_atl.py", "spaghetti_atl",
                  "AL052026", "false"], [], T.REFRESH_TRACK_S, 1)


def test_the_attempt_is_banked_before_the_build_starts(win):
    """Close the app four minutes into a spaghetti build and the record has to
    already exist, or that job is unfinished business at every launch forever.
    Banked as FAILED, so an interrupted build waits out the short leash rather
    than the full refresh window."""
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    ent = T.Ledger(win._trop_auto_led.path).entries["track:AL052026"]
    assert ent["ok"] is False, "banked, and banked as not-yet-succeeded"
    assert _Proc.started[1:] == ["tropical_atl.py", "spaghetti_atl",
                                 "AL052026", "false"]


def test_a_finished_build_is_promoted_to_a_success(win):
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    win._trop_auto_done("track:AL052026", 0)
    assert T.Ledger(win._trop_auto_led.path).entries["track:AL052026"]["ok"]
    assert win.refreshed, "the 'Open N made' count must follow the build"
    assert win.later, "and the next job must be pulled straight away"


def test_a_failed_build_stays_a_failure(win):
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    win._trop_auto_done("track:AL052026", 3)
    assert not T.Ledger(win._trop_auto_led.path).entries["track:AL052026"]["ok"]


def _recon_job(sid="AL982026"):
    """Built with the same two windows the planner gives the row, so a test
    that leans on the hold is testing what actually ships."""
    return T.Job(f"recon:{sid}", f"Aircraft recon · INVEST ({sid})", "recon",
                 ["python3", "tc_recon.py", "plot", "--basin", "atl",
                  "--product", "live", "--storm", sid], [], T.REFRESH_RECON_S, 5,
                 nothing_refresh_s=T.REFRESH_RECON_NOTHING_S)


def test_a_storm_no_aircraft_has_flown_is_not_a_failure(win):
    """tc_recon says "no missions found" with its own exit code. Booked as a
    failure (it used to exit 1), every unflown storm -- most East Pacific
    storms and every NHC invest -- re-listed the HDOB archive every 45
    minutes and put "failed Aircraft recon" on the tab each time."""
    import tc_recon
    assert tc_recon.EXIT_NO_FLIGHTS == T.EXIT_NOTHING, (
        "the planner and the script must agree on what 'nothing' is")
    win._trop_auto_plan = lambda **k: [_recon_job()]
    win._trop_auto_tick()
    win._trop_auto_done("recon:AL982026", tc_recon.EXIT_NO_FLIGHTS)
    led = T.Ledger(win._trop_auto_led.path)
    assert led.entries["recon:AL982026"]["ok"] is True
    t = led.entries["recon:AL982026"]["t"]
    assert led.held_until(_recon_job(), t) == t + T.REFRESH_RECON_NOTHING_S, (
        "held for the unflown window, not the fail leash and not the short "
        "on-station window")
    assert "failed" not in win.trop_auto_status.text
    assert "nothing to make" in win.trop_auto_status.text
    assert not any("✘" in m or "failed" in m for m in win.said), win.said


def test_a_flown_storm_is_followed_at_hdob_speed(win):
    """The bug this window exists for. Recon used to ride REFRESH_DIAG_S, the
    shear diagnostic's six hours -- but a shear map is rebuilt from a model
    cycle that is only reissued every six hours, while an aircraft on station
    transmits a fresh HDOB set every ten minutes and each one EXTENDS the
    mission already on screen. Live on POLO 2026-09-22 that meant the plot in
    the tab was drawn from HDOB 16 (through 1816Z) while NOAA3 was
    transmitting HDOB 42 (through 2246Z): four and a half hours of the sortie
    missing, including every eyewall pass and the 889-hPa fix, against a
    ~5-second rebuild.
    """
    import tc_recon
    win._trop_auto_plan = lambda **k: [_recon_job()]
    win._trop_auto_tick()
    win._trop_auto_done("recon:AL982026", 0)          # a mission WAS plotted
    led = T.Ledger(win._trop_auto_led.path)
    ent = led.entries["recon:AL982026"]
    assert ent["ok"] is True
    assert not ent.get("nothing"), "a built plot is not 'nothing to make'"
    t = ent["t"]
    assert led.held_until(_recon_job(), t) == t + T.REFRESH_RECON_S, (
        "a storm being flown is followed on the short window")
    assert T.REFRESH_RECON_S <= 30 * 60, (
        "HDOB lands every 10 minutes; a window past ~30 min shows a stale pass")


def test_the_two_recon_windows_come_off_the_ledger_not_the_job(win):
    """Both outcomes are ok=True and both use the same Job, so the ledger
    entry is the only thing that can tell them apart. An entry written before
    this split (no 'nothing' key) reads back as the plain success it was."""
    job = _recon_job()
    led = T.Ledger(win._trop_auto_led.path)
    led.record("recon:AL982026", ok=True, now=NOW, nothing=True)
    assert led.held_until(job, NOW) == NOW + T.REFRESH_RECON_NOTHING_S
    led.record("recon:AL982026", ok=True, now=NOW, nothing=False)
    assert led.held_until(job, NOW) == NOW + T.REFRESH_RECON_S
    assert "nothing" not in led.entries["recon:AL982026"], (
        "the flag is only written when true, so old ledgers still read")
    led.record("recon:AL982026", ok=False, now=NOW, nothing=True)
    assert led.held_until(job, NOW) == NOW + T.RETRY_FAIL_S, (
        "a failure is a failure however it was labelled")
    # Every other row has one window, and it is the row's own.
    plain = T.Job("track:AL052026", "t", "track", ["python3", "x.py"], [],
                  T.REFRESH_TRACK_S, 1)
    assert plain.nothing_refresh_s == T.REFRESH_TRACK_S


def test_the_planner_wires_both_recon_windows(empty_tree):
    """The constants only matter if the row the planner builds carries them."""
    jobs = plan([("AL052026", "FIONA", 90)], str(empty_tree), rows=("recon",))
    recon = [j for j in jobs if j.key == "recon:AL052026"]
    assert recon, "an Atlantic storm gets a recon row"
    assert recon[0].refresh_s == T.REFRESH_RECON_S
    assert recon[0].nothing_refresh_s == T.REFRESH_RECON_NOTHING_S


def test_nothing_to_make_is_only_spoken_by_the_rows_that_say_it():
    """tc_discussion exits 3, 4 and 5 for real failures; no other row may
    borrow the recon row's 'nothing flew'."""
    assert T.outcome("recon:AL982026", 0) == "built"
    assert T.outcome("recon:AL982026", T.EXIT_NOTHING) == "nothing"
    assert T.outcome("recon:AL982026", 1) == "failed"
    # diag (the shear trend) and shearfcst speak it too since 2026-09-28, for
    # an invest with no track posted yet -- pinned in test_nothing_to_make.
    for key in ("discussion:AL052026", "track:AL052026", "shear:AL",
                "outlook:AL"):
        assert T.outcome(key, T.EXIT_NOTHING) == "failed", key


@pytest.fixture
def recon(monkeypatch, tmp_path):
    """tc_recon with the archive answered offline."""
    import tc_recon
    monkeypatch.setattr(tc_recon, "CACHE_DIR", str(tmp_path / "recon_cache"))
    monkeypatch.setattr(tc_recon, "_UNREAD", {"listings": set(), "files": 0})
    return tc_recon


def test_recon_exits_nothing_when_the_scan_read_everything(recon, monkeypatch):
    class _Listing:
        status_code = 200
        text = ""                     # an archive with no HDOBs in it

        def raise_for_status(self):
            pass
    monkeypatch.setattr(recon.requests, "get", lambda *a, **k: _Listing())
    code = recon._main(["plot", "--basin", "atl", "--storm", "AL982026",
                        "--no-vdm"])
    assert code == recon.EXIT_NO_FLIGHTS


def test_recon_still_fails_when_the_archive_could_not_be_read(recon,
                                                              monkeypatch):
    """"Nothing flew" and "could not look" are different answers, and only
    the first may hold a storm for six hours."""
    def _down(*a, **k):
        raise recon.requests.ConnectionError("no route to host")
    monkeypatch.setattr(recon.requests, "get", _down)
    code = recon._main(["plot", "--basin", "atl", "--storm", "AL982026",
                        "--no-vdm"])
    assert code == 1


def test_only_one_build_runs_at_a_time(win):
    """Twenty-odd tropical renders fired at once would take the machine down;
    the whole schedule is serial on purpose."""
    win._trop_auto_plan = lambda **k: [_job(), _job("diag:AL052026")]
    win._trop_auto_tick()
    first = _Proc.started
    win._trop_auto_tick()
    assert _Proc.started == first, "a second tick must not start a second build"


def test_the_switch_gates_the_whole_thing(win):
    win.trop_auto = _Box(on=False)
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    assert _Proc.started is None
    assert T.Ledger(win._trop_auto_led.path).entries == {}


def test_turning_it_off_kills_the_build_in_flight(win):
    """A switch that leaves a subprocess running has not turned anything
    off."""
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    proc = win._trop_auto_proc
    win._trop_auto_toggled(False)
    assert proc.killed
    assert proc.disconnected, "disconnect first, or the kill re-enters done()"
    assert win._trop_auto_proc is None


def test_a_build_killed_half_way_is_booked_failed_at_the_kill(win):
    """Booked only at launch, whatever it saved before the kill is newer
    than the failure -- and a file newer than the last failure holds the
    job for its whole refresh window."""
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    win._trop_auto_led.record("track:AL052026", ok=False, now=NOW)  # launch
    before = time.time()
    win._trop_auto_toggled(False)
    ent = T.Ledger(win._trop_auto_led.path).entries["track:AL052026"]
    assert ent["ok"] is False and ent["t"] >= before


def test_an_empty_plan_says_so_and_starts_nothing(win):
    win._trop_auto_plan = lambda **k: []
    win._trop_auto_tick()
    assert _Proc.started is None
    assert win.trop_auto_status.text == "all current"


def test_a_planning_failure_is_survivable(win):
    """A broken feed or an unreadable tree must not take a tick down with
    it."""
    def _boom(**k):
        raise RuntimeError("output tree vanished")
    win._trop_auto_plan = _boom
    win._trop_auto_tick()                       # must not raise
    assert _Proc.started is None


def test_the_teardown_survives_a_dead_process(win):
    """Closing the app mid-build kills the QProcess, and Qt can destroy the
    wrapper before the finished signal drains — the same shutdown race the
    globe refresher hit. deleteLater then raises into the teardown."""
    class _Dead(_Proc):
        def deleteLater(self):
            raise RuntimeError("wrapped C/C++ object has been deleted")
    win._trop_auto_proc = _Dead()
    win._trop_auto_job = _job()
    win._trop_auto_done("track:AL052026", 1)
    assert win._trop_auto_proc is None


def test_the_status_line_names_what_is_building(win):
    win._trop_auto_plan = lambda **k: [_job(), _job("diag:AL052026")]
    win._trop_auto_tick()
    assert "Storm tracker" in win.trop_auto_status.text
    assert "1 to go" in win.trop_auto_status.text


# --------------------------------------------------------------------------
# keeping the storm list current
# --------------------------------------------------------------------------
# The schedule is only as good as its idea of what is alive. Fetched once at
# launch, it would build this morning's storms all day and a feed that was
# down at boot would cost the whole session.

@pytest.fixture
def fetching(win):
    """`win`, plus the two methods that own the storm list and a stubbed
    worker so the feed read is synchronous and offline."""
    import frostbyte_gui as G
    for name in ("_trop_auto_start", "_trop_auto_fetch_storms",
                 "_trop_auto_storms_ready"):
        setattr(type(win), name, getattr(G.WeatherLauncherApp, name))
    # `win` stubs the fetch on the INSTANCE, which would shadow the real
    # method just installed on the class. These tests want the real one.
    del win._trop_auto_fetch_storms
    win.aimed = []
    win._apply_active_storm = lambda sid, name="": win.aimed.append((sid, name))
    win._trop_auto_plan = lambda **k: []
    win.asked = []
    # _run_ai hands work to a thread; here it just records, so a test can
    # decide when (and whether) the feed answers.
    win._run_ai = lambda fn, done: win.asked.append((fn, done))
    win._trop_auto_storms = []
    win._trop_auto_storms_at = 0
    return win


def test_a_storm_that_forms_mid_session_joins_the_schedule(fetching):
    """Leaving the app open all day must not mean building only the storms
    that existed at launch."""
    w = fetching
    w.trop_storm_id = _Entry("")                 # a tab nobody has aimed yet
    w._trop_auto_storms_ready([{"id": "AL052026", "name": "FIVE", "vmax_kt": 30}])
    assert [s[0] for s in w._trop_auto_storms] == ["AL052026"]
    assert w.aimed == [("AL052026", "FIVE")], "an empty tab aims itself"

    # The heartbeat, a full refresh window later.
    w._trop_auto_storms_at = time.time() - T.STORMS_REFRESH_S - 1
    w._trop_auto_tick()
    assert w.asked, "a stale storm list must be refetched"
    w._trop_auto_storms_ready([{"id": "AL052026", "name": "FIVE", "vmax_kt": 30},
                               {"id": "AL062026", "name": "GERT", "vmax_kt": 65}])
    assert [s[0] for s in w._trop_auto_storms] == ["AL062026", "AL052026"]


def test_an_invest_jtwc_has_dropped_gets_no_builds(fetching, monkeypatch):
    """NRL kept IO942026 listed after JTWC's ABIO10 said NONE, and the
    schedule kept building it: a tracker that fetched for minutes and made
    nothing, a shear trend that failed every 45 minutes."""
    import fb_storm_globe as SG
    import test_jtwc_stwa as J
    w = fetching
    monkeypatch.setattr(SG, "active_systems", lambda **k: [
        {"id": "WP242026", "name": "DUJUAN", "basin": "WP", "invest": False,
         "vmax": 50},
        {"id": "IO942026", "name": "INVEST", "basin": "IO", "invest": True,
         "lon": 65.0, "vmax": 25, "born": "2026-09-15T00:00Z"}])
    monkeypatch.setattr(SG, "_fetch_jtwc_outlook",
                        lambda url, timeout=20: (J.QUIET_2026 if "abio" in url
                                                 else J.REISSUE_2024))
    monkeypatch.setattr(SG, "_fetch_jtwc_tcfa", lambda url, timeout=20: "")
    w._trop_auto_fetch_storms()
    work, done = w.asked[-1]
    done(work())
    assert [s[0] for s in w._trop_auto_storms] == ["WP242026"]


def test_a_fresh_storm_list_is_not_refetched_every_tick(fetching):
    """The heartbeat runs every minute; the feeds do not need asking that
    often."""
    w = fetching
    w._trop_auto_storms_ready([{"id": "AL052026", "name": "FIVE"}])
    w.asked.clear()
    w._trop_auto_tick()
    assert not w.asked


def test_only_one_feed_read_is_in_flight_at_a_time(fetching):
    w = fetching
    w._trop_auto_fetch_storms()
    w._trop_auto_fetch_storms()
    assert len(w.asked) == 1
    w._trop_auto_storms_ready([])
    w._trop_auto_fetch_storms()
    assert len(w.asked) == 2, "a finished read releases the latch"


def test_an_unreachable_feed_keeps_the_last_list_and_retries_sooner(fetching):
    """A dropped connection is not news that every storm dissipated."""
    w = fetching
    w._trop_auto_storms_ready([{"id": "AL052026", "name": "FIVE"}])
    w.asked.clear()
    w._trop_auto_storms_ready(RuntimeError("no route to host"))
    assert [s[0] for s in w._trop_auto_storms] == ["AL052026"], \
        "the storms we knew about are still out there"
    assert "unreachable" in w.trop_auto_status.text
    # Sooner than a normal refresh, but not on the very next tick.
    w._trop_auto_tick()
    assert not w.asked
    w._trop_auto_storms_at -= T.STORMS_RETRY_S
    w._trop_auto_tick()
    assert w.asked, "past the short retry, the feed is asked again"


def test_a_hand_picked_storm_is_not_re_aimed_underneath_you(fetching):
    """Aiming the tab is a convenience for an empty tab, not a policy. A storm
    typed by hand — or restored from the last session — outranks the
    strongest-storm default for as long as it is still alive."""
    w = fetching
    w.trop_storm_id = _Entry("AL052026")
    w._trop_auto_storms_ready([{"id": "AL062026", "name": "GERT", "vmax_kt": 95},
                               {"id": "AL052026", "name": "FIVE", "vmax_kt": 30}])
    assert w.aimed == [], "the weaker storm was chosen deliberately"


def test_a_storm_that_dissipated_releases_the_aim(fetching):
    """Once what you were watching is off the feeds, the tab may move on."""
    w = fetching
    w.trop_storm_id = _Entry("AL042026")
    w._trop_auto_storms_ready([{"id": "AL052026", "name": "FIVE", "vmax_kt": 30}])
    assert w.aimed == [("AL052026", "FIVE")]


def test_the_heartbeat_is_started_once(fetching, monkeypatch):
    """_trop_auto_start is reachable from the boot hook and from the switch;
    two timers would double the tick rate."""
    import frostbyte_gui as G
    made = []
    monkeypatch.setattr(G, "QTimer", type("_T", (), {
        "__init__": lambda self, *a: made.append(self),
        "timeout": property(lambda self: type("_S", (), {
            "connect": staticmethod(lambda fn: None)})),
        "start": lambda self, ms: None,
        "singleShot": staticmethod(lambda ms, fn: None)}))
    w = fetching
    w._trop_auto_timer = None
    w._trop_auto_start()
    w._trop_auto_start()
    assert len(made) == 1


def test_planning_creates_no_folders(tmp_path, monkeypatch):
    """Planning runs on every heartbeat and usually decides to do nothing.
    Asking where a product's output goes must not CREATE that folder, or the
    tree fills with empty dated directories for products nobody built."""
    root = tmp_path / "out"
    root.mkdir()
    monkeypatch.setattr(T, "output_root", lambda: str(root))
    jobs = T.plan([{"id": "AL052026", "name": "FIVE"}], _script_for,
                  python="python3", root=str(root), now=NOW)
    assert jobs, "the plan itself must still be built"
    assert list(root.iterdir()) == [], \
        f"planning created {[p.name for p in root.iterdir()]}"


def test_prepare_makes_the_folder_the_job_writes_into(tmp_path, monkeypatch):
    """...and the runner creates it at the moment the job actually starts."""
    root = tmp_path / "out"
    root.mkdir()
    monkeypatch.setattr(T, "output_root", lambda: str(root))
    jobs = {j.key: j for j in
            T.plan([], _script_for, python="python3", root=str(root), now=NOW)}
    job = jobs["waves:AL"]
    out = os.path.dirname([a for a in job.argv if str(a).endswith(".png")][0])
    assert not os.path.isdir(out)
    job.prepare()
    assert os.path.isdir(out)


def test_prepare_ignores_the_non_path_arguments(tmp_path, monkeypatch):
    """--region atlantic, --fhr 0, spaghetti_atl: none of those are folders."""
    monkeypatch.setattr(T, "output_root", lambda: str(tmp_path))
    job = T.Job("x", "x", "track",
                ["python3", "tropical_atl.py", "spaghetti_atl", "AL052026",
                 "false", "--region", "atlantic"], [], 1, 1)
    job.prepare()
    assert list(tmp_path.iterdir()) == []


def test_the_storm_on_screen_is_the_storm_that_builds_first(empty_tree):
    """The tab aims at the strongest NAMED system, so the queue has to agree.
    Ordering the build purely by intensity would put a 60-kt invest's products
    ahead of the 30-kt named storm actually on screen."""
    storms = [{"id": "AL972026", "name": "INVEST", "vmax_kt": 60},
              {"id": "AL052026", "name": "FIVE", "vmax_kt": 30}]
    aimed = T.strongest(T.normalize_storms(storms))[0]
    assert aimed == "AL052026"
    got = keys(plan(storms, empty_tree))
    assert got[0] == f"track:{aimed}", \
        "the first thing built must be for the storm the tab is aimed at"
    assert got.index("track:AL052026") < got.index("track:AL972026")


# --------------------------------------------------------------------------
# narration — a background build that says nothing looks broken
# --------------------------------------------------------------------------
def test_the_narration_reaches_stdout_not_just_the_log(capsys):
    """logging alone was invisible here: nothing in the app calls
    basicConfig, so the root logger has no handler and Python's last-resort
    one drops everything below WARNING. The feature reported its failures and
    nothing else, which is the worst possible half to report."""
    import frostbyte_gui as G
    G.WeatherLauncherApp._trop_auto_log("building Season ACE · Atlantic")
    out = capsys.readouterr().out
    assert "[trop-auto] building Season ACE · Atlantic" in out


def test_a_failure_is_narrated_too(capsys):
    import frostbyte_gui as G
    G.WeatherLauncherApp._trop_auto_log("boom", warn=True)
    assert "[trop-auto] boom" in capsys.readouterr().out


def test_the_builds_own_progress_is_echoed(win, capsys):
    """The products already narrate themselves. Reading that is the
    difference between a terminal that shows the work and one that sits
    silent for the four minutes a spaghetti plot takes."""
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    proc = win._trop_auto_proc
    assert proc.mode == "merged", "both channels, interleaved as written"
    capsys.readouterr()                       # drop the start line
    proc.emit_output("PROGRESS 0.20 Best track AL052026\nSuccess: -> a.png\n")
    out = capsys.readouterr().out
    assert "track:AL052026 | PROGRESS 0.20 Best track AL052026" in out
    assert "track:AL052026 | Success: -> a.png" in out


def test_a_half_line_waits_for_its_newline(win, capsys):
    """A read can land mid-line; printing the fragment would garble the
    terminal."""
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    proc = win._trop_auto_proc
    capsys.readouterr()
    proc.emit_output("PROGRESS 0.20 Best tr")
    assert capsys.readouterr().out == "", "a partial line must be held"
    proc.emit_output("ack AL052026\n")
    assert "PROGRESS 0.20 Best track AL052026" in capsys.readouterr().out


def test_going_idle_is_announced_once_not_every_minute(win):
    """The heartbeat runs forever. 'Nothing to build' every 60 seconds would
    bury the lines that matter."""
    win._trop_auto_plan = lambda **k: []
    win._trop_auto_tick()
    win._trop_auto_tick()
    win._trop_auto_tick()
    assert win.said.count("everything is current — nothing to build") == 1


def test_the_first_build_after_idle_speaks_up_again(win):
    win._trop_auto_plan = lambda **k: []
    win._trop_auto_tick()
    assert win.said
    win.said.clear()
    win._trop_auto_plan = lambda **k: [_job()]
    win._trop_auto_tick()
    assert any("building" in s for s in win.said)
    win._trop_auto_done("track:AL052026", 0)
    win._trop_auto_plan = lambda **k: []
    win._trop_auto_tick()
    assert any("nothing to build" in s for s in win.said), \
        "the idle notice re-arms once real work has happened"


def test_the_storm_list_is_narrated_with_names(fetching):
    """'2 live system(s): ETAU (WP212026), FIVE (AL052026)' — the ids alone
    are not what a forecaster reads."""
    w = fetching
    w.said = []
    w._trop_auto_log = lambda msg, warn=False: w.said.append(msg)
    w._trop_auto_storms_ready([{"id": "WP212026", "name": "ETAU", "vmax_kt": 95},
                               {"id": "AL052026", "name": "FIVE", "vmax_kt": 30}])
    assert any("ETAU (WP212026)" in s and "FIVE (AL052026)" in s
               for s in w.said)


# --------------------------------------------------------------------------
# what you made by hand must not be made again behind your back
# --------------------------------------------------------------------------
def _all_jobs(root="/nonexistent", ai_ok=True):
    storms = [("AL052026", "FIVE", 30), ("WP202026", "BANG-LANG", 65),
              ("CP012026", "LALA", 40), ("SH012026", "X", 45)]
    return T.plan(storms, _script_for, ai_ok=ai_ok, include_fresh=True,
                  root=root, rows=tuple(T.ALL_ROWS) + tuple(T.BASIN_ROWS))


def test_every_scheduled_job_maps_back_to_its_own_key():
    """The guard on the reverse map. plan() builds the argv and
    key_for_command reads it back; the two are written apart and would drift
    silently, turning 'do not rebuild what Evan just made' into a no-op that
    nothing else would catch."""
    for job in _all_jobs():
        assert T.key_for_command(job.argv) == job.key, job.argv


def test_a_marine_run_does_not_pay_for_the_spaghetti_plot():
    """Same row, same script, different product — and the one the schedule
    builds is still missing."""
    cmd = [sys.executable, _script_for("trop_atl"),
           "marine_key_messages_atl", "AL052026"]
    assert T.key_for_command(cmd) is None


def test_the_satellite_switch_does_not_stop_the_credit():
    """The hand-run passes 'true' where the schedule passes 'false'. It is
    the same plot with the same name in the same place."""
    for flag in ("true", "false"):
        cmd = [sys.executable, _script_for("trop_atl"), "spaghetti_atl",
               "AL052026", flag]
        assert T.key_for_command(cmd) == "track:AL052026"


def test_the_wrong_diagnostic_does_not_pay_for_the_shear_trend():
    for mode, want in (("shear", "diag:AL052026"),
                       ("shearfcst", "shearfcst:AL052026"), ("dvorak", None),
                       ("consensus", None), ("consensus_mslp", None)):
        cmd = [sys.executable, _script_for("tc_diag"), mode, "AL052026"]
        assert T.key_for_command(cmd) == want, mode


def test_a_recon_run_pinned_to_one_mission_is_not_the_scheduled_plot():
    base = [sys.executable, _script_for("tc_recon"), "plot",
            "--basin", "atl", "--storm", "AL052026"]
    assert T.key_for_command(base) == "recon:AL052026"
    assert T.key_for_command(base + ["--mission", "AF308-0905A"]) is None
    # Basin-wide, no storm: covers no one storm's key.
    assert T.key_for_command(
        [sys.executable, _script_for("tc_recon"), "plot",
         "--basin", "atl"]) is None


def test_only_the_wave_product_the_schedule_builds_counts():
    sc = _script_for("gfswave_maps")
    assert T.key_for_command(
        [sys.executable, sc, "htsgw", "out.png",
         "--region", "atlantic", "--fhr", "0"]) == "waves:AL"
    assert T.key_for_command(
        [sys.executable, sc, "swell", "out.png", "--region", "atlantic"]) is None
    assert T.key_for_command(
        [sys.executable, sc, "htsgw", "out.png", "--region", "us_east"]) is None


def test_an_unrelated_product_credits_nothing():
    """_dispatch_to_card sees every run the app makes. The overwhelming
    majority are nothing to do with this."""
    for cmd in ([sys.executable, "/x/radar_mrms.py", "conus"],
                [sys.executable, "/x/skewt.py", "KJAN"],
                [sys.executable, "/x/astro.py", "--live-sky"],
                ["/bin/echo", "hello"], [], None):
        assert T.key_for_command(cmd) is None


def test_a_marine_plot_no_longer_masks_a_missing_tracker(tmp_path):
    """The live tree had two marine plots and no tracker for AL052026, and
    the old 'any png with this id' rule read that as a fresh tracker."""
    d = tmp_path / "tropical_atl" / "20260831"
    d.mkdir(parents=True)
    (d / "marine_AL052026_20260831_1606.png").write_bytes(b"x")
    (d / "AL052026_shear_closeup_2026_08_31_0826Z.png").write_bytes(b"x")
    job = [j for j in _all_jobs(root=str(tmp_path))
           if j.key == "track:AL052026"][0]
    assert T.due(job, time.time(), None, str(tmp_path)), \
        "a marine plot is not a spaghetti plot"
    (d / "AL052026_ti_gefs_tracks_20260831_1606.png").write_bytes(b"x")
    assert not T.due(job, time.time(), None, str(tmp_path)), \
        "the real thing does count"


def test_the_central_pacific_does_not_duplicate_the_east_pacific():
    """CP shares EP's scripts; outlook:CP would run the identical command and
    write the identical file. Its ACE is its own and stays."""
    keys = {j.key for j in _all_jobs()}
    assert "ace:CP" in keys
    for row in ("outlook", "shear", "sst", "waves"):
        assert f"{row}:CP" not in keys, row
        assert f"{row}:EP" in keys, row


def test_hold_lengths_follow_the_product():
    assert T.hold_for("track:AL052026") == T.REFRESH_TRACK_S
    assert T.hold_for("discussion:AL052026") == T.REFRESH_DISCUSSION_S
    assert T.hold_for("ace:AL") == T.REFRESH_SLOW_S
    # A run that failed gets the short leash whatever the product.
    assert T.hold_for("discussion:AL052026", ok=False) == T.RETRY_FAIL_S


def test_the_hold_is_described_in_words():
    assert T.describe_hold(3 * 3600) == "3 hours"
    assert T.describe_hold(3600) == "1 hour"
    assert T.describe_hold(45 * 60) == "45 minutes"


class _Card:
    """Just the completion signal _dispatch_to_card connects to."""

    def __init__(self):
        self._fns = []

    class _Sig:
        def __init__(self, card):
            self._card = card

        def connect(self, fn):
            self._card._fns.append(fn)

    @property
    def sig_finished(self):
        return _Card._Sig(self)

    def mark_done(self, ok):
        for fn in list(self._fns):
            fn(ok)


def test_launching_a_build_by_hand_takes_it_off_the_schedule(win):
    """The point of the whole thing: hit Generate and the background builder
    leaves that product alone instead of racing you to it."""
    cmd = [sys.executable, _script_for("trop_atl"), "spaghetti_atl",
           "AL052026", "true"]
    job = [j for j in _all_jobs() if j.key == "track:AL052026"][0]
    assert win._trop_auto_ledger().held_until(job, time.time()) == 0.0
    win._trop_auto_credit_command(cmd, _Card())
    held = win._trop_auto_ledger().held_until(job, time.time())
    assert held > time.time(), "banked the moment you launch it"


def test_a_hand_run_that_worked_is_held_for_the_products_own_window(win):
    cmd = [sys.executable, _script_for("trop_atl"), "spaghetti_atl",
           "AL052026", "true"]
    job = [j for j in _all_jobs() if j.key == "track:AL052026"][0]
    card = _Card()
    win._trop_auto_credit_command(cmd, card)
    now = time.time()
    assert win._trop_auto_ledger().held_until(job, now) < now + T.RETRY_FAIL_S + 5
    card.mark_done(True)
    assert win._trop_auto_ledger().held_until(job, now) > now + T.REFRESH_TRACK_S - 5


def test_a_hand_run_that_broke_is_picked_up_again_soon(win):
    """A failed manual run must not suppress the schedule for half a day —
    that is the case where you most want the builder to have another go."""
    cmd = [sys.executable, _script_for("tc_discussion"), "AL052026"]
    job = [j for j in _all_jobs() if j.key == "discussion:AL052026"][0]
    card = _Card()
    win._trop_auto_credit_command(cmd, card)
    card.mark_done(False)
    now = time.time()
    held = win._trop_auto_ledger().held_until(job, now)
    assert held < now + T.RETRY_FAIL_S + 5, "the short leash, not 12 hours"


def test_crediting_says_so_only_when_the_schedule_is_running(win):
    cmd = [sys.executable, _script_for("trop_atl"), "spaghetti_atl",
           "AL052026", "true"]
    win.trop_auto.setChecked(False)
    win.said = []
    win._trop_auto_credit_command(cmd, _Card())
    assert win.said == [], "no list is running, so nothing was crossed off it"
    win.trop_auto.setChecked(True)
    win._trop_auto_credit_command(cmd, _Card())
    assert any("leave it alone" in s for s in win.said)


def test_the_credit_still_lands_with_the_switch_off(win):
    """Narration is gated on the switch; the RECORD is not. A product made
    while Auto was off is still made, and turning Auto on later must not
    rebuild it."""
    cmd = [sys.executable, _script_for("trop_atl"), "spaghetti_atl",
           "AL052026", "true"]
    win.trop_auto.setChecked(False)
    card = _Card()
    win._trop_auto_credit_command(cmd, card)
    card.mark_done(True)
    job = [j for j in _all_jobs() if j.key == "track:AL052026"][0]
    assert win._trop_auto_ledger().held_until(job, time.time()) > time.time()


def test_the_schedule_does_not_build_for_a_storm_nobody_is_advising(monkeypatch):
    """The schedule used to ask the feeds on its own and inherited exactly
    the fault the map had. AL042026 DOLLY — final advisory issued, 30%
    regeneration area taken down — was queued for a tracker, a shear trend,
    a recon plot that could only ever be a no-op, and a PAID AI discussion.
    Map and schedule now share one definition of alive."""
    import fb_storm_globe as G
    import tc_discussion as td
    import sat_tcweb
    monkeypatch.setattr(td, "list_active_storms", lambda timeout=20: [
        {"id": "AL052026", "name": "Edouard", "vmax_kt": 35,
         "classification": "TS"}])
    monkeypatch.setattr(sat_tcweb, "active_storms", lambda: [
        {"id": "al042026", "name": "dolly", "lat": 17.9, "lon": -64.1,
         "vmax": 30, "type": "DB"}])
    live = list(G.active_systems() or [])
    keys = {j.key for j in T.plan(live, _script_for, ai_ok=True,
                                  include_fresh=True, root="/nonexistent",
                                  rows=tuple(T.ALL_ROWS) + tuple(T.BASIN_ROWS))}
    assert "discussion:AL052026" in keys
    for row in ("track", "diag", "discussion", "recon"):
        assert f"{row}:AL042026" not in keys, row


# --------------------------------------------------------------------------
# the advisory stamp: freshness the mtime cannot see
# --------------------------------------------------------------------------
# An mtime answers "when was this rendered", never "what is in it". Lowell
# (EP122026) spent four days quoting advisory 11 while this planner rebuilt its
# tracker on schedule every three hours and the panel reported "all current" at
# every tick — true about the file, blind to its contents. So the cone now leaves
# a stamp naming the advisory it drew, and a stamp behind the advisory the office
# currently has out retires the product however new the file is.

def stamp(root, relpath, advisory, age_s=0.0):
    """Write an advisory stamp beside a product, aged like touch() does."""
    path = touch(root, relpath, age_s=age_s)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"sid": "EP122026", "advisory": str(advisory)}, fh)
    os.utime(path, (NOW - age_s, NOW - age_s))
    return path


LOWELL = [{"id": "EP122026", "name": "LOWELL", "vmax": 120, "adv": "029"}]


def test_a_consensus_stand_in_does_not_hold_off_the_official_cone(empty_tree, led):
    """The TCP for advisory 29 parsed but NHC's cone was not up, so the tracker drew
    FrostByte's consensus stand-in and stamped it 29. The official cone for 29 posted
    minutes later -- and 29 == 29 kept the file brake on for three hours. A stand-in
    stamp is stale whatever its number, on the fail leash like any other."""
    rel = "tropical_epac/20260903/EP122026_multi-model_consensus_cone_0903_1500.png"
    touch(empty_tree, rel, age_s=600)
    path = T.write_advisory_stamp(os.path.join(empty_tree, "tropical_epac", "20260903"),
                                  "EP122026", "29", office="CPHC", consensus=True)
    os.utime(path, (NOW - 600, NOW - 600))
    job = next(j for j in plan(LOWELL, empty_tree, include_fresh=True)
               if j.key == "track:EP122026")
    assert T.superseded(job, {"EP122026": 29}, root=empty_tree)
    assert "track:EP122026" in keys(plan(LOWELL, empty_tree, led))
    # an official cone stamped with the same number holds, as before
    T.write_advisory_stamp(os.path.join(empty_tree, "tropical_epac", "20260903"),
                           "EP122026", "29", office="CPHC")
    assert not T.superseded(job, {"EP122026": 29}, root=empty_tree)
    assert "track:EP122026" not in keys(plan(LOWELL, empty_tree, led))

CONE = "tropical_epac/20260903/EP122026_multi-model_consensus_cone_0903_1725.png"
STAMP = "tropical_epac/20260903/EP122026_built_advisory.json"


@pytest.mark.parametrize("raw, want", [
    ("029", 29), ("11A", 11), (29, 29), ("5", 5), ("", None), (None, None),
    ("not a number", None),
])
def test_adv_major_reads_the_number(raw, want):
    assert T.adv_major(raw) == want


@pytest.mark.parametrize("feed, want", [
    ([{"id": "ep122026", "adv": "029"}], {"EP122026": 29}),          # globe shape
    ([{"id": "EP122026", "advisory": "029"}], {"EP122026": 29}),     # tc_discussion shape
    ([{"id": "wp092026", "name": "KROVANH"}], {}),                   # JTWC: no advisory
    ([{"id": "not a storm", "adv": "3"}], {}),
    ([], {}),
])
def test_advisory_numbers_reads_both_feed_shapes(feed, want):
    assert T.advisory_numbers(feed) == want


def test_a_cone_quoting_a_replaced_advisory_is_rebuilt_however_new_it_is(empty_tree):
    """THE Lowell case. One minute old — as fresh as a file gets — and wrong."""
    touch(empty_tree, CONE, age_s=60)
    stamp(empty_tree, STAMP, 11, age_s=60)
    assert "track:EP122026" in keys(plan(LOWELL, empty_tree)), \
        "a one-minute-old cone stamped advisory 11 must not pass for current at 29"


def test_a_cone_quoting_the_current_advisory_is_left_alone(empty_tree):
    touch(empty_tree, CONE, age_s=60)
    stamp(empty_tree, STAMP, "029", age_s=60)
    assert "track:EP122026" not in keys(plan(LOWELL, empty_tree))


def test_an_intermediate_advisory_does_not_force_a_rebuild(empty_tree):
    """5A republishes the position and the watches, not the forecast track — the
    cone is still 5's. Comparing majors is what keeps the tracker from being run
    again every three hours for a bulletin that did not move it."""
    touch(empty_tree, CONE, age_s=60)
    stamp(empty_tree, STAMP, "29", age_s=60)
    feed = [dict(LOWELL[0], adv="029A")]
    assert "track:EP122026" not in keys(plan(feed, empty_tree))


def test_a_product_with_no_stamp_falls_back_to_the_mtime_rule(empty_tree):
    """Everything rendered before stamps existed. Reading 'no stamp' as 'stale'
    would send the whole output tree round again on the first launch after this
    lands, which is a background load, not a feature."""
    touch(empty_tree, CONE, age_s=60)
    assert "track:EP122026" not in keys(plan(LOWELL, empty_tree))
    touch(empty_tree, CONE, age_s=T.REFRESH_TRACK_S + 600)
    assert "track:EP122026" in keys(plan(LOWELL, empty_tree))


def test_a_storm_the_feed_gives_no_advisory_for_is_untouched(empty_tree):
    """JTWC numbers warnings, not advisories, and nothing stamps one for the West
    Pacific — so those storms must keep exactly the behavior they had."""
    touch(empty_tree, "tropical_wpac/20260903/WP092026_multi-model_consensus_cone_x.png",
          age_s=60)
    feed = [{"id": "WP092026", "name": "KROVANH", "vmax": 40}]
    assert "track:WP092026" not in keys(plan(feed, empty_tree))


def test_an_unreadable_stamp_does_not_strand_the_product(empty_tree):
    """A truncated or half-written stamp is 'cannot tell', not 'stale' — and not a
    crash in the planner either."""
    touch(empty_tree, CONE, age_s=60)
    path = touch(empty_tree, STAMP, age_s=60)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    os.utime(path, (NOW - 60, NOW - 60))
    assert "track:EP122026" not in keys(plan(LOWELL, empty_tree))


def test_only_the_tracker_row_answers_to_the_advisory(empty_tree):
    """The shear trend reads the best track, recon reads the HDOB feed, and the
    discussion is billed per run and stays on its deliberate twice-a-day clock.
    An advisory roll invalidates none of them, so none of them may be dragged
    round by one."""
    for rel in ("tc_diagnostics/20260903/tc_shear_EP122026.png",
                "tc_discussion/20260903/EP122026_discussion_x.png"):
        touch(empty_tree, rel, age_s=60)
    stamp(empty_tree, STAMP, 11, age_s=60)
    got = keys(plan(LOWELL, empty_tree))
    assert "track:EP122026" in got
    assert "diag:EP122026" not in got and "discussion:EP122026" not in got


def test_a_superseded_product_retries_on_the_fail_leash_not_in_a_loop(empty_tree, led):
    """If a rebuild cannot reach the new advisory — a feed outage, a bulletin NHC
    has not posted — the stamp stays behind and the job stays due. The attempt
    record has to hold it to the failure cadence, or the planner spins."""
    touch(empty_tree, CONE, age_s=60)
    stamp(empty_tree, STAMP, 11, age_s=60)
    assert "track:EP122026" in keys(plan(LOWELL, empty_tree, ledger=led))

    led.record("track:EP122026", ok=True, now=NOW)      # 'succeeded' into a stale cone
    for wait, expect in ((60, False), (30 * 60, False),
                         (T.RETRY_FAIL_S + 60, True)):
        got = "track:EP122026" in keys(
            plan(LOWELL, empty_tree, ledger=led, now=NOW + wait))
        assert got is expect, f"{wait}s after the rebuild: due={got}, wanted {expect}"


def test_a_current_product_still_holds_the_full_refresh_window(empty_tree, led):
    """The shortened leash is only for a product we know is stale. A good one keeps
    its three hours."""
    touch(empty_tree, CONE, age_s=60)
    stamp(empty_tree, STAMP, "029", age_s=60)
    led.record("track:EP122026", ok=True, now=NOW)
    assert "track:EP122026" not in keys(
        plan(LOWELL, empty_tree, ledger=led, now=NOW + T.RETRY_FAIL_S + 600))
    assert "track:EP122026" in keys(
        plan(LOWELL, empty_tree, ledger=led, now=NOW + T.REFRESH_TRACK_S + 600))


def test_build_everything_now_still_ignores_all_of_this(empty_tree):
    touch(empty_tree, CONE, age_s=60)
    stamp(empty_tree, STAMP, "029", age_s=60)
    assert "track:EP122026" in keys(plan(LOWELL, empty_tree, include_fresh=True))


# --------------------------------------------------------------------------
# the discussion row: the same rule, on the product that costs money
# --------------------------------------------------------------------------
# The discussion is an argument ABOUT a bulletin — current conditions, the
# intensity case, the forecast reasoning — so one written from a superseded
# advisory describes a storm that has moved on, and no mtime can say so. Its
# glob had a second problem: tc_discussion writes FLAT into tc_discussion/ while
# the glob asked for tc_discussion/*/…, so it matched nothing, the file brake
# never engaged, and a paid product was held only by the attempt ledger.

DISC_CARD = "tc_discussion/EP122026_discussion_20260903_174739.png"
DISC_STAMP = "tc_discussion/EP122026_built_advisory.json"


def test_the_discussion_glob_matches_the_flat_folder_it_actually_writes_to(empty_tree):
    """The bug this row shipped with: a fresh card that suppressed nothing.

    With the file brake dead, a cleared or corrupt ledger re-ran every live
    storm's discussion — and that one is billed per run."""
    storms = [{"id": "EP122026", "name": "LOWELL", "adv": "029"}]
    touch(empty_tree, DISC_CARD, age_s=60)
    assert "discussion:EP122026" not in keys(plan(storms, empty_tree)), \
        "a one-minute-old discussion card must suppress the rebuild"


def test_a_discussion_past_its_own_clock_is_still_rebuilt(empty_tree):
    """The other half: the twelve-hour cadence still applies on its own."""
    storms = [{"id": "EP122026", "name": "LOWELL", "adv": "029"}]
    touch(empty_tree, DISC_CARD, age_s=T.REFRESH_DISCUSSION_S + 600)
    assert "discussion:EP122026" in keys(plan(storms, empty_tree))


def test_a_discussion_reasoning_from_a_replaced_advisory_is_rebuilt(empty_tree):
    touch(empty_tree, DISC_CARD, age_s=60)
    stamp(empty_tree, DISC_STAMP, 11, age_s=60)
    assert "discussion:EP122026" in keys(plan(LOWELL, empty_tree))


def test_a_discussion_on_the_current_advisory_is_left_alone(empty_tree):
    """It costs money; it does not get rebuilt for nothing."""
    touch(empty_tree, DISC_CARD, age_s=60)
    stamp(empty_tree, DISC_STAMP, "029", age_s=60)
    assert "discussion:EP122026" not in keys(plan(LOWELL, empty_tree))


def test_an_intermediate_advisory_does_not_buy_a_second_discussion(empty_tree):
    """5A carries no new forecast reasoning, and this is the row where an
    unnecessary rebuild is an unnecessary charge."""
    touch(empty_tree, DISC_CARD, age_s=60)
    stamp(empty_tree, DISC_STAMP, "29", age_s=60)
    feed = [dict(LOWELL[0], adv="029A")]
    assert "discussion:EP122026" not in keys(plan(feed, empty_tree))


def test_a_superseded_discussion_also_holds_the_fail_leash(empty_tree, led):
    """The loop guard matters most here: a discussion that cannot reach the new
    advisory must retry on the failure cadence, not bill on every tick."""
    touch(empty_tree, DISC_CARD, age_s=60)
    stamp(empty_tree, DISC_STAMP, 11, age_s=60)
    led.record("discussion:EP122026", ok=True, now=NOW)
    for wait, expect in ((60, False), (30 * 60, False), (T.RETRY_FAIL_S + 60, True)):
        got = "discussion:EP122026" in keys(
            plan(LOWELL, empty_tree, ledger=led, now=NOW + wait))
        assert got is expect, f"{wait}s after the run: due={got}, wanted {expect}"


def test_a_jtwc_discussion_is_not_stamped_and_not_disturbed(empty_tree):
    """list_active_storms_worldwide gives JTWC entries advisory='' — nothing to
    stamp and nothing to compare, so that row keeps the behavior it had."""
    assert T.write_advisory_stamp(str(empty_tree), "WP092026", "") is None
    touch(empty_tree, "tc_discussion/WP092026_discussion_x.png", age_s=60)
    feed = [{"id": "WP092026", "name": "KROVANH", "vmax": 40, "advisory": ""}]
    assert "discussion:WP092026" not in keys(plan(feed, empty_tree))


# --------------------------------------------------------------------------
# the stamp contract itself
# --------------------------------------------------------------------------
def test_the_stamp_round_trips_through_the_planner(tmp_path, empty_tree):
    """What the renderers write is what built_advisory reads. One definition, so
    a producer and the planner cannot drift apart."""
    folder = os.path.join(empty_tree, "tc_discussion")
    os.makedirs(folder, exist_ok=True)
    path = T.write_advisory_stamp(folder, "ep122026", "029", office="CPHC")
    assert os.path.basename(path) == "EP122026_built_advisory.json"
    with open(path, encoding="utf-8") as fh:
        rec = json.load(fh)
    assert rec["sid"] == "EP122026" and rec["advisory"] == "029"
    assert rec["office"] == "CPHC" and rec["built"]

    touch(empty_tree, DISC_CARD, age_s=60)
    job = [j for j in plan(LOWELL, empty_tree, include_fresh=True)
           if j.key == "discussion:EP122026"][0]
    assert T.built_advisory(job, empty_tree) == 29


@pytest.mark.parametrize("args", [
    ("", "EP122026", "29"),          # no folder
    ("dir", "", "29"),               # no storm
    ("dir", "EP122026", ""),         # no advisory number to record
    ("dir", "EP122026", None),
])
def test_the_stamp_writer_declines_rather_than_writing_a_useless_one(tmp_path, args):
    folder, sid, nr = args
    where = str(tmp_path) if folder else ""
    assert T.write_advisory_stamp(where, sid, nr) is None


def test_the_stamp_writer_never_raises_on_a_bad_path():
    """It runs after the product is already saved; it may never be the thing that
    fails a render."""
    assert T.write_advisory_stamp("/nonexistent/nope", "EP122026", "29") is None


def test_the_rota_builds_in_the_look_the_dropdown_asks_for(win):
    """The rota's products land in the SAME folder, under the same names, as
    the ones you make by hand -- so they have to come out the same way.

    That means the lane takes the Saved look: FB_LITE on Minimal, nothing on
    Broadcast. A lane that ignored the dropdown would leave a storm's deck
    half broadcast and half minimal depending on which got there first --
    which is what "Open N made" shows you."""
    for look, want in (("minimal", "1"), ("tv", "")):
        win._trop_auto_plan = lambda **k: [_job()]
        win._look = look
        win._trop_auto_tick()
        proc = win._trop_auto_proc
        assert proc.args, "nothing was launched"
        assert proc.env.value("FB_LITE") == want, \
            f"{look}: the lane built in the wrong look"
        win._trop_auto_done(_job().key, 0)


def test_every_storm_gets_its_microwave_passes_built_ahead(empty_tree,
                                                          monkeypatch,
                                                          tmp_path):
    """FrostByte's own microwave passes (engine/mw_raw.py) are a storm row:
    built in the minimal look, niced, for the products the Satellite page's
    FrostByte Microwave bird opens on -- and priced by the renders in the
    CACHE (where the pass gallery reads them), not the output tree."""
    monkeypatch.setattr(T.fb_paths, "CACHE_DIR", str(tmp_path / "cache"))

    def script_for(key):
        if key == "mw_raw":
            return _fb_sources.source("mw_raw")
        return _script_for(key)
    storms = [{"id": "EP172026", "name": "POLO"}]
    jobs = {j.key: j for j in T.plan(storms, script_for, python="python3",
                                     root=empty_tree, now=NOW)}
    job = jobs["microwave:EP172026"]
    assert job.argv[1].endswith("mw_raw.py")
    assert job.argv[2:5] == ["build", "--storm", "EP172026"]
    assert job.argv[job.argv.index("--product") + 1] == T.MICROWAVE_PRODUCTS
    assert "minimal" in job.argv and "--nice" in job.argv
    assert job.globs == [os.path.join(str(tmp_path / "cache"), "mw_raw",
                                      "renders", "ep172026", "minimal", "89",
                                      "*.png")]
    # A fresh render in the cache crosses it off for the hour.
    png = os.path.join(str(tmp_path / "cache"), "mw_raw", "renders",
                       "ep172026", "minimal", "89", "noaa-20_20260923_0840.png")
    os.makedirs(os.path.dirname(png))
    open(png, "wb").close()
    os.utime(png, (NOW - 600, NOW - 600))
    again = {j.key for j in T.plan(storms, script_for, python="python3",
                                   root=empty_tree, now=NOW)}
    assert "microwave:EP172026" not in again
    # "Nothing to draw yet" is a finished run, not a failure.
    assert T.outcome("microwave:EP172026", T.EXIT_NOTHING) == "nothing"
    assert T.ROW_REFRESH["microwave"] == T.REFRESH_MICROWAVE_S

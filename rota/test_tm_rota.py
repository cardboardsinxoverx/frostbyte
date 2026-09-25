"""fb_tm_rota: the Tropical Models rota's bookkeeping, no Qt and no network."""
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

import fb_tm_rota as R

K = R.key("wp242026", "hfsa", "storm", "mslp_wind10")


def _frame(tmp_path, run, hour):
    d = tmp_path / f"tm_{run}"
    d.mkdir(exist_ok=True)
    p = d / f"f{hour:03d}.png"
    p.write_bytes(b"x" * 5000)
    return str(p)


def test_ladder_snaps_to_the_models_three_hour_grid():
    assert R.ladder(0, 24, 6) == [0, 6, 12, 18, 24]
    assert R.ladder(4, 20, 3) == [6, 9, 12, 15, 18]
    assert R.ladder(0, 400, 12)[-1] == 120


def test_combo_text_round_trips_model_and_domain():
    assert R.split_combo("HAFS-B-Parent") == ("HAFS-B", "Parent (synoptic)")
    assert R.split_combo("HMON") == ("HMON", "Storm nest")
    assert R.join_combo("HAFS-A", "Parent (synoptic)") == "HAFS-A-Parent"
    assert R.join_combo("HAFS-A", "Storm nest") == "HAFS-A"


def test_every_catalog_label_is_a_product_the_engine_knows():
    labels = [lab for _g, items in R.CATALOG for lab in items]
    assert sorted(labels) == sorted(lab for lab, _k in R.PRODUCTS)


def test_command_asks_for_latest_until_a_run_is_named():
    cmd = R.command("py", "meso_wpac.py", "WP242026", "hfsa", "parent", "vort", None, [0, 6])
    assert cmd[2:] == ["fan", "WP242026", "hfsa-parent", "vort", "latest", "0,6"]
    assert R.command("py", "m", "X", "hfsb", "storm", "cape", "2026091806", [3])[6] == "2026091806"


def test_nothing_known_asks_latest_for_the_first_chunk(tmp_path):
    hours = R.ladder(0, 126, 6)
    assert R.next_piece(str(tmp_path), K, hours) == ("latest", hours[:R.CHUNK])


def test_frames_file_under_the_run_the_engine_named(tmp_path):
    root = str(tmp_path)
    R.note_run(root, K, "2026091806", asked_latest=True, now=1000)
    assert R.register(root, K, "2026091806", 6, _frame(tmp_path, "2026091806", 6), now=1000)
    got = R.lookup(root, K)
    assert got["run"] == "2026091806" and list(got["hours"]) == [6]
    assert got["latest"] == "2026091806"
    # the next piece names THAT run and leaves out what is built
    run, hrs = R.next_piece(root, K, [0, 6, 12], now=1001)
    assert (run, hrs) == ("2026091806", [0, 12])


def test_an_unposted_hour_is_held_not_asked_every_lap(tmp_path):
    root = str(tmp_path)
    R.note_run(root, K, "2026091806", asked_latest=True, now=1000)
    R.register(root, K, "2026091806", 0, _frame(tmp_path, "2026091806", 0), now=1000)
    R.note_tried(root, K, "2026091806", [0, 6], now=1000)
    assert R.next_piece(root, K, [0, 6], now=1000 + 60) is None
    assert R.next_piece(root, K, [0, 6], now=1000 + R.RETRY_S + 1) == ("2026091806", [6])


def test_a_whole_fan_probes_for_a_newer_run_and_moves_to_it(tmp_path):
    root = str(tmp_path)
    R.note_run(root, K, "2026091806", asked_latest=True, now=1000)
    for h in (0, 6):
        R.register(root, K, "2026091806", h, _frame(tmp_path, "2026091806", h), now=1000)
    assert R.next_piece(root, K, [0, 6], now=1000 + 60) is None
    assert R.next_piece(root, K, [0, 6], now=1000 + R.PROBE_S + 1) == ("latest", [0])
    # a walk product never probes: only the page's own product asks NOMADS
    assert R.next_piece(root, K, [0, 6], now=1000 + R.PROBE_S + 1, probe=False) is None
    R.note_run(root, K, "2026091812", asked_latest=True, now=5000)
    assert R.next_piece(root, K, [0, 6], now=5001) == ("2026091812", [0, 6])
    # Latest shows the newest run that HAS something; the old one stays pickable
    assert R.lookup(root, K)["run"] == "2026091806"
    R.register(root, K, "2026091812", 0, _frame(tmp_path, "2026091812", 0), now=5002)
    got = R.lookup(root, K)
    assert got["run"] == "2026091812" and got["runs"] == ["2026091812", "2026091806"]
    assert list(R.lookup(root, K, run="2026091806")["hours"]) == [0, 6]


def test_swept_frames_leave_the_index(tmp_path):
    root = str(tmp_path)
    p = _frame(tmp_path, "2026091800", 0)
    R.note_run(root, K, "2026091800", asked_latest=True)
    R.register(root, K, "2026091800", 0, p)
    os.remove(p)
    assert R.lookup(root, K)["hours"] == {}
    assert R.next_piece(root, K, [0])[1] == [0]


def test_the_childs_lines_are_read_back():
    text = ("FAN_RUN 2026091806\nPROGRESS 0.1 x\n"
            "ANIM_FRAME 0 0 /a/f000.png\nANIM_FRAME 1 6 /a/f006.png\n")
    assert R.run_in(text) == "2026091806"
    assert R.frames_in(text) == [(0, "/a/f000.png"), (6, "/a/f006.png")]


def test_cooldown_grows_and_caps():
    fails = {}
    assert R.cooldown(fails, K, now=0) == R.FAIL_S[0]
    assert R.cooldown(fails, K, now=0) == R.FAIL_S[1]
    for _ in range(5):
        last = R.cooldown(fails, K, now=0)
    assert last == R.FAIL_S[-1]

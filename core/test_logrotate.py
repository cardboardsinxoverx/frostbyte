"""fb_logrotate: the rota logs stop growing, and nothing loses a line doing it.

The interesting case is not "big file gets smaller". It is goes_prefetch.log,
which cron opens and hands to the process as an already-open append fd. Rotate
that by renaming and the running process keeps writing to the renamed inode --
the run's output silently lands in the .1 file and the live log looks idle. The
copy-truncate test below is the one that pins that.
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

import fb_logrotate as lr

HERE = _fb_sources.ROOT


def _write(path, mb):
    with open(path, "wb") as fh:
        fh.write(b"x" * int(mb * 1024 * 1024))


def test_under_the_cap_is_left_alone(tmp_path):
    log = tmp_path / "a.log"
    _write(log, 1)
    assert lr.rotate(str(log), max_mb=20) is False
    assert log.stat().st_size == 1024 * 1024
    assert not (tmp_path / "a.log.1").exists()


def test_over_the_cap_rotates(tmp_path):
    log = tmp_path / "a.log"
    _write(log, 3)
    assert lr.rotate(str(log), max_mb=1) is True
    assert log.stat().st_size == 0
    assert (tmp_path / "a.log.1").stat().st_size == 3 * 1024 * 1024


def test_generations_shuffle_down_and_the_oldest_falls_off(tmp_path):
    log = tmp_path / "a.log"
    for gen in range(1, 4):
        (tmp_path / f"a.log.{gen}").write_text(f"gen{gen}")
    _write(log, 2)
    lr.rotate(str(log), max_mb=1, keep=3)
    assert (tmp_path / "a.log.2").read_text() == "gen1"
    assert (tmp_path / "a.log.3").read_text() == "gen2"
    assert not (tmp_path / "a.log.4").exists(), "keep=3 must not grow a 4th"
    assert (tmp_path / "a.log.1").stat().st_size == 2 * 1024 * 1024


def _gens(tmp_path, n=3):
    for gen in range(1, n + 1):
        (tmp_path / f"a.log.{gen}").write_text(f"gen{gen}")


def test_a_full_disk_keeps_the_generations_and_still_truncates(tmp_path, monkeypatch):
    """The state this module exists to prevent is the one it has to run in.
    The generations used to be shuffled before the copy, so a copy that died
    with ENOSPC deleted the oldest one on every run, left a partial .1, and
    never truncated: the disk stayed full and the history drained away."""
    import errno
    log = tmp_path / "a.log"
    _gens(tmp_path)
    _write(log, 2)

    def full_disk(src, dst, *a, **k):
        with open(dst, "wb") as fh:
            fh.write(b"y" * 1000)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(lr.shutil, "copy2", full_disk)
    assert lr.rotate(str(log), max_mb=1, keep=3) is True
    assert log.stat().st_size == 0, "the live log never shrank"
    assert [(tmp_path / f"a.log.{g}").read_text() for g in (1, 2, 3)] == \
        ["gen1", "gen2", "gen3"], "a generation was lost to a failed copy"
    assert not (tmp_path / "a.log.4").exists()
    assert not (tmp_path / "a.log.1.tmp").exists(), "the partial copy was left behind"


def test_a_copy_that_fails_for_another_reason_changes_nothing(tmp_path, monkeypatch):
    log = tmp_path / "a.log"
    _gens(tmp_path)
    _write(log, 2)

    def denied(src, dst, *a, **k):
        raise PermissionError("denied")

    monkeypatch.setattr(lr.shutil, "copy2", denied)
    assert lr.rotate(str(log), max_mb=1, keep=3) is False
    assert log.stat().st_size == 2 * 1024 * 1024
    assert [(tmp_path / f"a.log.{g}").read_text() for g in (1, 2, 3)] == \
        ["gen1", "gen2", "gen3"]
    assert not (tmp_path / "a.log.1.tmp").exists()


def test_the_inode_survives_so_an_open_fd_keeps_working(tmp_path):
    """Rename-based rotation would break this. The fd must still point at the
    live log after rotation, not at the rotated copy."""
    log = tmp_path / "a.log"
    _write(log, 2)
    with open(log, "a") as fh:
        before = os.fstat(fh.fileno()).st_ino
        lr.rotate(str(log), max_mb=1)
        fh.write("still here\n")
    assert os.stat(log).st_ino == before
    assert log.read_text() == "still here\n"


def test_a_redirected_process_keeps_writing_to_the_live_log(tmp_path):
    """End to end, in the shape cron actually uses: the shell opens the log in
    append mode, the child rotates it mid-run, and the rest of the run must
    still land in the file the next reader will open."""
    log = tmp_path / "held.log"
    log.write_text("OLD CONTENT\n")
    prog = (
        "import sys, fb_logrotate\n"
        "sys.stdout.write('BEFORE\\n'); sys.stdout.flush()\n"
        "fb_logrotate.rotate_own_output(max_mb=0.000001, keep=1)\n"
        "sys.stdout.write('AFTER\\n'); sys.stdout.flush()\n"
    )
    with open(log, "a") as fh:
        subprocess.run([sys.executable, "-c", prog], stdout=fh, cwd=HERE,
                       check=True, timeout=120)
    assert log.read_text() == "AFTER\n"
    assert (tmp_path / "held.log.1").read_text() == "OLD CONTENT\nBEFORE\n"


def test_rotate_own_output_ignores_a_pipe(tmp_path):
    """Running the tool by hand must never touch anything on disk."""
    out = subprocess.run(
        [sys.executable, "-c",
         "import fb_logrotate, sys;"
         "sys.stderr.write(str(fb_logrotate.rotate_own_output(max_mb=0.000001)))"],
        cwd=HERE, capture_output=True, text=True, timeout=120)
    assert out.stderr.strip() == "False"


@pytest.mark.parametrize("path", ["/does/not/exist.log", "/proc/1/nope.log"])
def test_never_raises_on_a_path_it_cannot_touch(path):
    """It runs at the top of a cron job; it must not be what breaks the run."""
    assert lr.rotate(path, max_mb=0.000001) is False


def test_cli_rotates_and_reports(tmp_path):
    log = tmp_path / "a.log"
    _write(log, 2)
    out = subprocess.run([sys.executable, _fb_sources.source("fb_logrotate"),
                          str(log), "--max-mb", "1", "--keep", "2"],
                         cwd=HERE, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0
    assert "rotated" in out.stdout
    assert log.stat().st_size == 0


def test_the_rota_scripts_actually_call_it():
    """A helper nothing calls rotates nothing. Pins the wiring, not the code."""
    for script in ("collect_fbyt_verify.sh", "watch_wpac.sh"):
        text = open(os.path.join(HERE, script), encoding="utf-8").read()
        assert "fb_logrotate.py" in text, f"{script} no longer rotates its log"
        # ...and only the lock holder rotates. Before the flock, an overlapping cron
        # fire truncated the log under the run still writing to it.
        lines = text.splitlines()
        flock_at = next(i for i, ln in enumerate(lines) if "flock -n 9" in ln)
        rotate_at = next(i for i, ln in enumerate(lines)
                         if "fb_logrotate.py" in ln and not ln.lstrip().startswith("#"))
        assert rotate_at > flock_at, f"{script} rotates its log before taking the lock"
    prefetch = open(_fb_sources.source("goes_prefetch"), encoding="utf-8").read()
    assert "rotate_own_output" in prefetch, "goes_prefetch.py no longer rotates"

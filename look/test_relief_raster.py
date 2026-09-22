"""fb_relief_raster: the state maps' terrain raster arrives whole or not at all.

THE BUG THIS PINS. Every state map fetched NE1_HR_LC_SR_W_DR (a 324 MB zip, a
700 MB tif) straight to its final file names, gated only on the tif existing.
A cancel during the unpack, or two state maps starting together, left a
truncated tif that was then never fetched again -- hillshade failed on every
state map until the cache was cleared by hand -- and the first run sat silent
for about nine minutes behind a log line promising "160MB ... 1-2 mins".

No network here: the "server" is a stand-in for requests.get that streams a
small zip holding a small fake tif.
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
import io
import os
import random
import zipfile

import pytest

import fb_relief_raster as R

PAYLOAD = random.Random(7).randbytes(1_000_000)  # ~1 MB of incompressible "GeoTIFF"


def _zip_bytes(payload=PAYLOAD):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("NE1_HR_LC_SR_W_DR/NE1_HR_LC_SR_W_DR.tif", payload)
        zf.writestr("NE1_HR_LC_SR_W_DR/README.html", b"<p>credits</p>")
    return buf.getvalue()


class _Response:
    def __init__(self, body, status=200, die_after=None, length=True):
        self.status_code = status
        self.headers = {"Content-Length": str(len(body))} if length else {}
        self._body, self._die = body, die_after

    def iter_content(self, n):
        for i in range(0, len(self._body), 65536):
            if self._die is not None and i >= self._die:
                raise ConnectionError("connection reset")
            yield self._body[i:i + 65536]


class _Server:
    def __init__(self, **kw):
        self.calls, self.kw = 0, kw

    def __call__(self, url, **kw):
        self.calls += 1
        assert kw.get("stream") is True
        return _Response(_zip_bytes(), **self.kw)


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    monkeypatch.setattr(R, "WAIT_MAX_S", 0.5)
    monkeypatch.setattr(R.time, "sleep", lambda s: None)


def _files(d):
    return sorted(os.listdir(d))


def test_first_run_downloads_unpacks_and_keeps_only_the_tif(tmp_path, capsys):
    server = _Server()
    tif = R.relief_tif(str(tmp_path), get=server)
    assert tif == str(tmp_path / R.TIF_NAME)
    assert open(tif, "rb").read() == PAYLOAD
    assert _files(tmp_path) == [R.TIF_NAME]          # no zip, no .part, no lock
    out = capsys.readouterr().out
    progress = [ln for ln in out.splitlines() if ln.startswith("PROGRESS ")]
    assert any("Downloading terrain relief" in ln and " MB" in ln for ln in progress)
    assert any("Terrain relief ready" in ln for ln in progress)
    assert server.calls == 1


def test_the_next_run_uses_what_is_there(tmp_path):
    R.relief_tif(str(tmp_path), get=_Server())
    server = _Server()
    assert R.relief_tif(str(tmp_path), get=server)
    assert server.calls == 0


def test_a_download_that_dies_leaves_nothing_that_blocks_the_next_run(tmp_path):
    assert R.relief_tif(str(tmp_path), get=_Server(die_after=200_000)) is None
    assert _files(tmp_path) == []                    # no tif, no zip, no .part, no lock
    assert R.relief_tif(str(tmp_path), get=_Server())
    assert open(tmp_path / R.TIF_NAME, "rb").read() == PAYLOAD


def test_a_short_download_is_not_taken_for_a_whole_one(tmp_path):
    class Short(_Server):
        def __call__(self, url, **kw):
            r = super().__call__(url, **kw)
            r.headers["Content-Length"] = str(len(r._body) + 1000)
            return r
    assert R.relief_tif(str(tmp_path), get=Short()) is None
    assert not (tmp_path / R.TIF_NAME).exists()


def test_an_unpack_that_dies_leaves_no_tif_and_reuses_the_zip(tmp_path, monkeypatch):
    real_open = R.zipfile.ZipFile.open

    def dying_open(self, *a, **kw):
        src = real_open(self, *a, **kw)
        src.read = lambda n=-1: (_ for _ in ()).throw(OSError("killed mid-unpack"))
        return src
    monkeypatch.setattr(R.zipfile.ZipFile, "open", dying_open)
    assert R.relief_tif(str(tmp_path), get=_Server()) is None
    assert _files(tmp_path) == [R.ZIP_NAME]          # the whole zip, nothing else
    monkeypatch.setattr(R.zipfile.ZipFile, "open", real_open)
    server = _Server()
    assert R.relief_tif(str(tmp_path), get=server)
    assert server.calls == 0                         # unpacked again, not downloaded
    assert _files(tmp_path) == [R.TIF_NAME]


def test_an_old_builds_truncated_tif_heals_from_its_zip(tmp_path):
    """The trap itself, as an older build left it: the whole zip kept beside a
    tif cut short by a canceled unpack."""
    (tmp_path / R.ZIP_NAME).write_bytes(_zip_bytes())
    (tmp_path / R.TIF_NAME).write_bytes(PAYLOAD[:100_000])
    server = _Server()
    tif = R.relief_tif(str(tmp_path), get=server)
    assert tif and open(tif, "rb").read() == PAYLOAD
    assert server.calls == 0
    assert _files(tmp_path) == [R.TIF_NAME]


def test_an_old_builds_whole_tif_lets_its_zip_go(tmp_path):
    (tmp_path / R.ZIP_NAME).write_bytes(_zip_bytes())
    (tmp_path / R.TIF_NAME).write_bytes(PAYLOAD)
    assert R.relief_tif(str(tmp_path), get=_Server())
    assert _files(tmp_path) == [R.TIF_NAME]


def test_a_second_map_waits_on_a_live_download_instead_of_racing_it(tmp_path):
    lock = tmp_path / (R.TIF_NAME + ".lock")
    lock.write_text("12345")                         # held, and fresh
    server = _Server()
    assert R.relief_tif(str(tmp_path), get=server) is None
    assert server.calls == 0
    assert lock.exists()                             # not ours to remove


def test_a_lock_left_by_a_dead_run_is_taken_over(tmp_path):
    lock = tmp_path / (R.TIF_NAME + ".lock")
    lock.write_text("12345")
    old = os.path.getmtime(lock) - (R.LOCK_STALE_S + 60)
    os.utime(lock, (old, old))
    assert R.relief_tif(str(tmp_path), get=_Server())
    assert _files(tmp_path) == [R.TIF_NAME]


def test_a_lock_that_cannot_be_read_gives_up_on_the_same_deadline(tmp_path,
                                                                   monkeypatch):
    """A lock file that is there and cannot be stat'ed sent _acquire round its
    loop with no deadline check and no wait -- a hot spin, for as long as
    whatever broke the stat lasted. Now that trip is bounded like any other
    wait, so the map draws without terrain instead of pinning a core.

    The clock is a counter here, because the wait itself is mocked out (see
    `_quick`); the real loop's sleep is what keeps it cheap on a real one.
    """
    lock = tmp_path / (R.TIF_NAME + ".lock")
    lock.write_text("12345")
    real_mtime, tries = os.path.getmtime, {"n": 0}

    def _unstattable(path):
        if str(path) != str(lock):
            return real_mtime(path)
        tries["n"] += 1
        if tries["n"] > 200:
            raise MemoryError("the lock loop is spinning")
        raise OSError("stat failed")

    clock = {"t": 0.0}

    def _monotonic():
        clock["t"] += 0.05
        return clock["t"]

    monkeypatch.setattr(R.os.path, "getmtime", _unstattable)
    monkeypatch.setattr(R.time, "monotonic", _monotonic)
    server = _Server()
    assert R.relief_tif(str(tmp_path), get=server) is None
    assert tries["n"] <= 200, "the lock loop never consulted its deadline"
    assert server.calls == 0                         # never ours to download


def test_an_http_error_is_a_clean_none(tmp_path):
    assert R.relief_tif(str(tmp_path), get=_Server(status=503)) is None
    assert _files(tmp_path) == []


def test_the_cache_sweep_keeps_the_tif():
    import fb_cache_prune
    assert R.TIF_NAME in fb_cache_prune.KEEP_NAMES

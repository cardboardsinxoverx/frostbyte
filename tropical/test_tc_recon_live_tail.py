"""A live mission reads PAST the NHC archive.

The NHC recon archive lags the aircraft: on 2026-09-26 it held NOAA3 at HDOB
33 (00:53Z) for over half an hour while HDOB 34-36 were already on Iowa State's
AFOS mirror, so every Generate redrew the same close-in. tc_recon now fills the
tail from the mirror. Pinned here: mirror messages the archive lacks join the
window, ones it already has do not double up, mirror text never lands in the
archive's disk cache, and an old (--date) window never asks the mirror.
No network."""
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
from datetime import datetime, timedelta, timezone

import pytest

import tc_recon  # noqa: E402

UTC = timezone.utc
NOW = datetime.now(UTC).replace(second=0, microsecond=0)


def _hdob(t, n):
    return ("\x01\r\r\n815 \r\r\n"
            f"URPN15 KWBC {t:%d%H%M}\r\r\n"
            f"NOAA3 WD17E POLO               HDOB {n} {t:%Y%m%d}\r\r\n"
            f"{t - timedelta(minutes=1):%H%M%S} 1858N 10734W 5183 05600 0292 "
            "-012 -066 113036 037 /// /// 03\r\r\n"
            f"{t:%H%M%S} 1859N 10732W 5080 05759 0302 -021 -071 114037 037 "
            "/// /// 03\r\r\n\x03")


class _Resp:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


@pytest.fixture
def feeds(monkeypatch, tmp_path):
    t_arch = NOW - timedelta(minutes=40)
    t_new = [NOW - timedelta(minutes=20), NOW - timedelta(minutes=10)]
    archived = f"AHOPN1-KWBC.{t_arch:%Y%m%d%H%M}.txt"
    asked = []

    def _get(url, **_kw):
        asked.append(url)
        if "mesonet.agron.iastate.edu" in url:
            # IEM lists newest first; the archived message is on it too.
            return _Resp("".join(_hdob(t, n) for t, n in
                                 ((t_new[1], 35), (t_new[0], 34),
                                  (t_arch, 33))))
        raise AssertionError(f"archive fetch not expected: {url}")

    monkeypatch.setattr(tc_recon.requests, "get", _get)
    monkeypatch.setattr(tc_recon, "list_archive_files",
                        lambda prod, yr, **k: [archived])
    monkeypatch.setattr(tc_recon, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(tc_recon, "_LIVE_TEXT", {})
    monkeypatch.setattr(tc_recon, "_LIVE_DONE", set())
    d = tmp_path / str(t_arch.year)
    d.mkdir()
    (d / archived).write_text(_hdob(t_arch, 33).replace("\x01", "")
                              .replace("\x03", ""))
    return {"asked": asked, "archived": archived, "t_new": t_new,
            "tmp": tmp_path}


def test_the_mirror_fills_the_tail_the_archive_has_not_posted(feeds):
    got = tc_recon._window_files("AHOPN1", NOW.year,
                                 NOW - timedelta(hours=6), NOW)
    names = [f for _yr, f in got]
    want = [feeds["archived"]] + [f"AHOPN1-KWBC.{t:%Y%m%d%H%M}.txt"
                                  for t in feeds["t_new"]]
    assert names == want, "archive body + mirror tail, once each, in order"


def test_mission_carries_the_new_obs_and_the_disk_cache_stays_the_archives(feeds):
    ms = tc_recon.collect_missions(["epac"], NOW.year,
                                   NOW - timedelta(hours=6), NOW,
                                   with_vdms=False)
    assert len(ms) == 1
    assert ms[0].t1 == feeds["t_new"][1], "ends at the mirror's newest ob"
    cached = os.listdir(feeds["tmp"] / str(NOW.year))
    assert cached == [feeds["archived"]], (
        "mirror text is memory-only; the disk cache holds archive files")


def test_an_archived_window_never_asks_the_mirror(feeds):
    old = NOW - timedelta(days=5)
    tc_recon._window_files("AHOPN1", NOW.year, old - timedelta(hours=6), old)
    assert not any("iastate" in u for u in feeds["asked"])


def test_wmo_day_resolves_into_last_month_across_the_turn():
    now = datetime(2026, 10, 1, 0, 30, tzinfo=UTC)
    assert tc_recon._wmo_stamp("30", "23", "53", now) == \
        datetime(2026, 9, 30, 23, 53, tzinfo=UTC)
    assert tc_recon._wmo_stamp("01", "00", "23", now) == \
        datetime(2026, 10, 1, 0, 23, tzinfo=UTC)

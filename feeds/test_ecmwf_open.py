"""ECMWF open data, fetched without the waiting (fb_ecmwf_open).

Evan, 2026-09-19, at an ECMWF thickness fan reading "Latest 8%" on the Charts
page: "the products in the forecast tab of the charts section in mesoanalysis
load VERY slow". One frame of that fan was 96 s of wall clock for 14 s of
work: about 25 requests a frame against data.ecmwf.int, each on a fresh
connection behind a 1.2 s gap, and the portal answering most of them 429
because six frame workers were asking at once. Three hours of the first piece
gave up and were filed as hours the model does not post.

What this pins, with no network: the buckets are asked before the portal; a
step's index is read once; only the messages that are not on disk are asked
for, side by side, one range each (a bucket mishandles a multi-range ask);
every message is checked before it is believed or kept; a mirror that fails
hands over to the next; the portal is believed when it says Retry-After; a
step nobody has is NotPosted, in words forecast_maps will not retry; and a
session made before a fork is not used after it.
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
import struct

import pytest

import fb_ecmwf_open as eo
from datetime import datetime, timezone

RUN = datetime(2026, 9, 19, 0, tzinfo=timezone.utc)
GOOGLE, AWS, PORTAL = eo.MIRRORS


def _grib(n, fill=b"x"):
    """A well-formed GRIB2 message of n bytes."""
    body = b"GRIB" + b"\x00\x00\x00\x02" + struct.pack(">Q", n)
    return body + fill * (n - len(body) - 4) + b"7777"


# a step file: five messages with gaps between some of them
_MSGS = [("gh", "pl", "500", 0, 300), ("t", "pl", "500", 300, 200),
         ("r", "pl", "500", 200_000, 250), ("msl", "sfc", "", 400_000, 180),
         ("gh", "pl", "850", 900_000, 220)]


def _file():
    size = max(off + ln for *_x, off, ln in _MSGS)
    buf = bytearray(b"\x00" * size)
    for i, (_p, _t, _l, off, ln) in enumerate(_MSGS):
        buf[off:off + ln] = _grib(ln, bytes([65 + i]))
    return bytes(buf)


def _index_text():
    out = []
    for p, lt, lev, off, ln in _MSGS:
        e = {"param": p, "levtype": lt, "_offset": off, "_length": ln}
        if lev:
            e["levelist"] = lev
        out.append(json.dumps(e))
    return "\n".join(out) + "\n"


class _Resp:
    def __init__(self, status, content=b"", headers=None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}

    @property
    def text(self):
        return self.content.decode("utf-8")


class FakeSession:
    """The three mirrors. ``down`` bases answer 503, ``missing`` 404,
    ``bad`` serve corrupt bytes, ``throttle`` makes the portal say 429 that
    many times first."""
    def __init__(self, down=(), missing=(), bad=(), throttle=0):
        self.down, self.missing, self.bad = set(down), set(missing), set(bad)
        self.throttle = throttle
        self.calls = []
        self.headers = {}
        self.file = _file()

    def _base(self, url):
        return next(b for b in eo.MIRRORS if url.startswith(b))

    def head(self, url, **_kw):
        self.calls.append(("HEAD", self._base(url), url, None))
        b = self._base(url)
        return _Resp(503 if b in self.down else 404 if b in self.missing
                     else 200)

    def get(self, url, headers=None, **_kw):
        b = self._base(url)
        rng = (headers or {}).get("Range")
        self.calls.append(("GET", b, url, rng))
        if b == PORTAL and self.throttle > 0:
            self.throttle -= 1
            return _Resp(429, headers={"Retry-After": "7"})
        if b in self.down:
            return _Resp(503)
        if b in self.missing:
            return _Resp(404)
        if url.endswith(".index"):
            return _Resp(200, _index_text().encode())
        assert rng and "," not in rng, "one range a request (see the module)"
        lo, hi = (int(x) for x in rng[len("bytes="):].split("-"))
        body = self.file[lo:hi + 1]
        if b in self.bad:
            body = b"JUNK" + body[4:]
        return _Resp(206, body)


@pytest.fixture
def net(tmp_path, monkeypatch):
    """A fresh module state, a disk cache of its own, and no sleeping."""
    import fb_fcst_cache
    monkeypatch.setattr(fb_fcst_cache, "CACHE_ROOT", str(tmp_path / "fc"))
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", False)
    monkeypatch.setattr(eo, "_INDEX", {})
    monkeypatch.setattr(eo, "_GOOD_BASE", None)
    monkeypatch.setattr(eo, "REQUESTS", [])
    naps = []
    monkeypatch.setattr(eo.time, "sleep", naps.append)

    def use(**kw):
        s = FakeSession(**kw)
        monkeypatch.setattr(eo, "_session", lambda: s)
        s.naps = naps
        return s
    return use


SEL_500 = [dict(param=p, levtype="pl", levelist="500") for p in ("gh", "t", "r")]


def test_buckets_are_asked_before_the_portal(net):
    s = net()
    blob = eo.fetch(RUN, 60, SEL_500)
    assert {c[1] for c in s.calls} == {GOOGLE}, "the portal is the last resort"
    # three whole messages, in index order
    assert blob == b"".join(_grib(ln, bytes([65 + i]))
                            for i, (_p, _t, lev, _o, ln) in enumerate(_MSGS)
                            if lev == "500")
    assert "0p25/oper/20260919000000-60h-oper-fc" in s.calls[0][2]
    assert s.calls[0][2].endswith(".index"), "the sidecar REPLACES .grib2"


def test_neighbors_ride_one_request_and_nothing_is_asked_twice(net):
    s = net()
    eo.fetch(RUN, 60, SEL_500)
    ranges = [c[3] for c in s.calls if c[3]]
    # gh+t touch (0-299, 300-499) and ride together; r is 200 kB away
    assert sorted(ranges) == ["bytes=0-499", "bytes=200000-200249"]
    n = len(s.calls)
    eo.fetch(RUN, 60, SEL_500)
    assert len(s.calls) == n, "every message was kept: no request at all"
    # another product off the same step: the index is not read again, and
    # only the message it does not have is asked for
    eo.fetch(RUN, 60, [dict(param="gh", levtype="pl", levelist="500"),
                       dict(param="msl", levtype="sfc")])
    assert [c[3] for c in s.calls[n:]] == ["bytes=400000-400179"]


def test_the_disk_outlives_the_process(net, monkeypatch):
    net()
    eo.fetch(RUN, 60, SEL_500)
    monkeypatch.setattr(eo, "_INDEX", {})           # a new process
    s2 = net(down=eo.MIRRORS)                       # ...and no network at all
    assert eo.fetch(RUN, 60, SEL_500)
    assert s2.calls == []


def test_a_bad_mirror_hands_over_and_is_not_kept(net):
    s = net(bad=[GOOGLE])
    blob = eo.fetch(RUN, 60, SEL_500)
    assert eo.whole_message(blob[:300])
    assert [c[1] for c in s.calls if c[3]].count(AWS) == 2
    assert eo._GOOD_BASE == AWS, "the mirror that worked is tried first next"
    s.calls.clear()
    eo.fetch(RUN, 60, [dict(param="gh", levtype="pl", levelist="850")])
    assert [c[1] for c in s.calls] == [AWS]


def test_a_mirror_that_is_down_is_walked_past(net):
    s = net(down=[GOOGLE, AWS])
    assert eo.fetch(RUN, 60, SEL_500)
    assert [c[1] for c in s.calls][-1] == PORTAL


def test_the_portal_is_believed_about_retry_after(net):
    s = net(down=[GOOGLE, AWS], throttle=1)
    assert eo.fetch(RUN, 60, SEL_500)
    assert s.naps == [7.0], "waited what it said, once"


def test_a_step_nobody_has_is_not_retried(net):
    net(missing=eo.MIRRORS)
    with pytest.raises(eo.NotPosted) as e:
        eo.fetch(RUN, 360, SEL_500)
    import forecast_maps
    assert forecast_maps._structural_400(str(e.value)), \
        "forecast_maps must read this as 'not there', not as a hiccup"


def test_nothing_matching_says_so(net):
    net()
    with pytest.raises(RuntimeError, match="No index entries matched"):
        eo.fetch(RUN, 60, [dict(param="zz", levtype="pl", levelist="500")])


def test_posted_asks_any_mirror(net):
    net()
    assert eo.posted(RUN)
    net(down=[GOOGLE, AWS])              # a throttled afternoon: portal only
    assert eo.posted(RUN)
    net(missing=eo.MIRRORS)
    assert not eo.posted(RUN)


def test_whole_message_and_coalesce():
    assert eo.whole_message(_grib(64))
    assert not eo.whole_message(_grib(64)[:-1])          # cut short
    assert not eo.whole_message(b"JUNK" + _grib(64)[4:])
    assert not eo.whole_message(_grib(64) + b"\x00")     # length disagrees
    assert eo.coalesce([(300, 200), (0, 300), (900_000, 10)], gap=0) == \
        [(0, 500), (900_000, 10)]
    assert eo.coalesce([(0, 10), (100, 10)], gap=90) == [(0, 110)]


def test_requests_are_remembered_for_the_prefetch(net):
    net()
    eo.fetch(RUN, 60, SEL_500)
    assert eo.REQUESTS == [(60, SEL_500)]


def test_a_session_does_not_cross_a_fork(monkeypatch):
    """forecast_maps forks its frame workers after frame 0 has used the
    session; two processes on one TLS stream corrupt each other."""
    monkeypatch.setattr(eo, "_SESSION", None)
    monkeypatch.setattr(eo, "_SESSION_PID", None)
    a = eo._session()
    assert eo._session() is a
    monkeypatch.setattr(os, "getpid", lambda: -1)        # "after the fork"
    b = eo._session()
    assert b is not a

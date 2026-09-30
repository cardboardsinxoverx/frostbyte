#!/usr/bin/env python3
"""FrostByte NEXRAD Level II: whole-volume WSR-88D data off the public AWS
buckets, read one sweep of one moment at a time.

Level III (radar_nexrad) is the RPG's picked products: four tilts, the
moments it chose, 256 levels. Level II is the radar's own base data: every
tilt of the VCP, super-res 0.5 deg x 250 m gates, and REF / VEL / SW / ZDR /
RHO / PHI at 8 and 16 bits. This module is the decode layer for that and
nothing else -- no matplotlib, no Qt -- so the pane (radar_nexrad --panel),
the analysis products (dealiasing, SRV, echo tops, cross-sections) and the 3D
volume can all stand on it.

Where the data is (checked live 2026-09-24):
    archive   https://unidata-nexrad-level2.s3.amazonaws.com/
              YYYY/MM/DD/ICAO/ICAOYYYYMMDD_HHMMSS_V06   (whole volumes, ~7 min
              after the volume began, i.e. once it is complete)
    real time https://unidata-nexrad-level2-chunks.s3.amazonaws.com/
              ICAO/<n>/YYYYMMDD-HHMMSS-NNN-{S,I,E}       (the volume in progress,
              one LDM record per chunk; <n> cycles 1..999)
Both anonymous, no key. The old noaa-nexrad-level2 bucket answers 403 to
anonymous requests now.

The chunks of a volume, laid end to end, ARE the archive file byte for byte
(verified on KFFC 2026-09-24 19:13:53), so a volume has ONE cache file here
whichever wire filled it: the chunks grow it while the radar is still
scanning, and an HTTP Range request on the archive file finishes it later.

What gets fetched is only what is shown. A volume is a 24-byte header, a
metadata record (the VCP among it), then one bzip2 record per 120 radials,
cut after cut, never straddling a cut. The VCP says which cut holds the
wanted tilt and moment, so the file is read from the front only until that
cut's last record: the 0.5 deg reflectivity of a 5.7 MB clear-air volume is
its first 1.1 MB. Each cache file carries an index (<name>.json): record
offsets, and per cut the records, angle, radial count, moments and whether
its last radial has arrived.

What gets decoded is only what is asked for: that cut's records are
decompressed, the messages of other cuts dropped, and MetPy's Level2File
reads what is left with every moment but the wanted one thrown away radial
by radial. A Sweep holds the gate codes as uint8 (uint16 for the 16-bit
ZDR and PHI) plus scale/offset, on a regular azimuth grid (720 or 360 rows),
and turns them into float32 on demand. MetPy's own full-volume read is
~570 MB peak and 0.9 s; one sweep of one moment is a few MB.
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
import bz2
import contextlib
import io
import json
import logging
import os
import re
import struct
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np

log = logging.getLogger("nexrad_l2")

ARCHIVE = "https://unidata-nexrad-level2.s3.amazonaws.com"
CHUNKS = "https://unidata-nexrad-level2-chunks.s3.amazonaws.com"
UA = "FrostByte (weather desktop app)"

# --------------------------------------------------------------------------
# Product codes. A Level II pick is one code, "L2<MOMENT>@<tilt>" -- say
# L2VEL@0.5 -- so it rides every path a Level III code does (the pane's
# lanes, its cache slots, the linked panes' products, the saved settings)
# without a second key beside it. KDP is not a Level II moment: it is
# derived here from PHI (kdp_from_phi), as the RPG derives its own.
# --------------------------------------------------------------------------
MOMENTS = ("REF", "VEL", "SW", "ZDR", "RHO", "KDP", "PHI")
# What each moment is, in the order the rail offers them.
MOMENT_TITLES = {
    "REF": "Reflectivity",
    "VEL": "Radial Velocity",
    "SW": "Spectrum Width",
    "ZDR": "Differential Reflectivity",
    "RHO": "Correlation Coefficient",
    "KDP": "Specific Differential Phase",
    "PHI": "Differential Phase",
}
# The tilts the rail offers: VCP 212/215/35 between them. A pick goes to the
# volume's nearest cut (choose_cut), and the frame names the angle it drew,
# so 12.5 on a VCP 215 volume is its 12.0 and 0.5 on VCP 31 is its 0.5.
TILTS = (0.5, 0.9, 1.3, 1.8, 2.4, 3.1, 4.0, 5.1, 6.4, 8.0, 10.0, 12.0,
         14.0, 16.7, 19.5)
# Farther than this from every cut the volume has, a tilt is not in it
# (19.5 in clear-air VCP 35 tops out at 6.4) and the volume gives no frame.
TILT_TOL = 1.2

# The analysis products (nexrad_l2_analysis) ride the same grammar. DV and
# SRV are made from one velocity sweep, so they carry a tilt like a moment
# does (L2SRV@0.5); the column products are made from the whole volume and
# carry none (L2MESH), so the tilt picker leaves them where they are.
SWEEP_PRODUCTS = ("DV", "SRV")
VOLUME_PRODUCTS = ("ET", "VIL", "VILD", "MESH", "POSH")
PRODUCT_TITLES = {
    "DV": "Dealiased Velocity",
    "SRV": "Storm-Relative Velocity",
    "ET": "Echo Tops (18 dBZ)",
    "VIL": "Vertically Integrated Liquid",
    "VILD": "VIL Density",
    "MESH": "Maximum Expected Size of Hail",
    "POSH": "Probability of Severe Hail",
}
_TILTED = MOMENTS + SWEEP_PRODUCTS

_CODE_RE = re.compile(r"^L2([A-Z]{2,4})(?:@(\d{1,2}(?:\.\d)?))?$")


def make_code(moment, tilt=None):
    moment = moment.upper()
    if moment in VOLUME_PRODUCTS:
        return f"L2{moment}"
    return f"L2{moment}@{float(tilt):.1f}"


def parse_code(code):
    """(moment, tilt) of a Level II code, or None for anything else. A
    column product's tilt is None."""
    m = _CODE_RE.match(str(code or "").strip().upper())
    if not m:
        return None
    name, tilt = m.group(1), m.group(2)
    if name in _TILTED and tilt is not None:
        return name, float(tilt)
    if name in VOLUME_PRODUCTS and tilt is None:
        return name, None
    return None


def is_l2(code):
    return parse_code(code) is not None


def is_volume_product(code):
    got = parse_code(code)
    return got is not None and got[1] is None


def with_tilt(code, tilt):
    """The same moment at another tilt (the rail's tilt picker); a column
    product, which has no tilt, comes back as it was."""
    got = parse_code(code)
    if not got or got[1] is None:
        return code
    return make_code(got[0], tilt)


def slug(code):
    """A file-system name for the code: L2VEL@0.5 -> L2VEL_E005, L2MESH ->
    L2MESH."""
    moment, tilt = parse_code(code)
    if tilt is None:
        return f"L2{moment}"
    return f"L2{moment}_E{int(round(tilt * 10)):03d}"


# --------------------------------------------------------------------------
# Listing: which volumes exist. Anonymous S3 ListObjectsV2, read with a few
# regexes -- no boto, no XML stack.
# --------------------------------------------------------------------------
class L2Unreachable(RuntimeError):
    """The bucket did not answer a listing (as against: listed nothing)."""

    def __init__(self, why):
        super().__init__(f"the AWS NEXRAD Level II bucket is not answering "
                         f"({why})")
        self.why = why


_KEY_RE = re.compile(r"<Key>([^<]+)</Key>")
_PFX_RE = re.compile(r"<Prefix>([^<]+)</Prefix>")
_TOKEN_RE = re.compile(r"<NextContinuationToken>([^<]+)</NextContinuationToken>")
_VOL_RE = re.compile(r"^([A-Z0-9]{4})(\d{8})_(\d{6})(?:_V(\d\d))?$")
_CHUNK_RE = re.compile(r"(\d{8})-(\d{6})-(\d{3})-([SIE])$")


def _session():
    import requests
    s = requests.Session()
    s.headers["User-Agent"] = UA
    return s


def _list(base, prefix, delimiter=None, timeout=20, session=None):
    """(keys, common prefixes) under `prefix`, every page of them."""
    s = session or _session()
    keys, pfx, token = [], [], None
    for _page in range(20):
        params = {"list-type": "2", "prefix": prefix}
        if delimiter:
            params["delimiter"] = delimiter
        if token:
            params["continuation-token"] = token
        try:
            r = s.get(base + "/", params=params, timeout=timeout)
        except Exception as e:                           # noqa: BLE001
            raise L2Unreachable(type(e).__name__) from e
        if r.status_code != 200:
            raise L2Unreachable(f"HTTP {r.status_code}")
        keys += _KEY_RE.findall(r.text)
        # The request's own <Prefix> echoes back first; CommonPrefixes follow.
        pfx += [p for p in _PFX_RE.findall(r.text) if p != prefix]
        m = _TOKEN_RE.search(r.text)
        if not m:
            break
        token = m.group(1)
    return keys, pfx


@dataclass
class VolRef:
    """One volume scan: where it is, and when it began."""
    icao: str
    key: str                      # cache name: ICAOYYYYMMDD_HHMMSS
    valid: datetime               # volume start, UTC
    archive: str = ""             # full archive URL ("" = not archived yet)
    chunk_dir: str = ""           # "ICAO/<n>/" while it is live
    chunk_keys: list = field(default_factory=list)

    @property
    def live(self):
        return bool(self.chunk_dir) and not self.archive


def _stamp(d8, t6):
    return datetime.strptime(d8 + t6, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def archive_volumes(icao, day, session=None):
    """[VolRef] the archive lists for one UTC day, oldest first (the MDM
    side files and anything that is not a V0x volume are left out)."""
    icao = icao.upper()
    keys, _ = _list(ARCHIVE, f"{day:%Y/%m/%d}/{icao}/", session=session)
    out = []
    for k in keys:
        name = k.rsplit("/", 1)[-1]
        m = _VOL_RE.match(name)
        if not m or m.group(1) != icao:
            continue
        out.append(VolRef(icao, f"{icao}{m.group(2)}_{m.group(3)}",
                          _stamp(m.group(2), m.group(3)),
                          archive=f"{ARCHIVE}/{k}"))
    out.sort(key=lambda v: v.valid)
    return out


def live_volumes(icao, after=None, session=None, max_probe=3):
    """[VolRef] of the chunk directories whose volume began after `after`
    (the newest archived volume), oldest first: the one the radar is
    scanning now, and one just finished whose archive file is not up yet.

    The directories are numbered 1..999 round and round with no dates, so
    the newest is the end of a run: a number that is there whose successor
    is not. A day holds a few such ends (outages leave gaps); the likeliest
    few are asked for their first chunk's time, and the newest wins."""
    icao = icao.upper()
    s = session or _session()
    _keys, pfx = _list(CHUNKS, f"{icao}/", delimiter="/", session=s)
    nums = set()
    for p in pfx:
        with contextlib.suppress(ValueError, IndexError):
            nums.add(int(p.strip("/").split("/")[1]))
    if not nums:
        return []
    ends = [n for n in nums if (n % 999) + 1 not in nums]
    # The directory being written is followed by the long run the bucket has
    # already expired (a day or two of volumes is kept out of 999 numbers);
    # an outage leaves only a short gap. Longest gap first.
    ring = sorted(nums)

    def gap(n):
        later = [m for m in ring if m > n]
        nxt = later[0] if later else ring[0] + 999
        return nxt - n
    ends = sorted(ends, key=gap, reverse=True)[:max_probe]
    seen = []
    for n in ends:
        for k in (n, (n - 2) % 999 + 1):          # the end, and the one before
            if k not in nums or any(v[0] == k for v in seen):
                continue
            keys, _ = _list(CHUNKS, f"{icao}/{k}/", session=s)
            stamps = [_CHUNK_RE.search(x) for x in keys]
            stamps = [m for m in stamps if m]
            if not stamps:
                continue
            t0 = _stamp(stamps[0].group(1), stamps[0].group(2))
            seen.append((k, t0, sorted(keys)))
    out = []
    for k, t0, keys in seen:
        if after is not None and t0 <= after:
            continue
        name = f"{icao}{t0:%Y%m%d_%H%M%S}"
        out.append(VolRef(icao, name, t0, chunk_dir=f"{icao}/{k}/",
                          chunk_keys=keys))
    out.sort(key=lambda v: v.valid)
    # Nothing older than an hour is "live": a site that went down leaves its
    # last directory behind as the end of a run.
    horizon = datetime.now(timezone.utc) - timedelta(hours=1)
    return [v for v in out if v.valid > horizon]


def recent_volumes(icao, n, now=None, max_days=3, live=True, session=None):
    """The N newest volumes, oldest first: the archive walked back day by
    day, then the live volume(s) past its newest. Raises L2Unreachable
    when the first listing fails; a later failure keeps what was found."""
    s = session or _session()
    now = now or datetime.now(timezone.utc)
    vols = []
    for back in range(max_days):
        try:
            got = archive_volumes(icao, now - timedelta(days=back), session=s)
        except L2Unreachable:
            if not vols:
                raise
            break
        vols = got + vols
        if len(vols) >= n:
            break
    if live:
        try:
            vols += live_volumes(icao, vols[-1].valid if vols else None,
                                 session=s)
        except L2Unreachable as e:
            log.warning("Level II chunks listing failed (%s); archive only.", e)
    return vols[-n:] if n else vols


def cached_volumes(icao, root=None):
    """[VolRef] of the volumes on disk for `icao` (the pane's Level II
    cache), oldest first, from their file names alone: no listing, no
    fetch. What a probe or a cross-section can read without waiting."""
    d = os.path.join(root or cache_root(), icao.upper())
    out = []
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for name in names:
        m = re.fullmatch(rf"({icao.upper()})(\d{{8}})_(\d{{6}})", name)
        if not m or not os.path.exists(os.path.join(d, name + ".json")):
            continue
        try:
            valid = _stamp(m.group(2), m.group(3))
        except ValueError:
            continue
        out.append(VolRef(icao.upper(), name, valid))
    out.sort(key=lambda r: r.valid)
    return out


def cached_volume_at(icao, when, slop_s=8 * 60, root=None):
    """The cached volume nearest `when` (a datetime), within `slop_s`, as a
    Volume that reads its file and never fetches; None without one."""
    best, gap = None, float(slop_s)
    for ref in cached_volumes(icao, root=root):
        g = abs((ref.valid - when).total_seconds())
        if g <= gap:
            best, gap = ref, g
    if best is None:
        return None
    return Volume(path=os.path.join(root or cache_root(), icao.upper(),
                                    best.key))


def newest_volume(icao, now=None):
    """Start time of the newest volume either wire lists, or None when that
    cannot be told (the pane's catch-up asks this before it starts a lane)."""
    try:
        got = recent_volumes(icao, 1, now=now, max_days=2)
    except Exception:                                    # noqa: BLE001
        return None
    return got[-1].valid if got else None


# --------------------------------------------------------------------------
# The byte layer: records and messages.
# --------------------------------------------------------------------------
VOL_HDR = 24
CTM = 12
MSG_HDR = 16
BLOCK = 2432                  # a legacy message's fixed size (CTM .. FCS)
# Message 31's radial status (ICD 2620002): 0 start of cut, 1 middle, 2 end
# of cut, 3 start of volume, 4 end of volume, 5 start of the last cut.
_END_CUT = (2, 4)


def _messages(raw):
    """(offset, length, type) of every message in a decompressed record,
    by MetPy's own sizing rule (Level2File._read_data)."""
    q, n = 0, len(raw)
    while q + CTM + MSG_HDR <= n:
        size_hw, _ch, typ = struct.unpack_from(">HBB", raw, q + CTM)
        nb = BLOCK
        if size_hw:
            if size_hw == 65535:
                ns, sn = struct.unpack_from(">HH", raw, q + CTM + 12)
                nb = (ns << 16 | sn) + CTM
            elif typ in (29, 31):
                nb = CTM + 2 * size_hw
        yield q, nb, typ
        q += nb


def _m31(raw, q):
    """(el_num, status, el_angle, az_spacing, ms_of_day, jdate) of the
    message 31 at q."""
    b = q + CTM + MSG_HDR
    t_ms, jdate = struct.unpack_from(">LH", raw, b + 4)
    spacing, status, el = struct.unpack_from(">BBB", raw, b + 20)
    ang = struct.unpack_from(">f", raw, b + 24)[0]
    return el, status, ang, {1: 0.5, 2: 1.0}.get(spacing, 1.0), t_ms, jdate


def _m31_moments(raw, q):
    """Names of the data moments (REF, VEL, ...) one message 31 carries."""
    b = q + CTM + MSG_HDR
    nblk = struct.unpack_from(">H", raw, b + 30)[0]
    names = []
    for i in range(min(nblk, 16)):
        ptr = struct.unpack_from(">L", raw, b + 32 + 4 * i)[0]
        if ptr and raw[b + ptr:b + ptr + 1] == b"D":
            names.append(raw[b + ptr + 1:b + ptr + 4].decode("ascii", "replace").strip())
    return names


def _epoch_ms(jdate, t_ms):
    return (int(jdate) - 1) * 86_400_000 + int(t_ms)


@contextlib.contextmanager
def _quiet_metpy():
    """MetPy logs every unknown message type and every cut it was not shown
    ("Missed elevation"): by design here, and noise in a lane's log."""
    lg = logging.getLogger("metpy.io.nexrad")
    was = lg.level
    lg.setLevel(logging.ERROR)
    try:
        yield
    finally:
        lg.setLevel(was)


def _plan(hdr, rec):
    """The VCP out of the metadata record: (vcp number, [(angle, kind)]),
    kind 'S' surveillance (REF + dual-pol), 'D' Doppler (VEL/SW, REF short),
    'B' both (batch and staggered-PRT cuts). None when it cannot be read."""
    from metpy.io import Level2File
    try:
        with _quiet_metpy():
            f = Level2File(io.BytesIO(hdr + rec))
        vcp = getattr(f, "vcp_info", None)
        if vcp is None or not getattr(vcp, "els", None):
            return None
        cuts = []
        for e in vcp.els:
            wf = str(getattr(e, "waveform", "") or "")
            kind = ("S" if "Surveillance" in wf else
                    "D" if "Doppler" in wf else "B")
            cuts.append([round(float(e.el_angle), 4), kind])
        return int(getattr(vcp, "num", 0) or 0), cuts
    except Exception as e:                               # noqa: BLE001
        log.warning("Level II metadata unreadable (%s)", e)
        return None


# --------------------------------------------------------------------------
# One volume's cache file and its index.
# --------------------------------------------------------------------------
def cache_root():
    import fb_paths
    return os.path.join(fb_paths.CACHE_DIR, "nexrad_l2")


class _Lock:
    """An exclusive lock on a file beside the volume: the panes of a quad
    view often want the same volume at once, and one fetches while the
    others wait and then find the records already there."""

    def __init__(self, path):
        self.path = path
        self.f = None

    def __enter__(self):
        self.f = open(self.path, "a+b")
        try:
            import fcntl
            fcntl.flock(self.f.fileno(), fcntl.LOCK_EX)
        except ImportError:                              # pragma: no cover
            import msvcrt
            self.f.seek(0)
            for _ in range(600):
                try:
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
        return self

    def __exit__(self, *exc):
        try:
            try:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
            except ImportError:                          # pragma: no cover
                import msvcrt
                self.f.seek(0)
                with contextlib.suppress(OSError):
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.f.close()


INDEX_VERSION = 1


def _blank_index():
    return {"v": INDEX_VERSION, "size": 0, "records": [], "cuts": {},
            "plan": None, "vcp": None, "complete": False}


class Volume:
    """A volume's cache file, grown from the front as cuts are wanted.

    `ref` says where it can be fetched; a Volume built from a bare path
    (a saved file, a test fixture) reads what the file holds and never
    fetches."""

    def __init__(self, ref=None, path=None, root=None):
        if ref is None and path is None:
            raise ValueError("a Volume needs a VolRef or a path")
        self.ref = ref
        if path is None:
            d = os.path.join(root or cache_root(), ref.icao.upper())
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, ref.key)
        self.path = path
        self.idx_path = path + ".json"
        self._idx = None

    # -- index ---------------------------------------------------------------
    def index(self, reload=False):
        if self._idx is not None and not reload:
            return self._idx
        idx = None
        with contextlib.suppress(OSError, ValueError):
            with open(self.idx_path, encoding="utf-8") as f:
                idx = json.load(f)
        if not isinstance(idx, dict) or idx.get("v") != INDEX_VERSION:
            idx = _blank_index()
            if self.ref is None and os.path.exists(self.path):
                idx = self._index_file()
        self._idx = idx
        return idx

    def _save_index(self, idx):
        if self.ref is None:
            self._idx = idx
            return                    # a bare file is indexed in memory only
        tmp = self.idx_path + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(idx, f, separators=(",", ":"))
        os.replace(tmp, self.idx_path)
        self._idx = idx

    def _index_file(self):
        """Index a whole file already on disk (a fixture, a saved volume)."""
        idx = _blank_index()
        with open(self.path, "rb") as f:
            data = f.read()
        if data[:2] == b"BZ":
            data = bz2.decompress(data)     # whole-file compression (old archive)
        o = VOL_HDR
        idx["size"] = VOL_HDR
        while o + 4 <= len(data):
            n = abs(int.from_bytes(data[o:o + 4], "big", signed=True))
            if o + 4 + n > len(data):
                break
            _add_record(idx, data[:VOL_HDR], data[o:o + 4 + n], o)
            o += 4 + n
            idx["size"] = o
        idx["complete"] = True
        return idx

    def header(self):
        with open(self.path, "rb") as f:
            return f.read(VOL_HDR)

    # -- fetch -----------------------------------------------------------------
    def fetch(self, stop=None, session=None):
        """Grow the file from the front until stop(index) says enough, or
        the volume ends. Returns the index. Fetches nothing for a bare file,
        a volume already complete, or one that already satisfies `stop`."""
        idx = self.index()
        if self.ref is None or idx.get("complete") or (stop and stop(idx)):
            return idx
        with _Lock(self.path + ".lock"):
            idx = self.index(reload=True)    # another lane may have grown it
            if idx.get("complete") or (stop and stop(idx)):
                return idx
            s = session or _session()
            wires = [self._from_chunks, self._from_archive]
            if not self.ref.live:
                wires.reverse()
            for wire in wires:
                try:
                    if wire(idx, stop, s):
                        break
                except L2Unreachable as e:
                    log.warning("Level II %s: %s", self.ref.key, e)
            self._save_index(idx)
        return idx

    def _open_for_append(self, idx):
        f = open(self.path, "r+b" if os.path.exists(self.path) else "w+b")
        # A killed fetch may have written past what the index vouches for.
        f.truncate(idx["size"])
        f.seek(idx["size"])
        return f

    def _take(self, idx, buf, f, stop):
        """Records out of the front of `buf` into the file and the index.
        Returns (bytes consumed, stop now)."""
        o = 0
        if idx["size"] == 0:
            if len(buf) < VOL_HDR:
                return 0, False
            f.write(bytes(buf[:VOL_HDR]))
            idx["size"] = VOL_HDR
            o = VOL_HDR
        hdr = None
        while len(buf) - o >= 4:
            n = abs(int.from_bytes(buf[o:o + 4], "big", signed=True))
            if len(buf) - o < 4 + n:
                break
            rec = bytes(buf[o:o + 4 + n])
            if hdr is None:
                hdr = self._hdr_bytes(f)
            _add_record(idx, hdr, rec, idx["size"])
            f.write(rec)
            idx["size"] += len(rec)
            o += 4 + n
            if n and int.from_bytes(rec[:4], "big", signed=True) < 0:
                idx["complete"] = True       # a negative size closes a volume
            if stop and stop(idx):
                return o, True
        return o, False

    @staticmethod
    def _hdr_bytes(f):
        pos = f.tell()
        f.seek(0)
        h = f.read(VOL_HDR)
        f.seek(pos)
        return h

    def _from_archive(self, idx, stop, s):
        """HTTP Range from where the file ends. True when the fetch is done
        (stopped, or the volume is whole); False when the archive has no
        such file yet."""
        if not self.ref.archive:
            return False
        head = {"Range": f"bytes={idx['size']}-"} if idx["size"] else {}
        try:
            r = s.get(self.ref.archive, headers=head, stream=True,
                      timeout=(10, 60))
        except Exception as e:                           # noqa: BLE001
            raise L2Unreachable(type(e).__name__) from e
        with contextlib.closing(r):
            if r.status_code == 416:
                idx["complete"] = True
                return True
            if r.status_code in (403, 404):
                return False
            if r.status_code not in (200, 206):
                raise L2Unreachable(f"HTTP {r.status_code}")
            skip = idx["size"] if (r.status_code == 200 and idx["size"]) else 0
            buf = bytearray()
            with self._open_for_append(idx) as f:
                for block in r.iter_content(64 * 1024):
                    if skip:
                        cut = min(skip, len(block))
                        block = block[cut:]
                        skip -= cut
                    buf += block
                    used, done = self._take(idx, buf, f, stop)
                    del buf[:used]
                    if done:
                        return True
            if not buf:
                idx["complete"] = True
            return True

    def _from_chunks(self, idx, stop, s):
        """The live volume, chunk by chunk from the next one this file
        lacks. True when stopped or the volume's last chunk is in; False
        when the chunks give out first (the radar has not got there yet)."""
        if not self.ref.chunk_dir:
            return False
        keys = self.ref.chunk_keys
        have = len(idx["records"])
        if not keys or len(keys) <= have:
            keys, _ = _list(CHUNKS, self.ref.chunk_dir, session=s)
            self.ref.chunk_keys = keys
        by_num = {}
        for k in keys:
            m = _CHUNK_RE.search(k)
            if m:
                by_num[int(m.group(3))] = (k, m.group(4))
        with self._open_for_append(idx) as f:
            num = len(idx["records"]) + 1
            while num in by_num:
                key, kind = by_num[num]
                try:
                    r = s.get(f"{CHUNKS}/{key}", timeout=(10, 60))
                except Exception as e:                   # noqa: BLE001
                    raise L2Unreachable(type(e).__name__) from e
                if r.status_code != 200:
                    raise L2Unreachable(f"HTTP {r.status_code}")
                buf = bytearray(r.content)
                used, done = self._take(idx, buf, f, stop)
                if used != len(buf):
                    log.warning("Level II chunk %s: %d stray bytes", key,
                                len(buf) - used)
                if kind == "E":
                    idx["complete"] = True
                    return True
                if done:
                    return True
                num = len(idx["records"]) + 1
        return False

    # -- cuts --------------------------------------------------------------------
    def ensure_cut(self, moment, tilt, session=None):
        """Fetch through the cut that holds `moment` at `tilt`. Returns
        (el_num or None, index)."""
        def enough(idx):
            if not idx.get("plan") and not idx.get("complete"):
                return False
            el = choose_cut(idx, moment, tilt)
            if el is None:
                return True
            c = idx["cuts"].get(str(el))
            return bool(c and c["end"])
        idx = self.fetch(stop=enough, session=session)
        return choose_cut(idx, moment, tilt), idx

    def tilts(self):
        """The volume's cuts as (el_num, nominal angle, kind), from the VCP
        when the metadata said, else from the cuts seen."""
        idx = self.index()
        if idx.get("plan"):
            return [(i + 1, a, k) for i, (a, k) in enumerate(idx["plan"])]
        return [(int(e), round(c["a"], 2), _kind_of(c.get("m")))
                for e, c in sorted(idx["cuts"].items(), key=lambda x: int(x[0]))]

    def read_sweep(self, moment, tilt, session=None):
        """The Sweep of `moment` nearest `tilt`, or None: no such cut in this
        volume, or (live) the radar has not finished it yet."""
        el, idx = self.ensure_cut(moment, tilt, session=session)
        if el is None:
            return None
        return self.read_cut(el, moment, idx)

    def read_cut(self, el, moment, idx=None):
        """The Sweep of `moment` in cut `el` (1-based), decoded from that
        cut's records alone."""
        idx = idx or self.index()
        cut = idx["cuts"].get(str(el))
        if not cut or not (cut["end"] or idx.get("complete")):
            return None
        want = ("PHI", "RHO", "REF") if moment == "KDP" else (moment,)
        msgs = []
        with open(self.path, "rb") as f:
            hdr = f.read(VOL_HDR)
            for ri in cut["recs"]:
                off, clen = idx["records"][ri]
                f.seek(off + 4)
                raw = bz2.decompress(f.read(clen))
                for q, nb, typ in _messages(raw):
                    if typ == 31 and raw[q + CTM + MSG_HDR + 22] == el:
                        msgs.append(raw[q:q + nb])
        if not msgs:
            return None
        radials = _decode(hdr + b"".join(msgs), el, want)
        del msgs
        if not radials:
            return None
        nominal = None
        if idx.get("plan") and el <= len(idx["plan"]):
            nominal = idx["plan"][el - 1][0]
        if moment == "KDP":
            phi = _sweep_from(radials, "PHI", el, nominal, idx)
            if phi is None:
                return None
            rho = _sweep_from(radials, "RHO", el, nominal, idx)
            ref = _sweep_from(radials, "REF", el, nominal, idx)
            return kdp_sweep(phi, rho, ref)
        return _sweep_from(radials, moment, el, nominal, idx)


def _kind_of(moments):
    m = set(moments or ())
    if "VEL" in m and ("ZDR" in m or "RHO" in m):
        return "B"
    if "VEL" in m:
        return "D"
    return "S"


def _add_record(idx, hdr, rec, offset):
    """Index one record (4-byte size + bzip2) that sits at `offset`."""
    i = len(idx["records"])
    n = len(rec) - 4
    idx["records"].append([offset, n])
    try:
        raw = bz2.decompress(rec[4:])
    except (OSError, ValueError) as e:
        log.warning("Level II record %d undecodable (%s)", i, e)
        return
    for q, _nb, typ in _messages(raw):
        if typ != 31:
            continue
        el, status, ang, spacing, t_ms, jdate = _m31(raw, q)
        c = idx["cuts"].get(str(el))
        if c is None:
            c = idx["cuts"][str(el)] = {
                "recs": [], "n": 0, "a": 0.0, "az": spacing,
                "t0": _epoch_ms(jdate, t_ms), "end": False,
                "m": _m31_moments(raw, q)}
        if not c["recs"] or c["recs"][-1] != i:
            c["recs"].append(i)
        c["a"] = (c["a"] * c["n"] + ang) / (c["n"] + 1)
        c["n"] += 1
        c["t1"] = _epoch_ms(jdate, t_ms)
        if status in _END_CUT:
            c["end"] = True
    if i == 0 and not idx.get("plan"):
        got = _plan(hdr, rec)
        if got:
            idx["vcp"], idx["plan"] = got


# Which cut kinds carry which moment, best first: reflectivity reads farthest
# on the surveillance cut, velocity and width live on the Doppler one, the
# dual-pol trio (and the KDP made from it) on the surveillance one.
_CARRIES = {
    "REF": ("S", "B", "D"),
    "VEL": ("D", "B"),
    "SW": ("D", "B"),
    "ZDR": ("S", "B"),
    "RHO": ("S", "B"),
    "PHI": ("S", "B"),
    "KDP": ("S", "B"),
}


def choose_cut(idx, moment, tilt):
    """The cut (1-based el_num) that shows `moment` nearest `tilt`: the
    nearest angle first, then the kind of cut that carries the moment best,
    then the earliest (the first 0.5 of a SAILS volume). The VCP plan
    decides when there is one; a cut already seen answers by the moments it
    actually carries. None when nothing is within TILT_TOL."""
    prefs = _CARRIES.get(moment, ("S", "B", "D"))
    best = None
    plan = idx.get("plan")
    if plan:
        cands = [(i + 1, a, k) for i, (a, k) in enumerate(plan)]
    else:
        cands = [(int(e), c["a"], _kind_of(c.get("m")))
                 for e, c in idx.get("cuts", {}).items()]
    for el, ang, kind in cands:
        seen = idx.get("cuts", {}).get(str(el))
        if seen and seen.get("m"):
            names = set(seen["m"])
            if moment == "KDP":
                ok = "PHI" in names
            else:
                ok = moment in names
            rank = prefs.index(kind) if kind in prefs else len(prefs)
            if not ok:
                continue
        else:
            if kind not in prefs:
                continue
            rank = prefs.index(kind)
        d = abs(float(ang) - float(tilt))
        if d > TILT_TOL:
            continue
        key = (round(d, 1), rank, el)
        if best is None or key < best[0]:
            best = (key, el)
    return best[1] if best else None


def tilt_cuts(idx, moment, tilt):
    """Every cut (1-based el_num, in scan order) that shows `moment` at the
    angle choose_cut picks for `tilt`, of the same kind: one in most
    volumes; two to four where the radar goes back down to its lowest tilt
    mid-volume (SAILS, MESO-SAILS) -- the passes Level III sends as N0B
    after N0B, and a Level II loop drawing only the first ran at half their
    pace. [] when choose_cut finds none."""
    first = choose_cut(idx, moment, tilt)
    if first is None:
        return []
    plan = idx.get("plan")
    if plan:
        cands = [(i + 1, float(a), k) for i, (a, k) in enumerate(plan)]
    else:
        cands = [(int(e), float(c["a"]), _kind_of(c.get("m")))
                 for e, c in idx.get("cuts", {}).items()]
    by = {el: (a, k) for el, a, k in cands}
    if first not in by:
        return [first]
    a0, k0 = by[first]
    need = "PHI" if moment == "KDP" else moment
    out = []
    for el, a, k in sorted(cands):
        if abs(a - a0) > 0.1 or k != k0:
            continue
        seen = idx.get("cuts", {}).get(str(el))
        if seen and seen.get("m") and need not in seen["m"]:
            continue
        out.append(el)
    return out or [first]


def cut_done(idx, el):
    """Whether cut `el` is all in the cache file (or the volume is)."""
    c = idx.get("cuts", {}).get(str(el))
    return bool(c and c.get("end")) or bool(idx.get("complete"))


# --------------------------------------------------------------------------
# Decode: MetPy reads the filtered messages; every moment but the wanted
# ones is dropped as each radial is read, and the kept ones are packed back
# to their gate codes at once.
# --------------------------------------------------------------------------
_FOLD = -99999.0     # MetPy's RANGE_FOLD, made tellable from MISSING (NaN)


def _decoder():
    from metpy.io import Level2File

    class _Only(Level2File):
        RANGE_FOLD = _FOLD

        def __init__(self, fobj, keep):
            self._keep = {k.encode() for k in keep}
            super().__init__(fobj)

        def _decode_msg31(self, msg_hdr):
            super()._decode_msg31(msg_hdr)
            rad = self.sweeps[-1][-1]
            for name in list(rad.moments):
                if name not in self._keep:
                    del rad.moments[name]
                    continue
                hdr, vals = rad.moments[name]
                rad.moments[name] = (hdr, _codes(vals, hdr))
    return _Only


def _codes(vals, hdr):
    """MetPy's scaled float64 back to the gate codes: 0 below threshold,
    1 range folded, the rest value * scale + offset."""
    dt = np.uint16 if int(hdr.data_size) > 8 else np.uint8
    out = np.zeros(vals.shape, dtype=dt)
    ok = np.isfinite(vals)
    fold = vals == _FOLD
    good = ok & ~fold
    out[good] = np.clip(np.rint(vals[good] * hdr.scale + hdr.offset), 2,
                        np.iinfo(dt).max).astype(dt)
    out[fold] = 1
    return out


_DECODER = None


def _decode(buf, el, keep):
    """The radials of cut `el` in `buf` (volume header + raw messages)."""
    global _DECODER
    if _DECODER is None:
        _DECODER = _decoder()
    with _quiet_metpy():
        f = _DECODER(io.BytesIO(buf), keep)
    if len(f.sweeps) < el:
        return []
    return f.sweeps[el - 1]


@dataclass
class Sweep:
    """One moment of one cut on a regular azimuth grid.

    Row k spans azimuths [k*spacing, (k+1)*spacing); a row the radar did not
    fill is all code 0 (and NaN in az/elev). Gates run from first_gate_km
    at gate_km apart, centers. `codes` are the radar's own levels (uint8, or
    uint16 for 16-bit moments): 0 no data, 1 range folded, else
    (code - offset) / scale in `unit`. A derived sweep (KDP) carries
    float32 `data` instead. Velocity and width are m/s, as the radar
    reports them."""
    icao: str
    moment: str
    el_num: int
    tilt: float                       # the VCP's nominal angle (or the mean)
    az_spacing: float
    first_gate_km: float
    gate_km: float
    az: np.ndarray                    # float32 [rows], true center azimuths
    elev: np.ndarray                  # float32 [rows]
    dt_s: np.ndarray                  # float32 [rows], seconds after t0
    t0: datetime
    t1: datetime
    codes: np.ndarray = None
    scale: float = 1.0
    offset: float = 0.0
    data: np.ndarray = None           # float32, derived moments only
    unit: str = ""
    nyquist_ms: float = float("nan")
    unamb_km: float = float("nan")
    vcp: int = 0
    lat: float = float("nan")
    lon: float = float("nan")
    alt_m: float = float("nan")       # feedhorn above sea level
    derived: str = ""                 # how a derived moment was made

    @property
    def shape(self):
        return (self.codes if self.codes is not None else self.data).shape

    @property
    def nbytes(self):
        arrs = (self.codes, self.data, self.az, self.elev, self.dt_s)
        return int(sum(a.nbytes for a in arrs if a is not None))

    def values(self):
        """float32 in `unit`, NaN where there is no data (or it folded)."""
        if self.data is not None:
            return self.data
        v = (self.codes.astype(np.float32) - np.float32(self.offset)) \
            / np.float32(self.scale)
        v[self.codes <= 1] = np.nan
        return v

    def fold(self):
        """bool: the gates the radar marked range folded."""
        if self.codes is None:
            return np.zeros(self.shape, dtype=bool)
        return self.codes == 1

    def az_edges(self):
        return (np.arange(self.shape[0] + 1, dtype=np.float32)
                * np.float32(self.az_spacing))

    def range_edges_km(self):
        g = self.first_gate_km - self.gate_km / 2.0
        return (g + np.arange(self.shape[1] + 1, dtype=np.float32)
                * np.float32(self.gate_km))

    @property
    def elevation(self):
        """The cut's mean measured elevation angle, degrees."""
        with np.errstate(all="ignore"):
            m = np.nanmean(self.elev)
        return float(m) if np.isfinite(m) else float(self.tilt)

    @property
    def resolution(self):
        """'0.5° × 250 m' -- what the bar says the picture is."""
        return f"{self.az_spacing:g}° × {int(round(self.gate_km * 1000))} m"


_UNITS = {"REF": "dBZ", "VEL": "m/s", "SW": "m/s", "ZDR": "dB", "RHO": "",
          "PHI": "°", "KDP": "°/km"}


def _sweep_from(radials, moment, el, nominal, idx):
    name = moment.encode()
    rows = [r for r in radials if name in r.moments]
    if not rows:
        return None
    spacing = float(rows[0].header.az_spacing or 1.0)
    nrow = int(round(360.0 / spacing))
    ng = max(len(r.moments[name][1]) for r in rows)
    hdr0 = rows[0].moments[name][0]
    codes = np.zeros((nrow, ng), dtype=rows[0].moments[name][1].dtype)
    az = np.full(nrow, np.nan, dtype=np.float32)
    elev = np.full(nrow, np.nan, dtype=np.float32)
    tms = np.full(nrow, np.nan, dtype=np.float64)
    for r in rows:
        h = r.header
        k = int(float(h.az_angle) // spacing) % nrow
        c = r.moments[name][1]
        codes[k, :len(c)] = c
        codes[k, len(c):] = 0
        az[k] = h.az_angle
        elev[k] = h.el_angle
        tms[k] = _epoch_ms(h.date, h.time_ms)
    t0ms = float(np.nanmin(tms))
    t1ms = float(np.nanmax(tms))
    first = rows[0]
    vc = first.vol_consts
    nyq = [r.radial_consts.nyq_vel for r in rows if r.radial_consts is not None]
    unamb = [r.radial_consts.unamb_range for r in rows
             if r.radial_consts is not None]
    return Sweep(
        icao=(first.header.stid or b"").decode("ascii", "replace"),
        moment=moment, el_num=el,
        tilt=round(float(nominal), 2) if nominal is not None
        else round(float(np.nanmean(elev)), 2),
        az_spacing=spacing, first_gate_km=float(hdr0.first_gate),
        gate_km=float(hdr0.gate_width), az=az, elev=elev,
        dt_s=((tms - t0ms) / 1000.0).astype(np.float32),
        t0=datetime.fromtimestamp(t0ms / 1000.0, tz=timezone.utc),
        t1=datetime.fromtimestamp(t1ms / 1000.0, tz=timezone.utc),
        codes=codes, scale=float(hdr0.scale), offset=float(hdr0.offset),
        unit=_UNITS.get(moment, ""),
        nyquist_ms=float(np.median(nyq)) if nyq else float("nan"),
        unamb_km=float(np.median(unamb)) if unamb else float("nan"),
        vcp=int(getattr(vc, "vcp", 0) or idx.get("vcp") or 0),
        lat=float(getattr(vc, "lat", np.nan)),
        lon=float(getattr(vc, "lon", np.nan)),
        alt_m=float(getattr(vc, "site_amsl", 0) or 0)
        + float(getattr(vc, "feedhorn_agl", 0) or 0))


# --------------------------------------------------------------------------
# KDP from PHI: half the range slope of differential phase, fit by least
# squares over a sliding window along each radial. It is the textbook
# estimator, not the RPG's: no unfolding of PHI past 360 and no adaptive
# window, so heavy-rain cores are smoother and the fringes noisier than
# N0K. Gates with CC under 0.90 or reflectivity under 20 dBZ are left out:
# PHI there is mostly noise and backscatter phase.
# --------------------------------------------------------------------------
KDP_WINDOW_KM = 5.0
KDP_MIN_RHO = 0.90
KDP_MIN_REF = 20.0


def kdp_from_phi(phi, gate_km, rho=None, ref=None, window_km=KDP_WINDOW_KM):
    """float32 KDP (deg/km) from PHI (deg, NaN missing), same shape."""
    phi = np.asarray(phi, dtype=np.float32)
    ok = np.isfinite(phi)
    if rho is not None:
        ok &= np.nan_to_num(rho, nan=0.0) >= KDP_MIN_RHO
    if ref is not None:
        r = ref[:, :phi.shape[1]]
        if r.shape[1] < phi.shape[1]:
            r = np.pad(r, ((0, 0), (0, phi.shape[1] - r.shape[1])),
                       constant_values=np.nan)
        ok &= np.nan_to_num(r, nan=-99.0) >= KDP_MIN_REF
    w = max(3, int(round(window_km / gate_km)) | 1)
    x = (np.arange(phi.shape[1], dtype=np.float64) * gate_km)[None, :]
    y = np.where(ok, phi, 0.0).astype(np.float64)
    m = ok.astype(np.float64)

    def win(a):
        c = np.cumsum(np.pad(a, ((0, 0), (1, 0))), axis=1)
        s = c[:, w:] - c[:, :-w]
        h = w // 2
        return np.pad(s, ((0, 0), (h, w - 1 - h)), constant_values=0.0)
    n = win(m)
    sx = win(m * x)
    sy = win(y)
    sxx = win(m * x * x)
    sxy = win(y * x)
    den = n * sxx - sx * sx
    with np.errstate(all="ignore"):
        slope = (n * sxy - sx * sy) / den
    kdp = (0.5 * slope).astype(np.float32)
    kdp[~ok | (n < 0.6 * w) | ~np.isfinite(kdp)] = np.nan
    return np.clip(kdp, -2.0, 10.0)             # NaN stays NaN


def kdp_sweep(phi, rho=None, ref=None):
    """A derived Sweep of KDP on PHI's grid."""
    ref_v = None
    if ref is not None and abs(ref.gate_km - phi.gate_km) < 1e-6 \
            and abs(ref.first_gate_km - phi.first_gate_km) < 1e-6:
        ref_v = ref.values()
    kdp = kdp_from_phi(phi.values(), phi.gate_km,
                       rho.values() if rho is not None else None, ref_v)
    return Sweep(icao=phi.icao, moment="KDP", el_num=phi.el_num,
                 tilt=phi.tilt, az_spacing=phi.az_spacing,
                 first_gate_km=phi.first_gate_km, gate_km=phi.gate_km,
                 az=phi.az, elev=phi.elev, dt_s=phi.dt_s, t0=phi.t0,
                 t1=phi.t1, data=kdp, unit="°/km",
                 nyquist_ms=phi.nyquist_ms, unamb_km=phi.unamb_km,
                 vcp=phi.vcp, lat=phi.lat, lon=phi.lon, alt_m=phi.alt_m,
                 derived=f"from PHI, {KDP_WINDOW_KM:g} km fit")


# --------------------------------------------------------------------------
# The cache: a site keeps its newest volumes, and the whole Level II cache
# keeps under a byte budget (most files are prefixes of a volume, a MB or
# three; a whole stormy volume is 15-25 MB).
# --------------------------------------------------------------------------
KEEP_PER_SITE = 220                          # a 200-scan loop plus headroom
CACHE_BUDGET_MB = float(os.environ.get("FB_L2_CACHE_MB", "2048"))
_STALE_S = 600


def prune(icao=None, protect=(), root=None):
    """Oldest volumes go: past KEEP_PER_SITE at a site, then past the byte
    budget across every site. `protect` names cache keys just handed out."""
    root = root or cache_root()
    keep = set(protect)
    sites = [icao.upper()] if icao else []
    with contextlib.suppress(OSError):
        if not sites:
            sites = [d for d in os.listdir(root)
                     if os.path.isdir(os.path.join(root, d))]
    now = time.time()
    everything = []
    for site in sites:
        d = os.path.join(root, site)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        vols = []
        for n in names:
            p = os.path.join(d, n)
            if n.endswith(".tmp"):
                with contextlib.suppress(OSError):
                    if now - os.path.getmtime(p) > _STALE_S:
                        os.remove(p)
                continue
            if _VOL_RE.match(n):
                with contextlib.suppress(OSError):
                    vols.append((n, p, os.path.getsize(p)))
        vols.sort()                               # names sort by time
        for n, p, _sz in vols[:-KEEP_PER_SITE]:
            if n not in keep:
                _drop(p)
        everything += vols[-KEEP_PER_SITE:]
    if icao:
        # The budget is across every site: list the rest once.
        with contextlib.suppress(OSError):
            for site in os.listdir(root):
                if site == icao.upper():
                    continue
                d = os.path.join(root, site)
                if not os.path.isdir(d):
                    continue
                for n in os.listdir(d):
                    if _VOL_RE.match(n):
                        p = os.path.join(d, n)
                        with contextlib.suppress(OSError):
                            everything.append((n, p, os.path.getsize(p)))
    total = sum(sz for _n, _p, sz in everything)
    budget = CACHE_BUDGET_MB * 1e6
    for n, p, sz in sorted(everything, key=lambda e: e[0][4:]):
        if total <= budget:
            break
        if n in keep:
            continue
        _drop(p)
        total -= sz


def _drop(path):
    for p in (path, path + ".json", path + ".lock"):
        with contextlib.suppress(OSError):
            os.remove(p)

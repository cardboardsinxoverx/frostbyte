"""ECMWF open-data GRIB messages, fetched the fast way: the cloud mirrors
first, one kept-alive connection, the byte ranges side by side, and every
message kept on disk once it has been paid for.

WHY THIS EXISTS. forecast_maps used to read the open data the obvious way --
the ``.index`` sidecar, then one ``requests.get`` per message with a Range
header, all of it against data.ecmwf.int. Measured on a live ECMWF thickness
fan, 2026-09-19: one frame took 96 s of wall clock and 14 s of CPU. The other
82 s were spent asleep:

  * every request opened its own TLS connection and sat out forecast_maps'
    1.2 s politeness gap first -- about 25 requests a frame (the same index
    three times over, six messages a level, three levels, the surface, the
    rain), so 30 s of a frame was the gap alone;
  * the portal throttles by address, and six frame workers asking at once is
    exactly what it throttles: most levels drew two to four "429 Too Many
    Requests", each answered with a 4-8 s sleep;
  * three hours of that fan's first piece gave up altogether, and the rota
    filed them as hours "the model does not post".

Nothing was kept, either, so the next product to need the same 500 mb fields
paid for them all again.

What is different here:

  MIRRORS FIRST. ECMWF publishes the same files to a Google bucket and an AWS
  bucket, which sit behind no connection throttle (ecmwf_od.py and
  fb_ecmwf_point.py already read them this way, and for this reason). The
  portal is the last resort, asked one request at a time and believed when it
  says Retry-After.

  ONE SESSION, RANGES SIDE BY SIDE. A frame's 24 messages (16 MB) come down
  in about 3 s on a handful of kept-alive connections. Neither bucket answers
  a multi-range request usefully -- Google refuses it with a 400 and S3
  ignores the header and sends the whole 145 MB file -- so it is one range
  per request, several at a time.

  EVERY MESSAGE IS KEPT (fb_fcst_cache, 48 h). Output for a posted cycle never
  changes, so a message is keyed by cycle, step, parameter and level and never
  asked for twice: not by the next product off the same level, not by the next
  piece of the fan, not by the frame after this one that differences the same
  rain total. The index is kept the same way.

  A REPLY IS CHECKED before it is believed or kept: a GRIB message starts with
  'GRIB', ends with '7777' and says its own length. A cut-short or misplaced
  range is a failed mirror, not a field.

FORK. forecast_maps renders frame 0 in the parent and forks its frame workers
afterward; a Session carried across that fork would have two processes
writing into one TLS stream. The session is therefore per process (_session
checks the pid) and the inherited one is dropped unclosed.

Stdlib + requests only; eccodes is the caller's business.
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
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

try:
    import fb_fcst_cache
except Exception:                                        # noqa: BLE001
    fb_fcst_cache = None

log = logging.getLogger(__name__)

PORTAL = 'https://data.ecmwf.int/forecasts'
# Buckets first, the throttled portal last: same order, same reason, as
# ecmwf_od._MIRRORS and fb_ecmwf_point.MIRRORS.
MIRRORS = (
    'https://storage.googleapis.com/ecmwf-open-data',
    'https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com',
    PORTAL,
)
USER_AGENT = 'FrostByte/1.0 (frostbyte weather graphics)'

RANGE_THREADS = 6         # ranges in flight against a bucket
COALESCE_GAP = 65_536     # wanted messages this close ride one request
PORTAL_TRIES = 3
RETRY_AFTER_CAP_S = 20.0  # believe the portal's Retry-After, up to this

_SESSION = None
_SESSION_PID = None
_SESSION_LOCK = threading.Lock()
_GOOD_BASE = None         # the mirror that answered last; tried first
_INDEX = {}               # (run stamp, step, stream, type) -> [index entries]
# ...the newest few only. An ensemble step's index is 8,500 entries (fifty
# members of 170 records), and a fan that walked the whole run holding every
# one it had parsed would carry a few hundred MB of dicts it never reads
# again. A step dropped here comes back off disk (fb_fcst_cache) in a blink.
INDEX_KEPT = 12
# What this process has asked for, as (step, selectors): forecast_maps replays
# frame 0's list over the next piece's hours (see _start_next_piece_prefetch).
REQUESTS = []
REQUESTS_KEPT = 64
STATS = {'net_bytes': 0, 'net_requests': 0, 'disk_msgs': 0, 'net_msgs': 0}


class NotPosted(RuntimeError):
    """No mirror has this step of this cycle (a 404 everywhere). The text
    carries '404 Client Error' on purpose: forecast_maps._structural_400
    reads it as a reply about the request, not about the network, so nothing
    retries a file that is not there."""


def _stamp(run):
    return run.strftime('%Y%m%d%H') if hasattr(run, 'strftime') else str(run)


# WHICH of ECMWF's open-data systems this process reads: 'ifs' (the physical
# model) or 'aifs-single' (the AIFS, ECMWF's machine-learned forecast, posted
# under the same roof since 2025 with the same file naming) -- or 'aifs-ens',
# its 51-member ensemble (fb_ecmwf_ens). One per process,
# set by whoever owns the run (forecast_maps sets it from its model table);
# it is part of every cache key, because an IFS and an AIFS message for the
# same run, step and parameter are different forecasts with the same name.
PRODUCT = 'ifs'


def set_product(name):
    global PRODUCT
    name = str(name or 'ifs')
    if name != PRODUCT:
        PRODUCT = name
        _INDEX.clear()


# THE FILE TYPE is the last word of a file's name: 'fc' for the one forecast
# (oper, and the AIFS single run), and for the ENSEMBLE stream 'ef' (the IFS's
# fifty perturbed members in one file per step) or 'cf' / 'pf' (the AIFS ENS,
# which posts its control and its fifty members as two files). fb_ecmwf_ens
# reads those; everything else asks for 'fc' and keeps the keys it had.
def step_url(base, run, fhr, stream='oper', ftype='fc'):
    return (f"{base}/{run:%Y%m%d}/{run:%H}z/{PRODUCT}/0p25/{stream}/"
            f"{run:%Y%m%d%H}0000-{int(fhr)}h-{stream}-{ftype}.grib2")


def index_url(url):
    """The index sidecar REPLACES '.grib2' ('url + .index' 404s)."""
    return (url[:-len('.grib2')] if url.endswith('.grib2') else url) + '.index'


def _session():
    """This PROCESS's session. One made before a fork is never used after it
    (see FORK above), and never closed from the child either."""
    global _SESSION, _SESSION_PID
    pid = os.getpid()
    with _SESSION_LOCK:
        if _SESSION is None or _SESSION_PID != pid:
            import requests
            from requests.adapters import HTTPAdapter
            s = requests.Session()
            s.headers['User-Agent'] = USER_AGENT
            s.mount('https://', HTTPAdapter(pool_connections=4,
                                            pool_maxsize=RANGE_THREADS + 2))
            _SESSION, _SESSION_PID = s, pid
        return _SESSION


def mirror_order():
    good = _GOOD_BASE
    return ((good,) + tuple(m for m in MIRRORS if m != good)) if good \
        else MIRRORS


def _note_good(base):
    global _GOOD_BASE
    _GOOD_BASE = base


# ------------------------------- the index ---------------------------------
def _parse_index(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
            int(e['_offset']), int(e['_length'])
        except (ValueError, KeyError, TypeError):
            continue
        out.append(e)
    return out


def _cache_key(run, kind, parts, ext):
    if fb_fcst_cache is None:
        return None
    try:
        # the IFS keeps the keys it always had (a warm cache stays warm)
        source = 'ecmwf' if PRODUCT == 'ifs' else f'ecmwf-{PRODUCT}'
        return fb_fcst_cache.key(source, _stamp(run), kind, parts, ext)
    except Exception:                                    # noqa: BLE001
        return None


def _cache_get(k, min_bytes):
    if k is None:
        return None
    try:
        return fb_fcst_cache.lookup(k, min_bytes=min_bytes)
    except Exception:                                    # noqa: BLE001
        return None


def _cache_put(k, blob, min_bytes):
    if k is None:
        return
    try:
        fb_fcst_cache.store(k, blob, min_bytes=min_bytes)
    except Exception:                                    # noqa: BLE001
        pass


def _memo_index(memo, ents):
    _INDEX[memo] = ents
    while len(_INDEX) > INDEX_KEPT:
        _INDEX.pop(next(iter(_INDEX)))


def index(run, fhr, stream='oper', ftype='fc'):
    """The step's index entries (dicts with _offset/_length). From memory,
    then disk, then the first mirror that has the file. NotPosted when every
    mirror answers 404."""
    memo = (_stamp(run), int(fhr), stream, ftype)
    if memo in _INDEX:
        return _INDEX[memo]
    k = _cache_key(run, 'index', [stream, int(fhr)]
                   + ([ftype] if ftype != 'fc' else []), 'json')
    hit = _cache_get(k, 100)
    if hit:
        ents = _parse_index(hit.decode('utf-8', 'replace'))
        if ents:
            _memo_index(memo, ents)
            return ents
    last, missing = None, 0
    for base in mirror_order():
        url = index_url(step_url(base, run, fhr, stream, ftype))
        try:
            r = _get(base, url, timeout=45)
        except Exception as e:                           # noqa: BLE001
            last = e
            continue
        if r.status_code == 404:
            missing += 1
            last = f"404 at {base.split('/')[2]}"
            continue
        if r.status_code != 200:
            last = f"HTTP {r.status_code} at {base.split('/')[2]}"
            continue
        ents = _parse_index(r.text)
        if not ents:
            last = f"an empty index at {base.split('/')[2]}"
            continue
        _note_good(base)
        _cache_put(k, r.content, 100)
        _memo_index(memo, ents)
        return ents
    if missing == len(MIRRORS):
        raise NotPosted(f"404 Client Error: ECMWF open data has no "
                        f"F{int(fhr):03d} for the {_stamp(run)} run on any "
                        f"mirror (not posted yet, or already purged)")
    raise RuntimeError(f"ECMWF index for F{int(fhr):03d} unreachable ({last})")


def posted(run, stream='oper', timeout=15, ftype='fc'):
    """Is this cycle up? True when any mirror answers for its step-0 index.
    (A cycle posts F000 first, so this says 'started', as the probe it
    replaces always did.)"""
    for base in mirror_order():
        try:
            r = _session().head(index_url(step_url(base, run, 0, stream,
                                                   ftype)),
                                timeout=timeout, allow_redirects=True)
        except Exception:                                # noqa: BLE001
            continue
        if r.status_code == 200:
            _note_good(base)
            return True
    return False


# ------------------------------- the ranges --------------------------------
def _get(base, url, headers=None, timeout=120):
    """One GET. A bucket is asked once; the portal is asked politely -- a 429
    or 503 is waited out for as long as the portal itself says (Retry-After),
    a few times, because there is nowhere left to go after it."""
    tries = PORTAL_TRIES if base == PORTAL else 1
    r = None
    for k in range(tries):
        r = _session().get(url, headers=headers or {}, timeout=timeout)
        STATS['net_requests'] += 1
        if r.status_code not in (429, 503) or k == tries - 1:
            break
        try:
            wait = float(r.headers.get('Retry-After', ''))
        except ValueError:
            wait = 4.0 * (k + 1)
        wait = max(1.0, min(wait, RETRY_AFTER_CAP_S))
        log.warning(f"ECMWF portal is throttling ({r.status_code}); "
                    f"waiting {wait:.0f}s...")
        time.sleep(wait)
    return r


def whole_message(blob):
    """Is this one complete GRIB message? Magic at both ends, and (edition 2)
    the length it states is the length it has."""
    if len(blob) < 20 or blob[:4] != b'GRIB' or blob[-4:] != b'7777':
        return False
    if blob[7] == 2:
        return int.from_bytes(blob[8:16], 'big') == len(blob)
    return True


def coalesce(spans, gap=COALESCE_GAP):
    """[(offset, length)] -> merged [(offset, length)], joining neighbors no
    further apart than ``gap`` so they ride one request."""
    out = []
    for off, ln in sorted(set(spans)):
        if out and off - (out[-1][0] + out[-1][1]) <= gap:
            end = max(out[-1][0] + out[-1][1], off + ln)
            out[-1] = (out[-1][0], end - out[-1][0])
        else:
            out.append((off, ln))
    return out


def _fetch_span(base, url, off, ln):
    r = _get(base, url, headers={'Range': f'bytes={off}-{off + ln - 1}'})
    # 206 only. A 200 here is a server that ignored the Range header and is
    # sending the whole 145 MB file (S3 does that to a multi-range ask).
    if r.status_code != 206:
        raise RuntimeError(f"HTTP {r.status_code} for a byte range at "
                           f"{base.split('/')[2]}")
    body = r.content
    if len(body) != ln:
        raise RuntimeError(f"short read ({len(body)} of {ln} bytes) at "
                           f"{base.split('/')[2]}")
    STATS['net_bytes'] += len(body)
    return body


def _download(run, fhr, stream, picks, ftype='fc'):
    """{(offset, length): message bytes} for every pick, off the first mirror
    that serves each one whole. Raises when a message cannot be had."""
    want = {(int(e['_offset']), int(e['_length'])) for e in picks}
    got, last = {}, None
    for base in mirror_order():
        left = sorted(want - set(got))
        if not left:
            break
        url = step_url(base, run, fhr, stream, ftype)
        spans = coalesce(left)
        n_thr = 1 if base == PORTAL else min(RANGE_THREADS, len(spans))

        def one(span, base=base, url=url):
            try:
                return span, _fetch_span(base, url, *span), None
            except Exception as e:                       # noqa: BLE001
                return span, None, e

        if n_thr > 1:
            with ThreadPoolExecutor(n_thr) as ex:
                results = list(ex.map(one, spans))
        else:
            results = [one(sp) for sp in spans]
        landed = 0
        for (s_off, _s_ln), body, err in results:
            if err is not None:
                last = err
                continue
            for off, ln in left:
                if s_off <= off and off + ln <= s_off + len(body):
                    msg = body[off - s_off: off - s_off + ln]
                    if whole_message(msg):
                        got[(off, ln)] = msg
                        landed += 1
                    else:
                        last = RuntimeError(
                            f"a reply that is not a whole GRIB message at "
                            f"{base.split('/')[2]}")
        if landed:
            _note_good(base)
        if len(got) < len(want):
            log.warning(f"ECMWF F{int(fhr):03d}: {len(want) - len(got)} of "
                        f"{len(want)} message(s) did not come whole from "
                        f"{base.split('/')[2]} ({str(last)[:90]}); "
                        f"next mirror...")
    if len(got) < len(want):
        raise RuntimeError(f"ECMWF F{int(fhr):03d}: {len(want) - len(got)} "
                           f"message(s) unreachable on every mirror ({last})")
    return got


def select(entries, selectors):
    """Index entries matching ANY selector, in index order, once each. A
    selector is a dict matched as strings (param / levtype / levelist)."""
    picks = []
    for e in entries:
        for sel in selectors:
            if all(str(e.get(k, '')) == str(v) for k, v in sel.items()):
                picks.append(e)
                break
    return picks


def _msg_key(run, fhr, stream, e, ftype='fc'):
    return _cache_key(run, 'msg', {
        **({'type': ftype} if ftype != 'fc' else {}),
        'stream': stream, 'step': int(fhr), 'param': str(e.get('param', '')),
        'levtype': str(e.get('levtype', '')),
        'levelist': str(e.get('levelist', '')),
        'number': str(e.get('number', '')),
        # the index's own account of where it is: a re-disseminated file
        # lands on new keys instead of serving the old bytes
        'at': [int(e['_offset']), int(e['_length'])]}, 'grib2')


def fetch(run, fhr, selectors, stream='oper', ftype='fc', keep=True):
    """Concatenated GRIB bytes of every message in step ``fhr`` of cycle
    ``run`` that matches a selector. Disk first; only what is missing is
    asked for. Raises RuntimeError (NotPosted when the step is not up).

    ``keep=False`` is the ensemble's road (fb_ecmwf_ens): fifty members of a
    field are fifty messages that are read once, reduced to a mean, a spread
    and a few counts, and dropped -- keeping them would be 25-40 MB of disk
    per field per step for bytes nothing asks for twice (the REDUCTION is
    what fb_ecmwf_ens keeps). Such a fetch is not recorded for the next
    piece's prefetch either: that replays oper selectors."""
    if keep and len(REQUESTS) < REQUESTS_KEPT:
        REQUESTS.append((int(fhr), [dict(s) for s in selectors]))
    entries = index(run, fhr, stream, ftype)
    picks = select(entries, selectors)
    if not picks:
        raise RuntimeError(f"No index entries matched {selectors} in the "
                           f"ECMWF F{int(fhr):03d} index")
    have, missing = {}, []
    for e in picks:
        span = (int(e['_offset']), int(e['_length']))
        hit = (_cache_get(_msg_key(run, fhr, stream, e, ftype), 20)
               if keep else None)
        if hit and len(hit) == span[1] and whole_message(hit):
            have[span] = hit
        else:
            missing.append(e)
    STATS['disk_msgs'] += len(have)
    if missing:
        t0 = time.time()
        fresh = _download(run, fhr, stream, missing, ftype)
        STATS['net_msgs'] += len(fresh)
        for e in missing if keep else ():
            span = (int(e['_offset']), int(e['_length']))
            _cache_put(_msg_key(run, fhr, stream, e, ftype), fresh[span], 20)
        have.update(fresh)
        log.info(f"    ECMWF F{int(fhr):03d}: {len(fresh)} message(s), "
                 f"{sum(len(b) for b in fresh.values()) / 1e6:.1f} MB in "
                 f"{time.time() - t0:.1f}s from "
                 f"{(_GOOD_BASE or '?').split('/')[2]}"
                 + (f" ({len(picks) - len(missing)} already on disk)"
                    if len(picks) > len(missing) else ""))
    else:
        log.info(f"    ECMWF F{int(fhr):03d}: {len(picks)} message(s) "
                 f"already on disk.")
    return b''.join(have[(int(e['_offset']), int(e['_length']))]
                    for e in picks)

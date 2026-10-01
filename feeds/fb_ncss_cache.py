"""Disk cache under the ANALYSIS engines' model reads.

forecast_maps has kept its replies on disk since 2026-09-19 (fb_fcst_cache).
The analysis side never kept anything, and it is the side that asks for the
same thing most: the Charts page's rota walks ~127 CONUS charts an hour, and
every one of them opened UCAR's catalog, opened the dataset, and had the same
RAP level, the same RTMA box and the same 3 km RRFS level cut and sent again.
Measured 2026-09-20 on one machine, lane conditions (nice 10, BLAS pinned):

    500 mb water vapor   52 s wall   24 s CPU
    surface MSLP        139 s wall   29 s CPU   (RTMA alone 66 s)

Three quarters of the wait was the engine asleep on a socket, for bytes it had
downloaded a minute earlier for the chart before.

WHAT IS KEPT, AND FOR HOW LONG IT IS BELIEVED
  * "Which run is newest" (latest.xml): LATEST_TTL_S. One small request every
    few minutes instead of two per fetcher per chart.
  * An NCSS reply, keyed by the RUN's dataset name + the exact query. A query
    that names no time is answered by the server with the step nearest the
    present, so the nearest hour is part of its key and the entry is never
    consulted outside that hour.
  * ...and believed only as far as it can be TRUE. NCSS never refuses an hour
    it does not have; it answers with the nearest one. A run still posting
    answers 13Z with 12Z, and an hour later would answer 13Z. So a reply whose
    valid time is the one that was wanted is kept for good (a posted step of a
    named run does not change), and one that is not is believed for
    NEAR_MISS_TTL_S -- and then the server's own dataset description (one
    small dataset.xml, not the reply) is asked how far its clock runs. While
    it ends at the hour already held, the reply is still what the server
    would say and is kept for another NEAR_MISS_TTL_S; only once the server
    has posted something later are the bytes asked for again. (The 54 MB
    RTMA box was re-pulled every ten minutes for the forty minutes between
    each hour and its analysis posting, by every chart and every Save that
    happened along -- 2026-10-01.)

Entries live under fb_fcst_cache's tree in `ana-*` folders, which that module
drops after a few hours (SHORT_LIVED): an analysis is of no use tomorrow.

ONE AT A TIME, ACROSS PROCESSES. A reply being downloaded is marked
(`<entry>.fetching`), and a second process that wants the same bytes waits for
them instead of asking UCAR for a second copy -- the rota, the fan lane and a
globe builder ask for the same RAP level within the same minute all day.

Everything here degrades to the plain siphon call: a cache that cannot be
read, written or imported costs speed and nothing else.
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
import hashlib
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

try:
    import fb_fcst_cache as _fc
except Exception:                                   # pragma: no cover
    _fc = None

LATEST_TTL_S = 180.0        # how long "the newest run" is believed
VARS_TTL_S = 1800.0         # ...and that run's variable list
NEAR_MISS_TTL_S = 600.0     # a reply that is not the hour that was wanted
INFLIGHT_WAIT_S = 150.0     # how long to wait on another process's download
INFLIGHT_STALE_S = 240.0    # a marker older than this was left by a kill
TAG = "ana-ncss"

# What the process asked the network for, for tests and for the curious.
REQUESTS = []


# A test run never reads or writes the real cache tree: a memo left by one run
# would answer the next one's stubbed network. The tests OF this module turn
# it back on over a scratch root.
FORCE_IN_TESTS = False


def enabled():
    if _fc is None or _fc.DISABLED:
        return False
    if os.environ.get("PYTEST_CURRENT_TEST") and not FORCE_IN_TESTS:
        return False
    return True


def hour_bucket(now=None):
    """The hour nearest `now`, as YYYYMMDDHH: what an NCSS query that names no
    time is answered with (the server's default is time=present)."""
    now = now or datetime.now(timezone.utc)
    near = (now + timedelta(minutes=30)).replace(minute=0, second=0,
                                                 microsecond=0)
    return near.strftime("%Y%m%d%H")


def _step_hours(ds_name):
    """How far apart this feed's valid times are. Only the global model is
    coarser than hourly among the analysis feeds."""
    return 3.0 if "GFS" in str(ds_name).upper() else 1.0


# ------------------------------------------------------------ latest memo
def _memo_path(url):
    if not enabled():
        return None
    h = hashlib.sha1(str(url).encode("utf-8", "replace")).hexdigest()[:16]
    return os.path.join(_fc.CACHE_ROOT, "ana-latest", h + ".json")


def _memo_read(url):
    p = _memo_path(url)
    if not p:
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and d.get("name") else None
    except (OSError, ValueError):
        return None


def _memo_write(url, memo):
    p = _memo_path(url)
    if not p:
        return
    tmp = f"{p}.part-{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(memo, f)
        os.replace(tmp, p)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def memo_get(name, ttl_s):
    """A small JSON value remembered under `name`, if younger than ttl_s."""
    d = _memo_read("memo:" + str(name))
    if d and time.time() - float(d.get("at", 0)) < ttl_s:
        return d.get("value")
    return None


def memo_put(name, value):
    _memo_write("memo:" + str(name),
                {"name": str(name), "value": value, "at": time.time()})


class LatestDataset:
    """datasets[0] of a THREDDS latest.xml, without asking for it every time.

    Stands where siphon's Dataset stood: `.name`, `str()`, `.subset()`; any
    other attribute is the real Dataset's, fetched when it is first wanted."""

    def __init__(self, url):
        self._url = url
        self._real = None
        self._vars = None
        self._ncss_url = None
        memo = _memo_read(url)
        now = time.time()
        if memo and now - float(memo.get("at", 0)) < LATEST_TTL_S \
                and memo.get("ncss"):
            self.name = str(memo["name"])
            self._ncss_url = str(memo["ncss"])
            if now - float(memo.get("vars_at", 0)) < VARS_TTL_S:
                self._vars = memo.get("variables") or None
            self._memo = memo
            return
        self._resolve(memo)

    def _resolve(self, old=None):
        from siphon.catalog import TDSCatalog
        REQUESTS.append(("latest", self._url))
        ds = TDSCatalog(self._url).datasets[0]
        self._real = ds
        self.name = str(ds)
        self._ncss_url = None
        for svc in getattr(ds, "ncss_service_names", ()) or ():
            if svc in ds.access_urls:
                self._ncss_url = ds.access_urls[svc]
                break
        now = time.time()
        memo = {"url": self._url, "name": self.name, "ncss": self._ncss_url,
                "at": now}
        # The same run as before: its variable list is still its variable
        # list, for as long as that is believed.
        if old and old.get("name") == self.name and old.get("variables") \
                and now - float(old.get("vars_at", 0)) < VARS_TTL_S:
            memo["variables"] = old["variables"]
            memo["vars_at"] = old["vars_at"]
            self._vars = old["variables"]
        self._memo = memo
        _memo_write(self._url, memo)

    def _remember_vars(self, names):
        self._vars = sorted(str(n) for n in names)
        self._memo = dict(self._memo, variables=self._vars,
                          vars_at=time.time())
        _memo_write(self._url, self._memo)

    def _forget(self):
        p = _memo_path(self._url)
        try:
            if p:
                os.remove(p)
        except OSError:
            pass

    def _dataset(self):
        if self._real is None:
            self._resolve(self._memo)
        return self._real

    def subset(self, service=None):
        if service is None and self._ncss_url and enabled():
            return CachedNCSS(self)
        return self._dataset().subset(service)

    def __str__(self):
        return self.name

    def __getattr__(self, attr):
        if attr.startswith("_"):
            raise AttributeError(attr)
        return getattr(self._dataset(), attr)


# ------------------------------------------------------------- the replies
def _is_netcdf(raw):
    return bool(raw) and (raw[:4] == b"\x89HDF" or raw[:3] == b"CDF")


def _open(raw):
    """netCDF4 Dataset over a reply -- its bytes, or the path of a kept one --
    left open for the caller."""
    import netCDF4
    if isinstance(raw, str):
        return netCDF4.Dataset(raw)
    try:
        return netCDF4.Dataset("inmemory.nc", memory=raw)
    except Exception:
        import tempfile
        tf = tempfile.NamedTemporaryFile(suffix=".nc", delete=False)
        try:
            tf.write(raw)
            tf.close()
            return netCDF4.Dataset(tf.name)
        finally:
            try:
                os.unlink(tf.name)     # the open handle keeps it readable
            except OSError:
                pass


def reply_valid_times(data):
    """The valid times an NCSS reply carries, as UTC datetimes."""
    out = []
    try:
        import netCDF4
        import numpy as np
        for name, var in data.variables.items():
            if not str(name).startswith("time") or str(name).endswith("_bounds"):
                continue
            units = str(getattr(var, "units", "") or "")
            if " since " not in units.lower():
                continue
            vals = np.ma.filled(np.ma.asarray(var[:], dtype="float64"), np.nan)
            for x in np.ravel(vals):
                if np.isfinite(x):
                    d = netCDF4.num2date(float(x), units)
                    out.append(datetime(d.year, d.month, d.day, d.hour,
                                        d.minute, tzinfo=timezone.utc))
    except Exception:
        return []
    return out


def _wanted_time(query, bucket):
    """The hour a query is after: the one it names, else the present hour.
    None for a time RANGE, whose completeness cannot be judged from here."""
    tq = dict(getattr(query, "time_query", None) or {})
    if "time_start" in tq or "time_end" in tq or "time_duration" in tq:
        return None
    t = tq.get("time")
    if t and str(t) != "present":
        try:
            d = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return datetime.strptime(bucket, "%Y%m%d%H").replace(tzinfo=timezone.utc)


def _names_a_time(query):
    tq = dict(getattr(query, "time_query", None) or {})
    return bool(tq) and str(tq.get("time")) != "present"


def believable(data, query, ds_name, bucket, written_at, now=None):
    """Is a kept reply still what the server would say? See the module note."""
    now = now or time.time()
    want = _wanted_time(query, bucket)
    times = reply_valid_times(data)
    if want is not None and times:
        off = min(abs((t - want).total_seconds()) for t in times)
        if off <= _step_hours(ds_name) * 1800.0 + 60.0:
            return True
    return now - written_at < NEAR_MISS_TTL_S


def _marker_owner_alive(marker):
    """Is the process that left this marker still running? True when that
    cannot be told (no pid in it, or a platform where asking is not safe:
    os.kill(pid, 0) TERMINATES the process on Windows)."""
    if os.name != "posix":
        return True
    try:
        with open(marker, "r") as f:
            pid = int((f.read() or "0").strip())
    except (OSError, ValueError):
        return True
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True                  # it exists; it is just not ours to signal
    return True


def _wait_for(path, marker):
    """Another process is downloading this entry: wait for it. True when the
    entry is there at the end.

    ONLY WHILE THAT PROCESS LIVES. The Charts page kills a lane the moment
    the reader picks something else (_ana_aim, _fan_aim), and a lane killed
    mid-download leaves its marker behind. Waiting on the clock alone, the
    next chart -- the one the reader just asked for, wanting the same RTMA
    box -- sat out INFLIGHT_WAIT_S on a download nobody was making. The
    marker holds its maker's pid, so the wait ends when the maker does."""
    t0 = time.time()
    while time.time() - t0 < INFLIGHT_WAIT_S:
        if os.path.exists(path):
            return True
        try:
            if time.time() - os.path.getmtime(marker) > INFLIGHT_STALE_S:
                return False
        except OSError:
            return os.path.exists(path)      # marker gone: done, or gave up
        if not _marker_owner_alive(marker):
            try:
                os.remove(marker)            # nobody is coming back for it
            except OSError:
                pass
            return os.path.exists(path)
        time.sleep(0.25)
    return os.path.exists(path)


def fetch_once(k, download, check=None, what="reply", as_path=False):
    """The bytes for cache key `k`: from disk, from another process that is
    already downloading them, or from `download()` -- which then publishes
    them for everyone else. `check(entry, written_at)` may refuse a kept
    entry. Returns (raw, from_cache).

    `as_path`: a kept entry is handed back (and to `check`) as its PATH, not
    its bytes. The globe's whole-planet replies run to 368 MB (seen
    2026-09-20), and netCDF reads what it is asked for out of a file; read
    into memory first, a hit cost a lane that much RAM to learn one time
    coordinate. A fresh download is bytes either way -- the caller tells the
    two apart by type."""
    path = _fc.local_path(k) if enabled() else None
    if not path:
        return download(), False
    marker = path + ".fetching"

    def kept():
        try:
            st = os.stat(path)
            if st.st_size < 64:
                return None
            if as_path:
                raw = path
            else:
                with open(path, "rb") as f:
                    raw = f.read()
        except OSError:
            return None
        if check is not None:
            try:
                if not check(raw, st.st_mtime):
                    return None
            except Exception:
                return None
        return raw

    raw = kept()
    if raw is not None:
        return raw, True
    try:
        fresh_marker = (time.time() - os.path.getmtime(marker) < INFLIGHT_STALE_S
                        and _marker_owner_alive(marker))
    except OSError:
        fresh_marker = False
    if fresh_marker and not os.path.exists(path):
        logging.info(f"    Another FrostByte process is already downloading "
                     f"this {what}; waiting for it.")
        if _wait_for(path, marker):
            raw = kept()
            if raw is not None:
                return raw, True
    mine = False
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(marker, "w") as f:
            f.write(str(os.getpid()))
        mine = True
    except OSError:
        pass
    try:
        raw = download()
        if raw:
            _fc.store(k, raw, min_bytes=64)
        return raw, False
    finally:
        if mine:
            try:
                os.remove(marker)
            except OSError:
                pass


class CachedNCSS:
    """siphon's NCSS client with the replies kept on disk. Built without a
    request: the real client (one dataset.xml fetch) is made only when a reply
    has to be downloaded or a variable list is not remembered."""

    def __init__(self, owner):
        self._owner = owner
        self._real = None

    def _ncss(self):
        if self._real is None:
            from siphon.ncss import NCSS
            REQUESTS.append(("dataset", self._owner._ncss_url))
            try:
                self._real = NCSS(self._owner._ncss_url)
            except Exception:
                self._owner._forget()   # a run that left the server: ask
                raise                   # the catalog again next time
            self._owner._remember_vars(self._real.variables)
        return self._real

    @property
    def variables(self):
        if self._owner._vars is None:
            self._ncss()
        return set(self._owner._vars or ())

    def query(self):
        from siphon.ncss import NCSSQuery
        return NCSSQuery()

    def _key(self, query):
        bucket = hour_bucket()
        # SORTED: siphon keeps the variables in a set, so str(query) puts them
        # in a different order in every process, and a key made of it is a
        # key nothing but the process that wrote it can find again.
        try:
            q = sorted((str(a), sorted(str(x) for x in b)
                        if isinstance(b, (set, frozenset, list, tuple))
                        else str(b)) for a, b in query.items())
        except Exception:
            q = str(query)
        parts = {"ds": self._owner.name, "q": q}
        if not _names_a_time(query):
            parts["present"] = bucket
        return _fc.key(TAG, bucket, "ncss", parts, ext="nc"), bucket

    def _server_end(self):
        """The latest valid time the server's dataset description names
        (siphon's metadata.time_span, off one small dataset.xml), or None
        when it will not say."""
        try:
            meta = getattr(self._ncss(), "metadata", None)
            end = (getattr(meta, "time_span", None) or {}).get("end")
            if not end:
                return None
            d = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except Exception as e:                                # noqa: BLE001
            logging.debug(f"ncss cache: no time span from the server ({e})")
            return None

    def _still_nearest(self, data, query, bucket, entry):
        """A near-miss reply past its belief: is it still the nearest hour
        the server has? Asked of the server's clock, not of its bytes. True
        keeps the entry and restarts its belief."""
        want = _wanted_time(query, bucket)
        times = reply_valid_times(data)
        if want is None or not times:
            return False
        end = self._server_end()
        if end is None or end > max(times) + timedelta(seconds=60):
            return False
        try:
            os.utime(entry, None)
        except OSError:
            pass
        logging.info(f"    The server has nothing newer than the "
                     f"{self._owner.name} reply on disk (its clock ends "
                     f"{end:%d %H:%MZ}); keeping it.")
        return True

    def get_data_raw(self, query):
        raw = self._get(query)[0]
        if isinstance(raw, str):                # a kept entry, by path
            with open(raw, "rb") as f:
                return f.read()
        return raw

    def _get(self, query):
        k, bucket = self._key(query)
        name = self._owner.name
        other = []

        def check(entry, written_at):
            with open(entry, "rb") as f:
                if not _is_netcdf(f.read(4)):
                    return False
            data = _open(entry)
            try:
                if believable(data, query, name, bucket, written_at):
                    return True
                return self._still_nearest(data, query, bucket, entry)
            finally:
                data.close()

        def download():
            ncss = self._ncss()
            REQUESTS.append(("data", name, str(query)))
            resp = ncss.get_query(query)
            if not _is_netcdf(resp.content):
                other.append(resp)      # not ours to keep: csv, xml, an error
                return b""
            return resp.content

        raw, hit = fetch_once(k, download, check=check, as_path=True,
                              what=f"{name.split('_')[0]} reply")
        if hit:
            try:
                mb = os.path.getsize(raw) / 1e6
            except OSError:
                mb = 0.0
            logging.info(f"    Reusing the {name} reply already on disk "
                         f"({mb:.1f} MB).")
        return raw, (other[0] if other else None)

    def get_data(self, query):
        raw, resp = self._get(query)
        if resp is not None:
            from siphon.ncss import response_handlers
            return response_handlers(resp, self._ncss().unit_handler)
        return _open(raw)

    def __getattr__(self, attr):
        if attr.startswith("_"):
            raise AttributeError(attr)
        return getattr(self._ncss(), attr)


def latest_dataset(url):
    """LatestDataset when the cache is on, siphon's own Dataset when not."""
    if enabled():
        try:
            return LatestDataset(url)
        except Exception as e:
            logging.debug(f"ncss cache: memo path failed ({e}); plain catalog.")
    from siphon.catalog import TDSCatalog
    return TDSCatalog(url).datasets[0]


# ------------------------------------------------- arrays (processed tiers)
def arrays_key(tag, cycle, kind, parts):
    """Key for a dict of arrays worked out of one model file (the 3 km RRFS
    tier: decoded, smoothed and thinned). `tag` must start with 'ana-'."""
    if not enabled():
        return None
    return _fc.key(tag, cycle, kind, parts, ext="npz")


def arrays_pack(d):
    """A dict of arrays (None allowed) -> npz bytes."""
    import io
    import numpy as np
    buf = io.BytesIO()
    np.savez_compressed(buf, **{k: np.asarray(v) for k, v in d.items()
                                if v is not None})
    return buf.getvalue()


def arrays_unpack(raw, fields):
    """npz bytes -> dict with every name in `fields` (None where absent)."""
    import io
    import numpy as np
    with np.load(io.BytesIO(raw)) as z:
        return {k: (z[k].copy() if k in z.files else None) for k in fields}

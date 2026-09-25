"""ECMWF's ENSEMBLES off the open data, read the way an ensemble should be
read on a desktop: one member at a time, reduced as it goes, never all of it
at once.

WHAT IS UP THERE (checked against the live buckets, 2026-09-24):

  IFS ENS    ifs/0p25/enfo/<run>-<step>h-enfo-ef.grib2 -- the fifty PERTURBED
             members in one 6.5 GB file per step (no control in it), 0.25 deg,
             every 3 h to F144 and every 6 h to F360 on the 00/12Z runs (the
             06/18Z runs stop at F144). 170 records a member: the pressure
             levels (gh, t, u, v, r, q, w, vo, d; 1000-10 hPa) and the surface
             set (msl, 2t, 2d, 10u, 10v, 10fg, tp, ...). tp is in METRES.
  AIFS ENS   aifs-ens/0p25/enfo/<run>-<step>h-enfo-{cf,pf}.grib2 -- the
             control and the fifty members as two files, every 6 h to F360
             on all four runs. Geopotential as z (m2 s-2), no gh; humidity
             as q, no r; tp in kg m-2, i.e. millimetres.

A member's field is one GRIB message of 0.4-0.9 MB (CCSDS-packed; a point
cannot be read out of it without the whole message). So a mean-and-spread
chart of one field at one step is ~25-40 MB off the wire, and nothing here
ever holds more than a batch of members of it:

  * fb_ecmwf_open.fetch(..., keep=False) brings a BATCH of members' messages
    (their byte ranges only, side by side on one session) -- never the file,
    never all fifty;
  * each message is decoded, turned into the chart's own quantity (derive),
    folded into running float32 accumulators -- Welford's mean and sum of
    squares, and one uint8 COUNT per exceedance threshold -- and dropped;
  * what is kept on disk is the REDUCTION (mean, spread, counts; global,
    compressed, fb_fcst_cache's 48 h), keyed by run, step, quantity and
    thresholds. The members themselves are never written anywhere: fifty
    copies of a field nothing asks for twice would be the heaviest thing in
    the cache.

The point plume (products/ecmwf_ens_plume.py) rides the same member loop and
keeps a few numbers per member instead of a grid.

Stdlib + numpy + eccodes; fetching is fb_ecmwf_open's.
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
import logging
import time

import numpy as np

try:
    import fb_fcst_cache
except Exception:                                        # noqa: BLE001
    fb_fcst_cache = None

log = logging.getLogger(__name__)

G0 = 9.80665              # z (m2 s-2) -> geopotential height (m)

# Members asked for per round trip. Six keeps the byte ranges of a batch
# side by side on fb_ecmwf_open's six range threads, and the decoded batch
# (six members of two fields at 0.25 deg, float32) near 50 MB.
BATCH = 6

# Bumped when a reduction's meaning changes, so old ones are never served.
REDUCE_EPOCH = 1

SYSTEMS = {
    # the physical model's 50 perturbed members, one 'ef' file per step
    'ifs': dict(product='ifs', label='IFS ENS',
                files=(('ef', tuple(range(1, 51))),),
                cycles=(0, 12), max_fhr=360,
                tp_to_mm=1000.0, fetch_as={}),
    # the machine-learned one: control + 50, two files per step
    'aifs-ens': dict(product='aifs-ens', label='AIFS ENS',
                     files=(('cf', (0,)), ('pf', tuple(range(1, 51)))),
                     cycles=(0, 6, 12, 18), max_fhr=360, step_h=6,
                     tp_to_mm=1.0, fetch_as={'gh': ('z', 1.0 / G0)}),
}


def system(name):
    try:
        return SYSTEMS[name]
    except KeyError:
        raise ValueError(f"unknown ECMWF ensemble '{name}' "
                         f"(have: {', '.join(SYSTEMS)})") from None


def members(name):
    """[(file type, member number)] in the order they are read; the control
    (number 0) first where the system posts one."""
    return [(ft, n) for ft, nums in system(name)['files'] for n in nums]


def n_members(name):
    return len(members(name))


def ladder(name):
    """Every step this system posts on a 00/12Z run."""
    sd = system(name)
    if sd.get('step_h'):
        return list(range(0, sd['max_fhr'] + 1, sd['step_h']))
    return list(range(0, 145, 3)) + list(range(150, sd['max_fhr'] + 1, 6))


def _open():
    import fb_ecmwf_open
    return fb_ecmwf_open


def use(name):
    """Point fb_ecmwf_open at this system's product folder (one per
    process, as the oper runs do)."""
    _open().set_product(system(name)['product'])


def posted(run, name):
    """Is this system's run up (its step-0 index, on any mirror)?"""
    use(name)
    return _open().posted(run, stream='enfo',
                          ftype=system(name)['files'][0][0])


# ------------------------------- accumulating -------------------------------
_OPS = {'ge': np.greater_equal, 'le': np.less_equal,
        'gt': np.greater, 'lt': np.less}


def _norm_thresholds(thresholds):
    out = []
    for op, v in thresholds or ():
        if op not in _OPS:
            raise ValueError(f"threshold op must be one of {sorted(_OPS)}")
        out.append((str(op), float(v)))
    return tuple(out)


class Accum:
    """Running mean, sum of squared deviations and exceedance counts of a
    stream of equal-shaped fields -- float32 and uint8 throughout, one
    member at a time (Welford, 1962: stable where the textbook
    E[x^2] - E[x]^2 is not, and MSLP in pascals is exactly where it is not).
    """

    def __init__(self, shape, thresholds=()):
        self.n = 0
        self.mean = np.zeros(shape, np.float32)
        self.m2 = np.zeros(shape, np.float32)
        self.thresholds = _norm_thresholds(thresholds)
        self.counts = np.zeros((len(self.thresholds),) + tuple(shape),
                               np.uint8)
        self._d = np.empty(shape, np.float32)       # scratch, reused

    def add(self, x):
        x = np.asarray(x, dtype=np.float32)
        if x.shape != self.mean.shape:
            raise ValueError(f"member field {x.shape} does not match "
                             f"{self.mean.shape}")
        if self.n >= 255:
            raise OverflowError("uint8 counts hold at most 255 members")
        self.n += 1
        d = self._d
        np.subtract(x, self.mean, out=d)
        self.mean += d / np.float32(self.n)
        # m2 += (x - old mean) * (x - new mean)
        np.multiply(d, x - self.mean, out=d)
        self.m2 += d
        for k, (op, v) in enumerate(self.thresholds):
            self.counts[k] += _OPS[op](x, np.float32(v))

    def std(self):
        """Sample standard deviation (n - 1), as the GEPS's own and the
        textbook ensemble spread; zeros for a single member."""
        if self.n < 2:
            return np.zeros_like(self.mean)
        return np.sqrt(np.maximum(self.m2 / np.float32(self.n - 1), 0.0)
                       ).astype(np.float32)


# Mantissa bits a KEPT reduction carries (of float32's 23). Twelve is a
# relative precision of 1.2e-4 -- 0.1 hPa of MSLP, under a metre of 500 mb
# height, 0.04 K -- far inside what a 4 hPa isobar or a 6 dam line can show,
# and it takes a global mean-and-spread pair from ~6 MB on disk to ~2 MB
# (the zeroed low bits are what the compressor was choking on). A fan keeps
# one per frame for two days, so that is the difference between ~0.4 GB and
# ~0.13 GB a chart. Counts are integers and kept exactly.
KEEP_BITS = 12


def groom(x, keep=KEEP_BITS):
    """float32 rounded to ``keep`` mantissa bits (round half up on the bit
    pattern; finite values only change in their low bits)."""
    x = np.ascontiguousarray(x, dtype=np.float32)
    drop = 23 - int(keep)
    if drop <= 0:
        return x
    u = x.view(np.uint32).copy()
    fin = np.isfinite(x)
    u[fin] += np.uint32(1 << (drop - 1))
    u[fin] &= np.uint32((0xFFFFFFFF << drop) & 0xFFFFFFFF)
    return u.view(np.float32)


class Reduced:
    """What an ensemble field comes to: mean, spread, exceedance counts, on
    1-D lat/lon axes (the open data's own regular grid, 0..360 E)."""

    def __init__(self, mean, std, counts, n, thresholds, lat, lon):
        self.mean = mean
        self.std = std
        self.counts = counts
        self.n = int(n)
        self.thresholds = _norm_thresholds(thresholds)
        self.lat = lat
        self.lon = lon

    def prob(self, k):
        """Percent of the members past threshold ``k`` (float32 0-100)."""
        return (self.counts[k].astype(np.float32) * np.float32(100.0 / self.n))

    def to_bytes(self):
        buf = io.BytesIO()
        np.savez_compressed(
            buf, mean=groom(self.mean), std=groom(self.std),
            counts=self.counts,
            n=np.array(self.n), lat=self.lat, lon=self.lon,
            ops=np.array([op for op, _v in self.thresholds], dtype='U2'),
            vals=np.array([v for _op, v in self.thresholds], dtype='f8'))
        return buf.getvalue()

    @classmethod
    def from_bytes(cls, blob):
        z = np.load(io.BytesIO(blob), allow_pickle=False)
        th = tuple(zip([str(o) for o in z['ops']], [float(v) for v in z['vals']]))
        return cls(z['mean'], z['std'], z['counts'], int(z['n']), th,
                   z['lat'], z['lon'])


# ------------------------------- decoding -----------------------------------
def split_messages(blob):
    """Concatenated GRIB bytes -> [one message's bytes]. Each message says
    its own length (edition 2: eight bytes at offset 8; edition 1: three at
    offset 4), so nothing has to be written to a file to be read."""
    out, i, n = [], 0, len(blob)
    while i + 16 <= n:
        j = blob.find(b'GRIB', i)
        if j < 0:
            break
        ed = blob[j + 7]
        ln = (int.from_bytes(blob[j + 8:j + 16], 'big') if ed == 2
              else int.from_bytes(blob[j + 4:j + 7], 'big'))
        if ln <= 0 or j + ln > n:
            break
        out.append(blob[j:j + ln])
        i = j + ln
    return out


_GRID = {}                # (Ni, Nj) -> (lat1d, lon1d)


def _decode(msg, sd):
    """One member message -> (number, (step, param, levelist), float32 2-D
    in the units the charts use: tp in mm, gh in m, everything else as
    posted). ``param`` is the name it was ASKED for (gh on the AIFS, which
    posts z)."""
    import eccodes as ec
    gid = ec.codes_new_from_message(msg)
    try:
        ni, nj = ec.codes_get(gid, 'Ni'), ec.codes_get(gid, 'Nj')
        sn = ec.codes_get(gid, 'shortName')
        try:
            num = int(ec.codes_get(gid, 'number'))
        except Exception:                                # noqa: BLE001
            num = 0
        step = int(ec.codes_get(gid, 'endStep'))
        tol = ec.codes_get(gid, 'typeOfLevel')
        lev = (str(int(ec.codes_get(gid, 'level')))
               if tol == 'isobaricInhPa' else None)
        vals = np.asarray(ec.codes_get_values(gid), dtype=np.float32)
        if (ni, nj) not in _GRID:
            # the axes IN SCAN ORDER, off the first row and column -- not
            # 'distinct*', which are sorted: the open data's rows start at
            # 180 E, and a sorted axis only happens to agree with that
            # while the posted grid is -180..179.75
            la = ec.codes_get_array(gid, 'latitudes')
            lo = ec.codes_get_array(gid, 'longitudes')
            _GRID[(ni, nj)] = (np.asarray(la[::ni], dtype=np.float64),
                               np.asarray(lo[:ni], dtype=np.float64))
            del la, lo
    finally:
        ec.codes_release(gid)
    vals = vals.reshape(nj, ni)
    param = sn
    for want, (posted_as, scale) in sd['fetch_as'].items():
        if sn == posted_as:
            param = want
            vals *= np.float32(scale)
    if param == 'tp':
        vals *= np.float32(sd['tp_to_mm'])
    return num, (step, param, lev), vals, (ni, nj)


def _selector(need, sd):
    _step, param, levtype, lev = need
    sel = dict(param=sd['fetch_as'].get(param, (param, 1.0))[0],
               levtype=levtype)
    if lev is not None:
        sel['levelist'] = str(lev)
    return sel


def _norm_needs(needs):
    """[(step, param, levtype, levelist|None)] -> the same, cleaned; step 0
    precipitation is dropped (a run's total is zero there, and posted as
    nothing on some files) -- iter_members hands back zeros for it."""
    out = []
    for st, p, lt, lv in needs:
        out.append((int(st), str(p), str(lt),
                    None if lv in (None, '') else str(int(lv))))
    return out


def iter_members(run, name, needs, fetch=None, batch=BATCH):
    """Yield (member number, {(step, param, levelist): float32 2-D}) one
    member at a time, for every member that has ALL of ``needs``.

    ``fetch`` is fb_ecmwf_open.fetch's signature (tests pass a stand-in).
    Members are fetched ``batch`` at a time; a batch's decoded fields are all
    that is ever held, and each member's are handed over and let go before
    the next is looked at."""
    sd = system(name)
    needs = _norm_needs(needs)
    zero_tp = [n for n in needs if n[0] == 0 and n[1] == 'tp']
    asks = [n for n in needs if n not in zero_tp]
    want = {(st, p, lv) for st, p, _lt, lv in needs}
    if fetch is None:
        use(name)
        fetch = _open().fetch
    mems = members(name)
    steps = sorted({n[0] for n in asks})
    shape = None
    short = 0
    for i in range(0, len(mems), max(1, int(batch))):
        chunk = mems[i:i + batch]
        got = {}
        for ftype in dict.fromkeys(f for f, _n in chunk):
            nums = [n for f, n in chunk if f == ftype]
            for st in steps:
                sels = []
                for need in asks:
                    if need[0] != st:
                        continue
                    base = _selector(need, sd)
                    if ftype == 'cf':
                        sels.append(base)       # the control has no number
                    else:
                        sels.extend(dict(base, number=str(n)) for n in nums)
                try:
                    blob = fetch(run, st, sels, stream='enfo', ftype=ftype,
                                 keep=False)
                except RuntimeError as e:
                    if 'No index entries matched' in str(e):
                        log.warning(f"{sd['label']} F{st:03d}: none of "
                                    f"members {nums} posted it")
                        continue
                    raise
                for msg in split_messages(blob):
                    num, key, vals, shp = _decode(msg, sd)
                    shape = shape or vals.shape
                    got.setdefault(num, {})[key] = vals
                del blob
        for _f, n in chunk:
            fields = got.pop(n, {})
            for st, p, _lt, lv in zero_tp:
                if shape is not None:
                    fields[(st, p, lv)] = np.zeros(shape, np.float32)
            if not want.issubset(fields):
                short += 1
                continue
            yield n, fields
            del fields
        got.clear()
    if short:
        log.warning(f"{sd['label']}: {short} member(s) short of a field "
                    f"and left out")


def grid(shape):
    """(lat1d, lon1d) of a decoded field's grid, (Nj, Ni)."""
    nj, ni = shape
    return _GRID[(ni, nj)]


# ------------------------------- reducing -----------------------------------
def _cache_key(run, name, kind, parts):
    if fb_fcst_cache is None:
        return None
    try:
        return fb_fcst_cache.key(f"ecmwf-ens-{name}", run, kind,
                                 dict(parts, epoch=REDUCE_EPOCH), 'npz')
    except Exception:                                    # noqa: BLE001
        return None


def reduce(run, name, needs, derive, tag, thresholds=(), fetch=None,
           batch=BATCH, cache=True):
    """Stream every member through ``derive`` (a member's fields dict ->
    one float32 2-D array: the chart's own quantity, e.g. a 24-h rain total
    or a wind speed) and fold it into mean, spread and exceedance counts.

    ``tag`` names what ``derive`` computes; with the needs and thresholds it
    IS the cache key, so two charts off the same quantity -- the QPF mean and
    its three probability charts -- share one pass over the members."""
    thresholds = _norm_thresholds(thresholds)
    needs = _norm_needs(needs)
    k = (_cache_key(run, name, 'reduce',
                    {'tag': tag, 'needs': needs,
                     'thresholds': list(thresholds)}) if cache else None)
    if k:
        try:
            hit = fb_fcst_cache.lookup(k, min_bytes=64)
            if hit:
                red = Reduced.from_bytes(hit)
                log.info(f"    {system(name)['label']} {tag}: "
                         f"{red.n} members, already reduced on disk.")
                return red
        except Exception as e:                           # noqa: BLE001
            log.debug(f"ensemble reduction cache unreadable: {e}")
    t0 = time.time()
    acc = None
    for _n, fields in iter_members(run, name, needs, fetch=fetch,
                                   batch=batch):
        x = derive(fields)
        if acc is None:
            acc = Accum(np.shape(x), thresholds)
            shape = next(iter(fields.values())).shape
        acc.add(x)
    if acc is None or acc.n < 2:
        raise RuntimeError(f"{system(name)['label']}: fewer than two members "
                           f"answered for {tag}")
    lat, lon = grid(shape)
    red = Reduced(acc.mean, acc.std(), acc.counts, acc.n, thresholds,
                  lat, lon)
    log.info(f"    {system(name)['label']} {tag}: {acc.n} members streamed "
             f"in {time.time() - t0:.1f}s")
    if k:
        try:
            fb_fcst_cache.store(k, red.to_bytes(), min_bytes=64)
        except Exception:                                # noqa: BLE001
            pass
    return red


# ------------------------------- points (plumes) ----------------------------
def nearest_cells(lat1d, lon1d, points):
    """[(lat, lon)] -> [(j, i)] nearest grid cells (longitudes compared on
    the circle, so -84.8 finds 275.2)."""
    out = []
    for la, lo in points:
        j = int(np.argmin(np.abs(lat1d - float(la))))
        dl = np.abs(((lon1d - float(lo)) + 180.0) % 360.0 - 180.0)
        out.append((j, int(np.argmin(dl))))
    return out


def point_step(run, name, step, params, points, fetch=None, batch=BATCH,
               cache=True):
    """Every member's value of each surface ``param`` at each point, at one
    step -> (member numbers, float32 array [member, param, point]).

    The members are streamed exactly as reduce() streams them; what is kept
    of each is a few numbers, and that is what goes on disk (per step, so a
    longer plume later reuses the steps a shorter one fetched)."""
    params = [str(p) for p in params]
    pts = [(round(float(a), 3), round(float(b), 3)) for a, b in points]
    k = (_cache_key(run, name, 'point',
                    {'step': int(step), 'params': params, 'points': pts})
         if cache else None)
    if k:
        try:
            hit = fb_fcst_cache.lookup(k, min_bytes=16)
            if hit:
                z = np.load(io.BytesIO(hit), allow_pickle=False)
                return [int(m) for m in z['members']], z['vals']
        except Exception:                                # noqa: BLE001
            pass
    needs = [(int(step), p, 'sfc', None) for p in params]
    nums, rows, cells = [], [], None
    for n, fields in iter_members(run, name, needs, fetch=fetch, batch=batch):
        if cells is None:
            shape = next(iter(fields.values())).shape
            cells = nearest_cells(*grid(shape), pts)
        rows.append([[fields[(int(step), p, None)][j, i] for j, i in cells]
                     for p in params])
        nums.append(n)
    vals = (np.asarray(rows, dtype=np.float32) if rows
            else np.zeros((0, len(params), len(pts)), np.float32))
    if k and nums:
        buf = io.BytesIO()
        np.savez_compressed(buf, members=np.asarray(nums), vals=vals)
        try:
            fb_fcst_cache.store(k, buf.getvalue(), min_bytes=16)
        except Exception:                                # noqa: BLE001
            pass
    return nums, vals

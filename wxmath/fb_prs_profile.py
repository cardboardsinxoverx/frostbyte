"""Full-troposphere isobaric profiles for the convection-allowing models,
pulled straight out of NCEP's own pressure-level files with HTTP range
requests.

WHY THIS EXISTS
    FrostByte's parcel and shear engines all read one thing: a stack of
    temperature, humidity, height and wind on isobaric levels, deep enough to
    lift a parcel to its equilibrium level. GFS and NAM hand that over on
    THREDDS. The two 3-km models did not:

      * HRRR    -- the UCAR collection is the NOAAPort/IDD *subset*: five
                   mandatory levels (1000/925/850/700/500 hPa), dewpoint
                   instead of RH, nothing above 500.
      * NAM 3km -- served through the NOMADS grib filter, which this suite
                   only ever asked for one level at a time.

    So every product that integrates a parcel or scans an effective layer --
    CAPE integrals, effective shear, the supercell/tornado composites, MU LI,
    ducting -- used to fail on both with "switch the model to GFS or NAM."

    That was a statement about the FEEDS, not the models. NCEP's own
    `hrrr.tHHz.wrfprsfFF.grib2` carries TMP/RH/HGT/UGRD/VGRD on 40 isobaric
    levels from 1013 to 50 hPa, and `nam.tHHz.conusnest.hiresfFF.tm00.grib2`
    on 42 levels to 10 hPa -- finer ladders than the GFS. That is what
    everyone else (SPC, College of DuPage) plots CAM severe parameters from.

    They get there two different ways, because their servers differ:

      * HRRR    -- no server-side subsetter exists (the NOMADS grib filter
                   serves only the 2-D wrfsfc files and NOMADS OPeNDAP has no
                   HRRR at all), so this module subsets the file ITSELF the
                   way Herbie and friends do: read the published `.idx`, work
                   out the byte range of every GRIB message it wants, and pull
                   only those ranges in parallel. 85 MB of a 443 MB file, and
                   the HRRR bucket serves ~4.4 MB/s.
      * NAM 3km -- the grib filter DOES serve its pressure levels, and it
                   crops to the map box on the server, which byte ranges
                   cannot do. Asking it for the whole ladder in one request
                   takes four minutes (the CGI grinds serially through a 1 GB
                   file), but one request PER VARIABLE runs five CGI workers
                   at once: 77 MB in 19 seconds for a regional sector. Byte
                   ranges lose badly here — the NAM bucket serves 0.8 MB/s to
                   the HRRR bucket's 4.4, over a file twice the size.

    Which route a model takes is the `source` key in MODELS below; the caller
    supplies the downloader for the grib-filter models, since the filter's CGI
    parameters live with the model registry in forecast_maps.py.

DESIGN NOTES
  * Byte-range models list two mirrors, tried in order: NOAA's Big Data
    Program S3 mirror (fast, never rate-limited) then NOMADS `pub` (the
    authoritative copy, in case S3 lags at the top of the hour). Both serve
    the same bytes and both publish the `.idx`.
  * Cached per (model, cycle, forecast hour, VARIABLE) under the FrostByte
    cache dir, so `forecast_maps.py all` -- which fans one SUBPROCESS out per
    product -- downloads each variable once for the hour instead of fifteen
    times, and a shear-only chart never pays for the thermodynamic half.
    Writes are atomic (`.part-<pid>` then os.replace) and concurrent workers
    wait on each other rather than racing.
  * Decoded one message at a time and cropped to the requested box
    immediately: these grids are 1799x1059, so holding 26 levels x 5
    variables at full resolution in float64 would be ~2 GB.
  * Returns exactly the dict weather_maps.fetch_profile_stack returns, so
    every parcel/shear/composite engine consumes it unchanged.

Checked against the models' own diagnostics (HRRR 18Z 2026-07-28 F024, SE
sector): MUCAPE off this stack vs the HRRR's native 255-0 mb CAPE field
r=0.972, and sfc-6 km bulk shear vs its native VUCSH/VVCSH r=0.979.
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
import glob
import logging
import tempfile
import threading
import time

import numpy as np
import requests

try:
    from fb_paths import CACHE_DIR
except Exception:                                   # standalone/dev fallback
    CACHE_DIR = os.path.join(_fb_sources.ROOT, "cache")

CACHE_ROOT = os.environ.get("FROSTBYTE_PRS_CACHE",
                            os.path.join(CACHE_DIR, "prs_profile"))

# Isobaric ladder we ask for: 25 hPa through the low levels (where parcel
# buoyancy and the mixed layer live and where resolution actually changes the
# answer), 50 hPa above 700 hPa. 26 levels reaching 100 hPa -- deeper than the
# 300 hPa the effective-layer engines demand, and finer near the ground than
# the 0.25 deg GFS. Bumping this list invalidates old cache files, hence the
# version tag baked into the cache key.
LEVELS_HPA = (1000, 975, 950, 925, 900, 875, 850, 825, 800, 775, 750, 725,
              700, 675, 650, 600, 550, 500, 450, 400, 350, 300, 250, 200,
              150, 100)
_LADDER_TAG = "v1"

# GRIB names in the pressure-level files -> the key the profile stack uses.
_VAR_GRIB = {'Z': 'HGT', 'T': 'TMP', 'RH': 'RH', 'U': 'UGRD', 'V': 'VGRD'}
_VAR_SHORT = {'Z': 'gh', 'T': 't', 'RH': 'r', 'U': 'u', 'V': 'v'}

# weather_maps picks its stride for 13-km RAP / 0.25 deg GFS meshes; these
# models are 3 km, so honoring that number literally would hand the parcel
# engine ~17x more columns than it was tuned for and turn a 20-second chart
# into minutes. Doubling it lands on ~6 km for a sector zoom and ~12 km for
# CONUS -- still finer than the 13-km RAP mesoanalysis these products are
# read against.
STRIDE_MULT = 2

MODELS = {
    'hrrr': dict(
        label='HRRR', source='byte_range', km=3,
        file='hrrr.t{hh:02d}z.wrfprsf{fhr:02d}.grib2',
        mirrors=("https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{ymd}/conus/{fn}",
                 "https://nomads.ncep.noaa.gov/pub/data/nccf/com/hrrr/prod/"
                 "hrrr.{ymd}/conus/{fn}")),
    'nam3k': dict(
        label='NAM 3 km nest', source='grib_filter', km=3),
    # THE SEASONAL MODEL, which is here for the opposite reason to the two
    # above. They were kept out of the parcel products by a thin FEED over a
    # fine model; the CFS is a coarse model whose own pressure file is deep --
    # 37 levels to 1 mb with RH on every one of them, a fuller ladder than the
    # GFS's. It reads down the same NOMADS .idx road forecast_maps already
    # built for it (`source='grib_filter'` means the caller hands the
    # downloader in, which is what routes this through _nomads_idx_blob and so
    # through the CFS's own file naming), and its surface pressure arrives on
    # the flux file's Gaussian mesh, which _decode and fetch_profile handle.
    #
    # `thin=False` because the striding above exists to stop a 3 km mesh
    # burying the parcel engine in columns. At 1 degree the CFS is already
    # coarser than the ~12 km those products are read at, and thinning it
    # further would leave a handful of columns across the country.
    'cfs': dict(
        label='CFS v2', source='grib_filter', km=111, thin=False),
}

_HTTP_TIMEOUT = 240
_JOBS = 4                    # parallel range requests; network-bound, not CPU
_WAIT_FOR_PEER = 300         # seconds to wait on another process's download


def supports(model):
    return model in MODELS


# ---------------------------------------------------------------- sources
def _sources(model, run_dt, fhr):
    md = MODELS[model]
    fn = md['file'].format(hh=run_dt.hour, fhr=int(fhr))
    ymd = run_dt.strftime('%Y%m%d')
    return [m.format(ymd=ymd, fn=fn) for m in md['mirrors']]


def _read_index(url):
    """Parse a wgrib2 .idx into records with explicit byte ranges.

    Each line is `n:offset:d=YYYYMMDDHH:VAR:level:fcst:`; a record's end is
    the next record's offset minus one, and the last record runs to EOF (an
    open-ended Range header)."""
    r = requests.get(url + ".idx", timeout=60)
    r.raise_for_status()
    recs = []
    for line in r.text.splitlines():
        parts = line.split(':')
        if len(parts) < 6:
            continue
        try:
            recs.append({'off': int(parts[1]), 'var': parts[3], 'lev': parts[4]})
        except ValueError:
            continue
    if not recs:
        raise RuntimeError("index file was empty")
    recs.sort(key=lambda d: d['off'])
    for i, rec in enumerate(recs):
        rec['end'] = recs[i + 1]['off'] - 1 if i + 1 < len(recs) else None
    return recs


def _select(recs, grib_var, levels_hpa, with_psfc):
    """The records for one variable on the wanted levels (plus surface
    pressure, which rides along with whichever variable is fetched first so
    it is never a request of its own)."""
    want = set(float(p) for p in levels_hpa)
    out = []
    for rec in recs:
        if rec['var'] == grib_var and rec['lev'].endswith(' mb'):
            try:
                if float(rec['lev'].split()[0]) in want:
                    out.append(rec)
            except ValueError:
                continue
        elif with_psfc and rec['var'] == 'PRES' and rec['lev'] == 'surface':
            out.append(rec)
    return out


def _merge(recs):
    """Adjacent messages -> one Range request (the .idx is level-major, so
    HGT/TMP/RH within a level are usually contiguous)."""
    spans = []
    for rec in sorted(recs, key=lambda d: d['off']):
        if spans and spans[-1][1] is not None and rec['off'] == spans[-1][1] + 1:
            spans[-1][1] = rec['end']
        else:
            spans.append([rec['off'], rec['end']])
    return spans


def _pull(url, spans):
    """Fetch every byte span and return them concatenated IN ORDER. Ordering
    matters: the result has to be a valid multi-message GRIB2 stream."""
    from concurrent.futures import ThreadPoolExecutor

    def one(span):
        lo, hi = span
        rng = f"bytes={lo}-" + ("" if hi is None else str(hi))
        r = requests.get(url, headers={'Range': rng}, timeout=_HTTP_TIMEOUT)
        r.raise_for_status()
        return r.content

    with ThreadPoolExecutor(max_workers=min(_JOBS, len(spans))) as pool:
        chunks = list(pool.map(one, spans))
    blob = b"".join(chunks)
    if not blob.startswith(b'GRIB'):
        raise RuntimeError("the reply was not GRIB data")
    return blob


# ----------------------------------------------------------------- cache
def _cache_path(model, run_dt, fhr, key, tag=''):
    """`tag` distinguishes cache entries that are not interchangeable. Byte
    ranges always return the whole model grid, so they need none; the grib
    filter crops on the server, so a Southeast-cropped file must never be
    handed to a CONUS render — the caller tags those with the box."""
    stamp = f"{run_dt:%Y%m%d%H}_f{int(fhr):02d}_{key}"
    return os.path.join(
        CACHE_ROOT,
        f"{model}_{stamp}{('_' + tag) if tag else ''}_{_LADDER_TAG}.grib2")


_KEEP_CYCLES_H = 6      # cycles this far back stay cached (A/B two runs)


def _prune(keep_run_dt):
    """Drop cached hours from cycles well behind the one being written, and
    anything over a day old regardless. A couple of cycles are kept so
    comparing the new run against the last one doesn't re-download it.

    Cheap, bounded, and only ever runs right after a successful store -- never
    at app startup, which relaunches constantly."""
    try:
        from datetime import datetime, timezone
        cutoff = time.time() - 24 * 3600
        for path in glob.glob(os.path.join(CACHE_ROOT, "*.grib2")):
            base = os.path.basename(path)
            stale = False
            try:
                stale = os.path.getmtime(path) < cutoff
            except OSError:
                continue
            if not stale:
                parts = base.split('_')
                if len(parts) > 1 and len(parts[1]) == 10:
                    try:
                        cyc = datetime.strptime(parts[1], '%Y%m%d%H').replace(
                            tzinfo=timezone.utc)
                        stale = (keep_run_dt - cyc).total_seconds() > \
                            _KEEP_CYCLES_H * 3600
                    except ValueError:
                        pass
            if stale:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    except Exception:
        pass


def _store(path, blob, run_dt):
    """Publish atomically so a half-written file is never visible to the
    sibling subprocesses `all` fans out."""
    os.makedirs(CACHE_ROOT, exist_ok=True)
    tmp = f"{path}.part-{os.getpid()}"
    try:
        with open(tmp, 'wb') as f:
            f.write(blob)
        os.replace(tmp, path)
        _prune(run_dt)
    except OSError as e:
        logging.debug(f"profile cache write skipped: {e}")
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _claim(path):
    """Atomic 'I am downloading this' marker. Returns True if this process
    owns the download, False if someone else already does."""
    try:
        os.makedirs(CACHE_ROOT, exist_ok=True)
        os.mkdir(path + ".lock")
        return True
    except FileExistsError:
        # A lock left behind by a killed job must not block the next run.
        try:
            if time.time() - os.path.getmtime(path + ".lock") > _WAIT_FOR_PEER:
                os.rmdir(path + ".lock")
                os.mkdir(path + ".lock")
                return True
        except OSError:
            pass
        return False
    except OSError:
        return True          # unwritable cache dir: just download


def _release(path):
    try:
        os.rmdir(path + ".lock")
    except OSError:
        pass


def _await_peer(path):
    """Another render is already pulling this variable for this hour; wait for
    it rather than downloading the same 20 MB again."""
    deadline = time.time() + _WAIT_FOR_PEER
    while time.time() < deadline:
        time.sleep(1.0)
        if os.path.exists(path):
            return True
        if not os.path.isdir(path + ".lock"):
            return os.path.exists(path)
    return False


def _blob_for(model, run_dt, fhr, key, with_psfc, download, tag=''):
    """Cached GRIB bytes for one variable at one hour, calling `download()`
    only on a miss and only if no sibling process is already fetching it."""
    path = _cache_path(model, run_dt, fhr, key + ('p' if with_psfc else ''), tag)
    if os.path.exists(path):
        with open(path, 'rb') as f:
            return f.read()
    owned = _claim(path)
    if not owned and _await_peer(path):
        with open(path, 'rb') as f:
            return f.read()
    try:
        blob = download()
        _store(path, blob, run_dt)
        return blob
    finally:
        # Only ever release a lock this process took: waiting out a peer that
        # then died leaves us downloading WITHOUT the lock, and rmdir'ing it
        # would yank the marker out from under whoever holds it next.
        if owned:
            _release(path)


_INDEX_LOCK = threading.Lock()


def _byte_range_download(model, grib_var, with_psfc, urls, index_cache):
    """Pull one variable's levels out of the model's own file by byte range,
    falling from the S3 mirror to NOMADS pub. The five variables run in
    parallel, so the index is fetched under a lock — otherwise every thread
    pulls the same .idx before any of them has cached it."""
    last = None
    for url in urls:
        try:
            with _INDEX_LOCK:
                if url not in index_cache:
                    index_cache[url] = _read_index(url)
            spans = _merge(_select(index_cache[url], grib_var,
                                   LEVELS_HPA, with_psfc))
            if not spans:
                raise RuntimeError(f"no {grib_var} records on the wanted levels")
            return _pull(url, spans)
        except Exception as e:
            last = e
            logging.debug(f"{model} {grib_var} from {url.split('/')[2]}"
                          f" failed: {e}")
    raise RuntimeError(f"could not read {grib_var}: {last}")


# ---------------------------------------------------------------- decode
def _crop_box(lat2d, lon2d, extent):
    """Row/column slice covering the extent, with a one-degree cushion so
    contours and barbs are not cut off at the frame edge."""
    inbox = ((lon2d >= extent[0] - 1) & (lon2d <= extent[1] + 1)
             & (lat2d >= extent[2] - 1) & (lat2d <= extent[3] + 1))
    if not inbox.any():
        raise RuntimeError("the requested map area is outside the model grid")
    rows = np.where(inbox.any(axis=1))[0]
    cols = np.where(inbox.any(axis=0))[0]
    return slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1)


def _decode(path, extent, stride, geo):
    """Decode a multi-message GRIB2 file into {(shortName, level): 2-D array},
    cropped and strided. `geo` is a dict used to build (and then reuse) the
    lat/lon grid and crop slices -- pulling eccodes' full latitudes/longitudes
    arrays for all 130 messages would cost far more than the decode itself.

    ONE BLOB CAN HOLD TWO GRIDS. The CAMs this module was written for keep
    everything on one mesh, but the CFS does not: its isobaric ladder is in
    the pressure file on a regular 1 degree grid while its surface pressure
    is in the flux file on the Gaussian one, and both arrive in the same
    request. So the meshes are kept per SHAPE; the profile's own is the one
    the ISOBARIC messages are on (never merely the first message seen), and
    anything that came on another is listed in geo['alt'] for the caller to
    move across."""
    import eccodes as ec
    # NCEP packs a wind PAIR into a single GRIB2 message with two fields in
    # it. Without this, eccodes hands back the U and silently drops the V,
    # and every shear product built on this stack works from a half-read
    # file. It is a global eccodes setting and idempotent.
    ec.codes_grib_multi_support_on()
    out = {}
    meshes = geo.setdefault('mesh', {})
    with open(path, 'rb') as f:
        while True:
            gid = ec.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                sn = ec.codes_get(gid, 'shortName')
                lev = int(ec.codes_get(gid, 'level'))
                tol = ec.codes_get(gid, 'typeOfLevel')
                ni, nj = ec.codes_get(gid, 'Ni'), ec.codes_get(gid, 'Nj')
                shape = (nj, ni)
                m = meshes.get(shape)
                if m is None:
                    lat = ec.codes_get_array(gid, 'latitudes').reshape(nj, ni)
                    lon = ec.codes_get_array(gid, 'longitudes').reshape(nj, ni)
                    lon = np.where(lon > 180.0, lon - 360.0, lon)
                    rows, cols = _crop_box(lat, lon, extent)
                    m = meshes[shape] = {
                        'rows': rows, 'cols': cols,
                        'lat': np.ascontiguousarray(
                            lat[rows, cols][::stride, ::stride]),
                        'lon': np.ascontiguousarray(
                            lon[rows, cols][::stride, ::stride])}
                if tol == 'isobaricInhPa' and 'primary' not in geo:
                    geo['primary'] = shape
                    geo['lat'], geo['lon'] = m['lat'], m['lon']
                elif 'lat' not in geo:
                    # nothing isobaric has been seen yet; stand this one up so
                    # a caller always has a mesh, and let an isobaric message
                    # take over if one arrives (the branch above).
                    geo['lat'], geo['lon'] = m['lat'], m['lon']
                vals = ec.codes_get_array(gid, 'values').reshape(nj, ni)
                vals = np.asarray(vals[m['rows'], m['cols']][::stride, ::stride],
                                  dtype='float32')
                # GRIB bitmap-missing cells come back as the message's
                # missingValue (9999, ~1e20); np.isfinite() says those are
                # real numbers, so convert them before anything integrates
                # over them.
                try:
                    mv = float(ec.codes_get(gid, 'missingValue'))
                    vals[vals == mv] = np.nan
                except Exception:
                    pass
                vals[np.abs(vals) > 1e15] = np.nan
                key = (sn, lev if tol == 'isobaricInhPa' else -1)
                out[key] = vals
                geo.setdefault('alt', {})[key] = shape
            finally:
                ec.codes_release(gid)
    return out


# ------------------------------------------------------------------- API
def fetch_profile(model, run_dt, fhr, extent, stride=1, want_thermo=True,
                  want_winds=False, fetcher=None, cache_tag=''):
    """Isobaric profile stack for one cycle/forecast hour of a CAM.

    Same return contract as weather_maps.fetch_profile_stack:
    dict(p, T, RH, Z, U, V, psfc, lon, lat) with `p` in Pa descending,
    each stack shaped (levels, y, x), lon/lat 2-D. Unrequested stacks come
    back None. Returns None (after saying why, in plain language) if the
    data can't be read, so callers fall through their normal failure path.

    `fetcher(grib_var, with_psfc, levels_hpa) -> bytes` is required for
    grib-filter models and ignored for byte-range ones; `cache_tag` keeps
    server-cropped downloads from being reused across map areas.
    """
    if model not in MODELS:
        logging.error(f"No pressure-level profile source is wired up for "
                      f"'{model}'.")
        return None
    md = MODELS[model]
    if md['source'] == 'grib_filter' and fetcher is None:
        logging.error(f"The {md['label']} profile needs its downloader passed "
                      f"in; this is a wiring bug, not a data problem.")
        return None
    keys = ['Z'] + (['T', 'RH'] if want_thermo else []) \
                 + (['U', 'V'] if want_winds else [])
    step = max(1, int(stride) * STRIDE_MULT) if md.get('thin', True) else 1
    urls = _sources(model, run_dt, fhr) if md['source'] == 'byte_range' else []
    index_cache = {}
    logging.info(f"Fetching the {md['label']}'s full-depth profile "
                 f"({'/'.join(keys)} + surface pressure) from NCEP's "
                 f"pressure-level files, {len(LEVELS_HPA)} levels "
                 f"{LEVELS_HPA[0]}-{LEVELS_HPA[-1]} mb...")

    def one(item):
        i, k = item
        psfc = (i == 0)
        if fetcher is not None:
            def dl():
                return fetcher(_VAR_GRIB[k], psfc, LEVELS_HPA)
        else:
            def dl():
                return _byte_range_download(model, _VAR_GRIB[k], psfc,
                                            urls, index_cache)
        return k, _blob_for(model, run_dt, fhr, k, psfc, dl, cache_tag)

    # One request per variable, run together: the grib-filter CGI puts a
    # separate worker on each (five at once turns four minutes into twenty
    # seconds), and S3 is happy to stream five range sets in parallel.
    from concurrent.futures import ThreadPoolExecutor
    try:
        with ThreadPoolExecutor(max_workers=len(keys)) as pool:
            blobs = dict(pool.map(one, list(enumerate(keys))))
    except Exception as e:
        logging.error(f"Couldn't read the {md['label']}'s pressure-level data "
                      f"for F{int(fhr):03d}: {e}. Rerun with --model gfs or "
                      f"--model nam, or try a later forecast hour.")
        return None

    geo = {}
    fields = {}
    try:
        for k, blob in blobs.items():
            tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
            try:
                tf.write(blob)
                tf.close()
                fields.update(_decode(tf.name, extent, step, geo))
            finally:
                try:
                    os.unlink(tf.name)
                except OSError:
                    pass
    except Exception as e:
        logging.error(f"The {md['label']} pressure-level data for "
                      f"F{int(fhr):03d} wouldn't decode: {e}")
        return None
    del blobs

    # Only levels every requested variable actually came back on -- one
    # short message must not silently shift a stack against its own
    # pressure axis.
    have = [p for p in LEVELS_HPA
            if all((_VAR_SHORT[k], p) in fields for k in keys)]
    if len(have) < 8:
        logging.error(f"The {md['label']} pressure-level file for "
                      f"F{int(fhr):03d} came back with only {len(have)} usable "
                      f"levels, which isn't enough to work a parcel up through "
                      f"the atmosphere. Try a later forecast hour, or "
                      f"--model gfs.")
        return None
    if len(have) < len(LEVELS_HPA):
        logging.warning(f"    {len(LEVELS_HPA) - len(have)} pressure level(s) "
                        f"were missing from this file; using the "
                        f"{len(have)} that came through.")

    def stack(k):
        return np.stack([fields[(_VAR_SHORT[k], p)] for p in have])

    psfc = fields.get(('sp', -1))
    if psfc is None:
        logging.error(f"The {md['label']} pressure-level file carried no "
                      f"surface pressure, so terrain can't be honored; "
                      f"switch the model to GFS or NAM.")
        return None
    # ...and if it came on the OTHER grid -- the CFS keeps its ladder in the
    # pressure file and its surface pressure in the flux file, which is the
    # Gaussian mesh -- put it on the profile's own before anything compares a
    # level against it. Both are smooth fields at this resolution, so the
    # interpolation costs nothing that matters.
    src = (geo.get('alt') or {}).get(('sp', -1))
    if src is not None and src != geo.get('primary'):
        from scipy.interpolate import griddata
        m = geo['mesh'][src]
        ok = np.isfinite(psfc)
        if not ok.any():
            logging.error(f"The {md['label']} surface pressure came back "
                          f"empty, so terrain can't be honored.")
            return None
        logging.info(f"    surface pressure is on this model's {psfc.shape} "
                     f"mesh, not the ladder's {geo['lat'].shape}; "
                     f"interpolating it across.")
        psfc = np.asarray(
            griddata(np.column_stack((m['lon'][ok], m['lat'][ok])), psfc[ok],
                     (geo['lon'], geo['lat']), method='linear'),
            dtype='float32')

    out = {'p': np.asarray([p * 100.0 for p in have], dtype='float64'),
           'T': stack('T') if want_thermo else None,
           'RH': np.clip(stack('RH'), 0.0, 105.0) if want_thermo else None,
           'Z': stack('Z'),
           'U': stack('U') if want_winds else None,
           'V': stack('V') if want_winds else None,
           'psfc': psfc, 'lon': geo['lon'], 'lat': geo['lat']}
    logging.info(f"✅ {md['label']} profile ready: {len(have)} levels "
                 f"{have[0]}-{have[-1]} mb on a {geo['lat'].shape} grid "
                 f"(~{md['km'] * step} km).")
    return out

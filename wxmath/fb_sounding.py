"""FrostByte — headless severe-weather parameters from forecast soundings.

WHY THIS EXISTS. The city forecast discussion needed to know whether storms
would ORGANIZE, and the only shear it had was a 10 m to 500 mb vector difference
scraped off a point API — a number that reads low against real 0-6 km bulk shear
and is worthless for that judgment. Meanwhile FrostByte already had everything
needed: `skewt_fcst_sites.FORECAST_SITES` carries 1,354 BUFKIT sites, and
`skewt.py` already computes supercell composite and significant tornado. The
only thing missing was a way to ASK for the numbers without rendering a skew-T.

That is all this module is: nearest site -> forecast sounding -> parameters.

RELATIONSHIP TO skewt.py. The fetch and parse are skewt.py's own functions,
reused as-is, so there is one BUFKIT code path and one mirror-fallback chain.
The MetPy block is deliberately re-implemented here rather than refactored out
of `generate_skewt_plot`: that function is ~450 lines of interleaved computation
and plotting inside a 3,000-line module that works, and prying the math out of
it to serve a text product is a bad trade. skewt.py remains the reference
implementation — when the two disagree, it wins.

BOTH FORMULATIONS. Fixed-layer SCP/STP (MUCAPE with 0-3 km SRH and 0-6 km
shear) come from MetPy and always compute. The true SPC effective-inflow-layer
quantities — EIL bounds, ESRH for both storm-motion vectors, EBWD, and
`supercell_composite_effective` — come from SHARPpy and are added when the
profile supports them. Prefer the effective values; the `_fixed_layer` ones run
high on a capped or elevated profile and are the stand-in, not the answer.

HEIGHTS ARE COMPUTED, NOT ASSUMED. The BUFKIT text the IEM API serves has no
height column at all (PRES/TMPC/TMWC/DWPC/THTE/DRCT/SKNT/OMEG), which is why
skewt.py fills one from the standard atmosphere. Every layer-depth quantity here
is measured against those heights, so this module re-derives them by integrating
the hypsometric equation over the sounding's own virtual temperature. On a hot,
humid column the standard atmosphere is short by ~370 m at 480 hPa — enough to
measure "0-6 km shear" over a layer that is really 6.4 km deep.

USAGE:
  python3 fb_sounding.py --lat 34.257 --lon -85.165 --hours 0,3,6,9
  python3 fb_sounding.py --site RMG --model hrrr --fhr 6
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
import sys
import math
import json
import asyncio
import logging
import argparse
import warnings
from datetime import datetime, timezone

import numpy as np

log = logging.getLogger("fb_sounding")

try:
    import skewt_fcst_sites
except Exception:
    skewt_fcst_sites = None

# Models worth asking for convective parameters from, best first. HRRR is the
# convection-allowing choice inside 18 h; the NAM nest is the other CAM but is
# carried at far fewer BUFKIT sites (the '4' letter); RAP and NAM are the
# coarse fallbacks that at least resolve the mass field.
MODEL_ORDER = ("hrrr", "namm", "rap", "nam")
_MODEL_LETTER = {"gfs": "G", "gfsm": "G", "nam": "N", "namm": "4",
                 "rap": "R", "hrrr": "H"}


# ===========================================================================
# SITE SELECTION
# ===========================================================================
def _km(lat1, lon1, lat2, lon2):
    return math.hypot((lat2 - lat1) * 111.0,
                      (lon2 - lon1) * 111.0 * math.cos(math.radians(lat1)))


def nearest_sites(lat, lon, model="hrrr", count=4, max_km=250.0):
    """BUFKIT sites near a point that actually carry `model`, closest first.

    Returns [(code, distance_km, name, icao)]. The model filter matters: a site
    can be in the catalog and still not be written for the model you want —
    RMG carries GFS/NAM/RAP/HRRR but not the NAM nest — and asking anyway
    wastes a fetch per candidate.
    """
    if skewt_fcst_sites is None:
        return []
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return []
    letter = _MODEL_LETTER.get((model or "").lower())
    out = []
    for code, rec in skewt_fcst_sites.FORECAST_SITES.items():
        try:
            slat, slon, name, icao, letters = rec[0], rec[1], rec[2], rec[3], rec[4]
        except (IndexError, TypeError):
            continue
        if letter and letter not in (letters or ""):
            continue
        d = _km(lat, lon, slat, slon)
        if d <= max_km:
            out.append((code, round(d, 1), name, icao))
    out.sort(key=lambda r: r[1])
    return out[:count]


# ===========================================================================
# PROFILE
# ===========================================================================
def profile(site_code, model, forecast_hour):
    """One forecast sounding as skewt.py's tidy DataFrame + its valid time.

    Columns: pressure(hPa) temperature(C) dewpoint(C) DRCT SKNT u(m/s) v(m/s)
    height(m). The height column is REPLACED by `with_real_heights` — skewt.py
    fills it from the standard atmosphere, which is materially wrong for the
    layer depths every shear and helicity number here depends on.
    """
    import skewt
    df, valid = asyncio.run(
        skewt.fetch_bufkit_data_async(site_code, model, forecast_hour))
    return with_real_heights(df), valid


def with_real_heights(df):
    """Replace standard-atmosphere heights with the profile's own thicknesses.

    skewt.py fills its `height` column from `pressure_to_height_std`, and it has
    to: the BUFKIT text IEM serves carries PRES/TMPC/TMWC/DWPC/THTE/DRCT/SKNT/
    OMEG and **no height column at all**. A canned atmosphere is wrong in
    exactly the way that matters here — every layer-depth quantity (0-1 and
    0-6 km shear, SRH, the 0-500 m vector behind the critical angle) is measured
    against those heights, so a hot, moist column reports its shear over the
    wrong depth.

    So integrate the hypsometric equation over the sounding itself:

        dz = (Rd * Tv_bar / g) * ln(p_bottom / p_top)

    using virtual temperature, which is what actually sets thickness. Absolute
    MSL is anchored to the standard height of the surface pressure — arbitrary,
    and harmless, because every quantity computed here uses height DIFFERENCES
    or AGL. If a real HGHT column survives (the raw mirror files carry one where
    the IEM API does not), that is used verbatim instead.
    """
    out = df.copy()
    if 'HGHT' in out.columns and out['HGHT'].notna().all():
        out['height'] = out['HGHT'].to_numpy(dtype=float)
        return out
    try:
        import skewt
        z = skewt.hydrostatic_heights(out['pressure'].to_numpy(),
                                      out['temperature'].to_numpy(),
                                      out['dewpoint'].to_numpy())
        if z is not None:
            out['height'] = z
    except Exception as e:                            # noqa: BLE001
        log.info("hydrostatic heights failed, keeping what was there (%s)", e)
    return out


def profiles(site_code, model, hours):
    """Several forecast hours at once, fetched CONCURRENTLY.

    One BUFKIT file already contains every forecast hour, but skewt's router
    re-downloads it per hour — serially that is a minute-plus for the handful of
    hours a discussion wants, which is long enough that the feature stops being
    worth having. Issuing them together collapses the wall clock to roughly one
    fetch. Returns {hour: (df, valid_time)}, skipping hours that failed.
    """
    import skewt

    async def _all():
        tasks = [skewt.fetch_bufkit_data_async(site_code, model, h)
                 for h in hours]
        return await asyncio.gather(*tasks, return_exceptions=True)

    got = asyncio.run(_all())
    out = {}
    for h, res in zip(hours, got):
        if isinstance(res, Exception):
            log.debug("%s %s f%02d failed: %s", site_code, model, h, res)
            continue
        df, valid = res
        out[h] = (with_real_heights(df), valid)
    return out


# ===========================================================================
# PARAMETERS
# ===========================================================================
def _mag(q, default=None):
    """A plain float out of a MetPy quantity, or `default` for anything
    non-finite. MetPy hands back 0-d arrays, masked values and NaNs depending on
    the calculation, and every one of those poisons json.dumps downstream."""
    try:
        v = getattr(q, "magnitude", q)
        v = float(np.asarray(v).reshape(-1)[0]) if np.size(v) else float("nan")
        return round(v, 1) if math.isfinite(v) else default
    except Exception:
        return default


def parameters(df):
    """Severe-weather parameters from a forecast-sounding DataFrame.

    Mirrors the fixed-layer route in skewt.py's `generate_skewt_plot`. Every
    block is individually guarded: a profile too shallow for 0-6 km shear should
    still yield CAPE rather than failing the whole call.
    """
    from metpy.units import units
    import metpy.calc as mpcalc

    p = df['pressure'].to_numpy() * units.hPa
    T = df['temperature'].to_numpy() * units.degC
    Td = df['dewpoint'].to_numpy() * units.degC
    u = df['u'].to_numpy() * units('m/s')
    v = df['v'].to_numpy() * units('m/s')
    z = df['height'].to_numpy() * units.m

    out = {}
    with warnings.catch_warnings():
        # MetPy is chatty about interpolation and masked values on real
        # soundings; the guards below already handle the outcomes.
        warnings.simplefilter("ignore")

        for key, fn in (
            ("sbcape_jkg", lambda: mpcalc.surface_based_cape_cin(p, T, Td)),
            ("mlcape_jkg", lambda: mpcalc.mixed_layer_cape_cin(p, T, Td, depth=100 * units.hPa)),
            ("mucape_jkg", lambda: mpcalc.most_unstable_cape_cin(p, T, Td, depth=300 * units.hPa)),
        ):
            try:
                cape, cin = fn()
                out[key] = _mag(cape)
                out[key.replace("cape", "cin")] = _mag(cin)
            except Exception as e:                    # noqa: BLE001
                log.debug("%s failed: %s", key, e)

        # LCL height AGL — significant_tornado expects AGL, and the surface
        # height is not zero in a BUFKIT profile.
        lcl_agl = None
        try:
            lcl_p, _ = mpcalc.lcl(p[0], T[0], Td[0])
            lcl_msl = np.interp(lcl_p.m, p.m[::-1], z.m[::-1])
            lcl_agl = (lcl_msl - z[0].m) * units.m
            out["lcl_height_agl_m"] = _mag(lcl_agl)
        except Exception as e:                        # noqa: BLE001
            log.debug("lcl failed: %s", e)

        # Storm motion: Bunkers right-mover, which is what SRH for supercell
        # purposes is defined against.
        storm_u = storm_v = None
        try:
            rm, _lm, _mean = mpcalc.bunkers_storm_motion(p, u, v, z)
            storm_u, storm_v = rm[0], rm[1]
            out["bunkers_right_mover_kt"] = [
                _mag(storm_u.to('knots')), _mag(storm_v.to('knots'))]
        except Exception as e:                        # noqa: BLE001
            log.debug("bunkers failed: %s", e)

        srh = {}
        for depth_km, key in ((1, "srh_0_1km_m2s2"), (3, "srh_0_3km_m2s2")):
            try:
                kw = {}
                if storm_u is not None:
                    kw = {"storm_u": storm_u, "storm_v": storm_v}
                _pos, _neg, tot = mpcalc.storm_relative_helicity(
                    z, u, v, depth=depth_km * units.km, **kw)
                srh[depth_km] = tot
                out[key] = _mag(tot)
            except Exception as e:                    # noqa: BLE001
                log.debug("srh %dkm failed: %s", depth_km, e)

        shear = {}
        for depth_km, key in ((1, "bulk_shear_0_1km_kt"),
                              (3, "bulk_shear_0_3km_kt"),
                              (6, "bulk_shear_0_6km_kt")):
            try:
                su, sv = mpcalc.bulk_shear(p, u, v, height=z,
                                           depth=depth_km * units.km)
                mag = mpcalc.wind_speed(su, sv)
                shear[depth_km] = mag
                out[key] = _mag(mag.to('knots'))
            except Exception as e:                    # noqa: BLE001
                log.debug("shear %dkm failed: %s", depth_km, e)

        # Hodograph shape. Not a single number — these three are what a
        # forecaster actually reads off it. Critical angle near 90 degrees
        # means the low-level shear vector is normal to the storm-relative
        # inflow, which favors rapid low-level rotation; well away from 90 it
        # does not. The SRH ratio is the practical curvature proxy: a large
        # 0-1 km share of the 0-3 km helicity is a curved low-level hodograph,
        # a small share is a straight one.
        try:
            if storm_u is not None:
                out["critical_angle_deg"] = _mag(
                    mpcalc.critical_angle(p, u, v, z, storm_u, storm_v)
                    .to('degrees'))
        except Exception as e:                        # noqa: BLE001
            log.debug("critical angle failed: %s", e)
        try:
            s1, s3 = out.get("srh_0_1km_m2s2"), out.get("srh_0_3km_m2s2")
            if s1 is not None and s3 not in (None, 0):
                out["srh_0_1km_fraction_of_0_3km"] = round(s1 / s3, 2)
        except Exception:
            pass

        # The composites. Fixed-layer formulation — see the module docstring.
        try:
            mucape = mpcalc.most_unstable_cape_cin(p, T, Td,
                                                   depth=300 * units.hPa)[0]
            if 3 in srh and 6 in shear:
                out["supercell_composite_fixed_layer"] = _mag(
                    mpcalc.supercell_composite(mucape, srh[3],
                                               shear[6]).to_base_units())
        except Exception as e:                        # noqa: BLE001
            log.debug("scp failed: %s", e)
        try:
            sbcape = mpcalc.surface_based_cape_cin(p, T, Td)[0]
            if lcl_agl is not None and 1 in srh and 6 in shear:
                out["significant_tornado_fixed_layer"] = _mag(
                    mpcalc.significant_tornado(sbcape, lcl_agl, srh[1],
                                               shear[6]).to_base_units())
        except Exception as e:                        # noqa: BLE001
            log.debug("stp failed: %s", e)

    out.update(_effective_layer(df))
    return out


def _effective_bulk_shear(df, eil_bottom_hpa):
    """SPC effective bulk wind difference, in knots, or None.

    Measured from the effective-inflow-layer base to half the most-unstable
    parcel's equilibrium-level height — a shear depth that scales with how deep
    the storms can actually get, instead of a fixed 6 km that flatters a shallow
    environment and shortchanges a tall one.
    """
    try:
        import numpy as _np
        from metpy.units import units
        import metpy.calc as mpcalc

        p = df['pressure'].to_numpy() * units.hPa
        T = df['temperature'].to_numpy() * units.degC
        Td = df['dewpoint'].to_numpy() * units.degC
        u = df['u'].to_numpy() * units('m/s')
        v = df['v'].to_numpy() * units('m/s')
        z = df['height'].to_numpy() * units.m

        mu_p, mu_t, mu_td, _idx = mpcalc.most_unstable_parcel(
            p, T, Td, depth=300 * units.hPa)
        ascent = p[p <= mu_p]
        if len(ascent) == 0:
            return None
        prof_t = mpcalc.parcel_profile(ascent, mu_t, mu_td)
        el_p, _el_t = mpcalc.el(ascent, T[p <= mu_p], Td[p <= mu_p], prof_t)
        if el_p is None or not _np.isfinite(el_p.m):
            return None

        sfc_z = z[0].m
        el_agl = _np.interp(el_p.m, p.m[::-1], z.m[::-1]) - sfc_z
        eil_agl = _np.interp(float(eil_bottom_hpa), p.m[::-1], z.m[::-1]) - sfc_z
        depth = (el_agl * 0.5) - eil_agl
        if not _np.isfinite(depth) or depth <= 0:
            return None
        su, sv = mpcalc.bulk_shear(p, u, v, height=z,
                                   bottom=(sfc_z + eil_agl) * units.m,
                                   depth=depth * units.m)
        return float(mpcalc.wind_speed(su, sv).to('knots').m)
    except Exception as e:                            # noqa: BLE001
        log.debug("effective bulk shear failed: %s", e)
        return None


def _effective_layer(df):
    """The SPC effective-inflow-layer quantities, via SHARPpy.

    This is what makes SCP and STP mean what a forecaster expects. The fixed
    layers above (0-3 km SRH, 0-6 km shear) are a stand-in; the real parameters
    are computed over the layer that can actually feed the updraft — parcels
    with enough CAPE and little enough CIN — and off a shear depth tied to the
    equilibrium level rather than a fixed 6 km. On an elevated or heavily
    capped profile the two disagree badly.

    Mirrors skewt.py's Route 1 (its ~line 1460 block) so both products read the
    same environment. Entirely optional: no SHARPpy, or a profile it cannot
    digest, just leaves these keys out and the fixed-layer values stand.
    """
    try:
        import numpy as _np
        from sharppy.sharptab import profile, params, interp, winds
    except Exception:
        return {}
    out = {}
    try:
        spd = df['SKNT'].to_numpy()
        drct = df['DRCT'].to_numpy()
        prof = profile.create_profile(
            profile='default',
            pres=df['pressure'].to_numpy(), hght=df['height'].to_numpy(),
            tmpc=df['temperature'].to_numpy(), dwpc=df['dewpoint'].to_numpy(),
            wdir=drct, wspd=spd, missing=-9999.0)

        pbot, ptop = params.effective_inflow_layer(prof)
        if _np.ma.is_masked(pbot) or _np.ma.is_masked(ptop):
            return out                       # no inflow layer — profile is capped
        out["effective_inflow_bottom_hpa"] = round(float(pbot), 1)
        out["effective_inflow_top_hpa"] = round(float(ptop), 1)

        srw = params.bunkers_storm_motion(prof)
        rstu, rstv, lstu, lstv = float(srw[0]), float(srw[1]), float(srw[2]), float(srw[3])
        out["storm_motion_right_mover_kt"] = [round(rstu, 1), round(rstv, 1)]
        out["storm_motion_left_mover_kt"] = [round(lstu, 1), round(lstv, 1)]

        zbot = interp.to_agl(prof, interp.hght(prof, pbot))
        ztop = interp.to_agl(prof, interp.hght(prof, ptop))
        esrh = winds.helicity(prof, lower=zbot, upper=ztop,
                              stu=rstu, stv=rstv)[0]
        if not _np.ma.is_masked(esrh):
            out["effective_srh_m2s2"] = round(float(esrh), 1)
        # Left-mover ESRH too: a left split is the other half of a splitting
        # storm and its helicity has the opposite sign.
        lsrh = winds.helicity(prof, lower=zbot, upper=ztop,
                              stu=lstu, stv=lstv)[0]
        if not _np.ma.is_masked(lsrh):
            out["effective_srh_left_mover_m2s2"] = round(float(lsrh), 1)

        # EBWD: effective-layer bottom up to HALF the equilibrium-level height,
        # per SPC. The EL comes from MetPy rather than SHARPpy's parcelx —
        # parcelx returns a masked `elpres` on these BUFKIT profiles even when
        # the parcel clearly has an EL (2,900 J/kg of CAPE and a profile top at
        # 126 hPa), and chasing that through SHARPpy's internals is not worth it
        # when MetPy answers directly on the same data.
        ebwd_kt = _effective_bulk_shear(df, float(pbot))
        if ebwd_kt is not None:
            out["effective_bulk_shear_kt"] = round(ebwd_kt, 1)

        # True effective-layer SCP — the number SPC mesoanalysis plots.
        if out.get("effective_srh_m2s2") is not None and ebwd_kt is not None:
            from metpy.units import units as _u
            import metpy.calc as _mp
            mucape = _mp.most_unstable_cape_cin(
                df['pressure'].to_numpy() * _u.hPa,
                df['temperature'].to_numpy() * _u.degC,
                df['dewpoint'].to_numpy() * _u.degC,
                depth=300 * _u.hPa)[0]
            out["supercell_composite_effective"] = _mag(
                _mp.supercell_composite(mucape,
                                        out["effective_srh_m2s2"] * _u('m^2/s^2'),
                                        (ebwd_kt * 0.514444) * _u('m/s')
                                        ).to_base_units())
    except Exception as e:                            # noqa: BLE001
        log.debug("effective-layer block failed: %s", e)
    return out


# ===========================================================================
# POINT ENTRY
# ===========================================================================
def hours_since_init(site_code, model):
    """Forecast hour whose valid time is NOW, for this site's latest run.

    A run's f00 IS its initialization, so the offset is just now minus that.
    This exists because forecast hours count from the CYCLE, not from the
    clock: an hourly model is at f01 an hour after it runs, but a model that
    runs 4x/day is at f11 by late morning — and asking that one for f01 hands
    back last night's air. Returns None when f00 will not fetch."""
    p = profiles(site_code, model, (0,))
    if 0 not in p:
        return None
    init = p[0][1]
    if init.tzinfo is None:
        init = init.replace(tzinfo=timezone.utc)
    return max(0, int(round((datetime.now(timezone.utc) - init).total_seconds()
                            / 3600.0)))


def point_parameters(lat, lon, hours=(0, 3, 6, 9, 12), model=None,
                     max_km=250.0, anchor=None):
    """Severe parameters near a point, for a handful of forecast hours.

    Walks MODEL_ORDER (or just `model`) and then the nearest sites carrying it,
    taking the first combination that actually answers. A single site can be
    missing from a cycle; failing over rather than giving up is why this returns
    something on most runs.

    `hours` count from the run's initialization. Pass anchor="now" to shift them
    so the FIRST one lands on the current hour instead — what a 4x/day model
    needs if it is not to answer a "right now" question with its 00Z profile.
    Costs one extra f00 fetch per site tried, to learn the cycle.
    """
    models = (model,) if model else MODEL_ORDER
    for mdl in models:
        for code, dist, name, icao in nearest_sites(lat, lon, mdl,
                                                    max_km=max_km):
            fhrs = hours
            if anchor == "now":
                off = hours_since_init(code, mdl)
                if off is None:
                    continue              # cannot date the cycle -> cannot trust it
                fhrs = tuple(off + h for h in hours)
            rows = []
            for fhr, (df, valid) in sorted(profiles(code, mdl, fhrs).items()):
                try:
                    prm = parameters(df)
                except Exception as e:                # noqa: BLE001
                    log.info("%s %s f%02d params failed (%s)", code, mdl, fhr,
                             type(e).__name__)
                    continue
                if prm:
                    rows.append({"forecast_hour": fhr,
                                 "valid_utc": valid.strftime("%Y-%m-%d %H:%MZ"),
                                 **prm})
            if rows:
                return {
                    "source": f"{mdl.upper()} forecast sounding (BUFKIT)",
                    "site": {"code": code, "icao": icao, "name": name,
                             "distance_km": dist},
                    "note": ("supercell_composite_fixed_layer and "
                             "significant_tornado_fixed_layer use fixed layers "
                             "(MUCAPE with 0-3 km SRH and 0-6 km shear), not "
                             "the SPC effective-inflow-layer formulation — "
                             "read them as regime indicators, not as "
                             "mesoanalysis values"),
                    "by_hour": rows,
                }
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Severe parameters from a forecast sounding")
    ap.add_argument("--lat", type=float)
    ap.add_argument("--lon", type=float)
    ap.add_argument("--site", help="BUFKIT site code (RMG, FTY…) instead of lat/lon")
    ap.add_argument("--model", default=None, choices=list(_MODEL_LETTER))
    ap.add_argument("--fhr", type=int, default=None, help="single forecast hour")
    ap.add_argument("--hours", default="0,3,6,9,12",
                    help="comma-separated forecast hours")
    ap.add_argument("--sites", action="store_true",
                    help="just list the nearest sites and exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if a.sites:
        if a.lat is None or a.lon is None:
            ap.error("--sites needs --lat and --lon")
        for code, d, name, icao in nearest_sites(a.lat, a.lon,
                                                 a.model or "hrrr", count=8):
            print(f"  {d:6.1f} km  {code:5} {icao:5} {name}")
        return 0

    hours = [a.fhr] if a.fhr is not None else \
        [int(h) for h in a.hours.split(",") if h.strip()]

    if a.site:
        mdl = a.model or "hrrr"
        rows = []
        for fhr in hours:
            df, valid = profile(a.site, mdl, fhr)
            rows.append({"forecast_hour": fhr,
                         "valid_utc": valid.strftime("%Y-%m-%d %H:%MZ"),
                         **parameters(df)})
        print(json.dumps({"site": a.site, "model": mdl, "by_hour": rows},
                         indent=1))
        return 0

    if a.lat is None or a.lon is None:
        ap.error("need --lat/--lon or --site")
    res = point_parameters(a.lat, a.lon, hours=hours, model=a.model)
    if not res:
        print("No forecast sounding available for that point.", file=sys.stderr)
        return 1
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

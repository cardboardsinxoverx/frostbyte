"""nexrad_tools.py — the NEXRAD pane's side buttons, minus the widgets.

COD's single-site page hangs six buttons down the left edge of the scan: a
site map, the active severe warnings, a product description, the radar
status message, share, and save. The pane in frostbyte_gui draws the
buttons; this answers them. Qt-free and plotting-free on purpose, the same
reason nexrad_sites is its own module: the GUI process asks these questions
and must not pay for the render stack to do it.

    active_warnings()        TOR / SVR / FFW / SQW (and storm SPS) out now, with the radars that see them
    radar_status(icao)       the site's latest FTM (radar status / outage notice)
    product_note(code)       what the product is and how to read it
    cod_link(icao, code, n)  the same view on weather.cod.edu (None off COD)
    save_loop(paths, ...)    the loaded scans as a GIF, an MP4 or a ZIP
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
import contextlib
import errno
import math
import os
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone

from nexrad_sites import SITES, is_tdwr, site3, site_product

NWS_API = "https://api.weather.gov"
UA = "FrostByte (weather desktop app)"

# The four warnings a radar operator is watching for, in the order a list
# should read them. COD's table is the first two; flash flood and snow squall
# are storm-based polygons too, and a radar is how both get warned.
WARNING_EVENTS = ("Tornado Warning", "Severe Thunderstorm Warning",
                  "Flash Flood Warning", "Snow Squall Warning")
# ...and the storm-based Special Weather Statement, listed after them. The
# pane draws every SPS polygon (chartreuse, dashed, its gust and hail on a
# chip), and a list of what is out that leaves off half the boxes on the map
# had Evan asking what the green ones were (2026-09-21). Only the ones with
# a polygon: a zone-wide fog or wind SPS has no storm and no radar.
STATEMENT_EVENTS = ("Special Weather Statement",)
LISTED_EVENTS = WARNING_EVENTS + STATEMENT_EVENTS
# How far a radar can be from a warning and still count as "available" for
# it: the Level III products' own 230 km reach.
RADAR_REACH_KM = 230.0
MAX_RADARS = 4
# How long the newest scan is held at the end of a saved loop, in frames
# at the loop's own rate. The GIF writer spells the same pause as a 4x
# frame duration; a video has no per-frame duration to stretch, so it
# gets the frame four times.
MP4_HOLD_FRAMES = 4


# --- product descriptions ---------------------------------------------------
_NOTES = {
    "refl": (
        "Base Reflectivity",
        "Returned power at one elevation angle, in dBZ, on the 0.25 km x 0.5° "
        "super-resolution grid out to 460 km. It is the intensity of whatever "
        "the beam hit: rain, snow and hail, but also insects, birds, chaff, "
        "ground clutter and anomalous propagation. Clear-air VCPs make the "
        "biological bloom around the site obvious on warm evenings.\n\n"
        "The beam climbs with range (about 3 kft at 60 nm on the 0.5° tilt, "
        "near 10 kft at 120 nm) and broadens, so distant echoes are sampled "
        "high and smoothed. Higher tilts look over the low-level structure; "
        "stepping through them is a poor man's cross-section."),
    "vel": (
        "Base Velocity",
        "Radial velocity, the component of target motion along the beam, in "
        "kt. Green is inbound, red outbound; the zero isodop runs "
        "perpendicular to the flow. Only the along-beam part is measured, so "
        "wind blowing across the beam reads zero however strong it is.\n\n"
        "Look for couplets (tight inbound/outbound pairs), convergence and "
        "divergence signatures, and the S-shape of veering or backing with "
        "height. Range folding (purple) and aliasing are artifacts of the "
        "pulse repetition frequency, not weather."),
    "srm": (
        "Storm Relative Mean Velocity",
        "Base velocity with the mean storm motion subtracted, so the flow is "
        "shown as the storm feels it. Rotation that is smeared by fast storm "
        "motion in base velocity stands out here as a tighter couplet.\n\n"
        "The subtracted motion is the algorithm's average for the volume, not "
        "for any one cell: a storm moving differently from the mean (a right "
        "mover, say) is only partly corrected."),
    "zdr": (
        "Differential Reflectivity",
        "Horizontal minus vertical reflectivity, in dB, which reads the shape "
        "of the targets. Large oblate raindrops run high (+2 to +5 dB); "
        "tumbling hail and dry snow sit near 0; vertically oriented ice can "
        "go negative.\n\n"
        "Useful signatures: the ZDR column above the melting level marks an "
        "updraft lofting liquid; a ZDR arc along the forward-flank gradient "
        "marks size sorting in strong low-level shear; very high values in "
        "weak reflectivity are usually insects."),
    "cc": (
        "Correlation Coefficient",
        "How alike the horizontal and vertical returns are from pulse to "
        "pulse, 0 to 1. Uniform meteorological targets (rain, snow) run above "
        "0.97. Mixtures drop it: the melting layer (bright band) at 0.90-0.97, "
        "large or wet hail lower.\n\n"
        "Non-meteorological targets fall well below 0.80. A low-CC area "
        "collocated with a velocity couplet and reflectivity is the tornado "
        "debris signature; broad low CC in clear air is biology."),
    "kdp": (
        "Specific Differential Phase",
        "The range derivative of differential phase, in °/km. It responds to "
        "the liquid water content along the beam and is immune to attenuation, "
        "partial beam blockage and calibration error, which makes it the "
        "better rainfall-rate field in heavy rain.\n\n"
        "High KDP with high reflectivity is heavy rain; high reflectivity "
        "with near-zero KDP points to hail dominating the return. KDP columns "
        "above the melting level mark updrafts, like ZDR columns."),
    "OHA": (
        "One-Hour Precipitation",
        "Radar-estimated rainfall over the last 60 minutes, in inches, from "
        "the dual-pol QPE (rate by hydrometeor class, R(Z), R(KDP) and "
        "R(Z,ZDR) blended). Updated every volume.\n\n"
        "Estimates are poorest in hail contamination, the bright band, beyond "
        "the melting level at long range, and under beam blockage; gauges "
        "remain the ground truth."),
    "DTA": (
        "Storm Total Precipitation",
        "Radar-estimated accumulation since the start of the current "
        "precipitation event, in inches (the digital DTA, which this feed "
        "carries in 0.02 in steps). "
        "The event resets after an hour with no rain over the domain, so the "
        "start time differs site to site.\n\n"
        "The same dual-pol QPE as the one-hour product, with the same "
        "weaknesses; totals near hail cores and in the bright band run high."),
    "DVL": (
        "Vertically Integrated Liquid",
        "Liquid water content summed through the column, in kg/m², computed "
        "from reflectivity at every tilt (the digital, high-resolution "
        "version). A quick look at where the deep, water-loaded cores are.\n\n"
        "VIL tracks hail potential only loosely: the value needed for severe "
        "hail rises with the freezing level, which is why VIL density (VIL "
        "over echo top) is the better comparison across seasons."),
    "EET": (
        "Enhanced Echo Tops",
        "The highest altitude, in kft, where reflectivity reaches 18 dBZ. "
        "The enhanced algorithm interpolates between tilts instead of "
        "reporting the tilt height, removing the old stair-step look.\n\n"
        "Tall tops mark strong updrafts; a rapid rise often leads severe "
        "reports. Above the highest tilt close to the radar the top cannot "
        "be seen (cone of silence) and reads low."),
    "NVW": (
        "VAD Wind Profile",
        "Wind barbs by height from the velocity-azimuth display: a sine fit "
        "to radial velocity around a ring at each altitude. Columns are "
        "volume scans, so the wall shows how the profile evolves.\n\n"
        "It needs scatterers at each level; ND means not enough return. In "
        "precipitation it samples the whole cylinder around the radar, so it "
        "is a local mean rather than a point sounding."),
    "HHC": (
        "Hybrid Hydrometeor Classification",
        "The dual-pol algorithm's best guess at what each gate is: biological, "
        "ground clutter, ice crystals, dry or wet snow, light/moderate or "
        "heavy rain, big drops, graupel, hail with rain, large or giant hail, "
        "or unknown. Built from reflectivity, ZDR, CC and KDP with the "
        "melting-layer height.\n\n"
        "It is fuzzy logic, and most wrong where the inputs are noisy: near "
        "the melting layer, at long range and in non-uniform beam filling. "
        "Treat it as a summary of the dual-pol fields, not a replacement."),
}


# Level II (nexrad_l2): the radar's base data, every tilt of the volume.
_L2_WHAT = ("Level II is the radar's own base data off the AWS NEXRAD "
            "buckets: every tilt the VCP scans, not just the four the RPG "
            "sends as Level III, on the native gates (0.25 km, and 0.5° "
            "radials on the super-res cuts). The tilt picker goes to the "
            "volume's nearest cut; the bar names the angle drawn and the gate "
            "size. The newest volume shows each cut as soon as the radar "
            "finishes it.")
_L2_NOTES = {
    "REF": ("Level II Reflectivity",
            "Returned power in dBZ at the picked tilt, read from the "
            "surveillance cut where the VCP splits one (it reaches 460 km). "
            "Stepping up through the tilts shows how deep a core goes and "
            "where the overhang and bounded weak echo sit.\n\n" + _L2_WHAT),
    "VEL": ("Level II Radial Velocity",
            "Radial velocity in kt from the Doppler cut, green inbound and "
            "red outbound, purple where the gate is range folded. It is not "
            "dealiased: speeds past the Nyquist velocity (Vn, in the bar) "
            "wrap to the other color. Upper tilts show the mid-level "
            "mesocyclone the lowest one undercuts.\n\n" + _L2_WHAT),
    "SW": ("Level II Spectrum Width",
           "The spread of radial velocities inside a gate, in kt. Wide "
           "spectra mark turbulence, shear across the beam, a couplet's core "
           "and boundaries; quiet stratiform rain reads narrow. Noisy where "
           "the signal is weak.\n\n" + _L2_WHAT),
    "ZDR": ("Level II Differential Reflectivity",
            "Horizontal over vertical reflectivity in dB: big oblate drops "
            "read high, tumbling hail near zero, and a ZDR column above the "
            "melting level on the upper tilts marks an updraft lofting "
            "drops.\n\n" + _L2_WHAT),
    "RHO": ("Level II Correlation Coefficient",
            "How alike the horizontal and vertical returns are gate to gate: "
            "near 1.0 in uniform rain or snow, lower in hail mixtures and the "
            "melting layer, and well down in debris, birds, insects and "
            "clutter.\n\n" + _L2_WHAT),
    "KDP": ("Level II Specific Differential Phase",
            "Degrees per km, derived here as half the range slope of ΦDP "
            "fit over 5 km, kept where CC is 0.90 or more and reflectivity "
            "20 dBZ or more. High KDP is heavy liquid water, and it is "
            "immune to attenuation and hail contamination. Smoother in cores "
            "and noisier at the fringes than the RPG's own N0K.\n\n"
            + _L2_WHAT),
    "PHI": ("Level II Differential Phase",
            "ΦDP in degrees, the phase lag the vertical wave builds up "
            "against the horizontal through liquid water. It starts near "
            "the system's own offset and climbs with range behind heavy "
            "rain; its slope is KDP.\n\n" + _L2_WHAT),
    # The analysis products (nexrad_l2_analysis), made here from the above.
    "DV": ("Level II Dealiased Velocity",
           "Radial velocity with the folding taken out: a 70 kt inbound at a "
           "Nyquist of 60 kt reads 70 kt inbound, not 50 outbound. Made "
           "here in two steps. First, a wind per range ring is fitted in a "
           "way folding cannot fool (the alias-robust VAD, helped by the "
           "volume's own wind profile where a ring is too thin). Then each "
           "echo area is unwrapped as a whole, the way phase is unwrapped, "
           "and set on that wind. Shear sharper than the Nyquist from one "
           "gate to the next, with no smooth way round it, can still come "
           "out one fold off; the raw Vel is always a click away.\n\n"
           + _L2_WHAT),
    "SRV": ("Level II Storm-Relative Velocity",
            "Dealiased velocity with the storm's own motion taken out, so "
            "rotation reads as a couplet instead of a smear of one color. "
            "The motion is the Bunkers right mover off the RAP (or GFS) "
            "column at the radar for the hour, or the one set under Storm "
            "motion on the rail; the bar says which. Any Level II tilt, "
            "where the RPG's N0S is one tilt and an averaged motion.\n\n"
            + _L2_WHAT),
    "ET": ("Level II Echo Tops (18 dBZ)",
           "The highest the 18 dBZ echo reaches, in kft above sea level. "
           "Built from every tilt of the volume, interpolated between the "
           "highest tilt at 18 dBZ and the one above it, as the RPG's EET "
           "is. The top tilt cannot see above itself close to the radar, "
           "so tops near the site are floors, not measurements (the cone "
           "of silence)."),
    "VIL": ("Level II Vertically Integrated Liquid",
            "Liquid water in the column, kg/m², from every tilt's "
            "reflectivity (Greene & Clark, capped at 56 dBZ so hail does "
            "not count as rain). Under 1 kg/m² is left clear. The whole "
            "volume is fetched for it, so it arrives once the volume is "
            "done."),
    "VILD": ("Level II VIL Density",
             "VIL over the 18 dBZ echo top, in g/m³ (Amburn & Wolf). It "
             "takes the height out of VIL: 3.5 and up means severe hail is "
             "likely, whatever the season or the storm's depth."),
    "MESH": ("Level II Maximum Expected Size of Hail",
             "Witt's hail index: the reflectivity above the freezing level, "
             "weighted toward the −20 °C level, turned into a hail size in "
             "inches. The 0 °C and −20 °C heights come from the RAP/GFS "
             "column at the radar for the hour. It tends to run large; "
             "read it as a guide to the size, not a measurement."),
    "POSH": ("Level II Probability of Severe Hail",
             "The chance of hail an inch or larger, in 10 % steps: Witt's "
             "hail index against a threshold that rises with the freezing "
             "level (a warm, deep column needs more ice aloft for the same "
             "odds)."),
}


_NOTES["NOWC"] = (
    "FrostByte Nowcast",
    "The newest reflectivity scan carried forward, five minutes a frame to "
    "an hour, on the motion the last five scans show (block-by-block phase "
    "correlation, averaged, the newest pair counted twice). Advection only: "
    "no growth, no decay, no model. It says where what is on the scope now "
    "will be, and nothing about a cell that has not formed yet, or one "
    "about to collapse. Each frame wears the warnings in effect at its "
    "own time. Read it against the last hour's loop: where the "
    "extrapolation and the trend disagree, trust the trend.")


def _note_key(code):
    code = str(code or "").upper()
    if code in _NOTES:
        return code
    return {"B": "refl", "G": "vel", "U": "vel", "S": "srm", "X": "zdr",
            "C": "cc", "K": "kdp"}.get(code[-1:], "")


def product_note(code):
    """(title, text) describing the product `code`, or None if unknown."""
    import nexrad_l2
    got = nexrad_l2.parse_code(code)
    if got is not None:
        return _L2_NOTES.get(got[0])
    return _NOTES.get(_note_key(code))


# --- COD link -----------------------------------------------------------------
# COD's own menu still says DSP for Storm Total; we load DTA (see radar_nexrad).
_COD_CODE = {"DTA": "DSP"}

# Radars on the Level III feed that COD's NEXRAD page does not carry. Asked
# for one, COD does not say so: it quietly shows Chicago (the page title
# reads "COD NEXRAD: LOT"). Checked 2026-09-17 against COD's site map (154
# sites) and the page each of our 158 opens: only the two Korean radars fall
# back. San Juan and Guam are carried although the US map has no dot for them,
# and COD moves Alaska and Hawaii to their own regions by itself.
COD_MISSING = frozenset({"RKJK", "RKSG"})


def cod_link(icao, code, n=24):
    """The same site, product and loop length on COD's NEXRAD page, or None
    for a radar COD does not carry."""
    if str(icao or "").upper() in COD_MISSING or is_tdwr(icao):
        return None                      # COD carries no TDWR either
    if str(code or "").upper().startswith("L2"):
        return None                  # COD's page is Level III only
    return ("https://weather.cod.edu/satrad/nexrad/?parms="
            f"{site3(icao)}-{_COD_CODE.get(code, code)}-1-{int(n)}-100-usa-rad")


# --- geometry -------------------------------------------------------------------
def _km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))


def _ring(geometry):
    """The outer ring of a Polygon/MultiPolygon as [(lon, lat)], or []."""
    g = geometry or {}
    coords = g.get("coordinates") or []
    try:
        if g.get("type") == "Polygon":
            return [tuple(p[:2]) for p in coords[0]]
        if g.get("type") == "MultiPolygon":
            return [tuple(p[:2]) for poly in coords for p in poly[0]]
    except (IndexError, TypeError):
        pass
    return []


def radars_for(ring, reach_km=RADAR_REACH_KM, limit=MAX_RADARS):
    """Sites within reach of any vertex of a warning polygon, nearest first."""
    if not ring:
        return []
    best = {}
    for icao, (_n, _s, lat, lon) in SITES.items():
        if is_tdwr(icao):
            # The WSR-88Ds only: a warning's radar is loaded on whatever the
            # rail is showing, and a TDWR has no dual-pol and a 48 nm reach.
            continue
        d = min(_km(lat, lon, plat, plon) for plon, plat in ring)
        if d <= reach_km:
            best[icao] = d
    return sorted(best, key=best.get)[:limit]


# --- warnings -------------------------------------------------------------------
def _first(v):
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    return str(v or "").strip()


def _utc(s):
    try:
        return datetime.fromisoformat(str(s)).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


# The warning offices whose ICAO id is not K + their three-letter AWIPS
# node: Alaska, Hawaii, Puerto Rico, Guam and American Samoa. (San Juan is
# TJSJ, not a letter in front of SJU, so a prefix rule cannot do it.)
_OFFICE_ICAO = {"AFC": "PAFC", "AFG": "PAFG", "AJK": "PAJK", "HFO": "PHFO",
                "SJU": "TJSJ", "GUM": "PGUM", "PPG": "NSTU"}


def office_icao(node):
    """The issuing office's ICAO id from its three-letter AWIPS node
    ('LOT' -> 'KLOT', 'AFC' -> 'PAFC'), or "" for none."""
    node = str(node or "").strip().upper()
    if not node:
        return ""
    return _OFFICE_ICAO.get(node, "K" + node)


def parse_warning(feature):
    """One alerts-API feature -> the row the warnings table shows, or None
    for anything that is not one of WARNING_EVENTS -- or a storm-based
    statement (STATEMENT_EVENTS with a polygon)."""
    p = (feature or {}).get("properties") or {}
    event = (p.get("event") or "").strip()
    if event not in LISTED_EVENTS:
        return None
    par = p.get("parameters") or {}
    sender = _first(par.get("AWIPSidentifier"))[-3:] or ""
    hail = _first(par.get("maxHailSize"))
    wind = _first(par.get("maxWindGust"))
    ring = _ring(feature.get("geometry"))
    if event in STATEMENT_EVENTS and not ring:
        return None
    return {
        "id": p.get("id") or feature.get("id") or "",
        "event": event,
        "areas": "; ".join(z.strip() for z in
                           (p.get("areaDesc") or "").split(";") if z.strip()),
        "tornado": _first(par.get("tornadoDetection")),
        "damage": (_first(par.get("tornadoDamageThreat"))
                   or _first(par.get("thunderstormDamageThreat"))
                   or _first(par.get("flashFloodDamageThreat"))),
        "hail": f"{hail} in" if hail and hail[0].isdigit() else hail,
        "wind": wind.upper() if wind else "",
        "radars": radars_for(ring),
        "office": office_icao(sender) or (p.get("senderName") or ""),
        "sender": p.get("senderName") or "",
        "issued": _utc(p.get("sent") or p.get("effective")),
        "expires": _utc(p.get("expires") or p.get("ends")),
        "headline": p.get("headline") or "",
        "text": "\n\n".join(t for t in (p.get("description"),
                                         p.get("instruction")) if t),
    }


def active_warnings(timeout=15):
    """Every active TOR/SVR/FFW/SQW, tornado first then newest first, and
    after them every storm-based Special Weather Statement.

    Returns a list of parse_warning rows, or None when the feed could not
    be reached -- which is a different answer from "nothing is out"."""
    import requests
    try:
        r = requests.get(f"{NWS_API}/alerts/active",
                         params={"status": "actual",
                                 "event": ",".join(LISTED_EVENTS)},
                         timeout=timeout,
                         headers={"User-Agent": UA,
                                  "Accept": "application/geo+json"})
        r.raise_for_status()
        feats = r.json().get("features", [])
    except Exception as e:                                    # noqa: BLE001
        print(f"[WARN] nexrad warnings: fetch failed ({e}).")
        return None
    rows = [w for w in (parse_warning(f) for f in feats or []) if w]
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    rows.sort(key=lambda w: (LISTED_EVENTS.index(w["event"]),
                             -(w["issued"] or epoch).timestamp()))
    return rows


# --- radar status ---------------------------------------------------------------
def radar_status(icao, timeout=15):
    """The site's newest FTM (the WSR-88D status / outage notice).

    Returns {"issued": datetime, "text": str}, {} when the NWS feed holds no
    message for this radar (it keeps roughly two weeks), or None when the
    feed could not be reached."""
    import requests
    hdr = {"User-Agent": UA}
    try:
        r = requests.get(
            f"{NWS_API}/products/types/FTM/locations/{site3(icao)}",
            timeout=timeout, headers=hdr)
        r.raise_for_status()
        graph = r.json().get("@graph") or []
        if not graph:
            return {}
        newest = max(graph, key=lambda g: g.get("issuanceTime") or "")
        r = requests.get(f"{NWS_API}/products/{newest['id']}",
                         timeout=timeout, headers=hdr)
        r.raise_for_status()
        body = r.json()
    except Exception as e:                                    # noqa: BLE001
        print(f"[WARN] nexrad status: {icao} fetch failed ({e}).")
        return None
    return {"issued": _utc(body.get("issuanceTime")),
            "text": (body.get("productText") or "").strip()}


# --- is there a newer scan? (newest_scan, the pane's catch-up check) -------------
THREDDS_L3 = "https://thredds.ucar.edu/thredds/catalog/nexrad/level3"
# The names radar_nexrad's catalog reader (_CAT_RE, _parse_valid) lists and
# dates: Level3_<SITE3>_<PROD>_<YYYYMMDD>_<HHMM>.nids.
_SCAN_PATTERN = r'name="Level3_[A-Z0-9]+_[A-Z0-9]+_(\d{8})_(\d{4})\.nids"'


def newest_scan(icao, code, now=None, timeout=15):
    """Valid time (UTC) of the newest scan THREDDS lists for one site and
    product, or None when that cannot be told.

    The pane's five-minute catch-up asks this before it starts a renderer.
    radar_nexrad --panel is a whole interpreter with matplotlib, cartopy and
    MetPy behind it -- about ten seconds of a core and a few hundred MB just
    to list the day's catalog -- and in clear air (VCP 31/32, a volume every
    ten minutes) half of those catch-ups found nothing new. One catalog GET
    answers the same question.

    Today's catalog first, then yesterday's when today's lists nothing (just
    past 00Z, or a product gone quiet). None -- "don't know, go and look" --
    on any network or HTTP trouble, and when neither day lists a scan."""
    import re
    from datetime import timedelta
    import requests
    import nexrad_l2
    if nexrad_l2.is_l2(code):
        # Level II: the newest volume either AWS bucket lists (archive, or
        # the one the radar is scanning now).
        return nexrad_l2.newest_volume(icao, now=now)
    now = now or datetime.now(timezone.utc)
    s3 = site3(icao)
    code = site_product(icao, code) or code      # a TDWR's own product
    for back in (0, 1):
        day = (now - timedelta(days=back)).strftime("%Y%m%d")
        url = f"{THREDDS_L3}/{code.upper()}/{s3}/{day}/catalog.xml"
        try:
            r = requests.get(url, timeout=timeout, headers={"User-Agent": UA})
        except Exception as e:                                # noqa: BLE001
            print(f"[WARN] nexrad catch-up: {icao} {code} listing failed ({e}).")
            return None
        if r.status_code == 404:
            continue                  # no directory for that day (yet)
        if r.status_code != 200:
            return None
        stamps = re.findall(_SCAN_PATTERN, r.text)
        if stamps:
            d, hm = max(stamps)
            return datetime.strptime(d + hm, "%Y%m%d%H%M").replace(
                tzinfo=timezone.utc)
    return None


# --- save -----------------------------------------------------------------------
def save_name(icao, code, n, kind, when=None):
    """kvwx_n0b_24f_20260917_0023.gif -- site, product, depth, newest scan."""
    stamp = (when or datetime.now(timezone.utc)).strftime("%Y%m%d_%H%M")
    # A Level II code carries its tilt (L2VEL@0.5): no '@' in a file name.
    code = str(code).replace("@", "_")
    return f"{icao.lower()}_{code.lower()}_{int(n)}f_{stamp}.{kind}"


def save_loop(paths, out_path, kind="gif", fps=8):
    """Write the scans in `paths` (oldest first) as an animated GIF, an H.264
    MP4, or a ZIP of the PNGs. Returns the path written: `out_path`, or a
    numbered neighbor of it (kvwx_n0b_24f_..._2.gif) when `out_path` is held
    open by another program.

    The GIF shares one palette, so the colorbar and the map do not shimmer
    from frame to frame the way per-frame quantizing makes them. It is built
    from a strip of scans sampled across the loop, not the newest alone: an
    echo only the older scans carry would otherwise snap to the nearest
    color the newest one had.

    The MP4 keeps every color the scans have — a GIF has 256 for the whole
    loop, and dual-pol CC and ZDR spend them fast — in about half the file
    (48 KILN scans: 13 MB against the GIF's 28), and it is the format that
    plays in a slide, a post or a phone's video roll. It needs ffmpeg; the
    GIF and the ZIP do not.

    Everything is written to a .part file first and moved into place at the
    end; a write that fails for any reason removes it, rather than leaving
    tens of megabytes of half a GIF in the reader's output folder."""
    if kind not in ("gif", "mp4", "zip"):
        raise ValueError(f"unknown kind {kind!r}")
    paths = [p for p in paths if p and os.path.exists(p)]
    if not paths:
        raise ValueError("no frames to save")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    tmp = out_path + ".part"
    try:
        if kind == "zip":
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
                for p in paths:
                    z.write(p, os.path.basename(p))
        elif kind == "mp4":
            _write_mp4(paths, tmp, fps)
        else:
            _write_gif(paths, tmp, fps)
        return _move_into_place(tmp, out_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def _write_gif(paths, tmp, fps):
    """The loop as a GIF, one frame in memory at a time.

    Pillow's save_all holds every frame of the animation until it has seen
    the last one, and this used to hand it a list besides: a 200-scan save
    held both, about 0.56 GB, inside the GUI process. The frames are written
    here as they are decoded instead, each cropped to what changed since the
    one before (the delta Pillow's own writer takes), through Pillow's GIF
    header and frame encoders."""
    from PIL import GifImagePlugin, Image, ImageChops
    picks = sorted({0, len(paths) // 3, (2 * len(paths)) // 3,
                    len(paths) - 1})
    thumbs = []
    for i in picks:
        with Image.open(paths[i]) as im:
            t = im.convert("RGB")
            t.thumbnail((400, 400))
            thumbs.append(t)
    strip = Image.new("RGB", (sum(t.width for t in thumbs),
                              max(t.height for t in thumbs)))
    x = 0
    for t in thumbs:
        strip.paste(t, (x, 0))
        x += t.width
    base = strip.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    ms = int(round(1000.0 / max(1, int(fps))))
    last = len(paths) - 1
    prev = None
    with open(tmp, "wb") as fp:
        for k, p in enumerate(paths):
            with Image.open(p) as im:
                frame = im.convert("RGB").quantize(
                    palette=base, dither=Image.Dither.NONE)
            if prev is None:
                # The first frame's size is the canvas; its palette (every
                # frame's, quantized to `base`) is the global color table.
                header, _used = GifImagePlugin.getheader(frame,
                                                         info={"loop": 0})
                for chunk in header:
                    fp.write(chunk)
                box = (0, 0) + frame.size
            elif frame.size != prev.size:
                raise ValueError("the scans are not all the same size")
            else:
                box = (ImageChops.subtract_modulo(frame, prev).getbbox()
                       or (0, 0, 1, 1))       # identical: a 1 px no-op frame
            piece = frame if box == (0, 0) + frame.size else frame.crop(box)
            # Hold the newest scan, as COD's loop does, so the end reads as
            # "now".
            for chunk in GifImagePlugin.getdata(
                    piece, offset=box[:2], disposal=1,
                    duration=ms * 4 if k == last else ms):
                fp.write(chunk)
            prev = frame
        fp.write(b";")


class FFmpegMissing(RuntimeError):
    """No ffmpeg on the machine, so there is nothing to encode an MP4 with.
    Its own class so the pane can say the one sentence that fixes it instead
    of relaying an OS error, and so the Save dialog can gray the button
    before the reader spends a save on it."""


_FFMPEG = None


def ffmpeg_exe():
    """The ffmpeg binary, or "" — a system install first, then the one
    imageio_ffmpeg ships with the app (the order the map modules' own
    _find_ffmpeg uses). Probed rather than assumed, so a missing encoder is
    said up front instead of at the end of a 200-scan walk.

    Answered once per process and remembered: the Save dialog asks on every
    open to decide whether its MP4 button is live, and imageio_ffmpeg's
    lookup RUNS its binary (`ffmpeg -version`) to validate it — a fork on the
    GUI thread is not what a button's enabled state is worth."""
    global _FFMPEG
    if _FFMPEG is None:
        _FFMPEG = shutil.which("ffmpeg") or ""
        if not _FFMPEG:
            try:
                import imageio_ffmpeg
                _FFMPEG = imageio_ffmpeg.get_ffmpeg_exe() or ""
            except Exception:                                # noqa: BLE001
                _FFMPEG = ""
    return _FFMPEG


def _write_mp4(paths, tmp, fps):
    """The loop as H.264, fed to ffmpeg one raw frame at a time on a pipe.

    Piped rather than staged as a renamed, numbered folder of PNGs: the scans
    already exist in the cache under names ffmpeg's image sequencer cannot
    read, and copying 200 of them to give it a %03d pattern spends most of a
    gigabyte of disk for a file about to be a few megabytes. The pipe also
    holds the same memory line the GIF writer does — one decoded frame at a
    time, never the loop.

    Dimensions are forced EVEN: yuv420p halves both axes for chroma, and
    libx264 refuses an odd width outright. The newest scan is held at the
    end, as the GIF does and as COD's loop does, so the video reads as
    "now" rather than snapping back to the oldest scan.

    `-f mp4` is explicit because the file being written is the .part, and
    ffmpeg would otherwise have no extension to guess the container from."""
    from PIL import Image
    exe = ffmpeg_exe()
    if not exe:
        raise FFmpegMissing("ffmpeg not found")
    with Image.open(paths[0]) as im:
        size = im.size
    w, h = size[0] & ~1, size[1] & ~1
    if w < 2 or h < 2:
        raise ValueError("the scans are too small to encode")
    rate = max(1, min(60, int(fps)))
    cmd = [exe, "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{w}x{h}", "-r", str(rate), "-i", "-",
           "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart",
           "-f", "mp4", tmp]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    broke = False
    try:
        for k, path in enumerate(paths):
            with Image.open(path) as im:
                frame = im.convert("RGB")
            if frame.size != size:
                raise ValueError("the scans are not all the same size")
            raw = frame.crop((0, 0, w, h)).tobytes()
            # The newest scan four times over: HOLD_FRAMES at `rate` is the
            # same half-second pause the GIF writer gives it.
            for _ in range(MP4_HOLD_FRAMES if k == len(paths) - 1 else 1):
                proc.stdin.write(raw)
    except BrokenPipeError:
        # ffmpeg died partway; its stderr below says why, and that reads far
        # better than "broken pipe".
        broke = True
    finally:
        with contextlib.suppress(OSError, ValueError):
            proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        proc.stderr.close()
        proc.wait()
    if proc.returncode != 0 or broke:
        raise RuntimeError(err.strip()[-300:] or "ffmpeg failed")


def _move_into_place(tmp, out_path, tries=20):
    """os.replace, except that a file of the same name held open elsewhere --
    the last save still up in a viewer, a sync client uploading it -- makes
    Windows refuse the rename. Saving twice before a new scan lands gives the
    same name, so that is not rare; the loop then takes the next free
    numbered name beside it instead of failing."""
    try:
        os.replace(tmp, out_path)
        return out_path
    except PermissionError:
        stem, ext = os.path.splitext(out_path)
        for k in range(2, tries + 2):
            alt = f"{stem}_{k}{ext}"
            if os.path.exists(alt):
                continue
            try:
                os.replace(tmp, alt)
                return alt
            except PermissionError:
                continue
        raise


def save_error_text(e):
    """A failed save, in a sentence for the pane's status line rather than
    the OS's own wording."""
    if isinstance(e, FFmpegMissing):
        return ("MP4 needs ffmpeg — install it, or: pip install "
                "imageio-ffmpeg. GIF and ZIP work without it")
    if isinstance(e, PermissionError):
        return ("save failed — the file is open in another program, or the "
                "folder is read-only; close it and save again")
    if isinstance(e, OSError) and e.errno == errno.ENOSPC:
        return "save failed — the disk is full"
    if isinstance(e, OSError):
        return "save failed — the file could not be written"
    if isinstance(e, ValueError) and "no frames" in str(e):
        return "save failed — none of the loaded scans are on disk any more"
    if isinstance(e, RuntimeError):
        return f"save failed — the encoder stopped: {e}"
    return f"save failed — {e}"


# --------------------------------------------------------------------------
# The reader's threshold, applied to a finished frame. radar_nexrad --panel
# saves every scan with two layers beside it (render_ppi's layers_to): the
# frame with its echoes hidden, and an index image whose gray is each echo
# pixel's color bin. A floor is a pixel swap -- bins under it take the
# echo-free pixel -- so changing it redraws nothing: no render, no lane.
# --------------------------------------------------------------------------
def layer_paths(frame):
    """(echo-free frame, bin index) beside `frame`."""
    base = frame[:-4] if frame.endswith(".png") else frame
    return base + ".clear.png", base + ".idx.png"


_TABLES = {}


def frame_table(frame):
    """The product's color bins for a panel frame (its dir's table.json),
    or None."""
    path = os.path.join(os.path.dirname(frame), "table.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    hit = _TABLES.get(path)
    if hit is None or hit[0] != mtime:
        import json
        try:
            with open(path) as f:
                hit = (mtime, json.load(f))
        except (OSError, ValueError):
            return None
        _TABLES[path] = hit
    return hit[1]


def floor_lut(table, floor):
    """256 booleans: which index grays a floor hides. Gray g (1..254) holds
    values lo + (g - 1) * step up to one step more (radar_nexrad.index_scale);
    it goes when its middle is under the floor -- by magnitude for velocity,
    so both sides of a couplet stay. 0 (no echo) and 255 (past the top)
    never do."""
    import numpy as np
    lo, step = float(table["lo"]), float(table["step"])
    v = lo + (np.arange(256) - 0.5) * step
    if table.get("symmetric"):
        v = np.abs(v)
    lut = v < float(floor)
    lut[0] = lut[255] = False
    return lut


def can_floor(frame):
    return (frame_table(frame) is not None
            and all(os.path.exists(p) for p in layer_paths(frame)))


def apply_floor(frame, floor):
    """`frame` with everything under `floor` taken off, as an RGB uint8
    array; None when the frame has no layers (drawn before they existed, or
    a product with no scale) -- the caller shows it as it is."""
    if floor is None or not can_floor(frame):
        return None
    import numpy as np
    from PIL import Image
    table = frame_table(frame)
    clear_p, idx_p = layer_paths(frame)
    with Image.open(frame) as im:
        out = np.array(im.convert("RGB"))
    with Image.open(idx_p) as im:
        idx = np.asarray(im.convert("L"))
    with Image.open(clear_p) as im:
        clear = np.asarray(im.convert("RGB"))
    if idx.shape != out.shape[:2] or clear.shape != out.shape:
        return None
    hide = floor_lut(table, floor)[idx]
    out[hide] = clear[hide]
    return out


# --------------------------------------------------------------------------
# The value under the cursor, for the scale's hover marker. The same index
# layer the floor reads: its gray is the gate's value (radar_nexrad.
# index_scale), so a pixel of the frame is a number without a render.
# --------------------------------------------------------------------------
_IDX = {}                       # idx path -> ((mtime_ns, size), uint8 array)
_IDX_BYTES = 64 << 20


def _index_layer(frame):
    """The frame's index layer as an (H, W) uint8 array, or None. Held for
    the next ask -- a hover asks on every mouse move, and a loop under a
    resting cursor comes round again -- bounded in bytes."""
    idx_p = layer_paths(frame)[1]
    try:
        st = os.stat(idx_p)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _IDX.pop(idx_p, None)
    if hit is None or hit[0] != key:
        import numpy as np
        from PIL import Image
        try:
            with Image.open(idx_p) as im:
                hit = (key, np.asarray(im.convert("L")))
        except (OSError, ValueError):
            return None
    _IDX[idx_p] = hit                        # newest last
    total = sum(v[1].nbytes for v in _IDX.values())
    while total > _IDX_BYTES and len(_IDX) > 1:
        old = _IDX.pop(next(iter(_IDX)))
        total -= old[1].nbytes
    return hit[1]


def value_at(frame, fx, fy, floor=None):
    """The gate value under frame point (fx, fy) -- 0..1 across the frame
    -- as (value, over), or None where nothing is drawn: no echo, off the
    frame, a frame with no index layer, or a gate the reader's `floor` took
    off the picture. `over` is True past the top of the scale, where the
    value is the scale's top edge."""
    if not (0.0 <= fx < 1.0 and 0.0 <= fy < 1.0):
        return None
    table = frame_table(frame)
    if table is None:
        return None
    idx = _index_layer(frame)
    if idx is None:
        return None
    h, w = idx.shape[:2]
    g = int(idx[min(h - 1, int(fy * h)), min(w - 1, int(fx * w))])
    if g == 0:
        return None
    if floor is not None and floor_lut(table, floor)[g]:
        return None
    lo, step = float(table["lo"]), float(table["step"])
    if g == 255:
        return lo + 253.0 * step, True
    return lo + (g - 0.5) * step, False


def value_text(frame, value, over=False, unit=None):
    """The marker's tag for `value` on `frame`'s scale: as many decimals as
    one index step can tell apart, and `unit` (by default the one the
    table names, if it does)."""
    table = frame_table(frame) or {}
    step = float(table.get("step") or 1.0)
    places = 0 if step >= 0.9 else 1 if step >= 0.09 else \
        2 if step >= 0.009 else 3
    num = f"{value:.{places}f}"
    if num.startswith("-") and float(num) == 0.0:
        num = num[1:]
    if unit is None:
        unit = table.get("unit") or ""
    text = f"≥{num}" if over else num
    return f"{text} {unit}".strip()


def floored_frames(paths, floor, tmpdir):
    """Save's copy of a loop with the floor applied: PNGs in `tmpdir` in the
    same order (a frame with no layers goes as it is)."""
    if floor is None:
        return list(paths)
    from PIL import Image
    out = []
    for k, p in enumerate(paths):
        arr = apply_floor(p, floor)
        if arr is None:
            out.append(p)
            continue
        q = os.path.join(tmpdir, f"{k:04d}_{os.path.basename(p)}")
        Image.fromarray(arr).save(q)
        out.append(q)
    return out

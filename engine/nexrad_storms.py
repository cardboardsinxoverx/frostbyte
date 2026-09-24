#!/usr/bin/env python3
"""nexrad_storms.py -- the storm attributes a WSR-88D (or a TDWR) sends
beside its scans, for the NEXRAD pane: storm tracks, mesocyclones, TVSs and
hail, one table row per cell, and when each cell reaches the towns in its
path.

What the Unidata Level III feed carries (checked on the unidata-nexrad-level3
bucket, the same LDM feed THREDDS serves, 2026-09-24):

    NST  storm tracking information (58)      live -- every volume, every site
    NMD  mesocyclone detection, MDA (141)     live -- every volume, every site
    NHI  hail index (59)                      retired: last files 2022-05
    NTV  tornado vortex signature (61)        retired: last files 2022-05
    NSS  storm structure (62)                 retired: last files 2022-05
    DMD  digital mesocyclone detection        never on the feed

So the live picture is NST and NMD. NST carries each cell's track (past and
forecast positions), its motion and, in its graphic block, its highest dBZ
and the height of it. NMD carries each circulation's strength rank and --
the TDA still runs at the radar -- whether a TVS goes with it, so the TVS
column stays honest without NTV. NHI and NTV are still decoded when a feed
has them (an archive case, or if NOAAPort brings them back); the lane asks
for them one day back and never waits on them. The cell's top comes from
the same volume's Enhanced Echo Tops (EET), the highest top within a few km
of the cell's centroid.

    decode(path)        one NST / NMD / NHI / NTV file -> plain dict
    volume(parts, ...)  one volume's products -> the cells, mesos and TVSs
    arrivals(...)       a cell's NST motion -> ETAs to the places ahead of it
    frame_geo(...)      where the radar and a kilometre are on a panel frame

Panel mode (the GUI's storms lane), the storm twin of radar_nexrad --panel:

    python engine/nexrad_storms.py KTLX --panel --frames 24
        STORMS_VOLUME <valid-iso> <abs path of the volume's json>
        STORMS_NOTE <text> / STORMS_ERROR <text>
        STORMS_DONE <count>

Qt-free, and light at import (numpy only): the pane reads the volumes and
works out arrivals itself. MetPy and the render stack load only in the lane.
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
import argparse
import contextlib
import json
import logging
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import numpy as np

log = logging.getLogger("nexrad_storms")

VERSION = 1                     # the volume json's shape; a new one re-decodes

LIVE_CODES = ("NST", "NMD")
RETIRED_CODES = ("NHI", "NTV")
TOP_CODE = "EET"
STORM_CODES = LIVE_CODES + RETIRED_CODES

# NIDS product id -> code.
_PROD_CODES = {58: "NST", 141: "NMD", 59: "NHI", 61: "NTV"}

KT_TO_KMMIN = 1.852 / 60.0      # knots -> km per minute
NM_KM = 1.852
EARTH_KM = 6371.0

# A cell "reaches" a place whose line it passes within this many km of: a
# storm core is 10-20 km across, and NST's own forecast error is a few km.
CORRIDOR_KM = 8.0
# NST forecasts out to an hour; extrapolating a cell past that is a guess.
HORIZON_MIN = 60.0
# How far from its centroid a cell's echo top is looked for.
TOP_RADIUS_KM = 5.0


# --------------------------------------------------------------------------
# Geometry: the radar's own azimuthal equidistant plane, x east / y north in
# km -- the plane NIDS symbology is drawn in and the panel frames are drawn in.
# --------------------------------------------------------------------------
def xy_to_latlon(lat0, lon0, x, y):
    """km east/north of the radar -> (lat, lon). Spherical; at 460 km the
    error against the WGS84 answer is well under a gate."""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    rho = np.hypot(x, y)
    c = rho / EARTH_KM
    p0, l0 = math.radians(lat0), math.radians(lon0)
    with np.errstate(invalid="ignore", divide="ignore"):
        lat = np.arcsin(np.cos(c) * math.sin(p0)
                        + np.where(rho > 0, y * np.sin(c) / rho, 0.0)
                        * math.cos(p0))
        lon = l0 + np.arctan2(x * np.sin(c),
                              rho * math.cos(p0) * np.cos(c)
                              - y * math.sin(p0) * np.sin(c))
    return np.degrees(lat), (np.degrees(lon) + 540.0) % 360.0 - 180.0


def latlon_to_xy(lat0, lon0, lat, lon):
    """(lat, lon) -> km east/north of the radar (the inverse of the above)."""
    p0, l0 = math.radians(lat0), math.radians(lon0)
    p = np.radians(np.asarray(lat, float))
    dl = np.radians(np.asarray(lon, float)) - l0
    cosc = np.clip(math.sin(p0) * np.sin(p)
                   + math.cos(p0) * np.cos(p) * np.cos(dl), -1.0, 1.0)
    c = np.arccos(cosc)
    with np.errstate(invalid="ignore", divide="ignore"):
        k = np.where(c > 1e-12, c / np.sin(c), 1.0)
    x = EARTH_KM * k * np.cos(p) * np.sin(dl)
    y = EARTH_KM * k * (math.cos(p0) * np.sin(p)
                        - math.sin(p0) * np.cos(p) * np.cos(dl))
    return x, y


# --------------------------------------------------------------------------
# Decode: MetPy's Level3File hands back the symbology packets as dicts, in
# the order the RPG wrote them -- a cell's position, then its ID, then its
# past track, then its forecast track -- and the tabular block as text.
# --------------------------------------------------------------------------
def _packets(f):
    for page in (getattr(f, "sym_block", None) or []):
        for pk in page:
            if isinstance(pk, dict):
                yield pk


def _pt(v):
    return [round(float(v[0]), 2), round(float(v[1]), 2)]


def _track_kind(pk):
    """'past' or 'fcst' for a track packet, from what its markers say."""
    marks = pk.get("markers")
    if isinstance(marks, dict):
        marks = [marks]
    for m in marks or ():
        for k in (m or {}):
            if "past" in k:
                return "past"
            if "forecast" in k:
                return "fcst"
    return None


def _tab_lines(f):
    for page in (getattr(f, "tab_pages", None) or []):
        text = page if isinstance(page, str) else "\n".join(page)
        yield from text.splitlines()


def _graph_texts(f):
    """The graphic alphanumeric block, page by page: [[text, ...], ...]."""
    out = []
    for page in (getattr(f, "graph_pages", None) or []):
        out.append([it["text"] for it in page
                    if isinstance(it, dict) and "text" in it])
    return out


_NST_ROW = re.compile(
    r"^\s*([A-Z]\d)\s+(\d+)/\s*(\d+)\s+(?:(NEW)|(\d+)/\s*(\d+))"
    r"(?:.*?(\d+\.\d)/\s*(\d+\.\d))?\s*$")


def parse_nst(f):
    """Storm tracking (58): [{id, x, y, past, fcst, dir_from, spd_kt, new,
    err_nm, dbz, dbz_hgt_kft}]. Positions in km from the radar; `past` and
    `fcst` are the track points after the current one (NST's 15-minute
    forecast steps); `dir_from` is the direction the cell moves FROM, as the
    product states it."""
    cells = {}
    cur = None
    for pk in _packets(f):
        if pk.get("type") == "Storm ID":
            cid = str(pk.get("id") or "").strip()
            if not cid:
                cur = None
                continue
            cur = cells.setdefault(cid, {
                "id": cid, "x": round(float(pk["x"]), 2),
                "y": round(float(pk["y"]), 2), "past": [], "fcst": []})
        elif cur is not None and "track" in pk:
            kind = _track_kind(pk)
            if kind:
                cur[kind] = [_pt(p) for p in list(pk["track"])[1:]]
    for line in _tab_lines(f):
        m = _NST_ROW.match(line)
        if not m or m.group(1) not in cells:
            continue
        c = cells[m.group(1)]
        c["new"] = bool(m.group(4))
        if not c["new"]:
            c["dir_from"] = float(m.group(5))
            c["spd_kt"] = float(m.group(6))
        if m.group(7):
            c["err_nm"] = float(m.group(7))
    for texts in _graph_texts(f):
        ids = []
        for t in texts:
            s = t.strip()
            if s.startswith("STORM ID"):
                ids = s[len("STORM ID"):].split()
            elif s.startswith("DBZM HGT") and ids:
                pairs = re.findall(r"(\d+)\s+(\d+\.\d)", s[len("DBZM HGT"):])
                for cid, (dbz, hgt) in zip(ids, pairs):
                    if cid in cells:
                        cells[cid]["dbz"] = int(dbz)
                        cells[cid]["dbz_hgt_kft"] = float(hgt)
    return list(cells.values())


# MetPy's names for the point features a mesocyclone product draws.
_MESO_TYPES = ("MDA", "MDA (Elev.)", "MDA (Weak)", "Mesocyclone",
               "Mesocyclone (ext.)")


def _mda_row(line):
    """One NMD table row -> dict, or None. Columns: CIRC ID, AZRAN, SR (an
    L suffix is a low-level circulation), STM ID, low-level RV/DV, base,
    depth, storm-relative depth %, max RV height and speed, TVS (Y/N),
    motion (may be blank), MSI."""
    s = re.sub(r"([<>/])\s+", r"\1", line)
    t = s.split()
    if len(t) < 6 or not t[0].isdigit() or "/" not in t[1]:
        return None
    m = re.fullmatch(r"(\d+)(L?)", t[2])
    if not m:
        return None
    row = {"id": t[0], "rank": int(m.group(1)), "low": bool(m.group(2))}
    rest = t[3:]
    if rest and re.fullmatch(r"[A-Z]\d", rest[0]):
        row["storm_id"] = rest[0]
        rest = rest[1:]
    for i, tok in enumerate(rest):
        if tok in ("Y", "N"):
            row["tvs"] = tok == "Y"
            nxt = rest[i + 1] if i + 1 < len(rest) else ""
            mm = re.fullmatch(r"(\d+)/(\d+)", nxt)
            if mm:
                row["dir_from"] = float(mm.group(1))
                row["spd_kt"] = float(mm.group(2))
            break
    if rest and rest[-1].isdigit():
        row["msi"] = int(rest[-1])
    return row


def parse_nmd(f):
    """Mesocyclone detection (141): [{id, x, y, radius_km, rank, low,
    elevated, weak, storm_id, tvs, msi, past, fcst}]."""
    mesos = []
    cur = None
    for pk in _packets(f):
        typ = pk.get("type")
        if typ in _MESO_TYPES and "x" in pk:
            cur = {"id": "", "x": round(float(pk["x"]), 2),
                   "y": round(float(pk["y"]), 2),
                   "radius_km": round(float(pk.get("radius") or 0.0), 2),
                   "elevated": "Elev" in typ, "weak": "Weak" in typ,
                   "past": [], "fcst": []}
            mesos.append(cur)
        elif cur is not None and "text" in pk and not cur["id"]:
            cur["id"] = str(pk["text"]).strip()
        elif cur is not None and "track" in pk:
            kind = _track_kind(pk)
            if kind:
                cur[kind] = [_pt(p) for p in list(pk["track"])[1:]]
    rows = {}
    for line in _tab_lines(f):
        row = _mda_row(line)
        if row is not None:
            rows.setdefault(row["id"], row)
    for m in mesos:
        row = rows.get(m["id"])
        if row:
            m.update({k: v for k, v in row.items() if k != "id"})
    return mesos


_NHI_ROW = re.compile(r"^\s*([A-Z]\d)\s+(\d+|UNKNOWN)\s+(\d+|UNKNOWN)\s+"
                      r"(<?\d+\.\d+|UNKNOWN)\s*$")


def parse_nhi(f):
    """Hail index (59): {storm id: {posh, poh, hail_in, hail_text, x, y}}.
    POSH is the probability of SEVERE hail, POH of any hail, in percent;
    None where the product says UNKNOWN (a cell out past the range the
    freezing-level heights are good for)."""
    out = {}
    pos = None
    for pk in _packets(f):
        if pk.get("type") == "HDA":
            pos = (round(float(pk["x"]), 2), round(float(pk["y"]), 2))
        elif pk.get("type") == "Storm ID" and pos is not None:
            out.setdefault(str(pk.get("id")).strip(),
                           {"x": pos[0], "y": pos[1]})
            pos = None
    for line in _tab_lines(f):
        m = _NHI_ROW.match(line)
        if not m:
            continue
        d = out.setdefault(m.group(1), {})

        def _num(s):
            return None if s == "UNKNOWN" else float(s.lstrip("<"))
        posh, poh = _num(m.group(2)), _num(m.group(3))
        d["posh"] = None if posh is None else int(posh)
        d["poh"] = None if poh is None else int(poh)
        d["hail_in"] = _num(m.group(4))
        d["hail_text"] = "" if m.group(4) == "UNKNOWN" else m.group(4)
    return out


def parse_ntv(f):
    """Tornado vortex signature (61): [{x, y, etvs, storm_id}]. An ETVS is
    the elevated kind -- a circulation whose base is above the lowest
    tilts."""
    out = []
    cur = None
    for pk in _packets(f):
        typ = str(pk.get("type") or "")
        if "TVS" in typ and "x" in pk:
            cur = {"x": round(float(pk["x"]), 2),
                   "y": round(float(pk["y"]), 2),
                   "etvs": typ.startswith("ETVS"), "storm_id": ""}
            out.append(cur)
        elif typ == "Storm ID" and cur is not None and not cur["storm_id"]:
            cur["storm_id"] = str(pk.get("id") or "").strip()
            cur = None
    return out


_PARSERS = {"NST": parse_nst, "NMD": parse_nmd, "NHI": parse_nhi,
            "NTV": parse_ntv}


def decode(path):
    """One storm-attribute file -> {code, valid, lat, lon, items}."""
    from metpy.io import Level3File
    f = Level3File(path)
    code = _PROD_CODES.get(getattr(f.prod_desc, "prod_code", None))
    if code is None:
        raise ValueError(f"{os.path.basename(path)} is not a storm-attribute "
                         f"product (id {f.prod_desc.prod_code})")
    valid = f.metadata.get("vol_time") or f.metadata.get("prod_time")
    if valid is not None and valid.tzinfo is None:
        valid = valid.replace(tzinfo=timezone.utc)
    return {"code": code, "valid": valid, "lat": getattr(f, "lat", None),
            "lon": getattr(f, "lon", None), "items": _PARSERS[code](f)}


# --------------------------------------------------------------------------
# One volume: the products merged onto the cells.
# --------------------------------------------------------------------------
def sample_max(decoded, x, y, r_km=TOP_RADIUS_KM):
    """The highest value of a radial product (radar_nexrad.read_level3's
    dict) within r_km of (x, y) km, or None where it has nothing there."""
    if not decoded or decoded.get("kind") != "radial":
        return None
    az_e = np.asarray(decoded["az"], float)
    rng_e = np.asarray(decoded["rng"], float)
    data = decoded["data"]
    az_c = (az_e[:-1] + np.diff(az_e) / 2.0) % 360.0
    rng_c = rng_e[:-1] + np.diff(rng_e) / 2.0
    r0 = math.hypot(x, y)
    a0 = math.degrees(math.atan2(x, y)) % 360.0
    rows = np.abs((az_c - a0 + 180.0) % 360.0 - 180.0) <= math.degrees(
        math.atan2(r_km, max(r0, r_km)))
    cols = np.abs(rng_c - r0) <= r_km
    if not rows.any() or not cols.any():
        return None
    block = np.ma.masked_invalid(np.ma.asarray(data)[np.ix_(rows, cols)])
    if block.count() == 0:
        return None
    return float(block.max())


def volume(parts, lat, lon, icao="", eet=None):
    """Merge one volume's decoded products (`parts`: code -> decode()) onto
    its cells. `eet` is the same volume's EET as radar_nexrad.read_level3
    decoded it, for the cells' tops. Returns the json body the pane reads."""
    nst = parts.get("NST")
    nmd = parts.get("NMD")
    nhi = parts.get("NHI")
    ntv = parts.get("NTV")
    valid = next((p["valid"] for p in (nst, nmd, nhi, ntv)
                  if p and p.get("valid")), None)
    cells = [dict(c) for c in (nst["items"] if nst else ())]
    by_id = {c["id"]: c for c in cells}
    hail = nhi["items"] if nhi else {}
    for cid, h in hail.items():
        if cid not in by_id and "x" in h:
            # No NST for this volume (an archive gap): the hail row still
            # names a cell and where it is.
            c = {"id": cid, "x": h["x"], "y": h["y"], "past": [], "fcst": []}
            cells.append(c)
            by_id[cid] = c
    mesos = [dict(m) for m in (nmd["items"] if nmd else ())]
    tvs = [dict(t) for t in (ntv["items"] if ntv else ())]
    for c in cells:
        h = hail.get(c["id"]) or {}
        for k in ("posh", "poh", "hail_in", "hail_text"):
            if k in h:
                c[k] = h[k]
        mine = [m for m in mesos if m.get("storm_id") == c["id"]]
        if mine:
            top = max(mine, key=lambda m: (m.get("rank") or 0,
                                           m.get("low", False)))
            c["meso_rank"] = top.get("rank")
            c["meso_low"] = bool(top.get("low"))
            c["meso_id"] = top.get("id")
        c["tvs"] = (any(t.get("storm_id") == c["id"] for t in tvs)
                    or any(m.get("tvs") for m in mine))
        top_kft = sample_max(eet, c["x"], c["y"]) if eet else None
        if top_kft is not None:
            c["top_kft"] = round(top_kft, 1)
        if lat is not None and lon is not None:
            la, lo = xy_to_latlon(lat, lon, c["x"], c["y"])
            c["lat"], c["lon"] = round(float(la), 4), round(float(lo), 4)
    have = [k for k in STORM_CODES if parts.get(k)] + (
        [TOP_CODE] if eet else [])
    return {"v": VERSION, "icao": icao,
            "valid": valid.isoformat() if valid else None,
            "lat": lat, "lon": lon, "cells": cells, "mesos": mesos,
            "tvs": tvs, "have": have}


def motion(cell):
    """(toward-bearing deg, km per minute) from a cell's NST motion, or None
    for a NEW cell (no track yet) or one that is not moving."""
    d, s = cell.get("dir_from"), cell.get("spd_kt")
    if d is None or not s:
        return None
    return (float(d) + 180.0) % 360.0, float(s) * KT_TO_KMMIN


def motion_text(cell):
    """'252° 23 kt' (the direction it comes FROM, as NST and the NWS say
    it), 'new' for a cell with no track yet, '' when the product was
    silent."""
    if cell.get("new"):
        return "new"
    d, s = cell.get("dir_from"), cell.get("spd_kt")
    if d is None or s is None:
        return ""
    return f"{int(round(d)) % 360:03d}° {int(round(s))} kt"


# The cell table's columns, the pane's and the terminal's.
TABLE_COLUMNS = ("Cell", "dBZ max", "Hgt kft", "Top kft", "POSH %", "POH %",
                 "Hail in", "Meso", "TVS", "Motion", "Az/Ran")


def cell_row(c):
    """One cell as [(text, sort key)] in TABLE_COLUMNS order. The key is a
    number (None where the product said nothing, which sorts last), so the
    table sorts 64 above 9 rather than as text."""
    def num(v, fmt="{:g}"):
        return (fmt.format(v), float(v)) if v is not None else ("—", None)
    meso = c.get("meso_rank")
    meso_t = (f"{meso}{'L' if c.get('meso_low') else ''}"
              if meso is not None else "—")
    az = math.degrees(math.atan2(c["x"], c["y"])) % 360.0
    ran = math.hypot(c["x"], c["y"]) / NM_KM
    mv = motion_text(c)
    return [(c["id"], c["id"]),
            num(c.get("dbz"), "{:d}"),
            num(c.get("dbz_hgt_kft"), "{:.1f}"),
            num(c.get("top_kft"), "{:.0f}"),
            num(c.get("posh"), "{:d}"),
            num(c.get("poh"), "{:d}"),
            ((c.get("hail_text") or "—"), c.get("hail_in")),
            (meso_t, float(meso) if meso is not None else None),
            ("TVS" if c.get("tvs") else "", 1.0 if c.get("tvs") else 0.0),
            (mv or "—", c.get("spd_kt")),
            (f"{az:03.0f}°/{ran:.0f} nm", ran)]


def table_rows(body):
    """The volume's cells as display rows, most threatening first: TVS,
    then mesocyclone rank, then severe-hail probability, then dBZ."""
    def threat(c):
        return (bool(c.get("tvs")), c.get("meso_rank") or 0,
                c.get("posh") or 0, c.get("dbz") or 0)
    cells = sorted(body.get("cells") or (), key=threat, reverse=True)
    return [[t for t, _k in cell_row(c)] for c in cells]


# --------------------------------------------------------------------------
# Arrivals
# --------------------------------------------------------------------------
def arrivals(cell, radar_lat, radar_lon, names, lats, lons, kinds=None,
             valid=None, horizon_min=HORIZON_MIN, corridor_km=CORRIDOR_KM,
             only_hits=True):
    """When `cell`, moving as NST says, reaches each place.

    Straight-line extrapolation of the cell's current motion from its
    current position -- what NST's own forecast positions are. A place is
    reached when the cell's path passes within `corridor_km` of it; the ETA
    is when the cell is abreast of it. Places already under the cell's
    corridor and just behind its centroid read 0 ("now").

    Returns [{name, kind, eta_min, miss_km, hit, at}] soonest first. With
    `only_hits` False every place ahead within the horizon comes back, hit
    or not (the saved places: "passes 14 km south of Home at 17:42Z" is an
    answer too); places behind the cell or past the horizon never do."""
    mv = motion(cell)
    if mv is None or radar_lat is None:
        return []
    bearing, kmmin = mv
    ux, uy = math.sin(math.radians(bearing)), math.cos(math.radians(bearing))
    px, py = latlon_to_xy(radar_lat, radar_lon, lats, lons)
    dx = np.asarray(px, float) - float(cell["x"])
    dy = np.asarray(py, float) - float(cell["y"])
    along = dx * ux + dy * uy
    cross = np.abs(dx * uy - dy * ux)
    reach = kmmin * horizon_min
    ahead = (along >= -corridor_km) & (along <= reach)
    hit = cross <= corridor_km
    if only_hits:
        keep = ahead & hit
    else:
        keep = ahead & ((along >= 0) | hit)
    out = []
    t0 = None
    if valid:
        try:
            t0 = (valid if isinstance(valid, datetime)
                  else datetime.fromisoformat(str(valid)))
        except ValueError:
            t0 = None
    for i in np.flatnonzero(keep):
        eta = max(0.0, float(along[i]) / kmmin)
        e = {"name": str(names[i]),
             "kind": (kinds[i] if kinds is not None else "town"),
             "eta_min": round(eta, 1), "miss_km": round(float(cross[i]), 1),
             "hit": bool(hit[i])}
        if t0 is not None:
            e["at"] = (t0 + timedelta(minutes=eta)).isoformat()
        out.append(e)
    out.sort(key=lambda e: (e["eta_min"], e["miss_km"]))
    return out


def town_arrivals(cell, radar_lat, radar_lon, towns, valid=None, limit=12,
                  min_pop=1000, **kw):
    """arrivals() over the gazetteer (nexrad_overlay.gazetteer(): names,
    lats, lons, pops), trimmed to the towns near the radar first -- the
    catalog is the world's."""
    if not towns or radar_lat is None:
        return []
    names, lats, lons, pops = towns
    lats = np.asarray(lats, float)
    lons = np.asarray(lons, float)
    near = ((np.abs(lats - radar_lat) < 6.0)
            & (np.abs(((lons - radar_lon) + 180.0) % 360.0 - 180.0) < 8.0)
            & (np.asarray(pops) >= min_pop))
    idx = np.flatnonzero(near)
    if not idx.size:
        return []
    got = arrivals(cell, radar_lat, radar_lon, np.asarray(names)[idx],
                   lats[idx], lons[idx], valid=valid, **kw)
    return got[:limit] if limit else got


def saved_places():
    """[(name, lat, lon)] of the reader's saved places: the Location Watch
    points (location_watch's watches.json) -- what FrostByte has for "my
    location". Empty when there are none or the store cannot be read."""
    try:
        import location_watch
        data = location_watch._load()
    except Exception:                                    # noqa: BLE001
        return []
    out = []
    for w in (data or {}).get("watches") or ():
        try:
            out.append((str(w.get("name") or "Saved"), float(w["lat"]),
                        float(w["lon"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def eta_text(e):
    """'in 12 min (17:42Z)', 'now', or for a near miss '… passes 9 km off'."""
    if e["eta_min"] <= 0.5:
        head = "now"
    else:
        head = f"in {int(round(e['eta_min']))} min"
    at = e.get("at")
    if at:
        with contextlib.suppress(ValueError, TypeError):
            head += f" ({datetime.fromisoformat(at).strftime('%H:%MZ')})"
    if not e["hit"]:
        head = f"passes {e['miss_km']:.0f} km off, closest {head}"
    return head


# --------------------------------------------------------------------------
# Where a volume lands on a panel frame
# --------------------------------------------------------------------------
_R_TAG = re.compile(r"_r(\d+)(?=_|\.png$)")
_A_TAG = re.compile(r"_a(\d+(?:p\d+)?)(?=_|\.png$)")


def frame_geo(frame_path, width_px):
    """(km_per_px, x0, y0) for a radar_nexrad panel frame `width_px` wide:
    frame pixel = (x0 + x_km / km_per_px, y0 - y_km / km_per_px). None for a
    frame whose window is not in its name (a panel run without --view-km,
    which the GUI never does).

    The frame's axes ARE the canvas (render_ppi's simple style): x runs
    +-view_km * aspect across the whole width, and the top edge is +view_km
    north of the radar whatever the data bar adds at the foot. Both are in
    the cache slot's name (_r, _a), so frames cached before storms existed
    place storms too."""
    name = os.path.basename(str(frame_path or ""))
    m = _R_TAG.search(name)
    if not m or not width_px:
        return None
    view_km = float(m.group(1))
    a = _A_TAG.search(name)
    aspect = float(a.group(1).replace("p", ".")) if a else 1.0
    kpp = 2.0 * view_km * aspect / float(width_px)
    return kpp, float(width_px) / 2.0, view_km / kpp


# --------------------------------------------------------------------------
# The lane
# --------------------------------------------------------------------------
def storms_dir(icao):
    import fb_paths
    d = os.path.join(fb_paths.CACHE_DIR, "nexrad_l3", "storms", icao.upper())
    os.makedirs(d, exist_ok=True)
    return d


def volume_path(icao, valid):
    stamp = valid.strftime("%Y%m%d_%H%M") if valid else "unknown"
    return os.path.join(storms_dir(icao),
                        f"{icao.lower()}_storms_{stamp}_v{VERSION}.json")


def read_volume(path):
    """A volume json, or None when it is missing, unreadable or of another
    shape."""
    try:
        with open(path, encoding="utf-8") as f:
            body = json.load(f)
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) and body.get("v") == VERSION \
        else None


def _say(tag, *parts):
    print(" ".join([tag, *map(str, parts)]), flush=True)


def _nearest(listing, valid, rn, slop_s=150):
    """The (fname, url) in `listing` whose time is nearest `valid`, within
    slop_s seconds -- the same volume's other product."""
    best, gap = None, None
    for fname, url in listing:
        v = rn._parse_valid(fname)
        if v is None or valid is None:
            continue
        g = abs((v - valid).total_seconds())
        if g <= slop_s and (gap is None or g < gap):
            best, gap = (fname, url), g
    return best


def panel(icao, n):
    """The last n volumes' storm attributes for the pane, newest first,
    each a json in the storms cache (see the module docstring's lines)."""
    import radar_nexrad as rn
    from nexrad_sites import SITES
    icao = icao.upper()
    try:
        nst = rn.recent_nexrad_files(icao, "NST", n)
    except rn.FeedUnreachable as e:
        _say("STORMS_ERROR", str(e))
        _say("STORMS_DONE", 0)
        return 0
    if not nst:
        _say("STORMS_ERROR", f"no storm-tracking (NST) files for {icao} in "
             "four days -- the radar may be down")
        _say("STORMS_DONE", 0)
        return 0
    lists = {}
    for code in ("NMD", TOP_CODE) + RETIRED_CODES:
        # The retired two are asked one day back: an empty day costs one
        # request, and a feed that brings them back is used the same volume.
        days = 1 if code in RETIRED_CODES else 2
        try:
            lists[code] = rn.recent_nexrad_files(icao, code, n + 4,
                                                 max_days=days)
        except Exception as e:                           # noqa: BLE001
            log.info("%s listing for %s: %s", code, icao, e)
            lists[code] = []
    slat, slon = (SITES[icao][2], SITES[icao][3]) if icao in SITES \
        else (None, None)
    served = []
    for fname, url in reversed(nst):
        valid = rn._parse_valid(fname)
        out = volume_path(icao, valid)
        if read_volume(out) is None:
            try:
                parts = {"NST": decode(rn.download_nids(url, fname, icao,
                                                        "NST"))}
                eet = None
                for code in ("NMD",) + RETIRED_CODES + (TOP_CODE,):
                    hit = _nearest(lists.get(code) or (), valid, rn)
                    if hit is None:
                        continue
                    try:
                        p = rn.download_nids(hit[1], hit[0], icao, code)
                        if code == TOP_CODE:
                            eet = rn.read_level3(p)
                        else:
                            parts[code] = decode(p)
                    except Exception as e:               # noqa: BLE001
                        log.warning("%s %s skipped: %s", icao, code, e)
                lat = parts["NST"].get("lat") or slat
                lon = parts["NST"].get("lon") or slon
                body = volume(parts, lat, lon, icao=icao, eet=eet)
                tmp = out + ".part"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(body, f)
                os.replace(tmp, out)
            except Exception as e:                       # noqa: BLE001
                log.warning("storm volume %s failed: %s", fname, e)
                continue
        _say("STORMS_VOLUME", valid.isoformat() if valid else "?",
             os.path.abspath(out))
        served.append(out)
    rn._prune_cache(storms_dir(icao), keep=300, suffix=".json",
                    protect=served)
    _say("STORMS_DONE", len(served))
    return len(served)


def main(argv=None):
    p = argparse.ArgumentParser(
        description="NEXRAD storm attributes (NST/NMD, NHI/NTV where the "
                    "feed has them) for the radar pane")
    p.add_argument("site", help="radar (KTLX, TLX, TATL)")
    p.add_argument("--panel", action="store_true",
                   help="the GUI lane: write each volume's json to the cache "
                        "and speak STORMS_VOLUME lines")
    p.add_argument("--frames", type=int, default=12,
                   help="how many volumes (default %(default)s)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from nexrad_sites import resolve
    icao = resolve(args.site)
    if icao is None:
        p.error(f"Unknown radar {args.site!r}")
    n = max(1, min(200, args.frames))
    if args.panel:
        panel(icao, n)
        return 0
    # Without --panel: the newest volume's cells, as a table in the terminal.
    import io
    with contextlib.redirect_stdout(io.StringIO()) as said:
        panel(icao, 1)
    body = None
    for line in said.getvalue().splitlines():
        if line.startswith("STORMS_VOLUME "):
            body = read_volume(line.split(" ", 2)[2])
        elif line.startswith("STORMS_ERROR "):
            print(line[len("STORMS_ERROR "):])
    if body is None:
        return 1
    print(f"{icao} storm cells, volume {body['valid']}  "
          f"(from {', '.join(body['have'])})")
    for row in table_rows(body):
        print("  ".join(f"{v:>8}" for v in row))
    return 0


if __name__ == "__main__":
    sys.exit(main())

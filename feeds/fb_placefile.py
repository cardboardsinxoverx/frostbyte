"""fb_placefile.py -- GRLevelX placefiles: read, fetch, place.

GR2Analyst's placefiles are how the storm-chasing world shares what it has:
Spotter Network's positions, IEM's storm attributes and warning tracks, every
chaser group's and TV station's own feed. They are plain text on a web
server, and any radar program that reads them gets all of it at once
(competitor-gap backlog item 4, 2026-09-24).

This module is the Qt-free half. The NEXRAD pane (gui/fb_placefile_paint.py
draws, frostbyte_gui.NexradSiteViewer schedules) calls:

    parse(text)            -> the file as plain data (dicts, lists, tuples)
    fetch(url, lat, lon)   -> its text, over HTTP with a conditional GET and
                              a copy on disk (a dead server leaves the last
                              good copy up, marked stale)
    icon_sheet(ref, base)  -> a local path to an IconFile's sheet, fetched
                              once and kept
    place(pf, geo, site)   -> the items a frame shows, in that frame's pixels

The format is GRLevelX's own Place File Specification (grlevelx.com/manuals/
gis/files_places.htm): Title, Refresh / RefreshSeconds, Threshold, Color,
Font, IconFile, Icon, Text, Place, Line / Polygon / Triangles ... End, and
Object ... End, inside which every coordinate is an x, y offset in PIXELS
from the object's point, positive right and up. Image blocks are skipped;
TimeRange (IEM's warning tracks use it) is kept, so a loop shows a track only
on the scans it belongs to.

Threshold is honored as a distance from the radar, in nautical miles: an
item farther than the threshold in force when it was written is not drawn.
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
import datetime as _dt
import functools
import hashlib
import json
import math
import os
import re
import time
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode

try:
    import fb_paths
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "placefiles")
except Exception:                                          # noqa: BLE001
    CACHE_DIR = os.path.join("cache", "placefiles")

HEADERS = {"User-Agent": "FrostByte-placefiles/1.0 (weather analysis)"}

# What GR sends with every request (?lat=&lon=&version=): servers such as
# IEM's l3attr.txt pick the radar's storms by it.
SPEC_VERSION = "1.2"

# A file that asks to be read every second is asked no more than this; one
# that names no interval is read again after the default (a conditional GET,
# so an unchanged file costs a 304).
MIN_REFRESH_S = 30.0
DEFAULT_REFRESH_S = 600.0
DEFAULT_THRESHOLD_NM = 999.0
MAX_BYTES = 8 * 1024 * 1024        # placefile or icon sheet
ICON_MAX_AGE_S = 7 * 86400.0       # sheets hardly ever change
MAX_ENTRIES = 24

# Public feeds offered in the manager. Each was fetched without a key on
# 2026-09-24 (HTTP 200, placefile text). IEM's page: "freely used for
# educational use"; on-air media use of non-government data needs the
# provider's permission.
SUGGESTED = (
    {"title": "Spotter Network positions",
     "url": "https://www.spotternetwork.org/feeds/gr.txt"},
    # IEM picks the radar by lat/lon against its own table and misses most
    # sites that way (KHTX's 34.931/-86.083 gives "None"); its documented
    # ?nexrad= does not miss.
    {"title": "IEM Level III storm attributes",
     "url": "https://mesonet.agron.iastate.edu/request/grx/l3attr.txt"
            "?nexrad={site}"},
    {"title": "IEM warning tracks (TIME...MOT...LOC, TOR+SVR)",
     "url": "https://mesonet.agron.iastate.edu/request/grx/time_mot_loc.txt?all"},
    {"title": "IEM SPC watches by county",
     "url": "https://mesonet.agron.iastate.edu/request/grx/watch_by_county.php"},
)

WHITE = (255, 255, 255, 255)
_NM_PER_RAD = 3440.065


# --------------------------------------------------------------------------
# Parse
# --------------------------------------------------------------------------
def _strip_comment(line):
    """`line` up to a ';' that is not inside double quotes."""
    q = False
    for i, ch in enumerate(line):
        if ch == '"':
            q = not q
        elif ch == ";" and not q:
            return line[:i]
    return line


def _fields(s):
    """Comma-separated fields, double quotes honored and taken off, the
    two-character escape \\n made a line break."""
    out, cur, q = [], [], False
    for ch in s:
        if ch == '"':
            q = not q
        elif ch == "," and not q:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur).strip())
    return [f.replace("\\n", "\n") for f in out]


def _num(s, default=None):
    try:
        v = float(s)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _rgba(vals, default=WHITE):
    """(r, g, b, a) from three or four 0..255 numbers, else `default`."""
    nums = [_num(v) for v in vals]
    if len(nums) < 3 or any(n is None for n in nums[:3]):
        return default
    a = nums[3] if len(nums) > 3 and nums[3] is not None else 255
    return tuple(int(max(0, min(255, round(n)))) for n in (*nums[:3], a))


def _iso(s):
    try:
        t = _dt.datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    return t.astimezone(_dt.timezone.utc)


def parse(text):
    """A placefile's text as plain data:

        {"title", "refresh_s" (None: not given), "icon_files" {n: {w, h,
         hx, hy, file}}, "fonts" {n: {px, flags, face}}, "items" [...],
         "skipped" (malformed lines passed over)}

    Every item carries "kind" (icon / text / place / line / polygon /
    triangles), "at" -- the Object's (lat, lon) it is offset from, or None
    for an item placed by its own coordinates -- "pts" (lat, lon pairs, or
    x, y pixel offsets, +y up, when "at" is set), "color" (r, g, b, a),
    "thr" (nm), "hover" (text or None) and "t" ((start, end) aware UTC
    datetimes, or None)."""
    pf = {"title": "", "refresh_s": None, "icon_files": {}, "fonts": {},
          "items": [], "skipped": 0}
    color, thr, trange = WHITE, DEFAULT_THRESHOLD_NM, None
    objs = []                      # stack of (lat, lon, dx, dy): Object nesting
    block = None                   # an open Line / Polygon / Triangles / Image
    items = pf["items"]

    def base(kind, **kw):
        it = {"kind": kind, "at": None, "pts": [], "color": color,
              "thr": thr, "hover": None, "t": trange}
        if objs:
            it["at"] = (objs[0][0], objs[0][1])
        it.update(kw)
        return it

    def point(a, b):
        """A coordinate as written: (lat, lon), or inside an Object an
        (x, y) pixel offset -- plus the offset of any inner Object."""
        if objs and len(objs) > 1:
            return (a + objs[-1][2], b + objs[-1][3])
        return (a, b)

    for raw in (text or "").splitlines():
        line = _strip_comment(raw).strip()
        if not line:
            continue
        key, sep, rest = line.partition(":")
        kw = key.strip().lower() if sep else ""
        rest = rest.strip()

        if block is not None:
            if kw == "end":
                _close_block(block, items)
                block = None
                continue
            if block["kind"] == "image":
                continue
            f = _fields(line)
            a, b = _num(f[0]) if f else None, _num(f[1]) if len(f) > 1 else None
            if a is None or b is None:
                pf["skipped"] += 1
                continue
            block["pts"].append(point(a, b))
            if block["kind"] in ("polygon", "triangles"):
                block["vcol"].append(_rgba(f[2:6], None) if len(f) >= 5 else None)
            continue

        if kw == "title":
            pf["title"] = rest.strip('"').strip()
        elif kw == "refresh":
            v = _num(rest.split(",")[0])
            if v is not None and v > 0:
                pf["refresh_s"] = v * 60.0
        elif kw == "refreshseconds":
            v = _num(rest.split(",")[0])
            if v is not None and v > 0:
                pf["refresh_s"] = v
        elif kw == "threshold":
            v = _num(rest.split(",")[0])
            thr = v if v is not None and v > 0 else DEFAULT_THRESHOLD_NM
        elif kw == "color":
            color = _rgba(re.split(r"[\s,]+", rest), color)
        elif kw == "timerange":
            parts = rest.split()
            t0 = _iso(parts[0]) if parts else None
            t1 = _iso(parts[1]) if len(parts) > 1 else None
            trange = (t0, t1) if t0 and t1 else None
        elif kw == "font":
            f = _fields(rest)
            n = _num(f[0]) if f else None
            if n is None or len(f) < 2:
                pf["skipped"] += 1
                continue
            pf["fonts"][int(n)] = {
                "px": _num(f[1], 11.0), "flags": int(_num(f[2], 0) or 0)
                if len(f) > 2 else 0,
                "face": f[3] if len(f) > 3 else "Courier New"}
        elif kw == "iconfile":
            f = _fields(rest)
            nums = [_num(v) for v in f[:5]]
            if len(f) < 6 or any(v is None for v in nums):
                pf["skipped"] += 1
                continue
            n, w, h, hx, hy = nums
            pf["icon_files"][int(n)] = {"w": int(w), "h": int(h),
                                        "hx": float(hx), "hy": float(hy),
                                        "file": f[5]}
        elif kw == "icon":
            f = _fields(rest)
            nums = [_num(v) for v in f[:5]]
            if len(f) < 5 or any(v is None for v in nums):
                pf["skipped"] += 1
                continue
            a, b, ang, fn, ix = nums
            items.append(base("icon", pts=[point(a, b)], angle=ang,
                              file=int(fn), index=int(ix),
                              hover=(f[5] or None) if len(f) > 5 else None))
        elif kw == "text":
            f = _fields(rest)
            a = _num(f[0]) if f else None
            b = _num(f[1]) if len(f) > 1 else None
            if a is None or b is None or len(f) < 4:
                pf["skipped"] += 1
                continue
            items.append(base("text", pts=[point(a, b)],
                              font=int(_num(f[2], 1) or 1), text=f[3],
                              hover=(f[4] or None) if len(f) > 4 else None))
        elif kw == "place":
            f = _fields(rest)
            a = _num(f[0]) if f else None
            b = _num(f[1]) if len(f) > 1 else None
            if a is None or b is None:
                pf["skipped"] += 1
                continue
            items.append(base("place", pts=[point(a, b)],
                              text=", ".join(f[2:]).strip()))
        elif kw == "object":
            f = _fields(rest)
            a = _num(f[0]) if f else None
            b = _num(f[1]) if len(f) > 1 else None
            if a is None or b is None:
                pf["skipped"] += 1
                a, b = float("nan"), float("nan")
            if objs:
                # An Object inside an Object: its "lat, lon" are offsets
                # from the outer one.
                top = objs[-1]
                objs.append((top[0], top[1], top[2] + a, top[3] + b))
            else:
                objs.append((a, b, 0.0, 0.0))
        elif kw == "end":
            if objs:
                objs.pop()
        elif kw == "line":
            f = _fields(rest)
            block = base("line", width=max(0.5, _num(f[0], 1.0) or 1.0),
                         hover=(f[2] or None) if len(f) > 2 else None)
        elif kw == "polygon":
            f = _fields(rest)
            block = base("polygon", vcol=[],
                         hover=(f[0] or None) if f and f[0] else None)
        elif kw == "triangles":
            block = base("triangles", vcol=[])
        elif kw == "image":
            block = {"kind": "image", "pts": []}
        # Anything else (GR additions this reader does not draw) is passed
        # over quietly, the way GR passes over what it does not know.
    if block is not None:
        _close_block(block, items)       # a file cut off mid-block
    # Items of an Object whose point did not parse are dropped here.
    pf["items"] = [it for it in items
                   if it["at"] is None or all(map(math.isfinite, it["at"]))]
    return pf


def _close_block(block, items):
    kind = block["kind"]
    pts = block["pts"]
    if kind == "image":
        return
    if kind == "line":
        if len(pts) >= 2:
            items.append(block)
        return
    vcol = block.pop("vcol", [])
    if kind == "triangles":
        tris, cols = [], []
        for k in range(0, len(pts) - 2, 3):
            tris.append(pts[k:k + 3])
            got = [c for c in vcol[k:k + 3] if c is not None]
            cols.append(tuple(int(round(sum(c[i] for c in got) / len(got)))
                              for i in range(4)) if got else block["color"])
        if tris:
            block["pts"] = [p for t in tris for p in t]
            block["colors"] = cols
            items.append(block)
        return
    # Polygon: a contour ends where it comes back to its first point; the
    # next point starts another. Filled odd-even (holes, lakes, rings).
    contours, cur = [], []
    for p in pts:
        cur.append(p)
        if len(cur) > 2 and p == cur[0]:
            contours.append(cur)
            cur = []
    if len(cur) >= 3:
        contours.append(cur)
    if not contours:
        return
    first = next((c for c in vcol if c is not None), None)
    if first is not None:
        block["color"] = first
    block["contours"] = [len(c) for c in contours]
    block["pts"] = [p for c in contours for p in c]
    items.append(block)


def refresh_s(pf):
    """How often to read the file again, seconds."""
    v = (pf or {}).get("refresh_s")
    if not v:
        return DEFAULT_REFRESH_S
    return max(MIN_REFRESH_S, float(v))


# --------------------------------------------------------------------------
# Fetch
# --------------------------------------------------------------------------
def is_local(url):
    s = str(url or "").strip()
    return s.startswith("file://") or (bool(s) and "://" not in s)


def _local_path(url):
    s = str(url).strip()
    if s.startswith("file://"):
        s = urlsplit(s).path
    return os.path.expanduser(s)


def site_icao(lat, lon, within_km=5.0):
    """The NEXRAD site at (lat, lon) -- "KHTX" -- or None."""
    try:
        import nexrad_sites
        lat, lon = float(lat), float(lon)
    except Exception:                                        # noqa: BLE001
        return None
    best, bd = None, None
    for icao, (_n, _st, la, lo) in nexrad_sites.SITES.items():
        d = float(distance_nm(lat, lon, la, lo)) * 1.852
        if bd is None or d < bd:
            best, bd = icao, d
    return best if bd is not None and bd <= within_km else None


def request_url(url, lat=None, lon=None):
    """`url` with GR's ?lat=&lon=&version= added (keys it already has are
    left alone). The radar site's point, rounded, so one site's requests
    share a cache copy. FrostByte's own placeholders are filled from the
    site there: {site} its three letters (HTX), {radar} all four (KHTX)."""
    url = str(url).strip()
    if "{site}" in url or "{radar}" in url:
        icao = site_icao(lat, lon) if lat is not None and lon is not None \
            else None
        url = (url.replace("{site}", icao[1:] if icao else "")
               .replace("{radar}", icao or ""))
    parts = urlsplit(url)
    q = parse_qsl(parts.query, keep_blank_values=True)
    have = {k.lower() for k, _v in q}
    extra = []
    if lat is not None and lon is not None:
        if "lat" not in have:
            extra.append(("lat", f"{float(lat):.3f}"))
        if "lon" not in have:
            extra.append(("lon", f"{float(lon):.3f}"))
    if "version" not in have:
        extra.append(("version", SPEC_VERSION))
    # Keep the query exactly as written (IEM's "?all" has no '=') and add
    # ours after it.
    query = parts.query
    if extra:
        query = (query + "&" if query else "") + urlencode(extra)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query,
                       parts.fragment))


def _key(s):
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:20]


def _read_meta(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def fetch(url, lat=None, lon=None, timeout=20.0, cache_dir=None,
          session=None):
    """The placefile's text and how it came: (text or None, info) with info
    {"url" (as requested), "stale" (the disk copy, the server failed),
    "not_modified", "error"}. Blocking: call off the GUI thread."""
    info = {"url": url, "stale": False, "not_modified": False, "error": None}
    if is_local(url):
        try:
            with open(_local_path(url), "rb") as f:
                return f.read(MAX_BYTES).decode("utf-8", "replace"), info
        except OSError as e:
            info["error"] = f"{type(e).__name__}: {e}"
            return None, info
    import requests
    cache_dir = cache_dir or CACHE_DIR
    req = request_url(url, lat, lon)
    info["url"] = req
    k = _key(req)
    body_p = os.path.join(cache_dir, k + ".txt")
    meta_p = os.path.join(cache_dir, k + ".json")
    meta = _read_meta(meta_p) if os.path.isfile(body_p) else {}
    hdr = dict(HEADERS)
    if meta.get("etag"):
        hdr["If-None-Match"] = meta["etag"]
    if meta.get("modified"):
        hdr["If-Modified-Since"] = meta["modified"]

    def cached():
        try:
            with open(body_p, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None

    try:
        get = (session or requests).get
        r = get(req, headers=hdr, timeout=timeout, stream=True)
        if r.status_code == 304:
            info["not_modified"] = True
            text = cached()
            if text is not None:
                return text, info
            r = get(req, headers=HEADERS, timeout=timeout, stream=True)
        r.raise_for_status()
        raw = r.raw.read(MAX_BYTES + 1, decode_content=True)
        if len(raw) > MAX_BYTES:
            raise ValueError("placefile is over 8 MB")
        text = raw.decode(r.encoding or "utf-8", "replace")
    except Exception as e:                                   # noqa: BLE001
        info["error"] = f"{type(e).__name__}: {e}"
        text = cached()
        info["stale"] = text is not None
        return text, info
    try:
        os.makedirs(cache_dir, exist_ok=True)
        tmp = body_p + ".part"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, body_p)
        with open(meta_p, "w", encoding="utf-8") as f:
            json.dump({"url": req, "etag": r.headers.get("ETag"),
                       "modified": r.headers.get("Last-Modified"),
                       "at": time.time()}, f)
    except OSError:
        pass                        # a cache that cannot be written is not fatal
    return text, info


def icon_sheet(ref, base_url=None, cache_dir=None, timeout=20.0,
               max_age_s=ICON_MAX_AGE_S, session=None):
    """A local path to an IconFile's sheet, or None. `ref` may be a URL, a
    path relative to the placefile's own URL, or a local file. Fetched once
    and kept on disk; read again after `max_age_s`, and a failed read keeps
    the old copy."""
    ref = str(ref or "").strip()
    if not ref:
        return None
    if base_url and not is_local(base_url) and "://" not in ref:
        ref = urljoin(base_url, ref)
    elif base_url and is_local(base_url) and "://" not in ref \
            and not os.path.isabs(ref):
        ref = os.path.join(os.path.dirname(_local_path(base_url)), ref)
    if is_local(ref):
        p = _local_path(ref)
        return p if os.path.isfile(p) else None
    cache_dir = os.path.join(cache_dir or CACHE_DIR, "icons")
    ext = os.path.splitext(urlsplit(ref).path)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff"):
        ext = ".png"
    path = os.path.join(cache_dir, _key(ref) + ext)
    try:
        fresh = time.time() - os.path.getmtime(path) < max_age_s
    except OSError:
        fresh = False
    if fresh:
        return path
    try:
        import requests
        r = (session or requests).get(ref, headers=HEADERS, timeout=timeout,
                                      stream=True)
        r.raise_for_status()
        raw = r.raw.read(MAX_BYTES + 1, decode_content=True)
        if len(raw) > MAX_BYTES or not raw:
            raise ValueError("icon sheet empty or over 8 MB")
        os.makedirs(cache_dir, exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, path)
    except Exception:                                        # noqa: BLE001
        pass
    return path if os.path.isfile(path) else None


# --------------------------------------------------------------------------
# The manager's list (settings.json "radar_placefiles")
# --------------------------------------------------------------------------
def clean_entries(raw):
    """The saved list, made sane: [{"url", "title", "on"}], one per URL, in
    order, at most MAX_ENTRIES."""
    out, seen = [], set()
    for e in raw if isinstance(raw, list) else []:
        if isinstance(e, str):
            e = {"url": e}
        if not isinstance(e, dict):
            continue
        url = str(e.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "title": str(e.get("title") or "").strip(),
                    "on": bool(e.get("on", True))})
        if len(out) >= MAX_ENTRIES:
            break
    return out


def valid_url(url):
    """Why `url` cannot be a placefile ("" when it can)."""
    s = str(url or "").strip()
    if not s:
        return "Enter a placefile URL."
    if is_local(s):
        return "" if os.path.isfile(_local_path(s)) else "No such file."
    parts = urlsplit(s)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return "A placefile URL starts with http:// or https://."
    return ""


def add_entry(entries, url, title=""):
    """`entries` with `url` added (switched on), or unchanged when it is
    already there -- a copy either way."""
    out = clean_entries(entries)
    url = str(url or "").strip()
    if url and all(e["url"] != url for e in out) and len(out) < MAX_ENTRIES:
        out.append({"url": url, "title": str(title or "").strip(), "on": True})
    return out


def label(entry, pf=None):
    """What the manager and the pane call a placefile: its own Title, the
    name it was added under, or its host and file."""
    t = (pf or {}).get("title") or (entry or {}).get("title")
    if t:
        return t
    u = urlsplit(str((entry or {}).get("url") or ""))
    return (u.netloc + u.path) or str((entry or {}).get("url") or "")


# --------------------------------------------------------------------------
# Place
# --------------------------------------------------------------------------
def distance_nm(lat0, lon0, lat, lon):
    """Great-circle distance, nm (numpy arrays welcome)."""
    import numpy as np
    p0, p1 = np.radians(lat0), np.radians(np.asarray(lat, float))
    dl = np.radians(np.asarray(lon, float) - lon0)
    h = (np.sin((p1 - p0) / 2) ** 2
         + np.cos(p0) * np.cos(p1) * np.sin(dl / 2) ** 2)
    return 2 * _NM_PER_RAD * np.arcsin(np.sqrt(np.clip(h, 0.0, 1.0)))


def _ground(it):
    """The (lat, lon) pairs an item stands on: its Object's point, or its
    own coordinates."""
    return [it["at"]] if it["at"] is not None else it["pts"]


def visible_items(pf, site, box=None, when=None):
    """The items a frame of the radar at `site` (lat, lon) shows: within
    their Threshold of the radar (nm), touching `box` (lon0, lon1, lat0,
    lat1) when given, and -- for an item with a TimeRange -- in range at
    `when`."""
    import numpy as np
    items = (pf or {}).get("items") or []
    if not items:
        return []
    owner, lats, lons = [], [], []
    for i, it in enumerate(items):
        for la, lo in _ground(it):
            owner.append(i)
            lats.append(la)
            lons.append(lo)
    owner = np.asarray(owner)
    lats = np.asarray(lats, float)
    lons = np.asarray(lons, float)
    thr = np.asarray([items[i]["thr"] for i in owner], float)
    ok = np.isfinite(lats) & np.isfinite(lons)
    if site is not None:
        ok &= distance_nm(float(site[0]), float(site[1]), lats, lons) <= thr
    if box is not None:
        lo0, lo1, la0, la1 = box
        ok &= (lons >= lo0) & (lons <= lo1) & (lats >= la0) & (lats <= la1)
    keep = sorted(set(owner[ok].tolist()))
    out = []
    for i in keep:
        it = items[i]
        t = it.get("t")
        if when is not None and t is not None and not (t[0] <= when <= t[1]):
            continue
        out.append(it)
    return out


@functools.lru_cache(maxsize=16)
def _transformer(proj4):
    from pyproj import CRS, Transformer
    return Transformer.from_crs("EPSG:4326", CRS.from_proj4(proj4),
                                always_xy=True)


def place(pf, geo, when=None, pad_deg=1.5):
    """The items one NEXRAD frame shows, in that frame's pixels:
    [{"kind", "xy" (N x 2 frame px), "off" (N x 2 GR pixels, +y down,
    added after the view's transform so offsets hold under zoom), "color",
    "hover", ...kind's own fields}], or [] (no geo, nothing in range).

    `geo` is the frame's radar_nexrad._frame_geo: proj4, the meters ->
    frame px affine "a", the site, and the degree extent "ll"."""
    import numpy as np
    if not pf or not geo or not geo.get("proj4"):
        return []
    site = (geo.get("site") or (None, None))[:2]
    site = site if None not in site else None
    box = None
    if geo.get("ll"):
        lo0, lo1, la0, la1 = (float(v) for v in geo["ll"])
        box = (lo0 - pad_deg, lo1 + pad_deg, la0 - pad_deg, la1 + pad_deg)
    items = visible_items(pf, site, box, when)
    if not items:
        return []
    # Every ground point in one transform.
    lons, lats, spans = [], [], []
    for it in items:
        g = _ground(it)
        spans.append(len(g))
        for la, lo in g:
            lats.append(la)
            lons.append(lo)
    X, Y = _transformer(geo["proj4"]).transform(np.asarray(lons, float),
                                                np.asarray(lats, float))
    a0, a1, a2, a3 = (float(v) for v in geo["a"])
    px = np.c_[a0 + a1 * np.asarray(X, float), a2 + a3 * np.asarray(Y, float)]
    out, k = [], 0
    for it, n in zip(items, spans):
        g = px[k:k + n]
        k += n
        if it["at"] is not None:
            off = np.asarray(it["pts"], float).reshape(-1, 2)
            off = np.c_[off[:, 0], -off[:, 1]]          # +y up -> screen down
            xy = np.repeat(g[:1], len(off), axis=0)
        else:
            xy = g
            off = np.zeros_like(xy)
        prim = {kk: v for kk, v in it.items()
                if kk not in ("pts", "at", "t", "thr")}
        prim["xy"], prim["off"] = xy, off
        out.append(prim)
    return out

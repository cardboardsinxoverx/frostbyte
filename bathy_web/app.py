#!/usr/bin/env python3
"""Bathymetry: the interactive half — local web app, plus a CLI for checks.

    python3 bathy_web/app.py               # serve on http://127.0.0.1:8765
    python3 bathy_web/app.py --port 9000
    python3 bathy_web/app.py --query "Mariana Trench"

FrostByte's Bathymetry row puts this in the Hydrology tab's map slot (🗺 Map,
beside the rail, in place of the river map), on a free port it picks, and
kills the server when the app closes. It also runs standalone in a browser,
which is how it was built.

This is the *exploring* half of the product: click a spot, hover for a value,
shift-drag a box, follow a hunch. `bathymetry_maps.py` is the *producing*
half — fixed frame, dated PNG, into the Jobs panel. Both are frontends over
the same engine (fb_bathy_location / _sources / _terrain), so they cannot
disagree about a depth, a ramp or a parse.

Deliberately built on the standard library's http.server. This is a
single-user local tool, so a threaded stdlib server is enough. It binds to
loopback only and has no auth — do not give it a routable host.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)            # the FrostByte checkout, one level up
if PROJ not in sys.path:                # so this runs from any cwd
    sys.path.insert(0, PROJ)

import fb_bathy_location as loc         # noqa: E402
import fb_bathy_sources as sources      # noqa: E402
import fb_bathy_terrain as terrain      # noqa: E402

STATIC = os.path.join(HERE, "static")
# House fonts are served from the checkout's own fonts/ rather than a second
# copy under static/: they are byte-identical, and one of the two would
# eventually be updated alone.
FONTS = os.path.join(PROJ, "fonts")
MAX_BODY = 8 * 1024 * 1024  # a pasted GeoJSON track can be large; 8 MB is plenty

DISCLAIMER = (
    "Depths are referenced to approximately mean sea level, not to a chart "
    "datum such as MLLW or LAT, so at low water the real depth can be LESS "
    "than shown. Gridded and interpolated from surveys of mixed age and "
    "quality, worst near shore. Not for navigation -- use official ENC/S-57 "
    "charts for that."
)


# --------------------------------------------------------------------------
# API handlers. Each takes the parsed JSON body and returns a JSON-able dict.
# --------------------------------------------------------------------------


def api_info(_body: dict) -> dict:
    return {
        "services": sources.service_info(),
        "cross_check": "GMRT",
        "disclaimer": DISCLAIMER,
        "cache_dir": sources.CACHE_DIR if sources.CACHE_ENABLED else None,
        "input_help": INPUT_HELP,
    }


INPUT_HELP = [
    {"label": "Decimal degrees", "example": "33.5, -118.5"},
    {"label": "Degrees + decimal minutes", "example": "33 30.0N 118 30.0W"},
    {"label": "Degrees minutes seconds", "example": "33°30'00\"N 118°30'00\"W"},
    {"label": "UTM", "example": "utm:11S 385745 3768365"},
    {"label": "Plus code", "example": "849VCWC8+R9"},
    {"label": "Bounding box (area)", "example": "bbox:-118.7,33.3,-118.2,33.8"},
    {"label": "Named marine feature", "example": "Mariana Trench"},
    {"label": "Named coastal place", "example": "Monterey Bay"},
    {"label": "File (line or points)", "example": "@/path/to/track.gpx"},
    {"label": "Pasted GeoJSON", "example": '{"type":"LineString","coordinates":[…]}'},
]


def api_resolve(body: dict) -> dict:
    text = body.get("text", "")
    res = loc.parse(text, allow_network=bool(body.get("allow_network", True)))
    return res.as_dict()


def api_point(body: dict) -> dict:
    lat, lon = _need_latlon(body)
    res = sources.point(lat, lon, cross_check=bool(body.get("cross_check", True)))
    res["formatted"] = loc.fmt_point(lat, lon)
    res["notes"] = []
    if res.get("is_land"):
        res["notes"].append(
            f"This point is on land, {res['elevation_m']:.0f} m above sea level. "
            "If you expected water, check the sign of the longitude."
        )
    if res.get("elevation_m") is None:
        res["notes"].append("No source had data here.")
    cc = res.get("cross_check") or {}
    if cc.get("disagrees"):
        res["notes"].append(
            f"{cc['source']} reports {cc['elevation_m']:.0f} m, a "
            f"{cc['difference_m']:.0f} m difference. Treat this depth as uncertain."
        )
    if res.get("resolution_m") and res["resolution_m"] > 400:
        res["notes"].append(
            f"Nearest data is a {res['resolution_m']:.0f} m grid cell, so this is "
            "a regional average rather than a spot depth."
        )
    return res


def api_profile(body: dict) -> dict:
    coords = body.get("coords") or []
    if len(coords) < 2:
        raise ValueError("profile needs at least two [lon, lat] points")
    samples = int(body.get("samples", 200))
    out = sources.profile(coords, samples=samples)

    elevs = [s["elevation_m"] for s in out["samples"]]
    finite = [e for e in elevs if e is not None]
    water = [-e for e in finite if e < 0]
    out["summary"] = {
        "min_depth_m": min(water) if water else None,
        "max_depth_m": max(water) if water else None,
        "mean_depth_m": (sum(water) / len(water)) if water else None,
        "land_samples": sum(1 for e in finite if e >= 0),
        "missing_samples": len(elevs) - len(finite),
        "length_km": out["total_m"] / 1000.0,
    }
    out["notes"] = []
    if out["summary"]["land_samples"]:
        out["notes"].append(
            f"{out['summary']['land_samples']} of {len(elevs)} samples are on "
            "land; the track crosses a shoreline."
        )
    if out["summary"]["missing_samples"]:
        out["notes"].append(
            f"{out['summary']['missing_samples']} samples had no data in any source."
        )
    if out["oversampled"]:
        out["notes"].append(
            f"Sample spacing ({out['spacing_m']:.0f} m) is finer than the source "
            "grid, so the curve is smoother than the real data. Reduce the "
            "sample count for an honest profile."
        )
    return out


def api_area(body: dict) -> dict:
    bbox = body.get("bbox")
    if not bbox or len(bbox) != 4:
        raise ValueError("area needs bbox = [west, south, east, north]")
    w, s, e, n = (float(x) for x in bbox)
    max_px = int(body.get("max_px", 384))
    want = set(body.get("want") or ["stats", "contours", "preview"])

    arr, transform, meta = sources.fetch_grid((w, s, e, n), max_px=max_px)
    out: dict = {"grid": meta, "notes": []}

    if "stats" in want:
        out["stats"] = terrain.area_summary(arr, transform, meta)
    if "contours" in want:
        levels = body.get("levels")
        out["contours"] = terrain.contours(arr, transform, levels)
    if "preview" in want:
        png, scale = terrain.preview_png(arr, kind=body.get("preview", "depth"))
        out["preview"] = {
            "png_base64": base64.b64encode(png).decode(),
            "bounds": [[s, w], [n, e]],  # Leaflet wants [[south,west],[north,east]]
            **scale,
        }

    if meta["nodata_fraction"] > 0.01:
        out["notes"].append(
            f"{meta['nodata_fraction'] * 100:.0f}% of the box has no data; "
            "statistics cover only the cells that do."
        )
    cell = meta["cell_deg_x"] * 111_320.0
    out["notes"].append(
        f"Computed on a {meta['width']}x{meta['height']} grid resampled to about "
        f"{cell:.0f} m per cell. Slope and ruggedness depend on cell size -- "
        "compare them only between areas gridded at the same resolution."
    )
    return out


def _finite(obj):
    """Recursively replace NaN/Infinity with None so the result is valid JSON."""
    import math

    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def _need_latlon(body: dict) -> tuple[float, float]:
    try:
        return float(body["lat"]), float(body["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("need numeric 'lat' and 'lon'") from exc


ROUTES = {
    "/api/info": api_info,
    "/api/resolve": api_resolve,
    "/api/point": api_point,
    "/api/profile": api_profile,
    "/api/area": api_area,
}


# --------------------------------------------------------------------------
# server
# --------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = "bathy/0.1"

    def log_message(self, fmt, *args):  # quieter, one line per request
        sys.stderr.write("  %s\n" % (fmt % args))

    # -- helpers ---------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass  # browser navigated away mid-response

    def _json(self, code: int, obj: dict):
        # allow_nan=False because NaN/Infinity are not valid JSON and would make
        # JSON.parse throw in the browser; _finite() turns them into null first,
        # which the UI already renders as an em dash.
        body = json.dumps(_finite(obj), allow_nan=False).encode()
        self._send(code, body, "application/json")

    # -- routing ---------------------------------------------------------
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/info":
            return self._run(api_info, {})
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/") :])
        if path.startswith("/fonts/"):
            return self._static(path[len("/fonts/") :], root=FONTS)
        self._json(404, {"error": f"no such path {path}"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        fn = ROUTES.get(path)
        if fn is None:
            return self._json(404, {"error": f"no such endpoint {path}"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "bad Content-Length"})
        if length > MAX_BODY:
            return self._json(413, {"error": "request body too large"})
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except ValueError as exc:
            return self._json(400, {"error": f"body is not valid JSON: {exc}"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "body must be a JSON object"})
        self._run(fn, body)

    def _run(self, fn, body: dict):
        try:
            self._json(200, fn(body))
        except (loc.LocationError, ValueError) as exc:
            self._json(400, {"error": str(exc)})
        except sources.SourceError as exc:
            self._json(502, {"error": f"data source problem: {exc}"})
        except Exception as exc:  # unexpected: log the trace, report briefly
            traceback.print_exc()
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _static(self, rel: str, root: str = None):
        # Resolve and confirm the result is still inside `root` before opening.
        root = root or STATIC
        full = os.path.realpath(os.path.join(root, rel))
        if not full.startswith(os.path.realpath(root) + os.sep):
            return self._json(403, {"error": "forbidden"})
        if not os.path.isfile(full):
            return self._json(404, {"error": f"missing {rel}"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as fh:
            self._send(200, fh.read(), ctype)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def cli_query(text: str) -> int:
    """One-shot lookup, for checking things without opening a browser."""
    try:
        res = loc.parse(text)
    except loc.LocationError as exc:
        print(f"could not parse location: {exc}", file=sys.stderr)
        return 1

    print(f"input     {text}")
    print(f"parsed by {res.how}")
    print(f"location  {res.label}  [{res.kind}]")
    for w in res.warnings:
        print(f"  warning: {w}")
    for c in res.candidates:
        print(f"  or maybe: {c['label']}")

    if res.kind == loc.KIND_POINT:
        lon, lat = res.geometry["coordinates"]
        d = api_point({"lat": lat, "lon": lon})
        if d["elevation_m"] is None:
            print("depth     no data")
        elif d["is_land"]:
            print(f"elevation {d['elevation_m']:.1f} m above sea level (land)")
        else:
            print(f"depth     {d['depth_m']:.1f} m")
        print(f"source    {d['source']}"
              + (f" @ ~{d['resolution_m']:.0f} m/cell" if d.get("resolution_m") else ""))
        cc = d.get("cross_check")
        if cc and cc.get("elevation_m") is not None:
            print(f"check     {cc['source']}: {cc['elevation_m']:.1f} m")
        for n in d["notes"]:
            print(f"  note: {n}")
    elif res.kind == loc.KIND_LINE:
        p = api_profile({"coords": res.geometry["coordinates"], "samples": 100})
        s = p["summary"]
        print(f"length    {s['length_km']:.2f} km")
        if s["max_depth_m"] is not None:
            print(f"depth     {s['min_depth_m']:.0f}-{s['max_depth_m']:.0f} m "
                  f"(mean {s['mean_depth_m']:.0f} m)")
        for n in p["notes"]:
            print(f"  note: {n}")
    else:
        ring = res.geometry["coordinates"][0]
        lons = [p[0] for p in ring]
        lats = [p[1] for p in ring]
        a = api_area({"bbox": [min(lons), min(lats), max(lons), max(lats)],
                      "want": ["stats"], "max_px": 256})
        st = a["stats"]
        print(f"area      {st['area_km2']:.1f} km2 "
              f"({st['water_fraction'] * 100:.0f}% water)")
        if st["depth_m"]:
            print(f"depth     {st['depth_m']['min']:.0f}-{st['depth_m']['max']:.0f} m "
                  f"(mean {st['depth_m']['mean']:.0f} m)")
        print(f"volume    {st['water_volume_km3']:.2f} km3")
        if st["slope_deg"]:
            print(f"slope     mean {st['slope_deg']['mean']:.2f}deg, "
                  f"max {st['slope_deg']['max']:.1f}deg")
        for n in a["notes"]:
            print(f"  note: {n}")

    print()
    print(DISCLAIMER)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1",
                    help="loopback by default; this app has no auth")
    ap.add_argument("--query", metavar="LOCATION",
                    help="one-shot lookup instead of serving")
    ap.add_argument("--no-browser", action="store_true",
                    help="serve without opening a browser window")
    args = ap.parse_args()

    if args.query:
        return cli_query(args.query)

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    url = f"http://{args.host}:{args.port}"
    print(f"bathy serving on {url}")
    print(f"cache: {sources.CACHE_DIR if sources.CACHE_ENABLED else 'disabled'}")
    print("ctrl-c to stop")

    # Packaged builds are launched from a menu entry with no terminal in sight,
    # so the app has to bring its own window up. Opened on a timer because the
    # browser will request the page immediately and the server is not accepting
    # connections until serve_forever() below.
    if not args.no_browser:
        import threading
        import webbrowser

        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

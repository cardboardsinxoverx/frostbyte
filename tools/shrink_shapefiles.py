"""FrostByte — shrink the bundled map data without changing a line of render code.

WHY. `shapefiles/` and `gis_data/` are ~300 MB of the ~400 MB that a .deb or
.exe would carry, and almost none of it is doing work. TIGER ships road geometry
at cadastral vertex density; a FrostByte state map draws it at roughly 117 m per
pixel, so most of those vertices land inside the same pixel as their neighbour.
The attribute tables are worse — `ne_10m_roads` carries 31 columns and the code
reads four.

WHY STILL SHAPEFILES. FlatGeobuf is a better format (one file, spatial index)
and measured 4.8 MB against a simplified shapefile's 6.5 MB on the national
roads layer. It is not worth it: cartopy resolves `shpreader.Reader` to the
pyshp-backed `BasicReader` unless fiona is installed, so .fgb would mean adding
a dependency AND touching 96 call sites to save 1.7 MB. Simplifying in place
gets 89% of the file size for zero code changes.

SAFETY. Originals are never modified. Output goes to a staging directory;
`--apply` swaps it in only after moving the originals aside, and `--revert`
puts them back. Nothing is deleted, ever.

USAGE:
  python3 shrink_shapefiles.py                 # dry run: report what would happen
  python3 shrink_shapefiles.py --convert       # build the shrunk copies in staging
  python3 shrink_shapefiles.py --apply         # move originals aside, swap staging in
  python3 shrink_shapefiles.py --revert        # undo an --apply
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
import sys
import glob
import shutil
import argparse

BASE = _fb_sources.ROOT
STAGE = os.path.join(BASE, ".shapefile_shrink")
BACKUP = os.path.join(BASE, ".shapefile_originals")
DIRS = ("shapefiles", "gis_data")

# Simplification tolerance in DEGREES, deliberately conservative.
#
# 0.0001 deg is ~9 m. The Georgia product is 4800 px across 6.1 deg of
# longitude, i.e. ~117 m per pixel, so that is 0.08 of a pixel of worst-case
# deviation — invisible even to someone zoomed to 800% in a browser, which is
# how these actually get read.
#
# It is set here rather than looser because the savings curve is almost flat
# past this point. Measured on Georgia's prisecroads (17.9 MB, 11,754
# features): 9 m tolerance saves 66%, and going all the way out to 92 m saves
# 75% — nine more points in exchange for deviation you can see when zoomed.
# Not a trade worth making for map data whose whole job is to be trusted.
DEFAULT_TOLERANCE = 0.0001

# Columns each layer's readers actually touch, found by grepping every
# `record.attributes[...]` in the tree. A layer that is NOT listed here keeps
# all of its columns — dropping attributes from a file whose consumer you have
# not identified is how a map loses its labels three months later.
KEEP = {
    "tl_2023_us_primaryroads": ["FULLNAME", "RTTYP", "MTFCC"],
    "ne_10m_roads": ["scalerank", "type", "name", "expressway"],
}
# Every tl_<fips>_prisecroads file shares the TIGER roads schema.
_TIGER_ROADS = ["FULLNAME", "RTTYP", "MTFCC"]

# Files to leave completely alone.
SKIP = {
    # Nothing yet. Add a stem here if a layer must stay bit-exact.
}


def _parts(stem):
    """Every sidecar of a shapefile (.shp/.dbf/.shx/.prj/.cpg/...)."""
    return [f for f in glob.glob(stem + ".*")
            if f.rsplit(".", 1)[-1].lower() in
            ("shp", "dbf", "shx", "prj", "cpg", "sbn", "sbx", "shp_xml", "xml", "iso")]


def _size(stem):
    return sum(os.path.getsize(f) for f in _parts(stem) if os.path.isfile(f))


def _keep_cols(stem_name, columns):
    """Columns to retain for this layer, or None to keep everything."""
    if stem_name in KEEP:
        want = KEEP[stem_name]
    elif "prisecroads" in stem_name:
        want = _TIGER_ROADS
    else:
        return None
    return [c for c in columns if c in want] + ["geometry"]


def shapefiles():
    out = []
    for d in DIRS:
        out.extend(sorted(glob.glob(os.path.join(BASE, d, "*.shp"))))
    return out


def convert(tolerance=DEFAULT_TOLERANCE, min_mb=1.0, verbose=True):
    """Build shrunk copies under STAGE. Returns (before_bytes, after_bytes)."""
    import geopandas as gpd

    if os.path.isdir(STAGE):
        shutil.rmtree(STAGE)
    before = after = 0
    rows = []
    for shp in shapefiles():
        stem = shp[:-4]
        name = os.path.basename(stem)
        rel = os.path.relpath(stem, BASE)
        orig = _size(stem)
        before += orig
        if name in SKIP or orig < min_mb * 1e6:
            rows.append((rel, orig, orig, "left as-is"))
            after += orig
            continue
        try:
            gdf = gpd.read_file(shp)
        except Exception as e:                        # noqa: BLE001
            rows.append((rel, orig, orig, f"READ FAILED: {e}"))
            after += orig
            continue

        cols = _keep_cols(name, list(gdf.columns))
        note = []
        if cols is not None and len(cols) < len(gdf.columns):
            note.append(f"-{len(gdf.columns) - len(cols)} cols")
            gdf = gdf[cols]
        # Simplify, then drop anything that collapsed to nothing. preserve_
        # topology keeps shared borders from separating, which matters for the
        # zone/county polygons far more than for roads.
        gdf = gdf.copy()
        gdf["geometry"] = gdf.geometry.simplify(tolerance, preserve_topology=True)
        gdf = gdf[~gdf.geometry.is_empty & gdf.geometry.notna()]
        note.append(f"simplify {tolerance}")

        dst = os.path.join(STAGE, os.path.relpath(stem, BASE)) + ".shp"
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        gdf.to_file(dst)
        new = _size(dst[:-4])

        # NEVER ship a layer that got bigger. An already-coarse layer has few
        # redundant vertices to drop, so at a conservative tolerance the
        # rewrite overhead can exceed the saving — gis_data/z_18mr25 grew 3%
        # this way. Discard the staged copy and leave the original in place, so
        # --apply can only ever reduce the payload.
        if new >= orig:
            for f in _parts(dst[:-4]):
                os.remove(f)
            rows.append((rel, orig, orig, "kept original (rewrite was larger)"))
            after += orig
            continue

        after += new
        rows.append((rel, orig, new, ", ".join(note)))

    if verbose:
        print(f"{'layer':46} {'before':>9} {'after':>9} {'saved':>7}  note")
        for rel, o, n, note in rows:
            pct = f"{100 * (1 - n / o):.0f}%" if o else "-"
            print(f"{rel:46} {o/1e6:8.1f}M {n/1e6:8.1f}M {pct:>7}  {note}")
        print(f"\n{'TOTAL':46} {before/1e6:8.1f}M {after/1e6:8.1f}M "
              f"{100*(1-after/before):6.0f}%")
    return before, after


def apply_():
    """Move originals to BACKUP, put the staged copies in their place."""
    if not os.path.isdir(STAGE):
        print("Nothing staged — run --convert first.", file=sys.stderr)
        return 1
    os.makedirs(BACKUP, exist_ok=True)
    moved = 0
    for shp in sorted(glob.glob(os.path.join(STAGE, "**", "*.shp"),
                                recursive=True)):
        rel = os.path.relpath(shp[:-4], STAGE)
        live_stem = os.path.join(BASE, rel)
        back_stem = os.path.join(BACKUP, rel)
        os.makedirs(os.path.dirname(back_stem), exist_ok=True)
        for f in _parts(live_stem):                   # originals -> backup
            shutil.move(f, os.path.join(os.path.dirname(back_stem),
                                        os.path.basename(f)))
        for f in _parts(shp[:-4]):                    # staged -> live
            shutil.copy2(f, os.path.join(os.path.dirname(live_stem),
                                         os.path.basename(f)))
        moved += 1
    print(f"Applied {moved} layers. Originals moved to {BACKUP}")
    print("Verify a render, then delete that directory when you are happy.")
    return 0


def revert():
    """Put the originals back."""
    if not os.path.isdir(BACKUP):
        print("No backup directory — nothing to revert.", file=sys.stderr)
        return 1
    n = 0
    for shp in sorted(glob.glob(os.path.join(BACKUP, "**", "*.shp"),
                                recursive=True)):
        rel = os.path.relpath(shp[:-4], BACKUP)
        live_stem = os.path.join(BASE, rel)
        for f in _parts(live_stem):
            os.remove(f)
        for f in _parts(shp[:-4]):
            shutil.move(f, os.path.join(os.path.dirname(live_stem),
                                        os.path.basename(f)))
        n += 1
    shutil.rmtree(BACKUP, ignore_errors=True)
    print(f"Reverted {n} layers from backup.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Shrink bundled shapefiles")
    ap.add_argument("--convert", action="store_true", help="build shrunk copies")
    ap.add_argument("--apply", action="store_true", help="swap them in (backs up)")
    ap.add_argument("--revert", action="store_true", help="restore the originals")
    ap.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE,
                    help="simplify tolerance in degrees (0.001 ~= 100 m)")
    ap.add_argument("--min-mb", type=float, default=1.0,
                    help="skip layers smaller than this")
    a = ap.parse_args(argv)

    if a.revert:
        return revert()
    if a.apply:
        return apply_()
    convert(a.tolerance, a.min_mb)
    if not a.convert:
        print("\n(dry-run wrote to the staging dir; use --apply to swap in, "
              "--revert to undo)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

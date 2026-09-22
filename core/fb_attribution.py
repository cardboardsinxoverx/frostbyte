"""Data-provider attribution strings that FrostByte is contractually required to
show on published imagery.

EUMETSAT's "Licence for Recommended Meteosat Data with a latency of more than or
equal to one hour and Recommended Metop data" -- the licence FrostByte runs on --
grants access "for any purpose of use" (so publishing and redistribution of
IMAGES is fine, and para. 5.3 leaves the derived product's IP with us), but two
obligations ride along:

  * para. 3.2(i): never redistribute the ORIGINAL NUMERICAL DATA to third
    parties. We ship rendered charts, never the source netCDFs -- keep it that
    way (no bundled SEVIRI cache in the installer, no API that serves the arrays).
  * para. 6: "When displaying or publishing images based on the EUMETSAT Data,
    the Licensee agrees to show, in combination with such images and transformed
    products, an attribution to EUMETSAT" in one of two prescribed forms, WITH
    the year of publication.

Naming the satellite ("Meteosat-0°") does NOT satisfy para. 6 -- the attribution
has to name EUMETSAT and carry the year. Hence this module: one source of truth,
so the wording can't drift between the ~30 products that draw SEVIRI pixels.

Call `eumetsat_credit()` ONLY when EUMETSAT pixels actually reached the canvas.
A composite that silently fell back to a NOAA/CIRA GeoColor jpg must not carry
the credit -- an attribution for imagery we didn't use is its own kind of wrong.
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

from datetime import datetime, timezone


def eumetsat_credit(series='Meteosat', year=None, modified=True, service=False):
    """Para. 6 attribution string.

    series:   'Meteosat' or 'Metop' (what actually drew).
    year:     year of publication; defaults to the current UTC year.
    modified: True for anything we've reprojected, calibrated, blended or
              recoloured -- i.e. every FrostByte product. False only for a
              verbatim EUMETSAT image.
    service:  use the "This service is based on..." variant instead of the
              "Contains modified..." one.
    """
    yr = year if year is not None else datetime.now(timezone.utc).year
    if service:
        return f"This service is based on EUMETSAT {series} data {yr}"
    return f"Contains{' modified' if modified else ''} EUMETSAT {series} data {yr}"


def with_eumetsat_credit(byline, sep='  ·  ', **kwargs):
    """Append the attribution to an existing data-credit byline, or return the
    byline untouched if it already names EUMETSAT (so re-running a sweep or a
    caller that already credited us can't double-stamp)."""
    if not byline:
        return eumetsat_credit(**kwargs)
    if 'EUMETSAT' in byline:
        return byline
    return f"{byline}{sep}{eumetsat_credit(**kwargs)}"

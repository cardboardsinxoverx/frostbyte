"""fb_school_export.py — fold the Weather School into one file you can carry.

THE PROBLEM. ``GUIDES/weather-school.html`` is already a whole course in a
single document: the CSS and all seven scripts are inline, nothing is fetched
from a network, and 91 canvas labs run off 154 sliders that a PDF could never
carry. The one thing it is NOT is one *file* — five JPEGs of real GOES, MRMS
and NWS imagery sit beside it in ``GUIDES/school-img/``. Copy the .html to a
phone on its own and the satellite lesson loses its imagery; the lesson's whole
point is comparing the visible, water-vapor and infrared channels.

WHAT THIS DOES. Reads the course, base64s every image it references into the
markup, and writes a copy that is genuinely self-contained — one file to mail
yourself, drop on a tablet, or leave on a thumb drive. It opens in any browser,
labs live, on a machine with no FrostByte on it.

WHY IT IS A BUILD AND NOT THE CHECKED-IN FILE. The data URIs run about 3 MB of
base64, which git cannot delta-compress and cannot pack — inlining them in
place would add that to the repo on every future edit of a file that gets
edited often, and would bury the lesson text under megabyte-long lines in every
editor and grep. So the working copy keeps the folder of JPEGs and the portable
copy is made on demand.

THE ONE HOOK IN THE COURSE ITSELF. Every image is carried once, in a
``window.FBWS_IMG`` map keyed by the path it used to have, and the course
resolves against that map when it is there. It has to be a map rather than a
data URI dropped into each ``src``: the satellite swapper keys its three
captions on those same path strings, and the visible-channel image is both the
tag's initial src and one of the three, so inlining in place would carry a
half-megabyte JPEG twice. An ``<img>`` therefore trades its ``src`` for a
``data-src`` naming the same path, and the page fills it in on load — no
request is made for a file that is not there. Absent the map — i.e. in the
working copy — nothing is rewritten and the folder is used, so the source file
behaves exactly as it always has.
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
import base64
import io
import mimetypes
import os
import re

try:
    import fb_paths
    _BASE = fb_paths.BASE_DIR
except Exception:                                     # noqa: BLE001
    _BASE = _fb_sources.ROOT

__all__ = ["source_path", "default_filename", "build", "write_portable"]

# Both places the course names an image: the src of an <img>, and the data-img
# of a channel-swap button.
_IMG_RE = re.compile(r'(src|data-img)="(school-img/[^"]+)"')


def source_path():
    """The course as it lives in the tree — the file the GUI opens."""
    return os.path.join(_BASE, "GUIDES", "weather-school.html")


def default_filename():
    return "FrostByte-Weather-School.html"


def _data_uri(path):
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    with open(path, "rb") as fh:
        return "data:%s;base64,%s" % (
            mime, base64.b64encode(fh.read()).decode("ascii"))


def build(src=None):
    """Return the course HTML with every image inlined, as one string.

    Raises FileNotFoundError if the course or one of its images is missing —
    a portable copy with a broken lesson in it is worse than no copy.
    """
    src = src or source_path()
    html = io.open(src, encoding="utf-8").read()
    root = os.path.dirname(os.path.abspath(src))

    refs = sorted({m.group(2) for m in _IMG_RE.finditer(html)})
    if not refs:
        return html                      # already portable, or nothing to do

    uris = {}
    for ref in refs:
        p = os.path.join(root, ref.replace("/", os.sep))
        if not os.path.isfile(p):
            raise FileNotFoundError(
                "the course references %s but it is not in %s" % (ref, root))
        uris[ref] = _data_uri(p)

    # src= becomes data-src= so the browser asks for nothing on load and the
    # page fills it in from the map; data-img= is left alone so the caption
    # lookup keyed on those paths still matches (see the module docstring).
    html = _IMG_RE.sub(
        lambda m: '%s="%s"' % ("data-src" if m.group(1) == "src" else m.group(1),
                               m.group(2)),
        html)

    body = ",\n".join('  %s: "%s"' % (_js(k), v) for k, v in sorted(uris.items()))
    block = ("<body>\n<script>\n/* Images inlined by fb_school_export.py — this "
             "copy needs no files beside it. Declared ahead of the course's own "
             "script, which reads it on load. */\nwindow.FBWS_IMG = {\n"
             + body + "\n};\n</script>")
    if "<body>" not in html:
        raise ValueError("%s has no <body> to hang the image map on" % src)
    return html.replace("<body>", block, 1)


def _js(s):
    return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')


def write_portable(dest=None, src=None):
    """Write the self-contained copy and return the path it landed on.

    With no destination it goes to the dated output folder for the day, the
    same as any other product FrostByte renders.
    """
    if dest is None:
        try:
            dest = os.path.join(fb_paths.output_dir("weather_school"),
                                default_filename())
        except Exception:                             # noqa: BLE001
            dest = os.path.join(os.path.expanduser("~"), default_filename())
    html = build(src)
    d = os.path.dirname(os.path.abspath(dest))
    if d:
        os.makedirs(d, exist_ok=True)
    with io.open(dest, "w", encoding="utf-8") as fh:
        fh.write(html)
    return dest


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="Write a single-file copy of the FrostByte Weather "
                    "School — every image inlined, opens on any machine.")
    ap.add_argument("-o", "--out", default=None,
                    help="where to write it (default: the dated output folder)")
    ap.add_argument("--src", default=None,
                    help="course HTML to fold up (default: GUIDES/weather-school.html)")
    a = ap.parse_args(argv)
    path = write_portable(a.out, a.src)
    mb = os.path.getsize(path) / 1e6
    print("🎓 Weather School, one file: %s (%.1f MB)" % (path, mb))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

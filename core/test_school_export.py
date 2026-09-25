"""Tests for the one-file Weather School build, and for the promises the
course page makes to it.

The portable copy is what leaves the machine — mailed to yourself, dropped on a
tablet — so the failure that matters is a copy that LOOKS fine and is missing a
lesson's imagery. Two halves are asserted here:

  * fb_school_export folds every referenced image in, exactly once, and refuses
    to write a copy when one of them is missing
  * GUIDES/weather-school.html still holds up its end — an <img> the exporter
    can rewrite, the FBWS_IMG lookup it fills, and the print hooks the GUI
    drives when the reader asks for a PDF

The second half is string-matching on the course HTML, which is blunt, but it
is the only thing standing between an innocent edit and a portable copy whose
satellite lesson is three broken-image icons.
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
import os
import re

import pytest

import fb_school_export as fse

SCHOOL = fse.source_path()

pytestmark = pytest.mark.skipif(not os.path.isfile(SCHOOL),
                                reason="Weather School not in this checkout")


@pytest.fixture(scope="module")
def course():
    return io.open(SCHOOL, encoding="utf-8").read()


@pytest.fixture(scope="module")
def portable():
    return fse.build()


# ---------------------------------------------------------------------------
# the build
# ---------------------------------------------------------------------------
def test_no_file_references_survive(portable):
    """Nothing may still point at the folder — that is the whole feature."""
    # data-src= is how a rewritten tag names the image it wants from the map;
    # a bare src= is a request for a file that will not be there.
    assert not re.search(r'(?<!-)src="school-img/', portable)
    assert "url(school-img/" not in portable


def test_every_image_is_carried_once(course, portable):
    refs = {m.group(2) for m in fse._IMG_RE.finditer(course)}
    assert refs, "the course stopped naming its images; this test is now blind"
    for ref in refs:
        assert '"%s": "data:image/' % ref in portable, ref
    # One copy each. A src= rewritten in place *and* an entry in the map would
    # carry a half-megabyte JPEG twice — the shape this build started out with.
    assert portable.count("data:image/") == len(refs)


def test_data_img_paths_stay_readable(course, portable):
    """The swap buttons key their captions on these strings — a data URI in
    the attribute would break the caption lookup, quietly."""
    for m in re.finditer(r'data-img="([^"]+)"', course):
        assert 'data-img="%s"' % m.group(1) in portable


def test_map_is_declared_before_the_course_script(portable):
    """window.FBWS_IMG is read on load. Appended after the course's own
    script, it would not exist yet and every image would stay blank."""
    assert portable.index("window.FBWS_IMG") < portable.index("var LABS")


def test_missing_image_refuses_to_build(tmp_path):
    src = tmp_path / "school.html"
    src.write_text('<body><img src="school-img/gone.jpg"></body>',
                   encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        fse.build(str(src))


def test_page_without_images_is_passed_through(tmp_path):
    src = tmp_path / "plain.html"
    src.write_text("<body>no imagery here</body>", encoding="utf-8")
    assert fse.build(str(src)) == "<body>no imagery here</body>"


def test_write_portable_lands_where_told(tmp_path, portable):
    dest = tmp_path / "sub" / "course.html"
    out = fse.write_portable(str(dest))
    assert out == str(dest) and os.path.getsize(out) == len(portable.encode())


# ---------------------------------------------------------------------------
# what the course has to keep offering
# ---------------------------------------------------------------------------
def test_course_resolves_the_image_map(course):
    assert "window.FBWS_IMG" in course, \
        "the page no longer reads the exporter's map; portable copies go blank"
    assert "img[data-src]" in course


def test_print_hooks_the_gui_drives(course):
    """frostbyte_gui.HtmlWindow._print_to_pdf calls all three by name."""
    for hook in ("window.FBWS_PRINT", "wantAll", "prepare:", "restore:"):
        assert hook in course, hook
    assert "@media print" in course
    assert 'id="printBtn"' in course


def test_labs_carry_their_own_ground(course):
    """A browser prints background colors only if the reader asks it to, so
    the dark ground under each lab is painted into the bitmap instead."""
    assert "paintCanvasGround" in course
    assert 'globalCompositeOperation="destination-over"' in course


def test_boot_from_hash_tolerates_undefined_labs(course):
    """A deep link routes through showView while LABS is still undefined —
    reaching into it there threw, and took every lab on the page with it."""
    assert "if(LABS && LABS[name])" in course

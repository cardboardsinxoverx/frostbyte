"""The GUI side of the interactive viewers: a run announces the page it wrote,
and the job card grows a button that opens it.

THE BUGS THESE PIN.

1. Products run as SUBPROCESSES, so there is no object in the GUI's own memory
   to hang the path off. The GUI learns about the page the same way it learns
   about the PNG: by scraping a marker line out of stdout. A product opts in by
   printing one string, which means the scrape has to be exact and has to
   ignore a path that is not there.

2. The button row is built once and hidden. Adding a second viewer to the same
   card must not stack a second stretch (which pushes the first button off to
   the left) and must not add the same page twice when a run reports it again.

3. The page is written into the preview scratch, which the sweep empties after
   PREVIEW_KEEP_DAYS. 💾 Save has to carry it into the output tree along with
   the image, or half of a saved product expires three days later.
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

# Qt first, and at module scope: the platform plugin has to be picked before
# anything imports frostbyte_gui, and the QApplication has to exist before the
# first widget. Same order test_skewt_web.py and test_ui_state.py use.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QPushButton        # noqa: E402

import frostbyte_gui                                         # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])


# ---------------------------------------------------------------------------
# The stdout scrape
# ---------------------------------------------------------------------------
def _runner():
    return frostbyte_gui.ScriptRunner(["python", "x.py"], "DYNAMIC_CONUS")


def test_the_marker_line_is_picked_up(tmp_path):
    """Bug 1. One printed string is the whole contract between a product and
    the GUI, so it has to survive sitting in the middle of a real log."""
    page = tmp_path / "gefs_plume_KATL_2026081512Z.html"
    page.write_text("<html></html>", encoding="utf-8")
    log = (f"PROGRESS 0.500 GEFS plume 300/600 member-steps\n"
           f"✅ Saved: {tmp_path / 'x.png'}\n"
           f"🌐 Interactive: {page}\n"
           f"done.\n")
    assert _runner()._resolve_interactive(log) == [str(page)]


def test_a_page_that_was_not_written_is_not_offered(tmp_path):
    """A product that reported an export it did not finish would otherwise get
    a button that opens an empty pane — which reads as a broken product rather
    than a skipped step."""
    log = f"🌐 Interactive: {tmp_path / 'never_written.html'}\n"
    assert _runner()._resolve_interactive(log) == []


def test_repeated_reports_are_deduped_in_save_order(tmp_path):
    a = tmp_path / "a.html"
    b = tmp_path / "b.html"
    for p in (a, b):
        p.write_text("<html></html>", encoding="utf-8")
    log = (f"🌐 Interactive: {a}\n🌐 Interactive: {b}\n🌐 Interactive: {a}\n")
    assert _runner()._resolve_interactive(log) == [str(a), str(b)]


def test_a_run_with_no_interactive_export_reports_nothing():
    """Every product that does not emit a viewer has to come through clean —
    this scrape runs on every job, not just the ones that opt in."""
    log = "✅ Generated /tmp/out.png\nAll done.\n"
    assert _runner()._resolve_interactive(log) == []


def test_both_run_paths_share_one_scrape(tmp_path):
    """The tropical products carry a render_interactive hook, so with
    Interactive mode ON they render IN-PROCESS and the subprocess pipe is never
    involved — the marker arrives instead on the teed stdout the worker feeds
    into the job card. That run still writes its track viewer, so it has to be
    able to offer it; the two paths therefore resolve through one function.
    """
    page = tmp_path / "wp122026_spaghetti.html"
    page.write_text("<html></html>", encoding="utf-8")
    log = f"[DEBUG] plotting\n🌐 Interactive: {page}\n"

    worker = frostbyte_gui.ProductRenderWorker("tropical_atl.py", [], "t")
    assert hasattr(worker, "sig_interactive")
    # Same resolver behind the subprocess runner and the in-process worker.
    assert frostbyte_gui._resolve_interactive_pages(log) == [str(page)]
    assert _runner()._resolve_interactive(log) == [str(page)]


# ---------------------------------------------------------------------------
# The card
# ---------------------------------------------------------------------------
def _web_buttons(card):
    # The 🌐 prefix, not the word "Interactive": the label is the PRODUCT's
    # name now (see _viewer_label), and only the glyph is common to all of
    # them. That is the point — a basin run puts seventeen of these on one
    # card and they used to be seventeen identical buttons.
    return [b for b in card.findChildren(QPushButton)
            if b.text().startswith("\U0001f310")]


def test_the_card_grows_a_button_per_page_and_opens_it(tmp_path):
    card = frostbyte_gui.JobCard("GEFS plume", closable=True)
    try:
        assert not card._web_host.isVisible()
        assert _web_buttons(card) == []

        opened = []
        a = tmp_path / "plume.html"
        b = tmp_path / "tracks.html"
        for p in (a, b):
            p.write_text("<html></html>", encoding="utf-8")

        card.add_interactive([str(a)], opened.append)
        assert len(_web_buttons(card)) == 1

        # Bug 2: a second page, and a repeat of the first.
        card.add_interactive([str(b), str(a)], opened.append)
        btns = _web_buttons(card)
        assert len(btns) == 2, "the repeat should not have added a third button"

        # Exactly one trailing stretch, still at the end.
        row = card._web_row
        assert sum(1 for i in range(row.count()) if row.itemAt(i).spacerItem()) == 1
        assert row.itemAt(row.count() - 1).spacerItem() is not None

        btns[0].click()
        assert opened == [str(a)]
    finally:
        card.deleteLater()


def test_the_button_carries_the_product_identity_in_its_tooltip(tmp_path):
    """The full slug stays on the tooltip — the label is short by necessity,
    and a forecaster checking WHICH cycle a viewer came from needs the stamp."""
    card = frostbyte_gui.JobCard("WP12", closable=True)
    try:
        p = tmp_path / "wp122026_spaghetti_20260815.html"
        p.write_text("<html></html>", encoding="utf-8")
        card.add_interactive([str(p)], lambda _p: None)
        tip = _web_buttons(card)[0].toolTip()
        assert "wp122026_spaghetti_20260815" in tip
    finally:
        card.deleteLater()


def test_the_buttons_are_told_apart_by_their_labels(tmp_path):
    """THE BUG. A basin run emits one viewer per storm per product — seventeen
    off a single EPac pass — and every button read "🌐 Interactive", with the
    identity parked in a tooltip. Seventeen identical buttons is not a list of
    products, it is a hover hunt.

    fb_web_assets.bake stamps the payload's own title into <title>, so the
    label is what the PRODUCT calls itself. What is kept is the TAIL: these
    titles share a long head (the storm, its type, its name again) and differ
    only in the two words that say GEPS from EPS."""
    card = frostbyte_gui.JobCard("EPac", closable=True)
    try:
        pages = []
        for slug, title in (
                ("a", "KROVANH (WP222026) — Tropical Storm KROVANH GEPS Tracks"),
                ("b", "KROVANH (WP222026) — Tropical Storm KROVANH EPS Tracks"),
                ("c", "KROVANH (WP222026) — JTWC Cone Forecast"),
                ("d", "KARINA (EP112026) — Hurricane KARINA Model Track Guidance")):
            f = tmp_path / f"{slug}_20260905_065721.html"
            f.write_text(
                f"<html><head><title>FrostByte — {title}</title></head></html>",
                encoding="utf-8")
            pages.append(str(f))
        card.add_interactive(pages, lambda _p: None)
        labels = [b.text().lstrip("\U0001f310 ") for b in _web_buttons(card)]
        assert len(set(labels)) == len(labels), f"buttons still alike: {labels}"
        assert "WP22 · GEPS Tracks" in labels, labels
        assert "WP22 · EPS Tracks" in labels, labels
        assert "WP22 · JTWC Cone Forecast" in labels, labels
        assert "EP11 · Model Track Guidance" in labels, labels
    finally:
        card.deleteLater()


def test_a_page_with_no_product_title_still_gets_a_label(tmp_path):
    """An older viewer on disk, or one whose title is still the template's
    family name, must not come back with a blank button."""
    card = frostbyte_gui.JobCard("old", closable=True)
    try:
        f = tmp_path / "WP222026_krovanh_geps_tracks_20260905_065721.html"
        f.write_text("<html><head><title>FrostByte — Interactive Track Map"
                     "</title></head></html>", encoding="utf-8")
        card.add_interactive([str(f)], lambda _p: None)
        label = _web_buttons(card)[0].text()
        assert label.strip() not in ("\U0001f310", "\U0001f310 "), label
        # elided from the FRONT, so the product half survives
        assert "geps tracks" in label.lower(), label
    finally:
        card.deleteLater()


# ---------------------------------------------------------------------------
# Keeping a preview
#
# BUG 3. With preview-first on, a render lives in the scratch until 💾 Save
# copies it into the output tree — and the sweep deletes whatever is still in
# the scratch after PREVIEW_KEEP_DAYS. _keep_preview copied the image and only
# the image, so a saved product's interactive copy expired three days later
# while its button was still on screen offering to open it.
# ---------------------------------------------------------------------------
def _scratch_and_out(tmp_path, monkeypatch):
    scratch, out = tmp_path / "scratch", tmp_path / "out"
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(scratch))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(out))
    d = scratch / "skewt" / "20260817"
    d.mkdir(parents=True)
    return d, out / "skewt" / "20260817"


def _keep(path):
    return frostbyte_gui.WeatherLauncherApp._keep_preview(str(path))


def test_saving_a_render_carries_its_interactive_copy(tmp_path, monkeypatch):
    """Bug 3. Both halves of the product land in the same output folder, and
    the return value is still the file that was asked for — Folder and ✓ Saved
    key off it."""
    src, dst = _scratch_and_out(tmp_path, monkeypatch)
    (src / "skewt_KFFC_12Z.png").write_bytes(b"png")
    (src / "skewt_KFFC_12Z.html").write_text("<html></html>", encoding="utf-8")

    kept = _keep(src / "skewt_KFFC_12Z.png")

    assert kept == str(dst / "skewt_KFFC_12Z.png")
    assert os.path.exists(kept)
    assert (dst / "skewt_KFFC_12Z.html").exists()


def test_a_product_without_a_viewer_saves_exactly_as_before(tmp_path, monkeypatch):
    """Most products write no HTML at all; looking for one must not become a
    reason a plain save fails, and must not invent a file."""
    src, dst = _scratch_and_out(tmp_path, monkeypatch)
    (src / "surface_conus.png").write_bytes(b"png")

    kept = _keep(src / "surface_conus.png")

    assert os.path.exists(kept)
    assert not (dst / "surface_conus.html").exists()


def test_keeping_the_viewer_itself_is_not_a_copy_onto_itself(tmp_path, monkeypatch):
    """The same-stem sidecar of an .html IS that .html. Without the guard this
    is shutil.SameFileError, which would surface as 'could not save'."""
    src, dst = _scratch_and_out(tmp_path, monkeypatch)
    (src / "gefs_plume_KATL.html").write_text("<html></html>", encoding="utf-8")

    kept = _keep(src / "gefs_plume_KATL.html")

    assert kept == str(dst / "gefs_plume_KATL.html")
    assert os.path.exists(kept)


def test_an_animation_still_comes_across_as_a_whole_folder(tmp_path, monkeypatch):
    """The animation branch hands in a DIRECTORY (the MP4 lives inside it), so
    the sidecar lookup must not run against it."""
    src, dst = _scratch_and_out(tmp_path, monkeypatch)
    frames = src / "anim_conus"
    frames.mkdir()
    (frames / "f000.png").write_bytes(b"png")
    (frames / "movie.mp4").write_bytes(b"mp4")

    kept = _keep(frames)

    assert kept == str(dst / "anim_conus")
    assert (dst / "anim_conus" / "movie.mp4").exists()

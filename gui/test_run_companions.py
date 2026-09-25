"""What rides along when you 💾 Save a previewed map.

With preview-first on, a render lives in the scratch until Save copies it into
the output tree, and the sweep deletes whatever is still in the scratch after
PREVIEW_KEEP_DAYS. A run writes more than the one file the deck shows, so
saving only that file quietly expired the rest three days later:

  * the DATED TWIN — products save a stable copy every run overwrites and a
    timestamped copy under the dated folder; only the stable path gets printed,
    so the archive half was the half being lost
  * the STAMPED SET — city_discussion writes cards, text, draft JSON and post
    pack under one run stamp, and only the cards are slides
  * the GEOREF SIDECAR — <png>.geo.json, which click-to-inspect and GIS export
    both gate on

_run_companions works these out from the scratch layout alone. These tests
build that layout the way the real products do.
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

import pytest

import frostbyte_gui

_COMPANIONS = frostbyte_gui.WeatherLauncherApp._run_companions
_KEEP = frostbyte_gui.WeatherLauncherApp._keep_preview

# Well inside PREVIEW_TWIN_WINDOW of each other: both halves of a dual-save go
# down back-to-back inside one save call.
_RUN_T = 1_760_000_000.0


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """The preview scratch and the output tree, both redirected. Same harness
    the other _keep_preview tests use."""
    root, out = tmp_path / "scratch", tmp_path / "out"
    root.mkdir()
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(root))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(out))
    return root, out


def _write(path, data=b"png-bytes", when=_RUN_T):
    """A file at `path` with a controlled mtime — the twin match is a time
    window, so every test has to say when its run happened."""
    path = str(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode) as f:
        f.write(data)
    os.utime(path, (when, when))
    return path


def _rels(src):
    """Just the output-relative paths _run_companions would carry."""
    return [rel for _src, rel in _COMPANIONS(str(src))]


# --- the dated twin --------------------------------------------------------
def test_the_dated_twin_is_carried_when_the_stems_agree(scratch):
    """The common shape: the WWA slices, the SPC outlooks, the forecast maps.
    ga_wwa_alerts.png at the product's top level, ga_wwa_alerts_<ts>.png under
    the dated folder."""
    root, _out = scratch
    stable = _write(root / "ga_wwa" / "ga_wwa_alerts.png")
    _write(root / "ga_wwa" / "20260819" / "ga_wwa_alerts_2026-08-19_061545.png")

    assert _rels(stable) == [
        os.path.join("ga_wwa", "20260819", "ga_wwa_alerts_2026-08-19_061545.png")]


def test_the_dated_twin_is_carried_when_the_stems_do_not(scratch):
    """The flagship state maps. The dated copy is <st>_hrrr_weather_<ts>.png and
    the stable one <st>_detailed_weather.png — that spelling is the archive's,
    going back years, so the matching has to give. Both halves come out of one
    buffer, so identical bytes written in the same moment identify the twin."""
    root, _out = scratch
    stable = _write(root / "state_maps" / "ga_detailed_weather.png", b"one-render")
    _write(root / "state_maps" / "20260819" /
           "ga_hrrr_weather_2026-08-19_061545.png", b"one-render")

    assert _rels(stable) == [
        os.path.join("state_maps", "20260819",
                     "ga_hrrr_weather_2026-08-19_061545.png")]


def test_a_same_sized_file_that_is_not_the_same_render_is_not_the_twin(scratch):
    """Size is the cheap filter, not the answer — the bytes are compared. Two
    maps of the same state at the same dpi land on the same size often enough
    that this is not hypothetical."""
    root, _out = scratch
    stable = _write(root / "state_maps" / "ga_detailed_weather.png", b"AAAAAAAAAA")
    _write(root / "state_maps" / "20260819" /
           "ga_severe_weather_2026-08-19_061545.png", b"BBBBBBBBBB")

    assert _rels(stable) == []


def test_the_name_match_wins_over_a_content_lookalike(scratch):
    """A product that stamps its own stem says so outright; the content pass is
    the fallback for the ones that do not, and must not outvote it."""
    root, _out = scratch
    stable = _write(root / "p" / "map.png", b"same-bytes")
    _write(root / "p" / "20260819" / "map_2026-08-19_061545.png", b"different")
    _write(root / "p" / "20260819" / "other_2026-08-19_061545.png", b"same-bytes")

    assert _rels(stable) == [
        os.path.join("p", "20260819", "map_2026-08-19_061545.png")]


def test_yesterdays_leftover_twin_is_not_carried_in_place_of_todays(scratch):
    """The time window's whole job. The two halves go down back-to-back inside
    one save call, so anything written a run ago is a different run — and
    carrying it would file yesterday's picture as today's."""
    root, _out = scratch
    stable = _write(root / "ga_wwa" / "ga_wwa_alerts.png")
    _write(root / "ga_wwa" / "20260818" / "ga_wwa_alerts_2026-08-18_061545.png",
           when=_RUN_T - 86_400)

    assert _rels(stable) == []


def test_the_newest_twin_wins_when_a_run_was_reissued(scratch):
    """Two stamped copies inside the window: the reissue is the one the stable
    copy currently holds."""
    root, _out = scratch
    stable = _write(root / "ga_wwa" / "ga_wwa_alerts.png")
    _write(root / "ga_wwa" / "20260819" / "ga_wwa_alerts_2026-08-19_061545.png",
           when=_RUN_T - 300)
    _write(root / "ga_wwa" / "20260819" / "ga_wwa_alerts_2026-08-19_062012.png",
           when=_RUN_T)

    assert _rels(stable) == [
        os.path.join("ga_wwa", "20260819",
                     "ga_wwa_alerts_2026-08-19_062012.png")]


def test_a_file_already_in_a_dated_folder_has_no_twin_to_look_for(scratch):
    """It is already where it belongs. Only the stable copy at the product's
    top level has an archive half somewhere else."""
    root, _out = scratch
    dated = _write(root / "skewt" / "20260819" / "skewt_KFFC_12Z.png")
    _write(root / "skewt" / "skewt_KFFC_12Z.png")

    assert _rels(dated) == []


def test_a_twin_of_a_different_kind_of_file_is_not_a_twin(scratch):
    """The extension has to match: a .mp4 loop sharing the stem is not the
    still's archive copy."""
    root, _out = scratch
    stable = _write(root / "p" / "radar.png")
    _write(root / "p" / "20260819" / "radar_2026-08-19_061545.mp4")

    assert _rels(stable) == []


# --- the run stamp itself --------------------------------------------------
@pytest.mark.parametrize("stem, hit", [
    ("ga_wwa_alerts_2026-08-19_061545", True),    # save_frostbyte_figure
    ("citydisc_atlanta_20260819_101935", True),   # city_discussion
    ("astro_sunmoon_20260810_0045", False),       # a plain date + HHMM, not a stamp
    ("gfs_500mb_20260810", False),                # a plain date
    ("nothing_here", False),
])
def test_what_counts_as_a_run_stamp(stem, hit):
    """Anchored on both sides so a date in a name is not mistaken for a run
    stamp — astro's _20260810_0045 is a date and a time, four digits not six,
    and reading it as a stamp would rope in every other astro file that day."""
    assert bool(frostbyte_gui.PREVIEW_RUN_STAMP.search(stem)) is hit


# --- the georef sidecar ----------------------------------------------------
def test_the_georef_sidecar_rides_along(scratch):
    """Appended to the whole filename, not the stem, so the .html rule in
    _keep_preview walks straight past it. Click-to-inspect and GIS export both
    gate on it being there, so a kept map went dead to both without it."""
    root, _out = scratch
    png = _write(root / "p" / "20260819" / "map.png")
    _write(root / "p" / "20260819" / "map.png.geo.json", '{"crs":"EPSG:4326"}')

    assert _rels(png) == [os.path.join("p", "20260819", "map.png.geo.json")]


def test_the_twin_brings_its_own_sidecar(scratch):
    """The archive copy is georeferenced too, and it is the copy you come back
    to weeks later — the one that most needs to still work."""
    root, _out = scratch
    stable = _write(root / "p" / "map.png")
    twin = _write(root / "p" / "20260819" / "map_2026-08-19_061545.png")
    _write(twin + ".geo.json", "{}")

    assert _rels(stable) == [
        os.path.join("p", "20260819", "map_2026-08-19_061545.png"),
        os.path.join("p", "20260819", "map_2026-08-19_061545.png.geo.json")]


# --- the stamped set -------------------------------------------------------
def test_a_stamped_run_carries_the_rest_of_its_set(scratch):
    """city_discussion writes one run under a single stamp: the two cards, the
    editable text, the draft JSON, the post pack. Only the cards are slides, so
    the text half was being lost — and the draft JSON is what re-renders a card
    without paying for another model run."""
    root, _out = scratch
    d = root / "city_discussion" / "20260819"
    card = _write(d / "atlanta_card_20260819_101935.png")
    _write(d / "atlanta_card2_20260819_101935.png")
    _write(d / "atlanta_20260819_101935.txt", "discussion text")
    _write(d / "atlanta_draft_20260819_101935.json", "{}")
    _write(d / "atlanta_post_20260819_101935.zip")
    _write(d / "atlanta_card_20260819_094500.png")   # an earlier run: not ours

    got = _rels(card)
    assert os.path.join("city_discussion", "20260819",
                        "atlanta_card_20260819_094500.png") not in got
    assert sorted(os.path.basename(p) for p in got) == [
        "atlanta_20260819_101935.txt",
        "atlanta_card2_20260819_101935.png",
        "atlanta_draft_20260819_101935.json",
        "atlanta_post_20260819_101935.zip",
    ]


def test_a_file_is_never_listed_as_its_own_companion(scratch):
    root, _out = scratch
    d = root / "city_discussion" / "20260819"
    card = _write(d / "atlanta_card_20260819_101935.png")
    assert _rels(card) == []


def test_a_sidecar_answering_two_rules_is_carried_once(scratch):
    """A georef sidecar carrying its image's run stamp matches both the stamped
    set and the sidecar rule; the caller should hear about it once."""
    root, _out = scratch
    png = _write(root / "p" / "20260819" / "map_20260819_101935.png")
    _write(root / "p" / "20260819" / "map_20260819_101935.png.geo.json", "{}")

    got = _rels(png)
    assert len(got) == len(set(got)) == 1


# --- best effort -----------------------------------------------------------
@pytest.mark.parametrize("name", ["gone.png", "no/such/dir/x.png"])
def test_a_file_that_is_not_there_yields_nothing_rather_than_raising(scratch, name):
    """Best-effort throughout: the file the caller asked to keep is already
    kept by the time this runs, and nothing here may turn a good save into an
    error."""
    root, _out = scratch
    assert _COMPANIONS(str(root / name)) == []


# --- through 💾 Save --------------------------------------------------------
def test_saving_a_state_map_lands_both_halves_in_the_output_tree(scratch):
    """End to end, the shape that started this: every state map dual-saves, so
    the whole family had quietly stopped keeping history."""
    root, out = scratch
    stable = _write(root / "state_maps" / "ga_detailed_weather.png", b"one-render")
    _write(root / "state_maps" / "20260819" /
           "ga_hrrr_weather_2026-08-19_061545.png", b"one-render")

    kept = _KEEP(stable)

    # The return value is still the file that was asked for -- ✓ Saved and the
    # Folder button key off it.
    assert kept == str(out / "state_maps" / "ga_detailed_weather.png")
    assert os.path.exists(kept)
    archived = out / "state_maps" / "20260819" / "ga_hrrr_weather_2026-08-19_061545.png"
    assert archived.exists(), "the archive copy was left for the sweep to delete"
    assert archived.read_bytes() == b"one-render"


def test_saving_carries_the_sidecar_and_the_interactive_copy_together(scratch):
    root, out = scratch
    d = root / "skewt" / "20260819"
    png = _write(d / "skewt_KFFC_12Z.png")
    _write(d / "skewt_KFFC_12Z.html", "<html></html>")
    _write(d / "skewt_KFFC_12Z.png.geo.json", "{}")

    _KEEP(png)

    kept_dir = out / "skewt" / "20260819"
    assert (kept_dir / "skewt_KFFC_12Z.html").exists()
    assert (kept_dir / "skewt_KFFC_12Z.png.geo.json").exists()


def _count_copies(monkeypatch):
    """Every destination shutil.copy2 is asked to write, in order.

    Counted rather than inspected: copy2 preserves both mtime and the
    destination inode, so a re-copy of unchanged bytes is invisible in the
    file's own stat — the first version of this test compared (st_ino,
    st_mtime) and passed whether or not the skip fired."""
    seen = []
    real = frostbyte_gui.shutil.copy2

    def _spy(src, dst, *a, **k):
        seen.append(os.path.basename(str(dst)))
        return real(src, dst, *a, **k)

    monkeypatch.setattr(frostbyte_gui.shutil, "copy2", _spy)
    return seen


def test_a_companion_already_saved_by_a_sibling_slide_is_not_recopied(
        scratch, monkeypatch):
    """One run's two cards are two slides, and saving both walks the same set
    twice. The second pass must not redo the first pass's work."""
    root, out = scratch
    d = root / "city_discussion" / "20260819"
    card1 = _write(d / "atlanta_card_20260819_101935.png")
    card2 = _write(d / "atlanta_card2_20260819_101935.png")
    _write(d / "atlanta_20260819_101935.txt", "discussion text")
    seen = _count_copies(monkeypatch)

    _KEEP(card1)
    _KEEP(card2)

    text_out = out / "city_discussion" / "20260819" / "atlanta_20260819_101935.txt"
    assert text_out.exists()
    assert seen.count("atlanta_20260819_101935.txt") == 1


def test_a_companion_that_changed_since_the_last_save_is_copied_again(
        scratch, monkeypatch):
    """The other side of the same guard. The skip is keyed on size and mtime,
    so a rerun that rewrote the text under the same stamp still lands — a stale
    output copy would be worse than a redundant one."""
    root, out = scratch
    d = root / "city_discussion" / "20260819"
    card1 = _write(d / "atlanta_card_20260819_101935.png")
    card2 = _write(d / "atlanta_card2_20260819_101935.png")
    txt = d / "atlanta_20260819_101935.txt"
    _write(txt, "first draft")
    seen = _count_copies(monkeypatch)

    _KEEP(card1)
    _write(txt, "a longer second draft", when=_RUN_T + 5)
    _KEEP(card2)

    assert seen.count("atlanta_20260819_101935.txt") == 2
    kept = out / "city_discussion" / "20260819" / "atlanta_20260819_101935.txt"
    assert kept.read_text() == "a longer second draft"


def test_a_companion_that_will_not_copy_does_not_fail_the_save(scratch, monkeypatch):
    """The file the caller asked for is already kept by then, so a companion
    that cannot be written must not surface as an error dialog."""
    root, out = scratch
    stable = _write(root / "ga_wwa" / "ga_wwa_alerts.png")
    _write(root / "ga_wwa" / "20260819" / "ga_wwa_alerts_2026-08-19_061545.png")

    real = frostbyte_gui.shutil.copy2

    def _boom(src, dst, *a, **k):
        if "20260819" in str(dst):
            raise OSError(13, "Permission denied")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(frostbyte_gui.shutil, "copy2", _boom)

    kept = _KEEP(stable)
    assert kept == str(out / "ga_wwa" / "ga_wwa_alerts.png")
    assert os.path.exists(kept)

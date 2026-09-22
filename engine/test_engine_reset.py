"""weather_maps.reset_engine: one process, many regions, no bleed.

THE BUG THIS PINS, and why it is worth a test module of its own.

Every regional adapter works by REACHING INTO weather_maps and replacing its
fetchers and overlay hooks -- RAP becomes GFS, the interstate layer becomes a
no-op, the city list becomes theirs, the coastlines go cyan. That was safe for
as long as one process drew one region, which was true when each product ran as
its own subprocess.

It stopped being true. Interactive mode renders in-process, and the map window
renders EVERY tab in-process, so one session routinely goes

    Atlantic -> CONUS -> Hawaii -> CONUS

through this single module. Before reset_engine, that second CONUS chart came
out fetching GFS instead of RAP, labeled with Atlantic cities, drawn in cyan,
with no interstates, framed on the Hawaii box -- and titled CONUS.

That is the worst failure mode available: nothing raises, nothing is blank, and
the chart is confidently wrong. A forecaster reading it has no signal at all.
So the invariant gets a test, and the test asserts on the FULL hook set rather
than on a sample -- the next adapter to reach in for a hook nobody listed is
exactly how this comes back.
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
import pytest

import weather_maps as wm


def _snapshot():
    """Every engine global reset_engine is responsible for, plus the extent."""
    snap = {k: getattr(wm, k) for k in wm._ENGINE_DEFAULTS}
    snap["EXTENT"] = list(wm.EXTENT)
    snap["SECTOR_KEY"] = wm.SECTOR_KEY
    snap["SECTOR_LABEL"] = wm.SECTOR_LABEL
    snap["_absent"] = {k: hasattr(wm, k) for k in wm._ENGINE_ABSENT}
    return snap


# Captured at import, before any test has had a chance to contaminate it. This
# module must be the reference for "as shipped", so it reads the engine first.
PRISTINE = _snapshot()


@pytest.fixture(autouse=True)
def clean():
    """Leave the engine as we found it whatever a test did to it — the other
    test modules in the run share this process and this module's whole job is
    dirtying it."""
    yield
    wm.reset_engine()


def test_the_reset_list_is_not_quietly_empty():
    """A typo in _ENGINE_HOOKS would make every test below pass vacuously."""
    assert len(wm._ENGINE_DEFAULTS) >= 20
    assert "fetch_upper_air_model" in wm._ENGINE_DEFAULTS
    assert "COAST_COLOR" in wm._ENGINE_DEFAULTS


def test_a_sector_is_undone():
    wm.apply_sector("se")
    assert wm.EXTENT != PRISTINE["EXTENT"]
    assert wm.SECTOR_LABEL == "Southeast"
    wm.reset_engine()
    assert wm.EXTENT == PRISTINE["EXTENT"]
    assert wm.SECTOR_KEY is None and wm.SECTOR_LABEL is None


def test_apply_sector_keeps_the_same_list_object():
    """The adapters do `wm.EXTENT[:] = ...` and hold that list. If this module
    REBOUND the name instead of mutating it, the two would drift apart and the
    adapter would be reading a box nothing draws."""
    ref = wm.EXTENT
    wm.apply_sector("nw")
    assert wm.EXTENT is ref
    wm.reset_engine()
    assert wm.EXTENT is ref


def test_the_side_crop_survives_a_reset():
    """POST_SAVE_HOOK looks like sector state, but the engine SHIPS with
    _crop_sides installed. Clearing it to None on reset would silently turn the
    side-crop off for every plain CONUS run."""
    wm.reset_engine()
    assert wm.POST_SAVE_HOOK is PRISTINE["POST_SAVE_HOOK"]
    assert wm.POST_SAVE_HOOK is not None


@pytest.mark.parametrize("mod_name,setup", [
    ("atl_weather_maps",        lambda m: m._apply_region_patches()),
    ("epac_weather_maps",       lambda m: m._apply_region_patches()),
    ("cpac_weather_maps",       lambda m: m._apply_region_patches()),
    ("eu_weather_maps",         lambda m: m._apply_region_patches()),
    ("mideast_weather_maps",    lambda m: m._apply_region_patches()),
    ("weather_maps_wpac",       lambda m: m._apply_region_patches()),
    ("au_weather_maps",         lambda m: m._apply_region_patches("AU")),
    ("arctic_weather_maps",     lambda m: m._apply_region_patches("GR")),
    ("antarctica_weather_maps", lambda m: m._apply_region_patches("AP")),
])
def test_every_adapter_is_fully_undone(mod_name, setup):
    """One adapter at a time: it re-points the engine, and reset puts every
    single hook back. Parametrized per adapter so a failure names the one that
    reached for something the reset list does not carry."""
    mod = pytest.importorskip(mod_name)
    setup(mod)
    assert wm.fetch_upper_air_model.__module__ == mod_name, \
        f"{mod_name} did not actually re-point the engine — test is vacuous"
    wm.reset_engine()
    now = _snapshot()
    for key, was in PRISTINE.items():
        assert now[key] == was or now[key] is was, f"{mod_name} left {key} dirty"


def test_the_us_adapter_is_fully_undone():
    us = pytest.importorskip("us_weather_maps")
    for sector in ("hawaii", "alaska", "prcarib", "us"):
        us.apply_sector(sector)
        us._apply_region_patches()
        assert wm.EXTENT == list(us.US_SECTORS[sector][1])
    wm.reset_engine()
    now = _snapshot()
    for key, was in PRISTINE.items():
        assert now[key] == was or now[key] is was, f"us left {key} dirty"


def test_the_whole_window_session_leaves_nothing_behind():
    """The real flow, all of it: flip through five regions and come back."""
    atl = pytest.importorskip("atl_weather_maps")
    me = pytest.importorskip("mideast_weather_maps")
    au = pytest.importorskip("au_weather_maps")
    us = pytest.importorskip("us_weather_maps")

    atl._apply_region_patches()
    me._apply_region_patches()
    au._apply_region_patches("AU")
    us.apply_sector("hawaii"); us._apply_region_patches()
    wm.apply_sector("se")
    # ...and what a forecast_maps run leaves behind: a name this module never
    # defined, whose reader falls back to 'GFS' when it is absent.
    wm._UA_BASE_TAG = "HRRR"

    wm.reset_engine()
    now = _snapshot()
    dirty = [k for k, was in PRISTINE.items()
             if not (now[k] == was or now[k] is was)]
    assert not dirty, f"still dirty after a full session: {dirty}"
    assert not hasattr(wm, "_UA_BASE_TAG")


def test_an_added_hook_is_deleted_not_just_left():
    """_UA_BASE_TAG has no import-time value to restore, so 'restore' means
    remove. Leaving it would label the next region's GFS chart with the
    previous run's model."""
    assert "_UA_BASE_TAG" in wm._ENGINE_ABSENT
    wm._UA_BASE_TAG = "NAM 3km"
    wm.reset_engine()
    assert not hasattr(wm, "_UA_BASE_TAG")


def test_reset_is_idempotent():
    wm.reset_engine()
    once = _snapshot()
    wm.reset_engine()
    wm.reset_engine()
    assert _snapshot() == once

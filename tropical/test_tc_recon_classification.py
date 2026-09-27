"""NHC's CurrentStorms.json classification codes, spelled out.

NHC's JSON reference defines PTC as a post-tropical cyclone (or remnants) and
PC as a potential tropical cyclone. tc_recon had the two swapped, so Gonzalo
AL072026's final advisory (classification "PTC") re-titled the recon readout
"Potential Tropical Cyclone Gonzalo". Pinned here, plus the storm globe's
post-tropical set agreeing on which code is which. No network."""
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
import tc_recon  # noqa: E402


def test_ptc_is_post_tropical_and_pc_is_potential():
    assert tc_recon._CLASSIFICATION_LONG["PTC"] == "Post-Tropical Cyclone"
    assert tc_recon._CLASSIFICATION_LONG["PC"] == "Potential Tropical Cyclone"


def test_gonzalos_final_advisory_reads_post_tropical(monkeypatch):
    feed = {"activeStorms": [
        {"id": "al072026", "name": "Gonzalo", "classification": "PTC"},
        {"id": "al082026", "name": "Eight", "classification": "PC"},
    ]}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return feed

    monkeypatch.setattr(tc_recon.requests, "get", lambda *a, **k: _Resp())
    names = tc_recon.fetch_current_storm_names()
    assert names["AL07"] == "Post-Tropical Cyclone Gonzalo"
    assert names["AL08"] == "Potential Tropical Cyclone Eight"


def test_storm_globe_agrees_on_which_code_is_post_tropical():
    import fb_storm_globe
    assert "PTC" in fb_storm_globe.POST_TROP_CLS
    assert "PC" not in fb_storm_globe.POST_TROP_CLS

"""tc_discussion's image reads obey the engine the run was pinned to.

Three failures seen on EP172026 (Polo) on 2026-09-22, all silent:
  1. `--engine local` reached only the prose call; the microwave and infrared
     reads resolved on their own and went to Anthropic anyway.
  2. When that call failed, the narration blamed the satellite ("no recent
     enough microwave pass") for what was an AI failure.
  3. The prose called a 140 kt hurricane "Category 4": the prompt asked for a
     Saffir-Simpson category without pointing at the one the payload computed.

Offline and instant: no network, no model.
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
import logging

from PIL import Image

import fb_llm
import fb_slider
import tc_discussion as td

logging.disable(logging.CRITICAL)


def _pin(monkeypatch, local_vision, claude):
    monkeypatch.setattr(fb_llm, "have_local_vision", lambda: local_vision)
    monkeypatch.setattr(fb_llm, "have_claude", lambda: claude)
    monkeypatch.setattr(fb_llm, "available",
                        lambda task="text": local_vision or claude)


def test_prompt_pins_the_computed_category():
    assert "current_from_advisory.category" in td._SYS
    assert td.category(140, "EP") == "category 5 hurricane"
    assert td.category(136, "EP") == "category 4 hurricane"


def test_vision_ok_follows_the_pin(monkeypatch):
    _pin(monkeypatch, local_vision=False, claude=True)
    assert td._vision_ok("local") is False, "a local pin must not borrow Claude"
    assert td._vision_ok("claude") is True
    assert td._vision_ok(None) is True
    _pin(monkeypatch, local_vision=True, claude=False)
    assert td._vision_ok("local") is True
    assert td._vision_ok("claude") is False


def test_local_pin_without_vision_never_calls_out(monkeypatch):
    _pin(monkeypatch, local_vision=False, claude=True)

    def _boom(*a, **k):
        raise AssertionError("an AI call was made under a local pin")
    monkeypatch.setattr(fb_llm, "complete", _boom)
    assert td.microwave_structure("EP172026", backend="local") is None
    assert td.infrared_structure("EP172026", lat=14.5, lon=-101.5,
                                 backend="local") is None


def test_infrared_hands_the_pin_to_the_ai_call(monkeypatch):
    _pin(monkeypatch, local_vision=True, claude=False)
    frame = {"image": Image.new("RGB", (64, 64)), "product": "band_13",
             "product_date": "2026-09-22T12:00:00", "platform": "goes-19",
             "label": "GOES-19 (East)", "age_hours": 0.4}
    monkeypatch.setattr(fb_slider, "storm_frames",
                        lambda *a, **k: [dict(frame)])
    import sat_tcweb
    monkeypatch.setattr(sat_tcweb, "resolve_storm", lambda sid: None)
    seen = {}

    def _complete(**kw):
        seen.update(kw)
        return {"data": {"pattern": "CDO"}, "engine": "test"}
    monkeypatch.setattr(fb_llm, "complete", _complete)
    out = td.infrared_structure("EP172026", lat=14.5, lon=-101.5,
                                backend="local")
    assert out is not None and seen.get("backend") == "local"
    assert seen.get("images"), "the frames must reach the AI call"


def test_skip_reason_names_the_real_cause(monkeypatch):
    _pin(monkeypatch, local_vision=False, claude=False)
    monkeypatch.setattr(fb_llm, "unavailable_reason",
                        lambda task="text": "no vision engine installed")
    assert "no vision engine" in td._skip_reason("no pass", "local")

    _pin(monkeypatch, local_vision=True, claude=False)
    fb_llm.clear_last_error()
    assert td._skip_reason("no recent pass", "local") == \
        "skipped — no recent pass"
    fb_llm._fail("Anthropic rejected the API key (401)")
    assert "401" in td._skip_reason("no recent pass", "local")
    fb_llm.clear_last_error()


def test_nrl_rate_limit_page_is_retried(monkeypatch):
    """NRL answers a query burst with 200 + an HTML 'Request Rejected' page.
    One retry after a pause gets the data; unretried, the discussion lost its
    freshest microwave pass to the rate limiter."""
    import sat_tcweb
    monkeypatch.setattr(sat_tcweb, "REJECT_BACKOFF_S", 0)

    class _R:
        def __init__(self, body):
            self.body = body

        def raise_for_status(self):
            pass

        def json(self):
            import json
            return json.loads(self.body)

    class _S:
        def __init__(self, bodies):
            self.bodies, self.n = list(bodies), 0

        def get(self, *a, **k):
            self.n += 1
            return _R(self.bodies.pop(0))

    s = _S(["<html>Request Rejected</html>", '{"products": []}'])
    assert sat_tcweb._get_json("u", session=s) == {"products": []} and s.n == 2
    s = _S(["<html>Request Rejected</html>"] * 2)
    try:
        sat_tcweb._get_json("u", session=s)
        raise AssertionError("a persistent rejection must still fail")
    except ValueError:
        pass


def _fake_tcweb(passes):
    """A tcweb stand-in serving `passes` [(product, sensor, platform, hours_ago,
    coverage)] newest-first per product, the way latest_product pages them."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    recs = [{'product': p, 'sensor': sn, 'platform': pl, 'coverage': cov,
             'product_date': (now - timedelta(hours=h)).isoformat()}
            for p, sn, pl, h, cov in passes]

    class _T:
        @staticmethod
        def latest_product(tid, prod, platform=None, offset=0, **k):
            mine = sorted((r for r in recs if r['product'] == prod
                           and (platform is None or r['platform'] == platform)),
                          key=lambda r: r['product_date'], reverse=True)
            return dict(mine[offset]) if offset < len(mine) else None
    return _T


def test_microwave_pair_never_mixes_imager_and_sounder():
    # EP172026 at 12:40Z on 2026-09-22, as NRL listed it.
    tcw = _fake_tcweb([
        ('89V', 'atms', 'npp', 4.0, 100),          # coarse sounder, newest
        ('color89', 'gmi', 'GPM', 6.8, 72),        # the one showing the eye
        ('color37', 'gmi', 'GPM', 6.8, 72),
        ('color89', 'mwi', 'wsfm', 11.3, 24),      # its only partner: clipped
        ('color91', 'ssmis', 'F16', 11.2, 73),
        ('color91', 'ssmis', 'F17', 11.7, 55),
        ('color91', 'ssmis', 'F18', 14.0, 95),     # a clean pair, 4.4 h older
        ('89V', 'atms', 'noaa-21', 15.5, 16),
    ])
    recs, age, gap = td._mw_pick(tcw, 'ep172026', 18)
    kinds = [(r['product'], r['sensor']) for r in recs]
    assert kinds == [('color89', 'gmi'), ('color37', 'gmi')], kinds
    assert gap is None and round(age, 1) == 6.8


def test_a_clean_pair_close_to_the_freshest_still_wins():
    tcw = _fake_tcweb([('color89', 'gmi', 'GPM', 3.0, 90),
                       ('color91', 'ssmis', 'F16', 4.0, 95),
                       ('color91', 'ssmis', 'F18', 6.0, 95)])
    recs, age, gap = td._mw_pick(tcw, 'ep172026', 18)
    assert [r['platform'] for r in recs] == ['F18', 'F16'] and round(gap) == 2


def test_lone_imager_and_sounder_are_not_paired():
    tcw = _fake_tcweb([('89V', 'atms', 'npp', 2.0, 100),
                       ('color89', 'gmi', 'GPM', 5.0, 100)])
    recs, _age, gap = td._mw_pick(tcw, 'ep172026', 18)
    assert gap is None and len({r['sensor'] for r in recs}) == 1, \
        [(r['product'], r['sensor']) for r in recs]


def _two_sources(monkeypatch, slider_age, nrl_age):
    """SLIDER and NRL both holding a frame of the given ages; returns the dict
    that records which one the vision call was handed."""
    import sat_tcweb
    _pin(monkeypatch, local_vision=True, claude=False)
    fr = {"image": Image.new("RGB", (64, 64)), "product": "band_13",
          "product_date": "2026-09-22T09:40:00", "platform": "goes-19",
          "label": "GOES-19 (East)", "age_hours": slider_age}
    monkeypatch.setattr(fb_slider, "storm_frames", lambda *a, **k: [dict(fr)])
    monkeypatch.setattr(sat_tcweb, "resolve_storm",
                        lambda sid: {"id": "ep172026", "name": "POLO"})
    rec = {"product": "IR-BD", "platform": "goes-18",
           "product_date": "2026-09-22T12:10:00", "product_url": "x"}
    monkeypatch.setattr(td, "_geo_pair", lambda tcw, tid, m: ([rec], nrl_age,
                                                              None))
    monkeypatch.setattr(sat_tcweb, "latest_product", lambda *a, **k: None)
    monkeypatch.setattr(sat_tcweb, "download_image",
                        lambda r, timeout=25: Image.new("RGB", (64, 64)))
    seen = {}

    def _complete(**kw):
        seen.update(kw)
        return {"data": {}, "engine": "test"}
    monkeypatch.setattr(fb_llm, "complete", _complete)
    out = td.infrared_structure("EP172026", lat=14.5, lon=-101.5,
                                backend="local")
    return out


def test_fresher_nrl_crop_beats_stale_slider(monkeypatch):
    # 2026-09-22: NOAA's GOES feed froze at 09:40Z; NRL had 12:10Z.
    out = _two_sources(monkeypatch, slider_age=1.9, nrl_age=0.5)
    assert "NRL" in out["imagery_source"], out["imagery_source"]


def test_fresher_slider_beats_lagging_nrl(monkeypatch):
    # 2026-08-05, WP122026: NRL's republish ran 4.9 h behind.
    out = _two_sources(monkeypatch, slider_age=0.5, nrl_age=4.9)
    assert "SLIDER" in out["imagery_source"], out["imagery_source"]


def test_slider_takes_a_tie(monkeypatch):
    out = _two_sources(monkeypatch, slider_age=0.6, nrl_age=0.5)
    assert "SLIDER" in out["imagery_source"]


def test_card_credits_the_image_reader():
    """The writer and the reader are different models; the card names both,
    and names no reader when no image read ran."""
    disc = {"engine": "Local (Qwen3-30B-A3B-Instruct)"}
    data = {"microwave_structure": {"engine": "Local (Gemma-4-26B-A4B-it)"},
            "infrared_structure": {"engine": "Local (Gemma-4-26B-A4B-it)"}}
    assert td.engines(data, disc) == (
        "text: Local (Qwen3-30B-A3B-Instruct)  ·  "
        "imagery: Local (Gemma-4-26B-A4B-it)")
    assert td.engines({"microwave_structure": None}, disc) == \
        "text: Local (Qwen3-30B-A3B-Instruct)"
    disc["human_edited"] = True
    assert "EDITED BY HUMAN" in td.engines(data, disc)

"""fb_gpu: the one-time check that lets the maps use the graphics card.

The probe itself needs a real display (it exists to catch a hand-off to the
WINDOW failing) and runs on Evan's desk, not here. What runs here is the
decision every launch makes before QtWebEngine loads: which flags, off which
saved verdict, and when to ask again."""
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

import json
import os
import threading
import time

import pytest

import fb_gpu

_real_open = open


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    # conftest's suite-wide FROSTBYTE_CONFIG_DIR outranks XDG_CONFIG_HOME;
    # this fixture wants the XDG road, so it takes the override off.
    monkeypatch.delenv("FROSTBYTE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("QT_QPA_PLATFORM", "xcb")
    monkeypatch.setenv("DISPLAY", ":0")
    d = tmp_path / "frostbyte"
    d.mkdir()
    return d


def _verdict(cfg, ok, fp=None):
    (cfg / fb_gpu.VERDICT_FILE).write_text(json.dumps(
        {"fingerprint": fp or fb_gpu.fingerprint(), "ok": ok}))


def _setting(cfg, mode):
    (cfg / "settings.json").write_text(json.dumps({fb_gpu.SETTING_KEY: mode}))


def test_a_machine_never_checked_stays_in_software_and_asks(cfg):
    assert fb_gpu.verdict() is None
    assert fb_gpu.chromium_flags() == fb_gpu.SAFE_FLAGS
    assert fb_gpu.needs_probe()


def test_a_passed_check_lets_the_gpu_draw(cfg):
    _verdict(cfg, True)
    assert fb_gpu.chromium_flags() == ""
    assert not fb_gpu.needs_probe()


def test_a_failed_check_keeps_software_and_does_not_ask_again(cfg):
    _verdict(cfg, False)
    assert fb_gpu.chromium_flags() == fb_gpu.SAFE_FLAGS
    assert not fb_gpu.needs_probe()


def test_a_driver_change_asks_again(cfg):
    _verdict(cfg, True, fp="some other driver")
    assert fb_gpu.verdict() is None
    assert fb_gpu.chromium_flags() == fb_gpu.SAFE_FLAGS
    assert fb_gpu.needs_probe()


@pytest.mark.parametrize("ok", [True, False])
def test_the_setting_overrides_the_check(cfg, ok):
    _verdict(cfg, ok)
    _setting(cfg, "on")
    assert fb_gpu.chromium_flags() == ""
    _setting(cfg, "off")
    assert fb_gpu.chromium_flags() == fb_gpu.SAFE_FLAGS
    assert not fb_gpu.needs_probe()


def test_an_offscreen_run_is_always_software_and_never_probes(cfg, monkeypatch):
    _verdict(cfg, True)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    assert fb_gpu.chromium_flags() == fb_gpu.SAFE_FLAGS
    (cfg / fb_gpu.VERDICT_FILE).unlink()
    assert not fb_gpu.needs_probe()
    assert fb_gpu.start_probe() is None


def test_no_display_is_software(cfg, monkeypatch):
    _verdict(cfg, True)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert fb_gpu.chromium_flags() == fb_gpu.SAFE_FLAGS


def test_a_garbled_setting_or_verdict_reads_as_auto_and_unasked(cfg):
    (cfg / "settings.json").write_text("{not json")
    (cfg / fb_gpu.VERDICT_FILE).write_text("{not json")
    assert fb_gpu.setting() == "auto"
    assert fb_gpu.verdict() is None
    assert fb_gpu.chromium_flags() == fb_gpu.SAFE_FLAGS


def test_the_launcher_asks_fb_gpu_before_webengine_loads():
    src = open(os.path.join(_fb_sources.ROOT, "frostbyte_gui.py"),
               encoding="utf-8").read()
    ask = src.index("_fb_gpu.chromium_flags()")
    assert ask < src.index("from PyQt6.QtWebEngineWidgets import"), (
        "the flags must be set before QtWebEngine is imported, or they do "
        "nothing")


def test_fingerprint_does_not_hang_on_a_stuck_device_read(cfg, monkeypatch):
    """This is what actually happened: fb_gpu's first real CI run hung for
    the full 900 s module timeout, reproducibly, running alone -- and every
    test in this file calls fingerprint() at least once. A `show()` callback
    stuck for one device file must not cost more than the bounded deadline,
    however many callers are waiting on it."""
    event = threading.Event()

    def hung_open(path, *a, **kw):
        if "/sys/class/drm" in str(path):
            event.wait(30)             # stands in for a device read that
            raise OSError("simulated")  # never returns on its own
        return _real_open(path, *a, **kw)

    monkeypatch.setattr(fb_gpu.glob, "glob",
                        lambda pat: ["/sys/class/drm/card0/device"]
                        if "drm" in pat else [])
    monkeypatch.setattr("builtins.open", hung_open)
    try:
        start = time.monotonic()
        fp = fb_gpu.fingerprint()
        elapsed = time.monotonic() - start
    finally:
        event.set()                    # release the stub read; a daemon
                                        # thread, so nothing needs it to stop
    assert elapsed < fb_gpu._FINGERPRINT_TIMEOUT_S + 2
    assert isinstance(fp, str) and fp


def test_the_gpu_road_skips_gbm_before_webengine_loads(monkeypatch):
    """0.5.5: the shipped Qt's GBM hand-off draws a blank widget on the
    RX 580; GBM off draws on the GPU. The launcher must set it before
    QtWebEngine is imported, and the probe must test the same road."""
    monkeypatch.delenv("QTWEBENGINE_FORCE_USE_GBM", raising=False)
    fb_gpu.apply_gpu_env()
    assert os.environ["QTWEBENGINE_FORCE_USE_GBM"] == "0"
    here = _fb_sources.ROOT
    src = open(os.path.join(here, "frostbyte_gui.py"), encoding="utf-8").read()
    assert (src.index("_fb_gpu.apply_gpu_env()")
            < src.index("from PyQt6.QtWebEngineWidgets import"))
    gpu = open(_fb_sources.source("fb_gpu"), encoding="utf-8").read()
    probe = gpu[gpu.index("def _probe"):]
    assert probe.index("apply_gpu_env()") < probe.index("QtWebEngineWidgets")


def test_a_verdict_belongs_to_one_runtime(cfg, monkeypatch):
    """The dev venv's verdict turned the GPU on in the shipped env (0.5.5)."""
    _verdict(cfg, True)
    assert fb_gpu.verdict() is True
    monkeypatch.setattr(fb_gpu.sys, "prefix", "/some/other/env")
    assert fb_gpu.verdict() is None


def test_a_symlinked_spelling_of_the_same_env_shares_its_verdict(
        cfg, tmp_path, monkeypatch):
    """Evan's tree is reached as /media/evan/Main/... -> /mnt/fast/...; a
    launch through one spelling must not read the other's verdict as
    "never asked" (that launch runs in software and re-probes)."""
    env = tmp_path / "env"
    env.mkdir()
    link = tmp_path / "link"
    link.symlink_to(env, target_is_directory=True)
    monkeypatch.setattr(fb_gpu.sys, "prefix", str(env))
    _verdict(cfg, True)
    monkeypatch.setattr(fb_gpu.sys, "prefix", str(link))
    assert fb_gpu.verdict() is True


@pytest.mark.parametrize("code", [0, 1])
def test_the_probe_leaves_without_the_interpreters_teardown(monkeypatch, code):
    """On Windows on ARM the probe timed out and then aborted in Qt6Core.dll
    during Python's shutdown (0xC0000409), leaving a crash in the Application
    log and no verdict. The verdict is on disk before the event loop ends, so
    the process exits at once with the probe's own answer."""
    left = []
    monkeypatch.setattr(fb_gpu, "_probe", lambda: code)
    monkeypatch.setattr(fb_gpu.os, "_exit", left.append)
    fb_gpu._probe_and_exit()
    assert left == [code]

"""May the embedded web views use the graphics card?

The app has run every QtWebEngine view with --disable-gpu since an AMD
(radeonsi, Polaris) machine showed the failure this module exists to catch:
the page renders in its own buffer and the hand-off to the window fails
("Failed to get native pixmap due to dma_buf acquisition failure"), so the
widget paints ONE FLAT COLOR. Chromium's own GPU blocklist does not know
about it -- the page believes it drew -- so the only way to learn whether a
machine has it is to draw something and look.

That is what this does, once per machine and driver:

* ``chromium_flags()`` runs before QtWebEngine is imported and answers from
  a saved verdict. No verdict yet means the safe answer, --disable-gpu.
* ``start_probe()`` is called by the launcher after boot. When the verdict is
  missing it runs ``python fb_gpu.py --probe`` in the background: a small
  frameless window, parked off-screen, draws a page of known colors with the
  GPU on, and the grab of the WIDGET (what the user would see, not what the
  page believes) decides. The verdict applies from the next launch, so a
  launch never waits on it.
* The verdict is keyed on the kernel, the GPU driver and the QtWebEngine
  version: an update to any of them asks again.

Settings > General carries the override: "auto" (the check), "on", "off".
An explicit QTWEBENGINE_CHROMIUM_FLAGS in the environment beats all three,
and an offscreen run (the test suites) is always software.

Measured 2026-09-21 on the RX 580 that once had the bug: the bug is gone on
kernel 7.0 / current Mesa, and a 300 mb globe drag ran 30 fps in software,
60 on the GPU.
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

import glob
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

SAFE_FLAGS = "--disable-gpu"
# The shipped (conda) QtWebEngine hands each frame to the window as a GBM
# dma_buf, which radeonsi on kernel 7.0 refuses ("Failed to get native pixmap
# due to dma_buf acquisition failure"): GPU on, widget blank. With GBM off it
# takes the GLX road and draws -- on the GPU (the WebGL renderer is still the
# RX 580). The pip Qt the dev tree runs never took the GBM road, which is how
# 0.5.5 passed its check on the dev box and shipped blank. Measured 2026-09-22.
GPU_ENV = {"QTWEBENGINE_FORCE_USE_GBM": "0"}
# Bumped when the road a verdict was measured on changes: 2 = GBM off.
PROBE_EPOCH = "2"


def apply_gpu_env():
    """Set GPU_ENV (without overriding the user's own) -- before QtWebEngine
    is imported, in the app and in the probe alike."""
    for k, v in GPU_ENV.items():
        os.environ.setdefault(k, v)
MODES = ("auto", "on", "off")
SETTING_KEY = "gpu_maps"
VERDICT_FILE = "gpu_probe.json"
PROBE_TIMEOUT_S = 45


def _config_dir():
    """settings.json's directory -- fb_recipes.config_dir(), inlined read-only
    for the reason fb_paths._settings_output gives: this runs before anything
    else is imported and must not create directories as a side effect."""
    cfg = os.path.expanduser(os.environ.get("FROSTBYTE_CONFIG_DIR", "").strip())
    if cfg:
        return cfg
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library",
                            "Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or \
            os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "frostbyte")


def setting():
    """"auto", "on" or "off" from settings.json; "auto" when unset."""
    try:
        with open(os.path.join(_config_dir(), "settings.json"),
                  encoding="utf-8") as f:
            v = str(json.load(f).get(SETTING_KEY, "auto")).lower()
        return v if v in MODES else "auto"
    except Exception:
        return "auto"


def _headless():
    """No real display to hand a GPU frame to: the offscreen platform (every
    test suite), or a Linux session with no X or Wayland display."""
    if os.environ.get("QT_QPA_PLATFORM", "").startswith(("offscreen",
                                                         "minimal")):
        return True
    if sys.platform.startswith("linux"):
        return not (os.environ.get("DISPLAY")
                    or os.environ.get("WAYLAND_DISPLAY"))
    return False


_FINGERPRINT_TIMEOUT_S = 2.0


def _hw_signature():
    """The GPU-specific part of the fingerprint: what device files and
    driver libraries the machine happens to have.

    RUN OFF THE MAIN THREAD AND BOUNDED (see fingerprint()) -- this reads
    kernel-owned pseudo-files (/sys/class/drm/.../vendor, .../device,
    /proc/driver/nvidia/version), and a `show()` callback stuck in an
    unusual driver is a real, previously-hit failure mode here, not a
    theoretical one: a recursive `**` glob that used to sit in this same
    function took 17 s on a cold cache and once ran past 15 minutes on a CI
    runner before it was narrowed to the two non-recursive patterns below
    (2026-09; same files found, same fingerprint). That fixed the glob; it
    did nothing for the device reads beside it, which is exactly what this
    function's first real CI run (fb_gpu's own, 2026-09-21) then hung on for
    the same 900 s, on a runner this could not be reproduced against by
    hand. Bounding the CALL, not any one read inside it, is what makes the
    next undiscovered slow file in here safe too.
    """
    parts = []
    for dev in sorted(glob.glob("/sys/class/drm/card*/device")):
        for leaf in ("vendor", "device"):
            try:
                with open(os.path.join(dev, leaf)) as f:
                    parts.append(f.read().strip())
            except OSError:
                pass
    try:
        with open("/proc/driver/nvidia/version") as f:
            parts.append(f.readline().strip())
    except OSError:
        pass
    # Mesa ships its version in the gallium driver's file name. It sits in
    # the library directory itself (/usr/lib64, Arch's /usr/lib) or one level
    # down (Debian's /usr/lib/x86_64-linux-gnu), so look exactly there --
    # not the recursive `**` the docstring above describes.
    parts += sorted(os.path.basename(p) for pat in (
        "/usr/lib*/libgallium*.so*", "/usr/lib*/*/libgallium*.so*")
        for p in glob.glob(pat))
    return parts


def fingerprint():
    """What a verdict is good for: the kernel, the GPUs present, the driver
    stack's versions and QtWebEngine's. Any of them changing asks again.

    Called before QtWebEngine loads, on every launch (chromium_flags()), so
    it must return -- there is no later point to recover at. _hw_signature
    runs in a daemon thread with a hard deadline; on a machine where it would
    hang, the thread is simply abandoned (a daemon thread never blocks
    process exit) and this returns without the GPU-specific parts. That
    fingerprint will not match a saved verdict's, which only ever costs one
    extra probe -- the same "ask again rather than guess" rule _probe()
    itself follows on its own timeout.
    """
    # sys.prefix: the dev venv and the shipped env carry the same
    # PyQt6-WebEngine version but different Qt builds, and one's verdict
    # turned the GPU on in the other (0.5.5). Resolved, because one env has
    # many spellings: Evan's dev tree is reached through a symlink
    # (/media/evan/Main/frostbyte/frostbyte_project -> /mnt/fast/...), and a
    # verdict written through one spelling read as "never asked" through the
    # other -- that launch ran in software (the 3D radar volume drew on the
    # CPU) and re-probed, flipping the verdict for the next one.
    parts = [sys.platform, "epoch " + PROBE_EPOCH,
             "prefix " + os.path.realpath(sys.prefix)]
    try:
        parts.append(os.uname().release)
    except AttributeError:
        pass
    box = []
    t = threading.Thread(target=lambda: box.append(_hw_signature()), daemon=True)
    t.start()
    t.join(_FINGERPRINT_TIMEOUT_S)
    if box:
        parts += box[0]
    try:
        from importlib.metadata import version
        parts.append("webengine " + version("PyQt6-WebEngine-Qt6"))
    except Exception:
        try:
            from importlib.metadata import version
            parts.append("webengine " + version("PyQt6-WebEngine"))
        except Exception:
            pass
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


def verdict():
    """The saved probe result for THIS machine as it is now: True (the GPU
    draws), False (it does not), or None (never asked, or asked about a
    different driver)."""
    try:
        with open(os.path.join(_config_dir(), VERDICT_FILE),
                  encoding="utf-8") as f:
            d = json.load(f)
        if d.get("fingerprint") != fingerprint():
            return None
        return bool(d.get("ok"))
    except Exception:
        return None


def chromium_flags():
    """QTWEBENGINE_CHROMIUM_FLAGS for this launch: "" to let the GPU draw,
    SAFE_FLAGS to keep it off."""
    mode = setting()
    if mode == "off" or _headless():
        return SAFE_FLAGS
    if mode == "on":
        return ""
    return "" if verdict() else SAFE_FLAGS


def needs_probe():
    return setting() == "auto" and not _headless() and verdict() is None


def start_probe():
    """Run the check in the background when it is owed. Returns the Popen,
    or None when nothing was started. Never raises."""
    try:
        if not needs_probe():
            return None
        env = dict(os.environ)
        env.pop("QTWEBENGINE_CHROMIUM_FLAGS", None)
        kw = {}
        if os.name == "posix":
            kw["start_new_session"] = True
        return subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--probe"],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, **kw)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# The probe itself (runs in its own process: the flags are fixed per process)
# ---------------------------------------------------------------------------
# Four flat quadrants the grab must find, and a canvas gradient between them
# so "one flat color" and "the right picture" cannot be confused.
_PAGE = """<!doctype html><html><body style="margin:0;background:#000">
<canvas id="c" width="320" height="200"></canvas><script>
var g = document.getElementById('c').getContext('2d');
g.fillStyle = '#ff0000'; g.fillRect(0, 0, 160, 100);
g.fillStyle = '#00ff00'; g.fillRect(160, 0, 160, 100);
g.fillStyle = '#0000ff'; g.fillRect(0, 100, 160, 100);
var gr = g.createLinearGradient(160, 100, 320, 200);
gr.addColorStop(0, '#ffff00'); gr.addColorStop(1, '#00ffff');
g.fillStyle = gr; g.fillRect(160, 100, 160, 100);
var gl = document.createElement('canvas').getContext('webgl'), ren = '';
if (gl) { var d = gl.getExtension('WEBGL_debug_renderer_info');
  ren = d ? gl.getParameter(d.UNMASKED_RENDERER_WEBGL) : ''; }
window.__ren = ren;
</script></body></html>"""
_EXPECT = {(40, 25): (255, 0, 0), (280, 25): (0, 255, 0),
           (40, 175): (0, 0, 255)}


def _write_verdict(ok, **extra):
    d = {"fingerprint": fingerprint(), "ok": bool(ok),
         "when": time.strftime("%Y-%m-%dT%H:%M:%S")}
    d.update(extra)
    path = os.path.join(_config_dir(), VERDICT_FILE)
    try:
        os.makedirs(_config_dir(), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, path)
    except OSError:
        pass


def _probe():
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = ""
    apply_gpu_env()
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import Qt, QTimer

    app = QApplication(sys.argv[:1])
    v = QWebEngineView()
    # Frameless and parked off every screen: it has to be a real, shown,
    # composited window for the hand-off to be exercised at all, and it has
    # no business being seen.
    v.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                     | Qt.WindowType.WindowDoesNotAcceptFocus)
    v.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    v.resize(320, 200)
    v.move(-4000, -4000)
    v.show()
    done = {"v": False}

    def judge(ren):
        img = v.grab().toImage()
        seen = {}
        for (x, y), want in _EXPECT.items():
            c = img.pixelColor(x, y)
            seen[f"{x},{y}"] = [c.red(), c.green(), c.blue()]
        cols = {img.pixel(x, y) for x in range(0, img.width(), 4)
                for y in range(0, img.height(), 4)}
        hit = all(max(abs(a - b) for a, b in zip(seen[f"{x},{y}"], want)) < 40
                  for (x, y), want in _EXPECT.items())
        ok = hit and len(cols) > 8
        _write_verdict(ok, renderer=ren or "", colors=len(cols),
                       samples=seen)
        done["v"] = True
        app.quit()

    def look():
        v.page().runJavaScript("window.__ren || ''", judge)

    v.loadFinished.connect(lambda _ok: QTimer.singleShot(2500, look))
    v.setHtml(_PAGE)
    # No answer in time is not a verdict: say nothing, and the next launch
    # asks again rather than locking a slow machine out of its GPU.
    QTimer.singleShot(PROBE_TIMEOUT_S * 1000, app.quit)
    app.exec()
    return 0 if done["v"] else 1


def _probe_and_exit():
    """Run the probe, then leave WITHOUT the interpreter's teardown.

    A normal exit tears the web view, its page and the profile down in
    whatever order Python's shutdown collects them, and QtWebEngine does not
    survive every order. On Windows on ARM (the 2026-09-29 launch check) the
    probe timed out and then aborted in Qt6Core.dll on the way out
    (0xC0000409): a crash in Windows' Application log, and no verdict, so every
    launch asked again and crashed again. Everything the probe exists to do is
    done by now -- the verdict file is written and closed before judge()
    quits -- so there is nothing left for a teardown to finish."""
    code = _probe()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(code)


if __name__ == "__main__":
    if "--probe" in sys.argv:
        _probe_and_exit()
    print(json.dumps({"setting": setting(), "verdict": verdict(),
                      "flags": chromium_flags(),
                      "needs_probe": needs_probe()}))

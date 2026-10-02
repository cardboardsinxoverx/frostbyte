"""Validate the fb_llm engine layer: backend resolution, device pinning, local
token budgeting, thinking-block stripping, and the fb_ai compatibility surface.

None of this is exercised by a normal run — the happy path just calls whichever
engine is configured and gets prose back. The logic that decides WHICH engine,
on WHICH GPU, with HOW MANY tokens is where the failure modes live, and every
one of them is silent: a vision request routed to a text-only model, a model
split onto the CPU's integrated GPU, a discussion truncated because the prompt
ate the context. This forces each condition deterministically.

Run (offline, instant):   ./.venv/bin/python test_fb_llm.py
Run (also load the model):./.venv/bin/python test_fb_llm.py --live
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
import sys
import logging

logging.disable(logging.CRITICAL)

import fb_llm
import fb_ai

try:
    import pytest
    # A live test cold-loads the local model (13 GB for the 30B one) and can
    # stop a FrostByte-started server serving a different model. Under pytest
    # it runs only with --live or FROSTBYTE_LIVE_TESTS=1 (see conftest.py); as
    # a script, main() has its own --live switch.
    live = pytest.mark.live
except ImportError:                  # script mode in an env with no pytest
    def live(fn):
        return fn

_RESULTS = []
# main() turns this on. Run as a script, every check prints and main() turns
# the tally into the exit code. Under pytest nothing reads the tally, so a
# failed check has to raise, or the test passes whatever the check found.
_SCRIPT = False


def check(name, cond, detail=""):
    _RESULTS.append(bool(cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))
    if not cond and not _SCRIPT:
        raise AssertionError(name + (f"  --  {detail}" if detail else ""))


class _Env:
    """Set/restore env vars around a case, so ordering cannot leak state."""

    def __init__(self, **kw):
        self.kw = kw
        self.old = {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return self

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class _Backends:
    """Force have_local/have_claude/have_local_vision, restoring the real ones
    afterwards. `vision` defaults off: the real answer reads the models dir,
    and a test must not change meaning when the VL model gets installed."""

    def __init__(self, local, claude, vision=False):
        self.local, self.claude, self.vision = local, claude, vision

    def __enter__(self):
        self._hl, self._hc = fb_llm.have_local, fb_llm.have_claude
        self._hv = fb_llm.have_local_vision
        fb_llm.have_local = lambda: self.local
        fb_llm.have_claude = lambda: self.claude
        fb_llm.have_local_vision = lambda: self.local and self.vision
        return self

    def __exit__(self, *a):
        fb_llm.have_local, fb_llm.have_claude = self._hl, self._hc
        fb_llm.have_local_vision = self._hv


# ===========================================================================
def test_tuning_is_model_gated():
    """Adaptive thinking / effort are a hard 400 on Haiku, which IS in the
    model picker — so tuning must return nothing for it."""
    print("\ntuning() model gating")
    check("Haiku 4.5 gets no thinking/effort",
          fb_llm.tuning("claude-haiku-4-5") == {},
          "sending either is a 400, not a soft degrade")
    check("Opus 5 gets adaptive thinking",
          fb_llm.tuning("claude-opus-5").get("thinking") == {"type": "adaptive"})
    check("effort rides in output_config",
          fb_llm.tuning("claude-opus-5", effort="low")
          .get("output_config", {}).get("effort") == "low")
    check("effort ignored on Haiku",
          fb_llm.tuning("claude-haiku-4-5", effort="low") == {})
    check("unknown model id is treated as legacy",
          fb_llm.tuning("some-future-model") == {})

    merged = fb_llm._merge_output_config(
        fb_llm.tuning("claude-opus-5", effort="low"),
        {"type": "json_schema", "schema": {}})
    cfg = merged.get("output_config", {})
    check("schema and effort coexist after merge",
          cfg.get("effort") == "low" and cfg.get("format", {}).get("type")
          == "json_schema", "the merge must not clobber the effort hint")


def test_backend_resolution():
    """The routing matrix. Vision must never resolve to a TEXT-ONLY local model
    (see test_local_vision for the one that can see)."""
    print("\nresolve_backend() matrix")
    with _Env(FROSTBYTE_AI_BACKEND=None):
        with _Backends(local=True, claude=True):
            check("auto prefers local for text",
                  fb_llm.resolve_backend("text") == "local",
                  "free and offline beats paid")
            check("auto still sends vision to Claude",
                  fb_llm.resolve_backend("vision") == "claude")
        with _Backends(local=True, claude=False):
            check("local-only serves text", fb_llm.resolve_backend("text") == "local")
            check("local-only CANNOT serve vision",
                  fb_llm.resolve_backend("vision") is None,
                  "text-only model: gating this wrong is a dead button")
        with _Backends(local=False, claude=True):
            check("claude-only serves text",
                  fb_llm.resolve_backend("text") == "claude")
            check("claude-only serves vision",
                  fb_llm.resolve_backend("vision") == "claude")
        with _Backends(local=False, claude=False):
            check("nothing configured resolves to None",
                  fb_llm.resolve_backend("text") is None)
            check("unavailable_reason is never empty",
                  bool(fb_llm.unavailable_reason("text").strip()))
            check("vision reason explains the text-only limit",
                  "text-only" in fb_llm.unavailable_reason("vision"))

    print("\nresolve_backend() explicit override")
    with _Backends(local=True, claude=True):
        with _Env(FROSTBYTE_AI_BACKEND="claude"):
            check("explicit claude wins over local",
                  fb_llm.resolve_backend("text") == "claude")
        with _Env(FROSTBYTE_AI_BACKEND="local"):
            check("explicit local is honored for text",
                  fb_llm.resolve_backend("text") == "local")
            check("explicit local CANNOT force vision local",
                  fb_llm.resolve_backend("vision") == "claude",
                  "falls through rather than pretending")
    with _Backends(local=False, claude=True):
        with _Env(FROSTBYTE_AI_BACKEND="local"):
            check("explicit local with nothing installed is None",
                  fb_llm.resolve_backend("text") is None,
                  "an explicit choice is an instruction, not a preference")


def test_device_pinning():
    """A Ryzen iGPU advertises more 'VRAM' than the real card, so picking by
    size alone selects the slow shared-memory device."""
    print("\npick_device() iGPU filtering")
    real = fb_llm.list_devices
    try:
        fb_llm.list_devices = lambda: [
            ("Vulkan0", "AMD Radeon RX 580 Series (RADV POLARIS10)", 8192),
            ("Vulkan1", "AMD Ryzen 5 7600X 6-Core Processor (RADV RAPHAEL)", 24144),
        ]
        with _Env(FROSTBYTE_LLM_DEVICE=None):
            check("discrete card wins over larger iGPU",
                  fb_llm.pick_device() == "Vulkan0",
                  "24144 MiB iGPU must not win on size")
        with _Env(FROSTBYTE_LLM_DEVICE="Vulkan1"):
            check("explicit device override is honored",
                  fb_llm.pick_device() == "Vulkan1")

        fb_llm.list_devices = lambda: [
            ("Vulkan0", "AMD Ryzen 5 7600X 6-Core Processor (RADV RAPHAEL)", 24144)]
        with _Env(FROSTBYTE_LLM_DEVICE=None):
            check("iGPU-only box pins nothing (llama.cpp decides)",
                  fb_llm.pick_device() is None)

        fb_llm.list_devices = lambda: [
            ("Vulkan0", "NVIDIA GeForce RTX 3060", 12288),
            ("Vulkan1", "AMD Radeon RX 580 Series", 8192)]
        with _Env(FROSTBYTE_LLM_DEVICE=None):
            check("largest of two real GPUs wins",
                  fb_llm.pick_device() == "Vulkan0")

        fb_llm.list_devices = lambda: []
        with _Env(FROSTBYTE_LLM_DEVICE=None):
            check("no devices -> None", fb_llm.pick_device() is None)
    finally:
        fb_llm.list_devices = real


def test_token_budget():
    """Callers size max_tokens for Claude (32k). A local model shares one much
    smaller window between prompt and response, so an unclamped request is
    rejected outright by llama-server.

    Measured against model_ctx(), NOT the module's CTX fallback: whichever
    local model is installed sets the real window, and a box with the 32k MoE
    model installed would fail a test that assumed 16k.
    """
    print("\n_budget_local_tokens() clamping")
    ctx = fb_llm.model_ctx()
    small = fb_llm._budget_local_tokens("sys", "hi", 32000)
    check("an ask never exceeds the window",
          small <= ctx - 128, f"{small} <= {ctx} - 128")
    check("a small ask is not inflated",
          fb_llm._budget_local_tokens("sys", "hi", 256) == 256)

    # A prompt that fills the window must still clamp, whatever the window is.
    filling = "x" * int(ctx * 3.5)
    check("a window-filling prompt forces a clamp",
          fb_llm._budget_local_tokens("", filling, 32000) < 32000)

    huge = "x" * int(ctx * 7)
    floored = fb_llm._budget_local_tokens("", huge, 32000)
    check("an over-long prompt still returns a usable floor",
          floored >= 256, f"got {floored}")


def test_strip_think():
    """A reasoning model's scratch work must never reach a product."""
    print("\n_strip_think()")
    check("closed block removed",
          fb_llm._strip_think("<think>hmm</think>Answer.") == "Answer.")
    check("multiline block removed",
          fb_llm._strip_think("<think>a\nb\nc</think>\nReal.") == "Real.")
    check("unterminated block drops the fragment",
          fb_llm._strip_think("Lead.<think>cut off mid-thou") == "Lead.",
          "a truncated stream must not leak raw reasoning")
    check("plain text passes through",
          fb_llm._strip_think("Just prose.") == "Just prose.")
    check("empty input is safe", fb_llm._strip_think("") == "")
    check("None is safe", fb_llm._strip_think(None) is None)


def test_model_path_ignores_partial():
    """A half-downloaded 5 GB file must not advertise itself as installed."""
    print("\nmodel_path() partial-download guard")
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        old = fb_llm.MODEL_DIR
        try:
            fb_llm.MODEL_DIR = d
            with _Env(FROSTBYTE_LLM_MODEL=None):
                open(os.path.join(d, "m.gguf.part"), "wb").close()
                check("a .part file is not a model",
                      fb_llm.model_path() is None,
                      "otherwise the backend reports available then fails to load")
                open(os.path.join(d, "m.gguf"), "wb").close()
                check("the finished file is found",
                      fb_llm.model_path() == os.path.join(d, "m.gguf"))
        finally:
            fb_llm.MODEL_DIR = old


def test_model_registry():
    """Selecting between two installable local models.

    Every branch here is a silent failure if it goes wrong: the wrong model
    answers, or the right one is served with the other's context window and
    server flags. Nothing raises either way.
    """
    print("\nlocal model registry / selection")
    import tempfile
    keys = list(fb_llm.LOCAL_MODELS)
    big = max(keys, key=lambda k: fb_llm.LOCAL_MODELS[k]["download_gb"])
    small = min(keys, key=lambda k: fb_llm.LOCAL_MODELS[k]["download_gb"])
    check("registry holds more than one model", len(keys) > 1)
    check("every entry carries what the server needs",
          all(all(f in s for f in ("file", "url", "ctx", "args", "label"))
              for s in fb_llm.LOCAL_MODELS.values()))

    def _install(d, key):
        open(os.path.join(d, fb_llm.LOCAL_MODELS[key]["file"]), "wb").close()

    with tempfile.TemporaryDirectory() as d:
        old, warned = fb_llm.MODEL_DIR, set(fb_llm._WARNED)
        try:
            fb_llm.MODEL_DIR = d
            with _Env(FROSTBYTE_LLM_MODEL=None, FROSTBYTE_LLM_MODEL_NAME=None,
                      FROSTBYTE_LLM_CTX=None):
                check("nothing installed -> no selection",
                      fb_llm.local_model_key() is None)
                check("and no model path", fb_llm.model_path() is None)
                check("unknown model falls back to the module default ctx",
                      fb_llm.model_ctx() == fb_llm.CTX)

                _install(d, small)
                check("the only installed model is selected",
                      fb_llm.local_model_key() == small)
                check("it brings its own context window",
                      fb_llm.model_ctx() == fb_llm.LOCAL_MODELS[small]["ctx"])

                _install(d, big)
                check("with both installed the larger one wins",
                      fb_llm.local_model_key() == big,
                      "nobody downloads 17 GB in order not to use it")
                check("and its server flags come with it",
                      fb_llm.model_args() == fb_llm.LOCAL_MODELS[big]["args"])
                check("installed_models lists both, largest first",
                      fb_llm.installed_models() == [big, small])

            with _Env(FROSTBYTE_LLM_MODEL=None, FROSTBYTE_LLM_MODEL_NAME=small,
                      FROSTBYTE_LLM_CTX=None):
                check("an explicit pin overrides largest-wins",
                      fb_llm.local_model_key() == small)
                check("the pinned model's ctx is used",
                      fb_llm.model_ctx() == fb_llm.LOCAL_MODELS[small]["ctx"])
                with _Env(FROSTBYTE_LLM_CTX="4096"):
                    check("FROSTBYTE_LLM_CTX still overrides the registry",
                          fb_llm.model_ctx() == 4096)

            with _Env(FROSTBYTE_LLM_MODEL=None,
                      FROSTBYTE_LLM_MODEL_NAME="not-a-real-model",
                      FROSTBYTE_LLM_CTX=None):
                check("a bogus pin falls back instead of failing",
                      fb_llm.local_model_key() == big)

            # A pin for something not downloaded must degrade, not go dark —
            # this is the state the GUI is in between picking and downloading.
            os.unlink(os.path.join(d, fb_llm.LOCAL_MODELS[big]["file"]))
            with _Env(FROSTBYTE_LLM_MODEL=None, FROSTBYTE_LLM_MODEL_NAME=big,
                      FROSTBYTE_LLM_CTX=None):
                check("pinning an uninstalled model falls back to an installed one",
                      fb_llm.local_model_key() == small)
                check("and the served path is the one that exists",
                      fb_llm.model_path()
                      == os.path.join(d, fb_llm.LOCAL_MODELS[small]["file"]))
        finally:
            fb_llm.MODEL_DIR = old
            fb_llm._WARNED.clear()
            fb_llm._WARNED.update(warned)

    check("fetch_model rejects an unknown name",
          fb_llm.fetch_model(name="not-a-real-model") is None)
    check("loaded_model_path is None with no server up",
          fb_llm.loaded_model_path() is None or fb_llm.server_healthy())


def test_fb_ai_surface():
    """fb_ai re-exports the plumbing the standalone scripts import by name."""
    print("\nfb_ai compatibility surface")
    check("fb_ai.tuning is fb_llm.tuning", fb_ai.tuning is fb_llm.tuning)
    check("fb_ai._merge_output_config re-exported",
          fb_ai._merge_output_config is fb_llm._merge_output_config)
    check("fb_ai.available defaults to the text task",
          fb_ai.available.__defaults__ == ("text",))
    with _Backends(local=True, claude=False):
        check("fb_ai.available('vision') False on a local-only box",
              fb_ai.available("vision") is False)
        check("fb_ai.available() True for text there",
              fb_ai.available() is True)
        check("explain_map returns None rather than raising",
              fb_ai.explain_map("/nonexistent.png") is None)


def test_user_registry():
    """Shutdown is reference-counted. The failure this prevents is one product
    in a parallel batch dying because a sibling finished first."""
    print("\nuser registry / shutdown refcount")
    import tempfile
    old_port = fb_llm.PORT
    try:
        fb_llm.PORT = 59999                       # a registry nothing else uses
        for p in (fb_llm._registry_path(), fb_llm._pidfile_path()):
            try:
                os.unlink(p)
            except OSError:
                pass
        me = os.getpid()
        fb_llm._update_registry(add=me)
        check("our pid registers", me in fb_llm._update_registry())

        # A PID that cannot exist must be swept, or a crashed job would pin the
        # server up forever.
        dead = 0x7FFFFFFF
        fb_llm._update_registry(add=dead)
        check("dead pids are swept", dead not in fb_llm._update_registry(),
              "otherwise a crashed job pins the server up forever")
        check("live pid survives the sweep", me in fb_llm._update_registry())

        fb_llm._update_registry(drop=me)
        check("drop removes us", me not in fb_llm._update_registry())

        # A stale pidfile must never aim a terminate at a recycled PID.
        with open(fb_llm._pidfile_path(), "w") as f:
            f.write(str(os.getpid()))              # us: not a llama-server
        check("pidfile is validated against the cmdline",
              fb_llm._server_pid() is None,
              "PIDs get recycled; killing blind would hit an unrelated process")
        with open(fb_llm._pidfile_path(), "w") as f:
            f.write("999999999")
        check("nonexistent pid yields None", fb_llm._server_pid() is None)
    finally:
        for p in (fb_llm._registry_path(), fb_llm._pidfile_path()):
            try:
                os.unlink(p)
            except OSError:
                pass
        fb_llm.PORT = old_port


class _FakeMsvcrt:
    """Enough of Windows' msvcrt for the lock helpers. Records each call and
    what the registry file held on disk when it happened."""
    LK_LOCK, LK_UNLCK = 1, 0

    def __init__(self, path=None):
        self.path, self.calls = path, []

    def locking(self, fd, mode, nbytes):
        on_disk = None
        if self.path and os.path.exists(self.path):
            with open(self.path) as f:
                on_disk = f.read()
        self.calls.append((mode, os.lseek(fd, 0, os.SEEK_CUR), nbytes, on_disk))


def test_registry_without_fcntl():
    """Windows has no fcntl. A bare `import fcntl` in _update_registry made
    every exit's stop_server throw (build-windows run 35978142674), so the
    registry never updated and last-user-out never stopped llama-server."""
    print("\nuser registry without fcntl (Windows)")
    saved = {k: sys.modules.get(k, _MISSING) for k in ("fcntl", "msvcrt")}
    old_port, old_proc = fb_llm.PORT, fb_llm._proc
    me, other = os.getpid(), os.getppid()        # the parent is alive and not us

    def _clean():
        for p in (fb_llm._registry_path(), fb_llm._pidfile_path(),
                  fb_llm._lock_path()):
            try:
                os.unlink(p)
            except OSError:
                pass

    try:
        fb_llm.PORT = 59998                        # a registry nothing else uses
        fb_llm._proc = None
        _clean()
        sys.modules["fcntl"] = None                # `import fcntl` -> ImportError
        ms = _FakeMsvcrt(fb_llm._registry_path())
        sys.modules["msvcrt"] = ms

        check("registers without fcntl",
              me in fb_llm._update_registry(add=me))
        modes = [c[0] for c in ms.calls]
        check("msvcrt lock taken and released",
              modes == [ms.LK_LOCK, ms.LK_UNLCK], str(ms.calls))
        check("lock is one byte at offset 0",
              all(c[1] == 0 and c[2] == 1 for c in ms.calls), str(ms.calls))
        check("write is flushed before the unlock",
              ms.calls[-1][3] == str(me),
              "otherwise the next holder reads a stale list: %r" % ms.calls)

        # A live sibling keeps the server up; our exit must not throw.
        fb_llm._update_registry(add=other)
        fb_llm.stop_server()
        left = fb_llm._update_registry()
        check("stop_server drops us and keeps the sibling",
              me not in left and other in left, str(left))

        # Last one out, and no pidfile of ours, so nothing to kill.
        fb_llm._update_registry(drop=other)
        fb_llm._update_registry(add=me)
        fb_llm.stop_server()
        check("last-user stop_server empties the registry",
              fb_llm._update_registry() == set())

        ms.calls.clear()
        with fb_llm._server_lock() as lk:
            check("request lock is held via msvcrt", lk._f is not None)
        check("request lock is released",
              [c[0] for c in ms.calls] == [ms.LK_LOCK, ms.LK_UNLCK],
              str(ms.calls))

        # Neither lock at all: still works, just unlocked.
        sys.modules["msvcrt"] = None
        check("registers with no lock module at all",
              me in fb_llm._update_registry(add=me))
        fb_llm.stop_server()
        check("stop_server works with no lock module",
              me not in fb_llm._update_registry())
        with fb_llm._server_lock() as lk:
            check("request lock falls back to unlocked", lk._f is None)

        # On Windows os.kill(pid, 0) runs TerminateProcess, so the sweep would
        # kill every registered user, this app included.
        kills = []
        real_kill, real_name = fb_llm.os.kill, fb_llm.os.name
        import psutil
        real_exists = psutil.pid_exists
        try:
            fb_llm.os.kill = lambda *a: kills.append(a)
            psutil.pid_exists = lambda pid: pid == me
            fb_llm.os.name = "nt"
            alive_me, alive_dead = fb_llm._alive(me), fb_llm._alive(0x7FFFFFFF)
        finally:
            fb_llm.os.name = real_name
            fb_llm.os.kill = real_kill
            psutil.pid_exists = real_exists
        check("Windows liveness asks psutil",
              alive_me is True and alive_dead is False)
        check("Windows liveness never calls os.kill", kills == [], str(kills))
    finally:
        for k, v in saved.items():
            if v is _MISSING:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        _clean()
        fb_llm.PORT, fb_llm._proc = old_port, old_proc


_MISSING = object()


def test_local_vision():
    """A local model with a projector reads images; one without never tries.

    The failure this guards: an image request sent to a text-only server comes
    back as fluent text about a picture the model never saw.
    """
    print("\nlocal vision routing")
    with _Env(FROSTBYTE_AI_BACKEND=None):
        with _Backends(local=True, claude=True, vision=True):
            check("auto sends vision to a vision-capable local model",
                  fb_llm.resolve_backend("vision") == "local",
                  "free and offline beats paid, same as text")
            with _Env(FROSTBYTE_AI_BACKEND="claude"):
                check("explicit claude still wins for vision",
                      fb_llm.resolve_backend("vision") == "claude")
        with _Backends(local=True, claude=False, vision=True):
            check("keyless install with the VL model can read images",
                  fb_llm.available("vision"))

    # complete(): a pinned local call on a text-only model must not reach it.
    calls = []
    real_lc = fb_llm._local_complete
    fb_llm._local_complete = lambda *a, **k: calls.append(k) or {"ok": 1}
    img = [{"media_type": "image/jpeg", "data": "AAAA"}]
    try:
        with _Env(FROSTBYTE_AI_BACKEND=None), \
                _Backends(local=True, claude=False, vision=False):
            out = fb_llm.complete("s", "u", images=img, backend="local")
            check("text-only local model is never handed an image",
                  out is None and not calls)
            check("and the reason says why",
                  "text-only" in fb_llm.last_error(), fb_llm.last_error())
        with _Env(FROSTBYTE_AI_BACKEND=None), \
                _Backends(local=True, claude=False, vision=True):
            out = fb_llm.complete("s", "u", images=img, backend="local")
            check("a vision-capable local model gets the images",
                  out is not None and calls and calls[-1].get("images") == img)
    finally:
        fb_llm._local_complete = real_lc

    # The request body: OpenAI-style parts, images first, text last.
    import base64
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (640, 320)).save(buf, format="JPEG")
    img = [{"media_type": "image/jpeg",
            "data": base64.b64encode(buf.getvalue()).decode()}]
    check("image cost follows the 32 px patch grid",
          fb_llm._image_tokens(img[0]) == 20 * 10 + 8)
    sent = {}
    real_es, real_pj = fb_llm.ensure_server, fb_llm._post_json
    fb_llm.ensure_server = lambda *a, **k: True
    fb_llm._post_json = lambda path, payload, timeout: (
        sent.update(payload) or {"choices": [{"message": {"content": "{}"},
                                              "finish_reason": "stop"}]})
    try:
        with _Env(FROSTBYTE_LLM_CTX="4096"):
            fb_llm._local_complete("sys", "look", {"type": "object"}, 4000, 5,
                                   images=img)
            no_img = {}
            fb_llm._post_json = lambda path, payload, timeout: (
                no_img.update(payload) or {"choices": [{"message": {
                    "content": "{}"}, "finish_reason": "stop"}]})
            fb_llm._local_complete("sys", "look", {"type": "object"}, 4000, 5)
    finally:
        fb_llm.ensure_server, fb_llm._post_json = real_es, real_pj
    parts = sent["messages"][1]["content"]
    check("images ride as data-URI image_url parts, text last",
          isinstance(parts, list) and parts[0]["type"] == "image_url"
          and parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
          and parts[-1] == {"type": "text", "text": "look"})
    check("the image's tokens come out of the answer's budget",
          sent["max_tokens"] < no_img["max_tokens"],
          f"{sent['max_tokens']} vs {no_img['max_tokens']}")
    check("a text call still sends a plain string",
          no_img["messages"][1]["content"] == "look")


def test_vision_install():
    """The projector is part of the install: served with the weights, fetched
    with the weights, and its absence means no vision rather than a failure."""
    print("\nvision model install / serve")
    import tempfile
    key = "qwen3-vl-30b-a3b"
    spec = fb_llm.LOCAL_MODELS[key]
    check("the VL entry names its projector",
          spec.get("mmproj") and spec.get("mmproj_url", "").endswith(
              spec["mmproj"]))
    with tempfile.TemporaryDirectory() as d:
        old = fb_llm.MODEL_DIR
        real_hl, real_sb = fb_llm.have_local, fb_llm.server_bin
        try:
            fb_llm.MODEL_DIR = d
            fb_llm.have_local = lambda: True
            # have_local_vision also asks for llama-server; a CI box has none,
            # and the question here is the projector, not the binary.
            fb_llm.server_bin = lambda: "/bin/true"
            with _Env(FROSTBYTE_LLM_MODEL=None, FROSTBYTE_LLM_MODEL_NAME=key):
                open(os.path.join(d, spec["file"]), "wb").close()
                check("weights without the projector: no vision",
                      not fb_llm.have_local_vision()
                      and fb_llm.mmproj_path() is None)
                open(os.path.join(d, spec["mmproj"]), "wb").close()
                check("with the projector: vision",
                      fb_llm.have_local_vision())

                # The server command carries --mmproj.
                seen = []

                class _NoPopen:
                    def __init__(self, cmd, **kw):
                        seen.append(cmd)
                        raise OSError("not in a test")
                real = (fb_llm.subprocess.Popen, fb_llm.server_bin,
                        fb_llm.pick_device)
                fb_llm.subprocess.Popen = _NoPopen
                fb_llm.server_bin = lambda: "/bin/true"
                fb_llm.pick_device = lambda: None
                try:
                    fb_llm._spawn_server()
                finally:
                    (fb_llm.subprocess.Popen, fb_llm.server_bin,
                     fb_llm.pick_device) = real
                # The server line, not the --help probe that asks whether
                # the binary knows --sleep-idle-seconds.
                cmd = next((c for c in seen if "-m" in c), [])
                check("the server is started with the projector",
                      "--mmproj" in cmd and cmd[cmd.index("--mmproj") + 1]
                      == os.path.join(d, spec["mmproj"]))
                check("and a per-image token cap", "--image-max-tokens" in cmd)
                with _Env(FROSTBYTE_LLM_MODEL_NAME="qwen3-30b-a3b"):
                    open(os.path.join(d, fb_llm.LOCAL_MODELS[
                        "qwen3-30b-a3b"]["file"]), "wb").close()
                    check("a text-only model has no projector to serve",
                          fb_llm.mmproj_path() is None)
        finally:
            fb_llm.MODEL_DIR = old
            fb_llm.have_local, fb_llm.server_bin = real_hl, real_sb

    # fetch_model: weights, then projector, one monotone progress bar.
    got, bar = [], []
    real_fg = fb_llm._fetch_gguf

    def _fake(url, progress=None):
        got.append(url)
        if progress:
            progress(50, 100)
            progress(100, 100)
        return "/models/" + url.rsplit("/", 1)[-1]
    fb_llm._fetch_gguf = _fake
    try:
        out = fb_llm.fetch_model(name=key, progress=lambda d, t: bar.append(
            (d, t)))
    finally:
        fb_llm._fetch_gguf = real_fg
    check("fetch_model downloads the weights, then the projector",
          got == [spec["url"], spec["mmproj_url"]])
    check("and returns the weights' path", out.endswith(spec["file"]))
    check("one progress bar across both files, ending full",
          all(b[0] <= a[0] for b, a in zip(bar, bar[1:]))
          and bar[-1][0] == bar[-1][1], str(bar))


def test_spawn_race_ownership():
    """The 2026-09-22 leak: a spawn-race loser wrote its dead child's pid over
    the winner's, the last user out 'stopped' that dead child and deleted the
    pidfile, and the real server sat on ~23 GB for 22 h with nobody able to
    reclaim it."""
    print("\nspawn race / server ownership")
    import socket
    import subprocess
    import tempfile
    old_port = fb_llm.PORT
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        fb_llm.PORT = sk.getsockname()[1]
    children = []
    try:
        check("no child owns nothing", not fb_llm._child_owns_port(None))
        idle = subprocess.Popen([sys.executable, "-c",
                                 "import time; time.sleep(30)"])
        children.append(idle)
        check("a live child that is not listening does not own the port",
              not fb_llm._child_owns_port(idle))
        lis = subprocess.Popen([sys.executable, "-c", (
            "import socket,time; s=socket.socket(); "
            "s.bind(('127.0.0.1', %d)); s.listen(); time.sleep(30)")
            % fb_llm.PORT])
        children.append(lis)
        for _ in range(50):
            if fb_llm._child_owns_port(lis):
                break
            import time
            time.sleep(0.1)
        check("the child listening on the port owns it",
              fb_llm._child_owns_port(lis))

        # The loser: healthy port, our child is not the listener.
        for p in (fb_llm._pidfile_path(),):
            try:
                os.unlink(p)
            except OSError:
                pass
        loser = subprocess.Popen([sys.executable, "-c",
                                  "import time; time.sleep(30)"])
        children.append(loser)
        real = (fb_llm.subprocess.Popen, fb_llm.server_bin, fb_llm.model_path,
                fb_llm.server_healthy, fb_llm.pick_device)
        fb_llm.subprocess.Popen = lambda cmd, **kw: loser
        fb_llm.server_bin = lambda: "/bin/true"
        fb_llm.model_path = lambda *a, **k: "/x.gguf"
        fb_llm.server_healthy = lambda: True
        fb_llm.pick_device = lambda: None
        try:
            ok = fb_llm._spawn_server()
        finally:
            (fb_llm.subprocess.Popen, fb_llm.server_bin, fb_llm.model_path,
             fb_llm.server_healthy, fb_llm.pick_device) = real
        # Read .returncode directly: poll() and wait() would do the
        # reaping themselves and hide the bug this is here for.
        check("the loser's own child is reaped, not left defunct",
              loser.returncode is not None,
              "terminate() without wait() leaves one zombie per attempt")
        loser.wait(timeout=10)
        check("the loser adopts the sibling's server", ok)
        check("and does NOT claim it in the pidfile",
              not os.path.exists(fb_llm._pidfile_path()),
              "this overwrite is what orphaned the real server")
        check("its own child is stopped", loser.poll() is not None)
        check("and forgotten", fb_llm._proc is None)

        # Shutdown with a dead child must leave the pidfile for whoever can
        # actually stop the server.
        with open(fb_llm._pidfile_path(), "w") as f:
            f.write("999999999")
        fb_llm._proc = loser                         # already exited
        fb_llm.stop_server(force=True)
        check("a dead child never stands in for the pidfile",
              os.path.exists(fb_llm._pidfile_path()))
    finally:
        fb_llm._proc = None
        for c in children:
            if c.poll() is None:
                c.kill()
                c.wait()
        for p in (fb_llm._pidfile_path(), fb_llm._registry_path()):
            try:
                os.unlink(p)
            except OSError:
                pass
        fb_llm.PORT = old_port


def test_split_text_and_vision():
    """Writing and reading imagery go to different models (EP172026 bake-off:
    Gemma 4 read the frames right, the Qwen text model wrote tighter). The one
    server swaps between them, and a lock makes the swap wait for a request in
    flight instead of stopping the server under it."""
    print("\nsplit text / vision models")
    import tempfile
    import subprocess
    reg = fb_llm.LOCAL_MODELS
    with tempfile.TemporaryDirectory() as d:
        old = fb_llm.MODEL_DIR
        real_sb = fb_llm.server_bin
        try:
            fb_llm.MODEL_DIR = d
            fb_llm.server_bin = lambda: "/bin/true"

            def _put(key, projector=True):
                open(os.path.join(d, reg[key]["file"]), "wb").close()
                if projector and reg[key].get("mmproj"):
                    open(os.path.join(d, reg[key]["mmproj"]), "wb").close()
            with _Env(FROSTBYTE_LLM_MODEL=None, FROSTBYTE_LLM_MODEL_NAME=None,
                      FROSTBYTE_LLM_VISION_MODEL=None):
                for k in reg:
                    _put(k)
                check("text goes to the Qwen text model",
                      fb_llm.local_model_key() == "qwen3-30b-a3b")
                check("vision goes to Gemma 4",
                      fb_llm.local_model_key("vision") == "gemma-4-26b-a4b")
                check("each task gets its own weights",
                      fb_llm.model_path("vision").endswith(
                          reg["gemma-4-26b-a4b"]["file"])
                      and fb_llm.model_path().endswith(
                          reg["qwen3-30b-a3b"]["file"]))
                check("the text model is served without a projector",
                      fb_llm.mmproj_path() is None)
                with _Env(FROSTBYTE_LLM_VISION_MODEL="qwen3-vl-30b-a3b"):
                    check("FROSTBYTE_LLM_VISION_MODEL pins the reader",
                          fb_llm.local_model_key("vision")
                          == "qwen3-vl-30b-a3b")
                with _Env(FROSTBYTE_LLM_MODEL_NAME="gemma-4-26b-a4b"):
                    check("one model for both when text is pinned to it",
                          fb_llm.local_model_key() == "gemma-4-26b-a4b"
                          and fb_llm.mmproj_path() is not None,
                          "served with its projector: no swap needed")
                os.unlink(os.path.join(d, reg["gemma-4-26b-a4b"]["mmproj"]))
                check("a reader without its projector is not a reader",
                      fb_llm.local_model_key("vision") == "qwen3-vl-30b-a3b")
            with _Env(FROSTBYTE_LLM_MODEL=None, FROSTBYTE_LLM_MODEL_NAME=None,
                      FROSTBYTE_LLM_VISION_MODEL=None):
                for k in reg:
                    os.unlink(os.path.join(d, reg[k]["file"]))
                _put("qwen3-30b-a3b")
                check("text-only install: no local vision",
                      not fb_llm.have_local_vision()
                      and fb_llm.local_model_key("vision") is None)

                # ensure_server("vision") on a server holding the text model
                # must swap it, and ask for the vision model's weights.
                _put("gemma-4-26b-a4b")
                calls = []
                real = (fb_llm.server_healthy, fb_llm._get_json,
                        fb_llm.stop_server, fb_llm._spawn_server,
                        fb_llm._update_registry)
                fb_llm.server_healthy = lambda: True
                fb_llm._get_json = lambda path: {
                    "model_path": fb_llm.model_path(),
                    "modalities": {"vision": False}}
                fb_llm.stop_server = lambda force=False: calls.append("stop")
                fb_llm._spawn_server = lambda task="text": (
                    calls.append(("spawn", task)) or False)
                fb_llm._update_registry = lambda **k: set()
                try:
                    fb_llm.ensure_server("vision")
                    check("an image request swaps the text model out",
                          calls[:2] == ["stop", ("spawn", "vision")], calls)
                    calls.clear()
                    fb_llm.ensure_server("text")
                    check("a text request keeps the text model",
                          calls == [], calls)
                finally:
                    (fb_llm.server_healthy, fb_llm._get_json,
                     fb_llm.stop_server, fb_llm._spawn_server,
                     fb_llm._update_registry) = real
        finally:
            fb_llm.MODEL_DIR = old
            fb_llm.server_bin = real_sb

    # The lock is held across the model check AND the request.
    probe = ("import fcntl,sys; f=open(sys.argv[1],'a')\n"
             "try:\n fcntl.flock(f.fileno(), fcntl.LOCK_EX|fcntl.LOCK_NB); "
             "print('free')\nexcept OSError: print('held')")
    seen = {}

    def _held():
        return subprocess.run([sys.executable, "-c", probe,
                               fb_llm._lock_path()], capture_output=True,
                              text=True, timeout=30).stdout.strip()
    real_es, real_lr = fb_llm.ensure_server, fb_llm._local_request
    fb_llm.ensure_server = lambda task="text": seen.update(check=_held()) or True
    fb_llm._local_request = lambda *a: seen.update(req=_held()) or "ok"
    try:
        fb_llm._local_complete("s", "u", None, 100, 5)
    finally:
        fb_llm.ensure_server, fb_llm._local_request = real_es, real_lr
    check("another process cannot swap the server during the model check",
          seen.get("check") == "held", str(seen))
    check("or during the request", seen.get("req") == "held", str(seen))
    check("and it is released afterwards", _held() == "free")


def test_failures_name_themselves():
    """Every way the local server can refuse has to leave a reason behind.

    A silent None out of _local_complete is how a box with Gemma 4 installed,
    its projector on disk and llama-server already running got told "no AI
    engine could serve this request" (2026-09-23). ensure_server had refused
    to answer an image request from the text model sitting on the port, and
    that sentence — the only one naming the real problem — reached the log and
    nowhere else. tc_discussion prints last_error() verbatim into the run
    narration, so these strings are what actually gets read.
    """
    print("\nfailures name themselves")

    with _Backends(local=False, claude=False):
        fb_llm.clear_last_error()
        check("an uninstalled engine refuses with a reason",
              not fb_llm.ensure_server() and fb_llm.last_error(),
              fb_llm.last_error())

    # The port is up and healthy, holding the text model, and will not give it
    # up — the exact shape of the 2026-09-23 failure.
    real = (fb_llm.server_healthy, fb_llm._get_json, fb_llm.stop_server,
            fb_llm._spawn_server, fb_llm._update_registry, fb_llm.model_path,
            fb_llm.mmproj_path)
    fb_llm.server_healthy = lambda: True
    fb_llm._get_json = lambda path: {"model_path": "/m/qwen-text.gguf",
                                     "modalities": {"vision": False}}
    fb_llm.stop_server = lambda force=False: None
    fb_llm._spawn_server = lambda task="text": False
    fb_llm._update_registry = lambda **k: set()
    fb_llm.model_path = lambda task="text": "/m/gemma-vision.gguf"
    fb_llm.mmproj_path = lambda task="text": "/m/gemma-mmproj.gguf"
    try:
        with _Backends(local=True, claude=False, vision=True):
            fb_llm.clear_last_error()
            ok = fb_llm.ensure_server("vision")
            msg = fb_llm.last_error()
        check("a port held by the wrong model refuses with a reason",
              not ok and msg, msg)
        check("and the reason names both models",
              "qwen-text.gguf" in msg and "gemma-vision.gguf" in msg, msg)
    finally:
        (fb_llm.server_healthy, fb_llm._get_json, fb_llm.stop_server,
         fb_llm._spawn_server, fb_llm._update_registry, fb_llm.model_path,
         fb_llm.mmproj_path) = real

    # A refusal that says nothing still must not reach the caller as silence.
    real_es = fb_llm.ensure_server
    fb_llm.ensure_server = lambda task="text": False
    try:
        fb_llm.clear_last_error()
        out = fb_llm._local_complete("s", "u", None, 100, 5)
        check("a server that will not come up is never a silent None",
              out is None and fb_llm.last_error(), fb_llm.last_error())
    finally:
        fb_llm.ensure_server = real_es

    # The whole way through, on the real code path: an image read against a
    # port holding the text model is what tc_discussion actually asked for,
    # and complete() must hand back the refusal's own words rather than paper
    # over them with the sentence that sent an afternoon hunting for a missing
    # engine on a box that had one.
    fb_llm.server_healthy = lambda: True
    fb_llm._get_json = lambda path: {"model_path": "/m/qwen-text.gguf",
                                     "modalities": {"vision": False}}
    fb_llm.stop_server = lambda force=False: None
    fb_llm._spawn_server = lambda task="text": False
    fb_llm._update_registry = lambda **k: set()
    fb_llm.model_path = lambda task="text": "/m/gemma-vision.gguf"
    fb_llm.mmproj_path = lambda task="text": "/m/gemma-mmproj.gguf"
    try:
        with _Backends(local=True, claude=False, vision=True):
            out = fb_llm.complete(
                "s", "u", backend="local",
                images=[{"media_type": "image/png", "data": "x"}])
    finally:
        (fb_llm.server_healthy, fb_llm._get_json, fb_llm.stop_server,
         fb_llm._spawn_server, fb_llm._update_registry, fb_llm.model_path,
         fb_llm.mmproj_path) = real
    check("complete() keeps the refusal's own words",
          out is None and "qwen-text.gguf" in fb_llm.last_error(),
          fb_llm.last_error())
    check("and never replaces them with the no-engine sentence",
          "no AI engine could serve" not in fb_llm.last_error(),
          fb_llm.last_error())


def test_complete_returns_none_without_backend():
    print("\ncomplete() with no engine")
    with _Backends(local=False, claude=False):
        with _Env(FROSTBYTE_AI_BACKEND=None):
            check("returns None, never raises",
                  fb_llm.complete(system="s", user="u") is None)


# ===========================================================================
def test_idle_sleep_flag():
    """The server unloads its model when idle, but only a build that knows
    the flag is told to: an unknown flag stops llama-server before it listens."""
    print("\n== idle sleep flag ==")

    def _cmd(supported, sleep_s):
        seen = []

        class _NoPopen:
            def __init__(self, cmd, **kw):
                seen.append(cmd)
                raise OSError("not in a test")
        real = (fb_llm.subprocess.Popen, fb_llm.server_bin, fb_llm.model_path,
                fb_llm.pick_device, fb_llm.mmproj_path, fb_llm._supports_flag,
                fb_llm.SLEEP_IDLE_S)
        fb_llm.subprocess.Popen = _NoPopen
        fb_llm.server_bin = lambda: "/bin/true"
        fb_llm.model_path = lambda task="text": "/nowhere/m.gguf"
        fb_llm.pick_device = lambda: None
        fb_llm.mmproj_path = lambda task="text": None
        fb_llm._supports_flag = lambda binary, flag: supported
        fb_llm.SLEEP_IDLE_S = sleep_s
        try:
            fb_llm._spawn_server()
        finally:
            (fb_llm.subprocess.Popen, fb_llm.server_bin, fb_llm.model_path,
             fb_llm.pick_device, fb_llm.mmproj_path, fb_llm._supports_flag,
             fb_llm.SLEEP_IDLE_S) = real
        return seen[0] if seen else []

    cmd = _cmd(True, 300)
    check("a build that knows it sleeps after SLEEP_IDLE_S",
          "--sleep-idle-seconds" in cmd
          and cmd[cmd.index("--sleep-idle-seconds") + 1] == "300", cmd)
    check("an older build is not handed the flag",
          "--sleep-idle-seconds" not in _cmd(False, 300))
    check("0 keeps the model resident",
          "--sleep-idle-seconds" not in _cmd(True, 0))


@live
def test_live():
    """Actually load the model and complete once, free-text and schema."""
    print("\nLIVE: local model")
    if not fb_llm.have_local():
        print("  [SKIP] no local model installed")
        return
    import time
    t0 = time.time()
    ok = fb_llm.ensure_server()
    check("server starts and reports healthy", ok,
          f"{time.time() - t0:.1f}s cold start")
    if not ok:
        return

    t0 = time.time()
    out = fb_llm.complete(
        system="You are a concise operational meteorologist. US spelling.",
        user="In two sentences, what does a 500 mb shortwave trough do to "
             "surface pressure downstream?", max_tokens=200, backend="local")
    check("free-text completion returns prose",
          out is not None and len(str(out.get("data", ""))) > 40,
          f"{time.time() - t0:.1f}s")
    if out:
        check("no <think> leaked into the text",
              "<think>" not in str(out["data"]))
        print(f"    engine: {out['engine']}")
        print(f"    text  : {str(out['data'])[:160]}...")

    schema = {"type": "object",
              "properties": {"hazard": {"type": "string"},
                             "confidence": {"type": "string"}},
              "required": ["hazard", "confidence"], "additionalProperties": False}
    t0 = time.time()
    out = fb_llm.complete(
        system="You are an operational meteorologist.",
        user="CAPE 3500 J/kg, 0-6 km shear 55 kt, dryline in the TX Panhandle. "
             "Name the primary hazard and your confidence.",
        schema=schema, max_tokens=400, backend="local")
    check("schema completion returns a valid object",
          out is not None and isinstance(out.get("data"), dict)
          and "hazard" in out["data"], f"{time.time() - t0:.1f}s")
    if out:
        print(f"    json  : {out['data']}")


def main():
    global _SCRIPT
    _SCRIPT = True
    live = "--live" in sys.argv
    print("=" * 70)
    print("fb_llm engine layer")
    print("=" * 70)
    test_tuning_is_model_gated()
    test_backend_resolution()
    test_device_pinning()
    test_token_budget()
    test_strip_think()
    test_model_path_ignores_partial()
    test_model_registry()
    test_fb_ai_surface()
    test_user_registry()
    test_registry_without_fcntl()
    test_complete_returns_none_without_backend()
    test_failures_name_themselves()
    test_local_vision()
    test_vision_install()
    test_spawn_race_ownership()
    test_split_text_and_vision()
    test_idle_sleep_flag()
    if live:
        test_live()
    else:
        print("\n(offline tests only — pass --live to load the model)")

    n, tot = sum(_RESULTS), len(_RESULTS)
    print("\n" + "=" * 70)
    print(f"{n}/{tot} passed")
    print("=" * 70)
    return 0 if n == tot else 1


if __name__ == "__main__":
    raise SystemExit(main())


# ---------------------------------------------------------------------------
# 2026-10-02 — the model sat in memory all day: the idle sleep relied on a
# llama-server flag the shipped binary does not have
# ---------------------------------------------------------------------------
def test_an_idle_server_is_stopped_by_the_watchdog(tmp_path, monkeypatch):
    import os, time, tempfile
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_llm, "_server_sleeps_itself", lambda: False)
    monkeypatch.setattr(fb_llm, "_server_pid", lambda: 4242)
    stopped = []
    monkeypatch.setattr(fb_llm, "stop_server", lambda force=False: stopped.append(force))
    # used 20 min ago, nobody busy: stopped
    fb_llm._mark_used()
    old = time.time() - 20 * 60
    os.utime(fb_llm._used_path(), (old, old))
    assert fb_llm.reap_idle(idle_s=300) is True and stopped == [True]
    # a request in flight in a live process holds it off
    stopped.clear()
    open(fb_llm._busy_path(os.getpid()), "w").close()
    assert fb_llm.reap_idle(idle_s=300) is False and not stopped
    os.remove(fb_llm._busy_path(os.getpid()))
    # a marker a dead process left behind is ignored (and cleared)
    open(fb_llm._busy_path(999999999), "w").close()
    assert fb_llm.reap_idle(idle_s=300) is True
    assert not os.path.exists(fb_llm._busy_path(999999999))
    # used just now: left alone; no server: nothing to do; 0 disables
    stopped.clear()
    fb_llm._mark_used()
    assert fb_llm.reap_idle(idle_s=300) is False
    monkeypatch.setattr(fb_llm, "_server_pid", lambda: None)
    assert fb_llm.reap_idle(idle_s=300) is False
    assert fb_llm.reap_idle(idle_s=0) is False and not stopped


def test_a_request_marks_the_server_used_and_busy_only_while_it_runs(tmp_path, monkeypatch):
    import os, tempfile, io, json
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    seen = {}

    class _R(io.BytesIO):
        def __enter__(self):
            seen["busy_during"] = os.path.exists(fb_llm._busy_path())
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(fb_llm.urllib.request, "urlopen",
                        lambda req, timeout=None: _R(json.dumps({"ok": 1}).encode()))
    assert fb_llm._post_json("/x", {}, 5) == {"ok": 1}
    assert seen["busy_during"] is True
    assert not os.path.exists(fb_llm._busy_path()), "busy outlived the request"
    assert os.path.exists(fb_llm._used_path())


def test_the_launcher_ticks_the_watchdog():
    import os
    with open(os.path.join(_fb_root, "frostbyte_gui.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "fb_llm.reap_idle()" in src and "_llm_idle_timer.start(60_000)" in src

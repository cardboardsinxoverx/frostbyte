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
    """Force have_local/have_claude, restoring the real ones afterwards."""

    def __init__(self, local, claude):
        self.local, self.claude = local, claude

    def __enter__(self):
        self._hl, self._hc = fb_llm.have_local, fb_llm.have_claude
        fb_llm.have_local = lambda: self.local
        fb_llm.have_claude = lambda: self.claude
        return self

    def __exit__(self, *a):
        fb_llm.have_local, fb_llm.have_claude = self._hl, self._hc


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
    """The routing matrix. Vision must never resolve to the local model."""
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


def test_complete_returns_none_without_backend():
    print("\ncomplete() with no engine")
    with _Backends(local=False, claude=False):
        with _Env(FROSTBYTE_AI_BACKEND=None):
            check("returns None, never raises",
                  fb_llm.complete(system="s", user="u") is None)


# ===========================================================================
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
    test_complete_returns_none_without_backend()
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

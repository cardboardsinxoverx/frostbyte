"""FrostByte — the LLM backend layer: a local model, Claude, or whichever is there.

WHY THIS EXISTS. `fb_ai.py` was written bring-your-own-key: no ANTHROPIC_API_KEY
meant no AI at all, and every control greyed out. That is the wrong deal for a
shipped beta, where most users will never paste in a key. This module puts a
second engine underneath the same features — a quantized open-weights model run
locally by llama.cpp — so a keyless install still gets real AI, and a key
becomes an upgrade rather than a prerequisite.

TWO BACKENDS, ONE CALL.  Everything goes through `complete()`, which returns
`{"data": <parsed JSON or text>, "engine": "<human label>"} ` or None. The
None-on-any-failure contract from fb_ai is preserved end to end: callers still
treat None as "not available" and fall back. Nothing here raises.

WHICH BACKEND, AND WHY IT IS PER-TASK.  There is no single right answer, so the
choice is made per task kind rather than globally:

  * task="vision"  — local when the selected model carries a projector
    (`mmproj`, e.g. qwen3-vl-30b-a3b) and it is installed; Claude otherwise.
    The text-only models cannot read an image at all, and `available("vision")`
    is honest about which case this is so the GUI can gray the control out.
  * task="text"    — local preferred, Claude as fallback. Local is free,
    offline and unmetered, which is what a per-cycle cron discussion wants.

`FROSTBYTE_AI_BACKEND` = auto (default) | local | claude overrides the choice.
Setting it to `claude` restores exactly the pre-local behavior.

WHICH LOCAL MODEL.  `LOCAL_MODELS` is the registry of installable weights, and
more than one may be installed at once — see `--models`. Text and vision are
picked SEPARATELY, each by its own rank (`text_rank` / `vision_rank`), because
the best writer and the best image reader are different models.
`FROSTBYTE_LLM_MODEL_NAME` pins the text model, `FROSTBYTE_LLM_VISION_MODEL`
the vision one. When they differ, the one server swaps between them (one
resident at a time), and a file lock makes a swap wait for any request in
flight rather than stopping the server under it. Each entry carries its own
context window and server flags.

SERVER LIFECYCLE.  The local backend talks HTTP to `llama-server`, which this
module starts on demand and reuses. It is deliberately NOT one process per
call: loading 4.9 GB onto the GPU takes ~15 s, and a cron job that renders a
dozen discussions must pay that once, not twelve times. A server already
listening on the port is adopted — but only when it has the model we want
loaded, checked via /props. Adopting blindly was safe with one installable
model and is a silent correctness bug with two: the reply comes back
well-formed from the wrong model. A mismatch forces a restart.

GOTCHA — THINKING IS OFF, FOR TWO SEPARATE REASONS.  Qwen3 is a hybrid-reasoning
model that opens with a <think> block.

  * With a schema it is impossible. llama.cpp enforces a JSON schema by
    compiling it to a GBNF grammar, and a grammar constrains generation from the
    very first token — so the model is forced to emit `{` where it wanted to
    emit `<think>`, and the output is garbage or empty.
  * Without a schema it is merely a bad trade, and it fails SILENTLY. Measured
    on Qwen3-8B: a 200-token budget was spent entirely inside <think>, the model
    never reached an answer, and the caller got None. Prompt and response
    already share one 8k window.

So `enable_thinking` is false unless FROSTBYTE_LLM_THINK=1 is set on a free-text
call, and an empty result with thinking on logs why.

GOTCHA — KV CACHE SIZING IS WHAT PUTS YOU IN SWAP.  Qwen3-8B is 36 layers x 8
KV heads x 128 dims, so f16 KV costs ~144 KB per token. The cache is therefore
q8_0 by default (half that) via -fa/-ctk/-ctv, which is what makes a 16k window
fit at all. Measured total card usage on the 8 GB RX 580, desktop included:
8192 -> 6.42 GB, 16384 -> 7.00 GB, 20480 -> 7.33 GB. Past ~20k it spills into
host RAM and the model crawls. Raise the context only with the VRAM to back it.

GOTCHA — THE iGPU IS ALSO A VULKAN DEVICE.  A Ryzen desktop chip exposes its
integrated graphics as a second Vulkan device advertising ~24 GB (it is
reporting host RAM). Left alone, llama.cpp splits the model across both and
runs half of it on shared memory at a fraction of the speed. `pick_device()`
filters the iGPU out by name and pins the discrete card with -dev/-sm none.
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
import re
import json
import time
import atexit
import shutil
import signal
import logging
import threading
import subprocess
import urllib.error
import urllib.request

log = logging.getLogger("fb_llm")

HERE = _fb_sources.ROOT

# Claude model id used when no explicit choice is made. Matches fb_ai's default
# so switching a feature over to this module cannot silently change the model.
DEFAULT_CLAUDE_MODEL = "claude-opus-5"

# Where the fetch script puts things. Both are overridable because the packaged
# build will land them somewhere else entirely (see the beta-packaging work).
# Weights land here, and it must be USER-WRITABLE. It used to default to the
# install directory, which is Program Files on Windows and /usr/lib on a .deb:
# the installer elevates but the APP does not, so a runtime 4.9 GB download
# there fails even for an administrator. A bundled llm/ next to the source is
# still honoured when it exists (dev trees, and any build that does ship one).
def _default_llm_dir():
    bundled = os.path.join(HERE, "llm")
    if os.path.isdir(bundled):
        return bundled
    try:
        import fb_platform
        return os.path.join(fb_platform.user_data_dir(), "llm")
    except Exception:
        return bundled


LLM_DIR = os.environ.get("FROSTBYTE_LLM_DIR") or _default_llm_dir()
BIN_DIR = os.path.join(LLM_DIR, "bin")
MODEL_DIR = os.path.join(LLM_DIR, "models")

# Loopback only. This server has no auth and must never be reachable off-box.
HOST = "127.0.0.1"
PORT = int(os.environ.get("FROSTBYTE_LLM_PORT", "8177"))

# Prompt and response share this window. 8192 is NOT enough for the discussion
# products: a city 7-day payload alone is ~6.2k tokens, which left 1952 for a
# six-section discussion plus X pack and truncated the JSON mid-string. Measured
# on the 8 GB RX 580 (total card usage, desktop included): 8192 -> 6.42 GB,
# 16384 -> 7.00 GB, 20480 -> 7.33 GB. 16384 is the pick — it doubles the output
# room and still leaves ~1 GB for the desktop. See the KV-cache note in the
# module docstring before raising it further.
#
# This is the FALLBACK window, used for a model that is not in LOCAL_MODELS.
# A known model carries its own `ctx`; FROSTBYTE_LLM_CTX overrides either.
CTX = int(os.environ.get("FROSTBYTE_LLM_CTX", "16384"))

# ===========================================================================
# The local models FrostByte knows how to install and serve.
#
# WHY A REGISTRY AND NOT ONE CONSTANT.  The two models want different server
# flags, different context windows and different hardware, so "the model" can
# no longer be a single path plus a single URL. Everything model-specific
# lives here; the rest of the module asks this table rather than hardcoding.
#
# WHY A 30B FITS AN 8 GB CARD AT ALL.  Qwen3-30B-A3B is Mixture-of-Experts:
# 30B total parameters but only ~3.3B active per token, spread over 128
# experts of which 8 fire. `-cmoe` parks the expert FFN tensors in host RAM
# and keeps attention, embeddings and the KV cache on the GPU. Per token the
# CPU therefore streams a couple of experts, not the whole model, so host
# memory bandwidth stops being the wall it is for a dense model split across
# the same two devices. The cost is real but bounded — expect single-digit-to-
# low-double-digit tokens/s against the 8B's fully-resident speed.
#
# PROVENANCE NOTE.  Qwen ships first-party GGUFs for 8B but never published
# one for the 2507 refresh of 30B-A3B, so that entry is Unsloth's quant of
# Qwen's weights. Instruct-2507 is the deliberate pick over the original
# hybrid-reasoning 30B-A3B: it does not emit <think> at all, which is exactly
# the failure mode the module docstring warns about.
LOCAL_MODELS = {
    "qwen3-8b": dict(
        label="Qwen3-8B",
        file="Qwen3-8B-Q4_K_M.gguf",
        url=("https://huggingface.co/Qwen/Qwen3-8B-GGUF/resolve/main/"
             "Qwen3-8B-Q4_K_M.gguf"),
        download_gb=4.9,
        ctx=16384,
        args=[],
        text_rank=4,
        vram_gb=8, ram_gb=4,
        blurb=("Small and fully GPU-resident — the fast one. Fits an 8 GB "
               "card with room to spare and answers in a couple of seconds."),
    ),
    "qwen3-30b-a3b": dict(
        label="Qwen3-30B-A3B-Instruct",
        file="Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf",
        url=("https://huggingface.co/unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF"
             "/resolve/main/Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf"),
        download_gb=17.3,
        # Measured on the 8 GB RX 580 + 7600X at this window: 3.72 GB of VRAM
        # and ~17 GB of resident RAM, generating at ~19 tok/s. That leaves
        # plenty of card, so 32k is a real upgrade on the 8B's 16k rather than
        # a squeeze — the big TC payloads were the thing crowding it.
        ctx=32768,
        # -cmoe puts every expert tensor in host RAM and keeps attention,
        # embeddings and the KV cache on the GPU.
        #
        # --no-mmap is NOT optional here, and llama.cpp says so itself
        # ("tensor overrides to CPU are used with mmap enabled - consider
        # using --no-mmap"). Left mmap'd, the experts are paged off the SSD
        # instead of loaded into RAM: measured 1.09 GB VRAM / 12 GB RAM, which
        # LOOKS cheaper and benchmarks fine only while the page cache happens
        # to be warm. Cold, it faults 16 GB back off disk mid-generation.
        # Paying the RAM up front is what makes the speed predictable.
        #
        # Speed knob: lower `-ncmoe N` (N < 48) via FROSTBYTE_LLM_ARGS to pull
        # expert layers back onto the card while VRAM lasts.
        args=["-cmoe", "--no-mmap"],
        text_rank=1,
        vram_gb=8, ram_gb=24,
        blurb=("Far better reasoning — 30B total, ~3.3B active per token, with "
               "the experts in system RAM. Much slower per token, and wants "
               "~24 GB of free RAM."),
    ),
    # The vision sibling of the entry above: same MoE shape, same -cmoe/no-mmap
    # footprint, plus a projector (mmproj) that lets the one server read images.
    # One model for text AND vision is the point -- a second vision server does
    # not fit beside the 30B on an 8 GB card, and alternating two 18 GB models
    # between the text and image calls of one discussion would reload each time.
    # Qwen's own GGUFs. The F16 projector over Q8_0: it is the part that turns
    # pixels into tokens, and 0.4 GB is cheap insurance on what it sees.
    "qwen3-vl-30b-a3b": dict(
        label="Qwen3-VL-30B-A3B-Instruct",
        file="Qwen3VL-30B-A3B-Instruct-Q4_K_M.gguf",
        url=("https://huggingface.co/Qwen/Qwen3-VL-30B-A3B-Instruct-GGUF"
             "/resolve/main/Qwen3VL-30B-A3B-Instruct-Q4_K_M.gguf"),
        mmproj="mmproj-Qwen3VL-30B-A3B-Instruct-F16.gguf",
        mmproj_url=("https://huggingface.co/Qwen/Qwen3-VL-30B-A3B-Instruct-GGUF"
                    "/resolve/main/mmproj-Qwen3VL-30B-A3B-Instruct-F16.gguf"),
        download_gb=19.6,
        ctx=32768,
        args=["-cmoe", "--no-mmap"],
        # Qwen's recommended sampling for the VL Instruct models. Without the
        # presence penalty, at FrostByte's default 0.3, both structured image
        # reads looped inside a JSON string until max_tokens (EP172026 bake-off).
        sampling=dict(temperature=0.7, top_p=0.8, top_k=20,
                      presence_penalty=1.5),
        # Writes well (2nd for text) but misreads imagery: on EP172026 it
        # called a single-eyewall Cat 5 a concentric eyewall and its growing
        # canopy "warming". Last for vision, behind Gemma.
        text_rank=2, vision_rank=2,
        vram_gb=8, ram_gb=26,
        blurb=("Qwen's 30B with a vision projector. Writes nearly as well as "
               "the text 30B, but its satellite reads were unreliable in "
               "testing — Gemma 4 is the pick for imagery."),
    ),
    # Google's own quantization-aware Q4_0: MoE, 26B total and ~4B active, so
    # it runs the same way as the Qwen MoEs above with ~4 GB less RAM. The
    # image reader: it does the TC discussion's microwave and infrared reads,
    # and the text model writes from its findings (the server swaps between
    # them, one model resident at a time).
    "gemma-4-26b-a4b": dict(
        label="Gemma-4-26B-A4B-it",
        file="gemma-4-26B_q4_0-it.gguf",
        url=("https://huggingface.co/google/gemma-4-26B-A4B-it-qat-q4_0-gguf"
             "/resolve/main/gemma-4-26B_q4_0-it.gguf"),
        mmproj="gemma-4-26B-it-mmproj.gguf",
        mmproj_url=("https://huggingface.co/google/gemma-4-26B-A4B-it-qat-q4_0-"
                    "gguf/resolve/main/gemma-4-26B-it-mmproj.gguf"),
        download_gb=15.6,
        ctx=32768,
        args=["-cmoe", "--no-mmap"],
        # Won the EP172026 imagery bake-off; its prose repeated a stale NHC
        # line, so it is third for text.
        text_rank=3, vision_rank=1,
        vram_gb=8, ram_gb=20,
        blurb=("Google's MoE with vision — 26B total, ~4B active per token, "
               "experts in system RAM like the Qwen 30Bs, and a little lighter "
               "on memory. Reads satellite imagery locally."),
    ),
}
DEFAULT_LOCAL_MODEL = "qwen3-8b"

# Kept as a name for back-compat: fetch_model(url=...) callers and anything
# reading the old constant still work.
DEFAULT_MODEL_URL = LOCAL_MODELS[DEFAULT_LOCAL_MODEL]["url"]

# Cold start is dominated by moving the weights across PCIe to the card. The
# MoE model loads far more than that from disk, so the ceiling is generous.
# Quiet, the 30B is up in about a minute (a wake from sleep measured 58 s,
# 2026-09-24). While the GUI was starting its first builds, a spawn went past
# the old 300 s ceiling, and the TC discussion lost its write after gathering
# every piece of guidance. So the ceiling matches REQUEST_TIMEOUT_S: waiting
# costs a background lane minutes, and giving up costs the whole product.
SPAWN_TIMEOUT_S = float(os.environ.get("FROSTBYTE_LLM_SPAWN_TIMEOUT", "600"))
REQUEST_TIMEOUT_S = float(os.environ.get("FROSTBYTE_LLM_TIMEOUT", "600"))
# Idle seconds after which llama-server unloads its model and sleeps. Awake,
# the 30B MoE holds ~19 GB of host RAM (-cmoe with --no-mmap is anonymous
# memory, and most of it never shows in the server's RSS) plus the card, and a
# server orphaned by a killed app held all of it for hours (2026-09-24).
# Asleep it is ~170 MB. /health stays "ok", /props still names the model (with
# is_sleeping), and the next request wakes it by itself -- a reload well inside
# REQUEST_TIMEOUT_S -- so nothing here has to know it slept. A discussion batch
# sends requests seconds apart and never trips it. 0 or less keeps the model
# resident, as before.
SLEEP_IDLE_S = int(float(os.environ.get("FROSTBYTE_LLM_SLEEP", "300")))
# How long to wait on a child we have just terminated, only so the OS can
# clear it out of the process table. A model server that ignores SIGTERM for
# this long is not worth blocking a render on.
REAP_TIMEOUT_S = 5.0

_proc = None            # llama-server we started (None if adopted or not running)
_WARNED = set()         # one-shot config warnings, so hot paths don't spam


# ===========================================================================
# Claude-side request tuning  (moved here from fb_ai so this module owns all
# of the model plumbing; fb_ai re-exports both names for existing callers.)
# ===========================================================================
def tuning(model_id, effort=None):
    """Per-model request kwargs for thinking/effort.

    These parameters are NOT universal and getting them wrong is a hard 400,
    not a soft degrade. Adaptive thinking and `output_config.effort` exist on
    the current frontier models (Opus 5 / 4.8, Sonnet 5, Fable 5); Haiku 4.5 —
    which is in FrostByte's model picker as the cheap option — accepts neither
    and rejects the request outright. So anything not known to support them
    gets a plain request with no thinking block and no effort hint.
    """
    mid = (model_id or "").lower()
    modern = any(k in mid for k in ("opus-5", "opus-4-8", "opus-4-7",
                                    "sonnet-5", "fable-5", "mythos-5"))
    if not modern:
        return {}
    kw = {"thinking": {"type": "adaptive"}}
    if effort:
        kw["output_config"] = {"effort": effort}
    return kw


def _merge_output_config(kw, fmt):
    """Fold a response-format spec into whatever output_config `tuning` built,
    so the effort hint and the JSON schema can coexist in one parameter."""
    cfg = dict(kw.pop("output_config", {}) or {})
    cfg["format"] = fmt
    kw["output_config"] = cfg
    return kw


# ===========================================================================
# Discovery — what is actually installed
# ===========================================================================
def server_bin():
    """Path to `llama-server`, or None. Checks the bundled copy first so a
    FrostByte install is self-contained, then PATH for a system build."""
    name = "llama-server"
    try:
        import fb_platform
        name = fb_platform.exe(name)       # llama-server.exe on Windows
    except Exception:
        pass
    local = os.path.join(BIN_DIR, name)
    # os.access(X_OK) is meaningless on Windows (it reports True for any
    # readable file), so only gate on it where it means something.
    if os.path.isfile(local) and (os.name != "posix" or os.access(local, os.X_OK)):
        return local
    return shutil.which(name)


def installed_models():
    """Registry keys whose weights are actually present, largest model first."""
    out = []
    for key, spec in LOCAL_MODELS.items():
        if os.path.isfile(os.path.join(MODEL_DIR, spec["file"])):
            out.append(key)
    return sorted(out, key=lambda k: LOCAL_MODELS[k]["download_gb"], reverse=True)


def _candidates(task):
    """Installed registry models that can serve `task`, best first.

    Ranked by `text_rank` / `vision_rank` rather than size: the EP172026
    bake-off (2026-09-22) split the jobs -- Gemma 4 read the imagery right
    where Qwen3-VL invented a double eyewall, and the Qwen text model wrote
    the tighter discussion. A vision candidate needs its projector on disk.
    Unranked models sort after ranked ones, largest first.
    """
    have = installed_models()
    if task == "vision":
        have = [k for k in have if LOCAL_MODELS[k].get("mmproj")
                and os.path.isfile(os.path.join(MODEL_DIR,
                                                LOCAL_MODELS[k]["mmproj"]))]
    rank = "vision_rank" if task == "vision" else "text_rank"
    return sorted(have, key=lambda k: LOCAL_MODELS[k].get(rank, 99))


def local_model_key(task="text"):
    """Which registry model serves `task`, or None when none is installed.

    FROSTBYTE_LLM_MODEL_NAME pins the text model by key and
    FROSTBYTE_LLM_VISION_MODEL the vision one. Otherwise the best-ranked
    installed model for the task wins (see _candidates). Text and vision may
    resolve to different models; the one server swaps between them.
    """
    env = ("FROSTBYTE_LLM_VISION_MODEL" if task == "vision"
           else "FROSTBYTE_LLM_MODEL_NAME")
    want = os.environ.get(env, "").strip().lower()
    have = _candidates(task)
    if want:
        if want in have:
            return want
        # Warn once per reason, not once per caller: model_ctx(), model_args()
        # and model_path() all land here on every single completion, and three
        # identical lines per request buries a cron log.
        if want not in LOCAL_MODELS:
            msg = ("{}={!r} is not a known model ({})"
                   .format(env, want, ", ".join(LOCAL_MODELS)))
        else:
            msg = ("{} is selected but not installed — falling back"
                   .format(LOCAL_MODELS[want]["label"]))
        if msg not in _WARNED:
            _WARNED.add(msg)
            log.warning("%s", msg)
    return have[0] if have else None


def local_model(task="text"):
    """The selected model's registry entry, or None for an unknown .gguf."""
    key = local_model_key(task)
    return LOCAL_MODELS[key] if key else None


def model_ctx(task="text"):
    """Context window for the selected model. Prompt and response share it."""
    env = os.environ.get("FROSTBYTE_LLM_CTX", "").strip()
    if env:
        try:
            return int(env)
        except ValueError:
            pass
    spec = local_model(task)
    return int(spec["ctx"]) if spec else CTX


def model_args(task="text"):
    """Server flags the selected model needs (MoE offload and the like)."""
    spec = local_model(task)
    return list(spec["args"]) if spec else []


def model_path(task="text"):
    """The .gguf to serve, or None.

    An explicit FROSTBYTE_LLM_MODEL path wins, then whichever registry model
    local_model_key() picked. The old 'newest .gguf in the dir' rule survives
    as the last resort so a hand-dropped model nobody told us about still runs.
    """
    key = local_model_key(task)
    if task == "vision":
        return os.path.join(MODEL_DIR, LOCAL_MODELS[key]["file"]) if key else None
    env = os.environ.get("FROSTBYTE_LLM_MODEL", "").strip()
    if env:
        return env if os.path.isfile(env) else None
    if key:
        return os.path.join(MODEL_DIR, LOCAL_MODELS[key]["file"])
    try:
        # Only finished files. An in-progress download lands as *.gguf.part and
        # is renamed on completion, so a half-fetched 5 GB model is never
        # reported as an installed backend (it would advertise itself as
        # available and then fail to load).
        # Never a projector: it is a .gguf too, and cannot be served alone.
        ggufs = [os.path.join(MODEL_DIR, f) for f in os.listdir(MODEL_DIR)
                 if f.endswith(".gguf") and "mmproj" not in f.lower()]
    except OSError:
        return None
    if not ggufs:
        return None
    # Multi-part GGUFs (-00001-of-0000N) must be opened at part 1; llama.cpp
    # pulls in the siblings itself. Picking a later shard fails to load.
    parts = [p for p in ggufs if re.search(r"-0*1-of-\d+\.gguf$", p)]
    if parts:
        return max(parts, key=os.path.getmtime)
    whole = [p for p in ggufs if not re.search(r"-\d+-of-\d+\.gguf$", p)]
    return max(whole or ggufs, key=os.path.getmtime)


def have_local():
    """True when a local model could be served (binary + weights present)."""
    return bool(server_bin()) and bool(model_path())


def mmproj_path(task="text"):
    """The task's model's projector .gguf when it is installed, else None.
    A text model that has one is served with it too, so a box whose text and
    vision picks are the same model never swaps."""
    spec = local_model(task)
    if not spec or not spec.get("mmproj"):
        return None
    p = os.path.join(MODEL_DIR, spec["mmproj"])
    return p if os.path.isfile(p) else None


def have_local_vision():
    """True when an installed local model can read images."""
    return bool(server_bin()) and mmproj_path("vision") is not None


def have_claude():
    """True when the Anthropic path is usable (SDK importable + key set)."""
    try:
        import anthropic                                   # noqa: F401
    except Exception:
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def backends():
    return {"local": have_local(), "claude": have_claude()}


def resolve_backend(task="text"):
    """Which backend to use for this task kind, or None if none can serve it.

    Vision goes local only when the selected model has its projector installed;
    a text-only model reported as a vision backend is a control that can only
    fail. With a text-only model a `local` setting falls through to Claude for
    images rather than graying the control out -- the caller that must stay
    local passes backend="local" to complete() instead.
    """
    choice = (os.environ.get("FROSTBYTE_AI_BACKEND") or "auto").strip().lower()
    if task == "vision":
        if choice != "claude" and have_local_vision():
            return "local"
        return "claude" if have_claude() else None
    if choice == "local":
        return "local" if have_local() else None
    if choice == "claude":
        return "claude" if have_claude() else None
    # auto: free/offline first, paid second.
    if have_local():
        return "local"
    return "claude" if have_claude() else None


def available(task="text"):
    return resolve_backend(task) is not None


def unavailable_reason(task="text"):
    """Short, plain-English why-not for a disabled control's tooltip."""
    if available(task):
        return ""
    if task == "vision":
        return ("Reading an image needs a vision-capable engine, and the "
                "text-only local models cannot see. Install the local "
                "Gemma-4-26B-A4B in Settings (python3 fb_llm.py --fetch "
                "gemma-4-26b-a4b), or add an Anthropic API key.")
    choice = (os.environ.get("FROSTBYTE_AI_BACKEND") or "auto").strip().lower()
    if choice == "local":
        return ("The local AI model isn't installed. Download it from Settings, "
                "or switch the AI backend to Claude and add an API key.")
    if choice == "claude":
        return ("Add your own Anthropic API key in Settings to turn this on. "
                "It's optional — everything else in FrostByte works without it.")
    return ("No AI engine is set up yet. Either download the built-in local "
            "model from Settings, or add an Anthropic API key — both work, and "
            "everything else in FrostByte runs fine without either.")


# The most recent reason `complete()` gave up, PER THREAD. See last_error().
#
# Thread-local and not a plain global because AI runs overlap: the GUI's
# _run_ai keeps its workers in a set and starts each one immediately, so a
# city discussion and a TC discussion can be inside complete() at the same
# moment. On a module global, the second call's entry would blank the first
# call's reason and the first would narrate "" -- back to the dead end this
# exists to remove -- or, worse, narrate the other product's failure. Each
# caller reads the reason on the same thread that ran the call (llm_discussion
# warns inline, right after complete() returns), so per-thread is exactly the
# scope that matches.
_ERR = threading.local()


def last_error():
    """Plain-English reason THIS THREAD's most recent `complete()` returned None.

    `complete()` never raises and says nothing in its return value about why,
    which is the right contract for a caller that falls back -- but it left the
    only account of the failure in a log record, and the GUI's in-process paths
    have no visible log. A narration line that says "see the log above" is then
    pointing at nothing. So the reason is kept here too, for that line to read.
    Empty when this thread's last call succeeded, or when none has run yet.
    """
    return getattr(_ERR, "msg", "")


def clear_last_error():
    """Forget this thread's last failure, so a later `last_error()` read cannot
    report a reason that belongs to an earlier, unrelated call."""
    _ERR.msg = ""


def _fail(msg, *args):
    """Log a failure, remember it for `last_error()`, and return None."""
    _ERR.msg = (msg % args) if args else msg
    log.warning("%s", _ERR.msg)
    return None


def engine_label_local(task="text"):
    """Name of the local model, for a footer or a status line.

    A known model gets its registry label; an unknown hand-dropped .gguf falls
    back to its filename, which is all we can honestly say about it.
    """
    spec = local_model(task)
    if spec:
        return "Local ({})".format(spec["label"])
    p = model_path(task)
    return "Local ({})".format(os.path.basename(p).replace(".gguf", "")
                               if p else "llama.cpp")


def engine_label(task="text"):
    """Human-readable name of the engine that would serve this task."""
    be = resolve_backend(task)
    if be == "local":
        return engine_label_local(task)
    if be == "claude":
        return "Claude ({})".format(claude_model())
    return "unavailable"


def claude_model():
    """The Claude model id every AI feature should use (user's Settings choice)."""
    return (os.environ.get("FROSTBYTE_AI_MODEL")
            or os.environ.get("FROSTBYTE_BRIEFING_MODEL")
            or DEFAULT_CLAUDE_MODEL)


# ===========================================================================
# Local server lifecycle
# ===========================================================================
def _url(path):
    return "http://{}:{}{}".format(HOST, PORT, path)


def _get_json(path, timeout=2.0):
    try:
        with urllib.request.urlopen(_url(path), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def server_healthy():
    """True when a llama-server on our port is loaded and ready.

    /health returns 503 while the model is still loading, which urllib raises
    as HTTPError — so 'not yet' and 'not there' both land as False, which is
    what callers want.
    """
    return (_get_json("/health") or {}).get("status") == "ok"


# An integrated GPU shows up as a full Vulkan device with a huge "free" figure,
# because it is reporting host RAM. llama.cpp names it after the CPU, which is
# the tell. On this dev box the RX 580 is Vulkan0 (8 GB) and the 7600X's
# Raphael iGPU is Vulkan1 (24 GB) — left to itself llama.cpp would split the
# model across both and run half of it on the slower shared-memory device.
_IGPU_MARKERS = ("processor", "raphael", "mendocino", "radeon graphics",
                 "uhd graphics", "iris", "llvmpipe", "swiftshader")


def list_devices():
    """[(id, name, total_mib)] from llama.cpp, best-effort."""
    binary = server_bin()
    if not binary:
        return []
    try:
        out = subprocess.run([binary, "--list-devices"], capture_output=True,
                             text=True, timeout=30).stdout
    except Exception:                                      # noqa: BLE001
        return []
    devs = []
    for m in re.finditer(r"^\s*(\w+\d+):\s*(.+?)\s*\((\d+)\s*MiB", out,
                         re.MULTILINE):
        devs.append((m.group(1), m.group(2), int(m.group(3))))
    return devs


def pick_device():
    """Device id to pin the model to, or None to let llama.cpp decide.

    Prefers a discrete GPU; falls back to whatever is there. FROSTBYTE_LLM_DEVICE
    overrides (set it to "none" to force CPU-only).
    """
    env = os.environ.get("FROSTBYTE_LLM_DEVICE", "").strip()
    if env:
        return env
    devs = list_devices()
    if not devs:
        return None
    discrete = [d for d in devs
                if not any(k in d[1].lower() for k in _IGPU_MARKERS)]
    if not discrete:
        return None
    # Largest VRAM among the real GPUs. Comparing across the iGPU would pick
    # wrong, which is exactly why it was filtered out first.
    return max(discrete, key=lambda d: d[2])[0]


def server_log_path():
    """Where llama-server's own output goes: <cache>/llm/llama-server.log, and
    the previous start's at .1. It used to go to /dev/null, which left a spawn
    that ran past SPAWN_TIMEOUT_S with nothing to say why (2026-09-24)."""
    try:
        import fb_paths
        d = os.path.join(fb_paths.CACHE_DIR, "llm")
    except Exception:                                      # noqa: BLE001
        import tempfile
        d = tempfile.gettempdir()
    return os.path.join(d, "llama-server.log")


def _mem_note():
    """One line of what the machine had to spare -- the usual reason a load
    is slow. Linux reads /proc; elsewhere psutil if it is there."""
    try:
        with open("/proc/meminfo") as f:
            kb = {k: int(v.split()[0]) for k, v in
                  (ln.split(":", 1) for ln in f if ":" in ln)}
        load = os.getloadavg()
        return ("RAM available %.1f GB of %.1f, swap used %.1f GB, load %.1f %.1f %.1f"
                % (kb["MemAvailable"] / 1048576, kb["MemTotal"] / 1048576,
                   (kb["SwapTotal"] - kb["SwapFree"]) / 1048576, *load))
    except Exception:                                      # noqa: BLE001
        pass
    try:
        import psutil
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        return ("RAM available %.1f GB of %.1f, swap used %.1f GB"
                % (vm.available / 2**30, vm.total / 2**30, sw.used / 2**30))
    except Exception:                                      # noqa: BLE001
        return "memory: unknown"


def _open_server_log(cmd):
    """Rotate the last start's log to .1 and open a fresh one with a header.
    None when it cannot be written -- the server then logs nowhere, as before,
    rather than not starting."""
    path = server_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path):
            os.replace(path, path + ".1")
        fh = open(path, "ab", 0)                           # O_APPEND: shared
        fh.write(("=== %s  started by pid %d\n=== %s\n=== %s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S %Z"), os.getpid(),
            " ".join(cmd), _mem_note())).encode("utf-8", "replace"))
        return fh
    except OSError:
        return None


def _server_log_note(fh, msg):
    """Append FrostByte's own line (ready / gave up) under the server's."""
    if fh is None:
        return
    try:
        fh.write(("=== %s  %s; %s\n" % (time.strftime("%H:%M:%S"), msg,
                                        _mem_note())).encode("utf-8", "replace"))
    except OSError:
        pass


_FLAG_CACHE = {}


def _supports_flag(binary, flag):
    """Whether this llama-server knows `flag`. A build off PATH can predate a
    flag, and an unknown one makes the server exit before it ever listens --
    a missing idle sleep is a far smaller loss than no local model at all."""
    if binary not in _FLAG_CACHE:
        try:
            out = subprocess.run([binary, "--help"], capture_output=True,
                                 text=True, timeout=15)
            _FLAG_CACHE[binary] = out.stdout + out.stderr
        except Exception:                                  # noqa: BLE001
            _FLAG_CACHE[binary] = ""
    return flag in _FLAG_CACHE[binary]


def _spawn_server(task="text"):
    """Start llama-server and block until it answers /health. Returns bool."""
    global _proc
    binary, mdl = server_bin(), model_path(task)
    if not binary or not mdl:
        return False

    cmd = [
        binary,
        "-m", mdl,
        "--host", HOST, "--port", str(PORT),
        "--ctx-size", str(model_ctx(task)),
        # Offload every layer; the whole point of this build is the GPU. On a
        # card too small for the model llama.cpp spills to host RAM by itself
        # rather than failing, so this stays safe on smaller hardware.
        "-ngl", "99",
        # One slot. Concurrent requests would split the KV cache into
        # per-slot shards, and half a context is not enough for a discussion.
        "--parallel", "1",
        "--no-warmup",
        # q8_0 KV halves the cache against the f16 default at no quality cost
        # worth measuring, and on an 8 GB card that headroom is the difference
        # between fitting and spilling into host RAM. Flash attention is what
        # makes a quantized cache possible; 'auto' falls back on its own if
        # the Vulkan driver cannot do it.
        "-fa", "auto",
        "-ctk", os.environ.get("FROSTBYTE_LLM_KV", "q8_0"),
        "-ctv", os.environ.get("FROSTBYTE_LLM_KV", "q8_0"),
    ]
    if SLEEP_IDLE_S > 0 and _supports_flag(binary, "--sleep-idle-seconds"):
        cmd += ["--sleep-idle-seconds", str(SLEEP_IDLE_S)]
    dev = pick_device()
    if dev:
        # Pin to one real GPU. Without this llama.cpp offloads across every
        # Vulkan device it can see, including the CPU's integrated one.
        cmd += ["-dev", dev, "-sm", "none"]
    mm = mmproj_path(task)
    if mm:
        # Serve the projector so this one process reads images too. Capped per
        # image: a 1024 px frame is ~1k tokens to Qwen3-VL, and three of them
        # must leave the 32k window room for the prompt and the JSON answer.
        cmd += ["--mmproj", mm, "--image-max-tokens",
                os.environ.get("FROSTBYTE_LLM_IMAGE_TOKENS", "1280")]
    # Model-specific flags (MoE expert offload) before the user's, so
    # FROSTBYTE_LLM_ARGS can still override them — that is the -ncmoe knob.
    cmd.extend(model_args(task))
    extra = os.environ.get("FROSTBYTE_LLM_ARGS", "").split()
    cmd.extend(extra)

    log.info("starting llama-server: %s", " ".join(cmd))
    slog = None
    try:
        # Own process group, so killing the GUI's job group cannot take the
        # shared server down under a cron run that is still using it. On
        # Windows the equivalent is a new process group flag, and
        # CREATE_NO_WINDOW keeps a console from flashing up on every spawn.
        _kw = {}
        if os.name == "posix":
            _kw["start_new_session"] = True
        else:
            _kw["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        slog = _open_server_log(cmd)
        sink = slog if slog is not None else subprocess.DEVNULL
        _proc = subprocess.Popen(cmd, stdout=sink, stderr=sink, **_kw)
    except Exception as e:                                 # noqa: BLE001
        _fail("the local model server would not start (%s: %s)",
              type(e).__name__, e)
        _server_log_note(slog, "would not start (%s: %s)" % (type(e).__name__, e))
        if slog is not None:
            slog.close()
        _proc = None
        return False

    t0 = time.time()
    deadline = t0 + SPAWN_TIMEOUT_S
    try:
        return _await_server(mdl, deadline, t0, slog)
    finally:
        # The child has its own copy of the descriptor; ours only writes notes.
        if slog is not None:
            slog.close()


def _await_server(mdl, deadline, t0, slog):
    """_spawn_server's wait for the child it just started to answer /health."""
    global _proc
    while time.time() < deadline:
        if server_healthy():
            if not _child_owns_port(_proc):
                # Lost a spawn race: the healthy server is a sibling's, and our
                # child is dying on the busy port. Writing OUR pid to the
                # pidfile here orphaned the real server for 22 h on 2026-09-22 --
                # the last user out "stopped" this dead child and deleted the
                # file, leaving ~23 GB pinned with nobody able to reclaim it.
                log.info("llama-server on %s:%s belongs to a sibling; adopting",
                         HOST, PORT)
                _server_log_note(slog, "port already served by a sibling; "
                                       "this start stood down")
                try:
                    _proc.terminate()
                    # And reap it. terminate() alone leaves a <defunct> entry
                    # on whoever spawned it: the GUI collected one per refused
                    # model swap on 2026-09-23, and a launcher that stays up
                    # for days would collect one per attempt forever.
                    _proc.wait(timeout=REAP_TIMEOUT_S)
                except Exception:                          # noqa: BLE001
                    pass
                _proc = None
                return True
            log.info("llama-server ready on %s:%s after %.0f s", HOST, PORT,
                     time.time() - t0)
            _server_log_note(slog, "ready after %.0f s" % (time.time() - t0))
            # Record ownership somewhere every process can see, so whoever
            # happens to be last out can shut it down.
            try:
                with open(_pidfile_path(), "w") as f:
                    f.write(str(_proc.pid))
            except OSError:
                pass
            return True
        if _proc.poll() is not None:
            # Died during load — almost always out of VRAM or a corrupt gguf.
            # poll() has already reaped it; nothing is left to wait on.
            _server_log_note(slog, "died while loading (rc=%s) after %.0f s"
                             % (_proc.returncode, time.time() - t0))
            _fail("the local model server died while loading %s (rc=%s) — "
                  "usually not enough memory, or a damaged .gguf",
                  os.path.basename(mdl), _proc.returncode)
            _proc = None
            return False
        time.sleep(0.5)
    _server_log_note(slog, "gave up waiting after %.0f s (still loading)"
                     % (time.time() - t0))
    _fail("the local model server did not finish loading %s within %.0fs — "
          "raise FROSTBYTE_LLM_SPAWN_TIMEOUT if this model is simply slow off "
          "a cold disk (its log: %s)", os.path.basename(mdl), SPAWN_TIMEOUT_S,
          server_log_path())
    return False


# ---------------------------------------------------------------------------
# Who is using the shared server.
#
# The server is deliberately shared: whoever needs it first starts it, everyone
# else adopts it. That makes shutdown the hard part. FrostByte runs multiple
# products in parallel, so "the process that started it kills it on exit" is
# wrong — the first job to finish would tear the server down mid-request for
# every sibling still talking to it, and the symptom (one product in a batch
# failing, unreproducibly) is miserable to chase.
#
# So users register their PID in a small file and the last one out turns off
# the lights. Stale entries from crashed processes are filtered with kill(0),
# and the file is flock'd because two jobs starting together would otherwise
# read-modify-write over each other.
# ---------------------------------------------------------------------------
def _lock_path():
    import tempfile
    return os.path.join(tempfile.gettempdir(), "fb_llm_serve.{}.lock".format(PORT))


def _lock_file(f):
    """Block until this process holds the exclusive lock on open file `f`.

    flock where it exists. Windows has no fcntl, and a bare `import fcntl`
    there used to throw out of every exit's stop_server, so the registry was
    never updated and the server outlived the app. There the lock is a
    one-byte msvcrt lock at offset 0. Windows byte locks are mandatory, but
    only against OTHER handles, so the holder still reads and writes the file
    freely. LK_LOCK gives up after about 10 s of retries, and a sibling's
    request can hold the lock longer than that, so retry to get flock's
    wait-forever. Raises ImportError where neither lock exists.
    """
    try:
        import fcntl
    except ImportError:
        fcntl = None
    if fcntl is not None:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        return
    import errno
    import msvcrt
    while True:
        os.lseek(f.fileno(), 0, os.SEEK_SET)   # msvcrt locks from the fd position
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            return
        except OSError as e:
            if e.errno not in (errno.EDEADLK, errno.EACCES):
                raise


def _unlock_file(f):
    """Release _lock_file's lock. flock needs nothing, because closing releases
    it. Windows releases a byte lock at close only "eventually", so the msvcrt
    lock is dropped explicitly, after a flush so that the next holder reads
    what we wrote."""
    try:
        import fcntl                                   # noqa: F401
        return
    except ImportError:
        pass
    try:
        import msvcrt
        f.flush()
        os.lseek(f.fileno(), 0, os.SEEK_SET)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except (ImportError, OSError, ValueError):
        pass


class _server_lock:
    """Cross-process exclusive lock around one local request (flock, or msvcrt
    on Windows). Where neither exists the old unlocked behavior stands."""

    def __enter__(self):
        self._f = None
        try:
            self._f = open(_lock_path(), "a")
            _lock_file(self._f)
        except (ImportError, OSError):
            if self._f is not None:
                self._f.close()
            self._f = None
        return self

    def __exit__(self, *a):
        if self._f is not None:
            _unlock_file(self._f)
            self._f.close()                  # closing releases the flock


def _registry_path():
    import tempfile
    return os.path.join(tempfile.gettempdir(), "fb_llm_users.{}".format(PORT))


def _pidfile_path():
    import tempfile
    return os.path.join(tempfile.gettempdir(), "fb_llm_server.{}".format(PORT))


def _server_pid():
    """PID of a llama-server WE started, or None.

    Ownership has to be transferable, not tied to whoever holds the Popen
    handle: the starter often exits while siblings are still using the server,
    and if ownership died with it nothing would ever reclaim the ~5.5 GB of
    VRAM. So the PID goes in a file and the last user out does the shutdown.

    The cmdline is re-checked before the PID is trusted — PIDs are recycled, and
    a stale pidfile must never point the terminate at an unrelated process.
    """
    try:
        with open(_pidfile_path()) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None
    # Validate that the pid is still OUR server and not a recycled number.
    # /proc is Linux-only; psutil answers the same question anywhere and is
    # already a dependency.
    try:
        import psutil
        cmd = " ".join(psutil.Process(pid).cmdline())
    except Exception:
        try:
            with open("/proc/{}/cmdline".format(pid), "rb") as f:
                cmd = f.read().decode("utf-8", "ignore")
        except OSError:
            return None
    return pid if ("llama-server" in cmd and str(PORT) in cmd) else None


def _child_owns_port(proc):
    """True when `proc` is alive and is the process listening on PORT."""
    if proc is None or proc.poll() is not None:
        return False
    try:
        import psutil
        conns = psutil.Process(proc.pid).net_connections(kind="tcp")
    except Exception:                                      # noqa: BLE001
        # Cannot tell; a live child is the old assumption and still usually right.
        return True
    return any(c.status == psutil.CONN_LISTEN and c.laddr
               and c.laddr.port == PORT for c in conns)


def _alive(pid):
    if os.name != "posix":
        # os.kill(pid, 0) is not a probe on Windows: TerminateProcess ends the
        # process. The registry sweep would kill every FrostByte user,
        # including this app. When psutil cannot answer, assume the process is
        # alive: a user left in the list only keeps the server up.
        try:
            import psutil
            return psutil.pid_exists(pid)
        except Exception:                                  # noqa: BLE001
            return True
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError, PermissionError) as e:
        # EPERM means it exists but is not ours — still alive.
        return isinstance(e, PermissionError)
    return True


def _update_registry(add=None, drop=None):
    """Rewrite the user list, dropping dead PIDs. Returns the live list."""
    path = _registry_path()
    try:
        with open(path, "a+") as f:
            try:
                _lock_file(f)
            except (ImportError, OSError):
                pass                                   # no locking: still works
            try:
                f.seek(0)
                pids = set()
                for line in f.read().split():
                    try:
                        pids.add(int(line))
                    except ValueError:
                        continue
                pids = {p for p in pids if _alive(p)}
                if add is not None:
                    pids.add(add)
                if drop is not None:
                    pids.discard(drop)
                f.seek(0)
                f.truncate()
                f.write("\n".join(str(p) for p in sorted(pids)))
                return pids
            finally:
                _unlock_file(f)
    except OSError:
        # Registry unavailable (read-only tmp, etc.) — fall back to the old
        # single-owner behavior rather than failing the completion.
        return set()


def loaded_model_path():
    """The .gguf a live server actually has loaded, or None if nothing is up."""
    return (_get_json("/props") or {}).get("model_path")


def ensure_server(task="text"):
    """Make sure a local server is up, serving the model we actually want.

    Adopts one already listening — but only after checking WHICH model it has.
    With two installable models the adopt-anything rule silently answers a
    30B request from a running 8B, and the caller cannot tell: the reply is
    well-formed, just from the wrong (and much weaker) model. So a mismatch
    forces a restart, even though that costs a cold load.

    Restarting is rude to a sibling job mid-request, which is the price of
    getting the right model. Batches that mix models will thrash; pin one with
    FROSTBYTE_LLM_MODEL_NAME for the run if that ever bites.
    """
    if not (have_local_vision() if task == "vision" else have_local()):
        _fail("%s", unavailable_reason(task)
              or "no local model is installed for this task")
        return False

    def _mismatch():
        """The live server is serving something other than what we want."""
        props = _get_json("/props") or {}
        want, got = model_path(task), props.get("model_path")
        if want and got and os.path.abspath(want) != os.path.abspath(got):
            return True
        # Right weights, but started without the projector (by an older
        # FrostByte, or before the mmproj finished downloading): every image
        # request would fail, so it counts as the wrong server.
        vis = (props.get("modalities") or {}).get("vision")
        return bool(mmproj_path(task)) and vis is False

    if server_healthy():
        if not _mismatch():
            _update_registry(add=os.getpid())
            return True
        log.info("restarting llama-server: have %s, want %s%s",
                 os.path.basename(loaded_model_path() or "?"),
                 os.path.basename(model_path(task) or "?"),
                 " with vision" if mmproj_path(task) else "")
        stop_server(force=True)
    ok = _spawn_server(task)
    # A lost spawn race (GUI and cron starting together) shows up as a dead
    # child on a port that is now healthy. That is a success, not a failure.
    ok = ok or server_healthy()
    if ok and _mismatch():
        # We could not get our model onto the port. The usual cause is a
        # llama-server started outside FrostByte, which stop_server will not
        # kill — so the restart above was a no-op and the port still belongs to
        # someone else's model. Serving it silently is the one outcome worth
        # refusing: the caller would get fluent output from the wrong model.
        _fail("port %s is serving %s and would not give it up for %s — "
              "refusing to answer from the wrong model. Stop that server "
              "(fb_llm.py --stop) or set FROSTBYTE_LLM_PORT.", PORT,
              os.path.basename(loaded_model_path() or "?"),
              os.path.basename(model_path(task) or "?"))
        return False
    if ok:
        _update_registry(add=os.getpid())
    return ok


def stop_server(force=False):
    """Release our claim on the server, stopping it if we were the last user.

    Any FrostByte process can do the shutdown, not just the one that spawned
    it — ownership lives in a pidfile precisely so the server cannot outlive
    every user and sit on the GPU forever. A server started outside FrostByte
    (no pidfile of ours) is never touched.
    """
    global _proc
    remaining = _update_registry(drop=os.getpid())
    others = {p for p in remaining if p != os.getpid()}
    if others and not force:
        log.info("leaving llama-server up for %d other user(s)", len(others))
        _proc = None
        return

    # A dead _proc (a child that lost a spawn race) must not stand in for the
    # pidfile: killing it is a no-op, and the unlink below would then orphan
    # the real server.
    pid = (_proc.pid if _proc is not None and _proc.poll() is None
           else _server_pid())
    if pid is None:
        _proc = None
        return
    try:
        # SIGTERM/SIGKILL do not exist on Windows; psutil maps terminate()
        # and kill() onto whatever the OS actually provides.
        if os.name == "posix":
            os.kill(pid, signal.SIGTERM)
        else:
            import psutil
            psutil.Process(pid).terminate()
        for _ in range(20):                                # up to 10 s
            time.sleep(0.5)
            if not _alive(pid):
                break
        else:
            if os.name == "posix":
                os.kill(pid, signal.SIGKILL)
            else:
                import psutil
                psutil.Process(pid).kill()
    except (OSError, ProcessLookupError):
        pass
    try:
        os.unlink(_pidfile_path())
    except OSError:
        pass
    _proc = None


atexit.register(stop_server)


# ===========================================================================
# Completion
# ===========================================================================
def _used_path():
    import tempfile
    return os.path.join(tempfile.gettempdir(), "fb_llm_used.{}".format(PORT))


def _busy_path(pid=None):
    import tempfile
    return os.path.join(tempfile.gettempdir(),
                        "fb_llm_busy.{}.{}".format(PORT, pid or os.getpid()))


def _mark_used():
    try:
        with open(_used_path(), "a"):
            pass
        os.utime(_used_path(), None)
    except OSError:
        pass


def _busy_elsewhere():
    """A request in flight in ANY FrostByte process: its busy marker exists
    and its pid is alive (a marker a killed job left behind is ignored)."""
    import glob
    for p in glob.glob(_busy_path("*")):
        try:
            pid = int(p.rsplit(".", 1)[1])
        except ValueError:
            continue
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            try:
                os.remove(p)
            except OSError:
                pass
    return False


def _post_json(path, payload, timeout):
    req = urllib.request.Request(
        _url(path), data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    # Marked for the idle watchdog (reap_idle): used now, and busy until the
    # reply is in, so a minutes-long discussion is never cut off as idle.
    _mark_used()
    try:
        with open(_busy_path(), "w"):
            pass
    except OSError:
        pass
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    finally:
        _mark_used()
        try:
            os.remove(_busy_path())
        except OSError:
            pass


def _server_sleeps_itself():
    """True when the server was started with llama.cpp's own idle sleep."""
    binary = server_bin()
    return bool(binary and SLEEP_IDLE_S > 0
                and _supports_flag(binary, "--sleep-idle-seconds"))


def reap_idle(idle_s=None):
    """Stop OUR llama-server when nothing has used it for `idle_s` seconds
    (SLEEP_IDLE_S). Returns True when it stopped one.

    The idle sleep above assumed llama.cpp's --sleep-idle-seconds; the
    binary shipped in llm/bin does not have it, so the flag was never passed
    and the model sat in memory all day -- ~16 GB of it in GPU-pinned host
    RAM the kernel's OOM table never shows (2026-10-02, the box went down
    with it parked). The GUI calls this once a minute. A request in flight
    anywhere holds it off; the next ensure_server() reloads the model."""
    if idle_s is None:
        idle_s = SLEEP_IDLE_S
    if idle_s <= 0 or _server_sleeps_itself():
        return False
    if _server_pid() is None:
        return False
    if _busy_elsewhere():
        return False
    try:
        last = os.path.getmtime(_used_path())
    except OSError:
        try:
            last = os.path.getmtime(_pidfile_path())   # started, never asked
        except OSError:
            return False
    idle = time.time() - last
    if idle < idle_s:
        return False
    log.info("llama-server idle %.0f min; stopping it to give the memory "
             "back (the next request reloads the model)", idle / 60.0)
    stop_server(force=True)
    return True


def _strip_think(text):
    """Drop any <think>...</think> preamble a reasoning model emits.

    Schema calls disable thinking outright, but free-text calls leave it on
    (it measurably helps the discussion prose), and the block is internal
    scratch work that must never reach the product.
    """
    if not text:
        return text
    text = re.sub(r"(?s)<think>.*?</think>", "", text)
    # An unterminated block means generation was cut off mid-thought; keeping
    # the fragment would put raw reasoning in the output, so drop it entirely.
    if "<think>" in text:
        text = text.split("<think>", 1)[0]
    return text.strip()


def _image_tokens(img):
    """Context an image costs Qwen3-VL: one token per 32x32 px patch, capped
    by --image-max-tokens. Unreadable dimensions assume the cap."""
    cap = int(os.environ.get("FROSTBYTE_LLM_IMAGE_TOKENS", "1280"))
    try:
        import base64
        import io
        from PIL import Image
        w, h = Image.open(io.BytesIO(base64.b64decode(img["data"]))).size
        return min(cap, -(-w // 32) * -(-h // 32)) + 8
    except Exception:                                      # noqa: BLE001
        return cap + 8


def _budget_local_tokens(system, user, max_tokens, images=None, task="text"):
    """Clamp max_tokens to what is left of the local context after the prompt.

    Callers size max_tokens for Claude, where 32k output is ordinary. Here the
    prompt and the response share one 8k window, so an unclamped request is
    rejected outright by llama-server. ~3.5 chars/token is a deliberate
    under-estimate of prompt length (it over-reserves rather than under-), and
    128 tokens of slack covers the chat template's own wrapper.
    """
    approx_prompt = ((len(system) + len(user)) / 3.5
                     + sum(_image_tokens(i) for i in (images or [])))
    ctx = model_ctx(task)
    room = int(ctx - approx_prompt - 128)
    if room < 256:
        log.warning("local context (%d) is nearly full from a %d-char prompt — "
                    "the response will be truncated; raise FROSTBYTE_LLM_CTX",
                    ctx, len(system) + len(user))
        return max(room, 256)
    return min(max_tokens, room)


def _local_complete(system, user, schema, max_tokens, timeout, images=None):
    task = "vision" if images else "text"
    # Held from the model check to the answer: with text and vision on
    # different models, a sibling process swapping the server would otherwise
    # stop it under this request. The server answers one request at a time
    # (--parallel 1), so waiting here costs nothing it was not already paying.
    with _server_lock():
        if not ensure_server(task):
            # Every refusal above records its own reason, so the caller's
            # narration line can name the one that happened. The catch-all is
            # for a path that grows one later without one: silence here is what
            # told a box whose vision engine was installed and running that
            # "no AI engine could serve this request" (2026-09-23).
            return None if last_error() else _fail(
                "the local model server could not be made ready")
        return _local_request(system, user, schema, max_tokens, timeout,
                              images, task)


def _local_request(system, user, schema, max_tokens, timeout, images, task):
    max_tokens = _budget_local_tokens(system, user, max_tokens, images, task)
    if images:
        # OpenAI-style parts; llama-server decodes data URIs itself. Images
        # first, text last -- the same order the Claude path sends.
        content = [{"type": "image_url",
                    "image_url": {"url": "data:{};base64,{}".format(
                        i["media_type"], i["data"])}} for i in images]
        content.append({"type": "text", "text": user})
    else:
        content = user
    payload = {
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": content}],
        "max_tokens": max_tokens,
        # Low but not zero: greedy decoding on a quantized model has a habit of
        # locking into repetition loops mid-paragraph.
        "temperature": 0.3,
        "top_p": 0.9,
        "stream": False,
    }
    payload.update((local_model(task) or {}).get("sampling") or {})
    if schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "response", "strict": True,
                            "schema": schema},
        }

    # Thinking is OFF by default, and a schema can never turn it on.
    #
    # For a schema call it is impossible: the grammar owns the first token (see
    # the module docstring). For a free-text call it is merely a bad trade here,
    # and the failure is silent — measured on Qwen3-8B, a 200-token budget was
    # consumed entirely inside <think>, so the model never reached an answer and
    # the caller got None with nothing in the log to explain it. Prompt and
    # response already share one 8k window; spending most of it on reasoning the
    # user never sees is not worth an unbounded truncation risk. Opt back in with
    # FROSTBYTE_LLM_THINK=1 and a generous max_tokens.
    think = (schema is None
             and os.environ.get("FROSTBYTE_LLM_THINK", "").strip().lower()
             in ("1", "true", "yes"))
    payload["chat_template_kwargs"] = {"enable_thinking": think}

    try:
        resp = _post_json("/v1/chat/completions", payload, timeout)
    except Exception as e:                                 # noqa: BLE001
        return _fail("the local model did not answer (%s: %s)",
                     type(e).__name__, e)

    try:
        choice = resp["choices"][0]
        text = choice["message"]["content"]
        if choice.get("finish_reason") == "length":
            log.warning("local completion hit max_tokens (%d) — output is "
                        "truncated; raise max_tokens", max_tokens)
    except Exception:                                      # noqa: BLE001
        return _fail("the local model returned an unexpected response shape")

    text = _strip_think(text)
    if not text:
        # Almost always the budget being eaten by reasoning the caller never
        # sees. Say so, rather than returning a bare None.
        if think:
            return _fail("the local model returned nothing — thinking ate "
                         "the %d-token budget before it reached an answer; "
                         "raise max_tokens or unset FROSTBYTE_LLM_THINK",
                         max_tokens)
        return _fail("the local model returned an empty response")
    if schema is None:
        return text
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        return _fail("the local model's response was not valid JSON (%s)", e)


def _claude_complete(system, user, schema, max_tokens, effort, images, model_id,
                     timeout, cache_system=False):
    # Checked here and not only in resolve_backend(), because an explicit
    # backend="claude" bypasses resolution entirely: a keyless install with the
    # engine pinned to Claude used to build the whole request, ship it, and get
    # back an SDK TypeError about authentication methods. Say the plain thing
    # instead, before spending the round trip.
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return _fail("no Anthropic API key is set — add one in Settings, or "
                     "switch the AI engine to the local model")
    try:
        import anthropic
        client = anthropic.Anthropic()
    except Exception as e:                                 # noqa: BLE001
        return _fail("the Anthropic client would not start (%s: %s)",
                     type(e).__name__, e)

    mid = model_id or claude_model()
    kw = tuning(mid, effort=effort)
    if schema is not None:
        kw = _merge_output_config(kw, {"type": "json_schema", "schema": schema})

    content = []
    for img in (images or []):
        content.append({"type": "image",
                        "source": {"type": "base64",
                                   "media_type": img["media_type"],
                                   "data": img["data"]}})
    content.append({"type": "text", "text": user})

    # A system prompt that is stable across a session (a product catalog, a
    # station list) is worth a cache breakpoint: the first call pays for it and
    # every later one reads it back at ~10% of input price.
    sys_arg = ([{"type": "text", "text": system,
                 "cache_control": {"type": "ephemeral"}}]
               if cache_system else system)

    try:
        # Stream rather than a plain create: a long discussion with thinking
        # enabled can exceed the SDK's non-streaming request ceiling, which is
        # a hard error rather than a slow response.
        with client.messages.stream(model=mid, max_tokens=max_tokens,
                                    system=sys_arg, **kw,
                                    messages=[{"role": "user",
                                               "content": content}]) as s:
            resp = s.get_final_message()
    except Exception as e:                                 # noqa: BLE001
        # A rejected key is the one failure here a user can actually fix, and
        # in a bare exception line it reads like any other network trouble.
        # Name it, and say where the fix lives. getattr, because the class is
        # not guaranteed on an old SDK -- isinstance(e, ()) is simply False.
        if isinstance(e, getattr(anthropic, "AuthenticationError", ())):
            return _fail("Anthropic rejected the API key (401) — it has most "
                         "likely been revoked or rotated. Paste a current key "
                         "into Settings, or switch the AI engine to the local "
                         "model")
        if isinstance(e, getattr(anthropic, "RateLimitError", ())):
            return _fail("Anthropic rate-limited the request (429) — wait and "
                         "run it again")
        return _fail("the Claude call failed (%s: %s)", type(e).__name__, e)

    # Always check stop_reason BEFORE reading content: on a refusal `content`
    # is empty or partial, so indexing it blows up.
    if getattr(resp, "stop_reason", None) == "refusal":
        return _fail("Claude declined to answer this request")
    if getattr(resp, "stop_reason", None) == "max_tokens":
        log.warning("claude hit max_tokens (%d) — output may be truncated",
                    max_tokens)
    # Thinking blocks precede the answer, so pick by block type rather than
    # indexing content[0].
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if not text:
        return _fail("Claude returned no text (stop_reason: %s)",
                     getattr(resp, "stop_reason", "?"))
    if schema is None:
        return text
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        return _fail("Claude's response was not valid JSON (%s)", e)


# House style for every product this app renders. It lives here rather than in
# each caller's prompt so a new AI-written product inherits it for free, and so
# there is one place to change it. Appended, not prepended, so it reads as the
# last word on style without displacing the caller's framing -- and it stays
# byte-stable across calls, which keeps `cache_system` prefixes cacheable.
HOUSE_STYLE = (
    "\n\nSPELLING: American English throughout -- color, gray, center, meter, "
    "kilometer, analyze, modeled, labeled, canceled, vapor, behavior, "
    "neighboring, harbor, license, defense, program. Never British spellings "
    "(colour, grey, centre, metre, analyse, modelled, cancelled, vapour, "
    "behaviour, licence). Proper nouns keep their own spelling (Sachs Harbour, "
    "Pearl Harbor)."
)


def complete(system, user, schema=None, max_tokens=4096, effort=None,
             images=None, task=None, backend=None, model_id=None, timeout=None,
             cache_system=False):
    """Run one completion on whichever backend fits.

    system/user  — prompt strings.
    schema       — JSON Schema. When given, the result's "data" is the parsed
                   object; otherwise it is the raw text.
    images       — [{"media_type", "data"(b64)}]. Forces the vision task kind.
    task         — "text" | "vision". Inferred from `images` when omitted.
    backend      — force "local" or "claude", bypassing resolution.
    cache_system — mark the system prompt cacheable (Claude). Ignored locally,
                   where llama-server already reuses a common prompt prefix
                   from its own KV cache without being asked.

    Returns {"data": ..., "engine": "<label>"} or None on any failure. Never
    raises. A local attempt that fails falls through to Claude when Claude is
    configured, so a crashed server degrades instead of going dark.
    """
    # This call gets its own account of itself, not the previous call's --
    # and not a concurrent call's either, which is why _ERR is thread-local.
    _ERR.msg = ""
    task = task or ("vision" if images else "text")
    system = (system or "") + HOUSE_STYLE
    tmo = timeout or REQUEST_TIMEOUT_S
    chosen = backend or resolve_backend(task)
    if chosen is None:
        return _fail("%s", unavailable_reason(task) or
                     "no AI engine is available for this task")

    order = [chosen]
    # Fallback only makes sense in auto mode: an explicit backend choice is an
    # instruction, not a preference.
    if not backend and (os.environ.get("FROSTBYTE_AI_BACKEND") or "auto"
                        ).strip().lower() == "auto":
        if chosen == "local" and have_claude():
            order.append("claude")

    for be in order:
        if be == "local":
            if images and not have_local_vision():
                continue                   # text-only model; never attempt it
            data = _local_complete(system, user, schema, max_tokens, tmo,
                                   images=images)
            if data is not None:
                # Same naming as engine_label(), so the card footer and the
                # Settings line cannot disagree about which model wrote this.
                return {"data": data,
                        "engine": engine_label_local(
                            "vision" if images else "text")}
            log.info("local backend failed; trying next")
        elif be == "claude":
            data = _claude_complete(system, user, schema, max_tokens, effort,
                                    images, model_id, tmo,
                                    cache_system=cache_system)
            if data is not None:
                return {"data": data,
                        "engine": "Claude ({})".format(model_id or claude_model())}
    if not last_error():
        # Every road out of that loop has already recorded its own reason and
        # must keep it -- except one, which says nothing at all: a text-only
        # backend `continue`d past a request carrying images. Leaving that
        # silent hands the caller the exact dead end this mechanism removes,
        # a narration line pointing at a log that has nothing in it.
        _fail("%s", unavailable_reason(task) or
              "no AI engine could serve this request")
    return None


# ===========================================================================
# Install — fetching the local engine
# ===========================================================================
# Default weights. Q4_K_M is the quality/size knee for an 8 GB card: ~4.9 GB
# leaves room for the KV cache, where Q5+ does not.
def fetch_model(url=None, progress=None, name=None):
    """Download a local model. Returns the path, or None.

    `name` is a LOCAL_MODELS key ("qwen3-30b-a3b"); `url` is a direct override
    for anything not in the registry. With neither, the default model.

    Downloads to `<name>.part` and renames only on success, so an interrupted
    fetch can never look like an installed model. Resumes with a Range request
    when a partial file is already there.

    A registry model with a projector (`mmproj`) gets that file too, after the
    weights; `progress` then reports across both as one download.
    """
    spec = None
    if url is None and name:
        spec = LOCAL_MODELS.get(str(name).strip().lower())
        if spec is None:
            log.warning("unknown model %r (known: %s)", name,
                        ", ".join(LOCAL_MODELS))
            return None
        url = spec["url"]
    url = url or os.environ.get("FROSTBYTE_LLM_MODEL_URL") or DEFAULT_MODEL_URL
    if not (spec and spec.get("mmproj_url")):
        return _fetch_gguf(url, progress)

    # Weights are ~95% of the bytes; scale each file's progress into one bar.
    mm_share = 0.06

    tot = int(spec["download_gb"] * 1e9)

    def _part(lo, hi):
        if not progress:
            return None
        return lambda done, total: progress(
            int((lo + (hi - lo) * done / total) * tot), tot)
    got = _fetch_gguf(url, _part(0.0, 1.0 - mm_share))
    if not got:
        return None
    if not _fetch_gguf(spec["mmproj_url"], _part(1.0 - mm_share, 1.0)):
        log.warning("weights installed but the vision projector did not "
                    "download; image reads stay unavailable until it does")
    return got


def _fetch_gguf(url, progress=None):
    """Download one .gguf into MODEL_DIR. Returns its path, or None."""
    name = url.split("/")[-1].split("?")[0]
    if not name.endswith(".gguf"):
        name += ".gguf"
    try:
        os.makedirs(MODEL_DIR, exist_ok=True)
    except OSError as e:
        log.warning("cannot create %s (%s)", MODEL_DIR, e)
        return None
    final = os.path.join(MODEL_DIR, name)
    part = final + ".part"
    if os.path.isfile(final):
        return final

    have = os.path.getsize(part) if os.path.isfile(part) else 0
    req = urllib.request.Request(url)
    if have:
        req.add_header("Range", "bytes={}-".format(have))
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            # A server that ignores Range answers 200 and restarts the body, so
            # appending would corrupt the file. Trust the status, not the ask.
            if have and r.status != 206:
                have = 0
            total = int(r.headers.get("Content-Length") or 0) + have
            mode = "ab" if have else "wb"
            done = have
            with open(part, mode) as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(done, total)
    except Exception as e:                                 # noqa: BLE001
        log.warning("model download failed (%s: %s)", type(e).__name__, e)
        return None

    # A truncated GGUF loads as far as the header and then dies inside the
    # server, minutes later and with a useless error. Check the magic here.
    try:
        with open(part, "rb") as f:
            if f.read(4) != b"GGUF":
                log.warning("downloaded file is not a GGUF model")
                return None
    except OSError:
        return None
    try:
        os.replace(part, final)
    except OSError as e:
        log.warning("could not finalize download (%s)", e)
        return None
    return final


# ===========================================================================
# CLI — status and a smoke test, so this is debuggable without the GUI
# ===========================================================================
def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="FrostByte LLM backend status/test")
    p.add_argument("--status", action="store_true", help="what is installed")
    p.add_argument("--ask", metavar="TEXT", help="one-shot prompt (smoke test)")
    p.add_argument("--backend", choices=("local", "claude"), help="force one")
    p.add_argument("--json", action="store_true", help="ask for JSON output")
    p.add_argument("--stop", action="store_true", help="stop the local server")
    p.add_argument("--models", action="store_true",
                   help="list the local models and which are installed")
    p.add_argument("--fetch", nargs="?", const=DEFAULT_LOCAL_MODEL,
                   metavar="MODEL",
                   help="download a local model by name (default: {}). "
                        "See --models.".format(DEFAULT_LOCAL_MODEL))
    p.add_argument("--model-name", metavar="MODEL",
                   help="use this local model for --ask (see --models)")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if a.model_name:
        os.environ["FROSTBYTE_LLM_MODEL_NAME"] = a.model_name

    if a.models:
        have, sel = set(installed_models()), local_model_key()
        vsel = local_model_key("vision")
        for key, spec in LOCAL_MODELS.items():
            mark = "* " if key in (sel, vsel) else "  "
            roles = [r for r, k in (("text", sel), ("vision", vsel))
                     if k == key]
            print("{}{:<16} {:<26} {:>6.1f} GB  {}".format(
                mark, key, spec["label"], spec["download_gb"],
                "installed" + (" (selected for {})".format(" + ".join(roles))
                               if roles else "")
                if key in have else "not installed"))
            print("      {}".format(spec["blurb"]))
            print("      ctx {}  |  needs ~{} GB RAM  |  {}{}".format(
                spec["ctx"], spec["ram_gb"],
                "text + vision" if spec.get("mmproj") else "text only",
                "  |  server args: " + " ".join(spec["args"])
                if spec["args"] else ""))
        print("\nInstall one with:  python3 fb_llm.py --fetch <name>")
        print("Pin one with:      FROSTBYTE_LLM_MODEL_NAME=<name>  (text)")
        print("                   FROSTBYTE_LLM_VISION_MODEL=<name>  (vision)")
        return 0

    if a.fetch:
        spec = LOCAL_MODELS.get(str(a.fetch).strip().lower())
        if spec is None:
            print("Unknown model {!r}. Known: {}".format(
                a.fetch, ", ".join(LOCAL_MODELS)))
            return 2

        def _bar(done, total):
            pct = 100.0 * done / total
            print("\r  {:5.1f}%  {:.2f} / {:.2f} GB".format(
                pct, done / 1e9, total / 1e9), end="", flush=True)
        print("Downloading {} (~{:.1f} GB)...".format(
            spec["label"], spec["download_gb"]))
        got = fetch_model(progress=_bar, name=a.fetch)
        print()
        if not got:
            print("FAILED")
            return 1
        print("Installed: {}".format(got))
        return 0

    if a.stop:
        if server_healthy():
            stop_server(force=True)
            print("stopped" if not server_healthy() else
                  "still running (started outside FrostByte?)")
        else:
            print("not running")
        return 0

    if a.status or not a.ask:
        b = backends()
        print("local backend : {}".format("yes" if b["local"] else "no"))
        print("  server bin  : {}".format(server_bin() or "-- not found --"))
        print("  model       : {}".format(model_path() or "-- not found --"))
        vspec = local_model("vision")
        print("  vision      : {}".format(
            vspec["label"] if vspec and have_local_vision() else
            "-- no local vision model --"))
        spec, others = local_model(), installed_models()
        if spec:
            print("  selected    : {} (ctx {}{})".format(
                spec["label"], model_ctx(),
                ", " + " ".join(model_args()) if model_args() else ""))
        if len(others) > 1:
            print("  also have   : {}".format(", ".join(
                k for k in others if k != local_model_key())))
        print("  running     : {}".format("yes" if server_healthy() else "no"))
        if server_healthy():
            print("  loaded      : {}".format(
                os.path.basename(loaded_model_path() or "?")))
        print("claude backend: {}".format("yes" if b["claude"] else "no"))
        print("  model       : {}".format(claude_model()))
        print("resolved text : {}".format(resolve_backend("text") or "none"))
        print("resolved vision: {}".format(resolve_backend("vision") or "none"))
        if not a.ask:
            return 0

    schema = ({"type": "object",
               "properties": {"answer": {"type": "string"}},
               "required": ["answer"], "additionalProperties": False}
              if a.json else None)
    t0 = time.time()
    out = complete(
        system="You are a concise, accurate operational meteorologist.",
        user=a.ask, schema=schema, max_tokens=2048, backend=a.backend)
    if out is None:
        print("FAILED — no backend produced a response")
        return 1
    print("\n--- {} ({:.1f}s) ---".format(out["engine"], time.time() - t0))
    print(json.dumps(out["data"], indent=2) if schema else out["data"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

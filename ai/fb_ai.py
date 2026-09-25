"""FrostByte — the feature layer for the optional AI features.

ALWAYS OPTIONAL, NO LONGER KEY-ONLY. Every entry point here returns None (never
raises, never blocks) when no engine can serve the request, so an install with
nothing configured behaves exactly as it did before these features existed.
Callers MUST treat None as "not available" and fall back.

Engine selection now lives in `fb_llm`, which can serve a request either from a
locally-run open-weights model (llama.cpp, free and offline) or from Claude.
This module owns the *features*; fb_llm owns *how a completion happens*.

Three consumers today:
  * explain_map()   — vision read of a rendered product PNG   (GUI: "✨ Explain")
  * route_query()   — natural-language product search          (GUI: Ctrl+K)
  * tc_discussion.py, city_discussion.py and auto_briefing.py generate their own
    completions, because they are standalone CLI scripts that must also run
    headless from cron.

TASK KINDS MATTER FOR GATING. `available()` and `unavailable_reason()` take a
task kind, because the answer genuinely differs: the local model is text-only,
so "✨ Explain" needs Claude even on a machine where everything else works. GUI
callers gating the Explain control MUST pass task="vision" — the default is
"text", which would light up a button that can only fail.

The key, when there is one, is set by the GUI (Settings -> Anthropic API key),
which exports ANTHROPIC_API_KEY + FROSTBYTE_BRIEFING_MODEL into the environment
before any job is spawned. `anthropic.Anthropic()` resolves the key from the
environment on its own, so nothing here ever touches or logs the secret.

NOTE ON THREADS: these calls are synchronous round trips measured in seconds
(and a local cold start is ~15 s while the weights load). Never call them on the
Qt GUI thread — the GUI wraps them in a QThread worker (see _AiWorker in
frostbyte_gui.py).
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
import io
import json
import base64
import logging

import fb_llm

log = logging.getLogger("fb_ai")

# One knob drives every AI feature. Named *_BRIEFING_* for backwards
# compatibility with the original auto-briefing setting; FROSTBYTE_AI_MODEL is
# the preferred spelling and wins when both are set.
DEFAULT_MODEL = fb_llm.DEFAULT_CLAUDE_MODEL

# Re-exported so the standalone discussion scripts keep working unchanged: they
# call fb_ai.tuning / fb_ai._merge_output_config directly, and that plumbing
# moved to fb_llm when the second backend arrived.
tuning = fb_llm.tuning
_merge_output_config = fb_llm._merge_output_config

# Long edge (px) that product PNGs are downscaled to before upload. Claude's
# high-resolution vision tops out at 2576 px on the long edge, and a weather map
# is exactly the case that wants it — contour labels, station plots and colorbar
# ticks stop being legible below ~1500 px. Full res costs ~4,800 image tokens
# (about two cents on Opus input), which is the right trade for a per-click
# action. Override with FROSTBYTE_AI_IMAGE_PX to cut cost on a slow link.
MAX_IMAGE_PX = 2576


def model():
    """The Claude model id every AI feature should use (Settings choice)."""
    return fb_llm.claude_model()


def have_sdk():
    """True when the `anthropic` SDK is importable (it ships in environment.yml,
    but a pip-installed dev env may not have it)."""
    try:
        import anthropic                              # noqa: F401
    except Exception:
        return False
    return True


def have_key():
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def available(task="text"):
    """True when this kind of AI request can actually be served.

    The GUI gates its buttons on this, so a user never sees a control that can
    only fail. Pass task="vision" for anything that reads an image — the local
    model cannot, and defaulting to "text" there would enable a dead button.
    """
    return fb_llm.available(task)


def unavailable_reason(task="text"):
    """Short, plain-English why-not for a disabled control's tooltip."""
    return fb_llm.unavailable_reason(task)


def engine_label(task="text"):
    """Name of the engine that would serve this task, for status display."""
    return fb_llm.engine_label(task)


# ===========================================================================
# 1) EXPLAIN THIS MAP  (vision)
# ===========================================================================
_EXPLAIN_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "reading": {"type": "array", "items": {"type": "string"}},
        "so_what": {"type": "string"},
        "caveats": {"type": "string"},
    },
    "required": ["headline", "reading", "so_what", "caveats"],
    "additionalProperties": False,
}

_EXPLAIN_SYS = (
    "You are an experienced operational meteorologist sitting next to someone who "
    "is learning to read weather maps, talking them through the chart in front of "
    "you.\n\n"
    "Describe ONLY what is actually visible in the image. Read the colorbar, the "
    "contour labels, the legend and the title to ground every statement. Never "
    "invent a value you cannot see, never describe a feature that is not on this "
    "map, and never bring in outside knowledge of what the weather is doing right "
    "now — this image is your only source. If part of the map is ambiguous or "
    "unreadable, say so instead of guessing.\n\n"
    "Name features the way a forecaster would (shortwave trough, dryline, "
    "left-exit region, warm-air advection) but immediately explain each in plain "
    "language the first time you use it. Point to WHERE on the map you mean using "
    "geography ('over the central Plains', 'off the Carolina coast'), never pixel "
    "coordinates. Use US spelling and US units as shown on the map.\n\n"
    "headline: one sentence naming the single most important thing on this chart. "
    "reading: 3-6 specific observations, each tied to something visible. "
    "so_what: what this means practically for weather on the ground. "
    "caveats: limits of THIS chart — what it does not show, or where reading it "
    "is uncertain. Never empty; if there is little to caution about, say what the "
    "chart should be paired with instead."
)


def explain_map(png_path, meta=None, model_id=None, max_px=None):
    """Read a rendered FrostByte product PNG and explain it.

    `meta` is an optional dict of what the app already knows about the image
    (product title, region, model, valid time, geographic extent) — supplying it
    keeps Claude from having to infer identity from the title bar alone.

    Returns {headline, reading[], so_what, caveats, engine} or None on any
    failure (no engine, unreadable file, API error, refusal).

    VISION IS CLAUDE-ONLY. The bundled local model is text-only, so this is the
    one feature a keyless install still cannot run; fb_llm resolves task="vision"
    to Claude or to nothing at all.
    """
    if not fb_llm.available("vision"):
        return None
    try:
        data, media = _encode_image(png_path, max_px)
    except Exception as e:                            # noqa: BLE001
        log.warning("explain: could not read %s (%s: %s)", png_path,
                    type(e).__name__, e)
        return None

    ctx = {k: v for k, v in (meta or {}).items() if v not in (None, "", [])}
    prompt = ("Explain this FrostByte weather product.\n\n"
              "What the app knows about it (use to identify the chart; the image "
              "is still your only source for what is ON it):\n"
              + json.dumps(ctx, indent=1, default=str, ensure_ascii=False))

    res = fb_llm.complete(
        system=_EXPLAIN_SYS, user=prompt, schema=_EXPLAIN_SCHEMA,
        max_tokens=16000, task="vision", model_id=model_id,
        images=[{"media_type": media, "data": data}])
    if res is None:
        return None
    out = res["data"]
    out["engine"] = res["engine"]
    return out


# Above this encoded size, re-encode as JPEG. Image TOKENS depend only on the
# pixel dimensions, so this costs nothing in price — it only shrinks the upload,
# which is what a 6 MB PNG actually costs you (seconds of wall clock on a normal
# upstream link). Quality 92 keeps contour labels and colorbar ticks legible.
_PNG_BYTES_MAX = 4 * 1024 * 1024
_JPEG_QUALITY = 92


def _encode_image(path, max_px=None):
    """Base64-encode a product PNG, downscaled to the vision resolution cap.

    Returns (b64_string, media_type). Uses PIL when available (it is a hard
    dependency of the render side) and otherwise ships the file as-is — the API
    downsamples oversized images itself, we only lose the token saving.
    """
    cap = int(max_px or os.environ.get("FROSTBYTE_AI_IMAGE_PX", MAX_IMAGE_PX))
    try:
        from PIL import Image
    except Exception:
        with open(path, "rb") as f:
            return base64.standard_b64encode(f.read()).decode("ascii"), "image/png"
    with Image.open(path) as im:
        im = im.convert("RGB")
        if max(im.size) > cap:
            scale = cap / float(max(im.size))
            im = im.resize((max(1, int(im.width * scale)),
                            max(1, int(im.height * scale))),
                           Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        media = "image/png"
        if buf.tell() > _PNG_BYTES_MAX:
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=_JPEG_QUALITY, subsampling=0)
            media = "image/jpeg"
    return base64.standard_b64encode(buf.getvalue()).decode("ascii"), media


# ===========================================================================
# 2) NATURAL-LANGUAGE PRODUCT SEARCH  (Ctrl+K fallback)
# ===========================================================================
_ROUTE_SCHEMA = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["title", "why"],
                "additionalProperties": False,
            },
        },
        "note": {"type": "string"},
    },
    "required": ["picks", "note"],
    "additionalProperties": False,
}

_ROUTE_SYS_HEAD = (
    "You route plain-English weather questions to products in FrostByte, a "
    "desktop weather-mapping app. The user typed a description into the app's "
    "search box instead of a product name, because they know what they want to "
    "SEE but not what it is CALLED.\n\n"
    "Return 1-5 products from the catalog below, best first. Copy each `title` "
    "EXACTLY as it appears in the catalog — an altered title cannot be matched "
    "and is dropped. Never invent a product that is not listed.\n\n"
    "Think about the meteorology, not just the words: a question about why "
    "storms will fire wants the ingredients (instability, shear, lift), a "
    "question about flooding wants rainfall and excessive-rain outlooks, a "
    "question about a trip wants the plain forecast. Prefer a small set of "
    "genuinely useful charts over a long list of loosely related ones.\n\n"
    "`why`: one short clause, under 12 words, saying what this chart tells them "
    "about their question. Plain language, no jargon.\n"
    "`note`: one sentence to show above the results. If nothing in the catalog "
    "really answers the question, say so plainly here and return the closest "
    "options you do have. Never leave it empty.\n\n"
    "=== PRODUCT CATALOG ===\n"
)


def route_query(query, catalog, model_id=None):
    """Map a natural-language query onto product-catalog entries.

    `catalog` is a list of (title, tab, gloss) tuples built by the GUI from its
    live product index. Returns {"picks": [{"title", "why"}], "note": str,
    "engine": str} or None. Title resolution back to real index entries is the
    caller's job — Claude echoes titles as strings and may not match byte-exact.

    The catalog is stable across the whole session, so it goes in the system
    prompt behind a cache breakpoint: on Claude the first search pays for it and
    every search after that reads it back at ~10% of input price. Locally the
    same shape pays off for free, because llama-server keeps the KV cache for a
    repeated prompt prefix and only re-evaluates the query on the end.
    """
    if not fb_llm.available("text") or not (query or "").strip():
        return None
    lines = "\n".join(
        f"- {t}  [{tab}]" + (f" — {g}" if g else "")
        for t, tab, g in catalog)

    res = fb_llm.complete(
        system=_ROUTE_SYS_HEAD + lines, user=str(query).strip(),
        schema=_ROUTE_SCHEMA, max_tokens=8000,
        # Routing is a small, well-specified pick — low effort is the right spend.
        effort="low", task="text", model_id=model_id, cache_system=True)
    if res is None:
        return None
    out = res["data"]
    out["engine"] = res["engine"]
    return out


# ===========================================================================
# 3) REVIEW LOOP  (shared by every written product)
# ===========================================================================
# The contract for "I read the draft and I want it changed". A written forecast
# discussion is the one AI product that goes out under a human's name, so the
# draft is a starting point, not a verdict. The loop is: model drafts -> you
# read it -> you say what to change -> the model either does it, does part of
# it, or pushes back with a reason.
#
# The push-back is the whole point and it is why this is not just "regenerate
# with extra instructions". If you ask for a claim the data does not support,
# a compliant model will happily write it and you will post it. So the reviser
# is told to check every requested change against the same data the draft was
# built from, and to decline when the data will not carry it.
REVIEW_VERDICTS = ("applied", "applied_with_changes", "declined")

REVIEW_PROTOCOL = (
    "\n\nREVIEW MODE. You have already written a draft. The person who will "
    "publish it has read it and asked for a change. Their request is in the "
    "user turn under REQUESTED CHANGE.\n\n"
    "Judge the request against the SAME data the draft was built from, then "
    "return the FULL revised product plus two extra fields:\n\n"
    "verdict — exactly one of:\n"
    "  'applied'              the request is supported by the data; you made "
    "the change as asked.\n"
    "  'applied_with_changes' you made the change but had to adjust it — the "
    "data supports part of it, or the wording would have implied something the "
    "data does not show. Say what you adjusted and why in `response`.\n"
    "  'declined'             the data does not support it at all. Leave the "
    "draft as it was and explain why in `response`. Decline when the request "
    "asks you to state a number, a hazard, a mechanism or a confidence level "
    "the data does not contain. Being asked firmly is not evidence.\n\n"
    "Use 'declined' ONLY when you are changing nothing whatsoever. The caller "
    "keeps its previous draft on a decline, so any edit you make alongside a "
    "refusal is thrown away — if you are turning down the main request but "
    "still adjusting anything (even a tidy-up you noticed on your own), that is "
    "'applied_with_changes', and say in `response` both what you refused and "
    "what you did change.\n\n"
    "response — 1-3 sentences addressed TO THE PERSON, plainly. If you "
    "declined, say what the data actually shows instead and offer the nearest "
    "thing you CAN say. If you applied it, be brief; they can read the result. "
    "Do not apologize or pad.\n\n"
    "Requests about tone, length, ordering, emphasis, word choice or what to "
    "lead with are matters of editorial judgment, not fact — apply those, and "
    "only push back if carrying them out would force a factual distortion.\n\n"
    "Every field of the product must be returned every time, revised or not — "
    "a field you leave out is a field that disappears."
)


def review_schema(base_schema):
    """`base_schema` + the two review fields. Same object shape as the draft, so
    the caller's render path does not care whether it is looking at a first
    draft or the fourth revision."""
    props = dict(base_schema.get("properties", {}))
    props["verdict"] = {"type": "string", "enum": list(REVIEW_VERDICTS)}
    props["response"] = {"type": "string"}
    return {
        "type": "object",
        "properties": props,
        "required": list(base_schema.get("required", [])) + ["verdict", "response"],
        "additionalProperties": False,
    }


def revise(base_system, base_schema, payload, current, note, model_id=None,
           max_tokens=24000, data_label="data", backend=None):
    """One turn of the review loop.

    Returns the full revised product with `verdict`, `response` and `engine`
    set, or None. The draft is echoed back in the prompt rather than kept as
    conversation state so this stays a plain stateless call — the GUI can run
    ten rounds without holding a session open, and a round that fails leaves the
    previous draft untouched.
    """
    if not fb_llm.available("text") or not (note or "").strip():
        return None
    # ensure_ascii=False, and it matters most HERE. json.dumps escapes every
    # non-ASCII character by default, so the draft below — the model's own
    # prose, full of em-dashes — reached it as six-character backslash-u
    # escapes, which it then copied through into the revision verbatim and
    # shipped to the card. The tell was one card whose freshly written
    # sentences had real em-dashes while its rewritten ones showed the escape.
    body = (f"THE {data_label.upper()} (unchanged — judge the request against "
            f"this):\n\n"
            f"{json.dumps(payload, indent=1, default=str, ensure_ascii=False)}\n\n"
            f"YOUR CURRENT DRAFT:\n\n"
            f"{json.dumps({k: v for k, v in current.items() if k not in ('engine', 'verdict', 'response')}, indent=1, default=str, ensure_ascii=False)}\n\n"
            f"REQUESTED CHANGE:\n\n{str(note).strip()}")
    # `backend` matters as much here as it does for the first draft: a review
    # round answered by a different engine than wrote the draft is not a review
    # of that draft. It used to be unreachable from this function.
    res = fb_llm.complete(
        system=base_system + REVIEW_PROTOCOL, user=body,
        schema=review_schema(base_schema), max_tokens=max_tokens,
        task="text", model_id=model_id, backend=backend)
    if res is None:
        return None
    out = res["data"]
    out["engine"] = res["engine"]
    return out

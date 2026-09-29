"""fb_diag.py — bundle up what someone would need to debug a report from the field.

THE PROBLEM. A beta whose top known issue is "your antivirus may quarantine
this" gets reports like "it stopped working." Everything that would explain it
— which build, which OS, which optional pieces are configured, and the log of
the job that failed — is scattered across a config directory the user has never
opened and a job card that closed. There was no way to hand any of it over.

WHAT GOES IN. Enough to explain a failure, and nothing that is the user's
private business:

  * report.txt      — version, OS, Python, Qt, the fb_platform capability line,
                      which optional features are configured (as yes/no, never
                      values), what the installed dependency versions are, and
                      a tally of what has gone wrong
  * errors.log       — THE ERROR JOURNAL (fb_errlog): every warning, failure,
                      refusal and traceback the app has recorded, across this
                      session and the ones before it. This is the part a bug
                      report is actually made of; the job logs below only ever
                      covered the cards that happened to still be on screen.
  * errors.jsonl     — the same journal unformatted, one JSON object per line,
                      for anyone who wants to sort or filter it
  * settings.json    — REDACTED (see below)
  * recipes.json     — presets and batches, so a batch that misbehaves is visible
  * batch.log        — the scheduled-run log, if there is one
  * jobs/*.log       — the job logs the caller passed in
  * app-log/         — the app's own log (fb_watchdog), this launch and the
                      five before it: what it printed, Qt's and the web
                      engine's messages, and the faulthandler dump a crash
                      below Python leaves. The only record of a launch that
                      died on the loading screen.
  * crash-reports/   — fb_lastrun's reports on launches that died while
                      starting or ended without closing

WHAT NEVER GOES IN. Credentials. settings.json holds an EUMETSAT consumer
key/secret and an Anthropic API key in plain text; those are redacted to
"<redacted, N chars>" so a bundle still shows a key was *present* and how long
it was (which is what a "my key doesn't work" report needs) without carrying
the secret itself. Redaction is by key-name pattern and defaults to redacting
anything unrecognized that looks like a credential — a new secret added to
settings.json later is redacted by default rather than leaked by default.

Output is a single .zip the user picks the location of. Nothing is uploaded;
this module has no network code. What happens to the file is the user's call.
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
import datetime as dt
import json
import os
import platform
import re
import sys
import zipfile

import fb_recipes

try:
    import fb_version
except ImportError:                                    # noqa: BLE001
    fb_version = None

try:
    import fb_platform
except ImportError:                                    # noqa: BLE001
    fb_platform = None

try:
    import fb_errlog
except ImportError:                                    # noqa: BLE001
    fb_errlog = None

try:
    import fb_lastrun
except ImportError:                                    # noqa: BLE001
    fb_lastrun = None

# How much of each app log goes in. A crash is at the end; a whole 50 MB log
# is not something anyone mails.
APP_LOG_TAIL_BYTES = 2 * 1024 * 1024
APP_LOG_GENERATIONS = 5
CRASH_REPORTS = 5


# Anything whose key matches is replaced with a length note. Broad on purpose:
# it is the denylist that must not have gaps, so it matches on the generic
# words that credentials are named with rather than on the specific settings
# that exist today.
_SECRET_KEY_RE = re.compile(
    r"key|secret|token|password|passwd|credential|auth|api", re.IGNORECASE)

# Settings whose names trip the pattern above but are plainly not secrets.
# Listed explicitly, so the default for anything new stays "redact".
_NOT_SECRET = {"briefing_model", "local_model_name", "ai_backend"}

# Reported as present/absent in report.txt. A bundle should show whether the
# EUMETSAT credentials are configured without carrying them.
_FEATURE_KEYS = ("eumetsat_key", "eumetsat_secret", "anthropic_key",
                 "pps_credential")

_VERSION_PROBES = ("PyQt6.QtCore", "numpy", "pandas", "matplotlib", "cartopy",
                   "metpy", "xarray", "netCDF4", "scipy", "shapely", "anthropic")


def redact(value):
    """What a secret becomes: proof it was set, and its length."""
    text = "" if value is None else str(value)
    return f"<redacted, {len(text)} chars>" if text else ""


def redact_settings(data):
    """A copy of settings.json safe to hand to someone else.

    Recurses, because a nested block added later must not slip a credential
    through just by not being at the top level.
    """
    if isinstance(data, dict):
        out = {}
        for k, v in data.items():
            if k not in _NOT_SECRET and _SECRET_KEY_RE.search(str(k)) \
                    and isinstance(v, (str, bytes)):
                out[k] = redact(v)
            else:
                out[k] = redact_settings(v)
        return out
    if isinstance(data, list):
        return [redact_settings(v) for v in data]
    return data


def _qt_version():
    try:
        from PyQt6.QtCore import QT_VERSION_STR, PYQT_VERSION_STR
        return f"Qt {QT_VERSION_STR} / PyQt {PYQT_VERSION_STR}"
    except Exception:                                  # noqa: BLE001
        return "not importable"


def _module_versions(import_modules=True):
    """One line per library. import_modules=False reads the installed
    package's metadata instead of importing it: the loading screen's report
    button uses that, because the import that crashed the last launch would
    crash this one too."""
    out = []
    for name in _VERSION_PROBES:
        if not import_modules and name not in sys.modules:
            try:
                from importlib import metadata
                ver = metadata.version(name.split(".")[0]) + " (not imported)"
            except Exception as e:                     # noqa: BLE001
                ver = f"NOT FOUND ({type(e).__name__})"
            out.append(f"  {name:<16} {ver}")
            continue
        try:
            mod = __import__(name, fromlist=["__version__"])
            ver = getattr(mod, "__version__", None) or \
                getattr(mod, "QT_VERSION_STR", "installed")
        except Exception as e:                         # noqa: BLE001
            ver = f"NOT AVAILABLE ({type(e).__name__})"
        out.append(f"  {name:<16} {ver}")
    return "\n".join(out)


def _machine():
    """fb_lastrun's facts: the processor (and whether an x64 build is being
    emulated on it), memory, graphics, Smart App Control."""
    if fb_lastrun is None:
        return "  fb_lastrun not importable"
    try:
        return "\n".join(f"  {k:<14} {v}" for k, v in fb_lastrun.facts())
    except Exception as e:                             # noqa: BLE001
        return f"  could not read: {e}"


def _tail(path, max_bytes=APP_LOG_TAIL_BYTES):
    """The end of a text file, scrubbed of anything credential-shaped: the
    app log is everything the process printed, which the journal's
    scrub-on-the-way-in never saw."""
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - max_bytes))
        text = fh.read().decode("utf-8", "replace")
    if size > max_bytes:
        text = f"[... the first {size - max_bytes} bytes are left out ...]\n" \
            + text.split("\n", 1)[-1]
    return fb_errlog.scrub(text) if fb_errlog is not None else text


def _read_settings():
    path = os.path.join(fb_recipes.config_dir(), "settings.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def build_report(extra=None, import_modules=True):
    """The human-readable half of the bundle."""
    settings = _read_settings()
    configured = "\n".join(
        f"  {k:<18} {'yes' if str(settings.get(k) or '').strip() else 'no'}"
        for k in _FEATURE_KEYS)
    lines = [
        "FrostByte diagnostics",
        "=" * 60,
        f"generated        {dt.datetime.now().isoformat(timespec='seconds')}",
        f"version          {(fb_version.version() if fb_version else None) or 'unknown'}",
        "",
        "System",
        "-" * 60,
        f"  platform       {platform.platform()}",
        f"  machine        {platform.machine()}",
        f"  python         {sys.version.splitlines()[0]}",
        f"  executable     {sys.executable}",
        f"  qt             {_qt_version()}",
        f"  capabilities   {fb_platform.summary() if fb_platform else 'fb_platform not importable'}",
        f"  config dir     {fb_recipes.config_dir()}",
        "",
        "This computer",
        "-" * 60,
        _machine(),
        "",
        "Optional features configured  (presence only — no values)",
        "-" * 60,
        configured,
        "",
        "Library versions",
        "-" * 60,
        _module_versions(import_modules),
        "",
        "What has gone wrong  (the full journal is errors.log)",
        "-" * 60,
        (fb_errlog.summary() if fb_errlog else "  fb_errlog not importable"),
    ]
    if extra:
        lines += ["", "Notes from the app", "-" * 60, str(extra)]
    lines += ["", "Contents of this bundle", "-" * 60,
              "  errors.log     every error, warning and traceback recorded",
              "  errors.jsonl   the same journal, one JSON object per line",
              "  settings.json  your settings, with every credential redacted",
              "  recipes.json   saved presets and scheduled batches",
              "  batch.log      scheduled-run log, if any",
              "  jobs/          logs of the jobs open in the app when this was made",
              "  app-log/       the app's own log, this launch and the ones before",
              "  crash-reports/ launches that died while starting, or ended",
              "                 without closing",
              "",
              "Nothing here was uploaded anywhere. Check it over before sending it on.",
              ""]
    return "\n".join(lines)


def write_bundle(dest_zip, job_logs=None, extra=None, import_modules=True):
    """Write the diagnostics zip to `dest_zip`. Returns the path.

    `job_logs` is [(title, text)] straight from the job cards -- the app has
    them in memory, and they are the part of a bug report that actually says
    what went wrong. `import_modules` is build_report's.

    Individual pieces are best-effort: a missing recipes.json or an unreadable
    settings.json costs that one entry, never the bundle. A report that
    explains half the problem beats an exception where the report should be.
    """
    job_logs = job_logs or []
    cfg = fb_recipes.config_dir()

    with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("report.txt", build_report(
            extra=extra, import_modules=import_modules))

        # THE JOURNAL, and it goes in FIRST after the report because it is
        # what the bundle is for now. Both shapes: the readable one for
        # whoever opens the zip, the raw one for whoever wants to sort it.
        # Already scrubbed of credentials on the way in (fb_errlog.scrub).
        if fb_errlog is not None:
            try:
                zf.writestr("errors.log", fb_errlog.as_text())
            except Exception as e:                     # noqa: BLE001
                zf.writestr("errors.log.error.txt", f"could not read: {e}")
            try:
                if os.path.exists(fb_errlog.path()):
                    zf.write(fb_errlog.path(), "errors.jsonl")
            except OSError as e:
                zf.writestr("errors.jsonl.error.txt", f"could not read: {e}")

        try:
            zf.writestr("settings.json",
                        json.dumps(redact_settings(_read_settings()), indent=1))
        except Exception as e:                         # noqa: BLE001
            zf.writestr("settings.json.error.txt", f"could not read: {e}")

        for name in ("recipes.json", "batch.log"):
            path = os.path.join(cfg, name)
            try:
                if os.path.exists(path):
                    zf.write(path, name)
            except OSError as e:
                zf.writestr(f"{name}.error.txt", f"could not read: {e}")

        # The local model server's own output, this start and the one before
        # (fb_llm). What it says while loading is the only record of why a
        # start ran slow or died.
        try:
            import fb_llm
            slog = fb_llm.server_log_path()
            for src, name in ((slog, "llama-server.log"),
                              (slog + ".1", "llama-server.previous.log")):
                if os.path.exists(src):
                    zf.write(src, name)
        except Exception as e:                            # noqa: BLE001
            zf.writestr("llama-server.log.error.txt", f"could not read: {e}")

        # The app's own log and the launch reports: a crash below Python, and
        # a launch that never got its window up, are only ever in these.
        log = os.path.join(cfg, "logs", "frostbyte.log")
        for n in range(APP_LOG_GENERATIONS + 1):
            src = log if n == 0 else f"{log}.{n}"
            name = "app-log/" + os.path.basename(src)
            try:
                if os.path.exists(src):
                    zf.writestr(name, _tail(src))
            except Exception as e:                     # noqa: BLE001
                zf.writestr(f"{name}.error.txt", f"could not read: {e}")
        if fb_lastrun is not None:
            try:
                for src in fb_lastrun.reports()[:CRASH_REPORTS]:
                    zf.write(src, "crash-reports/" + os.path.basename(src))
            except Exception as e:                     # noqa: BLE001
                zf.writestr("crash-reports.error.txt", f"could not read: {e}")
        for name in ("launch_state.json", "gpu_probe.json"):
            path = os.path.join(cfg, name)
            try:
                if os.path.exists(path):
                    zf.write(path, name)
            except OSError as e:
                zf.writestr(f"{name}.error.txt", f"could not read: {e}")

        seen = {}
        for title, text in job_logs:
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(title or "job"))[:60] or "job"
            seen[safe] = seen.get(safe, 0) + 1
            if seen[safe] > 1:                 # two cards can share a title
                safe = f"{safe}_{seen[safe]}"
            try:
                zf.writestr(f"jobs/{safe}.log", str(text or ""))
            except Exception:                          # noqa: BLE001
                continue
    return dest_zip


def default_filename():
    """A name that sorts by date and says what it is."""
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M")
    ver = (fb_version.version() if fb_version else None) or "dev"
    return f"frostbyte-diagnostics-{ver}-{stamp}.zip"


if __name__ == "__main__":                             # build one from a terminal
    out = sys.argv[1] if len(sys.argv) > 1 else default_filename()
    print(build_report())
    write_bundle(out)
    print(f"\nwrote {out} ({os.path.getsize(out)} bytes)")

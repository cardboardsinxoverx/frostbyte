"""Tests for the preset/batch store and the diagnostics bundle.

Both ship user-visible promises that are cheap to break silently:

  * a corrupt recipes.json must never take the app down or lose the good records
  * a diagnostics bundle must never carry an API key

Each is asserted directly here rather than left to a manual pass.

The update check used to be a third section here, testing `check()` with
`_fetch_latest` stubbed out. It now lives in test_updates.py, which fakes urlopen
and so covers the release-picking half this file never reached.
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
import json
import os
import zipfile

import pytest

import fb_diag
import fb_recipes


@pytest.fixture
def store(tmp_path, monkeypatch):
    """Point the config dir at a temp directory for the whole test.

    Every one of these modules resolves its paths through
    fb_recipes.config_dir(), so redirecting that is enough to keep the suite
    away from the developer's real settings.
    """
    monkeypatch.setattr(fb_recipes, "config_dir", lambda: str(tmp_path))
    return tmp_path


def test_every_copy_of_the_config_dir_honors_the_override(tmp_path,
                                                          monkeypatch):
    """FROSTBYTE_CONFIG_DIR is how conftest keeps the suite off the
    developer's saved settings. fb_paths (the Settings output folder) and
    fb_gpu (the GPU verdict) inline config_dir() read-only instead of
    importing it, so each copy has to honor the override itself -- one that
    does not reads the real settings.json while the rest of the run reads
    the throwaway one."""
    import fb_gpu
    import fb_paths
    monkeypatch.setenv("FROSTBYTE_CONFIG_DIR", str(tmp_path))
    assert fb_recipes.config_dir() == str(tmp_path)
    assert fb_gpu._config_dir() == str(tmp_path)
    picked = tmp_path / "picked"
    (tmp_path / "settings.json").write_text(
        json.dumps({"output_dir": str(picked)}), encoding="utf-8")
    assert fb_paths._settings_output() == str(picked)


# ---------------------------------------------------------------------------
# fb_recipes — presets
# ---------------------------------------------------------------------------
def test_empty_store_reads_as_empty(store):
    assert fb_recipes.list_presets() == []
    assert fb_recipes.list_batches() == []


def test_preset_round_trip(store):
    state = {"Specialty Plots": [["line", "KFFC"], ["check", True]]}
    fb_recipes.upsert_preset("Morning", state, product="Skew-T Sounding")
    got = fb_recipes.get_preset("Morning")
    assert got["ui_state"] == state
    assert got["product"] == "Skew-T Sounding"


def test_saving_the_same_name_replaces_rather_than_duplicates(store):
    fb_recipes.upsert_preset("Morning", {"a": []})
    fb_recipes.upsert_preset("Morning", {"b": []})
    presets = fb_recipes.list_presets()
    assert len(presets) == 1
    assert presets[0]["ui_state"] == {"b": []}


def test_delete_preset(store):
    fb_recipes.upsert_preset("Gone", {"a": []})
    assert fb_recipes.delete_preset("Gone") is True
    assert fb_recipes.get_preset("Gone") is None
    assert fb_recipes.delete_preset("Gone") is False


def test_a_preset_needs_a_name(store):
    with pytest.raises(ValueError):
        fb_recipes.upsert_preset("   ", {"a": []})


# ---------------------------------------------------------------------------
# fb_recipes — batches
# ---------------------------------------------------------------------------
def _step(title="metar", cmd=None):
    return {"title": title, "command": cmd or ["python", "fb_taf.py", "KFFC"]}


def test_batch_round_trip(store):
    fb_recipes.upsert_batch("Brief", [_step()], {"hour": 6, "minute": 30})
    got = fb_recipes.get_batch("Brief")
    assert [s["title"] for s in got["steps"]] == ["metar"]
    assert got["schedule"] == {"hour": 6, "minute": 30}


def test_batch_drops_malformed_steps(store):
    """A hand-edited or older-format step should cost that step, not the batch."""
    fb_recipes.upsert_batch("Mixed", [
        _step("good"),
        {"title": "no command"},
        {"title": "wrong type", "command": "not a list"},
        {"title": "non-string argv", "command": [1, 2]},
    ])
    assert [s["title"] for s in fb_recipes.get_batch("Mixed")["steps"]] == ["good"]


def test_set_batch_schedule(store):
    fb_recipes.upsert_batch("Brief", [_step()])
    assert fb_recipes.set_batch_schedule("Brief", {"hour": 5, "minute": 0}) is True
    assert fb_recipes.get_batch("Brief")["schedule"] == {"hour": 5, "minute": 0}
    assert fb_recipes.set_batch_schedule("Nope", {"hour": 1, "minute": 0}) is False


@pytest.mark.parametrize("schedule,expected", [
    ({"hour": 6, "minute": 0}, "daily at 06:00"),
    ({"hour": 18, "minute": 5}, "daily at 18:05"),
    (None, "not scheduled"),
    ({"hour": "nonsense"}, "not scheduled"),
    ("not a dict", "not scheduled"),
])
def test_describe_schedule(schedule, expected):
    assert fb_recipes.describe_schedule(schedule) == expected


# ---------------------------------------------------------------------------
# fb_recipes — robustness. A bad file must not be why the app won't start.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("junk", ["", "not json at all", "[]", "null", '{"presets": 3}'])
def test_corrupt_store_reads_as_empty(store, junk):
    with open(fb_recipes.recipes_path(), "w", encoding="utf-8") as fh:
        fh.write(junk)
    assert fb_recipes.load() == {"schema": fb_recipes.SCHEMA,
                                 "presets": [], "batches": [], "products": []}


def test_bad_records_are_dropped_but_good_ones_survive(store):
    with open(fb_recipes.recipes_path(), "w", encoding="utf-8") as fh:
        json.dump({"presets": [{"name": "keep", "ui_state": {}},
                               {"name": "", "ui_state": {}},
                               {"no_name": True},
                               "a bare string"],
                   "batches": []}, fh)
    assert [p["name"] for p in fb_recipes.list_presets()] == ["keep"]


def test_save_is_atomic_and_leaves_no_temp_files(store):
    fb_recipes.upsert_preset("A", {"x": []})
    leftovers = [n for n in os.listdir(store) if n.startswith(".recipes-")]
    assert leftovers == [], f"temp files left behind: {leftovers}"


# ---------------------------------------------------------------------------
# fb_diag — the redaction promise
# ---------------------------------------------------------------------------
def test_credentials_are_redacted():
    out = fb_diag.redact_settings({
        "anthropic_key": "sk-ant-secret",
        "eumetsat_secret": "hunter2",
        "some_token": "abcd",
        "password": "letmein",
    })
    assert "sk-ant-secret" not in json.dumps(out)
    assert "hunter2" not in json.dumps(out)
    assert out["anthropic_key"] == "<redacted, 13 chars>"
    assert out["some_token"] == "<redacted, 4 chars>"


def test_redaction_recurses_into_nested_blocks():
    out = fb_diag.redact_settings({"nested": {"deeper": {"api_key": "SECRET"}}})
    assert "SECRET" not in json.dumps(out)


def test_unknown_credential_names_redact_by_default():
    """The denylist must not have gaps: something added to settings.json later
    should be redacted because nobody remembered it, not leaked because of it."""
    out = fb_diag.redact_settings({"noaa_api_token_v2": "abc123"})
    assert out["noaa_api_token_v2"].startswith("<redacted")


def test_non_secret_settings_are_preserved():
    """Redaction that swallowed ordinary settings would make the bundle useless
    for the thing it exists to explain."""
    out = fb_diag.redact_settings({
        "briefing_model": "claude-opus-5",
        "ai_backend": "local",
        "local_model_name": "qwen",
        "preview_first": True,
        "recent_products": ["Skew-T Sounding"],
    })
    assert out["briefing_model"] == "claude-opus-5"
    assert out["ai_backend"] == "local"
    assert out["preview_first"] is True
    assert out["recent_products"] == ["Skew-T Sounding"]


def test_empty_credential_stays_empty_rather_than_claiming_one_was_set():
    assert fb_diag.redact_settings({"anthropic_key": ""})["anthropic_key"] == ""


def test_bundle_contents_and_no_secret_leaks(store, tmp_path):
    with open(os.path.join(store, "settings.json"), "w", encoding="utf-8") as fh:
        json.dump({"anthropic_key": "sk-ant-TOPSECRET", "preview_first": True}, fh)
    fb_recipes.upsert_preset("P", {"x": []})

    dest = tmp_path / "bundle.zip"
    fb_diag.write_bundle(str(dest), job_logs=[("sat · GOES", "log line one")])

    with zipfile.ZipFile(dest) as zf:
        names = zf.namelist()
        assert "report.txt" in names
        assert "settings.json" in names
        assert "recipes.json" in names
        assert any(n.startswith("jobs/") for n in names)
        blob = b"".join(zf.read(n) for n in names)
    assert b"sk-ant-TOPSECRET" not in blob, "a bundle leaked an API key"
    assert b"log line one" in blob


def test_bundle_survives_a_missing_settings_file(store, tmp_path):
    """Nothing configured yet is an ordinary state, not a reason to fail."""
    dest = tmp_path / "bundle.zip"
    fb_diag.write_bundle(str(dest))
    with zipfile.ZipFile(dest) as zf:
        assert "report.txt" in zf.namelist()


def test_job_logs_with_the_same_title_do_not_overwrite_each_other(store, tmp_path):
    dest = tmp_path / "bundle.zip"
    fb_diag.write_bundle(str(dest), job_logs=[("sat", "first"), ("sat", "second")])
    with zipfile.ZipFile(dest) as zf:
        jobs = [n for n in zf.namelist() if n.startswith("jobs/")]
    assert len(jobs) == 2, f"one log clobbered the other: {jobs}"

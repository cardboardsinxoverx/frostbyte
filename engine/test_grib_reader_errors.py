"""A GRIB download that decodes to nothing says so, not "No module named pygrib".

The readers in forecast_maps and weather_maps tried eccodes and, when it
found no messages, fell through to an unguarded `import pygrib`. The shipped
env carries eccodes and not pygrib, so a truncated NOMADS/ECMWF reply was
logged as "fetch failed at 50000 Pa: No module named 'pygrib'" -- which reads
as a broken install rather than a bad download. pygrib is for a machine with
no eccodes at all.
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
import builtins

import pytest


@pytest.fixture(params=["forecast_maps._read_grib_messages",
                        "weather_maps._read_grib_msgs_small"])
def reader(request):
    import importlib
    mod, name = request.param.split(".")
    return getattr(importlib.import_module(mod), name)


def test_an_empty_download_is_named_as_one(reader, tmp_path):
    pytest.importorskip("eccodes")
    path = tmp_path / "nam_conusnest_f012.grib2"
    path.write_bytes(b"")
    with pytest.raises(RuntimeError) as err:
        reader(str(path))
    msg = str(err.value)
    assert "no GRIB messages" in msg and "nam_conusnest_f012.grib2" in msg
    assert "pygrib" not in msg


def test_no_reader_at_all_names_both(reader, tmp_path, monkeypatch):
    path = tmp_path / "x.grib2"
    path.write_bytes(b"")
    real_import = builtins.__import__

    def no_grib(name, *a, **k):
        if name in ("eccodes", "pygrib"):
            raise ImportError(f"No module named '{name}'")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_grib)
    with pytest.raises(RuntimeError, match="neither eccodes nor pygrib"):
        reader(str(path))

"""The MOS Guidance row in Aviation › Station Time Series, without a window.

Everything here runs on the class and on stub hosts, so it costs an import
of frostbyte_gui and nothing else: no WeatherLauncherApp is built. The
launcher-tier checks (the row is registered on Aviation, a station dot
fills it) live in test_specialty_merge.py beside the other four rows.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import frostbyte_gui as G                                     # noqa: E402

App = G.WeatherLauncherApp
TITLE = "MOS Guidance (MAV/MET/MEX/LAMP/NBM)"


class _Entry:
    def __init__(self, text=""):
        self._t = text

    def text(self):
        return self._t

    def setText(self, t):
        self._t = t


class _Combo:
    def __init__(self, code):
        self._c = code

    def currentData(self):
        return self._c

    def currentText(self):
        return self._c


# --------------------------------------------------------------------------
# the argv
# --------------------------------------------------------------------------
def test_the_command_names_the_script_and_the_guidance():
    cmd = G.mos_command("kdsm", "nbs")
    assert cmd[1] == G.SCRIPT_FILES["mos_guidance"]
    assert cmd[2:] == ["KDSM", "--guidance", "NBS"]


def test_the_parent_model_is_the_script_default_so_it_is_not_passed():
    assert "--raw" not in G.mos_command("KDSM", "MAV", "parent")
    assert G.mos_command("KDSM", "LAV", "rap")[-2:] == ["--raw", "rap"]
    assert G.mos_command("KDSM", "MAV", "none")[-2:] == ["--raw", "none"]


def test_a_point_is_not_a_station():
    """MOS is issued for airports by name; a lat/lon has no bulletin."""
    assert G.mos_command("34.1/-84.8") is None
    assert G.mos_command("") is None
    assert G.mos_command("Des Moines") is None
    assert G.mos_command(" dsm ")[2] == "DSM"      # the script adds the K


def test_the_script_is_on_disk_and_in_the_minimal_look():
    path = os.path.join(_fb_sources.ROOT, G.SCRIPT_FILES["mos_guidance"])
    assert os.path.isfile(path), path
    assert "mos_guidance.py" in G._MINIMAL_LOOK_SCRIPTS


# --------------------------------------------------------------------------
# search and recents
# --------------------------------------------------------------------------
def test_search_lands_its_argument_in_the_station_box():
    assert App._PALETTE_ARG_FIELDS[TITLE] == "mos_icao"


def test_a_run_files_a_recent_under_the_index_title():
    assert App._RECENT_PRODUCT_TITLES["on_run_mos"] == TITLE


# --------------------------------------------------------------------------
# the handler, on a stub host
# --------------------------------------------------------------------------
class _Host:
    def __init__(self, icao, guidance="MAV", raw="parent"):
        self.mos_icao = _Entry(icao)
        self.mos_guidance = _Combo(guidance)
        self.mos_raw = _Combo(raw)
        self.jobs, self.errors = [], []

    def _spawn_job(self, cmd, out):
        self.jobs.append((cmd, out))

    def _error(self, msg):
        self.errors.append(msg)


def test_generate_spawns_the_script_with_the_pickers():
    h = _Host("KATL", "MEX", "none")
    App.on_run_mos(h)
    assert not h.errors
    (cmd, out), = h.jobs
    assert out == "DYNAMIC_CONUS"
    assert cmd[2:] == ["KATL", "--guidance", "MEX", "--raw", "none"]


def test_generate_with_a_point_explains_instead_of_running():
    h = _Host("34.1/-84.8")
    App.on_run_mos(h)
    assert not h.jobs
    assert "airport" in h.errors[0]


# --------------------------------------------------------------------------
# the map's station dot
# --------------------------------------------------------------------------
class _AimHost:
    def __init__(self, known):
        self._known = set(known)
        self.unfolded = []
        for name in ("meteogram_icao", "windrose_icao", "fcst_meteo_loc",
                     "gefs_plume_loc", "mos_icao"):
            setattr(self, name, _Entry("KFFC"))

    def _metar_station_codes(self):
        return self._known

    def _unfold_sections(self, entry):
        self.unfolded.append(entry)


def test_a_station_dot_fills_the_mos_box():
    h = _AimHost({"KATL"})
    App._aim_time_series(h, {"icao": "KATL", "lat": 33.63, "lon": -84.44})
    assert h.mos_icao.text() == "KATL"
    assert h.mos_icao in h.unfolded, "the row is in the folded section"


def test_a_bufkit_point_leaves_the_mos_box_alone():
    h = _AimHost(set())
    App._aim_time_series(h, {"icao": "ZZZZ", "lat": 40.0, "lon": -105.0})
    assert h.mos_icao.text() == "KFFC", "overwrote with a code that has no MOS"
    assert h.fcst_meteo_loc.text() == "40/-105"

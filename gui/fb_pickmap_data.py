"""fb_pickmap_data.py — what the three picker maps offer, as data.

The catalogs the launcher's picker panels are built from: the world regions on
the regional launcher (Mesoanalysis › Products), the poster cities on State
Maps, and the per-sub-tab target sets
on the Specialty hub. They live here rather than in frostbyte_gui.py because
they are tables, not behavior — a new snow region is a line in a list, and it
should not mean opening an 18,000-line file.

Two rules the tables have to keep:

  * `value` in a "set" payload is matched against Qt combo item text with
    findText, so it must be the combo's wording exactly, not a paraphrase.
  * `rows` and `targets` name widgets the launcher looks up in its own
    whitelists (_SPECIALTY_SET_COMBOS / _SPECIALTY_POINT_TARGETS). A name that
    is not on those lists does nothing — deliberately: a table is data, and
    data must not be able to reach an arbitrary attribute of the window.

The state map's bright-vs-dim list is NOT here. The launcher owns it
(_SPECIALTY_STATES), because it is the same list that decides whether the click
does anything, and a second copy is a drift waiting to happen.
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

# --------------------------------------------------------------------------
# The regional launcher (Mesoanalysis › Products) — the world picker
# --------------------------------------------------------------------------
# Boxes are picker geography, not product domains: recognizable, not
# scientific. `key` must match a key in the launcher's _region_rows registry.
# Overlaps resolve smallest-area-wins, so tighter boxes sit "on top".
#
# The fifth field is the region's round circumpolar counterpart, or None.
# Arctic and Antarctica are the only regions with a whole-hemisphere overview
# product, and it lives ON their row here rather than in a second, parallel
# table — "the polar disc belongs to ARCTIC" is then a fact the data states
# once, not a fact two lists have to be kept in agreement by hand. Drawn as
# an instrument badge over the polar band, amber so it reads as a different
# kind of control from the boxes; see region_discs() for how callers pull it
# back out.
REGIONS = [
    ("conus", "CONUS", (-125, -66, 24, 50),
     "RAP / NAM-3km analysis · SPC sectors · full severe + outlook suite",
     None),
    ("atl", "ATL", (-98, -15, 0, 45),
     "Atlantic basin · GFS + ICON blend · NHC country", None),
    ("epac", "EPAC", (-140, -80, 0, 30),
     "NHC East Pacific (140W–75W) · GFS + GOES-West WV", None),
    ("cpac", "CPAC", (-180, -140, 0, 35),
     "CPHC Central Pacific (180W–140W, Hawaii) · GFS + GOES-West WV", None),
    ("eu", "EU", (-15, 42, 34, 72),
     "Europe · GFS + ICON-EU 6.5 km blend", None),
    ("mideast", "MIDEAST", (24, 66, 10, 42),
     "Middle East · Meteosat IODC WV · dust / shamal products", None),
    ("wpac", "WPAC", (100, 180, 0, 42),
     "West Pacific · JTWC window · Himawari-9", None),
    ("au", "AU", (105, 180, -48, 0),
     "Australia · BoM city domains (click the 🗺 row button for cities)",
     None),
    ("arctic", "ARCTIC", (-180, 180, 66, 85),
     "Arctic sectors (Greenland default) · GFS + ICON polar blend",
     ("npolar", "N-POLAR", 75.5,
      "round North-Polar whole-Arctic disc · z500 / jet / MSLP …")),
    ("antarctica", "ANTARCTICA", (-180, 180, -85, -60),
     "Antarctic sectors · interior MSLP masked over the ice dome",
     ("spolar", "S-POLAR", -72.5,
      "round South-Polar whole-continent disc · z500 / jet / MSLP …")),
]


def region_discs():
    """The (key, label, lat, tip) rows for regions that carry a round
    circumpolar counterpart — pulled from REGIONS' fifth field rather than a
    second table, so a picker map that wants both a Box per region and a Disc
    per polar region builds the Disc list from here."""
    return [disc for *_row, disc in REGIONS if disc]


# Where the round N/S-POLAR charts actually reach: their rim sits at 50°, so
# any point poleward of it is genuinely on those discs. NOT the badge
# latitude in REGIONS' fifth field — that is picker geography, drawn over the
# polar band where a click can find it.
POLAR_RIM_LAT = 50.0


def regions_at(lon, lat):
    """The (key, label) rows whose product actually frames (lon, lat),
    tightest frame first.

    The answer to "I am looking HERE — what can the launcher draw of it?",
    asked by the globe's right-click menu. Boxes come back ordered by area
    so the most specific region leads (a Florida click reads CONUS, then
    ATL); the circumpolar discs, which frame half a hemisphere each, come
    last for the same reason. A point nothing frames returns [] — that is an
    answer too, and the menu says so rather than hiding the ask."""
    lon = float(lon)
    lat = float(lat)
    while lon > 180:
        lon -= 360
    while lon < -180:
        lon += 360
    hits = []
    for key, label, (w, e, s, n), _tip, _disc in REGIONS:
        if w <= lon <= e and s <= lat <= n:
            hits.append(((e - w) * (n - s), key, label))
    hits.sort()
    out = [(key, label) for _area, key, label in hits]
    for key, label, disc_lat, _tip in region_discs():
        if (lat >= POLAR_RIM_LAT and disc_lat > 0) or \
           (lat <= -POLAR_RIM_LAT and disc_lat < 0):
            out.append((key, label))
    return out


WORLD_EXTENT = (-180, 180, -85, 85)
# "that product row" was this map's first job, before the Charts page took
# the half and hid the launcher rows: a click lands on the page now (see the
# window's _on_region_picked), and the card's own hint has said so since.
REGION_IDLE = ("world region picker — hover a box, click to put the Charts "
               "page on that region · scroll to zoom, drag to pan")

# --------------------------------------------------------------------------
# State Maps — the state picker
# --------------------------------------------------------------------------
CONUS_EXTENT = (-127, -64, 22, 52)
# City 7-Day poster sites; labels must match combo_city7day item text.
POSTER_CITIES = [
    ("Rome, GA", -85.16, 34.26),
    ("Atlanta, GA", -84.39, 33.75),
    ("Savannah, GA", -81.09, 32.08),
    ("Jacksonville, FL", -81.66, 30.33),
    ("Biloxi, MS", -88.89, 30.40),
]
STATE_IDLE = ("state picker — bright states carry the full suite; any state "
              "takes a climate report; amber dots are 7-day poster cities "
              "· scroll to zoom, drag to pan")
STATE_TIP_ACTIVE = ("full suite: wx map · NDFD forecast · SPC / WWA / "
                    "mesoscale · climate report")
STATE_TIP_DIM = ("state suite not ported yet — click for the Daily "
                 "Climate Report")
CITY_TIP = "broadcast-style 7-day poster — click to select the city"

# --------------------------------------------------------------------------
# Specialty Plots — the hub, one target set per sub-tab
# --------------------------------------------------------------------------
SPECIALTY_EXTENT = WORLD_EXTENT
_CONUS_VIEW = (-127, -64, 22, 52)


# WHERE A REGION BOX STOPS BEING THE ANSWER.
#
# Aviation's map carries both kinds of question at once: four region boxes
# that aim the AIR/SIGMET chart at a quarter of the world, and a point mode
# that fills the meteogram rows with the spot under the cursor. pick_at
# resolves features before it will read bare map, so without a ceiling the
# boxes would eat every click inside CONUS, the Atlantic, the W Pacific and
# the EPAC -- which is most of the places you would ever want a meteogram.
#
# The ceiling is the SAME number the sounding dots come in at
# (WeatherLauncherApp._RAOB_ZOOM), so the map has one threshold rather than
# two: out here it is a chart of regions, and from the moment the stations
# appear it is a chart of places. test_specialty_merge pins them together.
STATION_ZOOM = 1.8


def _set(label, box, combo, value, rows, tip, max_zoom=0.0):
    """A box that aims one combo at one value."""
    return dict(label=label, box=box, tip=tip, max_zoom=max_zoom,
                payload={"kind": "set", "combo": combo, "value": value,
                         "rows": rows})


# The tropical hub's basin targets.
#
# THREE of them aim the Basin Environment rows, because three is all those
# products cover: Outlook, Shear and SST each offer Atlantic / E. Pacific /
# W. Pacific and nothing else. A box that aimed at a basin the products
# cannot draw would be a click that silently does nothing.
#
# The REST of JTWC's area of responsibility is boxed anyway, on the regions
# JTWC itself warns by -- its Significant Tropical Weather Advisories split
# the world at the Malay Peninsula and at 135E, not into one "WPAC". Those
# boxes carry no environment basin, because none exists for them; what they
# do carry is the ACE row, which does take WP / IO / SH. The tooltip on each
# says which rows it reaches, so the map never promises more than it aims.
_BASINS = [
    dict(label="ATL basin", box=(-100, -15, 3, 45), glyph="tc",
         tip="Atlantic hurricane basin — sets Outlook / Shear / SST / Waves "
             "to Atlantic, and Cumulative ACE to AL",
         payload={"kind": "basin", "basin": "Atlantic", "ace": "AL"}),
    dict(label="EPAC basin", box=(-142, -82, 0, 32), glyph="tc",
         tip="NHC East Pacific — sets Outlook / Shear / SST / Waves to "
             "E. Pacific, and Cumulative ACE to EP",
         payload={"kind": "basin", "basin": "E. Pacific", "ace": "EP"}),
    # JTWC's own regions, off its ABPW10 and ABIO10 boxes.
    dict(label="WPAC basin", box=(100, 180, 0, 45), glyph="tc",
         tip="JTWC Western North Pacific (180 to the Malay Peninsula) — sets "
             "Outlook / Shear / SST / Waves to W. Pacific, and ACE to WP",
         payload={"kind": "basin", "basin": "W. Pacific", "ace": "WP"}),
    dict(label="N INDIAN", box=(40, 100, 0, 30), glyph="tc",
         tip="JTWC North Indian Ocean (Malay Peninsula west to Africa) — "
             "aims Cumulative ACE at IO. The Outlook / Shear / SST products "
             "do not cover this basin.",
         payload={"kind": "basin", "ace": "IO"}),
    dict(label="S INDIAN", box=(30, 135, -40, 0), glyph="tc",
         tip="JTWC South Indian Ocean (135E west to Africa) — aims "
             "Cumulative ACE at SH. The Outlook / Shear / SST products do "
             "not cover this basin.",
         payload={"kind": "basin", "ace": "SH"}),
    # The South Pacific runs 135E east to South America, so it crosses the
    # antimeridian and a single lon0..lon1 box cannot hold it. Two boxes,
    # one payload -- clicking either aims the same row. They carry explicit
    # KEYS because the key is what the armed ring is drawn on and what the
    # launcher remembers per mode; two features sharing one would fight
    # over it, and padding a label with a space to break the tie would put
    # the hack in the thing the user reads.
    dict(label="S PACIFIC", key="spac_w", box=(135, 180, -40, 0), glyph="tc",
         tip="JTWC South Pacific (135E to the South American coast) — aims "
             "Cumulative ACE at SH. The Outlook / Shear / SST products do "
             "not cover this basin.",
         payload={"kind": "basin", "ace": "SH"}),
    dict(label="S PACIFIC", key="spac_e", box=(-180, -70, -40, 0), glyph="tc",
         tip="JTWC South Pacific (135E to the South American coast) — aims "
             "Cumulative ACE at SH. The Outlook / Shear / SST products do "
             "not cover this basin.",
         payload={"kind": "basin", "ace": "SH"}),
]

def basin_at(lat, lon):
    """The tropical basin a point falls in, as its _BASINS payload, or None.

    The storm globe is the Tropical tab's map now, and it draws no basin
    boxes — so a click on open water asks which basin it landed in rather
    than which rectangle it hit. Same boxes either way; only the question
    is turned around, which also means you no longer have to find the box's
    edge to aim a row at the Atlantic.

    Boxes are (lon0, lon1, lat0, lat1). The South Pacific is two of them
    because it crosses the antimeridian, and both carry the same payload,
    so the first hit is the answer whichever half was clicked.
    """
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return None
    while lon > 180.0:
        lon -= 360.0
    while lon < -180.0:
        lon += 360.0
    for b in _BASINS:
        lon0, lon1, lat0, lat1 = b["box"]
        if lat0 <= lat <= lat1 and lon0 <= lon <= lon1:
            return b
    return None


SPECIALTY_MODES = {
    "Tropical": dict(
        view=WORLD_EXTENT, grat=30, boxes=_BASINS, discs=[], badges=[],
        # The basins are a belt around a sphere, and half of them straddle
        # the antimeridian a flat frame has to cut. On the globe they are
        # what they are; opening over the Atlantic puts the NHC basins
        # under the cursor and the rest one drag away. There is no badge to
        # zoom back out with here, so double-click is the way home -- the
        # idle line says so.
        projection="globe", center=(12, -62),
        # Bathymetry moved to the Hydrology tab, but this is still the map
        # to pick an ocean point ON -- Hydrology's is a CONUS river frame.
        # The click fills the box over there; the tip says where it went.
        point=dict(targets=["wave_pt", "bathy_loc"], rows=["waves", "bathy"],
                   tip="drop a point → Waves point-forecast + Bathymetry "
                       "(Hydrology tab)"),
        # Orientation, not documentation: every feature's own tip says what
        # it aims when you hover it, and the strip has to FIT (see
        # PickMapPanel -- a long line used to push the tab sideways).
        # Every gesture the tab has, and nothing else: what a dot's COLOR
        # means is on the dot's own hover tip ("120 kt Cat 4"), and the
        # strip has to fit -- see PickMapPanel.
        idle="TROPICAL — click a system to aim the storm rows, right-click "
             "it for the discussion; a basin to aim its own, open ocean to "
             "drop a point"),
    "Aviation": dict(
        view=WORLD_EXTENT, grat=30,
        # The AWC-global-chart tab rides the house globe: orthographic,
        # drag to spin, scroll to zoom, opening on the Americas the way the
        # Mesoanalysis pane does. Every other sub-tab keeps the flat frame,
        # and moving one over is this pair of keys.
        projection="globe", center=(30, -90),
        boxes=[
            _set("CONUS", (-125, -66, 24, 50), "airsig_region", "conus",
                 ["airsig"], "AIR/SIGMET region → conus", STATION_ZOOM),
            _set("ATLANTIC", (-70, 0, 8, 50), "airsig_region", "atlantic",
                 ["airsig"], "AIR/SIGMET region → atlantic", STATION_ZOOM),
            # The product's own frame (airsigmet_map REGIONS['pacific'] is
            # the W Pacific, 100E–180). This box once sat over Alaska and
            # the NE Pacific — a click there launched a chart of the other
            # side of the ocean.
            _set("PACIFIC", (100, 180, -20, 55), "airsig_region", "pacific",
                 ["airsig"], "AIR/SIGMET region → pacific (W Pacific chart)",
                 STATION_ZOOM),
            _set("EPAC", (-140, -80, 0, 30), "airsig_region", "epac",
                 ["airsig"], "AIR/SIGMET region → epac", STATION_ZOOM),
        ],
        discs=[],
        badges=[dict(label="GLOBAL", tip="AIR/SIGMET region → global",
                     payload={"kind": "set", "combo": "airsig_region",
                              "value": "global", "rows": ["airsig"]})],
        # THE METEOGRAM HALF, since the two tabs became one. Zoom in past
        # the region boxes (STATION_ZOOM) and bare map fills the two rows
        # that take any point on earth; a sounding dot fills the rest of
        # them by name. The targets are the same two the Meteograms mode
        # carried when it was its own tab, so nothing about what a dropped
        # point MEANS changed -- only where the rows it fills now live.
        point=dict(targets=["fcst_meteo_loc", "gefs_plume_loc"],
                   rows=["fcst_meteo", "gefs_plume"],
                   tip="drop a point → fills the Forecast Meteogram + Ensemble Plume point"),
        # Tightened to the strip's own width. Naming the station plots cost
        # this line 235 px more than the narrowest window that ships can
        # show, and the tail is the half that gets clipped — so the map's
        # newest trick was the part nobody would have read.
        idle="AVIATION — AIR/SIGMETs by hazard over FIR lines: click aims "
             "the row, right-click the bulletin; zoom for soundings, "
             "station plots and meteogram points"),
    "Space & Astro": dict(
        view=WORLD_EXTENT, grat=30, boxes=[],
        discs=[dict(label="AURORA N", lat=75.5,
                    tip="OVATION aurora, NORTH polar disc",
                    payload={"kind": "aurora", "hemi": "north"}),
               dict(label="AURORA S", lat=-72.5,
                    tip="OVATION aurora, SOUTH polar disc",
                    payload={"kind": "aurora", "hemi": "south"})],
        badges=[],
        point=dict(targets=["astro_loc"], rows=["astro"],
                   tip="drop a point → fills the Astro location"),
        idle="SPACE & ASTRO — aurora discs at the poles, or click anywhere to "
             "set the Astro location"),
    "Climate": dict(
        view=WORLD_EXTENT, grat=30,
        boxes=[
            _set("CONUS", (-125, -66, 24, 50), "anomaly_region", "CONUS",
                 ["anomaly"], "anomaly maps → CONUS"),
            _set("EUROPE", (-12, 32, 35, 62), "anomaly_region", "Europe",
                 ["anomaly"], "anomaly maps → Europe"),
            _set("N. HEMISPHERE", (-180, 180, 0, 85), "anomaly_region",
                 "N. Hemisphere", ["anomaly"],
                 "anomaly maps → Northern Hemisphere"),
            _set("S. HEMISPHERE", (-180, 180, -85, 0), "anomaly_region",
                 "S. Hemisphere", ["anomaly"],
                 "anomaly maps → Southern Hemisphere"),
        ],
        discs=[],
        badges=[dict(label="GLOBAL", tip="anomaly maps → Global",
                     payload={"kind": "set", "combo": "anomaly_region",
                              "value": "Global", "rows": ["anomaly"]})],
        point=None,
        idle="CLIMATE — click a region for the anomaly maps (MJO/ENSO/"
             "teleconnections are global)"),
    "Hydrology": dict(
        view=_CONUS_VIEW, grat=10,
        boxes=[
            _set("NORTHEAST", (-82, -66, 37, 48), "hydro_region", "Northeast",
                 ["hydro"], "river flood / streamflow → Northeast"),
            _set("SOUTHEAST", (-95, -75, 24, 37), "hydro_region", "Southeast",
                 ["hydro"], "river flood / streamflow → Southeast"),
            _set("MIDWEST", (-97, -80, 37, 49), "hydro_region",
                 "Midwest / Ohio Valley", ["hydro"],
                 "river flood / streamflow → Midwest / Ohio Valley"),
            _set("S. PLAINS", (-107, -93, 25, 37), "hydro_region",
                 "Southern Plains", ["hydro"],
                 "river flood / streamflow → Southern Plains"),
            _set("WEST", (-125, -102, 31, 49), "hydro_region", "West",
                 ["hydro"], "river flood / streamflow → West"),
        ],
        discs=[],
        badges=[dict(label="CONUS", tip="river flood / streamflow → full CONUS",
                     payload={"kind": "set", "combo": "hydro_region",
                              "value": "CONUS", "rows": ["hydro"]})],
        point=dict(targets=["hydro_gauge_loc"], rows=["hydro_gauge"],
                   tip="drop a point → nearest river gauge (Single River Gauge row)"),
        idle="HYDROLOGY — click a region for flood/streamflow maps, or any "
             "point for the nearest gauge"),
    "Snow": dict(
        view=WORLD_EXTENT, grat=30,
        boxes=[
            _set("CONUS", (-125, -66, 24, 50), "snow_region", "CONUS",
                 ["snow"], "snow maps → CONUS"),
            _set("WEST US", (-125, -102, 31, 49), "snow_region",
                 "Western U.S.", ["snow"], "snow maps → Western U.S."),
            _set("ROCKIES", (-116, -104, 32, 49), "snow_region", "Rockies",
                 ["snow"], "snow maps → Rockies"),
            _set("SIERRA", (-124, -117, 35, 42), "snow_region",
                 "Sierra / California", ["snow"],
                 "snow maps → Sierra / California"),
            _set("PAC NW", (-125, -116, 42, 49), "snow_region",
                 "Pacific NW / Cascades", ["snow"],
                 "snow maps → Pacific NW / Cascades"),
            _set("GT LAKES", (-97, -82, 41, 49), "snow_region",
                 "Upper Midwest / Great Lakes", ["snow"],
                 "snow maps → Upper Midwest / Great Lakes"),
            _set("NORTHEAST", (-82, -66, 37, 48), "snow_region", "Northeast",
                 ["snow"], "snow maps → Northeast"),
            _set("EUROPE", (-10, 30, 36, 62), "snow_region", "Europe",
                 ["snow"], "snow maps → Europe"),
            _set("MIDEAST", (25, 65, 12, 42), "snow_region", "Middle East",
                 ["snow"], "snow maps → Middle East"),
            _set("HIMALAYA", (60, 105, 25, 45), "snow_region",
                 "Himalaya / Central Asia", ["snow"],
                 "snow maps → Himalaya / Central Asia"),
            _set("SE AU / NZ", (138, 179, -48, -30), "snow_region",
                 "SE Australia / New Zealand", ["snow"],
                 "snow maps → SE Australia / New Zealand"),
            _set("GREENLAND", (-75, -10, 58, 85), "snow_region",
                 "Greenland / Arctic", ["snow"],
                 "snow maps → Greenland / Arctic"),
        ],
        discs=[],
        badges=[dict(label="N. HEMI",
                     tip="snow maps → whole Northern Hemisphere",
                     payload={"kind": "set", "combo": "snow_region",
                              "value": "Northern Hemisphere", "rows": ["snow"]})],
        point=None,
        idle="SNOW — click a region for SNODAS / GFS snowfall maps (nested "
             "boxes: smallest wins)"),
}

CHIP_TIPS = {
    "Tropical": "storm tracker · TC diagnostics · recon · outlook / shear / SST "
                "· waves · meso models",
    "Aviation": "Skew-T soundings · route cross-sections · AIR/SIGMET hazard "
                "map · station meteograms, ensemble plumes and wind roses",
    "Space & Astro": "sun & moon · aurora discs · space-weather dashboard · HF "
                     "propagation",
    "Climate": "MJO phase · ENSO monitor · AO/NAO/PNA · anomaly maps",
    "Hydrology": "NWM/NWPS river flood status · streamflow · single-gauge "
                 "hydrographs · seabed bathymetry",
    "Snow": "SNODAS depth / SWE analysis · GFS Kuchera & 10:1 snowfall",
    "Damage Reports": "what actually happened · local storm reports · SPC's "
                      "filtered set · NWS damage surveys and rated tornado "
                      "tracks",
}

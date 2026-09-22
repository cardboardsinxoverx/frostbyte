"""Radiosonde (observed) sounding sites for skewt.py — 131 of them.

This is the network that actually launches a balloon. It is deliberately
separate from skewt.py's STATIONS dict, which is the union of everything the
module can plot SOMETHING for: STATIONS also carries ~1300 BUFKIT forecast
sites (skewt_fcst_sites.py) and a handful of plain airports kept for model
soundings. Asking any of those for an observed profile correctly comes back
empty, so the GUI's Skew-T map picker draws THIS table when the type is
Observed and the wider one when it is Forecast.

RAOB_SITES maps the station code the GUI/CLI takes ->
    (lat, lon, place, icao, wmo, spc_id, cycles, bufkit, feeds)

  code     the bare 3-letter code for CONUS (matching skewt_fcst_sites.py's
           keying), the full ICAO everywhere else — PANC, TJSJ, CYYQ
  icao     the real ICAO of the LAUNCH SITE, which is often not the airport
           the nearest city is named for: Birmingham launches from KBMX at
           Shelby County, not KBHM, and Rapid City from KUNR, not KRAP
  wmo      the WMO/synop number. Wyoming's archive answers to the ICAO for
           some stations and ONLY to this for others (all of Canada, most of
           Mexico, half of Alaska), so skewt.py tries both
  spc_id   the file name on SPC's sounding pages, or '' when SPC does not
           file this site at all (Alaska, the Pacific, most of Canada and
           Mexico). Usually the ICAO minus its K, but not always — Key West is
           KEYW/KEY, Phoenix is KPSR/74626. An empty one is load-bearing: it
           tells the fetch not to bother and the map's availability check not
           to read SPC's silence as "this station didn't fly"
  cycles   the synoptic hours this site was observed launching at, as a
           fallback for when the live availability check can't reach a feed.
           No longer 00/12 everywhere: Glasgow, Spokane and Great Falls run
           06/18, and a western tier runs 00/18
  bufkit   the BUFKIT id if NCEP also writes a model profile for this exact
           site, else ''. Launching a balloon does not earn you one — KUNR,
           KOKX and KGYX are blank, and an analysis there borrows the nearest
           site that does have a file. Note the two naming conventions: an
           airport files under its ICAO (KTLH), an NWS upper-air office under
           its bare code (OUN, FFC)
  feeds    which listings were seen carrying this site: S=SPC, I=IEM, W=only
           Wyoming answered. This decides whose SILENCE means something. SPC
           and IEM publish a roster per cycle, so if a site they carry is
           missing from one, it did not fly; Wyoming publishes no roster at
           all, so for a W site the live check has nothing to go on and the
           `cycles` timetable is the answer. Without this the whole Alaskan
           and Pacific network reads as permanently grounded

Regenerate with scripts/gen_skewt_raob_sites.py, which surveys SPC, IEM and
Wyoming for who is actually flying. Snapshot: 2026-07-31.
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


RAOB_SITES = {
    # --- A ---
    'ABQ': (35.05, -106.62, 'Albuquerque, NM', 'KABQ', '72365', 'ABQ', '00/18', 'KABQ', 'SI'),
    'ABR': (45.46, -98.43, 'Aberdeen, SD', 'KABR', '72659', 'ABR', '00/18', 'KABR', 'SI'),
    'ALB': (42.76, -73.8, 'Albany, NY', 'KALB', '72518', 'ALB', '00/12/18', 'KALB', 'S'),
    'AMA': (35.23, -101.7, 'Amarillo, TX', 'KAMA', '72363', 'AMA', '00/18', 'KAMA', 'SI'),
    'APX': (44.9, -84.717, 'Gaylord/Alpena, MI', 'KAPX', '72634', 'APX', '00/12', 'APX', 'SI'),
    # --- B ---
    'BIS': (46.78, -100.75, 'Bismarck, ND', 'KBIS', '72764', 'BIS', '00/18', 'KBIS', 'SI'),
    'BMX': (33.167, -86.767, 'Birmingham, AL', 'KBMX', '72230', 'BMX', '00/12', 'BMX', 'SI'),
    'BNA': (36.12, -86.68, 'Nashville, TN', 'KBNA', '72327', 'BNA', '00/12', 'KBNA', 'SI'),
    'BOI': (43.58, -116.22, 'Boise, ID', 'KBOI', '72681', 'BOI', '00/18', 'KBOI', 'SI'),
    'BRO': (25.9, -97.43, 'Brownsville, TX', 'KBRO', '72250', 'BRO', '00/18', 'KBRO', 'SI'),
    'BUF': (42.94, -78.73, 'Buffalo, NY', 'KBUF', '72528', 'BUF', '00/12', 'KBUF', 'SI'),
    # --- C ---
    'CAR': (46.88, -68.02, 'Caribou, ME', 'KCAR', '72712', 'CAR', '00/18', 'KCAR', 'SI'),
    'CHS': (32.91, -80.03, 'Charleston, SC', 'KCHS', '72208', 'CHS', '00/12', 'KCHS', 'SI'),
    'CRP': (27.77, -97.5, 'Corpus Christi, TX', 'KCRP', '72251', 'CRP', '00/18', 'KCRP', 'SI'),
    'CWEU': (80.0, -85.93, 'Eureka, NU', 'CWEU', '71917', '', '00/12', 'CWEU', 'W'),
    'CWLT': (82.5, -62.34, 'Alert, NU', 'CWLT', '71082', '', '12', 'CWLT', 'W'),
    'CWMW': (46.39, -75.96, 'Maniwaki, QB', 'CWMW', '71722', 'WMW', '00/12', 'CWMW', 'S'),
    'CWPL': (51.48, -90.2, 'Pickle Lake, ON', 'CWPL', '71845', 'WPL', '', '', 'S'),
    'CWSE': (53.533, -114.083, 'Edmonton, AB', 'CWSE', '71119', '', '00/12', 'CWSE', 'W'),
    'CYBK': (64.3, -96.0, 'Baker Lake, NU', 'CYBK', '71926', '', '00/12', 'CYBK', 'W'),
    'CYCB': (69.1, -105.1, 'Cambridge Bay, NU', 'CYCB', '71925', '', '00/12', 'CYCB', 'W'),
    'CYEV': (68.3, -133.5, 'Inuvik, NT', 'CYEV', '71957', '', '00/12', 'CYEV', 'W'),
    'CYFB': (63.76, -68.54, 'Frobisher/Iqaluit, NU', 'CYFB', '71909', '', '00/12', 'CYFB', 'W'),
    'CYJT': (48.54, -58.55, 'Stephenville, NF', 'CYJT', '71815', '', '00', 'CYJT', 'W'),
    'CYPH': (58.46, -78.12, 'Inukjuak, QB', 'CYPH', '71907', '', '00/12', '', 'W'),
    'CYQD': (53.98, -101.1, 'The Pas, MB', 'CYQD', '71867', '', '00/12', 'CYQD', 'W'),
    'CYQI': (43.84, -66.08, 'Yarmouth, NS', 'CYQI', '71603', 'YQI', '00/12', 'CYQI', 'S'),
    'CYRB': (74.72, -94.95, 'Resolute, NU', 'CYRB', '71924', '', '00/12', 'CYRB', 'W'),
    'CYSM': (60.01, -112.0, 'Fort Smith, NT', 'CYSM', '71934', '', '12', 'CYSM', 'W'),
    'CYUX': (68.79, -81.25, 'Hall Beach, NU', 'CYUX', '71081', '', '00/12', 'CYUX', 'W'),
    'CYVP': (58.11, -68.42, 'Kuujjuaq, QB', 'CYVP', '71906', '', '00/12', 'CYVP', 'W'),
    'CYVQ': (65.28, -126.8, 'Norman Wells, NT', 'CYVQ', '71043', '', '00/12', 'CYVQ', 'W'),
    'CYXS': (53.89, -122.68, 'Prince George, BC', 'CYXS', '71908', '', '00/12', 'CYXS', 'W'),
    'CYXY': (60.73, -135.07, 'Whitehorse, YK', 'CYXY', '71964', '', '00/12', 'CYXY', 'W'),
    'CYYE': (58.84, -122.6, 'Fort Nelson, BC', 'CYYE', '71945', '', '00/12', 'CYYE', 'W'),
    'CYYQ': (58.73, -94.07, 'Churchill, MB', 'CYYQ', '71913', '', '00/12', 'CYYQ', 'W'),
    'CYYR': (53.33, -60.42, 'Goose Bay, NF', 'CYYR', '71816', '', '12', 'CYYR', 'W'),
    'CYZT': (50.69, -127.37, 'Port Hardy, BC', 'CYZT', '71109', '', '00/12', 'CYZT', 'W'),
    'CYZV': (50.23, -66.27, 'Sept Iles, QB', 'CYZV', '71811', '', '00/12', 'CYZV', 'W'),
    # --- D ---
    'DDC': (37.78, -99.97, 'Dodge City, KS', 'KDDC', '72451', 'DDC', '00/18', 'KDDC', 'SI'),
    'DRT': (29.38, -100.92, 'Del Rio, TX', 'KDRT', '72261', 'DRT', '00/12', 'KDRT', 'SI'),
    'DTX': (42.71, -83.47, 'Detroit, MI', 'KDTX', '72632', 'DTX', '00/12', 'DTX', 'SI'),
    'DVN': (41.62, -90.58, 'Davenport, IA', 'KDVN', '74455', 'DVN', '00/12/18', 'DVN', 'SI'),
    # --- E ---
    'EDZE': (51.4, 6.97, 'Essen, DE', 'EDZE', '10410', '', '00/12', '', 'W'),
    'EGDR': (50.218, -5.326, 'Camborne, UK', 'EGDR', '03808', '', '00/12', 'EGDR', 'W'),
    'EIDW': (51.93, -10.25, 'Valentia, IE', 'EIDW', '03953', '', '00/12', 'EIDW', 'W'),
    'EPZ': (31.87, -106.7, 'El Paso, TX', 'KEPZ', '72364', 'EPZ', '00/18', 'KEPZ', 'SI'),
    'EYW': (24.55, -81.75, 'Key West, FL', 'KEYW', '72201', 'KEY', '00/12', 'KEYW', 'S'),
    # --- F ---
    'FFC': (33.35, -84.56, 'Peachtree City, GA', 'KFFC', '72215', 'FFC', '00/12', 'FFC', 'SI'),
    'FGZ': (35.23, -111.82, 'Flagstaff, AZ', 'KFGZ', '72376', 'FGZ', '00/18', '', 'SI'),
    'FWD': (32.817, -97.283, 'Fort Worth, TX', 'KFWD', '72249', 'FWD', '00/12', 'FWD', 'SI'),
    # --- G ---
    'GGW': (48.21, -106.63, 'Glasgow, MT', 'KGGW', '72768', 'GGW', '00/06/18', 'KGGW', 'SI'),
    'GJT': (39.12, -108.53, 'Grand Junction, CO', 'KGJT', '72476', 'GJT', '00/18', 'KGJT', 'SI'),
    'GRB': (44.48, -88.13, 'Green Bay, WI', 'KGRB', '72645', 'GRB', '00/12/18', 'KGRB', 'SI'),
    'GSO': (36.01, -79.95, 'Greensboro, NC', 'KGSO', '72317', 'GSO', '00/12', 'KGSO', 'SI'),
    'GYX': (43.9, -70.25, 'Gray, ME', 'KGYX', '74389', 'GYX', '00/12', 'GYX', 'SI'),
    # --- I ---
    'IAD': (38.96, -77.45, 'Washington/Dulles, VA', 'KIAD', '72403', 'IAD', '00/12', 'KIAD', 'SI'),
    'ILN': (39.43, -83.8, 'Wilmington, OH', 'KILN', '72426', 'ILN', '00/12', 'ILN', 'SI'),
    'ILX': (40.15, -89.333, 'Lincoln, IL', 'KILX', '74560', 'ILX', '00/12', 'ILX', 'SI'),
    'INL': (48.58, -93.38, 'International Falls, MN', 'KINL', '72747', 'INL', '00/12', 'KINL', 'SI'),
    # --- J ---
    'JAN': (32.33, -90.08, 'Jackson, MS', 'KJAN', '72235', 'JAN', '00/12', 'KJAN', 'SI'),
    'JAX': (30.494, -81.688, 'Jacksonville, FL', 'KJAX', '72206', 'JAX', '12/18', 'KJAX', 'SI'),
    # --- L ---
    'LBF': (41.14, -100.68, 'North Platte, NE', 'KLBF', '72562', 'LBF', '00/18', 'KLBF', 'SI'),
    'LCH': (30.12, -93.22, 'Lake Charles, LA', 'KLCH', '72240', 'LCH', '00/18', 'KLCH', 'SI'),
    'LFPO': (48.773, 2.012, 'Trappes, FR', 'LFPO', '07145', '', '00/12', '', 'W'),
    'LIRE': (41.65, 12.43, 'Pratica di Mare, IT', 'LIRE', '16245', '', '00', '', 'W'),
    'LIX': (30.333, -89.833, 'Slidell, LA', 'KLIX', '72233', 'LIX', '00/12', '', 'S'),
    'LKN': (40.867, -115.717, 'Elko, NV', 'KLKN', '72582', 'LKN', '00/18', 'KLKN', 'SI'),
    'LZK': (34.84, -92.25, 'Little Rock, AR', 'KLZK', '72340', 'LZK', '00/12', 'KLZK', 'SI'),
    # --- M ---
    'MAF': (31.933, -102.2, 'Midland, TX', 'KMAF', '72265', 'MAF', '00/18', 'KMAF', 'SI'),
    'MFL': (25.75, -80.367, 'Miami, FL', 'KMFL', '72202', 'MFL', '00/12/18', '', 'SI'),
    'MFR': (42.38, -122.87, 'Medford, OR', 'KMFR', '72597', 'MFR', '00/18', 'KMFR', 'SI'),
    'MHX': (34.767, -76.867, 'Morehead/Newport, NC', 'KMHX', '72305', 'MHX', '00/12/18', 'KMHX', 'SI'),
    'MMAN': (25.87, -100.23, 'Monterrey, MX', 'MMAN', '76394', '', '00/12', '', 'W'),
    'MMCU': (28.7, -105.97, 'Chihuahua Intl, MX', 'MMCU', '76225', '76225', '00/12', 'MMCU', 'S'),
    'MMMD': (20.98, -89.65, 'Merida, MX', 'MMMD', '76644', '', '00', 'MMMD', 'W'),
    'MMVR': (19.15, -96.18, 'Veracruz, MX', 'MMVR', '76692', '', '00', 'MMVR', 'W'),
    'MPX': (44.85, -93.567, 'Twin Cities/Chanhassen, MN', 'KMPX', '72649', 'MPX', '00/12', 'MPX', 'SI'),
    # --- N ---
    'NKX': (32.88, -117.15, 'San Diego, CA', 'KNKX', '72293', 'NKX', '00/12', 'NKX', 'SI'),
    'NZNV': (-46.41, 168.31, 'Invercargill, NZ', 'NZNV', '93844', '', '00/12', '', 'W'),
    'NZWP': (-36.78, 174.63, 'Auckland, NZ', 'NZWP', '93112', '', '00/12', '', 'W'),
    # --- O ---
    'OAK': (37.7, -122.22, 'Oakland, CA', 'KOAK', '72493', 'OAK', '00/12', 'KOAK', 'SI'),
    'OAX': (41.317, -96.367, 'Omaha/Valley, NE', 'KOAX', '72558', 'OAX', '00/18', 'OAX', 'SI'),
    'OKX': (40.867, -72.867, 'Brookhaven/Upton, NY', 'KOKX', '72501', 'OKX', '00/12', 'OKX', 'SI'),
    'OTBD': (24.55, 39.7, 'Doha, QA', 'OTBD', '40430', '', '00/12', 'OTBD', 'W'),
    'OTX': (47.68, -117.63, 'Spokane, WA', 'KOTX', '72786', 'OTX', '06/18', 'KOTX', 'SI'),
    'OUN': (35.246, -97.472, 'Norman, OK', 'KOUN', '72357', 'OUN', '00/12', 'OUN', 'SI'),
    # --- P ---
    'PABE': (60.78, -161.8, 'Bethel, AK', 'PABE', '70219', '', '12', 'PABE', 'W'),
    'PABR': (71.29, -156.77, 'Barrow, AK', 'PABR', '70026', '', '12/18', 'PABR', 'W'),
    'PACD': (55.21, -162.72, 'Cold Bay, AK', 'PACD', '70316', '', '00', 'PACD', 'W'),
    'PADQ': (57.76, -152.5, 'Kodiak, AK', 'PADQ', '70350', '', '00/12', 'PADQ', 'I'),
    'PAFA': (64.82, -147.87, 'Fairbanks, AK', 'PAFA', '70261', '', '12', 'PAFA', 'W'),
    'PAKN': (58.68, -156.65, 'King Salmon, AK', 'PAKN', '70326', '', '12', 'PAKN', 'I'),
    'PAMC': (62.95, -155.61, 'McGrath, AK', 'PAMC', '70231', '', '00/12', 'PAMC', 'W'),
    'PANC': (61.17, -150.0, 'Anchorage, AK', 'PANC', '70273', '', '00/12', 'PANC', 'I'),
    'PANT': (55.04, -131.57, 'Annette Island, AK', 'PANT', '70398', '', '12', 'PANT', 'W'),
    'PAOM': (64.5, -165.44, 'Nome, AK', 'PAOM', '70200', '', '12', 'PAOM', 'W'),
    'PAYA': (59.52, -139.67, 'Yakutat, AK', 'PAYA', '70361', '', '00/12', 'PAYA', 'W'),
    'PGAC': (13.55, 144.817, 'Taguac, GU', 'PGAC', '91212', '', '00/12', '', 'W'),
    'PHLI': (21.98, -159.35, 'Lihue, HI', 'PHLI', '91165', '', '00/12/18', 'PHLI', 'I'),
    'PHTO': (19.72, -155.07, 'Hilo, HI', 'PHTO', '91285', '', '00', 'PHTO', 'W'),
    'PIT': (40.51, -80.22, 'Pittsburgh, PA', 'KPIT', '72520', 'PIT', '00/12', 'KPIT', 'SI'),
    'PKMJ': (7.08, 171.38, 'Majuro, MH', 'PKMJ', '91376', '', '00/12', 'PKMJ', 'W'),
    'PSR': (33.433, -112.017, 'Phoenix, AZ', 'KPSR', '74626', '74626', '00/12', 'PSR', 'S'),
    # --- R ---
    'REV': (39.567, -119.8, 'Reno, NV', 'KREV', '72489', 'REV', '00/12', 'KREV', 'SI'),
    'RIW': (43.05, -108.45, 'Riverton, WY', 'KRIW', '72672', 'RIW', '00/18', 'KRIW', 'SI'),
    'RJFK': (31.55, 130.55, 'Kagoshima, JP', 'RJFK', '47827', '', '00/12', '', 'W'),
    'RJTD': (36.05, 140.13, 'Tateno, JP', 'RJTD', '47646', '', '00/12', '', 'W'),
    'RNK': (37.2, -80.4, 'Blacksburg, VA', 'KRNK', '72318', 'RNK', '00/12/18', 'KRNK', 'SI'),
    # --- S ---
    'SBBR': (-15.86, -47.93, 'Brasilia, BR', 'SBBR', '83378', '', '00/12', '', 'W'),
    'SCEL': (-33.654, -71.613, 'Santiago, CL', 'SCEL', '85586', '', '00/12', 'SCEL', 'W'),
    'SGF': (37.23, -93.4, 'Springfield, MO', 'KSGF', '72440', 'SGF', '00/12', 'KSGF', 'SI'),
    'SHV': (32.45, -93.83, 'Shreveport, LA', 'KSHV', '72248', 'SHV', '00/18', 'KSHV', 'SI'),
    'SLC': (40.79, -111.97, 'Salt Lake City, UT', 'KSLC', '72572', 'SLC', '00/18', 'KSLC', 'SI'),
    'SLE': (44.93, -123.02, 'Salem, OR', 'KSLE', '72694', 'SLE', '00/12', 'KSLE', 'SI'),
    # --- T ---
    'TBW': (27.7, -82.4, 'Tampa, FL', 'KTBW', '72210', 'TBW', '00/12', 'TBW', 'SI'),
    'TFX': (47.467, -111.383, 'Great Falls, MT', 'KTFX', '72776', 'TFX', '06/18', '', 'SI'),
    'TJSJ': (18.43, -66.0, 'San Juan, PR', 'TJSJ', '78526', '', '00/12', 'TJSJ', 'I'),
    'TOP': (39.08, -95.62, 'Topeka, KS', 'KTOP', '72456', 'TOP', '00/12', 'KTOP', 'SI'),
    # --- U ---
    'UIL': (47.96, -124.55, 'Quillayute, WA', 'KUIL', '72797', 'UIL', '00/12', 'UIL', 'SI'),
    'UNR': (44.067, -103.2, 'Rapid City, SD', 'KUNR', '72662', 'UNR', '00/18', '', 'SI'),
    # --- V ---
    'VBG': (34.75, -120.57, 'Vandenberg AFB, CA', 'KVBG', '72393', 'VBG', '00/12', 'KVBG', 'SI'),
    'VEF': (36.05, -115.183, 'Las Vegas, NV', 'KVEF', '72388', 'VEF', '12/18', '', 'SI'),
    'VHHH': (22.312, 114.173, 'Hong Kong, CN', 'VHHH', '45004', '', '00/06/12', '', 'W'),
    'VIDP': (28.58, 77.2, 'New Delhi, IN', 'VIDP', '42182', '', '12', '', 'W'),
    'VPS': (30.48, -86.53, 'Eglin AFB, FL', 'KVPS', '72221', 'VPS', '', 'VPS', 'S'),
    # --- X ---
    'XMR': (28.468, -80.567, 'Cocoa Beach, FL', 'KXMR', '74794', 'XMR', '00', 'XMR', 'S'),
    # --- Y ---
    'YBBN': (-27.39, 153.13, 'Brisbane, AU', 'YBBN', '94578', '', '12', '', 'W'),
    'YPPH': (-31.93, 115.98, 'Perth, AU', 'YPPH', '94610', '', '00/12', '', 'W'),
    'YSSY': (-33.946, 151.173, 'Sydney, AU', 'YSSY', '94767', '', '18', '', 'W'),
    # --- Z ---
    'ZBAA': (39.93, 116.28, 'Beijing, CN', 'ZBAA', '54511', '', '12', '', 'W'),
}


# Framing for the GUI's map picker. Same windows skewt_fcst_sites.MAP_REGIONS
# uses, so the picker frames Observed and Forecast identically.
MAP_REGIONS = {
    'CONUS':               (-126.0, -66.0, 23.5, 50.0),
    'Alaska':              (-174.0, -128.0, 51.0, 72.0),
    'Hawaii & Pacific':    (-179.0, -153.0, -16.0, 30.0),
    'Canada':              (-142.0, -51.0, 41.0, 84.0),
    'Mexico & Caribbean':  (-119.0, -58.0, 5.0, 33.0),
    'Rest of world':       (-180.0, 180.0, -90.0, 90.0),
}


def site(code):
    """The RAOB_SITES row for a station code, or None."""
    return RAOB_SITES.get(str(code).strip().upper())


def idents(code):
    """(icao, wmo, spc_id) for a station code — the three names the observed
    feeds key on. Falls back to the old string surgery for a code that isn't a
    radiosonde site: pad a bare 3-letter code to a K-ICAO, strip the K back off
    for SPC. That guess is right for a US airport and wrong for everything
    else, which is exactly why this table exists."""
    sc = str(code).strip().upper()
    row = RAOB_SITES.get(sc)
    if row:
        return row[3], row[4], row[5]
    icao = f"K{sc}" if len(sc) == 3 else sc
    if len(sc) == 3:
        spc = sc
    elif sc.startswith("K") and len(sc) == 4:
        spc = sc[1:]
    else:
        spc = ""                      # SPC files North America only
    return icao, "", spc


def scheduled_cycles(code):
    """{0, 12} — the synoptic hours this site is known to launch at, or an
    empty set if it isn't a radiosonde site or the survey never pinned it
    down. Static: the live check in skewt.observed_availability() is the
    authority, and this only answers when that can't reach a feed."""
    row = RAOB_SITES.get(str(code).strip().upper())
    if not row or not row[6]:
        return set()
    return {int(h) for h in row[6].split('/')}


def by_spc_id():
    """{spc id: station code} — for turning SPC's per-cycle listing back into
    our codes."""
    return {row[5]: code for code, row in RAOB_SITES.items() if row[5]}


def by_icao():
    """{ICAO: station code} — for turning IEM's bulk listing back into ours."""
    return {row[3]: code for code, row in RAOB_SITES.items()}


def bufkit_id(code):
    """The BUFKIT id for a radiosonde site that has its own model profile, else
    None. Most of the network has one; the ones that don't sit at a WFO office
    or a university rather than an airport."""
    row = RAOB_SITES.get(str(code).strip().upper())
    return (row[7] or None) if row else None


def cycle_rosters(code):
    """Which per-cycle rosters cover this site, as a subset of {'S', 'I'} —
    SPC's sounding page and IEM's raob webservice. Absence from a roster that
    covers the site is evidence it didn't fly; absence from one that doesn't is
    nothing at all. Empty for the Wyoming-only sites (most of Alaska, the
    Pacific, Canada and Mexico), where no feed publishes who went up.

    A set rather than a flag so a caller can tell whether the roster that would
    have known actually answered this time."""
    row = RAOB_SITES.get(str(code).strip().upper())
    return set(row[8]) & {"S", "I"} if row else set()

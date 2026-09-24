"""WSR-88D (NEXRAD) site catalog for the Satellite & Radar tab's dual-pol
browser — every radar the Unidata THREDDS Level III feed actually carries.

Kept as its own module (not inside radar_nexrad.py) for the same reason the
GUI hardcodes its product alias maps: the Radar rail's site combo needs this
list without importing the render stack, and radar_nexrad.py needs it without
importing Qt.

Generated from NCEI's nexrad-stations.txt (the HOMR station table), filtered
to the 4-letter IDs whose 3-letter directory exists on
thredds.ucar.edu/thredds/catalog/nexrad/level3 — 158 WSR-88Ds.

The 45 Terminal Doppler Weather Radars (TDWR_SITES, the T-prefixed IDs) are
on the same Level III feed under their airport's three letters: TZ0-TZ2
reflectivity and TV0-TV2 velocity out to 48 nm, TZL long-range reflectivity
out to 225 nm, plus NST/NMD/NVW (checked on the unidata-nexrad-level3 bucket,
2026-09-24; TR0-TR2 turn up at EWR and JFK only, now and then). Their
coordinates are the ones each radar writes in its own Level III header. A
TDWR is single-polarization with its own product numbers, so the rail's
WSR-88D buttons are translated for it (site_product).

Each entry: ICAO -> (place name, state/territory, latitude, longitude).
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

SITES = {
    "KABR": ('Aberdeen', "SD", 45.455833, -98.413333),
    "KABX": ('Albuquerque', "NM", 35.149722, -106.82388),
    "KAKQ": ('Norfolk/Richmond', "VA", 36.98405, -77.007361),
    "KAMA": ('Amarillo', "TX", 35.233333, -101.70927),
    "KAMX": ('Miami', "FL", 25.611083, -80.412667),
    "KAPX": ('Gaylord', "MI", 44.90635, -84.719533),
    "KARX": ('La Crosse', "WI", 43.822778, -91.191111),
    "KATX": ('Seattle', "WA", 48.194611, -122.49569),
    "KBBX": ('Beale AFB', "CA", 39.495639, -121.63161),
    "KBGM": ('Binghamton', "NY", 42.199694, -75.984722),
    "KBHX": ('Eureka', "CA", 40.498583, -124.29216),
    "KBIS": ('Bismarck', "ND", 46.770833, -100.76055),
    "KBLX": ('Billings', "MT", 45.853778, -108.6068),
    "KBMX": ('Birmingham', "AL", 33.172417, -86.770167),
    "KBOX": ('Boston', "MA", 41.955778, -71.136861),
    "KBRO": ('Brownsville', "TX", 25.916, -97.418967),
    "KBUF": ('Buffalo', "NY", 42.948789, -78.736781),
    "KBYX": ('Key West', "FL", 24.5975, -81.703167),
    "KCAE": ('Columbia', "SC", 33.948722, -81.118278),
    "KCBW": ('Houlton', "ME", 46.03925, -67.806431),
    "KCBX": ('Boise', "ID", 43.490217, -116.23603),
    "KCCX": ('State College', "PA", 40.923167, -78.003722),
    "KCLE": ('Cleveland', "OH", 41.413217, -81.859867),
    "KCLX": ('Charleston', "SC", 32.655528, -81.042194),
    "KCRP": ('Corpus Christi', "TX", 27.784017, -97.51125),
    "KCXX": ('Burlington', "VT", 44.511, -73.166431),
    "KCYS": ('Cheyenne', "WY", 41.151919, -104.80603),
    "KDAX": ('Sacramento', "CA", 38.501111, -121.67783),
    "KDDC": ('Dodge City', "KS", 37.760833, -99.968889),
    "KDFX": ('Laughlin AFB', "TX", 29.273139, -100.28033),
    "KDGX": ('Jackson Brandon', "MS", 32.279944, -89.984444),
    "KDIX": ('Philadelphia', "NJ", 39.947089, -74.410731),
    "KDLH": ('Duluth', "MN", 46.836944, -92.209722),
    "KDMX": ('Des Moines', "IA", 41.7312, -93.722869),
    "KDOX": ('Dover AFB', "DE", 38.825767, -75.440117),
    "KDTX": ('Detroit', "MI", 42.7, -83.471667),
    "KDVN": ('Davenport', "IA", 41.611667, -90.580833),
    "KDYX": ('Dyess AFB', "TX", 32.5385, -99.254333),
    "KEAX": ('Kansas City', "MO", 38.81025, -94.264472),
    "KEMX": ('Tucson', "AZ", 31.89365, -110.63025),
    "KENX": ('Albany', "NY", 42.586556, -74.064083),
    "KEOX": ('Fort Rucker', "AL", 31.460556, -85.459389),
    "KEPZ": ('El Paso', "NM", 31.873056, -106.698),
    "KESX": ('Las Vegas', "NV", 35.70135, -114.89165),
    "KEVX": ('Eglin AFB', "FL", 30.565033, -85.921667),
    "KEWX": ('Austin San Antonio', "TX", 29.704056, -98.028611),
    "KEYX": ('Edwards', "CA", 35.09785, -117.56075),
    "KFCX": ('Roanoke', "VA", 37.0244, -80.273969),
    "KFDR": ('Altus AFB', "OK", 34.362194, -98.976667),
    "KFDX": ('Cannon AFB', "NM", 34.634167, -103.61888),
    "KFFC": ('Atlanta', "GA", 33.36355, -84.56595),
    "KFSD": ('Sioux Falls', "SD", 43.587778, -96.729444),
    "KFSX": ('Flagstaff', "AZ", 34.574333, -111.19844),
    "KFTG": ('Denver Front Range Ap', "CO", 39.786639, -104.5458),
    "KFWS": ('Dallas', "TX", 32.573, -97.30315),
    "KGGW": ('Glasgow', "MT", 48.206361, -106.62469),
    "KGJX": ('Grand Junction', "CO", 39.062169, -108.21376),
    "KGLD": ('Goodland', "KS", 39.366944, -101.70027),
    "KGRB": ('Green Bay', "WI", 44.498633, -88.111111),
    "KGRK": ('Fort Hood', "TX", 30.721833, -97.382944),
    "KGRR": ('Grand Rapids', "MI", 42.893889, -85.544889),
    "KGSP": ('Greer', "SC", 34.883306, -82.219833),
    "KGWX": ('Columbus AFB', "MS", 33.896917, -88.329194),
    "KGYX": ('Portland', "ME", 43.891306, -70.256361),
    "KHDC": ('Hammond Municipal Airport', "LA", 30.5193, -90.4074),
    "KHDX": ('Holloman AFB', "NM", 33.077, -106.12003),
    "KHGX": ('Houston', "TX", 29.4719, -95.078733),
    "KHNX": ('San Joaquin Valley', "CA", 36.314181, -119.63213),
    "KHPX": ('Fort Campbell', "KY", 36.736972, -87.285583),
    "KHTX": ('Huntsville', "AL", 34.930556, -86.083611),
    "KICT": ('Wichita', "KS", 37.654444, -97.443056),
    "KICX": ('Cedar City', "UT", 37.59105, -112.86218),
    "KILN": ('Cincinnati', "OH", 39.420483, -83.82145),
    "KILX": ('Lincoln', "IL", 40.1505, -89.336792),
    "KIND": ('Indianapolis', "IN", 39.7075, -86.280278),
    "KINX": ('Tulsa', "OK", 36.175131, -95.564161),
    "KIWA": ('Phoenix', "AZ", 33.289233, -111.66991),
    "KIWX": ('Fort Wayne', "IN", 41.358611, -85.7),
    "KJAX": ('Jacksonville', "FL", 30.484633, -81.7019),
    "KJGX": ('Robins AFB', "GA", 32.675683, -83.350833),
    "KJKL": ('Jackson', "KY", 37.590833, -83.313056),
    "KLBB": ('Lubbock', "TX", 33.654139, -101.81416),
    "KLCH": ('Lake Charles', "LA", 30.125306, -93.215889),
    "KLGX": ('Langley Hill NW Washington', "WA", 47.116944, -124.10666),
    "KLNX": ('North Platte', "NE", 41.957944, -100.57622),
    "KLOT": ('Chicago', "IL", 41.604444, -88.084444),
    "KLRX": ('Elko', "NV", 40.73955, -116.8027),
    "KLSX": ('St Louis', "MO", 38.698611, -90.682778),
    "KLTX": ('Wilmington', "NC", 33.98915, -78.429108),
    "KLVX": ('Louisville', "KY", 37.975278, -85.943889),
    "KLWX": ('Sterling', "VA", 38.976111, -77.4875),
    "KLZK": ('Little Rock', "AR", 34.8365, -92.262194),
    "KMAF": ('Midland Odessa', "TX", 31.943461, -102.18925),
    "KMAX": ('Medford', "OR", 42.081169, -122.71736),
    "KMBX": ('Minot AFB', "ND", 48.393056, -100.86444),
    "KMHX": ('Morehead City', "NC", 34.775908, -76.876189),
    "KMKX": ('Milwaukee', "WI", 42.9679, -88.550667),
    "KMLB": ('Melbourne', "FL", 28.113194, -80.654083),
    "KMOB": ('Mobile', "AL", 30.679444, -88.24),
    "KMPX": ('Minneapolis', "MN", 44.848889, -93.565528),
    "KMQT": ('Marquette', "MI", 46.531111, -87.548333),
    "KMRX": ('Knoxville', "TN", 36.168611, -83.401944),
    "KMSX": ('Missoula', "MT", 47.041, -113.98622),
    "KMTX": ('Salt Lake City', "UT", 41.262778, -112.44777),
    "KMUX": ('San Francisco', "CA", 37.155222, -121.89844),
    "KMVX": ('Grand Forks', "ND", 47.527778, -97.325556),
    "KMXX": ('Maxwell AFB', "AL", 32.53665, -85.78975),
    "KNKX": ('San Diego', "CA", 32.919017, -117.0418),
    "KNQA": ('Memphis', "TN", 35.344722, -89.873333),
    "KOAX": ('Omaha', "NE", 41.320369, -96.366819),
    "KOHX": ('Nashville', "TN", 36.247222, -86.5625),
    "KOKX": ('New York City', "NY", 40.865528, -72.863917),
    "KOTX": ('Spokane', "WA", 47.680417, -117.62677),
    "KPAH": ('Paducah', "KY", 37.068333, -88.771944),
    "KPBZ": ('Pittsburgh', "PA", 40.531717, -80.217967),
    "KPDT": ('Pendleton', "OR", 45.69065, -118.85293),
    "KPOE": ('Fort Polk', "LA", 31.155278, -92.976111),
    "KPUX": ('Pueblo', "CO", 38.45955, -104.18135),
    "KRAX": ('Raleigh Durham', "NC", 35.665519, -78.48975),
    "KRGX": ('Reno', "NV", 39.754056, -119.46202),
    "KRIW": ('Riverton', "WY", 43.066089, -108.4773),
    "KRLX": ('Charleston', "WV", 38.311111, -81.722778),
    "KRTX": ('Portland', "OR", 45.715039, -122.965),
    "KSFX": ('Pocatello', "ID", 43.1056, -112.68613),
    "KSGF": ('Springfield', "MO", 37.235239, -93.400419),
    "KSHV": ('Shreveport', "LA", 32.450833, -93.84125),
    "KSJT": ('San Angelo', "TX", 31.371278, -100.4925),
    "KSOX": ('Santa Ana Mountains', "CA", 33.817733, -117.636),
    "KSRX": ('Fort Smith', "AR", 35.290417, -94.361889),
    "KTBW": ('Tampa', "FL", 27.7055, -82.401778),
    "KTFX": ('Great Falls', "MT", 47.459583, -111.38533),
    "KTLH": ('Tallahassee', "FL", 30.397583, -84.328944),
    "KTLX": ('Oklahoma City', "OK", 35.333361, -97.277761),
    "KTWX": ('Topeka', "KS", 38.99695, -96.23255),
    "KTYX": ('Fort Drum', "NY", 43.755694, -75.679861),
    "KUDX": ('Rapid City', "SD", 44.124722, -102.83),
    "KUEX": ('Hastings', "NE", 40.320833, -98.441944),
    "KVAX": ('Moody AFB', "GA", 30.890278, -83.001806),
    "KVBX": ('Vandenberg AFB', "CA", 34.83855, -120.39791),
    "KVNX": ('Vance AFB', "OK", 36.740617, -98.127717),
    "KVTX": ('Los Angeles', "CA", 34.412017, -119.17875),
    "KVWX": ('Evansville', "IN", 38.26025, -87.724528),
    "KYUX": ('Yuma', "AZ", 32.495281, -114.65671),
    "PABC": ('Bethel Faa', "AK", 60.791944, -161.87638),
    "PACG": ('Sitka', "AK", 56.852778, -135.52916),
    "PAEC": ('Nome', "AK", 64.511389, -165.295),
    "PAHG": ('Anchorage', "AK", 60.725914, -151.35146),
    "PAIH": ('Middleton Island', "AK", 59.460767, -146.30344),
    "PAKC": ('King Salmon', "AK", 58.679444, -156.62944),
    "PAPD": ('Fairbanks', "AK", 65.035114, -147.50143),
    "PGUA": ('Andersen AFB Agana', "GU", 13.455833, 144.811111),
    "PHKI": ('South Kauai', "HI", 21.893889, -159.5525),
    "PHKM": ('Kamuela', "HI", 20.125278, -155.77777),
    "PHMO": ('Molokai', "HI", 21.132778, -157.18027),
    "PHWA": ('South Shore', "HI", 19.095, -155.56888),
    "RKJK": ('Kunsan', "KR", 35.924167, 126.622222),
    "RKSG": ('Camp Humphreys', "KR", 37.207569, 127.285561),
    "TJUA": ('San Juan', "PR", 18.115667, -66.078167),
    # Australia (Bureau of Meteorology / BOM)
    "YADL": ('Adelaide (Buckland Park)', "SA", -34.6170, 138.4689),
    "YALB": ('Albany', "WA", -35.0306, 117.8039),
    "YAPN": ('Appin (Sydney)', "NSW", -34.2625, 150.7744),
    "YASP": ('Alice Springs', "NT", -23.8217, 133.9017),
    "YBAI": ('Bairnsdale (Gippsland)', "VIC", -37.8867, 147.5606),
    "YBBN": ('Brisbane (Mt Stapylton)', "QLD", -27.7178, 153.2400),
    "YBCS": ('Cairns (Biboohra)', "QLD", -16.8522, 145.3475),
    "YBMG": ('Brisbane (Marburg)', "QLD", -27.6081, 152.5392),
    "YBMK": ('Mackay', "QLD", -21.1172, 149.2172),
    "YBRM": ('Broome', "WA", -17.9481, 122.2344),
    "YBTL": ('Townsville (Hervey Range)', "QLD", -19.4219, 146.5492),
    "YCED": ('Ceduna', "SA", -32.1297, 133.7025),
    "YDAM": ('Dampier', "WA", -20.6528, 116.7117),
    "YGAM": ('Mount Gambier', "SA", -37.7400, 140.7800),
    "YGER": ('Geraldton', "WA", -28.8028, 114.6975),
    "YGLD": ('Gladstone', "QLD", -23.8569, 151.2619),
    "YGOV": ('Gove', "NT", -12.2742, 136.8208),
    "YGRA": ('Grafton (Newcastle)', "NSW", -29.6225, 152.9631),
    "YGYM": ('Gympie (Mt Kanigan)', "QLD", -25.9575, 152.5769),
    "YHCQ": ('Halls Creek', "WA", -18.2292, 127.6631),
    "YKAL": ('Kalgoorlie', "WA", -30.7844, 121.4542),
    "YLEA": ('Learmonth', "WA", -22.2356, 114.0889),
    "YMIL": ('Mildura', "VIC", -34.2289, 142.0861),
    "YMML": ('Melbourne (Laverton)', "VIC", -37.8553, 144.7554),
    "YMWA": ('Hobart (Mt Wellington)', "TAS", -42.8947, 147.2403),
    "YMOR": ('Moree', "NSW", -29.4978, 149.8519),
    "YMRT": ('Mornington Island', "QLD", -16.6700, 139.1700),
    "YNAM": ('Namoi', "NSW", -30.3153, 150.0150),
    "YNEW": ('Newcastle', "NSW", -32.7933, 151.8344),
    "YNFI": ('Norfolk Island', "NF", -29.0333, 167.9333),
    "YPDN": ('Darwin (Berrimah)', "NT", -12.4571, 130.9252),
    "YPHE": ('Port Hedland', "WA", -20.3728, 118.6317),
    "YPLN": ('Port Lincoln', "SA", -34.5986, 135.5303),
    "YPPH": ('Perth (Serpentine)', "WA", -32.3917, 115.8670),
    "YSCB": ('Canberra (Captain\'s Flat)', "NSW", -35.6622, 149.5122),
    "YSSY": ('Sydney (Terrey Hills)', "NSW", -33.7008, 151.2094),
    "YTAM": ('Tamworth', "NSW", -31.0742, 150.8467),
    "YTIN": ('Katherine (Tindal)', "NT", -14.5161, 132.3789),
    "YTNK": ('Tennant Creek', "NT", -19.6425, 134.1833),
    "YWAG": ('Wagga Wagga', "NSW", -35.1661, 147.4664),
    "YWAK": ('Watheroo', "WA", -30.3100, 115.8800),
    "YWEI": ('Weipa', "QLD", -12.6744, 141.9239),
    "YWLI": ('Willis Island', "QLD", -16.2881, 149.9653),
    "YWYM": ('Wyndham', "WA", -15.4517, 128.1219),
    "YYAR": ('Yarrawonga', "VIC", -36.0294, 146.0289),
    # Canada (Environment and Climate Change Canada / ECCC)
    "CWDR": ('Dryden', "ON", 49.8550, -92.7980),
    "CWFT": ('Ottawa / Franktown', "ON", 45.0414, -76.1136),
    "CWHK": ('Edmonton / Carvel', "AB", 53.5600, -114.1560),
    "CWKR": ('Toronto / King City', "ON", 43.9639, -79.5742),
    "CWMG": ('Montreal / McGill', "QC", 45.4294, -73.9381),
    "CWPG": ('Prince George', "BC", 53.6260, -122.6780),
    "CWRA": ('Saskatoon / Radisson', "SK", 52.5270, -107.4420),
    "CWSB": ('Bethune', "SK", 50.5670, -105.1830),
    "CWSS": ('Calgary / Strathmore', "AB", 51.2060, -113.3980),
    "CWTP": ('St. John\'s / Holyrood', "NL", 47.3400, -53.1250),
    "CWTR": ('Timmins', "ON", 48.5670, -81.3833),
    "CWVK": ('Vernon', "BC", 50.2170, -119.3170),
    "CWVR": ('Vancouver / Aldergrove', "BC", 49.0160, -122.4870),
    "CWWG": ('Winnipeg / Woodlands', "MB", 50.1550, -97.7780),
    "CWXN": ('Exeter', "ON", 43.3700, -81.3833),
    # New Zealand (MetService)
    "NZCH": ('Christchurch (Marahau)', "NZ", -43.6000, 172.5000),
    "NZDN": ('Dunedin (Swampy Summit)', "NZ", -45.7800, 170.4700),
    "NZGS": ('Gisborne', "NZ", -38.6600, 177.9800),
    "NZKL": ('Auckland (Muriwai)', "NZ", -36.7900, 174.4500),
    "NZNP": ('New Plymouth', "NZ", -39.0100, 174.1800),
    "NZNV": ('Invercargill', "NZ", -46.4100, 168.3200),
    "NZWN": ('Wellington (Kau Kau)', "NZ", -41.2400, 174.7700),
    # Japan (Japan Meteorological Agency / JMA)
    "RJAA": ('Tokyo (Narita)', "JP", 35.7647, 140.3864),
    "RJBB": ('Osaka (Kansai)', "JP", 34.4347, 135.2442),
    "RJCC": ('Sapporo (Chitose)', "JP", 42.7753, 141.6922),
    "RJFF": ('Fukuoka', "JP", 33.5859, 130.4506),
    "RJGG": ('Nagoya (Chubu)', "JP", 34.8583, 136.8053),
    "RJTT": ('Tokyo (Haneda)', "JP", 35.5494, 139.7798),
    "ROAH": ('Naha (Okinawa)', "JP", 26.1958, 127.6458),
    # United Kingdom & Ireland (UK Met Office / Met Éireann)
    "EGBB": ('Birmingham (Clee Hill)', "UK", 52.4000, -2.5900),
    "EGCC": ('Manchester (Ingham)', "UK", 53.3300, -2.6300),
    "EGLL": ('London (Chenies)', "UK", 51.6850, -0.5360),
    "EGPH": ('Edinburgh (Castor Bay)', "UK", 55.9500, -3.3700),
    "EIDW": ('Dublin (Shannon)', "IE", 53.4200, -6.2700),
    # Germany (Deutscher Wetterdienst / DWD)
    "EDDB": ('Berlin (Prohn)', "DE", 52.3667, 13.5033),
    "EDDF": ('Frankfurt (Offenbach)', "DE", 50.0333, 8.5705),
    "EDDH": ('Hamburg (Boostedt)', "DE", 53.6304, 9.9882),
    "EDDM": ('Munich (Isen)', "DE", 48.3538, 11.7861),
    # South Africa (South African Weather Service / SAWS)
    "FACT": ('Cape Town (Stellenbosch)', "ZA", -33.9700, 18.6000),
    "FALE": ('Durban (King Shaka)', "ZA", -29.6100, 31.1100),
    "FAOR": ('Johannesburg (Irene)', "ZA", -25.9100, 28.2100),
    "FAPE": ('Gqeberha / Port Elizabeth', "ZA", -33.9800, 25.6100),
    # France (Météo-France / ARAMIS)
    "LFBD": ('Bordeaux (Mérignac)', "FR", 44.8283, -0.7156),
    "LFBO": ('Toulouse (Blagnac)', "FR", 43.6291, 1.3638),
    "LFLL": ('Lyon (Saint-Exupéry)', "FR", 45.7256, 5.0811),
    "LFML": ('Marseille (Marignane)', "FR", 43.4367, 5.2150),
    "LFPG": ('Paris (Charles de Gaulle)', "FR", 49.0097, 2.5478),
    "LFPO": ('Paris (Orly)', "FR", 48.7262, 2.3652),
    # Brazil (DECEA / INMET / CEMADEN)
    "SBBR": ('Brasília', "DF", -15.8697, -47.9208),
    "SBCF": ('Belo Horizonte (Confins)', "MG", -19.6244, -43.9719),
    "SBGL": ('Rio de Janeiro (Galeão)', "RJ", -22.8089, -43.2436),
    "SBPA": ('Porto Alegre (Salgado Filho)', "RS", -29.9939, -51.1711),
    "SBRF": ('Recife (Guararapes)', "PE", -8.1264, -34.9228),
    "SBSP": ('São Paulo (Congonhas)', "SP", -23.6261, -46.6564),
    # Mexico (Servicio Meteorológico Nacional / SMN)
    "MMGL": ('Guadalajara (Miguel Hidalgo)', "JAL", 20.5218, -103.3110),
    "MMMX": ('Mexico City (Benito Juárez)', "CMX", 19.4363, -99.0721),
    "MMMY": ('Monterrey (Mariano Escobedo)', "NLE", 25.7785, -100.1070),
    "MMPV": ('Puerto Vallarta', "JAL", 20.6801, -105.2540),
    "MMTJ": ('Tijuana', "BCN", 32.5411, -116.9700),
    "MMUN": ('Cancún', "ROO", 21.0365, -86.8771),
    # India (India Meteorological Department / IMD)
    "VABB": ('Mumbai (CSIA)', "MH", 19.0896, 72.8656),
    "VECC": ('Kolkata (Dum Dum)', "WB", 22.6547, 88.4467),
    "VIDP": ('New Delhi (Palam / IGI)', "DL", 28.5562, 77.1000),
    "VOBL": ('Bengaluru (Kempegowda)', "KA", 13.1986, 77.7066),
    "VOMM": ('Chennai (Meenambakkam)', "TN", 12.9941, 80.1709),
    "VOTV": ('Thiruvananthapuram', "KL", 8.4821, 76.9200),
    # Philippines (PAGASA)
    "RPLB": ('Subic Bay', "PH", 14.7944, 120.2714),
    "RPLL": ('Manila (NAIA)', "PH", 14.5086, 121.0194),
    "RPMD": ('Davao (Francisco Bangoy)', "PH", 7.1253, 125.6458),
    "RPVP": ('Puerto Princesa', "PH", 9.7421, 118.7592),
    "RPVM": ('Cebu (Mactan)', "PH", 10.3075, 123.9794),
    # Spain (AEMET)
    "LEBL": ('Barcelona (El Prat)', "CT", 41.2974, 2.0785),
    "LEMD": ('Madrid (Barajas)', "MD", 40.4719, -3.5626),
    "LEMG": ('Málaga (Mijas)', "AN", 36.6749, -4.4991),
    "LEST": ('Santiago de Compostela', "GA", 42.8963, -8.4151),
    "LEVC": ('Valencia (Cullera)', "VC", 39.4893, -0.4816),
    # Italy (Aeronautica Militare / Protezione Civile)
    "LIMC": ('Milan (Malpensa)', "LOM", 45.6306, 8.7281),
    "LIPE": ('Bologna (San Pietro)', "EMR", 44.5354, 11.2886),
    "LIPZ": ('Venice (Concordia)', "VEN", 45.5053, 12.3519),
    "LIRF": ('Rome (Fiumicino)', "LAZ", 41.8003, 12.2389),
    # Argentina (Servicio Meteorológico Nacional / SMN)
    "SABE": ('Buenos Aires (Aeroparque)', "BA", -34.5592, -58.4156),
    "SACO": ('Córdoba', "CB", -31.3236, -64.2080),
    "SAER": ('Ezeiza (Ministro Pistarini)', "BA", -34.8222, -58.5358),
    "SANC": ('Resistencia', "CH", -27.4497, -59.0561),
    "SAVC": ('Comodoro Rivadavia', "CHB", -45.7853, -67.4656),
    # Switzerland (MeteoSwiss)
    "LSGG": ('Geneva (La Dôle)', "GE", 46.2381, 6.1089),
    "LSZH": ('Zurich (Albis)', "ZH", 47.4581, 8.5481),
    # Netherlands (KNMI)
    "EHAM": ('Amsterdam / De Bilt', "UT", 52.3086, 4.7639),
    "EHDL": ('Den Helder', "NH", 52.9233, 4.7800),
    # United Arab Emirates (National Center of Meteorology / NCM)
    "OMAA": ('Abu Dhabi International', "UAE", 24.4330, 54.6511),
    "OMAL": ('Al Ain International', "UAE", 24.2617, 55.6092),
    "OMDB": ('Dubai International', "UAE", 25.2532, 55.3657),
    "OMSJ": ('Sharjah International', "UAE", 25.3286, 55.5172),
    # Saudi Arabia (National Center for Meteorology / NCM)
    "OEAB": ('Abha', "KSA", 18.2404, 42.6566),
    "OEDF": ('Dammam (King Fahd)', "KSA", 26.4712, 49.7978),
    "OEJN": ('Jeddah (King Abdulaziz)', "KSA", 21.6796, 39.1565),
    "OEMA": ('Medina (Prince Mohammad)', "KSA", 24.5534, 39.7051),
    "OERK": ('Riyadh (King Khalid)', "KSA", 24.9576, 46.6988),
    # Qatar (Qatar Meteorology Department)
    "OTHH": ('Doha (Hamad International)', "QA", 25.2731, 51.6081),
    # Oman (Oman Meteorology)
    "OOMS": ('Muscat International', "OM", 23.5933, 58.2844),
    "OOSA": ('Salalah International', "OM", 17.0383, 54.0914),
    # Kuwait (Kuwait Meteorological Department)
    "OKBK": ('Kuwait International', "KW", 29.2261, 47.9803),
    # Bahrain (Bahrain Meteorological Directorate)
    "OBBI": ('Bahrain International', "BH", 26.2708, 50.6336),
    # Jordan (Jordan Meteorological Department)
    "OJAI": ('Amman (Queen Alia)', "JO", 31.7225, 35.9932),
    # Turkey (Turkish State Meteorological Service / TSMS)
    "LTAC": ('Ankara (Esenboğa)', "TR", 40.1281, 32.9950),
    "LTAF": ('Adana (Şakirpaşa)', "TR", 37.0019, 35.2803),
    "LTAI": ('Antalya', "TR", 36.8987, 30.8005),
    "LTBJ": ('Izmir (Adnan Menderes)', "TR", 38.2924, 27.1570),
    "LTFM": ('Istanbul Airport', "TR", 41.2753, 28.7519),
    # Israel (Israel Meteorological Service / IMS)
    "LLBG": ('Tel Aviv (Ben Gurion)', "IL", 32.0094, 34.8856),
    # Egypt (Egyptian Meteorological Authority / EMA)
    "HEAX": ('Alexandria (Borg El Arab)', "EG", 30.9178, 29.6964),
    "HECA": ('Cairo International', "EG", 30.1219, 31.4056),
}
# The WSR-88Ds (the first block above): what resolve() prefers.
_FEED_88D = frozenset(k for k in SITES if k[0] in "KPT" or k in ("RKJK",
                                                                  "RKSG"))


# Terminal Doppler Weather Radars: ICAO -> (place, state, lat, lon), the
# position from each radar's own Level III header (TZL, 2026-07..09).
TDWR_SITES = {
    "TADW": ('Andrews AFB TDWR', "MD", 38.695, -76.845),
    "TATL": ('Atlanta TDWR', "GA", 33.647, -84.262),
    "TBNA": ('Nashville TDWR', "TN", 35.980, -86.662),
    "TBOS": ('Boston TDWR', "MA", 42.158, -70.933),
    "TBWI": ('Baltimore TDWR', "MD", 39.090, -76.630),
    "TCLT": ('Charlotte TDWR', "NC", 35.337, -80.885),
    "TCMH": ('Columbus TDWR', "OH", 40.006, -82.715),
    "TCVG": ('Cincinnati TDWR', "KY", 38.898, -84.580),
    "TDAL": ('Dallas Love Field TDWR', "TX", 32.926, -96.968),
    "TDAY": ('Dayton TDWR', "OH", 40.022, -84.123),
    "TDCA": ('Washington National TDWR', "MD", 38.759, -76.962),
    "TDEN": ('Denver TDWR', "CO", 39.727, -104.526),
    "TDFW": ('Dallas/Fort Worth TDWR', "TX", 33.065, -96.918),
    "TDTW": ('Detroit TDWR', "MI", 42.111, -83.515),
    "TEWR": ('Newark TDWR', "NJ", 40.594, -74.270),
    "TFLL": ('Fort Lauderdale TDWR', "FL", 26.143, -80.344),
    "THOU": ('Houston Hobby TDWR', "TX", 29.516, -95.242),
    "TIAD": ('Washington Dulles TDWR', "VA", 39.084, -77.529),
    "TIAH": ('Houston Intercontinental TDWR', "TX", 30.065, -95.567),
    "TICH": ('Wichita TDWR', "KS", 37.507, -97.437),
    "TIDS": ('Indianapolis TDWR', "IN", 39.637, -86.435),
    "TJFK": ('New York JFK TDWR', "NY", 40.589, -73.880),
    "TLAS": ('Las Vegas TDWR', "NV", 36.144, -115.007),
    "TLVE": ('Cleveland TDWR', "OH", 41.290, -82.008),
    "TMCI": ('Kansas City TDWR', "MO", 39.499, -94.742),
    "TMCO": ('Orlando TDWR', "FL", 28.344, -81.326),
    "TMDW": ('Chicago Midway TDWR', "IL", 41.651, -87.730),
    "TMEM": ('Memphis TDWR', "TN", 34.896, -89.993),
    "TMIA": ('Miami TDWR', "FL", 25.758, -80.491),
    "TMKE": ('Milwaukee TDWR', "WI", 42.819, -88.046),
    "TMSP": ('Minneapolis TDWR', "MN", 44.871, -92.933),
    "TMSY": ('New Orleans TDWR', "LA", 30.022, -90.403),
    "TOKC": ('Oklahoma City TDWR', "OK", 35.276, -97.510),
    "TORD": ("Chicago O'Hare TDWR", "IL", 41.797, -87.858),
    "TPBI": ('West Palm Beach TDWR', "FL", 26.688, -80.273),
    "TPHL": ('Philadelphia TDWR', "PA", 39.949, -75.070),
    "TPHX": ('Phoenix TDWR', "AZ", 33.420, -112.163),
    "TPIT": ('Pittsburgh TDWR', "PA", 40.501, -80.486),
    "TRDU": ('Raleigh-Durham TDWR', "NC", 36.002, -78.697),
    "TSDF": ('Louisville TDWR', "KY", 38.046, -85.611),
    "TSJU": ('San Juan TDWR', "PR", 18.474, -66.180),
    "TSLC": ('Salt Lake City TDWR', "UT", 40.967, -111.930),
    "TSTL": ('St Louis TDWR', "MO", 38.805, -90.489),
    "TTPA": ('Tampa TDWR', "FL", 27.860, -82.518),
    "TTUL": ('Tulsa TDWR', "OK", 36.071, -95.826),
}
SITES.update(TDWR_SITES)


def is_tdwr(icao):
    return str(icao or "").upper() in TDWR_SITES


# What the rail's WSR-88D buttons load on a TDWR. Reflectivity tilts 1-3 are
# its three short-range tilts and tilt 4 its long-range scan (it has no
# fourth tilt, and TZL is the one that reaches past 48 nm); velocity tilts
# 1-3 likewise. The VWP is the same product. Everything else -- SRM, the
# dual-pol trio, precip, VIL, echo tops, HHC -- a TDWR does not make.
TDWR_EQUIV = {"N0B": "TZ0", "N1B": "TZ1", "N2B": "TZ2", "N3B": "TZL",
              "N0G": "TV0", "N1G": "TV1", "N2U": "TV2", "NVW": "NVW"}
TDWR_CODES = ("TZ0", "TZ1", "TZ2", "TZL", "TV0", "TV1", "TV2")


def site_product(icao, code):
    """The product `code` means at radar `icao`: itself at a WSR-88D (a
    TDWR-only code there is None), its TDWR counterpart at a TDWR (None
    where a TDWR has none)."""
    code = str(code or "").upper()
    if not is_tdwr(icao):
        return None if code in TDWR_CODES else code
    if code in TDWR_CODES:
        return code
    return TDWR_EQUIV.get(code)


def site_label(icao):
    """The combo/menu line for a site: 'KFFC — Atlanta, GA'."""
    name, st, _lat, _lon = SITES[icao]
    return f"{icao} — {name}, {st}" if st else f"{icao} — {name}"


def site3(icao):
    """The THREDDS Level III directory name: the ICAO minus its network
    letter (KLOT -> LOT, PGUA -> GUA, TJUA -> JUA)."""
    return icao[1:].upper()


def resolve(text):
    """A user-typed site, however written ('klot', 'LOT', 'KLOT — Chicago,
    IL'), back to its catalog ICAO — or None."""
    t = (text or "").strip().upper()
    if not t:
        return None
    t = t.split("—")[0].split("-")[0].strip()
    if t in SITES:
        return t
    if len(t) == 3:
        # A few three-letter ids are shared with the international entries
        # (FLL is Fort Lauderdale's TDWR and Lyon's LFLL): the radars on the
        # Level III feed win -- WSR-88Ds, then TDWRs.
        hits = [icao for icao in SITES if icao[1:] == t]
        hits.sort(key=lambda i: (0 if i in _FEED_88D else
                                 1 if i in TDWR_SITES else 2))
        return hits[0] if hits else None
    return None

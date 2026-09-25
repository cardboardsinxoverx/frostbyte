"""fb_metar_rmk.py — the remarks group of a METAR, read into plain rows.

A station's plotted model carries the numbers the engine assimilated: a
temperature, a dewpoint, a pressure, a barb. What it cannot carry is the
tail of the report, and the tail is where an observer puts the things that
decide a forecast — the pressure has fallen 1.4 mb in three hours, the wind
peaked at 45 kt at 1732Z, it has rained a tenth since 12Z, the freezing-rain
sensor is out, the thunderstorm ended at :30.

None of that is hard to look up and all of it is hard to READ. `58009` and
`T02440217` are the two most information-dense groups in American surface
observing and neither is legible at a glance, so this reads them.

WHAT IT DECODES AND WHAT IT DOES NOT. The principle is: expand what is
OPAQUE, label what is merely TERSE. A coded numeric group nobody can read
without a manual gets spelled out in full. A group that is already plain to
anyone who reads observations — `3/4V1 1/2`, `RY11` — gets a label saying
what it is and is then shown as transmitted, because rewriting it would be
churn rather than help.

NOTHING DISAPPEARS. A token this does not recognize is not dropped; it is
collected and shown under "not decoded". A silent omission would teach a
reader that the remarks held nothing else, which is the one lie a decoder
sitting under a verbatim product must never tell. The verbatim text is
always above it, so the two can be checked against each other.

Group definitions follow the National Weather Service's surface observing
conventions (FMH-1); the wording of each expansion is FrostByte's own.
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

import re

# -- small vocabularies ------------------------------------------------------
_DIRS = {"N": "north", "NE": "northeast", "E": "east", "SE": "southeast",
         "S": "south", "SW": "southwest", "W": "west", "NW": "northwest",
         "ALQDS": "all quadrants", "OHD": "overhead", "DSNT": "distant",
         "VC": "in the vicinity", "AND": "and", "MOV": "moving",
         "ALQS": "all quadrants", "OMTNS": "over the mountains",
         "OVR": "over", "THRU": "through", "STNRY": "stationary"}

_FREQ = {"OCNL": "occasional", "FRQ": "frequent", "CONS": "continuous",
         "ISOL": "isolated", "DSIPTG": "dissipating"}

# The layer remark that Canadian and Mexican stations append: a cloud type
# and its coverage in eighths, repeated down through the deck. It is the one
# place a report says how much of the sky each LAYER holds rather than how
# much is covered cumulatively, which is what a sky condition group gives.
_LAYER = {"CI": "cirrus", "CC": "cirrocumulus", "CS": "cirrostratus",
          "AC": "altocumulus", "AS": "altostratus", "NS": "nimbostratus",
          "SC": "stratocumulus", "ST": "stratus", "SF": "stratus fractus",
          "CF": "cumulus fractus", "CU": "cumulus", "CB": "cumulonimbus",
          "TCU": "towering cumulus", "ACC": "altocumulus castellanus",
          "FG": "fog", "BR": "mist", "HZ": "haze", "FU": "smoke",
          "SN": "snow", "RA": "rain", "DU": "dust"}
_LAYER_RE = re.compile("^(?:(%s)(\\d))+$" % "|".join(sorted(
    _LAYER, key=len, reverse=True)))
_LAYER_ONE = re.compile("(%s)(\\d)" % "|".join(sorted(
    _LAYER, key=len, reverse=True)))

# "VIS MISG", "CLD MISG": a whole group the station could not supply.
_MISG = {"VIS": "visibility", "CLD": "cloud", "WND": "wind",
         "PCPN": "precipitation", "SLP": "sea level pressure",
         "RVR": "runway visual range", "TSTM": "thunderstorm",
         "DP": "dewpoint", "PRES": "pressure", "T": "temperature",
         "ICG": "icing", "TURB": "turbulence", "WIND": "wind",
         "CIG": "ceiling", "SFC": "the surface observation"}

_LTG = {"IC": "in-cloud", "CG": "cloud-to-ground", "CC": "cloud-to-cloud",
        "CA": "cloud-to-air"}

_INTENSITY = {"-": "light ", "+": "heavy ", "": ""}

_DESCRIPTOR = {"MI": "shallow ", "PR": "partial ", "BC": "patchy ",
               "DR": "drifting ", "BL": "blowing ", "SH": "showery ",
               "TS": "thunderstorm with ", "FZ": "freezing "}

_PHENOM = {"DZ": "drizzle", "RA": "rain", "SN": "snow", "SG": "snow grains",
           "IC": "ice crystals", "PL": "ice pellets", "GR": "hail",
           "GS": "small hail", "UP": "unknown precipitation", "BR": "mist",
           "FG": "fog", "FU": "smoke", "VA": "volcanic ash", "DU": "dust",
           "SA": "sand", "HZ": "haze", "PY": "spray", "PO": "dust whirls",
           "SQ": "squalls", "FC": "a funnel cloud", "SS": "a sandstorm",
           "DS": "a duststorm", "TS": "a thunderstorm"}

# TS and SH are both descriptors and phenomena in their own right;
# in a timing group they stand alone, and an article would read wrong
# in front of the verb that follows.
_BARE = {"TS": "thunderstorm", "FC": "funnel cloud",
         "SS": "sandstorm", "DS": "duststorm"}

# The pressure-tendency characteristic, WMO code table 0200. The three-hour
# CHANGE is in the digits that follow; this is the SHAPE of that change, and
# the shape is the part a forecaster actually reads a front off.
_TENDENCY = {
    "0": "rising, then falling — higher than 3 h ago",
    "1": "rising, then steady or rising more slowly — higher",
    "2": "rising steadily or unsteadily — higher",
    "3": "falling or steady, then rising; or rising faster — higher",
    "4": "steady — the same as 3 h ago",
    "5": "falling, then rising — lower than 3 h ago, or the same",
    "6": "falling, then steady or falling more slowly — lower",
    "7": "falling steadily or unsteadily — lower",
    "8": "steady or rising, then falling; or falling faster — lower",
}

_SENSORS = {
    "RVRNO": "runway visual range is not available",
    "PWINO": "the present-weather sensor is out",
    "PNO": "the tipping-bucket rain gauge is out",
    "FZRANO": "the freezing-rain sensor is out",
    "TSNO": "the lightning detector is out (thunder may be unreported)",
    "VISNO": "a secondary visibility sensor is out",
    "CHINO": "a secondary ceiling sensor is out",
    "SLPNO": "sea level pressure is not available",
}

_CLOUD_L = ("no low cloud", "fair-weather cumulus",
            "cumulus of moderate or great vertical extent",
            "cumulonimbus without an anvil",
            "stratocumulus spread from cumulus",
            "stratocumulus not from spreading cumulus",
            "stratus or stratus fractus",
            "ragged low cloud of bad weather",
            "cumulus and stratocumulus at different levels",
            "cumulonimbus with an anvil")
_CLOUD_M = ("no middle cloud", "thin altostratus",
            "thick altostratus or nimbostratus",
            "thin altocumulus at one level",
            "altocumulus patches, lenticular or changing",
            "altocumulus in bands, thickening",
            "altocumulus spread from cumulus or cumulonimbus",
            "altocumulus in layers, or with altostratus",
            "altocumulus castellanus or floccus",
            "altocumulus of a chaotic sky")
_CLOUD_H = ("no high cloud", "wispy cirrus", "dense cirrus in patches",
            "dense cirrus left by cumulonimbus",
            "cirrus hooks, thickening",
            "cirrus and cirrostratus bands, low in the sky",
            "cirrus and cirrostratus bands, high in the sky",
            "cirrostratus covering the whole sky",
            "cirrostratus not covering the sky and not growing",
            "cirrocumulus alone or dominant")

# -- token patterns ----------------------------------------------------------
_RE = {
    "auto": re.compile(r"^A[O0]([12])A?$"),
    "slp": re.compile(r"^SLP(\d{3})$"),
    "temps": re.compile(r"^T([01])(\d{3})(?:([01])(\d{3}))?$"),
    "tmax": re.compile(r"^1([01])(\d{3})$"),
    "tmin": re.compile(r"^2([01])(\d{3})$"),
    "t24": re.compile(r"^4([01])(\d{3})([01])(\d{3})$"),
    "tend": re.compile(r"^5([0-8])(\d{3})$"),
    "p1h": re.compile(r"^P(\d{4})$"),
    "p6h": re.compile(r"^6(\d{4}|////)$"),
    "p24h": re.compile(r"^7(\d{4}|////)$"),
    "snodep": re.compile(r"^4/(\d{3})$"),
    "snow6": re.compile(r"^931(\d{3})$"),
    "snoweq": re.compile(r"^933(\d{3})$"),
    "sun": re.compile(r"^98(\d{3})$"),
    "cloudtypes": re.compile(r"^8/([\d/])([\d/])([\d/])$"),
    "cigvar": re.compile(r"^(\d{3})V(\d{3})$"),
    "begend": re.compile(r"^(?:[+-]?(?:VC)?[A-Z]{2,6}(?:[BE]\d{2,4})+)+$"),
    "ltg": re.compile(r"^LTG([A-Z]*)$"),
}

# Groups that read plainly as transmitted: labelled, then passed through.
_AS_SENT = {"TWR": "visibility from the tower",     # TWR VIS <v>
            "SFC": "visibility at the surface"}     # SFC VIS <v>

# Things a report can pin a direction on: "CB DSNT W", "TS OHD MOV E",
# "BCFG S-NW". Cloud types and weather alike -- what an observer can see
# from the station and say where it is.
_LOCATED = {"CB": "cumulonimbus", "TCU": "towering cumulus",
            "ACC": "altocumulus castellanus",
            "ACSL": "standing lenticular altocumulus",
            "SCSL": "standing lenticular stratocumulus",
            "CCSL": "standing lenticular cirrocumulus",
            "ROTOR": "rotor cloud", "TS": "thunderstorm",
            "VIRGA": "virga", "SH": "showers", "HZY": "haze",
            "CI": "cirrus", "CC": "cirrocumulus",
            "CS": "cirrostratus", "AC": "altocumulus", "AS": "altostratus",
            "NS": "nimbostratus", "SC": "stratocumulus", "ST": "stratus",
            "SF": "stratus fractus", "CF": "cumulus fractus",
            "CU": "cumulus"}
# Weather codes read the same way, spelled out by the shared vocabulary
# rather than listed twice.
_LOCATED_WX = ("FG", "BCFG", "MIFG", "BR", "HZ", "FU", "DU", "RA", "SN",
               "DZ", "SHRA", "SHSN", "TSRA", "VCSH", "VCTS", "GR", "PL",
               "FZRA", "FZDZ", "BLSN", "BLDU", "BLSA", "SS", "DS", "PO",
               "FC", "SQ", "VA")

# The NATO airfield colour state some military stations append: one word
# for the ceiling-and-visibility pair a pilot is cleared against.
_COLOUR = {
    "BLU": "ceiling 2500 ft or more, visibility 8 km or more",
    "WHT": "ceiling 1500 ft or more, visibility 5 km or more",
    "GRN": "ceiling 700 ft or more, visibility 3.7 km or more",
    "YLO": "ceiling 300 ft or more, visibility 1.6 km or more",
    "YLO1": "ceiling 500 ft or more, visibility 2.5 km or more",
    "YLO2": "ceiling 300 ft or more, visibility 1.6 km or more",
    "AMB": "ceiling 200 ft or more, visibility 800 m or more",
    "RED": "ceiling under 200 ft or visibility under 800 m (below amber)",
    "BLACK": "the airfield is closed for something other than the weather",
}
_DIR_RANGE = re.compile(r"^[NSEW]{1,2}-[NSEW]{1,2}$")


def _dir(tok):
    """A direction token as words, ranges included: 'NE-SE' spans a sector
    and reads as one."""
    if _DIR_RANGE.match(tok):
        a, b = tok.split("-")
        return "%s to %s" % (_DIRS.get(a, a.lower()), _DIRS.get(b, b.lower()))
    return _DIRS.get(tok, tok.lower())

_PLAIN = {
    "PRESRR": ("pressure", "rising rapidly"),
    "PRESFR": ("pressure", "falling rapidly"),
    "VIRGA": ("virga", "precipitation aloft that is not reaching the ground"),
    "NOSPECI": ("special reports", "none are being taken from this station"),
    "FROPA": ("frontal passage", "observed"),
    "ACFT": ("aircraft mishap", "the report is off a mishap observation"),
    "$": ("maintenance", "the station is flagging itself for service"),
    "BINOVC": ("sky", "breaks in the overcast"),
    "FIRST": ("observing schedule", "the first report since this station "
                                    "opened"),
    "LAST": ("observing schedule", "the last report before this station "
                                   "closes"),
}


def _f(c):
    """°C as °F, for a station whose plotted model is read in °F."""
    return c * 9.0 / 5.0 + 32.0


def _degc(sign, digits):
    """A signed tenths-of-a-degree group ('0', '244') as °C."""
    v = int(digits) / 10.0
    return -v if sign == "1" else v


def _temp(c):
    return "%.1f °C  (%.1f °F)" % (c, _f(c))


def _inches(digits, tenths=False):
    """A precipitation group in hundredths (or tenths) of an inch."""
    if "/" in digits:
        return "indeterminate — the gauge could not measure it"
    v = int(digits) / (10.0 if tenths else 100.0)
    if v == 0:
        return "a trace"
    return ("%.1f in" if tenths else "%.2f in") % v


def _hhmm(t):
    """A remark's time group: 4 digits is an hour and minute, 2 is minutes
    past the hour of the report itself."""
    return ("%s:%sZ" % (t[:2], t[2:])) if len(t) == 4 else ":%s" % t


def _wx_phrase(code):
    """A weather code as words: '-SHRA' -> 'light showery rain'."""
    src, out = code, ""
    if src[:1] in "+-":
        out, src = _INTENSITY[src[0]], src[1:]
    vicinity = src.startswith("VC")
    if vicinity:
        src = src[2:]
    # A descriptor only qualifies something that FOLLOWS it: bare TS is a
    # thunderstorm, not a thunderstorm with an unnamed thing in it.
    while src[:2] in _DESCRIPTOR and len(src) > 2:
        out, src = out + _DESCRIPTOR[src[:2]], src[2:]
    parts = []
    while src[:2] in _PHENOM:
        code, src = src[:2], src[2:]
        # Standing alone in front of a verb, the ones that carry an article
        # in prose ("a thunderstorm") need to lose it: "thunderstorm began".
        parts.append(_BARE[code] if not src and code in _BARE
                     else _PHENOM[code])
    if src or not parts:
        return None                      # not a weather code after all
    out += " and ".join(parts)
    return out + (" in the vicinity" if vicinity else "")


def _begend(tok):
    """'RAB05E30' -> 'rain began :05, ended :30', or None.

    One token can carry several: '-RAB12E45SNB20' is rain and then snow,
    each with its own clock, so the phrases are kept apart."""
    runs, cur = [], None
    for m in re.finditer(r"([+-]?[A-Z]{2,6}?)(?=[BE]\d)|([BE])(\d{2,4})",
                         tok):
        if m.group(1):
            wx = _wx_phrase(m.group(1))
            if wx is None:
                return None
            cur = [wx]
            runs.append(cur)
        elif m.group(2) and cur is not None:
            cur.append("%s %s" % ("began" if m.group(2) == "B" else "ended",
                                  _hhmm(m.group(3))))
    if not runs:
        return None
    return " · ".join(r[0] + " " + ", ".join(r[1:]) if len(r) > 1 else r[0]
                      for r in runs)


def _ltg_phrase(kinds):
    """The letters after LTG as words: 'ICCG' is in-cloud and
    cloud-to-ground."""
    out = [_LTG[kinds[i:i + 2]] for i in range(0, len(kinds), 2)
           if kinds[i:i + 2] in _LTG]
    return ", ".join(out) if out else "lightning"


def remarks_of(raw):
    """The RMK segment of one METAR, or "".

    The first report only: a column of them arrives as one blob and only the
    current one is being read here. Strictly after RMK, too — a report with
    no remarks has none, and guessing that a bare tail might be remarks
    would turn an altimeter setting into a nonsense row."""
    line = (str(raw or "").strip().splitlines() or [""])[0].strip()
    if line.startswith("RMK "):
        return line[4:].strip()
    _, sep, rest = line.partition(" RMK ")
    return rest.strip() if sep else ""


def decode(raw):
    """The remarks of a METAR as [(label, value), ...], in reading order.

    `raw` may be the whole report or an "RMK ..." segment. An empty list
    means the report carried no remarks — not that they were skipped.
    """
    toks = remarks_of(raw).split()
    if not toks:
        return []
    got, spare = {}, []
    i, n = 0, len(toks)
    while i < n:
        tok = toks[i]
        i += 1
        # First, because several of these words head a group of their own:
        # "VIS MISG" is the visibility sensor being down, not a visibility.
        if i < n and toks[i] in ("MISG", "EST") and tok in _MISG:
            got.setdefault("not supplied" if toks[i] == "MISG"
                           else "estimated", []).append(_MISG[tok])
            i += 1
            continue
        if tok in _SENSORS:
            got.setdefault("sensors", []).append(_SENSORS[tok])
            continue
        if tok in _AS_SENT and i + 1 < n and toks[i] == "VIS":
            label = _AS_SENT[tok]
            run = [toks[i + 1]]
            i += 2
            if i < n and re.match(r"^\d{1,2}/\d{1,2}$", toks[i]):
                run.append(toks[i])       # the '2 1/2' two-token form
                i += 1
            got[label] = " ".join(run) + " SM"
            continue
        if tok == "PK" and i < n and toks[i] == "WND" and i + 1 < n:
            m = re.match(r"^(\d{3})(\d{2,3})/(\d{2,4})$", toks[i + 1])
            if m:
                got["peak wind"] = "%s° at %s kt at %s" % (
                    m.group(1).lstrip("0") or "0", m.group(2).lstrip("0"),
                    _hhmm(m.group(3)))
                i += 2
                continue
        if tok == "WSHFT" and i < n and re.match(r"^\d{2,4}$", toks[i]):
            got["wind shift"] = "at " + _hhmm(toks[i])
            i += 1
            if i < n and toks[i] == "FROPA":
                got["wind shift"] += ", with a frontal passage"
                i += 1
            continue
        if tok == "CIG" and i < n:
            m = _RE["cigvar"].match(toks[i])
            if m:
                got["variable ceiling"] = "%d to %d ft" % (
                    int(m.group(1)) * 100, int(m.group(2)) * 100)
                i += 1
                continue
            if (re.match(r"^\d{3}$", toks[i]) and i + 1 < n
                    and re.match(r"^R(?:WY?)?\d+[LRC]?$", toks[i + 1])):
                got["ceiling elsewhere on the field"] = "%d ft at %s" % (
                    int(toks[i]) * 100, toks[i + 1])
                i += 2
                continue
        if tok == "VIS" and i < n:
            run = []
            while i < n and (toks[i] == "VRB" or re.match(
                    r"^M?\d{1,2}(/\d{1,2})?(V|-)?(\d{1,2}(/\d{1,2})?)?$",
                    toks[i])):
                run.append(toks[i])
                i += 1
            if run:
                got.setdefault("visibility (remark)", []).append(
                    " ".join(run))
                continue
        if tok == "SNINCR" and i < n:
            m = re.match(r"^(\d+)/(\d+)$", toks[i])
            if m:
                got["snow increasing rapidly"] = (
                    "up %s in in the past hour; %s in on the ground"
                    % (m.group(1), m.group(2)))
                i += 1
                continue
        if tok == "GR" and i < n:
            run = [toks[i]]
            i += 1
            if i < n and re.match(r"^\d/\d$", toks[i]):
                run.append(toks[i])
                i += 1
            got["hailstone size"] = " ".join(run) + " in across"
            continue
        if tok == "DENSITY" and i + 1 < n and toks[i] == "ALT":
            m = re.match(r"^(-?\d+)FT$", toks[i + 1])
            if m:
                got["density altitude"] = "%s ft" % m.group(1)
                i += 2
                continue
        m = re.match(r"^(FEW|SCT|BKN|OVC|VV)(\d{3})$", tok)
        if m:
            got.setdefault("obscuring layer", []).append("%s at %s" % (
                {"FEW": "a few-eighths layer", "SCT": "a scattered layer",
                 "BKN": "a broken layer", "OVC": "an overcast layer",
                 "VV": "an indefinite ceiling"}[m.group(1)],
                "the surface" if m.group(2) == "000"
                else "%d ft" % (int(m.group(2)) * 100)))
            continue
        if _LAYER_RE.match(tok):
            got.setdefault("cloud layers", []).extend(
                "%s %s/8" % (_LAYER[a], b)
                for a, b in _LAYER_ONE.findall(tok))
            continue
        if tok in _LAYER and i < n and toks[i] == "TR":
            got.setdefault("cloud layers", []).append(
                _LAYER[tok] + ", a trace")
            i += 1
            continue
        if tok in _FREQ and i < n and (toks[i] in _LOCATED
                                       or toks[i] in _LOCATED_WX):
            freq, tok = _FREQ[tok] + " ", toks[i]
            i += 1
        else:
            freq = ""
        m = re.match(r"^(BLACK)?(BLU|WHT|GRN|YLO[12]?|AMB|RED)(\+?)$", tok)
        if m:
            said = _COLOUR[m.group(2)] + (
                " (better than blue)" if m.group(3) else "")
            if m.group(1):
                said += "; " + _COLOUR["BLACK"]
            got.setdefault("colour state", []).append(
                "%s — %s" % (tok, said))
            continue
        if tok == "BLACK":
            got.setdefault("colour state", []).append(
                "BLACK — " + _COLOUR["BLACK"])
            continue
        if tok in _LOCATED or tok in _LOCATED_WX:
            j = i + 1 if (tok == "ROTOR" and i < n and toks[i] == "CLD") else i
            bank = j < n and toks[j] == "BANK"
            j += 1 if bank else 0
            run = []
            while j < n and (toks[j] in _DIRS or _DIR_RANGE.match(toks[j])):
                run.append(_dir(toks[j]))
                j += 1
            if run or freq or bank or tok in _LOCATED_WX or tok == "HZY":
                # A bare CB with nothing attached to it is not this remark;
                # let it fall through rather than inventing a location. A
                # frequency word IS an attachment: "isolated cirrus" says
                # something even with no bearing after it.
                name = _LOCATED.get(tok) or _wx_phrase(tok) or tok.lower()
                got.setdefault("in sight from the station", []).append(
                    (freq + name + (" bank" if bank else "")
                     + " " + " ".join(run)).strip())
                i = j
                continue
        if tok in _PLAIN:
            if tok == "ACFT" and i < n and toks[i] == "MSHP":
                i += 1
            key, val = _PLAIN[tok]
            got[key] = val
            continue
        if tok in _FREQ and i < n and toks[i].startswith("LTG"):
            m = _RE["ltg"].match(toks[i])
            i += 1
            run = []
            while i < n and toks[i] in _DIRS:
                run.append(_DIRS[toks[i]])
                i += 1
            got["lightning"] = "%s, %s%s" % (
                _FREQ[tok], _ltg_phrase(m.group(1) if m else ""),
                (", " + " ".join(run)) if run else "")
            continue
        m = _RE["ltg"].match(tok)
        if m and (m.group(1) == "" or all(
                m.group(1)[j:j + 2] in _LTG
                for j in range(0, len(m.group(1)), 2))):
            run = []
            while i < n and toks[i] in _DIRS:
                run.append(_DIRS[toks[i]])
                i += 1
            got["lightning"] = _ltg_phrase(m.group(1)) + (
                (", " + " ".join(run)) if run else "")
            continue

        # -- the coded numeric groups: the reason this module exists --------
        m = _RE["auto"].match(tok)
        if m:
            got["station type"] = ("automated, without a precipitation "
                                   "discriminator (AO1)" if m.group(1) == "1"
                                   else "automated, with a precipitation "
                                        "discriminator (AO2)")
            continue
        m = _RE["slp"].match(tok)
        if m:
            v = int(m.group(1))
            # 500 and up belongs to the 900s, below it to the 1000s: the
            # group carries only the last three digits of the reduction.
            got["sea level pressure"] = "%.1f mb" % (
                (900.0 + v / 10.0) if v >= 500 else (1000.0 + v / 10.0))
            continue
        m = _RE["temps"].match(tok)
        if m:
            got["temperature (to 0.1°)"] = _temp(_degc(m.group(1),
                                                       m.group(2)))
            if m.group(3):
                got["dewpoint (to 0.1°)"] = _temp(_degc(m.group(3),
                                                        m.group(4)))
            continue
        if tok == "5////":
            got["3 h tendency"] = "not available from this station"
            continue
        m = _RE["tend"].match(tok)
        if m:
            mb = int(m.group(2)) / 10.0
            got["3 h pressure change"] = "%s%.1f mb" % (
                "" if m.group(1) == "4" else
                ("+" if m.group(1) in "0123" else "-"), mb)
            got["3 h tendency"] = _TENDENCY[m.group(1)]
            continue
        m = _RE["tmax"].match(tok)
        if m:
            got["6 h maximum"] = _temp(_degc(m.group(1), m.group(2)))
            continue
        m = _RE["tmin"].match(tok)
        if m:
            got["6 h minimum"] = _temp(_degc(m.group(1), m.group(2)))
            continue
        m = _RE["t24"].match(tok)
        if m:
            got["24 h maximum"] = _temp(_degc(m.group(1), m.group(2)))
            got["24 h minimum"] = _temp(_degc(m.group(3), m.group(4)))
            continue
        m = _RE["p1h"].match(tok)
        if m:
            got["precipitation this hour"] = _inches(m.group(1))
            continue
        m = _RE["p6h"].match(tok)
        if m:
            # The same group carries three hours at 03/09/15/21Z and six at
            # the synoptic hours, and the report does not say which.
            got["precipitation, 3 or 6 h"] = _inches(m.group(1))
            continue
        m = _RE["p24h"].match(tok)
        if m:
            got["precipitation, 24 h"] = _inches(m.group(1))
            continue
        m = _RE["snodep"].match(tok)
        if m:
            got["snow on the ground"] = "%d in" % int(m.group(1))
            continue
        m = _RE["snow6"].match(tok)
        if m:
            got["snowfall, 6 h"] = _inches(m.group(1), tenths=True)
            continue
        m = _RE["snoweq"].match(tok)
        if m:
            got["water in the snow on the ground"] = _inches(m.group(1),
                                                             tenths=True)
            continue
        m = _RE["sun"].match(tok)
        if m:
            got["sunshine"] = "%d minutes in the past hour" % int(m.group(1))
            continue
        m = _RE["cloudtypes"].match(tok)
        if m:
            for lbl, tbl, d in (("low cloud", _CLOUD_L, m.group(1)),
                                ("middle cloud", _CLOUD_M, m.group(2)),
                                ("high cloud", _CLOUD_H, m.group(3))):
                if d.isdigit():
                    got[lbl] = tbl[int(d)]
            continue
        if _RE["begend"].match(tok):
            said = _begend(tok)
            if said:
                got.setdefault("timing", []).append(said)
                continue
        spare.append(tok)

    order = ["station type", "peak wind", "wind shift", "variable ceiling",
             "ceiling elsewhere on the field", "visibility (remark)",
             "visibility from the tower", "visibility at the surface",
             "timing", "lightning", "in sight from the station",
             "obscuring layer", "hailstone size",
             "cloud layers", "density altitude", "virga",
             "snow increasing rapidly", "pressure",
             "sea level pressure", "3 h pressure change", "3 h tendency",
             "temperature (to 0.1°)", "dewpoint (to 0.1°)",
             "6 h maximum", "6 h minimum", "24 h maximum", "24 h minimum",
             "precipitation this hour", "precipitation, 3 or 6 h",
             "precipitation, 24 h", "snow on the ground", "snowfall, 6 h",
             "water in the snow on the ground", "low cloud", "middle cloud",
             "high cloud", "sunshine", "frontal passage", "special reports",
             "aircraft mishap", "observing schedule", "sky",
             "colour state", "not supplied",
             "estimated", "sensors", "maintenance"]
    rows = []
    for key in order:
        v = got.get(key)
        if v is None:
            continue
        rows.append((key, "; ".join(v) if isinstance(v, list) else v))
    if spare:
        # Shown, never swallowed: a reader must be able to see that the
        # decoder ran out of vocabulary rather than that the remarks ended.
        rows.append(("not decoded", " ".join(spare)))
    return rows

#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
test_jtwc_stwa — reading JTWC's Significant Tropical Weather Advisory.

Every fixture here is a REAL bulletin (ABPW10 / ABIO10 PGTW, US Government
products), most with the satellite-description prose trimmed and the
structure, positions and rating sentences left exactly as JTWC typed them --
typos included, because the typos are half of what the reader has to
survive. Each one is here for a failure the chart's old reader actually had,
or a trap the archive run turned up (see fb_jtwc_stwa's docstring).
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
from datetime import datetime, timezone

import fb_jtwc_stwa as J


# 2024-10-23 03:30Z, reissued. 97W dropped with "NO LONGER" and "SUSPECT" on
# two lines; 98W's rating "IS UPGRADED TO MEDIUM".
REISSUE_2024 = """ABPW10 PGTW 230330
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE WESTERN AND SOUTH
PACIFIC OCEANS REISSUED/230330Z-230600ZOCT2024//
REF/A/MSG/JOINT TYPHOON WRNCEN PEARL HARBOR HI/230151ZOCT2024//
AMPN/REF A IS A TROPICAL CYCLONE WARNING.//
RMKS/
1. WESTERN NORTH PACIFIC AREA (180 TO MALAY PENINSULA):
   A. TROPICAL CYCLONE SUMMARY:
      (1) AT 23OCT24 0000Z, TROPICAL STORM 22W (TRAMI) WAS LOCATED
NEAR 15.7N 124.4E, APPROXIMATELY 208 NM EAST-NORTHEAST OF MANILA,
PHILIPPINES, AND HAD TRACKED NORTHWESTWARD AT 09 KNOTS OVER THE PAST
SIX HOURS. MAXIMUM SUSTAINED SURFACE WINDS WERE ESTIMATED AT 45 KNOTS
GUSTING TO 55 KNOTS. SEE REF A (WTPN31 PGTW 230300) FOR FURTHER
DETAILS.
      (2) NO OTHER TROPICAL CYCLONES.
   B. TROPICAL DISTURBANCE SUMMARY:
      (1) THE AREA OF CONVECTION (INVEST 97W) PREVIOUSLY LOCATED NEAR
16.0N 141.7E HAS BEEN DOWNGRADED TO INVEST ONLY AND IS NO LONGER
SUSPECT FOR THE DEVELOPMENT OF A SIGNIFICANT TROPICAL CYCLONE IN THE
NEXT 24 HOURS.
      (2) THE AREA OF CONVECTION (INVEST 98W) PREVIOUSLY LOCATED NEAR
9.2N 150.5E IS NOW LOCATED NEAR 8.1N 151.2E, APPROXIMATELY 129 NM
SOUTHEAST OF GUAM. ANIMATED MULTISPECTRAL SATELLITE IMAGERY DEPICTS A
BROAD AND PARTLY EXPOSED LOW-LEVEL CIRCULATION (LLC) WITH FLARING,
DISORGANIZED CONVECTION. MAXIMUM
SUSTAINED SURFACE WINDS ARE ESTIMATED AT 13 TO 18 KNOTS. MINIMUM SEA
LEVEL PRESSURE IS ESTIMATED TO BE NEAR 1007 MB. THE POTENTIAL FOR THE
DEVELOPMENT OF A SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS
IS UPGRADED TO MEDIUM.
      (3) NO OTHER SUSPECT AREAS.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
2. SOUTH PACIFIC AREA (WEST COAST OF SOUTH AMERICA TO 135 EAST):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
3. JUSTIFICATION FOR REISSUE: AREA IN PARA. 1.B.(1) IS NO LONGER
SUSPECTED FOR DEVELOPMENT, AND UPGRADED AREA IN PARA 1.B.(2) TO
MEDIUM.//
NNNN
"""

# 2021-02-28 06Z: a South Pacific invest, and a validity window that runs
# out of February and into March.
SOUTH_PACIFIC_2021 = """ABPW10 PGTW 280600
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE WESTERN AND
/SOUTH PACIFIC OCEANS 280600Z-010600ZMAR2021//
RMKS/
1. WESTERN NORTH PACIFIC AREA (180 TO MALAY PENINSULA):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
2. SOUTH PACIFIC AREA (WEST COAST OF SOUTH AMERICA TO 135 EAST):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY:
      (1) THE AREA OF CONVECTION (INVEST 99P) PREVIOUSLY LOCATED
NEAR 16.4S 148.9E IS NOW LOCATED NEAR 16.9S 148.5E, APPROXIMATELY
156 NM EAST OF CAIRNS, AUSTRALIA. MAXIMUM SUSTAINED SURFACE WINDS ARE
ESTIMATED AT 25 TO 30 KNOTS. MINIMUM SEA LEVEL PRESSURE IS ESTIMATED
TO BE NEAR 1000 MB. THE POTENTIAL FOR THE DEVELOPMENT OF A SIGNIFICANT
TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS IS UPGRADED TO MEDIUM.
      (2) NO OTHER SUSPECT AREAS.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
NNNN
"""

# 2025-09-16 10Z: a promoted invest whose cross-reference wraps onto the
# start of a line as "1.A.(1) FOR FURTHER DETAILS." -- and a live invest
# right after it.
LINE_START_XREF_2025 = """ABPW10 PGTW 161000
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE WESTERN AND SOUTH
PACIFIC OCEANS REISSUED/161000Z-170600ZSEP2025//
REF/A/MSG/JOINT TYPHOON WRNCEN PEARL HARBOR HI/160951ZSEP2025//
AMPN/REF A IS A TROPICAL CYCLONE WARNING.//
RMKS/
1. WESTERN NORTH PACIFIC AREA (180 TO MALAY PENINSULA):
   A. TROPICAL CYCLONE SUMMARY:
      (1) AT 16SEP25 0600Z, TROPICAL DEPRESSION 23W (TWENTYTHREE) WAS
LOCATED NEAR 15.5N 123.5E, APPROXIMATELY 155 NM EAST-NORTHEAST OF
MANILA, PHILIPPINES. SEE REF A (WTPN31 PGTW 160900) FOR FURTHER
DETAILS.
      (2) NO OTHER TROPICAL CYCLONES.
   B. TROPICAL DISTURBANCE SUMMARY:
      (1) THE AREA OF CONVECTION (INVEST 99W) PREVIOUSLY LOCATED NEAR
13.7N 125.2E IS NOW THE SUBJECT OF A TROPICAL CYCLONE WARNING. SEE PARA.
1.A.(1) FOR FURTHER DETAILS.
      (2) AN AREA OF CONVECTION (INVEST 90W) HAS PERSISTED NEAR 15.0N
137.5E, APPROXIMATELY 333 NM NORTH OF YAP. GLOBAL MODELS INDICATE
CIRCULATION DEVELOPMENT AND INCREASING WIND SPEEDS OVER THE NEXT 24-48
HOURS.  MAXIMUM SUSTAINED
SURFACE WINDS ARE ESTIMATED AT 13 TO 18 KNOTS. MINIMUM SEA LEVEL
PRESSURE IS ESTIMATED TO BE NEAR 1009 MB. THE POTENTIAL FOR THE
DEVELOPMENT OF A SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS
IS LOW.
      (3) NO OTHER SUSPECT AREAS.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
2. SOUTH PACIFIC AREA (WEST COAST OF SOUTH AMERICA TO 135 EAST):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.//
NNNN
"""

# 2020-10-08 19:30Z: a lone disturbance written straight after the part's
# colon, with no "(1)" in front of it.
UNNUMBERED_2020 = """ABPW10 PGTW 081930
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE WESTERN AND
/SOUTH PACIFIC OCEANS REISSUED/081930Z-090600ZOCT2020//
REF/A/MSG/JOINT TYPHOON WRNCEN PEARL HARBOR HI/081351ZOCT2020//
AMPN/REF A IS A TROPICAL CYCLONE WARNING.//
RMKS/
1. WESTERN NORTH PACIFIC AREA (180 TO MALAY PENINSULA):
   A. TROPICAL CYCLONE SUMMARY:
      (1) AT 08OCT20 1200Z, TYPHOON 16W (CHAN-HOM) WAS LOCATED NEAR
29.5N 133.3E, APPROXIMATELY 475 NM SOUTHWEST OF YOKOSUKA, JAPAN. SEE
REF A (WTPN31 PGTW 081500) FOR FURTHER DETAILS.
      (2) NO OTHER TROPICAL CYCLONES.
   B. TROPICAL DISTURBANCE SUMMARY: AN AREA OF CONVECTION (INVEST
92W) HAS PERSISTED NEAR 13.7N 119.1E, APPROXIMATELY 123 NM WEST-
SOUTHWEST OF MANILA, PHILIPPINES. MAXIMUM SUSTAINED SURFACE WINDS ARE
ESTIMATED AT 15 TO 20 KNOTS. MINIMUM SEA LEVEL PRESSURE IS ESTIMATED
TO BE NEAR 1010 MB. THE POTENTIAL FOR THE DEVELOPMENT OF A
SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS IS LOW.
      (2) NO OTHER SUSPECT AREAS.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
2. SOUTH PACIFIC AREA (WEST COAST OF SOUTH AMERICA TO 135 EAST):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
3. JUSTIFICATION FOR REISSUE: ADDED AREA IN PARA 1.B.(1) AS A LOW.//
NNNN
"""

# 2022-07-07 06Z: the template shipped "1. :" and "2. :" with no area
# names, and the subtropical paragraph carries the Fleet Weather Center
# boilerplate -- "SAN DIEGO HIGH WINDS AND SEAS" -- ahead of "REMAINS LOW".
BLANK_TITLES_2022 = """ABPW10 PGTW 070600
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE WESTERN AND SOUTH
PACIFIC OCEANS/070600Z-080600ZJUL2022//
RMKS/
1. :
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY:
      (1) THE AREA OF CONVECTION (REMNANTS 05W) PREVIOUSLY LOCATED
NEAR 33.8N 144.4E IS NOW LOCATED NEAR 33.9N 145.4E, APPROXIMATELY
297 NM EAST-SOUTHEAST OF TOKYO, JAPAN. THE SYSTEM IS CURRENTLY
CLASSIFIED AS A SUBTROPICAL STORM. GLOBAL
MODELS ARE IN GOOD AGREEMENT THAT REMNANTS OF 05W WILL REMAIN QUASI-
STATIONARY OVER THE NEXT 24 HOURS.  MAXIMUM SUSTAINED SURFACE WINDS ARE
ESTIMATED AT 30 TO 35
KNOTS. MINIMUM SEA LEVEL PRESSURE IS ESTIMATED TO BE NEAR 996 MB.
FOR HAZARDS AND WARNINGS, REFERENCE THE FLEET WEATHER CENTER SAN
DIEGO HIGH WINDS AND SEAS PRODUCT OR REFER TO LOCAL WMO DESIGNATED
FORECAST AUTHORITY. THE POTENTIAL FOR THE SYSTEM TO TRANSITION INTO
A SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS REMAINS LOW.
      (2) NO OTHER SUBTROPICAL SYSTEMS.
2. :
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
NNNN
"""

# 2025-07-12 03:30Z: 92W changes parts. The disturbance paragraph keeps the
# position and points at 1.C.(1); the subtropical paragraph opens straight
# into the satellite description and carries the rating.
MOVED_TO_C_2025 = """ABPW10 PGTW 120330
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE WESTERN AND SOUTH
PACIFIC OCEANS REISSUED/120330Z-120600ZJUL2025//
RMKS/
1. WESTERN NORTH PACIFIC AREA (180 TO MALAY PENINSULA)
  A. TROPICAL CYCLONE SUMMARY:
      (1) AT 12JUL25 0000Z, TROPICAL STORM 06W (SIX) WAS LOCATED NEAR
25.2N 140.5E, APPROXIMATELY 50 NM WEST-NORTHWEST OF IWO TO. SEE REF A
(WTPN31 PGTW 120300) FOR FURTHER DETAILS.
      (2) NO OTHER TROPICAL CYCLONES.
  B. TROPICAL DISTURBANCE SUMMARY:
      (1) THE AREA OF CONVECTION (INVEST 92W) PREVIOUSLY LOCATED NEAR
26.4N 126.7E IS NOW LOCATED NEAR 30.5N 123.6E, APPROXIMATELY 117 NM
WEST OF SHANGHAI, CHINA. INVEST 92W IS CURRENTLY CLASSIFIED AS A
SUBTROPICAL CYCLONE. SEE PARA. 1.C.(1) FOR CURRENT INFORMATION AND
THE POTENTIAL TO TRANSITION BACK INTO A TROPICAL CYCLONE.
      (2) NO OTHER SUSPECT AREAS.
  C. SUBTROPICAL SYSTEM SUMMARY:
      (1) ANIMATED MULTISPECTRAL SATELLITE IMAGERY (MSI) IMAGERY
DEPICTS A FULLY EXPOSED LOW LEVEL CIRCULATION CENTER (LLCC), WITH
PERSISTENT FLARING CONVECTION ALONG THE EASTERN AND SOUTHERN
PERIPHERY OF THE CIRCULATION. MAXIMUM SUSTAINED SURFACE WINDS ARE
ESTIMATED AT 22 TO 28
KNOTS. MINIMUM SEA LEVEL PRESSURE IS ESTIMATED TO BE NEAR 1000 MB.
THE POTENTIAL FOR THE DEVELOPMENT OF A SIGNIFICANT TROPICAL CYCLONE
WITHIN THE NEXT 24 HOURS IS UPGRADED TO MEDIUM.
2. SOUTH PACIFIC AREA (WEST COAST OF SOUTH AMERICA TO 135 EAST)
  A. TROPICAL CYCLONE SUMMARY: NONE.
  B. TROPICAL DISTURBANCE SUMMARY: NONE.
  C. SUBTROPICAL SYSTEM SUMMARY: NONE.
3. JUSTIFICATION FOR REISSUE: UPGRADED INVEST 92W TO MEDIUM AND ADDED
SUBTROPICAL CYCLONE INFORMATION TO PARA 1.C.(1).//
NNNN
"""

# 2024-12-22 03:30Z: one alert cancelled and one issued in the same
# bulletin, described on a NARR/ line rather than AMPN/.
ALERT_AND_CANCEL_2024 = """ABPW10 PGTW 220330
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE WESTERN AND SOUTH
PACIFIC OCEANS REISSUED/220330Z-220600ZDEC2024//
REF/A/MSG/JOINT TYPHOON WRNCEN PEARL HARBOR HI/220221ZDEC2024//
REF/B/MSG/JOINT TYPHOON WRNCEN PEARL HARBOR HI/220321ZDEC2024//
NARR/REF A IS A TROPICAL CYCLONE FORMATION ALERT CANCELLATION. REF B
IS A TROPICAL CYCLONE FORMATION ALERT.//
RMKS/
1. WESTERN NORTH PACIFIC AREA (180 TO MALAY PENINSULA):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY:
      (1) THE AREA OF CONVECTION (INVEST 98W) PREVIOUSLY LOCATED NEAR
5.6N 114.7E IS NOW LOCATED NEAR 6.8N 115.5E, APPROXIMATELY 120 NM
NORTH-NORTHEAST OF BRUNEI. UPPER LEVEL ANALYSIS REVEALS MODERATE TO
HIGH VERTICAL WIND SHEAR (20-30 KNOTS). MAXIMUM SUSTAINED SURFACE
WINDS ARE ESTIMATED AT 18 TO 23 KNOTS. MINIMUM SEA LEVEL PRESSURE IS
ESTIMATED TO BE NEAR 1004 MB. THE POTENTIAL FOR THE DEVELOPMENT OF A
SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS IS DOWNGRADED TO
LOW. SEE REF A (WTPN21 PGTW 220230) FOR FURTHER DETAILS.
      (2) AN AREA OF CONVECTION (INVEST 99W) HAS PERSISTED NEAR 9.8N
114.8E, APPROXIMATELY 464 NM SOUTHWEST OF MANILA. MAXIMUM SUSTAINED
SURFACE WINDS ARE ESTIMATED AT 18
TO 23 KNOTS. MINIMUM SEA LEVEL PRESSURE IS ESTIMATED TO BE NEAR 1005
MB. THE POTENTIAL FOR THE DEVELOPMENT OF A SIGNIFICANT TROPICAL
CYCLONE WITHIN THE NEXT 24 HOURS IS UPGRADED TO HIGH. SEE REF B
(WTPN21 PGTW 220330) FOR FURTHER DETAILS.
      (3) NO OTHER SUSPECT AREAS.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
2. SOUTH PACIFIC AREA (WEST COAST OF SOUTH AMERICA TO 135 EAST):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
3. JUSTIFICATION FOR REISSUE: DOWNGRADED AREA IN PARA. 1.B.(1) TO LOW.
ADDED HIGH AREA IN PARA. 1.B.(2).//
NNNN
"""

# 2022-04-29 06:30Z, the Indian Ocean bulletin: a South Indian Ocean invest
# JTWC has stopped watching, and the alert on it cancelled.
INDIAN_OCEAN_2022 = """ABIO10 PGTW 290630
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE INDIAN OCEAN
/REISSUED/290630Z-291800ZAPR2022//
REF/A/MSG/JOINT TYPHOON WRNCEN PEARL HARBOR HI/290621ZAPR2022//
AMPN/REF A IS A TROPICAL CYCLONE FORMATION ALERT CANCELLATION.//
RMKS/
1. NORTH INDIAN OCEAN AREA (MALAY PENINSULA WEST TO COAST OF AFRICA):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
2. SOUTH INDIAN OCEAN AREA (135E WEST TO COAST OF AFRICA):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY:
      (1) THE AREA OF CONVECTION (INVEST 98S) PREVIOUSLY LOCATED
NEAR 15.1S 111.0E IS NOW LOCATED NEAR 14.0S 111.9E, APPROXIMATELY
422 NM EAST-SOUTHEAST OF CHRISTMAS ISLAND. MAXIMUM SUSTAINED
SURFACE WINDS ARE ESTIMATED AT 23 TO 28 KNOTS. MINIMUM SEA LEVEL
PRESSURE IS ESTIMATED TO BE NEAR 1005 MB. IN VIEW OF THE UNFAVORABLE
FORECAST FOR THIS SYSTEM, IT IS NO LONGER CONSIDERED SUSPECT FOR THE
DEVELOPMENT OF A SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24
HOURS. SEE REF A (WTXS21 PGTW 290630) FOR FURTHER DETAILS.
      (2) NO OTHER SUSPECT AREAS.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
3. JUSTIFICATION FOR REISSUE: CANCELLED TROPICAL CYCLONE FORMATION
ALERT FOR INVEST 98S.//
NNNN
"""

# Today's (2026-09-16) live pair had nothing out at all.
QUIET_2026 = """ABIO10 PGTW 161800
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE INDIAN OCEAN/161800Z-
171800ZSEP2026//
RMKS/
1. NORTH INDIAN OCEAN AREA (MALAY PENINSULA WEST TO COAST OF AFRICA):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
2. SOUTH INDIAN OCEAN AREA (135E WEST TO COAST OF AFRICA):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.//
NNNN
"""


def _by_invest(text):
    return {it["invest"]: it for it in J.parse(text)["items"]}


def _98w(text):
    return _by_invest(text)["98W"]


def test_a_mistyped_hemisphere_is_read_back_into_the_area():
    """"14.9S 149.W" for a disturbance 261 nm off Cairns, "19.9N 137.7W"
    for one 364 nm from Iwo To: a West Pacific invest typed into the
    eastern hemisphere's mirror image is put back beside where it was, and
    the paragraph's own figures ride along so the card can say so."""
    it = _98w(REISSUE_2024.replace("NOW LOCATED NEAR 8.1N 151.2E",
                                   "NOW LOCATED NEAR 8.1N 151.2W"))
    assert (it["lat"], it["lon"], it["placed"]) == (8.1, 151.2, "corrected")
    assert it["typed"] == [8.1, -151.2]
    assert it["text"].count("8.1N 151.2W") == 1, "the words are not verbatim"


def test_a_position_in_another_ocean_falls_back_to_the_previous_one():
    """"19.8N 20.4E" for a Bay of Bengal invest is no slip of a letter:
    where JTWC last put it beats a ring over Africa."""
    it = _98w(REISSUE_2024.replace("NOW LOCATED NEAR 8.1N 151.2E",
                                   "NOW LOCATED NEAR 8.1N 51.2E"))
    assert (it["lat"], it["lon"], it["placed"]) == (9.2, 150.5, "previous")
    assert it["typed"] == [8.1, 51.2]


def test_a_position_in_another_ocean_with_nothing_to_fall_back_on_is_not_drawn():
    text = REISSUE_2024.replace(
        "PREVIOUSLY LOCATED NEAR\n9.2N 150.5E IS NOW LOCATED NEAR 8.1N 151.2E",
        "HAS PERSISTED NEAR\n8.1N 11.2E")
    assert "11.2E" in text
    got = J.parse(text)
    assert [a["invest"] for a in J.suspect_areas(got)] == []


def test_a_position_that_agrees_with_itself_is_believed_anywhere():
    """What JTWC files under an area is not always in it: 95P at 13.2S
    138.4E under the West Pacific, 91S at 9.0S 78.5E under the North Indian
    Ocean, a pair of positions a day apart east of the date line. None of
    those is a typo, and none may move."""
    for area, invest, cur, prev in (
            ("WESTERN NORTH PACIFIC", "95P", (-13.2, 138.4), None),
            ("NORTH INDIAN OCEAN", "91S", (-9.0, 78.5), None),
            ("SOUTH PACIFIC", "96S", (-14.9, -171.1), None),
            ("SOUTH INDIAN OCEAN", "94S", (-20.9, 160.7), (-20.6, 158.4)),
            ("WESTERN NORTH PACIFIC", "95W", (4.8, -167.9), (5.4, -168.1))):
        assert J._sane_position(J.home_areas(area, invest), cur, prev) == (
            cur, "current"), (area, invest)
    # inside the area, far from the previous position, is a relocation the
    # text alone cannot tell from a typo -- the reader leaves it be
    assert J._sane_position(("SOUTH PACIFIC",), (-14.9, -149.0),
                            (-14.8, 149.3)) == ((-14.9, -149.0), "current")


def test_an_upgraded_rating_is_not_a_promotion():
    """THE BUG. "IS UPGRADED TO MEDIUM" is how JTWC changes a rating, and
    the old reader took any "UPGRADED TO" for a system promoted to warning
    status and dropped it -- 246 rings in the archive sample, every one of
    them at the moment the invest became news."""
    it = _by_invest(REISSUE_2024)["98W"]
    assert it["status"] == "active"
    assert (it["potential"], it["trend"]) == ("MEDIUM", "upgraded")
    assert (it["lat"], it["lon"]) == (8.1, 151.2)
    assert it["prev"] == [9.2, 150.5]
    assert [a["invest"] for a in J.suspect_areas(J.parse(REISSUE_2024))] == [
        "98W"]


def test_a_dropped_invest_is_dropped_across_a_line_break():
    """ "NO LONGER\\nSUSPECT" is not "NO LONGER SUSPECT" to a substring test,
    which kept a ring on a disturbance JTWC had already stopped watching."""
    it = _by_invest(REISSUE_2024)["97W"]
    assert it["status"] == "dropped"
    assert it["lat"] is None


def test_the_warned_system_summary_is_not_a_suspect_area():
    """Part A's typhoons and storms are the warning feeds' business."""
    got = J.parse(REISSUE_2024)
    assert all(it["para"][2] in "BC" for it in got["items"]), got["items"]
    assert "22W" not in str([it["invest"] for it in got["items"]])


def test_the_bulletin_header_reads():
    got = J.parse(REISSUE_2024)
    assert got["bulletin"] == "ABPW10" and got["dtg"] == "230330"
    assert got["reissued"] and not got["corrected"]
    assert got["issued"] == datetime(2024, 10, 23, 3, 30, tzinfo=timezone.utc)
    assert got["refs"] == {"A": "TROPICAL CYCLONE WARNING"}


def test_a_window_across_a_month_boundary_dates_the_issue_right():
    """The month and year are written once, on the END of the window: a
    bulletin issued on 28 Feb and valid to 01 Mar was not issued on 28 Mar."""
    got = J.parse(SOUTH_PACIFIC_2021)
    assert got["issued"] == datetime(2021, 2, 28, 6, 0, tzinfo=timezone.utc)
    assert got["valid"][1] == datetime(2021, 3, 1, 6, 0, tzinfo=timezone.utc)


def _utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_every_shape_of_the_validity_window_reads():
    """Around every month end JTWC writes the month on BOTH ends of the
    window, and has dropped the start's Z and mistyped the end's month.
    Each of these read as no window at all, so a month-end card lost its
    'N h ago' and the issue stamp the globe keys it by."""
    for subj, start, end in (
            ("311800ZAUG2026-010600ZSEP2026",
             _utc(2026, 8, 31, 18, 0), _utc(2026, 9, 1, 6, 0)),
            ("310600ZAUG2023-010600ZSEP2023",
             _utc(2023, 8, 31, 6, 0), _utc(2023, 9, 1, 6, 0)),
            # no 31 April: the end is the same day as the start
            ("310400ZMAR2022-311800ZAPR2022",
             _utc(2022, 3, 31, 4, 0), _utc(2022, 3, 31, 18, 0)),
            ("130030-130600ZOCT2021",
             _utc(2021, 10, 13, 0, 30), _utc(2021, 10, 13, 6, 0)),
            ("292130Z-300600ZJUL2019",
             _utc(2019, 7, 29, 21, 30), _utc(2019, 7, 30, 6, 0)),
            ("311800Z-010600ZJAN2027",
             _utc(2026, 12, 31, 18, 0), _utc(2027, 1, 1, 6, 0))):
        assert J._valid_window(subj) == (start, end), subj


def test_a_month_end_bulletin_keeps_its_issue_time():
    text = (REISSUE_2024
            .replace("ABPW10 PGTW 230330", "ABPW10 PGTW 311800", 1)
            .replace("230330Z-230600ZOCT2024", "311800ZAUG2026-010600ZSEP2026"))
    got = J.parse(text)
    assert got["issued"] == _utc(2026, 8, 31, 18, 0)
    assert got["valid"] == (_utc(2026, 8, 31, 18, 0), _utc(2026, 9, 1, 6, 0))
    assert got["subject"] == ("SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE "
                              "WESTERN AND SOUTH PACIFIC OCEANS")


def test_the_south_pacific_is_its_own_area_in_the_sh_basin():
    it = _by_invest(SOUTH_PACIFIC_2021)["99P"]
    assert it["region"] == "South Pacific" and it["basin"] == "SH"
    assert it["para"] == "2.B.(1)"
    assert (it["lat"], it["lon"]) == (-16.9, 148.5)


def test_a_wrapped_cross_reference_does_not_swallow_the_next_invest():
    """"SEE PARA.\\n1.A.(1) FOR FURTHER DETAILS." puts "1." at the start of
    a line. Read as the start of area 1 it swallowed everything after it,
    and 90W -- the live invest -- was never read."""
    got = _by_invest(LINE_START_XREF_2025)
    assert got["99W"]["status"] == "warning"
    assert got["90W"]["status"] == "active"
    assert got["90W"]["potential"] == "LOW"
    assert (got["90W"]["lat"], got["90W"]["lon"]) == (15.0, 137.5)


def test_a_lone_unnumbered_disturbance_is_still_read():
    got = J.suspect_areas(J.parse(UNNUMBERED_2020))
    assert [(a["invest"], a["para"], a["potential"]) for a in got] == [
        ("92W", "1.B.(1)", "LOW")]


def test_a_blank_area_title_is_read_by_its_number():
    """The template has shipped "1. :" -- paragraph 1 of an ABPW10 is the
    West Pacific whatever it forgot to call itself."""
    got = J.suspect_areas(J.parse(BLANK_TITLES_2022))
    assert len(got) == 1
    it = got[0]
    assert it["region"] == "Western North Pacific"
    assert it["kind"] == "subtropical" and it["invest"] is None
    assert (it["lat"], it["lon"]) == (33.9, 145.4)


def test_the_boilerplates_high_winds_are_not_a_rating():
    """"...FLEET WEATHER CENTER SAN DIEGO HIGH WINDS AND SEAS PRODUCT" sits
    within eighty characters of an earlier "NEXT 24 HOURS", and the old
    reader rated this LOW system HIGH off it."""
    it = J.parse(BLANK_TITLES_2022)["items"][0]
    assert (it["potential"], it["trend"]) == ("LOW", "remains")


def test_the_position_follows_an_invest_into_another_part():
    """The disturbance paragraph has the position and points to 1.C.(1);
    the subtropical paragraph has the rating and no position. One ring, in
    the subtropical color, with both halves."""
    got = J.parse(MOVED_TO_C_2025)
    b1 = next(it for it in got["items"] if it["para"] == "1.B.(1)")
    c1 = next(it for it in got["items"] if it["para"] == "1.C.(1)")
    assert b1["status"] == "moved" and b1["moved_to"] == "1.C.(1)"
    assert c1["status"] == "active" and c1["placed"] == "from 1.B.(1)"
    assert (c1["lat"], c1["lon"], c1["invest"]) == (30.5, 123.6, "92W")
    assert c1["potential"] == "MEDIUM" and c1["kind"] == "subtropical"
    assert [a["para"] for a in J.suspect_areas(got)] == ["1.C.(1)"]


def test_an_alert_is_high_and_a_cancellation_is_not_an_alert():
    """Both go out under the WTPN21 heading. The bulletin's own words for
    each reference -- here on a NARR/ line, not AMPN/ -- say which is
    which, and a cancelled alert must not paint 98W red."""
    got = J.parse(ALERT_AND_CANCEL_2024)
    assert got["refs"]["A"].endswith("CANCELLATION")
    inv = {it["invest"]: it for it in got["items"]}
    assert inv["98W"]["potential"] == "LOW" and inv["98W"]["tcfa"] is None
    assert inv["99W"]["potential"] == "HIGH"
    assert inv["99W"]["tcfa"] == {"ref": "B", "wmo": "WTPN21 PGTW 220330"}


def test_the_indian_ocean_bulletin_and_its_cancelled_alert():
    got = J.parse(INDIAN_OCEAN_2022)
    assert got["bulletin"] == "ABIO10"
    it = got["items"][0]
    assert it["region"] == "South Indian Ocean" and it["basin"] == "SH"
    assert it["status"] == "dropped", (
        "\"NO LONGER CONSIDERED SUSPECT\" is still no longer suspect")
    assert it["tcfa"] is None
    assert J.suspect_areas(got) == []


def test_a_quiet_bulletin_is_a_bulletin_with_nothing_in_it():
    got = J.parse(QUIET_2026)
    assert got is not None and got["items"] == []
    assert got["issued"] == datetime(2026, 9, 16, 18, 0, tzinfo=timezone.utc)


def test_anything_else_is_not_a_bulletin():
    assert J.parse("") is None
    assert J.parse("<html>502 Bad Gateway</html>") is None


def test_the_paragraph_rides_verbatim():
    """The page shows what JTWC wrote, so the words must be the bulletin's
    own, line breaks and all -- only the list indentation comes off."""
    it = _by_invest(REISSUE_2024)["98W"]
    assert it["text"].startswith(
        "THE AREA OF CONVECTION (INVEST 98W) PREVIOUSLY LOCATED NEAR")
    assert it["text"].endswith("IS UPGRADED TO MEDIUM.")
    assert "\n" in it["text"] and "(3) NO OTHER" not in it["text"]


def test_the_heading_survives_its_typos():
    """"PGTW/201900" and a line break lost after the DTG have both gone
    out; a bulletin with a mistyped heading is still the bulletin."""
    for head in ("ABPW10 PGTW/230330", "ABPW10 PGTW 230330MSGID/GENADMIN"):
        text = REISSUE_2024.replace("ABPW10 PGTW 230330", head, 1)
        got = J.parse(text)
        assert got is not None and got["dtg"] == "230330", head
        assert [a["invest"] for a in J.suspect_areas(got)] == ["98W"], head


def test_the_west_pacific_chart_reads_through_this_module(monkeypatch):
    """tropical_outlook_wpac (and the shear chart that borrows its reader)
    keeps its own shape -- West Pacific, inside the chart, LOW when unrated
    -- but gets it from here, so the chart and the globe cannot disagree
    about which invests exist."""
    import asyncio
    import pytest
    W = pytest.importorskip("tropical_outlook_wpac")

    class _Resp:
        status = 200

        def __init__(self, text):
            self._t = text

        async def text(self):
            return self._t

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _Session:
        def __init__(self, text):
            self._t = text

        def get(self, *a, **k):
            return _Resp(self._t)

    got, stamp = asyncio.run(W.fetch_abpw_disturbances(
        _Session(ALERT_AND_CANCEL_2024)))
    assert stamp == "220330"
    assert got == [
        {"invest_id": "98W", "lat": 6.8, "lon": 115.5, "potential": "LOW",
         "subtropical": False},
        {"invest_id": "99W", "lat": 9.8, "lon": 114.8, "potential": "HIGH",
         "subtropical": False}]
    # the South Pacific is not this chart's
    got, _ = asyncio.run(W.fetch_abpw_disturbances(
        _Session(SOUTH_PACIFIC_2021)))
    assert got == []


# ---------------------------------------------------------------------------
# The Formation Alert
# ---------------------------------------------------------------------------
# 2020-10-27 11:30Z: the bulletin that upgraded 99W to HIGH and points at its
# alert, and (below) that alert -- JTWC's own graphic of this box is what the
# storm globe's box geometry was checked against.
STWA_99W_2020 = """ABPW10 PGTW 271130
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/SIGNIFICANT TROPICAL WEATHER ADVISORY FOR THE WESTERN AND
/SOUTH PACIFIC OCEANS REISSUED/271130Z-280600ZOCT2020//
REF/A/MSG/JOINT TYPHOON WRNCEN PEARL HARBOR HI/270752ZOCT2020//
REF/B/MSG/JOINT TYPHOON WRNCEN PEARL HARBOR HI/271051ZOCT2020//
NARR/REF A IS A TROPICAL CYCLONE WARNING. REF B IS A TROPICAL
/CYCLONE FORMATION ALERT.//
RMKS/
1. WESTERN NORTH PACIFIC AREA (180 TO MALAY PENINSULA):
   A. TROPICAL CYCLONE SUMMARY:
      (1) AT 27OCT20 0600Z, TYPHOON 21W (MOLAVE) WAS LOCATED NEAR 
13.5N 113.4E, APPROXIMATELY 332 NM EAST- SOUTHEAST OF DA NANG, 
VIETNAM. SEE REF A (WTPN32 PGTW 270900) FOR FURTHER DETAILS.
      (2) NO OTHER TROPICAL CYCLONES.
   B. TROPICAL DISTURBANCE SUMMARY:
      (1) THE AREA OF CONVECTION (INVEST 99W) PREVIOUSLY LOCATED 
NEAR 15.4N 141.8E IS NOW LOCATED NEAR 15.8N 141.4E, APPROXIMATELY 
234 NM NORTHWEST OF GUAM. MAXIMUM SUSTAINED SURFACE 
WINDS ARE ESTIMATED AT 15 TO 20 KNOTS. MINIMUM SEA LEVEL PRESSURE IS 
ESTIMATED TO BE NEAR 1007 MB. THE POTENTIAL FOR THE DEVELOPMENT OF A 
SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS IS UPGRADED TO 
HIGH. SEE REF B (WTPN21 PGTW 271100) FOR FURTHER DETAILS.
      (2) NO OTHER SUSPECT AREAS.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
2. SOUTH PACIFIC AREA (WEST COAST OF SOUTH AMERICA TO 135 EAST):
   A. TROPICAL CYCLONE SUMMARY: NONE.
   B. TROPICAL DISTURBANCE SUMMARY: NONE.
   C. SUBTROPICAL SYSTEM SUMMARY: NONE.
3. JUSTIFICATION FOR REISSUE: UPGRADED AREA IN PARA 1.B.(1) TO 
HIGH.//
NNNN
"""

TCFA_99W_2020 = """WTPN21 PGTW 271100
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/TROPICAL CYCLONE FORMATION ALERT (INVEST 99W)//
RMKS/
1. FORMATION OF A SIGNIFICANT TROPICAL CYCLONE IS POSSIBLE WITHIN
130 NM EITHER SIDE OF A LINE FROM 15.7N 141.7E TO 16.1N 137.8E
WITHIN THE NEXT 12 TO 24 HOURS. AVAILABLE DATA DOES NOT JUSTIFY
ISSUANCE OF NUMBERED TROPICAL CYCLONE WARNINGS AT THIS TIME.
WINDS IN THE AREA ARE ESTIMATED TO BE 15 TO 20 KNOTS. METSAT
IMAGERY AT 270600Z INDICATES THAT A CIRCULATION CENTER IS LOCATED
NEAR 15.8N 141.4E. THE SYSTEM IS MOVING NORTHWESTWARD AT 06
KNOTS.
2. REMARKS: THE AREA OF CONVECTION (INVEST 99W) PREVIOUSLY LOCATED
NEAR 15.4N 141.8E IS NOW LOCATED NEAR 15.8N 141.4E, APPROXIMATELY
234 NM NORTHWEST OF GUAM. THE POTENTIAL FOR THE DEVELOPMENT OF A
SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS IS HIGH.
3. THIS ALERT WILL BE REISSUED, UPGRADED TO WARNING OR CANCELLED BY 
281100Z.//
NNNN
"""

# 2021-02-28 13Z: the circle form, with the invest named only in the
# remarks.
TCFA_RADIUS_2021 = """WTPS21 PGTW 281300
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/TROPICAL CYCLONE FORMATION ALERT//
RMKS/
1. FORMATION OF A SIGNIFICANT TROPICAL CYCLONE IS POSSIBLE WITHIN
A 100 NM RADIUS OF 17.2S 147.9E WITHIN THE NEXT 12 TO 24 HOURS.
AVAILABLE DATA DOES NOT JUSTIFY ISSUANCE OF NUMBERED TROPICAL
CYCLONE WARNINGS AT THIS TIME. WINDS IN THE AREA ARE ESTIMATED TO
BE 28 TO 33 KNOTS. METSAT IMAGERY AT 280600Z INDICATES THAT A
CIRCULATION CENTER IS LOCATED NEAR 17.1S 148.2E. THE SYSTEM IS
QUASI-STATIONARY AT 02 KNOTS.
2. REMARKS: THE AREA OF CONVECTION (INVEST 99P) PREVIOUSLY LOCATED 
NEAR 16.9S 148.5E IS NOW LOCATED NEAR 17.1S 148.2E, APPROXIMATELY 
140 NM EAST OF CAIRNS, AUSTRALIA. THE POTENTIAL FOR THE 
DEVELOPMENT OF A SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 
HOURS IS UPGRADED TO HIGH.
3. THIS ALERT WILL BE REISSUED, UPGRADED TO WARNING OR CANCELLED BY 
011300Z.//
"""

# 2021-10-31 09:30Z: a cancellation -- no box.
TCFA_CANCEL_2021 = """WTXS21 PGTW 310930
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/TROPICAL CYCLONE FORMATION ALERT (INVEST 93S) CANCELLATION//
REF/A/JOINT TYPHOON WRNCEN PEARL HARBOR HI/302051Z OCT 21//
AMPN/REF IS TROPICAL CYCLONE FORMATION ALERT (WTXS21 PGTW 312100)//
RMKS/
1.REMARKS: 
THE AREA OF CONVECTION (INVEST 93S) PREVIOUSLY LOCATED NEAR 12.1S 
82.6E IS NOW LOCATED NEAR 13.1S 80.2E, APPROXIMATELY 576 NM 
SOUTHEAST OF DIEGO GARCIA. THE POTENTIAL FOR THE DEVELOPMENT OF A 
SIGNIFICANT TROPICAL CYCLONE WITHIN THE NEXT 24 HOURS IS DOWNGRADED 
TO LOW. THIS CANCELS REF A.
//
NNNN
"""

# The same statement as typed on two other days: "065 NM ON EITHER SIDE"
# (2024-09-18) and "100 NM OF EITHER SIDE ... LOCATEDNEAR" (2025-08-17).
TCFA_ON_EITHER_SIDE_2024 = """WTPN22 PGTW 180200
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/TROPICAL CYCLONE FORMATION ALERT (INVEST 98W) REISSUED//
REF/A/JOINT TYPHOON WRNCEN PEARL HARBOR HI/171251ZSEP24//
AMPN/REF A IS TROPICAL CYCLONE FORMATION ALERT.//
RMKS/
1. FORMATION OF A SIGNIFICANT TROPICAL CYCLONE IS POSSIBLE WITHIN
065 NM ON EITHER SIDE OF A LINE FROM 15.9N 110.7E TO 15.8N 107.4E
WITHIN THE NEXT 12 TO 24 HOURS. AVAILABLE DATA DOES NOT JUSTIFY
ISSUANCE OF NUMBERED TROPICAL CYCLONE WARNINGS AT THIS TIME.
WINDS IN THE AREA ARE ESTIMATED TO BE 18 TO 23 KNOTS. METSAT
IMAGERY AT 180130Z INDICATES THAT A CIRCULATION CENTER IS LOCATED
NEAR 15.9N 110.4E. THE SYSTEM IS MOVING WESTWARD AT 04 KNOTS.
3. THIS ALERT WILL BE REISSUED, UPGRADED TO WARNING OR CANCELLED BY
190200Z.//
NNNN
"""

TCFA_OF_EITHER_SIDE_2025 = """WTPN21 PGTW 171430
MSGID/GENADMIN/JOINT TYPHOON WRNCEN PEARL HARBOR HI//
SUBJ/TROPICAL CYCLONE FORMATION ALERT (INVEST 92W)//
RMKS/ 
1. FORMATION OF A SIGNIFICANT TROPICAL CYCLONE IS POSSIBLE WITHIN 100 NM 
OF EITHER SIDE OF A LINE FROM 21.5N 127.1E TO 25.3N 127.3E WITHIN THE 
NEXT 12 TO 24 HOURS. AVAILABLE DATA DOES NOT JUSTIFYISSUANCE OF NUMBERED 
TROPICAL CYCLONE WARNINGS AT THIS TIME.WINDS IN THE AREA ARE ESTIMATED 
TO BE 18 TO 23 KNOTS. METSATIMAGERY AT 081712Z INDICATES THAT A 
CIRCULATION CENTER IS LOCATEDNEAR 21.6N 127.1E. THE SYSTEM IS MOVING 
NORTH-NORTHEASTWARD AT 03 KNOTS.
3. THIS ALERT WILL BE REISSUED, UPGRADED TO WARNING OR CANCELLED BY 
181430Z.
//
NNNN
"""

_OCT27_2020 = datetime(2020, 10, 27, 11, 30, tzinfo=timezone.utc)


def test_an_alert_reads_as_the_box_it_describes():
    a = J.parse_tcfa(TCFA_99W_2020, ref=_OCT27_2020)
    assert a["header"] == "WTPN21 PGTW 271100" and a["invest"] == "99W"
    assert (a["shape"], a["width_nm"]) == ("line", 130)
    assert a["line"] == ((15.7, 141.7), (16.1, 137.8))
    assert a["center"] == (15.8, 141.4)
    assert a["motion"] == "MOVING NORTHWESTWARD AT 06 KNOTS"
    assert a["winds"] == "15 TO 20 KNOTS"
    assert a["window"] == "12 TO 24 HOURS"
    assert not (a["cancelled"] or a["reissued"] or a["corrected"])
    assert a["summary"].startswith(
        "FORMATION OF A SIGNIFICANT TROPICAL CYCLONE IS POSSIBLE WITHIN\n")
    assert a["expiry"].startswith("THIS ALERT WILL BE REISSUED")


def test_the_alerts_stamps_are_dated_off_the_reference():
    """An alert writes DDHHMM and nothing more. The issue is the one nearest
    the reference; the "canceled by" is the one nearest a day after it --
    across a month end too."""
    a = J.parse_tcfa(TCFA_99W_2020, ref=_OCT27_2020)
    assert a["issued"] == datetime(2020, 10, 27, 11, 0, tzinfo=timezone.utc)
    assert a["expires"] == datetime(2020, 10, 28, 11, 0, tzinfo=timezone.utc)
    b = J.parse_tcfa(TCFA_RADIUS_2021,
                     ref=datetime(2021, 2, 28, 14, tzinfo=timezone.utc))
    assert b["expires"] == datetime(2021, 3, 1, 13, 0, tzinfo=timezone.utc)


def test_the_circle_form_is_read_and_its_invest_found_in_the_remarks():
    a = J.parse_tcfa(TCFA_RADIUS_2021,
                     ref=datetime(2021, 2, 28, 14, tzinfo=timezone.utc))
    assert (a["shape"], a["width_nm"], a["point"]) == (
        "radius", 100, (-17.2, 147.9))
    assert a["invest"] == "99P" and a["line"] is None
    assert a["motion"] == "QUASI-STATIONARY AT 02 KNOTS"


def test_a_cancellation_has_no_box():
    a = J.parse_tcfa(TCFA_CANCEL_2021,
                     ref=datetime(2021, 10, 31, 10, tzinfo=timezone.utc))
    assert a["cancelled"] and a["shape"] is None and a["invest"] == "93S"


def test_the_alert_statement_survives_how_it_was_typed():
    """"065 NM ON EITHER SIDE", "100 NM OF EITHER SIDE" and "LOCATEDNEAR"
    all went out; each is still a box with its center."""
    a = J.parse_tcfa(TCFA_ON_EITHER_SIDE_2024,
                     ref=datetime(2024, 9, 18, 3, tzinfo=timezone.utc))
    assert (a["shape"], a["width_nm"], a["reissued"]) == ("line", 65, True)
    b = J.parse_tcfa(TCFA_OF_EITHER_SIDE_2025,
                     ref=datetime(2025, 8, 17, 15, tzinfo=timezone.utc))
    assert (b["shape"], b["width_nm"]) == ("line", 100)
    assert b["line"] == ((21.5, 127.1), (25.3, 127.3))
    assert b["center"] == (21.6, 127.1)


def test_a_line_run_into_its_next_word_is_still_a_box():
    """"...TO 9.2N 125.6EWITHIN THE NEXT 12 TO 24 HOURS" (2021-10-02, 92W):
    the second point is still a point."""
    a = J.parse_tcfa(TCFA_99W_2020.replace("16.1N 137.8E\nWITHIN",
                                           "16.1N 137.8EWITHIN\n"),
                     ref=_OCT27_2020)
    assert a["shape"] == "line"
    assert a["line"] == ((15.7, 141.7), (16.1, 137.8))


def test_every_invest_the_alert_names_is_kept():
    """"(INVEST 93W)" on the SUBJ line over remarks about 93S (2022-01-21):
    the SUBJ is typed by hand like everything else."""
    a = J.parse_tcfa(TCFA_99W_2020.replace("ALERT (INVEST 99W)",
                                           "ALERT (INVEST 98W)"),
                     ref=_OCT27_2020)
    assert a["invest"] == "98W" and a["invests"] == ["98W", "99W"]


def test_a_bulletin_is_not_an_alert():
    assert J.parse_tcfa(REISSUE_2024) is None
    assert J.parse_tcfa("") is None


def test_the_alerts_address_follows_jtwcs_file_names():
    """West Pacific and Indian Ocean files by calendar year, the Southern
    Hemisphere by the season JTWC starts on 1 July -- both as the archive's
    own file names have it."""
    oct21 = datetime(2021, 10, 31, tzinfo=timezone.utc)
    mar21 = datetime(2021, 3, 1, tzinfo=timezone.utc)
    base = "https://www.metoc.navy.mil/jtwc/products/"
    assert J.tcfa_url("99W", _OCT27_2020) == base + "wp9920web.txt"
    assert J.tcfa_url("93S", oct21) == base + "sh9322web.txt"
    assert J.tcfa_url("99P", mar21) == base + "sh9921web.txt"
    assert J.tcfa_url("92B", oct21) == base + "io9221web.txt"
    assert J.tcfa_url("91A", oct21) == base + "io9121web.txt"
    # NHC's basins are not JTWC's to alert on here
    assert J.tcfa_url("95E", oct21) is None
    assert J.tcfa_url("", oct21) is None

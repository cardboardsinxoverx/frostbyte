"""GRLevelX placefiles (fb_placefile): parse, fetch, place.

The samples follow the Place File Specification (grlevelx.com/manuals/gis/
files_places.htm) and the two public feeds seeded in the manager: Spotter
Network's Object/Icon/Text rows and IEM's TimeRange warning tracks.

No network: fetch runs against a stand-in session.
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

import numpy as np
import pytest

import fb_placefile as P

SAMPLE = r'''
; A comment line
Title: Test Feed ; trailing comment
Refresh: 2
Threshold: 999
Color: 255 0 0
Font: 1, 11, 1, "Courier New"
IconFile: 1, 30, 30, 15, 15, "https://example.com/icons/sheet.png"
IconFile: 2, 21, 35, 10, 17, "arrows.png"

Icon: 34.93, -86.08, 045, 1, 3, "KHTX; the radar\nsecond line"
Text: 35.0, -86.0, 1, "Huntsville, AL", "hover, with comma"
Place: 34.5, -86.5, KHSV airport

Color: 0 255 0 128
Line: 3, 0, "A track"
34.0, -87.0
34.5, -86.5
35.0, -86.0
End:

Polygon:
34.0, -87.0, 255, 255, 0, 100
34.0, -86.0
35.0, -86.0
34.0, -87.0
34.2, -86.8
34.2, -86.6
34.4, -86.6
34.2, -86.8
End:

Triangles:
34.0, -87.0, 255, 0, 0
34.0, -86.0, 0, 0, 255
35.0, -86.0, 255, 0, 0
34.1, -86.9
End:

Image: "radar.png"
34.0, -87.0, 0, 0
End:

Threshold: 50
Object: 35.2066879,-97.4455261
Icon: 0,0,000,1,10,"Reagan\n2026-09-24 16:53:25 UTC\nSTATIONARY"
Text: 15, 10, 1, "Reagan"
Line: 2, 0
0, 0
20, -20
End:
End:
Threshold: 999
TimeRange: 2026-09-24T18:51:00Z 2026-09-24T19:00:00Z
Line: 2,0,"NWS Warning Track (AMA-SV-321)\n228/20"
34.9000,-100.3100
34.9334,-100.2648
End:
Bogus: 1, 2, 3
Icon: not, a, number, 1, 1
'''


@pytest.fixture(scope="module")
def pf():
    return P.parse(SAMPLE)


def _kinds(pf):
    return [it["kind"] for it in pf["items"]]


def test_header(pf):
    assert pf["title"] == "Test Feed"
    assert pf["refresh_s"] == 120.0
    assert pf["fonts"][1] == {"px": 11.0, "flags": 1, "face": "Courier New"}
    assert pf["icon_files"][1] == {"w": 30, "h": 30, "hx": 15.0, "hy": 15.0,
                                   "file": "https://example.com/icons/sheet.png"}
    assert pf["icon_files"][2]["file"] == "arrows.png"


def test_refresh_seconds_wins_when_last_and_is_floored():
    assert P.parse("Refresh: 5\nRefreshSeconds: 45")["refresh_s"] == 45.0
    assert P.refresh_s(P.parse("RefreshSeconds: 1")) == P.MIN_REFRESH_S
    assert P.refresh_s(P.parse("Title: x")) == P.DEFAULT_REFRESH_S


def test_items_in_file_order(pf):
    assert _kinds(pf) == ["icon", "text", "place", "line", "polygon",
                          "triangles", "icon", "text", "line", "line"]
    # The Image block, the unknown directive and the bad Icon: passed over.
    assert pf["skipped"] == 1


def test_icon_fields_and_quoted_semicolon(pf):
    icon = pf["items"][0]
    assert icon["pts"] == [(34.93, -86.08)] and icon["at"] is None
    assert (icon["angle"], icon["file"], icon["index"]) == (45.0, 1, 3)
    assert icon["hover"] == "KHTX; the radar\nsecond line"
    assert icon["color"] == (255, 0, 0, 255)


def test_text_and_place(pf):
    text, place = pf["items"][1], pf["items"][2]
    assert text["text"] == "Huntsville, AL"
    assert text["hover"] == "hover, with comma"
    assert text["font"] == 1
    assert place["text"] == "KHSV airport"


def test_line_takes_color_with_alpha_and_width(pf):
    line = pf["items"][3]
    assert line["color"] == (0, 255, 0, 128)
    assert line["width"] == 3.0 and line["hover"] == "A track"
    assert line["pts"] == [(34.0, -87.0), (34.5, -86.5), (35.0, -86.0)]


def test_polygon_contours_and_first_vertex_color(pf):
    poly = pf["items"][4]
    assert poly["contours"] == [4, 4]           # outer ring, then a hole
    assert poly["color"] == (255, 255, 0, 100)
    assert len(poly["pts"]) == 8


def test_triangles_group_by_three_and_average_color(pf):
    tri = pf["items"][5]
    assert len(tri["pts"]) == 3                  # the stray 4th vertex dropped
    assert tri["colors"] == [(170, 0, 85, 255)]


def test_object_members_are_pixel_offsets(pf):
    icon, text, line = pf["items"][6:9]
    for it in (icon, text, line):
        assert it["at"] == (35.2066879, -97.4455261)
        assert it["thr"] == 50.0
    assert icon["pts"] == [(0.0, 0.0)]
    assert text["pts"] == [(15.0, 10.0)] and text["text"] == "Reagan"
    assert line["pts"] == [(0.0, 0.0), (20.0, -20.0)]
    assert icon["hover"].splitlines()[-1] == "STATIONARY"


def test_timerange(pf):
    track = pf["items"][9]
    t0, t1 = track["t"]
    assert t0 == dt.datetime(2026, 9, 24, 18, 51, tzinfo=dt.timezone.utc)
    assert t1 == dt.datetime(2026, 9, 24, 19, 0, tzinfo=dt.timezone.utc)
    assert track["thr"] == 999.0
    assert pf["items"][0]["t"] is None


def test_nested_object_offsets_add():
    got = P.parse("Object: 35, -97\nObject: 10, 5\n"
                  "Text: 1, 2, 1, \"x\"\nEnd:\nEnd:\n")
    t = got["items"][0]
    assert t["at"] == (35.0, -97.0) and t["pts"] == [(11.0, 7.0)]


def test_empty_and_garbage_do_not_raise():
    assert P.parse("")["items"] == []
    assert P.parse(None)["items"] == []
    junk = P.parse("Line: 2\n34, -86\n")        # cut off mid-block, 1 point
    assert junk["items"] == []
    ok = P.parse("Line: 2\n34, -86\n35, -86\n")  # cut off, but a real line
    assert _kinds(ok) == ["line"]


# ---- Threshold and placement ---------------------------------------------
def _geo(lat, lon, W=800, H=600, m_per_px=1000.0):
    """An aeqd frame centered on the radar, 1 km a pixel, north up."""
    return {"proj4": f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 "
                     "+units=m +no_defs",
            "a": [W / 2.0, 1.0 / m_per_px, H / 2.0, -1.0 / m_per_px],
            "site": [lat, lon],
            "ll": [lon - 6, lon + 6, lat - 5, lat + 5]}


def test_threshold_is_distance_from_the_radar():
    text = ("Threshold: 60\nPlace: 35.0, -86.0, near\n"
            "Place: 37.0, -86.0, far\n"
            "Threshold: 999\nPlace: 37.0, -86.0, far but allowed\n")
    pf = P.parse(text)
    got = P.visible_items(pf, (35.0, -86.0))
    assert [it["text"] for it in got] == ["near", "far but allowed"]
    assert P.distance_nm(35.0, -86.0, 36.0, -86.0) == pytest.approx(60.0,
                                                                    abs=0.3)


def test_object_threshold_uses_its_anchor(pf):
    near = P.visible_items(pf, (35.2, -97.4))
    far = P.visible_items(pf, (34.93, -86.08))
    assert any(it["at"] is not None for it in near)
    assert not any(it["at"] is not None for it in far)


def test_timerange_follows_the_frame():
    pf = P.parse("TimeRange: 2026-09-24T18:51:00Z 2026-09-24T19:00:00Z\n"
                 "Place: 35, -86, track\n")
    inside = dt.datetime(2026, 9, 24, 18, 55, tzinfo=dt.timezone.utc)
    after = dt.datetime(2026, 9, 24, 19, 5, tzinfo=dt.timezone.utc)
    assert len(P.visible_items(pf, (35, -86), when=inside)) == 1
    assert P.visible_items(pf, (35, -86), when=after) == []
    assert len(P.visible_items(pf, (35, -86), when=None)) == 1


def test_place_puts_the_radar_at_the_center_and_north_up():
    pf = P.parse("Place: 35.0, -86.0, site\nPlace: 35.9, -86.0, north\n"
                 "Object: 35.0, -86.0\nIcon: 10, 20, 0, 1, 1\nEnd:\n")
    prims = P.place(pf, _geo(35.0, -86.0))
    site, north, icon = prims
    assert site["xy"][0] == pytest.approx([400.0, 300.0], abs=1e-6)
    assert north["xy"][0][0] == pytest.approx(400.0, abs=0.5)
    # 0.9 deg of latitude ~ 100 km: 100 px above the radar.
    assert north["xy"][0][1] == pytest.approx(300.0 - 99.9, abs=1.0)
    # Object members sit on the anchor; the offset is +y up -> screen down.
    assert icon["xy"][0] == pytest.approx([400.0, 300.0], abs=1e-6)
    assert icon["off"][0].tolist() == [10.0, -20.0]
    assert np.all(site["off"] == 0)


def test_place_drops_what_is_off_the_frame():
    pf = P.parse("Place: 47.0, -122.0, seattle\nPlace: 35.1, -86.1, here\n")
    prims = P.place(pf, _geo(35.0, -86.0))
    assert [p["text"] for p in prims] == ["here"]
    assert P.place(pf, None) == []


# ---- fetch -----------------------------------------------------------------
def test_request_url_adds_grs_site_and_version():
    u = P.request_url("https://mesonet.agron.iastate.edu/request/grx/"
                      "time_mot_loc.txt?all", 34.9306, -86.0833)
    assert u.endswith("time_mot_loc.txt?all&lat=34.931&lon=-86.083"
                      "&version=" + P.SPEC_VERSION)
    assert P.request_url("https://x.org/a.txt?lat=1&lon=2", 5, 6) == \
        "https://x.org/a.txt?lat=1&lon=2&version=" + P.SPEC_VERSION


def test_site_placeholders():
    u = P.request_url("https://mesonet.agron.iastate.edu/request/grx/"
                      "l3attr.txt?nexrad={site}", 34.9306, -86.0833)
    assert "l3attr.txt?nexrad=HTX&lat=34.931&lon=-86.083" in u
    assert "k=KHTX&" in P.request_url("https://x.org/p?k={radar}",
                                      34.9306, -86.0833)
    # Nowhere near a radar: the placeholder is left empty, not raw.
    assert "{site}" not in P.request_url("https://x.org/p?n={site}", 0, 0)


class _Raw:
    def __init__(self, body):
        self.body = body

    def read(self, n=-1, decode_content=True):
        return self.body[:n] if n and n > 0 else self.body


class _Resp:
    def __init__(self, status, body=b"", headers=None):
        self.status_code = status
        self.raw = _Raw(body)
        self.headers = headers or {}
        self.encoding = "utf-8"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _Session:
    def __init__(self, *resps):
        self.resps = list(resps)
        self.calls = []

    def get(self, url, headers=None, timeout=None, stream=False):
        self.calls.append((url, dict(headers or {})))
        r = self.resps.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_fetch_caches_then_revalidates_then_survives_a_dead_server(tmp_path):
    body = b"Title: T\nPlace: 35, -86, x\n"
    s = _Session(_Resp(200, body, {"ETag": '"v1"'}))
    text, info = P.fetch("https://example.com/p.txt", 35, -86,
                         cache_dir=str(tmp_path), session=s)
    assert text == body.decode() and not info["stale"]
    s = _Session(_Resp(304))
    text, info = P.fetch("https://example.com/p.txt", 35, -86,
                         cache_dir=str(tmp_path), session=s)
    assert info["not_modified"] and text == body.decode()
    assert s.calls[0][1].get("If-None-Match") == '"v1"'
    s = _Session(ConnectionError("down"))
    text, info = P.fetch("https://example.com/p.txt", 35, -86,
                         cache_dir=str(tmp_path), session=s)
    assert info["stale"] and text == body.decode() and info["error"]
    s = _Session(ConnectionError("down"))
    text, info = P.fetch("https://example.com/other.txt", 35, -86,
                         cache_dir=str(tmp_path), session=s)
    assert text is None and info["error"] and not info["stale"]


def test_fetch_local_file(tmp_path):
    f = tmp_path / "mine.txt"
    f.write_text("Title: Mine\n")
    text, info = P.fetch(str(f))
    assert P.parse(text)["title"] == "Mine" and info["error"] is None


def test_icon_sheet_resolves_relative_and_keeps_its_copy(tmp_path):
    s = _Session(_Resp(200, b"\x89PNG fake"))
    got = P.icon_sheet("arrows.png", "https://example.com/feeds/gr.txt?x=1",
                       cache_dir=str(tmp_path), session=s)
    assert s.calls[0][0] == "https://example.com/feeds/arrows.png"
    assert got and open(got, "rb").read() == b"\x89PNG fake"
    s2 = _Session()                                  # fresh: no second read
    assert P.icon_sheet("arrows.png", "https://example.com/feeds/gr.txt",
                        cache_dir=str(tmp_path), session=s2) == got
    assert s2.calls == []


# ---- the manager's list -----------------------------------------------------
def test_entries_are_cleaned_and_deduped():
    raw = [{"url": "https://a/x.txt", "on": False}, "https://a/x.txt",
           {"url": " "}, 5, "https://b/y.txt"]
    got = P.clean_entries(raw)
    assert got == [{"url": "https://a/x.txt", "title": "", "on": False},
                   {"url": "https://b/y.txt", "title": "", "on": True}]
    assert P.clean_entries(None) == []
    more = P.add_entry(got, "https://c/z.txt", "Zed")
    assert more[-1] == {"url": "https://c/z.txt", "title": "Zed", "on": True}
    assert P.add_entry(more, "https://c/z.txt") == more


def test_valid_url():
    assert P.valid_url("https://www.spotternetwork.org/feeds/gr.txt") == ""
    assert P.valid_url("ftp://x/y")
    assert P.valid_url("")
    assert P.valid_url("/no/such/placefile.txt") == "No such file."


def test_suggestions_are_http_and_parseable_urls():
    assert {s["url"] for s in P.SUGGESTED} >= {
        "https://www.spotternetwork.org/feeds/gr.txt"}
    for s in P.SUGGESTED:
        assert P.valid_url(s["url"]) == "" and s["title"]

#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""FrostByte — the sky, running.

The astro poster is a photograph: one instant, rendered at 30x54 inches and
150 dpi, and the better part of thirty seconds goes into the PNG encode and the
rasterization rather than into the astronomy. This is the same sky as a clock.
One panel, at screen size, redrawn on a timer — the Sun and Moon climbing their
diurnal tracks, the twilight bands opening and closing behind them, the stars
turning with the sidereal day, the planets sliding along the ecliptic.

WHY A SEPARATE RENDERER. The poster's dome is drawn by a closure inside
`generate_astro_plot` that reads two dozen locals off a two-thousand-line
function — the eclipse callouts, the poster-sized legends, the Horizons query
for Apophis. None of that survives being asked for a different time. What DOES
travel is astro's module-level vocabulary, which is already time-agnostic:
`make_polar_sky_panel` draws the dome, `generate_path_segments` the tracks,
`make_sun_image` / `make_moon_image` the glyphs, `detect_eclipses` the geometry.
This module recomputes the state for an arbitrary instant and hands it to those.
The look is the poster's because the drawing IS the poster's.

WHAT COSTS WHAT. Measured on the reference box, per frame: the ephemeris for
every body is under a millisecond, the dome gradient 6 ms at the size drawn
here, and the Sun and Moon glyphs 54 and 62 ms — which is why those two are
memoized on the quantities that actually change them (phase, limb angle,
altitude band, eclipse) rather than rebuilt every tick. The diurnal tracks and
the culmination stamps move on the scale of a day, so they are cached per
simulated day. What is left is the matplotlib redraw, and that is what sets the
frame rate.

So the panel is drawn in two layers. The slow half — dome, twilight annuli, star
field, diurnal tracks, legend — goes into one axes, is rendered once, and is
kept as a bitmap. The fast half, which is exactly astro.draw_sky_bodies, goes
into a transparent overlay redrawn every frame over a restored copy of that
bitmap. The background is rebuilt only when the sky has actually turned far
enough to matter (see BG tolerance in RATES), so a still sky costs a fifth of
what it used to. The split is verified pixel-for-pixel against a single-pass
render — which is how the one z-order inversion it can produce (the Starlink
cone, drawn below the grid) was found and fixed.

The other half of the speed came from the star field itself, in astro rather
than here: the asterisms and the ecliptic are LineCollections and the stars are
one scatter, where they used to be some two hundred separate artists costing
103 ms a frame to build. That one is worth having at every playback rate,
including the fast ones the background cache cannot help.

THE CLOCK. Real time is the default and the honest one: at 1x the Sun moves a
quarter degree a minute, so the panel is nearly still and the point is that it
is LIVE. The compressed rates are for watching structure — an hour a second
walks the twilight wedge around the rim in half a minute, a day per ten seconds
shows the whole diurnal circle close. Scrubbing detaches from the wall clock
entirely and puts the sky under your finger.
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

import atexit
import os
import threading
import time
from datetime import datetime, timedelta

import ephem
import numpy as np
import pytz

import astro


# --- Playback rates: (label, sim seconds per real second, target fps, bg tol) --
# The rates are chosen so that something specific finishes in a comfortable
# watch: a minute a second walks an hour of sky in a minute, an hour a second
# closes the diurnal circle in half a minute, and the last one puts a whole day
# inside ten seconds for the shape of it.
#
# The third number is how often the SKY is redrawn, and it exists because a
# frame costs most of half a second of one core. At real time the Sun moves a
# quarter degree a minute: redrawing twice a second would be two hundred times
# more often than the picture changes, and a window left open in the corner
# would sit there burning a core to show a still. So the slow rates ask for few
# frames and the fast ones for as many as the machine will give. The clock
# readout does NOT come from these -- it ticks off the UI timer, so the seconds
# keep counting even when the sky is only redrawn every other second.
# The fourth number is how far the sky may turn before the cached background is
# rebuilt (see background_key). It rises with the rate for a reason that is
# self-defeating otherwise: a rebuild costs ~320 ms, and at ten simulated
# minutes a second the sky turns 0.8 deg while one is running -- so a tolerance
# under that is stale the instant it lands and every frame pays full price. What
# lags is only the star field and the sky wash; the bodies are exact every
# frame, and the diurnal tracks do not move at all (they are day-scale, frozen
# at local noon), so nothing ever drifts off its own path. 3 deg is about ten
# pixels at 1080p, on a picture that is visibly sweeping.
RATES = [("Real time", 1.0, 1.0, 0.75),
         ("1 min/s", 60.0, 8.0, 0.75),
         ("10 min/s", 600.0, 8.0, 3.0),
         ("1 hour/s", 3600.0, 10.0, 3.0),
         ("1 day/10s", 8640.0, 10.0, 3.0)]

# How far the scrub slider reaches either side of now, and its step.
SCRUB_HOURS = 24.0

# Dome gradient resolution. Resampled to the axes anyway, so this only has to
# beat the panel's on-screen size -- 620 is the poster's, and it costs 32 ms
# against 6 ms at 320. Smaller is the right trade for a moving picture; the
# difference is invisible under the twilight annuli drawn over it.
DOME_PX = 360

# The panel's composition, in inches at a nominal scale. Resolution is changed
# by moving the DPI, never the figure size: fonts and line widths are specified
# in points, so a bigger figure at fixed dpi would shrink the type relative to
# the sky and the panel would not be the same picture at two sizes. Scaling the
# dpi instead makes a 1080p frame the 760px frame, sharper.
NOMINAL_W_IN = 10.0
NOMINAL_H_IN = 8.0                  # 0.80 -- the dome's 0.64 plus a legend strip

# Ceiling on what gets rasterized. Frame cost is very nearly linear in pixels,
# so this is the knob that sets the frame rate; 1080p is the point past which a
# sky on a screen stops looking better.
MAX_RENDER_PX = (1920, 1080)

# How much sky sits inside the frame, as a radius in dome units. The scale is
# the one the dome is drawn in: the ZENITH is 0, the HORIZON is 0.5, and the
# bowl's outer rim -- straight down, the nadir -- is 1.0. The poster shows all
# of it and leaves 1.13 of margin besides, because it hangs the dome in a page
# with other panels around it.
#
# A live panel is a window with nothing else in it, and the half of that picture
# past r=0.5 is ground: the below-horizon bowl. Showing it whole leaves the sky
# itself -- the part anyone is actually looking at -- filling a quarter of the
# frame's area. So the live view crops just past the horizon. 0.60 puts the
# horizon ring at 83% of the short side with the cardinal labels (r~0.54) still
# inside it, and fills the corners and edges with the twilight bands and the
# night beyond them, which is what makes the frame read as sky to the edge
# rather than an ellipse floating in grey.
#
# But it cannot be a fixed crop, because the Sun's and Moon's DAY-PATHS run
# under the horizon and how far under is a matter of the season and the
# latitude. At 40N the Sun's track bottoms out around r=0.65 in June and r=0.91
# in December; the Moon's swings further still with its declination. Crop to a
# constant and the panel saws the ends off its own tracks, differently every
# month. So the crop is fitted per day to what is actually drawn -- see
# day_view() -- and these two are its bounds: never tighter than the cardinal
# labels need, never wider than the poster's own box.
#
# What is given up at the tight end is the empty bowl beyond the tracks, the
# bodies that have set well below them, and the bowl wireframe. The readout
# under the panel still names the Sun's and Moon's altitude when they are down,
# so nothing is lost that was only knowable from the picture.
LIVE_DOME_VIEW = 0.58           # floor for the AUTOMATIC fit; see day_view
LIVE_DOME_VIEW_MAX = 0.70       # ceiling for the automatic fit; see below

# Hand zoom is not bounded by those. All the way out is the whole bowl with room
# around it -- the framing the panel had before it started cropping, and the
# furthest out there is anything to see, since r=1.0 IS the nadir. All the way
# in is a limit only in the sense that floating point needs one: 0.005 is the
# horizon ring across two hundred screens.
ZOOM_OUT_LIMIT = 1.02
ZOOM_IN_LIMIT = 0.005
ZOOM_STEP = 1.18                # per wheel notch

# How far the center may be dragged from the zenith. Bounded so the sky cannot
# be thrown off the edge and lost; at 1.4 the bowl's far rim still reaches the
# frame, so there is always something to drag back.
PAN_LIMIT = 1.4
LIVE_DOME_MARGIN = 0.045        # room for the hour chips hung off the tracks

# The ceiling is the part worth arguing about. Fitting the whole of both tracks
# is what the geometry asks for and it is not worth having: the Moon's track
# follows its declination, which at 40N puts the bottom of it near r=0.93 much
# of the month, and a crop that loose is barely a crop -- measured across a year
# at KJFK it sits between 0.83 and 0.95 against the 1.02 it replaced, which is
# to say the sky stays small to keep empty bowl on screen.
#
# 0.70 keeps the horizon ring at ~70% of the short side and holds the tracks
# down to about -36 deg altitude. Everything that changes is inside it: the
# three twilight bands end at r=0.60, so day, civil, nautical and astronomical
# twilight are all on screen with room to spare, and the tracks run off the
# bottom of the frame rather than being drawn as a closed circle with nothing
# in the middle of it. Where a track does fit -- a summer Sun bottoms out near
# r=0.65 -- it is shown whole.

# How the panel's legend is set, in one place. It rides in the corner of the
# frame the ellipse cannot reach, three columns deep so it stays one band. The
# column spacing is well above the poster's 1.1 because the middle column is the
# wordy one -- "Current Moon Position", "Geostationary sats" -- and at the
# poster's setting its labels run right into the third column's swatches.
# handleheight is the one that matters here and it is not obvious why. Legend
# rows are sized off the FONT, and the house markers are drawn at 9 to 12 points
# against this 6 pt type -- so at matplotlib's default 0.7 every row is 4.2 pt
# tall and the Moon, Apophis, planet and satellite icons in the middle column
# spill into each other. 2.2 gives a row 13.2 pt, which clears the largest of
# them. labelspacing then only has to add the gap BETWEEN rows.
LEGEND_KW = dict(legend_loc="lower left", legend_fontsize=6.0, legend_ncol=3,
                 legend_labelspacing=0.85, legend_columnspacing=2.4,
                 legend_handleheight=2.2)


class SkyClock:
    """Simulated time: where the panel's "now" is, and how fast it moves.

    Three states, and the window's controls only ever set these:
      * running at `rate` -- sim time advances `rate` seconds per real second,
      * paused -- sim time holds,
      * scrubbed -- sim time is a fixed offset from the real now, so the sky
        tracks the slider and the wall clock is out of the loop.

    `anchor` is the sim time at the moment `t0` was taken off the wall clock, so
    changing the rate re-anchors instead of jumping: the picture stays put and
    only its speed changes.
    """

    def __init__(self, rate=1.0):
        self.rate = float(rate)
        self.paused = False
        self.offset = None          # not None -> scrubbed, seconds from real now
        self._anchor = datetime.now(pytz.utc)
        self._t0 = time.monotonic()

    def now(self):
        """The instant the panel should be drawn for, as an aware UTC datetime."""
        if self.offset is not None:
            return datetime.now(pytz.utc) + timedelta(seconds=self.offset)
        if self.paused:
            return self._anchor
        return self._anchor + timedelta(seconds=(time.monotonic() - self._t0) * self.rate)

    def set_rate(self, rate):
        """Change speed without moving the sky: re-anchor on the current instant."""
        self._anchor, self._t0 = self.now(), time.monotonic()
        self.rate = float(rate)
        self.offset = None

    def set_paused(self, paused):
        self._anchor, self._t0 = self.now(), time.monotonic()
        self.paused = bool(paused)

    def scrub(self, seconds_from_now):
        """Pin sim time to a fixed offset from the real now (slider dragging)."""
        self.offset = float(seconds_from_now)

    def release(self):
        """Let go of the slider: resume from wherever it was left."""
        if self.offset is not None:
            self._anchor, self._t0 = self.now(), time.monotonic()
            self.offset = None

    def reset_to_now(self):
        self._anchor, self._t0 = datetime.now(pytz.utc), time.monotonic()
        self.offset = None
        self.paused = False

    def seconds_from_now(self):
        """How far the panel is from the real now, in seconds (signed)."""
        return (self.now() - datetime.now(pytz.utc)).total_seconds()


class SkyModel:
    """The sky over one spot, evaluable at any instant.

    Holds the things that are fixed for a session (the observer, the timezone,
    the ISS elements) and the caches for the things that are merely slow. One
    instance per window; `frame(when_utc)` is the only method the window calls.
    """

    def __init__(self, location):
        self.lat, self.lon, self.label, self.slug = astro.resolve_location(location)
        self.is_southern = self.lat < 0

        from timezonefinder import TimezoneFinder
        tz = TimezoneFinder().timezone_at(lng=self.lon, lat=self.lat)
        self.tz = pytz.timezone(tz) if tz else pytz.utc
        self.tzname = tz or "UTC"

        self.obs = ephem.Observer()
        self.obs.lat, self.obs.lon = str(self.lat), str(self.lon)
        self.obs.elevation = 0
        # Geometric positions, matching the poster's glyph placement: the
        # almanac rise/set times use refraction, the drawn sky does not.
        self.obs.pressure = 0
        self.obs.horizon = '0'

        self.sun, self.moon = ephem.Sun(), ephem.Moon()
        self._planets = [('Mercury', ephem.Mercury(), '#B0B0B0'),
                         ('Venus', ephem.Venus(), '#EEDD82'),
                         ('Mars', ephem.Mars(), '#FF6B6B'),
                         ('Jupiter', ephem.Jupiter(), '#FFA500'),
                         ('Saturn', ephem.Saturn(), '#FFD700'),
                         ('Uranus', ephem.Uranus(), '#00FFFF'),
                         ('Neptune', ephem.Neptune(), '#4D96FF')]

        # The ISS elements are a network fetch behind an 18-hour cache; pull
        # them once here so no frame ever waits on one.
        self.iss = None
        try:
            tle = astro.get_iss_tle()
            if tle:
                self.iss = ephem.readtle(*tle)
        except Exception:
            self.iss = None

        self._day_cache = {}        # local calendar day -> tracks, chips, highs
        self._glyph_cache = {}      # quantized glyph key -> image array

    # -- projection -------------------------------------------------------
    def plot_az(self, az_deg):
        """Chart azimuth: the southern sky reads mirrored, as on the poster."""
        if self.is_southern:
            return (-az_deg + 180) % 360
        return az_deg % 360

    # -- the slow parts, cached ------------------------------------------
    def _day(self, when_utc):
        """Diurnal tracks, hour chips and culmination stamps for `when_utc`'s
        local day. All three are day-scale: they are recomputed when the panel
        crosses local midnight, not every frame.

        The tracks come from the poster's own generator, which freezes orbital
        motion at a reference instant and applies Earth's rotation as a sidereal
        longitude shift -- that is what makes a diurnal circle CLOSE instead of
        spiralling, and it is why the reference has to be the day being drawn.
        """
        local = when_utc.astimezone(self.tz)
        key = local.date()
        hit = self._day_cache.get(key)
        if hit is not None:
            return hit

        start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
        start_utc = start_local.astimezone(pytz.utc)
        noon_utc = start_utc + timedelta(hours=12)      # freeze mid-day, as the poster does
        times = [start_utc + timedelta(minutes=5 * i) for i in range(289)]

        obs = self.obs
        sun_seg = astro.generate_path_segments(self.sun, times, obs,
                                               self.is_southern, freeze_time=noon_utc)
        moon_seg = astro.generate_path_segments(self.moon, times, obs,
                                                self.is_southern, freeze_time=noon_utc)

        chips, moon_chips = [], []
        for i in range(8):
            tl = start_local + timedelta(hours=i * 3)
            tu = tl.astimezone(pytz.utc)
            az, alt = astro.get_diurnal_az_alt(self.sun, tu, obs, noon_utc, self.is_southern)
            chips.append((az, alt, tl.strftime('%H:%M')))
            maz, malt = astro.get_diurnal_az_alt(self.moon, tu, obs, noon_utc, self.is_southern)
            moon_chips.append((maz, malt, tl.strftime('%H:%M')))

        # Culmination: the minute each body is highest, walked at 4-minute steps
        # (the poster walks every minute for a still; a quarter of that is well
        # inside the label's own size and costs a quarter as much).
        highs = []
        for body, col, pre in ((self.sun, '#FFD700', 'Sun high'),
                               (self.moon, '#FFFFFF', 'Moon high')):
            best = (-1e9, 0.0, None)
            for m in range(0, 24 * 60, 4):
                tl = start_local + timedelta(minutes=m)
                az, alt = astro.get_diurnal_az_alt(body, tl.astimezone(pytz.utc),
                                                   obs, noon_utc, self.is_southern)
                if alt > best[0]:
                    best = (alt, az, tl)
            if best[2] is not None:
                highs.append((best[1], best[0],
                              f"{pre} {best[2].strftime('%H:%M')}", col))

        out = dict(sun_segments=sun_seg, moon_segments=moon_seg,
                   chips=chips, moon_chips=moon_chips, highs=highs,
                   view=day_view(sun_seg, moon_seg))
        # One day either side is all the scrub reaches; anything older is a day
        # the user has left behind.
        if len(self._day_cache) > 4:
            self._day_cache.clear()
        self._day_cache[key] = out
        return out

    def _glyphs(self, sun_alt, moon_alt, phase, waning, limb, ecl_solar, ecl_lunar):
        """The Sun and Moon discs, memoized.

        These are the expensive part of a frame -- 54 ms and 62 ms to build --
        and they are also the slowest-changing: the Moon's phase moves half a
        percent an hour and its limb angle a degree or two. Quantizing the
        inputs to the coarsest step that is still invisible turns them from a
        per-frame cost into a per-few-minutes one. An eclipse is never
        quantized: during one the bite IS the picture.
        """
        # Quantized to the coarsest step that is still invisible, which is what
        # makes this a cache at all: at a degree of altitude the key turned over
        # on EVERY frame of a 7-minute step and the memo never hit once.
        # Altitude only feeds the airlight tint and the horizon clip, phase the
        # terminator, and the limb the disc's roll -- 2.5 deg, 1% and 3 deg are
        # each well under what a moving picture resolves.
        key = (round(sun_alt / 2.5), round(moon_alt / 2.5), round(phase),
               bool(waning), round(limb / 3.0),
               repr(ecl_solar), repr(ecl_lunar))
        hit = self._glyph_cache.get(key)
        if hit is not None:
            return hit

        sun_img = astro.make_sun_image(with_glow=True, eclipse=ecl_solar, alt_deg=sun_alt)
        sun_ghost = astro.make_sun_image(with_glow=False, eclipse=ecl_solar, alt_deg=sun_alt)
        moon_img = astro.make_moon_image(phase / 100.0, waning, with_glow=True,
                                         eclipse=ecl_lunar, alt_deg=moon_alt,
                                         limb_angle=limb)
        moon_ghost = astro.make_moon_image(phase / 100.0, waning, with_glow=False,
                                           eclipse=ecl_lunar, alt_deg=moon_alt,
                                           limb_angle=limb)
        out = (sun_img, sun_ghost, moon_img, moon_ghost)
        if len(self._glyph_cache) > 48:
            self._glyph_cache.clear()
        self._glyph_cache[key] = out
        return out

    def readouts(self, when_utc, frame):
        """Every named body with its position and its facts, in dome
        coordinates — the same list the poster's hover tooltips use, from the
        same function, so a click here says exactly what a hover there does.
        """
        self.obs.date = ephem.Date(when_utc)
        return astro.sky_body_readouts(
            self.obs, when_utc, self.lat, self.lon, self.plot_az,
            project=astro._dome_xy, moon_phase=frame['phase'],
            moon_waning=frame['waning'])

    # -- one frame --------------------------------------------------------
    def frame(self, when_utc):
        """Everything `draw_frame` needs to paint the sky at `when_utc`."""
        obs = self.obs
        obs.date = ephem.Date(when_utc)
        sun, moon = self.sun, self.moon
        sun.compute(obs)
        moon.compute(obs)

        sun_az_deg = np.degrees(float(sun.az))
        moon_az_deg = np.degrees(float(moon.az))
        sun_az, sun_alt = self.plot_az(sun_az_deg), np.degrees(float(sun.alt))
        moon_az, moon_alt = self.plot_az(moon_az_deg), np.degrees(float(moon.alt))

        try:
            ecl_solar, ecl_frac, ecl_lunar = astro.detect_eclipses(
                sun, moon, sun_az, sun_alt, moon_az, moon_alt)
        except Exception:
            ecl_solar, ecl_frac, ecl_lunar = None, 0.0, None

        phase = float(moon.phase)
        m_next = ephem.next_new_moon(obs.date)
        m_prev = ephem.previous_new_moon(obs.date)
        waning = (obs.date - m_prev) > ((m_next - m_prev) / 2)
        # The drawn Moon is mirrored below the equator, same as the chart.
        waning_view = bool(waning) ^ bool(self.is_southern)

        # A near-new Moon beside the Sun is lost in the glare; without this it
        # paints a dark disc over the Sun and reads as an eclipse that isn't.
        try:
            sa, ma = np.radians(sun_alt), np.radians(moon_alt)
            daz = np.radians(moon_az_deg - sun_az_deg)
            cos = np.sin(sa) * np.sin(ma) + np.cos(sa) * np.cos(ma) * np.cos(daz)
            elong = float(np.degrees(np.arccos(np.clip(cos, -1.0, 1.0))))
        except Exception:
            elong = 180.0
        glare_vis = astro._smoothstep(7.0, 15.0, elong)
        sun_glare = astro._smoothstep(-6.0, 1.0, sun_alt)
        moon_alpha = min(1.0 - sun_glare * (1.0 - glare_vis),
                         0.16 + 0.84 * astro._smoothstep(3.0, 14.0, elong))

        # True angular sizes, with the horizon "Moon illusion" swell -- except
        # during an eclipse, where it would balloon the bitten disc.
        try:
            sun_hf = 1.0 if ecl_solar else astro._horizon_size_factor(sun_alt)
            moon_hf = 1.0 if (ecl_solar or ecl_lunar) else astro._horizon_size_factor(moon_alt)
            sun_zoom = astro._angular_zoom(sun.size) * sun_hf
            moon_zoom = astro._angular_zoom(moon.size) * moon_hf
        except Exception:
            sun_zoom = moon_zoom = astro.MOON_ZOOM

        ecl_gate = astro._smoothstep(-10.0, -1.0, sun_alt)
        if ecl_solar is not None and ecl_solar.get('total'):
            nf_ecl = 0.78 * ecl_gate
        else:
            nf_ecl = 0.45 * astro._smoothstep(0.85, 1.0, float(ecl_frac)) * ecl_gate
        night = max(astro.night_factor(sun_alt), nf_ecl)

        limb = astro._limb_angle_dome(moon_az, moon_alt, sun_az, sun_alt)
        ecl_solar_d = _eclipse_to_dome(ecl_solar, sun_az)
        ecl_lunar_d = _eclipse_to_dome(ecl_lunar, moon_az)
        sun_img, sun_ghost, moon_img, moon_ghost = self._glyphs(
            sun_alt, moon_alt, phase, waning_view, limb, ecl_solar_d, ecl_lunar_d)
        if ecl_solar is not None or moon_alpha <= 0.02:
            moon_img = moon_ghost = None       # nothing to draw through the glare

        planets = []
        for name, body, col in self._planets:
            try:
                body.compute(obs)
                planets.append((name, self.plot_az(np.degrees(float(body.az))),
                                np.degrees(float(body.alt)), col,
                                astro.planet_marker_size(body),
                                astro._smoothstep(3.0, -2.5, float(body.mag))))
            except Exception:
                pass

        sats = []
        for name, slon, col in astro.GEOSTATIONARY_SATS:
            try:
                saz, sel = astro.geostationary_look(self.lat, self.lon, slon)
                if sel > 2.0:
                    sats.append((name, self.plot_az(saz), sel, col, 'geo'))
            except Exception:
                pass
        if self.iss is not None:
            try:
                self.iss.compute(obs)
                ialt = np.degrees(float(self.iss.alt))
                if ialt > 0:
                    sats.append(('ISS', self.plot_az(np.degrees(float(self.iss.az))),
                                 ialt, '#FF5DAE', 'leo'))
            except Exception:
                pass

        stk_deep = float(ecl_frac) * astro._smoothstep(-10.0, -1.0, sun_alt)
        stk_vis = 1.0 - astro._smoothstep(0.55, 0.90, stk_deep)
        starlink = ((self.plot_az(180.0 if self.lat >= 0 else 0.0),
                     90.0 - min(abs(self.lat) * 0.6, 55.0), 0.16,
                     astro._smoothstep(-8.0, 4.0, sun_alt) * stk_vis)
                    if stk_vis > 0.05 else None)

        day = self._day(when_utc)
        return dict(
            when_utc=when_utc, when_local=when_utc.astimezone(self.tz),
            sidereal=np.degrees(float(obs.sidereal_time())),
            sun_alt=sun_alt, sun_az=sun_az, moon_alt=moon_alt, moon_az=moon_az,
            sun_zoom=sun_zoom, moon_zoom=moon_zoom,
            sun_img=sun_img, moon_img=moon_img,
            sun_ghost_img=sun_ghost, moon_ghost_img=moon_ghost,
            moon_alpha=moon_alpha, night=night, phase=phase, waning=waning,
            eclipse_frac=float(ecl_frac),
            eclipse_total=bool(ecl_solar and ecl_solar.get('total')),
            planets=planets, satellites=sats, starlink=starlink,
            sun_segments=day['sun_segments'], moon_segments=day['moon_segments'],
            labels=day['chips'], moon_labels=day['moon_chips'], highs=day['highs'],
            view=day['view'])


def _eclipse_to_dome(ecl, az_deg):
    """Rotate an eclipse bite from chart axes into the dome's.

    The bite is baked into the glyph along +azimuth(right)/+altitude(up), which
    IS the rectangle panel's frame. On the dome those axes rotate with the
    body's bearing, and the dome is squashed on screen besides, so an untouched
    offset puts the bite on the wrong side of the disc.
    """
    if not ecl:
        return ecl
    a = np.radians(az_deg)
    ca, sa = np.cos(a), np.sin(a)
    ox, oy = float(ecl.get('ox', 0.0)), float(ecl.get('oy', 0.0))
    rx, ry = ox * ca - oy * sa, -ox * sa - oy * ca
    m = float(np.hypot(rx, ry))
    fy = ry * astro.DOME_TILT
    fm = float(np.hypot(rx, fy))
    if fm > 1e-9:
        rx, fy = rx * m / fm, fy * m / fm
    return dict(ecl, ox=rx, oy=fy)


def render_size(avail_w, avail_h):
    """`(px_w, px_h, dpi)` for the panel: fill the box, up to the 1080p ceiling.

    Two separate decisions, and keeping them separate is the whole trick.

    HOW MANY PIXELS is the box the widget offers, clamped to MAX_RENDER_PX. The
    panel fills its window rather than sitting in a letterboxed rectangle of its
    own preferred shape.

    HOW BIG IS A POINT is the dpi, taken from the nominal composition. Fonts and
    line widths are specified in points, so leaving the dpi alone and growing
    the figure would shrink the type against the sky -- the same panel at two
    sizes would not be the same picture. Deriving the dpi from the nominal and
    then letting the figure be however many inches the box is means the type
    scales with the sky, and a wider window buys more sky rather than smaller
    labels.
    """
    px_w = max(240, min(int(avail_w), MAX_RENDER_PX[0]))
    px_h = max(200, min(int(avail_h), MAX_RENDER_PX[1]))
    dpi = max(32.0, min(px_w / NOMINAL_W_IN, px_h / NOMINAL_H_IN))
    return px_w, px_h, dpi


def dome_rect(fig):
    """The whole figure. The dome's shape is held by the axes ASPECT, not by the
    axes box, so the box can fill the frame edge to edge and the view range does
    the rest -- see dome_view. Nothing is reserved for the legend either: it
    rides in a corner, over the sky."""
    return [0.0, 0.0, 1.0, 1.0]


def body_detail(model, when_utc, body):
    """The deeper half of the identify card: where it is in the real sky, when
    it rises and sets, and how much air you are looking through.

    Kept out of astro.sky_body_readouts on purpose. That runs for every body in
    the sky on every call and has to stay cheap; this walks ephem's rising and
    setting search, which is an iterative solve, and is only ever wanted for the
    ONE body somebody clicked.
    """
    rows = []
    obj = body.get("obj")
    alt = body.get("alt")

    # Compass point off the TRUE azimuth: the chart mirrors the southern sky,
    # so the plotted one would name the wrong quarter below the equator.
    plotted = body.get("az")
    if plotted is not None:
        true_az = (-plotted + 180.0) % 360.0 if model.is_southern else plotted % 360.0
        rows.append(f"Bearing {astro.compass_point(true_az)}")

    if alt is not None and alt > 0:
        x = astro.airmass(alt)
        if x is not None:
            rows.append(f"Air mass {x:.2f}" + ("  (near the horizon)" if x > 3 else ""))

    if obj is None:
        return rows                       # a geostationary aim point, not a body

    alm = astro.body_almanac(model.obs, when_utc, obj)
    if alm.get("ra"):
        rows.append(f"RA {alm['ra']}   Dec {alm['dec']}")
    if alm.get("circumpolar"):
        rows.append("Circumpolar — never sets from here")
    elif alm.get("never_up"):
        rows.append("Never rises from here")

    def _local(dt):
        return dt.astimezone(model.tz).strftime("%H:%M") if dt else None

    def _delta(dt):
        secs = (dt - when_utc).total_seconds()
        h, m = divmod(int(abs(secs)) // 60, 60)
        span = f"{h}h {m:02d}m" if h else f"{m}m"
        return f"  ({'in ' if secs >= 0 else ''}{span}{'' if secs >= 0 else ' ago'})"

    for label, when in alm.get("events", []):
        rows.append(f"{label} {_local(when)}{_delta(when)}")
    return rows


def draw_background(ax, model, frame, detail="full", view=None, center=(0.0, 0.0)):
    """The slow half: dome, twilight annuli, star field, diurnal tracks, legend.

    Everything here changes on the scale of minutes (the gradient and the stars,
    as the sky turns) or of a whole day (the tracks). The live panel renders it
    once and keeps the pixels, repainting only draw_sky_bodies on top until the
    sky has actually turned far enough to matter -- see BG_TOLERANCE_DEG.

    `detail` trades ornament for frame rate. The glow behind every star and
    deep-sky object is a separate raster sprite per body -- three dozen image
    draws, the single largest line in the profile -- and it is the ornament you
    least miss on a sky that is sweeping past. "full" is the still-life; "fast"
    drops the glow and the deep-sky catalog, and is what the compressed
    playback rates run at.
    """
    ax.clear()
    glow = (detail == "full")

    def _stars(a):
        astro.draw_constellations(a, model.obs, model.plot_az, enable_glow=glow,
                                  project=astro._dome_xy, night_factor=frame['night'])
        astro.draw_ecliptic(a, model.obs, model.plot_az, project=astro._dome_xy)
        if glow:
            astro.draw_deep_sky(a, model.obs, model.plot_az, project=astro._dome_xy,
                                night_factor=frame['night'], enable_glow=True)

    astro.make_polar_sky_panel(
        ax,
        # draw_bodies=False is the seam: the panel lays down everything except
        # the moving half, but still SEES the body lists, so the legend keeps
        # its planet / satellite / Starlink rows.
        draw_bodies=False,
        sun_segments=frame['sun_segments'], moon_segments=frame['moon_segments'],
        sun_alt=frame['sun_alt'], sun_az=frame['sun_az'],
        moon_alt=frame['moon_alt'], moon_az=frame['moon_az'],
        sun_zoom=frame['sun_zoom'], moon_zoom=frame['moon_zoom'],
        sun_img=frame['sun_img'], moon_img=frame['moon_img'],
        sun_ghost_img=frame['sun_ghost_img'], moon_ghost_img=frame['moon_ghost_img'],
        draw_stars=_stars, satellites=frame['satellites'],
        planets=frame['planets'], starlink_zone=frame['starlink'],
        labels=frame['labels'], moon_labels=frame['moon_labels'],
        highs=frame['highs'], moon_alpha=frame['moon_alpha'],
        # Under the dome, not over it. Anchored in axes coordinates to the strip
        # the layout reserved, in three columns so it stays one band deep --
        # inside the ellipse there is nowhere a box this size does not collide
        # with the rim or with a body sitting low in the west.
        legend_bbox=LEGEND_ANCHOR,
        legend_bbox_transform=ax.get_figure().transFigure, **LEGEND_KW,
        sky_kwargs=dict(alpha=astro.SKY_TINT_ALPHA, size=DOME_PX,
                        eclipse_frac=frame['eclipse_frac'],
                        eclipse_total=frame['eclipse_total']))

    # The Starlink cone is the one thing draw_sky_bodies puts BELOW the sky's
    # own furniture -- zorder 1.2, under the wireframe grid and the diurnal
    # tracks. Everything else it draws sits at 5 and above. Layering the whole
    # of it as an overlay would therefore lift the cone over the grid and the
    # tracks, which is the only visible difference a split render produces (549
    # pixels of it, measured). So the cone is laid down here, in the background,
    # through the same function -- and left out of the overlay.
    if frame['starlink'] is not None:
        astro.draw_sky_bodies(
            ax, sun_alt=frame['sun_alt'], sun_az=frame['sun_az'],
            moon_alt=frame['moon_alt'], moon_az=frame['moon_az'],
            sun_zoom=frame['sun_zoom'], moon_zoom=frame['moon_zoom'],
            sun_img=None, moon_img=None,
            starlink_zone=frame['starlink'])
    # The panel sets the poster's own view box; take it in to the live crop so
    # the sky runs to the frame. Done last, after everything that could touch
    # the limits, and through the same helper the overlay uses.
    _match_dome_axes(ax, frame['view'] if view is None else view, center)
    ax.patch.set_visible(True)          # this layer paints the backdrop


def draw_selection(ax, at, view, color="#00BFFF"):
    """Ring the body the card is describing, so the words have something to
    point at.

    Sized in units of the VIEW rather than of the dome, so it stays the same
    size on screen at any zoom — a marker is a piece of cursor, not a piece of
    sky, and one drawn in dome units would swell to swallow half the frame by
    the time you had zoomed in on what it was pointing at.

    Drawn in the overlay with the bodies, so it tracks the sky rather than
    sitting at the pixel that happened to be clicked.
    """
    from matplotlib.patches import Circle
    x, y = at
    k = float(view) / LIVE_DOME_VIEW_MAX          # 1.0 at the default framing
    for r, lw, a in ((0.028 * k, 2.0, 0.95), (0.040 * k, 1.0, 0.45)):
        ax.add_patch(Circle((x, y), r, fill=False, ec=color, lw=lw, alpha=a,
                            zorder=8.0))
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        ax.plot([x + dx * 0.046 * k, x + dx * 0.070 * k],
                [y + dy * 0.046 * k, y + dy * 0.070 * k],
                color=color, lw=1.6, alpha=0.9, zorder=8.0,
                solid_capstyle="round")


def draw_foreground(ax, frame, view=None, center=(0.0, 0.0), selected_at=None):
    """The fast half, straight onto a transparent overlay: the Sun and Moon,
    the hour and culmination chips, the planets, the satellites, the cone.

    Calls the same `draw_sky_bodies` the poster's panel calls, so what rides on
    the cached background is drawn by the poster's own code and cannot drift
    from it.
    """
    ax.clear()
    _match_dome_axes(ax, frame['view'] if view is None else view, center)
    astro.draw_sky_bodies(
        ax,
        sun_alt=frame['sun_alt'], sun_az=frame['sun_az'],
        moon_alt=frame['moon_alt'], moon_az=frame['moon_az'],
        sun_zoom=frame['sun_zoom'], moon_zoom=frame['moon_zoom'],
        sun_img=frame['sun_img'], moon_img=frame['moon_img'],
        sun_ghost_img=frame['sun_ghost_img'], moon_ghost_img=frame['moon_ghost_img'],
        labels=frame['labels'], moon_labels=frame['moon_labels'],
        highs=frame['highs'], planets=frame['planets'],
        satellites=frame['satellites'],
        starlink_zone=None,             # laid down in the background -- see there
        moon_alpha=frame['moon_alpha'])
    if selected_at is not None:
        draw_selection(ax, selected_at,
                       frame['view'] if view is None else view)


class ViewState:
    """Where the panel is looking: how much sky, and centered on what.

    Held by the window and read by the render thread, the same arrangement the
    clock uses -- plain attribute reads, and a torn one costs a single frame
    drawn at the previous zoom.
    """

    def __init__(self):
        self.view = LIVE_DOME_VIEW_MAX
        self.cx = 0.0
        self.cy = 0.0

    def fit(self, frame):
        """Back to the automatic framing for this day (see day_view)."""
        self.view = float(frame['view'])
        self.cx = self.cy = 0.0

    def zoom(self, factor, at=None):
        """Scale the view by `factor`, keeping the dome point `at` under the
        cursor -- which is what makes wheel-zoom feel like zooming rather than
        like the picture jumping to the middle."""
        new = float(np.clip(self.view * factor, ZOOM_IN_LIMIT, ZOOM_OUT_LIMIT))
        if at is not None and self.view > 0:
            k = new / self.view
            self.cx = at[0] + (self.cx - at[0]) * k
            self.cy = at[1] + (self.cy - at[1]) * k
            self._clamp()
        self.view = new

    def pan(self, dx, dy):
        self.cx += float(dx)
        self.cy += float(dy)
        self._clamp()

    def _clamp(self):
        r = float(np.hypot(self.cx, self.cy))
        if r > PAN_LIMIT:
            self.cx *= PAN_LIMIT / r
            self.cy *= PAN_LIMIT / r

    def center(self):
        return (self.cx, self.cy)

    def key(self):
        """What a cached background depends on. Quantized fine -- a nudge of the
        view really does change every pixel, so there is nothing to tolerate."""
        return (round(self.view, 5), round(self.cx, 5), round(self.cy, 5))


def day_view(sun_segments, moon_segments):
    """The tightest crop that still holds both whole day-paths.

    Radius on the dome is r = (90 - altitude) / 180, so the deepest point of a
    track is its lowest altitude — one pass over the segments already computed
    for the day. Bounded below by the horizon ring and its cardinal labels, and
    above by LIVE_DOME_VIEW_MAX, past which the sky is being shrunk to keep
    empty bowl on screen; a track deeper than that runs off the frame instead.
    """
    low = 90.0
    for segs in (sun_segments, moon_segments):
        for segment, _ls in (segs or []):
            for _az, alt in segment:
                if alt < low:
                    low = alt
    r = (90.0 - low) / 180.0 + LIVE_DOME_MARGIN
    return float(np.clip(r, LIVE_DOME_VIEW, LIVE_DOME_VIEW_MAX))


def dome_view(fig, view=LIVE_DOME_VIEW):
    """`(half_width, half_height)` of the view range, in dome units.

    The dome is kept undistorted by the axes aspect (DOME_TILT), which fixes the
    RATIO of the two ranges: display height / width = tilt * y_range / x_range.
    Filling a frame of any shape is then a matter of solving that for the range
    the frame has room for, rather than shrinking the axes box until its shape
    matches the dome's -- which is what left grey bars down the sides.

    So the short side of the frame gets exactly LIVE_DOME_VIEW and the long side
    gets whatever more it has room for. The sky is never cropped tighter than
    LIVE_DOME_VIEW in either direction; a wide window simply sees further into
    the night bands to its left and right, which is what fills the frame.
    """
    fw, fh = fig.get_size_inches()
    return _dome_view_ratio(view, fw / fh)


def _match_dome_axes(ax, view=LIVE_DOME_VIEW, center=(0.0, 0.0)):
    """Put an axes in the live panel's dome frame.

    Used for BOTH layers, and it has to be: an overlay half a percent out of
    register with the background would put every body slightly off the track
    drawn underneath it, which is exactly the kind of error that reads as an
    ephemeris bug. One function, called on each, so they cannot disagree.
    """
    vx, vy = dome_view(ax.get_figure(), view)
    cx, cy = center
    ax.set_xlim(cx - vx, cx + vx)
    ax.set_ylim(cy - vy, cy + vy)
    ax.set_aspect(astro.DOME_TILT)
    ax.axis("off")
    ax.patch.set_visible(False)


# Where the legend's lower-left corner sits, in FIGURE coordinates.
#
# Figure coordinates and not the axes' own, which is what this used to be, via a
# helper that converted a figure point into axes fractions off the axes box. It
# worked on the first frame and then put the legend 295 px to the left on every
# rebuild after it, so all you could see was its third column hanging off the
# edge of the frame -- the first build was right, which is what made it look
# like drift rather than a placement bug.
#
# An anchor is only a pair of numbers until a transform resolves it, and the
# default transform for a legend anchor is the AXES'. Pinning it to the figure
# instead takes the axes box out of the question entirely, which is the honest
# fix: the corner of the frame is what this legend is positioned against, so the
# frame is what it should be measured in.
LEGEND_ANCHOR = (0.02, 0.02)


# ===========================================================================
# The window
# ===========================================================================
# Rendering happens on its own thread, and what crosses back to the GUI is a
# finished QImage rather than a live Figure. Two reasons. A frame is ~300 ms of
# artist construction and rasterization (see the measurements below), and 300 ms
# of that on the UI thread is a window whose buttons do not answer. And a
# matplotlib Figure is not thread-safe: owning it entirely inside the render
# thread, and shipping out only pixels, means there is no shared mutable object
# to get wrong. The dome is a fixed square view, so nothing is lost by giving up
# the pan/zoom canvas -- there is nowhere to pan to.
#
# MEASURED, per frame at 1920x1080 on the reference box:
#     frame()            0.7 ms   (was 73 ms until the glyph memo was fixed)
#     background        224 ms    dome, stars, tracks, legend
#     foreground         79 ms    Sun, Moon, planets, sats, chips
#
# Two things got it there, and they help in different places.
#
# The background cache is worth 4x on any frame that can reuse it, which is
# every frame at the slow rates and none at the fast ones. The star field going
# down as two artists instead of two hundred (see astro.draw_constellations) is
# worth ~95 ms on every frame including the ones that rebuild, so it is the only
# one of the two that reaches the top of the table:
#
#     rate         plain   +cache   +batched
#     Real time     2.3      9.7      11.0 fps   (capped to 1 -- see RATES)
#     1 min/s       2.3      8.3      10.7 fps
#     10 min/s      2.3      4.7       5.7 fps
#     1 hour/s      2.3      2.7       3.7 fps
#     1 day/10s     2.3      2.7       3.7 fps
#
# The fast rates rebuild the background every frame and always will: a rebuild
# is 224 ms, and at an hour a simulated second the sky turns 3 deg while one is
# running, so the cache is stale before it lands. Raising the tolerance until it
# stopped being stale would mean showing a star field visibly behind the bodies
# drawn on it, and a choppy sky that is right beats a smooth one that is not.
#
# Resolution is nearly free besides: two and a half times the pixels costs a
# quarter more time, because the bill is artist construction, not rasterization.
# 1080p is a ceiling rather than a compromise.
#
# On the frame rate itself, one more thing is worth being clear about. Simulated
# time is read off the WALL CLOCK every frame, never advanced by a fixed step
# per frame, so a low frame rate never slows the sky down or lets it drift:
# every frame shows the correct sky for the instant it was drawn. What it costs
# is smoothness, and only at the compressed rates -- at real time the Sun moves
# a quarter degree a minute, and one frame a second is already far more often
# than the picture changes.

try:
    from PyQt6.QtCore import Qt, QEvent, QThread, QTimer, pyqtSignal
    from PyQt6.QtGui import QImage, QPixmap
    from PyQt6.QtGui import QColor, QCursor, QPainter
    from PyQt6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                                 QPushButton, QSizePolicy, QSlider, QVBoxLayout)
except Exception:                      # headless use (tests, benchmarks)
    QDialog = object


# Above this rate the sky is sweeping and the per-star glow is the ornament you
# least miss for the frames it buys. 10 min/s and slower keep the full look.
FAST_DETAIL_ABOVE = 600.0

def background_key(frame, tolerance_deg, view_key=None):
    """What the cached background depends on, quantized to `tolerance_deg`.

    Sun altitude and azimuth drive the gradient, sidereal time the star field,
    the local date the diurnal tracks, and the eclipse fraction the sky tint.
    Both the Sun and the stars turn at about 15 deg an hour, so a tolerance in
    degrees is also a tolerance in minutes of sky: 0.75 deg is three minutes.

    It is a HARD bound, not a refresh rate. The background may lag the bodies by
    this much and never more -- which is why the fastest rates get no benefit
    from the cache at all and rebuild every frame. That is the right answer:
    past a certain speed a choppy sky that is right beats a smooth one that is
    not.
    """
    q = max(float(tolerance_deg), 1e-6)
    return (round(frame['sun_alt'] / q), round(frame['sun_az'] / q),
            round(frame['sidereal'] / q), frame['when_local'].date(),
            round(frame['eclipse_frac'], 2), frame['eclipse_total'],
            view_key if view_key is not None else round(frame['view'], 4))


# How long a closing window waits for the frame in flight, and the render
# threads that outlasted it (see LiveSkyWindow._stop_renderer). Module scope:
# the list has to outlive the window that started the thread.
STOP_WAIT_MS = 3000
_LINGERING = []


def _forget(r):
    if r in _LINGERING:
        _LINGERING.remove(r)


def drain_renderers(ms=20000):
    """Wait for render threads a closed window left finishing their frame.

    Runs at interpreter exit: a thread still drawing when Python tears the
    module down is the same abort the window's close path now avoids.
    """
    for r in list(_LINGERING):
        r.wait(ms)
        _forget(r)


atexit.register(drain_renderers)


class _Renderer(QThread):
    """Owns the figure, draws frames, emits pixels.

    The GUI thread never touches the figure — it sets `clock` state and the
    requested size, both plain attribute writes that are atomic enough for the
    purpose (a torn read costs one frame drawn at the old size).
    """

    sig_frame = pyqtSignal(QImage, dict, float, float, float)   # img, readout, view, cx, cy
    sig_selected = pyqtSignal(dict)     # the tracked body, re-found each frame
    sig_error = pyqtSignal(str)

    def __init__(self, model, clock, viewstate, parent=None):
        super().__init__(parent)
        self.model = model
        self.clock = clock
        self.viewstate = viewstate
        self._size = (760, 620)
        self.target_fps = RATES[0][2]
        self.bg_tolerance = RATES[0][3]
        self._frames = 0            # counters, read by the tests
        self._bg_builds = 0
        self._suspended = False
        self._fitted = False        # the day fit is applied on the first frame
        self.selected_title = None  # body the identify card is describing
        self._stop = threading.Event()
        self._wake = threading.Event()

    def resize(self, w, h):
        """The box the panel has to fit. The renderer picks the pixel size."""
        box = (max(240, int(w)), max(200, int(h)))
        if box != self._size:
            self._size = box
            self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def wake(self):
        """Cut the pacing wait short — something the viewer did needs redrawing
        now rather than at the next scheduled frame."""
        self._wake.set()

    def set_suspended(self, suspended):
        """Hold the loop without tearing it down (the window is minimized).

        Deliberately not a thread stop: the figure, the background cache and the
        glyph memo all survive, so restoring the window paints immediately
        instead of paying for a cold rebuild.
        """
        self._suspended = bool(suspended)
        self._wake.set()

    def run(self):
        import matplotlib
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        fig = canvas = ax_bg = ax_fg = None
        built_for = None
        bg_cache = bg_key = None
        while not self._stop.is_set():
            if self._suspended:
                self._wake.wait(0.25)      # minimized: idle, keep the caches
                self._wake.clear()
                continue
            t0 = time.monotonic()
            try:
                avail = self._size
                if built_for != avail:
                    # One figure per size, not per frame: rebuilding it is the
                    # only thing here that touches the font cache. Fixed inches,
                    # variable dpi -- see render_size.
                    px_w, px_h, dpi = render_size(*avail)
                    fig = Figure(figsize=(px_w / dpi, px_h / dpi), dpi=dpi)
                    canvas = FigureCanvasAgg(fig)
                    rect = dome_rect(fig)
                    ax_bg = fig.add_axes(rect)
                    ax_fg = fig.add_axes(rect)      # transparent overlay
                    _match_dome_axes(ax_fg, self.viewstate.view,
                                     self.viewstate.center())
                    built_for = avail
                    bg_cache = bg_key = None

                when = self.clock.now()
                detail = "fast" if self.clock.rate > FAST_DETAIL_ABOVE else "full"
                frame = self.model.frame(when)
                vs = self.viewstate
                if not self._fitted:
                    # The automatic framing needs a frame to read the day's
                    # tracks off, so it lands here rather than at construction.
                    # One write, before the window has anything to show, let
                    # alone anything for the viewer to have zoomed.
                    vs.fit(frame)
                    self._fitted = True
                view, center = vs.view, vs.center()
                key = (background_key(frame, self.bg_tolerance, vs.key()), detail)

                if bg_cache is None or key != bg_key:
                    # The sky has turned far enough (or the panel was resized):
                    # lay the slow half down again and keep the pixels.
                    fig.set_facecolor(astro.twilight_figure_bg(frame['sun_alt']))
                    ax_fg.clear()
                    _match_dome_axes(ax_fg)         # nothing on top while we copy
                    draw_background(ax_bg, self.model, frame, detail, view, center)
                    canvas.draw()
                    bg_cache, bg_key = canvas.copy_from_bbox(fig.bbox), key
                    self._bg_builds += 1
                else:
                    canvas.restore_region(bg_cache)

                # Track the selection by NAME, not by the position it was
                # clicked at: the sky turns, and a marker pinned to a pixel
                # would slide off whatever it was meant to be pointing at.
                sel_at = sel_body = None
                if self.selected_title:
                    try:
                        for b in self.model.readouts(when, frame):
                            if b["title"] == self.selected_title:
                                sel_at, sel_body = (b["x"], b["y"]), b
                                break
                    except Exception:
                        pass

                draw_foreground(ax_fg, frame, view, center, selected_at=sel_at)
                fig.draw_artist(ax_fg)
                self._frames += 1

                w_px, h_px = canvas.get_width_height()
                img = QImage(bytes(canvas.buffer_rgba()), w_px, h_px,
                             QImage.Format.Format_RGBA8888)
                self.sig_frame.emit(img.copy(), _readout(self.model, frame),
                                    view, center[0], center[1])
                if sel_body is not None:
                    self.sig_selected.emit(sel_body)
            except Exception as e:                    # a bad frame is not fatal
                self.sig_error.emit(repr(e))

            # Self-pacing: wait out the rest of the frame budget, and no longer.
            # Ticks can never queue up behind a slow frame because the next one
            # is only scheduled once this one is on the wire.
            spent = time.monotonic() - t0
            self._wake.wait(max(0.0, (1.0 / max(self.target_fps, 0.05)) - spent))
            self._wake.clear()


def _readout(model, frame):
    """The numbers under the dome. Plain dict so it crosses threads cleanly."""
    alt = frame['sun_alt']
    if alt > 0:
        stage = "Day"
    elif alt > -6:
        stage = "Civil twilight"
    elif alt > -12:
        stage = "Nautical twilight"
    elif alt > -18:
        stage = "Astronomical twilight"
    else:
        stage = "Night"
    illum = frame['phase']
    return dict(
        local=frame['when_local'].strftime('%Y-%m-%d %H:%M:%S'),
        tzname=model.tzname,
        utc=frame['when_utc'].strftime('%H:%M:%SZ'),
        stage=stage,
        sun=f"Sun {frame['sun_az']:.0f}° / {alt:+.1f}°",
        moon=f"Moon {frame['moon_az']:.0f}° / {frame['moon_alt']:+.1f}°",
        phase=f"{illum:.0f}% {'waning' if frame['waning'] else 'waxing'}",
        up=", ".join(n for n, _a, al, *_r in frame['planets'] if al > 0) or "none",
    )


class _SkyView(QLabel):
    """The panel itself: shows the rendered frame, and takes the mouse.

    Wheel zooms about the cursor, drag pans. Both work in DOME coordinates
    rather than pixels, which is what keeps them honest when the window is
    resized or the zoom changes mid-drag: a drag of n pixels moves the sky by
    the same n pixels whatever scale it is being drawn at.
    """

    def __init__(self, window):
        super().__init__(window)
        self._win = window
        self._px = (0, 0)               # size of the frame currently shown
        self._drag = None
        self._pixmap = None
        self._press_at = None
        self._frame_center = (0.0, 0.0)   # the view CENTER that frame was drawn at
        self.setMouseTracking(False)

    def show_frame(self, pixmap, center):
        """A freshly rendered frame: it defines the offset zero."""
        self._pixmap = pixmap
        self._px = (pixmap.width(), pixmap.height())
        self._frame_center = center
        self._repaint()

    def _repaint(self):
        """Draw the current frame, slid by however far the view has been panned
        since it was rendered.

        A background rebuild is ~300 ms and a pan changes every pixel of it, so
        re-rendering on each mouse-move would drag at three frames a second. The
        picture under the cursor is the RIGHT picture though — just at the wrong
        offset — so it is blitted at the new offset immediately and the renderer
        catches up behind. When its frame lands the offset returns to zero on
        its own, because the frame carries the center it was drawn at.
        """
        if self._pixmap is None:
            return
        dx, dy = self._offset_px()
        if abs(dx) < 0.5 and abs(dy) < 0.5:
            super().setPixmap(self._pixmap)
            return
        slid = QPixmap(self._pixmap.size())
        slid.fill(QColor("#2B2B2B"))
        painter = QPainter(slid)
        painter.drawPixmap(int(round(dx)), int(round(dy)), self._pixmap)
        painter.end()
        super().setPixmap(slid)

    def _offset_px(self):
        ux, uy = self._dome_per_pixel()
        if ux <= 0 or uy <= 0:
            return 0.0, 0.0
        vs = self._win.viewstate
        return ((self._frame_center[0] - vs.cx) / ux,
                -(self._frame_center[1] - vs.cy) / uy)

    # -- pixels <-> dome ------------------------------------------------
    def _to_dome(self, pos):
        """The dome point under a widget position, or None if off the frame."""
        pw, ph = self._px
        if pw <= 0 or ph <= 0:
            return None
        # The pixmap is centered in the label; work relative to its corner.
        ox, oy = (self.width() - pw) / 2.0, (self.height() - ph) / 2.0
        x, y = pos.x() - ox, pos.y() - oy
        vs = self._win.viewstate
        fig_ratio = pw / max(ph, 1)
        vx, vy = _dome_view_ratio(vs.view, fig_ratio)
        return (vs.cx + (x / pw * 2.0 - 1.0) * vx,
                vs.cy - (y / ph * 2.0 - 1.0) * vy)

    def _to_px(self, dome_pt):
        """Widget position of a dome point — the inverse of _to_dome."""
        pw, ph = self._px
        if pw <= 0 or ph <= 0:
            return None
        ox, oy = (self.width() - pw) / 2.0, (self.height() - ph) / 2.0
        vs = self._win.viewstate
        vx, vy = _dome_view_ratio(vs.view, pw / max(ph, 1))
        return (ox + ((dome_pt[0] - vs.cx) / vx + 1.0) * 0.5 * pw,
                oy + (1.0 - (dome_pt[1] - vs.cy) / vy) * 0.5 * ph)

    def _hit(self, pos, radius_px=24.0):
        """The nearest body within `radius_px` of a click, or None.

        Hit-tested in PIXELS rather than dome units on purpose: the dome is
        squashed and then zoomed, so a fixed distance in its coordinates is a
        different-sized target depending on where you are and how far in you
        have scrolled. On screen a target should be a target.
        """
        best, best_d = None, radius_px
        for body in self._win.bodies_now():
            px = self._to_px((body['x'], body['y']))
            if px is None:
                continue
            d = float(np.hypot(px[0] - pos.x(), px[1] - pos.y()))
            if d <= best_d:
                best, best_d = body, d
        return best

    def _dome_per_pixel(self):
        pw, ph = self._px
        if pw <= 0 or ph <= 0:
            return 0.0, 0.0
        vs = self._win.viewstate
        vx, vy = _dome_view_ratio(vs.view, pw / max(ph, 1))
        return 2.0 * vx / pw, 2.0 * vy / ph

    # -- events ---------------------------------------------------------
    def wheelEvent(self, ev):
        notches = ev.angleDelta().y() / 120.0
        if not notches:
            return
        factor = ZOOM_STEP ** (-notches)          # wheel up -> zoom in
        self._win.viewstate.zoom(factor, self._to_dome(ev.position()))
        self._win.view_changed()
        ev.accept()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._drag = ev.position()
            self._press_at = ev.position()
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            ev.accept()

    def mouseMoveEvent(self, ev):
        if self._drag is None:
            return
        dx_px = ev.position().x() - self._drag.x()
        dy_px = ev.position().y() - self._drag.y()
        self._drag = ev.position()
        ux, uy = self._dome_per_pixel()
        # Drag right -> the sky comes right, so the CENTER goes left.
        self._win.viewstate.pan(-dx_px * ux, dy_px * uy)
        self._repaint()                 # instant, off the frame already in hand
        self._win.view_changed()        # and ask for a real one behind it
        ev.accept()

    def mouseReleaseEvent(self, ev):
        if self._drag is None:
            return
        moved = 0.0
        if self._press_at is not None:
            moved = float(np.hypot(ev.position().x() - self._press_at.x(),
                                   ev.position().y() - self._press_at.y()))
        self._drag = None
        self._press_at = None
        self.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
        # A press that did not travel is a click, not a short drag.
        if moved <= 4.0:
            self._win.show_body(self._hit(ev.position()))
        ev.accept()

    def mouseDoubleClickEvent(self, ev):
        self._win.on_reset_view()
        ev.accept()


def _dome_view_ratio(view, fig_ratio):
    """dome_view() without a figure — the same arithmetic against a w/h ratio,
    so the widget can map pixels without reaching into the render thread's
    figure. One formula, stated once, used from both sides."""
    v = float(view)
    if astro.DOME_TILT * fig_ratio >= 1.0:
        return v * astro.DOME_TILT * fig_ratio, v
    return v, v / (astro.DOME_TILT * fig_ratio)


class LiveSkyWindow(QDialog):
    """The sky over one spot, running.

    Kept as a singleton by the GUI and reused: opening it for a new location
    swaps the model rather than stacking another window.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("FrostByte — Live Sky")
        # A QDialog is decorated with a close button and nothing else, which is
        # right for a dialog and wrong for this: it is a window you leave open
        # and resize, and the panel renders to whatever size it is given (up to
        # 1080p). Asking for the Window type plus the two hints gets the full
        # set of decorations from the window manager.
        self.setWindowFlags(Qt.WindowType.Window
                            | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.setMinimumSize(640, 720)
        self.resize(900, 1000)
        self.setStyleSheet("QDialog { background: #333333; } QLabel { color: white; }")

        self.model = None
        self.clock = SkyClock()
        self.viewstate = ViewState()
        self._renderer = None
        self._scrubbing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        self._where = QLabel("—")
        self._where.setStyleSheet("color:#00BFFF; font-weight:bold; font-size:14px;")
        root.addWidget(self._where)

        self._view = _SkyView(self)
        self._view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._view.setMinimumSize(360, 360)
        self._view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._view.setStyleSheet("background:#2B2B2B; border-radius:6px;")
        self._view.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
        self._view.setToolTip("Click a body for its numbers · scroll to zoom · "
                              "drag to pan · double-click to reset")
        root.addWidget(self._view, 1)

        # The identify card. A child of the panel so it floats over the sky in
        # the corner, rather than a dialog that would cover it or a docked strip
        # that would cost the sky its height.
        self._card = QLabel(self._view)
        self._card.setTextFormat(Qt.TextFormat.RichText)
        self._card.setStyleSheet(
            "QLabel { background: rgba(34,42,53,232); color: white;"
            " border: 1px solid #00BFFF; border-radius: 7px; padding: 9px 12px;"
            " font-size: 12px; }")
        self._card.hide()

        self._clocklab = QLabel("—")
        self._clocklab.setStyleSheet("color:white; font-size:15px; font-weight:bold;")
        root.addWidget(self._clocklab)
        self._readlab = QLabel("—")
        self._readlab.setStyleSheet("color:#CFE8FF; font-size:12px;")
        self._readlab.setWordWrap(True)
        root.addWidget(self._readlab)

        # -- transport -----------------------------------------------------
        row = QHBoxLayout()
        row.setSpacing(8)
        self._play = QPushButton("⏸ Pause")
        self._play.setFixedWidth(96)
        self._play.clicked.connect(self._toggle_play)
        row.addWidget(self._play)

        row.addWidget(QLabel("Speed"))
        self._rate = QComboBox()
        for label, _rate, _fps, _tol in RATES:
            self._rate.addItem(label)
        self._rate.setFixedWidth(120)
        self._rate.currentIndexChanged.connect(self._on_rate)
        row.addWidget(self._rate)

        now_b = QPushButton("⏺ Now")
        now_b.setFixedWidth(84)
        now_b.clicked.connect(self._on_now)
        row.addWidget(now_b)

        row.addSpacing(18)
        fit_b = QPushButton("⤢ Fit")
        fit_b.setFixedWidth(76)
        fit_b.setToolTip("Back to the automatic framing for this day. "
                         "Scroll to zoom, drag to pan, double-click to reset.")
        fit_b.clicked.connect(self.on_reset_view)
        row.addWidget(fit_b)
        self._zoomlab = QLabel("")
        self._zoomlab.setStyleSheet("color:#CFE8FF; font-size:12px;")
        row.addWidget(self._zoomlab)

        row.addStretch(1)
        root.addLayout(row)

        # -- scrub ---------------------------------------------------------
        srow = QHBoxLayout()
        srow.setSpacing(8)
        srow.addWidget(QLabel(f"−{SCRUB_HOURS:.0f}h"))
        self._scrub = QSlider(Qt.Orientation.Horizontal)
        self._scrub.setRange(-int(SCRUB_HOURS * 60), int(SCRUB_HOURS * 60))   # minutes
        self._scrub.setValue(0)
        self._scrub.sliderPressed.connect(self._scrub_start)
        self._scrub.sliderReleased.connect(self._scrub_end)
        self._scrub.valueChanged.connect(self._on_scrub)
        srow.addWidget(self._scrub, 1)
        srow.addWidget(QLabel(f"+{SCRUB_HOURS:.0f}h"))
        root.addLayout(srow)

        # The slider's own position has to follow the clock while it runs, or it
        # sits at zero telling a lie about where the sky is.
        self._stage = "—"
        self._selected = None
        self._card_at = 0.0
        self._tick = QTimer(self)
        self._tick.setInterval(250)
        self._tick.timeout.connect(self._tick_ui)
        self._tick.start()

    # -- lifecycle ---------------------------------------------------------
    def start(self, location):
        """Point the window at a location and (re)start the render thread."""
        self._stop_renderer()
        self.model = SkyModel(location)
        self.clock.reset_to_now()
        self._rate.setCurrentIndex(0)
        self._play.setText("⏸ Pause")
        self._scrub.blockSignals(True)
        self._scrub.setValue(0)
        self._scrub.blockSignals(False)
        self._where.setText(f"{self.model.label}   ·   {self.model.tzname}")
        self._card.hide()
        self._selected = None
        self.viewstate = ViewState()
        self._renderer = _Renderer(self.model, self.clock, self.viewstate, self)
        self._renderer.target_fps = RATES[0][2]
        self._renderer.bg_tolerance = RATES[0][3]
        self._renderer.sig_frame.connect(self._on_frame)
        self._renderer.sig_selected.connect(self._on_selected)
        self._renderer.sig_error.connect(
            lambda m: self._readlab.setText(f"frame error: {m}"))
        self._renderer.resize(self._view.width(), self._view.height())
        self._renderer.start()

    def _stop_renderer(self):
        r, self._renderer = self._renderer, None
        if r is None:
            return
        r.stop()
        if r.wait(STOP_WAIT_MS):
            return
        # Still inside a frame: a cold background on a slow machine outlasts
        # any wait worth freezing a closing window for. The thread used to be
        # dropped here regardless, and Qt aborts the whole process when a
        # running QThread is destroyed ("QThread: Destroyed while thread is
        # still running", exit 134). It cannot be interrupted mid-draw, so it is
        # cut loose from the window instead and kept alive until it returns.
        for sig in (r.sig_frame, r.sig_selected, r.sig_error):
            try:
                sig.disconnect()
            except TypeError:
                pass
        r.setParent(None)
        _LINGERING.append(r)
        r.finished.connect(lambda r=r: _forget(r))

    def closeEvent(self, ev):
        self._stop_renderer()
        super().closeEvent(ev)

    def changeEvent(self, ev):
        """Stop drawing while minimized.

        The render thread has no idea whether anyone can see it, and a minimized
        window redrawing the sky is a core spent on a picture nobody is looking
        at. The clock is untouched, so nothing pauses in the sky itself — on
        restore the panel comes back at the correct instant rather than resuming
        from where it was hidden.
        """
        if ev.type() == QEvent.Type.WindowStateChange and self._renderer is not None:
            self._renderer.set_suspended(self.isMinimized())
        super().changeEvent(ev)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._card.isVisible():
            self._place_card()
        if self._renderer is not None:
            self._renderer.resize(self._view.width(), self._view.height())

    # -- slots -------------------------------------------------------------
    def _on_frame(self, img, readout, view, cx, cy):
        self._view.show_frame(QPixmap.fromImage(img), (cx, cy))
        self._stage = readout['stage']
        self._zoomlab.setText(f"zoom ×{ZOOM_OUT_LIMIT / max(view, 1e-6):.1f}")
        self._readlab.setText(
            f"{readout['sun']}    {readout['moon']}  ({readout['phase']})"
            f"    Planets up: {readout['up']}")

    def bodies_now(self):
        """Everything nameable in the sky at the instant on screen.

        Recomputed per click rather than cached with the frame: it costs about a
        millisecond, and a cache would have to be invalidated on every tick of a
        clock that is always running.
        """
        if self.model is None:
            return []
        when = self.clock.now()
        try:
            return self.model.readouts(when, self.model.frame(when))
        except Exception:
            return []

    def show_body(self, body):
        """Put a body's numbers on the card, or take the card away."""
        if not body:
            self._card.hide()
            self._selected = None
            if self._renderer is not None:
                self._renderer.selected_title = None
            return
        self._selected = body["title"]
        if self._renderer is not None:
            self._renderer.selected_title = body["title"]
        self._render_card(body, force=True)
        self._card.show()
        self._card.raise_()

    def _render_card(self, body, force=False):
        """Draw the card for `body`. Called on the click and then again as the
        renderer re-finds the body each frame, so the numbers stay live while
        the sky turns — throttled, because the deep half walks ephem's
        rising/setting solve and none of that changes second to second."""
        now = time.monotonic()
        if not force and (now - self._card_at) < 1.0:
            return
        self._card_at = now
        base = "<br>".join(str(l) for l in body.get("lines", []))
        try:
            extra = body_detail(self.model, self.clock.now(), body)
        except Exception:
            extra = []
        rule = ("<div style='border-top:1px solid #3a4a63; margin:5px 0'></div>"
                if extra else "")
        self._card.setText(
            f"<b style='color:{body.get('color', '#00BFFF')}; font-size:14px'>"
            f"{body['title']}</b><br>"
            f"<span style='color:#CFE8FF'>{base}</span>{rule}"
            f"<span style='color:#9FB2D6'>{'<br>'.join(extra)}</span>")
        self._card.adjustSize()
        self._place_card()

    def _on_selected(self, body):
        if self._selected and body.get("title") == self._selected \
                and not self._card.isHidden():
            self._render_card(body)

    def _place_card(self):
        """Top-right of the panel, clear of the legend in the bottom-left."""
        m = 14
        self._card.move(max(m, self._view.width() - self._card.width() - m), m)

    def view_changed(self):
        """A zoom or a pan happened: wake the renderer so it repaints now.

        The background cache keys on the view, so this rebuilds rather than
        restoring — which is correct, since a different view is a different
        picture and not a stale one.
        """
        if self._renderer is not None:
            self._renderer.wake()

    def on_reset_view(self):
        """Back to the automatic framing for the day being shown."""
        self._card.hide()
        if self.model is not None:
            self.viewstate.fit(self.model.frame(self.clock.now()))
            self.view_changed()

    def _toggle_play(self):
        self.clock.set_paused(not self.clock.paused)
        self._play.setText("▶ Play" if self.clock.paused else "⏸ Pause")

    def _on_rate(self, idx):
        self.clock.set_rate(RATES[idx][1])
        if self._renderer is not None:
            self._renderer.target_fps = RATES[idx][2]
            self._renderer.bg_tolerance = RATES[idx][3]
        if self.clock.paused:
            self._toggle_play()

    def _on_now(self):
        self.clock.reset_to_now()
        self._rate.setCurrentIndex(0)
        self._play.setText("⏸ Pause")
        self._scrub.blockSignals(True)
        self._scrub.setValue(0)
        self._scrub.blockSignals(False)

    def _scrub_start(self):
        self._scrubbing = True

    def _scrub_end(self):
        self._scrubbing = False
        self.clock.release()

    def _on_scrub(self, minutes):
        if self._scrubbing:
            self.clock.scrub(minutes * 60.0)

    def _tick_ui(self):
        """Clock and slider, off the UI timer.

        Deliberately not driven by finished frames: at real time the sky is
        redrawn every two seconds, and a clock that only advanced when a frame
        landed would stutter visibly while telling the truth badly.
        """
        if self.model is None:
            return
        now = self.clock.now()
        self._clocklab.setText(
            f"{now.astimezone(self.model.tz).strftime('%Y-%m-%d %H:%M:%S')}  "
            f"{self.model.tzname}   ·   {now.strftime('%H:%M:%SZ')}"
            f"   ·   {self._stage}")
        if self._scrubbing:
            return
        mins = int(round(self.clock.seconds_from_now() / 60.0))
        lo, hi = self._scrub.minimum(), self._scrub.maximum()
        self._scrub.blockSignals(True)
        self._scrub.setValue(max(lo, min(hi, mins)))
        self._scrub.blockSignals(False)


def show_live_sky(location, parent=None, window=None):
    """Open (or reuse) the Live Sky window on `location`. Returns the window."""
    win = window if window is not None else LiveSkyWindow(parent)
    win.start(location)
    win.show()
    win.raise_()
    win.activateWindow()
    return win

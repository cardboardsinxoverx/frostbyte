#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Shared furniture for the FrostByte meteogram family.

obs_meteogram.py (METAR history) and forecast_meteogram.py (NWS gridded point
forecast) draw the same six-panel stack from different data, so everything that
is about the *chart* rather than the *data* lives here and is called identically
from both:

  * caption legends that sit in the gutter ABOVE a panel instead of on the data
  * night / civil-twilight shading driven by the point's own solar elevation
  * a time axis whose tick density follows the span, labelled in local time
    with a UTC row underneath and the date folded into the midnight tick
  * observation-gap detection, line breaking, and gap marking
  * twin-axis overlays (wind speed in knots, running precipitation total)
  * freezing reference line and max/min callouts

Everything is guarded: chrome must never be what takes a product down.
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

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import matplotlib.dates as mdates
from matplotlib.ticker import FuncFormatter
import fb_softfail            # records a layer this file draws but loses

# Solar elevation for the night shading comes from the shared icon module (the
# same NOAA low-precision solution that picks day vs night artwork), so the
# shading and the symbols can never disagree about when the sun set.
try:
    import fb_wxicons
except Exception:                                        # noqa: BLE001
    fb_wxicons = None

GLASS_ACCENT = '#00BFFF'
GLASS_FILL = '#222A35'

# Night is dark navy rather than black: the panels are already near-black, so a
# black overlay would read as a rendering fault instead of as nighttime.
NIGHT_COLOR = '#050914'
TWILIGHT_COLOR = '#0F1830'


# ====================================================================
# TIME ZONE
# ====================================================================
def local_tz(lat, lon):
    """tzinfo for a point. Falls back to UTC when timezonefinder isn't
    installed or the point is over open ocean (no zone polygon)."""
    try:
        from timezonefinder import TimezoneFinder
        from zoneinfo import ZoneInfo
        name = TimezoneFinder().timezone_at(lat=float(lat), lng=float(lon))
        if name:
            return ZoneInfo(name)
    except Exception:                                    # noqa: BLE001
        pass
    return timezone.utc


def tz_label(tz, when=None):
    """Short zone name for an axis label ('EDT', 'UTC')."""
    try:
        when = when or datetime.now(timezone.utc)
        return when.astimezone(tz).strftime('%Z') or 'UTC'
    except Exception:                                    # noqa: BLE001
        return 'UTC'


def _as_utc(t):
    """Anything datetime-ish -> tz-aware UTC datetime."""
    if isinstance(t, pd.Timestamp):
        t = t.to_pydatetime()
    if t.tzinfo is None:
        return t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc)


# ====================================================================
# TWO-TONE TEXT
# ====================================================================
# Words in the chart's accent, numbers in white. Matplotlib paints a Text in a
# single colour, so a line that mixes the two -- "Max 89.0 °F" -- has to be
# rebuilt out of one TextArea per run of characters and packed back together.
def _text_runs(text):
    """[(chunk, is_word), ...] -- letters in one bucket, digits and punctuation
    in the other. 'Max 89.0' -> [('Max', True), (' 89.0', False)]."""
    runs = []
    for ch in text:
        word = ch.isalpha()
        if runs and runs[-1][1] is word:
            runs[-1][0] += ch
        else:
            runs.append([ch, word])
    # A unit glued to a degree sign goes back to the number it belongs to:
    # splitting '89.0 °F' hands the F to the word colour and strands the
    # degree sign on the far side of a colour change.
    merged = []
    for chunk, word in runs:
        if (word and len(chunk) == 1 and merged and not merged[-1][1]
                and merged[-1][0].endswith('°')):
            merged[-1][0] += chunk
            continue
        merged.append([chunk, word])
    return [(chunk, word) for chunk, word in merged]


# The temperature panel's traces, keyed by the label its summary line leads
# with, so a figure in the summary box can be painted the colour of the line it
# was read off.
TRACE_COLORS = {
    'Temperature': '#FF6B6B',
    'Dewpoint': '#6BCB77',
    'Wet Bulb': '#4D96FF',
    'Heat Index': '#C780FA',
    'Wind Chill': 'cyan',
}


def two_tone_block(text, *, word_color=GLASS_ACCENT, number_color='white',
                   fontsize=11, weight='bold', text_outline=None,
                   linesep=None, number_colors=None):
    """A packed offsetbox for a block of text, one row per line, each row split
    into its accent and white runs. Blank lines are dropped: they'd pack as
    empty rows and pad the block out past what the text needs.

    `number_colors` overrides the number colour per line, keyed on whatever the
    line leads with up to its first colon -- that's how the temperature block's
    figures end up in their own trace colours.
    """
    from matplotlib.offsetbox import HPacker, TextArea, VPacker
    props = dict(fontsize=fontsize, fontweight=weight,
                 path_effects=text_outline)
    rows = []
    for line in text.split('\n'):
        if not line.strip():
            continue
        figures = (number_colors or {}).get(line.split(':', 1)[0].strip(),
                                            number_color)
        rows.append(HPacker(pad=0, sep=0, align='baseline', children=[
            TextArea(chunk, textprops={
                **props, 'color': word_color if word else figures})
            for chunk, word in _text_runs(line)]))
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    return VPacker(children=rows, align='center', pad=0,
                   sep=fontsize * 0.30 if linesep is None else linesep)


# ====================================================================
# CAPTION LEGENDS
# ====================================================================
def legend_text_color(label, *, accent=GLASS_ACCENT, number_color='white'):
    """Accent for a worded entry, white for one carrying a number.

    Matplotlib paints a legend entry as a single Text, so the colour has to be
    decided for the whole label: any digit in it and the entry stays white,
    which keeps a number reading as a number rather than as chrome.
    """
    return number_color if any(ch.isdigit() for ch in label) else accent


def caption_legend(ax, handles=None, labels=None, *, ncol=None, fontsize=9,
                   accent=GLASS_ACCENT, fill=GLASS_FILL, text_outline=None,
                   y=1.09, loc='lower left', x=0.0):
    """A single-row frosted legend parked in the gutter above `ax`.

    The panels are stacked tight and every series in this family starts at the
    left edge, so an in-axes legend -- at any corner -- lands on data. Anchoring
    the box just outside the top of the axes puts it in space that was empty
    anyway and costs no plot width.

    `y` must out-run the frame chrome: the frosted box's round-pad and border
    extend ~7 px below the anchored layout box, so an anchor a mere 2% above a
    meteogram-height panel lands the frame ON the panel rim. 1.09 leaves clear
    daylight at this family's panel heights; shorter axes need more (the
    offset is an axes fraction, the chrome is fixed points).

    Panels with one series should skip this entirely: the y label already names
    the trace, and a one-entry legend is pure furniture.
    """
    try:
        if handles is None:
            handles, labels = ax.get_legend_handles_labels()
        if not handles:
            return None
        leg = ax.legend(handles, labels, loc=loc, bbox_to_anchor=(x, y),
                        ncol=ncol or len(handles), fontsize=fontsize,
                        frameon=True, borderaxespad=0.0, borderpad=0.35,
                        handlelength=1.7, handletextpad=0.5,
                        columnspacing=1.5, labelspacing=0.3)
        fr = leg.get_frame()
        fr.set_facecolor(fill)
        fr.set_edgecolor(accent)
        fr.set_alpha(0.88)
        fr.set_linewidth(1.6)
        try:
            fr.set_boxstyle("round,pad=0.3,rounding_size=0.05")
        except Exception:                                # noqa: BLE001
            pass
        for text in leg.get_texts():
            text.set_color(legend_text_color(text.get_text(), accent=accent))
            text.set_fontweight('bold')
            if text_outline:
                text.set_path_effects(text_outline)
        return leg
    except Exception:                                    # noqa: BLE001
        return None


# ====================================================================
# NIGHT SHADING
# ====================================================================
def _runs(values, mask):
    """[(start, end), ...] for each contiguous True run in `mask`."""
    out = []
    start = None
    for i, flag in enumerate(mask):
        if flag and start is None:
            start = values[i]
        elif not flag and start is not None:
            out.append((start, values[i]))
            start = None
    if start is not None:
        out.append((start, values[-1]))
    return out


def shade_night(axes, t0, t1, lat, lon, *, step_min=10, zorder=0.1,
                night_alpha=0.55, twilight_alpha=0.32):
    """Shade night and civil twilight across every panel.

    Sampled from the point's own solar elevation rather than from clock hours,
    so the bands are right at any latitude and season -- including polar days
    and nights, where the loop simply produces one span or none.

    Returns the number of shaded spans (0 if the solar module is unavailable).
    """
    if fb_wxicons is None or lat is None or lon is None:
        return 0
    try:
        t0, t1 = _as_utc(t0), _as_utc(t1)
        minutes = (t1 - t0).total_seconds() / 60.0
        if minutes <= 0:
            return 0
        n = int(minutes // step_min) + 2
        times = [t0 + timedelta(minutes=step_min * i) for i in range(n)]
        nums = [mdates.date2num(t) for t in times]
        elev = np.array([fb_wxicons.solar_elevation(lat, lon, t) for t in times])

        drawn = 0
        # Twilight first, night painted over it: the overlap then reads as one
        # graded band from dusk to full dark instead of two competing tints.
        for threshold, color, alpha in ((-0.833, TWILIGHT_COLOR, twilight_alpha),
                                        (-6.0, NIGHT_COLOR, night_alpha)):
            for a, b in _runs(nums, elev < threshold):
                for ax in axes:
                    ax.axvspan(a, b, color=color, alpha=alpha, lw=0,
                               zorder=zorder)
                drawn += 1
        return drawn
    except Exception:                                    # noqa: BLE001
        return 0


# ====================================================================
# TIME AXIS
# ====================================================================
# (span in hours, major interval h, minor interval min). First row whose span
# covers the chart wins; the last row catches everything longer.
_TICK_STEPS = [
    (8, 1, 15),
    (18, 2, 30),
    (36, 3, 60),
    (72, 6, 120),
    (120, 12, 180),
    (216, 12, 360),
    (None, 24, 360),
]


def _pick_steps(span_h):
    for limit, major, minor in _TICK_STEPS:
        if limit is None or span_h <= limit:
            return major, minor
    return 24, 360


def _hour_label(d, use_utc):
    if use_utc:
        return f"{d.hour:02d}Z"
    hour = d.hour % 12 or 12
    return f"{hour}{'am' if d.hour < 12 else 'pm'}"


def time_axis(axes, t0, t1, *, tz=None, accent=GLASS_ACCENT, text_outline=None,
              fontsize=8.5, utc_row_ax=None, utc_row_offset=-0.46,
              day_line_color='#7FD8FF', xlabel_ax=None):
    """Adaptive, date-aware time axis for the whole panel stack.

    A fixed 12-hourly tick was unreadable at six hours back and a solid wall of
    labels at seven days, so the interval follows the span. Labels are local
    time (that's how a reader thinks about a point forecast) with the date
    folded into the midnight tick, and the UTC row under the bottom panel keeps
    the chart usable for operational work.

    Returns the (major, minor) hour intervals actually used.
    """
    tz = tz or timezone.utc
    use_utc = tz is timezone.utc or tz_label(tz) == 'UTC'
    try:
        t0, t1 = _as_utc(t0), _as_utc(t1)
        span_h = max(1.0, (t1 - t0).total_seconds() / 3600.0)
    except Exception:                                    # noqa: BLE001
        return 12, 180
    major, minor = _pick_steps(span_h)

    def _fmt(x, pos=None):
        d = mdates.num2date(x, tz=tz)
        if d.hour == 0 and d.minute == 0:
            # The one tick a day that can carry the date for free.
            return f"{_hour_label(d, use_utc)}\n{d.strftime('%a')} {d.day}"
        return _hour_label(d, use_utc)

    for ax in axes:
        ax.xaxis.set_major_locator(
            mdates.HourLocator(byhour=range(0, 24, major), tz=tz))
        if minor >= 60:
            ax.xaxis.set_minor_locator(
                mdates.HourLocator(byhour=range(0, 24, max(1, minor // 60)), tz=tz))
        else:
            ax.xaxis.set_minor_locator(
                mdates.MinuteLocator(byminute=range(0, 60, minor), tz=tz))
        ax.xaxis.set_major_formatter(FuncFormatter(_fmt))
        ax.tick_params(axis='x', labelbottom=True, colors='white')
        for label in ax.get_xticklabels():
            label.set_rotation(0)
            label.set_ha('center')
            label.set_fontsize(fontsize)
            label.set_fontweight('bold')
            if text_outline:
                label.set_path_effects(text_outline)

    # Day boundaries, so a reader can count days without reading a tick.
    for boundary in _day_boundaries(t0, t1, tz):
        for ax in axes:
            ax.axvline(boundary, color=day_line_color, alpha=0.35,
                       linewidth=1.2, zorder=1.4)

    if utc_row_ax is not None and not use_utc:
        _utc_row(utc_row_ax, major, offset=utc_row_offset, accent=accent,
                 text_outline=text_outline, fontsize=fontsize)

    if xlabel_ax is not None:
        # No position, no zone: the axis is already UTC and there is no second
        # row, so don't call it "local".
        xlabel_ax.set_xlabel('Time (UTC)' if use_utc
                             else f"Local time ({tz_label(tz)})",
                             color=accent, weight='bold', fontsize=10,
                             path_effects=text_outline, labelpad=6)
    return major, minor


def _day_boundaries(t0, t1, tz):
    """date2num of every local midnight strictly inside the window."""
    out = []
    try:
        cur = t0.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        cur += timedelta(days=1)
        while cur < t1.astimezone(tz):
            out.append(mdates.date2num(cur))
            cur += timedelta(days=1)
    except Exception:                                    # noqa: BLE001
        pass
    return out


def _utc_row(ax, major, *, offset, accent, text_outline, fontsize):
    """A second, UTC-labelled time row hung below the bottom panel."""
    try:
        sec = ax.secondary_xaxis(offset)
        sec.xaxis.set_major_locator(
            mdates.HourLocator(byhour=range(0, 24, major), tz=timezone.utc))
        sec.xaxis.set_major_formatter(FuncFormatter(
            lambda x, pos=None: mdates.num2date(x, tz=timezone.utc).strftime('%d/%HZ')))
        # No axis label: the Z suffix already says UTC, and a label here would
        # be pushed down into the summary row.
        sec.tick_params(axis='x', colors='white', labelsize=fontsize)
        for label in sec.get_xticklabels():
            label.set_fontweight('bold')
            if text_outline:
                label.set_path_effects(text_outline)
        for spine in sec.spines.values():
            spine.set_color(accent)
            spine.set_linewidth(1.4)
        return sec
    except Exception:                                    # noqa: BLE001
        return None


# ====================================================================
# DATA GAPS
# ====================================================================
def find_gaps(times, *, floor_h=1.5, factor=3.0):
    """[(start, end), ...] for every hole in a time series.

    A station that goes down for six hours used to be drawn as a straight line
    between the observations either side of the outage -- data the station never
    reported. Threshold is whichever is larger: `floor_h`, or `factor` times the
    series' own median spacing (so a 20-minute special-report station isn't
    accused of a gap every hour).
    """
    try:
        t = pd.to_datetime(pd.Series(list(times))).sort_values()
        if len(t) < 3:
            return []
        dt = t.diff().dt.total_seconds() / 3600.0
        median = float(dt.median())
        if not np.isfinite(median) or median <= 0:
            return []
        threshold = max(floor_h, factor * median)
        out = []
        prev = None
        for stamp, step in zip(t, dt):
            if prev is not None and np.isfinite(step) and step > threshold:
                out.append((prev, stamp))
            prev = stamp
        return out
    except Exception:                                    # noqa: BLE001
        return []


def break_gaps(df, time_col='time', *, floor_h=1.5, factor=3.0):
    """Copy of `df` with an all-NaN row dropped into each gap.

    Feed this to the *line* panels only. The scatter, bar and symbol panels want
    the untouched frame -- a NaN row would confuse the per-row weather-code and
    icon logic, which reads non-numeric columns.
    """
    try:
        gaps = find_gaps(df[time_col], floor_h=floor_h, factor=factor)
        if not gaps:
            return df
        rows = []
        for a, b in gaps:
            row = {c: np.nan for c in df.columns}
            row[time_col] = a + (b - a) / 2
            rows.append(row)
        out = pd.concat([df, pd.DataFrame(rows)], ignore_index=True)
        return out.sort_values(time_col).reset_index(drop=True)
    except Exception:                                    # noqa: BLE001
        return df


def mark_gaps(axes, gaps, *, label_ax=None, color='#8899AA', alpha=0.22,
              text_outline=None, zorder=0.9):
    """Hatch the outage windows so the break in the trace reads as missing data
    rather than as a plotting bug."""
    try:
        for a, b in gaps or []:
            a_num, b_num = mdates.date2num(a), mdates.date2num(b)
            for ax in axes:
                ax.axvspan(a_num, b_num, color=color, alpha=alpha, lw=0,
                           hatch='///', zorder=zorder)
            if label_ax is not None:
                label_ax.text((a_num + b_num) / 2, 0.5, 'no obs',
                              transform=label_ax.get_xaxis_transform(),
                              rotation=90, ha='center', va='center',
                              color='white', fontsize=8, weight='bold',
                              path_effects=text_outline, zorder=zorder + 0.1)
    except Exception:                                    # noqa: BLE001
        pass


# ====================================================================
# PANEL OVERLAYS
# ====================================================================
def _style_twin(ax, accent, text_outline, label):
    # Accent, not the trace colour: the right-hand ylabel is naming an axis,
    # same job as the left-hand one, and it should read as the same furniture.
    ax.set_ylabel(label, color=accent, weight='bold', fontsize=10,
                  path_effects=text_outline)
    ax.tick_params(axis='y', colors='white', labelsize=9)
    for label_obj in ax.get_yticklabels():
        label_obj.set_fontweight('bold')
        if text_outline:
            label_obj.set_path_effects(text_outline)
    ax.grid(False)
    for spine in ax.spines.values():
        spine.set_color(accent)
        spine.set_linewidth(2.0)


def _peak_callout(twin, times, values, idx, text, color, text_outline, dy):
    """Dot + label the peak of a wind trace.

    Call this only once the twin's ylim is final: a peak sitting near the top of
    the panel gets its label flipped underneath, or it would be thrown into the
    caption legend above the axes.
    """
    try:
        t, v = list(times)[idx], values[idx]
        lo, hi = twin.get_ylim()
        if hi > lo and (v - lo) / (hi - lo) > 0.82:
            dy = -abs(dy)
        twin.scatter([t], [v], s=48, facecolor=color,
                     edgecolor='black', linewidth=1.0, zorder=6)
        twin.annotate(text, xy=(t, v), xytext=(0, dy),
                      textcoords='offset points', ha='center',
                      va='bottom' if dy > 0 else 'top', color=color,
                      fontsize=10, weight='bold', path_effects=text_outline,
                      zorder=7)
    except Exception:                                    # noqa: BLE001
        fb_softfail.note_current('markers (peak callout)')


def speed_axis(ax, times, sustained, gusts=None, *, accent=GLASS_ACCENT,
               text_outline=None, speed_color='#FFFFFF', gust_color='#FFC44D',
               label='Speed (kt)', annotate_peaks=True):
    """Sustained-wind (and gust) trace on a twin axis over the direction panel.

    The direction dots are colour-coded by speed, which is a fast read but not a
    quantitative one -- you cannot recover 23 kt from a turbo hue. The twin axis
    puts the number back without giving up the direction encoding.

    The two peaks get a number on the trace ("30" sustained, "G48" gust). The
    highest wind of the period is the one figure a reader always goes looking
    for, and reading it off an axis on the far side of the panel is exactly the
    kind of thing a chart should do for them.
    """
    try:
        twin = ax.twinx()
        # Above the parent, or the direction dots bury the traces and their peak
        # callouts. The twin's own patch is invisible, so nothing is hidden --
        # the thin lines and labels simply ride over the dots.
        twin.set_zorder(ax.get_zorder() + 1)
        twin.patch.set_visible(False)
        twin.plot(times, sustained, color=speed_color, linewidth=2.0,
                  zorder=4, label='Sustained (kt)')
        s = np.asarray(pd.to_numeric(pd.Series(sustained), errors='coerce'),
                       dtype=float)
        g = None
        if gusts is not None:
            g = np.asarray(pd.to_numeric(pd.Series(gusts), errors='coerce'),
                           dtype=float)
            # A gust at or below the sustained wind isn't a gust -- the NWS grid
            # zero-fills the field, and drawing that as a line to the floor
            # would read as the wind dying.
            g = np.where(np.isfinite(g) & (g > s), g, np.nan)
            if np.isfinite(g).any():
                twin.plot(times, g, color=gust_color, linewidth=1.8,
                          linestyle='--', zorder=4, label='Gust (kt)')
                twin.fill_between(times, s, g, where=np.isfinite(g),
                                  color=gust_color, alpha=0.14, lw=0, zorder=3)
            else:
                g = None

        top = np.nanmax(np.concatenate(
            [s, g if g is not None else s])) if np.isfinite(s).any() else np.nan
        if np.isfinite(top):
            # Only just enough headroom: the legend is outside the axes now, and
            # a lone convective gust shouldn't squash the sustained trace flat
            # against the floor for the rest of the chart.
            twin.set_ylim(0, max(10.0, float(top) * 1.12))

        # Peaks last -- the callouts need the final ylim to decide whether a
        # label fits above its point or has to hang below it.
        if annotate_peaks:
            if g is not None:
                i = int(np.nanargmax(g))
                _peak_callout(twin, times, g, i, f"G{g[i]:.0f}",
                              gust_color, text_outline, 11)
            if np.isfinite(s).any():
                i = int(np.nanargmax(s))
                # Below the point: the gust callout sits above, and on a squall
                # the two peaks land on the same observation.
                _peak_callout(twin, times, s, i, f"{s[i]:.0f}",
                              speed_color, text_outline, -12)
        _style_twin(twin, accent, text_outline, label)
        return twin
    except Exception:                                    # noqa: BLE001
        return None


def accumulation_axis(ax, times, amounts, *, accent=GLASS_ACCENT,
                      text_outline=None, color='#FFFFFF',
                      label='Accum (in)', annotate=True):
    """Running precipitation total as a step line on a twin axis.

    Hourly bars answer 'how hard'; only the accumulation answers 'how much so
    far', which is the question a storm total is actually about.
    """
    try:
        vals = np.asarray(pd.to_numeric(pd.Series(amounts), errors='coerce'),
                          dtype=float)
        vals = np.nan_to_num(vals, nan=0.0)
        if vals.size == 0 or not np.isfinite(vals).any() or vals.sum() <= 0:
            return None, 0.0
        total = float(vals.sum())
        cumulative = np.cumsum(vals)
        twin = ax.twinx()
        twin.plot(times, cumulative, color=color, linewidth=2.2,
                  drawstyle='steps-post', zorder=4)
        twin.set_ylim(0, max(0.05, total * 1.35))
        _style_twin(twin, accent, text_outline, label)
        if annotate:
            t_last = list(times)[-1]
            twin.annotate(f"{total:.2f}\"",
                          xy=(mdates.date2num(pd.Timestamp(t_last).to_pydatetime()
                                              if not isinstance(t_last, float)
                                              else t_last), total),
                          xytext=(-6, 8), textcoords='offset points',
                          ha='right', va='bottom', color=color, fontsize=10,
                          weight='bold', path_effects=text_outline, zorder=6)
        return twin, total
    except Exception:                                    # noqa: BLE001
        return None, 0.0


def freezing_line(ax, *, value=32.0, color='#9FE8FF', text_outline=None,
                  label='32 °F'):
    """Freezing reference on a temperature panel -- the single most consequential
    threshold on the chart, and previously something you had to read off the
    y ticks."""
    try:
        ax.axhline(value, color=color, linewidth=1.5, linestyle=(0, (6, 4)),
                   alpha=0.85, zorder=1.6)
        ax.annotate(label, xy=(1.0, value), xycoords=ax.get_yaxis_transform(),
                    xytext=(-4, 3), textcoords='offset points',
                    ha='right', va='bottom', color=color, fontsize=9,
                    weight='bold', path_effects=text_outline, zorder=6)
    except Exception:                                    # noqa: BLE001
        pass


def _dodge_callout(ax, t, value, dy):
    """Push a callout further off its point until it clears the ones already
    placed on this panel.

    Coincident extremes are the norm, not the exception: at saturation the
    temperature, wet bulb and dewpoint minima are the same reading at the same
    hour, and stacked labels there are worse than either one alone.
    """
    try:
        scale = 72.0 / ax.figure.dpi          # display px -> points
        x_pt, y_pt = ax.transData.transform(
            (mdates.date2num(t), float(value))) * scale
        placed = getattr(ax, '_fb_callout_anchors', None)
        if placed is None:
            placed = ax._fb_callout_anchors = []
        for _ in range(4):
            if not any(abs(px - x_pt) < 34.0
                       and abs((py + pdy) - (y_pt + dy)) < 13.0
                       for px, py, pdy in placed):
                break
            dy += 13.0 if dy > 0 else -13.0
        placed.append((x_pt, y_pt, dy))
    except Exception:                                    # noqa: BLE001
        pass
    return dy


def annotate_extremes(ax, times, values, *, color='#FF6B6B', fmt='{:.0f}°',
                      text_outline=None, marker_size=55):
    """Dot and label the high and low of a trace, so the two numbers a reader
    always looks for don't have to be eyeballed off the grid.

    The label carries the trace's own colour, same as the dot: on a panel
    running five traces, a white number leaves the reader guessing which one it
    belongs to. The black stroke keeps it legible over the dark panel.

    Call these in the order you want them stacked -- a callout that would land
    on one already placed is pushed further off its point."""
    try:
        t = pd.Series(list(times))
        v = pd.to_numeric(pd.Series(list(values)), errors='coerce')
        keep = v.notna()
        if keep.sum() < 2:
            return
        t, v = t[keep].reset_index(drop=True), v[keep].reset_index(drop=True)
        for idx, dy, va in ((int(v.idxmax()), 11, 'bottom'),
                            (int(v.idxmin()), -11, 'top')):
            ax.scatter([t[idx]], [v[idx]], s=marker_size, facecolor=color,
                       edgecolor='white', linewidth=1.2, zorder=6)
            dy = _dodge_callout(ax, t[idx], v[idx], dy)
            ax.annotate(fmt.format(v[idx]), xy=(t[idx], v[idx]),
                        xytext=(0, dy), textcoords='offset points',
                        ha='center', va=va, color=color, fontsize=10,
                        weight='bold', path_effects=text_outline, zorder=7)
    except Exception:                                    # noqa: BLE001
        fb_softfail.note_current('markers (annotate extremes)')


def twilight_ribbon(ax, t0, t1, lat, lon, *, alpha=0.9, zorder=0.05):
    """Paint the Sky & Weather ribbon's background as the sky itself: a
    horizontal gradient keyed to solar altitude, astro.py's twilight logic
    (altitude-anchored stops, linearly interpolated) with a palette strong
    enough to read as a strip -- steel-blue day, amber horizon light, the
    violet blue hour, deep night. The caller should leave the ribbon out of
    shade_night: this replaces it there. Returns the column count (0 = drew
    nothing; missing fb_wxicons or matplotlib trouble never raises)."""
    try:
        if fb_wxicons is None:
            return 0
        import matplotlib.colors as mcolors
        import matplotlib.dates as mdates
        stops = [(10.0, '#33506E'),   # day: muted steel-blue sky
                 (0.0,  '#7A5240'),   # sun on the horizon: warm amber
                 (-6.0, '#3A3355'),   # civil -> nautical: the blue hour
                 (-12.0, '#141A33'),  # astronomical: deep indigo
                 (-18.0, '#0A0E1E')]  # night
        alts = [s[0] for s in stops]
        rgbs = np.array([mcolors.to_rgb(s[1]) for s in stops])

        def sky_rgb(alt):
            if alt >= alts[0]:
                return rgbs[0]
            if alt <= alts[-1]:
                return rgbs[-1]
            for (a0, c0), (a1, c1) in zip(zip(alts, rgbs), zip(alts[1:], rgbs[1:])):
                if a1 <= alt <= a0:
                    t = (alt - a0) / (a1 - a0)
                    return c0 + t * (c1 - c0)
            return rgbs[-1]

        t0 = _as_utc(t0)
        t1 = _as_utc(t1)
        span_min = max(10.0, (t1 - t0).total_seconds() / 60.0)
        n = int(span_min // 10) + 1
        cols = np.empty((1, n, 3))
        for i in range(n):
            when = t0 + timedelta(minutes=10 * i)
            cols[0, i] = sky_rgb(fb_wxicons.solar_elevation(lat, lon, when))
        ax.imshow(cols, aspect='auto', interpolation='bilinear', alpha=alpha,
                  extent=[mdates.date2num(t0), mdates.date2num(t1), 0.0, 1.0],
                  transform=ax.get_xaxis_transform(), zorder=zorder)
        return n
    except Exception:                                    # noqa: BLE001
        return 0


def astro_line(lat, lon, tz=None, when=None):
    """One summary line of sun/moon data for the point: next rise/set in
    local time, lunar phase and illumination -- the night-ops numbers on any
    military mission brief (NVG windows key off lunar illum). Same ephem
    approach and phase naming as astro.py's full product. Guarded: no ephem,
    no line -- never costs a meteogram. Returns the string or None."""
    try:
        import ephem
        from datetime import timezone as _tz
        when = when or datetime.now(_tz.utc)
        obs = ephem.Observer()
        obs.lat, obs.lon = str(lat), str(lon)
        obs.date = when
        sun, moon = ephem.Sun(), ephem.Moon()

        def _next(fn, body):
            try:
                return fn(body)
            except Exception:                            # noqa: BLE001
                return None                  # circumpolar: never rises / sets

        def _fmt(t):
            if t is None:
                return '--:--'
            dt = t.datetime().replace(tzinfo=_tz.utc)
            return (dt.astimezone(tz).strftime('%H:%M') if tz
                    else dt.strftime('%H:%MZ'))

        sr, ss = _next(obs.next_rising, sun), _next(obs.next_setting, sun)
        mr, ms = _next(obs.next_rising, moon), _next(obs.next_setting, moon)
        moon.compute(when)
        illum = float(moon.phase)
        later = ephem.Moon()
        later.compute(ephem.Date(obs.date + 0.25))       # six hours on
        waning = float(later.phase) < illum
        if illum < 2:
            name = 'New Moon'
        elif illum > 98:
            name = 'Full Moon'
        elif 45 <= illum <= 55:
            name = 'Last Quarter' if waning else 'First Quarter'
        else:
            side = 'Waning' if waning else 'Waxing'
            name = f'{side} Gibbous' if illum > 55 else f'{side} Crescent'
        return (f"Sun: rise {_fmt(sr)} / set {_fmt(ss)}  |  "
                f"Moon: rise {_fmt(mr)} / set {_fmt(ms)}  |  "
                f"{name} {illum:.0f}% illum")
    except Exception:                                    # noqa: BLE001
        return None


def summary_panel(ax, text, *, accent=GLASS_ACCENT, fill=GLASS_FILL,
                  text_outline=None, fontsize=11, number_colors=None):
    """Render the run summary into its own gridspec row.

    It used to hang off the bottom panel at a hard-coded ``transAxes`` offset,
    which collided with the tick labels whenever the block grew a heat-index or
    wind-chill line. Its own row can't collide with anything.

    Figures on a temperature line take their trace's colour by default, so the
    89 in the box and the 89 on the panel are visibly the same reading.
    """
    try:
        ax.set_facecolor('none')
        ax.set_xticks([])
        ax.set_yticks([])
        for spine in ax.spines.values():
            spine.set_visible(False)
        # Anchored to the FIGURE bottom, not the axes: the block is taller
        # than its row whenever it grows a line (heat index, astro data), and
        # the natural-extent save clips at the canvas edge -- so the bottom
        # rim pins just above that edge and the box grows upward only as far
        # as it needs, using the row and its gutter as headroom.
        #
        # Built as a packed box rather than one Text so the labels can carry
        # the accent while the figures they introduce keep a colour of their
        # own -- every line in here is a word and a number, and a wall of one
        # colour makes the reader hunt for the number.
        from matplotlib.offsetbox import AnnotationBbox
        box = two_tone_block(
            text, word_color=accent, fontsize=fontsize,
            text_outline=text_outline,
            number_colors=TRACE_COLORS if number_colors is None
            else number_colors)
        if box is None:
            return
        ab = AnnotationBbox(box, (0.5, 0.012), xycoords='figure fraction',
                            box_alignment=(0.5, 0.0), pad=0.6,
                            fontsize=fontsize, annotation_clip=False,
                            zorder=5)
        ab.patch.set_boxstyle('round,pad=0.6')
        ab.patch.set_facecolor(fill)
        ab.patch.set_edgecolor(accent)
        ab.patch.set_alpha(0.88)
        ab.patch.set_linewidth(2.0)
        ax.figure.add_artist(ab)
    except Exception:                                    # noqa: BLE001
        # Chrome must never take a product down: fall back to the plain block.
        try:
            ax.figure.text(0.5, 0.012, text, fontsize=fontsize,
                           ha='center', va='bottom', color='white',
                           weight='bold',
                           bbox=dict(boxstyle='round,pad=0.6', facecolor=fill,
                                     alpha=0.88, edgecolor=accent,
                                     linewidth=2.0),
                           path_effects=text_outline, zorder=5)
        except Exception:                                # noqa: BLE001
            pass

#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Nearest-active-TAF fetch and hourly decode for FrostByte products.

The impacts band stamps METAR/TAF weather codes on its strips; inside the TAF
valid window those codes should be the ones an actual forecaster issued, not a
synthesis. fetch_nearest_taf() pulls every TAF in a small box around the point
from aviationweather.gov, keeps the ones whose validity covers now, and decodes
the nearest into an hour-by-hour state map.

The decoder handles both civil and military formats (KMGE-style metric
visibility, QNH groups) and is deliberately forgiving: any token it does not
recognize is skipped, because a mangled TAF must degrade to "no code", never
take the product down. BECMG state is applied from the window start -- earlier
onset is the conservative read for hazard tagging.

Hourly state dict:
  wx       list of base significant-weather tokens ('-SHRA', 'BR', ...)
  ovl_wx   overlay tokens from TEMPO / PROBnn windows active that hour
  wind     sustained kt or None       gust    gust kt or None
  vis_sm   statute miles or None      vis_tok the raw vis token ('P6SM', '0800')
  cig_ft   lowest BKN/OVC/VV ceiling  cig_tok its raw token ('OVC006')
  llws     True when a WS group (low-level wind shear) is in effect
  ovl_vis_sm / ovl_vis_tok / ovl_cig_ft / ovl_cig_tok
           worst visibility / ceiling stated by any active overlay window
           (None when no overlay states them) -- a TEMPO 1/2SM FG must be able
           to out-restrict the prevailing group it rides on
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
import logging
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger(__name__)

# SH and TS in the final set as well as the descriptor set: VCSH and VCTS are
# complete codes with no phenomenon following the descriptor.
_WX_RE = re.compile(
    r'^(\+|-)?(VC)?(?:TS|SH|FZ|BL|DR|MI|BC|PR)*'
    r'(?:RA|SN|DZ|PL|SG|GR|GS|IC|UP|FG|BR|HZ|FU|VA|DU|SA|SQ|PO|FC|SS|DS|TS|SH)+$')
_WIND_RE = re.compile(r'^(VRB|\d{3})(\d{2,3})(?:G(\d{2,3}))?KT$')
_SKY_RE = re.compile(r'^(FEW|SCT|BKN|OVC|VV)(\d{3})(?:CB|TCU)?$')
# M only on the fraction form (M1/4SM = below a quarter mile); a leading M
# never precedes a whole-mile group in a real TAF.
_VIS_SM_RE = re.compile(r'^([PM])?(\d{1,2})?(?: )?(\d)/(\d)SM$|^(P)?(\d{1,2})SM$')
_VIS_M_RE = re.compile(r'^\d{4}$')
_PERIOD_RE = re.compile(r'^(\d{2})(\d{2})/(\d{2})(\d{2})$')
_FM_RE = re.compile(r'^FM(\d{2})(\d{2})(\d{2})$')
_WS_RE = re.compile(r'^WS\d{3}/\d{5,6}KT$')


def _dt(day, hour, ref):
    """Day-of-month + hour to an aware datetime near `ref`, handling month
    rollover and the 24Z validity-end convention."""
    carry = timedelta(hours=24) if hour == 24 else timedelta(0)
    if hour == 24:
        hour = 0
    best = None
    for moff in (-1, 0, 1):
        y, m = ref.year, ref.month + moff
        if m == 0:
            y, m = y - 1, 12
        elif m == 13:
            y, m = y + 1, 1
        try:
            cand = datetime(y, m, day, hour, tzinfo=timezone.utc) + carry
        except ValueError:                       # day 31 in a 30-day month
            continue
        if best is None or abs(cand - ref) < abs(best - ref):
            best = cand
    return best


def _parse_vis(tok, prev_tok):
    """Visibility in SM from a token ('P6SM', '2SM', '1/2SM', metric '0800'),
    joining a whole-mile prefix token for the '2 1/2SM' two-token form.
    Returns (vis_sm, display_token) or None."""
    if _VIS_M_RE.match(tok):
        meters = int(tok)
        # Metric visibility reports in 50 m steps (then 100 m above 800); a
        # 4-digit token off that lattice is a stray day-hour group, not vis.
        if meters % 50 != 0 and meters != 9999:
            return None
        return (10.0, 'P6SM') if meters >= 9999 else (meters / 1609.344, tok)
    m = _VIS_SM_RE.match(tok)
    if not m:
        return None
    if m.group(6) is not None:                   # whole miles: P6SM / 6SM
        v = float(m.group(6))
        return (10.0 if m.group(5) else v, tok)
    whole = 0.0
    disp = tok
    if m.group(2) is not None:                   # rare joined form '11/2SM'
        whole = float(m.group(2))
    elif prev_tok and prev_tok.isdigit():        # two-token form '2 1/2SM'
        whole = float(prev_tok)
        disp = f'{prev_tok} {tok}'
    return whole + float(m.group(3)) / float(m.group(4)), disp


def _parse_group(tokens):
    """One TAF change group's tokens -> partial state (only what it states)."""
    st = {}
    wx = []
    cigs = []
    for i, tok in enumerate(tokens):
        if tok in ('NSW',):
            st['wx'] = []
            continue
        if tok in ('SKC', 'CLR', 'NSC', 'CAVOK'):
            st['cig_ft'], st['cig_tok'] = None, None
            if tok == 'CAVOK':
                # CAVOK subsumes NSW: no significant weather either. SKC/CLR/
                # NSC are cloud-only statements and must not touch wx.
                st['wx'] = []
                st['vis_sm'], st['vis_tok'] = 10.0, 'P6SM'
            continue
        m = _WIND_RE.match(tok)
        if m:
            st['wind'] = int(m.group(2))
            st['gust'] = int(m.group(3)) if m.group(3) else None
            continue
        if _WS_RE.match(tok):
            st['llws'] = True
            continue
        vis = _parse_vis(tok, tokens[i - 1] if i else None)
        if vis:
            st['vis_sm'], st['vis_tok'] = vis
            continue
        m = _SKY_RE.match(tok)
        if m:
            if m.group(1) in ('BKN', 'OVC', 'VV'):
                cigs.append((int(m.group(2)) * 100, tok[:6]))
            continue
        if _WX_RE.match(tok) and not tok.isdigit():
            wx.append(tok)
    if wx:
        st['wx'] = wx
    if cigs:
        st['cig_ft'], st['cig_tok'] = min(cigs)
    return st


def decode_taf(raw, ref=None):
    """Raw TAF text -> {'station', 'issued', 'valid': (t0, t1), 'hourly': {dt: state}}
    with one state per hour of the validity period, or None if unparseable."""
    ref = ref or datetime.now(timezone.utc)
    toks = raw.replace('=', ' ').split()
    while toks and toks[0] in ('TAF', 'AMD', 'COR'):
        toks.pop(0)
    if not toks:
        return None
    station = toks.pop(0)
    issued = None
    if toks and re.match(r'^\d{6}Z$', toks[0]):
        t = toks.pop(0)
        issued = _dt(int(t[:2]), int(t[2:4]), ref)
    m = _PERIOD_RE.match(toks[0]) if toks else None
    if not m:
        return None
    toks.pop(0)
    ref = issued or ref
    t0 = _dt(int(m.group(1)), int(m.group(2)), ref)
    t1 = _dt(int(m.group(3)), int(m.group(4)), ref)
    if not t0 or not t1 or t1 <= t0:
        return None

    # Split the token stream into base segments (initial + FM full restatements,
    # BECMG amendments) and TEMPO / PROBnn overlay windows. FM minutes are
    # truncated to the hour, which starts the state at most 59 min early --
    # the conservative direction for hazard tagging.
    segments = []          # (start_dt, kind 'fm'|'becmg', tokens)
    overlays = []          # (start_dt, end_dt, tokens)
    cur, cur_start, cur_kind = [], t0, 'fm'
    window_pending = None

    def flush():
        if window_pending is not None:
            overlays.append((window_pending[0], window_pending[1], list(cur)))
        elif cur_start is not None:
            segments.append((cur_start, cur_kind, list(cur)))

    i = 0
    dropping = False
    while i < len(toks):
        tok = toks[i]
        # Military TAF trailers (AUTOMATED SENSOR METWATCH 0115 TIL 0311,
        # LAST NO AMDS, AMD LTD ...) carry bare 4-digit day-hour tokens that
        # would read as metric visibility; nothing after them is forecast.
        if tok in ('RMK', 'AUTOMATED', 'METWATCH', 'LAST', 'AMDS', 'LTD'):
            break
        fm = _FM_RE.match(tok)
        header = tok in ('TEMPO', 'BECMG') or tok.startswith('PROB')
        window = _PERIOD_RE.match(toks[i + 1]) if header and i + 1 < len(toks) else None
        if tok.startswith('PROB') and i + 2 < len(toks) and toks[i + 1] == 'TEMPO':
            window = _PERIOD_RE.match(toks[i + 2])
            i += 1
        if fm:
            flush()
            cur, window_pending, cur_kind = [], None, 'fm'
            cur_start = _dt(int(fm.group(1)), int(fm.group(2)), ref)
            dropping = False
        elif header:
            flush()
            cur = []
            if window:
                w0 = _dt(int(window.group(1)), int(window.group(2)), ref)
                w1 = _dt(int(window.group(3)), int(window.group(4)), ref)
                if tok == 'BECMG':
                    # Conditions become during the window; tag from its start.
                    window_pending, cur_start, cur_kind = None, w0, 'becmg'
                else:
                    window_pending = (w0, w1) if (w0 and w1) else None
                    cur_start = None
                dropping = False
                i += 1                            # skip the window token
            else:
                # Header with no usable window: discard the group's tokens.
                # Leaking them into the previous segment would promote
                # conditional weather to the certain base state.
                window_pending, cur_start = None, None
                dropping = True
        elif not dropping:
            cur.append(tok)
        i += 1
    flush()

    hourly = {}
    state = {'wx': [], 'ovl_wx': [], 'wind': None, 'gust': None,
             'vis_sm': None, 'vis_tok': None, 'cig_ft': None, 'cig_tok': None,
             'llws': False}
    seg_states = sorted(((start, kind, _parse_group(tks))
                         for start, kind, tks in segments if start),
                        key=lambda s: s[0])
    ovl_states = [(w0, w1, _parse_group(tks)) for w0, w1, tks in overlays
                  if w0 and w1]
    t = t0
    while t < t1:
        for start, kind, st in seg_states:
            if start == t:
                if kind == 'fm':
                    # An FM group restates the prevailing conditions in full:
                    # absent weather means none, absent gusts mean none. Vis
                    # and ceiling keep the prior value only as lenience toward
                    # malformed TAFs (a well-formed FM always restates them).
                    state = {**state, 'wx': [], 'gust': None, 'llws': False, **st}
                else:                             # BECMG amends what it states
                    state = {**state, **st}
        ovl = []
        ovl_vis = ovl_vis_tok = ovl_cig = ovl_cig_tok = None
        for w0, w1, st in ovl_states:
            if w0 <= t < w1:
                ovl.extend(st.get('wx', []))
                v = st.get('vis_sm')
                if v is not None and (ovl_vis is None or v < ovl_vis):
                    ovl_vis, ovl_vis_tok = v, st.get('vis_tok')
                c = st.get('cig_ft')
                if c is not None and (ovl_cig is None or c < ovl_cig):
                    ovl_cig, ovl_cig_tok = c, st.get('cig_tok')
        hourly[t] = {**state, 'ovl_wx': ovl,
                     'ovl_vis_sm': ovl_vis, 'ovl_vis_tok': ovl_vis_tok,
                     'ovl_cig_ft': ovl_cig, 'ovl_cig_tok': ovl_cig_tok}
        t += timedelta(hours=1)
    return {'station': station, 'issued': issued, 'valid': (t0, t1),
            'hourly': hourly, 'raw': raw.strip()}


def fetch_nearest_taf(lat, lon, radius_deg=1.5, timeout=12, now=None):
    """Nearest station to (lat, lon) with a TAF whose validity covers now,
    decoded. Returns the decode_taf dict plus 'dist_deg', or None."""
    now = now or datetime.now(timezone.utc)
    url = (f"https://aviationweather.gov/api/data/taf?format=json&"
           f"bbox={lat - radius_deg:.2f},{lon - radius_deg:.2f},"
           f"{lat + radius_deg:.2f},{lon + radius_deg:.2f}")
    resp = requests.get(url, timeout=timeout,
                        headers={'User-Agent': 'FrostbyteForecastTool/1.0'})
    resp.raise_for_status()
    cands = []
    for rec in resp.json() or []:
        raw = rec.get('rawTAF')
        slat, slon = rec.get('lat'), rec.get('lon')
        if not raw or slat is None or slon is None:
            continue
        dec = decode_taf(raw, ref=now)
        if not dec:
            continue
        t0, t1 = dec['valid']
        if not (t0 <= now < t1):
            continue
        dec['dist_deg'] = ((slat - lat) ** 2 + (slon - lon) ** 2) ** 0.5
        cands.append(dec)
    if not cands:
        return None
    best = min(cands, key=lambda d: d['dist_deg'])
    log.info(f"Impacts codes from {best['station']} TAF "
             f"({best['dist_deg']:.2f} deg away).")
    return best

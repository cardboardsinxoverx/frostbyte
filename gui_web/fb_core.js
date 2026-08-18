"use strict";
/* =====================================================================
 * fb_core.js — the parts every FrostByte browser-side viewer needs and
 * none of them should own privately: hi-DPI canvas setup, a pan/zoom view
 * on data coordinates, nice axis ticks, a hover tooltip, a clickable
 * legend, and PNG export.
 *
 * Inlined at bake time by fb_web_assets.inline(). No imports, no fetches,
 * no toolchain — an emitted page is one file that runs off a thumb drive.
 *
 * The skew-T viewer (gui_web/skewt_viewer.html) predates this and still
 * carries its own copies; it is deliberately left alone because its thermo
 * block is pinned by a node harness in test_skewt_web.py and the port
 * would risk numbers that are currently verified against SHARPpy.
 * ===================================================================== */
var FB = (function () {

/* ---------------------------------------------------------------- data */
/** Parse a baked <script type="application/json"> payload by element id.
 *  Returns null (and paints an error) when the bake did not happen — an
 *  un-substituted template opened directly is the usual cause. */
function payload(id) {
  var el = document.getElementById(id);
  if (!el) return null;
  try {
    return JSON.parse(el.textContent);
  } catch (e) {
    var d = document.createElement("div");
    d.id = "err";
    d.textContent = "This page has no data baked into it (" + e.message + ").";
    document.body.innerHTML = "";
    document.body.appendChild(d);
    return null;
  }
}

/* -------------------------------------------------------------- canvas */
/** Size a canvas to its CSS box at device pixel ratio and hand back a
 *  context already scaled to CSS pixels, so all drawing code works in the
 *  units the layout uses. Call on every resize — the backing store is
 *  reallocated, which also clears it. */
function fit(cv) {
  var dpr = window.devicePixelRatio || 1;
  var r = cv.getBoundingClientRect();
  var w = Math.max(1, Math.round(r.width)), h = Math.max(1, Math.round(r.height));
  cv.width = Math.round(w * dpr);
  cv.height = Math.round(h * dpr);
  var ctx = cv.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return {ctx: ctx, w: w, h: h, dpr: dpr};
}

/** Composite a stack of same-sized canvases onto an opaque background and
 *  push it to the user as a PNG. Viewers draw in layers (static grid on
 *  one, live overlay on another) and the layers are transparent, so saving
 *  a single one of them yields a picture of half the product. */
function png(canvases, filename, bg) {
  var first = canvases[0];
  var out = document.createElement("canvas");
  out.width = first.width;
  out.height = first.height;
  var c = out.getContext("2d");
  c.fillStyle = bg || "#20262F";
  c.fillRect(0, 0, out.width, out.height);
  for (var i = 0; i < canvases.length; i++) c.drawImage(canvases[i], 0, 0);
  var a = document.createElement("a");
  a.download = filename;
  a.href = out.toDataURL("image/png");
  a.click();
}

/* ---------------------------------------------------------------- view */
/** A pan/zoom window onto data space.
 *
 *  `full` is the data rectangle [x0, x1, y0, y1] at rest; `cur` is what the
 *  canvas shows. Drawing AND hit-testing both go through the same four
 *  transforms, so zooming is nothing but mutating `cur` — the trick the
 *  region picker uses, generalized off lon/lat onto any axes (the meteogram
 *  x is epoch milliseconds, the track viewer's is longitude).
 *
 *  `pad` is the plot inset in CSS pixels [left, right, top, bottom], which
 *  is where the axis labels live. */
function View(full, pad) {
  this.base = full.slice();   // the data frame, never mutated
  this.full = full.slice();   // `base`, possibly widened to the pane's aspect
  this.cur = full.slice();
  this.pad = pad || [56, 14, 10, 34];
  this.w = 0;
  this.h = 0;
  this.clampY = true;      // keep y pinned to `full` unless a viewer opts out
}
View.prototype.size = function (w, h) { this.w = w; this.h = h; };
View.prototype.plot = function () {
  return {x: this.pad[0], y: this.pad[2],
          w: Math.max(1, this.w - this.pad[0] - this.pad[1]),
          h: Math.max(1, this.h - this.pad[2] - this.pad[3])};
};
View.prototype.x2p = function (x) {
  var b = this.plot();
  return b.x + (x - this.cur[0]) / (this.cur[1] - this.cur[0]) * b.w;
};
View.prototype.y2p = function (y) {
  var b = this.plot();
  return b.y + (this.cur[3] - y) / (this.cur[3] - this.cur[2]) * b.h;
};
View.prototype.p2x = function (px) {
  var b = this.plot();
  return this.cur[0] + (px - b.x) / b.w * (this.cur[1] - this.cur[0]);
};
View.prototype.p2y = function (py) {
  var b = this.plot();
  return this.cur[3] - (py - b.y) / b.h * (this.cur[3] - this.cur[2]);
};
View.prototype.inPlot = function (px, py) {
  var b = this.plot();
  return px >= b.x && px <= b.x + b.w && py >= b.y && py <= b.y + b.h;
};
View.prototype.reset = function () { this.cur = this.base.slice(); };
/** Zoom about a data-space anchor. `fx`/`fy` < 1 zooms in. Passing null for
 *  an axis leaves it untouched, which is how shift+wheel zooms one axis. */
View.prototype.zoom = function (fx, fy, ax, ay) {
  if (fx != null) {
    var sx = (this.cur[1] - this.cur[0]) * fx;
    var tx = (ax - this.cur[0]) / (this.cur[1] - this.cur[0]);
    this.cur[0] = ax - sx * tx;
    this.cur[1] = this.cur[0] + sx;
  }
  if (fy != null) {
    var sy = (this.cur[3] - this.cur[2]) * fy;
    var ty = (ay - this.cur[2]) / (this.cur[3] - this.cur[2]);
    this.cur[2] = ay - sy * ty;
    this.cur[3] = this.cur[2] + sy;
  }
  this.clamp();
};
View.prototype.pan = function (dx, dy) {
  this.cur[0] += dx; this.cur[1] += dx;
  this.cur[2] += dy; this.cur[3] += dy;
  this.clamp();
};
/** Never let the window escape `full`, and never let it zoom out past it.
 *  Without this a fast wheel or a drag off the edge strands the user on
 *  empty space with no way back but the reset key. */
View.prototype.clamp = function () {
  var f = this.full, c = this.cur;
  var sx = Math.min(c[1] - c[0], f[1] - f[0]);
  if (c[0] < f[0]) { c[0] = f[0]; }
  c[1] = c[0] + sx;
  if (c[1] > f[1]) { c[1] = f[1]; c[0] = c[1] - sx; }
  if (this.clampY) {
    var sy = Math.min(c[3] - c[2], f[3] - f[2]);
    if (c[2] < f[2]) { c[2] = f[2]; }
    c[3] = c[2] + sy;
    if (c[3] > f[3]) { c[3] = f[3]; c[2] = c[3] - sy; }
  }
};
View.prototype.zoomLevel = function () {
  return (this.full[1] - this.full[0]) / (this.cur[1] - this.cur[0]);
};

/** Make one unit of x and one unit of y cover the same number of pixels.
 *
 *  A map wants square degrees: cartopy's PlateCarree draws with an equal
 *  aspect, so a coastline stretched to fill a pane is simply the wrong shape,
 *  and a track's curvature reads wrong with it. Only ever EXPANDS the window,
 *  so nothing that was in frame drops out of it.
 *
 *  Recomputed from `base` every time rather than adjusted in place — widening
 *  an already-widened frame on each resize would let it creep outward for the
 *  life of the window. */
View.prototype.equalize = function () {
  var b = this.plot();
  if (!(b.w > 0 && b.h > 0)) return;
  var want = b.w / b.h;
  function grow(src, dst) {
    var sx = src[1] - src[0], sy = src[3] - src[2];
    var cx = (src[0] + src[1]) / 2, cy = (src[2] + src[3]) / 2;
    if (sx / sy < want) sx = sy * want; else sy = sx / want;
    dst[0] = cx - sx / 2; dst[1] = cx + sx / 2;
    dst[2] = cy - sy / 2; dst[3] = cy + sy / 2;
  }
  grow(this.base, this.full);
  grow(this.cur.slice(), this.cur);
  this.clamp();
};

/* ---------------------------------------------------------------- ticks */
/** "Nice" round tick values across [lo, hi] — the 1/2/5/10 ladder, so an
 *  axis reads 0, 25, 50 rather than 0, 23.7, 47.4. */
function ticks(lo, hi, want) {
  want = want || 6;
  if (!(isFinite(lo) && isFinite(hi)) || hi <= lo) return [];
  var raw = (hi - lo) / want;
  var mag = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10));
  var norm = raw / mag;
  var step = (norm >= 5 ? 10 : norm >= 2 ? 5 : norm >= 1 ? 2 : 1) * mag;
  var out = [];
  for (var v = Math.ceil(lo / step) * step; v <= hi + step * 1e-6; v += step) {
    out.push(Math.abs(v) < step * 1e-6 ? 0 : v);
  }
  return out;
}

/** Decimal places a tick ladder of this step needs, so labels do not read
 *  "0.30000000000000004" or collapse 0.5 and 1.0 both to "0". */
function tickDigits(step) {
  if (!(step > 0)) return 0;
  return Math.max(0, Math.min(6, Math.ceil(-Math.log(step) / Math.LN10 + 0.2)));
}

/* Time ticks. The meteogram x-axis is epoch ms and a plume runs 16 days,
 * so the ladder has to span 3-hourly to daily without ever landing
 * mid-hour. Steps are chosen from the same 1/2/5 instinct but in the units
 * a forecaster reads: hours, then days. */
var _T_STEPS = [1, 2, 3, 6, 12, 24, 48, 72, 120, 240];
function timeTicks(lo, hi, want) {
  want = want || 8;
  var H = 3600e3;
  var span = (hi - lo) / H;
  var step = _T_STEPS[_T_STEPS.length - 1];
  for (var i = 0; i < _T_STEPS.length; i++) {
    if (span / _T_STEPS[i] <= want) { step = _T_STEPS[i]; break; }
  }
  var out = [];
  // Anchor on 00Z so ticks land on synoptic hours regardless of cycle.
  var t0 = Math.ceil(lo / (step * H)) * (step * H);
  for (var t = t0; t <= hi; t += step * H) out.push(t);
  return {ticks: out, stepH: step};
}

var _DOW = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
function _p2(n) { return (n < 10 ? "0" : "") + n; }
/** UTC label for a time tick. Daily ladders drop the hour, sub-daily keep
 *  it; both carry the weekday, which is how a forecast is actually read. */
function fmtTime(ms, stepH) {
  var d = new Date(ms);
  var day = _DOW[d.getUTCDay()] + " " + _p2(d.getUTCMonth() + 1) + "/" + _p2(d.getUTCDate());
  if (stepH >= 24) return day;
  return day + "\n" + _p2(d.getUTCHours()) + "Z";
}
function fmtStamp(ms) {
  var d = new Date(ms);
  return d.getUTCFullYear() + "-" + _p2(d.getUTCMonth() + 1) + "-" + _p2(d.getUTCDate())
       + " " + _p2(d.getUTCHours()) + "Z";
}

/** Index of the sample nearest `x` in a sorted array. Hover readouts snap
 *  to real data rather than interpolating, so what the panel prints is a
 *  value the model actually produced. */
function nearest(arr, x) {
  if (!arr || !arr.length) return -1;
  var lo = 0, hi = arr.length - 1;
  while (hi - lo > 1) {
    var mid = (lo + hi) >> 1;
    if (arr[mid] <= x) lo = mid; else hi = mid;
  }
  return (Math.abs(arr[lo] - x) <= Math.abs(arr[hi] - x)) ? lo : hi;
}

/* ------------------------------------------------------------- tooltip */
/** Floating hover readout, positioned inside `host` and flipped away from
 *  whichever edge it would otherwise run off. */
function Tip(host) {
  this.host = host;
  this.el = document.createElement("div");
  this.el.className = "fbtip";
  host.appendChild(this.el);
}
Tip.prototype.show = function (px, py, html) {
  this.el.innerHTML = html;
  this.el.style.display = "block";
  var hb = this.host.getBoundingClientRect();
  var tb = this.el.getBoundingClientRect();
  var x = px + 14, y = py + 14;
  if (x + tb.width > hb.width - 4) x = px - tb.width - 14;
  if (y + tb.height > hb.height - 4) y = py - tb.height - 14;
  this.el.style.left = Math.max(2, x) + "px";
  this.el.style.top = Math.max(2, y) + "px";
};
Tip.prototype.hide = function () { this.el.style.display = "none"; };
/** Build tooltip markup from a title and [label, value] rows. */
Tip.rows = function (title, rows) {
  var h = title ? "<b>" + esc(title) + "</b>" : "";
  for (var i = 0; i < rows.length; i++) {
    if (rows[i][1] == null || rows[i][1] === "") continue;
    h += '<div class="r"><i>' + esc(rows[i][0]) + '</i><em>' + esc(rows[i][1]) + "</em></div>";
  }
  return h;
};

function esc(s) {
  return String(s).replace(/[&<>"]/g, function (c) {
    return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c];
  });
}

/* --------------------------------------------------------------- legend */
/** Clickable legend chips.
 *
 *  `items` is [{key, label, color, on}]. A click toggles one trace;
 *  ctrl/cmd-click solos it (everything else off) and a second ctrl-click
 *  restores. `onchange` gets the full visibility map after every change —
 *  the caller redraws, this widget owns no drawing.
 *
 *  Solo matters more than it looks: on a 31-member plume or a 40-model
 *  spaghetti, clicking 30 chips off to isolate one is not a feature. */
function legend(host, items, onchange) {
  var vis = {}, soloed = null;
  items.forEach(function (it) { vis[it.key] = it.on !== false; });

  function paint() {
    host.innerHTML = "";
    items.forEach(function (it) {
      var chip = document.createElement("span");
      chip.className = "chip" + (vis[it.key] ? "" : " off")
                     + (soloed === it.key ? " solo" : "");
      chip.title = it.tip || (it.label + " — click to hide, Ctrl-click to isolate");
      var sw = document.createElement("span");
      sw.className = "sw";
      sw.style.background = it.color;
      var nm = document.createElement("span");
      nm.className = "nm";
      nm.textContent = it.label;
      chip.appendChild(sw);
      chip.appendChild(nm);
      chip.addEventListener("click", function (ev) {
        if (ev.ctrlKey || ev.metaKey) {
          if (soloed === it.key) {
            soloed = null;
            items.forEach(function (o) { vis[o.key] = true; });
          } else {
            soloed = it.key;
            items.forEach(function (o) { vis[o.key] = (o.key === it.key); });
          }
        } else {
          soloed = null;
          vis[it.key] = !vis[it.key];
        }
        paint();
        onchange(vis);
      });
      host.appendChild(chip);
    });
  }
  paint();
  return {
    vis: function () { return vis; },
    set: function (k, on) { vis[k] = on; soloed = null; paint(); onchange(vis); },
    all: function (on) {
      soloed = null;
      items.forEach(function (o) { vis[o.key] = on; });
      paint();
      onchange(vis);
    }
  };
}

/* ------------------------------------------------------------ plumbing */
/** Debounced resize hookup — Qt emits a burst of resizes while a splitter
 *  is dragged and a full redraw per event visibly stutters. */
function onResize(fn) {
  var t = null;
  window.addEventListener("resize", function () {
    if (t) clearTimeout(t);
    t = setTimeout(fn, 40);
  });
}

/** Redraw whenever `el`'s box changes, and once it FIRST has a box.
 *
 *  A plain window-resize hook is not enough. The viewer's first draw runs at
 *  script-parse time, and a flex layout does not always have its final
 *  geometry by then — measured 962x613 in the pane against a canvas sized
 *  1x340, i.e. the whole product drawn into a one-pixel column and never
 *  redrawn, because no window resize ever followed. ResizeObserver fires on
 *  the settle, and keeps firing for Qt splitter drags and pane shows, which
 *  window resize misses entirely. */
function observe(el, fn) {
  var t = null;
  function kick() {
    if (t) clearTimeout(t);
    t = setTimeout(fn, 16);
  }
  if (window.ResizeObserver) {
    new ResizeObserver(kick).observe(el);
  } else {
    onResize(kick);                       // very old engines: better than nothing
  }
  // The observer delivers an initial callback, but only once the element has
  // a box; belt-and-braces for the case where it already had one.
  requestAnimationFrame(fn);
}

/** Standard number formatter: fixed decimals, em-dash for missing. */
function num(v, nd, unit) {
  if (v == null || !isFinite(v)) return "—";
  return v.toFixed(nd == null ? 1 : nd) + (unit ? " " + unit : "");
}

return {
  payload: payload, fit: fit, png: png, View: View,
  ticks: ticks, tickDigits: tickDigits, timeTicks: timeTicks,
  fmtTime: fmtTime, fmtStamp: fmtStamp, nearest: nearest,
  Tip: Tip, legend: legend, onResize: onResize, observe: observe,
  num: num, esc: esc
};
})();

"use strict";
/* =====================================================================
 * fb_headless.js — a DOM and canvas stub just big enough to RUN an emitted
 * FrostByte viewer under node and record what it drew.
 *
 * Why this is not a browser test
 * ------------------------------
 * The viewers are canvas products: the only thing on screen is pixels, so a
 * DOM assertion proves nothing and a screenshot diff proves too much. What
 * matters is that the drawing math put the traces inside the plot box, that
 * gaps broke the line, and that the layer toggles actually change what gets
 * drawn. Recording the 2D context calls answers all three exactly, with no
 * display server and no headless-Chrome dependency — the same reasoning
 * test_skewt_web.py already uses to check the ported thermodynamics under
 * plain node.
 *
 * It also pins the bug that motivated it: a viewer whose first and only draw
 * happens before the flex layout has settled sizes its canvas to a 1-pixel
 * column. `run()` reports the canvas size it ended at, so a regression there
 * is a failing number rather than an invisible one.
 *
 * Usage:
 *     const H = require('./fb_headless.js');
 *     const r = H.run(htmlString, {width: 1280, height: 800});
 *     r.ops, r.canvas('bg').size, r.click('[data-layer="members"]'), ...
 * ===================================================================== */

/* ------------------------------------------------------------ recorder */
function Ctx(canvas) {
  this.canvas = canvas;
  this.ops = [];
  this._state = {};
  // Properties the viewers set; kept as plain fields so assignments work and
  // are visible to assertions about color/width at the time of a draw.
  this.fillStyle = "#000";
  this.strokeStyle = "#000";
  this.lineWidth = 1;
  this.globalAlpha = 1;
  this.font = "";
  this.textAlign = "start";
  this.textBaseline = "alphabetic";
}
["save", "restore", "beginPath", "closePath", "clip", "stroke", "fill",
 "setTransform", "clearRect", "fillRect", "strokeRect", "rect", "moveTo",
 "lineTo", "arc", "arcTo", "fillText", "strokeText", "setLineDash", "translate",
 "rotate", "scale", "transform", "drawImage", "createLinearGradient",
 "measureText", "ellipse"
].forEach(function (name) {
  Ctx.prototype[name] = function () {
    var rec = {op: name, args: Array.prototype.slice.call(arguments),
               fill: this.fillStyle, stroke: this.strokeStyle,
               lw: this.lineWidth, alpha: this.globalAlpha};
    if ((name === "arc" && rec.args[2] < 0) ||
        (name === "ellipse" && (rec.args[2] < 0 || rec.args[3] < 0))) {
      refuse("Failed to execute '" + name + "': The radius provided is negative.");
    }
    // drawing a canvas with no pixels is an InvalidStateError in a browser
    if (name === "drawImage" && rec.args[0] && rec.args[0].width !== undefined &&
        (!(rec.args[0].width > 0) || !(rec.args[0].height > 0))) {
      var de = new Error("Failed to execute 'drawImage': The image argument is a canvas element with a width or height of 0.");
      de.name = "InvalidStateError";
      throw de;
    }
    this.ops.push(rec);
    if (name === "measureText") return {width: (arguments[0] || "").length * 6};
    if (name === "createLinearGradient") {
      for (var gi = 0; gi < 4; gi++) {
        if (typeof rec.args[gi] !== "number" || !isFinite(rec.args[gi])) {
          var ge = new Error("Failed to execute 'createLinearGradient': argument " +
                             (gi + 1) + " is not a finite number (" + rec.args[gi] + ").");
          ge.name = "NotSupportedError";
          throw ge;
        }
      }
      return new Grad("linear", rec.args);
    }
  };
});

// A gradient KEEPS ITS STOPS. It used to swallow them, which was fine while
// the only question asked of a frame was which marks it made -- but a fill
// can land in exactly the right place and still be the wrong colour, and
// that is not a hypothetical: the sky's water drew black at night because
// every stop was a fraction of a sky that had gone out. The object is still
// a value rather than a mark, so nothing new is pushed and every existing
// census reads the same.
function Grad(kind, args) {
  this.kind = kind;
  this.args = args;
  this.stops = [];
}
// A STOP A BROWSER WOULD REFUSE IS REFUSED HERE TOO. The stub used to take
// any offset at all, and that is how the sky's Moon halo shipped a stop of
// 1.0000000000000002 with every census green: Chromium throws IndexSizeError
// for anything outside [0, 1] or not a number, and one throw ended the
// frame with the ground, the planets and the compass undrawn. Same rule for
// a radial gradient's radii and an arc's, below, because those throw too.
function refuse(what) {
  var e = new Error(what);
  e.name = "IndexSizeError";
  throw e;
}
Grad.prototype.addColorStop = function (at, color) {
  if (typeof at !== "number" || !(at >= 0 && at <= 1)) {
    refuse("Failed to execute 'addColorStop' on 'CanvasGradient': The " +
           "provided value (" + at + ") is outside the range (0.0, 1.0).");
  }
  // and a colour that will not parse -- "rgba(255,186,116,NaN)" is the one
  // a computed alpha produces -- is a SyntaxError in a browser
  if (typeof color !== "string" || /NaN|Infinity|undefined/.test(color)) {
    var e = new Error("Failed to execute 'addColorStop' on 'CanvasGradient': " +
                      "The value provided ('" + color + "') could not be parsed as a color.");
    e.name = "SyntaxError";
    throw e;
  }
  this.stops.push([at, color]);
};
// A radial gradient is a VALUE, not a mark: nothing lands on the canvas until
// something is filled with it, and the fill is already recorded. Returning the
// same do-nothing stop collector as createLinearGradient without pushing an op
// keeps every existing census exactly as it was, while letting the pages that
// build one (the sky's bloom, the globe's terminator) run instead of dying on
// a missing method.
Ctx.prototype.createRadialGradient = function () {
  var a = Array.prototype.slice.call(arguments);
  for (var i = 0; i < 6; i++) {
    if (typeof a[i] !== "number" || !isFinite(a[i])) {
      refuse("Failed to execute 'createRadialGradient': argument " + (i + 1) +
             " is not a finite number (" + a[i] + ").");
    }
  }
  if (a[2] < 0 || a[5] < 0) {
    refuse("Failed to execute 'createRadialGradient': a radius is negative.");
  }
  return new Grad("radial", a);
};
Ctx.prototype.getImageData = function (x, y, w, h) {
  return {data: new Uint8ClampedArray(Math.max(0, w * h * 4)),
          width: w, height: h};
};
// The globe viewers paint their scalar fill through ImageData rather than
// through path ops. Recording it as one op keeps the vector census (the
// thing these tests actually assert on) readable, while letting the field
// path run to completion instead of dying on a missing method.
Ctx.prototype.createImageData = function (w, h) {
  // a browser refuses a zero or non-finite size
  if (!(w > 0) || !(h > 0) || !isFinite(w) || !isFinite(h)) {
    refuse("Failed to execute 'createImageData': The source width or height is 0 or not finite.");
  }
  return {width: w, height: h,
          data: new Uint8ClampedArray(Math.max(0, w * h * 4))};
};
Ctx.prototype.putImageData = function () {
  this.ops.push({op: "putImageData", args: [], fill: this.fillStyle,
                 stroke: this.strokeStyle, lw: this.lineWidth,
                 alpha: this.globalAlpha});
};

/* A Path2D that only remembers. The aurora builds one filled path per
   brightness bucket and hands it to ctx.fill(path) -- a real optimisation on
   a real canvas, and under the stub it was simply a name that did not exist,
   so any page drawing an aurora died with a ReferenceError.
   
   It went unnoticed because the layer only draws at NIGHT, so whether a test
   met it depended on where on Earth it had moved the observer and what the
   clock said. Recording the segments keeps ctx.fill(path) countable the way
   every other mark here is. */
function Path2D_() { this.ops = []; }
Path2D_.prototype.moveTo = function (x, y) { this.ops.push(["moveTo", x, y]); };
Path2D_.prototype.lineTo = function (x, y) { this.ops.push(["lineTo", x, y]); };
Path2D_.prototype.closePath = function () { this.ops.push(["closePath"]); };
Path2D_.prototype.arc = function () { this.ops.push(["arc"]); };
Path2D_.prototype.rect = function () { this.ops.push(["rect"]); };

/* ------------------------------------------------------------- element */
function El(tag, doc) {
  this.tagName = (tag || "div").toUpperCase();
  this._doc = doc;
  this.children = [];
  this.dataset = {};
  this.style = {};
  this._text = "";
  this._html = "";
  this._handlers = {};
  this._classes = {};
  this.width = 0;
  this.height = 0;
  this.box = {x: 0, y: 0, width: 0, height: 0};
  var self = this;
  this.classList = {
    add: function (c) { self._classes[c] = true; },
    remove: function (c) { delete self._classes[c]; },
    toggle: function (c, on) {
      if (on === undefined) on = !self._classes[c];
      if (on) self._classes[c] = true; else delete self._classes[c];
      return on;
    },
    contains: function (c) { return !!self._classes[c]; }
  };
}
Object.defineProperty(El.prototype, "textContent", {
  get: function () { return this._text; },
  set: function (v) { this._text = String(v); this.children = []; }
});
Object.defineProperty(El.prototype, "innerHTML", {
  get: function () { return this._html; },
  set: function (v) { this._html = String(v); this.children = []; }
});
Object.defineProperty(El.prototype, "className", {
  get: function () { return Object.keys(this._classes).join(" "); },
  set: function (v) {
    this._classes = {};
    var self = this;
    String(v).split(/\s+/).forEach(function (c) { if (c) self._classes[c] = true; });
  }
});
El.prototype.appendChild = function (c) { this.children.push(c); return c; };
El.prototype.addEventListener = function (ev, fn) {
  (this._handlers[ev] = this._handlers[ev] || []).push(fn);
};
El.prototype.removeEventListener = function () {};
El.prototype.dispatch = function (ev, obj) {
  (this._handlers[ev] || []).forEach(function (fn) { fn.call(this, obj || {}); }, this);
};
El.prototype.getBoundingClientRect = function () {
  return {left: this.box.x, top: this.box.y, width: this.box.width,
          height: this.box.height, right: this.box.x + this.box.width,
          bottom: this.box.y + this.box.height};
};
El.prototype.getContext = function () {
  if (!this._ctx) this._ctx = new Ctx(this);
  return this._ctx;
};
El.prototype.toDataURL = function () { return "data:image/png;base64,"; };
El.prototype.click = function () { this.dispatch("click", {}); };
El.prototype.querySelectorAll = function (sel) { return this._doc.querySelectorAll(sel); };

/* ------------------------------------------------------------ document */
/* Elements are discovered by scanning the page's HTML for id=, data-layer=
 * and data-span= rather than parsing it — the viewers only ever reach for
 * their own known ids, so a real parser buys nothing here. Anything asked
 * for and not found is created on demand, which keeps the stub from having
 * to track markup edits. */
/* every canvas made with createElement, so reset() can reach the ones no
   id points at -- the glyph raster in particular */
var offscreens = [];

function Doc(html) {
  this._by = {};
  this._all = [];
  var self = this;
  var m, re = /id="([^"]+)"/g;
  while ((m = re.exec(html))) self.get(m[1]);

  this._attr = [];
  re = /<button[^>]*\bdata-(layer|span)="([^"]+)"[^>]*>/g;
  while ((m = re.exec(html))) {
    var el = new El("button", self);
    el.dataset[m[1]] = m[2];
    var idm = /id="([^"]+)"/.exec(m[0]);
    if (idm) { self._by[idm[1]] = el; }
    var txt = /<button[^>]*>([^<]*)/.exec(html.slice(m.index));
    el.textContent = txt ? txt[1] : "";
    self._attr.push({sel: "[data-" + m[1] + "]", el: el,
                     key: "data-" + m[1], val: m[2]});
    self._all.push(el);
  }
  this.body = this.get("__body__");
  this.documentElement = this.get("__root__");
}
Doc.prototype.get = function (id) {
  if (!this._by[id]) {
    var el = new El("div", this);
    el.id = id;
    this._by[id] = el;
    this._all.push(el);
  }
  return this._by[id];
};
Doc.prototype.getElementById = function (id) { return this._by[id] || null; };
Doc.prototype.createElement = function (tag) {
  var el = new El(tag, this);
  if (String(tag).toLowerCase() === "canvas") offscreens.push(el);
  return el;
};
Doc.prototype.querySelectorAll = function (sel) {
  var out = [];
  this._attr.forEach(function (a) {
    if (a.sel === sel || sel === '[' + a.key + '="' + a.val + '"]') out.push(a.el);
  });
  return out;
};
Doc.prototype.querySelector = function (sel) {
  if (sel.charAt(0) === "#") return this.getElementById(sel.slice(1));
  return this.querySelectorAll(sel)[0] || null;
};
/* DOCUMENT-LEVEL LISTENERS ARE KEPT, not dropped. They were a no-op here,
   which was harmless while nothing important hung off one -- and then the
   globe hung its come-back-from-another-tab repaint on visibilitychange
   (meso_globe: a hidden page's canvas can come back empty), a rule no test
   could reach as long as the handler went in the bin. Stored the way the
   window's are, and fired by the run's `docFire`. */
Doc.prototype.addEventListener = function (ev, fn) {
  if (typeof fn !== "function") return;
  (this._h || (this._h = {}))[ev] = (this._h[ev] || []).concat(fn);
};
/* `document.hidden` is a plain property here: a test sets it before it
   fires the event, exactly as the browser would have. */
Doc.prototype.hidden = false;

/* ----------------------------------------------------------------- run */
/**
 * Execute an emitted viewer page under the stub.
 *
 * opts.width/height  size of the plot pane (and of every element's box)
 * opts.boxes         {id: {x, y, width, height}}: a real box for the elements
 *                    whose size the page measures (a slider's handle)
 * opts.storage       a localStorage stand-in shared across runs
 * opts.settle        when false, the ResizeObserver never fires — used to
 *                    reproduce the pre-layout draw the observer exists to fix
 */
function run(html, opts) {
  opts = opts || {};
  var W = opts.width || 1280, H = opts.height || 800;

  var doc = new Doc(html);
  // Give every element a box; the pane is the one that matters for sizing.
  doc._all.forEach(function (el) { el.box = {x: 0, y: 0, width: W, height: H}; });
  var pane = doc.getElementById("plot-pane");
  if (pane) pane.box = {x: 0, y: 0, width: W, height: H};
  // ...and opts.boxes {id: {x, y, width, height}} for the elements whose
  // size a page's own arithmetic reads. With every element the full pane,
  // a slider handle was as wide as its bar: the model page's hourAtX
  // divides by (bar - handle), which came out 0, so every press clamped
  // to the first or last hour and a scaling bug in between could never
  // fail a test.
  Object.keys(opts.boxes || {}).forEach(function (id) {
    var b = opts.boxes[id], el = doc.get(id);
    el.box = {x: b.x || 0, y: b.y || 0,
              width: b.width === undefined ? W : b.width,
              height: b.height === undefined ? H : b.height};
  });

  var raf = [];
  var observers = [];
  var timers = [];
  // Timers are queued, not real. FB.observe debounces its redraw through
  // setTimeout, so a real one would leave the assertions racing the clock.
  //
  // IDS ARE HANDLES, NOT POSITIONS. They used to be the queue index at the
  // time of the push, and settle() splices the queue empty every drain -- so
  // a clearTimeout with an id from an EARLIER drain nulled whatever now sat
  // at that position. FB.observe's debounce does exactly that on every
  // settle (clearTimeout of its last id, then a fresh setTimeout), and the
  // victim was the first timer any page had armed since: the model page's
  // loop interval, killed on the settle that was meant to fire it. A
  // handle looked up in a table cannot hit anything but its own timer.
  var tid = 0;
  var live = {};
  function setT(fn) { var id = ++tid; live[id] = fn; timers.push(id); return id; }
  function clearT(id) { delete live[id]; }
  // AN INTERVAL THAT FIRES ONCE. Without a stub at all, `setInterval` in a
  // page resolves to node's real one and keeps firing for the life of the
  // process -- and a page whose interval REDRAWS (the live sky's clock)
  // grows the ops recorder without bound until v8 runs out of heap. That is
  // not a hypothetical; it is how this stub was found to be missing.
  //
  // Queued once rather than repeated, because settle() drains until nothing
  // new is scheduled and a faithful interval would never let it finish. One
  // firing is also the more useful answer: it proves the page armed its
  // clock and left the census somewhere a test can read, instead of
  // freezing it before the first tick or spinning past it forever.
  function setI(fn) { return setT(fn); }
  function clearI(id) { clearT(id); }

  // Window-level listeners are RECORDED, not dropped. The viewers put real
  // behaviour there -- mouseup ends a drag, keydown opens the polar discs --
  // and a stub that swallows the registration makes a drag impossible to
  // release under test: every later mousemove keeps panning, the hover
  // readout never runs, and the test measures a camera that is still
  // sliding. Dispatch them with r.fire(type, event).
  var winHandlers = {};
  var win = {
    innerWidth: W, innerHeight: H, devicePixelRatio: opts.dpr || 1,
    addEventListener: function (ev, fn) {
      (winHandlers[ev] || (winHandlers[ev] = [])).push(fn);
    },
    removeEventListener: function (ev, fn) {
      var a = winHandlers[ev] || [];
      var i = a.indexOf(fn);
      if (i >= 0) a.splice(i, 1);
    },
    dispatchEvent: function (e) {
      (winHandlers[(e && e.type) || ""] || []).forEach(function (fn) {
        fn.call(win, e);
      });
      return true;
    },
    requestAnimationFrame: function (fn) { raf.push(fn); return raf.length; },
    setTimeout: setT, clearTimeout: clearT,
    setInterval: setI, clearInterval: clearI,
    ResizeObserver: function (fn) {
      this.observe = function (el) { observers.push({fn: fn, el: el}); };
    }
  };
  // NO localStorage unless a test hands one over (opts.storage, anything
  // with getItem/setItem). The pages guard every reach for it, and the
  // guarded path not throwing is what most tests want; a test about what a
  // page KEEPS passes one object to two runs, the way two file:// pages
  // share one store in the app's web profile.
  if (opts.storage) win.localStorage = opts.storage;

  // The page is three <script> blocks: the JSON payload, the inlined core,
  // and the viewer. Concatenating the two code blocks is exactly what the
  // browser does with them.
  var blocks = [];
  var sre = /<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g, sm;
  while ((sm = sre.exec(html))) {
    var tag = sm[0].slice(0, sm[0].indexOf(">"));
    if (/application\/json/.test(tag)) {
      // The payload rides in the page as element text; FB.payload() reads it
      // back through getElementById, so the stub element has to carry it or
      // every viewer boots straight into its "no data baked in" branch.
      var idm = /id="([^"]+)"/.exec(tag);
      if (idm) doc.get(idm[1]).textContent = sm[1];
      continue;
    }
    blocks.push(sm[1]);
  }
  var code = blocks.join("\n;\n");

  // NOTE: there is deliberately no `Image` in here. The globe viewers reach
  // for one and expect the reach to FAIL -- their tile loaders fall through
  // to the field-painting branch when it does, which is how a census of
  // their draws is possible at all -- so handing them a constructor that
  // never fires onload leaves every tile pending and empties the rack. A
  // page that wants a decorative bitmap has to cope with not getting one
  // (live_sky checks `typeof Image` before it asks), which is the same thing
  // a reader on a slow first paint sees.
  var fn = new Function(
    "window", "document", "requestAnimationFrame", "ResizeObserver",
    "devicePixelRatio", "console", "setTimeout", "clearTimeout",
    "setInterval", "clearInterval", "Path2D",
    "var globalThis = window;\n" + code + "\nreturn typeof FB !== 'undefined' ? FB : null;");

  var FB = fn(win, doc, win.requestAnimationFrame, win.ResizeObserver,
              win.devicePixelRatio, console, setT, clearT, setI, clearI,
              Path2D_);

  function settle() {
    // Deliver the observer callback, then drain animation frames and queued
    // timers until nothing new is scheduled — the browser's layout-settled
    // moment. Draining in a loop matters because a debounced redraw schedules
    // from inside a frame callback.
    if (opts.settle !== false) observers.forEach(function (o) { o.fn(); });
    var guard = 0;
    while ((raf.length || timers.length) && guard++ < 200) {
      var frames = raf.splice(0, raf.length);
      frames.forEach(function (f) { f(); });
      var due = timers.splice(0, timers.length);
      due.forEach(function (id) {
        var f = live[id];
        if (!f) return;                 // cleared before it fired
        delete live[id];
        f();
      });
    }
  }
  settle();

  return {
    FB: FB,
    doc: doc,
    // The page's own window. Viewers put their outside-the-page API here
    // (FB_LOAD, FB_LAYER, FB_TAKE_PICK...) -- the same entry points the Qt
    // panel drives -- and a test that can only reach the DOM cannot touch
    // any of it. innerHTML is stored, not parsed, by design (see El), so
    // for a control rack built as markup this is the ONLY road in.
    window: win,
    // Fire a window-level event (mouseup, keydown, resize...) at whatever
    // the page registered for it.
    fire: function (type, ev) {
      var e = ev || {};
      e.type = type;
      if (!e.preventDefault) e.preventDefault = function () {};
      (winHandlers[type] || []).forEach(function (fn) { fn.call(win, e); });
      return (winHandlers[type] || []).length;
    },
    settle: settle,
    // Fire a DOCUMENT-level event (visibilitychange...) at whatever the
    // page registered for it, then drain the frames and timers it
    // scheduled. Returns how many handlers heard it.
    docFire: function (type, ev) {
      var e = ev || {};
      e.type = type;
      if (!e.preventDefault) e.preventDefault = function () {};
      var hs = (doc._h || {})[type] || [];
      hs.forEach(function (fn) { fn.call(doc, e); });
      var guard = 0;
      while ((raf.length || timers.length) && guard++ < 200) {
        raf.splice(0, raf.length).forEach(function (f) { f(); });
        timers.splice(0, timers.length).forEach(function (id) {
          var f = live[id];
          if (!f) return;
          delete live[id];
          f();
        });
      }
      return hs.length;
    },
    // Run the animation frames already queued, and nothing else: a motion
    // frame the page deferred to the next frame (meso_globe motionDraw)
    // lands here, so a test can clear the ops and read the SETTLED frame
    // alone after it.
    frames: function () {
      var f = raf.splice(0, raf.length);
      f.forEach(function (fn) { fn(); });
    },
    canvas: function (id) {
      var el = doc.getElementById(id);
      return {size: [el.width, el.height], ops: (el._ctx || {ops: []}).ops};
    },
    ops: function (id) {
      var el = doc.getElementById(id);
      return (el._ctx || {ops: []}).ops;
    },
    // FORGET EVERY MARK SO FAR, on every canvas there is.
    //
    // A test that repaints in a loop -- panning a camera through a sweep of
    // bearings, stepping a clock -- accumulates the whole history, and the
    // history is the expensive part: seventy frames of a sky page is a
    // gigabyte and node stops. Clearing the one canvas under test is not
    // enough either, because the glyph raster the Sun and Moon are drawn
    // through is an offscreen of its own and nothing names it.
    reset: function () {
      Object.keys(doc._by).forEach(function (k) {
        var el = doc._by[k];
        if (el && el._ctx) el._ctx.ops.length = 0;
      });
      offscreens.forEach(function (el) {
        if (el._ctx) el._ctx.ops.length = 0;
      });
    },
    click: function (sel) {
      var el = doc.querySelector(sel);
      if (!el) throw new Error("no element for " + sel);
      el.dispatch("click", {});
      return el;
    },
    el: function (id) { return doc.getElementById(id); }
  };
}

module.exports = {run: run, Ctx: Ctx, El: El, Doc: Doc};

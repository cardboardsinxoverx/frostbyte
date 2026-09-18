/* Bathymetry front end.

   All coordinate arrays crossing the API boundary are GeoJSON order
   ([lon, lat]); Leaflet wants [lat, lon]. Every conversion between the two is
   marked, because silently mixing them is the classic failure in map code.

   Charts are single-series, so no legend box is needed (the caption names the
   series). Each one ships a crosshair-and-tooltip layer and a table-view twin
   so no value is reachable only by hovering. */

const $ = (s) => document.querySelector(s);
const results = $("#results");
const statusEl = $("#status");

const state = { mode: "point", linePts: [] /* [lon,lat] */, layers: [],
                target: null /* what "Render in FrostByte" would send */ };

/* Leaflet writes stroke/fill as SVG presentation attributes, which do not
   resolve CSS var(), so map vector colours are read out of the stylesheet once
   and passed as literals. */
const css = (name, fallback) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
const COLOR = {
  series: css("--series-1", "#2a78d6"),
  land: css("--land", "#eb6834"),
  muted: css("--muted", "#898781"),
};

/* ---------------------------------------------------------------- map ---- */

const map = L.map("map", { worldCopyJump: true }).setView([33.5, -118.5], 8);

/* A dark basemap, to match the theme and so the depth overlay is the brightest
   thing on screen rather than competing with road fill. Light mode gets the
   plain OSM raster instead.

   Which mode: the RESOLVED theme, not the OS preference -- index.html pins
   data-theme for FrostByte (see its head), and the stylesheet's light block
   yields to that pin the same way.

   Esri's Dark Gray Canvas, base plus its label layer: served without a key,
   which CARTO's dark tiles no longer are -- they came back stamped "API KEY
   REQUIRED" across every tile. The canvas stops at zoom 16 and is stretched
   past that (maxNativeZoom), which for a seabed map is fine: the detail is
   in the overlay, not the streets. */
const pinnedTheme = document.documentElement.dataset.theme;
const darkMode = pinnedTheme === "dark"
  || (pinnedTheme !== "light" && !matchMedia("(prefers-color-scheme: light)").matches);
const ESRI_ATTR = '&copy; <a href="https://www.esri.com/">Esri</a>, HERE, Garmin, '
  + '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
if (darkMode) {
  const canvas = "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/";
  L.tileLayer(canvas + "World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}", {
    maxNativeZoom: 16, maxZoom: 19, attribution: ESRI_ATTR,
  }).addTo(map);
  L.tileLayer(canvas + "World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}", {
    maxNativeZoom: 16, maxZoom: 19, pane: "overlayPane",
  }).addTo(map);
} else {
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, subdomains: "abc",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
}

function clearLayers() {
  state.layers.forEach((l) => map.removeLayer(l));
  state.layers = [];
  $("#legend").hidden = true;
}
/* An answer on screen belongs to one specific point, route or box. Clearing
   the input without clearing the answer leaves the panel contradicting the
   map — "0 points" and a red "needs at least two points" sitting above a
   finished profile, with its track still drawn. So the result, its map layers
   and the status line always go together. */
function clearResults() {
  results.innerHTML = "";
  clearLayers();
  done();
  setTarget(null);
}

/* --------------------------------------------------- render in FrostByte --
   The map finds the place; the product renders it. Without this the user has
   to read coordinates off the map and retype them into the GUI's location
   box, which is both tedious and a chance to fat-finger a sign.

   What we send is exactly what that box accepts, so there is one contract to
   keep, not two: "lat, lon" for a point, space-separated "lat,lon" waypoints
   for a route (the GUI detects those as a route), "bbox:w,s,e,n" for an area. */
let bridge = null;
if (window.qt && window.qt.webChannelTransport) {
  const s = document.createElement("script");
  s.src = "qrc:///qtwebchannel/qwebchannel.js";
  s.onload = () => new QWebChannel(qt.webChannelTransport, (ch) => {
    bridge = ch.objects.frostbyte;
    $("#renderBtn").hidden = false;          // only useful once we can send
  });
  document.head.appendChild(s);
}

function setTarget(t) {
  state.target = t;
  const b = $("#renderBtn");
  if (!b) return;
  b.disabled = !t;
  b.textContent = t
    ? `Render ${{ point: "spot depth", line: "profile", area: "depth map" }[t.mode]} in FrostByte`
    : "Render this in FrostByte";
}

$("#renderBtn").addEventListener("click", () => {
  if (!bridge || !state.target) return;
  bridge.action(JSON.stringify({ kind: "render", ...state.target }));
  busy("Sent to FrostByte — see the Jobs panel.");
  setTimeout(done, 4000);
});
function addLayer(l) {
  l.addTo(map);
  state.layers.push(l);
  return l;
}

/* ------------------------------------------------------------- helpers -- */

async function post(path, body) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({ error: `${r.status} ${r.statusText}` }));
  if (!r.ok) throw new Error(data.error || `${r.status}`);
  return data;
}

const busy = (msg) => {
  statusEl.hidden = false;
  statusEl.className = "status is-busy";
  statusEl.textContent = msg;
};
const fail = (msg) => {
  statusEl.hidden = false;
  statusEl.className = "status is-error";
  statusEl.textContent = msg;
};
const done = () => { statusEl.hidden = true; };

function num(v, d = 0) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
}
const esc = (s) => String(s).replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function notesHtml(notes, extra = []) {
  const all = [...(notes || []), ...extra];
  if (!all.length) return "";
  return `<ul class="notes">${all.map((n) =>
    `<li class="${/uncertain|no data|disagree|on land|check the sign/i.test(n) ? "warn" : ""}">${esc(n)}</li>`
  ).join("")}</ul>`;
}

/* -------------------------------------------------------------- charts -- */

/* Minimal linear scale + axis plumbing shared by the charts below. */
function scale(d0, d1, r0, r1) {
  const span = d1 - d0 || 1;
  return (v) => r0 + ((v - d0) / span) * (r1 - r0);
}
function ticks(lo, hi, count = 5) {
  const span = hi - lo;
  if (!span) return [lo];
  const raw = span / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || mag * 10;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(v);
  return out;
}

/* Attaches a crosshair + tooltip to a chart. `pick` maps an x pixel to
   {cx, cy, html}; the hit rect is the full plot so targets are never pinpoint. */
function attachHover(box, svg, plot, pick) {
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.hidden = true;
  box.appendChild(tip);

  const ns = "http://www.w3.org/2000/svg";
  const line = document.createElementNS(ns, "line");
  line.setAttribute("class", "crosshair");
  line.setAttribute("y1", plot.top);
  line.setAttribute("y2", plot.top + plot.h);
  line.style.display = "none";
  const dot = document.createElementNS(ns, "circle");
  dot.setAttribute("class", "dot");
  dot.setAttribute("r", 4.5);
  dot.style.display = "none";
  svg.append(line, dot);

  const move = (ev) => {
    const rect = svg.getBoundingClientRect();
    const vb = svg.viewBox.baseVal;
    const px = ((ev.clientX - rect.left) / rect.width) * vb.width;
    const hit = pick(px);
    if (!hit) return;
    line.setAttribute("x1", hit.cx);
    line.setAttribute("x2", hit.cx);
    dot.setAttribute("cx", hit.cx);
    dot.setAttribute("cy", hit.cy);
    line.style.display = dot.style.display = "";
    tip.hidden = false;
    tip.innerHTML = hit.html;
    // Keep the tooltip inside the box rather than letting it clip.
    const bx = box.getBoundingClientRect();
    let left = ev.clientX - bx.left + 12;
    if (left + tip.offsetWidth > bx.width - 4) left = ev.clientX - bx.left - tip.offsetWidth - 12;
    tip.style.left = `${Math.max(2, left)}px`;
    tip.style.top = `${Math.max(2, ev.clientY - bx.top - tip.offsetHeight - 8)}px`;
  };
  const leave = () => {
    tip.hidden = true;
    line.style.display = dot.style.display = "none";
  };
  svg.addEventListener("pointermove", move);
  svg.addEventListener("pointerdown", move);
  svg.addEventListener("pointerleave", leave);
}

/* Depth-along-track cross section. Elevation is plotted directly, so deeper is
   lower on the chart and the water column reads as a body of water. */
function profileChart(prof) {
  const W = 620, H = 250;
  const plot = { left: 52, top: 12, w: W - 52 - 12, h: H - 12 - 34 };
  const dist = prof.distance_m.map((m) => m / 1000);
  const elev = prof.samples.map((s) => s.elevation_m);
  const finite = elev.filter((e) => e !== null);
  if (!finite.length) return "<p class='sub'>No data along this line.</p>";

  const yLo = Math.min(...finite, 0), yHi = Math.max(...finite, 0);
  const pad = (yHi - yLo) * 0.06 || 1;
  const x = scale(0, dist[dist.length - 1], plot.left, plot.left + plot.w);
  const y = scale(yLo - pad, yHi + pad, plot.top + plot.h, plot.top);

  // Split into runs of consecutive valid samples so gaps stay gaps.
  const runs = [];
  let run = null;
  elev.forEach((e, i) => {
    if (e === null) { run = null; return; }
    if (!run) { run = []; runs.push(run); }
    run.push(i);
  });

  const water = runs.map((r) => {
    const top = r.map((i) => `${x(dist[i])},${y(Math.min(elev[i], 0))}`).join(" L");
    return `<path class="water" d="M${x(dist[r[0]])},${y(0)} L${top} L${x(dist[r[r.length - 1]])},${y(0)} Z"/>`;
  }).join("");

  const seabed = runs.map((r) =>
    `<path class="seabed" d="M${r.map((i) => `${x(dist[i])},${y(elev[i])}`).join(" L")}"/>`
  ).join("");

  // Land stretches get the warm hue as emphasis, echoed by the note text.
  const landRuns = [];
  let lr = null;
  elev.forEach((e, i) => {
    if (e === null || e < 0) { lr = null; return; }
    if (!lr) { lr = []; landRuns.push(lr); }
    lr.push(i);
  });
  const land = landRuns.filter((r) => r.length > 1).map((r) =>
    `<path class="landline" d="M${r.map((i) => `${x(dist[i])},${y(elev[i])}`).join(" L")}"/>`
  ).join("");

  const yT = ticks(yLo, yHi, 5), xT = ticks(0, dist[dist.length - 1], 6);
  const grid = yT.map((t) =>
    `<line class="gridline" x1="${plot.left}" x2="${plot.left + plot.w}" y1="${y(t)}" y2="${y(t)}"/>
     <text class="tick" x="${plot.left - 7}" y="${y(t) + 3.5}" text-anchor="end">${num(t)}</text>`
  ).join("");
  const xax = xT.map((t) =>
    `<text class="tick" x="${x(t)}" y="${plot.top + plot.h + 15}" text-anchor="middle">${num(t, t < 10 ? 1 : 0)}</text>`
  ).join("");

  // Direct-label only the extreme, never every point.
  const di = elev.indexOf(Math.min(...finite));
  const deep = `<circle class="dot" cx="${x(dist[di])}" cy="${y(elev[di])}" r="3.5"/>
    <text class="direct" x="${x(dist[di])}" y="${y(elev[di]) + 15}"
      text-anchor="${x(dist[di]) > plot.left + plot.w * 0.7 ? "end" : "middle"}">${num(-elev[di])} m</text>`;

  const svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img"
      aria-label="Seabed profile along the track, ${num(prof.total_m / 1000, 1)} kilometers">
    ${grid}
    ${water}${seabed}${land}
    <line class="sealevel" x1="${plot.left}" x2="${plot.left + plot.w}" y1="${y(0)}" y2="${y(0)}"/>
    <text class="axis-label" x="${plot.left + plot.w}" y="${y(0) - 5}" text-anchor="end">sea level</text>
    ${deep}
    <line class="axis" x1="${plot.left}" x2="${plot.left}" y1="${plot.top}" y2="${plot.top + plot.h}"/>
    <line class="axis" x1="${plot.left}" x2="${plot.left + plot.w}" y1="${plot.top + plot.h}" y2="${plot.top + plot.h}"/>
    ${xax}
    <text class="axis-label" x="${plot.left + plot.w / 2}" y="${H - 2}" text-anchor="middle">distance (km)</text>
    <text class="axis-label" x="10" y="${plot.top + plot.h / 2}" text-anchor="middle"
      transform="rotate(-90 10 ${plot.top + plot.h / 2})">elevation (m)</text>
  </svg>`;

  return { svg, hook: (box) => {
    const el = box.querySelector("svg");
    attachHover(box, el, plot, (px) => {
      let best = -1, bd = Infinity;
      dist.forEach((d, i) => {
        if (elev[i] === null) return;
        const dd = Math.abs(x(d) - px);
        if (dd < bd) { bd = dd; best = i; }
      });
      if (best < 0) return null;
      const e = elev[best];
      const s = prof.samples[best];
      return {
        cx: x(dist[best]), cy: y(e),
        html: `<strong>${e < 0 ? `${num(-e)} m deep` : `${num(e)} m above sea level`}</strong><br>
               ${num(dist[best], 2)} km along track<br>
               ${num(prof.points[best][1], 4)}, ${num(prof.points[best][0], 4)}
               ${s.resolution_m ? `<br>~${num(s.resolution_m)} m cell` : ""}`,
      };
    });
  }};
}

function profileTable(prof) {
  const rows = prof.samples.map((s, i) => `<tr>
    <td>${num(prof.distance_m[i] / 1000, 2)}</td>
    <td>${num(prof.points[i][1], 4)}</td>
    <td>${num(prof.points[i][0], 4)}</td>
    <td>${s.elevation_m === null ? "—" : num(s.elevation_m, 1)}</td>
    <td>${s.depth_m === null || s.depth_m === undefined ? "—" : num(s.depth_m, 1)}</td>
  </tr>`).join("");
  return `<details class="tableview"><summary>Table view (${prof.samples.length} samples)</summary>
    <div class="scrolly"><table class="data">
      <thead><tr><th>km</th><th>lat</th><th>lon</th><th>elev m</th><th>depth m</th></tr></thead>
      <tbody>${rows}</tbody></table></div></details>`;
}

/* Hypsometric curve: how much area lies at or below each elevation. */
function hypsoChart(h) {
  const W = 620, H = 210;
  const plot = { left: 56, top: 12, w: W - 56 - 12, h: H - 12 - 34 };
  const ax = h.cumulative_area_km2, ev = h.elevation_m;
  const x = scale(0, Math.max(...ax), plot.left, plot.left + plot.w);
  const y = scale(Math.min(...ev), Math.max(...ev), plot.top + plot.h, plot.top);

  const path = ax.map((a, i) => `${x(a)},${y(ev[i])}`).join(" L");
  const yT = ticks(Math.min(...ev), Math.max(...ev), 4);
  const xT = ticks(0, Math.max(...ax), 5);
  const grid = yT.map((t) =>
    `<line class="gridline" x1="${plot.left}" x2="${plot.left + plot.w}" y1="${y(t)}" y2="${y(t)}"/>
     <text class="tick" x="${plot.left - 7}" y="${y(t) + 3.5}" text-anchor="end">${num(t)}</text>`
  ).join("");
  const xax = xT.map((t) =>
    `<text class="tick" x="${x(t)}" y="${plot.top + plot.h + 15}" text-anchor="middle">${num(t, t < 10 ? 1 : 0)}</text>`
  ).join("");

  const svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img"
      aria-label="Hypsometric curve: cumulative area against elevation">
    ${grid}
    <path class="curve" d="M${path}"/>
    <line class="sealevel" x1="${plot.left}" x2="${plot.left + plot.w}" y1="${y(0)}" y2="${y(0)}"/>
    <line class="axis" x1="${plot.left}" x2="${plot.left}" y1="${plot.top}" y2="${plot.top + plot.h}"/>
    <line class="axis" x1="${plot.left}" x2="${plot.left + plot.w}" y1="${plot.top + plot.h}" y2="${plot.top + plot.h}"/>
    ${xax}
    <text class="axis-label" x="${plot.left + plot.w / 2}" y="${H - 2}" text-anchor="middle">cumulative area (km²)</text>
    <text class="axis-label" x="10" y="${plot.top + plot.h / 2}" text-anchor="middle"
      transform="rotate(-90 10 ${plot.top + plot.h / 2})">elevation (m)</text>
  </svg>`;

  return { svg, hook: (box) => {
    attachHover(box, box.querySelector("svg"), plot, (px) => {
      let best = 0, bd = Infinity;
      ax.forEach((a, i) => { const d = Math.abs(x(a) - px); if (d < bd) { bd = d; best = i; } });
      return {
        cx: x(ax[best]), cy: y(ev[best]),
        html: `<strong>${num(ax[best], 1)} km²</strong> at or below<br>${num(ev[best])} m`,
      };
    });
  }};
}

/* Seabed orientation. One hue for every bar: the categories are compass
   sectors, so shading them by value would double-encode the bar length. */
function aspectChart(rose) {
  const keys = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
  const vals = keys.map((k) => rose[k] || 0);
  const maxV = Math.max(...vals, 0.01);
  const rowH = 20, W = 620, H = keys.length * rowH + 8;
  const left = 30, barW = W - left - 54;

  const bars = keys.map((k, i) => {
    const w = (vals[i] / maxV) * barW;
    const yy = i * rowH + 4;
    return `<text class="tick" x="${left - 7}" y="${yy + 11}" text-anchor="end">${k}</text>
      <rect class="bar" x="${left}" y="${yy}" width="${Math.max(w, 1)}" height="${rowH - 8}" rx="4"/>
      <text class="direct" x="${left + Math.max(w, 1) + 6}" y="${yy + 11}">${num(vals[i] * 100, 1)}%</text>`;
  }).join("");

  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img"
      aria-label="Share of seabed facing each compass direction">${bars}</svg>`;
}

/* The curve has no direct labels, so without this its values would be
   reachable only by hovering. Sampled every few steps to stay readable. */
function hypsoTable(h) {
  const step = Math.max(1, Math.round(h.elevation_m.length / 20));
  const rows = h.elevation_m.map((e, i) => [e, h.cumulative_area_km2[i], i])
    .filter(([, , i]) => i % step === 0 || i === h.elevation_m.length - 1)
    .map(([e, a]) => `<tr><td>${num(e, 1)}</td><td>${num(a, 2)}</td>
      <td>${num((a / h.total_area_km2) * 100, 1)}</td></tr>`).join("");
  return `<details class="tableview"><summary>Table view — hypsometry</summary>
    <div class="scrolly"><table class="data">
      <thead><tr><th>elevation m</th><th>area at or below km²</th><th>% of area</th></tr></thead>
      <tbody>${rows}</tbody></table></div></details>`;
}

function statsTable(stats) {
  const rows = [
    ["Depth", stats.depth_m, "m"],
    ["Slope", stats.slope_deg, "°"],
    ["TRI", stats.tri_m, "m"],
    ["VRM", stats.vrm, ""],
  ].filter(([, s]) => s).map(([name, s, u]) => `<tr>
      <td>${name}${u ? ` (${u})` : ""}</td>
      <td>${num(s.min, 2)}</td><td>${num(s.p10, 2)}</td><td>${num(s.median, 2)}</td>
      <td>${num(s.mean, 2)}</td><td>${num(s.p90, 2)}</td><td>${num(s.max, 2)}</td>
      <td>${num(s.std, 2)}</td></tr>`).join("");
  return `<details class="tableview" open><summary>Table view — full statistics</summary>
    <table class="data"><thead><tr><th>measure</th><th>min</th><th>p10</th><th>median</th>
      <th>mean</th><th>p90</th><th>max</th><th>sd</th></tr></thead>
    <tbody>${rows}</tbody></table></details>`;
}

/* ------------------------------------------------------------ renderers - */

function renderPoint(d) {
  const hero = d.elevation_m === null
    ? `<div class="hero">no data</div>`
    : d.is_land
      ? `<div class="hero is-land">${num(d.elevation_m, 1)}<span class="unit"> m above sea level</span></div>`
      : `<div class="hero">${num(d.depth_m, 1)}<span class="unit"> m deep</span></div>`;

  const cc = d.cross_check;
  results.innerHTML = `<div class="card">
    <h2>Spot depth</h2>
    ${hero}
    <div class="sub mono">${esc(d.formatted)}</div>
    <dl class="kv" style="margin-top:10px">
      <dt>Source</dt><dd>${esc(d.source || "—")}</dd>
      <dt>Cell size</dt><dd class="mono">${d.resolution_m ? `~${num(d.resolution_m)} m` : "—"}</dd>
      ${cc && cc.elevation_m !== null && cc.elevation_m !== undefined
        ? `<dt>Cross-check</dt><dd class="mono">${esc(cc.source)}: ${num(cc.elevation_m, 1)} m${
            cc.difference_m !== undefined ? ` (${num(cc.difference_m, 1)} m apart)` : ""}</dd>` : ""}
    </dl>
    ${notesHtml(d.notes)}
  </div>`;
}

function renderProfile(prof) {
  const s = prof.summary;
  const chart = profileChart(prof);
  results.innerHTML = `<div class="card">
    <h2>Profile along track</h2>
    <div class="tiles">
      <div class="tile"><div class="k">Length</div><div class="v">${num(s.length_km, 2)}<span class="unit"> km</span></div></div>
      <div class="tile"><div class="k">Deepest</div><div class="v">${num(s.max_depth_m)}<span class="unit"> m</span></div></div>
      <div class="tile"><div class="k">Shallowest</div><div class="v">${num(s.min_depth_m)}<span class="unit"> m</span></div></div>
      <div class="tile"><div class="k">Mean depth</div><div class="v">${num(s.mean_depth_m)}<span class="unit"> m</span></div></div>
    </div>
    <h3>Seabed cross-section</h3>
    <figure><figcaption>Seabed elevation along the track. Warm segments are above sea level.</figcaption>
      <div class="chartbox">${typeof chart === "string" ? chart : chart.svg}</div></figure>
    ${profileTable(prof)}
    <dl class="kv" style="margin-top:10px">
      <dt>Sources</dt><dd>${esc((prof.sources || []).join(", ") || "—")}</dd>
      <dt>Sample spacing</dt><dd class="mono">${num(prof.spacing_m)} m</dd>
      ${prof.resolution_m ? `<dt>Cell size</dt><dd class="mono">${num(prof.resolution_m.min)}–${num(prof.resolution_m.max)} m</dd>` : ""}
    </dl>
    ${notesHtml(prof.notes)}
  </div>`;
  if (typeof chart !== "string") chart.hook(results.querySelector(".chartbox"));
}

function renderArea(a) {
  const st = a.stats;
  const d = st.depth_m, sl = st.slope_deg;
  const hyp = st.hypsometry ? hypsoChart(st.hypsometry) : null;

  results.innerHTML = `<div class="card">
    <h2>Area summary</h2>
    <div class="tiles">
      <div class="tile"><div class="k">Area</div><div class="v">${num(st.area_km2, 1)}<span class="unit"> km²</span></div></div>
      <div class="tile"><div class="k">Water</div><div class="v">${num(st.water_fraction * 100)}<span class="unit"> %</span></div></div>
      <div class="tile"><div class="k">Mean depth</div><div class="v">${d ? num(d.mean) : "—"}<span class="unit"> m</span></div></div>
      <div class="tile"><div class="k">Deepest</div><div class="v">${d ? num(d.max) : "—"}<span class="unit"> m</span></div></div>
      <div class="tile"><div class="k">Water volume</div><div class="v">${num(st.water_volume_km3, 2)}<span class="unit"> km³</span></div></div>
      <div class="tile"><div class="k">Mean slope</div><div class="v">${sl ? num(sl.mean, 2) : "—"}<span class="unit"> °</span></div></div>
    </div>

    ${hyp ? `<h3>Hypsometric curve</h3>
      <figure><figcaption>Cumulative area at or below each elevation.</figcaption>
        <div class="chartbox" id="hypBox">${hyp.svg}</div></figure>
      ${hypsoTable(st.hypsometry)}` : ""}

    ${st.aspect_summary && Object.keys(st.aspect_summary).length ? `<h3>Seabed orientation</h3>
      <figure><figcaption>Share of seabed facing each compass sector (downslope).</figcaption>
        ${aspectChart(st.aspect_summary)}</figure>` : ""}

    <h3>Terrain</h3>
    <dl class="kv">
      <dt>Ruggedness (TRI)</dt><dd class="mono">${st.tri_m ? `mean ${num(st.tri_m.mean, 1)} m` : "—"}</dd>
      <dt>Ruggedness (VRM)</dt><dd class="mono">${st.vrm ? `mean ${num(st.vrm.mean, 4)}` : "—"}</dd>
      <dt>Grid</dt><dd class="mono">${st.grid.width}×${st.grid.height}, ~${num(st.cell_size_m.x_min)}×${num(st.cell_size_m.y)} m cells</dd>
      <dt>Source</dt><dd>${esc(st.grid.source)}</dd>
    </dl>
    ${statsTable(st)}
    ${notesHtml(a.notes)}
  </div>`;
  if (hyp) hyp.hook($("#hypBox"));
}

function showOverlay(a) {
  const p = a.preview;
  if (!p) return;
  addLayer(L.imageOverlay(`data:image/png;base64,${p.png_base64}`, p.bounds, { opacity: 0.78 }));
  const lg = $("#legend");
  lg.hidden = false;
  lg.querySelector(".legend-title").textContent = p.label;
  lg.querySelector(".legend-ramp").style.background =
    `linear-gradient(to right, ${p.stops.map((s) => `${s.color} ${(s.pos * 100).toFixed(1)}%`).join(", ")})`;
  const ends = lg.querySelectorAll(".legend-ends span");
  ends[0].textContent = `${num(p.vmin)} m`;
  ends[1].textContent = `${num(p.vmax)} m`;
}

function showContours(fc) {
  if (!fc || !fc.features || !fc.features.length) return;
  addLayer(L.geoJSON(fc, {
    style: { color: COLOR.muted, weight: 0.9, opacity: 0.75 },
    onEachFeature: (f, l) => l.bindTooltip(f.properties.label, { sticky: true }),
  }));
}

/* ------------------------------------------------------------- actions -- */

async function doPoint(lat, lon, { fit = true } = {}) {
  busy("Looking up depth…");
  clearLayers();
  addLayer(L.circleMarker([lat, lon], {  // Leaflet order: lat, lon
    radius: 6, color: COLOR.series, weight: 2, fillOpacity: 0.35,
  }));
  if (fit) map.setView([lat, lon], Math.max(map.getZoom(), 10));
  try {
    renderPoint(await post("/api/point", { lat, lon }));
    setTarget({ mode: "point", location: `${lat.toFixed(5)}, ${lon.toFixed(5)}` });
    done();
  } catch (e) { fail(e.message); }
}

async function doProfile(coords, { fit = true } = {}) {
  busy(`Sampling ${coords.length}-point track…`);
  clearLayers();
  const latlngs = coords.map(([lon, lat]) => [lat, lon]);  // GeoJSON -> Leaflet
  addLayer(L.polyline(latlngs, { color: COLOR.series, weight: 3 }));
  if (fit) map.fitBounds(L.latLngBounds(latlngs).pad(0.15));
  try {
    renderProfile(await post("/api/profile", { coords, samples: 200 }));
    // lat,lon per waypoint — human order, matching what the GUI box expects.
    setTarget({ mode: "line",
                location: coords.map(([lon, lat]) =>
                  `${lat.toFixed(5)},${lon.toFixed(5)}`).join(" ") });
    done();
  } catch (e) { fail(e.message); }
}

async function doArea(bbox, { fit = true } = {}) {
  const [w, s, e, n] = bbox;
  busy("Fetching grid and computing terrain…");
  clearLayers();
  addLayer(L.rectangle([[s, w], [n, e]], {  // Leaflet order: [[lat,lon],…]
    color: COLOR.series, weight: 2, fill: false,
  }));
  if (fit) map.fitBounds([[s, w], [n, e]], { padding: [20, 20] });
  try {
    const a = await post("/api/area", {
      bbox, max_px: 384, want: ["stats", "contours", "preview"],
    });
    showOverlay(a);
    showContours(a.contours);
    renderArea(a);
    setTarget({ mode: "area",
                location: `bbox:${w.toFixed(4)},${s.toFixed(4)},`
                          + `${e.toFixed(4)},${n.toFixed(4)}` });
    done();
  } catch (e) { fail(e.message); }
}

/* Dispatch a resolved location to whichever query its geometry implies. */
function runResolved(res) {
  const g = res.geometry;
  if (g.type === "Point") {
    const [lon, lat] = g.coordinates;
    return doPoint(lat, lon);
  }
  if (g.type === "LineString") return doProfile(g.coordinates);
  if (g.type === "MultiLineString") return doProfile(g.coordinates.flat());
  if (g.type === "Polygon" || g.type === "MultiPolygon") {
    const ring = g.type === "Polygon" ? g.coordinates[0] : g.coordinates.flat(2);
    const lons = ring.map((p) => p[0]), lats = ring.map((p) => p[1]);
    return doArea([Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)]);
  }
  fail(`Cannot query a ${g.type}.`);
}

/* The resolve step always reports how it read the input and offers the
   alternatives, so a sign or order mistake is visible before the depth is. */
function showResolution(res) {
  const wrap = document.createElement("div");
  wrap.className = "card";
  wrap.innerHTML = `<h2>Read as</h2>
    <div><strong>${esc(res.label)}</strong></div>
    <div class="sub">${esc(res.how)} · ${esc(res.kind)}</div>
    ${notesHtml(res.warnings)}
    ${res.candidates && res.candidates.length ? `<div class="sub" style="margin-top:8px">Did you mean:</div>
      <ul class="cands">${res.candidates.map((c, i) =>
        `<li><button type="button" data-cand="${i}">${esc(c.label)}</button></li>`).join("")}</ul>` : ""}`;
  results.prepend(wrap);
  wrap.querySelectorAll("[data-cand]").forEach((b) => {
    b.addEventListener("click", () => {
      const c = res.candidates[Number(b.dataset.cand)];
      runResolved(c).then(() => showResolution({ ...c, warnings: [], candidates: [] }));
    });
  });
}

$("#findForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const text = $("#q").value.trim();
  if (!text) return;
  busy("Resolving location…");
  let res;
  try {
    res = await post("/api/resolve", { text });
  } catch (e) { return fail(e.message); }
  await runResolved(res);
  showResolution(res);
});

/* --------------------------------------------------------- map drawing -- */

function setMode(mode) {
  state.mode = mode;
  document.querySelectorAll(".mode").forEach((b) =>
    b.classList.toggle("is-on", b.dataset.mode === mode));
  $("#lineTools").hidden = mode !== "line";
  $("#hint").textContent = {
    point: "Click the map for a spot depth, or type a location above.",
    line: "Click along a route to place points, then Finish profile. Double-click also finishes.",
    area: "Shift-drag on the map to draw a box, or type bbox:west,south,east,north above.",
  }[mode];
  resetLine();
  // Same reason as the Clear button: a profile card left standing while the
  // user is now in Point mode describes something they can no longer see.
  clearResults();
}
document.querySelectorAll(".mode").forEach((b) =>
  b.addEventListener("click", () => setMode(b.dataset.mode)));

let lineLayer = null;
function resetLine() {
  state.linePts = [];
  if (lineLayer) { map.removeLayer(lineLayer); lineLayer = null; }
  $("#lineCount").textContent = "0 points";
}
function drawLine() {
  const latlngs = state.linePts.map(([lon, lat]) => [lat, lon]);
  if (lineLayer) map.removeLayer(lineLayer);
  lineLayer = L.polyline(latlngs, { color: COLOR.land, weight: 3, dashArray: "5,5" }).addTo(map);
  $("#lineCount").textContent = `${state.linePts.length} point${state.linePts.length === 1 ? "" : "s"}`;
}
$("#finishLine").addEventListener("click", () => {
  if (state.linePts.length < 2) return fail("A profile needs at least two points.");
  const pts = state.linePts.slice();
  resetLine();
  doProfile(pts, { fit: false });
});
$("#clearLine").addEventListener("click", () => { resetLine(); clearResults(); });

map.on("click", (ev) => {
  const { lat, lng } = ev.latlng;
  if (state.mode === "point") return doPoint(lat, lng, { fit: false });
  if (state.mode === "line") {
    state.linePts.push([lng, lat]);  // store GeoJSON order
    drawLine();
  }
});
map.on("dblclick", (ev) => {
  if (state.mode !== "line") return;
  L.DomEvent.stop(ev);
  if (state.linePts.length >= 2) $("#finishLine").click();
});

/* Shift-drag box select. Leaflet's BoxZoom handler (on by default) already
   owns this gesture and reports the drawn bounds, so the analysis piggybacks on
   its event; the accompanying zoom-to-box is the behaviour we want anyway. */
map.on("boxzoomend", (ev) => {
  if (state.mode !== "area") return;
  const b = ev.boxZoomBounds;
  doArea([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()], { fit: false });
});

/* ---------------------------------------------------------------- init -- */

(async () => {
  try {
    const info = await (await fetch("/api/info")).json();
    $("#disclaimer").textContent = info.disclaimer;
    $("#helpList").innerHTML = info.input_help.map((h) =>
      `<dt>${esc(h.label)}</dt><dd><code>${esc(h.example)}</code></dd>`).join("");
  } catch { /* the app still works without the help text */ }
})();

setMode("point");

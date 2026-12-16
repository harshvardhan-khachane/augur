/* augur UI — no build step, no dependencies. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));
const pct = (x) => (x == null ? "—" : Math.round(x * 100) + "%");
const clamp = (x, a, b) => Math.max(a, Math.min(b, x));

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || (opts.body ? "POST" : "GET"),
    headers: { "Content-Type": "application/json" },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && (data.detail || data.error)) || r.statusText);
  return data;
}

const SIG = {
  pain: { label: "Pain", c: "var(--sig-pain)" },
  wish: { label: "Wish", c: "var(--sig-wish)" },
  ask: { label: "Asking", c: "var(--sig-ask)" },
  switch: { label: "Switching", c: "var(--sig-switch)" },
  wtp: { label: "Will pay", c: "var(--sig-wtp)" },
  praise: { label: "Praise", c: "var(--sig-praise)" },
  info: { label: "Neutral", c: "var(--sig-info)" },
};
const DEMAND = ["pain", "wish", "ask", "switch", "wtp"];
const SRC = { hackernews: "Hacker News", github: "GitHub", stackexchange: "Stack Exchange", appstore: "App Store", playstore: "Google Play", news: "News", web: "Web", reddit: "Reddit" };
const BUSY = new Set(["queued", "running", "analyzing", "refining", "waiting", "enriching"]);
const STATUS_TEXT = { queued: "queued", waiting: "waiting for the LLM", running: "collecting", analyzing: "analyzing", refining: "refining with Laya", enriching: "writing with LLM", ready: "ready", error: "error", new: "new" };
const EXAMPLES = [
  { q: "Palantir-style data platform for Indian government", m: "in" },
  { q: "GST and invoicing for kirana stores", m: "in" },
  { q: "AI scribe for doctors", m: "global" },
  { q: "invoicing for freelancers", m: "global" },
  { q: "practice management for CA firms", m: "in" },
  { q: "drone analytics for agriculture", m: "in" },
  { q: "observability for AI agents", m: "global" },
];
const DISCOVER_EX = [
  { q: "defense and govtech", m: "in" },
  { q: "healthcare", m: "in" },
  { q: "developer tools", m: "global" },
  { q: "", m: "global", label: "anything (global)" },
];

const state = {
  meta: null, projects: [], route: {}, pid: null, proj: null, themes: [], ideas: [], comps: [],
  events: [], lastEvent: 0, pollTimer: null, refreshTimer: null,
  ui: { mode: "deep", market: "global", depth: "standard", llm: null, sources: null, kw: "",
        ev: { signal: "demand", source: "", sort: "signal", q: "", offset: 0, theme: 0 }, theme: null },
};

/* ------------------------------------------------------------------ layout helpers */
const MOBILE_MQ = matchMedia("(max-width: 900px)"); // keep in sync with style.css
// Desktop scrolls inside #main (sidebar stays put); phones scroll the document so browser bars can collapse.
const scroller = () => (MOBILE_MQ.matches ? document.scrollingElement : $("#main"));

function setNav(open) {
  document.body.classList.toggle("nav-open", open);
  $("#navbtn").setAttribute("aria-expanded", String(open));
}
$("#navbtn").onclick = () => setNav(!document.body.classList.contains("nav-open"));
$("#scrim").onclick = () => setNav(false);
$("#side").addEventListener("click", (e) => { if (e.target.closest("a")) setNav(false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") setNav(false); });
MOBILE_MQ.addEventListener("change", () => setNav(false));

/* ------------------------------------------------------------------ tooltip */
const tip = $("#tip");
function placeTip(cx, cy) {
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let x = cx + 14, y = cy + 14;
  if (x + w > innerWidth - 8) x = cx - w - 14;
  if (y + h > innerHeight - 8) y = cy - h - 14;
  tip.style.left = clamp(x, 8, Math.max(8, innerWidth - w - 8)) + "px";
  tip.style.top = clamp(y, 8, Math.max(8, innerHeight - h - 8)) + "px";
}
const hideTip = () => { tip.style.display = "none"; };
document.addEventListener("mouseover", (e) => {
  const t = e.target.closest("[data-tip]");
  if (!t) { hideTip(); return; }
  tip.innerHTML = t.getAttribute("data-tip");
  tip.style.display = "block";
  placeTip(e.clientX, e.clientY);
});
document.addEventListener("mousemove", (e) => { if (tip.style.display === "block") placeTip(e.clientX, e.clientY); });
// A tapped tooltip on a phone would otherwise float in place while the page scrolls under it.
addEventListener("scroll", hideTip, { passive: true, capture: true });
document.addEventListener("click", (e) => {
  $$(".menu.open").forEach((m) => { if (!m.contains(e.target)) m.classList.remove("open"); });
});

function toast(msg, ms = 3200) {
  const t = document.createElement("div");
  t.className = "toast"; t.innerHTML = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), ms);
}

function ago(ts) {
  if (!ts) return "";
  const s = Date.now() / 1000 - ts;
  if (s < 60) return "just now";
  if (s < 3600) return Math.round(s / 60) + "m ago";
  if (s < 86400) return Math.round(s / 3600) + "h ago";
  if (s < 86400 * 30) return Math.round(s / 86400) + "d ago";
  if (s < 86400 * 365) return Math.round(s / 86400 / 30) + "mo ago";
  return (s / 86400 / 365).toFixed(1) + "y ago";
}

/* ------------------------------------------------------------------ charts (SVG, hand-built)
   Charts are drawn at the pixel width of their container, so text stays 11px on a phone and on a
   wide monitor alike instead of a fixed viewBox being scaled. A chart renders as an empty slot
   first; mountCharts() fills it once it is in the DOM and redraws it whenever its width changes. */
const chartBuilders = new Map();
let chartSeq = 0;
const chartRO = new ResizeObserver((entries) => entries.forEach((e) => e.target._draw && e.target._draw()));
function deferChart(build) {
  const id = "ch" + ++chartSeq;
  chartBuilders.set(id, build);
  return `<div class="chart" data-chart="${id}"></div>`;
}
function mountCharts(root = document) {
  root.querySelectorAll("[data-chart]").forEach((el) => {
    const build = chartBuilders.get(el.dataset.chart);
    if (!build) return;
    chartBuilders.delete(el.dataset.chart);
    el._draw = () => {
      const w = Math.floor(el.clientWidth);
      if (!w || Math.abs(w - (el._w || 0)) < 2) return;
      el._w = w;
      el.innerHTML = build(w);
    };
    el._draw();
    chartRO.observe(el);
  });
  chartBuilders.clear(); // anything left belonged to markup that was replaced before it mounted
}
// show the first label, then every step-th, always the last, and skip one that would crowd the last
const labelAt = (i, n, step) => i === n - 1 || (i % step === 0 && n - 1 - i >= step * 0.6);

function lineChart(points, opts = {}) {
  if (!points.length) return `<div class="empty dim">No dated data</div>`;
  return deferChart((W) => lineSVG(points, W, opts));
}
function lineSVG(points, W, { h = 170, yLabel = "", color = "var(--accent)", xFmt = (p) => p.x, tipFmt } = {}) {
  const H = h, pl = 34, pr = 14, pt = 10, pb = 22;
  const max = Math.max(1, ...points.map((p) => p.y));
  const nice = niceMax(max);
  const x = (i) => pl + (i * (W - pl - pr)) / Math.max(1, points.length - 1);
  const y = (v) => pt + (H - pt - pb) * (1 - v / nice);
  const ticks = [0, nice / 2, nice];
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.y).toFixed(1)}`).join("");
  const area = `${path}L${x(points.length - 1).toFixed(1)},${y(0)}L${x(0)},${y(0)}Z`;
  const n = points.length;
  const step = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((W - pl - pr) / 72))));
  const bw = (W - pl - pr) / Math.max(1, n - 1);
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${esc(yLabel)}">
    <g class="grid">${ticks.map((t) => `<line x1="${pl}" x2="${W - pr}" y1="${y(t)}" y2="${y(t)}"/>`).join("")}</g>
    ${ticks.map((t) => `<text x="${pl - 6}" y="${y(t) + 4}" text-anchor="end">${fmtShort(t)}</text>`).join("")}
    <path d="${area}" fill="${color}" opacity="0.12"/>
    <path d="${path}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
    ${points.map((p, i) => labelAt(i, n, step) ? `<text x="${x(i)}" y="${H - 5}" text-anchor="${i === n - 1 && n > 1 ? "end" : "middle"}">${esc(xFmt(p))}</text>` : "").join("")}
    ${points.map((p, i) => `<g class="col" data-tip="${esc(tipFmt ? tipFmt(p) : `<b>${esc(xFmt(p))}</b><br>${fmt(p.y)} ${esc(yLabel)}`)}">
      <rect x="${x(i) - bw / 2}" y="${pt}" width="${bw}" height="${H - pt - pb}" fill="transparent"/>
      <line class="guide" x1="${x(i)}" x2="${x(i)}" y1="${pt}" y2="${H - pb}" stroke="var(--ink-3)" stroke-dasharray="2 3" opacity="0"/>
      <circle class="guide" cx="${x(i)}" cy="${y(p.y)}" r="4" fill="${color}" stroke="var(--panel)" stroke-width="2" opacity="0"/></g>`).join("")}
  </svg>`;
}

function columnChart(points, opts = {}) {
  if (!points.length) return `<div class="empty dim">No data</div>`;
  return deferChart((W) => columnSVG(points, W, opts));
}
function columnSVG(points, W, { h = 170, yLabel = "", color = "var(--accent)", xFmt = (p) => p.x } = {}) {
  const H = h, pl = 40, pr = 6, pt = 10, pb = 22;
  const max = niceMax(Math.max(1, ...points.map((p) => p.y || 0)));
  const n = points.length, slot = (W - pl - pr) / n, bw = Math.max(3, slot - 2);
  const y = (v) => pt + (H - pt - pb) * (1 - v / max);
  const step = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((W - pl - pr) / 58))));
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${esc(yLabel)}">
    <g class="grid">${[0, max / 2, max].map((t) => `<line x1="${pl}" x2="${W - pr}" y1="${y(t)}" y2="${y(t)}"/>`).join("")}</g>
    ${[0, max / 2, max].map((t) => `<text x="${pl - 6}" y="${y(t) + 4}" text-anchor="end">${fmtShort(t)}</text>`).join("")}
    ${points.map((p, i) => {
      const v = p.y || 0, x0 = pl + i * slot + 1, top = y(v), hh = Math.max(0, y(0) - top);
      return `<g data-tip="${esc(`<b>${esc(xFmt(p))}</b><br>${p.y == null ? "n/a" : fmt(v) + " " + esc(yLabel)}${p.partial ? " <span class='dim'>(partial)</span>" : ""}`)}">
        <rect x="${x0}" y="${pt}" width="${slot}" height="${H - pt - pb}" fill="transparent"/>
        <path d="${barPath(x0, top, bw, hh, 3)}" fill="${color}" opacity="${p.partial ? 0.45 : 1}"/></g>`;
    }).join("")}
    ${points.map((p, i) => (i % step === 0) ? `<text x="${pl + i * slot + slot / 2}" y="${H - 5}" text-anchor="middle">${esc(xFmt(p))}</text>` : "").join("")}
  </svg>`;
}

function barPath(x, y, w, h, r) { // rounded top only (data end), anchored to the baseline
  if (h <= 0) return "";
  r = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

function niceMax(v) {
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}
function fmtShort(v) { return v >= 1000 ? (v / 1000).toFixed(v >= 10000 ? 0 : 1) + "k" : String(Math.round(v * 10) / 10); }

function spark(series, w = 70, h = 18) {
  if (!series || !series.length) return "";
  const m = Math.max(1, ...series);
  const pts = series.map((v, i) => `${(i * (w - 2)) / Math.max(1, series.length - 1) + 1},${h - 2 - (v / m) * (h - 4)}`).join(" ");
  return `<svg width="${w}" height="${h}" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="var(--accent)" stroke-width="1.5" stroke-linejoin="round"/></svg>`;
}

function opportunityMap(themes) {
  if (!themes.length) return `<div class="empty"><b>No themes yet</b></div>`;
  return deferChart((W) => mapSVG(themes, W)) +
    `<div class="legend"><span><i style="background:var(--accent)"></i>theme · numbered = top 6 by opportunity score</span><span>bubble size = unmet need (asks, wishes, switching)</span></div>`;
}
function mapSVG(themes, W) {
  // Narrow screens drop the long labels beside the bubbles and list the numbered themes under the chart.
  const narrow = W < 520;
  const H = narrow ? Math.round(clamp(W * 0.82, 240, 330)) : 330, pl = 44, pr = 16, pt = 16, pb = 40;
  const xs = themes.map((t) => Math.log10(1 + (t.size || 1)));
  const xmin = Math.min(...xs), xmax = Math.max(...xs) + 0.0001;
  const yv = (t) => 0.5 * (t.breakdown?.intensity || 0) + 0.5 * (t.breakdown?.wtp || 0);
  const X = (v) => pl + ((v - xmin) / (xmax - xmin || 1)) * (W - pl - pr - 30) + 15;
  const inset = 16; // the largest bubble radius, so bubbles at the extremes stay inside the plot
  const Y = (v) => pt + inset + (1 - v) * (H - pt - pb - 2 * inset);
  const R = (t) => 6 + 10 * clamp(t.breakdown?.gap || 0, 0, 1);
  const top = new Set([...themes].sort((a, b) => b.score - a.score).slice(0, 6).map((t) => t.id));
  const sorted = [...themes].sort((a, b) => R(b) - R(a));
  const mid = Y(0.5), midX = (pl + W - pr) / 2;
  const topItems = themes.filter((t) => top.has(t.id)).sort((a, b) => a.rank - b.rank)
    .map((t) => ({ t, cx: X(Math.log10(1 + t.size)), cy: Y(clamp(yv(t), 0, 1)), r: R(t) }));
  const labels = placeMapLabels(topItems, W, pl, pr, narrow);
  const keyed = labels.skipped.sort((a, b) => a.rank - b.rank);
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="Opportunity map: demand volume versus pain and willingness to pay">
    <g class="grid">${[0, 0.25, 0.5, 0.75, 1].map((v) => `<line x1="${pl}" x2="${W - pr}" y1="${Y(v)}" y2="${Y(v)}"/>`).join("")}</g>
    <line x1="${midX}" x2="${midX}" y1="${pt}" y2="${H - pb}" stroke="var(--grid)" stroke-dasharray="3 4"/>
    <text x="${W - pr - 4}" y="${pt + 12}" text-anchor="end" style="fill:var(--ink-3)">${narrow ? "strong pain · many people ↗" : "many people · strong pain → build here"}</text>
    <text x="${pl}" y="${H - pb + 14}" style="fill:var(--ink-3)">← niche · mild</text>
    ${[0, 0.5, 1].map((v) => `<text x="${pl - 8}" y="${Y(v) + 4}" text-anchor="end">${v === 0 ? "low" : v === 1 ? "high" : "mid"}</text>`).join("")}
    <text x="${(pl + W) / 2}" y="${H - 6}" text-anchor="middle">${W < 420 ? "Demand volume (log) →" : "Demand volume (posts, log scale) →"}</text>
    <text transform="translate(12 ${(pt + H - pb) / 2}) rotate(-90)" text-anchor="middle">Pain + willingness to pay →</text>
    ${sorted.map((t) => {
      const cx = X(Math.log10(1 + t.size)), cy = Y(clamp(yv(t), 0, 1)), r = R(t);
      const tipH = `<b>#${t.rank} ${esc(t.label)}</b><br>Opportunity <b>${Math.round(t.score)}</b> · ${t.size} posts · ${esc(t.confidence)} confidence<br>Pain intensity ${pct(t.breakdown?.intensity)} · will-pay ${pct(t.wtp)} · unmet ${pct(t.breakdown?.gap)}<br><span class="dim">click to open</span>`;
      return `<g style="cursor:pointer" data-tip="${esc(tipH)}" onclick="location.hash='#/p/${state.pid}/themes/${t.id}'">
        <circle cx="${cx}" cy="${cy}" r="${r + 6}" fill="transparent"/>
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="var(--accent)" fill-opacity="${top.has(t.id) ? 0.85 : 0.4}" stroke="var(--panel)" stroke-width="2"/>
      </g>`;
    }).join("")}
    ${themes.filter((t) => top.has(t.id)).map((t) => { // numbers after every bubble, so an overlapping bubble can't hide one
      const cx = X(Math.log10(1 + t.size)), cy = Y(clamp(yv(t), 0, 1));
      return `<text x="${cx}" y="${cy + 4}" text-anchor="middle" style="fill:#fff;font-weight:700;font-size:10.5px;pointer-events:none">${t.rank}</text>`;
    }).join("")}
    ${labels.html}
  </svg>${keyed.length ? `<ol class="mapkey">${keyed.map((t) =>
    `<li onclick="location.hash='#/p/${state.pid}/themes/${t.id}'"><b>${t.rank}</b><span>${esc(t.label)}</span></li>`).join("")}</ol>` : ""}`;
}

// Greedy label placement for the top bubbles: preferred side, then the other side, then nudged up or
// down. A label that fits nowhere is left off the chart and listed under it instead.
function placeMapLabels(items, W, pl, pr, narrow) {
  if (narrow) return { html: "", skipped: items.map((i) => i.t) };
  const boxes = items.map((i) => ({ x0: i.cx - i.r, x1: i.cx + i.r, y0: i.cy - i.r, y1: i.cy + i.r }));
  // a label may touch its own bubble (a nudged label sits beside it), never another bubble or label
  const hit = (b, own) => boxes.some((o, k) => k !== own && b.x0 < o.x1 && b.x1 > o.x0 && b.y0 < o.y1 && b.y1 > o.y0);
  const max = W >= 600 ? 34 : 24, out = [], skipped = [];
  items.forEach((i, idx) => {
    const lab = i.t.label.length > max ? i.t.label.slice(0, max - 1) + "…" : i.t.label;
    const w = lab.length * 6.1, prefRight = i.cx < W * 0.62;
    let placed = null;
    for (const dy of [0, -13, 13]) {
      for (const right of prefRight ? [true, false] : [false, true]) {
        const x0 = right ? i.cx + i.r + 5 : i.cx - i.r - 5 - w, y = i.cy + 4 + dy;
        const b = { x0, x1: x0 + w, y0: y - 10, y1: y + 3 };
        if (b.x0 < pl || b.x1 > W - pr + 8) continue;
        if (!hit(b, idx)) { placed = { x: right ? x0 : x0 + w, y, anchor: right ? "start" : "end", b }; break; }
      }
      if (placed) break;
    }
    if (!placed) { skipped.push(i.t); return; }
    boxes.push(placed.b);
    out.push(`<text x="${placed.x}" y="${placed.y}" text-anchor="${placed.anchor}" style="fill:var(--ink);font-size:11px;pointer-events:none">${esc(lab)}</text>`);
  });
  return { html: out.join(""), skipped };
}

function stackBar(counts, keys) {
  const total = keys.reduce((a, k) => a + (counts[k] || 0), 0) || 1;
  return `<div class="stack">${keys.filter((k) => counts[k]).map((k) =>
    `<i style="width:${(100 * counts[k]) / total}%;background:${SIG[k].c}" data-tip="<b>${SIG[k].label}</b><br>${fmt(counts[k])} (${Math.round((100 * counts[k]) / total)}%)"></i>`).join("")}</div>`;
}

function hbars(items, { color = "var(--accent)", fmtV = fmt } = {}) {
  const max = Math.max(1, ...items.map((i) => i.v));
  return `<div class="hbars">${items.map((i) => `<div class="lab" title="${esc(i.k)}">${esc(i.k)}</div>
    <div data-tip="<b>${esc(i.k)}</b><br>${esc(fmtV(i.v))}"><div class="bar" style="width:${Math.max(2, (100 * i.v) / max)}%;background:${i.c || color}"></div></div>
    <div class="num" style="text-align:right">${esc(fmtV(i.v))}</div>`).join("")}</div>`;
}

function ring(score, size = 52) {
  const r = size / 2 - 4, c = 2 * Math.PI * r, v = clamp(score / 100, 0, 1);
  return `<div class="score-ring" style="width:${size}px;height:${size}px" data-tip="Opportunity score ${Math.round(score)}/100"><svg width="${size}" height="${size}">
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--raised)" stroke-width="4"/>
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--accent)" stroke-width="4" stroke-linecap="round"
      stroke-dasharray="${c * v} ${c}" transform="rotate(-90 ${size / 2} ${size / 2})"/></svg><span>${Math.round(score)}</span></div>`;
}

/* ------------------------------------------------------------------ sidebar */
async function loadMeta() {
  try { state.meta = await api("/api/meta"); } catch { state.meta = null; }
  renderEngines();
}
function renderEngines() {
  const m = state.meta;
  if (!m) return;
  const e = m.engines;
  const row = (ok, name, val) => `<div class="e"><span class="dot ${ok ? "ready" : ""}"></span>${name}<span class="sp"></span><b>${esc(val)}</b></div>`;
  $("#engines").innerHTML =
    row(e.llm.ok, "LLM", e.llm.ok ? shortModel(e.llm.model) : "off") +
    queueRow() +
    row(e.laya.enabled, "Laya", e.laya.enabled ? "on" : "off") +
    row(e.firecrawl, "Scraper", e.firecrawl ? "Firecrawl" : "built-in") +
    row(e.search !== "ddgs", "Search", e.search) +
    row(!!e.head, "Your model", e.head ? `${e.head.n} labels` : "untrained") +
    `<a href="#/settings">⚙ Engines & settings</a>`;
}
// One LLM task runs at a time (server-side queue); show who has it and how many are waiting.
async function loadQueue() {
  try { state.llmq = await api("/api/llm/queue"); } catch { return; }
  renderEngines();
}
// Cancel a task while it waits in the LLM queue: a project's write-up ("llm", id = project) or a question
// ("ask", id = ask job). The progress line re-renders every second, so the button is delegated and the
// pending state lives in state.cancelling.
const cancelKey = (kind, id) => `${kind}:${id}`;
function cancelBtn(kind, id, tipText) {
  const busy = state.cancelling?.has(cancelKey(kind, id));
  return `<button class="btn sm" data-cancel="${kind}" data-id="${esc(id)}" data-tip="${esc(tipText)}" ${busy ? "disabled" : ""}>${busy ? "Cancelling…" : "Cancel"}</button>`;
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-cancel]");
  if (!b || b.disabled) return;
  const { cancel: kind, id } = b.dataset, key = cancelKey(kind, id);
  (state.cancelling ||= new Set()).add(key);
  b.disabled = true; b.textContent = "Cancelling…";
  try {
    await api(kind === "ask" ? `/api/asks/${id}/cancel` : `/api/projects/${id}/llm/cancel`, { method: "POST" });
    toast(kind === "ask" ? "Question cancelled. The evidence below stays." : "Write-up cancelled. The scan results and evidence-based idea cards stay.");
  } catch (err) {
    toast(esc(err.message));
    b.disabled = false; b.textContent = "Cancel";
  } finally {
    state.cancelling.delete(key);
    loadQueue();
  }
});
function describeAhead(ahead) {
  if (!ahead || !ahead.length) return "";
  const f = ahead[0];
  return `${f.running === false ? "next is" : "busy with"} ${f.label}${f.external ? " (from the laptop's terminal)" : ""}${ahead.length > 1 ? `, then ${ahead.length - 1} more` : ""}`;
}
function queueRow() {
  const q = state.llmq || state.meta?.llm_queue;
  if (!q) return "";
  const run = q.running && q.running.running ? q.running : q.external ? { label: q.external.label + " (terminal)" } : null;
  const n = (q.waiting || []).length;
  const val = run ? (n ? `busy · ${n} waiting` : "busy") : n ? `${n} waiting` : "free";
  const tipH = run || n ? `<b>LLM queue</b> · one task at a time<br>${run ? `Now: ${esc(run.label)}${q.running?.secs != null ? ` (${q.running.secs}s)` : ""}<br>` : ""}${(q.waiting || []).map((w, i) => `${i + 1}. ${esc(w.label)}`).join("<br>")}` : "<b>LLM queue</b><br>Nothing running. LLM tasks run one at a time, first come first served.";
  return `<div class="e" data-tip="${esc(tipH)}"><span class="dot ${run || n ? "running" : "ready"}"></span>LLM queue<span class="sp"></span><b>${esc(val)}</b></div>`;
}
function shortModel(m) { m = String(m || ""); return m.length > 16 ? m.slice(0, 15) + "…" : m; }

async function loadProjects() {
  try { state.projects = await api("/api/projects"); } catch { return; }
  renderSidebar();
}
function renderSidebar() {
  const el = $("#plist");
  if (!state.projects.length) { el.innerHTML = `<div class="dim" style="padding:8px 12px;font-size:12.5px">No projects yet.</div>`; return; }
  el.innerHTML = state.projects.map((p) => `<a class="pitem ${p.id === state.pid ? "on" : ""}" href="#/p/${p.id}">
    <div class="t"><span class="dot ${p.busy ? "running" : p.status}"></span>${esc(p.query || "Discover" + (p.market !== "global" ? "" : ""))}${p.mode === "discover" ? ' <span class="tag">discover</span>' : ""}</div>
    <div class="s"><span>${esc(p.market.toUpperCase())}</span><span>·</span><span>${fmt(p.stats?.docs || 0)} docs</span>${p.top_score ? `<span>·</span><span>top ${Math.round(p.top_score)}</span>` : ""}</div></a>`).join("");
}

/* ------------------------------------------------------------------ router */
function parseRoute() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (parts[0] === "p" && parts[1]) return { view: "project", pid: +parts[1], tab: parts[2] || "overview", sub: parts[3] };
  if (parts[0] === "settings") return { view: "settings" };
  return { view: "home" };
}
async function route() {
  const r = parseRoute();
  const prevPid = state.pid;
  state.route = r;
  if (r.view !== "project") { stopPolling(); state.pid = null; renderSidebar(); scroller().scrollTop = 0; }
  if (r.view === "home") return renderHome();
  if (r.view === "settings") return renderSettings();
  if (r.pid !== prevPid) {
    stopPolling();
    state.pid = r.pid; state.proj = null; state.events = []; state.lastEvent = 0;
    state.ui.ev = { signal: "demand", source: "", sort: "signal", q: "", offset: 0, theme: 0 };
    renderSidebar();
    $("#view").innerHTML = `<div class="empty"><span class="spinner"></span></div>`;
    await loadProject(r.pid);
    await pollEvents(true);
  }
  renderProject();
}
window.addEventListener("hashchange", route);

/* ------------------------------------------------------------------ home */
function renderHome() {
  const m = state.meta || { markets: [], depths: ["quick", "standard", "deep"], sources: [] };
  const ui = state.ui;
  if (!ui.sources) ui.sources = m.sources.filter((s) => s.default).map((s) => s.id);
  const llmOk = m.engines?.llm?.ok;
  const ex = ui.mode === "deep" ? EXAMPLES : DISCOVER_EX;
  $("#view").innerHTML = `
  <div class="hero">
    <h1>${ui.mode === "deep" ? "Which market should we dig into?" : "Find problems worth solving."}</h1>
    <p class="lede">${ui.mode === "deep"
      ? "Augur reads what real people say on Hacker News, GitHub, app stores, Stack Exchange, news and the web, then ranks the pains, maps the competitors and turns the evidence into ideas. Runs on this machine."
      : "Discover mode hunts for <em>“I wish there was…”</em>, <em>“is there a tool…”</em> and <em>“I'd pay for…”</em> across sources, then groups them into opportunities. Leave the sector blank to search everything."}</p>
    <div class="searchbox">
      <div class="top">
        <div class="seg" style="margin-left:4px">
          <button class="${ui.mode === "deep" ? "on" : ""}" data-mode="deep">Deep-dive</button>
          <button class="${ui.mode === "discover" ? "on" : ""}" data-mode="discover">Discover</button>
        </div>
        <input class="q" id="q" autofocus placeholder="${ui.mode === "deep" ? "e.g. Palantir-style analytics for Indian government" : "Optional sector, e.g. healthcare, defense, logistics"}" value="${esc(ui.q || "")}">
        <button class="btn primary" id="go" style="height:40px;padding:0 18px">Research →</button>
      </div>
      <div class="opts">
        <select class="in" id="market" style="height:30px">${m.markets.map((x) => `<option value="${x.code}" ${x.code === ui.market ? "selected" : ""}>${esc(x.name)}</option>`).join("")}</select>
        <div class="seg">${m.depths.map((d) => `<button class="${d === ui.depth ? "on" : ""}" data-depth="${d}">${d}</button>`).join("")}</div>
        <div class="seg" data-tip="${llmOk ? "Write idea cards and a market brief with your local LLM after the scan" : "No LLM server detected. Idea cards will be evidence-only (you can add LLM write-ups later)."}">
          <button class="${ui.llm === false ? "" : "on"}" data-llm="auto">LLM ${llmOk ? "auto" : "(off)"}</button>
          <button class="${ui.llm === false ? "on" : ""}" data-llm="off">no LLM</button>
        </div>
        <input class="in" id="kw" style="height:30px;flex:1;min-width:180px" placeholder="extra keywords / synonyms, comma separated" value="${esc(ui.kw)}">
      </div>
      <div class="srcs">${m.sources.map((s) => `<button class="chip ${ui.sources.includes(s.id) ? "on" : ""}" data-src="${s.id}" ${s.available ? "" : 'data-tip="Needs your Reddit app keys — see Settings"'}>${esc(s.label)}${s.available ? "" : " 🔒"}</button>`).join("")}</div>
    </div>
    <div class="examples">${ex.map((e) => `<button class="chip" data-ex="${esc(e.q)}" data-exm="${e.m}">${esc(e.label || e.q)}${e.m !== "global" ? ` <span class="dim">${e.m.toUpperCase()}</span>` : ""}</button>`).join("")}</div>
  </div>
  ${state.projects.length ? `<div class="recent"><h3>Recent research</h3><div class="cards">${state.projects.slice(0, 9).map(projectCard).join("")}</div></div>` : ""}`;

  const v = $("#view");
  v.querySelectorAll("[data-mode]").forEach((b) => b.onclick = () => { ui.mode = b.dataset.mode; ui.q = $("#q").value; renderHome(); });
  v.querySelectorAll("[data-depth]").forEach((b) => b.onclick = () => { ui.depth = b.dataset.depth; renderHome(); });
  v.querySelectorAll("[data-llm]").forEach((b) => b.onclick = () => { ui.llm = b.dataset.llm === "off" ? false : null; renderHome(); });
  v.querySelectorAll("[data-src]").forEach((b) => b.onclick = () => {
    const id = b.dataset.src;
    const s = m.sources.find((x) => x.id === id);
    if (s && !s.available) { location.hash = "#/settings"; return; }
    ui.sources = ui.sources.includes(id) ? ui.sources.filter((x) => x !== id) : [...ui.sources, id];
    b.classList.toggle("on");
  });
  v.querySelectorAll("[data-ex]").forEach((b) => b.onclick = () => { $("#q").value = b.dataset.ex; ui.market = b.dataset.exm; $("#market").value = ui.market; });
  $("#market").onchange = (e) => ui.market = e.target.value;
  $("#kw").oninput = (e) => ui.kw = e.target.value;
  $("#q").onkeydown = (e) => { if (e.key === "Enter") startScan(); };
  $("#go").onclick = startScan;
  v.querySelectorAll(".pcard").forEach((c) => c.onclick = () => location.hash = `#/p/${c.dataset.id}`);
}

function projectCard(p) {
  return `<div class="pcard" data-id="${p.id}"><div class="t"><span class="dot ${p.busy ? "running" : p.status}"></span>${esc(p.query || "Discover")}</div>
    <div class="m">${esc(p.mode)} · ${esc(p.market.toUpperCase())} · ${esc(p.depth)} · ${fmt(p.stats?.docs || 0)} docs · ${ago(p.updated_at)}</div>
    ${p.top_theme ? `<div class="top">Top: ${esc(p.top_theme)} <b class="num">${Math.round(p.top_score)}</b></div>` : ""}</div>`;
}

async function startScan() {
  const ui = state.ui;
  const q = $("#q").value.trim();
  if (ui.mode === "deep" && !q) { $("#q").focus(); toast("Type a market, product or problem to research"); return; }
  $("#go").disabled = true;
  try {
    const r = await api("/api/projects", { body: { query: q, mode: ui.mode, market: ui.market, depth: ui.depth, sources: ui.sources,
      keywords: ui.kw.split(",").map((s) => s.trim()).filter(Boolean), llm: ui.llm === false ? false : null } });
    ui.q = ""; ui.kw = "";
    await loadProjects();
    location.hash = `#/p/${r.id}`;
  } catch (e) { toast("Couldn't start: " + esc(e.message)); $("#go").disabled = false; }
}

/* ------------------------------------------------------------------ project data + polling */
async function loadProject(pid, silent = false) {
  try {
    const [p, themes, ideas, comps] = await Promise.all([
      api(`/api/projects/${pid}`), api(`/api/projects/${pid}/themes`), api(`/api/projects/${pid}/ideas`), api(`/api/projects/${pid}/competitors`)]);
    if (state.pid !== pid) return;
    Object.assign(state, { proj: p, themes, ideas, comps });
  } catch (e) {
    if (!silent) $("#view").innerHTML = `<div class="empty"><b>Project not found</b>${esc(e.message)}</div>`;
  }
}

function stopPolling() { clearTimeout(state.pollTimer); state.pollTimer = null; }

async function pollEvents(first = false) {
  const pid = state.pid;
  if (!pid) return;
  let r;
  try { r = await api(`/api/projects/${pid}/events?after=${state.lastEvent}`); } catch { return; }
  if (state.pid !== pid) return;
  let refresh = false;
  for (const ev of r.events) {
    state.events.push(ev);
    state.lastEvent = ev.id;
    if (!first && (["pass1", "done", "error"].includes(ev.stage) || (ev.stage === "llm" && ev.level === "success"))) refresh = true;
  }
  const wasBusy = state.proj?.busy;
  if (state.proj) { state.proj.busy = r.busy; state.proj.status = r.status; }
  if (refresh || (wasBusy && !r.busy)) {
    await loadProject(pid, true);
    loadProjects();
    if (!r.busy) loadMeta();
    renderProject(true);
  } else if (!first) {
    updateProgress();
  }
  if (r.busy || BUSY.has(r.status)) state.pollTimer = setTimeout(() => pollEvents(), 1000);
}

function runEvents() {
  // events of the latest run: from the last "Collecting from" marker (or the last enrichment start)
  let start = 0;
  state.events.forEach((e, i) => { if (e.stage === "collect" && e.data && e.data.sources) start = i; });
  return state.events.slice(start);
}

function progressHTML() {
  const p = state.proj;
  if (!p || !(p.busy || BUSY.has(p.status))) return "";
  const evs = runEvents();
  const has = (st) => evs.some((e) => e.stage === st);
  const srcList = (evs.find((e) => e.data && e.data.sources) || {}).data?.sources || [];
  const counts = {};
  evs.filter((e) => e.stage === "source").forEach((e) => counts[e.data.source] = e.data.count);
  const stages = [["collect", "Collect", has("source")], ["embed", "Embed", has("embed")], ["classify", "Classify", has("classify")],
    ["cluster", "Themes", has("cluster")], ["laya", "Laya refine", has("laya")], ["llm", "LLM write-up", has("llm") || has("queue")]];
  let now = 0;
  stages.forEach((s, i) => { if (s[2]) now = i; });
  const last = evs.slice(-14);
  return `<div class="progress" id="progress">
    <div class="row"><span class="spinner"></span><b>${esc(STATUS_TEXT[p.status] || p.status)}…</b><span class="sp"></span><span class="dim mono">${evs.length ? Math.round(evs[evs.length - 1].ts - evs[0].ts) + "s" : ""}</span></div>
    ${p.status === "waiting" ? `<div class="queue"><span>In the LLM queue: ${esc(describeAhead([...evs].reverse().find((e) => e.stage === "queue")?.data?.ahead) || "waiting for a free slot")}. The write-up starts by itself when it's this project's turn.</span>${p.busy ? cancelBtn("llm", p.id, "Take this write-up out of the queue. The scan results and evidence-based idea cards stay.") : ""}</div>` : ""}
    <div class="stages">${stages.map((s, i) => `<span class="stage ${i < now ? "done" : i === now ? "now" : ""}">${s[1]}</span>`).join("")}</div>
    ${srcList.length ? `<div class="srcgrid">${srcList.map((s) => `<div class="srccell ${counts[s] == null ? "pending" : ""}"><span>${esc(SRC[s] || s)}</span><b>${counts[s] == null ? "…" : fmt(counts[s])}</b></div>`).join("")}</div>` : ""}
    <div class="log">${last.map((e) => `<div class="${e.level}">${new Date(e.ts * 1000).toLocaleTimeString()} · ${esc(e.message)}</div>`).join("")}</div>
  </div>`;
}
function updateProgress() {
  const el = $("#progress");
  const html = progressHTML();
  if (el && html) { el.outerHTML = html; const lg = $("#progress .log"); if (lg) lg.scrollTop = lg.scrollHeight; }
  else if (!el && html) renderProject(true);
}

/* ------------------------------------------------------------------ project view */
function renderProject(keepScroll = false) {
  const p = state.proj;
  if (!p) return;
  const sc = scroller(), y = sc.scrollTop;
  const tab = state.route.tab || "overview";
  const st = p.summary?.stats || {};
  const tabs = [["overview", "Overview"], ["ideas", "Ideas", state.ideas.length], ["themes", "Themes", state.themes.length],
    ["competitors", "Competitors", state.comps.length], ["evidence", "Evidence", st.docs], ["market", "Market"], ["ask", "Ask"]];
  const llmOk = state.meta?.engines?.llm?.ok;
  $("#view").innerHTML = `
    <div class="phead">
      <div class="ptitle">
        <h1>${esc(p.query || "Discovery" + (p.mode === "discover" ? " · everything" : ""))}</h1>
        <div class="meta"><span class="dot ${p.busy ? "running" : p.status}"></span><span>${esc(STATUS_TEXT[p.status] || p.status)}</span>
          <span>·</span><span>${esc(p.mode === "discover" ? "Discover" : "Deep-dive")}</span><span>·</span><span>${esc(p.market_info?.name)}</span>
          <span>·</span><span>${esc(p.depth)}</span><span>·</span><span>${fmt(st.docs || 0)} docs</span><span>·</span><span>updated ${ago(p.updated_at)}</span>
          ${p.summary?.engines?.laya ? `<span class="tag">Laya-refined</span>` : ""}${state.ideas.some((i) => i.llm) ? `<span class="tag" style="color:#c4b9ff">LLM write-ups</span>` : ""}</div>
      </div>
      <div class="actions">
        <button class="btn llm" id="enrich" ${p.busy || !state.themes.length ? "disabled" : ""} data-tip="${llmOk ? "Name themes, write idea cards and a market brief with " + esc(state.meta.engines.llm.model) : "Starts your LLM server if llm_autostart is set (Settings); otherwise configure llm_url"}">✦ Write with LLM</button>
        <button class="btn" id="refresh" ${p.busy ? "disabled" : ""} data-tip="Fetch fresh posts and re-analyze (labels kept)">↻ Refresh</button>
        <div class="menu" id="exp"><button class="btn">Export ▾</button><div class="pop">
          <a href="/api/projects/${p.id}/export?fmt=html" target="_blank">Report (HTML)</a>
          <a href="/api/projects/${p.id}/export?fmt=md">Markdown</a>
          <a href="/api/projects/${p.id}/export?fmt=json">JSON (everything)</a>
          ${state.meta?.shared ? "" : '<button id="del" style="color:var(--bad)">Delete project</button>'}</div></div>
      </div>
    </div>
    ${progressHTML()}
    <nav class="tabs">${tabs.map(([k, l, n]) => `<a href="#/p/${p.id}/${k}" class="${tab === k ? "on" : ""}">${l}${n != null ? `<span class="n">${fmt(n)}</span>` : ""}</a>`).join("")}</nav>
    <div id="tab"></div>`;
  $("#exp > .btn").onclick = (e) => { e.stopPropagation(); $("#exp").classList.toggle("open"); };
  if ($("#del")) $("#del").onclick = async () => {
    if (!confirm("Delete this project and all its evidence?")) return;
    try { await api(`/api/projects/${p.id}`, { method: "DELETE" }); await loadProjects(); location.hash = "#/"; } catch (e) { toast(esc(e.message)); }
  };
  $("#refresh").onclick = async () => { try { await api(`/api/projects/${p.id}/refresh`, { body: {} }); state.proj.busy = true; state.proj.status = "running"; renderProject(); pollEvents(); } catch (e) { toast(esc(e.message)); } };
  $("#enrich").onclick = async () => {
    try {
      const r = await api(`/api/projects/${p.id}/enrich`, { body: { top: 5 } });
      state.proj.busy = true; state.proj.status = r.ahead ? "waiting" : "enriching"; renderProject(); pollEvents(); loadQueue();
      toast(r.ahead ? `Queued: ${r.ahead} LLM task${r.ahead > 1 ? "s" : ""} ahead of this one. It starts by itself.` : "Writing with your local LLM — idea cards update as each one finishes");
    }
    catch (e) { toast(esc(e.message)); }
  };
  const T = { overview: tabOverview, ideas: tabIdeas, themes: tabThemes, competitors: tabCompetitors, evidence: tabEvidence, market: tabMarket, ask: tabAsk }[tab] || tabOverview;
  T($("#tab"));
  mountCharts($("#view"));
  const lg = $("#progress .log");
  if (lg) lg.scrollTop = lg.scrollHeight;
  if (keepScroll) sc.scrollTop = y; else sc.scrollTop = 0;
  // keep the active tab visible when the tab strip scrolls sideways on a phone
  const strip = $(".tabs"), on = $(".tabs a.on");
  if (strip && on && strip.scrollWidth > strip.clientWidth) strip.scrollLeft = on.offsetLeft - (strip.clientWidth - on.offsetWidth) / 2;
  // on a single-column layout the theme list sits above the detail: jump to the theme that was picked
  if (tab === "themes" && state.route.sub && !keepScroll && innerWidth <= 1000) $("#tdetail")?.scrollIntoView({ block: "start" });
}

function emptyState() {
  const p = state.proj;
  if (p.busy || BUSY.has(p.status)) return `<div class="empty"><b>Working on it</b>Results appear here as soon as the first pass finishes (usually under a minute).</div>`;
  return `<div class="empty"><b>No opportunity themes found</b>Try a broader topic, add synonyms as keywords, or switch the market to Global.</div>`;
}

/* ---------------- overview */
function tabOverview(el) {
  const p = state.proj, s = p.summary || {}, st = s.stats || {};
  if (!state.themes.length) { el.innerHTML = emptyState(); return; }
  const sig = st.signals || {};
  const demandTotal = DEMAND.reduce((a, k) => a + (sig[k] || 0), 0);
  const srcs = Object.entries(st.sources || {}).sort((a, b) => b[1] - a[1]);
  const trend = (s.trends?.demand || []).map((m) => ({ x: m.month, y: m.count }));
  const b = s.brief;
  const llmOk = state.meta?.engines?.llm?.ok;
  el.innerHTML = `
    <div class="kpis">
      <div class="kpi"><div class="v">${fmt(st.docs)}</div><div class="l">documents read</div><div class="sub">${srcs.length} sources · ${fmt(st.relevant)} on-topic</div></div>
      <div class="kpi"><div class="v">${fmt(st.demand)}</div><div class="l">demand signals</div><div class="sub">pain, wishes, asks, switching, pay talk</div></div>
      <div class="kpi"><div class="v">${fmt(st.themes)}</div><div class="l">opportunity themes</div><div class="sub">top score ${Math.round(state.themes[0]?.score || 0)}</div></div>
      <div class="kpi"><div class="v">${fmt(st.competitors)}</div><div class="l">competitors mapped</div><div class="sub" title="${esc(state.comps.slice(0, 6).map((c) => c.name).join(", "))}">${esc(state.comps.slice(0, 3).map((c) => c.name).join(", "))}</div></div>
      <div class="kpi"><div class="v">${fmt(st.wtp_docs)}</div><div class="l">willingness-to-pay</div><div class="sub">posts that talk money</div></div>
    </div>
    ${b ? `<div class="panel brief" style="margin-bottom:14px"><h3 style="color:#c4b9ff">Market brief · ${esc(shortModel(b.model))}</h3>
      <div class="hl">${esc(b.headline)}</div><p style="margin:8px 0 10px;color:#d6d6d6">${esc(b.summary)}</p>
      <div class="grid g2"><div><h3>Where the money is</h3><div>${esc(b.where_the_money_is)}</div></div>
      <div><h3>Best bets</h3><div class="checks">${(b.best_bets || []).map((x) => `<div class="ok">${esc(x)}</div>`).join("")}</div></div></div>
      ${b.contrarian ? `<p style="margin:10px 0 0" class="muted"><b style="color:var(--ink)">Contrarian:</b> ${esc(b.contrarian)}</p>` : ""}
      ${b.avoid ? `<p style="margin:4px 0 0" class="muted"><b style="color:var(--ink)">Avoid:</b> ${esc(b.avoid)}</p>` : ""}</div>`
      : `<div class="panel cta"><div><b>Evidence-only mode.</b> <span class="muted">Every number, theme and idea below comes from local analysis. ${llmOk ? "Your LLM is up: add plain-English theme names, sharper idea cards and a market brief." : "Start a local LLM (inkling, Ollama, LM Studio) to add written idea cards and a market brief."}</span></div>
        <button class="btn llm" onclick="$('#enrich').click()" ${p.busy ? "disabled" : ""}>✦ Write with LLM</button></div>`}
    <div class="grid g-main" style="margin-bottom:14px">
      <div class="panel"><h2>Opportunity map</h2>${opportunityMap(state.themes)}</div>
      <div class="panel"><div class="row" style="margin-bottom:10px"><h2 style="margin:0">Top ideas</h2><span class="sp"></span><a class="btn sm ghost" href="#/p/${p.id}/ideas">all ${state.ideas.length} →</a></div>
        <div class="grid" style="gap:8px">${state.ideas.slice(0, 4).map((i) => `<a href="#/p/${p.id}/ideas" class="titem" style="grid-template-columns:44px 1fr">
          ${ring(i.score, 40)}<div><div class="lb" style="font-weight:600">${i.llm ? '<span style="color:#c4b9ff">✦</span> ' : ""}${esc(i.title)}</div>
          <div class="mt" style="display:block">${esc((i.data.one_liner || "").slice(0, 140))}</div></div></a>`).join("")}</div></div>
    </div>
    <div class="grid g3">
      <div class="panel"><h2>What people are saying</h2>${stackBar(sig, [...DEMAND, "praise", "info"])}
        <div class="legend">${[...DEMAND, "praise", "info"].filter((k) => sig[k]).map((k) => `<span><i style="background:${SIG[k].c}"></i>${SIG[k].label} <b class="num">${fmt(sig[k])}</b></span>`).join("")}</div>
        <p class="dim" style="font-size:12px;margin:10px 0 0">${pct(demandTotal / Math.max(1, st.relevant || 1))} of on-topic posts carry a demand signal. Classified locally: rules + embeddings${st.laya_docs ? ` + Laya (${st.laya_docs} docs)` : ""}${s.engines?.head ? " + your trained head" : ""}.</p></div>
      <div class="panel"><h2>Sources</h2>${hbars(srcs.map(([k, v]) => ({ k: SRC[k] || k, v })))}</div>
      <div class="panel"><h2>Demand signals per month</h2>${lineChart(trend.slice(-24), { h: 150, yLabel: "demand posts", xFmt: (p) => p.x.slice(2) })}
        <p class="dim" style="font-size:12px;margin:6px 0 0">Dated posts only, last 24 months (app reviews skew recent).</p></div>
    </div>`;
}

/* ---------------- ideas */
function ideaCard(i, full = true) {
  const d = i.data || {}, p = state.proj;
  const t = state.themes.find((x) => x.id === i.theme_id) || {};
  const field = (k, v) => v ? `<div class="k">${k}</div><div>${v}</div>` : "";
  const list = (arr) => arr && arr.length ? `<ul>${arr.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
  const rivals = (d.weaknesses && d.weaknesses.length)
    ? d.weaknesses.map((w) => `<b>${esc(w.name)}</b>${w.rating ? ` <span class="dim">★${(+w.rating).toFixed(1)}</span>` : ""}${w.terms?.length ? ` — weak on ${esc(w.terms.join(", "))}` : w.complaint ? ` — “${esc(w.complaint.slice(0, 120))}”` : ""}`).join("<br>")
    : esc((d.competitors || []).join(", "));
  return `<div class="idea ${i.llm ? "llm" : ""}">
    <div class="ttl"><div class="rank">#${i.rank}</div><div style="flex:1;min-width:0"><h2>${esc(i.title)}</h2><div class="one">${esc(d.one_liner || "")}</div></div>${ring(i.score)}</div>
    <div class="fields">
      ${field("Problem", d.problem ? `<div class="quote">${esc(d.problem)}</div>` : "")}
      ${field("Customer", esc(d.target_customer || (d.target || []).join(", ")))}
      ${field("Wedge", esc(d.wedge))}
      ${field("MVP", list(d.mvp))}
      ${field("Edge", esc(d.differentiation))}
      ${field("Pricing", esc(d.pricing))}
      ${field("Go-to-market", esc(d.go_to_market))}
      ${field("Rivals", rivals)}
    </div>
    ${(d.validation?.length || d.risks?.length) ? `<div class="grid g2"><div><h3>Validate in 2 weeks</h3><div class="checks">${(d.validation || []).map((v) => `<div class="ok">${esc(v)}</div>`).join("")}</div></div>
      <div><h3>Risks</h3><div class="checks">${(d.risks || []).map((v) => `<div class="risk">${esc(v)}</div>`).join("") || '<span class="dim">none flagged</span>'}</div></div></div>` : ""}
    ${d.verdict ? `<div class="verdict"><b>Verdict:</b> ${esc(d.verdict)}</div>` : ""}
    ${full && t.quotes ? `<div><h3>Evidence</h3><div class="grid" style="gap:10px">${t.quotes.slice(0, 4).map(quoteHTML).join("")}</div></div>` : ""}
    <div class="row wrap-ok"><a class="btn sm" href="#/p/${p.id}/themes/${i.theme_id}">Theme details →</a><button class="btn sm ghost" data-ev-theme="${i.theme_id}">All ${t.size || ""} posts</button>
      ${i.llm ? `<span class="sp"></span><span class="dim" style="font-size:11.5px">✦ written by ${esc(shortModel(d.llm_model))} from the evidence${d.evidence_title ? ` · evidence title: ${esc(d.evidence_title)}` : ""}</span>` : ""}</div>
  </div>`;
}
function quoteHTML(q) {
  return `<div class="quote">“${esc(q.text)}”<div class="src"><span class="sig" style="--c:${SIG[q.signal]?.c}">${SIG[q.signal]?.label || ""}</span>
    <span>${esc(SRC[q.source] || q.source)}${q.community ? " · " + esc(q.community) : ""}</span>${q.rating ? `<span>★${q.rating}</span>` : ""}${q.score ? `<span>▲ ${fmt(q.score)}</span>` : ""}
    ${q.created_at ? `<span>${ago(q.created_at)}</span>` : ""}<a class="ext" href="${esc(q.url)}" target="_blank" rel="noopener">source ↗</a></div></div>`;
}
function bindEvTheme(el) {
  el.querySelectorAll("[data-ev-theme]").forEach((b) => b.onclick = () => {
    state.ui.ev = { signal: "", source: "", sort: "signal", q: "", offset: 0, theme: +b.dataset.evTheme };
    location.hash = `#/p/${state.pid}/evidence`;
  });
}
function tabIdeas(el) {
  if (!state.ideas.length) { el.innerHTML = emptyState(); return; }
  el.innerHTML = `<div class="grid" style="gap:14px;max-width:980px">${state.ideas.map((i) => ideaCard(i)).join("")}</div>`;
  bindEvTheme(el);
}

/* ---------------- themes */
const BD_LABELS = { volume: "Volume", intensity: "Pain intensity", engagement: "Engagement", wtp: "Will pay", gap: "Unmet need", momentum: "Momentum", diversity: "Cross-source" };
const BD_WEIGHTS = { volume: 20, intensity: 17, engagement: 13, wtp: 16, gap: 14, momentum: 12, diversity: 8 };
function tabThemes(el) {
  if (!state.themes.length) { el.innerHTML = emptyState(); return; }
  const sel = state.themes.find((t) => t.id === +state.route.sub) || state.themes[0];
  el.innerHTML = `<div class="tlayout"><div class="tlist">${state.themes.map((t) => {
    const sig = t.signals || {};
    return `<a class="titem ${t.id === sel.id ? "on" : ""}" href="#/p/${state.pid}/themes/${t.id}">
      <div class="sc" style="text-align:left">${Math.round(t.score)}</div>
      <div style="min-width:0"><div class="lb">${esc(t.label)}</div><div class="mt"><span>${t.size} posts</span><span>${esc(t.confidence)}</span>
        <span style="flex:1;display:flex;align-items:center">${stackBar(sig, DEMAND).replace('class="stack"', 'class="stack" style="height:6px;width:60px"')}</span></div></div>
      <div>${spark((t.timeline || []).slice(-18).map((m) => m.count))}</div></a>`;
  }).join("")}</div><div id="tdetail"></div></div>`;
  themeDetail($("#tdetail"), sel);
}
function themeDetail(el, t) {
  const comp = (t.competitors || []).map(([n, c]) => `<span class="tag kw">${esc(n)} <span class="dim">${c}</span></span>`).join("");
  const mi = t.momentum_info || {};
  el.innerHTML = `<div class="grid" style="gap:14px">
    <div class="panel"><div class="row tdhead">${ring(t.score, 58)}<div class="ttext">
      <div class="dim" style="font-size:12px">THEME #${t.rank} · ${t.size} posts · ${esc(t.confidence)} confidence</div>
      <h1 style="font-size:21px;margin-top:2px">${esc(t.label)}</h1>
      <div class="kwrow" style="margin-top:8px">${(t.keywords || []).map((k) => `<span class="tag kw">${esc(k)}</span>`).join("")}</div></div>
      <button class="btn sm" data-ev-theme="${t.id}">All posts →</button></div></div>
    <div class="grid g2">
      <div class="panel"><h2>Why it scores ${Math.round(t.score)}</h2><div class="bd">${Object.entries(t.breakdown || {}).map(([k, v]) =>
        `<div class="muted" data-tip="weight ${BD_WEIGHTS[k]}%">${BD_LABELS[k] || k}</div><div class="bar"><i style="width:${Math.round(v * 100)}%"></i></div><div class="num" style="text-align:right">${Math.round(v * 100)}</div>`).join("")}</div>
        <p class="dim" style="font-size:12px;margin:10px 0 0">Momentum: ${mi.ratio != null ? `${mi.recent} posts in the last 12 months vs ${mi.prior} in the 24 before (×${mi.ratio} rate)` : "not enough dated posts"}.</p></div>
      <div class="panel"><h2>Signal mix</h2>${stackBar(t.signals || {}, DEMAND)}
        <div class="legend">${DEMAND.filter((k) => (t.signals || {})[k]).map((k) => `<span><i style="background:${SIG[k].c}"></i>${SIG[k].label} <b class="num">${t.signals[k]}</b></span>`).join("")}</div>
        <h3 style="margin-top:16px">Where</h3><div class="kwrow">${Object.entries(t.sources || {}).map(([k, v]) => `<span class="tag">${esc(SRC[k] || k)} ${v}</span>`).join("")}
        ${(t.communities || []).slice(0, 5).map(([c, n]) => c ? `<span class="tag dim">${esc(c)} ${n}</span>` : "").join("")}</div></div>
    </div>
    <div class="panel"><h2>In their words</h2><div class="grid" style="gap:12px">${(t.quotes || []).map(quoteHTML).join("")}</div></div>
    <div class="grid g3">
      <div class="panel"><h2>Who</h2>${(t.personas || []).length ? `<div class="kwrow">${t.personas.map(([p, n]) => `<span class="tag kw">${esc(p)} <span class="dim">${n}</span></span>`).join("")}</div>` : '<span class="dim">Nobody self-identified (“as a …”).</span>'}</div>
      <div class="panel"><h2>Products named</h2>${comp ? `<div class="kwrow">${comp}</div>` : '<span class="dim">None named.</span>'}</div>
      <div class="panel"><h2>Prices mentioned</h2>${(t.prices || []).length ? `<div class="kwrow">${t.prices.map((p) => `<span class="tag kw">${esc(p)}</span>`).join("")}</div>` : '<span class="dim">No prices in these posts.</span>'}</div>
    </div>
    <div class="panel"><h2>Posts per month</h2>${lineChart((t.timeline || []).map((m) => ({ x: m.month, y: m.count })), { h: 150, yLabel: "posts", xFmt: (p) => p.x.slice(2) })}</div>
  </div>`;
  bindEvTheme(el);
}

/* ---------------- competitors */
function tabCompetitors(el) {
  if (!state.comps.length) { el.innerHTML = emptyState(); return; }
  const kindLabel = { appstore: "App Store", playstore: "Play", github: "GitHub", funded: "funded", listed: "listicles", mentioned: "mentioned" };
  // every cell carries data-label (the card label on phones) and wraps its content in one element,
  // because on phones each cell becomes a two-column grid; an empty cell is marked so it can hide there
  const cell = (label, html, cls = "") => `<td data-label="${label}" class="${cls}${String(html).trim() ? "" : " nil"}"><div class="cell">${html}</div></td>`;
  el.innerHTML = `<div class="panel flush" style="overflow:auto"><table class="t stack-sm">
    <thead><tr><th>Product</th><th>Found via</th><th class="r">Mentions</th><th>Sentiment</th><th class="r">Rating</th><th class="r">1–2★ share</th><th>Price</th><th>Weak spots (from their worst reviews & posts)</th></tr></thead>
    <tbody>${state.comps.map((c, idx) => {
      const neg = c.neg || 0, pos = c.pos || 0, neu = Math.max(0, 1 - neg - pos);
      const sent = c.sentiment == null ? '<span class="dim">—</span>' : `<span class="sentbar" data-tip="${pct(pos)} positive · ${pct(neu)} neutral · ${pct(neg)} negative mentions"><i style="width:${neg * 100}%;background:var(--bad)"></i><i style="width:${neu * 100}%;background:var(--axis)"></i><i style="width:${pos * 100}%;background:var(--good)"></i></span>`;
      const links = [c.url && `<a class="ext" href="${esc(c.url)}" target="_blank" rel="noopener">site</a>`, c.meta?.playstore_url && `<a class="ext" href="${esc(c.meta.playstore_url)}" target="_blank">Play</a>`,
        c.meta?.appstore_url && `<a class="ext" href="${esc(c.meta.appstore_url)}" target="_blank">iOS</a>`, c.meta?.repo_url && `<a class="ext" href="${esc(c.meta.repo_url)}" target="_blank">repo</a>`].filter(Boolean).join(" · ");
      const weak = (c.complaint_terms || []).length ? c.complaint_terms.map((x) => `<span class="tag">${esc(x)}</span>`).join(" ") : "";
      const firstC = (c.complaints || [])[0];
      const fund = (c.funding || []).length ? `<div style="margin-top:4px"><span class="tag" style="color:var(--warn)">💰 ${esc(c.funding[0].amount || "funding news")}</span></div>` : "";
      const sentCell = c.sentiment == null ? "" : sent;
      return `<tr>${cell("Product", `<b>${esc(c.name)}</b>${c.meta?.developer ? `<div class="dim" style="font-size:11.5px">${esc(c.meta.developer)}</div>` : ""}<div style="font-size:11.5px">${links}</div>${fund}`, "lead")}
        ${cell("Found via", (c.kinds || []).filter(Boolean).map((k) => `<span class="tag">${esc(kindLabel[k] || k)}</span>`).join(" "))}
        ${cell("Mentions", c.mentions || "", "r num")}${cell("Sentiment", sentCell)}
        ${cell("Rating", `${c.rating ? `★${(+c.rating).toFixed(1)}<div class="dim" style="font-size:11px">${fmt(c.rating_count)} ratings</div>` : ""}${c.stars ? `<div class="dim" style="font-size:11px">⭐ ${fmt(c.stars)}</div>` : ""}`, "r num")}
        ${cell("1–2★ share", c.low_share != null ? pct(c.low_share) : "", "r num")}${cell("Price", c.price ? `<span style="font-size:12px">${esc(c.price)}</span>` : "")}
        ${cell("Weak spots", `${weak}${firstC ? `<div class="dim" style="font-size:12px;margin-top:4px">“${esc(firstC.slice(0, 170))}”</div>` : ""}`, "weak")}</tr>`;
    }).join("")}</tbody></table></div>
    <p class="dim" style="font-size:12px">Found via App Store / Google Play search, GitHub, funding headlines, "best X" listicles and brand names people use in posts. Mentions exclude a product's own reviews and issue tracker.</p>`;
}

/* ---------------- evidence */
async function tabEvidence(el) {
  const ev = state.ui.ev, p = state.proj;
  const srcs = Object.keys(p.summary?.stats?.sources || {});
  const theme = ev.theme ? state.themes.find((t) => t.id === ev.theme) : null;
  const labelsCount = state.meta?.labels_count || 0;
  el.innerHTML = `
    <div class="filters">
      <div class="chiprow">
        ${theme ? `<button class="chip on" id="clrtheme">Theme: ${esc(theme.label.slice(0, 40))} ✕</button>` : ""}
        <button class="chip ${ev.signal === "demand" ? "on" : ""}" data-sig="demand">All demand</button>
        ${Object.keys(SIG).map((k) => `<button class="chip ${ev.signal === k ? "on" : ""}" data-sig="${k}"><span class="sw" style="background:${SIG[k].c}"></span>${SIG[k].label}</button>`).join("")}
        <button class="chip ${ev.signal === "" ? "on" : ""}" data-sig="">Everything</button>
      </div>
      <div class="ctrls">
        <select class="in" id="evsrc" aria-label="Source"><option value="">All sources</option>${srcs.map((s) => `<option value="${s}" ${s === ev.source ? "selected" : ""}>${esc(SRC[s] || s)}</option>`).join("")}</select>
        <select class="in" id="evsort" aria-label="Sort">${[["signal", "Strongest signal"], ["engagement", "Most engagement"], ["intensity", "Most intense"], ["recent", "Newest"], ["uncertain", "Least certain (label these)"]].map(([k, l]) => `<option value="${k}" ${k === ev.sort ? "selected" : ""}>${l}</option>`).join("")}</select>
        <input class="in" id="evq" type="search" placeholder="search text…" value="${esc(ev.q)}">
      </div>
    </div>
    <div class="panel teach">
      <span class="muted">Teach the classifier: click the right label on any post. Your labels train a personal model used by every future scan. <b style="color:var(--ink)">${labelsCount}</b> labels so far.</span>
      <button class="btn sm" id="train" ${labelsCount < 12 ? 'disabled data-tip="Needs at least 12 labels"' : ""}>Train my model</button>
    </div>
    <div class="panel flush" id="evlist"><div class="empty"><span class="spinner"></span></div></div>`;
  el.querySelectorAll("[data-sig]").forEach((b) => b.onclick = () => { ev.signal = b.dataset.sig; ev.offset = 0; tabEvidence(el); });
  $("#evsrc").onchange = (e) => { ev.source = e.target.value; ev.offset = 0; tabEvidence(el); };
  $("#evsort").onchange = (e) => { ev.sort = e.target.value; ev.offset = 0; tabEvidence(el); };
  let to;
  $("#evq").oninput = (e) => { clearTimeout(to); to = setTimeout(() => { ev.q = e.target.value; ev.offset = 0; loadDocs(); }, 300); };
  if ($("#clrtheme")) $("#clrtheme").onclick = () => { ev.theme = 0; tabEvidence(el); };
  $("#train").onclick = async () => {
    try {
      const r = await api("/api/train", { body: {} });
      if (r.ok) { toast(`Trained on ${r.n} labels${r.cv_accuracy ? ` · ${Math.round(r.cv_accuracy * 100)}% cross-val accuracy` : ""}. Re-analyzing…`); await api(`/api/projects/${state.pid}/reanalyze`, { body: {} }); state.proj.busy = true; state.proj.status = "analyzing"; loadMeta(); renderProject(true); pollEvents(); }
      else toast(esc(r.reason));
    } catch (e) { toast(esc(e.message)); }
  };
  await loadDocs();

  async function loadDocs() {
    const params = new URLSearchParams({ limit: 50, offset: ev.offset, sort: ev.sort, q: ev.q });
    if (ev.signal === "demand") params.set("demand", "true"); else if (ev.signal) params.set("signal", ev.signal);
    if (ev.source) params.set("source", ev.source);
    if (ev.theme) params.set("theme", ev.theme);
    let r;
    try { r = await api(`/api/projects/${state.pid}/docs?${params}`); } catch (e) { $("#evlist").innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
    const list = $("#evlist");
    if (!list) return;
    if (!r.docs.length) { list.innerHTML = `<div class="empty"><b>Nothing matches</b>Try another filter.</div>`; return; }
    list.innerHTML = r.docs.map(docHTML).join("") + `<div class="pager"><button class="btn sm" id="prev" ${ev.offset ? "" : "disabled"}>← Prev</button>
      <span class="dim">${ev.offset + 1}–${ev.offset + r.docs.length} of ${fmt(r.total)}</span><button class="btn sm" id="next" ${ev.offset + 50 < r.total ? "" : "disabled"}>Next →</button></div>`;
    $("#prev").onclick = () => { ev.offset = Math.max(0, ev.offset - 50); loadDocs(); scroller().scrollTop = 0; };
    $("#next").onclick = () => { ev.offset += 50; loadDocs(); scroller().scrollTop = 0; };
    list.querySelectorAll(".lbl").forEach((b) => b.onclick = async () => {
      const id = +b.closest(".doc").dataset.id, lab = b.dataset.l;
      const on = b.classList.contains("on");
      try {
        const res = await api(`/api/docs/${id}/label`, { body: { label: on ? null : lab } });
        b.parentElement.querySelectorAll(".lbl").forEach((x) => x.classList.remove("on"));
        if (!on) b.classList.add("on");
        if (res.labels != null && state.meta) { state.meta.labels_count = res.labels; const tb = $("#train"); if (tb && res.labels >= 12) { tb.disabled = false; tb.removeAttribute("data-tip"); } }
      } catch (e) { toast(esc(e.message)); }
    });
    list.querySelectorAll(".bd2.clamp").forEach((t) => t.onclick = () => t.classList.toggle("clamp"));
  }
}
function docHTML(d) {
  const s = SIG[d.user_label || d.signal] || SIG.info;
  const probs = Object.entries(d.probs || {}).map(([k, v]) => `${SIG[k]?.label || k} ${Math.round(v * 100)}%`).join(" · ");
  return `<div class="doc" data-id="${d.id}">
    <div class="hd"><span class="sig" style="--c:${s.c}" data-tip="${esc(probs)}${d.user_label ? " · labeled by you" : ""}">${s.label}</span>
      <span>${esc(SRC[d.source] || d.source)} · ${esc(d.kind)}${d.community ? " · " + esc(d.community) : ""}</span>
      ${d.rating ? `<span>★${d.rating}</span>` : ""}${d.score ? `<span>▲ ${fmt(d.score)}</span>` : ""}${d.comments ? `<span>💬 ${fmt(d.comments)}</span>` : ""}
      ${d.created_at ? `<span>${ago(d.created_at)}</span>` : ""}${(d.flags || []).includes("workaround") ? '<span class="tag">workaround</span>' : ""}${(d.flags || []).includes("price") ? '<span class="tag">price</span>' : ""}
      <span class="sp"></span><a class="ext" href="${esc(d.url)}" target="_blank" rel="noopener">open ↗</a></div>
    ${d.title && !d.text.startsWith(d.title) ? `<div style="font-weight:600;font-size:13.5px">${esc(d.title)}</div>` : ""}
    <div class="bd2 clamp">${esc(d.text)}</div>
    <div class="lbls">${Object.keys(SIG).map((k) => `<button class="lbl ${d.user_label === k ? "on" : ""}" data-l="${k}" style="--c:${SIG[k].c}">${SIG[k].label}</button>`).join("")}</div>
  </div>`;
}

/* ---------------- market */
function tabMarket(el) {
  const s = state.proj.summary || {}, m = s.market || {};
  const hn = (m.hn_trend || []).map((q) => ({ x: q.period, y: q.count, partial: q.partial }));
  const news = (m.news_timeline || []).map((q) => ({ x: q.month, y: q.count }));
  const apps = state.comps.filter((c) => c.rating);
  el.innerHTML = `<div class="grid" style="gap:14px">
    <div class="grid g2">
      <div class="panel"><h2>Hacker News mentions per quarter</h2>${hn.length ? columnChart(hn, { yLabel: "stories + comments", xFmt: (p) => p.x.replace("20", "'") }) : '<div class="dim">No data</div>'}
        <p class="dim" style="font-size:12px;margin:6px 0 0">All of HN, not just this scan: a proxy for how much builders talk about this market. Faded = quarter in progress.</p></div>
      <div class="panel"><h2>News articles per month</h2>${lineChart(news, { h: 170, yLabel: "articles", xFmt: (p) => p.x.slice(2) })}</div>
    </div>
    <div class="grid g2">
      <div class="panel"><h2>Market-size claims</h2>${(m.facts || []).length ? `<div class="grid" style="gap:10px">${m.facts.map((f) => `<div class="quote">${esc(f.claim)}<div class="src"><b style="color:var(--ink)">${esc(f.value || "")}</b>${f.cagr ? `<span>CAGR ${esc(f.cagr)}</span>` : ""}<a class="ext" href="${esc(f.url)}" target="_blank">${esc(f.source)} ↗</a></div></div>`).join("")}</div>`
        : '<div class="dim">No market-size claims found on the scraped pages. Analyst-report pages are often paywalled or JS-rendered (a local Firecrawl helps).</div>'}
        <p class="dim" style="font-size:12px;margin:10px 0 0">Claims as written by third-party sites. Treat as directional.</p></div>
      <div class="panel"><h2>Funding & M&A headlines</h2>${(m.funding || []).length ? `<div class="grid" style="gap:8px">${m.funding.slice(0, 14).map((f) => `<div style="font-size:13px"><a class="ext" href="${esc(f.url)}" target="_blank">${esc(f.title)}</a>
        <div class="dim" style="font-size:11.5px">${esc(f.publisher || "")}${f.amount ? " · " + esc(f.amount) : ""}${f.ts ? " · " + ago(f.ts) : ""}</div></div>`).join("")}</div>` : '<div class="dim">No funding headlines in this market’s news.</div>'}</div>
    </div>
    ${apps.length ? `<div class="panel"><h2>Incumbent apps</h2>${hbars(apps.slice(0, 12).map((c) => ({ k: c.name, v: c.rating_count || 0 })), { fmtV: (v) => fmt(v) + " ratings" })}
      <p class="dim" style="font-size:12px;margin:8px 0 0">Average rating ${m.avg_app_rating ?? "—"} across ${m.apps || 0} apps, ${fmt(m.total_app_ratings)} ratings in total.</p></div>` : ""}
    <div class="grid g2">
      <div class="panel"><h2>Pages read</h2>${(m.pages || []).length ? m.pages.map((p) => `<div style="font-size:12.5px;margin-bottom:5px"><a class="ext" href="${esc(p.url)}" target="_blank">${esc(p.title || p.url)}</a> <span class="dim">${esc(p.engine)} · ${fmt(p.chars)} chars</span></div>`).join("") : '<div class="dim">None.</div>'}</div>
      <div class="panel"><h2>Search results used</h2>${(s.serp || []).slice(0, 16).map((r) => `<div style="font-size:12.5px;margin-bottom:5px"><a class="ext" href="${esc(r.url)}" target="_blank">${esc(r.title)}</a></div>`).join("") || '<div class="dim">None.</div>'}</div>
    </div></div>`;
}

/* ---------------- ask */
function tabAsk(el) {
  const llmOk = state.meta?.engines?.llm?.ok;
  el.innerHTML = `<div style="max-width:900px"><div class="panel"><h2>Ask the evidence</h2>
    <p class="muted" style="margin:0 0 10px;font-size:13px">Questions are answered only from this project's posts, with citations. ${llmOk ? "" : "No LLM is running, so you'll get the most relevant evidence without a written answer."}</p>
    <div class="row"><input class="in" id="askq" style="flex:1;height:38px" placeholder="e.g. What do freelancers hate most about current invoicing tools? What would they pay?">
    <button class="btn primary" id="askgo" style="height:38px">Ask</button></div>
    <div class="examples" style="margin-top:10px">${["What are the top complaints about existing tools?", "What would people pay, and for what?", "Which customer segment is most underserved?", "What workarounds do people use today?"].map((q) => `<button class="chip" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div></div>
    <div id="askout" style="margin-top:14px"></div></div>`;
  const go = async () => {
    const q = $("#askq").value.trim();
    if (!q) return;
    const my = (state.askSeq = (state.askSeq || 0) + 1);
    const live = () => state.askSeq === my && $("#askans"); // stop if another question replaced this one or the tab closed
    $("#askout").innerHTML = `<div class="panel"><span class="spinner"></span> <span class="muted">Finding the evidence…</span></div>`;
    let r;
    try { r = await api(`/api/projects/${state.pid}/ask`, { body: { question: q } }); }
    catch (e) { $("#askout").innerHTML = `<div class="panel">${esc(e.message)}</div>`; return; }
    if (state.askSeq !== my || !$("#askout")) return;
    $("#askout").innerHTML = `<div id="askans"></div><div class="panel flush" style="margin-top:12px">${(r.evidence || []).map((d, i) => `<div class="doc" id="ev-${i + 1}"><div class="hd"><b style="color:var(--ink)">[${i + 1}]</b><span class="sig" style="--c:${SIG[d.signal]?.c}">${SIG[d.signal]?.label || ""}</span><span>${esc(SRC[d.source] || d.source)}${d.community ? " · " + esc(d.community) : ""}</span>${d.rating ? `<span>★${d.rating}</span>` : ""}<span class="sp"></span><a class="ext" href="${esc(d.url)}" target="_blank" rel="noopener">open ↗</a></div><div class="bd2">${esc(d.text.slice(0, 600))}</div></div>`).join("")}</div>`;
    const show = (html) => { const a = live(); if (a) a.innerHTML = html; return !!a; };
    if (!r.id) { show(r.error ? `<div class="panel muted">${esc(r.error)}</div>` : ""); return; } // no LLM: evidence only
    let job = { status: r.ahead ? "waiting" : "running", ahead: [] };
    // nobody will see the answer to a question this page drops (new question, other tab, page closed),
    // so take it out of the queue if it hasn't started
    const drop = () => { if (job.status === "waiting") navigator.sendBeacon(`/api/asks/${r.id}/cancel`); };
    window.addEventListener("pagehide", drop);
    try {
      for (;;) {
        if (job.status === "cancelled") { show(`<div class="panel muted">Question cancelled before the LLM started on it. The evidence below is still here.</div>`); return; }
        if (job.status === "done") {
          show(job.answer ? `<div class="panel brief"><div class="answer">${esc(job.answer).replace(/\[(\d+)\]/g, '<a class="ext" href="javascript:void 0" data-cite="$1">[$1]</a>')}</div></div>`
            : `<div class="panel muted">${esc(job.error || "The LLM returned nothing.")}</div>`);
          return;
        }
        const queued = job.status === "waiting" && (job.ahead?.length || r.ahead);
        if (!show(queued
          ? `<div class="queue"><span><span class="spinner"></span> In the LLM queue: ${esc(describeAhead(job.ahead) || `${r.ahead} task${r.ahead > 1 ? "s" : ""} ahead`)}. Your answer starts by itself.</span>${cancelBtn("ask", r.id, "Take this question out of the queue")}</div>`
          : `<div class="panel"><span class="spinner"></span> <span class="muted">Reading the evidence with your local LLM… (can take a minute)</span></div>`)) { drop(); return; }
        await new Promise((res) => setTimeout(res, 1500));
        if (!live()) { drop(); return; }
        try { job = await api(`/api/asks/${r.id}`); } catch (e) { show(`<div class="panel">${esc(e.message)}</div>`); return; }
      }
    } finally { window.removeEventListener("pagehide", drop); }
  };
  $("#askout").addEventListener("click", (e) => {
    const c = e.target.closest("[data-cite]");
    if (c) { e.preventDefault(); $("#ev-" + c.dataset.cite)?.scrollIntoView({ behavior: "smooth", block: "center" }); }
  });
  $("#askgo").onclick = go;
  $("#askq").onkeydown = (e) => { if (e.key === "Enter") go(); };
  el.querySelectorAll("[data-q]").forEach((b) => b.onclick = () => { $("#askq").value = b.dataset.q; go(); });
}

/* ------------------------------------------------------------------ settings */
async function renderSettings() {
  $("#view").innerHTML = `<h1 style="margin-bottom:16px">Engines & settings</h1><div class="grid g2" style="align-items:start">
    <div class="panel"><h2>Health check</h2><div id="checks"><span class="spinner"></span></div></div>
    <div class="panel"><h2>Settings</h2><div id="cfg"><span class="spinner"></span></div></div></div>`;
  const [checks, cfg] = await Promise.all([api("/api/doctor").catch(() => []), api("/api/config").catch(() => null)]);
  const icon = { ok: '<span style="color:var(--good)">✓</span>', warn: '<span style="color:var(--warn)">!</span>', off: '<span class="dim">○</span>', fail: '<span style="color:var(--bad)">✗</span>' };
  $("#checks").innerHTML = checks.map((c) => `<div class="check"><div>${icon[c.status]}</div><b>${esc(c.name)}</b><div>${esc(c.detail)}</div>${c.fix ? `<div class="fix">${esc(c.fix)}</div>` : ""}</div>`).join("");
  if (!cfg) { $("#cfg").innerHTML = `<div class="muted">Settings are locked on the shared link. The owner changes them from the laptop with <span class="mono">augur config</span>.</div>`; return; }
  $("#cfg").innerHTML = `<div class="cfg">${Object.entries(cfg).map(([k, v]) => `<label for="c-${k}">${k}</label><input class="in" id="c-${k}" data-k="${k}" value="${esc(v ?? "")}">`).join("")}</div>
    <div class="row" style="margin-top:14px"><span class="dim" style="font-size:12px">Saved to data/config.json. Env vars AUGUR_&lt;KEY&gt; override.</span><span class="sp"></span><button class="btn primary" id="save">Save</button></div>`;
  $("#save").onclick = async () => {
    const body = {};
    $$("#cfg [data-k]").forEach((i) => { if (String(cfg[i.dataset.k] ?? "") !== i.value) body[i.dataset.k] = i.value; });
    if (!Object.keys(body).length) { toast("Nothing changed"); return; }
    try { await api("/api/config", { body }); toast("Saved"); await loadMeta(); renderSettings(); } catch (e) { toast(esc(e.message)); }
  };
}

/* ------------------------------------------------------------------ boot */
(async function boot() {
  await Promise.all([loadMeta(), loadProjects()]);
  await route();
  setInterval(() => { if (state.projects.some((p) => p.busy)) loadProjects(); }, 4000);
  setInterval(loadMeta, 30000);
  setInterval(loadQueue, 4000);
})();

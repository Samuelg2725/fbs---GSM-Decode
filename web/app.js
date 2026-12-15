/* FBS rig dashboard. Plain JavaScript, no libraries (the rig is offline in the field).
 * Pages live in P below; each page fetches its own section (/api/v2/part/<name>) while it is open, and every page
 * shares the light /api/v2/live poll for the top bar. Tables use the Table component: sort (click a header,
 * shift-click for a second key), group, filter, hide columns, collapse, clear, CSV - remembered per table. */
"use strict";

// ------------------------------------------------------------------------------------------------ helpers
const $ = (s, el) => (el || document).querySelector(s);
const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));
const esc = v => (v === null || v === undefined) ? "" : String(v).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const isNum = v => v !== null && v !== "" && v !== undefined && !isNaN(v) && isFinite(v);
const fx = (v, d = 1) => isNum(v) ? Number(v).toFixed(d) : "";
const fs = v => isNum(v) ? (Number(v) < 10 ? Number(v).toFixed(2) : Number(v).toFixed(1)) + " s" : "";
const fage = s => !isNum(s) ? "" : s < 60 ? Math.round(s) + " s" : s < 3600 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";
const fup = s => !isNum(s) ? "" : s < 60 ? s + "s" : s < 3600 ? Math.floor(s / 60) + "m " + (s % 60) + "s" : Math.floor(s / 3600) + "h " + Math.floor(s % 3600 / 60) + "m";
const fmb = v => !isNum(v) ? "" : v >= 1000 ? (v / 1000).toFixed(2) + " GB" : v >= 1 ? Number(v).toFixed(1) + " MB" : Math.round(v * 1000) + " kB";
const hms = t => { if (!t) return ""; const d = new Date(t * 1000); return d.toTimeString().slice(0, 8); };
const TECH = {GSM: "2G", UMTS: "3G", LTE: "4G", NR: "5G"};
const techTag = t => `<span class="tech ${esc(t)}">${TECH[t] || esc(t)}</span>`;
const store = {
  get(k, d) { try { const v = localStorage.getItem("fbs:" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem("fbs:" + k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
};
function toast(msg, bad) {
  if (!msg) return;
  const t = document.createElement("div");
  t.className = "toast" + (bad || /^(error|could not|unknown|need|the blade is in use|no such)/i.test(msg) ? " bad" : "");
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), 6000);
}
async function getJ(url) {
  const r = await fetch(url, {cache: "no-store"});
  if (!r.ok) throw new Error(r.status + " " + url);
  return r.json();
}
async function post(url, body, quiet) {
  try {
    const r = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})});
    const j = await r.json();
    if (!quiet) toast(j.msg || (j.deleted !== undefined ? (j.deleted ? "deleted" : "nothing deleted") : ""));
    kick();
    return j;
  } catch (e) { toast("error: " + e.message, true); return {}; }
}
const v2 = (path, body, quiet) => post("/api/v2/" + path, body, quiet);
function stClass(s) {
  s = String(s || "").toLowerCase();
  if (/decoded|ok|running|heard again|back/.test(s)) return "ok";
  if (/lost|fail|error|clon|chang|mismatch/.test(s)) return "bad";
  if (/missing|mib only|sync|weak|stale/.test(s)) return "warn";
  if (/watch|heard|channel/.test(s)) return "info";
  return "";
}
const stTag = s => s ? `<span class="st ${stClass(s)}">${esc(s)}</span>` : "";
function download(name, text, type) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], {type: type || "text/csv"}));
  a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
function modal(title, html) {
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = html;
  $("#modal").classList.remove("hidden");
}
$("#modal-close").onclick = () => $("#modal").classList.add("hidden");
$("#modal").onclick = e => { if (e.target.id === "modal") $("#modal").classList.add("hidden"); };

// ------------------------------------------------------------------------------------------------ Table
class Table {
  /* o: {id, title, cols:[{k, l, f(v,r), v(r), num, hide, title, wrap}], key(r), rowCls(r), actions(r),
   *     onAction(a, r, btn), onRow(r), onClear(), sig(r), group, maxh, empty, extra, csv, note} */
  constructor(parent, o) {
    this.o = Object.assign({empty: "nothing yet", key: r => r.key ?? JSON.stringify(r)}, o);
    const d = {sort: [], group: o.group || "", hidden: o.cols.filter(c => c.hide).map(c => c.k), collapsed: !!o.collapsed, filter: "", gclosed: {}, cleared: {}};
    this.s = Object.assign(d, store.get("tbl:" + o.id, {}));
    this.rows = [];
    this.view = [];
    const el = this.el = document.createElement("div");
    el.className = "tbl" + (this.s.collapsed ? " collapsed" : "");
    if (o.maxh) el.style.setProperty("--maxh", o.maxh);
    el.innerHTML = `<div class="tbl-head"><span class="ttl"><span class="car">&#9660;</span><span class="tt">${esc(o.title || "")}</span><span class="cnt"></span></span>
      <span class="note muted"></span>
      <span class="tools"><input class="filter" placeholder="filter..." value="${esc(this.s.filter)}">
      <select class="grp" title="Group rows by a column"><option value="">no grouping</option>${o.cols.map(c => `<option value="${esc(c.k)}">by ${esc(c.l)}</option>`).join("")}</select>
      <button class="ghost cols" title="Show / hide columns">&#9783; columns</button>
      <button class="ghost csv" title="Download the rows shown as CSV">&#8681; CSV</button>
      <button class="ghost clr" title="${o.onClear ? "Clear this table" : "Hide the rows shown now - rows that change or are new still appear"}">&#10007; clear</button>
      <button class="ghost unclr" title="Show the cleared rows again" style="display:none">&#8634; show cleared</button></span></div>
      ${o.extra ? `<div class="tbl-extra">${o.extra}</div>` : ""}
      <div class="tbl-body"><table><thead></thead><tbody></tbody></table></div>`;
    parent.appendChild(el);
    $(".grp", el).value = this.s.group;
    $(".ttl", el).onclick = () => { this.s.collapsed = !this.s.collapsed; el.classList.toggle("collapsed", this.s.collapsed); this.save(); };
    $(".filter", el).oninput = e => { this.s.filter = e.target.value; this.save(); this.render(); };
    $(".grp", el).onchange = e => { this.s.group = e.target.value; this.s.gclosed = {}; this.save(); this.render(); };
    $(".csv", el).onclick = () => this.csv();
    $(".cols", el).onclick = e => this.colMenu(e.target);
    $(".clr", el).onclick = () => {
      if (this.o.onClear) { this.o.onClear(); }
      else { for (const r of this.view) this.s.cleared[this.o.key(r)] = this.sig(r); this.trimCleared(); this.save(); this.render(); }
    };
    $(".unclr", el).onclick = () => { this.s.cleared = {}; this.save(); this.render(); };
    $("thead", el).onclick = e => {
      const th = e.target.closest("th[data-k]"); if (!th) return;
      const k = th.dataset.k; const i = this.s.sort.findIndex(x => x[0] === k);
      if (e.shiftKey) {
        if (i < 0) this.s.sort.push([k, 1]); else if (this.s.sort[i][1] === 1) this.s.sort[i][1] = -1; else this.s.sort.splice(i, 1);
      } else {
        const cur = i === 0 ? this.s.sort[0][1] : 0;
        this.s.sort = cur === 0 ? [[k, 1]] : cur === 1 ? [[k, -1]] : [];
      }
      this.save(); this.render();
    };
    $("tbody", el).onclick = e => {
      const g = e.target.closest("tr.grp");
      if (g) { const gv = g.dataset.g; this.s.gclosed[gv] = !this.s.gclosed[gv]; this.save(); this.render(); return; }
      const tr = e.target.closest("tr[data-i]"); if (!tr) return;
      const r = this.view[+tr.dataset.i];
      const b = e.target.closest("[data-a]");
      if (b && this.o.onAction) { e.stopPropagation(); this.o.onAction(b.dataset.a, r, b); return; }
      if (this.o.onRow) this.o.onRow(r);
    };
  }
  sig(r) { return this.o.sig ? this.o.sig(r) : JSON.stringify(r); }
  trimCleared() { const k = Object.keys(this.s.cleared); if (k.length > 3000) for (const x of k.slice(0, k.length - 3000)) delete this.s.cleared[x]; }
  save() { store.set("tbl:" + this.o.id, this.s); }
  val(c, r) { return c.v ? c.v(r) : r[c.k]; }
  set(rows, note) {
    this.rows = rows || [];
    if (note !== undefined) $(".note", this.el).textContent = note || "";
    this.render();
  }
  setCols(cols) { this.o.cols = cols; const g = $(".grp", this.el); g.innerHTML = `<option value="">no grouping</option>` + cols.map(c => `<option value="${esc(c.k)}">by ${esc(c.l)}</option>`).join(""); g.value = this.s.group; }
  visCols() { return this.o.cols.filter(c => !this.s.hidden.includes(c.k)); }
  filtered() {
    let rows = this.rows;
    const nc = Object.keys(this.s.cleared).length;
    if (nc) rows = rows.filter(r => this.s.cleared[this.o.key(r)] !== this.sig(r));
    const words = this.s.filter.toLowerCase().split(/\s+/).filter(Boolean);
    if (words.length) {
      rows = rows.filter(r => {
        const hay = this.o.cols.map(c => { const v = this.val(c, r); return v === null || v === undefined ? "" : String(v); }).join(" ").toLowerCase();
        return words.every(w => w.startsWith("-") ? !hay.includes(w.slice(1)) : hay.includes(w));
      });
    }
    return rows;
  }
  sorted(rows) {
    if (!this.s.sort.length) return rows;
    const cols = Object.fromEntries(this.o.cols.map(c => [c.k, c]));
    const keys = this.s.sort.filter(s => cols[s[0]]);
    return rows.slice().sort((a, b) => {
      for (const [k, dir] of keys) {
        const c = cols[k]; let x = this.val(c, a), y = this.val(c, b);
        const ex = x === null || x === undefined || x === "", ey = y === null || y === undefined || y === "";
        if (ex || ey) { if (ex && ey) continue; return ex ? 1 : -1; }
        let d = isNum(x) && isNum(y) ? Number(x) - Number(y) : String(x).localeCompare(String(y), undefined, {numeric: true});
        if (d) return d * dir;
      }
      return 0;
    });
  }
  render() {
    const el = this.el, cols = this.visCols();
    const rows = this.sorted(this.filtered());
    const nclr = this.rows.length - this.filtered().length;
    $(".cnt", el).textContent = rows.length === this.rows.length ? `(${rows.length})` : `(${rows.length} of ${this.rows.length})`;
    $(".unclr", el).style.display = Object.keys(this.s.cleared).length ? "" : "none";
    const si = k => { const i = this.s.sort.findIndex(s => s[0] === k); return i < 0 ? "" : `<span class="si">${this.s.sort[i][1] > 0 ? "&#9650;" : "&#9660;"}${this.s.sort.length > 1 ? i + 1 : ""}</span>`; };
    $("thead", el).innerHTML = "<tr>" + cols.map(c => `<th data-k="${esc(c.k)}" title="${esc(c.title || "")}" class="${c.num ? "right" : ""}">${esc(c.l)}${si(c.k)}</th>`).join("") + (this.o.actions ? `<th class="act"></th>` : "") + "</tr>";
    this.view = [];
    const ncol = cols.length + (this.o.actions ? 1 : 0);
    const out = [];
    const rowHtml = r => {
      const i = this.view.push(r) - 1;
      const cls = this.o.rowCls ? this.o.rowCls(r) : "";
      return `<tr data-i="${i}" class="${cls || ""}">` + cols.map(c => {
        const v = r[c.k]; const h = c.f ? c.f(v, r) : esc(v);
        return `<td class="${c.num ? "right num" : ""}${c.wrap ? " wrap" : ""}" ${c.tip ? `title="${esc(c.tip(r))}"` : ""}>${h === undefined || h === null ? "" : h}</td>`;
      }).join("") + (this.o.actions ? `<td class="act">${this.o.actions(r)}</td>` : "") + "</tr>";
    };
    const gc = this.s.group && this.o.cols.find(c => c.k === this.s.group);
    if (gc) {
      const groups = new Map();
      for (const r of rows) { const g = String(this.val(gc, r) ?? ""); if (!groups.has(g)) groups.set(g, []); groups.get(g).push(r); }
      const gk = Array.from(groups.keys()).sort((a, b) => a.localeCompare(b, undefined, {numeric: true}));
      for (const g of gk) {
        const closed = !!this.s.gclosed[g];
        out.push(`<tr class="grp" data-g="${esc(g)}"><td colspan="${ncol}"><span class="car">${closed ? "&#9656;" : "&#9662;"}</span>${esc(gc.l)}: ${esc(g || "(blank)")} <span class="muted">(${groups.get(g).length})</span></td></tr>`);
        if (!closed) for (const r of groups.get(g)) out.push(rowHtml(r));
      }
    } else {
      for (const r of rows) out.push(rowHtml(r));
    }
    $("tbody", el).innerHTML = out.length ? out.join("") : `<tr><td colspan="${ncol}" class="empty">${esc(nclr && this.rows.length ? "all rows cleared - press ↺ show cleared" : this.o.empty)}</td></tr>`;
  }
  colMenu(btn) {
    $$(".menu").forEach(m => m.remove());
    const m = document.createElement("div"); m.className = "menu";
    m.innerHTML = `<div class="mh">Columns</div>` + this.o.cols.map(c => `<label><input type="checkbox" data-k="${esc(c.k)}" ${this.s.hidden.includes(c.k) ? "" : "checked"}>${esc(c.l)}</label>`).join("") +
      `<div class="row" style="padding:6px"><button class="sm" data-x="all">all</button><button class="sm" data-x="reset">reset table</button></div>`;
    document.body.appendChild(m);
    const r = btn.getBoundingClientRect();
    m.style.top = (r.bottom + window.scrollY + 4) + "px"; m.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 220)) + "px";
    m.onchange = e => { const k = e.target.dataset.k; this.s.hidden = this.s.hidden.filter(x => x !== k); if (!e.target.checked) this.s.hidden.push(k); this.save(); this.render(); };
    m.onclick = e => {
      const x = e.target.dataset.x; if (!x) return;
      if (x === "all") this.s.hidden = []; else { this.s = {sort: [], group: this.o.group || "", hidden: this.o.cols.filter(c => c.hide).map(c => c.k), collapsed: false, filter: "", gclosed: {}, cleared: {}}; $(".filter", this.el).value = ""; $(".grp", this.el).value = this.s.group; this.el.classList.remove("collapsed"); }
      this.save(); this.render(); m.remove();
    };
    setTimeout(() => document.addEventListener("click", function off(e) { if (!m.contains(e.target)) { m.remove(); document.removeEventListener("click", off); } }), 0);
  }
  csv() {
    const cols = this.visCols();
    const q = v => { v = v === null || v === undefined ? "" : String(v); return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; };
    const lines = [cols.map(c => q(c.l)).join(",")];
    for (const r of this.sorted(this.filtered())) lines.push(cols.map(c => q(this.val(c, r))).join(","));
    download((this.o.csv || this.o.id) + "_" + new Date().toISOString().slice(0, 19).replace(/[:T]/g, "") + ".csv", lines.join("\n"));
  }
}

/* A table from the server's {cols:[labels], rows:[[...]] | [{cat, vals}]} shape (tool result tables). */
function genericTable(parent, id, title, o) {
  const t = new Table(parent, Object.assign({id, title, cols: [], key: r => r._k, sig: r => r._k, rowCls: r => r._cat === "empty" ? "dim" : r._cat === "ok" ? "" : ""}, o || {}));
  t.feed = tab => {
    if (!tab) { t.set([]); return; }
    const labels = tab.cols || [];
    const want = labels.map((l, i) => ({k: "c" + i, l, num: /\b(ms|s|dB|dBm|SNR|RSRP|RSRQ|MHz|Loop|Sweep|Pass|PCI|EARFCN|ARFCN|BSIC|Beams|Power|Ch)\b/i.test(l) && !/Operator|Status/i.test(l)}));
    if (labels.join("|") !== (t._labels || "")) { t._labels = labels.join("|"); t.setCols(tab.rows && tab.rows[0] && tab.rows[0].cat !== undefined ? [{k: "_cat", l: "Result", f: v => stTag({ok: "decoded", part: "partial", none: "signal, no ID", empty: "nothing"}[v] || v)}].concat(want) : want); }
    const rows = (tab.rows || []).map((r, n) => {
      const vals = Array.isArray(r) ? r : (r.vals || []);
      const o = {_cat: Array.isArray(r) ? undefined : r.cat};
      vals.forEach((v, i) => { o["c" + i] = v; });
      o._k = vals.join("|") + "#" + n;
      return o;
    });
    t.set(rows, tab.note || "");
  };
  return t;
}

/* A tool's live terminal output. */
class LogView {
  constructor(parent, job, title) {
    this.job = job;
    const w = this.el = document.createElement("div");
    w.className = "tbl";
    w.innerHTML = `<div class="tbl-head"><span class="ttl"><span class="tt">${esc(title || "Output")}</span><span class="cnt"></span></span><span class="tools"><label class="chk"><input type="checkbox" class="follow" checked> follow</label><button class="ghost dl">&#8681; log file</button><button class="ghost clr">&#10007; clear</button></span></div><div style="padding:8px"><pre class="term"></pre></div>`;
    parent.appendChild(w);
    $(".clr", w).onclick = () => v2("log_clear", {job: this.job}).then(() => this.refresh());
    $(".dl", w).onclick = () => { location.href = "/api/v2/file?kind=log&name=" + encodeURIComponent(this.job + ".log"); };
    $(".cnt", w).textContent = "(" + job + ")";
  }
  setJob(job, title) { this.job = job; $(".cnt", this.el).textContent = "(" + job + ")"; if (title) $(".tt", this.el).textContent = title; this.refresh(); }
  async refresh() {
    if (!this.job) return;
    try {
      const j = await getJ("/api/v2/part/log?job=" + encodeURIComponent(this.job) + "&n=400");
      const pre = $("pre", this.el);
      const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
      pre.textContent = (j.lines || []).join("\n") || "(no output yet)";
      if ($(".follow", this.el).checked && atBottom || this._first === undefined) { pre.scrollTop = pre.scrollHeight; this._first = 1; }
    } catch (e) { /* next poll */ }
  }
}

/* Small line chart on a canvas: series [{label, color, values:[...], min, max, unit}] over shared x. */
function lineChart(cv, series, opt) {
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight;
  if (!W || !H) return;
  cv.width = W * dpr; cv.height = H * dpr;
  const g = cv.getContext("2d"); g.scale(dpr, dpr);
  const css = getComputedStyle(document.documentElement);
  const line = css.getPropertyValue("--line").trim(), muted = css.getPropertyValue("--muted").trim();
  const pad = {l: 36, r: 40, t: 8, b: 16};
  g.clearRect(0, 0, W, H);
  g.strokeStyle = line; g.lineWidth = 1; g.font = "10px sans-serif"; g.fillStyle = muted;
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + (H - pad.t - pad.b) * i / 4;
    g.beginPath(); g.moveTo(pad.l, y); g.lineTo(W - pad.r, y); g.stroke();
  }
  series.forEach((s, si) => {
    const vals = s.values; if (!vals.length) return;
    const lo = s.min ?? Math.min(...vals.filter(isNum)), hi = s.max ?? Math.max(...vals.filter(isNum));
    const span = hi - lo || 1;
    if (si < 2) {
      g.fillStyle = s.color; g.textAlign = si === 0 ? "right" : "left";
      for (let i = 0; i <= 4; i++) {
        const y = pad.t + (H - pad.t - pad.b) * i / 4;
        g.fillText(Math.round(hi - span * i / 4) + (s.unit || ""), si === 0 ? pad.l - 4 : W - pad.r + 4, y + 3);
      }
    }
    g.strokeStyle = s.color; g.lineWidth = 1.6; g.beginPath();
    let started = false;
    vals.forEach((v, i) => {
      if (!isNum(v)) { started = false; return; }
      const x = pad.l + (W - pad.l - pad.r) * (vals.length > 1 ? i / (vals.length - 1) : 0);
      const y = pad.t + (H - pad.t - pad.b) * (1 - (v - lo) / span);
      if (!started) { g.moveTo(x, y); started = true; } else g.lineTo(x, y);
    });
    g.stroke();
  });
  if (opt && opt.xlabel) { g.fillStyle = muted; g.textAlign = "center"; g.fillText(opt.xlabel, W / 2, H - 3); }
}

// ------------------------------------------------------------------------------------------------ app shell
const LIVE = {d: null};
const NAV = [
  ["overview", "&#9673;", "Overview"], ["cells", "&#9638;", "Cells"], ["modems", "&#128225;", "Modems"],
  ["targets", "&#9873;", "Targets"], ["decode", "&#9851;", "Decode"], ["df", "&#10148;", "DF"], ["array", "&#10070;", "Array (3 blades)"], ["tools", "&#9881;", "Tools / scans"],
  ["wifi", "&#8776;", "Wi-Fi"], ["system", "&#9636;", "System"], ["files", "&#128193;", "Files / logs"],
  ["settings", "&#9776;", "Settings"],
];
const P = {};
let CUR = null, TIMER = null, LIVE_TIMER = null;

function buildNav() {
  $("#nav").innerHTML = NAV.map(([k, ico, l]) => `<a href="#${k}" data-p="${k}"><span class="ico">${ico}</span><span class="lbl">${l}</span><span class="badge" id="nb-${k}" style="display:none"></span></a>`).join("");
  $("#side-toggle").onclick = () => { document.body.classList.toggle("side-small"); store.set("side-small", document.body.classList.contains("side-small")); };
  $("#menu-btn").onclick = () => document.body.classList.toggle("side-open");
  if (store.get("side-small", false)) document.body.classList.add("side-small");
  document.documentElement.dataset.theme = store.get("theme", "dark");
}
function go() {
  const name = (location.hash || "#overview").slice(1).split("?")[0];
  const page = P[name] ? name : "overview";
  document.body.classList.remove("side-open");
  if (CUR && P[CUR].unmount) P[CUR].unmount();
  clearInterval(TIMER);
  CUR = page;
  $$("#nav a").forEach(a => a.classList.toggle("on", a.dataset.p === page));
  const item = NAV.find(n => n[0] === page);
  $("#page-title").textContent = item ? item[2] : page;
  document.title = (item ? item[2] : page) + " - FBS rig";
  const el = $("#page"); el.innerHTML = ""; el.scrollTop = 0;
  const p = P[page];
  p.mount(el);
  if (LIVE.d && p.live) p.live(LIVE.d);
  refreshPage();
  TIMER = setInterval(refreshPage, p.every || 2500);
}
let BUSY = false;
async function refreshPage() {
  const name = CUR, p = P[name];
  if (!p || BUSY || document.hidden) return;
  BUSY = true;
  try {
    for (const part of (p.parts || [])) {
      const j = await getJ("/api/v2/part/" + part + (p.query ? p.query() : ""));
      if (CUR === name) p.update(j, part);
    }
    if (p.logs && CUR === name) for (const l of p.logs()) l.refresh();
  } catch (e) { /* the next poll tries again */ }
  BUSY = false;
}
function kick() { setTimeout(() => { refreshPage(); pollLive(); }, 350); }

async function pollLive() {
  try {
    const d = await getJ("/api/v2/live");
    LIVE.d = d;
    $("#conn").className = "dot on";
    $("#clock").textContent = d.time;
    $("#host").textContent = d.host;
    renderPills(d);
    if (CUR && P[CUR].live) P[CUR].live(d);
  } catch (e) { $("#conn").className = "dot bad"; $("#conn").title = "lost the rig: " + e.message; }
}
function renderPills(d) {
  const j = d.jobs || {};
  const mods = ["m_calyx1", "m_calyx2", "m_quectel"].filter(k => j[k] && j[k].running).length;
  const c = d.cells || {};
  const s = d.sys || {};
  const pills = [];
  pills.push(`<span class="pill link ${mods ? "ok" : ""}" data-go="modems"><span class="dot ${mods ? "on" : ""}"></span>Modems <b>${mods}/3</b> &middot; 2G <b>${c.GSM || 0}</b> 3G <b>${c.UMTS || 0}</b> 4G <b>${c.LTE || 0}</b> 5G <b>${c.NR || 0}</b></span>`);
  const dc = d.decode || {};
  pills.push(`<span class="pill link ${dc.running ? "ok" : ""} ${dc.stale ? "warn" : ""}" data-go="decode"><span class="dot ${dc.running ? "on" : ""}"></span>Decode <b>${dc.rows || 0}</b>${dc.alerts ? ` <span class="badge bad">${dc.alerts}</span>` : ""}${dc.round_s ? ` <span class="faint">${fx(dc.round_s, 1)}s/round</span>` : ""}</span>`);
  const df = d.df || {};
  const b = df.bearing;
  pills.push(`<span class="pill link ${df.running ? "ok" : ""}" data-go="df"><span class="dot ${df.running ? "on" : ""}"></span>DF ${df.running ? `<b>${esc(df.key || df.mode)}</b>${b && isNum(b.bearing) ? ` <b>${fx(b.bearing, 0)}&deg;</b>` : ""}` : `<span class="faint">${esc(df.mode)}</span>`}</span>`);
  if (d.targets) pills.push(`<span class="pill link ${d.targets_hit ? "bad" : ""}" data-go="targets">Targets <b>${d.targets_hit}/${d.targets}</b> heard</span>`);
  const hot = s.temp >= 85 ? "bad" : s.temp >= 75 ? "warn" : "";
  pills.push(`<span class="pill link" data-go="system">CPU <b>${fx(s.cpu, 0)}%</b>${isNum(s.temp) ? ` <span class="${hot}">&middot; <b>${fx(s.temp, 0)}&deg;C</b></span>` : ""}${isNum(s.power) ? ` &middot; <b>${fx(s.power, 1)} W</b>` : ""}</span>`);
  if (d.rec && d.rec.on) pills.push(`<span class="pill bad link" data-go="files"><span class="dot bad"></span>REC ${esc(d.rec.label)} <b>${d.rec.rows}</b></span>`);
  $("#pills").innerHTML = pills.join("");
  $$("#pills [data-go]").forEach(p => p.onclick = () => { location.hash = p.dataset.go; });
  const nb = (k, v, cls) => { const e = $("#nb-" + k); if (!e) return; e.style.display = v ? "" : "none"; e.textContent = v || ""; e.className = "badge " + (cls || ""); };
  nb("decode", dc.alerts, "bad");
  nb("cells", (c.GSM || 0) + (c.UMTS || 0) + (c.LTE || 0) + (c.NR || 0));
  nb("modems", mods ? mods + "/3" : "", "ok");
  nb("df", df.running ? "on" : "", "ok");
  nb("targets", d.targets ? `${d.targets_hit}/${d.targets}` : "", d.targets_hit ? "bad" : "");
}

// ------------------------------------------------------------------------------------------------ shared bits
// one form for Decode, DF and Targets: Kind, Channel, PCI/BSIC/PSC, Cell ID, TAC/LAC, Operator, Label. "Add many"
// repeats the same row of boxes, as many rows as you like, and sends them all at once.
const CELL_KINDS = [["", "any"], ["LTE", "4G"], ["NR", "5G"], ["UMTS", "3G"], ["GSM", "2G"]];
function cellRow(to, attr, many) {
  const inp = (f, l, w, ph) => `<label class="field"><span>${l}</span><input class="${w}" ${attr}="${f}" placeholder="${ph || ""}"></label>`;
  const dflt = to === "target" ? "" : "LTE";
  return `<div class="row end" ${many ? `data-mrow style="border-top:1px solid var(--line);padding-top:6px;margin-top:6px"` : ""}><label class="field"><span>Kind</span><select ${attr}="tech">${CELL_KINDS.map(k => `<option value="${k[0]}" ${k[0] === dflt ? "selected" : ""}>${k[1]}</option>`).join("")}</select></label>
    ${inp("chan", "Channel", "w90", "6400")}${inp("cid", "PCI / BSIC / PSC", "w70", "blank = all")}${inp("cell_id", "Cell ID", "w90")}${inp("tac", "TAC / LAC", "w70")}${inp("operator", "Operator", "w90", "O2")}${inp("label", "Label", "w120")}
    ${to === "target" ? `<label class="chk"><input type="checkbox" ${attr}="auto_decode"> auto-decode</label><label class="chk"><input type="checkbox" ${attr}="auto_df"> auto-DF</label>` : ""}
    ${many ? `<button class="sm ghost" data-mdel title="Remove this row">&#10005;</button>` : `<button class="primary" data-go>${{decode: "Decode it", df: "DF it", target: "Add target"}[to]}</button>`}</div>`;
}
function cellForm(to) {
  return cellRow(to, "data-f", false) +
    `<details style="margin-top:8px"><summary class="muted" style="cursor:pointer">add many at once</summary>
    <div data-mrows>${cellRow(to, "data-m", true).repeat(3)}</div>
    <div class="row" style="margin-top:6px"><button data-madd>+ add row</button><button class="primary" data-many>${{decode: "Decode all", df: "DF the first heard", target: "Add all targets"}[to]}</button><span class="hint" style="margin:0">Empty rows are skipped.</span></div></details>`;
}
function bindCellForm(box, to) {
  const get = (e) => !e ? undefined : e.type === "checkbox" ? e.checked : e.value.trim();
  const val = f => get($(`[data-f="${f}"]`, box));
  const flags = () => to === "target" ? {auto_decode: val("auto_decode"), auto_df: val("auto_df")} : {};
  const one = () => ({tech: val("tech"), chan: val("chan"), cid: val("cid"), cell_id: val("cell_id"), tac: val("tac"), operator: val("operator"), label: val("label")});
  $("[data-go]", box).onclick = () => {
    if (box.dataset.edit) { const id = box.dataset.edit, fields = Object.assign(one(), flags()); editCellForm(box, null); return v2("targets", {action: "set", id, fields}); }
    return v2("spec", Object.assign({to, specs: [one()]}, flags()));
  };
  const rows = $("[data-mrows]", box);
  const wire = () => { for (const b of $$("[data-mdel]", rows)) b.onclick = () => { b.closest("[data-mrow]").remove(); if (!$("[data-mrow]", rows)) rows.insertAdjacentHTML("beforeend", cellRow(to, "data-m", true)); wire(); }; };
  wire();
  $("[data-madd]", box).onclick = () => {
    const last = $$("[data-mrow]", rows).pop();
    rows.insertAdjacentHTML("beforeend", cellRow(to, "data-m", true));
    if (last) $(`[data-m="tech"]`, $$("[data-mrow]", rows).pop()).value = $(`[data-m="tech"]`, last).value;   // same kind as the row above
    wire();
  };
  $("[data-many]", box).onclick = () => {
    const specs = [];
    $$("[data-mrow]", rows).forEach((r, n) => {
      const g = f => get($(`[data-m="${f}"]`, r));
      const sp = {tech: g("tech"), chan: g("chan"), cid: g("cid"), cell_id: g("cell_id"), tac: g("tac"), operator: g("operator"), label: g("label"), _line: n + 1};
      if (!["chan", "cid", "cell_id", "tac", "operator", "label"].some(k => sp[k])) return;    // empty row
      if (to === "target") { sp.auto_decode = g("auto_decode"); sp.auto_df = g("auto_df"); }
      specs.push(sp);
    });
    if (!specs.length) return toast("fill in at least one row", true);
    return v2("spec", {to, specs});
  };
}
function editCellForm(box, t) {
  const btn = $("[data-go]", box);
  if (!btn.dataset.l) btn.dataset.l = btn.textContent;
  for (const e of $$("[data-f]", box)) {
    const f = e.dataset.f; if (f === "text") continue;
    const v = t ? t[f] : (f === "tech" ? "" : "");
    if (e.type === "checkbox") e.checked = !!v; else e.value = v === null || v === undefined ? "" : v;
  }
  if (t) { box.dataset.edit = t.id; btn.textContent = "Save changes"; box.scrollIntoView({block: "center"}); }
  else { delete box.dataset.edit; btn.textContent = btn.dataset.l; }
}
function cellActions(r) {
  return `<button class="sm ${r.df ? "on" : ""}" data-a="df" title="Direction-find this cell (one at a time)">DF</button>` +
    (r.watched ? `<button class="sm okb" data-a="unwatch" title="Stop decoding / watching this cell">Watching</button>` : `<button class="sm" data-a="decode" title="Add to the decode service's list">Decode</button>`) +
    `<button class="sm ghost" data-a="target" title="Make this cell a target">&#9873;</button>`;
}
// modem roles as on/off networks: a role key is the networks it scans ("2g", "2g3g", "5g4g"; "all" = 2G+3G+4G)
const slotTechs = slot => slot === "quectel" ? ["5g", "4g"] : ["2g", "3g", "4g"];
const roleTechs = role => role === "all" ? ["2g", "3g", "4g"] : (role.match(/\dg/g) || []);
function techsRole(slot, on) {
  const t = slotTechs(slot).filter(x => on.has(x));
  return slot !== "quectel" && t.length === 3 ? "all" : t.join("");
}
function paintTechs(c) { const on = roleTechs(c._role || ""); $$("[data-tech]", c).forEach(b => b.classList.toggle("on", on.includes(b.dataset.tech))); }
function cellAction(a, r) {
  if (a === "df") return v2("df_cell", {tech: r.tech, chan: r.chan, id: r.id, operator: r.operator, cell_id: r.cell_id});
  if (a === "decode") return v2("decode", {action: "add", tech: r.tech, chan: r.chan, id: r.id, modem_dbm: r.rsrp, label: r.operator || ""});
  if (a === "unwatch") return v2("decode", {action: "remove", keys: [r.key, r.tech + ":" + r.chan]});
  if (a === "target") return v2("targets", {action: "add", target: {tech: r.tech, chan: r.chan, cid: r.id, cell_id: r.cell_id, operator: r.operator, label: (r.operator || "") + " " + (TECH[r.tech] || "") + " " + r.chan + "/" + r.id}});
}
const CELL_COLS = [
  {k: "tech", l: "Tech", f: v => techTag(v), v: r => TECH[r.tech]},
  {k: "band", l: "Band"},
  {k: "chan", l: "Channel", num: 1, title: "EARFCN (4G), NR-ARFCN (5G), ARFCN (2G)"},
  {k: "id", l: "PCI / BSIC / PSC", num: 1},
  {k: "mhz", l: "MHz", num: 1, hide: 1},
  {k: "operator", l: "Operator"},
  {k: "cell_id", l: "Cell ID", num: 1},
  {k: "tac", l: "TAC / LAC", num: 1, hide: 1},
  {k: "rsrp", l: "Power dBm", num: 1, title: "RSRP (4G/5G) or RxLev (2G) from the modem"},
  {k: "rsrq", l: "RSRQ", num: 1, hide: 1},
  {k: "seen", l: "Modem seen", tip: r => "age " + fage(r.age_s)},
  {k: "age_s", l: "Age s", num: 1, hide: 1},
  {k: "source", l: "Heard by"},
  {k: "sdr", l: "SDR", f: v => v ? `<span class="st ok">decoded</span>` : "", v: r => r.sdr ? "yes" : "", hide: 1},
  {k: "decode", l: "Decode", f: v => stTag(v)},
  {k: "identity", l: "Decoded identity", wrap: 0},
  {k: "alerts", l: "Alerts", num: 1, f: v => v ? `<span class="badge bad">${v}</span>` : ""},
  {k: "start_gain", l: "Start gain", num: 1, f: (v, r) => isNum(v) ? `<span title="${esc(r.start_gain_how)}">${v} dB</span>` : "", hide: 1},
  {k: "target", l: "Target", f: v => v ? `<span class="st bad">&#9873; ${esc(v)}</span>` : ""},
  {k: "key", l: "Key", hide: 1},
];
const cellRowCls = r => [r.target ? "target" : "", r.df ? "dfrow" : "", r.watched ? "watch" : ""].join(" ");

/* A tool card (target box + options + start/stop), used by Tools and Wi-Fi. */
function toolCard(parent, t, onSel) {
  const saved = store.get("tool:" + t.k, {targets: "", opts: {}});
  const c = document.createElement("div");
  c.className = "card";
  c.innerHTML = `<h3><span class="dot" data-run></span>${esc(t.label)}<span class="spacer"></span><span class="muted mono" data-cpu></span></h3>
    <div class="hint">${esc(t.desc || "")}</div>
    ${t.target ? `<div class="row"><input class="tgt" style="flex:1;min-width:220px" placeholder="${esc(t.target)}" value="${esc(saved.targets)}"></div>` : ""}
    <div class="row" style="margin-top:8px">${(t.opts || []).map(o => o.type === "check" ? `<label class="chk"><input type="checkbox" data-o="${esc(o.k)}" ${saved.opts[o.k] ? "checked" : ""}> ${esc(o.label)}</label>` : `<label class="chk">${esc(o.label)} <input class="w70" data-o="${esc(o.k)}" value="${esc(saved.opts[o.k] || "")}"></label>`).join("")}
    <span class="spacer"></span><button class="primary" data-start>Start</button><button class="danger" data-stop>Stop</button></div>`;
  parent.appendChild(c);
  const read = () => {
    const opts = {};
    $$("[data-o]", c).forEach(i => { opts[i.dataset.o] = i.type === "checkbox" ? i.checked : i.value.trim(); });
    const targets = t.target ? $(".tgt", c).value.trim() : "";
    store.set("tool:" + t.k, {targets, opts});
    return {targets, opts};
  };
  $("[data-start]", c).onclick = () => { const x = read(); post("/api/control", {action: "start", job: t.k, targets: x.targets, opts: x.opts}); if (onSel) onSel(t.k); };
  $("[data-stop]", c).onclick = () => post("/api/control", {action: "stop", job: t.k});
  c.status = j => {
    j = j || {};
    $("[data-run]", c).className = "dot " + (j.running ? "on" : "");
    $("[data-cpu]", c).textContent = j.running ? `up ${fup(j.uptime)} · CPU ${fx(j.cpu_tree ?? j.cpu, 0)}%` + (j.nproc > 1 ? ` (${j.nproc} procs)` : "") : (j.exit !== null && j.exit !== undefined ? "exited " + j.exit : "");
  };
  return c;
}

// ================================================================================================ PAGES
// ---- Overview
P.overview = {
  parts: ["decode", "modems"], every: 3000,
  mount(el) {
    el.innerHTML = `<div class="grid g4 section" id="ov-cards"></div>
      <div class="row section"><button class="primary" id="ov-split">Start the modem split (2G / 4G / 5G)</button><button id="ov-mstop">Stop the modems</button>
      <button id="ov-dec">Start decode service</button><button id="ov-dfstop">Stop DF</button><span class="spacer"></span><button class="danger" id="ov-all">Stop everything</button></div>
      <div class="grid g2"><div id="ov-alerts"></div><div id="ov-right"></div></div>`;
    $("#ov-split").onclick = () => v2("modems", {action: "start"});
    $("#ov-mstop").onclick = () => v2("modems", {action: "stop"});
    $("#ov-dec").onclick = () => v2("decode", {action: (LIVE.d && LIVE.d.decode.running) ? "stop" : "start"});
    $("#ov-dfstop").onclick = () => post("/api/control", {action: "stop", job: "df"});
    $("#ov-all").onclick = () => { if (confirm("Stop every tool, modem and the decode service?")) post("/api/control", {action: "stop_all"}); };
    this.alerts = new Table($("#ov-alerts"), {id: "ov-alerts", title: "Decode alerts", maxh: "46vh", empty: "no alerts",
      key: r => r.t + r.key + r.kind, sig: () => 1,
      cols: [{k: "utc", l: "Time", f: (v, r) => hms(r.t), v: r => hms(r.t)}, {k: "key", l: "Cell"}, {k: "kind", l: "Kind", f: v => stTag(v)}, {k: "text", l: "What happened", wrap: 1}],
      rowCls: r => r.kind === "changed" || r.kind === "clone" ? "bad" : ""});
    this.auto = new Table($("#ov-right"), {id: "ov-auto", title: "Automatic actions (targets)", maxh: "46vh", empty: "nothing done automatically yet",
      key: r => r.t + r.text, cols: [{k: "t", l: "Time"}, {k: "text", l: "Action", wrap: 1}]});
  },
  live(d) {
    const j = d.jobs || {}, c = d.cells || {}, s = d.sys || {}, dc = d.decode || {}, df = d.df || {};
    const m = this.mods || [];
    const slotLine = m.map(x => `<div class="row"><span class="dot ${x.running ? "on" : ""}"></span>${esc(x.label)} <span class="muted">${esc((x.roles.find(r => r[0] === x.role) || ["", "off"])[1])}</span>${x.present ? "" : ` <span class="st warn">not plugged in</span>`}</div>`).join("");
    const b = df.bearing;
    $("#ov-cards").innerHTML = `
      <div class="card click" onclick="location.hash='cells'"><h3>Cells heard</h3><div class="big">${(c.GSM || 0) + (c.UMTS || 0) + (c.LTE || 0) + (c.NR || 0)}</div><div class="sub">2G ${c.GSM || 0} &middot; 3G ${c.UMTS || 0} &middot; 4G ${c.LTE || 0} &middot; 5G ${c.NR || 0}${d.targets ? ` &middot; <span class="${d.targets_hit ? "err" : ""}">targets heard ${d.targets_hit}/${d.targets}</span>` : ""}</div></div>
      <div class="card click" onclick="location.hash='modems'"><h3>Modems</h3>${slotLine || `<div class="sub">loading...</div>`}</div>
      <div class="card click" onclick="location.hash='decode'"><h3><span class="dot ${dc.running ? "on" : ""}"></span>Decode service</h3><div class="big">${dc.rows || 0} <span class="sub">cells</span></div><div class="sub">${dc.running ? "running" : "stopped"}${dc.round_s ? ` &middot; ${fx(dc.round_s, 1)} s a round` : ""}${dc.alerts ? ` &middot; <span class="err">${dc.alerts} alerts</span>` : ""}</div></div>
      <div class="card click" onclick="location.hash='df'"><h3><span class="dot ${df.running ? "on" : ""}"></span>Direction finding</h3><div class="big">${b && isNum(b.bearing) && df.running ? fx(b.bearing, 0) + "&deg;" : "&ndash;"}</div><div class="sub">${esc(df.key || df.mode)}${b && isNum(b.conf) ? ` &middot; confidence ${fx(b.conf, 2)}` : ""}</div></div>
      <div class="card click" onclick="location.hash='system'"><h3>Mini PC</h3><div class="big">${fx(s.cpu, 0)}<span class="sub">% CPU</span></div><div class="sub">${isNum(s.temp) ? fx(s.temp, 0) + "&deg;C" : "temp ?"} &middot; ${isNum(s.power) ? fx(s.power, 1) + " W" : "power ?"} &middot; mem ${s.mem ? fx(s.mem.used_mb / 1024, 1) + "/" + fx(s.mem.total_mb / 1024, 1) + " GB" : "?"} &middot; ${d.blades} blade(s)</div></div>`;
    this.auto.set((d.auto || []).slice().reverse());
    $("#ov-dec").textContent = dc.running ? "Stop decode service" : "Start decode service";
  },
  update(j, part) {
    if (part === "decode") this.alerts.set(((j.status || {}).alerts || []).slice().reverse());
    if (part === "modems") { this.mods = j.slots; if (LIVE.d) this.live(LIVE.d); }
  },
};

// ---- Cells
P.cells = {
  parts: ["cells"], every: 3000,
  mount(el) {
    const f = Object.assign({UMTS: true}, store.get("cells-filter", {GSM: true, LTE: true, NR: true, targets: false, watched: false}));
    this.f = f;
    el.innerHTML = `<div class="row section"><div class="seg" id="cf">${["GSM", "UMTS", "LTE", "NR"].map(t => `<button data-t="${t}" class="${f[t] ? "on" : ""}">${TECH[t]}</button>`).join("")}</div>
      <div class="seg"><button data-x="targets" class="${f.targets ? "on" : ""}">&#9873; targets only</button><button data-x="watched" class="${f.watched ? "on" : ""}">decoding only</button></div>
      <span class="spacer"></span><span class="hint" style="margin:0">Every 2G / 3G / 4G / 5G cell the modems or SDR hear. <b>DF</b> points the DF blade at one cell; <b>Decode</b> adds it to the decode service (any number).</span></div><div id="cells-t"></div>`;
    $$("#cf button, .seg [data-x]", el).forEach(b => b.onclick = () => {
      const k = b.dataset.t || b.dataset.x; f[k] = !f[k]; b.classList.toggle("on", f[k]); store.set("cells-filter", f); this.show();
    });
    this.t = new Table($("#cells-t"), {id: "cells", title: "Cells", cols: CELL_COLS, actions: cellActions, onAction: cellAction, rowCls: cellRowCls, maxh: "calc(100vh - 190px)", empty: "no cells yet - start the modems (Modems page)", sig: r => r.seen + r.decode});
  },
  show() {
    const f = this.f;
    this.t.set((this.rows || []).filter(r => f[r.tech] && (!f.targets || r.target) && (!f.watched || r.watched)));
  },
  update(j) { this.rows = j.rows || []; this.show(); },
};

// ---- Modems
P.modems = {
  parts: ["modems"], every: 3000,
  mount(el) {
    el.innerHTML = `<div class="row section"><button class="primary" id="m-start" title="Calyx 1 = 2G, Calyx 2 = 4G, Quectel = 5G">Start all (2G &middot; 4G &middot; 5G)</button><button id="m-stop">Stop all</button><span class="spacer"></span><span class="hint" style="margin:0">Start all sets Calyx 1 = 2G, Calyx 2 = 4G (also picks the DF cell for auto mode), Quectel = 5G. Click networks on a modem to turn them on / off - it scans all the lit ones in turn and restarts with them.</span></div>
      <div id="m-pi"></div><div class="grid g3 section" id="m-slots"></div><div class="grid g2"><div id="m-res"></div><div id="m-log"></div></div><div id="m-dev"></div>`;
    $("#m-start").onclick = () => v2("modems", {action: "start", default: true});
    $("#m-stop").onclick = () => v2("modems", {action: "stop"});
    this.cards = {};
    this.logSlot = store.get("modem-log", "m_calyx1");
    this.res = {};
    for (const [k, l] of [["modem", "4G cells (Calyx)"], ["modem2g", "2G cells (Calyx)"], ["modem3g", "3G cells (Calyx)"], ["modem5g", "5G / 4G cells (Quectel)"]]) this.res[k] = genericTable($("#m-res"), "mres-" + k, l, {maxh: "40vh"});
    this.log = new LogView($("#m-log"), this.logSlot, "Modem output");
    this.dev = new Table($("#m-dev"), {id: "m-dev", title: "Modems plugged in (USB)", collapsed: true, key: r => r.usb,
      cols: [{k: "kind", l: "Kind"}, {k: "usb", l: "USB position"}, {k: "product", l: "Product"}, {k: "serial", l: "Serial"}, {k: "ports", l: "Serial ports", v: r => (r.ports || []).join(" ")}, {k: "speed_mbps", l: "USB Mbps", num: 1}]});
  },
  logs() { return [this.log]; },
  card(s, j) {
    let c = this.cards[s.slot];
    if (c && c._nroles !== (s.roles || []).length) { c.remove(); c = null; }
    if (!c) {
      c = this.cards[s.slot] = document.createElement("div");
      c.className = "card slot";
      c.innerHTML = `<div class="head"><span class="dot" data-run></span><b>${esc(s.label)}</b><span class="muted" data-usb></span><span class="spacer"></span><button class="toggle" data-onoff title="On / off"></button></div>
        <div class="row"><span class="muted">Scans</span><div class="seg multi" data-roles>${slotTechs(s.slot).map(t => `<button data-tech="${t}" title="click to turn ${t.toUpperCase()} on / off">${t.toUpperCase()}</button>`).join("")}</div>
        ${s.slot === "quectel" ? `<label class="chk"><input type="checkbox" data-uk> UK bands only</label>` : `<span class="muted">USB</span><select data-bind></select>`}</div>
        <div class="kv"><span>Status</span><span data-st></span><span>CPU</span><span data-cpu class="mono"></span><span>Command</span><span data-cmd class="mono muted" style="word-break:break-all"></span></div>
        <div class="last" data-last></div><div class="row"><button class="sm ghost" data-showlog>show output &#8600;</button></div>`;
      c._nroles = (s.roles || []).length;
      c._roleKeys = (s.roles || []).map(r => r[0]);
      $("#m-slots").appendChild(c);
      $("[data-onoff]", c).onclick = () => v2("modem", {slot: s.slot, action: c._run ? "stop" : "start"});
      $$("[data-tech]", c).forEach(b => b.onclick = () => {
        const on = new Set(roleTechs(c._role || ""));
        if (on.has(b.dataset.tech)) on.delete(b.dataset.tech); else on.add(b.dataset.tech);
        if (!on.size) return toast("leave at least one network on - use the switch to turn the modem off", true);
        const role = techsRole(s.slot, on);
        if (!c._roleKeys.includes(role)) return toast("that mix is not available on this modem", true);
        c._role = role; paintTechs(c);
        return v2("modem", {slot: s.slot, role});
      });
      if ($("[data-uk]", c)) $("[data-uk]", c).onchange = e => v2("modem", {slot: s.slot, uk: e.target.checked});
      if ($("[data-bind]", c)) $("[data-bind]", c).onchange = e => v2("modem", {slot: s.slot, usb: e.target.value});
      $("[data-showlog]", c).onclick = () => { this.logSlot = "m_" + s.slot; store.set("modem-log", this.logSlot); this.log.setJob(this.logSlot, s.label + " output"); };
    }
    c._run = s.running;
    $("[data-run]", c).className = "dot " + (s.running ? "on" : s.error ? "warn" : "");
    $("[data-onoff]", c).classList.toggle("on", s.running);
    $("[data-usb]", c).textContent = (s.usb ? "USB " + s.usb : "") + (s.where ? " · on " + s.where : "");
    c._role = s.role; paintTechs(c);
    if ($("[data-uk]", c)) $("[data-uk]", c).checked = !!s.uk;
    const sel = $("[data-bind]", c);
    if (sel && document.activeElement !== sel) {
      const opts = [["", "auto (" + (s.slot === "calyx1" ? "1st" : "2nd") + " Calyx)"]].concat((j.calyx || []).map(d => [d.usb, d.usb + (d.serial ? " · " + d.serial.slice(-6) : "")]));
      sel.innerHTML = opts.map(o => `<option value="${esc(o[0])}" ${o[0] === s.bound ? "selected" : ""}>${esc(o[1])}</option>`).join("");
    }
    $("[data-st]", c).innerHTML = s.running ? `<span class="st ok">running</span> ${fup(s.uptime)}` : s.error ? `<span class="st warn">${esc(s.error)}</span>` : !s.present ? `<span class="st warn">not plugged in</span>` : `<span class="st">off</span>` + (s.exit !== null && s.exit !== undefined ? ` <span class="muted">(exit ${s.exit})</span>` : "");
    $("[data-cpu]", c).textContent = s.running ? `${fx(s.cpu_tree ?? s.cpu, 1)}%` : "";
    $("[data-cmd]", c).textContent = s.cmd || "";
    $("[data-last]", c).textContent = s.last || "";
    $("[data-last]", c).title = s.last || "";
  },
  update(j) {
    const pi = j.pi;
    $("#m-pi").innerHTML = pi ? `<div class="card section"><div class="row"><span class="dot ${pi.ok ? "on" : "bad"}"></span><b>Modems run on the modem box ${esc(pi.pi_host || pi.host)}</b>
      ${pi.ok ? `<span class="st ok">linked</span> <span class="muted">${pi.addr ? `at ${esc(pi.addr)} &middot; ` : ""}synced ${pi.age_s}s ago &middot; ${pi.rtt_ms} ms${isNum(pi.pi_temp) ? ` &middot; Pi ${fx(pi.pi_temp, 0)}&deg;C` : ""}</span>` : `<span class="st bad">not reachable</span> <span class="muted">${esc(pi.err || "")}${isNum(pi.age_s) ? ` - last heard ${pi.age_s}s ago` : ""}</span>`}
      ${isNum(pi.offset_s) && Math.abs(pi.offset_s) > 2 ? `<span class="st warn">clocks differ by ${fx(pi.offset_s, 1)} s - set up the time sync (setup_pi.sh)</span>` : ""}
      <span class="spacer"></span><a href="#settings">change</a></div></div>` : "";
    for (const s of j.slots || []) this.card(s, j);
    for (const k in this.res) this.res[k].feed((j.results || {})[k]);
    this.dev.set((j.calyx || []).map(d => Object.assign({kind: "Calyx ALA440"}, d)).concat((j.quectel || []).map(d => Object.assign({kind: "Quectel"}, d))));
  },
};

// ---- Decode
P.decode = {
  parts: ["decode"], every: 2000,
  mount(el) {
    el.innerHTML = `<div class="grid g2 section">
      <div class="card"><h3><span class="dot" id="d-run"></span>Decode service<span class="spacer"></span><button class="primary" id="d-start">Start</button><button id="d-restart">Restart</button><button class="danger" id="d-stop">Stop</button></h3>
        <div class="kv" id="d-kv"></div>
        <div class="row end" style="margin-top:10px">
          <label class="field" title="seconds between full decodes of each channel (identity checked again). Quick checks happen on the other visits"><span>Full decode every (s)</span><input class="w70" id="d-full"></label>
          <label class="field" title="a cell not heard on this many visits in a row is marked lost"><span>Lost after (visits)</span><input class="w50" id="d-lost"></label>
          <label class="field" title="seconds of air to record on a 2G full decode (longer = more chance of catching the system information)"><span>2G decode air (s)</span><input class="w50" id="d-gsms"></label>
          <label class="field" title="radio gain (dB) to use when there is no learned gain for the cell yet"><span>Gain if nothing learned</span><input class="w50" id="d-gain"></label>
          <label class="chk"><input type="checkbox" id="d-dual"> both antennas</label>
          <button id="d-save">Save</button></div>
        <div class="hint">First visit to a channel = full decode (identity). Then quick "still there" checks (0.2-0.5 s). Every <i>N</i> seconds - sooner if a cell goes missing - a full decode again; a changed identity raises an alert.</div></div>
      <div class="card"><h3>Add cells to decode</h3><div id="a-form">${cellForm("decode")}</div>
        <div class="hint">Blank PCI / BSIC / PSC = every cell on that channel. Cell ID / TAC / operator are what you expect - you get an alert if it decodes as something else. Not heard yet = saved as a target and decoded when a modem hears it.</div>
        <div class="row" style="margin-top:6px"><button class="danger sm" id="d-clear">Clear the watch list</button></div></div></div>
      <div id="d-rows"></div><div id="d-units"></div>
      <details class="card section" style="margin-bottom:14px"><summary style="cursor:pointer"><b>What the times mean</b> <span class="muted">(hover over any column heading too)</span></summary>
      <div class="kv" style="margin-top:8px">
        <span>Visit</span><span>The blade tunes to one channel, records some air and works on it. It goes round every channel on the list, one after another.</span>
        <span>Quick check</span><span>Most visits. A short recording, then a search for which cells (PCI / BSIC / PSC) are there. No identity. Fast.</span>
        <span>Full decode</span><span>Every <i>Full decode every</i> seconds (10 by default), or sooner if a cell goes missing. A longer recording, then the identity (Cell ID, TAC/LAC, operator) is decoded and compared with last time.</span>
        <span>Took</span><span>The whole visit, start to finish = Record + Processing.</span>
        <span>Air recorded</span><span>How many seconds of signal the visit used, and the sample rate (Msps). Samples = seconds x rate.</span>
        <span>Record</span><span>Time spent getting those samples from the radio. The radio streams non-stop, so most of the air is already waiting - that is why Record is shorter than Air.</span>
        <span>Processing</span><span>Took minus Record: the computer's work = Check / search + Decode.</span>
        <span>Check / search</span><span>Finding the cells in the samples.</span>
        <span>Decode</span><span>Decoding the identities (full decodes only).</span>
        <span>Revisit</span><span>Time between two visits to the same channel - how often each cell is checked. With one channel it equals Took.</span>
        <span>A round of every channel</span><span>One pass over every channel on the list.</span>
        <span>Next full in</span><span>Countdown to that channel's next full decode.</span>
        <span>History</span><span>Every visit to a channel, with averages for full decodes and quick checks.</span>
      </div></details><div class="grid g2"><div id="d-alerts"></div><div id="d-log"></div></div><div id="d-visits"></div>`;
    bindCellForm($("#a-form"), "decode");
    $("#d-start").onclick = () => v2("decode", {action: "start"});
    $("#d-restart").onclick = () => v2("decode", {action: "restart"});
    $("#d-stop").onclick = () => v2("decode", {action: "stop"});
    $("#d-clear").onclick = () => { if (confirm("Remove every cell from the decode list?")) v2("decode", {action: "clear"}); };
    $("#d-save").onclick = () => v2("decode", {action: "settings", full_every_s: $("#d-full").value, lost_after: $("#d-lost").value, gsm_full_secs: $("#d-gsms").value, gain: $("#d-gain").value, dual: $("#d-dual").checked});
    this.rows = new Table($("#d-rows"), {id: "dec-rows", title: "Cells being decoded", maxh: "50vh", empty: "nothing on the list - press Decode on a cell or add one above",
      sig: r => r.status + r.last_seen,
      cols: [
        {k: "tech", l: "Tech", f: v => techTag(v), v: r => TECH[r.tech]},
        {k: "key", l: "Cell"}, {k: "label", l: "Label"},
        {k: "status", l: "Status", f: v => stTag(v)},
        {k: "identity", l: "Identity", v: r => identText(r)},
        {k: "seen", l: "Seen", num: 1, f: (v, r) => `${r.seen}/${r.visits}`, v: r => r.visits ? r.seen / r.visits : null, title: "how many visits it was heard on / how many visits so far"},
        {k: "last_seen", l: "Last seen", f: v => hms(v), v: r => r.last_seen, title: "clock time it was last heard"},
        {k: "decode_s", l: "Decode s", num: 1, f: v => fs(v), title: "how long decoding its identity (Cell ID, TAC, operator) took on the last full decode - processing only, not recording"},
        {k: "check_s", l: "Check s", num: 1, f: v => fs(v), title: "how long the last quick check took (is it still there? - search only, no identity)"},
        {k: "record_s", l: "Record s", num: 1, f: v => fs(v), hide: 1, title: "time getting the samples on its last visit"},
        {k: "revisit_s", l: "Revisit s", num: 1, f: v => fs(v), title: "time between two visits to its channel = how often it is checked (one round of every channel)"},
        {k: "ident_t", l: "Identity checked", f: v => hms(v), hide: 1},
        {k: "recheck", l: "Last re-decode", title: "when its identity was last decoded again and whether it matched"},
        {k: "gain", l: "Gain", num: 1, f: (v, r) => isNum(v) ? `<span title="${esc(r.gain_how)}">${v} dB</span>` : ""},
        {k: "level", l: "Level dBFS", num: 1},
        {k: "modem_dbm", l: "Modem dBm", num: 1, hide: 1},
        {k: "extra", l: "Detail"},
        {k: "expect", l: "Expected", hide: 1, f: v => v ? esc(Object.entries(v).map(([k, x]) => k + " " + x).join(", ")) : "", v: r => r.expect ? JSON.stringify(r.expect) : ""},
        {k: "mismatch", l: "Not as expected", f: v => v ? `<span class="st bad">${esc(v)}</span>` : ""},
        {k: "nalerts", l: "Alerts", num: 1, f: v => v ? `<span class="badge bad">${v}</span>` : ""},
      ],
      actions: r => (r.watched ? `<button class="sm danger" data-a="rm">Remove</button>` : `<span class="faint">found on channel</span>`) + (r.id !== null && r.id !== undefined ? `<button class="sm" data-a="df">DF</button>` : ""),
      onAction: (a, r) => a === "rm" ? v2("decode", {action: "remove", keys: [r.key]}) : v2("df_cell", {tech: r.tech, chan: r.chan, id: r.id}),
      rowCls: r => r.status === "lost" ? "bad" : r.watched ? "watch" : ""});
    this.units = new Table($("#d-units"), {id: "dec-units", title: "Channels the blade hops", collapsed: false, maxh: "30vh", key: r => r.key, sig: () => 1,
      cols: [{k: "tech", l: "Tech", f: v => techTag(v)}, {k: "key", l: "Channel"}, {k: "visits", l: "Visits", num: 1, title: "visits to this channel so far"},
        {k: "how", l: "Last visit", v: r => (r.last || {}).how, title: "full decode (records more, decodes identities) or quick check (which cells are there)"},
        {k: "took", l: "Took", num: 1, v: r => (r.last || {}).took, f: (v, r) => fs((r.last || {}).took), title: "the whole last visit, start to finish = Record + Processing"},
        {k: "rec", l: "Record", num: 1, v: r => (r.last || {}).record_s, f: (v, r) => fs((r.last || {}).record_s), title: "time spent getting the samples from the radio. The radio streams non-stop, so the air is usually already waiting - this is shorter than Air recorded"},
        {k: "air", l: "Air recorded", num: 1, v: r => (r.last || {}).air_s, f: (v, r) => airTxt(r.last), title: "seconds of signal the last visit recorded, at what sample rate"},
        {k: "proc", l: "Processing", num: 1, v: r => (r.last || {}).proc_s, f: (v, r) => fs((r.last || {}).proc_s), title: "time spent searching / decoding (the visit minus getting the samples)"},
        {k: "chk", l: "Check / search", num: 1, v: r => (r.last || {}).check_s, f: (v, r) => fs((r.last || {}).check_s), title: "part of Processing: searching the samples for the cells (PCI / BSIC / PSC)"},
        {k: "dec", l: "Decode", num: 1, v: r => (r.last || {}).decode_s, f: (v, r) => fs((r.last || {}).decode_s), title: "part of Processing on a full decode: decoding the identities (MIB / SIB / system information). Blank on a quick check"},
        {k: "revisit_s", l: "Revisit", num: 1, f: v => fs(v), title: "time between two visits to this channel"},
        {k: "next_full_s", l: "Next full in", num: 1, f: v => fs(v), title: "seconds until the next full decode (every 'Full decode every' seconds, sooner if a cell goes missing)"},
        {k: "gain_how", l: "Starting gain from", title: "where the radio gain came from: this cell's last good gain, learned from the modem's power, or the default"},
        {k: "sw", l: "Radio restarted", v: r => (r.last || {}).switched ? "yes" : "", title: "yes = the radio stream had to be restarted on this visit (costs time)"}],
      actions: r => `<button class="sm" data-a="hist" title="every visit to this channel: full decodes and quick checks, with times">History</button>`,
      onAction: (a, r) => visitHistory(r.key, this.lastLog || [])});
    this.alerts = new Table($("#d-alerts"), {id: "dec-alerts", title: "Alerts", maxh: "40vh", empty: "no alerts", key: r => r.t + r.key + r.kind,
      onClear: () => v2("decode", {action: "clear_alerts"}),
      cols: [{k: "t", l: "Time", f: v => hms(v)}, {k: "key", l: "Cell"}, {k: "kind", l: "Kind", f: v => stTag(v)}, {k: "text", l: "What happened", wrap: 1}],
      rowCls: r => r.kind === "changed" || r.kind === "clone" ? "bad" : ""});
    this.log = new LogView($("#d-log"), "decode", "Decode service output");
    this.visits = new Table($("#d-visits"), {id: "dec-visits", title: "Every visit (cycle log)", maxh: "45vh", collapsed: false, key: r => r.utc + r.unit + r.visit + r.kind,
      onClear: () => v2("decode", {action: "clear_log"}),
      cols: [{k: "utc", l: "UTC"}, {k: "unit", l: "Channel"}, {k: "visit", l: "#", num: 1}, {k: "how", l: "Kind", f: (v, r) => r.kind === "alert" ? stTag("alert") : esc(v)},
        {k: "took_s", l: "Took s", num: 1, title: "the whole visit"}, {k: "air_s", l: "Air s", num: 1, title: "seconds of signal recorded"}, {k: "msps", l: "Msps", num: 1, title: "sample rate"},
        {k: "samples", l: "Samples", num: 1, title: "number of samples = Air s x Msps x 1,000,000"}, {k: "captures", l: "Recordings", num: 1, hide: 1, title: "how many separate recordings made up the air"}, {k: "radio_s", l: "Getting samples s", num: 1, title: "time spent getting the samples from the radio - short because the radio streams non-stop and the air is already waiting"},
        {k: "proc_s", l: "Processing s", num: 1, title: "search + decode time"}, {k: "record_s", l: "Record s", num: 1, hide: 1, title: "same as Getting samples, as the tool measured it"}, {k: "check_s", l: "Check s", num: 1, title: "part of Processing: finding the cells"}, {k: "decode_s", l: "Decode s", num: 1, title: "part of Processing: decoding identities (full decodes only)"},
        {k: "gain", l: "Gain", num: 1}, {k: "level", l: "Level", num: 1}, {k: "restart", l: "Radio restart"}, {k: "heard", l: "Heard"}, {k: "result", l: "Result", wrap: 1}]});
    this.formSet = false;
  },
  logs() { return [this.log]; },
  update(j) {
    const s = j.status || {};
    const st = j.settings || {};
    if (!this.formSet) {
      $("#d-full").value = st.full_every_s; $("#d-lost").value = st.lost_after; $("#d-gsms").value = st.gsm_full_secs; $("#d-gain").value = st.gain; $("#d-dual").checked = !!st.dual;
      this.formSet = true;
    }
    $("#d-run").className = "dot " + (j.running ? (s.stale ? "warn" : "on") : "");
    $("#d-kv").innerHTML = `<span>State</span><span>${j.running ? `<span class="st ok">running</span>` : `<span class="st">stopped</span>`}${s.stale ? ` <span class="st warn">no update for a minute</span>` : ""}${s.radio_error && j.running ? ` <span class="st bad">${esc(s.radio_error)}</span>` : ""}</span>
      <span>Blade</span><span class="mono">${esc(j.blade || s.blade || "first blade")}</span>
      <span title="time for one pass over every channel on the list (all channels visited once)">A round of every channel</span><span>${fs(s.round_s) || "-"}</span><span>Visits</span><span>${s.visits || 0}</span>
      <span>Antennas</span><span>${s.dual ? "both" : "RX1"}</span>`;
    const alerts = s.alerts || [];
    const byKey = {};
    for (const a of alerts) byKey[a.key] = (byKey[a.key] || 0) + 1;
    const rows = (s.rows || []).map(r => Object.assign({}, r, {nalerts: byKey[r.key] || 0, identity: identText(r)}));
    const have = new Set(rows.map(r => r.key));
    for (const e of (j.watch || {}).entries || []) {
      const k = e.tech + ":" + e.chan + (e.id === null || e.id === undefined ? "" : ":" + e.id);
      if (!have.has(k)) rows.push({key: k, tech: e.tech, chan: e.chan, id: e.id, label: e.label, watched: true, status: j.running ? "waiting" : "waiting (service stopped)", seen: 0, visits: 0});
    }
    this.rows.set(rows);
    this.units.set(s.units || []);
    this.alerts.set(alerts.slice().reverse());
    this.visits.set(j.log || []);
    this.lastLog = j.log || [];
  },
};
function airTxt(l) {
  l = l || {};
  return isNum(l.air_s) ? `${fs(l.air_s)}${l.msps ? ` @ ${l.msps} Msps` : ""}` : "";
}
// every visit to one channel (from the decode log): full decodes and quick checks, with averages
function visitHistory(unit, log) {
  const v = log.filter(r => r.unit === unit && r.kind === "visit");
  const n = x => (isNum(x) && x !== "") ? Number(x) : null;
  const avg = (rows, k) => { const a = rows.map(r => n(r[k])).filter(x => x !== null); return a.length ? a.reduce((p, q) => p + q, 0) / a.length : null; };
  const sum = (how) => { const rs = v.filter(r => r.how === how); return rs.length ? `<tr><td>${how}</td><td class="num">${rs.length}</td><td class="num">${fs(avg(rs, "took_s"))}</td><td class="num">${fs(avg(rs, "air_s"))}</td><td class="num">${fs(avg(rs, "radio_s"))}</td><td class="num">${fs(avg(rs, "proc_s"))}</td><td class="num">${fs(avg(rs, how === "full decode" ? "decode_s" : "check_s"))}</td></tr>` : ""; };
  const row = r => `<tr class="${r.how === "full decode" ? "watch" : ""}"><td>${esc(r.utc)}</td><td class="num">${esc(r.visit)}</td><td>${esc(r.how || r.result)}</td><td class="num">${fs(n(r.took_s))}</td><td class="num">${fs(n(r.air_s))}</td><td class="num">${esc(r.msps)}</td><td class="num">${esc(r.samples)}</td><td class="num">${fs(n(r.radio_s))}</td><td class="num">${fs(n(r.proc_s))}</td><td class="num">${fs(n(r.check_s))}</td><td class="num">${fs(n(r.decode_s))}</td><td>${esc(r.result)}</td></tr>`;
  modal(`${unit} - every visit`, v.length ? `
    <h3>Averages</h3><div class="tbl"><table><thead><tr><th>Kind</th><th>Visits</th><th title="whole visit = getting samples + processing">Whole visit</th><th title="seconds of signal recorded, at what sample rate">Air recorded</th><th title="time getting the samples from the streaming radio">Getting samples</th><th title="search + decode">Processing</th><th title="part of processing: finding cells / decoding identities">Check / decode</th></tr></thead><tbody>${sum("full decode")}${sum("quick check")}</tbody></table></div>
    <h3 style="margin-top:12px">Each visit (newest first)</h3><div style="max-height:60vh;overflow:auto"><div class="tbl"><table><thead><tr><th>UTC</th><th>#</th><th>Kind</th><th>Whole visit</th><th>Air</th><th>Msps</th><th>Samples</th><th>Getting samples</th><th>Processing</th><th>Check</th><th>Decode</th><th>Result</th></tr></thead><tbody>${v.map(row).join("")}</tbody></table></div></div>
    <p class="hint">Whole visit = getting samples + processing. Air = seconds of signal recorded (samples / sample rate). A full decode records more air and decodes the identity; a quick check only looks for which cells are there.</p>`
    : `<p class="muted">no visits logged for ${esc(unit)} yet - start the decode service</p>`);
}
function identText(r) {
  const x = r.ident;
  if (!x) return "";
  if (r.tech === "LTE") return `Cell ID ${x.cell_id} (eNB ${x.enb}/${x.sector}) TAC ${x.tac} ${x.operator || ""} ${x.mcc || ""}-${x.mnc || ""}`;
  if (r.tech === "NR") return `NCI ${x.nci} TAC ${x.tac ?? "?"} ${x.operator || ""}`;
  return `Cell ID ${x.cid} LAC ${x.lac} ${x.operator || ""} ${x.mcc || ""}-${x.mnc || ""}`;
}

// ---- DF
P.df = {
  parts: ["df"], every: 1500,
  mount(el) {
    el.innerHTML = `<div class="grid g2 section">
      <div class="card"><h3><span class="dot" id="f-run"></span>Direction finding<span class="spacer"></span>
        <button class="primary" id="f-start" title="Start DF on the current target (auto = the modem's pick)">Start</button><button id="f-auto" title="Follow the 4G modem's pick">Auto</button><button class="danger" id="f-stop">Stop</button></h3>
        <div class="row" style="align-items:flex-start;gap:18px"><svg class="compass" id="f-compass" viewBox="-100 -100 200 200"></svg><div style="flex:1;min-width:200px"><div class="big" id="f-bear">&ndash;</div><div class="sub" id="f-sub"></div><div class="kv" id="f-kv" style="margin-top:10px"></div></div></div></div>
      <div class="card"><h3>Calibration and set-up</h3>
        <div class="row end"><label class="field"><span>Antenna spacing (m)</span><input class="w70" id="f-sp"></label><button id="f-spsave">Save</button>
        <label class="field"><span>Average (readings)</span><input class="w50" id="f-avg" value="${esc(store.get("df-avg", 5))}"></label></div>
        <div class="row" style="margin-top:10px"><button id="f-zero" title="The array points straight at the target now: take the current reading as 0 deg">Zero on target</button><button id="f-unzero">Clear zero</button></div>
        <div class="kv" id="f-cal" style="margin-top:10px"></div>
        <div class="hint">Pick the cell to DF on the Cells page (one at a time), with the form below, or a Wi-Fi device on the Wi-Fi page.</div></div></div>
      <div class="card section"><h3>DF a cell</h3><div id="f-form">${cellForm("df")}</div>
        <div class="hint">Channel + PCI / BSIC / PSC starts DF straight away. Anything less: the strongest heard cell that fits is used. Not heard yet = saved as a target and DF starts when a modem hears it.</div></div>
      <div class="card section"><h3>Bearing per burst (newest right)</h3><canvas class="chart" id="f-chart"></canvas></div>
      <div class="grid g2"><div id="f-tim"></div><div id="f-log"></div></div><div id="f-bursts"></div>`;
    let svg = `<circle class="ring" r="92"/>`;
    for (let a = 0; a < 360; a += 15) { const r1 = a % 90 ? 86 : 80, x = Math.sin(a * Math.PI / 180), y = -Math.cos(a * Math.PI / 180); svg += `<line class="tick" x1="${x * r1}" y1="${y * r1}" x2="${x * 92}" y2="${y * 92}"/>`; }
    for (const [a, l] of [[0, "0"], [90, "+90"], [-90, "-90"], [180, "180"]]) svg += `<text class="lbl" x="${Math.sin(a * Math.PI / 180) * 70}" y="${-Math.cos(a * Math.PI / 180) * 70}">${l}</text>`;
    svg += `<path class="fan" id="f-fan" d=""/><line class="needle" id="f-needle" x1="0" y1="0" x2="0" y2="-84"/><circle r="4" fill="var(--accent)"/>`;
    $("#f-compass").innerHTML = svg;
    bindCellForm($("#f-form"), "df");
    $("#f-start").onclick = () => { store.set("df-avg", $("#f-avg").value); post("/api/control", {action: "start", job: "df", opts: {average: $("#f-avg").value}}); };
    $("#f-auto").onclick = () => post("/api/control", {action: "auto"});
    $("#f-stop").onclick = () => post("/api/control", {action: "stop", job: "df"});
    $("#f-zero").onclick = () => post("/api/df_zero", {action: "zero"});
    $("#f-unzero").onclick = () => post("/api/df_zero", {action: "clear"});
    $("#f-spsave").onclick = () => v2("settings", {spacing: $("#f-sp").value});
    this.tim = new Table($("#f-tim"), {id: "df-tim", title: "Timings", key: r => r.k, sig: () => 1, cols: [{k: "k", l: "Figure"}, {k: "v", l: "Value", num: 0}]});
    this.log = new LogView($("#f-log"), "df", "DF output");
    this.bursts = new Table($("#f-bursts"), {id: "df-bursts", title: "Bursts", maxh: "45vh", collapsed: true, key: r => r.t_full + r.kind + r.bearing,
      cols: [{k: "t", l: "Time"}, {k: "kind", l: "Kind"}, {k: "frame", l: "Frame"}, {k: "bearing", l: "Bearing", num: 1}, {k: "snr", l: "SNR", num: 1}, {k: "coh", l: "Coherence", num: 1}, {k: "dphi", l: "Phase", num: 1, hide: 1}, {k: "delay_ms", l: "Delay ms", num: 1}, {k: "mbps", l: "Mbps", num: 1, hide: 1}, {k: "dur_us", l: "Dur us", num: 1, hide: 1}],
      extra: `<a href="/api/df_bursts">&#8681; download every burst (df_bursts.csv)</a>`});
    this.spSet = false;
  },
  logs() { return [this.log]; },
  update(j) {
    const d = j.df || {}, t = d.target || {}, b = d.bearing;
    if (!this.spSet) { $("#f-sp").value = j.spacing; this.spSet = true; }
    $("#f-run").className = "dot " + (j.running ? "on" : "");
    const ok = b && isNum(b.bearing);
    $("#f-bear").innerHTML = ok ? fx(b.bearing, 1) + "&deg;" : "&ndash;";
    $("#f-sub").innerHTML = ok ? `confidence ${fx(b.conf, 2)}${b.clone ? ` &middot; <span class="err">CLONE FLAG</span>` : ""} &middot; ${esc((b.utc || "").slice(11, 19))}` : (j.running ? "waiting for a reading..." : "DF is stopped");
    const ang = ok ? Math.max(-90, Math.min(90, b.bearing)) : 0;
    $("#f-needle").setAttribute("transform", `rotate(${ang})`);
    $("#f-needle").style.opacity = ok ? 1 : .25;
    const spread = ok ? Math.max(3, (1 - Math.min(1, b.conf || 0)) * 40) : 0;
    const arc = (a) => [Math.sin(a * Math.PI / 180) * 84, -Math.cos(a * Math.PI / 180) * 84];
    const [x1, y1] = arc(ang - spread), [x2, y2] = arc(ang + spread);
    $("#f-fan").setAttribute("d", ok ? `M0 0 L${x1} ${y1} A84 84 0 0 1 ${x2} ${y2} Z` : "");
    const tl = t.wifi ? `Wi-Fi ${t.mac} ch ${t.channel} (${t.band} GHz) ${t.ssid || ""}` : t.freq ? `${TECH[t.tech] || t.tech} channel ${t.chan}${t.id !== null && t.id !== undefined ? ` ${t.tech === "GSM" ? "BSIC" : t.tech === "UMTS" ? "PSC" : "PCI"} ${t.id}` : ""}` : t.earfcn !== undefined ? `4G EARFCN ${t.earfcn} PCI ${t.pci}${t.ident && t.ident.cell_id ? " · Cell ID " + t.ident.cell_id : ""}` : "no target";
    $("#f-kv").innerHTML = `<span>Mode</span><span>${esc(j.mode)}</span><span>Target</span><span>${esc(tl)}</span>
      ${t.mhz ? `<span>Frequency</span><span>${t.mhz} MHz</span>` : ""}
      ${t.half_wave_mm ? `<span>Half wave</span><span>${t.half_wave_mm} mm ${t.spacing_ok === false ? `<span class="st bad">spacing too wide - bearings can flip</span>` : `<span class="st ok">spacing ok</span>`}</span>` : ""}
      <span>Start gain</span><span>${esc(j.gain || "default")}</span><span>Blade</span><span class="mono">${esc(j.blade || "first blade")}</span>`;
    const cal = d.cal;
    $("#f-cal").innerHTML = cal && cal.key ? `<span>Zero for</span><span class="mono">${esc(cal.key)}</span><span>Offset</span><span>${isNum(cal.cal_phase) ? fx(cal.cal_phase, 3) + " rad" : "none"}</span>${cal.utc ? `<span>Set</span><span>${esc(cal.utc)}</span>` : ""}` : `<span>Zero</span><span class="muted">point DF at something first</span>`;
    const bursts = d.bursts || [];
    this.bursts.set(bursts);
    const vals = bursts.slice(0, 200).reverse().map(x => isNum(x.bearing) ? Number(x.bearing) : null);
    const css = getComputedStyle(document.documentElement);
    lineChart($("#f-chart"), [{label: "bearing", color: css.getPropertyValue("--accent").trim(), values: vals, min: -90, max: 90, unit: "°"}]);
    const tm = j.timings || {}, rows = [];
    if (tm.df) for (const [k, v] of Object.entries(tm.df)) rows.push({k: "DF " + k.replace(/_/g, " "), v});
    if (tm.stability) for (const [k, v] of Object.entries(tm.stability)) rows.push({k: "stability " + k.replace(/_/g, " "), v});
    if (d.stream) for (const [k, v] of Object.entries(d.stream)) rows.push({k: "stream " + k.replace(/_/g, " "), v});
    this.tim.set(rows);
  },
};

// ---- Tools / scans
// ------------------------------------------------------------------------------------- 4-antenna array (3 blades)
const ARR_TECH = [["lte", "4G", "EARFCN", "PCI"], ["gsm", "2G", "ARFCN", "BSIC"], ["umts", "3G", "UARFCN", "PSC"], ["nr", "5G", "NR-ARFCN", "PCI"]];
const ARR_STEPS = {
  starting: "Starting blades B and C", splitter: "Cables onto the splitter", calibrating: "Calibrating",
  cal_failed: "Calibration has FAIL lines", antennas: "Cables back onto the antennas", starting_df: "Starting bearings",
  running: "Bearings running", done: "Finished", error: "Stopped with an error",
  rot1: "Splitter test 1 of 4", rot2: "Splitter test 2 of 4", rot3: "Splitter test 3 of 4", rot4: "Splitter test 4 of 4",
};
P.array = {
  parts: ["array"], every: 1500,
  mount(el) {
    el.innerHTML = `<div class="card section" id="a-need" style="display:none"></div>
      <div class="grid g2 section">
      <div class="card"><h3 style="flex-wrap:wrap;gap:6px"><span class="dot" id="a-run"></span>Bearings<span class="spacer"></span>
        <button id="a-check" title="Check clocks, phases, cables through the splitter (PASS / FAIL)">Check array</button>
        <button id="a-split" title="Measure the splitter's 4 ports (you move the cables 4 times) - once per band">Splitter test</button>
        <button class="primary" id="a-start" title="Calibrate through the splitter, then bearings on the antennas">Start bearings</button>
        <button id="a-recal" title="Calibrate again without stopping (cables onto the splitter and back)">Recalibrate</button>
        <button class="danger" id="a-stop">Stop</button></h3>
        <div id="a-step"></div>
        <div class="row" style="align-items:flex-start;gap:18px;margin-top:10px"><svg class="compass" id="a-compass" viewBox="-100 -100 200 200"></svg>
          <div style="flex:1;min-width:200px"><div class="big" id="a-bear">&ndash;</div><div class="sub" id="a-sub"></div><div class="kv" id="a-kv" style="margin-top:10px"></div></div></div></div>
      <div class="card"><h3>Set-up</h3>
        <div class="row end">
          <label class="field" title="Decode blade; sends the calibration signal from TX1 and gives the clock (CLK OUT)"><span>Blade A (decode, cal TX, clock)</span><select data-r="A"></select></label>
          <label class="field" title="Array channels 1 (RX1) and 2 (RX2); clock in from A"><span>Blade B (RX1, RX2)</span><select data-r="B"></select></label>
          <label class="field" title="Array channels 3 (RX1) and 4 (RX2); clock in from B"><span>Blade C (RX1, RX2)</span><select data-r="C"></select></label></div>
        <div class="row end" style="margin-top:8px">
          <label class="field"><span>Kind</span><select data-a="tech">${ARR_TECH.map(t => `<option value="${t[0]}">${t[1]}</option>`).join("")}</select></label>
          <label class="field"><span id="a-chl">EARFCN</span><input class="w70" data-a="chan"></label>
          <label class="field"><span id="a-idl">PCI</span><input class="w50" data-a="id"></label>
          <label class="field" title="Frequency for Check array / Splitter test"><span>Check at MHz</span><input class="w70" data-a="mhz"></label></div>
        <div class="row end" style="margin-top:8px">
          <label class="field" title="Square: B-RX1 front-left, B-RX2 front-right, C-RX1 back-right, C-RX2 back-left. Line: all four in a row."><span>Layout</span><select data-a="geometry"><option value="square">square (360&deg;)</option><option value="line">line (&plusmn;90&deg;)</option></select></label>
          <label class="field" title="Square: side length. Line: gap between neighbours. Under half a wavelength: 150 / MHz metres"><span>Spacing (m)</span><input class="w70" data-a="spacing"></label>
          <label class="field"><span>Method</span><select data-a="method"><option value="music">MUSIC</option><option value="capon">Capon</option></select></label>
          <label class="field"><span>Average</span><input class="w50" data-a="average"></label>
          <label class="field" title="Fixed once calibrated: changing it = recalibrate"><span>RX gain dB</span><input class="w50" data-a="gain"></label>
          <label class="field" title="chain: U.FL leads A CLK OUT -> B CLK IN, B CLK OUT -> C CLK IN. own: only to test"><span>Clock</span><select data-a="clock"><option value="chain">chain (A&rarr;B&rarr;C)</option><option value="own">own (test only)</option></select></label>
          <button id="a-save">Save</button></div>
        <div class="hint">Front (0&deg;) = the B-RX1 / B-RX2 edge, clockwise. Changing frequency, gain or blades needs a new calibration. The decode is paused for the few seconds blade A sends the calibration signal, and started again by itself.</div></div></div>
      <div class="grid g2"><div id="a-checks"></div><div id="a-cal"></div></div>
      <div class="grid g2"><div id="a-ports"></div><div id="a-log"></div></div>`;
    let svg = `<circle class="ring" r="92"/>`;
    for (let a = 0; a < 360; a += 15) { const r1 = a % 90 ? 86 : 80, x = Math.sin(a * Math.PI / 180), y = -Math.cos(a * Math.PI / 180); svg += `<line class="tick" x1="${x * r1}" y1="${y * r1}" x2="${x * 92}" y2="${y * 92}"/>`; }
    for (const [a, l] of [[0, "0"], [90, "90"], [180, "180"], [270, "270"]]) svg += `<text class="lbl" x="${Math.sin(a * Math.PI / 180) * 70}" y="${-Math.cos(a * Math.PI / 180) * 70}">${l}</text>`;
    svg += `<path id="a-spec" d="" style="fill:color-mix(in srgb, var(--accent) 18%, transparent);stroke:var(--accent);stroke-width:1"/><g id="a-needles"></g><circle r="4" fill="var(--accent)"/>`;
    $("#a-compass").innerHTML = svg;
    const val = () => { const o = {}; $$("[data-a]").forEach(x => { o[x.dataset.a] = x.value; }); $$("[data-r]").forEach(x => { if (x.value) o[x.dataset.r] = x.value; }); return o; };
    const lbl = () => { const t = ARR_TECH.find(t => t[0] === $("[data-a=tech]").value) || ARR_TECH[0]; $("#a-chl").textContent = t[2]; $("#a-idl").textContent = t[3]; };
    $("[data-a=tech]").onchange = lbl;
    $("#a-save").onclick = () => v2("array", Object.assign({action: "save"}, val()));
    const saveThen = act => v2("array", Object.assign({action: "save"}, val()), true).then(() => v2("array", {action: act}));
    $("#a-check").onclick = () => saveThen("check");
    $("#a-split").onclick = () => saveThen("splitter");
    $("#a-start").onclick = () => saveThen("start");
    $("#a-recal").onclick = () => v2("array", {action: "recal"});
    $("#a-stop").onclick = () => v2("array", {action: "stop"});
    this.lbl = lbl;
    this.checks = new Table($("#a-checks"), {id: "arr-checks", title: "Checks", key: r => r.check + r.chan, rowCls: r => r.ok ? "" : "dfrow",
      cols: [{k: "ok", l: "", f: v => v ? `<span class="st ok">PASS</span>` : `<span class="st bad">FAIL</span>`}, {k: "check", l: "Check"}, {k: "chan", l: "Channel"}, {k: "value", l: "Value"}, {k: "why", l: "If it fails", wrap: 1}]});
    this.cal = new Table($("#a-cal"), {id: "arr-cal", title: "Calibration (vs B-RX1)", key: r => r.chan,
      cols: [{k: "chan", l: "Channel"}, {k: "offset", l: "Start offset (samples)", num: 1, title: "How many samples later this blade's stream started than B's (lined up automatically)"},
        {k: "delay_ns", l: "Delay ns", num: 1, f: v => fx(v, 2)}, {k: "phase_deg", l: "Phase °", num: 1, f: v => fx(v, 1)}, {k: "gain_db", l: "Level dB", num: 1, f: v => fx(v, 1)},
        {k: "coh", l: "Coherence", num: 1, f: v => fx(v, 3)}, {k: "snr_db", l: "S/N dB", num: 1, f: v => fx(v, 0)}, {k: "jitter_deg", l: "Jitter °", num: 1, f: v => fx(v, 2)}, {k: "drift_hz", l: "Drift Hz", num: 1, f: v => fx(v, 3)}]});
    this.ports = new Table($("#a-ports"), {id: "arr-ports", title: "Splitter ports (measured by the splitter test)", key: r => r.mhz + "/" + r.port,
      cols: [{k: "mhz", l: "MHz"}, {k: "port", l: "Port"}, {k: "phase", l: "Phase °", num: 1, f: v => fx(v, 2)}, {k: "gain", l: "Level dB", num: 1, f: v => fx(v, 2)}, {k: "fit", l: "Fit °", num: 1, f: v => fx(v, 2)}, {k: "utc", l: "Measured"}]});
    this.log = new LogView($("#a-log"), "array", "Array output");
    this.filled = false;
  },
  logs() { return [this.log]; },
  update(j) {
    const s = j.settings || {}, roles = j.roles || {}, st = j.state || {}, live = j.live || {};
    if (this.log.job !== j.job) this.log.setJob(j.job, j.job === "array" ? "Array output" : "Array check output");
    const nb = j.n_blades || 0;
    $("#a-need").style.display = nb < 3 ? "" : "none";
    $("#a-need").innerHTML = `<b>Needs 3 blades plugged in - ${nb} now.</b> The normal decode and DF keep running on one blade exactly as before; nothing on this page runs until the other two blades are in. Wiring: U.FL leads A CLK OUT &rarr; B CLK IN and B CLK OUT &rarr; C CLK IN, blades on blue USB 3 ports.`;
    if (!this.filled) {
      const ser = Array.from(new Set((j.blades || []).map(b => b.serial).concat(Object.values(roles).filter(v => typeof v === "string" && v.length > 8))));
      $$("[data-r]").forEach(x => { const k = x.dataset.r; x.innerHTML = `<option value="">(pick)</option>` + ser.map(v => { const b = (j.blades || []).find(b => b.serial === v); return `<option value="${esc(v)}" ${roles[k] === v ? "selected" : ""}>${esc(v.slice(0, 10))}${b ? (b.role ? " - " + esc(b.role) : "") : " (not plugged in)"}</option>`; }).join(""); });
      $$("[data-a]").forEach(x => { const v = s[x.dataset.a]; if (v !== null && v !== undefined) x.value = v; });
      this.lbl(); this.filled = true;
    }
    const running = Object.values(j.running || {}).some(Boolean);
    $("#a-run").className = "dot " + (running ? "on" : "");
    ["#a-check", "#a-split", "#a-start"].forEach(b => { $(b).disabled = nb < 3 || running; });
    $("#a-recal").disabled = !(j.running || {}).array || st.step !== "running";
    // the step box: what the tool is waiting for, with its buttons
    let step = "";
    if (st.step && !st.stale) {
      const base = (st.step || "").split(":")[0], title = ARR_STEPS[base] || base;
      const btns = (st.choices || []).map(c => `<button class="${c === "ok" || c === "retry" ? "primary" : ""}" data-go="${esc(c)}">${c === "ok" ? "Done - carry on" : esc(c)}</button>`).join("");
      step = `<div class="card" style="border-color:var(--accent);margin:0"><b>${esc(title)}</b>${j.paused_decode ? ` <span class="st warn">decode paused</span>` : ""}<div style="margin:6px 0">${esc(st.text || "")}</div><div class="row">${btns}</div></div>`;
    } else if (st.stale && st.step) {
      step = `<div class="muted">Last run: ${esc(ARR_STEPS[(st.step || "").split(":")[0]] || st.step)}${st.text ? " - " + esc(st.text) : ""}</div>`;
    } else step = `<div class="muted">Not running. Check array first, then Start bearings.</div>`;
    if (this.stepHtml !== step) {
      $("#a-step").innerHTML = step; this.stepHtml = step;
      $$("[data-go]", $("#a-step")).forEach(b => { b.onclick = () => v2("array", {action: "go", step: st.step, answer: b.dataset.go}); });
    }
    // bearings
    const inst = (live.instances || []), fresh = live.utc && running && (j.running || {}).array;
    const main = inst[0];
    $("#a-bear").innerHTML = fresh && main ? fx(main.bearing, 1) + "&deg;" : "&ndash;";
    $("#a-sub").innerHTML = fresh && main ? `confidence ${fx(main.confidence * 100, 0)}% &middot; ${esc(live.method || "").toUpperCase()} &middot; ${esc((live.utc || "").slice(11, 19))}${inst.length > 1 ? ` &middot; <span class="err">SAME IDENTITY FROM ${inst.length} PLACES (clone?)</span>` : ""}` : (running ? "waiting for a reading..." : "stopped");
    const line = live.geometry === "line";
    const pt = (az, r) => [Math.sin(az * Math.PI / 180) * r, -Math.cos(az * Math.PI / 180) * r];
    $("#a-needles").innerHTML = fresh ? inst.map((b, i) => { const [x, y] = pt(b.bearing, 84); return `<line x1="0" y1="0" x2="${x}" y2="${y}" style="stroke:${i ? "var(--bad)" : "var(--accent)"};stroke-width:3;stroke-linecap:round"/><text class="lbl" x="${x * 1.08}" y="${y * 1.08}">${esc(b.label)}</text>`; }).join("") : "";
    if (fresh && main && main.spectrum_az) {
      const d = main.spectrum_az.map((az, i) => { const db = Math.max(-30, Math.min(0, main.spectrum_db[i])); const [x, y] = pt(az, 20 + 64 * (db + 30) / 30); return (i ? "L" : "M") + x.toFixed(1) + " " + y.toFixed(1); }).join(" ") + (line ? " L0 0 Z" : " Z");
      $("#a-spec").setAttribute("d", d);
    } else $("#a-spec").setAttribute("d", "");
    const tt = ARR_TECH.find(t => t[0] === s.tech) || ARR_TECH[0];
    $("#a-kv").innerHTML = `<span>Target</span><span>${esc(live.target || `${tt[1]} ${tt[2]} ${s.chan ?? "?"} ${tt[3]} ${s.id ?? "?"}`)}</span>
      ${live.freq_mhz ? `<span>Frequency</span><span>${fx(live.freq_mhz, 3)} MHz</span>` : ""}
      <span>Layout</span><span>${esc(s.geometry)} ${esc(s.spacing)} m</span>
      ${isNum(live.cal_age_s) && fresh ? `<span>Calibrated</span><span>${fage(live.cal_age_s)} ago</span>` : ""}
      ${live.gaps && fresh ? `<span>USB gaps</span><span class="err">${live.gaps}</span>` : ""}
      <span>Blades</span><span class="mono">A ${esc((roles.A || "?").slice(0, 8))} &middot; B ${esc((roles.B || "?").slice(0, 8))} &middot; C ${esc((roles.C || "?").slice(0, 8))}</span>`;
    this.checks.set(st.checks || (j.check || {}).checks || []);
    this.cal.set(st.cal || []);
    const ports = [];
    for (const [mhz, v] of Object.entries(j.splitter || {})) (v.phase_deg || []).forEach((ph, i) => ports.push({mhz, port: i + 1, phase: ph, gain: (v.gain_db || [])[i], fit: v.fit_deg, utc: (v.utc || "").replace("T", " ").slice(0, 16)}));
    this.ports.set(ports);
  },
};

P.tools = {
  parts: ["tools"], every: 2500,
  mount(el) {
    el.innerHTML = `<div class="toolgrid"><div class="card toollist" id="t-list"></div><div id="t-main"><div id="t-card"></div><div id="t-tables"></div><div id="t-log"></div></div></div>`;
    this.sel = store.get("tool-sel", "lte");
    this.tables = {};
    this.log = new LogView($("#t-log"), this.sel, "Output");
    this.built = false;
  },
  logs() { return [this.log]; },
  select(k) {
    this.sel = k; store.set("tool-sel", k);
    $$(".toolitem", $("#t-list")).forEach(x => x.classList.toggle("sel", x.dataset.k === k));
    const t = (this.tools || []).find(x => x.k === k);
    $("#t-card").innerHTML = ""; $("#t-tables").innerHTML = ""; this.tables = {};
    if (t) this.card = toolCard($("#t-card"), t, () => {});
    this.log.setJob(k, (t ? t.label : k) + " output");
    if (this.last) this.update(this.last);
  },
  live(d) {
    if (!this.built) return;
    const j = d.jobs || {};
    $$(".toolitem", $("#t-list")).forEach(x => {
      const r = j[x.dataset.k] || {};
      $(".dot", x).className = "dot " + (r.running ? "on" : "");
      $(".cpu", x).textContent = r.running ? fx(r.cpu_tree ?? r.cpu, 0) + "%" : "";
    });
    if (this.card) this.card.status(j[this.sel]);
  },
  update(j) {
    this.last = j;
    this.tools = j.tools || [];
    if (!this.built) {
      let html = "", g = "";
      for (const t of this.tools) {
        if (t.group !== g) { g = t.group; html += `<div class="grp">${esc(g)}</div>`; }
        html += `<div class="toolitem" data-k="${esc(t.k)}"><span class="dot"></span>${esc(t.label)}<span class="cpu"></span></div>`;
      }
      $("#t-list").innerHTML = html + `<div class="hint" style="margin-top:12px">The modems are on the Modems page, the decode service on Decode, DF on DF. Old page: <a href="/classic">/classic</a></div>`;
      $$(".toolitem", $("#t-list")).forEach(x => x.onclick = () => this.select(x.dataset.k));
      this.built = true;
      this.select(this.tools.find(t => t.k === this.sel) ? this.sel : (this.tools[0] || {}).k);
      if (LIVE.d) this.live(LIVE.d);
      return;
    }
    const k = this.sel;
    const want = [["att", (j.attempts || {})[k], "Every channel tried"], ["log", (j.attempts || {})[k + "_log"], "Cycle log"], ["res", (j.results || {})[k], "Results"]];
    for (const [n, tab, title] of want) {
      if (!tab) continue;
      if (!this.tables[n]) this.tables[n] = genericTable($("#t-tables"), "tool-" + k + "-" + n, (tab.label ? tab.label + " - " : "") + title, {maxh: "45vh"});
      this.tables[n].feed(tab);
    }
    const dec = ((j.timings || {}).decode || {})[k];
    if (dec && !this.tables.dec) { this.tables.dec = document.createElement("div"); this.tables.dec.className = "hint"; $("#t-tables").prepend(this.tables.dec); }
    if (dec) this.tables.dec.innerHTML = `Decode time: last <b>${dec.last} ms</b>, median <b>${dec.med} ms</b> over ${dec.n} (${esc(dec.id)} &rarr; ${esc(dec.result)})${dec.mib ? `, search + MIB ${dec.mib} ms` : ""}`;
  },
};

// ---- Wi-Fi
P.wifi = {
  parts: ["wifi"], every: 3000,
  mount(el) {
    el.innerHTML = `<div class="grid g2 section" id="w-tools"></div>
      <div class="card section"><h3>DF on a Wi-Fi device</h3><div class="row"><label class="chk">workers <input class="w50" id="w-workers" value="${esc(store.get("w-workers", 4))}"></label>
      <label class="chk"><input type="checkbox" id="w-stream" ${store.get("w-stream", true) ? "checked" : ""}> continuous stream</label>
      <label class="chk">average <input class="w50" id="w-avg" value="${esc(store.get("w-avg", 5))}"></label>
      <span class="spacer"></span><label class="chk">MAC <input class="w200" id="w-mac" placeholder="aa:bb:cc:dd:ee:ff"></label><label class="chk">ch <input class="w50" id="w-ch"></label><button class="primary" id="w-df">DF this MAC</button></div>
      <div class="hint">More workers = more of the air decoded in continuous mode (each is a CPU core). Press DF on an access point below, or type a MAC and channel.</div><div id="w-target" class="hint"></div></div>
      <div id="w-aps"></div><div id="w-att"></div>`;
    this.cards = {};
    this.toolsBuilt = false;
    const df = (mac, ch, band, ssid, std) => {
      store.set("w-workers", $("#w-workers").value); store.set("w-stream", $("#w-stream").checked); store.set("w-avg", $("#w-avg").value);
      post("/api/wifi_target", {mac, channel: ch, band, ssid, std, workers: $("#w-workers").value, stream: $("#w-stream").checked, average: $("#w-avg").value});
    };
    $("#w-df").onclick = () => df($("#w-mac").value, $("#w-ch").value, "", "", "");
    this.aps = new Table($("#w-aps"), {id: "wifi-aps", title: "Access points", maxh: "55vh", key: r => r.bssid, sig: r => r.last,
      cols: [{k: "ssid", l: "SSID"}, {k: "bssid", l: "BSSID"}, {k: "device", l: "Maker / device"}, {k: "band_ghz", l: "Band"}, {k: "channel", l: "Ch", num: 1},
        {k: "width_mhz", l: "Width", num: 1}, {k: "security", l: "Security"}, {k: "standards", l: "Std"}, {k: "snr_db", l: "SNR", num: 1}, {k: "beacons", l: "Beacons", num: 1}, {k: "last", l: "Last heard"}],
      actions: r => `<button class="sm" data-a="df">DF</button>`,
      onAction: (a, r) => df(r.bssid, r.channel, r.band_ghz, r.ssid, r.standards),
      rowCls: r => this.target && this.target.mac === (r.bssid || "").toLowerCase() ? "dfrow" : ""});
    this.att = {};
  },
  live(d) { for (const k in this.cards) this.cards[k].status((d.jobs || {})[k]); },
  update(j) {
    this.target = j.target;
    if (!this.toolsBuilt && LIVE.d) {
      getJ("/api/v2/part/tools").then(t => {
        for (const s of (t.tools || []).filter(x => x.k === "wifi" || x.k === "wifi_watch")) this.cards[s.k] = toolCard($("#w-tools"), s);
        if (LIVE.d) this.live(LIVE.d);
      });
      this.toolsBuilt = true;
    }
    $("#w-target").innerHTML = j.target ? `DF target: <b>${esc(j.target.mac)}</b> ch ${esc(j.target.channel)} (${esc(j.target.band)} GHz) ${esc(j.target.ssid || "")} &middot; DF mode ${esc(j.df_mode)}` : "";
    this.aps.set(j.aps || []);
    for (const [k, l] of [["wifi", "Channels swept"], ["wifi_watch", "Devices (Wi-Fi watch)"], ["wifi_watch_log", "Wi-Fi watch reads"]]) {
      const tab = (j.attempts || {})[k];
      if (!tab) continue;
      if (!this.att[k]) this.att[k] = genericTable($("#w-att"), "wifi-" + k, l, {maxh: "45vh"});
      this.att[k].feed(tab);
    }
  },
};

// ---- System
P.system = {
  parts: ["system"], every: 2000,
  mount(el) {
    el.innerHTML = `<div class="grid g4 section" id="s-cards"></div>
      <div class="card section"><h3>CPU per thread<span class="spacer"></span><span class="legend"><span><i style="background:var(--ok)"></i>user</span><span><i style="background:var(--bad)"></i>system</span><span><i style="background:var(--info)"></i>nice (the tools run niced)</span><span><i style="background:var(--warn)"></i>I/O wait</span></span></h3><div class="cores" id="s-cores"></div></div>
      <div class="card section"><h3>History (last 10 min)<span class="spacer"></span><span class="legend"><span><i style="background:var(--accent)"></i>CPU %</span><span><i style="background:var(--bad)"></i>temp &deg;C</span><span><i style="background:var(--warn)"></i>power W</span></span></h3><canvas class="chart" id="s-chart" style="height:200px"></canvas></div>
      <div class="grid g2"><div class="card section" id="s-pwr"></div><div class="card section" id="s-temps"></div></div>
      <div id="s-jobs"></div><div id="s-procs"></div>`;
    this.jobs = new Table($("#s-jobs"), {id: "sys-jobs", title: "Each tool's CPU (including the processes it started: srsRAN, gr-gsm, workers...)", key: r => r.name, sig: () => 1,
      cols: [{k: "name", l: "Tool"}, {k: "pid", l: "PID", num: 1}, {k: "uptime", l: "Up", f: v => fup(v), num: 1},
        {k: "cpu", l: "Main process %", num: 1, f: v => fx(v, 1)}, {k: "cpu_tree", l: "With children %", num: 1, f: v => `<b>${fx(v, 1)}</b>`},
        {k: "cores", l: "= cores", num: 1, v: r => isNum(r.cpu_tree) ? (r.cpu_tree / 100).toFixed(2) : ""},
        {k: "nproc", l: "Procs", num: 1}, {k: "mem_mb", l: "Memory", num: 1, f: v => fmb(v)},
        {k: "procs", l: "Busiest processes", v: r => (r.procs || []).map(p => `${p[1]} ${fx(p[2], 0)}%`).join(", "), wrap: 1}],
      empty: "no tool running"});
    this.procs = new Table($("#s-procs"), {id: "sys-procs", title: "Processes (like htop)", maxh: "60vh", key: r => r.pid, sig: () => 1, group: "",
      cols: [{k: "pid", l: "PID", num: 1}, {k: "user", l: "User"}, {k: "cpu", l: "CPU %", num: 1, f: v => fx(v, 1)}, {k: "mem_mb", l: "Mem", num: 1, f: v => fmb(v)},
        {k: "on_cpu", l: "On CPU", num: 1, title: "the thread the process last ran on"}, {k: "state", l: "S"}, {k: "nice", l: "Nice", num: 1}, {k: "threads", l: "Thr", num: 1}, {k: "cmd", l: "Command", wrap: 0}]});
  },
  update(j) {
    const s = j.snap || {};
    const tot = s.total || {};
    const mem = s.mem || {};
    const hot = s.cpu_temp >= 85 ? "err" : "";
    $("#s-cards").innerHTML = `
      <div class="card"><h3>CPU</h3><div class="big">${fx(tot.total, 0)}%</div><div class="sub">${esc(s.model || "")}<br>${s.cores || "?"} cores / ${s.ncpu || "?"} threads &middot; load ${(s.load || []).join(" ")}</div></div>
      <div class="card"><h3>Temperature</h3><div class="big ${hot}">${isNum(s.cpu_temp) ? fx(s.cpu_temp, 0) + "&deg;C" : "&ndash;"}</div><div class="sub">CPU package${isNum(j.blade_temp) ? ` &middot; blade ${j.blade_temp}&deg;C` : ""}</div></div>
      <div class="card"><h3>Power</h3><div class="big">${isNum(s.power_w) ? fx(s.power_w, 1) + " W" : "&ndash;"}</div><div class="sub">${esc(s.power_src || "no power sensor on this PC")}</div></div>
      <div class="card"><h3>Memory</h3><div class="big">${fx((mem.used_mb || 0) / 1024, 1)} <span class="sub">/ ${fx((mem.total_mb || 0) / 1024, 1)} GB</span></div><div class="bar" style="margin:6px 0"><i style="width:${mem.total_mb ? 100 * mem.used_mb / mem.total_mb : 0}%"></i></div><div class="sub">swap ${fx((mem.swap_used_mb || 0) / 1024, 1)} / ${fx((mem.swap_total_mb || 0) / 1024, 1)} GB &middot; disk ${j.disk ? j.disk.free_gb + " GB free" : "?"} &middot; up ${fup(s.uptime_s)} &middot; ${s.tasks || 0} tasks, ${s.running || 0} running</div></div>`;
    const fr = s.freq_mhz || [];
    $("#s-cores").innerHTML = (s.per_cpu || []).map((c, i) => `<div class="core"><span>cpu${i}</span><div class="bar"><i class="u" style="width:${c.user}%"></i><i class="s" style="left:${c.user}%;width:${c.system}%"></i><i class="n" style="left:${c.user + c.system}%;width:${c.nice}%"></i><i class="w" style="left:${c.user + c.system + c.nice}%;width:${c.iowait}%"></i></div><span class="right">${fx(c.total, 0)}%</span><span class="muted right">${isNum(fr[i]) ? fr[i] + " MHz" : ""}</span></div>`).join("") || `<span class="muted">waiting for the first sample...</span>`;
    const h = j.history || [];
    const css = getComputedStyle(document.documentElement);
    lineChart($("#s-chart"), [
      {color: css.getPropertyValue("--accent").trim(), values: h.map(x => x.cpu), min: 0, max: 100, unit: "%"},
      {color: css.getPropertyValue("--bad").trim(), values: h.map(x => x.temp), min: 30, max: 100, unit: "°"},
      {color: css.getPropertyValue("--warn").trim(), values: h.map(x => x.power), min: 0, max: Math.max(30, ...h.map(x => x.power || 0))},
    ]);
    if (!this.pwrBuilt || this.pwrSig !== JSON.stringify([s.boost, s.profile, s.profiles])) {
      this.pwrSig = JSON.stringify([s.boost, s.profile, s.profiles]); this.pwrBuilt = true;
      $("#s-pwr").innerHTML = `<h3>Power and boost</h3><div class="row"><span>CPU boost</span>${s.boost === null || s.boost === undefined ? `<span class="muted">not available on this PC</span>` : `<button class="toggle ${s.boost ? "on" : ""}" id="s-boost"></button><span class="muted">${s.boost ? "on - fastest, hottest" : "off - cooler, less power"}</span>`}</div>
        <div class="row" style="margin-top:10px"><span>Power profile</span>${(s.profiles || []).length ? `<div class="seg">${s.profiles.map(p => `<button data-prof="${esc(p)}" class="${p === s.profile ? "on" : ""}">${esc(p)}</button>`).join("")}</div>` : `<span class="muted">not available on this PC</span>`}</div>
        <div class="hint">Boost off keeps the CPU well under its temperature limit for long field runs; the decoders lose a little speed. Needs the dashboard run with sudo.</div>`;
      if ($("#s-boost")) $("#s-boost").onclick = () => v2("system", {boost: !s.boost});
      $$("[data-prof]", $("#s-pwr")).forEach(b => b.onclick = () => v2("system", {profile: b.dataset.prof}));
    }
    const temps = s.temps || [];
    $("#s-temps").innerHTML = `<h3>Temperatures</h3>${temps.length ? `<div class="kv">${temps.map(t => `<span>${esc(t.chip)} ${esc(t.label || "")}</span><span class="${t.c >= 85 ? "err" : ""}">${fx(t.c, 1)} &deg;C${t.crit ? ` <span class="faint">(limit ${t.crit})</span>` : ""}</span>`).join("")}</div>` : `<span class="muted">no temperature sensors found</span>`}`;
    const jobs = Object.entries(j.jobs || {}).filter(([, v]) => v.running).map(([k, v]) => Object.assign({name: k}, v));
    this.jobs.set(jobs);
    this.procs.set(j.top || []);
  },
};

// ---- Files / logs
P.files = {
  parts: ["files"], every: 5000,
  mount(el) {
    el.innerHTML = `<div class="card section"><h3><span class="dot" id="r-dot"></span>Field recording<span class="spacer"></span></h3>
      <div class="row"><input class="w200" id="r-label" placeholder="place / test name"><button class="primary" id="r-btn">Start recording</button><span class="muted" id="r-st"></span></div>
      <div class="hint">One folder per session: system stats every poll, every result table, the DF readings, the pcaps and IQ written meanwhile, and each tool's terminal. Download it as a zip below.</div></div>
      <div id="f-rec"></div><div id="f-pcap"></div><div id="f-iq"></div><div id="f-logs"></div><div id="f-csv"></div>`;
    $("#r-btn").onclick = () => post("/api/record", {label: $("#r-label").value});
    this.rec = new Table($("#f-rec"), {id: "files-rec", title: "Recordings", key: r => r.name, sig: () => 1,
      cols: [{k: "name", l: "Session"}, {k: "mb", l: "Size", num: 1, f: v => fmb(v)}, {k: "files", l: "Files", num: 1}, {k: "pcaps", l: "pcaps", num: 1}, {k: "iq", l: "IQ", num: 1}, {k: "terminals", l: "Terminals", num: 1}, {k: "age", l: "Age", num: 1, f: v => fage(v)}],
      actions: () => `<button class="sm" data-a="zip">&#8681; zip</button><button class="sm danger" data-a="del">&#10005;</button>`,
      onAction: (a, r) => a === "zip" ? (location.href = "/api/record_zip?dir=" + encodeURIComponent(r.name)) : confirm("Delete recording " + r.name + "?") && post("/api/record_delete", {name: r.name})});
    const fileTable = (id, el2, title, kind, del) => new Table($(el2), {id, title, key: r => r.name, sig: () => 1, maxh: "40vh", collapsed: kind !== "pcap",
      cols: [{k: "name", l: "File"}, {k: "mb", l: "Size", num: 1, f: v => fmb(v)}, {k: "age", l: "Age", num: 1, f: v => fage(v)}],
      actions: () => (kind === "log" ? `<button class="sm" data-a="view">view</button>` : "") + `<button class="sm" data-a="get">&#8681;</button>` + (del ? `<button class="sm danger" data-a="del">${kind === "log" ? "empty" : "&#10005;"}</button>` : ""),
      onAction: (a, r) => {
        if (a === "get") location.href = kind === "pcap" ? "/api/pcap?name=" + encodeURIComponent(r.name) : "/api/v2/file?kind=" + kind + "&name=" + encodeURIComponent(r.name);
        else if (a === "del") { if (confirm((kind === "log" ? "Empty " : "Delete ") + r.name + "?")) kind === "pcap" ? post("/api/pcap_delete", {name: r.name}) : v2("file_delete", {kind, name: r.name}); }
        else if (a === "view") getJ("/api/v2/part/log?n=1500&job=" + encodeURIComponent(r.name.replace(/\.log$/, ""))).then(x => modal(r.name, `<pre class="term" style="max-height:72vh">${esc((x.lines || []).join("\n"))}</pre>`));
      },
      onClear: kind === "pcap" ? () => confirm("Delete EVERY pcap?") && post("/api/pcap_clear", {}) : undefined});
    this.pcap = fileTable("files-pcap", "#f-pcap", "pcap files (open in Wireshark)", "pcap", true);
    this.iq = fileTable("files-iq", "#f-iq", "Raw IQ (SigMF)", "iq", true);
    this.logsT = fileTable("files-logs", "#f-logs", "Tool logs (terminal output)", "log", true);
    this.csv = fileTable("files-csv", "#f-csv", "Result CSVs", "csv", false);
  },
  live(d) {
    const r = d.rec || {};
    $("#r-dot").className = "dot " + (r.on ? "bad" : "");
    $("#r-btn").textContent = r.on ? "Stop and save" : "Start recording";
    $("#r-btn").className = r.on ? "danger" : "primary";
    $("#r-st").textContent = r.on ? `recording "${r.label}" - ${r.rows} snapshots` : "";
  },
  update(j) { this.rec.set(j.records || []); this.pcap.set(j.pcaps || []); this.iq.set(j.iq || []); this.logsT.set(j.logs || []); this.csv.set(j.csv || []); },
};

// ---- Settings
P.targets = {
  parts: ["targets"], every: 2500,
  mount(el) {
    el.innerHTML = `<div class="grid g2 section">
      <div class="card"><h3>Add targets</h3><div id="tg-form">${cellForm("target")}</div>
        <div class="hint">A target matches every cell that fits all the fields you fill in (blank = any). Auto-decode puts matched cells on the decode list; auto-DF points DF at the strongest match when DF is idle.</div>
        <details><summary class="muted" style="cursor:pointer">import a list (JSON, e.g. from Kestral)</summary><textarea id="tg-json" rows="5" style="width:100%;margin-top:6px" placeholder='[{"tech":"LTE","chan":6300,"cid":21,"cell_id":123,"label":"...","auto_df":true}]'></textarea>
        <div class="row"><label class="field"><span>Source name</span><input class="w120" id="tg-src" value="import"></label><button id="tg-import">Import (replaces that source's earlier list)</button></div></details></div>
      <div class="card"><h3><span class="dot" id="tg-adot"></span>Status<span class="spacer"></span><span class="muted" id="tg-autol" style="font-weight:400;margin-right:6px"></span><button class="toggle" id="tg-auto" title="automatic decode / DF on targets"></button></h3>
        <div class="row" style="gap:28px"><div><div class="big" id="tg-heard">&ndash;</div><div class="sub">targets heard now</div></div><div class="kv" id="tg-kv" style="flex:1"></div></div>
        <div id="tg-feeds" style="margin-top:10px"></div>
        <div class="hint">A server (Kestral) can push its list: <code>POST /api/v2/targets {"action":"replace","source":"kestral","targets":[...]}</code> - it replaces only that source's targets; your own stay.</div></div></div>
      <div id="tg-list"></div><div id="tg-cells"></div><div id="tg-log"></div>`;
    const form = $("#tg-form");
    bindCellForm(form, "target");
    $("#tg-import").onclick = () => { let l; try { l = JSON.parse($("#tg-json").value); } catch (e) { return toast("that is not valid JSON", true); } v2("targets", {action: "replace", source: $("#tg-src").value || "import", targets: Array.isArray(l) ? l : (l.targets || [])}); };
    this.list = new Table($("#tg-list"), {id: "tg-list", title: "Target list", maxh: "55vh", key: r => r.id, sig: r => [r.heard, r.cells, r.best_level, r.decode, r.df, r.n_alerts, r.auto_decode, r.auto_df, r.label].join("|"), empty: "no targets yet - add one above, or press the flag on a cell in Cells",
      cols: [
        {k: "heard", l: "Heard", f: (v, r) => v ? `<span class="st bad">heard ${r.n_cells > 1 ? "x" + r.n_cells : ""}</span>` : `<span class="faint">not heard</span>`, v: r => r.heard ? 1 : 0},
        {k: "label", l: "Label"}, {k: "tech", l: "Kind", f: v => v ? techTag(v) : "any", v: r => TECH[r.tech] || "any"},
        {k: "chan", l: "Channel", num: 1}, {k: "cid", l: "PCI / BSIC / PSC", num: 1}, {k: "cell_id", l: "Cell ID", num: 1}, {k: "tac", l: "TAC / LAC", num: 1}, {k: "operator", l: "Operator"},
        {k: "cells", l: "Matched cells", title: "the cells heard now that fit this target"},
        {k: "best_level", l: "Best dBm", num: 1}, {k: "by", l: "Heard by", hide: 1},
        {k: "last_heard", l: "Last heard", f: (v, r) => v ? `${hms(v)} <span class="faint">${fage(r.ago_s)} ago</span>` : "", v: r => r.last_heard},
        {k: "decode", l: "Decode", f: v => v ? stTag(v) : ""},
        {k: "df", l: "DF", f: v => v ? `<span class="st ok">DF on it</span>` : "", v: r => r.df ? 1 : 0},
        {k: "n_alerts", l: "Alerts", num: 1, f: (v, r) => v ? `<span class="badge bad" title="${esc(r.last_alert)}">${v}</span>` : ""},
        {k: "mismatch", l: "Not as expected", f: v => v ? `<span class="st bad">${esc(v)}</span>` : "", hide: 1},
        {k: "auto_decode", l: "Auto decode", f: v => `<input type="checkbox" data-a="adec" ${v ? "checked" : ""}>`},
        {k: "auto_df", l: "Auto DF", f: v => `<input type="checkbox" data-a="adf" ${v ? "checked" : ""}>`},
        {k: "priority", l: "Priority", num: 1, hide: 1}, {k: "source", l: "From"}, {k: "added", l: "Added", f: v => hms(v), hide: 1}, {k: "note", l: "Note", hide: 1},
      ],
      actions: r => `<button class="sm" data-a="dec" title="Decode the cells this target matches now">Decode</button><button class="sm ${r.df ? "on" : ""}" data-a="df" title="DF the strongest matching cell">DF</button>` +
        `<button class="sm ghost" data-a="edit" title="Load into the form to change it">Edit</button><button class="sm danger" data-a="rm">&#10005;</button>`,
      onAction: (a, r, b) => {
        if (a === "rm") return confirm(`Remove target ${r.label || r.id}?`) && v2("targets", {action: "remove", id: r.id});
        if (a === "edit") return editCellForm(form, r);
        if (a === "dec" || a === "df") return v2("target_now", {id: r.id, what: a === "df" ? "df" : "decode"});
        return v2("targets", {action: "set", id: r.id, fields: a === "adec" ? {auto_decode: b.checked} : {auto_df: b.checked}});
      },
      rowCls: r => r.heard ? "target" : "",
      onClear: () => confirm("Remove every target (all sources)?") && v2("targets", {action: "clear"})});
    this.cells = new Table($("#tg-cells"), {id: "tg-cells", title: "Cells matching a target now", maxh: "40vh", cols: CELL_COLS, actions: cellActions, onAction: cellAction, rowCls: cellRowCls, empty: "no target is heard right now", sig: r => r.seen + r.decode});
    this.log = new Table($("#tg-log"), {id: "tg-log", title: "Automatic actions", maxh: "30vh", collapsed: true, key: r => r.t + r.text, sig: () => 1, empty: "nothing done automatically yet",
      cols: [{k: "t", l: "Time"}, {k: "text", l: "What"}]});
  },
  update(j) {
    $("#tg-heard").textContent = `${j.heard || 0} / ${j.total || 0}`;
    $("#tg-auto").classList.toggle("on", !!j.auto_enabled);
    $("#tg-autol").textContent = j.auto_enabled ? "automatic on" : "automatic off";
    $("#tg-auto").onclick = () => v2("settings", {auto: {enabled: !j.auto_enabled}});
    $("#tg-adot").className = "dot " + (j.auto_enabled ? "on" : "");
    const src = Object.entries(j.sources || {}).map(([k, n]) => `${esc(k)} ${n}`).join(", ");
    $("#tg-kv").innerHTML = `<span>Sources</span><span>${src || "-"}</span><span>List changed</span><span>${esc((j.updated || "").replace("T", " ").replace("Z", ""))}</span>`;
    $("#tg-feeds").innerHTML = (j.feeds || []).length ? `<div class="muted">Pushed lists</div>` + j.feeds.map(f => `<div class="row"><b>${esc(f.source)}</b> ${f.n} target(s) <span class="faint">at ${hms(f.t)} (${fage(Date.now() / 1000 - f.t)} ago)</span></div>`).join("") : `<div class="faint">no list pushed by a server yet</div>`;
    this.list.set(j.targets || []);
    this.cells.set(j.rows || []);
    this.log.set(j.auto || []);
  },
};
P.settings = {
  parts: ["settings"], every: 8000,
  mount(el) {
    el.innerHTML = `<div class="grid g2 section">
      <div class="card"><h3>Look</h3><div class="row"><span>Theme</span><div class="seg" id="st-theme"><button data-th="dark">dark</button><button data-th="light">light</button></div>
        <button id="st-reset">Reset every table layout</button><a href="/classic">old page (/classic)</a></div></div>
      <div class="card"><h3>Automatic actions</h3><div class="row"><button class="toggle" id="st-auto"></button><span class="muted">Targets marked auto-decode go on the decode list; auto-DF starts DF on a matched target when DF is idle. The targets themselves are on the <a href="#targets">Targets</a> page.</span></div>
        <div class="row" style="margin-top:8px"><button class="toggle" id="st-dfgain"></button><span class="muted">DF starts at the learned gain for its cell</span></div>
        <div class="row" style="margin-top:8px"><span>Region</span><div class="seg" id="st-region"><button data-uk="1">UK</button><button data-uk="0">anywhere</button></div>
        <span class="muted">Anywhere: the 4G scan uses the channels the modems hear, 5G every band (or the ones heard), 2G both bands, the Quectel searches every band.</span></div></div></div>
      <div class="card section"><h3><span class="dot" id="pi-dot"></span>Modem box (Raspberry Pi)<span class="spacer"></span><button class="toggle" id="pi-on" title="modems on the Pi"></button></h3>
        <div class="row end"><label class="field"><span>Pi address</span><input class="w160" id="pi-host" placeholder="fbs-pi.local or 10.1.0.52"></label>
        <label class="field"><span>Port</span><input class="w70" id="pi-port" placeholder="8010"></label><button id="pi-save">Save + connect</button><span class="muted" id="pi-st"></span></div>
        <div class="hint">On: the modems are run by <code>pi_agent.py</code> on the Pi; this dashboard pulls their cells, DF pick, status and output every 2 s and sends role / start / stop to the Pi. Off: the modems are plugged into this computer. Set up the Pi once with <code>sudo sh setup_pi.sh</code>.</div></div>
      <div id="st-blades"></div>
      <div id="st-gain"></div>`;
    $$("#st-theme button").forEach(b => { b.classList.toggle("on", b.dataset.th === store.get("theme", "dark")); b.onclick = () => { store.set("theme", b.dataset.th); document.documentElement.dataset.theme = b.dataset.th; $$("#st-theme button").forEach(x => x.classList.toggle("on", x === b)); }; });
    $("#st-reset").onclick = () => { Object.keys(localStorage).filter(k => k.startsWith("fbs:tbl:")).forEach(k => localStorage.removeItem(k)); toast("table layouts reset"); go(); };
    this.blades = new Table($("#st-blades"), {id: "set-blades", title: "BladeRFs - give each one a job", key: r => r.serial, sig: () => 1, empty: "no BladeRF plugged in",
      cols: [{k: "serial", l: "Serial"}, {k: "usb", l: "USB"}, {k: "speed_mbps", l: "USB speed", num: 1, f: v => isNum(v) ? (v >= 5000 ? `<span class="st ok">${v} (USB 3)</span>` : `<span class="st bad">${v} - plug into USB 3</span>`) : ""}, {k: "product", l: "Product"},
        {k: "role", l: "Job", f: (v, r) => `<select data-serial="${esc(r.serial)}">${[["", "not set"], ["decode", "decode + scans"], ["df", "DF"], ["spare", "spare"]].map(o => `<option value="${o[0]}" ${o[0] === v ? "selected" : ""}>${o[1]}</option>`).join("")}</select>`}],
      extra: `<span class="hint">With one blade everything shares it (one tool at a time). With three: one "decode + scans", one or two "DF".</span>`});
    $("#st-blades").addEventListener("change", e => { const s = e.target.dataset.serial; if (s !== undefined) v2("settings", {blades: {[s]: e.target.value}}); });
    this.gain = new Table($("#st-gain"), {id: "set-gain", title: "Learned gain (modem power -> blade gain, per band)", key: r => r.band, sig: () => 1, empty: "nothing learned yet - it learns while the decode service runs next to the modems",
      cols: [{k: "band", l: "Band"}, {k: "offset", l: "Offset dB", num: 1, title: "blade level - gain - modem power"}, {k: "n", l: "Pairs", num: 1}, {k: "spread", l: "Spread dB", num: 1}, {k: "last", l: "Last"}],
      onClear: () => confirm("Forget every learned gain?") && v2("gain_clear", {})});
  },
  update(j) {
    const s = j.settings || {};
    $("#st-auto").classList.toggle("on", !!(s.auto || {}).enabled);
    $("#st-auto").onclick = () => v2("settings", {auto: {enabled: !(s.auto || {}).enabled}});
    $("#st-dfgain").classList.toggle("on", !!(s.df || {}).use_learned_gain);
    $("#st-dfgain").onclick = () => v2("settings", {df: {use_learned_gain: !(s.df || {}).use_learned_gain}});
    const pi = j.pi || {};
    $("#pi-on").classList.toggle("on", !!pi.enabled);
    $("#pi-on").onclick = () => v2("pi", {enabled: !pi.enabled, host: $("#pi-host").value || pi.host, port: $("#pi-port").value || pi.port});
    $("#pi-save").onclick = () => v2("pi", {enabled: true, host: $("#pi-host").value, port: $("#pi-port").value || 8010});
    if (document.activeElement !== $("#pi-host")) $("#pi-host").value = pi.host || "";
    if (document.activeElement !== $("#pi-port")) $("#pi-port").value = pi.port || "";
    $("#pi-dot").className = "dot " + (!pi.enabled ? "" : pi.ok ? "on" : "bad");
    $("#pi-st").innerHTML = !pi.enabled ? "off - modems on this computer" : pi.ok ? `<span class="st ok">linked to ${esc(pi.pi_host)}</span> clock difference ${fx(pi.offset_s, 2)} s` : `<span class="st bad">not reachable</span> ${esc(pi.err || "")}`;
    const uk = (s.region || {}).uk !== false;
    $$("#st-region button").forEach(b => { b.classList.toggle("on", (b.dataset.uk === "1") === uk); b.onclick = () => v2("settings", {region: {uk: b.dataset.uk === "1"}}); });
    if (!document.activeElement || !document.activeElement.dataset || document.activeElement.dataset.serial === undefined) this.blades.set(j.blades || []);
    const g = j.gain || {};
    this.gain.set(Object.entries(g.bands || {}).map(([band, v]) => Object.assign({band}, v)), `${g.cells || 0} cells and ${g.carriers || 0} channels remember their last good gain`);
  },
};

// ------------------------------------------------------------------------------------------------ start
buildNav();
window.addEventListener("hashchange", go);
document.addEventListener("visibilitychange", () => { if (!document.hidden) kick(); });
go();
pollLive();
LIVE_TIMER = setInterval(pollLive, 1500);

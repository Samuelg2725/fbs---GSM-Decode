/* The Table component (sort, group, filter, hide columns, CSV), generic tables, live output, line chart. */
"use strict";

// ------------------------------------------------------------------------------------------------ Table
const TABLES = new Set();                     // every table made, so "Clear page" / "Clear all" can reach them
const clearAllAt = () => store.get("clear-all-at", 0);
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
      <button class="ghost clr" title="${o.onClear ? "Clear this table" : "Clear this table - only cells heard again (or new ones) come back"}">&#10007; clear</button></span></div>
      ${o.extra ? `<div class="tbl-extra">${o.extra}</div>` : ""}
      <div class="tbl-body"><table><thead></thead><tbody></tbody></table></div>`;
    parent.appendChild(el);
    $(".grp", el).value = this.s.group;
    $(".ttl", el).onclick = () => { this.s.collapsed = !this.s.collapsed; el.classList.toggle("collapsed", this.s.collapsed); this.save(); };
    $(".filter", el).oninput = e => { this.s.filter = e.target.value; this.save(); this.render(); };
    $(".grp", el).onchange = e => { this.s.group = e.target.value; this.s.gclosed = {}; this.save(); this.render(); };
    $(".csv", el).onclick = () => this.csv();
    $(".cols", el).onclick = e => this.colMenu(e.target);
    $(".clr", el).onclick = () => this.clear(false);
    for (const t of TABLES) if (!document.body.contains(t.el)) TABLES.delete(t);   // tables of pages left
    TABLES.add(this);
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
  /* Clear: a table whose rows live on the rig (alerts, logs, targets...) asks the rig to delete them; any other
     table forgets the rows it has now for good - a row only comes back when it changes (a cell heard again).
     bulk = from "Clear page" / "Clear all": tables with o.bulk === false (targets, learned gains, files) are left. */
  clear(bulk) {
    if (bulk && this.o.bulk === false) return;
    if (this.o.onClear) { if (bulk && this.o.bulkClear) this.o.bulkClear(); else if (!bulk) this.o.onClear(); return; }
    for (const r of this.rows) this.s.cleared[this.o.key(r)] = this.sig(r);
    this.trimCleared(); this.save(); this.render();
  }
  trimCleared() { const k = Object.keys(this.s.cleared); if (k.length > 3000) for (const x of k.slice(0, k.length - 3000)) delete this.s.cleared[x]; }
  save() { store.set("tbl:" + this.o.id, this.s); }
  val(c, r) { return c.v ? c.v(r) : r[c.k]; }
  set(rows, note) {
    this.rows = rows || [];
    if ((this.s.clearedAt || 0) < clearAllAt()) { this.s.clearedAt = clearAllAt(); this.clear(true); }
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
    $("tbody", el).innerHTML = out.length ? out.join("") : `<tr><td colspan="${ncol}" class="empty">${esc(nclr && this.rows.length ? "cleared - new rows appear here" : this.o.empty)}</td></tr>`;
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
      if (x === "all") this.s.hidden = []; else { this.s = {sort: [], group: this.o.group || "", hidden: this.o.cols.filter(c => c.hide).map(c => c.k), collapsed: false, filter: "", gclosed: {}, cleared: this.s.cleared, clearedAt: this.s.clearedAt}; $(".filter", this.el).value = ""; $(".grp", this.el).value = this.s.group; this.el.classList.remove("collapsed"); }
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

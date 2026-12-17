/* The app shell: menu, page switching, the live poll and the status pills in the top bar. */
"use strict";

// ------------------------------------------------------------------------------------------------ app shell
const LIVE = {d: null};
const NAV = [
  ["overview", "&#9673;", "Overview"], ["rigcheck", "&#10003;", "Rig check"], ["cells", "&#9638;", "Cells"], ["modems", "&#128225;", "Modems"],
  ["targets", "&#9873;", "Targets"], ["decode", "&#9851;", "Decode"], ["df", "&#10148;", "DF"], ["array", "&#10070;", "Array (3 blades)"], ["tools", "&#9881;", "Tools / scans"],
  ["wifi", "&#8776;", "Wi-Fi"], ["system", "&#9636;", "System"], ["files", "&#128193;", "Files / logs"],
  ["settings", "&#9776;", "Settings"],
];
const P = {};
let CUR = null, TIMER = null, LIVE_TIMER = null;

let SHOW_ARRAY = false;                     // the Array page is hidden until switched on in Settings
function drawNav() {
  $("#nav").innerHTML = NAV.filter(n => n[0] !== "array" || SHOW_ARRAY).map(([k, ico, l]) => `<a href="#${k}" data-p="${k}"><span class="ico">${ico}</span><span class="lbl">${l}</span><span class="badge" id="nb-${k}" style="display:none"></span></a>`).join("");
  $$("#nav a").forEach(a => a.classList.toggle("on", a.dataset.p === CUR));
}
function buildNav() {
  drawNav();
  $("#side-toggle").onclick = () => { document.body.classList.toggle("side-small"); store.set("side-small", document.body.classList.contains("side-small")); };
  $("#menu-btn").onclick = () => document.body.classList.toggle("side-open");
  if (store.get("side-small", false)) document.body.classList.add("side-small");
  document.documentElement.dataset.theme = store.get("theme", "dark");
}
function go() {
  const name = (location.hash || "#overview").slice(1).split("?")[0];
  const page = P[name] && (name !== "array" || SHOW_ARRAY) ? name : "overview";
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
    if (!!d.array_page !== SHOW_ARRAY) {
      SHOW_ARRAY = !!d.array_page; drawNav();
      if (CUR === "array" && !SHOW_ARRAY) location.hash = "#overview";
    }
    $("#conn").className = "dot on";
    $("#clock").textContent = d.time;
    $("#host").textContent = d.host;
    renderPills(d);
    showHits(d);
    if (CUR && P[CUR].live) P[CUR].live(d);
  } catch (e) { $("#conn").className = "dot bad"; $("#conn").title = "lost the rig: " + e.message; }
}
// ---- target heard: a pop-up on every page (stays until dismissed) and a beep
const HIT_SEEN = new Set(store.get("hits-seen", []));
let HIT_FIRST = true;
function showHits(d) {
  for (const h of d.hits || []) {
    if (HIT_SEEN.has(h.id)) continue;
    HIT_SEEN.add(h.id);
    if (HIT_FIRST && isNum(d.now) && d.now - h.t > 180) continue;   // old news when the page opened
    hitPopup(h);
  }
  HIT_FIRST = false;
  store.set("hits-seen", Array.from(HIT_SEEN).slice(-200));
}
function hitPopup(h) {
  const box = $("#hitpops");
  if (!box) return;
  while (box.children.length >= 4) box.lastElementChild.remove();
  const el = document.createElement("div");
  el.className = "hitpop flash";
  el.innerHTML = `<div class="hp-head">&#9873; Target ${h.again ? "heard again" : "found"}<span class="spacer"></span><span class="faint" style="text-transform:none;font-weight:400">${hms(h.t)}</span><button class="sm ghost" data-x title="dismiss">&#10005;</button></div>
    <div class="hp-name">${esc(h.label || "target " + h.target_id)}</div>
    <div class="hp-cell">${techTag(h.tech)} <b>${esc(h.chan)}</b> / ${esc(h.cid)}${h.operator ? " &middot; " + esc(h.operator) : ""}${isNum(h.rsrp) ? ` &middot; <b>${h.rsrp} dBm</b>` : ""}${h.cell_id ? ` &middot; Cell ID ${esc(h.cell_id)}` : ""}
      <div class="faint">heard by ${esc(h.by || "-")}${h.auto_df ? " &middot; auto-DF on" : ""}${h.auto_decode ? " &middot; auto-decode on" : ""}</div></div>
    <div class="row"><button class="primary" data-a="df" title="point the DF at this cell">&#10148; DF it</button><button class="primary" data-a="dec" title="put this cell on the decode service's list">&#9851; Decode it</button><button class="sm ghost" data-a="go">Open target</button><button class="sm ghost" data-a="all">Dismiss all</button></div>`;
  el.onclick = e => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.a === "go") { store.set("tg-sel", h.target_id); if (P.targets) P.targets.sel = h.target_id; if (location.hash === "#targets") kick(); location.hash = "targets"; el.remove(); }
    else if (b.dataset.a === "dec") { v2("decode", {action: "add", tech: h.tech, chan: h.chan, id: h.cid, modem_dbm: h.rsrp, label: h.label || "target"}); b.textContent = "decoding - see Decode"; b.disabled = true; }
    else if (b.dataset.a === "df") { v2("df_cell", {tech: h.tech, chan: h.chan, id: h.cid, operator: h.operator, cell_id: h.cell_id}); b.textContent = "DF on it - see DF"; b.disabled = true; }
    else if (b.dataset.a === "all") box.innerHTML = "";
    else if (b.dataset.x !== undefined) el.remove();
  };
  box.prepend(el);
  beep();
}
function beep() {
  try {
    const A = window.AudioContext || window.webkitAudioContext;
    if (!A) return;
    const ctx = beep.ctx || (beep.ctx = new A());
    [0, 0.22, 0.44].forEach(dt => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = 1050; o.connect(g); g.connect(ctx.destination);
      g.gain.setValueAtTime(0.0001, ctx.currentTime + dt);
      g.gain.exponentialRampToValueAtTime(0.25, ctx.currentTime + dt + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + dt + 0.16);
      o.start(ctx.currentTime + dt); o.stop(ctx.currentTime + dt + 0.18);
    });
  } catch (e) { /* no sound: the pop-up is still there */ }
}
function renderPills(d) {
  const j = d.jobs || {};
  const mods = ["m_calyx1", "m_calyx2", "m_quectel"].filter(k => j[k] && j[k].running).length;
  const c = d.cells || {};
  const s = d.sys || {};
  const pills = [];
  pills.push(`<span class="pill link ${mods ? "ok" : ""}" data-go="modems"><span class="dot ${mods ? "on" : ""}"></span>Modems <b>${mods}/${d.modems_used || 3}</b> &middot; 2G <b>${c.GSM || 0}</b> 3G <b>${c.UMTS || 0}</b> 4G <b>${c.LTE || 0}</b> 5G <b>${c.NR || 0}</b></span>`);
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
  nb("modems", mods ? mods + "/" + (d.modems_used || 3) : "", "ok");
  nb("df", df.running ? "on" : "", "ok");
  const rc = d.rig || {};
  nb("rigcheck", rc.bad || rc.warn || "", rc.bad ? "bad" : "warn");
  nb("targets", d.targets ? `${d.targets_hit}/${d.targets}` : "", d.targets_hit ? "bad" : "");
}

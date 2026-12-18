/* The app shell: menu, page switching, the live poll and the status pills in the top bar. */
"use strict";

// ------------------------------------------------------------------------------------------------ app shell
const LIVE = {d: null};
const NAV = [
  ["targets", "&#9873;", "Targets"], ["cells", "&#9638;", "Cells"], ["df", "&#10148;", "DF"], ["decode", "&#9851;", "Decode"],
  ["wifi", "&#8776;", "Wi-Fi"], ["modems", "&#128225;", "Modems"], ["rig", "&#9636;", "Rig"], ["array", "&#10070;", "Array (3 blades)"], ["settings", "&#9881;", "Settings"],
];
// old addresses -> where that page lives now (page, tab)
const MOVED = {overview: ["targets"], rigcheck: ["rig", "rigcheck"], system: ["rig", "system"],
               tools: ["settings", "tools"], files: ["settings", "files"]};
const P = {};
let CUR = null, TIMER = null, LIVE_TIMER = null;

let SHOW_ARRAY = false;                     // the Array page is hidden until switched on in Settings
function drawNav() {
  $("#nav").innerHTML = NAV.filter(n => n[0] !== "array" || SHOW_ARRAY).map(([k, ico, l]) => `<a href="#${k}" data-p="${k}"><span class="ico">${ico}</span><span class="lbl">${l}</span><span class="badge" id="nb-${k}" style="display:none"></span></a>`).join("");
  $$("#nav a").forEach(a => a.classList.toggle("on", a.dataset.p === CUR));
}
function clearPage() {
  if (!confirm("Clear every table on this page?\n\nTargets, learned gains and files are kept. Cells come back only when they are heard again.")) return;
  for (const t of TABLES) if (document.body.contains(t.el)) t.clear(true);
  toast("page cleared");
}
function clearAll() {
  if (!confirm("Clear every table on every page?\n\nTargets, learned gains and files are kept. Cells come back only when they are heard again.")) return;
  store.set("clear-all-at", Date.now());
  for (const t of TABLES) if (document.body.contains(t.el)) { t.s.clearedAt = clearAllAt(); t.clear(true); }
  v2("decode", {action: "clear_alerts"}, true); v2("decode", {action: "clear_log"}, true);
  toast("every table cleared");
}
function buildNav() {
  drawNav();
  $("#clr-page").onclick = clearPage;
  $("#clr-all").onclick = clearAll;
  $("#side-toggle").onclick = () => { document.body.classList.toggle("side-small"); store.set("side-small", document.body.classList.contains("side-small")); };
  $("#menu-btn").onclick = () => document.body.classList.toggle("side-open");
  if (store.get("side-small", false)) document.body.classList.add("side-small");
  document.documentElement.dataset.theme = store.get("theme", "dark");
}
function go() {
  let [name, sub] = (location.hash || "#targets").slice(1).split("?")[0].split("/");
  if (MOVED[name]) { [name, sub] = MOVED[name]; history.replaceState(null, "", "#" + name + (sub ? "/" + sub : "")); }
  const page = P[name] && (name !== "array" || SHOW_ARRAY) && NAV.some(n => n[0] === name) ? name : "targets";
  if (sub && SUBPAGES[page]) P[page].sub = sub;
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
      if (CUR === "array" && !SHOW_ARRAY) location.hash = "#targets";
    }
    $("#conn").className = "dot on";
    $("#clock").textContent = d.time;
    $("#host").textContent = d.host;
    $("#host").title = d.ver ? "code version " + d.ver : "";
    const ve = $("#ver"); if (ve) ve.textContent = d.ver ? "v " + d.ver.split(" ")[0] : "";
    renderPills(d);
    showHits(d);
    if (CUR && P[CUR].live) P[CUR].live(d);
  } catch (e) { $("#conn").className = "dot bad"; $("#conn").title = "lost the rig: " + e.message; }
}
// ---- target heard: a pop-up on every page (stays until dismissed) and a beep
const HIT_SEEN = new Set(store.get("hits-seen", []));
let HIT_FIRST = true;
const HIT_MAX = 3;          // pop-up cards on screen; more targets at once go into one "N more" card
let HIT_MORE = [];
function showHits(d) {
  let n = 0;
  for (const h of d.hits || []) {
    if (HIT_SEEN.has(h.id)) continue;
    HIT_SEEN.add(h.id);
    if (HIT_FIRST && isNum(d.now) && d.now - h.t > 180) continue;   // old news when the page opened
    const box = $("#hitpops");
    if (box && Array.from(box.querySelectorAll(".hitpop")).some(c => c._hit && c._hit.key === h.key)) continue;
    if (HIT_MORE.some(x => x.key === h.key)) continue;
    hitPopup(h);
    n++;
  }
  if (n) beep();                                                     // one beep per batch, not one per target
  HIT_FIRST = false;
  store.set("hits-seen", Array.from(HIT_SEEN).slice(-200));
}
function hitPopup(h) {
  const box = $("#hitpops");
  if (!box) return;
  const cards = Array.from(box.querySelectorAll(".hitpop:not(.hp-more)"));
  if (cards.length >= HIT_MAX) {                                      // the oldest card folds into the "more" card
    const old = cards[cards.length - 1];
    HIT_MORE.unshift(old._hit);
    old.remove();
    moreCard(box);
  }
  const el = document.createElement("div");
  el.className = "hitpop flash";
  el._hit = h;
  el.innerHTML = `<div class="hp-head">&#9873; Target ${h.again ? "heard again" : "found"}<span class="spacer"></span><span class="faint" style="text-transform:none;font-weight:400">${hms(h.t)}</span><button class="sm ghost" data-x title="dismiss">&#10005;</button></div>
    <div class="hp-name">${esc(h.label || "target " + h.target_id)}</div>
    <div class="hp-cell">${techTag(h.tech)} <b>${esc(h.chan)}</b> / ${esc(h.cid)}${h.operator ? " &middot; " + esc(h.operator) : ""}${isNum(h.rsrp) ? ` &middot; <b>${h.rsrp} dBm</b>` : ""}${h.cell_id ? ` &middot; Cell ID ${esc(h.cell_id)}` : ""}
      <div class="faint">heard by ${esc(h.by || "-")}</div>${hitNote(h)}</div>
    <div class="row"><button class="primary" data-a="df" title="point the DF at this cell">&#10148; DF it</button><button class="primary" data-a="dec" title="put this cell on the decode service's list">&#9851; Decode it</button><button class="sm ghost" data-a="go">Open target</button><button class="sm ghost" data-a="all">Dismiss all</button></div>`;
  el.onclick = e => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.a === "go") { store.set("tg-sel", h.target_id); if (P.targets) P.targets.sel = h.target_id; if (location.hash === "#targets") kick(); location.hash = "targets"; el.remove(); }
    else if (b.dataset.a === "dec") { if (!bladeFor("decode")) return; v2("decode", {action: "add", tech: h.tech, chan: h.chan, id: h.cid, modem_dbm: h.rsrp, label: h.label || "target"}); b.textContent = "decoding - see Decode"; b.disabled = true; }
    else if (b.dataset.a === "df") { if (!bladeFor("df")) return; v2("df_cell", {tech: h.tech, chan: h.chan, id: h.cid, operator: h.operator, cell_id: h.cell_id}); b.textContent = "DF on it - see DF"; b.disabled = true; }
    else if (b.dataset.a === "all") { box.innerHTML = ""; HIT_MORE = []; }
    else if (b.dataset.x !== undefined) el.remove();
  };
  box.prepend(el);
}
function moreCard(box) {
  let m = box.querySelector(".hp-more");
  if (!HIT_MORE.length) { if (m) m.remove(); return; }
  if (!m) {
    m = document.createElement("div");
    m.className = "hitpop hp-more";
    m.onclick = e => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.a === "go") { location.hash = "targets"; }
      HIT_MORE = []; m.remove();
    };
    box.appendChild(m);
  }
  const names = HIT_MORE.slice(0, 6).map(h => esc(h.label || h.chan + "/" + h.cid)).join(", ") + (HIT_MORE.length > 6 ? " ..." : "");
  m.innerHTML = `<div class="hp-head">&#9873; ${HIT_MORE.length} more target${HIT_MORE.length > 1 ? "s" : ""} found</div>
    <div class="hp-cell faint">${names}</div>
    <div class="row"><button class="primary" data-a="go">Open Targets</button><button class="sm ghost" data-a="x">Dismiss these</button></div>`;
}
function hitNote(h) {
  const d = LIVE.d || {}, df = d.df || {};
  if (h.auto_decode) return `<div class="hp-auto">&#9851; auto decode: put on the decode list (more targets are added as they are found)</div>`;
  if (h.auto_df && df.running && df.key && df.key !== h.key) return `<div class="hp-auto warn">&#10148; auto DF: the blade is already DF'ing <b>${esc(df.key)}</b> (it does one at a time) - press <b>DF it</b> to switch to this one</div>`;
  if (h.auto_df) return `<div class="hp-auto">&#10148; auto DF: DF'ing this one${(d.blade || []).includes("decode") ? " once decoding is stopped" : ""}</div>`;
  return `<div class="hp-auto faint">DF it or Decode it?</div>`;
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
// ---- the one blade: what is using it, and asking before swapping (it never decodes and DFs at once)
const BLADE_JOB = {df: "DF'ing", decode: "decoding", wifi: "Wi-Fi scan", wifi_watch: "Wi-Fi DF", array: "array", array_check: "array check"};
function bladeName(n) { return BLADE_JOB[n] || n.replace(/_/g, " "); }
function bladeFor(kind) {
  const users = ((LIVE.d || {}).blade || []).filter(n => n !== kind);
  if (!users.length || (LIVE.d || {}).blades > 1) return true;
  const what = users.map(bladeName).join(" + ");
  if (!confirm(`The blade is ${what} now - it can only do one thing at a time.\n\nStop ${what} and ${kind === "df" ? "DF" : "decode"} this instead?`)) return false;
  for (const n of users) post("/api/control", {action: "stop", job: n}, true);
  return true;
}
function coreBars(per) {
  return `<span class="tcores" title="every CPU thread, busiest is the tall one">${(per || []).map(v => `<i style="height:${Math.max(2, Math.min(100, v || 0))}%" class="${v >= 90 ? "hot" : v >= 60 ? "warm" : ""}"></i>`).join("")}</span>`;
}
function renderPills(d) {
  const j = d.jobs || {};
  const mods = ["m_calyx1", "m_calyx2", "m_quectel"].filter(k => j[k] && j[k].running).length;
  const c = d.cells || {};
  const s = d.sys || {};
  const pills = [];
  if (d.targets) pills.push(`<span class="pill link ${d.targets_hit ? "bad" : ""}" data-go="targets">&#9873; Targets <b>${d.targets_hit}/${d.targets}</b> heard</span>`);
  pills.push(`<span class="pill link ${mods ? "ok" : ""}" data-go="modems"><span class="dot ${mods ? "on" : ""}"></span>Modems <b>${mods}/${d.modems_used || 3}</b> &middot; 2G <b>${c.GSM || 0}</b> 3G <b>${c.UMTS || 0}</b> 4G <b>${c.LTE || 0}</b> 5G <b>${c.NR || 0}</b></span>`);
  const dc = d.decode || {}, df = d.df || {}, users = d.blade || [];
  const b = df.bearing;
  let blade = `<span class="faint">idle</span>`, go = "targets", cls = "";
  if (users.includes("df")) { blade = `<b>DF</b> ${esc(df.key || df.mode)}${b && isNum(b.bearing) ? ` <b>${fx(b.bearing, 0)}&deg;</b>` : ""}`; go = "df"; cls = "ok"; }
  else if (users.includes("decode")) { blade = `<b>decoding</b> ${dc.rows || 0} cell${dc.rows === 1 ? "" : "s"}${dc.round_s ? ` <span class="faint">${fx(dc.round_s, 1)}s/round</span>` : ""}`; go = "decode"; cls = dc.stale ? "warn" : "ok"; }
  else if (users.length) { blade = `<b>${esc(users.map(bladeName).join(" + "))}</b>`; go = users.some(n => n.startsWith("wifi")) ? "wifi" : "rig/system"; cls = "ok"; }
  pills.push(`<span class="pill link ${cls}" data-go="${go}" title="what the blade is doing - it does one thing at a time"><span class="dot ${users.length ? "on" : ""}"></span>Blade ${blade}${dc.alerts ? ` <span class="badge bad">${dc.alerts}</span>` : ""}${users.length ? ` <button class="sm ghost" data-bstop title="stop it">&#9632;</button>` : ""}</span>`);
  const mode = d.on_found || "ask";
  pills.push(`<span class="seg onfound" title="when a target is found: ask (pop-up), decode every match, or DF the first one (one at a time)"><span class="faint" style="padding:0 6px">target found:</span>${[["ask", "Ask"], ["decode", "Auto decode"], ["df", "Auto DF"]].map(([k, l]) => `<button class="sm ${mode === k ? "on" : ""}" data-mode="${k}">${l}</button>`).join("")}</span>`);
  const hot = t => t >= 85 ? "bad" : t >= 75 ? "warn" : "";
  pills.push(`<span class="pill link" data-go="rig/system" title="mini PC: overall CPU, every thread, temperature, power">PC <b>${fx(s.cpu, 0)}%</b> ${coreBars(s.per)}${isNum(s.temp) ? ` <span class="${hot(s.temp)}"><b>${fx(s.temp, 0)}&deg;C</b></span>` : ""}${isNum(s.power) ? ` <span class="faint">${fx(s.power, 1)} W</span>` : ""}</span>`);
  const pi = d.pi;
  if (pi) pills.push(`<span class="pill link ${pi.ok ? "" : "bad"}" data-go="modems" title="the Pi that runs the modems">Pi ${pi.ok ? `<b>${isNum(pi.cpu) ? fx(pi.cpu, 0) + "%" : "-"}</b>${isNum(pi.temp) ? ` <span class="${hot(pi.temp)}"><b>${fx(pi.temp, 0)}&deg;C</b></span>` : ""}` : "<b>not answering</b>"}</span>`);
  if (d.rec && d.rec.on) pills.push(`<span class="pill bad link" data-go="settings/files"><span class="dot bad"></span>REC ${esc(d.rec.label)} <b>${d.rec.rows}</b></span>`);
  $("#pills").innerHTML = pills.join("");
  $$("#pills [data-go]").forEach(p => p.onclick = e => { if (e.target.closest("[data-bstop]")) return; location.hash = p.dataset.go; });
  $$("#pills [data-mode]").forEach(b => b.onclick = () => {
    const m = b.dataset.mode;
    if (m === "df" && users.includes("decode") && !confirm("Auto DF needs the blade, which is decoding now. The next target found will be DF'd once decoding is stopped. Switch to Auto DF?")) return;
    v2("settings", {auto: {on_found: m, enabled: true}});
  });
  const bs = $("#pills [data-bstop]");
  if (bs) bs.onclick = () => { if (confirm("Stop " + users.map(bladeName).join(" + ") + "?")) users.forEach(n => post("/api/control", {action: "stop", job: n}, true)); };
  const nb = (k, v, cls) => { const e = $("#nb-" + k); if (!e) return; e.style.display = v ? "" : "none"; e.textContent = v || ""; e.className = "badge " + (cls || ""); };
  nb("decode", dc.alerts, "bad");
  nb("cells", (c.GSM || 0) + (c.UMTS || 0) + (c.LTE || 0) + (c.NR || 0));            // heard in the last 3 min
  nb("modems", mods ? mods + "/" + (d.modems_used || 3) : "", "ok");
  nb("df", df.running ? "on" : "", "ok");
  const rc = d.rig || {};
  nb("rigcheck", rc.bad || rc.warn || "", rc.bad ? "bad" : "warn");
  nb("targets", d.targets ? `${d.targets_hit}/${d.targets}` : "", d.targets_hit ? "bad" : "");
}

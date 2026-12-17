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
  const rc = d.rig || {};
  nb("rigcheck", rc.bad || rc.warn || "", rc.bad ? "bad" : "warn");
  nb("targets", d.targets ? `${d.targets_hit}/${d.targets}` : "", d.targets_hit ? "bad" : "");
}

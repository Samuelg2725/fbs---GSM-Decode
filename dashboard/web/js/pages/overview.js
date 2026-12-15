/* Overview page. */
"use strict";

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

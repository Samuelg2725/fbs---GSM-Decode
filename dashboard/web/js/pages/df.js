/* DF page: direction finding with one blade (two antennas). */
"use strict";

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

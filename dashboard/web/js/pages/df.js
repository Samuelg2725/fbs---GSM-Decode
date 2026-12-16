/* DF page: direction finding with one blade (two antennas). */
"use strict";

// ---- DF
P.df = {
  parts: ["df"], every: 1500,
  mount(el) {
    el.innerHTML = `<div class="grid g2 section">
      <div class="card"><h3><span class="dot" id="f-run"></span>Direction finding<span class="spacer"></span>
        <button class="primary" id="f-start" title="Start DF on the current target (auto = the modem's pick)">Start</button><button id="f-auto" title="Follow the 4G modem's pick">Auto</button><button class="danger" id="f-stop">Stop</button></h3>
        <div class="row" style="align-items:flex-start;gap:18px"><svg class="compass" id="f-compass" viewBox="-100 -100 200 200"></svg><div style="flex:1;min-width:200px"><div class="big" id="f-bear">&ndash;</div><div class="sub" id="f-sub"></div><div class="sub" id="f-true" style="margin-top:4px"></div><div class="kv" id="f-kv" style="margin-top:10px"></div></div></div></div>
      <div class="card"><h3>Calibration and set-up</h3>
        <div class="row end"><label class="field"><span>Antenna spacing (m)</span><input class="w70" id="f-sp"></label><button id="f-spsave">Save</button>
        <label class="field"><span>Average (readings)</span><input class="w50" id="f-avg" value="${esc(store.get("df-avg", 5))}"></label></div>
        <div class="row" style="margin-top:10px"><button id="f-zero" title="The array points straight at the target now: take the current reading as 0 deg">Zero on target</button><button id="f-unzero">Clear zero</button></div>
        <div class="kv" id="f-cal" style="margin-top:10px"></div>
        <div class="hint">Pick the cell to DF on the Cells page (one at a time), with the form below, or a Wi-Fi device on the Wi-Fi page.</div></div></div>
      <div class="grid g2 section">
      <div class="card"><h3><span class="dot" id="g-run"></span>GPS and heading<span class="spacer"></span>
        <button id="g-start" title="Start the GPS reader (it starts by itself when the ZED-F9R is plugged in)">Start</button><button class="danger" id="g-stop">Stop</button></h3>
        <div class="kv" id="g-kv"></div>
        <div class="row end" style="margin-top:10px"><label class="field"><span>Antennas' 0&deg; vs vehicle front</span><input class="w70" id="g-dfo"></label>
        <label class="field"><span>Array 0&deg; vs front</span><input class="w70" id="g-aro"></label>
        <label class="field"><span>Heading by hand</span><input class="w70" id="g-man" placeholder="blank"></label><button id="g-save">Save</button></div>
        <div class="hint">Offsets: which way the antennas' straight-ahead (0&deg;) points, clockwise from the vehicle's front (antennas side by side across the roof, facing forwards = 0). Heading by hand: a compass reading, only used when parked before the GPS has worked out its own heading.</div></div>
      <div class="card"><h3>Where is it?<span class="spacer"></span><select id="g-tgt"></select>
        <input class="w50" id="g-since" placeholder="all" title="only the last N minutes"><button class="primary" id="g-loc">Locate</button></h3>
        <svg class="locmap" id="g-map" viewBox="0 0 400 260"></svg><div class="kv" id="g-res" style="margin-top:8px"></div>
        <div class="hint">Crosses the compass bearings taken from different places. Drive past it, ideally round two sides: one spot only gives a direction. Saved as ~/field/locate.kml (Google Earth / My Maps).</div></div></div>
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
    this.gSet = false;
    $("#g-start").onclick = () => post("/api/control", {action: "start", job: "gps"});
    $("#g-stop").onclick = () => post("/api/control", {action: "stop", job: "gps"});
    $("#g-save").onclick = () => v2("gps", {df_offset: $("#g-dfo").value || 0, array_offset: $("#g-aro").value || 0, manual_heading: $("#g-man").value});
    $("#g-loc").onclick = async () => { const t = $("#g-tgt").value; if (!t) return toast("no DF readings with a position yet", true);
      const r = await v2("gps", {locate: t, since: $("#g-since").value}); if (r && r.locate) this.drawLoc(r.locate); };
  },
  drawLoc(L) {
    const map = $("#g-map");
    if (!L || !L.fixes || !L.fixes.length) { map.innerHTML = `<text class="lbl" x="200" y="130">no readings with a position yet</text>`; $("#g-res").innerHTML = ""; return; }
    const lat0 = L.lat0 || L.fixes[0].lat, lon0 = L.lon0 || L.fixes[0].lon, R = 6371000, cl = Math.cos(lat0 * Math.PI / 180);
    const xy = (la, lo) => [(lo - lon0) * Math.PI / 180 * R * cl, (la - lat0) * Math.PI / 180 * R];
    const pts = L.fixes.map(f => xy(f.lat, f.lon)), est = isNum(L.lat) ? xy(L.lat, L.lon) : null;
    const all = est ? pts.concat([est]) : pts;
    let x0 = Math.min(...all.map(p => p[0])), x1 = Math.max(...all.map(p => p[0])), y0 = Math.min(...all.map(p => p[1])), y1 = Math.max(...all.map(p => p[1]));
    const pad = Math.max(100, (x1 - x0) * 0.15, (y1 - y0) * 0.15, est && L.r95_m ? L.r95_m * 1.2 : 0);
    x0 -= pad; x1 += pad; y0 -= pad; y1 += pad;
    const s = Math.min(380 / (x1 - x0), 240 / (y1 - y0)), cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    const P = p => [200 + (p[0] - cx) * s, 130 - (p[1] - cy) * s];
    const ray = (p, deg, len) => { const a = P(p), r = deg * Math.PI / 180; return `M${a[0].toFixed(1)} ${a[1].toFixed(1)} l${(Math.sin(r) * len).toFixed(1)} ${(-Math.cos(r) * len).toFixed(1)}`; };
    const len = est ? Math.min(600, Math.hypot(...P(est).map((v, i) => v - P(pts[0])[i])) * 1.3) : 120;
    const step = Math.max(1, Math.floor(pts.length / 40));
    let rays = "", backs = "";
    for (let i = 0; i < pts.length; i += step) { const f = L.fixes[i]; rays += ray(pts[i], f.true, len) + " "; if (isNum(f.back)) backs += ray(pts[i], f.back, len) + " "; }
    let svg = `<rect x="0" y="0" width="400" height="260" class="map-bg"/><path d="${backs}" class="ray back"/><path d="${rays}" class="ray"/>`;
    svg += `<polyline class="track" points="${pts.map(p => P(p).map(v => v.toFixed(1)).join(",")).join(" ")}"/>`;
    if (est) { const e = P(est); if (L.r95_m) svg += `<circle class="r95" cx="${e[0]}" cy="${e[1]}" r="${Math.max(3, L.r95_m * s)}"/>`; svg += `<circle class="est" cx="${e[0]}" cy="${e[1]}" r="5"/>`; }
    const sb = [50, 100, 200, 500, 1000, 2000, 5000, 10000].find(m => m * s >= 50) || 10000;
    svg += `<line class="scale" x1="12" y1="248" x2="${12 + sb * s}" y2="248"/><text class="lbl" x="${12 + sb * s / 2}" y="241">${sb >= 1000 ? sb / 1000 + " km" : sb + " m"}</text>`;
    svg += `<text class="lbl" x="388" y="18">N</text><line class="scale" x1="388" y1="38" x2="388" y2="24"/>`;
    map.innerHTML = svg;
    $("#g-res").innerHTML = `<span>Target</span><span>${esc(L.target || "")}</span><span>Readings</span><span>${L.n || 0} from places up to ${L.baseline_m ?? "?"} m apart</span>` +
      (est ? `<span>Best fit</span><span class="mono">${fx(L.lat, 6)}, ${fx(L.lon, 6)} <a href="https://www.google.com/maps?q=${L.lat},${L.lon}" target="_blank" rel="noopener">map</a></span>
        <span>95% area</span><span>${L.r95_m ? "within " + L.r95_m + " m" : "too wide to say"}</span><span>Fit</span><span>${fx(L.rms_deg, 1)}&deg; rms, crossing ${L.crossing_deg}&deg;, ${L.outliers} readings ignored</span>
        <span>From the rig</span><span>${L.from_rig_m} m at ${fx(L.from_rig_deg, 0)}&deg;</span>` : "") +
      `<span>Note</span><span class="${L.note === "ok" ? "" : "muted"}">${esc(L.note || "")}</span>`;
  },
  logs() { return [this.log]; },
  update(j) {
    const d = j.df || {}, t = d.target || {}, b = d.bearing;
    if (!this.spSet) { $("#f-sp").value = j.spacing; this.spSet = true; }
    $("#f-run").className = "dot " + (j.running ? "on" : "");
    const ok = b && isNum(b.bearing);
    $("#f-bear").innerHTML = ok ? fx(b.bearing, 1) + "&deg;" : "&ndash;";
    $("#f-sub").innerHTML = ok ? `confidence ${fx(b.conf, 2)}${b.clone ? ` &middot; <span class="err">CLONE FLAG</span>` : ""} &middot; ${esc((b.utc || "").slice(11, 19))}` : (j.running ? "waiting for a reading..." : "DF is stopped");
    const G = j.gps || {}, gb = G.brief || {}, gs = G.state || {}, gset = G.settings || {};
    let tr = "";
    if (ok && gb.fresh && isNum(gb.heading)) {
      const t1 = ((gb.heading + Number(gset.df_offset || 0) + b.bearing) % 360 + 360) % 360, t2 = ((gb.heading + Number(gset.df_offset || 0) + 180 - b.bearing) % 360 + 360) % 360;
      tr = `Compass: <b>${fx(t1, 0)}&deg;</b> <span class="muted">(or ${fx(t2, 0)}&deg; if it is behind)</span>`;
    } else if (ok) tr = `<span class="muted">Compass bearing: ${gb.running ? esc(gb.heading_src || "waiting for the GPS") : "start the GPS for compass bearings"}</span>`;
    $("#f-true").innerHTML = tr;
    $("#g-run").className = "dot " + (gb.running ? (gb.fresh && gb.fix_ok ? "on" : "warn") : "");
    if (!this.gSet && G.settings) { $("#g-dfo").value = gset.df_offset ?? 0; $("#g-aro").value = gset.array_offset ?? 0; $("#g-man").value = gset.manual_heading ?? ""; this.gSet = true; }
    const acc = isNum(gs.heading_acc) ? ` &plusmn;${fx(gs.heading_acc, 0)}&deg;` : "";
    $("#g-kv").innerHTML = `<span>Board</span><span>${gb.running ? (gs.connected ? `${gs.sim ? "simulated" : "ZED-F9R"} <span class="mono">${esc(gs.port || "")}</span>` : `<span class="err">${esc(gs.err || "not found")}</span>`) : (G.present ? "plugged in, reader stopped" : "not plugged in")}</span>` +
      (gb.running && gs.connected ? `<span>Fix</span><span>${esc(gs.fix_name || "-")}${isNum(gs.sats) ? ", " + gs.sats + " satellites" : ""}${isNum(gs.h_acc_m) ? ", &plusmn;" + fx(gs.h_acc_m, 1) + " m" : ""}</span>
        <span>Position</span><span class="mono">${isNum(gs.lat) ? fx(gs.lat, 6) + ", " + fx(gs.lon, 6) : "-"}</span>
        <span>Speed</span><span>${isNum(gs.speed_mps) ? fx(gs.speed_mps * 3.6, 0) + " km/h" : "-"}</span>
        <span>Heading</span><span>${isNum(gs.heading) ? `<b>${fx(gs.heading, 0)}&deg;</b>${acc} (${esc(gs.heading_src)})` : `<span class="muted">${esc(gs.heading_src || "-")}</span>`}</span>
        <span>Sensor fusion</span><span>${esc(gs.fusion_name || "-")}</span>
        <span>Tagged</span><span>${gs.fixes_logged || 0} DF readings this run</span>` : "");
    const sel = $("#g-tgt"), tg = (G.targets || []).filter(t => t.with_heading > 0), want = tg.map(t => t.target).join("|");
    if (sel.dataset.k !== want) { const cur = sel.value; sel.innerHTML = tg.length ? tg.map(t => `<option value="${esc(t.target)}">${esc(t.target)} (${t.with_heading})</option>`).join("") : `<option value="">no readings yet</option>`; if (cur) sel.value = cur; sel.dataset.k = want; }
    if (G.locate && this.locT !== G.locate.utc + G.locate.target) { this.locT = G.locate.utc + G.locate.target; this.drawLoc(G.locate); }
    else if (!G.locate && !this.locT) { this.locT = "none"; this.drawLoc(null); }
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

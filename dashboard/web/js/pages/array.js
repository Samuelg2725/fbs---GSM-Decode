/* Array page: the 4-antenna, 3-blade array (checks, calibration, bearings). */
"use strict";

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

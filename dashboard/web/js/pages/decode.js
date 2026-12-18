/* Decode page: the decode service's watch list, status and visit history. */
"use strict";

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
          <span class="muted" title="The decode service always uses RX1 + RX2, like the LTE scan">both antennas</span>
          <label class="chk" title="Power test: every 4G visit records at the levelled gain, then -12, -6, +6, +12 dB from it, and saves an SDR / modem pair each time - so the power match is learned over many gains. Leave the blade on a few cells the modems hear for 10+ minutes, then run tools/power_match.py. Turn it off after."><input type="checkbox" id="d-ptest"> power test (gain sweep)</label>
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
    $("#d-save").onclick = () => v2("decode", {action: "settings", full_every_s: $("#d-full").value, lost_after: $("#d-lost").value, gsm_full_secs: $("#d-gsms").value, gain: $("#d-gain").value, power_test: $("#d-ptest").checked});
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
      onAction: (a, r) => a === "rm" ? v2("decode", {action: "remove", keys: [r.key]}) : bladeFor("df") && v2("df_cell", {tech: r.tech, chan: r.chan, id: r.id}),
      rowCls: r => r.status === "lost" ? "bad" : r.watched ? "watch" : ""});
    this.units = new Table($("#d-units"), {id: "dec-units", title: "Channels the blade hops", collapsed: false, maxh: "30vh", key: r => r.key, sig: r => r.visits,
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
      onClear: () => v2("decode", {action: "clear_alerts"}), bulkClear: () => v2("decode", {action: "clear_alerts"}, true),
      cols: [{k: "t", l: "Time", f: v => hms(v)}, {k: "key", l: "Cell"}, {k: "kind", l: "Kind", f: v => stTag(v)}, {k: "text", l: "What happened", wrap: 1}],
      rowCls: r => r.kind === "changed" || r.kind === "clone" ? "bad" : ""});
    this.log = new LogView($("#d-log"), "decode", "Decode service output");
    this.visits = new Table($("#d-visits"), {id: "dec-visits", title: "Every visit (cycle log)", maxh: "45vh", collapsed: false, key: r => r.utc + r.unit + r.visit + r.kind,
      onClear: () => v2("decode", {action: "clear_log"}), bulkClear: () => v2("decode", {action: "clear_log"}, true),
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
      $("#d-full").value = st.full_every_s; $("#d-lost").value = st.lost_after; $("#d-gsms").value = st.gsm_full_secs; $("#d-gain").value = st.gain; $("#d-ptest").checked = !!st.power_test;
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

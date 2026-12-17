/* Targets and Settings pages. */
"use strict";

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
        <div class="row" style="margin-top:10px"><button class="toggle" id="tg-follow" title="modems scan what the targets need"></button><b>Modems follow the targets</b></div>
        <div class="kv" id="tg-plan" style="margin-top:4px"></div>
        <div id="tg-feeds" style="margin-top:10px"></div>
        <div class="hint">A server (Kestral) can push its list: <code>POST /api/v2/targets {"action":"replace","source":"kestral","targets":[...]}</code> - it replaces only that source's targets; your own stay.</div></div></div>
      <div id="tg-list"></div><div id="tg-cells"></div><div id="tg-log"></div>`;
    const form = $("#tg-form");
    bindCellForm(form, "target");
    $("#tg-import").onclick = () => { let l; try { l = JSON.parse($("#tg-json").value); } catch (e) { return toast("that is not valid JSON", true); } v2("targets", {action: "replace", source: $("#tg-src").value || "import", targets: Array.isArray(l) ? l : (l.targets || [])}); };
    this.list = new Table($("#tg-list"), {id: "tg-list", title: "Target list", maxh: "55vh", key: r => r.id, sig: r => [r.heard, r.cells, r.best_level, r.sdr_dbm, r.search, r.decode, r.df, r.n_alerts, r.auto_decode, r.auto_df, r.label].join("|"), empty: "no targets yet - add one above, or press the flag on a cell in Cells",
      cols: [
        {k: "heard", l: "Heard", f: (v, r) => v ? `<span class="st bad">heard ${r.n_cells > 1 ? "x" + r.n_cells : ""}</span>` : `<span class="faint">not heard</span>`, v: r => r.heard ? 1 : 0},
        {k: "label", l: "Label"}, {k: "tech", l: "Kind", f: v => v ? techTag(v) : "any", v: r => TECH[r.tech] || "any"},
        {k: "chan", l: "Channel", num: 1}, {k: "cid", l: "PCI / BSIC / PSC", num: 1}, {k: "cell_id", l: "Cell ID", num: 1}, {k: "tac", l: "TAC / LAC", num: 1}, {k: "operator", l: "Operator"},
        {k: "search", l: "Searched by", title: "which modem scans look for this target (when the modems follow the targets)"},
        {k: "cells", l: "Matched cells", title: "the cells heard now that fit this target - click to see them in Cells", f: v => v ? `<a href="#cells">${esc(v)}</a>` : ""},
        {k: "best_level", l: "Modem dBm", num: 1, title: "the strongest matching cell's power from the modem"},
        {k: "sdr_dbm", l: "SDR dBm", num: 1, title: "the blade's level on the modem's scale (level - gain - the band's learned offset): compare with Modem dBm. Empty until the decode service has a few readings in this band", f: (v, r) => isNum(v) ? `${v}${isNum(r.sdr_vs_modem) ? ` <span class="faint">(${r.sdr_vs_modem > 0 ? "+" : ""}${r.sdr_vs_modem})</span>` : ""}` : ""},
        {k: "by", l: "Heard by", hide: 1},
        {k: "last_heard", l: "Last heard", f: (v, r) => v ? `${hms(v)} <span class="faint">${fage(r.ago_s)} ago</span>` : "", v: r => r.last_heard},
        {k: "decode", l: "Decode", f: v => v ? `<a href="#decode">${stTag(v)}</a>` : ""},
        {k: "df", l: "DF", f: v => v ? `<a href="#df"><span class="st ok">DF on it</span></a>` : "", v: r => r.df ? 1 : 0},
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
    const pl = j.plan || {};
    $("#tg-follow").classList.toggle("on", !!pl.follow);
    $("#tg-follow").onclick = () => v2("settings", {auto: {modems_follow: !pl.follow}});
    const usual = `<span class="faint">its usual scan</span>`;
    $("#tg-plan").innerHTML = !pl.follow ? `<span>Modems</span><span class="faint">on their usual scans (switch on to make them scan the targets' networks and bands)</span>` :
      `<span>Calyx</span><span>${pl.calyx ? esc(pl.calyx) : usual}</span><span>Quectel</span><span>${pl.quectel ? esc(pl.quectel) : usual}</span>` +
      (pl.calyx || pl.quectel ? `<span></span><span class="faint">every ${pl.full_every || 6}th pass is the usual scan, so other cells are still found</span>` : "") +
      (pl.err ? `<span>Modem box</span><span class="st bad">${esc(pl.err)}</span>` : pl.pi ? `<span>Modem box</span><span class="faint">${pl.on_pi ? "plan sent" : "sending..."}</span>` : "");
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
        <div class="row" style="margin-top:8px"><button class="toggle" id="st-array"></button><span class="muted">Show the Array (3 blades) page in the menu - switch on once all three blades are set up</span></div>
        <div class="row" style="margin-top:8px"><span>Region</span><div class="seg" id="st-region"><button data-uk="1">UK</button><button data-uk="0">anywhere</button></div>
        <span class="muted">Anywhere: the 4G scan uses the channels the modems hear, 5G every band (or the ones heard), 2G both bands, the Quectel searches every band.</span></div></div></div>
      <div class="card section"><h3><span class="dot" id="pi-dot"></span>Modem box (Raspberry Pi)<span class="spacer"></span><button class="toggle" id="pi-on" title="modems on the Pi"></button></h3>
        <div class="row end"><label class="field"><span>Pi address</span><input class="w160" id="pi-host" placeholder="fbs-pi.local or 10.1.0.52"></label>
        <label class="field"><span>Port</span><input class="w70" id="pi-port" placeholder="8010"></label><button id="pi-save">Save + connect</button><span class="muted" id="pi-st"></span></div>
        <div class="hint">On: the modems are run by <code>pi/agent.py</code> on the Pi; this dashboard pulls their cells, DF pick, status and output every 2 s and sends role / start / stop to the Pi. Off: the modems are plugged into this computer. Set up the Pi once with <code>sudo sh setup/pi.sh</code>.</div></div>
      <div id="st-blades"></div>
      <div id="st-limes"></div>
      <div id="st-gain"></div>`;
    $$("#st-theme button").forEach(b => { b.classList.toggle("on", b.dataset.th === store.get("theme", "dark")); b.onclick = () => { store.set("theme", b.dataset.th); document.documentElement.dataset.theme = b.dataset.th; $$("#st-theme button").forEach(x => x.classList.toggle("on", x === b)); }; });
    $("#st-reset").onclick = () => { Object.keys(localStorage).filter(k => k.startsWith("fbs:tbl:")).forEach(k => localStorage.removeItem(k)); toast("table layouts reset"); go(); };
    this.blades = new Table($("#st-blades"), {id: "set-blades", title: "BladeRFs - give each one a job", key: r => r.serial, sig: () => 1, empty: "no BladeRF plugged in",
      cols: [{k: "serial", l: "Serial"}, {k: "usb", l: "USB"}, {k: "speed_mbps", l: "USB speed", num: 1, f: v => isNum(v) ? (v >= 5000 ? `<span class="st ok">${v} (USB 3)</span>` : `<span class="st bad">${v} - plug into USB 3</span>`) : ""}, {k: "product", l: "Product"},
        {k: "role", l: "Job", f: (v, r) => `<select data-serial="${esc(r.serial)}">${[["", "not set"], ["decode", "decode + scans"], ["df", "DF"], ["spare", "spare"]].map(o => `<option value="${o[0]}" ${o[0] === v ? "selected" : ""}>${o[1]}</option>`).join("")}</select>`}],
      extra: `<span class="hint">With one blade everything shares it (one tool at a time). With three: one "decode + scans", one or two "DF".</span>`});
    $("#st-blades").addEventListener("change", e => { const s = e.target.dataset.serial; if (s !== undefined) v2("settings", {blades: {[s]: e.target.value}}); });
    this.limes = new Table($("#st-limes"), {id: "set-limes", title: "LimeSDRs - give one a job to use it", key: r => r.serial, sig: () => 1, empty: "no LimeSDR plugged in",
      cols: [{k: "serial", l: "Serial"}, {k: "product", l: "Model"}, {k: "rx", l: "RX channels", num: 1, f: v => v >= 2 ? `${v} (DF OK)` : `${v} (no DF)`}, {k: "usb", l: "USB"}, {k: "speed_mbps", l: "USB speed", num: 1, f: v => isNum(v) ? (v >= 5000 ? `<span class="st ok">${v} (USB 3)</span>` : `<span class="st bad">${v} - plug into USB 3</span>`) : ""},
        {k: "role", l: "Job", f: (v, r) => `<select data-lime="${esc(r.serial)}">${[["", "not set"], ["decode", "decode + scans"], ["df", "DF"], ["spare", "spare"]].map(o => `<option value="${o[0]}" ${o[0] === v ? "selected" : ""}>${o[1]}</option>`).join("")}</select>`}],
      extra: `<span class="hint">A job given to a Lime moves those tools off the BladeRF (e.g. Lime = decode + scans, blade = DF, both at once). With no BladeRF plugged in, everything uses the Lime. The 3-blade array and the coherence test stay on blades.</span>`});
    $("#st-limes").addEventListener("change", e => { const s = e.target.dataset.lime; if (s !== undefined) v2("settings", {limes: {[s]: e.target.value}}); });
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
    $("#st-array").classList.toggle("on", !!(s.array || {}).show);
    $("#st-array").onclick = () => v2("settings", {array: {show: !(s.array || {}).show}});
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
    if (!document.activeElement || !document.activeElement.dataset || document.activeElement.dataset.serial === undefined) { this.blades.set(j.blades || []); this.limes.set(j.limes || []); }
    const g = j.gain || {};
    this.gain.set(Object.entries(g.bands || {}).map(([band, v]) => Object.assign({band}, v)), `${g.cells || 0} cells and ${g.carriers || 0} channels remember their last good gain`);
  },
};

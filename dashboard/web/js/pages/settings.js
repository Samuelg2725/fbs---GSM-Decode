/* Targets and Settings pages. */
"use strict";

// ---- Settings
P.targets = {
  parts: ["targets"], every: 2000,
  query() { return "?sel=" + encodeURIComponent(this.sel || ""); },
  mount(el) {
    this.sel = store.get("tg-sel", "");
    el.innerHTML = `<div class="row section"><button class="primary" id="ov-split" title="Calyx 1 = 2G + 3G + 4G, Quectel = 5G + 4G">Start the modems</button><button id="ov-mstop">Stop the modems</button><button id="ov-add" title="open the form to add one or more targets">&#43; Add targets</button><span class="spacer"></span><button class="danger" id="ov-all">Stop everything</button></div>
      <div class="section" id="tg-head"></div>
      <div class="grid g3 section" id="tg-focus">
        <div class="card"><h3><span class="dot" id="tf-mdot"></span>Modems - this target<span class="spacer"></span><a href="#modems" class="muted" style="font-weight:400">Modems page</a></h3><div id="tf-mod"></div></div>
        <div class="card"><h3><span class="dot" id="tf-ddot"></span>Decode (SDR) - this target<span class="spacer"></span><a href="#decode" class="muted" style="font-weight:400">Decode page</a></h3><div id="tf-dec"></div></div>
        <div class="card"><h3><span class="dot" id="tf-fdot"></span>DF<span class="spacer"></span><a href="#df" class="muted" style="font-weight:400">DF page</a></h3>
          <div class="row" style="align-items:flex-start;gap:14px"><svg class="compass" id="tf-compass" viewBox="-100 -100 200 200" style="width:150px;height:150px"></svg><div style="flex:1;min-width:150px" id="tf-df"></div></div></div>
      </div>
      <div id="tg-list"></div><div id="tg-cells"></div>
      <details class="card section" id="tg-add"><summary><b>Add targets</b> <span class="muted">- one or several (+ add another), import a list, and the automatic settings</span></summary>
        <div class="grid g2" style="margin-top:10px">
        <div><div id="tg-form">${cellForm("target")}</div>
          <div class="hint">A target matches every cell that fits all the fields you fill in (blank = any). Give the network (2G / 3G / 4G / 5G) and channel so the modems search only there. Auto-decode puts matched cells on the decode list; auto-DF points DF at the strongest match when DF is idle.</div>
          <details><summary class="muted" style="cursor:pointer">import a list (JSON, e.g. from Kestral)</summary><textarea id="tg-json" rows="5" style="width:100%;margin-top:6px" placeholder='[{"tech":"LTE","chan":6300,"cid":21,"cell_id":123,"label":"...","auto_df":true}]'></textarea>
          <div class="row"><label class="field"><span>Source name</span><input class="w120" id="tg-src" value="import"></label><button id="tg-import">Import (replaces that source's earlier list)</button></div></details></div>
        <div><div class="row"><button class="toggle" id="tg-auto" title="automatic decode / DF on targets"></button><span id="tg-autol"></span></div>
          <div class="row" style="margin-top:8px"><button class="toggle" id="tg-follow" title="modems scan what the targets need"></button><b>Modems follow the targets</b></div>
          <div class="kv" id="tg-plan" style="margin-top:4px"></div>
          <div class="row" style="margin-top:6px"><label class="field"><span>Also a full scan</span><select id="tg-fe" title="with targets the modems scan only the targets' bands (quickest); this adds a full scan every N passes to notice other cells">
            <option value="0">never - only the targets' bands</option><option value="3">every 3rd pass</option><option value="6">every 6th pass</option><option value="10">every 10th pass</option></select></label></div>
          <div class="kv" id="tg-kv" style="margin-top:10px"></div><div id="tg-feeds" style="margin-top:10px"></div>
          <div class="hint">A server (Kestral) can push its list: <code>POST /api/v2/targets {"action":"replace","source":"kestral","targets":[...]}</code> - it replaces only that source's targets; your own stay.</div></div></div></details>
      <div id="tg-log"></div>`;
    $("#ov-split").onclick = () => v2("modems", {action: "start", default: true});
    $("#ov-mstop").onclick = () => v2("modems", {action: "stop"});
    $("#ov-add").onclick = () => { const d = $("#tg-add"); d.open = true; d.scrollIntoView({block: "start", behavior: "smooth"}); const c = $('[data-f="chan"]', d); if (c) setTimeout(() => c.focus(), 300); };
    $("#ov-all").onclick = () => { if (confirm("Stop every tool, modem and the decode service?")) post("/api/control", {action: "stop_all"}); };
    const form = $("#tg-form");
    bindCellForm(form, "target");
    this.form = form;
    $("#tg-import").onclick = () => { let l; try { l = JSON.parse($("#tg-json").value); } catch (e) { return toast("that is not valid JSON", true); } v2("targets", {action: "replace", source: $("#tg-src").value || "import", targets: Array.isArray(l) ? l : (l.targets || [])}); };
    let s = `<circle class="ring" r="92"/>`;
    for (let a = 0; a < 360; a += 15) { const r1 = a % 90 ? 86 : 80, x = Math.sin(a * Math.PI / 180), y = -Math.cos(a * Math.PI / 180); s += `<line class="tick" x1="${x * r1}" y1="${y * r1}" x2="${x * 92}" y2="${y * 92}"/>`; }
    for (const [a, l] of [[0, "0"], [90, "+90"], [-90, "-90"], [180, "180"]]) s += `<text class="lbl" x="${Math.sin(a * Math.PI / 180) * 70}" y="${-Math.cos(a * Math.PI / 180) * 70}">${l}</text>`;
    s += `<line class="needle" id="tf-needle" x1="0" y1="0" x2="0" y2="-84" style="opacity:.15"/><circle r="4" fill="var(--accent)"/>`;
    $("#tf-compass").innerHTML = s;
    this.list = new Table($("#tg-list"), {id: "tg-list-p", title: "Targets - click one to see everything about it above", maxh: "40vh", key: r => r.id,
      sig: r => [r.heard, r.cells, r.best_level, r.sdr_dbm, r.power, r.trend, r.search, r.decode, r.df, r.n_alerts, r.auto_decode, r.auto_df, r.label, r.id === this.sel].join("|"),
      empty: "no targets yet - open Add targets below, or press the flag on a cell in Cells",
      cols: [
        {k: "heard", l: "Heard", f: (v, r) => r.scan ? `<span class="st info" title="a band to scan - the cells found fill the Cells page">scan &middot; ${r.n_cells} cell${r.n_cells === 1 ? "" : "s"}</span>` : v ? `<span class="st bad">heard ${r.n_cells > 1 ? "x" + r.n_cells : ""}</span>` : (r.last_heard ? `<span class="faint">earlier</span>` : `<span class="faint">not heard</span>`), v: r => r.heard ? 1 : 0, title: "heard = a modem or the SDR heard it in the last 3 minutes; earlier = heard before that (see Last heard)"},
        {k: "label", l: "Label", f: (v, r) => `${r.id === this.sel ? "&#9656; " : ""}<b>${esc(v || r.id)}</b>`},
        {k: "tech", l: "Kind", f: v => v ? techTag(v) : "any", v: r => TECH[r.tech] || "any"},
        {k: "chan", l: "Channel", num: 1, f: (v, r) => v === null || v === undefined ? (r.band ? `<span class="faint">band ${r.tech === "NR" ? "n" : ""}${r.band}</span>` : "") : esc(v)}, {k: "cid", l: "PCI / BSIC / PSC", num: 1}, {k: "cell_id", l: "Cell ID", num: 1, hide: 1}, {k: "tac", l: "TAC / LAC", num: 1, hide: 1}, {k: "operator", l: "Operator"},
        {k: "search", l: "Searched by", hide: 1},
        {k: "power", l: "Power dBm", num: 1, title: POWER_TIP, f: (v, r) => powerTag(r)},
        {k: "best_level", l: "Modem dBm", num: 1, hide: 1}, {k: "sdr_dbm", l: "SDR dBm", num: 1, hide: 1},
        {k: "last_heard", l: "Last heard", f: (v, r) => v ? `${hms(v)} <span class="faint">${fage(r.ago_s)} ago</span>` : "", v: r => r.last_heard},
        {k: "decode", l: "Decode", f: v => v ? stTag(v) : ""},
        {k: "df", l: "DF", f: v => v ? `<span class="st ok">DF on it</span>` : "", v: r => r.df ? 1 : 0},
        {k: "n_alerts", l: "Alerts", num: 1, f: (v, r) => v ? `<span class="badge bad" title="${esc(r.last_alert)}">${v}</span>` : ""},
        {k: "auto_decode", l: "Auto decode", f: v => `<input type="checkbox" data-a="adec" ${v ? "checked" : ""}>`},
        {k: "auto_df", l: "Auto DF", f: v => `<input type="checkbox" data-a="adf" ${v ? "checked" : ""}>`},
        {k: "priority", l: "Priority", num: 1, hide: 1}, {k: "source", l: "From", hide: 1}, {k: "added", l: "Added", f: v => hms(v), hide: 1}, {k: "note", l: "Note", hide: 1},
      ],
      actions: r => `<button class="sm ghost" data-a="edit" title="Load into the form to change it">Edit</button><button class="sm danger" data-a="rm">&#10005;</button>`,
      onRow: r => this.pick(r.id),
      onAction: (a, r, b) => {
        if (a === "rm") return confirm(`Remove target ${r.label || r.id}?`) && v2("targets", {action: "remove", id: r.id});
        if (a === "edit") { $("#tg-add").open = true; return editCellForm(form, r); }
        return v2("targets", {action: "set", id: r.id, fields: a === "adec" ? {auto_decode: b.checked} : {auto_df: b.checked}});
      },
      rowCls: r => (r.heard ? "target" : "") + (r.id === this.sel ? " sel" : ""),
      bulk: false, onClear: () => confirm("Remove every target (all sources)?") && v2("targets", {action: "clear"})});
    this.cells = new Table($("#tg-cells"), {id: "tg-cells-p", title: "Cells matching any target now", maxh: "40vh", collapsed: true, cols: CELL_COLS, actions: cellActions, onAction: cellAction, rowCls: cellRowCls, empty: "no target is heard right now", sig: r => r.seen + r.decode + r.power + r.trend});
    this.log = new Table($("#tg-log"), {id: "tg-log", title: "Automatic actions", maxh: "30vh", collapsed: true, key: r => r.t + r.text, sig: () => 1, empty: "nothing done automatically yet",
      cols: [{k: "t", l: "Time"}, {k: "text", l: "What"}]});
  },
  pick(id) { this.sel = id; store.set("tg-sel", id); kick(); },
  update(j) {
    const ts = j.targets || [];
    const f = j.focus;
    if (f && f.id !== this.sel) this.sel = f.id;                 // the chosen one was removed: the first one
    if (!ts.length && !this._opened) { $("#tg-add").open = true; this._opened = true; }
    const t = ts.find(x => f && x.id === f.id);
    this.head(t, f, j);
    this.modems(t, f);
    this.decode(t, f);
    this.df(t, f);
    this.settings(j);
    this.list.set(ts);
    this.cells.set(j.rows || []);
    this.log.set(j.auto || []);
  },
  head(t, f, j) {
    $("#tg-focus").style.display = t ? "" : "none";
    if (!t) { $("#tg-head").innerHTML = `<div class="card"><b>No targets yet.</b> <span class="muted">Add one below (give the network and channel so the modems search only there), or press the flag on a cell in Cells.</span></div>`; return; }
    const cell = f.cells.find(c => c.id !== null && c.id !== undefined) || null;
    const best = f.cells.slice().sort((a, b) => (b.rsrp ?? -999) - (a.rsrp ?? -999))[0];
    const fields = [["Channel", t.chan], ["PCI / BSIC / PSC", t.cid], ["Cell ID", t.cell_id], ["TAC / LAC", t.tac], ["Operator", t.operator]].filter(x => x[1] !== null && x[1] !== undefined && x[1] !== "");
    $("#tg-head").innerHTML = `<div class="card focushead ${t.heard ? "heard" : ""}">
      <div class="row" style="align-items:center;gap:14px;margin:0"><span style="font-size:20px">&#9873;</span><div><div style="font-size:18px;font-weight:700">${esc(t.label || t.id)} ${t.tech ? techTag(t.tech) : ""}</div>
        <div class="muted">${fields.map(x => `${x[0]} <b>${esc(x[1])}</b>`).join(" &middot; ") || "any cell"}${ts_count(j)}</div></div>
      <span class="spacer"></span>
      <div style="text-align:right">${t.heard ? `<div class="st bad" style="font-size:14px">HEARD${f.cells.length > 1 ? " - " + f.cells.length + " cells" : ""}</div><div class="muted"><span style="font-size:18px">${powerTag(t, true)}</span> &middot; ${esc(best ? best.source : "")} &middot; ${fage(t.ago_s)} ago</div>` :
        `<div class="faint" style="font-size:14px">not heard yet</div><div class="muted">${t.last_heard ? "last heard " + hms(t.last_heard) : "the modems are looking"}</div>`}</div>
      <div class="row" style="gap:6px;margin:0"><button class="primary" data-f="df" ${cell ? "" : "disabled title='not heard yet (needs a cell with a PCI / BSIC / PSC)'"}>&#10148; ${f.df.on ? "DF on it" : "DF it"}</button>
        <button class="primary" data-f="dec" ${t.tech && t.chan !== null ? "" : (f.cells.length ? "" : "disabled title='not heard yet'")}>&#9851; Decode it</button>
        <label class="chk"><input type="checkbox" data-f="adec" ${t.auto_decode ? "checked" : ""}> auto-decode</label><label class="chk"><input type="checkbox" data-f="adf" ${t.auto_df ? "checked" : ""}> auto-DF</label></div></div></div>`;
    $$("#tg-head [data-f]").forEach(b => {
      const a = b.dataset.f;
      if (a === "df" || a === "dec") b.onclick = () => bladeFor(a === "df" ? "df" : "decode") && v2("target_now", {id: t.id, what: a === "df" ? "df" : "decode"});
      else b.onchange = () => v2("targets", {action: "set", id: t.id, fields: a === "adec" ? {auto_decode: b.checked} : {auto_df: b.checked}});
    });
    function ts_count(j) { return (j.total || 0) > 1 ? ` <span class="faint">&middot; ${j.heard || 0} of ${j.total} targets heard</span>` : ""; }
  },
  modems(t, f) {
    if (!t) return;
    const run = f.modems.filter(m => m.running).length;
    $("#tf-mdot").className = "dot " + (run ? "on" : "warn");
    const pl = f.plan || {};
    let h = `<div class="muted" style="margin-bottom:6px">Looking for it with: <b>${esc(f.search)}</b>${pl.follow ? "" : ` <span class="st warn">modems are not following the targets (switch in Add targets)</span>`}</div>`;
    h += f.modems.map(m => `<div class="tf-mod"><span class="dot ${m.running ? "on" : m.error ? "warn" : ""}"></span><b>${esc(m.label)}</b> <span class="muted">${m.running ? "running" : esc(m.error || "off")}</span>${m.for_this ? ` <span class="st info">${esc(m.for_this)}</span>` : ""}<div class="faint mono tf-last" title="${esc(m.last)}">${esc(m.last)}</div></div>`).join("") || `<div class="faint">no modem set up</div>`;
    if (!run) h += `<div class="row" style="margin-top:6px"><button class="sm primary" id="tf-mstart">Start the modems</button></div>`;
    h += `<div style="margin-top:8px"><b>Heard</b> ${f.cells.length ? "" : `<span class="faint">- nothing matching yet</span>`}</div>` + f.cells.map(c =>
      `<div class="tf-cell">${techTag(c.tech)} <b>${esc(c.chan)}</b> / ${esc(c.id)} ${esc(c.operator || "")} ${powerTag(c, true)} <span class="faint">${esc(c.source)} &middot; ${esc(c.seen || "")}${c.cell_id ? " &middot; Cell ID " + esc(c.cell_id) : ""}${c.tac ? " &middot; TAC " + esc(c.tac) : ""}</span></div>`).join("");
    $("#tf-mod").innerHTML = h;
    if ($("#tf-mstart")) $("#tf-mstart").onclick = () => v2("modems", {action: "start", default: true});
  },
  decode(t, f) {
    if (!t) return;
    const ok = f.decode.some(d => /decoded/i.test(d.status || ""));
    $("#tf-ddot").className = "dot " + (!f.decode_running ? "" : ok ? "on" : "warn");
    let h = "";
    if (!f.decode_running) h += `<div class="row"><span class="st warn">decode service is off</span><button class="sm primary" id="tf-dstart">Start it</button></div>`;
    if (!f.decode.length) h += `<div class="faint">${t.heard || (t.tech && t.chan !== null) ? "not on the decode list - press <b>Decode it</b>" : "waiting for the modems to hear it"}</div>`;
    for (const d of f.decode) {
      const x = d.ident || {};
      const idk = Object.keys(x).filter(k => x[k] !== null && x[k] !== "" && typeof x[k] !== "object");
      h += `<div class="tf-dec"><div>${techTag(d.tech)} <b>${esc(d.key.split(":").slice(1).join(" / "))}</b> ${stTag(d.status)}</div>
        <div class="kv">${idk.map(k => `<span>${esc(k.replace(/_/g, " "))}</span><span><b>${esc(x[k])}</b></span>`).join("")}
        <span>heard</span><span>${d.seen || 0} of ${d.visits || 0} visits${d.last_seen ? " &middot; last " + hms(d.last_seen) : ""}</span>
        ${isNum(d.decode_s) ? `<span>full decode</span><span>${fs(d.decode_s)}</span>` : ""}${isNum(d.check_s) ? `<span>quick check</span><span>${fs(d.check_s)}</span>` : ""}
        ${isNum(d.gain) ? `<span>blade</span><span>gain ${d.gain} dB &middot; ${isNum(d.level) ? fx(d.level, 1) + " dBFS" : ""}</span>` : ""}
        ${d.mismatch ? `<span>not as expected</span><span class="st bad">${esc(d.mismatch)}</span>` : ""}</div></div>`;
    }
    if (f.alerts.length) h += `<div style="margin-top:6px"><b>Alerts</b></div>` + f.alerts.slice().reverse().map(a => `<div class="tf-alert"><span class="st bad">${esc(a.kind)}</span> ${esc(a.text)} <span class="faint">${hms(a.t)}</span></div>`).join("");
    $("#tf-dec").innerHTML = h;
    if ($("#tf-dstart")) $("#tf-dstart").onclick = () => v2("decode", {action: "start"});
  },
  df(t, f) {
    if (!t) return;
    const d = f.df || {};
    $("#tf-fdot").className = "dot " + (d.on && d.running ? "on" : "");
    const nd = $("#tf-needle");
    if (d.on && isNum(d.bearing)) { nd.style.transform = `rotate(${d.bearing}deg)`; nd.style.opacity = d.conf >= 0.5 ? 1 : 0.5; } else nd.style.opacity = .15;
    let h;
    if (!d.on) h = `<div class="faint">DF is ${d.running ? `on another cell (${esc(d.key || "")})` : "off"}.</div><div class="muted" style="margin-top:6px">${d.cells.length ? "Press <b>DF it</b> above." : "It can start once the modems hear this target."}</div>`;
    else {
      const tr = d.true || null;
      h = `<div class="big">${isNum(d.bearing) ? fx(d.bearing, 0) + "&deg;" : "&ndash;"}</div><div class="sub">relative to the antennas${d.running ? "" : " <span class='st warn'>DF stopped</span>"}</div>
        ${tr && isNum(tr.true) ? `<div style="margin-top:4px"><b>${fx(tr.true, 0)}&deg;</b> compass <span class="faint">(or ${fx(tr.back, 0)}&deg; behind)</span></div>` : `<div class="faint" style="margin-top:4px">no compass bearing (needs GPS heading)</div>`}
        <div class="kv" style="margin-top:6px"><span>cell</span><span>${esc(d.key)}</span><span>confidence</span><span>${isNum(d.conf) ? fx(d.conf, 2) : "-"}</span><span>reading</span><span>${esc((d.utc || "").replace("T", " "))}</span>${d.clone ? `<span>clone</span><span class="st bad">two directions</span>` : ""}${d.gain ? `<span>gain</span><span>${esc(d.gain)}</span>` : ""}</div>
        <div class="row" style="margin-top:6px"><button class="sm danger" id="tf-dfstop">Stop DF</button></div>`;
    }
    $("#tf-df").innerHTML = h;
    if ($("#tf-dfstop")) $("#tf-dfstop").onclick = () => post("/api/control", {action: "stop", job: "df"});
  },
  settings(j) {
    $("#tg-auto").classList.toggle("on", !!j.auto_enabled);
    $("#tg-autol").textContent = j.auto_enabled ? "automatic actions on - 'target found' in the top bar sets it for every target; a target's own auto ticks always count" : "automatic decode / DF off (pop-up only)";
    $("#tg-auto").onclick = () => v2("settings", {auto: {enabled: !j.auto_enabled}});
    const pl = j.plan || {};
    $("#tg-follow").classList.toggle("on", !!pl.follow);
    $("#tg-follow").onclick = () => v2("settings", {auto: {modems_follow: !pl.follow}});
    const fe = $("#tg-fe");
    if (document.activeElement !== fe) fe.value = String(pl.full_every || 0);
    fe.onchange = () => v2("settings", {auto: {full_every: parseInt(fe.value, 10) || 0}});
    const usual = `<span class="faint">its usual scan</span>`;
    $("#tg-plan").innerHTML = !pl.follow ? `<span>Modems</span><span class="faint">on their usual scans</span>` :
      `<span>Calyx</span><span>${pl.calyx ? esc(pl.calyx) : usual}</span><span>Quectel</span><span>${pl.quectel ? esc(pl.quectel) : usual}</span>` +
      (pl.err ? `<span>Modem box</span><span class="st bad">${esc(pl.err)}</span>` : pl.pi ? `<span>Modem box</span><span class="faint">${pl.on_pi ? "plan sent" : "sending..."}</span>` : "");
    const src = Object.entries(j.sources || {}).map(([k, n]) => `${esc(k)} ${n}`).join(", ");
    $("#tg-kv").innerHTML = `<span>Sources</span><span>${src || "-"}</span><span>List changed</span><span>${esc((j.updated || "").replace("T", " ").replace("Z", ""))}</span>`;
    $("#tg-feeds").innerHTML = (j.feeds || []).length ? `<div class="muted">Pushed lists</div>` + j.feeds.map(f => `<div class="row"><b>${esc(f.source)}</b> ${f.n} target(s) <span class="faint">at ${hms(f.t)} (${fage(Date.now() / 1000 - f.t)} ago)</span></div>`).join("") : `<div class="faint">no list pushed by a server yet</div>`;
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
      bulk: false, onClear: () => confirm("Forget every learned gain?") && v2("gain_clear", {})});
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

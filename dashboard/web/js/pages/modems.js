/* Modems page: slots, roles, the modem box (Pi). */
"use strict";

// ---- Modems
function paintBands(c) {
  $$("[data-bk]", c).forEach(seg => {
    const on = (c._bands || {})[seg.dataset.bk] || [];
    $$("[data-band]", seg).forEach(b => b.classList.toggle("on", b.dataset.band === "all" ? !on.length : on.includes(+b.dataset.band)));
  });
}

P.modems = {
  parts: ["modems"], every: 3000,
  mount(el) {
    el.innerHTML = `<div class="row section"><button class="primary" id="m-start" title="Calyx 1 = 2G + 3G + 4G, Calyx 2 off, Quectel = 5G + 4G">Start all (Calyx 2G &middot; 3G &middot; 4G, Quectel 5G &middot; 4G)</button><button id="m-stop">Stop all</button><span class="spacer"></span><span class="hint" style="margin:0">Start all sets Calyx 1 = 2G + 3G + 4G (also picks the DF cell for auto mode), Quectel = 5G + 4G, and leaves Calyx 2 off (not in use for now). Click networks on a modem to turn them on / off. With targets set, the modems scan what the targets need (see below).</span></div>
      <div class="card section" id="m-plan"></div>
      <div id="m-pi"></div><div class="grid g3 section" id="m-slots"></div><div class="grid g2"><div id="m-res"></div><div id="m-log"></div></div><div id="m-dev"></div>`;
    $("#m-start").onclick = () => v2("modems", {action: "start", default: true});
    $("#m-stop").onclick = () => v2("modems", {action: "stop"});
    this.cards = {};
    this.logSlot = store.get("modem-log", "m_calyx1");
    this.res = {};
    for (const [k, l] of [["modem", "4G cells (Calyx)"], ["modem2g", "2G cells (Calyx)"], ["modem3g", "3G cells (Calyx)"], ["modem5g", "5G / 4G cells (Quectel)"]]) this.res[k] = genericTable($("#m-res"), "mres-" + k, l, {maxh: "40vh"});
    this.log = new LogView($("#m-log"), this.logSlot, "Modem output");
    this.dev = new Table($("#m-dev"), {id: "m-dev", title: "Modems plugged in (USB)", collapsed: true, key: r => r.usb,
      cols: [{k: "kind", l: "Kind"}, {k: "usb", l: "USB position"}, {k: "product", l: "Product"}, {k: "serial", l: "Serial"}, {k: "ports", l: "Serial ports", v: r => (r.ports || []).join(" ")}, {k: "speed_mbps", l: "USB Mbps", num: 1}]});
  },
  logs() { return [this.log]; },
  card(s, j) {
    let c = this.cards[s.slot];
    if (c && (c._nroles !== (s.roles || []).length || c._nbk !== Object.keys(s.band_choices || {}).length)) { c.remove(); c = null; }
    if (!c) {
      c = this.cards[s.slot] = document.createElement("div");
      c.className = "card slot";
      c.innerHTML = `<div class="head"><span class="dot" data-run></span><b>${esc(s.label)}</b><span class="muted" data-usb></span><span class="spacer"></span><button class="toggle" data-onoff title="On / off"></button></div>
        <div class="row"><span class="muted">Scans</span><div class="seg multi" data-roles>${slotTechs(s.slot).map(t => `<button data-tech="${t}" title="click to turn ${t.toUpperCase()} on / off">${t.toUpperCase()}</button>`).join("")}</div>
        ${s.slot === "quectel" ? `<label class="chk"><input type="checkbox" data-uk> UK bands only</label>` : `<span class="muted">USB</span><select data-bind></select>`}</div>
        <div class="hp-auto" data-follow style="display:none"></div>
        ${Object.entries(s.band_choices || {}).map(([k, list]) => `<div class="row bandrow"><span class="muted" style="min-width:58px">${k === "nr" ? "5G" : k === "gsm" ? "2G" : "4G"} bands</span><div class="seg multi" data-bk="${k}"><button data-band="all" title="every band">all</button>${list.map(b => `<button data-band="${b}" title="light the bands to scan; none lit = all bands">${k === "nr" ? "n" : ""}${b}</button>`).join("")}</div></div>`).join("")}
        ${s.slot !== "quectel" ? `<div class="hint" style="margin:0 0 6px">2G 900 and 1800 are separate scans (none lit = both). 3G is scanned whole.</div>` : ""}
        <div class="kv"><span>Status</span><span data-st></span><span>CPU</span><span data-cpu class="mono"></span><span>Command</span><span data-cmd class="mono muted" style="word-break:break-all"></span></div>
        <div class="last" data-last></div><div class="row"><button class="sm ghost" data-showlog>show output &#8600;</button></div>`;
      c._nroles = (s.roles || []).length;
      c._nbk = Object.keys(s.band_choices || {}).length;
      c._roleKeys = (s.roles || []).map(r => r[0]);
      $("#m-slots").appendChild(c);
      $("[data-onoff]", c).onclick = () => v2("modem", {slot: s.slot, action: c._run ? "stop" : "start"});
      $$("[data-tech]", c).forEach(b => b.onclick = () => {
        const on = new Set(roleTechs(c._role || ""));
        if (on.has(b.dataset.tech)) on.delete(b.dataset.tech); else on.add(b.dataset.tech);
        if (!on.size) return toast("leave at least one network on - use the switch to turn the modem off", true);
        const role = techsRole(s.slot, on);
        if (!c._roleKeys.includes(role)) return toast("that mix is not available on this modem", true);
        c._role = role; paintTechs(c); c._hold = Date.now() + 15000;
        clearTimeout(c._rt); c._rt = setTimeout(() => v2("modem", {slot: s.slot, role: c._role}), 800);
      });
      $$("[data-bk]", c).forEach(seg => seg.onclick = e => {
        const btn = e.target.closest("[data-band]");
        if (!btn) return;
        const k = seg.dataset.bk;
        let on = new Set((c._bands || {})[k] || []);
        if (btn.dataset.band === "all") on = new Set();
        else { const n = +btn.dataset.band; if (on.has(n)) on.delete(n); else on.add(n); }
        c._bands = Object.assign({}, c._bands, {[k]: Array.from(on).sort((a, b) => a - b)});
        paintBands(c); c._hold = Date.now() + 15000;
        clearTimeout(c._bt); c._bt = setTimeout(() => v2("modem", {slot: s.slot, bands: c._bands}), 900);
      });
      if ($("[data-uk]", c)) $("[data-uk]", c).onchange = e => v2("modem", {slot: s.slot, uk: e.target.checked});
      if ($("[data-bind]", c)) $("[data-bind]", c).onchange = e => v2("modem", {slot: s.slot, usb: e.target.value});
      $("[data-showlog]", c).onclick = () => { this.logSlot = "m_" + s.slot; store.set("modem-log", this.logSlot); this.log.setJob(this.logSlot, s.label + " output"); };
    }
    c._run = s.running;
    $("[data-run]", c).className = "dot " + (s.running ? "on" : s.error ? "warn" : "");
    $("[data-onoff]", c).classList.toggle("on", s.running);
    $("[data-usb]", c).textContent = (s.usb ? "USB " + s.usb : "") + (s.where ? " · on " + s.where : "");
    // a click shows at once; the rig's answer is taken once it agrees (or 15 s later, if the save failed)
    const same = c._role === s.role && JSON.stringify(c._bands || {}) === JSON.stringify(s.bands || {});
    if (same || !c._hold || Date.now() > c._hold) {
      c._hold = 0;
      c._role = s.role; paintTechs(c);
      c._bands = s.bands || {}; paintBands(c);
    }
    if ($("[data-uk]", c)) $("[data-uk]", c).checked = !!s.uk;
    const sel = $("[data-bind]", c);
    if (sel && document.activeElement !== sel) {
      const opts = [["", "auto (" + (s.slot === "calyx1" ? "1st" : "2nd") + " Calyx)"]].concat((j.calyx || []).map(d => [d.usb, d.usb + (d.serial ? " · " + d.serial.slice(-6) : "")]));
      sel.innerHTML = opts.map(o => `<option value="${esc(o[0])}" ${o[0] === s.bound ? "selected" : ""}>${esc(o[1])}</option>`).join("");
    }
    $("[data-st]", c).innerHTML = s.running ? `<span class="st ok">running</span> ${fup(s.uptime)}` : s.error ? `<span class="st warn">${esc(s.error)}</span>` : !s.present ? `<span class="st warn">not plugged in</span>` : `<span class="st">off</span>` + (s.exit !== null && s.exit !== undefined ? ` <span class="muted">(exit ${s.exit})</span>` : "");
    $("[data-cpu]", c).textContent = s.running ? `${fx(s.cpu_tree ?? s.cpu, 1)}%` : "";
    $("[data-cmd]", c).textContent = s.cmd || "";
    const pl = j.plan || {};
    let fol = !pl.follow ? "" : s.slot === "quectel" ? (pl.quectel || "") : (pl.calyx || "");
    if (fol && s.slot !== "quectel" && fol.includes("Calyx ")) {               // shared out between two Calyx
      const mine = fol.split(" | ").find(x => x.startsWith("Calyx " + s.slot.slice(-1) + ":"));
      fol = mine ? mine.replace(/^Calyx \d: /, "") : "";
      if (fol === "usual scan") fol = "";
    }
    const fe = $("[data-follow]", c);
    fe.style.display = fol && s.role !== "off" ? "" : "none";
    fe.innerHTML = fol ? `&#9873; Following the targets: <b>${esc(fol)}</b> only. The band buttons below are for when there are no targets.` : "";
    $$(".bandrow", c).forEach(r => r.style.opacity = fol ? ".45" : "");
    $("[data-last]", c).textContent = s.last || "";
    $("[data-last]", c).title = s.last || "";
  },
  update(j) {
    const pi = j.pi;
    $("#m-pi").innerHTML = pi ? `<div class="card section"><div class="row"><span class="dot ${pi.ok ? "on" : "bad"}"></span><b>Modems run on the modem box ${esc(pi.pi_host || pi.host)}</b>
      ${pi.ok ? `<span class="st ok">linked</span> <span class="muted">${pi.addr ? `at ${esc(pi.addr)} &middot; ` : ""}synced ${pi.age_s}s ago &middot; ${pi.rtt_ms} ms${isNum(pi.pi_temp) ? ` &middot; Pi ${fx(pi.pi_temp, 0)}&deg;C` : ""}</span>` : `<span class="st bad">not reachable</span> <span class="muted">${esc(pi.err || "")}${isNum(pi.age_s) ? ` - last heard ${pi.age_s}s ago` : ""}</span>`}
      ${isNum(pi.offset_s) && Math.abs(pi.offset_s) > 2 ? `<span class="st warn">clocks differ by ${fx(pi.offset_s, 1)} s - set up the time sync (setup/pi.sh)</span>` : ""}
      <span class="spacer"></span><a href="#settings">change</a></div></div>` : "";
    const pl = j.plan || {};
    $("#m-plan").innerHTML = `<div class="row"><span class="dot ${pl.follow && (pl.calyx || pl.quectel) ? "on" : ""}"></span><b>Following the targets</b><span class="spacer"></span><a href="#targets">targets</a></div>` +
      (!pl.follow ? `<div class="faint">off - the modems do their usual scans (switch it on on the Targets page)</div>` :
       `<div class="kv"><span>Calyx</span><span>${pl.calyx ? esc(pl.calyx) : `<span class="faint">usual scan (no 2G / 3G / 4G target)</span>`}</span><span>Quectel</span><span>${pl.quectel ? esc(pl.quectel) : `<span class="faint">usual scan (no 4G / 5G target)</span>`}</span></div>` +
       (pl.err ? `<div class="st bad">${esc(pl.err)}</div>` : "") +
       `<div class="hint">A running modem picks a new plan up at its next pass. ${pl.full_every ? `Every ${pl.full_every}th pass is its usual full scan, so other cells are still found.` : "It scans only the targets' bands (no full scan - change that on the Targets page)."} The Calyx can limit 4G to one band (quicker); 2G 900 and 1800 are scanned separately (the plain 2G scan only gives 900); 3G is scanned whole. The Quectel's sweep always covers every band (it cannot be limited); it keeps only the targets' bands. The band buttons on each modem are used only when there are no targets.</div>`);
    for (const s of j.slots || []) this.card(s, j);
    for (const k in this.res) this.res[k].feed((j.results || {})[k]);
    this.dev.set((j.calyx || []).map(d => Object.assign({kind: "Calyx ALA440"}, d)).concat((j.quectel || []).map(d => Object.assign({kind: "Quectel"}, d))));
  },
};

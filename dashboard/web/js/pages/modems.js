/* Modems page: slots, roles, the modem box (Pi). */
"use strict";

// ---- Modems
P.modems = {
  parts: ["modems"], every: 3000,
  mount(el) {
    el.innerHTML = `<div class="row section"><button class="primary" id="m-start" title="Calyx 1 = 2G, Calyx 2 = 4G, Quectel = 5G">Start all (2G &middot; 4G &middot; 5G)</button><button id="m-stop">Stop all</button><span class="spacer"></span><span class="hint" style="margin:0">Start all sets Calyx 1 = 2G, Calyx 2 = 4G (also picks the DF cell for auto mode), Quectel = 5G. Click networks on a modem to turn them on / off - it scans all the lit ones in turn and restarts with them.</span></div>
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
    if (c && c._nroles !== (s.roles || []).length) { c.remove(); c = null; }
    if (!c) {
      c = this.cards[s.slot] = document.createElement("div");
      c.className = "card slot";
      c.innerHTML = `<div class="head"><span class="dot" data-run></span><b>${esc(s.label)}</b><span class="muted" data-usb></span><span class="spacer"></span><button class="toggle" data-onoff title="On / off"></button></div>
        <div class="row"><span class="muted">Scans</span><div class="seg multi" data-roles>${slotTechs(s.slot).map(t => `<button data-tech="${t}" title="click to turn ${t.toUpperCase()} on / off">${t.toUpperCase()}</button>`).join("")}</div>
        ${s.slot === "quectel" ? `<label class="chk"><input type="checkbox" data-uk> UK bands only</label>` : `<span class="muted">USB</span><select data-bind></select>`}</div>
        <div class="kv"><span>Status</span><span data-st></span><span>CPU</span><span data-cpu class="mono"></span><span>Command</span><span data-cmd class="mono muted" style="word-break:break-all"></span></div>
        <div class="last" data-last></div><div class="row"><button class="sm ghost" data-showlog>show output &#8600;</button></div>`;
      c._nroles = (s.roles || []).length;
      c._roleKeys = (s.roles || []).map(r => r[0]);
      $("#m-slots").appendChild(c);
      $("[data-onoff]", c).onclick = () => v2("modem", {slot: s.slot, action: c._run ? "stop" : "start"});
      $$("[data-tech]", c).forEach(b => b.onclick = () => {
        const on = new Set(roleTechs(c._role || ""));
        if (on.has(b.dataset.tech)) on.delete(b.dataset.tech); else on.add(b.dataset.tech);
        if (!on.size) return toast("leave at least one network on - use the switch to turn the modem off", true);
        const role = techsRole(s.slot, on);
        if (!c._roleKeys.includes(role)) return toast("that mix is not available on this modem", true);
        c._role = role; paintTechs(c);
        return v2("modem", {slot: s.slot, role});
      });
      if ($("[data-uk]", c)) $("[data-uk]", c).onchange = e => v2("modem", {slot: s.slot, uk: e.target.checked});
      if ($("[data-bind]", c)) $("[data-bind]", c).onchange = e => v2("modem", {slot: s.slot, usb: e.target.value});
      $("[data-showlog]", c).onclick = () => { this.logSlot = "m_" + s.slot; store.set("modem-log", this.logSlot); this.log.setJob(this.logSlot, s.label + " output"); };
    }
    c._run = s.running;
    $("[data-run]", c).className = "dot " + (s.running ? "on" : s.error ? "warn" : "");
    $("[data-onoff]", c).classList.toggle("on", s.running);
    $("[data-usb]", c).textContent = (s.usb ? "USB " + s.usb : "") + (s.where ? " · on " + s.where : "");
    c._role = s.role; paintTechs(c);
    if ($("[data-uk]", c)) $("[data-uk]", c).checked = !!s.uk;
    const sel = $("[data-bind]", c);
    if (sel && document.activeElement !== sel) {
      const opts = [["", "auto (" + (s.slot === "calyx1" ? "1st" : "2nd") + " Calyx)"]].concat((j.calyx || []).map(d => [d.usb, d.usb + (d.serial ? " · " + d.serial.slice(-6) : "")]));
      sel.innerHTML = opts.map(o => `<option value="${esc(o[0])}" ${o[0] === s.bound ? "selected" : ""}>${esc(o[1])}</option>`).join("");
    }
    $("[data-st]", c).innerHTML = s.running ? `<span class="st ok">running</span> ${fup(s.uptime)}` : s.error ? `<span class="st warn">${esc(s.error)}</span>` : !s.present ? `<span class="st warn">not plugged in</span>` : `<span class="st">off</span>` + (s.exit !== null && s.exit !== undefined ? ` <span class="muted">(exit ${s.exit})</span>` : "");
    $("[data-cpu]", c).textContent = s.running ? `${fx(s.cpu_tree ?? s.cpu, 1)}%` : "";
    $("[data-cmd]", c).textContent = s.cmd || "";
    $("[data-last]", c).textContent = s.last || "";
    $("[data-last]", c).title = s.last || "";
  },
  update(j) {
    const pi = j.pi;
    $("#m-pi").innerHTML = pi ? `<div class="card section"><div class="row"><span class="dot ${pi.ok ? "on" : "bad"}"></span><b>Modems run on the modem box ${esc(pi.pi_host || pi.host)}</b>
      ${pi.ok ? `<span class="st ok">linked</span> <span class="muted">${pi.addr ? `at ${esc(pi.addr)} &middot; ` : ""}synced ${pi.age_s}s ago &middot; ${pi.rtt_ms} ms${isNum(pi.pi_temp) ? ` &middot; Pi ${fx(pi.pi_temp, 0)}&deg;C` : ""}</span>` : `<span class="st bad">not reachable</span> <span class="muted">${esc(pi.err || "")}${isNum(pi.age_s) ? ` - last heard ${pi.age_s}s ago` : ""}</span>`}
      ${isNum(pi.offset_s) && Math.abs(pi.offset_s) > 2 ? `<span class="st warn">clocks differ by ${fx(pi.offset_s, 1)} s - set up the time sync (setup/pi.sh)</span>` : ""}
      <span class="spacer"></span><a href="#settings">change</a></div></div>` : "";
    for (const s of j.slots || []) this.card(s, j);
    for (const k in this.res) this.res[k].feed((j.results || {})[k]);
    this.dev.set((j.calyx || []).map(d => Object.assign({kind: "Calyx ALA440"}, d)).concat((j.quectel || []).map(d => Object.assign({kind: "Quectel"}, d))));
  },
};

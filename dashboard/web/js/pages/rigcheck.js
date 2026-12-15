/* Rig check page: every part of the rig in one list, green / amber / red, with what to do about each problem. */
"use strict";

// ---- Rig check
P.rigcheck = {
  parts: ["rigcheck"], every: 5000,
  mount(el) {
    el.innerHTML = `<div class="card section"><div class="row">
        <div id="rc-sum" class="big">checking...</div><span class="spacer"></span>
        <button id="rc-again">Check again</button>
        <button id="rc-probe" title="Opens each BladeRF that no tool is using, once, to prove it works (takes up to ~25 s a blade)">Test blades</button></div>
        <div class="hint">Green = fine, blue = for information, amber = worth a look, red = will stop something working.
        This check only reads; it never opens a radio or modem - except <b>Test blades</b>, which opens each free blade once.
        <span id="rc-time" class="faint"></span></div></div>
      <div class="card section"><h3>Self-healing<span class="spacer"></span><button class="toggle" id="rc-heal" title="Turn self-healing on or off"></button></h3>
        <div class="hint" style="margin-top:0">On top of restarting a tool that died, the rig fixes these by itself:
        a modem scan or the decode service that is running but silent (restarted), a modem or blade that keeps failing
        while it is plugged in (re-plugged in software), a hot CPU (boost off), ModemManager taking the modem ports (stopped),
        huge logs (trimmed). Each fix has a limit, so a fault that keeps coming back is reported instead of looped on.</div>
        <div id="rc-heal-log"></div></div>
      <div id="rc-groups" class="grid g2"></div>`;
    $("#rc-again").onclick = () => v2("rigcheck", {});
    $("#rc-probe").onclick = async () => {
      const b = $("#rc-probe"); b.disabled = true; b.textContent = "Testing blades...";
      await v2("rigcheck", {probe: true});
      b.disabled = false; b.textContent = "Test blades";
    };
  },
  update(j) {
    const h = j.heal || {};
    const tg = $("#rc-heal");
    tg.className = "toggle" + (h.enabled ? " on" : "");
    tg.onclick = () => v2("settings", {heal: {enabled: !h.enabled}});
    const log = (h.log || []).map(x => Object.assign({where: "PC"}, x)).concat((h.pi_log || []).map(x => Object.assign({where: "Pi"}, x)))
      .sort((a, b) => b.t - a.t).slice(0, 20);
    $("#rc-heal-log").innerHTML = !h.enabled ? `<span class="muted">Self-healing is OFF.</span>`
      : log.length ? log.map(x => `<div class="rc-log"><span class="faint">${esc(x.time)}</span><b>${esc(x.where)}</b><span>${esc(x.text)}</span></div>`).join("")
      : `<span class="muted">Nothing has needed fixing yet.</span>`;
    const c = j.count || {};
    $("#rc-sum").innerHTML = c.bad ? `<span class="err">${c.bad} problem${c.bad > 1 ? "s" : ""}</span>${c.warn ? ` <span class="sub">+ ${c.warn} to look at</span>` : ""}`
      : c.warn ? `<span style="color:var(--warn)">${c.warn} to look at</span>` : `<span style="color:var(--ok)">All OK</span>`;
    $("#rc-time").textContent = `Checked ${j.time || ""}${j.probe_time ? " - blades last tested " + j.probe_time : ""}.`;
    const order = {bad: 0, warn: 1, info: 2, ok: 3};
    const dot = s => s === "ok" ? "on" : s;
    $("#rc-groups").innerHTML = (j.groups || []).map(g => {
      const worst = g.items.reduce((w, it) => order[it.status] < order[w] ? it.status : w, "ok");
      return `<div class="card section"><h3><span class="dot ${dot(worst)}"></span>${esc(g.name)}</h3>${g.items.map(it => `
        <div class="rc-row ${esc(it.status)}"><span class="dot ${dot(it.status)}"></span><b>${esc(it.name)}</b><span>${esc(it.text)}</span>
        ${it.fix && it.status !== "ok" ? `<span class="rc-fix">&rarr; ${esc(it.fix)}</span>` : ""}</div>`).join("")}</div>`;
    }).join("");
  },
};

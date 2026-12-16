/* System page: htop-style CPU, memory, temperatures, processes. */
"use strict";

// ---- System
P.system = {
  parts: ["system"], every: 2000,
  mount(el) {
    el.innerHTML = `<div class="grid g4 section" id="s-cards"></div>
      <div class="card section"><h3>CPU per thread<span class="spacer"></span><span class="legend"><span><i style="background:var(--ok)"></i>user</span><span><i style="background:var(--bad)"></i>system</span><span><i style="background:var(--info)"></i>nice (the tools run niced)</span><span><i style="background:var(--warn)"></i>I/O wait</span></span></h3><div class="cores" id="s-cores"></div></div>
      <div class="card section"><h3>History (last 10 min)<span class="spacer"></span><span class="legend"><span><i style="background:var(--accent)"></i>CPU %</span><span><i style="background:var(--bad)"></i>temp &deg;C</span><span><i style="background:var(--warn)"></i>power W</span></span></h3><canvas class="chart" id="s-chart" style="height:200px"></canvas></div>
      <div class="grid g2"><div class="card section" id="s-pwr"></div><div class="card section" id="s-temps"></div></div>
      <div id="s-jobs"></div><div id="s-procs"></div>`;
    this.jobs = new Table($("#s-jobs"), {id: "sys-jobs", title: "Each tool's CPU (including the processes it started: srsRAN, gr-gsm, workers...)", key: r => r.name, sig: () => 1,
      cols: [{k: "name", l: "Tool"}, {k: "pid", l: "PID", num: 1}, {k: "uptime", l: "Up", f: v => fup(v), num: 1},
        {k: "cpu", l: "Main process %", num: 1, f: v => fx(v, 1)}, {k: "cpu_tree", l: "With children %", num: 1, f: v => `<b>${fx(v, 1)}</b>`},
        {k: "cores", l: "= cores", num: 1, v: r => isNum(r.cpu_tree) ? (r.cpu_tree / 100).toFixed(2) : ""},
        {k: "nproc", l: "Procs", num: 1}, {k: "mem_mb", l: "Memory", num: 1, f: v => fmb(v)},
        {k: "procs", l: "Busiest processes", v: r => (r.procs || []).map(p => `${p[1]} ${fx(p[2], 0)}%`).join(", "), wrap: 1}],
      empty: "no tool running"});
    this.procs = new Table($("#s-procs"), {id: "sys-procs", title: "Processes (like htop)", maxh: "60vh", key: r => r.pid, sig: () => 1, group: "",
      cols: [{k: "pid", l: "PID", num: 1}, {k: "user", l: "User"}, {k: "cpu", l: "CPU %", num: 1, f: v => fx(v, 1)}, {k: "mem_mb", l: "Mem", num: 1, f: v => fmb(v)},
        {k: "on_cpu", l: "On CPU", num: 1, title: "the thread the process last ran on"}, {k: "state", l: "S"}, {k: "nice", l: "Nice", num: 1}, {k: "threads", l: "Thr", num: 1}, {k: "cmd", l: "Command", wrap: 0}]});
  },
  update(j) {
    const s = j.snap || {};
    const tot = s.total || {};
    const mem = s.mem || {};
    const hot = s.cpu_temp >= 85 ? "err" : "";
    $("#s-cards").innerHTML = `
      <div class="card"><h3>CPU</h3><div class="big">${fx(tot.total, 0)}%</div><div class="sub">${esc(s.model || "")}<br>${s.cores || "?"} cores / ${s.ncpu || "?"} threads &middot; load ${(s.load || []).join(" ")}</div></div>
      <div class="card"><h3>Temperature</h3><div class="big ${hot}">${isNum(s.cpu_temp) ? fx(s.cpu_temp, 0) + "&deg;C" : "&ndash;"}</div><div class="sub">CPU package${isNum(j.blade_temp) ? ` &middot; blade ${j.blade_temp}&deg;C` : ""}</div></div>
      <div class="card"><h3>Power</h3><div class="big">${isNum(s.power_w) ? fx(s.power_w, 1) + " W" : "&ndash;"}</div><div class="sub">${esc(s.power_src || "no power sensor on this PC")}</div></div>
      <div class="card"><h3>Memory</h3><div class="big">${fx((mem.used_mb || 0) / 1024, 1)} <span class="sub">/ ${fx((mem.total_mb || 0) / 1024, 1)} GB</span></div><div class="bar" style="margin:6px 0"><i style="width:${mem.total_mb ? 100 * mem.used_mb / mem.total_mb : 0}%"></i></div><div class="sub">swap ${fx((mem.swap_used_mb || 0) / 1024, 1)} / ${fx((mem.swap_total_mb || 0) / 1024, 1)} GB &middot; disk ${j.disk ? j.disk.free_gb + " GB free" : "?"} &middot; up ${fup(s.uptime_s)} &middot; ${s.tasks || 0} tasks, ${s.running || 0} running</div></div>`;
    const fr = s.freq_mhz || [];
    $("#s-cores").innerHTML = (s.per_cpu || []).map((c, i) => `<div class="core"><span>cpu${i}</span><div class="bar"><i class="u" style="width:${c.user}%"></i><i class="s" style="left:${c.user}%;width:${c.system}%"></i><i class="n" style="left:${c.user + c.system}%;width:${c.nice}%"></i><i class="w" style="left:${c.user + c.system + c.nice}%;width:${c.iowait}%"></i></div><span class="right">${fx(c.total, 0)}%</span><span class="muted right">${isNum(fr[i]) ? fr[i] + " MHz" : ""}</span></div>`).join("") || `<span class="muted">waiting for the first sample...</span>`;
    const h = j.history || [];
    const css = getComputedStyle(document.documentElement);
    lineChart($("#s-chart"), [
      {color: css.getPropertyValue("--accent").trim(), values: h.map(x => x.cpu), min: 0, max: 100, unit: "%"},
      {color: css.getPropertyValue("--bad").trim(), values: h.map(x => x.temp), min: 30, max: 100, unit: "°"},
      {color: css.getPropertyValue("--warn").trim(), values: h.map(x => x.power), min: 0, max: Math.max(30, ...h.map(x => x.power || 0))},
    ]);
    const fans = s.fans || [];
    const fanCtl = fans.some(f => f.control), fanFull = fans.some(f => f.full);
    if (!this.pwrBuilt || this.pwrSig !== JSON.stringify([s.boost, s.profile, s.profiles, fanCtl, fanFull])) {
      this.pwrSig = JSON.stringify([s.boost, s.profile, s.profiles, fanCtl, fanFull]); this.pwrBuilt = true;
      $("#s-pwr").innerHTML = `<h3>Power and boost</h3><div class="row"><span>CPU boost</span>${s.boost === null || s.boost === undefined ? `<span class="muted">not available on this PC</span>` : `<button class="toggle ${s.boost ? "on" : ""}" id="s-boost"></button><span class="muted">${s.boost ? "on - fastest, hottest" : "off - cooler, less power"}</span>`}</div>
        <div class="row" style="margin-top:10px"><span>Power profile</span>${(s.profiles || []).length ? `<div class="seg">${s.profiles.map(p => `<button data-prof="${esc(p)}" class="${p === s.profile ? "on" : ""}">${esc(p)}</button>`).join("")}</div>` : `<span class="muted">not available on this PC</span>`}</div>
        <div class="row" style="margin-top:10px"><span>Fan full speed</span>${fanCtl ? `<button class="toggle ${fanFull ? "on" : ""}" id="s-fan"></button><span class="muted">${fanFull ? "full speed" : "automatic"}</span>` : `<span class="muted">run by the BIOS on this PC - set its fan mode to Performance / Full (Del or F2 at boot)</span>`}</div>
        <div class="hint">Boost off keeps the CPU well under its temperature limit for long field runs; the decoders lose a little speed. Needs the dashboard run with sudo.
        A high temperature at low total CPU is normal on this PC: one busy decoder runs one core at full boost (see the per-thread bars) - boost off cools it most.</div>`;
      if ($("#s-boost")) $("#s-boost").onclick = () => v2("system", {boost: !s.boost});
      if ($("#s-fan")) $("#s-fan").onclick = () => v2("system", {fan_full: !fanFull});
      $$("[data-prof]", $("#s-pwr")).forEach(b => b.onclick = () => v2("system", {profile: b.dataset.prof}));
    }
    const temps = s.temps || [];
    const fanTxt = fans.length ? `<div class="kv" style="margin-top:8px">${fans.map(f => `<span>${esc(f.chip)} ${esc(f.label)}</span><span>${isNum(f.rpm) ? f.rpm + " rpm" : "&ndash;"}${f.full ? ` <span class="faint">(full)</span>` : ""}</span>`).join("")}</div>` : `<div class="hint">No fan sensor visible to Linux (the BIOS runs the fan).</div>`;
    $("#s-temps").innerHTML = `<h3>Temperatures</h3>${temps.length ? `<div class="kv">${temps.map(t => `<span>${esc(t.chip)} ${esc(t.label || "")}</span><span class="${t.c >= 85 ? "err" : ""}">${fx(t.c, 1)} &deg;C${t.crit ? ` <span class="faint">(limit ${t.crit})</span>` : ""}</span>`).join("")}</div>` : `<span class="muted">no temperature sensors found</span>`}${fanTxt}`;
    const jobs = Object.entries(j.jobs || {}).filter(([, v]) => v.running).map(([k, v]) => Object.assign({name: k}, v));
    this.jobs.set(jobs);
    this.procs.set(j.top || []);
  },
};

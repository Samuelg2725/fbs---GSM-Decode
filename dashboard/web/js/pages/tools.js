/* Tools page: the scan and check tools. */
"use strict";

// ---- Tools / scans
P.tools = {
  parts: ["tools"], every: 2500,
  mount(el) {
    el.innerHTML = `<div class="toolgrid"><div class="card toollist" id="t-list"></div><div id="t-main"><div id="t-card"></div><div id="t-tables"></div><div id="t-log"></div></div></div>`;
    this.sel = store.get("tool-sel", "lte");
    this.tables = {};
    this.log = new LogView($("#t-log"), this.sel, "Output");
    this.built = false;
  },
  logs() { return [this.log]; },
  select(k) {
    this.sel = k; store.set("tool-sel", k);
    $$(".toolitem", $("#t-list")).forEach(x => x.classList.toggle("sel", x.dataset.k === k));
    const t = (this.tools || []).find(x => x.k === k);
    $("#t-card").innerHTML = ""; $("#t-tables").innerHTML = ""; this.tables = {};
    if (t) this.card = toolCard($("#t-card"), t, () => {});
    this.log.setJob(k, (t ? t.label : k) + " output");
    if (this.last) this.update(this.last);
  },
  live(d) {
    if (!this.built) return;
    const j = d.jobs || {};
    $$(".toolitem", $("#t-list")).forEach(x => {
      const r = j[x.dataset.k] || {};
      $(".dot", x).className = "dot " + (r.running ? "on" : "");
      $(".cpu", x).textContent = r.running ? fx(r.cpu_tree ?? r.cpu, 0) + "%" : "";
    });
    if (this.card) this.card.status(j[this.sel]);
  },
  update(j) {
    this.last = j;
    this.tools = j.tools || [];
    if (!this.built) {
      let html = "", g = "";
      for (const t of this.tools) {
        if (t.group !== g) { g = t.group; html += `<div class="grp">${esc(g)}</div>`; }
        html += `<div class="toolitem" data-k="${esc(t.k)}"><span class="dot"></span>${esc(t.label)}<span class="cpu"></span></div>`;
      }
      $("#t-list").innerHTML = html + `<div class="hint" style="margin-top:12px">The modems are on the Modems page, the decode service on Decode, DF on DF. Old page: <a href="/classic">/classic</a></div>`;
      $$(".toolitem", $("#t-list")).forEach(x => x.onclick = () => this.select(x.dataset.k));
      this.built = true;
      this.select(this.tools.find(t => t.k === this.sel) ? this.sel : (this.tools[0] || {}).k);
      if (LIVE.d) this.live(LIVE.d);
      return;
    }
    const k = this.sel;
    const want = [["att", (j.attempts || {})[k], "Every channel tried"], ["log", (j.attempts || {})[k + "_log"], "Cycle log"], ["res", (j.results || {})[k], "Results"]];
    for (const [n, tab, title] of want) {
      if (!tab) continue;
      if (!this.tables[n]) this.tables[n] = genericTable($("#t-tables"), "tool-" + k + "-" + n, (tab.label ? tab.label + " - " : "") + title, {maxh: "45vh"});
      this.tables[n].feed(tab);
    }
    const dec = ((j.timings || {}).decode || {})[k];
    if (dec && !this.tables.dec) { this.tables.dec = document.createElement("div"); this.tables.dec.className = "hint"; $("#t-tables").prepend(this.tables.dec); }
    if (dec) this.tables.dec.innerHTML = `Decode time: last <b>${dec.last} ms</b>, median <b>${dec.med} ms</b> over ${dec.n} (${esc(dec.id)} &rarr; ${esc(dec.result)})${dec.mib ? `, search + MIB ${dec.mib} ms` : ""}`;
  },
};

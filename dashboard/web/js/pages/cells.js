/* Cells page: every cell the modems hear, one table. */
"use strict";

// ---- Cells
P.cells = {
  parts: ["cells"], every: 3000,
  mount(el) {
    const f = Object.assign({UMTS: true}, store.get("cells-filter", {GSM: true, LTE: true, NR: true, targets: false, watched: false}));
    this.f = f;
    el.innerHTML = `<div class="row section"><div class="seg" id="cf">${["GSM", "UMTS", "LTE", "NR"].map(t => `<button data-t="${t}" class="${f[t] ? "on" : ""}">${TECH[t]}</button>`).join("")}</div>
      <div class="seg"><button data-x="targets" class="${f.targets ? "on" : ""}">&#9873; targets only</button><button data-x="watched" class="${f.watched ? "on" : ""}">decoding only</button></div>
      <span class="spacer"></span><span class="hint" style="margin:0">Every 2G / 3G / 4G / 5G cell the modems or SDR hear. <b>DF</b> points the DF blade at one cell; <b>Decode</b> adds it to the decode service (any number).</span></div><div id="cells-t"></div>`;
    $$("#cf button, .seg [data-x]", el).forEach(b => b.onclick = () => {
      const k = b.dataset.t || b.dataset.x; f[k] = !f[k]; b.classList.toggle("on", f[k]); store.set("cells-filter", f); this.show();
    });
    this.t = new Table($("#cells-t"), {id: "cells-p", title: "Cells", cols: CELL_COLS, actions: cellActions, onAction: cellAction, rowCls: cellRowCls, maxh: "calc(100vh - 190px)", empty: "no cells yet - start the modems (Modems page)", sig: r => r.seen + r.decode + r.power + r.trend});
  },
  show() {
    const f = this.f;
    this.t.set((this.rows || []).filter(r => f[r.tech] && (!f.targets || r.target) && (!f.watched || r.watched)));
  },
  update(j) { this.rows = j.rows || []; this.show(); },
};

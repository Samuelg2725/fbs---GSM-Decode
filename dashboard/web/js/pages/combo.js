/* Pages made of other pages, shown as tabs: Rig (rig check, modems, system) and Settings (settings, files, tools).
   The address is #rig/modems, #settings/files, ...; old addresses (#modems, #system, ...) still work (shell.js). */
"use strict";

const SUBPAGES = {
  rig: [["rigcheck", "Rig check"], ["modems", "Modems"], ["system", "System (CPU, cores, temperatures)"]],
  settings: [["settings", "Settings"], ["files", "Files / logs"], ["tools", "Manual scans / tools"]],
};
const SUBP = {};                       // the original pages, kept here so the combined page can show them
for (const list of Object.values(SUBPAGES)) for (const [k] of list) SUBP[k] = P[k];

function comboPage(name) {
  const list = SUBPAGES[name];
  const page = {
    sub: list[0][0],
    cur() { return SUBP[this.sub] || SUBP[list[0][0]]; },
    get parts() { return this.cur().parts || []; },
    get every() { return this.cur().every || 2500; },
    query() { return this.cur().query ? this.cur().query() : ""; },
    mount(el) {
      if (!SUBP[this.sub]) this.sub = list[0][0];
      el.innerHTML = `<div class="subtabs">${list.map(([k, l]) => `<a href="#${name}/${k}" class="${k === this.sub ? "on" : ""}">${l}</a>`).join("")}</div><div id="sub-${name}"></div>`;
      this.cur().mount($("#sub-" + name));
    },
    update(j, part) { this.cur().update(j, part); },
    live(d) { if (this.cur().live) this.cur().live(d); },
    logs() { return this.cur().logs ? this.cur().logs() : []; },
    unmount() { if (this.cur().unmount) this.cur().unmount(); },
  };
  return page;
}
P.rig = comboPage("rig");
P.settings = comboPage("settings");

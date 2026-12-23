/* Bits several pages share: the cell form, modem role buttons, the cells table columns, tool cards. */
"use strict";

// ------------------------------------------------------------------------------------------------ shared bits
// one form for Decode, DF and Targets: Kind, Channel, PCI/BSIC/PSC, Cell ID, TAC/LAC, Operator, Label. "+ add
// row" puts one more row under it (as many as you like); the button then sends them all at once.
const CELL_KINDS = [["", "any"], ["LTE", "4G"], ["NR", "5G"], ["UMTS", "3G"], ["GSM", "2G"]];
const FORM_GO = {decode: ["Decode it", "Decode all"], df: ["DF it", "DF the first heard"], target: ["Add target", "Add all targets"]};
function cellRow(to, attr, many, tech) {
  const inp = (f, l, w, ph) => `<label class="field"><span>${l}</span><input class="${w}" ${attr}="${f}" placeholder="${ph || ""}"></label>`;
  const dflt = tech !== undefined ? tech : (to === "target" ? "" : "LTE");
  return `<div class="row end" ${many ? `data-mrow style="border-top:1px solid var(--line);padding-top:6px;margin-top:6px"` : ""}><label class="field"><span>Kind</span><select ${attr}="tech">${CELL_KINDS.map(k => `<option value="${k[0]}" ${k[0] === dflt ? "selected" : ""}>${k[1]}</option>`).join("")}</select></label>
    ${inp("chan", "Channel", "w90", to === "target" ? "6400 / b20" : "6400")}${inp("cid", "PCI / BSIC / PSC", "w70", "blank = all")}${inp("cell_id", "Cell ID", "w90")}${inp("tac", "TAC / LAC", "w70")}${inp("operator", "Operator", "w90", "O2")}${inp("label", "Label", "w120")}
    ${to === "target" ? `<label class="chk"><input type="checkbox" ${attr}="auto_decode"> auto-decode</label><label class="chk"><input type="checkbox" ${attr}="auto_df"> auto-DF</label>` : ""}
    ${many ? `<button class="sm ghost" data-mdel title="Remove this row">&#10005;</button>` : ""}</div>`;
}
function cellForm(to) {
  return `<div data-mrows>${cellRow(to, "data-f", false)}</div>
    <div class="row" style="margin-top:6px"><button class="ghost" data-madd title="one more row - add several at once">+ add row</button><button class="primary" data-go>${FORM_GO[to][0]}</button></div>`;
}
function bindCellForm(box, to) {
  const get = (e) => !e ? undefined : e.type === "checkbox" ? e.checked : e.value.trim();
  const val = f => get($(`[data-f="${f}"]`, box));
  const flags = () => to === "target" ? {auto_decode: val("auto_decode"), auto_df: val("auto_df")} : {};
  const one = () => ({tech: val("tech"), chan: val("chan"), cid: val("cid"), cell_id: val("cell_id"), tac: val("tac"), operator: val("operator"), label: val("label")});
  const rows = $("[data-mrows]", box), go = $("[data-go]", box);
  const extra = () => $$("[data-mrow]", rows);
  const relabel = () => { if (!box.dataset.edit) go.textContent = FORM_GO[to][extra().length ? 1 : 0]; };
  const drop = el => el.parentNode && el.parentNode.removeChild(el);
  const wire = () => { for (const b of $$("[data-mdel]", rows)) b.onclick = () => { drop(b.closest("[data-mrow]")); relabel(); }; };
  const reset = () => {                                       // after a successful add: one empty row again
    extra().forEach(drop);
    for (const e of $$("[data-f]", box)) { if (e.dataset.f === "tech") continue; if (e.type === "checkbox") e.checked = false; else e.value = ""; }
    relabel();
    store.set(dkey, null);
  };
  box._relabel = relabel;
  // what you typed is kept (this browser) when you go to another tab and come back, until it is added
  const dkey = "draft-" + to;
  const grab = el => Object.fromEntries($$("input,select", el).filter(e => e.dataset.f || e.dataset.m).map(e => [e.dataset.f || e.dataset.m, e.type === "checkbox" ? e.checked : e.value]));
  const save = () => { if (box.dataset.edit) return; store.set(dkey, {first: grab($("[data-mrows] > .row", box)), more: extra().map(grab)}); };
  const put = (el, v, attr) => { for (const [k, x] of Object.entries(v || {})) { const e = $(`[${attr}="${k}"]`, el); if (!e) continue; if (e.type === "checkbox") e.checked = !!x; else e.value = x; } };
  box._clearDraft = () => store.set(dkey, null);
  box.addEventListener("input", save);
  box.addEventListener("change", save);
  $("[data-madd]", box).onclick = () => {
    const last = extra().pop();
    const tech = last ? $(`[data-m="tech"]`, last).value : val("tech");                         // same kind as the row above
    rows.insertAdjacentHTML("beforeend", cellRow(to, "data-m", true, tech));
    wire(); relabel();
    const n = extra().pop(); if (n) $(`[data-m="chan"]`, n).focus();
    save();
  };
  const d = store.get(dkey, null);                            // put back what was typed before
  if (d && (d.first || (d.more || []).length)) {
    put($("[data-mrows] > .row", box), d.first, "data-f");
    for (const m of d.more || []) {
      rows.insertAdjacentHTML("beforeend", cellRow(to, "data-m", true, m.tech));
      put(extra().pop(), m, "data-m");
    }
    wire(); relabel();
  }
  const filled = sp => ["chan", "cid", "cell_id", "tac", "operator", "label"].some(k => sp[k]);
  go.onclick = async () => {
    if (box.dataset.edit) { const id = box.dataset.edit, fields = Object.assign(one(), flags()); editCellForm(box, null); return v2("targets", {action: "set", id, fields}); }
    let j;
    if (!extra().length) j = await v2("spec", Object.assign({to, specs: [one()]}, flags()));
    else {
      const specs = [];
      const first = Object.assign(one(), flags(), {_line: 1});
      if (filled(first)) specs.push(first);
      extra().forEach((r, n) => {
        const g = f => get($(`[data-m="${f}"]`, r));
        const sp = {tech: g("tech"), chan: g("chan"), cid: g("cid"), cell_id: g("cell_id"), tac: g("tac"), operator: g("operator"), label: g("label"), _line: n + 2};
        if (!filled(sp)) return;                                                                // empty row: skipped
        if (to === "target") { sp.auto_decode = g("auto_decode"); sp.auto_df = g("auto_df"); }
        specs.push(sp);
      });
      if (!specs.length) return toast("fill in at least one row", true);
      j = await v2("spec", {to, specs});
    }
    if (j && j.ok) reset();
  };
}
function editCellForm(box, t) {
  const btn = $("[data-go]", box);
  if (!btn.dataset.l) btn.dataset.l = btn.textContent;
  for (const e of $$("[data-f]", box)) {
    const f = e.dataset.f; if (f === "text") continue;
    const v = t ? t[f] : (f === "tech" ? "" : "");
    if (e.type === "checkbox") e.checked = !!v; else e.value = v === null || v === undefined ? "" : v;
  }
  if (t) { box.dataset.edit = t.id; btn.textContent = "Save changes"; box.scrollIntoView({block: "center"}); }
  else { delete box.dataset.edit; btn.textContent = btn.dataset.l; if (box._relabel) box._relabel(); }
}
function cellActions(r) {
  return `<button class="sm ${r.df ? "on" : ""}" data-a="df" title="Direction-find this cell (one at a time)">DF</button>` +
    (r.watched ? `<button class="sm okb" data-a="unwatch" title="Stop decoding / watching this cell">Watching</button>` : `<button class="sm" data-a="decode" title="Add to the decode service's list">Decode</button>`) +
    (r.flagged ? `<button class="sm on" data-a="target" title="This cell is a target - click to stop targeting it">&#9873;</button>` : `<button class="sm ghost" data-a="target" title="Make this cell a target">&#9873;</button>`);
}
// modem roles as on/off networks: a role key is the networks it scans ("2g", "2g3g", "5g4g"; "all" = 2G+3G+4G)
const slotTechs = slot => slot === "quectel" ? ["5g", "4g"] : ["2g", "3g", "4g"];
const roleTechs = role => role === "all" ? ["2g", "3g", "4g"] : (role.match(/\dg/g) || []);
function techsRole(slot, on) {
  const t = slotTechs(slot).filter(x => on.has(x));
  return slot !== "quectel" && t.length === 3 ? "all" : t.join("");
}
function paintTechs(c) { const on = roleTechs(c._role || ""); $$("[data-tech]", c).forEach(b => b.classList.toggle("on", on.includes(b.dataset.tech))); }
function cellAction(a, r) {
  if ((a === "df" || a === "decode") && !bladeFor(a)) return;
  if (a === "df") return v2("df_cell", {tech: r.tech, chan: r.chan, id: r.id, operator: r.operator, cell_id: r.cell_id});
  if (a === "decode") return v2("decode", {action: "add", tech: r.tech, chan: r.chan, id: r.id, modem_dbm: r.rsrp, label: r.operator || ""});
  if (a === "unwatch") return v2("decode", {action: "remove", keys: [r.key, r.tech + ":" + r.chan]});
  if (a === "target") return v2("targets", {action: "flag", target: {tech: r.tech, chan: r.chan, cid: r.id, cell_id: r.cell_id, operator: r.operator, label: (r.operator || "") + " " + (TECH[r.tech] || "") + " " + r.chan + "/" + r.id}});
}
// the one power number (modems + SDR averaged) with its trend; hover for each reading
const TREND = {up: ["&#9650;", "ok", "getting stronger"], down: ["&#9660;", "bad", "getting weaker"], steady: ["", "", "steady"]};
function powerTag(r, words) {
  if (!isNum(r.power)) return "";
  const t = TREND[r.trend], parts = Object.entries(r.power_parts || {}).map(([k, v]) => `${k} ${v}`).join(", ");
  const tip = [parts ? "average of: " + parts : "the last single reading", t ? t[2] + (isNum(r.trend_db_min) && r.trend !== "steady" ? ` (${r.trend_db_min > 0 ? "+" : ""}${r.trend_db_min} dB a minute)` : "") : "", r.power_note || ""].filter(Boolean).join(" - ");
  return `<span title="${esc(tip)}"><b>${r.power}</b>${words ? " dBm" : ""}${r.power_note ? "<span class='faint'>!</span>" : ""}${t && t[0] ? ` <span class="st ${t[1]}">${t[0]}${words ? " " + t[2] : ""}</span>` : words && t ? ` <span class="faint">${t[2]}</span>` : ""}</span>`;
}
const POWER_TIP = "modems and SDR averaged together (recent readings count most). Closer to 0 = stronger. Green up arrow = getting stronger, red down arrow = getting weaker. Hover for each reading; ! = the SDR was left out because it is too far from the modems";
const CELL_COLS = [
  {k: "tech", l: "Tech", f: v => techTag(v), v: r => TECH[r.tech]},
  {k: "band", l: "Band"},
  {k: "chan", l: "Channel", num: 1, title: "EARFCN (4G), NR-ARFCN (5G), ARFCN (2G)"},
  {k: "id", l: "PCI / BSIC / PSC", num: 1},
  {k: "mhz", l: "MHz", num: 1, hide: 1},
  {k: "operator", l: "Operator"},
  {k: "cell_id", l: "Cell ID", num: 1},
  {k: "tac", l: "TAC / LAC", num: 1, hide: 1},
  {k: "power", l: "Power dBm", num: 1, title: POWER_TIP, f: (v, r) => powerTag(r)},
  {k: "trend", l: "Trend", hide: 1},
  {k: "rsrp", l: "Modem dBm", num: 1, hide: 1, title: "the modem's last single reading: RSRP (4G/5G) or RxLev (2G)"},
  {k: "sdr_dbm", l: "SDR dBm", num: 1, hide: 1, title: "the blade's reading on the modem's dBm scale: this cell's own RSRP from the blade, minus the gain, minus the learned offset - this cell's own once it has 10 readings, else the band's (like for like with the modem). * = from the whole channel's level instead (RSRP not learned yet in this band). Empty until the decode service has a few readings in this band", f: (v, r) => isNum(v) ? `<span title="from the blade's ${r.sdr_kind === "RSRP" ? "own RSRP of this cell" : "whole-channel level"}: ${r.sdr_level} dBFS at gain ${r.sdr_gain} dB${isNum(r.sdr_sinr) ? ", SINR " + r.sdr_sinr + " dB" : ""}, ${r.sdr_own ? r.sdr_pairs + " pairs for this cell (its own offset)" : r.sdr_pairs + " pairs in this band"}">${v}${r.sdr_kind === "RSRP" ? "" : "<span class='faint'>*</span>"}</span>` : ""},
  {k: "sdr_vs_modem", l: "SDR - modem dB", num: 1, hide: 1, title: "how far the SDR's reading is from the modem's (0 = they agree)"},
  {k: "sdr_rel", l: "SDR dBFS at 0 dB gain", num: 1, hide: 1, title: "the blade's level with its gain taken off"},
  {k: "rsrq", l: "RSRQ", num: 1, hide: 1},
  {k: "seen", l: "Modem seen", tip: r => "age " + fage(r.age_s)},
  {k: "age_s", l: "Age s", num: 1, hide: 1},
  {k: "source", l: "Heard by"},
  {k: "sdr", l: "SDR", f: v => v ? `<span class="st ok">decoded</span>` : "", v: r => r.sdr ? "yes" : "", hide: 1},
  {k: "decode", l: "Decode", f: v => stTag(v)},
  {k: "identity", l: "Decoded identity", wrap: 0},
  {k: "alerts", l: "Alerts", num: 1, f: v => v ? `<span class="badge bad">${v}</span>` : ""},
  {k: "start_gain", l: "Start gain", num: 1, f: (v, r) => isNum(v) ? `<span title="${esc(r.start_gain_how)}">${v} dB</span>` : "", hide: 1},
  {k: "target", l: "Target", f: v => v ? `<span class="st bad">&#9873; ${esc(v)}</span>` : ""},
  {k: "key", l: "Key", hide: 1},
];
const cellRowCls = r => [r.target ? "target" : "", r.df ? "dfrow" : "", r.watched ? "watch" : ""].join(" ");

/* A tool card (target box + options + start/stop), used by Tools and Wi-Fi. */
function toolCard(parent, t, onSel) {
  const saved = store.get("tool:" + t.k, {targets: "", opts: {}});
  const c = document.createElement("div");
  c.className = "card";
  c.innerHTML = `<h3><span class="dot" data-run></span>${esc(t.label)}<span class="spacer"></span><span class="muted mono" data-cpu></span></h3>
    <div class="hint">${esc(t.desc || "")}</div>
    ${t.target ? `<div class="row"><input class="tgt" style="flex:1;min-width:220px" placeholder="${esc(t.target)}" value="${esc(saved.targets)}"></div>` : ""}
    <div class="row" style="margin-top:8px">${(t.opts || []).map(o => o.type === "check" ? `<label class="chk"><input type="checkbox" data-o="${esc(o.k)}" ${saved.opts[o.k] ? "checked" : ""}> ${esc(o.label)}</label>` : `<label class="chk">${esc(o.label)} <input class="w70" data-o="${esc(o.k)}" value="${esc(saved.opts[o.k] || "")}"></label>`).join("")}
    <span class="spacer"></span><button class="primary" data-start>Start</button><button class="danger" data-stop>Stop</button></div>`;
  parent.appendChild(c);
  const read = () => {
    const opts = {};
    $$("[data-o]", c).forEach(i => { opts[i.dataset.o] = i.type === "checkbox" ? i.checked : i.value.trim(); });
    const targets = t.target ? $(".tgt", c).value.trim() : "";
    store.set("tool:" + t.k, {targets, opts});
    return {targets, opts};
  };
  $("[data-start]", c).onclick = () => { const x = read(); post("/api/control", {action: "start", job: t.k, targets: x.targets, opts: x.opts}); if (onSel) onSel(t.k); };
  $("[data-stop]", c).onclick = () => post("/api/control", {action: "stop", job: t.k});
  c.status = j => {
    j = j || {};
    $("[data-run]", c).className = "dot " + (j.running ? "on" : "");
    $("[data-cpu]", c).textContent = j.running ? `up ${fup(j.uptime)} · CPU ${fx(j.cpu_tree ?? j.cpu, 0)}%` + (j.nproc > 1 ? ` (${j.nproc} procs)` : "") : (j.exit !== null && j.exit !== undefined ? "exited " + j.exit : "");
  };
  return c;
}

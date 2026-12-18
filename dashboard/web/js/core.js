/* Helpers every page uses: $ / esc / number formats, toasts, posting to the server, modal. */
"use strict";

// ------------------------------------------------------------------------------------------------ helpers
const $ = (s, el) => (el || document).querySelector(s);
const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));
const esc = v => (v === null || v === undefined) ? "" : String(v).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const isNum = v => v !== null && v !== "" && v !== undefined && !isNaN(v) && isFinite(v);
const fx = (v, d = 1) => isNum(v) ? Number(v).toFixed(d) : "";
const fs = v => isNum(v) ? (Number(v) < 10 ? Number(v).toFixed(2) : Number(v).toFixed(1)) + " s" : "";
const fage = s => !isNum(s) ? "" : s < 60 ? Math.round(s) + " s" : s < 3600 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";
const fup = s => !isNum(s) ? "" : s < 60 ? s + "s" : s < 3600 ? Math.floor(s / 60) + "m " + (s % 60) + "s" : Math.floor(s / 3600) + "h " + Math.floor(s % 3600 / 60) + "m";
const fmb = v => !isNum(v) ? "" : v >= 1000 ? (v / 1000).toFixed(2) + " GB" : v >= 1 ? Number(v).toFixed(1) + " MB" : Math.round(v * 1000) + " kB";
const hms = t => { if (!t) return ""; const d = new Date(t * 1000); return d.toTimeString().slice(0, 8); };
const TECH = {GSM: "2G", UMTS: "3G", LTE: "4G", NR: "5G"};
const techTag = t => `<span class="tech ${esc(t)}">${TECH[t] || esc(t)}</span>`;
const store = {
  get(k, d) { try { const v = localStorage.getItem("fbs:" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem("fbs:" + k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
};
function toast(msg, bad) {
  if (!msg) return;
  const t = document.createElement("div");
  t.className = "toast" + (bad || /^(error|could not|unknown|need|the blade is in use|no such)/i.test(msg) ? " bad" : "");
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), 6000);
}
async function getJ(url) {
  const r = await fetch(url, {cache: "no-store"});
  if (!r.ok) throw new Error(r.status + " " + url);
  return r.json();
}
async function post(url, body, quiet) {
  try {
    const r = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})});
    const j = await r.json();
    if (!quiet) toast(j.msg || (j.deleted !== undefined ? (j.deleted ? "deleted" : "nothing deleted") : ""));
    kick();
    return j;
  } catch (e) { toast("error: " + e.message, true); return {}; }
}
const v2 = (path, body, quiet) => post("/api/v2/" + path, body, quiet);
function stClass(s) {
  s = String(s || "").toLowerCase();
  if (/decoded|ok|running|heard again|back/.test(s)) return "ok";
  if (/lost|fail|error|clon|chang|mismatch/.test(s)) return "bad";
  if (/missing|mib only|sync|weak|stale/.test(s)) return "warn";
  if (/watch|heard|channel/.test(s)) return "info";
  return "";
}
// decode status words in plain English (the service's own word stays in the tooltip)
const ST_WORDS = {synced: ["signal, no ID yet", "the SDR hears this cell's sync but has not read its cell ID yet - usually a weak cell; it keeps trying"],
  missing: ["missed last visit", "not heard on the last visit to its channel - if it stays missing it turns to lost"],
  lost: ["lost", "not heard for several visits in a row"]};
const stTag = s => { if (!s) return ""; const w = ST_WORDS[s]; return `<span class="st ${stClass(s)}"${w ? ` title="${esc(w[1])}"` : ""}>${esc(w ? w[0] : s)}</span>`; };
function download(name, text, type) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], {type: type || "text/csv"}));
  a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
function modal(title, html) {
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = html;
  $("#modal").classList.remove("hidden");
}
$("#modal-close").onclick = () => $("#modal").classList.add("hidden");
$("#modal").onclick = e => { if (e.target.id === "modal") $("#modal").classList.add("hidden"); };

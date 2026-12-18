/* Files page: pcaps, recordings, IQ, logs, CSVs. */
"use strict";

// ---- Files / logs
P.files = {
  parts: ["files"], every: 5000,
  mount(el) {
    el.innerHTML = `<div class="card section"><h3><span class="dot" id="r-dot"></span>Field recording<span class="spacer"></span></h3>
      <div class="row"><input class="w200" id="r-label" placeholder="place / test name"><button class="primary" id="r-btn">Start recording</button><span class="muted" id="r-st"></span></div>
      <div class="hint">One folder per session: system stats every poll, every result table, the DF readings, the pcaps and IQ written meanwhile, and each tool's terminal. Download it as a zip below.</div></div>
      <div id="f-rec"></div><div id="f-pcap"></div><div id="f-iq"></div><div id="f-logs"></div><div id="f-csv"></div>`;
    $("#r-btn").onclick = () => post("/api/record", {label: $("#r-label").value});
    this.rec = new Table($("#f-rec"), {id: "files-rec", title: "Recordings", key: r => r.name, sig: () => 1,
      cols: [{k: "name", l: "Session"}, {k: "mb", l: "Size", num: 1, f: v => fmb(v)}, {k: "files", l: "Files", num: 1}, {k: "pcaps", l: "pcaps", num: 1}, {k: "iq", l: "IQ", num: 1}, {k: "terminals", l: "Terminals", num: 1}, {k: "age", l: "Age", num: 1, f: v => fage(v)}],
      actions: () => `<button class="sm" data-a="zip">&#8681; zip</button><button class="sm danger" data-a="del">&#10005;</button>`,
      onAction: (a, r) => a === "zip" ? (location.href = "/api/record_zip?dir=" + encodeURIComponent(r.name)) : confirm("Delete recording " + r.name + "?") && post("/api/record_delete", {name: r.name})});
    const fileTable = (id, el2, title, kind, del) => new Table($(el2), {id, title, key: r => r.name, sig: () => 1, maxh: "40vh", collapsed: kind !== "pcap",
      cols: [{k: "name", l: "File"}, {k: "mb", l: "Size", num: 1, f: v => fmb(v)}, {k: "age", l: "Age", num: 1, f: v => fage(v)}],
      actions: () => (kind === "log" ? `<button class="sm" data-a="view">view</button>` : "") + `<button class="sm" data-a="get">&#8681;</button>` + (del ? `<button class="sm danger" data-a="del">${kind === "log" ? "empty" : "&#10005;"}</button>` : ""),
      onAction: (a, r) => {
        if (a === "get") location.href = kind === "pcap" ? "/api/pcap?name=" + encodeURIComponent(r.name) : "/api/v2/file?kind=" + kind + "&name=" + encodeURIComponent(r.name);
        else if (a === "del") { if (confirm((kind === "log" ? "Empty " : "Delete ") + r.name + "?")) kind === "pcap" ? post("/api/pcap_delete", {name: r.name}) : v2("file_delete", {kind, name: r.name}); }
        else if (a === "view") getJ("/api/v2/part/log?n=1500&job=" + encodeURIComponent(r.name.replace(/\.log$/, ""))).then(x => modal(r.name, `<pre class="term" style="max-height:72vh">${esc((x.lines || []).join("\n"))}</pre>`));
      },
      bulk: kind === "pcap" ? false : undefined, onClear: kind === "pcap" ? () => confirm("Delete EVERY pcap?") && post("/api/pcap_clear", {}) : undefined});
    this.pcap = fileTable("files-pcap", "#f-pcap", "pcap files (open in Wireshark)", "pcap", true);
    this.iq = fileTable("files-iq", "#f-iq", "Raw IQ (SigMF)", "iq", true);
    this.logsT = fileTable("files-logs", "#f-logs", "Tool logs (terminal output)", "log", true);
    this.csv = fileTable("files-csv", "#f-csv", "Result CSVs", "csv", false);
  },
  live(d) {
    const r = d.rec || {};
    $("#r-dot").className = "dot " + (r.on ? "bad" : "");
    $("#r-btn").textContent = r.on ? "Stop and save" : "Start recording";
    $("#r-btn").className = r.on ? "danger" : "primary";
    $("#r-st").textContent = r.on ? `recording "${r.label}" - ${r.rows} snapshots` : "";
  },
  update(j) { this.rec.set(j.records || []); this.pcap.set(j.pcaps || []); this.iq.set(j.iq || []); this.logsT.set(j.logs || []); this.csv.set(j.csv || []); },
};

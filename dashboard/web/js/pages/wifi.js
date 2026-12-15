/* Wi-Fi page. */
"use strict";

// ---- Wi-Fi
P.wifi = {
  parts: ["wifi"], every: 3000,
  mount(el) {
    el.innerHTML = `<div class="grid g2 section" id="w-tools"></div>
      <div class="card section"><h3>DF on a Wi-Fi device</h3><div class="row"><label class="chk">workers <input class="w50" id="w-workers" value="${esc(store.get("w-workers", 4))}"></label>
      <label class="chk"><input type="checkbox" id="w-stream" ${store.get("w-stream", true) ? "checked" : ""}> continuous stream</label>
      <label class="chk">average <input class="w50" id="w-avg" value="${esc(store.get("w-avg", 5))}"></label>
      <span class="spacer"></span><label class="chk">MAC <input class="w200" id="w-mac" placeholder="aa:bb:cc:dd:ee:ff"></label><label class="chk">ch <input class="w50" id="w-ch"></label><button class="primary" id="w-df">DF this MAC</button></div>
      <div class="hint">More workers = more of the air decoded in continuous mode (each is a CPU core). Press DF on an access point below, or type a MAC and channel.</div><div id="w-target" class="hint"></div></div>
      <div id="w-aps"></div><div id="w-att"></div>`;
    this.cards = {};
    this.toolsBuilt = false;
    const df = (mac, ch, band, ssid, std) => {
      store.set("w-workers", $("#w-workers").value); store.set("w-stream", $("#w-stream").checked); store.set("w-avg", $("#w-avg").value);
      post("/api/wifi_target", {mac, channel: ch, band, ssid, std, workers: $("#w-workers").value, stream: $("#w-stream").checked, average: $("#w-avg").value});
    };
    $("#w-df").onclick = () => df($("#w-mac").value, $("#w-ch").value, "", "", "");
    this.aps = new Table($("#w-aps"), {id: "wifi-aps", title: "Access points", maxh: "55vh", key: r => r.bssid, sig: r => r.last,
      cols: [{k: "ssid", l: "SSID"}, {k: "bssid", l: "BSSID"}, {k: "device", l: "Maker / device"}, {k: "band_ghz", l: "Band"}, {k: "channel", l: "Ch", num: 1},
        {k: "width_mhz", l: "Width", num: 1}, {k: "security", l: "Security"}, {k: "standards", l: "Std"}, {k: "snr_db", l: "SNR", num: 1}, {k: "beacons", l: "Beacons", num: 1}, {k: "last", l: "Last heard"}],
      actions: r => `<button class="sm" data-a="df">DF</button>`,
      onAction: (a, r) => df(r.bssid, r.channel, r.band_ghz, r.ssid, r.standards),
      rowCls: r => this.target && this.target.mac === (r.bssid || "").toLowerCase() ? "dfrow" : ""});
    this.att = {};
  },
  live(d) { for (const k in this.cards) this.cards[k].status((d.jobs || {})[k]); },
  update(j) {
    this.target = j.target;
    if (!this.toolsBuilt && LIVE.d) {
      getJ("/api/v2/part/tools").then(t => {
        for (const s of (t.tools || []).filter(x => x.k === "wifi" || x.k === "wifi_watch")) this.cards[s.k] = toolCard($("#w-tools"), s);
        if (LIVE.d) this.live(LIVE.d);
      });
      this.toolsBuilt = true;
    }
    $("#w-target").innerHTML = j.target ? `DF target: <b>${esc(j.target.mac)}</b> ch ${esc(j.target.channel)} (${esc(j.target.band)} GHz) ${esc(j.target.ssid || "")} &middot; DF mode ${esc(j.df_mode)}` : "";
    this.aps.set(j.aps || []);
    for (const [k, l] of [["wifi", "Channels swept"], ["wifi_watch", "Devices (Wi-Fi watch)"], ["wifi_watch_log", "Wi-Fi watch reads"]]) {
      const tab = (j.attempts || {})[k];
      if (!tab) continue;
      if (!this.att[k]) this.att[k] = genericTable($("#w-att"), "wifi-" + k, l, {maxh: "45vh"});
      this.att[k].feed(tab);
    }
  },
};

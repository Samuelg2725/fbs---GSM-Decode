#!/usr/bin/env python3
"""Wi-Fi networks with the BladeRF: every access point's beacon, decoded.

  python3 wifi/decode.py                       # UK 2.4 GHz (channels 1-13) and 5 GHz channels, one sweep
  python3 wifi/decode.py --loop --dual         # keep sweeping (Ctrl-C to stop), both antennas
  python3 wifi/decode.py --bands 2.4           # only 2.4 GHz (also: 5, 6)
  python3 wifi/decode.py --channels 1 6 11 36  # only these channels
  python3 wifi/decode.py --selftest            # check the decoders on made-up signals (no radio needed)

Every access point broadcasts a beacon about 10 times a second, unencrypted, saying who it is: network name
(SSID), MAC address (BSSID), channel, security (Open / WPA2 / WPA3 / Enterprise), country, the Wi-Fi standards
it supports and often its make and model (WPS). It is the Wi-Fi equivalent of a cell's MIB and SIB1. Each
channel is recorded for --secs (default 0.25 s, two or three beacons per access point) and searched for:
  2.4 GHz: 802.11b frames (1 and 2 Mbps - what nearly all 2.4 GHz beacons use) and 802.11g frames (6-54 Mbps)
  5 GHz:   802.11a frames (6-54 Mbps - every 5 GHz beacon)
Only beacons and probe responses are kept (frames whose checksum is correct, so nothing shown is a guess).
Network traffic itself is not decoded: it is encrypted, and intercepting it is illegal.

Output: a line per new access point, a table after each sweep, ~/field/wifi_aps.csv, and every beacon in
~/field/pcap/wifi_<time>.pcapng (802.11 with radiotap: Wireshark decodes it fully; each packet's comment gives
its UTC time, channel and network). Signal is shown as SNR (the BladeRF is not calibrated in dBm).
Run with LD_LIBRARY_PATH=/usr/local/lib.
"""
import argparse
import os
import sys
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", str(max(1, (os.cpu_count() or 4) - 1)))
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 wifi/decode.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                                   # noqa: E402
import core.pcap as pcap_out                                      # noqa: E402
import wifi.phy as W                                 # noqa: E402

CSV = os.path.expanduser("~/field/wifi_aps.csv")
CH24 = list(range(1, 14))                                                 # UK: 1-13
CH5 = [36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140,
       149, 153, 157, 161, 165, 169, 173, 177]                           # UK 5 GHz 20 MHz channels
CH6 = [1, 5]                                                              # 6 GHz, as far as the BladeRF reaches


def ch_freq(band, ch):
    return {"2.4": 2407 + 5 * ch, "5": 5000 + 5 * ch, "6": 5950 + 5 * ch}[band]


def plan(args):
    chans = []
    for band in args.bands:
        for ch in {"2.4": CH24, "5": CH5, "6": CH6}[band]:
            if args.channels and ch not in args.channels:
                continue
            chans.append((band, ch, ch_freq(band, ch)))
    return chans


def standards(info, band):
    order = ["b", "g/a", "n", "ac", "ax", "be"]
    names = [("g" if band == "2.4" else "a") if s == "g/a" else s for s in order if s in info["std"]]
    gen = {"be": "Wi-Fi 7", "ax": "Wi-Fi 6", "ac": "Wi-Fi 5", "n": "Wi-Fi 4"}
    top = next((gen[s] for s in ("be", "ax", "ac", "n") if s in info["std"]), None)
    return "/".join(names) + (" (%s)" % top if top else "")


OUI = {}


def load_oui():
    """MAC address prefix -> maker, from the IEEE registry (Ubuntu package ieee-data). Empty if not installed."""
    if OUI:
        return OUI
    import csv
    for name in ("mam.csv", "oui.csv"):               # 28-bit prefixes first, then 24-bit
        try:
            with open("/usr/share/ieee-data/" + name, newline="", encoding="utf-8", errors="replace") as fh:
                for row in csv.reader(fh):
                    if len(row) >= 3 and row[0] in ("MA-L", "MA-M"):
                        OUI.setdefault(row[1].upper(), short_org(row[2]))
        except OSError:
            pass
    if not OUI:
        OUI[""] = ""                                   # looked: not installed
    return OUI


def short_org(name):
    import re
    name = re.sub(r"\([^)]*\)?", " ", name)            # "GL Technologies (Hong Kong) Limited" -> "GL Technologies"
    n = re.sub(r"[,.]?\s*\b(co\.?,?\s*ltd\.?|ltd\.?|limited|inc\.?|incorporated|corp\.?|corporation|gmbh|"
               r"llc|plc|s\.?a\.?s?|b\.?v\.?|ag|technologies|technology|tech|electronics|communications|"
               r"international|group|holdings?)\b\.?", "", name, flags=re.I).strip(" ,.-")
    words = n.split()
    n = " ".join(words[:2]) if words else name.strip()
    return n.title() if n.isupper() and len(n) > 8 else n


def vendor(bssid):
    """Maker of an access point from its MAC address, or a note when the address is a random (local) one."""
    b = bssid.replace(":", "").upper()
    if int(b[:2], 16) & 0x02:
        return "random MAC (extra network / hotspot)"
    table = load_oui()
    v = table.get(b[:7]) or table.get(b[:6]) or ""
    return "" if v.startswith("IEEE Registration") else v


def device(info, bssid=None):
    w = info.get("wps") or {}
    parts = [w.get("manufacturer"), w.get("model"), w.get("device_name")]
    v = vendor(bssid) if bssid else ""
    seen, out = set(), []
    if v and not (w.get("manufacturer") and w["manufacturer"].lower().startswith(v.split()[0].lower())):
        parts = [v] + parts
    for p in parts:
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return " ".join(out)


# --------------------------------------------------------------------------------------------- radio

def capture(args, band, freq_mhz, rate):
    """One recording of a channel -> ([rx1, (rx2)], on-air time of the first sample) or (None, None).
    Gains are kept per band and per antenna: lowered when the recording clips, raised when it is very quiet."""
    import lte.decode as L
    g = args._gain[band]
    chans = 2 if args.dual else 1
    raw = None
    for attempt in range(2):
        raw = L.capture_raw(freq_mhz * 1e6, rate, args.secs, g[0], args.dual, g[1] if args.dual else None)
        if raw is None:
            return None, None
        redo = False
        for i in range(chans):
            iq = raw[:, 2 * i:2 * i + 2]
            peak = float(np.max(np.abs(iq))) / 2048.0 if iq.size else 0.0
            clipped = float(np.mean(np.abs(iq) >= 2047))
            if clipped > 1e-5 and g[i] > 0:
                g[i] = max(0, g[i] - (10 if clipped > 1e-3 else 4))
                redo = redo or clipped > 1e-3
            elif peak < 0.03 and g[i] < 60:
                g[i] = min(60, g[i] + (10 if peak < 0.01 else 4))
                redo = redo or peak < 0.01
        if not redo:
            break
    t0 = L.CAPTURE_T[0] if L.CAPTURE_T[0] is not None else time.time()
    xs = []
    for i in range(chans):
        x = L._to_iq(raw, 2 * i)
        xs.append((x - np.mean(x)).astype(np.complex64))
    return xs, t0


# --------------------------------------------------------------------------------------------- decoding

def decode_frames(xs, rate, band, stats=None):
    """Beacons / probe responses in a channel's recording (one or two antennas) -> list of frame dicts (start in
    samples at rate, 'ant' = the antennas it was decoded from). 802.11b: each antenna on its own (it decodes far
    below the noise already); OFDM (802.11a/g): both antennas combined per packet (maximum-ratio combining)."""
    out = []
    if band == "2.4":
        for ant, x in enumerate(xs):
            for fr in W.dsss_decode(x, rate):
                fr["ant"] = {ant}
                out.append(fr)
        from scipy.signal import resample_poly
        ys = [resample_poly(x, 10, 11).astype(np.complex64) for x in xs] if abs(rate - 22e6) < 1 else xs
    else:
        ys = xs
    for fr in W.ofdm_decode(ys, W.OFDM_RATE, want=W.is_beacon_start, stats=stats):
        fr["start"] = int(round(fr["start"] * rate / W.OFDM_RATE))
        fr["ant"] = set(range(len(xs)))
        out.append(fr)
    return out


def process(args, band, ch, freq, rate, xs, t0, aps, pcap, n_sweep):
    """Decode one channel's recording(s) and add what was heard to aps. Returns the number of beacons."""
    found = {}
    st = {}
    _t_dec = time.perf_counter()
    for fr in decode_frames(xs, rate, band, stats=st):
        info = W.parse_mgmt(fr["psdu"])
        if info is None:
            continue
        key = (info["bssid"], info["tsf"])
        if key in found:                                       # the same beacon on both antennas
            found[key][0]["ant"] |= fr["ant"]
            if fr["snr_db"] > found[key][0]["snr_db"]:
                found[key] = (dict(fr, ant=found[key][0]["ant"]), info)
        else:
            found[key] = (fr, info)
    if getattr(args, "timing", False):
        C.info("  timing: ch %s decode %.0f ms -> %d beacon(s), %d AP(s)"
               % (ch, (time.perf_counter() - _t_dec) * 1e3, st.get("packets", 0), len({k[0] for k in found})))
    args._activity[(band, ch)] = (st.get("packets", 0), st.get("signal", 0), len(found),
                                  float(np.median(st["snr"])) if st.get("snr") else None)
    for fr, info in sorted(found.values(), key=lambda v: v[0]["start"]):
        t = t0 + fr["start"] / rate
        b = info["bssid"]
        ap = aps.get(b)
        if ap is None:
            ap = aps[b] = {"bssid": b, "first": t, "beacons": 0, "snr": [], "ant": set(), "heard_on": set(),
                           "sweeps": set()}
        if info["ssid"] == "":
            ap["hidden"] = True                            # its beacons hide the name
        ap.update({"ssid": info["ssid"] if info["ssid"] else (ap.get("ssid") or info["ssid"]),
                   "width": max(info.get("width") or 20, ap.get("width") or 20),
                   "channel": info["channel"] or ap.get("channel") or ch, "band": band, "security": info["security"],
                   "std": standards(info, band), "country": info["country"] or ap.get("country"),
                   "device": device(info, b) or ap.get("device", ""), "last": t, "rate": fr["rate"],
                   "kind": fr["kind"], "interval": info["interval_tu"]})
        ap["beacons"] += 1
        ap["snr"] = (ap["snr"] + [fr["snr_db"]])[-20:]
        ap["ant"] |= fr["ant"]
        ap["heard_on"].add(ch)
        new = n_sweep not in ap["sweeps"] and not ap["sweeps"]
        ap["sweeps"].add(n_sweep)
        if new and not args.quiet:
            C.clear_status()
            print("  %s  %-3s GHz ch %3s  %s  %-32s %-16s SNR %4.0f dB  %s" % (
                C.c("NEW", "green"), band, ap["channel"], b, name(ap)[:32], ap["security"], fr["snr_db"],
                C.c(ap["std"], "grey")), flush=True)
        if pcap is not None:
            pcap.wifi(fr["psdu"], ts=t, freq_mhz=freq, rate_mbps=fr["rate"], ofdm=fr["kind"] == "OFDM",
                      snr_db=fr["snr_db"],
                      comment="Wi-Fi %s GHz ch %s | %s | %s | SSID %s | %s | %s Mbps | SNR %.0f dB" % (
                          band, ap["channel"], info["type"], b, name(ap), ap["security"], fr["rate"],
                          fr["snr_db"]))
    if pcap is not None:
        pcap.flush()
    return len(found)


def name(ap):
    s = ap.get("ssid")
    if not s:
        return "(hidden)"
    return s + (" (hidden; name from a probe response)" if ap.get("hidden") else "")


def show(aps, title):
    t = C.Table(["Band", "Ch", "Width", "Network (SSID)", "BSSID (MAC)", "Security", "Standards", "SNR", "Beacons",
                 "Last heard (UTC)", "Maker / device"],
                align={"Ch": "right", "Width": "right", "SNR": "right", "Beacons": "right"})
    for ap in sorted(aps.values(), key=lambda a: (float(a["band"]), a["channel"] or 0, -max(a["snr"]))):
        snr = float(np.median(ap["snr"]))
        sec = ap["security"]
        t.add([ap["band"] + " GHz", ap["channel"], "%d MHz" % (ap.get("width") or 20),
               (name(ap), "grey" if not ap.get("ssid") else None), ap["bssid"],
               (sec, "red" if sec in ("Open", "WEP") else None), ap["std"],
               ("%.0f dB" % snr, "green" if snr >= 15 else ("yellow" if snr >= 6 else "red")), ap["beacons"],
               time.strftime("%H:%M:%S", time.gmtime(ap["last"])), ap.get("device", "")])
    t.show(title)
    same_name(aps)


def activity(args):
    """Per band: channels with Wi-Fi (OFDM) packets heard, and whether any beacon decoded there - so an empty
    band can be told apart: nothing transmitting, or Wi-Fi there but too weak to decode (antenna / distance)."""
    for band in args.bands:
        rows = [(ch, v) for (b, ch), v in sorted(args._activity.items()) if b == band]
        busy = [(ch, v) for ch, v in rows if v[0]]
        g = args._gain.get(band, [None])
        gains = "gain RX1 %s" % g[0] + (", RX2 %s" % g[1] if args.dual else "")
        if not busy:
            C.info("  %s GHz: no Wi-Fi (OFDM) packets heard on any channel (%s)%s" % (
                band, gains, " - 802.11b beacons above" if band == "2.4" else
                " - nothing transmitting near, or the antenna does not cover 5 GHz"))
            continue
        # 2.4 GHz beacons are mostly 802.11b (counted above, not here); on 5 GHz a channel can carry the side parts
        # of a neighbour's 40/80 MHz-wide channel, whose beacons are on its main channel - only flag channels with
        # many readable headers and no access point decoded anywhere near
        found_near = {ch for (b, ch), v in args._activity.items() if b == band and v[2]}
        weak = [(ch, v) for ch, v in busy if band != "2.4" and not v[2] and v[1] >= 5
                and not any(abs(ch - c) <= 12 for c in found_near)]
        txt = ", ".join("ch %d: %d packets, %d headers read, %d beacons%s" % (
            ch, v[0], v[1], v[2], (" (SNR %.0f dB)" % v[3]) if v[3] is not None else "") for ch, v in busy)
        C.info("  %s GHz Wi-Fi packets heard (%s): %s" % (band, gains, txt))
        if weak:
            C.warn("  %s GHz: Wi-Fi traffic on ch %s but no access point decoded there or near - weak, or its beacons "
                   "were missed this sweep (try --secs 0.5)" % (band, ", ".join(str(ch) for ch, _v in weak)))


def same_name(aps):
    """Network names used by more than one access point; different security under one name is flagged."""
    groups = {}
    for ap in aps.values():
        if ap.get("ssid"):
            groups.setdefault(ap["ssid"], []).append(ap)
    for ssid, group in sorted(groups.items()):
        if len(group) < 2:
            continue
        secs = sorted({a["security"] for a in group})
        detail = ", ".join("%s %s ch %s" % (a["bssid"], a["security"], a["channel"]) for a in group)
        if len(secs) > 1:
            C.warn("  '%s' on %d access points with DIFFERENT security (%s): %s" % (ssid, len(group),
                                                                                  " / ".join(secs), detail))
        else:
            C.info("  '%s' on %d access points (%s - normal for a router with 2.4 + 5 GHz, mesh or several "
                   "access points)" % (ssid, len(group), secs[0]))


def write_csv(aps, n_sweep):
    new = not os.path.exists(CSV)
    os.makedirs(os.path.dirname(CSV), exist_ok=True)
    with open(CSV, "a") as fh:
        if new:
            fh.write("time_utc,sweep,band_ghz,channel,width_mhz,ssid,bssid,security,standards,country,snr_db,beacons,"
                     "first_seen_utc,last_seen_utc,device\n")
        for ap in aps.values():
            if n_sweep not in ap["sweeps"]:
                continue

            def q(v):
                v = "" if v is None else str(v)
                return '"%s"' % v.replace('"', '""') if ("," in v or '"' in v) else v
            fh.write(",".join(q(v) for v in (
                time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()), n_sweep, ap["band"], ap["channel"],
                ap.get("width") or 20, name(ap),
                ap["bssid"], ap["security"], ap["std"], ap.get("country") or "", "%.1f" % np.median(ap["snr"]),
                ap["beacons"], time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ap["first"])),
                time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ap["last"])), ap.get("device", ""))) + "\n")


# --------------------------------------------------------------------------------------------- self-test

def selftest(args):
    """Made-up recordings with several access points (both formats, weak and strong, a busy channel) through
    the same path as real recordings."""
    from scipy.signal import resample_poly
    rng = np.random.default_rng(7)
    aps, ok = {}, True
    cases = [
        ("2.4", 6, [("DSSS", 1, "HomeNet-5G2", "a0:b1:c2:d3:e4:01", 2, 3.0, "BT Smart Hub"),
                    ("DSSS", 2, "", "a0:b1:c2:d3:e4:02", 8, 10.0, None),
                    ("OFDM", 6, "Office-Guest", "a0:b1:c2:d3:e4:03", 2, 12.0, None)]),
        ("5", 36, [("OFDM", 6, "HomeNet-5G", "a0:b1:c2:d3:e4:04", 8, 6.0, "Archer AX55"),
                   ("OFDM", 24, "Lab", "a0:b1:c2:d3:e4:05", 1, 20.0, None)]),
    ]
    for band, ch, nets in cases:
        rate = 22e6 if band == "2.4" else 20e6
        n = int(0.25 * rate)
        nv = 1e-4
        # what is on the air (the same for both antennas): other traffic, then the beacons
        air = np.zeros(n, np.complex64)
        slots = [(int(0.02 * rate) + k * int(0.025 * rate) + rep * int(0.1024 * rate)) for k in range(len(nets))
                 for rep in range(2)]
        for j in range(25):                                       # other traffic on the channel (not on a beacon)
            g = W.with_fcs(b"\x88\x41" + bytes(rng.integers(0, 256, 400, dtype=np.uint8)))
            y = W.ofdm_tx(g, 54)
            if band == "2.4":
                y = resample_poly(y, 11, 10).astype(np.complex64)
            st = int(rng.integers(0, n - len(y)))
            if all(abs(st - s0) > int(0.004 * rate) for s0 in slots):
                air[st:st + len(y)] += y * np.sqrt(nv * 100 / np.mean(np.abs(y) ** 2))
        for k, (kind, mb, ssid, bssid, akm, snr, wps) in enumerate(nets):
            for rep in range(2):                                  # beacons 102.4 ms apart
                f = W.beacon_frame(bssid, ssid, ch, akm=akm, tsf=1000000 + rep * 102400, wps_name=wps)
                y = W.dsss_tx(f, mb) if kind == "DSSS" else W.ofdm_tx(f, mb)
                if kind == "OFDM" and band == "2.4":
                    y = resample_poly(y, 11, 10).astype(np.complex64)
                nn = np.arange(len(y))
                y = y * np.exp(2j * np.pi * rng.uniform(-50e3, 50e3) * nn / rate)
                st = int(0.02 * rate) + k * int(0.025 * rate) + rep * int(0.1024 * rate)
                air[st:st + len(y)] += y * np.sqrt(nv * 10 ** (snr / 10) / np.mean(np.abs(y) ** 2))
        xs = []
        for ant in range(2 if args.dual else 1):                  # each antenna: its own channel and noise
            x = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * np.sqrt(nv / 2)).astype(np.complex64)
            xs.append((x + air * np.exp(1j * rng.uniform(0, 2 * np.pi))).astype(np.complex64))
        process(args, band, ch, ch_freq(band, ch), rate, xs, time.time(), aps, None, 1)
        for kind, mb, ssid, bssid, akm, snr, wps in nets:
            ap = aps.get(bssid)
            good = ap is not None and (ap.get("ssid") or "") == ssid and ap["beacons"] == 2
            ok &= good
            print("  %-4s %-5s %2s Mbps SNR %4.1f dB  %-12s %s" % (band, kind, mb, snr, ssid or "(hidden)",
                                                                  "OK" if good else "MISSED"))
    show(aps, "Self-test: access points decoded")
    print("self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


# --------------------------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="Wi-Fi access points (beacons) with the BladeRF.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--bands", nargs="+", choices=("2.4", "5", "6"), default=["2.4", "5"],
                    help="bands to sweep (default 2.4 5; 6 = the first 6 GHz channels the BladeRF reaches)")
    ap.add_argument("--channels", type=int, nargs="+", help="only these channel numbers")
    ap.add_argument("--secs", type=float, default=0.25,
                    help="recording per channel (default 0.25 s: 2-3 beacons per access point)")
    ap.add_argument("--dual", action="store_true", help="both antennas (a beacon heard on either counts)")
    ap.add_argument("--gain", type=float, default=40, help="starting gain (adjusted automatically)")
    ap.add_argument("--timing", action="store_true", help="print how long each channel takes to decode its beacons")
    ap.add_argument("--loop", action="store_true", help="sweep again and again (Ctrl-C to stop)")
    ap.add_argument("--quiet", action="store_true", help="no line per new access point, only the tables")
    ap.add_argument("--radio", choices=("lib", "cli"), default="lib",
                    help="lib (default): keep the radio open between channels (much quicker); cli: bladeRF-cli")
    ap.add_argument("--selftest", action="store_true", help="test the decoders on made-up signals, no radio")
    pcap_out.add_args(ap)
    args = ap.parse_args()
    args._gain = {b: [args.gain, args.gain] for b in ("2.4", "5", "6")}
    args._activity = {}
    if args.selftest:
        return selftest(args)
    import lte.decode as L
    if args.radio == "lib":
        try:
            L.RADIO[0] = L.LibRadio(args.dual)
        except Exception as e:                                # noqa: BLE001 - fall back to bladeRF-cli
            C.warn("could not keep the radio open (%s) - using bladeRF-cli" % e)
            L.RADIO[0] = None
    pcap = None
    if not args.no_pcap:
        pcap = pcap_out.PcapWriter(args.pcap or pcap_out.default_path("wifi"), linktype=127)
    chans = plan(args)
    if not chans:
        sys.exit("no channels to sweep")
    C.heading("Wi-Fi: %d channels (%s GHz), %.2f s each%s" % (len(chans), " + ".join(args.bands), args.secs,
                                                              ", both antennas" if args.dual else ""))
    aps, n_sweep, fails = {}, 0, 0
    try:
        while True:
            n_sweep += 1
            t_sweep = time.time()
            heard = 0
            for band, ch, freq in chans:
                rate = 22e6 if band == "2.4" else 20e6
                C.status("  sweep %d: %s GHz channel %d (%d MHz) started %s, %d access points so far..." % (
                    n_sweep, band, ch, freq, time.strftime("%H:%M:%S"), len(aps)))
                xs, t0 = capture(args, band, freq, rate)
                if xs is None:
                    fails += 1
                    if fails >= 2 and L.RADIO[0] is not None:
                        C.warn("  the open radio keeps failing - switching to bladeRF-cli (slower)")
                        L.RADIO[0].close()
                        L.RADIO[0] = None
                    continue
                fails = 0
                C.status("  sweep %d: %s GHz channel %d - decoding..." % (n_sweep, band, ch))
                heard += process(args, band, ch, freq, rate, xs, t0, aps, pcap, n_sweep)
            C.clear_status()
            now = {b: a for b, a in aps.items() if n_sweep in a["sweeps"]}
            show(now, "Sweep %d: %d access points (%d beacons) in %.0f s" % (n_sweep, len(now), heard,
                                                                            time.time() - t_sweep))
            activity(args)
            write_csv(aps, n_sweep)
            if not args.loop:
                break
    except KeyboardInterrupt:
        C.clear_status()
        print("\nstopped")
        if aps:
            show(aps, "All access points heard: %d" % len(aps))
            write_csv(aps, n_sweep)
    finally:
        if L.RADIO[0] is not None:
            L.RADIO[0].close()
            L.RADIO[0] = None
        pcap_out.report(pcap)
    C.info("access points added to %s" % CSV)
    return 0


if __name__ == "__main__":
    sys.exit(main())

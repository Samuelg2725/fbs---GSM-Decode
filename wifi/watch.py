#!/usr/bin/env python3
"""Camp on ONE Wi-Fi channel and watch everything on it, instead of sweeping (wifi/decode.py sweeps to find
networks; this stays put and studies one). It reads the MAC header of every frame - which never encrypts, even
on a secured network - so it sees every device on the channel, who each one is talking to, and how often.

Two jobs:
  * device list: every MAC heard, its maker (from the address), whether it is an access point or a client, the
    network it is on, and how much it talks. A camera, doorbell or phone shows up here even when you cannot see
    its traffic.
  * keepalive / target finder: a device that pings its access point at a steady beat (a camera proving it is
    still alive, a doorbell) stands out. The tool flags it and prints the one command to direction-find it
    (df/blade.py on this channel).

    sudo python3 wifi/watch.py --channel 7                 # camp on 2.4 GHz channel 7 (Owen's handset)
    sudo python3 wifi/watch.py --channel 36 --band 5       # a 5 GHz channel
    sudo python3 wifi/watch.py --channel 6 --bssid aa:bb:cc:dd:ee:ff   # only devices on this access point
    python3 wifi/watch.py --selftest                       # no radio: checks the frame reading

Runs until Ctrl-C. A device table is reprinted every few seconds; the keepalive summary prints at the end.
Everything is logged to ~/field/wifi_watch.csv with timestamps.
"""
import argparse
import os
import sys
import time

import numpy as np

if __name__ == "__main__":       # run as a file (python3 wifi/watch.py): import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import core.common as C
import core.pcap as pcap_out
import wifi.phy as W
import wifi.decode as WD

CSV = os.path.expanduser("~/field/wifi_watch.csv")


def is_group(mac):
    """A multicast or broadcast MAC (01:00:5e..., 33:33..., ff:ff...): a destination, never a real radio."""
    try:
        return bool(int(mac[:2], 16) & 0x01)
    except (ValueError, IndexError):
        return False


def is_ap_subtype(s):
    return s in ("beacon", "assoc-resp", "probe-resp")


def is_client_subtype(s):
    return s in ("probe-req", "assoc-req", "auth")


class Watch(object):
    """Everything heard on the channel: a device per MAC, and the directed links between them."""

    def __init__(self):
        self.dev = {}        # mac -> dict
        self.link = {}       # (tx, rx) -> dict with times[]
        self.ssid = {}       # bssid -> ssid (from beacons / probe responses)
        self.frames = 0

    def _d(self, mac):
        d = self.dev.get(mac)
        if d is None:
            d = self.dev[mac] = {"mac": mac, "vendor": WD.vendor(mac), "tx": 0, "rx": 0, "ap": 0, "client": 0,
                                 "bssid": set(), "first": None, "last": None, "snr": [], "subtypes": {},
                                 "chans": set()}
        return d

    def add(self, hdr, t, snr=None, mgmt=None, chan=None):
        self.frames += 1
        st = hdr["subtype"]
        if mgmt and mgmt.get("bssid"):
            if mgmt.get("ssid") is not None:
                self.ssid[mgmt["bssid"]] = mgmt["ssid"]
        tx, rx, bssid = hdr["tx"], hdr["rx"], hdr["bssid"]
        if tx:
            d = self._d(tx)
            d["tx"] += 1
            d["first"] = t if d["first"] is None else d["first"]
            d["last"] = t
            d["subtypes"][st] = d["subtypes"].get(st, 0) + 1
            if chan:
                d["chans"].add(chan)
            if snr is not None:
                d["snr"].append(snr)
            if bssid and bssid not in ("ff:ff:ff:ff:ff:ff",):
                d["bssid"].add(bssid)
            if is_ap_subtype(st):
                d["ap"] += 1
            elif is_client_subtype(st) or (hdr["tods"] and not hdr["fromds"]):
                d["client"] += 1
        if rx and not is_group(rx):                  # multicast / broadcast are destinations, not devices
            self._d(rx)["rx"] += 1
        if tx and rx and not is_group(rx):
            k = (tx, rx)
            lk = self.link.get(k)
            if lk is None:
                lk = self.link[k] = {"times": [], "bytes": 0, "bssid": bssid, "tods": hdr["tods"],
                                     "fromds": hdr["fromds"], "subtypes": {}}
            lk["times"].append(t)
            lk["bytes"] += hdr["len"]
            lk["subtypes"][st] = lk["subtypes"].get(st, 0) + 1

    def role(self, mac):
        d = self.dev[mac]
        if d["ap"] > 0 or mac in self.ssid:
            return "AP"
        if d["client"] > 0:
            return "client"
        return "?"

    def ident(self, mac):
        d = self.dev[mac]
        v = d["vendor"]
        ss = self.ssid.get(mac)
        if ss is None:
            for b in d["bssid"]:
                if b in self.ssid:
                    ss = self.ssid[b]
                    break
        bits = [x for x in (v, ('"%s"' % ss) if ss else None) if x]
        return " ".join(bits) if bits else "unknown"

    def keepalives(self, min_frames=6, max_cv=0.55):
        """Directed links that beat steadily - a device talking to its AP at a regular interval. Returns a list
        sorted by how regular, with the mean interval."""
        out = []
        for (tx, rx), lk in self.link.items():
            ts = sorted(lk["times"])
            if len(ts) < min_frames:
                continue
            gaps = np.diff(ts)
            gaps = gaps[gaps > 1e-4]
            if len(gaps) < min_frames - 1:
                continue
            mean = float(np.mean(gaps))
            cv = float(np.std(gaps) / mean) if mean > 0 else 9.9
            # a client talking to an access point (its traffic goes to the AP), regular, not broadcast
            to_ap = lk["tods"] or (rx in self.ssid) or (rx in [b for d in self.dev.values() for b in d["bssid"]])
            if cv <= max_cv and 0.02 <= mean <= 10.0 and not is_group(rx):
                out.append({"tx": tx, "rx": rx, "n": len(ts), "interval": mean, "cv": cv, "to_ap": to_ap,
                            "subtypes": lk["subtypes"]})
        out.sort(key=lambda r: (not r["to_ap"], r["cv"]))
        return out


def decode_all(xs, rate, band):
    """Every frame on the channel (not just beacons) -> list of (hdr, snr, mgmt_or_None), in air-time order."""
    out = []
    if band == "2.4":
        for x in xs:
            for fr in W.dsss_decode(x, rate):
                _collect(out, fr, rate, W.DSSS_RATE)
        from scipy.signal import resample_poly
        ys = [resample_poly(x, 10, 11).astype(np.complex64) for x in xs] if abs(rate - 22e6) < 1 else xs
    else:
        ys = xs
    for fr in W.ofdm_decode(ys, W.OFDM_RATE, want=None):
        _collect(out, fr, W.OFDM_RATE, W.OFDM_RATE)
    out.sort(key=lambda r: r[3])
    return out


def _collect(out, fr, rate_in, rate_native):
    psdu = fr.get("psdu")
    if not psdu or not W.crc_ok(psdu):
        return
    hdr = W.mac_header(psdu)
    if hdr is None:
        return
    mgmt = W.parse_mgmt(psdu) if W.is_beacon_start(psdu[:1]) else None
    start_s = fr["start"] / float(rate_native)
    out.append((hdr, fr.get("snr_db"), mgmt, start_s, psdu, fr.get("rate"), fr.get("kind") == "OFDM"))


def ssid_bssids(w, ssid):
    """Access points (BSSIDs) heard announcing this network name (case-insensitive)."""
    want = (ssid or "").strip().lower()
    return {b for b, n in w.ssid.items() if (n or "").strip().lower() == want}


def keep_device(w, args, d):
    if args.ssid:
        aps = ssid_bssids(w, args.ssid)
        if not (d["mac"] in aps or d["bssid"] & aps):
            return False
    return True


def show(w, args, header):
    rows = sorted((d for d in w.dev.values() if keep_device(w, args, d)), key=lambda d: -(d["tx"] + d["rx"]))
    if args.bssid:
        rows = [d for d in rows if args.bssid in d["bssid"] or d["mac"] == args.bssid]
    if args.device:
        dv = args.device.lower()
        talks = {k[1] for k in w.link if k[0] == dv} | {k[0] for k in w.link if k[1] == dv}
        rows = [d for d in rows if d["mac"] == dv or d["mac"] in talks]
    t = C.Table(["MAC", "role", "who", "ch", "sent", "recv", "SNR", "on network"],
                align={"sent": "right", "recv": "right", "SNR": "right"})
    for d in rows[:40]:
        mac = d["mac"]
        snr = "%.0f" % (sum(d["snr"]) / len(d["snr"])) if d["snr"] else "-"
        nets = ", ".join(sorted(w.ssid.get(b, b) for b in d["bssid"])[:2]) or ("-" if w.role(mac) == "AP" else "")
        ch = " ".join(str(c[1]) for c in sorted(d["chans"])) or "-"
        t.add([(mac, "green+bold"), w.role(mac), w.ident(mac)[:26], ch, d["tx"], d["rx"], snr, nets[:24]])
    t.show("%s - %d devices, %d frames" % (header, len(rows), w.frames))


def show_keepalives(w, args):
    ks = w.keepalives()
    if not ks:
        C.info("no steady keepalive beat seen yet - let it run longer, or the target may be idle")
        return
    C.heading("Devices beating steadily (likely cameras / doorbells / heartbeats) - candidates to direction-find")
    t = C.Table(["device (transmitter)", "who", "talks to", "every", "steadiness", "frames"],
                align={"every": "right", "frames": "right"})
    for r in ks[:15]:
        steady = "very" if r["cv"] < 0.2 else ("fairly" if r["cv"] < 0.4 else "roughly")
        to = w.ssid.get(r["rx"], r["rx"]) + (" (AP)" if r["to_ap"] else "")
        t.add([(r["tx"], "green+bold"), w.ident(r["tx"])[:22], to[:22],
               "%.2f s" % r["interval"], "%s (cv %.2f)" % (steady, r["cv"]), r["n"]])
    t.show()
    best = ks[0]
    chs = sorted(w.dev[best["tx"]]["chans"]) or [(args.band, args.channel or 1)]
    band, ch = chs[0]
    half = 299792458.0 / (WD.ch_freq(band, ch) * 1e6) / 2
    C.info("to direction-find %s, run:" % best["tx"])
    print("    sudo python3 df/blade.py --channel %d --band %s --mac %s --spacing %.3f  # gated to this device"
          % (ch, band, best["tx"], round(half, 3)))


def df_hint(args):
    if not args.channel:
        return
    freq = WD.ch_freq(args.band, args.channel)
    half = 299792458.0 / (freq * 1e6) / 2
    C.info("to direction-find this device (%s on channel %d), run:" % (args.device, args.channel))
    print("    sudo python3 df/blade.py --channel %d --band %s --mac %s --spacing %.3f  # gated to this device"
          % (args.channel, args.band, args.device, round(half, 3)))


def write_csv(w):
    os.makedirs(os.path.dirname(CSV) or ".", exist_ok=True)
    with open(CSV, "w") as fh:
        fh.write("mac,vendor,role,network,sent,recv,bssids,first_utc,last_utc,avg_snr_db\n")
        for d in sorted(w.dev.values(), key=lambda d: -(d["tx"] + d["rx"])):
            mac = d["mac"]
            ss = w.ident(mac).replace(",", " ")
            snr = "%.1f" % (sum(d["snr"]) / len(d["snr"])) if d["snr"] else ""
            fh.write("%s,%s,%s,%s,%d,%d,%s,%s,%s,%s\n" % (
                mac, d["vendor"].replace(",", " "), w.role(mac), ss, d["tx"], d["rx"],
                " ".join(sorted(d["bssid"])), C.utc_iso(d["first"]) if d["first"] else "",
                C.utc_iso(d["last"]) if d["last"] else "", snr))


def selftest():
    w = Watch()
    ap = "aa:bb:cc:00:11:22"
    cam = "66:77:88:99:aa:bb"
    phone = "12:34:56:78:9a:bc"
    w.ssid[ap] = "HomeNet"
    t = 1000.0
    # the camera sends a small frame to the AP every 0.5 s (a steady keepalive); the phone bursts irregularly
    for i in range(20):
        w.add({"type": "data", "subtype": "qos-data", "tx": cam, "rx": ap, "bssid": ap, "tods": True,
               "fromds": False, "len": 64, "retry": False}, t + i * 0.5 + 0.01 * (i % 2), snr=25)
    import random
    random.seed(1)
    tp = t
    for i in range(10):
        tp += random.uniform(0.05, 2.0)
        w.add({"type": "data", "subtype": "qos-data", "tx": phone, "rx": ap, "bssid": ap, "tods": True,
               "fromds": False, "len": 800, "retry": False}, tp, snr=30)
    for i in range(5):
        w.add({"type": "mgmt", "subtype": "beacon", "tx": ap, "rx": "ff:ff:ff:ff:ff:ff", "bssid": ap,
               "tods": False, "fromds": False, "len": 200, "retry": False}, t + i * 0.1,
              snr=40, mgmt={"bssid": ap, "ssid": "HomeNet"})
    ks = w.keepalives()
    ok = (w.role(ap) == "AP" and w.role(cam) == "client" and ks and ks[0]["tx"] == cam
          and abs(ks[0]["interval"] - 0.5) < 0.05 and ks[0]["cv"] < 0.2)
    # the irregular phone must not beat the camera as a keepalive candidate
    ok = ok and all(not (r["tx"] == phone and r["cv"] < 0.2) for r in ks)
    # header parsing on a real beacon built by the PHY
    bf = W.beacon_frame(ap, "HomeNet", 7)
    h = W.mac_header(bf)
    ok = ok and h is not None and h["subtype"] == "beacon" and h["tx"] == ap
    print("  AP role:        %s" % w.role(ap))
    print("  camera role:    %s" % w.role(cam))
    print("  keepalive found: %s every %.2f s (cv %.2f)" % (ks[0]["tx"] if ks else "-",
          ks[0]["interval"] if ks else 0, ks[0]["cv"] if ks else 9))
    print("  beacon header:  tx=%s subtype=%s" % (h["tx"] if h else "-", h["subtype"] if h else "-"))
    print("\nself-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def band_of(ch, band_arg):
    if band_arg == "6":
        return "6"
    return "2.4" if ch <= 14 else "5"


def find_ssid(args, w, pcap):
    """Sweep every channel (beacons, ~0.12 s each) until the network name shows up -> its [(band, ch)]."""
    keep = args.secs
    args.secs = 0.12
    sweep = 0
    try:
        while True:
            sweep += 1
            found = set()
            todo = [("2.4", c) for c in WD.CH24] + [("5", c) for c in WD.CH5]
            for i, (band, ch) in enumerate(todo, 1):
                C.status("  looking for \"%s\": sweep %d, %s GHz channel %d (%d/%d)..." % (
                    args.ssid, sweep, band, ch, i, len(todo)))
                read_once(args, w, band, ch, pcap)
                for b in ssid_bssids(w, args.ssid):
                    for c in w.dev.get(b, {}).get("chans", ()):
                        found.add(c)
            if found:
                C.clear_status()
                C.info("\"%s\" found on %s" % (args.ssid, ", ".join("%s GHz ch %d" % c for c in sorted(found))))
                return sorted(found)
            C.clear_status()
            C.warn("\"%s\" not heard on any channel yet (sweep %d) - sweeping again" % (args.ssid, sweep))
    finally:
        args.secs = keep


def read_once(args, w, band, ch, pcap):
    """One recording of one channel into the watch -> (frames, new devices, seconds) or None."""
    freq = WD.ch_freq(band, ch)
    rate = 22e6 if band == "2.4" else 20e6
    t_start = time.time()
    xs, t0 = WD.capture(args, band, freq, rate)
    if xs is None:
        return None
    n0, d0 = w.frames, len(w.dev)
    for hdr, snr, mgmt, start_s, psdu, rate_mbps, ofdm in decode_all(xs, rate, band):
        if args.bssid and hdr["bssid"] != args.bssid and hdr["tx"] != args.bssid and hdr["rx"] != args.bssid:
            continue
        ts = (t0 or time.time()) + start_s
        w.add(hdr, ts, snr, mgmt, chan=(band, ch))
        if pcap is not None:
            pcap.wifi(psdu, ts=ts, freq_mhz=freq, rate_mbps=rate_mbps or 0, ofdm=ofdm, snr_db=snr,
                      comment="Wi-Fi %s GHz ch %d | %s -> %s | %s" % (
                          band, ch, hdr.get("tx", "?"), hdr.get("rx", "?"), pcap_out.utc_text(ts)))
    if pcap is not None:
        pcap.flush()
    return w.frames - n0, len(w.dev) - d0, time.time() - t_start


def run(args):
    import lte.decode as L
    args._gain = {"2.4": [args.gain, args.gain], "5": [args.gain, args.gain], "6": [args.gain, args.gain]}
    try:
        L.RADIO[0] = L.LibRadio(args.dual)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli (slower)" % e)
        L.RADIO[0] = None
    w = Watch()
    pcap = None
    if not args.no_pcap:
        pcap = pcap_out.PcapWriter(args.pcap or pcap_out.default_path("wifi_watch"), linktype=127)
    what = " - only network \"%s\"" % args.ssid if args.ssid else ""
    what += " - only " + args.bssid if args.bssid else ""
    if args.channel:
        chans = [(band_of(c, args.band), c) for c in args.channel]
    elif args.ssid:
        C.heading("Watching network \"%s\" - finding its channel first. Ctrl-C to stop." % args.ssid)
        chans = None
    else:
        chans = [("2.4", c) for c in WD.CH24] + [("5", c) for c in WD.CH5]
    t_last, reads = 0, 0
    try:
        if chans is None:
            chans = find_ssid(args, w, pcap)
        if len(chans) == 1:
            band, ch = chans[0]
            args.band, args.channel = band, ch
            C.heading("Watching %s GHz channel %d (%d MHz)%s. Ctrl-C to stop." % (band, ch, WD.ch_freq(band, ch), what))
        else:
            C.heading("Watching %d channels (%s), hopping every %d read(s)%s. Ctrl-C to stop." % (
                len(chans), " ".join("%s" % c[1] for c in chans), args.dwell_reads, what))
        k = 0
        while True:
            band, ch = chans[(k // max(1, args.dwell_reads)) % len(chans)]
            k += 1
            r = read_once(args, w, band, ch, pcap)
            if r is None:
                time.sleep(0.2)
                continue
            reads += 1
            nf, nd, took = r
            shown = sum(1 for d in w.dev.values() if keep_device(w, args, d))
            C.clear_status()
            print("%s  read #%d  %s GHz ch %d  %.2fs  %d frames  %d new devices  %d devices%s" % (
                C.c(C.now_stamp(), "grey"), reads, band, ch, took, nf, nd, shown,
                (" (of %d heard)" % len(w.dev)) if shown != len(w.dev) else ""), flush=True)
            if time.time() - t_last > args.every:
                show(w, args, "channel %s" % " ".join(str(c[1]) for c in chans) if len(chans) < 6 else
                     "%d channels" % len(chans))
                write_csv(w)
                t_last = time.time()
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    finally:
        C.ignore_ctrl_c()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:
                pass
            L.RADIO[0] = None
        if pcap is not None:
            pcap.close()
    show(w, args, "channel %s - final" % (args.channel if not isinstance(args.channel, list) else
                                          " ".join(str(c) for c in args.channel)) if args.channel else "final")
    if args.device:
        df_hint(args)
    show_keepalives(w, args)
    write_csv(w)
    C.info("devices saved to %s" % CSV)
    if pcap is not None:                                 # already closed in the finally above
        C.info("%d frame(s) saved to %s (open with Wireshark)" % (pcap.count, pcap.path))
    return 0


def main():
    ap = argparse.ArgumentParser(description="Camp on one Wi-Fi channel and watch every device on it.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--channel", type=int, nargs="+",
                    help="channel(s) to watch (several = hop between them); leave out to watch every channel, or "
                         "with --ssid the channel(s) that network is on")
    ap.add_argument("--ssid", default=None, help="only this network (name); without --channel its channel is found")
    ap.add_argument("--dwell-reads", type=int, default=2, help="reads per channel before hopping (default 2)")
    ap.add_argument("--band", choices=("2.4", "5", "6"), default=None,
                    help="band of --channel (default: 1-14 = 2.4 GHz, higher = 5 GHz; give 6 for 6 GHz)")
    ap.add_argument("--bssid", default=None, help="only show devices on this access point (MAC)")
    ap.add_argument("--device", default=None, help="focus on one device (MAC): show only it and who it talks to")
    ap.add_argument("--secs", type=float, default=0.3, help="recording length per read in s (default 0.3)")
    ap.add_argument("--every", type=float, default=5.0, help="reprint the device table every N s (default 5)")
    ap.add_argument("--dual", action="store_true", help="use both antennas")
    ap.add_argument("--gain", type=float, default=50, help="starting gain (default 50)")
    ap.add_argument("--pcap", default=None, help="write captured frames to this pcapng (default ~/field/pcap/wifi_watch_<time>.pcapng)")
    ap.add_argument("--no-pcap", action="store_true", help="do not save a pcapng of the frames")
    ap.add_argument("--selftest", action="store_true", help="test the frame reading on made-up frames, no radio")
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    if args.selftest:
        return selftest()
    args.band = args.band or "2.4"
    C.stop_on_first_ctrl_c()
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

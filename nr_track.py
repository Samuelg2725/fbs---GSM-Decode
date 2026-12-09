#!/usr/bin/env python3
"""Track 5G cells on one or more SSB frequencies - the 5G version of lte_track.py.

Each cycle visits one carrier (several carriers = the radio takes them in turn):
  * full decode (first visit, every --full-every visits, or when a known cell goes missing): the normal
    nr_decode search - every PCI, beams, MIB, SIB1 (Cell ID / operator);
  * quick check (every other visit): a 30 ms recording, and only the known PCIs are checked at their own sync
    blocks (PSS then SSS must match the PCI, so another gNB on the channel never counts). Each PCI's blocks give
    its beams, SNR and - with --dual - a bearing averaged over the last --average visits.

    sudo python3 nr_track.py --nr-arfcn 628032 --dual --spacing 0.04
    sudo python3 nr_track.py --nr-arfcn 628032 636666 --pci 32 --dual      # two carriers, PCI 32 known up front

One line per cycle (for the dashboard's log), bearings in ~/field/df.csv and every block in df_bursts.csv.
"""
import argparse
import math
import os
import sys
import time
from collections import deque

import numpy as np

import common as C
import lte_decode as L
import nr_decode as N
import df_blade as D
import pcap_out

QUICK_SECS = 0.03                # one 20 ms SSB burst set always fits, with margin


def band_cut(x, rate_in, rate_out):
    """Keep the middle rate_out of a recording at rate_in (FFT slice; the SSB sits in the middle)."""
    n = len(x)
    m = int(round(n * rate_out / rate_in))
    X = np.fft.fft(x)
    h = m // 2
    Y = np.concatenate([X[:m - h], X[n - h:]])
    return (np.fft.ifft(Y) * (m / float(n))).astype(np.complex64)


class Carrier(object):
    def __init__(self, mhz, pcis):
        self.mhz = mhz
        self.arfcn = N.nr_arfcn(mhz)
        self.band = N.band_of(mhz)
        self.scs, _b = D._nr_scs_for(mhz)
        self.visits = 0
        self.cells = {}                  # pci -> dict
        self.hist = {}                   # pci -> deque of (cross, p1, p2)
        self.gain = None
        for p in pcis:
            self.cell(p)

    def cell(self, pci):
        c = self.cells.get(pci)
        if c is None:
            c = self.cells[pci] = {"pci": pci, "ident": None, "mib": None, "status": "", "seen": 0, "missing": 0,
                                   "beams": 0, "snr": None}
        return c


def full_visit(args, car):
    """nr_decode's own search + MIB + SIB1 on this SSB frequency -> PCIs found."""
    keep_h, keep_secs = C.heading, args.secs
    C.heading = lambda *a, **k: None
    args.secs = args.full_secs
    try:
        found = N.scan_band(args, car.band, [car.mhz]) if car.band else []
    finally:
        C.heading, args.secs = keep_h, keep_secs
    out = []
    for f in found:
        c = car.cell(int(f["pci"]))
        if c["seen"] == 0 and not c.get("announced"):
            c["announced"] = True
            print("%s  %s" % (C.c(C.now_stamp(), "grey"), C.c("NEW PCI %d on NR-ARFCN %d (strength %.0f)" % (
                f["pci"], car.arfcn, f.get("strength", 0)), "cyan+bold")), flush=True)
        if f.get("ident"):
            c["ident"] = f["ident"]
        c["mib"] = f.get("mib") or c["mib"]
        c["status"] = "decoded" if c["ident"] else (f.get("sib1_status") or "MIB only")
        c["beams"] = len({b["ssb_idx"] for b in f.get("beams", [])}) or c["beams"]
        out.append(int(f["pci"]))
    return out


def quick_visit(args, car, brg_files):
    """30 ms recording; each known PCI's own sync blocks -> {pci: (bursts, bearing dict or None)}."""
    keep = args.secs
    args.secs = QUICK_SECS
    try:
        x_list = N.record(args, car.mhz * 1e6)
    finally:
        args.secs = keep
    if x_list is None:
        return None
    t_first = args._capture_t
    rate = 256 * car.scs * 1e3
    y1 = band_cut(x_list[0], N.FS, rate)
    y2 = band_cut(x_list[1], N.FS, rate) if len(x_list) > 1 else y1
    freq_hz = car.mhz * 1e6
    lam = D.C_LIGHT / freq_hz
    out = {}
    for pci in sorted(car.cells):
        bs = D._nr_ssb_bursts(y1, y2, pci, car.scs, freq_hz, args.spacing, lam, args._cal.get(car.arfcn, 0.0))
        brg = None
        if bs and len(x_list) > 1 and not args.no_bearing:
            h = car.hist.setdefault(pci, deque(maxlen=max(1, args.average)))
            h.append((sum(b["cross"] for b in bs), sum(b["p1"] for b in bs), sum(b["p2"] for b in bs)))
            sc = sum(x[0] for x in h)
            s1 = sum(x[1] for x in h)
            s2 = sum(x[2] for x in h)
            dphi = math.atan2(sc.imag, sc.real) - args._cal.get(car.arfcn, 0.0)
            dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
            sn = max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))
            brg = {"bearing": math.degrees(math.asin(sn)), "coh": abs(sc) / ((s1 * s2) ** 0.5 + 1e-30),
                   "dphi": dphi, "avg": len(h)}
            csv, bfh = brg_files
            if csv:
                csv.write("%s,5G NR-ARFCN %d PCI %d,%.3f,%.2f,%.3f,%.4f\n" % (
                    C.utc_iso(), car.arfcn, pci, car.mhz, brg["bearing"], brg["coh"], dphi))
            if bfh:
                try:
                    D._write_nr_bursts(bfh, car.arfcn, pci, car.mhz, bs, t_first, rate, mode="track")
                except TypeError:
                    D._write_nr_bursts(bfh, car.arfcn, pci, car.mhz, bs, t_first, rate)
        out[pci] = (bs, brg)
    return out


def open_df_files(args):
    if not (args.dual and args.df_csv) or args.no_bearing:
        return None, None
    path = os.path.expanduser(args.df_csv)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    csv = open(path, "a", buffering=1)
    if new:
        csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    bpath = os.path.join(os.path.dirname(path) or ".", "df_bursts.csv")
    new = not os.path.exists(bpath)
    bfh = open(bpath, "a", buffering=1)
    if new:
        bfh.write(D.WifiDF.BURST_HDR)
    return csv, bfh


def label(c):
    if c["ident"]:
        x = c["ident"]
        return "NCI %s %s" % (x.get("nci", "?"), x.get("operator") or "?")
    return c["status"] or "sync seen, not decoded yet"


def track(args, cars):
    files = open_df_files(args)
    total = 0
    t_all = time.time()
    try:
        while args.cycles == 0 or total < args.cycles:
            for car in cars:
                if args.cycles and total >= args.cycles:
                    break
                total += 1
                car.visits += 1
                t0 = time.time()
                missing = [p for p, c in car.cells.items() if c["missing"] >= 2]
                full = (not car.cells or car.visits % args.full_every == 1 or args.full_every <= 1 or missing)
                parts, brgs = [], []
                if full:
                    C.status("  NR-ARFCN %d: full decode..." % car.arfcn)
                    heard = set(full_visit(args, car))
                    for p, c in car.cells.items():
                        if p in heard:
                            c["seen"] += 1
                            c["missing"] = 0
                            parts.append("PCI %d %s [%s]" % (p, label(c), "%d beams" % c["beams"] if c["beams"]
                                                               else "decode"))
                        else:
                            c["missing"] += 1
                    how = "full decode"
                else:
                    C.status("  NR-ARFCN %d: quick check of %d PCI(s)..." % (car.arfcn, len(car.cells)))
                    r = quick_visit(args, car, files)
                    if r is None:
                        C.warn("  NR-ARFCN %d: recording failed" % car.arfcn)
                        time.sleep(0.5)
                        continue
                    for p, (bs, brg) in sorted(r.items()):
                        c = car.cells[p]
                        if bs:
                            c["seen"] += 1
                            c["missing"] = 0
                            c["beams"] = len({b.get("beam") for b in bs})
                            c["snr"] = float(np.median([b["snr"] for b in bs]))
                            parts.append("PCI %d %s [%d beams, SNR %.1f]" % (p, label(c), c["beams"], c["snr"]))
                            if brg:
                                brgs.append((p, brg))
                        else:
                            c["missing"] += 1
                    how = "quick check"
                C.clear_status()
                print("%s  %s  %s" % (
                    C.c(C.now_stamp(), "grey"),
                    C.c("N%d #%-4d %4.1fs  gain %2g  %s" % (car.arfcn, car.visits, time.time() - t0,
                                                            args.gain_now, how), "grey"),
                    "  ".join(parts) if parts else C.c("no 5G cell heard", "red")), flush=True)
                for p, b in brgs:
                    col = "green" if b["coh"] > 0.6 else ("yellow" if b["coh"] > 0.3 else "grey")
                    print("           PCI %d bearing %s %s  confidence %.2f  (SSB blocks, avg %d)" % (
                        p, C.c("%+5.1f deg" % b["bearing"], col + "+bold"), D._dial(b["bearing"]), b["coh"],
                        b["avg"]), flush=True)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    finally:
        C.ignore_ctrl_c()
        for f in files:
            if f:
                f.close()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:                           # noqa: BLE001
                pass
    t = C.Table(["NR-ARFCN", "MHz", "PCI", "Result", "Beams", "SNR", "Heard"])
    for car in cars:
        for p, c in sorted(car.cells.items()):
            t.add([car.arfcn, "%.2f" % car.mhz, p, label(c), c["beams"] or "-",
                   "%.1f" % c["snr"] if c["snr"] is not None else "-", "%d/%d" % (c["seen"], car.visits)])
    t.show("5G tracking summary   (%.0f s)" % (time.time() - t_all))
    return 0


def main():
    ap = argparse.ArgumentParser(description="Track 5G cells on one or more SSB frequencies.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--nr-arfcn", type=int, nargs="+", help="SSB frequency(ies) as NR-ARFCN (from the 5G modem)")
    what.add_argument("--freq-mhz", type=float, nargs="+", help="SSB centre frequency(ies) in MHz")
    ap.add_argument("--pci", type=int, nargs="+", default=[], help="PCIs to follow from the start (e.g. from the modem)")
    ap.add_argument("--dual", action="store_true", help="both antennas: live bearing for every PCI")
    ap.add_argument("--gain", type=float, default=40.0, help="starting gain in dB (default 40, then automatic)")
    ap.add_argument("--no-auto-gain", action="store_true", help="keep --gain fixed")
    ap.add_argument("--full-every", type=int, default=10, help="full decode every N visits per carrier (default 10)")
    ap.add_argument("--full-secs", type=float, default=0.055, help="recording length for a full decode, s")
    ap.add_argument("--cycles", type=int, default=0, help="stop after this many cycles (default 0 = until Ctrl-C)")
    ap.add_argument("--spacing", type=float, default=0.04,
                    help="antenna spacing in metres (default 0.04; must be under half a wavelength: 44 mm at 3.4 GHz)")
    ap.add_argument("--cal-phase", type=float, default=0.0, help="cable phase offset in radians")
    ap.add_argument("--cal-file", default=None, help="per-frequency zero offsets saved by the dashboard")
    ap.add_argument("--average", type=int, default=5, help="bearing averaged over the last N visits (default 5)")
    ap.add_argument("--df-csv", default="~/field/df.csv", help="bearings file ('' = none)")
    ap.add_argument("--no-bearing", action="store_true", help="no bearing even with --dual (decode only)")
    ap.add_argument("--low-if-mhz", type=float, default=0.6, help="radio tuned this far above (default 0.6)")
    ap.add_argument("--pss-min", type=float, default=18.0, help="search threshold (as nr_decode)")
    ap.add_argument("--sib1-secs", type=float, default=0.19, help="longer recording for a missed SIB1, s")
    ap.add_argument("--no-sib1", action="store_true", help="stop at the MIB (no Cell ID)")
    ap.add_argument("--raster-only", action="store_true", help="full decode: only the sync raster")
    ap.add_argument("--timing", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--debug", action="store_true", help=argparse.SUPPRESS)
    pcap_out.add_args(ap)
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    mhzs = list(args.freq_mhz or []) + [D.nr_arfcn_to_mhz(a) for a in (args.nr_arfcn or [])]
    mhzs = list(dict.fromkeys(round(m, 3) for m in mhzs))
    cars = [Carrier(m, args.pci) for m in mhzs]
    for c in cars:
        if c.band is None:
            sys.exit("%.2f MHz is not in a known 5G band" % c.mhz)
    args._cal = {}
    for c in cars:
        ns = argparse.Namespace(cal_phase=args.cal_phase, cal_file=args.cal_file)
        try:
            D._apply_cal(ns, "nr:%d" % c.arfcn)
        except Exception:                               # noqa: BLE001
            pass
        args._cal[c.arfcn] = ns.cal_phase
    args.secs, args.file, args.gain_now, args.gain_now2 = args.full_secs, None, args.gain, args.gain
    if len(cars) > 1:
        C.heading("5G tracking   %d carriers: NR-ARFCN %s   (one cycle each in turn)" % (
            len(cars), " ".join(str(c.arfcn) for c in cars)))
    else:
        C.heading("5G tracking   NR-ARFCN %d   %.2f MHz   band %s" % (cars[0].arfcn, cars[0].mhz, cars[0].band))
    want_brg = args.dual and not args.no_bearing
    C.info("full decode on the first visit and every %d, quick PCI check in between%s" % (
        args.full_every, (", bearing with both antennas (spacing %.0f mm)" % (args.spacing * 1000)) if want_brg else ""))
    for c in cars:
        half = D.C_LIGHT / (c.mhz * 1e6) / 2
        if want_brg and args.spacing > half * 1.02:
            C.warn("antenna spacing %.0f mm is more than half a wavelength at %.0f MHz (%.0f mm) - bearings will be "
                   "ambiguous" % (args.spacing * 1000, c.mhz, half * 1000))
    N.helper()
    L.clean_leftovers()
    C.be_nice()
    try:
        L.RADIO[0] = L.LibRadio(args.dual)
    except Exception as e:                              # noqa: BLE001
        C.warn("could not keep the radio open (%s) - using bladeRF-cli" % e)
    N.PCAP[0] = pcap_out.open_from_args(args, "nr_track", nr=True)
    C.stop_on_first_ctrl_c()
    rc = track(args, cars)
    pcap_out.report(N.PCAP[0])
    return rc


if __name__ == "__main__":
    sys.exit(main())

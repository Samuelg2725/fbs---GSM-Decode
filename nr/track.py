#!/usr/bin/env python3
"""Track 5G cells on one or more SSB frequencies - the 5G version of lte/track.py.

Each cycle visits one carrier (several carriers = the radio takes them in turn):
  * full decode (first visit, every --full-every visits, or when a known cell goes missing): the normal
    nr_decode search - every PCI, beams, MIB, SIB1 (Cell ID / operator);
  * quick check (every other visit): a 30 ms recording, and only the known PCIs are checked at their own sync
    blocks (PSS then SSS must match the PCI, so another gNB on the channel never counts). Each PCI's blocks give
    its beams and SNR.

Decode only - no direction finding here (that is df/blade.py's job).

    sudo python3 nr/track.py --nr-arfcn 628032
    sudo python3 nr/track.py --nr-arfcn 628032 636666 --pci 32      # two carriers, PCI 32 known up front

One line per cycle (for the dashboard's log) and a summary table at the end.
"""
import argparse
import sys
import time

import numpy as np

import os
if __name__ == "__main__":       # run as a file (python3 nr/track.py): import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import core.common as C
import lte.decode as L
import nr.decode as N
import df.blade as D
import core.pcap as pcap_out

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
        self.gain = None
        self.t_rec = 0.0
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


def quick_visit(args, car):
    """30 ms recording; each known PCI's own sync blocks -> {pci: bursts}."""
    keep = args.secs
    args.secs = QUICK_SECS
    t0 = time.time()
    try:
        x_list = N.record(args, car.mhz * 1e6)
    finally:
        args.secs = keep
    car.t_rec = time.time() - t0
    if x_list is None:
        return None
    rate = 256 * car.scs * 1e3
    y1 = band_cut(x_list[0], N.FS, rate)
    y2 = band_cut(x_list[1], N.FS, rate) if len(x_list) > 1 else y1
    freq_hz = car.mhz * 1e6
    lam = D.C_LIGHT / freq_hz
    # PSS + SSS matched to the PCI; the spacing/phase arguments only feed a per-block angle we do not use
    return {pci: D._nr_ssb_bursts(y1, y2, pci, car.scs, freq_hz, lam / 2, lam, 0.0) for pci in sorted(car.cells)}


def label(c):
    if c["ident"]:
        x = c["ident"]
        return "NCI %s %s" % (x.get("nci", "?"), x.get("operator") or "?")
    return c["status"] or "sync seen, not decoded yet"


def track(args, cars):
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
                parts = []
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
                    r = quick_visit(args, car)
                    if r is None:
                        C.warn("  NR-ARFCN %d: recording failed" % car.arfcn)
                        time.sleep(0.5)
                        continue
                    for p, bs in sorted(r.items()):
                        c = car.cells[p]
                        if bs:
                            c["seen"] += 1
                            c["missing"] = 0
                            c["beams"] = len({b.get("beam") for b in bs})
                            c["snr"] = float(np.median([b["snr"] for b in bs]))
                            parts.append("PCI %d %s [%d beams, SNR %.1f]" % (p, label(c), c["beams"], c["snr"]))
                        else:
                            c["missing"] += 1
                    how = "quick check"
                took = time.time() - t0
                timing = ("(full decode %.1fs)" % took if full else
                          "(record %.2fs, check %.2fs)" % (car.t_rec, max(0.0, took - car.t_rec)))
                C.clear_status()
                print("%s  %s  %s  %s" % (
                    C.c(C.now_stamp(), "grey"),
                    C.c("N%d #%-4d %4.1fs  gain %2g  %s" % (car.arfcn, car.visits, took, args.gain_now, how), "grey"),
                    "  ".join(parts) if parts else C.c("no 5G cell heard", "red"), C.c(timing, "grey")), flush=True)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    finally:
        C.ignore_ctrl_c()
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


def build_parser():
    ap = argparse.ArgumentParser(description="Track 5G cells on one or more SSB frequencies.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--nr-arfcn", type=int, nargs="+", help="SSB frequency(ies) as NR-ARFCN (from the 5G modem)")
    what.add_argument("--freq-mhz", type=float, nargs="+", help="SSB centre frequency(ies) in MHz")
    ap.add_argument("--pci", type=int, nargs="+", default=[], help="PCIs to follow from the start (e.g. from the modem)")
    ap.add_argument("--dual", action="store_true", help="record both antennas (RX1 + RX2)")
    ap.add_argument("--gain", type=float, default=40.0, help="starting gain in dB (default 40, then automatic)")
    ap.add_argument("--no-auto-gain", action="store_true", help="keep --gain fixed")
    ap.add_argument("--full-every", type=int, default=10, help="full decode every N visits per carrier (default 10)")
    ap.add_argument("--full-secs", type=float, default=0.055, help="recording length for a full decode, s")
    ap.add_argument("--cycles", type=int, default=0, help="stop after this many cycles (default 0 = until Ctrl-C)")
    ap.add_argument("--low-if-mhz", type=float, default=0.6, help="radio tuned this far above (default 0.6)")
    ap.add_argument("--pss-min", type=float, default=18.0, help="search threshold (as nr_decode)")
    ap.add_argument("--sib1-secs", type=float, default=0.19, help="longer recording for a missed SIB1, s")
    ap.add_argument("--no-sib1", action="store_true", help="stop at the MIB (no Cell ID)")
    ap.add_argument("--raster-only", action="store_true", help="full decode: only the sync raster")
    ap.add_argument("--timing", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--debug", action="store_true", help=argparse.SUPPRESS)
    pcap_out.add_args(ap)
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    return ap


def main():
    ap = build_parser()
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    mhzs = list(args.freq_mhz or []) + [D.nr_arfcn_to_mhz(a) for a in (args.nr_arfcn or [])]
    mhzs = list(dict.fromkeys(round(m, 3) for m in mhzs))
    cars = [Carrier(m, args.pci) for m in mhzs]
    for c in cars:
        if c.band is None:
            sys.exit("%.2f MHz is not in a known 5G band" % c.mhz)
    args.secs, args.file, args.gain_now, args.gain_now2 = args.full_secs, None, args.gain, args.gain
    if len(cars) > 1:
        C.heading("5G tracking   %d carriers: NR-ARFCN %s   (one cycle each in turn)" % (
            len(cars), " ".join(str(c.arfcn) for c in cars)))
    else:
        C.heading("5G tracking   NR-ARFCN %d   %.2f MHz   band %s" % (cars[0].arfcn, cars[0].mhz, cars[0].band))
    C.info("full decode on the first visit and every %d, quick PCI check in between" % args.full_every)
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

#!/usr/bin/env python3
"""Bearings to ONE cell with the 4-antenna, 3-blade array (MUSIC), calibrated by hand through the splitter.

    python3 df/array/bearings.py --sim                                              # try it without hardware
    python3 df/array/bearings.py --earfcn 1300 --pci 21 --spacing 0.05              # 4G cell
    python3 df/array/bearings.py --arfcn 13 --bsic 52 --spacing 0.12                # 2G cell
    python3 df/array/bearings.py --uarfcn 10612 --psc 123 --spacing 0.06            # 3G cell
    python3 df/array/bearings.py --nr-arfcn 636666 --pci 32 --spacing 0.04          # 5G cell

Steps (the program waits for Enter at each cable step):
  1. blades B and C start streaming and keep streaming until you stop - never restarted, never retuned
  2. cables on the splitter -> calibration (A TX1 at its lowest level, ~2 s; A is free again right after)
  3. cables back on the antennas: the SAME cable on the SAME antenna
  4. bearings every reading until Ctrl-C: ~/field/array_df_live.json (latest) and ~/field/array_df.csv (all)
Changing the frequency, the gain or restarting = calibrate again (run it again).

Antenna layout (--geometry square, the default; --spacing = side of the square in metres):
      FRONT (0 deg)
   B-RX1 ----- B-RX2
     |           |
   C-RX2 ----- C-RX1
Bearing 0 = the front edge's direction, 90 = right, 180 = behind, 270 = left. Point the front edge along the vehicle's
nose (or north) and add its heading. --geometry line: all four in a row, -90..+90 like the 2-antenna DF.
Spacing: under half a wavelength (300 / MHz / 2 metres: 1800 MHz -> 8.3 cm, 3500 MHz -> 4.3 cm).
"""
import argparse
import csv
import os
import sys
import time
from collections import deque

if __name__ == "__main__":       # run as a file (python3 df/array/bearings.py): import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.common as C
import df.array as A
from df.tests.array import demo_scene_lte

DEFAULT_SECS = {"lte": 0.1, "gsm": 0.25, "umts": 0.06, "nr": 0.045}


def calibrate(args, radio, rate, freq):
    """Cables onto the splitter -> measure (retry while it fails, if you want) -> cables back onto the antennas.
    -> the calibration, or None to quit. The streams keep running throughout."""
    A.ask(args, "Put the 4 array cables on the splitter: B-RX1 -> port 1, B-RX2 -> 2, C-RX1 -> 3, C-RX2 -> 4, and "
                "blade A TX1 into the splitter's input.", step="splitter", needs_a=True)
    while True:
        meas, _clip, rows = A.cal_step(args, radio, rate)
        if A.print_rows(rows):
            break
        if args.yes or args.sim:
            C.warn("calibration checks failed - carrying on (--yes)")
            break
        ans = A.ask(args, "The calibration has FAIL lines (see the checks). Retry, carry on anyway, or quit?",
                    step="cal_failed", choices=["retry", "carry on", "quit"], needs_a=True)
        if ans.startswith("q"):
            return None
        if ans.startswith("c"):
            break
    cal = A.cal_from(meas, rate, freq, args.gain)
    try:
        import json
        with open(os.path.join(C.field_dir(), "array_cal_last.json"), "w") as f:
            json.dump(cal, f, indent=1)
    except OSError:
        pass
    A.ask(args, "Move the 4 cables back onto the antennas - the SAME cable on the SAME antenna as before. "
                "Disconnect blade A TX1 from the splitter.", step="antennas")
    if args.control:
        A.set_state(step="starting_df", text="first bearing coming...", choices=[], needs_a=False)
    return cal


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], epilog=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    A.add_common_args(ap)
    ap.add_argument("--geometry", choices=["square", "line", "custom"], default=None)
    ap.add_argument("--spacing", type=float, default=None, help="metres (square: side; line: neighbour gap)")
    ap.add_argument("--positions", default=None, help="custom: x1,y1;x2,y2;x3,y3;x4,y4 metres, channel order")
    ap.add_argument("--method", choices=["music", "capon"], default="music")
    ap.add_argument("--secs", type=float, default=None, help="seconds of air per reading (default per technology)")
    ap.add_argument("--average", type=int, default=3, help="readings averaged per bearing (default 3)")
    ap.add_argument("--readings", type=int, default=0, help="stop after this many (0 = until Ctrl-C)")
    args = ap.parse_args()

    C.heading("4-antenna array DF")
    scene = None
    if args.sim:                                     # always the same test scene (any target given is ignored)
        rate, freq, ident, scene, _want = demo_scene_lte()
        args.arfcn = args.uarfcn = args.nr_arfcn = None
        args.earfcn, args.pci = 1300, ident
        C.info("simulation: PCI 21 at 200 deg, a clone of it at 75 deg, PCI 40 at 320 deg on the same channel")
    roles, cfg = A.setup(args)
    tech, num, ident, freq0 = A.resolve_target(args)
    if tech is None or ident is None:
        raise SystemExit("give a target: --earfcn N --pci P | --arfcn N --bsic B | --uarfcn N --psc P | "
                         "--nr-arfcn N --pci P")
    freq = freq if scene is not None else freq0
    rate = A.tech_rate(tech, freq)
    geom = args.geometry or cfg.get("geometry", "square")
    lam = A.C_LIGHT / freq
    spacing = args.spacing if args.spacing is not None else cfg.get("spacing")
    if spacing is None:
        spacing = round(0.42 * lam, 3)
        C.warn("no --spacing given: assuming %.3f m (0.42 wavelength). Measure yours and give --spacing." % spacing)
    if args.sim:
        spacing = 0.42 * lam
    pos = A.positions(geom, spacing, args.positions or cfg.get("positions"))
    w = A.spacing_warning(geom, pos, lam)
    if w:
        C.warn(w)
    secs = args.secs or DEFAULT_SECS[tech]
    if scene is not None:
        secs = len(scene[0][1]) / rate - 0.0005
    label = {"lte": "4G EARFCN %d PCI %d", "gsm": "2G ARFCN %d BSIC %d", "umts": "3G UARFCN %d PSC %d",
             "nr": "5G NR-ARFCN %d PCI %d"}[tech] % (num, ident)
    C.info("target %s at %.3f MHz, %s array, spacing %.1f cm, %s" % (label, freq / 1e6, geom, spacing * 100,
                                                                     args.method.upper()))

    radio = None
    out_csv = os.path.join(C.field_dir(), "array_df.csv")
    if args.control:
        A.set_state(fresh=True, tool="df", step="starting", text="starting blades B and C...", target=label)
    try:
        if args.sim:
            radio = A.SimRadio(freq, rate, scene, lags=(0, 0, 2345, 2345), geom=geom, spacing=spacing).start()
        else:
            radio = A.open_radio(args, roles, freq, rate)
        cal = calibrate(args, radio, rate, freq)
        if cal is None:
            return 1
        os.makedirs(C.field_dir(), exist_ok=True)
        new = not os.path.exists(out_csv)
        fh = open(out_csv, "a", newline="")
        wr = csv.writer(fh)
        if new:
            wr.writerow(["utc", "target", "mhz", "instance", "bearing_deg", "confidence", "second_deg", "second_db",
                         "bursts", "method", "geometry", "spacing_m"])
        hist = {}
        n_read = 0
        t_cal = time.time()
        C.info("bearings every %.2f s of air (Ctrl-C to stop)" % secs)
        while True:
            if args.control and A.take_go("recal") is not None:
                cal = calibrate(args, radio, rate, freq) or cal       # same streams: no restart, no retune
                hist.clear()
                t_cal = time.time()
            errs = radio.errors()
            if errs:
                raise RuntimeError("the stream stopped (%s) - the calibration is lost, run again" % "; ".join(errs))
            res = A.df_once(radio, cal, tech, ident, freq, rate, secs, pos, geom, args.method)
            n_read += 1
            stamp = C.now_stamp()
            live = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "target": label, "tech": tech,
                    "freq_mhz": freq / 1e6, "geometry": geom, "spacing_m": spacing, "method": args.method,
                    "cal_age_s": round(time.time() - t_cal), "gaps": radio.gaps(), "instances": []}
            if not res:
                hist.clear()
                print("  %s  %s: not seen in this reading" % (stamp, label))
            for r in res or []:
                h = hist.setdefault(r["label"], deque(maxlen=max(1, args.average)))
                h.append(r["R"])
                b = A.bearing(sum(h), pos, lam, geom, args.method)
                clone = " <- SAME identity from another place (possible fake / clone)" if r["inst"] > 1 else ""
                print("  %s  %-8s bearing %6.1f deg  confidence %3.0f%%  %3d bursts%s%s" % (
                    stamp, r["label"], b["bearing"], b["confidence"] * 100, r["bursts"],
                    ("  (also %.0f deg at %.0f dB)" % (b["second"], b["second_db"]))
                    if b["second"] is not None and b["second_db"] > -6 else "", clone))
                wr.writerow([live["utc"], label, "%.3f" % (freq / 1e6), r["label"], "%.1f" % b["bearing"],
                             "%.2f" % b["confidence"], "" if b["second"] is None else "%.1f" % b["second"],
                             "" if b["second_db"] is None else "%.1f" % b["second_db"], r["bursts"], args.method,
                             geom, spacing])
                live["instances"].append({k: v for k, v in b.items()} | {"label": r["label"], "bursts": r["bursts"]})
            fh.flush()
            A.write_live(live)
            if args.control and n_read == 1:
                A.set_state(step="running", text="Recalibrate = cables onto the splitter and back, without stopping. "
                            "A new frequency or gain = Stop and Start again.", choices=[], needs_a=False)
            if args.readings and n_read >= args.readings:
                break
    except KeyboardInterrupt:
        print()
    except RuntimeError as e:
        C.warn(str(e))
        if args.control:
            A.set_state(step="error", text=str(e), choices=[], needs_a=False)
        return 1
    finally:
        if radio:
            radio.close()
    C.info("bearings saved to %s" % out_csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())

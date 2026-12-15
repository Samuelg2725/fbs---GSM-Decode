#!/usr/bin/env python3
"""Check the 3-blade array before using it: clocks shared, channels steady, cables healthy. PASS / FAIL per check.

Set-up for the check: the 4 array cables on the splitter's 4 outputs (NOT on the antennas), channel k on port k
(B-RX1 -> 1, B-RX2 -> 2, C-RX1 -> 3, C-RX2 -> 4), blade A TX1 into the splitter input. Nothing goes on air: A's TX
runs at its lowest level into the splitter only.

    python3 df/array/check.py --sim                                   # try it without hardware
    python3 df/array/check.py --a SERIAL_A --b SERIAL_B --c SERIAL_C --save   # first time: name the blades
    python3 df/array/check.py --mhz 1842.5                            # then: check at a frequency you will use
    python3 df/array/check.py --mhz 1842.5 --splitter                 # once per band: measure the splitter's ports

Checks (relative to B-RX1):
  clock lock      phase drift < 0.05 Hz  (no shared clock -> 100s of Hz: the U.FL lead is missing / loose)
  phase jitter    < 2 deg RMS within a capture
  coherence       > 0.9 (same signal on every channel)
  signal/noise    > 15 dB (else --tx-above-min 10)
  level spread    < 6 dB between channels (bad cable / connector)
  clipping        none (else lower --gain)
  B / C pairs     each blade's RX1 and RX2 sample together
  repeats         phase and delay hold still over --repeat captures (< 2 deg, < 1 ns)
The report is saved to ~/field/array_check_last.json.

--splitter: the splitter's 4 ports are not perfectly equal (up to ~4 deg). You move the 4 cables round the ports 4
times when asked; each port's own phase and level are worked out and saved (~/field/splitter.json, per frequency, use
within 60 MHz) and taken out of every calibration after that. Do it once per band you use.
"""
import argparse
import json
import math
import os
import sys
import time

if __name__ == "__main__":       # run as a file (python3 df/array/check.py): import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.common as C
import df.array as A

PORTS = "B-RX1 -> port %d, B-RX2 -> port %d, C-RX1 -> port %d, C-RX2 -> port %d"


def run_splitter(args, radio, rate, freq):
    rots = []
    for r in range(4):
        m = PORTS % tuple((k + r) % 4 + 1 for k in range(4))
        A.ask(args, "Splitter test %d of 4 - cables on the splitter like this: %s. Blade A TX1 stays in the input."
              % (r + 1, m), step="rot%d" % (r + 1), needs_a=True, rot=r + 1)
        if args.sim:
            radio.rot = r
        meas, _clip, rows = A.cal_step(args, radio, rate, use_splitter=False)
        if not all(x[3] for x in rows if x[0] in ("coherence", "signal/noise", "clock lock (drift)")):
            A.print_rows(rows)
            raise RuntimeError("the array check fails - fix that before measuring the splitter")
        rots.append(meas)
    ph, g, resid = A.solve_splitter(rots)
    print()
    C.heading("Splitter ports at %.0f MHz" % (freq / 1e6))
    for p in range(4):
        print("  port %d   phase %+6.2f deg   level %+5.2f dB" % (p + 1, math.degrees(ph[p]), g[p]))
    ok = resid < 1.0
    print("  fit: %.2f deg %s" % (resid, C.c("good", "green") if ok else C.c("POOR - a cable moved / loose? repeat",
                                                                          "red")))
    if ok:
        A.save_splitter(freq, ph, g, resid)
        C.info("saved to %s - taken out of every calibration near %.0f MHz from now on"
               % (A.splitter_path(), freq / 1e6))
    A.ask(args, "Splitter test done%s. Put the cables back as normal: %s." % ("" if ok else " (NOT saved)",
                                                                              PORTS % (1, 2, 3, 4)),
          step="done", splitter_ok=ok, ports=[{"port": p + 1, "phase_deg": math.degrees(ph[p]), "gain_db": g[p]}
                                              for p in range(4)], fit_deg=resid)
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], epilog=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    A.add_common_args(ap)
    ap.add_argument("--repeat", type=int, default=5, help="captures to take (default 5)")
    ap.add_argument("--every", type=float, default=2.0, help="seconds between captures (default 2)")
    ap.add_argument("--rate", type=float, default=7.68, help="sample rate Msps (default 7.68)")
    ap.add_argument("--splitter", action="store_true", help="measure the splitter's 4 ports (4 cable moves)")
    args = ap.parse_args()

    C.heading("3-blade array " + ("splitter test" if args.splitter else "check"))
    if args.control:
        A.set_state(fresh=True, tool="splitter" if args.splitter else "check", step="starting",
                    text="starting blades B and C...")
    roles, _cfg = A.setup(args)
    _tech, _num, _ident, freq = A.resolve_target(args)
    freq = freq or 1842.5e6
    rate = args.rate * 1e6
    radio = None
    reps = []
    clip = None
    try:
        radio = A.open_radio(args, roles, freq, rate)
        if args.splitter:
            return run_splitter(args, radio, rate, freq)
        A.ask(args, "Put the 4 array cables on the splitter: %s, and blade A TX1 into the splitter's input. "
                    "Antennas OFF." % (PORTS % (1, 2, 3, 4)), step="splitter", needs_a=True)
        for i in range(max(1, args.repeat)):
            if i:
                time.sleep(0 if args.sim else args.every)
            C.info("capture %d of %d" % (i + 1, args.repeat))
            meas, clip, _rows = A.cal_step(args, radio, rate)
            reps.append(meas)
            errs = radio.errors()
            if errs:
                raise RuntimeError("; ".join(errs))
    except KeyboardInterrupt:
        print()
    except RuntimeError as e:
        C.warn("stopped: %s" % e)
        if args.control:
            A.set_state(step="error", text=str(e), choices=[], needs_a=False)
    finally:
        gaps = radio.gaps() if radio else 0
        if radio:
            radio.close()
    if not reps:
        return 1
    print()
    C.heading("Result")
    rows = A.judge(reps[-1], repeats=reps, clip=clip)
    if gaps:
        rows.append(("no dropped samples", "all", "%d gaps" % gaps, False,
                     "USB could not keep up: blue USB 3 ports, one blade per port, short cables"))
    ok = A.print_rows(rows)
    print()
    print(C.c("ARRAY OK - ready for df/array/bearings.py" if ok else "ARRAY NOT READY - fix the FAIL lines above",
              "green" if ok else "red"))
    rep = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "ok": ok, "freq_hz": freq, "rate": rate,
           "gain_db": args.gain, "clock": args.clock, "roles": roles, "sim": args.sim,
           "checks": [{"check": r[0], "chan": r[1], "value": r[2], "ok": bool(r[3]), "why": r[4]} for r in rows],
           "captures": [[{k: v for k, v in m.items()} for m in r] for r in reps]}
    try:
        path = os.path.join(C.field_dir(), "array_check_last.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(rep, f, indent=1, default=float)
        C.info("report: %s" % path)
    except OSError:
        pass
    if args.control:
        A.set_state(step="done", text="ARRAY OK - ready for bearings" if ok else "ARRAY NOT READY - see the FAIL "
                    "lines", choices=[], needs_a=False, ok=ok, checks=rep["checks"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

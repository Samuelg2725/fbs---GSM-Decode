#!/usr/bin/env python3
"""Check the 3-blade array before using it: clocks shared, channels steady, cables healthy. PASS / FAIL per check.

Set-up for the check: the 4 array cables on the splitter's 4 outputs (NOT on the antennas), blade A TX1 into the
splitter input. Nothing is transmitted on air: A's TX runs at its lowest level into the splitter only.

    python3 array_check.py --sim                                   # try it without hardware
    python3 array_check.py --a SERIAL_A --b SERIAL_B --c SERIAL_C --save   # first time: name the blades
    python3 array_check.py --mhz 1842.5                            # then: check at a frequency you will use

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
"""
import argparse
import json
import os
import sys
import time

import common as C
import df_array as A


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], epilog=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    A.add_common_args(ap)
    ap.add_argument("--repeat", type=int, default=5, help="captures to take (default 5)")
    ap.add_argument("--every", type=float, default=2.0, help="seconds between captures (default 2)")
    ap.add_argument("--rate", type=float, default=7.68, help="sample rate Msps (default 7.68)")
    args = ap.parse_args()

    C.heading("3-blade array check")
    roles, _cfg = A.setup(args)
    _tech, _num, _ident, freq = A.resolve_target(args)
    freq = freq or 1842.5e6
    rate = args.rate * 1e6
    A.ask(args, "Put the 4 array cables on the splitter's 4 outputs (B-RX1, B-RX2, C-RX1, C-RX2 - any order),\n"
                "    and blade A TX1 into the splitter's input. Antennas OFF.")
    radio = None
    reps = []
    clip = None
    try:
        radio = A.open_radio(args, roles, freq, rate)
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
    print(C.c("ARRAY OK - ready for array_df.py" if ok else "ARRAY NOT READY - fix the FAIL lines above",
              "green" if ok else "red"))
    rep = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "ok": ok, "freq_hz": freq, "rate": rate,
           "gain_db": args.gain, "clock": args.clock, "roles": roles, "sim": args.sim,
           "checks": [{"check": r[0], "chan": r[1], "value": r[2], "ok": bool(r[3])} for r in rows],
           "captures": [[{k: v for k, v in m.items()} for m in r] for r in reps]}
    try:
        path = os.path.join(C.field_dir(), "array_check_last.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(rep, f, indent=1, default=float)
        C.info("report: %s" % path)
    except OSError:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

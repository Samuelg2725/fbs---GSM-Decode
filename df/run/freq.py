"""Plain frequency DF (no target gate): the original two-antenna loop."""
import math
import os
import time

import numpy as np

import core.common as C
import lte.decode as L
from df.bearing import _dial, bearing
from df.cal import _apply_cal
from df.consts import C_LIGHT, RATE
from df.dsp import _channel_only
from df.run.target import resolve_target


def run(args):
    freq_mhz, target = resolve_target(args)
    if not freq_mhz:
        C.warn("give a target: --mhz, --earfcn (4G), --arfcn (2G), --nr-arfcn / --gscn (5G), or --selftest")
        return 2
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.1f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    C.info("DF on %s%.1f MHz (lambda %.0f mm, spacing %.0f mm), %s. Ctrl-C to stop."
           % (target + " - " if target else "", freq_mhz, lam * 1000, args.spacing * 1000,
              "calibration (point at a known bearing)" if args.cal is not None else "bearing"))
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli per capture (slower)" % e)
        L.RADIO[0] = None
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    # the zero offset ("zero here" in the dashboard) saved for this channel
    if args.arfcn is not None:
        _apply_cal(args, "gsm:%d" % args.arfcn)
    elif args.nr_arfcn is not None:
        _apply_cal(args, "nr:%d" % args.nr_arfcn)
    elif args.earfcn is not None:
        _apply_cal(args, "lte:%d" % args.earfcn)
    # a GSM carrier is only 200 kHz wide: keep just that channel, so the 2G neighbours either side (inside the
    # 2 Msps capture) cannot pull the bearing. 5G/LTE keep the whole capture (their carrier is wider than it).
    keep_hz = 100e3 if args.arfcn is not None else None
    if keep_hz:
        C.info("2G: bearing from this 200 kHz channel only (neighbouring ARFCNs filtered out)")
    cals = []
    try:
        while True:
            raw = L.capture_raw(freq_hz, RATE, args.secs, args.gain, True, args.gain)
            if raw is None:
                time.sleep(0.2)
                continue
            x1 = L._to_iq(raw, 0)
            x2 = L._to_iq(raw, 2)
            if keep_hz:
                x1, x2 = _channel_only(x1, RATE, keep_hz), _channel_only(x2, RATE, keep_hz)
            br, coh, dphi = bearing(x1, x2, args.spacing, freq_hz, args.cal_phase)
            stamp = C.now_stamp()
            if args.cal is not None:
                # calibrating: the source is at known bearing args.cal; the offset is the measured dphi minus
                # the dphi that bearing would give, so store raw dphi corrected for the known angle
                want = 2 * math.pi * args.spacing * math.sin(math.radians(args.cal)) / lam
                off = (dphi + args.cal_phase) - want
                off = (off + math.pi) % (2 * math.pi) - math.pi
                cals.append(off)
                C.status("  calibrating at %+.0f deg: cable offset %.3f rad  (coh %.2f)  n=%d"
                         % (args.cal, float(np.mean(cals)), coh, len(cals)))
            else:
                bar = _dial(br)
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                C.status("  %s  %s%.1f MHz  bearing %s %s  confidence %.2f"
                         % (stamp, target + "  " if target else "", freq_mhz,
                            C.c("%+5.1f deg" % br, col + "+bold"), bar, coh))
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), target.replace(",", " "), freq_mhz,
                                                               br, coh, dphi))
                    csv.flush()
    except KeyboardInterrupt:
        C.clear_status()
        if args.cal is not None and cals:
            print("\ncable phase offset = %.4f rad  (median of %d)  - pass it back as  --cal-phase %.4f"
                  % (float(np.median(cals)), len(cals), float(np.median(cals))))
    finally:
        C.ignore_ctrl_c()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:
                pass
            L.RADIO[0] = None
        if csv:
            csv.close()
    return 0

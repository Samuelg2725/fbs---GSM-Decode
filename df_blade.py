#!/usr/bin/env python3
"""Direction finding (DF) on the BladeRF 2.0 micro's two coherent receive channels.

A new, separate tool - it does not change any of the decoding tools. It holds ONE target frequency (found
first by the decoders: an EARFCN, an ARFCN or a Wi-Fi channel) and compares the same signal arriving at two
antennas on RX1 and RX2. The phase difference between them gives a BEARING to the transmitter (an angle), with
a confidence number. It does not give a position: cross bearings from two places, or move (the drone), to
pinpoint. Build/test it now; calibrate it when the antenna rig exists.

    sudo python3 df_blade.py --mhz 2437 --spacing 0.06 --mac 30:67:a1:a5:46:90   # a Wi-Fi AP (ties MAC to bearing)
    sudo python3 df_blade.py --earfcn 1617 --spacing 0.19      # a 4G cell found by lte_decode.py
    sudo python3 df_blade.py --arfcn 13 --spacing 0.16         # a 2G cell found by gsm_arfcn_fast.py
    sudo python3 df_blade.py --nr-arfcn 628032 --spacing 0.04  # a 5G cell found by nr_decode.py
    sudo python3 df_blade.py --mhz 942.6 --spacing 0.16 --cal 0 # point at a known source to find the cable offset
    python3 df_blade.py --selftest                              # no radio: checks the maths

Direction-find whatever the decoders found: give a Wi-Fi AP's MAC (with its --mhz), or a cell by its channel
number (--earfcn 4G, --arfcn 2G, --nr-arfcn / --gscn 5G). Every bearing in the CSV is tagged with what it is.

Antennas:
  * two matched antennas, one on RX1 and one on RX2, the SAME length of the SAME cable to each (any difference
    in cable length is a fixed phase offset - measure it once with --cal and pass it back with --cal-phase).
  * spacing must be <= half a wavelength at the target, or the bearing is ambiguous. The tool warns if it is not.
    Half wavelengths: 800 MHz ~19 cm, 1800 MHz ~8 cm, 2600 MHz ~5.8 cm, 2.4 GHz ~6.2 cm, 5 GHz ~3 cm.

One baseline (two antennas) cannot tell front from back, nor left+angle from right+angle: you get the angle off
the line between the antennas, mirrored. Moving, or a third antenna, resolves it. That is expected.
"""
import argparse
import math
import os
import sys
import time

import numpy as np

import common as C
import lte_decode as L

C_LIGHT = 299792458.0
RATE = 2e6                   # 2 Msps is plenty: we only need the carrier's phase, not to decode it


def gsm_arfcn_to_mhz(n):
    """GSM downlink centre of an ARFCN (900 and DCS 1800), in MHz, or None."""
    if 1 <= n <= 124:
        return 935.0 + 0.2 * n                       # P-GSM 900: 935.2 - 959.8
    if 975 <= n <= 1023:
        return 935.0 + 0.2 * (n - 1024)              # E-GSM 900: 925.2 - 934.8
    if 512 <= n <= 885:
        return 1805.2 + 0.2 * (n - 512)              # DCS 1800: 1805.2 - 1879.8
    return None


def gscn_to_mhz(g):
    """5G synchronisation raster (TS 38.104): GSCN -> SSB centre frequency in MHz."""
    if g < 7499:
        nn, m = (g + 1) // 3, (g + 1) % 3 * 2 + 1
        return (nn * 1200e3 + m * 50e3) / 1e6
    return 3000.0 + (g - 7499) * 1.44


def nr_arfcn_to_mhz(a):
    """5G global frequency raster (TS 38.104): NR-ARFCN -> frequency in MHz (as in the neighbour lists)."""
    if a < 600000:
        return a * 5 / 1000.0
    return 3000.0 + (a - 600000) * 15 / 1000.0


def resolve_target(args):
    """Work out the frequency to direction-find, and a label saying WHAT it is, from whichever identity was
    given (a Wi-Fi AP's MAC needs --mhz too; a cell is given by its channel number). -> (freq_mhz, label)."""
    label_bits = []
    freq_mhz = args.mhz
    if args.earfcn is not None:
        freq_mhz = L.earfcn_to_mhz(args.earfcn)
        label_bits.append("LTE EARFCN %d" % args.earfcn)
    elif args.arfcn is not None:
        freq_mhz = gsm_arfcn_to_mhz(args.arfcn)
        label_bits.append("GSM ARFCN %d" % args.arfcn)
    elif args.nr_arfcn is not None:
        freq_mhz = nr_arfcn_to_mhz(args.nr_arfcn)
        label_bits.append("5G NR-ARFCN %d" % args.nr_arfcn)
    elif args.gscn is not None:
        freq_mhz = gscn_to_mhz(args.gscn)
        label_bits.append("5G GSCN %d" % args.gscn)
    if args.mac:
        label_bits.insert(0, "AP %s" % args.mac)
    if args.label:
        label_bits.append(args.label)
    return freq_mhz, " ".join(label_bits)


def bearing(x1, x2, spacing_m, freq_hz, cal_phase=0.0):
    """Phase difference between two coherent channels -> (bearing_deg, confidence 0..1, dphi_rad).
    bearing is the angle off the array boresight (0 = broadside, +/-90 = end-fire), mirrored left/right."""
    n = min(len(x1), len(x2))
    x1, x2 = x1[:n], x2[:n]
    # cross-correlation: angle of mean(conj(x1)*x2) is the average phase of x2 relative to x1, weighted by power
    cross = np.vdot(x1, x2) / n                      # conj(x1) . x2 / n
    p = (np.vdot(x1, x1).real * np.vdot(x2, x2).real) ** 0.5 / n
    coh = abs(cross) / p if p > 0 else 0.0           # coherence 0..1: how steady the phase is = confidence
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    lam = C_LIGHT / freq_hz
    s = dphi * lam / (2 * math.pi * spacing_m)       # sin(theta)
    if s > 1:
        s = 1.0
    elif s < -1:
        s = -1.0
    return math.degrees(math.asin(s)), float(coh), dphi


def _synth(angle_deg, spacing_m, freq_hz, n=200000, snr_db=20.0, cable_phase=0.0, seed=0):
    """Two channels of a test signal arriving at a known angle, for --selftest (no radio)."""
    rng = np.random.default_rng(seed)
    lam = C_LIGHT / freq_hz
    dphi = 2 * math.pi * spacing_m * math.sin(math.radians(angle_deg)) / lam + cable_phase
    base = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64)   # unknown modulation
    noise = 10 ** (-snr_db / 20.0)
    x1 = base + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    x2 = base * np.exp(1j * dphi) + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return x1.astype(np.complex64), x2.astype(np.complex64)


def selftest():
    ok = True
    for freq, sp in ((942.6e6, 0.16), (2437e6, 0.06), (1800e6, 0.08)):
        lam = C_LIGHT / freq
        for ang in (-60, -30, 0, 25, 55):
            x1, x2 = _synth(ang, sp, freq, cable_phase=0.3, seed=ang + int(freq))
            # the cable offset must be calibrated out first (here we know it is 0.3 rad)
            got, coh, _ = bearing(x1, x2, sp, freq, cal_phase=0.3)
            err = abs(got - ang)
            good = err < 3.0 and coh > 0.9
            ok = ok and good
            print("  %6.0f MHz  spacing %.0f mm (lam/2=%.0f mm)  true %+3d deg -> %+6.1f deg  coh %.2f  %s"
                  % (freq / 1e6, sp * 1000, lam / 2 * 1000, ang, got, coh, "ok" if good else "FAIL"))
    # spacing too wide -> ambiguous, should warn (sin out of range folds); just show it
    print("ambiguity check: at 2600 MHz a 16 cm spacing is > lam/2 (%.0f mm) - bearings there are not unique"
          % (C_LIGHT / 2600e6 / 2 * 1000))
    print("\nself-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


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
    cals = []
    try:
        while True:
            raw = L.capture_raw(freq_hz, RATE, args.secs, args.gain, True, args.gain)
            if raw is None:
                time.sleep(0.2)
                continue
            x1 = L._to_iq(raw, 0)
            x2 = L._to_iq(raw, 2)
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


def _dial(deg):
    """A little text bearing bar from -90 to +90."""
    width = 21
    i = int(round((deg + 90) / 180.0 * (width - 1)))
    i = max(0, min(width - 1, i))
    return "[" + "-" * i + "|" + "-" * (width - 1 - i) + "]"


def main():
    ap = argparse.ArgumentParser(description="Direction finding on the BladeRF's two coherent RX channels.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--mhz", type=float, default=None, help="target frequency in MHz")
    ap.add_argument("--earfcn", type=int, default=None, help="4G LTE cell by EARFCN (instead of --mhz)")
    ap.add_argument("--arfcn", type=int, default=None, help="2G GSM cell by ARFCN")
    ap.add_argument("--nr-arfcn", dest="nr_arfcn", type=int, default=None,
                    help="5G NR cell by NR-ARFCN (as the neighbour lists give it)")
    ap.add_argument("--gscn", type=int, default=None, help="5G NR cell by GSCN (alternative to --nr-arfcn)")
    ap.add_argument("--mac", default=None, help="label the bearing with the Wi-Fi access point's MAC (use with --mhz)")
    ap.add_argument("--label", default=None, help="free-text label recorded with every bearing")
    ap.add_argument("--spacing", type=float, default=0.06, help="antenna spacing in metres (default 0.06)")
    ap.add_argument("--gain", type=float, default=40.0, help="RX gain for both channels (default 40)")
    ap.add_argument("--secs", type=float, default=0.1, help="capture length per bearing in s (default 0.1)")
    ap.add_argument("--cal-phase", type=float, default=0.0,
                    help="known cable phase offset in radians (from a --cal run)")
    ap.add_argument("--cal", type=float, default=None, metavar="DEG",
                    help="calibrate: point the array at a source of known bearing DEG and read the offset")
    ap.add_argument("--csv", default="~/field/df.csv", help="append bearings to this CSV (default ~/field/df.csv)")
    ap.add_argument("--selftest", action="store_true", help="check the maths with a synthetic signal, no radio")
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    if args.selftest:
        return selftest()
    C.stop_on_first_ctrl_c()
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

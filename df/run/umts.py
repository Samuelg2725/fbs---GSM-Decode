"""3G PSC-gated DF loop."""
import math
import os
import time

import numpy as np

import core.common as C
import lte.decode as L
from df.bearing import _dial
from df.cal import _apply_cal
from df.consts import C_LIGHT
from df.gate.umts import _umts_bursts
from df.output import _cell_bursts_writer, _print_stats, _write_umts_bursts


def run_umts_gated(args):
    """PSC-gated 3G DF: a bearing to ONE cell (by primary scrambling code) on its UARFCN, from its own pilot."""
    import umts.phy as U
    freq_mhz = U.uarfcn_mhz(args.uarfcn)
    if freq_mhz is None:
        C.warn("UARFCN %d is not a 3G downlink channel" % args.uarfcn)
        return 2
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    psc = args.psc
    rate = U.FS
    _apply_cal(args, "umts:%d" % args.uarfcn)
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    label = "3G UARFCN %d PSC %d" % (args.uarfcn, psc)
    C.info("PSC-gated 3G DF: bearing to %s (%.1f MHz) from its own pilot only. Ctrl-C to stop." % (label, freq_mhz))
    U.all_primary_codes()
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli (slower)" % e)
        L.RADIO[0] = None
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    bursts_fh = _cell_bursts_writer(args)
    from collections import deque
    hist = deque(maxlen=max(1, args.average))
    secs = max(args.secs, 0.05)                      # at least 4 whole frames
    timing = getattr(args, "timing", False)
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    try:
        while True:
            t_cap = time.perf_counter()
            raw = L.capture_raw(freq_hz, rate, secs, args.gain, True, args.gain)
            t_cap = time.perf_counter() - t_cap
            t_first = L.CAPTURE_T[0]
            if raw is None:
                time.sleep(0.2)
                continue
            x1 = L._to_iq(raw, 0)
            x2 = L._to_iq(raw, 2)
            stats["readings"] += 1
            t_bear = time.perf_counter()
            peak = float(np.max(np.abs(raw))) / 2048.0 if raw.size else 0.0
            if peak >= 0.95 and args.gain > 0:
                args.gain = max(0.0, args.gain - 6)
                C.info("  clipping - gain down to %g dB" % args.gain)
            elif 0 < peak < 0.08 and args.gain < 60:
                args.gain = min(60.0, args.gain + 6)
                C.info("  weak - gain up to %g dB" % args.gain)
            bs = _umts_bursts(x1, x2, psc, rate, args.spacing, lam, args.cal_phase)
            C.clear_status()
            insts = sorted({b["inst"] for b in bs})
            if not bs:
                stats["notseen"] += 1
                hist.clear()
                C.status("  %s  %s: this PSC not heard in %.0f ms" % (C.now_stamp(), label, secs * 1e3))
            else:
                stats["acquired"] = 1
                if len(insts) > 1:
                    stats["clone"] += 1
                    for i in insts:
                        b_i = [b for b in bs if b["inst"] == i]
                        sc = sum(b["cross"] for b in b_i)
                        dp = (math.atan2(sc.imag, sc.real) - args.cal_phase + math.pi) % (2 * math.pi) - math.pi
                        br_i = math.degrees(math.asin(max(-1.0, min(1.0, dp * lam / (2 * math.pi * args.spacing)))))
                        C.warn("  %s  %s: transmitter #%d at %+.1f deg (%d frames) - TWO cells with this PSC: "
                               "possible clone" % (C.now_stamp(), label, i, br_i, len(b_i)))
                main = [b for b in bs if b["inst"] == insts[0]]
                hist.append((sum(b["cross"] for b in main), sum(b["p1"] for b in main), sum(b["p2"] for b in main)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                r = abs(sc) / mags
                jit = math.degrees((max(0.0, -2.0 * math.log(max(r, 1e-6)))) ** 0.5)
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d frames, pilot SNR %.0f dB]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, len(main),
                         float(np.median([b["snr"] for b in main])),
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                try:
                    _write_umts_bursts(bursts_fh, args.uarfcn, psc, bs, t_first, rate)
                except Exception as e:               # noqa: BLE001
                    C.warn("  could not write the per-frame rows: %s" % e)
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
            if timing:
                t_bear = time.perf_counter() - t_bear
                C.info("  timing: capture %.0f ms + bearing %.0f ms = %.0f ms/reading (chunk %.0f ms at %.2f Msps)"
                       % (t_cap * 1e3, t_bear * 1e3, (t_cap + t_bear) * 1e3, secs * 1e3, rate / 1e6))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
        _print_stats(stats)
    finally:
        C.ignore_ctrl_c()
        if bursts_fh is not None:
            bursts_fh.close()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:                        # noqa: BLE001
                pass
            L.RADIO[0] = None
        if csv:
            csv.close()
    return 0

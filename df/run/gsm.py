"""2G BSIC-gated DF loops: capture-by-capture and continuous stream."""
import math
import os
import time

import numpy as np

import core.common as C
import lte.decode as L
from df.bearing import _dial
from df.cal import _apply_cal
from df.channels import gsm_arfcn_to_mhz
from df.consts import C_LIGHT, GSM_FRAME, GSM_FS, GSM_SPS
from df.gate.gsm import _GSM_TPL, _GsmTracker, _gsm_bursts
from df.output import _cell_bursts_writer, _print_stats, _write_gsm_bursts


def run_gsm_gated(args):
    """BSIC-gated 2G DF: a bearing to ONE BTS (by BSIC) on its BCCH ARFCN, from its own sync (SCH) and frequency
    correction (FCCH) bursts only - and two BTSs with the same BSIC at different timings flagged."""
    freq_mhz = gsm_arfcn_to_mhz(args.arfcn)
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    bsic = args.bsic
    _apply_cal(args, "gsm:%d" % args.arfcn)
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    label = "GSM ARFCN %d BSIC %d" % (args.arfcn, bsic)
    C.info("BSIC-gated 2G DF: bearing to %s (%.1f MHz) from its own SCH + FCCH bursts only. Ctrl-C to stop."
           % (label, freq_mhz))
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
    secs = max(args.secs, 0.25)                      # SCH comes 5 times a 235 ms multiframe: catch at least 4
    timing = getattr(args, "timing", False)
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    try:
        while True:
            t_cap = time.perf_counter()
            raw = L.capture_raw(freq_hz, GSM_FS, secs, args.gain, True, args.gain)
            t_cap = time.perf_counter() - t_cap
            t_first = L.CAPTURE_T[0]
            if raw is None:
                time.sleep(0.2)
                continue
            x1 = L._to_iq(raw, 0).astype(np.complex128)
            x2 = L._to_iq(raw, 2).astype(np.complex128)
            stats["readings"] += 1
            t_bear = time.perf_counter()
            bs, others = _gsm_bursts(x1, x2, bsic, args.spacing, lam, args.cal_phase)
            C.clear_status()
            main = [b for b in bs if b.get("inst", 1) == 1]
            if not main:
                stats["notseen"] += 1
                hist.clear()
                seen = ", ".join("BSIC %d" % k for k in sorted(others)) or "no sync burst decoded"
                C.status("  %s  %s: not seen (on this ARFCN: %s; freq error %+.0f Hz from FCCH, searched +-6 kHz)"
                         % (C.now_stamp(), label, seen, _GSM_TPL.get("cfo", 0.0)))
            else:
                stats["acquired"] = max(stats["acquired"], 1)
                hist.append((sum(b["cross"] for b in main), sum(b["p1"] for b in main), sum(b["p2"] for b in main)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                jit = math.degrees((max(0.0, -2.0 * math.log(max(abs(sc) / mags, 1e-6)))) ** 0.5)
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                nsch = sum(1 for b in main if b["kind"] == "SCH")
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d SCH + %d FCCH bursts, freq error %+.0f Hz%s]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, nsch,
                         len(main) - nsch, _GSM_TPL.get("cfo", 0.0),
                         " by search" if _GSM_TPL.get("cfo_src") == "search" else "",
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                if any(b.get("inst", 1) > 1 for b in bs):
                    stats["clone"] += 1
                    C.warn("  BSIC %d heard at TWO different frame timings on ARFCN %d - two transmitters claiming "
                           "to be this cell (possible fake BTS)" % (bsic, args.arfcn))
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
            try:
                _write_gsm_bursts(bursts_fh, args.arfcn, bsic, bs, t_first)
            except Exception as e:                   # noqa: BLE001
                C.warn("  could not write the per-burst rows: %s" % e)
            if timing:
                t_bear = time.perf_counter() - t_bear
                C.info("  timing: capture %.0f ms + acquire 0 ms + bearing %.0f ms = %.0f ms/reading "
                       "(chunk %.0f ms at %.2f Msps)" % (t_cap * 1e3, t_bear * 1e3, (t_cap + t_bear) * 1e3,
                                                        secs * 1e3, GSM_FS / 1e6))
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
            except Exception:
                pass
            L.RADIO[0] = None
        if csv:
            csv.close()
    return 0



def run_gsm_stream(args, stream=None, max_s=None):
    """Continuous BSIC-gated 2G DF. The radio never stops: it streams both antennas into a rolling buffer
    (--buffer s). The cell is found once in the newest 0.3 s (the full search, ~0.5 s of CPU), then FOLLOWED:
    every later SCH (and the FCCH before it) is at a known sample, so only those windows are read, decoded and
    turned into a bearing - every sync burst of the cell, not 1 in 3. It searches again when the cell is lost
    (5 misses in a row), when another BSIC shows up where it should be, and every --reacquire s anyway (that
    full search is what spots a second transmitter with the same BSIC at another timing).
    Returns None if the stream cannot start (the caller falls back to record-decode-repeat)."""
    import sdr.iq_stream as Q
    from collections import deque
    freq_mhz = gsm_arfcn_to_mhz(args.arfcn)
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    bsic = args.bsic
    if stream is None:
        _apply_cal(args, "gsm:%d" % args.arfcn)
    label = "GSM ARFCN %d BSIC %d" % (args.arfcn, bsic)
    own = stream is None
    if own:
        try:
            stream = Q.open_stream(freq_hz, GSM_FS, args.gain, args.gain, buffer_s=args.buffer)
        except Exception as e:                       # noqa: BLE001
            C.warn("continuous stream could not start: %s" % e)
            return None
    ring, rate = stream.ring, GSM_FS
    C.info("BSIC-gated 2G DF (continuous): bearing to %s (%.1f MHz) from every one of its SCH + FCCH bursts. "
           "Ctrl-C to stop." % (label, freq_mhz))
    C.info("  streaming %.2f Msps x 2 antennas into a %.1f s buffer; found once, then followed burst by burst"
           % (rate / 1e6, stream.buffer_s))
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    bursts_fh = _cell_bursts_writer(args)
    hist = deque(maxlen=max(1, args.average))
    report_s = 0.5
    reacq_s = float(getattr(args, "reacquire", 10.0) or 10.0)
    acq_n = int(0.3 * rate)
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    trk = None
    last_acq = 0.0
    start_head = ring.head
    pending = []                                     # bursts since the last report
    delays, proc_ms = deque(maxlen=200), deque(maxlen=200)
    slots_seen, skipped = 0, 0
    counts = {"ok": 0, "timing": 0, "miss": 0, "other": 0, "lost": 0}
    acq_ms = 0.0
    t_report = t_stat = time.time()
    t_end = None if max_s is None else time.time() + max_s
    total_bursts = 0
    all_bursts = [] if max_s is not None else None
    try:
        while t_end is None or time.time() < t_end:
            if stream.error:
                C.warn("stream stopped: %s" % stream.error)
                break
            busy = False
            if trk is None or time.time() - last_acq >= reacq_s:
                if ring.head - start_head < acq_n:
                    time.sleep(0.01)
                    continue
                a = ring.head - acq_n
                raw = ring.read(a, a + acq_n)
                if raw is None:
                    continue
                t_a = time.perf_counter()
                x1 = (raw[:, 0].astype(np.float64) + 1j * raw[:, 1]) / 2048.0
                x2 = (raw[:, 2].astype(np.float64) + 1j * raw[:, 3]) / 2048.0
                dc = (np.mean(x1), np.mean(x2))
                bs, others = _gsm_bursts(x1, x2, bsic, args.spacing, lam, args.cal_phase)
                acq_ms = (time.perf_counter() - t_a) * 1e3
                last_acq = time.time()
                busy = True
                main = [b for b in bs if b.get("inst", 1) == 1]
                if any(b.get("inst", 1) > 1 for b in bs):
                    stats["clone"] += 1
                    C.warn("  BSIC %d heard at TWO different frame timings on ARFCN %d - two transmitters claiming "
                           "to be this cell (possible fake BTS)" % (bsic, args.arfcn))
                sch = sorted(a + b["t"] for b in main if b["kind"] == "SCH")
                if not sch:
                    stats["notseen"] += 1
                    trk = None
                    seen = ", ".join("BSIC %d" % k for k in sorted(others)) or "no sync burst decoded"
                    C.status("  %s  %s: not seen (on this ARFCN: %s; freq error %+.0f Hz from FCCH, searched +-6 kHz)"
                             % (C.now_stamp(), label, seen, _GSM_TPL.get("cfo", 0.0)))
                    continue
                if trk is None:
                    C.clear_status()
                    C.info("  %s  found %s: %d SCH in %.0f ms of air, freq error %+.0f Hz - following it"
                           % (C.now_stamp(), label, len(sch), acq_n / rate * 1e3, _GSM_TPL.get("cfo", 0.0)))
                stats["acquired"] += 1
                d = (sch[-1] - trk.last) % GSM_FRAME if trk is not None else None
                if trk is None or min(d, GSM_FRAME - d) > 8 * GSM_SPS:
                    trk = _GsmTracker(bsic, _GSM_TPL.get("cfo", 0.0), dc, args.spacing, lam, args.cal_phase)
                    trk.start(sch)
                    for b in bs:                     # the acquisition's own bursts count too
                        b = dict(b, t=a + b["t"], how="search")
                        if b.get("inst", 1) == 1:
                            pending.append(b)
                else:
                    trk.cfo, trk.dc = _GSM_TPL.get("cfo", trk.cfo), dc
            if trk is not None and ring.head >= trk.need_until():
                t_p = time.perf_counter()
                st, out = trk.step(ring)
                proc_ms.append((time.perf_counter() - t_p) * 1e3)
                busy = True
                counts[st] = counts.get(st, 0) + 1
                if st == "lost":
                    skipped += 1
                    trk = None                       # fell behind the buffer: search again on the newest air
                    continue
                slots_seen += 1
                if st in ("other",) or trk.misses >= 5:
                    stats["notseen"] += 1
                    C.status("  %s  %s: lost (%s) - searching again" % (C.now_stamp(), label,
                                                                       "another BSIC is there now" if st == "other"
                                                                       else "5 sync bursts missed"))
                    trk = None
                    continue
                now = time.time()
                for b in out:
                    delays.append((now - stream.time_of(b["t"])) * 1e3)
                pending.extend(out)
            now = time.time()
            if now - t_report >= report_s and pending:
                t_report = now
                main = pending
                pending = []
                total_bursts += len(main)
                if all_bursts is not None:
                    all_bursts.extend(main)
                stats["readings"] += 1
                hist.append((sum(b["cross"] for b in main), sum(b["p1"] for b in main), sum(b["p2"] for b in main)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                jit = math.degrees((max(0.0, -2.0 * math.log(max(abs(sc) / mags, 1e-6)))) ** 0.5)
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                nsch = sum(1 for b in main if b["kind"] == "SCH")
                C.clear_status()
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d SCH + %d FCCH bursts, freq error %+.0f Hz]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, nsch,
                         len(main) - nsch, trk.cfo if trk else _GSM_TPL.get("cfo", 0.0),
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
                if bursts_fh is not None:
                    try:
                        base = min(b["t"] for b in main)
                        _write_gsm_bursts(bursts_fh, args.arfcn, bsic,
                                          [dict(b, t=b["t"] - base) for b in main], stream.time_of(base),
                                          mode="stream")
                    except Exception as e:           # noqa: BLE001
                        C.warn("  could not write the per-burst rows: %s" % e)
            if now - t_stat >= 1.0:
                t_stat = now
                total = max(1, ring.head - start_head)
                expect = total / (51.0 * GSM_FRAME) * 5          # the cell's SCH slots that went by
                behind = ring.head - (trk.need_until() if trk else ring.head)
                dl = sorted(delays) or [float("nan")]
                pm = sorted(proc_ms) or [float("nan")]
                C.info("  stream: %.2f Msps  buffer %.1f s  behind %.0f ms  analysed %.0f%% of air time  "
                       "skipped %.1f s  gaps %d (%.0f ms)  block %.0f ms decoded in %.1f ms x 1 workers  "
                       "bursts %d  delay med %.0f ms  sync ok %d / by timing %d / missed %d  search %.0f ms"
                       % (rate / 1e6, stream.buffer_s, max(0, behind) / rate * 1e3,
                          min(100.0, 100.0 * slots_seen / max(1.0, expect)), skipped * 10 * GSM_FRAME / rate,
                          stream.overruns, stream.gap_samples / rate * 1e3, 10 * GSM_FRAME / rate * 1e3,
                          pm[len(pm) // 2], total_bursts, dl[len(dl) // 2], counts["ok"], counts["timing"],
                          counts["miss"], acq_ms))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
            if not busy:
                time.sleep(0.003)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    finally:
        _print_stats(stats)
        if own:
            C.ignore_ctrl_c()
            stream.close()
        if bursts_fh is not None:
            bursts_fh.close()
        if csv:
            csv.close()
    if all_bursts is not None:
        return {"bursts": all_bursts, "counts": counts, "slots": slots_seen,
                "expect": (ring.head - start_head) / (51.0 * GSM_FRAME) * 5, "clone": stats["clone"]}
    return 0

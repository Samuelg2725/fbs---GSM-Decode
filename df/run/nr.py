"""5G PCI-gated DF loops: capture-by-capture and continuous stream."""
import math
import os
import time

import numpy as np

import core.common as C
import lte.decode as L
from df.bearing import _dial
from df.cal import _apply_cal
from df.channels import nr_arfcn_to_mhz
from df.consts import C_LIGHT
from df.gate.nr import _nr_label_beams, _nr_scs_for, _nr_ssb_bursts
from df.output import _cell_bursts_writer, _print_stats, _write_nr_bursts


def run_nr_gated(args):
    """PCI-gated 5G DF: a bearing to ONE gNB (by PCI) on its SSB channel, from its own SS/PBCH blocks only."""
    freq_mhz = nr_arfcn_to_mhz(args.nr_arfcn)
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    pci = args.pci
    scs, bname = _nr_scs_for(freq_mhz)
    rate = 256 * scs * 1e3
    _apply_cal(args, "nr:%d" % args.nr_arfcn)
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    label = "5G NR-ARFCN %d PCI %d" % (args.nr_arfcn, pci)
    C.info("PCI-gated 5G DF: bearing to %s (%.2f MHz%s, SSB %d kHz) from its own sync blocks only. Ctrl-C to stop."
           % (label, freq_mhz, ", " + bname if bname else "", scs))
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
    secs = max(args.secs, 0.045)                     # SSB bursts repeat every 20 ms: always catch two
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
            x1 = L._to_iq(raw, 0).astype(np.complex128)
            x2 = L._to_iq(raw, 2).astype(np.complex128)
            stats["readings"] += 1
            t_bear = time.perf_counter()
            bs = _nr_ssb_bursts(x1, x2, pci, scs, freq_hz, args.spacing, lam, args.cal_phase)
            C.clear_status()
            if not bs:
                stats["notseen"] += 1
                hist.clear()
                C.status("  %s  %s: no sync block from this PCI in %.0f ms" % (C.now_stamp(), label, secs * 1e3))
            else:
                if stats["acquired"] == 0:
                    stats["acquired"] = 1
                hist.append((sum(b["cross"] for b in bs), sum(b["p1"] for b in bs), sum(b["p2"] for b in bs)))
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
                nbeam = len({b.get("beam") for b in bs})
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d sync blocks, %d beam%s]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, len(bs),
                         nbeam, "" if nbeam == 1 else "s",
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                try:
                    _write_nr_bursts(bursts_fh, args.nr_arfcn, pci, freq_mhz, bs, t_first, rate)
                except Exception as e:               # noqa: BLE001
                    C.warn("  could not write the per-burst rows: %s" % e)
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
            if timing:
                t_bear = time.perf_counter() - t_bear
                C.info("  timing: capture %.0f ms + acquire 0 ms + bearing %.0f ms = %.0f ms/reading "
                       "(chunk %.0f ms at %.2f Msps)" % (t_cap * 1e3, t_bear * 1e3, (t_cap + t_bear) * 1e3,
                                                        secs * 1e3, rate / 1e6))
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



def run_nr_stream(args, stream=None, max_s=None):
    """Continuous PCI-gated 5G DF. The radio never stops: both antennas stream into a rolling buffer (--buffer s).
    The gNB is found once in the newest 45 ms (the full PSS search over the capture), which gives where its sync
    blocks sit and how often the burst set repeats (normally every 20 ms). From then on only the few ms of each
    period that hold its blocks are read and checked (PSS, then SSS must say this PCI), so every burst set gets
    a bearing, not 1 in 10. Searches again after 10 empty periods, when it falls behind the buffer, and every
    --reacquire s. Returns None if the stream cannot start (the caller falls back to record-decode-repeat)."""
    import sdr.iq_stream as Q
    from collections import deque
    freq_mhz = nr_arfcn_to_mhz(args.nr_arfcn)
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    pci = args.pci
    scs, bname = _nr_scs_for(freq_mhz)
    rate = 256 * scs * 1e3
    if stream is None:
        _apply_cal(args, "nr:%d" % args.nr_arfcn)
    label = "5G NR-ARFCN %d PCI %d" % (args.nr_arfcn, pci)
    own = stream is None
    if own:
        try:
            stream = Q.open_stream(freq_hz, rate, args.gain, args.gain, buffer_s=args.buffer)
        except Exception as e:                       # noqa: BLE001
            C.warn("continuous stream could not start: %s" % e)
            return None
    ring = stream.ring
    C.info("PCI-gated 5G DF (continuous): bearing to %s (%.2f MHz%s, SSB %d kHz) from every one of its sync "
           "blocks. Ctrl-C to stop." % (label, freq_mhz, ", " + bname if bname else "", scs))
    C.info("  streaming %.2f Msps x 2 antennas into a %.1f s buffer; found once, then followed burst set by burst set"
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
    reacq_s = float(getattr(args, "reacquire", 10.0) or 10.0)
    acq_n = int(0.045 * rate)
    blk = int(4 * (256 + 18) * scs / scs)            # one SS/PBCH block = 4 OFDM symbols at 256 + CP
    margin = int(rate * 100e-6)                      # +-100 us around the expected blocks
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    track = None                                     # {"next": abs index of the first block, "span", "period"}
    last_acq = 0.0
    start_head = ring.head
    pending = []
    delays, proc_ms = deque(maxlen=200), deque(maxlen=200)
    sets_seen, skipped, misses = 0, 0, 0
    counts = {"ok": 0, "miss": 0}
    acq_ms = 0.0
    t_report = t_stat = time.time()
    t_end = None if max_s is None else time.time() + max_s
    total = 0
    all_bursts = [] if max_s is not None else None

    def read(a, b):
        raw = ring.read(a, b)
        if raw is None:
            return None, None
        return ((raw[:, 0].astype(np.float64) + 1j * raw[:, 1]) / 2048.0,
                (raw[:, 2].astype(np.float64) + 1j * raw[:, 3]) / 2048.0)

    try:
        while t_end is None or time.time() < t_end:
            if stream.error:
                C.warn("stream stopped: %s" % stream.error)
                break
            busy = False
            if track is None or time.time() - last_acq >= reacq_s:
                if ring.head - start_head < acq_n:
                    time.sleep(0.005)
                    continue
                a = ring.head - acq_n
                x1, x2 = read(a, a + acq_n)
                if x1 is None:
                    continue
                t_a = time.perf_counter()
                bs = _nr_ssb_bursts(x1, x2, pci, scs, freq_hz, args.spacing, lam, args.cal_phase)
                acq_ms = (time.perf_counter() - t_a) * 1e3
                last_acq = time.time()
                busy = True
                if not bs:
                    stats["notseen"] += 1
                    track = None
                    C.status("  %s  %s: no sync block from this PCI in %.0f ms" % (C.now_stamp(), label,
                                                                                  acq_n / rate * 1e3))
                    continue
                ts = sorted(a + b["t"] for b in bs)
                hf = rate * 0.005
                # how often the burst set repeats: the smallest gap between blocks in the same place of the half
                # frame, rounded to 5 ms steps (20 ms unless the gNB is set otherwise)
                gaps = [q - p for p in ts for q in ts if q - p > rate * 0.004 and
                        min((q - p) % hf, hf - (q - p) % hf) < margin]
                period = int(round(min(gaps) / hf) * hf) if gaps else int(rate * 0.02)
                period = max(int(hf), period)
                # where each block sits in the period; the set starts after the largest empty gap (the capture can
                # begin in the middle of a set)
                rel = sorted({int(((t - ts[0]) % period) // max(1, margin // 2)) * max(1, margin // 2) for t in ts})
                if len(rel) > 1:
                    gaps_r = [((rel[(i + 1) % len(rel)] - rel[i]) % period, i) for i in range(len(rel))]
                    k0 = (max(gaps_r)[1] + 1) % len(rel)
                    rel = rel[k0:] + rel[:k0]
                start_rel = rel[0]
                span = (rel[-1] - start_rel) % period + blk + margin
                first = ts[0] + start_rel
                while first - period >= a:
                    first -= period
                in_set = [t for t in ts if 0 <= (t - first) % period < span]
                if track is None:
                    C.clear_status()
                    C.info("  %s  found %s: %d sync blocks in %.0f ms of air, burst set every %.0f ms, %d block%s "
                           "per set - following it" % (C.now_stamp(), label, len(bs), acq_n / rate * 1e3,
                                                     period / rate * 1e3, len(in_set), "" if len(in_set) == 1 else "s"))
                    for b in bs:
                        pending.append(dict(b, t=a + b["t"]))
                stats["acquired"] += 1
                nxt = first
                while nxt + span + margin <= ring.head - 1 and nxt <= ts[-1]:
                    nxt += period
                track = {"next": nxt, "span": span, "period": period}
                misses = 0
            if track is not None and ring.head >= track["next"] + track["span"] + margin:
                a = track["next"] - margin
                b = track["next"] + track["span"] + margin
                if a < ring.oldest():
                    skipped += 1
                    track = None
                    continue
                t_p = time.perf_counter()
                x1, x2 = read(a, b)
                bs = _nr_ssb_bursts(x1, x2, pci, scs, freq_hz, args.spacing, lam, args.cal_phase) \
                    if x1 is not None else []
                proc_ms.append((time.perf_counter() - t_p) * 1e3)
                busy = True
                sets_seen += 1
                if bs:
                    counts["ok"] += 1
                    misses = 0
                    first = a + min(x["t"] for x in bs)
                    # re-anchor on what was found (keeps us on the blocks as the clocks drift)
                    if abs(first - track["next"]) < margin:
                        track["next"] = first
                    now = time.time()
                    for x in bs:
                        x = dict(x, t=a + x["t"])
                        delays.append((now - stream.time_of(x["t"])) * 1e3)
                        pending.append(x)
                else:
                    counts["miss"] += 1
                    misses += 1
                track["next"] += track["period"]
                if misses >= 10:
                    stats["notseen"] += 1
                    C.status("  %s  %s: lost (10 burst sets missed) - searching again" % (C.now_stamp(), label))
                    track = None
                    continue
            now = time.time()
            if now - t_report >= 0.5 and pending:
                t_report = now
                main, pending = pending, []
                total += len(main)
                if all_bursts is not None:
                    all_bursts.extend(main)
                stats["readings"] += 1
                hist.append((sum(x["cross"] for x in main), sum(x["p1"] for x in main), sum(x["p2"] for x in main)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                jit = math.degrees((max(0.0, -2.0 * math.log(max(abs(sc) / mags, 1e-6)))) ** 0.5)
                _nr_label_beams(main, rate)
                nbeam = len({x.get("beam") for x in main})
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                C.clear_status()
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d sync blocks, %d beam%s]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, len(main),
                         nbeam, "" if nbeam == 1 else "s",
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
                if bursts_fh is not None:
                    try:
                        base = min(x["t"] for x in main)
                        _write_nr_bursts(bursts_fh, args.nr_arfcn, pci, freq_mhz,
                                         [dict(x, t=x["t"] - base) for x in main], stream.time_of(base), rate,
                                         mode="stream")
                    except Exception as e:           # noqa: BLE001
                        C.warn("  could not write the per-burst rows: %s" % e)
            if now - t_stat >= 1.0:
                t_stat = now
                tot = max(1, ring.head - start_head)
                per = track["period"] if track else int(rate * 0.02)
                expect = tot / float(per)
                behind = ring.head - ((track["next"] + track["span"] + margin) if track else ring.head)
                dl = sorted(delays) or [float("nan")]
                pm = sorted(proc_ms) or [float("nan")]
                C.info("  stream: %.2f Msps  buffer %.1f s  behind %.0f ms  analysed %.0f%% of air time  "
                       "skipped %.1f s  gaps %d (%.0f ms)  block %.0f ms decoded in %.1f ms x 1 workers  "
                       "bursts %d  delay med %.0f ms  burst sets found %d / missed %d  search %.0f ms"
                       % (rate / 1e6, stream.buffer_s, max(0, behind) / rate * 1e3,
                          min(100.0, 100.0 * sets_seen / max(1.0, expect)), skipped * per / rate,
                          stream.overruns, stream.gap_samples / rate * 1e3, per / rate * 1e3, pm[len(pm) // 2],
                          total, dl[len(dl) // 2], counts["ok"], counts["miss"], acq_ms))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
            if not busy:
                time.sleep(0.002)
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
        return {"bursts": all_bursts, "counts": counts, "sets": sets_seen,
                "expect": (ring.head - start_head) / float(track["period"] if track else rate * 0.02)}
    return 0

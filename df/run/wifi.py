"""Wi-Fi MAC-gated DF loops: capture-by-capture and continuous stream."""
import time

import numpy as np

import core.common as C
import lte.decode as L
from df.cal import _apply_cal
from df.consts import C_LIGHT, WIFI_RATE
from df.gate.wifi import WifiDF, _EnergyGate, _annotate, _stream_block, wifi_iq_slice, wifi_target_bursts


def _wifi_setup(args):
    import wifi.decode as WD
    import wifi.phy as W
    band = args.band
    freq = WD.ch_freq(band, args.channel)
    lam = C_LIGHT / (freq * 1e6)
    _apply_cal(args, "wifi:%s:%s" % (band, args.channel))
    # 2.4 GHz is recorded at 22 Msps for the 802.11b search; an AP with 802.11b off (no "b" in its standards) sends
    # only OFDM, so --ofdm-only records at 20 Msps and skips the 802.11b search and the 22->20 Msps conversion.
    rate = W.DSSS_RATE if (band == "2.4" and not getattr(args, "ofdm_only", False)) else WIFI_RATE
    if band == "2.4" and getattr(args, "ofdm_only", False):
        C.info("  OFDM only: 802.11b off for this target - recording 20 Msps, no 802.11b search (faster)")
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq))
    return band, freq, lam, rate



def run_wifi_gated(args):
    """Bearing to ONE Wi-Fi device: decode the channel on both antennas and measure the phase ONLY on the bursts
    the target MAC sent, so other devices on the same channel are ignored. 802.11a/g/n/ac (OFDM, the legacy 20 MHz
    preamble every frame starts with) on 2.4 and 5 GHz, plus 802.11b (1/2 Mbps, most 2.4 GHz beacons) on 2.4 GHz.
    Each burst gets its own bearing and timestamp (df_bursts.csv); the steadier bearing is over the last --average
    blocks that heard the target. --stream: listen continuously through a rolling buffer instead of capture-then-
    process (falls back to this capture mode if the stream cannot start)."""
    if getattr(args, "stream", False):
        rc = run_wifi_stream(args)
        if rc is not None:
            return rc
        C.warn("falling back to capture mode (record %.2f s, decode, repeat)" % args.secs)
    import wifi.decode as WD
    band, freq, lam, rate = _wifi_setup(args)
    target = args.mac.lower()
    C.info("MAC-gated DF: bearing to %s on %s GHz channel %d (%d MHz), ignoring other devices. Ctrl-C to stop."
           % (target, band, args.channel, freq))
    C.info("  capture mode: record %.2f s, decode, repeat (deaf while decoding);  frames gated: %s"
           % (args.secs, "802.11b (1/2 Mbps beacons) + OFDM" if band == "2.4" else "OFDM"))
    args._gain = {band: [args.gain, args.gain]}
    args.dual = True
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli (slower)" % e)
        L.RADIO[0] = None
    h = WifiDF(args, band, freq, rate, lam, "capture")
    timing = getattr(args, "timing", False)
    try:
        while True:
            t_cap = time.perf_counter()
            xs, t0 = WD.capture(args, band, freq, rate)
            t_cap = time.perf_counter() - t_cap
            if xs is None or len(xs) < 2:
                time.sleep(0.2)
                continue
            x1, x2 = xs[0], xs[1]
            t_proc = time.perf_counter()
            bursts, others = wifi_target_bursts([x1, x2], rate, band, target)
            _annotate(x1, x2, bursts)
            r = h.handle(bursts, t0 or time.time(), iq=lambda: wifi_iq_slice(x1, x2, bursts))
            t_proc = time.perf_counter() - t_proc
            if timing:
                C.info("  timing: capture %.0f ms + acquire 0 ms + bearing %.0f ms = %.0f ms/reading "
                       "(chunk %.0f ms at %.2f Msps)  %d target burst(s), %d other packet(s)"
                       % (t_cap * 1e3, t_proc * 1e3, (t_cap + t_proc) * 1e3, len(x1) / rate * 1e3, rate / 1e6,
                          len(bursts), others))
            h.status(r, len(bursts), others)
    except KeyboardInterrupt:
        C.clear_status()
        print("\nheard %d bursts from %s (%d of them 802.11b)" % (h.nburst, target, h.n11b) if h.nburst else
              "\nno frames from %s were heard - it may be idle or on another channel" % target)
    finally:
        C.ignore_ctrl_c()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:
                pass
            L.RADIO[0] = None
        h.close()
    return 0



def run_wifi_stream(args, stream=None, max_s=None):
    """Continuous MAC-gated Wi-Fi DF: the radio streams into a rolling buffer (--buffer s, default 2) and blocks of
    --secs (plus a 25 ms overlap, longer than any 802.11b frame, so a burst cut by a block edge is taken whole from
    the next block) are decoded by --workers processes in parallel, results taken in order. A block that falls out
    of the buffer before it is picked up is skipped and counted ("don't keep anything older than the buffer unless
    decoded"). Every second a 'stream:' line says how far behind the radio we are, how much of the air time was
    analysed, gaps, decode time per block and the burst on-air -> bearing delay. Returns None if the stream cannot
    start (the caller falls back to capture mode). stream/max_s: a ready stream and a time limit, for the self-test."""
    import sdr.iq_stream as Q
    from collections import deque
    band, freq, lam, rate = _wifi_setup(args)
    target = args.mac.lower()
    own = stream is None
    if own:
        try:
            stream = Q.open_stream(freq * 1e6, rate, args.gain, args.gain, buffer_s=args.buffer)
        except Exception as e:                       # noqa: BLE001
            C.warn("continuous stream could not start: %s" % e)
            return None
    workers = max(1, int(getattr(args, "workers", 3) or 1))
    pool = None
    if workers > 1:
        import concurrent.futures as CF
        import multiprocessing as MP
        try:
            pool = CF.ProcessPoolExecutor(workers, mp_context=MP.get_context("fork"))
        except Exception as e:                       # noqa: BLE001
            C.warn("could not start %d decode workers (%s) - decoding in one process" % (workers, e))
            workers = 1
    C.info("MAC-gated DF (continuous): bearing to %s on %s GHz channel %d (%d MHz). Ctrl-C to stop."
           % (target, band, args.channel, freq))
    C.info("  streaming %.2f Msps x 2 antennas into a %.1f s buffer; %.0f ms blocks decoded by %d worker(s); "
           "frames gated: %s%s" % (rate / 1e6, stream.buffer_s, args.secs * 1e3, workers,
                                   "802.11b (1/2 Mbps beacons) + OFDM" if band == "2.4" else "OFDM",
                                   "" if stream.gap_check else "  (radio gap check off)"))
    h = WifiDF(args, band, freq, rate, lam, "stream")
    want_iq = h.iq_writer is not None
    ring = stream.ring
    step = max(int(rate * 0.02), int(rate * args.secs))
    overlap = int(rate * 0.025)
    pos = ring.head                                  # start from "now"
    start_head = pos
    analysed = skipped = nblk = 0
    gate = None if getattr(args, "no_energy_gate", False) else _EnergyGate(rate)
    last_end = -1                                    # absolute end of the last burst taken (de-duplicates overlap)
    gain = [args.gain, args.gain]
    inflight = deque()                               # (a, future-or-result) in block order
    last_stat, dec_ms = time.time(), deque(maxlen=50)
    t_begin = time.time()
    try:
        while True:
            if max_s is not None and time.time() - t_begin > max_s:
                break
            if stream.error:
                C.warn("stream stopped: %s" % stream.error)
                break
            busy = False
            # hand out blocks while a worker is free and the radio has written a whole block past `pos`
            while len(inflight) < workers and ring.head - pos >= step + overlap:
                if pos < ring.oldest() + overlap:    # fell out of the buffer before we got to it
                    new = ring.head - step - overlap
                    skipped += new - pos
                    pos = new
                a = pos
                raw = ring.read(a, a + step + overlap)
                if raw is None:
                    pos = ring.head - step - overlap
                    continue
                nblk += 1
                if nblk % 5 == 0:                    # gain: back off on clipping, step up when very quiet
                    for i in range(2):
                        iq = raw[::4, 2 * i:2 * i + 2]
                        clip = float(np.mean(np.abs(iq) >= 2047))
                        peak = float(np.max(np.abs(iq))) / 2048.0 if iq.size else 0.0
                        if clip > 1e-4 and gain[i] > 0:
                            gain[i] = max(0, gain[i] - 4)
                            stream.set_gain(*gain)
                        elif peak < 0.02 and gain[i] < 60:
                            gain[i] = min(60, gain[i] + 2)
                            stream.set_gain(*gain)
                if gate is not None and not gate.active(raw):
                    analysed += step                 # nothing on air in this block: looked at, nothing to decode
                    pos = a + step
                    busy = True
                    continue
                if pool is not None:
                    inflight.append((a, pool.submit(_stream_block, raw, rate, band, target, want_iq, gate is not None)))
                else:
                    inflight.append((a, _stream_block(raw, rate, band, target, want_iq, gate is not None)))
                pos = a + step
                busy = True
            # take finished blocks in order
            while inflight:
                a, fut = inflight[0]
                if pool is not None:
                    if not fut.done():
                        break
                    res = fut.result()
                else:
                    res = fut
                inflight.popleft()
                busy = True
                bursts, others, iq, ms = res
                dec_ms.append(ms)
                keep = []
                for bu in bursts:                    # only bursts starting before the overlap (else: next block)
                    s_abs = a + bu["s"]
                    if bu["s"] >= step or s_abs < last_end - 50:
                        continue
                    keep.append(bu)
                    last_end = max(last_end, a + bu["e"])
                r = h.handle(keep, stream.time_of(a), iq=iq)
                analysed += step
                h.status(r, len(keep), others)
            now = time.time()
            if now - last_stat >= 1.0:
                last_stat = now
                total = max(1, ring.head - start_head)
                oldest = inflight[0][0] if inflight else pos
                dl = sorted(h.delays) or [float("nan")]
                pm = sorted(dec_ms) or [float("nan")]
                C.clear_status()
                C.info("  stream: %.2f Msps  buffer %.1f s  behind %.0f ms  analysed %.0f%% of air time  "
                       "skipped %.1f s  gaps %d (%.0f ms)  block %.0f ms decoded in %.0f ms x %d workers  "
                       "bursts %d  delay med %.0f ms  gain %d/%d  empty blocks skipped %.0f%%"
                       % (rate / 1e6, stream.buffer_s, (ring.head - oldest) / rate * 1e3,
                          100.0 * analysed / total, skipped / rate, stream.overruns,
                          stream.gap_samples / rate * 1e3, step / rate * 1e3, pm[len(pm) // 2], workers,
                          h.nburst, dl[len(dl) // 2], gain[0], gain[1],
                          100.0 * gate.empty / max(1, gate.total) if gate else 0.0))
            if not busy:
                time.sleep(0.003)
    except KeyboardInterrupt:
        C.clear_status()
        print("\nheard %d bursts from %s (%d of them 802.11b);  analysed %.0f%% of the air time"
              % (h.nburst, target, h.n11b, 100.0 * analysed / max(1, ring.head - start_head)))
    finally:
        if own:
            C.ignore_ctrl_c()
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        stream.close()
        h.close()
    return 0

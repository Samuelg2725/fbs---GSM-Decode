"""Wi-Fi: find ONE device's frames (by MAC) in a two-antenna capture; continuous Wi-Fi DF."""
import math
import os
import time

import numpy as np

import core.common as C
from df.bearing import _dial
from df.consts import NDBPS


def _ofdm_frame_samples(psdu, mbps):
    """How many 20 Msps samples an 802.11a/g frame spans: 400-sample preamble + 80 per OFDM data symbol."""
    ndbps = NDBPS.get(int(mbps), 24)
    nsym = max(1, -(-(16 + 8 * len(psdu) + 6) // ndbps))     # ceil
    return 400 + nsym * 80



def _dsss_frame_samples(psdu, mbps, rate):
    """How many samples (at rate) an 802.11b long-preamble frame spans: 192 us preamble+header, then the PSDU at
    1 or 2 Mbps."""
    return int((192.0 + 8.0 * len(psdu) / float(mbps or 1)) * rate / 1e6)



def _to_20msps(x1, x2):
    """Both antennas 22 -> 20 Msps in one call, as four float32 columns (the same numbers as resample_poly on each
    complex antenna, ~40% faster)."""
    from scipy.signal import resample_poly
    r = resample_poly(np.stack([x1.real, x1.imag, x2.real, x2.imag], 1), 10, 11, axis=0)
    return [(r[:, 0] + 1j * r[:, 1]).astype(np.complex64), (r[:, 2] + 1j * r[:, 3]).astype(np.complex64)]



def wifi_target_bursts(xs, rate, band, target):
    """Every frame the target MAC transmitted in a two-antenna recording -> (bursts, others).
    bursts: list of {s, e, kind, mbps, snr, sub} in sample indices of xs (at rate), overlapping detections merged.
    others: how many other Wi-Fi packets were on the channel (ignored).
    2.4 GHz (recorded at 22 Msps): 802.11b frames (1/2 Mbps - what most 2.4 GHz beacons use) decoded on each antenna,
    plus 802.11g (OFDM) frames after resampling to 20 Msps. 5 GHz: OFDM only. Only frames whose checksum is right
    and whose transmitter address is the target count, so a collision or another device never feeds the bearing."""
    import wifi.phy as W
    target = target.lower()
    x1, x2 = xs[0], xs[1]
    n = min(len(x1), len(x2))
    found, others = [], 0
    if band == "2.4" and abs(rate - W.DSSS_RATE) < 1:
        for x in (x1, x2):                           # 802.11b decodes far below the noise on one antenna already
            for fr in W.dsss_decode(x[:n], rate):
                psdu = fr.get("psdu")
                if not psdu or not W.crc_ok(psdu):
                    continue
                hdr = W.mac_header(psdu)
                if hdr is None or hdr["tx"] != target:
                    others += 1
                    continue
                s = max(0, int(fr["start"]))
                e = min(n, int(fr["start"]) + _dsss_frame_samples(psdu, fr.get("rate", 1), rate))
                found.append({"s": s, "e": e, "kind": "11b", "mbps": fr.get("rate"), "snr": fr.get("snr_db"),
                              "sub": hdr["subtype"]})
        ys = _to_20msps(x1[:n], x2[:n])
    else:
        ys = [x1[:n], x2[:n]]
    scale = rate / W.OFDM_RATE
    st = {}
    # decode only the first 16 bytes of every OFDM packet (up to the transmitter address); the whole frame (and its
    # checksum) only for the target's - far less work on a busy channel than decoding everything.
    want = (lambda head: len(head) >= 16 and W.mac(head[10:16]) == target)
    n_ofdm = 0
    for fr in W.ofdm_decode(ys, W.OFDM_RATE, want=want, stats=st, want_bytes=16):
        psdu = fr.get("psdu")
        if not psdu or not W.crc_ok(psdu):
            continue
        hdr = W.mac_header(psdu)
        if hdr is None or hdr["tx"] != target:
            continue
        n_ofdm += 1
        s = int(round(fr["start"] * scale))
        e = min(n, int(round((fr["start"] + _ofdm_frame_samples(psdu, fr.get("rate", 6))) * scale)))
        found.append({"s": s, "e": e, "kind": "OFDM", "mbps": fr.get("rate"), "snr": fr.get("snr_db"),
                      "sub": hdr["subtype"]})
    others += max(0, st.get("packets", 0) - n_ofdm)
    found.sort(key=lambda b: b["s"])
    bursts = []
    for b in found:                                  # the same 11b frame decoded on both antennas -> one burst
        if bursts and b["s"] < bursts[-1]["e"]:
            bursts[-1]["e"] = max(bursts[-1]["e"], b["e"])
            continue
        if b["e"] - b["s"] >= 160:
            bursts.append(b)
    return bursts, others



def _burst_cross(x1, x2, bursts):
    """Sum over the target's bursts of conj(x1).x2 (phase of RX2 against RX1) and each antenna's power."""
    cross = p1 = p2 = 0j
    for b in bursts:
        a1, a2 = x1[b["s"]:b["e"]], x2[b["s"]:b["e"]]
        cross += np.vdot(a1, a2)
        p1 += np.vdot(a1, a1)
        p2 += np.vdot(a2, a2)
    return cross, p1.real, p2.real



def _wifi_bearing(cross, p1, p2, spacing, lam, cal_phase):
    """(bearing deg, coherence, dphi rad) from summed cross/power, or None."""
    if not (p1 > 0 and p2 > 0 and abs(cross) > 0):
        return None
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    coh = abs(cross) / (p1 ** 0.5 * p2 ** 0.5)
    s = max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))
    return math.degrees(math.asin(s)), coh, dphi



def wifi_iq_slice(x1, x2, bursts, pad=200, max_samples=4000000):
    """The target's bursts (plus a little either side) cut out of a two-antenna recording, as 16-bit interleaved
    I1 Q1 I2 Q2 (the same layout the cell DF saves), with one SigMF capture segment per burst. -> (raw, segs)."""
    n = min(len(x1), len(x2))
    parts, segs, at = [], [], 0
    for b in bursts:
        s, e = max(0, b["s"] - pad), min(n, b["e"] + pad)
        if e <= s or at + (e - s) > max_samples:
            continue
        a = np.empty((e - s, 4), np.float32)
        a[:, 0], a[:, 1] = x1[s:e].real, x1[s:e].imag
        a[:, 2], a[:, 3] = x2[s:e].real, x2[s:e].imag
        parts.append(np.clip(np.round(a * 2048.0), -2048, 2047).astype(np.int16))
        segs.append({"file_start": at, "capture_offset": s, "n": e - s, "kind": b["kind"], "mbps": b["mbps"],
                     "subtype": b["sub"], "snr_db": None if b["snr"] is None else round(float(b["snr"]), 1)})
        at += e - s
    if not parts:
        return None, []
    return np.concatenate(parts), segs



def _annotate(x1, x2, bursts):
    """Add each burst's own cross-product and powers (c, p1, p2) - all the bearing maths needs from the samples."""
    for b in bursts:
        b["c"], b["p1"], b["p2"] = _burst_cross(x1, x2, [b])
    return bursts



class _EnergyGate(object):
    """"Skip empty air", step 1: before a block goes to the (expensive) decoders, look at its power in 16 us steps
    on both antennas. If no step rises 3 dB over the channel's noise floor, nothing was transmitted in it - no
    frame can be decoded from it - so it is counted as looked at and never decoded. The floor is learnt from the
    quiet parts of the blocks (their 10th-percentile power), so it follows gain changes. Step 2 is in the worker
    (_active_regions): of a block that does have something on air, only the busy parts are decoded."""

    def __init__(self, rate, win_s=16e-6, over_db=3.0):
        self.w = max(8, int(rate * win_s) // 2)          # samples per step after taking every 2nd sample
        self.k = 10 ** (over_db / 10.0)
        self.floor = None
        self.empty = self.total = 0

    def active(self, raw):
        x = raw[::2].astype(np.float32)
        p = (x * x).sum(axis=1)
        m = len(p) // self.w
        if m < 4:
            return True
        win = p[:m * self.w].reshape(m, self.w).mean(axis=1)
        low = float(np.percentile(win, 10))
        if self.floor is None:
            self.floor = low
        elif low < self.floor * 2.0:                     # a quiet part of the air: follow the floor (gain moves)
            self.floor = 0.8 * self.floor + 0.2 * low
        self.total += 1
        if float(win.max()) > self.k * max(self.floor, 1.0):
            return True
        self.empty += 1
        return False



def _active_regions(x1, x2, rate, win_s=16e-6, over_db=3.0, pad_s=150e-6, max_frac=0.6):
    """The parts of a block with something on air: 16 us steps whose power (both antennas) is 3 dB over the
    block's quiet level, widened by 150 us each side (the decoders need a little air before a preamble) and
    merged. When most of the block is busy, the whole block. -> [(start, end), ...] sample indices."""
    n = len(x1)
    w = max(16, int(rate * win_s))
    m = n // w
    if m < 8:
        return [(0, n)]
    p = (np.abs(x1[:m * w]) ** 2 + np.abs(x2[:m * w]) ** 2).reshape(m, w).mean(axis=1)
    quiet = float(np.percentile(p, 10))
    on = p > (10 ** (over_db / 10.0)) * max(quiet, 1e-12)
    if not on.any():
        return []
    padw = int(math.ceil(pad_s * rate / w))
    idx = np.nonzero(on)[0]
    regions = []
    for i in idx:
        a, b = max(0, (i - padw) * w), min(n, (i + 1 + padw) * w)
        if regions and a <= regions[-1][1]:
            regions[-1][1] = max(regions[-1][1], b)
        else:
            regions.append([a, b])
    if sum(b - a for a, b in regions) > max_frac * n:
        return [(0, n)]
    return [(a, b) for a, b in regions]



def _stream_block(raw, rate, band, target, want_iq, gate=True):
    """One block of the continuous stream, in a worker process: decode, gate on the target MAC, and return only
    what the main process needs - the target's bursts with their cross-products, the count of other packets, and
    (if asked) the bursts' IQ slice. -> (bursts, others, (iq_raw, segs) or None, decode ms)."""
    import sdr.iq_stream as Q
    t = time.perf_counter()
    x1, x2 = Q.to_iq(raw)
    regions = _active_regions(x1, x2, rate) if gate else [(0, len(x1))]
    bursts, others = [], 0
    for ra, rb in regions:                           # decode only where something was on air
        bs, o = wifi_target_bursts([x1[ra:rb], x2[ra:rb]], rate, band, target)
        for b in bs:
            b["s"] += ra
            b["e"] += ra
        bursts += bs
        others += o
    _annotate(x1, x2, bursts)
    iq = wifi_iq_slice(x1, x2, bursts) if (want_iq and bursts) else None
    return bursts, others, iq, (time.perf_counter() - t) * 1e3



class WifiDF(object):
    """What happens with the target's bursts, the same in both modes (one recording at a time, or the continuous
    stream): a bearing for EVERY burst (exact on-air time, length, type, bearing, coherence, and the delay from the
    burst being on air to its bearing coming out) to df_bursts.csv; the steadier bearing over the last --average
    blocks to df.csv; and, on lock, the bursts' raw IQ."""

    BURST_HDR = ("utc,mac,band,channel,kind,frame,mbps,start_us,dur_us,snr_db,bearing_deg,coherence,dphi_rad,"
                 "delay_ms,mode\n")

    def __init__(self, args, band, freq, rate, lam, mode):
        from collections import deque
        self.args, self.band, self.freq, self.rate, self.lam, self.mode = args, band, freq, rate, lam, mode
        self.target = args.mac.lower()
        self.label = "AP %s (gated)" % self.target
        self.win = deque(maxlen=max(1, args.average))
        self.nburst = self.n11b = 0
        self.delays = deque(maxlen=200)
        self.printed = [0.0, 0, 0]                   # [second, lines this second, suppressed]
        self.csv = self.bcsv = None
        if args.csv:
            path = os.path.expanduser(args.csv)
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            new = not os.path.exists(path)
            self.csv = open(path, "a")
            if new:
                self.csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
            bpath = os.path.join(os.path.dirname(path) or ".", "df_bursts.csv")
            newb = not os.path.exists(bpath)
            self.bcsv = open(bpath, "a")
            if newb:
                self.bcsv.write(self.BURST_HDR)
        self.iq_writer, self.iq_last = None, [0.0]
        if getattr(args, "save_iq", "none") != "none":
            try:
                from lte.track import IQWriter
                self.iq_writer = IQWriter(args.iq_dir, args.iq_max_gb, prefix="dfwifi_")
                C.info("  saving the target's bursts as IQ to %s (%s)" % (args.iq_dir,
                       "every block" if args.save_iq == "all" else "on lock, <=1 per %.0fs" % args.iq_every))
            except Exception as e:                   # noqa: BLE001
                C.warn("  could not start IQ saving: %s" % e)

    def _burst_line(self, text):
        """Per-burst lines are printed, but at most 10 a second (a busy client sends hundreds); all go to the CSV."""
        now = int(time.time())
        if now != self.printed[0]:
            if self.printed[2]:
                C.info("    (+%d more bursts that second - all in df_bursts.csv)" % self.printed[2])
            self.printed[:] = [now, 0, 0]
        if self.printed[1] < 10:
            self.printed[1] += 1
            C.clear_status()
            C.info(text)
        else:
            self.printed[2] += 1

    def handle(self, bursts, t_first, iq=None):
        """bursts of one block (with c/p1/p2 from _annotate; s/e are sample indices into the block) whose first
        sample was on air at host time t_first. iq: () -> (raw, segs) of the bursts, for saving on lock.
        -> the windowed (bearing, coherence, dphi) or None."""
        args = self.args
        now = time.time()
        for b in bursts:
            r = _wifi_bearing(b["c"], b["p1"], b["p2"], args.spacing, self.lam, args.cal_phase)
            t_b = t_first + b["s"] / self.rate
            dur_us = (b["e"] - b["s"]) / self.rate * 1e6
            delay_ms = (now - (t_first + b["e"] / self.rate)) * 1e3        # burst finished on air -> bearing out
            self.delays.append(delay_ms)
            self.nburst += 1
            self.n11b += b["kind"] == "11b"
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t_b)) + ".%06d" % int((t_b % 1) * 1e6)
            if self.bcsv:
                self.bcsv.write("%s,%s,%s,%d,%s,%s,%s,%.0f,%.0f,%s,%s,%s,%s,%.0f,%s\n" % (
                    stamp, self.target, self.band, args.channel, b["kind"], b["sub"], b["mbps"],
                    (t_b % 1) * 1e6, dur_us, "" if b["snr"] is None else "%.1f" % b["snr"],
                    "" if r is None else "%.2f" % r[0], "" if r is None else "%.3f" % r[1],
                    "" if r is None else "%.4f" % r[2], delay_ms, self.mode))
            self._burst_line("    burst %s  %-4s %-10s %4.0f us  %s  delay %4.0f ms" % (
                stamp[11:], b["kind"], b["sub"], dur_us,
                ("bearing %+5.1f deg coh %.2f" % (r[0], r[1])) if r else "no bearing", delay_ms))
        if self.bcsv and bursts:
            self.bcsv.flush()
        if bursts:
            self.win.append((sum(b["c"] for b in bursts), sum(b["p1"] for b in bursts),
                             sum(b["p2"] for b in bursts)))
        if not self.win:
            return None
        r = _wifi_bearing(sum(w[0] for w in self.win), sum(w[1] for w in self.win), sum(w[2] for w in self.win),
                          args.spacing, self.lam, args.cal_phase)
        if r is None or not bursts:
            return r
        br, coh, dphi = r
        if self.csv:
            self.csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), self.label, self.freq, br, coh, dphi))
            self.csv.flush()
        if self.iq_writer is not None and (args.save_iq == "all" or
                                           (coh >= 0.5 and now - self.iq_last[0] >= args.iq_every)):
            self._save_iq(iq, t_first, r)
        return r

    def _save_iq(self, iq, t_first, r):
        args = self.args
        br, coh, dphi = r
        raw, segs = (iq() if callable(iq) else iq) if iq is not None else (None, [])
        if raw is None:
            return
        now = time.time()
        self.iq_last[0] = now
        name = "dfwifi_ch%d_%s_%s" % (args.channel, self.target.replace(":", ""),
                                      time.strftime("%Y%m%d_%H%M%S", time.gmtime(now)))

        def iso(t):
            return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%06dZ" % int((t % 1) * 1e6)
        meta = {"global": {
            "core:datatype": "ci16_le", "core:sample_rate": self.rate, "core:version": "1.0.0",
            "core:num_channels": 2, "core:hw": "BladeRF 2.0 micro",
            "core:description": "Wi-Fi direction-find target %s, %s GHz channel %d (%d MHz): only its own frames, "
                                "cut from the %s. RX1+RX2 interleaved per sample (I1 Q1 I2 Q2), full scale 2048, "
                                "DC removed." % (self.target, self.band, args.channel, self.freq,
                                                 "continuous stream" if self.mode == "stream" else "capture"),
            "wifi:mac": self.target, "wifi:band": self.band, "wifi:channel": args.channel,
            "df:bearing_deg": round(br, 2), "df:coherence": round(coh, 3), "df:dphi_rad": round(dphi, 4),
            "df:spacing_m": args.spacing, "df:cal_phase_rad": args.cal_phase, "df:mode": self.mode},
            "captures": [{"core:sample_start": sg["file_start"], "core:frequency": self.freq * 1e6,
                          "core:datetime": iso(t_first + sg["capture_offset"] / self.rate)} for sg in segs],
            "annotations": [{"core:sample_start": sg["file_start"], "core:sample_count": sg["n"],
                             "core:label": "%s %s %s Mbps" % (sg["kind"], sg["subtype"], sg["mbps"]),
                             "wifi:capture_offset": sg["capture_offset"], "wifi:snr_db": sg["snr_db"]}
                            for sg in segs]}
        try:
            self.iq_writer.save(name, raw, meta)
        except Exception as e:                       # noqa: BLE001
            C.warn("  could not save IQ: %s" % e)

    def status(self, r, nb, others):
        if r is not None and nb:
            br, coh, _ = r
            col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
            C.status("  %s  %s  bearing %s %s  confidence %.2f  (%d burst(s) now, %d total, %d of them 802.11b)"
                     % (C.now_stamp(), self.target, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, nb,
                        self.nburst, self.n11b))
        elif r is not None:
            C.status("  %s  %s  nothing from this MAC in this block (%d other packet(s)) - holding %+.1f deg"
                     % (C.now_stamp(), self.target, others, r[0]))
        else:
            C.status("  %s  %s  no frames from this MAC yet (%d other packet(s) on the channel) - is it on this "
                     "channel and active?" % (C.now_stamp(), self.target, others))

    def close(self):
        for f in (self.csv, self.bcsv):
            if f:
                f.close()
        if self.iq_writer is not None:
            self.iq_writer.close()

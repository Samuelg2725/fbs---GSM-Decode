"""3G: find ONE cell (by primary scrambling code) in a two-antenna capture - CPICH per frame."""
import math

import numpy as np

from df.consts import UMTS_TARGET_MIN


def _umts_instances(y1, y2, psc, psch_thr=8.0):
    """Where THIS cell (primary scrambling code `psc`) is in a two-antenna recording (matched-filtered, 7.68 Msps)
    -> list of (sample of a frame start, score). Every slot-timing peak of the P-SCH (both antennas) is tried
    against the target's own pilot (CPICH) at all 15 frame positions; another cell on the channel never matches.
    Two instances = two transmitters with the same PSC (a clone)."""
    import umts_phy as U
    code = U.primary_code(psc)
    nsl = U.SLOT * U.OS
    peaks = []
    for y in (y1, y2):
        for pk in U.psch_search(y, max_cells=8, thr=psch_thr):
            if all(min(abs(pk["t"] - q), nsl - abs(pk["t"] - q)) > 6 for q in peaks):
                peaks.append(pk["t"])
    out = []
    for t in peaks:
        n = min(4, (len(y1) - t) // nsl - 1)
        if n < 2:
            continue
        e = np.zeros(15)
        for k in range(15):
            for j in range(n):
                s = ((k + j) % 15) * U.SLOT
                cc = np.conj(code[s:s + U.SLOT])
                for y in (y1, y2):
                    v = (y[t + j * nsl:t + (j + 1) * nsl:U.OS] * cc).reshape(10, 256).sum(axis=1)
                    e[k] += float(np.sum(np.abs(v) ** 2))
        k = int(np.argmax(e))
        score = e[k] / (np.median(e) + 1e-30)
        if score < UMTS_TARGET_MIN:
            continue
        start = (t + ((15 - k) % 15) * nsl) % (U.FRAME * U.OS)
        if all(min(abs(start - o[0]), U.FRAME * U.OS - abs(start - o[0])) > 8 for o in out):
            out.append((start, float(score)))
    return out



def _umts_bursts(x1, x2, psc, rate, spacing, lam, cal_phase):
    """Every frame of THIS 3G cell in a two-antenna capture -> list of dicts (sample, SNR dB, bearing, cross,
    powers, instance). The bearing of a frame uses its whole pilot (CPICH): 150 symbols of 256 chips, despread
    with the cell's own scrambling code on both antennas - other cells on the channel and the radio's DC are
    spread away (24 dB)."""
    import umts_phy as U
    x1 = x1 - np.mean(x1)
    x2 = x2 - np.mean(x2)
    y1 = U.to_baseband(x1, rate, 0.0)
    y2 = U.to_baseband(x2, rate, 0.0)
    code = U.primary_code(psc)
    nfr = U.FRAME * U.OS
    out = []
    for inst, (start, _score) in enumerate(_umts_instances(y1, y2, psc), 1):
        pos = start
        while pos + nfr + 8 <= len(y1):
            d1, e1 = U.cpich_timing(y1, pos, code, span=2, nsym=40)
            d2, e2 = U.cpich_timing(y2, pos, code, span=2, nsym=40)
            d = (d1 * e1 + d2 * e2) / (e1 + e2 + 1e-30)
            p0 = int(round(pos + d))
            if p0 < 0 or p0 + nfr > len(y1):
                break
            u1 = (y1[p0:p0 + nfr:U.OS] * np.conj(code)).reshape(150, 256).sum(axis=1)
            u2 = (y2[p0:p0 + nfr:U.OS] * np.conj(code)).reshape(150, 256).sum(axis=1)
            cross = complex(np.vdot(u1, u2))            # sum conj(RX1) * RX2 over the frame's pilot symbols
            p1 = float(np.vdot(u1, u1).real)
            p2 = float(np.vdot(u2, u2).real)
            coh = abs(cross) / ((p1 * p2) ** 0.5 + 1e-30)
            # pilot SNR: how steady the pilot is from symbol to symbol (frequency error removed)
            r = u1[1:] * np.conj(u1[:-1])
            snr = abs(np.mean(r)) / (np.mean(np.abs(u1) ** 2) - abs(np.mean(r)) + 1e-30)
            dphi = math.atan2(cross.imag, cross.real) - cal_phase
            dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
            br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
            out.append({"t": p0, "snr": 10 * math.log10(max(snr, 1e-3)), "bearing": br, "dphi": dphi,
                        "cross": cross, "p1": p1, "p2": p2, "coh": coh, "inst": inst})
            pos = p0 + nfr
    out.sort(key=lambda b: b["t"])
    return out

"""4G: find ONE cell (by PCI) in a two-antenna capture - PSS timing instances (clones), CRS-pilot bearing."""
import math

import numpy as np

import core.common as C
import lte.fastsync as lte_fastsync
from df.consts import C_LIGHT, LTE_FS, _CAP_RATE, _RATE_NRB


_FASTSYNC_ON = [False]



def _enable_fastsync():
    """Swap in the vectorised PSS/SSS search (lte_fastsync) for the cell-gated DF loop. The PCI-gated bearing
    folds the PSS and confirms the SSS on every reading; the stock routines rebuild the SSS references tens of
    thousands of times per call, which on the field mini PC made each bearing take ~3 s instead of well under
    one. The fast versions give identical answers (lte_fastsync self-tests against the originals). Idempotent."""
    if not _FASTSYNC_ON[0]:
        try:
            lte_fastsync.install()
            _FASTSYNC_ON[0] = True
        except Exception as e:                       # noqa: BLE001
            C.warn("could not enable the fast PSS/SSS search (%s) - bearings will be slower" % e)



def _cap_rate_for(rb):
    """(capture rate, usable resource blocks) for a cell bandwidth. Unknown/None -> the 1.92 Msps centre."""
    if not rb:
        return LTE_FS, 6
    rate = _CAP_RATE.get(int(rb), 15.36e6)
    return rate, min(int(rb), _RATE_NRB[rate])



def _cell_instances(x1l, x2l, pci, offset_hz, spacing, freq_hz, cal_phase, max_inst=3):
    """At LTE rate, fold the target PCI's PSS over 5 ms on both antennas. Each distinct timing peak is one
    physical cell on that PCI+frequency (a clone transmits from elsewhere -> a second peak at a different time
    AND a different bearing). Returns a list of {phase, pci, bearing, coh, strength} strongest first."""
    import lte.sync as S
    nid2 = pci % 3
    tpl = S.pss_time(nid2)
    tpl = tpl / np.linalg.norm(tpl)
    corr = []
    for y in (x1l, x2l):
        y = np.asarray(y, dtype=np.complex128)
        if offset_hz:
            y = y * np.exp(-2j * np.pi * offset_hz * np.arange(len(y)) / S.FS)
        nf = 1 << (len(y) + len(tpl) - 2).bit_length()
        cr = np.fft.ifft(np.fft.fft(y, nf) * np.conj(np.fft.fft(tpl, nf)))[:len(y)]
        corr.append(cr)
    per = min(len(c) // S._PERIOD for c in corr)
    if per < 2:
        return []
    noise = float(np.median(np.abs(corr[0]) ** 2 + np.abs(corr[1]) ** 2)) + 1e-20   # per-sample floor
    folds = [(np.abs(c[:per * S._PERIOD]) ** 2).reshape(per, S._PERIOD).sum(axis=0) for c in corr]
    prof = folds[0] + folds[1]
    med = float(np.median(prof)) + 1e-20
    lam = C_LIGHT / freq_hz
    work = prof.copy()
    out = []
    for _ in range(max_inst):
        p = int(np.argmax(work))
        if work[p] < 3.0 * med:
            break
        idx = np.arange(p, per * S._PERIOD, S._PERIOD)
        c0, c1 = corr[0][idx], corr[1][idx]
        cross = np.vdot(c0, c1)                       # conj(c0).c1 : spatial phase between the two antennas
        denom = (np.vdot(c0, c0).real * np.vdot(c1, c1).real) ** 0.5 + 1e-20
        coh = float(abs(cross) / denom)
        dphi = math.atan2(cross.imag, cross.real) - cal_phase
        dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
        s = max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))
        det_pci = None
        try:
            nid1, score, pss_seq = S._confirm_sss(np.asarray(x1l, dtype=np.complex128), np.abs(corr[0]), p,
                                                  offset_hz, nid2)
            if score > 0:
                det_pci = 3 * nid1 + nid2
        except Exception:                            # noqa: BLE001
            det_pci = None
        # every 5 ms sync burst of this cell on its own: sample index (at S.FS), both antennas' correlation, and
        # its strength over the floor - so each burst gets its own time and bearing (df_bursts.csv)
        occ = [(int(i), complex(a), complex(b), 10 * math.log10((abs(a) ** 2 + abs(b) ** 2) / noise))
               for i, a, b in zip(idx, c0, c1)]
        out.append({"phase": p, "pci": det_pci, "bearing": math.degrees(math.asin(s)), "coh": coh,
                    "strength": float(prof[p] / med), "timing_ms": p / S.FS * 1e3, "occ": occ})
        lo, hi = max(0, p - 40), min(S._PERIOD, p + 40)
        work[lo:hi] = 0                              # blank this cell so the next loop finds a different one
    return out



def _crs_bearing(x1, x2, pci, offset_hz, rate, spacing, freq_hz, cal_phase, n_rb=None, ports=2, align=None,
                 align_win=False):
    """Bearing to ONE cell from its cell-specific reference signals (CRS) - the pilot tones every LTE cell sends
    on a fixed comb in EVERY slot. This is what "decoding helps the DF" really means: knowing the PCI tells us
    exactly which subcarriers carry this cell's pilots (comb offset = PCI mod 6), and the MIB's bandwidth tells
    us how wide that comb runs. We then have hundreds-to-thousands of known reference points per capture instead
    of the PSS's 62 subcarriers once per 5 ms, so the bearing is far steadier and lands every slot.

    We never need the pilot VALUES: both antennas receive the same transmitted pilot, so in the two-antenna
    cross-product conj(ant1)*ant2 the value cancels and only the antenna-to-antenna phase (the bearing) remains.
    Only the pilot POSITIONS are needed, and those come straight from the PCI. The slot alignment inside the
    capture buffer is unknown (each capture starts at an arbitrary moment), so we sweep it and keep the offset
    with the highest coherence. Returns {bearing, coh, n_re, align} or None."""
    import lte.cancel as K
    import scipy.fft as sf
    x1 = np.asarray(x1, dtype=np.complex64)
    x2 = np.asarray(x2, dtype=np.complex64)
    if offset_hz:
        ph = np.exp(-2j * np.pi * float(offset_hz) * np.arange(len(x1)) / float(rate)).astype(np.complex64)
        x1 = x1 * ph
        x2 = x2 * ph
    nfft, cp0, cp, slot_len = K.grid(rate)
    cap = {128: 6, 256: 15, 512: 25, 1024: 50, 1536: 75, 2048: 100}.get(nfft, 6)
    n_rb = int(min(n_rb or cap, cap))
    vshift = pci % 6
    m = np.arange(2 * n_rb)
    binmap = {}                                      # CRS pilot FFT bins at slot symbols 0 and 4 (ports 0 and 1)
    for l in (0, 4):
        s = set()
        for port in K.crs_ports_at(l, ports):
            kk = 6 * m + (K.crs_shift(port, l, 0) + vshift) % 6
            s.update(int(b) for b in K.bins_for(kk, n_rb, nfft))
        binmap[l] = np.array(sorted(s))

    def measure(off):
        slot_starts = np.arange(off, len(x1) - slot_len, slot_len)
        if len(slot_starts) < 2:
            return None
        if len(slot_starts) > 220:                   # cap the work; 220 slots (~110 ms) is plenty of pilots
            slot_starts = slot_starts[:220]
        cross, p1, p2, nre = 0j, 0.0, 0.0, 0
        for l in (0, 4):
            u = slot_starts + K.symbol_offset(l, nfft, cp0, cp)
            u = u[(u >= 0) & (u + nfft <= len(x1))]
            if len(u) == 0:
                continue
            idx = u[:, None] + np.arange(nfft)[None, :]
            a = sf.fft(x1[idx], axis=1, workers=-1)[:, binmap[l]]
            b = sf.fft(x2[idx], axis=1, workers=-1)[:, binmap[l]]
            cross += np.vdot(a, b)                    # conj(a).b : antenna-to-antenna phase, pilot value cancels
            p1 += float(np.vdot(a, a).real)
            p2 += float(np.vdot(b, b).real)
            nre += a.size
        if nre == 0 or p1 == 0 or p2 == 0:
            return None
        return cross, p1, p2, nre

    step = max(1, slot_len // 24)
    if align is None:
        offs = list(range(0, slot_len, step))         # full sweep: we do not know where the slots sit
    elif align_win:
        offs = sorted({(int(align) + d * step) % slot_len for d in range(-2, 3)})   # 5 offsets around the seed
    else:
        offs = [int(align) % slot_len]
    best = None
    for off in offs:
        r = measure(off)
        if r is None:
            continue
        cross, p1, p2, nre = r
        coh = abs(cross) / ((p1 * p2) ** 0.5 + 1e-20)
        if best is None or coh > best[0]:
            best = (coh, cross, nre, off, p1, p2)
    if best is None:
        return None
    coh, cross, nre, off, p1, p2 = best
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    lam = C_LIGHT / freq_hz
    s = max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))
    # cross (de-rotated by the cable offset) and the powers are returned too, so the caller can SUM them across
    # captures: the antenna-to-antenna phase is the same every capture, so summing averages out the noise that
    # flips a single reading across the wrap boundary near endfire.
    return {"bearing": math.degrees(math.asin(s)), "coh": float(coh), "n_re": int(nre), "align": int(off),
            "cross": complex(cross) * complex(math.cos(-cal_phase), math.sin(-cal_phase)), "p1": p1, "p2": p2}

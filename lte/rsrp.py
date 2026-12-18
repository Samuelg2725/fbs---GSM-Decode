#!/usr/bin/env python3
"""RSRP of ONE cell from a recording - the same thing a phone or modem reports, so the SDR's reading can be
compared with the modem's like for like.

RSRP (36.214 5.1.1) is the power of one resource element of the cell's reference signals (antenna port 0). It is
not the channel's total power: other cells on the same channel, traffic and noise are left out.

How: with the cell's frame start and frequency offset (from the decode), take OFDM symbol 0 of every slot, divide
each port-0 pilot by its known value (from the PCI) -> the channel at that pilot, h. Then
    RSRP = mean( Re( h[k+1] * conj(h[k]) ) )      over neighbouring pilots, after removing the timing slope
The channel hardly changes between neighbouring pilots (90 kHz apart) so the product is |h|^2, while noise and
other cells (another PCI's pilots are a different random sequence) are different at each pilot and average to
zero - no noise bias, unlike mean(|h|^2). The ratio of the two gives the cell's SINR on its pilots.

The result is in dBFS per resource element: 10*log10(RSRP / nfft^2), on the same scale as the recording's mean
level (a fully loaded carrier of N subcarriers has level = RSRP + 10*log10(N)). Take the blade's gain off and add
a learned offset to get the modem's dBm (core/gain_learn.py).

  python3 lte/rsrp.py        # self-check with synthetic cells
"""
import math
import os
import sys

import numpy as np

if __name__ == "__main__":       # run as a file: import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from lte.cancel import N_RB_MAX, bins_for, crs_sequence, grid, symbol_offset   # noqa: E402

RB_FOR_NFFT = {128: 6, 256: 15, 512: 25, 1024: 50, 1536: 75, 2048: 100}


def crs_rsrp(samples, rate, start, pci, n_rb=6, cfo_hz=0.0, max_slots=400):
    """-> {"rsrp_dbfs", "sinr_db", "slots"} or None. start = a subframe-0 start of the cell in samples (any frame;
    earlier slots are used too), n_rb = how many resource blocks round the centre to use (6 is always inside the
    cell; more = steadier, never more than the cell is wide)."""
    x = np.asarray(samples, np.complex64)
    nfft, cp0, cp, slot_len = grid(rate)
    n_rb = int(max(1, min(n_rb, RB_FOR_NFFT.get(nfft, n_rb))))
    if start is None or len(x) < slot_len:
        return None
    if abs(cfo_hz) >= 1:
        x = x * np.exp(-2j * np.pi * float(cfo_hz) * np.arange(len(x)) / float(rate)).astype(np.complex64)
    js = np.arange(-(int(start) // slot_len), (len(x) - int(start)) // slot_len)
    s0 = int(start) + js * slot_len
    ok = s0 >= 0
    js, s0 = js[ok], s0[ok]
    if len(js) > max_slots:
        js, s0 = js[:max_slots], s0[:max_slots]
    if len(js) == 0:
        return None
    m = np.arange(2 * n_rb)
    mprime = m + N_RB_MAX - n_rb
    prods, mags = [], []
    for l, v in ((0, 0), (4, 3)):                            # port 0 pilots: slot symbols 0 and 4
        at = s0 + symbol_offset(l, nfft, cp0, cp)
        good = at + nfft <= len(x)
        if not np.any(good):
            continue
        b = bins_for(6 * m + (v + pci % 6) % 6, n_rb, nfft)
        spec = np.fft.fft(x[at[good][:, None] + np.arange(nfft)[None, :]], axis=1)[:, b]
        ref = np.stack([crs_sequence(pci, int(j % 20), l)[mprime] for j in js[good]])
        h = spec / ref
        prods.append((h[:, 1:] * np.conj(h[:, :-1])).ravel())
        mags.append((np.abs(h) ** 2).ravel())
    if not prods:
        return None
    prod = np.concatenate(prods)
    # ONE timing slope for the whole recording (the timing does not move in it): fitting it per slot would line up
    # the noise of each slot as well and read too high under a stronger cell
    slope = np.angle(np.sum(prod))
    coh = float(np.mean(np.real(prod * np.exp(-1j * slope))))
    tot = float(np.mean(np.concatenate(mags)))
    n = len(prod)
    if coh <= 0 or tot <= 0:
        return None
    sinr = coh / max(tot - coh, tot * 1e-4)
    # the reading's own scatter: (noise + interference) / sqrt(pilot pairs); under ~1.5 dB of it = usable
    spread = max(tot - coh, 0.0) / math.sqrt(n)
    return {"rsrp_dbfs": round(10 * math.log10(coh / nfft ** 2), 1), "sinr_db": round(10 * math.log10(sinr), 1),
            "slots": int(len(js)), "reliable": spread < 0.4 * coh}


if __name__ == "__main__":
    from lte.cancel import _synth
    rate, n_rb = 15.36e6, 50
    nfft = grid(rate)[0]
    ok = True
    # _synth: pilots of amplitude `gain` through a 2-tap channel (1 and 0.4j) -> |H|^2 = 1.16 gain^2 on average
    # (strong, weak, noise, resource blocks used, must be reliable and right): the target 10 dB under a
    # stronger cell, alone, and 20 dB under (too far down to measure in 0.1 s - it must say so, not mislead)
    for g_strong, g_weak, noise, rb, must in ((1.0, 0.3, 0.002, 50, True), (1.0, 0.3, 0.002, 6, False),
                                              (0.05, 1.0, 0.01, 6, True), (1.0, 0.1, 0.002, 50, False)):
        want = 10 * math.log10(1.16 * g_weak ** 2 / nfft ** 2)
        a = _synth(rate, 311, n_rb, 2, 0.1, 1234, g_strong, cfo_hz=150.0, data_load=0.3, seed=1)
        w = _synth(rate, 199, n_rb, 2, 0.1, 5000, g_weak, cfo_hz=150.0, data_load=0.3, seed=2)
        rng = np.random.default_rng(3)
        mix = a + w + ((rng.normal(size=len(a)) + 1j * rng.normal(size=len(a))) * noise).astype(np.complex64)
        r = crs_rsrp(mix, rate, 5000, 199, n_rb=rb, cfo_hz=150.0)
        right = r is not None and abs(r["rsrp_dbfs"] - want) < 1.5
        good = (right and r["reliable"]) if must else (right or not r or not r["reliable"])
        ok &= good
        print("PCI 199 at %.2f under PCI 311 at %.2f, %d RB: RSRP %.1f dBFS (true %.1f), SINR %.1f dB, %s  %s" % (
            g_weak, g_strong, rb, r["rsrp_dbfs"] if r else float("nan"), want, r["sinr_db"] if r else float("nan"),
            "reliable" if r and r["reliable"] else "flagged unreliable", "OK" if good else "OFF"))
    # the same cell 10 dB louder reads 10 dB higher (what the gain does)
    c1 = _synth(rate, 42, n_rb, 2, 0.1, 777, 0.1, data_load=0.5, seed=5)
    r1, r2 = crs_rsrp(c1, rate, 777, 42, 50), crs_rsrp(c1 * math.sqrt(10), rate, 777, 42, 50)
    lin = r1 and r2 and abs(r2["rsrp_dbfs"] - r1["rsrp_dbfs"] - 10) < 0.2
    ok &= bool(lin)
    print("10 dB more signal -> %.1f dB more RSRP  %s" % (r2["rsrp_dbfs"] - r1["rsrp_dbfs"], "OK" if lin else "OFF"))
    print("OK" if ok else "CHECK")
    sys.exit(0 if ok else 1)

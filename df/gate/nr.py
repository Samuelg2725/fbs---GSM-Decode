"""5G: find ONE gNB (by PCI) in a two-antenna capture - its SS/PBCH blocks, beams named."""
import math

import numpy as np

from df.consts import NR_PSS_THR
from df.dsp import _dc_notch


def _nr_scs_for(freq_mhz):
    """SS/PBCH subcarrier spacing (kHz) on this frequency: 30 kHz in the TDD mid-bands (n77/n78/n40), 15 below."""
    import nr_decode as N
    b = N.band_of(freq_mhz)
    if b and b in N.BANDS:
        return N.BANDS[b]["scs"], b
    return (30 if freq_mhz > 2300 else 15), None



class _NRSlice(object):
    """Just enough of nr_decode.Band for its PSS correlation / SSB grid code: a capture taken at exactly
    256 x the SSB subcarrier spacing, centred on the SSB, so no resampling is needed."""

    def __init__(self, xs, scs_khz):
        self.scs = scs_khz * 1e3
        self.nfft = 256
        self.rate = self.nfft * self.scs
        self.m = self.nx = len(xs[0])
        self._y = list(xs)
        self.spec = [np.fft.fft(x) for x in xs]
        self.off_hz = 0.0

    def y(self):
        return self._y



def _nr_ssb_bursts(x1, x2, pci, scs_khz, freq_hz, spacing, lam, cal_phase, thr=NR_PSS_THR):
    """Every SS/PBCH block of THIS PCI in a two-antenna capture -> list of dicts (sample index, SNR dB, per-burst
    bearing, cross vector, powers). The PSS finds N_ID2 = PCI mod 3 candidates; the SSS must then say N_ID1 =
    PCI div 3, so another gNB on the same channel (any other PCI) never feeds the bearing. The bearing of a block
    uses all 4 of its OFDM symbols (PSS, SSS, PBCH) on the 240 SSB subcarriers of both antennas."""
    import nr_decode as N
    # we tune exactly to the SSB centre, so the radio's own LO leakage sits in the middle of the block - and it is the
    # SAME on both antennas (one shared LO), so on a weak cell it reads as a source dead ahead (0 deg, low confidence).
    # Remove each antenna's mean, and leave the few subcarriers around the centre out of the bearing.
    x1, x2 = _dc_notch(x1, 256 * scs_khz * 1e3, scs_khz * 250.0), _dc_notch(x2, 256 * scs_khz * 1e3, scs_khz * 250.0)
    band = _NRSlice([x1, x2], scs_khz)
    nid1, nid2 = pci // 3, pci % 3
    keep = np.ones(240)
    keep[117:124] = 0.0
    corr = [c for c in N.correlate(band) if c[0] == nid2][0][1]
    peaks = N.find_peaks(corr, thr, band.nfft, max_peaks=400)
    out = []
    for t, ratio in peaks:
        grids = N.ssb_grids(band, t, freq_hz)
        if grids is None:
            continue
        cand = N.sss_detect(grids, nid2, keep=3)
        if not cand or cand[0][0] != nid1:
            continue                                 # a different gNB that shares N_ID2 - not our target
        g1, g2 = grids[0] * keep, grids[1] * keep
        cross = complex(np.vdot(g1, g2))             # sum conj(RX1) * RX2 over the block (centre left out)
        p1 = float(np.vdot(g1, g1).real)
        p2 = float(np.vdot(g2, g2).real)
        dphi = math.atan2(cross.imag, cross.real) - cal_phase
        dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
        br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
        out.append({"t": t, "snr": 10 * math.log10(max(ratio, 1e-3)), "bearing": br, "dphi": dphi,
                    "cross": cross, "p1": p1, "p2": p2, "coh": abs(cross) / ((p1 * p2) ** 0.5 + 1e-30)})
    out.sort(key=lambda d: d["t"])
    _nr_label_beams(out, band.rate)
    return out



def _nr_label_beams(bursts, rate):
    """Name each block by its place in the 5 ms SSB burst set ("beam 1".."beam 8"): a gNB sends its blocks one
    after another on different beams at fixed positions in the half frame, so the same position = the same beam
    from one capture to the next. Positions are ordered starting after the largest empty gap."""
    if not bursts:
        return
    hf = rate * 0.005
    pos = [(b["t"] % hf) for b in bursts]
    tol = rate * 60e-6                               # blocks are >= ~140 us apart; 60 us groups the same slot
    centres = []
    for p in sorted(pos):
        for i, c in enumerate(centres):
            if min(abs(p - c), hf - abs(p - c)) < tol:
                break
        else:
            centres.append(p)
    centres.sort()
    if len(centres) > 1:
        gaps = [((centres[(i + 1) % len(centres)] - centres[i]) % hf, i) for i in range(len(centres))]
        start = (max(gaps)[1] + 1) % len(centres)
        centres = centres[start:] + centres[:start]
    for b, p in zip(bursts, pos):
        k = min(range(len(centres)), key=lambda i: min(abs(p - centres[i]), hf - abs(p - centres[i])))
        b["beam"] = k + 1

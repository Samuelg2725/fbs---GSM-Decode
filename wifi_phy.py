#!/usr/bin/env python3
"""Wi-Fi (802.11) physical layer for wifi_decode.py: finds Wi-Fi frames in a recording and decodes them.

  DSSS (802.11b, 2.4 GHz, 22 Msps recording): 1 and 2 Mbps with the long preamble - the rate almost every
       2.4 GHz access point sends its beacons at.
  OFDM (802.11a/g "legacy" format, 20 Msps recording): 6 to 54 Mbps - every 5 GHz beacon, and the 2.4 GHz
       beacons of networks that have the old 802.11b rates turned off. Newer formats (802.11n/ac/ax) start with
       the same legacy preamble but their data is not decoded here (beacons never use them).

Only frames whose checksum (FCS, CRC-32) is correct are returned, so nothing returned is a guess.
Also a transmitter for both formats (used by the self-test only).
"""
import zlib

import numpy as np

# --------------------------------------------------------------------------------------------- common helpers


def crc_ok(psdu):
    return len(psdu) >= 14 and (zlib.crc32(psdu[:-4]) & 0xffffffff) == int.from_bytes(psdu[-4:], "little")


def bits_to_bytes(bits):
    """Bits, least significant first in each byte (the 802.11 order) -> bytes."""
    b = np.asarray(bits[:len(bits) // 8 * 8], np.uint8).reshape(-1, 8)
    return bytes((b.astype(np.uint32) << np.arange(8)).sum(axis=1).astype(np.uint8))


def bytes_to_bits(data):
    a = np.frombuffer(bytes(data), np.uint8)
    return ((a[:, None] >> np.arange(8)) & 1).astype(np.uint8).ravel()


def with_fcs(frame):
    return bytes(frame) + (zlib.crc32(bytes(frame)) & 0xffffffff).to_bytes(4, "little")


def _windowed_sum(v, w):
    """Sum of every w consecutive values (running sum), without the extra copy of a concatenate."""
    c = np.empty(len(v) + 1, np.result_type(v.dtype, np.float64))
    c[0] = 0
    np.cumsum(v, out=c[1:])
    return c[w:] - c[:-w]


def _barker_filter(x, sps):
    """c[n] = sum over m of x[n+m] * repeat(BARKER, sps)[m] (zero past the end) - the matched filter for one Barker
    symbol, done as sps-sample box sums and 11 signed shifted adds: the same numbers as an FFT convolution, several
    times faster on a long recording."""
    n = len(x)
    L = 11 * sps
    xp = np.zeros(n + L, np.complex64)
    xp[:n] = x
    box = xp[:n + L - sps + 1].copy()
    for j in range(1, sps):
        box += xp[j:n + L - sps + 1 + j]
    c = np.zeros(n, np.complex64)
    for k, bk in enumerate(BARKER):
        seg = box[k * sps:k * sps + n]
        if bk > 0:
            c += seg
        else:
            c -= seg
    return c


# ---------------------------------------------------------------------------------------- DSSS (802.11b)

DSSS_RATE = 22e6                       # 2 samples per chip (11 Mchip/s)
BARKER = np.array([1, -1, 1, 1, -1, 1, 1, 1, -1, -1, -1], np.float32)
SFD_BITS = np.array([int(c) for c in "0000010111001111"], np.uint8)     # 0xF3A0, least significant bit first
DSSS_SIGNAL = {0x0A: 1, 0x14: 2, 0x37: 5.5, 0x6E: 11}                  # SIGNAL field -> Mbps


def _descramble_b(s):
    """802.11b self-synchronising descrambler (x^7 + x^4 + 1)."""
    s = np.asarray(s, np.uint8)
    out = s.copy()
    out[7:] = s[7:] ^ s[3:-4] ^ s[:-7]
    return out


def _scramble_b(d, state=(1, 1, 0, 1, 1, 0, 0)):
    d = np.asarray(d, np.uint8)
    hist = list(state)                 # hist[-1] = previous output, hist[-4], hist[-7]
    out = np.empty_like(d)
    for i, b in enumerate(d):
        o = b ^ hist[-4] ^ hist[-7]
        out[i] = o
        hist.append(o)
        hist.pop(0)
    return out


def _crc16_bits(bits32):
    """802.11b PLCP header CRC (CCITT x^16+x^12+x^5+1, preset ones, sent inverted, x^15 first)."""
    reg = 0xFFFF
    for b in bits32:
        fb = ((reg >> 15) & 1) ^ int(b)
        reg = (reg << 1) & 0xFFFF
        if fb:
            reg ^= 0x1021
    crc = (~reg) & 0xFFFF
    return np.array([(crc >> (15 - i)) & 1 for i in range(16)], np.uint8)


def _val(bits):
    return int(sum(int(b) << i for i, b in enumerate(bits)))


def dsss_decode(x, fs=DSSS_RATE):
    """802.11b frames in a recording (22 Msps) -> list of {psdu, start, rate, snr_db, level_db, kind}."""
    x = np.asarray(x, np.complex64)
    sps = int(round(fs / 11e6))
    sym = 11 * sps
    if len(x) < sym * 400:
        return []
    tpl = np.repeat(BARKER, sps).astype(np.complex64)
    c = _barker_filter(x, sps)                                 # c[n] = sum x[n+m] tpl[m]
    e = _windowed_sum(np.abs(x).astype(np.float64) ** 2, sym)
    n = min(len(c), len(e))
    q = (np.abs(c[:n]) ** 2) / (len(tpl) * e[:n] + 1e-20)    # 1 = a clean Barker symbol starting here
    q[e[:n] < 1e-12] = 0
    frames = []
    cand = np.flatnonzero(q > 0.45)
    pos = 0
    while True:
        i = np.searchsorted(cand, pos)
        if i >= len(cand):
            break
        p = int(cand[i])
        p0 = p + int(np.argmax(q[p:p + sym]))
        idx = p0 + sym * np.arange(16)
        if idx[-1] + 2 >= n or np.mean(q[idx]) < 0.3:
            pos = p + sym
            continue
        r, end = _dsss_burst(x, c, q, n, p0, sym)
        if r is not None:
            frames.append(r)
        pos = max(end, p + sym)
    return frames


def _dsss_burst(x, c, q, n, p0, sym, max_syms=20000):
    """Follow one burst symbol by symbol (timing re-checked every 8 symbols) and decode it."""
    pos, syms, qs = [], [], []
    cur, weak = p0, 0
    while cur + 8 * sym + 2 < n and len(syms) < max_syms:
        base = cur + sym * np.arange(8)
        scores = [q[base + d].sum() for d in (-1, 0, 1)]
        base = base + (-1, 0, 1)[int(np.argmax(scores))]
        pos.append(base)
        syms.append(c[base])
        qs.append(q[base])
        if q[base].mean() < 0.12:
            weak += 1
            if weak >= 2:
                break
        else:
            weak = 0
        cur = int(base[-1]) + sym
    end = cur
    if not syms:
        return None, end
    pos = np.concatenate(pos)
    s = np.concatenate(syms)
    if len(s) < 200:
        return None, end
    z = s[1:] * np.conj(s[:-1])                 # phase change between symbols (DBPSK: 0 or pi)
    theta = np.angle(np.sum((z[:min(len(z), 120)] / (np.abs(z[:min(len(z), 120)]) + 1e-20)) ** 2)) / 2
    zr = z * np.exp(-1j * theta)
    bits = (zr.real < 0).astype(np.uint8)       # bits[i] is carried by symbol i+1
    d = _descramble_b(bits)
    # start-of-frame delimiter, within the first ~150 bits (the 128-bit sync may be partly missed)
    lim = min(len(d) - 16 - 48, 200)
    h = None
    for k in range(7, lim):
        if d[k] == 0 and np.array_equal(d[k:k + 16], SFD_BITS):
            h = k + 16
            break
    if h is None:
        return None, end
    hdr = d[h:h + 48]
    crc = _crc16_bits(hdr[:32])
    if not (np.array_equal(crc, hdr[32:]) or np.array_equal(crc[::-1], hdr[32:])):
        return None, end
    signal, length_us = _val(hdr[:8]), _val(hdr[16:32])
    rate = DSSS_SIGNAL.get(signal)
    if rate == 1:
        nbytes = length_us // 8
        psdu_bits = d[h + 48:h + 48 + 8 * nbytes]
    elif rate == 2:
        nbytes = length_us * 2 // 8
        zz = zr[h + 48:h + 48 + 4 * nbytes]
        k = np.round(np.angle(zz) / (np.pi / 2)).astype(int) % 4     # 0, +90, 180, -90 degrees
        dib = np.array([[0, 0], [0, 1], [1, 1], [1, 0]], np.uint8)[k].ravel()
        scr = np.concatenate([bits[:h + 48], dib])
        psdu_bits = _descramble_b(scr)[h + 48:h + 48 + 8 * nbytes]
    else:
        return None, end                          # 5.5 / 11 Mbps (CCK): data frames, never beacons
    if nbytes < 14 or len(psdu_bits) < 8 * nbytes:
        return None, end
    psdu = bits_to_bytes(psdu_bits)
    if not crc_ok(psdu):
        return None, end
    # SNR from the despread symbols of the preamble and header (their bits are now known): remove the data and
    # frequency-offset phase, then signal = |mean|^2, noise = spread around it; per chip (22 MHz) = / 11
    k_end = min(len(s), h + 48 + 1)
    ph = np.concatenate([[0.0], np.cumsum(np.pi * bits[:k_end - 1] + theta)])
    r = s[:k_end] * np.exp(-1j * ph)
    seg_r = r[max(0, k_end - 160):k_end]
    mu = np.mean(seg_r)
    var = np.mean(np.abs(seg_r - mu) ** 2) + 1e-20
    snr_db = 10 * np.log10(max(abs(mu) ** 2 / var / 11.0, 1e-3))
    start = int(pos[min(h + 1, len(pos) - 1)]) - 144 * sym          # the long preamble + header take 192 us
    seg = x[max(0, int(pos[0])):int(pos[-1]) + sym]
    level = 10 * np.log10(float(np.mean(np.abs(seg) ** 2)) + 1e-20)
    return {"kind": "DSSS", "psdu": psdu, "start": start, "rate": rate, "snr_db": snr_db,
            "level_db": level, "cfo_hz": theta / (2 * np.pi * 1e-6)}, end


def dsss_tx(psdu, rate=1, fs=DSSS_RATE):
    """One 802.11b frame (long preamble) -> complex baseband at fs (test only)."""
    signal = {1: 0x0A, 2: 0x14}[rate]
    length_us = len(psdu) * 8 // rate
    hdr = np.concatenate([bytes_to_bits([signal]), bytes_to_bits([0x04]),
                          np.array([(length_us >> i) & 1 for i in range(16)], np.uint8)])
    hdr = np.concatenate([hdr, _crc16_bits(hdr)])
    pre = np.concatenate([np.ones(128, np.uint8), SFD_BITS, hdr])
    data = bytes_to_bits(psdu)
    scr = _scramble_b(np.concatenate([pre, data]))
    phases = [0.0]
    for b in scr[:len(pre)]:
        phases.append(phases[-1] + np.pi * b)
    sd = scr[len(pre):]
    if rate == 1:
        for b in sd:
            phases.append(phases[-1] + np.pi * b)
    else:
        table = {(0, 0): 0.0, (0, 1): np.pi / 2, (1, 1): np.pi, (1, 0): -np.pi / 2}
        for i in range(0, len(sd), 2):
            phases.append(phases[-1] + table[(int(sd[i]), int(sd[i + 1]))])
    sps = int(round(fs / 11e6))
    chips = np.repeat(BARKER, sps)
    return (np.exp(1j * np.array(phases[1:]))[:, None] * chips[None, :]).ravel().astype(np.complex64) * 0.5


# ---------------------------------------------------------------------------------------- OFDM (802.11a/g)

OFDM_RATE = 20e6
OFDM_DETECT = 0.45                     # preamble detection: short-training autocorrelation (about SNR -1 dB)
# long training sequence, subcarriers -32..31 (gr-ieee802-11's table, which matches the standard)
LONG = np.array([0, 0, 0, 0, 0, 0, 1, 1, -1, -1, 1, 1, -1, 1, -1, 1, 1, 1, 1, 1, 1, -1, -1, 1, 1, -1, 1, -1, 1, 1,
                 1, 1, 0, 1, -1, -1, 1, 1, -1, 1, -1, 1, -1, -1, -1, -1, -1, 1, 1, -1, -1, 1, -1, 1, -1, 1, 1, 1, 1,
                 0, 0, 0, 0, 0], np.float64)
_SHORT_K = {-24: 1, -20: -1, -16: 1, -12: -1, -8: -1, -4: 1, 4: -1, 8: -1, 12: 1, 16: 1, 20: 1, 24: 1}
PILOT_K = np.array([-21, -7, 7, 21])
PILOT_V = np.array([1, 1, 1, -1], np.float64)
DATA_K = np.array([k for k in range(-26, 27) if k not in (0, -21, -7, 7, 21)])
USED_K = np.array([k for k in range(-26, 27) if k != 0])
# RATE field -> (Mbps, bits per subcarrier, data bits per symbol, coding rate)
OFDM_RATES = {0x0D: (6, 1, 24, "1/2"), 0x0F: (9, 1, 36, "3/4"), 0x05: (12, 2, 48, "1/2"), 0x07: (18, 2, 72, "3/4"),
              0x09: (24, 4, 96, "1/2"), 0x0B: (36, 4, 144, "3/4"), 0x01: (48, 6, 192, "2/3"),
              0x03: (54, 6, 216, "3/4")}
_PUNCT = {"1/2": np.array([1, 1], bool), "2/3": np.array([1, 1, 1, 0], bool),
          "3/4": np.array([1, 1, 1, 0, 0, 1], bool)}


def _bins(ks):
    return np.asarray(ks) % 64


def _scrambler_seq(state, n):
    out = np.empty(n, np.uint8)
    for i in range(n):
        fb = ((state >> 6) ^ (state >> 3)) & 1
        out[i] = fb
        state = ((state << 1) & 0x7E) | fb
    return out


POLARITY = 1.0 - 2.0 * _scrambler_seq(0x7F, 127)
_LONG_BY_BIN = np.zeros(64)
for _i, _k in enumerate(range(-32, 32)):
    _LONG_BY_BIN[_k % 64] = LONG[_i]
LTF_TIME = np.fft.ifft(_LONG_BY_BIN).astype(np.complex64)


def _perm(ncbps, nbpsc):
    """Interleaver: coded bit k of a symbol is sent at position perm[k]."""
    s = max(nbpsc // 2, 1)
    k = np.arange(ncbps)
    i = (ncbps // 16) * (k % 16) + k // 16
    return s * (i // s) + (i + ncbps - (16 * i // ncbps)) % s


def _parity(v):
    return bin(v).count("1") & 1


_PRED = np.zeros((64, 2), np.int64)
_SA = np.zeros((64, 2))
_SB = np.zeros((64, 2))
for _ns in range(64):
    for _x in range(2):
        _m = (_ns >> 1) | (_x << 5)
        _s7 = ((_m << 1) | (_ns & 1)) & 0x7F
        _PRED[_ns, _x] = _m
        _SA[_ns, _x] = 2 * _parity(_s7 & 0o155) - 1
        _SB[_ns, _x] = 2 * _parity(_s7 & 0o117) - 1


def viterbi(la, lb, terminated):
    """Rate-1/2 K=7 decoder (generators 133/171). la, lb: soft values of the two coded bits (positive = 1)."""
    nb = len(la)
    metric = np.full(64, -1e18)
    metric[0] = 0.0
    dec = np.empty((nb, 64), np.uint8)
    ar = np.arange(64)
    for t in range(nb):
        cand = metric[_PRED] + _SA * la[t] + _SB * lb[t]
        x = (cand[:, 1] > cand[:, 0]).astype(np.uint8)
        dec[t] = x
        metric = cand[ar, x]
        metric -= metric.max()
    s = 0 if terminated else int(np.argmax(metric))
    out = np.empty(nb, np.uint8)
    for t in range(nb - 1, -1, -1):
        out[t] = s & 1
        s = int(_PRED[s, dec[t, s]])
    return out


def _depuncture(llr, rate, nbits):
    mask = np.tile(_PUNCT[rate], (2 * nbits) // len(_PUNCT[rate]) + 1)[:2 * nbits]
    full = np.zeros(2 * nbits)
    m = int(mask.sum())
    full[mask] = llr[:m] if len(llr) >= m else np.concatenate([llr, np.zeros(m - len(llr))])
    return full[0::2], full[1::2]


def _demap(z, nbpsc, w):
    """Soft bits (positive = 1) of equalised subcarriers z, weighted by the channel strength w."""
    if nbpsc == 1:
        out = z.real[:, None]
    elif nbpsc == 2:
        out = np.stack([z.real, z.imag], axis=1) * np.sqrt(2)
    elif nbpsc == 4:
        i, q = z.real * np.sqrt(10), z.imag * np.sqrt(10)
        out = np.stack([i, 2 - np.abs(i), q, 2 - np.abs(q)], axis=1)
    else:
        i, q = z.real * np.sqrt(42), z.imag * np.sqrt(42)
        out = np.stack([i, 4 - np.abs(i), 2 - np.abs(np.abs(i) - 4),
                        q, 4 - np.abs(q), 2 - np.abs(np.abs(q) - 4)], axis=1)
    return (out * w[:, None]).ravel()


class _Packet(object):
    """One OFDM packet: timing, frequency offset and channel from its preamble, on one or more antennas (the
    antennas share the radio's clock, so one timing and offset; each has its own channel and noise, and their
    subcarriers are combined by maximum-ratio combining)."""

    def __init__(self, xs, r, fs):
        self.ok = False
        self.xs, self.r, self.fs = xs, r, fs
        segs = [x[r:r + 520] for x in xs]
        if any(len(g) < 520 for g in segs):
            return
        ac = sum((g[:-16] * np.conj(g[16:]))[16:120].sum() for g in segs)      # channel phase cancels
        f_c = -np.angle(ac) * fs / (2 * np.pi * 16)
        rot = np.exp(-2j * np.pi * f_c * np.arange(520) / fs)
        ys = [g * rot for g in segs]
        cr = sum(np.abs(np.correlate(y[100:420], LTF_TIME, mode="valid")) for y in ys)
        if len(cr) <= 64:
            return
        both = cr[:-64] + cr[64:]
        t = 100 + int(np.argmax(both))
        v = sum(np.sum(y[t:t + 64] * np.conj(y[t + 64:t + 128])) for y in ys)
        self.cfo = f_c - np.angle(v) * fs / (2 * np.pi * 64)
        self.t = r + t - 2                         # FFT window 2 samples early (inside the cyclic prefix)
        ub = _bins(USED_K)
        lk = _LONG_BY_BIN[ub]
        self.H, self.noise = [], []
        for a in range(len(xs)):
            y1, y2 = self._fft(a, self.t), self._fft(a, self.t + 64)
            if y1 is None or y2 is None:
                return
            h = np.zeros(64, np.complex128)
            h[ub] = (y1[ub] + y2[ub]) / 2 * lk
            self.H.append(h)
            self.noise.append(np.mean(np.abs(y1[ub] - y2[ub]) ** 2) / 2 + 1e-20)
        self.den = sum(np.abs(h) ** 2 / n for h, n in zip(self.H, self.noise))      # combined SNR per subcarrier
        self.snr_db = 10 * np.log10(np.mean(self.den[ub]) + 1e-12)
        if np.any(self.den[ub] <= 0):
            return
        self.ok = True

    def _fft(self, a, start):
        x = self.xs[a]
        if start < 0 or start + 64 > len(x):
            return None
        n = np.arange(start, start + 64)
        return np.fft.fft(x[start:start + 64] * np.exp(-2j * np.pi * self.cfo * (n - self.r) / self.fs))

    def symbol(self, i, nbpsc):
        """Soft bits of OFDM symbol i after the long training (0 = SIGNAL), de-interleaved."""
        num = np.zeros(64, np.complex128)
        for a in range(len(self.xs)):
            y = self._fft(a, self.t + 128 + 80 * i + 16)
            if y is None:
                return None
            num += np.conj(self.H[a]) * y / self.noise[a]
        den = np.where(self.den == 0, 1, self.den)
        z = num / den
        pil = z[_bins(PILOT_K)] * PILOT_V * POLARITY[i % 127]
        c0 = np.angle(np.sum(pil))
        res = np.angle(pil * np.exp(-1j * c0))
        b = float(np.sum(res * PILOT_K) / np.sum(PILOT_K ** 2))
        zd = z[_bins(DATA_K)] * np.exp(-1j * (c0 + b * DATA_K))
        llr = _demap(zd, nbpsc, self.den[_bins(DATA_K)])
        return llr[_perm(48 * nbpsc, nbpsc)]

    def signal(self):
        llr = self.symbol(0, 1)
        if llr is None:
            return None
        la, lb = _depuncture(llr, "1/2", 24)
        b = viterbi(la, lb, terminated=True)
        if np.any(b[18:]) or (int(b[:17].sum()) & 1) != int(b[17]):
            return None
        # RATE is sent R1 first = most significant bit first (6 Mbps: 1101 -> 0x0D); LENGTH least significant first
        rate = (int(b[0]) << 3) | (int(b[1]) << 2) | (int(b[2]) << 1) | int(b[3])
        length = _val(b[5:17])
        if rate not in OFDM_RATES or length < 14:
            return None
        return rate, length

    def data(self, rate, length, prefix_bytes=None):
        mbps, nbpsc, ndbps, cr = OFDM_RATES[rate]
        nsym = -(-(16 + 8 * length + 6) // ndbps)
        if prefix_bytes is not None:                   # only the start of the frame (its type), quickly
            nsym = min(nsym, -(-(16 + 8 * prefix_bytes + 48) // ndbps))
        llrs = []
        for i in range(nsym):
            s_ = self.symbol(i + 1, nbpsc)
            if s_ is None:
                return None
            llrs.append(s_)
        llr = np.concatenate(llrs)
        nbits = nsym * ndbps
        la, lb = _depuncture(llr, cr, nbits)
        bits = viterbi(la, lb, terminated=False)
        state = 0
        for i in range(7):
            state = ((state << 1) & 0x7E) | int(bits[i])
        seq = np.concatenate([bits[:7], _scrambler_seq(state, nbits - 7)])
        d = bits ^ seq
        n = prefix_bytes if prefix_bytes is not None else length
        return bits_to_bytes(d[16:16 + 8 * n])


def ofdm_decode(x, fs=OFDM_RATE, want=None, stats=None, want_bytes=10):
    """802.11a/g frames in a recording (20 Msps) -> list of {psdu, start, rate, snr_db, level_db, cfo_hz, kind}.
    x: one antenna's samples, or a list of antennas (same radio, combined per packet).
    want(first_bytes) -> bool: decode the whole frame only when its first bytes pass (e.g. beacons only).
    want_bytes: how many first bytes want() is given (default 10; 16 reaches the transmitter address).
    stats (dict, optional) is filled with counts: packets (Wi-Fi preambles found), signal (their header
    decoded), wanted (beacons / probe responses), decoded (checksum correct) - to tell 'nothing on this channel'
    from 'Wi-Fi here but too weak'."""
    xs = [np.asarray(v, np.complex64) for v in (x if isinstance(x, (list, tuple)) else [x])]
    n0 = min(len(v) for v in xs)
    xs = [v[:n0] for v in xs]
    if stats is not None:
        for k in ("packets", "signal", "wanted", "decoded"):
            stats.setdefault(k, 0)
        stats.setdefault("snr", [])
    if n0 < 2000:
        return []
    asum = psum = fsum = None
    for v in xs:
        prod = v[:-16] * np.conj(v[16:])
        a = np.abs(_windowed_sum(prod.astype(np.complex128), 48))
        p = _windowed_sum((np.abs(v[16:]) ** 2).astype(np.float64), 48)
        n = min(len(a), len(p))
        a, p = a[:n], p[:n]
        asum = a if asum is None else asum + a
        psum = p if psum is None else psum + p
        med = np.median(p[::8])                       # noise floor: every 8th value is plenty for the median
        fsum = med if fsum is None else fsum + med
    good = (asum > OFDM_DETECT * psum) & (psum > 1.6 * (fsum + 1e-20))
    # runs of the short-training pattern at least 64 samples long
    edges = np.diff(np.concatenate([[0], good.astype(np.int8), [0]]))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    frames = []
    busy_until = 0
    for s0, e0 in zip(starts, ends):
        if e0 - s0 < 64 or s0 < busy_until:
            continue
        pk = _Packet(xs, int(s0), fs)
        if not pk.ok:
            continue
        if stats is not None:
            stats["packets"] += 1
            stats["snr"].append(float(pk.snr_db))
        sig = pk.signal()
        if sig is None:
            continue
        if stats is not None:
            stats["signal"] += 1
        rate, length = sig
        mbps, nbpsc, ndbps, cr = OFDM_RATES[rate]
        nsym = -(-(16 + 8 * length + 6) // ndbps)
        busy_until = pk.t + 128 + 80 * (nsym + 1)
        if want is not None:
            head = pk.data(rate, length, prefix_bytes=min(length, want_bytes))
            if head is None or not want(head):
                continue
        if stats is not None:
            stats["wanted"] += 1
        psdu = pk.data(rate, length)
        if psdu is None or not crc_ok(psdu):
            continue
        if stats is not None:
            stats["decoded"] += 1
        seg = xs[0][int(s0):int(busy_until)]
        frames.append({"kind": "OFDM", "psdu": psdu, "start": int(s0), "rate": mbps, "snr_db": float(pk.snr_db),
                       "level_db": 10 * np.log10(float(np.mean(np.abs(seg) ** 2)) + 1e-20), "cfo_hz": pk.cfo})
    return frames


def ofdm_tx(psdu, mbps=6, seed=0x5D):
    """One 802.11a/g frame -> complex baseband at 20 Msps (test only)."""
    rate = [k for k, v in OFDM_RATES.items() if v[0] == mbps][0]
    _m, nbpsc, ndbps, cr = OFDM_RATES[rate]
    length = len(psdu)

    def encode(bits):
        st, out = 0, []
        for b in bits:
            st = ((st << 1) & 0x7E) | int(b)
            out += [_parity(st & 0o155), _parity(st & 0o117)]
        return np.array(out, np.uint8)

    def ofdm_sym(cbits, nb, i):
        ncbps = 48 * nb
        inter = np.empty(ncbps, np.uint8)
        inter[_perm(ncbps, nb)] = cbits
        g = inter.reshape(48, nb)
        if nb == 1:
            pts = 2.0 * g[:, 0] - 1
        elif nb == 2:
            pts = ((2.0 * g[:, 0] - 1) + 1j * (2.0 * g[:, 1] - 1)) / np.sqrt(2)
        else:
            lv = {4: {(0, 0): -3, (0, 1): -1, (1, 1): 1, (1, 0): 3},
                  6: {(0, 0, 0): -7, (0, 0, 1): -5, (0, 1, 1): -3, (0, 1, 0): -1, (1, 1, 0): 1, (1, 1, 1): 3,
                      (1, 0, 1): 5, (1, 0, 0): 7}}[nb]
            h = nb // 2
            pts = (np.array([lv[tuple(r[:h])] for r in g]) + 1j * np.array([lv[tuple(r[h:])] for r in g])) / \
                np.sqrt({4: 10, 6: 42}[nb])
        f = np.zeros(64, np.complex128)
        f[_bins(DATA_K)] = pts
        f[_bins(PILOT_K)] = PILOT_V * POLARITY[i % 127]
        t = np.fft.ifft(f)
        return np.concatenate([t[-16:], t])

    stf_f = np.zeros(64, np.complex128)
    for k, v in _SHORT_K.items():
        stf_f[k % 64] = v * (1 + 1j) * np.sqrt(13 / 6.0)
    stf = np.fft.ifft(stf_f)
    stf = np.tile(stf, 3)[:160]
    ltf = np.concatenate([LTF_TIME[-32:], LTF_TIME, LTF_TIME])
    sig_bits = np.array([(rate >> (3 - i)) & 1 for i in range(4)] + [0] + [(length >> i) & 1 for i in range(12)],
                        np.uint8)
    sig_bits = np.concatenate([sig_bits, [int(sig_bits.sum()) & 1], np.zeros(6, np.uint8)])
    syms = [ofdm_sym(encode(sig_bits), 1, 0)]
    nsym = -(-(16 + 8 * length + 6) // ndbps)
    data = np.zeros(nsym * ndbps, np.uint8)
    data[16:16 + 8 * length] = bytes_to_bits(psdu)
    scr = data ^ _scrambler_seq(seed, len(data))
    scr[16 + 8 * length:16 + 8 * length + 6] = 0                          # tail bits
    coded = encode(scr)
    mask = np.tile(_PUNCT[cr], len(coded) // len(_PUNCT[cr]) + 1)[:len(coded)]
    coded = coded[mask]
    ncbps = 48 * nbpsc
    for i in range(nsym):
        syms.append(ofdm_sym(coded[i * ncbps:(i + 1) * ncbps], nbpsc, i + 1))
    return (np.concatenate([stf, ltf] + syms) * 0.3).astype(np.complex64)


# ---------------------------------------------------------------------------------------- 802.11 MAC (beacons)

AKM = {1: "802.1X", 2: "PSK", 3: "FT-802.1X", 4: "FT-PSK", 5: "802.1X", 6: "PSK", 8: "SAE", 9: "FT-SAE",
       11: "802.1X-B", 12: "802.1X-B192", 18: "OWE", 24: "SAE", 25: "FT-SAE"}


def is_beacon_start(head):
    """First bytes of a frame -> True for a beacon (to any) or probe response."""
    return len(head) >= 1 and head[0] in (0x80, 0x50)


def mac(b):
    return ":".join("%02x" % v for v in b)


FTYPE = {0: "mgmt", 1: "ctrl", 2: "data"}
# (type, subtype) -> short name, for the frames we care about
SUBTYPE = {(0, 0): "assoc-req", (0, 1): "assoc-resp", (0, 4): "probe-req", (0, 5): "probe-resp",
           (0, 8): "beacon", (0, 10): "disassoc", (0, 11): "auth", (0, 12): "deauth",
           (1, 11): "rts", (1, 12): "cts", (1, 13): "ack", (1, 9): "block-ack", (1, 8): "block-ack-req",
           (2, 0): "data", (2, 4): "null", (2, 8): "qos-data", (2, 12): "qos-null"}


def mac_header(psdu):
    """Any 802.11 frame (with FCS) -> who sent it to whom, in the clear. dict or None.
    tx = transmitter (the device on air, the one to direction-find), rx = immediate receiver,
    bssid = the access point of the link. Handles the four to/from-DS cases; control frames carry fewer
    addresses. The frame body is encrypted on a secured network, but these MAC addresses never are."""
    if len(psdu) < 10:
        return None
    fc = psdu[0]
    ftype = (fc >> 2) & 0x3
    subtype = (fc >> 4) & 0xF
    tods, fromds = bool(psdu[1] & 0x01), bool(psdu[1] & 0x02)
    a1 = mac(psdu[4:10]) if len(psdu) >= 10 else None            # always present (receiver / dest)
    a2 = mac(psdu[10:16]) if len(psdu) >= 16 else None           # transmitter (absent on ack / cts)
    a3 = mac(psdu[16:22]) if len(psdu) >= 22 else None
    rx, tx, bssid = a1, a2, None                                 # a1 = receiver, a2 = transmitter (on air)
    if ftype in (0, 2):                                          # management / data
        if not tods and not fromds:                             # IBSS / management: a3 = BSSID
            bssid = a3
        elif fromds and not tods:                               # AP -> client: a2 (transmitter) is the BSSID
            bssid = a2
        elif tods and not fromds:                               # client -> AP: a1 (receiver) is the BSSID
            bssid = a1
        else:                                                   # WDS (4-address)
            bssid = a3
    return {"type": FTYPE.get(ftype, str(ftype)), "subtype": SUBTYPE.get((ftype, subtype), "%d/%d" % (ftype, subtype)),
            "tx": tx, "rx": rx, "bssid": bssid, "tods": tods, "fromds": fromds,
            "len": len(psdu), "retry": bool(psdu[1] & 0x08)}


def _wps(data):
    out, i = {}, 0
    names = {0x1021: "manufacturer", 0x1023: "model", 0x1024: "model_number", 0x1011: "device_name"}
    while i + 4 <= len(data):
        t, ln = int.from_bytes(data[i:i + 2], "big"), int.from_bytes(data[i + 2:i + 4], "big")
        v = data[i + 4:i + 4 + ln]
        if t in names:
            out[names[t]] = v.decode("utf-8", "replace").strip("\x00 ").strip()
        i += 4 + ln
    return out


def parse_mgmt(psdu):
    """A beacon or probe response (with FCS) -> dict of what the access point announces, else None."""
    if len(psdu) < 24 + 12 + 4:
        return None
    fc = psdu[0]
    if fc not in (0x80, 0x50):
        return None
    body = psdu[24:-4]
    info = {"type": "beacon" if fc == 0x80 else "probe response", "bssid": mac(psdu[16:22]),
            "tsf": int.from_bytes(body[0:8], "little"), "interval_tu": int.from_bytes(body[8:10], "little"),
            "ssid": None, "channel": None, "country": None, "rates": [], "std": set(), "akm": [], "wpa1": False,
            "wps": {}, "width": 20}
    cap = int.from_bytes(body[10:12], "little")
    info["privacy"] = bool(cap & 0x10)
    i = 12
    while i + 2 <= len(body):
        eid, ln = body[i], body[i + 1]
        v = body[i + 2:i + 2 + ln]
        if len(v) < ln:
            break
        if eid == 0:
            info["ssid"] = v.decode("utf-8", "replace") if v and any(v) else ""
        elif eid in (1, 50):
            info["rates"] += [(r & 0x7F) / 2.0 for r in v]
        elif eid == 3 and ln >= 1:
            info["channel"] = v[0]
        elif eid == 7 and ln >= 2:
            info["country"] = v[:2].decode("ascii", "replace")
        elif eid == 61 and ln >= 2:
            if info["channel"] is None:
                info["channel"] = v[0]
            if (v[1] & 0x03) in (1, 3) and v[1] & 0x04:     # secondary channel above/below, 40 MHz allowed
                info["width"] = max(info["width"], 40)
        elif eid == 192 and ln >= 3 and v[0] == 1:          # VHT operation: 80 MHz or more
            seg0, seg1 = v[1], v[2]
            info["width"] = max(info["width"], 160 if (seg1 and abs(seg1 - seg0) == 8) else 80)
        elif eid == 45:
            info["std"].add("n")
        elif eid == 191:
            info["std"].add("ac")
        elif eid == 255 and ln >= 1:
            if v[0] == 35:
                info["std"].add("ax")
            elif v[0] == 108:
                info["std"].add("be")
        elif eid == 48 and ln >= 8:
            try:
                j = 2 + 4
                npw = int.from_bytes(v[j:j + 2], "little")
                j += 2 + 4 * npw
                nak = int.from_bytes(v[j:j + 2], "little")
                j += 2
                for a in range(nak):
                    suite = v[j + 4 * a:j + 4 * a + 4]
                    if len(suite) == 4:
                        info["akm"].append(AKM.get(suite[3], "AKM %d" % suite[3]) if suite[:3] == b"\x00\x0f\xac"
                                           else "vendor")
            except (IndexError, ValueError):
                pass
        elif eid == 221 and ln >= 4:
            if v[:4] == b"\x00\x50\xf2\x01":
                info["wpa1"] = True
            elif v[:4] == b"\x00\x50\xf2\x04":
                info["wps"] = _wps(v[4:])
        i += 2 + ln
    info["security"] = security(info)
    rates = info["rates"]
    if any(r in (1, 2, 5.5, 11) for r in rates):
        info["std"].add("b")
    if any(r >= 6 and r not in (11,) for r in rates):
        info["std"].add("g/a")
    return info


def security(info):
    akm = set(info["akm"])
    if "OWE" in akm:
        return "OWE (encrypted open)"
    personal = []
    if akm & {"PSK", "FT-PSK"}:
        personal.append("WPA2")
    if akm & {"SAE", "FT-SAE"}:
        personal.append("WPA3")
    if personal:
        s = "/".join(personal)
    elif any("802.1X" in a for a in akm):
        s = "WPA2-Enterprise"
    elif info["wpa1"]:
        s = "WPA"
    elif info["privacy"]:
        s = "WEP"
    else:
        s = "Open"
    if info["wpa1"] and personal:
        s = "WPA/" + s
    return s


def beacon_frame(bssid, ssid, channel, akm=2, interval=100, tsf=123456789, wps_name=None):
    """A beacon with FCS (test only)."""
    b = bytes.fromhex(bssid.replace(":", ""))
    hdr = b"\x80\x00\x00\x00" + b"\xff" * 6 + b + b + b"\x10\x00"
    body = tsf.to_bytes(8, "little") + interval.to_bytes(2, "little") + (0x0411).to_bytes(2, "little")
    body += bytes([0, len(ssid)]) + ssid.encode()
    body += bytes([1, 8, 0x82, 0x84, 0x8b, 0x96, 0x0c, 0x12, 0x18, 0x24]) + bytes([3, 1, channel])
    body += bytes([7, 6]) + b"GB " + bytes([1, 13, 20])
    rsn = b"\x01\x00" + b"\x00\x0f\xac\x04" + b"\x01\x00" + b"\x00\x0f\xac\x04" + b"\x01\x00" + \
        b"\x00\x0f\xac" + bytes([akm]) + b"\x00\x00"
    body += bytes([48, len(rsn)]) + rsn
    if wps_name:
        w = b"\x10\x4a\x00\x01\x10" + b"\x10\x11" + len(wps_name).to_bytes(2, "big") + wps_name.encode()
        body += bytes([221, 4 + len(w)]) + b"\x00\x50\xf2\x04" + w
    return with_fcs(hdr + body)

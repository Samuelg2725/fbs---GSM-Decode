#!/usr/bin/env python3
"""3G (UMTS FDD) downlink physical layer: codes, BCH channel coding, cell search, BCH decoding - and a synthetic
3G cell transmitter for the self-test. Used by umts_decode.py (cell identity) and df_blade.py (bearing per PSC).

Everything follows 3GPP TS 25.211 (channels), 25.212 (coding) and 25.213 (codes); the codes and the BCH coding
were checked against an open-source 3G base station implementation.

  chip rate 3.84 Mcps, 2 samples per chip here (7.68 Msps); frame 10 ms = 15 slots x 2560 chips
  P-SCH / S-SCH : first 256 chips of every slot, not scrambled (P-SCH identical in every cell)
  CPICH         : channelisation code 0 at SF 256, every symbol 1+j, scrambled -> the pilot used for channel,
                  frequency and timing estimates
  P-CCPCH       : channelisation code 1 at SF 256, symbols 1-9 of each slot (18 bits a slot), carries the BCH
  scrambling    : primary code 16*i (i = 0..511 = the PSC), one 38400-chip code period per frame
  BCH           : 246-bit block + CRC16 (attached in reverse order) + 8 tail bits, convolutional rate 1/2 K=9
                  (561, 753 octal) -> 540 bits over a 20 ms TTI (two frames, even SFN first); 1st interleaving
                  2 columns, 2nd interleaving 30 columns (table 7 of 25.212); no rate matching
"""
import numpy as np

CHIP = 3.84e6
OS = 2                                                 # samples per chip
FS = CHIP * OS                                         # 7.68 Msps
SLOT = 2560
FRAME = 38400
ROLLOFF = 0.22
L18 = (1 << 18) - 1

# ------------------------------------------------------------------------------------------ bands
# (first DL UARFCN, last, offset MHz, band): DL MHz = offset + UARFCN / 5
UMTS_DL = ((10562, 10838, 0, "I"), (9662, 9938, 0, "II"), (1162, 1513, 1575, "III"), (1537, 1738, 1805, "IV"),
           (4357, 4458, 0, "V"), (2937, 3088, 340, "VIII"), (712, 763, 735, "XIX"))
BAND_DL = {b: (lo, hi, off) for lo, hi, off, b in UMTS_DL}


def uarfcn_mhz(u):
    for lo, hi, off, _b in UMTS_DL:
        if lo <= u <= hi:
            return off + u / 5.0
    return None


def band_of_uarfcn(u):
    for lo, hi, _off, b in UMTS_DL:
        if lo <= u <= hi:
            return b
    return None


def mhz_to_uarfcn(mhz, band=None):
    for lo, hi, off, b in UMTS_DL:
        if band and b != band:
            continue
        u = int(round((mhz - off) * 5))
        if lo <= u <= hi and abs(off + u / 5.0 - mhz) < 0.05:
            return u
    return None


def band_uarfcns(band):
    lo, hi, _off = BAND_DL[band]
    return list(range(lo, hi + 1))


# ------------------------------------------------------------------------------------------ codes
_A = np.array([1, 1, 1, 1, 1, 1, -1, -1, 1, -1, 1, -1, 1, -1, -1, 1], np.int8)


def psc_code():
    """Primary synchronisation code (25.213 5.2.3.1), 256 chips of +-1 (sent as (1+j) x this)."""
    rep = np.array([1, 1, 1, -1, -1, 1, -1, -1, 1, 1, 1, -1, 1, -1, 1, 1], np.int8)
    return np.concatenate([r * _A for r in rep])


def hadamard(n=8):
    h = np.array([[1]], np.int8)
    for _ in range(n):
        h = np.block([[h, h], [h, -h]])
    return h


def ssc_code(k):
    """Secondary synchronisation code k = 1..16 (25.213 5.2.3.1)."""
    b = np.concatenate([_A[:8], -_A[8:]])
    rep = np.array([1, 1, 1, -1, 1, 1, -1, -1, 1, -1, 1, -1, -1, -1, -1, -1], np.int8)
    z = np.concatenate([r * b for r in rep])
    return hadamard(8)[16 * (k - 1)] * z


def ovsf(sf, k):
    """Channelisation code C_ch,sf,k (25.213 4.3.1) as +-1."""
    c = np.array([1], np.int8)
    bits = []
    n, kk = sf, k
    while n > 1:
        bits.append(kk & 1)
        kk >>= 1
        n >>= 1
    for b in reversed(bits):
        c = np.concatenate([c, -c if b else c])
    return c


_XY = {}


def _xy():
    """The two m-sequences x and y of the downlink scrambling codes (25.213 5.2.2), length 2^18-1."""
    if not _XY:
        x = bytearray(L18 + 18)
        y = bytearray(L18 + 18)
        x[0] = 1
        for i in range(18):
            y[i] = 1
        for i in range(L18 + 18 - 18):
            x[i + 18] = x[i + 7] ^ x[i]
            y[i + 18] = y[i + 10] ^ y[i + 7] ^ y[i + 5] ^ y[i]
        _XY["x"] = np.frombuffer(bytes(x[:L18]), np.uint8)
        _XY["y"] = np.frombuffer(bytes(y[:L18]), np.uint8)
    return _XY["x"], _XY["y"]


def scrambling_code(n):
    """Downlink scrambling code n (primary codes are n = 16 x PSC), one frame (38400 chips) of +-1 +-j."""
    x, y = _xy()
    i = np.arange(FRAME)
    zi = x[(i + n) % L18] ^ y[i]
    iq = (i + 131072) % L18
    zq = x[(iq + n) % L18] ^ y[iq]
    return ((1 - 2 * zi.astype(np.int8)) + 1j * (1 - 2 * zq.astype(np.int8))).astype(np.complex64)


_ALL = {}


def all_primary_codes():
    """All 512 primary scrambling codes as int8 signs (I, Q), shape (512, 38400) each (~40 MB, made once)."""
    if not _ALL:
        x, y = _xy()
        i = np.arange(FRAME)
        iq = (i + 131072) % L18
        yi, yq = y[i], y[iq]
        ci = np.empty((512, FRAME), np.int8)
        cq = np.empty((512, FRAME), np.int8)
        for p in range(512):
            n = 16 * p
            ci[p] = 1 - 2 * (x[(i + n) % L18] ^ yi).astype(np.int8)
            cq[p] = 1 - 2 * (x[(iq + n) % L18] ^ yq).astype(np.int8)
        _ALL["i"], _ALL["q"] = ci, cq
    return _ALL["i"], _ALL["q"]


def primary_code(psc):
    ci, cq = all_primary_codes()
    return (ci[psc] + 1j * cq[psc]).astype(np.complex64)


# ------------------------------------------------------------------------------------------ pulse shape
def rrc_freq(n, fs, rolloff=ROLLOFF, rate=CHIP):
    """Root-raised-cosine frequency response on an n-point FFT grid at sample rate fs (fftfreq order)."""
    f = np.abs(np.fft.fftfreq(n, 1.0 / fs))
    f1, f2 = rate * (1 - rolloff) / 2, rate * (1 + rolloff) / 2
    h = np.zeros(n, np.float32)
    h[f <= f1] = 1.0
    mid = (f > f1) & (f < f2)
    h[mid] = np.sqrt(0.5 * (1 + np.cos(np.pi / (rolloff * rate) * (f[mid] - f1))))
    return h


def to_baseband(x, fs_in, f_off, n_out=None):
    """Carrier at f_off Hz in a recording at fs_in -> matched-filtered (RRC) baseband at FS (2 samples a chip).
    Done in the frequency domain: one FFT, the carrier's bins, the RRC response, one inverse FFT."""
    return crop_baseband(np.fft.fft(x), fs_in, f_off, n_out)


def crop_baseband(X, fs_in, f_off, n_out=None):
    n = len(X)
    m = int(round(n * FS / fs_in))
    if n_out:
        m = min(m, n_out)
    m -= m % 2
    shift = int(round(f_off * n / fs_in))
    idx = (np.fft.fftfreq(m, 1.0 / m).astype(np.int64) + shift) % n
    Y = X[idx] * rrc_freq(m, FS)
    return (np.fft.ifft(Y) * (m / n)).astype(np.complex64)


# ------------------------------------------------------------------------------------------ BCH coding
G0, G1 = 0x11d, 0x1af            # 561 / 753 octal with the newest bit as the least significant bit
P2 = np.array([0, 20, 10, 5, 15, 25, 3, 13, 23, 8, 18, 28, 1, 11, 21, 6, 16, 26, 4, 14, 24, 19, 9, 29, 12, 2, 7,
               22, 27, 17])
TB_BITS = 246


def _parity(v):
    v = np.asarray(v, np.int64)
    p = np.zeros_like(v)
    while np.any(v):
        p ^= v & 1
        v >>= 1
    return p


_IDX = np.arange(512)
OUT0 = _parity(_IDX & G0).astype(np.int8)
OUT1 = _parity(_IDX & G1).astype(np.int8)


def crc16(bits):
    """CRC16 (D^16+D^12+D^5+1) register of the bits, MSB = p1."""
    r = 0
    for b in bits:
        fb = ((r >> 15) & 1) ^ int(b)
        r = (r << 1) & 0xffff
        if fb:
            r ^= 0x1021
    return r


def crc_bits(bits):
    """The 16 parity bits as attached after the block (reverse order: p16 first)."""
    r = crc16(bits)
    return [(r >> k) & 1 for k in range(16)]


def conv_encode(bits):
    acc, out = 0, []
    for b in bits:
        acc = ((acc << 1) | int(b)) & 0x1ff
        out += [int(OUT0[acc]), int(OUT1[acc])]
    return out


def interleave2(u):
    """2nd interleaving, 270 bits (9 rows x 30 columns)."""
    u = np.asarray(u)
    return u.reshape(9, 30)[:, P2].T.reshape(-1)


def deinterleave2(v):
    v = np.asarray(v)
    out = np.empty((9, 30), v.dtype)
    out[:, P2] = v.reshape(30, 9).T
    return out.reshape(-1)


def bch_encode(tb):
    """246-bit transport block -> (frame0 bits, frame1 bits), 270 each, in the order they go on air."""
    tb = [int(b) for b in tb]
    assert len(tb) == TB_BITS
    c = conv_encode(tb + crc_bits(tb) + [0] * 8)            # 540
    c = np.array(c, np.int8)
    q = np.concatenate([c[0::2], c[1::2]])                  # 1st interleaving (2 columns), frame segmentation
    return interleave2(q[:270]), interleave2(q[270:])


def viterbi(soft):
    """soft: 540 values (positive = bit 0), pairs (g0, g1) per input bit -> 270 decoded bits (incl. 8 tail)."""
    n = len(soft) // 2
    s = np.asarray(soft, np.float32).reshape(n, 2)
    e0 = 1 - 2 * OUT0.astype(np.float32)
    e1 = 1 - 2 * OUT1.astype(np.float32)
    ns = np.arange(256)
    p0 = ns >> 1
    p1 = p0 | 0x80
    i0 = ((p0 << 1) | (ns & 1)) & 0x1ff
    i1 = ((p1 << 1) | (ns & 1)) & 0x1ff
    pm = np.full(256, -1e9, np.float32)
    pm[0] = 0
    dec = np.zeros((n, 256), np.bool_)
    for t in range(n):
        bm = s[t, 0] * e0 + s[t, 1] * e1                     # per 9-bit index
        c0 = pm[p0] + bm[i0]
        c1 = pm[p1] + bm[i1]
        d = c1 > c0
        pm = np.where(d, c1, c0)
        pm -= pm.max()
        dec[t] = d
    st, out = 0, np.zeros(n, np.int8)
    for t in range(n - 1, -1, -1):
        out[t] = st & 1
        st = (st >> 1) | (0x80 if dec[t, st] else 0)
    return out


def bch_decode(soft0, soft1):
    """Soft bits of the two frames of a TTI (270 each, positive = 0) -> (246-bit block, crc ok)."""
    q0 = deinterleave2(np.asarray(soft0, np.float32))
    q1 = deinterleave2(np.asarray(soft1, np.float32))
    c = np.empty(540, np.float32)
    c[0::2], c[1::2] = q0, q1
    bits = viterbi(c)[:262]
    tb = bits[:TB_BITS]
    ok = list(bits[TB_BITS:262]) == crc_bits(tb) and any(bits[TB_BITS:262])
    return tb, ok


# ------------------------------------------------------------------------------------------ cell search
def psc_template():
    """P-SCH at 2 samples a chip (zeros between chips) for correlation with the matched-filtered signal."""
    t = np.zeros(256 * OS, np.complex64)
    t[::OS] = psc_code() * (1 + 1j)
    return t


def psch_search(y, max_cells=6, thr=8.0):
    """Slot timing of the cells on this carrier from the P-SCH: correlation power summed over every slot (folded
    at the slot length). -> list of dict(t: sample of a slot start (0 .. 5119), score: how many noise spreads
    the peak stands above the median - noise alone reaches ~4.5)."""
    n_slot = SLOT * OS
    ns = len(y) // n_slot
    if ns < 3:
        return []
    tpl = psc_template()
    m = 1 << int(np.ceil(np.log2(len(y) + len(tpl))))
    corr = np.fft.ifft(np.fft.fft(y, m) * np.conj(np.fft.fft(tpl, m)))[:ns * n_slot]
    p = (np.abs(corr) ** 2).reshape(ns, n_slot).sum(axis=0)
    med = np.median(p)
    sd = 1.4826 * np.median(np.abs(p - med)) + 1e-30          # spread of the noise-only sums (robust)
    out, q = [], p.copy()
    for _ in range(max_cells):
        k = int(np.argmax(q))
        if (q[k] - med) / sd < thr:
            break
        out.append(dict(t=k, score=float((q[k] - med) / sd), ratio=float(q[k] / (med + 1e-30))))
        for d in range(-6, 7):
            q[(k + d) % n_slot] = 0
    return out


def psch_cfo(y, t, slots=None):
    """Frequency offset (Hz) from the P-SCH at slot timing t: the phase between its two halves (coarse, +-15 kHz)
    refined by the phase from slot to slot (fine, ambiguous every 1.5 kHz)."""
    n_slot = SLOT * OS
    c = psc_code() * (1 + 1j)
    a1, a2, whole = [], [], []
    for s in range((len(y) - t - 256 * OS) // n_slot if slots is None else slots):
        seg = y[t + s * n_slot: t + s * n_slot + 256 * OS: OS]
        if len(seg) < 256:
            break
        v = seg * np.conj(c)
        a1.append(v[:128].sum())
        a2.append(v[128:].sum())
        whole.append(v.sum())
    a1, a2, whole = np.array(a1), np.array(a2), np.array(whole)
    coarse = np.angle(np.sum(np.conj(a1) * a2)) / (2 * np.pi * 128 / CHIP)
    if len(whole) < 2:
        return coarse
    fine = np.angle(np.sum(np.conj(whole[:-1]) * whole[1:])) / (2 * np.pi * SLOT / CHIP)
    step = CHIP / SLOT                                       # 1500 Hz
    return fine + step * np.round((coarse - fine) / step)


def derotate(y, f, fs=FS, t0=0):
    n = np.arange(t0, t0 + len(y))
    return (y * np.exp(-2j * np.pi * f / fs * n)).astype(np.complex64)


_SLOTCODES = {}


def _slot_codes(s):
    """conj of all 512 primary codes for slot s, as complex64 (10 symbols, 512, 256)."""
    if s not in _SLOTCODES:
        ci, cq = all_primary_codes()
        blk = (ci[:, s * SLOT:(s + 1) * SLOT] - 1j * cq[:, s * SLOT:(s + 1) * SLOT]).astype(np.complex64)
        _SLOTCODES[s] = np.ascontiguousarray(blk.reshape(512, 10, 256).transpose(1, 0, 2))
    return _SLOTCODES[s]


def code_search(chips, nslots=4, exclude=()):
    """Which primary scrambling code and which slot of the frame: chips start at a slot boundary (1 sample a chip,
    frequency corrected). CPICH (code 0) energy for every PSC x 15 frame positions, summed per 256-chip symbol over
    nslots slots. -> (psc, slot number of the first slot, score = best / median)."""
    nslots = min(nslots, len(chips) // SLOT)
    if nslots < 1:
        return None
    r = [chips[j * SLOT:(j + 1) * SLOT].reshape(10, 256, 1).astype(np.complex64) for j in range(nslots)]
    e = np.zeros((15, 512, nslots), np.float32)              # energy[slot type, psc, j]
    for s in range(15):
        X = _slot_codes(s)
        for j in range(nslots):
            e[s, :, j] = (np.abs(np.matmul(X, r[j])[:, :, 0]) ** 2).sum(axis=0)
    metric = np.zeros((15, 512), np.float32)                 # [k = slot number of chips' first slot, psc]
    for k in range(15):
        for j in range(nslots):
            metric[k] += e[(k + j) % 15, :, j]
    for p in exclude:
        metric[:, p] = 0
    k, p = np.unravel_index(int(np.argmax(metric)), metric.shape)
    med = float(np.median(metric)) + 1e-30
    return int(p), int(k), float(metric[k, p] / med)


def frac_shift(seg, delta):
    """Delay-correct a segment by delta samples (fractional) - FFT phase ramp."""
    n = len(seg)
    f = np.fft.fftfreq(n)
    return np.fft.ifft(np.fft.fft(seg) * np.exp(2j * np.pi * f * delta)).astype(np.complex64)


C1 = ovsf(256, 1).astype(np.float32)


def despread_frame(chips, code):
    """One frame of chips (38400, timing exact) -> (CPICH per symbol (150), P-CCPCH per symbol (150))."""
    v = (chips * np.conj(code)).reshape(150, 256)
    return v.sum(axis=1), (v * C1).sum(axis=1)


def frame_softbits(cp, pc, smooth=5):
    """Channel from the CPICH (moving average over `smooth` symbols) -> 270 P-CCPCH soft bits (positive = 0)
    and the CPICH-to-noise estimate."""
    g = cp / (1 + 1j)
    k = np.ones(smooth) / smooth
    gs = np.convolve(g, k, mode="same")
    edge = smooth // 2
    if edge:
        gs[:edge] = gs[edge]
        gs[-edge:] = gs[-edge - 1]
    z = pc * np.conj(gs)
    keep = np.array([m % 10 != 0 for m in range(150)])
    z = z[keep]
    soft = np.empty(270, np.float32)
    soft[0::2], soft[1::2] = z.real, z.imag
    noise = np.var(g - gs) + 1e-30
    snr = float(np.mean(np.abs(gs) ** 2) / noise)
    return soft / (np.mean(np.abs(soft)) + 1e-30), snr


def cpich_timing(y, t, code, span=3, nsym=60):
    """CPICH correlation at sample offsets t-span .. t+span (2 samples a chip) -> best fractional offset and its
    energy. Non-coherent per symbol so frequency errors do not matter."""
    best = []
    n = nsym * 256
    cc = np.conj(code[:n])
    for d in range(-span, span + 1):
        a = t + d
        if a < 0 or a + n * OS > len(y):
            best.append(0.0)
            continue
        v = (y[a:a + n * OS:OS] * cc).reshape(nsym, 256).sum(axis=1)
        best.append(float(np.sum(np.abs(v) ** 2)))
    b = np.array(best)
    i = int(np.argmax(b))
    frac = 0.0
    if 0 < i < len(b) - 1:
        den = b[i - 1] - 2 * b[i] + b[i + 1]
        if den < 0:
            frac = 0.5 * (b[i - 1] - b[i + 1]) / den
    return i - span + frac, float(b[i])


# ------------------------------------------------------------------------------------------ synthetic cell
def tx_cell(psc, frames, sfn0, tb_for_tti, rng, ocns=6, cpich_db=-10.0, pccpch_db=-12.0, sch_db=-12.0):
    """Chips (1 a chip) of one cell: P-SCH, S-SCH, CPICH, P-CCPCH carrying tb_for_tti(sfn) and OCNS (random data
    on other codes) - total power 1. sfn0 = SFN of the first frame."""
    n = frames * FRAME
    code = scrambling_code(16 * psc)
    out = np.zeros(n, np.complex64)
    a_cp = 10 ** (cpich_db / 20) / np.sqrt(2)
    a_pc = 10 ** (pccpch_db / 20) / np.sqrt(2)
    a_sch = 10 ** (sch_db / 20) / np.sqrt(2)
    rest = 1 - 10 ** (cpich_db / 10) - 10 ** (pccpch_db / 10) * 0.9 - 2 * 0.1 * 10 ** (sch_db / 10)
    a_oc = np.sqrt(max(rest, 0.05) / ocns / 2)
    c1 = ovsf(256, 1)
    bits_for = {}
    for f in range(frames):
        sfn = sfn0 + f
        base = f * FRAME
        frame = np.zeros(FRAME, np.complex64)
        frame += a_cp * (1 + 1j)                              # CPICH (code 0 = all ones)
        tti = sfn - (sfn % 2)
        if tti not in bits_for:
            bits_for[tti] = bch_encode(tb_for_tti(tti))
        fb = bits_for[tti][sfn % 2]
        for s in range(15):
            for m in range(1, 10):
                bi = s * 18 + 2 * (m - 1)
                sym = (1 - 2 * int(fb[bi])) + 1j * (1 - 2 * int(fb[bi + 1]))
                a = s * SLOT + m * 256
                frame[a:a + 256] += a_pc * sym * c1
        for o in range(ocns):                                 # SF 128 codes 2.. (orthogonal to CPICH / P-CCPCH)
            c = ovsf(128, 2 + 5 * o).astype(np.float32)
            d = (1 - 2 * rng.integers(0, 2, 300)) + 1j * (1 - 2 * rng.integers(0, 2, 300))
            frame += a_oc * np.repeat(d, 128) * np.tile(c, 300)
        frame *= code / np.sqrt(2)                            # scrambling code of unit power
        for s in range(15):                                   # SCH, not scrambled
            frame[s * SLOT:s * SLOT + 256] += a_sch * (1 + 1j) * (psc_code() + ssc_code(1 + (s + psc) % 16))
        out[base:base + FRAME] = frame
    return out


def shape(chips):
    """Chips -> RRC-shaped signal at FS (2 samples a chip)."""
    up = np.zeros(len(chips) * OS, np.complex64)
    up[::OS] = chips * OS
    return np.fft.ifft(np.fft.fft(up) * rrc_freq(len(up), FS)).astype(np.complex64)


def channel(x, rng, delay=0.0, cfo=0.0, snr_db=10.0, ppm=0.0, paths=((0, 1.0),)):
    """Delay (samples, fractional), multipath ((delay samples, gain)), frequency offset (Hz), clock error (ppm,
    resampling), white noise at snr_db over the whole band."""
    y = np.zeros(len(x), np.complex64)
    for d, g in paths:
        y += g * frac_shift(x, -(delay + d))
    if ppm:
        t = np.arange(len(y)) * (1 + ppm * 1e-6)
        t = t[t < len(y) - 1]
        t = t[t < len(y) - 5]
        i = t.astype(np.int64)
        fr = (t - i).astype(np.float32)
        acc = np.zeros(len(i), np.complex64)
        for k in range(-3, 5):                               # 8-tap windowed sinc interpolation
            w = np.sinc(fr - k) * (0.5 + 0.5 * np.cos(np.pi * (fr - k) / 4.5))
            acc += y[np.clip(i + k, 0, len(y) - 1)] * w.astype(np.float32)
        y = acc
    y = derotate(y, -cfo)
    p = np.mean(np.abs(y) ** 2)
    nz = np.sqrt(p / 10 ** (snr_db / 10) / 2)
    return (y + nz * (rng.standard_normal(len(y)) + 1j * rng.standard_normal(len(y)))).astype(np.complex64)

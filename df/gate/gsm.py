"""2G: find ONE BTS (by BSIC) in a two-antenna capture - SCH decode, FCCH, burst tracking."""
import math

import numpy as np

from df.consts import GSM_ETS, GSM_FRAME, GSM_FS, GSM_RS, GSM_SCH_THR, GSM_SPS
from df.dsp import _channel_only


def gsm_mod(bits, sps=GSM_SPS, bt=0.3):
    """GMSK modulator (TS 45.004, with its differential encoding): bits -> complex baseband. Symbol k occupies
    samples [8 + sps*k, 8 + sps*(k+1)) of the output. Used for the training-sequence template and the self-test."""
    b = np.asarray(bits, int)
    dh = b ^ np.concatenate([[1], b[:-1]])
    a = 1 - 2 * dh
    nrz = np.repeat(a, sps).astype(float)
    t = np.arange(-2 * sps, 2 * sps + 1) / float(sps)
    sig = math.sqrt(math.log(2)) / (2 * math.pi * bt)
    g = np.exp(-t ** 2 / (2 * sig ** 2))
    g /= g.sum()
    f = np.convolve(nrz, g)
    return np.exp(1j * np.cumsum(f) * (math.pi / 2) / sps)



def _gsm_crc10(u):
    """SCH parity (TS 45.003 4.7): g(D) = D^10+D^8+D^6+D^5+D^4+D^2+1, remainder inverted -> 10 bits."""
    reg = list(u) + [0] * 10
    gp = [1, 0, 1, 0, 1, 1, 1, 0, 1, 0, 1]           # D^10 .. D^0
    for i in range(len(u)):
        if reg[i]:
            for j in range(11):
                reg[i + j] ^= gp[j]
    return [1 - r for r in reg[-10:]]



def _gsm_conv(u):
    """Rate-1/2 K=5 code: G0 = 1+D^3+D^4, G1 = 1+D+D^3+D^4."""
    s = [0, 0, 0, 0]
    out = []
    for b in u:
        out += [b ^ s[2] ^ s[3], b ^ s[0] ^ s[2] ^ s[3]]
        s = [b] + s[:3]
    return out



def _gsm_viterbi(soft):
    """Soft Viterbi for the code above. soft: +1 ~ bit 0, -1 ~ bit 1, len 78 -> 39 decoded bits (25 + 10 + 4 tail)."""
    n = len(soft) // 2
    INF = 1e18
    metric = [0.0] + [INF] * 15
    paths = [[] for _ in range(16)]
    for k in range(n):
        r0, r1 = soft[2 * k], soft[2 * k + 1]
        nm = [INF] * 16
        np_ = [None] * 16
        for st in range(16):
            if metric[st] >= INF:
                continue
            s = [(st >> i) & 1 for i in range(4)]
            for b in (0, 1):
                c0 = b ^ s[2] ^ s[3]
                c1 = b ^ s[0] ^ s[2] ^ s[3]
                m = metric[st] - (r0 * (1 - 2 * c0) + r1 * (1 - 2 * c1))
                ns = (b | (s[0] << 1) | (s[1] << 2) | (s[2] << 3))
                if m < nm[ns]:
                    nm[ns] = m
                    np_[ns] = paths[st] + [b]
        metric, paths = nm, [p if p is not None else [] for p in np_]
    return paths[0] if metric[0] < INF else paths[int(np.argmin(metric))]



def gsm_sch_bits(bsic, rfn=0):
    """The 148 bits of an SCH burst for this BSIC (self-test): tail, 39 coded, ETS, 39 coded, tail."""
    u = [(bsic >> k) & 1 for k in range(6)]
    u = [0, 0] + u + [(rfn >> k) & 1 for k in range(17)]
    u = u[:25]
    c = _gsm_conv(u + _gsm_crc10(u) + [0, 0, 0, 0])
    return [0, 0, 0] + c[:39] + list(GSM_ETS) + c[39:] + [0, 0, 0]



def _rev6(v):
    return int("{:06b}".format(v)[::-1], 2)



_GSM_TPL = {}



def _gsm_ets_template():
    if "ets" not in _GSM_TPL:
        w = gsm_mod(GSM_ETS)
        _GSM_TPL["ets"] = w[8:8 + 64 * GSM_SPS]
    return _GSM_TPL["ets"]



def _gsm_decode_sch(x, s):
    """Coherent GMSK detection of the SCH burst starting at sample s (Laurent: symbol k ~ h j^k b_k, the channel h
    fitted on the training sequence) -> (bsic, ok) or None."""
    best = None
    b_ets = 1 - 2 * GSM_ETS
    for c in range(-3, 4):
        for rot in (1j, -1j):
            idx = s + GSM_SPS * np.arange(148) + 2 + c + 8 - 8
            if idx[0] < 0 or idx[-1] >= len(x):
                continue
            r = x[idx] * rot ** (-np.arange(148))
            h = np.vdot(b_ets, r[42:106]) / 64.0
            fit = abs(h)
            if best is None or fit > best[0]:
                best = (fit, r, h)
    if best is None or best[0] == 0:
        return None
    _, r, h = best
    soft = np.real(r * np.conj(h)) / (abs(h) ** 2)
    if np.mean(np.sign(soft[42:106]) == np.sign(1 - 2 * GSM_ETS)) < 0.8:
        return None
    coded = np.concatenate([soft[3:42], soft[106:145]])
    u = _gsm_viterbi(list(np.clip(coded, -2, 2)))
    data, par = u[:25], u[25:35]
    crc = _gsm_crc10(data)
    if par != crc and par != crc[::-1]:
        return None
    return sum(data[k + 2] << k for k in range(6))



def _gsm_cfo(y, fs=GSM_FS):
    """Frequency error of the capture, measured on the cell's FCCH bursts (a pure tone a quarter of the symbol rate
    off the carrier: the burst GSM sends exactly so phones can lock their frequency). Our radio's clock is ~1-2 ppm
    out, i.e. 1-4 kHz at 900/1800 MHz - enough to smear a 546 us sync burst past decoding, so it is measured on
    every capture and removed first. Lag-one-symbol products of a tone all point the same way (|mean| ~ 1); GMSK
    data turns +-90 deg every symbol and averages out. -> Hz (0.0 if no FCCH heard)."""
    d, L = GSM_SPS, 120 * GSM_SPS
    v = y[d:] * np.conj(y[:-d])
    if len(v) < 4 * L:
        return 0.0
    # band-limited noise is itself correlated one symbol apart (real, positive), which would pull the tone's angle
    # towards 0 and under-read the error: take the capture-wide average (noise + data, no tone) off first
    v = v - np.mean(v)
    cv = np.concatenate([[0], np.cumsum(v)])
    ce = np.concatenate([[0], np.cumsum(np.abs(v))])
    num = np.abs(cv[L:] - cv[:-L])
    den = ce[L:] - ce[:-L] + 1e-30
    m = num / den
    m[den < 2.0 * float(np.median(den))] = 0.0      # a tone must stand well above the channel's typical level
    est, w = [], []
    i = 0
    n = len(m)
    while True:
        cand = np.nonzero(m[i:] > 0.8)[0]
        if not len(cand):
            break
        a = i + int(cand[0])
        b = min(n, a + 2 * L)
        k = a + int(np.argmax(m[a:b]))
        ang = np.angle(cv[k + L] - cv[k])           # pi/2 + 2 pi cfo d / fs  (or -pi/2 if I/Q are swapped)
        dev = ang - math.pi / 2 if ang > 0 else ang + math.pi / 2
        est.append(dev * fs / (2 * math.pi * d))
        w.append(num[k])
        i = k + GSM_FRAME
        if i >= n:
            break
    if not est:
        return 0.0
    order = np.argsort(w)[::-1][:5]                 # the strongest FCCHs (the target is usually among them)
    return float(np.median([est[j] for j in order]))



def _gsm_bursts(x1, x2, bsic, spacing, lam, cal_phase, thr=GSM_SCH_THR):
    """Every SCH burst (and the FCCH burst one frame before it) of THIS BSIC in a two-antenna capture, with its own
    bearing. Bursts of other BSICs (another BTS on the same ARFCN) are listed in `others` and never used."""
    tpl = _gsm_ets_template()
    nt = len(tpl)
    # the radio's DC / LO leakage sits exactly on the carrier and is the SAME on both antennas (one shared LO), so
    # on a weak cell it drags the bearing towards 0 deg: remove each antenna's mean first
    xs = [_channel_only(x - np.mean(x), GSM_FS, 110e3) for x in (x1, x2)]
    n = len(xs[0])
    xs0 = xs
    fcch_cfo = _gsm_cfo(xs[0] + xs[1])

    def search(cfo):
        xs = xs0
        if cfo:
            rot = np.exp(-2j * np.pi * cfo * np.arange(n) / GSM_FS)   # same rotation on both: the bearing is unchanged
            xs = [x * rot for x in xs]
        T = np.conj(np.fft.fft(tpl, n))
        corr = np.zeros(n)
        energy = np.zeros(n)
        for x in xs:
            corr += np.abs(np.fft.ifft(np.fft.fft(x) * T)) ** 2
            e = np.abs(x) ** 2
            cs = np.concatenate([[0], np.cumsum(np.concatenate([e, e[:nt]]))])
            energy += cs[nt:nt + n] - cs[:n]
        rho = corr / (energy * float(np.vdot(tpl, tpl).real) + 1e-30)
        cand = np.nonzero(rho > thr)[0]
        order = cand[np.argsort(rho[cand])[::-1]]
        peaks = []
        for i in order:
            if all(abs(int(i) - j) > 100 * GSM_SPS for j in peaks):     # bursts are >= one timeslot (156 sym) apart
                peaks.append(int(i))
        out, others = [], {}
        for p in sorted(peaks):
            s = p - 42 * GSM_SPS                          # burst start: the training sequence is bits 42..105
            if s < 0 or s + 148 * GSM_SPS > n:
                continue
            got = None
            for x in (xs[0] + xs[1], xs[0], xs[1]):
                got = _gsm_decode_sch(x, s)
                if got is not None:
                    break
            if got is None:
                continue
            if got != bsic and _rev6(got) != bsic:
                others[got] = others.get(got, 0) + 1
                continue
            for kind, st in (("SCH", s), ("FCCH", s - GSM_FRAME)):
                if st < 0:
                    continue
                a, b = xs[0][st:st + 148 * GSM_SPS], xs[1][st:st + 148 * GSM_SPS]
                if kind == "FCCH":
                    # the frequency-correction burst is a pure tone 67.7 kHz above the carrier: check it is there
                    # (either sign: a radio with I/Q swapped sees it below the carrier)
                    tone = np.exp(2j * np.pi * (GSM_RS / 4) * np.arange(len(a)) / GSM_FS)
                    ab = a + b
                    den = np.linalg.norm(ab) * np.sqrt(len(a)) + 1e-30
                    if max(abs(np.vdot(tone, ab)), abs(np.vdot(np.conj(tone), ab))) / den < 0.6:
                        continue
                cross = complex(np.vdot(a, b))
                p1, p2 = float(np.vdot(a, a).real), float(np.vdot(b, b).real)
                dphi = math.atan2(cross.imag, cross.real) - cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
                out.append({"t": st, "kind": kind, "bearing": br, "dphi": dphi, "cross": cross, "p1": p1, "p2": p2,
                            "coh": abs(cross) / ((p1 * p2) ** 0.5 + 1e-30),
                            "snr": 10 * math.log10(max(rho[p] / max(1e-3, 1 - rho[p]), 1e-3))})
        return out, others

    # first try the frequency error measured from the FCCH tones; if no burst of THIS cell decodes (weak cell whose
    # FCCH was not picked up, or a bigger clock error), search the frequency error in 1 kHz steps out to +-6 kHz
    # (a 1-2 ppm radio clock is 2-4 kHz off at 1800 MHz) and keep the first offset that decodes this BSIC
    # the radio's clock error hardly drifts, so the offset that worked last time is tried next, and the full
    # search (about 4 s) only runs on the first reading and then every 4th miss in a row
    good = _GSM_TPL.get("cfo_good")
    tries = [fcch_cfo] + ([good] if good is not None and abs(good - fcch_cfo) > 300 else [])
    misses = _GSM_TPL.get("misses", 0)
    if good is None or misses % 4 == 3:
        grid = {round(c + k * 1000.0) for c in (fcch_cfo, 0.0) for k in range(-6, 7)}
        tries += sorted((f for f in grid if abs(f) <= 7000 and all(abs(f - t) > 300 for t in tries)),
                        key=lambda f: abs(f - fcch_cfo))
    seen = {}
    for i, cfo in enumerate(tries):
        out, others = search(cfo)
        for k, v in others.items():
            seen[k] = max(seen.get(k, 0), v)
        if out:
            break
    _GSM_TPL["cfo"] = cfo if out else fcch_cfo
    _GSM_TPL["misses"] = 0 if out else misses + 1
    if out:
        _GSM_TPL["cfo_good"] = cfo
    _GSM_TPL["cfo_src"] = ("FCCH" if i == 0 else "search") if out else "FCCH"
    others = seen
    out.sort(key=lambda d: d["t"])
    _gsm_instances(out)
    return out, others



def _gsm_instances(bursts):
    """Same BSIC at two different frame timings = two transmitters claiming to be this cell (a possible fake BTS).
    The strongest timing is the cell; another one is named sync#2."""
    sch = [b for b in bursts if b["kind"] == "SCH"]
    if not sch:
        return
    groups = []
    for b in sch:
        ph = b["t"] % GSM_FRAME
        for g in groups:
            if min(abs(ph - g[0]), GSM_FRAME - abs(ph - g[0])) < 3 * GSM_SPS:
                g[1].append(b)
                break
        else:
            groups.append([ph, [b]])
    groups.sort(key=lambda g: -sum(x["p1"] + x["p2"] for x in g[1]))
    for k, g in enumerate(groups):
        for b in bursts:
            ph = b["t"] % GSM_FRAME
            if min(abs(ph - g[0]), GSM_FRAME - abs(ph - g[0])) < 3 * GSM_SPS:
                b["inst"] = k + 1



def _gsm_one_burst(a, b, kind, spacing, lam, cal_phase):
    """Bearing of one SCH/FCCH burst (a, b = the two antennas' samples of that burst) -> dict or None (an FCCH
    window that does not hold the tone)."""
    if kind == "FCCH":
        tone = np.exp(2j * np.pi * (GSM_RS / 4) * np.arange(len(a)) / GSM_FS)
        ab = a + b
        den = np.linalg.norm(ab) * np.sqrt(len(a)) + 1e-30
        if max(abs(np.vdot(tone, ab)), abs(np.vdot(np.conj(tone), ab))) / den < 0.6:
            return None
    cross = complex(np.vdot(a, b))
    p1, p2 = float(np.vdot(a, a).real), float(np.vdot(b, b).real)
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
    return {"kind": kind, "bearing": br, "dphi": dphi, "cross": cross, "p1": p1, "p2": p2,
            "coh": abs(cross) / ((p1 * p2) ** 0.5 + 1e-30)}



class _GsmTracker(object):
    """Follows ONE BTS's sync bursts through a continuous stream once it has been found. A cell's SCH comes on
    frames 1, 11, 21, 31, 41 of every 51-frame multiframe (gaps of 10, 10, 10, 10, 11 frames) with its FCCH one
    frame before each, so after one SCH is found every later one is known to the sample: only those ~1.1 ms
    windows are read (about 2% of the air), each SCH is decoded again (~1 ms) to check it is still this BSIC,
    and both bursts give a bearing."""

    M = 24 * GSM_SPS                                 # search +-24 symbols around the predicted position
    PAD = 64 * GSM_SPS                               # extra samples each side for the channel filter

    def __init__(self, bsic, cfo, dc, spacing, lam, cal_phase):
        self.bsic, self.cfo, self.dc = bsic, cfo, dc
        self.spacing, self.lam, self.cal_phase = spacing, lam, cal_phase
        self.last = None                             # absolute index of the last SCH found
        self.phase = None                            # which of the 5 SCHs of the multiframe it was (0..4)
        self.misses = 0
        self.tpl = _gsm_ets_template()

    def start(self, sch_abs_list):
        """Seed from the acquisition: the SCH positions (absolute) of this cell, in time order."""
        self.last = sch_abs_list[-1]
        self.phase = None
        for p, q in zip(sch_abs_list[:-1], sch_abs_list[1:]):
            gap = int(round((q - p) / GSM_FRAME))
            if gap == 11:                            # the SCH after the 11-frame gap is the first of the multiframe
                k = 0
                for r in sch_abs_list[sch_abs_list.index(q) + 1:]:
                    k += 1
                self.phase = k % 5
        self.misses = 0

    def next_gaps(self):
        if self.phase is None:
            return (10, 11)
        return (11,) if self.phase == 4 else (10,)

    def need_until(self):
        """The ring must hold samples up to here before the next SCH can be looked at."""
        return self.last + 11 * GSM_FRAME + 148 * GSM_SPS + self.M + self.PAD

    def _window(self, ring, a, b):
        raw = ring.read(a, b)
        if raw is None:
            return None
        x1 = (raw[:, 0].astype(np.float64) + 1j * raw[:, 1]) / 2048.0 - self.dc[0]
        x2 = (raw[:, 2].astype(np.float64) + 1j * raw[:, 3]) / 2048.0 - self.dc[1]
        rot = np.exp(-2j * np.pi * self.cfo * (np.arange(b - a)) / GSM_FS)
        return [_channel_only(x, GSM_FS, 110e3) * rot for x in (x1, x2)]

    def step(self, ring):
        """Look at the next predicted SCH (and its FCCH). -> (status, bursts with absolute "t"), status one of
        'ok' (decoded as this BSIC), 'timing' (training sequence found where it must be but the BSIC did not
        decode - kept: the timing alone says it is this cell), 'other' (another BSIC is there now), 'miss',
        'lost' (fell out of the buffer)."""
        for gap in self.next_gaps():
            p = self.last + gap * GSM_FRAME                       # predicted SCH start
            a = p - GSM_FRAME - self.PAD                          # from the FCCH one frame before
            b = p + 148 * GSM_SPS + self.M + self.PAD
            xs = self._window(ring, a, b)
            if xs is None:
                return "lost", []
            s0 = p - a                                            # predicted SCH start inside the window
            lo, hi = s0 + 42 * GSM_SPS - self.M, s0 + 42 * GSM_SPS + self.M
            nt = len(self.tpl)
            best, bi = -1.0, None
            e_t = float(np.vdot(self.tpl, self.tpl).real)
            for i in range(lo, hi + 1):
                c = 0.0
                e = 0.0
                for x in xs:
                    seg = x[i:i + nt]
                    c += abs(np.vdot(self.tpl, seg)) ** 2
                    e += float(np.vdot(seg, seg).real)
                rho = c / (e * e_t + 1e-30)
                if rho > best:
                    best, bi = rho, i
            if best < GSM_SCH_THR * 0.8:
                continue
            s = bi - 42 * GSM_SPS
            got = None
            for x in (xs[0] + xs[1], xs[0], xs[1]):
                got = _gsm_decode_sch(x, s)
                if got is not None:
                    break
            if got is not None and got != self.bsic and _rev6(got) != self.bsic:
                return "other", []
            status = "ok" if got is not None else "timing"
            if status == "timing" and best < GSM_SCH_THR:
                continue
            out = []
            for kind, st in (("SCH", s), ("FCCH", s - GSM_FRAME)):
                if st < 0:
                    continue
                r = _gsm_one_burst(xs[0][st:st + 148 * GSM_SPS], xs[1][st:st + 148 * GSM_SPS], kind,
                                   self.spacing, self.lam, self.cal_phase)
                if r:
                    r["t"] = a + st
                    r["snr"] = 10 * math.log10(max(best / max(1e-3, 1 - best), 1e-3))
                    r["inst"] = 1
                    r["how"] = status
                    out.append(r)
            self.last = a + s
            if self.phase is not None:
                self.phase = (self.phase + 1) % 5
            elif gap == 11:
                self.phase = 0
            self.misses = 0
            return status, out
        # nothing where it should be: step on by the most likely gap and keep following for a while
        self.last += self.next_gaps()[0] * GSM_FRAME
        if self.phase is not None:
            self.phase = (self.phase + 1) % 5
        self.misses += 1
        return "miss", []

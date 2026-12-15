"""4-antenna array calibration: test signal, per-channel lag / delay / phase / gain, PASS/FAIL checks, splitter port correction."""
import json
import math
import os
import time

import numpy as np

import core.common as C
from df.array.geometry import CH_NAMES


# pass/fail limits for the checks (the plan's numbers)
LIMITS = {
    "drift_hz": 0.05,         # phase drift between channels (a shared clock gives ~0; free-running clocks ~100s of Hz)
    "jitter_deg": 2.0,        # phase wobble within one measurement (good: < 1 deg)
    "repeat_deg": 2.0,        # phase change between repeated measurements (stability)
    "repeat_delay_ns": 1.0,   # delay change between repeated measurements
    "coh": 0.90,              # coherence of each channel with B-RX1 on the calibration signal
    "gain_db": 6.0,           # channel level spread (a bigger spread = a bad cable / connector)
    "clip": 0.001,            # fraction of samples at full scale
    "snr_db": 15.0,           # calibration signal over noise
}



# ------------------------------------------------------------------------------------------- calibration maths
def cal_burst(n, frac_bw=0.8, seed=1):
    """Calibration signal: n samples of random noise filling frac_bw of the band, flat, unit power. Random (never
    repeating within n), so B and C line up unambiguously however far apart their streams started."""
    rng = np.random.default_rng(seed)
    X = np.exp(2j * np.pi * rng.random(n))
    f = np.fft.fftfreq(n)
    X[np.abs(f) > frac_bw / 2] = 0
    X[0] = 0                                                  # no DC: it would sit on the receivers' own DC offset
    x = np.fft.ifft(X)
    return x / np.sqrt(np.mean(np.abs(x) ** 2))



def fractional_delay(x, d):
    """x delayed by d samples (any real d; circular, by FFT)."""
    if not d:
        return x
    f = np.fft.fftfreq(len(x))
    return np.fft.ifft(np.fft.fft(x) * np.exp(-2j * np.pi * f * d))



def _inband(n, frac=0.7):
    f = np.fft.fftfreq(n)
    m = (np.abs(f) < frac / 2) & (np.abs(f) > 2.0 / n)
    return f, m



def measure(X, rate, blocks=10, ref=0):
    """Per-channel offsets of a calibration capture X [4, n] (the same signal into every channel), each relative
    to channel `ref` (B-RX1). Returns a list of dicts:
        lag      whole-sample offset of this channel's stream (B and C streams start at different moments)
        frac     remaining delay in samples (-0.5..0.5 typically: cables, filters, sample-clock phase)
        delay_ns total delay = (lag + frac) / rate
        phase    phase offset at the tuned frequency (radians)
        gain     amplitude ratio to the reference
        coh      coherence with the reference (1 = identical signal)
        snr_db   signal over noise implied by the coherence
        jitter_deg  wobble of the phase between `blocks` slices of the capture (after the delay and drift)
        drift_hz    steady phase drift against the reference (clock not shared -> big)"""
    X = np.asarray(X, np.complex128)
    n = X.shape[1]
    r = X[ref] - np.mean(X[ref])
    nf = 1 << (2 * n - 1).bit_length()
    Rf = np.fft.fft(r, nf)
    out = []
    for k in range(X.shape[0]):
        x = X[k] - np.mean(X[k])
        if k == ref:
            p = float(np.mean(np.abs(r) ** 2))
            out.append({"lag": 0, "frac": 0.0, "delay_ns": 0.0, "phase": 0.0, "gain": 1.0, "coh": 1.0,
                        "snr_db": float("nan"), "jitter_deg": 0.0, "drift_hz": 0.0, "power": p})
            continue
        c = np.fft.ifft(np.fft.fft(x, nf) * np.conj(Rf))
        m = int(np.argmax(np.abs(c)))
        lag = m if m < nf // 2 else m - nf                    # x[i + lag] ~ r[i]
        if lag >= 0:
            xs, rs = x[lag:], r[:n - lag]
        else:
            xs, rs = x[:n + lag], r[-lag:]
        mlen = len(xs)
        Xs, Rs = np.fft.fft(xs), np.fft.fft(rs)
        S = Xs * np.conj(Rs)
        f, band = _inband(mlen)
        # after the whole-sample lag the delay left is under a sample, so the cross spectrum's phase is a gentle
        # straight line across the band (phi0 - 2 pi f d): sum it in 64 sub-bands (beats the noise down) and fit
        order = np.argsort(f)
        fo, So, bo = f[order], S[order], band[order]
        fo, So = fo[bo], So[bo]
        nb = 64
        edges = np.linspace(0, len(fo), nb + 1).astype(int)
        zs = np.array([np.sum(So[edges[i]:edges[i + 1]]) for i in range(nb)])
        fc = np.array([np.mean(fo[edges[i]:edges[i + 1]]) for i in range(nb)])
        ph_sb = np.unwrap(np.angle(zs))
        wt = np.abs(zs)
        slope = np.polyfit(fc, ph_sb, 1, w=np.sqrt(wt / (wt.max() + 1e-30)))[0]
        frac = -slope / (2 * math.pi)
        rot = np.exp(2j * np.pi * f * frac)                   # take the delay out of the cross spectrum
        sc = np.sum(S[band] * rot[band])
        phase = math.atan2(sc.imag, sc.real)
        px = float(np.sum(np.abs(Xs[band]) ** 2))
        pr = float(np.sum(np.abs(Rs[band]) ** 2))
        coh = float(abs(sc) / (math.sqrt(px * pr) + 1e-30))
        gain = math.sqrt(px / (pr + 1e-30))
        # both channels carry their own noise: coh = snr / (1 + snr) for equal SNRs
        snr = coh / max(1e-6, 1.0 - coh)
        # phase in slices of the capture: steady drift (clock) and wobble around it (jitter)
        xc = fractional_delay(xs, -frac)
        bl = mlen // blocks
        ph, tt = [], []
        for b in range(blocks):
            v = np.vdot(rs[b * bl:(b + 1) * bl], xc[b * bl:(b + 1) * bl])
            ph.append(math.atan2(v.imag, v.real))
            tt.append((b + 0.5) * bl / rate)
        ph = np.unwrap(np.array(ph))
        tt = np.array(tt)
        if blocks >= 3:
            slope, icpt = np.polyfit(tt, ph, 1)
            resid = ph - (slope * tt + icpt)
            jitter = float(np.degrees(np.sqrt(np.mean(resid ** 2))))
        else:
            slope, jitter = 0.0, 0.0
        out.append({"lag": int(lag), "frac": float(frac), "delay_ns": (lag + frac) / rate * 1e9, "phase": phase,
                    "gain": gain, "coh": coh, "snr_db": 10 * math.log10(max(snr, 1e-6)), "jitter_deg": jitter,
                    "drift_hz": float(slope / (2 * math.pi)), "power": float(np.mean(np.abs(x) ** 2))})
    return out



def cal_from(meas, rate, freq_hz, gain_db):
    """The calibration to keep: what apply_cal needs, plus when/where it was taken (only valid for this stream)."""
    return {"utc": C.utc_iso() if hasattr(C, "utc_iso") else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "freq_hz": freq_hz, "rate": rate, "gain_db": gain_db,
            "lag": [m["lag"] for m in meas], "frac": [m["frac"] for m in meas],
            "phase": [m["phase"] for m in meas], "gain": [m["gain"] for m in meas],
            "delay_ns": [m["delay_ns"] for m in meas], "coh": [m["coh"] for m in meas]}



def apply_cal(X, cal):
    """X [4, n]: channels already read at their whole-sample lags -> the remaining delay, phase and gain taken out,
    so the four channels look as if they came through identical cables."""
    Y = np.empty_like(np.asarray(X, np.complex128))
    for k in range(X.shape[0]):
        y = fractional_delay(np.asarray(X[k], np.complex128), -cal["frac"][k])
        Y[k] = y * np.exp(-1j * cal["phase"][k]) / max(cal["gain"][k], 1e-9)
    return Y



def judge(meas, repeats=None, clip=None):
    """PASS/FAIL rows from a measurement (and optionally repeated ones): [(check, channel, value text, ok, why)]."""
    rows = []
    for k, m in enumerate(meas):
        if k == 0:
            continue
        name = CH_NAMES[k]
        rows.append(("clock lock (drift)", name, "%+.3f Hz" % m["drift_hz"], abs(m["drift_hz"]) < LIMITS["drift_hz"],
                     "phase must not creep: a big drift on C = no clock reaching C (or B)"))
        rows.append(("phase jitter", name, "%.2f deg" % m["jitter_deg"], m["jitter_deg"] < LIMITS["jitter_deg"],
                     "wobble within one capture"))
        rows.append(("coherence", name, "%.3f" % m["coh"], m["coh"] > LIMITS["coh"],
                     "same signal on both: low = weak signal, loose cable or wrong splitter port"))
        rows.append(("signal/noise", name, "%.0f dB" % m["snr_db"], m["snr_db"] > LIMITS["snr_db"],
                     "raise --tx-above-min if low"))
    lv = [10 * math.log10(m["power"] + 1e-30) for m in meas]
    rows.append(("level spread", "all", "%.1f dB" % (max(lv) - min(lv)), max(lv) - min(lv) < LIMITS["gain_db"],
                 "channels should be within a few dB: a big gap = bad cable / connector"))
    if clip is not None:
        worst = max(clip)
        rows.append(("clipping", "all", "%.2f%%" % (worst * 100), worst < LIMITS["clip"],
                     "too strong: lower --gain or --tx-above-min"))
    lagB = meas[1]["lag"]
    lagC = {meas[2]["lag"], meas[3]["lag"]}
    rows.append(("B pair in step", "B-RX2", "%+d samples" % lagB, lagB == 0,
                 "RX1 and RX2 of one blade always sample together"))
    rows.append(("C pair in step", "C-RX1/2", "%s" % sorted(lagC), len(lagC) == 1,
                 "C's two channels must have the same offset from B"))
    if repeats and len(repeats) >= 2:
        for k in range(1, 4):
            ph = np.unwrap([r[k]["phase"] for r in repeats])
            dl = [r[k]["delay_ns"] for r in repeats]
            sp = float(np.degrees(np.max(ph) - np.min(ph)))
            rows.append(("phase stable over repeats", CH_NAMES[k], "%.2f deg" % sp, sp < LIMITS["repeat_deg"],
                         "the calibration must hold still between measurements"))
            sd = max(dl) - min(dl)
            rows.append(("delay stable over repeats", CH_NAMES[k], "%.2f ns" % sd, sd < LIMITS["repeat_delay_ns"],
                         "a jump = a stream restarted or samples dropped"))
    return rows



# ------------------------------------------------------------------------------------- splitter port correction
# The splitter's 4 outputs are not perfectly equal (PD1140 / PD2140: up to 4 deg and 0.2 dB). Calibrating through it
# puts that error straight into every bearing. Rotating the 4 cables round the 4 ports (df/array/check.py --splitter)
# measures each port's own phase and level - the cables move, the ports stay - and from then on it is taken out.
# Normal calibration then needs channel k on port k: B-RX1 -> port 1, B-RX2 -> 2, C-RX1 -> 3, C-RX2 -> 4.
def splitter_path():
    return os.path.join(C.field_dir(), "splitter.json")



def _wrap(a):
    return (np.asarray(a) + math.pi) % (2 * math.pi) - math.pi



def solve_splitter(rot_meas):
    """rot_meas[r] = measure() with channel k on port (k + r) % 4, r = 0..3. -> (port phase rad [4], port gain dB [4]),
    port 1 = 0. Model: chan k vs chan 0 = cable_k + port[(k+r)%4] - port[r]."""
    rows, rhs_p, rhs_g = [], [], []
    for r in range(1, len(rot_meas)):
        for k in range(1, 4):
            a = np.zeros(3)                               # unknowns: port 2, 3, 4 (port 1 = 0)
            for p, sgn in (((k + r) % 4, 1), (r % 4, -1), (k % 4, -1), (0, 1)):
                if p:
                    a[p - 1] += sgn
            rows.append(a)
            rhs_p.append(float(_wrap(rot_meas[r][k]["phase"] - rot_meas[0][k]["phase"])))
            rhs_g.append(20 * math.log10(rot_meas[r][k]["gain"] / rot_meas[0][k]["gain"]))
    A = np.array(rows)
    sp = np.linalg.lstsq(A, np.array(rhs_p), rcond=None)[0]
    sg = np.linalg.lstsq(A, np.array(rhs_g), rcond=None)[0]
    resid = float(np.degrees(np.sqrt(np.mean((A @ sp - np.array(rhs_p)) ** 2))))
    return [0.0] + [float(v) for v in sp], [0.0] + [float(v) for v in sg], resid



def save_splitter(freq_hz, phase, gain_db, resid_deg):
    try:
        with open(splitter_path()) as f:
            d = json.load(f) or {}
    except (OSError, ValueError):
        d = {}
    d["%.0f" % (freq_hz / 1e6)] = {"phase_deg": [round(math.degrees(v), 3) for v in phase],
                                   "gain_db": [round(v, 3) for v in gain_db], "fit_deg": round(resid_deg, 3),
                                   "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    os.makedirs(C.field_dir(), exist_ok=True)
    with open(splitter_path(), "w") as f:
        json.dump(d, f, indent=1)



def load_splitter(freq_hz, within_mhz=60.0):
    """The port correction measured nearest this frequency (within within_mhz), or None."""
    try:
        with open(splitter_path()) as f:
            d = json.load(f) or {}
    except (OSError, ValueError):
        return None
    best = None
    for k, v in d.items():
        try:
            dm = abs(float(k) - freq_hz / 1e6)
        except ValueError:
            continue
        if dm <= within_mhz and (best is None or dm < best[0]):
            best = (dm, k, v)
    if not best:
        return None
    v = dict(best[2])
    v["mhz"] = float(best[1])
    return v



def correct_splitter(meas, corr):
    """Take the splitter's own port offsets out of a calibration taken with channel k on port k."""
    p0, g0 = math.radians(corr["phase_deg"][0]), corr["gain_db"][0]
    for k, m in enumerate(meas):
        if k == 0:
            continue
        m["phase"] = float(_wrap(m["phase"] - (math.radians(corr["phase_deg"][k]) - p0)))
        m["gain"] = m["gain"] / 10 ** ((corr["gain_db"][k] - g0) / 20)
    return meas

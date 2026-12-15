#!/usr/bin/env python3
"""Three blades, four antennas: direction finding with MUSIC / Capon, calibrated through a 4-way splitter.

NEW AND SEPARATE: nothing here changes the running dashboard, decode or 2-antenna DF. Run it by hand
(array_check.py / array_df.py) once the extra blades are plugged in.

The set-up (docs/HANDOVER.md section 9d):
  blade A  - decode (as today) + the calibration transmitter (TX1) + the master clock (CLK OUT)
  blade B  - RX1, RX2 = array channels 1, 2      clock from A  (U.FL lead A CLK OUT -> B CLK IN)
  blade C  - RX1, RX2 = array channels 3, 4      clock from B  (U.FL lead B CLK OUT -> C CLK IN)

Calibration by hand (no RF switches): the 4 array cables come off the antennas onto the 4 splitter outputs, A TX1 goes
into the splitter input (TX at its lowest level), a wideband test signal measures each channel's delay, phase and gain
against B-RX1, then the cables go back onto the SAME antennas. The streams are never stopped or retuned in between -
a retune, a gain change or a restart loses the calibration (each blade's tuner lands on a new random phase).

Blade A can stay on decode: the calibration only borrows it for ~2 s (if the decode is holding it, stop the decode for
the calibration, or use --cal-tx none and feed any steady signal into the splitter).

Bearings: target-gated (only the wanted cell's own sync bursts feed the covariance) then MUSIC (or Capon) over the
4-antenna array. Square array: 0 deg = FRONT (the B-RX1 / B-RX2 edge), 90 = right, full 360 degrees.
Line array: -90..+90 like the 2-antenna DF (front/back ambiguous).

    python3 df_array.py --selftest          # no hardware: calibration maths, MUSIC, 2G/3G/4G/5G gating, full workflow
"""
import argparse
import json
import math
import os
import sys
import threading
import time

import numpy as np

import common as C

C_LIGHT = 299792458.0
CH_NAMES = ["B-RX1", "B-RX2", "C-RX1", "C-RX2"]
CHANS = [("B", 0), ("B", 2), ("C", 0), ("C", 2)]          # (blade, libbladeRF channel) of array channels 1..4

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


# ------------------------------------------------------------------------------------------------- configuration
def config_path():
    return os.path.join(C.field_dir(), "array.json")


def load_config():
    try:
        with open(config_path()) as f:
            return json.load(f) or {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, path)


def pick_roles(args, cfg, plugged=None):
    """Serials of blades A, B, C: command line > ~/field/array.json > the dashboard's blade roles (decode -> A,
    the others in serial order -> B, C). Returns ({"A":..,"B":..,"C":..}, [notes])."""
    plugged = [b["serial"] for b in (C.list_blades() if plugged is None else plugged) if b.get("serial")]
    roles, notes = {}, []
    for k in "ABC":
        v = getattr(args, k.lower(), None) or cfg.get(k)
        if v:
            roles[k] = v
    if len(roles) < 3:
        dash = {}
        try:
            with open(os.path.join(C.field_dir(), "dash_settings.json")) as f:
                dash = (json.load(f) or {}).get("blades") or {}
        except (OSError, ValueError):
            pass
        if "A" not in roles:
            dec = [s for s, r in dash.items() if r == "decode" and s in plugged]
            if dec:
                roles["A"] = dec[0]
                notes.append("blade A = %s (the dashboard's decode blade)" % _short(dec[0]))
        rest = [s for s in sorted(plugged) if s not in roles.values()]
        for k in "ABC":
            if k not in roles and rest:
                roles[k] = rest.pop(0)
                notes.append("blade %s = %s (next plugged-in blade - set it with --%s to be sure)"
                             % (k, _short(roles[k]), k.lower()))
    for k, s in roles.items():
        if plugged and s not in plugged:
            notes.append("blade %s (%s) is NOT plugged in" % (k, _short(s)))
    return roles, notes


def _short(serial):
    return (serial or "?")[:8] + ("..." if serial and len(serial) > 8 else "")


# ------------------------------------------------------------------------------------------------------ geometry
def positions(geom, spacing_m, custom=None):
    """Antenna positions [4, 2] in metres (x = right, y = front), in array channel order B-RX1, B-RX2, C-RX1, C-RX2.
    square: B-RX1 front-left, B-RX2 front-right, C-RX1 back-right, C-RX2 back-left (clockwise seen from above),
            spacing = side of the square.
    line:   all four in a row left to right, spacing between neighbours.
    custom: "x1,y1;x2,y2;x3,y3;x4,y4" in metres."""
    d = float(spacing_m)
    if geom == "square":
        return np.array([[-d / 2, d / 2], [d / 2, d / 2], [d / 2, -d / 2], [-d / 2, -d / 2]])
    if geom == "line":
        return np.array([[(k - 1.5) * d, 0.0] for k in range(4)])
    if geom == "custom":
        pts = [[float(v) for v in p.split(",")] for p in (custom or "").split(";") if p.strip()]
        if len(pts) != 4 or any(len(p) != 2 for p in pts):
            raise ValueError("--positions needs 4 points: x1,y1;x2,y2;x3,y3;x4,y4 (metres)")
        return np.array(pts)
    raise ValueError("unknown geometry %r" % geom)


def az_grid(geom, step=0.5):
    if geom == "line":
        return np.arange(-90.0, 90.0 + step / 2, step)
    return np.arange(0.0, 360.0, step)


def steering(pos, az_deg, lam):
    """Plane-wave response [4, n] of the array to directions az_deg (0 = front, clockwise). The sign matches the
    2-antenna DF: a signal from the side of an antenna reaches it first, which advances its phase."""
    az = np.radians(np.atleast_1d(az_deg))
    u = np.stack([np.sin(az), np.cos(az)])                   # [2, n]
    return np.exp(2j * np.pi * (pos @ u) / lam)


def spacing_warning(geom, pos, lam):
    """Text if the antennas are too far apart to be unambiguous at this wavelength (else None)."""
    gaps = [np.linalg.norm(pos[i] - pos[j]) for i in range(4) for j in range(i + 1, 4)]
    near = min(gaps)
    lim = lam / 2 if geom == "line" else lam / 2 * 1.05
    if near > lim:
        return ("antennas %.0f mm apart is more than half a wavelength (%.0f mm) - bearings can come out on a wrong "
                "angle. Move them closer." % (near * 1000, lam / 2 * 1000))
    if near < lam / 12:
        return ("antennas only %.0f mm apart (a twelfth of a wavelength at this frequency is %.0f mm) - bearings "
                "will be wide and noisy. Use the bigger array for this band." % (near * 1000, lam / 12 * 1000))
    return None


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


# ------------------------------------------------------------------------------------------- direction finding
def covariance(S):
    S = np.asarray(S, np.complex128)
    R = S @ S.conj().T / max(1, S.shape[1])
    return (R + R.conj().T) / 2


def spectrum(R, pos, lam, az, method="music", nsrc=1):
    """Direction spectrum (linear, max 1) over az for covariance R."""
    A = steering(pos, az, lam)                                # [4, n]
    M = R.shape[0]
    if method == "capon":
        load = 1e-3 * np.real(np.trace(R)) / M
        Ri = np.linalg.inv(R + load * np.eye(M))
        p = 1.0 / np.maximum(np.real(np.einsum("in,ij,jn->n", A.conj(), Ri, A)), 1e-30)
    elif method == "bartlett":
        p = np.real(np.einsum("in,ij,jn->n", A.conj(), R, A))
    else:
        w, v = np.linalg.eigh(R)
        En = v[:, :M - nsrc]                                  # noise subspace (smallest eigenvalues)
        p = 1.0 / np.maximum(np.sum(np.abs(En.conj().T @ A) ** 2, axis=0), 1e-30)
    return p / (np.max(p) + 1e-30)


def _peaks(az, p, circular):
    n = len(p)
    out = []
    for i in range(n):
        a, b = (i - 1) % n, (i + 1) % n
        if not circular and (i == 0 or i == n - 1):
            nb = [p[i + 1]] if i == 0 else [p[i - 1]]
            if all(p[i] >= q for q in nb):
                out.append(i)
            continue
        if p[i] >= p[a] and p[i] > p[b]:
            out.append(i)
    return sorted(out, key=lambda i: -p[i])


def bearing(R, pos, lam, geom="square", method="music", nsrc=1, step=0.5):
    """Bearing from a 4x4 covariance -> dict(bearing, confidence 0..1, second-best peak, its level in dB, eigen
    ratio, coarse spectrum in 5-degree steps for a polar plot)."""
    az = az_grid(geom, step)
    p = spectrum(R, pos, lam, az, method, nsrc)
    pk = _peaks(az, p, geom != "line")
    i0 = pk[0] if pk else int(np.argmax(p))
    # refine the top peak with a parabola through its neighbours
    n = len(p)
    a, b = (i0 - 1) % n, (i0 + 1) % n
    den = p[a] - 2 * p[i0] + p[b]
    off = 0.5 * (p[a] - p[b]) / den if den < 0 else 0.0
    br = float(az[i0] + max(-0.5, min(0.5, off)) * step)
    if geom != "line":
        br %= 360.0
    w = np.linalg.eigvalsh(R)
    eig = float(w[-1] / (np.sum(w) + 1e-30))                # 1 = one clean source, 0.25 = noise only
    second = float(az[pk[1]]) if len(pk) > 1 else None
    second_db = float(10 * math.log10(p[pk[1]] + 1e-12)) if len(pk) > 1 else None
    sharp = 1.0 - (float(np.median(p)) if len(p) else 1.0)
    conf = max(0.0, min(1.0, (eig - 0.25) / 0.75)) * (sharp if method != "bartlett" else 1.0)
    coarse_az = np.arange(0, 360, 5.0) if geom != "line" else np.arange(-90, 91, 5.0)
    coarse = spectrum(R, pos, lam, coarse_az, method, nsrc)
    return {"bearing": br, "confidence": conf, "eig": eig, "second": second, "second_db": second_db,
            "spectrum_az": coarse_az.tolist(), "spectrum_db": [round(10 * math.log10(v + 1e-6), 1) for v in coarse],
            "method": method}


# ------------------------------------------------------------------------------------------------- target gating
# The 2-antenna DF's own detectors (df_blade.py, tested) find the target's bursts on channels 1+2; the SAME slices
# are then taken from all four channels. Only the target's own sync bursts reach the covariance, so another cell on
# the same frequency never pulls the bearing. Each instance (two transmitters claiming one identity = a clone) gets
# its own covariance and bearing.
def tech_rate(tech, freq_hz):
    import df_blade as D
    if tech == "lte":
        return D.LTE_FS
    if tech == "gsm":
        return D.GSM_FS
    if tech == "nr":
        return 256 * D._nr_scs_for(freq_hz / 1e6)[0] * 1e3
    if tech == "umts":
        import umts_phy as U
        return float(U.FS)
    raise ValueError(tech)


def target_freq(tech, num):
    """Frequency (Hz) of a target given by channel number."""
    import df_blade as D
    if tech == "lte":
        import lte_decode as L
        mhz = L.earfcn_to_mhz(num)
    elif tech == "gsm":
        mhz = D.gsm_arfcn_to_mhz(num)
    elif tech == "nr":
        mhz = D.nr_arfcn_to_mhz(num)
    else:
        import umts_phy as U
        mhz = U.uarfcn_mhz(num)
    if not mhz:
        raise ValueError("cannot turn %s channel %s into a frequency" % (tech, num))
    return mhz * 1e6


def _mf(y, tpl):
    nf = 1 << (len(y) + len(tpl) - 2).bit_length()
    return np.fft.ifft(np.fft.fft(y, nf) * np.conj(np.fft.fft(tpl, nf)))[:len(y)]


def gate(tech, X, ident, freq_hz):
    """X [4, n] calibrated, at tech_rate(). -> list of {"inst", "R", "n", "label"} (strongest instance first)."""
    import df_blade as D
    X = [np.asarray(x, np.complex128) for x in X]
    lam = C_LIGHT / freq_hz
    out = []
    if tech == "lte":
        import lte_sync as S
        inst = D._cell_instances(X[0], X[1], ident, 0.0, 0.05, freq_hz, 0.0)
        tpl = S.pss_time(ident % 3)
        tpl = tpl / np.linalg.norm(tpl)
        corr = [_mf(x - np.mean(x), tpl) for x in X]
        for i, c in enumerate(inst, 1):
            if c.get("pci") not in (ident, None):
                continue
            idx = np.array([o[0] for o in c["occ"]])
            Sn = np.array([cr[idx] for cr in corr])
            out.append({"inst": i, "R": covariance(Sn), "n": len(idx), "timing_ms": c["timing_ms"],
                        "label": "sync" if i == 1 else "sync#%d" % i})
    elif tech == "gsm":
        xs = [D._channel_only(x - np.mean(x), D.GSM_FS, 110e3).astype(np.complex128) for x in X]
        bs, _others = D._gsm_bursts(X[0], X[1], ident, 0.05, lam, 0.0)
        L = 148 * D.GSM_SPS
        by = {}
        for b in bs:
            st = b["t"]
            if st < 0 or st + L > len(xs[0]):
                continue
            W = np.array([x[st:st + L] for x in xs])
            by.setdefault(b.get("inst", 1), []).append(W)
        for i in sorted(by):
            W = np.concatenate(by[i], axis=1)
            out.append({"inst": i, "R": covariance(W), "n": len(by[i]), "label": "sync" if i == 1 else "sync#%d" % i})
    elif tech == "nr":
        import nr_decode as N
        scs = D._nr_scs_for(freq_hz / 1e6)[0]
        rate = 256 * scs * 1e3
        bs = D._nr_ssb_bursts(X[0], X[1], ident, scs, freq_hz, 0.04, lam, 0.0)
        xs = [D._dc_notch(x, rate, scs * 250.0) for x in X]
        band = D._NRSlice(xs, scs)
        keep = np.ones(240)
        keep[117:124] = 0.0
        G = []
        for b in bs:
            grids = N.ssb_grids(band, b["t"], freq_hz)
            if grids is not None:
                G.append(np.array([(g * keep).ravel() for g in grids]))
        if G:
            G = np.concatenate(G, axis=1)
            out.append({"inst": 1, "R": covariance(G), "n": len(bs), "label": "SSB"})
    elif tech == "umts":
        import umts_phy as U
        rate = float(U.FS)
        bs = D._umts_bursts(X[0], X[1], ident, rate, 0.05, lam, 0.0)
        ys = [U.to_baseband(x - np.mean(x), rate, 0.0) for x in X]
        code = U.primary_code(ident)
        nfr = U.FRAME * U.OS
        by = {}
        for b in bs:
            p0 = b["t"]
            if p0 < 0 or p0 + nfr > len(ys[0]):
                continue
            Uk = np.array([(y[p0:p0 + nfr:U.OS] * np.conj(code)).reshape(150, 256).sum(axis=1) for y in ys])
            by.setdefault(b.get("inst", 1), []).append(Uk)
        for i in sorted(by):
            Uk = np.concatenate(by[i], axis=1)
            out.append({"inst": i, "R": covariance(Uk), "n": len(by[i]), "label": "sync" if i == 1 else "sync#%d" % i})
    else:
        raise ValueError(tech)
    return out


# ------------------------------------------------------------------------------------------------------ hardware
class Lib(object):
    """libbladeRF through ctypes (the same library the rest of the rig uses)."""

    RX_X2, TX_X1, SC16_Q11, SC16_Q11_META = 2, 1, 0, 1
    CLOCK_ONBOARD, CLOCK_EXTERNAL = 0, 1
    META_FLAG_RX_NOW = 1 << 31
    META_FLAG_TX_BURST_START, META_FLAG_TX_BURST_END, META_FLAG_TX_NOW = 1 << 0, 1 << 1, 1 << 2

    def __init__(self, fake=None):
        import ctypes as ct
        import ctypes.util
        self.ct = ct
        if fake is not None:
            class _Fn(object):
                def __init__(self, f):
                    self.f = f

                def __call__(self, *a):
                    return self.f(*a)
            import types
            lib = self.lib = types.SimpleNamespace(**{k: _Fn(getattr(fake, k)) for k in dir(fake)
                                                      if k.startswith("bladerf_")})
        else:
            path = "/usr/local/lib/libbladeRF.so"
            if not os.path.exists(path):
                path = ctypes.util.find_library("bladeRF") or "libbladeRF.so.2"
            lib = self.lib = ct.CDLL(path)
        vp = ct.c_void_p
        lib.bladerf_open.argtypes = [ct.POINTER(vp), ct.c_char_p]
        lib.bladerf_close.argtypes = [vp]
        lib.bladerf_close.restype = None
        lib.bladerf_strerror.restype = ct.c_char_p
        lib.bladerf_set_frequency.argtypes = [vp, ct.c_int, ct.c_uint64]
        lib.bladerf_set_sample_rate.argtypes = [vp, ct.c_int, ct.c_uint32, ct.POINTER(ct.c_uint32)]
        lib.bladerf_set_bandwidth.argtypes = [vp, ct.c_int, ct.c_uint32, ct.POINTER(ct.c_uint32)]
        lib.bladerf_set_gain_mode.argtypes = [vp, ct.c_int, ct.c_int]
        lib.bladerf_set_gain.argtypes = [vp, ct.c_int, ct.c_int]
        lib.bladerf_sync_config.argtypes = [vp, ct.c_int, ct.c_int, ct.c_uint, ct.c_uint, ct.c_uint, ct.c_uint]
        lib.bladerf_enable_module.argtypes = [vp, ct.c_int, ct.c_bool]
        lib.bladerf_sync_rx.argtypes = [vp, vp, ct.c_uint, vp, ct.c_uint]
        lib.bladerf_sync_tx.argtypes = [vp, vp, ct.c_uint, vp, ct.c_uint]
        lib.bladerf_set_clock_select.argtypes = [vp, ct.c_int]
        lib.bladerf_set_clock_output.argtypes = [vp, ct.c_bool]

        class Range(ct.Structure):
            _fields_ = [("min", ct.c_int64), ("max", ct.c_int64), ("step", ct.c_int64), ("scale", ct.c_float)]

        class Meta(ct.Structure):
            _fields_ = [("timestamp", ct.c_uint64), ("flags", ct.c_uint32), ("status", ct.c_uint32),
                        ("actual_count", ct.c_uint), ("reserved", ct.c_uint8 * 32)]
        self.Range, self.Meta = Range, Meta
        if fake is not None:
            fake._Range = Range
        lib.bladerf_get_gain_range.argtypes = [vp, ct.c_int, ct.POINTER(ct.POINTER(Range))]

    def ok(self, ret, what):
        if ret < 0:
            raise RuntimeError("%s failed: %s" % (what, self.lib.bladerf_strerror(ret).decode()))


class Blade(object):
    def __init__(self, lib, serial, name):
        self.L, self.serial, self.name = lib, serial, name
        self.dev = lib.ct.c_void_p()
        ident = ("*:serial=%s" % serial).encode() if serial else None
        r = lib.lib.bladerf_open(lib.ct.byref(self.dev), ident)
        if r < 0:
            raise RuntimeError("blade %s (%s) would not open: %s - is another program (decode / DF) using it?"
                               % (name, _short(serial), lib.lib.bladerf_strerror(r).decode()))

    def call(self, fn, *a):
        self.L.ok(getattr(self.L.lib, fn)(self.dev, *a), "blade %s %s" % (self.name, fn))

    def clock(self, external=None, output=None):
        if external is not None:
            self.call("bladerf_set_clock_select", Lib.CLOCK_EXTERNAL if external else Lib.CLOCK_ONBOARD)
        if output is not None:
            self.call("bladerf_set_clock_output", bool(output))

    def tune(self, chans, freq, rate, gain=None):
        for ch in chans:
            self.call("bladerf_set_sample_rate", ch, int(rate), None)
            self.call("bladerf_set_bandwidth", ch, int(min(max(rate * 0.9, 200e3), 56e6)), None)
            self.call("bladerf_set_frequency", ch, int(freq))
            if gain is not None:
                self.call("bladerf_set_gain_mode", ch, 1)
                self.call("bladerf_set_gain", ch, int(gain))

    def min_gain(self, ch):
        ct = self.L.ct
        p = ct.POINTER(self.L.Range)()
        self.call("bladerf_get_gain_range", ch, ct.byref(p))
        r = p.contents
        return int(math.ceil(r.min * (r.scale or 1.0)))

    def close(self):
        if self.dev:
            self.L.lib.bladerf_close(self.dev)
            self.dev = None


class RxThread(object):
    """One blade's RX1+RX2 streamed nonstop into a ring (int16 I1 Q1 I2 Q2). The radio's sample counter is checked
    on every block: a gap (USB overrun) is zero-filled, so the timeline - and the calibration - stay valid."""

    def __init__(self, blade, rate, buffer_s):
        from iq_stream import RingBuffer
        self.b, self.rate = blade, float(rate)
        self.ring = RingBuffer(int(rate * buffer_s))
        self.block = max(4096, int(rate * 0.004) // 1024 * 1024)
        self.error, self.gaps, self.gap_samples, self.started = None, 0, 0, False
        self._stop = threading.Event()
        self.th = threading.Thread(target=self._run, daemon=True)

    def start(self):
        b = self.b
        b.call("bladerf_sync_config", Lib.RX_X2, Lib.SC16_Q11_META, 128, 32768, 32, 3500)
        for ch in (0, 2):
            b.call("bladerf_enable_module", ch, True)
        self.th.start()
        return self

    def _run(self):
        ct, lib = self.b.L.ct, self.b.L.lib
        buf = np.empty((self.block, 4), np.int16)
        meta = self.b.L.Meta()
        expect = None
        try:
            while not self._stop.is_set():
                meta.flags, meta.status = Lib.META_FLAG_RX_NOW, 0
                r = lib.bladerf_sync_rx(self.b.dev, buf.ctypes.data_as(ct.c_void_p), self.block * 2, ct.byref(meta),
                                        3500)
                if r < 0:
                    raise RuntimeError("blade %s receive failed: %s" % (self.b.name, lib.bladerf_strerror(r).decode()))
                got = min(self.block, int(meta.actual_count) // 2 if meta.actual_count else self.block)
                ts = int(meta.timestamp)
                if expect is not None and ts > expect:
                    self.gaps += 1
                    self.gap_samples += ts - expect
                    self.ring.write_zeros(ts - expect)
                expect = ts + got
                self.ring.write(buf[:got])
                self.started = True
        except Exception as e:                       # noqa: BLE001 - reported to the main loop
            self.error = str(e)
        finally:
            for ch in (0, 2):
                try:
                    lib.bladerf_enable_module(self.b.dev, ch, False)
                except Exception:                    # noqa: BLE001
                    pass

    def stop(self):
        self._stop.set()
        self.th.join(timeout=5)


class TxThread(object):
    """Blade A TX1 sending the calibration signal over and over (at its lowest level unless raised)."""

    def __init__(self, blade, freq, rate, sig, above_min_db=0):
        self.b, self.error = blade, None
        g = blade.min_gain(1) + int(above_min_db)
        blade.tune([1], freq, rate, None)
        blade.call("bladerf_set_gain", 1, g)
        self.gain = g
        s = sig / (np.max(np.abs(sig)) + 1e-30) * 0.5               # half full scale: no TX clipping
        iq = np.empty(2 * len(s), np.int16)
        iq[0::2] = np.round(s.real * 2047).astype(np.int16)
        iq[1::2] = np.round(s.imag * 2047).astype(np.int16)
        self.iq, self.n = iq, len(s)
        self._stop = threading.Event()
        self.th = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.b.call("bladerf_sync_config", Lib.TX_X1, Lib.SC16_Q11, 64, 16384, 16, 3500)
        self.b.call("bladerf_enable_module", 1, True)
        self.th.start()
        return self

    def _run(self):
        ct, lib = self.b.L.ct, self.b.L.lib
        try:
            while not self._stop.is_set():
                r = lib.bladerf_sync_tx(self.b.dev, self.iq.ctypes.data_as(ct.c_void_p), self.n, None, 3500)
                if r < 0:
                    raise RuntimeError("blade A transmit failed: %s" % lib.bladerf_strerror(r).decode())
        except Exception as e:                       # noqa: BLE001
            self.error = str(e)

    def stop(self):
        self._stop.set()
        self.th.join(timeout=5)
        try:
            self.b.L.lib.bladerf_enable_module(self.b.dev, 1, False)
        except Exception:                            # noqa: BLE001
            pass


class ArrayRadio(object):
    """Blades B and C streaming together (clock from A through B), and A's TX1 on demand for calibration.
    read(a, n, lags) -> complex [4, n] of absolute sample a (B's count) with each channel's whole-sample lag."""

    def __init__(self, roles, freq, rate, gain, clock="chain", cal_tx="A", tx_above_min=0, buffer_s=3.0,
                 fake_lib=None):
        self.fake_lib = fake_lib
        self.roles, self.freq, self.rate, self.gain = roles, float(freq), float(rate), gain
        self.clock, self.cal_tx, self.tx_above_min, self.buffer_s = clock, cal_tx, tx_above_min, buffer_s
        self.L = None
        self.blades, self.rx, self.tx, self.a = {}, {}, None, None

    def start(self):
        self.L = Lib(self.fake_lib)
        if self.clock == "chain":
            # A's clock out on: borrowed for a moment (stays on after we let go). If the decode holds A, the clock
            # out set by an earlier run is still on (it is kept until the blade is unplugged / power-cycled).
            try:
                a = Blade(self.L, self.roles.get("A"), "A")
                a.clock(output=True)
                a.close()
                C.info("  blade A: clock out ON")
            except RuntimeError as e:
                C.warn("  could not switch blade A's clock out on (%s) - carrying on: an earlier run left it on "
                       "unless A was power-cycled since. The clock check will tell." % e)
        for k in "BC":
            self.blades[k] = Blade(self.L, self.roles.get(k), k)
        if self.clock == "chain":
            self.blades["B"].clock(external=True, output=True)
            self.blades["C"].clock(external=True)
            C.info("  blade B: clock IN from A, clock out ON;  blade C: clock IN from B")
        for k in "BC":
            self.blades[k].tune([0, 2], self.freq, self.rate, self.gain)
        for k in "BC":
            self.rx[k] = RxThread(self.blades[k], self.rate, self.buffer_s).start()
        t_end = time.time() + 5
        while time.time() < t_end and not all(r.started or r.error for r in self.rx.values()):
            time.sleep(0.02)
        bad = [k for k, r in self.rx.items() if not r.started]
        if bad:
            why = "; ".join(self.rx[k].error or "no samples" for k in bad)
            hint = (" - with --clock chain this usually means no clock reaches it: check the U.FL lead "
                    "(A CLK OUT -> B CLK IN, B CLK OUT -> C CLK IN), or test with --clock own" if self.clock == "chain"
                    else "")
            raise RuntimeError("blade %s not streaming (%s)%s" % ("+".join(bad), why, hint))
        return self

    def head(self):
        return min(r.ring.head for r in self.rx.values())

    def errors(self):
        return [r.error for r in self.rx.values() if r.error] + ([self.tx.error] if self.tx and self.tx.error else [])

    def gaps(self):
        return sum(r.gaps for r in self.rx.values())

    def read(self, a, n, lags=(0, 0, 0, 0)):
        out = np.empty((4, n), np.complex128)
        for k, (bl, ch) in enumerate(CHANS):
            raw = self.rx[bl].ring.read(a + lags[k], a + lags[k] + n)
            if raw is None:
                return None
            col = 0 if ch == 0 else 2
            out[k] = (raw[:, col].astype(np.float64) + 1j * raw[:, col + 1]) / 2048.0
        return out

    def clipped(self, a, n, lags=(0, 0, 0, 0)):
        fr = []
        for k, (bl, ch) in enumerate(CHANS):
            raw = self.rx[bl].ring.read(a + lags[k], a + lags[k] + n)
            col = 0 if ch == 0 else 2
            fr.append(float(np.mean(np.abs(raw[:, col:col + 2]) >= 2040)) if raw is not None else 0.0)
        return fr

    def cal_on(self, sig):
        if self.cal_tx == "none":
            return
        t_end = time.time() + (12 if not self.fake_lib else 0.2)
        while True:                                  # the decode may still be letting go of A (it was just stopped)
            try:
                self.a = Blade(self.L, self.roles.get("A"), "A")
                break
            except RuntimeError:
                if time.time() > t_end:
                    raise
                time.sleep(0.5)
        try:
            self.tx = TxThread(self.a, self.freq, self.rate, sig, self.tx_above_min).start()
            C.info("  blade A TX1 on at %.3f MHz, gain %d dB (lowest %s)" % (self.freq / 1e6, self.tx.gain,
                   "+%d" % self.tx_above_min if self.tx_above_min else ""))
        except Exception:
            self.a.close()
            self.a = None
            raise

    def cal_off(self):
        if self.tx:
            self.tx.stop()
            self.tx = None
        if self.a:
            self.a.close()                           # A is free again for the decode
            self.a = None

    def close(self):
        self.cal_off()
        for r in self.rx.values():
            r.stop()
        for k, b in self.blades.items():
            if self.clock == "chain":
                try:
                    b.clock(external=False)          # back to its own clock: other tools use this blade alone
                except Exception:                    # noqa: BLE001
                    pass
            b.close()


class FakeLibBladeRF(object):
    """A pretend libbladeRF (for the self-test of the real streaming code): three blades by serial, B and C start
    streaming at different moments, A's TX feeds a 'splitter' into all four channels with fixed per-channel offsets.
    free_clock_hz: C's clock off by this much (no U.FL lead)."""

    def __init__(self, serials, phases=(0.0, -1.2, 2.0, 0.7), free_clock_hz=0.0, busy=()):
        import ctypes as ct
        self.ct, self.serials, self.phases, self.free = ct, list(serials), phases, free_clock_hz
        self.busy = set(busy)
        self.rate, self.t0, self.tx_on, self.sig = 1e6, time.time(), False, None
        self.dev = {}                                         # handle -> {"serial", "start", "count", "clock_ext"}
        self.rng = np.random.default_rng(1)

    def _d(self, dev):
        return self.dev[dev.value if hasattr(dev, "value") else dev]

    def bladerf_open(self, pdev, ident):
        ser = ident.decode().split("serial=")[1] if ident else self.serials[0]
        if ser not in self.serials or ser in self.busy:
            return -3
        h = len(self.dev) + 100
        self.dev[h] = {"serial": ser, "start": None, "count": 0, "clock_ext": False, "out": False}
        pdev._obj.value = h
        return 0

    def bladerf_close(self, dev):
        pass

    def bladerf_strerror(self, r):
        return b"fake error %d" % r

    def bladerf_set_clock_select(self, dev, v):
        self._d(dev)["clock_ext"] = bool(v)
        return 0

    def bladerf_set_clock_output(self, dev, v):
        self._d(dev)["out"] = bool(v)
        return 0

    def bladerf_set_sample_rate(self, dev, ch, rate, actual):
        self.rate = float(rate)
        return 0

    def bladerf_set_bandwidth(self, *a):
        return 0

    def bladerf_set_frequency(self, *a):
        return 0

    def bladerf_set_gain_mode(self, *a):
        return 0

    def bladerf_set_gain(self, *a):
        return 0

    def bladerf_get_gain_range(self, dev, ch, pp):
        r = self._Range(-89, 0, 1, 1.0)
        self._keep = r
        pp._obj.contents = r
        return 0

    def bladerf_sync_config(self, *a):
        return 0

    def bladerf_enable_module(self, dev, ch, on):
        d = self._d(dev)
        if ch in (0, 2) and on and d["start"] is None:
            d["start"] = int((time.time() - self.t0) * self.rate)
        if ch == 1:
            self.tx_on = bool(on)
        return 0

    def bladerf_sync_tx(self, dev, ptr, n, meta, timeout):
        if self.sig is None:
            iq = np.ctypeslib.as_array(self.ct.cast(ptr, self.ct.POINTER(self.ct.c_int16)), (2 * n,))
            self.sig = (iq[0::2] + 1j * iq[1::2]).astype(np.complex128) / 2047.0
        time.sleep(0.01)
        return 0

    def bladerf_sync_rx(self, dev, ptr, count, meta, timeout):
        d = self._d(dev)
        n = count // 2
        g = d["start"] + d["count"] + np.arange(n)            # global sample index
        due = self.t0 + (g[-1] + 1) / self.rate
        if due > time.time():
            time.sleep(min(0.05, due - time.time()))
        k0 = 0 if d["serial"] == self.serials[1] else 2
        out = np.empty((n, 4), np.int16)
        for j in range(2):
            k = k0 + j
            if self.tx_on and self.sig is not None:
                x = self.sig[g % len(self.sig)] * 0.3 * np.exp(1j * self.phases[k])
                if k >= 2 and self.free:
                    x = x * np.exp(2j * np.pi * self.free * g / self.rate)
            else:
                x = np.zeros(n, np.complex128)
            x = x + 0.003 * (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n))
            out[:, 2 * j] = np.round(x.real * 2047)
            out[:, 2 * j + 1] = np.round(x.imag * 2047)
        self.ct.memmove(ptr, out.ctypes.data, out.nbytes)
        m = meta._obj
        m.timestamp, m.actual_count = d["count"], count
        d["count"] += n
        return 0


class SimRadio(object):
    """Stands in for ArrayRadio (no hardware): a calibration signal or a scene of transmitters, seen through four
    channels with their own whole-sample lag, delay, phase, gain and noise. drift_hz on C = no shared clock."""

    def __init__(self, freq, rate, scene, seed=4, lags=(0, 0, 3712, 3712), frac=(0.0, 0.12, -0.31, 0.27),
                 phase=(0.3, -1.9, 2.4, 0.8), gain=(1.0, 0.93, 1.12, 0.85), splitter_deg=1.5, drift_hz=0.0,
                 snr_db=25.0, geom="square", spacing=0.05):
        self.freq, self.rate, self.scene = float(freq), float(rate), scene
        self.rng = np.random.default_rng(seed)
        self.lags, self.frac, self.phase, self.gain = list(lags), list(frac), list(phase), list(gain)
        self.split = np.radians(self.rng.uniform(-splitter_deg, splitter_deg, 4))   # splitter port mismatch
        self.split_g = self.rng.uniform(-0.2, 0.2, 4) if splitter_deg else np.zeros(4)
        self.rot = 0                                              # channel k on splitter port (k + rot) % 4
        self.drift_hz, self.snr_db = drift_hz, snr_db
        self.pos = positions(geom, spacing)
        self.mode, self.buf, self.tx = "air", None, None
        self.cal_sig = None

    def start(self):
        if self.scene:
            self._build()
        return self

    def _build(self):
        rng, lam = self.rng, C_LIGHT / self.freq
        if self.mode == "cal":
            s = self.cal_sig
            n = len(s)
            sk = [s * np.exp(1j * self.split[(k + self.rot) % 4]) * 10 ** (self.split_g[(k + self.rot) % 4] / 20)
                  for k in range(4)]
        else:
            n = len(self.scene[0][1])
            sk = [np.zeros(n, np.complex128) for _ in range(4)]
            for az, wave in self.scene:
                a = steering(self.pos, az, lam)[:, 0]
                for k in range(4):
                    sk[k] = sk[k] + a[k] * wave
        p = np.mean(np.abs(sk[0]) ** 2)
        nz = math.sqrt(p * 10 ** (-self.snr_db / 10) / 2)
        t = np.arange(n) / self.rate
        self.buf = []
        for k in range(4):
            x = fractional_delay(sk[k], self.frac[k]) * self.gain[k] * np.exp(1j * self.phase[k])
            if k >= 2 and self.drift_hz:
                x = x * np.exp(2j * np.pi * self.drift_hz * t)
            x = x + nz * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
            self.buf.append(np.roll(x, self.lags[k]))        # channel index j holds true sample j - lag

    def head(self):
        return 10 ** 9

    def errors(self):
        return []

    def gaps(self):
        return 0

    def read(self, a, n, lags=(0, 0, 0, 0)):
        N = len(self.buf[0])
        n = min(n, N)
        out = np.empty((4, n), np.complex128)
        for k in range(4):
            idx = (np.arange(n) + lags[k]) % N                 # sim reads always start at sample 0
            out[k] = self.buf[k][idx]
        return out

    def clipped(self, a, n, lags=(0, 0, 0, 0)):
        return [0.0] * 4

    def cal_on(self, sig):
        self.mode, self.cal_sig = "cal", sig
        self._build()

    def cal_off(self):
        self.mode = "air"
        if self.scene:
            self._build()

    def close(self):
        pass


# ---------------------------------------------------------------------------------------------------- workflow
def capture_cal(radio, rate, secs=0.25, settle=0.3):
    """Calibration signal on, wait, take secs of all four channels, signal off -> (measurements, clip fractions)."""
    n = int(rate * secs)
    sig = cal_burst(int(rate * 0.5))
    radio.cal_on(sig)
    try:
        time.sleep(settle if isinstance(radio, ArrayRadio) else 0)
        if isinstance(radio, ArrayRadio):
            t_end = time.time() + secs + 3
            a0 = radio.head()
            while radio.head() < a0 + n and time.time() < t_end:
                time.sleep(0.01)
            a = radio.head() - n - int(rate * 0.01)
        else:
            a = 0
        X = radio.read(a, n)
        clip = radio.clipped(a, n)
    finally:
        radio.cal_off()
    if X is None:
        raise RuntimeError("calibration capture was overwritten before it was read")
    return measure(X, rate), clip


def print_meas(meas, rate):
    print("  %-6s %13s %9s %9s %8s %7s %7s %9s %10s" % ("chan", "start offset", "delay", "phase", "gain", "coh",
                                                         "S/N", "jitter", "drift"))
    for k, m in enumerate(meas):
        print("  %-6s %+8d smp %7.2fns %+8.1fd %+6.1fdB %7.3f %5.0fdB %7.2fd %+8.3fHz"
              % (CH_NAMES[k], m["lag"], m["frac"] / rate * 1e9, math.degrees(m["phase"]),
                 20 * math.log10(m["gain"] + 1e-12), m["coh"], m["snr_db"] if k else float("nan"), m["jitter_deg"], m["drift_hz"]))


def print_rows(rows):
    ok_all = True
    for check, ch, val, ok, why in rows:
        ok_all &= bool(ok)
        print("  %s  %-26s %-8s %-14s %s" % (C.c("PASS", "green") if ok else C.c("FAIL", "red"), check, ch, val,
                                              "" if ok else "- " + why))
    return ok_all


def write_live(rec):
    path = os.path.join(C.field_dir(), "array_df_live.json")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(rec, f)
        os.replace(tmp, path)
    except OSError:
        pass


def df_once(radio, cal, tech, ident, freq, rate, secs, pos, geom, method):
    """One reading: newest `secs` of all four channels lined up and calibrated -> gated covariances -> bearings."""
    n = int(rate * secs)
    if isinstance(radio, ArrayRadio):
        extra = max(cal["lag"])
        t_end = time.time() + secs + 3
        a0 = radio.head()
        while radio.head() < a0 + n and time.time() < t_end:
            time.sleep(0.01)
        a = radio.head() - n - extra - int(rate * 0.005)
    else:
        a = 0
    X = radio.read(a, n, cal["lag"])
    if X is None:
        return None
    Y = apply_cal(X, cal)
    lam = C_LIGHT / freq
    res = []
    for g in gate(tech, Y, ident, freq):
        b = bearing(g["R"], pos, lam, geom, method)
        b.update({"inst": g["inst"], "label": g["label"], "bursts": g["n"], "R": g["R"]})
        res.append(b)
    return res


# ------------------------------------------------------------------------------------------- shared command line
def add_common_args(ap):
    g = ap.add_argument_group("blades")
    g.add_argument("--a", help="serial of blade A (decode + calibration transmitter + master clock)")
    g.add_argument("--b", help="serial of blade B (array channels 1, 2)")
    g.add_argument("--c", help="serial of blade C (array channels 3, 4)")
    g.add_argument("--save", action="store_true", help="remember these serials / geometry in ~/field/array.json")
    g.add_argument("--clock", choices=["chain", "own"], default=None,
                   help="chain (default): A CLK OUT -> B CLK IN, B CLK OUT -> C CLK IN on U.FL leads; "
                        "own: each blade on its own clock (only to test - bearings drift)")
    g.add_argument("--cal-tx", dest="cal_tx", choices=["A", "none"], default="A",
                   help="calibration signal from blade A TX1 (default) or none = your own signal into the splitter")
    g.add_argument("--tx-above-min", dest="tx_above_min", type=int, default=0,
                   help="raise A's calibration level this many dB above its lowest (if the check says S/N is low)")
    g.add_argument("--gain", type=int, default=None, help="RX gain dB on all four (default 30; fixed once calibrated)")
    g.add_argument("--yes", action="store_true", help="do not wait for Enter at the cable steps")
    g.add_argument("--sim", action="store_true", help="no hardware: a simulated array (to try the steps)")
    g.add_argument("--control", action="store_true",
                   help="run from the dashboard: the cable steps wait for its buttons instead of Enter")
    t = ap.add_argument_group("target / frequency")
    t.add_argument("--mhz", type=float, help="just a frequency (array_check)")
    t.add_argument("--earfcn", type=int, help="4G channel (with --pci)")
    t.add_argument("--arfcn", type=int, help="2G channel (with --bsic)")
    t.add_argument("--uarfcn", type=int, help="3G channel (with --psc)")
    t.add_argument("--nr-arfcn", dest="nr_arfcn", type=int, help="5G SSB channel (with --pci)")
    t.add_argument("--pci", type=int)
    t.add_argument("--bsic", type=int)
    t.add_argument("--psc", type=int)


def resolve_target(args):
    """-> (tech or None, channel number, identity, freq_hz)."""
    for tech, ch, idn in (("lte", "earfcn", "pci"), ("gsm", "arfcn", "bsic"), ("umts", "uarfcn", "psc"),
                          ("nr", "nr_arfcn", "pci")):
        num = getattr(args, ch, None)
        if num is not None:
            return tech, num, getattr(args, idn, None), target_freq(tech, num)
    if args.mhz:
        return None, None, None, args.mhz * 1e6
    return None, None, None, None


def setup(args):
    """Blade roles (+ save), the clock mode and gain from array.json when not given. -> (roles, cfg)."""
    cfg = load_config()
    roles, notes = pick_roles(args, cfg, plugged=[] if args.sim else None)
    if not args.sim:
        bl = C.list_blades()
        C.info("BladeRFs plugged in: %d" % len(bl))
        for b in bl:
            who = [k for k, s in roles.items() if s == b["serial"]]
            C.info("  %s  usb %s  %s Mbit/s  %s" % (b["serial"], b["usb"], b["speed_mbps"],
                                                   ("= blade " + who[0]) if who else "(not in the array)"))
            if b["speed_mbps"] and b["speed_mbps"] < 5000:
                C.warn("    ^ on a USB 2 port/cable - move it to a blue USB 3 port, or it will drop samples")
        for n in notes:
            C.info("  " + n)
        missing = [k for k in "ABC" if not roles.get(k)]
        if missing:
            raise SystemExit("need three blades: no serial for blade %s. Plug them in (bladeRF-cli -p lists them) "
                             "or give --a/--b/--c." % "/".join(missing))
        if len(set(roles.values())) < 3:
            raise SystemExit("blades A, B, C must be three different serials")
    args.clock = args.clock or cfg.get("clock", "chain")
    args.gain = args.gain if args.gain is not None else cfg.get("gain", 30)
    if args.save:
        cfg.update({k: v for k, v in roles.items() if v})
        cfg["clock"] = args.clock
        for k in ("geometry", "spacing", "positions"):
            if getattr(args, k, None) is not None:
                cfg[k] = getattr(args, k)
        save_config(cfg)
        C.info("saved to %s" % config_path())
    return roles, cfg


def state_path():
    return os.path.join(C.field_dir(), "array_state.json")


def go_path():
    return os.path.join(C.field_dir(), "array_go.json")


def set_state(**kw):
    """What the array tool is doing now, for the dashboard's Array page (merged into ~/field/array_state.json)."""
    try:
        with open(state_path()) as f:
            st = json.load(f) or {}
    except (OSError, ValueError):
        st = {}
    if kw.pop("fresh", False):
        st = {}
    st.update(kw)
    st["pid"], st["t"] = os.getpid(), time.time()
    try:
        os.makedirs(C.field_dir(), exist_ok=True)
        tmp = state_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, default=float)
        os.replace(tmp, state_path())
    except OSError:
        pass


def take_go(step=None):
    """The dashboard's answer for `step` (or any step when None) -> answer text, or None if there is none yet."""
    try:
        with open(go_path()) as f:
            g = json.load(f) or {}
    except (OSError, ValueError):
        return None
    if step is not None and g.get("step") != step:
        return None
    try:
        os.remove(go_path())
    except OSError:
        pass
    return str(g.get("answer") or "ok")


def ask(args, text, step="go", choices=None, needs_a=False, **extra):
    """A cable step: wait for Enter (terminal) or the dashboard's button (--control). -> the answer ("ok" or one of
    choices)."""
    print()
    print(C.c(">>> " + text, "yellow"))
    if getattr(args, "control", False):
        try:
            os.remove(go_path())
        except OSError:
            pass
        set_state(step=step, text=text, choices=choices or ["ok"], needs_a=needs_a, **extra)
        print("    waiting for the dashboard (Array page)")
        while True:
            a = take_go(step)
            if a is not None:
                set_state(step=step + ":answered", text="", choices=[])
                return a
            time.sleep(0.25)
    if args.yes or args.sim:
        print("    (carrying on)")
        return (choices or ["ok"])[-1] if choices else "ok"
    if not sys.stdin.isatty():
        raise SystemExit("this step needs you at the keyboard (or give --yes)")
    if choices:
        while True:
            a = input("    %s: " % " / ".join(choices)).strip().lower()
            for c in choices:
                if a and c.startswith(a):
                    return c
    input("    press Enter when done ")
    return "ok"


# ------------------------------------------------------------------------------------- splitter port correction
# The splitter's 4 outputs are not perfectly equal (PD1140 / PD2140: up to 4 deg and 0.2 dB). Calibrating through it
# puts that error straight into every bearing. Rotating the 4 cables round the 4 ports (array_check.py --splitter)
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


def open_radio(args, roles, freq, rate, scene=None):
    if args.sim:
        return SimRadio(freq, rate, scene, lags=(0, 0, 2345, 2345)).start()
    C.info("starting blades B and C at %.3f MHz, %.3f Msps, gain %d dB, clock %s"
           % (freq / 1e6, rate / 1e6, args.gain, args.clock))
    return ArrayRadio(roles, freq, rate, args.gain, args.clock, args.cal_tx, args.tx_above_min).start()


def cal_step(args, radio, rate, use_splitter=True):
    """Measure through the splitter -> (meas, clip, rows). The splitter's own port offsets are taken out when
    array_check.py --splitter measured them near this frequency."""
    if getattr(args, "control", False):
        set_state(step="calibrating", text="measuring through the splitter...", choices=[], needs_a=True)
    try:
        meas, clip = capture_cal(radio, rate)
    except RuntimeError as e:
        if "would not open" in str(e) and "blade A" in str(e):
            raise SystemExit("%s\n  -> blade A is busy (the decode is using it). Stop the decode on the dashboard for "
                             "the calibration (a few seconds) and start it again after, or use --cal-tx none with "
                             "your own steady signal into the splitter." % e)
        raise
    corr = load_splitter(radio.freq) if use_splitter else None
    if corr:
        correct_splitter(meas, corr)
        C.info("  splitter port offsets taken out (measured at %.0f MHz, %s)" % (corr["mhz"], corr.get("utc", "?")))
    elif use_splitter:
        C.info("  (no splitter port measurement near %.0f MHz: up to ~4 deg per port stays in - array_check.py "
               "--splitter fixes that)" % (radio.freq / 1e6))
    print_meas(meas, rate)
    rows = judge(meas, clip=clip)
    if getattr(args, "control", False):
        set_state(cal=[{"chan": CH_NAMES[k], "offset": m["lag"], "delay_ns": m["frac"] / rate * 1e9,
                        "phase_deg": math.degrees(m["phase"]), "gain_db": 20 * math.log10(m["gain"] + 1e-12),
                        "coh": m["coh"], "snr_db": None if k == 0 else m["snr_db"], "jitter_deg": m["jitter_deg"],
                        "drift_hz": m["drift_hz"]} for k, m in enumerate(meas)],
                  checks=[{"check": r[0], "chan": r[1], "value": r[2], "ok": bool(r[3]), "why": r[4]} for r in rows],
                  splitter=corr)
    return meas, clip, rows


def demo_scene_lte():
    """Test scene: LTE PCI 21 at 200 deg, a clone of it at 75 deg, PCI 40 at 320 deg (same EARFCN)."""
    import df_blade as D
    import lte_sync as S
    P = S._PERIOD
    nn = 30 * P
    blk = S.synthesize_pair(21, 0, 2 * S.SYMBOL + S.CP)
    other = S.synthesize_pair(40, 0, 2 * S.SYMBOL + S.CP)
    w1, w2, w3 = (np.zeros(nn, np.complex128) for _ in range(3))
    for m in range(30):
        for w, b, o in ((w1, blk, 1000), (w2, blk * 0.6, 5000), (w3, other, 2500)):
            if m * P + o + len(b) <= nn:
                w[m * P + o:m * P + o + len(b)] += b
    return D.LTE_FS, 806e6, 21, [(200.0, w1), (75.0, w2), (320.0, w3)], [200.0, 75.0]


def selftest():
    import df_blade as D
    C.heading("4-antenna array DF self-test (no hardware)")
    ok = True

    # 1. calibration maths: known offsets in, the same out
    rate = 7.68e6
    sim = SimRadio(1800e6, rate, None, snr_db=20, splitter_deg=0).start()
    meas, _clip = capture_cal(sim, rate)
    errs = []
    for k in range(1, 4):
        tl = sim.lags[k] - sim.lags[0]
        tf = sim.frac[k] - sim.frac[0]
        tp = (sim.phase[k] - sim.phase[0] + math.pi) % (2 * math.pi) - math.pi
        m = meas[k]
        dp = abs((m["phase"] - tp + math.pi) % (2 * math.pi) - math.pi)
        errs.append((m["lag"] == tl, abs(m["frac"] - tf), math.degrees(dp), abs(m["gain"] - sim.gain[k] / sim.gain[0])))
    good = all(e[0] and e[1] < 0.02 and e[2] < 0.5 and e[3] < 0.02 for e in errs)
    ok &= good
    print("  %s calibration: whole-sample lags, delays (<0.02 sample), phases (<0.5 deg), gains recovered"
          % (C.c("PASS", "green") if good else C.c("FAIL", "red")))
    rows = judge(meas, clip=[0, 0, 0, 0])
    good = all(r[3] for r in rows)
    ok &= good
    print("  %s checks pass on a healthy array (clock shared)" % (C.c("PASS", "green") if good else C.c("FAIL", "red")))

    # 2. no shared clock: the drift check must catch it
    sim2 = SimRadio(1800e6, rate, None, drift_hz=2.0).start()
    meas2, _ = capture_cal(sim2, rate)
    rows2 = judge(meas2)
    caught = [r for r in rows2 if r[0] == "clock lock (drift)" and not r[3]]
    good = len(caught) == 2 and all(r[1].startswith("C") for r in caught)
    ok &= good
    print("  %s unshared clock on C caught (drift %+.2f Hz)" % (C.c("PASS", "green") if good else C.c("FAIL", "red"),
                                                                meas2[2]["drift_hz"]))

    # 2b. splitter ports 4 deg off: the cable-rotation test finds them and the calibration then comes out true
    sim3 = SimRadio(1842.5e6, rate, None, splitter_deg=4.0, seed=7).start()
    rots = []
    for r in range(4):
        sim3.rot = r
        rots.append(capture_cal(sim3, rate)[0])
    ph, gdb, fit = solve_splitter(rots)
    sim3.rot = 0
    raw = capture_cal(sim3, rate)[0]
    true = [float(_wrap(sim3.phase[k] - sim3.phase[0])) for k in range(4)]
    before = max(abs(math.degrees(float(_wrap(raw[k]["phase"] - true[k])))) for k in range(1, 4))
    fixed = correct_splitter([dict(m) for m in raw], {"phase_deg": [math.degrees(v) for v in ph], "gain_db": gdb})
    after = max(abs(math.degrees(float(_wrap(fixed[k]["phase"] - true[k])))) for k in range(1, 4))
    good = after < 0.3 and fit < 0.5 and before > 1.0
    ok &= good
    print("  %s splitter ports: calibration error %.1f deg -> %.2f deg after the rotation test"
          % (C.c("PASS", "green") if good else C.c("FAIL", "red"), before, after))

    # 3. MUSIC: two sources, full circle, square array
    lam = C_LIGHT / 1800e6
    pos = positions("square", 0.45 * lam)
    rng = np.random.default_rng(2)
    n = 4000
    s1 = rng.standard_normal(n) + 1j * rng.standard_normal(n)
    s2 = rng.standard_normal(n) + 1j * rng.standard_normal(n)
    Xs = steering(pos, 137.0, lam) @ s1[None, :] + 0.7 * steering(pos, 251.0, lam) @ s2[None, :]
    Xs = Xs + 0.1 * (rng.standard_normal(Xs.shape) + 1j * rng.standard_normal(Xs.shape))
    b2 = bearing(covariance(Xs), pos, lam, "square", "music", nsrc=2)
    good = abs(b2["bearing"] - 137) < 1.5 and b2["second"] is not None and abs(b2["second"] - 251) < 2
    ok &= good
    print("  %s MUSIC, two sources at 137 and 251 deg: %.1f and %s" % (
        C.c("PASS", "green") if good else C.c("FAIL", "red"), b2["bearing"], b2["second"]))

    # 4. whole workflow per technology: calibrate through the "splitter", then DF the target among others
    scene_lte = demo_scene_lte

    def scene_gsm():
        nn = int(D.GSM_FS * 0.25)
        r2 = np.random.default_rng(3)
        ws = []
        for bsic, off, amp in ((52, 700, 1.0), (18, 700 + 3 * 625, 0.9)):
            w = np.zeros(nn, np.complex128)
            fn = 0
            while off + fn * D.GSM_FRAME < nn:
                for f0 in (0, 10, 20, 30, 40):
                    for kind, fr in (("F", f0), ("S", f0 + 1)):
                        p = off + (fn + fr) * D.GSM_FRAME
                        bits = [0] * 148 if kind == "F" else D.gsm_sch_bits(bsic, rfn=fn // 51)
                        x = D.gsm_mod(bits)[8:8 + 148 * D.GSM_SPS] * amp * np.exp(2j * np.pi * r2.random())
                        if p + len(x) < nn:
                            w[p:p + len(x)] += x
                fn += 51
            ws.append(w)
        return D.GSM_FS, 935.2e6, 52, [(30.0, ws[0]), (290.0, ws[1])], [30.0]

    def scene_umts():
        import umts_phy as U
        import umts_decode as UD
        r2 = np.random.default_rng(11)
        frames = 6
        w1 = np.roll(U.shape(UD.synth_cell(123, frames, 0, r2, "234", "15", 1, 1)), 1000).astype(np.complex128)
        w2 = np.roll(U.shape(UD.synth_cell(37, frames, 0, r2, "234", "15", 1, 1)), 9000).astype(np.complex128)
        return float(U.FS), U.uarfcn_mhz(10612) * 1e6, 123, [(110.0, w1), (225.0, w2)], [110.0]

    def scene_nr():
        import nr_decode as N
        r2 = np.random.default_rng(5)
        scs, freq = 30, 3420.48e6
        rr = 256 * scs * 1e3
        nn = int(rr * 0.045)
        cp = 18
        kk = np.arange(240) - 120

        def block(pci):
            g = np.zeros((4, 240), complex)
            g[0, 56:183] = N.pss_seq(pci % 3)
            g[2, 56:183] = N.sss_seq(pci // 3, pci % 3)
            qp = (r2.choice([-1, 1], (3, 240)) + 1j * r2.choice([-1, 1], (3, 240))) / np.sqrt(2)
            g[1], g[3] = qp[0], qp[1]
            g[2, :48], g[2, 192:] = qp[2, :48], qp[2, 192:]
            sig = []
            for l in range(4):
                spec = np.zeros(256, complex)
                spec[kk % 256] = g[l]
                s = np.fft.ifft(spec) * np.sqrt(256)
                sig.append(np.concatenate([s[-cp:], s]))
            return np.concatenate(sig)
        ws = []
        for pci, amp, off in ((32, 1.0, 300), (35, 1.2, 300 + int(rr * 0.0011))):
            w = np.zeros(nn, np.complex128)
            for period in range(0, nn, int(rr * 0.02)):
                for beam in range(4):
                    p = period + off + beam * int(rr * 0.00025) - cp
                    blk = block(pci) * amp
                    if p >= 0 and p + len(blk) <= nn:
                        w[p:p + len(blk)] += blk
            ws.append(w)
        return rr, freq, 32, [(300.0, ws[0]), (40.0, ws[1])], [300.0]

    for tech, fn in (("lte", scene_lte), ("gsm", scene_gsm), ("umts", scene_umts), ("nr", scene_nr)):
        try:
            rr, freq, ident, scene, want = fn()
        except Exception as e:                       # noqa: BLE001
            print("  %s %s scene could not be built: %s" % (C.c("FAIL", "red"), tech, e))
            ok = False
            continue
        lam = C_LIGHT / freq
        sp = 0.42 * lam
        sim = SimRadio(freq, rr, scene, snr_db=12, geom="square", spacing=sp,
                       lags=(0, 0, 1234, 1234)).start()
        meas, _ = capture_cal(sim, rr, secs=min(0.25, len(scene[0][1]) / rr))
        cal = cal_from(meas, rr, freq, 30)
        res = df_once(sim, cal, tech, ident, freq, rr, len(scene[0][1]) / rr - 0.0005, positions("square", sp),
                      "square", "music") or []
        got = [r["bearing"] for r in res]
        good = len(got) == len(want) and all(min(abs((g - w + 180) % 360 - 180) for g in got) < 4.0 for w in want)
        ok &= good
        print("  %s %-4s target %-4d bearings %s (true %s; other cells on the channel at %s ignored)" % (
            C.c("PASS", "green") if good else C.c("FAIL", "red"), tech.upper(), ident,
            ", ".join("%.1f" % g for g in got) or "none", ", ".join("%.0f" % w for w in want),
            ", ".join("%.0f" % s[0] for s in scene if s[0] not in want)))
    # 5. the real streaming code (threads, rings, line-up of B and C) against a pretend libbladeRF
    for free, want_ok in ((0.0, True), (3.0, False)):
        fake = FakeLibBladeRF(["AAA", "BBB", "CCC"], free_clock_hz=free)
        radio = ArrayRadio({"A": "AAA", "B": "BBB", "C": "CCC"}, 1800e6, 1e6, 30, fake_lib=fake)
        try:
            radio.start()
            time.sleep(0.2)
            meas, clip = capture_cal(radio, 1e6, secs=0.25, settle=0.1)
            rows = judge(meas, clip=clip)
            good_cal = all(r[3] for r in rows)
            lag = meas[2]["lag"]
            # C started `late` samples after B, so the same moment sits `late` samples EARLIER in C's count
            late = (fake._d(radio.blades["C"].dev)["start"] - fake._d(radio.blades["B"].dev)["start"])
            truth = -late
            dp = [math.degrees((meas[k]["phase"] - (fake.phases[k] - fake.phases[0]) + math.pi) % (2 * math.pi)
                               - math.pi) for k in range(4)]
            good = (good_cal == want_ok) and (not want_ok or (lag == truth and max(abs(v) for v in dp) < 1.0))
            ok &= good
            print("  %s streaming code, %s: C started %d samples after B, measured %d; phases within %.2f deg; "
                  "checks %s" % (C.c("PASS", "green") if good else C.c("FAIL", "red"),
                                 "shared clock" if not free else "C on its own clock", late, -lag,
                                 max(abs(v) for v in dp), "pass" if good_cal else "FAIL (as they should)"
                                 if not want_ok else "FAIL"))
        finally:
            radio.close()
    fake = FakeLibBladeRF(["AAA", "BBB", "CCC"], busy=["AAA"])
    radio = ArrayRadio({"A": "AAA", "B": "BBB", "C": "CCC"}, 1800e6, 1e6, 30, fake_lib=fake)
    try:
        radio.start()
        try:
            capture_cal(radio, 1e6, secs=0.1, settle=0.05)
            good = False
        except RuntimeError as e:
            good = "would not open" in str(e)
        ok &= good
        print("  %s blade A busy (decode running) -> clear message" % (C.c("PASS", "green") if good
                                                                       else C.c("FAIL", "red")))
    finally:
        radio.close()
    print("array self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    print(__doc__)
    print("Use array_check.py (check the array) or array_df.py (bearings).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

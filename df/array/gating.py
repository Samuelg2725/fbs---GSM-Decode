"""4-antenna array: only the target cell's own bursts (2G/3G/4G/5G) -> covariance per instance."""
import numpy as np

from df.array.doa import covariance
from df.consts import C_LIGHT
from df.channels import gsm_arfcn_to_mhz, nr_arfcn_to_mhz
from df.consts import GSM_FS, GSM_SPS, LTE_FS
from df.dsp import _channel_only, _dc_notch
from df.gate.gsm import _gsm_bursts
from df.gate.lte import _cell_instances
from df.gate.nr import _NRSlice, _nr_scs_for, _nr_ssb_bursts
from df.gate.umts import _umts_bursts


# ------------------------------------------------------------------------------------------------- target gating
# The 2-antenna DF's own detectors (df/blade.py, tested) find the target's bursts on channels 1+2; the SAME slices
# are then taken from all four channels. Only the target's own sync bursts reach the covariance, so another cell on
# the same frequency never pulls the bearing. Each instance (two transmitters claiming one identity = a clone) gets
# its own covariance and bearing.
def tech_rate(tech, freq_hz):
    if tech == "lte":
        return LTE_FS
    if tech == "gsm":
        return GSM_FS
    if tech == "nr":
        return 256 * _nr_scs_for(freq_hz / 1e6)[0] * 1e3
    if tech == "umts":
        import umts.phy as U
        return float(U.FS)
    raise ValueError(tech)



def target_freq(tech, num):
    """Frequency (Hz) of a target given by channel number."""
    if tech == "lte":
        import lte.decode as L
        mhz = L.earfcn_to_mhz(num)
    elif tech == "gsm":
        mhz = gsm_arfcn_to_mhz(num)
    elif tech == "nr":
        mhz = nr_arfcn_to_mhz(num)
    else:
        import umts.phy as U
        mhz = U.uarfcn_mhz(num)
    if not mhz:
        raise ValueError("cannot turn %s channel %s into a frequency" % (tech, num))
    return mhz * 1e6



def _mf(y, tpl):
    nf = 1 << (len(y) + len(tpl) - 2).bit_length()
    return np.fft.ifft(np.fft.fft(y, nf) * np.conj(np.fft.fft(tpl, nf)))[:len(y)]



def gate(tech, X, ident, freq_hz):
    """X [4, n] calibrated, at tech_rate(). -> list of {"inst", "R", "n", "label"} (strongest instance first)."""
    X = [np.asarray(x, np.complex128) for x in X]
    lam = C_LIGHT / freq_hz
    out = []
    if tech == "lte":
        import lte.sync as S
        inst = _cell_instances(X[0], X[1], ident, 0.0, 0.05, freq_hz, 0.0)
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
        xs = [_channel_only(x - np.mean(x), GSM_FS, 110e3).astype(np.complex128) for x in X]
        bs, _others = _gsm_bursts(X[0], X[1], ident, 0.05, lam, 0.0)
        L = 148 * GSM_SPS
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
        import nr.decode as N
        scs = _nr_scs_for(freq_hz / 1e6)[0]
        rate = 256 * scs * 1e3
        bs = _nr_ssb_bursts(X[0], X[1], ident, scs, freq_hz, 0.04, lam, 0.0)
        xs = [_dc_notch(x, rate, scs * 250.0) for x in X]
        band = _NRSlice(xs, scs)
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
        import umts.phy as U
        rate = float(U.FS)
        bs = _umts_bursts(X[0], X[1], ident, rate, 0.05, lam, 0.0)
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

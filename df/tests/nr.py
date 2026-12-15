"""Self-tests: 5G PCI gate and the continuous 5G stream."""
import math

import numpy as np

from df.consts import C_LIGHT
from df.gate.nr import _nr_ssb_bursts
from df.run.nr import run_nr_stream


def nr_stream_selftest(seconds=4.0):
    """Continuous 5G DF without a radio: 0.2 s of simulated air (PCI 32 at +25 deg, 4 beams every 20 ms, and PCI 35
    sharing its N_ID2 at -40 deg) played in real time through the rolling buffer. Every burst set of PCI 32 must
    be followed, at the right bearing, never PCI 35's."""
    import types
    import sdr.iq_stream as Q
    import nr.decode as N
    rng = np.random.default_rng(15)
    scs, freq = 30, 3420.48e6
    rate = 256 * scs * 1e3
    sp, lam = 0.04, C_LIGHT / freq
    n = int(rate * 0.2)
    x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    cp = 18
    kk = np.arange(240) - 120

    def block(p):
        g = np.zeros((4, 240), complex)
        g[0, 56:183] = N.pss_seq(p % 3)
        g[2, 56:183] = N.sss_seq(p // 3, p % 3)
        qp = (rng.choice([-1, 1], (3, 240)) + 1j * rng.choice([-1, 1], (3, 240))) / np.sqrt(2)
        g[1], g[3] = qp[0], qp[1]
        g[2, :48], g[2, 192:] = qp[2, :48], qp[2, 192:]
        sig = []
        for l in range(4):
            spec = np.zeros(256, complex)
            spec[kk % 256] = g[l]
            s_ = np.fft.ifft(spec) * np.sqrt(256)
            sig.append(np.concatenate([s_[-cp:], s_]))
        return np.concatenate(sig)

    truth = {32: 25.0, 35: -40.0}
    for p, ang, amp, off in ((32, truth[32], 0.05, 300), (35, truth[35], 0.06, 300 + int(rate * 0.0011))):
        dphi = 2 * math.pi * sp * math.sin(math.radians(ang)) / lam
        for period in range(0, n, int(rate * 0.02)):
            for beam in range(4):
                pos = period + off + beam * int(rate * 0.00025) - cp
                b = block(p) * amp
                if pos + len(b) <= n:
                    x1[pos:pos + len(b)] += b
                    x2[pos:pos + len(b)] += b * np.exp(1j * dphi)
    raw = Q.from_iq(x1, x2)
    st = Q.ArrayStream(raw, rate, buffer_s=2.0).start()
    args = types.SimpleNamespace(nr_arfcn=628032, pci=32, spacing=sp, cal_phase=0.0, gain=30, buffer=2.0, csv="",
                                 average=4, reacquire=2.0)
    import df.run.nr as RN                       # the loop looks these up in its own module: swap them there
    _nr_scs, _orig = RN._nr_scs_for, RN.nr_arfcn_to_mhz
    RN._nr_scs_for = lambda f: (30, "n78")
    RN.nr_arfcn_to_mhz = lambda a: freq / 1e6
    try:
        r = run_nr_stream(args, stream=st, max_s=seconds)
    finally:
        st.close()
        RN._nr_scs_for, RN.nr_arfcn_to_mhz = _nr_scs, _orig
    bs = r["bursts"]
    sc = sum(b["cross"] for b in bs) if bs else 0
    br = math.degrees(math.asin(max(-1, min(1, math.atan2(sc.imag, sc.real) * lam / (2 * math.pi * sp))))) \
        if bs else float("nan")
    worst = max(abs(b["bearing"] - 25) for b in bs) if bs else float("nan")
    cover = r["sets"] / max(1.0, r["expect"])
    ok = len(bs) >= 0.8 * 4 * 50 * (seconds - 0.5) and abs(br - 25) < 3 and worst < 10
    print("  5G stream: %d sync blocks in %.0f s (gNB sends 4 x 50/s), bearing %+.1f deg (true +25), worst single "
          "block %.1f deg off, burst sets looked at %.0f%%, found %d / missed %d  %s"
          % (len(bs), seconds, br, worst, 100 * cover, r["counts"]["ok"], r["counts"]["miss"], "ok" if ok else "FAIL"))
    print("\n5G continuous self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1



def nr_gated_selftest():
    """Two gNBs on one SSB channel sharing N_ID2 (PCI 32 and PCI 35) at different bearings, 4 beams each, noisy.
    The gate must give the target's bearing only, and name its beams."""
    import nr.decode as N
    rng = np.random.default_rng(5)
    ok = True
    for scs, freq in ((30, 3420.48e6), (15, 949.25e6)):
        rate = 256 * scs * 1e3
        sp = 0.04 if scs == 30 else 0.15
        lam = C_LIGHT / freq
        n = int(rate * 0.045)
        x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.5
        x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.5
        cp = 18
        kk = np.arange(240) - 120

        def block(pci):
            g = np.zeros((4, 240), complex)
            g[0, 56:183] = N.pss_seq(pci % 3)
            g[2, 56:183] = N.sss_seq(pci // 3, pci % 3)
            qp = (rng.choice([-1, 1], (3, 240)) + 1j * rng.choice([-1, 1], (3, 240))) / np.sqrt(2)
            g[1], g[3] = qp[0], qp[1]
            g[2, :48], g[2, 192:] = qp[2, :48], qp[2, 192:]
            sig = []
            for l in range(4):
                spec = np.zeros(256, complex)
                spec[kk % 256] = g[l]
                s = np.fft.ifft(spec) * np.sqrt(256)
                sig.append(np.concatenate([s[-cp:], s]))
            return np.concatenate(sig)

        truth = {32: 25.0, 35: -40.0}
        hf = int(rate * 0.005)
        for pci, ang, amp, off in ((32, truth[32], 1.0, 300), (35, truth[35], 1.2, 300 + int(rate * 0.0011))):
            dphi = 2 * math.pi * sp * math.sin(math.radians(ang)) / lam
            for period in range(0, n, int(rate * 0.02)):
                for beam in range(4):
                    pos = period + off + beam * int(rate * 0.00025) - cp
                    blk = block(pci) * amp
                    if pos + len(blk) <= n and hf:
                        x1[pos:pos + len(blk)] += blk
                        x2[pos:pos + len(blk)] += blk * np.exp(1j * dphi)
        leak = 0.8 * np.exp(2j * np.pi * 400 * np.arange(n) / rate)   # LO leakage near DC, same on both antennas
        x1 = x1 + leak
        x2 = x2 + leak
        bs = _nr_ssb_bursts(x1, x2, 32, scs, freq, sp, lam, 0.0)
        if bs:
            sc = sum(b["cross"] for b in bs)
            br = math.degrees(math.asin(max(-1, min(1, math.atan2(sc.imag, sc.real) * lam / (2 * math.pi * sp)))))
        else:
            br = float("nan")
        beams = sorted({b["beam"] for b in bs})
        good = len(bs) >= 6 and abs(br - truth[32]) < 3 and beams == [1, 2, 3, 4]
        ok = ok and good
        print("  %4.0f MHz SSB %d kHz: %d blocks of PCI 32 (PCI 35 at %+.0f deg on the same channel ignored), "
              "beams %s -> bearing %+.1f deg (true %+.0f)  %s" % (freq / 1e6, scs, len(bs), truth[35], beams, br,
                                                                  truth[32], "ok" if good else "FAIL"))
    print("\n5G PCI-gated self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1

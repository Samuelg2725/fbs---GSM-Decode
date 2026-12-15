"""Self-test of the 4-antenna array (calibration, MUSIC, gating, streaming code)."""
import math
import time

import numpy as np

import core.common as C
from df.array.cal import _wrap, cal_from, correct_splitter, judge, solve_splitter
from df.array.doa import bearing, covariance
from df.array.geometry import positions, steering
from df.array.workflow import capture_cal, df_once
from df.consts import C_LIGHT
from df.radio.array import ArrayRadio
from df.radio.sim import FakeLibBladeRF, SimRadio
from df.consts import GSM_FRAME, GSM_FS, GSM_SPS, LTE_FS
from df.gate.gsm import gsm_mod, gsm_sch_bits


def demo_scene_lte():
    """Test scene: LTE PCI 21 at 200 deg, a clone of it at 75 deg, PCI 40 at 320 deg (same EARFCN)."""
    import lte.sync as S
    P = S._PERIOD
    nn = 30 * P
    blk = S.synthesize_pair(21, 0, 2 * S.SYMBOL + S.CP)
    other = S.synthesize_pair(40, 0, 2 * S.SYMBOL + S.CP)
    w1, w2, w3 = (np.zeros(nn, np.complex128) for _ in range(3))
    for m in range(30):
        for w, b, o in ((w1, blk, 1000), (w2, blk * 0.6, 5000), (w3, other, 2500)):
            if m * P + o + len(b) <= nn:
                w[m * P + o:m * P + o + len(b)] += b
    return LTE_FS, 806e6, 21, [(200.0, w1), (75.0, w2), (320.0, w3)], [200.0, 75.0]



def selftest():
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
        nn = int(GSM_FS * 0.25)
        r2 = np.random.default_rng(3)
        ws = []
        for bsic, off, amp in ((52, 700, 1.0), (18, 700 + 3 * 625, 0.9)):
            w = np.zeros(nn, np.complex128)
            fn = 0
            while off + fn * GSM_FRAME < nn:
                for f0 in (0, 10, 20, 30, 40):
                    for kind, fr in (("F", f0), ("S", f0 + 1)):
                        p = off + (fn + fr) * GSM_FRAME
                        bits = [0] * 148 if kind == "F" else gsm_sch_bits(bsic, rfn=fn // 51)
                        x = gsm_mod(bits)[8:8 + 148 * GSM_SPS] * amp * np.exp(2j * np.pi * r2.random())
                        if p + len(x) < nn:
                            w[p:p + len(x)] += x
                fn += 51
            ws.append(w)
        return GSM_FS, 935.2e6, 52, [(30.0, ws[0]), (290.0, ws[1])], [30.0]

    def scene_umts():
        import umts.phy as U
        import umts.decode as UD
        r2 = np.random.default_rng(11)
        frames = 6
        w1 = np.roll(U.shape(UD.synth_cell(123, frames, 0, r2, "234", "15", 1, 1)), 1000).astype(np.complex128)
        w2 = np.roll(U.shape(UD.synth_cell(37, frames, 0, r2, "234", "15", 1, 1)), 9000).astype(np.complex128)
        return float(U.FS), U.uarfcn_mhz(10612) * 1e6, 123, [(110.0, w1), (225.0, w2)], [110.0]

    def scene_nr():
        import nr.decode as N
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

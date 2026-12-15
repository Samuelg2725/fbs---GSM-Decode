"""Self-tests: 2G BSIC gate and the continuous 2G stream."""
import math

import numpy as np

from df.consts import C_LIGHT, GSM_FRAME, GSM_FS, GSM_SPS
from df.gate.gsm import _GSM_TPL, _gsm_bursts, gsm_mod, gsm_sch_bits
from df.run.gsm import run_gsm_stream


def gsm_gated_selftest():
    """Two BTSs on one ARFCN (BSIC 52 and BSIC 18) at different bearings and timings, noisy, with a frequency
    error: the gate must decode both BSICs, use only BSIC 52's SCH + FCCH bursts and give its bearing."""
    rng = np.random.default_rng(3)
    freq = 935.2e6
    lam = C_LIGHT / freq
    sp = 0.15
    n = int(GSM_FS * 0.25)
    x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.15
    x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.15
    truth = {52: 30.0, 18: -45.0}
    for bsic, off, amp in ((52, 700, 1.0), (18, 700 + 3 * 625, 0.9)):
        dphi = 2 * math.pi * sp * math.sin(math.radians(truth[bsic])) / lam
        fn = 0
        while True:
            # 51-multiframe: FCCH in frames 0,10,20,30,40 and SCH in the frame after each
            for f0 in (0, 10, 20, 30, 40):
                for kind, fr in (("F", f0), ("S", f0 + 1)):
                    pos = off + (fn + fr) * GSM_FRAME
                    bits = [0] * 148 if kind == "F" else gsm_sch_bits(bsic, rfn=fn // 51)
                    w = gsm_mod(bits)[8:8 + 148 * GSM_SPS] * amp * np.exp(2j * np.pi * rng.random())
                    if pos + len(w) < n:
                        cfo = np.exp(2j * np.pi * 800 * (pos + np.arange(len(w))) / GSM_FS)
                        x1[pos:pos + len(w)] += w * cfo
                        x2[pos:pos + len(w)] += w * cfo * np.exp(1j * dphi)
            fn += 51
            if off + fn * GSM_FRAME > n:
                break
    bs, others = _gsm_bursts(x1, x2, 52, sp, lam, 0.0)
    sc = sum(b["cross"] for b in bs) if bs else 0
    br = math.degrees(math.asin(max(-1, min(1, math.atan2(sc.imag, sc.real) * lam / (2 * math.pi * sp))))) \
        if bs else float("nan")
    nsch = sum(1 for b in bs if b["kind"] == "SCH")
    nf = len(bs) - nsch
    ok = nsch >= 4 and nf >= 3 and abs(br - truth[52]) < 3 and 18 in others
    print("  ARFCN 13: BSIC 52 -> %d SCH + %d FCCH bursts, bearing %+.1f deg (true %+.0f); other BSICs on the "
          "channel ignored: %s  %s" % (nsch, nf, br, truth[52], dict(others), "ok" if ok else "FAIL"))
    # DCS 1800 with a 3.5 kHz radio frequency error and LO leakage on the carrier (same on both antennas)
    rng = np.random.default_rng(11)
    freq2 = 1832.4e6
    lam2 = C_LIGHT / freq2
    sp2 = 0.08
    y1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.3
    y2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.3
    dphi2 = 2 * math.pi * sp2 * math.sin(math.radians(-35)) / lam2
    for fn in (0, 51, 102):
        for f0 in (0, 10, 20, 30, 40):
            for kind, fr in (("F", f0), ("S", f0 + 1)):
                pos = 900 + (fn + fr) * GSM_FRAME
                bits = [0] * 148 if kind == "F" else gsm_sch_bits(26, rfn=fn // 51)
                w = gsm_mod(bits)[8:8 + 148 * GSM_SPS] * 0.6
                if pos + len(w) < n:
                    y1[pos:pos + len(w)] += w
                    y2[pos:pos + len(w)] += w * np.exp(1j * dphi2)
    rot = np.exp(2j * np.pi * 3500 * np.arange(n) / GSM_FS)
    y1, y2 = y1 * rot + 0.4, y2 * rot + 0.4
    bs2, _o = _gsm_bursts(y1, y2, 26, sp2, lam2, 0.0)
    sc2 = sum(b["cross"] for b in bs2) if bs2 else 0
    br2 = math.degrees(math.asin(max(-1, min(1, math.atan2(sc2.imag, sc2.real) * lam2 / (2 * math.pi * sp2))))) \
        if bs2 else float("nan")
    ok2 = len(bs2) >= 6 and abs(br2 + 35) < 4 and abs(_GSM_TPL.get("cfo", 0) - 3500) < 500
    ok = ok and ok2
    print("  ARFCN 648 (1800 MHz), radio 3.5 kHz off + LO leak: %d bursts, freq error measured %+.0f Hz, bearing "
          "%+.1f deg (true -35)  %s" % (len(bs2), _GSM_TPL.get("cfo", 0), br2, "ok" if ok2 else "FAIL"))
    # weak 1800 MHz cell whose FCCH is not usable (only its SCH bursts get through) and a 4.2 kHz radio error:
    # the frequency error must be found by searching, not from the FCCH
    rng = np.random.default_rng(12)
    z1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.3
    z2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.3
    dphi3 = 2 * math.pi * sp2 * math.sin(math.radians(20)) / lam2
    for fn in (0, 51, 102):
        for f0 in (0, 10, 20, 30, 40):
            pos = 900 + (fn + f0 + 1) * GSM_FRAME
            w = gsm_mod(gsm_sch_bits(13, rfn=fn // 51))[8:8 + 148 * GSM_SPS] * 0.5
            if pos + len(w) < n:
                z1[pos:pos + len(w)] += w
                z2[pos:pos + len(w)] += w * np.exp(1j * dphi3)
    rot = np.exp(2j * np.pi * 4200 * np.arange(n) / GSM_FS)
    z1, z2 = z1 * rot + 0.4, z2 * rot + 0.4
    _GSM_TPL.pop("cfo_good", None)
    _GSM_TPL["misses"] = 0
    bs3, _o = _gsm_bursts(z1, z2, 13, sp2, lam2, 0.0)
    sc3 = sum(b["cross"] for b in bs3) if bs3 else 0
    br3 = math.degrees(math.asin(max(-1, min(1, math.atan2(sc3.imag, sc3.real) * lam2 / (2 * math.pi * sp2))))) \
        if bs3 else float("nan")
    ok3 = len(bs3) >= 4 and abs(br3 - 20) < 4 and abs(_GSM_TPL.get("cfo", 0) - 4200) < 700
    ok = ok and ok3
    print("  ARFCN 650 (1800 MHz), no FCCH + radio 4.2 kHz off: %d bursts, freq error found %+.0f Hz (%s), "
          "bearing %+.1f deg (true +20)  %s" % (len(bs3), _GSM_TPL.get("cfo", 0), _GSM_TPL.get("cfo_src"), br3,
                                                 "ok" if ok3 else "FAIL"))
    print("\n2G BSIC-gated self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1



def gsm_stream_selftest(seconds=5.0):
    """Continuous 2G DF without a radio: 4 multiframes of simulated air (BSIC 52 at +30 deg and BSIC 18 at -45 deg
    on the same ARFCN, noise, 800 Hz radio error) played in real time through the rolling buffer. The tracker must
    find BSIC 52 once, then follow nearly every one of its SCH/FCCH bursts, at the right bearing, never BSIC 18's."""
    import types
    import sdr.iq_stream as Q
    rng = np.random.default_rng(21)
    freq = 935.2e6
    lam = C_LIGHT / freq
    sp = 0.15
    n = 4 * 51 * GSM_FRAME
    x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    truth = {52: 30.0, 18: -45.0}
    t = np.arange(n)
    for bsic, off, amp in ((52, 700, 0.12), (18, 700 + 3 * 625, 0.10)):
        dphi = 2 * math.pi * sp * math.sin(math.radians(truth[bsic])) / lam
        for mf in range(4):
            for f0 in (0, 10, 20, 30, 40):
                for kind, fr in (("F", f0), ("S", f0 + 1)):
                    pos = off + (mf * 51 + fr) * GSM_FRAME
                    bits = [0] * 148 if kind == "F" else gsm_sch_bits(bsic, rfn=mf)
                    w = gsm_mod(bits)[8:8 + 148 * GSM_SPS] * amp * np.exp(2j * np.pi * rng.random())
                    if pos + len(w) < n:
                        x1[pos:pos + len(w)] += w
                        x2[pos:pos + len(w)] += w * np.exp(1j * dphi)
    rot = np.exp(2j * np.pi * 800 * t / GSM_FS)
    raw = Q.from_iq(x1 * rot * 0.5, x2 * rot * 0.5)
    st = Q.ArrayStream(raw, GSM_FS, buffer_s=2.0).start()
    args = types.SimpleNamespace(arfcn=13, bsic=52, spacing=sp, cal_phase=0.0, gain=30, buffer=2.0, csv="",
                                 average=4, reacquire=2.0)
    _GSM_TPL.pop("cfo_good", None)
    _GSM_TPL["misses"] = 0
    try:
        r = run_gsm_stream(args, stream=st, max_s=seconds)
    finally:
        st.close()
    bs = r["bursts"]
    nsch = sum(1 for b in bs if b["kind"] == "SCH")
    sc = sum(b["cross"] for b in bs) if bs else 0
    br = math.degrees(math.asin(max(-1, min(1, math.atan2(sc.imag, sc.real) * lam / (2 * math.pi * sp))))) \
        if bs else float("nan")
    per = [b["bearing"] for b in bs]
    worst = max(abs(x - 30) for x in per) if per else float("nan")
    cover = r["slots"] / max(1.0, r["expect"])
    ok = nsch >= 0.8 * 21.3 * (seconds - 1) and abs(br - 30) < 3 and worst < 10 and r["clone"] == 0 \
        and r["counts"]["other"] == 0
    print("  2G stream: %d SCH + %d FCCH bursts in %.0f s (cell sends ~21 SCH/s), bearing %+.1f deg (true +30), "
          "worst single burst %.1f deg off, sync slots looked at %.0f%%, decoded %d / by timing %d / missed %d  %s"
          % (nsch, len(bs) - nsch, seconds, br, worst, 100 * cover, r["counts"]["ok"], r["counts"]["timing"],
             r["counts"]["miss"], "ok" if ok else "FAIL"))
    print("\n2G continuous self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1

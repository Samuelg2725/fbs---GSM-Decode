"""Self-tests: 4G PCI gate (incl. a clone) and the CRS-pilot bearing."""
import math

import numpy as np

from df.consts import C_LIGHT
from df.gate.lte import _cell_instances, _crs_bearing
from df.output import _write_cell_bursts


def cell_gated_selftest():
    """Two towers on the SAME EARFCN and SAME PCI (a clone) at different timings and bearings. The gate must
    report two instances at the two angles - the fake-cell giveaway."""
    import lte.sync as S
    rng = np.random.default_rng(9)
    pci = 21
    freq = 806e6
    sp = 0.18
    lam = C_LIGHT / freq
    angA, angB = 22.0, -34.0
    dphiA = 2 * math.pi * sp * math.sin(math.radians(angA)) / lam
    dphiB = 2 * math.pi * sp * math.sin(math.radians(angB)) / lam
    P = S._PERIOD
    nper = 40
    n = nper * P
    blk = S.synthesize_pair(pci, 0, 2 * S.SYMBOL + S.CP).astype(np.complex128)
    lb = len(blk)
    nv = 0.05
    x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex128) * nv
    x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex128) * nv
    for m in range(nper):
        for amp, dphi, o in ((1.0, dphiA, 1000), (0.6, dphiB, 5000)):
            pos = m * P + o
            if pos + lb <= n:
                x1[pos:pos + lb] += amp * blk
                x2[pos:pos + lb] += amp * blk * np.exp(1j * dphi)
    inst = _cell_instances(x1, x2, pci, 0.0, sp, freq, 0.0)
    tgt = [i for i in inst if i["pci"] in (pci, None)]
    got = sorted(i["bearing"] for i in tgt)
    times = sorted(i["timing_ms"] for i in tgt)
    ok = (len(tgt) >= 2 and any(abs(b - angA) < 6 for b in got) and any(abs(b - angB) < 6 for b in got)
          and (times[-1] - times[0]) > 0.5)         # the twins must be separable by frame timing too
    for i in sorted(tgt, key=lambda d: -d["strength"]):
        print("  PCI %s  bearing %+.1f deg  t=%.2f ms  coh %.2f  strength %.0fx" % (i["pci"], i["bearing"],
                                                                                    i["timing_ms"], i["coh"],
                                                                                    i["strength"]))
    print("  (true bearings: %+.0f and %+.0f, same PCI %d = clone)" % (angA, angB, pci))
    # per-burst rows: every 5 ms sync burst of each tower on its own, with its own bearing, 5 ms apart
    import io
    import types
    fh = io.StringIO()
    a = types.SimpleNamespace(earfcn=6300)
    _write_cell_bursts(fh, a, pci, freq / 1e6, sorted(tgt, key=lambda d: -d["strength"]), 1000.0, sp, lam, 0.0)
    rows = [r.split(",") for r in fh.getvalue().strip().split("\n")]
    by = {}
    for r in rows:
        by.setdefault(r[5].split(" ")[0], []).append((float(r[0][17:]), float(r[10])))
    ok_b = len(by) >= 2
    for name, lst in sorted(by.items()):
        ts = [t for t, _ in lst]
        gaps = [round((b2 - b1) * 1e3, 2) for b1, b2 in zip(ts, ts[1:])]
        brs = [b for _, b in lst]
        want = angA if name == "sync" else angB
        med_b = sorted(brs)[len(brs) // 2]
        # one 71 us sync burst carries little energy, so single-burst bearings scatter (more on a weak cell);
        # their median must sit on the truth and none may be wild
        good = all(abs(g - 5.0) < 0.01 for g in gaps) and abs(med_b - want) < 4 and all(abs(b - want) < 20
                                                                                        for b in brs)
        ok_b = ok_b and good
        print("  per burst %-7s %d bursts, every %.2f ms, bearings %+.1f..%+.1f, median %+.1f (true %+.0f)  %s"
              % (name, len(lst), gaps[0] if gaps else 0, min(brs), max(brs), med_b, want, "ok" if good else "FAIL"))
    ok = ok and ok_b
    print("cell-gated self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1



def crs_bearing_selftest():
    """CRS-pilot bearing. One cell's reference pilots arrive at two antennas with a known phase offset; the
    bearing must come back near the true angle, using many pilots across the band - the "decoding helps DF"
    path. Tested at 1.92 MHz (6 RB, central comb) and 15.36 MHz (50 RB, a MIB-wide 10 MHz cell) to show the
    pilot count climbing with bandwidth."""
    import lte.cancel as K
    rng = np.random.default_rng(3)
    pci = 21
    freq = 806e6
    sp = 0.18
    lam = C_LIGHT / freq
    ok_all = True
    for rate, n_rb, ang in ((1.92e6, 6, 20.0), (15.36e6, 50, -35.0)):
        dphi = 2 * math.pi * sp * math.sin(math.radians(ang)) / lam
        x1 = K._synth(rate, pci, n_rb, 2, 0.06, 500, 1.0, cfo_hz=0.0, data_load=0.3, seed=7)
        nv = 0.03 * float(np.mean(np.abs(x1)))
        x1 = x1 + (rng.standard_normal(len(x1)) + 1j * rng.standard_normal(len(x1))).astype(np.complex64) * nv
        x2 = (x1 * np.exp(1j * dphi)).astype(np.complex64) \
            + (rng.standard_normal(len(x1)) + 1j * rng.standard_normal(len(x1))).astype(np.complex64) * nv
        r = _crs_bearing(x1, x2, pci, 0.0, rate, sp, freq, 0.0, n_rb=n_rb)
        good = r is not None and abs(r["bearing"] - ang) < 6
        ok_all = ok_all and good
        if r:
            print("  %5.2f MHz  %2d RB  bearing %+.1f deg (true %+.0f)  coh %.2f  %d pilots  %s"
                  % (rate / 1e6, n_rb, r["bearing"], ang, r["coh"], r["n_re"], "ok" if good else "FAILED"))
        else:
            print("  %5.2f MHz  %2d RB  no bearing  FAILED" % (rate / 1e6, n_rb))
    print("CRS-bearing self-test %s" % ("passed" if ok_all else "FAILED"))
    return 0 if ok_all else 1

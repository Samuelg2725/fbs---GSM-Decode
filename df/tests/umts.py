"""Self-test: 3G PSC gate (incl. a clone)."""
import math

import numpy as np

import core.common as C
from df.consts import C_LIGHT
from df.gate.umts import _umts_bursts


def umts_gated_selftest():
    """Two 3G cells on one UARFCN from two directions (and a clone of the target from a third): the PSC gate must
    give each its own bearing."""
    import umts.phy as U
    import umts.decode as UD
    C.heading("3G PSC-gated DF self-test")
    rng = np.random.default_rng(11)
    f = U.uarfcn_mhz(10612) * 1e6
    lam = C_LIGHT / f
    spacing = 0.06
    frames = 6

    def two(psc, angle, delay, gain):
        x = U.shape(UD.synth_cell(psc, frames, 0, rng, "234", "15", 1, 1))
        x = np.roll(x, delay)
        ph = 2 * math.pi * spacing * math.sin(math.radians(angle)) / lam
        return gain * x, gain * x * np.exp(1j * ph)

    ok = True
    for name, cells, want in (("two cells", [(123, 25.0, 1000, 1.0), (37, -40.0, 9000, 1.0)], {123: [25.0]}),
                              ("clone", [(123, 25.0, 1000, 1.0), (123, -30.0, 30000, 0.8), (37, 0.0, 9000, 1.0)],
                               {123: [25.0, -30.0]})):
        x1 = np.zeros(frames * U.FRAME * U.OS, np.complex64)
        x2 = np.zeros_like(x1)
        for psc, ang, dl, g in cells:
            a, b = two(psc, ang, dl, g)
            x1 += a
            x2 += b
        nz = np.sqrt(np.mean(np.abs(x1) ** 2) * 10 ** (-3 / 10) / 2)          # 3 dB SNR over the band
        x1 = x1 + nz * (rng.standard_normal(len(x1)) + 1j * rng.standard_normal(len(x1)))
        x2 = x2 + nz * (rng.standard_normal(len(x2)) + 1j * rng.standard_normal(len(x2)))
        for psc, angles in want.items():
            bs = _umts_bursts(x1, x2, psc, U.FS, spacing, lam, 0.0)
            got = []
            for i in sorted({b["inst"] for b in bs}):
                sc = sum(b["cross"] for b in bs if b["inst"] == i)
                dp = math.atan2(sc.imag, sc.real)
                got.append(math.degrees(math.asin(max(-1, min(1, dp * lam / (2 * math.pi * spacing))))))
            good = len(got) == len(angles) and all(min(abs(g - a) for g in got) < 4.0 for a in angles)   # other cells on the channel: ~2 deg
            ok &= good
            print("  %s %-9s PSC %d: expected %s, got %s" % (
                C.c("PASS", "green") if good else C.c("FAIL", "red"), name, psc,
                ", ".join("%+.0f" % a for a in angles), ", ".join("%+.1f" % g for g in got) or "nothing"))
    return 0 if ok else 1

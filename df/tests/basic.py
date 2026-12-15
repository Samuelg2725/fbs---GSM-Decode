"""Self-test: two-antenna bearing maths on a synthetic signal."""
import math

import numpy as np

from df.bearing import bearing
from df.consts import C_LIGHT


def _synth(angle_deg, spacing_m, freq_hz, n=200000, snr_db=20.0, cable_phase=0.0, seed=0):
    """Two channels of a test signal arriving at a known angle, for --selftest (no radio)."""
    rng = np.random.default_rng(seed)
    lam = C_LIGHT / freq_hz
    dphi = 2 * math.pi * spacing_m * math.sin(math.radians(angle_deg)) / lam + cable_phase
    base = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64)   # unknown modulation
    noise = 10 ** (-snr_db / 20.0)
    x1 = base + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    x2 = base * np.exp(1j * dphi) + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return x1.astype(np.complex64), x2.astype(np.complex64)



def selftest():
    ok = True
    for freq, sp in ((942.6e6, 0.16), (2437e6, 0.06), (1800e6, 0.08)):
        lam = C_LIGHT / freq
        for ang in (-60, -30, 0, 25, 55):
            x1, x2 = _synth(ang, sp, freq, cable_phase=0.3, seed=ang + int(freq))
            # the cable offset must be calibrated out first (here we know it is 0.3 rad)
            got, coh, _ = bearing(x1, x2, sp, freq, cal_phase=0.3)
            err = abs(got - ang)
            good = err < 3.0 and coh > 0.9
            ok = ok and good
            print("  %6.0f MHz  spacing %.0f mm (lam/2=%.0f mm)  true %+3d deg -> %+6.1f deg  coh %.2f  %s"
                  % (freq / 1e6, sp * 1000, lam / 2 * 1000, ang, got, coh, "ok" if good else "FAIL"))
    # spacing too wide -> ambiguous, should warn (sin out of range folds); just show it
    print("ambiguity check: at 2600 MHz a 16 cm spacing is > lam/2 (%.0f mm) - bearings there are not unique"
          % (C_LIGHT / 2600e6 / 2 * 1000))
    print("\nself-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1

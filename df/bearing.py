"""Two-antenna bearing: the phase between the antennas -> angle off broadside; a text dial of it."""
import math

import numpy as np

from df.consts import C_LIGHT


def bearing(x1, x2, spacing_m, freq_hz, cal_phase=0.0):
    """Phase difference between two coherent channels -> (bearing_deg, confidence 0..1, dphi_rad).
    bearing is the angle off the array boresight (0 = broadside, +/-90 = end-fire), mirrored left/right."""
    n = min(len(x1), len(x2))
    x1, x2 = x1[:n], x2[:n]
    # cross-correlation: angle of mean(conj(x1)*x2) is the average phase of x2 relative to x1, weighted by power
    cross = np.vdot(x1, x2) / n                      # conj(x1) . x2 / n
    p = (np.vdot(x1, x1).real * np.vdot(x2, x2).real) ** 0.5 / n
    coh = abs(cross) / p if p > 0 else 0.0           # coherence 0..1: how steady the phase is = confidence
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    lam = C_LIGHT / freq_hz
    s = dphi * lam / (2 * math.pi * spacing_m)       # sin(theta)
    if s > 1:
        s = 1.0
    elif s < -1:
        s = -1.0
    return math.degrees(math.asin(s)), float(coh), dphi



def _dial(deg):
    """A little text bearing bar from -90 to +90."""
    width = 21
    i = int(round((deg + 90) / 180.0 * (width - 1)))
    i = max(0, min(width - 1, i))
    return "[" + "-" * i + "|" + "-" * (width - 1 - i) + "]"

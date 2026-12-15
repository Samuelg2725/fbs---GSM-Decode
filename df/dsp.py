"""Small signal helpers: keep one channel out of a capture, notch out the radio's DC."""
import numpy as np


def _channel_only(x, rate, half_bw_hz):
    """Zero everything further than half_bw_hz from the centre (FFT mask) - one narrow channel out of a capture.
    The same mask on both antennas keeps their phase difference intact."""
    n = len(x)
    if n == 0:
        return x
    X = np.fft.fft(x)
    f = np.fft.fftfreq(n, 1.0 / rate)
    X[np.abs(f) > half_bw_hz] = 0
    return np.fft.ifft(X).astype(np.complex64)



def _dc_notch(x, rate, half_hz):
    """Remove everything within half_hz of 0 Hz (the radio's DC offset / LO leakage, which drifts a little)."""
    X = np.fft.fft(x)
    f = np.fft.fftfreq(len(x), 1.0 / rate)
    X[np.abs(f) < half_hz] = 0
    return np.fft.ifft(X)

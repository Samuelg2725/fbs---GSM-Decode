"""No-hardware stand-ins: a simulated 4-antenna array and a pretend libbladeRF."""
import math
import time

import numpy as np

from df.array.cal import fractional_delay
from df.array.geometry import positions, steering
from df.consts import C_LIGHT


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
            if on:
                self.sig = None                               # a new TX signal: taken from the next sync_tx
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

"""Blades B + C streaming together on a shared clock, blade A's TX for calibration."""
import time

import numpy as np

import core.common as C
from df.radio.bladerf import Blade, Lib
from df.radio.stream import RxThread, TxThread


CHANS = [("B", 0), ("B", 2), ("C", 0), ("C", 2)]          # (blade, libbladeRF channel) of array channels 1..4



class ArrayRadio(object):
    """Blades B and C streaming together (clock from A through B), and A's TX1 on demand for calibration.
    read(a, n, lags) -> complex [4, n] of absolute sample a (B's count) with each channel's whole-sample lag."""

    def __init__(self, roles, freq, rate, gain, clock="chain", cal_tx="A", tx_above_min=0, buffer_s=3.0,
                 fake_lib=None):
        self.fake_lib = fake_lib
        self.roles, self.freq, self.rate, self.gain = roles, float(freq), float(rate), gain
        self.clock, self.cal_tx, self.tx_above_min, self.buffer_s = clock, cal_tx, tx_above_min, buffer_s
        self.L = None
        self.blades, self.rx, self.tx, self.a = {}, {}, None, None

    def start(self):
        self.L = Lib(self.fake_lib)
        if self.clock == "chain":
            # A's clock out on: borrowed for a moment (stays on after we let go). If the decode holds A, the clock
            # out set by an earlier run is still on (it is kept until the blade is unplugged / power-cycled).
            try:
                a = Blade(self.L, self.roles.get("A"), "A")
                a.clock(output=True)
                a.close()
                C.info("  blade A: clock out ON")
            except RuntimeError as e:
                C.warn("  could not switch blade A's clock out on (%s) - carrying on: an earlier run left it on "
                       "unless A was power-cycled since. The clock check will tell." % e)
        for k in "BC":
            self.blades[k] = Blade(self.L, self.roles.get(k), k)
        if self.clock == "chain":
            self.blades["B"].clock(external=True, output=True)
            self.blades["C"].clock(external=True)
            C.info("  blade B: clock IN from A, clock out ON;  blade C: clock IN from B")
        for k in "BC":
            self.blades[k].tune([0, 2], self.freq, self.rate, self.gain)
        for k in "BC":
            self.rx[k] = RxThread(self.blades[k], self.rate, self.buffer_s).start()
        t_end = time.time() + 5
        while time.time() < t_end and not all(r.started or r.error for r in self.rx.values()):
            time.sleep(0.02)
        bad = [k for k, r in self.rx.items() if not r.started]
        if bad:
            why = "; ".join(self.rx[k].error or "no samples" for k in bad)
            hint = (" - with --clock chain this usually means no clock reaches it: check the U.FL lead "
                    "(A CLK OUT -> B CLK IN, B CLK OUT -> C CLK IN), or test with --clock own" if self.clock == "chain"
                    else "")
            raise RuntimeError("blade %s not streaming (%s)%s" % ("+".join(bad), why, hint))
        return self

    def head(self):
        return min(r.ring.head for r in self.rx.values())

    def errors(self):
        return [r.error for r in self.rx.values() if r.error] + ([self.tx.error] if self.tx and self.tx.error else [])

    def gaps(self):
        return sum(r.gaps for r in self.rx.values())

    def read(self, a, n, lags=(0, 0, 0, 0)):
        out = np.empty((4, n), np.complex128)
        for k, (bl, ch) in enumerate(CHANS):
            raw = self.rx[bl].ring.read(a + lags[k], a + lags[k] + n)
            if raw is None:
                return None
            col = 0 if ch == 0 else 2
            out[k] = (raw[:, col].astype(np.float64) + 1j * raw[:, col + 1]) / 2048.0
        return out

    def clipped(self, a, n, lags=(0, 0, 0, 0)):
        fr = []
        for k, (bl, ch) in enumerate(CHANS):
            raw = self.rx[bl].ring.read(a + lags[k], a + lags[k] + n)
            col = 0 if ch == 0 else 2
            fr.append(float(np.mean(np.abs(raw[:, col:col + 2]) >= 2040)) if raw is not None else 0.0)
        return fr

    def cal_on(self, sig):
        if self.cal_tx == "none":
            return
        t_end = time.time() + (12 if not self.fake_lib else 0.2)
        while True:                                  # the decode may still be letting go of A (it was just stopped)
            try:
                self.a = Blade(self.L, self.roles.get("A"), "A")
                break
            except RuntimeError:
                if time.time() > t_end:
                    raise
                time.sleep(0.5)
        try:
            self.tx = TxThread(self.a, self.freq, self.rate, sig, self.tx_above_min).start()
            C.info("  blade A TX1 on at %.3f MHz, gain %d dB (lowest %s)" % (self.freq / 1e6, self.tx.gain,
                   "+%d" % self.tx_above_min if self.tx_above_min else ""))
        except Exception:
            self.a.close()
            self.a = None
            raise

    def cal_off(self):
        if self.tx:
            self.tx.stop()
            self.tx = None
        if self.a:
            self.a.close()                           # A is free again for the decode
            self.a = None

    def close(self):
        self.cal_off()
        for r in self.rx.values():
            r.stop()
        for k, b in self.blades.items():
            if self.clock == "chain":
                try:
                    b.clock(external=False)          # back to its own clock: other tools use this blade alone
                except Exception:                    # noqa: BLE001
                    pass
            b.close()

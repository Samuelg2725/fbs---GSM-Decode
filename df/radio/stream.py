"""Nonstop blade streaming: RX1+RX2 into a ring (gap-safe), TX of a looping signal."""
import threading

import numpy as np

from df.radio.bladerf import Lib


class RxThread(object):
    """One blade's RX1+RX2 streamed nonstop into a ring (int16 I1 Q1 I2 Q2). The radio's sample counter is checked
    on every block: a gap (USB overrun) is zero-filled, so the timeline - and the calibration - stay valid."""

    def __init__(self, blade, rate, buffer_s):
        from sdr.iq_stream import RingBuffer
        self.b, self.rate = blade, float(rate)
        self.ring = RingBuffer(int(rate * buffer_s))
        self.block = max(4096, int(rate * 0.004) // 1024 * 1024)
        self.error, self.gaps, self.gap_samples, self.started = None, 0, 0, False
        self._stop = threading.Event()
        self.th = threading.Thread(target=self._run, daemon=True)

    def start(self):
        b = self.b
        b.call("bladerf_sync_config", Lib.RX_X2, Lib.SC16_Q11_META, 128, 32768, 32, 3500)
        for ch in (0, 2):
            b.call("bladerf_enable_module", ch, True)
        self.th.start()
        return self

    def _run(self):
        ct, lib = self.b.L.ct, self.b.L.lib
        buf = np.empty((self.block, 4), np.int16)
        meta = self.b.L.Meta()
        expect = None
        try:
            while not self._stop.is_set():
                meta.flags, meta.status = Lib.META_FLAG_RX_NOW, 0
                r = lib.bladerf_sync_rx(self.b.dev, buf.ctypes.data_as(ct.c_void_p), self.block * 2, ct.byref(meta),
                                        3500)
                if r < 0:
                    raise RuntimeError("blade %s receive failed: %s" % (self.b.name, lib.bladerf_strerror(r).decode()))
                got = min(self.block, int(meta.actual_count) // 2 if meta.actual_count else self.block)
                ts = int(meta.timestamp)
                if expect is not None and ts > expect:
                    self.gaps += 1
                    self.gap_samples += ts - expect
                    self.ring.write_zeros(ts - expect)
                expect = ts + got
                self.ring.write(buf[:got])
                self.started = True
        except Exception as e:                       # noqa: BLE001 - reported to the main loop
            self.error = str(e)
        finally:
            for ch in (0, 2):
                try:
                    lib.bladerf_enable_module(self.b.dev, ch, False)
                except Exception:                    # noqa: BLE001
                    pass

    def stop(self):
        self._stop.set()
        self.th.join(timeout=5)



class TxThread(object):
    """Blade A TX1 sending the calibration signal over and over (at its lowest level unless raised)."""

    def __init__(self, blade, freq, rate, sig, above_min_db=0):
        self.b, self.error = blade, None
        g = blade.min_gain(1) + int(above_min_db)
        blade.tune([1], freq, rate, None)
        blade.call("bladerf_set_gain", 1, g)
        self.gain = g
        s = sig / (np.max(np.abs(sig)) + 1e-30) * 0.5               # half full scale: no TX clipping
        iq = np.empty(2 * len(s), np.int16)
        iq[0::2] = np.round(s.real * 2047).astype(np.int16)
        iq[1::2] = np.round(s.imag * 2047).astype(np.int16)
        self.iq, self.n = iq, len(s)
        self._stop = threading.Event()
        self.th = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.b.call("bladerf_sync_config", Lib.TX_X1, Lib.SC16_Q11, 64, 16384, 16, 3500)
        self.b.call("bladerf_enable_module", 1, True)
        self.th.start()
        return self

    def _run(self):
        ct, lib = self.b.L.ct, self.b.L.lib
        try:
            while not self._stop.is_set():
                r = lib.bladerf_sync_tx(self.b.dev, self.iq.ctypes.data_as(ct.c_void_p), self.n, None, 3500)
                if r < 0:
                    raise RuntimeError("blade A transmit failed: %s" % lib.bladerf_strerror(r).decode())
        except Exception as e:                       # noqa: BLE001
            self.error = str(e)

    def stop(self):
        self._stop.set()
        self.th.join(timeout=5)
        try:
            self.b.L.lib.bladerf_enable_module(self.b.dev, 1, False)
        except Exception:                            # noqa: BLE001
            pass

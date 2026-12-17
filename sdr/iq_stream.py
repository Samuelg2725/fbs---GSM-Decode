#!/usr/bin/env python3
"""Continuous two-antenna IQ stream into a rolling buffer (default 2 s), for direction finding without gaps.

The capture-then-process way (record 0.1-0.5 s, stop, decode, record again) is deaf while it decodes, so on a busy
channel every burst sent during the processing is lost. Here the radio streams all the time into a ring buffer that
holds the last --buffer seconds; the decoder works through it behind the radio. Samples older than the buffer are
overwritten whether or not they were looked at - "don't keep anything older than 2 s unless decoded" - and the
consumer reports how much of the air time it actually analysed and how far behind the radio it is.

Every sample has an absolute index since the stream started, so a burst's on-air time is t0 + index / rate - to the
sample (45-50 ns at 20-22 Msps). With libbladeRF's metadata format the radio's own sample counter is checked on every
block, so any gap (USB overrun) is counted and the timeline stays aligned (the gap is filled with zeros).

    from sdr.iq_stream import open_stream
    st = open_stream(freq_hz, rate, gain, buffer_s=2.0)   # BladeStream (radio) - raises if it cannot start
    ...  st.ring.head (samples written), st.ring.read(a, b) -> int16 [n, 4] or None if already overwritten
    st.close()
"""
import threading
import time

import numpy as np

import core.common as C


class RingBuffer(object):
    """The last n samples of a two-antenna stream (int16 I1 Q1 I2 Q2 per row), addressed by absolute sample index."""

    def __init__(self, n, ncol=4):
        self.n = int(n)
        self.buf = np.zeros((self.n, ncol), np.int16)
        self.head = 0                    # absolute index of the next sample to be written (= samples written so far)
        self.lock = threading.Lock()

    def write(self, block):
        k = len(block)
        if k <= 0:
            return
        if k > self.n:                   # more than the whole buffer: only the newest n matter
            self.head += k - self.n
            block = block[-self.n:]
            k = self.n
        with self.lock:
            p = self.head % self.n
            first = min(k, self.n - p)
            self.buf[p:p + first] = block[:first]
            if first < k:
                self.buf[:k - first] = block[first:]
            self.head += k

    def write_zeros(self, k):
        """A gap in the stream (overrun): keep the timeline aligned."""
        self.write(np.zeros((min(int(k), self.n), self.buf.shape[1]), np.int16))
        if k > self.n:
            with self.lock:
                self.head += int(k) - self.n

    def oldest(self):
        return max(0, self.head - self.n)

    def read(self, a, b):
        """Copy of absolute samples [a, b), or None when part of it has already been overwritten / not written."""
        a, b = int(a), int(b)
        with self.lock:
            if a < max(0, self.head - self.n) or b > self.head or b <= a:
                return None
            pa, k = a % self.n, b - a
            first = min(k, self.n - pa)
            out = np.empty((k, self.buf.shape[1]), np.int16)
            out[:first] = self.buf[pa:pa + first]
            if first < k:
                out[first:] = self.buf[:k - first]
        # re-check: the writer may have lapped us while copying
        if a < self.head - self.n:
            return None
        return out


class _StreamBase(object):
    """Common bits: ring, rate, t0 (host time of absolute sample 0), counters, reader thread."""

    def __init__(self, rate, buffer_s):
        self.rate = float(rate)
        self.ring = RingBuffer(int(rate * buffer_s))
        self.buffer_s = float(buffer_s)
        self.t0 = None
        self.overruns = 0                # blocks the radio reported as overrun, or timestamp jumps
        self.gap_samples = 0             # samples lost to those gaps (zero-filled)
        self.error = None
        self.gap_check = False           # True when the radio's own sample counter is being checked
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run_safe, daemon=True)

    def _run_safe(self):
        try:
            self._run()
        except Exception as e:           # noqa: BLE001 - reported to the consumer
            self.error = str(e)

    def start(self):
        self.thread.start()
        t_end = time.time() + 5.0
        while self.t0 is None and self.error is None and time.time() < t_end:
            time.sleep(0.01)
        if self.error:
            raise RuntimeError(self.error)
        if self.t0 is None:
            self._stop.set()
            raise RuntimeError("the stream delivered no samples in 5 s")
        return self

    def time_of(self, idx):
        """Host-clock time of absolute sample idx."""
        return (self.t0 or 0.0) + idx / self.rate

    def set_gain(self, g1, g2):
        pass

    def set_freq(self, freq_hz):
        """Retune the running stream (no stop/start). Samples from before the retune are still in the ring."""
        self.freq_hz = freq_hz

    def close(self):
        self._stop.set()
        self.thread.join(timeout=3.0)


class BladeStream(_StreamBase):
    """BladeRF 2.0, RX1+RX2 (same tuner), streamed through libbladeRF's sync interface into the ring."""

    SC16_Q11, SC16_Q11_META = 0, 1
    META_FLAG_RX_NOW = 1 << 31
    META_STATUS_OVERRUN = 1 << 0

    def __init__(self, freq_hz, rate, gain, gain2=None, buffer_s=2.0, block_s=0.004):
        _StreamBase.__init__(self, rate, buffer_s)
        import ctypes as ct
        import sdr.radio as L
        self.ct = ct
        self.radio = L.LibRadio(True)            # opens the device and loads libbladeRF
        self.lib, self.dev = self.radio.lib, self.radio.dev
        self.chans = [0, 2]
        self.freq_hz, self.gain = freq_hz, [gain, gain if gain2 is None else gain2]
        self.block = max(1024, int(rate * block_s) // 1024 * 1024)

        class _Meta(ct.Structure):
            _fields_ = [("timestamp", ct.c_uint64), ("flags", ct.c_uint32), ("status", ct.c_uint32),
                        ("actual_count", ct.c_uint), ("reserved", ct.c_uint8 * 32)]
        self._Meta = _Meta
        self.lib.bladerf_sync_rx.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_uint]

    def _setup(self, fmt):
        lib, dev, ok = self.lib, self.dev, self.radio._ok
        for ch in self.chans:
            ok(lib.bladerf_set_sample_rate(dev, ch, int(self.rate), None), "set sample rate")
            ok(lib.bladerf_set_bandwidth(dev, ch, int(min(self.rate * 0.9, 56e6)), None), "set bandwidth")
            ok(lib.bladerf_set_frequency(dev, ch, int(self.freq_hz)), "set frequency")
        # more and bigger USB buffers than the one-shot capture: the consumer is Python and must never stall the radio
        ok(lib.bladerf_sync_config(dev, 2, fmt, 128, 32768, 32, 3500), "configure stream")   # 2 = RX_X2 (two ch)
        for i, ch in enumerate(self.chans):
            ok(lib.bladerf_set_gain_mode(dev, ch, 1), "set manual gain")
            ok(lib.bladerf_set_gain(dev, ch, int(self.gain[i])), "set gain")
        for ch in self.chans:
            ok(lib.bladerf_enable_module(dev, ch, True), "start receiving")

    def _stop_rx(self):
        for ch in self.chans:
            try:
                self.lib.bladerf_enable_module(self.dev, ch, False)
            except Exception:                    # noqa: BLE001
                pass

    def set_gain(self, g1, g2):
        self.gain = [g1, g2]
        for i, ch in enumerate(self.chans):
            try:
                self.lib.bladerf_set_gain(self.dev, ch, int(self.gain[i]))
            except Exception:                    # noqa: BLE001
                pass

    def set_freq(self, freq_hz):
        self.freq_hz = freq_hz
        for ch in self.chans:
            r = self.lib.bladerf_set_frequency(self.dev, ch, int(freq_hz))
            if r < 0:
                raise RuntimeError("retune failed: %s" % self.lib.bladerf_strerror(r).decode())

    def _run(self):
        ct = self.ct
        buf = np.empty((self.block, 4), np.int16)
        meta = self._Meta()
        # metadata format first (the radio's sample counter -> real gap detection); plain format if it is refused
        try:
            self._setup(self.SC16_Q11_META)
            self.gap_check = True
        except RuntimeError as e:
            C.warn("  stream: metadata format refused (%s) - streaming without the gap check" % e)
            self._stop_rx()
            self._setup(self.SC16_Q11)
            self.gap_check = False
        expect = None
        try:
            while not self._stop.is_set():
                if self.gap_check:
                    meta.flags = self.META_FLAG_RX_NOW
                    meta.status = 0
                    ret = self.lib.bladerf_sync_rx(self.dev, buf.ctypes.data_as(ct.c_void_p), self.block * 2,
                                                   ct.byref(meta), 3500)
                else:
                    ret = self.lib.bladerf_sync_rx(self.dev, buf.ctypes.data_as(ct.c_void_p), self.block * 2,
                                                   None, 3500)
                if ret < 0:
                    raise RuntimeError("libbladeRF receive failed: %s" % self.lib.bladerf_strerror(ret).decode())
                got = self.block
                if self.gap_check:
                    got = min(self.block, int(meta.actual_count) // 2 if meta.actual_count else self.block)
                    ts = int(meta.timestamp)
                    if expect is not None and ts > expect:
                        self.overruns += 1
                        self.gap_samples += ts - expect
                        self.ring.write_zeros(ts - expect)
                    elif meta.status & self.META_STATUS_OVERRUN:
                        self.overruns += 1
                    expect = ts + got
                if self.t0 is None:
                    self.t0 = time.time() - got / self.rate          # the block has just arrived
                self.ring.write(buf[:got])
        finally:
            self._stop_rx()

    def close(self):
        _StreamBase.close(self)
        try:
            self.radio.close()
        except Exception:                        # noqa: BLE001
            pass


class ArrayStream(_StreamBase):
    """Plays a prepared int16 [n, 4] array in real time, looping - for --selftest and testing without a radio."""

    def __init__(self, raw, rate, buffer_s=2.0, block_s=0.004, speed=1.0):
        _StreamBase.__init__(self, rate, buffer_s)
        self.raw = raw
        self.block = max(256, int(rate * block_s))
        self.speed = speed

    def _run(self):
        pos, n, t_start = 0, len(self.raw), time.time()
        self.t0 = t_start
        written = 0
        while not self._stop.is_set():
            k = self.block
            blk = self.raw[pos:pos + k]
            if len(blk) < k:
                blk = np.concatenate([blk, self.raw[:k - len(blk)]])
            pos = (pos + k) % n
            self.ring.write(blk)
            written += k
            ahead = t_start + written / (self.rate * self.speed) - time.time()
            if ahead > 0:
                time.sleep(ahead)


class StreamRadio(object):
    """Drop-in for lte.decode.LibRadio (same .raw() / .close()) backed by a NONSTOP stream: the radio never stops
    between "recordings", every .raw() call just hands back samples already in the rolling buffer.

      - short reads (a quick "which cells are here" look) are CONTIGUOUS: each starts where the last one ended,
        so nothing on air is skipped as long as processing keeps up (if it falls behind by more than the
        buffer, the newest samples are taken and the skipped air is counted);
      - long reads (>= 0.5 s, e.g. 1 s to decode SIB1) return the NEWEST samples straight away - that second of
        air is already in the buffer, there is no extra wait for it;
      - a gain change is applied to the running stream and only samples received after it (+5 ms) are used.
    .covered() / .elapsed() say how much of the air time was handed out."""

    SETTLE_S = 0.005
    RETUNE_SETTLE_S = 0.003          # the AD9361 settles in well under 1 ms; 3 ms margin

    def __init__(self, dual=True, buffer_s=2.5, opener=None):
        self.dual = dual
        self.buffer_s = buffer_s
        self.opener = opener or (lambda f, r, g1, g2, b: open_stream(f, r, g1, g2, buffer_s=b))
        self.st = None
        self.key = None
        self.gain = None
        self.min_start = 0
        self.last_end = None
        self.cov = 0
        self.start_head = 0
        self.skipped = 0

    MAX_BUFFER_BYTES = 500e6     # rolling buffer limit: 2.6 s at 15.36 Msps fits; at 30.72 Msps it is ~2 s

    def buffer_for(self, rate):
        """Seconds of rolling buffer at this rate: buffer_s, but at most MAX_BUFFER_BYTES (never under 1.3 s - a
        4G full decode records 1 s)."""
        per_s = float(rate) * (8 if self.dual else 4)            # int16 I + Q per channel
        return min(self.buffer_s, max(1.3, self.MAX_BUFFER_BYTES / per_s))

    def _open(self, freq_hz, rate, gain, gain2):
        if self.st is not None:
            self.st.close()
        self.st = self.opener(freq_hz, rate, gain, gain2, self.buffer_for(rate))
        self.key, self.gain = (freq_hz, rate), (gain, gain2)
        self.min_start = self.st.ring.head
        self.start_head = self.st.ring.head
        self.last_end = None

    def raw(self, freq_hz, rate, secs, gain, gain2=None):
        import sdr.radio as L
        gain2 = gain if gain2 is None else gain2
        try:
            if self.st is not None and self.key[1] == rate and self.key[0] != freq_hz \
                    and hasattr(self.st, "set_freq"):
                # hop to another channel on the running stream: retune, use only samples after it settles
                self.st.set_freq(freq_hz)
                self.key = (freq_hz, rate)
                self.min_start = self.st.ring.head + int(rate * self.RETUNE_SETTLE_S)
                self.last_end = None
                self.hops = getattr(self, "hops", 0) + 1
            if self.st is None or self.key != (freq_hz, rate):
                self._open(freq_hz, rate, gain, gain2)
            elif self.gain != (gain, gain2):
                self.st.set_gain(gain, gain2)
                self.gain = (gain, gain2)
                self.min_start = self.st.ring.head + int(rate * self.SETTLE_S)
                self.last_end = None
            ring = self.st.ring
            n = int(rate * (secs + 0.01))
            n = min(n, ring.n - int(rate * 0.05))
            head = ring.head
            if secs >= 0.5 or self.last_end is None:
                end = max(head, self.min_start + n)
            else:
                end = max(self.last_end + n, self.min_start + n)
                if end - n < head - ring.n + int(rate * 0.25):       # fell (nearly) a whole buffer behind
                    self.skipped += max(0, head - n - self.last_end)
                    end = head
            t_stop = time.time() + secs + 5.0
            while ring.head < end:
                if self.st.error:
                    raise RuntimeError(self.st.error)
                if time.time() > t_stop:
                    raise RuntimeError("the stream stopped delivering samples")
                time.sleep(0.002)
            a = end - n
            self.last_a = a                  # absolute sample index of this read's first sample
            buf = ring.read(a, end)
            if buf is None:
                raise RuntimeError("samples were overwritten before they were read")
            prev = self.last_end if self.last_end is not None else a
            self.cov += max(0, end - max(a, prev))
            self.last_end = max(self.last_end or 0, end)
            L.CAPTURE_T[0] = self.st.time_of(a)
            return buf if self.dual else buf[:, :2].copy()
        except RuntimeError as e:
            C.warn("  stream read failed: %s" % e)
            return None

    def covered(self):
        """Fraction of the air time since the stream (re)started that was handed out at least once."""
        if self.st is None:
            return 0.0
        return min(1.0, self.cov / float(max(1, self.st.ring.head - self.start_head)))

    def close(self):
        if self.st is not None:
            self.st.close()
            self.st = None


def open_stream(freq_hz, rate, gain, gain2=None, buffer_s=2.0):
    """Start the BladeRF stream - or the LimeSDR's with SDR=lime (raises RuntimeError if it cannot)."""
    import sdr.lime as lime
    if lime.ACTIVE:
        return lime.open_stream(freq_hz, rate, gain, gain2, buffer_s)
    return BladeStream(freq_hz, rate, gain, gain2, buffer_s).start()


def to_iq(raw):
    """int16 [n, 4] -> (x1, x2) complex64, full scale 1.0, DC removed."""
    x1 = (raw[:, 0].astype(np.float32) + 1j * raw[:, 1].astype(np.float32)) / 2048.0
    x2 = (raw[:, 2].astype(np.float32) + 1j * raw[:, 3].astype(np.float32)) / 2048.0
    return (x1 - np.mean(x1)).astype(np.complex64), (x2 - np.mean(x2)).astype(np.complex64)


def from_iq(x1, x2):
    """(x1, x2) complex -> int16 [n, 4] (for tests)."""
    a = np.empty((len(x1), 4), np.float32)
    a[:, 0], a[:, 1], a[:, 2], a[:, 3] = x1.real, x1.imag, x2.real, x2.imag
    return np.clip(np.round(a * 2048.0), -2048, 2047).astype(np.int16)

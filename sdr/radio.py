"""The radio: one-shot captures from a BladeRF (libbladeRF kept open, or bladeRF-cli), or from a LimeSDR when
SDR=lime is set (sdr/lime.py swaps the BladeRF parts for its own when this module is imported).

Every capture comes back as int16 rows [I1, Q1] (one antenna) or [I1, Q1, I2, Q2] (two), where 2048 = full scale.

    import sdr.radio as R
    R.RADIO[0] = R.LibRadio(dual=True)        # keep the radio open (optional: without it bladeRF-cli is used)
    raw = R.capture_raw(806e6, 7.68e6, 0.05, gain=30, dual=True)
    x1, x2 = R.to_iq(raw, 0), R.to_iq(raw, 2)

The blade is chosen with FBS_BLADE=<serial> (several plugged in); see core.common.blade_devstr()."""
import os
import subprocess
import sys
import time

import numpy as np

import core.common as C

BLADE_LIBS = "/usr/local/lib"
# Per-user, per-process scratch file. A fixed name collided across privilege levels: the dashboard starts tools
# as root (sudo), compare_scan re-runs the SDR as the normal user, and /dev/shm is sticky, so a root-owned
# _lte.sc16 could not be deleted by the user's run -> PermissionError. Keeping it unique sidesteps that entirely.
SC16 = "/dev/shm/_lte_%d_%d.sc16" % (os.getuid(), os.getpid())


def _bladerf_cli(cmd):
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = BLADE_LIBS + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    return subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def _cli_raw(freq_hz, rate, secs, gain, dual, gain2=None):
    """bladeRF-cli capture (opens the radio each time) -> int16 array, one row per sample:
    [I1, Q1] or [I1, Q1, I2, Q2]. Includes the tuning transient. None on failure."""
    n = int(rate * (secs + 0.01))
    chans = 2 if dual else 1
    try:
        if os.path.exists(SC16):
            os.remove(SC16)
    except OSError:
        pass                                             # someone else's stale file - our name is unique, ignore it
    cmd = ["bladeRF-cli"] + (["-d", C.blade_devstr()] if C.blade_devstr() else []) + [
           "-e", "set agc off" if dual else "set agc rx off",
           "-e", "set frequency rx %d" % int(freq_hz),
           "-e", "set samplerate rx %d" % int(rate),
           "-e", "set bandwidth rx %d" % int(min(rate * 0.9, 56e6))]
    if dual:
        # with two channels, n= counts the samples of both; gains must be set after 'rx config' to reach both
        cmd += ["-e", "rx config file=%s format=bin n=%d channel=1,2 samples=16384 buffers=64 xfers=16 "
                "timeout=20000" % (SC16, 2 * n),
                "-e", "set gain rx1 %d" % int(gain), "-e", "set gain rx2 %d" % int(gain if gain2 is None else gain2)]
    else:
        cmd += ["-e", "set gain rx %d" % int(gain),
                "-e", "rx config file=%s format=bin n=%d samples=16384 buffers=64 xfers=16 timeout=20000"
                % (SC16, n)]
    p = _bladerf_cli(cmd + ["-e", "rx start", "-e", "rx wait %d" % int(secs * 3000 * chans + 15000)])
    size = os.path.getsize(SC16) if os.path.exists(SC16) else 0
    if size:
        # the file was last written when the last sample arrived: the first sample was on air the recording's
        # length before that (bladeRF-cli's start-up time, which varies, is not counted)
        CAPTURE_T[0] = os.stat(SC16).st_mtime_ns / 1e9 - size // (4 * chans) / float(rate)
    if size < n * 4 * chans * 0.9:
        C.warn("  capture failed (%d of %d bytes); bladeRF-cli said: %s" % (
            size, n * 4 * chans, p.stdout.decode(errors="replace")[-300:]))
        return None
    raw = np.fromfile(SC16, np.int16)
    os.remove(SC16)
    return raw[:raw.size // (2 * chans) * 2 * chans].reshape(-1, 2 * chans)


class LibRadio(object):
    """Keeps the BladeRF open between captures, through libbladeRF itself (the same library bladeRF-cli uses),
    saving the time bladeRF-cli needs to open the radio on every capture."""

    RX_X1, RX_X2, SC16_Q11, GAIN_MGC = 0, 2, 0, 1

    def __init__(self, dual):
        import ctypes
        import ctypes.util
        self.ct = ctypes
        path = os.path.join(BLADE_LIBS, "libbladeRF.so")
        if not os.path.exists(path):
            path = ctypes.util.find_library("bladeRF") or "libbladeRF.so.2"
        lib = self.lib = ctypes.CDLL(path)
        lib.bladerf_open.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p]
        lib.bladerf_close.argtypes = [ctypes.c_void_p]
        lib.bladerf_close.restype = None
        lib.bladerf_strerror.restype = ctypes.c_char_p
        lib.bladerf_set_frequency.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint64]
        lib.bladerf_set_sample_rate.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32,
                                                ctypes.POINTER(ctypes.c_uint32)]
        lib.bladerf_set_bandwidth.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32,
                                              ctypes.POINTER(ctypes.c_uint32)]
        lib.bladerf_set_gain_mode.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.bladerf_set_gain.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.bladerf_sync_config.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
                                            ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
        lib.bladerf_enable_module.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_bool]
        lib.bladerf_sync_rx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                                        ctypes.c_uint]
        self.dev = ctypes.c_void_p()
        dev = C.blade_devstr()                                # FBS_BLADE: this tool's blade (several plugged in)
        self._ok(lib.bladerf_open(ctypes.byref(self.dev), dev.encode() if dev else None), "open")
        self.chans = [0, 2] if dual else [0]                  # BLADERF_CHANNEL_RX(0), BLADERF_CHANNEL_RX(1)
        self.rate = self.freq = None

    def _ok(self, ret, what):
        if ret < 0:
            raise RuntimeError("libbladeRF %s failed: %s" % (what, self.lib.bladerf_strerror(ret).decode()))

    def raw(self, freq_hz, rate, secs, gain, gain2=None):
        ct, lib, dev = self.ct, self.lib, self.dev
        try:
            if rate != self.rate:
                for ch in self.chans:
                    self._ok(lib.bladerf_set_sample_rate(dev, ch, int(rate), None), "set sample rate")
                    self._ok(lib.bladerf_set_bandwidth(dev, ch, int(min(rate * 0.9, 56e6)), None), "set bandwidth")
                self.rate = rate
            if freq_hz != self.freq:
                for ch in self.chans:
                    self._ok(lib.bladerf_set_frequency(dev, ch, int(freq_hz)), "set frequency")
                self.freq = freq_hz
            # turning the receiver off at the end of a capture also releases the stream, so it is set up again
            # for every capture (cheap compared with re-opening the radio)
            self._ok(lib.bladerf_sync_config(dev, self.RX_X2 if len(self.chans) == 2 else self.RX_X1,
                                             self.SC16_Q11, 64, 16384, 16, 5000), "configure stream")
            for i, ch in enumerate(self.chans):
                g = gain if (i == 0 or gain2 is None) else gain2
                self._ok(lib.bladerf_set_gain_mode(dev, ch, self.GAIN_MGC), "set manual gain")
                self._ok(lib.bladerf_set_gain(dev, ch, int(g)), "set gain")
            n = int(rate * (secs + 0.01))
            nch = len(self.chans)
            buf = np.empty((n, 2 * nch), np.int16)             # with two channels: I1 Q1 I2 Q2 per sample
            for ch in self.chans:
                self._ok(lib.bladerf_enable_module(dev, ch, True), "start receiving")
            try:
                self._ok(lib.bladerf_sync_rx(dev, buf.ctypes.data_as(ct.c_void_p), n * nch, None,
                                             int(secs * 1000 + 5000)), "receive")
                CAPTURE_T[0] = time.time() - n / float(rate)     # the last sample has just arrived
            finally:
                for ch in self.chans:
                    lib.bladerf_enable_module(dev, ch, False)
            return buf
        except RuntimeError as e:
            C.warn("  capture failed: %s" % e)
            return None

    def close(self):
        if self.dev:
            self.lib.bladerf_close(self.dev)
            self.dev = None


CAPTURE_T = [None]       # on-air time (Pi clock) of the last capture's first sample
RADIO = [None]           # a LibRadio when the radio is kept open, else bladeRF-cli is used
LAST_RAW = [None]        # int16 samples of the last capture (tuning transient removed), for saving
KEEP_RAW = [False]       # lte/track.py sets this; lte/decode.py does not need the raw copy
SDR_NAME = "BladeRF"

if os.environ.get("SDR", "").strip().lower() in ("lime", "limesdr"):     # SDR=lime: LimeSDR instead of BladeRF
    import sdr.lime as sdr_lime
    sdr_lime.install(sys.modules[__name__])          # swaps LibRadio / _cli_raw / SDR_NAME for the Lime ones


def capture_raw(freq_hz, rate, secs, gain, dual, gain2=None):
    """One capture -> int16 array [I1, Q1(, I2, Q2)] per row, tuning transient removed, or None.
    gain2: RX2's gain when it differs from RX1's (the two antennas have independent gains)."""
    CAPTURE_T[0] = None
    if RADIO[0] is not None:
        raw = RADIO[0].raw(freq_hz, rate, secs, gain, gain2)
    else:
        raw = _cli_raw(freq_hz, rate, secs, gain, dual, gain2)
    if raw is None:
        return None
    raw = raw[int(rate * 0.01):]
    if CAPTURE_T[0] is not None:
        CAPTURE_T[0] += int(rate * 0.01) / float(rate)          # the tuning transient dropped above
    LAST_RAW[0] = raw if KEEP_RAW[0] else None
    return raw


def to_iq(raw, col):
    """Columns col, col+1 of a capture -> complex64, full scale 1.0."""
    return ((raw[:, col].astype(np.float32) + 1j * raw[:, col + 1].astype(np.float32)) / 2048.0).astype(
        np.complex64)


_to_iq = to_iq                                           # older name, still used by callers

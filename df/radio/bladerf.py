"""libbladeRF through ctypes: open a blade by serial, clocks, tuning, gain range."""
import math
import os

from df.array.config import _short


# ------------------------------------------------------------------------------------------------------ hardware
class Lib(object):
    """libbladeRF through ctypes (the same library the rest of the rig uses)."""

    RX_X2, TX_X1, SC16_Q11, SC16_Q11_META = 2, 1, 0, 1
    CLOCK_ONBOARD, CLOCK_EXTERNAL = 0, 1
    META_FLAG_RX_NOW = 1 << 31
    META_FLAG_TX_BURST_START, META_FLAG_TX_BURST_END, META_FLAG_TX_NOW = 1 << 0, 1 << 1, 1 << 2

    def __init__(self, fake=None):
        import ctypes as ct
        import ctypes.util
        self.ct = ct
        if fake is not None:
            class _Fn(object):
                def __init__(self, f):
                    self.f = f

                def __call__(self, *a):
                    return self.f(*a)
            import types
            lib = self.lib = types.SimpleNamespace(**{k: _Fn(getattr(fake, k)) for k in dir(fake)
                                                      if k.startswith("bladerf_")})
        else:
            path = "/usr/local/lib/libbladeRF.so"
            if not os.path.exists(path):
                path = ctypes.util.find_library("bladeRF") or "libbladeRF.so.2"
            lib = self.lib = ct.CDLL(path)
        vp = ct.c_void_p
        lib.bladerf_open.argtypes = [ct.POINTER(vp), ct.c_char_p]
        lib.bladerf_close.argtypes = [vp]
        lib.bladerf_close.restype = None
        lib.bladerf_strerror.restype = ct.c_char_p
        lib.bladerf_set_frequency.argtypes = [vp, ct.c_int, ct.c_uint64]
        lib.bladerf_set_sample_rate.argtypes = [vp, ct.c_int, ct.c_uint32, ct.POINTER(ct.c_uint32)]
        lib.bladerf_set_bandwidth.argtypes = [vp, ct.c_int, ct.c_uint32, ct.POINTER(ct.c_uint32)]
        lib.bladerf_set_gain_mode.argtypes = [vp, ct.c_int, ct.c_int]
        lib.bladerf_set_gain.argtypes = [vp, ct.c_int, ct.c_int]
        lib.bladerf_sync_config.argtypes = [vp, ct.c_int, ct.c_int, ct.c_uint, ct.c_uint, ct.c_uint, ct.c_uint]
        lib.bladerf_enable_module.argtypes = [vp, ct.c_int, ct.c_bool]
        lib.bladerf_sync_rx.argtypes = [vp, vp, ct.c_uint, vp, ct.c_uint]
        lib.bladerf_sync_tx.argtypes = [vp, vp, ct.c_uint, vp, ct.c_uint]
        lib.bladerf_set_clock_select.argtypes = [vp, ct.c_int]
        lib.bladerf_set_clock_output.argtypes = [vp, ct.c_bool]

        class Range(ct.Structure):
            _fields_ = [("min", ct.c_int64), ("max", ct.c_int64), ("step", ct.c_int64), ("scale", ct.c_float)]

        class Meta(ct.Structure):
            _fields_ = [("timestamp", ct.c_uint64), ("flags", ct.c_uint32), ("status", ct.c_uint32),
                        ("actual_count", ct.c_uint), ("reserved", ct.c_uint8 * 32)]
        self.Range, self.Meta = Range, Meta
        if fake is not None:
            fake._Range = Range
        lib.bladerf_get_gain_range.argtypes = [vp, ct.c_int, ct.POINTER(ct.POINTER(Range))]

    def ok(self, ret, what):
        if ret < 0:
            raise RuntimeError("%s failed: %s" % (what, self.lib.bladerf_strerror(ret).decode()))



class Blade(object):
    def __init__(self, lib, serial, name):
        self.L, self.serial, self.name = lib, serial, name
        self.dev = lib.ct.c_void_p()
        ident = ("*:serial=%s" % serial).encode() if serial else None
        r = lib.lib.bladerf_open(lib.ct.byref(self.dev), ident)
        if r < 0:
            raise RuntimeError("blade %s (%s) would not open: %s - is another program (decode / DF) using it?"
                               % (name, _short(serial), lib.lib.bladerf_strerror(r).decode()))

    def call(self, fn, *a):
        self.L.ok(getattr(self.L.lib, fn)(self.dev, *a), "blade %s %s" % (self.name, fn))

    def clock(self, external=None, output=None):
        if external is not None:
            self.call("bladerf_set_clock_select", Lib.CLOCK_EXTERNAL if external else Lib.CLOCK_ONBOARD)
        if output is not None:
            self.call("bladerf_set_clock_output", bool(output))

    def tune(self, chans, freq, rate, gain=None):
        for ch in chans:
            self.call("bladerf_set_sample_rate", ch, int(rate), None)
            self.call("bladerf_set_bandwidth", ch, int(min(max(rate * 0.9, 200e3), 56e6)), None)
            self.call("bladerf_set_frequency", ch, int(freq))
            if gain is not None:
                self.call("bladerf_set_gain_mode", ch, 1)
                self.call("bladerf_set_gain", ch, int(gain))

    def min_gain(self, ch):
        ct = self.L.ct
        p = ct.POINTER(self.L.Range)()
        self.call("bladerf_get_gain_range", ch, ct.byref(p))
        r = p.contents
        return int(math.ceil(r.min * (r.scale or 1.0)))

    def close(self):
        if self.dev:
            self.L.lib.bladerf_close(self.dev)
            self.dev = None

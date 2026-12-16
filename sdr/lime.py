#!/usr/bin/env python3
"""LimeSDR support (LimeSDR USB / LimeSDR Mini / LimeSDR XTRX) through SoapySDR, without touching the BladeRF code.

Use it by putting SDR=lime in front of any command, e.g.
    SDR=lime python3 lte/decode.py --uk
    SDR=lime python3 nr/decode.py --uk
    SDR=lime python3 wifi/decode.py
    SDR=lime python3 gsm/scan.py --band 900
Without SDR=lime everything uses the BladeRF exactly as before.

Optional settings (environment variables):
    LIME_ANT     force one receive input (LNAL = RX1_L, LNAH = RX1_H, LNAW = RX1_W). Default: picked by frequency,
                 RX1_L (LNAL) below 2 GHz and RX1_H (LNAH) from 2 GHz up - so connect antennas to RX1_L and RX1_H
    LIME_ARGS    extra SoapySDR device arguments, e.g. "serial=1D3A..." when more than one Lime is plugged in
    LIME_GAIN_OFFSET   dB added to every gain asked for (default 0). The Lime's gain scale (0-73 dB) is not the
                 BladeRF's; if the level lines show clipping or very low levels, adjust this rather than --gain.

Two receive channels (LimeSDR USB, XTRX): --dual and direction finding work - antennas on RX1_L + RX2_L (below
2 GHz) or RX1_H + RX2_H (from 2 GHz). Both channels share the Lime's one receive synthesiser, so their phase is
locked together; the fixed offset between them is taken out by "Zero on target" on the DF page, as on the blade.
The LimeSDR Mini has one receive channel: decoding and scans only, no DF and no --dual.
Not with a Lime: the 3-blade array and the one-blade coherence test (they need BladeRF clock / TX features).

The dashboard sets SDR=lime and LIME_ARGS=serial=... by itself for a tool whose job (Settings) is given to a Lime.

Install:  sudo apt install soapysdr-tools python3-soapysdr soapysdr-module-lms7 limesuite
Check:    SoapySDRUtil --find="driver=lime"     or     python3 sdr/lime.py --check
"""
import glob
import os
import sys
import time

import numpy as np

if __name__ == "__main__":
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from sdr.iq_stream import _StreamBase                # noqa: E402  (iq_stream imports this file only lazily)

# USB ids: LimeSDR USB (Cypress FX3, 1d50:6108); LimeSDR Mini v1 / v2 (FTDI FT601, 0403:601f, product "LimeSDR Mini")
LIME_USB = {("1d50", "6108"): ("LimeSDR USB", 2), ("0403", "601f"): ("LimeSDR Mini", 1)}

ACTIVE = os.environ.get("SDR", "").strip().lower() in ("lime", "limesdr")


def list_limes():
    """Plugged-in Limes from sysfs (nothing is opened): [{"serial", "usb", "speed_mbps", "product", "rx"}]."""
    out = []
    for d in sorted(glob.glob("/sys/bus/usb/devices/*")):
        def rd(name, d=d):
            try:
                with open(os.path.join(d, name)) as fh:
                    return fh.read().strip()
            except OSError:
                return ""
        hit = LIME_USB.get((rd("idVendor").lower(), rd("idProduct").lower()))
        if not hit:
            continue
        prod = rd("product")
        if hit[0] == "LimeSDR Mini" and prod and "lime" not in prod.lower():
            continue                                     # some other FT601 board
        sp = rd("speed")
        out.append({"serial": rd("serial"), "usb": os.path.basename(d), "speed_mbps": int(sp) if sp.isdigit() else None,
                    "product": prod or hit[0], "rx": hit[1], "kind": "lime"})
    return out


def soapy_ok():
    """-> (True, "") when python3-soapysdr and the Lime module are installed, else (False, what is missing)."""
    import importlib.util
    if importlib.util.find_spec("SoapySDR") is None:
        return False, "python3-soapysdr not installed"
    mods = glob.glob("/usr/lib/*/SoapySDR/modules*/libLMS7Support.so") + \
        glob.glob("/usr/local/lib*/SoapySDR/modules*/libLMS7Support.so") + \
        glob.glob("/usr/lib/*/SoapySDR/modules*/libLimeSuite*.so")
    if not mods:
        return False, "the SoapySDR Lime module (soapysdr-module-lms7) is not installed"
    return True, ""


def device_args():
    extra = os.environ.get("LIME_ARGS", "").strip()
    return "driver=lime" + ("," + extra if extra else "")


def osmosdr_args():
    """Device string for gr-osmosdr (GSM scanners)."""
    extra = os.environ.get("LIME_ARGS", "").strip()
    return "soapy=0,driver=lime" + ("," + extra if extra else "")


def antenna_for(freq_hz, ants=("LNAL", "LNAH", "LNAW")):
    """RX1_L (LNAL) below 2 GHz, RX1_H (LNAH) from 2 GHz, unless LIME_ANT forces one."""
    want = os.environ.get("LIME_ANT", "").strip().upper() or ("LNAL" if freq_hz < 2e9 else "LNAH")
    if want in ants:
        return want
    return "LNAW" if "LNAW" in ants else (ants[0] if ants else None)


def _gain(g):
    return float(g) + float(os.environ.get("LIME_GAIN_OFFSET", "0") or 0)


class LimeRadio(object):
    """Same interface as lte.decode.LibRadio: raw(freq_hz, rate, secs, gain, gain2) -> int16 array with columns
    [I1, Q1] or [I1, Q1, I2, Q2], scaled so that /2048 gives the same full scale as the BladeRF (1.0)."""

    def __init__(self, dual):
        import SoapySDR
        from SoapySDR import SOAPY_SDR_RX, SOAPY_SDR_CF32
        self.S, self.RX, self.CF32 = SoapySDR, SOAPY_SDR_RX, SOAPY_SDR_CF32
        self.dev = SoapySDR.Device(device_args())
        nrx = self.dev.getNumChannels(SOAPY_SDR_RX)
        if dual and nrx < 2:
            raise RuntimeError("this LimeSDR has only one receive channel (LimeSDR Mini) - two-antenna work "
                               "(direction finding, --dual) needs a LimeSDR USB or the BladeRF")
        self.chans = [0, 1] if dual else [0]
        self.ants = self.dev.listAntennas(SOAPY_SDR_RX, 0)
        self.ant = None
        for ch in self.chans:
            try:
                self.dev.setGainMode(SOAPY_SDR_RX, ch, False)
            except Exception:
                pass
        self.rate = self.freq = None
        self.stream = None

    def _setup(self, freq_hz, rate):
        d = self.dev
        if rate != self.rate:
            if self.stream is not None:
                d.closeStream(self.stream)
                self.stream = None
            for ch in self.chans:
                d.setSampleRate(self.RX, ch, float(rate))
                # the Lime's analogue filter cannot go below ~1.4 MHz; ask for at least that
                d.setBandwidth(self.RX, ch, float(max(min(rate * 0.9, 56e6), 1.5e6)))
            self.rate = rate
        if freq_hz != self.freq:
            ant = antenna_for(freq_hz, self.ants)
            if ant and ant != self.ant:
                for ch in self.chans:
                    d.setAntenna(self.RX, ch, ant)
                self.ant = ant
            for ch in self.chans:
                d.setFrequency(self.RX, ch, float(freq_hz))
            self.freq = freq_hz
        if self.stream is None:
            self.stream = d.setupStream(self.RX, self.CF32, self.chans)

    def raw(self, freq_hz, rate, secs, gain, gain2=None):
        import lte.decode as L
        try:
            self._setup(freq_hz, rate)
            for i, ch in enumerate(self.chans):
                g = gain if (i == 0 or gain2 is None) else gain2
                self.dev.setGain(self.RX, ch, _gain(g))
            n = int(rate * (secs + 0.01))
            bufs = [np.empty(n, np.complex64) for _ in self.chans]
            got, block = 0, 65536
            self.dev.activateStream(self.stream)
            try:
                deadline = time.time() + secs + 5.0
                while got < n and time.time() < deadline:
                    k = min(block, n - got)
                    r = self.dev.readStream(self.stream, [b[got:got + k] for b in bufs], k, timeoutUs=1000000)
                    if r.ret > 0:
                        got += r.ret
                    elif r.ret not in (-1, -4):          # -1 timeout, -4 overflow: keep reading
                        raise RuntimeError("readStream error %d" % r.ret)
                L.CAPTURE_T[0] = time.time() - got / float(rate)
            finally:
                self.dev.deactivateStream(self.stream)
            if got < n * 0.9:
                raise RuntimeError("only %d of %d samples received" % (got, n))
            out = np.empty((got, 2 * len(self.chans)), np.int16)
            for i, b in enumerate(bufs):
                x = b[:got] * 2048.0
                out[:, 2 * i] = np.clip(np.round(x.real), -2047, 2047)
                out[:, 2 * i + 1] = np.clip(np.round(x.imag), -2047, 2047)
            return out
        except Exception as e:                               # noqa: BLE001
            import core.common as C
            C.warn("  LimeSDR capture failed: %s" % e)
            return None

    def close(self):
        if self.dev is not None:
            try:
                if self.stream is not None:
                    self.dev.closeStream(self.stream)
            except Exception:
                pass
            self.stream = None
            self.dev = None


class LimeStream(_StreamBase):
    """Nonstop receive into sdr.iq_stream's ring - the Lime version of iq_stream.BladeStream (same attributes:
    ring, rate, t0, overruns, gap_samples, error, set_freq, set_gain, close). The ring always has 4 columns
    (I1 Q1 I2 Q2); a one-channel Lime leaves the second pair at zero."""

    HAS_TIME = 1 << 2

    def __init__(self, freq_hz, rate, gain, gain2=None, buffer_s=2.0, block_s=0.004, dual=True, radio=None):
        _StreamBase.__init__(self, rate, buffer_s)
        self.radio = radio or LimeRadio(dual)
        self.freq_hz, self.gain = freq_hz, [gain, gain if gain2 is None else gain2]
        self.block = max(1024, int(rate * block_s) // 1024 * 1024)

    def set_gain(self, g1, g2):
        self.gain = [g1, g2]
        r = self.radio
        for i, ch in enumerate(r.chans):
            try:
                r.dev.setGain(r.RX, ch, _gain(self.gain[min(i, 1)]))
            except Exception:                            # noqa: BLE001
                pass

    def set_freq(self, freq_hz):
        self.freq_hz = freq_hz
        r = self.radio
        ant = antenna_for(freq_hz, r.ants)
        for ch in r.chans:
            if ant and ant != r.ant:
                r.dev.setAntenna(r.RX, ch, ant)
            r.dev.setFrequency(r.RX, ch, float(freq_hz))
        r.ant, r.freq = ant, freq_hz

    def _run(self):
        r = self.radio
        r._setup(self.freq_hz, self.rate)
        self.set_gain(*self.gain)
        bufs = [np.empty(self.block, np.complex64) for _ in r.chans]
        out = np.zeros((self.block, 4), np.int16)
        expect = None
        self.gap_check = False
        r.dev.activateStream(r.stream)
        try:
            while not self._stop.is_set():
                res = r.dev.readStream(r.stream, bufs, self.block, timeoutUs=1000000)
                k = res.ret
                if k == -4:                               # overflow: samples were lost
                    self.overruns += 1
                    continue
                if k == -1:                               # timeout
                    continue
                if k < 0:
                    raise RuntimeError("LimeSDR receive failed (%d)" % k)
                if getattr(res, "flags", 0) & LimeStream.HAS_TIME:
                    ts = int(round(res.timeNs * 1e-9 * self.rate))
                    self.gap_check = True
                    if expect is not None and ts > expect + 2:
                        self.overruns += 1
                        self.gap_samples += ts - expect
                        self.ring.write_zeros(ts - expect)
                    expect = ts + k
                for i, b in enumerate(bufs[:2]):
                    x = b[:k] * 2048.0
                    out[:k, 2 * i] = np.clip(np.round(x.real), -2047, 2047)
                    out[:k, 2 * i + 1] = np.clip(np.round(x.imag), -2047, 2047)
                if self.t0 is None:
                    self.t0 = time.time() - k / self.rate
                self.ring.write(out[:k])
        finally:
            try:
                r.dev.deactivateStream(r.stream)
            except Exception:                            # noqa: BLE001
                pass

    def close(self):
        _StreamBase.close(self)
        self.radio.close()


def open_stream(freq_hz, rate, gain, gain2=None, buffer_s=2.0):
    """sdr.iq_stream.open_stream for the Lime (two channels when it has them)."""
    radio = LimeRadio(False)
    if radio.dev.getNumChannels(radio.RX) >= 2:
        radio.close()
        radio = LimeRadio(True)
    return LimeStream(freq_hz, rate, gain, gain2, buffer_s, radio=radio).start()


_ONESHOT = {}


def oneshot_raw(freq_hz, rate, secs, gain, dual, gain2=None):
    """Replacement for bladeRF-cli captures: keeps one LimeRadio open for the life of the program."""
    r = _ONESHOT.get(dual)
    if r is None:
        r = _ONESHOT[dual] = LimeRadio(dual)
    return r.raw(freq_hz, rate, secs, gain, gain2)


def install(L):
    """Called by lte/decode.py on import when SDR=lime: every tool that captures through lte/decode.py (LTE, 5G, Wi-Fi,
    tracking) then uses the Lime. The BladeRF functions themselves are not changed."""
    L.LibRadio = LimeRadio
    L._cli_raw = oneshot_raw
    L.SDR_NAME = "LimeSDR"


def check():
    """python3 sdr/lime.py --check: what is plugged in, is the software there, does it open and receive."""
    import core.common as C
    ls = list_limes()
    C.heading("LimeSDR check")
    for d in ls:
        print("  found %s serial %s on USB %s (%s Mb/s), %d receive channel(s)" % (
            d["product"], d["serial"] or "?", d["usb"], d["speed_mbps"], d["rx"]))
    if not ls:
        print("  no LimeSDR on USB (an XTRX is PCIe and is not listed here)")
    ok, why = soapy_ok()
    print("  SoapySDR + Lime module: %s" % ("OK" if ok else why + " -> sudo apt install soapysdr-tools "
                                                                  "python3-soapysdr soapysdr-module-lms7 limesuite"))
    if not ok:
        return 1
    try:
        r = LimeRadio(False)
        nrx = r.dev.getNumChannels(r.RX)
        x = r.raw(942.6e6, 3.84e6, 0.05, 30)
        r.close()
        if x is None:
            raise RuntimeError("no samples")
        lvl = 20 * np.log10(max(1e-9, np.sqrt(np.mean((x[:, 0] / 2048.0) ** 2 + (x[:, 1] / 2048.0) ** 2))))
        print("  opened it: %d receive channel(s), 50 ms at 942.6 MHz received, level %.1f dBFS" % (nrx, lvl))
        print("  %s" % ("two channels: decoding, --dual and direction finding" if nrx >= 2
                        else "one channel: decoding and scans (no direction finding)"))
        return 0
    except Exception as e:                               # noqa: BLE001
        print("  could not open / receive: %s" % e)
        return 1


def selftest():
    """No Lime needed: the fake SoapySDR in sdr/fake_soapy acts as a LimeSDR USB (2 channels, 40 deg between
    them) and a LimeSDR Mini (1 channel). Checks captures, the nonstop stream with a retune, the Mini's limits,
    and a whole one-blade DF run (df/blade.py) on the Lime, whose bearing must match the geometry."""
    import math
    import subprocess
    import tempfile
    import core.common as C
    C.heading("LimeSDR self-test (fake SoapySDR)")
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    fake = os.path.join(here, "fake_soapy")
    ok = True

    def check_(name, cond, extra=""):
        nonlocal ok
        ok &= bool(cond)
        print("  %s %s %s" % ("PASS" if cond else "FAIL", name, extra))

    old = dict(os.environ)
    sys.path.insert(0, fake)
    sys.modules.pop("SoapySDR", None)
    os.environ.update(FAKE_LIME_RX="2", FAKE_LIME_PHASE_DEG="40", FAKE_LIME_TONE_HZ="50000")
    try:
        r = LimeRadio(True)
        x = r.raw(942.6e6, 3.84e6, 0.02, 30)
        r.close()
        a = (x[:, 0] + 1j * x[:, 1]).astype(np.complex64)
        b = (x[:, 2] + 1j * x[:, 3]).astype(np.complex64)
        ph = math.degrees(np.angle(np.vdot(a, b)))
        check_("2-channel capture (LimeSDR USB)", x.shape[1] == 4 and abs(ph - 40) < 1, "%.1f deg" % ph)
        from sdr.iq_stream import to_iq
        st = LimeStream(942.6e6, 3.84e6, 30, radio=LimeRadio(True)).start()
        time.sleep(0.15)
        st.set_freq(2140e6)
        time.sleep(0.15)
        h = st.ring.head
        x1, x2 = to_iq(st.ring.buf[:min(h, st.ring.n)])
        st.close()
        ph = math.degrees(np.angle(np.vdot(x1, x2)))
        check_("nonstop stream + retune to 2140 MHz (RX_H)", h > 0 and abs(ph - 40) < 1 and st.radio is not None,
               "%d samples, %.1f deg" % (h, ph))
        os.environ["FAKE_LIME_RX"] = "1"
        try:
            LimeRadio(True)
            check_("LimeSDR Mini refuses two-antenna work", False)
        except RuntimeError as e:
            check_("LimeSDR Mini refuses two-antenna work", "one receive channel" in str(e))
        r = LimeRadio(False)
        x = r.raw(806e6, 1.92e6, 0.02, 30)
        r.close()
        check_("LimeSDR Mini single-channel capture", x is not None and x.shape[1] == 2)
    finally:
        sys.path.remove(fake)
        sys.modules.pop("SoapySDR", None)
        os.environ.clear()
        os.environ.update(old)
    # a whole DF run on the (fake) Lime, as the dashboard starts it
    tmp = tempfile.mkdtemp(prefix="limedf")
    out = os.path.join(tmp, "df.csv")
    env = dict(os.environ, SDR="lime", PYTHONPATH=fake, HOME=tmp, FAKE_LIME_RX="2", FAKE_LIME_PHASE_DEG="40",
               PYTHONUNBUFFERED="1")
    p = subprocess.Popen([sys.executable, os.path.join(root, "df", "blade.py"), "--mhz", "942.6", "--spacing",
                          "0.15", "--csv", out], cwd=root, env=env, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    t_end = time.time() + 30
    rows = []
    while time.time() < t_end and len(rows) < 3:
        time.sleep(0.5)
        try:
            with open(out) as fh:
                rows = [ln.split(",") for ln in fh.read().splitlines()[1:]]
        except OSError:
            pass
    p.send_signal(2)
    try:
        p.wait(10)
    except subprocess.TimeoutExpired:
        p.kill()
    want = math.degrees(math.asin(math.radians(40) * (299792458.0 / 942.6e6) / (2 * math.pi * 0.15)))
    got = float(rows[-1][3]) if rows else float("nan")
    check_("DF on the Lime (df/blade.py --mhz 942.6)", rows and abs(got - want) < 0.5,
           "bearing %.1f deg, geometry says %.1f" % (got, want))
    print("LimeSDR self-test %s" % ("passed" if ok else "FAILED"))
    return ok


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(0 if selftest() else 1)
    if "--check" in sys.argv:
        sys.exit(check())
    print(__doc__)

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

Install:  sudo apt install soapysdr-tools python3-soapysdr soapysdr-module-lms7 limesuite
Check:    SoapySDRUtil --find="driver=lime"
"""
import os
import time

import numpy as np

ACTIVE = os.environ.get("SDR", "").strip().lower() in ("lime", "limesdr")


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
            raise RuntimeError("this LimeSDR has only one receive channel - run without --dual")
        if dual:
            raise RuntimeError("--dual uses RX2 on the LimeSDR; with antennas on RX1_L / RX1_H run without --dual")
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

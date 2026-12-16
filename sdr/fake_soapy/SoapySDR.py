"""A stand-in for the SoapySDR Python module, acting like a LimeSDR - for testing the Lime code without one.

    PYTHONPATH=sdr/fake_soapy SDR=lime python3 ...      (sdr/lime.py --selftest does this itself)

FAKE_LIME_RX        receive channels (2 = LimeSDR USB, 1 = LimeSDR Mini), default 2
FAKE_LIME_PHASE_DEG phase of channel 2 against channel 1, default 40
FAKE_LIME_TONE_HZ   offset of the carrier from the tuned frequency, default 0 (a carrier right on it)
FAKE_LIME_LOG       file to append each call to (for checking the antenna / gain / frequency choices)"""
import os
import time
from types import SimpleNamespace

import numpy as np

SOAPY_SDR_TX, SOAPY_SDR_RX = 0, 1
SOAPY_SDR_CF32 = "CF32"
SOAPY_SDR_HAS_TIME = 1 << 2


def _log(*a):
    p = os.environ.get("FAKE_LIME_LOG")
    if p:
        with open(p, "a") as fh:
            fh.write(" ".join(str(x) for x in a) + "\n")


class Device(object):
    def __init__(self, args=""):
        _log("open", args)
        if "driver=lime" not in str(args):
            raise RuntimeError("no match")
        self.nrx = int(os.environ.get("FAKE_LIME_RX", "2"))
        self.ph = np.radians(float(os.environ.get("FAKE_LIME_PHASE_DEG", "40")))
        self.tone = float(os.environ.get("FAKE_LIME_TONE_HZ", "0"))
        self.rate, self.freq, self.gain, self.ant = 1e6, 1e9, {}, {}
        self.n = 0
        self.active = False
        self.t_start = None
        self.rng = np.random.default_rng(3)

    def getNumChannels(self, d):
        return self.nrx if d == SOAPY_SDR_RX else 1

    def listAntennas(self, d, ch):
        return ["NONE", "LNAH", "LNAL", "LNAW"]

    def setGainMode(self, d, ch, auto):
        pass

    def setSampleRate(self, d, ch, r):
        self.rate = float(r)

    def setBandwidth(self, d, ch, bw):
        pass

    def setAntenna(self, d, ch, a):
        self.ant[ch] = a
        _log("antenna", ch, a)

    def setFrequency(self, d, ch, f):
        self.freq = float(f)
        _log("freq", ch, f)

    def setGain(self, d, ch, g):
        self.gain[ch] = g
        _log("gain", ch, g)

    def setupStream(self, d, fmt, chans):
        if max(chans) >= self.nrx:
            raise RuntimeError("channel %d does not exist" % max(chans))
        self.chans = list(chans)
        return "stream"

    def activateStream(self, s):
        self.active = True
        self.t_start = time.time()

    def deactivateStream(self, s):
        self.active = False

    def closeStream(self, s):
        pass

    def readStream(self, s, bufs, n, timeoutUs=100000):
        if not self.active:
            return SimpleNamespace(ret=-1, flags=0, timeNs=0)
        ahead = self.t_start + (self.n + n) / self.rate - time.time()      # real time, like a radio
        if ahead > 0:
            time.sleep(min(ahead, 0.05))
        k = np.arange(self.n, self.n + n)
        base = 0.25 * np.exp(2j * np.pi * self.tone * k / self.rate)
        for i, b in enumerate(bufs):
            noise = (self.rng.normal(0, 0.003, n) + 1j * self.rng.normal(0, 0.003, n))
            b[:n] = (base * np.exp(1j * self.ph * i) + noise).astype(np.complex64)
        t = self.n / self.rate
        self.n += n
        return SimpleNamespace(ret=n, flags=SOAPY_SDR_HAS_TIME, timeNs=int(t * 1e9))

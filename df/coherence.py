#!/usr/bin/env python3
"""One-blade phase-coherence test: RX1 against RX2 of ONE bladeRF, both fed the same signal from its own TX1.

It runs the plan's "Phase Coherence" checks now, with the one blade you have, before blades B and C exist:
  frequency lock   a tone sent at +250 kHz lands at +250 kHz on RX1 and RX2 (no PLL jump, both channels locked)
  drift            RX2-vs-RX1 phase drift < 0.05 Hz
  phase offset     the RX2-vs-RX1 offset, and that it repeats from capture to capture (< 2 deg)
  jitter           < 2 deg RMS within a capture
  dropped samples  none (USB keeping up)
--watch MIN repeats it for MIN minutes and logs the offset next to the blade and CPU temperature
(~/field/coherence_watch.csv): how far the phase moves as things warm up = how often to recalibrate.

Bench set-up (nothing goes to an antenna):
  TX1 -> splitter input;  splitter output 1 -> RX1;  splitter output 2 -> RX2;  50-ohm caps on the unused outputs.
  TX1 runs at its lowest level. Stop the decode / DF first: only one program can use the blade.

    python3 df/coherence.py --sim                      # try it without hardware
    sudo python3 df/coherence.py --mhz 1842.5          # 5 captures, PASS / FAIL
    sudo python3 df/coherence.py --mhz 1842.5 --watch 30   # 30 min of thermal drift
"""
import argparse
import csv
import json
import math
import os
import sys
import time

if __name__ == "__main__":       # run as a file (python3 df/coherence.py): import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import numpy as np

import core.common as C
from df.array.cal import LIMITS, cal_burst, measure

TONE_HZ = 250e3
TONE_LIMIT_HZ = 50.0             # a PLL jump or an unlocked channel is kHz off; a locked one is a few Hz at most


# ------------------------------------------------------------------------------------------------------ radios
class OneBlade(object):
    """One blade: RX1 + RX2 streaming nonstop, TX1 switched on for each capture (same device handle)."""

    def __init__(self, serial, freq, rate, gain, tx_above_min=0, fake_lib=None):
        self.serial, self.freq, self.rate, self.gain, self.above = serial, float(freq), float(rate), gain, tx_above_min
        self.fake_lib = fake_lib
        self.blade = self.rx = self.tx = None

    def start(self):
        from df.radio.bladerf import Blade, Lib
        from df.radio.stream import RxThread
        self.blade = Blade(Lib(self.fake_lib), self.serial, "A")
        self.blade.tune([0, 2], self.freq, self.rate, self.gain)
        self.rx = RxThread(self.blade, self.rate, 3.0).start()
        t_end = time.time() + 5
        while time.time() < t_end and not (self.rx.started or self.rx.error):
            time.sleep(0.02)
        if not self.rx.started:
            raise RuntimeError("the blade is not streaming (%s)" % (self.rx.error or "no samples"))
        return self

    def capture(self, sig, secs=0.25):
        from df.radio.stream import TxThread
        n = int(self.rate * secs)
        self.tx = TxThread(self.blade, self.freq, self.rate, sig, self.above).start()
        try:
            time.sleep(0.3)
            a0 = self.rx.ring.head
            t_end = time.time() + secs + 3
            while self.rx.ring.head < a0 + n and time.time() < t_end:
                time.sleep(0.01)
            a = self.rx.ring.head - n - int(self.rate * 0.01)
            raw = self.rx.ring.read(a, a + n)
        finally:
            self.tx.stop()
            self.tx = None
        if raw is None:
            raise RuntimeError("the capture was overwritten before it was read")
        x = raw.astype(np.float64) / 2048.0
        X = np.vstack([x[:, 0] + 1j * x[:, 1], x[:, 2] + 1j * x[:, 3]])
        clip = [float(np.mean(np.abs(raw[:, c:c + 2]) >= 2040)) for c in (0, 2)]
        return X, clip

    def errors(self):
        return [e for e in (self.rx.error if self.rx else None, self.tx.error if self.tx else None) if e]

    def gaps(self):
        return self.rx.gaps if self.rx else 0

    def temp(self):
        """The blade's RF chip temperature (°C), or None."""
        try:
            lib, ct = self.blade.L.lib, self.blade.L.ct
            v = ct.c_float()
            fn = lib.bladerf_get_rfic_temperature
            fn.argtypes = [ct.c_void_p, ct.POINTER(ct.c_float)]
            return round(v.value, 1) if fn(self.blade.dev, ct.byref(v)) == 0 else None
        except Exception:                                # noqa: BLE001 - older library: no reading
            return None

    def close(self):
        if self.rx:
            self.rx.stop()
        if self.blade:
            self.blade.close()


class SimBlade(object):
    """No hardware: RX2 = RX1 with a fixed delay and phase offset, its own noise, and a slow thermal phase creep."""

    def __init__(self, freq, rate, *_a, **_k):
        self.freq, self.rate, self.t0 = float(freq), float(rate), time.time()
        self.rng = np.random.default_rng(7)

    def start(self):
        return self

    def capture(self, sig, secs=0.25):
        from df.array.cal import fractional_delay
        n = int(self.rate * secs)
        s = np.resize(sig, n) * 0.05
        warm = min(1.0, (time.time() - self.t0) / 600.0)
        ph = math.radians(37.0 + 1.5 * warm)                     # creeps 1.5 deg as it "warms up"
        x2 = fractional_delay(s, 0.23) * 0.9 * np.exp(1j * ph)
        nz = lambda: (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)) * 0.0007   # noqa: E731
        return np.vstack([s + nz(), x2 + nz()]), [0.0, 0.0]

    def errors(self):
        return []

    def gaps(self):
        return 0

    def temp(self):
        return round(45.0 + 10.0 * min(1.0, (time.time() - self.t0) / 600.0), 1)

    def close(self):
        pass


# --------------------------------------------------------------------------------------------------- the checks
def tone(rate, n):
    t = np.arange(n) / rate
    return np.exp(2j * np.pi * TONE_HZ * t)


def tone_freq(x, rate):
    """Strongest tone in x away from DC (the TX's own carrier leak sits at DC) -> (Hz, dB above the median)."""
    n = len(x)
    w = np.hanning(n)
    S = np.abs(np.fft.fft(x * w)) ** 2
    f = np.fft.fftfreq(n, 1.0 / rate)
    S_masked = np.where(np.abs(f) > 20e3, S, 0)
    k = int(np.argmax(S_masked))
    a, b, c = (np.log(S[(k + d) % n] + 1e-30) for d in (-1, 0, 1))
    off = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) else 0.0      # parabolic peak: sub-bin accuracy
    return float(f[k] + off * rate / n), float(10 * math.log10(S[k] / (np.median(S) + 1e-30)))


def one_round(radio, rate):
    """One burst capture (phase / drift / jitter) and one tone capture (frequency lock)."""
    X, clip = radio.capture(cal_burst(int(rate * 0.5)))
    m = measure(X, rate)[1]
    Xt, _ = radio.capture(tone(rate, int(rate * 0.5)))
    tones = [tone_freq(Xt[k], rate) for k in range(2)]
    return {"utc": C.utc_iso() if hasattr(C, "utc_iso") else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "phase_deg": math.degrees(m["phase"]), "delay_ns": m["delay_ns"], "drift_hz": m["drift_hz"],
            "jitter_deg": m["jitter_deg"], "coh": m["coh"], "snr_db": m["snr_db"],
            "level_db": 20 * math.log10(m["gain"] + 1e-12), "clip": max(clip),
            "tone_hz": [t[0] for t in tones], "tone_db": [t[1] for t in tones], "blade_c": radio.temp()}


def judge(rounds, gaps):
    last = rounds[-1]
    rows = []
    for k, name in enumerate(("RX1", "RX2")):
        err = last["tone_hz"][k] - TONE_HZ
        rows.append(("frequency lock", name, "%+.1f Hz (%.0f dB)" % (err, last["tone_db"][k]),
                     abs(err) < TONE_LIMIT_HZ and last["tone_db"][k] > 20,
                     "the +250 kHz tone must land at +250 kHz: far off = PLL not locked / jumped"))
    rows.append(("drift", "RX2", "%+.3f Hz" % last["drift_hz"], abs(last["drift_hz"]) < LIMITS["drift_hz"],
                 "RX1 and RX2 share one clock: the phase must not creep"))
    rows.append(("phase offset", "RX2", "%+.2f deg" % last["phase_deg"], True, "measured; taken out by calibration"))
    rows.append(("jitter", "RX2", "%.2f deg" % last["jitter_deg"], last["jitter_deg"] < LIMITS["jitter_deg"],
                 "phase wobble within one capture: high = weak signal, noisy clock or dropped samples"))
    rows.append(("coherence", "RX2", "%.3f" % last["coh"], last["coh"] > LIMITS["coh"],
                 "same signal on both: low = loose cable or wrong splitter port"))
    rows.append(("signal/noise", "RX2", "%.0f dB" % last["snr_db"], last["snr_db"] > LIMITS["snr_db"],
                 "too low: --tx-above-min 10"))
    rows.append(("level difference", "RX2", "%+.1f dB" % last["level_db"], abs(last["level_db"]) < LIMITS["gain_db"],
                 "a big gap = bad cable / connector"))
    rows.append(("clipping", "both", "%.2f%%" % (100 * last["clip"]), last["clip"] < LIMITS["clip"],
                 "too strong: lower --gain"))
    if len(rounds) >= 2:
        ph = np.degrees(np.unwrap(np.radians([r["phase_deg"] for r in rounds])))
        sp = float(np.max(ph) - np.min(ph))
        rows.append(("phase repeats", "RX2", "%.2f deg spread" % sp, sp < LIMITS["repeat_deg"],
                     "the offset must hold still between captures"))
        dl = [r["delay_ns"] for r in rounds]
        rows.append(("delay repeats", "RX2", "%.2f ns spread" % (max(dl) - min(dl)),
                     max(dl) - min(dl) < LIMITS["repeat_delay_ns"], "a jump = samples dropped"))
    rows.append(("dropped samples", "both", "%d gaps" % gaps, gaps == 0,
                 "USB not keeping up: blue USB 3 port, no hub, short cable"))
    return rows


def print_rows(rows):
    ok = True
    for check, ch, val, good, why in rows:
        ok = ok and bool(good)
        print("  %s  %-18s %-4s %-22s %s" % (C.c("PASS", "green") if good else C.c("FAIL", "red"), check, ch, val,
                                            "" if good else C.c(why, "yellow")))
    return ok


def watch_summary(rounds):
    t = np.array([time.mktime(time.strptime(r["utc"][:19], "%Y-%m-%dT%H:%M:%S")) for r in rounds], float)
    ph = np.degrees(np.unwrap(np.radians([r["phase_deg"] for r in rounds])))
    mins = (t[-1] - t[0]) / 60.0
    moved = float(ph[-1] - ph[0])
    print()
    C.heading("Thermal phase drift")
    print("  over %.1f min the RX2-vs-RX1 phase moved %+.2f deg (spread %.2f deg)" % (mins, moved, ph.max() - ph.min()))
    temps = [r["blade_c"] for r in rounds if r["blade_c"] is not None]
    if len(temps) >= 3 and max(temps) - min(temps) >= 1.0:
        bt = np.array([r["blade_c"] if r["blade_c"] is not None else np.nan for r in rounds])
        ok = ~np.isnan(bt)
        slope = float(np.polyfit(bt[ok], ph[ok], 1)[0])
        print("  blade %.1f -> %.1f °C: about %+.2f deg per °C" % (temps[0], temps[-1], slope))
    if mins > 0 and abs(moved) > 0.05:
        every = 2.0 / (abs(moved) / mins)
        print("  -> recalibrate at least every %.0f min to stay within 2 deg (while it warms up)" % every)
    else:
        print("  -> steady: no thermal recalibration needed over this time")
    return {"minutes": mins, "moved_deg": moved}


def selftest():
    """The real streaming code (one blade receiving while it transmits) against a pretend libbladeRF."""
    import math as _m
    from df.radio.sim import FakeLibBladeRF
    C.heading("One-blade coherence self-test")
    fake = FakeLibBladeRF(["AAA", "BBB"], phases=(0.0, 0.0, 0.0, 0.0))
    fake.phases = (0.0, -1.2, 0.0, 0.0)                  # RX2 sits 1.2 rad (-68.75 deg) from RX1
    rate = 1e6
    radio = OneBlade("BBB", 1842.5e6, rate, 30, fake_lib=fake).start()
    try:
        rounds = [one_round(radio, rate) for _ in range(2)]
    finally:
        radio.close()
    want = _m.degrees(-1.2)
    r = rounds[-1]
    checks = [("phase offset found", abs(r["phase_deg"] - want) < 0.5, "%+.2f deg (true %+.2f)" % (r["phase_deg"], want)),
              ("no drift", abs(r["drift_hz"]) < LIMITS["drift_hz"], "%+.3f Hz" % r["drift_hz"]),
              ("tone at +250 kHz on both", all(abs(t - TONE_HZ) < TONE_LIMIT_HZ for t in r["tone_hz"]),
               " / ".join("%+.1f Hz" % (t - TONE_HZ) for t in r["tone_hz"])),
              ("all checks pass", print_rows(judge(rounds, radio.gaps())), "")]
    ok = True
    for name, good, val in checks:
        ok = ok and good
        print("  %s %s  %s" % (C.c("PASS", "green") if good else C.c("FAIL", "red"), name, val))
    print("one-blade coherence self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


# ------------------------------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], epilog=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serial", help="blade serial (default: the decode blade from Settings, else the first)")
    ap.add_argument("--mhz", type=float, default=1842.5, help="frequency to test at (default 1842.5)")
    ap.add_argument("--rate", type=float, default=7.68, help="sample rate Msps (default 7.68)")
    ap.add_argument("--gain", type=int, default=30, help="RX gain dB (default 30)")
    ap.add_argument("--tx-above-min", type=int, default=0, help="raise TX1 this many dB above its lowest level")
    ap.add_argument("--repeat", type=int, default=5, help="captures for the PASS / FAIL test (default 5)")
    ap.add_argument("--every", type=float, default=2.0, help="seconds between captures (default 2)")
    ap.add_argument("--watch", type=float, default=0, help="minutes to log thermal phase drift (0 = off)")
    ap.add_argument("--watch-every", type=float, default=30.0, help="seconds between --watch captures (default 30)")
    ap.add_argument("--sim", action="store_true", help="no hardware: a simulated blade")
    ap.add_argument("--selftest", action="store_true", help="test the real streaming code against a pretend library")
    args = ap.parse_args()
    if args.selftest:
        return selftest()

    C.heading("One-blade phase coherence (RX1 vs RX2) at %.3f MHz" % args.mhz)
    freq, rate = args.mhz * 1e6, args.rate * 1e6
    if not args.sim:
        C.info("set-up: TX1 -> splitter in, splitter out 1 -> RX1, out 2 -> RX2, 50-ohm caps on the rest. "
               "No antennas. TX1 at its lowest level.")
    serial = args.serial or os.environ.get("FBS_BLADE")      # the dashboard passes the blade picked for the job
    if not serial and not args.sim:
        try:
            from dashboard.api.hardware import blade_for
            serial = blade_for("decode")
        except Exception:                                # noqa: BLE001
            serial = None
    radio = SimBlade(freq, rate) if args.sim else OneBlade(serial, freq, rate, args.gain, args.tx_above_min)
    rounds, csv_path = [], os.path.join(C.field_dir(), "coherence_watch.csv")
    try:
        try:
            radio.start()
        except RuntimeError as e:
            sys.exit("could not start the blade: %s\n  -> stop the decode / DF on the dashboard first" % e)
        total = max(1, args.repeat)
        t_watch_end = time.time() + args.watch * 60 if args.watch else 0
        i = 0
        while True:
            if i:
                time.sleep(0 if args.sim else (args.watch_every if i >= total and args.watch else args.every))
            r = one_round(radio, rate)
            rounds.append(r)
            i += 1
            print("  %2d  phase %+7.2f deg  delay %+6.2f ns  drift %+.3f Hz  jitter %.2f deg  tone %+.1f/%+.1f Hz%s"
                  % (i, r["phase_deg"], r["delay_ns"], r["drift_hz"], r["jitter_deg"], r["tone_hz"][0] - TONE_HZ,
                     r["tone_hz"][1] - TONE_HZ, "  blade %.1f °C" % r["blade_c"] if r["blade_c"] is not None else ""),
                  flush=True)
            if args.watch:
                new = not os.path.exists(csv_path)
                os.makedirs(os.path.dirname(csv_path), exist_ok=True)
                with open(csv_path, "a", newline="") as fh:
                    w = csv.writer(fh)
                    if new:
                        w.writerow(["utc", "mhz", "phase_deg", "delay_ns", "drift_hz", "jitter_deg", "blade_c", "cpu_c"])
                    try:
                        from dashboard.sysmon import cpu_temp
                        cpu = cpu_temp()
                    except Exception:                    # noqa: BLE001
                        cpu = None
                    w.writerow([r["utc"], args.mhz, "%.3f" % r["phase_deg"], "%.3f" % r["delay_ns"],
                                "%.4f" % r["drift_hz"], "%.3f" % r["jitter_deg"], r["blade_c"], cpu])
            errs = radio.errors()
            if errs:
                raise RuntimeError("; ".join(errs))
            if i >= total and (not args.watch or time.time() >= t_watch_end or (args.sim and i >= total + 5)):
                break
    except KeyboardInterrupt:
        print()
    except RuntimeError as e:
        C.warn("stopped: %s" % e)
    finally:
        gaps = radio.gaps()
        radio.close()
    if not rounds:
        return 1
    print()
    C.heading("Result")
    rows = judge(rounds[:max(1, args.repeat)] if args.watch else rounds, gaps)
    ok = print_rows(rows)
    summary = watch_summary(rounds) if args.watch and len(rounds) >= 2 else None
    print()
    print(C.c("RX1 and RX2 are phase-coherent" if ok else "NOT coherent - fix the FAIL lines above",
              "green" if ok else "red"))
    rep = {"utc": rounds[-1]["utc"], "ok": ok, "mhz": args.mhz, "sim": args.sim, "serial": serial,
           "checks": [{"check": r[0], "chan": r[1], "value": r[2], "ok": bool(r[3]), "why": r[4]} for r in rows],
           "rounds": rounds, "watch": summary}
    try:
        path = os.path.join(C.field_dir(), "coherence_last.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump(rep, fh, indent=1, default=float)
        C.info("report: %s%s" % (path, ("  log: %s" % csv_path) if args.watch else ""))
    except OSError:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

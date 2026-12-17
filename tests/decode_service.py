"""Decode service, 4G: decodes like the LTE scan (lte/decode.py). No radio or srsRAN needed.

    python3 tests/decode_service.py

Runs the real decode service and lte/track.py against a pretend radio (signal level follows the gain and clips at
full scale) and a pretend srsRAN that only identifies a 20 MHz cell when the recording is
  * wide enough (30.72 Msps - at 15.36 Msps only the MIB decodes),
  * well levelled (peak between a quarter of full scale and clipping),
  * from both antennas.
Checks: the service switches the channel to its cell's width, levels the gain before decoding, uses both
antennas, keeps retrying a cell that fails a few times, re-checks promptly after a missed re-check, falls back to
RX1 on a one-channel radio, orders channels by rate and caps the stream buffer. Exit code 0 = all passed."""
import os
import sys
import tempfile

if __name__ == "__main__":
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import numpy as np                                       # noqa: E402

RESULTS = []


def check(name, ok, note=""):
    RESULTS.append(bool(ok))
    print("  %s %s%s" % ("PASS" if ok else "FAIL", name, "  (%s)" % note if note else ""))


class FakeRadio(object):
    """Two receive channels; level = gain (peak 0.5 of full scale at 34 dB), clipped at full scale."""

    def __init__(self, channels=2):
        self.channels, self.calls = channels, []
        self.rng = np.random.default_rng(3)

    def raw(self, freq_hz, rate, secs, gain, gain2=None):
        if self.channels == 1 and gain2 is not None:             # asked for two antennas
            raise RuntimeError("this LimeSDR has only one receive channel (LimeSDR Mini) - two-antenna work needs 2")
        gain2 = gain if gain2 is None else gain2
        n = int(rate * (secs + 0.01))          # the radio code drops the first 10 ms
        self.calls.append((rate, secs, gain))
        out = np.zeros((n, 4), np.int16)
        for col, g in ((0, gain), (2, gain2)):
            amp = 0.5 * 10 ** ((g - 34.0) / 20.0) * 2048
            x = amp * (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)) / 2.0
            out[:, col] = np.clip(np.real(x), -2048, 2047)
            out[:, col + 1] = np.clip(np.imag(x), -2048, 2047)
        return out

    def close(self):
        pass


class FakeSrsran(object):
    """Identifies PCI 430 only from a good recording; `flaky` = this many good recordings fail first."""

    def __init__(self, flaky=0):
        self.flaky, self.tries, self.good_tries = flaky, [], 0

    def __call__(self, samples, rate, hit, args, freq_mhz, aligned=None):
        import lte.decode as L
        pci = int(hit["pci"])
        peak = L.LAST_PEAK[0]
        wide = rate >= 30.72e6 - 1
        level = 0.25 <= peak < 0.99
        self.tries.append({"pci": pci, "rate": rate, "peak": peak, "dual": bool(args.dual)})
        good = pci == 430 and wide and level and args.dual
        if good:
            self.good_tries += 1
            good = self.good_tries > self.flaky
        ident = {"cell_id": 7159808, "enb": 27968, "sector": 0, "tac": 20631, "operator": "EE", "mcc": "234",
                 "mnc": "30", "plmn": "234-30", "width": 100} if good else None
        why = "decoded" if good else ("MIB only - SIB1 failed" if pci == 430 else "no MIB")
        return {"mib": 100 if pci == 430 else None, "ports": 2, "ident": ident, "status": why}


def make_service(tmp, radio, srsran, start_gain=60):
    import dashboard.decode_service as D
    import lte.decode as L
    import lte.track as T
    watch = os.path.join(tmp, "watch.json")
    D.add_entries(watch, ["LTE:1617"])
    args = D.build_parser().parse_args(["--watch", watch, "--status", os.path.join(tmp, "status.json"),
                                        "--log", os.path.join(tmp, "log.csv"), "--no-pcap",
                                        "--gain", str(start_gain), "--full-every", "10"])
    svc = D.Service(args)
    svc.lte_args.secs, svc.lte_args.watch_secs = 0.004, 0.002        # short recordings: the test stays quick
    svc.lte_args.no_siblings = True
    L.RADIO[0] = radio
    L.RADIO[0].raw = D._counted(radio.raw)
    L.SHOW_LEVELS[0] = False
    hit = [{"pci": 430, "pss_ratio": 20.0, "offset_hz": 0.0}]
    T.search = lambda args, rate, x1, x2, known: list(hit)
    T.quick_check = lambda args, rate, x1, x2, known: list(hit)
    T.signal_for = lambda args, rate, x1, x2, pci, offset: x1
    L.decode_cell = srsran
    svc.load_watch(force=True)
    for u in svc.units.values():
        u.seed_gain(start_gain, "test")
    return svc


def unit_of(svc):
    return list(svc.units.values())[0]


def identity(svc):
    for r in svc.rows.values():
        if r.ident:
            return r.ident
    return None


def run_until_decoded(svc, srsran, visits=12):
    u = unit_of(svc)
    for k in range(visits):
        svc.run_visit(u)
        if identity(svc):
            return k + 1
    return None


def main():
    print("Decode service, 4G - decodes like the LTE scan")
    old_home = os.environ.get("HOME")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["HOME"] = tmp
        import core.common as C
        C.set_colour(False)

        # 1. a 20 MHz cell, gain far too high at the start (clipping): width, gain and antennas must all be right
        radio, srs = FakeRadio(), FakeSrsran()
        svc = make_service(tmp, radio, srs, start_gain=60)
        n = run_until_decoded(svc, srs)
        u = unit_of(svc)
        good = [t for t in srs.tries if t["pci"] == 430]
        check("20 MHz cell identified", n is not None, "after %s visit(s)" % n)
        check("recording widened to 30.72 Msps for the 20 MHz cell", u.st["rate"] == 30.72e6,
              "rates tried: %s" % sorted({round(t["rate"] / 1e6, 2) for t in good}))
        check("gain levelled before decoding (no clipped recording decoded at 30.72 Msps)",
              all(t["peak"] < 0.99 for t in good if t["rate"] >= 30.72e6), "peaks: %s" % [round(t["peak"], 2) for t in good])
        check("both antennas used", svc.dual and all(t["dual"] for t in good))

        # 2. a cell that fails its first 5 good recordings: the service keeps trying every visit
        radio, srs = FakeRadio(), FakeSrsran(flaky=5)
        svc = make_service(tmp, radio, srs, start_gain=34)
        unit_of(svc).st["rate"] = 30.72e6
        n = run_until_decoded(svc, srs, visits=12)
        check("weak cell keeps being retried until it decodes", n is not None and n <= 8,
              "identified on visit %s (before: 3 tries, then every 10th visit)" % n)

        # 3. a re-check that misses: the next visit is a full decode again, not 10 s later
        u = unit_of(svc)
        u.last_full = 0.0                                           # the 10 s re-check is due
        srs.flaky, srs.good_tries = 10 ** 6, 0                       # every decode fails from now on
        svc.run_visit(u)
        missed = getattr(u, "recheck_retry", 0)
        nxt = u.full_due([r for r in svc.rows.values()])
        check("missed re-check is retried on the next visit", missed > 0 and nxt, "retries left %s" % missed)
        check("identity kept after a missed re-check", identity(svc) is not None)
        log = open(os.path.join(tmp, "log.csv")).read()
        check("the log says why a decode failed", "not decoded: PCI 430 MIB only - SIB1 failed" in log)

        # 4. one-channel radio (LimeSDR Mini): carries on with RX1
        radio1, srs1 = FakeRadio(channels=1), FakeSrsran()
        svc1 = make_service(tmp, radio1, srs1, start_gain=34)
        import lte.decode as L
        def reopen():                                               # the service reopens its radio: same pretend one
            L.RADIO[0] = radio1
        svc1.open_radio = reopen
        svc1.run_visit(unit_of(svc1))                               # two antennas asked -> refused -> RX1 only
        svc1.run_visit(unit_of(svc1))
        check("one-channel radio: falls back to RX1 and keeps going", not svc1.dual and srs1.tries,
              "%d decode tries after the fallback" % len(srs1.tries))

        # 5. channels ordered by recording rate; the stream buffer capped at high rates
        import dashboard.decode_service as D
        from sdr.iq_stream import StreamRadio
        u_a, u_b = D.Unit(svc, "LTE", 1617), D.Unit(svc, "LTE", 1815)
        u_a.rate, u_b.rate = 30.72e6, 15.36e6
        svc.units = {"a": u_a, "b": u_b}
        check("4G channels of the same width visited together", [u.chan for u in svc.order()] == [1815, 1617])
        sr = StreamRadio(True, buffer_s=2.6)
        b30, b15 = (sr.buffer_for(30.72e6), sr.buffer_for(15.36e6)) if hasattr(sr, "buffer_for") else (2.6, 2.6)
        check("stream buffer: 2.6 s at 15.36 Msps, capped at 30.72 Msps", b15 == 2.6 and 1.3 <= b30 < 2.1,
              "%.2f s = %.0f MB at 30.72 Msps on two antennas" % (b30, b30 * 30.72e6 * 8 / 1e6))
    if old_home is not None:
        os.environ["HOME"] = old_home
    ok = all(RESULTS)
    print("decode service checks %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

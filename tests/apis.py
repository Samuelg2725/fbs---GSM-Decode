"""Checks that every library's front door (<library>/api.py) works, using made-up signals (no radio needed).

    python3 tests/apis.py

Each check calls only the api.py functions, the way another project would. Exit code 0 = all passed."""
import os
import sys
import tempfile

if __name__ == "__main__":
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import numpy as np                                       # noqa: E402

RESULTS = []


def check(name, fn):
    try:
        ok, note = fn()
    except Exception as e:                               # a crash is a failure, not the end of the run
        ok, note = False, "%s: %s" % (type(e).__name__, e)
    RESULTS.append(ok)
    print("  %s %-8s %s" % ("PASS" if ok else "FAIL", name, note))


def t_core():
    import core.api as CORE
    r = CORE.resolve("EARFCN 6300")
    ok = (r.primary.band == 20 and CORE.lte_downlink_mhz(6300) == 806.0 and CORE.umts_band(10612) == "I"
          and CORE.nr_band(3500.0) == "n78")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "df_target.json")
        CORE.write_df_targets(path, [{"pci": 21, "earfcn": 6300, "cell_id": 1234}])
        t, _all = CORE.read_df_target(path)
        ok &= bool(t) and t.get("pci") == 21
    return ok, "EARFCN 6300 -> Band 20, 806.0 MHz; DF target file round trip"


def t_lte():
    import lte.api as LTE
    x = LTE.test_cell(pci=137, cell_id=0x1234)
    hits = LTE.find_pci(x)
    ok = bool(hits) and hits[0]["pci"] == 137 and LTE.earfcn_to_mhz(6300) == 806.0
    return ok, "synthetic cell found as PCI %s" % (hits[0]["pci"] if hits else None)


def t_wifi():
    import wifi.api as WIFI
    psdu = WIFI.test_beacon("02:11:22:33:44:55", "TestNet", 36)
    x = np.concatenate([np.zeros(2000), WIFI.ofdm_tx(psdu), np.zeros(2000)])
    rng = np.random.default_rng(1)
    x = (x + 0.01 * (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x)))).astype(np.complex64)
    got = WIFI.decode_ofdm(x)                            # the decoder needs some noise to measure against
    b = WIFI.parse_beacon(got[0]["psdu"]) if got else None
    ok = bool(b) and b.get("ssid") == "TestNet" and WIFI.channel_mhz("5", 36) == 5180
    return ok, "OFDM beacon decoded as %r" % (b and b.get("ssid"))


def t_gps():
    import gps.api as GPS
    from gps.locate import fake_drive
    mast = (51.5079, -0.0877)
    res = GPS.locate(fake_drive(mast, (51.4990, -0.1050)))
    err = GPS.distance(res["lat"], res["lon"], *mast) if res.get("lat") is not None else 1e9
    true, mirror = GPS.true_bearings(30.0, 90.0, 0.0, True)
    ok = err < 150 and round(true) == 120 and round(mirror) == 240
    return ok, "transmitter found %.0f m from the real one" % err


def t_df():
    import df.api as DF
    f, d, true = 806e6, 0.08, 25.0
    n = np.arange(20000)
    s = np.exp(2j * np.pi * 0.01 * n)
    lag = 2 * np.pi * f * d * np.sin(np.radians(true)) / 299792458.0
    out = DF.pair_bearing(s, s * np.exp(-1j * lag), d, f)
    brg = out[0] if isinstance(out, tuple) else out
    ok = brg is not None and min(abs(brg - true), abs(brg + true)) < 3   # the sign depends on which antenna is "1"
    return ok, "two antennas: %.1f deg (true %.0f)" % (brg, true)


def t_parsers():
    import gsm.api as GSM
    import modems.api as M
    cells = M.calyx_parse(['^NETSCAN: "Test","Test","23410"',
                           '"4G", Freq: 6300, RSRP: -95, RSRQ: -10, PCI: 21, TAC: 1234, CellID: 4660'])
    ok = (len(cells) == 1 and cells[0]["pci"] == 21 and cells[0]["plmn"] == "23410"
          and callable(GSM.neighbours) and callable(M.quectel_parse))
    return ok, "modem answer parsed into %d cell(s)" % len(cells)


def t_sdr():
    import sdr.api as SDR
    raw = np.array([[2048, 0, -2048, 0], [0, 2048, 0, -2048]], np.int16)
    x = SDR.to_iq(raw, 0)
    return (x.dtype == np.complex64 and SDR.radio_name() in ("BladeRF", "LimeSDR")), \
        "to_iq gives complex64; radio is %s" % SDR.radio_name()


def main():
    print("Library front doors (api.py)")
    for name, fn in [("core", t_core), ("sdr", t_sdr), ("lte", t_lte), ("wifi", t_wifi), ("gps", t_gps),
                     ("df", t_df), ("parsers", t_parsers)]:
        check(name, fn)
    for m in ("nr", "umts"):                             # these need longer synthetic runs: their own suites cover them
        check(m, lambda m=m: (__import__(m + ".api").api is not None, "imports"))
    ok = all(RESULTS)
    print("api checks %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

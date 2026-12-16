"""python3 -m df.tests            every DF self-test (two-antenna and 4-antenna array), ~3 min
python3 -m df.tests array      only the array; other names: basic lte nr gsm umts wifi coherence gps lime"""
import sys

from df.coherence import selftest as coherence_selftest
from df.tests import array, basic, gsm, lte, nr, umts, wifi
from gps.locate import selftest as locate_selftest
from gps.reader import selftest as gps_selftest
from sdr.lime import selftest as lime_selftest

SUITES = {
    "basic": [basic.selftest],
    "wifi": [wifi.gated_selftest, wifi.stream_selftest],
    "lte": [lte.cell_gated_selftest, lte.crs_bearing_selftest],
    "nr": [nr.nr_gated_selftest, nr.nr_stream_selftest],
    "gsm": [gsm.gsm_gated_selftest, gsm.gsm_stream_selftest],
    "umts": [umts.umts_gated_selftest],
    "array": [array.selftest],
    "coherence": [coherence_selftest],
    "lime": [lambda: 0 if lime_selftest() else 1],                                          # LimeSDR (fake)
    "gps": [lambda: 0 if gps_selftest() else 1, lambda: 0 if locate_selftest() else 1],   # reader + locate
}


def main(names):
    rc = 0
    for name in names or list(SUITES):
        for t in SUITES[name]:
            r = t()
            rc = rc or r
    print("ALL DF SELF-TESTS %s" % ("PASSED" if rc == 0 else "FAILED"))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Every self-test in the project, no radio or modem needed.

    python3 -m tests                 everything (about 5 minutes)
    python3 -m tests quick           everything except the slow 3G decoder and the DF suites
    python3 -m tests df gps lime     only these (names below)

Each test runs as its own program, exactly as it is run by hand, and counts as passed when it exits with 0."""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# name -> (command, slow)
SUITES = {
    "layers": (["tools/check_layers.py"], False),        # libraries only depend downwards (docs/LIBRARIES.md)
    "apis": (["tests/apis.py"], False),                  # every library's api.py front door
    "decode_service": (["tests/decode_service.py"], False),   # 4G in the decode service decodes like the LTE scan
    "modem_plan": (["tests/modem_plan.py"], False),
    "rsrp": (["lte/rsrp.py"], False),                    # one cell's RSRP from a recording (SDR vs modem power)      # modems follow the targets, target pop-ups, power baseline
    "df": (["-m", "df.tests"], True),                    # direction finding: two antennas, array, coherence
    "gps": (["gps/reader.py", "--selftest"], False),
    "locate": (["gps/locate.py", "--selftest"], False),
    "lime": (["sdr/lime.py", "--selftest"], False),
    "df_target": (["core/df_target.py"], False),
    "lte_hackrf": (["lte/hackrf_decode.py", "--self-test"], False),
    "nr": (["nr/decode.py", "--selftest"], False),
    "umts": (["umts/decode.py", "--selftest"], True),
    "wifi": (["wifi/decode.py", "--selftest"], False),
    "wifi_watch": (["wifi/watch.py", "--selftest"], False),
}


def main(names):
    if names == ["quick"]:
        names = [k for k, (_c, slow) in SUITES.items() if not slow]
    names = names or list(SUITES)
    bad = [n for n in names if n not in SUITES]
    if bad:
        print("unknown test %s - choose from: %s" % (", ".join(bad), " ".join(SUITES)))
        return 2
    results = []
    for n in names:
        cmd, _slow = SUITES[n]
        t = time.time()
        print("\n=== %s: python3 %s" % (n, " ".join(cmd)), flush=True)
        rc = subprocess.call([sys.executable] + cmd, cwd=ROOT)
        results.append((n, rc, time.time() - t))
    print("\n=== summary")
    for n, rc, dt in results:
        print("  %-11s %s  (%.0f s)" % (n, "passed" if rc == 0 else "FAILED (exit %d)" % rc, dt))
    failed = [n for n, rc, _ in results if rc]
    print("ALL SELF-TESTS %s" % ("PASSED" if not failed else "FAILED: " + " ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

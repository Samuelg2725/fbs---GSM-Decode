#!/usr/bin/env python3
"""Find out whether the CALYX (ALA440) can scan one 2G band, and how to ask for it.

First run (ALA440_A.57.8, 18 Dec): AT^NETSCAN=0,2 gives only 1800 MHz cells, and the plain AT^NETSCAN=0 gave only
900 MHz cells - so the scans now do both. 1 and 3 (850 / 1900, not fitted) give error 50; 4 (900?) gave ERROR after
60 s. This tries the other ways a band is usually written (plain numbers, MHz, bit masks) and reports which ones the
modem accepts and which channels came back - a band only counts if every channel it found is in that band.

  sudo python3 modems/band_probe.py                 # the whole list (stop the Calyx scan first)
  sudo python3 modems/band_probe.py --only 8 900 0x100
  sudo python3 modems/band_probe.py --port /dev/ttyUSB2

Only queries and scans are sent; nothing in the modem's settings is changed. Takes a few minutes (every accepted
form runs a real 2G scan). The answers are also written to ~/field/band_probe.txt for the handover notes.
"""
import argparse
import os
import re
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core.common as C                                   # noqa: E402
from modems.probe import open_port, command               # noqa: E402
import modems.calyx_scan as CS                            # noqa: E402

# GSM ARFCN ranges -> band name (3GPP 45.005)
def gsm_band(arfcn):
    if 0 <= arfcn <= 124 or 975 <= arfcn <= 1023:
        return "900"
    if 512 <= arfcn <= 885:
        return "1800"
    if 128 <= arfcn <= 251:
        return "850"
    return "?"


# what each candidate should give if the modem takes it, None = unknown which band it means
CANDIDATES = [
    ("8", "900"), ("3", "1800"), ("900", "900"), ("1800", "1800"), ("1", None), ("2", None), ("4", None),
    ("0x100", "900"), ("0x80", "1800"), ("0x300", "900"), ("0x200", "900"), ("256", "900"), ("128", "1800"),
    ('"GSM900"', "900"), ('"DCS1800"', "1800"), ('"EGSM900"', "900"),
]
QUERIES = ["AT^NETSCAN=?", "AT^SYSCFGEX=?", "AT^SYSCFGEX?", "AT^BANDLOCK=?", "AT+CGMR"]


def run(fd, cmd, timeout):
    """Send cmd, wait for OK/ERROR, return (text, seconds)."""
    os.write(fd, (cmd + "\r").encode())
    buf, t0 = b"", time.time()
    while time.time() - t0 < timeout:
        C.status("  %s ... %.0f s" % (cmd, time.time() - t0))
        r, _, _ = select.select([fd], [], [], 1.0)
        if not r:
            continue
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            continue
        if not chunk:
            raise OSError("the modem's port closed")
        buf += chunk
        if re.search(r"\r\n(OK|ERROR|\+CME ERROR:[^\r]*)\r\n", buf.decode(errors="replace")):
            break
    C.clear_status()
    return buf.decode(errors="replace"), time.time() - t0


def verdict(text, want):
    """-> (short answer, channels found)."""
    if "OK" not in text:
        err = re.search(r"(\+CME ERROR:[^\r\n]*|ERROR)", text)
        return (err.group(1) if err else "no answer"), []
    arfcns = sorted({c["freq"] for c in CS.parse(text.splitlines()) if c["rat"] == "GSM"})
    bands = sorted({gsm_band(a) for a in arfcns})
    if not arfcns:
        return "accepted, no cells", arfcns
    if len(bands) == 1 and (want is None or bands == [want]):
        return "WORKS - only %s MHz cells" % bands[0], arfcns
    return "accepted but ignored (cells in %s MHz)" % "+".join(bands), arfcns


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="the Calyx AT port (found by itself if left out)")
    ap.add_argument("--only", nargs="+", help="just these band forms, e.g. 8 900 0x100")
    ap.add_argument("--timeout", type=float, default=180, help="seconds to wait for one scan (default 180)")
    args = ap.parse_args()

    port = CS.find_port(args.port)
    if not CS.claim(port):
        sys.exit("The Calyx on %s is in use by a scan - stop it on the Modems page first." % port)
    fd = open_port(port)
    out = ["=== band probe %s on %s" % (C.utc_iso(), port)]
    try:
        for q in QUERIES:
            ans = command(fd, q, timeout=5).strip().replace("\r", "")
            out.append("%s -> %s" % (q, ans or "(nothing)"))
            print("%-16s %s" % (q, ans.replace("\n", " | ") or "(nothing)"))
        text, secs = run(fd, "AT^NETSCAN=0", args.timeout)
        res, arf = verdict(text, None)
        res = res.replace("WORKS - only", "plain scan gave only")
        line = "%-22s %-44s %3.0f s  %s" % ("AT^NETSCAN=0", "(all bands) " + res, secs, arf[:12])
        out.append(line)
        print(line)
        want = [(c, w) for c, w in CANDIDATES if not args.only or c in args.only]
        want += [(c, None) for c in (args.only or []) if c not in [x for x, _ in CANDIDATES]]
        for form, band in want:
            cmd = "AT^NETSCAN=0,%s" % form
            text, secs = run(fd, cmd, args.timeout)
            res, arf = verdict(text, band)
            line = "%-22s %-44s %3.0f s  %s" % (cmd, res, secs, arf[:12])
            out.append(line)
            print(line)
    finally:
        os.close(fd)
        CS.release(port)
        try:
            path = os.path.join(CS.user_home(), "field", "band_probe.txt")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a") as fh:
                fh.write("\n".join(out) + "\n")
            print("\nSaved to %s" % path)
        except OSError as e:
            C.warn("could not save the answers: %s" % e)
    print("Any line saying WORKS is a way to scan one 2G band - send that line back and the scans will use it.")


if __name__ == "__main__":
    main()

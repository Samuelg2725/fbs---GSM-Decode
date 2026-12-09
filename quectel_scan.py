#!/usr/bin/env python3
"""5G (and 4G) cell scan with the Quectel RG255C modem (Teltonika EBD070): every 5G cell it hears, again and again.

  sudo python3 quectel_scan.py --loop             # 5G cells, sweep after sweep, until Ctrl-C
  sudo python3 quectel_scan.py --loop --rat both  # 5G and 4G cells
  sudo python3 quectel_scan.py --port /dev/ttyUSB2

This is the 5G modem's job in the three-modem rig (the two CALYX modems do 2G and 4G with modem_scan.py). It uses
the Quectel's AT+QSCAN, which works without a SIM and lists the cells of every operator with their channel
(NR-ARFCN), PCI, Cell ID, TAC, band and signal (RSRP / RSRQ). Each sweep goes to ~/field/modem5g_cells.csv (the
dashboard's "Modem 5G" table reads it) and is printed as a table, with how long the sweep took.

The port is found by asking every serial port what it is (ATI), so it does not matter which ttyUSB number Linux
gave it. ModemManager (Ubuntu's mobile-data service) also talks to Quectel modems and steals their replies -
if it is running, stop it first:  sudo systemctl stop ModemManager
"""
import argparse
import glob
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common as C                                   # noqa: E402
from modem_probe import open_port, command          # noqa: E402

FIELD = C.field_dir()
OUT_CSV = os.path.join(FIELD, "modem5g_cells.csv")
RAW = os.path.join(FIELD, "modem5g_raw.txt")
HEADER = ("utc,pass,rat,arfcn,mhz,band,pci,operator,plmn,tac,cell_id,rsrp,rsrq,srxlev,scs_khz,bw_rb,cellkey,"
          "scan_s\n")
QSCAN_RE = re.compile(r'\+QSCAN:\s*"(NR5G|LTE)",(.*)')
SCS_KHZ = {"0": 15, "1": 30, "2": 60, "3": 120, "4": 240}


def nr_arfcn_to_mhz(n):
    """3GPP 38.104 global frequency raster."""
    if n < 600000:
        return n * 0.005
    if n < 2016667:
        return 3000.0 + (n - 600000) * 0.015
    return 24250.08 + (n - 2016667) * 0.06


def _hex(s):
    s = (s or "").strip()
    if not s or s == "-":
        return None
    try:
        return int(s, 16)
    except ValueError:
        return None


def _int(s):
    try:
        return int((s or "").strip())
    except ValueError:
        return None


def parse(text):
    """AT+QSCAN reply -> cells. One physical cell broadcast for two operators (shared networks, e.g. Vodafone and
    Three) comes back as two lines with the same channel, PCI and Cell ID: they are merged into one cell."""
    cells = {}
    for line in text.splitlines():
        m = QSCAN_RE.search(line)
        if not m:
            continue
        rat, f = m.group(1), [x.strip().strip('"') for x in m.group(2).split(",")]
        if len(f) < 12:
            continue
        mcc, mnc = f[0], f[1]
        arfcn, pci, rsrp, rsrq, srx = _int(f[2]), _int(f[3]), _int(f[4]), _int(f[5]), _int(f[6])
        if arfcn is None or pci is None:
            continue
        if rat == "NR5G":
            scs, cid, tac, bw, band = SCS_KHZ.get(f[7], ""), _hex(f[8]), _hex(f[9]), _int(f[10]), _int(f[11])
            mhz = round(nr_arfcn_to_mhz(arfcn), 2)
            rat_s, band_s = "NR", ("n%d" % band if band is not None else "")
        else:                                    # "LTE",MCC,MNC,EARFCN,PCI,RSRP,RSRQ,srxlev,squal,cellID,TAC,bw,band
            scs, cid, tac, bw, band = "", _hex(f[8]), _hex(f[9]), _int(f[10]), _int(f[11])
            mhz = ""
            rat_s, band_s = "LTE", ("%d" % band if band is not None else "")
        plmn = mcc + mnc
        op = C.operator(mcc, mnc) or plmn
        key = "%s:%d:%d" % (rat_s, arfcn, pci)
        c = cells.get(key)
        if c:                                    # same cell, another operator on it
            if op not in c["operator"].split("/"):
                c["operator"] += "/" + op
                c["plmn"] += "/" + plmn
            c["tac"] = c["tac"] if c["tac"] is not None else tac
            c["cell_id"] = c["cell_id"] if c["cell_id"] is not None else cid
            continue
        cells[key] = {"rat": rat_s, "arfcn": arfcn, "mhz": mhz, "band": band_s, "pci": pci, "operator": op,
                      "plmn": plmn, "tac": tac, "cell_id": cid, "rsrp": rsrp, "rsrq": rsrq, "srxlev": srx,
                      "scs_khz": scs, "bw_rb": bw, "cellkey": key}
    return sorted(cells.values(), key=lambda c: (c["rat"] != "NR", -(c["rsrp"] if c["rsrp"] is not None else -999)))


def find_port(given):
    """The Quectel's AT port: the first serial port whose ATI says Quectel (or RG255)."""
    if given:
        return given
    for p in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"), key=lambda p: (len(p), p)):
        try:
            fd = open_port(p)
        except OSError:
            continue
        try:
            if "OK" not in command(fd, "AT", 1.5):
                continue
            ident = command(fd, "ATI", 2.5)
            if "Quectel" in ident or "RG255" in ident:
                return p
        finally:
            os.close(fd)
    return None


def modemmanager_running():
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", "ModemManager"]).returncode == 0
    except OSError:
        return False


def show(cells, npass, secs):
    t = C.Table(["Tech", "Channel", "MHz", "Band", "PCI", "Operator", "Cell ID", "TAC", "RSRP", "RSRQ"],
                align={k: "right" for k in ("Channel", "MHz", "PCI", "Cell ID", "RSRP", "RSRQ")})
    for c in cells:
        t.add(["5G" if c["rat"] == "NR" else "4G", c["arfcn"], c["mhz"] or "-", c["band"], c["pci"],
               C.op_cell(c["operator"]), (c["cell_id"] if c["cell_id"] is not None else "-", "green+bold"),
               "%X" % c["tac"] if c["tac"] is not None else "-",
               c["rsrp"] if c["rsrp"] is not None else "-", c["rsrq"] if c["rsrq"] is not None else "-"])
    nr = sum(1 for c in cells if c["rat"] == "NR")
    t.show("Pass %d: %d 5G cell(s)%s  (sweep took %.0f s)" % (
        npass, nr, (", %d 4G cell(s)" % (len(cells) - nr)) if len(cells) > nr else "", secs))


def save(cells, npass, secs):
    os.makedirs(FIELD, exist_ok=True)
    new = not os.path.exists(OUT_CSV)
    with open(OUT_CSV, "a") as fh:
        if new:
            fh.write(HEADER)
        now = C.utc_iso()
        for c in cells:
            fh.write(",".join(str(v) if v is not None else "" for v in (
                now, npass, c["rat"], c["arfcn"], c["mhz"], c["band"], c["pci"], c["operator"], c["plmn"],
                "%X" % c["tac"] if c["tac"] is not None else "", c["cell_id"], c["rsrp"], c["rsrq"], c["srxlev"],
                c["scs_khz"], c["bw_rb"], c["cellkey"], round(secs, 1))) + "\n")


def main():
    ap = argparse.ArgumentParser(description="5G/4G cell scan with the Quectel RG255C (EBD070).",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--rat", choices=("nr", "lte", "both"), default="nr", help="5G only (default), 4G only, or both")
    ap.add_argument("--loop", action="store_true", help="sweep again and again until Ctrl-C")
    ap.add_argument("--port", help="the Quectel's AT port (default: find it by asking each port)")
    ap.add_argument("--timeout", type=float, default=300, help="longest to wait for one sweep, s (default 300)")
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    if modemmanager_running():
        C.warn("ModemManager is running and will steal the Quectel's replies (sweeps come back empty).\n"
               "  Stop it first:  sudo systemctl stop ModemManager")
    port = find_port(args.port)
    if not port:
        sys.exit("No Quectel AT port found. Is the EBD070 plugged in (lsusb shows 2c7c:0316)? If ModemManager is "
                 "running, stop it: sudo systemctl stop ModemManager")
    mode = {"lte": 1, "nr": 2, "both": 3}[args.rat]
    cmd = "AT+QSCAN=%d,1" % mode
    C.info("Quectel on %s - %s sweeps with %s. Ctrl-C to stop." % (port, {"nr": "5G", "lte": "4G",
                                                                          "both": "5G + 4G"}[args.rat], cmd))
    npass = 0
    try:
        while True:
            npass += 1
            fd = open_port(port)
            try:
                command(fd, "ATE0", 2)
                t0 = time.time()
                C.status("  pass %d: modem sweeping (usually 30 s - 2 min)..." % npass)
                text = command(fd, cmd, args.timeout)
                secs = time.time() - t0
            finally:
                os.close(fd)
            C.clear_status()
            with open(RAW, "a") as fh:
                fh.write("=== %s pass %d %s (%.1f s)\n%s\n" % (C.utc_iso(), npass, cmd, secs, text))
            if "ERROR" in text or not text.strip():
                C.warn("  pass %d: %s after %.0f s%s" % (
                    npass, "modem said ERROR" if "ERROR" in text else "no answer", secs,
                    " - is ModemManager running? sudo systemctl stop ModemManager" if not text.strip() else ""))
                if not args.loop:
                    return 1
                time.sleep(5)
                continue
            cells = parse(text)
            show(cells, npass, secs)
            save(cells, npass, secs)
            if not args.loop:
                break
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    C.info("results added to %s" % OUT_CSV)
    return 0


if __name__ == "__main__":
    sys.exit(main())

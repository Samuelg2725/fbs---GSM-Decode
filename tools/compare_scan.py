#!/usr/bin/env python3
"""Side-by-side test: the CALYX modem and the SDR scan at the same time, then one table compares them.

  sudo python3 tools/compare_scan.py                               # 4G (LTE): modem vs SDR
  sudo python3 tools/compare_scan.py --rat gsm                     # 2G (GSM): modem vs SDR
  sudo python3 tools/compare_scan.py --rat both                    # 2G and 4G in one run
  sudo python3 tools/compare_scan.py --dual                        # SDR with both antennas (LTE part)
  sudo python3 tools/compare_scan.py --earfcn 6300 6400 1617       # only these LTE carriers
  sudo python3 tools/compare_scan.py --rat gsm --arfcn 13 22 975   # only these GSM ARFCNs

What it does:
  1. The modem does one full scan first (AT^NETSCAN, ~20 s) of the chosen radio(s), so its cells are known.
  2. The SDR then goes once through every carrier/channel, blind (it finds the cells itself): lte/decode.py for
     4G, gsm/scan.py for 2G. For --rat both it does the 4G sweep, then the 2G sweep. Output is shown live.
  3. Meanwhile the modem keeps scanning over and over, collecting every cell it hears.
  4. When the SDR has finished: a table (one per radio) of every cell either of them found, with both Cell IDs:
       both        - both decoded it (Cell IDs compared)
       different ID- both saw it on the same carrier/PCI but disagree on the Cell ID (worth a look)
       modem only  - the modem decoded it, the SDR did not
       SDR only    - the SDR decoded it, the modem never listed it
     Only results from THIS run count (the SDR writes to its own CSV for the run).
Results: ~/field/compare_<time>.csv (4G) and ~/field/compare_<time>_gsm.csv (2G). Ctrl+C stops the SDR early
and still prints the comparison.
"""
import argparse
import csv
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 tools/compare_scan.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                                   # noqa: E402
import modems.calyx_scan as M                               # noqa: E402
from modems.probe import open_port, command          # noqa: E402

_MODEM_RAT = {"lte": "lte", "gsm": "gsm", "both": "all"}   # our --rat -> the modem's RAT selector


def uk_earfcns():
    """The UK LTE carrier list from lte/decode.py (read from its source: importing it needs the srsRAN folder)."""
    import ast
    import re
    src = open(os.path.join(HERE, "lte/decode.py")).read()
    m = re.search(r"UK_EARFCN = (\[.*?\])", src, re.S)
    return ast.literal_eval(re.sub(r"#[^\n]*", "", m.group(1)))


class Modem(threading.Thread):
    """Keeps scanning in the background; .cells (LTE), .gsm (GSM) and .neigh (LTE neighbours) collect everything."""

    def __init__(self, port, timeout, rat="lte"):
        super().__init__(daemon=True)
        self.port, self.timeout, self.rat = port, timeout, rat
        self.cells, self.gsm, self.neigh, self.scans = {}, {}, {}, 0
        self.stop, self.lock = threading.Event(), threading.Lock()
        self.first = threading.Event()

    def run(self):
        fd = open_port(self.port)
        try:
            command(fd, "ATE0", 2)
            if "+CFUN: 1" not in command(fd, "AT+CFUN?", 3):
                command(fd, "AT+CFUN=1", 15)
                time.sleep(3)
            mrat = M.RAT[_MODEM_RAT[self.rat]]
            while not self.stop.is_set():
                cells = M.parse(M.scan(fd, mrat, None, self.timeout, quiet=True))
                neigh = M.neighbours(fd) if self.rat in ("lte", "both") else []
                M.save(cells)
                with self.lock:
                    for c in cells:
                        if c["rat"] == "LTE":
                            key, d = (c["freq"], c["pci"]), self.cells
                        elif c["rat"] == "GSM":
                            key, d = c["freq"], self.gsm        # one best cell per ARFCN
                        else:
                            continue
                        # Keep the LATEST reading (not the best ever), so the signal tracks you moving around.
                        # A scan that re-sees the cell without resolving its Cell ID keeps the known one.
                        old = d.get(key)
                        if old and not c.get("cell_id") and old.get("cell_id"):
                            c["cell_id"] = old["cell_id"]
                        c["times"] = (old or {}).get("times", 0) + 1
                        c["seen"] = time.strftime("%H:%M:%S")     # the scan that last picked this cell up
                        d[key] = c
                    for n in neigh:
                        key = (n["freq"], n["pci"])
                        if key not in self.neigh or n["rsrp"] > self.neigh[key]["rsrp"]:
                            self.neigh[key] = n
                    self.scans += 1
                self.first.set()
        finally:
            os.close(fd)
            self.first.set()


def _hms(iso):
    """2026-12-08T15:20:26Z -> 15:20:26 (the time part of the row's UTC stamp), else ''."""
    return iso[11:19] if iso and len(iso) >= 19 and iso[10] == "T" else ""


def sdr_rows(path):
    """(earfcn, pci) -> SDR LTE row for this run. Rows are appended in time order, so the LATEST decode wins
    (keeps signal, decode ms and the 'seen' time fresh); an undecoded row only fills in until a decode lands."""
    out = {}
    if not os.path.exists(path):
        return out
    with open(path) as fh:
        for r in csv.DictReader(fh):
            try:
                key = (int(r["earfcn"]), int(r["pci"]))
            except (ValueError, KeyError, TypeError):
                continue
            if r.get("cell_id") or key not in out:
                out[key] = r
    return out


def sdr_gsm_rows(path):
    """arfcn -> SDR GSM row for this run (a decoded Cell ID wins)."""
    out = {}
    if not os.path.exists(path):
        return out
    with open(path) as fh:
        for r in csv.DictReader(fh):
            try:
                arfcn = int(r["arfcn"])
            except (ValueError, KeyError, TypeError):
                continue
            if r.get("cell_id") or arfcn not in out:
                out[arfcn] = r
    return out


def run_sdr(script, target_flags, csv_path, extra):
    """Run one SDR scanner once, writing its CSV. Runs as the normal user when we were started with sudo."""
    cmd = [sys.executable, os.path.join(HERE, script)] + target_flags + ["--csv", csv_path] + extra
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        cmd = ["sudo", "-u", user, "env", "LD_LIBRARY_PATH=/usr/local/lib"] + cmd
    print("  " + " ".join(cmd), flush=True)
    try:
        subprocess.run(cmd, env=dict(os.environ, LD_LIBRARY_PATH="/usr/local/lib"))
        return True
    except KeyboardInterrupt:
        print("")
        C.warn("SDR stopped early - comparing what it did so far")
        return False


def compare_lte(modem, sdr_csv, out_csv, secs):
    with modem.lock:
        cells, neigh, scans = dict(modem.cells), dict(modem.neigh), modem.scans
    sdr = sdr_rows(sdr_csv)
    keys = sorted(set(cells) | set(sdr) | {k for k in neigh if k not in cells})
    t = C.Table(["EARFCN", "Band", "PCI", "Operator", "Modem Cell ID", "SDR Cell ID", "eNB", "Sector", "TAC",
                 "Modem RSRP", "SDR level", "Modem seen", "SDR seen", "SDR decode ms", "Result"],
                align={k: "right" for k in ("EARFCN", "Band", "PCI", "Modem Cell ID", "SDR Cell ID", "eNB",
                                            "Sector", "TAC", "Modem RSRP", "SDR level", "SDR decode ms")})
    count = {"both": 0, "modem only": 0, "SDR only": 0, "different ID": 0, "neither decoded": 0}
    rows = []
    for key in keys:
        m, n, s = cells.get(key), neigh.get(key), sdr.get(key)
        mid = m["cell_id"] if m else None
        sid = int(s["cell_id"]) if s and s.get("cell_id") else None
        op = M.operator(m["plmn"]) if m else (s.get("operator") if s and s.get("operator") else "-")
        rsrp = m["level"] if m else (n["rsrp"] if n else None)
        # identity extras: the SDR's SIB1 decode is authoritative; otherwise split the known Cell ID (eNB*256 + sector)
        band = (s.get("band") if s and s.get("band") else (M.band_of(key[0]) or "")) or ""
        cid = sid if sid else mid
        enb = (s.get("enb") if s and s.get("enb") else (m.get("enb") if m and m.get("enb") is not None
                                                        else (cid // 256 if cid else "")))
        sector = (s.get("sector") if s and s.get("sector") else (m.get("sector") if m and m.get("sector") is not None
                                                                 else (cid % 256 if cid else "")))
        tac = (s.get("tac") if s and s.get("tac") else (m.get("tac") if m and m.get("tac") is not None else ""))
        dms = (s.get("decode_ms") if s else "") or ""
        sdr_lvl = (s.get("level_dbfs") if s else "") or ""        # the SDR's own received power (dBFS)
        mseen = (m.get("seen") if m else "") or ""                # last modem scan that saw this cell
        sseen = _hms(s.get("utc")) if s else ""                   # time the SDR last decoded it
        if mid and sid:
            res = ("both" if mid == sid else "different ID")
        elif mid:
            res = "modem only"
        elif sid:
            res = "SDR only"
        else:
            res = "neither decoded"
        count[res] += 1
        note = res
        if res == "modem only" and s:
            note += " (SDR: %s)" % (s.get("status") or "not decoded")
        elif res == "modem only":
            note += " (SDR did not find the PCI)"
        elif res == "neither decoded":
            note += " (modem neighbour list%s)" % ("; SDR: %s" % s.get("status") if s else ", SDR did not find it")
        colour = {"both": "green", "modem only": "red", "SDR only": "cyan", "different ID": "yellow"}.get(res, "grey")
        t.add([key[0], band or "-", key[1], C.op_cell(op), mid if mid else "-", sid if sid else "-",
               enb if enb != "" else "-", sector if sector != "" else "-", tac if tac != "" else "-",
               "%g" % rsrp if rsrp is not None else "-", sdr_lvl if sdr_lvl != "" else "-",
               mseen or "-", sseen or "-", dms if dms != "" else "-", (note, colour)])
        rows.append([key[0], band, key[1], op, mid or "", sid or "", enb, sector, tac,
                     "" if rsrp is None else rsrp, sdr_lvl, mseen, sseen, dms, note])
    C.heading("4G: modem vs SDR - same %.0f minutes, %d modem scans" % (secs / 60, scans))
    t.show("Every LTE cell found by either")
    C.info("  ".join("%s: %d" % (k, v) for k, v in count.items() if v))
    C.info("modem only = what the SDR still misses.  SDR only = cells the modem's scan never listed "
           "(it lists only the best cell per operator per carrier).")
    with open(out_csv, "w") as fh:
        w = csv.writer(fh)
        w.writerow(["earfcn", "band", "pci", "operator", "modem_cell_id", "sdr_cell_id", "enb", "sector", "tac",
                    "modem_rsrp", "sdr_level_dbfs", "modem_seen", "sdr_seen", "sdr_decode_ms", "result"])
        w.writerows(rows)
    M.give_back(out_csv)
    C.info("saved %s" % out_csv)


def compare_gsm(modem, sdr_csv, out_csv, secs):
    with modem.lock:
        cells, scans = dict(modem.gsm), modem.scans
    sdr = sdr_gsm_rows(sdr_csv)
    keys = sorted(set(cells) | set(sdr))
    t = C.Table(["ARFCN", "Operator", "Modem Cell ID", "SDR Cell ID", "LAC", "Modem RSSI", "SDR power",
                 "Modem seen", "SDR seen", "Result"],
                align={k: "right" for k in ("ARFCN", "Modem Cell ID", "SDR Cell ID", "LAC", "Modem RSSI",
                                            "SDR power")})
    count = {"both": 0, "modem only": 0, "SDR only": 0, "different ID": 0, "neither decoded": 0}
    rows = []
    for arfcn in keys:
        m, s = cells.get(arfcn), sdr.get(arfcn)
        mid = m.get("cell_id") if m else None
        sid = int(s["cell_id"]) if s and s.get("cell_id") else None
        op = M.operator(m["plmn"]) if m else (s.get("operator") if s and s.get("operator") else "-")
        lac = (m.get("tac") if m else None)
        if lac is None and s and s.get("lac"):
            lac = s["lac"]
        rssi = m["level"] if m else None
        sdr_pwr = (s.get("power") if s else "") or ""             # the SDR's own GSM signal level
        mseen = (m.get("seen") if m else "") or ""
        sseen = _hms(s.get("utc")) if s else ""
        if mid and sid:
            res = ("both" if mid == sid else "different ID")
        elif mid:
            res = "modem only"
        elif sid:
            res = "SDR only"
        else:
            res = "neither decoded"
        count[res] += 1
        colour = {"both": "green", "modem only": "red", "SDR only": "cyan", "different ID": "yellow"}.get(res, "grey")
        t.add([arfcn, C.op_cell(op), mid if mid else "-", sid if sid else "-", lac if lac is not None else "-",
               "%g" % rssi if rssi is not None else "-", sdr_pwr if sdr_pwr != "" else "-",
               mseen or "-", sseen or "-", (res, colour)])
        rows.append([arfcn, op, mid or "", sid or "", lac if lac is not None else "", "" if rssi is None else rssi,
                     sdr_pwr, mseen, sseen, res])
    C.heading("2G: modem vs SDR - same %.0f minutes, %d modem scans" % (secs / 60, scans))
    t.show("Every GSM cell found by either")
    C.info("  ".join("%s: %d" % (k, v) for k, v in count.items() if v))
    with open(out_csv, "w") as fh:
        w = csv.writer(fh)
        w.writerow(["arfcn", "operator", "modem_cell_id", "sdr_cell_id", "lac", "modem_rssi", "sdr_power",
                    "modem_seen", "sdr_seen", "result"])
        w.writerows(rows)
    M.give_back(out_csv)
    C.info("saved %s" % out_csv)


def main():
    ap = argparse.ArgumentParser(description="Modem and SDR scan at the same time, then compare.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--rat", choices=["lte", "gsm", "both"], default="lte",
                    help="which radio(s) to compare: lte (4G, default), gsm (2G), or both")
    ap.add_argument("--port", help="modem AT port (default: find it)")
    ap.add_argument("--earfcn", type=int, nargs="+", help="SDR LTE carriers (default: UK list + the modem's)")
    ap.add_argument("--arfcn", type=int, nargs="+", help="SDR GSM channels (default: band 900)")
    ap.add_argument("--sdr-args", default="", help="extra lte/decode.py options, e.g. '--dual --retries 4'")
    ap.add_argument("--loop", action="store_true",
                    help="keep re-sweeping with the SDR and reprinting the comparison until Ctrl-C "
                         "(the modem scans throughout); without it the SDR does a single sweep")
    ap.add_argument("--timeout", type=float, default=600, help="seconds per modem scan (default 600)")
    args, passthrough = ap.parse_known_args()
    sdr_extra = passthrough + args.sdr_args.split()   # any lte/decode.py option, e.g. --dual, goes to the 4G SDR
    if os.geteuid() != 0:
        sys.exit("Run with sudo (the modem port needs it); the SDR part runs as your normal user.")
    os.makedirs(M.FIELD, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    # Keep this tool's modem scans out of the shared modem_cells.csv that the dashboard's Direction-finding
    # target list reads: that list is for the standalone Modem scan tool, not the modem+SDR compare tools.
    M.OUT_CSV = os.path.join(M.FIELD, "compare_%s_modem.csv" % stamp)
    lte_sdr_csv = os.path.join(M.FIELD, "compare_%s_sdr.csv" % stamp)
    gsm_sdr_csv = os.path.join(M.FIELD, "compare_%s_gsm_sdr.csv" % stamp)
    lte_out = os.path.join(M.FIELD, "compare_%s.csv" % stamp)
    gsm_out = os.path.join(M.FIELD, "compare_%s_gsm.csv" % stamp)
    port = M.find_port(args.port)
    t0 = time.time()
    modem = Modem(port, args.timeout, rat=args.rat)
    modem.start()
    C.info("modem on %s: first full scan (about 20 s)..." % port)
    try:
        while not modem.first.wait(1):
            C.status("  modem first scan... %.0f s" % (time.time() - t0))
    except KeyboardInterrupt:
        C.clear_status()
        print("")
        C.warn("stopped")
        return 1
    C.clear_status()
    with modem.lock:
        seen_lte, seen_gsm = sorted(modem.cells), sorted(modem.gsm)
    if args.rat in ("lte", "both"):
        C.info("modem heard %d LTE cells: %s" % (len(seen_lte), " ".join("%d:%d" % k for k in seen_lte) or "-"))
    if args.rat in ("gsm", "both"):
        C.info("modem heard %d GSM cells: %s" % (len(seen_gsm), " ".join("%d" % a for a in seen_gsm) or "-"))

    def lte_targets():
        """The LTE carriers to sweep: what was asked, else the UK list plus every EARFCN the modem has heard so
        far (re-read each pass, so a carrier the modem finds later gets swept on the next loop)."""
        if args.earfcn:
            return args.earfcn
        old = set()
        if os.path.exists(M.OUT_CSV):
            with open(M.OUT_CSV) as fh:
                for r in csv.DictReader(fh):
                    if r.get("rat") == "LTE":
                        try:
                            old.add(int(r["freq"]))
                        except (ValueError, TypeError):
                            pass
        with modem.lock:
            heard = {k[0] for k in modem.cells}
        return sorted(set(uk_earfcns()) | heard | old)

    def gsm_targets():
        if args.arfcn:
            return ["--arfcn"] + [str(a) for a in args.arfcn]
        with modem.lock:
            heard = sorted(modem.gsm)
        return (["--arfcn"] + [str(a) for a in heard]) if heard else ["--band", "900"]

    # The modem thread keeps scanning on its own the whole time. The SDR sweeps once through its carriers; with
    # --loop it then starts over, and the comparison is reprinted after every sweep, until Ctrl-C (or the
    # dashboard stops the tool). Each SDR pass appends to the same CSV, so the comparison is cumulative-best.
    passn = 0
    try:
        while True:
            passn += 1
            if args.loop:
                C.heading("Compare pass %d  (modem has done %d scans; Ctrl-C to stop)" % (passn, modem.scans))
            finished = True
            if args.rat in ("lte", "both"):
                earfcns = lte_targets()
                C.heading("SDR 4G: sweep of %d carriers (the modem keeps scanning meanwhile)" % len(earfcns))
                lte_extra = sdr_extra if "--timing" in sdr_extra else sdr_extra + ["--timing"]
                finished = run_sdr("lte/decode.py", ["--earfcn"] + [str(e) for e in earfcns], lte_sdr_csv, lte_extra)
            if finished and args.rat in ("gsm", "both"):
                gt = gsm_targets()
                C.heading("SDR 2G: sweep of %s" % ("ARFCNs " + " ".join(gt[1:]) if gt[0] == "--arfcn" else "band 900"))
                finished = run_sdr("gsm/scan.py", gt + ["--passes", "1"], gsm_sdr_csv, [])
            if args.rat in ("lte", "both"):
                compare_lte(modem, lte_sdr_csv, lte_out, time.time() - t0)
            if args.rat in ("gsm", "both"):
                compare_gsm(modem, gsm_sdr_csv, gsm_out, time.time() - t0)
            if not args.loop or not finished:
                break
    except KeyboardInterrupt:
        print("")
        C.warn("stopped")
    modem.stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())

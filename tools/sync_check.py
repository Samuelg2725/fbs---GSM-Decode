#!/usr/bin/env python3
"""Modem and SDR on the same cell at the same time, with the full output of both on screen.

By default the modem is NOT locked or restarted: it scans the band(s) of the EARFCNs again and again (as
modems/calyx_scan.py does) and only the cells on the EARFCNs asked for are printed, each with its Cell ID - while the SDR
decodes those EARFCNs. --lock uses the older way (lock the modem to each EARFCN, camp, restart at the end).
With --loop the SDR keeps decoding the EARFCNs and the modem keeps scanning until Ctrl-C; then one comparison table.

  sudo python3 tools/sync_check.py --cells 6300:21 6400:1 223:21 9360:236     # exact cells (EARFCN:PCI)
  sudo python3 tools/sync_check.py --earfcn 6300 6400 223 9360                 # whole carriers
  sudo python3 tools/sync_check.py --cells 9360:236 --dual                     # any lte/decode.py option is passed on
  sudo python3 tools/sync_check.py --arfcn 13 114                               # 2G: GSM channels (ARFCN)
  sudo python3 tools/sync_check.py --arfcn 13 --earfcn 6300                     # 2G and 4G in one run
  sudo python3 tools/sync_check.py --gsm-all                                    # 2G: every GSM cell, both compared

For each target both start together:
  modem | the CALYX locks onto the cell or carrier, camps, and reports the Cell ID, TAC, eNB, sector and its
          signal measurements (RSRP, RSRQ, SINR, RSSI). Usually done in about 5 s.
  SDR   | lte/decode.py's normal output, live: recording, gain, cell search, decode, the reasons when a cell
          does not decode, interference cancellation. Usually 10-30 s, so its lines keep coming after the modem's.
Then a side-by-side block for the target, and the next target starts. At the end, a table of all targets.

2G (--arfcn): the modem's firmware cannot lock to, or scan, a single GSM channel, so the modem scans all of GSM
(AT^NETSCAN=0, about a minute) while the SDR scans the ARFCN (gsm/scan.py); the modem's answer for that
ARFCN is compared with the SDR's: Cell ID, LAC, operator. The SDR uses one antenna for GSM.

--gsm-all: the SDR scans every GSM channel (900 and 1800, several minutes) while the modem scans all of GSM
again and again (every cell any of its scans saw is kept); then one table, ARFCN by ARFCN: both / modem only /
SDR only / different Cell ID.
--quiet-sdr hides the SDR's own lines (only the results). Results: ~/field/sync_check.csv; the SDR's output is
also kept in ~/field/sync_check_sdr.log; every message the SDR decoded (all targets, 2G and 4G) is in one
~/field/pcap/sync_check_<time>.pcapng for Wireshark. The modem is restarted at the end to remove the lock.
"""
import argparse
import csv
import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 tools/sync_check.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                                   # noqa: E402
import modems.calyx_scan as M                               # noqa: E402
import modems.lock as ML                              # noqa: E402
from modems.probe import open_port, command          # noqa: E402

OUT = os.path.join(M.FIELD, "sync_check.csv")
PCAP_PARTS = []          # the SDR's pcap file of each target, joined into one at the end
PCAP_DIR = os.path.join(M.FIELD, "pcap")
SDR_ROWS = []            # every SDR result of the run (also when stopped with Ctrl-C)
SDR_LOG = os.path.join(M.FIELD, "sync_check_sdr.log")
HCSQ_RE = re.compile(r'\^HCSQ:\s*(?:\d+\s*,\s*\d+\s*,\s*)?"LTE"\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)')
PRINT = threading.Lock()
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def say(who, text, colour):
    with PRINT:
        print("  %s %s" % (C.c("%-5s|" % who, colour if colour != "grey" else "yellow"),
                         C.c(text, "grey") if colour == "grey" else text), flush=True)


CESQ_RE = re.compile(r"\+CESQ:\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+)")
REG_STATE = {0: "not registered, not searching", 1: "registered", 2: "searching", 3: "registration refused",
             4: "unknown", 5: "registered (roaming)"}


def signal(text):
    """AT^HCSQ? or AT+CESQ LTE values -> {rssi, rsrq, rsrp, sinr} in dBm / dB (None where not known)."""
    m = HCSQ_RE.search(text)
    if not m:
        m = CESQ_RE.search(text)                 # 3GPP: rxlev, ber, rscp, ecno, rsrq, rsrp
        if not m:
            return None
        rsrq, rsrp = int(m.group(5)), int(m.group(6))
        if rsrq == 255 and rsrp == 255:
            return None
        return {"rssi": None, "rsrq": None if rsrq == 255 else -20 + 0.5 * rsrq,
                "rsrp": None if rsrp == 255 else rsrp - 141, "sinr": None}
    rxlev, rsrq, rsrp, snr = (int(v) for v in m.groups())
    return {"rssi": None if rxlev in (99, 255) else rxlev - 111,
            "rsrq": None if rsrq == 255 else -20 + 0.5 * rsrq,
            "rsrp": None if rsrp == 255 else rsrp - 141,
            "sinr": None if snr == 255 else -20.2 + 0.2 * snr}


def modem_operator(fd, cell_id, raw):
    """Operator of the camped cell: asked from the modem (AT+COPS?, numeric), else looked up by Cell ID in the
    modem's own band-scan results (modem_cells.csv), which carry each cell's operator. -> (name, how) or (None, "")"""
    ML.ask(fd, "AT+COPS=3,2", 3, raw)
    m = re.search(r'\+COPS:\s*\d+\s*,\s*\d+\s*,\s*"(\d{5,6})"', ML.ask(fd, "AT+COPS?", 3, raw))
    if m:
        return M.operator(m.group(1)), "modem"
    try:
        with open(M.OUT_CSV) as fh:
            for r in csv.DictReader(fh):
                if r.get("cell_id") and int(r["cell_id"]) == cell_id and r.get("plmn"):
                    return M.operator(r["plmn"]), "modem scan"
    except (OSError, ValueError):
        pass
    return None, ""


def signal_text(s):
    if not s:
        return "signal not reported"
    parts = [("RSRP %.0f dBm", s["rsrp"]), ("RSRQ %.1f dB", s["rsrq"]), ("SINR %.1f dB", s["sinr"]),
             ("RSSI %.0f dBm", s["rssi"])]
    return ", ".join(f % v for f, v in parts if v is not None) or "signal not reported"


class GsmModemJob(threading.Thread):
    """GSM: the modem scans all GSM channels (it cannot do one) and the result for this ARFCN is picked out."""

    def __init__(self, fd, arfcn, raw):
        super().__init__(daemon=True)
        self.fd, self.arfcn, self.raw = fd, arfcn, raw
        self.cell, self.others, self.secs, self.at = None, [], 0.0, None

    def run(self):
        t0 = time.time()
        self.at = time.strftime("%H:%M:%S")
        say("modem", "scanning all GSM channels (AT^NETSCAN=0 - the modem cannot scan just ARFCN %d)..." %
            self.arfcn, "yellow")
        lines = M.scan(self.fd, M.RAT["gsm"], None, 300, quiet=True)
        if self.raw:
            for l in lines:
                if l.strip():
                    say("modem", l.strip(), "grey")
        cells = [c for c in M.parse(lines) if c["rat"] == "GSM"]
        self.secs = time.time() - t0
        mine = [c for c in cells if c["freq"] == self.arfcn]
        self.others = [c for c in cells if c["freq"] != self.arfcn]
        if not mine:
            say("modem", C.c("scan done in %.0f s: %d GSM cells, none on ARFCN %d" % (
                self.secs, len(cells), self.arfcn), "red") + ("  (the modem heard ARFCN %s)" % ", ".join(
                    str(a) for a in sorted({c["freq"] for c in cells})) if cells else ""), "yellow")
            return
        self.cell = max(mine, key=lambda c: c["level"])
        c = self.cell
        say("modem", "scan done in %.0f s: ARFCN %d  %s  LAC %d  BSIC %d  %s  |  RSSI %d dBm  (%d other GSM cells)" % (
            self.secs, self.arfcn, C.c("Cell ID %d" % c["cell_id"], "green+bold"), c["tac"], c["bsic"],
            M.operator(c["plmn"]), c["level"], len(self.others)), "yellow")


class ModemScanner(threading.Thread):
    """LTE, no lock: the modem scans the band(s) of the target EARFCNs again and again; only cells on those
    EARFCNs are printed (new cells, and a cell whose Cell ID changes), with what it measures around them."""

    def __init__(self, fd, earfcns, raw):
        super().__init__(daemon=True)
        self.fd, self.raw = fd, raw
        self.targets = set(earfcns)
        self.bands = sorted({M.band_of(e) for e in earfcns if M.band_of(e)})
        self.seen, self.neigh = {}, {}
        self.scans = {b: 0 for b in self.bands}
        self.stop = threading.Event()

    def run(self):
        if not self.bands:
            say("modem", "no LTE band known for EARFCN %s" % ", ".join(map(str, sorted(self.targets))), "yellow")
            return
        say("modem", "scanning LTE band %s again and again (no lock, no restart) - showing only EARFCN %s" % (
            ", ".join(map(str, self.bands)), ", ".join(map(str, sorted(self.targets)))), "yellow")
        while not self.stop.is_set():
            for band in self.bands:
                if self.stop.is_set():
                    break
                t0 = time.time()
                lines = M.scan(self.fd, M.RAT["lte"], band, 300, quiet=True)
                self.scans[band] += 1
                mine = [c for c in M.parse(lines) if c["rat"] == "LTE" and c["freq"] in self.targets]
                for c in mine:
                    self.add(c)
                try:
                    for n in M.neighbours(self.fd):
                        if n["freq"] in self.targets:
                            self.neigh[(n["freq"], n["pci"])] = n
                except OSError:
                    pass
                say("modem", "band %d scan %d done in %.0f s: %s" % (
                    band, self.scans[band], time.time() - t0, ", ".join(
                        "%d:%d %s" % (c["freq"], c["pci"], c["cell_id"]) for c in mine) or
                    "none of the EARFCNs asked for in this scan"), "grey")

    def add(self, c):
        key = (c["freq"], c["pci"])
        s = self.seen.get(key)
        line = "EARFCN %d  PCI %d  %s (eNB %d, sector %d)  TAC %d  %s  RSRP %d dBm" % (
            c["freq"], c["pci"], C.c("Cell ID %d" % c["cell_id"], "green+bold"), c["enb"], c["sector"], c["tac"],
            M.operator(c["plmn"]), c["level"])
        if s is None:
            self.seen[key] = {"ids": {c["cell_id"]: 1}, "tac": {c["cell_id"]: c["tac"]}, "plmn": c["plmn"],
                              "rsrp": c["level"], "count": 1}
            say("modem", line, "yellow")
            return
        s["count"] += 1
        s["rsrp"] = c["level"]
        if c["cell_id"] not in s["ids"]:
            say("modem", C.c("!! EARFCN %d PCI %d now has Cell ID %d (before: %s)" % (
                c["freq"], c["pci"], c["cell_id"], ", ".join(map(str, s["ids"]))), "red+bold") + "  " + line, "yellow")
        s["ids"][c["cell_id"]] = s["ids"].get(c["cell_id"], 0) + 1
        s["tac"][c["cell_id"]] = c["tac"]


def scan_compare(scanner, rows):
    """Final table, EARFCN and PCI by PCI: what the modem's scans saw vs what the SDR decoded."""
    sdr = {}
    for r in rows:
        try:
            key = (int(r["earfcn"]), int(r["pci"]))
        except (KeyError, ValueError, TypeError):
            continue
        d = sdr.setdefault(key, {"ids": {}, "status": None})
        if r.get("cell_id"):
            d["ids"][int(r["cell_id"])] = r
        elif not d["status"]:
            d["status"] = r.get("status")
    keys = sorted(set(scanner.seen) | set(sdr) | set(scanner.neigh))
    t = C.Table(["EARFCN", "PCI", "Modem Cell ID", "TAC", "Operator", "RSRP", "Modem scans", "SDR Cell ID", "SDR TAC",
                 "Result"], align={k: "right" for k in ("EARFCN", "PCI", "Modem Cell ID", "TAC", "RSRP", "SDR Cell ID",
                                                       "SDR TAC")})
    out = []
    for key in keys:
        m, d, n = scanner.seen.get(key), sdr.get(key), scanner.neigh.get(key)
        mids = set(m["ids"]) if m else set()
        sids = set(d["ids"]) if d else set()
        if len(sids) > 1:
            res = ("SDR: %d cells on this PCI" % len(sids), "red+bold")
        elif len(mids) > 1:
            res = ("modem saw %d Cell IDs" % len(mids), "red+bold")
        elif mids and sids:
            res = ("same Cell ID", "green") if mids == sids else ("DIFFERENT Cell ID", "red+bold")
        elif mids:
            res = ("modem only" + (" (SDR: %s)" % d["status"] if d and d["status"] else ""), "yellow")
        elif sids:
            res = ("SDR only" + (" (modem measures it, no ID)" if n else ""), "cyan")
        elif n:
            res = ("modem measures it (no ID); SDR: %s" % ((d or {}).get("status") or "not found"), "yellow")
        else:
            res = ("SDR: %s" % ((d or {}).get("status") or "-"), "grey")
        mi = sorted(mids) or [None]
        si = sorted(sids) or [None]
        for i in range(max(len(mi), len(si))):
            mc = mi[i] if i < len(mi) else None
            sc = si[i] if i < len(si) else None
            t.add([key[0] if i == 0 else "", key[1] if i == 0 else "",
                   (mc, "green+bold") if mc else "-", m["tac"][mc] if mc else "-",
                   C.op_cell(M.operator(m["plmn"])) if m and i == 0 else "-",
                   ("%d dBm" % m["rsrp"]) if (m and i == 0) else (("%.0f dBm" % n["rsrp"]) if (n and i == 0) else "-"),
                   ("%d" % m["count"]) if m and i == 0 else "-", (sc, "green+bold") if sc else "-",
                   d["ids"][sc].get("tac") if sc else "-", res if i == 0 else ""])
            out.append([C.utc_iso(), key[0], key[1], mc or "", m["tac"][mc] if mc else "",
                        m["rsrp"] if m else (n["rsrp"] if n else ""), "", "", sc or "",
                        d["ids"][sc].get("operator", "") if sc else "", (d or {}).get("status") or "", "", "", res[0]])
    t.show("Modem scans vs SDR, EARFCN %s  (modem: %s)" % (
        ", ".join(map(str, sorted(scanner.targets))),
        ", ".join("band %d x%d" % kv for kv in sorted(scanner.scans.items()))))
    return out


class GsmLoopJob(threading.Thread):
    """GSM: the modem scans all of GSM again and again until stopped; every cell seen is kept (ARFCN -> cell)."""

    def __init__(self, fd, raw):
        super().__init__(daemon=True)
        self.fd, self.raw = fd, raw
        self.cells, self.scans, self.stop = {}, 0, threading.Event()

    def run(self):
        while not self.stop.is_set():
            t0 = time.time()
            lines = M.scan(self.fd, M.RAT["gsm"], None, 300, quiet=True)
            self.scans += 1
            new = []
            for c in M.parse(lines):
                if c["rat"] != "GSM":
                    continue
                old = self.cells.get(c["freq"])
                ident = (c["cell_id"], c["tac"], c["plmn"])
                if old is None:
                    c["seen"], c["ids"] = 1, {ident: 1}
                    self.cells[c["freq"]] = c
                    new.append(c)
                    continue
                old["seen"] += 1
                if ident not in old["ids"]:
                    say("modem", C.c("!! ARFCN %d: this scan says Cell ID %d LAC %d %s, before: %s" % (
                        c["freq"], c["cell_id"], c["tac"], M.operator(c["plmn"]), ", ".join(
                            "Cell ID %d LAC %d %s" % (i[0], i[1], M.operator(i[2])) for i in old["ids"])),
                        "red+bold"), "yellow")
                old["ids"][ident] = old["ids"].get(ident, 0) + 1
                # the identity reported most often is shown; the strongest level is kept
                best = max(old["ids"], key=old["ids"].get)
                old["cell_id"], old["tac"], old["plmn"] = best
                if c["level"] > old["level"]:
                    old["level"], old["bsic"] = c["level"], c["bsic"]
            say("modem", "GSM scan %d done in %.0f s: %d new cell%s%s - %d GSM cells so far" % (
                self.scans, time.time() - t0, len(new), "" if len(new) == 1 else "s",
                (" (ARFCN %s)" % ", ".join(str(c["freq"]) for c in sorted(new, key=lambda c: c["freq"])))
                if new else "", len(self.cells)), "yellow")


def gsm_all(fd, raw, quiet):
    """Every GSM cell: modem looping all-GSM scans while the SDR scans both bands, then compared ARFCN by ARFCN."""
    C.heading("All GSM (2G) - modem and SDR start now")
    say("modem", "scanning all GSM channels again and again while the SDR scans (AT^NETSCAN=0)", "yellow")
    job = GsmLoopJob(fd, raw)
    job.start()
    rows, sdr_secs = run_sdr(None, None, [], quiet, gsm=True)
    job.stop.set()
    say("modem", "SDR finished - waiting for the modem's current scan to end...", "yellow")
    job.join(320)
    sdr = {}
    for r in rows:
        try:
            sdr[int(r["arfcn"])] = r
        except (KeyError, ValueError, TypeError):
            continue
    t = C.Table(["ARFCN", "Modem Cell ID", "LAC", "BSIC", "Operator", "RSSI", "SDR Cell ID", "SDR LAC",
                 "SDR operator", "Result"],
                align={k: "right" for k in ("ARFCN", "Modem Cell ID", "LAC", "BSIC", "RSSI", "SDR Cell ID", "SDR LAC")})
    counts = {}
    out = []
    for a in sorted(set(job.cells) | set(sdr)):
        m, r = job.cells.get(a), sdr.get(a)
        sid = int(r["cell_id"]) if r and r.get("cell_id") else None
        multi = m is not None and len(m.get("ids", {})) > 1
        if m and sid is not None and multi and any(i[0] == sid and i[1] == int(r["lac"]) for i in m["ids"]):
            res = ("same as the SDR; modem also reported %s" % ", ".join(
                "%d/%d (%dx)" % (i[0], i[1], n) for i, n in m["ids"].items() if i[0] != sid), "yellow")
        elif m and sid is not None:
            res = ("both, same", "green") if (m["cell_id"] == sid and m["tac"] == int(r["lac"])) else \
                ("DIFFERENT Cell ID / LAC", "red+bold")
        elif multi:
            res = ("modem only - %d different identities reported" % len(m["ids"]), "red+bold")
        elif m:
            res = ("modem only", "yellow")
        else:
            res = ("SDR only", "cyan")
        counts[res[0]] = counts.get(res[0], 0) + 1
        t.add([a, (m["cell_id"], "green+bold") if m else "-", m["tac"] if m else "-", m["bsic"] if m else "-",
               C.op_cell(M.operator(m["plmn"])) if m else "-", "%d dBm" % m["level"] if m else "-",
               (sid, "green+bold") if sid is not None else "-", r["lac"] if r else "-",
               C.op_cell(r.get("operator")) if r else "-", res])
        out.append([C.utc_iso(), a, m["cell_id"] if m else "", m["tac"] if m else "", m["bsic"] if m else "",
                    m["level"] if m else "", "" if sid is None else sid, r["lac"] if r else "",
                    (r or {}).get("operator", ""), res[0]])
    t.show("All GSM: modem (%d scans) %d cells, SDR %d cells (%.0f s)  -  %s" % (
        job.scans, len(job.cells), len(sdr), sdr_secs, ", ".join("%s %d" % kv for kv in sorted(counts.items()))))
    path = os.path.join(M.FIELD, "sync_check_gsm_all.csv")
    new = not os.path.exists(path)
    with open(path, "a") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["utc", "arfcn", "modem_cell_id", "modem_lac", "modem_bsic", "modem_rssi", "sdr_cell_id",
                        "sdr_lac", "sdr_operator", "result"])
        w.writerows(out)
    M.give_back(path)
    C.info("results added to %s" % path)


class ModemJob(threading.Thread):
    """Lock, camp, read the cell and its signal - printing each step as it happens."""

    def __init__(self, fd, earfcn, pci, secs, raw):
        super().__init__(daemon=True)
        self.args = (fd, earfcn, pci, secs, raw)
        self.cell, self.sig, self.secs, self.at = None, None, 0.0, None
        self.op, self.op_how = None, ""

    def run(self):
        fd, earfcn, pci, secs, raw = self.args
        t0 = time.time()
        self.at = time.strftime("%H:%M:%S")
        target = "EARFCN %d" % earfcn + (" PCI %d" % pci if pci is not None else "")
        lock_cmd = "AT^CELLLOCK=1,3,0,%d" % earfcn if pci is None else "AT^CELLLOCK=1,3,1,%d,%d" % (earfcn, pci)
        ok = ML.lock(fd, earfcn, pci, raw)
        say("modem", "locked to %s in %.1f s (radio off, %s, radio on)%s" % (
            target, time.time() - t0, lock_cmd, "" if ok else C.c(" - the modem REFUSED the lock", "red")),
            "yellow")
        last = None
        while time.time() - t0 < secs + 10 and self.cell is None:    # +10 s: the lock itself takes a few
            text = ML.ask(fd, "AT+CEREG?", 3, raw)
            self.cell = ML.camped(text)
            m = re.search(r"\+CEREG:\s*\d+\s*,\s*(\d+)", text)
            state = REG_STATE.get(int(m.group(1)), "state %s" % m.group(1)) if m else None
            if raw and state and state != last and self.cell is None:
                say("modem", "registration status: %s (%.1f s)" % (state, time.time() - t0), "yellow")
                last = state
            if self.cell is None:
                time.sleep(1)
        self.secs = time.time() - t0
        if not self.cell:
            say("modem", C.c("did not camp within %.0f s - no usable cell there for the modem" % self.secs, "red"),
                "yellow")
            return
        c = self.cell
        time.sleep(1)                                    # let the first measurement come in
        text = ML.ask(fd, "AT^HCSQ?", 3, raw)
        self.sig = signal(text)
        if not self.sig:
            text2 = ML.ask(fd, "AT+CESQ", 3, raw)
            self.sig = signal(text2)
            text += " / " + text2
        self.op, self.op_how = modem_operator(fd, c["cell_id"], raw)
        sig = signal_text(self.sig) if self.sig else "signal not reported (%s)" % " ".join(
            l.strip() for l in text.splitlines() if l.strip() and l.strip() != "OK")
        say("modem", "camped after %.1f s: %s  eNB %d  sector %d  TAC %d  %s  |  %s" % (
            self.secs, C.c("Cell ID %d" % c["cell_id"], "green+bold"), c["cell_id"] >> 8, c["cell_id"] & 255,
            c["tac"], ("%s (from %s)" % (self.op, self.op_how)) if self.op else "operator unknown", sig), "yellow")


def run_sdr(earfcn, pci, extra, quiet, gsm=False):
    """lte/decode.py (gsm: gsm/scan.py) on one target as the normal user, its output streamed live
    -> (rows from its CSV, secs)."""
    tmp = os.path.join(M.FIELD, "sync_check_tmp.csv")
    if os.path.exists(tmp):
        os.remove(tmp)
    if gsm and earfcn is None:
        what = ["--band", "all"]
        cmd = [sys.executable, "-u", os.path.join(HERE, "gsm/scan.py")] + what + ["--csv", tmp]
    elif gsm:
        what = ["--arfcn", str(earfcn), "--scan"]
        cmd = [sys.executable, "-u", os.path.join(HERE, "gsm/scan.py")] + what + ["--csv", tmp, "--dwell", "6"]
    elif isinstance(earfcn, (list, tuple)):
        what = ["--earfcn"] + [str(e) for e in earfcn]
        cmd = [sys.executable, "-u", os.path.join(HERE, "lte/decode.py")] + what + ["--csv", tmp] + extra
    else:
        what = ["--cells", "%d:%d" % (earfcn, pci), "--only"] if pci is not None else ["--earfcn", str(earfcn)]
        cmd = [sys.executable, "-u", os.path.join(HERE, "lte/decode.py")] + what + ["--csv", tmp] + extra
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        cmd = ["sudo", "-u", user, "env", "LD_LIBRARY_PATH=/usr/local/lib", "STATUS_LINES=1"] + cmd
    if "--no-pcap" not in extra and "--pcap" not in extra:
        part = os.path.join(PCAP_DIR, ".sync_part_%d_%d.pcapng" % (os.getpid(), len(PCAP_PARTS)))
        PCAP_PARTS.append(part)
        cmd += ["--pcap", part]
    t0 = time.time()
    with open(SDR_LOG, "a") as log:
        log.write("\n=== %s %s\n" % (C.utc_iso(), " ".join(what)))
        p = subprocess.Popen(cmd, env=dict(os.environ, LD_LIBRARY_PATH="/usr/local/lib", STATUS_LINES="1"),
                             stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, bufsize=1, text=True, errors="replace")
        tables = False
        stopped = False
        try:
            for line in p.stdout:
                log.write(ANSI.sub("", line))
                line = line.rstrip("\n")
                plain = ANSI.sub("", line).strip()
                # its end tables and pcap line repeat what the comparison shows: kept in the log only
                if plain.startswith(("== LTE cells decoded", "== Not decoded", "== Cell list check", "== Neighbour lists",
                                     "== GSM cells found")):
                    tables = True
                if plain.startswith("pass ") and " done" in plain:
                    tables = False                   # --loop: the next pass starts
                if (quiet or tables or not plain or plain.startswith("==") or "sync_check_tmp.csv" in plain
                        or "saved to" in plain):
                    continue
                say("SDR", line.strip(), "cyan")
        except KeyboardInterrupt:
            stopped = True
            say("SDR", "stopping - the SDR is saving its results...", "cyan")
            try:
                for line in p.stdout:
                    log.write(ANSI.sub("", line))
            except KeyboardInterrupt:
                p.kill()
        try:
            p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
    rows = []
    if os.path.exists(tmp):
        with open(tmp) as fh:
            rows = list(csv.DictReader(fh))
        os.remove(tmp)
    M.give_back(SDR_LOG)
    SDR_ROWS.extend(rows)
    if stopped:
        raise KeyboardInterrupt
    return rows, time.time() - t0


def pick_sdr(rows, pci, modem_cell):
    """The SDR row to compare: the PCI asked for, or (whole carrier) the cell matching the modem's."""
    rows = [r for r in rows if r.get("pci")]
    if pci is not None:
        mine = [r for r in rows if int(r["pci"]) == pci]
        return next((r for r in mine if r.get("cell_id")), mine[0] if mine else None)
    if modem_cell:
        return next((r for r in rows if r.get("cell_id") and int(r["cell_id"]) == modem_cell), None)
    # the modem did not camp: show the SDR's decoded cell (the strongest when several)
    dec = [r for r in rows if r.get("cell_id")]
    return dec[0] if dec else None


def compare_block(label, job, row, rows, sdr_secs):
    mc = job.cell
    sid = int(row["cell_id"]) if row and row.get("cell_id") else None
    if mc and sid:
        res = ("same Cell ID", "green+bold") if mc["cell_id"] == sid else ("DIFFERENT Cell ID", "red+bold")
    elif mc:
        res = ("only the modem decoded it", "yellow")
    elif sid:
        res = ("only the SDR decoded it", "cyan")
    else:
        res = ("neither decoded it", "red")
    t = C.Table(["", "Cell ID", "eNB", "Sector", "TAC", "Operator", "Signal", "Time"],
                align={k: "right" for k in ("Cell ID", "eNB", "Sector", "TAC", "Time")})
    if mc:
        t.add([("modem", "yellow"), (mc["cell_id"], "green+bold"), mc["cell_id"] >> 8, mc["cell_id"] & 255,
               mc["tac"], C.op_cell(job.op) if job.op else "-", signal_text(job.sig), "%.0f s" % job.secs])
    else:
        t.add([("modem", "yellow"), ("did not camp", "red"), "-", "-", "-", "-", "-", "%.0f s" % job.secs])
    if sid:
        t.add([("SDR", "cyan"), (sid, "green+bold"), row["enb"], row["sector"], row["tac"],
               C.op_cell(row.get("operator")), "%s MHz wide, %s" % (row.get("width_mhz") or "?", row.get("found_by")),
               "%.0f s" % sdr_secs])
    else:
        status = row.get("status") if row else ("not found" if rows else "no LTE cell found")
        t.add([("SDR", "cyan"), (status or "not decoded", "red"), "-", "-", "-", "-", "-", "%.0f s" % sdr_secs])
    t.show("%s  ->  %s" % (label, C.c(*res)))
    others = sorted({int(r["pci"]) for r in rows if r.get("pci") and r.get("cell_id")}
                    - ({int(row["pci"])} if row and row.get("pci") else set()))
    if others:
        C.info("  the SDR also decoded PCI %s on this carrier" % ", ".join(map(str, others)))
    return res, sid


def compare_gsm(arfcn, job, rows, sdr_secs):
    mc = job.cell
    row = next((r for r in rows if r.get("arfcn") and int(r["arfcn"]) == arfcn), None)
    sid = int(row["cell_id"]) if row and row.get("cell_id") else None
    if mc and sid is not None:
        same = mc["cell_id"] == sid and mc["tac"] == int(row["lac"])
        res = ("same Cell ID and LAC", "green+bold") if same else ("DIFFERENT Cell ID / LAC", "red+bold")
    elif mc:
        res = ("only the modem decoded it", "yellow")
    elif sid is not None:
        res = ("only the SDR decoded it", "cyan")
    else:
        res = ("neither decoded it", "red")
    t = C.Table(["", "Cell ID", "LAC", "BSIC", "Operator", "Signal", "Time"],
                align={k: "right" for k in ("Cell ID", "LAC", "BSIC", "Time")})
    if mc:
        t.add([("modem", "yellow"), (mc["cell_id"], "green+bold"), mc["tac"], mc["bsic"],
               C.op_cell(M.operator(mc["plmn"])), "RSSI %d dBm" % mc["level"], "%.0f s" % job.secs])
    else:
        t.add([("modem", "yellow"), ("not seen", "red"), "-", "-", "-", "-", "%.0f s" % job.secs])
    if sid is not None:
        t.add([("SDR", "cyan"), (sid, "green+bold"), row["lac"], "-", C.op_cell(row.get("operator")),
               "power %s" % (row.get("power") or "-"), "%.0f s" % sdr_secs])
    else:
        t.add([("SDR", "cyan"), ("not decoded", "red"), "-", "-", "-", "-", "%.0f s" % sdr_secs])
    t.show("GSM ARFCN %d  ->  %s" % (arfcn, C.c(*res)))
    return res, sid, row


def main():
    ap = argparse.ArgumentParser(description="Modem and SDR on the same cell at the same time.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--earfcn", type=int, nargs="+", help="4G: whole carriers (EARFCN)")
    ap.add_argument("--arfcn", type=int, nargs="+", help="2G: GSM channels (ARFCN)")
    ap.add_argument("--gsm-all", action="store_true", help="2G: every GSM cell, modem and SDR compared")
    ap.add_argument("--cells", nargs="+", metavar="EARFCN:PCI,PCI", help="exact cells")
    ap.add_argument("--lock", action="store_true",
                    help="lock the modem to each EARFCN and camp (older way; restarts the modem at the end)")
    ap.add_argument("--secs", type=float, default=15, help="--lock: seconds the modem may take to camp (default 15)")
    ap.add_argument("--port", help="modem AT port (default: find it)")
    ap.add_argument("--quiet-sdr", action="store_true", help="hide the SDR's own lines, show only the results")
    ap.add_argument("--raw", action="store_true", help="print the modem's AT commands and answers")
    args, extra = ap.parse_known_args()
    targets = ML.parse_targets(args, ap) if (args.earfcn or args.cells or not (args.arfcn or args.gsm_all)) else []
    if os.geteuid() != 0:
        sys.exit("Run with sudo (the modem port needs it); the SDR part runs as your normal user.")
    os.makedirs(PCAP_DIR, exist_ok=True)
    M.give_back(M.FIELD)
    M.give_back(PCAP_DIR)
    port = M.find_port(args.port)
    fd = open_port(port)
    command(fd, "ATE0", 2)
    C.info("modem on %s; SDR output also kept in %s" % (port, SDR_LOG))
    if args.lock:
        C.info("the modem has no SIM: it camps on the cell and reads it ('limited service') but does not register")
    summary = C.Table(["Target", "Time", "Modem Cell ID", "Modem signal", "Modem s", "SDR Cell ID", "SDR result",
                       "SDR s", "Result"],
                      align={k: "right" for k in ("Modem Cell ID", "Modem s", "SDR Cell ID", "SDR s")})
    lines = []
    scanner = None
    try:
        if targets and not args.lock:
            scanner = ModemScanner(fd, sorted({e for e, _p in targets}), args.raw)
            scanner.start()
            if "--loop" in extra:
                C.heading("EARFCN %s - modem scanning and SDR decoding until Ctrl-C" % ", ".join(
                    str(e) for e in sorted({e for e, _p in targets})))
                run_sdr(sorted({e for e, _p in targets}), None, extra, args.quiet_sdr)
            else:
                for earfcn, pci in targets:
                    C.heading("EARFCN %d (band %s) - SDR decoding, modem scanning" % (earfcn, M.band_of(earfcn) or "?"))
                    run_sdr(earfcn, pci, extra, args.quiet_sdr)
                # let the modem finish one scan of every band before comparing
                t_wait = time.time()
                while any(v == 0 for v in scanner.scans.values()) and time.time() - t_wait < 300:
                    C.status("  waiting for the modem's scan to finish (%.0f s)..." % (time.time() - t_wait))
                    time.sleep(1)
                C.clear_status()
        for earfcn, pci in (targets if args.lock else []):
            label = "%d" % earfcn + (":%d" % pci if pci is not None else "")
            C.heading("%s  (band %s) - modem and SDR start now" % (
                "EARFCN %d PCI %d" % (earfcn, pci) if pci is not None else "EARFCN %d" % earfcn,
                M.band_of(earfcn) or "?"))
            job = ModemJob(fd, earfcn, pci, args.secs, args.raw)
            job.start()
            rows, sdr_secs = run_sdr(earfcn, pci, extra, args.quiet_sdr)
            job.join()
            row = pick_sdr(rows, pci, job.cell["cell_id"] if job.cell else None)
            res, sid = compare_block(label, job, row, rows, sdr_secs)
            mc = job.cell["cell_id"] if job.cell else None
            s = job.sig or {}
            summary.add([label, job.at, mc or "-", "%.0f dBm" % s["rsrp"] if s.get("rsrp") is not None else "-",
                          "%.0f" % job.secs, sid or "-", (row or {}).get("status") or "-", "%.0f" % sdr_secs, res])
            lines.append([C.utc_iso(), earfcn, "" if pci is None else pci, mc or "",
                          job.cell["tac"] if job.cell else "", s.get("rsrp", ""), s.get("rsrq", ""), s.get("sinr", ""),
                          sid or "", (row or {}).get("operator", ""), (row or {}).get("status", ""),
                          "%.1f" % job.secs, "%.1f" % sdr_secs, res[0]])
        if scanner is not None and (args.arfcn or args.gsm_all):
            scanner.stop.set()
            C.info("waiting for the modem's LTE scan to end before GSM...")
            scanner.join(300)
        if targets and args.lock and (args.arfcn or args.gsm_all):
            # the LTE lock must go before scanning GSM
            C.info("removing the LTE lock before the GSM targets...")
            command(fd, "AT^CELLLOCK=0", 5)
            fd = ML.restart(fd, port)
            command(fd, "ATE0", 2)
        if args.arfcn and "--dual" in extra:
            C.info("GSM on the SDR uses one antenna (RX1)")
        for arfcn in args.arfcn or []:
            C.heading("GSM ARFCN %d - modem and SDR start now" % arfcn)
            job = GsmModemJob(fd, arfcn, args.raw)
            job.start()
            rows, sdr_secs = run_sdr(arfcn, None, [], args.quiet_sdr, gsm=True)
            job.join()
            res, sid, row = compare_gsm(arfcn, job, rows, sdr_secs)
            mc = job.cell["cell_id"] if job.cell else None
            summary.add(["2G %d" % arfcn, job.at, mc or "-", "%d dBm" % job.cell["level"] if job.cell else "-",
                         "%.0f" % job.secs, sid if sid is not None else "-", "decoded" if sid is not None else "-",
                         "%.0f" % sdr_secs, res])
            lines.append([C.utc_iso(), "GSM %d" % arfcn, "", mc or "", job.cell["tac"] if job.cell else "",
                          job.cell["level"] if job.cell else "", "", "", "" if sid is None else sid,
                          (row or {}).get("operator", ""), "decoded" if sid is not None else "", "%.1f" % job.secs,
                          "%.1f" % sdr_secs, res[0]])
        if args.gsm_all:
            gsm_all(fd, args.raw, args.quiet_sdr)
    except KeyboardInterrupt:
        print("")
        C.clear_status()
    finally:
        if scanner is not None:
            scanner.stop.set()
            if scanner.is_alive():
                C.info("waiting for the modem's current scan to end (Ctrl-C again to skip)...")
                try:
                    scanner.join(300)
                except KeyboardInterrupt:
                    pass
            lines += scan_compare(scanner, SDR_ROWS)
        if targets and args.lock:
            C.info("removing the lock and restarting the modem (back to normal)...")
            try:
                command(fd, "AT^CELLLOCK=0", 5)
                fd = ML.restart(fd, port)
                os.close(fd)
            except OSError:
                pass
    if summary.rows:
        summary.show("Modem and SDR, same cell, same time")
    new = not os.path.exists(OUT)
    with open(OUT, "a") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["utc", "earfcn", "pci", "modem_cell_id", "modem_tac", "modem_rsrp", "modem_rsrq",
                        "modem_sinr", "sdr_cell_id", "operator", "sdr_status", "modem_secs", "sdr_secs", "result"])
        w.writerows(lines)
    M.give_back(OUT)
    C.info("results added to %s" % OUT)
    join_pcaps()
    return 0


def join_pcaps():
    """All the SDR's decoded messages of this run (every target, 2G and 4G) in one pcapng file."""
    parts = [p for p in PCAP_PARTS if os.path.exists(p)]
    if not parts:
        return
    import core.pcap as pcap_out
    path = os.path.join(PCAP_DIR, "sync_check_%s.pcapng" % time.strftime("%Y%m%d_%H%M%S"))
    n = pcap_out.merge(parts, path)
    for p in parts:
        try:
            os.remove(p)
        except OSError:
            pass
    M.give_back(path)
    C.info("%d decoded message(s) from the SDR saved to %s (open with Wireshark)" % (n, path))
    if n:
        C.info("Wireshark: each packet's comment gives its UTC time, channel and cell. For clock times in the "
               "Time column: View > Time Display Format > UTC Date and Time of Day")


if __name__ == "__main__":
    sys.exit(main())

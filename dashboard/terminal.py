#!/usr/bin/env python3
"""One live screen tying the modem, the SDR decoder and the direction finder together.

It does not touch any radio - it only reads the files the three tools write, and redraws a single screen every
half second. Run it in its own terminal alongside the modem loop and the DF blade:

  terminal 1:  sudo python3 modems/calyx_scan.py --loop --pick          # discover + hand the strongest cell over
  terminal 2:  sudo python3 df/blade.py --watch-target ~/field/df_target.json --average 5   # DF follows the pick
  terminal 3:  python3 dashboard/terminal.py                              # this screen

It shows, at a glance:
  * the current handover target (the cell the modem picked for the SDR), its identity, and whether the SDR has
    decoded it yet;
  * the latest bearing and confidence the DF blade is reporting for that cell, with a clone warning if the same
    PCI is being seen from more than one direction;
  * the strongest cells the modem is hearing, and which of them the SDR has decoded.

Everything is read from ~/field (or --dir): df_target.json, df.csv, lte_cells.csv, modem_cells.csv. Missing
files just show as "-" - start the other tools and the panels fill in.
"""
import argparse
import csv
import json
import os
import sys
import time

if __name__ == "__main__":       # run as a file (python3 dashboard/terminal.py): import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import core.common as C

C_LIGHT = 299792458.0


def tail(path, n):
    """The last n lines of a text file (cheaply, from the end), or [] if it is missing."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            end = fh.tell()
            block, data = 65536, b""
            while end > 0 and data.count(b"\n") <= n:
                step = min(block, end)
                end -= step
                fh.seek(end)
                data = fh.read(step) + data
        return data.decode(errors="replace").splitlines()[-n:]
    except OSError:
        return []


def read_target(path):
    """The one handover target the modem picked, or None."""
    try:
        with open(path) as fh:
            data = json.load(fh)
        t = data.get("targets") if isinstance(data, dict) else data
        return (t or [None])[0]
    except (OSError, ValueError):
        return None


def _epoch(s):
    """An ISO 'YYYY-MM-DDTHH:MM:SS' UTC timestamp as a unix epoch, or None."""
    import calendar
    try:
        return calendar.timegm(time.strptime((s or "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


def sdr_cells(path, since=None):
    """(earfcn, pci) -> the SDR decoder's row for it (latest wins), from lte_cells.csv. With `since` (a unix
    epoch) only rows written at or after that time count, so a decode left by a PREVIOUS run is not shown as a
    current SDR decode."""
    out = {}
    if not os.path.exists(path):
        return out
    try:
        with open(path) as fh:
            for r in csv.DictReader(fh):
                try:
                    key = (int(r["earfcn"]), int(r["pci"]))
                except (KeyError, ValueError, TypeError):
                    continue
                if since is not None:
                    e = _epoch(r.get("utc"))
                    if e is None or e < since - 1:
                        continue
                out[key] = r
    except OSError:
        pass
    return out


def sdr_umts_cells(path, since=None):
    """(uarfcn, psc) -> the SDR 3G decoder's row for it (latest wins), from umts_cells.csv; `since` as sdr_cells."""
    out = {}
    if not os.path.exists(path):
        return out
    try:
        with open(path) as fh:
            for r in csv.DictReader(fh):
                try:
                    key = (int(r["uarfcn"]), int(r["psc"]))
                except (KeyError, ValueError, TypeError):
                    continue
                e = _epoch(r.get("utc"))
                if since is not None and (e is None or e < since - 1):
                    continue
                r["_t"] = e
                out[key] = r
    except OSError:
        pass
    return out


def modem_cells(path, keep_secs=120, fresh_s=None):
    """The LTE cells the modem reported -> list of dicts, strongest first. With `fresh_s` only cells the modem
    has seen in the last `fresh_s` seconds are kept, so a cell the modem is no longer hearing drops off the list
    instead of lingering. modem_cells.csv columns:
    utc,rat,freq,pci_or_bsic,plmn,tac_or_lac,cell_id,enb,sector,level_dbm,rsrq,barred."""
    rows = tail(path, 4000)
    if not rows:
        return []
    now = time.time()
    best, last_seen = {}, {}
    for line in rows:
        f = line.split(",")
        if len(f) < 10 or f[1] != "LTE":
            continue
        try:
            earfcn, pci, level = int(f[2]), int(f[3]), int(f[9])
            cid = int(f[6]) if f[6] else None
        except ValueError:
            continue
        key = (earfcn, pci)
        e = _epoch(f[0])
        if e:
            last_seen[key] = max(last_seen.get(key, 0), e)
        # the LATEST reading wins (rows are oldest first), so RSRP falls as well as rises while you move - keeping
        # the strongest-ever value froze it at its peak, which hides that you are driving away from the tower
        prev = best.get(key)
        best[key] = {"earfcn": earfcn, "pci": pci, "plmn": f[4], "level": level,
                     "cell_id": cid if cid is not None else (prev or {}).get("cell_id"),
                     "rsrq": f[10] if len(f) > 10 else ""}
    out = []
    for key, c in best.items():
        if fresh_s is None or (last_seen.get(key) and last_seen[key] >= now - fresh_s):
            ls = last_seen.get(key)
            c["seen"] = time.strftime("%H:%M:%S", time.localtime(ls)) if ls else ""
            out.append(c)
    return sorted(out, key=lambda c: -c["level"])


def modem_gsm_cells(path, fresh_s=None, rat="GSM"):
    """The 2G cells the CALYX modems reported (modem_cells.csv rows with rat GSM) -> list, latest reading per
    (ARFCN, BSIC), strongest first; with fresh_s only cells heard in the last fresh_s seconds."""
    now, out = time.time(), {}
    for line in tail(path, 4000):
        f = line.strip().split(",")
        if len(f) < 10 or f[1] != rat:
            continue
        try:
            arfcn, bsic, level = int(f[2]), int(f[3]), int(f[9])
        except ValueError:
            continue
        e = _epoch(f[0])
        if fresh_s is not None and (e is None or e < now - fresh_s):
            continue
        out[(arfcn, bsic)] = {"arfcn": arfcn, "bsic": bsic, "plmn": f[4], "lac": f[5], "cell_id": f[6] or None,
                              "level": level, "seen": time.strftime("%H:%M:%S", time.localtime(e)) if e else ""}
    return sorted(out.values(), key=lambda c: -c["level"])


def modem_umts_cells(path, fresh_s=None):
    """The 3G cells the CALYX reported (rat UMTS): same shape as modem_gsm_cells, 'arfcn' = UARFCN, 'bsic' = PSC."""
    return modem_gsm_cells(path, fresh_s, rat="UMTS")


def modem_nr_cells(path, fresh_s=None):
    """The 5G cells the Quectel reported (modem5g_cells.csv rows with rat NR) -> list, latest reading per
    (NR-ARFCN, PCI), strongest first; with fresh_s only cells heard in the last fresh_s seconds."""
    now, out = time.time(), {}
    rows = tail(path, 4000)
    for line in rows:
        f = line.strip().split(",")
        # utc,pass,rat,arfcn,mhz,band,pci,operator,plmn,tac,cell_id,rsrp,rsrq,srxlev,scs_khz,bw_rb,cellkey,scan_s
        if len(f) < 17 or f[2] != "NR":
            continue
        try:
            arfcn, pci = int(f[3]), int(f[6])
            rsrp = int(f[11]) if f[11] else None
        except ValueError:
            continue
        e = _epoch(f[0])
        if fresh_s is not None and (e is None or e < now - fresh_s):
            continue
        out[(arfcn, pci)] = {"arfcn": arfcn, "pci": pci, "mhz": f[4], "band": f[5], "operator": f[7],
                             "tac": f[9], "cell_id": f[10] or None, "rsrp": rsrp, "rsrq": f[12],
                             "seen": time.strftime("%H:%M:%S", time.localtime(e)) if e else ""}
    return sorted(out.values(), key=lambda c: -(c["rsrp"] if c["rsrp"] is not None else -999))


def latest_freq_bearing(path, label, since=None):
    """The newest frequency-mode DF reading (df/blade.py without a gate) whose target names `label`, e.g.
    'GSM ARFCN 13' or '5G NR-ARFCN 628032'. df.csv: utc,target,mhz,bearing_deg,confidence,dphi_rad."""
    for line in reversed(tail(path, 3000)):
        f = line.strip().split(",")
        if len(f) < 5 or not (f[1] == label or f[1].startswith(label + " ")):
            continue
        e = _epoch(f[0])
        if since is not None and (e is None or e < since - 1):
            return None
        try:
            return {"utc": f[0], "target": f[1], "bearing": float(f[3]), "conf": float(f[4]), "clone": False}
        except ValueError:
            continue
    return None


def latest_bearing(path, earfcn, pci, window_s=5.0):
    """The most recent DF reading for this cell from df.csv, plus a clone flag if the same PCI shows from more
    than one direction in the last window. df.csv columns: utc,target,mhz,bearing_deg,confidence,dphi_rad."""
    rows = tail(path, 3000)
    want = "EARFCN %d PCI %d" % (earfcn, pci)
    hits = []
    for line in rows:
        f = line.split(",")
        if len(f) < 5 or want not in f[1]:
            continue
        try:
            hits.append({"utc": f[0], "target": f[1], "bearing": float(f[3]), "conf": float(f[4])})
        except ValueError:
            continue
    if not hits:
        return None
    last = hits[-1]
    # clone: within the final window, the same cell tagged from more than one instance (#1, #2 ...)
    tags = {h["target"].split("PCI %d" % pci, 1)[-1].split()[0] for h in hits[-6:]
            if ("#" in h["target"].split("PCI %d" % pci, 1)[-1][:6])}
    last["clone"] = len(tags) >= 2
    return last


def dial(deg):
    width = 31
    i = max(0, min(width - 1, int(round((deg + 90) / 180.0 * (width - 1)))))
    return "[" + "-" * i + "|" + "-" * (width - 1 - i) + "]"


def operator_of(plmn):
    digits = "".join(ch for ch in (plmn or "") if ch.isdigit())
    if len(digits) >= 5:
        return C.operator(digits[:3], digits[3:]) or digits
    return digits or "-"


def draw(args):
    tgt = read_target(args.target)
    sdr = sdr_cells(args.lte_csv)
    modem = modem_cells(args.modem_csv)
    lines = []
    lines.append(C.c("  FBS field dashboard", "cyan+bold") + C.c("   %s   (Ctrl-C to quit)"
                 % time.strftime("%H:%M:%S"), "grey"))
    lines.append("")

    # ---- the current handover target + its live bearing -------------------------------------------------
    lines.append(C.c("  TARGET (modem -> SDR -> DF)", "bold"))
    if not tgt or tgt.get("earfcn") is None or tgt.get("pci") is None:
        lines.append(C.c("    no target yet - run:  sudo python3 modems/calyx_scan.py --loop --pick", "yellow"))
    else:
        earfcn, pci = tgt["earfcn"], tgt["pci"]
        op = tgt.get("operator") or "-"
        who = "EARFCN %d  PCI %d  %s" % (earfcn, pci, op)
        if tgt.get("cell_id") is not None:
            who += "  Cell ID %s" % tgt["cell_id"]
        lines.append("    " + C.c(who, "cyan"))
        row = sdr.get((earfcn, pci))
        if row:
            same = str(row.get("cell_id") or "") == str(tgt.get("cell_id") or "")
            st = row.get("status") or "decoded"
            lines.append("    SDR decode: " + C.c("%s, Cell ID %s%s" % (st, row.get("cell_id") or "-",
                         "  (matches modem)" if same else "  (DIFFERENT from modem!)"),
                         "green" if same else "yellow"))
        else:
            lines.append("    SDR decode: " + C.c("not decoded yet (run lte/decode.py on EARFCN %d, or "
                         "modems/calyx_scan.py --sdr)" % earfcn, "grey"))
        b = latest_bearing(args.df_csv, earfcn, pci)
        if not b:
            lines.append("    bearing:    " + C.c("no DF reading yet - run df/blade.py --watch-target %s"
                         % args.target, "grey"))
        else:
            col = "green" if b["conf"] > 0.6 else ("yellow" if b["conf"] > 0.3 else "grey")
            lines.append("    bearing:    " + C.c("%+6.1f deg" % b["bearing"], col + "+bold") + "  "
                         + C.c(dial(b["bearing"]), col) + "   confidence " + C.c("%.2f" % b["conf"], col)
                         + C.c("   @ %s" % b["utc"].split("T")[-1], "grey"))
            if b.get("clone"):
                lines.append("    " + C.c("** PCI %d seen from more than one direction - possible clone / "
                             "fake cell **" % pci, "red+bold"))
    lines.append("")

    # ---- what the modem is hearing ----------------------------------------------------------------------
    lines.append(C.c("  MODEM is hearing %d LTE cells (strongest first)" % len(modem), "bold"))
    if not modem:
        lines.append(C.c("    nothing yet - run:  sudo python3 modems/calyx_scan.py --loop", "grey"))
    else:
        hdr = "    %-7s %-5s %-9s %-10s %-6s %-5s %s" % ("EARFCN", "PCI", "Operator", "Cell ID", "RSRP",
                                                         "RSRQ", "SDR")
        lines.append(C.c(hdr, "grey"))
        tkey = (tgt.get("earfcn"), tgt.get("pci")) if tgt else (None, None)
        for m in modem[:args.rows]:
            row = sdr.get((m["earfcn"], m["pci"]))
            mark = C.c("decoded", "green") if row else C.c("-", "grey")
            star = C.c(">", "cyan+bold") if (m["earfcn"], m["pci"]) == tkey else " "
            line = "  %s %-7d %-5d %-9s %-10s %-6d %-5s %s" % (star, m["earfcn"], m["pci"],
                   operator_of(m["plmn"]), m["cell_id"] if m["cell_id"] is not None else "-", m["level"],
                   m["rsrq"], mark)
            lines.append(line)
    lines.append("")
    lines.append(C.c("  files: %s" % args.dir, "grey"))

    sys.stdout.write("\x1b[H\x1b[J" + "\n".join(lines) + "\n")
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser(description="Live field dashboard: modem + SDR decode + direction finding.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--dir", default=None,
                    help="folder the tools write to (default ~/field, resolved to the real user even under sudo)")
    ap.add_argument("--interval", type=float, default=0.5, help="redraw every N seconds (default 0.5)")
    ap.add_argument("--rows", type=int, default=12, help="how many modem cells to list (default 12)")
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    args.dir = os.path.expanduser(args.dir) if args.dir else C.field_dir()
    args.target = os.path.join(args.dir, "df_target.json")
    args.df_csv = os.path.join(args.dir, "df.csv")
    args.lte_csv = os.path.join(args.dir, "lte_cells.csv")
    args.modem_csv = os.path.join(args.dir, "modem_cells.csv")
    sys.stdout.write("\x1b[2J")                          # clear once on entry
    try:
        while True:
            draw(args)
            time.sleep(max(0.1, args.interval))
    except KeyboardInterrupt:
        sys.stdout.write("\n")
        return 0


if __name__ == "__main__":
    sys.exit(main())

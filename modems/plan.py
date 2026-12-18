#!/usr/bin/env python3
"""Modems follow the targets: what each modem should scan, worked out from the target list.

The dashboard writes the plan to ~/field/modem_plan.json (and sends it to the Pi when the modems run there);
calyx_scan.py and quectel_scan.py read it at the start of every pass, so a new target changes what they scan
without restarting them.

  build(targets)  -> {"calyx": {"jobs": [[rat, band], ...], "what": [...]} or None,
                      "quectel": {"rat": "lte" | "nr" | "both", "nr_bands": "78:28" or None, "what": [...]} or None,
                      "full_every": N, "n_targets": n}
  read(path)      -> the plan, or None (no file / unreadable / switched off)
  calyx_jobs(plan, npass)   -> [(rat, band)] for this pass, or None = use the modem's own role
  quectel_pass(plan, npass) -> (rat, nr_bands, lte_bands) for this pass, or None = use the modem's own role

What each modem can do:
  Calyx ALA440   2G / 3G / 4G. 4G can be limited to one band (AT^NETSCAN=2,<band>), which is much quicker.
                 2G cannot: this firmware refuses a band for 2G (error 50), so a 2G target scans all of 2G.
                 3G is always scanned whole.
  Quectel RG255C 4G / 5G. Both its 5G and its 4G band lists can be set (stored in the modem, put back after).

A 4G target puts BOTH modems on 4G (the Calyx on the target's band). A target with no channel scans that whole
technology. A target with no technology does not change the plan. Every `full_every`-th pass each modem does
its usual scan instead, so cells that are not targets are still found.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file: import from the repository folder
    sys.path[0] = HERE
from core.cell_freq import nr_arfcn_to_mhz, nr_band_of_mhz   # noqa: E402

FULL_EVERY = 6
# LTE bands by downlink EARFCN range (same table as calyx_scan.py)
LTE_BANDS = [(1, 0, 599), (3, 1200, 1949), (7, 2750, 3449), (8, 3450, 3799), (20, 6150, 6449), (28, 9210, 9659),
             (32, 9920, 10359), (38, 37750, 38249), (40, 38650, 39649)]
TECH_NAME = {"GSM": "2G", "UMTS": "3G", "LTE": "4G", "NR": "5G"}


def lte_band(earfcn):
    try:
        e = int(earfcn)
    except (TypeError, ValueError):
        return None
    return next((b for b, lo, hi in LTE_BANDS if lo <= e <= hi), None)


def nr_band(arfcn):
    try:
        name = nr_band_of_mhz(nr_arfcn_to_mhz(int(arfcn)))
    except (TypeError, ValueError):
        return None
    return int(name[1:]) if name else None


GSM_1800 = 2    # AT^NETSCAN=0,2 = 2G 1800 MHz; the plain 2G scan (no band) only gives 900 (band_probe.py, 18 Dec)


def gsm_jobs(arfcn):
    """The Calyx 2G scans that cover this ARFCN: 1800 MHz (512-885) its own scan, 900 the plain one, unknown both."""
    if arfcn is None:
        return [None, GSM_1800]
    return [GSM_1800] if 512 <= int(arfcn) <= 885 else [None]


def build(targets, full_every=FULL_EVERY):
    """The plan for both modems from the target list (see the top of this file)."""
    gsm, umts = set(), False      # gsm: 2G scans needed, None = the plain scan (900), 2 = 1800
    lte = set()              # LTE bands; None in it = a 4G target without a known band (scan all of 4G)
    nr = set()               # 5G bands; None = all
    for t in targets or []:
        tech = (t.get("tech") or "").upper()
        ch = t.get("chan")
        if tech == "GSM":
            gsm |= set(gsm_jobs(ch))
        elif tech == "UMTS":
            umts = True
        elif tech == "LTE":
            lte.add(lte_band(ch) if ch is not None else None)
        elif tech == "NR":
            nr.add(nr_band(ch) if ch is not None else None)
    plan = {"t": time.time(), "full_every": int(full_every), "n_targets": len(targets or []),
            "calyx": None, "quectel": None}
    jobs, what = [], []
    for b in sorted(gsm, key=lambda x: -1 if x is None else x):
        jobs.append(["gsm", b])
        what.append("2G 1800" if b == GSM_1800 else "2G 900")
    if umts:
        jobs.append(["umts", None])
        what.append("3G (all of 3G)")
    if lte:
        if None in lte:
            jobs.append(["lte", None])
            what.append("4G all bands")
        else:
            for b in sorted(lte):
                jobs.append(["lte", b])
            what.append("4G band %s" % ", ".join(str(b) for b in sorted(lte)))
    if jobs:
        plan["calyx"] = {"jobs": jobs, "what": what}
    if lte or nr:
        rat = "both" if (lte and nr) else ("lte" if lte else "nr")
        bands = None if (not nr or None in nr) else ":".join(str(b) for b in sorted(nr))
        lbands = None if (not lte or None in lte) else ":".join(str(b) for b in sorted(lte))
        q_what = []
        if nr:
            q_what.append("5G " + ("band n" + ", n".join(bands.split(":")) if bands else "all bands"))
        if lte:
            q_what.append("4G " + ("band " + ", ".join(lbands.split(":")) if lbands else "all bands"))
        plan["quectel"] = {"rat": rat, "nr_bands": bands, "lte_bands": lbands, "what": q_what}
    return plan


def same(a, b):
    """Two plans ask for the same scans (the time stamp aside)."""
    def strip(p):
        return {k: v for k, v in (p or {}).items() if k != "t"}
    return strip(a) == strip(b)


def read(path):
    try:
        with open(path) as fh:
            p = json.load(fh)
    except (OSError, ValueError):
        return None
    return p if isinstance(p, dict) and not p.get("off") else None


def write(path, plan):
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(tmp, "w") as fh:
        json.dump(plan, fh, indent=1)
    os.replace(tmp, path)


def _full_pass(plan, npass):
    n = int((plan or {}).get("full_every") or 0)
    return n > 0 and npass % n == 0


def calyx_jobs(plan, npass):
    c = (plan or {}).get("calyx")
    if not c or not c.get("jobs") or _full_pass(plan, npass):
        return None
    return [(r, b) for r, b in c["jobs"]]


def quectel_pass(plan, npass):
    q = (plan or {}).get("quectel")
    if not q or _full_pass(plan, npass):
        return None
    return q.get("rat") or "both", q.get("nr_bands"), q.get("lte_bands")


def covers(t):
    """Which modem scans look for this target (text for the Targets page)."""
    tech = (t.get("tech") or "").upper()
    ch = t.get("chan")
    if tech == "GSM":
        return "Calyx: " + " + ".join("2G 1800" if b == GSM_1800 else "2G 900" for b in gsm_jobs(ch))
    if tech == "UMTS":
        return "Calyx: all of 3G"
    if tech == "LTE":
        b = lte_band(ch) if ch is not None else None
        return ("Calyx: 4G band %s + Quectel: 4G band %s" % (b, b)) if b else "Calyx: all of 4G + Quectel: all of 4G"
    if tech == "NR":
        b = nr_band(ch) if ch is not None else None
        return "Quectel: 5G " + ("band n%s" % b if b else "all bands")
    return "the usual scans (no 2G / 3G / 4G / 5G given)"


def describe(plan):
    """One line per modem for the dashboard and the modem output."""
    out = {}
    for k in ("calyx", "quectel"):
        x = (plan or {}).get(k)
        out[k] = "; ".join(x.get("what") or []) if x else ""
    return out


if __name__ == "__main__":
    print(json.dumps(build(json.load(sys.stdin)), indent=1))

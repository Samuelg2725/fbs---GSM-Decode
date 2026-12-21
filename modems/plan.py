#!/usr/bin/env python3
"""Modems follow the targets: what each modem should scan, worked out from the target list.

The dashboard writes the plan to ~/field/modem_plan.json (and sends it to the Pi when the modems run there);
calyx_scan.py and quectel_scan.py read it at the start of every pass, so a new target changes what they scan
without restarting them.

  build(targets, calyxes=("calyx1",), quectel=True)
                  -> {"calyx": {"jobs": [[rat, band], ...], "what": [...], "slots": {"calyx1": [[rat, band]], ...}}
                               or None,
                      "quectel": {"rat": "lte" | "nr" | "both", "nr_bands": "78:28" or None, "what": [...]} or None,
                      "lte_on": "calyx" | "quectel" | "both", "full_every": N, "n_targets": n}
  read(path)      -> the plan, or None (no file / unreadable / switched off)
  calyx_jobs(plan, npass, slot) -> [(rat, band)] for this pass and this Calyx, or None = its own role
  quectel_pass(plan, npass) -> (rat, nr_bands, lte_bands) for this pass, or None = use the modem's own role

What each modem can do:
  Calyx ALA440   2G / 3G / 4G. 4G can be limited to one band (AT^NETSCAN=2,<band>), which is much quicker.
                 2G cannot: this firmware refuses a band for 2G (error 50), so a 2G target scans all of 2G.
                 3G is always scanned whole.
  Quectel RG255C 4G / 5G. Both its 5G and its 4G band lists can be set (stored in the modem, put back after).

Splitting the work (so the modems do not all scan the same thing):
  * 2G and 3G targets: only a Calyx can; 5G targets: only the Quectel can.
  * 4G targets (both can) go to the side with less else to do: the Calyx when the Quectel is busy with 5G and
    the Calyx has no 2G / 3G; the Quectel when the Calyx is busy with 2G / 3G (one Quectel sweep covers 4G + 5G).
    With only 4G targets both look (quicker to spot); with both sides busy, the Quectel takes 4G - plus a Calyx
    that has nothing else (a second Calyx).
  * With two Calyx in use their jobs are shared out (longest first, to the one with less to do).
A target with no channel scans that whole technology. A target with no technology does not change the plan.
With targets the modems scan ONLY what the targets need (quickest). `full_every` = N > 0 makes every N-th pass the
modem's usual full scan as well (Targets page setting, default 0 = never).
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file: import from the repository folder
    sys.path[0] = HERE
from core.cell_freq import nr_arfcn_to_mhz, nr_band_of_mhz   # noqa: E402

FULL_EVERY = 0     # 0 = never a usual full pass while following targets (Targets page can set N)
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


def target_band(t):
    """The band a target names: its own "band" field, else worked out from its channel (None = not known)."""
    tech, ch, b = (t.get("tech") or "").upper(), t.get("chan"), t.get("band")
    if ch is not None:
        return {"LTE": lte_band, "NR": nr_band}.get(tech, lambda c: None)(ch) if tech != "GSM" else (
            1800 if 512 <= int(ch) <= 885 else 900)
    return b


def _gsm_for(t):
    """The Calyx 2G scans for a 2G target: from its channel, or its band (900 / 1800), else both."""
    if t.get("chan") is None and t.get("band") in (900, 1800):
        return [GSM_1800] if t["band"] == 1800 else [None]
    return gsm_jobs(t.get("chan"))


COST_S = {"gsm": 45, "umts": 60, "lte": 15}     # rough seconds for one Calyx scan of each kind (for sharing out)


def build(targets, full_every=FULL_EVERY, calyxes=("calyx1",), quectel=True):
    """The plan for the modems from the target list (see the top of this file). calyxes = the Calyx slots in use,
    quectel = the Quectel is in use."""
    calyxes = list(calyxes or [])
    gsm, umts = set(), False      # gsm: 2G scans needed, None = the plain scan (900), 2 = 1800
    lte = set()              # LTE bands; None in it = a 4G target without a known band (scan all of 4G)
    nr = set()               # 5G bands; None = all
    for t in targets or []:
        tech = (t.get("tech") or "").upper()
        ch = t.get("chan")
        if tech == "GSM":
            gsm |= set(_gsm_for(t))
        elif tech == "UMTS":
            umts = True
        elif tech == "LTE":
            lte.add(lte_band(ch) if ch is not None else t.get("band"))
        elif tech == "NR":
            nr.add(nr_band(ch) if ch is not None else t.get("band"))
    plan = {"t": time.time(), "full_every": int(full_every), "n_targets": len(targets or []),
            "calyx": None, "quectel": None, "lte_on": None}
    cal_work, q_work = bool(gsm or umts), bool(nr)
    lte_cal = lte_q = False
    if lte:
        if not calyxes:
            lte_q = True
        elif not quectel or (q_work and not cal_work):
            lte_cal = True
        elif cal_work and not q_work:
            lte_q = True
        elif not cal_work and not q_work:
            lte_cal = lte_q = True                       # only 4G targets: both look
        else:
            lte_q = True                                 # both busy: one Quectel sweep covers 4G + 5G ..
            lte_cal = len(calyxes) > len(gsm) + umts     # .. and a Calyx with nothing else to do helps
    plan["lte_on"] = "both" if (lte_cal and lte_q) else ("calyx" if lte_cal else ("quectel" if lte_q else None))
    jobs, what = [], []
    for b in sorted(gsm, key=lambda x: -1 if x is None else x):
        jobs.append(["gsm", b])
        what.append("2G 1800" if b == GSM_1800 else "2G 900")
    if umts:
        jobs.append(["umts", None])
        what.append("3G (all of 3G)")
    if lte_cal:
        if None in lte:
            jobs.append(["lte", None])
            what.append("4G all bands")
        else:
            for b in sorted(lte):
                jobs.append(["lte", b])
            what.append("4G band %s" % ", ".join(str(b) for b in sorted(lte)))
    if jobs:
        plan["calyx"] = {"jobs": jobs, "what": what, "slots": _share(jobs, calyxes)}
    qlte = lte if lte_q else set()
    if (qlte or nr) and quectel:
        lte = qlte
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


def _share(jobs, calyxes):
    """Two or more Calyx: each gets part of the jobs (longest first, to the one with least to do). The 4G
    band jobs of a 4G-only plan are short, so with two Calyx both still do all of them (quicker to spot)."""
    if len(calyxes) < 2:
        return {c: jobs for c in calyxes}
    if all(r == "lte" for r, _b in jobs):
        return {c: jobs for c in calyxes}
    out, load = {c: [] for c in calyxes}, {c: 0 for c in calyxes}
    for j in sorted(jobs, key=lambda j: -COST_S.get(j[0], 30)):
        c = min(calyxes, key=lambda c: (load[c], calyxes.index(c)))
        out[c].append(j)
        load[c] += COST_S.get(j[0], 30)
    for c in calyxes:                                     # keep the original order within each Calyx
        out[c] = [j for j in jobs if j in out[c]]
    return out


def job_text(r, b):
    return {"gsm": "2G 1800" if b == GSM_1800 else "2G 900", "umts": "3G"}.get(r) or (
        "4G band %s" % b if b else "4G all bands")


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


def calyx_jobs(plan, npass, slot=None):
    c = (plan or {}).get("calyx")
    if not c or not c.get("jobs") or _full_pass(plan, npass):
        return None
    jobs = c["jobs"]
    if slot and isinstance(c.get("slots"), dict) and slot in c["slots"]:
        jobs = c["slots"][slot]                       # this Calyx's share; none = its usual scan
    return [(r, b) for r, b in jobs] or None


def quectel_pass(plan, npass):
    q = (plan or {}).get("quectel")
    if not q or _full_pass(plan, npass):
        return None
    return q.get("rat") or "both", q.get("nr_bands"), q.get("lte_bands")


def _calyx_names(plan, jobs):
    """Which Calyx do these jobs: 'Calyx' with one, 'Calyx 1' / 'Calyx 2' when the work is shared out."""
    sl = ((plan or {}).get("calyx") or {}).get("slots") or {}
    if len(sl) < 2:
        return "Calyx"
    who = [s for s, js in sl.items() if any(list(j) in [list(x) for x in js] for j in jobs)]
    return " + ".join("Calyx %s" % s[-1] for s in sorted(who)) or "Calyx"


def covers(t, plan=None):
    """Which modem scans look for this target (text for the Targets page). With the plan: the modem(s) the work
    was given to."""
    tech = (t.get("tech") or "").upper()
    ch = t.get("chan")
    if tech == "GSM":
        js = [["gsm", b] for b in _gsm_for(t)]
        return "%s: %s" % (_calyx_names(plan, js), " + ".join(job_text(*j) for j in js))
    if tech == "UMTS":
        return "%s: all of 3G" % _calyx_names(plan, [["umts", None]])
    if tech == "LTE":
        b = lte_band(ch) if ch is not None else t.get("band")
        on = (plan or {}).get("lte_on") or "both"
        what = ("4G band %s" % b) if b else "all of 4G"
        parts = []
        if on in ("calyx", "both"):
            parts.append("%s: %s" % (_calyx_names(plan, [["lte", b]]), what))
        if on in ("quectel", "both"):
            parts.append("Quectel: %s" % what)
        return " + ".join(parts)
    if tech == "NR":
        b = nr_band(ch) if ch is not None else t.get("band")
        return "Quectel: 5G " + ("band n%s" % b if b else "all bands")
    return "the usual scans (no 2G / 3G / 4G / 5G given)"


def describe(plan):
    """One line per modem for the dashboard and the modem output."""
    out = {}
    for k in ("calyx", "quectel"):
        x = (plan or {}).get(k)
        out[k] = "; ".join(x.get("what") or []) if x else ""
    sl = ((plan or {}).get("calyx") or {}).get("slots") or {}
    if len(sl) > 1:                                      # shared out between two Calyx
        out["calyx"] = " | ".join("Calyx %s: %s" % (s[-1], ", ".join(job_text(*j) for j in js) or "usual scan")
                                  for s, js in sorted(sl.items()))
    return out


if __name__ == "__main__":
    print(json.dumps(build(json.load(sys.stdin)), indent=1))

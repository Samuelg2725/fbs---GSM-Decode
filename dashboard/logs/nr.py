"""5G: one row per SSB frequency from the 5G scan log; the 5G tracker's cycles."""
import re

import dashboard.terminal as DB
from dashboard.logs.common import _RE_PASS, _finish, _log_table, _running_or_recent, _this_run
from dashboard.logs.lte import _RE_STARTED
from dashboard.logs.results import _RE_RX
from dashboard.recording import _ANSI
from dashboard.tools import TOOLBYK


# ---- 5G NR: one row per recording (SSB) frequency ----
_RE_NR_BAND = re.compile(r"5G\s+(n\d+)\b")      # the band heading "5G n78 ..."; not "no 5G cell"

_RE_NR_MIBCK = re.compile(r"timing:\s*([\d.]+) MHz\s+MIB-check ([\d.]+) ms for (\d+) cell")

_RE_NR_SIB = re.compile(r"timing:\s*PCI (\d+)\s+SIB1 decode ([\d.]+) ms\s*->\s*(.+?)\s*$")

_RE_NR_CELL = re.compile(r"PCI (\d+)\s+([\d.]+) MHz.*?decoded\s+NCI (\d+)\s+TAC (\S+)\s+(\S+)\s+(\d+)-(\d+)")

_RE_NR_NO = re.compile(r"([\d.]+) MHz:\s*(no 5G cell|(\d+) sync peaks?, no MIB)")



def _nr_attempts(sup):
    ok, path = _running_or_recent(sup, "nr")
    if not ok:
        return None
    cur_pass, band, atts, cur = [0], [""], [], [None]

    def close():
        # One row per decoded 5G cell. A single SSB frequency can carry several cells (different PCIs), each
        # keyed by (PCI, NCI); a PCI that got MIB but no SIB1 is a partial row; otherwise one summary row.
        c = cur[0]
        if not c:
            return
        base = {"loop": c["loop"], "started": c["started"], "fc": c["fc"], "band": c["band"],
                "mib_ms": c["mib_ms"]}

        def mkrow(**kw):
            r = dict(base, pci="", result="", cat="empty", nci="", tac="", operator="", rx="", sib_ms="")
            r.update(kw)
            atts.append(r)

        cells = list(c["cells"].values())
        if cells:
            for d in cells:
                mkrow(pci=d["pci"], result=d["label"], cat=d["cat"], nci=d.get("nci", ""), tac=d.get("tac", ""),
                      operator=d.get("operator", ""), rx=d.get("rx", ""), sib_ms=d.get("sib_ms", ""))
        else:
            mkrow(result=c["result"], cat=c["cat"])
        cur[0] = None

    def at_for(fc):
        if cur[0] and cur[0]["fc"] == fc:
            return cur[0]
        close()
        cur[0] = {"loop": cur_pass[0] or 1, "started": "", "fc": fc, "band": band[0], "mib_ms": "",
                  "cat": "empty", "result": "no 5G cell", "cells": {}, "sib_ms": {}, "full": set()}
        return cur[0]

    for line in _this_run(DB.tail(path, 1500)):
        line = _ANSI.sub("", line)
        mp = _RE_PASS.search(line)
        if mp:
            cur_pass[0] = int(mp.group(1))
        mb = _RE_NR_BAND.search(line)
        if mb:
            band[0] = mb.group(1)
        mm = _RE_NR_MIBCK.search(line)
        if mm:
            a = at_for(mm.group(1))
            a["mib_ms"] = round(float(mm.group(2)))
            a["cat"], a["result"] = "part", "MIB (%s cell)" % mm.group(3)
            st = _RE_STARTED.search(line)
            if st:
                a["started"] = st.group(1)
            continue
        mc = _RE_NR_CELL.search(line)                       # a fully decoded cell (printed before its SIB1 timing)
        if mc:
            a = at_for("%.1f" % float(mc.group(2)))
            pci, nci = int(mc.group(1)), mc.group(3)
            mr = _RE_RX.search(line)
            a["full"].add(pci)
            a["cells"].pop("m%d" % pci, None)
            a["cells"]["f%d_%s" % (pci, nci)] = {
                "pci": pci, "cat": "ok", "label": "MIB+SIB1", "nci": nci, "tac": mc.group(4),
                "operator": "%s %s-%s" % (mc.group(5), mc.group(6), mc.group(7)),
                "rx": ("%s/%s" % (mr.group(1), mr.group(2))) if mr else "", "sib_ms": a["sib_ms"].get(pci, "")}
            continue
        ms = _RE_NR_SIB.search(line)
        if ms and cur[0]:
            a = cur[0]
            pci, sib_ms, got = int(ms.group(1)), round(float(ms.group(2))), ms.group(3)
            a["sib_ms"][pci] = sib_ms
            key = next((k for k in a["cells"] if k.startswith("f%d_" % pci)), None)
            if key:
                a["cells"][key]["sib_ms"] = sib_ms         # attach timing to the cell decoded just above
            elif pci not in a["full"]:                      # MIB decoded but SIB1 did not: a partial cell
                a["cells"]["m%d" % pci] = {"pci": pci, "cat": "part", "label": "MIB (no SIB1)", "sib_ms": sib_ms}
            continue
        mn = _RE_NR_NO.search(line)
        if mn:
            a = at_for(mn.group(1))
            st = _RE_STARTED.search(line)
            if st:
                a["started"] = st.group(1)
            if not a["cells"]:
                if mn.group(3):
                    a["cat"], a["result"] = "none", "%s peaks, no MIB" % mn.group(3)
                else:
                    a["cat"], a["result"] = "empty", "no 5G cell"
    close()
    cols = [("Loop", "loop"), ("Started", "started"), ("SSB MHz", "fc"), ("Band", "band"), ("PCI", "pci"),
            ("Result", "result"), ("NCI", "nci"), ("TAC", "tac"), ("Operator", "operator"), ("RX1/RX2", "rx"),
            ("MIB-check ms", "mib_ms"), ("SIB1 ms", "sib_ms")]
    return _finish(atts, cols, TOOLBYK["nr"]["label"])



_RE_NTRK_HEAD = re.compile(r"5G tracking\s+NR-ARFCN (\d+)\s+([\d.]+) MHz")

_RE_NTRK_HEADM = re.compile(r"5G tracking\s+\d+ carriers: NR-ARFCN ([\d ]+)")

_RE_NTRK_CYC = re.compile(r"^(\d\d:\d\d:\d\d)\S*\s+N(\d+)\s+#(\d+)\s+([\d.]+)s\s+gain\s+(\S+)\s+(quick check|full decode)\s+(.*?)\s*(?:\((?:full decode ([\d.]+)s|record ([\d.]+)s, check ([\d.]+)s)\))?\s*$")



def _nr_track_parse(sup):
    ok, path = _running_or_recent(sup, "nr_track")
    if not ok:
        return None
    carriers, by, log, cur, visits = [], {}, [], [None], {}
    for line in _this_run(DB.tail(path, 3000)):
        line = _ANSI.sub("", line)
        m = _RE_NTRK_HEAD.search(line)
        if m:
            carriers = [m.group(1)]
            continue
        m = _RE_NTRK_HEADM.search(line)
        if m:
            carriers = m.group(1).split()
            continue
        m = _RE_NTRK_CYC.search(line)
        if m:
            a_ = m.group(2)
            cur[0] = a_
            visits[a_] = max(visits.get(a_, 0), int(m.group(3)))
            heard = re.findall(r"PCI (\d+) (.*?) \[([^\]]+)\]", m.group(7))
            for pci, lab, info in heard:
                k = (a_, int(pci))
                r = by.setdefault(k, {"arfcn": a_, "pci": int(pci), "result": "", "beams": "", "snr": "", "seen": 0,
                                      "cat": "part", "dec_s": "", "chk_s": ""})
                r["seen"] += 1
                if m.group(6) == "full decode":
                    r["dec_s"] = m.group(4)
                else:
                    r["chk_s"] = m.group(4)
                if lab.startswith("NCI"):
                    r["result"], r["cat"] = lab, "ok"
                elif not r["result"].startswith("NCI"):
                    r["result"] = lab
                mb = re.search(r"(\d+) beams", info)
                ms = re.search(r"SNR ([\d.-]+)", info)
                if mb:
                    r["beams"] = mb.group(1)
                if ms:
                    r["snr"] = ms.group(1)
            log.append({"t": m.group(1), "arfcn": a_, "cycle": m.group(3), "secs": m.group(4), "gain": m.group(5),
                        "how": m.group(6), "cells": ", ".join("%s [%s]" % (p, i) for p, _l, i in heard) or "none heard",
                        "rec_s": m.group(9) or "", "chk_s": m.group(10) or "", "dec_s": m.group(8) or "",
                        "cat": "ok" if heard else "empty"})
            continue
    return carriers, by, log, visits



def _nr_track_attempts(sup):
    p = _nr_track_parse(sup)
    if not p or not (p[1] or p[0]):
        return None
    carriers, by, _log, visits = p
    atts = []
    for k in sorted(by):
        r = by[k]
        r["mhz"] = "%.2f" % _nr_mhz(r["arfcn"])
        r["heard"] = "%d/%d" % (r["seen"], visits.get(r["arfcn"], 0))
        atts.append(r)
    if not atts:
        atts = [{"arfcn": " + ".join(carriers), "cat": "empty", "result": "nothing heard yet"}]
    label = "%s  (NR-ARFCN %s, %s visits)" % (TOOLBYK["nr_track"]["label"], " + ".join(carriers) or "?",
                                             " + ".join(str(visits.get(c, 0)) for c in carriers) or "0")
    cols = [("NR-ARFCN", "arfcn"), ("MHz", "mhz"), ("PCI", "pci"), ("Result", "result"), ("Beams", "beams"),
            ("SNR", "snr"), ("Heard", "heard"), ("Decode s", "dec_s"), ("Still-there check s", "chk_s")]
    return _finish(atts[::-1], cols, label)



def _nr_mhz(arfcn):
    try:
        import df.blade as D
        return D.nr_arfcn_to_mhz(int(arfcn))
    except Exception:                                       # noqa: BLE001
        return 0.0



def _nr_track_log(sup):
    p = _nr_track_parse(sup)
    if not p or not p[2]:
        return None
    cols = [("Time", "t"), ("NR-ARFCN", "arfcn"), ("Cycle", "cycle"), ("Total s", "secs"), ("Record s", "rec_s"),
            ("Check s", "chk_s"), ("Decode s", "dec_s"), ("Gain", "gain"), ("How", "how"),
            ("Cells heard [beams, SNR]", "cells")]
    return _log_table(p[2], cols, "5G track - every cycle (newest first)")

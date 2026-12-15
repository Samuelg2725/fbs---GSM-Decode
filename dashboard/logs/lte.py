"""4G: one row per EARFCN from the LTE scan log; the LTE tracker's cells and cycles."""
import re

import dashboard.terminal as DB
from dashboard.logs.common import _RE_PASS, _cat_of, _finish, _log_table, _running_or_recent, _this_run
from dashboard.logs.results import _RE_RX
from dashboard.recording import _ANSI
from dashboard.tools import TOOLBYK


# ---- LTE 4G: one row per EARFCN carrier ----
_RE_CAR = re.compile(r"==\s*([\d.]+)\s*MHz\s+EARFCN\s+(\d+)\s+band\s+(\S+)")

_RE_AUTOGAIN = re.compile(r"auto gain:\s*(?:RX1 )?(\d+)\s*->\s*(\d+)\s*dB")

_RE_RXGAIN = re.compile(r"RX1 level.*\bgain (\d+)")

_RE_RXLEVEL = re.compile(r"RX[12] level\s+([-\d.]+)\s*dBFS")   # received carrier power (rises as you near a tower)

_RE_FOUND = re.compile(r"PCI (\d+)\s*\(strength ([\d.]+)")

_RE_TIMING = re.compile(r"timing:\s*PCI (\d+)\s+decode\s+([\d.]+)\s*ms\s*->\s*(.+?)\s*$")

_RE_DECODED = re.compile(r"PCI (\d+)\s+(?:decoded|still on air)\s+Cell ID (\d+)"
                         r"(?: \(eNB (\d+), sector (\d+)\))?(?:\s+TAC (\d+))?\s+(.+?)\s+(\d{3})-(\d{2,3})\b")

_RE_CARDONE = re.compile(r"carrier done in ([\d.]+)\s*s")

_RE_STARTED = re.compile(r"started (\d{2}:\d{2}:\d{2})")



def _lte_attempts(sup):
    ok, path = _running_or_recent(sup, "lte")
    if not ok:
        return None
    cur_pass, atts, cur = [0], [], [None]

    def close():
        # One row per genuinely decoded cell. A carrier can decode several cells: different PCIs, or even a
        # second cell on the SAME PCI (interference cancellation), so cells are keyed by (PCI, Cell ID) and a
        # MIB-only partial by (PCI, "mib"). A PCI the cell search HEARD but could not decode gets a "nothing"
        # row; PCIs the decoder only tried on a hunch (same sync-group) and heard nothing are not shown.
        c = cur[0]
        if not c:
            return
        gain = c["gain"]
        if c["gain_from"] and gain and c["gain_from"] != gain:
            gain = "%s (%s→%s)" % (gain, c["gain_from"], gain)
        level = c["level"]
        base = {"loop": c["loop"], "started": c["started"], "mhz": c["mhz"], "earfcn": c["earfcn"],
                "band": c["band"], "gain": gain, "took": c["took"], "level": level}

        def mkrow(**kw):
            r = dict(base, pci="", result="", cat="empty", cell_id="", operator="",
                     enb="", sector="", tac="", rx="", decode_ms="", strength="")
            r.update(kw)
            atts.append(r)

        cells = list(c["cells"].values())
        decoded_pcis = {d["pci"] for d in cells}
        undecoded = [p for p in c["heard"] if p not in decoded_pcis]   # heard but no MIB/SIB1
        if cells or undecoded:
            for d in cells:
                mkrow(pci=d["pci"], result=d["label"], cat=d["cat"], cell_id=d.get("cell_id", ""),
                      operator=d.get("operator", ""), enb=d.get("enb", ""), sector=d.get("sector", ""),
                      tac=d.get("tac", ""), rx=d.get("rx", ""), decode_ms=d.get("ms", ""),
                      strength=c["strength"].get(d["pci"], ""))
            for p in undecoded:
                mkrow(pci=p, result="nothing", cat="none", decode_ms=c["attempt_ms"].get(p, ""),
                      strength=c["strength"].get(p, ""))
        else:
            mkrow(pci="-", result="no cell", cat="empty")
        cur[0] = None

    for line in _this_run(DB.tail(path, 1200)):
        line = _ANSI.sub("", line)
        mp = _RE_PASS.search(line)
        if mp:
            cur_pass[0] = int(mp.group(1))
        mc = _RE_CAR.search(line)
        if mc:
            close()
            mst = _RE_STARTED.search(line)
            cur[0] = {"loop": cur_pass[0] or 1, "started": mst.group(1) if mst else "", "mhz": mc.group(1),
                      "earfcn": mc.group(2), "band": mc.group(3), "gain": "", "gain_from": "", "took": "",
                      "heard": [], "cells": {}, "last_ms": {}, "attempt_ms": {}, "full": set(),
                      "level": "", "strength": {}}
            continue
        c = cur[0]
        if not c:
            continue
        mcd = _RE_CARDONE.search(line)
        if mcd:
            c["took"] = round(float(mcd.group(1)), 1)        # wall-clock seconds this carrier took, end to end
        g = _RE_AUTOGAIN.search(line)
        if g:
            c["gain_from"], c["gain"] = g.group(1), g.group(2)
        elif _RE_RXGAIN.search(line):
            c["gain"] = _RE_RXGAIN.search(line).group(1)
        ml = _RE_RXLEVEL.search(line)                        # strongest antenna level this carrier (received power)
        if ml:
            lv = float(ml.group(1))
            if c["level"] == "" or lv > float(c["level"]):
                c["level"] = "%.0f" % lv
        for pci, strength in _RE_FOUND.findall(line):      # PCIs the cell search actually heard, with sync strength
            if int(pci) not in c["heard"]:
                c["heard"].append(int(pci))
            c["strength"][int(pci)] = ("%.0f" % float(strength)) if strength else ""
        mt = _RE_TIMING.search(line)
        if mt:
            pci, ms = int(mt.group(1)), round(float(mt.group(2)))
            cat, label = _cat_of(mt.group(3))
            c["last_ms"][pci] = ms
            c["attempt_ms"][pci] = ms
            if cat == "part" and pci not in c["full"]:      # MIB only, no Cell ID (kept unless a full decode lands)
                c["cells"]["m%d" % pci] = {"pci": pci, "cat": "part", "label": "MIB only", "ms": ms}
        md = _RE_DECODED.search(line)
        if md:
            pci, cell_id = int(md.group(1)), md.group(2)
            mr = _RE_RX.search(line)
            c["full"].add(pci)
            c["cells"].pop("m%d" % pci, None)               # a full decode supersedes a MIB-only row for this PCI
            c["cells"]["f%d_%s" % (pci, cell_id)] = {
                "pci": pci, "cat": "ok", "label": "MIB+SIB1", "cell_id": cell_id,
                "enb": md.group(3) or "", "sector": md.group(4) or "", "tac": md.group(5) or "",
                "operator": "%s %s-%s" % (md.group(6).strip(), md.group(7), md.group(8)),
                "ms": c["last_ms"].get(pci, ""), "rx": ("%s/%s" % (mr.group(1), mr.group(2))) if mr else ""}
    close()
    cols = [("Loop", "loop"), ("Started", "started"), ("MHz", "mhz"), ("EARFCN", "earfcn"), ("Band", "band"),
            ("Gain", "gain"), ("PCI", "pci"), ("Strength", "strength"), ("Level dBFS", "level"),
            ("Result", "result"), ("Cell ID", "cell_id"),
            ("Operator", "operator"), ("eNB", "enb"), ("Sector", "sector"), ("TAC", "tac"), ("RX1/RX2", "rx"),
            ("decode ms", "decode_ms"), ("Took s", "took")]
    return _finish(atts, cols, TOOLBYK["lte"]["label"])



# ---- LTE track carrier (camp on one EARFCN): one row per cell (PCI) on that carrier ----
_RE_TRK_HEAD = re.compile(r"LTE tracking\s+EARFCN (\d+)\s+([\d.]+) MHz\s+band (\S+)")

_RE_TRK_NEW = re.compile(r"NEW PCI (\d+) \(strength ([\d.]+), ([^)]+)\)")

_RE_TRK_LINE = re.compile(r"^\s*PCI (\d+)\s+(.+?)\s+\[([^\]]+)\]\s*(?:decode [\d.]+s)?\s*$")

_RE_DEC_SECS = re.compile(r"\]\s+decode ([\d.]+)s\s*$")   # a not-decoded result_line: status + how

_RE_TRK_CYCLE = re.compile(r"#(\d+)\s+([\d.]+)s\s+gain")

_RE_TRK_HEADM = re.compile(r"LTE tracking\s+\d+ carriers: EARFCN ([\d ]+)")

_RE_TRK_CYC = re.compile(r"^(\d\d:\d\d:\d\d)\S*\s+(?:E(\d+)\s+)?#(\d+)\s+([\d.]+)s\s+gain\s+(\S+)\s+(.*?dBFS(?: CLIPPING)?)\s+(.*?)\s*"
                         r"(?:\(record ([\d.]+)s, (quick check|search) ([\d.]+)s(?:, decode ([\d.]+)s)?(, full)?(?:, air covered (\d+)%)?\))?\s*$")



def _lte_mhz(earfcn):
    try:
        import lte.decode as L
        m = L.earfcn_to_mhz(int(earfcn))
        return ("%.1f" % m, str(L.mhz_to_earfcn(m)[1])) if m else ("", "")
    except Exception:                                       # noqa: BLE001
        return ("", "")



def _lte_track_parse(sup):
    """Walk this run of LTE track carrier's output once -> (per-cell rows, per-cycle rows, carriers, cycles).
    With several EARFCNs the radio hops: a cycle line starts with "E<earfcn> #n"; the NEW PCI / result lines
    printed just before it belong to that cycle's carrier, """
    ok, path = _running_or_recent(sup, "lte_track")
    if not ok:
        return None
    single = [None]
    by, cyc_rows, pending, carriers = {}, [], [], []
    cur = [None]
    ncyc = {}

    def row(e, pci):
        k = (str(e), pci)
        a = by.get(k)
        if a is None:
            mhz, band = _lte_mhz(e)
            a = by[k] = {"earfcn": str(e), "mhz": mhz, "band": band, "pci": pci, "cat": "none",
                         "result": "not decoded", "cell_id": "", "operator": "", "enb": "", "sector": "",
                         "tac": "", "strength": "", "how": "", "seen": 0, "dec_s": "",
                         "chk_s": ""}
        return a

    def apply(e, ev):
        kind, m, secs = ev
        if kind in ("dec", "line") and secs:
            a = row(e, int(m.group(1)))
            if kind == "dec" or a["cat"] != "ok":         # keep the time of the decode that identified it
                a["dec_s"] = secs
        if kind == "new":
            a = row(e, int(m.group(1)))
            a["strength"], a["how"] = m.group(2), m.group(3)
        elif kind == "dec":
            a = row(e, int(m.group(1)))
            a["cat"], a["result"] = "ok", "decoded"
            a["cell_id"], a["enb"], a["sector"], a["tac"] = (m.group(2), m.group(3) or "", m.group(4) or "",
                                                             m.group(5) or "")
            a["operator"] = "%s %s-%s" % (m.group(6).strip(), m.group(7), m.group(8))
        elif kind == "line":
            a = row(e, int(m.group(1)))
            if a["cat"] != "ok":
                cat, _label = _cat_of(m.group(2))
                a["cat"], a["result"] = cat, m.group(2).strip()
            a["how"] = a["how"] or m.group(3)

    for line in _this_run(DB.tail(path, 3000)):
        line = _ANSI.sub("", line)
        mh = _RE_TRK_HEAD.search(line)
        if mh:
            single[0] = mh.group(1)
            carriers = [mh.group(1)]
            continue
        mh = _RE_TRK_HEADM.search(line)
        if mh:
            carriers = mh.group(1).split()
            continue
        mc = _RE_TRK_CYC.search(line)
        if mc:
            e = mc.group(2) or single[0] or (carriers[0] if carriers else "?")
            cur[0] = e
            for ev in pending:
                apply(e, ev)
            pending = []
            ncyc[e] = max(ncyc.get(e, 0), int(mc.group(3)))
            heard = re.findall(r"PCI (\d+) (.*?) \[([^\]]+)\]", mc.group(7))
            for pci, _lab, st in heard:
                a = row(e, int(pci))
                a["seen"] += 1
                if st != "sector":
                    a["strength"] = st
                if mc.group(9) == "quick check":
                    a["chk_s"] = mc.group(4)
            cyc_rows.append({"cat": "ok" if heard else "empty", "t": mc.group(1), "earfcn": e, "cycle": mc.group(3),
                             "secs": mc.group(4), "gain": mc.group(5), "level": mc.group(6),
                             "cells": ", ".join("%s [%s]" % (p, st) for p, _l, st in heard) or "none heard",
                             "mode": (mc.group(9) or "") + (" + full recording" if mc.group(12) else ""),
                             "rec_s": mc.group(8) or "", "chk_s": mc.group(10) or "", "dec_s": mc.group(11) or "",
                             "air": (mc.group(13) + "%") if mc.group(13) else ""})
            continue
        m = _RE_TRK_NEW.search(line)
        if m:
            pending.append(("new", m, None))
            continue
        ds = _RE_DEC_SECS.search(line)
        ds = ds.group(1) if ds else None
        m = _RE_DECODED.search(line)
        if m:
            pending.append(("dec", m, ds))
            continue
        m = _RE_TRK_LINE.search(line)
        if m and "decoded  Cell ID" not in line:
            pending.append(("line", m, ds))
    for ev in pending:                                     # output after the last cycle line
        apply(cur[0] or single[0] or (carriers[0] if carriers else "?"), ev)
    return by, cyc_rows, carriers, ncyc



def _lte_track_attempts(sup):
    p = _lte_track_parse(sup)
    if not p or not p[0]:
        return None
    by, _cyc, carriers, ncyc = p
    atts = [by[k] for k in sorted(by, key=lambda k: (int(k[0]) if k[0].isdigit() else 0, k[1]))]
    for a in atts:
        a["heard"] = "%d/%d" % (a["seen"], ncyc.get(a["earfcn"], 0)) if ncyc.get(a["earfcn"]) else ""
    label = "%s  (EARFCN %s, %s cycles)" % (
        TOOLBYK["lte_track"]["label"], " + ".join(carriers) or "?",
        " + ".join(str(ncyc.get(c, 0)) for c in carriers) or "0")
    cols = [("EARFCN", "earfcn"), ("MHz", "mhz"), ("Band", "band"), ("PCI", "pci"), ("Result", "result"),
            ("Cell ID", "cell_id"), ("Operator", "operator"), ("eNB", "enb"), ("Sector", "sector"),
            ("TAC", "tac"), ("Strength", "strength"), ("Heard", "heard"), ("Decode s", "dec_s"),
            ("Still-there check s", "chk_s"), ("Found by", "how")]
    return _finish(atts[::-1], cols, label)



def _lte_track_log(sup):
    p = _lte_track_parse(sup)
    if not p or not p[1]:
        return None
    cols = [("Time", "t"), ("EARFCN", "earfcn"), ("Cycle", "cycle"), ("Total s", "secs"), ("Record s", "rec_s"),
            ("Check/search s", "chk_s"), ("Decode s", "dec_s"), ("Gain", "gain"), ("Level", "level"),
            ("How", "mode"), ("Air covered", "air"), ("Cells heard [strength]", "cells")]
    return _log_table(p[1], cols, "LTE track carrier - every cycle (newest first)")

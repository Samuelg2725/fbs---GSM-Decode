"""Modem + SDR compare tables and the modem timing table."""
import re

import dashboard.terminal as DB
from dashboard.logs.common import _finish, _running_or_recent, _this_run
from dashboard.recording import _ANSI
from dashboard.tools import TOOLBYK


# ---- Modem + SDR compare: one row per cell either side found, from the "found by either" tables ----
_RE_CMP_COUNT = re.compile(r"both:\s*(\d+).*?neither decoded:\s*(\d+)")



def _nd(v):
    v = (v or "").strip()
    return "" if v in ("", "-") else v



def _compare_attempts(sup, tool):
    ok, path = _running_or_recent(sup, tool)
    if not ok:
        return None
    lines = _this_run(DB.tail(path, 2500))
    # compare_scan reprints a pipe table each pass; keep the newest table of each shape (LTE vs GSM header).
    tables, cols, rows, summary = {}, [None], [None], [""]

    def flush():
        if cols[0] is not None:
            tables[tuple(cols[0])] = rows[0]
        cols[0], rows[0] = None, None

    for raw in lines:
        line = _ANSI.sub("", raw)
        mcnt = _RE_CMP_COUNT.search(line)
        if mcnt:
            summary[0] = line.strip()
        if line.strip().startswith("|"):
            fields = [f.strip() for f in line.strip().strip("|").split("|")]
            if "Result" in fields and ("EARFCN" in fields or "ARFCN" in fields):
                flush()
                cols[0], rows[0] = fields, []
            elif cols[0] is not None and len(fields) == len(cols[0]):
                rows[0].append(dict(zip(cols[0], fields)))
        elif cols[0] is not None and not line.strip().startswith("+"):
            flush()
    flush()
    if not tables:
        return None

    atts = []
    for cset, drows in tables.items():
        is_gsm = "ARFCN" in cset
        for d in drows:
            res = d.get("Result", "")
            cat = "ok" if res == "both" else ("none" if "neither" in res else ("empty" if not res else "part"))
            atts.append({"tech": "2G" if is_gsm else "4G",
                         "chan": _nd(d.get("ARFCN") or d.get("EARFCN")), "band": _nd(d.get("Band")),
                         "pci": _nd(d.get("PCI")), "operator": _nd(d.get("Operator")),
                         "mcid": _nd(d.get("Modem Cell ID")), "scid": _nd(d.get("SDR Cell ID")),
                         "enb": _nd(d.get("eNB")), "sector": _nd(d.get("Sector")),
                         "tac": _nd(d.get("TAC")), "lac": _nd(d.get("LAC")),
                         "sig": _nd(d.get("Modem RSRP") or d.get("Modem RSSI") or d.get("RSRP") or d.get("RSSI")),
                         "sdrsig": _nd(d.get("SDR level") or d.get("SDR power")),
                         "mseen": _nd(d.get("Modem seen")), "sseen": _nd(d.get("SDR seen")),
                         "dms": _nd(d.get("SDR decode ms")),
                         "result": res, "cat": cat})
    label = TOOLBYK[tool]["label"] + (("  (" + summary[0] + ")") if summary[0] else "")
    cols_out = [("Tech", "tech"), ("Chan", "chan"), ("Band", "band"), ("PCI", "pci"), ("Operator", "operator"),
                ("Modem Cell ID", "mcid"), ("SDR Cell ID", "scid"), ("eNB", "enb"), ("Sector", "sector"),
                ("TAC", "tac"), ("LAC", "lac"), ("Modem RSRP/RSSI", "sig"), ("SDR power", "sdrsig"),
                ("Modem seen", "mseen"), ("SDR seen", "sseen"), ("SDR decode ms", "dms"), ("Result", "result")]
    return _finish(atts, cols_out, label)



# ---- Modem timing: how long the modem takes to scan each band, and what it finds ----
def _modem_timing_attempts(sup):
    ok, path = _running_or_recent(sup, "modem_timing")
    if not ok:
        return None
    cols, rows = [None], [None]
    tables = [None]
    for raw in _this_run(DB.tail(path, 2000)):
        line = _ANSI.sub("", raw)
        if line.strip().startswith("|"):
            fields = [f.strip() for f in line.strip().strip("|").split("|")]
            if "Technology" in fields and "Seconds" in fields:
                cols[0], rows[0] = fields, []
            elif cols[0] is not None and len(fields) == len(cols[0]):
                rows[0].append(dict(zip(cols[0], fields)))
        elif cols[0] is not None and not line.strip().startswith("+"):
            tables[0] = (cols[0], rows[0])
            cols[0], rows[0] = None, None
    if cols[0] is not None and rows[0]:
        tables[0] = (cols[0], rows[0])
    if not tables[0]:
        return None
    atts = []
    for d in tables[0][1]:
        cells = _nd(d.get("Cells"))
        res = d.get("Result", "")
        cat = ("none" if ("error" in res.lower() or "not supported" in res.lower())
               else "ok" if (cells and cells not in ("0", "-")) else "empty")
        atts.append({"tech": _nd(d.get("Technology")), "band": _nd(d.get("Band")), "secs": _nd(d.get("Seconds")),
                     "first": _nd(d.get("First cell at")), "cells": cells, "operators": _nd(d.get("Operators")),
                     "result": res, "cat": cat})
    cols_out = [("Technology", "tech"), ("Band", "band"), ("Seconds", "secs"), ("First cell at", "first"),
                ("Cells", "cells"), ("Operators", "operators"), ("Result", "result")]
    return _finish(atts, cols_out, TOOLBYK["modem_timing"]["label"])

"""Shared bits for the per-frequency 'attempts' tables: categories, this run's lines, table shape."""
import os
import re
import time


# ---- per-frequency "attempts" tables: one row for every freq/channel a scan steps through, even empty ones,
# ---- with what it found, parsed straight from each tool's live log. Categories are unified across the tools so
# ---- one filter works for all: ok = fully decoded, part = partial (e.g. MIB only / signal but no ID), none =
# ---- a signal but nothing usable, empty = nothing there. Each row keeps its own precise label for the pill. -----
_CAT_RANK = {"ok": 3, "part": 2, "none": 1, "empty": 0}

_RE_PASS = re.compile(r"\bPass (\d+)\b")



def _running_or_recent(sup, tool):
    path = os.path.join(sup.logdir, "%s.log" % tool)
    try:
        return sup.running(tool) or os.path.getmtime(path) > time.time() - 900, path
    except OSError:
        return sup.running(tool), path



def _finish(atts, cols, label):
    rows = [{"cat": a.get("cat", "empty"), "vals": [a.get(src, "") for _lbl, src in cols]} for a in atts[-80:][::-1]]
    return {"label": label, "cols": [c[0] for c in cols], "rows": rows}



# Each run the dashboard launches is marked in the tool's log with a "=== <utc>  start: ... ===" line
# (see Supervisor.start). The attempts tables must show only the newest run, or they mix in carriers and
# decodes from previous runs and stop matching the live terminal. _this_run() cuts the tail at the last marker.
_RE_RUNSTART = re.compile(r"===\s.*\bstart:\s")



def _this_run(lines):
    lines = list(lines)
    cut = 0
    for i, ln in enumerate(lines):
        if _RE_RUNSTART.search(ln):
            cut = i + 1
    return lines[cut:]



def _cat_of(text):
    t = (text or "").lower()
    if "sib1" in t:
        return "ok", "MIB+SIB1"
    if "mib" in t:
        return "part", "MIB only"
    return "none", "nothing"



def _log_table(rows, cols, label, keep=300):
    out = [{"cat": a.get("cat", "empty"), "vals": [a.get(src, "") for _l, src in cols]} for a in rows[-keep:][::-1]]
    return {"label": label, "cols": [c[0] for c in cols], "rows": out, "log": True, "total": len(rows)}

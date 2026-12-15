"""The Files page: pcaps, recordings, IQ, logs, CSVs; download and delete."""
import glob
import os
import re
import time

import dashboard.terminal as DB
from dashboard.api.base import _ANSI, field
from dashboard.api.pi import _pi, pi_on
from dashboard.recording import REC, _records


# ------------------------------------------------------------------------------------------------------ files
def _list(pattern, n=200):
    out = []
    for p in sorted(glob.glob(pattern, recursive=True), key=lambda p: -os.path.getmtime(p))[:n]:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if os.path.isfile(p):
            out.append({"name": os.path.basename(p), "mb": round(st.st_size / 1e6, 3),
                        "age": round(time.time() - st.st_mtime), "t": st.st_mtime})
    return out



FILE_KINDS = {"log": ("dashboard_logs", "*.log"), "iq": ("iq", "*.sigmf-*"), "csv": ("", "*.csv"),
              "pcap": ("pcap", "*.pcap*"), "json": ("", "*.json")}



def files_state(sup):
    f = field()
    out = {"pcaps": _list(os.path.join(f, "pcap", "*.pcap*")), "records": _records(f),
           "iq": _list(os.path.join(f, "iq", "*.sigmf-*")) + _list(os.path.join(f, "iq", "*.cf32")),
           "logs": _list(os.path.join(f, "dashboard_logs", "*.log")), "csv": _list(os.path.join(f, "*.csv")),
           "recording": dict(on=REC["on"], label=REC["label"], dir=os.path.basename(REC["dir"] or ""),
                             rows=REC["rows"], pcaps=len(REC["pcaps"]), iq=len(REC["iq"]),
                             started=REC["started"])}
    return out



def file_path(kind, name):
    """A file in one of the known folders, by its basename only (no path traversal)."""
    if kind not in FILE_KINDS:
        return None
    sub, pat = FILE_KINDS[kind]
    d = os.path.join(field(), sub) if sub else field()
    p = os.path.join(d, os.path.basename(name or ""))
    if not name or not os.path.isfile(p) or os.path.dirname(os.path.abspath(p)) != os.path.abspath(d):
        return None
    import fnmatch
    if not fnmatch.fnmatch(os.path.basename(p), pat) and not (kind == "iq" and p.endswith(".cf32")):
        return None
    return p



def delete_file(kind, name):
    if kind not in ("iq", "pcap", "log"):
        return "cannot delete that kind of file here"
    p = file_path(kind, name)
    if not p:
        return "no such file"
    try:
        if kind == "log":
            open(p, "w").close()
            return "log emptied"
        os.remove(p)
        if p.endswith(".sigmf-data") and os.path.exists(p[:-4] + "meta"):
            os.remove(p[:-4] + "meta")
        return "deleted %s" % os.path.basename(p)
    except OSError as e:
        return "could not delete: %s" % e



def log_lines(sup, job, n=400):
    if not re.match(r"^[a-z0-9_]+$", job or ""):
        return []
    if job.startswith("m_") and pi_on():
        try:
            return _pi("log?job=%s&n=%d" % (job, n), timeout=3).get("lines") or []
        except Exception as e:                           # noqa: BLE001
            return ["(the modem box did not answer: %s)" % e]
    return [_ANSI.sub("", ln.rstrip("\n")) for ln in DB.tail(os.path.join(sup.logdir, "%s.log" % job), n)]

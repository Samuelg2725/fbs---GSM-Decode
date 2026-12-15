"""2G: one row per ARFCN from the GSM scan log; the GSM tracker's cells and visits."""
import re

import dashboard.terminal as DB
from dashboard.logs.common import _finish, _log_table, _running_or_recent, _this_run
from dashboard.logs.lte import _RE_STARTED
from dashboard.recording import _ANSI
from dashboard.tools import TOOLBYK


# ---- GSM 2G: one row per ARFCN ----
_RE_GSM_CHK = re.compile(r"pass (\d+): checking ARFCN (\d+) \(([\d.]+) MHz\)")

_RE_GSM_DEC = re.compile(r"timing:\s*ARFCN (\d+)\s+decode\s+([\d.]+)\s*ms\s*->\s*Cell ID (\d+)")

_RE_GSM_CELL = re.compile(r"ARFCN\s+(\d+)\s+[\d.]+ MHz\s+Cell ID\s+(\d+)\s+LAC\s+(\d+)\s+(\S+)\s+(\d{3})-(\d{2,3})")

_RE_GSM_SIG = re.compile(r"ARFCN\s+(\d+)\s+[\d.]+ MHz\s+(GSM signal, no cell|no GSM signal)")



def _gsm_attempts(sup):
    ok, path = _running_or_recent(sup, "gsm")
    if not ok:
        return None
    atts, by = [], {}

    def row(arfcn, pass_n=None, mhz=None):
        a = by.get(arfcn)
        if a is None:
            a = by[arfcn] = {"loop": pass_n or 1, "started": "", "arfcn": arfcn, "mhz": mhz or "", "cat": "empty",
                             "result": "not checked", "cell_id": "", "operator": "", "lac": "", "decode_ms": ""}
            atts.append(a)
        return a

    for line in _this_run(DB.tail(path, 1500)):
        line = _ANSI.sub("", line)
        mk = _RE_GSM_CHK.search(line)
        if mk:
            a = row(mk.group(2), int(mk.group(1)), mk.group(3))
            a["loop"] = int(mk.group(1))
            st = _RE_STARTED.search(line)
            if st:
                a["started"] = st.group(1)
            continue
        md = _RE_GSM_DEC.search(line)
        if md:
            a = row(md.group(1))
            a["cat"], a["result"] = "ok", "Cell ID"
            a["decode_ms"], a["cell_id"] = round(float(md.group(2))), md.group(3)
            continue
        mc = _RE_GSM_CELL.search(line)
        if mc:
            a = row(mc.group(1))
            a["cell_id"], a["lac"], a["operator"] = mc.group(2), mc.group(3), mc.group(4)
            a["cat"] = "ok"
            continue
        msig = _RE_GSM_SIG.search(line)
        if msig:
            a = row(msig.group(1))
            if a["cat"] == "ok":            # a later pass with no signal must not wipe an earlier decode
                continue
            if "no GSM signal" in msig.group(2):
                a["cat"], a["result"] = "empty", "no signal"
            else:
                a["cat"], a["result"] = "part", "signal, no cell"
    cols = [("Loop", "loop"), ("Started", "started"), ("ARFCN", "arfcn"), ("MHz", "mhz"), ("Result", "result"),
            ("Cell ID", "cell_id"), ("Operator", "operator"), ("LAC", "lac"), ("decode ms", "decode_ms")]
    return _finish(atts, cols, TOOLBYK["gsm"]["label"])



# ---- GSM track cell (camp on one ARFCN): the cell(s) on it, with the live decode-rate stats ----
_RE_GTRK_HEAD = re.compile(r"Tracking ARFCN (\d+) \(([\d.]+) MHz\)")

_RE_GTRK_CELL = re.compile(r"(?:([\d.]+)s\s+)?ARFCN\s+(\d+)\s+([\d.]+) MHz\s+Cell ID\s+(\d+)\s+LAC\s+(\d+)"
                           r"\s+(\S+)\s+(\d{3})-(\d{2,3})\s+power\s+(\S+)")

_RE_GTRK_STATS = re.compile(r"(\d+) decoded, (\d+) missed \(([\d.]+)% caught\), longest gap ([\d.]+) s, restarts (\d+)")

_RE_GTRK_HEADM = re.compile(r"GSM tracking\s+\d+ ARFCNs: ([\d ]+)")

_RE_GTRK_VISIT = re.compile(r"^(\d\d:\d\d:\d\d)\S*\s+#(\d+) ARFCN (\d+)\s+([\d.]+)s\s+(quick check|full decode): (.*)$")



def _gsm_track_parse(sup):
    ok, path = _running_or_recent(sup, "gsm_track")
    if not ok:
        return None
    arfcns, mhz, stats = [], {}, [""]
    by, log = {}, []
    visits = {}
    for line in _this_run(DB.tail(path, 3000)):
        line = _ANSI.sub("", line)
        mh = _RE_GTRK_HEAD.search(line)
        if mh:
            arfcns, mhz[mh.group(1)] = [mh.group(1)], mh.group(2)
            continue
        mh = _RE_GTRK_HEADM.search(line)
        if mh:
            arfcns = mh.group(1).split()
            continue
        ms = _RE_GTRK_STATS.search(line)
        if ms:
            stats[0] = "%s decoded, %s missed, %s%% caught, longest gap %ss, %s restart(s)" % (
                ms.group(1), ms.group(2), ms.group(3), ms.group(4), ms.group(5))
        mv = _RE_GTRK_VISIT.search(line)
        if mv:
            v = visits.setdefault(mv.group(3), {"n": 0, "sync": 0, "dec_s": "", "chk_s": ""})
            v["n"] = max(v["n"], int(mv.group(2)))
            res = mv.group(6).strip()
            if res != "NO SYNC":
                v["sync"] += 1
                v["dec_s" if mv.group(5) == "full decode" else "chk_s"] = mv.group(4)
            log.append({"t": mv.group(1), "arfcn": mv.group(3), "visit": mv.group(2), "secs": mv.group(4),
                        "how": mv.group(5), "result": res,
                        "cat": "ok" if res.startswith("Cell ID") else ("part" if res.startswith("synced") else "none")})
            continue
        mc = _RE_GTRK_CELL.search(line)
        if mc:
            cid = mc.group(4)
            key = (mc.group(2), cid)
            mhz[mc.group(2)] = mc.group(3)
            a = by.get(key)
            if a is None:
                a = by[key] = {"arfcn": mc.group(2), "mhz": mc.group(3), "cell_id": cid, "lac": mc.group(5),
                               "operator": "%s %s-%s" % (mc.group(6), mc.group(7), mc.group(8)),
                               "power": "", "gap": "", "decodes": 0, "cat": "ok", "result": "decoded"}
            a["decodes"] += 1
            a["power"] = mc.group(9)
            if mc.group(1):
                a["gap"] = mc.group(1)
            if not arfcns or len(arfcns) == 1:            # single-channel mode: every decode is a log row
                log.append({"t": line[:8], "arfcn": mc.group(2), "visit": "", "secs": mc.group(1) or "",
                            "how": "continuous", "result": "Cell ID %s LAC %s %s power %s" % (
                                cid, mc.group(5), a["operator"], mc.group(9)), "cat": "ok"})
    return arfcns, mhz, stats[0], by, log, visits



def _gsm_track_attempts(sup):
    p = _gsm_track_parse(sup)
    if not p:
        return None
    arfcns, mhz, stats, by, _log, visits = p
    if not by and not arfcns:
        return None
    atts = list(by.values())
    have = {a["arfcn"] for a in atts}
    for x in arfcns:
        if x not in have:
            atts.append({"arfcn": x, "mhz": mhz.get(x, ""), "cell_id": "", "lac": "", "operator": "", "power": "",
                         "gap": "", "decodes": 0, "cat": "empty", "result": "no cell yet"})
    for a in atts:
        v = visits.get(a["arfcn"])
        a["visits"] = "%d synced of %d" % (v["sync"], v["n"]) if v else ""
        a["dec_s"], a["chk_s"] = (v["dec_s"], v["chk_s"]) if v else (a.get("gap", ""), "")
    label = "%s  (ARFCN %s%s)" % (TOOLBYK["gsm_track"]["label"], " + ".join(arfcns) or "?",
                                  " - " + stats if stats else "")
    cols = [("ARFCN", "arfcn"), ("MHz", "mhz"), ("Cell ID", "cell_id"), ("Operator", "operator"),
            ("LAC", "lac"), ("Power", "power"), ("Decodes", "decodes"), ("Visits", "visits"),
            ("Decode s", "dec_s"), ("Still-there check s", "chk_s"), ("Last gap s", "gap")]
    return _finish(sorted(atts, key=lambda a: int(a["arfcn"]) if a["arfcn"].isdigit() else 0)[::-1], cols, label)



def _gsm_track_log(sup):
    p = _gsm_track_parse(sup)
    if not p or not p[4]:
        return None
    cols = [("Time", "t"), ("ARFCN", "arfcn"), ("Visit", "visit"), ("Took s (check or decode)", "secs"),
            ("How", "how"), ("Result", "result")]
    return _log_table(p[4], cols, "GSM track cell - every visit / decode (newest first)")

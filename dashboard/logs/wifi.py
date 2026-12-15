"""Wi-Fi: one row per channel per sweep; the Wi-Fi watch's devices."""
import re

import dashboard.terminal as DB
from dashboard.logs.common import _finish, _log_table, _running_or_recent, _this_run
from dashboard.logs.lte import _RE_STARTED
from dashboard.recording import _ANSI
from dashboard.tools import TOOLBYK


# ---- Wi-Fi: one row per channel per sweep ----
_RE_WIFI_CH = re.compile(r"sweep (\d+):\s*([\d.]+) GHz channel (\d+) \((\d+) MHz\)")

_RE_WIFI_T = re.compile(r"timing:\s*ch (\S+)\s+decode\s+([\d.]+)\s*ms\s*->\s*(\d+) beacon\(s\), (\d+) AP\(s\)")



def _wifi_attempts(sup):
    ok, path = _running_or_recent(sup, "wifi")
    if not ok:
        return None
    atts, cur = [], [None]
    for line in _this_run(DB.tail(path, 1500)):
        line = _ANSI.sub("", line)
        mk = _RE_WIFI_CH.search(line)
        if mk:
            st = _RE_STARTED.search(line)
            cur[0] = {"loop": mk.group(1), "started": st.group(1) if st else "", "band": mk.group(2),
                      "channel": mk.group(3), "mhz": mk.group(4),
                      "beacons": "", "aps": "", "cat": "empty", "result": "nothing", "decode_ms": ""}
            atts.append(cur[0])
            continue
        mt = _RE_WIFI_T.search(line)
        if mt and cur[0]:
            a = cur[0]
            a["decode_ms"], a["beacons"], a["aps"] = round(float(mt.group(2))), mt.group(3), mt.group(4)
            if int(mt.group(4)) > 0:
                a["cat"], a["result"] = "ok", "%s AP(s)" % mt.group(4)
            elif int(mt.group(3)) > 0:
                a["cat"], a["result"] = "none", "signal, no AP"
            else:
                a["cat"], a["result"] = "empty", "nothing"
    cols = [("Sweep", "loop"), ("Started", "started"), ("Band", "band"), ("Ch", "channel"), ("MHz", "mhz"),
            ("Beacons", "beacons"), ("APs", "aps"), ("Result", "result"), ("decode ms", "decode_ms")]
    return _finish(atts, cols, TOOLBYK["wifi"]["label"])



# ---- Wi-Fi watch channel (camp on one channel): the devices heard on it ----
_RE_WW_HEAD = re.compile(r"Watching (\S+) GHz channel (\d+) \((\d+) MHz\)")

_RE_WW_HEADM = re.compile(r"Watching (\d+) channels \(([\d ]+)\)|Watching network \"(.*)\"")

_RE_WW_READ = re.compile(r"^(\d\d:\d\d:\d\d)\S*\s+read #(\d+)\s+(\S+) GHz ch (\d+)\s+([\d.]+)s\s+(\d+) frames\s+(\d+) new devices?\s+(\d+) devices?(.*)$")

_RE_WW_COUNT = re.compile(r"channel \d+(?: - final)?\s*-\s*(\d+) devices?, (\d+) frames")



def _wifi_watch_attempts(sup):
    ok, path = _running_or_recent(sup, "wifi_watch")
    if not ok:
        return None
    band, chan, mhz, count = [""], [""], [""], [""]
    cols, rows = [None], [None]
    tables = [None]

    for raw in _this_run(DB.tail(path, 1500)):
        line = _ANSI.sub("", raw)
        mh = _RE_WW_HEAD.search(line)
        if mh:
            band[0], chan[0], mhz[0] = mh.group(1), mh.group(2), mh.group(3)
        mh = _RE_WW_HEADM.search(line)
        if mh:
            if mh.group(2):
                chs = mh.group(2).split()
                chan[0] = " ".join(chs) if len(chs) <= 6 else "%d channels" % len(chs)
            else:
                chan[0] = 'finding "%s"' % mh.group(3)
        mco = _RE_WW_COUNT.search(line)
        if mco:
            count[0] = "%s devices, %s frames" % (mco.group(1), mco.group(2))
        if line.strip().startswith("|"):
            fields = [f.strip() for f in line.strip().strip("|").split("|")]
            if "MAC" in fields and "role" in fields:
                cols[0], rows[0] = fields, []
            elif cols[0] is not None and len(fields) == len(cols[0]):
                rows[0].append(dict(zip(cols[0], fields)))
        elif cols[0] is not None and not line.strip().startswith("+"):
            tables[0] = (cols[0], rows[0])            # keep the newest finished device table
            cols[0], rows[0] = None, None
    if cols[0] is not None and rows[0]:
        tables[0] = (cols[0], rows[0])
    if not tables[0] and not chan[0]:
        return None

    atts = []
    for d in (tables[0][1] if tables[0] else []):
        role = d.get("role", "")
        cat = "ok" if role.upper() == "AP" else ("part" if (d.get("sent") or d.get("recv")) else "none")
        atts.append({"mac": d.get("MAC", ""), "role": role, "who": d.get("who", ""), "ch": d.get("ch", chan[0]),
                     "sent": d.get("sent", ""),
                     "recv": d.get("recv", ""), "snr": d.get("SNR", ""), "net": d.get("on network", ""),
                     "cat": cat, "result": role or "device"})
    if not atts:
        atts = [{"mac": "", "role": "", "who": "", "ch": "", "sent": "", "recv": "", "snr": "", "net": "",
                 "cat": "empty", "result": "nothing heard yet"}]
    label = "%s  (channel %s%s%s)" % (TOOLBYK["wifi_watch"]["label"], chan[0] or "?",
                                      ", %s GHz" % band[0] if band[0] else "", " - " + count[0] if count[0] else "")
    colz = [("MAC", "mac"), ("Role", "role"), ("Talks to", "who"), ("Ch", "ch"), ("Sent", "sent"), ("Recv", "recv"),
            ("SNR", "snr"), ("On network", "net"), ("Result", "result")]
    out = _finish(atts, colz, label)
    out["wifi_ch"], out["wifi_band"] = chan[0], band[0]        # so each device row can get a DF button
    return out



def _wifi_watch_log(sup):
    ok, path = _running_or_recent(sup, "wifi_watch")
    if not ok:
        return None
    rows = []
    for raw in _this_run(DB.tail(path, 3000)):
        m = _RE_WW_READ.search(_ANSI.sub("", raw))
        if m:
            rows.append({"t": m.group(1), "read": m.group(2), "ch": "%s (%s GHz)" % (m.group(4), m.group(3)),
                         "secs": m.group(5), "frames": m.group(6), "new": m.group(7), "devs": m.group(8),
                         "cat": "ok" if int(m.group(6)) else "empty"})
    if not rows:
        return None
    cols = [("Time", "t"), ("Read", "read"), ("Channel", "ch"), ("Took s", "secs"), ("Frames", "frames"),
            ("New devices", "new"), ("Devices", "devs")]
    return _log_table(rows, cols, "Wi-Fi watch - every read (newest first)")

"""The decode service: its command, watch list, status, visit log and buttons."""
import sys
import time

import dashboard.terminal as DB
from dashboard.api.base import _LOCK, _write_json, fpath, save_settings, settings
from dashboard.api.channels import _mhz
from dashboard.api.hardware import radio_label
from dashboard.api.lists import _wkey, decode_status, read_watch


def decode_cmd():
    d = settings()["decode"]
    cmd = [sys.executable, "dashboard/decode_service.py", "--gain", str(d.get("gain") or 30),
           "--full-every", str(d.get("full_every_s") or 10), "--lost-after", str(d.get("lost_after") or 3),
           "--gsm-full-secs", str(d.get("gsm_full_secs") or 2.3)]
    return cmd, None



def decode_log(n=1500):
    out = []
    lines = DB.tail(fpath("decode_log.csv"), n + 1)
    for line in lines:
        f = line.rstrip("\n").split(",")
        if len(f) < 14 or f[0] == "utc":
            continue
        out.append({"utc": f[0][11:19] if len(f[0]) >= 19 else f[0], "kind": f[1], "unit": f[2], "visit": f[3],
                    "how": f[4], "took_s": f[5], "record_s": f[6], "check_s": f[7], "decode_s": f[8], "gain": f[9],
                    "level": f[10], "restart": f[11], "heard": f[12], "result": f[13],
                    "air_s": f[14] if len(f) > 14 else "", "msps": f[15] if len(f) > 15 else "",
                    "samples": f[16] if len(f) > 16 else "", "captures": f[17] if len(f) > 17 else "",
                    "radio_s": f[18] if len(f) > 18 else "", "proc_s": f[19] if len(f) > 19 else ""})
    return out[::-1]



def _parse_cell(tech, chan, cid):
    tech = str(tech or "").upper().replace("4G", "LTE").replace("5G", "NR").replace("2G", "GSM").replace("3G", "UMTS")
    if tech not in ("LTE", "NR", "GSM", "UMTS"):
        return None, "pick 2G, 3G, 4G or 5G"
    try:
        chan = int(str(chan).strip())
    except (TypeError, ValueError):
        return None, "need a channel number (EARFCN / NR-ARFCN / ARFCN)"
    if cid in (None, "", "all", "*"):
        cid = None
    else:
        try:
            cid = int(str(cid).strip())
        except ValueError:
            return None, "the PCI / BSIC / PSC must be a number (or blank for every cell on the channel)"
    if _mhz(tech, chan) is None:
        return None, "%s channel %s is not a known downlink channel" % (tech, chan)
    return {"tech": tech, "chan": chan, "id": cid}, None



def decode_action(sup, b):
    """Watch-list changes from the page: add / remove / clear / enable / settings / start / stop."""
    act = b.get("action")
    with _LOCK:
        w = read_watch()
        msg = ""
        if act == "add":
            added = []
            for e in b.get("entries") or [b]:
                cell, err = _parse_cell(e.get("tech"), e.get("chan"), e.get("id"))
                if err:
                    return err
                k = _wkey(cell)
                cell.update(label=str(e.get("label") or "")[:60], modem_dbm=e.get("modem_dbm"), added=time.time(),
                            source=e.get("source") or "dashboard", expect=e.get("expect") or None)
                old = [x for x in w["entries"] if _wkey(x) == k]
                if old:                                       # already watched: update what it should be
                    if e.get("expect") or e.get("label"):
                        old[0].update({kk: cell[kk] for kk in ("expect", "label") if cell[kk]})
                        added.append(k + " (updated)")
                    continue
                w["entries"].append(cell)
                added.append(k)
            msg = "watching %s" % (", ".join(added) if added else "(already in the list)")
        elif act == "remove":
            keys = set(b.get("keys") or [b.get("key")])
            w["entries"] = [e for e in w["entries"] if _wkey(e) not in keys]
            msg = "removed %s" % ", ".join(sorted(k for k in keys if k))
        elif act == "enable":
            for e in w["entries"]:
                if _wkey(e) == b.get("key"):
                    e["enabled"] = bool(b.get("on"))
            msg = "updated"
        elif act == "clear":
            w["entries"] = []
            msg = "watch list cleared"
        elif act == "clear_alerts":
            s = decode_status(raw=True)
            if s:
                s["alerts"] = []
                _write_json(fpath("decode_status.json"), s)
            msg = "alerts cleared (new ones still arrive)"
        elif act == "clear_log":
            try:
                open(fpath("decode_log.csv"), "w").close()
            except OSError:
                pass
            msg = "visit log cleared"
        elif act == "settings":
            st = {}
            for k, cast in (("full_every_s", float), ("lost_after", int), ("gsm_full_secs", float), ("gain", float)):
                if b.get(k) not in (None, ""):
                    try:
                        st[k] = cast(b[k])
                    except (TypeError, ValueError):
                        return "%s must be a number" % k
            if "dual" in b:
                st["dual"] = bool(b["dual"])
            if "power_test" in b:
                st["power_test"] = bool(b["power_test"])
            before = settings()["decode"]
            changed = [k for k in ("gain", "dual") if k in st and st[k] != before.get(k)]
            save_settings({"decode": st})
            w["settings"].update({k: v for k, v in st.items() if k in ("full_every_s", "lost_after", "gsm_full_secs",
                                                                       "power_test")})
            msg = "decode settings saved" + (" - restart the service for gain / both-antennas" if
                                            changed and sup.running("decode") else "")
        elif act in ("start", "stop", "restart"):
            pass
        else:
            return "unknown action"
        if act not in ("start", "stop", "restart", "clear_alerts", "clear_log"):
            _write_json(fpath("decode_watch.json"), w)
    if act == "stop":
        return sup.stop("decode")
    if act == "restart" and sup.running("decode"):
        sup.stop("decode")
    if act in ("start", "restart") or (act == "add" and not sup.running("decode") and b.get("autostart", True)):
        r = sup.start("decode")
        msg = (msg + "; " if msg else "") + r
    return msg



def decode_state(sup):
    s = decode_status()
    w = read_watch()
    return {"status": s, "watch": w, "log": decode_log(), "running": sup.running("decode"),
            "settings": settings()["decode"], "blade": radio_label("decode")}

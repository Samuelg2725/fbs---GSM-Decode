"""The page's three calls: live (every second), part (one section) and post (a button)."""
import os
import time

import core.common as C
import core.gain_learn as G
from dashboard.api.array import array_action, array_state
from dashboard.api.base import AUTO, DEFAULTS, HEARD_NOW_S, HITS, _CELL_CACHE, field, on_found, save_settings, settings
from dashboard.api.cells import cells_rows, df_cell_key
from dashboard.api.decode import decode_action, decode_state
from dashboard.api.files import delete_file, files_state, log_lines
from dashboard.api.hardware import blades, calyx_devices, limes, quectel_devices, radio_label
from dashboard.api.lists import decode_status, is_scan, read_targets
from dashboard.api.modems import SLOTS, modems_state, slot_cmd
import dashboard.api.rigcheck as RC
from dashboard.api.gps import gps_action, gps_brief, gps_state, true_of
from dashboard.api.heal import heal_state
from dashboard.api.pi import PI_ADDR, REMOTE, _pi, pi_on, pi_state, pi_sync_once
from dashboard.api.system import MON, jobs_with_tree, system_action, system_state
from dashboard.api.targets import df_cell, spec_action, target_now, targets_action, targets_state
from dashboard.api.wifi import wifi_state
from dashboard.logs.attempts import _attempts
from dashboard.logs.results import _results
from dashboard.logs.timings import _timings
from dashboard.recording import REC
from dashboard.status import df_state, hw_present
from dashboard.tools import TOOLS


# ------------------------------------------------------------------------------------------------- page parts

_VER = {}


def _version():
    """The code's git commit (short) and date, read once - shown in the top bar to see that an update took.
    The service runs as root on a checkout owned by the user, so git needs safe.directory or it says nothing;
    if git still gives nothing, the commit is read straight from .git."""
    if not _VER.get("v"):
        import subprocess
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        v = ""
        try:
            v = subprocess.run(["git", "-c", "safe.directory=*", "-C", here, "log", "-1", "--format=%h %cd",
                                "--date=format:%d %b %H:%M"], capture_output=True, text=True, timeout=3).stdout.strip()
        except Exception:                                # noqa: BLE001
            pass
        if not v:
            v = _git_head(os.path.join(here, ".git"))
        _VER["v"] = v
    return _VER["v"]


def _git_head(g):
    """The checked-out commit from the .git folder itself (no git needed)."""
    try:
        with open(os.path.join(g, "HEAD")) as fh:
            head = fh.read().strip()
        if not head.startswith("ref: "):
            return head[:7]
        ref = head[5:]
        if os.path.exists(os.path.join(g, ref)):
            with open(os.path.join(g, ref)) as fh:
                return fh.read().strip()[:7]
        with open(os.path.join(g, "packed-refs")) as fh:
            for line in fh:
                if line.strip().endswith(" " + ref):
                    return line.split()[0][:7]
    except OSError:
        pass
    return ""


def live(sup):
    """The light poll every page makes (~1.5 s): jobs, system summary, DF, decode and recording headline."""
    snap = MON.snapshot()
    jobs = jobs_with_tree(sup)
    dec = decode_status()
    tgt_df = df_cell_key(sup)
    bearing = None
    gbrief = gps_brief(sup)
    try:
        df = df_state(sup)
        bearing = (df or {}).get("bearing")
    except Exception:                                    # noqa: BLE001
        df = None
    if pi_on():
        for k, v in ((REMOTE.get("status") or {}).get("jobs") or {}).items():
            jobs[k] = dict(v, remote=True, running=bool(v.get("running")) and pi_state()["ok"])
    rows = _CELL_CACHE["rows"] if time.time() - _CELL_CACHE["t"] < 10 else cells_rows(sup, light=True)
    counts = {}
    for r in rows:                                   # cells heard NOW (last 3 min): the badge and the Modems pill
        if r.get("t") and time.time() - r["t"] <= HEARD_NOW_S:
            counts[r["tech"]] = counts.get(r["tech"], 0) + 1
    alerts = dec.get("alerts") or []
    return {"time": time.strftime("%H:%M:%S"), "now": time.time(), "jobs": jobs, "host": os.uname().nodename,
            "ver": _version(),
            "sys": {"cpu": (snap.get("total") or {}).get("total"), "temp": snap.get("cpu_temp"),
                    "power": snap.get("power_w"), "mem": snap.get("mem"), "ncpu": snap.get("ncpu"),
                    "load": snap.get("load"), "per": [c.get("total") for c in snap.get("per_cpu") or []]},
            "blade": RC.blade_users(sup), "on_found": on_found(),
            "df": {"mode": sup.df_mode, "key": tgt_df, "running": sup.running("df"), "bearing": bearing,
                   "true": true_of((bearing or {}).get("bearing"), gbrief),
                   "target": (df or {}).get("target"), "gain": getattr(sup, "df_gain_note", "")},
            "decode": {"running": sup.running("decode"), "rows": len(dec.get("rows") or []),
                       "alerts": len(alerts), "last_alert": alerts[-1] if alerts else None,
                       "round_s": dec.get("round_s"), "stale": dec.get("stale", False)},
            "cells": counts, "targets": sum(1 for t in read_targets() if not is_scan(t)),
            "targets_hit": len({i for r in rows if r.get("t") and time.time() - r["t"] <= HEARD_NOW_S
                                for i in r.get("target_ids", [])}),
            "rec": {"on": REC["on"], "label": REC["label"], "rows": REC["rows"]},
            "hw": hw_present(), "blades": len(C.list_blades()), "auto": AUTO["log"][-5:],
            "rig": RC.summary(sup), "gps": gbrief, "array_page": bool(settings()["array"].get("show")),
            "hits": HITS[-10:], "modems_used": sum(1 for s in SLOTS if (settings()["modems"].get(s) or {}).get("role")
                                                   not in ("off", "")),
            "pi": _pi_brief() if pi_on() else None}


def _pi_brief():
    p, st = pi_state(), REMOTE.get("status") or {}
    return {"enabled": True, "ok": p["ok"], "cpu": st.get("cpu"), "temp": st.get("temp"),
            "load": (st.get("load") or [None])[0]}



def part(sup, name, q):
    if name == "cells":
        return {"rows": cells_rows(sup), "targets": read_targets()}
    if name == "modems":
        st = modems_state(sup)
        from dashboard.api.auto import plan_state
        st["plan"] = plan_state()
        st["results"] = {k: v for k, v in _results(sup, None).items() if k in ("modem", "modem2g", "modem3g", "modem5g")}
        return st
    if name == "decode":
        return decode_state(sup)
    if name == "df":
        d = df_state(sup)
        return {"df": d, "timings": _timings(sup), "mode": sup.df_mode, "spacing": sup.spacing,
                "running": sup.running("df"), "gain": getattr(sup, "df_gain_note", ""),
                "blade": radio_label("df"), "wifi_target": sup.wifi_target, "freq_target": sup.freq_target,
                "log": log_lines(sup, "df", 80), "gps": gps_state(sup)}
    if name == "tools":
        tools = [t for t in TOOLS if t["k"] not in ("modem", "modem2g", "modem5g")]
        att = _attempts(sup)
        res = _results(sup, sup.t0)
        return {"tools": tools, "attempts": att, "results": {k: v for k, v in res.items()
                                                             if k not in ("modem", "modem2g", "modem5g")},
                "timings": _timings(sup)}
    if name == "wifi":
        return wifi_state(sup)
    if name == "system":
        return system_state(sup, (q.get("sort") or ["cpu"])[0])
    if name == "files":
        return files_state(sup)
    if name == "settings":
        return {"settings": settings(), "blades": blades(), "limes": limes(), "calyx": calyx_devices(), "quectel": quectel_devices(),
                "pi": pi_state(),
                "gain": G.summary(), "targets": read_targets(), "spacing": sup.spacing, "auto": AUTO["log"],
                "field": field()}
    if name == "gps":
        return gps_state(sup)
    if name == "rigcheck":
        v = RC.check(sup)
        v["heal"] = heal_state()
        if pi_on():
            ph = (REMOTE.get("status") or {}).get("heal") or {}
            v["heal"]["pi_log"] = ph.get("log") or []
        return v
    if name == "targets":
        return targets_state(sup, (q.get("sel") or [""])[0])
    if name == "array":
        return array_state(sup)
    if name == "log":
        return {"lines": log_lines(sup, (q.get("job") or [""])[0], int((q.get("n") or ["400"])[0]))}
    return {"error": "unknown part %s" % name}



def post(sup, path, b):
    """POST /api/v2/<path> -> dict."""
    if path == "decode":
        return {"msg": decode_action(sup, b)}
    if path == "targets":
        return targets_action(sup, b)
    if path == "spec":
        return spec_action(sup, b)
    if path == "target_now":
        return target_now(sup, b)
    if path in ("modem", "modems") and pi_on():
        try:
            return _pi(path, b, timeout=25)
        except Exception as e:                           # noqa: BLE001
            return {"msg": "the modem box did not answer: %s" % getattr(e, "reason", e)}
    if path == "pi":
        patch = {k: b[k] for k in ("enabled", "host", "port") if k in b}
        if "port" in patch:
            patch["port"] = int(patch["port"] or 8010)
        if "enabled" in patch:
            patch["manual_off"] = not patch["enabled"]      # off on purpose: do not link again by itself
        save_settings({"pi": patch})
        PI_ADDR[0] = None
        REMOTE.update(ok=False, status=None, err="", offsets=None, t_ok=0.0)
        if not pi_on():
            return {"msg": "modems are run by this computer again"}
        try:
            pi_sync_once()
            return {"msg": "connected to the modem box %s" % (REMOTE["status"] or {}).get("host")}
        except Exception as e:                           # noqa: BLE001
            REMOTE.update(ok=False, err=str(getattr(e, "reason", e))[:120])
            return {"msg": "saved, but the modem box does not answer yet: %s" % REMOTE["err"]}
    if path == "settings":
        patch = {k: v for k, v in b.items() if k in ("modems", "blades", "limes", "decode", "df", "auto", "region", "heal")}
        if isinstance(b.get("array"), dict) and "show" in b["array"]:       # only the menu switch; the Array page
            patch["array"] = {"show": bool(b["array"]["show"])}             # saves its own settings itself
        if pi_on() and ("modems" in patch or "region" in patch or "heal" in patch):
            try:
                _pi("settings", {k: patch[k] for k in ("modems", "region", "heal") if k in patch}, timeout=25)
            except Exception:                            # noqa: BLE001
                pass
            if "modems" in patch:
                save_settings({k: v for k, v in patch.items() if k != "modems"})
                return {"msg": "sent to the modem box"}
        if b.get("spacing"):
            sup.spacing = float(b["spacing"])
        save_settings(patch)
        msg = "settings saved"
        if "region" in patch and "modems" not in patch:        # the Quectel's band list follows the region
            patch_slots = ["quectel"]
        else:
            patch_slots = list(patch.get("modems") or [])
        if patch_slots:                                       # a running modem picks up its new role
            for slot in patch_slots:
                name = "m_" + slot
                if sup.running(name):
                    sup.stop(name)
                    msg += "; " + sup.start(name)
        _CELL_CACHE["t"] = 0
        return {"msg": msg}
    if path == "modem":
        slot = b.get("slot")
        if slot not in SLOTS:
            return {"msg": "unknown modem"}
        if b.get("role") is not None or b.get("usb") is not None or b.get("uk") is not None \
                or isinstance(b.get("bands"), dict):
            patch = {}
            for k in ("role", "usb", "uk"):
                if b.get(k) is not None:
                    patch[k] = b[k]
            if isinstance(b.get("bands"), dict):         # {"lte": [3, 20], "nr": [78]} - [] = every band
                patch["bands"] = {k: sorted({int(x) for x in v or []}) for k, v in b["bands"].items()
                                  if k in ("lte", "nr", "gsm")}
            save_settings({"modems": {slot: patch}})
        name = "m_" + slot
        act = b.get("action")
        if act == "start" or (act is None and (b.get("role") or isinstance(b.get("bands"), dict))
                              and sup.running(name)):
            if sup.running(name):
                sup.stop(name)
            return {"msg": sup.start(name)}
        if act == "stop":
            return {"msg": sup.stop(name)}
        return {"msg": "saved"}
    if path == "modems":                                     # all three at once: start / stop the split
        act = b.get("action")
        msgs = []
        if act == "start" and b.get("default"):
            # "Start all": back to the usual split (Calyx 1 = 2G + 3G + 4G, Calyx 2 off, Quectel = 5G + 4G); a
            # running modem on another role restarts on its default one
            cur = settings()["modems"]
            for slot in SLOTS:
                want = DEFAULTS["modems"][slot]["role"]
                if (cur.get(slot) or {}).get("role") != want:
                    save_settings({"modems": {slot: {"role": want}}})
                    if sup.running("m_" + slot):
                        sup.stop("m_" + slot)
        for slot in SLOTS:
            name = "m_" + slot
            if act == "stop":
                if sup.running(name):
                    msgs.append(sup.stop(name))
            elif act == "start":
                if (settings()["modems"].get(slot) or {}).get("role") == "off":
                    continue                                 # not in use (Calyx 2 for now)
                if not sup.running(name):
                    cmd, err = slot_cmd(slot)
                    if err:
                        msgs.append("%s: %s" % (slot, err))
                    else:
                        msgs.append(sup.start(name))
        return {"msg": "; ".join(msgs) or "nothing to do"}
    if path == "gps":
        return gps_action(sup, b)
    if path == "rigcheck":
        v = RC.check(sup, probe=bool(b.get("probe")))
        c = v["count"]
        return {"msg": "rig check: %d OK, %d to look at, %d problems" % (c["ok"], c["warn"], c["bad"])}
    if path == "array":
        return array_action(sup, b)
    if path == "df_cell":
        r = {"tech": str(b.get("tech") or "").upper(), "chan": int(b.get("chan")), "id": b.get("id"),
             "operator": b.get("operator"), "cell_id": b.get("cell_id")}
        if r["id"] is not None:
            r["id"] = int(r["id"])
        return {"msg": df_cell(sup, r)}
    if path == "system":
        return {"msg": system_action(b)}
    if path == "gain_clear":
        return {"msg": G.clear()}
    if path == "file_delete":
        return {"msg": delete_file(b.get("kind"), b.get("name"))}
    if path == "log_clear":
        return {"msg": sup.clear_log(b.get("job") or None)}
    return {"msg": "unknown request"}

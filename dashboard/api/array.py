"""The 4-antenna, 3-blade array page: its jobs, state and buttons."""
import os
import sys
import time

import core.common as C
from dashboard.api.base import _auto_note, _read_json, _write_json, fpath, save_settings, settings
from dashboard.api.hardware import blade_for, blades, radio_for, uses_blade


# ------------------------------------------------------------------------------------- 4-antenna array (3 blades)
# df/array/bearings.py (bearings) / df/array/check.py (check, splitter test) run with --control: their cable steps wait for the
# Array page's buttons (~/field/array_go.json) and they report what they are doing in ~/field/array_state.json.
# Nothing here runs unless you press a button there, and the jobs refuse to start with fewer than 3 blades, so the
# usual one-blade decode / DF are untouched. While a calibration needs blade A (the decode blade) to send its test
# signal, the decode is paused and started again right after.
ARRAY_JOBS = ("array", "array_check")

ARRAY = {"paused_decode": False, "mode": "check"}



def array_roles():
    return _read_json(fpath("array.json"), {})



def array_cmd(name):
    n = 3 if os.environ.get("FBS_ARRAY_SIM") else len(C.list_blades())
    if n < 3:
        return None, ("the array needs 3 blades plugged in (%d now) - the normal decode and DF are not affected" % n)
    r = array_roles()
    if not all(r.get(k) for k in "ABC"):
        return None, "pick blades A, B and C on the Array page first"
    a = settings()["array"]
    common = ["--control", "--gain", str(int(a.get("gain") or 30)), "--clock", a.get("clock") or "chain"]
    if os.environ.get("FBS_ARRAY_SIM"):                    # try the page without the blades: simulated array
        common.append("--sim")
    if name == "array_check":
        cmd = [sys.executable, "df/array/check.py", "--mhz", str(a.get("mhz") or 1842.5)] + common
        if ARRAY.get("mode") == "splitter":
            cmd.append("--splitter")
        return cmd, None
    flag = {"lte": ("--earfcn", "--pci"), "gsm": ("--arfcn", "--bsic"), "umts": ("--uarfcn", "--psc"),
            "nr": ("--nr-arfcn", "--pci")}.get(a.get("tech") or "lte")
    if flag is None or a.get("chan") in (None, "") or a.get("id") in (None, ""):
        return None, "give the array a target first (technology, channel and PCI / BSIC / PSC)"
    return [sys.executable, "df/array/bearings.py", flag[0], str(int(a["chan"])), flag[1], str(int(a["id"])),
            "--spacing", str(float(a.get("spacing") or 0.05)), "--geometry", a.get("geometry") or "square",
            "--method", a.get("method") or "music", "--average", str(int(a.get("average") or 3))] + common, None



def array_conflict(sup, name):
    """Blade clashes between the array (B, C, and A for a moment) and the one-blade tools -> the other job or None."""
    running = [j for j in ARRAY_JOBS if sup.running(j) and j != name]
    if name not in ARRAY_JOBS and not running:
        return None
    r = array_roles()
    bc = {r.get("B"), r.get("C")} - {None}
    if name in ARRAY_JOBS:
        if running:
            return running[0]
        for other in list(sup.procs):
            if other == name or not sup.running(other) or not uses_blade(other) or radio_for(other)[0] == "lime":
                continue
            theirs = blade_for(other)
            if other != "decode" and (theirs is None or theirs in bc):
                return other
        return None
    if not uses_blade(name) or radio_for(name)[0] == "lime":
        return None
    mine = blade_for(name)
    if name != "decode" and (mine is None or mine in bc):
        return running[0]
    return None



def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False



def array_state(sup):
    st = _read_json(fpath("array_state.json"), {})
    run = {j: sup.running(j) for j in ARRAY_JOBS}
    if st and not (any(run.values()) and _pid_alive(st.get("pid"))):
        st["stale"] = True                       # left over from a run that has ended
    live = _read_json(fpath("array_df_live.json"), {})
    return {"settings": settings()["array"], "roles": array_roles(), "blades": blades(),
            "n_blades": 3 if os.environ.get("FBS_ARRAY_SIM") else len(C.list_blades()), "running": run, "state": st, "live": live,
            "paused_decode": ARRAY["paused_decode"], "splitter": _read_json(fpath("splitter.json"), {}),
            "check": _read_json(fpath("array_check_last.json"), {}).get("checks") and {
                k: v for k, v in _read_json(fpath("array_check_last.json"), {}).items() if k != "captures"},
            "job": next((j for j in ARRAY_JOBS if run[j]), ARRAY.get("last_job", "array"))}



def array_tick(sup):
    """Pause the decode while a calibration needs blade A; start it again as soon as it does not."""
    st = _read_json(fpath("array_state.json"), {})
    need = (any(sup.running(j) for j in ARRAY_JOBS) and bool(st.get("needs_a")) and _pid_alive(st.get("pid")))
    if need:
        if sup.running("decode"):
            ARRAY["paused_decode"] = True
            sup.stop("decode")
            _auto_note("array calibration: decode paused (blade A sends the calibration signal)")
    elif ARRAY["paused_decode"]:
        ARRAY["paused_decode"] = False
        if not sup.running("decode"):
            _auto_note("array calibration done: decode started again (%s)" % sup.start("decode"))



def array_action(sup, b):
    act = b.get("action")
    if act == "save":
        keys = ("tech", "chan", "id", "mhz", "spacing", "geometry", "method", "average", "gain", "clock")
        patch = {k: b[k] for k in keys if k in b}
        for k in ("chan", "id", "average", "gain"):
            if patch.get(k) not in (None, ""):
                patch[k] = int(patch[k])
        for k in ("mhz", "spacing"):
            if patch.get(k) not in (None, ""):
                patch[k] = float(patch[k])
        save_settings({"array": patch})
        roles = {k: b[k] for k in "ABC" if b.get(k)}
        if roles:
            if len(set(roles.values())) < len(roles):
                return {"msg": "blades A, B and C must be three different blades"}
            cur = array_roles()
            cur.update(roles)
            cur.update({k: patch[k] for k in ("geometry", "spacing", "clock") if k in patch})
            _write_json(fpath("array.json"), cur)
        return {"msg": "array settings saved"}
    if act in ("start", "check", "splitter"):
        job = "array" if act == "start" else "array_check"
        ARRAY["mode"] = act
        ARRAY["last_job"] = job
        try:
            os.remove(fpath("array_go.json"))
        except OSError:
            pass
        return {"msg": sup.start(job)}
    if act == "stop":
        msgs = [sup.stop(j) for j in ARRAY_JOBS if sup.running(j)]
        array_tick(sup)
        return {"msg": "; ".join(msgs) or "the array is not running"}
    if act in ("go", "recal"):
        if not any(sup.running(j) for j in ARRAY_JOBS):
            return {"msg": "the array is not running"}
        _write_json(fpath("array_go.json"), {"step": b.get("step") if act == "go" else "recal",
                                             "answer": b.get("answer") or "ok", "t": time.time()})
        return {"msg": "ok" if act == "go" else "recalibrating: follow the steps"}
    return {"msg": "unknown array request"}

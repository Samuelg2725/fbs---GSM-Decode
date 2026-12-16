"""GPS + heading (gps/reader.py on the ZED-F9R): its state for the pages, true bearings, locate, auto-start."""
import os
import time

from dashboard.api.base import _auto_note, field, save_settings, settings
from gps import nav as N

GPS = {"present": False, "t_look": 0.0, "tkey": None, "targets": [], "t_targets": 0.0}


def _present():
    if time.time() - GPS["t_look"] >= 5.0:
        GPS["t_look"] = time.time()
        from gps.reader import find_port
        GPS["present"] = find_port() is not None
    return GPS["present"]


def gps_brief(sup):
    """The small part every page gets: is it running, fix, heading."""
    st = N.read_state(field(), max_age=None)
    run = sup.running("gps")
    if not st:
        return {"running": run, "fresh": False}
    age = time.time() - float(st.get("t") or 0)
    return {"running": run, "fresh": run and age < 5, "age_s": round(age), "fix_ok": st.get("fix_ok"),
            "fix_name": st.get("fix_name"), "sats": st.get("sats"), "lat": st.get("lat"), "lon": st.get("lon"),
            "h_acc_m": st.get("h_acc_m"), "speed_mps": st.get("speed_mps"), "heading": st.get("heading"),
            "heading_src": st.get("heading_src"), "heading_acc": st.get("heading_acc"), "sim": st.get("sim"),
            "connected": st.get("connected"), "err": st.get("err"), "fusion_name": st.get("fusion_name")}


def true_of(rel, brief, array=False):
    """A relative DF bearing -> {"true", "back"} with the current heading, or None."""
    if rel is None or not brief.get("fresh") or brief.get("heading") is None:
        return None
    g = settings().get("gps") or {}
    t, b = N.true_bearings(float(rel), brief["heading"], float(g.get("array_offset" if array else "df_offset") or 0),
                           not array)
    return {"true": round(t, 1), "back": None if b is None else round(b, 1)}


def gps_state(sup):
    from gps.locate import targets
    st = N.read_state(field(), max_age=None) or {}
    path = os.path.join(field(), N.FIXES)
    try:
        key = (os.path.getmtime(path), os.path.getsize(path))
    except OSError:
        key = None
    if key != GPS["tkey"] and time.time() - GPS["t_targets"] >= 15:   # re-read the fixes file only when it has
        GPS["tkey"], GPS["targets"], GPS["t_targets"] = key, targets(path)[:30], time.time()   # grown, <= every 15 s
    out = {"brief": gps_brief(sup), "state": st, "settings": settings().get("gps") or {},
           "present": _present(), "targets": GPS["targets"]}
    try:
        import json
        with open(os.path.join(field(), "locate.json")) as fh:
            out["locate"] = json.load(fh)
    except (OSError, ValueError):
        out["locate"] = None
    return out


def gps_action(sup, b):
    if "locate" in b:
        from gps.locate import locate
        since = b.get("since")
        res = locate(field(), str(b["locate"]), float(since) if since not in (None, "") else None)
        return {"msg": "%s: %s" % (b["locate"], res.get("note")), "locate": res}
    patch = {}
    for k in ("df_offset", "array_offset"):
        if k in b:
            try:
                patch[k] = float(b[k]) % 360.0
            except (TypeError, ValueError):
                return {"msg": "%s must be a number of degrees" % k}
    if "manual_heading" in b:
        v = b["manual_heading"]
        try:
            patch["manual_heading"] = None if v in (None, "") else float(v) % 360.0
        except (TypeError, ValueError):
            return {"msg": "the heading must be a number of degrees (0 = north, 90 = east)"}
    if "auto" in b:
        patch["auto"] = bool(b["auto"])
    if not patch:
        return {"msg": "nothing to change"}
    save_settings({"gps": patch})
    return {"msg": "GPS settings saved"}


def gps_tick(sup):
    """Start the GPS reader when the board appears (and the dashboard starts with it plugged in). If someone stops
    it, it stays stopped until the board is unplugged and plugged in again."""
    was = GPS.get("seen", False)
    now = _present()
    GPS["seen"] = now
    if now and not was and (settings().get("gps") or {}).get("auto", True) and not sup.running("gps"):
        msg = sup.start("gps")
        _auto_note("GPS board found - %s" % msg)

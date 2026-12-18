"""Modem slots (calyx1 / calyx2 / quectel), their roles and commands, and their state (local or on the Pi)."""
import os
import sys

import dashboard.terminal as DB
from dashboard.api.base import _ANSI, fpath, settings
from dashboard.api.hardware import calyx_devices, quectel_devices
from dashboard.api.pi import REMOTE, pi_on, pi_state


SLOTS = ("calyx1", "calyx2", "quectel")

CALYX_ROLES = {"2g": ("2G", ["--rat", "gsm"]), "3g": ("3G", ["--rat", "umts"]),
               "4g": ("4G", ["--rat", "lte", "--pick"]),
               "2g3g": ("2G + 3G", ["--rat", "gsm", "umts"]),
               "2g4g": ("2G + 4G", ["--rat", "gsm", "lte", "--pick"]),
               "3g4g": ("3G + 4G", ["--rat", "umts", "lte", "--pick"]),
               "all": ("2G + 3G + 4G (all)", ["--rat", "all", "--pick"])}

# bands you can pick on each modem (Modems page). Nothing picked = every band. 2G on the Calyx: no band can be
# picked until modems/band_probe.py finds a way this firmware accepts (AT^NETSCAN=0,<band> gives error 50)
LTE_BAND_CHOICES = [1, 3, 7, 8, 20, 28, 32, 38, 40]
GSM_BAND_CHOICES = [900, 1800]        # Calyx 2G: 900 = the plain 2G scan, 1800 = AT^NETSCAN=0,2 (modems/band_probe.py)
NR_BAND_CHOICES = [1, 3, 7, 8, 20, 28, 38, 40, 78]


def picked_bands(slot, kind):
    """The bands picked on the Modems page for this modem and network (sorted ints), [] = all."""
    b = ((settings()["modems"].get(slot) or {}).get("bands") or {}).get(kind) or []
    try:
        return sorted({int(x) for x in b})
    except (TypeError, ValueError):
        return []


QUECTEL_ROLES = {"5g": ("5G", ["--rat", "nr"]), "4g": ("4G", ["--rat", "lte"]), "5g4g": ("5G + 4G", ["--rat", "both"])}



# ------------------------------------------------------------------------------------------------ modem slots
def slot_device(slot):
    """The USB position for a Calyx slot: the bound one from the settings, else 1st / 2nd Calyx plugged in."""
    s = settings()["modems"].get(slot, {})
    devs = [d["usb"] for d in calyx_devices()]
    if s.get("usb") and (s["usb"] in devs or not devs):
        return s["usb"]
    # bound to a socket with no Calyx in it now (plugged into another socket): use a free one instead of
    # failing for ever with "No modem AT port found" (the scan's port lock stops two scans sharing one modem)
    mods = settings()["modems"]
    taken = {(mods.get(o) or {}).get("usb") for o in ("calyx1", "calyx2") if o != slot} - {"", None}
    if taken:                                            # the other slot is bound to one: use what is left
        free = [d for d in devs if d not in taken]
        return free[0] if free else ""
    i = {"calyx1": 0, "calyx2": 1}.get(slot, 0)
    return devs[i] if i < len(devs) else ""



def slot_cmd(slot):
    """-> (cmd, error) for a modem slot's job (job name 'm_<slot>')."""
    s = settings()["modems"].get(slot) or {}
    role = s.get("role") or ""
    if role == "off":
        return None, "not in use (switched off) - click a network on it to use it again"
    plan = ["--plan", fpath("modem_plan.json")]            # follow the targets (modems/plan.py)
    if slot == "quectel":
        if role not in QUECTEL_ROLES:
            return None, "the Quectel has no role set"
        uk = s.get("uk", True) and settings()["region"].get("uk", True)
        lte, nr = picked_bands(slot, "lte"), picked_bands(slot, "nr")
        bands = (["--bands", ":".join(map(str, nr))] if nr else (["--uk"] if uk else []))
        bands += ["--lte-bands", ":".join(map(str, lte))] if lte else []
        return [sys.executable, "modems/quectel_scan.py", "--loop"] + QUECTEL_ROLES[role][1] + bands + plan, None
    if role not in CALYX_ROLES:
        return None, "%s has no role set" % slot
    usb = slot_device(slot)
    if not usb and len(calyx_devices()) >= 1:
        other = "Calyx 2" if slot == "calyx1" else "Calyx 1"
        return None, "no free Calyx on the USB - the one plugged in is used by %s" % other
    auto = [] if s.get("usb") else ["--usb-auto"]          # not bound by you: the scan may move to another Calyx
    gsm = [b for b in picked_bands(slot, "gsm") if b in GSM_BAND_CHOICES]
    lte = picked_bands(slot, "lte")
    return ([sys.executable, "modems/calyx_scan.py", "--loop"] + CALYX_ROLES[role][1] + (["--usb", usb] + auto if usb else [])
            + (["--lte-bands"] + [str(b) for b in lte] if lte else [])
            + (["--gsm-bands"] + [str(b) for b in gsm] if gsm else []) + plan + ["--plan-slot", slot]), None



def _remote_modems():
    st = REMOTE.get("status") or {}
    m = st.get("modems") or {"slots": [], "calyx": [], "quectel": []}
    ps = pi_state()
    for x in m.get("slots", []):
        x["where"] = ps["pi_host"] or ps["host"]
        if not ps["ok"]:
            x["error"] = "modem box not reachable (%s) - last heard %s s ago" % (ps["err"] or "no answer",
                                                                                  ps["age_s"])
    if not m.get("slots"):
        m["slots"] = [{"slot": sl, "label": {"calyx1": "Calyx 1", "calyx2": "Calyx 2", "quectel": "Quectel RG255C"}[sl],
                       "role": "", "roles": [], "running": False, "present": False, "where": ps["host"],
                       "error": "waiting for the modem box %s (%s)" % (ps["host"], ps["err"] or "connecting")}
                      for sl in SLOTS]
    m["pi"] = ps
    return m



def modems_state(sup):
    if pi_on():
        return _remote_modems()
    s = settings()["modems"]
    jobs = sup.status()
    cal = calyx_devices()
    out = []
    for slot in SLOTS:
        cfg = s.get(slot) or {}
        name = "m_" + slot
        j = jobs.get(name) or {}
        dev = slot_device(slot) if slot != "quectel" else ((quectel_devices() or [{}])[0].get("usb") or "")
        roles = QUECTEL_ROLES if slot == "quectel" else CALYX_ROLES
        cmd, err = slot_cmd(slot)
        last = ""
        for ln in reversed(DB.tail(os.path.join(sup.logdir, "%s.log" % name), 60)):
            ln = _ANSI.sub("", ln).strip()
            if ln and not ln.startswith("==="):
                last = ln[:200]
                break
        out.append({"slot": slot, "label": {"calyx1": "Calyx 1", "calyx2": "Calyx 2", "quectel": "Quectel RG255C"}[slot],
                    "role": cfg.get("role") or "", "roles": [[k, v[0]] for k, v in roles.items()],
                    "bands": {k: picked_bands(slot, k) for k in (("lte", "nr") if slot == "quectel" else ("gsm", "lte"))},
                    "band_choices": {"lte": LTE_BAND_CHOICES, "nr": NR_BAND_CHOICES} if slot == "quectel"
                    else {"gsm": GSM_BAND_CHOICES, "lte": LTE_BAND_CHOICES},
                    "usb": dev, "bound": cfg.get("usb") or "", "uk": cfg.get("uk", True),
                    "present": bool(dev) if slot != "quectel" else bool(quectel_devices()),
                    "running": bool(j.get("running")), "uptime": j.get("uptime"), "cpu": j.get("cpu"),
                    "cpu_tree": j.get("cpu_tree"), "exit": j.get("exit"),
                    "cmd": " ".join(os.path.basename(x) if i == 0 else x for i, x in enumerate(cmd or [])),
                    "error": err, "last": last})
    return {"slots": out, "calyx": cal, "quectel": quectel_devices()}

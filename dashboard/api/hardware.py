"""What is plugged in: modems by USB vendor, blades and LimeSDRs by serial, which radio a job uses."""
import glob
import os

import core.common as C
from dashboard.api.base import settings
from dashboard.tools import TOOLBYK


CALYX_VENDOR = "1d12"

QUECTEL_VENDOR = "2c7c"



# --------------------------------------------------------------------------------------------- hardware (sysfs)
def _usb_devices(vendor):
    out = []
    for d in sorted(glob.glob("/sys/bus/usb/devices/*")):
        base = os.path.basename(d)
        if ":" in base:
            continue
        try:
            if open(os.path.join(d, "idVendor")).read().strip().lower() != vendor:
                continue
        except OSError:
            continue

        def rd(n, d=d):
            try:
                return open(os.path.join(d, n)).read().strip()
            except OSError:
                return ""
        ttys = sorted({os.path.basename(t) for t in glob.glob(os.path.join(d, "*", "ttyUSB*"))} |
                      {os.path.basename(t) for t in glob.glob(os.path.join(d, "*", "tty", "ttyACM*"))})
        out.append({"usb": base, "product": rd("product"), "serial": rd("serial"), "ports": ttys,
                    "speed_mbps": int(rd("speed")) if rd("speed").isdigit() else None})
    return out



def calyx_devices():
    return _usb_devices(CALYX_VENDOR)



def quectel_devices():
    return _usb_devices(QUECTEL_VENDOR)



def blades():
    """Plugged-in blades with their role from the settings."""
    roles = settings()["blades"]
    out = []
    for b in C.list_blades():
        b["role"] = roles.get(b["serial"], "")
        out.append(b)
    return out



def blade_for(name):
    """The serial a tool should open: the decode service and the SDR scans use the decode blade, DF the DF blade.
    None = the first blade (one blade plugged in, or no roles set)."""
    roles = settings()["blades"]
    want = "df" if name == "df" else "decode"
    present = {b["serial"] for b in C.list_blades()}
    for serial, role in roles.items():
        if role == want and (serial in present or not present):
            return serial
    return None



def limes():
    """Plugged-in LimeSDRs with their job from the settings."""
    from sdr.lime import list_limes
    roles = settings().get("limes") or {}
    out = []
    for d in list_limes():
        d["role"] = roles.get(d["serial"], "")
        out.append(d)
    return out


def radio_for(name):
    """Which radio a tool runs on -> ("lime", serial) or ("blade", serial or None = the first blade).
    A Lime is used when its job (Settings) matches the tool's (DF for DF, "decode + scans" for the rest), or when
    no BladeRF is plugged in at all. The array and the coherence test always need blades."""
    spec = TOOLBYK.get(name) or {}
    if spec.get("blade_only") or name in ("array", "array_check"):
        return "blade", blade_for(name)
    want = "df" if name == "df" else "decode"
    ls = limes()
    for d in ls:
        if d["role"] == want:
            return "lime", d["serial"]
    if ls and not C.list_blades():
        free = [d for d in ls if d["role"] != "spare"]
        if free:
            return "lime", free[0]["serial"]
    return "blade", blade_for(name)


def radio_label(name):
    kind, serial = radio_for(name)
    if kind == "lime":
        return "LimeSDR %s" % (serial or "")
    return serial or "first blade"


def uses_blade(name):
    if name in ("df", "decode"):
        return True
    spec = TOOLBYK.get(name)
    return bool(spec and spec.get("sdr"))

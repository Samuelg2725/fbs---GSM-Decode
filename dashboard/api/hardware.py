"""What is plugged in: modems by USB vendor, blades by serial, which blade a job uses."""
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



def uses_blade(name):
    if name in ("df", "decode"):
        return True
    spec = TOOLBYK.get(name)
    return bool(spec and spec.get("sdr"))

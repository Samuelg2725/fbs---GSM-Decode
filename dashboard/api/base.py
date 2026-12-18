"""Shared by the API sections: the field folder, JSON files, the settings file."""
import json
import os
import re
import threading
import time

import core.common as C
import dashboard.state as S



_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_LOCK = threading.RLock()        # re-entrant: decode/target actions save settings while holding it

DEFAULTS = {
    # one Calyx (2G + 3G + 4G) and the Quectel (5G + 4G); Calyx 2 is not used for now ("off")
    "modems": {"calyx1": {"role": "all", "usb": ""}, "calyx2": {"role": "off", "usb": ""},
               "quectel": {"role": "5g4g", "uk": True}},
    "blades": {},                       # serial -> "decode" | "df" | "spare"
    "limes": {},                        # LimeSDR serial -> "decode" | "df" | "spare" (sdr/lime.py)
    "decode": {"dual": False, "gain": 30, "full_every_s": 10, "lost_after": 3, "gsm_full_secs": 2.3},
    "df": {"use_learned_gain": True},
    "auto": {"enabled": True, "modems_follow": True, "on_found": "ask", "full_every": 0},   # on_found: ask / decode / df (top bar)   # modems_follow: the modems scan what the targets need
    "heal": {"enabled": True},
    "gps": {"df_offset": 0.0, "array_offset": 0.0, "manual_heading": None, "auto": True},   # gps/reader.py          # self-healing (dashboard/api/heal.py)
    "region": {"uk": True},
    "array": {"tech": "lte", "chan": None, "id": None, "mhz": 1842.5, "spacing": 0.05, "geometry": "square",
              "method": "music", "average": 3, "gain": 30, "clock": "chain",
              "show": False},   # 4-antenna array (3 blades); show = its page in the menu (Settings)
    "pi": {"enabled": False, "host": "fbs-pi.local", "port": 8010},   # modems on a Pi (pi/agent.py)             # False: scan every band, channels from what the modems hear
}



def field():
    return S.FIELD_DIR or C.field_dir()



def fpath(name):
    return os.path.join(field(), name)



def _read_json(path, default):
    try:
        with open(path) as fh:
            v = json.load(fh)
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default



def _write_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, indent=1, default=str)
    os.replace(tmp, path)



def _merge(base, extra):
    out = json.loads(json.dumps(base))
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out



# ------------------------------------------------------------------------------------------------- settings
def settings():
    return _merge(DEFAULTS, _read_json(fpath("dash_settings.json"), {}))



def save_settings(patch):
    with _LOCK:
        s = _merge(settings(), patch)
        _write_json(fpath("dash_settings.json"), s)
    return s



_CELL_CACHE = {"t": 0.0, "rows": []}

TSEEN = {}                                               # target id -> when a cell matching it was last heard
HITS = []                 # target heard (first time, or again after HIT_GAP_S of silence): the pop-ups on every page
HIT_GAP_S = 300
HEARD_NOW_S = 180         # a target counts as heard NOW when a matching cell was heard this recently

AUTO = {"df_key": None, "log": []}



def on_found():
    """What the blade does when a target is heard: "ask" (pop-up), "decode" (every match goes on the decode list)
    or "df" (DF the first one; later ones wait - the pop-up offers to switch). A target's own ticks still count."""
    m = (settings().get("auto") or {}).get("on_found") or "ask"
    return m if m in ("ask", "decode", "df") else "ask"


def target_auto(t):
    """(auto_decode, auto_df) for this target: its own ticks, or the mode for every target."""
    m = on_found()
    return bool(t.get("auto_decode")) or m == "decode", bool(t.get("auto_df")) or m == "df"


def _auto_note(text):
    AUTO["log"].append({"t": time.strftime("%H:%M:%S"), "text": text})
    del AUTO["log"][:-50]
